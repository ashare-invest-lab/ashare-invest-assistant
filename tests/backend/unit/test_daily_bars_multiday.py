"""Full history runs through the real daily outbox, shared egress and an isolated PG."""

import datetime as dt
import socket
from functools import partial

import pytest
from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import egress
from app.ingest.daily_bars_multiday import MultidayBatch, missing_runs, schedule
from app.ingest.daily_bars_plan import DailyBarsPlanError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from tests.backend.unit.test_daily_bars_gapfill import CODES, NOW, OWNER, world  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

FIRST = dt.date(2025, 12, 22)
CALENDAR = tuple(FIRST + dt.timedelta(days=i) for i in range(18))
HOLIDAYS = {dt.date(2026, 1, 1), dt.date(2026, 1, 2)}
DAYS = tuple(day for day in CALENDAR if day.weekday() < 5 and day not in HOLIDAYS)


def test_calendar_segments_do_not_bridge_existing_bars():
    assert list(missing_runs(DAYS, set(DAYS) - {DAYS[4]})) == [DAYS[:4], DAYS[5:]]


def test_batch_approval_has_a_per_tag_ceiling_without_a_default_daily_ceiling():
    assert MultidayBatch("EDGE", 500).daily_max_calls is None
    with pytest.raises(DailyBarsPlanError, match="daily_bars_multiday_cap_invalid"):
        MultidayBatch("OVER", 501)


@pytest.fixture
def market(world, monkeypatch):  # noqa: F811
    w = world
    with w.engine.begin() as conn:
        conn.execute(update(securities).values(list_date=FIRST))
        conn.execute(
            insert(trading_calendar),
            [{"date": day, "is_open": day in DAYS} for day in CALENDAR],
        )
    connect = socket.socket.connect

    def loopback(sock, address):
        if isinstance(address, tuple):
            assert address[0] in ("127.0.0.1", "::1")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback)
    w.omit = set()
    w.extra = []
    w.snapshot = False
    original = egress.mairui_get.func  # world substituted only its transport

    def wire(path, secret, query, *, decimal):
        assert (
            decimal and path.startswith("/hsstock/history/") and path.endswith("/d/n/")
        )
        code = path.split("/")[3]
        start, end = (
            dt.date.fromisoformat(part.split("=")[1]) for part in query[1:].split("&")
        )
        w.calls.append((code, start, end))
        if w.snapshot:
            return 200, [{"dm": code, "p": 10, "t": "15:00:00"}]
        returned = [d for d in DAYS if start <= d <= end and d not in w.omit] + w.extra
        return 200, [
            {
                "t": d.isoformat(),
                "o": 10,
                "h": 10,
                "l": 10,
                "c": 10,
                "pc": 10,
                "v": 1,
                "a": 10,
                "sf": 0,
            }
            for d in reversed(returned)
        ]

    monkeypatch.setattr(egress, "mairui_get", partial(original, transport=wire))
    return w


def queue(
    w, *, codes=None, page=20, cap=10, tag="MULTI", days=DAYS, apply=True, day_cap=100
):
    with w.engine.begin() as conn:
        counts = schedule(
            conn,
            owner=OWNER,
            codes=codes or CODES[:1],
            start=days[0],
            end=days[-1],
            batch=MultidayBatch(tag, cap, page, day_cap),
            now=NOW,
            apply=apply,
            grant_reader=lambda _: w.grant,
        )
        return counts.missing, counts.pages, counts.enqueued


def tick(w):
    return consumer.tick(
        w.engine,
        grant_reader=lambda _: w.grant,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
        transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
        paused_check=lambda: bool(w.client.exists(w.key)),
    )


def ledger(w):
    with w.engine.connect() as conn:
        return conn.execute(
            select(outbox.c.status, outbox.c.error_code, pipeline_runs.c.stats)
            .join_from(outbox, pipeline_runs)
            .order_by(outbox.c.created_at)
        ).all()


def saved(w):
    with w.engine.connect() as conn:
        return set(conn.execute(select(daily_bars.c.code, daily_bars.c.trade_date)))


