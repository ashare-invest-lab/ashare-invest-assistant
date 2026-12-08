"""RT-01 仅用离线虚构行情核对 HTTP、推送和概览的涨跌幅。"""

import datetime as dt
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from app.api.v1 import quotes as quote_routes
from app.auth import deps
from app.marketdata import realtime_publish
from app.marketdata.quotes_read import read_quotes
from app.marketdata.realtime_publish import build_quote_data
from app.workers import jobs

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


@pytest.mark.parametrize("query_tz", [dt.UTC, cards.BEIJING], ids=["query-z", "query-plus08"])
@pytest.mark.parametrize("snapshot_tz", [dt.UTC, cards.BEIJING], ids=["rows-z", "rows-plus08"])
@pytest.mark.parametrize(
    ("seconds_after", "visible_pcts"),
    [(0, ["1.386"]), (1, ["1.386", "2.50"])],
    ids=["before-revision", "at-revision"],
)
def test_rt01_timezone_and_revision_order_preserve_visible_change_pct(
    quotes: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    query_tz: dt.tzinfo,
    snapshot_tz: dt.tzinfo,
    seconds_after: int,
    visible_pcts: list[str],
) -> None:
    observed_utc = dt.datetime.combine(cards.DAY, dt.time(2), dt.UTC)
    at = (observed_utc + dt.timedelta(seconds=seconds_after)).astimezone(query_tz)
    observed = observed_utc.astimezone(snapshot_tz)
    original = realtime.snapshot(
        ts=observed, fetched_at=observed, revision=1, pct_change=Decimal("1.386")
    )
    revised = realtime.snapshot(
        ts=observed,
        fetched_at=observed + dt.timedelta(seconds=1),
        revision=2,
        pct_change=Decimal("2.50"),
        batch_id=cards.BATCH_ID,
    )
    quotes.state.now = at
    quotes.state.latest_close_date = cards.DAY - dt.timedelta(days=1)
    # HTTP 默认时钟返回 UTC，显式注入读取时点以覆盖 +08:00 入参。
    monkeypatch.setattr(quote_routes, "read_quotes", partial(read_quotes, as_of=at))
    for rows in ([original, revised], [revised, original]):
        quotes.state.snapshots = rows
        assert get_item(quotes)["change_pct"] == visible_pcts[-1]

    conn = cards.Connection(
        licence=realtime.LICENCE,
        stocks=[cards.security("999992.SZ", "SZ")],
        indices=[cards.row(code=CODE, name="虚构指数")],
        quotes=[
            cards.quote(
                row.code,
                row.source_licence_id,
                pct=str(row.pct_change),
                ts=row.ts,
                fetched_at=row.fetched_at,
                batch_id=row.batch_id,
            )
            for row in (revised, original)
        ],
    )
    execute = Mock(wraps=conn.execute)
    monkeypatch.setattr(conn, "execute", execute)
    assert cards.overview(conn, at).indices[0].change_pct == visible_pcts[-1]
    # 概览夹具自行按 fetched_at 选批，另外核对实际查询的排序、条数和时点上限。
    snapshot_queries = [
        call.args[0].compile()
        for call in execute.call_args_list
        if "FROM market.quotes_snapshot" in str(call.args[0])
    ]
    batch_queries = [
        query
        for query in snapshot_queries
        if str(query).startswith("SELECT market.quotes_snapshot.batch_id")
    ]
    assert len(batch_queries) == 1
    batch_query = batch_queries[0]
    batch_sql = str(batch_query)
    order_by = batch_sql.rpartition("ORDER BY ")[2]
    assert order_by.startswith("market.quotes_snapshot.fetched_at DESC")
    limit = batch_sql.splitlines()[-1].strip()
    assert limit.startswith("LIMIT :")
    assert batch_query.params[limit.removeprefix("LIMIT :")] == 1
    for query in snapshot_queries:
        sql = str(query)
        assert "market.quotes_snapshot.ts <= " in sql
        assert "market.quotes_snapshot.fetched_at <= " in sql

    publish = Mock(return_value=True)
    monkeypatch.setattr(realtime_publish, "publish", publish)
    monkeypatch.setattr(jobs, "_redis", Mock(return_value=Mock(spec=["close"])))
    engine = quotes.client.app.dependency_overrides[deps.get_engine]()
    for row in (original, revised):
        # 每次提供一个提交批次和推送查询的列别名，沿用夹具执行 SQL 时点过滤。
        quotes.state.snapshots = [
            SimpleNamespace(
                **vars(row), security_code=row.code, t=row.ts, change_pct=row.pct_change,
            )
        ]
        realtime_publish.publish_committed_batch(
            engine,
            SimpleNamespace(redis_url=True),
            owner=realtime.OWNER,
            batch_id=row.batch_id,
            codes=(CODE,),
            clock=lambda: at,
        )
    assert [
        item["change_pct"]
        for call in publish.call_args_list
        for item in call.args[3]["items"]
    ] == visible_pcts


def test_rt01_empty_quotes_are_unavailable_and_not_publishable(quotes: SimpleNamespace) -> None:
    quotes.state.bars = []
    quotes.state.snapshots = []

    item = get_item(quotes)

    assert item["data_status"] == "unavailable"
    assert item["price"] is None
    assert item["change_pct"] is None
    assert item["t"] is None
    assert [gap["reason"] for gap in item["gaps"]] == ["not_yet_published"]
    assert build_quote_data(SimpleNamespace(items=[SimpleNamespace(**item)])) is None


def test_rt01_build_quote_data_returns_none_for_empty_items() -> None:
    assert build_quote_data(SimpleNamespace(items=[])) is None
