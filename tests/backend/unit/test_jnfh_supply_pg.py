"""Same-licence supply of Horizon adjustment factors from verified Mairui material (2058).

Disposable loopback PostgreSQL, fictional users and licences, the fictitious codes 999991.SH and
999992.SH and made-up prices. The material enters through the formal write entries only: the
dividend recorder, the sole daily-bar writer and the registration gate. Nothing is fetched.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import delete, func, insert, select, update

from app.db.tables.horizon import horizon_input_versions as versions
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, ex_rights_events, raw_payloads, securities, trading_calendar
from app.db.tables.users import users
from app.features import horizon_adjust_factors as af
from app.ingest.adjusted_events import record_jnfh_events
from app.ingest.adjusted_jnfh_package import (
    JNFH,
    encode_json,
    jnfh_params_hash,
    latest_verified_jnfh_package,
    parse_jnfh_package,
    sha256_hex,
)
from app.ingest.adjusted_jnfh_supply import SupplyRefused, register_jnfh_supply
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars, upsert_mairui_hfq_bar
from app.marketdata.daily_finality import final_at

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CODE, OTHER = "999991.SH", "999992.SH"
USER, OTHER_USER = (UUID(f"00000000-0000-4000-8000-0000000000{n:02d}") for n in (11, 12))
LICENCE, OTHER_LICENCE = (UUID(f"00000000-0000-4000-8000-0000000000{n:02d}") for n in (21, 22))
D10, D11, D12, D13, D14, D15, D16 = (dt.date(2026, 6, d) for d in (10, 11, 12, 13, 14, 15, 16))
DAYS = (D10, D11, D12, D15, D16)
RAW = ((D10, 40), (D11, 40), (D12, 22), (D15, 11), (D16, 12))
HFQ = ((D10, 40), (D11, 40), (D12, 44), (D15, 44), (D16, 48))
EVENT_1 = {"code": CODE, "line": "实施", "sdate": "2026-06-10", "cdate": "2026-06-12", "give": "10", "change": "0", "send": "0"}
EVENT_2 = {"code": CODE, "line": "实施", "sdate": "2026-06-12", "cdate": "2026-06-15", "give": "10", "change": "0", "send": "0"}
FETCHED = dt.datetime(2026, 6, 16, 9, 45, tzinfo=dt.UTC)
SEEN = dt.datetime(2026, 6, 16, 10, 45, tzinfo=dt.UTC)
LATER = dt.datetime(2026, 6, 17, 1, 45, tzinfo=dt.UTC)
MICRO = dt.timedelta(microseconds=1)
TV = "jnfh-supply-v1"
AUDIT = {"ticket": "2058", "material": "fictional"}
SERIES = [(D10, "1"), (D11, "1"), (D12, "2"), (D15, "4"), (D16, "4")]
# One snapshot for the whole package: the package digest of the two events.
PACKAGE = parse_jnfh_package([EVENT_1, EVENT_2], code=CODE, licence_id=LICENCE)[0]
assert len(str(USER)) == 36 and len(str(LICENCE)) == 36


def supply(conn, seen=SEEN, *, user=USER, licence=LICENCE, code=CODE):
    return register_jnfh_supply(conn, user_id=user, licence_id=licence, code=code, seen=seen,
                                transform_version=TV, algo_audit=AUDIT, integrity_audit=AUDIT)


def read(conn, seen=SEEN, *, user=USER, licence=LICENCE, days=DAYS, sha=PACKAGE):
    return af.read_adjustment_factors(conn, user_id=user, licence_id=licence, code=CODE,
                                      dates=list(days), as_of=seen, snapshot_sha256=sha)


def counts(conn, kind=None):
    stmt = select(versions.c.kind, func.count()).where(versions.c.user_id == USER).group_by(versions.c.kind)
    return dict(conn.execute(stmt).all()) if kind is None else conn.scalar(
        select(func.count()).select_from(versions).where(versions.c.user_id == USER, versions.c.kind == kind))


def receipt(conn, rows, *, fetched_at, licence=LICENCE, status="200:processed"):
    body = encode_json(rows)
    return conn.scalar(insert(raw_payloads).values(
        endpoint=JNFH, params_hash=jnfh_params_hash(licence, CODE),
        body=rows, body_hash=sha256_hex(body), status=status, fetched_at=fetched_at, pinned=True,
    ).returning(raw_payloads.c.id))


def world(conn, *, events=(EVENT_1, EVENT_2), raw=RAW, hfq=HFQ) -> UUID:
    for user, licence, tag in ((USER, LICENCE, "a"), (OTHER_USER, OTHER_LICENCE, "b")):
        conn.execute(insert(users).values(id=user, username=f"fictional_2058_{tag}", role="user",
                                          status="approved", password_hash="unused"))
        conn.execute(insert(user_data_licences).values(
            id=licence, user_id=user, provider="mairui", ciphertext=b"x", seal_key_version=1,
            licence_hmac=tag.encode(), tier="free", status="active"))
    conn.execute(insert(securities).values(
        code=CODE, type="stock", name="虚构证券", exchange="SH", listing_status="listed"))
    open_days = {day for day, _ in raw}
    for offset in range((D16 - D10).days + 1):
        day = D10 + dt.timedelta(days=offset)
        conn.execute(insert(trading_calendar).values(date=day, is_open=day in open_days))
    for (day, price), (_, adjusted) in zip(raw, hfq, strict=True):
        price, adjusted = Decimal(price), Decimal(adjusted)
        upsert_daily_bars(conn, DailyBarsResult((DailyBar(
            code=CODE, trade_date=day, adj_type="none", open=price, high=price, low=price, close=price,
            pre_close=None, volume=Decimal(100), amount=price * 100, is_suspended=False),)),
            source="mairui", licence_id=LICENCE, fetched_at=final_at(day))
        upsert_mairui_hfq_bar(conn, DailyBar(
            code=CODE, trade_date=day, adj_type="hfq", open=adjusted, high=adjusted, low=adjusted,
            close=adjusted, pre_close=adjusted, volume=Decimal(100), amount=adjusted * 100,
            is_suspended=False), licence=LICENCE, seen=final_at(day))
    raw_id = receipt(conn, list(events), fetched_at=FETCHED)
    assert record_jnfh_events(conn, list(events), code=CODE, licence_id=LICENCE,
                              raw_payload_id=raw_id, registered_at=FETCHED) == len(events)
    return raw_id


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: SEEN)


def test_same_package_two_events_five_days_one_factor(isolated_pg, clock):  # noqa: F811
    with isolated_pg.begin() as conn:
        raw_id = world(conn)
        result = supply(conn)
        assert [(dt.date.fromisoformat(d), v) for d, v in result.factors] == SERIES
        assert result.package_receipt_id == raw_id and result.trade_dates == DAYS
        assert (len(result.ex_rights_version_ids), len(result.daily_bar_version_ids)) == (2, 5)
        # Every version went through the gate under this licence; none was filled in by hand.
        assert counts(conn) == {"ex_rights": 2, "daily_bar": 5, "adjust_factor": 1}
        rows = conn.execute(select(versions).where(versions.c.user_id == USER).order_by(
            versions.c.kind, versions.c.data_date)).mappings().all()
        assert {r.scope for r in rows} == {"per_licence"}
        assert {r.licence_id for r in rows} == {LICENCE}
        assert {(r.kind, r.source) for r in rows} == {
            ("ex_rights", "mairui_jnfh"), ("daily_bar", "mairui"), ("adjust_factor", "derived")}
        events = {r.data_date: r for r in rows if r.kind == "ex_rights"}
        # First referenceable instant of each event: the later of the announcement's 09:30, the
        # recorder's instant and the origin receipt; here always the receipt.
        for day, row in events.items():
            assert row.first_seen_at == row.available_at == FETCHED
            assert row.payload["snapshot_sha256"] == PACKAGE and row.source_key == PACKAGE
            assert row.payload["ex_date"] == day.isoformat() and row.payload["package_receipt_id"] == str(raw_id)
            assert row.recorded_at >= row.available_at
        bars = [r for r in rows if r.kind == "daily_bar"]
        assert [(r.data_date, r.first_seen_at, r.available_at) for r in bars] == [
            (day, final_at(day), final_at(day)) for day in DAYS]
        assert all(r.payload["adj_type"] == "none" and r.payload["persisted_receipt"] == r.source_version
                   for r in bars)
        factor = next(r for r in rows if r.kind == "adjust_factor")
        assert factor.id == result.factor_version_id
        assert factor.first_seen_at == factor.computed_at == factor.available_at == SEEN
        assert factor.dependency_ids == sorted([*result.ex_rights_version_ids, *result.daily_bar_version_ids])
        assert factor.payload["issues"] == [] and factor.payload["snapshot_sha256"] == PACKAGE
        # The series is what the post-adjusted bars already say: hfq = raw x factor.
        stored = {(day, adj): close for day, adj, close in conn.execute(
            select(daily_bars.c.trade_date, daily_bars.c.adj_type, daily_bars.c.close)
            .where(daily_bars.c.code == CODE)
        ).all()}
        for day, value in SERIES:
            assert stored[(day, "hfq")] == stored[(day, "none")] * Decimal(value)
        # Read back at the same instant, for this licence only. Without an anchor the version
        # claims nothing for the days before its first event; the anchored read covers them.
        bundle = read(conn)
        assert [(dt.date.fromisoformat(f["date"]), f["value"]) for f in bundle.factors] == SERIES[2:]
        assert all(f["available_at"] == SEEN and f["version_id"] == factor.id for f in bundle.factors)
        assert bundle.gaps == [f"{af.MISSING}:{d}" for d in (D10, D11)]
        assert bundle.dependency_ids == factor.dependency_ids
        anchored = af.read_adjustment_factors(conn, user_id=USER, licence_id=LICENCE, code=CODE,
                                              dates=list(DAYS), as_of=SEEN, snapshot_sha256=PACKAGE,
                                              anchor=D16)
        assert [(dt.date.fromisoformat(f["date"]), f["value"]) for f in anchored.factors] == SERIES
        assert anchored.gaps == []
        assert bundle.coverage == {"coverage_start": D10.isoformat(), "coverage_end": D16.isoformat()}
        assert read(conn, SEEN - MICRO).gaps == [f"{af.MISSING}:{d}" for d in (D10, D11, D12, D15, D16)]
        assert read(conn, user=OTHER_USER, licence=OTHER_LICENCE).factors == []
        assert read(conn, licence=None).factors == []
        # The same material read again is the same versions.
        again = supply(conn)
        assert again == result and counts(conn) == {"ex_rights": 2, "daily_bar": 5, "adjust_factor": 1}
        with pytest.raises(SupplyRefused, match="^jnfh_package_unverified$"):
            supply(conn, user=OTHER_USER, licence=OTHER_LICENCE)


def test_retransmission_keeps_the_origin_and_adds_nothing(isolated_pg, clock):  # noqa: F811
    with isolated_pg.begin() as conn:
        raw_id = world(conn)
        first = supply(conn)
        again_id = receipt(conn, [EVENT_2, EVENT_1], fetched_at=LATER)
        assert record_jnfh_events(conn, [EVENT_2, EVENT_1], code=CODE, licence_id=LICENCE,
                                  raw_payload_id=again_id, registered_at=LATER) == 0
        package = latest_verified_jnfh_package(conn, code=CODE, licence_id=LICENCE, seen=LATER + dt.timedelta(hours=1))
        assert package is not None and package.receipt_id == raw_id
        later = supply(conn, LATER + dt.timedelta(hours=1))
        assert later.factor_version_id == first.factor_version_id
        assert later.ex_rights_version_ids == first.ex_rights_version_ids
        assert counts(conn) == {"ex_rights": 2, "daily_bar": 5, "adjust_factor": 1}


@pytest.mark.parametrize(("damage", "reason"), [
    ("licence", "licence_unavailable"),
    ("security", "security_unknown"),
    ("unprocessed", "jnfh_package_unverified"),
    ("misbound", "jnfh_package_unverified"),
    ("parallel", "jnfh_package_conflict"),
    ("calendar", "materials_not_reconciled"),
    ("ratio", "materials_not_reconciled"),
    ("prior_close", "materials_not_reconciled"),
])
def test_refusals_leave_nothing_behind(isolated_pg, clock, damage, reason):  # noqa: F811
    with isolated_pg.begin() as conn:
        raw_id = world(conn)
        if damage == "licence":
            conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                         .values(status="paused_by_admin"))
        elif damage == "security":
            conn.execute(delete(securities).where(securities.c.code == CODE))
        elif damage == "unprocessed":
            conn.execute(update(raw_payloads).where(raw_payloads.c.id == raw_id).values(status="attempted"))
        elif damage == "misbound":
            other = receipt(conn, [EVENT_1], fetched_at=FETCHED - MICRO, licence=OTHER_LICENCE)
            conn.execute(update(ex_rights_events).where(ex_rights_events.c.source_licence_id == LICENCE)
                         .values(raw_payload_id=other))
        elif damage == "parallel":
            receipt(conn, [EVENT_1], fetched_at=FETCHED)
        elif damage == "calendar":
            conn.execute(delete(trading_calendar).where(trading_calendar.c.date == D13))
        elif damage == "ratio":
            conn.execute(update(daily_bars).where(daily_bars.c.adj_type == "hfq", daily_bars.c.trade_date == D16)
                         .values(close=Decimal(60)))
        elif damage == "prior_close":
            conn.execute(delete(daily_bars).where(daily_bars.c.adj_type == "none", daily_bars.c.trade_date == D11))
        with pytest.raises(SupplyRefused, match=f"^{reason}$"):
            supply(conn)
        assert conn.scalar(select(func.count()).select_from(versions).where(versions.c.user_id == USER)) == 0


def test_nothing_before_the_package_exists(isolated_pg, clock):  # noqa: F811
    with isolated_pg.begin() as conn:
        world(conn)
        with pytest.raises(SupplyRefused, match="^jnfh_package_unverified$"):
            supply(conn, FETCHED - MICRO)
        assert conn.scalar(select(func.count()).select_from(versions).where(versions.c.user_id == USER)) == 0
        assert supply(conn).factor_version_id
        # The raw bars are the licence's own: another licence's bar is never used.
        assert conn.scalar(select(func.count()).select_from(daily_bars).where(
            daily_bars.c.source_licence_id != LICENCE)) == 0


def test_registered_material_is_proved_again_on_every_use(isolated_pg, clock):  # noqa: F811
    with isolated_pg.begin() as conn:
        world(conn)
        first = supply(conn)
        factor = conn.execute(select(versions).where(versions.c.id == first.factor_version_id)).mappings().one()
        # A registered event that no longer matches the stored event stops being readable.
        conn.execute(update(ex_rights_events).where(ex_rights_events.c.ex_date == D12).values(cash_per_share=Decimal("5")))
        assert read(conn).gaps == [f"{af.MISSING}:{d}" for d in DAYS]
        # The stored event no longer matches its package, so the package itself stops verifying.
        with pytest.raises(SupplyRefused, match="^jnfh_package_unverified$"):
            supply(conn)
        # A licence that is no longer usable supplies nothing, and its proof no longer holds.
        conn.execute(update(ex_rights_events).where(ex_rights_events.c.ex_date == D12).values(cash_per_share=Decimal("0")))
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE).values(status="paused_by_admin"))
        with pytest.raises(SupplyRefused, match="^licence_unavailable$"):
            supply(conn)
        assert read(conn).gaps == [f"{af.MISSING}:{d}" for d in DAYS]
        assert conn.execute(select(versions.c.id).where(versions.c.id == factor.id)).one()
        assert counts(conn, "adjust_factor") == 1


def test_gate_scope_and_the_old_legal_comparison(isolated_pg):  # noqa: F811
    def row(kind: str, source: str, scope: str) -> SimpleNamespace:
        return SimpleNamespace(kind=kind, source=source, scope=scope)

    assert af._legal_source(row("ex_rights", "tdx_gbbq", "public")) is True
    assert af._legal_source(row("ex_rights", "fake", "synthetic")) is True
    assert af._legal_source(row("ex_rights", "mairui_jnfh", "per_licence")) is True
    assert af._legal_source(row("daily_bar", "mairui", "per_licence")) is True
    assert af._legal_source(row("ex_rights", "mairui_jnfh", "public")) is False
    assert af._legal_source(row("ex_rights", "mairui_jnfh", "synthetic")) is False
    assert af._legal_source(row("ex_rights", "mairui", "per_licence")) is False
    assert af._legal_source(row("ex_rights", "tdx_gbbq", "synthetic")) is False
    assert af._legal_source(row("ex_rights", "fake", "per_licence")) is False
    assert not hasattr(af, "_register_version_at")
    with isolated_pg.begin() as conn:
        conn.execute(insert(users).values(id=USER, username="fictional_2058_a", role="user",
                                          status="approved", password_hash="unused"))
        conn.execute(insert(user_data_licences).values(
            id=LICENCE, user_id=USER, provider="mairui", ciphertext=b"x", seal_key_version=1,
            licence_hmac=b"a", tier="free", status="active"))
        # The gate refuses an unproved Mairui JNFH event before anything is stored.
        with pytest.raises(ValueError, match="^dependency_proof$"):
            af.register_version_at(
                conn, user_id=USER, licence_id=LICENCE, kind="ex_rights", source="mairui_jnfh", code=CODE,
                data_date=D12, source_key=PACKAGE, source_version="a" * 64, transform_version="identity-v1",
                payload={"code": CODE, "ex_date": D12.isoformat(), "cash_per_share": "0", "rights_price": "0",
                         "bonus_ratio": "1", "rights_ratio": "0", "snapshot_sha256": PACKAGE,
                         "event_snapshot_sha256": "a" * 64, "raw_payload_id": str(USER), "package_receipt_id": str(USER)},
                first_seen_at=FETCHED, available_at=FETCHED)
        with pytest.raises(ValueError, match="^dependency_source$"):
            af.register_version_at(
                conn, user_id=USER, licence_id=LICENCE, kind="ex_rights", source="mairui", code=CODE,
                data_date=D12, source_key=PACKAGE, source_version="a" * 64, transform_version="identity-v1",
                payload={"code": CODE}, first_seen_at=FETCHED, available_at=FETCHED)
        with pytest.raises(ValueError, match="^dependency_visibility_unknown$"):
            af.register_version_at(
                conn, user_id=USER, licence_id=LICENCE, kind="daily_bar", source="mairui", code=CODE,
                data_date=D10, source_key="none", source_version="a" * 64, transform_version="identity-v1",
                payload={"code": CODE, "adj_type": "none", "trade_date": D10.isoformat(), "close": "40"},
                first_seen_at=FETCHED, available_at=FETCHED - MICRO)
        bar = af.register_version_at(
            conn, user_id=USER, licence_id=LICENCE, kind="daily_bar", source="mairui", code=CODE,
            data_date=D10, source_key="none", source_version="a" * 64, transform_version="identity-v1",
            payload={"code": CODE, "adj_type": "none", "trade_date": D10.isoformat(), "close": "40"},
            first_seen_at=FETCHED, available_at=FETCHED)
        assert af.register_version_at(
            conn, user_id=USER, licence_id=LICENCE, kind="daily_bar", source="mairui", code=CODE,
            data_date=D10, source_key="none", source_version="a" * 64, transform_version="identity-v1",
            payload={"code": CODE, "adj_type": "none", "trade_date": D10.isoformat(), "close": "40"},
            first_seen_at=FETCHED, available_at=FETCHED) == bar
        assert conn.scalar(select(func.count()).select_from(versions)) == 1


def test_guards_of_the_entry(isolated_pg, clock, monkeypatch):  # noqa: F811
    from app.ingest import adjusted_jnfh_supply as entry

    # Refused before anything is read: no instant with a zone, or not a SH or SZ code.
    with pytest.raises(SupplyRefused, match="^timezone_required$"):
        register_jnfh_supply(None, user_id=USER, licence_id=LICENCE, code=CODE,
                             seen=dt.datetime(2026, 6, 16, 10, 45), transform_version=TV,
                             algo_audit=AUDIT, integrity_audit=AUDIT)
    with isolated_pg.connect() as conn:
        with pytest.raises(SupplyRefused, match="^code_invalid$"):
            supply(conn, code="920991.BJ")
        assert entry._latest_digests(conn, code=CODE, licence_id=LICENCE, seen=SEEN) == []
    assert entry._text(None) is None and entry._text(Decimal("40.0000")) == "40.0000"
    with pytest.raises(SupplyRefused, match="^reference_bar_invalid$"):
        entry._text(Decimal("NaN"))
    with isolated_pg.begin() as conn:
        world(conn)
        bars = entry._raw_bars

        def without_one_day(db, **kwargs):
            return {day: bar for day, bar in bars(db, **kwargs).items() if day != D15}

        monkeypatch.setattr(entry, "_raw_bars", without_one_day)
        with pytest.raises(SupplyRefused, match="^reference_bar_required$"):
            supply(conn)
        monkeypatch.setattr(entry, "_raw_bars", bars)
        produce = entry.produce_adjust_factors

        def refuses(*args, **kwargs):
            raise ValueError("synthetic_producer_refusal")

        monkeypatch.setattr(entry, "produce_adjust_factors", refuses)
        # A refusal that is not this entry's own word is still a refusal, and still writes nothing.
        with pytest.raises(SupplyRefused, match="^synthetic_producer_refusal$"):
            supply(conn)
        assert conn.scalar(select(func.count()).select_from(versions).where(versions.c.user_id == USER)) == 0
        monkeypatch.setattr(entry, "produce_adjust_factors", produce)
        assert supply(conn).factor_version_id
