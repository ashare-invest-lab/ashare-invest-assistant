"""Fictional completed and uncertain observations on a disposable PostgreSQL."""

import uuid

import pytest
from app.aggregates.market_overview import _daily_rows
from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, quotes_snapshot, securities
from app.db.tables.ops import ingest_request_log as requests
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_reference_audit
from app.ingest.daily_bars_multiday import MultidayBatch, schedule
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import insert, select, update

from tests.backend.unit.test_daily_bars_gapfill import CODES, LICENCE, NOW, OWNER, world  # noqa: F401
from tests.backend.unit.test_daily_bars_multiday import tick
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

DAY = NOW.date()
CLOSE = NOW.replace(hour=15, minute=0)
EMPTY = NOW.replace(hour=17, minute=15)
OBSERVED = NOW.replace(hour=18, minute=30)


def plan(w, *, tag="FIX", opt_in=True, apply=False):
    with w.engine.begin() as conn:
        return schedule(
            conn,
            owner=OWNER,
            codes=CODES[:3],
            start=DAY,
            end=DAY,
            batch=MultidayBatch(tag, 2, 1, opt_in),
            now=NOW,
            apply=apply,
            grant_reader=lambda _: w.grant,
        )


@pytest.fixture
def evidence(world):  # noqa: F811
    w = world
    batch = uuid.uuid4()
    with w.engine.begin() as conn:
        conn.execute(update(securities).values(list_date=DAY))
        assert (
            enqueue(
                conn,
                user_id=OWNER,
                trade_date=DAY,
                now=EMPTY,
                grant_reader=lambda _: w.grant,
            )
            == 1
        )
        parent = conn.execute(select(outbox)).mappings().one()
        conn.execute(
            update(outbox).values(status="done", attempted_at=EMPTY, finished_at=EMPTY)
        )
        conn.execute(
            update(pipeline_runs).values(
                status="partial",
                finished_at=EMPTY,
                stats={
                    "plan": [[c, str(DAY), str(DAY)] for c in CODES[:2]],
                    "reserved": 2,
                    "settled": 2,
                    "target_results": [
                        {
                            "code": c,
                            "trade_date": str(DAY),
                            "missing_reason": "empty_response",
                        }
                        for c in CODES[:2]
                    ],
                },
            )
        )
        for code in CODES[:2]:
            key = f"transport:{parent['id']}:{code}:{DAY}:{DAY}:{uuid.uuid4()}"
            conn.execute(
                insert(requests).values(
                    id=uuid.uuid5(uuid.NAMESPACE_URL, key),
                    dedup_key=key,
                    requester="ingest",
                    priority="P1",
                    dataset="daily_bars",
                    endpoint_key="daily_bars.history",
                    status="done",
                    http_status=200,
                    licence_id=LICENCE,
                    requested_at=EMPTY,
                    finished_at=EMPTY,
                    symbols_count=1,
                )
            )
        conn.execute(
            insert(requests).values(
                id=batch,
                dedup_key=str(batch),
                requester="market.close",
                priority="P0",
                dataset="quotes_snapshot",
                endpoint_key="mairui.ssjy_all",
                status="done",
                http_status=200,
                licence_id=LICENCE,
                requested_at=OBSERVED,
                finished_at=OBSERVED,
                symbols_count=3,
            )
        )
        for code in CODES[:3]:
            conn.execute(
                insert(quotes_snapshot).values(
                    code=code,
                    ts=CLOSE,
                    fetched_at=OBSERVED,
                    source="mairui",
                    source_licence_id=LICENCE,
                    price=6,
                    volume=200,
                    amount=1200,
                    batch_id=batch,
                    payload={"endpoint": "mairui.ssjy_all"},
                )
            )
    return w


@pytest.mark.parametrize("has_local_reference", [False, True])
def test_only_two_confirmed_empties_reach_formal_reader(evidence, monkeypatch, has_local_reference):
    w = evidence
    if has_local_reference:
        audit_dir = w.root / "audit"
        audit_dir.mkdir(mode=0o700)
        monkeypatch.setattr(daily_reference_audit, "AUDIT_DIR", audit_dir)
        with w.engine.begin() as conn:
            conn.execute(insert(daily_bars).values(
                code=CODES[0], trade_date=DAY, adj_type="none", open=6, high=6, low=6,
                close=6, volume=200, amount=1200, source="tdx_local",
            ))
            assert not _daily_rows(conn, (CODES[0],), LICENCE, DAY, NOW, exact_day=True)
    # Only the third, previously unattempted code is new under the ordinary policy.
    assert plan(w, opt_in=False).pages == 1
    assert plan(w, apply=True).enqueued == 2
    assert plan(w, tag="SECOND", apply=True).enqueued == 2
    for _ in range(4):
        tick(w)
    assert len(w.calls) == 2
    with w.engine.connect() as conn:
        rows = _daily_rows(conn, tuple(CODES[:3]), LICENCE, DAY, NOW, exact_day=True)
        assert {(row.code, row.close, row.volume) for row in rows} == {
            (code, 8, 100) for code in CODES[:2]
        }
    assert plan(w, tag="LATER").pages == 0


def test_unknown_or_stale_observation_blocks_even_after_queue(evidence):
    w = evidence
    assert plan(w, apply=True).enqueued == 2
    with w.engine.begin() as conn:
        conn.execute(
            update(requests)
            .where(requests.c.dedup_key.contains(CODES[0]))
            .values(status="queued", http_status=None, finished_at=None)
        )
        conn.execute(
            update(quotes_snapshot)
            .where(quotes_snapshot.c.code == CODES[1])
            .values(fetched_at=EMPTY)
        )
    assert plan(w, tag="NEW").pages == 0
    tick(w)
    tick(w)
    assert not w.calls


def test_second_empty_stays_charged_under_every_tag(evidence):
    w = evidence
    w.empty_response = True
    assert plan(w, apply=True).enqueued == 2
    tick(w)
    assert len(w.calls) == 1
    assert plan(w, tag="NEW").pages == 1
    tick(w)
    assert len(w.calls) == 2
    assert plan(w, tag="NEW").pages == 0


@pytest.mark.parametrize("status", [103, 429])
def test_upstream_stop_blocks_the_second_stock(evidence, status):
    w = evidence
    w.response_status = status
    assert plan(w, apply=True).enqueued == 2
    tick(w)
    tick(w)
    assert len(w.calls) == 1
