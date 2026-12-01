"""BE-3 SSE acceptance with synthetic quotes, a fake engine and a fake Redis client."""

from __future__ import annotations

import datetime as dt
import json
import socket
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from app.marketdata import realtime_collect
from app.notify import transport
from app.workers import jobs
from sqlalchemy import Select

OWNER = uuid.UUID(int=301)
LICENCE = uuid.UUID(int=302)
CODE = "999991.SH"
AT = dt.datetime(2030, 6, 11, 2, tzinfo=dt.UTC)
QUOTE_TIME = "2030-06-11T10:00:00+08:00"


def _item(**overrides: object) -> SimpleNamespace:
    return SimpleNamespace(
        **{
            "security_code": CODE,
            "name": "虚构证券",
            "price": "10.20",
            "change_pct": "1.23445",
            "amount": "1000.25",
            "t": QUOTE_TIME,
            **overrides,
        }
    )


def _frame() -> dict[str, object]:
    return {"items": [vars(_item(change_pct="1.2345"))], "data_as_of": QUOTE_TIME}


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*_args: object, **_kwargs: object) -> None:
        pytest.fail("BE-3 uses only offline fixtures")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)


@pytest.fixture
def publisher() -> ModuleType:
    from app.marketdata import realtime_publish

    return realtime_publish


def test_frame_projects_only_contract_fields_and_uses_oldest_time(
    publisher: ModuleType,
) -> None:
    older = _item(
        t="2030-06-10T07:00:00+00:00", data_status="stale", source="daily_close"
    )
    etf = _item(
        security_code="999992.SZ",
        type="etf",
        t=AT,
        price="9.2",
        change_pct="-1.23445",
        stale_threshold_s=15,
        fetched_at=AT,
        volume="5",
    )
    response = SimpleNamespace(
        items=[
            etf,
            _item(t="invalid"),
            _item(t=AT.replace(tzinfo=None)),
            older,
            _item(t=None),
        ],
        stale_threshold_s=15,
    )

    assert publisher.build_quote_data(response, as_of=AT) == {
        "items": [
            vars(_item(security_code="999992.SZ", price="9.200", change_pct="-1.2345")),
            vars(_item(t=older.t, change_pct="1.2345")),
        ],
        "data_as_of": older.t,
    }


@pytest.mark.parametrize(
    "timestamp",
    [None, "", "invalid", "2030-06-11T10:00:00", "2030-06-11T10:00:01+08:00"],
)
def test_unusable_time_never_publishes(
    publisher: ModuleType, monkeypatch: pytest.MonkeyPatch, timestamp: str | None
) -> None:
    response = SimpleNamespace(items=[_item(t=timestamp)])
    publish = Mock()
    monkeypatch.setattr(publisher, "publish", publish)

    assert publisher.build_quote_data(response, as_of=AT) is None
    assert publisher.publish_quote(object(), OWNER, response, AT) is False
    publish.assert_not_called()


def test_publish_outcome_and_content_token(
    publisher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rds = object()
    publish = Mock(side_effect=["1", "", "2", RuntimeError("synthetic private detail")])
    monkeypatch.setattr(publisher, "publish", publish)
    first = _item()
    second = _item(security_code="999992.SZ")
    response = SimpleNamespace(items=[first, second])

    assert publisher.publish_quote(rds, OWNER, response, AT) is True
    response.items.reverse()
    assert publisher.publish_quote(rds, OWNER, response, AT) is False
    first.price = "11.20"
    assert publisher.publish_quote(rds, OWNER, response, AT) is True
    assert publisher.publish_quote(rds, OWNER, response, AT) is False

    calls = [call.args for call in publish.call_args_list]
    assert calls[0][:3] == (rds, OWNER, "quote")
    assert calls[0][-1] == calls[1][-1] != calls[2][-1]
    assert "实时行情 SSE 发布失败" in caplog.text
    assert "synthetic private detail" not in caplog.text


class _Engine:
    def __init__(self) -> None:
        self.committed: list[dict[str, object]] = []
        self.writing = False
        self.fail_commit = False
        self.write_connection = SimpleNamespace(pending=[])
        self.read_connection = SimpleNamespace(execute=Mock(side_effect=self.execute))
        self.read_count = 0
        self.licence: uuid.UUID | None = LICENCE
        self.batch: uuid.UUID | None = None

    @contextmanager
    def begin(self) -> Iterator[SimpleNamespace]:
        self.writing = True
        try:
            yield self.write_connection
            if self.fail_commit:
                raise RuntimeError("synthetic commit failure")
            self.committed.extend(self.write_connection.pending)
        finally:
            self.writing = False

    @contextmanager
    def connect(self) -> Iterator[SimpleNamespace]:
        assert not self.writing
        assert self.committed
        self.read_count += 1
        yield self.read_connection

    def execute(self, statement: Select) -> SimpleNamespace:
        compiled = statement.compile()
        sql, params = str(compiled), compiled.params
        if "quotes_snapshot" not in sql:
            assert params["user_id_1"] == OWNER
            return SimpleNamespace(scalar_one_or_none=lambda: self.licence)

        for condition in (
            "batch_id =",
            "source =",
            "source_licence_id =",
            "code IN",
            "ts <=",
            "fetched_at <=",
        ):
            assert f"quotes_snapshot.{condition}" in sql
        assert params == {
            "batch_id_1": self.batch,
            "source_1": "mairui",
            "source_licence_id_1": LICENCE,
            "code_1": [CODE],
            "ts_1": AT,
            "fetched_at_1": AT,
        }
        rows = [
            _item(
                price=row["price"],
                change_pct=row["pct_change"],
                amount=row["amount"],
                t=row["ts"],
            )
            for row in self.committed
            if row["batch_id"] == params["batch_id_1"]
        ]
        return SimpleNamespace(all=lambda: rows)


@pytest.fixture
def collection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    engine = _Engine()
    rds = Mock(spec=["eval", "close"])
    rds.eval.return_value = b"1"
    redis_factory = Mock(return_value=rds)
    settings = SimpleNamespace(realtime_quotes_source="mairui", redis_url="synthetic")
    caller = object()
    market_clock = SimpleNamespace(
        trade_date=AT.date(), session=SimpleNamespace(value="morning")
    )

    def fetch(
        *_args: object, upstream: realtime_collect.Transport | None, **_kwargs: object
    ) -> tuple[int, object]:
        if upstream is not None:
            return upstream("synthetic path", "")
        return 200, [
            {
                "dm": "999991",
                "t": QUOTE_TIME,
                "p": "10.20",
                "pc": "1.23445",
                "cje": "1000.25",
            }
        ]

    def write(
        conn: SimpleNamespace, rows: list[dict[str, object]], batch: uuid.UUID
    ) -> int:
        assert engine.writing
        assert conn is engine.write_connection
        assert len(rows) == 1
        assert rows[0]["source_licence_id"] == LICENCE
        engine.batch = batch
        conn.pending.extend({**row, "batch_id": batch} for row in rows)
        return len(rows)

    def collect(**kwargs: object) -> int:
        return realtime_collect.collect_realtime_quotes(
            caller,
            settings,
            owner=OWNER,
            now=AT,
            engine=engine,
            stop=tmp_path / "STOP",
            halt=tmp_path / "HALT",
            secret_loader=lambda *_: pytest.fail("fixture must never load a secret"),
            **kwargs,
        )

    monkeypatch.setattr(realtime_collect, "verification_is_offline", lambda: False)
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_: market_clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_: [CODE])
    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    monkeypatch.setattr(realtime_collect, "_write_rows", write)
    monkeypatch.setattr(jobs, "_redis", redis_factory)
    return SimpleNamespace(
        collect=collect,
        engine=engine,
        rds=rds,
        redis_factory=redis_factory,
        settings=settings,
    )


