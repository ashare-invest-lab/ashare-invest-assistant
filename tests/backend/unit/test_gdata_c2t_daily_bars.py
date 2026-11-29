"""隔离测试库与合成数据，只用假 transport，不出网。"""

import datetime as dt
import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from app.cli import daily_bars_backfill as cli
from app.db import engine as db_engine
from app.ingest import daily_bars as bars
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists, egress, runtime, verify_licence
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars_outbox import enqueue
from app.workers import ingest as worker
from app.workers import jobs

from tests.backend.unit.test_daily_bars_consumer_c2 import (
    CODES,
    DAY,
    GRANT,
    NOW,
    facts,
    process,
    world,  # noqa: F401
)
from tests.backend.unit.test_daily_bars_time_gate_c2 import Redis, at

DATE = DAY.isoformat()
RANGE = ["--start", DATE, "--end", DATE]
ROW = {"t": DATE, "o": "3", "h": "5", "l": "2", "c": "4", "pc": "3", "v": "1.23", "a": 500, "sf": 0}


@pytest.fixture
def cli_state(monkeypatch):
    engine, client = MagicMock(), Redis()
    conn = engine.connect.return_value.__enter__.return_value
    conn.execute.return_value.scalars.return_value.all.return_value = [GRANT.user_id]
    monkeypatch.setattr(jobs, "_engine", lambda _: engine)
    monkeypatch.setattr(cli, "_is_open", lambda *_: True)
    monkeypatch.setattr(cli, "daily_universe", lambda *_: CODES)
    monkeypatch.setattr(cli, "backfill_window_days", lambda *_: 5)
    return partial(cli.main, now=NOW, redis_client=client, settings=SimpleNamespace()), client


def test_cli_years_compatible(cli_state, capsys):
    run_cli, client = cli_state
    with pytest.raises(SystemExit) as exc:
        run_cli([])
    assert (
        exc.value.code == 2
        and "the following arguments are required: --years" in capsys.readouterr().err
    )
    assert run_cli(["--years", "1", "--apply"]) == 0
    (payload,) = client.queued
    assert json.loads(payload)["args"] == {
        "trade_date": DATE,
        "window_trading_days": 5,
        "batch_kind": "backfill",
    }
    assert capsys.readouterr().out.splitlines() == [
        f"trade_date={DATE}",
        "window_trading_days=5",
        "securities=2",
        "estimated_rows=10",
        "estimated_statements=1",
        "estimated_calls=2",
        "enqueued daily_bars_fetch",
    ]


def test_cli_single_day(cli_state, capsys):
    run_cli, client = cli_state
    args = RANGE + ["--codes", CODES[0]]
    assert run_cli(args) == 0 and not client.queued
    assert capsys.readouterr().out.splitlines() == [
        f"start={DATE}",
        f"end={DATE}",
        "open_days=1",
        "securities=1",
        "estimated_calls=1",
        "dry-run",
    ]
    assert run_cli([*args, "--apply"]) == 0
    (payload,) = client.queued
    job = json.loads(payload)
    assert job["task"] == "daily_bars_fetch"
    assert job["args"] == {
        "trade_date": DATE,
        "window_trading_days": 1,
        "batch_kind": "backfill",
        "codes": CODES[:1],
    }
    assert capsys.readouterr().out.endswith("enqueued daily_bars_fetch x1\n")


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (["--start", DATE, "--end", "2026-11-11"], "must be past open trading days"),
        (RANGE + ["--codes", "999991.BJ"], "--codes BJ not supported"),
        (RANGE + ["--codes", "99999.SH"], "--codes invalid"),
        (RANGE + ["--years", "1"], "cannot combine with --years/--trade-date"),
    ],
)
def test_cli_refused(cli_state, args, reason, capsys):
    run_cli, client = cli_state
    assert run_cli(args + ["--apply"]) == 1
    assert reason in capsys.readouterr().out and not client.queued


def test_range_calendar_gap_is_atomic(cli_state, monkeypatch, capsys):
    run_cli, client = cli_state
    opens = {"2026-11-10": True, "2026-11-11": False}
    monkeypatch.setattr(cli, "_is_open", lambda _, day: opens.get(day.isoformat()))
    args = ["--start", "2026-11-10", "--end", DATE, "--apply"]
    assert run_cli(args) == 1
    assert "calendar_not_covered" in capsys.readouterr().out and not client.queued
    opens[DATE] = True
    assert run_cli(args) == 0
    assert [json.loads(x)["args"]["trade_date"] for x in reversed(client.queued)] == [
        "2026-11-10",
        DATE,
    ]


@pytest.mark.parametrize("shared", [True, False])
def test_heartbeat_binds_source(monkeypatch, shared):
    engine, client, tick = Mock(), Mock(), Mock()
    settings = Mock(daily_bars_source="mairui", realtime_quotes_source="off")
    client.exists.return_value = False
    monkeypatch.setattr(worker.redis.Redis, "from_url", lambda *a, **kw: client)
    monkeypatch.setattr(db_engine, "engine_for", lambda *a, **kw: engine)
    monkeypatch.setattr(
        runtime, "get_ingest_core", lambda: SimpleNamespace(engine=engine) if shared else None
    )
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(daily_lists, "tick", Mock())
    monkeypatch.setattr(verify_licence, "tick", Mock())
    monkeypatch.setattr(consumer, "tick", tick)
    monkeypatch.setattr(consumer, "wake_delayed", Mock())
    worker.write_heartbeat(settings)
    tick.assert_called_once()
    assert tick.call_args.args == (engine,)
    assert isinstance(tick.call_args.kwargs["transport"], bars.MairuiDailyBarsSource)


