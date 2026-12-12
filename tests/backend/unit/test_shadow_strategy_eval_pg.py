"""Isolated PG16 tests for 8080-SIG-1212 shadow/research strategy instances and guards."""

from __future__ import annotations

import copy
import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.cli.seed_shadow_strategies import (
    disable_shadow_strategies,
    enable_shadow_strategies,
)
from app.cli.seed_shadow_strategies import (
    main as seed_main,
)
from app.common.errors import AppError, ErrorCode
from app.config import Settings
from app.db.tables.accounts import accounts, holdings
from app.db.tables.market import securities
from app.db.tables.strategy import (
    strategies,
    strategy_card_versions,
    strategy_cards,
    strategy_instances,
    strategy_versions,
)
from app.db.tables.users import users
from app.strategy.instances.creation import create as create_instance
from app.strategy.runtime import (
    SHADOW_BATCH,
    build_shadow_config,
    expected_shadow_templates,
    is_authorized_shadow,
    is_shadow_marked,
)
from app.workers.daily import _w01_noncore_main_net_only
from psycopg import sql
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.engine import Engine, make_url

CODE = "999991.SH"


@pytest.fixture
def isolated_pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    yield from isolated_pg_fixture(monkeypatch)


def isolated_pg_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    setting = os.getenv("AIA_TEST_DATABASE_URL")
    if not setting:
        pytest.fail("AIA_TEST_DATABASE_URL must point to isolated PostgreSQL")
    url = make_url(setting)
    if url.host not in {"127.0.0.1", "::1", "localhost"} or url.port == 55432:
        pytest.fail("use a disposable loopback PostgreSQL port")
    name = "sig_" + uuid.uuid4().hex[:12]
    ident = sql.Identifier(name)
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False),
        autocommit=True,
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
        cfg = Config("src/backend/alembic.ini")
        cfg.set_main_option("script_location", "src/backend/migrations")
        monkeypatch.setenv(
            "DATABASE_URL", engine.url.render_as_string(hide_password=False)
        )
        try:
            command.upgrade(cfg, "head")
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident))


def _seed_user_and_account(
    conn, username: str = "shadow_u1", role: str = "user"
) -> tuple[uuid.UUID, uuid.UUID]:
    uid, aid = uuid.uuid4(), uuid.uuid4()
    now = dt.datetime(2026, 12, 12, 10, 0, tzinfo=dt.UTC)
    conn.execute(
        insert(users).values(
            id=uid,
            username=username,
            password_hash="x",
            role=role,
            status="approved",
            created_at=now,
        )
    )
    conn.execute(
        insert(accounts).values(
            id=aid,
            user_id=uid,
            name="main",
            created_at=now,
        )
    )
    return uid, aid


