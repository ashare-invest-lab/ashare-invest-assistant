"""End-to-end C2 production, owned freezing and report price/RSI with fictional bars."""

# ruff: noqa: F811 - imported pytest fixtures
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.db.tables.horizon import horizon_input_versions
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.features import horizon_adjust_publication as publication
from app.marketdata import owned_daily_read
from app.marketdata.bars_read import BarsQuery, BarsResponse, empty_bars
from app.marketdata.owned_daily_read import OwnedDailyBarsReader
from app.reports import dimensions
from sqlalchemy import Engine, delete, insert, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from starlette.datastructures import QueryParams

from tests.backend.unit.test_daily_adjustment_s1_pg import D1, OPEN_DAYS, START
from tests.backend.unit.test_horizon_adjust_c3_pg import (
    BJ,
    BOARD,
    EMPTY,
    SECOND,
    _build,
    _report,
    _switch,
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


def _qfq_read(
    engine: Engine,
    code: str,
    params: str = "freq=d&adjust=qfq",
    *,
    owner: UUID = OWNER,
) -> dict[str, Any]:
    res = OwnedDailyBarsReader(engine).read(owner, code, BarsQuery.parse(QueryParams(params)))
    BarsResponse.model_validate(res)
    return res


def _assert_qfq_fallback(res: dict[str, Any], reason: str) -> None:
    assert res["adjust"] == "qfq"
    assert res["items"] == []
    assert res["pre_close"] is None
    assert res["adjust_as_of"] is None
    assert res["next_before"] is None
    assert res["data_status"] == "unavailable"
    assert res["data_as_of"] is None
    assert res["gaps"] == [
        {"key": "bars", "reason": "no_source", "message": f"前复权不可用：{reason}"}
    ]


def _seed_event_series_through_d1(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> UUID:
    """Seed FRI -> PREV (weekend split/dividend -> 1.25x) -> D1 published S2 version."""
    _clock(monkeypatch, D1)
    got = stamp(D1, 16)
    with world.begin() as conn:
        conn.execute(delete(daily_bars).where(
            daily_bars.c.code == CODE,
            daily_bars.c.trade_date.not_in([FRI, PREV, D1]),
        ))
        bars_spec = [
            (FRI, Decimal("9.80"), Decimal("10.50"), Decimal("9.50"), Decimal("10.00"),
             Decimal("9.60"), Decimal(1000), Decimal("10000.00")),
            (PREV, Decimal("8.10"), Decimal("8.60"), Decimal("7.90"), Decimal("8.40"),
             Decimal("8.00"), Decimal(2000), Decimal("16500.00")),
            (D1, Decimal("8.50"), Decimal("9.00"), Decimal("8.30"), Decimal("8.80"),
             Decimal("8.40"), Decimal(3000), Decimal("25800.00")),
        ]
        for day, o, h, lo, cl, pc, vol, amt in bars_spec:
            conn.execute(update(daily_bars).where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == day,
            ).values(
                open=o, high=h, low=lo, close=cl, pre_close=pc, volume=vol, amount=amt,
                fetched_at=stamp(day, 15), is_suspended=False,
            ))
        package = persist_jnfh(
            conn, OWNER, LICENCE, CODE, D1, _json([_event(SAT), _event(SUN)]), got,
        )
        assert persist_hfq(
            conn, OWNER, LICENCE, CODE, D1, FRI,
            _json([_bar(FRI, "10.00"), _bar(PREV, "10.50"), _bar(D1, "11.00")]), got,
        )
    return daily.produce_vendor_close(
        world, owner=OWNER, licence=LICENCE, code=CODE, start=SUN, anchor=D1,
        package=package, floor=FRI,
    )


def test_owned_daily_qfq_event_pagination_and_suspended_history(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_event_series_through_d1(world, monkeypatch)
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(D1, 35))

    full = _qfq_read(world, CODE, "freq=d&adjust=qfq&limit=10")
    assert full["adjust"] == "qfq"
    assert full["pre_close"] is None
    assert full["adjust_as_of"] == D1.isoformat()
    assert full["next_before"] is None
    assert full["data_status"] == "fresh"
    assert full["gaps"] == []
    assert [item["t"] for item in full["items"]] == [FRI.isoformat(), PREV.isoformat(), D1.isoformat()]
    fri_item, prev_item, d1_item = full["items"]
    assert Decimal(fri_item["open"]) == Decimal("9.80") / Decimal("1.25")
    assert Decimal(fri_item["high"]) == Decimal("10.50") / Decimal("1.25")
    assert Decimal(fri_item["low"]) == Decimal("9.50") / Decimal("1.25")
    assert Decimal(fri_item["close"]) == Decimal("8.00")
    assert Decimal(fri_item["pre_close"]) == Decimal("9.60") / Decimal("1.25")
    assert Decimal(fri_item["volume"]) == Decimal(1000)
    assert Decimal(fri_item["amount"]) == Decimal("10000.00")
    assert fri_item["avg_price"] is None and fri_item["is_final"] is True
    # At ex-date PREV and anchor D1, factor == base (1.25), so raw prices and pre_close hold exact.
    assert Decimal(prev_item["pre_close"]) == Decimal(fri_item["close"]) == Decimal("8.00")
    assert Decimal(prev_item["close"]) == Decimal("8.40")
    assert Decimal(d1_item["pre_close"]) == Decimal(prev_item["close"]) == Decimal("8.40")
    assert Decimal(d1_item["close"]) == Decimal("8.80")
    assert Decimal(d1_item["volume"]) == Decimal(3000)
    assert Decimal(d1_item["amount"]) == Decimal("25800.00")

    # Leftward pagination across ex-date keeps constant anchor, adjust_as_of, and base=f(anchor).
    p1 = _qfq_read(world, CODE, "freq=d&adjust=qfq&limit=1")
    assert [i["t"] for i in p1["items"]] == [D1.isoformat()]
    assert p1["adjust_as_of"] == D1.isoformat()
    assert p1["next_before"] == D1.isoformat()
    p2 = _qfq_read(world, CODE, f"freq=d&adjust=qfq&limit=2&before={p1['next_before']}")
    assert [i["t"] for i in p2["items"]] == [FRI.isoformat(), PREV.isoformat()]
    assert p2["adjust_as_of"] == p1["adjust_as_of"] == D1.isoformat()
    assert Decimal(p1["items"][0]["pre_close"]) == Decimal(p2["items"][-1]["close"])
    assert Decimal(p2["items"][1]["pre_close"]) == Decimal(p2["items"][0]["close"])

    # Historical suspended day (< anchor) stays suspended gap; all-suspended page fails closed.
    with world.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == PREV,
        ).values(
            open=None, high=None, low=None, close=None, volume=None, amount=None, is_suspended=True,
        ))
    partial = _qfq_read(world, CODE, "freq=d&adjust=qfq&limit=10")
    assert [i["t"] for i in partial["items"]] == [FRI.isoformat(), D1.isoformat()]
    assert partial["adjust_as_of"] == D1.isoformat()
    assert partial["data_status"] == "partial"
    assert partial["gaps"] == [
        {"key": f"bars.{PREV.isoformat()}", "reason": "suspended", "message": "当日停牌"}
    ]
    all_susp = _qfq_read(world, CODE, f"freq=d&adjust=qfq&limit=1&before={D1.isoformat()}")
    _assert_qfq_fallback(all_susp, "adjust_no_bars")


