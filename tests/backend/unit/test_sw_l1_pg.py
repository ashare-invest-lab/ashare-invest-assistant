"""Synthetic SW tree and membership only. No upstream access."""

import base64
import datetime as dt
import hashlib
import json
from uuid import uuid4, uuid5

import pytest
from alembic import command
from app.cli import delete_user_data
from app.db.migration_check import MigrationLineageError, _require_empty_sw_l1
from app.db.tables.market import raw_payloads, securities, trading_calendar
from app.db.tables.market import sw_l1_membership_snapshots as snapshots
from app.db.tables.ops import ingest_request_log as log
from app.db.tables.research import watchlist_items
from app.db.tables.strategy import feature_catalog
from app.ingest import sw_l1 as src
from app.marketdata import sw_l1 as sw
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from tests.backend.unit.test_financial_report_versions_protection_pg import (
    _owner,
)
from tests.backend.unit.test_financial_report_versions_protection_pg import (
    purge_db as purge_db,  # noqa: PLC0414
)
from tests.backend.unit.test_minute_bars_today_pg import (
    _migration_config,
)
from tests.backend.unit.test_minute_bars_today_pg import (
    isolated_pg as isolated_pg,  # noqa: PLC0414
)

CODE = "999991.SH"
SAT = dt.date(2026, 12, 5)
MON = SAT + dt.timedelta(days=2)
TREE = [
    {"code": "sw_a", "name": "合成甲", "pcode": "swhy"},
    {"code": "sw_b", "name": "合成乙", "pcode": "swhy"},
    {"code": "sw2_a", "name": "甲一", "pcode": "sw_a"},
    {"code": "sw2_b", "name": "乙一", "pcode": "sw_b"},
    {"code": "sw2_c", "name": "甲二", "pcode": "sw_a"},
    {"code": "other", "name": "概念", "pcode": ""},
]
MEMBERS = [{"code": "sw2_a"}, {"code": "sw2_c"}, {"code": "other"}]
PROOF = hashlib.sha256(b"synthetic-v9").hexdigest()


def at(day=SAT, h=12, minute=0):
    return dt.datetime.combine(day, dt.time(h, minute), src.BEIJING)


def prepare(conn):
    pair = _owner(conn)
    conn.execute(
        insert(securities).values(
            code=CODE,
            exchange="SH",
            type="stock",
            name="合成",
            listing_status="listed",
            master_as_of=at(),
        )
    )
    conn.execute(insert(watchlist_items).values(user_id=pair[0], security_code=CODE))
    for n in range(-1, 5):
        day = SAT + dt.timedelta(days=n)
        conn.execute(
            insert(trading_calendar).values(date=day, is_open=day.weekday() < 5)
        )
    return pair


def bind(conn, pair, revision=1, members=MEMBERS, tree=TREE):
    owner, licence = pair
    batch = uuid5(licence, f"{sw.KIND}:{SAT}")
    binding = {
        "user_id": owner,
        "source_licence_id": licence,
        "code": CODE,
        "batch_id": batch,
        "revision": revision,
    }
    receipt = str(uuid4())
    for endpoint, code, rows, key in (
        (sw.TREE, "", tree, "tree_raw_payload_id"),
        (sw.MEMBER, CODE, members, "member_raw_payload_id"),
    ):
        attempt, raw_id = uuid4(), uuid4()
        info = sw.request(owner, licence, batch, revision, SAT, code, receipt, PROOF)
        raw = json.dumps(rows).encode()
        conn.execute(
            insert(log).values(
                id=attempt,
                requested_at=at(),
                finished_at=at(),
                licence_id=licence,
                requester=sw.KIND,
                priority="P2",
                dataset=sw.DATASET,
                endpoint_key=sw.KEYS[endpoint],
                symbols_count=int(bool(code)),
                dedup_key=sw.digest(info),
                status="done",
                http_status=200,
            )
        )
        conn.execute(
            insert(raw_payloads).values(
                id=raw_id,
                request_id=attempt,
                endpoint=endpoint,
                batch_id=batch,
                fetched_at=at(),
                params_hash=sw.digest(info),
                status="ok",
                body_hash=hashlib.sha256(raw).hexdigest(),
                body={
                    "request": info,
                    "request_id": str(attempt),
                    "content_base64": base64.b64encode(raw).decode(),
                },
            )
        )
        binding[key] = raw_id
    return binding


