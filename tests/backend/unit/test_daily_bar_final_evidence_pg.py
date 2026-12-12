"""§11: disposable PG16, synthetic daily observations, no upstream."""

# ruff: noqa: F811 - shared pytest fixtures
from __future__ import annotations

import ast
import datetime as dt
import inspect
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from app.cli import delete_user_data
from app.db.migration_check import MigrationLineageError, _require_empty_daily_final
from app.db.tables.market import daily_bar_final_evidence as evidence
from app.db.tables.market import daily_bars
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.marketdata.daily_finality import final_at, final_owned_daily_bars
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.backend.unit import test_daily_bars_consumer_c2 as consumer
from tests.backend.unit.test_financial_report_versions_protection_pg import (
    _owner,
    purge_db,  # noqa: F401
)
from tests.backend.unit.test_minute_bars_today_pg import (
    _migration_config,
    isolated_pg,  # noqa: F401
)

world = consumer.world
DAY = consumer.DAY
AT = final_at(DAY)
EARLY = AT - dt.timedelta(hours=2)
BEFORE = AT - dt.timedelta(microseconds=1)
LATER = AT + dt.timedelta(minutes=1)
CODE = "999991.SH"
BAR = DailyBar(CODE, DAY, "none", *(Decimal(2) for _ in range(7)), False)
REVISED = replace(BAR, volume=None, amount=None, high=Decimal(3))


def write(conn, bar, stamp, licence, *, source="mairui", sink=None):
    return upsert_daily_bars(
        conn,
        DailyBarsResult(bars=(bar,)),
        source=source,
        licence_id=licence,
        fetched_at=stamp,
        reconcile_sink=sink,
    )


def visible(conn, licence, at, source="mairui"):
    return final_owned_daily_bars(
        conn,
        codes=[CODE],
        start=DAY,
        end=DAY,
        as_of=at,
        licence_id=licence,
        source=source,
    )


def test_final_evidence_migration_round_trip(isolated_pg):
    engine = isolated_pg
    cfg = _migration_config(engine)
    with pytest.raises(MigrationLineageError, match="online migration transaction required"):
        _require_empty_daily_final(None)
    with engine.begin() as conn:
        write(conn, BAR, EARLY, None, source="fake")
        base = conn.execute(select(daily_bars)).one()
    for _ in range(2):
        command.downgrade(cfg, "0060")
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    text("SELECT to_regclass('market.daily_bar_final_evidence')")
                )
                is None
            )
            assert conn.execute(select(daily_bars)).one() == base
        with pytest.raises(MigrationLineageError, match="final evidence check failed"):
            with engine.begin() as conn:
                _require_empty_daily_final(conn)
        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert (
                conn.scalar(text("SELECT version_num FROM alembic_version")) == "0061"
            )
            assert conn.execute(select(daily_bars)).one() == base
            assert not conn.execute(select(evidence)).all()
    with engine.begin() as conn:
        assert write(conn, BAR, AT, None, source="fake").final_confirmed == 1
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0061"):
        command.downgrade(cfg, "0060")


