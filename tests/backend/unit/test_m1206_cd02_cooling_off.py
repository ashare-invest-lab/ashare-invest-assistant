"""RS-03：在隔离临时 PG 中验证虚构用户、账户、证券与交易日历。"""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from itertools import product
from pathlib import Path
from threading import Barrier
from typing import Any, Literal
from unittest.mock import patch

import psycopg
import pytest
from app.api.v1 import restrictions
from app.auth.deps import AuthContext, current_auth, get_engine, get_redis, load_user
from app.auth.sessions import Session
from app.config import Settings, get_settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.accounts import accounts, broker_position_snapshots, import_batches
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import suggestion_threads, suggestions
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import (
    candidate_signal_events,
    candidate_signals,
    non_executable_reasons,
    user_restrictions,
)
from app.db.tables.strategy import (
    engine_policies,
    risk_events,
    strategies,
    strategy_instances,
    strategy_versions,
)
from app.db.tables.users import users
from app.main import create_app
from app.marketdata.trading_days import trading_day_expiry
from app.risk import events, worker
from app.risk.evaluation import Inputs, observation
from app.risk.rc1 import SH, Facts
from app.signals import service
from app.signals.models import Evidence, MarketFacts, SignalInput
from app.suggestions.models import Conclusion
from app.suggestions.risk import RiskContext
from app.workers import assembly, jobs
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import (
    Connection,
    Engine,
    Row,
    Table,
    create_engine,
    delete,
    insert,
    select,
    text,
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, DataError, IntegrityError

from tests.backend.unit import _cd02_head_template as head_template

CODE = "999991.SH"
API = "/api/v1/restrictions"
ROOT = Path(__file__).resolve().parents[3]
RULE = {
    "id": "R1",
    "role": "entry",
    "dimension": "technical",
    "expr": "f.close_qfq > 0",
}
OPEN_DAYS = {1, 2, 8, 9, 12, 13}


def _bj(day: int, hour: int = 10, minute: int = 0) -> dt.datetime:
    return dt.datetime(2030, 10, day, hour, minute, tzinfo=SH)


def _loopback_pg_url(raw: str | None) -> URL:
    if not raw:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL")
    try:
        base = make_url(raw)
    except (ArgumentError, ValueError):
        pytest.skip("只使用独立 PostgreSQL 测试库")
    if (
        base.get_backend_name() not in {"postgres", "postgresql"}
        or base.query
        or base.host not in {"127.0.0.1", "localhost", "::1"}
        or base.port is None
        or not 1 <= base.port <= 65535
    ):
        pytest.skip("测试库须指定回环 PostgreSQL 地址与端口，且不带查询参数")
    return base


@pytest.fixture
def engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    base = _loopback_pg_url(os.environ.get("AIA_TEST_DATABASE_URL"))
    try:
        admin = head_template.connect(base, "postgres")
    except psycopg.OperationalError:
        pytest.skip("隔离 PG 连不上")
    with admin:
        if not admin.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = 'aia_halt_clear_owner'"
        ).fetchone():
            pytest.skip("隔离 PG 缺少既有迁移所需的维护角色")
        with head_template.session_head_templates(request).clone(admin, base) as isolated:
            db = create_engine(isolated, hide_parameters=True)
            try:
                yield db
            finally:
                db.dispose()


def _head_catalog(conn: psycopg.Connection) -> dict[str, list[Any]]:
    schemas = ["app", "market", "ops", "evaluation"]
    sequences = conn.execute(
        "SELECT schemaname, sequencename FROM pg_sequences WHERE schemaname = ANY(%s) ORDER BY 1, 2",
        (schemas,),
    ).fetchall()
    return {
        "revision": conn.execute("SELECT version_num FROM alembic_version").fetchall(),
        "tables": conn.execute(
            """
            SELECT n.nspname, c.relname, c.relkind FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p') ORDER BY 1, 2
            """,
            (schemas,),
        ).fetchall(),
        "triggers": conn.execute(
            """
            SELECT n.nspname, c.relname, t.tgname, t.tgenabled, pg_get_triggerdef(t.oid)
            FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = ANY(%s) AND NOT t.tgisinternal ORDER BY 1, 2, 3
            """,
            (schemas,),
        ).fetchall(),
        "extensions": conn.execute(
            "SELECT extname, extversion FROM pg_extension ORDER BY 1"
        ).fetchall(),
        "hypertables": conn.execute(
            "SELECT hypertable_schema, hypertable_name FROM timescaledb_information.hypertables "
            "ORDER BY 1, 2"
        ).fetchall(),
        "sequences": [
            (schema, name, conn.execute(
                sql.SQL("SELECT last_value, is_called FROM {}").format(sql.Identifier(schema, name))
            ).fetchone())
            for schema, name in sequences
        ],
        "outbox_grants": conn.execute(
            """
            SELECT attname,
                has_column_privilege('aia_halt_clear_owner', attrelid, attnum, 'SELECT'),
                has_column_privilege('aia_halt_clear_owner', attrelid, attnum, 'UPDATE')
            FROM pg_attribute WHERE attrelid = 'app.daily_bars_outbox'::regclass
                AND attnum > 0 AND NOT attisdropped ORDER BY attname
            """
        ).fetchall(),
        "halt_clear": conn.execute(
            """
            SELECT pg_get_userbyid(proowner), prosecdef FROM pg_proc
            WHERE oid = 'ops.daily_bars_halt_clear(text,uuid,integer)'::regprocedure
            """
        ).fetchall(),
    }


def test_head_template_clone_matches_direct_migration(engine: Engine) -> None:
    base = engine.url
    assert base.database is not None
    reference = "m1206_cd02_direct_" + uuid.uuid4().hex
    with head_template.connect(base, "postgres") as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(reference)))
        try:
            head_template.migrate_head(base.set(database=reference))
            with (
                head_template.connect(base, reference) as direct,
                head_template.connect(base, base.database) as clone,
            ):
                expected = _head_catalog(direct)
                assert _head_catalog(clone) == expected
                assert expected["halt_clear"] == [("aia_halt_clear_owner", True)]
                assert ("status", True, True) in expected["outbox_grants"]
                assert {"timescaledb", "pg_trgm", "btree_gist"} <= {
                    name for name, _ in expected["extensions"]
                }
                assert expected["hypertables"]
                assert {"trg_no_truncate", "trg_signal_events_immutable"} <= {
                    name for _, _, name, _, _ in expected["triggers"]
                }
        finally:
            head_template.drop_database(admin, reference)


def test_head_template_clones_isolate_writes_and_reuse_migration(
    engine: Engine,
) -> None:
    base = engine.url
    templates = head_template.HeadTemplates()
    with (
        head_template.connect(base, "postgres") as admin,
        patch.object(head_template.command, "upgrade", wraps=head_template.command.upgrade) as upgrade,
    ):
        try:
            with templates.clone(admin, base) as first:
                assert first.database is not None
                template = next(iter(templates._names.values()))
                with head_template.connect(base, first.database) as clone:
                    first_identity = clone.execute("SELECT current_database()").fetchone()
                    clone.execute("CREATE TABLE public.cd02_isolation_probe (n int)")
                    clone.execute("INSERT INTO public.cd02_isolation_probe VALUES (1)")
            assert admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (first.database,)
            ).fetchone() is None
            with templates.clone(admin, base) as second:
                assert second.database is not None
                with head_template.connect(base, second.database) as clone:
                    assert clone.execute("SELECT current_database()").fetchone() != first_identity
                    assert clone.execute(
                        "SELECT to_regclass('public.cd02_isolation_probe')"
                    ).fetchone() == (None,)
                assert admin.execute(
                    """
                    SELECT datallowconn, (SELECT count(*) FROM pg_stat_activity WHERE datid = d.oid)
                    FROM pg_database d WHERE datname = %s
                    """,
                    (template,),
                ).fetchone() == (False, 0)
            upgrade.assert_called_once()
        finally:
            templates.close()
        assert admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = ANY(%s)",
            ([template, first.database, second.database],),
        ).fetchall() == []


@pytest.mark.parametrize(
    ("unexpected_session", "ack", "reason"),
    [
        (True, True, "Unexpected session"),
        (False, False, "worker STOP was not acknowledged"),
        (False, None, "worker STOP was not acknowledged"),
    ],
    ids=["worker-named-client", "stop-false", "stop-no-row"],
)
def test_head_template_seal_rejects_and_drops_candidate(
    engine: Engine, monkeypatch: pytest.MonkeyPatch,
    unexpected_session: bool, ack: bool | None, reason: str,
) -> None:
    base = engine.url
    candidates: list[str] = []
    sessions: list[psycopg.Connection] = []
    original_migrate = head_template.migrate_head

    def prepare(url: URL) -> None:
        original_migrate(url)
        assert url.database is not None
        candidates.append(url.database)
        if unexpected_session:
            client = head_template.connect(base, url.database)
            sessions.append(client)
            client.execute("SET application_name = 'TimescaleDB Background Worker Scheduler'")

    monkeypatch.setattr(head_template, "migrate_head", prepare)
    templates = head_template.HeadTemplates()
    with (
        head_template.connect(base, "postgres") as admin,
        patch.object(head_template, "_stop_workers", return_value=None if ack is None else (ack,)) as stop,
    ):
        try:
            with pytest.raises(RuntimeError, match=reason), templates.clone(admin, base):
                pytest.fail("An unsealed template was used")
            if unexpected_session:
                stop.assert_not_called()
            else:
                stop.assert_called_once()
            assert len(candidates) == 1
            assert admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (candidates[0],)
            ).fetchone() is None
            assert admin.execute("SELECT 1").fetchone() == (1,)
        finally:
            for client in sessions:
                client.close()
            templates.close()


def _calendar(conn: Connection, days: range) -> None:
    conn.execute(
        insert(trading_calendar),
        [{"date": _bj(day).date(), "is_open": day in OPEN_DAYS} for day in days],
    )


