"""Natural beat, worker, shared ingest and fake vendor over isolated PG and Redis."""

import datetime as dt
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from app import bj_offline_volume
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists
from app.ingest import daily_market_close as close
from app.marketdata import daily_bars_outbox
from app.workers import ingest, jobs
from sqlalchemy import delete, insert, select, text, update

from tests.backend.unit.test_daily_bars_gapfill import CODES, NOW, OWNER, world  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401


@pytest.fixture
def market_close(world, redis_url, monkeypatch):  # noqa: F811
    w = world
    w.stamp = NOW.replace(hour=17, minute=15)
    day = w.stamp.date()
    w.day = day
    w.active = w.grant
    w.stop, w.halt = w.root / "stop", w.root / "halt"
    w.settings = Settings(
        _env_file=None, app_env="test", redis_url=redis_url, daily_bars_source="mairui"
    )
    with w.engine.begin() as c:
        c.execute(update(securities).values(list_date=day - dt.timedelta(days=10)))
        c.execute(update(user_data_licences).values(tier="diamond"))
        c.execute(
            delete(watchlist_items).where(watchlist_items.c.security_code != CODES[0])
        )
    monkeypatch.setattr(jobs, "_engine", lambda _: w.engine)
    monkeypatch.setattr(daily_bars_outbox, "utcnow", lambda: w.stamp)
    monkeypatch.setattr(
        fetcher,
        "read_daily_bars_grant",
        lambda *, now, user_id: w.active if user_id == OWNER else None,
    )
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "synthetic")
    monkeypatch.setattr(fetcher, "HALT", w.halt)
    monkeypatch.setattr(daily_lists, "STOP", w.stop)
    monkeypatch.setattr(
        ingest,
        "dt",
        SimpleNamespace(
            UTC=dt.UTC, datetime=SimpleNamespace(now=lambda tz: w.stamp.astimezone(tz))
        ),
    )
    monkeypatch.setattr(ingest, "tick_realtime_quotes", lambda *a, **k: None)
    monkeypatch.setattr(daily_lists, "tick", lambda *a, **k: None)
    monkeypatch.setattr("app.ingest.verify_licence.tick", lambda *a, **k: None)
    monkeypatch.setattr("app.ingest.personal_minute_close.tick", lambda *a, **k: None)
    monkeypatch.setattr("app.ingest.sector_close.tick", lambda *a, **k: None)
    # Give the existing consumer the same deterministic application clock and isolated latch paths.
    real_tick = consumer.tick
    monkeypatch.setattr(
        consumer,
        "tick",
        lambda *a, **k: real_tick(
            *a, **k, clock=lambda: w.stamp, stop=w.stop, halt=w.halt
        ),
    )
    w.heartbeat = lambda: ingest.write_heartbeat(w.settings)
    w.client.delete(
        jobs.QUEUE_KEY,
        jobs.DELAYED_KEY,
        f"{jobs.SLOT_PREFIX}{jobs.DAILY_BARS_FETCH}:{day:%Y%m%d}:1715",
        f"{jobs.SLOT_PREFIX}{jobs.DAILY_BARS_FETCH}:{day + dt.timedelta(days=1):%Y%m%d}:1715",
    )
    return w


def plan(w):
    with w.engine.connect() as c:
        return (
            c.execute(select(pipeline_runs).where(pipeline_runs.c.step == close.STEP))
            .mappings()
            .one()
        )


def queue_daily(w):
    assert jobs.DAILY_BARS_FETCH in jobs.beat_slots(w.settings, w.client, w.stamp)
    assert jobs.worker_tick(w.settings, w.client) == [(jobs.DAILY_BARS_FETCH, "ok")]


def natural(w):
    queue_daily(w)
    w.heartbeat()


@pytest.mark.parametrize("closed_day", [True, False], ids=["closed-day", "window-end"])
def test_listed_plan_respects_calendar_and_cutoff(market_close, closed_day):
    w = market_close
    queue_daily(w)
    if closed_day:
        with w.engine.begin() as c:
            c.execute(
                update(trading_calendar).where(trading_calendar.c.date == w.day).values(is_open=False)
            )
    else:
        w.stamp = w.stamp.replace(hour=22, minute=45)

    close.advance(w.engine, now=w.stamp, stop=w.stop, halt=w.halt, paused=lambda: False)
    with w.engine.connect() as c:
        assert close.status(c, w.day, w.stamp)["state"] == "no_plan"
        assert c.scalars(select(outbox.c.batch_kind)).all() == ["daily"]
    assert not w.calls


def test_listed_close_status_reports_window_ended_at_cutoff(market_close):
    w = market_close
    natural(w)
    assert plan(w)["status"] == "running"

    with w.engine.connect() as c:
        w.stamp = dt.datetime.combine(w.day, dt.time(22, 44, 59), w.stamp.tzinfo)
        assert close.status(c, w.day, w.stamp)["state"] == "running"

        w.stamp = dt.datetime.combine(w.day, dt.time(22, 45, 0), w.stamp.tzinfo)
        assert close.status(c, w.day, w.stamp)["state"] == "window_ended"

        w.stamp = dt.datetime.combine(
            w.day + dt.timedelta(days=1), dt.time(0, 0, 0), w.stamp.tzinfo
        )
        assert close.status(c, w.day, w.stamp)["state"] == "running"


def test_personal_close_survives_listed_planning_failure_and_next_heartbeat_recovers(
    market_close, monkeypatch, caplog
):
    w = market_close

    def unavailable_pool(*args):
        raise RuntimeError("synthetic pool failure")

    with monkeypatch.context() as fault:
        fault.setattr(close, "_pool", unavailable_pool)
        natural(w)

    warnings = [msg for msg in caplog.messages if msg.startswith("listed daily-bar planning failed")]
    assert warnings == ["listed daily-bar planning failed: RuntimeError"]
    assert [path for path, _ in w.calls] == [fetcher.history_path(CODES[0])]
    with w.engine.connect() as c:
        assert close.status(c, w.day, w.stamp)["state"] == "no_plan"
        assert c.scalar(select(daily_bars.c.code)) == CODES[0]
    w.heartbeat()
    assert plan(w)["status"] == "running"
    assert len(w.calls) == 1


def test_natural_full_close_prioritizes_personal_and_finishes_once(
    market_close, monkeypatch
):
    w = market_close
    monkeypatch.setattr(
        close, "PAGE_LIMIT", 2
    )  # Five targets exercise three real consecutive groups.
    with w.engine.begin() as c:
        c.execute(delete(securities).where(securities.c.code == CODES[-1]))
        c.execute(
            insert(securities).values(
                code="999995.SZ",
                exchange="SZ",
                type="stock",
                board="main",
                name="synthetic SZ",
                listing_status="listed",
                list_date=w.day,
            )
        )
        c.execute(
            insert(securities).values(
                code="999991.BJ",
                exchange="BJ",
                type="stock",
                board="main",
                name="synthetic BJ",
                listing_status="listed",
                list_date=w.day,
            )
        )
    monkeypatch.setattr(
        bj_offline_volume,
        "_SH",
        tuple(p for p in bj_offline_volume._SH if p != "999995"),
    )
    monkeypatch.setattr(bj_offline_volume, "_SZ", (*bj_offline_volume._SZ, "999995"))
    expected = [CODES[0], "999995.SZ", *CODES[1:-1]]
    natural(w)
    first = plan(w)
    assert first["stats"]["pool"] == expected and first["stats"]["cursor"] == 0
    assert first["stats"]["bj"] == "separate_listed_prices"
    assert [path for path, _ in w.calls] == [fetcher.history_path(CODES[0])]
    assert jobs.beat_slots(w.settings, w.client, w.stamp) == []
    w.stamp = w.stamp.replace(minute=44)
    w.heartbeat()
    assert len(w.calls) == 1
    w.stamp = w.stamp.replace(minute=45)
    for _ in range(12):
        w.heartbeat()
    result = plan(w)
    assert first["id"] == result["id"] and result["status"] == "ok"
    assert result["stats"]["markets"] == {
        "SH": {"pool": 4, "priced": 4, "missing": 0, "suspended": 0},
        "SZ": {"pool": 1, "priced": 1, "missing": 0, "suspended": 0},
    }
    assert sorted(path for path, _ in w.calls) == sorted(
        map(fetcher.history_path, expected)
    )
    with w.engine.connect() as c:
        assert set(c.scalars(select(daily_bars.c.source_licence_id))) == {
            w.grant.licence_id
        }


