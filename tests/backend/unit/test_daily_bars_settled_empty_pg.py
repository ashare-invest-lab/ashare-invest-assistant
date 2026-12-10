"""Fictional completed and uncertain observations on a disposable PostgreSQL."""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from app.aggregates.market_overview import _daily_rows
from app.db.tables.daily_bars import outbox, retry_registry
from app.db.tables.market import daily_bars, quotes_snapshot, securities
from app.db.tables.ops import ingest_request_log as requests
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_reference_audit
from app.ingest.daily_bars_multiday import MultidayBatch, schedule
from app.ingest.daily_bars_plan import DailyBarsPlanError
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import delete, insert, select, update

from tests.backend.unit.test_daily_bars_gapfill import CODES, LICENCE, NOW, OWNER, world  # noqa: F401
from tests.backend.unit.test_daily_bars_multiday import saved, tick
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
def recover_503(w, *, code=CODES[0], tag="KNOWN-503", apply=False):
    with w.engine.begin() as conn:
        return schedule(
            conn, owner=OWNER, codes=[code], start=DAY, end=DAY,
            batch=MultidayBatch(tag, 1, 1, recheck_settled_503=True),
            now=w.stamp, apply=apply, grant_reader=lambda _: w.grant,
        )


@pytest.fixture
def cleared_503(world):  # noqa: F811
    w = world
    # All rows, licences and transport responses in this fixture are fictional.
    original = [
        (503, None, 1, "unknown_response"),
        (None, "uncertain_network_result", 0, "network"),
        (200, "103", 1, "ip_limited"),
        (429, None, 1, "ip_limited"),
        (None, "incomplete_response", 0, "network"),
    ]
    with w.engine.begin() as conn:
        conn.execute(update(securities).values(list_date=DAY))
        assert schedule(
            conn, owner=OWNER, codes=CODES, start=DAY, end=DAY,
            batch=MultidayBatch("ORIGINAL", len(CODES), 1), now=EMPTY,
            apply=True, grant_reader=lambda _: w.grant,
        ).enqueued == len(CODES)
        for (item, stats), code, evidence in zip(
            conn.execute(select(outbox.c.id, pipeline_runs.c.stats).join_from(outbox, pipeline_runs)
                         .order_by(pipeline_runs.c.stats["codes_filter"][0].astext)),
            CODES, original, strict=True,
        ):
            http, business, settled, classification = evidence
            conn.execute(update(outbox).where(outbox.c.id == item).values(
                status="failed", error_code="daily_bars_halt_cleared",
                attempted_at=EMPTY, finished_at=EMPTY,
            ))
            conn.execute(update(pipeline_runs).where(
                pipeline_runs.c.id == select(outbox.c.pipeline_run_id).where(outbox.c.id == item).scalar_subquery(),
            ).values(status="failed", finished_at=EMPTY, stats={
                **stats, "plan": [[code, str(DAY), str(DAY)]], "reserved": 1, "settled": settled,
                "response": {"http_status": http, "classification": classification,
                             "business_code": business if http is not None else None,
                             "recognized_at": EMPTY.isoformat()},
            }))
            key = f"transport:{item}:{code}:{DAY}:{DAY}:{uuid.uuid4()}"
            conn.execute(insert(requests).values(
                id=uuid.uuid5(uuid.NAMESPACE_URL, key), dedup_key=key, requester="ingest",
                priority="P2", dataset="daily_bars", endpoint_key="daily_bars.history",
                status="failed", http_status=http, mairui_code=business, licence_id=LICENCE,
                requested_at=EMPTY, finished_at=EMPTY, symbols_count=1,
            ))
    return w