def _id(conn: Connection, table: Table, **values: object) -> uuid.UUID:
    identifier = uuid.uuid4()
    conn.execute(insert(table).values(id=identifier, **values))
    return identifier


def _stop_loss_control(evidence_ids: list[str]) -> dict[str, Any]:
    return {
        "control": "stop_take",
        "flags": [
            {
                "message": "RC1触发：stop_loss",
                "level": "warning",
                "gated_actions": [],
                "quantity_cap": None,
                "evidence_ids": evidence_ids,
            }
        ],
    }


@dataclass(frozen=True)
class Owner:
    user: uuid.UUID
    account: uuid.UUID
    instance: uuid.UUID


class World:
    def __init__(self, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
        self.engine, self.patch = engine, monkeypatch
        self.settings = Settings(
            _env_file=None,
            app_env="test",
            business=BusinessConfig.model_validate(load_yaml_dir(ROOT / "config")),
        )
        self.at = _bj(1)
        monkeypatch.setattr(jobs, "_engine", lambda _: self.engine)
        monkeypatch.setattr(jobs, "_now", lambda: self.at)
        monkeypatch.setattr(restrictions, "_now", lambda: self.at)
        monkeypatch.setattr(
            worker,
            "inputs",
            lambda *_args, **_kwargs: Inputs(
                account_id=None,
                lot=None,
                position_known=True,
                gaps=[],
                context=RiskContext(
                    observations={
                        key: observation(key, value, self.at, "synthetic")
                        for key, value in [
                            ("price", 10),
                            ("limit_down_price", 5),
                            ("limit_up_price", 15),
                        ]
                    },
                    regime=None,
                    trade_action=None,
                    plan_action=None,
                    invalidated=None,
                    plan_stop_loss=None,
                ),
            ),
        )

    def switch(self, enabled: bool, *, days: int = 3) -> None:
        business = self.settings.business
        risk = business.risk_controls
        execution = risk.executability.model_copy(
            update={
                "cooling_off_after_stop": risk.executability.cooling_off_after_stop.model_copy(
                    update={"enabled": enabled, "days": days},
                ),
            }
        )
        self.settings = self.settings.model_copy(
            update={
                "business": business.model_copy(
                    update={
                        "risk_controls": risk.model_copy(
                            update={"executability": execution}
                        ),
                    }
                ),
            }
        )

    def owner(self, *, with_suggestion: bool = True, time_stop: bool = False) -> Owner:
        with self.engine.begin() as conn:
            stamp = _bj(1, 9)
            label = "fictional_" + uuid.uuid4().hex[:12]
            user = _id(
                conn,
                users,
                username=label,
                display_name=label,
                password_hash=label,
                role="user",
                status="approved",
            )
            account = _id(conn, accounts, user_id=user, name=label, created_at=stamp)
            _id(conn, watchlist_items, user_id=user, security_code=CODE)
            template = _id(conn, strategies, key=label, owner_user_id=user, name=label)
            version = _id(
                conn,
                strategy_versions,
                strategy_id=template,
                version_no=1,
                config_hash=label,
                lifecycle="published",
                published_at=stamp,
                config={
                    "universe": {
                        "pool": "全市场（持仓 ∪ 自选优先）",
                        "security_types": ["stock"],
                        "boards": {"main": True},
                    },
                    "spec": {"rules": [RULE]},
                },
            )
            instance = _id(
                conn,
                strategy_instances,
                user_id=user,
                account_id=account,
                strategy_version_id=version,
                scope="account",
                horizon="short",
                status="active",
                origin="user",
                created_at=stamp,
            )
            if with_suggestion:
                snapshot = _id(
                    conn,
                    data_snapshots,
                    user_id=user,
                    purpose="suggestion",
                    items={},
                    hash=label,
                    created_at=stamp,
                )
                thread = _id(
                    conn,
                    suggestion_threads,
                    user_id=user,
                    account_id=account,
                    security_code=CODE,
                )
                current = _id(
                    conn,
                    suggestions,
                    user_id=user,
                    thread_id=thread,
                    security_code=CODE,
                    snapshot_id=snapshot,
                    seq_no=1,
                    origin="daily_batch",
                    data_status="fresh",
                    created_at=stamp,
                    strategies=[
                        {
                            "instance_id": str(instance),
                            "strategy_version_id": str(version),
                            "action": "buy",
                            "horizon": "short",
                            "stops": {
                                "stop_loss": "9",
                                "take_profit": "11",
                                "time_stop_days": 1 if time_stop else None,
                            },
                        }
                    ],
                )
                conn.execute(
                    suggestion_threads.update()
                    .where(suggestion_threads.c.id == thread)
                    .values(current_suggestion_id=current)
                )
        return Owner(user, account, instance)

    def run(
        self,
        *,
        at: dt.datetime,
        price: str = "8",
        close: bool = False,
        high: str | None = None,
    ) -> None:
        self.at = at
        observed = at.replace(hour=15, minute=0) if close else at
        self.patch.setattr(
            worker,
            "load",
            lambda *_args, **_kwargs: Facts(
                mode="close" if close else "intraday",
                observed_at=observed,
                last=Decimal(price),
                low=Decimal(price),
                high=Decimal(high or price),
                ex_rights=False,
                held=True,
                start=_bj(1).date(),
                calendar={_bj(day).date(): day in OPEN_DAYS for day in range(1, 14)},
            ),
        )
        assert worker.task(self.settings) == 1

    def record(
        self,
        owner: Owner,
        point: str | None,
        *,
        at: dt.datetime,
        days: int | None = 3,
        level: str = "warning",
        unreferenced: tuple[dict[str, Any], ...] = (),
    ) -> None:
        evidence = []
        if point is not None:
            stop = observation(events.STOP_LOSS_TIME, point, at, "synthetic")
            evidence.append(stop.model_dump(mode="json"))
        control = _stop_loss_control([item["id"] for item in evidence])
        control["flags"][0]["level"] = level
        with self.engine.begin() as conn:
            events.record(
                conn,
                owner=owner.user,
                account_id=owner.account,
                instance_id=owner.instance,
                code=CODE,
                name="虚构证券",
                at=at,
                cooling_off_days=days,
                controls=[control],
                evidence=[*evidence, *unreferenced],
            )

    def client(self, owner: Owner) -> TestClient:
        app = create_app(self.settings)
        user = load_user(self.engine, str(owner.user))
        assert user is not None
        auth = AuthContext(
            user=user,
            session=Session(
                user_id=str(owner.user),
                sid_digest="",
                csrf_token="",
                created_at=self.at.isoformat(),
            ),
        )
        app.dependency_overrides.update(
            {
                get_engine: lambda: self.engine,
                get_redis: lambda: None,
                current_auth: lambda: auth,
            }
        )
        return TestClient(app)

    def rows(self, table: Table) -> list[Row[Any]]:
        with self.engine.connect() as conn:
            return list(
                conn.execute(select(table).order_by(table.c.created_at, table.c.id))
            )

    @staticmethod
    def signal(
        at: dt.datetime,
        *,
        action: Literal["buy", "hold"] = "buy",
        extra_evidence: tuple[Evidence, ...] = (),
    ) -> SignalInput:
        ev = observation("f.close_qfq", 12, at, "synthetic")
        explained = {"text": "虚构解释", "expr": None, "evidence_ids": [ev.id]}
        return SignalInput.model_validate(
            {
                "security_code": CODE,
                "proposed_action": action,
                "t_leg": None,
                "score": 85,
                "confidence": {"level": "high", "value": 0.9},
                "stops": {
                    "stop_loss": "9",
                    "take_profit": None,
                    "time_stop_days": None,
                },
                "rule_refs": [
                    {
                        "rule_id": RULE["id"],
                        "role": RULE["role"],
                        "dimension": RULE["dimension"],
                        "snippet_id": None,
                        "snippet_version": None,
                        "value": "12",
                        "passed": True,
                        "threshold": RULE["expr"],
                        "evidence_ids": [ev.id],
                    }
                ],
                "evidence": [ev, *extra_evidence],
                "counter_evidence": [explained],
                "invalidation": [explained],
                "model_refs": [],
                "risk_flags": [],
                "valid_until": None,
                "snapshot_id": uuid.uuid4(),
                "feature_set_version": "synthetic",
                "created_at": at,
                "data_as_of": at,
                "data_status": "fresh",
                "gaps": [],
            }
        )

    def candidate_reasons(self, owner: Owner, at: dt.datetime) -> dict[str, Row[Any]]:
        content = self.signal(at)
        snapshot = content.snapshot_id
        facts = MarketFacts(
            price=Decimal(12),
            required_cash=Decimal(1200),
            is_suspended=False,
            list_days=100,
            limit_locked_up=False,
            limit_locked_down=False,
        )
        raw = content.model_dump(mode="json")
        with self.engine.begin() as conn:
            conn.execute(
                insert(data_snapshots).values(
                    id=snapshot,
                    user_id=owner.user,
                    created_at=at,
                    purpose="candidate",
                    hash=snapshot.hex,
                    items={
                        "signal_input": raw,
                        "market_facts": facts.model_dump(mode="json"),
                        "data_status_block": {
                            k: raw[k] for k in ("data_status", "data_as_of", "gaps")
                        },
                    },
                )
            )
            outcome = service.write_candidate(
                conn,
                user_id=owner.user,
                instance_id=owner.instance,
                content=content,
                facts=facts,
                market_rules=self.settings.business.market_rules,
                same_template_cooldown_days=0,
            )
            assert outcome["id"], outcome
            rows = conn.execute(
                select(non_executable_reasons).where(
                    non_executable_reasons.c.signal_id == uuid.UUID(outcome["id"]),
                )
            )
            return {row.code: row for row in rows}


@pytest.fixture
def world(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> World:
    with engine.begin() as conn:
        _calendar(conn, range(1, 14))
        conn.execute(
            insert(securities).values(
                code=CODE,
                type="stock",
                name="虚构证券",
                exchange="SH",
                board="main",
                listing_status="listed",
            )
        )
    return World(engine, monkeypatch)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_pg_url_accepts_explicit_loopback_port(host: str) -> None:
    url = _loopback_pg_url(f"postgresql+psycopg://{host}:62417/test")
    assert (url.host, url.port, url.database) == (host.strip("[]"), 62417, "test")


@pytest.mark.parametrize(
    "url",
    [
        None,
        "not-a-url",
        "postgresql://localhost:invalid/test",
        "postgresql://localhost/test",
        "postgresql://192.0.2.1:62417/test",
        "postgresql://localhost:62417/test?host=192.0.2.1",
        "sqlite://localhost:62417/test",
    ],
)
def test_pg_url_rejects_unapproved_addresses(url: str | None) -> None:
    with pytest.raises(pytest.skip.Exception):
        _loopback_pg_url(url)


def test_switch_off_keeps_only_risk_event(world: World) -> None:
    owner = world.owner()
    cooling = world.settings.business.risk_controls.executability.cooling_off_after_stop
    assert cooling.enabled is False
    assert cooling.days == 3
    world.run(at=_bj(1))
    (event,) = world.rows(risk_events)
    assert event.detail["payload"]["message"] == "RC1触发：stop_loss"
    assert world.rows(user_restrictions) == []
    assert "COOLING_OFF" not in world.candidate_reasons(owner, _bj(1, 10, 1))


def test_switch_on_stop_loss_creates_single_restriction(world: World) -> None:
    owner = world.owner()
    world.switch(True)
    world.run(at=_bj(1))
    world.run(at=_bj(2))
    (event,) = world.rows(risk_events)
    (row,) = world.rows(user_restrictions)
    assert (row.user_id, row.kind, row.target_type, row.target_id) == (
        owner.user,
        "cooling_off",
        "security",
        CODE,
    )
    assert str(row.source_risk_event_id) == event.detail["payload"]["id"]
    assert row.reason == f"止损事件{row.source_risk_event_id}"
    assert row.until == _bj(9, 15)
    cooling = world.candidate_reasons(owner, _bj(2, 10, 1))["COOLING_OFF"]
    # 编排者暂定：候选沿用 COOLING_OFF 的解除条件。
    release = cooling.release_condition
    assert release["kind"] == "time"
    assert dt.datetime.fromisoformat(release["at"]) == row.until
    assert release["check_on"] == ["schedule"]
    assert release["human_text"] == "冷静期结束"
    assert release["machine_checkable"] is True
    assert cooling.next_check_at == row.until
    with world.client(owner) as client:
        (listed,) = client.get(API).json()["items"]
        assert listed["until"] == "2030-10-09T15:00:00+08:00"


def _archive_input(
    world: World,
    owner: Owner,
    at: dt.datetime,
    *,
    controls: bool = True,
    action: Literal["buy", "hold"] = "hold",
    suspended: bool = False,
    policy: Row[Any] | None = None,
) -> tuple[Conclusion, Row[Any]]:
    stop = observation("rc1.event_at:stop_loss", at.isoformat(), at, "synthetic")
    signal = world.signal(at, action=action, extra_evidence=(stop,))
    facts = MarketFacts(
        price=Decimal(12),
        required_cash=Decimal(1200),
        is_suspended=suspended,
        list_days=100,
        limit_locked_up=False,
        limit_locked_down=False,
    )
    with world.engine.begin() as conn:
        version = conn.execute(
            select(
                strategy_versions.c.id,
                strategy_versions.c.version_no,
                strategies.c.key,
                strategies.c.name,
            )
            .join(strategies, strategy_versions.c.strategy_id == strategies.c.id)
            .where(strategies.c.owner_user_id == owner.user)
        ).one()
        if policy is None:
            policy = conn.execute(
                insert(engine_policies)
                .values(version_no=1, config={"content_sha256": "synthetic"})
                .returning(*engine_policies.c)
            ).one()
        conn.execute(
            insert(data_snapshots).values(
                id=signal.snapshot_id,
                user_id=owner.user,
                created_at=at,
                purpose="signal",
                hash=signal.snapshot_id.hex,
                items={
                    **service.snapshot_items(signal, facts),
                    "engine_policy_version_no": policy.version_no,
                    "content_sha256": policy.config["content_sha256"],
                    "risk_account_id": str(owner.account),
                    "risk_control_evaluation": [_stop_loss_control([stop.id])]
                    if controls
                    else [],
                },
            )
        )
        candidate_id = None
        if action == "buy":
            batch = _id(
                conn,
                import_batches,
                account_id=owner.account,
                user_id=owner.user,
                status="committed",
                kind="positions",
            )
            _id(
                conn,
                broker_position_snapshots,
                account_id=owner.account,
                import_batch_id=batch,
                as_of=at,
                cash_balance=5000,
                cash_available=5000,
                version_no=1,
                created_at=at,
            )
            candidate_id = service.write_candidate(
                conn,
                user_id=owner.user,
                instance_id=owner.instance,
                content=signal,
                facts=facts,
                market_rules=world.settings.business.market_rules,
                same_template_cooldown_days=0,
            )["id"]
            assert candidate_id is not None
        conclusion = Conclusion.model_validate(
            {
                "strategy_version_id": version.id,
                "strategy_key": version.key,
                "strategy_name": version.name,
                "version_no": version.version_no,
                "instance_id": owner.instance,
                "horizon": "short",
                "lifecycle": "published",
                "state": "entry_ok" if action == "buy" else "hold_ok",
                "signal": signal,
                "candidate_signal_id": candidate_id,
                "priority_weight": "1",
                "priority_downweighted": False,
                "dimension_views": [],
                "confidence_components": {
                    "data_completeness": 1,
                    "dimension_agreement": None,
                    "condition_margin": None,
                    "margin_rules": [],
                },
                "reasons": [],
            }
        )
    return conclusion, policy


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_archive_stop_loss_records_configured_cooling_in_same_transaction(
    world: World, enabled: bool
) -> None:
    owner = world.owner(with_suggestion=False)
    world.switch(enabled, days=2)
    at = _bj(1)
    conclusion, policy = _archive_input(world, owner, at)
    with world.engine.begin() as conn:
        archived = assembly.archive_conclusions(
            conn, owner.user, CODE, [conclusion], policy, settings=world.settings
        )
        event = conn.execute(select(risk_events)).one().detail["payload"]
        assert event["message"] == "RC1触发：stop_loss"
        assert event["suggestion_id"] == archived["suggestion"]["id"]
        rows = conn.execute(select(user_restrictions)).all()
        if enabled:
            (row,) = rows
            assert row.user_id == owner.user
            assert str(row.source_risk_event_id) == event["id"]
            assert row.created_at == at
            assert row.until == _bj(8, 15)
        else:
            assert rows == []


@pytest.mark.parametrize("kind", ["take_profit", "time_stop"])
def test_take_profit_and_time_stop_do_not_create(world: World, kind: str) -> None:
    time_stop = kind == "time_stop"
    world.owner(time_stop=time_stop)
    world.switch(True)
    world.run(at=_bj(2, 15), price="10" if time_stop else "12", close=True)
    (event,) = world.rows(risk_events)
    assert event.detail["payload"]["message"] == f"RC1触发：{kind}"
    assert world.rows(user_restrictions) == []


def test_other_user_event_not_affecting(world: World) -> None:
    owner = world.owner()
    other = world.owner(with_suggestion=False)
    world.switch(True)
    world.run(at=_bj(1))
    (row,) = world.rows(user_restrictions)
    assert row.user_id == owner.user
    assert "COOLING_OFF" not in world.candidate_reasons(other, _bj(1, 10, 1))
    with world.client(other) as client:
        assert client.get(API).json()["items"] == []
        assert client.delete(f"{API}/{row.id}").status_code == 404


def test_calendar_boundary_before_1500(world: World) -> None:
    owner = world.owner()
    world.record(owner, _bj(1, 14, 59).astimezone(dt.UTC).isoformat(), at=_bj(1, 15, 5))
    (row,) = world.rows(user_restrictions)
    assert row.until == _bj(9, 15)


@pytest.mark.parametrize("minute", [0, 1])
def test_calendar_boundary_at_1500_and_after(world: World, minute: int) -> None:
    owner = world.owner()
    if minute == 0:
        world.switch(True)
        world.run(at=_bj(1, 15, 5), close=True, high="12")
    else:
        world.record(owner, _bj(1, 15, minute).isoformat(), at=_bj(1, 15, 5))
    (row,) = world.rows(user_restrictions)
    assert row.until == _bj(9, 15)


def test_calendar_boundary_non_trading_day(world: World) -> None:
    owner = world.owner()
    world.record(owner, _bj(5).isoformat(), at=_bj(8))
    (row,) = world.rows(user_restrictions)
    assert row.until == _bj(12, 15)


def test_repeat_event_dedupe_and_new_episode(world: World) -> None:
    owner = world.owner()
    world.switch(True)
    world.run(at=_bj(1))
    (old,) = world.rows(user_restrictions)
    candidate_at = _bj(1) + dt.timedelta(seconds=30)
    cooling = world.candidate_reasons(owner, candidate_at)["COOLING_OFF"]
    world.at = _bj(1, 10, 1)
    with world.client(owner) as client:
        deleted = client.delete(f"{API}/{old.id}")
        assert deleted.status_code == 200
        assert deleted.json()["recheck"]["released_reason_ids"] == [str(cooling.id)]
    world.run(at=_bj(1, 10, 2))
    (removed,) = world.rows(user_restrictions)
    assert removed.id == old.id
    assert removed.removed_at == _bj(1, 10, 1)
    assert removed.source_risk_event_id == old.source_risk_event_id
    assert len(world.rows(risk_events)) == 1
    with (
        pytest.raises(IntegrityError, match="uq_user_restrictions_user_risk_event"),
        world.engine.begin() as conn,
    ):
        _id(
            conn,
            user_restrictions,
            user_id=owner.user,
            kind="cooling_off",
            target_type="security",
            target_id=CODE,
            until=old.until,
            source_risk_event_id=old.source_risk_event_id,
        )
    world.run(at=_bj(1, 10, 3), price="10")
    world.run(at=_bj(2))
    first, cleared, new = [row.detail["payload"] for row in world.rows(risk_events)]
    assert cleared["status"] == "cleared"
    assert cleared["id"] == first["id"]
    assert new["status"] == "active"
    assert new["id"] != first["id"]
    original, replacement = world.rows(user_restrictions)
    assert original.removed_at == removed.removed_at
    assert str(original.source_risk_event_id) == first["id"]
    assert replacement.removed_at is None
    assert str(replacement.source_risk_event_id) == new["id"]


@pytest.mark.parametrize(
    "missing",
    [(1,), (2,), (9,), tuple(range(1, 14)), tuple(range(2, 14)), (8, 9, 12, 13)],
    ids=["start", "middle", "last-required", "empty", "start-only", "end"],
)
def test_missing_calendar_gap_no_restriction_then_retry_single(
    world: World,
    caplog: pytest.LogCaptureFixture,
    missing: tuple[int, ...],
) -> None:
    owner = world.owner()
    started_at = _bj(1)
    with world.engine.begin() as conn:
        conn.execute(
            delete(trading_calendar).where(
                trading_calendar.c.date.in_([_bj(day).date() for day in missing])
            )
        )
        assert trading_day_expiry(conn, started_at, 3, include_start=False) is None
    world.record(owner, started_at.isoformat(), at=_bj(2))
    (event,) = world.rows(risk_events)
    assert world.rows(user_restrictions) == []
    assert (
        "WARNING",
        f"RS-03 no_source risk_event_id={event.detail['payload']['id']} issue=trading_calendar",
    ) in [(record.levelname, record.getMessage()) for record in caplog.records]
    with world.engine.begin() as conn:
        for day in missing:
            _calendar(conn, range(day, day + 1))
    world.switch(True)
    world.run(at=_bj(2, 10, 1))
    world.run(at=_bj(2, 10, 2))
    assert len(world.rows(risk_events)) == 1
    (row,) = world.rows(user_restrictions)
    assert str(row.source_risk_event_id) == event.detail["payload"]["id"]
    assert row.until == _bj(9, 15)
    assert row.created_at == _bj(2, 10, 1)


def test_same_template_expiry_returns_none_for_missing_closed_day(world: World) -> None:
    with world.engine.begin() as conn:
        conn.execute(
            delete(trading_calendar).where(trading_calendar.c.date == _bj(3).date())
        )
        assert service.same_template_expiry(conn, _bj(1), 3) is None
        _calendar(conn, range(3, 4))
        assert service.same_template_expiry(conn, _bj(1), 3) == _bj(8, 15)


def test_take_profit_episode_uses_first_stop_loss_time(world: World) -> None:
    world.owner()
    world.switch(True)
    with world.engine.begin() as conn:
        conn.execute(
            delete(trading_calendar).where(trading_calendar.c.date >= _bj(8).date())
        )
    world.run(at=_bj(1), price="12")
    world.run(at=_bj(2))
    world.run(at=_bj(2, 10, 1), price="12")
    assert world.rows(user_restrictions) == []
    with world.engine.begin() as conn:
        _calendar(conn, range(8, 14))
    world.run(at=_bj(8))
    (row,) = world.rows(user_restrictions)
    assert row.until == _bj(12, 15)
    assert {r.detail["payload"]["id"] for r in world.rows(risk_events)} == {
        str(row.source_risk_event_id),
    }


@pytest.mark.parametrize("point", [None, "", "乱码", "2030-10-01T10:00:00"])
def test_stop_loss_without_usable_timestamp_records_gap(
    world: World,
    caplog: pytest.LogCaptureFixture,
    point: str | None,
) -> None:
    owner = world.owner()
    world.record(owner, point, at=_bj(1))
    (event,) = world.rows(risk_events)
    assert (
        "WARNING",
        f"RS-03 no_source risk_event_id={event.detail['payload']['id']} issue=stop_loss_event_at",
    ) in [(record.levelname, record.getMessage()) for record in caplog.records]
    assert world.rows(user_restrictions) == []


def test_expired_cooling_off_is_not_created(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    owner = world.owner()
    world.record(owner, _bj(1).isoformat(), at=_bj(9, 15))
    assert len(world.rows(risk_events)) == 1
    assert world.rows(user_restrictions) == []
    assert "no_source" not in caplog.text


def test_event_and_restriction_same_transaction_rollback(world: World) -> None:
    world.owner()
    world.switch(True)
    with world.engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE app.user_restrictions ADD CONSTRAINT synthetic_reject_cooling "
                "CHECK (kind <> 'cooling_off')"
            )
        )
    with pytest.raises(IntegrityError, match="synthetic_reject_cooling"):
        world.run(at=_bj(1))
    assert world.rows(risk_events) == []
    assert world.rows(user_restrictions) == []


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_manual_cooling_off_unaffected(world: World, enabled: bool) -> None:
    owner = world.owner()
    world.switch(enabled)
    world.run(at=_bj(1), price="10")
    with world.client(owner) as client:
        manual = client.post(
            API,
            json={
                "kind": "cooling_off",
                "target_type": "security",
                "target_id": CODE,
                "until": _bj(1, 11).isoformat(),
                "reason": "虚构手工冷静期",
            },
        )
        blocked = client.post(
            API,
            json={
                "kind": "blocklist",
                "target_type": "security",
                "target_id": CODE,
            },
        )
        assert manual.status_code == blocked.status_code == 201
        assert manual.json()["until"] == _bj(1, 11).isoformat()
        assert all(
            row.source_risk_event_id is None for row in world.rows(user_restrictions)
        )
        reasons = world.candidate_reasons(owner, _bj(1, 10, 1))
        cooling, blocklist = reasons["COOLING_OFF"], reasons["BLOCKLISTED"]
        with world.engine.begin() as conn:
            assert (
                service.release_due_schedule_reasons(
                    conn,
                    user_id=owner.user,
                    at=_bj(1, 10, 59),
                )
                == []
            )
            assert service.release_due_schedule_reasons(
                conn,
                user_id=owner.user,
                at=_bj(1, 11),
            ) == [cooling.id]
            assert (
                conn.scalar(
                    select(non_executable_reasons.c.status).where(
                        non_executable_reasons.c.id == blocklist.id,
                    )
                )
                == "active"
            )
        world.at = _bj(1, 11)
        assert {
            item["kind"]: item["status"] for item in client.get(API).json()["items"]
        } == {
            "cooling_off": "expired",
            "blocklist": "active",
        }
        response = client.delete(f"{API}/{manual.json()['id']}")
        assert response.status_code == 200
        assert response.json()["status"] == "removed"
        assert [item["kind"] for item in client.get(API).json()["items"]] == [
            "blocklist"
        ]


@pytest.fixture
def overlapping_cooling(world: World) -> tuple[Owner, Row[Any], Row[Any], Row[Any]]:
    owner = world.owner()
    stop_at = _bj(1)
    world.record(owner, stop_at.isoformat(), at=stop_at)
    (event,) = world.rows(risk_events)

    with world.engine.begin() as conn:
        _id(
            conn,
            user_restrictions,
            user_id=owner.user,
            kind="cooling_off",
            target_type="security",
            target_id=CODE,
            created_at=_bj(1, 10, 1),
            until=_bj(12, 15),
            reason="虚构手工冷静期",
        )
    automatic, manual = world.rows(user_restrictions)
    assert str(automatic.source_risk_event_id) == event.detail["payload"]["id"]
    assert manual.source_risk_event_id is None
    for restriction in (automatic, manual):
        assert (
            restriction.user_id,
            restriction.kind,
            restriction.target_type,
            restriction.target_id,
        ) == (owner.user, "cooling_off", "security", CODE)
        assert restriction.removed_at is None

    candidate_at = _bj(1, 10, 2)
    assert (
        automatic.created_at
        < manual.created_at
        <= candidate_at
        < automatic.until
        < manual.until
    )
    cooling = world.candidate_reasons(owner, candidate_at)["COOLING_OFF"]
    assert cooling.status == "active"
    assert cooling.next_check_at == manual.until
    return owner, automatic, manual, cooling


def test_auto_cooling_still_valid_keeps_candidate_reason_on_manual_delete(
    world: World,
    overlapping_cooling: tuple[Owner, Row[Any], Row[Any], Row[Any]],
) -> None:
    owner, automatic, manual, cooling = overlapping_cooling
    world.at = _bj(2)
    assert world.at < automatic.until

    with world.client(owner) as client:
        response = client.delete(f"{API}/{manual.id}")
    assert response.status_code == 200
    assert response.json()["status"] == "removed"
    assert response.json()["recheck"] == {
        "remaining_reason_ids": [str(cooling.id)],
        "released_reason_ids": [],
    }

    automatic_after, manual_after = world.rows(user_restrictions)
    assert (automatic_after.id, automatic_after.removed_at) == (automatic.id, None)
    assert (manual_after.id, manual_after.removed_at) == (manual.id, world.at)
    with world.engine.connect() as conn:
        reason = conn.execute(
            select(non_executable_reasons).where(
                non_executable_reasons.c.id == cooling.id,
            )
        ).one()
    assert reason.status == "active"
    assert reason.next_check_at == automatic.until
    assert dt.datetime.fromisoformat(reason.release_condition["at"]) == automatic.until


def test_auto_cooling_expired_at_recheck_is_released_on_manual_delete(
    world: World,
    overlapping_cooling: tuple[Owner, Row[Any], Row[Any], Row[Any]],
) -> None:
    owner, automatic, manual, cooling = overlapping_cooling
    world.at = _bj(9, 15, 1)
    assert automatic.until < world.at < manual.until

    with world.client(owner) as client:
        response = client.delete(f"{API}/{manual.id}")
    assert response.status_code == 200
    assert response.json()["status"] == "removed"
    assert response.json()["recheck"] == {
        "remaining_reason_ids": [],
        "released_reason_ids": [str(cooling.id)],
    }

    with world.engine.connect() as conn:
        reason = conn.execute(
            select(non_executable_reasons).where(
                non_executable_reasons.c.id == cooling.id,
            )
        ).one()
    assert reason.status == "released"
    assert reason.released_at == world.at
    assert reason.released_by == "system"


@pytest.mark.parametrize("days", [0, -1, 10**15])
def test_invalid_or_exhausted_rs03_days(
    world: World, days: int, caplog: pytest.LogCaptureFixture
) -> None:
    owner = world.owner()
    at = _bj(1)
    world.record(owner, at.isoformat(), at=at, days=days)
    (event,) = world.rows(risk_events)
    assert world.rows(user_restrictions) == []
    issue = "cooling_off_days" if days <= 0 else "trading_calendar"
    assert (
        f"no_source risk_event_id={event.detail['payload']['id']} issue={issue}"
        in caplog.text
    )
    with world.engine.connect() as conn:
        assert trading_day_expiry(conn, at, days, include_start=False) is None


def test_exhausted_calendar_at_date_max(engine: Engine) -> None:
    last = dt.date.max
    at = dt.datetime.combine(last, dt.time(10), SH)
    with engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=last, is_open=True))
        assert service.same_template_expiry(conn, at, 2) is None
        assert trading_day_expiry(conn, at, 1, include_start=False) is None


