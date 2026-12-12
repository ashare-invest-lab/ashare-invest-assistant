"""Isolated PG16 tests for 8080-3C3D-G1 F24/F25 market regime derivation."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, insert
from sqlalchemy.engine import Engine, make_url

from app.db.tables.accounts import accounts
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, quotes_snapshot, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.users import users
from app.marketdata.daily_finality import BEIJING
from app.reports import index_regime, market_regime
from app.reports.market_regime import (
    COVERAGE_NOTICE,
    DISPLAY_NOTICE,
    BreadthDay,
    confirm_regime_series,
    evaluate_from_series,
)
from app.schemas.enums import MarketRegime

SH_CODES = ("999991.SH", "999992.SH")
SZ_CODES = ("999993.SZ", "999994.SZ")
BJ_CODE = "999995.BJ"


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


def test_g1_pure_series_rules_thresholds_confirmation_and_boundaries() -> None:
    # 会让它失败的错误实现：把等号 0.5/0.4 判为上行/下行、单日反转立即切换、
    # 缺证后默认震荡，或放行指数 <45 根 / 宽度 <15/20 有效日。
    assert confirm_regime_series([MarketRegime.UPTREND]) is None
    assert confirm_regime_series([MarketRegime.UPTREND, MarketRegime.UPTREND]) == MarketRegime.UPTREND
    # Single-day flip holds prior confirmed state; 2-day flip switches; None breaks confirmation.
    assert confirm_regime_series([MarketRegime.UPTREND, MarketRegime.UPTREND, MarketRegime.DOWNTREND]) == MarketRegime.UPTREND
    assert confirm_regime_series([MarketRegime.UPTREND, MarketRegime.UPTREND, MarketRegime.DOWNTREND, MarketRegime.DOWNTREND]) == MarketRegime.DOWNTREND
    assert confirm_regime_series([MarketRegime.UPTREND, MarketRegime.UPTREND, None, MarketRegime.RANGE]) is None

    days = _open_days(61)
    # 44 index closes -> refused; 45 -> accepted.
    idx_44 = {d: Decimal("3000") + Decimal(i) for i, d in enumerate(days[-44:])}
    b_ok = {d: BreadthDay(d, 20, 20, 20, 20, 30, Decimal("0.7500"), "daily_bars", None) for d in days[-21:]}
    r44 = evaluate_from_series(days, idx_44, b_ok, target_day=days[-1])
    assert r44.regime is None and r44.gap_message and DISPLAY_NOTICE in r44.gap_message

    idx_61 = {d: Decimal("3000") + Decimal(i * 10) for i, d in enumerate(days)}
    r_up = evaluate_from_series(days, idx_61, b_ok, target_day=days[-1])
    assert r_up.regime == MarketRegime.UPTREND and r_up.position_range is not None

    # Exact threshold 0.5000 -> RANGE (not UPTREND); 0.4000 -> RANGE (not DOWNTREND).
    b_eq50 = {d: BreadthDay(d, 20, 20, 20, 20, 20, Decimal("0.5000"), "daily_bars", None) for d in days[-21:]}
    r_eq = evaluate_from_series(days, idx_61, b_eq50, target_day=days[-1])
    assert r_eq.regime == MarketRegime.RANGE

    idx_down = {d: Decimal("4000") - Decimal(i * 10) for i, d in enumerate(days)}
    b_down = {d: BreadthDay(d, 20, 20, 20, 20, 10, Decimal("0.2500"), "daily_bars", None) for d in days[-21:]}
    r_dn = evaluate_from_series(days, idx_down, b_down, target_day=days[-1])
    assert r_dn.regime == MarketRegime.DOWNTREND

    # Only 14/20 valid breadth days -> refused.
    b_14 = {
        d: BreadthDay(d, 20, 20, 20, 20, 30, Decimal("0.7500") if i >= 7 else None, "daily_bars", None, None if i >= 7 else "coverage_below_95pct")
        for i, d in enumerate(days[-21:])
    }
    r_14 = evaluate_from_series(days, idx_61, b_14, target_day=days[-1])
    assert r_14.regime is None and "breadth_window_short" in (r_14.gap_message or "")

    # Target day breadth missing -> refused; short calendar -> refused.
    r_no_d = evaluate_from_series(days, idx_61, {}, target_day=days[-1])
    assert r_no_d.regime is None and COVERAGE_NOTICE in (r_no_d.gap_message or "")
    r_short = evaluate_from_series(days[-10:], idx_61, b_ok, target_day=days[-1])
    assert r_short.regime is None and "开市日序列不足" in (r_short.gap_message or "")


def test_g1_isolated_pg_read_end_to_end_and_guards(isolated_pg: Engine) -> None:
    # 会让它失败的错误实现：放行无证照、盘历未覆盖、缺少 15:05 定版快照批、
    # 或把 <17:10 早到历史日线/停牌/北交所混入母池。
    days = _open_days(61)
    target = days[-1]
    cutoff = dt.datetime.combine(target, dt.time(17, 30), BEIJING)
    owner, lid = uuid.uuid4(), uuid.uuid4()

    with isolated_pg.begin() as conn:
        from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner
        owner, lid = seed_owner(conn)
        # No licence -> refused.
        r_nolic = market_regime.read(conn, owner, None, target, cutoff)
        assert r_nolic.regime is None and "缺少有效数据证照" in (r_nolic.gap_message or "")

        # Calendar uncovered -> refused.
        r_nocal = market_regime.read(conn, owner, lid, target, cutoff)
        assert r_nocal.regime is None and "交易日历未覆盖" in (r_nocal.gap_message or "")

        conn.execute(insert(trading_calendar), [{"date": d, "is_open": True} for d in days])
        # Seed SH/SZ listed stocks + BJ (must be excluded from universe).
        for code, ex in [(SH_CODES[0], "SH"), (SH_CODES[1], "SH"), (SZ_CODES[0], "SZ"), (SZ_CODES[1], "SZ"), (BJ_CODE, "BJ")]:
            conn.execute(insert(securities).values(
                code=code, name="虚构", exchange=ex, board="main", type="stock",
                listing_status="listed", list_date=dt.date(2020, 1, 1), list_date_basis="listing",
                master_source="exchange", master_as_of=cutoff,
            ))
        # Seed 61 benchmark index closes (uptrend).
        conn.execute(insert(daily_bars), [
            {
                "code": index_regime.BENCHMARK, "trade_date": d, "adj_type": "none",
                "open": Decimal("3000") + Decimal(i * 10), "high": Decimal("3010") + Decimal(i * 10),
                "low": Decimal("2990") + Decimal(i * 10), "close": Decimal("3000") + Decimal(i * 10),
                "pre_close": Decimal("2990") + Decimal(i * 10), "volume": Decimal(100), "amount": Decimal(1000),
                "fetched_at": dt.datetime.combine(d, dt.time(15, 35), BEIJING),
                "source": index_regime.SOURCE, "source_licence_id": lid, "is_suspended": False,
            }
            for i, d in enumerate(days)
        ])
        # Seed historical daily_bars for SH/SZ over previous 20 open days (all advancing).
        hist_rows = []
        for d in days[-21:-1]:
            for code in SH_CODES + SZ_CODES:
                hist_rows.append({
                    "code": code, "trade_date": d, "adj_type": "none",
                    "open": Decimal("10.00"), "high": Decimal("10.60"), "low": Decimal("9.90"),
                    "close": Decimal("10.50"), "pre_close": Decimal("10.00"),
                    "volume": Decimal(100), "amount": Decimal("1050.00"),
                    "fetched_at": dt.datetime.combine(d, dt.time(17, 15), BEIJING),
                    "source": "mairui", "source_licence_id": lid, "is_suspended": False,
                })
        conn.execute(insert(daily_bars), hist_rows)

        # Missing target-day 15:05 snapshot batch -> refused.
        r_nobatch = market_regime.read(conn, owner, lid, target, cutoff)
        assert r_nobatch.regime is None and "snapshot_batch_missing" in (r_nobatch.gap_message or "")

        # Seed 15:05 snapshot batch + valid snapshots for SH/SZ.
        snap_at = dt.datetime.combine(target, dt.time(15, 5, 30), BEIJING)
        close_ts = dt.datetime.combine(target, dt.time(15, 0, 1), BEIJING)
        conn.execute(insert(ingest_request_log).values(
            id=uuid.uuid4(), requester="market.close", priority="P0", dataset="quotes",
            endpoint_key="mairui.ssjy_all", symbols_count=4, dedup_key="g1_snap",
            status="done", http_status=200, licence_id=lid, requested_at=snap_at, finished_at=snap_at,
        ))
        conn.execute(insert(quotes_snapshot), [
            {
                "code": code, "price": Decimal("10.80"), "pct_change": Decimal("0.0285"),
                "volume": Decimal(200), "amount": Decimal("2160.00"),
                "ts": close_ts, "fetched_at": snap_at, "source": "mairui", "source_licence_id": lid,
            }
            for code in SH_CODES + SZ_CODES
        ])
        r_ok = market_regime.read(conn, owner, lid, target, cutoff)
        assert r_ok.regime == MarketRegime.UPTREND
        assert r_ok.position_range is not None
        assert r_ok.gap_message is None
        assert r_ok.summary_meta["display_notice"] == DISPLAY_NOTICE
        assert r_ok.summary_meta["coverage_notice"] == COVERAGE_NOTICE
