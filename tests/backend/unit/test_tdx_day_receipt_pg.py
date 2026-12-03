"""The recovery receipt uses the server outcome, including a lost client acknowledgement."""

import importlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from app.db.tables.market import daily_bars
from app.marketdata.daily_bars import (
    DailyBar,
    DailyBarsResult,
    IndexDailyProjection,
    upsert_daily_bars,
)
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.engine import make_url

from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    pg_engine as pg_engine,  # noqa: PLC0414 -- register the shared isolated PG fixture
)
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    seed_security,
)


def test_off_package_proof_requires_eligible_licensed_no_price_suspension(
    pg_engine, monkeypatch
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts/offline"))
    register = importlib.import_module("register_tdx_day")
    selected, suspended, priced, index, unknown = (f"99999{n}.SH" for n in range(1, 6))
    day = datetime(2026, 8, 7, tzinfo=UTC).date()
    with pg_engine.begin() as conn:
        for code in (selected, suspended, priced, index, unknown):
            seed_security(conn, code, "index" if code == index else "stock")
            conn.execute(insert(daily_bars).values(
                code=code, trade_date=day, adj_type="none", source="mairui",
                source_licence_id=UUID(int=752), close=10 if code == priced else None,
                is_suspended=None if code == unknown else True,
            ))
        proof = register.suspended_outside(conn, day, [selected])
        assert set(proof) == {register.stable_hash(suspended)}
        other_day = day + timedelta(days=3)
        assert register.suspended_outside(conn, other_day, [selected]) == {}
        for changes in ({"volume": 1}, {"amount": 1}, {"open": 1}, {"source_licence_id": None}):
            with conn.begin_nested() as transaction:
                conn.execute(update(daily_bars).where(daily_bars.c.code == suspended).values(**changes))
                assert register.suspended_outside(conn, day, [selected]) == {}
                transaction.rollback()
        conn.execute(update(daily_bars).where(daily_bars.c.code == suspended).values(pre_close=9))
        changed = register.suspended_outside(conn, day, [selected])
        assert set(changed) == set(proof) and changed != proof


def test_aborted_first_apply_rechecks_new_off_package_licensed_price(
    pg_engine, monkeypatch, tmp_path
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts/offline"))
    register = importlib.import_module("register_tdx_day")
    seen = datetime(2025, 8, 7, 12, tzinfo=UTC)
    day = seen.date()
    code = "999991.SH"
    price = Decimal(5)
    bar = DailyBar(code, day, "none", price, price, price, price, None, price, price, None)
    digest = "a" * 64
    with pg_engine.connect() as aborted:
        xid = aborted.exec_driver_sql("select pg_current_xact_id()::text").scalar_one()
        aborted.rollback()
    with pg_engine.connect() as conn:
        # The test database is disposable; connection close rolls back all grants and fixtures.
        conn.exec_driver_sql("""
            DO $$ BEGIN
              IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='aia_ingest') THEN
                CREATE ROLE aia_ingest;
              END IF;
            END $$""")
        conn.exec_driver_sql("GRANT USAGE ON SCHEMA market TO aia_ingest")
        conn.exec_driver_sql("GRANT SELECT ON ALL TABLES IN SCHEMA market TO aia_ingest")
        conn.exec_driver_sql("GRANT INSERT,DELETE ON market.daily_bars TO aia_ingest")
        conn.exec_driver_sql(
            "INSERT INTO market.trading_calendar(date,is_open) VALUES (%s,true)", (day,)
        )
        seed_security(conn, code, "stock")
        seed_security(conn, "999992.SH", "stock")
        conn.execute(insert(daily_bars).values(
            code="999992.SH", trade_date=day, adj_type="none", source="mairui",
            source_licence_id=UUID(int=752), close=price,
        ))
        conn.exec_driver_sql("SET LOCAL ROLE aia_ingest")
        register.append_event(tmp_path, day, [], {
            "snapshot": digest, "day": str(day), "listed": register.stable_hash([code]),
            "owned": {}, "preserved_owned": {}, "first_seen": seen.isoformat(),
            "action": "apply", "verified": False, "xid": xid, "db": register.tx_scope(conn),
        })
        for mode in ("preview", "recover"):
            with pytest.raises(register.ref.Refused, match="owned_intersection"):
                register.register(conn, {code: bar}, day=day, digest=digest, directory=tmp_path,
                                  mode=mode, expected=1, original=0)
        assert len(register.journal(tmp_path, day)) == 1
        assert conn.exec_driver_sql("SELECT count(*) FROM market.daily_bars").scalar_one() == 1


def test_carried_prices_and_unrelated_instruments_are_preserved_separately(
    pg_engine, monkeypatch
):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts/offline"))
    register = importlib.import_module("register_tdx_day")
    day = datetime(2025, 8, 7, tzinfo=UTC).date()
    selected, carried, bj, cdr, missing = (
        "999991.SH", "999992.SH", "999993.BJ", "999994.SH", "999995.SH"
    )
    with pg_engine.begin() as conn:
        for code, kind in ((selected,"stock"), (carried,"stock"), (bj,"stock"), (cdr,"cdr")):
            seed_security(conn, code, kind)
        for code in (carried, bj, cdr, missing):
            conn.execute(insert(daily_bars).values(
                code=code, trade_date=day, adj_type="none", source="mairui",
                source_licence_id=UUID(int=752), open=7, high=7, low=7, close=7,
                pre_close=7, volume=0, amount=0, is_suspended=code == carried,
            ))
        proof = register.suspended_outside(conn, day, [selected])
        assert set(proof) == {register.stable_hash(carried)}
        assert set(register.other_instruments(conn, day, [selected])) == {
            register.stable_hash(bj), register.stable_hash(cdr),
        }
        for change in ({"is_suspended": False}, {"pre_close": None}, {"high": 8},
                       {"close": 6}, {"amount": None}, {"volume": 1}):
            with conn.begin_nested() as transaction:
                conn.execute(update(daily_bars).where(daily_bars.c.code == carried).values(**change))
                assert register.suspended_outside(conn, day, [selected]) == {}
                transaction.rollback()
        # The missing master stays in the global official total but in neither allowed group.
        with pytest.raises(register.ref.Refused, match="owned_intersection"):
            register.check_first_write(conn, day, {}, proof | register.other_instruments(
                conn, day, [selected]), 0, 3)


def test_index_projection_cannot_be_mixed_into_tdx_withdrawal(pg_url: str) -> None:
    engine = create_engine(make_url(pg_url).set(drivername="postgresql+psycopg"))
    try:
        with (
            engine.begin() as conn,
            pytest.raises(ValueError, match="local_withdrawal_scope"),
        ):
            upsert_daily_bars(
                conn,
                DailyBarsResult(),
                source="tdx_local",
                licence_id=None,
                fetched_at=datetime.now(UTC),
                index_projection=IndexDailyProjection(()),
                withdraw_local=True,
            )
    finally:
        engine.dispose()


def test_withdraw_only_matching_public_bar_from_original_receipt(pg_url: str) -> None:
    engine = create_engine(make_url(pg_url).set(drivername="postgresql+psycopg"))
    seen = datetime(2026, 12, 3, 11, tzinfo=UTC)
    later = seen + timedelta(minutes=1)
    price = Decimal(5)
    match = DailyBar(
        "999991.SH", seen.date(), "none", price, price, price, price, None,
        Decimal(100), Decimal(500), None,
    )
    owned, newer, changed, unrelated = (
        replace(match, code=f"99999{i}.SH") for i in range(2, 6)
    )
    licence = UUID(int=752)
    try:
        with engine.begin() as conn:
            conn = conn.execution_options(schema_translate_map={"market": "pg_temp"})
            daily_bars.create(conn)
            original = DailyBarsResult(bars=(match, owned, changed, unrelated))
            assert upsert_daily_bars(
                conn, original, source="tdx_local", licence_id=None, fetched_at=seen,
            ).inserted == 4
            assert upsert_daily_bars(
                conn, DailyBarsResult(bars=(newer,)), source="tdx_local",
                licence_id=None, fetched_at=later,
            ).inserted == 1
            audit: list[dict[str, object]] = []
            assert upsert_daily_bars(
                conn, DailyBarsResult(bars=(owned,)), source="mairui", licence_id=licence,
                fetched_at=later, local_reference_only=True, reconcile_sink=audit.append,
            ).replaced == 1
            with pytest.raises(ValueError, match="local_withdrawal_scope"):
                upsert_daily_bars(
                    conn, DailyBarsResult(bars=(replace(match, pre_close=price),)),
                    source="tdx_local", licence_id=None, fetched_at=seen, withdraw_local=True,
                )
            query = select(daily_bars).order_by(daily_bars.c.code)
            before = conn.execute(query).mappings().all()
            assert len(before) == 5
            assert before[1]["source"] == "mairui" and before[1]["source_licence_id"] == licence
            assert before[2]["fetched_at"] == later
            candidates = DailyBarsResult(bars=(match, owned, newer, replace(changed, amount=price)))
            for expected in (1, 0):
                assert upsert_daily_bars(
                    conn, candidates, source="tdx_local", licence_id=None,
                    fetched_at=seen, withdraw_local=True,
                ).withdrawn == expected
                assert conn.execute(query).mappings().all() == before[1:]
    finally:
        engine.dispose()


def test_xid_status_after_commit_rollback_and_changed_instance(
    pg_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[3] / "scripts/offline")
    )
    register = importlib.import_module("register_tdx_day")
    engine = create_engine(make_url(pg_url).set(drivername="postgresql+psycopg"))
    try:
        with engine.connect() as writer, engine.connect() as reader:
            for commit, expected in [(False, "aborted"), (True, "committed")]:
                tx = writer.begin()
                intent = {
                    "db": register.tx_scope(writer),
                    "verified": False,
                    "xid": writer.exec_driver_sql(
                        "SELECT pg_current_xact_id()::text"
                    ).scalar_one(),
                }
                assert register.transaction_status(reader, intent) == "in progress"
                if commit:
                    tx.commit()
                else:
                    tx.rollback()
                assert register.transaction_status(reader, intent) == expected
                foreign = {"database": ["copy"], "started": intent["db"]["started"]}
                assert (
                    register.transaction_status(
                        reader, {**intent, "verified": True, "db": foreign}
                    )
                    == "unknown"
                )
                assert (
                    register.transaction_status(reader, {**intent, "db": ["other"]})
                    == "unknown"
                )
    finally:
        engine.dispose()
