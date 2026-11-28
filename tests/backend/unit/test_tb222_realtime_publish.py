"""T-B222 quote publication uses synthetic responses and a fake transport."""

from __future__ import annotations

import datetime as dt
import uuid
from types import SimpleNamespace

import pytest

from app.marketdata.realtime_publish import build_quote_data, publish_quote

OWNER = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
AT = dt.datetime(2030, 6, 11, 2, 0, tzinfo=dt.UTC)


def _response(*items: object) -> SimpleNamespace:
    return SimpleNamespace(items=list(items))


def _item(code: str, stamp: str, price: str = "10.00") -> SimpleNamespace:
    return SimpleNamespace(
        security_code=code,
        name="虚构证券",
        price=price,
        change_pct="1.00",
        amount="1000",
        t=stamp,
    )


def test_build_quote_data_has_contract_shape_and_earliest_time() -> None:
    older_close = _item("999991.SH", "2030-06-10T15:00:00+08:00")
    older_close.data_status = "stale"
    older_close.change_pct = "-1.23445"
    realtime = _item("999992.SZ", "2030-06-11T09:32:00+08:00")
    realtime.change_pct = "5"
    data = build_quote_data(
        _response(realtime, SimpleNamespace(t="2030-06-10"), older_close),
    )
    assert data is not None
    assert set(data) == {"items", "data_as_of"}
    assert data["data_as_of"] == "2030-06-10T15:00:00+08:00"
    assert [item["change_pct"] for item in data["items"]] == ["5", "-1.2345"]
    assert set(data["items"][0]) == {
        "security_code",
        "name",
        "price",
        "change_pct",
        "amount",
        "t",
    }


def test_empty_times_are_not_published(monkeypatch: pytest.MonkeyPatch) -> None:
    response = _response(*(SimpleNamespace(t=stamp) for stamp in (None, "", "not-a-date")))
    assert build_quote_data(response) is None
    monkeypatch.setattr(
        "app.marketdata.realtime_publish.publish",
        lambda *_: pytest.fail("a frame without any trustworthy time cannot be published"),
    )
    assert publish_quote(object(), OWNER, response, AT) is False


def test_publish_quote_uses_content_token_and_is_best_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rds = object()
    seen: list[tuple[object, ...]] = []

    def fake_publish(*args: object) -> str:
        seen.append(args)
        return "1-0"

    monkeypatch.setattr("app.marketdata.realtime_publish.publish", fake_publish)
    first = _item("999991.SH", "2030-06-11T09:31:00+08:00")
    second = _item("999992.SZ", "2030-06-11T09:32:00+08:00")
    assert publish_quote(rds, OWNER, _response(first, second), AT)
    assert publish_quote(rds, OWNER, _response(second, first), AT)
    assert seen[0][1:3] == (OWNER, "quote")
    assert isinstance(seen[0][-1], str) and len(seen[0][-1]) == 64
    assert seen[0][-1] == seen[1][-1]
    first.price = "11.00"
    assert publish_quote(rds, OWNER, _response(first, second), AT)
    assert seen[1][-1] != seen[2][-1]

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("synthetic redis failure")

    monkeypatch.setattr("app.marketdata.realtime_publish.publish", broken)
    assert not publish_quote(rds, OWNER, _response(first), AT)


def test_publish_quote_returns_false_when_transport_deduplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.marketdata.realtime_publish.publish", lambda *_args: "")
    response = _response(_item("999991.SH", "2030-06-11T09:31:00+08:00"))
    assert not publish_quote(object(), OWNER, response, AT)


def test_publish_quote_returns_true_when_transport_writes_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.marketdata.realtime_publish.publish", lambda *_args: "1-0")
    response = _response(_item("999991.SH", "2030-06-11T09:31:00+08:00"))
    assert publish_quote(object(), OWNER, response, AT)


def test_future_quote_time_does_not_trigger_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.marketdata.realtime_publish.publish",
        lambda *_: pytest.fail("future snapshots must not be published"),
    )
    response = _response(_item("999991.SH", "2030-06-11T10:00:01+08:00"))
    assert not publish_quote(object(), OWNER, response, AT)
