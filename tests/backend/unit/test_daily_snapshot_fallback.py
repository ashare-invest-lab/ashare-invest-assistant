from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app import bj_offline_volume
from app.db.tables.market import (
    daily_bars,
    quotes_snapshot,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.ingest.daily_snapshot_fallback import tick
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.marketdata.daily_finality import BEIJING, final_at
from app.marketdata.realtime_close import SOURCE_KEY
from sqlalchemy import func, insert, select, update

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

DAY = dt.date(2026, 12, 8)
NOW = dt.datetime(2026, 12, 8, 17, 15, tzinfo=BEIJING)
SNAP_AT = dt.datetime(2026, 12, 8, 15, 5, tzinfo=BEIJING)
QUOTE_AT = dt.datetime(2026, 12, 8, 15, 0, tzinfo=BEIJING)
CODES = ["999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH"]
OWNER = uuid.UUID(int=9101)
LICENCE = uuid.UUID(int=9102)
BATCH = uuid.UUID(int=9103)


def settings(enabled=True, write=False):
    return SimpleNamespace(
        snapshot_fallback_enabled=enabled,
        snapshot_fallback_write_enabled=write,
        daily_bars_source="mairui",
        business=SimpleNamespace(
            realtime=SimpleNamespace(
                boards=SimpleNamespace(main=True, chinext=True, star=True, bse=False)
            )
        ),
    )


def count_bars(conn):
    return conn.scalar(select(func.count()).select_from(daily_bars))


@pytest.fixture
def world(isolated_pg, monkeypatch):  # noqa: F811
    fictional_sh = tuple(code.removesuffix(".SH") for code in CODES)
    monkeypatch.setattr(bj_offline_volume, "_SH", bj_offline_volume._SH + fictional_sh)
    with isolated_pg.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        conn.execute(
            insert(securities).values(
                type="stock", exchange="SH", name="fictional", board="main", listing_status="listed"
            ),
            [{"code": code} for code in CODES],
        )
        conn.execute(
            insert(ingest_request_log).values(
                id=BATCH,
                requested_at=SNAP_AT,
                finished_at=SNAP_AT + dt.timedelta(seconds=5),
                requester="market.close",
                priority="P0",
                dataset="quotes_snapshot",
                endpoint_key=SOURCE_KEY,
                symbols_count=len(CODES),
                status="done",
                http_status=200,
                licence_id=LICENCE,
            )
        )
        conn.execute(
            insert(quotes_snapshot).values(
                ts=QUOTE_AT,
                fetched_at=SNAP_AT + dt.timedelta(seconds=5),
                price=8,
                volume=100,
                amount=1000,
                is_suspended=None,
                source="mairui",
                source_licence_id=LICENCE,
                batch_id=BATCH,
            ),
            [
                {
                    "code": code,
                    "payload": {"endpoint": SOURCE_KEY, "o": "8", "h": "8", "l": "8", "yc": "8"},
                }
                for code in CODES
            ],
        )
        conn.execute(
            insert(daily_bars).values(
                trade_date=DAY,
                adj_type="none",
                open=8,
                high=8,
                low=8,
                close=8,
                volume=100,
                amount=1000,
                is_suspended=False,
                source="mairui",
                source_licence_id=LICENCE,
                fetched_at=NOW,
            ),
            [{"code": code} for code in CODES[:4]],
        )
    return isolated_pg


def run(engine, enabled=True, now=NOW, write=True, marker_sink=None):
    return tick(
        engine,
        settings(enabled, write),
        clock=lambda: now,
        marker_sink=marker_sink,
    )


def test_default_disabled_writes_zero(world):
    result = run(world, enabled=False)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result == {"disabled": 1}


def test_marker_only_default_is_auditable_and_does_not_hide_formal_n1_gap(world):
    markers = []
    assert settings().snapshot_fallback_write_enabled is False
    result = run(world, write=False, marker_sink=markers.extend)
    with world.connect() as conn:
        assert count_bars(conn) == 4
        row = conn.execute(
            select(daily_bars).where(daily_bars.c.code == CODES[4])
        ).mappings().one_or_none()
        assert row is None
        assert recovery.bar_status(conn, row, OWNER, str(LICENCE), DAY, NOW) == "missing"
    assert result["markers"] == 1
    assert result["write_disabled"] == 1
    assert result["inserted"] == 0
    assert len(markers) == 1
    marker = markers[0]
    assert marker.code == CODES[4]
    assert marker.trade_date == DAY and marker.adj_type == "none"
    assert marker.licence_id == LICENCE and marker.batch_id == BATCH
    assert marker.snapshot_ts == QUOTE_AT and marker.endpoint == SOURCE_KEY


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("price", 9, "blocked_calibration_price_mismatch"),
        ("volume", 101, "blocked_calibration_volume_mismatch"),
        ("amount", 1001, "blocked_calibration_amount_mismatch"),
    ],
)
def test_calibration_failure_rolls_back_entire_batch(world, column, value, reason):
    with world.begin() as conn:
        conn.execute(
            update(quotes_snapshot)
            .where(quotes_snapshot.c.code == CODES[0])
            .values({column: value})
        )
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result[reason] == 1
    assert result["inserted"] == 0


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("is_suspended", True, "suspicious_suspension"),
        ("volume", 0, "zero_or_missing_volume"),
        ("volume", None, "zero_or_missing_volume"),
        ("amount", None, "zero_or_missing_amount"),
        ("price", 0, "invalid_price"),
        ("price", None, "invalid_price"),
    ],
)
def test_suspicious_zero_and_empty_rows_never_write(world, column, value, reason):
    with world.begin() as conn:
        conn.execute(
            update(quotes_snapshot)
            .where(quotes_snapshot.c.code == CODES[4])
            .values({column: value})
        )
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result[reason] == 1
    assert result["inserted"] == 0


