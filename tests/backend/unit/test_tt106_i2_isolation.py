"""T-T106 I2 隔离契约的离线元数据检查与 PostgreSQL 迁移测试。"""

from __future__ import annotations

import ast
import os
import re
import secrets
import socket
import subprocess
import sys
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
import pytest
from app.db.tables.market import (
    minute5_bars,
    minute_bars,
    quotes_snapshot,
    realtime_quotes,
)
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy import CheckConstraint, Table, UniqueConstraint

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "src/backend"
MIGRATIONS = BACKEND / "migrations/versions"
TABLES = (quotes_snapshot, realtime_quotes, minute_bars, minute5_bars)
HYPERTABLES = {realtime_quotes.name, minute_bars.name, minute5_bars.name}
MINUTE_TABLES = {minute_bars.name, minute5_bars.name}
OFFLINE_SOURCES = {
    "tdx_local",
    "pro_latest",
    "pro_history",
    "ssjy_more",
    "ssjy_all",
    "real_all",
}
LICENSED_SOURCES = {"mairui"}
EXPECTED_SOURCE_CHECKS = {
    "quotes_snapshot": LICENSED_SOURCES,
    "realtime_quotes": {"ssjy_more", "ssjy_all", "real_all"},
    "minute_bars": {"pro_latest", "pro_history", "mairui", "tdx_local"},
    "minute5_bars": {"pro_latest", "pro_history", "mairui", "tdx_local"},
}
ZERO_DEFAULT = re.compile(r"(?:^|[^0-9.])0(?:\.0+)?(?:$|[^0-9.])")


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*_args: object, **_kwargs: object) -> None:
        pytest.fail("I2 离线检查不得访问网络")

    monkeypatch.setattr(socket, "getaddrinfo", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)


def _unique_objects(table: Table) -> list[Any]:
    return [
        table.primary_key,
        *(constraint for constraint in table.constraints if isinstance(constraint, UniqueConstraint)),
        *(index for index in table.indexes if index.unique),
    ]


def _columns(obj: Any) -> tuple[str, ...]:
    return tuple(column.name for column in obj.columns)


def _predicate(obj: Any) -> str:
    dialect_options = getattr(obj, "dialect_options", {})
    postgres = dialect_options.get("postgresql", {})
    where = postgres.get("where")
    if where is None:
        where = getattr(obj, "dialect_kwargs", {}).get("postgresql_where")
    if where is None:
        return ""
    return re.sub(r"\s+", " ", str(where).replace('"', "").lower()).strip()


def _is_unpredicated_code_ts(obj: Any) -> bool:
    return frozenset(_columns(obj)) == frozenset({"code", "ts"}) and not _predicate(obj)


def _source_values(predicate: str) -> set[str]:
    match = re.search(r"\bsource\b\s+in\s*\(([^)]*)\)", predicate)
    if match is None:
        return set()
    return set(re.findall(r"'([^']+)'", match.group(1)))


def _has_predicate(obj: Any, required: Iterable[str], source_values: set[str] | None = None) -> bool:
    predicate = _predicate(obj)
    if not predicate or any(fragment not in predicate for fragment in required):
        return False
    return source_values is None or _source_values(predicate) == source_values


def _find_unique(
    table: Table,
    columns: Iterable[str],
    required_predicate: Iterable[str],
    source_values: set[str] | None = None,
) -> Any | None:
    expected = frozenset(columns)
    for obj in _unique_objects(table):
        if frozenset(_columns(obj)) != expected:
            continue
        if _has_predicate(obj, required_predicate, source_values):
            return obj
    return None


def _has_unpredicated_code_ts(table: Table) -> bool:
    return any(_is_unpredicated_code_ts(obj) for obj in _unique_objects(table))


def _source_check(table: Table) -> CheckConstraint | None:
    expected = f"ck_{table.name}_source"
    named = [
        constraint
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint) and constraint.name == expected
    ]
    return named[0] if named else None


def _check_source_in_values(table: Table) -> set[str] | None:
    constraint = _source_check(table)
    if constraint is None:
        return None
    predicate = re.sub(r"\s+", " ", str(constraint.sqltext).replace('"', "").lower()).strip()
    values = _source_values(predicate)
    return values or None


def _primary_key_shape(table: Table) -> tuple[str, ...]:
    return _columns(table.primary_key)


def _licence_nullable(table: Table) -> bool:
    column = table.c.get("source_licence_id")
    return column is not None and column.nullable is True


def _revision_values(source: str) -> list[str]:
    tree = ast.parse(source)
    values: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(target, ast.Name) and target.id == "revision" for target in targets):
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            values.append(value.value)
    return values


