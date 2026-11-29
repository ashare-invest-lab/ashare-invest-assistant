"""Validate listed backfill arguments without connecting to services."""

import datetime as dt
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from app.cli import daily_bars_backfill as cli
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_schedule as scheduling
from app.marketdata import daily_bars as market
from app.marketdata import daily_bars_outbox as intents
from app.workers import jobs

from tests.backend.unit.test_daily_bars_time_gate_c2 import Redis, at

DAY = dt.date(2026, 11, 12)
UNIVERSE = "listed_sh_sz"
OPTION = ["--universe", "listed-sh-sz"]
PERSONAL = ["302982.SZ", "302983.SZ"]
OWNER = uuid.UUID(int=891)


@pytest.mark.parametrize(("args", "reason"), [
    (["--codes", PERSONAL[0]], "cannot combine with --codes"),
    (["--years", "1"], "requires --start/--end without --years/--trade-date"),
    (["--trade-date", DAY.isoformat()], "requires --start/--end without --years/--trade-date"),
])
def test_cli_refuses_incompatible_modes(args, reason, capsys):
    assert cli.main([*OPTION, *args], settings=SimpleNamespace()) == 1
    assert capsys.readouterr().out == f"refused: --universe {reason}\n"


@pytest.mark.parametrize(("universe", "kind", "codes", "message"), [
    (UNIVERSE, "daily", None, "requires batch_kind=backfill"),
    (UNIVERSE, "backfill", PERSONAL, "mutually exclusive"),
    ("unknown", "backfill", None, "invalid daily-bar universe"),
])
def test_all_entry_points_validate_universe(universe, kind, codes, message):
    conn = Mock()
    with pytest.raises(ValueError, match=message):
        market.daily_bars_fetch_task(
            SimpleNamespace(), DAY.isoformat(), batch_kind=kind, codes=codes, universe=universe,
        )
    with pytest.raises(ValueError, match=message):
        intents.enqueue(conn, trade_date=DAY, batch_kind=kind, codes=codes, universe=universe)
    with pytest.raises(ValueError, match=message):
        fetcher.fetch_mairui_daily_bars(
            conn, trade_date=DAY, user_id=OWNER, batch_kind=kind, codes_filter=codes,
            universe=universe,
        )
    conn.execute.assert_not_called()


class WorkerRedis(Redis):
    def __init__(self):
        super().__init__()
        self.locks = {}

    def rpop(self, key):
        assert key == jobs.QUEUE_KEY
        return self.queued.pop() if self.queued else None

    def set(self, key, token, *, nx, ex):
        assert key.startswith(jobs.LOCK_PREFIX) and nx and ex == jobs.LOCK_TTL_S
        if key in self.locks:
            return False
        self.locks[key] = token.encode()
        return True

    def get(self, key):
        return self.locks.get(key)

    def delete(self, key):
        del self.locks[key]


@pytest.fixture
def worker_delivery(monkeypatch):
    delivery = SimpleNamespace(
        client=WorkerRedis(),
        settings=SimpleNamespace(daily_bars_source="mairui"),
        now=at(17, 46),
        readings=iter(()),
        args={"trade_date": DAY.isoformat(), "window_trading_days": 1,
              "batch_kind": "backfill", "universe": UNIVERSE},
    )
    def now():
        delivery.now = next(delivery.readings, delivery.now)
        return delivery.now

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz):
            return now().astimezone(tz)

    monkeypatch.setattr(jobs, "dt", SimpleNamespace(UTC=dt.UTC, datetime=Clock))
    monkeypatch.setattr(jobs, "time", SimpleNamespace(time=lambda: now().timestamp()))
    monkeypatch.setattr(intents, "utcnow", now)
    monkeypatch.setattr(jobs, "slot_jobs", lambda *_: [])
    return delivery


@pytest.fixture
def fetch_stub(monkeypatch):
    fn = Mock(return_value=0)
    monkeypatch.setitem(jobs.TASKS, jobs.DAILY_BARS_FETCH, fn)
    monkeypatch.setattr(jobs, "_engine", lambda _: MagicMock())
    return fn


@pytest.mark.parametrize("has_universe", [True, False], ids=["listed", "routine"])
def test_daily_bars_delayed_delivery_after_beijing_midnight(worker_delivery, fetch_stub, has_universe):
    state = worker_delivery
    if not has_universe:
        state.args = {"trade_date": DAY.isoformat()}
    scheduling.delay(state.client, state.args, at(17, 45))
    state.now = at(0, 30) + dt.timedelta(days=1)
    assert jobs.beat_slots(state.settings, client=state.client) == [jobs.DAILY_BARS_FETCH]
    result = jobs.worker_tick(state.settings, client=state.client)
    if has_universe:
        fetch_stub.assert_not_called()
        assert result == [(jobs.DAILY_BARS_FETCH, "expired")]
    else:
        fetch_stub.assert_called_once_with(
            state.settings, **state.args, user_id=None, window_trading_days=None,
            batch_kind="daily", batch_seq=0,
        )
        assert result == [(jobs.DAILY_BARS_FETCH, "ok")]
    assert not state.client.delayed and not state.client.queued


