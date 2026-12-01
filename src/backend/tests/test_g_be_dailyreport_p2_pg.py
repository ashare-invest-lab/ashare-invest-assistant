"""PIT adjustment evidence through the real owned snapshot and report reader."""

# ruff: noqa: S101

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Connection, insert, select, update

from app.db.tables.horizon import horizon_input_versions
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.reviews import data_snapshots
from app.features import horizon_adjust_factors as adjustments
from app.marketdata import daily_snapshot
from app.reports import dimensions

from .test_g_be_report_wire import CODES, DAY, LICENCE, OWNER, at, report_body
from .test_g_be_report_wire import database as database
from .test_g_be_report_wire import world as world

CODE = CODES[0]
FIRST = DAY - dt.timedelta(days=2)
SHA = "a" * 64
STAMP = at(17, 20)


def _register_material(
    conn: Connection,
    *,
    kind: str,
    day: dt.date,
    payload: dict[str, str],
    visible_at: dt.datetime,
    licence_id: uuid.UUID | None,
    owner: uuid.UUID = OWNER,
) -> uuid.UUID:
    rights = kind == "ex_rights"
    values = {
        "user_id": owner,
        "licence_id": licence_id,
        "kind": kind,
        "source": "tdx_gbbq" if rights else "mairui",
        "scope": "public" if licence_id is None else "per_licence",
        "code": CODE,
        "data_date": day,
        "source_key": payload["snapshot_sha256"] if rights else "none",
        "source_version": "fixture",
        "transform_version": "identity",
        "payload": {"persisted_receipt": "fictional", **payload},
        "dependency_ids": [],
        "first_seen_at": visible_at,
        "available_at": visible_at,
    }
    identifier = uuid.uuid4()
    conn.execute(insert(horizon_input_versions).values(
        id=identifier, version_hash=adjustments.horizon_hash_v1(values), **values
    ))
    return identifier


def _split_terms(sha: str = SHA) -> dict[str, str]:
    return {
        "snapshot_sha256": sha, "ex_date": DAY.isoformat(), "cash_per_share": "0",
        "bonus_ratio": "1", "rights_price": "0", "rights_ratio": "0",
    }


def _seed_split(
    conn: Connection, *, event_seen: dt.datetime | None = None,
    reference_seen: dt.datetime | None = None, licence_id: uuid.UUID = LICENCE,
    reference_receipt: str = "fictional",
) -> tuple[uuid.UUID, uuid.UUID]:
    conn.execute(
        insert(trading_calendar),
        [
            {"date": FIRST, "is_open": True},
            {"date": FIRST + dt.timedelta(days=1), "is_open": False},
        ],
    )
    reference_at = dt.datetime.combine(FIRST, dt.time(17, 10), daily_snapshot.BEIJING)
    conn.execute(
        insert(daily_bars).values(
            code=CODE, trade_date=FIRST, adj_type="none", open=19, high=22, low=18, close=20,
            source="mairui", source_licence_id=LICENCE, is_suspended=False, fetched_at=reference_at,
        )
    )
    reference = _register_material(
        conn, kind="daily_bar", day=FIRST, visible_at=reference_seen or reference_at,
        licence_id=licence_id,
        payload={
            "adj_type": "none", "trade_date": FIRST.isoformat(), "close": "20",
            "persisted_receipt": reference_receipt,
        },
    )
    event = _register_material(
        conn, kind="ex_rights", day=DAY, visible_at=event_seen or at(9, 0), licence_id=None,
        payload=_split_terms(),
    )
    return event, reference


def _produce(
    conn: Connection, event: uuid.UUID, reference: uuid.UUID, licence_id: uuid.UUID = LICENCE
) -> uuid.UUID:
    return adjustments.produce_adjust_factors(
        conn, user_id=OWNER, licence_id=licence_id, code=CODE, trade_dates=[FIRST, DAY],
        ex_rights_version_ids=[event], daily_bar_version_ids=[reference],
        transform_version="p2-fixture", algo_audit={"fixture": "split"},
        integrity_audit={"fixture": "versioned"},
    )


