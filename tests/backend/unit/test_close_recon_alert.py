"""隔离 PostgreSQL 测试，仅写入虚构对账记录和行情夹具。"""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import Mock

import psycopg
import pytest
from app.auth.service import BEIJING
from app.db.tables.market import (
    daily_bars,
    master_runs,
    master_snapshots,
    security_reconciliation_diffs,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.licences import ingest_status
from app.marketdata.close_recon_alert import close_recon_alerts
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, func, insert, select, text
from sqlalchemy.engine import make_url

DAY = dt.date(2026, 11, 12)
CODES = tuple(f"600{i:03}.SH" for i in range(1, 13))
STEP = "daily_bars.close_recon"


@pytest.fixture(scope="module")
def world(pg_url: str) -> Iterator[Engine]:
    url = make_url(pg_url)
    assert url.host in {"127.0.0.1", "localhost", "::1", "postgres"}
    name = "close_recon_test_" + uuid.uuid4().hex
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False),
        autocommit=True,
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE SCHEMA app"))
                conn.execute(text("CREATE SCHEMA market"))
                for table in (
                    pipeline_runs,
                    trading_calendar,
                    daily_bars,
                    master_runs,
                    master_snapshots,
                    security_reconciliation_diffs,
                ):
                    table.create(conn)
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def conn(world: Engine) -> Iterator[Connection]:
    with world.connect() as conn:
        yield conn


def clock(time: str, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.fromisoformat(time), BEIJING).astimezone(
        dt.UTC
    )


def record(
    conn: Connection,
    slot: str = "17:40",
    *,
    day: dt.date = DAY,
    owner: int = 1,
    expected: int = 8,
    missing: tuple[str, ...] = (),
    first_missing: tuple[str, ...] | None = None,
    suspended: tuple[str, ...] = (),
    bj_gate: tuple[str, ...] = (),
    unavailable: str | None = None,
) -> None:
    instant = clock(slot, day)
    present = (
        0 if unavailable else expected - len(missing) - len(suspended) - len(bj_gate)
    )
    conn.execute(
        insert(pipeline_runs).values(
            kind="daily_batch",
            step=STEP,
            run_date=day,
            started_at=instant,
            finished_at=instant,
            status="skipped" if unavailable else "partial" if missing else "ok",
            error=unavailable,
            stats={
                "user_id": str(uuid.UUID(int=owner)),
                "slot": slot,
                "checked_at": instant.astimezone(BEIJING).isoformat(),
                "expected": expected,
                "present": present,
                "missing": sorted(missing),
                "suspended": list(suspended),
                "bj_gate": list(bj_gate),
                "unavailable": unavailable,
                "first_missing": list(first_missing)
                if first_missing is not None
                else None,
                "filled": sorted(set(first_missing or ()) - set(missing)),
                "still_missing": sorted(set(first_missing or ()) & set(missing)),
            },
        )
    )


def message(conn: Connection, time: str) -> str:
    (alert,) = close_recon_alerts(conn, clock(time))
    assert alert["level"] == "warning"
    assert alert["key"] == STEP
    result = alert["message"]
    assert not re.search(r"\d{6}\.(?:SH|SZ|BJ)", result, re.IGNORECASE)
    assert not re.search(
        r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", result, re.IGNORECASE
    )
    return result


@pytest.mark.parametrize(
    ("suspended", "suffix"), [((), ""), (CODES[2:3], "，单列 1 项")]
)
def test_first_check_gap(
    conn: Connection, suspended: tuple[str, ...], suffix: str
) -> None:
    record(conn, missing=CODES[:2], suspended=suspended)
    assert message(conn, "17:44") == f"{DAY} 17:40 收盘对账（1 人）：缺 2{suffix}"


@pytest.mark.parametrize(
    ("missing", "bj_gate", "detail"),
    [
        ((), (), "已补齐（17:40 缺 2）"),
        ((), ("920001.BJ",), "已补齐（17:40 缺 2），单列 1 项"),
        (CODES[:1], ("920001.BJ",), "仍缺 1；17:40 缺 2，已补齐 1，单列 1 项"),
    ],
)
def test_recheck_replaces_first_slot(
    conn: Connection, missing: tuple[str, ...], bj_gate: tuple[str, ...], detail: str
) -> None:
    record(conn, missing=CODES[:2])
    record(conn, owner=2, missing=CODES[2:3])
    record(
        conn,
        "19:00",
        expected=8 + len(bj_gate),
        missing=missing,
        first_missing=CODES[:2],
        bj_gate=bj_gate,
    )
    assert message(conn, "19:04") == f"{DAY} 19:00 收盘复检（1 人）：{detail}"


def test_complete_without_gap(conn: Connection) -> None:
    conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
    record(conn)
    assert close_recon_alerts(conn, clock("17:46")) == []
    record(conn, "19:00", first_missing=())
    assert close_recon_alerts(conn, clock("19:06")) == []


