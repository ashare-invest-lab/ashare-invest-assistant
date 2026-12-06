"""The real bars route and owned minute display query, with synthetic PostgreSQL data."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.auth import deps
from app.auth.sessions import SESSION_COOKIE, Session
from app.config import Settings
from app.db.tables.market import minute_bars, minute_opening_auctions, trading_calendar
from app.main import create_app
from app.marketdata import owned_daily_read
from app.marketdata.bars_read import BarsResponse
from fastapi.testclient import TestClient
from selfchecks.test_b04_bars import MemorySessions
from selfchecks.test_s2_owned_daily_bars import (
    CODE,
    DAY,
    LID,
    NOW,
    OTHER,
    OWNER,
    query,
    seed,
)
from selfchecks.test_s2_owned_daily_bars import world as world  # noqa: PLC0414
from sqlalchemy import insert, text

TZ = owned_daily_read.BEIJING
PATH = f"/api/v1/securities/{CODE}/bars?freq=1m"
PREVIOUS = DAY - dt.timedelta(days=1)


def at(hour: int, minute: int, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), TZ)


def row(stamp: dt.datetime, **overrides: object) -> dict[str, object]:
    return {
        "code": CODE, "ts": stamp, "source": "mairui", "source_licence_id": LID,
        "revision": 0, "fetched_at": stamp, "is_final": False,
        "open": Decimal(10), "high": Decimal(11), "low": Decimal(9),
        "close": Decimal(10), "volume": Decimal(3), "amount": Decimal(3000),
    } | overrides


def put(world, *rows):
    with world.engine.begin() as conn:
        conn.execute(insert(minute_bars), list(rows))


def prior_close(world):
    seed(world, day=PREVIOUS, close=Decimal("9.50"), fetched_at=at(17, 10, PREVIOUS))


def read(world, suffix="", *, code=CODE):
    content = world.reader.read(OWNER, code, query("freq=1m" + suffix))
    return BarsResponse.model_validate(content).model_dump(mode="json")


def minute_client(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    settings = Settings(_env_file=None, app_env="test", database_url=None, redis_url=None)
    app = create_app(settings)
    store = MemorySessions({
        sid: Session("synthetic", str(owner), "synthetic", NOW.isoformat())
        for sid, owner in (("one", OWNER), ("two", OTHER))
    })
    app.dependency_overrides[deps.get_engine] = lambda: world.engine
    app.dependency_overrides[deps.get_session_store] = lambda: store
    monkeypatch.setattr(
        deps, "load_user", lambda _engine, uid: SimpleNamespace(id=uid, status="approved"),
    )
    return TestClient(app)


def test_minute_http_returns_240_owned_bars_and_unit(world, monkeypatch):
    prior_close(world)
    stamps = [
        first + dt.timedelta(minutes=i)
        for first in (at(9, 31), at(13, 1))
        for i in range(120)
    ]
    put(world, *(row(ts, close=Decimal("10.25") if ts == stamps[-1] else Decimal(10))
                 for ts in stamps))
    with minute_client(world, monkeypatch) as client:
        assert client.get(PATH).status_code == 401
        client.cookies.set(SESSION_COOKIE, "one")
        response = client.get(PATH)
        assert response.status_code == 200
        assert response.headers["x-volume-unit"] == "share"
        assert response.headers["cache-control"] == "private, no-store"
        data = response.json()
        assert data["data_status"] == "fresh" and data["gaps"] == []
        assert data["data_as_of"] == stamps[-1].isoformat()
        assert data["pre_close"] == "9.5000" and data["next_before"] is None
        assert [item["t"] for item in data["items"]] == [ts.isoformat() for ts in stamps]
        assert data["items"][-1] == {
            "t": stamps[-1].isoformat(), "open": "10.0000", "high": "11.0000",
            "low": "9.0000", "close": "10.2500", "pre_close": None, "volume": "300.0000",
            "amount": "3000.0000", "avg_price": "10.0000", "is_final": False,
        }
        cached = client.get(PATH, headers={"If-None-Match": response.headers["etag"]})
        assert cached.status_code == 304 and cached.headers["x-volume-unit"] == "share"
        unknown = client.get("/api/v1/securities/999993.SH/bars?freq=1m")
        assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "NOT_FOUND"
        with world.engine.begin() as conn:
            conn.execute(text("INSERT INTO market.security_code_history VALUES (:code, :old)"),
                         {"code": CODE, "old": "999994.SH"})
        old = client.get("/api/v1/securities/999994.SH/bars?freq=1m")
        assert old.status_code == 404 and old.json()["error"]["details"]["superseded_by"] == CODE
        client.cookies.set(SESSION_COOKIE, "two")
        other = client.get(PATH + f"&user_id={OWNER}")
        assert other.status_code == 200 and other.json()["items"] == []
        assert other.json()["gaps"][0]["reason"] == "data_licence_unavailable"
        daily = client.get(PATH.replace("freq=1m", "freq=d"))
        assert "x-volume-unit" not in daily.headers


def test_minute_unit_ignores_invisible_revision(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(9, 33))
    first, second = at(9, 31), at(9, 32)
    put(world, row(first), row(second),
        row(second, revision=1, volume=Decimal(300), fetched_at=at(9, 34)))

    content = read(world, "&limit=1")
    item, = content["items"]
    assert (item["t"], item["volume"], item["avg_price"]) == (
        second.isoformat(), "300.0000", "10.0000",
    )
    key = f"bars.{CODE}.1m.{DAY}.unit"
    assert all(gap["key"] != key for gap in content["gaps"])

    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(9, 34))
    visible = read(world, "&limit=1")
    item, = visible["items"]
    assert (item["volume"], item["avg_price"]) == (None, None)
    assert [gap["message"] for gap in visible["gaps"] if gap["key"] == key] == ["单位待核"]


def test_owner_visibility_revision_grid_and_null_measures(world, monkeypatch, caplog):
    stamp = at(9, 31)
    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(9, 33))
    prior_close(world)
    other_licence = uuid.UUID(int=33)
    with world.engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO app.user_data_licence_status (id,user_id,status) VALUES (:id,:uid,'active')"
        ), {"id": other_licence, "uid": OTHER})
    put(
        world, row(stamp, is_final=True),
        row(stamp, revision=1, close=Decimal("10.50"), is_final=False),
        row(stamp, revision=2, close=Decimal(22), fetched_at=at(9, 34)),
        row(stamp, high=Decimal(45), close=Decimal(44), source_licence_id=other_licence),
        row(at(9, 32), volume=None, amount=None),
        row(at(9, 33), source="tdx_local", source_licence_id=None),
        row(at(9, 33)),
        row(at(9, 33), revision=1, is_final=None),
        row(at(9, 30)), row(at(9, 34), fetched_at=stamp),
    )
    content = read(world)
    assert [item["close"] for item in content["items"]] == ["10.5000", "10.0000"]
    assert content["items"][0]["is_final"] is False
    assert content["items"][1]["volume"] is None and content["items"][1]["amount"] is None
    assert content["items"][1]["avg_price"] is None
    assert content["data_as_of"] == at(9, 32).isoformat()
    assert "owned_minute_read_off_grid" in caplog.text
    other = world.reader.read(OTHER, CODE, query("freq=1m"))
    assert [item["close"] for item in other["items"]] == ["44.0000"]


@pytest.mark.parametrize("case", ["no-source", "before-open", "closed", "suspended"])
def test_minute_empty_states(world, monkeypatch, case):
    expected = "no_source"
    if case == "before-open":
        monkeypatch.setattr(owned_daily_read, "_now", lambda: at(9, 30))
        expected = "not_yet_published"
    elif case == "closed":
        with world.engine.begin() as conn:
            conn.execute(trading_calendar.update().where(trading_calendar.c.date == DAY)
                         .values(is_open=False))
    elif case == "suspended":
        seed(world, is_suspended=True)
        put(world, row(at(9, 31)))
        expected = "suspended"
    content = read(world, f"&from={DAY}&to={DAY}")
    assert content["items"] == [] and content["next_before"] is None
    assert content["data_status"] == "unavailable" and content["data_as_of"] is None
    assert content["gaps"][0]["key"].startswith(f"bars.{CODE}.1m")
    assert content["gaps"][0]["reason"] == expected


def test_minute_default_preopen_uses_previous_open_day(world, monkeypatch):
    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(9, 29))
    put(world, row(at(15, 0, PREVIOUS)), row(at(9, 31)))
    content = read(world)
    assert [item["t"] for item in content["items"]] == [at(15, 0, PREVIOUS).isoformat()]


def test_malformed_new_revision_masks_old_price_and_bad_turnover_retains_ohlc(world):
    put(world, row(at(9, 31)), row(at(9, 31), revision=1, low=Decimal(15)),
        row(at(9, 32), amount=Decimal(-1)))
    response = read(world)
    item, = response["items"]
    assert (item["t"], item["close"]) == (at(9, 32).isoformat(), "10.0000")
    assert item["amount"] is None and item["volume"] is None and item["avg_price"] is None
    assert any(gap["message"] == "单位待核" for gap in response["gaps"])


def test_explicit_range_reports_wholly_missing_trade_day(world):
    put(world, row(at(15, 0, PREVIOUS)))
    response = read(world, f"&from={PREVIOUS}&to={DAY}")
    assert len(response["items"]) == 1 and response["data_status"] == "partial"
    assert [g["message"] for g in response["gaps"] if g["key"].startswith(f"bars.{CODE}.1m.{DAY}T")] == [
        "缺 120 分钟", "缺 120 分钟",
    ]


def test_zero_shares_stay_visible_when_another_minute_has_unknown_units(world, monkeypatch):
    first, zero, missing = at(9, 31), at(9, 32), at(9, 33)
    put(world, row(first), row(zero, volume=0, amount=0), row(missing, volume=None, amount=None),
        row(zero, revision=1, fetched_at=at(9, 35), volume=0, amount=None))
    with minute_client(world, monkeypatch) as client:
        client.cookies.set(SESSION_COOKIE, "one")
        for cut, expected_zero in ((at(9, 33), "0.0000"), (at(9, 35), None)):
            monkeypatch.setattr(owned_daily_read, "_now", lambda: cut)
            response = client.get(PATH)
            assert response.status_code == 200
            data = response.json()
            assert [b["volume"] for b in data["items"]] == [None, expected_zero, None]
            assert [b["amount"] for b in data["items"]] == ["3000.0000", expected_zero, None]
            assert all(b["avg_price"] is None for b in data["items"])
            assert any(gap["message"] == "单位待核" for gap in data["gaps"])

@pytest.mark.parametrize("day_qty,day_amount,opening,first,second", [
    (100, 1050, None, None, None),          # independent 72,000 vs 100 shares
    (72000, 720000, None, 300, 300),       # full regular grid already accounts for the day
    (72100, 721000, (1, 1000), 400, 300),  # separate auction corroborated by both totals
    (72100, 721000, None, None, None),      # a daily residual cannot invent an auction
])
def test_final_daily_corroboration(world, monkeypatch, day_qty, day_amount, opening, first, second):
    stamps = [at(h, m) + dt.timedelta(minutes=i) for h, m in [(9, 31), (13, 1)] for i in range(120)]
    put(world, *(row(t) for t in stamps))
    seed(world, volume=day_qty, amount=day_amount, fetched_at=at(17, 10))
    if opening:
        with world.engine.begin() as conn:
            conn.execute(insert(minute_opening_auctions).values(
                **row(at(9, 30), volume=opening[0], amount=opening[1], content_fingerprint="a"*64)
            ))
    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(17, 9).astimezone(dt.UTC))
    before = read(world)["items"]
    assert before[1]["volume"] == "300.0000"
    assert before[0]["volume"] == (None if opening else "300.0000")
    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(17, 10).astimezone(dt.UTC))
    data = read(world)
    items = data["items"]
    assert len(items) == 240 and all(b["close"] == "10.0000" for b in items)
    assert [None if b["volume"] is None else Decimal(b["volume"]) for b in items[:2]] == [first, second]
    assert (items[-1]["avg_price"] is None) == (second is None)
    assert any(gap["message"] == "单位待核" for gap in data["gaps"]) == (second is None)

def test_visible_opening_revision_precedes_regular_first_zero(world, monkeypatch):
    put(world, *(row(at(9, m), volume=0, amount=0) for m in (31, 32)))
    with world.engine.begin() as conn:
        for revision, evidence in enumerate([(0, 0, at(9, 30)), (1, 1000, at(9, 34))]):
            volume, amount, fetched_at = evidence
            conn.execute(insert(minute_opening_auctions).values(**row(
                at(9, 30), revision=revision, fetched_at=fetched_at, volume=volume, amount=amount,
                content_fingerprint=str(revision)*64,
            )))
    for cut, first in ((at(9, 33), "0.0000"), (at(9, 34), None)):
        monkeypatch.setattr(owned_daily_read, "_now", lambda: cut)
        response = read(world)
        assert [(b["volume"], b["amount"]) for b in response["items"]] == [
            (first, first), ("0.0000", "0.0000"),
        ]
        assert all(b["avg_price"] is None for b in response["items"])
        assert any(g["message"] == "开盘竞价量额归属待核" for g in response["gaps"]) == (first is None)