def _instrument(conn: Connection, snapshot_id: uuid.UUID | None) -> dict[str, Any]:
    assert snapshot_id is not None
    body = conn.execute(
        select(data_snapshots.c["items"]).where(data_snapshots.c.id == snapshot_id)
    ).scalar_one()
    return next(row for row in body["instruments"] if row["security_code"] == CODE)


def _report_frame(conn: Connection, now: dt.datetime | None = None) -> dict[str, Any]:
    return dimensions.load_inputs(
        conn, OWNER, CODE, DAY, now or dt.datetime.now(dt.UTC), registry={}
    )["frame"]


def test_snapshot_projects_pit_factors_and_report_prices(
    world: Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    event, reference = _seed_split(world)
    monkeypatch.setattr(adjustments, "_persisted_at", lambda _: STAMP)
    clock = at(17, 19)
    monkeypatch.setattr(daily_snapshot, "_utcnow", lambda: clock)
    version_id = _produce(world, event, reference)
    before, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=clock)
    assert not _instrument(world, before).get("factors")
    assert _report_frame(world, clock)["series"]["f.close_qfq"] == [None, None]

    clock = STAMP
    snapshot, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=STAMP)
    body = _instrument(world, snapshot)
    stamp_iso = STAMP.astimezone(dt.UTC).isoformat()
    assert body["factors"] == [
        {"date": FIRST.isoformat(), "value": "1", "available_at": stamp_iso},
        {"date": DAY.isoformat(), "value": "2", "available_at": stamp_iso},
    ]
    assert body["factor_evidence"]["version_ids"] == [str(version_id)]
    assert body["factor_evidence"]["snapshot_sha256"] == SHA
    frame = _report_frame(world, at(18, 0))
    assert frame["series"]["f.close_qfq"] == [Decimal(10), Decimal(11)]
    assert frame["series"]["f.high_qfq"] == [Decimal(11), Decimal(11)]
    assert frame["series"]["f.low_qfq"] == [Decimal(9), Decimal(10)]
    assert daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=at(17, 21))[0] == snapshot
    assert daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=at(17, 19))[0] == before
    assert _report_frame(world, at(17, 19))["series"]["f.close_qfq"] == [None, None]


@pytest.mark.parametrize("late_material", ["event", "reference"])
def test_snapshot_produces_after_registered_inputs_become_visible(
    world: Connection, monkeypatch: pytest.MonkeyPatch, late_material: str,
) -> None:
    released = at(17, 21)
    event, reference = _seed_split(
        world, event_seen=released if late_material == "event" else None,
        reference_seen=released if late_material == "reference" else None,
    )
    clock = STAMP
    monkeypatch.setattr(adjustments, "_persisted_at", lambda _: clock)
    monkeypatch.setattr(daily_snapshot, "_utcnow", lambda: clock)
    before, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY)
    assert not _instrument(world, before).get("factors")
    assert world.execute(select(horizon_input_versions.c.id).where(
        horizon_input_versions.c.kind == "adjust_factor"
    )).all() == []

    clock = released
    snapshot, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY)
    version = world.execute(select(horizon_input_versions).where(
        horizon_input_versions.c.kind == "adjust_factor"
    )).one()
    assert version.available_at == released
    assert set(version.dependency_ids) == {event, reference}
    assert _instrument(world, snapshot)["factor_evidence"]["version_ids"] == [str(version.id)]
    assert daily_snapshot.build_owned_snapshot(world, OWNER, DAY)[0] == snapshot

    report = report_body(world)
    stock = next(row for row in report["stocks"] if row["security_code"] == CODE)
    analysis = world.execute(
        select(data_snapshots.c["items"])
        .where(data_snapshots.c.id == uuid.UUID(stock["analysis_snapshot_id"]))
    ).scalar_one()
    assert analysis["sources"][0]["id"] == str(snapshot)
    evidence = {item["key"]: item["value"] for item in analysis["evidence"]}
    assert {key: Decimal(evidence[key]) for key in ("f.close_qfq", "f.high_qfq", "f.low_qfq")} == {
        "f.close_qfq": Decimal(11), "f.high_qfq": Decimal(11), "f.low_qfq": Decimal(10),
    }


