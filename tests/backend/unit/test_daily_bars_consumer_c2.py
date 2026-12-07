"""C2 consumer: disposable PG, synthetic receipts and injected transport only."""

from __future__ import annotations

import datetime as dt
import importlib
import importlib.util
import socket
import uuid
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import psycopg
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_holds as holds
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest.egress import single_egress
from app.marketdata.daily_bars import DailyBar
from app.marketdata.daily_bars_outbox import enqueue
from psycopg import sql
from redis import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, event, func, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

DAY = dt.date(2026, 11, 12)
NOW = dt.datetime(2026, 11, 12, 10, tzinfo=dt.UTC)
OWNER, LID, RID = (uuid.UUID(int=n) for n in (811, 812, 813))
CODES = ["999991.SH", "999992.SH"]
GRANT = fetcher.DailyBarsGrant(
    OWNER,
    LID,
    RID,
    NOW - dt.timedelta(hours=1),
    NOW + dt.timedelta(hours=1),
    "synthetic-consumer-receipt",
)


def implementation():
    name = "app.ingest.daily_bars_consumer"
    assert importlib.util.find_spec(name), "C2 ingest consumer missing"
    return importlib.import_module(name)


def install_halt_clear(engine):
    """Install the production function in the disposable synthetic C2 database."""
    migration = importlib.import_module("migrations.versions.0046_halt_clear_maint_entry")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        conn.execute(text("""
            DO $guards$
            BEGIN
              IF pg_catalog.to_regprocedure('app.reject_mutation()') IS NULL THEN
                CREATE FUNCTION app.reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $guard$
                BEGIN
                  RAISE EXCEPTION '%.% 只追加/不可变：禁止 %', TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP
                    USING ERRCODE = 'restrict_violation';
                END;
                $guard$;
              END IF;
              IF pg_catalog.to_regprocedure('app.reject_truncate()') IS NULL THEN
                CREATE FUNCTION app.reject_truncate() RETURNS trigger LANGUAGE plpgsql AS $guard$
                BEGIN
                  RAISE EXCEPTION '%.% 只追加/不可变：禁止 TRUNCATE', TG_TABLE_SCHEMA, TG_TABLE_NAME
                    USING ERRCODE = 'restrict_violation';
                END;
                $guard$;
              END IF;
            END
            $guards$;
        """))
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()


