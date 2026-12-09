"""隔离测试库与合成数据，只用假 transport，不出网。"""

import datetime as dt
import json
from decimal import Decimal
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
from app.marketdata.daily_bars import BarGap, UpsertStats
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
UNORDERED_OHLC = [(3, 5, 2, 8), (5, 3, 3, 3), (3, 2, 5, 3), (8, 5, 2, 3)]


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
    row = dict(ROW, o=Decimal("3.10"), v=Decimal("1.23"))
    get = Mock(return_value=egress.EgressResult(200, [row], Signal.OK, []))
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
        decimal=True,
    )
    (bar,) = result.bars
    assert status == 200 and bar == bars.DailyBar(
        "600000.SH", DAY, "none", Decimal("3.10"), 5, 2, 4, 3, 123, 500, False
    )


@pytest.fixture
def http_response(monkeypatch):
    response = Mock(status=200)
    connection = Mock()
    connection.getresponse.return_value = response
    addresses = [(egress.socket.AF_INET, egress.socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    monkeypatch.setattr(egress.socket, "getaddrinfo", Mock(return_value=addresses))
    monkeypatch.setattr(egress.socket, "socket", Mock())
    monkeypatch.setattr(egress.ssl, "create_default_context", Mock())
    monkeypatch.setattr(egress.http.client, "HTTPSConnection", Mock(return_value=connection))
    monkeypatch.setattr(egress.ng, "register_resolved_ip", Mock())
    return response


def test_http_numeric_history(http_response):
    http_response.read.return_value = (
        b'[{"t":"20261112","o":3.10,"h":3.50,"l":3.00,"c":3.40,'
        b'"pc":3.05,"v":1.23,"a":500.50,"sf":0}]'
    )
    args = (bars.history_path("600000.SH"), "", bars.history_query(DAY, DAY))
    status, body = egress._https_get(*args, decimal=True)
    (bar,) = bars.parse_history("600000.SH", DAY, DAY, body).bars
    assert status == 200 and bar.volume == Decimal(123) and bar.is_suspended is False
    values = (bar.open, bar.high, bar.low, bar.close, bar.pre_close, bar.amount)
    expected = ("3.10", "3.50", "3.00", "3.40", "3.05", "500.50")
    for value, raw in zip(values, expected, strict=True):
        assert value.compare_total(Decimal(raw)) == 0
    _, legacy = egress._https_get(*args, decimal=False)
    with pytest.raises(bars.DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history("600000.SH", DAY, DAY, legacy)


def test_http_decimal_error_body_uses_legacy_types(http_response):
    http_response.read.return_value = b'{"code":103.0}'
    status, body = egress._https_get("/", "", decimal=True)
    assert type(body["code"]) is float and daily_lists.limited(status, body)


@pytest.fixture
def egress_core(monkeypatch):
    core = Mock()
    core.licences = {GRANT.licence_id: SimpleNamespace(bucket=SimpleNamespace(per_minute=5000))}
    core.next_call.side_effect = lambda _: SimpleNamespace(
        licence_id=GRANT.licence_id, item=core.submit.call_args.args[-1]
    )
    monkeypatch.setattr(egress, "_lease_is_valid", lambda *_: True)
    monkeypatch.setattr(egress, "_admit", lambda **_: (None, None, None))
    monkeypatch.setattr(egress.pacing, "pause", lambda _engine: None)
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: Mock(exists=lambda _: False))
    monkeypatch.setattr(egress.pacing, "reserve", lambda *_args, **_kwargs: egress.pacing.Slot(
        GRANT.licence_id, NOW, (),
    ))
    monkeypatch.setattr(egress.pacing, "mark_wire", lambda *_args: None)
    monkeypatch.setattr(egress.pacing, "settle", lambda *_args, **_kwargs: None)
    return core


@pytest.mark.parametrize("query", ["", "?st=20261112"])
@pytest.mark.parametrize("decimal", [False, True])
def test_mairui_get_transport_arguments(source, egress_core, query, decimal):
    _, _, args = source
    transport = Mock(return_value=(200, []))
    egress.mairui_get(
        **args, core=egress_core, priority=Priority.P1, path="/", secret="", transport=transport,
        query=query, decimal=decimal,
    )
    if decimal:
        transport.assert_called_once_with("/", "", query, decimal=True)
    elif query:
        transport.assert_called_once_with("/", "", query)
    else:
        transport.assert_called_once_with("/", "")


@pytest.mark.parametrize("automatic", [False, True], ids=["普通", "自动日线"])
@pytest.mark.parametrize(("payload", "legacy", "auto", "code"), [
    ("503: 数据不存在", Signal.OK, Signal.DATA_MISSING, "503"),
    ("503 Service Unavailable", Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ("HTTP/1.1 503 Service Unavailable", Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ("503 服务暂时不可用", Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ("503 服务器错误", Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ("503 Service Temporarily Unavailable", Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ('{"error":"错误码：503 请求过于频繁"}', Signal.CLIENT_ERROR, Signal.RATE_LIMITED, "503"),
    ('{"status":503,"message":"数据不存在"}', Signal.OK, Signal.DATA_MISSING, "503"),
    ('{"status":503,"request_id":"fixture","msg":"数据不存在"}', Signal.OK, Signal.DATA_MISSING, "503"),
    ('{"status":503,"retry_after":30,"msg":"数据不存在"}', Signal.OK, Signal.DATA_MISSING, "503"),
    ('{"status":503,"retry_after":30,"error":"upstream busy"}',
     Signal.CLIENT_ERROR, Signal.UNKNOWN_RESPONSE, "503"),
    ('{"status":503,"msg":"row lock timeout"}', Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ('{"status":503,"msg":"503 rows could not be loaded"}', Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ('{"status":503,"msg":"12 rows"}', Signal.OK, Signal.OK, None),
    ('{"status":503,"v":1,"msg":"normal"}', Signal.OK, Signal.OK, None),
    ('{"status":503,"data":[{"v":1}]}', Signal.OK, Signal.OK, None),
    ('{"status":503,"message":[{"v":1}]}', Signal.OK, Signal.OK, None),
    ('{"status":503,"data":[],"msg":"数据不存在"}', Signal.OK, Signal.DATA_MISSING, "503"),
    ('{"status":503,"msg":"503 条记录"}', Signal.OK, Signal.OK, None),
    ('{"status":503,"rows":[{"v":1}],"message":"503 条记录"}', Signal.OK, Signal.OK, None),
    ('{"status":503,"v":1,"message":"503 条记录"}', Signal.OK, Signal.OK, None),
    ('{"code":"503","data":[{"v":1}]}', Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ("503", Signal.OK, Signal.UNKNOWN_RESPONSE, "503"),
    ("15030", Signal.OK, Signal.OK, None),
    ("[503]", Signal.OK, Signal.OK, None),
    ('"503 条记录"', Signal.OK, Signal.OK, None),
    ('{"message":"503 条记录"}', Signal.OK, Signal.OK, None),
    ('{"message":"序号 1503"}', Signal.OK, Signal.OK, None),
    ('[{"v":503,"message":"503"}]', Signal.OK, Signal.OK, None),
    ('{"code":102,"message":"503 条记录"}', Signal.INVALID, Signal.INVALID, "102"),
])
def test_wrapped_503_at_mock_wire(
    source, egress_core, http_response, monkeypatch, automatic, payload, legacy, auto, code,
):
    _, _, args = source
    monkeypatch.setattr(egress, "_persist_pause", Mock())
    monkeypatch.setattr(egress, "_persist_licence_status", Mock())
    http_response.read.return_value = payload.encode()
    events = {}
    result = egress.mairui_get(
        **args, core=egress_core, priority=Priority.P1, path="/", secret="", decimal=True,
        on_transport=events.__setitem__, automatic_daily=automatic,
    )
    expected = auto if automatic else legacy
    assert (result.status, result.signal) == (200, expected)
    evidence = events["response"]
    assert (evidence["http_status"], evidence["classification"], evidence["mairui_code"]) == (
        200, expected.value, code if automatic or code == "102" else None,
    )
    if payload == "503":
        assert result.body == 503
    elif payload.startswith(("503", "HTTP/")):
        assert result.body == (payload if automatic else None)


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
    expected = daily_lists.response_signal(status, body)[0]
    if expected == Signal.OK:
        expected = signal if signal != Signal.OK else Signal.UNKNOWN_RESPONSE
    with pytest.raises(bars.ResponseStopError, match=f"daily_bars_{expected.value}"):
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
    row = dict(ROW, o="3", h="3", l="3", c="3", v=0, a=0, sf="1")
    result = bars.parse_history("600000.SH", DAY, DAY, [{"t": "20261111"}, row])
    assert result.bars == (bars.DailyBar("600000.SH", DAY, "none", 3, 3, 3, 3, 3, 0, 0, True),)
    assert result.bars[0].is_suspended is True and not result.gaps
    with pytest.raises(bars.DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history("600000.SH", DAY, DAY, [ROW, row])


def test_partial_suspension_preserves_supplied_fields():
    row = {"t": DATE, "sf": 1, "o": "", "c": None, "h": "5", "v": "1.23"}
    (bar,) = bars.parse_history("600000.SH", DAY, DAY, [row]).bars
    assert bar == bars.DailyBar(
        "600000.SH", DAY, "none", None, 5, None, None, None, 123, None, True
    )


@pytest.mark.parametrize(("field", "bad"), [
    ("o", 0), ("h", "Infinity"), ("l", -1), ("pc", "NaN"),
    ("v", "0.001"), ("v", -1), ("a", -1), ("a", True),
])
def test_suspension_rejects_invalid_source_value(field, bad):
    row = dict(ROW, t="20261113", sf=1)
    row[field] = bad
    with pytest.raises(bars.DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history("600000.SH", DAY, DAY + dt.timedelta(days=1), [ROW, row])


@pytest.mark.parametrize("o,h,l,c", UNORDERED_OHLC)
def test_suspension_preserves_unordered_ohlc(o, h, l, c):
    row = dict(ROW, sf=1, o=o, h=h, l=l, c=c)
    result = bars.parse_history("600000.SH", DAY, DAY, [row])
    (bar,) = result.bars
    assert bar.is_suspended is True and bar.volume == 123 and not result.gaps
    values = (bar.open, bar.high, bar.low, bar.close, bar.pre_close, bar.amount)
    for value, raw in zip(values, (o, h, l, c, row["pc"], row["a"]), strict=True):
        assert value.compare_total(Decimal(raw)) == 0


@pytest.mark.parametrize("o,h,l,c", UNORDERED_OHLC)
def test_trading_row_rejects_unordered_ohlc(o, h, l, c):
    row = dict(ROW, sf=0, o=o, h=h, l=l, c=c)
    with pytest.raises(bars.DailyHaltError, match="^daily_bars_payload_invalid$"):
        bars.parse_history("600000.SH", DAY, DAY, [row])


@pytest.mark.parametrize(
    ("sf", "suspended"),
    [
        (0, False), (1, True), ("0", False), ("1", True),
        (0.0, False), (1.0, True), (Decimal("0.0"), False), (Decimal("1.0"), True),
    ],
)
def test_recognized_sf_produces_bar(sf, suspended):
    result = bars.parse_history("600000.SH", DAY, DAY, [dict(ROW, sf=sf)])
    (bar,) = result.bars
    assert bar.is_suspended is suspended and not result.gaps


@pytest.mark.parametrize(
    "flag",
    [
        {}, {"sf": "x"}, {"sf": 2}, {"sf": None}, {"sf": ""}, {"sf": "true"},
        {"sf": True}, {"sf": False}, {"sf": "0.0"}, {"sf": "1.0"}, {"sf": 0.5},
        {"sf": float("nan")}, {"sf": float("inf")}, {"sf": float("-inf")},
        {"sf": Decimal("NaN")}, {"sf": Decimal("sNaN")}, {"sf": Decimal("Infinity")},
    ],
)
def test_unknown_sf_is_gap(flag):
    code = "600000.SH"
    unknown = {k: v for k, v in ROW.items() if k != "sf"} | flag
    gap = BarGap(code, DAY, "no_source", "daily_bars_sf_unknown")
    result = bars.parse_history(code, DAY, DAY, [unknown])
    assert result.bars == () and result.gaps == (gap,)
    next_day = DAY + dt.timedelta(days=1)
    mixed = bars.parse_history(code, DAY, next_day, [unknown, dict(ROW, t=next_day.isoformat())])
    (bar,) = mixed.bars
    assert bar.trade_date == next_day and bar.is_suspended is False and mixed.gaps == (gap,)
    with pytest.raises(bars.DailyHaltError, match="daily_bars_payload_invalid"):
        bars.parse_history(code, DAY, DAY, [unknown, ROW])


def test_fetch_unknown_sf_records_missing(source, monkeypatch):
    send, _, args = source
    code = "600000.SH"
    row = {k: v for k, v in ROW.items() if k != "sf"}
    get = Mock(return_value=egress.EgressResult(200, [row], Signal.OK, []))
    monkeypatch.setattr(egress, "mairui_get", get)
    monkeypatch.setattr(bars, "covered", lambda *_: True)
    monkeypatch.setattr(bars, "daily_universe", lambda *_: [code])
    record = Mock()
    upsert = Mock(side_effect=AssertionError("unknown sf reached the writer"))
    monkeypatch.setattr(bars, "upsert_daily_bars", upsert)
    written = bars.fetch_mairui_daily_bars(
        Mock(), trade_date=DAY, user_id=GRANT.user_id, transport=send, grant_reader=lambda: GRANT,
        clock=args["clock"], stop_path=args["stop"], halt_path=args["halt"], run_recorder=record,
        window_trading_days=1,
    )
    upsert.assert_not_called()
    stats = record.call_args.kwargs["stats"]
    assert written == 0 and stats["missing"] == 1
    assert stats["issues"] == [f"daily_bars_missing:{code}"] and "history_evidence" not in stats


def test_fetch_continues_after_unordered_suspension(source, monkeypatch):
    send, _, args = source
    codes = ["600991.SH", "600992.SH"]
    rows = [dict(ROW, code=codes[0], sf=1, c=8), dict(ROW, code=codes[1])]
    get = Mock(side_effect=[egress.EgressResult(200, [row], Signal.OK, []) for row in rows])
    monkeypatch.setattr(egress, "mairui_get", get)
    monkeypatch.setattr(bars, "covered", lambda *_: True)
    monkeypatch.setattr(bars, "daily_universe", lambda *_: codes)
    upsert = Mock(return_value=UpsertStats(inserted=2, unchanged=0, conflicts=0, issues=()))
    monkeypatch.setattr(bars, "upsert_daily_bars", upsert)
    record = Mock()
    written = bars.fetch_mairui_daily_bars(
        Mock(), trade_date=DAY, user_id=GRANT.user_id, transport=send, grant_reader=lambda: GRANT,
        clock=args["clock"], stop_path=args["stop"], halt_path=args["halt"], run_recorder=record,
    )
    assert written == 2 and record.call_args.kwargs["status"] == "ok" and not args["halt"].exists()
    assert [call.kwargs["path"] for call in get.call_args_list] == [bars.history_path(c) for c in codes]
    upsert.assert_called_once()
    assert upsert.call_args.args[1].bars == (
        bars.DailyBar(codes[0], DAY, "none", 3, 5, 2, 8, 3, 123, 500, True),
        bars.DailyBar(codes[1], DAY, "none", 3, 5, 2, 4, 3, 123, 500, False),
    )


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