def test_wrong_licence_or_conflicting_event_cannot_supply_report_prices(
    world: Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_licence = uuid.UUID(int=999)
    event, reference = _seed_split(world, licence_id=other_licence)
    monkeypatch.setattr(adjustments, "_persisted_at", lambda _: STAMP)
    _produce(world, event, reference, other_licence)
    before, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=STAMP)
    assert not _instrument(world, before).get("factors")

    owned = _register_material(
        world, kind="daily_bar", day=FIRST, visible_at=at(17, 18), licence_id=LICENCE,
        payload={"adj_type": "none", "trade_date": FIRST.isoformat(), "close": "20"},
    )
    _produce(world, event, owned)
    qualified, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=STAMP)
    assert _instrument(world, qualified)["factors"]

    _register_material(
        world, kind="ex_rights", day=DAY, visible_at=at(17, 21), licence_id=None,
        payload=_split_terms("b" * 64),
    )
    conflict, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=at(17, 21))
    assert not _instrument(world, conflict).get("factors")
    assert daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=STAMP)[0] == qualified


def test_factor_package_cannot_reuse_reference_without_a_receipt(
    world: Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    event, reference = _seed_split(world, reference_receipt="\t\n")
    monkeypatch.setattr(adjustments, "_persisted_at", lambda _: STAMP)
    _produce(world, event, reference)
    snapshot, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY, now=STAMP)
    assert not _instrument(world, snapshot).get("factors")


@pytest.mark.parametrize(
    ("count", "hole", "expected"),
    [(27, False, None), (28, False, Decimal("52.56")), (28, True, None)],
)
def test_report_rsi_requires_28_visible_prices_with_no_open_day_gap(
    world: Connection, monkeypatch: pytest.MonkeyPatch,
    count: int, hole: bool, expected: Decimal | None,
) -> None:
    # The adjusted closes alternate 10, 11. The split halves the price basis on D.
    days = [DAY - dt.timedelta(days=i) for i in reversed(range(count))]
    bars = []
    for index, day in enumerate(days[:-1]):
        world.execute(insert(trading_calendar).values(date=day, is_open=True))
        if hole and index == 2:
            continue
        close = 2 * (10 + index % 2)
        bars.append({
            "code": CODE, "trade_date": day, "adj_type": "none",
            "open": close, "high": close, "low": close, "close": close,
            "source": "mairui", "source_licence_id": LICENCE, "is_suspended": False,
            "fetched_at": dt.datetime.combine(day, dt.time(17, 10), daily_snapshot.BEIJING),
        })
    world.execute(insert(daily_bars), bars)
    current_close = 10 + (count - 1) % 2
    world.execute(
        update(daily_bars).where(daily_bars.c.code == CODE, daily_bars.c.trade_date == DAY)
        .values(open=current_close, high=current_close, low=current_close, close=current_close)
    )
    previous = bars[-1]
    _register_material(
        world, kind="daily_bar", day=days[-2], visible_at=previous["fetched_at"],
        licence_id=LICENCE,
        payload={"adj_type": "none", "trade_date": days[-2].isoformat(),
                 "close": str(previous["close"])},
    )
    _register_material(
        world, kind="ex_rights", day=DAY, visible_at=at(9, 0), licence_id=None,
        payload=_split_terms(),
    )
    monkeypatch.setattr(adjustments, "_persisted_at", lambda _: STAMP)
    monkeypatch.setattr(daily_snapshot, "_utcnow", lambda: STAMP)
    snapshot, _ = daily_snapshot.build_owned_snapshot(world, OWNER, DAY)
    assert _instrument(world, snapshot)["factors"]
    frame = _report_frame(world, at(18, 0))
    assert frame["features"]["f.rsi14"] == expected