def test_schema_and_roles(purge_db, repo_root):
    # 会让它失败的错误实现：降级删掉已有行、允许改写历史，或维护清理越户。
    cfg = _migration_config(purge_db)
    with pytest.raises(MigrationLineageError):
        _require_empty_sw_l1(None)
    command.downgrade(cfg, "0061")
    with purge_db.begin() as c:
        assert c.scalar(text("SELECT version_num FROM alembic_version")) == "0061"
        with pytest.raises(MigrationLineageError, match="check failed"):
            _require_empty_sw_l1(c)
    command.upgrade(cfg, "head")
    from tests.backend.unit.test_financial_report_versions_protection_pg import (
        _grants_block,
    )

    with purge_db.begin() as c:
        for tag in ("grants", "purges", "maint", "o33", "o60_gate_funcs"):
            c.exec_driver_sql(
                _grants_block(tag), execution_options={"no_parameters": True}
            )
        feature = c.execute(
            select(feature_catalog).where(feature_catalog.c.feature_key == "f.sw_l1")
        ).one()
        assert (feature.status, feature.unit, feature.dimension) == (
            "declared",
            "code",
            "sector_market",
        )
        from app.strategy.cards.feature_meta import load_metadata
        from app.strategy.cards.preflight import feature_registry

        docs = repo_root / "docs/strategies"
        catalog = (docs / "feature_spec.md").read_text()
        registry = feature_registry(catalog)
        metadata = load_metadata(
            (docs / "feature_catalog_meta.yaml").read_text(), catalog, registry
        )
        meta = next(x for x in metadata if x.feature_key == "f.sw_l1")
        assert meta.description == feature.description
        for field in ("frequency", "source", "pit_rule", "adjust", "unit"):
            assert registry["f.sw_l1"][field] == getattr(feature, field)
        pair = prepare(c)
        other = _owner(c)
        one, two = bind(c, pair), bind(c, other)
        c.execute(text("SET LOCAL ROLE aia_ingest"))
        assert sw.append(c, one, at()) and sw.append(c, two, at())
        assert not sw.append(c, one, at())
        assert (
            c.scalar(
                text(
                    "SELECT app.purge_row_owner('market.sw_l1_membership_snapshots',to_jsonb(s)) FROM market.sw_l1_membership_snapshots s WHERE user_id=:uid"
                ),
                {"uid": pair[0]},
            )
            == pair[0]
        )
    with pytest.raises(MigrationLineageError, match="0062"):
        command.downgrade(cfg, "0061")
    for role in ("aia_api", "aia_ingest", None):
        with purge_db.begin() as c:
            if role:
                c.execute(text("SET LOCAL ROLE " + role))
            assert c.scalar(select(func.count()).select_from(snapshots)) == 2
            for query in [
                update(snapshots).values(revision=3),
                delete(snapshots),
                text("TRUNCATE market.sw_l1_membership_snapshots"),
            ]:
                with pytest.raises(DBAPIError), c.begin_nested():
                    c.execute(query)
            if role == "aia_api":
                assert not c.scalar(
                    text(
                        "SELECT has_table_privilege(current_user,'market.sw_l1_membership_snapshots','INSERT')"
                    )
                )
    with purge_db.begin() as c:
        c.execute(text("SET LOCAL ROLE aia_maint"))
        with pytest.raises(DBAPIError), c.begin_nested():
            c.execute(select(snapshots))
        plan = delete_user_data.build_plan(c, pair[0])
        assert not plan.unknown_triggers and not plan.blockers
        assert (
            delete_user_data.run_purge(c, plan)[
                "delete:market.sw_l1_membership_snapshots"
            ]
            == 1
        )
    with purge_db.connect() as c:
        assert c.scalars(select(snapshots.c.user_id)).all() == [other[0]]


