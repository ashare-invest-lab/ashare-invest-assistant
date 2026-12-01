"""A/B 端到端：入库按手、1m 读接口按股，同一份合成数据贯穿两段。

只在 selfchecks.test_s2_owned_daily_bars.world 创建的一次性 PostgreSQL
隔离库里写虚构夹具；其中的 daily_bars 直接 INSERT 仅用于测试，不是生产写入口。
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, select, text

from app.aggregates import t_view
from app.auth import deps
from app.auth.sessions import SESSION_COOKIE, Session
from app.config import Settings
from app.db.tables.market import daily_bars, minute_bars
from app.ingest.minute_bars_today import MinuteBar, _write_bars
from app.main import create_app
from app.schemas.enums import SecurityType
from selfchecks.test_b04_bars import MemorySessions
from selfchecks.test_s2_owned_daily_bars import DAY, LID, NOW, OWNER, world

CODE = "999991.SZ"
PREVIOUS = DAY - dt.timedelta(days=1)
BEIJING = dt.timezone(dt.timedelta(hours=8))
AT_0931 = dt.datetime.combine(DAY, dt.time(9, 31), BEIJING)


def at(hour: int, minute: int, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), BEIJING)


def prepare(world: object) -> None:
    with world.engine.begin() as conn:  # type: ignore[attr-defined]
        conn.execute(
            text(
                "INSERT INTO market.securities (code, name) VALUES (:code, '合成股份') "
                "ON CONFLICT (code) DO NOTHING"
            ),
            {"code": CODE},
        )
        conn.execute(
            insert(daily_bars).values(
                code=CODE,
                trade_date=PREVIOUS,
                adj_type="none",
                open=Decimal("9.50"),
                high=Decimal("9.60"),
                low=Decimal("9.40"),
                close=Decimal("9.50"),
                volume=Decimal("100"),
                amount=Decimal("950"),
                pre_close=None,
                is_suspended=False,
                source="mairui",
                source_licence_id=LID,
                fetched_at=at(17, 20, PREVIOUS),
            )
        )


def ingest_bar(
    world: object, ts: dt.datetime, *, lots: int, amount: int, price: int
) -> None:
    bar = MinuteBar(
        CODE,
        ts,
        {
            "open": Decimal(price),
            "high": Decimal(price),
            "low": Decimal(price),
            "close": Decimal(price),
            "volume": Decimal(lots),
            "amount": Decimal(amount),
        },
    )
    with world.engine.begin() as conn:  # type: ignore[attr-defined]
        written = _write_bars(conn, [bar], licence_id=LID, fetched_at=at(15, 5))
    assert written == 1


def write_bar(world: object, *, lots: int, amount: int, price: int) -> None:
    ingest_bar(world, AT_0931, lots=lots, amount=amount, price=price)


def read_via_http(
    world: object,
    monkeypatch: pytest.MonkeyPatch,
    query: str = "freq=1m&adjust=none&limit=240",
) -> dict[str, object]:
    settings = Settings(_env_file=None, app_env="test", database_url=None, redis_url=None)
    app = create_app(settings)
    store = MemorySessions({
        "one": Session("synthetic", str(OWNER), "synthetic", NOW.isoformat()),
    })
    app.dependency_overrides[deps.get_engine] = lambda: world.engine  # type: ignore[attr-defined]
    app.dependency_overrides[deps.get_session_store] = lambda: store
    monkeypatch.setattr(
        deps, "load_user", lambda _engine, uid: SimpleNamespace(id=uid, status="approved"),
    )
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE, "one")
        response = client.get(f"/api/v1/securities/{CODE}/bars?{query}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("lots", "amount", "price", "shares", "avg"),
    [
        (1, 1000, 10, "100.0000", "10.0000"),
        (10, 12000, 12, "1000.0000", "12.0000"),
    ],
)
def test_ingest_to_read_api_uses_lots_then_shares(
    world: object,
    monkeypatch: pytest.MonkeyPatch,
    lots: int,
    amount: int,
    price: int,
    shares: str,
    avg: str,
) -> None:
    prepare(world)
    write_bar(world, lots=lots, amount=amount, price=price)
    with world.engine.connect() as conn:  # type: ignore[attr-defined]
        stored = conn.execute(
            select(minute_bars.c.volume, minute_bars.c.amount).where(
                minute_bars.c.code == CODE, minute_bars.c.ts == AT_0931,
            )
        ).one()
    assert stored.volume == Decimal(lots)
    assert stored.amount == Decimal(amount)

    data = read_via_http(world, monkeypatch)
    assert data["items"] == [
        {
            "t": AT_0931.isoformat(),
            "open": f"{price}.0000",
            "high": f"{price}.0000",
            "low": f"{price}.0000",
            "close": f"{price}.0000",
            "pre_close": None,
            "volume": shares,
            "amount": f"{amount}.0000",
            "avg_price": avg,
            "is_final": False,
        }
    ]
    assert data["pre_close"] == "9.5000"
    assert data["data_status"] == "partial"
    assert any("缺" in gap["message"] for gap in data["gaps"])


@pytest.mark.parametrize(
    ("lots", "amount", "price", "shares", "vwap"),
    [
        (1, 1000, 10, Decimal("100"), "10.00"),
        (10, 12000, 12, Decimal("1000"), "12.00"),
    ],
)
def test_tview_page_avg_and_deviation_use_shares(
    world: object,
    lots: int,
    amount: int,
    price: int,
    shares: Decimal,
    vwap: str,
) -> None:
    prepare(world)
    write_bar(world, lots=lots, amount=amount, price=price)
    with world.engine.connect() as conn:  # type: ignore[attr-defined]
        bars = t_view.today_bars(conn, CODE, DAY, NOW.astimezone(BEIJING))
    assert [bar.volume for bar in bars] == [shares]
    view = t_view.build(
        code=CODE,
        security_type=SecurityType.STOCK,
        base_qty=Decimal("100"),
        sold_today=Decimal("0"),
        holding_sellable=None,
        bars=bars,
        history=[Decimal("10")] * 5,
        now=at(10, 0),
        trading_day=True,
        scheduled=False,
        interval_s=60,
        thresholds=None,
    )
    assert view.vwap == vwap
    assert view.dev_pct == "0.0000"


def test_incomplete_day_reports_gap_without_fabricated_minutes(
    world: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare(world)
    ingest_bar(world, AT_0931, lots=1, amount=1000, price=10)
    ingest_bar(world, at(9, 33), lots=1, amount=1000, price=10)
    data = read_via_http(world, monkeypatch)
    assert [item["t"] for item in data["items"]] == [
        AT_0931.isoformat(),
        at(9, 33).isoformat(),
    ]
    assert data["items"][0]["avg_price"] == "10.0000"
    assert data["items"][1]["avg_price"] is None
    assert data["data_status"] == "partial"
    assert any("缺 1 分钟" in gap["message"] for gap in data["gaps"])
    assert all(item["t"] != at(9, 32).isoformat() for item in data["items"])


def test_duplicate_revision_uses_latest_visible_once(
    world: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare(world)
    ingest_bar(world, AT_0931, lots=1, amount=1000, price=10)
    ingest_bar(world, AT_0931, lots=2, amount=2400, price=12)
    data = read_via_http(world, monkeypatch)
    assert len(data["items"]) == 1
    item = data["items"][0]
    assert item["volume"] == "200.0000"
    assert item["amount"] == "2400.0000"
    assert item["avg_price"] == "12.0000"


def test_pagination_keeps_cumulative_avg_and_no_overlap(
    world: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare(world)
    for hour, minute, price in ((9, 31, 10), (9, 32, 12), (9, 33, 10), (9, 34, 12)):
        ingest_bar(world, at(hour, minute), lots=1, amount=price * 100, price=price)

    newest = read_via_http(world, monkeypatch, "freq=1m&adjust=none&limit=2")
    assert [item["t"] for item in newest["items"]] == [
        at(9, 33).isoformat(),
        at(9, 34).isoformat(),
    ]
    assert newest["next_before"] == at(9, 33).isoformat()
    assert newest["items"][0]["avg_price"] == "10.6667"
    assert newest["items"][1]["avg_price"] == "11.0000"

    cursor = quote(str(newest["next_before"]), safe="")
    older = read_via_http(world, monkeypatch, f"freq=1m&adjust=none&limit=2&before={cursor}")
    assert [item["t"] for item in older["items"]] == [
        at(9, 31).isoformat(),
        at(9, 32).isoformat(),
    ]
    assert older["next_before"] is None
    assert older["items"][0]["avg_price"] == "10.0000"
    assert older["items"][1]["avg_price"] == "11.0000"

    stamps = [item["t"] for item in [*newest["items"], *older["items"]]]
    assert len(stamps) == len(set(stamps)) == 4


def _minute_stamps(day: dt.date) -> list[dt.datetime]:
    return [
        dt.datetime.combine(day, dt.time(9, 31), BEIJING) + dt.timedelta(minutes=i)
        for i in range(120)
    ] + [
        dt.datetime.combine(day, dt.time(13, 1), BEIJING) + dt.timedelta(minutes=i)
        for i in range(120)
    ]


def test_five_zero_trade_days_report_no_history_trades(world: object) -> None:
    prepare(world)
    history_days = [DAY - dt.timedelta(days=n) for n in (1, 2, 3, 6, 7)]
    rows = [
        {
            "code": CODE,
            "ts": stamp,
            "open": Decimal("10"),
            "high": Decimal("10"),
            "low": Decimal("10"),
            "close": Decimal("10"),
            "volume": Decimal("0"),
            "amount": Decimal("0"),
            "source": "mairui",
            "source_licence_id": LID,
            "fetched_at": at(17, 20, day),
        }
        for day in history_days
        for stamp in _minute_stamps(day)
    ]
    with world.engine.begin() as conn:  # type: ignore[attr-defined]
        conn.execute(insert(minute_bars), rows)
    t_view._HISTORY.clear()
    with world.engine.connect() as conn:  # type: ignore[attr-defined]
        history = t_view.history_volumes(conn, CODE, DAY, NOW.astimezone(BEIJING))
    assert history == [Decimal("0")] * 5
    view = t_view.build(
        code=CODE,
        security_type=SecurityType.STOCK,
        base_qty=Decimal("100"),
        sold_today=Decimal("0"),
        holding_sellable=None,
        bars=[
            t_view.Bar(
                ts=AT_0931,
                close=Decimal("10"),
                volume=Decimal("100"),
                amount=Decimal("1000"),
            )
        ],
        history=history,
        now=at(10, 0),
        trading_day=True,
        scheduled=False,
        interval_s=60,
        thresholds=None,
    )
    assert view.volume_ratio is None
    assert any(gap.message == "历史 5 日无成交" for gap in view.gaps)
