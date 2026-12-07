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
from io import StringIO
from ipaddress import ip_address
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationStep
from psycopg import sql
from sqlalchemy import Engine, create_engine, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from tests.backend.pg_drop_support import drop_database
from tests.backend.unit.test_minute_bars_today import (
    APPLY,
    CODE,
    COMMAND,
    DAY,
    LICENCE,
    NOW,
    USER,
    _refused,
    block_live_io,
    fake_cli_egress,
)

from app.cli.__main__ import main as cli_main
from app.db.migration_check import MigrationLineageError, require_safe_downgrade, script_directory
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licences
from app.db.tables.market import minute_bars, minute_opening_auctions, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest import daily_bars, daily_bars_consumer, daily_lists
from app.ingest.minute_bars_today import _write_bars, parse_today
from app.marketdata.daily_bars_outbox import enqueue


@pytest.fixture(autouse=True)
def no_upstream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    block_live_io(monkeypatch, tmp_path)


def _migration_config(engine: Engine) -> Config:
    url = engine.url.render_as_string(hide_password=False)
    config = Config(cmd_opts=Namespace(x=[f"url={url}"]))
    migrations = Path(__file__).resolve().parents[3] / "src" / "backend" / "migrations"
    config.set_main_option("script_location", str(migrations))
    return config


@pytest.fixture
def isolated_pg() -> Iterator[Engine]:
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if not configured:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    try:
        url = make_url(configured)
        host = (url.host or "").lower()
        address = ip_address("127.0.0.1" if host == "localhost" else host)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 必须指定回环 PostgreSQL 地址", pytrace=False)
    if url.query or not address.is_loopback:
        pytest.fail("AIA_TEST_DATABASE_URL 必须是无查询参数的回环 PostgreSQL 地址", pytrace=False)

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
        pytest.fail("AIA_TEST_DATABASE_URL 指定的测试 PostgreSQL 无法连接", pytrace=False)
    with admin:
        engine = create_engine(test_url)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            # A telemetry worker waiting on DNS can outlive DROP DATABASE's session timeout.
            admin.execute(
                sql.SQL("ALTER DATABASE {} SET timescaledb.telemetry_level='off'").format(database)
            )
            command.upgrade(_migration_config(engine), "head")
            yield engine
        finally:
            engine.dispose()
            drop_database(admin, name)


def _auction_downgrade_step() -> MigrationStep:
    script = script_directory()
    revision = script.get_revision("0053")
    assert revision is not None
    return MigrationStep.downgrade_from_script(script.revision_map, revision)


