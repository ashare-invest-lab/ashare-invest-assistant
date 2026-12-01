"""Synthetic closing-limit receipts through PostgreSQL, the snapshot writer and report reader."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from sqlalchemy import Connection, Engine, insert, select, update

from app.config_files import MarketRulesConfig
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    daily_bars,
    ex_rights_events,
    master_snapshots,
    quotes_snapshot,
    securities,
    security_listing_status_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.strategy import market_rule_versions
from app.db.tables.users import users
from app.features.close_limits import COUNT, DOWN, UP, board_rate, limit_prices
from app.marketdata import daily_snapshot
from app.reports import dimensions

from .test_g_be_dailyreport_p2_pg import _register_material
from .test_g_be_report_wire import CODES, LICENCE, OWNER, _create_database
from .test_g_be_report_wire import database as database

# ruff: noqa: S101
CODE = CODES[0]
D = dt.date(2026, 7, 6)
DATES = [D - dt.timedelta(days=n) for n in range(45, -1, -1)]
OPEN = [day for day in DATES if day.weekday() < 5]
L = dt.date(2024, 1, 2)
REGISTRY = {k: {"unit": u} for k, u in ((UP, "bool"), (DOWN, "bool"), (COUNT, "count"))}


def at(day: dt.date, h: int = 17, m: int = 20) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(h, m), daily_snapshot.BEIJING)


def seed(conn: Connection) -> None:
    conn.execute(
        insert(users).values(
            id=OWNER,
            username="synthetic_limits",
            role="user",
            status="approved",
            password_hash=uuid4().hex,
        )
    )
    conn.execute(
        insert(user_data_licences).values(
            id=LICENCE,
            user_id=OWNER,
            status="active",
            tier="free",
            seal_key_version=1,
            ciphertext=b"",
            licence_hmac=b"",
        )
    )
    conn.execute(
        insert(securities).values(
            code=CODE,
            name="虚构证券",
            type="stock",
            board="main",
            exchange="SH",
            listing_status="listed",
            list_date=L,
            list_date_basis="listing",
            master_as_of=at(L),
            updated_at=at(L),
        )
    )
    conn.execute(insert(watchlist_items).values(user_id=OWNER, security_code=CODE))
    sid = conn.scalar(
        insert(master_snapshots)
        .values(
            source="sse_list",
            url="synthetic",
            trade_date=L,
            fetched_at=at(L),
            sha256="f" * 64,
            parse_status="ok",
        )
        .returning(master_snapshots.c.id)
    )
    stamp = {"code": CODE, "valid_from": L, "recorded_at": at(L), "snapshot_id": sid}
    conn.execute(
        insert(security_listing_status_history).values(
            **stamp, listing_status="listed", reason="exchange_list"
        )
    )
    conn.execute(insert(security_risk_flag_history).values(**stamp, risk_flag=None))
    rules = Path(__file__).resolve().parents[3] / "config" / "market_rules.yaml"
    for segment in MarketRulesConfig.model_validate(yaml.safe_load(rules.read_text())).segments:
        conn.execute(
            insert(market_rule_versions).values(
                effective_from=segment.effective_from,
                rules=segment.model_dump(mode="json"),
                source_note="synthetic rule receipt",
                created_at=at(segment.effective_from, 0, 0),
            )
        )
    conn.execute(insert(trading_calendar), [{"date": day, "is_open": day in OPEN} for day in DATES])
    conn.execute(
        insert(daily_bars),
        [
            {
                "code": CODE,
                "trade_date": day,
                "adj_type": "none",
                "open": 10,
                "high": 11,
                "low": 9,
                "close": 10,
                "volume": 100,
                "amount": 1000,
                "pre_close": 10,
                "source": "mairui",
                "source_licence_id": LICENCE,
                "is_suspended": False,
                "fetched_at": at(day),
            }
            for day in OPEN
        ],
    )


@pytest.fixture
def conn(database: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    monkeypatch.setattr(daily_snapshot, "_utcnow", lambda: at(D, 17, 31))
    with database.connect() as c, c.begin() as tx:
        seed(c)
        yield c
        tx.rollback()


def fields(conn: Connection, day: dt.date = D) -> tuple[UUID | None, dict[str, Any]]:
    sid, _ = daily_snapshot.build_owned_snapshot(conn, OWNER, day, now=at(day, 17, 31))
    body = conn.execute(
        select(data_snapshots.c["items"]).where(data_snapshots.c.id == sid)
    ).scalar_one()
    rows = next(
        (i.get("scalars", []) for i in body["instruments"] if i["security_code"] == CODE), []
    )
    return sid, {r["feature_key"]: r for r in rows}


def bar(conn: Connection, day: dt.date = D, **changes: object) -> None:
    conn.execute(
        update(daily_bars)
        .where(daily_bars.c.code == CODE, daily_bars.c.trade_date == day)
        .values(**changes)
    )


@pytest.mark.parametrize(
    ("close", "up", "down"),
    [
        ("11", True, False),
        ("9", False, True),
        ("10.99", False, False),
        ("9.01", False, False),
    ],
)
def test_cent_equality_and_actual_reader(
    conn: Connection, close: str, up: bool, down: bool
) -> None:
    bar(conn, close=Decimal(close))
    sid, rows = fields(conn)
    assert [rows[k]["value"] for k in (UP, DOWN, COUNT)] == [up, down, int(up)]
    for minute, expected in [(30, None), (31, up)]:
        data = dimensions.load_inputs(conn, OWNER, CODE, D, at(D, 17, minute), registry=REGISTRY)
        assert dimensions.scalar(conn, data, UP)[0] is expected
    assert fields(conn)[0] == sid


@pytest.mark.parametrize(
    ("pc", "upper", "lower"), [("10.05", "11.06", "9.05"), ("0.03", "0.04", "0.02")]
)
def test_tick_rounding(pc: str, upper: str, lower: str) -> None:
    assert limit_prices(Decimal(pc), Decimal(10)) == (Decimal(upper), Decimal(lower))


def test_count_threshold_gap_and_suspension(conn: Connection) -> None:
    for d in OPEN[-20:-17]:
        bar(conn, d, close=11)
    assert fields(conn)[1][COUNT]["value"] == 3
    for d in OPEN[-5:]:
        bar(conn, d, volume=0, is_suspended=True)
    _, rows = fields(conn)
    assert [rows[k]["value"] for k in (UP, DOWN, COUNT)] == [None, None, 3]
    bar(conn, OPEN[-6], is_suspended=True, volume=0)
    assert fields(conn)[1][COUNT]["value"] is None
    bar(conn, OPEN[-6], volume=100, is_suspended=False)
    bar(conn, OPEN[-20], pre_close=None)
    assert fields(conn)[1][COUNT]["basis"]["null_reason"] == "price_missing"
    conn.execute(
        insert(quotes_snapshot).values(
            code=CODE,
            ts=at(D, 14),
            source="mairui",
            source_licence_id=LICENCE,
            volume=100,
            fetched_at=at(D, 14),
        )
    )
    assert fields(conn)[1][COUNT]["basis"]["null_reason"] == "suspension_conflict"


def test_risk_history_effective_date_and_first_seen(conn: Connection) -> None:
    conn.execute(update(security_risk_flag_history).values(risk_flag="st"))
    bar(conn, OPEN[-2], close=Decimal("10.50"))
    bar(conn, close=11)
    rows = fields(conn)[1]
    assert rows[UP]["value"] is True
    assert rows[COUNT]["value"] == 2
    conn.execute(update(security_risk_flag_history).values(recorded_at=at(D, 18)))
    assert fields(conn)[1][UP]["basis"]["null_reason"] == "risk_history_missing"


@pytest.mark.parametrize(("age", "expected"), [(1, None), (5, None), (6, True)])
def test_registered_ipo_sessions(conn: Connection, age: int, expected: bool | None) -> None:
    conn.execute(update(securities).values(list_date=OPEN[-age]))
    bar(conn, close=11)
    assert fields(conn)[1][UP]["value"] is expected


@pytest.mark.parametrize("state", ["relisted", "delisting_period"])
def test_special_listing_day(conn: Connection, state: str) -> None:
    table = security_listing_status_history
    conn.execute(
        update(table).values(
            valid_until=D, listing_status="delisted" if state == "relisted" else "listed"
        )
    )
    sid = conn.scalar(select(master_snapshots.c.id))
    conn.execute(
        insert(table).values(
            code=CODE,
            valid_from=D,
            snapshot_id=sid,
            recorded_at=at(D, 9),
            listing_status="listed" if state == "relisted" else state,
            reason="exchange_list",
        )
    )
    assert fields(conn)[1][UP]["basis"]["null_reason"] == "no_limit"


def test_ex_date_uses_reference_or_gap(conn: Connection) -> None:
    conn.execute(
        insert(ex_rights_events).values(
            code=CODE,
            ex_date=D,
            cash_per_share=1,
            rights_price=0,
            bonus_ratio=0,
            rights_ratio=0,
            source="tdx_gbbq",
            snapshot_sha256="b" * 64,
            registered_at=at(D, 9),
        )
    )
    bar(conn, pre_close=9, close=Decimal("9.90"))
    assert fields(conn)[1][UP]["basis"]["null_reason"] == "ex_rights_reference_unverified"
    _register_material(
        conn,
        kind="ex_rights",
        day=D,
        licence_id=None,
        visible_at=at(D, 9),
        payload={
            "ex_date": str(D),
            "snapshot_sha256": "b" * 64,
            "cash_per_share": "1",
            "bonus_ratio": "0",
            "rights_ratio": "0",
            "rights_price": "0",
        },
    )
    assert fields(conn)[1][UP]["value"] is True
    bar(conn, pre_close=10)
    assert fields(conn)[1][UP]["basis"]["null_reason"] == "ex_rights_reference_conflict"
    bar(conn, pre_close=None)
    assert fields(conn)[1][UP]["value"] is None


@pytest.mark.parametrize(
    ("stamp", "published"),
    [
        (dt.time(17, 9, 59), False),
        (dt.time(17, 10), True),
        (dt.time(17, 30), True),
        (dt.time(17, 30, 1), False),
    ],
)
def test_finality_window(conn: Connection, stamp: dt.time, published: bool) -> None:
    bar(conn, fetched_at=dt.datetime.combine(D, stamp, daily_snapshot.BEIJING))
    assert bool(fields(conn)[1]) is published


@pytest.mark.parametrize("issue", ["unbound", "expired", "other"])
def test_licence_scope(conn: Connection, issue: str) -> None:
    if issue == "expired":
        conn.execute(update(user_data_licences).values(expires_on=D - dt.timedelta(days=1)))
    elif issue == "unbound":
        bar(conn, source_licence_id=None)
    else:
        bar(conn, source_licence_id=UUID(int=404))
    assert not fields(conn)[1]


def test_rule_rates_without_fabricating_exchange_identities() -> None:
    path = Path(__file__).resolve().parents[3] / "config" / "market_rules.yaml"
    segments = MarketRulesConfig.model_validate(yaml.safe_load(path.read_text())).segments
    for rule in segments:
        pct = rule.price_limit_pct
        assert [board_rate(board, "st", pct) for board in ("star", "chinext", "bse")] == [
            20,
            20,
            30,
        ]


def test_late_first_build_is_invisible_and_rerun_keeps_its_clock(
    conn: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = at(D + dt.timedelta(days=1), 9)
    monkeypatch.setattr(daily_snapshot, "_utcnow", lambda: clock)
    first, rows = fields(conn)
    assert dt.datetime.fromisoformat(rows[UP]["available_at"]) == clock
    data = dimensions.load_inputs(conn, OWNER, CODE, D, clock, registry=REGISTRY)
    assert dimensions.scalar(conn, data, UP)[0] is None
    clock += dt.timedelta(hours=1)
    assert fields(conn)[0] == first


def test_previous_snapshot_without_scalars_remains_a_gap(conn: Connection) -> None:
    from app.replay.baseline import manifest_hash

    sid, _ = fields(conn)
    body = conn.scalar(select(data_snapshots.c["items"]).where(data_snapshots.c.id == sid))
    for inst in body["instruments"]:
        inst.pop("scalars", None)
    conn.execute(
        insert(data_snapshots).values(
            id=uuid4(),
            user_id=OWNER,
            purpose="report",
            items=body,
            hash=manifest_hash(body),
            created_at=at(D, 17, 25),
        )
    )
    data = dimensions.load_inputs(conn, OWNER, CODE, D, at(D, 17, 29), registry=REGISTRY)
    assert dimensions.scalar(conn, data, UP)[0] is None


def test_concurrent_first_publication() -> None:
    with contextmanager(_create_database)() as database:
        with database.begin() as c:
            seed(c)
        start = Barrier(2)

        def build() -> UUID | None:
            with database.begin() as c:
                start.wait(timeout=20)
                return fields(c)[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [f.result() for f in [pool.submit(build), pool.submit(build)]]
        assert first == second
        with database.begin() as c:
            assert len(c.scalars(select(data_snapshots.c.id)).all()) == 1
