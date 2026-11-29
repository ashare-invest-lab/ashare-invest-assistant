"""Fictional close-limit fixtures in per-test isolated PostgreSQL databases."""

# ruff: noqa: S101
import datetime as dt
from pathlib import Path
from uuid import UUID

import pytest
import yaml
from sqlalchemy import Connection, insert
from tests.backend.unit.test_gdata_c4_overview_pg import pg as pg
from tests.backend.unit.test_gdata_c4_overview_pg import pg_engine as pg_engine

from app.aggregates import market_overview
from app.aggregates.models import MarketClock
from app.db.tables import market
from app.db.tables.market import trading_calendar
from app.db.tables.strategy import market_rule_versions
from app.marketdata import daily_snapshot
from app.schemas.enums import GapReason, MarketSession

OLD_RULE = dt.date(2023, 8, 28)
OLD_DAY = dt.date(2026, 7, 3)
NEW_DAY = dt.date(2026, 7, 6)
OLD_LIST_DATE = dt.date(2020, 1, 1)
LICENCE = UUID(int=1)
CODE_A, CODE_B = "TEST-A.SH", "TEST-B.SH"


def at(day: dt.date, hour: int = 18) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour), market_overview.BEIJING)


@pytest.fixture(scope="module")
def rule_segments(repo_root: Path) -> dict[dt.date, dict[str, object]]:
    config = yaml.safe_load((repo_root / "config/market_rules.yaml").read_text(encoding="utf-8"))
    return {
        dt.date.fromisoformat(segment["effective_from"]): segment for segment in config["segments"]
    }


def seed_rule(
    pg: Connection, day: dt.date, rules: dict[str, object], created_at: dt.datetime,
    *, source_note: str | None = "虚构规则快照夹具",
) -> None:
    pg.execute(
        insert(market_rule_versions).values(
            effective_from=day, created_at=created_at, rules=rules, source_note=source_note
        )
    )


@pytest.fixture
def versions(pg: Connection, rule_segments: dict[dt.date, dict[str, object]]) -> None:
    for day in (OLD_RULE, NEW_DAY):
        seed_rule(pg, day, rule_segments[day], at(OLD_RULE))


def seed_stock(
    pg: Connection,
    code: str,
    *,
    board: str | None = "main",
    list_date: dt.date | None = OLD_LIST_DATE,
    risk_flag: str | None = None,
    listed_from: dt.date | None = None,
) -> None:
    pg.execute(
        insert(market.securities).values(
            code=code, name=code, type="stock", exchange=code.rsplit(".", 1)[1],
            listing_status="listed", list_date=list_date, board=board, risk_flag=risk_flag,
        )
    )
    pg.execute(
        insert(market.security_listing_status_history).values(
            code=code, listing_status="listed", reason="exchange_list",
            valid_from=listed_from or list_date or OLD_LIST_DATE,
        )
    )


def seed_bar(
    pg: Connection, code: str, day: dt.date, close: str | None = "11", *,
    volume: int | None = 100, suspended: bool = False, pre_close: int | None = 10,
    fetched_at: dt.datetime | None = None,
) -> None:
    # 直接 INSERT 只用于隔离临时 PostgreSQL 库中的虚构日线夹具。
    pg.execute(
        insert(market.daily_bars).values(
            code=code, trade_date=day, close=close, pre_close=pre_close, volume=volume,
            amount=1000, is_suspended=suspended, source="mairui", source_licence_id=LICENCE,
            fetched_at=fetched_at or at(day),
        )
    )


def seed_risk(
    pg: Connection, code: str, flag: str | None, start: dt.date, end: dt.date | None = None
) -> None:
    values = {"code": code, "risk_flag": flag, "valid_from": start, "valid_until": end}
    pg.execute(insert(market.security_risk_flag_history).values(**values))


def counts(
    pg: Connection, day: dt.date, *, as_of: dt.datetime | None = None
) -> tuple[int | None, int | None]:
    # 与生产 close 池同一函数组池。
    stocks = market_overview._close_stock_rows(pg, day)
    return market_overview._limit_counts(
        [], True, conn=pg, stocks=stocks, as_of=as_of or at(day), observed_day=day, licence=LICENCE
    )


@pytest.fixture
def overview_licence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_args: LICENCE)


def assert_overview_limits(
    overview: market_overview.MarketOverview, expected: tuple[int | None, int | None]
) -> None:
    breadth = overview.breadth
    assert breadth is not None
    assert (breadth.limit_up, breadth.limit_down) == expected
    reasons = [gap.reason for gap in overview.gaps if gap.key == "market.breadth.limit_counts"]
    assert reasons == ([GapReason.NO_SOURCE] if expected == (None, None) else [])


