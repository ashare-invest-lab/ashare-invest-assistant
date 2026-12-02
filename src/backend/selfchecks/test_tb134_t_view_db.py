# ruff: noqa: S101, E501
"""T-B134：t_view 取数的连库自检（合成分钟线，不用真实样本，不出网、不调用麦蕊）。

契约：``git show 1fe3ab9:docs/contracts/intraday-bars.md`` §3.3、§3.5（today 只用 mairui）、§3.8（过去 5 个有成交交易日、停牌顺延、分母每日一次缓存）。
隔离 PG：只在 o61-pg 127.0.0.1:55461 自建临时库 ``o61_tmp_b133_*``（复用 T-B133 的建删辅助），用后 DROP；不 down -v。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import Connection, create_engine, insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine

from app.aggregates import t_view as tv
from app.db.tables.market import daily_bars, minute_bars, trading_calendar
from selfchecks.test_tb127_daily_bars import _upgrade
from selfchecks.test_tb133_tdx_db import temp_db

BJ = dt.timezone(dt.timedelta(hours=8))
TODAY = dt.date(2026, 11, 10)
NOW = dt.datetime.combine(TODAY, dt.time(9, 40), BJ)
# 与 CI 包装器 test_tb134_t_view_db_r25 的虚构证书 ID 一致。
FIXTURE_LICENCE_ID = UUID(int=0x134D0)
# 过去 6 个开市日（11-02 至 11-09，跳过周末）；11-05 停牌、没有分钟线
PAST = [dt.date(2026, 11, d) for d in (2, 3, 4, 5, 6, 9)]


@pytest.fixture(scope="module")
def db() -> Iterator[Engine]:
    with temp_db() as url:
        _upgrade(url, "head")
        engine = create_engine(url)
        try:
            yield engine
        finally:
            engine.dispose()


def _row(code: str, day: dt.date, hh: int, mm: int, vol: int, source: str) -> dict[str, object]:
    ts = dt.datetime.combine(day, dt.time(hh, mm), BJ)
    return {
        "code": code,
        "ts": ts,
        "open": 10,
        "high": 10,
        "low": 10,
        "close": 10,
        "volume": vol,
        "amount": vol * 10,
        "source": source,
        "source_licence_id": FIXTURE_LICENCE_ID if source == "mairui" else None,
        "fetched_at": ts,
        "is_final": True,
    }


def _day_rows(
    code: str, day: dt.date, total_volume: int, source: str = "mairui"
) -> list[dict[str, object]]:
    # 将原日总量分到 240 根，余数逐根分配，保留原量比口径。
    volume, remainder = divmod(total_volume, 240)
    labels = [
        dt.datetime.combine(day, start, BJ) + dt.timedelta(minutes=offset)
        for start in (dt.time(9, 31), dt.time(13, 1))
        for offset in range(120)
    ]
    return [
        _row(code, day, ts.hour, ts.minute, volume + int(i < remainder), source)
        for i, ts in enumerate(labels)
    ]


def _seed_calendar(conn: Connection) -> None:
    conn.execute(
        pg_insert(trading_calendar).on_conflict_do_update(
            index_elements=[trading_calendar.c.date], set_={"is_open": True}
        ),
        [{"date": day, "is_open": True} for day in [*PAST, TODAY]],
    )


def test_t_view_volume_ratio_skips_suspended_days(db: Engine) -> None:
    tv._HISTORY.clear()
    rows = []
    for i, day in enumerate(PAST):
        if day == dt.date(2026, 11, 5):
            continue  # 停牌：无分钟线，向前顺延
        rows.extend(_day_rows("999991.SH", day, 200 * (i + 1)))
    rows.append(_row("999991.SH", TODAY, 9, 31, 999, "mairui"))  # 当日不进分母
    with db.begin() as conn:
        _seed_calendar(conn)
        conn.execute(insert(minute_bars), rows)
        missing = tv.history_volumes(conn, "999991.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
        assert missing.missing == ((dt.date(2026, 11, 5), 240),)
        assert missing.details == (tv.MinuteShortfall(dt.date(2026, 11, 5), 240, 0, 0),)
        conn.execute(insert(daily_bars).values(
            code="999991.SH", trade_date=dt.date(2026, 11, 5), adj_type="none",
            source="mairui", source_licence_id=FIXTURE_LICENCE_ID,
            fetched_at=NOW, is_suspended=True,
        ))
    with db.connect() as conn:
        got = tv.history_volumes(conn, "999991.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
    # 取 11-09、11-06、11-04、11-03、11-02，跳过 11-05
    assert got == tv.History((Decimal(1200), Decimal(1000), Decimal(600), Decimal(400), Decimal(200)))


def test_t_view_history_cached_once_per_day(db: Engine) -> None:
    # T-B134b：按 T-A149 ⑥ 只缓存非空结果，故首次即给满 5 日，再改历史验证当天不刷新
    tv._HISTORY.clear()
    with db.begin() as conn:
        _seed_calendar(conn)
        conn.execute(
            insert(minute_bars), [row for day in PAST[1:] for row in _day_rows("999992.SH", day, 50)]
        )
    with db.connect() as conn:
        first = tv.history_volumes(conn, "999992.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
        # 将 11:30 的零量修订为 50 股，最近一日总量从 50 增至 100 股。
        revised = _row("999992.SH", PAST[-1], 11, 30, 50, "mairui")
        revised.update(revision=1, fetched_at=NOW)
        conn.execute(insert(minute_bars), revised)
        conn.commit()
        cached = tv.history_volumes(conn, "999992.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
        assert cached == first == tv.History((Decimal(50),) * 5)
        tv._HISTORY.clear()
        refreshed = tv.history_volumes(conn, "999992.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
        assert refreshed.volumes[0] == Decimal(100)
        later = NOW + dt.timedelta(minutes=1)
        revised.update(revision=2, fetched_at=later, is_final=False)
        conn.execute(insert(minute_bars), revised)
        result = tv.history_volumes(conn, "999992.SH", TODAY, later, licence=FIXTURE_LICENCE_ID)
        assert result.missing == ((PAST[-1], 1),)
        assert result.details == (tv.MinuteShortfall(PAST[-1], 0, 1, 0),)
        assert "已到待定稿 1 根" in tv._history_gap(result.details).message
        provisional = _day_rows("999992.SH", PAST[-1], 100)
        for row in provisional:
            row.update(revision=3, fetched_at=later, is_final=False)
        conn.execute(insert(minute_bars), provisional)
        result = tv.history_volumes(conn, "999992.SH", TODAY, later, licence=FIXTURE_LICENCE_ID)
        assert result.volumes[0] is None
        assert result.details == (tv.MinuteShortfall(PAST[-1], 0, 240, 0),)
        gap = tv._history_gap(result.details)
        assert gap.reason == tv.GapReason.NOT_YET_PUBLISHED
        assert "已收到 240 根" in gap.message
        provisional[0].update(revision=4, close=None)
        conn.execute(insert(minute_bars), provisional[0])
        result = tv.history_volumes(conn, "999992.SH", TODAY, later, licence=FIXTURE_LICENCE_ID)
        assert result.details == (tv.MinuteShortfall(PAST[-1], 0, 239, 1),)
        assert "无效 1 根" in tv._history_gap(result.details).message


def test_t_view_volume_ratio_null_not_cached(db: Engine) -> None:
    # T-A149 ⑥：首次历史不足（量比为空）不缓存，同日补齐后下次请求得到非空量比
    tv._HISTORY.clear()
    with db.begin() as conn:
        _seed_calendar(conn)
        conn.execute(
            insert(minute_bars), [row for day in PAST[:3] for row in _day_rows("999995.SH", day, 240)]
        )
    with db.connect() as conn:
        first = tv.history_volumes(conn, "999995.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
        assert first.missing == tuple((day, 240) for day in reversed(PAST[3:]))
        assert tv.volume_ratio(Decimal(240), 1, first.volumes, missing=first.missing)[0] is None
        conn.execute(
            insert(minute_bars), [row for day in PAST[3:] for row in _day_rows("999995.SH", day, 240)]
        )
        conn.commit()
        again = tv.history_volumes(conn, "999995.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
    assert len(again.volumes) == 5
    assert tv.volume_ratio(Decimal(240), 1, again.volumes) == ("240.00", None)


def test_t_view_ignores_tdx_local(db: Engine) -> None:
    now = dt.datetime.combine(TODAY, dt.time(9, 32, 30), BJ)
    # 已抓取的未结束分钟线仍须按结束标签排除。
    unfinished = _row("999994.SH", TODAY, 9, 33, 100, "mairui")
    unfinished["fetched_at"] = now - dt.timedelta(seconds=30)
    with db.begin() as conn:
        _seed_calendar(conn)
        conn.execute(
            insert(minute_bars),
            [
                *_day_rows("999993.SH", PAST[-1], 240, "tdx_local"),
                _row("999993.SH", TODAY, 9, 31, 100, "tdx_local"),
                _row("999994.SH", TODAY, 9, 31, 100, "mairui"),
                unfinished,
            ],
        )
    with db.connect() as conn:
        missing = tv.history_volumes(conn, "999993.SH", TODAY, NOW, licence=FIXTURE_LICENCE_ID)
        assert missing.missing == tuple((day, 240) for day in reversed(PAST[1:]))
        assert tv.today_bars(conn, "999993.SH", TODAY, now, licence=FIXTURE_LICENCE_ID) == []
        got = tv.today_bars(conn, "999994.SH", TODAY, now, licence=FIXTURE_LICENCE_ID)
    assert [b.ts for b in got] == [
        dt.datetime.combine(TODAY, dt.time(9, 31), BJ)
    ]  # 晚于 now 的不计


def test_t_view_uses_only_owned_visible_revision(db: Engine) -> None:
    code = "999992.SH"
    stamp = NOW.replace(hour=14, minute=57)
    base = _row(code, TODAY, 14, 57, 10, "mairui")
    base.update(low=12, high=12, close=12, amount=12_000, is_final=False)
    revision = {**base, "revision": 1, "volume": 12, "amount": 14_400}
    late = {**revision, "revision": 2, "fetched_at": stamp + dt.timedelta(days=1)}
    foreign = {**revision, "revision": 3, "source_licence_id": UUID(int=999)}
    with db.connect() as conn:
        for row in [base, revision, late, foreign]:
            conn.execute(insert(minute_bars).values(**row))
        bars = tv.today_bars(conn, code, TODAY, stamp, licence=FIXTURE_LICENCE_ID)
        current = [b for b in bars if b.ts == stamp]
        assert len(current) == 1
        assert current[0].volume == Decimal(1200)
        assert current[0].amount == Decimal(14400)
        assert current[0].is_final is False
        view = tv.build(
            code=code, security_type=tv.SecurityType.STOCK, base_qty=Decimal(20),
            sold_today=Decimal(0), holding_sellable=None, bars=current, history=(),
            now=stamp.replace(hour=15, minute=0), trading_day=True, scheduled=False,
            interval_s=60, thresholds=None,
        )
        assert (view.vwap, view.dev_pct, view.volume_ratio) == ("12.00", "0.0000", None)
        assert any(g.message.startswith("今日分时尚未定稿") for g in view.gaps)
        incomplete = {**base, "ts": stamp - dt.timedelta(minutes=1), "close": None}
        conn.execute(insert(minute_bars).values(**incomplete))
        bars = tv.today_bars(conn, code, TODAY, stamp, licence=FIXTURE_LICENCE_ID)
        assert len(bars) == 1
        assert bars[0].incomplete