def test_owned_daily_qfq_zero_event_exact_values_and_timezones(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    with world.begin() as conn:
        _watched(conn, EMPTY)
        conn.execute(update(securities).where(securities.c.code == EMPTY).values(list_date=START))
        conn.execute(insert(daily_bars), [
            {
                "code": EMPTY, "trade_date": day, "open": Decimal("19.50"),
                "high": Decimal("20.50"), "low": Decimal("19.00"), "close": Decimal("20.00"),
                "pre_close": Decimal("20.00"), "volume": Decimal(500),
                "amount": Decimal("10000.00"), "fetched_at": stamp(day, 15),
                "source": "mairui", "source_licence_id": LICENCE, "is_suspended": False,
            }
            for day in OPEN_DAYS
        ])
        package = persist_jnfh(conn, OWNER, LICENCE, EMPTY, D2, b"[]", FETCHED)
        assert persist_hfq(
            conn, OWNER, LICENCE, EMPTY, D2, START,
            _json([_bar(day, "40.00", EMPTY) for day in OPEN_DAYS]), FETCHED,
        )
    daily.produce_vendor_close(
        world, owner=OWNER, licence=LICENCE, code=EMPTY, start=START, anchor=D2, package=package,
    )
    for now in (stamp(D2, 35), stamp(D2, 35).astimezone(UTC)):
        monkeypatch.setattr(owned_daily_read, "_now", lambda current=now: current)
        res = _qfq_read(world, EMPTY, "freq=d&adjust=qfq&limit=5")
        assert res["adjust"] == "qfq"
        assert res["adjust_as_of"] == D2.isoformat()
        assert res["data_status"] == "fresh"
        assert res["gaps"] == []
        assert len(res["items"]) == 5
        for item in res["items"]:
            assert Decimal(item["close"]) == Decimal("20.00")
            assert Decimal(item["pre_close"]) == Decimal("20.00")
            assert Decimal(item["volume"]) == Decimal(500)
            assert Decimal(item["amount"]) == Decimal("10000.00")
        week = _qfq_read(world, EMPTY, "freq=w&limit=1")
        assert week["adjust_as_of"] == D2.isoformat()
        (bar,) = week["items"]
        assert bar["close"] == "20.0000"
        assert bar["volume"] == "1500.0000"
        assert bar["amount"] == "30000.0000"
        assert bar["is_final"] is False


def test_owned_daily_qfq_rejects_new_anchor_coverage_splice_and_licence_faults(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_event_series_through_d1(world, monkeypatch)

    # 1) New anchor D2 final none bar arrives before S2 runs -> adjust_not_run (never reuse D1).
    with world.begin() as conn:
        conn.execute(insert(daily_bars).values(
            code=CODE, trade_date=D2, adj_type="none", open=Decimal("8.90"),
            high=Decimal("9.20"), low=Decimal("8.80"), close=Decimal("9.10"),
            pre_close=Decimal("8.80"), volume=Decimal(1500), amount=Decimal("13500.00"),
            fetched_at=stamp(D2, 15), source="mairui", source_licence_id=LICENCE,
            is_suspended=False,
        ))
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(D2, 18))
    _assert_qfq_fallback(_qfq_read(world, CODE, "freq=d&adjust=qfq&limit=10"), "adjust_not_run")

    # 2a) Historical bar left of coverage_start (FRI) -> refuse unit-factor backfill.
    with world.begin() as conn:
        conn.execute(delete(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == D2,
        ))
        conn.execute(insert(daily_bars).values(
            code=CODE, trade_date=START, adj_type="none", open=Decimal("9.00"),
            high=Decimal("9.50"), low=Decimal("8.90"), close=Decimal("9.20"),
            pre_close=Decimal("9.10"), volume=Decimal(800), amount=Decimal("7360.00"),
            fetched_at=stamp(START, 15), source="mairui", source_licence_id=LICENCE,
            is_suspended=False,
        ))
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(D1, 35))
    _assert_qfq_fallback(_qfq_read(world, CODE, "freq=d&adjust=qfq&limit=10"), "adjust_reader_refused")

    # 2b) Two adjacent published versions (V1 [FRI,D1] + V2 [D1,D2]) overlapping span -> refuse splicing.
    _clock(monkeypatch, D2)
    with world.begin() as conn:
        conn.execute(delete(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == START,
        ))
        conn.execute(insert(daily_bars).values(
            code=CODE, trade_date=D2, adj_type="none", open=Decimal("8.80"),
            high=Decimal("9.10"), low=Decimal("8.70"), close=Decimal("9.00"),
            pre_close=Decimal("8.80"), volume=Decimal(1200), amount=Decimal("10800.00"),
            fetched_at=stamp(D2, 15), source="mairui", source_licence_id=LICENCE,
            is_suspended=False,
        ))
        package2 = persist_jnfh(conn, OWNER, LICENCE, CODE, D2, b"[]", FETCHED)
        assert persist_hfq(
            conn, OWNER, LICENCE, CODE, D2, D1,
            _json([_bar(D1, "11.00"), _bar(D2, "11.25")]), FETCHED,
        )
    daily.produce_vendor_close(
        world, owner=OWNER, licence=LICENCE, code=CODE, start=D1, anchor=D2, package=package2,
    )
    now_d2 = stamp(D2, 35)
    monkeypatch.setattr(owned_daily_read, "_now", lambda: now_d2)
    # Full span [FRI, D2] crosses V1/V2 boundary -> refused; narrow [D1, D2] covered by V2 -> succeeds.
    _assert_qfq_fallback(_qfq_read(world, CODE, "freq=d&adjust=qfq&limit=10"), "adjust_reader_refused")
    narrow = _qfq_read(world, CODE, f"freq=d&adjust=qfq&from={D1.isoformat()}&to={D2.isoformat()}")
    assert narrow["adjust_as_of"] == D2.isoformat()
    assert [i["t"] for i in narrow["items"]] == [D1.isoformat(), D2.isoformat()]

    # 3a) Paused licence -> adjust_licence_unbound.
    with world.begin() as conn:
        conn.execute(update(user_data_licences).where(
            user_data_licences.c.id == LICENCE,
        ).values(paused_until=now_d2 + timedelta(hours=1)))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_licence_unbound")

    # 3b) Replaced licence (only old LICENCE bars exist) -> adjust_licence_unbound.
    with world.begin() as conn:
        _switch(conn)
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_licence_unbound")

    # 3c) Replaced licence (new SECOND bars exist for D2, S2 factor belongs to old LICENCE) -> adjust_licence_unbound.
    with world.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == D2,
        ).values(source_licence_id=SECOND))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_licence_unbound")

    # Watched stock with zero bars at all -> adjust_no_bars.
    with world.begin() as conn:
        _watched(conn, BOARD)
    _assert_qfq_fallback(_qfq_read(world, BOARD), "adjust_no_bars")