@pytest.fixture
def world(pg_url, monkeypatch, tmp_path):
    url = make_url(pg_url)
    assert url.host in {"127.0.0.1", "localhost", "::1", "postgres"}
    name = "c2_consume_" + uuid.uuid4().hex
    admin = psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False), autocommit=True
    )
    engine = None
    try:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
        with engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA app"))
            conn.execute(text("CREATE SCHEMA market"))
            for table in (users, pipeline_runs, outbox, holds, trading_calendar, daily_bars):
                table.create(conn)
            # Nonsecret status projection only; no credential table or ciphertext exists.
            conn.execute(
                text(
                    "CREATE TABLE app.user_data_licence_status (id uuid, user_id uuid, status text, paused_until timestamptz, expires_on date, deleted_at timestamptz)"
                )
            )
            conn.execute(
                insert(users).values(
                    id=OWNER,
                    username="synthetic_consumer",
                    display_name="synthetic",
                    role="user",
                    status="approved",
                    password_hash="unusable",
                )
            )
            conn.execute(
                text(
                    "INSERT INTO app.user_data_licence_status(id,user_id,status) VALUES (:id,:owner,'active')"
                ),
                {"id": LID, "owner": OWNER},
            )
            conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        state = SimpleNamespace(engine=engine, root=tmp_path, calls=[], grant=GRANT)
        monkeypatch.setattr(fetcher, "DAILY_BARS_BATCH_LIMIT", 5)
        monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 5)
        monkeypatch.setattr(fetcher, "daily_universe", lambda *_: CODES)

        def forbidden(*args, **kwargs):
            pytest.fail("consumer attempted real egress or credentials")

        from app.ingest import daily_lists, egress

        monkeypatch.setattr(egress, "mairui_get", forbidden)
        monkeypatch.setattr(daily_lists, "credential", forbidden)
        original_connect = socket.socket.connect

        def connect(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                assert address[0] in {"127.0.0.1", "::1"}, "external socket forbidden"
            return original_connect(sock, address)

        monkeypatch.setattr(socket.socket, "connect", connect)

        def transport(code, start, end):
            state.calls.append(code)
            assert start == end == DAY
            price = Decimal("1")
            return 200, DailyBar(
                code, DAY, "none", price, price, price, price, price, price, price, False
            )

        state.transport = transport
        yield state
    finally:
        if engine is not None:
            engine.dispose()
        assert name.startswith("c2_consume_") and len(name) == 43
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        assert (
            admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone() is None
        )
        admin.close()


def queue(world, seq=0, window=None, kind="daily"):
    with world.engine.begin() as conn:
        enqueue(
            conn,
            trade_date=DAY,
            user_id=OWNER,
            batch_seq=seq,
            batch_kind=kind,
            window_trading_days=window,
            grant_reader=lambda _: GRANT,
            now=NOW,
        )
        return conn.execute(select(outbox.c.id).where(outbox.c.batch_seq == seq)).scalar_one()


def process(world, bid, transport=None):
    return implementation().process(
        world.engine,
        bid,
        transport=transport or world.transport,
        grant_reader=lambda _: world.grant,
        clock=lambda: NOW,
        stop=world.root / "STOP",
        halt=world.root / "HALTED",
    )


def facts(world):
    with world.engine.connect() as conn:
        return (
            conn.execute(select(outbox).order_by(outbox.c.batch_seq)).all(),
            conn.execute(select(pipeline_runs).order_by(pipeline_runs.c.started_at)).all(),
            conn.scalar(select(func.count()).select_from(daily_bars)),
        )


@pytest.fixture
def close_sse_client():
    claimed = set()

    def set_if_absent(key, _value, *, nx, ex):
        assert nx and ex > 0
        if key in claimed:
            return None
        claimed.add(key)
        return True

    return SimpleNamespace(set=set_if_absent, delete=claimed.discard)


def test_consumer_finishes_original_run_and_redelivery_never_sends(world):
    bid = queue(world)
    assert process(world, bid) == "done"
    items, runs, count = facts(world)
    assert count == 2 and len(runs) == 1 and runs[0].id == items[0].pipeline_run_id
    assert runs[0].status == "ok" and runs[0].finished_at and items[0].attempted_at
    assert process(world, bid) == "noop" and world.calls == CODES


def test_mairui_rerun_idempotent_no_extra_calls(world):
    assert process(world, queue(world)) == "done"
    assert process(world, queue(world, seq=1)) == "done"
    items, runs, count = facts(world)
    assert world.calls == CODES and count == 2 and len(runs) == 2
    assert items[1].attempted_at is None and all(run.status == "ok" for run in runs)


def test_crash_after_persisted_attempt_is_not_replayed_on_next_tick(world):
    class Crash(BaseException):
        pass

    def crash(*args):
        world.calls.append("uncertain")
        raise Crash()

    bid = queue(world)
    with pytest.raises(Crash):
        process(world, bid, crash)
    items, runs, count = facts(world)
    assert items[0].attempted_at and items[0].status == "running" and count == 0
    assert process(world, bid) == "halted"
    items, runs, count = facts(world)
    assert items[0].error_code == "daily_bars_uncertain_attempt_no_retry"
    assert runs[0].status == "failed" and len(runs) == 1 and world.calls == ["uncertain"]


def test_send_observes_attempt_already_committed_from_another_connection(world):
    bid = queue(world)

    def send(*args):
        with world.engine.connect() as conn:
            assert conn.execute(
                select(outbox.c.attempted_at).where(outbox.c.id == bid)
            ).scalar_one()
        return world.transport(*args)

    assert process(world, bid, send) == "done"


def test_business_failure_rolls_back_bars_and_finishes_same_run_separately(world):
    def fail(*args):
        if world.calls:
            raise RuntimeError("synthetic body must not enter audit error")
        return world.transport(*args)

    assert process(world, queue(world), fail) == "halted"
    items, runs, count = facts(world)
    assert count == 0 and len(runs) == 1 and runs[0].status == "failed"
    assert items[0].error_code == "daily_bars_collection_failed_no_retry"
    assert "synthetic body" not in str(runs[0].error)


@pytest.mark.parametrize("signal", ["STOP", "HALTED", 103, 429])
def test_each_send_rechecks_stop_and_rate_limit_halts_without_continuation(world, signal):
    def send(*args):
        if isinstance(signal, str):
            (world.root / ("mairui-daily-bars-routine.HALTED" if signal == "HALTED" else signal)).write_text("synthetic stop", encoding="utf-8")
            return world.transport(*args)
        world.calls.append("limited")
        return signal, None

    expected = "halted" if isinstance(signal, str) else "failed"
    assert process(world, queue(world), send) == expected
    assert len(world.calls) == 1
    items, runs, count = facts(world)
    assert items[0].status == expected and runs[0].status == "failed" and count == 0
    assert (world.root / "mairui-daily-bars-routine.HALTED").exists() == isinstance(signal, str)


def test_halt_file_failure_remains_durable_across_the_next_consumer(world, monkeypatch):
    monkeypatch.setattr(fetcher, "persist_halt", lambda *_: False)
    assert process(world, queue(world), lambda *_: (503, None)) == "halted"
    assert not (world.root / "mairui-daily-bars-routine.HALTED").exists()
    bid = queue(world, seq=1)
    assert process(world, bid) == "halted" and world.calls == []
    items, _, _ = facts(world)
    assert items[1].status == "pending" and items[1].attempted_at is None


@pytest.mark.parametrize("bad", ["owner", "licence", "receipt", "digest", "expired", "held"])
def test_revalidate_exact_receipt_and_current_owner_status_before_attempt(world, bad):
    bid = queue(world)
    changes = {
        "owner": {"user_id": uuid.UUID(int=899)},
        "licence": {"licence_id": uuid.UUID(int=899)},
        "receipt": {"receipt_id": uuid.UUID(int=899)},
        "digest": {"digest": "changed"},
        "expired": {"end": NOW},
    }
    if bad == "held":
        with world.engine.begin() as conn:
            conn.execute(insert(holds).values(user_id=OWNER))
    else:
        world.grant = replace(GRANT, **changes[bad])
    assert process(world, bid) == "halted" and world.calls == []
    assert facts(world)[0][0].attempted_at is None


def test_pause_between_sends_blocks_second_attempt(world):
    def send(*args):
        result = world.transport(*args)
        with world.engine.begin() as conn:
            conn.execute(insert(holds).values(user_id=OWNER))
        return result

    assert process(world, queue(world), send) == "halted"
    assert len(world.calls) == 1


@pytest.mark.parametrize("kind", ["daily", "backfill"])
def test_list_and_both_daily_bar_batch_types_use_the_same_egress_lease(world, kind):
    bid = queue(world, kind=kind)
    with single_egress(world.engine) as lease:
        assert lease is not None
        assert process(world, bid) == "busy"
    assert facts(world)[0][0].attempted_at is None and world.calls == []


def test_unknown_multiday_page_size_fails_without_sending_or_guessing(world):
    assert process(world, queue(world, window=3)) == "failed"
    assert world.calls == [] and facts(world)[0][0].attempted_at is None


def test_zero_budgets_short_circuit_tick_before_any_resource(monkeypatch):
    module = implementation()
    monkeypatch.setattr(fetcher, "DAILY_BARS_BATCH_LIMIT", 0)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 0)
    assert module.tick(object()) == 0