def _old_rs02_expiry(
    rows: list[tuple[dt.date, bool]], point: dt.datetime, days: int
) -> dt.datetime | None:
    # d3268607 的日历算法，只提供起点及其后的有源行。
    local = point.astimezone(SH)
    start = local.date()
    if days <= 0:
        return dt.datetime.combine(start, dt.time(15), SH)
    if not rows or rows[0][0] != start:
        return None
    count_from = (
        start
        if rows[0][1] and local.time() < dt.time(15)
        else start + dt.timedelta(days=1)
    )
    eligible = [day for day, is_open in rows if day >= count_from and is_open]
    if len(eligible) < days:
        return None
    return dt.datetime.combine(eligible[days - 1], dt.time(15), SH)


def test_same_template_expiry_matches_pre_r2(engine: Engine) -> None:
    with engine.begin() as conn:
        for states in product((None, False, True), repeat=3):
            rows = [
                (_bj(i).date(), state)
                for i, state in enumerate(states, 1)
                if state is not None
            ]
            conn.execute(delete(trading_calendar))
            if rows:
                conn.execute(
                    insert(trading_calendar),
                    [{"date": day, "is_open": flag} for day, flag in rows],
                )
            for hour, minute in [(0, 0), (14, 59), (15, 0), (15, 1)]:
                at = _bj(1, hour, minute).astimezone(dt.UTC)
                for days in (-1, 0, 1, 2, 3, 4):
                    expected = _old_rs02_expiry(rows, at, days)
                    if days > 0 and expected and None in states[: expected.day]:
                        expected = None
                    assert service.same_template_expiry(conn, at, days) == expected, (
                        states,
                        at,
                        days,
                    )


