"""用虚构行情核对涨跌幅边界及 HTTP、推送、概览读口。"""

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

from app.marketdata.realtime_publish import build_quote_data

from tests.backend.unit import test_tb210_market_overview as cards
from tests.backend.unit import test_tt114_realtime_read_chain as realtime
from tests.backend.unit.test_m1206_rt01_change_pct import (
    base_world,  # noqa: F401
    get_item,
    quotes,  # noqa: F401
    world,  # noqa: F401
)
from tests.backend.unit.test_quotes_empty_s3 import CODE, bar


def test_three_readers_agree_at_rounding_boundaries(quotes):  # noqa: F811
    cases = (
        ("1.23445", "1.2345"),
        ("-1.23445", "-1.2345"),
        ("2.345550000000000000000000000001", "2.3456"),
        ("-0.00", "-0.00"),
        ("-0.00001", "-0.0000"),
        ("sNaN", None),
        (None, None),
    )
    at = dt.datetime.combine(cards.DAY, dt.time(10), cards.BEIJING)
    quotes.state.now = at
    quotes.state.latest_close_date = cards.DAY - dt.timedelta(days=1)
    for raw, expected in cases:
        pct = None if raw is None else Decimal(raw)
        quotes.state.snapshots = [realtime.snapshot(ts=at, fetched_at=at, pct_change=pct)]
        overview = cards.overview(
            cards.Connection(
                stocks=[cards.security("999995.SH", "SH")],
                indices=[cards.row(code=CODE, name="虚构指数")],
                quotes=[cards.quote(CODE, pct=raw, ts=at, fetched_at=at)],
            ),
            at,
        )
        item = SimpleNamespace(security_code=CODE, t=at, change_pct=raw)
        push = build_quote_data(SimpleNamespace(items=[item]))

        assert push is not None
        assert get_item(quotes)["change_pct"] == push["items"][0]["change_pct"] == expected, raw
        assert overview.indices[0].change_pct == expected, raw


def test_garbage_percentage_keeps_valid_quote_time():
    at = dt.datetime.combine(cards.DAY, dt.time(10), cards.BEIJING)
    overview = cards.overview(
        cards.Connection(
            stocks=[cards.security("999995.SH", "SH")],
            indices=[cards.row(code=CODE, name="虚构指数")],
            quotes=[cards.quote(CODE, pct="bad-percentage", ts=at, fetched_at=at)],
        ),
        at,
    )
    push = build_quote_data(SimpleNamespace(items=[SimpleNamespace(
        security_code=CODE, t=at, change_pct="bad-percentage",
    )]))

    assert push is not None
    assert push["items"][0]["change_pct"] is None
    assert push["data_as_of"] == at.isoformat()
    assert overview.indices[0].change_pct is None
    assert overview.indices[0].t == at


def test_missing_daily_close_never_emits_a_price_or_percentage(quotes):  # noqa: F811
    quotes.state.bars = [bar(close=None, pre_close=Decimal(9))]
    item = get_item(quotes)

    assert item["data_status"] == "unavailable"
    assert item["price"] is item["change_pct"] is item["t"] is None
    assert build_quote_data(SimpleNamespace(items=[SimpleNamespace(**item)])) is None