@pytest.mark.usefixtures("versions")
@pytest.mark.parametrize("board", ["main", "chinext", "star"])
def test_board_limits_count_both_sides(pg: Connection, board: str) -> None:
    prices = ("11", "9", "10.99", "9.01") if board == "main" else ("12", "8", "11.99", "8.01")
    for i, price in enumerate(prices):
        code = f"TEST-{i}.SH"
        # 创业板和科创板不使用主板 ST 规则，即使现态有风险警示且没有 ST 历史。
        seed_stock(pg, code, board=board, risk_flag="st" if board != "main" else None)
        seed_bar(pg, code, OLD_DAY, price)
    assert counts(pg, OLD_DAY) == (1, 1)


@pytest.mark.usefixtures("versions")
def test_rule_change_uses_observed_day(pg: Connection) -> None:
    for code, price in ((CODE_A, "10.50"), (CODE_B, "9.50")):
        seed_stock(pg, code, risk_flag="st")
        seed_risk(pg, code, "st", OLD_RULE)
        for day in (OLD_DAY, NEW_DAY):
            seed_bar(pg, code, day, price)
    assert counts(pg, OLD_DAY, as_of=at(NEW_DAY)) == (1, 1)
    assert counts(pg, NEW_DAY) == (0, 0)


@pytest.mark.usefixtures("versions")
@pytest.mark.parametrize("flag", ["st", "star_st"])
def test_main_risk_flag_uses_half_open_history(pg: Connection, flag: str) -> None:
    seed_stock(pg, CODE_A)
    before, start, end = (dt.date(2026, 6, day) for day in (25, 26, 29))
    seed_risk(pg, CODE_A, None, OLD_RULE, start)
    seed_risk(pg, CODE_A, flag, start, end)
    seed_risk(pg, CODE_A, None, end)
    for day in (before, start, end):
        seed_bar(pg, CODE_A, day, "10.50")
    assert counts(pg, before) == (0, 0)
    assert counts(pg, start) == (1, 0)
    assert counts(pg, end) == (0, 0)


@pytest.mark.usefixtures("versions")
def test_ipo_excludes_first_five_open_days(pg: Connection) -> None:
    first, fifth, sixth = (dt.date(2026, 7, day) for day in (6, 13, 14))
    for offset in range((sixth - first).days + 1):
        day = first + dt.timedelta(days=offset)
        pg.execute(insert(trading_calendar).values(date=day, is_open=day.day not in {8, 11, 12}))
    seed_stock(pg, CODE_A, list_date=first)
    seed_stock(pg, CODE_B, list_date=first + dt.timedelta(days=1))
    for day in (fifth, sixth):
        seed_bar(pg, CODE_A, day)
        seed_bar(pg, CODE_B, day, "9")
    assert counts(pg, fifth) == (0, 0)
    assert counts(pg, sixth) == (1, 0)


@pytest.mark.usefixtures("versions")
@pytest.mark.parametrize("suspended", [True, False], ids=["suspended", "zero-volume"])
@pytest.mark.parametrize(("close", "expected_up"), [("11", 1), ("10.99", 0)])
def test_suspended_and_zero_volume_are_excluded(
    pg: Connection, suspended: bool, close: str, expected_up: int
) -> None:
    for code in (CODE_A, CODE_B):
        seed_stock(pg, code)
    seed_bar(pg, CODE_A, OLD_DAY, close)
    seed_bar(pg, CODE_B, OLD_DAY, None, pre_close=None, suspended=suspended, volume=int(suspended))
    assert counts(pg, OLD_DAY) == (expected_up, 0)


@pytest.mark.usefixtures("versions")
@pytest.mark.parametrize("case", ["missing", "nonfinal", "future", "other-day", "final-boundary"])
def test_pool_requires_every_observed_day_bar(pg: Connection, case: str) -> None:
    for code in (CODE_A, CODE_B):
        seed_stock(pg, code)
    seed_bar(pg, CODE_A, OLD_DAY)
    if case != "missing":
        time = {"nonfinal": dt.time(17, 9, 59), "future": dt.time(18, 1)}.get(case, dt.time(17, 10))
        day = OLD_DAY - dt.timedelta(days=1) if case == "other-day" else OLD_DAY
        fetched_at = dt.datetime.combine(OLD_DAY, time, market_overview.BEIJING)
        seed_bar(pg, CODE_B, day, "9", fetched_at=fetched_at)
    assert counts(pg, OLD_DAY) == ((1, 1) if case == "final-boundary" else (None, None))