def test_tree_and_input_guards():
    assert sw.resolve(TREE, MEMBERS) == ("sw_a", "合成甲", None)
    for members in (
        [],
        [{"code": "unknown"}],
        MEMBERS + [{"code": "sw2_b"}],
        [{"code": "sw_a", "name": "异名"}],
    ):
        assert sw.resolve(TREE, members) == (None, None, sw.CONFLICT)
    for parent in (None, "missing", "sw2_a", "sw2_c", "swhy"):
        broken = [r | {"pcode": parent} if r["code"] == "sw2_a" else r for r in TREE]
        assert sw.resolve(broken, MEMBERS)[2] == sw.CONFLICT
    for data in (
        None,
        {},
        [],
        [1],
        TREE + TREE,
        [{"code": {}, "name": "A"}],
        [{"code": "x y", "name": "A"}],
        [{"code": "x", "name": "\ud800"}],
        [{"code": "x", "name": "A", "pcode": False}],
        [{"code": "x", "name": "a" * 129}],
    ):
        with pytest.raises(ValueError):
            sw.decode(json.dumps(data).encode(), sw.TREE, "")
    for bad in ({"isleaf": True}, {"zq": "999992.SH"}, {"name": []}, {"pcode": False}):
        with pytest.raises(ValueError):
            sw.decode(json.dumps([{"code": "sw_a"} | bad]).encode(), sw.MEMBER, CODE)
    with pytest.raises(ValueError):
        sw.decode(b"[" * 2000 + b"]" * 2000, sw.MEMBER, CODE)


def test_pit_and_pair_replay(isolated_pg):
    # 会让它失败的错误实现：取首项、使用异证或迟到原包、用最新修订倒填旧截点。
    with isolated_pg.begin() as c:
        pair = prepare(c)
        other = _owner(c)
        opening = at(MON, 9, 30)
        before = opening - dt.timedelta(microseconds=1)
        assert sw.effective_from(c, before.astimezone(dt.UTC)) == opening
        assert sw.effective_from(c, opening) == at(MON + dt.timedelta(days=1), 9, 30)
        assert sw.effective_from(c, at()) == opening
        with pytest.raises(ValueError):
            sw.effective_from(c, opening.replace(tzinfo=None))
        with pytest.raises(ValueError):
            sw.effective_from(c, at(MON + dt.timedelta(days=2)))
        one = bind(c, pair)
        with pytest.raises(ValueError):
            sw.append(c, one | {"user_id": other[0]}, at())
        assert sw.append(c, one, at())

        def read(cutoff=opening):
            return sw.observation(c, pair[0], CODE, at(MON, 18), cutoff)

        assert read(before)["value"] is None
        assert sw.observation(c, other[0], CODE, at(MON), opening)["value"] is None
        assert sw.observation(c, uuid4(), CODE, at(MON), opening)["value"] is None
        assert read()["value"] == "sw_a"
        for table, fields in (
            (log, {"licence_id": other[1]}),
            (log, {"status": "failed"}),
            (log, {"http_status": 201}),
            (log, {"requested_at": at() + dt.timedelta(microseconds=1)}),
            (log, {"requested_at": at() - dt.timedelta(minutes=1)}),
            (log, {"finished_at": at() - dt.timedelta(microseconds=1)}),
            (log, {"finished_at": at(MON)}),
            (log, {"dataset": "bad"}),
            (log, {"endpoint_key": "bad"}),
            (raw_payloads, {"params_hash": "bad"}),
            (raw_payloads, {"body_hash": "bad"}),
            (raw_payloads, {"batch_id": uuid4()}),
            (raw_payloads, {"request_id": uuid4()}),
            (raw_payloads, {"body": {}}),
        ):
            with c.begin_nested() as sp:
                c.execute(update(table).values(**fields))
                assert read()["gap"] == sw.INVALID
                sp.rollback()
        with c.begin_nested() as sp:
            c.execute(
                delete(trading_calendar).where(
                    trading_calendar.c.date == SAT + dt.timedelta(days=1)
                )
            )
            assert read()["gap"] == sw.INVALID
            sp.rollback()
        with c.begin_nested() as sp:
            c.execute(
                update(log)
                .where(log.c.endpoint_key == sw.KEYS[sw.TREE])
                .values(finished_at=at() + dt.timedelta(microseconds=1))
            )
            with pytest.raises(ValueError, match=sw.INVALID):
                sw.projection(c, one, opening)
            sp.rollback()
        with c.begin_nested() as sp:
            fourth = bind(c, pair, 4)
            c.execute(
                insert(snapshots).values(
                    **fourth,
                    **(sw.projection(c, fourth, opening) | {"industry_name": "异名"}),
                    first_seen=at(),
                )
            )
            assert read()["gap"] == sw.INVALID
            sp.rollback()
        second = bind(c, pair, 2, MEMBERS + [{"code": "sw2_b"}])
        with pytest.raises(ValueError):
            sw.append(
                c, second | {"tree_raw_payload_id": one["tree_raw_payload_id"]}, opening
            )
        assert sw.append(c, second, at(MON, 11))
        assert read()["value"] == "sw_a"
        assert read(at(MON, 12))["gap"] == sw.CONFLICT