def test_natural_full_close_halt_withdrawal_and_short_response(market_close):
    w = market_close
    natural(w)
    w.stamp = w.stamp.replace(minute=45)
    w.halt.touch()
    w.heartbeat()
    assert plan(w)["stats"]["cursor"] == 0 and len(w.calls) == 1
    w.halt.unlink()
    w.active = None
    w.heartbeat()
    assert plan(w)["stats"]["cursor"] == 0 and len(w.calls) == 1
    w.active = w.grant
    w.heartbeat()  # Plan the first group; settle one genuine upstream empty page.
    w.empty_response = True
    w.heartbeat()
    assert len(w.calls) == 2
    w.empty_response = False
    for _ in range(7):
        w.heartbeat()
    result = plan(w)
    assert result["status"] == "partial"
    assert result["stats"]["markets"]["SH"]["missing"] == 1
    assert len(w.calls) == len({path for path, _ in w.calls}) == 5
    tomorrow = w.day + dt.timedelta(days=1)
    with w.engine.begin() as c:
        c.execute(insert(trading_calendar).values(date=tomorrow, is_open=True))
    w.stamp = w.stamp.replace(day=tomorrow.day, minute=15)
    natural(w)
    w.stamp = w.stamp.replace(minute=45)
    for _ in range(7):
        w.heartbeat()
    with w.engine.connect() as c:
        assert close.status(c, tomorrow, w.stamp)["state"] == "ok" and len(w.calls) == 10
        assert close.status(c, w.day, w.stamp)["markets"]["SH"]["missing"] == 1


def test_existing_foreign_row_and_confirmed_suspension(market_close):
    w = market_close
    other, licence = uuid.UUID(int=8120), uuid.UUID(int=8121)
    with w.engine.begin() as c:
        c.execute(
            insert(users).values(
                id=other,
                username="synthetic_market_other",
                role="user",
                status="approved",
                password_hash="unused",
            )
        )
        c.execute(
            insert(user_data_licences).values(
                id=licence,
                user_id=other,
                status="active",
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=licence.bytes,
            )
        )
        for code, lid, suspended in [
            (CODES[2], licence, False),
            (CODES[3], w.grant.licence_id, True),
        ]:
            c.execute(
                insert(daily_bars).values(
                    code=code,
                    trade_date=w.day,
                    fetched_at=w.stamp,
                    adj_type="none",
                    source="mairui",
                    source_licence_id=lid,
                    open=8,
                    high=8,
                    low=8,
                    close=8,
                    volume=0,
                    amount=0,
                    is_suspended=suspended,
                )
            )
    natural(w)
    w.stamp = w.stamp.replace(minute=45)
    for _ in range(7):
        w.heartbeat()
    result = plan(w)
    assert result["status"] == "partial"
    assert result["stats"]["markets"]["SH"] == {
        "pool": 5,
        "priced": 3,
        "missing": 1,
        "suspended": 1,
    }
    assert len(w.calls) == 3
    with w.engine.connect() as c:
        assert (
            c.scalar(
                select(daily_bars.c.source_licence_id).where(
                    daily_bars.c.code == CODES[2]
                )
            )
            == licence
        )


def test_next_calendar_day_resumes_frozen_close_after_expiry(market_close, monkeypatch):
    w = market_close
    monkeypatch.setattr(close, "PAGE_LIMIT", 3)
    natural(w)
    w.stamp = w.stamp.replace(hour=22, minute=44)
    w.heartbeat()  # The first three securities include the settled personal security.
    w.heartbeat()
    first = plan(w)
    assert first["stats"]["cursor"] == 3 and len(w.calls) == 2
    w.stamp = w.stamp.replace(minute=45)
    for _ in range(3):
        w.heartbeat()
    assert len(w.calls) == 2
    tomorrow = w.day + dt.timedelta(days=1)
    with w.engine.begin() as c:
        c.execute(insert(trading_calendar).values(date=tomorrow, is_open=False))
    w.stamp = dt.datetime.combine(tomorrow, dt.time(0, 1), w.stamp.tzinfo)
    w.active = None
    w.heartbeat()
    assert len(w.calls) == 2
    w.active = w.grant
    for _ in range(9):
        w.heartbeat()
    result = plan(w)
    assert (result["id"], result["status"]) == (first["id"], "ok")
    assert result["stats"]["markets"]["SH"]["priced"] == 5
    assert len(w.calls) == len({path for path, _ in w.calls}) == 5
    with w.engine.connect() as c:
        expired = c.execute(select(outbox.c.attempted_at, pipeline_runs.c.stats).join(pipeline_runs)
                            .where(outbox.c.error_code == "daily_bars_batch_expired")).one()
        assert expired.attempted_at is None and not expired.stats.get("reserved")
        assert close.status(c, tomorrow, w.stamp)["state"] == "no_plan"


def test_expiry_with_transport_evidence_stops_instead_of_replaying(market_close):
    w = market_close
    natural(w)
    w.stamp = w.stamp.replace(hour=22, minute=44)
    w.heartbeat()
    w.stamp = w.stamp.replace(minute=46)
    for _ in range(6):
        w.heartbeat()
    with w.engine.begin() as c:
        key = c.scalars(select(outbox.c.id).where(
            outbox.c.error_code == "daily_bars_batch_expired")).first()
        assert key is not None
        c.execute(insert(ingest_request_log).values(
            requested_at=w.stamp, requester="ingest", priority="P2", dataset="daily_bars",
            endpoint_key="daily_bars.history", dedup_key=f"transport:{key}:synthetic",
            status="queued", licence_id=w.grant.licence_id))
    w.stamp = dt.datetime.combine(w.day + dt.timedelta(days=1), dt.time(), w.stamp.tzinfo)
    for _ in range(3):
        w.heartbeat()
    assert plan(w)["status"] == "partial" and len(w.calls) == 1


def test_new_close_precedes_previous_incomplete_plan(market_close):
    w = market_close
    natural(w)
    pending_day = plan(w)
    tomorrow = w.day + dt.timedelta(days=1)
    with w.engine.begin() as c:
        c.execute(insert(trading_calendar).values(date=tomorrow, is_open=True))
    w.stamp += dt.timedelta(days=1)
    natural(w)
    assert len(w.calls) == 2
    with w.engine.connect() as c:
        assert close.status(c, tomorrow, w.stamp)["examined"] == 0
        assert close.status(c, w.day, w.stamp)["examined"] == pending_day["stats"]["cursor"] == 0