def test_shadow_seed_idempotent_keeps_formal_heads_and_handles_h01_lifecycle(
    isolated_pg: Engine,
) -> None:
    # 会让它失败的错误实现：导入影子卡时移动 strategy_cards/strategies.current_version_id，
    # 或重复 enable 产生重复实例，或 --disable 覆盖 paused_by='user'。
    with isolated_pg.begin() as conn:
        uid, aid = _seed_user_and_account(conn, "shadow_u1")
        conn.execute(
            insert(securities).values(
                code=CODE,
                name="虚构股",
                exchange="SH",
                board="main",
                type="stock",
                listing_status="listed",
                list_date=dt.date(2020, 1, 1),
                list_date_basis="listing",
                master_source="exchange",
                master_as_of=dt.datetime(2026, 12, 12, 10, 0, tzinfo=dt.UTC),
            )
        )
        conn.execute(
            insert(holdings).values(
                account_id=aid,
                security_code=CODE,
                quantity=100,
                avg_cost=Decimal("10.00"),
            )
        )
        s1 = enable_shadow_strategies(conn, uid)
        assert s1 == {"created": 3, "reused": 0, "h01_holdings": 1}

        # Formal heads must remain untouched (None).
        cards = conn.execute(select(strategy_cards)).all()
        strats = conn.execute(select(strategies)).all()
        assert len(cards) == 3 and all(c.current_version_id is None for c in cards)
        assert len(strats) == 3 and all(s.current_version_id is None for s in strats)

        # Second enable is idempotent.
        s2 = enable_shadow_strategies(conn, uid)
        assert s2 == {"created": 0, "reused": 3, "h01_holdings": 1}

        # Clearing holding pauses H-01 system instance.
        conn.execute(
            update(holdings).where(holdings.c.account_id == aid).values(quantity=0)
        )
        enable_shadow_strategies(conn, uid)
        h01 = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == uid,
                strategy_instances.c.origin == "system",
            )
        ).one()
        assert h01.status == "paused" and h01.paused_by == "system"

        # Disable pauses remaining shadow instances without overwriting user-paused rows.
        s01 = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == uid,
                strategy_instances.c.horizon == "short",
            )
        ).one()
        conn.execute(
            update(strategy_instances)
            .where(strategy_instances.c.id == s01.id)
            .values(status="paused", paused_by="user")
        )
        conn.execute(
            update(strategy_instances)
            .where(strategy_instances.c.id == h01.id)
            .values(paused_until=dt.datetime.now(dt.UTC) + dt.timedelta(days=1))
        )
        paused = disable_shadow_strategies(conn, uid)
        assert paused == 2
        assert (
            conn.scalar(
                select(strategy_instances.c.paused_until).where(
                    strategy_instances.c.id == h01.id
                )
            )
            is None
        )
        s01_after = conn.execute(
            select(strategy_instances).where(strategy_instances.c.id == s01.id)
        ).one()
        assert s01_after.paused_by == "user"
        enable_shadow_strategies(conn, uid)
        assert (
            conn.scalar(
                select(strategy_instances.c.paused_by).where(
                    strategy_instances.c.id == s01.id
                )
            )
            == "user"
        )
        from app.strategy.instances.service import operate
        from app.strategy.instances.state import InstanceOp

        operate(conn, uid, s01.id, InstanceOp.ARCHIVE)
        enable_shadow_strategies(conn, uid)
        assert (
            conn.scalar(
                select(strategy_instances.c.status).where(
                    strategy_instances.c.id == s01.id
                )
            )
            == "archived"
        )

    # CLI entrypoint smoke tests (--enable, --disable, user_not_found, database_url_missing).
    assert seed_main(["--enable", "--username", "shadow_u1"], engine=isolated_pg) == 0
    assert seed_main(["--disable", "--username", "shadow_u1"], engine=isolated_pg) == 0
    assert (
        seed_main(["--disable", "--username", "nonexistent_user"], engine=isolated_pg)
        == 1
    )
    assert (
        seed_main(
            ["--disable", "--username", "shadow_u1"],
            engine=None,
            settings=Settings(_env_file=None, app_env="test", database_url=None),
        )
        == 1
    )

    # Re-holding reactivates system-paused H-01; hash conflict on same version raises ValueError.
    with isolated_pg.begin() as conn:
        uid = conn.scalar(select(users.c.id).where(users.c.username == "shadow_u1"))
        aid = conn.scalar(select(accounts.c.id).where(accounts.c.user_id == uid))
        conn.execute(
            update(holdings).where(holdings.c.account_id == aid).values(quantity=200)
        )
        enable_shadow_strategies(conn, uid)
        h01_re = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == uid,
                strategy_instances.c.origin == "system",
            )
        ).one()
        assert h01_re.status == "active"
        # Corrupt stored config_hash -> _ensure_shadow_version must refuse.
        conn.execute(
            update(strategy_versions)
            .where(strategy_versions.c.id == h01_re.strategy_version_id)
            .values(config_hash="0" * 64)
        )
        with pytest.raises(ValueError, match="shadow_version_hash_conflict"):
            enable_shadow_strategies(conn, uid)