@pytest.mark.parametrize(
    ("at", "last_day"),
    [
        (_bj(1, 14, 59), 2),
        (_bj(1, 15), 2),
        (_bj(1, 15, 1), 2),
        (_bj(1, 23, 59), 2),
        (_bj(2, 0), 8),
        (_bj(5), 8),
        (_bj(8), 9),
    ],
)
def test_rs03_beijing_day_in_both_offsets(
    world: World, at: dt.datetime, last_day: int
) -> None:
    local_owner, utc_owner = world.owner(), world.owner()
    world.record(local_owner, at.isoformat(), at=at, days=1)
    world.record(
        utc_owner,
        at.astimezone(dt.UTC).isoformat().replace("+00:00", "Z"),
        at=at,
        days=1,
    )
    assert {row.user_id: row.until for row in world.rows(user_restrictions)} == {
        local_owner.user: _bj(last_day, 15),
        utc_owner.user: _bj(last_day, 15),
    }


def test_empty_archive_rows_rejected_before_writes(world: World) -> None:
    owner = world.owner(with_suggestion=False)
    _, policy = _archive_input(world, owner, _bj(1))
    with world.engine.begin() as conn:
        with pytest.raises(ValueError, match="empty"):
            assembly.archive_conclusions(conn, owner.user, CODE, [], policy)
        assert conn.execute(select(suggestions.c.id)).first() is None
        assert conn.execute(select(risk_events.c.id)).first() is None
        assert conn.execute(select(user_restrictions.c.id)).first() is None


