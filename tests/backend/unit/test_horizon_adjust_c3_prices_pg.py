"""End-to-end C2 production, owned freezing and report price/RSI with fictional bars."""

# ruff: noqa: F811 - imported pytest fixtures
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from app.db.tables.market import daily_bars, securities
from app.reports import dimensions
from sqlalchemy import Engine, insert, update

from tests.backend.unit.test_daily_adjustment_s1_pg import OPEN_DAYS, START
from tests.backend.unit.test_horizon_adjust_c3_pg import (
    BOARD,
    EMPTY,
    _build,
    _report,
    _watched,
)
from tests.backend.unit.test_horizon_vendor_c2_pg import (
    CODE,
    D2,
    FETCHED,
    FRI,
    LICENCE,
    OWNER,
    PREV,
    SAT,
    SUN,
    _bar,
    _clock,
    _event,
    _json,
    _versions,
    daily,
    persist_hfq,
    persist_jnfh,
    pg_world,  # noqa: F401
    stamp,
    world,  # noqa: F401
)


def test_two_weekend_events_are_reconciled_and_frozen_at_eight_yuan(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch, PREV)
    got = stamp(PREV, 16)
    with world.begin() as conn:
        for day, close in ((FRI, 10), (PREV, 8)):
            conn.execute(update(daily_bars).where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == day,
            ).values(open=close, high=close, low=close, close=close))
        package = persist_jnfh(
            conn, OWNER, LICENCE, CODE, PREV, _json([_event(SAT), _event(SUN)]), got,
        )
        assert persist_hfq(
            conn, OWNER, LICENCE, CODE, PREV, FRI,
            _json([_bar(FRI, "10"), _bar(PREV, "10")]), got,
        )
    factor = daily.produce_vendor_close(
        world, owner=OWNER, licence=LICENCE, code=CODE, start=SUN, anchor=PREV,
        package=package, floor=FRI,
    )
    with world.begin() as conn:
        (row,) = _versions(conn, "adjust_factor")
        assert row.id == factor and [
            Decimal(item["value"]) for item in row.payload["factors"]
        ] == [Decimal(1), Decimal("1.25")]
        assert Decimal(10) / Decimal("1.23456790") == pytest.approx(Decimal("8.10"))
        source = _build(conn, PREV)
        (instrument,) = source.items["instruments"]
        assert instrument["report_adjustment"]["version_id"] == str(factor)
        inputs = dimensions.load_inputs(conn, OWNER, CODE, PREV, datetime.now(UTC))
        frame = inputs["frame"]
        assert frame["visible_dates"][-2:] == [str(FRI), str(PREV)]
        values = frame["series"]["f.close_qfq"][-2:]
        assert [value.quantize(Decimal(".01")) for value in values] == [Decimal("8.00")] * 2
        gaps, facts = _report(conn, CODE, PREV)
        assert Decimal(facts["f.close_qfq"]) == Decimal("8.00")
        assert gaps["f.rsi14"] == "missing_input_or_warmup"


def test_zero_event_uses_raw_prices_and_distinguishes_flat_from_volatile_rsi(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    assert len(OPEN_DAYS) >= 28
    profiles = {BOARD: [20] * len(OPEN_DAYS), EMPTY: [i % 5 + 20 for i in range(len(OPEN_DAYS))]}
    with world.begin() as conn:
        packages = {}
        for code, prices in profiles.items():
            _watched(conn, code)
            conn.execute(update(securities).where(securities.c.code == code).values(list_date=START))
            conn.execute(insert(daily_bars), [
                {"code": code, "trade_date": day, "open": price, "high": price, "low": price,
                 "close": price, "fetched_at": stamp(day, 15), "source": "mairui",
                 "source_licence_id": LICENCE, "is_suspended": False}
                for day, price in zip(OPEN_DAYS, prices, strict=True)
            ])
            packages[code] = persist_jnfh(conn, OWNER, LICENCE, code, D2, b"[]", FETCHED)
            assert persist_hfq(
                conn, OWNER, LICENCE, code, D2, START,
                _json([
                    _bar(day, str(2 * price), code)
                    for day, price in zip(OPEN_DAYS, prices, strict=True)
                ]), FETCHED,
            )
    for code, package in packages.items():
        daily.produce_vendor_close(
            world, owner=OWNER, licence=LICENCE, code=code, start=START, anchor=D2,
            package=package,
        )
    with world.begin() as conn:
        _build(conn)
        rows = {row.code: row for row in _versions(conn, "adjust_factor")}
        for code, prices in profiles.items():
            assert {item["value"] for item in rows[code].payload["factors"]} == {"1"}
            frame = dimensions.load_inputs(conn, OWNER, code, D2, datetime.now(UTC))["frame"]
            assert frame["series"]["f.close_qfq"] == prices
            gaps, facts = _report(conn, code)
            assert Decimal(facts["f.close_qfq"]) == prices[-1]
            if code == BOARD:
                assert facts["f.rsi14"] is None and gaps["f.rsi14"] == "missing_input_or_warmup"
            else:
                assert 0 < Decimal(facts["f.rsi14"]) < 100 and "f.rsi14" not in gaps
