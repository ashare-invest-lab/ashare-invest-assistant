"""RS-03：在隔离临时 PG 中验证虚构用户、账户、证券与交易日历。"""

from __future__ import annotations

import datetime as dt
import os
import uuid
from argparse import Namespace
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.api.v1 import restrictions
from app.auth.deps import AuthContext, current_auth, get_engine, get_redis, load_user
from app.auth.sessions import Session
from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.accounts import accounts
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import suggestion_threads, suggestions
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import non_executable_reasons, user_restrictions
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
from sqlalchemy.exc import ArgumentError, IntegrityError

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
def engine() -> Iterator[Engine]:
    base = _loopback_pg_url(os.environ.get("AIA_TEST_DATABASE_URL"))
    admin_url = base.set(drivername="postgresql", database="postgres")
    try:
        admin = psycopg.connect(
            admin_url.render_as_string(hide_password=False),
            autocommit=True,
            connect_timeout=3,
        )
    except psycopg.OperationalError:
        pytest.skip("隔离 PG 连不上")
    with admin:
        if not admin.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = 'aia_halt_clear_owner'"
        ).fetchone():
            pytest.skip("隔离 PG 缺少既有迁移所需的维护角色")
        database = "m1206_cd02_" + uuid.uuid4().hex
        name = sql.Identifier(database)
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
        try:
            isolated = base.set(drivername="postgresql+psycopg", database=database)
            config = Config(str(ROOT / "src/backend/alembic.ini"))
            config.cmd_opts = Namespace(
                x=[f"url={isolated.render_as_string(hide_password=False)}"]
            )
            command.upgrade(config, "head")
            db = create_engine(isolated, hide_parameters=True)
            try:
                yield db
            finally:
                db.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(name))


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
                _id(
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

    def record(self, owner: Owner, point: str | None, *, at: dt.datetime) -> None:
        evidence = (
            []
            if point is None
            else [{"id": "stop", "key": "rc1.event_at:stop_loss", "value": point}]
        )
        with self.engine.begin() as conn:
            events.record(
                conn,
                owner=owner.user,
                account_id=owner.account,
                instance_id=owner.instance,
                code=CODE,
                name="虚构证券",
                at=at,
                cooling_off_days=3,
                controls=[_stop_loss_control([item["id"] for item in evidence])],
                evidence=evidence,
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


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_archive_stop_loss_records_configured_cooling_in_same_transaction(
    world: World, enabled: bool
) -> None:
    owner = world.owner(with_suggestion=False)
    world.switch(enabled, days=2)
    at = _bj(1)
    stop = observation("rc1.event_at:stop_loss", at.isoformat(), at, "synthetic")
    signal = world.signal(at, action="hold", extra_evidence=(stop,))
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
                    "signal_input": signal.model_dump(mode="json"),
                    "engine_policy_version_no": policy.version_no,
                    "content_sha256": policy.config["content_sha256"],
                    "risk_account_id": str(owner.account),
                    "risk_control_evaluation": [_stop_loss_control([stop.id])],
                },
            )
        )
        conclusion = Conclusion.model_validate(
            {
                "strategy_version_id": version.id,
                "strategy_key": version.key,
                "strategy_name": version.name,
                "version_no": version.version_no,
                "instance_id": owner.instance,
                "horizon": "short",
                "lifecycle": "published",
                "state": "hold_ok",
                "signal": signal,
                "candidate_signal_id": None,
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
    "missing", [(1,), (2,), (8, 9, 12, 13)], ids=["start", "middle", "end"]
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


@pytest.mark.parametrize("point", [None, "2030-10-01T10:00:00"])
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