def next_session(w, day, *, is_open, at):
    with w.engine.begin() as c:
        c.execute(insert(trading_calendar).values(date=day, is_open=is_open))
    w.stamp = dt.datetime.combine(day, at, w.stamp.tzinfo)
    w.client.delete(f"{jobs.SLOT_PREFIX}{jobs.DAILY_BARS_FETCH}:{day:%Y%m%d}:1715")


def test_saturday_evening_continues_friday_close(market_close):
    w = market_close
    friday = w.day + dt.timedelta(days=(4 - w.day.weekday()) % 7)
    w.active = replace(w.grant, end=w.grant.end + dt.timedelta(days=9))
    next_session(w, friday, is_open=True, at=dt.time(17, 15))
    natural(w)
    assert len(w.calls) == 1
    next_session(w, friday + dt.timedelta(days=1), is_open=False, at=dt.time(19, 15))
    for _ in range(9):
        w.heartbeat()
    assert plan(w)["status"] == "ok"
    assert len(w.calls) == len({path for path, _ in w.calls}) == 5


def test_newer_unauthorized_parent_yields_to_older_authorized_close(market_close):
    w = market_close
    original = replace(w.grant, end=w.grant.end + dt.timedelta(days=5))
    w.active = original
    natural(w)
    newer = w.day + dt.timedelta(days=1)
    w.active = replace(original, receipt_id=uuid.uuid4(), digest="other-fixture-receipt")
    next_session(w, newer, is_open=True, at=dt.time(17, 15))
    natural(w)
    w.active = original
    next_session(w, newer + dt.timedelta(days=1), is_open=False, at=dt.time(0, 5))
    for _ in range(9):
        w.heartbeat()
    with w.engine.connect() as c:
        assert close.status(c, w.day, w.stamp)["state"] == "ok"
        held = close.status(c, newer, w.stamp)
        assert held["issue"] == "data_licence_unavailable" and held["examined"] == 0
    assert len(w.calls) == 6


def test_multiday_overlap_needs_settled_wire_for_the_same_missing_cell(market_close):
    from app.ingest import daily_bars_multiday as multi
    from app.ingest.daily_bars_routine import ITEMS

    w = market_close
    natural(w)
    code = CODES[1]
    first = w.day - dt.timedelta(days=1)
    w.stamp += dt.timedelta(hours=7)
    with w.engine.begin() as c:
        c.execute(insert(trading_calendar).values(date=first, is_open=True))
        batch = multi.MultidayBatch("HISTORY-PAIR", 1, 2)
        result = multi.schedule(
            c, owner=OWNER, codes=[code], start=first, end=w.day,
            batch=batch, now=w.stamp, apply=True, grant_reader=lambda _: w.grant)
        assert result.enqueued == 1
    close.advance(w.engine, now=w.stamp, stop=w.stop, halt=w.halt, paused=lambda: False)
    with w.engine.connect() as c:
        prior_id = c.scalar(select(outbox.c.id).join(pipeline_runs).where(
            pipeline_runs.c.stats["call_cap"]["tag"].astext == batch.tag))
    # The fixture returns the earlier price and omits this close.
    assert consumer.process(
        w.engine, prior_id, clock=lambda: w.stamp, stop=w.stop, halt=w.halt,
        grant_reader=lambda _: w.grant, paused_check=lambda: False,
        transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
    ) == "failed"
    with w.engine.begin() as c:
        native = c.execute(ITEMS.where(
            pipeline_runs.c.stats["call_cap"]["tag"].astext.startswith(close.PREFIX),
            pipeline_runs.c.stats["codes_filter"] == [code])).mappings().one()
        assert close.prior_paid_gap(c, native, code, w.day)
        assert not close.prior_paid_gap(c, native, code, first)
        row = ingest_request_log.c
        wire = row.dedup_key.startswith(f"transport:{prior_id}:") & (row.status == "done")
        for mismatch in ({"mairui_code": "103"}, {"http_status": 429}, {"finished_at": None},
                         {"status": "queued"}, {"licence_id": uuid.UUID(int=123456)}):
            save = c.begin_nested()
            c.execute(update(ingest_request_log).where(wire).values(**mismatch))
            assert not close.prior_paid_gap(c, native, code, w.day)
            save.rollback()
    for _ in range(8):
        w.heartbeat()
    parent = plan(w)
    assert parent["status"] == "partial" and parent["error"] is None
    assert parent["stats"]["markets"]["SH"]["priced"] == 4
    assert len(w.calls) == len({p for p, _ in w.calls}) == 5


@pytest.mark.parametrize("reply", [(200, {"code": "103"}), (429, {}), None])
def test_hard_stop_on_carry_keeps_the_rest_unsent(market_close, monkeypatch, reply):
    from functools import partial

    from app.ingest import egress

    w = market_close
    natural(w)
    w.stamp += dt.timedelta(hours=7)
    wires = []
    original = egress.mairui_get

    def transport(path, secret, query, *, decimal):
        wires.append(path)
        if reply is None:
            raise TimeoutError("fixture response lost")
        return reply

    monkeypatch.setattr(egress, "mairui_get", partial(original.func, transport=transport))
    for _ in range(8):
        w.heartbeat()
    assert len(wires) == 1
    assert plan(w)["status"] != "ok"
    with w.engine.connect() as c:
        attempted = list(c.scalars(select(outbox.c.id).where(
            outbox.c.batch_kind == "backfill", outbox.c.attempted_at.is_not(None))))
        assert len(attempted) == 1
        assert c.execute(select(daily_bars.c.code)).scalars().all() == [CODES[0]]


def test_old_unsettled_122_remains_unchanged(market_close):
    w = market_close
    with w.engine.begin() as c:
        daily_bars_outbox.enqueue(
            c,
            trade_date=w.day - dt.timedelta(days=12),
            user_id=OWNER,
            window_trading_days=1,
            batch_kind="backfill",
            codes=CODES,
            now=w.stamp,
            grant_reader=lambda _: w.grant,
        )
        old = c.execute(select(outbox)).mappings().one()
        c.execute(
            update(outbox)
            .where(outbox.c.id == old["id"])
            .values(
                status="halted",
                attempted_at=w.stamp,
                error_code="daily_bars_upstream_halted",
            )
        )
        run = pipeline_runs.c.id == old["pipeline_run_id"]
        c.execute(
            update(pipeline_runs)
            .where(run)
            .values(stats=pipeline_runs.c.stats.concat({"reserved": 122, "settled": 0}))
        )
        original = c.execute(
            select(outbox, pipeline_runs.c.stats).join(pipeline_runs)
        ).one()
    natural(w)
    w.stamp = w.stamp.replace(minute=45)
    w.heartbeat()
    assert plan(w)["error"] == "daily_bars_halted_or_unresolved"
    assert len(w.calls) == 1
    with w.engine.connect() as c:
        assert (
            c.execute(
                select(outbox, pipeline_runs.c.stats)
                .join(pipeline_runs)
                .where(outbox.c.id == old["id"])
            ).one()
            == original
        )