def test_twelve_sessions_cross_year_one_request_and_replay(market):
    w = market
    assert len(DAYS) == 12
    assert queue(w, apply=False) == (12, 1, 0)
    assert queue(w) == (12, 1, 1)
    assert queue(w) == (12, 1, 0)
    assert not w.calls
    w.extra = [FIRST - dt.timedelta(days=1), dt.date(2025, 12, 27)]
    assert tick(w) == 1
    assert w.calls == [(CODES[0], DAYS[0], DAYS[-1])]
    assert saved(w) == {(CODES[0], d) for d in DAYS}
    (row,) = ledger(w)
    assert row.stats["outside_rows"] == 2
    assert row.stats["received_bounds"] == [[str(DAYS[0]), str(DAYS[-1])]]
    assert queue(w) == (0, 0, 0) and tick(w) == 0


def test_short_page_records_gaps_and_rescan_only_queries_missing(market):
    w = market
    w.omit = {DAYS[0], DAYS[4], DAYS[-1]}
    assert queue(w) == (12, 1, 1) and tick(w) == 1
    (row,) = ledger(w)
    assert row.stats["missing"] == 3 and len(saved(w)) == 9
    assert row.stats["received_bounds"] == [[str(DAYS[1]), str(DAYS[-2])]]
    assert row.stats["missing_intervals"] == [
        [str(day), str(day)] for day in sorted(w.omit)
    ]
    assert queue(w) == (3, 3, 3)
    w.omit.clear()
    for _ in range(3):
        assert tick(w) == 1
    assert tick(w) == 0 and len(saved(w)) == 12
    assert sorted(w.calls[1:]) == [
        (CODES[0], d, d) for d in (DAYS[0], DAYS[4], DAYS[-1])
    ]


def test_full_pages_continue_and_short_page_stops_before_the_tail(market):
    w = market
    assert queue(w, page=5) == (12, 3, 1)
    w.omit = {DAYS[6]}
    assert tick(w) == 1
    assert w.calls == [(CODES[0], DAYS[0], DAYS[4]), (CODES[0], DAYS[5], DAYS[9])]
    (row,) = ledger(w)
    assert row.stats["missing"] == 3
    assert len(saved(w)) == 9
    assert tick(w) == 0


def test_budget_shared_by_symbols_stops_before_next_page(market):
    w = market
    assert queue(w, codes=CODES[:2], page=5, cap=4) == (24, 6, 2)
    assert tick(w) == tick(w) == 1
    assert tick(w) == 0
    rows = ledger(w)
    assert len(w.calls) == 4
    assert sorted(sum(c == code for c, _, _ in w.calls) for code in CODES[:2]) == [1, 3]
    assert (
        sum(r.stats["reserved"] for r in rows)
        == sum(r.stats["settled"] for r in rows)
        == 4
    )
    assert all(r.status in {"failed", "done"} for r in rows)
    assert {r.error_code for r in rows} == {None, "daily_bars_call_cap_reached"}
    assert len(saved(w)) == 17


def test_unknown_page_size_paused_key_and_snapshot(market):
    w = market
    with pytest.raises(ValueError, match="daily_bars_history_page_size_unverified"):
        queue(w, page=None)
    assert not ledger(w) and not w.calls
    queue(w)
    w.client.set(w.key, "1")
    assert tick(w) == 0 and not w.calls
    w.client.delete(w.key)
    w.snapshot = True
    assert tick(w) == 1
    assert len(w.calls) == 1
    assert not saved(w)
    (row,) = ledger(w)
    assert row.status == "halted" and row.error_code == "daily_bars_payload_invalid"
    assert row.stats["reserved"] == row.stats["settled"] == 1


