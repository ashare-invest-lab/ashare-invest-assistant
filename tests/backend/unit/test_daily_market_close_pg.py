"""Natural beat, worker, shared ingest and fake vendor over isolated PG and Redis."""

import datetime as dt
import uuid
from dataclasses import replace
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
from sqlalchemy import delete, insert, select, update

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
    monkeypatch.setattr(cli, "_engine", lambda _: w.engine)
    assert cli.main(["--day", str(w.day)]) == 0
    report = json.loads(capsys.readouterr().out)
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
