"""The actual report builder and archived GET, using only fictional PostgreSQL rows."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from app.auth import deps
from app.config import Settings
from app.db.tables.market import (
    index_daily_bar_versions,
    raw_payloads,
    trading_calendar,
)
from app.db.tables.realtime import daily_reports
from app.db.tables.research import watchlist_items
from app.ingest import egress
from app.ingest.index_bars import BENCHMARK, LIST_PATH, plan_window
from app.main import create_app
from app.marketdata.daily_bars import upsert_index_daily_bars
from app.marketdata.daily_snapshot import report_bar_cutoff
from app.marketdata.index_bars import final_at
from app.reports import service
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, update

from tests.backend.unit import test_index_bars as index_fixture
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    seed_owner,
    seed_security,
)

index_db = index_fixture.db

DAY = dt.date(2026, 12, 4)
SEEN = final_at(DAY) + dt.timedelta(minutes=30)
GENERATED = final_at(DAY) + dt.timedelta(hours=3)
BEFORE = SEEN - dt.timedelta(microseconds=1)
CUTOFF = report_bar_cutoff(DAY, GENERATED)
FEATURE = "f.market_regime_idx"
STOCK = "999991.SH"
SECOND_STOCK = "999992.SH"
SNAPSHOT_GAPS = {"market.breadth", "market.regime", "market.turnover_total"}


def report(reader, owner, settings, day=DAY):
    app = create_app(settings)
    app.dependency_overrides[deps.get_engine] = lambda: reader
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
    app.dependency_overrides[deps.get_settings] = lambda: settings
    with TestClient(app) as client:
        response = client.get(f"/api/v1/daily-reports/{day}")
    assert response.status_code == 200, response.text
    return response.json()


def feature(body):
    return next(
        (
            row
            for row in body["evidence"]
            if row["key"] == FEATURE and row["id"].startswith("market:")
        ),
        None,
    )


def assert_missing_f50(body):
    assert feature(body) is None
    assert {gap["key"] for gap in body["market"]["gaps"]} == SNAPSHOT_GAPS
    (gap,) = [gap for gap in body["gaps"] if gap["key"].endswith(FEATURE)]
    assert gap["key"] == FEATURE and gap["reason"] == "no_source"
    for stock in body["stocks"]:
        industry = next(d for d in stock["dimensions"] if d["dimension"] == "sector_market")
        (local_gap,) = [local for local in industry["gaps"] if local["key"] == FEATURE]
        assert gap["message"] in local_gap["message"]
        (ref,) = [ref for ref in industry["feature_refs"] if ref["feature_key"] == FEATURE]
        (item,) = [row for row in body["evidence"] if row["id"] in ref["evidence_ids"]]
        assert item["key"] == FEATURE and item["value"] is None


def set_historical_visibility(conn, raw, when):
    """Assign the fictional fixture's post-commit time to its historical receipt."""
    conn.execute(update(raw_payloads).where(raw_payloads.c.id == raw).values(
        status="projected", index_projected_at=when,
    ))


