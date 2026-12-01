"""Fictional batch intents in a disposable PostgreSQL database, with no upstream I/O."""

# ruff: noqa: S101

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import Connection, Engine, insert

from app.cli import daily_bars_se1_batch as batch
from app.cli.daily_bars_se1 import StopPaths
from app.config import Settings
from app.db.tables.accounts import accounts
from app.db.tables.daily_bars import outbox
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.ingest import daily_bars, daily_lists, egress
from app.marketdata import daily_bars_recovery as recovery
from app.workers import jobs
from tests.backend.unit.test_daily_bars_se1_pg import (
    CODE,
    GRANT,
    LICENCE,
    NOW,
    OWNER,
    RECEIPT,
    _connect_db,
    _isolated_url,
    _seed,
)

DAY = recovery.DAY
OLD_DAY = dt.date(2026, 11, 18)
EXPECTED_SCOPE = recovery.digest(DAY, batch.TAG, {
    str(OWNER): {"codes": [CODE], "licence_id": str(LICENCE)},
})


def _insert_intent(
    conn: Connection,
    *,
    day: dt.date,
    batch_kind: str,
    outbox_status: str,
    run_status: str,
    stats: dict[str, object],
    window: int | None = None,
    attempted_at: dt.datetime | None = None,
    error_code: str | None = None,
) -> None:
    created = dt.datetime.combine(day, dt.time(10), dt.UTC)
    run_id = uuid.uuid4()
    key = f"{OWNER}:{day}:{window}:{batch_kind}:0"
    if "universe" in stats:
        key += f":universe={stats['universe']}:d={day:%Y%m%d}"
    conn.execute(insert(pipeline_runs).values(
        id=run_id, kind="daily_batch", step="daily_bars.fetch", run_date=day,
        status=run_status, stats={"user_id": str(OWNER), **stats}, started_at=created,
    ))
    conn.execute(insert(outbox).values(
        pipeline_run_id=run_id, kind="mairui_daily_bars", user_id=OWNER, trade_date=day,
        batch_kind=batch_kind, batch_seq=0, window_trading_days=window, idempotency_key=key,
        source_licence_id=LICENCE, receipt_id=RECEIPT, receipt_digest=GRANT.digest,
        status=outbox_status, created_at=created, attempted_at=attempted_at, error_code=error_code,
    ))


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    url = _isolated_url()
    if url is None:
        pytest.fail("AIA_TEST_DATABASE_URL 必须指向隔离 PostgreSQL 测试库", pytrace=False)
    try:
        admin = psycopg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False),
            connect_timeout=3, autocommit=True,
        )
    except psycopg.OperationalError:
        pytest.fail("隔离 PostgreSQL 测试库无法连接", pytrace=False)
    name = "se1_test_" + uuid.uuid4().hex
    db = sql.Identifier(name)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(db))
        try:
            engine = _connect_db(url, name)
            try:
                _seed(engine)
                with engine.begin() as conn:
                    for table in (accounts, securities, watchlist_items):
                        table.create(conn)
                    conn.execute(insert(trading_calendar), [
                        {"date": DAY, "is_open": True}, {"date": OLD_DAY, "is_open": True},
                    ])
                    conn.execute(insert(securities).values(
                        code=CODE, type="stock", name="Fictional SE1 batch stock",
                        exchange="SH", listing_status="listed",
                    ))
                    conn.execute(insert(watchlist_items).values(user_id=OWNER, security_code=CODE))
                    _insert_intent(
                        conn, day=DAY, batch_kind="daily", outbox_status="pending",
                        run_status="running", stats={},
                    )
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(db))


@pytest.fixture
def check_batch(
    pg_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Callable[[bool, str | None], None]:
    ledger, receipts = tmp_path / "ledger", tmp_path / "receipts"
    ledger.mkdir()
    stops = StopPaths(tmp_path / "STOP", tmp_path / "shared-halt", tmp_path / "routine-halt")
    monkeypatch.setattr(daily_bars, "HALT", tmp_path / "listed-halt")
    monkeypatch.setattr(daily_bars, "read_daily_bars_grant", Mock(return_value=GRANT))
    monkeypatch.setattr(daily_lists, "credential", Mock(return_value="fictional placeholder"))
    monkeypatch.setattr(jobs, "_redis", Mock(return_value=Mock(**{"exists.return_value": 0})))
    send = Mock(side_effect=AssertionError("unexpected upstream call in PG test"))
    monkeypatch.setattr(egress, "mairui_get", send)

    def check(apply: bool, refusal: str | None) -> None:
        args = ["--trade-date", DAY.isoformat(), "--receipt-dir", str(receipts)]
        if apply:
            args += ["--apply", "--approved-scope", EXPECTED_SCOPE, "--max-calls", "1"]
        status = batch.main(
            args, engine=pg_engine, settings=Settings(_env_file=None, daily_bars_source="mairui"),
            clock=lambda: NOW, stops=stops, ledger_root=ledger,
        )
        output = capsys.readouterr().out.splitlines()
        if refusal is None:
            assert status == 0, output
            assert output == [
                f"dry-run owners=1 targets=1 digest={EXPECTED_SCOPE} estimated_calls=1 sent=0",
            ]
        else:
            assert (status, output) == (
                1, (["sent=0 codes="] if apply else []) + [f"refused: {refusal}"],
            )
        send.assert_not_called()
        assert list(ledger.iterdir()) == []
        assert not receipts.exists()

    return check


@pytest.mark.parametrize("apply", [False, True], ids=["dry-run", "apply"])
def test_listed_db_halt_blocks_batch(
    pg_engine: Engine, check_batch: Callable[[bool, str | None], None], *, apply: bool,
) -> None:
    with pg_engine.begin() as conn:
        _insert_intent(
            conn, day=OLD_DAY, batch_kind="backfill", outbox_status="halted",
            run_status="failed", stats={"universe": "listed_sh_sz"}, window=1,
            attempted_at=dt.datetime.combine(OLD_DAY, dt.time(10), dt.UTC),
            error_code="daily_bars_upstream_halted",
        )
    check_batch(apply, "listed_db_halt_present")


@pytest.mark.parametrize("apply", [False, True], ids=["dry-run", "apply"])
@pytest.mark.parametrize("reserved", [1, 2], ids=["already-attempted", "unknown-ledger"])
def test_prior_outbox_blocks_batch(
    pg_engine: Engine, check_batch: Callable[[bool, str | None], None], *,
    apply: bool, reserved: int,
) -> None:
    known = reserved == 1
    with pg_engine.begin() as conn:
        _insert_intent(
            conn, day=DAY, batch_kind="backfill", outbox_status="done", run_status="ok", window=1,
            stats={"plan": [[CODE, DAY.isoformat(), DAY.isoformat()]], "reserved": reserved},
            attempted_at=NOW - dt.timedelta(minutes=30),
        )
        assert recovery.prior_attempts(conn, OWNER, DAY) == ({CODE} if known else None)
    check_batch(apply, "already_attempted" if known else "prior_outbox_unknown")


def test_dry_run_without_halt_or_prior_attempt(
    check_batch: Callable[[bool, str | None], None],
) -> None:
    check_batch(False, None)
