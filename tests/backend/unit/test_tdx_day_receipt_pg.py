"""The recovery receipt uses the server outcome, including a lost client acknowledgement."""

import importlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from app.marketdata.daily_bars import (
    DailyBarsResult,
    IndexDailyProjection,
    upsert_daily_bars,
)
from sqlalchemy import create_engine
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