def test_frozen_pool_exceeds_one_batch_without_truncation(market_close, monkeypatch, capsys):
    import json

    from app.cli import daily_market_close as cli

    w = market_close
    monkeypatch.setattr(bj_offline_volume, "_SH", (*bj_offline_volume._SH, "995"))
    with w.engine.begin() as c:
        c.execute(insert(securities).values(exchange="SH", type="stock", board="main",
                  name="synthetic group", listing_status="listed", list_date=w.day),
                  [{"code": f"995{i:03d}.SH"} for i in range(497)])
        assert close.status(c, w.day, w.stamp)["state"] == "no_plan"
    natural(w)
    w.stamp = w.stamp.replace(minute=45)
    w.heartbeat()
    first = plan(w)["stats"]
    assert len(first["pool"]) == 502 and first["cursor"] == 500 and first["enqueued"] == 499
    assert len(w.calls) == 1

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return w.stamp.astimezone(tz) if tz else w.stamp.replace(tzinfo=None)

    monkeypatch.setattr(
        cli, "dt", SimpleNamespace(**(vars(dt) | {"datetime": FrozenDateTime}))
    )
    monkeypatch.setattr(cli, "_engine", lambda _: w.engine)
    assert cli.main(["--day", str(w.day)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["state"] == "running"
    assert report["markets"]["SH"]["missing"] == 501 and report["batch_limit"] == 500
    assert "pool" not in report and "owner" not in report and "licence" not in report


def test_restart_after_wire_without_response_never_resends(market_close, monkeypatch):
    from functools import partial

    from app.ingest import egress

    w = market_close
    natural(w)
    w.stamp = w.stamp.replace(minute=45)
    w.heartbeat()
    wires = []

    def interrupt(path, _secret, _query, *, decimal):
        wires.append(path)
        raise SystemExit("synthetic loss after transport entry")

    monkeypatch.setattr(egress, "mairui_get", partial(egress.mairui_get.func, transport=interrupt))
    with pytest.raises(SystemExit):
        w.heartbeat()
    w.engine.dispose()
    for _ in range(4):
        w.heartbeat()
    assert len(wires) == 1
    with w.engine.connect() as c:
        ledger = c.execute(select(outbox.c.status, pipeline_runs.c.stats).join(pipeline_runs)
                           .where(outbox.c.attempted_at.is_not(None), outbox.c.batch_kind == "backfill")).one()
        assert ledger.status == "halted" and ledger.stats["reserved"] == 1 and ledger.stats["settled"] == 0
    w.stamp = dt.datetime.combine(w.day + dt.timedelta(days=1), dt.time(0, 1), w.stamp.tzinfo)
    for _ in range(3):
        w.heartbeat()
    assert len(wires) == 1


@pytest.fixture
def history_window(market_close, monkeypatch):
    import json
    import socket
    from functools import partial

    from app.ingest import egress

    w = market_close
    w.stamp = NOW
    w.start = dt.date(2026, 11, 12)
    w.end = dt.date(2026, 11, 13)
    w.history_days = (w.end, w.start)
    w.active = replace(w.grant, digest="a" * 64)
    w.order = w.root / "daily-bars-history-continuation.json"
    w.config = {"user_id": str(OWNER), "receipt_sha256": w.active.digest,
                "start": str(w.start), "end": str(w.end), "codes": CODES[:3],
                "not_before": NOW.replace(hour=8).isoformat(),
                "expires_at": NOW.replace(hour=23).isoformat(),
                "batch_calls": 2, "max_calls": 3}
    w.order.write_text(json.dumps(w.config), encoding="utf-8")
    monkeypatch.setattr(fetcher, "AUTHORIZATION", w.root / "daily-bars.json")
    monkeypatch.setattr(fetcher, "_receipt_permission_ok", lambda path: path == w.order)
    with w.engine.begin() as c:
        c.execute(update(securities).values(list_date=w.start))
        c.execute(insert(trading_calendar).values(date=w.start, is_open=True))
        # This fixture exercises an explicit historical scope without a current personal pool.
        c.execute(delete(watchlist_items).where(watchlist_items.c.user_id == OWNER))
    connect = socket.socket.connect

    def loopback(sock, address):
        if isinstance(address, tuple):
            assert address[0] in ("127.0.0.1", "::1")
        return connect(sock, address)

    def wire(path, _value, query, *, decimal):
        assert decimal and path.endswith("/d/n/")
        start, end = (dt.date.fromisoformat(part.split("=")[1]) for part in query[1:].split("&"))
        w.calls.append((path, start, end))
        return 200, [
            {"t": str(day), "o": 8, "h": 8, "l": 8, "c": 8, "pc": 8,
             "v": 1, "a": 8, "sf": 0}
            for day in w.history_days if start <= day <= end
        ]

    monkeypatch.setattr(socket.socket, "connect", loopback)
    monkeypatch.setattr(egress, "mairui_get", partial(egress.mairui_get.func, transport=wire))
    return w


def history_ledger(w):
    with w.engine.connect() as c:
        return c.execute(
            select(outbox.c.idempotency_key, outbox.c.status, pipeline_runs.c.stats)
            .join_from(outbox, pipeline_runs).where(outbox.c.batch_kind == "backfill")
            .order_by(outbox.c.idempotency_key)
        ).all()


def history_progress(w):
    with w.engine.connect() as c:
        return c.execute(select(pipeline_runs.c.status, pipeline_runs.c.error, pipeline_runs.c.stats)
                         .where(pipeline_runs.c.step == "daily_bars.history_continuation")).one()


def history_publish_busy(w):
    original = Path(__file__).parents[1] / "golden/daily_history_publish_busy.sql"
    # Drop only the psql client directive. The transaction and release query are unchanged.
    query = original.read_bytes().decode().removeprefix("\\set ON_ERROR_STOP on\n")
    with (
        w.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c,
        c.connection.cursor() as cursor,
    ):
        cursor.execute(query)
        assert cursor.nextset()
        busy = cursor.fetchone()
        assert cursor.nextset()  # ROLLBACK from the original release proof.
        return busy


def restart_history_worker(w, monkeypatch):
    from app.ingest import runtime
    from app.ingest.core import IngestCore

    w.engine.dispose()
    new_core = IngestCore(w.rates, engine=w.engine)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: new_core)


@pytest.mark.parametrize("boundary", ["restart", "wait", "wire", "queued", "paused", "day"])
def test_registered_history_page_expires_before_send(history_window, monkeypatch, boundary):
    import json
    import time

    from app.ingest import daily_bars_plan, egress
    from sqlalchemy import event

    w = history_window
    deadline = NOW + dt.timedelta(minutes=1)
    if boundary == "day":
        deadline = NOW + dt.timedelta(days=1)
    w.config.update(expires_at=deadline.isoformat(), batch_calls=1, max_calls=1)
    w.order.write_text(json.dumps(w.config))
    w.heartbeat()
    assert [row.status for row in history_ledger(w)] == ["pending"] and not w.calls
    parent = history_progress(w)
    assert parent.stats["registered"] == 1 and parent.stats["batches"] == 1
    restart_history_worker(w, monkeypatch)
    # A replacement with the same scope must not extend the already registered page.
    w.order.write_text(json.dumps({
        **w.config, "expires_at": (deadline + dt.timedelta(days=1)).isoformat()
    }))
    crossed = []
    if boundary == "wait":
        w.stamp = deadline - dt.timedelta(microseconds=1)
        with w.engine.begin() as conn:
            conn.execute(insert(egress.pacing.limits).values(scope="provider", finished_at=w.stamp))

        def wait(seconds):
            crossed.append("wait")
            w.stamp += dt.timedelta(seconds=seconds)

        monkeypatch.setattr(egress.pacing, "_clock", lambda _: w.stamp)
        monkeypatch.setattr(egress, "time", SimpleNamespace(monotonic=time.monotonic, sleep=wait))
    elif boundary == "wire":
        mark = egress.pacing.mark_wire

        def mark_then_expire(engine, slot):
            mark(engine, slot)
            assert history_ledger(w)[0].stats["reserved"] == 1
            crossed.append("wire")
            w.stamp = deadline

        monkeypatch.setattr(egress.pacing, "mark_wire", mark_then_expire)
    elif boundary in ("queued", "paused"):
        w.stamp = deadline - dt.timedelta(milliseconds=1)
        monkeypatch.setattr(egress, "get_settings", lambda: w.settings)

        def after_insert(_conn, _cursor, statement, params, *_):
            if "INSERT INTO ops.ingest_request_log" in statement and params["status"] == "queued":
                crossed.append(boundary)
                if boundary == "paused":
                    w.client.set(w.settings.ingest_paused_key, 1, ex=60)
                    w.stamp = deadline
                else:
                    w.stamp += dt.timedelta(milliseconds=21)

        event.listen(w.engine, "after_cursor_execute", after_insert)
    elif boundary == "day":
        w.stamp = dt.datetime.combine(NOW.date(), daily_bars_plan.BACKFILL_LATEST_START, NOW.tzinfo)
    else:
        w.stamp = deadline
    try:
        w.heartbeat()
        if boundary == "paused":
            assert w.client.exists(w.settings.ingest_paused_key)
            assert history_ledger(w)[0].status == "pending"
    finally:
        if boundary in ("queued", "paused"):
            event.remove(w.engine, "after_cursor_execute", after_insert)
        if boundary == "paused":
            w.client.delete(w.settings.ingest_paused_key)
    if boundary == "paused":
        restart_history_worker(w, monkeypatch)
        w.heartbeat()
    assert not w.calls and not w.halt.exists()
    row, = history_ledger(w)
    assert row.status == "failed" and "daily_bars_batch_expired" in row.stats["issues"]
    assert row.stats["history_expires_at"] == parent.stats["expires_at"]
    assert row.stats.get("reserved", 0) == row.stats.get("settled", 0) == 0
    assert history_progress(w) == parent
    with w.engine.connect() as conn:
        assert conn.execute(
            select(outbox.c.attempted_at, outbox.c.error_code, pipeline_runs.c.status)
            .join_from(outbox, pipeline_runs)
        ).one() == (None, "daily_bars_batch_expired", "failed")
        assert not conn.scalar(select(daily_bars.c.code))
        if boundary in ("wait", "wire", "queued", "paused"):
            assert crossed == [boundary]
            limits = conn.execute(select(egress.pacing.limits)).all()
            assert {r.scope for r in limits} == {"provider", "history", f"licence:{w.active.licence_id}"}
            assert all(r.http_attempts == r.quota_units == 0 and not r.wire_charged
                       and r.token is None for r in limits)
            assert conn.scalars(select(ingest_request_log.c.status).where(
                ingest_request_log.c.endpoint_key == "daily_bars.history"
            )).all() == ["dropped"]
    restart_history_worker(w, monkeypatch)
    w.heartbeat()
    assert not w.calls and history_ledger(w) == [row] and history_progress(w) == parent


@pytest.mark.parametrize("case", ["valid", "expired", "missing", "malformed", "manual"])
def test_history_page_uses_original_registration_proof(history_window, monkeypatch, case):
    import json

    from app.ingest.daily_bars_multiday import MultidayBatch, schedule

    w = history_window
    if case == "manual":
        w.order.unlink()
        with w.engine.begin() as conn:
            plan = schedule(conn, owner=OWNER, codes=CODES[:1], start=w.start, end=w.end,
                            batch=MultidayBatch("HIST-MANUAL", 1), now=w.stamp, apply=True)
            assert plan.enqueued == 1
    else:
        deadline = NOW + dt.timedelta(minutes=1)
        w.config.update(expires_at=deadline.isoformat(), batch_calls=1, max_calls=1)
        w.order.write_text(json.dumps(w.config))
        w.heartbeat()
        with w.engine.begin() as conn:
            # The old fetch ledger has no copy of the range deadline.
            stats = dict(history_ledger(w)[0].stats)
            del stats["history_expires_at"]
            if case == "malformed":
                stats["history_expires_at"] = deadline.replace(tzinfo=None).isoformat()
            conn.execute(update(pipeline_runs).where(
                pipeline_runs.c.step == "daily_bars.fetch"
            ).values(stats=stats))
        if case == "missing":
            w.order.unlink()
        elif case == "expired":
            w.order.write_text(json.dumps({**w.config, "expires_at": NOW.replace(hour=23).isoformat()}))
            w.stamp = deadline
    restart_history_worker(w, monkeypatch)
    w.heartbeat()
    row, = history_ledger(w)
    if case in ("valid", "manual"):
        assert row.status == "done" and len(w.calls) == 1
        assert row.stats["reserved"] == row.stats["settled"] == 1
    else:
        assert not w.calls and row.status == "failed" and not w.halt.exists()
        assert "daily_bars_batch_expired" in row.stats["issues"]


@pytest.mark.parametrize("narrow", [False, True])
@pytest.mark.parametrize("boundary", ["early", "exact", "queued", "malformed"])
def test_explicit_multiday_deadline_with_custom_tag(history_window, monkeypatch, narrow, boundary):
    from app.ingest import daily_bars_multiday as multi
    from app.ingest import egress
    from sqlalchemy import event

    w = history_window
    w.order.unlink()
    deadline = NOW + dt.timedelta(minutes=1)
    batch = multi.MultidayBatch("D06-NX-FICTIONAL-000", 1)
    with w.engine.begin() as conn:
        plan = multi.schedule(conn, owner=OWNER, codes=CODES[:1], start=w.start, end=w.end,
                              batch=batch, now=w.stamp, apply=True, history_expires_at=deadline)
        assert plan.enqueued == 1
        if narrow:
            conn.execute(insert(daily_bars).values(
                code=CODES[0], trade_date=w.start, adj_type="none", open=8, high=8, low=8, close=8,
                volume=100, amount=800, source="mairui", fetched_at=w.stamp,
                source_licence_id=w.active.licence_id, is_suspended=False,
            ))
    if narrow:
        w.heartbeat()
        old, = history_ledger(w)
        assert not w.calls and old.status == "failed"
        assert old.stats["issues"] == ["daily_bars_multiday_scope_changed"]
        scope = old.stats["multiday"].split(":")[0]
        with w.engine.begin() as conn:
            assert daily_bars_outbox.enqueue(
                conn, user_id=OWNER, trade_date=w.end, batch_kind="backfill", window_trading_days=1,
                codes=CODES[:1], call_cap=old.stats["call_cap"], now=w.stamp,
                multiday=f"{scope}:{multi.session_digest((w.end,))}:{w.end}",
                history_expires_at=deadline,
            ) == 1
    restart_history_worker(w, monkeypatch)
    w.stamp = deadline - dt.timedelta(milliseconds=1)
    if boundary == "exact":
        w.stamp = deadline
    elif boundary == "malformed":
        with w.engine.begin() as conn:
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id.in_(
                select(outbox.c.pipeline_run_id).where(outbox.c.status == "pending")
            )).values(stats=pipeline_runs.c.stats.concat({"history_expires_at": None})))

    def after_insert(_conn, _cursor, statement, params, *_):
        if "INSERT INTO ops.ingest_request_log" in statement and params["status"] == "queued":
            w.stamp = deadline

    if boundary == "queued":
        event.listen(w.engine, "after_cursor_execute", after_insert)
    try:
        w.heartbeat()
    finally:
        if boundary == "queued":
            event.remove(w.engine, "after_cursor_execute", after_insert)
    allowed = boundary == "early"
    assert len(w.calls) == int(allowed) and not w.halt.exists()
    ledger = history_ledger(w)
    if narrow:
        assert old in ledger
    row, = [r for r in ledger if not narrow or r != old]
    assert row.status == ("done" if allowed else "failed")
    if not allowed:
        assert "daily_bars_batch_expired" in row.stats["issues"]
    assert row.stats.get("reserved", 0) == row.stats.get("settled", 0) == int(allowed)
    if boundary == "queued":
        assert w.stamp == deadline
        with w.engine.connect() as conn:
            limits = conn.execute(select(egress.pacing.limits)).all()
            assert len(limits) == 3 and all(r.http_attempts == r.quota_units == 0 for r in limits)
            assert not conn.scalar(select(outbox.c.attempted_at).where(outbox.c.attempted_at.is_not(None)))