def test_shadow_authorization_3way_digest_cross_db_and_tamper_rejection(
    isolated_pg: Engine,
) -> None:
    # 会让它失败的错误实现：用固定跨库 expected_config_hash 导致不同 card_version_id 失败，
    # 或仅比对 stored config_hash 而未重算 digest(actual_cfg) 放行篡改规则，
    # 或未校验 instance.user_id / strategy.owner_user_id / admin 绕过。
    with isolated_pg.begin() as conn:
        uid, aid = _seed_user_and_account(conn, "shadow_u2", role="admin")
        other_uid, _ = _seed_user_and_account(conn, "shadow_other", role="user")
        enable_shadow_strategies(conn, uid)

        inst = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == uid,
                strategy_instances.c.horizon == "short",
            )
        ).one()
        ver = conn.execute(
            select(strategy_versions).where(
                strategy_versions.c.id == inst.strategy_version_id
            )
        ).one()
        strat = conn.execute(
            select(strategies).where(strategies.c.id == ver.strategy_id)
        ).one()
        _cv = conn.execute(
            select(strategy_card_versions).where(
                strategy_card_versions.c.id == ver.card_version_id
            )
        ).one()

        cfg_ok = Settings(
            _env_file=None,
            app_env="test",
            post_close_strategy_eval_enabled=True,
            shadow_eval_user_ids=(uid,),
        )
        from app.cli.seed_shadow_strategies import sync_holdings
        from app.feedback.pause import resume_due
        from app.strategy.instances import creation, service
        from app.strategy.instances.state import InstanceOp
        from app.strategy.promotions import prepare

        sync_holdings(conn, uid, dt.datetime.now(dt.UTC))
        with pytest.raises(AppError) as rejected:
            prepare(conn, uid, _cv.card_id, cfg_ok, ver.id)
        assert rejected.value.code == ErrorCode.STRATEGY_VERSION_NOT_RUNNABLE
        with pytest.raises(AppError):
            creation.patch(conn, uid, inst.id, {"param_overrides": {"bad": 1}})
        with pytest.raises(AppError):
            service.operate(conn, uid, inst.id, InstanceOp.RESUME)
        assert not resume_due(
            conn,
            uid,
            inst.id,
            cfg_ok.business.risk_controls,
            now=dt.datetime.now(dt.UTC),
        ).changed
        assert is_shadow_marked(ver, inst) is True
        assert is_authorized_shadow(cfg_ok, uid, inst, ver, strat, conn=conn) is True

        # A fabricated card version, even hashed against the real template, is not a DB binding.
        alt_cv_id = uuid.uuid4()
        exp_vno, _, pending = expected_shadow_templates()["st_pullback_ma"]
        alt_cfg = build_shadow_config("st_pullback_ma", pending, alt_cv_id)
        from app.strategy.cards.persistence import digest

        alt_ver = {
            "id": ver.id,
            "strategy_id": strat.id,
            "version_no": exp_vno,
            "lifecycle": "simulating",
            "card_version_id": alt_cv_id,
            "config": alt_cfg,
            "config_hash": digest(alt_cfg),
        }

        assert (
            is_authorized_shadow(cfg_ok, uid, inst, alt_ver, strat, conn=conn) is False
        )

        other_card = conn.execute(
            select(strategy_card_versions).where(
                strategy_card_versions.c.card_id != _cv.card_id,
                strategy_card_versions.c.version_no == exp_vno,
            )
        ).one()
        forged = build_shadow_config("st_pullback_ma", pending, other_card.id)
        wrong = {
            **alt_ver,
            "card_version_id": other_card.id,
            "config": forged,
            "config_hash": digest(forged),
        }
        assert not is_authorized_shadow(cfg_ok, uid, inst, wrong, strat, conn=conn)
        # Negative 1: tamper config JSON while keeping stored config_hash -> MUST REJECT.
        tampered_cfg = copy.deepcopy(ver.config)
        tampered_cfg["extra_tamper"] = True
        tampered_ver = {
            "id": ver.id,
            "strategy_id": strat.id,
            "version_no": ver.version_no,
            "lifecycle": "simulating",
            "card_version_id": ver.card_version_id,
            "config": tampered_cfg,
            "config_hash": ver.config_hash,
        }
        assert (
            is_authorized_shadow(cfg_ok, uid, inst, tampered_ver, strat, conn=conn)
            is False
        )

        # Negative 2: cross-user instance passed by allowlisted user -> MUST REJECT.
        assert (
            is_authorized_shadow(cfg_ok, other_uid, inst, ver, strat, conn=conn)
            is False
        )

        # Negative 3: private template (owner_user_id not None) -> MUST REJECT.
        private_strat = {"id": strat.id, "key": strat.key, "owner_user_id": uid}
        assert (
            is_authorized_shadow(cfg_ok, uid, inst, ver, private_strat, conn=conn)
            is False
        )

        with conn.begin_nested() as save:
            conn.execute(
                update(strategy_cards)
                .where(strategy_cards.c.id == _cv.card_id)
                .values(owner_user_id=other_uid)
            )
            assert not is_authorized_shadow(cfg_ok, uid, inst, ver, strat, conn=conn)
            save.rollback()
        # Negative 4: admin attempting public create_instance on shadow version -> MUST REJECT.
        with pytest.raises(AppError) as exc_info:
            create_instance(
                conn,
                uid,
                is_admin=True,
                version_id=ver.id,
                account_id=aid,
                security_code=None,
                scope="account",
                horizon="short",
                overrides=None,
                budget=None,
                risk_config=cfg_ok.business.risk_controls,
            )
        assert exc_info.value.code == ErrorCode.STRATEGY_VERSION_NOT_RUNNABLE

        # Negative 5: W-01 f.main_net_20d non-core shield allows A1/C2 only, rejects core reference.
        spec = copy.deepcopy(
            expected_shadow_templates()["sw_ma_trend_pullback"][2].blocks[
                "strategy-spec"
            ]
        )
        assert _w01_noncore_main_net_only(spec)
        assert not _w01_noncore_main_net_only({"rules": []})
        spec["rules"].append(
            {"id": "C7", "role": "counter", "core": True, "expr": "f.main_net_20d > 0"}
        )
        assert not _w01_noncore_main_net_only(spec)
        assert (
            _w01_noncore_main_net_only(
                {
                    "rules": [
                        {"role": "entry", "core": True, "expr": "f.main_net_20d > 0"}
                    ]
                }
            )
            is False
        )

        # Negative 6: suggestions.service.view() projects simulating suggestion as blocked when revoked.
        from types import SimpleNamespace

        from app.suggestions import service as sug_svc

        fake_row = SimpleNamespace(
            id=uuid.uuid4(),
            user_id=uid,
            status="active",
            origin="daily",
            name="虚构",
            created_at=dt.datetime(2026, 12, 12, 10, 0, tzinfo=dt.UTC),
            supersedes_id=None,
            superseded_by_id=None,
            holding_context={
                "shadow_research": True,
                "suggestion_view": {
                    "security_code": CODE,
                    "strategies": [
                        {
                            "strategy_key": "st_pullback_ma",
                            "lifecycle": "simulating",
                            "score": None,
                        }
                    ],
                    "executability": {"status": "executable"},
                },
            },
        )
        projected = sug_svc.view(fake_row)
        assert projected["strategies"][0]["shadow_research"]
        assert projected["executability"]["status"] == "blocked"

        # Additional is_authorized_shadow fail-closed branches (disabled switch, param_overrides, wrong batch).
        cfg_off = Settings(
            _env_file=None,
            app_env="test",
            post_close_strategy_eval_enabled=False,
            shadow_eval_user_ids=(uid,),
        )
        assert is_authorized_shadow(cfg_off, uid, inst, ver, strat, conn=conn) is False
        assert (
            is_authorized_shadow(
                cfg_ok, uid, {"user_id": uid, "status": "paused"}, ver, strat, conn=conn
            )
            is False
        )
        assert (
            is_authorized_shadow(
                cfg_ok,
                uid,
                {"user_id": uid, "status": "active", "param_overrides": {"k": 1}},
                ver,
                strat,
                conn=conn,
            )
            is False
        )
        assert (
            is_authorized_shadow(
                cfg_ok,
                uid,
                {
                    "user_id": uid,
                    "status": "active",
                    "param_overrides": {},
                    "strategy_version_id": ver.id,
                    "risk_settings_snapshot": {"shadow_batch": "wrong"},
                },
                ver,
                strat,
                conn=conn,
            )
            is False
        )


