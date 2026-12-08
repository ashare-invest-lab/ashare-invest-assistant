"""K1 的虚构单格、数据库结果替身和内存入队回执。"""

import datetime as dt
from contextlib import nullcontext
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_bars_gapfill as gapfill
from app.ingest import daily_bars_gapfill_production as providers
from sqlalchemy.exc import MultipleResultsFound

from tests.backend.unit.test_daily_bars_gapfill import (
    CODES,
    DAY,
    LICENCE,
    NOW,
    OWNER,
    RID,
    automatic_item,
)


def bar(source, *, licence=LICENCE, suspended=False, fetched_at=NOW):
    values = {
        "source": source,
        "source_licence_id": licence,
        "fetched_at": fetched_at,
        "is_suspended": suspended,
        "open": 8,
        "high": 8,
        "low": 8,
        "close": 8,
        "volume": 0 if suspended else 1,
        "amount": 0 if suspended else 8,
    }
    return SimpleNamespace(**values, _mapping=values)


@pytest.fixture
def single_cell(monkeypatch):
    """授权范围、成员和上市条件均已证；扫描和点查共用同一物理行。"""

    def setup(code):
        cell = gapfill.DailyGap(OWNER, DAY, code, LICENCE, "fixture")
        codes, dates = frozenset([code]), frozenset([DAY])
        scope = providers.ApprovedScope(
            OWNER,
            LICENCE,
            cell.version,
            NOW,
            dates,
            codes,
            dates,
            frozen_holdings=codes,
        )

        def scopes(*_):
            return [scope]

        inputs = gapfill.GapfillInputs(
            scan=partial(providers.scan_n1, scopes=scopes),
            inspect_cell=partial(providers.inspect_cell, scopes=scopes),
            requested=Mock(return_value=set()),
            paused=lambda: False,
            quota=providers.quota_evidence,
        )
        conn, physical = Mock(), Mock()
        conn.begin_nested.side_effect = nullcontext
        conn.execute.side_effect = lambda stmt: (
            physical if daily_bars in stmt.get_final_froms() else []
        )
        conn.scalar.side_effect = lambda stmt: (
            True if trading_calendar in stmt.get_final_froms() else None
        )
        return cell, inputs, conn, physical

    monkeypatch.setattr(providers, "_open_days", lambda *_: {DAY: True})
    monkeypatch.setattr(providers, "_owner_status", lambda *_: None)
    monkeypatch.setattr(providers, "_listing", lambda *_: None)
    monkeypatch.setattr(providers.gaps, "_membership", lambda *_: (set(), True))
    monkeypatch.setattr(providers.gaps, "_minutes", lambda *_: {})
    monkeypatch.setattr(
        providers.recovery, "bar_status", lambda *_: "suspended_verified"
    )
    monkeypatch.setattr(gapfill, "prior_attempts", lambda *_: set())
    return setup


