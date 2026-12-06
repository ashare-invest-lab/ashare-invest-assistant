"""RT-01 仅用离线虚构行情核对 HTTP、推送和概览的涨跌幅。"""

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from app.marketdata.realtime_publish import build_quote_data

from tests.backend.unit import test_tb210_market_overview as cards
from tests.backend.unit import test_tt114_realtime_read_chain as realtime
from tests.backend.unit.test_quotes_empty_s3 import CODE, bar
from tests.backend.unit.test_quotes_empty_s3 import world as base_world  # noqa: F401
from tests.backend.unit.test_tt114_realtime_read_chain import world  # noqa: F401


@pytest.fixture
def quotes(world: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    monkeypatch.setattr(realtime, "CODE", CODE)
    return world


def get_item(quotes: Any) -> dict[str, Any]:
    return realtime.item(quotes.client.get("/api/v1/quotes", params={"codes": CODE}))


def test_rt01_get_quotes_daily_fallback_change_pct_is_33_3333(quotes: Any) -> None:
    quotes.state.bars = [bar(pre_close=Decimal(3), close=Decimal(4))]
    assert get_item(quotes)["change_pct"] == "33.3333"


@pytest.mark.parametrize(
    ("close", "pre_close", "raw_pct", "expected"),
    [
        ("4", "3", str(Decimal(100) / 3), "33.3333"),
        ("101.23455", "100", "1.23455", "1.2346"),
        ("98.76545", "100", "-1.23455", "-1.2346"),
        ("4", None, None, None),
        ("4", "0", None, None),
        ("4", "-1", None, None),
        ("4", "NaN", None, None),
        ("4", "Infinity", None, None),
        (None, None, "1.386", "1.386"),
        (None, None, "1.20", "1.20"),
        (None, None, "-1.23455", "-1.2346"),
        (None, None, "NaN", None),
        (None, None, "Infinity", None),
        (None, None, "-Infinity", None),
    ],
)
def test_rt01_http_push_overview_same_value(
    quotes: Any,
    close: str | None,
    pre_close: str | None,
    raw_pct: str | None,
    expected: str | None,
) -> None:
    conn = cards.Connection(
        stocks=[cards.security("999992.SZ", "SZ")],
        indices=[cards.row(code=CODE, name="虚构指数")],
    )
    if close is None:
        pct = Decimal(raw_pct) if raw_pct is not None else None
        quotes.state.snapshots = [realtime.snapshot(pct_change=pct)]
        conn.quotes = [cards.quote(CODE, pct=raw_pct)]
        at = dt.datetime.combine(cards.DAY, dt.time(10), cards.BEIJING)
    else:
        previous = Decimal(pre_close) if pre_close is not None else None
        quotes.state.bars = [bar(pre_close=previous, close=Decimal(close))]
        conn.daily_rows = [cards.daily(CODE, pre_close=pre_close, close=close)]
        at = dt.datetime.combine(cards.DAY, dt.time(17, 15), cards.BEIJING)

    index = cards.overview(conn, at).indices[0]
    assert index.security_code == CODE and index.price is not None
    event = SimpleNamespace(security_code=CODE, t=at, change_pct=raw_pct)
    push = build_quote_data(SimpleNamespace(items=[event]))
    assert push is not None
    http = get_item(quotes)
    assert http["price"] is not None
    assert (
        http["change_pct"]
        == push["items"][0]["change_pct"]
        == index.change_pct
        == expected
    )


@pytest.mark.parametrize("fetched_time", [dt.time(14, 30), dt.time(17, 9, 59)])
def test_rt01_intraday_fetched_daily_row_not_promoted_to_formal_close(
    quotes: Any, fetched_time: dt.time,
) -> None:
    row = bar()
    row.fetched_at = dt.datetime.combine(row.trade_date, fetched_time, realtime.BEIJING)
    quotes.state.bars = [row]
    item = get_item(quotes)
    assert item["data_status"] == "unavailable"
    assert item["price"] is None and item["change_pct"] is None and item["t"] is None


def test_rt01_revision_after_query_time_invisible(quotes: Any) -> None:
    now = quotes.state.now
    quotes.state.snapshots = [
        realtime.snapshot(
            ts=now, fetched_at=now, revision=1, pct_change=Decimal("1.386")
        ),
        realtime.snapshot(
            ts=now,
            fetched_at=now + dt.timedelta(seconds=1),
            revision=2,
            pct_change=Decimal("2.50"),
        ),
    ]
    assert get_item(quotes)["change_pct"] == "1.386"
    quotes.state.now += dt.timedelta(seconds=1)
    assert get_item(quotes)["change_pct"] == "2.50"
