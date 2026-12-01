"""Synthetic M2/M7 evidence through the shared egress and an isolated PostgreSQL."""

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import CheckConstraint, insert, select

from tests.backend.unit.test_minute_bars_today import block_live_io, fake_cli_egress
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

from app.db.tables.market import (
    adj_factor_versions,
    daily_bars,
    ex_rights_events,
    raw_payloads,
    trading_calendar,
)
from app.ingest.adjusted_history import AdjustedHistorySource, history_pages
from app.marketdata.adjusted_history import compare_event, qfq_close

CODE = "999991.SH"
LICENCE = UUID(int=1)
D12, D15, D16 = (date(2026, 6, n) for n in (12, 15, 16))


@pytest.fixture(autouse=True)
def isolated_transport(monkeypatch, tmp_path):
    block_live_io(monkeypatch, tmp_path)


def at(day, hour=9):
    return datetime(2026, 6, day, hour, tzinfo=UTC)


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
        UUID(int=2),
        LICENCE,
        lambda: "fictional-material",
        clock,
        tmp_path / "STOP",
        tmp_path / "HALT",
    )
    return source, fake.transport, clock


def seed(engine, prices=((D12, 12), (D15, 6))):
    with engine.begin() as conn:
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


def test_factor_versions_and_visible_anchor(isolated_pg, monkeypatch, tmp_path):
    engine = isolated_pg
    source, wire, clock = setup_source(engine, monkeypatch, tmp_path)
    seed(engine)
    for day, hour, price in [
        (12, 9, 12),
        (15, 9, 12),
        (15, 10, 15),
        (15, 11, 15),
        (16, 9, 12),
    ]:
        clock.return_value = at(day, hour)
        trading_day = D12 if day == 12 else D15
        wire.return_value = (200, [bar(trading_day, price)])
        source.hfq(CODE, (trading_day,))
    seed(engine, [(D16, 7)])
    wire.return_value = (200, [bar(D16, 14)])
    source.hfq(CODE, (D16,))
    with engine.connect() as conn:
        assert qfq_close(conn, CODE, LICENCE, D12, D12, at(12)) == 12
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(15, 9)) == 6
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(15, 11)) == Decimal("4.8")
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(16)) == 6
        assert qfq_close(conn, CODE, LICENCE, D12, D16, at(16)) == 6
        assert qfq_close(conn, CODE, LICENCE, D16, D16, at(16)) == 7
        assert qfq_close(conn, CODE, UUID(int=7), D12, D15, at(16)) is None
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(12)) is None
        assert len(conn.execute(select(raw_payloads)).all()) == 6
        assert len(conn.execute(select(daily_bars)).all()) == 6
        versions = conn.execute(
            select(adj_factor_versions.c.first_seen_at, adj_factor_versions.c.factor)
            .where(adj_factor_versions.c.trade_date == D15)
            .order_by(adj_factor_versions.c.first_seen_at)
        ).all()
        assert versions == [(at(15, 9), 2), (at(15, 10), Decimal("2.5")), (at(16), 2)]
    assert wire.call_count == 6


def test_event_visibility_and_cent_boundary(isolated_pg, monkeypatch, tmp_path, capsys):
    engine = isolated_pg
    source, wire, clock = setup_source(engine, monkeypatch, tmp_path)
    seed(engine)
    for day in (D12, D15):
        clock.return_value = at(day.day)
        wire.return_value = (200, [bar(day, 12)])
        source.hfq(CODE, (day,))
    with engine.begin() as conn:
        conn.execute(
            insert(ex_rights_events).values(
                code=CODE,
                ex_date=D15,
                source="tdx_gbbq",
                snapshot_sha256="a" * 64,
                registered_at=at(15),
                cash_per_share=".02",
                rights_price=0,
                bonus_ratio=1,
                rights_ratio=0,
            )
        )
    wire.return_value = (
        200,
        [
            dict(
                sdate="2026-06-16",
                cdate="2026-06-15",
                give="10",
                change="0",
                send=".4",
                line="实施",
            )
        ],
    )
    source.dividends(CODE)
    with engine.connect() as conn:
        as15 = compare_event(conn, CODE, LICENCE, D15, at(15))
        assert [(x.source, x.reference, x.matches) for x in as15] == [
            ("tdx_gbbq", Decimal("5.99"), True)
        ]
        as16 = compare_event(conn, CODE, LICENCE, D15, at(16))
        assert {x.source: (x.implied, x.reference, x.matches) for x in as16} == {
            "tdx_gbbq": (6, Decimal("5.99"), True),
            "mairui_jnfh": (6, Decimal("5.98"), False),
        }
        assert compare_event(conn, CODE, LICENCE, D15, at(12)) == []
    # A different gbbq snapshot is also preserved when the price mismatch exceeds one cent.
    with engine.begin() as conn:
        conn.execute(
            insert(ex_rights_events).values(
                code=CODE,
                ex_date=D15,
                source="tdx_gbbq",
                snapshot_sha256="b" * 64,
                registered_at=at(16),
                cash_per_share=".04",
                rights_price=0,
                bonus_ratio=1,
                rights_ratio=0,
            )
        )
    from app.cli import adj_factors_reconcile
    from app.cli.__main__ import main
    import json

    monkeypatch.setattr(adj_factors_reconcile, "engine_for", lambda _: engine)
    args = [
        "adj-factors-reconcile",
        "--code",
        CODE,
        "--licence-id",
        str(LICENCE),
        "--ex-date",
        D15.isoformat(),
        "--as-of",
    ]
    assert main([*args, at(15).isoformat()]) == 0
    assert len(json.loads(capsys.readouterr().out)["comparisons"]) == 1
    assert main([*args, at(16).isoformat()]) == 1
    compared = json.loads(capsys.readouterr().out)["comparisons"]
    assert [
        (x["snapshot_sha256"], Decimal(x["reference"]), x["matches"])
        for x in compared
        if x["source"] == "tdx_gbbq"
    ] == [("a" * 64, Decimal("5.99"), True), ("b" * 64, Decimal("5.98"), False)]
    assert main([*args, at(12).isoformat()]) == 2
    assert wire.call_count == 3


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
    from dataclasses import replace

    from app.ingest.daily_lists import DailyHaltError

    source, wire, clock = setup_source(isolated_pg, monkeypatch, tmp_path)
    seed(isolated_pg)
    clock.return_value = at(15)
    wire.return_value = (200, [bar(D15, 12)])
    other = replace(source, licence_id=UUID(int=3))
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


def test_migrated_adjustment_tables_match_metadata(isolated_pg):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import inspect

    from app.db.base import metadata

    tables = {"ex_rights_events", "adj_factors", "adj_factor_versions"}

    def include(obj, name, kind, reflected, compare_to):
        if kind == "table":
            return obj.schema == "market" and name in tables
        return True

    def include_name(name, kind, parents):
        if kind == "schema":
            return name == "market"
        if kind == "table":
            return name in tables
        return True

    with isolated_pg.connect() as conn:
        ctx = MigrationContext.configure(
            conn,
            opts={
                "include_schemas": True,
                "include_object": include,
                "include_name": include_name,
            },
        )
        assert compare_metadata(ctx, metadata) == []
        for name in tables:
            expected = metadata.tables[f"market.{name}"]
            actual = inspect(conn).get_check_constraints(name, schema="market")
            assert {c["name"] for c in actual} == {
                c.name for c in expected.constraints if isinstance(c, CheckConstraint)
            }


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