def test_owned_daily_qfq_rejects_publication_materials_finality_bj_and_other_modes(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_event_series_through_d1(world, monkeypatch)
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(D1, 35))

    # 4a) Late publication witness receipt (> 17:30) -> adjust_not_run.
    with world.begin() as conn:
        conn.execute(update(pipeline_runs).where(
            pipeline_runs.c.step == publication.PUBLICATION_STEP,
        ).values(finished_at=stamp(D1, 35)))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_not_run")

    # 4b) Missing publication witness receipt -> adjust_not_run.
    with world.begin() as conn:
        saved = conn.execute(
            pipeline_runs.select().where(pipeline_runs.c.step == publication.PUBLICATION_STEP)
        ).mappings().all()
        conn.execute(delete(pipeline_runs).where(
            pipeline_runs.c.step == publication.PUBLICATION_STEP,
        ))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_not_run")

    # 4c) Restored publication (< 17:30) + unretracted extra ex_rights -> adjust_reader_refused.
    with world.begin() as conn:
        for row in saved:
            conn.execute(insert(pipeline_runs).values(**{**row, "finished_at": stamp(D1, 22)}))
        existing_event = dict(_versions(conn, "ex_rights")[0])
        existing_event.update(
            id=uuid4(),
            source_key="9" * 64,
            supersedes_id=None,
            payload={**existing_event["payload"], "snapshot_sha256": "9" * 64},
            version_hash="8" * 64,
        )
        conn.execute(insert(horizon_input_versions).values(**existing_event))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_reader_refused")
    # 4d) Expired/other licence unpublished factor must not mask active licence adjust_reader_refused.
    with world.begin() as conn:
        active_factor = dict(_versions(conn, "adjust_factor")[0])
        active_factor.update(
            id=uuid4(),
            licence_id=SECOND,
            source_key="old-unpublished",
            supersedes_id=None,
            version_hash="7" * 64,
        )
        conn.execute(insert(horizon_input_versions).values(**active_factor))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_reader_refused")

    # 5a/5b/5c) Non-final bar (< 17:10), incomplete bar (amount=None), and suspended anchor -> adjust_no_bars.
    with world.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == PREV,
        ).values(fetched_at=stamp(PREV, 5)))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_no_bars")
    with world.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == PREV,
        ).values(fetched_at=stamp(PREV, 15), amount=None))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_no_bars")
    with world.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == PREV,
        ).values(amount=Decimal("16500.00")))
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == D1,
        ).values(
            open=None, high=None, low=None, close=None, volume=None, amount=None, is_suspended=True,
        ))
    _assert_qfq_fallback(_qfq_read(world, CODE), "adjust_no_bars")

    # BJ keeps the daily refusal and now exposes the specific weekly qfq refusal.
    index = "999994.SH"
    with world.begin() as conn:
        _watched(conn, BJ)
        conn.execute(insert(securities).values(
            code=index, name="Fictional index", type="index", exchange="SH",
            listing_status="listed",
        ))
        conn.execute(insert(daily_bars).values(
            code=BJ, trade_date=D1, adj_type="none", open=Decimal("10.00"),
            high=Decimal("10.50"), low=Decimal("9.80"), close=Decimal("10.20"),
            pre_close=Decimal("10.00"), volume=Decimal(100), amount=Decimal("1020.00"),
            fetched_at=stamp(D1, 15), source="mairui", source_licence_id=LICENCE,
            is_suspended=False,
        ))
    _assert_qfq_fallback(_qfq_read(world, BJ), "adjust_held")
    _assert_qfq_fallback(_qfq_read(world, BJ, "freq=w"), "adjust_held")
    for params in ("freq=w&adjust=none", "freq=w&adjust=hfq", "freq=d&adjust=hfq"):
        q = BarsQuery.parse(QueryParams(params))
        res = _qfq_read(world, CODE, params)
        assert res == empty_bars(CODE, "Fictional", q)
        assert res["items"] == [] and res["adjust_as_of"] is None
    for params in ("freq=w", "freq=w&adjust=qfq", "freq=w&adjust=none", "freq=w&adjust=hfq"):
        query = BarsQuery.parse(QueryParams(params))
        assert _qfq_read(world, index, params) == empty_bars(index, "Fictional index", query)


