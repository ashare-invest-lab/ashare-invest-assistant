"""Synthetic PostgreSQL, normal report generation and the authenticated archived GET."""

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from app.aggregates.market_limits import close_limit_counts
from app.cli.market_rule_seed import SOURCE
from app.config import Settings
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    daily_bars,
    master_snapshots,
    minute_bars,
    quotes_snapshot,
    securities,
    security_listing_status_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.db.tables.realtime import daily_reports
from app.db.tables.research import watchlist_items
from app.reports import service
from sqlalchemy import delete, insert, select, update

from tests.backend.unit.test_close_limit_1418_pg import seed_rule
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner
from tests.backend.unit.test_index_bars import db as index_db  # noqa: F401
from tests.backend.unit.test_report_f50 import report

# Cent-equality and the 15/20 threshold cases originate in #649 (Codex ai.5).
COUNT, UP, DOWN = "f.limit_up_count_20d", "f.is_limit_up_close", "f.is_limit_down_close"
CODE = "999991.SH"
DAY = dt.date(2027, 1, 29)
DAYS = [DAY - dt.timedelta(days=n) for n in reversed(range(45))]
OPENS = [day for day in DAYS if day.weekday() < 5]
BJ = ZoneInfo("Asia/Shanghai")
SETTINGS = Settings(app_env="test", database_url=None, redis_url=None, _env_file=None)


def at(day, hour=17, minute=20):
    return dt.datetime.combine(day, dt.time(hour, minute), BJ)


def seed(conn, *, rule_at=None, day=DAY, dates=DAYS, opens=OPENS):
    owner, licence = seed_owner(conn)
    listed = dt.date(2026, 1, 5)
    stamp = at(listed)
    conn.execute(
        update(user_data_licences)
        .where(user_data_licences.c.id == licence)
        .values(created_at=stamp, status_changed_at=stamp)
    )
    conn.execute(
        insert(securities).values(
            code=CODE,
            type="stock",
            name="虚构证券",
            exchange="SH",
            board="main",
            listing_status="listed",
            list_date=listed,
            list_date_basis="listing",
            master_source="exchange",
            master_as_of=stamp,
            field_sources={"list_date": "exchange"},
        )
    )
    sid = conn.scalar(
        insert(master_snapshots)
        .values(
            source="sse_list",
            url="fixture",
            trade_date=listed,
            fetched_at=stamp,
            sha256="a" * 64,
            parse_status="ok",
        )
        .returning(master_snapshots.c.id)
    )
    period = {
        "code": CODE,
        "valid_from": listed,
        "recorded_at": stamp,
        "snapshot_id": sid,
    }
    conn.execute(
        insert(security_listing_status_history).values(
            **period,
            listing_status="listed",
            reason="exchange_list",
        )
    )
    conn.execute(insert(security_risk_flag_history).values(**period, risk_flag=None))
    conn.execute(insert(watchlist_items).values(user_id=owner, security_code=CODE))
    seed_rule(conn, Path(__file__).resolve().parents[3], SOURCE, rule_at or at(dates[0]))
    conn.execute(
        insert(trading_calendar),
        [
            {
                "date": d,
                "is_open": d in opens,
                "source": "reference",
                "fetched_at": stamp,
                "first_seen_at": stamp,
            }
            for d in dates
        ],
    )
    conn.execute(
        insert(daily_bars),
        [
            {
                "code": CODE,
                "trade_date": d,
                "adj_type": "none",
                "source": "mairui",
                "source_licence_id": licence,
                "fetched_at": at(d),
                "open": 10,
                "low": 9,
                "high": 11,
                "close": 11 if d == day else Decimal("10.99"),
                "pre_close": 10,
                "volume": 100,
                "amount": 1000,
                "is_suspended": False,
            }
            for d in opens
        ],
    )
    return owner, licence


def facts(body):
    return {
        e["key"]: e["value"] for e in body["evidence"] if e["key"] in (COUNT, UP, DOWN)
    }


def test_report_reads_proved_close_limits(index_db):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        owner, _ = seed(conn)
        service.build(conn, owner, DAY, at(DAY, 18))
    body = report(engine, owner, SETTINGS, DAY)
    assert facts(body) == {COUNT: "1", UP: "True", DOWN: "False"}