def test_historical_batches_advance_without_beat_submission(history_window, monkeypatch):
    w = history_window
    w.heartbeat()
    first = history_ledger(w)
    print(f"initial_heartbeat: registered={len(first)} wire={len(w.calls)}")
    assert len(first) == 2 and all(row.status == "pending" for row in first)
    assert not w.calls and w.client.llen(jobs.QUEUE_KEY) == 0

    w.heartbeat()
    restart_history_worker(w, monkeypatch)
    for _ in range(8):
        w.heartbeat()
    final = history_ledger(w)
    calls = [(fetcher.history_path(code), w.start, w.end) for code in CODES[:3]]
    assert sorted(w.calls) == sorted(calls)
    assert len(final) == 3 and all(row.status == "done" for row in final)
    progress = history_progress(w)
    assert (progress.status, progress.stats["batches"], progress.stats["missing"]) == ("ok", 2, 0)
    assert all((row.stats["reserved"], row.stats["settled"], row.stats["missing"]) == (1, 1, 0)
               for row in final)
    tags = {row.stats["call_cap"]["tag"] for row in final}
    assert sorted(sum(row.stats["call_cap"]["tag"] == tag for row in final) for tag in tags) == [1, 2]
    with w.engine.connect() as c:
        assert set(c.execute(select(daily_bars.c.code, daily_bars.c.trade_date))) == {
            (code, day) for code in CODES[:3] for day in (w.start, w.end)
        }
    for _ in range(3):
        w.heartbeat()
    assert history_ledger(w) == final and len(w.calls) == 3
    print(f"settled_batches={len(tags)} wire={len(w.calls)} projected=6 restart_repeats=0 zero_gap_orders=0")


