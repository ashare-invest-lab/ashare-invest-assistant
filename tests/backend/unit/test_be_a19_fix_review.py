"""BE-A19 评审修复的离线回归，SQL 与事务交错均使用虚构夹具。"""

import datetime as dt
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from app.api.v1 import accounts, imports
from app.common.pagination import PageParams
from app.config import Settings
from app.db.tables.accounts import reconciliation_runs
from app.importing import findings, pipeline
from app.importing.preview import RowResult
from fastapi import Response
from sqlalchemy import Connection, Engine
from sqlalchemy.dialects import postgresql

from tests.backend.unit.be_a19_fixtures import a19_client, freeze_clock

AT = dt.datetime(2026, 12, 9, 8, tzinfo=dt.UTC)
REASON = "虚构断点已核对"
CODE = "IMPORT_CASH_CHAIN_BREAK"


def sql(statement):
    return " ".join(str(statement.compile(dialect=postgresql.dialect())).split())


def result(**methods):
    value = Mock()
    for name, output in methods.items():
        getattr(value, name).return_value = output
    return value


@pytest.fixture
def import_case(monkeypatch):
    owner = SimpleNamespace(id=uuid4())
    auth = SimpleNamespace(user_id=owner.id)
    batch = SimpleNamespace(
        id=uuid4(), account_id=uuid4(), user_id=owner.id, status="committed", file_findings=[]
    )
    finding = findings.make(CODE, row_no=2, field="balance", diff="100")
    row = SimpleNamespace(id=uuid4(), findings=[finding], committed_trade_id=uuid4())
    conn = Mock(spec=Connection)
    engine = MagicMock(spec=Engine)
    engine.begin.return_value.__enter__.return_value = conn
    settings = Settings.model_construct(app_env="test")
    monkeypatch.setattr(imports, "_audit", Mock())
    monkeypatch.setattr(imports, "_limit", Mock())

    def ignore():
        return imports.ignore_finding(
            batch.id,
            finding["id"],
            imports.IgnoreFindingIn(reason=REASON),
            Mock(),
            auth,
            engine,
            settings,
            Mock(),
        )

    return SimpleNamespace(
        owner=owner,
        auth=auth,
        batch=batch,
        finding=finding,
        row=row,
        conn=conn,
        engine=engine,
        settings=settings,
        ignore=ignore,
    )


def ignore_execute(case, statement, *, snapshot_id=None):
    query = sql(statement)
    if query.startswith("SELECT app.import_batches.id"):
        return result(first=case.batch)
    if query.startswith("SELECT app.accounts.id"):
        return result(scalar_one_or_none=case.batch.account_id)
    if query.startswith("SELECT app.import_rows.id"):
        return result(all=[case.row])
    if query.startswith("SELECT app.broker_position_snapshots.id"):
        return result(scalar_one_or_none=snapshot_id)
    if query.startswith("UPDATE app.import_rows"):
        case.row.findings = statement.compile().params["findings"]
        return None
    raise AssertionError(query)