def test_cleared_503_opens_only_one_new_intent_and_preserves_old_receipt(cleared_503):
    w = cleared_503
    w.stamp = NOW + timedelta(hours=7)
    with w.engine.connect() as conn:
        old_records = conn.execute(select(requests).order_by(requests.c.id)).all()
        old_intents = conn.execute(select(outbox).order_by(outbox.c.id)).all()
    assert recover_503(w).pages == 1
    barrier = Barrier(2)

    def enqueue_recovery(tag):
        barrier.wait(timeout=5)
        return recover_503(w, tag=tag, apply=True).enqueued

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(enqueue_recovery, ("KNOWN-503", "SECOND-TAG"))) == [0, 1]
    for code in CODES[1:]:
        assert recover_503(w, code=code, tag="OTHER-STATUS", apply=True).enqueued == 0
    tick(w)
    tick(w)
    assert len(w.calls) == 1 and CODES[0] in w.calls[0][0]
    with w.engine.connect() as conn:
        assert conn.execute(select(requests).where(requests.c.id.in_([row.id for row in old_records]))
                            .order_by(requests.c.id)).all() == old_records
        assert conn.execute(select(outbox).where(outbox.c.id.in_([row.id for row in old_intents]))
                            .order_by(outbox.c.id)).all() == old_intents
        assert [row.code for row in _daily_rows(conn, tuple(CODES), LICENCE, DAY, w.stamp, exact_day=True)] == [CODES[0]]
    assert recover_503(w, tag="THIRD-TAG").pages == 0


@pytest.mark.parametrize("obstacle", ["already_formal", "wrong_receipt_licence", "stop"])
def test_cleared_503_gate_is_rechecked_before_transport(cleared_503, obstacle):
    w = cleared_503
    assert recover_503(w, apply=True).enqueued == 1
    if obstacle == "stop":
        (w.root / "STOP").touch()
    else:
        with w.engine.begin() as conn:
            if obstacle == "already_formal":
                conn.execute(insert(daily_bars).values(
                    code=CODES[0], trade_date=DAY, adj_type="none", source="mairui",
                    source_licence_id=LICENCE, fetched_at=OBSERVED, is_suspended=False,
                    open=8, high=9, low=7, close=8, pre_close=8, volume=100, amount=800,
                ))
                assert _daily_rows(conn, (CODES[0],), LICENCE, DAY, NOW, exact_day=True)
            else:
                conn.execute(update(requests).where(requests.c.http_status == 503).values(
                    licence_id=None,
                ))
    tick(w)
    tick(w)
    assert not w.calls


@pytest.mark.parametrize(("cap", "page_days"), [(2, 1), (1, 2)])
def test_cleared_503_requires_one_call(cap, page_days):
    with pytest.raises(DailyBarsPlanError, match="daily_bars_503_single_call_only"):
        MultidayBatch("ONE-503", cap, page_days, recheck_settled_503=True)


# ------------------------------------------------- BE-RETRY-UNCERTAIN-1209 (class B1)
# The explicit retry of one code-day whose routine batch got an empty 200 answer
# (docs/tmux/BE-RETRY-UNCERTAIN-PLAN.md, plan 3.1 B1, section 4 B). The fixture's upstream is the
# fake wire of ``world``: nothing calls Mairui.


def retry(w, *, tag="RETRY", code=CODES[0], apply=False, now=NOW):
    """Schedule in the explicit retry mode; a refusal reaches the caller as DailyBarsPlanError."""
    with w.engine.begin() as conn:
        return schedule(
            conn, owner=OWNER, codes=[code], start=DAY, end=DAY,
            batch=MultidayBatch(tag, 1, 1, retry_failed_page=True), now=now, apply=apply,
            grant_reader=lambda _: w.grant,
        )


def registry(w):
    with w.engine.connect() as conn:
        return conn.execute(select(retry_registry)).mappings().all()


def whole_rows(w, outbox_id):
    """One outbox row with its run row and its wire rows, as one comparable text."""
    with w.engine.connect() as conn:
        item = dict(conn.execute(select(outbox).where(outbox.c.id == outbox_id)).mappings().one())
        run = dict(conn.execute(
            select(pipeline_runs).where(pipeline_runs.c.id == item["pipeline_run_id"])
        ).mappings().one())
        wires = [dict(row) for row in conn.execute(
            select(requests).where(
                requests.c.dedup_key.startswith(f"transport:{outbox_id}:", autoescape=True)
            ).order_by(requests.c.dedup_key)
        ).mappings()]
    return json.dumps([item, run, wires], sort_keys=True, default=str)


