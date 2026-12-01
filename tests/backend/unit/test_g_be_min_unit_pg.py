"""在隔离 PostgreSQL 的自建 schema 中用虚构分时验证做 T 视图。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Column, Connection, MetaData, Table, create_engine, event, insert, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError
from sqlalchemy.schema import CreateSchema

from app.aggregates import models, products, service, t_view
from app.aggregates.models import TView
from app.db.base import metadata
from app.db.tables.licences import user_data_licence_holds, user_data_licence_status
from app.db.tables.market import daily_bars, minute_bars, securities, trading_calendar
from app.db.tables.realtime import daily_reports
from app.marketdata import daily_snapshot
from app.marketdata.minute_units import UNIT_PENDING
from app.schemas.enums import DataStatus, GapReason, MarketSession, SecurityType

NOW = dt.datetime(2026, 12, 1, 9, 31, tzinfo=t_view.BEIJING)
PAST_DAYS = (
    dt.date(2026, 11, 30),
    dt.date(2026, 11, 27),
    dt.date(2026, 11, 26),
    dt.date(2026, 11, 25),
    dt.date(2026, 11, 24),
    dt.date(2026, 11, 23),
)
CODE = "999991.SH"
LICENCE_ID = uuid.UUID(int=1)  # 隔离库专用的虚构归属 ID。
OTHER_LICENCE = uuid.UUID(int=2)
OWNER = uuid.UUID(int=3)
OTHER_OWNER = uuid.UUID(int=4)
CLOSED_DAY = dt.date(2026, 11, 29)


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
        execution_options={"schema_translate_map": {"app": schema, "market": schema}},
    )
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.skip("AIA_TEST_DATABASE_URL 指定的测试 PostgreSQL 无法连接")
        with conn:
            # 建表与造数同一事务，连接退出时回滚整个测试 schema。
            conn.execute(CreateSchema(schema))
            daily_bars.create(conn)
            minute_bars.create(conn)
            trading_calendar.create(conn)
            conn.execute(
                insert(trading_calendar),
                [{"date": day, "is_open": True} for day in (*PAST_DAYS, NOW.date())]
                + [{"date": CLOSED_DAY, "is_open": False}],
            )
            monkeypatch.setattr(t_view, "_HISTORY", {})
            yield conn
    finally:
        engine.dispose()


@pytest.fixture
def licence_status(isolated_pg: Connection, monkeypatch: pytest.MonkeyPatch) -> Table:
    # 用无证书内容的状态投影和空业务表运行真实 service.today 与证书查询。
    tables = {
        user_data_licence_holds,
        securities,
        daily_reports,
        products.suggestions,
        products.plan_drafts,
        products.alerts,
        products.action_plans,
        products.risk_events,
    }
    pending = list(tables)
    while pending:
        for fk in pending.pop().foreign_keys:
            dependency = fk.column.table
            if dependency not in tables:
                tables.add(dependency)
                pending.append(dependency)
    metadata.create_all(isolated_pg, tables=tables)
    status = Table(
        user_data_licence_status.name,
        MetaData(),
        *(Column(column.name, column.type) for column in user_data_licence_status.c),
        schema="app",
    )
    status.create(isolated_pg)
    monkeypatch.setattr(daily_snapshot, "licence_status", status)
    return status


def _row(
    ts: dt.datetime,
    volume: int,
    amount: int,
    *,
    price: int = 12,
    revision: int = 0,
    fetched_at: dt.datetime | None = None,
    licence_id: uuid.UUID = LICENCE_ID,
    is_final: bool | None = True,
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
        "source_licence_id": licence_id,
        "revision": revision,
        "fetched_at": ts if fetched_at is None else fetched_at,
        "is_final": is_final,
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


def _build(
    conn: Connection,
    history: t_view.History | list[Decimal | None],
    now: dt.datetime = NOW,
) -> TView:
    return t_view.build(
        code=CODE,
        security_type=SecurityType.STOCK,
        base_qty=Decimal(50),
        sold_today=Decimal(0),
        holding_sellable=None,
        bars=t_view.today_bars(conn, CODE, now.date(), now, licence=LICENCE_ID),
        history=history,
        now=now,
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

    bars = t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)

    assert bars == [t_view.Bar(NOW, Decimal(12), Decimal(shares), Decimal(amount), pending)]


def test_history_volumes_projects_each_day_and_does_not_cache_pending(
    isolated_pg: Connection,
) -> None:
    rows = []
    for day, volume, amount in zip(
        PAST_DAYS, [10, 200, 10, 3, 400, 500], [12000, 2400, 4440, 3600, 4800, 6000], strict=True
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

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)

    assert list(history.volumes) == [Decimal(1200), Decimal(200), None, Decimal(300), Decimal(400)]
    assert t_view.volume_ratio(Decimal(100), 1, history.volumes) == (None, UNIT_PENDING)
    assert (LICENCE_ID, CODE, NOW.date()) not in t_view._HISTORY

    isolated_pg.execute(
        update(minute_bars)
        .where(
            minute_bars.c.ts == dt.datetime.combine(PAST_DAYS[2], NOW.timetz()),
        )
        .values(volume=50, amount=600)
    )
    repaired = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    assert repaired.volumes == (
        Decimal(1200),
        Decimal(200),
        Decimal(50),
        Decimal(300),
        Decimal(400),
    )
    assert (LICENCE_ID, CODE, NOW.date()) in t_view._HISTORY


def test_five_complete_zero_volume_days_report_no_trades(isolated_pg: Connection) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [*(row for day in PAST_DAYS[:5] for row in _day_rows(day, 0, 0)), _row(NOW, 6, 7200)],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert view.volume_ratio is None
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.volume_ratio", GapReason.NO_SOURCE, "历史 5 日无成交"),
    ]
    assert list(history.volumes) == [Decimal(0)] * 5


@pytest.mark.parametrize(
    ("zero_days", "expected_ratio"), [(1, "3.75"), (2, "5.00"), (3, "7.50"), (4, "15.00")]
)
def test_complete_zero_and_hand_volume_days_share_the_denominator(
    isolated_pg: Connection, zero_days: int, expected_ratio: str
) -> None:
    rows = [row for day in PAST_DAYS[:zero_days] for row in _day_rows(day, 0, 0)]
    rows.extend(row for day in PAST_DAYS[zero_days:5] for row in _day_rows(day, 2, 2400))
    isolated_pg.execute(insert(minute_bars), [*rows, _row(NOW, 6, 7200)])

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    # 当日 600 股，非零日每分钟 200 股，五日均量的分母固定为 1200 分钟。
    assert view.volume_ratio == expected_ratio
    assert view.gaps == []
    assert list(history.volumes) == [Decimal(0)] * zero_days + [Decimal(48000)] * (5 - zero_days)


@pytest.mark.parametrize(
    ("today_volume", "today_amount", "history_volume", "history_amount"),
    [(1, 1200, 2, 2400), (100, 1200, 200, 2400)],
    ids=["手", "股"],
)
def test_hand_and_share_inputs_produce_same_three_metrics(
    isolated_pg: Connection,
    today_volume: int,
    today_amount: int,
    history_volume: int,
    history_amount: int,
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            *(
                row
                for day in PAST_DAYS[:5]
                for row in _day_rows(day, history_volume, history_amount)
            ),
            _row(NOW, today_volume, today_amount),
        ],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert history.volumes == (Decimal(48000),) * 5
    assert (view.vwap, view.dev_pct, view.volume_ratio) == ("12.00", "0.0000", "0.50")
    assert view.data_status is DataStatus.FRESH
    assert view.gaps == []


@pytest.mark.parametrize(
    ("evidence_overrides", "nonzero_minutes", "expected_third_volume", "expected_ratio"),
    [
        pytest.param({}, 0, None, "1.67", id="本人停牌顺延"),
        pytest.param(None, 0, 0, "2.50", id="无停牌证据"),
        pytest.param({"source_licence_id": OTHER_LICENCE}, 0, 0, "2.50", id="他人停牌证据"),
        pytest.param(
            {"fetched_at": NOW + dt.timedelta(seconds=1)}, 0, 0, "2.50", id="未来停牌证据"
        ),
        pytest.param({"code": "999992.SH"}, 0, 0, "2.50", id="其他代码停牌"),
        pytest.param({"trade_date": PAST_DAYS[1]}, 0, 0, "2.50", id="其他日期停牌"),
        pytest.param({"adj_type": "qfq"}, 0, 0, "2.50", id="复权日线"),
        pytest.param({"source": "tdx_local"}, 0, 0, "2.50", id="其他来源日线"),
        pytest.param({"is_suspended": False}, 0, 0, "2.50", id="未停牌"),
        pytest.param({}, 240, 72000, "2.00", id="停牌证据与分钟成交矛盾"),
        pytest.param({}, 239, 71700, "2.00", id="保留单根零量分钟"),
    ],
)
def test_history_skips_zero_volume_day_only_with_owned_suspension(
    isolated_pg: Connection,
    evidence_overrides: dict[str, object] | None,
    nonzero_minutes: int,
    expected_third_volume: int | None,
    expected_ratio: str,
) -> None:
    third_day = PAST_DAYS[2]
    third_rows = _day_rows(third_day, 300, 3600)[:nonzero_minutes]
    third_rows.extend(_day_rows(third_day, 0, 0)[nonzero_minutes:])
    first = dt.datetime.combine(third_day, NOW.timetz())
    third_rows[0]["revision"] = 1
    rows = [
        *third_rows,
        # 旧版、未来版和他人版的正量都不属于该日的本人最高可见分钟。
        _row(first, 800, 9600),
        _row(first, 800, 9600, revision=2, fetched_at=NOW + dt.timedelta(seconds=1)),
        _row(first, 800, 9600, revision=3, licence_id=OTHER_LICENCE),
        _row(NOW, 6, 7200),
    ]
    for day, volume in zip(PAST_DAYS, (100, 200, 300, 400, 500, 600), strict=True):
        if day != third_day:
            rows.extend(_day_rows(day, volume, volume * 12))
    isolated_pg.execute(insert(minute_bars), rows)
    if evidence_overrides is not None:
        # 直接写入仅用于本隔离 schema 的虚构停牌夹具。
        evidence = {
            "code": CODE,
            "trade_date": third_day,
            "adj_type": "none",
            "source": "mairui",
            "source_licence_id": LICENCE_ID,
            "fetched_at": NOW,
            "is_suspended": True,
        }
        isolated_pg.execute(insert(daily_bars), evidence | evidence_overrides)

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    expected = [24000, 48000, 96000, 500 * 240]
    if expected_third_volume is None:
        expected.append(600 * 240)
    else:
        expected.insert(2, expected_third_volume)
    assert history == t_view.History(tuple(map(Decimal, expected)))
    assert view.volume_ratio == expected_ratio
    assert view.gaps == []


@pytest.mark.parametrize("missing_price", [False, True], ids=["正量矛盾", "正量缺价"])
def test_zero_volume_rows_do_not_hide_pending_positive_rows(
    isolated_pg: Connection, missing_price: bool
) -> None:
    pending_day = _day_rows(PAST_DAYS[0], 0, 0)
    first = dt.datetime.combine(PAST_DAYS[0], NOW.timetz())
    pending_day[0] = _row(first, 2, 2400)
    if missing_price:
        pending_day[0]["low"] = None
    else:
        pending_day[1] = _row(first + dt.timedelta(minutes=1), 200, 2400)
    isolated_pg.execute(
        insert(minute_bars),
        [
            *pending_day,
            *(row for day in PAST_DAYS[1:5] for row in _day_rows(day, 0, 0)),
            _row(NOW, 6, 7200),
        ],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert view.volume_ratio is None
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.volume_ratio", GapReason.NO_SOURCE, UNIT_PENDING),
    ]
    assert list(history.volumes) == [None] + [Decimal(0)] * 4


@pytest.mark.parametrize(
    ("complete_days", "expected_message"),
    [(5, "历史分时缺 2026-11-30 共 1 根"), (3, "历史分时不足 5 个交易日")],
)
def test_history_gap_takes_priority_over_zero_volume(
    isolated_pg: Connection, complete_days: int, expected_message: str
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            *_day_rows(PAST_DAYS[0])[:-1],
            *(row for day in PAST_DAYS[1 : complete_days + 1] for row in _day_rows(day, 0, 0)),
            _row(NOW, 6, 7200),
        ],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert view.volume_ratio is None
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.volume_ratio", GapReason.NO_SOURCE, expected_message),
    ]


def test_today_zero_volume_reports_no_trades(isolated_pg: Connection) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [*(row for day in PAST_DAYS[:5] for row in _day_rows(day)), _row(NOW, 0, 0)],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert (view.vwap, view.dev_pct, view.volume_ratio) == (None, None, None)
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.vwap", GapReason.NO_SOURCE, "今日无成交"),
        ("t_view.volume_ratio", GapReason.NO_SOURCE, "今日无成交"),
    ]
    assert t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID) == [
        t_view.Bar(NOW, Decimal(12), Decimal(0), Decimal(0), unit_pending=False),
    ]


@pytest.mark.parametrize("older_day", [False, True], ids=["仅四完整日", "有更早完整日"])
def test_history_reports_day_missing_last_minute(isolated_pg: Connection, older_day: bool) -> None:
    rows = [*_day_rows(PAST_DAYS[0])[:-1], _row(NOW, 200, 2400)]
    for day in PAST_DAYS[1:5]:
        rows.extend(_day_rows(day))
    if older_day:
        rows.extend(_day_rows(PAST_DAYS[5], 200, 2400))
    isolated_pg.execute(insert(minute_bars), rows)

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert view.volume_ratio is None
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.volume_ratio", GapReason.NO_SOURCE, "历史分时缺 2026-11-30 共 1 根"),
    ]
    assert not t_view._HISTORY


def test_history_lists_missing_days_before_pending_units(isolated_pg: Connection) -> None:
    rows = [
        *_day_rows(PAST_DAYS[0])[:-1],
        *_day_rows(PAST_DAYS[1])[:-3],
        *_day_rows(PAST_DAYS[2], 10, 4440),
        *(row for day in PAST_DAYS[3:5] for row in _day_rows(day)),
        _row(NOW, 10, 4440),
    ]
    isolated_pg.execute(insert(minute_bars), rows)

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert view.volume_ratio is None
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.vwap", GapReason.NO_SOURCE, UNIT_PENDING),
        (
            "t_view.volume_ratio",
            GapReason.NO_SOURCE,
            "历史分时缺 2026-11-30 共 1 根、2026-11-27 共 3 根",
        ),
    ]
    assert not t_view._HISTORY


def test_history_skips_open_day_without_rows_and_excludes_closed_day(
    isolated_pg: Connection,
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            *_day_rows(PAST_DAYS[0]),
            # PAST_DAYS[1] 开市但无分钟行。
            *(row for day in PAST_DAYS[2:] for row in _day_rows(day)),
            *_day_rows(CLOSED_DAY, 400, 4800),
            _row(NOW, 200, 2400),
        ],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

    assert view.volume_ratio == "2.00"
    assert view.gaps == []


@pytest.mark.parametrize("off_grid", [dt.time(13, 0), dt.time(14, 59, 30)])
def test_history_rejects_240_rows_with_an_invalid_label(
    isolated_pg: Connection, off_grid: dt.time
) -> None:
    day = PAST_DAYS[0]
    isolated_pg.execute(
        insert(minute_bars),
        [*_day_rows(day)[:-1], _row(dt.datetime.combine(day, off_grid, t_view.BEIJING), 100, 1200)],
    )

    assert t_view.history_volumes(
        isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID
    ) == t_view.History((None,), ((day, 1),))


@pytest.mark.parametrize("missing", ["volume", "amount"])
def test_history_rejects_null_in_latest_revision(isolated_pg: Connection, missing: str) -> None:
    day = PAST_DAYS[0]
    ts = dt.datetime.combine(day, dt.time(15), t_view.BEIJING)
    isolated_pg.execute(
        insert(minute_bars),
        [*_day_rows(day), _row(ts, 100, 1200, revision=1) | {missing: None}],
    )

    assert t_view.history_volumes(
        isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID
    ) == t_view.History((None,), ((day, 1),))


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

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    view = _build(isolated_pg, history)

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


def test_today_ranks_revision_before_row_id(isolated_pg: Connection) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, 100, 1000, price=10) | {"row_id": uuid.UUID(int=2)},
            _row(NOW, 200, 2400, revision=1) | {"row_id": uuid.UUID(int=1)},
        ],
    )

    assert t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID) == [
        t_view.Bar(NOW, Decimal(12), Decimal(200), Decimal(2400))
    ]


@pytest.mark.parametrize("missing", ["close", "volume", "amount"])
def test_today_never_falls_back_from_latest_null(isolated_pg: Connection, missing: str) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [_row(NOW, 200, 2400), _row(NOW, 200, 2400, revision=1) | {missing: None}],
    )

    assert t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID) == []


def test_today_factor_uses_visible_revision_with_null_close(isolated_pg: Connection) -> None:
    later = NOW + dt.timedelta(minutes=1)
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, 2, 2400) | {"close": None},
            _row(later, 200, 2400),
        ],
    )

    assert t_view.today_bars(isolated_pg, CODE, NOW.date(), later, licence=LICENCE_ID) == [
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

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)

    assert _build(isolated_pg, history).volume_ratio == "2.00"
    assert list(history.volumes) == [Decimal(24000)] * 5


def test_history_cache_does_not_leak_later_snapshot(isolated_pg: Connection) -> None:
    later = NOW + dt.timedelta(seconds=1)
    ts = dt.datetime.combine(PAST_DAYS[0], NOW.timetz())
    rows = [row for day in PAST_DAYS[:5] for row in _day_rows(day)]
    isolated_pg.execute(
        insert(minute_bars),
        [*rows, _row(ts, 400, 4800, revision=1, fetched_at=later)],
    )

    after = t_view.history_volumes(isolated_pg, CODE, later.date(), later, licence=LICENCE_ID)
    before = t_view.history_volumes(isolated_pg, CODE, NOW.date(), NOW, licence=LICENCE_ID)
    assert after == t_view.History((Decimal(24300),) + (Decimal(24000),) * 4)
    assert before == t_view.History((Decimal(24000),) * 5)


def test_today_bars_applies_fetch_cutoff_and_keeps_final_flag(
    isolated_pg: Connection,
) -> None:
    later = NOW + dt.timedelta(minutes=1)
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, 200, 2400, is_final=False),
            _row(later, 200, 2400, fetched_at=NOW, is_final=False),
        ],
    )

    bars = t_view.today_bars(isolated_pg, CODE, NOW.date(), later, licence=LICENCE_ID)

    assert bars == [
        t_view.Bar(NOW, Decimal(12), Decimal(200), Decimal(2400), is_final=False)
    ]


def test_unverified_today_unit_fails_closed_on_real_pg(isolated_pg: Connection) -> None:
    isolated_pg.execute(insert(minute_bars), [_row(NOW, 1, 370, price=10, is_final=False)])

    view = _build(isolated_pg, [Decimal(2400)] * 5)

    assert (view.vwap, view.dev_pct, view.volume_ratio) == (None, None, None)
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.vwap", GapReason.NO_SOURCE, UNIT_PENDING),
        ("t_view.volume_ratio", GapReason.NO_SOURCE, UNIT_PENDING),
    ]


def test_intraday_unfinalized_bar_has_no_finality_gap(isolated_pg: Connection) -> None:
    isolated_pg.execute(insert(minute_bars), [_row(NOW, 200, 2400, is_final=False)])

    view = _build(isolated_pg, [Decimal(24000)] * 5)

    assert (view.vwap, view.dev_pct, view.volume_ratio) == ("12.00", "0.0000", "2.00")
    assert view.data_status is DataStatus.FRESH
    assert view.gaps == []


@pytest.mark.parametrize("is_final", [False, True], ids=["未定稿", "已定稿"])
def test_after_close_finality_gap_preserves_values(
    isolated_pg: Connection, is_final: bool
) -> None:
    bar_at = dt.datetime.combine(NOW.date(), dt.time(15), t_view.BEIJING)
    query_at = bar_at + dt.timedelta(minutes=1)
    isolated_pg.execute(insert(minute_bars), [_row(bar_at, 200, 2400, is_final=is_final)])

    view = _build(isolated_pg, [Decimal(100)] * 5, query_at)

    assert (view.vwap, view.dev_pct, view.volume_ratio) == ("12.00", "0.0000", "2.00")
    if is_final:
        assert view.data_status is DataStatus.FRESH
        assert view.gaps == []
    else:
        assert view.data_status is DataStatus.PARTIAL
        assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
            (
                "t_view",
                GapReason.NOT_YET_PUBLISHED,
                "今日分时尚未定稿，数值按盘中数据计算",
            )
        ]


def _grant(
    conn: Connection,
    status: Table,
    licence_id: uuid.UUID,
    owner: uuid.UUID,
    **state: object,
) -> None:
    conn.execute(
        insert(status).values(id=licence_id, user_id=owner, status="active", **state)
    )


def _focus(conn: Connection, monkeypatch: pytest.MonkeyPatch, now: dt.datetime = NOW) -> TView:
    clock = models.MarketClock(trade_date=NOW.date(), session=MarketSession.MORNING)
    row = models.TerminalRow(
        security_code=CODE,
        name="虚构股票",
        security_type=SecurityType.STOCK,
        in_watchlist=False,
        focus=True,
        holding=models.TerminalHolding(
            qty="100",
            sellable_qty="100",
            cost_price="12",
            weight_pct="100",
            pnl=None,
            pnl_pct=None,
            security_type=SecurityType.STOCK,
            estimated=False,
        ),
        quote=None,
        suggestion=None,
        active_reason_count=0,
        max_risk_level=None,
        data_status=DataStatus.UNAVAILABLE,
        data_as_of=None,
    )
    terminal = models.Terminal(
        account_id=None,
        server_time=now,
        trade_date=clock.trade_date,
        session=clock.session,
        stale_threshold_s=60,
        account=None,
        rows=[row],
        truncated=False,
        unread_notifications=0,
        data_status=DataStatus.UNAVAILABLE,
        data_as_of=None,
        gaps=[],
    )
    monkeypatch.setattr(service, "terminal", lambda *_args, **_kwargs: terminal)
    view = service.today(
        conn, OWNER, None, clock, now, interval_s=60, stale_threshold_s=60
    ).focus.items[0].t_view
    assert view is not None
    return view


def test_today_without_active_licence_skips_minute_reads_and_cache(
    isolated_pg: Connection, licence_status: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    _grant(isolated_pg, licence_status, LICENCE_ID, OWNER, expires_on=PAST_DAYS[0])
    isolated_pg.execute(
        insert(minute_bars),
        [*(row for day in PAST_DAYS[:5] for row in _day_rows(day)), _row(NOW, 100, 1200)],
    )
    cache = MagicMock(spec=dict, wraps={})
    monkeypatch.setattr(t_view, "_HISTORY", cache)
    minute_reads = []

    @event.listens_for(isolated_pg, "before_cursor_execute")
    def record_minutes(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        if "minute_bars" in statement.lower():
            minute_reads.append(statement)

    view = _focus(isolated_pg, monkeypatch)

    assert view.data_status is DataStatus.UNAVAILABLE
    assert (view.vwap, view.dev_pct, view.volume_ratio) == (None, None, None)
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view", GapReason.DATA_LICENCE_UNAVAILABLE, "本人证书不可用，不计算做 T 指标"),
    ]
    assert minute_reads == []
    assert cache.mock_calls == []


@pytest.mark.parametrize("excluded", ["他人", "本人过期", "本人已删除"])
def test_today_and_history_use_only_current_owner_licence(
    isolated_pg: Connection,
    licence_status: Table,
    monkeypatch: pytest.MonkeyPatch,
    excluded: str,
) -> None:
    _grant(isolated_pg, licence_status, LICENCE_ID, OWNER)
    if excluded == "他人":
        _grant(isolated_pg, licence_status, OTHER_LICENCE, OTHER_OWNER)
    elif excluded == "本人过期":
        _grant(isolated_pg, licence_status, OTHER_LICENCE, OWNER, expires_on=PAST_DAYS[0])
    else:
        _grant(isolated_pg, licence_status, OTHER_LICENCE, OWNER, deleted_at=NOW)
    isolated_pg.execute(
        insert(minute_bars),
        [
            *(row for day in PAST_DAYS[:5] for row in _day_rows(day)),
            *(
                row | {"source_licence_id": OTHER_LICENCE, "revision": 1}
                for row in _day_rows(PAST_DAYS[0], 200, 2400)
            ),
            _row(NOW, 100, 1200),
            _row(NOW, 300, 9000, price=30, licence_id=OTHER_LICENCE, revision=1),
        ],
    )

    view = _focus(isolated_pg, monkeypatch)

    assert (view.vwap, view.volume_ratio) == ("12.00", "1.00")
    assert view.gaps == []


@pytest.mark.parametrize("is_final", [False, None], ids=["false", "null"])
def test_today_allows_false_while_history_rejects_all_nonfinal(
    isolated_pg: Connection,
    licence_status: Table,
    monkeypatch: pytest.MonkeyPatch,
    is_final: bool | None,
) -> None:
    query_at = NOW + dt.timedelta(minutes=1)
    later = query_at + dt.timedelta(seconds=1)
    historical_ts = dt.datetime.combine(PAST_DAYS[0], dt.time(15), t_view.BEIJING)
    _grant(isolated_pg, licence_status, LICENCE_ID, OWNER)
    isolated_pg.execute(
        insert(minute_bars),
        [
            *(row for day in PAST_DAYS[:5] for row in _day_rows(day)),
            _row(NOW, 100, 1200),
            _row(query_at, 300, 9000, price=30),
            _row(query_at, 300, 9000, price=30, revision=1, is_final=is_final),
            _row(historical_ts, 100, 1200, revision=1, is_final=is_final),
            _row(query_at, 300, 9000, price=30, revision=2, fetched_at=later),
            _row(historical_ts, 100, 1200, revision=2, fetched_at=later),
        ],
    )

    view = _focus(isolated_pg, monkeypatch, query_at)
    expected_as_of = query_at if is_final is False else NOW
    expected_vwap = "25.50" if is_final is False else "12.00"
    assert (view.as_of, view.vwap, view.volume_ratio) == (expected_as_of, expected_vwap, None)
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.volume_ratio", GapReason.NO_SOURCE, "历史分时缺 2026-11-30 共 1 根"),
    ]
    assert not t_view._HISTORY

    view = _focus(isolated_pg, monkeypatch, later)
    assert (view.as_of, view.vwap, view.volume_ratio) == (query_at, "25.50", "2.00")
    assert view.gaps == []


def test_today_switches_licence_with_warm_history_cache(
    isolated_pg: Connection, licence_status: Table, monkeypatch: pytest.MonkeyPatch
) -> None:
    _grant(isolated_pg, licence_status, LICENCE_ID, OWNER)
    isolated_pg.execute(
        insert(minute_bars),
        [*(row for day in PAST_DAYS[:5] for row in _day_rows(day)), _row(NOW, 100, 1200)],
    )
    assert _focus(isolated_pg, monkeypatch).volume_ratio == "1.00"
    assert len(t_view._HISTORY) == 1

    later = NOW + dt.timedelta(seconds=1)
    isolated_pg.execute(
        update(licence_status).where(licence_status.c.id == LICENCE_ID).values(deleted_at=later)
    )
    _grant(isolated_pg, licence_status, OTHER_LICENCE, OWNER)
    isolated_pg.execute(
        insert(minute_bars),
        [
            *(
                row | {"source_licence_id": OTHER_LICENCE, "revision": 1}
                for day in PAST_DAYS[:5]
                for row in _day_rows(day, 200, 2400)
            ),
            _row(NOW, 100, 1200, licence_id=OTHER_LICENCE, revision=1),
        ],
    )

    assert _focus(isolated_pg, monkeypatch, later).volume_ratio == "0.50"
    assert len(t_view._HISTORY) == 2