@pytest.mark.parametrize(
    "intraday", [quotes_snapshot, minute_bars], ids=["quote", "minute"]
)
def test_unconfirmed_zero_volume_is_not_a_suspension(index_db, intraday):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        owner, licence = seed(conn)
        conn.execute(
            update(daily_bars)
            .where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date == DAY,
            )
            .values(is_suspended=False, volume=0)
        )
        conn.execute(
            insert(intraday).values(
                code=CODE,
                ts=at(DAY, 14, 30),
                fetched_at=at(DAY, 14, 31),
                source="mairui",
                source_licence_id=licence,
                volume=100,
                **(
                    {"is_final": True, "open": 10, "high": 10, "low": 10, "close": 10}
                    if intraday is minute_bars
                    else {}
                ),
            )
        )
        stock = dict(
            conn.execute(select(securities).where(securities.c.code == CODE))
            .mappings()
            .one()
        )
        bar = dict(
            conn.execute(
                select(daily_bars).where(
                    daily_bars.c.code == CODE,
                    daily_bars.c.trade_date == DAY,
                )
            )
            .mappings()
            .one()
        )
        market = close_limit_counts(
            conn, [stock], {CODE: bar}, DAY, at(DAY, 17, 30), licence=licence
        )
        assert (market.eligible, market.verified, market.complete_counts()) == (
            1,
            1,
            (0, 0),
        )
        service.build(conn, owner, DAY, at(DAY, 18))
    body = report(engine, owner, SETTINGS, DAY)
    assert facts(body) == {COUNT: None, UP: None, DOWN: None}
    gaps = [g for g in body["gaps"] if g["key"].endswith(COUNT)]
    assert any("冲突" in g["message"] for g in gaps)


def generate(engine, owner):
    with engine.begin() as conn:
        service.build(conn, owner, DAY, at(DAY, 18))
    return report(engine, owner, SETTINGS, DAY)


def change_bars(engine, days, **values):
    with engine.begin() as conn:
        conn.execute(
            update(daily_bars)
            .where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date.in_(days),
            )
            .values(**values)
        )


def test_threshold_cent_equality_and_old_archive(index_db):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        owner, _ = seed(conn)
        original_id = service.build(conn, owner, DAY, at(DAY, 18))
        original = conn.scalar(
            select(daily_reports.c.body).where(daily_reports.c.id == original_id)
        )
    first = report(engine, owner, SETTINGS, DAY)
    change_bars(engine, [DAY], close=9)
    assert report(engine, owner, SETTINGS, DAY) == first
    assert facts(generate(engine, owner)) == {COUNT: "0", UP: "False", DOWN: "True"}
    change_bars(engine, [DAY], close=Decimal("9.01"))
    assert facts(generate(engine, owner)) == {COUNT: "0", UP: "False", DOWN: "False"}
    change_bars(engine, [OPENS[-20]], close=11)
    change_bars(engine, OPENS[-5:], close=None, is_suspended=True, volume=0)
    assert facts(generate(engine, owner)) == {COUNT: "1", UP: None, DOWN: None}
    change_bars(engine, [OPENS[-6]], close=None, is_suspended=True, volume=0)
    assert facts(generate(engine, owner)) == {COUNT: None, UP: None, DOWN: None}
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(daily_reports.c.body).where(daily_reports.c.id == original_id)
            )
            == original
        )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("other_licence", (None, None, None)),
        ("late", (None, None, None)),
        ("early", (None, None, None)),
        ("unlimited_ipo", (None, None, None)),
        ("outside_limits", (None, None, None)),
        ("late_rule", (None, None, None)),
        ("unverified_calendar", (None, None, None)),
        ("history_calendar_unknown", (None, "True", "False")),
        ("history_bar_late", (None, "True", "False")),
        ("late_listing_history", (None, None, None)),
        ("missing_reference", (None, "True", "False")),
        ("later_master", (None, "True", "False")),
        ("late_risk_history", (None, "True", "False")),
    ],
)
def test_evidence_boundaries(index_db, case, expected):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        owner, _ = seed(conn, rule_at=at(DAY, 17, 31) if case == "late_rule" else None)
        bar = update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == DAY
        )
        if case == "other_licence":
            _, other = seed_owner(conn)
            conn.execute(bar.values(source_licence_id=other))
        elif case == "late":
            conn.execute(bar.values(fetched_at=at(DAY, 17, 31)))
        elif case == "early":
            conn.execute(bar.values(fetched_at=at(DAY, 17, 9)))
        elif case == "unlimited_ipo":
            conn.execute(
                update(securities)
                .where(securities.c.code == CODE)
                .values(list_date=DAY)
            )
        elif case == "outside_limits":
            conn.execute(bar.values(close=Decimal("11.01"), high=Decimal("11.01")))
        elif case in {"unverified_calendar", "history_calendar_unknown"}:
            day = DAY if case == "unverified_calendar" else OPENS[-18]
            conn.execute(
                update(trading_calendar)
                .where(trading_calendar.c.date == day)
                .values(first_seen_at=at(DAY, 17, 31))
            )
        elif case == "history_bar_late":
            conn.execute(
                update(daily_bars)
                .where(daily_bars.c.trade_date == OPENS[-20])
                .values(fetched_at=at(DAY, 17, 31))
            )
        elif case == "late_listing_history":
            conn.execute(
                update(security_listing_status_history).values(
                    recorded_at=at(DAY, 17, 31)
                )
            )
        elif case == "missing_reference":
            conn.execute(
                update(daily_bars)
                .where(daily_bars.c.trade_date == OPENS[-20])
                .values(pre_close=None)
            )
        elif case == "later_master":
            conn.execute(
                update(securities)
                .where(securities.c.code == CODE)
                .values(master_as_of=at(DAY, 9))
            )
        elif case == "late_risk_history":
            # A new risk period covers D; the historical period's evidence is late.
            risk = security_risk_flag_history
            conn.execute(
                update(risk).values(valid_until=DAY, recorded_at=at(DAY, 17, 31))
            )
            sid = conn.scalar(select(master_snapshots.c.id))
            conn.execute(
                insert(risk).values(
                    code=CODE,
                    valid_from=DAY,
                    recorded_at=at(DAY, 9),
                    snapshot_id=sid,
                    risk_flag=None,
                )
            )
    assert facts(generate(engine, owner)) == dict(
        zip((COUNT, UP, DOWN), expected, strict=True)
    )


