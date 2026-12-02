"""Synthetic M2/M7 evidence through the shared egress and an isolated PostgreSQL."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import CheckConstraint, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.unit.test_minute_bars_today import LICENCE, USER, block_live_io, fake_cli_egress
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.horizon import horizon_input_versions
from app.db.tables.market import (
    daily_bars,
    ex_rights_events,
    raw_payloads,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.users import users
from app.ingest import egress
from app.ingest.adjusted_history import AdjustedHistorySource, _sync_factors, history_pages
from app.marketdata.adjusted_history import compare_event, qfq_close

CODE = "999991.SH"
D12, D15, D16 = (date(2026, 6, n) for n in (12, 15, 16))


@pytest.fixture(autouse=True)
def isolated_transport(monkeypatch, tmp_path):
    block_live_io(monkeypatch, tmp_path)


def at(day, hour=9):
    return datetime(2026, 6, day, hour, 45, tzinfo=UTC)


def bar(day, price):
    return dict(
        t=day.isoformat(),
        o=price,
        h=price,
        l=price,
        c=price,
        pc=price,
        v=10,
        a=120,
        sf=0,
    )


def setup_source(engine, monkeypatch, tmp_path):
    fake = fake_cli_egress(monkeypatch, engine)
    clock = Mock(return_value=at(12))
    source = AdjustedHistorySource(
        engine,
        fake.core.return_value,
        USER,
        LICENCE,
        lambda: "fictional-material",
        clock,
        tmp_path / "STOP",
        tmp_path / "HALT",
        wait=Mock(side_effect=AssertionError("unexpected deferral")),
    )
    return source, fake.transport, clock


def seed(engine, prices=((D12, 12), (D15, 6))):
    with engine.begin() as conn:
        conn.execute(
            pg_insert(users).values(
                id=USER, username="fictional_adjusted", role="user",
                status="approved", password_hash="x",
            ).on_conflict_do_nothing(index_elements=[users.c.id])
        )
        conn.execute(
            pg_insert(user_data_licences).values(
                id=LICENCE, user_id=USER, provider="mairui", ciphertext=b"x",
                seal_key_version=1, licence_hmac=b"y", tier="free", status="active",
            ).on_conflict_do_nothing(index_elements=[user_data_licences.c.id])
        )
        for day, price in prices:
            conn.execute(insert(trading_calendar).values(date=day, is_open=True))
            conn.execute(
                insert(daily_bars).values(
                    code=CODE,
                    trade_date=day,
                    adj_type="none",
                    close=price,
                    source="mairui",
                    source_licence_id=LICENCE,
                    fetched_at=at(day.day, 8),
                )
            )



OWNER = USER


def _base(engine) -> None:
    seed(engine)
    with engine.begin() as conn:
        for day in (D12, D15):
            conn.execute(
                insert(daily_bars).values(
                    code=CODE, trade_date=day, adj_type="hfq", close=12,
                    source="mairui", source_licence_id=LICENCE, fetched_at=at(day.day, 8),
                )
            )
        raw = conn.execute(
            insert(raw_payloads).values(
                endpoint="/hscp/jnfh/{code}/", params_hash="a" * 64,
                body={"synthetic": True}, body_hash="b" * 64,
            ).returning(raw_payloads.c.id)
        ).scalar_one()
        conn.execute(
            insert(ex_rights_events).values(
                code=CODE, ex_date=D15, source="mairui_jnfh", announced_on=D16,
                source_licence_id=LICENCE, raw_payload_id=raw, snapshot_sha256="c" * 64,
                registered_at=at(15, 10), cash_per_share=0, rights_price=0,
                bonus_ratio=1, rights_ratio=0,
            )
        )


def test_history_page_bounds_and_stop(isolated_pg, monkeypatch, tmp_path):
    source, wire, _ = setup_source(isolated_pg, monkeypatch, tmp_path)
    seed(isolated_pg)
    with isolated_pg.connect() as conn:
        assert list(history_pages(conn, D12, D16, page_days=1)) == [(D12,), (D15,)]
    (tmp_path / "STOP").touch()
    from app.ingest.egress import EgressDenied

    with pytest.raises(EgressDenied):
        source.hfq(CODE, (D12,))
    wire.assert_not_called()


def test_window_defers_unsent_page_until_close_slot_ends(isolated_pg, monkeypatch, tmp_path):
    # Keep the real PG lease, market window and charged-at-wire counters for this page.
    real_egress = {k: getattr(egress, k) for k in ("single_egress", "_lease_is_valid", "time")}
    real_pacing = {k: getattr(egress.pacing, k) for k in ("pause", "reserve", "mark_wire", "settle")}
    source, wire, clock = setup_source(isolated_pg, monkeypatch, tmp_path)
    for k, fn in real_egress.items():
        monkeypatch.setattr(egress, k, fn)
    for k, fn in real_pacing.items():
        monkeypatch.setattr(egress.pacing, k, fn)
    seed(isolated_pg)
    until = at(12)
    clock.return_value = until - timedelta(minutes=45)  # Beijing 17:00 on an open day
    wire.return_value = (200, [bar(D12, 12)])

    def advance(seconds):
        assert seconds == 45 * 60
        wire.assert_not_called()
        source.core.complete.assert_not_called()
        assert not source.halt.exists()
        with isolated_pg.begin() as conn:
            lock = func.pg_try_advisory_xact_lock(func.hashtext("ingest:single-egress"))
            assert conn.scalar(select(lock))
            for table in (mairui_egress_limits, ingest_request_log, raw_payloads):
                assert conn.scalar(select(func.count()).select_from(table)) == 0
        clock.return_value += timedelta(seconds=seconds)

    wait = Mock(side_effect=advance)
    assert replace(source, wait=wait).hfq(CODE, (D12,)).covered == 1
    wait.assert_called_once_with(2700)
    wire.assert_called_once()
    assert clock() == until
    assert wire.call_args.args[2] == "?st=20260612&et=20260612"
    with isolated_pg.connect() as conn:
        rows = conn.execute(select(mairui_egress_limits.c.scope, mairui_egress_limits.c.http_attempts))
        assert {row.scope: row.http_attempts for row in rows} == {
            "provider": 1, "history": 1, f"licence:{LICENCE}": 1,
        }
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 1
    assert not source.halt.exists()


@pytest.mark.parametrize(
    ("reason", "seconds"),
    [("shared_pause", 17), ("shared_rate_limited", 3), ("shared_limiter_unavailable", None)],
)
def test_dividend_page_retries_unsent_shared_denials(
    isolated_pg, monkeypatch, tmp_path, reason, seconds,
):
    source, wire, clock = setup_source(isolated_pg, monkeypatch, tmp_path)
    wire.return_value = (200, [])
    now = clock()
    until = now + timedelta(seconds=seconds) if seconds is not None else None
    real_get = egress.mairui_get
    calls = 0

    def get(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise egress.EgressDenied(reason, until=until)
        return real_get(**kwargs)

    def advance(delay):
        wire.assert_not_called()
        assert not source.halt.exists()
        clock.return_value += timedelta(seconds=delay)

    monkeypatch.setattr(egress, "mairui_get", get)
    wait = Mock(side_effect=advance)
    assert replace(source, wait=wait).dividends(CODE).received == 0
    wait.assert_called_once_with(seconds if seconds is not None else 60)
    wire.assert_called_once()
    assert calls == 2


def test_full_then_rolling_weekly_receipt(isolated_pg, monkeypatch, tmp_path):
    source, wire, clock = setup_source(isolated_pg, monkeypatch, tmp_path)
    seed(isolated_pg)
    clock.return_value = at(15, 9)
    wire.side_effect = [
        (200, [bar(D12, 12), bar(D15, 12)]),
        (200, []),
        (200, [bar(D15, 12)]),
        (200, [bar(D15, 12)]),
        (200, []),
    ]
    assert [p.covered for p in source.sync(CODE, D12, D15)] == [2, 0]
    assert [p.covered for p in source.sync(CODE, D15, D15)] == [1]
    clock.return_value = at(22)
    assert [p.covered for p in source.sync(CODE, D15, D15)] == [1, 0]
    paths = [call.args[0] for call in wire.call_args_list]
    assert paths.count(f"/hscp/jnfh/{CODE[:6]}/") == 2
    assert paths.count(f"/hsstock/history/{CODE}/d/b/") == 3
    assert wire.call_args_list[0].args[2] == "?st=20260612&et=20260615"


def test_no_cross_licence_or_invalid_body(isolated_pg, monkeypatch, tmp_path):
    from app.ingest.daily_lists import DailyHaltError

    source, wire, clock = setup_source(isolated_pg, monkeypatch, tmp_path)
    seed(isolated_pg)
    clock.return_value = at(15)
    wire.return_value = (200, [bar(D15, 12)])
    second = UUID(int=3)
    source.core.licences[second] = SimpleNamespace(bucket=SimpleNamespace(per_minute=60))
    other = replace(source, licence_id=second)
    assert other.hfq(CODE, (D15,)).missing == (D15,)
    with isolated_pg.connect() as conn:
        assert qfq_close(conn, CODE, LICENCE, D15, D15, at(15)) is None
    wire.return_value = (200, [dict(bar(D15, 12), c=-1)])
    with pytest.raises(DailyHaltError):
        source.hfq(CODE, (D15,))
    wire.return_value = (200, [{"message": "fictional-material"}])
    with pytest.raises(DailyHaltError, match="credential_echo_rejected"):
        source.dividends(CODE)
    with isolated_pg.connect() as conn:
        assert len(conn.execute(select(raw_payloads)).all()) == 2
    assert wire.call_count == 3


def test_migrated_adjustment_shape(isolated_pg):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from app.db.base import metadata

    with isolated_pg.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"include_schemas": True})
        assert not [d for d in compare_metadata(ctx, metadata) if d[0] == "add_table"]
        assert conn.scalar(select(func.to_regclass("market.adj_factors"))) is None
        assert conn.scalar(select(func.to_regclass("market.adj_factor_versions"))) is None


def test_short_page_defers_tail_and_reports_gap(isolated_pg, monkeypatch, tmp_path):
    source, wire, clock = setup_source(isolated_pg, monkeypatch, tmp_path)
    seed(isolated_pg, [(D12, 12), (D15, 6), (D16, 7)])
    clock.return_value = at(16)
    wire.side_effect = [(200, [bar(D12, 12)]), (200, [])]
    first, weekly = source.sync(CODE, D12, D16, page_days=2)
    assert (first.received, first.covered, first.missing, first.deferred) == (
        1,
        1,
        (D15,),
        (D16,),
    )
    assert weekly.received == 0
    assert wire.call_count == 2


def test_price_uses_visible_raw_and_no_double_cash(isolated_pg):
    engine = isolated_pg
    seed(engine)
    with engine.begin() as conn:
        conn.execute(update(daily_bars).where(daily_bars.c.adj_type == "none").values(close=10))
        conn.execute(insert(daily_bars).values(
            code=CODE, trade_date=D12, adj_type="hfq", close=18, source="mairui",
            source_licence_id=LICENCE, fetched_at=at(12, 8),
        ))
        conn.execute(insert(daily_bars).values(
            code=CODE, trade_date=D15, adj_type="hfq", close=20, source="mairui",
            source_licence_id=LICENCE, fetched_at=at(15, 8),
        ))
        raw = conn.execute(insert(raw_payloads).values(
            endpoint="/hscp/jnfh/{code}/", params_hash="a" * 64,
            body={"synthetic": True}, body_hash="b" * 64,
        ).returning(raw_payloads.c.id)).scalar_one()
        conn.execute(insert(ex_rights_events).values(
            code=CODE, ex_date=D15, source="mairui_jnfh", announced_on=D12,
            source_licence_id=LICENCE, raw_payload_id=raw, snapshot_sha256="c" * 64,
            registered_at=at(15, 9), cash_per_share=1, rights_price=0,
            bonus_ratio=0, rights_ratio=0,
        ))
        _sync_factors(conn, user_id=USER, licence_id=LICENCE, code=CODE, seen=at(15, 10))
    with engine.connect() as conn:
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(16)) == Decimal(9)
        comparison = compare_event(conn, CODE, LICENCE, D15, at(16))
        assert [(x.implied, x.reference, x.matches) for x in comparison] == [
            (Decimal(9), Decimal(9), True)
        ]
    with engine.begin() as conn:
        conn.execute(update(daily_bars).where(
            daily_bars.c.trade_date == D12, daily_bars.c.adj_type == "none"
        ).values(close=20))
        _sync_factors(conn, user_id=USER, licence_id=LICENCE, code=CODE, seen=at(16, 18))
    with engine.connect() as conn:
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(16)) == Decimal(9)


def test_compare_event_requires_previous_open_day_raw(isolated_pg):
    engine = isolated_pg
    seed(engine)
    with engine.begin() as conn:
        conn.execute(delete(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == D15
        ))
        conn.execute(insert(trading_calendar).values(date=D16, is_open=True))
        raw = conn.execute(insert(raw_payloads).values(
            endpoint="/hscp/jnfh/{code}/", params_hash="a" * 64,
            body={"synthetic": True}, body_hash="b" * 64,
        ).returning(raw_payloads.c.id)).scalar_one()
        conn.execute(insert(ex_rights_events).values(
            code=CODE, ex_date=D16, source="mairui_jnfh", announced_on=D12,
            source_licence_id=LICENCE, raw_payload_id=raw, snapshot_sha256="c" * 64,
            registered_at=at(15, 9), cash_per_share=1, rights_price=0,
            bonus_ratio=0, rights_ratio=0,
        ))
        _sync_factors(conn, user_id=USER, licence_id=LICENCE, code=CODE, seen=at(15, 10))
    with engine.connect() as conn:
        assert compare_event(conn, CODE, LICENCE, D16, at(16)) == []
from datetime import date
from decimal import Decimal

from sqlalchemy import insert, select, update
from app.db.tables.market import daily_bars, ex_rights_events, trading_calendar
from app.ingest.adjusted_history import _sync_factors
from app.marketdata.adjusted_history import qfq_close, compare_event
from tests.backend.unit.test_adjusted_history_pg import (
    CODE, D12, D15, LICENCE, OWNER, _base, at, isolated_pg,
)

D16 = date(2026, 6, 16)


def sync(conn, stamp):
    _sync_factors(conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=stamp)


def old_price(conn, at_time):
    return qfq_close(conn, CODE, LICENCE, D12, D15, at_time)


def test_old_price_after_one_more_open_day(isolated_pg):
    _base(isolated_pg)
    with isolated_pg.begin() as conn:
        sync(conn, at(16, 9))
        before = old_price(conn, at(16, 10))
        conn.execute(insert(trading_calendar).values(date=D16, is_open=True))
        for mode, close in (("none", 6), ("hfq", 12)):
            conn.execute(insert(daily_bars).values(code=CODE, trade_date=D16, adj_type=mode,
                close=close, source="mairui", source_licence_id=LICENCE, fetched_at=at(16, 12)))
        sync(conn, at(16, 12))
        historical = old_price(conn, at(16, 10))
        after = old_price(conn, at(16, 13))
        extended = qfq_close(conn, CODE, LICENCE, D12, D16, at(16, 13))
        print("NEXT-DAY before/historical/after/extended", before, historical, after, extended)
        assert (before, historical, after, extended) == (Decimal(6),) * 4


def test_later_received_dividend_snapshot_leaves_old_cutoff_alone(isolated_pg):
    _base(isolated_pg)
    with isolated_pg.begin() as conn:
        sync(conn, at(16, 9))
        before = old_price(conn, at(16, 10))
        previous = conn.execute(select(ex_rights_events)).mappings().one()
        revised = dict(previous)
        revised.update(snapshot_sha256="d" * 64, registered_at=at(17, 12), cash_per_share=1)
        conn.execute(insert(ex_rights_events).values(**revised))
        sync(conn, at(17, 12))
        after = old_price(conn, at(16, 10))
        count = len(compare_event(conn, CODE, LICENCE, D15, at(16, 10)))
        print("UNCHANGED-CUTOFF before/after/event-count", before, after, count)
        assert before == after == Decimal(6)
        assert count == 1


def test_return_to_an_earlier_raw_price_is_a_later_revision(isolated_pg):
    _base(isolated_pg)
    with isolated_pg.begin() as conn:
        sync(conn, at(16, 9))
        values = [old_price(conn, at(16, 10))]
        for day, raw in ((17, 12), (18, 6)):
            conn.execute(update(daily_bars).where(daily_bars.c.code == CODE,
                daily_bars.c.adj_type == "none", daily_bars.c.trade_date == D12)
                .values(close=raw, fetched_at=at(day, 9)))
            sync(conn, at(day, 9))
            values.append(old_price(conn, at(day, 10)))
        print("RAW-REVERSION adjusted-series", *values)
        assert values == [Decimal(6)] * 3