def test_final_revision_visibility_and_replay(isolated_pg):
    # 会让它失败的错误实现：覆盖早到行、按原值判定重放、用原行填补修订后的空列。
    licence = uuid4()
    with isolated_pg.begin() as conn:
        assert write(conn, BAR, EARLY, licence).inserted == 1
        assert visible(conn, None, AT) == []
        assert visible(conn, licence, AT, source="fake") == []
        base = conn.execute(select(daily_bars)).one()
        assert write(conn, BAR, BEFORE, licence).unchanged == 1
        assert write(conn, REVISED, AT, uuid4()).conflicts == 1
        assert write(conn, BAR, AT, None, source="fake").unchanged == 1
        assert not conn.execute(select(evidence)).all()
        result = write(conn, REVISED, AT, licence)
        assert result.final_revised == 1 and result.unchanged == result.conflicts == 0
        assert result.issues == (f"daily_bar_final_revised:{CODE}:{DAY}",)
        assert write(conn, REVISED, LATER, licence).unchanged == 1
        assert write(conn, BAR, LATER, licence).conflicts == 1
        assert conn.execute(select(daily_bars)).one() == base
        assert not visible(conn, uuid4(), LATER)
        assert not visible(conn, licence, EARLY - dt.timedelta(seconds=1))
        (early,) = visible(conn, licence, BEFORE)
        assert not early["is_final"] and early["final_fetched_at"] is None
        assert early["high"] == BAR.high
        (final,) = visible(conn, licence, AT)
        assert final["is_final"] and final["final_via"] == "revises"
        assert final["first_seen_at"] == EARLY and final["final_fetched_at"] == AT
        assert (
            final["high"] == REVISED.high and final["volume"] is final["amount"] is None
        )
        with pytest.raises(ValueError, match="timezone-aware"):
            visible(conn, licence, AT.replace(tzinfo=None))


def test_original_final_and_evidence_rollback(isolated_pg):
    licence = uuid4()
    with isolated_pg.begin() as conn:
        assert write(conn, BAR, AT, licence).inserted == 1
        assert write(conn, REVISED, LATER, licence).conflicts == 1
        assert visible(conn, licence, AT)[0]["final_via"] == "original"
        second = replace(BAR, code="999992.SH")
        write(conn, second, EARLY, licence)
        with conn.begin_nested() as tx:
            assert write(conn, second, AT, licence).final_confirmed == 1
            tx.rollback()
        assert not conn.execute(select(evidence)).all()


@pytest.mark.parametrize("source", ["mairui", "fake"])
def test_concurrent_first_confirmation(isolated_pg, source):
    licence = uuid4() if source == "mairui" else None
    with isolated_pg.begin() as conn:
        write(conn, BAR, EARLY, licence, source=source)
    barrier = Barrier(2)

    def confirm(_):
        with isolated_pg.begin() as conn:
            barrier.wait(timeout=10)
            return write(conn, BAR, AT, licence, source=source)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(confirm, range(2)))
    assert (
        sum(r.final_confirmed for r in results)
        == sum(r.unchanged for r in results)
        == 1
    )
    with isolated_pg.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(evidence)) == 1
        assert visible(conn, licence, AT, source)[0]["final_via"] == "confirms"
        assert write(conn, REVISED, LATER, licence, source=source).conflicts == 1
        data = dict(conn.execute(select(evidence)).mappings().one())
        del data["id"]
        for change in (
            {},
            {"source": None},
            {"source_licence_id": None if licence else uuid4()},
            {"fetched_at": BEFORE, "code": "999993.SH"},
        ):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(evidence.insert().values({**data, **change}))


def test_immutable_and_role_permissions(purge_db):
    with purge_db.begin() as conn:
        owner, licence = _owner(conn)
        conn.execute(text("SET LOCAL ROLE aia_ingest"))
        write(conn, BAR, EARLY, licence)
        assert write(conn, BAR, AT, licence).final_confirmed == 1
        assert (
            conn.scalar(
                text(
                    "SELECT app.purge_row_owner('market.daily_bar_final_evidence', to_jsonb(e)) "
                    "FROM market.daily_bar_final_evidence e"
                )
            )
            == owner
        )
    for role in ("aia_api", "aia_ingest", None):
        with purge_db.begin() as conn:
            if role:
                conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
            assert conn.scalar(select(func.count()).select_from(evidence)) == 1
            for stmt in (
                evidence.update().values(relation="revises"),
                evidence.delete(),
                text("TRUNCATE market.daily_bar_final_evidence"),
            ):
                with pytest.raises(DBAPIError) as exc, conn.begin_nested():
                    conn.execute(stmt)
                assert exc.value.orig.sqlstate in {"23001", "42501"}

    with purge_db.begin() as conn:
        write(conn, replace(BAR, code="999994.SH"), EARLY, None, source="fake")
        write(conn, replace(BAR, code="999994.SH"), AT, None, source="fake")
        conn.execute(text("SET LOCAL ROLE aia_maint"))
        plan = delete_user_data.build_plan(conn, owner)
        assert not plan.unknown_triggers and not plan.blockers
        assert (
            delete_user_data.run_purge(conn, plan)[
                "delete:market.daily_bar_final_evidence"
            ]
            == 1
        )
    with purge_db.connect() as conn:
        assert conn.scalars(select(evidence.c.source)).all() == ["fake"]