def test_ready_codes_do_not_consume_http_quota(world, monkeypatch):
    assert process(world, queue(world)) == "done"
    extra = CODES + ["999993.SH", "999994.SH"]
    monkeypatch.setattr(fetcher, "daily_universe", lambda *_: extra)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BATCH_LIMIT", 2)
    assert process(world, queue(world, seq=1)) == "done"
    assert world.calls == extra and facts(world)[2] == 4


def test_wrong_pipeline_identity_is_rejected_without_mutating_that_run(world):
    bid = queue(world)
    with world.engine.begin() as conn:
        conn.execute(update(pipeline_runs).values(step="synthetic.other_task"))
    with pytest.raises(RuntimeError, match="run_identity_changed"):
        process(world, bid)
    items, runs, _ = facts(world)
    assert runs[0].status == "running" and items[0].status == "pending"
    assert world.calls == [] and items[0].attempted_at is None


@pytest.mark.parametrize("source", ["off", "fake", "mairui"])
@pytest.mark.parametrize("paused", [False, True])
def test_heartbeat_hooks_only_matching_source_with_zero_default_io(monkeypatch, source, paused):
    module = implementation()
    from app.ingest import daily_lists, runtime, verify_licence
    from app.workers import ingest as worker

    monkeypatch.setattr(fetcher, "DAILY_BARS_BATCH_LIMIT", 0)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 0)
    engine = object()
    events = []
    client = SimpleNamespace(
        set=lambda *a, **k: events.append("heartbeat"),
        exists=lambda *_: paused,
        close=lambda: events.append("closed"),
    )
    monkeypatch.setattr(worker.redis.Redis, "from_url", lambda *a, **k: client)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: SimpleNamespace(engine=engine))
    monkeypatch.setattr(runtime, "tick_ingest_core", lambda: events.append("core"))
    monkeypatch.setattr(daily_lists, "tick", lambda *a, **k: events.append("lists"))
    # T-B141: the verify consumer is hooked after the lists tick (stubbed: no Redis/DB here).
    monkeypatch.setattr(verify_licence, "tick", lambda *a, **k: events.append("verify"))
    actual_tick = module.tick

    def observed_tick(arg, **kwargs):
        assert isinstance(kwargs["transport"], fetcher.MairuiDailyBarsSource)
        assert kwargs["sse_client"] is client
        assert arg is engine
        events.append("bars")
        return actual_tick(arg, **kwargs)

    monkeypatch.setattr(module, "tick", observed_tick)
    settings = SimpleNamespace(
        redis_url="redis://synthetic.invalid",
        health_check_timeout_s=1,
        ingest_heartbeat_key="synthetic:heartbeat",
        ingest_paused_key="synthetic:paused",
        daily_bars_source=source,
        business=SimpleNamespace(ingest=SimpleNamespace(heartbeat=SimpleNamespace(ttl_s=30))),
    )
    worker.write_heartbeat(settings)
    assert events.count("bars") == int(source == "mairui" and not paused)
    assert events.count("verify") == int(not paused)
    if not paused:
        assert events.index("lists") < events.index("verify")
    assert events[-2:] == ["core", "closed"]


def test_tick_consumes_durable_pending_without_a_redis_delivery(world):
    bid = queue(world)
    module = implementation()
    assert (
        module.tick(
            world.engine,
            transport=world.transport,
            grant_reader=lambda _: GRANT,
            clock=lambda: NOW,
            stop=world.root / "STOP",
            halt=world.root / "HALTED",
        )
        == 1
    )
    assert process(world, bid) == "noop" and world.calls == CODES