def test_suspended_day_only_conflicts_with_an_owned_visible_trade(index_db):  # noqa: F811
    engine, _ = index_db
    with engine.begin() as conn:
        owner, licence = seed(conn)
        _, other = seed_owner(conn)
        conn.execute(
            update(daily_bars)
            .where(daily_bars.c.trade_date == DAY)
            .values(is_suspended=True, volume=0, close=None)
        )
        tick = {
            "code": CODE,
            "source": "mairui",
            "volume": 100,
            "ts": at(DAY, 14, 30),
            "fetched_at": at(DAY, 14, 31),
        }
        # At the cutoff the latest owned observation is corrected to zero.
        conn.execute(insert(quotes_snapshot).values(**tick, source_licence_id=other))
        conn.execute(insert(quotes_snapshot).values(**tick, source_licence_id=licence))
        conn.execute(
            insert(quotes_snapshot).values(
                **{**tick, "volume": 0},
                source_licence_id=licence,
                revision=1,
            )
        )
        conn.execute(
            insert(quotes_snapshot).values(
                **{**tick, "fetched_at": at(DAY, 17, 31)},
                source_licence_id=licence,
                revision=2,
            )
        )
    assert facts(generate(engine, owner)) == {COUNT: "0", UP: None, DOWN: None}
    # A distinct, visible owned trade contradicts the suspension.
    with engine.begin() as conn:
        conn.execute(
            insert(quotes_snapshot).values(
                **{**tick, "ts": at(DAY, 14, 32), "fetched_at": at(DAY, 14, 33)},
                source_licence_id=licence,
            )
        )
    assert facts(generate(engine, owner)) == {COUNT: None, UP: None, DOWN: None}

@pytest.mark.parametrize(
    "case, expected",
    [
        ("legacy", ("1", "True", "False")),
        ("same_value_refresh", ("1", "True", "False")),
        ("late_revision", (None, "True", "False")),
        ("legacy_differs", (None, "True", "False")),
        ("missing_closed_row", (None, "True", "False")),
        ("missing_today", (None, None, None)),
        ("daily_bar_missing", (None, None, None)),
        ("master_after_history", (None, "True", "False")),
    ],
)
def test_audited_report_calendar(index_db, case, expected):  # noqa: F811
    engine, _ = index_db
    day = dt.date(2026, 12, 4)
    dates = [day - dt.timedelta(days=n) for n in reversed(range(93))]
    ref = Path(__file__).resolve().parents[3] / "config/trading_calendar.json"
    reference = set(json.loads(ref.read_text())["open_days"])
    opens = [d for d in dates if d.isoformat() in reference]
    assert len(opens) == 61
    history = opens[-15]
    with engine.begin() as conn:
        owner, _ = seed(conn, rule_at=at(day, 9), day=day, dates=dates, opens=opens)
        legacy = update(trading_calendar).values(source=None, first_seen_at=None, fetched_at=None)
        conn.execute(legacy)
        if case == "same_value_refresh":
            conn.execute(update(trading_calendar).values(
                source="reference", first_seen_at=at(day, 9), fetched_at=at(day, 18),
            ))
        elif case == "late_revision":
            conn.execute(update(trading_calendar).where(trading_calendar.c.date == history).values(
                source="reference", first_seen_at=at(day, 18), fetched_at=at(day, 18),
            ))
        elif case == "legacy_differs":
            conn.execute(legacy.where(trading_calendar.c.date == history).values(is_open=False))
        elif case == "missing_closed_row":
            closed = next(d for d in dates if history < d < day and d not in opens)
            conn.execute(delete(trading_calendar).where(trading_calendar.c.date == closed))
        elif case == "missing_today":
            conn.execute(delete(trading_calendar).where(trading_calendar.c.date == day))
        elif case == "daily_bar_missing":
            conn.execute(delete(daily_bars).where(daily_bars.c.trade_date == day))
        elif case == "master_after_history":
            conn.execute(update(securities).where(securities.c.code == CODE).values(
                master_as_of=at(day, 9),
            ))
        service.build(conn, owner, day, at(day, 18))
    body = report(engine, owner, SETTINGS, day)
    assert facts(body) == dict(zip((COUNT, UP, DOWN), expected, strict=True))
    if case == "daily_bar_missing":
        assert any("收盘日线" in g["message"] for g in body["gaps"] if g["key"].endswith(UP))
