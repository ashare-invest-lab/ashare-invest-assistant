"""Fictional N1 and SE1 observations; the existing daily consumer owns every send."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import uuid
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import psycopg
import pytest
import redis
import yaml
from app import bj_offline_volume
from app.config_files import IngestConfig
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists, egress, runtime
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.engine import make_url

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

DAY = dt.date(2026, 11, 16)
NOW = dt.datetime(2026, 12, 1, 19, 5, tzinfo=BEIJING)
CODES = ["999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH"]
OWNER, LICENCE, RID = (uuid.UUID(int=i) for i in (8001, 8002, 8003))
# tests/backend/unit/test_minute_bars_today_pg.py::isolated_pg uses
# name = "test_minute_today_" + uuid.uuid4().hex.
ISOLATED_DB_NAME = r"test_minute_today_[0-9a-f]{32}"


def _require_isolated_engine(engine):
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    admin_database = make_url(dsn).database
    if not admin_database:
        pytest.fail("AIA_TEST_DATABASE_URL 必须指定管理库名", pytrace=False)
    database = engine.url.database
    if database == admin_database:
        pytest.fail("world 夹具拿到的是管理库 engine", pytrace=False)
    if not re.fullmatch(ISOLATED_DB_NAME, database or ""):
        pytest.fail("world 夹具拿到的库名不符合隔离临时库命名规则", pytrace=False)


def _make_pg_world(engine, monkeypatch, tmp_path, repo_root):
    _require_isolated_engine(engine)
    # Register only these fictional symbols with the exchange classifier for this test.
    fictional_sh = tuple(code.removesuffix(".SH") for code in CODES)
    monkeypatch.setattr(bj_offline_volume, "_SH", bj_offline_volume._SH + fictional_sh)
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=OWNER,
                username="fictional_gapfill",
                role="user",
                status="approved",
                password_hash="unused",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=LICENCE,
                user_id=OWNER,
                status="active",
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=LICENCE.bytes,
            )
        )
        conn.execute(
            insert(securities).values(
                type="stock",
                exchange="SH",
                name="fictional",
                board="main",
                listing_status="listed",
            ),
            [{"code": code} for code in CODES],
        )
        conn.execute(
            insert(watchlist_items).values(user_id=OWNER),
            [{"security_code": code} for code in CODES],
        )
        conn.execute(
            insert(trading_calendar),
            [{"date": day, "is_open": True} for day in (DAY, NOW.date(), dt.date(2026, 11, 13))],
        )
    cfg = yaml.safe_load((repo_root / "config/ingest.yaml").read_text())
    core = IngestCore(IngestConfig.model_validate(cfg).licences, engine=engine)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: core)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BATCH_LIMIT", 5)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 5)
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared-halt")
    calls = []

    def wire(path, secret, query, *, decimal):
        calls.append((path, time.monotonic()))
        w.receipts.append(getattr(w, "response_status", 200))
        if getattr(w, "empty_response", False):
            return 200, []
        if hasattr(w, "response_body") or getattr(w, "response_status", 200) != 200:
            return w.response_status, getattr(w, "response_body", {})
        date = dt.date.fromisoformat(query.split("st=")[1].split("&")[0])
        return 200, [
            {
                "t": date.isoformat(),
                "o": 8,
                "h": 8,
                "l": 8,
                "c": 8,
                "pc": 8,
                "v": 1,
                "a": 8,
                "sf": 0,
            }
        ]

    monkeypatch.setattr(egress, "mairui_get", partial(egress.mairui_get, transport=wire))
    grant = fetcher.DailyBarsGrant(
        OWNER,
        LICENCE,
        RID,
        NOW - dt.timedelta(days=1),
        NOW + dt.timedelta(days=1),
        "fictional-grant",
    )
    w = SimpleNamespace(
        rates=core.cfg,
        engine=engine,
        root=tmp_path,
        calls=calls,
        receipts=[],
        grant=grant,
        key="gapfill-test:" + uuid.uuid4().hex,
        observations=[(OWNER, DAY, code) for code in CODES[:3]],
        booked={CODES[2]},
        planned=set(),
        states={},
        stamp=NOW,
    )
    return w


@pytest.fixture
def pg_world(isolated_pg, monkeypatch, tmp_path, repo_root):  # noqa: F811
    return _make_pg_world(isolated_pg, monkeypatch, tmp_path, repo_root)


@pytest.fixture
def world(isolated_pg, redis_url, monkeypatch, tmp_path, repo_root):  # noqa: F811
    w = _make_pg_world(isolated_pg, monkeypatch, tmp_path, repo_root)
    w.client = redis.Redis.from_url(redis_url)
    try:
        yield w
    finally:
        w.client.delete(w.key)
        w.client.close()


def test_pg_world_uses_isolated_temp_database(pg_world):
    engine = pg_world.engine
    database = engine.url.database
    assert re.fullmatch(ISOLATED_DB_NAME, database)
    assert database != make_url(os.environ["AIA_TEST_DATABASE_URL"]).database
    with engine.connect() as conn:
        assert conn.scalar(text("select current_database()")) == database


def test_world_uses_isolated_temp_database(world):
    database = world.engine.url.database
    assert re.fullmatch(ISOLATED_DB_NAME, database)
    assert database != make_url(os.environ["AIA_TEST_DATABASE_URL"]).database


@pytest.mark.parametrize(
    "dsn",
    [
        None,
        "postgresql://aia@192.0.2.1:55432/fixture_admin",
        "postgresql://aia@127.0.0.1:1/fixture_admin",
    ],
    ids=["unset", "non-loopback", "unreachable-loopback"],
)
def test_pg_world_fixtures_fail_instead_of_skip_on_bad_dsn(dsn, tmp_path, repo_root):
    # 防止 world 夹具先探测 PG，再把已配置但非法或不可达的 DSN 当作 pytest.skip。
    # T-908-REVIEW-arch.md B3：CI 计数从 3825/74/0 变为 3824/75/0，仍退出 0。
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTEST_PLUGINS", None)
    if dsn is None:
        env.pop("AIA_TEST_DATABASE_URL", None)
    else:
        env["AIA_TEST_DATABASE_URL"] = dsn
    # session 级 redis_url 先求值。用占位地址避免容器回退，PG 初始化失败时不会连接 Redis。
    env["AIA_TEST_REDIS_URL"] = "redis://127.0.0.1:1/0"
    report = tmp_path / "r.xml"
    module = "tests/backend/unit/test_daily_bars_gapfill.py"
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-c", "tests/pytest.ini", "-q", "--color=no",
            "--tb=short", "-p", "no:cacheprovider", f"--junitxml={report}",
            f"{module}::test_pg_world_uses_isolated_temp_database",
            f"{module}::test_world_uses_isolated_temp_database",
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    xml = ElementTree.parse(report).getroot()
    cases = xml.findall(".//testcase")
    assert len(cases) == 2
    for case in cases:
        error = case.find("error")
        assert error is not None, case.attrib
        assert "AIA_TEST_DATABASE_URL" in error.get("message", "")
    assert xml.find(".//skipped") is None


def test_world_rejects_isolated_pg_double_that_yields_the_admin_engine(monkeypatch, tmp_path, repo_root):
    # T-908-REVIEW-arch.md B2/实验 A：若 isolated_pg 直接产出已迁移的管理库 engine，
    # world 夹具必须在把用户、许可和证券种子写入共享管理库之前失败。
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:1/fixture_admin")
    engine = Mock()
    engine.url = make_url("postgresql+psycopg://aia@127.0.0.1:1/fixture_admin")

    with pytest.raises(pytest.fail.Exception, match="管理库"):
        _make_pg_world(engine, monkeypatch, tmp_path, repo_root)

    engine.begin.assert_not_called()
    engine.connect.assert_not_called()
    engine.raw_connection.assert_not_called()
    engine.execute.assert_not_called()
    assert engine.mock_calls == []


@pytest.mark.parametrize(
    "database",
    ["aia", "test_minute_today_ABC", "test_minute_today_" + "0" * 31, "test_other_" + "0" * 32],
    ids=["admin", "invalid-name", "wrong-length", "wrong-prefix"],
)
def test_world_rejects_non_isolated_database_names(database, monkeypatch, tmp_path, repo_root):
    # 防止只比较管理库名，漏掉隔离临时库的命名规则。
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:1/aia")
    engine = Mock()
    engine.url = make_url(f"postgresql+psycopg://aia@127.0.0.1:1/{database}")

    with pytest.raises(pytest.fail.Exception):
        _make_pg_world(engine, monkeypatch, tmp_path, repo_root)

    assert engine.mock_calls == []


def test_world_dials_only_with_pinned_hostaddr(isolated_pg, monkeypatch, tmp_path, repo_root):  # noqa: F811
    # T-908-REVIEW-arch.md B1/实验 E：防止恢复一条未指定 hostaddr 的独立探测连接。
    real = psycopg.connect
    calls = []

    def record_connect(*args, **kwargs):
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(psycopg, "connect", record_connect)
    _make_pg_world(isolated_pg, monkeypatch, tmp_path, repo_root)

    # SQLAlchemy passes the URL query value by keyword when it opens a new connection.
    # Report indices only, so an unpinned call cannot expose its DSN in the assertion.
    assert not [
        index for index, (args, kwargs) in enumerate(calls)
        if "hostaddr" not in kwargs
        and not any(isinstance(arg, str) and "hostaddr=" in arg for arg in args)
    ]


def sources(w):
    from app.ingest.daily_bars_gapfill import (
        DailyGap,
        GapfillInputs,
        Observation,
        QuotaEvidence,
    )

    return GapfillInputs(
        scan=lambda conn, now: [
            Observation(
                DailyGap(*obs, getattr(w, "licence", LICENCE)),
                *w.states.get(obs, ("missing", "daily_bar_missing")),
            )
            for obs in w.observations
        ],
        inspect_cell=lambda conn, cell, now: Observation(
            cell, *w.states.get((cell.owner, cell.day, cell.code), ("missing", "daily_bar_missing"))
        ) if (cell.owner, cell.day, cell.code) in w.observations else Observation(
            cell, "excluded", "outside_approval"
        ),
        requested=getattr(
            w,
            "requested",
            lambda conn, owner, day, current: None if w.booked is None else w.booked | w.planned,
        ),
        paused=lambda: bool(w.client.exists(w.key)),
        quota=lambda conn, cell, now: getattr(
            w,
            "quota",
            QuotaEvidence(now.date(), LICENCE, "rate_only", "fictional N0 rate-only source", True),
        ),
    )


def polling(w, with_inputs=True):
    kwargs = {"gapfill": sources(w)} if with_inputs else {}
    return consumer.tick(
        w.engine,
        grant_reader=lambda _: w.grant,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
        transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
        redis_client=w.client,
        **kwargs,
    )


def counts(w):
    with w.engine.connect() as conn:
        return [conn.scalar(select(func.count()).select_from(t)) for t in (outbox, daily_bars)]


def wire_charges(w):
    c = mairui_egress_limits.c
    with w.engine.connect() as conn:
        rows = conn.execute(select(c.scope, c.http_attempts, c.quota_units))
        return {row.scope: (row.http_attempts, row.quota_units) for row in rows}


def assert_two_paced_history_calls(w):
    rate = min(w.rates.shared_per_minute, w.rates.history_per_minute, w.rates.tier_per_minute.free)
    assert len(w.calls) == 2
    assert w.calls[1][1] - w.calls[0][1] >= 60 / rate
    assert wire_charges(w) == {"provider": (2, 2), "history": (2, 2), f"licence:{LICENCE}": (2, 2)}


def test_gapfill_deduplicates_and_uses_existing_consumer(world):
    w = world
    w.observations.append(w.observations[0])
    while polling(w):
        assert len(w.calls) <= 2
    assert counts(w) == [2, 2]
    assert sorted(p for p, _ in w.calls) == sorted(fetcher.history_path(c) for c in CODES[:2])
    assert_two_paced_history_calls(w)
    with w.engine.connect() as conn:
        rows = conn.execute(
            select(outbox.c.status, outbox.c.batch_kind, pipeline_runs.c.stats).join_from(
                outbox, pipeline_runs
            )
        ).all()
        assert all((r.status, r.batch_kind) == ("done", "backfill") for r in rows)
        assert sum(r.stats["reserved"] for r in rows) == sum(r.stats["settled"] for r in rows) == 2
    assert polling(w) == 0 and counts(w) == [2, 2] and len(w.calls) == 2


@pytest.mark.parametrize("legacy", ["intact", "changed_list", "partial_ledger", "unbounded"])
def test_old_completed_list_holds_only_its_proven_members(world, legacy):
    w = world
    w.observations = [(OWNER, DAY, code) for code in CODES[:2]]
    with w.engine.begin() as conn:
        assert enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1,
            batch_kind="backfill", codes=None if legacy == "unbounded" else CODES[:1],
            now=NOW, grant_reader=lambda _: w.grant,
        ) == 1
        prior = conn.execute(select(outbox)).mappings().one()
        stats = dict(conn.scalar(select(pipeline_runs.c.stats)))
        stats.update(codes=1, missing=1)
        if legacy == "changed_list":
            stats["codes_filter"] = CODES[1:2]
        if legacy == "partial_ledger":
            stats["reserved"] = 1
        conn.execute(update(pipeline_runs).values(stats=stats, status="partial", finished_at=NOW))
        conn.execute(update(outbox).values(status="done", attempted_at=NOW, finished_at=NOW))

    for _ in range(3):
        polling(w)
    expected = [CODES[1]] if legacy == "intact" else []
    assert [path for path, _ in w.calls] == [fetcher.history_path(code) for code in expected]
    with w.engine.connect() as conn:
        assert list(conn.scalars(select(daily_bars.c.code))) == expected
        assert conn.scalar(select(pipeline_runs.c.stats).where(
            pipeline_runs.c.id == prior["pipeline_run_id"],
        )) == stats
    assert counts(w) == [1 + len(expected), len(expected)]


def test_gapfill_pause_sends_zero(world):
    w = world
    w.client.set(w.key, "1")
    assert polling(w) == 0
    assert counts(w) == [0, 0] and w.calls == []


def seed_pending(w, *, day=DAY, window=1, codes=CODES[:1]):
    with w.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                trade_date=day,
                user_id=OWNER,
                window_trading_days=window,
                batch_kind="backfill",
                codes=codes,
                now=NOW,
                auto_cap=5 if window == 1 else None,
                grant_reader=lambda _: w.grant,
            )
            == 1
        )


def test_pending_paused_intent_is_never_sent(world):
    w = world
    seed_pending(w)
    w.client.set(w.key, "1")
    assert polling(w) == 0
    assert counts(w) == [1, 0] and w.calls == []


def test_claimed_se1_cell_never_replays_pending(world):
    w = world
    seed_pending(w)
    w.booked.update(CODES[:1])
    w.observations = [(OWNER, DAY, CODES[0])]
    polling(w)
    assert w.calls == [] and counts(w) == [1, 0]


def scan_result(w):
    from app.ingest.daily_bars_gapfill import enqueue_gaps

    return enqueue_gaps(
        w.engine,
        sources(w),
        grant_reader=lambda _: w.grant,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
    )


def schedule_only(w):
    return scan_result(w).enqueued


@pytest.mark.parametrize("gate", ["stop", "shared", "listed", "routine", "licence", "routine_db"])
def test_gates_apply_to_scheduled_and_preexisting_intents(world, gate):
    w = world
    if gate == "routine_db":
        with w.engine.begin() as conn:
            enqueue(
                conn,
                trade_date=NOW.date(),
                user_id=OWNER,
                grant_reader=lambda _: w.grant,
                now=NOW,
            )
            conn.execute(update(outbox).values(status="halted"))
    seed_pending(w)
    if gate in {"stop", "shared", "listed", "routine"}:
        names = {
            "stop": "STOP",
            "shared": "shared-halt",
            "listed": "listed-halt",
            "routine": fetcher.ROUTINE_HALT.name,
        }
        (w.root / names[gate]).touch()
    elif gate == "licence":
        with w.engine.begin() as conn:
            conn.execute(
                update(user_data_licences)
                .where(user_data_licences.c.id == LICENCE)
                .values(paused_until=NOW + dt.timedelta(minutes=10))
            )
    before = counts(w)
    assert schedule_only(w) == polling(w) == 0
    assert w.calls == [] and counts(w) == before


def test_open_day_window_and_overlapping_scan_are_idempotent(world):
    from concurrent.futures import ThreadPoolExecutor

    w = world
    for stamp in (
        NOW.replace(hour=18, minute=59),
        NOW.replace(hour=22, minute=45),
        NOW + dt.timedelta(days=1),
    ):
        w.stamp = stamp
        assert schedule_only(w) == 0
    w.stamp = NOW
    with ThreadPoolExecutor(2) as pool:
        counts_created = list(pool.map(lambda _: schedule_only(w), range(2)))
    assert sum(counts_created) == 2
    assert schedule_only(w) == 0 and counts(w) == [2, 0] and w.calls == []


def test_existing_routine_intent_reserves_its_day(world):
    w = world
    with w.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                trade_date=DAY,
                user_id=OWNER,
                grant_reader=lambda _: w.grant,
                now=NOW,
            )
            == 1
        )
    assert schedule_only(w) == 0
    assert counts(w) == [1, 0] and w.calls == []


def test_unknown_prior_se1_evidence_and_missing_inputs_fail_closed(world):
    w = world
    w.booked = None
    assert schedule_only(w) == 0
    seed_pending(w)
    assert polling(w, with_inputs=False) == 0
    assert counts(w) == [1, 0] and w.calls == []


def test_n1_withdraws_cell_while_pending(world):
    w = world
    seed_pending(w)
    w.observations.clear()
    assert polling(w) == 1
    assert counts(w) == [1, 0] and w.calls == []


@pytest.mark.parametrize("boundary", ["pacing_wait", "after_page_reservation"])
def test_pause_between_admission_and_wire_leaves_no_charge(world, redis_url, monkeypatch, boundary):
    w = world
    w.observations = [(OWNER, DAY, CODES[0])]
    assert schedule_only(w) == 1
    deadline_clock = NOW

    def pause_during_pacing(seconds):
        nonlocal deadline_clock
        assert seconds > 0
        w.client.set(w.key, "1")
        deadline_clock += dt.timedelta(seconds=seconds)

    with monkeypatch.context() as patch:
        if boundary == "pacing_wait":
            # A fresh shared limiter admits immediately. Seed a real per-licence wait.
            with w.engine.begin() as conn:
                conn.execute(insert(mairui_egress_limits).values(
                    scope=f"licence:{LICENCE}", finished_at=deadline_clock))
            monkeypatch.setattr(egress.pacing, "_clock", lambda _: deadline_clock)
            patch.setattr(egress, "time", SimpleNamespace(
                monotonic=time.monotonic, sleep=pause_during_pacing))
        else:
            # Pause only after the consumer's before_send has committed its reservation.
            get = egress.mairui_get

            def pause_after_reserve(*, before_send, **kwargs):
                def reserve_then_pause():
                    before_send()
                    w.client.set(w.key, "1")

                return get(before_send=reserve_then_pause, **kwargs)

            patch.setattr(egress, "mairui_get", pause_after_reserve)
            patch.setattr(egress, "get_settings", lambda: SimpleNamespace(
                redis_url=redis_url, health_check_timeout_s=1, ingest_paused_key=w.key))
        processed = polling(w)
    assert w.client.exists(w.key) == 1
    assert w.calls == []
    assert wire_charges(w) == {
        "provider": (0, 0), "history": (0, 0), f"licence:{LICENCE}": (0, 0),
    }
    with w.engine.connect() as conn:
        row = conn.execute(
            select(outbox.c.status, outbox.c.attempted_at, pipeline_runs.c.stats).join_from(
                outbox, pipeline_runs
            )
        ).one()
        assert (row.status, row.attempted_at is None, row.stats["reserved"], row.stats["settled"]) == (
            "pending", True, 0, 0,
        )
    assert processed == 0
    w.client.delete(w.key)
    deadline_clock += dt.timedelta(minutes=1)
    assert polling(w) == 1 and len(w.calls) == 1 and counts(w) == [1, 1]
    assert wire_charges(w) == {
        "provider": (1, 1), "history": (1, 1), f"licence:{LICENCE}": (1, 1),
    }


def test_five_existing_nonfinal_cells_are_never_queued(world):
    w = world
    early_days = [dt.date(2026, 11, number) for number in range(9, 14)]
    early = [(OWNER, day, code) for day, code in zip(early_days, CODES, strict=True)]
    missing, final = CODES[:2]
    bar = insert(daily_bars).values(
        adj_type="none",
        source="mairui",
        source_licence_id=LICENCE,
        is_suspended=False,
        open=8,
        high=8,
        low=8,
        close=8,
        pre_close=8,
        volume=0,
        amount=0,
    )
    early_rows = [
        (code, day, dt.datetime.combine(day, dt.time(15, 6), BEIJING)) for _, day, code in early
    ]
    with w.engine.begin() as conn:
        # The base calendar already contains the last of the five early days.
        conn.execute(
            insert(trading_calendar), [{"date": day, "is_open": True} for day in early_days[:-1]]
        )
        conn.execute(
            bar,
            [
                {"code": code, "trade_date": day, "fetched_at": stamp}
                for code, day, stamp in early_rows
            ],
        )
    w.observations = [*early, (OWNER, DAY, missing), (OWNER, DAY, final)]
    w.states = {obs: ("undetermined", "daily_row_unreadable") for obs in early}
    w.booked.clear()
    result = scan_result(w)
    assert (result.early_not_final, result.enqueued) == (5, 2)
    assert counts(w) == [2, 5] and w.calls == []

    # Another writer fills one queued cell exactly at finality, before dispatch.
    with w.engine.begin() as conn:
        conn.execute(
            bar.values(
                code=final,
                trade_date=DAY,
                fetched_at=dt.datetime.combine(DAY, dt.time(17, 10), BEIJING),
            )
        )
    assert polling(w) == 1 and polling(w) == 1
    assert counts(w) == [2, 7]
    assert [path for path, _ in w.calls] == [fetcher.history_path(missing)]
    again = scan_result(w)
    assert (again.early_not_final, again.enqueued, polling(w)) == (5, 0, 0)
    with w.engine.connect() as conn:
        assert set(conn.scalars(select(outbox.c.trade_date))) == {DAY}
        preserved = conn.execute(
            select(daily_bars.c.code, daily_bars.c.trade_date, daily_bars.c.fetched_at).where(
                daily_bars.c.trade_date.in_(early_days)
            )
        ).all()
        assert set(preserved) == set(early_rows)


def test_original_reservation_before_outbox_and_changed_licence(world):
    w = world
    w.planned = set(CODES[:2])
    assert schedule_only(w) == 0 and w.calls == []
    w.planned.clear()
    w.licence = uuid.UUID(int=8100)
    assert schedule_only(w) == 0 and w.calls == []


def test_only_explicit_missing_cells_may_request(world):
    w = world
    w.states = {
        w.observations[0]: ("undetermined", "daily_row_unreadable"),
        w.observations[1]: ("missing", "unverified"),
    }
    assert schedule_only(w) == 0 and w.calls == []


def test_budget_frozen_across_repeated_polls_and_verified_before_dispatch(world):
    w = world
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).values(per_minute_limit_override=1))
    assert schedule_only(w) == 1 and schedule_only(w) == 0
    with w.engine.begin() as conn:
        stats = conn.scalar(select(pipeline_runs.c.stats))
        assert stats["auto_cap"] == 1 and len(stats["auto_scope"]) == 64
        conn.execute(update(pipeline_runs).values(stats={**stats, "auto_scope": "invalid"}))
    assert polling(w) == 0 and counts(w) == [1, 0] and w.calls == []


def test_missing_entire_middle_day_and_latest_day_one_cell(world):
    w = world
    w.booked.clear()
    w.observations = [(OWNER, DAY, code) for code in CODES[:2]] + [(OWNER, NOW.date(), CODES[0])]
    for _ in range(3):
        assert polling(w) == 1
    assert polling(w) == 0 and counts(w) == [3, 3] and len(w.calls) == 3
    with w.engine.connect() as conn:
        assert sorted(conn.scalars(select(daily_bars.c.trade_date))) == [
            DAY,
            DAY,
            NOW.date(),
        ]



def test_outstanding_window_one_skips_pending_later_batch(world):
    from app.ingest.daily_bars_gapfill import DailyGap

    w = world
    w.booked, w.planned = set(), set()
    seed_pending(w, day=NOW.date(), window=1)
    with w.engine.connect() as conn:
        cell = DailyGap(OWNER, DAY, CODES[0], LICENCE)
        assert sources(w).outstanding(conn, cell, None, NOW) is True


def test_outstanding_full_window_skips_pending_later_batch(world):
    from app.ingest.daily_bars_gapfill import DailyGap

    w = world
    w.booked, w.planned = set(), set()
    with w.engine.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": dt.date(2026, 11, n), "is_open": True} for n in (17, 18, 19)
        ])
    seed_pending(w, day=NOW.date(), window=3, codes=CODES[:1])
    with w.engine.connect() as conn:
        cell = DailyGap(OWNER, DAY, CODES[0], LICENCE)
        assert sources(w).outstanding(conn, cell, None, NOW) is True


def test_outstanding_short_window_falls_back_to_codes(world):
    from app.ingest.daily_bars_gapfill import DailyGap

    w = world
    w.booked, w.planned = set(), set()
    seed_pending(w, day=NOW.date(), window=3, codes=CODES[:1])
    with w.engine.connect() as conn:
        first = DailyGap(OWNER, DAY, CODES[0], LICENCE)
        other = DailyGap(OWNER, DAY, CODES[1], LICENCE)
        assert sources(w).outstanding(conn, first, None, NOW) is False
        assert sources(w).outstanding(conn, other, None, NOW) is True

def test_after_send_failure_charges_once_and_does_not_replay(world):
    w = world
    w.observations = w.observations[:1]
    w.response_status = 503
    polling(w)
    assert counts(w) == [1, 0] and len(w.calls) == 1
    with w.engine.connect() as conn:
        assert conn.scalar(select(pipeline_runs.c.stats))["reserved"] == 1
    assert polling(w) == 0 and len(w.calls) == 1


def test_uncertain_attempt_without_page_proof_never_replays(world):
    w = world
    seed_pending(w)
    with w.engine.begin() as conn:
        conn.execute(update(outbox).values(status="running", attempted_at=NOW))
    assert schedule_only(w) == 0
    polling(w)
    with w.engine.connect() as conn:
        row = conn.execute(select(outbox.c.status, outbox.c.error_code)).one()
        assert row == ("halted", "daily_bars_uncertain_attempt_no_retry")
    assert counts(w) == [1, 0] and w.calls == []


def test_planned_listed_tail_remains_with_original_chain(world):
    w = world
    with w.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                user_id=OWNER,
                trade_date=DAY,
                window_trading_days=1,
                batch_kind="backfill",
                universe="listed_sh_sz",
                now=NOW,
                grant_reader=lambda _: w.grant,
            )
            == 1
        )
        stats = conn.scalar(select(pipeline_runs.c.stats))
        pages = [[code, DAY.isoformat(), DAY.isoformat()] for code in CODES[:2]]
        conn.execute(update(outbox).values(status="done", attempted_at=NOW))
        conn.execute(
            update(pipeline_runs).values(
                stats={**stats, "plan": pages, "reserved": 1, "settled": 1}
            )
        )
    assert schedule_only(w) == 0 and counts(w) == [1, 0] and w.calls == []


def test_unavailable_budget_still_counts_early_cells(world, monkeypatch):
    w = world
    w.states[w.observations[0]] = ("early_not_final", "daily_row_unreadable")
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", None)
    result = scan_result(w)
    assert result.early_not_final == 1 and result.enqueued == 0
    assert counts(w) == [0, 0] and w.calls == []


def test_se1_original_assignment_and_durable_receipt_keep_its_page(world):
    from app.cli.daily_bars_se1 import RESPONSE_META, SENT
    from app.ingest.daily_bars_gapfill import OriginalRequests

    w = world
    day = NOW.date()
    w.observations = [(OWNER, day, code) for code in CODES[:2]]
    marker = w.root / SENT
    meta = w.root / RESPONSE_META
    w.requested = OriginalRequests(lambda owner: None, day, (OWNER, CODES[0]), marker, w.root, "a" * 64, LICENCE)
    with w.engine.connect() as conn:
        assert w.requested(conn, OWNER, day) == {CODES[0]}  # assigned, not yet sent
    marker.write_bytes(b"attempt reserved\n")
    assert schedule_only(w) == 0 and w.calls == []
    meta.write_text(json.dumps({"code": CODES[0], "trade_date": day.isoformat(),
                                "sha256": "a" * 64, "fetched_at": NOW.isoformat(),
                                "user_id": str(OWNER), "source_licence_id": str(LICENCE)}))
    assert polling(w) == 1 and polling(w) == 0
    assert [path for path, _ in w.calls] == [fetcher.history_path(CODES[1])]
    meta.write_text(json.dumps({"code": CODES[3], "trade_date": day.isoformat()}))
    with w.engine.connect() as conn:
        assert w.requested(conn, OWNER, day) is None


def test_http_success_with_no_target_rows_has_one_receipt_no_readable_day(world):
    from app.ingest.daily_bars_plan import ready_for_window

    w = world
    w.empty_response = True
    w.observations = w.observations[:1]
    polling(w)
    with w.engine.connect() as conn:
        readable = ready_for_window(conn, CODES[0], LICENCE, (DAY,), now=NOW, user_id=OWNER)
    assert (
        len(w.observations),
        counts(w)[0],
        len(w.calls),
        w.receipts,
        counts(w)[1],
        readable,
    ) == (1, 1, 1, [200], 0, False)
    assert polling(w) == 0 and len(w.calls) == 1


def test_two_pages_report_independent_batch_counts_and_zero_repeat(world):
    from app.ingest.daily_bars_plan import ready_for_window

    w = world
    w.observations = w.observations[:2]
    targets = [CODES[0], CODES[1]]

    def readable():
        with w.engine.connect() as conn:
            return sum(
                ready_for_window(conn, code, LICENCE, (DAY,), now=NOW, user_id=OWNER)
                for code in targets
            )

    assert readable() == 0
    assert polling(w) == 1 and polling(w) == 1
    intents, rows = counts(w)
    assert (len(targets), intents, len(w.calls), len(w.receipts), rows, readable()) == (
        2,
        2,
        2,
        2,
        2,
        2,
    )
    with w.engine.connect() as conn:
        missing, _, _ = sources(w).classify(conn, NOW)
    assert not missing and scan_result(w).enqueued == 0
    assert polling(w) == 0 and (counts(w), len(w.calls), len(w.receipts), readable()) == (
        [intents, rows],
        2,
        2,
        2,
    )


@pytest.mark.parametrize(
    "kind", ["missing", "no_balance", "stale", "zero", "bounded", "no_permission"]
)
def test_no_assumption_of_daily_balance_from_frequency(world, kind, caplog):
    from app.ingest.daily_bars_gapfill import QuotaEvidence

    w = world
    day = NOW.date() if kind != "stale" else DAY
    remaining = {"zero": 0, "bounded": 1, "no_permission": 3}.get(kind)
    w.quota = (
        None
        if kind == "missing"
        else QuotaEvidence(
            day, LICENCE, "daily_remaining", "fictional source", kind != "no_permission", remaining
        )
    )
    result = scan_result(w)
    if kind == "bounded":
        assert result.enqueued == 1 and result.quota_unknown == 0
        assert polling(w) == 1 and len(w.calls) == 1
    else:
        assert result.enqueued == 0 and result.quota_unknown == (0 if kind == "zero" else 3)
        with caplog.at_level("INFO", logger=consumer.__name__):
            assert polling(w) == 0 and w.calls == []
        if kind != "zero":
            assert "enqueued=0 early_not_final=0 quota_unknown=3" in caplog.text


def test_shared_outbox_one_intent_can_send_two_pages(world):
    from app.ingest.daily_bars_plan import ready_for_window

    w = world
    w.observations = []
    with w.engine.begin() as conn:
        created = enqueue(
            conn,
            user_id=OWNER,
            trade_date=DAY,
            window_trading_days=1,
            batch_kind="backfill",
            codes=CODES[:2],
            now=NOW,
            grant_reader=lambda _: w.grant,
        )
    assert polling(w) == 1
    with w.engine.connect() as conn:
        readable = sum(
            ready_for_window(conn, code, LICENCE, (DAY,), now=NOW, user_id=OWNER)
            for code in CODES[:2]
        )
    assert (2, created, len(w.calls), len(w.receipts), counts(w)[1], readable) == (2, 1, 2, 2, 2, 2)
    assert_two_paced_history_calls(w)


@pytest.mark.parametrize("hard_stop", [False, True])
def test_routine_records_only_same_response_target_evidence(world, monkeypatch, hard_stop):
    w = world
    w.stamp = NOW.replace(hour=17, minute=9)
    day = w.stamp.date()
    base = {"t": str(day), "sf": 0, "o": 8, "h": 8, "l": 8, "c": 8, "v": 1, "a": 8}
    replies = dict(zip(CODES, [
        (200, []),
        (200, [{**base, "t": str(day - dt.timedelta(days=1))}]),
        (200, [{**base, "sf": "unrecognized"}]),
        (200, [base]),
        (500 if hard_stop else 503, {"message": "数据不存在（合成响应细节）"}),
    ], strict=True))

    def wire(path, secret, query, *, decimal):
        code = path.split("/")[3]
        w.calls.append(code)
        return replies[code]

    monkeypatch.setattr(egress, "mairui_get", partial(egress.mairui_get, transport=wire))
    with w.engine.begin() as conn:
        assert enqueue(conn, trade_date=day, user_id=OWNER, window_trading_days=None,
                       now=w.stamp, grant_reader=lambda _: w.grant) == 1
    assert polling(w, with_inputs=False) == 1
    assert w.calls == CODES
    from app.ingest.daily_bars_routine import ITEMS

    def scoped(conn, owner, licence):
        return conn.execute(ITEMS.where(outbox.c.user_id == owner,
                                        outbox.c.source_licence_id == licence)).mappings().all()

    with w.engine.connect() as conn:
        assert scoped(conn, OWNER, uuid.uuid4()) == []
        assert scoped(conn, uuid.uuid4(), LICENCE) == []
        row, = scoped(conn, OWNER, LICENCE)
        stats = row["stats"]
        assert stats["reserved"] == stats["settled"] == len(w.calls)
        expected = dict(zip(CODES, [
            "empty_response", "target_date_missing", "daily_bars_sf_unknown",
            "daily_early_final_unverified", "data_missing",
        ], strict=True))
        if hard_stop:
            assert row["status"] == "halted"
            assert conn.scalar(select(func.count()).select_from(daily_bars)) == 0
            expected[CODES[3]] = "daily_bars_upstream_halted"  # Its write rolled back.
            expected[CODES[4]] = "daily_bars_server_error"
        else:
            assert (stats["inserted"], stats["missing"]) == (1, 4)
        assert stats["target_results"] == [
            {"code": code, "trade_date": str(day), "missing_reason": reason}
            for code, reason in expected.items()
        ]
        assert "合成响应细节" not in json.dumps(stats, ensure_ascii=False)
    assert polling(w, with_inputs=False) == 0
    assert w.calls == CODES


def test_generic_results_keep_unknown_private_and_read_legacy(world):
    from app.marketdata import daily_bars as daily
    from app.marketdata.daily_snapshot import daily_bars_ready

    calls = []

    class PartialSource:
        name = "fake"

        def fetch(self, codes, start, end, adjust):
            calls.append((tuple(codes), start, end, adjust))
            # No proof of a completely decoded page. The opaque issue must never escape.
            return daily.DailyBarsResult(gaps=(
                daily.BarGap(CODES[1], DAY, "no_source", "private-upstream-description"),
            ))

    with world.engine.begin() as conn:
        assert daily.fetch_and_record(conn, PartialSource(), trade_date=DAY, user_id=OWNER,
                                      window_trading_days=None, fetched_at=NOW) == 0
        run = conn.execute(select(pipeline_runs)).one()
        assert run.stats["target_results"] == [
            {"code": code, "trade_date": str(DAY), "missing_reason": "unknown"}
            for code in CODES
        ]
        assert "private-upstream-description" not in str(run.stats)
        expected = daily_bars_ready(conn, OWNER, DAY)
        assert expected == (True, tuple(f"daily_bars_missing:{code}" for code in CODES))
        assert daily_bars_ready(conn, uuid.uuid4(), DAY) == (False, ())
        legacy = dict(run.stats)
        del legacy["target_results"]
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run.id).values(stats=legacy))
        assert daily_bars_ready(conn, OWNER, DAY) == expected
    assert calls == [(tuple(CODES), DAY, DAY, "none")]


@pytest.mark.parametrize("outside_row,expected", [
    ({"t": "2026-11-15", "sf": 0, "o": -1}, "unknown"),
    ({"t": "2026-11-15", "sf": 1}, "target_date_missing"),
    ({"t": "2026-11-16", "sf": "unspecified"}, "daily_bars_sf_unknown"),
    (None, "empty_response"),
])
def test_generic_fetch_preserves_parsed_response_evidence(world, outside_row, expected):
    from app.marketdata import daily_bars as daily

    calls = []

    class HistorySource:
        name = "fake"

        def fetch(self, codes, start, end, adjust):
            calls.append(tuple(codes))
            body = [] if outside_row is None else [outside_row]
            return fetcher.parse_history(CODES[0], start, end, body)

    with world.engine.begin() as conn:
        conn.execute(watchlist_items.delete().where(watchlist_items.c.security_code != CODES[0]))
        assert daily.fetch_and_record(conn, HistorySource(), trade_date=DAY, user_id=OWNER,
                                      window_trading_days=None, fetched_at=NOW) == 0
        stats = conn.execute(select(pipeline_runs.c.stats)).scalar_one()
        assert stats["target_results"] == [
            {"code": CODES[0], "trade_date": str(DAY), "missing_reason": expected},
        ]
    assert calls == [(CODES[0],)]


def approved_scope(w, codes=CODES, dates=(DAY,)):
    from app.ingest.daily_bars_gapfill_production import ApprovedScope

    return ApprovedScope(OWNER, LICENCE, "fictional-version", w.stamp, frozenset(dates),
                         frozenset(codes), frozenset(dates))


def originals(w):
    from app.ingest.daily_bars_gapfill import OriginalRequests

    return OriginalRequests(lambda owner: set(), w.stamp.date(), (OWNER, CODES[-1]),
                            w.root / "sent", w.root, se1_licence=LICENCE)


def prove_owner_and_listing(conn):
    before = dt.datetime(2026, 1, 1, tzinfo=BEIJING)
    conn.execute(update(users).where(users.c.id == OWNER).values(created_at=before, reviewed_at=before))
    conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE).values(
        created_at=before, status_changed_at=before))
    conn.execute(update(watchlist_items).values(added_at=before))
    conn.execute(update(securities).values(list_date=before.date(), delist_date=dt.date(2027, 1, 1)))


def test_production_providers_are_readable_and_fail_closed(world):
    from types import SimpleNamespace

    from app.ingest.daily_bars_gapfill import DailyGap
    from app.ingest.daily_bars_gapfill_production import (
        build_gapfill_inputs,
        quota_evidence,
        requested_codes,
        scan_n1,
        startup_self_check,
    )

    w = world
    with w.engine.begin() as conn:
        conn.execute(update(users).where(users.c.id == OWNER).values(
            created_at=w.stamp - dt.timedelta(days=1), reviewed_at=None))
    with w.engine.connect() as conn:
        observations = scan_n1(conn, w.stamp, scopes=lambda *_: [approved_scope(w)])
        assert observations
        assert {obs.cell.owner for obs in observations} == {OWNER}
        assert requested_codes(conn, OWNER, DAY, None, originals=originals(w)) == set()
        evidence = quota_evidence(conn, DailyGap(OWNER, DAY, CODES[0], LICENCE), w.stamp)
        assert evidence is None
    settings = SimpleNamespace(
        daily_bars_gapfill_enabled=False,
        daily_bars_source="mairui",
        ingest_paused_key=w.key,
    )
    assert build_gapfill_inputs(settings=settings, redis_client=w.client) is None
    assert startup_self_check(settings) is None
    settings.daily_bars_gapfill_enabled = True
    inputs = build_gapfill_inputs(settings=settings, redis_client=w.client)
    assert inputs is not None and callable(inputs.scan) and callable(inputs.quota)
    assert startup_self_check(settings) is None
    settings.daily_bars_source = "off"
    assert startup_self_check(settings) == "daily_bars_gapfill_source_invalid"


def test_gapfill_scan_unknown_sends_zero(world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import enqueue_gaps

    w = world
    inputs = replace(sources(w), scan=lambda conn, now: None)
    result = enqueue_gaps(
        w.engine, inputs, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    )
    assert result.enqueued == 0 and counts(w) == [0, 0] and w.calls == []


@pytest.mark.parametrize("reader_fails", [False, True])
def test_gapfill_quota_unknown_sends_zero(world, reader_fails):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import enqueue_gaps

    w = world
    def quota(conn, cell, now):
        if reader_fails:
            conn.exec_driver_sql("SELECT 1 / 0")

    inputs = replace(sources(w), quota=quota)
    result = enqueue_gaps(
        w.engine, inputs, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    )
    assert result.enqueued == 0 and counts(w) == [0, 0] and w.calls == []
    assert result.quota_unknown > 0 and not result.scan_failed


def test_resume_skips_auto_gapfill_successor(world):
    w = world
    seed_pending(w)
    with w.engine.begin() as conn:
        conn.execute(update(outbox).values(status="failed", error_code="daily_bars_resume_pending"))
    before = counts(w)
    assert consumer._resume(
        w.engine, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    ) is False
    assert counts(w) == before and w.calls == []


def test_production_requested_includes_manual_outbox_scope(world):
    from app.ingest.daily_bars_gapfill_production import requested_codes

    w = world
    with w.engine.begin() as conn:
        assert enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1,
            batch_kind="backfill", codes=[CODES[0]], now=NOW,
            grant_reader=lambda _: w.grant,
        ) == 1
    with w.engine.connect() as conn:
        assert requested_codes(conn, OWNER, DAY, None, originals=originals(w)) == {CODES[0]}


def test_production_requested_unknown_se1_fails_closed(world):
    from app.ingest.daily_bars_gapfill_production import requested_codes

    w = world
    (w.root / "sent").write_bytes(b"attempt reserved\n")
    with w.engine.connect() as conn:
        assert requested_codes(conn, OWNER, w.stamp.date(), None, originals=originals(w)) is None


def test_production_quota_free_or_unknown_returns_none_and_never_sends(world):
    from types import SimpleNamespace

    from app.ingest.daily_bars_gapfill import DailyGap, enqueue_gaps
    from app.ingest.daily_bars_gapfill_production import (
        build_gapfill_inputs,
        quota_evidence,
    )

    w = world
    with w.engine.begin() as conn:
        conn.execute(update(users).where(users.c.id == OWNER).values(
            created_at=w.stamp - dt.timedelta(days=1), reviewed_at=None))
    with w.engine.connect() as conn:
        assert quota_evidence(conn, DailyGap(OWNER, DAY, CODES[0], LICENCE), w.stamp) is None
    settings = SimpleNamespace(
        daily_bars_gapfill_enabled=True,
        daily_bars_source="mairui",
        ingest_paused_key=w.key,
    )
    inputs = build_gapfill_inputs(settings=settings, redis_client=w.client)
    assert inputs is not None
    result = enqueue_gaps(
        w.engine, inputs, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    )
    assert result.enqueued == 0 and counts(w) == [0, 0] and w.calls == []


def test_production_scan_requires_readable_ohlc_and_handles_suspension(world):
    from app.ingest.daily_bars_gapfill_production import scan_n1

    w = world
    with w.engine.begin() as conn:
        prove_owner_and_listing(conn)
        conn.execute(insert(daily_bars).values(
            trade_date=DAY, source="mairui", source_licence_id=LICENCE,
            adj_type="none", fetched_at=w.stamp, is_suspended=False,
            open=None, high=None, low=None, close=None, volume=1, amount=1,
        ), [{"code": CODES[0]}])
        conn.execute(insert(daily_bars).values(
            trade_date=DAY, source="mairui", source_licence_id=LICENCE,
            adj_type="none", fetched_at=w.stamp, is_suspended=False,
            open=8, high=8, low=8, close=8, volume=1, amount=1,
        ), [{"code": CODES[1]}])
        conn.execute(insert(daily_bars).values(
            trade_date=DAY, source="mairui", source_licence_id=LICENCE,
            adj_type="none", fetched_at=w.stamp, is_suspended=True,
            open=8, high=8, low=8, close=8, volume=0, amount=0,
        ), [{"code": CODES[2]}])
        conn.execute(insert(daily_bars).values(
            trade_date=dt.date(2026, 11, 13), source="mairui",
            source_licence_id=LICENCE, adj_type="none", fetched_at=w.stamp,
            is_suspended=False, open=8, high=8, low=8, close=8, volume=1, amount=1,
        ), [{"code": CODES[2]}])
        assert enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1,
            batch_kind="backfill", codes=[CODES[2]], now=w.stamp,
            grant_reader=lambda _: w.grant,
        ) == 1
        run = conn.scalar(select(outbox.c.pipeline_run_id))
        conn.execute(update(outbox).values(
            status="done", attempted_at=w.stamp, finished_at=w.stamp))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run).values(
            status="ok",
            stats={"user_id": str(OWNER), "window_trading_days": 1,
                   "plan": [[CODES[2], DAY.isoformat(), DAY.isoformat()]],
                   "reserved": 1, "settled": 1, "inserted": 1},
        ))
    with w.engine.connect() as conn:
        observations = scan_n1(conn, w.stamp, scopes=lambda *_: [approved_scope(w)])
    by_code = {obs.cell.code: obs for obs in observations if obs.cell.day == DAY}
    assert by_code[CODES[0]].status == "unreadable"
    assert by_code[CODES[1]].status == "complete"
    assert by_code[CODES[2]].status == "suspended_verified"

    # A later visible, same-licence trade contradicts the settled suspension.
    from app.db.tables.market import minute_bars
    with w.engine.begin() as conn:
        conn.execute(insert(minute_bars).values(
            code=CODES[2], ts=dt.datetime.combine(DAY, dt.time(10), BEIJING),
            source="mairui", source_licence_id=LICENCE, volume=1, fetched_at=w.stamp,
        ))
        result = scan_n1(conn, w.stamp, scopes=lambda *_: [approved_scope(w)])
        assert next(o for o in result if o.cell.code == CODES[2]).reason == "suspension_trade_conflict"


@pytest.fixture
def gapfill_world(request):
    if not os.environ.get("AIA_TEST_REDIS_URL"):
        pytest.skip("未提供隔离 Redis 测试地址")
    return request.getfixturevalue("world")


class SnapshotSourceConstraintPending(Exception):
    """隔离库的日线来源约束仍不接受快照。"""


@pytest.mark.xfail(strict=True, raises=SnapshotSourceConstraintPending,
                   reason="待 P0-B 0059 迁移合入：mairui_snapshot 来源值 CHECK 不放行")
@pytest.mark.parametrize("formal_arrives", [False, True], ids=["仍为快照", "派发前正式行已到"])
def test_snapshot_gap_through_consumer(pg_world, formal_arrives):
    from dataclasses import replace
    from unittest.mock import Mock

    from app.ingest.daily_bars_gapfill import DailyGap, QuotaEvidence, enqueue_gaps
    from app.ingest.daily_bars_gapfill_production import build_gapfill_inputs
    from sqlalchemy.exc import IntegrityError

    w = pg_world
    code = CODES[0]
    scope = approved_scope(w, [code])
    cell = DailyGap(OWNER, DAY, code, LICENCE, scope.version)
    settings = SimpleNamespace(daily_bars_source="mairui", daily_bars_gapfill_enabled=True,
                               ingest_paused_key=w.key)
    inputs = build_gapfill_inputs(settings=settings, redis_client=Mock(exists=lambda _: False),
                                  scopes=lambda *_: [scope], originals=originals(w))
    proof = QuotaEvidence(NOW.date(), LICENCE, "daily_remaining", "虚构历史权益", True, 2)
    quota_inputs = replace(inputs, quota=lambda *_: proof)
    with w.engine.begin() as conn:
        prove_owner_and_listing(conn)
        # 仅在隔离测试库构造虚构库存，覆盖时也只更新同一物理键。
        try:
            conn.execute(insert(daily_bars).values(
                code=code, trade_date=DAY, adj_type="none", source="mairui_snapshot",
                source_licence_id=LICENCE, fetched_at=NOW, is_suspended=False,
                open=8, high=8, low=8, close=8, volume=1, amount=8,
            ))
        except IntegrityError as exc:
            if (isinstance(exc.orig, psycopg.errors.CheckViolation)
                    and exc.orig.diag.constraint_name == "ck_daily_bars_source_allowed"):
                raise SnapshotSourceConstraintPending from exc
            raise
        obs, = inputs.scan(conn, NOW)
        assert (obs.cell, obs.status, obs.reason) == (cell, "missing", "snapshot_fallback")
        assert inputs.classify(conn, NOW) == ({cell}, set(), 0)
        assert inputs.outstanding(conn, cell, None, NOW) is True

    options = {"grant_reader": lambda _: w.grant, "clock": lambda: NOW,
               "stop": w.root / "stop", "halt": w.root / "halt"}
    result = enqueue_gaps(w.engine, inputs, **options)
    assert (result.quota_unknown, result.enqueued) == (1, 0)
    assert enqueue_gaps(w.engine, quota_inputs, **options).enqueued == 1
    assert enqueue_gaps(w.engine, quota_inputs, **options).enqueued == 0
    with w.engine.begin() as conn:
        intent_id = conn.execute(select(outbox.c.id)).scalar_one()
        assert quota_inputs.outstanding(conn, cell, None, NOW) is False
        assert quota_inputs.needed(conn, cell, intent_id, NOW) is True
        if formal_arrives:
            conn.execute(update(daily_bars).where(
                daily_bars.c.code == code, daily_bars.c.trade_date == DAY,
                daily_bars.c.adj_type == "none", daily_bars.c.source == "mairui_snapshot",
                daily_bars.c.source_licence_id == LICENCE,
            ).values(source="mairui"))
            assert quota_inputs.needed(conn, cell, intent_id, NOW) is False
    w.empty_response = True
    transport = fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: "")
    assert consumer.process(w.engine, intent_id, transport=transport, gapfill=quota_inputs,
                            **options) == "done"
    assert [path for path, _ in w.calls] == ([] if formal_arrives else [fetcher.history_path(code)])
    assert counts(w) == [1, 1]


def test_frozen_denominator_and_target_membership(gapfill_world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill_production import scan_n1

    w = gapfill_world
    # The approved snapshot holds 999993 after a later buy. 999994 was sold before freeze.
    scope = replace(approved_scope(w, CODES[:4]), frozen_holdings=frozenset([CODES[2]]))
    with w.engine.begin() as conn:
        prove_owner_and_listing(conn)
        conn.execute(update(securities).where(securities.c.code == CODES[0]).values(
            list_date=DAY + dt.timedelta(days=1)))
        conn.execute(update(securities).where(securities.c.code == CODES[1]).values(delist_date=DAY))
        conn.execute(update(watchlist_items).where(watchlist_items.c.security_code.in_(CODES[2:4]))
                     .values(removed_at=scope.frozen_at))
        def by_code(card):
            return {obs.cell.code: obs for obs in scan_n1(conn, NOW, scopes=lambda *_: [card])}
        result = by_code(scope)
        assert [result[c].status for c in CODES[:4]] == ["excluded", "excluded", "missing", "excluded"]
        assert result[CODES[2]].target_member is True  # still watched on DAY, later bought
        conn.execute(update(watchlist_items).where(watchlist_items.c.security_code == CODES[2])
                     .values(added_at=NOW - dt.timedelta(hours=1)))
        restricted = by_code(replace(scope, historical_cutoff=dt.time(17, 10)))
        assert restricted[CODES[2]].status == "undetermined"  # no visible holding snapshot on DAY
        conn.execute(update(securities).where(securities.c.code == CODES[0]).values(list_date=DAY))
        assert by_code(scope)[CODES[0]].status == "missing"
        conn.execute(update(securities).where(securities.c.code == CODES[1]).values(
            delist_date=DAY + dt.timedelta(days=1), listing_status="delisted"))
        assert by_code(scope)[CODES[1]].status == "missing"
        conn.execute(update(securities).where(securities.c.code == CODES[1]).values(list_date=None))
        assert by_code(scope)[CODES[1]].status == "undetermined"
        conn.execute(update(securities).where(securities.c.code == CODES[1]).values(exchange="SZ"))
        assert by_code(scope)[CODES[1]].status == "excluded"


def test_explicit_dates_owner_and_calendar(gapfill_world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill_production import scan_n1

    w = gapfill_world
    scope = approved_scope(w, CODES[:1], (DAY, NOW.date()))
    with w.engine.begin() as conn:
        prove_owner_and_listing(conn)
        def scan(card=scope):
            return {obs.cell.day: obs.status for obs in scan_n1(conn, NOW, scopes=lambda *_: [card])}
        assert scan() == {DAY: "undetermined", NOW.date(): "undetermined"}
        for n in range(1, (NOW.date() - DAY).days):
            conn.execute(insert(trading_calendar).values(date=DAY + dt.timedelta(days=n), is_open=False))
        assert scan() == {DAY: "missing", NOW.date(): "missing"}
        conn.execute(update(trading_calendar).where(trading_calendar.c.date == NOW.date()).values(is_open=False))
        assert scan() == {DAY: "missing", NOW.date(): "excluded"}
        conn.execute(update(users).where(users.c.id == OWNER).values(reviewed_at=None))
        assert scan()[DAY] == "undetermined"
        conn.execute(update(users).where(users.c.id == OWNER).values(reviewed_at=NOW))
        assert scan()[DAY] == "excluded"
        prove_owner_and_listing(conn)
        assert scan(replace(scope, binding_days=frozenset()))[DAY] == "undetermined"
        other = uuid.uuid4()
        conn.execute(insert(users).values(id=other, username="fictional_other", role="user",
                                         status="approved", password_hash="unused"))
        conn.execute(update(user_data_licences).values(user_id=other))
        assert scan()[DAY] == "excluded"


def test_n1_formal_six_fields_and_receipt_clock(gapfill_world, monkeypatch):
    from app.ingest.daily_bars_gapfill_production import scan_n1
    from app.marketdata import owned_daily_read
    from app.marketdata.bars_read import BarsQuery

    w = gapfill_world
    code = CODES[0]
    def stamp(t):
        return dt.datetime.combine(DAY, dt.time.fromisoformat(t), BEIJING)
    query = BarsQuery("d", "none", DAY, DAY, None, 1)
    scope = approved_scope(w, [code])
    from dataclasses import replace
    scope = replace(scope, frozen_at=stamp("10:00"))
    def observation(as_of):
        with w.engine.connect() as conn:
            return scan_n1(conn, as_of, scopes=lambda *_: [scope])[0]
    def formal(as_of):
        monkeypatch.setattr(owned_daily_read, "_now", lambda: as_of)
        return owned_daily_read.OwnedDailyBarsReader(w.engine).read(OWNER, code, query)
    with w.engine.begin() as conn:
        prove_owner_and_listing(conn)
    assert [observation(stamp(t)).status for t in ("14:59", "16:00", "17:10")] == [
        "undetermined", "undetermined", "missing"
    ]
    with w.engine.begin() as conn:
        # 虚构夹具，仅写独立测试库。
        conn.execute(insert(daily_bars).values(code=code, trade_date=DAY, adj_type="none",
                     source="mairui", source_licence_id=LICENCE, fetched_at=stamp("17:10"),
                     is_suspended=False, open=8, high=8, low=8, close=8, volume=1, amount=8))
    for arrival, query_time, status in [
        ("14:59:59", "18:00", "unreadable"), ("15:00", "18:00", "early_not_final"),
        ("17:09:59", "17:10", "early_not_final"), ("17:10", "17:10", "complete"),
        ("17:10:01", "17:10", "missing"), ("17:10:01", "17:10:01", "complete"),
    ]:
        with w.engine.begin() as conn:
            conn.execute(update(daily_bars).values(fetched_at=stamp(arrival)))
        assert observation(stamp(query_time)).status == status
        assert any(item["is_final"] for item in formal(stamp(query_time))["items"]) == (status == "complete")
    for field in ("volume", "amount", "close"):
        with w.engine.begin() as conn:
            conn.execute(update(daily_bars).values(**{field: None}))
        assert observation(NOW).reason == "missing_" + field
        page = formal(NOW)
        assert page["items"] == [] and page["gaps"][0]["key"] == f"bars.{DAY}"
        with w.engine.begin() as conn:
            conn.execute(update(daily_bars).values(**{field: 8}))
    # Without the shared §11.4 projection a later completed batch cannot prove a revision.
    with w.engine.begin() as conn:
        conn.execute(update(daily_bars).values(fetched_at=stamp("15:00")))
    assert [observation(stamp(t)).reason for t in ("17:09", "17:10", "22:00")] == [
        "final_evidence_unverified"
    ] * 3
    assert formal(stamp("22:00"))["items"][0]["is_final"] is False


@pytest.mark.parametrize("state", ["pending", "resume", "licence_restored", "uncertain"])
def test_production_requested_reentry_and_two_rounds(gapfill_world, state):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import QuotaEvidence
    from app.ingest.daily_bars_gapfill_production import build_gapfill_inputs

    w = gapfill_world
    scope = approved_scope(w, CODES[:1])
    settings = SimpleNamespace(daily_bars_source="mairui", daily_bars_gapfill_enabled=True,
                               ingest_paused_key=w.key)
    readers = []
    def scopes(conn, now, owner):
        readers.append(owner)
        if owner is None:
            assert conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
            assert conn.exec_driver_sql("SHOW transaction_isolation").scalar_one() == "repeatable read"
        return [scope]
    inputs = build_gapfill_inputs(settings=settings, redis_client=w.client, scopes=scopes,
                                  originals=originals(w))
    inputs = replace(inputs, quota=lambda *_: QuotaEvidence(
        NOW.date(), LICENCE, "daily_remaining", "fictional entitlement", True, 2))
    with w.engine.begin() as conn:
        prove_owner_and_listing(conn)
        assert enqueue(conn, trade_date=DAY, user_id=OWNER, codes=CODES[:1], batch_kind="backfill",
                       window_trading_days=1, auto_cap=2, auto_version=scope.version,
                       now=NOW, grant_reader=lambda _: w.grant)
        if state != "pending":
            error = "data_licence_unavailable" if state == "licence_restored" else consumer.RESUME_PENDING
            conn.execute(update(outbox).values(status="failed", error_code=error,
                         attempted_at=NOW if state == "uncertain" else None))
        original = conn.scalar(select(outbox.c.id))
    for _ in range(2):
        consumer.tick(w.engine, clock=lambda: NOW, stop=w.root / "STOP", halt=w.root / "halt",
                      transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
                      grant_reader=lambda _: w.grant, gapfill=inputs, yield_history=True)
    assert readers.count(None) == 2
    expected = int(state != "uncertain")
    assert len(w.calls) == expected
    assert counts(w) == [1, expected]
    with w.engine.connect() as conn:
        assert conn.scalar(select(outbox.c.id)) == original
        assert conn.scalar(select(pipeline_runs.c.stats)).get("reserved", 0) == expected
    if expected:
        assert OWNER in readers
        assert wire_charges(w)["history"] == (1, 1)


def test_original_assignments_and_separate_attempt_paths(gapfill_world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import OriginalRequests
    from app.ingest.daily_bars_gapfill_production import requested_codes
    from app.marketdata import daily_bars_recovery as recovery

    w = gapfill_world
    receipts = w.root / "receipts"
    ledger = w.root / "canonical" / "sent"
    ledger.parent.mkdir()
    assignment = OriginalRequests(lambda owner: {CODES[1]} if owner == OWNER else set(),
                                 DAY, (OWNER, CODES[0]), ledger, receipts, "a" * 64, LICENCE)
    other = uuid.uuid4()
    with w.engine.connect() as conn:
        def requested(owner, day, original=assignment):
            return requested_codes(conn, owner, day, None, originals=original)
        assert requested(OWNER, recovery.DAY) == {CODES[1]}  # 原单尚未入队
        assert requested(OWNER, DAY) is None  # 收据目录不可核
        receipts.mkdir()
        assert requested(OWNER, DAY) == {CODES[0]}
        assert requested(other, DAY) == set()
        ledger.write_bytes(b"attempt reserved\n")
        assert requested(OWNER, DAY) is None
        (receipts / "sent").write_bytes(b"attempt reserved\n")
        meta = {"code": CODES[0], "trade_date": DAY.isoformat(), "sha256": "a" * 64, "fetched_at": NOW.isoformat()}
        path = receipts / "response-meta.json"
        path.write_text(json.dumps({**meta, "user_id": str(other)}))
        assert requested(OWNER, DAY) is None
        path.write_text(json.dumps(meta))
        assert requested(OWNER, DAY) is None  # 同一行情回包摘要不能证明收据归属。
        path.write_text(json.dumps({**meta, "user_id": str(OWNER), "source_licence_id": str(LICENCE)}))
        assert requested(OWNER, DAY) == {CODES[0]}
        assert requested(other, DAY) == set()
        assert requested(OWNER, DAY, replace(assignment, se1_response_sha256=None)) is None


def test_snapshot_deadline_releases_before_egress(gapfill_world, monkeypatch):
    from contextlib import contextmanager
    from dataclasses import replace

    from app.ingest import daily_bars_gapfill as gaps

    w = gapfill_world
    progress = {"time": 0, "lease": 0}
    monkeypatch.setattr(gaps, "monotonic", lambda: progress["time"])
    def slow(conn, now):
        assert conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
        progress["time"] += 6
        return sources(w).scan(conn, now)
    @contextmanager
    def lease(engine):
        progress["lease"] += 1
        yield None
    monkeypatch.setattr(gaps, "single_egress", lease)
    result = gaps.enqueue_gaps(w.engine, replace(sources(w), scan=slow),
                               grant_reader=lambda _: w.grant, clock=lambda: NOW,
                               stop=w.root / "STOP", halt=w.root / "halt")
    assert result.scan_failed and progress["lease"] == 0
    with w.engine.connect() as conn:
        assert conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "off"
    assert counts(w) == [0, 0] and not w.calls


def test_unproven_scope_is_distinct_from_approved_empty(gapfill_world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import UnverifiedRange
    from app.ingest.daily_bars_gapfill_production import scan_n1

    w = gapfill_world
    scope = approved_scope(w)
    with w.engine.connect() as conn:
        assert scan_n1(conn, NOW) == [UnverifiedRange(None, None, None)]
        assert scan_n1(conn, NOW, scopes=lambda *_: [replace(scope, codes=None)]) == [
            UnverifiedRange(OWNER, scope.version, scope.dates)
        ]
        assert scan_n1(conn, NOW, scopes=lambda *_: [replace(scope, codes=frozenset())]) == []


def test_old_licence_reserves_original_owner_cell(gapfill_world):
    from app.ingest.daily_bars_gapfill_production import requested_codes

    w = gapfill_world
    old = uuid.uuid4()
    with w.engine.begin() as conn:
        conn.execute(insert(user_data_licences).values(id=old, user_id=OWNER, status="active",
                     tier="free", seal_key_version=1, deleted_at=NOW))
        # 隔离 PG 内的虚构旧证库存。
        conn.execute(insert(daily_bars).values(code=CODES[0], trade_date=DAY, adj_type="none",
                     source="mairui", source_licence_id=old, fetched_at=NOW))
        assert requested_codes(conn, OWNER, DAY, None, originals=originals(w)) == {CODES[0]}
        assert requested_codes(conn, uuid.uuid4(), DAY, None, originals=originals(w)) == set()


def test_point_recheck_uses_original_approval_and_no_scan(gapfill_world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import DailyGap
    from app.ingest.daily_bars_gapfill_production import inspect_cell

    w = gapfill_world
    scope = approved_scope(w, CODES[:1])
    cell = DailyGap(OWNER, DAY, CODES[0], LICENCE, scope.version)
    reads = []
    def only_owner(conn, stamp, owner):
        reads.append(owner)
        return [scope]
    with w.engine.begin() as conn:
        prove_owner_and_listing(conn)
        assert inspect_cell(conn, cell, NOW, scopes=only_owner).status == "missing"
        assert inspect_cell(conn, replace(cell, version="obsolete"), NOW,
                            scopes=only_owner).status == "excluded"
        conn.execute(update(watchlist_items).values(removed_at=NOW + dt.timedelta(seconds=1)))
        assert inspect_cell(conn, cell, NOW + dt.timedelta(seconds=1),
                            scopes=only_owner).reason == "current_membership_unverified"
    assert reads == [OWNER] * 3


def automatic_item():
    from app.ingest.daily_bars_gapfill import DailyGap
    from app.marketdata.daily_bars_outbox import codes_key

    cell = DailyGap(OWNER, DAY, CODES[0], LICENCE, "fictional-version")
    return {
        "id": uuid.uuid4(), "user_id": OWNER, "source_licence_id": LICENCE,
        "run_kind": "daily_batch", "step": "daily_bars.fetch", "run_date": DAY,
        "trade_date": DAY, "batch_kind": "backfill", "batch_seq": 0,
        "window_trading_days": 1, "created_at": NOW, "attempted_at": None,
        "error_code": "data_licence_unavailable", "status": "failed",
        "idempotency_key": f"{OWNER}:{DAY}:1:backfill:0{codes_key([cell.code])}:auto_gapfill={NOW:%Y%m%d}",
        "stats": {**fetcher._empty_stats(OWNER, 1), "auto_scope": cell.scope_digest(1), "auto_gapfill": True, "auto_cap": 1,
                  "auto_version": cell.version, "codes_filter": [cell.code],
                  "user_id": str(OWNER), "window_trading_days": 1},
    }


@pytest.mark.parametrize("fault", ["wire", "http", "business", "licence", "date", "result", "none"])
def test_resume_unavailable_rejects_contradictory_pre_send(tmp_path, monkeypatch, fault):
    from unittest.mock import Mock

    item = automatic_item()
    day = DAY if fault != "date" else NOW.date()
    key = f"transport:{item['id']}:{CODES[0]}:{day}:{day}:{uuid.uuid4()}:pre_send"
    row = SimpleNamespace(
        dedup_key=key, id=uuid.uuid5(uuid.NAMESPACE_URL, key), status="dropped",
        http_status=None, mairui_code=None, finished_at=None, licence_id=LICENCE,
        endpoint_key="daily_bars.history",
    )
    if fault == "wire":
        row.status = "queued"
    elif fault == "http":
        row.http_status = 200
    elif fault == "business":
        row.mairui_code = "503"
    elif fault == "licence":
        row.licence_id = uuid.uuid4()
    elif fault == "result":
        item["stats"]["target_results"] = [{"code": CODES[0], "trade_date": str(DAY)}]
    fake = Mock()
    fake.execute.return_value = [row]
    inputs = Mock()
    inputs.held.return_value = False
    inputs.needed.return_value = True
    monkeypatch.setattr(consumer, "_intent_halted", lambda *_: False)
    monkeypatch.setattr(consumer, "_pause", lambda *_: None)
    monkeypatch.setattr(consumer, "_authorized", lambda *_: True)
    monkeypatch.setattr(consumer, "booking_covered", lambda *_: True)
    item["pipeline_run_id"] = uuid.uuid4()
    assert consumer._resume_auto(
        fake, inputs, item, lambda _: None, lambda: NOW, tmp_path / "stop", tmp_path / "halt",
    ) is (fault == "none")
    assert sum(call.args[0].is_update for call in fake.execute.call_args_list) == (
        2 if fault == "none" else 0
    )


@pytest.mark.parametrize("fault", ["flag", "owner", "licence", "date", "window", "version", "key"])
def test_auto_identity_cannot_fall_back_to_legacy(fault):
    from app.ingest.daily_bars_gapfill import DailyGap

    item = automatic_item()
    if fault == "flag":
        item["stats"].pop("auto_gapfill")
    elif fault == "key":
        item["idempotency_key"] += ":changed"
    elif fault == "version":
        item["stats"]["auto_version"] = "other"
    else:
        field, value = {
            "owner": ("user_id", uuid.uuid4()), "licence": ("source_licence_id", uuid.uuid4()),
            "date": ("run_date", NOW.date()), "window": ("window_trading_days", 2),
        }[fault]
        item[field] = value
    assert consumer._automatic(item)
    assert DailyGap.from_intent(item) is None


@pytest.mark.parametrize("inputs_present", [False, True])
def test_fetch_automatic_id_cannot_authorize_without_entitlement(tmp_path, monkeypatch, inputs_present):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from app.ingest.daily_bars_gapfill_production import quota_evidence

    monkeypatch.setattr(fetcher, "covered", lambda *_: True)
    item = automatic_item()
    grant = fetcher.DailyBarsGrant(OWNER, LICENCE, RID, NOW, NOW + dt.timedelta(hours=1), "fixture")
    fake = Mock()
    result = Mock()
    result.mappings.return_value.one_or_none.return_value = item
    fake.execute.side_effect = [result, []]
    fake.begin_nested.return_value = nullcontext()
    inputs = Mock()
    inputs.held.return_value = False
    inputs.quota.side_effect = quota_evidence
    transport = Mock()
    refused = fetcher.HistoryWindowDeferredError if inputs_present else fetcher.DailyBarsPlanError
    with pytest.raises(refused, match="daily_bars_gapfill_"):
        fetcher.fetch_mairui_daily_bars(
            fake, user_id=OWNER, trade_date=DAY, codes_filter=CODES[:1], window_trading_days=1,
            batch_kind="backfill", grant_reader=lambda: grant, clock=lambda: NOW,
            auto_intent_id=item["id"], auto_inputs=inputs if inputs_present else None,
            stop_path=tmp_path / "stop", halt_path=tmp_path / "halt", transport=transport,
        )
    transport.assert_not_called()


@pytest.mark.parametrize("status", [200, 503])
@pytest.mark.parametrize(("message", "expected"), [
    ("数据不存在", "data_missing"), ("请求过于频繁", "rate_limited"), ("未知", "unknown_response"),
])
def test_auto_503_persists_halt_and_keeps_actual_status(tmp_path, monkeypatch, status, message, expected):
    from unittest.mock import Mock

    monkeypatch.setattr(fetcher, "covered", lambda *_: True)
    monkeypatch.setattr(fetcher, "history_path", lambda _: "/fictional")
    monkeypatch.setattr("app.ingest.daily_bars_gapfill.booking_covered", lambda *_: True)
    item = automatic_item()
    fake = Mock()
    result = Mock()
    result.mappings.return_value.one_or_none.return_value = item
    fake.execute.side_effect = [result, []]
    inputs = Mock()
    inputs.held.return_value = False
    inputs.needed.return_value = True
    grant = fetcher.DailyBarsGrant(OWNER, LICENCE, RID, NOW, NOW + dt.timedelta(hours=1), "fixture")
    body = {"message": message, **({"code": 503} if status == 200 else {})}
    transport = Mock(return_value=(status, body))
    halt = tmp_path / "halt"
    record = Mock()
    fetcher.fetch_mairui_daily_bars(
        fake, user_id=OWNER, trade_date=DAY, codes_filter=CODES[:1], window_trading_days=1,
        batch_kind="backfill", grant_reader=lambda: grant, clock=lambda: NOW,
        auto_intent_id=item["id"], auto_inputs=inputs, stop_path=tmp_path / "stop", halt_path=halt,
        transport=transport, run_recorder=record,
    )
    transport.assert_called_once_with(CODES[0], DAY, DAY)
    stats = record.call_args.kwargs["stats"]
    assert halt.is_file() and "daily_bars_upstream_halted" in stats["issues"]
    assert stats["response"]["http_status"] == status
    assert stats["response"]["classification"] == expected
    assert stats["response"]["business_code"] == ("503" if status == 200 else None)


def test_se1_damaged_marker_and_linked_directory_are_unknown(tmp_path):
    from unittest.mock import Mock

    from app.ingest.daily_bars_gapfill import OriginalRequests

    receipts = tmp_path / "receipts"
    receipts.mkdir()
    marker = receipts / "sent"
    marker.write_bytes(b"")
    meta = {"code": CODES[0], "trade_date": str(DAY), "sha256": "a" * 64,
            "fetched_at": NOW.isoformat(), "user_id": str(OWNER), "source_licence_id": str(LICENCE)}
    path = receipts / "response-meta.json"
    path.write_text(json.dumps(meta))
    fake = Mock()
    fake.scalar.return_value = OWNER
    def reserved(directory):
        assignment = OriginalRequests(lambda _: set(), DAY, (OWNER, CODES[0]), directory / "sent",
                                      directory, "a" * 64, LICENCE)
        return assignment(fake, OWNER, DAY)
    assert reserved(receipts) is None
    marker.write_bytes(b"attempt reserved\n")
    assert reserved(receipts) == {CODES[0]}
    alias = tmp_path / "alias"
    alias.symlink_to(receipts, target_is_directory=True)
    assert reserved(alias) is None
    for field in ("user_id", "source_licence_id", "trade_date"):
        for wrong in ({k: v for k, v in meta.items() if k != field}, {**meta, field: "mismatch"}):
            path.write_text(json.dumps(wrong))
            assert reserved(receipts) is None


@pytest.mark.parametrize(("fields", "status", "reason"), [
    ({"volume": None}, "unreadable", "missing_volume"),
    ({"amount": None}, "unreadable", "missing_amount"),
    ({"is_suspended": True, "volume": 0}, "conflict", "suspension_trade_conflict"),
    ({"source_licence_id": uuid.UUID(int=8004)}, "undetermined", "daily_row_unreadable"),
    ({"is_suspended": None}, "unreadable", "suspension_unverified"),
    ({}, "complete", "final_original"),
])
def test_visible_cell_evidence_keeps_uncertainty(fields, status, reason, monkeypatch):
    from unittest.mock import Mock

    from app.ingest.daily_bars_gapfill import DailyGap
    from app.ingest.daily_bars_gapfill_production import _daily_evidence

    values = {
        "open": 8, "high": 8, "low": 8, "close": 8, "volume": 1, "amount": 8,
        "is_suspended": False, "fetched_at": NOW, "source_licence_id": LICENCE, "source": "mairui",
    }
    values.update(fields)
    fake = Mock()
    fake.execute.return_value.one_or_none.return_value = SimpleNamespace(_mapping=values, **values)
    monkeypatch.setattr("app.marketdata.daily_bars_gaps._minutes", lambda *_: {})
    obs = _daily_evidence(fake, DailyGap(OWNER, DAY, CODES[0], LICENCE), NOW)
    assert (obs.status, obs.reason) == (status, reason)


@pytest.mark.parametrize("state", ["early_not_final", "unreadable", "conflict", "undetermined"])
def test_registered_but_unverified_cell_stays_pending(state):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from app.ingest.daily_bars_gapfill import DailyGap, GapfillInputs, Observation

    cell = DailyGap(OWNER, DAY, CODES[0], LICENCE)
    fake = Mock()
    fake.begin_nested.return_value = nullcontext()
    inputs = GapfillInputs(Mock(), Mock(), lambda *_: Observation(cell, state, "unverified"),
                           Mock(), Mock())
    assert inputs.needed(fake, cell, uuid.uuid4(), NOW) is None
    inputs.requested.assert_not_called()


def test_auto_version_requires_automatic_outbox():
    from unittest.mock import Mock

    from app.marketdata.daily_bars_outbox import _enqueue

    fake = Mock()
    with pytest.raises(ValueError, match="auto_version"):
        _enqueue(fake, trade_date=DAY, user_id=OWNER, auto_version="fictional-version")
    fake.execute.assert_not_called()


@pytest.mark.parametrize("opened", [None, False, True])
def test_resume_booking_requires_open_billing_day(monkeypatch, opened):
    from unittest.mock import Mock

    from app.ingest import daily_bars_gapfill as gaps

    fake = Mock()
    fake.scalar.return_value = opened
    monkeypatch.setattr(gaps, "budget", lambda *_: 1)
    monkeypatch.setattr(gaps, "booked_today", lambda *_: 1)
    assert gaps.booking_covered(fake, gaps.DailyGap(OWNER, DAY, CODES[0], LICENCE),
                                Mock(), NOW) is (opened is True)


@pytest.mark.parametrize("status", [200, 503])
@pytest.mark.parametrize("message", ["数据不存在", "请求过于频繁", "未知"])
def test_automatic_503_stops_other_pages_across_polls(gapfill_world, status, message):
    from app.db.tables.ops import ingest_request_log

    w = gapfill_world
    w.response_status = status
    w.response_body = {"message": message, **({"error_code": 503} if status == 200 else {})}
    assert schedule_only(w) == 2
    polling(w)
    assert (w.root / "listed-halt").is_file()
    w.stamp += dt.timedelta(minutes=10)
    w.observations.append((OWNER, DAY, CODES[3]))
    assert polling(w) == 0
    assert counts(w) == [2, 0] and len(w.calls) == 1
    assert wire_charges(w)["history"] == (1, 1)
    with w.engine.connect() as conn:
        log = ingest_request_log.c
        wire = conn.execute(select(log.http_status, log.mairui_code, log.status).where(
            log.dedup_key.startswith("transport:"), log.http_status.is_not(None),
        )).one()
        assert tuple(wire) == (status, "503" if status == 200 else None, "failed")


def test_freeze_after_buy_and_sale_does_not_expand_historical_membership(monkeypatch):
    from dataclasses import replace
    from unittest.mock import Mock

    from app.ingest import daily_bars_gapfill_production as prod

    bought, sold = CODES[:2]
    fake = Mock()
    fake.execute.side_effect = lambda _: []
    card = prod.ApprovedScope(OWNER, LICENCE, "v1", NOW, frozenset([DAY]),
                              frozenset([bought, sold]), frozenset([DAY]),
                              frozen_holdings=frozenset([bought]))
    monkeypatch.setattr(prod, "_owner_status", lambda *_: None)
    monkeypatch.setattr(prod.gaps, "_membership", lambda *_: ({sold}, True))
    monkeypatch.setattr(prod, "_listing", lambda *_: None)
    monkeypatch.setattr(prod, "_daily_evidence",
                        lambda _, cell, now: prod.Observation(cell, "missing", "daily_bar_missing"))
    def states(scope):
        return [(v.status, v.target_member) for v in prod._observe(
            fake, scope, DAY, [bought, sold], True, NOW)]
    assert states(card) == [("missing", False), ("excluded", None)]
    assert states(replace(card, historical_cutoff=dt.time(17, 10))) == [
        ("excluded", None), ("excluded", None),
    ]


def test_open_days_refuses_broken_calendar_before_point_lookup():
    from unittest.mock import Mock

    from app.ingest.daily_bars_gapfill_production import _open_days

    fake = Mock()
    last = DAY + dt.timedelta(days=2)
    fake.scalar.return_value = 2
    assert _open_days(fake, frozenset([DAY, last]), DAY) is None
    fake.execute.assert_not_called()


@pytest.mark.parametrize(("first", "last", "history", "expected"), [
    (DAY + dt.timedelta(days=1), None, None, "excluded"),
    (DAY, None, "listed", None),
    (DAY, None, "delisting_period", None),
    (DAY, DAY, None, "excluded"),
    (DAY, DAY, "delisting_period", "undetermined"),
])
def test_target_listing_uses_delisting_day_and_visible_period(first, last, history, expected,
                                                            monkeypatch):
    from unittest.mock import Mock

    from app.ingest import daily_bars_gapfill_production as prod

    fake = Mock()
    fake.execute.return_value.one_or_none.return_value = SimpleNamespace(
        type="stock", exchange="SH", list_date=first, delist_date=last, history=history,
    )
    monkeypatch.setattr(prod, "market_of", lambda _: "SH")
    assert prod._listing(fake, prod.DailyGap(OWNER, DAY, CODES[0], LICENCE), NOW) == expected


def test_outbox_and_run_date_disagreement_reserves_both_days(gapfill_world):
    from app.ingest.daily_bars_gapfill_production import requested_codes

    w = gapfill_world
    seed_pending(w)
    other = DAY + dt.timedelta(days=1)
    with w.engine.begin() as conn:
        conn.execute(update(pipeline_runs).values(run_date=other))
        for date in (DAY, other):
            assert requested_codes(conn, OWNER, date, None, originals=originals(w)) is None
        assert requested_codes(conn, OWNER, other + dt.timedelta(days=1),
                               None, originals=originals(w)) == set()


def test_production_quota_stops_a_known_missing_cell_before_outbox(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from app.ingest import daily_bars_gapfill as gaps
    from app.ingest.daily_bars_gapfill_production import quota_evidence

    cell = gaps.DailyGap(OWNER, DAY, CODES[0], LICENCE)
    fake = Mock()
    fake.begin_nested.return_value = nullcontext()
    fake.scalar.return_value = True
    engine = Mock()
    engine.begin.return_value = nullcontext(fake)
    inputs = Mock()
    inputs.held.return_value = False
    inputs.quota.side_effect = quota_evidence
    monkeypatch.setattr(gaps, "_discover", lambda *_: ({cell}, set(), 0))
    monkeypatch.setattr(gaps, "single_egress", lambda _: nullcontext(object()))
    monkeypatch.setattr(consumer, "_halted", lambda *_: False)
    enqueue_spy = Mock()
    monkeypatch.setattr(gaps.intents, "enqueue", enqueue_spy)
    result = gaps.enqueue_gaps(engine, inputs, grant_reader=Mock(), clock=lambda: NOW,
                               stop=tmp_path / "stop", halt=tmp_path / "halt")
    assert (result.candidates, result.quota_unknown, result.enqueued) == (1, 1, 0)
    enqueue_spy.assert_not_called()
    inputs.decision.assert_not_called()


@pytest.mark.parametrize(("needed", "saved"), [
    (True, [[CODES[1], str(DAY), str(DAY)]]),
    (True, [[CODES[0], str(NOW.date()), str(NOW.date())]]),
    (True, [[CODES[0], str(DAY), str(DAY)]] * 2),
    (False, [[CODES[0], str(DAY), str(DAY)]]),
], ids=["换码", "换日", "重复页", "正式行到达后恢复旧页"])
def test_saved_automatic_plan_cannot_expand_approved_page(tmp_path, monkeypatch, needed, saved):
    from unittest.mock import Mock

    item = automatic_item()
    fake = Mock()
    selected = Mock()
    selected.mappings.return_value.one_or_none.return_value = item
    fake.execute.side_effect = [selected, []]
    inputs = Mock()
    inputs.held.return_value = False
    inputs.needed.return_value = needed
    monkeypatch.setattr(fetcher, "covered", lambda *_: True)
    monkeypatch.setattr(fetcher, "history_path", lambda _: "/fixture")
    monkeypatch.setattr("app.ingest.daily_bars_gapfill.booking_covered", lambda *_: True)
    receipt = fetcher.DailyBarsGrant(OWNER, LICENCE, RID, NOW, NOW + dt.timedelta(hours=1), "fixture")
    transport = Mock()
    with pytest.raises(fetcher.DailyBarsPlanError, match="daily_bars_gapfill_scope_changed"):
        fetcher.fetch_mairui_daily_bars(
            fake, user_id=OWNER, trade_date=DAY, codes_filter=CODES[:1], window_trading_days=1,
            batch_kind="backfill", grant_reader=lambda: receipt, clock=lambda: NOW,
            auto_intent_id=item["id"], auto_inputs=inputs, stop_path=tmp_path / "stop",
            halt_path=tmp_path / "halt", transport=transport, save_plan=lambda _: saved,
        )
    transport.assert_not_called()