@pytest.mark.parametrize("case", ["new", "unchanged", "backfill", "upstream_failure", "redis_failure"])
def test_tick_notifies_owner_only_after_a_routine_close_is_committed(
    world, monkeypatch, caplog, case, close_sse_client,
):
    module = implementation()
    client = close_sse_client
    published = []
    if case == "unchanged":
        assert process(world, queue(world)) == "done"
    bid = queue(
        world,
        seq=int(case == "unchanged"),
        window=1 if case == "backfill" else None,
        kind="backfill" if case == "backfill" else "daily",
    )

    def publish(target, owner, kind, data, at, token):
        assert target is client
        items, runs, count = facts(world)
        assert count == len(CODES) and items[-1].status == "done" and runs[-1].status == "ok"
        published.append((owner, kind, data, at, token))
        if case == "redis_failure":
            raise RedisConnectionError()

    monkeypatch.setattr(module, "publish", publish)
    options = {
        "sse_client": client,
        "transport": (lambda *args: (503, None)) if case == "upstream_failure" else world.transport,
        "grant_reader": lambda _: GRANT,
        "clock": lambda: NOW,
        "stop": world.root / "STOP",
        "halt": world.root / "HALTED",
    }
    assert module.tick(world.engine, **options) == 1
    assert module.tick(world.engine, **options) == 0
    if case in {"new", "redis_failure"}:
        assert published == [(
            OWNER,
            "data_status",
            {"dataset": "daily_bars", "data_status": "fresh", "data_as_of": f"{DAY}T18:00:00+08:00"},
            NOW,
            f"daily-close:{bid}",
        )]
        assert facts(world)[0][0].status == "done"
    else:
        assert published == []
    if case == "redis_failure":
        assert "daily_bars_close_publish_failed: ConnectionError" in caplog.text


@pytest.mark.parametrize(
    ("utc_hour", "eligible"), [(6, False), (7, False), (9, True)],
    ids=["fetched_14_beijing", "fetched_15_boundary", "fetched_after_close"],
)
def test_routine_sse_uses_same_batch_fetched_at(
    world, monkeypatch, utc_hour, eligible, close_sse_client,
):
    module = implementation()
    received = NOW.replace(hour=utc_hour)
    if eligible:
        received = received.replace(minute=25, second=7)
    clock = received
    grant = replace(GRANT, start=received - dt.timedelta(minutes=1))
    with world.engine.begin() as conn:
        assert enqueue(
            conn, trade_date=DAY, user_id=OWNER, grant_reader=lambda _: grant, now=received
        ) == 1

    @event.listens_for(world.engine, "before_cursor_execute")
    def finish_after_reception(conn, cursor, statement, parameters, context, executemany):
        nonlocal clock
        if context.isinsert and "INSERT INTO market.daily_bars" in statement:
            clock = NOW

    published = []
    monkeypatch.setattr(module, "publish", lambda *args: published.append(args[3]))
    assert module.tick(
        world.engine,
        sse_client=close_sse_client,
        transport=world.transport,
        grant_reader=lambda _: grant,
        clock=lambda: clock,
        stop=world.root / "STOP",
        halt=world.root / "HALTED",
    ) == 1
    items, runs, count = facts(world)
    with world.engine.connect() as conn:
        assert set(conn.scalars(select(daily_bars.c.fetched_at))) == {received}
    assert items[0].status == "done" and runs[0].finished_at == NOW and count == len(CODES)
    if eligible:
        beijing = dt.timezone(dt.timedelta(hours=8))
        assert published == [{
            "dataset": "daily_bars", "data_status": "fresh",
            "data_as_of": received.astimezone(beijing).isoformat(),
        }]
    else:
        assert published == []


def test_routine_sse_read_failure_does_not_fail_tick_or_change_commit(world, monkeypatch, caplog):
    module = implementation()
    queue(world)
    attempted = []
    published = []
    monkeypatch.setattr(module, "publish", lambda *args: published.append(args))

    @event.listens_for(world.engine, "before_cursor_execute")
    def fail_notification_read(conn, cursor, statement, parameters, context, executemany):
        if (
            statement.startswith("SELECT")
            and "app.pipeline_runs.stats" in statement
            and isinstance(parameters, dict)
            and "inserted" in parameters.values()
        ):
            attempted.append(True)
            raise OperationalError("fixture notification read", None, RuntimeError("synthetic"))

    assert module.tick(
        world.engine,
        sse_client=object(),
        transport=world.transport,
        grant_reader=lambda _: GRANT,
        clock=lambda: NOW,
        stop=world.root / "STOP",
        halt=world.root / "HALTED",
    ) == 1
    items, runs, count = facts(world)
    assert attempted == [True] and not published
    assert "daily_bars_close_read_failed: OperationalError" in caplog.text
    assert items[0].status == "done" and runs[0].status == "ok" and count == len(CODES)