def test_migration_directory_and_revisions_are_readable() -> None:
    assert MIGRATIONS.is_dir(), f"迁移目录不存在或不可读：{MIGRATIONS}"
    paths = sorted(MIGRATIONS.glob("*.py"))
    assert paths, f"迁移目录没有 Python 文件：{MIGRATIONS}"

    revisions: list[str] = []
    for path in paths:
        source = path.read_text(encoding="utf-8")
        found = _revision_values(source)
        assert len(found) == 1, f"{path} 必须包含唯一可读的 revision = \"...\""
        assert found[0], f"{path} 的 revision 不得为空"
        revisions.append(found[0])
    assert len(revisions) == len(set(revisions)), "迁移 revision 必须全局唯一"


@pytest.mark.parametrize("table", TABLES, ids=lambda table: table.name)
def test_two_licences_same_minute_have_distinct_unique_keys(table: Table) -> None:
    licence_key = ("code", "ts", "source", "source_licence_id", "revision")
    index = _find_unique(table, licence_key, ("source_licence_id is not null",), LICENSED_SOURCES)
    assert index is not None
    assert "source_licence_id" in _columns(index)
    assert "source" in _columns(index)

    first_row = {
        "code": "SYN001.SH",
        "ts": "2026-11-02T10:31:00+08:00",
        "source": "mairui",
        "source_licence_id": "00000000-0000-4000-8000-000000000001",
        "revision": 0,
    }
    second_row = {**first_row, "source_licence_id": "00000000-0000-4000-8000-000000000002"}
    first_key = tuple(first_row[column] for column in _columns(index))
    second_key = tuple(second_row[column] for column in _columns(index))
    assert first_key != second_key
    assert first_row["source_licence_id"] != first_row["source"]


@pytest.mark.parametrize("table", TABLES, ids=lambda table: table.name)
def test_legacy_and_tdx_local_use_separate_partial_keys(table: Table) -> None:
    assert _licence_nullable(table)
    legacy = _find_unique(
        table,
        ("code", "ts"),
        ("source is null", "source_licence_id is null"),
    )
    offline = _find_unique(
        table,
        ("code", "ts", "source", "revision"),
        ("source_licence_id is null",),
        OFFLINE_SOURCES,
    )
    assert legacy is not None
    assert offline is not None
    assert legacy is not offline
    assert not _has_unpredicated_code_ts(table)
    assert "source_licence_id" not in _columns(offline)


@pytest.mark.parametrize("table", TABLES, ids=lambda table: table.name)
def test_i2_primary_key_shape_and_no_unpredicated_code_ts(table: Table) -> None:
    expected = ("ts", "row_id") if table.name in HYPERTABLES else ("row_id",)
    assert _primary_key_shape(table) == expected
    assert not _has_unpredicated_code_ts(table)


@pytest.mark.parametrize("table", TABLES, ids=lambda table: table.name)
def test_i2_content_fingerprint_partial_keys(table: Table) -> None:
    assert table.c.content_fingerprint.nullable is True
    fingerprint_key = ("code", "ts", "source", "source_licence_id", "content_fingerprint")
    licence_fingerprint = _find_unique(
        table,
        fingerprint_key,
        ("source_licence_id is not null",),
        LICENSED_SOURCES,
    )
    offline_fingerprint = _find_unique(
        table,
        fingerprint_key,
        ("source_licence_id is null",),
        OFFLINE_SOURCES,
    )
    assert licence_fingerprint is not None
    assert offline_fingerprint is not None
    assert "content_fingerprint" in _columns(licence_fingerprint)
    assert "content_fingerprint" in _columns(offline_fingerprint)


@pytest.fixture
def migdb() -> Iterator[str]:
    """为每个运行时用例在隔离 PG 上创建独立库，仅写入虚构夹具。"""
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.fail("运行 I2 迁移测试必须设置 AIA_TEST_DATABASE_URL")
    base = urlsplit(preset)
    base = base._replace(scheme=base.scheme.split("+", 1)[0])
    name = "tt106_i2_" + secrets.token_hex(8)
    database = sql.Identifier(name)
    with psycopg.connect(base.geturl(), autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            url = base._replace(path=f"/{name}").geturl()
            with psycopg.connect(url, connect_timeout=5) as conn:
                assert conn.execute("SELECT current_database()").fetchone() == (name,)
            yield url
        finally:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(database))