def test_f50_in_frozen_report(index_db, monkeypatch, tmp_path):
    engine, _ = index_db
    days = [
        dt.date.fromisoformat(day)
        for day in json.loads(Path("config/trading_calendar.json").read_text())[
            "open_days"
        ]
        if day <= str(DAY)
    ][-66:]
    start = days[0]
    settings = Settings(
        app_env="test", database_url=None, redis_url=None, _env_file=None
    )
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setattr(egress, "get_settings", lambda: settings)

    def record_fixture_visibility(collector, code, raw=None):
        if raw is not None:
            with collector.engine.begin() as conn:
                received = conn.scalar(select(raw_payloads.c.fetched_at).where(
                    raw_payloads.c.id == raw,
                ))
                set_historical_visibility(conn, raw, received + dt.timedelta(seconds=1))

    monkeypatch.setattr(index_fixture.IndexCollector, "_observe_projection", record_fixture_visibility)
    reader = engine.execution_options(postgresql_readonly=True)
    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
        stranger, _ = seed_owner(conn)
        short_owner, short_licence = seed_owner(conn)
        minimum_owner, minimum_licence = seed_owner(conn)
        partial_owner, partial_licence = seed_owner(conn)
        exact_owner, exact_licence = seed_owner(conn)
        missing_owner, missing_licence = seed_owner(conn)
        late_owner, late_licence = seed_owner(conn)
        turn_owner, turn_licence = seed_owner(conn)
        no_current_owner, no_current_licence = seed_owner(conn)
        confirmed_owner, confirmed_licence = seed_owner(conn)
        for code in (STOCK, SECOND_STOCK):
            seed_security(conn, code, "stock")
            conn.execute(insert(watchlist_items).values(user_id=owner, security_code=code))
        conn.execute(
            insert(trading_calendar),
            [
                {"date": date, "is_open": date in days}
                for date in (
                    start + dt.timedelta(days=n) for n in range((DAY - start).days + 1)
                )
            ],
        )
        old_id = service.build(conn, owner, DAY, BEFORE)
        archived_early = service.canonical(service.latest(conn, owner, DAY).body)

    early = report(reader, owner, settings)
    assert {stock["security_code"] for stock in early["stocks"]} == {STOCK, SECOND_STOCK}
    assert_missing_f50(early)
    received = []

    def collect(user, permit, sessions, at, price: Callable[[int], int]):
        def send(path, supplied, query="", *, decimal):
            assert supplied == "synthetic" and decimal
            received.append(path)
            if path == LIST_PATH:
                return 200, [{"dm": BENCHMARK, "mc": "沪深300指数", "jys": "SH"}]
            assert path == "/hsindex/history/000300.SH/d/" and query.endswith(
                "&et=20261204"
            )
            return 200, [
                {"t": str(day), **dict.fromkeys("ohlc", str(price(n)))}
                for n, day in enumerate(sessions)
            ]

        collector = index_fixture.make_collector(
            engine, user, permit, tmp_path, send, clock=lambda: at
        )
        window = plan_window(
            engine, authorised_start=sessions[0], through=DAY, kind="history"
        )
        result = collector.collect(
            window,
            authorised_start=sessions[0],
            codes=(BENCHMARK,),
            reuse_directory=True,
        )
        assert (result.wire_calls, result.revisions) == (2, len(sessions))

    def increasing(n):
        return 100 + n

    collect(owner, licence, days, SEEN, increasing)
    with reader.connect() as conn:
        versions = conn.scalar(
            select(func.count())
            .select_from(index_daily_bar_versions)
            .where(
                index_daily_bar_versions.c.licence_id == licence,
            )
        )
    assert versions == 66
    assert report(reader, owner, settings) == early
    with engine.begin() as conn:
        service.build(conn, owner, DAY, GENERATED)
    result = report(reader, owner, settings)
    candidate = feature(result)
    print(
        f"report_get=200 own_visible={versions} prior_archive_identical=true f50={candidate is not None}"
    )
    assert candidate is not None, (
        "formal archived report lacks F50 with 66 own visible index versions"
    )
    assert candidate["value"] == "uptrend"
    assert candidate["endpoint"] == "/hsindex/history/000300.SH/d/"
    assert dt.datetime.fromisoformat(candidate["fetched_at"]) == SEEN
    assert dt.datetime.fromisoformat(candidate["data_as_of"]) == SEEN + dt.timedelta(seconds=1)
    assert [
        line["evidence_ids"] for line in result["market"]["summary"]
    ].count([candidate["id"]]) == 1
    assert (
        result["market"]["regime"] is None
        and result["market"]["regime_position_range"] is None
    )
    assert result["market"]["breadth"] is None
    assert {gap["key"] for gap in result["market"]["gaps"]} == SNAPSHOT_GAPS
    assert not any(gap["key"].endswith(FEATURE) for gap in result["gaps"])
    assert {stock["security_code"] for stock in result["stocks"]} == {STOCK, SECOND_STOCK}
    for stock in result["stocks"]:
        assert stock["suggestion_id"] is None
        industry = next(d for d in stock["dimensions"] if d["dimension"] == "sector_market")
        ref = next(ref for ref in industry["feature_refs"] if ref["feature_key"] == FEATURE)
        (stock_id,) = ref["evidence_ids"]
        stock_value = next(row for row in result["evidence"] if row["id"] == stock_id)
        assert {k: v for k, v in stock_value.items() if k != "id"} == {
            k: v for k, v in candidate.items() if k != "id"
        }
        assert stock_id.split(":")[-1] == candidate["id"].split(":")[-1]
        assert not any(gap["key"] == FEATURE for gap in industry["gaps"])

    collect(short_owner, short_licence, days[-45:], SEEN, increasing)
    collect(minimum_owner, minimum_licence, days[-46:], SEEN, increasing)
    collect(partial_owner, partial_licence, days[-60:], SEEN, increasing)
    collect(
        missing_owner,
        missing_licence,
        days[:-2] + days[-1:],
        SEEN,
        lambda n: 1 if n == 64 else increasing(n),
    )
    collect(
        turn_owner, turn_licence, days, SEEN, lambda n: 1 if n == 65 else increasing(n)
    )
    collect(
        confirmed_owner,
        confirmed_licence,
        days,
        SEEN,
        lambda n: 1 if n >= 64 else increasing(n),
    )
    collect(no_current_owner, no_current_licence, days[:-1], SEEN, increasing)
    with engine.begin() as conn:
        # Use the native observed-version writer for exact cutoff probes. The
        # collector can defer these requests under the unrelated P2 clock.
        for permit, sessions, received_at in (
            (exact_licence, days[-61:], CUTOFF),
            (late_licence, days, CUTOFF + dt.timedelta(microseconds=1)),
        ):
            body = [
                index_fixture.payload(day, Decimal(increasing(n)))[0]
                for n, day in enumerate(sessions)
            ]
            raw = index_fixture.receipt(conn, received_at, body, licence_id=permit)
            bars = [
                index_fixture.bar(BENCHMARK, Decimal(increasing(n)), day)
                for n, day in enumerate(sessions)
            ]
            revisions, _ = upsert_index_daily_bars(
                conn,
                bars,
                code=BENCHMARK,
                licence_id=permit,
                receipt_id=raw,
                seen_at=received_at,
            )
            set_historical_visibility(conn, raw, received_at)
            assert revisions == len(sessions)
        for user in (
            stranger,
            short_owner,
            minimum_owner,
            partial_owner,
            exact_owner,
            missing_owner,
            late_owner,
            turn_owner,
            no_current_owner,
            confirmed_owner,
        ):
            service.build(conn, user, DAY, GENERATED)
        # Rebuilding must keep the prior eligible edition even when a correction's
        # raw receipt predates the cutoff and only its projection arrived later.
        received_at = SEEN + dt.timedelta(minutes=1)
        correction = index_fixture.receipt(
            conn, received_at, index_fixture.payload(DAY, Decimal(1)), licence_id=licence,
        )
        assert upsert_index_daily_bars(
            conn, [index_fixture.bar(BENCHMARK, Decimal(1), DAY)], code=BENCHMARK,
            licence_id=licence, receipt_id=correction, seen_at=received_at,
        ) == (1, 1)
        set_historical_visibility(conn, correction, CUTOFF + dt.timedelta(seconds=1))
        service.build(conn, owner, DAY, GENERATED)
    for user in (stranger, short_owner, late_owner, no_current_owner):
        view = report(reader, user, settings)
        assert view["stocks"] == []
        assert_missing_f50(view)
    turn = feature(report(reader, turn_owner, settings))
    assert (
        turn["value"] == "uptrend"
    )  # One contrary day does not switch the confirmed state.
    for user, label in (
        (minimum_owner, "46 valid closes"),
        (partial_owner, "60 valid closes"),
        (exact_owner, "61 valid closes"),
        (missing_owner, "confirmed state before a missing close"),
    ):
        reading = feature(report(reader, user, settings))
        assert reading is not None, f"formal archived report lacks F50 with {label}"
        assert reading["value"] == "uptrend"
    assert feature(report(reader, confirmed_owner, settings))["value"] == "range"
    assert report(reader, owner, settings) == result
    with reader.connect() as conn:
        before = conn.scalar(
            select(daily_reports.c.body).where(daily_reports.c.id == old_id)
        )
        assert service.canonical(before) == archived_early
    assert len(received) == 16
    print(
        "report_f50=uptrend wrong_licence=null 45=null 46_to_61=uptrend "
        "prior_open_unknown_keeps_state=true current_missing=null late_index=null"
    )
    print("market_snapshot_gaps=3 f50_unknown_top_level=1 for_stocks=0,2 f50_known_top_level=0")

    with engine.begin() as conn:
        calendar_day = update(trading_calendar).where(trading_calendar.c.date == DAY)
        first = SEEN - dt.timedelta(days=1)
        conn.execute(
            calendar_day.values(source="mairui", first_seen_at=first, fetched_at=SEEN)
        )
        service.build(conn, owner, DAY, GENERATED)
    first_calendar = report(reader, owner, settings)
    assert feature(first_calendar)["value"] == "uptrend"
    with engine.begin() as conn:
        # A same-value calendar refresh keeps the earlier published version.
        conn.execute(calendar_day.values(fetched_at=CUTOFF + dt.timedelta(seconds=1)))
        service.build(conn, owner, DAY, GENERATED)
    assert report(reader, owner, settings) == first_calendar
    with engine.begin() as conn:
        # A current row first filled/corrected after the report cutoff cannot prove an open.
        late_calendar = CUTOFF + dt.timedelta(seconds=1)
        conn.execute(
            calendar_day.values(first_seen_at=late_calendar, fetched_at=late_calendar)
        )
        service.build(conn, owner, DAY, GENERATED)
    assert feature(report(reader, owner, settings)) is None
    with engine.begin() as conn:
        # An unproved intervening calendar date cannot compress two raw votes.
        conn.execute(calendar_day.values(first_seen_at=first, fetched_at=SEEN))
        conn.execute(
            update(trading_calendar)
            .where(trading_calendar.c.date == days[-2])
            .values(
                source="mairui",
                first_seen_at=late_calendar,
                fetched_at=late_calendar,
            )
        )
        service.build(conn, confirmed_owner, DAY, GENERATED)
    assert feature(report(reader, confirmed_owner, settings)) is None
    print(
        "calendar_legacy_audited=true same_value_refresh_keeps_archive=true late_open=null late_previous_day=null"
    )

    with engine.begin() as conn:
        # An earlier unproved date cannot hide sufficient evidence in the later suffix.
        conn.execute(
            update(trading_calendar)
            .where(trading_calendar.c.date == days[-2])
            .values(
                first_seen_at=first,
                fetched_at=SEEN,
            )
        )
        conn.execute(
            update(trading_calendar)
            .where(trading_calendar.c.date == days[2])
            .values(
                source="mairui",
                first_seen_at=late_calendar,
                fetched_at=late_calendar,
            )
        )
        service.build(conn, owner, DAY, GENERATED)
    assert feature(report(reader, owner, settings))["value"] == "uptrend"
    print("unproved_older_calendar_date_rewarms_from_known_suffix=true")


