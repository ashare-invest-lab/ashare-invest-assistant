"""The same-licence supply up to the owner's daily report, through the formal path only.

Registration through the supply entry, the owned daily snapshot the report is built from, the
report itself and the owner's own read of it. Disposable loopback PostgreSQL, fictional users and
licences, the fictitious code 999991.SH and made-up prices; nothing is fetched. The report side is
#704's code on main: where it is not in the tree this file is skipped, not passed.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from hashlib import sha256
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, insert, select, update

from app.db.tables.horizon import horizon_input_versions as versions
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import daily_reports
from app.db.tables.research import watchlist_items
from app.features import horizon_adjust_factors as af
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars, upsert_mairui_hfq_bar
from app.marketdata.daily_finality import final_at

import tests.backend.unit.test_jnfh_supply_pg as supply_tests  # noqa: E402
from tests.backend.unit.test_jnfh_supply_pg import (  # noqa: E402
    AUDIT,
    CODE,
    D10,
    D11,
    D12,
    D15,
    D16,
    DAYS,
    LICENCE,
    OTHER_USER,
    TV,
    USER,
    counts,
)
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: E402,F401

pytest.importorskip("app.reports.adjustments", reason="#704's report side is not in this tree")

from app.api.v1 import daily_reports as report_api  # noqa: E402
from app.auth.deps import current_auth, get_engine  # noqa: E402
from app.common.errors import install_exception_handlers  # noqa: E402
from app.ingest.adjusted_jnfh_supply import register_jnfh_supply  # noqa: E402
from app.marketdata import daily_snapshot as owned  # noqa: E402
from app.reports import adjustments, dimensions, service  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

T = D16
# 17:15 and 17:20 Beijing on the report day: after its final bars and before its 17:30 cutoff.
PACKAGE_AT = dt.datetime(2026, 6, 16, 9, 15, tzinfo=dt.UTC)
SUPPLY_AT = dt.datetime(2026, 6, 16, 9, 20, tzinfo=dt.UTC)
# Twenty-eight open days ending on the report day; the two events fall in its last week.
LONG = tuple(d for d in (T - dt.timedelta(days=n) for n in range(56, -1, -1)) if d.weekday() < 5)[-28:]
FACTOR = {d: Decimal(1) if d < D12 else Decimal(2) if d < D15 else Decimal(4) for d in LONG}
CLOSE = {d: Decimal(40) + Decimal(i) / 2 for i, d in enumerate(LONG)}
# The shared world writes the week of the report day with these prices.
CLOSE.update({D10: Decimal(40), D11: Decimal(40), D12: Decimal(22), D15: Decimal(11), T: Decimal(12)})


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def adjusted(day: dt.date, price: Decimal) -> Decimal:
    """A price of that day scaled to the report day, as the frozen factors say."""
    return price * FACTOR[day] / FACTOR[T]


def wilder_rsi14(closes: list[Decimal]) -> Decimal:
    """RSI14 by Wilder's smoothing, worked out here and not by the product's pipeline."""
    gains, losses, average_gain, average_loss = [], [], Decimal(0), Decimal(0)
    for previous, current in zip(closes, closes[1:], strict=False):
        change = current - previous
        gain, loss = max(change, Decimal(0)), max(-change, Decimal(0))
        if len(gains) < 14:
            gains.append(gain)
            losses.append(loss)
            if len(gains) == 14:
                average_gain, average_loss = sum(gains) / 14, sum(losses) / 14
            continue
        average_gain, average_loss = (average_gain * 13 + gain) / 14, (average_loss * 13 + loss) / 14
    if not average_loss:
        return Decimal(100)
    return (Decimal(100) - Decimal(100) / (1 + average_gain / average_loss)).quantize(Decimal("0.01"))


def listing(conn, sessions: tuple[dt.date, ...]) -> None:
    """A listed stock on the owner's list, with a calendar around the sessions.

    The shared world already holds the week of the report day; the days before it and the three
    after it are added here.
    """
    conn.execute(update(securities).where(securities.c.code == CODE).values(board="main"))
    conn.execute(insert(watchlist_items).values(
        user_id=USER, security_code=CODE,
        added_at=dt.datetime.combine(sessions[0], dt.time(0), dt.UTC) - dt.timedelta(days=10)))
    day = sessions[0] - dt.timedelta(days=1)
    while day <= T + dt.timedelta(days=3):
        if day < D10 or day > T:
            conn.execute(insert(trading_calendar).values(date=day, is_open=day in sessions))
        day += dt.timedelta(days=1)


def long_world(conn) -> UUID:
    """The shared five-day world with its package read at 17:15 Beijing, and 23 earlier sessions."""
    monkey = pytest.MonkeyPatch()
    monkey.setattr(supply_tests, "FETCHED", PACKAGE_AT)
    try:
        raw_id = supply_tests.world(conn)
    finally:
        monkey.undo()
    listing(conn, LONG)
    for day in LONG[:-len(DAYS)]:
        price, adjusted = CLOSE[day], CLOSE[day] * FACTOR[day]
        upsert_daily_bars(conn, DailyBarsResult((DailyBar(
            code=CODE, trade_date=day, adj_type="none", open=price, high=price + 1, low=price - 1,
            close=price, pre_close=None, volume=Decimal(100), amount=price * 100,
            is_suspended=False),)), source="mairui", licence_id=LICENCE, fetched_at=final_at(day))
        upsert_mairui_hfq_bar(conn, DailyBar(
            code=CODE, trade_date=day, adj_type="hfq", open=adjusted, high=adjusted, low=adjusted,
            close=adjusted, pre_close=adjusted, volume=Decimal(100), amount=adjusted * 100,
            is_suspended=False), licence=LICENCE, seen=final_at(day))
    return raw_id


def supply(conn, seen: dt.datetime = SUPPLY_AT):
    return register_jnfh_supply(conn, user_id=USER, licence_id=LICENCE, code=CODE, seen=seen,
                                transform_version=TV, algo_audit=AUDIT, integrity_audit=AUDIT)


def build(conn) -> tuple[UUID, UUID, dict[str, Any]]:
    """The report day's own snapshot, its report and what the report reads for this stock."""
    now = conn.scalar(select(func.clock_timestamp())) + dt.timedelta(seconds=1)
    ident, issues = owned.build_owned_snapshot(conn, USER, T, now=now)
    assert ident is not None and not issues, issues
    report = service.build(conn, USER, T, now)
    return ident, report, dimensions.load_inputs(conn, USER, CODE, T, now, {})