def test_runtime_shadow_predicates_fail_closed_branches(isolated_pg: Engine) -> None:
    conn = isolated_pg.connect()
    from app.strategy.runtime import runnable

    uid = uuid.uuid4()
    sid, vid = uuid.uuid4(), uuid.uuid4()
    cfg = Settings(
        _env_file=None,
        app_env="test",
        post_close_strategy_eval_enabled=True,
        shadow_eval_user_ids=(uid,),
    )
    assert runnable("published", "user") is True
    assert (
        is_shadow_marked(
            None, {"risk_settings_snapshot": {"shadow_batch": SHADOW_BATCH}}
        )
        is True
    )
    assert is_shadow_marked(None, None) is False
    assert is_authorized_shadow(cfg, None, {}, {}, {}, conn=conn) is False
    assert is_authorized_shadow(cfg, uid, None, {}, {}, conn=conn) is False
    inst = {
        "user_id": uid,
        "status": "active",
        "param_overrides": {},
        "strategy_version_id": vid,
    }
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {"id": vid, "strategy_id": uuid.uuid4()},
            {"id": sid, "owner_user_id": None, "key": "st_pullback_ma"},
            conn=conn,
        )
        is False
    )
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {"id": vid, "strategy_id": sid},
            {"id": sid, "owner_user_id": None, "key": "unknown_key"},
            conn=conn,
        )
        is False
    )
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {"id": uuid.uuid4(), "strategy_id": sid},
            {"id": sid, "owner_user_id": None, "key": "st_pullback_ma"},
            conn=conn,
        )
        is False
    )
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {"id": vid, "strategy_id": sid, "lifecycle": "draft"},
            {"id": sid, "owner_user_id": None, "key": "st_pullback_ma"},
            conn=conn,
        )
        is False
    )
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {
                "id": vid,
                "strategy_id": sid,
                "lifecycle": "simulating",
                "config": "not-dict",
            },
            {"id": sid, "owner_user_id": None, "key": "st_pullback_ma"},
            conn=conn,
        )
        is False
    )
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {
                "id": vid,
                "strategy_id": sid,
                "lifecycle": "simulating",
                "version_no": 1,
                "config": {},
            },
            {"id": sid, "owner_user_id": None, "key": "st_pullback_ma"},
            conn=conn,
        )
        is False
    )
    exp_vno, exp_src, _ = expected_shadow_templates()["st_pullback_ma"]
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {
                "id": vid,
                "strategy_id": sid,
                "lifecycle": "simulating",
                "version_no": exp_vno,
                "card_version_id": None,
                "config": {"source_hash": exp_src},
            },
            {"id": sid, "owner_user_id": None, "key": "st_pullback_ma"},
            conn=conn,
        )
        is False
    )
    cv_id = uuid.uuid4()
    assert (
        is_authorized_shadow(
            cfg,
            uid,
            inst,
            {
                "id": vid,
                "strategy_id": sid,
                "lifecycle": "simulating",
                "version_no": exp_vno,
                "card_version_id": cv_id,
                "config": {"source_hash": exp_src},
            },
            {"id": sid, "owner_user_id": None, "key": "st_pullback_ma"},
            conn=conn,
        )
        is False
    )
    conn.close()