@pytest.mark.parametrize("pool_size", [16, 5224])
def test_natural_history_plans_five_days_with_the_original_budget(
    history_window, monkeypatch, pool_size,
):
    import json
    from dataclasses import asdict
    from time import perf_counter

    from app.db.tables.market import security_listing_status_history
    from app.ingest import daily_history_continuation as continuation
    from sqlalchemy import event

    w = history_window
    start = dt.date(2026, 11, 23)
    days = tuple(start + dt.timedelta(days=i) for i in range(5))
    w.history_days = tuple(reversed(days))
    monkeypatch.setattr("app.ingest.benchmark_close.ROOT", w.root / "index-receipts")
    monkeypatch.setattr("app.ingest.bj_market_close.advance", lambda *a, **kw: None)
    codes = [f"{990000 + i:06d}.SH" for i in range(pool_size // 2)]
    codes += [f"{993000 + i:06d}.SZ" for i in range(pool_size // 2)]
    monkeypatch.setattr(bj_offline_volume, "_SH", (*bj_offline_volume._SH, "990", "991", "992"))
    monkeypatch.setattr(bj_offline_volume, "_SZ", (*bj_offline_volume._SZ, "993", "994", "995"))
    with w.engine.begin() as conn:
        conn.execute(insert(trading_calendar), [{"date": day, "is_open": True} for day in days])
        conn.execute(insert(securities), [
            {"code": code, "type": "stock", "exchange": code[-2:], "name": "fictional",
             "board": "main", "listing_status": "listed", "list_date": start}
            for code in codes
        ])
        conn.execute(insert(security_listing_status_history), [
            {"code": code, "listing_status": "listed", "valid_from": start, "reason": "exchange_list"}
            for code in codes
        ])
        if pool_size > 128:
            conn.execute(insert(daily_bars), [
                {"code": code, "trade_date": day, "adj_type": "none", "source": "tdx_local",
                 "open": 8, "high": 8, "low": 8, "close": 8, "volume": 100, "amount": 800}
                for code in codes[128:] for day in days
            ])
    w.order.write_text(json.dumps({
        **w.config, "start": str(start), "end": str(days[-1]), "codes": codes,
        "batch_calls": 64, "max_calls": 128,
    }))
    observations = []
    bounded_plan = continuation._bounded_plan

    def observe(conn, plan):
        sql = 0
        missing_sql = 0

        def statement(_conn, _cursor, query, *_):
            nonlocal sql, missing_sql
            sql += 1
            missing_sql += "market.security_listing_status_history" in query

        started = perf_counter()
        event.listen(conn, "after_cursor_execute", statement)
        try:
            result = bounded_plan(conn, plan)
        finally:
            event.remove(conn, "after_cursor_execute", statement)
        observations.append({
            "sql": sql, "missing_sql": missing_sql, "seconds": round(perf_counter() - started, 4),
            "budget_s": continuation.PLANNING_BUDGET_S, "plan": asdict(result) if result else None,
        })
        return result

    monkeypatch.setattr(continuation, "_bounded_plan", observe)
    w.heartbeat()
    first = history_ledger(w)
    print(json.dumps({
        "pool": pool_size, "days": len(days), **observations[0],
        "registered": len(first), "distinct": len({row.idempotency_key for row in first}),
        "wire": len(w.calls),
    }))
    assert continuation.PLANNING_BUDGET_S == 5.0
    assert len(first) == min(64, pool_size)
    assert observations[0]["plan"]["missing"] == pool_size * len(days)
    assert all(row.status == "pending" for row in first) and not w.calls
    assert observations[0]["missing_sql"] == 1
    if pool_size == 16:
        return

    first_keys = {row.idempotency_key for row in first}
    w.heartbeat()
    assert {row.idempotency_key for row in history_ledger(w)} == first_keys
    assert len(observations) == 1
    for _ in range(64):
        w.heartbeat()
        if len(observations) > 1:
            break
    final = history_ledger(w)
    new_keys = {row.idempotency_key for row in final} - first_keys
    print(json.dumps({
        "second": observations[1:], "same_heartbeat_repeats": 0, "settled_first": len(w.calls),
        "new_keys": len(new_keys), "total_keys": len({row.idempotency_key for row in final}),
    }))
    assert len(observations) == 2 and observations[1]["missing_sql"] == 1
    assert observations[1]["plan"]["missing"] == (pool_size - 64) * len(days)
    assert len(final) == 128 and len(new_keys) == 64 and len(w.calls) == 64
    assert all(
        row.status == ("done" if row.idempotency_key in first_keys else "pending") for row in final
    )


@pytest.mark.parametrize("gate", [
    "no_order", "untrusted_order", "wrong_receipt", "expired_grant", "too_many", "other_market",
    "same_day", "not_started", "expired_order", "naive_order", "stop", "halt", "paused",
    "protected_slot", "latest_start",
])
def test_history_worker_admission_keeps_existing_gates(history_window, monkeypatch, gate):
    import json

    w = history_window
    if gate == "no_order":
        w.order.unlink()
    elif gate == "untrusted_order":
        monkeypatch.setattr(fetcher, "_receipt_permission_ok", lambda _: False)
    elif gate == "wrong_receipt":
        w.active = replace(w.active, digest="f" * 64)
    elif gate == "expired_grant":
        w.active = replace(w.active, end=w.stamp)
    elif gate == "too_many":
        w.order.write_text(json.dumps({**w.config, "batch_calls": 501}))
    elif gate == "other_market":
        w.order.write_text(json.dumps({**w.config, "codes": ["999991.BJ"]}))
    elif gate == "same_day":
        w.order.write_text(json.dumps({**w.config, "end": str(w.day)}))
    elif gate == "not_started":
        future = w.stamp + dt.timedelta(hours=1)
        w.order.write_text(json.dumps({**w.config, "not_before": future.isoformat()}))
    elif gate == "expired_order":
        w.order.write_text(json.dumps({**w.config, "expires_at": w.stamp.isoformat()}))
    elif gate == "naive_order":
        naive = w.stamp.replace(tzinfo=None)
        w.order.write_text(json.dumps({**w.config, "expires_at": naive.isoformat()}))
    elif gate == "stop":
        w.stop.touch()
    elif gate == "halt":
        w.halt.touch()
    elif gate == "paused":
        w.client.set(w.settings.ingest_paused_key, 1)
    elif gate == "protected_slot":
        w.stamp = w.stamp.replace(hour=17, minute=20)
    else:
        w.stamp = w.stamp.replace(hour=22, minute=45)
    try:
        w.heartbeat()
        assert not history_ledger(w) and not w.calls
        with w.engine.connect() as c:
            assert c.scalar(select(pipeline_runs.c.id).where(
                pipeline_runs.c.step == "daily_bars.history_continuation"
            )) is None
    finally:
        if gate == "paused":
            w.client.delete(w.settings.ingest_paused_key)


def test_history_authorized_budget_stops_with_gaps(history_window, monkeypatch):
    import json

    w = history_window
    w.order.write_text(json.dumps({**w.config, "max_calls": 2}))
    for _ in range(5):
        w.heartbeat()
    progress = history_progress(w)
    assert (progress.status, progress.error) == ("partial", "daily_bars_history_budget_exhausted")
    assert (progress.stats["registered"], progress.stats["missing"]) == (2, 2)
    saved = history_ledger(w)
    assert len(saved) == len(w.calls) == 2
    restart_history_worker(w, monkeypatch)
    w.order.write_text(json.dumps(w.config))
    w.heartbeat()
    assert history_ledger(w) == saved and len(w.calls) == 2


@pytest.mark.parametrize("expired", [False, True])
def test_history_restart_keeps_inflight_unknown_page_and_original_key(history_window, monkeypatch, expired):
    from functools import partial

    from app.ingest import egress

    w = history_window
    w.heartbeat()
    wires = []

    def interrupt(path, _value, _query, *, decimal):
        assert decimal
        wires.append(path)
        raise SystemExit("synthetic loss after transport entry")

    with monkeypatch.context() as fault:
        fault.setattr(egress, "mairui_get", partial(egress.mairui_get.func, transport=interrupt))
        with pytest.raises(SystemExit):
            w.heartbeat()
    before = history_ledger(w)
    reserved = next(row for row in before if row.stats.get("reserved") == 1)
    restart_history_worker(w, monkeypatch)
    if expired:
        w.stamp = dt.datetime.fromisoformat(w.config["expires_at"])
    for _ in range(4):
        w.heartbeat()
    after = history_ledger(w)
    same = next(row for row in after if row.idempotency_key == reserved.idempotency_key)
    assert len(wires) == 1 and not w.calls and len(after) == len(before) == 2
    assert (same.status, same.stats["reserved"], same.stats["settled"]) == ("halted", 1, 0)
    assert same.stats["plan"] == reserved.stats["plan"]
    print("restart_unknown: old_page_calls=1 repeated_calls=0 reserved=1 settled=0")


def seed_protected_history_attempt(w):
    from app.ingest.daily_bars_multiday import MultidayBatch, schedule

    with w.engine.begin() as c:
        # Model an old terminal attempt after the existing outbox approved other pages to run.
        approved = schedule(c, owner=OWNER, codes=CODES[:1], start=w.start, end=w.end,
                            batch=MultidayBatch("EARLIER", 1), now=w.stamp, apply=True,
                            grant_reader=lambda _: w.active)
        assert approved.enqueued == 1
        run_id, stats = c.execute(select(pipeline_runs.c.id, pipeline_runs.c.stats)).one()
        c.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(
            status="failed", error="daily_bars_network", finished_at=w.stamp,
            stats={**stats, "plan": [[CODES[0], str(w.start), str(w.end)]],
                   "reserved": 1, "settled": 0},
        ))
        c.execute(update(outbox).values(status="failed", error_code="daily_bars_network",
                                        attempted_at=w.stamp, finished_at=w.stamp))
    old, = history_ledger(w)
    return old


def test_history_advances_disjoint_pages_after_a_protected_attempt(history_window):
    w = history_window
    old = seed_protected_history_attempt(w)
    for _ in range(8):
        w.heartbeat()
    saved = history_ledger(w)
    assert len(saved) == 3 and old in saved
    assert sorted(w.calls) == [
        (fetcher.history_path(code), w.start, w.end) for code in CODES[1:3]
    ]
    assert all(row.status == "done" for row in saved if row != old)
    print("protected_old_unchanged=1 historical_calls_for_old=0 independent_pages_settled=2")


@pytest.mark.parametrize("had_active_batch", [False, True])
def test_history_protected_gap_waits_without_full_pool_scan(history_window, monkeypatch,
                                                           had_active_batch):
    import json

    from app.ingest import daily_bars_multiday

    w = history_window
    if not had_active_batch:
        w.order.write_text(json.dumps({**w.config, "codes": CODES[:2]}))
        with w.engine.begin() as c:
            c.execute(update(securities).where(securities.c.code == CODES[1]).values(list_date=w.day))
    old = seed_protected_history_attempt(w)
    schedule = daily_bars_multiday.schedule
    scans = []

    def observed_schedule(*a, **kw):
        result = schedule(*a, **kw)
        scans.append(result)
        return result

    monkeypatch.setattr(daily_bars_multiday, "schedule", observed_schedule)
    for _ in range(5):
        w.heartbeat()
    before = len(scans)
    saved = history_ledger(w)
    restart_history_worker(w, monkeypatch)
    for _ in range(4):
        w.heartbeat()
    with w.engine.connect() as c:
        busy = c.scalars(select(pipeline_runs.c.id).where(
            pipeline_runs.c.kind == "daily_batch", pipeline_runs.c.status == "running",
        )).all()
    print(f"protected_wait: prior_batch={had_active_batch} repeated_scans={len(scans) - before} "
          f"active_parents={len(busy)} missing={scans[-1].missing} protected={scans[-1].protected}")
    assert len(scans) == before and not busy
    state = history_progress(w)
    assert (state.status, state.error) == ("partial", "daily_bars_history_protected_gaps")
    assert (state.stats["missing"], state.stats["protected"]) == (2, 2)
    assert state.stats["registered"] == (2 if had_active_batch else 0)
    assert history_ledger(w) == saved and old in saved

    w.stamp = dt.datetime.fromisoformat(state.stats["recheck_at"])
    w.heartbeat()
    assert len(scans) == before + 1
    new_check = dt.datetime.fromisoformat(history_progress(w).stats["recheck_at"])
    assert w.stamp < new_check and new_check - w.stamp <= dt.timedelta(minutes=30)
    w.heartbeat()
    assert len(scans) == before + 1 and history_ledger(w) == saved

    with w.engine.begin() as c:
        c.execute(insert(daily_bars), [
            {"code": CODES[0], "trade_date": day, "adj_type": "none", "open": 8, "high": 8, "low": 8,
             "close": 8, "volume": 100, "amount": 800, "source": "mairui", "fetched_at": w.stamp,
             "source_licence_id": w.active.licence_id, "is_suspended": False}
            for day in (w.start, w.end)
        ])
        if not had_active_batch:
            c.execute(update(securities).where(securities.c.code == CODES[1])
                      .values(list_date=w.start))
    w.stamp = new_check
    w.heartbeat()
    assert len(scans) == before + 2 and old in history_ledger(w)
    if not had_active_batch:
        pending = history_progress(w)
        assert (pending.status, pending.error) == ("partial", "daily_bars_history_batch_registered")
        assert len(history_ledger(w)) == 2 and history_publish_busy(w)[0] == 1
        w.heartbeat()
        assert history_progress(w).stats["registered"] == 1
    final = history_progress(w)
    assert final.status == "ok" and final.stats["missing"] == final.stats["protected"] == 0
    assert old in history_ledger(w) and len(w.calls) == (2 if had_active_batch else 1)


@pytest.mark.parametrize("slow", ["many_steps", "single_statement"])
def test_history_slow_planning_rolls_back_and_can_retry(history_window, monkeypatch, slow):
    from app.ingest import daily_bars_multiday, daily_history_continuation

    w = history_window
    schedule = daily_bars_multiday.schedule
    ticks = [0.0]
    entered = []

    def slow_schedule(conn, *a, **kw):
        result = schedule(conn, *a, **kw)
        entered.append(result.enqueued)
        if slow == "many_steps":
            ticks[0] = 7.0
        else:
            conn.execute(text("SELECT pg_sleep(0.6)"))
        return result

    with monkeypatch.context() as fault:
        fault.setattr(daily_bars_multiday, "schedule", slow_schedule)
        fault.setattr(daily_history_continuation, "monotonic", lambda: ticks[0], raising=False)
        if slow == "single_statement":
            fault.setattr(daily_history_continuation, "PLANNING_BUDGET_S", 0.5, raising=False)
        w.heartbeat()
    print(f"slow_plan: {slow} staged={entered} committed={len(history_ledger(w))}")
    assert entered == [2] and not history_ledger(w) and not w.calls
    w.heartbeat()
    assert len(history_ledger(w)) == 2


@pytest.mark.parametrize("time_of_day", [dt.time(14, 58), dt.time(9, 29, 55)])
def test_history_planner_does_not_scan_at_live_slot(history_window, monkeypatch, time_of_day):
    import time

    from app.ingest import daily_bars_multiday

    w = history_window
    w.stamp = dt.datetime.combine(w.day, time_of_day, w.stamp.tzinfo)
    w.settings = w.settings.model_copy(update={"realtime_quotes_source": "mairui"})
    monkeypatch.setattr(ingest, "time", SimpleNamespace(time=lambda: w.stamp.timestamp(),
                                                        monotonic=time.monotonic))
    # The existing resident test clock replaces datetime; keep the real fromtimestamp method.
    monkeypatch.setattr(ingest.dt.datetime, "fromtimestamp", dt.datetime.fromtimestamp, raising=False)
    scans = []
    with monkeypatch.context() as watch:
        watch.setattr(daily_bars_multiday, "schedule", lambda *a, **kw: scans.append(1))
        w.heartbeat()
    assert not scans and not w.calls and not history_ledger(w)


def test_history_withdrawal_stops_next_registration(history_window):
    w = history_window
    w.heartbeat()
    first = history_ledger(w)
    assert len(first) == 2
    w.order.unlink()
    w.heartbeat()
    busy_with_pending_page = history_publish_busy(w)
    assert busy_with_pending_page[0] == 1
    for _ in range(5):
        w.heartbeat()
    settled = history_ledger(w)
    assert len(settled) == len(w.calls) == 2
    assert {row.idempotency_key for row in settled} == {row.idempotency_key for row in first}
    assert all(row.status == "done" for row in settled)
    finished = history_progress(w)
    assert (finished.status, finished.error) == ("partial", "daily_bars_history_batch_registered")
    assert (
        finished.stats["registered"], finished.stats["batches"], finished.stats["max_calls"],
    ) == (2, 1, 3)
    settled_busy = history_publish_busy(w)
    print(f"withdrawn: before={busy_with_pending_page} after={settled_busy} registered=2 settled=2")
    assert settled_busy == (0, 0, 0, 0, 0, 0)


def test_history_holiday_with_complete_coverage_stops_without_registration(history_window):
    import json

    w = history_window
    holidays = (w.end + dt.timedelta(days=1), w.end + dt.timedelta(days=2))
    first_open = holidays[-1] + dt.timedelta(days=1)
    w.stamp = dt.datetime.combine(first_open, NOW.time(), NOW.tzinfo)
    w.active = replace(w.active, start=w.stamp - dt.timedelta(days=1),
                       end=w.stamp + dt.timedelta(days=1))
    w.order.write_text(json.dumps({
        **w.config, "end": str(holidays[-1]), "not_before": w.active.start.isoformat(),
        "expires_at": w.active.end.isoformat(),
    }))
    with w.engine.begin() as c:
        c.execute(insert(trading_calendar), [{"date": day, "is_open": False} for day in holidays])
        c.execute(insert(daily_bars), [
            {"code": code, "trade_date": day, "adj_type": "none", "open": 8, "high": 8, "low": 8,
             "close": 8, "volume": 100, "amount": 800, "source": "mairui", "fetched_at": w.stamp,
             "source_licence_id": w.active.licence_id, "is_suspended": False}
            for code in CODES[:3] for day in (w.start, w.end)
        ])
    for _ in range(4):
        w.heartbeat()
    progress = history_progress(w)
    assert progress.status == "ok"
    assert progress.stats["missing"] == progress.stats["registered"] == 0
    assert not history_ledger(w) and not w.calls
    print("holiday_resume_existing_coverage=6 missing=0 registered=0 wire=0")


@pytest.mark.parametrize("change", ["expires", "withdraws", "old_receipt_withdraws"])
def test_history_authorization_change_during_planning_rolls_back(history_window, monkeypatch, change):
    import json

    from app.ingest import daily_bars_multiday

    w = history_window
    deadline = w.stamp + dt.timedelta(seconds=1)
    w.order.write_text(json.dumps({**w.config, "expires_at": deadline.isoformat()}))
    schedule = daily_bars_multiday.schedule
    planned = []

    def plan_then_change(*a, **kw):
        result = schedule(*a, **kw)
        planned.append(result.enqueued)
        if change == "expires":
            w.stamp = deadline
        elif change == "withdraws":
            w.order.unlink()
        else:
            w.active = None
        return result

    monkeypatch.setattr(daily_bars_multiday, "schedule", plan_then_change)
    w.heartbeat()
    assert planned == [2] and not history_ledger(w) and not w.calls


@pytest.mark.parametrize("raw", [b"[", b" " * 131073, b"[]", b"{}"])
def test_history_order_rejects_unusable_contents(tmp_path, monkeypatch, raw):
    from app.ingest.daily_history_continuation import _read_order

    order = tmp_path / "order.json"
    order.write_bytes(raw)
    monkeypatch.setattr(fetcher, "_receipt_permission_ok", lambda _: True)
    assert _read_order(order) is None