def own_get(engine, user: UUID = USER) -> tuple[int, dict[str, Any]]:
    app = FastAPI()
    app.include_router(report_api.router)
    install_exception_handlers(app)
    app.dependency_overrides.update(
        {current_auth: lambda: SimpleNamespace(user_id=user), get_engine: lambda: engine})
    with TestClient(app) as client:
        response = client.get(f"/daily-reports/{T}")
    assert response.status_code == (200 if user == USER else 404), response.status_code
    return response.status_code, response.json()


def evidence(report: dict[str, Any]) -> dict[str, Any]:
    return {row["key"]: row["value"] for row in report["evidence"]}


def archives(conn) -> dict[str, str]:
    return {str(r.id): digest(dict(r)) for r in conn.execute(
        select(daily_reports).where(daily_reports.c.user_id == USER)).mappings()}


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: SUPPLY_AT)


def test_owner_report_after_the_supply(isolated_pg, clock):  # noqa: F811
    monkey = pytest.MonkeyPatch()
    monkey.setattr(supply_tests, "FETCHED", PACKAGE_AT)
    with isolated_pg.begin() as conn:
        raw_id = supply_tests.world(conn)
        listing(conn, DAYS)
        assert counts(conn) == {}
        result = supply(conn)
        assert result.package_receipt_id == raw_id and result.trade_dates == DAYS
        # Every registered version carries the receipt of its material. An event carries the
        # verified package's origin receipt; a bar carries the digest of its own row.
        receipts = {kind: set() for kind in ("ex_rights", "daily_bar", "adjust_factor")}
        for kind, payload in conn.execute(select(versions.c.kind, versions.c.payload)):
            receipts[kind].add(payload.get("persisted_receipt"))
        assert receipts["ex_rights"] == {str(raw_id)}
        assert all(isinstance(value, str) and value.strip()
                   for values in receipts.values() for value in values)
    monkey.undo()
    with isolated_pg.begin() as conn:
        _ident, _report, loaded = build(conn)
        proof = loaded["raw"]["report_adjustment"]
        assert proof["version_id"] == str(result.factor_version_id)
        assert set(proof["dependency_ids"]) == {
            *map(str, result.ex_rights_version_ids), *map(str, result.daily_bar_version_ids)}
        assert not loaded["frame_error"] and len(loaded["raw"]["bars"]) == 5
        assert all(bar["is_final"] for bar in loaded["raw"]["bars"])
        # Five sessions are too few for RSI14; the report day's prices are there.
        features = loaded["frame"]["features"]
        assert (features["f.high_qfq"], features["f.low_qfq"], features["f.close_qfq"],
                features["f.rsi14"]) == (12, 12, 12, None)
        assert [Decimal(value) for value in loaded["frame"]["series"]["f.close_qfq"]] == [
            adjusted(day, price) for day, price in zip(
                DAYS, (Decimal(40), Decimal(40), Decimal(22), Decimal(11), Decimal(12)), strict=True)]
    status, body = own_get(isolated_pg)
    assert status == 200 and CODE in {stock["security_code"] for stock in body["stocks"]}
    values = evidence(body)
    assert [Decimal(str(values[key])) for key in ("f.high_qfq", "f.low_qfq", "f.close_qfq")] == [12, 12, 12]
    assert values["f.rsi14"] is None
    assert str(LICENCE) not in json.dumps(body)
    # Somebody else has neither the report nor the owner's frozen material.
    assert own_get(isolated_pg, OTHER_USER)[0] == 404
    with isolated_pg.connect() as conn:
        now = conn.scalar(select(func.clock_timestamp()))
        assert adjustments.frozen_factors(conn, OTHER_USER, CODE, T, now, loaded["raw"]) == []
        assert "report_adjustment" not in dimensions.load_inputs(conn, OTHER_USER, CODE, T, now, {})["raw"]