@pytest.mark.parametrize(
    ("code", "row", "status", "reason", "needed"),
    [
        (CODES[0], bar("mairui_snapshot"), "missing", "snapshot_fallback", True),
        (CODES[1], bar("mairui"), "complete", "final_original", False),
        (CODES[2], bar("mairui"), "complete", "final_original", False),
        (
            CODES[3],
            bar("mairui", suspended=True),
            "suspended_verified",
            "suspended_verified",
            False,
        ),
        (
            CODES[4],
            bar(None, licence=None),
            "undetermined",
            "daily_row_unreadable",
            None,
        ),
    ],
    ids=CODES,
)
def test_snapshot_queue_decision(
    code, row, status, reason, needed, single_cell, monkeypatch, tmp_path
):
    cell, inputs, conn, physical = single_cell(code)
    if code == CODES[2]:
        physical.one_or_none.return_value = bar("mairui_snapshot")
        assert inputs.classify(conn, NOW) == ({cell}, set(), 0)
        assert inputs.needed(conn, cell, RID, NOW) is True
    physical.one_or_none.return_value = row
    (obs,) = inputs.scan(conn, NOW)
    assert (obs.cell, obs.status, obs.reason) == (cell, status, reason)
    assert inputs.classify(conn, NOW) == (
        {cell} if needed else set(),
        set(),
        int(needed is None),
    )
    assert inputs.outstanding(conn, cell, RID, NOW) is (needed is True)
    assert inputs.needed(conn, cell, RID, NOW) is needed

    engine = Mock()
    engine.begin.side_effect = lambda: nullcontext(conn)
    monkeypatch.setattr(
        gapfill, "_discover", lambda _, inputs, now: inputs.classify(conn, now)
    )
    monkeypatch.setattr(gapfill, "single_egress", lambda _: nullcontext(object()))
    monkeypatch.setattr(gapfill, "booked_today", lambda *_: 0)
    monkeypatch.setattr(gapfill, "budget", lambda *_: 1)  # 虚构单格额度
    monkeypatch.setattr(consumer, "_halted", lambda *_: False)
    monkeypatch.setattr(consumer, "_pause", lambda *_: None)
    monkeypatch.setattr(consumer, "_authorized", lambda *_: True)
    monkeypatch.setattr(gapfill.daily_lists, "HALT", tmp_path / "shared-halt")
    monkeypatch.setattr(gapfill.fetcher, "history_path", lambda _: "/fixture")
    grant = gapfill.fetcher.DailyBarsGrant(
        OWNER, LICENCE, RID, NOW, NOW.replace(hour=22), "fixture"
    )
    enqueue = Mock(return_value=1)
    monkeypatch.setattr(gapfill.intents, "enqueue", enqueue)
    result = gapfill.enqueue_gaps(
        engine,
        inputs,
        grant_reader=lambda _: grant,
        clock=lambda: NOW,
        stop=tmp_path / "stop",
        halt=tmp_path / "halt",
    )
    assert result.scan_failed is False
    assert result.enqueued == enqueue.call_count == int(needed is True)
    if needed:
        assert enqueue.call_args.kwargs["codes"] == [code]


@pytest.mark.parametrize(
    "row",
    [
        bar("tdx_local", licence=None),
        bar("mairui_snapshot", licence=RID),
        bar("mairui_snapshot", licence=None),
        bar("other"),
        bar("mairui", licence=RID),
    ],
)
def test_unverified_source_stays_undetermined(single_cell, row):
    cell, inputs, conn, physical = single_cell(CODES[0])
    physical.one_or_none.return_value = row
    (obs,) = inputs.scan(conn, NOW)
    assert (obs.status, obs.reason) == ("undetermined", "daily_row_unreadable")
    assert inputs.classify(conn, NOW) == (set(), set(), 1)
    assert inputs.outstanding(conn, cell, None, NOW) is False


def test_snapshot_conflicting_evidence_and_multiple_rows(single_cell):
    cell, inputs, conn, physical = single_cell(CODES[0])
    physical.one_or_none.return_value = bar("mairui_snapshot")
    observations = inputs.scan(conn, NOW)
    observations.append(gapfill.Observation(cell, "complete", "final_original"))
    assert replace(inputs, scan=lambda *_: observations).classify(conn, NOW) == (
        set(),
        set(),
        1,
    )
    physical.one_or_none.side_effect = MultipleResultsFound()
    assert inputs.scan(conn, NOW) is None
    assert inputs.needed(conn, cell, RID, NOW) is None
    assert inputs.outstanding(conn, cell, RID, NOW) is None


@pytest.mark.parametrize("minute", [9, 10, 11])
def test_visible_snapshot_remains_missing_across_final_after(single_cell, minute):
    cell, inputs, conn, physical = single_cell(CODES[0])
    fetched = dt.datetime.combine(DAY, dt.time(17, minute), NOW.tzinfo)
    physical.one_or_none.return_value = bar("mairui_snapshot", fetched_at=fetched)
    assert inputs.classify(conn, NOW) == ({cell}, set(), 0)
    assert inputs.needed(conn, cell, RID, NOW) is True