def test_existing_rows_are_preserved_and_only_missing_none_is_inserted(world):
    result = run(world)
    with world.connect() as conn:
        rows = conn.execute(
            select(daily_bars).order_by(daily_bars.c.code)
        ).mappings().all()
        assert len(rows) == 5
        assert rows[0]["close"] == Decimal(8)
        assert rows[-1]["code"] == CODES[4]
        assert rows[-1]["adj_type"] == "none"
        assert rows[-1]["source"] == "mairui_snapshot"
        assert recovery.bar_status(conn, rows[-1], OWNER, str(LICENCE), DAY, NOW) == "missing"
        assert rows[-1]["trade_date"] == DAY
        assert rows[-1]["volume"] == Decimal(100)
        assert rows[-1]["fetched_at"] >= final_at(DAY)
    assert result["inserted"] == 1
    assert result["existing_preserved"] == 4


def test_formal_collection_replaces_snapshot_fallback_row(world):
    assert run(world)["inserted"] == 1
    formal = DailyBar(
        code=CODES[4], trade_date=DAY, adj_type="none",
        open=Decimal(9), high=Decimal(9), low=Decimal(9), close=Decimal(9),
        pre_close=None, volume=Decimal(200), amount=Decimal(2000), is_suspended=False,
    )
    with world.begin() as conn:
        stats = upsert_daily_bars(
            conn,
            DailyBarsResult(bars=(formal,)),
            source="mairui",
            licence_id=LICENCE,
            fetched_at=NOW + dt.timedelta(minutes=1),
        )
        assert stats.replaced == 1 and stats.conflicts == 0
    with world.connect() as conn:
        row = conn.execute(
            select(daily_bars).where(daily_bars.c.code == CODES[4])
        ).mappings().one()
        assert row["source"] == "mairui"
        assert row["close"] == Decimal(9)
        assert count_bars(conn) == 5


def test_missing_batch_writes_zero(world):
    with world.begin() as conn:
        conn.execute(update(ingest_request_log).values(status="failed"))
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result["blocked_snapshot_batch_missing"] == 1


def test_non_trading_day_writes_zero(world):
    with world.begin() as conn:
        conn.execute(update(trading_calendar).values(is_open=False))
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result["blocked_non_trading_day"] == 1


def test_amount_rounding_within_observed_tolerance_allows_batch(world):
    with world.begin() as conn:
        conn.execute(update(daily_bars).values(amount=Decimal("1000.008")))
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 5
    assert result["inserted"] == 1


def test_second_run_is_idempotent(world):
    first = run(world)
    second = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 5
    assert first["inserted"] == 1
    assert second["inserted"] == 0
    assert second["existing_preserved"] == 5


def test_insufficient_overlap_writes_zero(world):
    with world.begin() as conn:
        conn.execute(
            daily_bars.delete().where(daily_bars.c.code.in_(CODES[1:4]))
        )
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 1
    assert result["blocked_calibration_overlap_insufficient"] == 1


def test_outside_v1_rows_never_write(world):
    with world.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == CODES[4]).values(board="bse"))
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result["unmapped_or_outside_v1"] == 1
    assert result["inserted"] == 0


def test_unmapped_rows_never_write(world):
    with world.begin() as conn:
        conn.execute(securities.delete().where(securities.c.code == CODES[4]))
    result = run(world)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result["unmapped_or_outside_v1"] == 1
    assert result["inserted"] == 0


def test_before_final_writes_zero(world):
    early = dt.datetime(2026, 12, 8, 16, 0, tzinfo=BEIJING)
    result = run(world, now=early)
    with world.connect() as conn:
        assert count_bars(conn) == 4
    assert result["blocked_before_final"] == 1