def test_report_pit_archive_and_failure_isolation(isolated_pg, monkeypatch):
    # 会让它失败的错误实现：文本行业落 Decimal 或新增键破坏旧归档，修订不入哈希。
    from app.db.tables.realtime import daily_reports
    from app.reports import dimensions, service
    from app.reports.models import ArchivedReport

    with isolated_pg.begin() as c:
        pair = prepare(c)
        owner = pair[0]
        now = at(MON, 18)

        def build():
            uid = service.build(c, owner, MON, now)
            return c.execute(
                select(daily_reports).where(daily_reports.c.id == uid)
            ).one()

        original = build()
        assert original.summary["sw_l1"][CODE]["value"] is None
        assert original.summary["sw_l1"][CODE]["gap"] == "sw_l1_v9_pending"
        assert sw.append(c, bind(c, pair), at())
        report = build()
        assert report.id != original.id
        assert report.summary["sw_l1"][CODE]["value"] == "sw_a"
        assert "sw_l1" not in report.body
        assert ArchivedReport.model_validate_json(json.dumps(report.body)).stocks
        assert build().id == report.id
        _, groups, evidence, _ = dimensions.build_with_suspension(
            c, owner, None, CODE, MON, now
        )
        group = next(g for g in groups if g["dimension"] == "sector_market")
        assert group["feature_refs"][0]["status"] == "declared"
        assert "合成甲" in group["facts"][0]["text"]
        proof = next(e for e in evidence if e["key"] == "f.sw_l1")
        assert proof["epistemic_type"] == "estimate" and proof["value"] == "sw_a"
        assert sw.append(c, bind(c, pair, 2), at())
        updated = build()
        assert updated.summary["sw_l1"][CODE]["revision"] == 2
        assert updated.summary["input_hash"] != report.summary["input_hash"]
        assert (
            c.scalar(
                select(daily_reports.c.summary).where(daily_reports.c.id == original.id)
            )
            == original.summary
        )
        assert sw.append(c, bind(c, pair, 3), now)
        assert build().id == updated.id

        def broken(*args):
            raise ValueError("synthetic")

        monkeypatch.setattr(sw, "observation", broken)
        extra = {}
        _, partial, _, _ = dimensions.build_with_suspension(
            c, owner, None, CODE, MON, now, sw_l1_summary=extra
        )
        assert extra[CODE]["gap"] == sw.INVALID
        assert [g for g in groups if g["dimension"] != "sector_market"] == [
            g for g in partial if g["dimension"] != "sector_market"
        ]


