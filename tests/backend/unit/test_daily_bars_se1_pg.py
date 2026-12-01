"""Fictional SE1 fixtures in a disposable DB on the existing 127.0.0.1:55432 service."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from decimal import Decimal
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import Engine, create_engine, insert, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from app.cli import daily_bars_se1 as se1
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import (
    data_licence_events,
    user_data_licence_holds,
    user_data_licences,
)
from app.db.tables.market import daily_bars as bars_table
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest import daily_bars, daily_lists, egress
from app.marketdata.daily_bars import upsert_daily_bars
from app.workers import jobs

DAY = dt.date(2026, 12, 1)
NOW = dt.datetime(2026, 12, 1, 10, tzinfo=dt.UTC)
CODE = "688000.SH"
CONCURRENT_CODE = "999991.SH"
OWNER, LICENCE, RECEIPT = (uuid.UUID(int=value) for value in (161, 162, 163))
GRANT = daily_bars.DailyBarsGrant(
    OWNER, LICENCE, RECEIPT, NOW - dt.timedelta(hours=1), NOW + dt.timedelta(hours=1),
    "fictional SE1 digest",
)
BODY = """[{"t":"2026-12-01","code":"688000.SH","o":10,"h":12,"l":9,"c":10.25,
"v":3.12,"a":3000,"sf":0}]"""


def _isolated_url() -> URL | None:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        return None
    try:
        url = make_url(preset)
    except (ArgumentError, ValueError):
        return None
    if url.get_backend_name() not in {"postgresql", "postgresql+psycopg"}:
        return None
    # Use the provided isolated test DSN only (box: 55432; CI: AIA_TEST_DATABASE_URL). Never start containers.
    return url.set(drivername="postgresql+psycopg")


def _connect_db(url: URL, name: str) -> Engine:
    if not re.fullmatch(r"se1_test_[0-9a-f]{32}", name):
        raise ValueError("invalid disposable SE1 test database name")
    return create_engine(url.set(database=name), connect_args={"connect_timeout": 3})


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    url = _isolated_url()
    if url is None:
        pytest.skip("AIA_TEST_DATABASE_URL 缺失或不是 PostgreSQL 测试库")
    try:
        admin = psycopg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False),
            connect_timeout=3, autocommit=True,
        )
    except psycopg.OperationalError:
        pytest.skip("隔离测试 PG 无法连接（未起容器）")
    name = "se1_test_" + uuid.uuid4().hex
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            engine = _connect_db(url, name)
            try:
                _seed(engine)
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def _seed(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA app"))
        conn.execute(text("CREATE SCHEMA market"))
        conn.execute(text("CREATE SCHEMA ops"))
        for table in (
            users, pipeline_runs, outbox, user_data_licences, user_data_licence_holds,
            data_licence_events, trading_calendar, bars_table,
        ):
            table.create(conn)
        conn.execute(text(
            "CREATE VIEW app.user_data_licence_status AS "
            "SELECT id, user_id, tier, status, expires_on, paused_until, deleted_at "
            "FROM app.user_data_licences"
        ))
        conn.execute(insert(users).values(
            id=OWNER, username="fictional_se1", role="user",
            password_hash="unusable",  # noqa: S106 - no valid hash or password in the fixture
            status="approved",
        ))
        conn.execute(insert(user_data_licences).values(
            id=LICENCE, user_id=OWNER, tier="free", status="active", seal_key_version=1,
            ciphertext=b"", licence_hmac=b"",  # Empty placeholders, never used for credential I/O.
        ))
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))


def _rendezvous(root: Path, phase: str) -> None:
    barrier = root / phase
    barrier.mkdir(exist_ok=True)
    (barrier / str(os.getpid())).touch()
    deadline = time.monotonic() + 10
    while len(list(barrier.iterdir())) < 2:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"second SE1 child did not reach {phase}")
        time.sleep(0.01)


def _run_child(name: str, root: Path, args: list[str]) -> int:
    url = _isolated_url()
    if url is None:
        raise ValueError("child requires the isolated SE1 test service")
    concurrent = args[0] == "--concurrent"
    if concurrent:
        args = args[1:]
    code = CONCURRENT_CODE if concurrent else CODE
    engine = _connect_db(url, name)
    default_dir = root / "ingest_state" / "daily-bars-se1"
    stops = se1.StopPaths(root / "stop", root / "shared_halt", root / "routine_halt")
    single_egress = egress.single_egress
    market_of = daily_bars.market_of

    def fixture_market(raw: str) -> str:
        # Keep the requested fictional code local to the concurrent subprocesses.
        return "SH" if raw == CONCURRENT_CODE[:6] else market_of(raw)

    @contextmanager
    def synchronized_egress(engine: Engine) -> Iterator[egress.EgressLease | None]:
        _rendezvous(root, "ready")
        with single_egress(engine) as lease:
            # Hold any acquired lease until both processes have tried the real PG lock.
            _rendezvous(root, "lock-tried")
            yield lease

    def wire(path: str, _value: str, query: str, *, decimal: bool) -> tuple[int, object]:
        assert (default_dir / se1.SENT).is_file()
        assert path == daily_bars.history_path(code)
        assert query == "?st=20261201&et=20261201"
        assert decimal
        with (root / "wire").open("a") as trace:
            trace.write(f"{os.getpid()}\n")
        return 200, json.loads(BODY.replace(CODE, code), parse_float=Decimal)

    try:
        with (
            ExitStack() as stack,
            patch.object(se1, "DEFAULT_RECEIPT_DIR", default_dir),
            patch.object(jobs, "_redis", return_value=Mock(**{"exists.return_value": 0})),
            patch.object(daily_bars, "read_daily_bars_grant", return_value=GRANT),
            patch.object(daily_lists, "credential", return_value="fictional placeholder"),
            patch.object(egress, "mairui_get", partial(egress.mairui_get, transport=wire)),
        ):
            if concurrent:
                stack.enter_context(patch.object(daily_bars, "market_of", fixture_market))
                stack.enter_context(patch.object(egress, "single_egress", synchronized_egress))
            return se1.main(
                args, engine=engine, settings=Settings(_env_file=None, daily_bars_source="mairui"),
                clock=lambda: NOW, stops=stops,
            )
    finally:
        engine.dispose()


@contextmanager
def _apply_process(
    engine: Engine, root: Path, out: Path, *, concurrent: bool = False,
) -> Iterator[subprocess.Popen[str]]:
    test_file = Path(__file__).resolve()
    backend = test_file.parents[3] / "src" / "backend"
    name = engine.url.database
    assert name is not None
    args = ["--concurrent"] if concurrent else []
    code = CONCURRENT_CODE if concurrent else CODE
    with subprocess.Popen(  # noqa: S603 - current interpreter and local test module only
        [sys.executable, str(test_file), name, str(root), *args,
         "--apply", "--code", code, "--trade-date", str(DAY), "--receipt-dir", str(out)],
        cwd=backend,
        env={
            "PYTHONPATH": str(backend),
            "AIA_TEST_DATABASE_URL": os.environ["AIA_TEST_DATABASE_URL"],
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()


def _apply_result(child: subprocess.Popen[str]) -> subprocess.CompletedProcess[str]:
    stdout, stderr = child.communicate(timeout=30)
    return subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)


def _apply_in_new_process(
    engine: Engine, root: Path, out: Path,
) -> subprocess.CompletedProcess[str]:
    with _apply_process(engine, root, out) as child:
        return _apply_result(child)


@pytest.mark.parametrize("fail_first_write", [False, True], ids=["committed", "replayed"])
def test_se1_durable_attempt_and_offline_replay(
    pg_engine: Engine, tmp_path: Path, *, fail_first_write: bool,
) -> None:
    if fail_first_write:
        with pg_engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE market.daily_bars ADD CONSTRAINT se1_reject CHECK (false)"
            ))

    with tempfile.TemporaryDirectory(dir=tmp_path) as directory:
        root = Path(directory)
        first_out, second_out = root / "first", root / "second"
        first = _apply_in_new_process(pg_engine, root, first_out)
        expected = "stage=upsert_daily_bars" if fail_first_write else "sent=1 eligible_rows=1"
        assert first.returncode == int(fail_first_write), first.stdout
        assert expected in first.stdout
        second = _apply_in_new_process(pg_engine, root, second_out)
        assert second.returncode == 1, second.stdout
        assert "already_attempted" in second.stdout
        assert len((root / "wire").read_text().splitlines()) == 1
        assert (root / "ingest_state" / "daily-bars-se1" / se1.SENT).is_file()
        assert (first_out / se1.SENT).is_file()
        assert not second_out.exists()
        assert not any((root / name).exists() for name in ("stop", "shared_halt", "routine_halt"))

        saved = (first_out / se1.RESPONSE).read_bytes()
        meta = json.loads((first_out / se1.RESPONSE_META).read_bytes())
        assert meta == {
            "code": CODE, "trade_date": str(DAY), "fetched_at": NOW.isoformat(),
            "sha256": hashlib.sha256(saved).hexdigest(),
        }
        code, day = meta["code"], dt.date.fromisoformat(meta["trade_date"])
        fetched_at = dt.datetime.fromisoformat(meta["fetched_at"])
        bars = daily_bars.parse_history(code, day, day, json.loads(saved, parse_float=Decimal))

        with pg_engine.begin() as conn:
            before = conn.execute(select(bars_table)).mappings().all()
            assert len(before) == (0 if fail_first_write else 1)
            if fail_first_write:
                conn.execute(text("ALTER TABLE market.daily_bars DROP CONSTRAINT se1_reject"))
            replay = upsert_daily_bars(
                conn, bars, source="mairui", licence_id=LICENCE, fetched_at=fetched_at,
            )
            assert (replay.inserted, replay.unchanged) == ((1, 0) if fail_first_write else (0, 1))
        with pg_engine.begin() as conn:
            retry = upsert_daily_bars(
                conn, bars, source="mairui", licence_id=LICENCE, fetched_at=fetched_at,
            )
            assert (retry.inserted, retry.unchanged, retry.conflicts) == (0, 1, 0)
            row = conn.execute(select(bars_table)).mappings().one()
            assert (row["code"], row["trade_date"], row["adj_type"]) == (CODE, DAY, "none")
            assert (row["close"], row["volume"]) == (Decimal("10.25"), 312)
            assert (row["source"], row["source_licence_id"], row["fetched_at"]) == (
                "mairui", LICENCE, NOW,
            )
            if before:
                assert row == before[0]
        assert len((root / "wire").read_text().splitlines()) == 1


def test_se1_concurrent_processes_send_at_most_once(pg_engine: Engine, tmp_path: Path) -> None:
    """两个独立进程同时启动，非串行接力。"""
    first_out, second_out = tmp_path / "first", tmp_path / "second"
    with (
        _apply_process(pg_engine, tmp_path, first_out, concurrent=True) as first,
        _apply_process(pg_engine, tmp_path, second_out, concurrent=True) as second,
    ):
        first_result, second_result = _apply_result(first), _apply_result(second)

    pids = {str(first.pid), str(second.pid)}
    assert len(pids) == 2  # noqa: S101
    results = {str(first.pid): first_result, str(second.pid): second_result}
    for phase in ("ready", "lock-tried"):
        participants = {path.name for path in (tmp_path / phase).glob("*")}
        assert participants == pids, (phase, participants, results)  # noqa: S101
    wire = tmp_path / "wire"
    sends = wire.read_text().splitlines() if wire.exists() else []
    assert len(sends) <= 1, sends  # noqa: S101
    assert sorted(result.returncode for result in results.values()) == [0, 1], results  # noqa: S101
    winner = next(pid for pid, result in results.items() if result.returncode == 0)
    loser = next(pid for pid, result in results.items() if result.returncode == 1)
    assert sends == [winner]  # noqa: S101
    assert "sent=1 eligible_rows=1" in results[winner].stdout  # noqa: S101
    assert "refused: single_egress_not_held" in results[loser].stdout, results  # noqa: S101

    winning_out, losing_out = (first_out, second_out) if winner == str(first.pid) else (
        second_out, first_out,
    )
    assert (tmp_path / "ingest_state" / "daily-bars-se1" / se1.SENT).is_file()  # noqa: S101
    assert (winning_out / se1.SENT).is_file()  # noqa: S101
    assert (winning_out / se1.RESPONSE).is_file()  # noqa: S101
    assert (winning_out / se1.RESPONSE_META).is_file()  # noqa: S101
    assert not losing_out.exists()  # noqa: S101
    with pg_engine.connect() as conn:
        assert conn.execute(select(bars_table.c.code, bars_table.c.trade_date)).one() == (  # noqa: S101
            CONCURRENT_CODE, DAY,
        )


if __name__ == "__main__":
    sys.exit(_run_child(sys.argv[1], Path(sys.argv[2]), sys.argv[3:]))