def test_committed_owner_frame_uses_a_fresh_connection(
    collection: SimpleNamespace,
) -> None:
    collection.engine.committed.append({"batch_id": uuid.UUID(int=303)})

    assert collection.collect() == 1

    assert collection.engine.read_count == 1
    assert len(collection.engine.committed) == 2
    collection.redis_factory.assert_called_once_with(collection.settings)
    collection.rds.eval.assert_called_once()
    script, keys, seq, order, body, dedup, _score, payload, *_ = (
        collection.rds.eval.call_args.args
    )
    prefix = f"p2n06:sse:{OWNER}"
    assert (script, keys, seq, order, body) == (
        transport.PUBLISH,
        4,
        f"{prefix}:seq",
        f"{prefix}:order",
        f"{prefix}:body",
    )
    assert dedup.startswith(f"{prefix}:dedup:")
    assert json.loads(payload) == {"event": "quote", "data": _frame()}
    collection.rds.close.assert_called_once_with()


@pytest.mark.parametrize("phase", ["write", "commit"])
def test_uncommitted_rows_do_not_publish(
    collection: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    if phase == "commit":
        collection.engine.fail_commit = True
    else:
        write = Mock(side_effect=RuntimeError("synthetic write failure"))
        monkeypatch.setattr(realtime_collect, "_write_rows", write)

    with pytest.raises(RuntimeError, match=f"synthetic {phase} failure"):
        collection.collect()

    assert collection.engine.committed == []
    assert collection.engine.read_count == 0
    collection.redis_factory.assert_not_called()


@pytest.mark.parametrize("failure", ["read", "publish"])
def test_publish_failures_preserve_write_count_and_rows(
    collection: SimpleNamespace, failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    broken = (
        collection.engine.read_connection.execute
        if failure == "read"
        else collection.rds.eval
    )
    broken.side_effect = RuntimeError("synthetic private detail")

    assert collection.collect() == 1

    assert len(collection.engine.committed) == 1
    broken.assert_called_once()
    assert "RuntimeError" in caplog.text
    assert "synthetic private detail" not in caplog.text
    if failure == "publish":
        collection.rds.close.assert_called_once_with()


def test_inactive_licence_at_post_commit_read_blocks_frame(
    collection: SimpleNamespace,
) -> None:
    collection.engine.licence = None

    assert collection.collect() == 1

    assert collection.engine.read_count == 1
    collection.engine.read_connection.execute.assert_called_once()
    collection.redis_factory.assert_not_called()


def test_no_redis_url_skips_post_commit_read(collection: SimpleNamespace) -> None:
    collection.settings.redis_url = None

    assert collection.collect() == 1

    assert collection.engine.read_count == 0
    collection.redis_factory.assert_not_called()


def test_no_new_rows_skips_post_commit_read(
    collection: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(realtime_collect, "_write_rows", lambda *_: 0)

    assert collection.collect() == 0

    assert collection.engine.read_count == 0
    collection.redis_factory.assert_not_called()


@pytest.mark.parametrize("argument", ["transport", "upstream"])
def test_injected_upstream_does_not_reach_redis(
    collection: SimpleNamespace, argument: str
) -> None:
    upstream = Mock(
        return_value=(200, [{"dm": "999991", "t": QUOTE_TIME, "p": "10.20"}])
    )

    assert collection.collect(**{argument: upstream}) == 1

    upstream.assert_called_once()
    assert collection.engine.read_count == 0
    collection.redis_factory.assert_not_called()
