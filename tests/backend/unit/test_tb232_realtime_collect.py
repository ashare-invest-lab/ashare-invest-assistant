"""T-B232 owner-scoped, post-commit publication with fake DB and transport."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Select

from app.marketdata import realtime_collect, realtime_publish
from app.workers import jobs

OWNER = uuid.UUID(int=232)
LICENCE = uuid.UUID(int=233)
CODE = "999991.SH"
NOW = dt.datetime(2030, 6, 11, 2, tzinfo=dt.UTC)


class FakeEngine:
    def __init__(self) -> None:
        self.committed: list[dict] = []
        self.write_connection = SimpleNamespace()
        self.read_connection = SimpleNamespace(execute=self.execute)
        self.in_transaction = False
        self.fail_commit = False
        self.read_connections = 0
        self.batch: uuid.UUID | None = None

    @contextmanager
    def begin(self) -> Iterator[SimpleNamespace]:
        self.in_transaction = True
        self.write_connection.pending = []
        try:
            yield self.write_connection
            if self.fail_commit:
                raise RuntimeError("synthetic commit failure")
            self.committed.extend(self.write_connection.pending)
        finally:
            self.in_transaction = False

    @contextmanager
    def connect(self) -> Iterator[SimpleNamespace]:
        assert not self.in_transaction
        self.read_connections += 1
        yield self.read_connection

    def execute(self, statement: Select) -> SimpleNamespace:
        assert not self.in_transaction
        assert self.batch is not None
        sql = str(statement)
        params = statement.compile().params
        assert "market.quotes_snapshot.batch_id = " in sql
        assert "market.quotes_snapshot.source = " in sql
        assert "market.quotes_snapshot.source_licence_id = " in sql
        assert "market.quotes_snapshot.code IN " in sql
        assert "market.quotes_snapshot.ts <= " in sql
        assert "market.quotes_snapshot.fetched_at <= " in sql
        assert params["batch_id_1"] == self.batch
        assert params["source_1"] == "mairui"
        assert params["source_licence_id_1"] == LICENCE
        assert tuple(params["code_1"]) == (CODE,)
        assert params["ts_1"] == params["fetched_at_1"] == NOW

        rows = [
            SimpleNamespace(
                security_code=row["code"],
                name="虚构证券",
                type="stock",
                price=row["price"],
                change_pct=row["pct_change"],
                amount=row["amount"],
                t=row["ts"],
            )
            for row in self.committed
            if (
                row["batch_id"] == params["batch_id_1"]
                and row["source"] == params["source_1"]
                and row["source_licence_id"] == params["source_licence_id_1"]
                and row["code"] in params["code_1"]
                and row["ts"] <= params["ts_1"]
                and row["fetched_at"] <= params["fetched_at_1"]
            )
        ]
        return SimpleNamespace(all=lambda: rows)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    engine = FakeEngine()
    caller = SimpleNamespace()
    settings = SimpleNamespace(realtime_quotes_source="mairui", redis_url="redis://unused.invalid")
    market_clock = SimpleNamespace(trade_date=NOW.date(), session=SimpleNamespace(value="morning"))
    rds = object()
    transport = Mock(return_value="1")
    monkeypatch.setattr(realtime_collect, "verification_is_offline", lambda: False)
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_: market_clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_: [CODE])
    monkeypatch.setattr(
        realtime_collect,
        "_fetch_with_egress",
        lambda *_args, **_kwargs: (200, [{
            "code": CODE, "dm": CODE.split(".")[0], "ts": NOW.isoformat(), "price": "10.20",
            "pct_change": "1.23445", "amount": "1000.25",
        }]),
    )

    def write_rows(connection: SimpleNamespace, rows: list[dict], batch: uuid.UUID) -> int:
        assert engine.in_transaction
        assert connection is engine.write_connection
        assert len(rows) == 1
        assert rows[0]["source_licence_id"] == LICENCE
        engine.batch = batch
        connection.pending.extend({**row, "batch_id": batch} for row in rows)
        return len(rows)

    def active_for_publication(
        connection: SimpleNamespace, owner: uuid.UUID, at: dt.datetime,
    ) -> uuid.UUID:
        assert connection is engine.read_connection
        assert connection is not caller
        assert owner == OWNER
        assert at == NOW
        assert engine.committed
        return LICENCE

    monkeypatch.setattr(realtime_collect, "_write_rows", write_rows)
    monkeypatch.setattr(realtime_publish, "active_licence_id", active_for_publication)
    monkeypatch.setattr(jobs, "_redis", lambda _: nullcontext(rds))
    monkeypatch.setattr(realtime_publish, "publish", transport)
    return SimpleNamespace(
        engine=engine, caller=caller, settings=settings, rds=rds, transport=transport,
    )


def collect(world: SimpleNamespace, **options: object) -> int:
    return realtime_collect.collect_realtime_quotes(
        world.caller, world.settings, owner=OWNER, now=NOW, engine=world.engine, **options,
    )


def test_realtime_publish_reads_committed_rows_on_fresh_connection(world: SimpleNamespace) -> None:
    world.engine.committed.append({
        "batch_id": uuid.UUID(int=234), "code": CODE, "ts": NOW, "fetched_at": NOW,
        "source": "mairui", "source_licence_id": LICENCE, "price": Decimal("99"),
    })

    assert collect(world) == 1

    assert world.engine.read_connections == 1
    assert len(world.engine.committed) == 2
    world.transport.assert_called_once()
    redis_arg, owner, kind, data, at, token = world.transport.call_args.args
    assert (redis_arg, owner, kind, at) == (world.rds, OWNER, "quote", NOW)
    assert len(token) == 64
    assert data == {
        "items": [{
            "security_code": CODE, "name": "虚构证券", "price": "10.20",
            "change_pct": "1.2345", "amount": "1000.25", "t": "2030-06-11T10:00:00+08:00",
        }],
        "data_as_of": "2030-06-11T10:00:00+08:00",
    }


def test_realtime_publish_does_not_run_on_rollback(world: SimpleNamespace) -> None:
    world.engine.fail_commit = True

    with pytest.raises(RuntimeError, match="synthetic commit failure"):
        collect(world)

    assert world.engine.committed == []
    assert world.engine.read_connections == 0
    world.transport.assert_not_called()


def test_realtime_publish_failure_preserves_committed_rows(world: SimpleNamespace) -> None:
    world.transport.side_effect = RuntimeError("synthetic Redis failure")

    assert collect(world) == 1

    assert len(world.engine.committed) == 1
    world.transport.assert_called_once()


def test_realtime_publish_rechecks_owner_licence(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(realtime_publish, "active_licence_id", lambda *_: None)

    assert collect(world) == 1

    assert world.engine.read_connections == 1
    world.transport.assert_not_called()


def test_realtime_publish_does_not_stream_injected_quotes(world: SimpleNamespace) -> None:
    assert collect(world, transport=Mock()) == 1

    assert world.engine.read_connections == 0
    world.transport.assert_not_called()