def test_long_window_rsi_and_replay(isolated_pg, clock):  # noqa: F811
    with isolated_pg.begin() as conn:
        raw_id = long_world(conn)
        result = supply(conn)
        assert len(result.trade_dates) == 28
    with isolated_pg.begin() as conn:
        _ident, _report, loaded = build(conn)
        raw = loaded["raw"]
        assert raw["report_adjustment"]["version_id"] == str(result.factor_version_id)
        assert len(raw["bars"]) == 28 and not loaded["frame_error"]
        # The whole window, scaled to the report day by the frozen factors, and an RSI14 that
        # matches the one worked out here from those prices.
        series = [Decimal(value) for value in loaded["frame"]["series"]["f.close_qfq"]]
        assert series == [adjusted(day, CLOSE[day]) for day in LONG]
        rsi = Decimal(str(loaded["frame"]["features"]["f.rsi14"]))
        assert rsi == wilder_rsi14([adjusted(day, CLOSE[day]) for day in LONG])
        assert Decimal("50") < rsi < Decimal("70")
        features = loaded["frame"]["features"]
        assert (features["f.high_qfq"], features["f.low_qfq"], features["f.close_qfq"]) == (12, 12, 12)
        # Read again later, the frozen material recomputes to the same factors from the archive.
        again = dimensions.load_inputs(conn, USER, CODE, T, conn.scalar(
            select(func.clock_timestamp())) + dt.timedelta(hours=1), {})
        assert again["raw"]["report_adjustment"] == raw["report_adjustment"]
        assert [f["value"] for f in adjustments.frozen_factors(
            conn, USER, CODE, T, conn.scalar(select(func.clock_timestamp())), raw)] == [
            f["value"] for f in raw["report_adjustment"]["factors"]]
    before = digest(own_get(isolated_pg)[1])
    with isolated_pg.begin() as conn:
        rows = {r.id: digest(dict(r)) for r in conn.execute(select(versions)).mappings()}
        # The same package read again is the same versions; the owner's report does not move.
        again = supply(conn)
        assert again == result
        assert {r.id: digest(dict(r)) for r in conn.execute(select(versions)).mappings()} == rows
        assert supply(conn, PACKAGE_AT + dt.timedelta(minutes=6)) == result
        assert len(rows) == 31 and counts(conn) == {"ex_rights": 2, "daily_bar": 28, "adjust_factor": 1}
        assert raw_id == result.package_receipt_id
    assert digest(own_get(isolated_pg)[1]) == before


def test_original_archive_is_kept_and_a_late_supply_stays_out(isolated_pg) -> None:  # noqa: F811
    with isolated_pg.begin() as conn:
        long_world(conn)
    with isolated_pg.begin() as conn:
        _ident, _report, early = build(conn)
        assert "report_adjustment" not in early["raw"]
        assert early["frame"]["features"]["f.close_qfq"] is None
    with isolated_pg.connect() as conn:
        kept = archives(conn)
    original = own_get(isolated_pg)[1]
    assert evidence(original)["f.close_qfq"] is None
    # The material is registered after the report day's cutoff: nothing about that day changes.
    with isolated_pg.begin() as conn:
        late = supply(conn)
        registered = conn.scalar(select(versions.c.available_at).where(versions.c.id == late.factor_version_id))
        assert registered > dt.datetime(2026, 6, 16, 9, 30, tzinfo=dt.UTC)
    with isolated_pg.begin() as conn:
        _ident, _report, rebuilt = build(conn)
        assert "report_adjustment" not in rebuilt["raw"]
        assert rebuilt["frame"]["features"]["f.close_qfq"] is None
    with isolated_pg.connect() as conn:
        assert archives(conn).items() >= kept.items()
    assert evidence(own_get(isolated_pg)[1])["f.close_qfq"] is None