def test_bundled_templates_match_formal_cards() -> None:
    from pathlib import Path

    from app.strategy.cards.importing import prepare_document

    templates = expected_shadow_templates()
    assert {key: v[0] for key, v in templates.items()} == {
        "st_pullback_ma": 4,
        "sw_ma_trend_pullback": 4,
        "hold_risk_monitor": 5,
    }
    total = 0
    for key, (_, _, pending) in templates.items():
        item = prepare_document(
            Path(__file__)
            .resolve()
            .parents[3]
            .joinpath("docs/strategies/cards", key + ".md")
            .read_text()
        )
        assert item
        # Keep original document digest, omit prose and unused security labels.
        item = item.model_copy(update={"narrative": ""})
        for fixture in item.blocks["validation"]["fixtures"]:
            fixture.pop("desc", None)
            fixture["security"].pop("code", None)
        assert item == pending
        spec = item.blocks["strategy-spec"]
        assert spec["rules"] and spec["params_schema"]
        total += len(spec["params_schema"])
    assert total == 33


def test_independent_database_bindings(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 会让它失败的错误实现：静态配置摘要忽略两库随机卡行，或授权时信任待验配置。
    from contextlib import contextmanager
    from types import SimpleNamespace

    from app.cli import seed_shadow_strategies as seed
    from app.strategy.runtime import shadow_access

    new_database = contextmanager(isolated_pg_fixture)
    with new_database(monkeypatch) as second:
        ids = set()
        for engine in (isolated_pg, second):
            with engine.begin() as conn:
                uid, _ = _seed_user_and_account(conn)
                with pytest.raises(ValueError, match="active_account_not_found"):
                    enable_shadow_strategies(conn, uuid.uuid4())
                with monkeypatch.context() as m:
                    m.setattr(
                        seed, "run_fixtures", lambda *_: [SimpleNamespace(passed=False)]
                    )
                    with pytest.raises(ValueError, match="shadow_fixture_mismatch"):
                        enable_shadow_strategies(conn, uid)
                enable_shadow_strategies(conn, uid)
                cfg = Settings(
                    app_env="test",
                    post_close_strategy_eval_enabled=True,
                    shadow_eval_user_ids=(uid,),
                )
                monkeypatch.setattr("app.config.get_settings", lambda cfg=cfg: cfg)
                for item in conn.execute(select(strategy_instances)):
                    assert shadow_access(
                        conn, uid, item.id, item.strategy_version_id
                    ) == (True, True)
                ids.update(conn.scalars(select(strategy_card_versions.c.id)))
        assert len(ids) == 6


def test_shadow_candidate_rejects_revocation_and_intraday_origin(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 会让它失败的错误实现：撤权后仍写影子候选，或允许获授权的影子实例从盘中事件写入。
    from app.db.tables.signals import candidate_signals
    from app.signals.service import write_candidate
    from app.strategy.runtime import shadow_access

    from tests.backend.unit.test_tb239b_restriction_recheck import _write_content

    with isolated_pg.begin() as conn:
        owner, _ = _seed_user_and_account(conn)
        enable_shadow_strategies(conn, owner)
        inst = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == owner,
                strategy_instances.c.horizon == "short",
            )
        ).one()
        content, facts = _write_content(uuid.uuid4())
        for authorized, event_id in ((False, None), (True, uuid.uuid4())):
            cfg = Settings(
                _env_file=None,
                app_env="test",
                post_close_strategy_eval_enabled=True,
                shadow_eval_user_ids=(owner,) if authorized else (),
            )
            monkeypatch.setattr("app.config.get_settings", lambda cfg=cfg: cfg)
            assert shadow_access(conn, owner, inst.id, inst.strategy_version_id) == (True, authorized)
            result = write_candidate(
                conn,
                user_id=owner,
                instance_id=inst.id,
                content=content,
                facts=facts,
                market_rules=cfg.business.market_rules,
                same_template_cooldown_days=3,
                origin_signal_event_id=event_id,
            )
            assert result == {"id": None, "diagnostic": "version_not_runnable"}
            assert conn.execute(select(candidate_signals.c.id)).first() is None
