"""归档沿用回归，只在每例新建的隔离 PG 中写入虚构夹具。"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import uuid
from argparse import Namespace
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.accounts import accounts
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.notify import notification_refs, notifications
from app.db.tables.realtime import (
    intraday_candidate_refs,
    signal_event_projections,
    signal_events,
    suggestion_threads,
    suggestions,
)
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import (
    candidate_signal_events,
    candidate_signals,
    non_executable_reasons,
)
from app.db.tables.strategy import (
    engine_policies,
    feature_catalog,
    risk_events,
    strategies,
    strategy_card_versions,
    strategy_cards,
    strategy_instances,
    strategy_versions,
)
from app.db.tables.users import users
from app.intraday import engine as intraday
from app.strategy.instances.service import operate
from app.strategy.instances.state import InstanceOp
from app.suggestions.models import SuggestionInput
from app.suggestions.service import snapshot_items
from app.workers import assembly, jobs
from psycopg import sql
from sqlalchemy import (
    Connection,
    Engine,
    Row,
    Table,
    create_engine,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.pool import NullPool

from tests.backend.pg_drop_support import drop_database

CODE = "999991.SH"
ROOT = Path(__file__).resolve().parents[3]
OLD_AT = dt.datetime(2030, 10, 2, 10, tzinfo=intraday.TZ)
FLIP_AT = OLD_AT + dt.timedelta(minutes=1)
PriorShape = Literal["intact", "null", "foreign", "wrong_instance"]


@pytest.fixture
def pg() -> Iterator[Engine]:
    try:
        base = make_url(os.environ.get("AIA_TEST_DATABASE_URL", ""))
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 须指定隔离 PG", pytrace=False)
    ci_service = os.environ.get("GITHUB_ACTIONS") == "true" and (
        base.port,
        base.database,
    ) == (5432, "o67_aia_test")
    if (
        base.get_backend_name() not in {"postgres", "postgresql"}
        or base.host not in {"127.0.0.1", "localhost", "::1"}
        or base.query
        or not base.username
        or not base.password
        or (base.port != 55431 and not ci_service)
    ):
        pytest.fail("须使用 55431 隔离 PG 或 CI 专用服务", pytrace=False)

    admin_url = base.set(drivername="postgresql", database="postgres")
    try:
        admin = psycopg.connect(
            admin_url.render_as_string(hide_password=False),
            autocommit=True,
            connect_timeout=3,
        )
    except psycopg.OperationalError:
        pytest.fail("隔离 PG 无法连接", pytrace=False)
    with admin:
        database = f"m1207_cd_carry_{uuid.uuid4().hex}"
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            isolated = base.set(drivername="postgresql+psycopg", database=database)
            config = Config(str(ROOT / "src/backend/alembic.ini"))
            config.cmd_opts = Namespace(
                x=[f"url={isolated.render_as_string(hide_password=False)}"]
            )
            command.upgrade(config, "head")
            db = create_engine(isolated, poolclass=NullPool, hide_parameters=True)
            try:
                yield db
            finally:
                db.dispose()
        finally:
            drop_database(admin, database)


def add_row(conn: Connection, table: Table, **values: object) -> Row[Any]:
    return conn.execute(
        insert(table).values(id=uuid.uuid4(), **values).returning(*table.c)
    ).one()


def add_user(conn: Connection, label: str) -> Row[Any]:
    return add_row(
        conn,
        users,
        username=label,
        display_name=label,
        password_hash=label,
        role="user",
        status="approved",
    )


@dataclass(frozen=True)
class Flip:
    instance: Row[Any]
    version: Row[Any]
    strategy: Row[Any]
    source: Row[Any]
    event_id: uuid.UUID


def add_flip(
    conn: Connection,
    owner: uuid.UUID,
    account: uuid.UUID,
    licence: uuid.UUID,
    policy: uuid.UUID,
    card_version: uuid.UUID,
    at: dt.datetime,
    label: str,
) -> Flip:
    strategy = add_row(conn, strategies, key=label, name=label, owner_user_id=owner)
    spec = {
        "params_schema": {},
        "rules": [
            {
                "id": role,
                "role": role,
                "dimension": "technical",
                "eval_time": "daily_close",
                "expr": "f.close_qfq > 0" if role == "entry" else "f.close_qfq < 0",
                "weight": 1,
            }
            for role in ("entry", "exit", "counter", "invalidation")
        ],
        "action_map": {
            "entry_all_core_pass": "buy",
            "held_hold": "hold",
            "exit": "sell",
            "else": "wait",
        },
        "dimension_view_thresholds": {"bullish": 0.67, "bearish": 0.33},
        "valid_until": {"trading_days": 1},
    }
    version = add_row(
        conn,
        strategy_versions,
        strategy_id=strategy.id,
        version_no=1,
        config_hash=label,
        lifecycle="published",
        published_at=at,
        card_version_id=card_version,
        config={"spec": spec},
    )
    instance = add_row(
        conn,
        strategy_instances,
        user_id=owner,
        account_id=account,
        strategy_version_id=version.id,
        scope="account",
        horizon="short",
        origin="user",
        status="active",
        created_at=at,
    )
    previous_close = (OLD_AT - dt.timedelta(days=1)).replace(hour=16)
    day, stamp = previous_close.date().isoformat(), previous_close.isoformat()
    tick = at.strftime("%Y%m%dT%H%M%S")
    items = {
        "schema_version": intraday.SCHEMA,
        "simulation": True,
        "tick_id": tick,
        "account_id": str(account),
        "security_code": CODE,
        "instrument": {
            "security_code": CODE,
            "adjust": "none",
            "currency": "CNY",
            "board": "main",
            "price_unit": "CNY/share",
            "volume_unit": "share",
            "amount_unit": "CNY",
            "bars": [
                {
                    "trade_date": day,
                    "first_seen_at": stamp,
                    "is_final": True,
                    "open": "10",
                    "close": "10",
                    "high": "11",
                    "low": "9",
                    "amount": "100",
                    "volume": 10,
                }
            ],
            "gaps": [],
        },
        "sessions": [day],
        "factors": [{"date": day, "available_at": stamp, "value": "1"}],
        "quote": {"price": "10", "t": at.isoformat(), "is_suspended": False},
    }
    source = add_row(
        conn,
        data_snapshots,
        user_id=owner,
        licence_id=licence,
        purpose="signal",
        items=items,
        hash=hashlib.sha256(assembly.canonical(items).encode()).hexdigest(),
        created_at=at,
    )
    event = add_row(
        conn,
        signal_events,
        source_licence_id=licence,
        scope="shared",
        security_code=CODE,
        trigger_kind="flip",
        detail={"kind": "rule_flip"},
        engine_policy_id=policy,
        input_snapshot_id=source.id,
        strategy_version_id=version.id,
        params_hash=hashlib.sha256(b"{}").hexdigest(),
        rule_id="entry",
        tick_id=tick,
        from_state="false",
        to_state="true",
        quote_ts=at,
        created_at=at,
    )
    return Flip(instance, version, strategy, source, event.id)


@dataclass(frozen=True)
class Handoff:
    db: Engine
    settings: Settings
    owner: uuid.UUID
    policy: Row[Any]
    old: Flip
    new: Flip

    def run(self) -> int:
        return intraday.handoff(self.settings, self.new.event_id, None)

    def seed_prior(self, shape: PriorShape) -> Row[Any]:
        # Seed historical rows by INSERT so the immutable archive triggers remain active.
        with self.db.begin() as conn:
            result, _, registry = intraday.evaluate(
                conn,
                self.settings,
                self.owner,
                self.old.instance,
                self.old.version,
                self.old.source,
                OLD_AT,
            )
            old = assembly.conclusion(
                conn,
                owner=self.owner,
                instance=self.old.instance,
                version=self.old.version,
                strategy=self.old.strategy,
                result=result,
                registry=registry,
                source=self.old.source,
                policy=self.policy,
                settings=self.settings,
            )
            candidate = conn.execute(
                select(candidate_signals).where(
                    candidate_signals.c.id == old.candidate_signal_id
                )
            ).one()
            assert (
                candidate.user_id,
                candidate.instance_id,
                candidate.strategy_version_id,
                candidate.snapshot_id,
            ) == (
                self.owner,
                self.old.instance.id,
                self.old.version.id,
                old.signal.snapshot_id,
            )
            archived = (
                old.model_copy(update={"instance_id": self.new.instance.id})
                if shape == "wrong_instance"
                else old
            )
            snapshot = uuid.uuid4()
            content = SuggestionInput(
                engine_policy_id=self.policy.id,
                security_code=CODE,
                snapshot_id=snapshot,
                feature_set_version=old.signal.feature_set_version,
                conclusions=[archived],
                data_status=old.signal.data_status,
                data_as_of=old.signal.data_as_of,
                gaps=old.signal.gaps,
                suitable=[],
                user_overridden=False,
                created_at=OLD_AT,
            )
            items = snapshot_items(content)
            digest = hashlib.sha256(assembly.canonical(items).encode()).hexdigest()
            snapshot_owner = (
                add_user(conn, "fictional_peer").id
                if shape == "foreign"
                else self.owner
            )
            conn.execute(
                insert(data_snapshots).values(
                    id=snapshot,
                    user_id=snapshot_owner,
                    purpose="suggestion",
                    items=items,
                    hash=digest,
                    created_at=OLD_AT,
                )
            )
            thread = add_row(
                conn, suggestion_threads, user_id=self.owner, security_code=CODE
            )
            prior = add_row(
                conn,
                suggestions,
                user_id=self.owner,
                thread_id=thread.id,
                security_code=CODE,
                snapshot_id=None if shape == "null" else snapshot,
                seq_no=1,
                origin="daily_batch",
                engine_policy_id=self.policy.id,
                data_status=content.data_status,
                created_at=OLD_AT,
                strategy_version_ids=[candidate.strategy_version_id],
                candidate_signal_ids=[candidate.id],
            )
            conn.execute(
                update(suggestion_threads)
                .where(suggestion_threads.c.id == thread.id)
                .values(current_suggestion_id=prior.id)
            )
            operate(conn, self.owner, self.old.instance.id, InstanceOp.PAUSE)
        return prior


@pytest.fixture
def handoff(pg: Engine, monkeypatch: pytest.MonkeyPatch) -> Handoff:
    settings = Settings(
        _env_file=None,
        app_env="test",
        business=BusinessConfig.model_validate(load_yaml_dir(ROOT / "config")),
    )

    def require_fixture(conn: Connection, *, app_env: str) -> None:
        # The production replay guard requires a Unix socket. Bind this TCP adapter to this case.
        assert app_env == "test" and conn.engine is pg
        assert conn.scalar(text("select current_database()")) == pg.url.database

    monkeypatch.setattr(jobs, "_engine", lambda _: pg)
    monkeypatch.setattr(intraday, "require_isolated", require_fixture)
    monkeypatch.setattr(intraday, "publish", lambda *_: None)
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)

    with pg.begin() as conn:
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
        conn.execute(
            insert(trading_calendar),
            [
                {"date": OLD_AT.date() + dt.timedelta(days=offset), "is_open": True}
                for offset in (-1, 0, 1)
            ],
        )
        conn.execute(
            pg_insert(feature_catalog)
            .values(
                feature_key="f.close_qfq",
                unit="CNY/share",
                status="verified_live",
                source={"synthetic": True},
            )
            .on_conflict_do_nothing()
        )
        owner = add_user(conn, "fictional_owner").id
        account = add_row(conn, accounts, user_id=owner, name="虚构账户").id
        add_row(
            conn, watchlist_items, user_id=owner, security_code=CODE, added_at=OLD_AT
        )
        licence = add_row(
            conn,
            user_data_licences,
            user_id=owner,
            status="active",
            seal_key_version=1,
            ciphertext=b"",
            licence_hmac=b"",
            tier="free",
        ).id
        policy = add_row(
            conn, engine_policies, version_no=1, config={"content_sha256": "synthetic"}
        )
        card = add_row(
            conn,
            strategy_cards,
            key="fictional_card",
            title="虚构策略卡",
            source_kind="user",
            owner_user_id=owner,
        )
        card_version = add_row(
            conn,
            strategy_card_versions,
            card_id=card.id,
            version_no=1,
            fields={
                "mount_policy": "user",
                "universe": {
                    "pool": "全市场（持仓 ∪ 自选优先）",
                    "security_types": ["stock"],
                    "boards": {"main": True},
                },
            },
        ).id
        old = add_flip(
            conn,
            owner,
            account,
            licence,
            policy.id,
            card_version,
            OLD_AT,
            "fictional_old",
        )
        new = add_flip(
            conn,
            owner,
            account,
            licence,
            policy.id,
            card_version,
            FLIP_AT,
            "fictional_new",
        )
    return Handoff(pg, settings, owner, policy, old, new)


def products(conn: Connection) -> dict[str, list[Row[Any]]]:
    tables = (
        suggestions,
        suggestion_threads,
        signal_event_projections,
        intraday_candidate_refs,
        candidate_signals,
        candidate_signal_events,
        non_executable_reasons,
        data_snapshots,
        notifications,
        notification_refs,
        risk_events,
    )
    return {
        table.name: list(conn.execute(select(table).order_by(*table.primary_key)))
        for table in tables
    }


def assert_rollback(handoff: Handoff, prior: Row[Any], case: str) -> None:
    with handoff.db.connect() as reader:
        before = products(reader)
    result = handoff.run()
    with handoff.db.connect() as reader:
        after = products(reader)

    (thread,) = after[suggestion_threads.name]
    versions = sorted(after[suggestions.name], key=lambda row: row.seq_no)
    current = next(row for row in versions if row.id == thread.current_suggestion_id)
    old_candidate_kept = set(prior.candidate_signal_ids) <= set(
        current.candidate_signal_ids
    )
    old_version_kept = set(prior.strategy_version_ids) <= set(
        current.strategy_version_ids
    )
    old_archive_kept = any(
        row.id == prior.id
        and row.candidate_signal_ids == prior.candidate_signal_ids
        and row.strategy_version_ids == prior.strategy_version_ids
        for row in versions
    )
    projections = after[signal_event_projections.name]
    assert result == 0 and after == before, (
        f"{case}: expected rollback with v1 and old references intact and no projection. "
        f"returned={result}, versions={[(row.seq_no, row.status) for row in versions]}, "
        f"current=v{current.seq_no}, current_kept_old_candidate={old_candidate_kept}, "
        f"current_kept_old_version={old_version_kept}, "
        f"v1_kept_old_refs={old_archive_kept}, projections={len(projections)}"
    )


@pytest.mark.xfail(strict=True, reason="T-M1207-CD-CARRY-REF")
@pytest.mark.parametrize("shape", ["null", "foreign"])
def test_h1_invalid_current_snapshot_rolls_back(
    handoff: Handoff,
    shape: Literal["null", "foreign"],
) -> None:
    prior = handoff.seed_prior(shape)
    assert_rollback(handoff, prior, f"H1/{shape}")


@pytest.mark.xfail(strict=True, reason="T-M1207-CD-CARRY-REF")
def test_h2_conclusion_instance_mismatch_rolls_back(handoff: Handoff) -> None:
    prior = handoff.seed_prior("wrong_instance")
    assert_rollback(handoff, prior, "H2/wrong_instance")


def test_first_flip_creates_version_one(handoff: Handoff) -> None:
    assert handoff.run() == 1
    with handoff.db.connect() as reader:
        (projection,) = reader.execute(select(signal_event_projections)).all()
        (current,) = reader.execute(select(suggestions)).all()
        (thread,) = reader.execute(select(suggestion_threads)).all()
    assert projection.event_id == handoff.new.event_id
    assert (
        projection.instance_ids == [projection.instance_id] == [handoff.new.instance.id]
    )
    assert projection.candidate_signal_id is not None
    assert current.candidate_signal_ids == [projection.candidate_signal_id]
    assert current.strategy_version_ids == [handoff.new.version.id]
    assert (thread.current_suggestion_id, current.seq_no, current.status) == (
        current.id,
        1,
        "active",
    )


def test_zero_match_records_only_empty_projection(handoff: Handoff) -> None:
    handoff.seed_prior("intact")
    with handoff.db.begin() as conn:
        operate(conn, handoff.owner, handoff.new.instance.id, InstanceOp.PAUSE)
    with handoff.db.connect() as reader:
        before = products(reader)
    assert handoff.run() == 0
    with handoff.db.connect() as reader:
        after = products(reader)
    (projection,) = after[signal_event_projections.name]
    assert (projection.event_id, projection.user_id) == (
        handoff.new.event_id,
        handoff.owner,
    )
    assert (
        projection.instance_id,
        projection.instance_ids,
        projection.candidate_signal_id,
    ) == (
        None,
        [],
        None,
    )
    after[signal_event_projections.name] = []
    assert after == before


def test_intact_paused_instance_keeps_old_references(handoff: Handoff) -> None:
    prior = handoff.seed_prior("intact")
    assert handoff.run() == 1
    with handoff.db.connect() as reader:
        (projection,) = reader.execute(select(signal_event_projections)).all()
        old, current = reader.execute(
            select(suggestions).order_by(suggestions.c.seq_no)
        ).all()
        (thread,) = reader.execute(select(suggestion_threads)).all()
        snapshot = reader.execute(
            select(data_snapshots).where(data_snapshots.c.id == current.snapshot_id)
        ).one()
    assert (old.id, old.status, old.superseded_by_id) == (
        prior.id,
        "superseded",
        current.id,
    )
    assert (thread.current_suggestion_id, current.seq_no, current.supersedes_id) == (
        current.id,
        2,
        old.id,
    )
    assert projection.event_id == handoff.new.event_id
    assert (
        projection.instance_ids == [projection.instance_id] == [handoff.new.instance.id]
    )
    assert projection.candidate_signal_id is not None
    assert set(current.candidate_signal_ids) == {
        *prior.candidate_signal_ids,
        projection.candidate_signal_id,
    }
    assert set(current.strategy_version_ids) == {
        *prior.strategy_version_ids,
        handoff.new.version.id,
    }
    assert snapshot._mapping["items"]["carried_from_snapshot_id"] == str(
        prior.snapshot_id
    )