def _alembic(db_url: str, command: str, revision: str, *, refusal: str | None = None) -> None:
    env = {
        name: os.environ[name]
        for name in os.environ
        if name not in {"APP_MASTER_KEY", "MAIRUI_LICENCE", "AIA_TEST_DATABASE_URL"}
    }
    env.update(
        DATABASE_URL=db_url, APP_ENV="test", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8"
    )
    result = subprocess.run(
        [sys.executable, "-m", "alembic", command, revision],
        cwd=BACKEND,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    output = result.stdout.replace(db_url, "<测试库地址>")
    if refusal is None:
        assert result.returncode == 0, output
    else:
        assert result.returncode != 0, f"预期 Alembic 拒绝降级：{refusal}"
        assert refusal in output, output


def _insert_market_row(conn: psycopg.Connection, table: str, **values: Any) -> None:
    conn.execute(
        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier("market", table),
            sql.SQL(", ").join(map(sql.Identifier, values)),
            sql.SQL(", ").join(sql.Placeholder() for _ in values),
        ),
        tuple(values.values()),
    )


def _seed_legacy_rows(conn: psycopg.Connection, table: str) -> None:
    sources = {
        "quotes_snapshot": (None, None, None),
        "realtime_quotes": (None, "ssjy_more", "ssjy_all"),
        "minute_bars": (None, "pro_latest", "pro_history"),
        "minute5_bars": (None, "pro_history", "tdx_local"),
    }
    for index, source in enumerate(sources[table]):
        ts = datetime(2026, 11, 2, 1, 35 + 5 * index, tzinfo=UTC)
        price = Decimal("12.3456") + index
        row: dict[str, Any] = {
            "code": f"SYN00{index}.SH",
            "ts": ts,
            "fetched_at": ts + timedelta(seconds=10),
        }
        if table == "quotes_snapshot":
            row.update(price=price, pct_change=None, payload=Jsonb({"synthetic": index}))
        else:
            row.update(
                source=source,
                open=price,
                high=price + 1,
                low=price - 1,
                volume=101 + index,
                amount=price * 101,
            )
            if table in MINUTE_TABLES:
                row.update(close=price)
            else:
                row.update(price=price, pre_close=price - 1, pct_change=Decimal("1.25"))
        _insert_market_row(conn, table, **row)


def _market_state(conn: psycopg.Connection, table: str) -> tuple[tuple[str, ...], list[dict[str, Any]]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            sql.SQL("SELECT * FROM {} ORDER BY code, ts").format(sql.Identifier("market", table))
        )
        assert cursor.description is not None
        return tuple(column.name for column in cursor.description), cursor.fetchall()


def _assert_revision(conn: psycopg.Connection, revision: str) -> None:
    assert conn.execute("SELECT version_num FROM public.alembic_version").fetchall() == [(revision,)]