def test_only_audited_tdx_replacement(isolated_pg):
    events = []
    licence = uuid4()
    with isolated_pg.begin() as conn:
        write(conn, BAR, EARLY, None, source="tdx_local")
        assert not write(conn, REVISED, AT, licence).replaced
    for commit in (False, True):
        with isolated_pg.begin() as conn:
            result = write(conn, REVISED, AT, licence, sink=events.append)
            assert result.replaced == 1
            if not commit:
                conn.rollback()
        result.reconcile_after_transaction(committed=commit)
        assert events[-1]["value"] == ("committed" if commit else "rolled_back")
        with isolated_pg.connect() as conn:
            assert conn.scalar(select(daily_bars.c.fetched_at)) == (
                AT if commit else EARLY
            )
            assert not conn.execute(select(evidence)).all()


@pytest.mark.parametrize("crossing", [True, False])
def test_consumer_real_page_times(world, crossing):
    # 会让它失败的错误实现：用末页响应时刻把第一页提前确认为终值。
    with world.engine.begin() as conn:
        evidence.create(conn)
        for code in consumer.CODES:
            bar = (
                world.transport(code, DAY, DAY)[1] if code == consumer.CODES[0] else BAR
            )
            write(conn, replace(bar, code=code), EARLY, consumer.LID)
        world.calls.clear()
    bid = consumer.queue(world)
    now = BEFORE if crossing else AT

    def send(code, start, end):
        nonlocal now
        if code == consumer.CODES[1]:
            now = LATER
        return world.transport(code, start, end)

    assert (
        consumer.implementation().process(
            world.engine,
            bid,
            transport=send,
            grant_reader=lambda _: world.grant,
            clock=lambda: now,
            stop=world.root / "STOP",
            halt=world.root / "HALTED",
        )
        == "done"
    )
    items, runs, count = consumer.facts(world)
    assert count == 2 and world.calls == consumer.CODES
    stats = runs[0].stats
    assert stats["final_confirmed"] == int(not crossing) and stats["final_revised"] == 1
    assert f"daily_bar_final_revised:{consumer.CODES[1]}:{DAY}" in stats["issues"]
    with world.engine.connect() as conn:
        rows = (
            conn.execute(select(evidence).order_by(evidence.c.fetched_at))
            .mappings()
            .all()
        )
        assert len(rows) == 1 + int(not crossing)
        if not crossing:
            assert rows[0]["fetched_at"] == AT and rows[0]["relation"] == "confirms"
        row = rows[-1]
        assert row["code"] == consumer.CODES[1] and row["fetched_at"] == LATER
        assert row["receipt_id"] == consumer.RID and row["outbox_id"] == bid
        assert row["pipeline_run_id"] == items[0].pipeline_run_id


def test_daily_bars_fetched_at_update_guard():
    module = inspect.getmodule(upsert_daily_bars)
    assert module is not None
    tree = ast.parse(inspect.getsource(module))
    writes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "values"
        and any(
            x in ast.unparse(node.func)
            for x in ("update(daily_bars)", "daily_bars.update(")
        )
        and any(kw.arg == "fetched_at" for kw in node.keywords)
    ]
    # Index projection is an independent pre-existing mode. The normal writer only has TDX.
    assert len(writes) == 2
    assert sum("TDX_LOCAL_SOURCE" in ast.unparse(node) for node in writes) == 1
    assert sum("b.source == source" in ast.unparse(node) for node in writes) == 1