@pytest.mark.usefixtures("versions", "overview_licence")
@pytest.mark.parametrize("complete", [True, False], ids=["complete-pool", "missing-bar"])
def test_overview_close_without_observed_stocks(pg: Connection, complete: bool) -> None:
    assert counts(pg, OLD_DAY) == (None, None)
    code = "TEST-INDEX.SH"
    pg.execute(insert(market.securities).values(code=code, name=code, type="index", exchange="SH"))
    seed_bar(pg, code, OLD_DAY)
    seed_stock(pg, CODE_A)
    seed_stock(pg, CODE_B)
    seed_stock(pg, "TEST-IPO.SH", list_date=OLD_DAY)
    pg.execute(insert(trading_calendar).values(date=OLD_DAY, is_open=True))
    seed_bar(pg, CODE_A, OLD_DAY, None, pre_close=None, suspended=True)
    if complete:
        seed_bar(pg, CODE_B, OLD_DAY, None, pre_close=None, volume=0)
    seed_bar(pg, "TEST-IPO.SH", OLD_DAY, None, pre_close=None)
    assert counts(pg, OLD_DAY) == ((0, 0) if complete else (None, None))
    clock = MarketClock(trade_date=OLD_DAY, session=MarketSession.CLOSED)
    overview = market_overview.build_market_overview(pg, UUID(int=2), clock, at(OLD_DAY))

    basis = overview.basis
    assert basis is not None
    assert (basis.observed_date, basis.mode, basis.observed) == (OLD_DAY, "close", 0)
    assert overview.indices[0].price is not None
    keys = {gap.key for gap in overview.gaps}
    assert "market.breadth" in keys
    assert ("market.breadth.limit_counts" in keys) == (not complete)
    breadth = overview.breadth
    if complete:
        assert breadth is not None
        assert (breadth.limit_up, breadth.limit_down) == (0, 0)
        assert (breadth.up, breadth.down, breadth.flat) == (None, None, None)
        assert (breadth.up_ratio, breadth.down_ratio, breadth.flat_ratio) == (None, None, None)
    else:
        assert breadth is None


@pytest.mark.parametrize(
    "case", ["missing", "not-yet-visible", "not-yet-effective", "invalid-json"]
)
def test_rules_missing_or_invalid(
    pg: Connection, rule_segments: dict[dt.date, dict[str, object]], case: str
) -> None:
    seed_stock(pg, CODE_A)
    seed_bar(pg, CODE_A, OLD_DAY)
    if case == "not-yet-visible":
        seed_rule(pg, OLD_RULE, rule_segments[OLD_RULE], at(OLD_DAY, 19))
    elif case == "not-yet-effective":
        seed_rule(pg, NEW_DAY, rule_segments[NEW_DAY], at(OLD_RULE))
    elif case == "invalid-json":
        seed_rule(pg, OLD_RULE, {"effective_from": OLD_RULE.isoformat()}, at(OLD_RULE))
    assert counts(pg, OLD_DAY) == (None, None)


@pytest.mark.usefixtures("overview_licence")
@pytest.mark.parametrize(
    ("source_note", "expected"),
    [(None, (None, None)), ("", (None, None)), (" \t\n", (None, None)), ("虚构规则快照夹具", (1, 0))],
)
def test_rule_source_note(
    pg: Connection, rule_segments: dict[dt.date, dict[str, object]],
    source_note: str | None, expected: tuple[int | None, int | None],
) -> None:
    seed_rule(pg, OLD_RULE, rule_segments[OLD_RULE], at(OLD_RULE), source_note=source_note)
    seed_stock(pg, CODE_A)
    seed_bar(pg, CODE_A, OLD_DAY)
    clock = MarketClock(trade_date=OLD_DAY, session=MarketSession.CLOSED)
    overview = market_overview.build_market_overview(pg, UUID(int=2), clock, at(OLD_DAY))
    assert_overview_limits(overview, expected)
    assert counts(pg, OLD_DAY) == expected


@pytest.mark.usefixtures("versions")
@pytest.mark.parametrize(
    "case",
    ["no-board", "bse", "no-list-date", "st-gap", "suspended-st-gap", "st-no-history"]
    + ["delisting", "chinext-delisting", "calendar-gap", "closed-observation"]
    + ["off-tick-close", "no-volume"],
)
def test_one_incomplete_bar_closes_the_entire_metric(pg: Connection, case: str) -> None:
    seed_stock(pg, CODE_A)
    seed_bar(pg, CODE_A, OLD_DAY)

    board = {"no-board": None, "bse": "bse", "chinext-delisting": "chinext"}.get(case, "main")
    list_date = OLD_LIST_DATE
    if case in {"calendar-gap", "closed-observation"}:
        list_date = OLD_DAY - dt.timedelta(days=1)
        pg.execute(insert(trading_calendar).values(date=OLD_DAY, is_open=case == "calendar-gap"))
        if case == "closed-observation":
            pg.execute(insert(trading_calendar).values(date=list_date, is_open=True))
    elif case == "no-list-date":
        list_date = None
    risk_flag = {"st-no-history": "st", "chinext-delisting": "delisting"}.get(case)
    seed_stock(pg, CODE_B, board=board, list_date=list_date, risk_flag=risk_flag)
    if case in {"st-gap", "suspended-st-gap"}:
        seed_risk(pg, CODE_B, "st", OLD_RULE, OLD_DAY)
    elif case == "delisting":
        seed_risk(pg, CODE_B, "delisting", OLD_DAY)
    close = "11.005" if case == "off-tick-close" else "11"
    volume = None if case == "no-volume" else 100
    seed_bar(pg, CODE_B, OLD_DAY, close, volume=volume, suspended=case == "suspended-st-gap")
    assert counts(pg, OLD_DAY) == (None, None)


