"""FIX2 的离线边界检查，仅使用虚构输入和替身连接。"""

import datetime as dt
import logging
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.aggregates import reconciliation, service
from app.api.v1 import accounts, aggregates, imports
from app.common.errors import AppError, ErrorCode
from app.config import Settings
from app.importing import findings, pipeline
from pydantic import ValidationError
from sqlalchemy import Connection

from tests.backend.unit.be_a19_fixtures import a19_client, freeze_clock
from tests.backend.unit.test_be_a19_fix_review import AT, ignore_execute, result, sql
from tests.backend.unit.test_be_a19_fix_review import import_case as import_case


@pytest.mark.parametrize("has_ledger", [False, True], ids=["without-ledger", "with-ledger"])
def test_reconciliation_run_writes_database_time_explicitly(monkeypatch, has_ledger):
    conn = Mock(spec=Connection)
    conn.execute.side_effect = [
        result(one=SimpleNamespace(cash_balance=None)),
        result(one=(AT, AT)),
    ] + ([result(mappings=[]), None] if has_ledger else [None])
    monkeypatch.setattr(
        pipeline, "ledger_entries", Mock(return_value=[object()] if has_ledger else [])
    )
    monkeypatch.setattr(pipeline.pf, "replay", Mock(return_value={}))
    monkeypatch.setattr(pipeline, "_chain_breaks", Mock(return_value=0))
    monkeypatch.setattr(pipeline, "last_cash_balance", Mock(return_value=None))
    output = pipeline.run_reconciliation(conn, uuid4(), uuid4(), trigger="import")
    assert output["status"] == ("matched" if has_ledger else "not_imported")
    insert = sql(conn.execute.call_args.args[0])
    assert insert.startswith("INSERT INTO app.reconciliation_runs")
    assert "created_at" in insert
    assert conn.execute.call_args.args[0].compile().params["created_at"] == AT


@pytest.mark.parametrize("extra_us", [0, 1])
def test_run_clock_skew_at_five_minutes(monkeypatch, caplog, extra_us):
    account = uuid4()
    conn = Mock(spec=Connection)
    write = Mock()
    candidate = AT + dt.timedelta(minutes=5, microseconds=extra_us)

    def execute(statement):
        if statement.is_insert:
            return write(statement)
        if "clock_timestamp" in str(statement):
            query = sql(statement)
            assert query.count("clock_timestamp()") == 1
            assert "AS MATERIALIZED" in query
            assert set(statement.compile().params.values()) == {account}
            return result(one=(AT, candidate))
        return result(one=SimpleNamespace(cash_balance=None))

    conn.execute.side_effect = execute
    monkeypatch.setattr(pipeline, "ledger_entries", Mock(return_value=[]))
    with caplog.at_level(logging.WARNING, logger=pipeline.log.name):
        if extra_us:
            with pytest.raises(AppError) as caught:
                pipeline.run_reconciliation(conn, account, uuid4(), trigger="import")
            assert (caught.value.code, caught.value.status_code) == (ErrorCode.CLOCK_SKEW, 503)
            write.assert_not_called()
            (record,) = caplog.records
            assert record.levelno == logging.WARNING
            assert record.args == (account, 300.000001)
        else:
            pipeline.run_reconciliation(conn, account, uuid4(), trigger="import")
            write.assert_called_once()
            assert write.call_args.args[0].compile().params["created_at"] == candidate
            assert not caplog.records


@pytest.mark.parametrize(
    "reason,valid",
    [
        ("好", True),
        ("好" * 200, True),
        ("好" * 201, False),
        ("", False),
        (" \t", False),
        (" " + "好" * 200 + "\t", True),
        (" " + "好" * 201 + "\t", False),
        (12, False),
        (b"x", False),
    ],
)
def test_ignore_reason_read_write_boundaries(reason, valid):
    saved = {"choice": "ignore", "reason": reason, "by": str(uuid4()), "at": AT.isoformat()}
    resolution = findings.cash_chain_ignore_resolution({"resolution": saved})
    if valid:
        assert imports.IgnoreFindingIn(reason=reason).reason == reason.strip()
        assert resolution.reason == reason
    else:
        with pytest.raises(ValidationError):
            imports.IgnoreFindingIn(reason=reason)
        assert resolution is None


def test_stored_nul_is_unresolved():
    saved = {"choice": "ignore", "reason": "虚\x00构", "by": str(uuid4()), "at": AT.isoformat()}
    assert findings.cash_chain_ignore_resolution({"resolution": saved}) is None


def test_retry_reads_with_database_clock(import_case, monkeypatch):
    case = import_case
    freeze_clock(monkeypatch, [imports], AT)
    db_time = AT + dt.timedelta(seconds=10)
    case.finding["resolution"] = {
        "choice": "ignore",
        "reason": "首次",
        "by": str(case.owner.id),
        "at": AT.isoformat(),
    }

    def execute(statement):
        if "clock_timestamp()" in sql(statement):
            return result(scalar_one=db_time)
        return ignore_execute(case, statement, snapshot_id=case.batch.id)

    case.conn.execute.side_effect = execute
    reader = Mock(return_value={"status": "matched", "diff_count": 0})
    monkeypatch.setattr(reconciliation, "read", reader)
    assert case.ignore().resolution.reason == "首次"
    reader.assert_called_once_with(case.conn, case.batch.account_id, db_time)


def test_accounts_cursor_before_snapshot_and_three_reads_on_one_connection(monkeypatch):
    owner = SimpleNamespace(id=uuid4())
    row = SimpleNamespace(id=uuid4(), name="虚构账户", broker_label=None, created_at=AT)
    conn = Mock(spec=Connection)
    conn.execute.side_effect = [
        result(all=[row]),
        result(scalar_one_or_none=row.id),
        result(all=[]),
    ]
    open_snapshot = Mock(return_value=conn)
    selector = Mock(wraps=service.select_account)
    masks = Mock(wraps=accounts._masked_codes)
    monkeypatch.setattr(service, "select_account", selector)
    monkeypatch.setattr(accounts, "_masked_codes", masks)
    with a19_client(Mock(), Settings.model_construct(app_env="test"), owner) as client:
        client.app.dependency_overrides[aggregates.terminal_connection] = lambda: open_snapshot()
        for bad_cursor in ("invalid", "x" * 2049):
            invalid = client.get("/accounts", params={"cursor": bad_cursor})
            assert (invalid.status_code, invalid.json()["error"]["code"]) == (400, "INVALID_CURSOR")
            open_snapshot.assert_not_called()
            conn.execute.assert_not_called()
        response = client.get("/accounts")
        assert response.status_code == 200
        assert response.json()["items"][0]["is_default"] is True
    open_snapshot.assert_called_once_with()
    assert conn.execute.call_count == 3
    assert selector.call_count == 1 and selector.call_args.args == (conn, owner.id, None)
    masks.assert_called_once_with(conn, [row.id])