def test_auction_check_requires_an_existing_transaction(isolated_pg: Engine) -> None:
    with isolated_pg.connect() as conn:
        assert not conn.in_transaction()
        with pytest.raises(MigrationLineageError) as refused:
            require_safe_downgrade(conn, [_auction_downgrade_step()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0053: migration transaction required"
        assert not conn.in_transaction()  # No implicit transaction or lock was opened.


def test_auction_lock_timeout_refuses_downgrade_without_sql_details(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as reader, isolated_pg.connect() as migration:
        version = reader.scalar(text("SELECT version_num FROM public.alembic_version"))
        # Hold ACCESS SHARE until the guard's ACCESS EXCLUSIVE request times out.
        assert reader.execute(select(minute_opening_auctions).limit(1)).first() is None
        with pytest.raises(MigrationLineageError) as refused, migration.begin():
            migration.execute(text("SET LOCAL lock_timeout = '100ms'"))
            require_safe_downgrade(migration, [_auction_downgrade_step()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0053: auction check failed"
        assert refused.value.__cause__ is None and refused.value.__suppress_context__
        assert not migration.in_transaction()
        assert migration.scalar(text("SELECT version_num FROM public.alembic_version")) == version
        assert migration.execute(select(minute_opening_auctions).limit(1)).first() is None


def test_downgrade_preserves_auction_evidence(isolated_pg: Engine) -> None:
    cfg = _migration_config(isolated_pg)
    command.downgrade(cfg, "0052")
    command.upgrade(cfg, "0053")
    cfg.output_buffer = StringIO()
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0053"):
        command.downgrade(cfg, "0053:0051", sql=True)
    assert "DROP TABLE" not in cfg.output_buffer.getvalue()

    with isolated_pg.begin() as conn:
        conn.execute(insert(users), {
            "id": USER, "username": "auction_fixture", "password_hash": "unused",
            "role": "user", "status": "approved",
        })
        conn.execute(insert(user_data_licences).values(
            id=LICENCE, user_id=USER, status="active", tier="free", seal_key_version=1,
            ciphertext=b"", licence_hmac=LICENCE.bytes,
        ))
        row = {"t": DAY.strftime("%Y%m%d0930"), "o": 10, "h": 10, "l": 10, "c": 10,
               "v": 1, "a": 10}
        bars = parse_today(CODE, DAY, [row]).bars
        assert _write_bars(conn, bars, licence_id=LICENCE, fetched_at=NOW) == 1
        original = conn.execute(select(minute_opening_auctions)).one()
    for target in ("-1", "0051"):
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0053"):
            command.downgrade(cfg, target)
        with isolated_pg.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0053"
            assert conn.execute(select(minute_opening_auctions)).one() == original


def test_listed_packet_and_existing_writer_share_versions(isolated_pg: Engine) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    day = dt.date(2026, 12, 1)
    observed = dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC)
    raw = {"o": 11, "h": 12, "l": 10, "c": "11.5", "v": 37, "a": 426}
    rows = [raw | {"t": "2026120109" + slot} for slot in ("30", "31", "32")]
    packet = parse_today(CODE, day, rows).bars
    barrier = Barrier(2)
    other = uuid.UUID(int=7)
    with isolated_pg.begin() as conn:
        for owner, licence in ((USER, LICENCE), (uuid.UUID(int=8), other)):
            conn.execute(insert(users).values(id=owner, username=f"packet_{owner.int}",
                         password_hash="unused", role="user", status="approved"))
            conn.execute(insert(user_data_licences).values(
                id=licence, user_id=owner, status="active", tier="free", seal_key_version=1,
                ciphertext=b"", licence_hmac=licence.bytes))

    def write(bulk: bool) -> int:
        with isolated_pg.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout='5s'")
            barrier.wait(timeout=5)
            return _write_bars(conn, packet if bulk else list(reversed(packet)),
                               licence_id=LICENCE, fetched_at=observed, bulk_new=bulk)

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(write, (True, False))) == [0, 3]
    changed = parse_today(CODE, day, [rows[2] | {"c": "11.75"}, raw | {"t": "202612010933"}]).bars
    with isolated_pg.begin() as conn:
        assert _write_bars(conn, changed, licence_id=LICENCE, fetched_at=observed, bulk_new=True) == 2
        assert _write_bars(conn, packet, licence_id=LICENCE, fetched_at=observed, bulk_new=True) == 0
        assert sorted(conn.scalars(select(minute_bars.c.revision))) == [0, 0, 0, 1]
        assert list(conn.scalars(select(minute_opening_auctions.c.revision))) == [0]
        assert _write_bars(conn, packet, licence_id=other, fetched_at=observed,
                           bulk_new=True) == 3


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
def legacy_listed_grant(isolated_pg: Engine) -> daily_bars.DailyBarsGrant:
    """Leave fictional listed halts and an unsent listed job in the disposable database."""
    daily_bars.HALT.write_text("limit_103_or_429", encoding="utf-8")
    legacy_at = dt.datetime(2026, 11, 18, 11, tzinfo=dt.UTC)
    legacy_day = legacy_at.date()
    grant = daily_bars.DailyBarsGrant(
        USER, LICENCE, uuid.UUID(int=3), legacy_at, NOW + dt.timedelta(hours=1),
        "fictional-listed-receipt",
    )
    with isolated_pg.begin() as conn:
        conn.execute(insert(users), {
            "id": USER, "username": "listed_fixture", "password_hash": "unused",
            "role": "user", "status": "approved",
        })
        conn.execute(insert(user_data_licences).values(
            id=LICENCE, user_id=USER, status="active", tier="free", seal_key_version=1,
            ciphertext=b"", licence_hmac=LICENCE.bytes,
        ))
        conn.execute(insert(trading_calendar), [
            {"date": date, "is_open": True} for date in (legacy_day, DAY)
        ])
        for seq, now in enumerate((legacy_at, NOW)):
            assert enqueue(
                conn, trade_date=legacy_day, user_id=USER, batch_kind="backfill", batch_seq=seq,
                universe="listed_sh_sz", window_trading_days=1, now=now,
                grant_reader=lambda _: grant,
            ) == 1
        run_id = conn.execute(
            update(outbox).where(outbox.c.batch_seq == 0)
            .values(status="halted", attempted_at=legacy_at, finished_at=legacy_at)
            .returning(outbox.c.pipeline_run_id)
        ).scalar_one()
        conn.execute(
            update(pipeline_runs).where(pipeline_runs.c.id == run_id)
            .values(status="failed", finished_at=legacy_at,
                    stats=pipeline_runs.c.stats.concat({"reserved": 1, "settled": 1}))
        )
    return grant


def test_legacy_listed_halts_allow_minute_and_block_listed_tick(
    isolated_pg: Engine, legacy_listed_grant: daily_bars.DailyBarsGrant,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    fake = fake_cli_egress(monkeypatch, isolated_pg)
    listed_transport = Mock(side_effect=AssertionError("listed dispatch would send"))
    listed_items = daily_bars_consumer.ITEMS.order_by(outbox.c.batch_seq)
    with isolated_pg.connect() as conn:
        before = conn.execute(listed_items).all()
    assert [(row.kind, row.status) for row in before] == [
        (daily_bars.KIND, "halted"), (daily_bars.KIND, "pending"),
    ]
    assert (before[0].stats["reserved"], before[0].stats["settled"]) == (1, 1)

    assert cli_main([*COMMAND, *APPLY]) == 0
    assert "accepted=1 rejected=0 written=1" in capsys.readouterr().out
    fake.get.assert_called_once()
    fake.transport.assert_called_once()
    with isolated_pg.connect() as conn:
        assert conn.execute(listed_items).all() == before

    assert daily_bars_consumer.tick(
        isolated_pg, transport=listed_transport, clock=lambda: NOW,
        grant_reader=lambda _: legacy_listed_grant, stop=daily_lists.STOP, halt=daily_bars.HALT,
    ) == 0
    listed_transport.assert_not_called()
    assert daily_bars.HALT.read_text(encoding="utf-8") == "limit_103_or_429"
    with isolated_pg.connect() as conn:
        assert conn.execute(listed_items).all() == before


@pytest.mark.parametrize(("gate", "reason"), [
    ("routine_file", "halt_present"), ("shared_halt", "halt_present"),
    ("stop", "halt_present"), ("routine_db", "halt_present"),
    ("cooldown", "licence_unavailable"),
])
def test_active_gates_block_minute_with_legacy_listed_halts(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    legacy_listed_grant: daily_bars.DailyBarsGrant, gate: str, reason: str,
) -> None:
    fake = fake_cli_egress(monkeypatch, isolated_pg)
    files = {
        "routine_file": daily_bars.ROUTINE_HALT, "shared_halt": daily_lists.HALT,
        "stop": daily_lists.STOP,
    }
    if gate in files:
        files[gate].touch()
    else:
        with isolated_pg.begin() as conn:
            if gate == "cooldown":
                conn.execute(
                    update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                    .values(paused_until=NOW + dt.timedelta(minutes=1))
                )
            else:
                assert enqueue(
                    conn, trade_date=DAY, user_id=USER, now=NOW,
                    grant_reader=lambda _: legacy_listed_grant,
                ) == 1
                conn.execute(update(outbox).where(outbox.c.batch_kind == "daily")
                             .values(status="halted"))
    _refused(capsys, reason)
    fake.get.assert_not_called()
    fake.transport.assert_not_called()
