"""R4 fake sends with disposable, fictional licence and outbox fixtures on loopback PG."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import Engine, create_engine, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError

from app.db.tables.daily_bars import outbox
from app.db.tables.licences import data_licence_events, user_data_licences
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest import daily_bars_consumer, egress
from app.ingest.core import IngestCore
from app.ingest.upstream import Signal
from tests.backend.unit.test_r4_egress import (
    AUTHORIZATION,
    INCOME,
    LICENCE,
    MONEY,
    NOW,
    OWNER,
    Example,
    FakeEgress,
    make_fake_egress,
)


@pytest.fixture
def r4_database() -> Iterator[Engine]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("R4 requires AIA_TEST_DATABASE_URL for the disposable test database")
    try:
        url = make_url(dsn)
    except (ArgumentError, ValueError):
        pytest.fail("R4 test database URL is malformed")
    if (
        url.get_backend_name() != "postgresql"
        or url.host != "127.0.0.1"
        or url.port is None
        or url.query
    ):
        pytest.fail("R4 requires a loopback PostgreSQL test service with an explicit port")
    try:
        admin = psycopg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False),
            connect_timeout=3, autocommit=True,
        )
    except psycopg.OperationalError:
        pytest.fail("R4 could not connect to the loopback PostgreSQL service")
    name = "r4_egress_test_" + uuid.uuid4().hex
    identifier = sql.Identifier(name)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            engine = create_engine(
                url.set(drivername="postgresql+psycopg", database=name),
                connect_args={"connect_timeout": 3},
            )
            try:
                try:
                    seed_licence(engine)
                except OperationalError:
                    pytest.fail("R4 could not connect to the disposable PostgreSQL database")
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))
            assert admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (name,),
            ).fetchone() is None


def seed_licence(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA app"))
        conn.execute(text("CREATE SCHEMA ops"))
        for table in (users, user_data_licences, data_licence_events):
            table.create(conn)
        conn.execute(text(
            "CREATE VIEW app.user_data_licence_status AS "
            "SELECT id, user_id, tier, status, expires_on, paused_until, deleted_at "
            "FROM app.user_data_licences"
        ))
        conn.execute(insert(users).values(
            id=OWNER, username="fictional_r4", role="user", status="approved",
            password_hash="unusable",  # noqa: S106 - fixture has no usable password hash
        ))
        conn.execute(insert(user_data_licences).values(
            id=LICENCE, user_id=OWNER, tier="free", status="active", seal_key_version=1,
            # Empty fixture fields. No credential I/O.
            ciphertext=b"", licence_hmac=b"",
        ))


@pytest.fixture
def pg_egress(
    r4_database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> FakeEgress:
    return make_fake_egress(tmp_path, monkeypatch, r4_database)


def read_pause(engine: Engine) -> dt.datetime | None:
    with engine.connect() as conn:
        return conn.execute(select(user_data_licences.c.paused_until).where(
            user_data_licences.c.id == LICENCE,
        )).scalar_one()


@pytest.mark.parametrize(
    "example", [MONEY, replace(MONEY, window=None, query=""), INCOME],
    ids=["moneyflow-paired", "moneyflow-no-query", "income"],
)
def test_matching_scope_uses_shared_egress_once(pg_egress: FakeEgress, example: Example) -> None:
    result = example.read(pg_egress.readers, example.authorization())
    assert (result.status, result.signal) == (200, Signal.OK)
    pg_egress.assert_one_send(example)
    assert pg_egress.readers.ledger.calls == {AUTHORIZATION: 1}
    assert read_pause(pg_egress.readers.engine) is None
    pg_egress.assert_no_halts()


@pytest.mark.parametrize("example", [MONEY, INCOME], ids=["moneyflow", "income"])
def test_request_outside_official_window_does_not_send(
    pg_egress: FakeEgress, example: Example,
) -> None:
    assert example.window is not None
    start, end = example.window
    grant = example.authorization()
    requested_window = (start - dt.timedelta(days=1), end)
    readers = pg_egress.readers
    read = getattr(readers, example.dataset)
    with pytest.raises(egress.EgressDenied, match="licence_unavailable"):
        read(grant, code=example.code, window=requested_window, user_id=OWNER, licence_id=LICENCE)
    pg_egress.assert_no_send()
    pg_egress.shared_get.assert_not_called()
    assert readers.ledger.calls == {}
    assert read_pause(readers.engine) is None
    pg_egress.assert_no_halts()


def test_exhausted_scope_does_not_send_again(pg_egress: FakeEgress) -> None:
    readers = pg_egress.readers
    grant = MONEY.authorization(max_calls=1)
    assert MONEY.read(readers, grant).signal == Signal.OK
    with pytest.raises(egress.EgressDenied, match="licence_unavailable"):
        MONEY.read(readers, grant)
    pg_egress.assert_one_send(MONEY)
    assert readers.ledger.calls == {AUTHORIZATION: 1}
    assert read_pause(readers.engine) is None
    pg_egress.assert_no_halts()


def test_existing_licence_pause_blocks_both_endpoints(pg_egress: FakeEgress) -> None:
    readers = pg_egress.readers
    until = NOW + dt.timedelta(minutes=1)
    with readers.engine.begin() as conn:
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE).values(
            paused_until=until,
        ))
    for example in (MONEY, INCOME):
        with pytest.raises(egress.EgressDenied) as denied:
            example.read(readers, example.authorization())
        assert denied.value.until == until
        pg_egress.assert_no_send()
    assert readers.ledger.calls == {}
    assert read_pause(readers.engine) == until
    pg_egress.assert_no_halts()


@pytest.mark.parametrize(("first", "other"), [(MONEY, INCOME), (INCOME, MONEY)],
                         ids=["moneyflow-first", "income-first"])
@pytest.mark.parametrize("response", [(103, None), (429, None), (200, {"code": 103})],
                         ids=["http-103", "http-429", "business-103"])
def test_limit_blocks_same_and_other_endpoint(
    pg_egress: FakeEgress, first: Example, other: Example, response: tuple[int, object],
) -> None:
    world = pg_egress
    readers = world.readers
    world.wire.return_value = response
    result = first.read(readers, first.authorization())
    assert (result.status, result.signal) == (response[0], Signal.IP_LIMITED)
    world.assert_one_send(first)
    until = read_pause(readers.engine)
    assert until is not None
    assert until > NOW
    # A fresh core and in-scope grants leave the SQL pause as the reason for the refusal.
    for example in (first, other):
        fresh = replace(readers, core=IngestCore(readers.core.cfg, engine=readers.engine))
        with pytest.raises(egress.EgressDenied) as denied:
            example.read(fresh, example.authorization(authorization_id=uuid.uuid4()))
        assert denied.value.until == until
        world.wire.assert_called_once()
        world.receipt.assert_called_once()
    world.assert_one_send(first, shared_calls=3)
    assert readers.ledger.calls == {AUTHORIZATION: 1}
    assert read_pause(readers.engine) == until


@pytest.mark.parametrize("example", [MONEY, INCOME], ids=["moneyflow", "income"])
@pytest.mark.parametrize("listed_gate", ["file", "database"])
def test_listed_daily_bars_gate_does_not_block(
    pg_egress: FakeEgress, example: Example, listed_gate: str,
) -> None:
    readers = pg_egress.readers
    if listed_gate == "file":
        pg_egress.listed.touch()
    else:
        with readers.engine.begin() as conn:
            pipeline_runs.create(conn)
            outbox.create(conn)
            run_id = conn.execute(insert(pipeline_runs).values(
                kind="daily_batch", run_date=NOW.date(), status="failed", stats={},
            ).returning(pipeline_runs.c.id)).scalar_one()
            conn.execute(insert(outbox).values(
                pipeline_run_id=run_id, idempotency_key="fictional_r4_listed_halt",
                kind="mairui_daily_bars", trade_date=NOW.date(), user_id=OWNER,
                batch_kind="backfill", batch_seq=0, source_licence_id=LICENCE,
                receipt_id=uuid.uuid4(), receipt_digest="fictional fixture", status="halted",
            ))
            assert daily_bars_consumer._halted(conn, is_routine=False)
    assert example.read(readers, example.authorization()).signal == Signal.OK
    pg_egress.assert_one_send(example)
    assert read_pause(readers.engine) is None
    if listed_gate == "file":
        assert pg_egress.listed.is_file()
    else:
        with readers.engine.connect() as conn:
            assert daily_bars_consumer._halted(conn, is_routine=False)
