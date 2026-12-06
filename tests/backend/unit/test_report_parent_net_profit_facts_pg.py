"""Parent net profit raw values listed in the daily report's fundamental position (0300).

Disposable loopback PostgreSQL migrated by Alembic; fictional users and licences, the fictitious
codes 999991.SH and 999993.SH and made-up amounts. The evidence is recorded through the product
entry ``record_income_receipt`` and read back through the same owned reader as the formal GET.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any

import pytest
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.marketdata import financial_report_receipts as receipts
from app.reports import dimensions
from sqlalchemy import Connection, Engine, select

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

UTC = dt.UTC
MINUTE = dt.timedelta(minutes=1)
STOCK, UNLISTED = "999991.SH", "999993.SH"
OWNER, OTHER, UNLICENSED, WITHDRAWN = (uuid.UUID(int=3000 + n) for n in range(1, 5))
LICENCE, OTHERS_LICENCE, WITHDRAWN_LICENCE = (uuid.UUID(int=3100 + n) for n in range(1, 4))
THIS, LAST = dt.date(2025, 9, 30), dt.date(2024, 9, 30)
DISCLOSED, LAST_DISCLOSED, LATER_DISCLOSED = (
    dt.date(2025, 10, 28),
    dt.date(2024, 10, 29),
    dt.date(2025, 11, 4),
)
THIS_DAY, LAST_DAY, LATER_DAY = dt.date(2025, 10, 29), dt.date(2024, 10, 30), dt.date(2025, 11, 5)
DAY = dt.date(2025, 11, 30)
BEFORE_LATER, AFTER_LATER = (
    dt.datetime(2025, 11, 3, 12, tzinfo=UTC),
    dt.datetime(2025, 11, 30, 12, tzinfo=UTC),
)

def _obtained(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(2), tzinfo=UTC) + 6 * MINUTE


def _times(day: dt.date) -> dict[str, dt.datetime]:
    requested = dt.datetime.combine(day, dt.time(2), tzinfo=UTC)
    return {
        "requested_at": requested,
        "received_at": requested + MINUTE,
        "ingested_at": requested + 6 * MINUTE,
    }


def _response(*rows: tuple[dt.date, dt.date, str]) -> bytes:
    return json.dumps([
        {"jzrq": period.isoformat(), "plrq": announce.isoformat(), "gsmgsyzzdjlr": profit}
        for period, announce, profit in rows
    ]).encode("utf-8")


@pytest.fixture
def world(isolated_pg: Engine) -> Engine:
    with isolated_pg.begin() as conn:
        conn.execute(users.insert().values([
            {"id": uid, "username": f"fictional_{uid.int}", "role": "user", "status": "approved",
             "password_hash": "unused"}
            for uid in (OWNER, OTHER, UNLICENSED, WITHDRAWN)
        ]))
        conn.execute(user_data_licences.insert().values([
            {"id": lid, "user_id": uid, "status": status, "tier": "free", "seal_key_version": 1,
             "ciphertext": b"", "licence_hmac": bytes([lid.int % 256])}
            for lid, uid, status in (
                (LICENCE, OWNER, "active"), (OTHERS_LICENCE, OTHER, "active"),
                (WITHDRAWN_LICENCE, WITHDRAWN, "invalid"),
            )
        ]))
        conn.execute(securities.insert().values([
            {"code": STOCK, "type": "stock", "name": "fictional stock", "exchange": "SH",
             "listing_status": "listed", "master_as_of": AFTER_LATER},
            # Without a listing status the public identity cannot be established.
            {"code": UNLISTED, "type": "stock", "name": "fictional unlisted", "exchange": "SH",
             "listing_status": None, "master_as_of": AFTER_LATER},
        ]))
        day = dt.date(2024, 9, 1)
        rows = []
        while day <= DAY:
            rows.append({"date": day, "is_open": day.weekday() < 5})
            day += dt.timedelta(days=1)
        conn.execute(trading_calendar.insert().values(rows))
        # Last year's report was obtained in 2024; this year's arrived with a later response.
        receipts.record_income_receipt(
            conn, licence_id=LICENCE, code=STOCK,
            body=_response((LAST, LAST_DISCLOSED, "80")), **_times(LAST_DAY),
        )
        receipts.record_income_receipt(
            conn, licence_id=LICENCE, code=STOCK,
            body=_response((THIS, DISCLOSED, "100"), (LAST, LAST_DISCLOSED, "80")),
            **_times(THIS_DAY),
        )
    return isolated_pg


def _fundamental(groups: list[dict[str, Any]]) -> dict[str, Any]:
    return next(group for group in groups if group["dimension"] == "fundamental")


def _profits(group: dict[str, Any]) -> list[str]:
    return [fact["text"] for fact in group["facts"] if ":financials:" in "".join(fact["evidence_ids"])]


def _report(
    conn: Connection, owner: uuid.UUID, now: dt.datetime, code: str = STOCK
) -> tuple[uuid.UUID, list[dict[str, Any]], list[dict[str, Any]]]:
    return dimensions.build(conn, owner, None, code, DAY, now)


def test_the_two_latest_periods_are_listed_as_raw_values(
    isolated_pg: Engine, world: Engine
) -> None:
    with isolated_pg.begin() as conn:
        _, groups, evidence = _report(conn, OWNER, AFTER_LATER)
    fundamental = _fundamental(groups)
    [this, last] = _profits(fundamental)
    assert this == (
        "归母净利润（年初至报告期末累计）：三季报 2025-09-30 = 100 元；"
        "公告 2025-10-28，可用 2025-10-29T02:06:00+00:00；集合截点 2025-11-30T12:00:00+00:00"
    )
    assert last == (
        "归母净利润（年初至报告期末累计）：三季报 2024-09-30 = 80 元；"
        "公告 2024-10-29，可用 2024-10-30T02:06:00+00:00；集合截点 2025-11-30T12:00:00+00:00"
    )
    assert [item for item in evidence if item["key"].startswith("financials.")] == [
        {
            "id": "999991.SH:financials:2025-09-30",
            "key": "financials.2025-09-30.net_profit",
            "value": "100",
            "unit": "yuan",
            "provider": "mairui",
            "endpoint": None,
            "data_as_of": "2025-10-29T02:06:00Z",
            "fetched_at": "2025-10-29T02:01:00Z",
            "epistemic_type": "fact",
        },
        {
            "id": "999991.SH:financials:2024-09-30",
            "key": "financials.2024-09-30.net_profit",
            "value": "80",
            "unit": "yuan",
            "provider": "mairui",
            "endpoint": None,
            "data_as_of": "2024-10-30T02:06:00Z",
            "fetched_at": "2024-10-30T02:01:00Z",
            "epistemic_type": "fact",
        },
    ]
    # The year-on-year feature keeps its own missing-evidence gap; nothing is compared.
    yoy = next(gap for gap in fundamental["gaps"] if gap["key"] == "f.np_yoy_latest")
    assert (yoy["reason"], yoy["message"]) == ("no_source", "六维事实缺口：source_unavailable")
    assert not any("同比" in fact["text"] for fact in fundamental["facts"])
    assert (fundamental["data_status"], fundamental["data_as_of"]) == (
        "partial", "2025-10-29T02:06:00Z",
    )
    # The other dimensions are not touched by the listing.
    technical = next(group for group in groups if group["dimension"] == "technical")
    assert technical["facts"] == [] and technical["data_status"] == "unavailable"


def test_the_cutoff_decides_which_values_are_listed(isolated_pg: Engine, world: Engine) -> None:
    with isolated_pg.begin() as conn:
        between = dt.datetime(2025, 6, 1, 12, tzinfo=UTC)
        early = dt.datetime(2024, 10, 1, 12, tzinfo=UTC)
        _, middle, _ = _report(conn, OWNER, between)
        _, none, _ = _report(conn, OWNER, early)
    [last] = _profits(_fundamental(middle))
    assert last.startswith("归母净利润（年初至报告期末累计）：三季报 2024-09-30 = 80 元；")
    assert "集合截点 2025-06-01T12:00:00+00:00" in last
    fundamental = _fundamental(none)
    assert _profits(fundamental) == []
    assert fundamental["data_status"] == "unavailable" and fundamental["data_as_of"] is None


def test_only_the_owner_s_rows_are_listed(isolated_pg: Engine, world: Engine) -> None:
    with isolated_pg.begin() as conn:
        reports = {
            who: _fundamental(_report(conn, who, AFTER_LATER)[1])
            for who in (OTHER, UNLICENSED, WITHDRAWN)
        }
    for who, fundamental in reports.items():
        assert _profits(fundamental) == [], who
        assert [gap for gap in fundamental["gaps"] if gap["key"] == dimensions.PROFIT_KEY] == []


def test_a_period_without_a_number_is_not_listed(isolated_pg: Engine, world: Engine) -> None:
    with isolated_pg.begin() as conn:
        receipts.record_income_receipt(
            conn, licence_id=OTHERS_LICENCE, code=STOCK,
            body=_response((THIS, DISCLOSED, "-"), (LAST, LAST_DISCLOSED, "70")),
            **_times(THIS_DAY),
        )
        _, groups, _ = _report(conn, OTHER, AFTER_LATER)
    # The vendor sent no amount for this year: only last year's raw value is listed.
    assert len(_profits(_fundamental(groups))) == 1
    assert _profits(_fundamental(groups))[0].startswith(
        "归母净利润（年初至报告期末累计）：三季报 2024-09-30 = 70 元；"
    )


def test_inputs_without_an_owner_list_nothing(isolated_pg: Engine, world: Engine) -> None:
    # Callers that assemble the inputs themselves (no owner bound) get no listing and no gap.
    data = {
        "code": STOCK, "day": DAY, "cutoff": AFTER_LATER, "registry": {}, "scalars": [],
        "frame": {"features": {}, "series": {"f.close_qfq": []}, "visible_dates": []},
        "raw": {},
    }
    with isolated_pg.connect() as conn:
        fundamental, evidence, _ = dimensions.collect(conn, data, "fundamental")
    assert _profits(fundamental) == []
    assert [gap for gap in fundamental["gaps"] if gap["key"] == dimensions.PROFIT_KEY] == []
    assert [item for item in evidence if item["provider"] == "mairui"] == []


def test_an_earlier_report_keeps_the_version_it_could_see(
    isolated_pg: Engine, world: Engine
) -> None:
    with isolated_pg.begin() as conn:
        first, _, _ = _report(conn, OWNER, BEFORE_LATER)
        receipts.record_income_receipt(
            conn, licence_id=LICENCE, code=STOCK,
            body=_response((THIS, LATER_DISCLOSED, "101")), **_times(LATER_DAY),
        )
        second, _, evidence = _report(conn, OWNER, AFTER_LATER)
        stored = conn.execute(
            select(data_snapshots.c["items"])
            .where(data_snapshots.c.id.in_([first, second]))
            .order_by(data_snapshots.c.created_at)
        ).scalars().all()
    assert first != second
    earlier = _profits(_fundamental(stored[0]["dimensions"]))
    later = _profits(_fundamental(stored[1]["dimensions"]))
    # The later report names the correction with its own disclosure and availability.
    assert [text for text in later if "2025-09-30" in text] == [
        "归母净利润（年初至报告期末累计）：三季报 2025-09-30 = 101 元；"
        "公告 2025-11-04，可用 2025-11-05T02:06:00+00:00；集合截点 2025-11-30T12:00:00+00:00"
    ]
    # The report frozen before the correction still names the version and the time it saw.
    assert [text for text in earlier if "2025-09-30" in text] == [
        "归母净利润（年初至报告期末累计）：三季报 2025-09-30 = 100 元；"
        "公告 2025-10-28，可用 2025-10-29T02:06:00+00:00；集合截点 2025-11-03T12:00:00+00:00"
    ]
    # Last year's value reads the same apart from the cutoff each report was built at.
    assert [text.split("；集合截点")[0] for text in later if "2024-09-30" in text] == [
        text.split("；集合截点")[0] for text in earlier if "2024-09-30" in text
    ]
    assert [item["value"] for item in evidence if item["key"] == "financials.2025-09-30.net_profit"] == [
        "101"
    ]


def test_a_listing_failure_leaves_the_dimension_untouched(
    isolated_pg: Engine, world: Engine
) -> None:
    with isolated_pg.begin() as conn:
        _, groups, _ = _report(conn, OWNER, AFTER_LATER, code=UNLISTED)
    fundamental = _fundamental(groups)
    assert _profits(fundamental) == []
    assert [gap for gap in fundamental["gaps"] if gap["key"] == dimensions.PROFIT_KEY] == [
        {"key": dimensions.PROFIT_KEY, "reason": "upstream_error", "message": "六维事实缺口：financial_versions_unreadable"}
    ]
    # The six fundamental features are still reported on their own.
    assert {ref["feature_key"] for ref in fundamental["feature_refs"]} == set(dimensions.GROUPS["fundamental"])
    assert len(fundamental["gaps"]) == len(dimensions.GROUPS["fundamental"]) + 1