@pytest.mark.parametrize("observed", [True, False])
def test_retry_of_settled_routine_batch_sends_once_through_the_settled_exemption(evidence, observed):  # noqa: F811
    w = evidence
    code = CODES[0]
    if not observed:
        # Without a later close observation the retry is still allowed; only the audit differs.
        with w.engine.begin() as conn:
            conn.execute(delete(quotes_snapshot).where(quotes_snapshot.c.code == code))
    with w.engine.connect() as conn:
        parent = conn.scalar(select(outbox.c.id).where(outbox.c.batch_kind == "daily"))
    before = whole_rows(w, parent)
    # Plan 3.4: nothing earlier than 60 seconds after the routine batch finished (17:15).
    with pytest.raises(DailyBarsPlanError, match="^daily_bars_multiday_retry_too_early$"):
        retry(w, now=EMPTY + timedelta(seconds=59))
    assert not registry(w)
    proof = "later_close" if observed else "none"
    plan = retry(w)
    assert (plan.missing, plan.pages, plan.enqueued) == (1, 1, 0)
    assert (plan.retry_class, plan.retry_evidence) == ("settled_empty", proof)
    assert not registry(w)
    assert retry(w, apply=True).enqueued == 1
    slot, = registry(w)
    with w.engine.connect() as conn:
        intent = conn.execute(select(outbox.c.id, outbox.c.pipeline_run_id).where(
            outbox.c.batch_kind == "backfill")).mappings().one()
        ledger = conn.scalar(select(pipeline_runs.c.stats).where(
            pipeline_runs.c.id == intent["pipeline_run_id"]))
    assert (slot["parent_outbox_id"], slot["retry_outbox_id"]) == (parent, intent["id"])
    assert (slot["retry_class"], slot["parent_kind"], slot["evidence"], slot["tag"]) == (
        "settled_empty", "routine_batch", proof, "RETRY")
    assert (slot["re_registrations"], slot["registered_at"]) == (0, NOW)
    assert ledger["retry"] == {
        "parent": str(parent), "class": "settled_empty", "parent_kind": "routine_batch",
        "evidence": proof, "registered_at": NOW.isoformat(),
    }
    assert not w.calls
    # B: check_page() passes through the settled exemption and the one call goes out.
    assert tick(w) == 1 and tick(w) == 0
    assert len(w.calls) == 1
    assert saved(w) == {(code, DAY)}
    assert whole_rows(w, parent) == before
    with pytest.raises(DailyBarsPlanError, match="^daily_bars_multiday_retry_already_registered$"):
        retry(w, tag="RETRY-2", apply=True)
    assert len(registry(w)) == 1


def test_retry_slot_of_a_routine_batch_is_one_for_the_whole_batch(evidence):  # noqa: F811
    """The slot is the parent's outbox row (plan 3.2), so a routine batch holds exactly one."""
    w = evidence
    assert retry(w, tag="RETRY", code=CODES[0], apply=True).enqueued == 1
    assert tick(w) == 1 and tick(w) == 0
    with pytest.raises(DailyBarsPlanError, match="^daily_bars_multiday_retry_already_registered$"):
        retry(w, tag="RETRY-B", code=CODES[1], apply=True)
    assert len(registry(w)) == 1
    assert saved(w) == {(CODES[0], DAY)}


@pytest.mark.parametrize("change", ["wire_status", "wire_licence", "unsettled"])
def test_retry_refuses_a_routine_batch_whose_proof_is_broken(evidence, change):  # noqa: F811
    w = evidence
    with w.engine.begin() as conn:
        if change == "wire_status":
            conn.execute(update(requests).where(
                requests.c.dedup_key.contains(f":{CODES[0]}:{DAY}:{DAY}:", autoescape=True)
            ).values(status="failed"))
        elif change == "wire_licence":
            conn.execute(update(requests).where(
                requests.c.dedup_key.contains(f":{CODES[0]}:{DAY}:{DAY}:", autoescape=True)
            ).values(licence_id=uuid.UUID(int=91)))
        else:
            conn.execute(update(pipeline_runs).values(
                stats=pipeline_runs.c.stats.concat({"settled": 1})))
    # E for B1: every check of confirmed_empty() except the later-close one is kept.
    with pytest.raises(DailyBarsPlanError, match="^daily_bars_multiday_retry_parent_unverified$"):
        retry(w, apply=True)
    assert not registry(w) and not w.calls
