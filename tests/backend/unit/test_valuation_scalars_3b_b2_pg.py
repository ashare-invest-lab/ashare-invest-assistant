"""Synthetic PostgreSQL receipts, closes, and archived 3B valuation facts."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from app.db.tables.horizon import horizon_input_versions
from app.db.tables.market import (
    daily_bars,
    financial_report_versions,
    raw_payloads,
    securities,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.features.horizon_adjust_identity import MAIRUI, horizon_hash_v1
from app.features.horizon_adjust_publication import PUBLICATION_POLICY, PUBLICATION_STEP
from app.marketdata.daily_finality import BEIJING
from app.marketdata.daily_snapshot import (
    DailySource,
    _snapshot_id,
    prepare_owned_snapshot,
    store_owned_snapshot,
)
from app.marketdata.financial_report_receipts import (
    DatasetKind,
    endpoint_template_for,
    record_financial_receipt,
)
from app.marketdata.owned_valuation_scalars import (
    DEBT,
    OCF,
    PB,
    PE,
    ROE,
    UNITS,
    VerifiedCdrUnit,
    VerifiedSector,
    latest_valuation_scalars,
)
from app.replay.baseline import manifest_hash
from app.reports.adjustment_gaps import NO_BARS
from app.reports.dimensions import load_inputs, scalar
from sqlalchemy import Connection, Engine, text

from tests.backend.unit.test_financial_report_versions_protection_pg import _owner
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CODE = "999991.SH"
OTHER = "999992.SH"
DAY = dt.date(2026, 11, 6)
P = "2026-09-30"
P4 = "2025-09-30"
FY = "2025-12-31"
ANNOUNCE = {P: "2026-11-05", P4: "2025-10-31", FY: "2026-03-31"}
SECTOR = VerifiedSector("non_bank_insurer", "verified-sector-version", "fixture-sector-receipt")


def at(day: str = str(DAY), clock: str = "17:30") -> dt.datetime:
    return dt.datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=BEIJING)


SEEN = at("2026-11-05", "17:00")
CLOSE = at(clock="17:15")


def financial(
    day: str,
    *,
    announce: str | None = None,
    **cells: Any,
) -> dict[str, Any]:
    return {"jzrq": day, "plrq": announce or ANNOUNCE[day], **cells}


def incomes(profit: str = "100") -> list[dict[str, Any]]:
    return [
        financial(P, gsmgsyzzdjlr=profit),
        financial(FY, gsmgsyzzdjlr="80"),
        financial(P4, gsmgsyzzdjlr="50"),
    ]


def balances(equity: str = "200", prior: str = "100", assets: str = "400") -> list[dict[str, Any]]:
    return [
        financial(P, gsmgdqsyhj=equity, fzhj="50", zczj=assets),
        financial(P4, gsmgdqsyhj=prior, fzhj="30", zczj="200"),
    ]


def cashflows() -> list[dict[str, Any]]:
    return [
        financial(P, jyhdcsdxjlxj=None, jyhdcsdxjlje="80"),
        financial(FY, jyhdcsdxjlxj="70", jyhdcsdxjlje="700"),
        financial(P4, jyhdcsdxjlxj="40", jyhdcsdxjlje="400"),
    ]


@dataclass(frozen=True)
class World:
    conn: Connection
    owner: uuid.UUID
    licence: uuid.UUID

    def put(
        self,
        kind: DatasetKind,
        rows: list[dict[str, Any]],
        *,
        seen: dt.datetime = SEEN,
        code: str = CODE,
        raw_evidence: bool = False,
        raw_owner: uuid.UUID | None = None,
    ) -> None:
        body = json.dumps(rows).encode()
        record_financial_receipt(
            self.conn,
            dataset_kind=kind,
            licence_id=self.licence,
            code=code,
            requested_at=seen,
            received_at=seen,
            ingested_at=seen,
            body=body,
        )
        if raw_evidence:
            self.conn.execute(
                raw_payloads.insert().values(
                    endpoint=endpoint_template_for(kind) + "/",
                    params_hash="fixture",
                    fetched_at=seen,
                    status="ok",
                    body_hash=hashlib.sha256(body).hexdigest(),
                    body={
                        "request": {
                            "source": "mairui",
                            "owner": str(raw_owner or self.owner),
                            "licence": str(self.licence),
                            "code": code,
                        },
                        "content_base64": base64.b64encode(body).decode("ascii"),
                    },
                )
            )

    def cap(
        self, *, seen: dt.datetime = SEEN, change: str = "2026-09-02", shares: str = "10"
    ) -> None:
        self.put("capital", [{"bdrq": change, "plrq": "2026-11-04", "zgb": shares}], seen=seen)

    def market(
        self,
        *,
        seen: dt.datetime = CLOSE,
        date: dt.date = DAY,
        price: int = 20,
        suspended: bool = False,
        licence: uuid.UUID | None = None,
        code: str = CODE,
    ) -> None:
        # Isolated fictional price used only as input evidence for the reader.
        self.conn.execute(
            daily_bars.insert().values(
                code=code,
                trade_date=date,
                adj_type="none",
                source="mairui",
                source_licence_id=self.licence if licence is None else licence,
                fetched_at=seen,
                open=price,
                close=price,
                high=price + 1,
                low=price - 1,
                volume=100,
                is_suspended=suspended,
                pre_close=price - 2,
            )
        )

    def read(
        self,
        *,
        now: dt.datetime | None = None,
        recovery: bool = False,
        sector: VerifiedSector | None = SECTOR,
        **options: Any,
    ) -> dict[str, dict[str, Any]]:
        now = now or at()
        rows = latest_valuation_scalars(
            self.conn,
            self.owner,
            self.licence,
            [CODE],
            trade_date=DAY,
            as_of=now,
            price_cutoff=now,
            checked_at=now,
            post_close_bar_recovery=recovery,
            verified_sectors={CODE: sector} if sector else None,
            **options,
        )
        return {row["feature_key"]: row for row in rows.get(CODE, [])}


@pytest.fixture
def world(isolated_pg: Engine) -> Iterator[World]:
    with isolated_pg.connect() as conn, conn.begin() as tx:
        owner, licence = _owner(conn)
        conn.execute(
            securities.insert().values(
                code=CODE,
                name="虚构证券",
                exchange="SH",
                board="main",
                type="stock",
                listing_status="listed",
                list_date=dt.date(2020, 1, 1),
                list_date_basis="listing",
                master_source="exchange",
                master_as_of=SEEN,
            )
        )
        conn.execute(watchlist_items.insert().values(user_id=owner, security_code=CODE))
        start = dt.date(2024, 6, 1)
        days = [start + dt.timedelta(days=i) for i in range((DAY - start).days + 1)]
        conn.execute(
            trading_calendar.insert(), [{"date": day, "is_open": day.weekday() < 5} for day in days]
        )
        yield World(conn, owner, licence)
        tx.rollback()


def seed(world: World, *, profit: str = "100", close: bool = True) -> None:
    world.put("income", incomes(profit))
    world.put("balance", balances())
    world.put("cashflow", cashflows())
    world.cap()
    if close:
        world.market()


def reason(rows: dict[str, dict[str, Any]], key: str) -> str:
    assert rows[key]["value"] is None
    return rows[key]["basis"]["null_reason"]


def archive(world: World, snapshot: DailySource, created_at: dt.datetime) -> None:
    world.conn.execute(data_snapshots.insert().values(
        id=snapshot.id, user_id=world.owner, purpose="report", items=snapshot.items,
        hash=snapshot.hash, known_events=snapshot.known_events, created_at=created_at,
    ))


def test_five_values_and_seven_field_owned_basis(world: World) -> None:
    seed(world)
    rows = world.read()
    assert {key: row["value"] for key, row in rows.items()} == {
        PE: "1.54",
        PB: "1.00",
        ROE: "86.67",
        OCF: "0.8462",
        DEBT: "0.1250",
    }
    for item in rows.values():
        basis = item["basis"]
        assert all(
            basis[k]
            for k in (
                "period",
                "plrq",
                "versions",
                "pit_basis",
                "calc_version",
                "first_seen_at",
                "available_from",
            )
        )
        assert basis["plrq"] == "2026-11-05"
        assert basis["period"] == P
        assert "null_reason" not in basis
        assert dt.datetime.fromisoformat(basis["first_seen_at"]) == SEEN
        assert basis["calc_version"] == "valuation-pit-v1"
    pe = rows[PE]["basis"]
    assert dt.datetime.fromisoformat(pe["financial_available_from"]) == at(clock="09:30")
    assert dt.datetime.fromisoformat(pe["capital_available_from"]) == SEEN
    assert dt.datetime.fromisoformat(pe["price_available_from"]) == CLOSE
    assert dt.datetime.fromisoformat(rows[PE]["available_at"]) == CLOSE
    assert len(pe["versions"]) == len(pe["component_versions"]) == 4
    assert rows[ROE]["basis"]["roe_basis"] == "avg_p_p4"
    assert rows[OCF]["basis"]["ocf_field"] == {
        "YTD(y,q)": "jyhdcsdxjlje",
        "FY(y-1)": "jyhdcsdxjlxj",
        "YTD(y-1,q)": "jyhdcsdxjlxj",
    }


def test_sector_unknown_does_not_block_pe_or_ocf_and_verified_industry_is_explicit(
    world: World,
) -> None:
    seed(world)
    assert set(world.read(sector=None)) == {PE, OCF}
    assert set(world.read(sector=VerifiedSector("bank", "no-receipt", ""))) == {PE, OCF}
    for kind in ("bank", "insurance"):
        rows = world.read(sector=VerifiedSector(kind, "version", "receipt"))
        assert reason(rows, DEBT) == "financial_sector_na"
        for key in (ROE, PB):
            assert rows[key]["value"] is not None
            assert f"{kind}_balance" in rows[key]["basis"]["pit_basis"]


def test_opening_hard_gate_and_recovery_only_releases_owned_today_price(world: World) -> None:
    seed(world, close=False)
    late_close = at(clock="18:50")
    world.market(seen=late_close)
    world.put("income", [financial(P, gsmgsyzzdjlr="120")], seen=at(clock="09:30:01"))
    world.put(
        "balance", [financial(P, gsmgdqsyhj="400", fzhj="60", zczj="100")], seen=at(clock="17:31")
    )
    world.cap(seen=at(clock="17:31"), change=str(DAY), shares="90")
    assert reason(world.read(), PE) == "no_valid_bar"
    assert reason(world.read(now=at(clock="19:00")), PE) == "no_valid_bar"
    rows = world.read(now=at(clock="19:00"), recovery=True)
    assert rows[PE]["value"] == "1.54"
    assert rows[PB]["value"] == "1.00"
    assert rows[ROE]["value"] == "100.00"  # income revision is visible to quarterly facts only
    basis = rows[PE]["basis"]
    assert dt.datetime.fromisoformat(basis["financial_available_from"]) == at(clock="09:30")
    assert basis["zgb_bdrq"] == "2026-09-02"
    assert dt.datetime.fromisoformat(basis["price_available_from"]) == late_close

    snapshot, issues = prepare_owned_snapshot(
        world.conn,
        world.owner,
        DAY,
        now=at(clock="19:00"),
        post_close_bar_recovery=True,
    )
    assert snapshot is not None and issues == ()
    world.conn.execute(data_snapshots.insert().values(
        id=snapshot.id, user_id=world.owner, purpose="report", items=snapshot.items,
        hash=snapshot.hash, known_events=snapshot.known_events, created_at=at(clock="19:00"),
    ))
    data = load_inputs(
        world.conn,
        world.owner,
        CODE,
        DAY,
        at(clock="19:00"),
        {PE: {"unit": "times"}},
        post_close_bar_recovery=True,
    )
    assert scalar(world.conn, data, PE)[0] == "1.54"
    assert scalar(world.conn, data | {"post_close_bar_recovery": False}, PE)[0] is None
    assert scalar(world.conn, data | {"valuation_licence": str(uuid.uuid4())}, PE)[0] is None
    receipt = next(item for item in data["scalars"] if item["feature_key"] == PE)
    for patch in (
        {"financial_available_from": at(clock="09:30:01").isoformat()},
        {"capital_available_from": at(clock="17:31").isoformat()},
        {"pit_basis": []},
        {"versions": []},
        {"price_date": "2026-11-05"},
    ):
        altered = receipt | {"basis": receipt["basis"] | patch}
        assert scalar(world.conn, data | {"scalars": [altered]}, PE)[0] is None
    _, other_licence = _owner(world.conn)
    world.conn.execute(daily_bars.update().where(daily_bars.c.code == CODE).values(
        source_licence_id=other_licence,
    ))
    assert reason(world.read(now=at(clock="19:00"), recovery=True), PE) == "no_valid_bar"


@pytest.mark.parametrize("late_bar", [False, True], ids=["missing-bar", "late-bar"])
def test_first_archive_keeps_price_independent_facts_but_excludes_unavailable_price(
    world: World, monkeypatch: pytest.MonkeyPatch, late_bar: bool,
) -> None:
    seed(world, close=False)
    if late_bar:
        world.market(seen=at(clock="18:50"))

    def with_verified_sector(*args: Any, **kwargs: Any) -> Any:
        return latest_valuation_scalars(*args, **kwargs, verified_sectors={CODE: SECTOR})

    monkeypatch.setattr("app.marketdata.daily_snapshot.latest_valuation_scalars", with_verified_sector)
    first, issues = prepare_owned_snapshot(world.conn, world.owner, DAY, now=at())
    assert first is not None
    issue = f"daily_bars_{'after_asof' if late_bar else 'missing'}:{CODE}"
    assert issues == (issue,)
    assert first.items["omitted"] == [{"security_code": CODE, "issue": issue}]
    assert first.items["instruments"] == []
    archive(world, first, at())
    registry = {key: {"unit": unit} for key, unit in UNITS.items()}
    data = load_inputs(world.conn, world.owner, CODE, DAY, at(), registry)
    assert data["raw"]["bars"] == []
    assert data["adjust_gap"] == NO_BARS
    assert {key: scalar(world.conn, data, key)[0] for key in UNITS} == {
        PE: None, ROE: "86.67", OCF: "0.8462", DEBT: "0.1250", PB: None,
    }
    assert data["sources"][0]["id"] == str(first.id)

    if late_bar:
        recovery_at = at(clock="19:00")
        recovery, issues = prepare_owned_snapshot(
            world.conn, world.owner, DAY, now=recovery_at, post_close_bar_recovery=True,
        )
        assert recovery is not None and issues == ()
        archive(world, recovery, recovery_at)
        recovered = load_inputs(
            world.conn, world.owner, CODE, DAY, recovery_at, registry, post_close_bar_recovery=True,
        )
        assert scalar(world.conn, recovered, PE)[0] == "1.54"
        assert scalar(world.conn, recovered, PB)[0] == "1.00"
        assert scalar(world.conn, recovered, OCF)[0] == "0.8462"
        first_again = load_inputs(world.conn, world.owner, CODE, DAY, at(), registry)
        assert scalar(world.conn, first_again, PE)[0] is None
        assert scalar(world.conn, first_again, OCF)[0] == "0.8462"


@pytest.mark.parametrize(
    "versions", ["synthetic-version", [""], ["synthetic-version"]],
    ids=["scalar-string", "empty-id", "invalid-id"],
)
def test_archive_rejects_malformed_valuation_versions(world: World, versions: Any) -> None:
    seed(world)
    valid, issues = prepare_owned_snapshot(world.conn, world.owner, DAY, now=at())
    assert valid is not None and issues == ()
    archive(world, valid, at())
    registry = {PE: {"unit": "times"}}
    data = load_inputs(world.conn, world.owner, CODE, DAY, at(), registry)
    assert scalar(world.conn, data, PE)[0] == "1.54"

    items = deepcopy(valid.items)
    receipt = next(row for row in items["instruments"][0]["scalars"] if row["key"] == PE)
    receipt["basis"]["versions"] = versions
    digest = manifest_hash(items)
    changed = DailySource(
        _snapshot_id(world.owner, DAY, digest, valid.known_events), digest, items, valid.known_events,
    )
    later = at(clock="17:31")
    archive(world, changed, later)

    data = load_inputs(world.conn, world.owner, CODE, DAY, later, registry)
    assert data["sources"][0]["id"] == str(changed.id)
    value, _, available_at, gaps, _ = scalar(world.conn, data, PE)
    assert value is None and available_at is None
    assert [gap["message"] for gap in gaps] == ["六维事实缺口：financial_pit_receipt_unavailable"]


def test_fallback_recomputes_both_ttm_sides_at_one_period(world: World) -> None:
    world.put("income", incomes())
    world.put(
        "cashflow",
        [
            financial(P, jyhdcsdxjlxj="800"),
            financial(FY, jyhdcsdxjlxj="40"),
            financial(P4, jyhdcsdxjlxj=None, jyhdcsdxjlje=None),
        ],
    )
    item = world.read(sector=None)[OCF]
    assert item["value"] == "0.5000"
    assert item["basis"]["period"] == FY
    assert item["basis"]["fallback"] is True
    assert item["basis"]["fallback_periods_skipped"] == 1
    assert set(item["basis"]["component_versions"]) == {"income.FY(y)", "cashflow.FY(y)"}


def test_wrong_quarter_does_not_replace_missing_ttm_leg(world: World) -> None:
    world.put(
        "income",
        [
            financial(P, gsmgsyzzdjlr="100"),
            financial(
                "2025-06-30",
                announce="2025-08-20",
                gsmgsyzzdjlr="100",
            ),
        ],
    )
    world.put("cashflow", [financial(P, jyhdcsdxjlxj=None, jyhdcsdxjlje=None)])
    assert reason(world.read(sector=None), OCF) == "ocf_missing"


def test_15_month_floor_uses_evidenced_null_and_missing_datasets_emit_no_keys(world: World) -> None:
    older = financial("2024-12-31", announce="2025-03-31", gsmgsyzzdjlr="100")
    world.put("income", [older])
    assert not world.read()
    world.cap()
    world.market()
    row = world.read()[PE]
    assert row["value"] is None
    assert row["basis"]["null_reason"] == "no_visible_report"
    assert row["basis"]["fallback"] == "exhausted"
    assert row["basis"]["period"] == "2024-12-31"


def test_no_share_class_guess_and_three_explicit_capital_scope_verdicts(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.marketdata import owned_valuation_scalars

    seed(world)
    sample = {
        "records": [
            {
                "code": CODE,
                "class": "H",
                "effective_from": "2025-01-01",
                "effective_to": None,
                "verified": True,
            }
        ],
        "sources": {},
        "list_version": 7,
    }
    monkeypatch.setattr(owned_valuation_scalars, "_load_share_classes", lambda: sample)
    assert reason(world.read(capital_scope_verdict="a_share_only"), PE) == "a_share_only_capital"
    unknown = world.read()[PE]
    assert unknown["value"] == "1.54"
    assert unknown["basis"]["verify_pending"] == ["non_a_share_capital"]
    assert unknown["basis"]["share_class_check"] == "list"
    assert unknown["basis"]["share_class_list_version"] == 7
    assert world.read(capital_scope_verdict="includes_non_a")[PE]["value"] == "1.54"
    sample["records"] = []
    assert reason(world.read(capital_scope_verdict="a_share_only"), PB) == "a_share_only_capital"


def test_cdr_signed_units_base_share_ratio_and_unverified_units(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.conn.execute(securities.update().where(securities.c.code == CODE).values(type="cdr"))
    seed(world)
    from app.marketdata import owned_valuation_scalars

    unsigned = world.read()[PE]
    assert unsigned["value"] == "1.54"
    assert unsigned["basis"]["verify_pending"] == ["cdr_unit"]
    proof = VerifiedCdrUnit("cdr_units")
    assert world.read(cdr_proofs={CODE: proof})[PE]["basis"]["cdr_unit_verdict"] == "unverified"
    monkeypatch.setitem(owned_valuation_scalars.CDR_UNIT_SIGNOFF, CODE.split(".")[0], "fixture")
    signed = world.read(cdr_proofs={CODE: proof})[PE]
    assert signed["value"] == "1.54"
    assert signed["basis"]["cdr_unit_signoff"] == "fixture"
    assert "cdr_unit" not in signed["basis"].get("verify_pending", [])
    base = VerifiedCdrUnit("base_shares", Decimal(10), "fixture ratio source")
    converted = world.read(cdr_proofs={CODE: base})[PB]
    assert converted["value"] == "10.00"
    assert converted["basis"]["cdr_per_base_share"] == "10"
    assert converted["basis"]["cdr_ratio_source"] == "fixture ratio source"
    assert "cdr_unit" not in converted["basis"].get("verify_pending", [])
    for bad in (
        VerifiedCdrUnit("base_shares", Decimal(0), "fixture"),
        VerifiedCdrUnit("base_shares", Decimal(10), ""),
    ):
        assert reason(world.read(cdr_proofs={CODE: bad}), PE) == "unit_mismatch"


def test_explicit_units_reject_ratio_and_magnitude_alone_does_not(world: World) -> None:
    world.put("income", incomes("2e5"))
    world.put("cashflow", cashflows())
    world.cap()
    world.market()
    assert world.read()[OCF]["value"] == "0.0005"
    recent = financial(P, jyhdcsdxjlxj="81", metadata={"amount_unit": "万元"})
    world.put(
        "cashflow", [recent], seen=at(clock="11:00"), raw_evidence=True, raw_owner=uuid.uuid4()
    )
    assert world.read()[OCF]["value"] == "0.0006"
    world.conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    world.conn.execute(text("ALTER TABLE market.financial_report_versions DISABLE TRIGGER USER"))
    table = financial_report_versions
    world.conn.execute(
        table.update()
        .where(
            table.c.source_licence_id == world.licence,
            table.c.report_type == "income",
            table.c.period_end == dt.date.fromisoformat(FY),
        )
        .values(currency="HKD")
    )
    rows = world.read()
    assert reason(rows, PE) == "unit_mismatch"
    assert reason(rows, OCF) == "unit_mismatch"


def test_b1_archived_raw_unit_metadata_is_checked_on_its_own_licence(world: World) -> None:
    world.put("income", incomes())
    rows = cashflows()
    rows[1]["meta"] = {"金额单位": "万元"}
    world.put("cashflow", rows, raw_evidence=True)
    assert reason(world.read(sector=None), OCF) == "unit_mismatch"


@pytest.mark.parametrize(
    ("listing", "prior", "expected"),
    [
        ("2025-12-01", "-20", "p4_pre_listing"),
        ("2020-01-01", "", "p4_missing"),
        ("2020-01-01", "-20", "p4_non_positive"),
    ],
)
def test_roe_single_period_keeps_negative_profit(
    world: World,
    listing: str,
    prior: str,
    expected: str,
) -> None:
    world.conn.execute(
        securities.update()
        .where(securities.c.code == CODE)
        .values(
            list_date=dt.date.fromisoformat(listing),
        )
    )
    world.put("income", incomes("-100"))
    world.put("balance", balances(prior=prior))
    item = world.read()[ROE]
    assert item["value"] == "-35.00"
    assert item["basis"]["roe_basis"] == "single_period"
    assert item["basis"]["single_period_reason"] == expected


def test_nonpositive_earnings_equity_and_assets_are_evidenced(
    world: World,
    caplog: pytest.LogCaptureFixture,
) -> None:
    world.put("income", incomes("-100"))
    world.put("balance", balances(equity="-1", assets="0"))
    world.put("cashflow", cashflows())
    world.cap()
    world.market()
    rows = world.read()
    assert reason(rows, PE) == reason(rows, OCF) == "non_positive_earnings"
    assert reason(rows, ROE) == reason(rows, PB) == "non_positive_equity"
    assert reason(rows, DEBT) == "component_missing"
    assert any(
        log.message == "data_quality" and log.issue == "non_positive_assets"
        for log in caplog.records
    )


def test_missing_capital_early_equity_and_wrong_licence_price_priority(world: World) -> None:
    world.put("income", incomes())
    world.put("balance", balances())
    world.cap(change="2026-11-08")  # known but has not taken effect
    _, other = _owner(world.conn)
    world.market(licence=other)
    world.conn.execute(
        securities.update()
        .where(securities.c.code == CODE)
        .values(
            list_date=dt.date(2026, 10, 1),
        )
    )
    rows = world.read()
    assert reason(rows, PE) == reason(rows, PB) == "no_valid_bar"
    assert reason(rows, ROE) == "pre_listing_equity"
    world.conn.execute(
        daily_bars.update()
        .where(daily_bars.c.code == CODE)
        .values(
            source_licence_id=world.licence,
        )
    )
    assert reason(world.read(), PE) == "no_capital_row"
    assert reason(world.read(), PB) == "pre_listing_equity"


def test_capital_prelisting_and_suspension_or_conflict_are_never_filled(world: World) -> None:
    seed(world, close=False)
    world.conn.execute(
        securities.update()
        .where(securities.c.code == CODE)
        .values(
            list_date=dt.date(2026, 9, 15),
        )
    )
    world.market(suspended=True)
    world.market(date=dt.date(2026, 11, 5))
    assert reason(world.read(), PE) == "no_valid_bar"
    world.conn.execute(
        daily_bars.update()
        .where(daily_bars.c.trade_date == DAY)
        .values(
            is_suspended=False,
        )
    )
    assert reason(world.read(), PE) == "pre_listing_capital"
    world.conn.execute(
        pipeline_runs.insert().values(
            kind="daily_batch",
            step="daily_bars.fetch",
            status="partial",
            run_date=DAY,
            started_at=CLOSE,
            finished_at=at(clock="17:25"),
            stats={"user_id": str(world.owner), "issues": [f"daily_bar_conflict:{CODE}:{DAY}"]},
        )
    )
    assert reason(world.read(), PE) == "no_valid_bar"


def test_tied_income_versions_conflict_and_later_acquisition_breaks_the_tie(world: World) -> None:
    rows = incomes()
    rows[0] = financial(P, announce="2026-11-02", gsmgsyzzdjlr="100")
    rows.append(financial(P, announce="2026-11-03", gsmgsyzzdjlr="105"))
    world.put("income", rows)
    world.cap()
    world.market()
    assert reason(world.read(), PE) == "data_conflict"
    world.conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    world.conn.execute(text("ALTER TABLE market.financial_report_versions DISABLE TRIGGER USER"))
    versions = financial_report_versions
    world.conn.execute(
        versions.update()
        .where(
            versions.c.report_type == "income",
            versions.c.period_end == dt.date.fromisoformat(P),
            versions.c.revision == 2,
        )
        .values(first_seen_at=at("2026-11-05", "16:00"))
    )
    assert world.read()[PE]["value"] == "1.54"


def test_mixed_restatement_is_visible_only_from_its_own_cutoff_and_archive_replays(
    world: World,
) -> None:
    seed(world)
    first, _ = prepare_owned_snapshot(world.conn, world.owner, DAY, now=at())
    assert first is not None
    store_owned_snapshot(world.conn, world.owner, first)
    world.put("income", [financial(FY, gsmgsyzzdjlr="100")], seen=at(clock="12:00"))
    world.put("income", [financial(P4, gsmgsyzzdjlr="60")], seen=at("2026-11-07", "18:00"))
    rows = world.read()
    assert rows[PE]["value"] == "1.54"
    assert rows[OCF]["value"] == "0.7333"
    assert (
        rows[OCF]["basis"]["financial_available_from"]
        == at(clock="12:00").astimezone(dt.UTC).isoformat()
    )
    later, _ = prepare_owned_snapshot(world.conn, world.owner, DAY, now=at())
    assert later is not None and later.id != first.id
    store_owned_snapshot(world.conn, world.owner, later)
    store_owned_snapshot(world.conn, world.owner, later)
    old = (
        world.conn.execute(data_snapshots.select().where(data_snapshots.c.id == first.id))
        .mappings()
        .one()
    )
    old_value = next(
        item for item in old["items"]["instruments"][0]["scalars"] if item["key"] == OCF
    )
    assert old_value["value"] == "0.8462"


def test_same_licence_published_bonus_event_blocks_stale_capital(world: World) -> None:
    seed(world)
    seen = at(clock="17:18")

    def version(kind, source, day, payload, dependencies):
        ident = uuid.uuid4()
        body = {
            "user_id": world.owner,
            "licence_id": world.licence,
            "kind": kind,
            "source": source,
            "scope": "per_licence",
            "code": CODE,
            "data_date": day,
            "source_key": str(ident),
            "source_version": "synthetic",
            "payload": payload,
            "first_seen_at": seen,
            "available_at": seen,
            "computed_at": seen,
            "dependency_ids": dependencies,
            "transform_version": "synthetic",
            "supersedes_id": None,
        }
        digest = horizon_hash_v1(body)
        world.conn.execute(
            horizon_input_versions.insert().values(id=ident, version_hash=digest, **body)
        )
        return ident, digest

    dep, _ = version("ex_rights", MAIRUI, DAY, {"ex_date": str(DAY), "bonus_ratio": "0.2"}, [])
    factor, digest = version(
        "adjust_factor",
        "derived",
        DAY,
        {
            "integrity_audit": {"publication_policy": PUBLICATION_POLICY},
        },
        [dep],
    )
    assert world.read()[PE]["basis"]["share_change_check"] == "unavailable"
    world.conn.execute(
        pipeline_runs.insert().values(
            id=uuid.uuid5(factor, PUBLICATION_STEP),
            kind="daily_batch",
            step=PUBLICATION_STEP,
            run_date=DAY,
            status="ok",
            started_at=seen,
            finished_at=seen,
            stats={
                "user_id": str(world.owner),
                "licence_id": str(world.licence),
                "code": CODE,
                "anchor": str(DAY),
                "version_id": str(factor),
                "version_hash": digest,
            },
        )
    )
    final = world.read()
    assert reason(final, PE) == reason(final, PB) == "share_change_pending"
    assert final[PE]["basis"]["share_change_check"] == "checked"
