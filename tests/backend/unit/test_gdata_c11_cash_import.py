"""虚构流水与 authdb 隔离的临时 PostgreSQL 库，临时目录存放上传文件。"""

# ruff: noqa: ANN001, ANN003, ANN201, ANN202, S101
import datetime as dt
from uuid import UUID

import pytest
from sqlalchemy import select, update
from tests.backend.api_app import conftest as api_fixtures
from tests.backend.api_app import test_auth_t_b03 as auth_fixtures

from app.db.tables.accounts import cash_movements, import_rows
from app.importing.cash_movements import coverage_intervals, is_covered, window_covered
from app.importing.parsers import CASH_CSV, CASH_TDX, PARSERS
from app.importing.preview import BEIJING
from app.importing.text import display_width

backend, clean_env, make_settings = (
    api_fixtures.backend,
    api_fixtures.clean_env,
    api_fixtures.make_settings,
)
app_client, authdb, mkuser, session, sql = (
    auth_fixtures.app_client,
    auth_fixtures.authdb,
    auth_fixtures.mkuser,
    auth_fixtures.session,
    auth_fixtures.sql,
)

pytestmark = pytest.mark.integration
COLUMNS = [c.name for c in PARSERS[CASH_CSV].columns]
DEPOSIT = "2024-04-02,银行转证券,-13.25,09:31:00,45,fiction-a,人民币"
WITHDRAW = "20240403,证券转银行,7,,38,,人民币"


def day(n):
    return dt.date(2024, 4, n)


def bounds(start, end):
    return {"coverage_from": str(day(start)), "coverage_to": str(day(end))}


def coverage(start, end, source="declared"):
    return {"from": str(day(start)), "to": str(day(end)), "source": source}