@pytest.mark.parametrize("kind", ["trades", "positions"])
@pytest.mark.parametrize("interleaved", [False, True], ids=["sequential", "interleaved"])
def test_confirm_locks_account_before_counting_after_ignore(
    import_case, monkeypatch, kind, interleaved
):
    case = import_case
    batch = SimpleNamespace(
        **(
            vars(case.batch)
            | {
                "id": uuid4(),
                "status": "previewed",
                "kind": kind,
                "summary": {},
            }
        )
    )
    confirmation = Mock(spec=Connection)
    engine = MagicMock(spec=Engine)
    engine.begin.return_value.__enter__.return_value = confirmation
    snapshot_id = uuid4()
    statements = []
    counts = []

    def handle_ignore(statement):
        query = sql(statement)
        statements.append(("ignore", query, statement.compile().params))
        if query.startswith("SELECT app.import_rows.findings"):
            return result(scalars=[case.row.findings])
        return ignore_execute(case, statement, snapshot_id=snapshot_id)

    def handle_confirm(statement):
        query = sql(statement)
        statements.append(("confirm", query, statement.compile().params))
        if query.startswith("SELECT app.import_batches.id"):
            return result(first=batch)
        if query.startswith("SELECT app.import_rows.id"):
            return [SimpleNamespace(id=uuid4())]
        if query.startswith("SELECT app.accounts.id"):
            if interleaved:
                # 模拟确认等待账户锁时，忽略事务完成并交还该锁。
                case.ignore()
            return result(scalar_one_or_none=batch.account_id)
        if query.startswith("SELECT app.import_rows.findings"):
            return result(scalars=[case.row.findings])
        if query.startswith("SELECT app.broker_position_snapshots.id"):
            return result(scalar_one_or_none=snapshot_id)
        if query.startswith("UPDATE app.import_batches"):
            return None
        raise AssertionError(query)

    def reconcile(conn, account_id, sid, *, trigger):
        assert sid == snapshot_id and trigger == "import"
        count = pipeline._chain_breaks(conn, account_id)
        counts.append(count)
        return {"status": "matched" if count == 0 else "diff", "diff_count": count}

    case.conn.execute.side_effect = handle_ignore
    confirmation.execute.side_effect = handle_confirm
    row_kind = "trade" if kind == "trades" else "snapshot_position"
    monkeypatch.setattr(
        pipeline,
        "row_result",
        Mock(
            return_value=RowResult(
                row_no=1,
                kind=row_kind,
                normalized={"security_code": "999991.SH"},
            )
        ),
    )
    monkeypatch.setattr(pipeline, "_commit_trade", Mock(return_value=1))
    monkeypatch.setattr(pipeline, "_commit_snapshot", Mock(return_value=snapshot_id))
    monkeypatch.setattr(pipeline, "rebuild_holdings", Mock())
    monkeypatch.setattr(pipeline, "run_reconciliation", reconcile)

    if not interleaved:
        assert case.ignore().reconciliation.diff_count == 0
    out = imports.confirm_import(
        batch.id,
        imports.ConfirmIn(mode="all", acknowledge_warnings=True),
        Mock(),
        Response(),
        case.auth,
        engine,
        case.settings,
        Mock(),
    )
    assert out["reconciliation"] == {"status": "matched", "diff_count": 0}
    assert counts == [0, 0]
    account_locks = []
    for path in ("ignore", "confirm"):
        queries = [(query, params) for source, query, params in statements if source == path]
        assert queries[0][0].startswith("SELECT app.import_batches.id")
        assert queries[0][0].endswith("FOR UPDATE")
        lock_indices = [
            i for i, (query, _) in enumerate(queries) if query.startswith("SELECT app.accounts.id")
        ]
        assert len(lock_indices) == 1
        lock_index = lock_indices[0]
        assert lock_index > 0
        account_locks.append(queries[lock_index])
        count_indices = [
            i
            for i, (query, _) in enumerate(queries)
            if query.startswith("SELECT app.import_rows.findings")
        ]
        assert len(count_indices) == 1 and count_indices[0] > lock_index
    assert account_locks[0] == account_locks[1]
    lock_sql, lock_params = account_locks[0]
    assert lock_sql.endswith("FOR NO KEY UPDATE")
    assert set(lock_params.values()) == {case.batch.account_id, case.owner.id}


@pytest.mark.parametrize(
    "committed_at", [None, AT + dt.timedelta(seconds=1), AT], ids=["null", "future", "at-cutoff"]
)
def test_ignore_only_reconciles_snapshot_committed_by_request_time(
    import_case, monkeypatch, committed_at
):
    case = import_case
    freeze_clock(monkeypatch, (imports,), AT)
    snapshot_id = uuid4()
    run = Mock(return_value={"status": "matched", "diff_count": 0})
    monkeypatch.setattr(pipeline, "run_reconciliation", run)

    def execute(statement):
        query = sql(statement)
        visible = snapshot_id
        if "app.import_batches.committed_at <=" in query:
            assert AT in statement.compile().params.values()
            if committed_at is None or committed_at > AT:
                visible = None
        return ignore_execute(case, statement, snapshot_id=visible)

    case.conn.execute.side_effect = execute
    output = case.ignore()
    assert case.row.findings[0]["resolution"]["choice"] == "ignore"
    if committed_at == AT:
        assert output.reconciliation.status == "matched"
        run.assert_called_once_with(case.conn, case.batch.account_id, snapshot_id, trigger="import")
    else:
        assert output.reconciliation is None
        run.assert_not_called()


