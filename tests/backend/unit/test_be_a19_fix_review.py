"""BE-A19 评审修复的离线回归，SQL 与事务交错均使用虚构夹具。"""

import datetime as dt
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call
from uuid import uuid4

import pytest
from app.aggregates import service
from app.api.v1 import accounts, imports
from app.common.pagination import PageParams
from app.config import Settings
from app.db.tables.accounts import reconciliation_runs
from app.importing import findings, pipeline
from app.importing.preview import RowResult
from fastapi import Response
from sqlalchemy import Connection, Engine
from sqlalchemy.dialects import postgresql

from tests.backend.unit.be_a19_fixtures import a19_client, freeze_clock, get_json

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


def test_first_account_created_during_list_is_default_after_reading_rows(monkeypatch):
    user_id = uuid4()
    row = SimpleNamespace(id=uuid4(), broker_label="虚构券商", name="虚构账户", created_at=AT)
    engine = MagicMock(spec=Engine)
    conn = Mock(spec=Connection)
    engine.connect.return_value.__enter__.return_value = conn
    list_result = result(all=[row])
    selector = Mock(wraps=service.select_account)
    order = Mock()
    order.attach_mock(list_result.all, "read_rows")
    order.attach_mock(selector, "select_account")

    def execute(statement):
        query = sql(statement)
        if query.startswith("SELECT app.accounts.id FROM app.accounts"):
            # 模拟首户在列表查询开始时已提交，更早查默认户会读到空结果。
            return result(scalar_one_or_none=row.id if list_result.all.called else None)
        return list_result

    conn.execute.side_effect = execute
    freeze_clock(monkeypatch, (accounts,), AT)
    monkeypatch.setattr(service, "select_account", selector)
    monkeypatch.setattr(accounts, "_masked_codes", Mock(return_value={}))
    output = accounts.list_accounts(
        SimpleNamespace(user_id=user_id),
        engine,
        Settings.model_construct(app_env="test"),
        PageParams(limit=2, cursor=None),
    )
    selector.assert_called_once_with(conn, user_id, None, at=AT)
    assert order.mock_calls == [call.read_rows(), call.select_account(conn, user_id, None, at=AT)]
    assert [(item["id"], item["is_default"]) for item in output.items] == [(row.id, True)]


@pytest.mark.parametrize("mode", ["first-page", "second-page", "archived-only"])
def test_account_list_sql_and_global_default_match_u11(monkeypatch, mode):
    now = dt.datetime(2026, 12, 7, 2, tzinfo=dt.UTC)
    owner = SimpleNamespace(id=uuid4(), role="user")
    default = SimpleNamespace(
        id=uuid4(),
        name="虚构默认账户",
        broker_label="虚构券商",
        created_at=dt.datetime(2026, 12, 3, tzinfo=dt.UTC),
        archived_at=now if mode == "archived-only" else None,
    )
    oldest_new = dt.datetime(2026, 12, 4, tzinfo=dt.UTC)
    count = {"first-page": 1, "second-page": 50, "archived-only": 0}[mode]
    newer = [
        SimpleNamespace(
            id=uuid4(),
            name="虚构新账户",
            broker_label="虚构券商",
            created_at=oldest_new + dt.timedelta(minutes=offset),
        )
        for offset in reversed(range(count))
    ]
    active = newer + ([default] if default.archived_at is None else [])
    masked_rows = Mock(return_value=result(all=[]))
    conn = Mock(spec=Connection)
    engine = MagicMock(spec=Engine)
    engine.connect.return_value.__enter__.return_value = conn
    write_conn = Mock(spec=Connection)
    engine.begin.return_value.__enter__.return_value = write_conn
    write_conn.execute.side_effect = [
        None,
        result(
            one=SimpleNamespace(
                id=uuid4(),
                name="虚构创建账户",
                broker_label="虚构券商",
                created_at=now,
            )
        ),
        None,
    ]
    selector = Mock(wraps=service.select_account)
    freeze_clock(monkeypatch, (accounts,), now)
    monkeypatch.setattr(service, "select_account", selector)

    def execute(statement):
        query = sql(statement)
        params = statement.compile(dialect=postgresql.dialect()).params
        if query.startswith("SELECT anon_1.account_id"):
            return masked_rows(statement)
        assert "WHERE app.accounts.user_id =" in query
        assert "AND app.accounts.archived_at IS NULL" in query
        if query.startswith("SELECT app.accounts.id FROM app.accounts"):
            assert "max(app.import_batches.committed_at)" in query
            assert "app.import_batches.account_id = app.accounts.id" in query
            assert "AND app.import_batches.user_id =" in query
            assert "AND app.import_batches.status =" in query
            assert "AND app.import_batches.committed_at <=" in query
            assert "NULLS LAST, app.accounts.created_at ASC, app.accounts.id ASC" in query
            assert params == {
                "user_id_1": owner.id,
                "user_id_2": owner.id,
                "status_1": "committed",
                "committed_at_1": now,
                "param_1": 1,
            }
            return result(scalar_one_or_none=default.id if active else None)

        assert query.startswith("SELECT app.accounts.id, app.accounts.user_id,")
        assert "ORDER BY app.accounts.created_at DESC, app.accounts.id DESC" in query
        assert params.pop("user_id_1") == owner.id
        assert params.pop("param_1") == 51
        if "app.accounts.created_at <" in query:
            assert mode == "second-page"
            assert "OR app.accounts.created_at =" in query and "AND app.accounts.id <" in query
            assert params == {
                "created_at_1": newer[-1].created_at,
                "created_at_2": newer[-1].created_at,
                "id_1": newer[-1].id,
            }
            return result(all=[default])
        assert params == {}
        return result(all=active)

    conn.execute.side_effect = execute
    with a19_client(engine, Settings.model_construct(app_env="test"), owner) as client:
        first = get_json(client, "/accounts", limit=50)
        if mode == "second-page":
            assert first["next_cursor"]
            second = get_json(client, "/accounts", limit=50, cursor=first["next_cursor"])
            assert [(item["id"], item["is_default"]) for item in second["items"]] == [
                (str(default.id), True)
            ]
            assert second["next_cursor"] is None
        else:
            assert first["next_cursor"] is None
        expected_calls = 2 if mode == "second-page" else 1
        assert selector.call_args_list == [call(conn, owner.id, None, at=now)] * expected_calls
        assert engine.connect.call_count == expected_calls
        engine.begin.assert_not_called()
        selector.reset_mock()
        created = client.post(
            "/accounts", json={"alias": "虚构创建账户", "broker_name": "虚构券商"}
        )

    assert len(first["items"]) == min(50, len(active))
    assert all(type(item["is_default"]) is bool for item in first["items"])
    assert [item["id"] for item in first["items"] if item["is_default"]] == (
        [str(default.id)] if mode == "first-page" else []
    )
    if mode == "archived-only":
        masked_rows.assert_not_called()
    selector.assert_not_called()
    assert created.status_code == 201
    assert set(created.json()) == {
        "id",
        "alias",
        "broker_name",
        "shareholder_code_masked",
        "fund_account_masked",
        "created_at",
    }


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