@pytest.mark.parametrize("approval", [None, {}, {"approved_scope": "synthetic"}])
@pytest.mark.parametrize("field", ["recovery", "approval"])
def test_routine_sse_checks_committed_approval_even_if_classified_as_routine(
    world, monkeypatch, approval, field, close_sse_client,
):
    module = implementation()
    bid = queue(world)
    assert process(world, bid) == "done"
    with world.engine.begin() as conn:
        item = module.ITEMS.where(outbox.c.id == bid)
        run_id = conn.execute(item).mappings().one()["pipeline_run_id"]
        fetched_at = conn.scalar(select(func.max(daily_bars.c.fetched_at)))
        assert fetched_at is not None
        # A committed synthetic success with a routine-shaped intent isolates the notification veto.
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(
            stats=pipeline_runs.c.stats.concat(
                {field: approval, "fetched_at": fetched_at.isoformat()}
            ),
        ))
        committed = conn.execute(item).mappings().one()
        assert module.routine(conn, committed)
    published = []
    monkeypatch.setattr(module, "publish", lambda *args: published.append(args))
    module._publish_routine_close(world.engine, close_sse_client, committed, NOW)
    assert len(published) == int(approval is None)


@pytest.mark.parametrize("approval_only", [True, False], ids=["approval-only", "routine"])
def test_routine_sse_requires_a_valid_enqueue(world, monkeypatch, approval_only, close_sse_client):
    module = implementation()
    options = {
        "trade_date": DAY, "user_id": OWNER, "grant_reader": lambda _: GRANT, "now": NOW,
    }
    with world.engine.begin() as conn:
        if approval_only:
            with pytest.raises(ValueError, match="invalid recovery approval fields"):
                enqueue(conn, **options, approval={"approved_scope": "synthetic", "max_calls": 5})
        else:
            assert enqueue(conn, **options) == 1
            assert enqueue(conn, **options) == 0

    published = []
    monkeypatch.setattr(module, "publish", lambda *args: published.append(args[3]))
    assert module.tick(
        world.engine,
        sse_client=close_sse_client,
        transport=world.transport,
        grant_reader=lambda _: GRANT,
        clock=lambda: NOW,
        stop=world.root / "STOP",
        halt=world.root / "HALTED",
    ) == int(not approval_only)
    if approval_only:
        assert facts(world) == ([], [], 0)
        assert world.calls == [] and published == []
        return

    items, runs, count = facts(world)
    assert len(items) == len(runs) == 1
    assert items[0].status == "done" and count == len(CODES)
    assert [event["data_status"] for event in published] == ["fresh"]
    assert "approval" not in runs[0].stats


@pytest.mark.parametrize(
    ("next_kind", "next_window", "expected"),
    [("daily", None, "partial"), ("daily", 1, "fresh"), ("backfill", 1, "fresh")],
    ids=["routine-pending", "explicit-window", "backfill"],
)
def test_routine_close_considers_only_pending_routine_batches(
    world, monkeypatch, close_sse_client, next_kind, next_window, expected,
):
    module = implementation()
    first = queue(world)
    queue(world, seq=1, kind=next_kind, window=next_window)
    published = []
    monkeypatch.setattr(
        module, "publish", lambda *args: published.append((args[3]["data_status"], args[5])),
    )

    assert module.tick(
        world.engine, sse_client=close_sse_client, transport=world.transport,
        grant_reader=lambda _: GRANT, clock=lambda: NOW,
        stop=world.root / "STOP", halt=world.root / "HALTED",
    ) == 1

    items, runs, count = facts(world)
    assert [item.status for item in items] == ["done", "pending"]
    assert next(run.status for run in runs if run.id == items[0].pipeline_run_id) == "ok"
    assert count == len(CODES)
    assert published == [(expected, f"daily-close:{first}")]


@pytest.mark.parametrize("case", ["success", "publish-failure", "delete-failure"])
def test_daily_fresh_across_two_successful_batches(
    world, monkeypatch, close_sse_client, caplog, case,
):
    module = implementation()
    first = queue(world)
    first_token = f"daily-close:{first}"
    published = []
    deletions = []
    remove_claim = close_sse_client.delete

    def publish(_client, _owner, _kind, data, _at, token):
        if case != "success" and token == first_token:
            raise RedisConnectionError()
        published.append((data["data_status"], token))

    def delete(key):
        deletions.append(key)
        if case == "delete-failure":
            raise RedisConnectionError()
        remove_claim(key)

    monkeypatch.setattr(module, "publish", publish)
    monkeypatch.setattr(close_sse_client, "delete", delete)
    options = {
        "sse_client": close_sse_client, "transport": world.transport, "grant_reader": lambda _: GRANT,
        "clock": lambda: NOW, "stop": world.root / "STOP", "halt": world.root / "HALTED",
    }
    assert module.tick(world.engine, **options) == 1
    assert published == ([("fresh", first_token)] if case == "success" else [])

    extended = [*CODES, "999993.SH"]
    monkeypatch.setattr(fetcher, "daily_universe", lambda *_: extended)
    second = queue(world, seq=1)
    assert module.tick(world.engine, **options) == 1

    items, runs, count = facts(world)
    assert [item.status for item in items] == ["done", "done"]
    assert all(run.status == "ok" and run.stats["inserted"] > 0 for run in runs)
    assert world.calls == extended and count == len(extended)
    if case == "success":
        assert published == [("fresh", first_token)]
        assert deletions == []
    else:
        assert published == ([("fresh", f"daily-close:{second}")] if case == "publish-failure" else [])
        assert deletions == [f"p2n06:sse:{OWNER}:daily-close-fresh:{DAY}"]
        assert "daily_bars_close_publish_failed: ConnectionError" in caplog.text
        assert ("daily_bars_close_release_failed: ConnectionError" in caplog.text) == (
            case == "delete-failure"
        )


