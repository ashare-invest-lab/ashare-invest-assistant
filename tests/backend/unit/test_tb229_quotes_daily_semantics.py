"""T-A232 daily fallback semantics through GET /quotes with synthetic rows."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest

from tests.backend.unit.test_quotes_empty_s3 import CODE, OTHER, bar, world  # noqa: F401
from tests.backend.unit.test_ta173_quotes_unusable_licence import assert_unavailable


@pytest.mark.parametrize(
    "close,pre_close,expected",
    [
        ("20", "19", "5.2632"),
        ("10.123445", "10", "1.2345"),
        ("9.876555", "10", "-1.2345"),
        ("10.5", "10", "5.00"),
    ],
)
def test_daily_change_rounds_and_data_as_of_is_trade_close(
    world: Any, close: str, pre_close: str, expected: str
) -> None:
    row = bar(high=Decimal("20"), close=Decimal(close), pre_close=Decimal(pre_close))
    world.state.bars = [row]

    response = world.client.get("/api/v1/quotes", params={"codes": CODE})

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["data_status"] == "stale"
    assert item["data_as_of"] == item["t"] == "2041-05-05T15:00:00+08:00"
    assert dt.datetime.fromisoformat(item["data_as_of"]) != row.fetched_at
    assert "fetched_at" not in item
    assert item["change_pct"] == expected


def test_daily_fallback_without_usable_licence_does_not_read_another_owners_cache(
    world: Any,
) -> None:
    world.state.active = {OTHER}
    world.state.bars = [bar()]

    assert_unavailable(world.client.get("/api/v1/quotes", params={"codes": CODE}))
    assert all("daily_bars" not in sql for sql in world.state.reads)
