"""在隔离 PostgreSQL 的自建 schema 中用虚构分时验证做 T 视图。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from sqlalchemy import Connection, create_engine, insert, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError
from sqlalchemy.schema import CreateSchema

from app.aggregates import t_view
from app.aggregates.models import TView
from app.db.tables.market import minute_bars
from app.marketdata.minute_units import UNIT_PENDING
from app.schemas.enums import SecurityType

NOW = dt.datetime(2026, 12, 1, 9, 31, tzinfo=t_view.BEIJING)
PAST_DAYS = (
    dt.date(2026, 11, 30),
    dt.date(2026, 11, 27),
    dt.date(2026, 11, 26),
    dt.date(2026, 11, 25),
    dt.date(2026, 11, 24),
    dt.date(2026, 11, 23),
)
CODE = "689999.SH"
LICENCE_ID = uuid.UUID(int=1)  # 隔离库专用的虚构归属 ID。


@pytest.fixture
def isolated_pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if not configured:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    try:
        url = make_url(configured)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 必须指定回环 PostgreSQL 地址", pytrace=False)
    if url.get_backend_name() != "postgresql" or url.host != "127.0.0.1" or url.query:
        pytest.fail("AIA_TEST_DATABASE_URL 必须是无查询参数的回环 PostgreSQL 地址", pytrace=False)

    schema = "test_g_be_min_unit_" + uuid.uuid4().hex
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        connect_args={"connect_timeout": 2},
        execution_options={"schema_translate_map": {minute_bars.schema: schema}},
    )
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.skip("AIA_TEST_DATABASE_URL 指定的测试 PostgreSQL 无法连接")
        with conn:
            # 建表与造数同一事务，连接退出时回滚整个测试 schema。
            conn.execute(CreateSchema(schema))
            minute_bars.create(conn)
            monkeypatch.setattr(t_view, "_HISTORY", {})
            yield conn
    finally:
        engine.dispose()


def _row(
    ts: dt.datetime,
    volume: int,
    amount: int,
    *,
    price: int = 12,
    revision: int = 0,
    fetched_at: dt.datetime | None = None,
) -> dict[str, object]:
    return {
        "code": CODE,
        "ts": ts,
        "low": Decimal(price),
        "high": Decimal(price),
        "close": Decimal(price),
        "volume": Decimal(volume),
        "amount": Decimal(amount),
        "source": "mairui",
        "source_licence_id": LICENCE_ID,
        "revision": revision,
        "fetched_at": ts if fetched_at is None else fetched_at,
    }


def _day_rows(day: dt.date, volume: int = 100, amount: int = 1200) -> list[dict[str, object]]:
    return [
        _row(
            dt.datetime.combine(day, start, t_view.BEIJING) + dt.timedelta(minutes=offset),
            volume,
            amount,
        )
        for start in (dt.time(9, 31), dt.time(13, 1))
        for offset in range(120)
    ]


def _build(conn: Connection, history: list[Decimal | None]) -> TView:
    return t_view.build(
        code=CODE,
        security_type=SecurityType.STOCK,
        base_qty=Decimal(50),
        sold_today=Decimal(0),
        holding_sellable=None,
        bars=t_view.today_bars(conn, CODE, NOW.date(), NOW),
        history=history,
        now=NOW,
        trading_day=True,
        scheduled=False,
        interval_s=60,
        thresholds=None,
    )


@pytest.mark.parametrize(
    ("source_volume", "amount", "shares", "pending"),
    [(10, 12000, 1000, False), (1000, 12000, 1000, False), (10, 4440, 10, True)],
    ids=["手量", "股量", "待核"],
)
def test_today_bars_projects_only_visible_mairui_rows(
    isolated_pg: Connection, source_volume: int, amount: int, shares: int, pending: bool
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, source_volume, amount),
            _row(NOW + dt.timedelta(minutes=1), 10, 4440),
            _row(NOW, 10, 4440) | {"source": "tdx_local", "source_licence_id": None},
        ],
    )

    bars = t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW)

    assert bars == [t_view.Bar(NOW, Decimal(12), Decimal(shares), Decimal(amount), pending)]


def test_history_volumes_projects_each_day_and_does_not_cache_pending(
    isolated_pg: Connection,
) -> None:
    rows = []
    for day, volume, amount in zip(
        PAST_DAYS, [10, 200, 0, 3, 400, 500], [12000, 2400, 0, 3600, 4800, 6000], strict=True
    ):
        first = dt.datetime.combine(day, dt.time(9, 31), t_view.BEIJING)
        day_rows = _day_rows(day, 0, 0)
        day_rows[0] = _row(first, volume, amount)
        if day == PAST_DAYS[0]:
            day_rows[1] = _row(first + dt.timedelta(minutes=1), 2, 2376)
        rows.extend(day_rows)
    isolated_pg.execute(
        insert(minute_bars),
        [*rows, _row(NOW, 10, 4440)],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW)

    assert history == [Decimal(1200), Decimal(200), None, Decimal(300), Decimal(400)]
    assert t_view.volume_ratio(Decimal(100), 1, history) == (None, UNIT_PENDING)
    assert (CODE, NOW.date()) not in t_view._HISTORY

    isolated_pg.execute(
        update(minute_bars)
        .where(
            minute_bars.c.ts == dt.datetime.combine(PAST_DAYS[2], NOW.timetz()),
        )
        .values(volume=50, amount=600)
    )
    assert t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW) == [
        Decimal(1200),
        Decimal(200),
        Decimal(50),
        Decimal(300),
        Decimal(400),
    ]
    assert (CODE, NOW.date()) in t_view._HISTORY


@pytest.mark.parametrize("older_day", [False, True], ids=["仅四完整日", "顺延更早日"])
def test_history_skips_day_missing_last_minute(isolated_pg: Connection, older_day: bool) -> None:
    rows = [*_day_rows(PAST_DAYS[0])[:-1], _row(NOW, 200, 2400)]
    for day in PAST_DAYS[1:5]:
        rows.extend(_day_rows(day))
    if older_day:
        rows.extend(_day_rows(PAST_DAYS[5], 200, 2400))
    isolated_pg.execute(insert(minute_bars), rows)

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW)
    view = _build(isolated_pg, history)

    if older_day:
        assert history == [Decimal(24000)] * 4 + [Decimal(48000)]
        assert view.volume_ratio == "1.67"
    else:
        assert view.volume_ratio is None
        assert [(gap.key, gap.message) for gap in view.gaps] == [
            ("t_view.volume_ratio", "历史分时不足 5 个交易日")
        ]
        assert history == [Decimal(24000)] * 4
        assert (CODE, NOW.date()) not in t_view._HISTORY


@pytest.mark.parametrize("off_grid", [dt.time(13, 0), dt.time(14, 59, 30)])
def test_history_rejects_240_rows_with_an_invalid_label(
    isolated_pg: Connection, off_grid: dt.time
) -> None:
    day = PAST_DAYS[0]
    isolated_pg.execute(
        insert(minute_bars),
        [*_day_rows(day)[:-1], _row(dt.datetime.combine(day, off_grid, t_view.BEIJING), 100, 1200)],
    )

    assert t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW) == []


@pytest.mark.parametrize("missing", ["volume", "amount"])
def test_history_rejects_null_in_latest_revision(isolated_pg: Connection, missing: str) -> None:
    day = PAST_DAYS[0]
    ts = dt.datetime.combine(day, dt.time(15), t_view.BEIJING)
    isolated_pg.execute(
        insert(minute_bars),
        [*_day_rows(day), _row(ts, 100, 1200, revision=1) | {missing: None}],
    )

    assert t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW) == []


def test_history_reports_shortage_even_if_a_complete_day_has_pending_units(
    isolated_pg: Connection,
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            *_day_rows(PAST_DAYS[0], 10, 4440),
            *(row for day in PAST_DAYS[1:4] for row in _day_rows(day)),
            _row(NOW, 200, 2400),
        ],
    )

    view = _build(isolated_pg, t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW))

    assert view.volume_ratio is None
    assert [(gap.key, gap.message) for gap in view.gaps] == [
        ("t_view.volume_ratio", "历史分时不足 5 个交易日")
    ]


@pytest.mark.parametrize("old_volume", [200, 2], ids=["旧版股量", "旧版手量"])
def test_today_uses_latest_revision_for_vwap_and_ratio(
    isolated_pg: Connection, old_volume: int
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [_row(NOW, old_volume, 2000, price=10), _row(NOW, 200, 2400, revision=1)],
    )

    view = _build(isolated_pg, [Decimal(24000)] * 5)

    assert (view.vwap, view.dev_pct, view.volume_ratio) == ("12.00", "0.0000", "2.00")


def test_today_ignores_future_revision(isolated_pg: Connection) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, 200, 2400),
            _row(NOW, 100, 1000, price=10, revision=1, fetched_at=NOW + dt.timedelta(seconds=1)),
        ],
    )

    view = _build(isolated_pg, [Decimal(24000)] * 5)

    assert (view.vwap, view.dev_pct, view.volume_ratio) == ("12.00", "0.0000", "2.00")


def test_today_breaks_revision_tie_by_row_id(isolated_pg: Connection) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, 100, 1000, price=10)
            | {"row_id": uuid.UUID(int=1), "source_licence_id": uuid.UUID(int=2)},
            _row(NOW, 200, 2400) | {"row_id": uuid.UUID(int=2)},
        ],
    )

    assert t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW) == [
        t_view.Bar(NOW, Decimal(12), Decimal(200), Decimal(2400))
    ]


@pytest.mark.parametrize("missing", ["close", "volume", "amount"])
def test_today_never_falls_back_from_latest_null(isolated_pg: Connection, missing: str) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [_row(NOW, 200, 2400), _row(NOW, 200, 2400, revision=1) | {missing: None}],
    )

    assert t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW) == []


def test_today_factor_uses_visible_revision_with_null_close(isolated_pg: Connection) -> None:
    later = NOW + dt.timedelta(minutes=1)
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, 2, 2400) | {"close": None},
            _row(later, 200, 2400),
        ],
    )

    assert t_view.today_bars(isolated_pg, CODE, NOW.date(), later) == [
        t_view.Bar(later, Decimal(12), Decimal(200), Decimal(2400), unit_pending=True)
    ]


@pytest.mark.parametrize("future", [False, True], ids=["被取代的旧版", "查询后才可见"])
def test_history_uses_only_latest_visible_revision(isolated_pg: Connection, future: bool) -> None:
    ts = dt.datetime.combine(PAST_DAYS[0], NOW.timetz())
    rows = [row for day in PAST_DAYS[:5] for row in _day_rows(day)]
    if future:
        rows.append(_row(ts, 400, 4800, revision=1, fetched_at=NOW + dt.timedelta(seconds=1)))
    else:
        rows[0] = _row(ts, 400, 4800)
        rows.append(_row(ts, 100, 1200, revision=1))
    isolated_pg.execute(insert(minute_bars), [*rows, _row(NOW, 200, 2400)])

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW)

    assert _build(isolated_pg, history).volume_ratio == "2.00"
    assert history == [Decimal(24000)] * 5


def test_history_cache_does_not_leak_later_snapshot(isolated_pg: Connection) -> None:
    later = NOW + dt.timedelta(seconds=1)
    ts = dt.datetime.combine(PAST_DAYS[0], NOW.timetz())
    rows = [row for day in PAST_DAYS[:5] for row in _day_rows(day)]
    isolated_pg.execute(
        insert(minute_bars),
        [*rows, _row(ts, 400, 4800, revision=1, fetched_at=later)],
    )

    assert t_view.history_volumes(isolated_pg, CODE, later.date(), later) == (
        [Decimal(24300)] + [Decimal(24000)] * 4
    )
    assert t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW) == [Decimal(24000)] * 5
