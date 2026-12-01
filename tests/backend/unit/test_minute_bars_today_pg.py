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

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Engine, create_engine, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from tests.backend.unit.test_minute_bars_today import (
    APPLY,
    CODE,
    COMMAND,
    LICENCE,
    NOW,
    USER,
    block_live_io,
    fake_cli_egress,
)

from app.cli.__main__ import main as cli_main
from app.db.tables.licences import user_data_licences
from app.db.tables.market import minute_bars
from app.db.tables.users import users
from app.ingest.minute_bars_today import _write_bars, parse_today


@pytest.fixture(autouse=True)
def no_upstream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    block_live_io(monkeypatch, tmp_path)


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
