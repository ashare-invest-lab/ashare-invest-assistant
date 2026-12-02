# ruff: noqa: S101
"""0047 清除回归。每例独建一个有库名守卫的 PG 库，仅含虚构数据。"""

import json
import os
import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, event, select, text
from sqlalchemy.exc import DBAPIError

from app.cli import delete_user_data as cli
from app.db.base import metadata
from app.db.tables.licences import user_data_licences
from tests import test_readers_4_versions_migration_pg as ledger

TABLES = {f"market.{name}": metadata.tables[f"market.{name}"] for name in ledger.TABLES}
ROOT = Path(__file__).resolve().parents[3]
GRANTS = ROOT / "deploy/db/roles/grants.sql"
EXPECTED_HEAD = json.loads(
    (ROOT / "tests/backend/milestone/tt21_mainline.json").read_text(encoding="utf-8")
)["expected_head"]
ROLES = ("aia_api", "aia_ingest", "aia_maint")
Owner = tuple[UUID, UUID]


def _ensure_roles(engine: Engine, tmp_path: Path) -> None:
    """Create the DB roles through the deploy entry point, or its exact fallback DDL."""
    with engine.connect() as conn:
        existing = set(conn.scalars(text("SELECT rolname FROM pg_roles")))
    missing = set(ROLES) - existing
    if not missing:
        return
    if shutil.which("psql"):
        pwdir = tmp_path / "roles"
        env = {
            **os.environ,
            "PGHOST": engine.url.host or "127.0.0.1",
            "PGPORT": str(engine.url.port or 5432),
            "PGUSER": engine.url.username or "postgres",
            "PGPASSWORD": engine.url.password or "",
            "PGDATABASE": engine.url.database or "",
            "AIA_DB_ROLE_PASSWORD_DIR": str(pwdir),
        }
        bash = shutil.which("bash") or "/bin/bash"
        subprocess.run(  # noqa: S603 - repository script with fixed arguments
            [bash, str(ROOT / "deploy/scripts/db-role-passwords.sh"), str(pwdir)],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(  # noqa: S603 - repository script with fixed arguments
            [bash, str(ROOT / "deploy/db/roles/apply-roles.sh")],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return
    # Local clientless fallback: the same role DDL as the official entry point.
    with engine.begin() as conn:
        for role in sorted(missing):
            conn.exec_driver_sql(f"CREATE ROLE {role} LOGIN")
        conn.exec_driver_sql(
            "ALTER ROLE aia_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOREPLICATION NOBYPASSRLS INHERIT"
        )
        conn.exec_driver_sql(
            "ALTER ROLE aia_ingest LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOREPLICATION NOBYPASSRLS INHERIT"
        )
        conn.exec_driver_sql(
            "ALTER ROLE aia_maint LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOREPLICATION NOBYPASSRLS NOINHERIT"
        )


@pytest.fixture
def database(
    record_testsuite_property: Callable[[str, str], None],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[Engine]:
    monkeypatch.setenv("AIA_IMPORTS_DIR", str(tmp_path))
    with ledger.disposable_database(record_testsuite_property) as engine:
        _ensure_roles(engine, tmp_path)
        ledger._migrate(engine, "upgrade", "head")
        # 前两段设置服务角色 DML 和队列撤权，后三段是 T-T24 的维护授权。
        script = GRANTS.read_text(encoding="utf-8")
        with engine.begin() as conn:
            assert ledger._version(conn) == EXPECTED_HEAD
            for tag in ("grants", "purges", "maint", "o33", "o60_gate_funcs"):
                start = script.index(f"DO ${tag}$")
                end = script.index(f"\n${tag}$;", start) + len(f"\n${tag}$;")
                conn.exec_driver_sql(script[start:end], execution_options={"no_parameters": True})
        yield engine


def _owner(conn: Connection) -> Owner:
    lid = ledger._licence(conn)
    uid = conn.execute(
        select(user_data_licences.c.user_id).where(user_data_licences.c.id == lid)
    ).scalar_one()
    return uid, lid


def _seed_readers(conn: Connection, lid: UUID) -> None:
    for spec in ledger.VERSION_TABLES:
        receipt = ledger._version_receipt(conn, lid, spec)
        version = ledger._version_values(spec, receipt)
        table = TABLES[f"market.{spec.name}"]
        if spec is ledger.FUND_FLOW:
            version.update(is_final=True, finality_receipt_id=receipt["receipt_id"])
        conn.execute(table.insert().values(version))
        if spec is ledger.FINANCIAL:
            version.update(is_restated=True, supersedes_id=version["id"], id=uuid4(), revision=2)
            conn.execute(table.insert().values(version))
        conn.execute(
            TABLES[f"market.{spec.observation}"]
            .insert()
            .values(ledger._observation_values(spec, version))
        )


def _seed_personal(conn: Connection, code: str) -> Owner:
    uid, lid = _owner(conn)
    for statement in (
        """INSERT INTO app.watchlist_items (user_id,security_code,note)
           VALUES (:uid,:code,'synthetic')""",
        """INSERT INTO app.data_snapshots (user_id,licence_id,purpose,items,hash)
           VALUES (:uid,:lid,'screen',jsonb_build_array(CAST(:code AS text)),'synthetic')""",
        """INSERT INTO app.audit_logs
               (actor_id,actor_role,action,target_type,target_id,detail,ip_hash)
           VALUES (:uid,'user','test.purge-fixture','user',:target,
                   jsonb_build_object('security_code',CAST(:code AS text)),'synthetic')""",
        """INSERT INTO market.quotes_snapshot (code,ts,price,source,source_licence_id)
           VALUES (:code,:at,1,'mairui',:lid)""",
    ):
        conn.execute(
            text(statement),
            {"uid": uid, "target": str(uid), "lid": lid, "code": code, "at": ledger.AT},
        )
    return uid, lid


@pytest.fixture
def people(database: Engine) -> tuple[Owner, Owner]:
    with database.begin() as conn:
        target = _seed_personal(conn, "999991.SH")
        bystander = _seed_personal(conn, "999992.SH")
        conn.execute(
            text("""INSERT INTO app.data_snapshots (purpose,items,hash)
                             VALUES ('screen','["999993.SH"]','synthetic-market')""")
        )
        conn.execute(
            text("""INSERT INTO market.quotes_snapshot (code,ts,price)
                             VALUES ('999993.SH',:at,3)"""),
            {"at": ledger.AT},
        )
    return target, bystander


PERSONAL = {
    "app.users": "id=:uid",
    "app.user_data_licences": "user_id=:uid",
    "app.watchlist_items": "user_id=:uid",
    "app.data_snapshots": "user_id=:uid OR licence_id=:lid",
    "app.audit_logs": "actor_id=:uid OR target_id=:target",
    "market.quotes_snapshot": "source_licence_id=:lid",
}
MARKET = {
    "app.data_snapshots": "user_id IS NULL AND licence_id IS NULL",
    "market.quotes_snapshot": "source_licence_id IS NULL",
}
READERS = dict.fromkeys(TABLES, "source_licence_id=:lid")


def _snapshot(
    conn: Connection,
    predicates: dict[str, str],
    owner: Owner | None = None,
) -> dict[str, tuple[int, str]]:
    params = {} if owner is None else {"uid": owner[0], "target": str(owner[0]), "lid": owner[1]}
    result = {}
    for table, predicate in predicates.items():
        # 表名与 WHERE 来自上述常量。只取数量和全行有序聚合的 SHA-256。
        query = text(f"""
            SELECT count(*), encode(sha256(convert_to(
                coalesce(jsonb_agg(to_jsonb(r) ORDER BY to_jsonb(r)::text), '[]')::text,
                'UTF8')), 'hex') FROM {table} r WHERE {predicate}
        """)  # noqa: S608
        count, digest = conn.execute(query, params).one()
        result[table] = (count, digest)
    return result


def _all_snapshots(
    database: Engine, people: tuple[Owner, Owner]
) -> list[dict[str, tuple[int, str]]]:
    with database.connect() as conn:
        return [
            *(_snapshot(conn, PERSONAL | READERS, owner) for owner in people),
            _snapshot(conn, MARKET),
            _snapshot(conn, {"app.audit_logs": "true"}),
        ]


def _maint(conn: Connection) -> None:
    conn.exec_driver_sql("SET LOCAL ROLE aia_maint")
    assert conn.scalar(text("SELECT current_user")) == "aia_maint"


def _plan(conn: Connection, uid: UUID) -> cli.Plan:
    _maint(conn)
    plan = cli.build_plan(conn, uid)
    assert plan.unknown_triggers == []
    assert plan.blockers == []
    assert plan.pending_readable
    return plan


def _purge(database: Engine, uid: UUID) -> dict[str, int]:
    with database.begin() as conn:
        return cli.run_purge(conn, _plan(conn, uid))


def test_purge_execute_passes_with_empty_reader_tables(database: Engine) -> None:
    with database.begin() as conn:
        uid, lid = _owner(conn)
    with database.begin() as conn:
        plan = _plan(conn, uid)
        assert set(TABLES) <= set(plan.market_tables)
        assert {t: n for action, t, n in plan.counts if action == "delete" and t in TABLES} == (
            dict.fromkeys(TABLES, 0)
        )
        rows = cli.run_purge(conn, plan)
    with database.connect() as conn:
        assert all(rows[f"delete:{name}"] == 0 for name in TABLES)
        result = _snapshot(
            conn, {"app.users": "id=:uid", "app.user_data_licences": "id=:lid"}, (uid, lid)
        )
        assert all(n == 0 for n, _ in result.values())
        detail = conn.execute(
            text("SELECT detail FROM app.audit_logs WHERE action=:action"),
            {"action": cli.AUDIT_ACTION},
        ).scalar_one()
        assert all(detail["rows"].get(f"delete:{name}", 0) == 0 for name in TABLES)


def test_purge_deletes_target_rows_in_all_six_reader_tables(database: Engine) -> None:
    with database.begin() as conn:
        owner = _owner(conn)
        _seed_readers(conn, owner[1])
        before = _snapshot(conn, READERS, owner)
        assert all(n > 0 for n, _ in before.values())
    with database.begin() as conn:
        plan = _plan(conn, owner[0])
        assert [name for name in plan.market_tables if name in TABLES] == sorted(TABLES)
        for name in TABLES:
            for suffix in ("_default", "_p202612"):
                assert (
                    conn.scalar(
                        text("""SELECT app.purge_row_owner(:tbl, jsonb_build_object(
                                'source_licence_id', CAST(:lid AS uuid)))"""),
                        {"tbl": name + suffix, "lid": owner[1]},
                    )
                    == owner[0]
                )
        for function in ("app.purge_row_owner", "app.purge_row_owner_pre0044"):
            assert conn.scalar(
                text("SELECT has_function_privilege(current_user, :signature, 'EXECUTE')"),
                {"signature": f"{function}(text,jsonb)"},
            )
        rows = cli.run_purge(conn, plan)
    with database.connect() as conn:
        assert all(rows[f"delete:{name}"] == n for name, (n, _) in before.items())
        assert all(n == 0 for n, _ in _snapshot(conn, READERS, owner).values())


def test_purge_keeps_bystander_reader_rows_and_rejects_their_delete(
    database: Engine,
    people: tuple[Owner, Owner],
) -> None:
    target, bystander = people
    with database.begin() as conn:
        for _, lid in people:
            _seed_readers(conn, lid)
        before = _snapshot(conn, READERS, bystander)
        assert all(n > 0 for n, _ in before.values())
    _purge(database, target[0])
    with database.connect() as conn:
        assert _snapshot(conn, READERS, bystander) == before
    for role in ("aia_maint", "aia_api", "aia_ingest"):
        for table in TABLES.values():
            with database.connect() as conn:
                conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
                assert conn.scalar(text("SELECT current_user")) == role
                with pytest.raises(DBAPIError) as error:
                    conn.execute(table.delete().where(table.c.source_licence_id == bystander[1]))
            ledger._assert_sqlstate(error.value, "23001")
    for name in TABLES:
        with pytest.raises(DBAPIError, match="禁止 TRUNCATE") as error, database.begin() as conn:
            conn.exec_driver_sql(f"TRUNCATE {name} CASCADE")
        ledger._assert_sqlstate(error.value, "23001")


def test_purge_failure_mid_transaction_rolls_back_reader_rows_and_status(
    database: Engine,
    people: tuple[Owner, Owner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with database.begin() as conn:
        for _, lid in people:
            _seed_readers(conn, lid)
    before = _all_snapshots(database, people)
    with database.connect() as conn:
        plan = _plan(conn, people[0][0])
        monkeypatch.setattr(
            cli, "LICENCES_STEP", cli.Step("app.fixture_missing_licences", "delete", cli.UID)
        )
        with pytest.raises(DBAPIError, match="fixture_missing_licences") as error:
            cli.run_purge(conn, plan)
    ledger._assert_sqlstate(error.value, "42P01")
    assert _all_snapshots(database, people) == before
    with database.connect() as conn:
        assert (
            conn.scalar(text("SELECT status FROM app.users WHERE id=:uid"), {"uid": people[0][0]})
            == "disabled"
        )
        assert (
            conn.scalar(
                text("SELECT count(*) FROM app.audit_logs WHERE action=:action"),
                {"action": cli.AUDIT_ACTION},
            )
            == 0
        )


def test_purge_regression_dry_run_and_execute_on_0047(
    database: Engine,
    people: tuple[Owner, Owner],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = _all_snapshots(database, people)
    uid = str(people[0][0])
    # 仅注入一次性库连接，CLI 自身照常检查 current_user、只读事务及确认串。
    maint = database.execution_options()
    event.listen(maint, "begin", _maint)
    monkeypatch.setattr(cli, "_urls", lambda: ("fixture", None, True))
    monkeypatch.setattr(cli, "engine_for", lambda _url: maint)
    args = ["--user-id", uid]
    assert cli.main(args) == 0
    assert "未做任何修改" in capsys.readouterr().out
    assert _all_snapshots(database, people) == before
    assert cli.main([*args, "--execute"], confirm=lambda _: uid) == 0
    assert "已提交" in capsys.readouterr().out
    with database.connect() as conn:
        assert all(n == 0 for n, _ in _snapshot(conn, PERSONAL, people[0]).values())


def test_purge_regression_bystander_and_market_level_unchanged(
    database: Engine,
    people: tuple[Owner, Owner],
) -> None:
    target, bystander = people
    with database.connect() as conn:
        personal, market = _snapshot(conn, PERSONAL, bystander), _snapshot(conn, MARKET)
        assert all(n == 1 for n, _ in (*personal.values(), *market.values()))
    _purge(database, target[0])
    with database.connect() as conn:
        assert _snapshot(conn, PERSONAL, bystander) == personal
        assert _snapshot(conn, MARKET) == market
        assert conn.execute(
            text("""
            SELECT actor_id,target_id,ip_hash,detail FROM app.audit_logs
            WHERE action='test.purge-fixture' AND actor_id IS NULL
        """)
        ).one() == (None, None, None, {})
        actor, ref, detail = conn.execute(
            text("""
            SELECT actor_id,target_id,detail FROM app.audit_logs WHERE action=:action
        """),
            {"action": cli.AUDIT_ACTION},
        ).one()
        assert actor is None
        assert ref is None
        assert set(detail) == {"rows"}
        assert all(type(n) is int for n in detail["rows"].values())


def test_purge_regression_rollback_restores_all(
    database: Engine,
    people: tuple[Owner, Owner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _all_snapshots(database, people)
    with database.connect() as conn:
        plan = _plan(conn, people[0][0])
        # 在真实的自选删除后、同事务内制造除零；只读的计划阶段不注入故障。
        steps = list(cli.STEPS)
        index = next(i for i, step in enumerate(steps) if step.table == "app.watchlist_items")
        fault = cli.Step(
            "app.users",
            "delete",
            "id=:uid AND status='purging' AND "
            "(SELECT 1/count(*) FROM app.watchlist_items WHERE user_id=:uid)=0",
        )
        steps.insert(index + 1, fault)
        monkeypatch.setattr(cli, "STEPS", tuple(steps))
        with pytest.raises(DBAPIError) as error:
            cli.run_purge(conn, plan)
    ledger._assert_sqlstate(error.value, "22012")
    assert _all_snapshots(database, people) == before


def test_trigger_allowlist_matches_reader_table_triggers(database: Engine) -> None:
    with database.connect() as conn:
        actual = set(conn.execute(text(cli._TRIGGERS_SQL), {"tables": list(TABLES)}))
        expected = {(name, "trg_no_truncate", "app.reject_truncate") for name in TABLES}
        for name, table in TABLES.items():
            expected.add((name, f"trg_{table.name}_immutable", "app.reject_mutation"))
        expected.add(
            (
                "market.reader_ingest_receipts",
                "trg_reader_ingest_receipts_committed",
                "app.reject_mutation",
            )
        )
        assert (
            actual == expected == {entry for entry in cli.TRIGGER_ALLOWLIST if entry[0] in TABLES}
        )
        assert (
            conn.scalar(text("SELECT to_regprocedure('market.reject_reader_version_mutation()')"))
            is None
        )
