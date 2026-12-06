"""隔离 PostgreSQL 测试，仅写入虚构对账记录和行情夹具。"""

from __future__ import annotations

import datetime as dt
import logging
import re
import smtplib
import socket
import uuid
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import psycopg
import pytest
from app.auth import deps
from app.auth.service import BEIJING
from app.db.tables.licences import user_data_licence_holds as holds
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import (
    daily_bars,
    master_runs,
    master_snapshots,
    security_reconciliation_diffs,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.licences import ingest_status
from app.marketdata import close_recon
from app.marketdata.close_recon_alert import close_recon_alerts
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, insert, select, text, update
from sqlalchemy.engine import make_url

from tests.backend.api_app.conftest import backend, clean_env, make_settings  # noqa: F401
from tests.backend.api_app.test_admin_users_patch_t_b150 import offline_client  # noqa: F401

DAY = dt.date(2026, 11, 12)
CODES = tuple(f"600{i:03}.SH" for i in range(1, 13))
SYNTHETIC_CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")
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
                    users,
                    holds,
                    pipeline_runs,
                    trading_calendar,
                    daily_bars,
                    master_runs,
                    master_snapshots,
                    security_reconciliation_diffs,
                ):
                    table.create(conn)
                # Only the status projection exists here, never a credential table.
                conn.execute(text("""
                    CREATE TABLE app.user_data_licence_status (
                        id uuid PRIMARY KEY, user_id uuid, status text, created_at timestamptz,
                        paused_until timestamptz, expires_on date, deleted_at timestamptz
                    )
                """))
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
    started_at: dt.datetime | None = None,
    checked_at: dt.datetime | None = None,
) -> None:
    instant = checked_at or clock(slot, day)
    present = (
        0 if unavailable else expected - len(missing) - len(suspended) - len(bj_gate)
    )
    conn.execute(
        insert(pipeline_runs).values(
            kind="daily_batch",
            step=STEP,
            run_date=day,
            started_at=started_at or instant,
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
                "filled": []
                if unavailable
                else sorted(set(first_missing or ()) - set(missing)),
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
    record(conn, owner=2)
    record(
        conn,
        "19:00",
        expected=8 + len(bj_gate),
        missing=missing,
        first_missing=CODES[:2],
        bj_gate=bj_gate,
    )
    assert message(conn, "19:04") == f"{DAY} 19:00 收盘复检（1 人）：{detail}"


@pytest.mark.parametrize("unavailable", ["licence_unavailable", "calendar_unknown"])
def test_recheck_skipped_after_first_gap_is_not_filled(
    conn: Connection, unavailable: str
) -> None:
    record(conn, missing=SYNTHETIC_CODES[:2])
    record(conn, "19:00", first_missing=SYNTHETIC_CODES[:2], unavailable=unavailable)

    result = message(conn, "19:04")
    assert "已补齐（" not in result
    assert "复检未完成 1 人" in result
    assert result == (
        f"{DAY} 19:00 收盘复检（1 人）：复检未完成 1 人（17:40 缺 2，已补齐 0），单列 1 项"
    )


def test_recheck_reports_remaining_gaps_and_skipped_users(conn: Connection) -> None:
    record(conn, missing=SYNTHETIC_CODES[:2])
    record(conn, owner=2, missing=SYNTHETIC_CODES[2:])
    record(
        conn, "19:00", missing=SYNTHETIC_CODES[:1], first_missing=SYNTHETIC_CODES[:2]
    )
    record(
        conn,
        "19:00",
        owner=2,
        first_missing=SYNTHETIC_CODES[2:],
        unavailable="licence_unavailable",
    )

    assert message(conn, "19:04") == (
        f"{DAY} 19:00 收盘复检（2 人）：仍缺 1；17:40 缺 4，已补齐 1；复检未完成 1 人，单列 1 项"
    )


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


def test_alert_ignores_runs_finished_after_query_time(conn: Connection) -> None:
    record(conn, missing=SYNTHETIC_CODES[:2])
    record(
        conn, "19:00", first_missing=SYNTHETIC_CODES[:2], started_at=clock("18:59:58")
    )

    assert message(conn, "18:59:59") == f"{DAY} 17:40 收盘对账（1 人）：缺 2"
    assert (
        message(conn, "19:00") == f"{DAY} 19:00 收盘复检（1 人）：已补齐（17:40 缺 2）"
    )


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
    # 只给隔离库写入一条虚构行情，作为逐行比较的夹具。
    conn.execute(
        insert(daily_bars).values(code=CODES[1], trade_date=DAY, source="fake")
    )
    conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
    queries = [
        select(table).order_by(*table.primary_key.columns)
        for table in (pipeline_runs, daily_bars, trading_calendar)
    ]
    before = [conn.execute(query).all() for query in queries]
    assert message(conn, "17:44") == f"{DAY} 17:40 收盘对账（1 人）：缺 1"
    assert message(conn, "19:05") == f"{DAY} 19:00 收盘复检漏检：后台未按时运行"
    assert [conn.execute(query).all() for query in queries] == before


@pytest.fixture
def status_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Mock, Mock, SimpleNamespace]:
    now = Mock()
    monkeypatch.setattr(ingest_status, "now_utc", now)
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
    return now, rds, settings


@pytest.fixture
def alerts_at(
    conn: Connection, status_inputs: tuple[Mock, Mock, SimpleNamespace]
) -> Callable[[str], list[dict[str, str]]]:
    now, rds, settings = status_inputs

    def read(time: str) -> list[dict[str, str]]:
        now.return_value = clock(time)
        return ingest_status.build(conn, rds, settings)["alerts"]

    return read


@pytest.fixture
def route_alerts_at(
    conn: Connection,
    status_inputs: tuple[Mock, Mock, SimpleNamespace],
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Callable[[str], list[dict[str, str]]]:
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    client = request.getfixturevalue("offline_client").client
    now, rds, _ = status_inputs
    client.app.dependency_overrides.update(
        {
            deps.get_engine: lambda: SimpleNamespace(connect=lambda: nullcontext(conn)),
            deps.get_redis: lambda: rds,
        }
    )

    def read(time: str) -> list[dict[str, str]]:
        now.return_value = clock(time)
        response = client.get("/api/v1/admin/ingest/status")
        assert response.status_code == 200
        return response.json()["alerts"]

    return read


@pytest.mark.parametrize("critical", [False, True], ids=["warnings", "critical-first"])
def test_ingest_status_orders_close_recon_before_master_warning(
    conn: Connection, alerts_at: Callable[[str], list[dict[str, str]]], critical: bool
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

    expected = [(STEP, "warning"), ("master.vendor_unknown", "warning")]
    if critical:
        prior_day = DAY - dt.timedelta(days=1)
        snapshot_id = conn.scalar(
            insert(master_snapshots)
            .values(
                source="sse_list",
                url="https://snapshot.example.invalid/list",
                fetched_at=clock("18:00", prior_day),
                trade_date=prior_day,
                sha256="a" * 64,
                parse_status="rejected",
            )
            .returning(master_snapshots.c.id)
        )
        for trigger, started_at in (
            ("beat_1800", clock("18:00", prior_day)),
            ("beat_0730", clock("07:30")),
        ):
            conn.execute(
                insert(master_runs).values(
                    trigger=trigger,
                    started_at=started_at,
                    finished_at=started_at,
                    status="partial",
                    snapshot_ids=[snapshot_id],
                )
            )
        expected.insert(0, ("master.snapshot_rejected", "critical"))
    alerts = alerts_at("17:44")
    assert [(alert["key"], alert["level"]) for alert in alerts] == expected
    assert next(alert["message"] for alert in alerts if alert["key"] == STEP) == (
        f"{DAY} 17:40 收盘对账（1 人）：缺 2"
    )


@pytest.fixture
def synthetic_users(
    monkeypatch: pytest.MonkeyPatch, status_inputs: tuple[Mock, Mock, SimpleNamespace]
) -> tuple[list[uuid.UUID], list[str]]:
    owners = [uuid.uuid4(), uuid.uuid4()]
    licences = []
    forbidden = [*SYNTHETIC_CODES, *(code.split(".")[0] for code in SYNTHETIC_CODES)]
    for i, owner in enumerate(owners):
        user_id, username = str(owner), f"synthetic_recon_user_{i}"
        licences.append(
            {
                "user_id": user_id,
                "username": username,
                "status": "active",
                "queue_depth": {},
                "per_minute_limit": 1,
            }
        )
        forbidden.extend((username, user_id, user_id[:8]))
    monkeypatch.setattr(
        ingest_status.service, "ingest_licences", Mock(return_value=(licences, False))
    )
    return owners, forbidden


def assert_status_message(
    alerts: list[dict[str, str]], expected: str, forbidden: list[str]
) -> None:
    (alert,) = [alert for alert in alerts if alert["key"] == STEP]
    assert alert["level"] == "warning"
    for value in forbidden:
        assert value.casefold() not in alert["message"].casefold()
    assert alert["message"] == f"{DAY} {expected}"


def _approved(conn: Connection, owner: uuid.UUID) -> uuid.UUID:
    licence = uuid.uuid4()
    conn.execute(insert(users).values(
        id=owner, username="fixture_" + owner.hex[:12], role="user",
        status="approved", password_hash="unusable",
    ))
    conn.execute(insert(licences).values(
        id=licence, user_id=owner, status="active", created_at=clock("10:00"),
    ))
    return licence


def _received(conn: Connection, code: str, licence: uuid.UUID, time: str) -> None:
    # Deliberately fictional data in this module's disposable database.
    conn.execute(insert(daily_bars).values(
        code=code, trade_date=DAY, adj_type="none", source="mairui",
        source_licence_id=licence, fetched_at=clock(time), is_suspended=False,
        open=10, high=12, low=9, close=11,
    ))


def test_late_receipts_status_route(
    conn: Connection, route_alerts_at: Callable[[str], list[dict[str, str]]],
    synthetic_users: tuple[list[uuid.UUID], list[str]],
) -> None:
    (owner, other), forbidden = synthetic_users
    licence, foreign = _approved(conn, owner), _approved(conn, other)
    forbidden.extend([str(licence), str(foreign), str(licence)[:8], str(foreign)[:8]])
    first, second, early, unrelated = SYNTHETIC_CODES
    record(conn, owner=owner.int, missing=(first, second, early))
    record(conn, owner=other.int, missing=(first,))
    record(conn, "19:00", owner=owner.int, missing=(first, second),
           first_missing=(first, second, early), suspended=(unrelated,))
    _received(conn, first, licence, "19:01")
    _received(conn, second, licence, "19:10")
    _received(conn, early, licence, "19:02")
    _received(conn, unrelated, foreign, "19:02")
    before = conn.execute(select(pipeline_runs).order_by(pipeline_runs.c.id)).all()
    suffix = "；复检未完成 1 人，单列 1 项"
    for time, detail in (
        ("19:00", "仍缺 2；17:40 缺 4，已补齐 1"),
        ("19:05", "复检时缺 2，其中 1 项复检后已取得正式收盘价；17:40 缺 4，复检时已补齐 1"),
        ("19:10", "复检时缺 2，其中 2 项复检后已取得正式收盘价；17:40 缺 4，复检时已补齐 1"),
    ):
        assert_status_message(
            route_alerts_at(time), f"19:00 收盘复检（2 人）：{detail}{suffix}", forbidden,
        )
    assert conn.execute(select(pipeline_runs).order_by(pipeline_runs.c.id)).all() == before


def test_late_receipts_require_the_original_owner_and_valid_close(conn: Connection) -> None:
    owner, other = uuid.uuid4(), uuid.uuid4()
    licence, foreign = _approved(conn, owner), _approved(conn, other)
    first, second = SYNTHETIC_CODES[:2]
    for person, code in ((owner, first), (other, second)):
        record(conn, owner=person.int, missing=(code,))
        record(conn, "19:00", owner=person.int, missing=(code,), first_missing=(code,))
    _received(conn, first, licence, "19:01")
    _received(conn, second, licence, "19:01")  # Valid price, wrong owner.
    late = f"{DAY} 19:00 收盘复检（2 人）：复检时缺 2，其中 1 项复检后已取得正式收盘价"
    legacy = f"{DAY} 19:00 收盘复检（2 人）：仍缺 2；17:40 缺 2，已补齐 0"
    assert message(conn, "19:05") == late + "；17:40 缺 2，复检时已补齐 0"
    bar = update(daily_bars).where(daily_bars.c.code == first)
    bound = update(licences).where(licences.c.id == licence)
    account = update(users).where(users.c.id == owner)
    for mutation in (
        account.values(status="disabled"), account.values(deleted_at=clock("19:02")),
        bound.values(status="invalid"), bound.values(deleted_at=clock("19:03")),
        bound.values(paused_until=clock("19:10")), bound.values(created_at=clock("19:01")),
        bound.values(expires_on=DAY - dt.timedelta(days=1)),
        insert(holds).values(user_id=owner),
        bar.values(source_licence_id=foreign), bar.values(source_licence_id=None),
        bar.values(trade_date=DAY - dt.timedelta(days=1)), bar.values(source="tdx_local"),
        bar.values(adj_type="qfq"), bar.values(fetched_at=clock("19:00")),
        bar.values(is_suspended=True), bar.values(is_suspended=None), bar.values(high=None),
        bar.values(low=0), bar.values(high=10), bar.values(open=8), bar.values(close="NaN"),
    ):
        savepoint = conn.begin_nested()
        conn.execute(mutation)
        assert message(conn, "19:05") == legacy, mutation
        savepoint.rollback()


def test_previous_day_uses_actual_recheck_time_and_current_licence(conn: Connection) -> None:
    owner = uuid.uuid4()
    licence = _approved(conn, owner)
    codes = SYNTHETIC_CODES[:2]
    record(conn, owner=owner.int, missing=codes)
    record(conn, "19:00", owner=owner.int, missing=codes, first_missing=codes,
           checked_at=clock("19:08"))
    _received(conn, codes[0], licence, "19:07")  # After the slot, before the actual check.
    _received(conn, codes[1], licence, "19:09")
    tomorrow = clock("00:01", DAY + dt.timedelta(days=1))
    (alert,) = close_recon_alerts(conn, tomorrow)
    assert alert["message"] == (
        f"{DAY} 19:00 收盘复检（1 人）：复检时缺 2，其中 1 项复检后已取得正式收盘价；"
        "17:40 缺 2，复检时已补齐 0"
    )
    conn.execute(update(licences).values(expires_on=DAY))
    assert "仍缺 2" in close_recon_alerts(conn, tomorrow)[0]["message"]
    conn.execute(update(licences).values(expires_on=None))
    conn.execute(update(pipeline_runs).values(status="failed"))
    assert "仍缺 2" in close_recon_alerts(conn, tomorrow)[0]["message"]


@pytest.mark.parametrize(
    ("remaining", "detail"),
    [
        (0, "复检未完成 1 人（17:40 缺 4，已补齐 2）"),
        (1, "仍缺 1；17:40 缺 4，已补齐 1；复检未完成 1 人"),
    ],
    ids=["other-user-filled", "other-user-still-missing"],
)
def test_partial_recheck_failure_counts_missing_user_as_incomplete(
    conn: Connection,
    alerts_at: Callable[[str], list[dict[str, str]]],
    synthetic_users: tuple[list[uuid.UUID], list[str]],
    remaining: int,
    detail: str,
) -> None:
    (first, second), forbidden = synthetic_users
    first_gaps = SYNTHETIC_CODES[:2]
    conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
    record(conn, owner=first.int, missing=first_gaps)
    record(conn, owner=second.int, missing=SYNTHETIC_CODES[2:])
    record(
        conn,
        "19:00",
        owner=first.int,
        missing=first_gaps[:remaining],
        first_missing=first_gaps,
    )

    expected = f"19:00 收盘复检（2 人）：{detail}"
    result = message(conn, "19:05")
    assert result == f"{DAY} {expected}"
    assert "已补齐（" not in result
    assert_status_message(alerts_at("19:05"), expected, forbidden)


@pytest.mark.parametrize(
    "reader", ["alerts_at", "route_alerts_at"], ids=["build", "route"]
)
@pytest.mark.parametrize(
    ("slot", "gaps", "excluded", "expected"),
    [
        ("17:40", (2, 2), (), "17:40 收盘对账（2 人）：缺 4"),
        ("19:00", (0, 0), (), "19:00 收盘复检（2 人）：已补齐（17:40 缺 4）"),
        ("19:00", (1, 2), (), "19:00 收盘复检（2 人）：仍缺 3；17:40 缺 4，已补齐 1"),
        (
            "17:40",
            (0, 0),
            SYNTHETIC_CODES[3:],
            "17:40 收盘对账（2 人）：无缺口，单列 1 项",
        ),
    ],
    ids=["first-gap", "filled", "still-missing", "exclusions-only"],
)
def test_ingest_close_recon_message_counts_only(
    conn: Connection,
    request: pytest.FixtureRequest,
    synthetic_users: tuple[list[uuid.UUID], list[str]],
    reader: str,
    slot: str,
    gaps: tuple[int, int],
    excluded: tuple[str, ...],
    expected: str,
) -> None:
    owners, forbidden = synthetic_users
    for i, (owner, gap_count) in enumerate(zip(owners, gaps, strict=True)):
        codes = SYNTHETIC_CODES[i : i + 2]
        if slot == "19:00":
            record(conn, owner=owner.int, missing=codes)
        record(
            conn,
            slot,
            owner=owner.int,
            missing=codes[:gap_count],
            first_missing=codes if slot == "19:00" else None,
            suspended=excluded if i == 0 else (),
        )
    assert_status_message(request.getfixturevalue(reader)(slot), expected, forbidden)


@pytest.mark.parametrize(
    "calendar_known", [False, True], ids=["calendar-unknown", "missed"]
)
def test_ingest_close_recon_diagnostics_counts_only(
    conn: Connection,
    alerts_at: Callable[[str], list[dict[str, str]]],
    synthetic_users: tuple[list[uuid.UUID], list[str]],
    calendar_known: bool,
) -> None:
    (owner, earlier_owner), forbidden = synthetic_users
    record(
        conn,
        day=DAY - dt.timedelta(days=1),
        owner=earlier_owner.int,
        missing=SYNTHETIC_CODES[:1],
    )
    if calendar_known:
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        record(conn, owner=owner.int, missing=SYNTHETIC_CODES[1:2])
        expected = "19:00 收盘复检漏检：后台未按时运行"
    else:
        record(conn, owner=owner.int, expected=0, unavailable="calendar_unknown")
        expected = "17:40 收盘对账（1 人）：无缺口，单列 1 项"

    assert_status_message(alerts_at("19:05"), expected, forbidden)


@pytest.mark.parametrize(
    ("slot", "unavailable"), [("17:40", None), ("19:00", "licence_unavailable")]
)
def test_close_recon_alert_one_per_key_on_replayed_rows(
    conn: Connection,
    alerts_at: Callable[[str], list[dict[str, str]]],
    slot: str,
    unavailable: str | None,
) -> None:
    gap = SYNTHETIC_CODES[:1]
    record(conn, slot, owner=2, missing=SYNTHETIC_CODES[1:2])
    for _ in range(2):
        record(
            conn,
            slot,
            missing=() if unavailable else gap,
            first_missing=gap if unavailable else None,
            unavailable=unavailable,
        )
        (alert,) = [alert for alert in alerts_at(slot) if alert["key"] == STEP]
        assert alert["level"] == "warning"
        if unavailable:
            assert "；复检未完成 1 人，" in alert["message"]


def test_close_recon_gap_handoff_to_on_call(
    conn: Connection,
    alerts_at: Callable[[str], list[dict[str, str]]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = uuid.uuid4()
    conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
    monkeypatch.setattr(close_recon, "_approved_owners", Mock(return_value=[owner]))
    monkeypatch.setattr(
        close_recon, "daily_universe", Mock(return_value=list(SYNTHETIC_CODES[:2]))
    )
    monkeypatch.setattr(
        close_recon, "active_licence_id", Mock(return_value=uuid.uuid4())
    )
    # 复用用例的隔离事务，让后台写入对看板可见，结束时统一回滚。
    connect = Mock(side_effect=lambda: nullcontext(conn))
    engine = SimpleNamespace(connect=connect, begin=connect)
    blocked = Mock(side_effect=AssertionError("对账发起了外部发送"))
    for target, method in (
        (httpx.Client, "send"),
        (httpx.AsyncClient, "send"),
        (smtplib.SMTP, "sendmail"),
        (smtplib.SMTP, "send"),
        (socket, "create_connection"),
        (socket.socket, "send"),
        (socket.socket, "sendall"),
        (socket.socket, "sendto"),
    ):
        monkeypatch.setattr(target, method, blocked)

    with caplog.at_level(logging.WARNING, logger=close_recon.__name__):
        assert close_recon.run_close_recon(engine, DAY, "17:40", clock("17:40")) == 1
    (warning,) = caplog.records
    assert (warning.name, warning.levelno) == (close_recon.__name__, logging.WARNING)
    assert {f"trade_date={DAY}", "slot=17:40", "missing=2"} <= set(
        warning.getMessage().split()
    )
    assert [alert for alert in alerts_at("17:45") if alert["key"] == STEP] == [
        {
            "level": "warning",
            "key": STEP,
            "message": f"{DAY} 17:40 收盘对账（1 人）：缺 2",
        }
    ]
    blocked.assert_not_called()