@pytest.mark.parametrize(
    ("time", "is_open", "has_first", "missed"),
    [
        ("17:44:59", True, False, None),
        ("17:45", True, False, "17:40 收盘对账"),
        ("17:46", True, False, "17:40 收盘对账"),
        ("19:04:59", True, True, None),
        ("19:05", True, False, "19:00 收盘复检"),
        ("19:06", True, True, "19:00 收盘复检"),
        ("19:06", False, False, None),
    ],
)
def test_missed_slot(
    conn: Connection, time: str, is_open: bool, has_first: bool, missed: str | None
) -> None:
    conn.execute(insert(trading_calendar).values(date=DAY, is_open=is_open))
    if has_first:
        record(conn, missing=CODES[:2] if missed else ())
    if missed:
        assert message(conn, time) == f"{DAY} {missed}漏检：后台未按时运行"
    else:
        assert close_recon_alerts(conn, clock(time)) == []


def test_latest_day_within_beijing_lookback(conn: Connection) -> None:
    record(conn, day=DAY - dt.timedelta(days=4), missing=CODES[:1])
    record(conn, day=DAY + dt.timedelta(days=1), missing=CODES[:1])
    assert close_recon_alerts(conn, clock("02:00")) == []
    boundary = DAY - dt.timedelta(days=3)
    record(conn, "19:00", day=boundary, missing=CODES[:1])
    assert message(conn, "02:00") == (
        f"{boundary} 19:00 收盘复检（1 人）：仍缺 1；17:40 缺 0，已补齐 0"
    )
    recent = DAY - dt.timedelta(days=2)
    record(conn, day=recent, missing=CODES[1:2])
    assert message(conn, "02:00") == f"{recent} 17:40 收盘对账（1 人）：缺 1"
    record(conn, day=DAY - dt.timedelta(days=1))
    assert close_recon_alerts(conn, clock("02:00")) == []


def test_aggregate_counts_by_user_without_listing_codes(conn: Connection) -> None:
    record(conn, owner=1, expected=12, missing=CODES[5:])
    record(conn, owner=2, expected=8, missing=CODES[:7])
    assert message(conn, "17:44") == f"{DAY} 17:40 收盘对账（2 人）：缺 14"


def test_summarizes_suspension_and_unavailable_licences_without_gaps(
    conn: Connection,
) -> None:
    record(conn, suspended=CODES[:1])
    record(conn, owner=2, expected=2, unavailable="licence_unavailable")
    record(conn, owner=3, expected=4, unavailable="licence_unavailable")
    assert message(conn, "17:44") == (
        f"{DAY} 17:40 收盘对账（3 人）：无缺口，单列 3 项"
    )


def test_bj_gate_alone_is_reported(conn: Connection) -> None:
    record(conn, "19:00", first_missing=(), bj_gate=("920001.BJ",))
    assert message(conn, "19:04") == (
        f"{DAY} 19:00 收盘复检（1 人）：无缺口，单列 1 项"
    )


def test_unknown_calendar_is_reported_without_missed_slot(conn: Connection) -> None:
    record(conn, expected=0, unavailable="calendar_unknown")
    record(conn, owner=2, expected=0, unavailable="calendar_unknown")
    assert message(conn, "19:06") == (
        f"{DAY} 17:40 收盘对账（2 人）：无缺口，单列 2 项"
    )


def test_alert_is_read_only(conn: Connection) -> None:
    record(conn, missing=CODES[:1])
    # 只给隔离库写入一条虚构行情，作为行数检查的夹具。
    conn.execute(
        insert(daily_bars).values(code=CODES[1], trade_date=DAY, source="fake")
    )
    runs = select(func.count()).select_from(pipeline_runs)
    bars = select(func.count()).select_from(daily_bars)
    before = (conn.scalar(runs), conn.scalar(bars))
    assert before == (1, 1)
    assert message(conn, "17:44") == f"{DAY} 17:40 收盘对账（1 人）：缺 1"
    assert (conn.scalar(runs), conn.scalar(bars)) == before


def test_ingest_status_orders_close_recon_before_master_warning(
    conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    record(conn, missing=CODES[:2])
    conn.execute(
        insert(security_reconciliation_diffs).values(
            kind="vendor_unknown",
            source="cninfo",
            security_code=CODES[2],
            first_seen_on=DAY,
            last_seen_on=DAY,
        )
    )
    monkeypatch.setattr(ingest_status, "now_utc", lambda: clock("17:44"))
    monkeypatch.setattr(
        ingest_status.service, "ingest_licences", Mock(return_value=([], False))
    )
    for name, value in [
        ("_leader", None),
        ("_oldest_queued", {}),
        ("_errors_24h", []),
        ("_used_last_minute", 0),
        ("_ip_alerts_24h", 0),
    ]:
        monkeypatch.setattr(ingest_status, name, Mock(return_value=value))
    rds = Mock()
    rds.get.return_value = None
    rds.exists.return_value = 0
    master = SimpleNamespace(vendor_stale_alert_days=1, field_mismatch_alert_rows=1)
    settings = SimpleNamespace(
        ingest_heartbeat_key="synthetic:heartbeat",
        ingest_paused_key="synthetic:paused",
        ingest_stale_after_s=120,
        business=SimpleNamespace(securities=SimpleNamespace(master=master)),
    )

    alerts = ingest_status.build(conn, rds, settings)["alerts"]
    assert [alert["key"] for alert in alerts] == [STEP, "master.vendor_unknown"]
    assert alerts[0] == {
        "level": "warning",
        "key": STEP,
        "message": f"{DAY} 17:40 收盘对账（1 人）：缺 2",
    }
