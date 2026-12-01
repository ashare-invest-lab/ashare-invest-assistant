"""Fictional rows and licence UUIDs in a disposable loopback test database."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Engine, insert, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.db.tables.accounts import (
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    import_batches,
)
from app.db.tables.licences import user_data_licences
from app.db.tables.market import minute_bars, securities, trading_calendar
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import egress
from app.ingest import minute_bars_history as history
from app.ingest import minute_bars_today as today
from tests.backend.unit.test_minute_bars_history import (
    CALENDAR,
    CODE,
    FRI,
    NOW,
    TUE,
    WED,
    end,
    fake_history_egress,
    item_for,
    response_row,
)
from tests.backend.unit.test_minute_bars_today import LICENCE, USER, block_live_io
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg as isolated_pg


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    block_live_io(monkeypatch, tmp_path)
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if configured:
        try:
            url = make_url(configured)
        except ArgumentError:
            pytest.fail("history requires a loopback PostgreSQL URL", pytrace=False)
        if (url.host, url.port) != ("127.0.0.1", 55432) or url.query:
            pytest.fail("history requires the isolated PostgreSQL on 127.0.0.1:55432",
                        pytrace=False)


def _seed_licence(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(insert(users).values(
            id=USER, username="minute_history_fixture",
            password_hash="unused",  # noqa: S106 — fictional NOT NULL placeholder
            role="user", status="approved",
        ))
        conn.execute(insert(user_data_licences).values(
            id=LICENCE, user_id=USER, status="active", tier="free", seal_key_version=1,
            ciphertext=b"", licence_hmac=LICENCE.bytes,
        ))


def test_read_only_planning_respects_ownership_calendar_and_listing(isolated_pg: Engine) -> None:
    _seed_licence(isolated_pg)
    first, second = end(TUE, 9, 31), end(TUE, 9, 32)
    other_licence = uuid.UUID(int=3)
    with isolated_pg.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": day, "is_open": opened} for day, opened in CALENDAR.items()
        ])
        conn.execute(insert(securities), [
            {"code": code, "type": "stock", "name": "fictional", "exchange": "SH",
             "list_date": TUE, "delist_date": WED}
            for code in (CODE, "600998.SH", "600997.SH", "600996.SH")
        ])
        conn.execute(insert(watchlist_items), [
            {"user_id": USER, "security_code": code, "removed_at": removed_at}
            for code, removed_at in [(CODE, None), ("600998.SH", NOW)]
        ])
        for offset, code in [(4, "600997.SH"), (7, "600996.SH")]:
            account, batch, snapshot = (uuid.UUID(int=offset + n) for n in range(3))
            conn.execute(insert(accounts).values(id=account, user_id=USER, name="fictional"))
            conn.execute(insert(import_batches).values(
                id=batch, user_id=USER, account_id=account, status="committed", kind="positions",
            ))
            conn.execute(insert(broker_position_snapshots).values(
                id=snapshot, account_id=account, import_batch_id=batch, as_of=NOW, version_no=1,
            ))
            conn.execute(insert(broker_position_snapshot_items).values(
                snapshot_id=snapshot, security_code=code, quantity=100, sellable_quantity=100,
            ))
        for licence_id, slots, fetched_at in [
            (LICENCE, history.expected_slots(TUE)[2:], NOW),
            (LICENCE, [first], NOW + dt.timedelta(seconds=1)),
            (other_licence, [first], NOW),
        ]:
            bars = [today.MinuteBar(CODE, ts, {"volume": Decimal(0)}) for ts in slots]
            today._write_bars(conn, bars, licence_id=licence_id, fetched_at=fetched_at)
    with isolated_pg.connect() as conn, conn.begin():
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        assert history.current_history_codes(conn, USER, NOW.date()) == (
            "600996.SH", "600997.SH", CODE,
        )
        plan = history.plan_history_backfill(
            conn, [CODE], list(CALENDAR), max_window_days=2, row_cap=10,
            licence_id=LICENCE, as_of=NOW,
        )
        (item,) = plan.items
        assert (item.expected_rows, item.gap_count, item.window.missing) == (
            2, 1, (first, second),
        )
        assert item.et == second
    egress.mairui_get.assert_not_called()


@pytest.mark.parametrize("mixed_finality", [False, True], ids=["all-false", "mixed-with-null"])
def test_fully_covered_day_needs_no_requests(isolated_pg: Engine, mixed_finality: bool) -> None:
    _seed_licence(isolated_pg)
    slots = history.expected_slots(FRI)
    bars = [today.MinuteBar(CODE, ts, {"volume": Decimal(0)}) for ts in slots]
    with isolated_pg.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=FRI, is_open=True))
        conn.execute(insert(securities).values(
            code=CODE, type="stock", name="fictional", exchange="SH", list_date=FRI,
        ))
        assert today._write_bars(conn, bars, licence_id=LICENCE, fetched_at=NOW) == 240
        if mixed_finality:
            # Supply legacy NULL and true states in this disposable fixture only.
            for ts, state in [(slots[0], True), (slots[1], None)]:
                conn.execute(
                    update(minute_bars).where(minute_bars.c.ts == ts).values(is_final=state)
                )
        finality = set(conn.scalars(select(minute_bars.c.is_final)))
        assert finality == ({False, True, None} if mixed_finality else {False})

    with isolated_pg.connect() as conn, conn.begin():
        conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        inputs = history.read_history_inputs(conn, [CODE], [FRI], licence_id=LICENCE, as_of=NOW)
        assert inputs.existing == {CODE: set(slots)}
        plan = history.plan_history_backfill(
            conn, [CODE], [FRI], max_window_days=1, licence_id=LICENCE, as_of=NOW,
        )
    assert plan.request_count == 0
    egress.mairui_get.assert_not_called()


def test_fake_history_writes_once_replays_and_keeps_revisions(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_licence(isolated_pg)
    first, second, last = (end(FRI, 9, m) for m in (31, 32, 33))
    item = item_for(first, second, last, row_cap=3)
    fake, live = fake_history_egress(monkeypatch, isolated_pg)
    row = response_row(first)
    for index, (body, requested) in enumerate([
        ([row, response_row(second), row], 2),
        ([row, response_row(second), row], 0),
        ([row | {"c": "11.75"}], 1),
        ([row, row | {"c": "11.75"}], 0),
    ], start=1):
        fake.transport.return_value = (200, body)
        result = history.backfill_history(item, dry_run=False, live=live, max_calls=1)
        assert result.written == requested
        assert result.truncated is True
        assert result.remaining[-1][-1] == last
        assert fake.transport.call_count == index
        assert fake.get.call_count == index
    assert result.conflict == 1
    with isolated_pg.connect() as conn:
        versions = conn.execute(select(minute_bars)
                                .order_by(minute_bars.c.ts, minute_bars.c.revision)).all()
    assert [(v.ts, v.revision, v.close) for v in versions] == [
        (first, 0, Decimal("11.5")), (first, 1, Decimal("11.75")), (second, 0, Decimal("11.5")),
    ]
    assert all(v.source_licence_id == LICENCE and v.source == "mairui" for v in versions)
    assert all(v.fetched_at == NOW and v.is_final is False for v in versions)
    assert all(v.volume == 0 and v.amount is None for v in versions)