@pytest.fixture
def source(tmp_path):
    loader = Mock(return_value=object())
    adapter = bars.MairuiDailyBarsSource(secret_loader=loader)
    args = {
        "engine": object(), "lease": object(), "licence_id": GRANT.licence_id,
        "user_id": GRANT.user_id, "clock": lambda: NOW, "stop": tmp_path / "STOP",
        "halt": tmp_path / "HALTED",
    }
    return adapter.bind(**args), loader, args


def test_source_route_and_units(source, monkeypatch):
    send, loader, args = source
    get = Mock(return_value=egress.EgressResult(200, [ROW], Signal.OK, []))
    monkeypatch.setattr(egress, "mairui_get", get)
    assert send("999991.BJ", DAY, DAY) == (200, None)
    with pytest.raises(bars.DailyHaltError, match="daily_bars_code_invalid"):
        send("600000.SZ", DAY, DAY)
    loader.assert_not_called()
    get.assert_not_called()
    status, result = send("600000.SH", DAY, DAY)
    loader.assert_called_once_with(args["engine"], GRANT.licence_id)
    get.assert_called_once_with(
        **args,
        core=runtime.get_ingest_core(),
        priority=Priority.P1,
        path="/hsstock/history/600000.SH/d/n/",
        secret=loader.return_value,
        query="?st=20261112&et=20261112",
    )
    (bar,) = result.bars
    assert status == 200 and bar == bars.DailyBar("600000.SH", DAY, "none", 3, 5, 2, 4, 3, 123, 500, False)


@pytest.mark.parametrize(
    ("status", "body", "signal"),
    [
        (200, {"code": 101}, Signal.OK),
        (101, [], Signal.OK),
        (103, [], Signal.OK),
        (429, [], Signal.OK),
        (503, [], Signal.OK),
        (500, [], Signal.OK),
        (200, None, Signal.OK),
        (200, {"error": "x"}, Signal.OK),
        (200, [], Signal.QUOTA),
    ],
)
def test_source_never_retries(source, monkeypatch, status, body, signal):
    get = Mock(return_value=egress.EgressResult(status, body, signal, []))
    monkeypatch.setattr(egress, "mairui_get", get)
    with pytest.raises(bars.DailyHaltError, match="daily_bars_upstream_failed_no_retry"):
        source[0]("600000.SH", DAY, DAY)
    get.assert_called_once()


def test_source_stop_blocks_http(source, monkeypatch):
    send, _, args = source
    args["stop"].touch()
    http = Mock(side_effect=lambda *_: pytest.fail("HTTP attempted"))
    monkeypatch.setattr(egress, "mairui_get", partial(egress.mairui_get, transport=http))
    with pytest.raises(egress.EgressDenied, match="halt_present"):
        send("600000.SH", DAY, DAY)
    http.assert_not_called()


@pytest.mark.parametrize(
    "bad", [None, 1.5, True, "Infinity", "NaN", "1.00000000000000000000000000001"]
)
def test_parse_rejects_entire_batch(bad):
    with pytest.raises(bars.DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history(
            "600000.SH", DAY, DAY + dt.timedelta(days=1), [ROW, dict(ROW, t="20261113", v=bad)]
        )


def test_parse_suspension_and_duplicate():
    row = {"t": DATE, "sf": "1"}
    (bar,) = bars.parse_history("600000.SH", DAY, DAY, [{"t": "20261111"}, row]).bars
    assert bar == bars.DailyBar(
        "600000.SH", DAY, "none", None, None, None, None, None, None, None, True
    )
    with pytest.raises(bars.DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history("600000.SH", DAY, DAY, [ROW, row])


def enqueue_filtered(state, codes):
    with state.engine.begin() as conn:
        return enqueue(
            conn,
            trade_date=DAY,
            user_id=GRANT.user_id,
            grant_reader=lambda _: GRANT,
            now=NOW,
            codes=codes,
            batch_kind="backfill",
            window_trading_days=1,
        )


@pytest.mark.parametrize("fail", [False, True])
def test_consumer_uses_bound_send(world, fail):  # noqa: F811
    assert enqueue_filtered(world, CODES[:1]) == 1
    (item,) = facts(world)[0]
    send = Mock(side_effect=bars.DailyHaltError("synthetic") if fail else world.transport)
    source = SimpleNamespace(bind=Mock(return_value=send))
    assert process(world, item.id, source) == ("halted" if fail else "done")
    send.assert_called_once_with(CODES[0], DAY, DAY)
    source.bind.assert_called_once()
    assert source.bind.call_args.kwargs["licence_id"] == item.source_licence_id
    assert source.bind.call_args.kwargs["user_id"] == item.user_id
    assert fail or facts(world)[1][0].stats["codes_filter"] == CODES[:1]


def test_filter_survives_delay_and_quota_continuation(world, monkeypatch):  # noqa: F811
    codes = [*CODES, "999993.SH"]
    assert enqueue_filtered(world, codes[::-1]) == 1
    assert enqueue_filtered(world, [*codes, codes[0]]) == 0
    monkeypatch.setattr(bars, "daily_universe", lambda *_: [*CODES, "999994.SH"])
    monkeypatch.setattr(bars, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 1)
    gates = {"stop": world.root / "STOP", "halt": world.root / "HALTED"}
    redis = Redis()
    consumer.wake_delayed(world.engine, redis, clock=lambda: at(17), **gates)
    (wake,) = redis.delayed
    assert json.loads(wake)["args"]["codes"] == codes
    for _ in CODES:
        assert (
            consumer.tick(
                world.engine,
                transport=world.transport,
                grant_reader=lambda _: GRANT,
                clock=lambda: NOW,
                **gates,
            )
            == 1
        )
    assert world.calls == CODES
    assert [run.stats["codes_filter"] for run in facts(world)[1]] == [codes, codes]