def test_two_tags_share_daily_budget_and_unknown_listing_is_not_sent(market):
    w = market
    assert queue(w, codes=CODES[:1], page=2, days=DAYS[:4], day_cap=3) == (4, 2, 1)
    assert tick(w) == 1 and len(w.calls) == 2
    assert queue(
        w, codes=CODES[1:2], page=2, days=DAYS[:4], day_cap=3, tag="SECOND"
    ) == (4, 2, 1)
    assert tick(w) == 1
    assert len(w.calls) == 3 and len(saved(w)) == 6
    assert "daily_bars_daily_cap_reached" in [r.error_code for r in ledger(w)]
    assert queue(w, codes=CODES[2:3], tag="THIRD", day_cap=None) == (12, 1, 0)
    with w.engine.begin() as conn:
        conn.execute(
            update(securities)
            .where(securities.c.code == CODES[-1])
            .values(list_date=None)
        )
    assert queue(w, codes=CODES[-1:], tag="LAST", day_cap=3) == (0, 0, 0)
    assert tick(w) == 0 and len(w.calls) == 3


def test_protected_window_and_stop_hold_until_normal_send(market):
    w = market
    assert queue(w, days=DAYS[:2], codes=CODES[:2]) == (4, 2, 2)
    w.stamp = NOW.replace(hour=17, minute=15)
    assert tick(w) == 0 and not w.calls
    w.stamp = NOW
    for stop in (w.root / "STOP", w.root / "listed-halt", w.root / "shared-halt"):
        stop.touch()
        assert tick(w) == 0 and not w.calls
        stop.unlink()
    assert tick(w) == tick(w) == 1
    assert len(w.calls) == 2 and len(saved(w)) == 4
    assert queue(w, days=DAYS[:2], codes=CODES[:2]) == (0, 0, 0)


def test_cli_plans_and_enqueues_without_http(market, monkeypatch, tmp_path, capsys):
    from types import SimpleNamespace

    from app.cli import daily_bars_multiday as cli
    from app.cli.__main__ import main

    w = market
    monkeypatch.setattr(
        cli, "Settings", lambda: SimpleNamespace(daily_bars_source="mairui")
    )
    monkeypatch.setattr(cli, "_engine", lambda _: w.engine)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: w.grant)
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    listed = tmp_path / "fictional-list.txt"
    listed.write_text(CODES[0], encoding="utf-8")
    args = [
        "daily-bars-multiday",
        "--owner",
        str(OWNER),
        "--start",
        str(DAYS[0]),
        "--end",
        str(DAYS[-1]),
        "--codes-file",
        str(listed),
        "--max-calls",
        "3",
        "--daily-max-calls",
        "10",
        "--tag",
        "CLI",
    ]
    assert main(args) == 0
    preview = capsys.readouterr().out
    assert (
        "estimated_pages=1" in preview
        and "page_days=250 provider_page_limit=未验证" in preview
    )
    assert main([*args, "--page-days", "0"]) == 1
    assert "daily_bars_history_page_size_unverified" in capsys.readouterr().out
    assert main([*args, "--page-days", "6"]) == 0 and not ledger(w)
    assert "estimated_pages=2" in capsys.readouterr().out
    assert main([*args, "--page-days", "6", "--apply"]) == 0 and len(ledger(w)) == 1
    assert not w.calls


def test_cumulative_ledger_with_unsettled_wire_charge_refuses_next_batch(market):
    w = market
    queue(w, codes=CODES[:1], days=DAYS[:2])
    assert tick(w) == 1
    with w.engine.begin() as conn:
        conn.execute(
            update(pipeline_runs).values(
                stats=pipeline_runs.c.stats.concat({"settled": 0})
            )
        )
    assert queue(w, codes=CODES[1:2], tag="DIFFERENT") == (12, 1, 0)
    assert tick(w) == 0 and len(w.calls) == 1


def test_pending_high_priority_yields_with_no_history_request(market):
    from app.ingest import runtime
    from app.ingest.state import Priority

    from tests.backend.unit.test_daily_bars_gapfill import LICENCE

    w = market
    queue(w, days=DAYS[:2])
    core = runtime.get_ingest_core()
    core.scheduler.submit(LICENCE, Priority.P0, object())
    assert tick(w) == 0 and not w.calls
    core.scheduler.drop_licence(LICENCE)
    assert tick(w) == 1 and len(w.calls) == 1