def test_weekly_fake_transport(isolated_pg, monkeypatch, tmp_path):
    # 会让它失败的错误实现：忽略授权、停机闩、保护窗或预约后的暂停，重复发包或误退额度。
    from app.config import Settings
    from app.ingest import daily_lists, egress
    from app.ingest.core import IngestCore

    with isolated_pg.begin() as c:
        owner, lid = prepare(c)
    cfg = Settings(_env_file=None, redis_url=None)
    auth = tmp_path / "grant"
    monkeypatch.setattr(src, "AUTHORIZATION", auth)
    monkeypatch.setattr(src, "HALT", tmp_path / "domain")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared")
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "stop")
    monkeypatch.setattr(
        src.daily_bars,
        "_receipt_permission_ok",
        lambda path: path == auth and path.exists(),
    )
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture-credential")
    monkeypatch.setattr(egress, "get_settings", lambda: cfg)
    now = at()
    mode = "ok"
    calls = []
    paused = False
    grant = {
        "user_id": str(owner),
        "licence_id": str(lid),
        "receipt_id": str(uuid4()),
        "kind": sw.KIND,
        "codes": [CODE],
        "max_calls": 2,
        "not_before": at(SAT, 10).isoformat(),
        "expires_at": at(SAT, 13).isoformat(),
        "revision": 1,
        "v9_verified": True,
        "v9_sha256": PROOF,
    }

    def run():
        core = IngestCore(cfg=cfg.business.ingest.licences, engine=isolated_pg)
        return src.tick(isolated_pg, core, clock=lambda: now)

    def check():
        if paused:
            raise egress.EgressDenied("paused")

    def fake(
        path,
        secret,
        query,
        *,
        decimal,
        at_wire,
        on_response,
        on_raw_response,
        before_connect,
    ):
        before_connect()
        at_wire()
        calls.append(path)
        if mode == "lost":
            raise OSError
        rows = TREE if path == sw.TREE + "/" else MEMBERS
        if mode == "bad":
            rows = [{"code": "\ud800"}]
        on_raw_response(json.dumps(rows).encode())
        return 200, rows

    monkeypatch.setattr(egress, "check_operator_pause", check)
    monkeypatch.setattr(egress, "_https_get", fake)
    monkeypatch.setitem(egress.mairui_get.__kwdefaults__, "transport", fake)
    original = egress.mairui_get

    def intercept(**kw):
        reserve = kw["before_send"]

        def after():
            nonlocal paused
            reserve()
            paused = mode == "pause"
            if mode == "revoke":
                auth.write_text(json.dumps(grant | {"revision": 2}))

        kw["before_send"] = after
        return original(**kw)

    monkeypatch.setattr(egress, "mairui_get", intercept)
    assert run() == 0
    for bad in (
        {"max_calls": True},
        {"v9_verified": False},
        {"v9_sha256": ""},
        {"revision": 0},
        {"codes": [CODE, CODE]},
        {"licence_id": str(uuid4())},
    ):
        auth.write_text(json.dumps(grant | bad))
        assert run() == 0
    auth.write_text(json.dumps(grant))
    for now in [
        at(MON),
        at(SAT, 17, 10),
        at(SAT, 17, 44),
        at(SAT, 17, 45),
        at(SAT, 12, 1),
    ]:
        assert run() == 0
    now = at()
    src.HALT.symlink_to(tmp_path / "missing")
    assert run() == 0
    src.HALT.unlink()
    daily_lists.HALT.touch()
    assert run() == 0
    daily_lists.HALT.unlink()
    paused = True
    assert run() == 0
    paused = False
    mode = "pause"
    assert run() == 0
    paused = False
    mode = "revoke"
    assert run() == 0 and not calls
    with isolated_pg.connect() as c:
        assert list(c.scalars(select(log.c.status))) == ["dropped"] * 2
    auth.write_text(json.dumps(grant))
    mode = "ok"
    assert run() == 1 and run() == 0 and len(calls) == 2
    with isolated_pg.connect() as c:
        assert sw.observation(c, owner, CODE, at(MON), at(MON))["value"] == "sw_a"
    for revision, mode in [(2, "bad"), (3, "lost")]:
        grant.update(revision=revision, receipt_id=str(uuid4()))
        auth.write_text(json.dumps(grant))
        if mode == "bad":
            assert run() == 0 and not src.HALT.exists()
        else:
            with pytest.raises(daily_lists.DailyHaltError):
                run()
    assert src.HALT.stat().st_mode & 0o777 == 0o600
    with isolated_pg.connect() as c:
        assert (
            c.scalar(
                select(func.count()).select_from(log).where(log.c.status == "failed")
            )
            == 2
        )
        assert not c.scalar(select(log.c.id).where(log.c.status == "queued"))


def test_worker_keeps_next_tick_on_industry_failure(monkeypatch, caplog):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.config import Settings
    from app.ingest import daily_lists, runtime, sector_close
    from app.workers import ingest

    client = Mock()
    client.exists.return_value = False
    monkeypatch.setattr(ingest.redis.Redis, "from_url", Mock(return_value=client))
    monkeypatch.setattr(
        runtime, "get_ingest_core", lambda: SimpleNamespace(engine=object())
    )
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(ingest, "tick_realtime_quotes", Mock())
    monkeypatch.setattr(daily_lists, "tick", Mock())
    for path in (
        "verify_licence.tick",
        "bj_market_close.advance",
        "benchmark_close.tick",
        "personal_minute_close.tick",
    ):
        monkeypatch.setattr(f"app.ingest.{path}", Mock())
    monkeypatch.setattr(src, "tick", Mock(side_effect=ValueError("synthetic")))
    after = Mock()
    monkeypatch.setattr(sector_close, "tick", after)
    ingest.write_heartbeat(
        Settings(_env_file=None, redis_url="redis://localhost", daily_bars_source="off")
    )
    assert "SW membership tick failed: ValueError" in caplog.text
    after.assert_called_once()
    client.close.assert_called_once()