def test_owned_daily_qfq_exact_cross_page_scaling_after_dividend_and_bonus(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B1 regression: dividend + bonus published chain yields exact cross-page equality without tail drift."""
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(D2, 35))
    # Pure unit check: factor/base == 1/2 with repeating Decimal representation must not drift,
    # and >28-digit terminating decimal (1 / 2^45 = 1 / 35184372088832) must not round under default prec=28.
    f_prev = Decimal("1.111111111111111111111111111")
    f_base = Decimal("2.222222222222222222222222222")
    assert Decimal(owned_daily_read._scale_price(Decimal("9.0000"), f_prev, f_base)) == Decimal("4.5000")
    assert owned_daily_read._scale_price(Decimal("4.5000"), f_base, f_base) == "4.5000"
    exact_2_45 = owned_daily_read._scale_price(Decimal("1"), Decimal("1"), Decimal("35184372088832"))
    assert exact_2_45 == "0.000000000000028421709430404007434844970703125"
    assert Decimal(exact_2_45) * Decimal("35184372088832") == Decimal("1")

    # Real PG published chain: cash dividend on D1 (10.00 -> 9.00) + 10-for-10 bonus on D2 (9.00 -> 4.50).
    # HFQ close stays 10.00 across [PREV, D1, D2], giving factor(D1)=10/9 and factor(D2)=20/9 (ratio = 1/2).
    _clock(monkeypatch)
    with world.begin() as conn:
        _watched(conn, EMPTY)
        conn.execute(update(securities).where(securities.c.code == EMPTY).values(list_date=START))
        series = [
            (day, Decimal("4.5000") if day == D2 else Decimal("9.0000") if day == D1 else Decimal("10.0000"))
            for day in OPEN_DAYS
        ]
        conn.execute(insert(daily_bars), [
            {
                "code": EMPTY, "trade_date": day, "open": price,
                "high": price, "low": price, "close": price, "pre_close": price,
                "volume": Decimal(100), "amount": price * Decimal(100),
                "fetched_at": stamp(day, 15), "source": "mairui",
                "source_licence_id": LICENCE, "is_suspended": False,
            }
            for day, price in series
        ])
        package = persist_jnfh(
            conn,
            OWNER,
            LICENCE,
            EMPTY,
            D2,
            _json([
                _event(D1, give=0, change=0, send=10),
                _event(D2, give=10, change=0, send=0),
            ]),
            FETCHED,
        )
        assert persist_hfq(
            conn, OWNER, LICENCE, EMPTY, D2, START,
            _json([_bar(day, "10.0000", EMPTY) for day, _ in series]), FETCHED,
        )
    daily.produce_vendor_close(
        world, owner=OWNER, licence=LICENCE, code=EMPTY, start=START, anchor=D2, package=package,
    )

    anchor_page = _qfq_read(world, EMPTY, "freq=d&adjust=qfq&limit=1")
    assert anchor_page["adjust"] == "qfq"
    assert anchor_page["adjust_as_of"] == D2.isoformat()
    assert anchor_page["items"][0]["t"] == D2.isoformat()
    assert anchor_page["items"][0]["pre_close"] == "4.5000"
    assert anchor_page["next_before"] == D2.isoformat()

    prev_page = _qfq_read(world, EMPTY, f"freq=d&adjust=qfq&limit=1&before={anchor_page['next_before']}")
    assert prev_page["adjust"] == "qfq"
    assert prev_page["adjust_as_of"] == D2.isoformat()
    assert prev_page["items"][0]["t"] == D1.isoformat()
    assert Decimal(prev_page["items"][0]["close"]) == Decimal(anchor_page["items"][0]["pre_close"])
    assert prev_page["items"][0]["close"] == "4.5"


def _seed_weekly_event(
    world: Engine, monkeypatch: pytest.MonkeyPatch, *, listed_on_floor: bool,
) -> tuple[date, date, date]:
    floor = PREV - timedelta(days=19)
    prior_friday = PREV - timedelta(days=3)
    floor_friday = floor + timedelta(days=2)
    days = [d for d in OPEN_DAYS if floor <= d <= D2]
    _clock(monkeypatch)
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(D2, 35))
    with world.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == CODE).values(
            list_date=floor if listed_on_floor else START,
        ))
        conn.execute(pg_insert(trading_calendar).values([
            {"date": D2 + timedelta(days=i), "is_open": (D2 + timedelta(days=i)).weekday() < 5}
            for i in range(1, 5)
        ]).on_conflict_do_nothing())
        for day in days:
            price = Decimal(5) if day >= D1 else Decimal(10)
            conn.execute(update(daily_bars).where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == day,
            ).values(
                open=price, high=Decimal(7) if day >= D1 else Decimal(12),
                low=Decimal("4.25") if day >= D1 else Decimal(9),
                close=price, pre_close=Decimal(9) if day == floor else price,
                volume=Decimal(120), amount=Decimal(600), fetched_at=stamp(day, 15),
            ))
        package = persist_jnfh(
            conn, OWNER, LICENCE, CODE, D2, _json([_event(D1, give=10, send=0)]), FETCHED,
        )
        assert persist_hfq(
            conn, OWNER, LICENCE, CODE, D2, floor,
            _json([_bar(day, "10") for day in days]), FETCHED,
        )
    daily.produce_vendor_close(
        world, owner=OWNER, licence=LICENCE, code=CODE, start=floor, anchor=D2,
        package=package,
    )
    # These historical placeholders do not replace the event's reference close.
    with world.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE,
            daily_bars.c.trade_date.between(PREV - timedelta(days=14), PREV - timedelta(days=10)),
        ).values(
            is_suspended=True, open=None, high=None, low=None, close=None, volume=None, amount=None,
        ))
    return floor, floor_friday, prior_friday


def test_owned_weekly_qfq_adjusts_daily_extremes_and_paginates_proven_weeks(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    floor, floor_friday, prior_friday = _seed_weekly_event(world, monkeypatch, listed_on_floor=True)
    result = _qfq_read(world, CODE, "freq=w&limit=120")
    assert result == _qfq_read(world, CODE, "freq=w&adjust=qfq&limit=120")
    assert result["adjust_as_of"] == D2.isoformat()
    assert result["next_before"] is None and result["pre_close"] is None
    assert result["data_status"] == "partial"
    assert result["data_as_of"] == stamp(floor, 15).isoformat()
    assert [g["key"] for g in result["gaps"]] == [
        f"bars.{PREV - timedelta(days=14 - i)}" for i in range(5)
    ]
    assert {g["reason"] for g in result["gaps"]} == {"suspended"}
    first, prior, current = result["items"]
    assert (first["t"], prior["t"], current["t"]) == (
        floor_friday.isoformat(), prior_friday.isoformat(), D2.isoformat(),
    )
    assert Decimal(first["pre_close"]) == Decimal("4.5")
    assert Decimal(first["volume"]) == Decimal(360)
    assert first["is_final"] and prior["is_final"]
    assert current == {
        "t": D2.isoformat(), "open": "5", "high": "7.0000", "low": "4.2500",
        "close": "5.0000", "pre_close": prior["close"], "volume": "360.0000",
        "amount": "1800.0000", "avg_price": None, "is_final": False,
    }

    # Each one-week page consumes an extra prior week for pre_close without returning it.
    latest = _qfq_read(world, CODE, "freq=w&limit=1")
    assert latest["items"] == [current]
    assert latest["next_before"] == current["t"]
    middle = _qfq_read(world, CODE, f"freq=w&limit=1&before={latest['next_before']}")
    assert middle["items"] == [prior] and middle["next_before"] == prior["t"]
    oldest = _qfq_read(world, CODE, f"freq=w&limit=1&before={middle['next_before']}")
    assert oldest["items"] == [first] and oldest["next_before"] is None
    assert latest["adjust_as_of"] == middle["adjust_as_of"] == oldest["adjust_as_of"]
    assert Decimal(latest["items"][0]["pre_close"]) == Decimal(middle["items"][0]["close"])
    assert Decimal(middle["items"][0]["pre_close"]) == Decimal(oldest["items"][0]["close"])
    assert latest["data_as_of"] == stamp(PREV, 15).isoformat()
    ranged = _qfq_read(world, CODE, f"freq=w&from={D2}&to={D2}&limit=1")
    assert ranged["next_before"] is None and ranged["items"] == [current]
    _assert_qfq_fallback(_qfq_read(world, CODE, f"freq=w&before={floor_friday}"), "adjust_no_bars")


def test_owned_weekly_qfq_clips_incomplete_left_week_and_120_week_request(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, floor_friday, prior_friday = _seed_weekly_event(world, monkeypatch, listed_on_floor=False)
    result = _qfq_read(world, CODE, "freq=w&limit=120")
    assert [item["t"] for item in result["items"]] == [prior_friday.isoformat(), D2.isoformat()]
    assert result["next_before"] is None and result["data_status"] == "partial"
    assert result["gaps"][0]["key"] == "bars.coverage"
    assert result["gaps"][0]["reason"] == "no_source"
    assert Decimal(result["items"][0]["pre_close"]) == Decimal(5)
    left = _qfq_read(world, CODE, f"freq=w&limit=1&before={D2}")
    assert left["next_before"] is None and left["items"] == result["items"][:1]
    _assert_qfq_fallback(_qfq_read(world, CODE, f"freq=w&before={floor_friday}"), "adjust_no_bars")


def test_owned_weekly_qfq_finality_checks_calendar_cutoff_and_suspension(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_weekly_event(world, monkeypatch, listed_on_floor=True)
    thursday, friday = D2 + timedelta(days=1), D2 + timedelta(days=2)
    with world.begin() as conn:
        conn.execute(update(trading_calendar).where(trading_calendar.c.date == friday).values(
            is_open=False,
        ))
        conn.execute(insert(daily_bars).values(
            code=CODE, trade_date=thursday, adj_type="none", is_suspended=True,
            source="mairui", source_licence_id=LICENCE, fetched_at=stamp(thursday, 5),
        ))
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(thursday, 9).astimezone(UTC))
    not_yet_final = _qfq_read(world, CODE, "freq=w&limit=1")
    assert not_yet_final["items"][0]["t"] == D2.isoformat()
    assert not_yet_final["items"][0]["is_final"] is False
    assert not_yet_final["gaps"] == []

    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(thursday, 35))
    _assert_qfq_fallback(_qfq_read(world, CODE, "freq=w"), "adjust_no_bars")
    with world.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == thursday,
        ).values(fetched_at=stamp(thursday, 15)))
    final = _qfq_read(world, CODE, "freq=w&limit=1")
    assert final["items"][0] == {**not_yet_final["items"][0], "is_final": True}
    assert final["gaps"] == [
        {"key": f"bars.{thursday}", "reason": "suspended", "message": "当日停牌"}
    ]
    capped = _qfq_read(world, CODE, f"freq=w&to={D2}&limit=1")
    assert capped["items"] == not_yet_final["items"] and capped["next_before"] is None
    with world.begin() as conn:
        conn.execute(delete(trading_calendar).where(trading_calendar.c.date == friday))
    assert _qfq_read(world, CODE, "freq=w&limit=1")["items"] == not_yet_final["items"]
    with world.begin() as conn:
        conn.execute(delete(trading_calendar).where(trading_calendar.c.date == thursday))
    _assert_qfq_fallback(_qfq_read(world, CODE, "freq=w"), "adjust_calendar_incomplete")


def test_owned_weekly_qfq_rejects_incomplete_bars_and_unpublished_new_anchor(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_weekly_event(world, monkeypatch, listed_on_floor=True)
    seen = stamp(D2, 15)
    for invalid in ({"volume": None}, {"high": Decimal(0)}, {"fetched_at": stamp(D1, 9)}):
        with world.begin() as conn:
            conn.execute(update(daily_bars).where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == D1,
            ).values(**{"high": Decimal(7), "volume": Decimal(120), "fetched_at": seen, **invalid}))
        _assert_qfq_fallback(_qfq_read(world, CODE, "freq=w"), "adjust_no_bars")
    with world.begin() as conn:
        conn.execute(delete(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == D1,
        ))
    _assert_qfq_fallback(_qfq_read(world, CODE, "freq=w"), "adjust_no_bars")
    thursday = D2 + timedelta(days=1)
    with world.begin() as conn:
        conn.execute(insert(daily_bars), [
            {"code": CODE, "trade_date": day, "adj_type": "none", "is_suspended": False,
             "source": "mairui", "source_licence_id": LICENCE, "fetched_at": stamp(day, 15),
             "open": 5, "high": 7, "low": 4, "close": 5, "volume": 120, "amount": 600}
            for day in (D1, thursday)
        ])
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(thursday, 35))
    _assert_qfq_fallback(_qfq_read(world, CODE, "freq=w"), "adjust_not_run")
    assert _qfq_read(world, CODE, f"freq=w&to={D2}")["adjust_as_of"] == D2.isoformat()


def test_n11_revised_close_gates_s2_daily_weekly_and_new_snapshot(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 会让它失败的错误实现：只给 K 线放行早到行，生产复核仍读旧值，或历史截点偷看后到修订。
    from app.aggregates.market_overview import _bj_price_counts
    from app.ingest import fund_flow_raw
    from app.ingest.horizon_vendor_inputs import require_unadjusted
    from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
    from app.marketdata.daily_finality import final_owned_daily_bars
    from app.marketdata.daily_snapshot import visible_final_bar_times
    from app.reports import adjustments, fund_flow_observation

    _clock(monkeypatch)
    monkeypatch.setattr(owned_daily_read, "_now", lambda: stamp(D2, 35))
    floor = PREV - timedelta(weeks=119)
    early = date(2026, 11, 13)
    first = stamp(early, 9)
    received = stamp(D2, 17)
    calendar = [floor + timedelta(days=i) for i in range((D2 - floor).days + 5)]
    days = [d for d in calendar if d.weekday() < 5 and d <= D2]
    with world.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == CODE).values(list_date=floor))
        conn.execute(pg_insert(trading_calendar).values([
            {"date": d, "is_open": d.weekday() < 5, "source": "reference"} for d in calendar
        ]).on_conflict_do_nothing())
        conn.execute(insert(daily_bars), [
            {"code": CODE, "trade_date": d, "source": "mairui", "source_licence_id": LICENCE,
                 "open": 10, "high": 10, "low": 10, "close": 10, "volume": 1, "amount": 100,
                 "is_suspended": False, "fetched_at": stamp(d, 15)}
            for d in days if d < START
        ])
        for d in OPEN_DAYS:
            price = 9 if d == early else 5 if d >= D1 else 10
            conn.execute(update(daily_bars).where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == d,
            ).values(open=price, high=price, low=price, close=price, volume=1, amount=100,
                     fetched_at=first if d == early else stamp(d, 15)))
        package = persist_jnfh(
            conn, OWNER, LICENCE, CODE, D2, _json([_event(D1, give=10, send=0)]), FETCHED,
        )
        assert persist_hfq(
            conn, OWNER, LICENCE, CODE, D2, floor,
            _json([_bar(d, "10") for d in days]), FETCHED,
        )

    def publish() -> UUID:
        return daily.produce_vendor_close(
            world, owner=OWNER, licence=LICENCE, code=CODE, start=floor, anchor=D2,
            package=package,
        )

    with pytest.raises(ValueError, match="incomplete|reference_bar_required"):
        publish()
    for freq in ("d", "w"):
        assert not _qfq_read(world, CODE, f"freq={freq}&adjust=qfq&limit=120")["items"]
    with world.begin() as conn:
        bar = DailyBar(CODE, early, "none", *(Decimal(10) for _ in range(4)),
                       None, Decimal(1), Decimal(100), False)
        result = upsert_daily_bars(
            conn, DailyBarsResult(bars=(bar,)), source="mairui", licence_id=LICENCE,
            fetched_at=received,
        )
        assert result.final_revised == 1
        prior = received - timedelta(microseconds=1)
        with pytest.raises(ValueError, match="incomplete"):
            require_unadjusted(conn, LICENCE, CODE, (early, D2), prior)
        require_unadjusted(conn, LICENCE, CODE, (early, D2), received)
        for lid, expected in ((LICENCE, 1), (uuid4(), 0)):
            rows = final_owned_daily_bars(
                conn, codes=[CODE], start=early, end=early, licence_id=lid, as_of=prior,
            )
            assert len(rows) == expected
            if rows:
                assert not rows[0]["is_final"] and rows[0]["close"] == 9
    version = publish()
    for freq in ("d", "w"):
        result = _qfq_read(world, CODE, f"freq={freq}&adjust=qfq&limit=120")
        assert len(result["items"]) == 120
        assert all(Decimal(r["close"]) == 5 for r in result["items"])
    with world.begin() as conn:
        (instrument,) = _build(conn).items["instruments"]
        assert instrument["report_adjustment"]["version_id"] == str(version)
        revised = next(r for r in instrument["bars"] if r["trade_date"] == str(early))
        assert datetime.fromisoformat(revised["first_seen_at"]) == first
        assert datetime.fromisoformat(revised["final_fetched_at"]) == received
        assert revised["is_final"] and Decimal(revised["close"]) == 10
        _, facts = _report(conn)
        assert Decimal(facts["f.close_qfq"]) == 5

        assert visible_final_bar_times(conn, OWNER, D2, {CODE}, stamp(D2, 30)) == {
            CODE: stamp(D2, 15)
        }
        assert _bj_price_counts(conn, LICENCE, D2, stamp(D2, 30)) == (0, 0)
        assert adjustments.frozen_factors(conn, OWNER, CODE, D2, stamp(D2, 30), instrument)
        revised["final_fetched_at"] = prior.isoformat()
        assert not adjustments.frozen_factors(
            conn, OWNER, CODE, D2, stamp(D2, 30), instrument,
        )
        receipt = fund_flow_raw.Receipt(
            uuid4(), {"endpoint": "fixture"}, FETCHED, FETCHED, "a" * 64, b"[]",
        )
        monkeypatch.setattr(fund_flow_raw, "read_window", lambda *_: receipt)
        flow = fund_flow_observation.observe(conn, OWNER, CODE, D2, stamp(D2, 30))
        assert next(d.bar for d in flow.days if d.market_date == early) == "valid"