@pytest.mark.parametrize("scenario", ["realtime", "routine", "restart",
                                      "realtime_500", "routine_500"])
def test_worker_yields_committed_history_to_due_work(world, redis_url, monkeypatch, scenario):
    import json
    from itertools import pairwise
    from pathlib import Path

    import redis
    from app.config import Settings
    from app.db import engine as engine_module
    from app.db import migration_check
    from app.ingest import daily_lists, runtime, verify_licence
    from app.marketdata import realtime_collect
    from app.workers import ingest as worker
    from app.workers import runner

    consumer = implementation()
    historical_day = DAY - dt.timedelta(days=1)
    history_pages = 100 if scenario.endswith("_500") else 1
    realtime_case = scenario.startswith("realtime")
    single_page_s = 3.8 if history_pages == 100 else 10.0
    close_offset_s = 10.0
    poll_s = 1.0
    codes = [f"99999{number}.SH" for number in range(1, 6)]
    origin = dt.datetime.combine(
        DAY, dt.time(6, 57) if realtime_case else dt.time(8, 59, 50), dt.UTC,
    )
    owner, licence = uuid.uuid4(), uuid.uuid4()
    grant = replace(GRANT, user_id=owner, licence_id=licence,
                    start=origin - dt.timedelta(hours=1), end=origin + dt.timedelta(hours=1))
    elapsed = 0.0
    until = 0.0
    routine_queued = False
    requests = []
    realtime = []
    heartbeats = []
    alive = []
    day_close_events = []
    final_claims = []
    final_claim_key = f"p2n06:sse:{owner}:daily-close-fresh:{DAY}"
    rds = redis.Redis.from_url(redis_url)

    def clock():
        return origin + dt.timedelta(seconds=elapsed)

    def enqueue_for(day, now):
        listed = day == historical_day
        with world.engine.begin() as conn:
            assert enqueue(
                conn, user_id=owner, trade_date=day, now=now, grant_reader=lambda _: grant,
                batch_kind="daily" if day == DAY else "backfill",
                window_trading_days=history_pages if listed else None,
                universe="listed_sh_sz" if listed else None,
                codes=codes if listed and history_pages == 1 else None,
                call_cap={"tag": str(owner), "max_calls": 5}
                if listed and history_pages == 1 else None,
            ) == 1

    def advance(seconds):
        nonlocal elapsed, routine_queued
        elapsed = round(elapsed + seconds, 6)
        if not realtime_case and elapsed >= close_offset_s and not routine_queued:
            routine_queued = True
            enqueue_for(DAY, origin + dt.timedelta(seconds=close_offset_s))

    class Stop:
        def is_set(self):
            return elapsed >= until

        def wait(self, seconds):
            advance(seconds)

    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", history_pages * len(codes))
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": DAY - dt.timedelta(days=index), "is_open": True}
            for index in range(1, history_pages + 1)
        ])
        conn.execute(insert(users).values(
            id=owner, username="synthetic_yield", display_name="synthetic", role="user",
            status="approved", password_hash="unusable",
        ))
        conn.execute(
            text("INSERT INTO app.user_data_licence_status(id,user_id,status) "
                 "VALUES (:lid,:owner,'active')"), {"lid": licence, "owner": owner},
        )
    enqueue_for(historical_day, origin)
    monkeypatch.setattr(fetcher, "daily_universe", lambda *_: codes)
    monkeypatch.setattr(fetcher, "listed_sh_sz_history_codes", lambda *_: codes)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)
    monkeypatch.setattr(runtime, "tick_ingest_core", lambda: None)
    monkeypatch.setattr(daily_lists, "tick", lambda *a, **k: None)
    monkeypatch.setattr(verify_licence, "tick", lambda *a, **k: None)
    monkeypatch.setattr(engine_module, "engine_for", lambda *a, **k: create_engine(world.engine.url))
    monkeypatch.setattr(migration_check, "check_startup", lambda _: None)
    monkeypatch.setattr(worker, "bootstrap_ingest_core", lambda _: None)
    monkeypatch.setattr(worker._netguard, "install", lambda: None)
    monkeypatch.setattr(worker, "_last_realtime_quotes_tick", None)
    monkeypatch.setattr(runner.signal, "signal", lambda *_: None)
    monkeypatch.setattr(runner.threading, "Event", Stop)
    monkeypatch.setenv("AIA_ALIVE_DIR", str(world.root))

    settings = SimpleNamespace(
        redis_url=redis_url, health_check_timeout_s=1, daily_bars_source="mairui",
        realtime_quotes_source="mairui", database_url=SimpleNamespace(get_secret_value=lambda: ""),
        ingest_heartbeat_key=f"test:yield:{uuid.uuid4()}", ingest_paused_key="test:yield:paused",
        log_level="WARNING", app_env="test",
        business=SimpleNamespace(
            ingest=SimpleNamespace(heartbeat=SimpleNamespace(interval_s=15, ttl_s=45)),
            realtime=SimpleNamespace(intervals=SimpleNamespace(quote_interval_s=15)),
            market_rules=None,
        ),
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(runner, "get_settings", lambda: settings)
    fake_time = SimpleNamespace(monotonic=lambda: elapsed, time=lambda: clock().timestamp())
    monkeypatch.setattr(worker, "time", fake_time)
    monkeypatch.setattr(runner, "time", fake_time)
    original_heartbeat = worker.heartbeat_payload

    def heartbeat():
        heartbeats.append(elapsed)
        return original_heartbeat()

    original_write = Path.write_text

    def write(path, data, **kwargs):
        if path.name == "aia-ingest.alive":
            alive.append(elapsed)
        return original_write(path, data, **kwargs)

    def transport(code, start, end):
        assert start == end
        with single_egress(world.engine) as other:
            assert other is None, "daily fake upstream must run under the shared egress lease"
        requests.append((start, elapsed, code))
        advance(single_page_s if start != DAY else 1)
        price = Decimal(1)
        return 200, DailyBar(
            code, start, "none", price, price, price, price, price, price, price, False,
        )

    def realtime_task(_settings: Settings, *, engine):
        with single_egress(engine) as lease:
            assert lease is not None
            realtime.append(elapsed)

    def session(_conn, _settings, _now):
        state = "afternoon" if realtime_case else "closed"
        return SimpleNamespace(session=SimpleNamespace(value=state))

    original_tick = consumer.tick
    original_publish = consumer.publish
    original_set = redis.Redis.set

    def isolated_tick(engine, **kwargs):
        return original_tick(
            engine, **{**kwargs, "transport": transport}, grant_reader=lambda _: grant,
            clock=clock, stop=world.root / "STOP", halt=world.root / fetcher.HALT.name, page_days=1,
        )

    def publish(*args):
        data = args[3]
        day_close_events.append((data["data_status"], data["data_as_of"]))
        return original_publish(*args)

    def observe_set(client: redis.Redis, name: str, *args: object, **kwargs: object) -> object:
        if name == final_claim_key:
            final_claims.append(name)
        return original_set(client, name, *args, **kwargs)

    monkeypatch.setattr(worker, "heartbeat_payload", heartbeat)
    monkeypatch.setattr(Path, "write_text", write)
    monkeypatch.setattr(realtime_collect, "realtime_quotes_task", realtime_task)
    monkeypatch.setattr(realtime_collect, "_open_clock", session)
    monkeypatch.setattr(consumer, "tick", isolated_tick)
    monkeypatch.setattr(consumer, "publish", publish)
    if not realtime_case:
        monkeypatch.setattr(redis.Redis, "set", observe_set)

    def drive(end):
        nonlocal until
        until = end
        assert worker.main() == 0

    try:
        if history_pages == 100:
            drive(65 if realtime_case else 32)
            assert json.loads(rds.get(settings.ingest_heartbeat_key))["ts"] > 0
            heartbeat_gap = max(b - a for a, b in pairwise([0, *heartbeats, elapsed]))
            alive_gap = max(b - a for a, b in pairwise([0, *alive, elapsed]))
            history_requests = [(code, day) for day, _, code in requests if day != DAY]
            outboxes, runs, _ = facts(world)
            history = runs[0].stats
            print(f"{scenario}: realtime={realtime}, heartbeats max={heartbeat_gap}, "
                  f"alive max={alive_gap}, history pages sent={len(history_requests)}/500")
            if realtime_case:
                assert len(realtime) >= 4
                assert max(b - a for a, b in pairwise(realtime)) <= 15
            else:
                first = min(offset for day, offset, _ in requests if day == DAY)
                print(f"{scenario}: close lag={first - close_offset_s}s, "
                      f"bound={single_page_s + poll_s}s")
                assert close_offset_s <= first <= close_offset_s + single_page_s + poll_s
                assert (day_close_events, final_claims) == (
                    [("partial", f"{DAY}T17:00:07+08:00")], [],
                )
            assert heartbeat_gap < 45 and alive_gap < 45
            assert outboxes[0].status == "pending" and len(history["plan"]) == 500
            assert 1 < history["reserved"] == history["settled"] == history["inserted"] < 500
            assert len(history_requests) == len(set(history_requests)) == history["reserved"]
            return

        if scenario == "realtime":
            drive(45)
        elif scenario == "routine":
            drive(30)
        else:
            drive(10)
            outboxes, runs, count = facts(world)
            assert (outboxes[0].status, runs[0].stats["settled"], count) == ("pending", 1, 1)
            # Fresh engine in the next product loop. Start with the durable checkpoint only.
            monkeypatch.setattr(worker, "_last_realtime_quotes_tick", None)
            drive(30)

        assert json.loads(rds.get(settings.ingest_heartbeat_key))["ts"] > 0
        print(f"{scenario}: requests={requests}, realtime={realtime}, hb={heartbeats}, alive={alive}")
        if scenario == "realtime":
            assert realtime[:3] == [0, 15, 30]
            outboxes, runs, count = facts(world)
            assert outboxes[0].status == "pending" and runs[0].stats["settled"] == count == 3
            drive(95)
        else:
            first = min(offset for day, offset, _ in requests if day == DAY)
            assert close_offset_s <= first <= close_offset_s + single_page_s + poll_s
            assert (day_close_events, final_claims) == (
                [("partial", f"{DAY}T17:00:05+08:00")], [],
            )
            close_gaps = [max((b - a for a, b in pairwise(timeline)), default=0)
                          for timeline in (heartbeats, alive)]
            assert max(close_gaps) < 45
            print(f"{scenario}: close lag={first - close_offset_s}s, max hb/alive gaps={close_gaps}")
            # Resume outside the existing 17:00–17:45 protected window.
            advance(2700 - elapsed + 10)
            heartbeats.clear()
            alive.clear()
            drive(elapsed + 65)

        history_requests = [code for day, _, code in requests if day == historical_day]
        assert history_requests == codes
        outboxes, runs, _ = facts(world)
        assert outboxes[0].status == "done"
        assert runs[0].stats["reserved"] == runs[0].stats["settled"] == runs[0].stats["inserted"] == 5
        assert len(runs[0].stats["plan"]) == 5
        assert not (world.root / fetcher.HALT.name).exists()
        gaps = [max(b - a for a, b in pairwise(timeline)) for timeline in (heartbeats, alive)]
        assert max(gaps) < 45
        print(f"{scenario}: final sends={len(history_requests)}, balance=5/5, "
              f"events={day_close_events}, max hb/alive gaps={gaps}")
    finally:
        rds.delete(settings.ingest_heartbeat_key)
        rds.close()


@pytest.mark.parametrize("failure", ["uncertain", "ip_limited"])
def test_history_yield_preserves_settlement_and_stop(world, monkeypatch, failure):
    consumer = implementation()
    codes = [f"99999{number}.SH" for number in range(1, 4)]
    monkeypatch.setattr(fetcher, "daily_universe", lambda *_: codes)
    bid = queue(world, window=1, kind="backfill")
    options = {
        "grant_reader": lambda _: GRANT,
        "clock": lambda: NOW,
        "stop": world.root / "STOP",
        "halt": world.root / fetcher.HALT.name,
        "yield_history": True,
    }
    assert consumer.process(world.engine, bid, transport=world.transport, **options) == "yielded"
    outboxes, runs, count = facts(world)
    assert outboxes[0].status == "pending" and count == runs[0].stats["settled"] == 1

    class Crash(BaseException):
        pass

    def upstream(code, _start, _end):
        world.calls.append(code)
        if failure == "uncertain":
            raise Crash()
        return 429, None

    if failure == "uncertain":
        with pytest.raises(Crash):
            consumer.process(world.engine, bid, transport=upstream, **options)
    else:
        assert consumer.process(world.engine, bid, transport=upstream, **options) == "failed"

    outboxes, runs, count = facts(world)
    assert count == runs[0].stats["inserted"] == 1
    assert runs[0].stats["reserved"] == 2
    assert runs[0].stats["settled"] == (1 if failure == "uncertain" else 2)
    consumer.tick(world.engine, transport=world.transport, **options)
    assert world.calls == codes[:2]
    outboxes, runs, count = facts(world)
    assert count == 1
    if failure == "uncertain":
        assert outboxes[0].status == "halted"
        assert outboxes[0].error_code == "daily_bars_uncertain_attempt_no_retry"
        assert options["halt"].exists()
    else:
        assert outboxes[0].status == "failed"
        assert runs[0].stats["response"]["classification"] == "ip_limited"


@pytest.mark.parametrize("denial", [
    "higher_priority_pending", "shared_pause", "shared_rate_limited", "shared_limiter_unavailable",
])
def test_yield_after_provisional_reservation_keeps_the_settled_prefix(world, monkeypatch, denial):
    from app.ingest.egress import EgressDenied

    consumer = implementation()
    bid = queue(world, window=1, kind="backfill")
    deferred = False

    def bind(_source, *, preflight, before_send, **_):
        def fixture_sender(code, start, end):
            preflight()
            before_send()
            if deferred:
                raise EgressDenied(denial)
            return world.transport(code, start, end)

        return fixture_sender

    monkeypatch.setattr(fetcher.MairuiDailyBarsSource, "bind", bind)
    options = {
        "transport": fetcher.MairuiDailyBarsSource(),
        "grant_reader": lambda _: GRANT,
        "clock": lambda: NOW,
        "stop": world.root / "STOP",
        "halt": world.root / fetcher.HALT.name,
        "yield_history": True,
    }
    assert consumer.process(world.engine, bid, **options) == "yielded"
    deferred = True
    assert consumer.process(world.engine, bid, **options) == "yielded"
    items, runs, rows = facts(world)
    assert items[0].status == "pending" and items[0].error_code == consumer.SEGMENT_YIELDED
    assert runs[0].stats["reserved"] == runs[0].stats["settled"] == rows == 1
    assert len(runs[0].stats["plan"]) == 2
    assert "response" not in runs[0].stats and not options["halt"].exists()
    assert world.calls == CODES[:1]
    deferred = False
    assert consumer.process(world.engine, bid, **options) == "done"
    _, runs, rows = facts(world)
    assert runs[0].stats["reserved"] == runs[0].stats["settled"] == rows == 2
    assert world.calls == CODES