def test_worker_redelays_listed_payload_at_1710_and_expires_it_next_day(
    worker_delivery, fetch_stub, monkeypatch,
):
    state = worker_delivery
    covered = Mock(return_value=True)
    monkeypatch.setattr(scheduling, "covered", covered)
    state.now = at(17, 10)
    jobs._push(state.client, jobs.DAILY_BARS_FETCH, state.args)
    assert jobs.worker_tick(state.settings, client=state.client) == [(jobs.DAILY_BARS_FETCH, "delayed")]
    assert covered.call_args.args[1] == DAY
    ((raw, score),) = state.client.delayed.items()
    assert score == at(17, 45).timestamp()
    assert json.loads(raw)["enqueued_at"] == int(score)
    fetch_stub.assert_called_once_with(state.settings, **state.args)

    state.now = at(0, 30) + dt.timedelta(days=1)
    assert jobs.beat_slots(state.settings, client=state.client) == [jobs.DAILY_BARS_FETCH]
    result = jobs.worker_tick(state.settings, client=state.client)
    fetch_stub.assert_called_once()
    assert result == [(jobs.DAILY_BARS_FETCH, "expired")]
    assert not state.client.delayed and not state.client.queued


@pytest.mark.parametrize("cross_day", [True, False], ids=["next-day", "same-day"])
def test_daily_bars_retry_keeps_failure_beijing_day(worker_delivery, fetch_stub, monkeypatch, cross_day):
    state = worker_delivery
    # Exercise the shared retry path with a synthetic registration and a two-minute delay.
    monkeypatch.setitem(jobs.RETRY_TASKS, jobs.DAILY_BARS_FETCH, Mock())
    monkeypatch.setattr(jobs, "RETRY_DELAY_S", 120)
    fetch_stub.side_effect = [RuntimeError("fictional failure"), 0]
    state.now = at(23, 59) if cross_day else at(23, 57)
    jobs._push(state.client, jobs.DAILY_BARS_FETCH, state.args)
    assert jobs.worker_tick(state.settings, client=state.client) == [(jobs.DAILY_BARS_FETCH, "failed")]
    ((raw, score),) = state.client.delayed.items()
    retry = json.loads(raw)
    assert retry["attempt"] == 2 and retry["enqueued_at"] == int(state.now.timestamp())
    state.now += dt.timedelta(minutes=2)
    assert score == state.now.timestamp()
    assert jobs.beat_slots(state.settings, client=state.client) == [jobs.DAILY_BARS_FETCH]
    result = jobs.worker_tick(state.settings, client=state.client)
    assert fetch_stub.call_count == (1 if cross_day else 2)
    assert result == [(jobs.DAILY_BARS_FETCH, "expired" if cross_day else "ok")]
    assert not state.client.delayed and not state.client.queued


@pytest.mark.parametrize("fields", [
    {}, {"enqueued_at": None}, {"enqueued_at": "garbage"}, {"enqueued_at": True},
    {"enqueued_at": at(17, 45).timestamp()}, {"enqueued_at": float("nan")},
    {"enqueued_at": float("inf")}, {"enqueued_at": 10**100},
], ids=["missing", "null", "string", "bool", "float", "nan", "infinity", "out-of-range"])
def test_listed_payload_requires_an_integer_enqueue_timestamp(worker_delivery, fetch_stub, fields):
    state = worker_delivery
    state.client.set = Mock(side_effect=state.client.set)
    body = {"task": jobs.DAILY_BARS_FETCH, "args": state.args, **fields}
    state.client.lpush(jobs.QUEUE_KEY, json.dumps(body))
    result = jobs.worker_tick(state.settings, client=state.client)
    fetch_stub.assert_not_called()
    assert result == [(jobs.DAILY_BARS_FETCH, "expired")]
    state.client.set.assert_not_called()
    assert not state.client.delayed and not state.client.queued


@pytest.mark.parametrize(("universe", "status"), [
    (UNIVERSE, "ok"), (UNIVERSE, "failed"), (None, "ok"),
], ids=["listed-ok", "listed-failed", "routine"])
def test_worker_delivery_day_lives_only_during_listed_task(worker_delivery, fetch_stub, universe, status):
    state = worker_delivery
    observed = []

    def run(*args, **kwargs):
        observed.append(market.DELIVERY_DAY.get())
        if status == "failed":
            raise RuntimeError("fictional failure")
        return 0

    fetch_stub.side_effect = run
    jobs._push(state.client, jobs.DAILY_BARS_FETCH, {**state.args, "universe": universe})
    assert jobs.worker_tick(state.settings, client=state.client) == [(jobs.DAILY_BARS_FETCH, status)]
    assert observed == [DAY if universe is not None else None]
    assert market.DELIVERY_DAY.get() is None and not state.client.locks
