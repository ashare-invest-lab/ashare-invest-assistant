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
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url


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