def field_error(response, field):
    err = response["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["details"]["fields"][0]["field"] == field


@pytest.fixture
def case(session, tmp_path):
    s = session(import_storage_path=tmp_path)
    s.client.headers["X-CSRF-Token"] = s.csrf

    def call(method, path, status=200, **kwargs):
        response = s.client.request(method, f"/api/v1{path}", **kwargs)
        assert response.status_code == status, response.text
        return response.json()

    def account():
        return call("POST", "/accounts", 201, json={"alias": "虚构", "broker_name": "合成"})["id"]

    return call, account, account()


def upload(call, account, rows=(), *, raw=None, kind="cash_movements", status=201, **form):
    if raw is None:
        raw = "\n".join([",".join(COLUMNS), *rows]).encode("utf-8-sig")
    return call(
        "POST",
        "/imports",
        status,
        data={"account_id": account, "kind": kind, **form},
        files={"file": ("synthetic.txt", raw, "text/plain")},
    )


def confirm(call, path, status=200, **fields):
    body = {"mode": "all", "acknowledge_warnings": True} | fields
    return call(
        "POST",
        path + "/confirm",
        status,
        json=body,
        headers={"Idempotency-Key": path.rsplit("/", 1)[1]},
    )


def batch(call, account, rows=(), **fields):
    return "/imports/" + upload(call, account, rows, **fields)["batch_id"]


@pytest.mark.parametrize("parser", [CASH_CSV, CASH_TDX])
def test_cash_import(case, authdb, parser):
    call, _, account = case
    fake_account = "FICTION-ACCOUNT"
    records = [
        [*COLUMNS, "\u8d44\u91d1\u8d26\u53f7"],
        *([*r.split(","), fake_account] for r in (DEPOSIT, WITHDRAW, WITHDRAW)),
    ]
    if parser == CASH_CSV:
        raw = "\n".join(",".join(row) for row in records).encode("utf-8-sig")
    else:
        records[1][-1] += "\U00020000"  # 触发现有解码器的 GB18030 分支
        raw = "\n".join(
            "".join(v + " " * (20 - display_width(v)) for v in row) for row in records
        ).encode("gb18030")
    path = batch(call, account, raw=raw, **bounds(1, 3))
    detail = call("GET", path)
    assert (detail["status"], detail["parser_id"], detail["coverage"]) == (
        "previewed",
        parser,
        coverage(1, 3),
    )
    assert detail["detected_encoding"] == ("gb18030" if parser == CASH_TDX else "utf-8-sig")
    listed = call("GET", "/imports", params={"account_id": account})["items"]
    assert listed[0]["coverage"] == detail["coverage"]
    rows = call("GET", path + "/rows")["items"]
    assert fake_account not in str(rows)
    assert "fiction-a" not in str(rows)
    assert rows[0]["kind"] == "cash_movement"
    assert rows[0]["normalized"] == {
        "occurred_on": str(day(2)),
        "occurred_time": "09:31:00",
        "kind": "deposit",
        "amount": "13.25",
        "balance_after": "45.00",
        "biz_type_raw": "银行转证券",
    }
    result = confirm(call, path)
    assert result == confirm(call, path)
    assert result["written"] == dict.fromkeys(("trades", "events", "snapshot_positions"), 0) | {
        "cash_movements": 3
    }
    assert result["reconciliation"] is None
    with authdb.engine.connect() as conn:
        moves = conn.execute(
            select(cash_movements)
            .filter_by(account_id=UUID(account))
            .order_by(cash_movements.c.occurred_at)
        )
        assert [
            (r.kind, r.amount, r.occurred_at.astimezone(BEIJING).strftime("%H:%M")) for r in moves
        ] == [
            ("deposit", 13.25, "09:31"),
            ("withdraw", 7, "00:00"),
            ("withdraw", 7, "00:00"),
        ]
        assert coverage_intervals(conn, UUID(account)) == [(day(1), day(3))]


def test_inferred_and_empty(case, authdb):
    call, _, account = case
    path = batch(call, account, [DEPOSIT], coverage_from="", coverage_to="")
    assert call("GET", path)["coverage"] == coverage(2, 2, "inferred")
    field_error(confirm(call, path, 400, acknowledge_warnings=False), "acknowledge_coverage")
    assert confirm(call, path, acknowledge_coverage=True)["written"]["cash_movements"] == 1
    path = batch(call, account, **bounds(3, 4))
    assert (
        confirm(call, path, 422, acknowledge_warnings=False)["error"]["code"]
        == "IMPORT_WARNINGS_UNACKNOWLEDGED"
    )
    assert confirm(call, path)["written"]["cash_movements"] == 0
    with authdb.engine.connect() as conn:
        assert is_covered(conn, UUID(account), day(4))
    path = batch(call, account)
    assert call("GET", path)["coverage"] is None
    assert confirm(call, path, 422)["error"]["code"] == "IMPORT_NOTHING_TO_COMMIT"


def test_overlap_revert_and_account_isolation(case, authdb):
    call, new_account, a = case
    b = new_account()
    a_id, b_id = UUID(a), UUID(b)
    first = batch(call, a, [DEPOSIT], **bounds(1, 3))
    confirm(call, first)
    assert upload(call, a, [DEPOSIT])["file_findings"][0]["code"] == "IMPORT_DUPLICATE_FILE"
    retained = batch(call, a, [WITHDRAW], **bounds(2, 4))
    confirm(call, retained)
    duplicate = batch(call, a, [DEPOSIT, WITHDRAW], **bounds(2, 3))
    rows = call("GET", duplicate + "/rows")["items"]
    assert [r["dedup_status"] for r in rows] == ["duplicate_in_db"] * 2
    call("POST", duplicate + "/discard")
    with authdb.engine.connect() as conn:
        assert coverage_intervals(conn, a_id) == [(day(1), day(4))]
        assert coverage_intervals(conn, b_id) == []
        assert len(conn.execute(select(cash_movements.c.id).filter_by(account_id=a_id)).all()) == 2
    foreign = batch(call, b, [DEPOSIT], **bounds(1, 3))
    # 在隔离库制造两个账户物理键相同的情形，单靠账户参与哈希不能让本断言通过。
    with authdb.engine.begin() as conn:
        key = conn.scalar(
            select(import_rows.c.dedup_key).filter_by(batch_id=UUID(foreign.split("/")[-1]))
        )
        conn.execute(
            update(cash_movements)
            .filter_by(import_batch_id=UUID(first.split("/")[-1]))
            .values(dedup_key=key)
        )
    call("PUT", foreign + "/options", 202, json={})
    assert call("GET", foreign + "/rows")["items"][0]["dedup_status"] == "new"
    confirm(call, foreign)
    assert call("POST", first + "/revert")["status"] == "reverted"
    with authdb.engine.connect() as conn:
        assert coverage_intervals(conn, a_id) == [(day(2), day(4))]
        assert coverage_intervals(conn, b_id) == [(day(1), day(3))]
        assert conn.execute(
            select(cash_movements.c.kind).where(cash_movements.c.account_id == a_id)
        ).scalars().all() == ["withdraw"]

    replay = batch(call, b, [DEPOSIT], **bounds(1, 3))
    finding = call("GET", replay + "/rows")["items"][0]["findings"][0]
    resolve = f"{replay}/findings/{finding['id']}/resolve"
    body = {"choice": "force_import"}
    call("POST", resolve, 400, json=body)
    call("POST", resolve, json=body | {"reason": "虚构重复流水"})
    assert confirm(call, replay)["written"]["cash_movements"] == 1


def test_coverage_union_and_discard(case, authdb):
    call, _, account = case
    aid = UUID(account)
    for start, end in [(1, 3), (4, 6), (5, 6), (8, 9)]:
        confirm(call, batch(call, account, **bounds(start, end)))
    call("POST", batch(call, account, **bounds(7, 7)) + "/discard")
    with authdb.engine.connect() as conn:
        assert coverage_intervals(conn, aid) == [(day(1), day(6)), (day(8), day(9))]
        assert window_covered(conn, aid, day(2), day(6))
        assert not is_covered(conn, aid, day(7))
        assert not window_covered(conn, aid, day(6), day(8))


@pytest.mark.parametrize(
    ("kind", "form", "field"),
    [
        ("cash_movements", bounds(3, 2), "coverage_to"),
        ("trades", bounds(1, 2), "coverage_from"),
    ],
)
def test_upload_validation(case, kind, form, field):
    call, _, account = case
    field_error(upload(call, account, kind=kind, status=400, **form), field)


def test_row_checks_options_and_future(case):
    call, _, account = case
    raw_rows = [
        DEPOSIT,
        WITHDRAW.replace("证券转银行", "利息"),
        WITHDRAW.replace("人民币", "美元"),
        DEPOSIT.replace("-13.25", "0"),
        DEPOSIT.replace("-13.25", "bad"),
        DEPOSIT.replace("2024-04-02", "2024-04-31"),
        DEPOSIT.replace("2024-04-02", "2024-04-04"),
    ]
    path = batch(call, account, raw_rows, **bounds(1, 3))
    rows = call("GET", path + "/rows")["items"]
    assert [(r["status"], r["findings"][0]["code"]) for r in rows[1:]] == [
        ("skipped", "IMPORT_UNKNOWN_BIZ_TYPE"),
        ("skipped", "IMPORT_UNSUPPORTED_CURRENCY"),
        ("error", "IMPORT_INVALID_NUMBER"),
        ("error", "IMPORT_INVALID_NUMBER"),
        ("error", "IMPORT_INVALID_DATE"),
        ("error", "IMPORT_INVALID_DATE"),
    ]
    trades = batch(call, account, kind="trades")
    assert call("GET", trades)["coverage"] is None
    for target, parser in [(trades, CASH_CSV), (path, "tdx_trades_v1")]:
        field_error(call("PUT", target + "/options", 400, json={"parser_id": parser}), "parser_id")
    field_error(call("PUT", trades + "/options", 400, json=bounds(4, 5)), "coverage_from")
    call("PUT", path + "/options", 202, json={"parser_id": CASH_TDX, **bounds(4, 5)})
    assert call("GET", path)["status"] == "failed"
    call("PUT", path + "/options", 202, json={"parser_id": CASH_CSV})
    assert call("GET", path)["coverage"] == coverage(4, 5)
    assert call("GET", path + "/rows")["items"][0]["status"] == "error"
    call("PUT", path + "/options", 202, json=bounds(1, 3) | {"coverage_to": "9999-12-31"})
    assert (
        confirm(call, path, 422)["error"]["details"]["findings"][0]["code"] == "IMPORT_FUTURE_DATE"
    )
    missing = batch(call, account, raw=",".join(COLUMNS[:2]).encode("utf-8-sig"))
    assert call("GET", missing)["status"] == "failed"
    assert (
        confirm(call, missing, 422)["error"]["details"]["findings"][0]["code"]
        == "IMPORT_REQUIRED_COLUMN_MISSING"
    )