def test_invisible_snapshot_cannot_release_physical_cell(single_cell):
    cell, inputs, conn, physical = single_cell(CODES[0])
    # 带可见性谓词的点查为空，库存复核仍看到晚一秒的物理行。
    future = bar("mairui_snapshot", fetched_at=NOW + dt.timedelta(seconds=1))
    physical.one_or_none.side_effect = [None, future]
    assert inputs.needed(conn, cell, RID, NOW) is None


@pytest.mark.parametrize("reserved", [False, True])
@pytest.mark.parametrize("source,licence", [
    ("mairui", LICENCE), ("tdx_local", None), ("mairui_snapshot", RID),
    ("mairui_snapshot", LICENCE),
])
def test_future_inventory_is_unknown_until_visible(single_cell, source, licence, reserved):
    cell, inputs, conn, physical = single_cell(CODES[0])
    inputs.requested.return_value = {cell.code} if reserved else set()
    stamp = NOW.astimezone(dt.UTC)
    physical.one_or_none.return_value = bar(source, licence=licence, fetched_at=stamp)
    assert inputs.outstanding(conn, cell, RID, NOW - dt.timedelta(microseconds=1)) is None
    can_fill = not reserved and source == "mairui_snapshot" and licence == LICENCE
    assert inputs.outstanding(conn, cell, RID, NOW) is can_fill


def test_outstanding_explicit_none_uses_utc_now(single_cell, monkeypatch):
    cell, inputs, conn, physical = single_cell(CODES[0])
    clock = Mock(wraps=dt)
    clock.UTC = dt.UTC
    clock.datetime.now.return_value = NOW.astimezone(dt.UTC)
    monkeypatch.setattr(gapfill, "dt", clock)
    physical.one_or_none.return_value = bar("mairui", fetched_at=NOW + dt.timedelta(seconds=1))
    assert inputs.outstanding(conn, cell, RID, None) is None
    clock.datetime.now.assert_called_once_with(dt.UTC)


@pytest.mark.parametrize(("current_only", "current_sent", "other_reserved", "expected"), [
    (False, False, False, False),
    (True, False, False, True),
    (True, True, False, False),
    (True, False, True, False),
    (True, True, True, False),
])
def test_snapshot_current_exclusion(
    single_cell, monkeypatch, current_only, current_sent, other_reserved, expected,
):
    cell, inputs, conn, physical = single_cell(CODES[0])
    physical.one_or_none.return_value = bar("mairui_snapshot")
    item = dict(automatic_item(), licence_owner=OWNER, status="running")
    rows = [item]
    if other_reserved:
        manual_key = item["idempotency_key"].split(":auto_gapfill=")[0]
        rows.append(dict(item, id=RID, idempotency_key=manual_key,
                         stats={"user_id": str(OWNER), "codes_filter": [cell.code]}))
    ledger = Mock()
    joined = Mock()
    joined.mappings.return_value = rows
    ledger.execute.side_effect = lambda stmt: (
        [] if ingest_request_log in stmt.get_final_froms() else joined
    )
    ledger.scalars.return_value = []
    monkeypatch.setattr(providers.recovery, "prior_attempts",
                        lambda *_: {cell.code} if current_sent else set())
    inputs = replace(inputs, requested=lambda _, owner, day, current: providers.requested_codes(
        ledger, owner, day, current, originals=lambda *_: set(),
    ))
    current = item["id"] if current_only else None
    assert inputs.outstanding(conn, cell, current, NOW) is expected


def test_snapshot_keeps_existing_reservations(single_cell, monkeypatch):
    cell, inputs, conn, physical = single_cell(CODES[0])
    physical.one_or_none.return_value = bar("mairui_snapshot")
    inputs.requested.return_value = {cell.code}
    assert inputs.needed(conn, cell, RID, NOW) is False
    inputs.requested.assert_called_once_with(conn, OWNER, DAY, RID)
    inputs.requested.return_value = set()
    monkeypatch.setattr(gapfill, "prior_attempts", lambda *_: {cell.code})
    assert inputs.needed(conn, cell, RID, NOW) is False
