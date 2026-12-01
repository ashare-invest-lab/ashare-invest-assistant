"""Fictional fixtures in a disposable database on the isolated test PostgreSQL."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from argparse import Namespace
from collections.abc import Iterator
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, insert, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.cli.__main__ import main as cli_main
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licences
from app.db.tables.market import minute_bars, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest import daily_bars, daily_bars_consumer, daily_lists, egress
from app.ingest.daily_bars_consumer import _halted
from app.ingest.minute_bars_today import _check_db_egress, _write_bars, backfill_today, parse_today
from app.ingest.upstream import Signal
from app.marketdata.daily_bars_outbox import enqueue
from app.master import daily_delivery, vendor
from tests.backend.unit.test_minute_bars_today import (
    APPLY,
    CODE,
    COMMAND,
    DAY,
    LICENCE,
    NOW,
    ROW,
    USER,
    _live,
    block_live_io,
    fake_cli_egress,
)


@pytest.fixture(autouse=True)
def no_upstream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    block_live_io(monkeypatch, tmp_path)
    monkeypatch.setattr(daily_bars, "HALT", tmp_path / "mairui-daily-bars.HALTED")
    monkeypatch.setattr(daily_bars, "ROUTINE_HALT", tmp_path / "mairui-daily-bars-routine.HALTED")
    monkeypatch.setenv("PGPASSFILE", str(tmp_path / "unused-pgpass"))
    monkeypatch.setenv("PGSSLMODE", "disable")


@pytest.fixture
def isolated_pg() -> Iterator[Engine]:
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if not configured:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    try:
        url = make_url(configured)
        host = (url.host or "").lower()
        address = ip_address("127.0.0.1" if host == "localhost" else host)
    except (ArgumentError, ValueError):
        pytest.skip("AIA_TEST_DATABASE_URL 必须指定回环 PostgreSQL 地址")
    if url.query or not address.is_loopback:
        pytest.skip("AIA_TEST_DATABASE_URL 必须是无查询参数的回环 PostgreSQL 地址")

    name = "test_minute_today_" + uuid.uuid4().hex
    if not re.fullmatch(r"test_minute_today_[0-9a-f]{32}", name):
        pytest.fail("分钟线测试临时库名不符合隔离命名规则")
    database = sql.Identifier(name)
    hostaddr = str(address)
    admin_url = url.set(drivername="postgresql")
    test_url = url.set(drivername="postgresql+psycopg", database=name).update_query_dict(
        {"hostaddr": hostaddr, "connect_timeout": "2"}
    )
    try:
        admin = psycopg.connect(
            admin_url.render_as_string(hide_password=False), hostaddr=hostaddr,
            connect_timeout=2, autocommit=True,
        )
    except psycopg.OperationalError:
        pytest.skip("AIA_TEST_DATABASE_URL 指定的测试 PostgreSQL 无法连接")
    with admin:
        engine = create_engine(test_url)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            migration_url = test_url.render_as_string(hide_password=False)
            config = Config(cmd_opts=Namespace(x=[f"url={migration_url}"]))
            migrations = Path(__file__).resolve().parents[3] / "src" / "backend" / "migrations"
            config.set_main_option("script_location", str(migrations))
            command.upgrade(config, "head")
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(database))


def test_writes_owned_minute_bars_and_preserves_revisions(isolated_pg: Engine) -> None:
    day = dt.date(2026, 12, 1)
    code = "689999.SH"
    licence_id = uuid.UUID(int=1)  # Fictional ownership ID for isolated PG only.
    row = {"t": "202612010931", "o": 11, "h": 12, "l": 10, "c": "11.5", "v": 37, "a": 426}
    fetched_at = dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC)
    later = fetched_at + dt.timedelta(minutes=1)
    for content, observed_at, expected in [
        (row, fetched_at, 1),
        (row | {"c": "11.5000"}, later, 0),
        (row | {"c": "11.75"}, later, 1),
        (row, later, 0),
    ]:
        parsed = parse_today(code, day, [content])
        with isolated_pg.begin() as conn:
            written = _write_bars(conn, parsed.bars, licence_id=licence_id, fetched_at=observed_at)
            assert written == expected
    with isolated_pg.connect() as conn:
        versions = conn.execute(select(minute_bars).order_by(minute_bars.c.revision)).all()
    assert [(v.revision, v.close, v.fetched_at) for v in versions] == [
        (0, Decimal("11.5"), fetched_at), (1, Decimal("11.75"), later)
    ]
    assert all(v.source == "mairui" and v.source_licence_id == licence_id for v in versions)
    assert all(v.volume == Decimal(37) and v.is_final is False for v in versions)
    assert all(re.fullmatch(r"[0-9a-f]{64}", v.content_fingerprint) for v in versions)
    assert len({v.content_fingerprint for v in versions}) == 2


@pytest.mark.parametrize("explicit_licence", [False, True])
def test_apply_persists_one_fictional_response(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    explicit_licence: bool,
) -> None:
    fake = fake_cli_egress(monkeypatch, isolated_pg)
    invalid_owner = uuid.UUID(int=7)
    owner_ids = [USER, invalid_owner]
    licences = [
        (LICENCE, USER, "active", None),
        (uuid.UUID(int=3), USER, "active", NOW),
        (uuid.UUID(int=4), invalid_owner, "invalid", None),
    ]
    if explicit_licence:
        other_owner = uuid.UUID(int=6)
        owner_ids.append(other_owner)
        licences.append((uuid.UUID(int=5), other_owner, "active", None))
    with isolated_pg.begin() as conn:
        # Fictional rows in the disposable database. Binary placeholders satisfy NOT NULL checks.
        conn.execute(insert(users), [
            {"id": owner, "username": f"minute_fixture_{owner.int}",
             "password_hash": "unused", "role": "user", "status": "approved"}
            for owner in owner_ids
        ])
        conn.execute(insert(user_data_licences), [
            {"id": lid, "user_id": owner, "status": status, "deleted_at": deleted_at,
             "tier": "free", "seal_key_version": 1,
             "ciphertext": b"" if deleted_at is None else None,
             "licence_hmac": lid.bytes if deleted_at is None else None}
            for lid, owner, status, deleted_at in licences
        ])
    extra = ["--licence-id", str(LICENCE)] if explicit_licence else []
    assert cli_main([*COMMAND, *APPLY, *extra]) == 0
    assert "accepted=1 rejected=0 written=1" in capsys.readouterr().out
    fake.credential.assert_called_once_with(isolated_pg, LICENCE)
    fake.get.assert_called_once()
    fake.transport.assert_called_once_with("/hsstock/today/689999/1/", "", "", decimal=True)
    with isolated_pg.connect() as conn:
        row = conn.execute(select(minute_bars)).one()
    assert (row.code, row.source, row.source_licence_id, row.fetched_at) == (
        CODE, "mairui", LICENCE, NOW,
    )


@pytest.fixture
def minute_get(monkeypatch: pytest.MonkeyPatch) -> Mock:
    get = Mock(return_value=egress.EgressResult(200, [ROW], Signal.OK, []))
    monkeypatch.setattr(egress, "mairui_get", get)
    monkeypatch.setattr(daily_lists, "credential", Mock(return_value=""))
    return get


def _insert_halted_intent(
    conn: Connection, *, seq: int, stats: dict[str, str],
) -> uuid.UUID:
    # The legacy listed row shares the routine key shape and open date.
    run_id = conn.execute(
        insert(pipeline_runs).values(
            kind="daily_batch",
            step="daily_bars.fetch",
            run_date=DAY,
            status="failed",
            started_at=NOW,
            stats={"user_id": str(USER), **stats},
        ).returning(pipeline_runs.c.id)
    ).scalar_one()
    return conn.execute(
        insert(outbox).values(
            pipeline_run_id=run_id,
            idempotency_key=f"{USER}:{DAY}:None:daily:{seq}",
            kind="mairui_daily_bars",
            status="halted",
            user_id=USER,
            trade_date=DAY,
            batch_kind="daily",
            batch_seq=seq,
            created_at=NOW,
            source_licence_id=LICENCE,
            receipt_id=uuid.UUID(int=4),
            receipt_digest="0" * 64,
        ).returning(outbox.c.id)
    ).scalar_one()


@pytest.fixture
def listed_halt(isolated_pg: Engine) -> uuid.UUID:
    # Fictional rows in the disposable database, including the open calendar day.
    daily_bars.HALT.write_text("limit_103_or_429", encoding="utf-8")
    with isolated_pg.begin() as conn:
        conn.execute(
            insert(users),
            {
                "id": USER,
                "username": "minute_fixture_listed",
                "password_hash": "unused",
                "role": "user",
                "status": "approved",
            },
        )
        conn.execute(
            insert(user_data_licences).values(
                id=LICENCE,
                user_id=USER,
                status="active",
                paused_until=None,
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=LICENCE.bytes,
            )
        )
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        halted_id = _insert_halted_intent(conn, seq=0, stats={"universe": "listed_sh_sz"})
        assert daily_delivery.upstream_halted(conn) is False
        assert vendor.licence_available(conn, LICENCE, NOW) is True
        assert _halted(conn, is_routine=False) is True
        assert _halted(conn, is_routine=True) is False
    assert not daily_lists.STOP.exists()
    assert not daily_lists.HALT.exists()
    assert not daily_bars.ROUTINE_HALT.exists()
    return halted_id


def test_listed_halts_allow_minute_egress_and_keep_listed_queue_blocked(
    isolated_pg: Engine, listed_halt: uuid.UUID, minute_get: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grant = daily_bars.DailyBarsGrant(
        user_id=USER,
        licence_id=LICENCE,
        receipt_id=uuid.UUID(int=4),
        start=NOW - dt.timedelta(hours=1),
        end=NOW + dt.timedelta(hours=1),
        digest="0" * 64,
    )
    grant_reader = Mock(return_value=grant)
    with isolated_pg.begin() as conn:
        assert enqueue(
            conn,
            trade_date=DAY,
            user_id=USER,
            window_trading_days=1,
            batch_kind="backfill",
            universe="listed_sh_sz",
            now=NOW,
            grant_reader=grant_reader,
        ) == 1
        pending_id = conn.execute(
            select(outbox.c.id).where(outbox.c.status == "pending")
        ).scalar_one()
        assert _halted(conn, is_routine=False) is True

    live = _live(isolated_pg)
    _check_db_egress(live, NOW)
    result = backfill_today(CODE, DAY, dry_run=False, max_calls=1, live=live)
    assert result.written == 1
    minute_get.assert_called_once()
    assert minute_get.call_args.kwargs["path"] == "/hsstock/today/689999/1/"

    listed_codes = Mock(return_value=[CODE])
    monkeypatch.setattr(daily_bars, "listed_sh_sz_history_codes", listed_codes)
    transport = Mock(side_effect=AssertionError("listed transport must stay blocked"))
    assert daily_bars_consumer.process(
        isolated_pg,
        pending_id,
        transport=transport,
        grant_reader=grant_reader,
        clock=live.clock,
        stop=daily_lists.STOP,
        halt=daily_bars.HALT,
        skip_blocked=True,
    ) == "blocked"
    listed_codes.assert_not_called()
    transport.assert_not_called()
    minute_get.assert_called_once()
    assert daily_bars.HALT.exists()
    with isolated_pg.connect() as conn:
        rows = conn.execute(select(outbox.c.id, outbox.c.status)).all()
        assert {row.id: row.status for row in rows} == {
            pending_id: "pending",
            listed_halt: "halted",
        }
        assert _halted(conn, is_routine=False) is True
        assert _halted(conn, is_routine=True) is False


@pytest.mark.usefixtures("listed_halt")
@pytest.mark.parametrize("flag", ["STOP", "HALT"])
def test_shared_stop_files_block_minute_egress(
    isolated_pg: Engine, minute_get: Mock, flag: str,
) -> None:
    getattr(daily_lists, flag).touch()
    with pytest.raises(egress.EgressDenied, match="halt_present"):
        backfill_today(CODE, DAY, dry_run=False, max_calls=1, live=_live(isolated_pg))
    minute_get.assert_not_called()


@pytest.mark.usefixtures("listed_halt")
def test_routine_db_halt_blocks_minute_egress(isolated_pg: Engine, minute_get: Mock) -> None:
    with isolated_pg.begin() as conn:
        _insert_halted_intent(conn, seq=1, stats={})
        assert _halted(conn, is_routine=True) is True

    live = _live(isolated_pg)
    with pytest.raises(egress.EgressDenied, match="halt_present"):
        _check_db_egress(live, NOW)
    with pytest.raises(egress.EgressDenied, match="halt_present"):
        backfill_today(CODE, DAY, dry_run=False, max_calls=1, live=live)
    minute_get.assert_not_called()


@pytest.mark.usefixtures("listed_halt")
def test_licence_cooldown_blocks_minute_egress(isolated_pg: Engine, minute_get: Mock) -> None:
    with isolated_pg.begin() as conn:
        conn.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == LICENCE)
            .values(paused_until=NOW + dt.timedelta(minutes=1))
        )
        assert vendor.licence_available(conn, LICENCE, NOW) is False
    with pytest.raises(egress.EgressDenied, match="licence_unavailable"):
        backfill_today(CODE, DAY, dry_run=False, max_calls=1, live=_live(isolated_pg))
    minute_get.assert_not_called()