class TestI2Migration:
    pytestmark = pytest.mark.integration

    @pytest.fixture(autouse=True)
    def deny_network(self) -> None:
        """仅本类覆盖离线 fixture，以连接隔离 PostgreSQL。"""

    @pytest.mark.parametrize("table", TABLES, ids=lambda table: table.name)
    def test_legacy_rows_are_not_backfilled_with_licence(self, migdb: str, table: Table) -> None:
        _alembic(migdb, "upgrade", "0038")
        with psycopg.connect(migdb, autocommit=True) as conn:
            _assert_revision(conn, "0038")
            # 新建库没有压缩策略，旧行只进入未压缩的 chunk。
            _seed_legacy_rows(conn, table.name)
            old_columns, before = _market_state(conn, table.name)
            if table.name in MINUTE_TABLES:
                assert "source_licence_id" in old_columns
            else:
                assert "source_licence_id" not in old_columns
            assert len(before) == 3

            _alembic(migdb, "upgrade", "0039")
            _assert_revision(conn, "0039")
            columns, after = _market_state(conn, table.name)
            assert "source_licence_id" in columns
            nonnull_licences = sql.SQL(
                "SELECT count(*) FROM {} WHERE source_licence_id IS NOT NULL"
            ).format(sql.Identifier("market", table.name))
            assert conn.execute(nonnull_licences).fetchone() == (0,)
            assert len(after) == len(before)
            row_ids = {row["row_id"] for row in after}
            assert None not in row_ids
            assert len(row_ids) == len(before)
            assert all(row["revision"] == 0 for row in after)
            assert [{column: row[column] for column in old_columns} for row in after] == before
            assert all(row["content_fingerprint"] is None for row in after)
            if table.name in MINUTE_TABLES:
                assert all(row["is_final"] is None for row in after)
            if table.name == "quotes_snapshot":
                assert all(row["source"] is None for row in after)

    @pytest.mark.parametrize(
        ("table", "guard"),
        [
            pytest.param(table.name, guard, id=f"{table.name}-{guard}")
            for table in TABLES
            for guard in ("licence", "revision")
        ]
        + [
            pytest.param("quotes_snapshot", "mairui", id="quotes_snapshot-mairui"),
            pytest.param("minute_bars", "is_final", id="minute_bars-is_final"),
            pytest.param("minute5_bars", "is_final", id="minute5_bars-is_final"),
        ],
    )
    def test_i2_downgrade_refuses_new_ownership_rows(self, migdb: str, table: str, guard: str) -> None:
        _alembic(migdb, "upgrade", "0039")
        with psycopg.connect(migdb, autocommit=True) as conn:
            _assert_revision(conn, "0039")
            row: dict[str, Any] = {
                "code": "SYN099.SH",
                "ts": datetime(2026, 11, 2, 1, 35, tzinfo=UTC),
                "source": None,
                "source_licence_id": None,
                "revision": 0,
            }
            if table in MINUTE_TABLES:
                row["is_final"] = None
            if guard == "licence":
                row["source_licence_id"] = uuid4()
                if table in MINUTE_TABLES:
                    row["source"] = "mairui"
                # 快照和实时表用 NULL source，使该行只命中证书检查。
            elif guard == "revision":
                row["revision"] = 1
            elif guard == "is_final":
                row["is_final"] = False
            else:
                row["source"] = "mairui"

            if guard == "mairui":
                # 模拟待验证约束下遗留的快照，仅命中 source 条件，独立于证书条件。
                constraint = "ck_quotes_snapshot_source_licence_relation"
                with conn.transaction():
                    definition = conn.execute(
                        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE conrelid = 'market.quotes_snapshot'::regclass AND conname = %s",
                        (constraint,),
                    ).fetchone()
                    assert definition is not None
                    conn.execute(
                        sql.SQL("ALTER TABLE market.quotes_snapshot DROP CONSTRAINT {}")
                        .format(sql.Identifier(constraint))
                    )
                    _insert_market_row(conn, table, **row)
                    conn.execute(
                        sql.SQL("ALTER TABLE market.quotes_snapshot ADD CONSTRAINT {} {} NOT VALID")
                        .format(sql.Identifier(constraint), sql.SQL(definition[0]))
                    )
            else:
                _insert_market_row(conn, table, **row)
            before = {item.name: _market_state(conn, item.name) for item in TABLES}
            assert len(before[table][1]) == 1

            _alembic(
                migdb, "downgrade", "0038",
                refusal=(
                    f"RuntimeError: refusing downgrade 0039: {table} "
                    "has new ownership rows; data loss avoided"
                ),
            )
            _assert_revision(conn, "0039")
            assert {item.name: _market_state(conn, item.name) for item in TABLES} == before

    def test_i2_downgrade_preserves_legacy_rows(self, migdb: str) -> None:
        _alembic(migdb, "upgrade", "0038")
        with psycopg.connect(migdb, autocommit=True) as conn:
            _assert_revision(conn, "0038")
            for table in TABLES:
                _seed_legacy_rows(conn, table.name)
            before = {table.name: _market_state(conn, table.name) for table in TABLES}

            _alembic(migdb, "upgrade", "0039")
            _assert_revision(conn, "0039")
            for table in TABLES:
                _, rows = _market_state(conn, table.name)
                assert len(rows) == 3
                assert all(row["source_licence_id"] is None and row["revision"] == 0 for row in rows)

            _alembic(migdb, "downgrade", "0038")
            _assert_revision(conn, "0038")
            assert {table.name: _market_state(conn, table.name) for table in TABLES} == before


def _server_default_text(column: Any) -> str:
    default = column.server_default
    if default is None:
        return ""
    argument = getattr(default, "arg", default)
    return str(argument)


def test_nullable_market_values_do_not_default_to_zero() -> None:
    expected = {
        quotes_snapshot: ("price", "pct_change"),
        realtime_quotes: ("price", "open", "high", "low", "pre_close", "volume", "amount", "pct_change"),
        minute_bars: ("open", "high", "low", "close", "volume", "amount"),
        minute5_bars: ("open", "high", "low", "close", "volume", "amount"),
    }
    for table, names in expected.items():
        for name in names:
            column = table.c[name]
            assert column.nullable is True
            assert not ZERO_DEFAULT.search(_server_default_text(column))


def test_i2_minute_finality_remains_nullable_for_legacy_rows() -> None:
    for table in (minute_bars, minute5_bars):
        assert table.c.is_final.nullable is True


def test_existing_source_checks_keep_i2_allowed_values() -> None:
    for table in (realtime_quotes, minute_bars, minute5_bars):
        assert table.c.source.nullable is True
        constraint = _source_check(table)
        assert constraint is not None
        assert constraint.name == f"ck_{table.name}_source"
        assert _check_source_in_values(table) == EXPECTED_SOURCE_CHECKS[table.name]


def test_quotes_snapshot_source_check_allows_mairui() -> None:
    assert quotes_snapshot.c.source.nullable is True
    constraint = _source_check(quotes_snapshot)
    assert constraint is not None
    assert constraint.name == "ck_quotes_snapshot_source"
    assert _check_source_in_values(quotes_snapshot) == LICENSED_SOURCES
