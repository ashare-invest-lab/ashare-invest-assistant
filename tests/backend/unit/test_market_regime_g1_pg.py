"""Isolated PG16 + deterministic tests for 8080-3C3D-G1 F24/F25 market regime."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import socket
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.aggregates.market_overview import build_market_overview
from app.aggregates.models import MarketClock, Range
from app.config import Settings
from app.db.tables.market import (
    daily_bars,
    feature_bars_daily,
    index_daily_bar_versions,
    quotes_snapshot,
    raw_payloads,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import daily_reports
from app.db.tables.research import watchlist_items
from app.db.tables.strategy import feature_catalog
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause
from app.reports import index_regime, market_regime
from app.reports import service as report_service
from app.reports.market_regime import (
    ALGO_VERSION,
    COVERAGE_NOTICE,
    DISPLAY_NOTICE,
    FULL_MARKET_ENDPOINT,
    BreadthDay,
    _coverage_ok,
    confirm_regime_series,
    evaluate_from_series,
    final_history_bar_clause,
)
from app.reports.models import ArchivedReport
from app.risk.evaluation import current as evaluate_risk
from app.schemas.enums import EpistemicType, MarketRegime, MarketSession
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy import Connection, create_engine, delete, func, insert, select, update
from sqlalchemy.engine import Engine, make_url

SH_CODES = ("999991.SH", "999992.SH")
SZ_CODES = ("999993.SZ", "999994.SZ")
BJ_CODE = "999995.BJ"
ETF_CODE = "999995.SH"
DELISTED_CODE = "999995.SZ"


@pytest.fixture
def isolated_pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    setting = os.getenv("AIA_TEST_DATABASE_URL")
    if not setting:
        pytest.fail("AIA_TEST_DATABASE_URL must point to isolated PostgreSQL")
    url = make_url(setting)
    if url.host not in {"127.0.0.1", "::1", "localhost"} or url.port == 55432:
        pytest.fail("use a disposable loopback PostgreSQL port")
    name = "g1_" + uuid.uuid4().hex[:12]
    ident = sql.Identifier(name)
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False), autocommit=True,
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
        cfg = Config("src/backend/alembic.ini")
        cfg.set_main_option("script_location", "src/backend/migrations")
        monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
        try:
            command.upgrade(cfg, "head")
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident))


def _open_days(count: int, end: dt.date = dt.date(2026, 6, 30)) -> list[dt.date]:
    days: list[dt.date] = []
    cur = end
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= dt.timedelta(days=1)
    return list(reversed(days))


def _seed_calendar(conn: Connection, open_days: list[dt.date], seen_at: dt.datetime) -> None:
    open_set = set(open_days)
    start, end = open_days[0], open_days[-1]
    rows = [
        {
            "date": start + dt.timedelta(days=i),
            "is_open": (start + dt.timedelta(days=i)) in open_set,
            "source": "mairui",
            "first_seen_at": seen_at,
            "fetched_at": seen_at,
        }
        for i in range((end - start).days + 1)
    ]
    conn.execute(insert(trading_calendar), rows)


def _seed_index_versions(
    conn: Connection,
    licence: uuid.UUID,
    days_and_closes: list[tuple[dt.date, Decimal]],
    *,
    seen_time: dt.time = dt.time(15, 35),
    projected_offset: dt.timedelta = dt.timedelta(seconds=5),
) -> None:
    for day, close in days_and_closes:
        seen = dt.datetime.combine(day, seen_time, BEIJING)
        projected = seen + projected_offset
        raw_id = uuid.uuid4()
        body = [{"t": day.isoformat(), "c": str(close)}]
        body_hash = hashlib.sha256(json.dumps(body).encode()).hexdigest()
        conn.execute(
            insert(raw_payloads).values(
                id=raw_id,
                endpoint=index_regime.ENDPOINT,
                params_hash=hashlib.sha256(f"{day}:{raw_id}".encode()).hexdigest(),
                fetched_at=seen,
                status="projected",
                body=body,
                body_hash=body_hash,
                index_projected_at=projected,
            )
        )
        conn.execute(
            insert(index_daily_bar_versions).values(
                code=index_regime.BENCHMARK,
                licence_id=licence,
                trade_date=day,
                seen_at=seen,
                close=close,
                bar_hash=hashlib.sha256(f"{day}:{close}".encode()).hexdigest(),
                raw_payload_id=raw_id,
            )
        )


def _seed_snapshot_batch(
    conn: Connection,
    licence: uuid.UUID,
    day: dt.date,
    rows: list[dict[str, object]],
    *,
    requester: str = "market.close",
    requested_at: dt.datetime | None = None,
    finished_at: dt.datetime | None = None,
    http_status: int = 200,
    status: str = "done",
) -> uuid.UUID:
    req = requested_at or dt.datetime.combine(day, dt.time(15, 5, 10), BEIJING)
    fin = finished_at or (req + dt.timedelta(seconds=10))
    batch_id = uuid.uuid4()
    conn.execute(
        insert(ingest_request_log).values(
            id=batch_id,
            requester=requester,
            priority="P0",
            dataset="quotes_snapshot",
            endpoint_key=FULL_MARKET_ENDPOINT,
            symbols_count=len(rows),
            dedup_key=f"g1_{batch_id.hex}",
            status=status,
            http_status=http_status,
            licence_id=licence,
            requested_at=req,
            finished_at=fin,
        )
    )
    if rows:
        close_ts = dt.datetime.combine(day, dt.time(15, 0, 1), BEIJING)
        formatted = []
        for item in rows:
            code = str(item["code"])
            price = item.get("price", Decimal("10.80"))
            ts = item.get("ts", close_ts)
            fetched = item.get("fetched_at", req + dt.timedelta(seconds=2))
            default_payload: dict[str, object] = {
                "endpoint": FULL_MARKET_ENDPOINT,
                "shares_per_unit": "100",
                "dm": code,
                "p": str(price),
                "pc": str(item.get("pct_change", "2.85")),
                "v": "2",
                "l": "10",
                "h": "11",
                "cje": "2160",
                "t": ts.isoformat() if isinstance(ts, dt.datetime) else str(ts),
                "yc": "10.50",
            }
            payload = item.get("payload", default_payload)
            formatted.append(
                {
                    "code": code,
                    "price": price,
                    "pct_change": item.get("pct_change", Decimal("2.85")),
                    "volume": item.get("volume", Decimal(200)),
                    "amount": item.get("amount", Decimal("2160.00")),
                    "is_suspended": item.get("is_suspended"),
                    "ts": ts,
                    "fetched_at": fetched,
                    "revision": item.get("revision", 0),
                    "source": "mairui",
                    "source_licence_id": licence,
                    "batch_id": batch_id,
                    "payload": payload,
                }
            )
        conn.execute(insert(quotes_snapshot), formatted)
    return batch_id


def _seed_full_uptrend_fixture(
    conn: Connection,
    licence: uuid.UUID,
    days: list[dt.date],
    *,
    cutoff: dt.datetime,
    close_fn: object | None = None,
    hist_advancing_codes: set[str] | None = None,
    snap_pct_by_code: dict[str, Decimal] | None = None,
) -> None:
    target = days[-1]
    cal_seen = dt.datetime.combine(days[0], dt.time(8, 0), BEIJING)
    _seed_calendar(conn, days, cal_seen)
    master_ts = dt.datetime.combine(days[0], dt.time(9, 0), BEIJING)
    for code, ex, kind, delist in [
        (SH_CODES[0], "SH", "stock", None),
        (SH_CODES[1], "SH", "stock", None),
        (SZ_CODES[0], "SZ", "stock", None),
        (SZ_CODES[1], "SZ", "stock", None),
        (BJ_CODE, "BJ", "stock", None),
        (ETF_CODE, "SH", "etf", None),
        (DELISTED_CODE, "SZ", "stock", days[0]),
    ]:
        conn.execute(
            insert(securities).values(
                code=code,
                name="虚构",
                exchange=ex,
                board="main" if kind == "stock" else None,
                type=kind,
                listing_status="delisted" if delist else "listed",
                list_date=dt.date(2020, 1, 1),
                delist_date=delist,
                list_date_basis="listing",
                master_source="exchange",
                master_as_of=master_ts,
                updated_at=master_ts,
            )
        )
    idx_pairs = [
        (
            d,
            close_fn(i) if callable(close_fn) else Decimal(3000) + Decimal(i * 10),
        )
        for i, d in enumerate(days)
    ]
    _seed_index_versions(conn, licence, idx_pairs)

    adv_set = (
        hist_advancing_codes
        if hist_advancing_codes is not None
        else set(SH_CODES + SZ_CODES)
    )
    hist_rows = []
    for d in days[-27:-1]:
        for code in SH_CODES + SZ_CODES:
            close_val = Decimal("10.50") if code in adv_set else Decimal("9.50")
            hist_rows.append(
                {
                    "code": code,
                    "trade_date": d,
                    "adj_type": "none",
                    "open": Decimal("10.00"),
                    "high": Decimal("10.60"),
                    "low": Decimal("9.40"),
                    "close": close_val,
                    "pre_close": Decimal("10.00"),
                    "volume": Decimal(100),
                    "amount": Decimal("1050.00"),
                    "fetched_at": dt.datetime.combine(d, dt.time(17, 15), BEIJING),
                    "source": "mairui",
                    "source_licence_id": licence,
                    "is_suspended": False,
                }
            )
    conn.execute(insert(daily_bars), hist_rows)

    snap_rows: list[dict[str, object]] = [
        {
            "code": code,
            "pct_change": (
                snap_pct_by_code[code] if snap_pct_by_code and code in snap_pct_by_code else Decimal("2.0")
            ),
        }
        for code in SH_CODES + SZ_CODES
    ]
    _seed_snapshot_batch(conn, licence, target, snap_rows)
    assert cutoff >= dt.datetime.combine(target, dt.time(15, 35), BEIJING)


def test_g1_pure_series_rules_thresholds_confirmation_and_rejects_boundaries() -> None:
    # Independent import on current baseline: single wrapper delegates to daily_finality without N11a.
    clause = final_history_bar_clause(daily_bars.c.trade_date, daily_bars.c.fetched_at)
    base_clause = final_daily_bar_clause(daily_bars.c.trade_date, daily_bars.c.fetched_at)
    assert str(clause) == str(base_clause)

    # Exact cross-multiplication 94%/95% & small residual pool.
    assert _coverage_ok(95, 100, True) is True
    assert _coverage_ok(94, 100, True) is False
    assert _coverage_ok(19, 20, True) is True
    assert _coverage_ok(18, 20, True) is False
    assert _coverage_ok(100, 100, False) is False
    assert _coverage_ok(0, 0, True) is False
    assert _coverage_ok(102, 5223, True) is False

    # Confirmation rules: 2-day confirm, 1-day flip holds, 2-day switch, None breaks & clears.
    assert confirm_regime_series([MarketRegime.UPTREND]) is None
    assert confirm_regime_series([MarketRegime.UPTREND, MarketRegime.UPTREND]) == MarketRegime.UPTREND
    assert (
        confirm_regime_series([MarketRegime.UPTREND, MarketRegime.UPTREND, MarketRegime.DOWNTREND])
        == MarketRegime.UPTREND
    )
    assert (
        confirm_regime_series(
            [MarketRegime.UPTREND, MarketRegime.UPTREND, MarketRegime.DOWNTREND, MarketRegime.DOWNTREND]
        )
        == MarketRegime.DOWNTREND
    )
    assert confirm_regime_series([MarketRegime.UPTREND, MarketRegime.UPTREND, None, MarketRegime.RANGE]) is None

    days = _open_days(61)
    b_ok = {
        d: BreadthDay(d, 95, 100, 95, 100, 150, Decimal("0.75"), "daily_bars", None)
        for d in days[-21:]
    }
    # Index 44 closes rejected; 45 closes accepted; 19/20 index rejected; missing target index rejected.
    idx_44 = {d: Decimal(3000) + Decimal(i) for i, d in enumerate(days[-44:])}
    r44 = evaluate_from_series(days, idx_44, b_ok, target_day=days[-1])
    assert r44.regime is None and r44.position_range is None
    assert r44.gap_message and "44/45" in r44.gap_message and DISPLAY_NOTICE in r44.gap_message
    with pytest.raises(ValueError, match="missing_market_regime"):
        _ = r44.text
    with pytest.raises(ValueError, match="missing_market_regime_evidence"):
        r44.evidence("market")

    idx_45 = {d: Decimal(3000) + Decimal(i * 10) for i, d in enumerate(days[-46:])}
    r45 = evaluate_from_series(days, idx_45, b_ok, target_day=days[-1])
    assert r45.regime == MarketRegime.UPTREND
    assert r45.summary_meta["index_ma60_valid"] == 46

    idx_45_exact = {d: Decimal(3000) + Decimal(i * 10) for i, d in enumerate(days[-45:])}
    r45_single = evaluate_from_series(days, idx_45_exact, b_ok, target_day=days[-1])
    # D-1 has only 44 index closes -> only D passes -> 2-day confirmation pending!
    assert r45_single.regime is None and "双日同态确认不足" in (r45_single.gap_message or "")

    idx_61 = {d: Decimal(3000) + Decimal(i * 10) for i, d in enumerate(days)}
    idx_miss_20 = {d: v for d, v in idx_61.items() if d != days[-5]}
    r_miss20 = evaluate_from_series(days, idx_miss_20, b_ok, target_day=days[-1])
    assert r_miss20.regime is None and "19/20" in (r_miss20.gap_message or "")

    idx_miss_target = {d: v for d, v in idx_61.items() if d != days[-1]}
    r_misst = evaluate_from_series(days, idx_miss_target, b_ok, target_day=days[-1])
    assert r_misst.regime is None and "缺少沪深300当日收盘终值" in (r_misst.gap_message or "")

    # Uptrend, exact threshold 0.5 -> RANGE, exact threshold 0.4 -> RANGE, Downtrend.
    avail = dt.datetime.combine(days[-1], dt.time(17, 15), BEIJING)
    r_up = evaluate_from_series(days, idx_61, b_ok, target_day=days[-1], available_at=avail)
    assert r_up.regime == MarketRegime.UPTREND and r_up.position_range == (Decimal(60), Decimal(90))
    assert DISPLAY_NOTICE in r_up.text and COVERAGE_NOTICE in r_up.text
    ev = r_up.evidence("market")
    assert ev.epistemic_type is EpistemicType.ESTIMATE and ev.value == MarketRegime.UPTREND

    b_eq50 = {
        d: BreadthDay(d, 95, 100, 95, 100, 95, Decimal("0.5"), "daily_bars", None)
        for d in days[-21:]
    }
    assert evaluate_from_series(days, idx_61, b_eq50, target_day=days[-1]).regime == MarketRegime.RANGE

    idx_down = {d: Decimal(4000) - Decimal(i * 10) for i, d in enumerate(days)}
    b_eq40 = {
        d: BreadthDay(d, 95, 100, 95, 100, 76, Decimal("0.4"), "daily_bars", None)
        for d in days[-21:]
    }
    assert evaluate_from_series(days, idx_down, b_eq40, target_day=days[-1]).regime == MarketRegime.RANGE

    b_down = {
        d: BreadthDay(d, 95, 100, 95, 100, 50, Decimal("0.25"), "daily_bars", None)
        for d in days[-21:]
    }
    r_dn = evaluate_from_series(days, idx_down, b_down, target_day=days[-1])
    assert r_dn.regime == MarketRegime.DOWNTREND and r_dn.position_range == (Decimal(0), Decimal(30))

    # Breadth 14/20 refused; 15/20, 19/20, 20/20 accepted; two windows only-one-pass -> not confirmed.
    def make_breadth(valid_indices: set[int]) -> dict[dt.date, BreadthDay]:
        return {
            d: (
                BreadthDay(d, 95, 100, 95, 100, 150, Decimal("0.75"), "daily_bars", None)
                if i in valid_indices
                else BreadthDay(d, 94, 100, 95, 100, 140, None, "daily_bars", None, "coverage_below_95pct")
            )
            for i, d in enumerate(days[-21:])
        }

    # Window D-1 = indices 0..19, window D = indices 1..20.
    r_14 = evaluate_from_series(days, idx_61, make_breadth(set(range(7, 21))), target_day=days[-1])
    assert r_14.regime is None and "14/15" in (r_14.gap_message or "") and COVERAGE_NOTICE in (r_14.gap_message or "")

    # Both windows have exactly 15/20 (indices 0 + 6..19 + 20 -> 15 in [0..19], 15 in [1..20]; only 16/21 total).
    r_15 = evaluate_from_series(days, idx_61, make_breadth({0, *range(6, 21)}), target_day=days[-1])
    assert r_15.regime == MarketRegime.UPTREND and r_15.summary_meta["breadth_window_valid"] == 15

    # 19/20 valid in D window (index 1 missing, index 0 and 2..20 valid -> 19 in D-1, 19 in D).
    r_19 = evaluate_from_series(days, idx_61, make_breadth({0, *range(2, 21)}), target_day=days[-1])
    assert r_19.regime == MarketRegime.UPTREND and r_19.summary_meta["breadth_window_valid"] == 19

    # Only D passes (15/20), D-1 has 14/20 (index 0 missing, indices 6..20 valid) -> not confirmed!
    r_one_win = evaluate_from_series(days, idx_61, make_breadth(set(range(6, 21))), target_day=days[-1])
    assert r_one_win.regime is None and "双日同态确认不足" in (r_one_win.gap_message or "")

    # Target day single-exchange 94/100 rejected even if 20-day count would be 19.
    b_sh94 = dict(b_ok)
    b_sh94[days[-1]] = BreadthDay(
        days[-1], 94, 100, 100, 100, 140, None, "quotes_snapshot", None, "coverage_below_95pct"
    )
    r_sh94 = evaluate_from_series(days, idx_61, b_sh94, target_day=days[-1])
    assert r_sh94.regime is None and "94/100" in (r_sh94.gap_message or "") and COVERAGE_NOTICE in (r_sh94.gap_message or "")

    # Short calendar refused.
    r_short = evaluate_from_series(days[-10:], idx_61, b_ok, target_day=days[-1])
    assert r_short.regime is None and "10/21" in (r_short.gap_message or "")


def test_g1_isolated_pg_read_guards_and_confirmations(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Block all sockets (zero network egress).
    def deny_socket(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("market_regime attempted a network socket connection")

    monkeypatch.setattr(socket.socket, "connect", deny_socket)
    monkeypatch.setattr(socket, "create_connection", deny_socket)

    days = _open_days(65)
    target = days[-1]
    cutoff = dt.datetime.combine(target, dt.time(17, 30), BEIJING)

    with isolated_pg.begin() as conn:
        from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner

        owner, lid = seed_owner(conn)
        stranger, other_lid = seed_owner(conn)

        # 1. No licence / uncovered calendar refused.
        r_nolic = market_regime.read(conn, owner, None, target, cutoff)
        assert r_nolic.regime is None and "缺少本人可用数据证照" in (r_nolic.gap_message or "")
        r_nocal = market_regime.read(conn, owner, lid, target, cutoff)
        assert r_nocal.regime is None and "交易日历缺少可核开市证据" in (r_nocal.gap_message or "")

        _seed_full_uptrend_fixture(conn, lid, days, cutoff=cutoff)

        # 2. Baseline positive confirmation (BJ, ETF, delisted excluded cleanly).
        r_ok = market_regime.read(conn, owner, lid, target, cutoff)
        assert r_ok.regime == MarketRegime.UPTREND
        assert r_ok.position_range == (Decimal(60), Decimal(90))
        assert r_ok.gap_message is None and r_ok.available_at is not None
        assert r_ok.summary_meta["algo_version"] == ALGO_VERSION
        assert r_ok.summary_meta["thresholds"]["unverified"] is True

        # 3. Before 15:30 cutoff refused.
        r_early_cut = market_regime.read(
            conn, owner, lid, target, dt.datetime.combine(target, dt.time(15, 29, 59), BEIJING)
        )
        assert r_early_cut.regime is None and "15:30" in (r_early_cut.gap_message or "")

        # 4. Wrong licence refused.
        r_wrong = market_regime.read(conn, stranger, other_lid, target, cutoff)
        assert r_wrong.regime is None and "缺少15:05起全市场定版快照批" in (r_wrong.gap_message or "")

        # 5. Early historical bar (<17:10) and future revision (>cutoff) / non-mairui backfill rejected.
        with conn.begin_nested() as sp:
            conn.execute(
                update(daily_bars)
                .where(daily_bars.c.code == SH_CODES[0], daily_bars.c.trade_date.in_(days[-7:-1]))
                .values(fetched_at=dt.datetime.combine(days[-7], dt.time(17, 9, 59), BEIJING))
            )
            r_early_bar = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_early_bar.regime is None and "14/15" in (r_early_bar.gap_message or "")
            sp.rollback()

        with conn.begin_nested() as sp:
            conn.execute(
                update(daily_bars)
                .where(daily_bars.c.code == SH_CODES[0], daily_bars.c.trade_date.in_(days[-7:-1]))
                .values(fetched_at=cutoff + dt.timedelta(seconds=1))
            )
            r_future_bar = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_future_bar.regime is None and "14/15" in (r_future_bar.gap_message or "")
            sp.rollback()

        with conn.begin_nested() as sp:
            conn.execute(
                update(daily_bars)
                .where(daily_bars.c.code == SH_CODES[0], daily_bars.c.trade_date.in_(days[-7:-1]))
                .values(source="tdx_local", source_licence_id=None)
            )
            r_backfill = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_backfill.regime is None and "14/15" in (r_backfill.gap_message or "")
            sp.rollback()

        # 6. Suspended, unknown suspension, missing pre_close excluded (coverage drops); flat enters denominator.
        for bad_vals in (
            {"is_suspended": True},
            {"is_suspended": None},
            {"pre_close": None},
            {"volume": Decimal(0)},
        ):
            with conn.begin_nested() as sp:
                conn.execute(
                    update(daily_bars)
                    .where(daily_bars.c.code == SH_CODES[0], daily_bars.c.trade_date.in_(days[-7:-1]))
                    .values(**bad_vals)
                )
                r_bad = market_regime.read(conn, owner, lid, target, cutoff)
                assert r_bad.regime is None and "14/15" in (r_bad.gap_message or "")
                sp.rollback()

        with conn.begin_nested() as sp:
            # Make 2 of 4 stocks flat (close == pre_close) -> breadth = 2/4 = 0.5000 -> RANGE (not UPTREND)!
            conn.execute(
                update(daily_bars)
                .where(daily_bars.c.code.in_((SH_CODES[0], SZ_CODES[0])))
                .values(close=Decimal("10.00"), pre_close=Decimal("10.00"))
            )
            conn.execute(
                update(quotes_snapshot)
                .where(quotes_snapshot.c.code.in_((SH_CODES[0], SZ_CODES[0])))
                .values(pct_change=Decimal(0), payload=quotes_snapshot.c.payload.concat({"pc": "0"}))
            )
            r_flat = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_flat.regime == MarketRegime.RANGE
            sp.rollback()

        # 7. Snapshot batch guards: 15:00-only batch rejected; late batch rejected; yc fallback & no overwrite.
        with conn.begin_nested() as sp:
            conn.execute(delete(quotes_snapshot))
            conn.execute(delete(ingest_request_log))
            # Only a 15:00:30 batch (before 15:05) -> must be rejected!
            _seed_snapshot_batch(
                conn,
                lid,
                target,
                [{"code": c} for c in SH_CODES + SZ_CODES],
                requested_at=dt.datetime.combine(target, dt.time(15, 0, 30), BEIJING),
                finished_at=dt.datetime.combine(target, dt.time(15, 0, 40), BEIJING),
            )
            r_1500 = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_1500.regime is None and "缺少15:05起全市场定版快照批" in (r_1500.gap_message or "")
            sp.rollback()

        with conn.begin_nested() as sp:
            conn.execute(
                update(ingest_request_log).values(finished_at=cutoff + dt.timedelta(seconds=1))
            )
            r_late_snap = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_late_snap.regime is None and "缺少15:05起全市场定版快照批" in (r_late_snap.gap_message or "")
            sp.rollback()

        with conn.begin_nested() as sp:
            # Remove payload yc on SH_CODES[0], keep prev_open bar -> passes via prev_open fallback;
            # then delete prev_open bar too -> fails coverage (<95%)!
            conn.execute(
                update(quotes_snapshot)
                .where(quotes_snapshot.c.code == SH_CODES[0])
                .values(
                    payload=quotes_snapshot.c.payload.op("-")("yc")
                )
            )
            assert market_regime.read(conn, owner, lid, target, cutoff).regime == MarketRegime.UPTREND
            conn.execute(
                delete(daily_bars).where(
                    daily_bars.c.code == SH_CODES[0], daily_bars.c.trade_date == days[-2]
                )
            )
            r_nopre = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_nopre.regime is None and "沪 1/2" in (r_nopre.gap_message or "")
            sp.rollback()

        with conn.begin_nested() as sp:
            # Snapshot pct_change is NEVER overwritten from price/yc: price=10.80 > yc=10.50,
            # but pct_change=-1 -> NOT advancing -> with 2 stocks <=0 on D + history flat -> RANGE.
            conn.execute(
                update(quotes_snapshot)
                .where(quotes_snapshot.c.code.in_((SH_CODES[0], SZ_CODES[0])))
                .values(pct_change=Decimal("-1.0"), payload=quotes_snapshot.c.payload.concat({"pc": "-1.0"}))
            )
            # Also check history row intact -> D breadth is 2/4 = 0.5000 (not 4/4).
            r_no_overwrite = market_regime.read(conn, owner, lid, target, cutoff)
            d_cov = next(c for c in r_no_overwrite.summary_meta["daily_coverage"] if c["date"] == target.isoformat())
            assert d_cov["advancing"] == 2 and d_cov["breadth"] == "0.5000"
            sp.rollback()

        # 8. Universe incomplete (missing_from_list or late updated_at on SH/SZ) rejected.
        for code_bad, vals_bad in (
            (SH_CODES[0], {"updated_at": cutoff + dt.timedelta(seconds=1)}),
            (SZ_CODES[0], {"updated_at": cutoff + dt.timedelta(seconds=1)}),
            (SH_CODES[0], {"listing_status": "missing_from_list"}),
            (SZ_CODES[0], {"listing_status": "missing_from_list"}),
        ):
            with conn.begin_nested() as sp:
                conn.execute(
                    update(securities).where(securities.c.code == code_bad).values(**vals_bad)
                )
                r_bad_uni = market_regime.read(conn, owner, lid, target, cutoff)
                assert r_bad_uni.regime is None and COVERAGE_NOTICE in (r_bad_uni.gap_message or "")
                sp.rollback()

        # 8b. Snapshot row-level & batch-level guards: empty receipt skipped, out-of-window row skips batch,
        #     duplicate code / bad endpoint / pre-15:00 ts / dm mismatch / p mismatch / bad t /
        #     suspended / missing shares_per_unit / zero volume / null pct_change all excluded!
        with conn.begin_nested() as sp:
            conn.execute(delete(quotes_snapshot))
            conn.execute(delete(ingest_request_log))
            # Receipt 1: empty (0 rows) at 15:05:01 -> skipped.
            _seed_snapshot_batch(
                conn, lid, target, [],
                requested_at=dt.datetime.combine(target, dt.time(15, 5, 1), BEIJING),
                finished_at=dt.datetime.combine(target, dt.time(15, 5, 2), BEIJING),
            )
            # Receipt 2: row fetched_at > finished_at at 15:05:03 -> whole batch skipped.
            _seed_snapshot_batch(
                conn, lid, target,
                [{"code": SH_CODES[0], "fetched_at": dt.datetime.combine(target, dt.time(15, 5, 30), BEIJING)}],
                requested_at=dt.datetime.combine(target, dt.time(15, 5, 3), BEIJING),
                finished_at=dt.datetime.combine(target, dt.time(15, 5, 5), BEIJING),
            )
            # Receipt 3: valid 15:05:10 batch -> selected and passes!
            _seed_snapshot_batch(
                conn, lid, target, [{"code": c, "revision": 1} for c in SH_CODES + SZ_CODES],
                requested_at=dt.datetime.combine(target, dt.time(15, 5, 10), BEIJING),
                finished_at=dt.datetime.combine(target, dt.time(15, 5, 20), BEIJING),
            )
            assert market_regime.read(conn, owner, lid, target, cutoff).regime == MarketRegime.UPTREND
            sp.rollback()

        bad_snap_cases: list[dict[str, object]] = [
            {"payload": {"endpoint": "other", "shares_per_unit": "100", "yc": "10.5"}},
            {"ts": dt.datetime.combine(target, dt.time(14, 59, 59), BEIJING)},
            {"payload": {"endpoint": FULL_MARKET_ENDPOINT, "shares_per_unit": "100", "dm": SH_CODES[1], "yc": "10.5"}},
            {"payload": {"endpoint": FULL_MARKET_ENDPOINT, "shares_per_unit": "100", "p": "99.99", "yc": "10.5"}},
            {"payload": {"endpoint": FULL_MARKET_ENDPOINT, "shares_per_unit": "100", "t": "not-a-ts", "yc": "10.5"}},
            {"payload": {"endpoint": FULL_MARKET_ENDPOINT, "shares_per_unit": "100", "t": 12345, "yc": "10.5"}},
            {"is_suspended": True},
            {"payload": {"endpoint": FULL_MARKET_ENDPOINT, "yc": "10.5"}},
            {"volume": Decimal(0)},
            {"pct_change": None},
        ]
        for bad_row in bad_snap_cases:
            with conn.begin_nested() as sp:
                conn.execute(
                    update(quotes_snapshot).where(quotes_snapshot.c.code == SH_CODES[0]).values(**bad_row)
                )
                r_bad_snap = market_regime.read(conn, owner, lid, target, cutoff)
                assert r_bad_snap.regime is None and "沪 1/2" in (r_bad_snap.gap_message or "")
                sp.rollback()

        with conn.begin_nested() as sp:
            # Duplicate code in same snapshot batch -> excluded from valid count!
            bid = conn.scalar(select(ingest_request_log.c.id).limit(1))
            req_at = conn.scalar(select(ingest_request_log.c.requested_at).limit(1))
            assert bid is not None and req_at is not None
            conn.execute(
                insert(quotes_snapshot).values(
                    code=SH_CODES[0],
                    price=Decimal("10.80"),
                    pct_change=Decimal("2.0"),
                    volume=Decimal(200),
                    amount=Decimal("2160.00"),
                    ts=dt.datetime.combine(target, dt.time(15, 0, 2), BEIJING),
                    fetched_at=req_at + dt.timedelta(seconds=3),
                    source="mairui",
                    source_licence_id=lid,
                    batch_id=bid,
                    payload={"endpoint": FULL_MARKET_ENDPOINT, "shares_per_unit": "100", "yc": "10.50"},
                )
            )
            r_dup = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_dup.regime is None and "沪 1/2" in (r_dup.gap_message or "")
            sp.rollback()

        # 9. Calendar discontinuity (hole in trading_calendar) breaks continuous suffix.
        with conn.begin_nested() as sp:
            conn.execute(delete(trading_calendar).where(trading_calendar.c.date == days[-10]))
            r_hole = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_hole.regime is None and "连续已证开市日不足" in (r_hole.gap_message or "")
            sp.rollback()

        # 10. Single-day flip holds prior UPTREND; two-day flip switches to RANGE.
        #     index_daily_bar_versions is append-only, so append a newer visible revision.
        with conn.begin_nested() as sp:
            _seed_index_versions(
                conn, lid, [(days[-1], Decimal(2000))], seen_time=dt.time(15, 45)
            )
            assert market_regime.read(conn, owner, lid, target, cutoff).regime == MarketRegime.UPTREND
            _seed_index_versions(
                conn, lid, [(days[-2], Decimal(2000))], seen_time=dt.time(15, 45)
            )
            assert market_regime.read(conn, owner, lid, target, cutoff).regime == MarketRegime.RANGE
            sp.rollback()

        # 11. Historical listing status (security_listing_status_history) delisted on D excludes from pool.
        with conn.begin_nested() as sp:
            conn.execute(
                insert(security_listing_status_history).values(
                    code=SH_CODES[1],
                    listing_status="delisted",
                    valid_from=target,
                    valid_until=None,
                    reason="exchange_delist_list",
                    recorded_at=dt.datetime.combine(days[0], dt.time(9, 0), BEIJING),
                )
            )
            r_hist_delist = market_regime.read(conn, owner, lid, target, cutoff)
            assert r_hist_delist.regime == MarketRegime.UPTREND
            d_cov = next(c for c in r_hist_delist.summary_meta["daily_coverage"] if c["date"] == target.isoformat())
            assert d_cov["sh_total"] == 1
            sp.rollback()


def test_g1_overview_report_consistency_archive_compat_and_rc3_isolation(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def deny_socket(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("network socket forbidden during offline G1 acceptance")

    monkeypatch.setattr(socket.socket, "connect", deny_socket)
    monkeypatch.setattr(socket, "create_connection", deny_socket)
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))

    days = _open_days(65)
    target = days[-1]
    cutoff = dt.datetime.combine(target, dt.time(17, 30), BEIJING)
    clock = MarketClock(trade_date=target, session=MarketSession.CLOSED)

    with isolated_pg.begin() as conn:
        from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner

        owner, lid = seed_owner(conn)
        conn.execute(
            insert(feature_catalog).values(
                feature_key="f.market_regime",
                description="大盘状态",
                dimension="sector_market",
                unit="enum",
                status="declared",
            )
        )
        _seed_full_uptrend_fixture(conn, lid, days, cutoff=cutoff)
        for code in SH_CODES:
            conn.execute(insert(watchlist_items).values(user_id=owner, security_code=code))

        # 1. Both overview and daily report produce identical confirmed regime & range at same cutoff,
        #    even when owner has NO account!
        overview = build_market_overview(conn, owner, clock, cutoff)
        assert overview.regime == MarketRegime.UPTREND
        assert overview.regime_position_range == Range(min_pct="60", max_pct="90")
        assert not any(g.key == "market.regime" for g in overview.gaps)

        rep_id = report_service.build(conn, owner, target, cutoff)
        rep_row = conn.execute(select(daily_reports).where(daily_reports.c.id == rep_id)).one()
        rep_body = rep_row.body
        assert rep_body["account"] is None
        assert rep_body["market"]["regime"] == overview.regime.value == "uptrend"
        assert rep_body["market"]["regime_position_range"] == {"min_pct": "60", "max_pct": "90"}
        assert not any(g["key"] == "market.regime" for g in rep_body["market"]["gaps"])
        assert any(
            DISPLAY_NOTICE in item["text"] and COVERAGE_NOTICE in item["text"]
            for item in rep_body["market"]["summary"]
        )
        # No licence UUID leaked into body or summary.
        assert str(lid) not in json.dumps(rep_body, ensure_ascii=False)
        assert str(lid) not in json.dumps(rep_row.summary, ensure_ascii=False)

        # 2. Every stock's sector_market.f.market_regime carries estimate evidence and stays declared.
        for stock in rep_body["stocks"]:
            sm = next(d for d in stock["dimensions"] if d["dimension"] == "sector_market")
            assert not any(g["key"] == "f.market_regime" for g in sm["gaps"])
            ref = next(r for r in sm["feature_refs"] if r["feature_key"] == "f.market_regime")
            assert ref["status"] == "declared"
            (ev_id,) = ref["evidence_ids"]
            ev = next(e for e in rep_body["evidence"] if e["id"] == ev_id)
            assert ev["value"] == "uptrend" and ev["epistemic_type"] == "estimate"

        # 3. ArchivedReport parses new body cleanly and retains extra='forbid' on body.market.
        parsed = ArchivedReport.model_validate(rep_body)
        assert parsed.market.regime == MarketRegime.UPTREND
        bad_body = json.loads(json.dumps(rep_body))
        bad_body["market"]["market_regime_extra"] = {"algo": ALGO_VERSION}
        with pytest.raises(ValidationError):
            ArchivedReport.model_validate(bad_body)

        # 4. Frozen metadata lives in daily_reports.summary['market_regime'] and drives input_hash.
        mr_meta = rep_row.summary["market_regime"]
        assert mr_meta["algo_version"] == ALGO_VERSION
        assert mr_meta["display_notice"] == DISPLAY_NOTICE
        assert mr_meta["coverage_notice"] == COVERAGE_NOTICE
        assert mr_meta["thresholds"]["unverified"] is True
        assert len(mr_meta["daily_coverage"]) == 21
        old_body_json = report_service.canonical(rep_body)
        old_summary_json = report_service.canonical(rep_row.summary)

        # 5. Summary-only change produces a new revision while old archive stays immutable!
        short_owner, short_lid = seed_owner(conn)
        conn.execute(insert(watchlist_items).values(user_id=short_owner, security_code=SH_CODES[0]))
        _seed_index_versions(conn, short_lid, [(days[-1], Decimal(3500)), (days[-2], Decimal(3490))])
        rev1_id = report_service.build(conn, short_owner, target, cutoff)
        rev1_row = conn.execute(select(daily_reports).where(daily_reports.c.id == rev1_id)).one()
        assert rev1_row.body["market"]["regime"] is None
        assert rev1_row.body["market"]["regime_position_range"] is None
        assert rev1_row.summary["market_regime"]["index_ma60_valid"] == 2
        # Top-level and per-stock gap carry the exact same cause!
        top_regime_gap = next(g for g in rev1_row.body["market"]["gaps"] if g["key"] == "market.regime")
        stock_sm = next(
            d for d in rev1_row.body["stocks"][0]["dimensions"] if d["dimension"] == "sector_market"
        )
        stock_regime_gap = next(g for g in stock_sm["gaps"] if g["key"] == "f.market_regime")
        assert top_regime_gap["message"] in stock_regime_gap["message"]

        # Same cutoff rebuild with no changes reuses rev1_id.
        assert report_service.build(conn, short_owner, target, cutoff) == rev1_id

        # Now add a 3rd index bar (regime stays None, body.market.regime stays None,
        # summary['market_regime']['index_ma60_valid'] changes 2 -> 3): must change input_hash & bump rev!
        _seed_index_versions(conn, short_lid, [(days[-3], Decimal(3480))])
        rev2_id = report_service.build(conn, short_owner, target, cutoff)
        assert rev2_id != rev1_id
        rev2_row = conn.execute(select(daily_reports).where(daily_reports.c.id == rev2_id)).one()
        assert rev2_row.revision == rev1_row.revision + 1
        assert rev2_row.summary["input_hash"] != rev1_row.summary["input_hash"]
        assert rev2_row.summary["market_regime"]["index_ma60_valid"] == 3
        # Verify old archive row untouched.
        refetched_rep = conn.execute(select(daily_reports).where(daily_reports.c.id == rep_id)).one()
        assert report_service.canonical(refetched_rep.body) == old_body_json
        assert report_service.canonical(refetched_rep.summary) == old_summary_json

        # 6. RC3 & strategy catalog isolation: f.market_regime stays declared, 0 feature_bars_daily rows,
        #    and RC3 evaluates to unknown with 0 flags.
        cat_status = conn.scalar(
            select(feature_catalog.c.status).where(feature_catalog.c.feature_key == "f.market_regime")
        )
        assert cat_status == "declared"
        assert conn.scalar(select(func.count()).select_from(feature_bars_daily)) == 0
        settings = Settings(app_env="test", database_url=None, redis_url=None, _env_file=None)
        risk_eval = evaluate_risk(conn, owner, SH_CODES[0], None, settings, cutoff)
        rc3 = next(c for c in risk_eval["controls"] if c["control"] == "total_exposure")
        assert rc3["state"] == "unknown" and rc3["flags"] == []


@pytest.mark.parametrize("delta", [-1, 0, 1])
@pytest.mark.parametrize("rising", [True, False])
def test_g1_thresholds_from_integer_counts(delta: int, rising: bool) -> None:
    days = _open_days(61)
    index = {d: Decimal(3000 + (i if rising else -i)) for i, d in enumerate(days)}
    counts = [1505] * 10 + [3500 if rising else 2499] * 10 + [1505]
    counts[10] += delta
    breadth = {
        d: BreadthDay(
            d, 2500, 2500, 2505, 2505, n, Decimal(n) / 5005, "daily_bars", None
        )
        for d, n in zip(days[-21:], counts, strict=True)
    }
    result = evaluate_from_series(days, index, breadth, target_day=days[-1])
    expected = MarketRegime.RANGE
    if rising and delta > 0:
        expected = MarketRegime.UPTREND
    if not rising and delta < 0:
        expected = MarketRegime.DOWNTREND
    assert result.regime == expected
    assert result.summary_meta["breadth_sma20"] == ("0.5000" if rising else "0.4000")


def test_g1_replay_past_six_and_break_on_missing_candidate(isolated_pg: Engine) -> None:
    from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner

    days = _open_days(67)
    day = days[-1]
    cutoff = dt.datetime.combine(day, dt.time(17, 30), BEIJING)
    with isolated_pg.begin() as conn:
        owner, lid = seed_owner(conn)
        _seed_full_uptrend_fixture(
            conn, lid, days, cutoff=cutoff,
            close_fn=lambda i: Decimal(3000 if i in (61, 63, 65) else 3000 + i * 10),
        )
        result = market_regime.read(conn, owner, lid, day, cutoff)
        assert result.regime == MarketRegime.UPTREND
        meta = result.summary_meta
        assert [c["state"] for c in meta["candidates_latest_first"]] == [
            "uptrend", "range", "uptrend", "range", "uptrend", "range", "uptrend", "uptrend"
        ]
        assert len(meta["daily_coverage"]) == 27
        for offset in (2, 7):
            with conn.begin_nested() as sp:
                conn.execute(delete(daily_bars).where(daily_bars.c.trade_date == days[-offset]))
                broken = market_regime.read(conn, owner, lid, day, cutoff)
                assert broken.regime is None and broken.summary_meta["chain_broken"]
                assert broken.summary_meta["breadth_window_valid"] == 19
                assert str(days[-offset]) in (broken.gap_message or "")
                sp.rollback()


def test_g1_refuses_foreign_revoked_or_paused_and_reproves_trades(isolated_pg: Engine) -> None:
    from app.db.tables.licences import user_data_licences as licences
    from app.marketdata.realtime_close import validated_rows

    from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner

    days = _open_days(61)
    day = days[-1]
    cutoff = dt.datetime.combine(day, dt.time(17, 30), BEIJING)
    with isolated_pg.begin() as conn:
        owner, lid = seed_owner(conn)
        stranger, _ = seed_owner(conn)
        _seed_full_uptrend_fixture(conn, lid, days, cutoff=cutoff)
        assert market_regime.read(conn, stranger, lid, day, cutoff).summary_meta["issue"] == "no_licence"
        for fields in (
            {"paused_until": cutoff + dt.timedelta(seconds=1)},
            {"expires_on": days[-2]},
            {"deleted_at": cutoff + dt.timedelta(days=1), "ciphertext": None, "licence_hmac": None},
        ):
            with conn.begin_nested() as sp:
                conn.execute(update(licences).where(licences.c.id == lid).values(**fields))
                rejected = market_regime.read(conn, owner, lid, day, cutoff)
                assert rejected.regime is None and rejected.summary_meta["issue"] == "no_licence"
                sp.rollback()

        code = SH_CODES[0]
        where = quotes_snapshot.c.code == code
        row = conn.execute(select(quotes_snapshot).where(where)).one()
        trades, _ = validated_rows([code], [row.payload], lid, row.fetched_at)
        assert trades[0]["is_suspended"] is None
        payload = trades[0]["payload"]
        assert isinstance(payload, dict)
        conn.execute(update(quotes_snapshot).where(where).values(payload=payload))
        assert market_regime.read(conn, owner, lid, day, cutoff).regime == MarketRegime.UPTREND
        sparse = {k: v for k, v in payload.items() if k not in ("l", "h", "v", "cje", "pc")}
        for invalid in (
            sparse, {**payload, "yc": "1e1000000"}, {**payload, "yc": "1e-10"},
            {**payload, "pc": "-1"}, {**payload, "shares_per_unit": "1"},
            {**payload, "v": "1"}, {**payload, "cje": "0"}, {**payload, "is_suspended": True},
        ):
            conn.execute(update(quotes_snapshot).where(where).values(payload=invalid))
            bad = market_regime.read(conn, owner, lid, day, cutoff)
            last = bad.summary_meta["daily_coverage"][-1]
            assert bad.regime is None
            assert (last["sh_valid"], last["sh_total"], last["advancing"]) == (1, 2, 3)
        conn.execute(update(quotes_snapshot).where(where).values(payload=sparse, is_suspended=False))
        assert market_regime.read(conn, owner, lid, day, cutoff).regime == MarketRegime.UPTREND


def test_g1_index_excludes_closed_days_early_and_bad_closes(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import IntegrityError

    from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner

    days = _open_days(5)
    day = days[-1]
    weekend = next(d for d in days if d.weekday() == 4) + dt.timedelta(days=1)
    cutoff = dt.datetime.combine(day, dt.time(17, 30), BEIJING)
    with isolated_pg.begin() as conn:
        _, lid = seed_owner(conn)
        _seed_calendar(conn, days, dt.datetime.combine(days[0], dt.time(8), BEIJING))
        # The table also enforces the 15:30 boundary. Do not disable its constraint.
        with pytest.raises(IntegrityError, match="final_at"), conn.begin_nested():
            _seed_index_versions(conn, lid, [(day, Decimal(1))], seen_time=dt.time(15, 29))
        _seed_index_versions(
            conn, lid, [(weekend, Decimal(1)), (days[-2], Decimal(0)), (day, Decimal(1))]
        )
        series = index_regime.read_benchmark_series(conn, lid, day, cutoff)
        assert series.open_days == tuple(days)
        assert list(series.closes) == [day]

    # Repeat the evidence checks with incomplete result rows, as in TT119.
    _check_incomplete_projection(monkeypatch)


def _check_incomplete_projection(monkeypatch: pytest.MonkeyPatch) -> None:
    day = dt.date(2026, 6, 30)
    cutoff = dt.datetime.combine(day, dt.time(17, 30), BEIJING)
    owner, licence = uuid.uuid4(), uuid.uuid4()
    conn = MagicMock(spec=Connection)
    result = conn.execute.return_value
    partial = SimpleNamespace(date=day)
    result.all.return_value = [partial]
    assert not index_regime.read_benchmark_series(conn, licence, day, cutoff).day_verified_open
    assert not index_regime.verified_report_sessions(conn, day, cutoff, 1)
    assert index_regime.read(conn, licence, day, cutoff).gap

    calendar = SimpleNamespace(
        date=day, is_open=True, source="mairui", first_seen_at=cutoff, fetched_at=cutoff,
    )
    result.all.return_value = [calendar]
    assert index_regime.verified_report_sessions(conn, day, cutoff, 1) == (day,)
    result.all.return_value = [calendar, SimpleNamespace(
        date=day - dt.timedelta(days=2), is_open=True, source="mairui",
        first_seen_at=cutoff, fetched_at=cutoff,
    )]
    assert not index_regime.verified_report_sessions(conn, day, cutoff, 2)
    result.all.return_value = [SimpleNamespace(
        date=day, is_open=True, source=None, first_seen_at=None, fetched_at=None,
    )]
    monkeypatch.setattr(index_regime, "_audited_calendar", lambda *_: None)
    assert not index_regime.verified_report_sessions(conn, day, cutoff, 1)
    result.all.side_effect = [[calendar], [SimpleNamespace(trade_date=day)]]
    series = index_regime.read_benchmark_series(conn, licence, day, cutoff)
    assert series.day_verified_open and not series.closes

    monkeypatch.setattr("app.marketdata.daily_snapshot.active_licence_id", lambda *_: licence)
    days = tuple(_open_days(21, day))
    full = index_regime.BenchmarkSeries(True, days, cutoff, {}, {})
    monkeypatch.setattr(index_regime, "read_benchmark_series", lambda *_: full)
    result.all.side_effect = [[], [SimpleNamespace(code=SH_CODES[0])]]
    refused = market_regime.read(conn, owner, licence, day, cutoff)
    assert refused.regime is None
    assert "证据字段不完整" in (refused.gap_message or "")