@pytest.mark.usefixtures("overview_licence")
@pytest.mark.parametrize("visible", [True, False], ids=["evidence", "missing-evidence"])
def test_overview_fallback_reports_previous_close_counts_or_gap(
    pg: Connection, rule_segments: dict[dt.date, dict[str, object]], visible: bool
) -> None:
    query_as_of = at(NEW_DAY, 10)
    seed_rule(pg, OLD_RULE, rule_segments[OLD_RULE], query_as_of if visible else at(NEW_DAY, 11))
    seed_rule(pg, NEW_DAY, rule_segments[NEW_DAY], at(OLD_RULE))
    seed_stock(pg, CODE_A, risk_flag="st")
    seed_stock(pg, CODE_B, list_date=NEW_DAY, listed_from=NEW_DAY)
    seed_risk(pg, CODE_A, "st", OLD_RULE)
    seed_bar(pg, CODE_A, OLD_DAY, "10.50")
    clock = MarketClock(trade_date=NEW_DAY, session=MarketSession.MORNING)

    overview = market_overview.build_market_overview(pg, UUID(int=2), clock, query_as_of)

    assert overview.basis is not None
    assert (overview.basis.observed_date, overview.basis.mode) == (OLD_DAY, "close")
    assert_overview_limits(overview, (1, 0) if visible else (None, None))


@pytest.mark.usefixtures("versions", "overview_licence")
@pytest.mark.parametrize("complete", [True, False], ids=["complete-pool", "missing-bar"])
def test_overview_exact_close_keeps_observed_breadth(pg: Connection, complete: bool) -> None:
    for code in (CODE_A, CODE_B):
        seed_stock(pg, code)
    seed_bar(pg, CODE_A, OLD_DAY)
    if complete:
        seed_bar(pg, CODE_B, OLD_DAY, "9")
    clock = MarketClock(trade_date=OLD_DAY, session=MarketSession.CLOSED)
    overview = market_overview.build_market_overview(pg, UUID(int=2), clock, at(OLD_DAY))

    assert overview.basis is not None
    assert (overview.basis.observed_date, overview.basis.mode) == (OLD_DAY, "close")
    assert overview.breadth is not None
    breadth = overview.breadth
    assert (breadth.up, breadth.down, breadth.flat) == (1, int(complete), 0)
    assert_overview_limits(overview, (1, 1) if complete else (None, None))


@pytest.mark.usefixtures("versions", "overview_licence")
@pytest.mark.parametrize("previous_close", [False, True], ids=["exact-close", "previous-close"])
@pytest.mark.parametrize("case", ["mixed", "excluded-missing-bar", "empty-pool"])
def test_overview_close_requires_listing_history(
    pg: Connection, previous_close: bool, case: str
) -> None:
    seed_stock(pg, "TEST-UNCOVERED.SZ", listed_from=NEW_DAY)
    if case != "excluded-missing-bar":
        seed_bar(pg, "TEST-UNCOVERED.SZ", OLD_DAY, "9")
    if case != "empty-pool":
        seed_stock(pg, CODE_A)
        seed_bar(pg, CODE_A, OLD_DAY)

    day, session, hour = (NEW_DAY, MarketSession.MORNING, 10)
    if not previous_close:
        day, session, hour = OLD_DAY, MarketSession.CLOSED, 18
    clock = MarketClock(trade_date=day, session=session)
    overview = market_overview.build_market_overview(pg, UUID(int=2), clock, at(day, hour))
    assert overview.basis is not None
    assert (overview.basis.observed_date, overview.basis.mode) == (OLD_DAY, "close")
    breadth = overview.breadth
    assert breadth is not None
    # 涨跌家数仍走 _stock_rows 回落（未改），故可含历史不覆盖的当前 listed。
    assert (breadth.up, breadth.down) == (case != "empty-pool", case != "excluded-missing-bar")
    assert_overview_limits(overview, (None, None) if case == "empty-pool" else (1, 0))