def test_tdx_offline_adapter_and_first_receipt(isolated_pg):
    from app.cli.tb143_day_load import _WriterConnection

    with isolated_pg.begin() as conn:
        adapter = _WriterConnection(conn.connection.driver_connection)
        assert write(adapter, BAR, EARLY, None, source="tdx_local").inserted == 1
        assert write(adapter, BAR, AT, None, source="tdx_local").final_confirmed == 1
        assert write(adapter, BAR, LATER, None, source="tdx_local").unchanged == 1


def test_simultaneous_different_observations(isolated_pg):
    licence = uuid4()
    with isolated_pg.begin() as conn:
        write(conn, BAR, EARLY, licence)
    barrier = Barrier(2)

    def receive(bar):
        with isolated_pg.begin() as conn:
            barrier.wait(timeout=10)
            return write(conn, bar, AT, licence)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(receive, (BAR, REVISED)))
    assert sum(r.final_confirmed + r.final_revised for r in results) == 1
    assert sum(r.conflicts for r in results) == 1
    with isolated_pg.connect() as conn:
        (final,) = visible(conn, licence, AT)
        assert final["high"] == (BAR if results[0].final_confirmed else REVISED).high


def test_confirmed_gate_consistent_across_recovery_recon_and_readers(isolated_pg):
    # 会让它失败的错误实现：用原行首次时间判断已补证行，或给历史截点和异证放行。
    from app.ingest.daily_bars_plan import ready_for_window
    from app.marketdata.close_recon import _coverage
    from app.marketdata.daily_bars_recovery import bar_status
    from app.marketdata.daily_finality import effective_daily_bars
    from app.marketdata.quotes_read import _daily_closes
    from app.tracking.service import instrument

    owner, licence = uuid4(), uuid4()
    with isolated_pg.begin() as conn:
        with pytest.raises(ValueError, match="timezone-aware"):
            effective_daily_bars(conn, AT.replace(tzinfo=None))
        assert _coverage(conn, [], DAY, AT, licence) == (set(), set(), set())
        write(conn, BAR, EARLY, licence)
        original = conn.execute(select(daily_bars)).one()
        assert write(conn, BAR, AT, licence).final_confirmed == 1
        for at, ready in ((BEFORE, False), (AT, True)):
            assert ready_for_window(conn, CODE, licence, [DAY], now=at) is ready
            state = bar_status(conn, original, owner, str(licence), DAY, at)
            assert state == ("readable" if ready else "early_not_final")
            present, suspended, pending = _coverage(conn, [CODE], DAY, at, licence)
            assert not suspended and (CODE in present) is ready and (CODE in pending) != ready
            assert (CODE in _daily_closes(conn, (CODE,), licence, at)) is ready
            (bar,) = instrument(conn, CODE, DAY, at, licence)["bars"]
            assert bar["is_final"] is ready
            assert dt.datetime.fromisoformat(bar["first_seen_at"]) == EARLY
        assert not _daily_closes(conn, (CODE,), uuid4(), AT)
        assert not instrument(conn, CODE, DAY, AT, uuid4())["bars"]


