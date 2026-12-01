"""The real bars route and owned minute display query, with synthetic PostgreSQL data."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, text

from app.auth import deps
from app.auth.sessions import SESSION_COOKIE, Session
from app.config import Settings
from app.db.tables.market import minute_bars, trading_calendar
from app.main import create_app
from app.marketdata import owned_daily_read
from app.marketdata.bars_read import BarsResponse
from selfchecks.test_b04_bars import MemorySessions
from selfchecks.test_s2_owned_daily_bars import CODE, DAY, LID, NOW, OTHER, OWNER, query, seed
from selfchecks.test_s2_owned_daily_bars import world as world

TZ = owned_daily_read.BEIJING
PATH = f"/api/v1/securities/{CODE}/bars?freq=1m"
PREVIOUS = DAY - dt.timedelta(days=1)


def at(hour: int, minute: int, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), TZ)


def row(stamp: dt.datetime, **overrides: object) -> dict[str, object]:
    return {
        "code": CODE, "ts": stamp, "source": "mairui", "source_licence_id": LID,
        "revision": 0, "fetched_at": stamp, "is_final": False,
        "open": Decimal("10"), "high": Decimal("11"), "low": Decimal("9"),
        "close": Decimal("10"), "volume": Decimal("3"), "amount": Decimal("3000"),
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


@pytest.fixture
def minute_unit_code(world: SimpleNamespace) -> str:
    """Register a fictional security in the isolated test database."""
    code = "689999.SH"
    with world.engine.begin() as conn:
        conn.execute(text("INSERT INTO market.securities VALUES (:code,'合成股份')"), {"code": code})
    return code


def test_minute_http_returns_240_owned_bars_and_unit(world, monkeypatch):
    prior_close(world)
    stamps = [
        first + dt.timedelta(minutes=i)
        for first in (at(9, 31), at(13, 1))
        for i in range(120)
    ]
    put(world, *(row(ts, close=Decimal("10.25") if ts == stamps[-1] else Decimal("10"))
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
        unknown = client.get("/api/v1/securities/999999.SH/bars?freq=1m")
        assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "NOT_FOUND"
        with world.engine.begin() as conn:
            conn.execute(text("INSERT INTO market.security_code_history VALUES (:code, :old)"),
                         {"code": CODE, "old": "999998.BJ"})
        old = client.get("/api/v1/securities/999998.BJ/bars?freq=1m")
        assert old.status_code == 404 and old.json()["error"]["details"]["superseded_by"] == CODE
        client.cookies.set(SESSION_COOKIE, "two")
        other = client.get(PATH + f"&user_id={OWNER}")
        assert other.status_code == 200 and other.json()["items"] == []
        assert other.json()["gaps"][0]["reason"] == "data_licence_unavailable"
        daily = client.get(PATH.replace("freq=1m", "freq=d"))
        assert "x-volume-unit" not in daily.headers


def test_minute_zero_volume_day_returns_zero_shares(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, minute_unit_code: str,
) -> None:
    stamps = (at(9, 31), at(9, 32))
    put(world, *(row(ts, code=minute_unit_code, volume=Decimal(0), amount=Decimal(0))
                 for ts in stamps))

    with minute_client(world, monkeypatch) as client:
        client.cookies.set(SESSION_COOKIE, "one")
        response = client.get(f"/api/v1/securities/{minute_unit_code}/bars?freq=1m")

    assert response.status_code == 200
    assert response.headers["x-volume-unit"] == "share"
    data = response.json()
    assert [(item["t"], item["volume"], item["avg_price"]) for item in data["items"]] == [
        (ts.isoformat(), "0.0000", None) for ts in stamps
    ]
    assert all(gap["message"] != "单位待核" for gap in data["gaps"])


def test_minute_zero_volume_with_conflicting_positive_rows_remains_pending(
    world: SimpleNamespace, minute_unit_code: str,
) -> None:
    stamps = (at(9, 31), at(9, 32), at(9, 33))
    put(
        world,
        row(stamps[0], code=minute_unit_code, volume=Decimal(0), amount=Decimal(0)),
        row(stamps[1], code=minute_unit_code, volume=Decimal(3)),
        row(stamps[2], code=minute_unit_code, volume=Decimal(300)),
    )

    data = read(world, code=minute_unit_code)
    assert [(item["t"], item["volume"], item["avg_price"]) for item in data["items"]] == [
        (ts.isoformat(), None, None) for ts in stamps
    ]
    assert {"key": f"bars.{minute_unit_code}.1m.{DAY}.unit", "reason": "no_source",
            "message": "单位待核"} in data["gaps"]


def test_minute_zero_volume_with_consistent_lot_rows_converts_to_shares(
    world: SimpleNamespace, minute_unit_code: str,
) -> None:
    first, second, third = at(9, 31), at(9, 32), at(9, 33)
    put(
        world,
        row(first, code=minute_unit_code, volume=Decimal(0), amount=Decimal(0)),
        row(second, code=minute_unit_code, volume=Decimal(3)),
        row(third, code=minute_unit_code, volume=Decimal(4), amount=Decimal(4000)),
    )

    data = read(world, code=minute_unit_code)
    assert [(item["t"], item["volume"], item["avg_price"]) for item in data["items"]] == [
        (first.isoformat(), "0.0000", None),
        (second.isoformat(), "300.0000", "10.0000"),
        (third.isoformat(), "400.0000", "10.0000"),
    ]
    assert all(gap["message"] != "单位待核" for gap in data["gaps"])


@pytest.mark.parametrize("source_volume", ["10", "1000"], ids=["lots", "shares"])
def test_minute_volume_and_average_use_confirmed_share_factor(world, source_volume):
    put(world, row(
        at(9, 31), high=Decimal("12"), low=Decimal("12"), close=Decimal("12"),
        volume=Decimal(source_volume), amount=Decimal("12000"),
    ))

    item, = read(world)["items"]
    assert (item["volume"], item["avg_price"]) == ("1000.0000", "12.0000")


def test_minute_unit_pending_retains_amount_and_survives_gap_truncation(world):
    prior_close(world)
    put(world, *(row(
        at(9, 31) + dt.timedelta(minutes=2 * i),
        high=Decimal("12"), low=Decimal("12"), close=Decimal("12"),
        volume=Decimal("10"), amount=Decimal("4440"),
    ) for i in range(22)))

    content = read(world)
    assert len(content["items"]) == 22
    assert all(
        (item["volume"], item["avg_price"], item["amount"]) == (None, None, "4440.0000")
        for item in content["items"]
    )
    key = f"bars.{CODE}.1m.{DAY}.unit"
    assert content["gaps"][0] == {"key": key, "reason": "no_source", "message": "单位待核"}
    assert sum(gap["key"] == key for gap in content["gaps"]) == 1
    assert len(content["gaps"]) == 20
    assert content["gaps"][-1]["key"].endswith(".overflow")


def test_minute_share_factor_is_resolved_separately_for_each_day(world):
    first, second = at(9, 31, PREVIOUS), at(9, 31)
    put(world, *(row(
        stamp, high=Decimal("12"), low=Decimal("12"), close=Decimal("12"),
        volume=Decimal(volume), amount=Decimal("12000"),
    ) for stamp, volume in ((first, "10"), (second, "1000"))))

    content = read(world, f"&from={PREVIOUS}&to={DAY}")
    assert [(item["t"], item["volume"], item["avg_price"]) for item in content["items"]] == [
        (first.isoformat(), "1000.0000", "12.0000"),
        (second.isoformat(), "1000.0000", "12.0000"),
    ]


def test_minute_unit_pending_is_consistent_across_cursor_pages(world: SimpleNamespace) -> None:
    first, second = at(9, 31), at(9, 32)
    put(world, *(row(stamp, volume=Decimal(volume), amount=Decimal(1000))
                 for stamp, volume in ((first, 1), (second, 100))))

    newest = read(world, "&limit=1")
    assert newest["next_before"] == second.isoformat()
    older = read(world, "&limit=1&before=" + quote(newest["next_before"], safe=""))
    assert older["next_before"] is None
    key = f"bars.{CODE}.1m.{DAY}.unit"
    for content, stamp in ((newest, second), (older, first)):
        item, = content["items"]
        assert item["t"] == stamp.isoformat()
        assert (item["volume"], item["avg_price"], item["amount"]) == (None, None, "1000.0000")
        assert [gap for gap in content["gaps"] if gap["key"] == key] == [
            {"key": key, "reason": "no_source", "message": "单位待核"},
        ]


@pytest.mark.parametrize(("bad_rows", "pending"), [(2, True), (1, False)])
def test_minute_unit_uses_full_day_outside_query_window(
    world: SimpleNamespace, bad_rows: int, pending: bool,
) -> None:
    lots = [row(at(9, 31) + dt.timedelta(minutes=i)) for i in range(20)]
    shares = [row(at(9, 51 + i), volume=Decimal(300)) for i in range(bad_rows)]
    put(world, *lots, *shares)

    bounded = read(world, f"&from={DAY}&to={DAY}")
    assert len(bounded["items"]) == 20 + bad_rows
    window = read(world, "&limit=2&before=" + quote(at(9, 51).isoformat(), safe=""))
    assert window["next_before"] == at(9, 49).isoformat()
    older = read(world, "&limit=2&before=" + quote(window["next_before"], safe=""))
    expected = (None, None) if pending else ("300.0000", "10.0000")
    key = f"bars.{CODE}.1m.{DAY}.unit"
    for content, items, first, count in (
        (bounded, bounded["items"][:20], at(9, 31), 20),
        (window, window["items"], at(9, 49), 2),
        (older, older["items"], at(9, 47), 2),
    ):
        assert [item["t"] for item in items] == [
            (first + dt.timedelta(minutes=i)).isoformat() for i in range(count)
        ]
        assert [(item["volume"], item["avg_price"]) for item in items] == [expected] * len(items)
        assert [gap["message"] for gap in content["gaps"] if gap["key"] == key] == (
            ["单位待核"] if pending else []
        )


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
        row(stamp, revision=2, close=Decimal("22"), fetched_at=at(9, 34)),
        row(stamp, close=Decimal("44"), source_licence_id=other_licence),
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


@pytest.mark.parametrize("bound", ["from", "before"])
def test_minute_explicit_opening_window_reports_e3(world, monkeypatch, bound):
    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(9, 30))
    seed(world, is_suspended=True, fetched_at=at(9, 0))
    put(world, row(at(15, 0, PREVIOUS)), row(at(9, 31)))
    cursor = quote(at(9, 35).astimezone(dt.UTC).isoformat(), safe="")
    value = DAY.isoformat() if bound == "from" else cursor
    content = read(world, f"&{bound}={value}")
    assert content["items"] == [] and content["next_before"] is None
    assert content["data_status"] == "unavailable" and content["data_as_of"] is None
    assert [gap["reason"] for gap in content["gaps"]] == ["not_yet_published"]


@pytest.mark.parametrize("bound", ["from", "before"])
def test_minute_suspended_window_reports_e4_and_hides_cached_rows(world, bound):
    seed(world, is_suspended=True)
    put(world, row(at(9, 31)), row(at(9, 32)))
    cursor = quote(at(10, 0).isoformat(), safe="")
    value = DAY.isoformat() if bound == "from" else cursor
    content = read(world, f"&limit=1&{bound}={value}")
    assert content["items"] == [] and content["next_before"] is None
    assert content["data_status"] == "unavailable" and content["data_as_of"] is None
    assert [(gap["key"], gap["reason"]) for gap in content["gaps"]] == [
        (f"bars.{CODE}.1m.{DAY}", "suspended"),
    ]


def test_minute_pagination_skips_suspended_rows_before_limit(world):
    start = DAY - dt.timedelta(days=2)
    seed(world, day=PREVIOUS, is_suspended=True)
    put(world, row(at(15, 0, start)), row(at(9, 31, PREVIOUS)),
        row(at(9, 32, PREVIOUS)), row(at(9, 31)))

    full = read(world, f"&from={start}")
    assert [item["t"] for item in full["items"]] == [
        at(15, 0, start).isoformat(), at(9, 31).isoformat(),
    ]
    assert full["data_status"] == "partial"
    assert [(gap["key"], gap["reason"]) for gap in full["gaps"]
            if f".{PREVIOUS}" in gap["key"]] == [(f"bars.{CODE}.1m.{PREVIOUS}", "suspended")]

    newest = read(world, f"&from={start}&limit=1")
    assert newest["next_before"] == at(9, 31).isoformat()
    older = read(world, "&limit=1&before=" + quote(newest["next_before"], safe=""))
    assert [item["t"] for item in older["items"]] == [at(15, 0, start).isoformat()]
    assert older["next_before"] is None
    assert any(gap["reason"] == "suspended" for gap in older["gaps"])


@pytest.mark.parametrize("evidence", ["other-licence", "other-source", "future"])
def test_minute_ignores_suspension_evidence_not_visible_to_caller(world, evidence):
    overrides = {
        "other-licence": {"lid": uuid.UUID(int=8)},
        "other-source": {"source": "tdx_local"},
        "future": {"fetched_at": NOW + dt.timedelta(seconds=1)},
    }
    seed(world, is_suspended=True, **overrides[evidence])
    put(world, row(at(9, 31)))
    content = read(world, f"&from={DAY}")
    assert [item["t"] for item in content["items"]] == [at(9, 31).isoformat()]
    assert all(gap["reason"] != "suspended" for gap in content["gaps"])


@pytest.mark.parametrize("missing", [False, True])
def test_minute_intraday_age_and_pagination(world, monkeypatch, missing):
    monkeypatch.setattr(owned_daily_read, "_now", lambda: at(9, 40))
    prior_close(world)
    put(world, row(at(9, 31)), row(at(9, 33)), row(at(9, 34)))
    if not missing:
        put(world, row(at(9, 32)))
    content = read(world, "&limit=2")
    assert [item["t"] for item in content["items"]] == [
        at(9, 33).isoformat(), at(9, 34).isoformat(),
    ]
    assert content["data_status"] == ("partial" if missing else "stale")
    assert content["items"][0]["avg_price"] == (None if missing else "10.0000")
    cursor = quote(content["next_before"], safe="")
    previous = read(world, "&limit=2&before=" + cursor)
    assert len(previous["items"]) == (1 if missing else 2)
    assert previous["next_before"] is None


def test_minute_date_range_reports_missing_open_day_without_creating_bars(world):
    start = DAY - dt.timedelta(days=2)
    put(world, row(at(15, 0, start)), row(at(9, 31)))
    content = read(world, f"&from={start}&to={DAY}")
    assert [item["t"] for item in content["items"]] == [
        at(15, 0, start).isoformat(), at(9, 31).isoformat(),
    ]
    assert content["data_status"] == "partial"
    assert any(f".{PREVIOUS}T" in gap["key"] for gap in content["gaps"])