@pytest.mark.parametrize(
    "malformed",
    [
        {"by": "invalid"},
        {"at": "invalid"},
        {"at": "2026-12-09T08:00:00"},
        {"at": 12},
    ],
    ids=["by", "at", "naive-at", "numeric-at"],
)
def test_malformed_ignore_counts_as_open_and_can_be_replaced(import_case, monkeypatch, malformed):
    case = import_case
    freeze_clock(monkeypatch, (imports,), AT)
    case.finding["resolution"] = {
        "choice": "ignore",
        "reason": "旧虚构理由",
        "by": str(case.owner.id),
        "at": AT.isoformat(),
    } | malformed

    write = Mock(side_effect=lambda statement: ignore_execute(case, statement))

    def execute(statement):
        query = sql(statement)
        if query.startswith("SELECT app.import_rows.findings"):
            return result(scalars=[case.row.findings])
        if query.startswith("UPDATE app.import_rows"):
            return write(statement)
        return ignore_execute(case, statement)

    case.conn.execute.side_effect = execute
    assert pipeline._chain_breaks(case.conn, case.batch.account_id) == 1
    saved = case.ignore().resolution.model_dump(mode="json")
    assert saved == case.row.findings[0]["resolution"]
    assert (saved["reason"], saved["by"]) == (REASON, str(case.owner.id))
    assert dt.datetime.fromisoformat(saved["at"]) == AT
    assert pipeline._chain_breaks(case.conn, case.batch.account_id) == 0
    write.assert_called_once()
    write.reset_mock()
    assert case.ignore().resolution.model_dump(mode="json") == saved
    write.assert_not_called()


def test_first_account_created_during_list_is_default_in_same_statement(monkeypatch):
    user_id = uuid4()
    row = SimpleNamespace(id=uuid4(), broker_label="虚构券商", name="虚构账户", created_at=AT)
    engine = MagicMock(spec=Engine)
    conn = Mock(spec=Connection)
    engine.connect.return_value.__enter__.return_value = conn

    def execute(statement):
        query = sql(statement)
        if query.startswith("SELECT app.accounts.id FROM app.accounts"):
            # 若先单独选默认户，此时还未创建首户。列表查询开始时已提交。
            return result(scalar_one_or_none=None)
        row.is_default = "AS is_default" in query
        return result(all=[row])

    conn.execute.side_effect = execute
    monkeypatch.setattr(accounts, "_masked_codes", Mock(return_value={}))
    output = accounts.list_accounts(
        SimpleNamespace(user_id=user_id),
        engine,
        Settings.model_construct(app_env="test"),
        PageParams(limit=2, cursor=None),
    )
    assert [(item["id"], item["is_default"]) for item in output.items] == [(row.id, True)]
    conn.execute.assert_called_once()
    query = sql(conn.execute.call_args.args[0])
    assert "app.accounts.id = (SELECT app.accounts.id FROM app.accounts" in query
    assert "max(app.import_batches.committed_at)" in query
    assert "app.import_batches.account_id = app.accounts.id" in query
    assert "NULLS LAST, app.accounts.created_at ASC, app.accounts.id ASC" in query


def test_ignore_nul_reason_returns_400_without_starting_transaction(import_case):
    case = import_case

    def execute(statement):
        if sql(statement).startswith("UPDATE app.import_rows"):
            raise ValueError("模拟 JSONB 拒绝含 U+0000 的理由")
        return ignore_execute(case, statement)

    case.conn.execute.side_effect = execute
    with a19_client(
        case.engine, case.settings, case.owner, raise_server_exceptions=False
    ) as client:
        response = client.post(
            f"/imports/{case.batch.id}/findings/{case.finding['id']}/ignore",
            json={"reason": "虚构\x00理由"},
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert response.json()["error"]["details"]["fields"] == [
        {"field": "reason", "issue": "invalid"}
    ]
    case.engine.begin.assert_not_called()
    case.conn.execute.assert_not_called()


@pytest.mark.parametrize("has_ledger", [False, True], ids=["without-ledger", "with-ledger"])
def test_reconciliation_run_uses_transaction_timestamp_default(monkeypatch, has_ledger):
    conn = Mock(spec=Connection)
    conn.execute.side_effect = [result(one=SimpleNamespace(cash_balance=None))] + (
        [result(mappings=[]), None] if has_ledger else [None]
    )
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
    assert "created_at" not in insert
    assert str(reconciliation_runs.c.created_at.server_default.arg) == "now()"