def test_f50_same_cutoff_excludes_late_projection(index_db, monkeypatch, tmp_path):
    engine, _ = index_db
    sessions = [
        dt.date.fromisoformat(day)
        for day in json.loads(Path("config/trading_calendar.json").read_text())["open_days"]
        if day <= str(DAY)
    ][-61:]
    settings = Settings(app_env="test", database_url=None, redis_url=None, _env_file=None)
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    reader = engine.execution_options(postgresql_readonly=True)
    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
        seed_security(conn, BENCHMARK, "index")
        conn.execute(insert(trading_calendar), [
            {"date": date, "is_open": date in sessions}
            for date in (
                sessions[0] + dt.timedelta(days=n)
                for n in range((DAY - sessions[0]).days + 1)
            )
        ])
        body = [index_fixture.payload(day, Decimal(100 + n))[0] for n, day in enumerate(sessions)]
        raw = index_fixture.receipt(conn, SEEN, body, licence_id=licence)
        old_id = service.build(conn, owner, DAY, GENERATED)
    first_report = report(reader, owner, settings)
    assert feature(first_report) is None

    with engine.begin() as conn:
        assert conn.scalar(select(func.clock_timestamp())) > CUTOFF > SEEN
        bars = [index_fixture.bar(BENCHMARK, Decimal(100 + n), day) for n, day in enumerate(sessions)]
        assert upsert_index_daily_bars(
            conn, bars, code=BENCHMARK, licence_id=licence, receipt_id=raw, seen_at=SEEN,
        ) == (61, 61)
        conn.execute(update(raw_payloads).where(raw_payloads.c.id == raw).values(status="projected"))

    def no_wire(*args, **kwargs):
        raise AssertionError("projection observation attempted upstream")

    collector = index_fixture.make_collector(engine, owner, licence, tmp_path, no_wire)
    # Keep this regression runnable on the preserved previous candidate to prove the old red.
    observe = getattr(collector, "_observe_projection", None)
    if observe is not None:
        with reader.connect() as conn:
            stamp = select(raw_payloads.c.index_projected_at).where(raw_payloads.c.id == raw)
            assert conn.scalar(stamp) is None
        observe(BENCHMARK, raw)
        with reader.connect() as conn:
            assert conn.scalar(stamp) > CUTOFF
    with engine.begin() as conn:
        regenerated = service.build(conn, owner, DAY, GENERATED)
        old_body = conn.scalar(select(daily_reports.c.body).where(daily_reports.c.id == old_id))
    result = report(reader, owner, settings)
    assert feature(result) is None, "late committed projection leaked into earlier F50 report cutoff"
    assert result == first_report == old_body and regenerated == old_id
    print("raw_before_cutoff=true projection_committed_after_cutoff=true f50=null archive_identical=true")