@pytest.mark.parametrize(
    "retained", [False, True], ids=["empty-controls", "all-retained"]
)
def test_archive_without_new_controls_ignores_runtime_config(
    world: World, retained: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = world.owner(with_suggestion=False)
    conclusion, policy = _archive_input(world, owner, _bj(1), controls=retained)
    with world.engine.begin() as conn:
        prior_id = None
        if retained:
            world.switch(True)
            assembly.archive_conclusions(
                conn, owner.user, CODE, [conclusion], policy, settings=world.settings
            )
            prior_id = conn.execute(select(suggestions.c.snapshot_id)).scalar_one()
        # 无可用全局配置时仍可归档：没有新评估需要读取冷静期配置。
        monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(assembly, "get_settings", get_settings.__wrapped__)
        assembly.archive_conclusions(
            conn,
            owner.user,
            CODE,
            [conclusion],
            policy,
            carry_from_snapshot_id=prior_id,
        )
        assert len(conn.execute(select(risk_events.c.id)).all()) == int(retained)
        assert len(conn.execute(select(user_restrictions.c.id)).all()) == int(retained)


def test_archive_omitted_settings_uses_file_default(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = world.owner(with_suggestion=False)
    conclusion, policy = _archive_input(world, owner, _bj(1))
    with (
        world.engine.begin() as conn,
        patch.dict(os.environ, {"SECRETS_DIR": str(tmp_path)}, clear=True),
    ):
        monkeypatch.setattr(assembly, "get_settings", get_settings.__wrapped__)
        assembly.archive_conclusions(conn, owner.user, CODE, [conclusion], policy)
        assert (
            conn.execute(select(risk_events)).one().detail["payload"]["message"]
            == events.STOP_LOSS_FLAG
        )
        assert conn.execute(select(user_restrictions.c.id)).first() is None


def test_archive_omitted_settings_uses_enabled_cooling_off(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = world.owner(with_suggestion=False)
    conclusion, policy = _archive_input(world, owner, _bj(1))
    world.switch(True, days=2)
    monkeypatch.setattr(assembly, "get_settings", lambda: world.settings)

    with world.engine.begin() as conn:
        assembly.archive_conclusions(conn, owner.user, CODE, [conclusion], policy)

    (event,) = world.rows(risk_events)
    (restriction,) = world.rows(user_restrictions)
    assert str(restriction.source_risk_event_id) == event.detail["payload"]["id"]
    # 1 日止损，之后两个开市日为 2 日和 8 日。
    assert restriction.until == _bj(8, 15)


@pytest.mark.parametrize("order", ["archive-first", "worker-first", "overlap"])
def test_archive_and_worker_share_episode(world: World, order: str) -> None:
    owner = world.owner()
    world.switch(True, days=2)
    archive_at, worker_at = _bj(1), _bj(2)
    conclusion, policy = _archive_input(world, owner, archive_at)
    barrier = Barrier(2)

    def archive() -> None:
        with world.engine.begin() as conn:
            if order == "overlap":
                barrier.wait(timeout=10)
            assembly.archive_conclusions(
                conn, owner.user, CODE, [conclusion], policy, settings=world.settings
            )

    def run_worker() -> None:
        if order == "overlap":
            barrier.wait(timeout=10)
        world.run(at=worker_at)

    if order == "overlap":
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(call) for call in (archive, run_worker)]
            for future in futures:
                future.result(timeout=20)
    elif order == "worker-first":
        run_worker()
        archive()
    else:
        archive()
        run_worker()
    (event,) = world.rows(risk_events)
    (row,) = world.rows(user_restrictions)
    assert str(row.source_risk_event_id) == event.detail["payload"]["id"]
    assert row.created_at == event.created_at
    expected_days = {archive_at: _bj(8, 15), worker_at: _bj(9, 15)}
    if order != "overlap":
        assert row.created_at == (archive_at if order == "archive-first" else worker_at)
    assert row.until == expected_days[row.created_at]


@pytest.mark.parametrize(
    ("price", "retry", "enabled", "expected"),
    [
        pytest.param("10", _bj(8), True, True, id="cleared"),
        pytest.param("12", _bj(8), True, True, id="take-profit"),
        pytest.param("10", _bj(9, 15), True, False, id="expired"),
        pytest.param("10", _bj(8), False, False, id="disabled"),
        pytest.param("10", _bj(1, 11), True, False, id="out-of-order"),
    ],
)
def test_retry_prior_episode_after_calendar_repair(
    world: World,
    price: str,
    retry: dt.datetime,
    enabled: bool,
    expected: bool,
) -> None:
    owner = world.owner()
    world.switch(True)
    with world.engine.begin() as conn:
        conn.execute(
            delete(trading_calendar).where(trading_calendar.c.date == _bj(3).date())
        )
    world.run(at=_bj(1))
    world.run(at=_bj(2), price=price)
    first, prior = [row.detail["payload"] for row in world.rows(risk_events)]
    assert prior["id"] == first["id"]
    assert prior["status"] == ("cleared" if price == "10" else "active")
    if price == "12":
        assert prior["message"] == "RC1触发：take_profit"
    assert world.rows(user_restrictions) == []
    with world.engine.begin() as conn:
        _calendar(conn, range(3, 4))
    world.switch(enabled)
    for _ in range(2):
        world.run(at=retry, price=price)
    rows = world.rows(user_restrictions)
    if expected:
        (row,) = rows
        assert (
            row.user_id,
            str(row.source_risk_event_id),
            row.created_at,
            row.until,
        ) == (
            owner.user,
            first["id"],
            retry,
            _bj(9, 15),
        )
    else:
        assert rows == []


def test_retry_uses_earliest_valid_stop_evidence(world: World) -> None:
    owner = world.owner()
    with world.engine.begin() as conn:
        conn.execute(
            delete(trading_calendar).where(trading_calendar.c.date == _bj(3).date())
        )
    world.record(owner, None, at=_bj(1))
    world.record(owner, _bj(2).isoformat(), at=_bj(2), level="critical")
    world.record(owner, _bj(1).isoformat(), at=_bj(2, 11))
    assert len(world.rows(risk_events)) == 3
    assert world.rows(user_restrictions) == []
    with world.engine.begin() as conn:
        _calendar(conn, range(3, 4))
    world.record(owner, None, at=_bj(8))
    (row,) = world.rows(user_restrictions)
    assert row.until == _bj(9, 15)


def test_retry_missing_evidence_is_owner_scoped(
    world: World,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner, other = world.owner(), world.owner()
    world.record(owner, "malformed", at=_bj(1))
    world.record(owner, "2030-10-01T10:00:00", at=_bj(2), level="critical")
    event = world.rows(risk_events)[0]
    # 同证券、同剧集标识的虚构旧数据，仅他人的行有有效证据。
    with world.engine.begin() as conn:
        payload = event.detail["payload"]
        foreign = {
            **payload,
            "evidence": [{"key": events.STOP_LOSS_TIME, "value": _bj(1).isoformat()}],
        }
        _id(
            conn,
            risk_events,
            user_id=other.user,
            control=event.control,
            level=event.level,
            subject=event.subject,
            security_code=CODE,
            created_at=event.created_at,
            detail={**event.detail, "payload": foreign},
        )
    caplog.clear()
    world.record(owner, None, at=_bj(8), level="critical")
    assert world.rows(user_restrictions) == []
    assert (
        "WARNING",
        f"RS-03 no_source risk_event_id={payload['id']} issue=stop_loss_event_at",
    ) in [(r.levelname, r.getMessage()) for r in caplog.records]


def test_retry_ignores_timestamp_only_on_cleared_row(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    owner = world.owner()
    world.record(owner, None, at=_bj(1))
    (event,) = world.rows(risk_events)
    payload = event.detail["payload"]
    checked = {
        **payload,
        "status": "cleared",
        "cleared_at": _bj(2).isoformat(),
        "evidence": [
            {"id": "stop", "key": events.STOP_LOSS_TIME, "value": _bj(1).isoformat()}
        ],
        "evidence_ids": ["stop"],
    }
    with world.engine.begin() as conn:
        _id(
            conn,
            risk_events,
            user_id=owner.user,
            control=event.control,
            level=event.level,
            subject=event.subject,
            security_code=CODE,
            created_at=_bj(2),
            detail={
                **event.detail,
                "evaluated_at": _bj(2).isoformat(),
                "payload": checked,
            },
        )
    world.switch(True)
    caplog.clear()
    world.run(at=_bj(8), price="10")
    assert world.rows(user_restrictions) == []
    assert (
        f"no_source risk_event_id={payload['id']} issue=stop_loss_event_at"
        in caplog.text
    )


@pytest.mark.parametrize("days", [None, 3], ids=["cooling-disabled", "cooling-enabled"])
def test_new_risk_episode_rejects_future_trigger(world: World, days: int | None) -> None:
    owner = world.owner()
    tables = (risk_events, user_restrictions, suggestions, data_snapshots)
    before = [world.rows(table) for table in tables]
    assert before[:2] == [[], []]

    evaluated_at = _bj(2, 10)
    triggered_at = _bj(2, 11)
    at = _bj(2, 12)
    stop = observation(events.STOP_LOSS_TIME, triggered_at.isoformat(), triggered_at, "synthetic")
    with (
        world.engine.begin() as conn,
        pytest.raises(ValueError, match=r"^risk_event_time_invalid$"),
    ):
        events.prepare(
            conn,
            [],
            owner=owner.user,
            account_id=owner.account,
            instance_id=owner.instance,
            code=CODE,
            name="虚构证券",
            controls=[_stop_loss_control([stop.id])],
            evidence=[stop.model_dump(mode="json")],
            at=at,
            evaluated_at=evaluated_at,
            cooling_off_days=days,
        )

    assert [world.rows(table) for table in tables] == before


@pytest.mark.parametrize("history_time", ["missing", "invalid", "valid"])
def test_risk_cooling_retry_historical_evaluated_at(
    world: World, caplog: pytest.LogCaptureFixture, history_time: str
) -> None:
    owner = world.owner()
    world.record(owner, None, at=_bj(2), days=None)
    (latest,) = world.rows(risk_events)
    point = _bj(1)
    stop = observation(events.STOP_LOSS_TIME, point.isoformat(), point, "synthetic")
    # 一次性隔离库中的虚构历史行。较新的投影有效，脏值只由历史补查读取。
    payload = {
        **latest.detail["payload"],
        "triggered_at": point.isoformat(),
        "evidence": [stop.model_dump(mode="json")],
        "evidence_ids": [stop.id],
    }
    detail = {**latest.detail, "payload": payload}
    detail.pop("evaluated_at")
    if history_time == "invalid":
        detail["evaluated_at"] = "invalid-timestamp"
    elif history_time == "valid":
        detail["evaluated_at"] = point.isoformat()
    with world.engine.begin() as conn:
        _id(
            conn,
            risk_events,
            user_id=owner.user,
            control=latest.control,
            level=latest.level,
            subject=latest.subject,
            security_code=CODE,
            created_at=point,
            detail=detail,
        )
    before = world.rows(risk_events)
    assert len(before) == 2
    assert before[-1] == latest
    assert world.rows(user_restrictions) == []

    if history_time == "invalid":
        with pytest.raises(DataError) as caught:
            world.record(owner, None, at=_bj(8))
        assert isinstance(caught.value.orig, psycopg.errors.InvalidDatetimeFormat)
    else:
        caplog.clear()
        world.record(owner, None, at=_bj(8))
        gap = f"no_source risk_event_id={payload['id']} issue=stop_loss_event_at"
        assert (gap in caplog.text) == (history_time == "missing")

    assert world.rows(risk_events) == before
    actual = [(str(r.source_risk_event_id), r.until) for r in world.rows(user_restrictions)]
    assert actual == ([(payload["id"], _bj(9, 15))] if history_time == "valid" else [])


def test_retry_after_clear_rejects_future_stop_time(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    owner = world.owner()
    world.switch(True)
    world.record(owner, None, at=_bj(1))
    world.record(owner, _bj(8).isoformat(), at=_bj(2), level="critical")
    world.run(at=_bj(8), price="10")
    _, active, cleared = [row.detail["payload"] for row in world.rows(risk_events)]
    assert active["id"] == cleared["id"]
    assert cleared["status"] == "cleared"
    assert any(
        e["key"] == events.STOP_LOSS_TIME and e["value"] == _bj(8).isoformat()
        for e in cleared["evidence"]
    )
    assert world.rows(user_restrictions) == []

    caplog.clear()
    world.run(at=_bj(9), price="10")
    assert world.rows(user_restrictions) == []
    assert (
        f"no_source risk_event_id={active['id']} issue=stop_loss_event_at"
        in caplog.text
    )


def test_stop_loss_evidence_key_without_value(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    owner = world.owner()
    with world.engine.begin() as conn:
        events.record(
            conn,
            owner=owner.user,
            account_id=owner.account,
            instance_id=owner.instance,
            code=CODE,
            name="虚构证券",
            controls=[_stop_loss_control(["stop"])],
            evidence=[{"id": "stop", "key": events.STOP_LOSS_TIME}],
            at=_bj(1),
            cooling_off_days=3,
        )
    (event,) = world.rows(risk_events)
    assert (
        f"no_source risk_event_id={event.detail['payload']['id']} issue=stop_loss_event_at"
        in caplog.text
    )
    assert world.rows(user_restrictions) == []


def _remove_calendar_day_three(world: World) -> None:
    with world.engine.begin() as conn:
        conn.execute(
            delete(trading_calendar).where(trading_calendar.c.date == _bj(3).date())
        )


def _restore_calendar_day_three(world: World) -> None:
    with world.engine.begin() as conn:
        _calendar(conn, range(3, 4))


@pytest.mark.parametrize(
    ("stored", "fresh", "expiry"),
    [
        pytest.param(_bj(8), None, None, id="future-at-projection"),
        pytest.param(_bj(2), None, _bj(12, 15), id="equal-at-projection"),
        pytest.param(_bj(8), _bj(1), _bj(9, 15), id="fresh-valid-evidence"),
    ],
)
def test_retry_respects_projection_time(
    world: World,
    caplog: pytest.LogCaptureFixture,
    stored: dt.datetime,
    fresh: dt.datetime | None,
    expiry: dt.datetime | None,
) -> None:
    owner = world.owner()
    _remove_calendar_day_three(world)
    world.record(owner, None, at=_bj(1))
    world.record(owner, stored.isoformat(), at=_bj(2), level="critical")
    first, changed = world.rows(risk_events)
    source = changed.detail["payload"]["id"]
    assert first.detail["payload"]["id"] == source
    assert world.rows(user_restrictions) == []
    _restore_calendar_day_three(world)
    caplog.clear()
    world.record(
        owner, fresh.isoformat() if fresh else None, at=_bj(8), level="critical"
    )
    assert [
        (str(r.source_risk_event_id), r.until) for r in world.rows(user_restrictions)
    ] == ([(source, expiry)] if expiry else [])
    assert (
        f"no_source risk_event_id={source} issue=stop_loss_event_at" in caplog.text
    ) == (expiry is None)
    if fresh is not None:
        _, _, repaired = world.rows(risk_events)
        assert repaired.detail["payload"]["evidence"][0]["value"] == fresh.isoformat()
    else:
        assert world.rows(risk_events) == [first, changed]


def test_retry_with_only_unreferenced_stop_time(world: World) -> None:
    owner = world.owner()
    world.record(owner, "malformed", at=_bj(2))
    (original,) = world.rows(risk_events)
    unused = {"id": "unused", "key": events.STOP_LOSS_TIME, "value": _bj(2).isoformat()}
    world.record(owner, "malformed", at=_bj(8), unreferenced=(unused,))
    assert world.rows(user_restrictions) == []
    assert world.rows(risk_events) == [original]


@pytest.mark.parametrize(
    ("retry", "db_now", "expected"),
    [
        pytest.param(_bj(8), _bj(12), False, id="late-after-expired-evaluation"),
        pytest.param(_bj(8), _bj(8, 11), True, id="unexpired-at-db-time"),
        pytest.param(_bj(8), _bj(1), True, id="future-evaluation"),
        pytest.param(_bj(8), _bj(8).replace(year=2040), False, id="historical-replay"),
        pytest.param(_bj(8), _bj(9, 15), False, id="expires-at-db-time"),
        pytest.param(_bj(9, 15), _bj(1), False, id="expires-at-future-evaluation"),
        pytest.param(_bj(1, 11), _bj(8), False, id="older-than-stored-evaluation"),
    ],
)
def test_retry_cleared_episode_db_clock(
    world: World, retry: dt.datetime, db_now: dt.datetime, expected: bool
) -> None:
    world.owner()
    world.switch(True)
    _remove_calendar_day_three(world)
    world.run(at=_bj(1))
    world.run(at=_bj(2), price="10")
    first, cleared = world.rows(risk_events)
    assert cleared.detail["payload"]["status"] == "cleared"
    _restore_calendar_day_three(world)
    world.patch.setattr(events, "_db_now", lambda _: db_now, raising=False)
    if db_now == _bj(12):
        world.run(at=db_now, price="10")
        assert world.rows(user_restrictions) == []
    world.run(at=retry, price="10")
    assert world.rows(risk_events) == [first, cleared]
    assert [(r.created_at, r.until) for r in world.rows(user_restrictions)] == (
        [(retry, _bj(9, 15))] if expected else []
    )


@pytest.mark.parametrize(
    ("retry", "enabled"),
    [
        pytest.param(_bj(8), True, id="repair"),
        pytest.param(_bj(9, 15), True, id="first-expired"),
        pytest.param(_bj(12, 15), True, id="both-expired"),
        pytest.param(_bj(8), False, id="disabled"),
    ],
)
def test_retry_across_take_profit_episodes(
    world: World, retry: dt.datetime, enabled: bool
) -> None:
    owner = world.owner()
    other = world.owner(with_suggestion=False)
    world.switch(True)
    _remove_calendar_day_three(world)
    world.record(other, _bj(1).isoformat(), at=_bj(1))
    world.run(at=_bj(1))
    world.run(at=_bj(1, 11), price="10")
    world.run(at=_bj(2))
    world.run(at=_bj(2, 11), price="10")
    world.run(at=_bj(2, 13), price="12")
    episodes = [
        r.detail["payload"] for r in world.rows(risk_events) if r.user_id == owner.user
    ]
    first, cleared, second, cleared_again, latest = episodes
    assert first["id"] == cleared["id"] and second["id"] == cleared_again["id"]
    assert cleared["status"] == cleared_again["status"] == "cleared"
    assert latest["message"] == "RC1触发：take_profit"
    assert len({first["id"], second["id"], latest["id"]}) == 3
    assert world.rows(user_restrictions) == []
    _restore_calendar_day_three(world)
    world.switch(enabled)
    for _ in range(2):
        world.run(at=retry, price="12")
    rows = world.rows(user_restrictions)
    # 第二剧集的截止比第一剧集晚一个开市日。
    due = [(first["id"], _bj(9, 15)), (second["id"], _bj(12, 15))]
    assert sorted((str(r.source_risk_event_id), r.until) for r in rows) == sorted(
        (source, until) for source, until in due if enabled and until > retry
    )
    assert all(r.user_id == owner.user and r.created_at == retry for r in rows)
    if enabled and retry == _bj(8):
        with world.client(owner) as client:
            assert client.delete(f"{API}/{rows[0].id}").status_code == 200
        world.run(at=retry, price="12")
        removed, kept = world.rows(user_restrictions)
        assert removed.id == rows[0].id and removed.removed_at == retry
        assert kept.id == rows[1].id and kept.removed_at is None


@pytest.mark.parametrize(
    ("stored", "fallback", "retry", "expiry", "gap"),
    [
        pytest.param(
            None,
            _bj(2).isoformat(),
            _bj(8),
            _bj(12, 15),
            False,
            id="missing-then-valid",
        ),
        pytest.param(
            "malformed", _bj(1).isoformat(), _bj(9, 15), None, False, id="expired"
        ),
        pytest.param(
            _bj(2).isoformat(),
            _bj(1).isoformat(),
            _bj(8),
            _bj(12, 15),
            False,
            id="stored-wins",
        ),
        pytest.param(None, "2030-10-01T10:00:00", _bj(8), None, True, id="naive"),
        pytest.param(None, _bj(9).isoformat(), _bj(8), None, True, id="future"),
    ],
)
def test_retry_unchanged_stop_evidence(
    world: World,
    caplog: pytest.LogCaptureFixture,
    stored: str | None,
    fallback: str,
    retry: dt.datetime,
    expiry: dt.datetime | None,
    gap: bool,
) -> None:
    owner = world.owner()
    _remove_calendar_day_three(world)
    world.record(owner, stored, at=_bj(2))
    (event,) = world.rows(risk_events)
    _restore_calendar_day_three(world)
    caplog.clear()
    world.record(owner, fallback, at=retry)
    source = event.detail["payload"]["id"]
    rows = world.rows(risk_events)
    if stored in (None, "malformed") and not gap:
        first, repaired = rows
        assert first == event
        payload = repaired.detail["payload"]
        assert payload["id"] == source
        assert payload["triggered_at"] == event.detail["payload"]["triggered_at"]
        assert [item["value"] for item in payload["evidence"]] == [fallback]
    else:
        assert rows == [event]
    assert [
        (str(r.source_risk_event_id), r.created_at, r.until)
        for r in world.rows(user_restrictions)
    ] == ([(source, retry, expiry)] if expiry else [])
    assert (
        f"no_source risk_event_id={source} issue=stop_loss_event_at" in caplog.text
    ) == gap


@pytest.mark.parametrize("age", [23, 24], ids=["window-edge", "outside-window"])
def test_retry_stop_episode_scan_window(world: World, age: int) -> None:
    owner = world.owner()
    retry = _bj(8)
    # 剧集开得早，有效止损证据较晚，故窗口外的反例也尚未到期。
    world.record(owner, None, at=retry - dt.timedelta(days=age))
    _remove_calendar_day_three(world)
    world.record(owner, _bj(1).isoformat(), at=_bj(1), level="critical")
    world.switch(True)
    world.run(at=_bj(2), price="10")
    world.run(at=_bj(2, 11), price="12")
    _restore_calendar_day_three(world)
    world.run(at=retry, price="12")
    assert [r.until for r in world.rows(user_restrictions)] == (
        [_bj(9, 15)] if age == 23 else []
    )


@pytest.mark.parametrize("repair", [False, True], ids=["first-stop", "unchanged-retry"])
def test_current_stop_outside_window(world: World, repair: bool) -> None:
    owner = world.owner()
    old = _bj(2) - dt.timedelta(days=24)
    take = _stop_loss_control([])
    take["flags"][0]["message"] = "RC1触发：take_profit"
    with world.engine.begin() as conn:
        events.record(
            conn,
            owner=owner.user,
            account_id=owner.account,
            instance_id=owner.instance,
            code=CODE,
            name="虚构证券",
            at=old,
            controls=[take],
            evidence=[],
            cooling_off_days=3,
        )
    if repair:
        _remove_calendar_day_three(world)
    world.record(owner, _bj(2).isoformat(), at=_bj(2))
    if repair:
        assert world.rows(user_restrictions) == []
        _restore_calendar_day_three(world)
        world.record(owner, None, at=_bj(8))
    first, stop = [row.detail["payload"] for row in world.rows(risk_events)]
    assert first["id"] == stop["id"] and stop["triggered_at"] == old.isoformat()
    assert [
        (str(r.source_risk_event_id), r.until) for r in world.rows(user_restrictions)
    ] == [(first["id"], _bj(12, 15))]


@pytest.mark.parametrize(
    "extra", [False, True], ids=["referenced-only", "unused-earlier"]
)
def test_unreferenced_stop_time_ignored(world: World, extra: bool) -> None:
    owner = world.owner()
    world.record(owner, "malformed", at=_bj(2))
    unused = {"id": "unused", "key": events.STOP_LOSS_TIME, "value": _bj(1).isoformat()}
    world.record(
        owner,
        _bj(2).isoformat(),
        at=_bj(9, 15),
        unreferenced=(unused,) if extra else (),
    )
    assert [row.until for row in world.rows(user_restrictions)] == [_bj(12, 15)]
    assert unused not in world.rows(risk_events)[-1].detail["payload"]["evidence"]


def test_repaired_stop_time_survives_calendar_gap(world: World) -> None:
    owner = world.owner()
    _remove_calendar_day_three(world)
    world.record(owner, None, at=_bj(1))
    for _ in range(2):
        world.record(owner, _bj(2).isoformat(), at=_bj(2))
    assert world.rows(user_restrictions) == []
    _restore_calendar_day_three(world)
    world.record(owner, None, at=_bj(8))
    assert [row.until for row in world.rows(user_restrictions)] == [_bj(12, 15)]
    first, latest = [row.detail["payload"] for row in world.rows(risk_events)]
    assert latest["id"] == first["id"]
    assert latest["triggered_at"] == first["triggered_at"] == _bj(1).isoformat()
    with world.client(owner) as client:
        response = client.get("/api/v1/risk-controls/events")
        assert response.status_code == 200
        (item,) = response.json()["items"]
    assert item["id"] == first["id"] and item["status"] == "active"
    assert item["triggered_at"] == first["triggered_at"]
    assert item["evidence_ids"] == latest["evidence_ids"]
    assert [e["value"] for e in item["evidence"]] == [_bj(2).isoformat()]


def test_earlier_projection_already_has_stop_time(world: World) -> None:
    owner = world.owner()
    _remove_calendar_day_three(world)
    world.record(owner, _bj(2).isoformat(), at=_bj(2))
    world.record(owner, None, at=_bj(2, 11), level="critical")
    first, latest = world.rows(risk_events)
    _restore_calendar_day_three(world)
    world.record(owner, _bj(1).isoformat(), at=_bj(8), level="critical")
    assert world.rows(risk_events) == [first, latest]
    assert [r.until for r in world.rows(user_restrictions)] == [_bj(12, 15)]


def test_expiry_during_transaction(world: World) -> None:
    owner = world.owner()
    with world.engine.begin() as conn:
        started = conn.scalar(text("SELECT transaction_timestamp()"))
        deadline = conn.scalar(text("SELECT clock_timestamp()"))
        assert started < deadline
        world.patch.setattr(
            events, "trading_day_expiry", lambda *args, **kwargs: deadline
        )
        events.record(
            conn,
            owner=owner.user,
            account_id=owner.account,
            instance_id=owner.instance,
            code=CODE,
            name="虚构证券",
            controls=[_stop_loss_control(["stop"])],
            evidence=[
                {
                    "id": "stop",
                    "key": events.STOP_LOSS_TIME,
                    "value": started.isoformat(),
                }
            ],
            at=started,
            cooling_off_days=3,
        )
    assert len(world.rows(risk_events)) == 1
    assert world.rows(user_restrictions) == []


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            "same-time",
        ),
        "disabled",
        "calendar-gap",
        pytest.param(
            "already-blocked",
        ),
    ],
)
def test_archive_candidate_cooling(world: World, case: str) -> None:
    at = _bj(1)
    owner = world.owner(with_suggestion=False)
    other = world.owner(with_suggestion=False)
    world.switch(case != "disabled")
    candidate, policy = _archive_input(
        world, owner, at, action="buy", suspended=case == "already-blocked"
    )
    peer, _ = _archive_input(world, other, at, action="buy", policy=policy)
    # 他人的候选也有同刻可见限制，但不属于本批。
    world.record(other, at.isoformat(), at=at)
    with world.engine.begin() as conn:
        if case == "calendar-gap":
            conn.execute(
                delete(trading_calendar).where(trading_calendar.c.date == _bj(3).date())
            )
        assembly.archive_conclusions(
            conn, owner.user, CODE, [candidate], policy, settings=world.settings
        )
        cooling_query = select(non_executable_reasons.c.id).where(
            non_executable_reasons.c.signal_id == candidate.candidate_signal_id,
            non_executable_reasons.c.code == "COOLING_OFF",
        )
        first_reason = conn.execute(cooling_query).scalar_one_or_none()
        assert (first_reason is not None) == (case in {"same-time", "already-blocked"})
        assembly.archive_conclusions(
            conn, owner.user, CODE, [candidate], policy, settings=world.settings
        )
        states = dict(
            conn.execute(select(candidate_signals.c.id, candidate_signals.c.state))
            .tuples()
            .all()
        )
        assert states[peer.candidate_signal_id] == "open"
        assert (
            conn.execute(
                select(non_executable_reasons).where(
                    non_executable_reasons.c.user_id == other.user
                )
            ).first()
            is None
        )
        reasons = conn.execute(
            select(non_executable_reasons).where(
                non_executable_reasons.c.signal_id == candidate.candidate_signal_id
            )
        ).all()
        restrictions_found = conn.execute(
            select(user_restrictions).where(user_restrictions.c.user_id == owner.user)
        ).all()
        if case in {"disabled", "calendar-gap"}:
            assert restrictions_found == reasons == []
            assert states[candidate.candidate_signal_id] == "open"
            return
        (restriction,) = restrictions_found
        (cooling,) = [reason for reason in reasons if reason.code == "COOLING_OFF"]
        assert cooling.id == first_reason
        assert states[candidate.candidate_signal_id] == "blocked"
        assert cooling.status == "active"
        assert cooling.release_condition["kind"] == "time"
        assert (
            dt.datetime.fromisoformat(cooling.release_condition["at"])
            == restriction.until
        )
        assert cooling.release_condition["check_on"] == ["schedule"]
        assert cooling.release_condition["machine_checkable"] is True
        assert {r.code for r in reasons if r.id != cooling.id} == (
            {"SUSPENDED"} if case == "already-blocked" else set()
        )
        transitions = conn.execute(
            select(candidate_signal_events).where(
                candidate_signal_events.c.signal_id == candidate.candidate_signal_id,
                candidate_signal_events.c.to_state == "blocked",
            )
        ).all()
        (blocked,) = transitions
        assert blocked.cause == "executability_check"


def test_archive_retained_candidate_skipped(world: World) -> None:
    at = _bj(1)
    owner = world.owner(with_suggestion=False)
    candidate, policy = _archive_input(world, owner, at, action="buy", controls=False)
    with world.engine.begin() as conn:
        assembly.archive_conclusions(
            conn, owner.user, CODE, [candidate], policy, settings=world.settings
        )
        prior = conn.execute(select(suggestions.c.snapshot_id)).scalar_one()
    world.record(owner, at.isoformat(), at=at)
    with world.engine.begin() as conn:
        assert service.active_cooling(
            conn, owner.user, {candidate.candidate_signal_id}, at
        )
        assembly.archive_conclusions(
            conn,
            owner.user,
            CODE,
            [candidate],
            policy,
            settings=world.settings,
            carry_from_snapshot_id=prior,
        )
        assert conn.execute(select(candidate_signals.c.state)).scalar_one() == "open"
        assert conn.execute(select(non_executable_reasons.c.id)).first() is None


@pytest.mark.parametrize(
    "same_time",
    [
        pytest.param(False, id="earlier"),
        pytest.param(
            True,
            id="same-time",
        ),
    ],
)
def test_archive_candidate_before_last_control(world: World, same_time: bool) -> None:
    owner = world.owner(with_suggestion=False)
    world.switch(True)
    at = _bj(2)
    earlier = at if same_time else _bj(1)
    candidate, policy = _archive_input(
        world, owner, earlier, action="buy", controls=False
    )
    with world.engine.begin() as conn:
        second = _id(
            conn,
            strategy_instances,
            user_id=owner.user,
            account_id=owner.account,
            strategy_version_id=candidate.strategy_version_id,
            scope="account",
            horizon="short",
            status="active",
            origin="user",
            created_at=_bj(1, 9),
        )
    stop, _ = _archive_input(
        world, Owner(owner.user, owner.account, second), at, policy=policy
    )
    with world.engine.begin() as conn:
        assembly.archive_conclusions(
            conn, owner.user, CODE, [candidate, stop], policy, settings=world.settings
        )
        assert conn.execute(select(user_restrictions.c.created_at)).scalar_one() == at
        assert conn.execute(select(candidate_signals.c.state)).scalar_one() == (
            "blocked" if same_time else "open"
        )
        assert conn.execute(select(non_executable_reasons.c.code)).scalars().all() == (
            ["COOLING_OFF"] if same_time else []
        )


@pytest.mark.parametrize(
    "drafted",
    [
        pytest.param(
            False,
            id="released",
        ),
        pytest.param(
            True,
            id="drafted",
        ),
    ],
)
def test_archive_candidate_with_released_reason(world: World, drafted: bool) -> None:
    at = _bj(2)
    owner = world.owner(with_suggestion=False)
    candidate, policy = _archive_input(world, owner, at, action="buy")
    world.switch(True)
    with world.engine.begin() as conn:
        signal = conn.execute(select(candidate_signals)).one()
        # 模拟已有到期历史，再沿既有调度入口解除。
        old = service.add_reason(
            conn,
            signal_id=signal.id,
            user_id=owner.user,
            snapshot_id=signal.snapshot_id,
            code="COOLING_OFF",
            release=service.condition("COOLING_OFF", at=at),
            evidence=signal.evidence,
            at=at,
        )
        service.transition(conn, signal, "blocked", "executability_check", at)
        assert service.release_due_schedule_reasons(
            conn, user_id=owner.user, at=at
        ) == [old]
        released = conn.execute(select(candidate_signals)).one()
        assert released.state == "released"
        if drafted:
            service.transition(conn, released, "drafted", "user", at)
        # 手工限制更晚到期，两条限制只产生一个新的 active 原因。
        _id(
            conn,
            user_restrictions,
            user_id=owner.user,
            target_id=CODE,
            target_type="security",
            kind="cooling_off",
            created_at=at,
            until=_bj(13, 15),
        )
        assembly.archive_conclusions(
            conn, owner.user, CODE, [candidate], policy, settings=world.settings
        )
        reasons = conn.execute(select(non_executable_reasons)).all()
        assert len(reasons) == 2
        (active,) = [row for row in reasons if row.status == "active"]
        assert active.id != old and active.code == "COOLING_OFF"
        assert dt.datetime.fromisoformat(active.release_condition["at"]) == _bj(13, 15)
        assert conn.execute(select(candidate_signals.c.state)).scalar_one() == "blocked"