@pytest.mark.parametrize("suspended", [True, False])
def test_early_suspension_requires_visible_same_licence_final(isolated_pg, monkeypatch, suspended):
    # 会让它失败的错误实现：先扣停牌再判终值，导致空占位行在无证时消除收盘缺口。
    from app.db.tables.market import trading_calendar
    from app.db.tables.realtime import pipeline_runs
    from app.marketdata import close_recon
    from app.marketdata.daily_bars_recovery import bar_status

    owner, licence = uuid4(), uuid4()
    monkeypatch.setattr(close_recon, "_approved_owners", lambda conn: [owner])
    monkeypatch.setattr(close_recon, "daily_universe", lambda *args: [CODE])
    monkeypatch.setattr(close_recon, "active_licence_id", lambda *args: licence)
    empty = DailyBar(CODE, DAY, "none", *(None for _ in range(7)), True)
    pending = (set(), set(), {CODE})
    with isolated_pg.begin() as conn:
        conn.execute(trading_calendar.insert().values(date=DAY, is_open=True))
        assert write(conn, empty, EARLY, licence).inserted == 1
        original = conn.execute(select(daily_bars)).one()
        assert write(conn, empty, BEFORE, licence).unchanged == 1
        assert write(conn, BAR, AT, uuid4()).conflicts == 1
        assert bar_status(conn, original, owner, str(licence), DAY, AT) == "suspension_unverified"

    assert close_recon.run_close_recon(isolated_pg, DAY, "17:40", AT + dt.timedelta(minutes=30)) == 1
    with isolated_pg.begin() as conn:
        first = conn.execute(select(pipeline_runs)).one()
        assert first.status == "partial"
        assert first.stats["missing"] == first.stats["early_not_final"] == [CODE]
        assert first.stats["suspended"] == [] and first.stats["present"] == 0
        received = AT if suspended else AT + dt.timedelta(hours=1)
        result = write(conn, empty if suspended else BAR, received, licence)
        assert (result.final_confirmed if suspended else result.final_revised) == 1
        before = received - dt.timedelta(microseconds=1)
        assert close_recon._coverage(conn, [CODE], DAY, before, licence) == pending
        expected = (set(), {CODE}, set()) if suspended else ({CODE}, set(), set())
        assert close_recon._coverage(conn, [CODE], DAY, received, licence) == expected
        assert close_recon._coverage(conn, [CODE], DAY, received, uuid4()) == (set(), set(), set())

    assert close_recon.run_close_recon(isolated_pg, DAY, "19:00", AT + dt.timedelta(minutes=110)) == 1
    with isolated_pg.connect() as conn:
        old, new = conn.execute(select(pipeline_runs).order_by(pipeline_runs.c.started_at)).all()
        assert old == first and new.status == "ok"
        assert new.stats["first_missing"] == [CODE] and not new.stats["missing"]
        assert new.stats["suspended"] == ([CODE] if suspended else [])
        assert new.stats["present"] == int(not suspended)


def test_tracking_instrument_source_and_clock(isolated_pg, monkeypatch):
    from app.marketdata import index_bars
    from app.tracking import service

    benchmark = "999992.SH"
    monkeypatch.setattr(service, "BENCHMARK", benchmark)
    licence = uuid4()
    stamp = index_bars.final_at(DAY)
    before = stamp - dt.timedelta(microseconds=1)
    with isolated_pg.begin() as conn:
        def seed(code, source, lid, when):
            conn.execute(daily_bars.insert().values(
                code=code, trade_date=DAY, adj_type="none", source=source, source_licence_id=lid,
                open=BAR.open, high=BAR.high, low=BAR.low, close=BAR.close, fetched_at=when,
            ))

        def bars(code, lid, cutoff=AT):
            return service.instrument(conn, code, DAY, cutoff, lid)["bars"]

        seed(benchmark, "mairui_index", licence, stamp)
        seed(CODE, "mairui", licence, stamp)
        assert not bars(benchmark, licence, before)
        assert bars(benchmark, licence, stamp)[0]["is_final"]
        assert not bars(CODE, licence)[0]["is_final"]
        assert not bars(benchmark, uuid4()) and not bars(benchmark, None)
        assert not bars(CODE, None)
        monkeypatch.setattr(service, "BENCHMARK", CODE)
        assert not bars(CODE, licence) and not bars(benchmark, licence)
        for code, source in (("999993.SH", None), ("999994.SH", "fake")):
            seed(code, source, None, AT)
            assert bars(code, None)[0]["is_final"]
            assert not bars(code, licence)
        seed("999995.SZ", None, licence, AT)
        assert not bars("999995.SZ", None)
