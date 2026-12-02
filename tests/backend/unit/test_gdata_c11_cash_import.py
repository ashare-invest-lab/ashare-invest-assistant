"""虚构流水与 authdb 隔离的临时 PostgreSQL 库，临时目录存放上传文件。"""

# ruff: noqa: ANN001, ANN003, ANN201, ANN202, S101
import datetime as dt
from uuid import UUID

import pytest
from sqlalchemy import select, update
from tests.backend.api_app.conftest import backend, clean_env, make_settings  # noqa: F401
from tests.backend.api_app.test_auth_t_b03 import app_client, mkuser, sql  # noqa: F401
from tests.backend.api_app.test_auth_t_b03 import authdb as authdb
from tests.backend.api_app.test_auth_t_b03 import session as session

from app.db.tables.accounts import account_events, cash_movements, holdings, import_rows, trades
from app.importing.cash_movements import coverage_intervals, is_covered, window_covered
from app.importing.parsers import CASH_CSV, CASH_TDX, PARSERS
from app.importing.preview import BEIJING
from app.importing.text import display_width

pytestmark = pytest.mark.integration
COLUMNS = [c.name for c in PARSERS[CASH_CSV].columns]
DEPOSIT = "2026-03-02,银行转证券,-13.25,09:31:00,45,fiction-a,人民币"
WITHDRAW = "20260303,证券转银行,7,,38,,人民币"


def day(n):
    return dt.date(2026, 3, n)


def bounds(start, end):
    return {"coverage_from": str(day(start)), "coverage_to": str(day(end))}


def coverage(start, end, source="declared"):
    return {"from": str(day(start)), "to": str(day(end)), "source": source}


def field_error(response, field):
    err = response["error"]
    assert err["code"] == "VALIDATION_ERROR"
    assert err["details"]["fields"][0]["field"] == field


@pytest.fixture
def case(session, tmp_path, authdb):
    s = session(import_storage_path=tmp_path)
    s.client.headers["X-CSRF-Token"] = s.csrf

    def call(method, path, status=200, **kwargs):
        response = s.client.request(method, f"/api/v1{path}", **kwargs)
        assert response.status_code == status, response.text
        return response.json()

    def account():
        return call("POST", "/accounts", 201, json={"alias": "虚构", "broker_name": "合成"})["id"]

    with authdb.engine.connect() as conn:
        yield call, account, account(), conn


def upload(call, account, rows=(), *, raw=None, kind="cash_movements", status=201, **form):
    if raw is None:
        raw = "\n".join([",".join(COLUMNS), *rows]).encode("utf-8-sig")
    data = {"account_id": account, "kind": kind, **form}
    files = {"file": ("synthetic.txt", raw, "text/plain")}
    return call("POST", "/imports", status, data=data, files=files)


def confirm(call, path, status=200, **fields):
    body = {"mode": "all", "acknowledge_warnings": True} | fields
    headers = {"Idempotency-Key": path.rsplit("/", 1)[1]}
    return call("POST", path + "/confirm", status, json=body, headers=headers)


def confirm_error(call, path, code, **fields):
    err = confirm(call, path, 422, **fields)["error"]
    assert err["code"] == code
    return err.get("details")


def batch(call, account, rows=(), **fields):
    return "/imports/" + upload(call, account, rows, **fields)["batch_id"]


def moves_for(account):
    return select(cash_movements).filter_by(account_id=UUID(account))


def fixed_width(records, encoding="utf-8-sig"):
    return "\n".join(
        "".join(v + " " * (20 - display_width(v)) for v in row) for row in records
    ).encode(encoding)


@pytest.mark.parametrize("parser", [CASH_CSV, CASH_TDX])
def test_cash_import(case, parser):
    call, _, account, conn = case
    fake_account = "FICTION-ACCOUNT"
    records = [[*COLUMNS, "\u8d44\u91d1\u8d26\u53f7"]]
    records.extend([*r.split(","), fake_account] for r in (DEPOSIT, WITHDRAW, WITHDRAW, DEPOSIT))
    if parser == CASH_CSV:
        raw = "\n".join(",".join(row) for row in records).encode("utf-8-sig")
    else:
        records[1][-1] += "\U00020000"  # 触发现有解码器的 GB18030 分支
        raw = fixed_width(records, "gb18030")
    path = batch(call, account, raw=raw, **bounds(1, 3))
    detail = call("GET", path)
    assert detail["coverage"] == coverage(1, 3)
    assert (detail["status"], detail["parser_id"]) == ("previewed", parser)
    assert detail["detected_encoding"] == ("gb18030" if parser == CASH_TDX else "utf-8-sig")
    listed = call("GET", "/imports", params={"account_id": account})["items"]
    assert listed[0]["coverage"] == detail["coverage"]
    rows = call("GET", path + "/rows")["items"]
    assert fake_account not in str(rows)
    assert "fiction-a" not in str(rows)
    assert rows[0]["kind"] == "cash_movement"
    assert (rows[-1]["status"], rows[-1]["dedup_status"]) == ("skipped", "duplicate_in_file")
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
    empty = dict.fromkeys(("trades", "events", "snapshot_positions"), 0)
    assert result["written"] == empty | {"cash_movements": 3}
    assert result["reconciliation"] is None
    moves = conn.execute(moves_for(account).order_by(cash_movements.c.occurred_at))
    actual = [
        (r.kind, r.amount, r.occurred_at.astimezone(BEIJING).strftime("%H:%M")) for r in moves
    ]
    withdraw = ("withdraw", 7, "00:00")
    assert actual == [("deposit", 13.25, "09:31"), withdraw, withdraw]
    assert coverage_intervals(conn, UUID(account)) == [(day(1), day(3))]


def test_inferred_and_empty(case):
    call, _, account, conn = case
    path = batch(call, account, [DEPOSIT], coverage_from="", coverage_to="")
    assert call("GET", path)["coverage"] == coverage(2, 2, "inferred")
    field_error(confirm(call, path, 400, acknowledge_warnings=False), "acknowledge_coverage")
    assert confirm(call, path, acknowledge_coverage=True)["written"]["cash_movements"] == 1
    path = batch(call, account, **bounds(3, 4))
    confirm_error(call, path, "IMPORT_WARNINGS_UNACKNOWLEDGED", acknowledge_warnings=False)
    assert confirm(call, path)["written"]["cash_movements"] == 0
    assert is_covered(conn, UUID(account), day(4))
    path = batch(call, account)
    assert call("GET", path)["coverage"] is None
    confirm_error(call, path, "IMPORT_NOTHING_TO_COMMIT")


def test_overlap_revert_and_account_isolation(case):
    call, new_account, a, conn = case
    b, aid = new_account(), UUID(a)
    deposit = "2026-03-03,银行转证券,200,,,fiction-b,人民币"
    first = batch(call, a, [deposit], **bounds(2, 6))
    assert confirm(call, first)["written"]["cash_movements"] == 1
    retained = batch(call, a, [deposit], **bounds(3, 6))
    row = call("GET", retained + "/rows")["items"][0]
    assert (row["status"], row["dedup_status"]) == ("warning", "duplicate_in_db")
    assert row["findings"][0]["code"] == "IMPORT_DUPLICATE_IN_DB"
    assert row["findings"][0]["resolution_choices"] == []
    assert call("GET", retained)["file_findings"][0]["code"] == "IMPORT_DUPLICATE_FILE"
    warnings_code = "IMPORT_WARNINGS_UNACKNOWLEDGED"
    warning = confirm_error(call, retained, warnings_code, acknowledge_warnings=False)
    assert "IMPORT_DUPLICATE_IN_DB" in warning["codes"]
    assert confirm(call, retained, mode="valid_rows_only")["written"]["cash_movements"] == 1
    copies = conn.execute(moves_for(a)).all()
    assert len(copies) == 2
    assert copies[0].dedup_key == copies[1].dedup_key
    assert {r.amount for r in copies} == {200}
    assert coverage_intervals(conn, aid) == [(day(2), day(6))]
    assert window_covered(conn, aid, day(2), day(6))
    assert coverage_intervals(conn, UUID(b)) == []
    assert call("POST", first + "/revert")["status"] == "reverted"
    copy = conn.execute(moves_for(a)).one()
    assert str(copy.import_batch_id) == retained.split("/")[-1]
    assert copy.dedup_key == copies[0].dedup_key
    assert coverage_intervals(conn, aid) == [(day(3), day(6))]
    assert window_covered(conn, aid, day(3), day(6))
    assert not window_covered(conn, aid, day(2), day(6))
    foreign = batch(call, b, [deposit], **bounds(3, 6))
    # 隔离库中制造不同账户的物理同键，验证查询本身按账户隔离。
    foreign_id = UUID(foreign.rsplit("/", 1)[1])
    key = conn.scalar(select(import_rows.c.dedup_key).filter_by(batch_id=foreign_id))
    conn.execute(update(cash_movements).where(cash_movements.c.id == copy.id).values(dedup_key=key))
    conn.commit()
    call("PUT", foreign + "/options", 202, json={})
    assert call("GET", foreign + "/rows")["items"][0]["dedup_status"] == "new"
    confirm(call, foreign)
    assert call("POST", retained + "/revert")["status"] == "reverted"
    assert coverage_intervals(conn, aid) == []
    assert not window_covered(conn, aid, day(3), day(6))
    assert conn.execute(moves_for(a)).all() == []
    assert coverage_intervals(conn, UUID(b)) == [(day(3), day(6))]
    assert conn.execute(moves_for(b)).one().dedup_key == key


@pytest.mark.parametrize(
    ("amount_and_tail", "code"),
    [
        pytest.param(b"bad,,,,CNY", "IMPORT_INVALID_NUMBER", id="amount"),
        pytest.param(b'"100,,,,CNY', "IMPORT_ROW_COLUMN_MISMATCH", id="csv"),
        pytest.param(b"\xff,,,,CNY", "IMPORT_ROW_DECODE_ERROR", id="decode"),
    ],
)
def test_partial_confirm_requires_complete_coverage(case, amount_and_tail, code):
    call, _, a, conn = case
    header = ",".join(COLUMNS)
    prefix = f"{header}\n20260302,银行转证券,100,,,,CNY\n20260303,银行转证券,"
    raw = prefix.encode("utf-8-sig") + amount_and_tail + "\n20260304,证券转银行,100,,,,CNY".encode()
    path = batch(call, a, raw=raw, **bounds(2, 4))
    for mode in ("all", "valid_rows_only"):
        err = confirm_error(call, path, "IMPORT_ROW_ERRORS", mode=mode)
        assert err["error_rows"] == [3]
        (finding,) = err["findings"]
        assert (finding["row_no"], finding["code"]) == (3, code)
        detail = call("GET", path)
        assert (detail["status"], detail["coverage"]) == ("previewed", coverage(2, 4))
        assert coverage_intervals(conn, UUID(a)) == []
        assert conn.execute(moves_for(a)).all() == []
    if code != "IMPORT_INVALID_NUMBER":
        return
    call("PUT", path + "/options", 202, json=bounds(2, 2))
    preview = call("GET", path + "/rows")["items"]
    assert [r["findings"][0]["code"] for r in preview[1:]] == ["IMPORT_INVALID_DATE"] * 2
    assert confirm_error(call, path, "IMPORT_ROW_ERRORS")["error_rows"] == [3, 4]
    assert confirm(call, path, mode="valid_rows_only")["written"]["cash_movements"] == 1
    assert coverage_intervals(conn, UUID(a)) == [(day(2), day(2))]
    assert not window_covered(conn, UUID(a), day(2), day(4))
    assert conn.execute(moves_for(a)).one().amount == 100


def test_coverage_union_and_discard(case):
    call, _, account, conn = case
    aid = UUID(account)
    for start, end in [(1, 3), (4, 6), (5, 6), (8, 9)]:
        confirm(call, batch(call, account, **bounds(start, end)))
    call("POST", batch(call, account, **bounds(7, 7)) + "/discard")
    assert coverage_intervals(conn, aid) == [(day(1), day(6)), (day(8), day(9))]
    assert window_covered(conn, aid, day(2), day(6))
    assert not is_covered(conn, aid, day(7))
    assert not window_covered(conn, aid, day(6), day(8))


def test_coverage_endpoints(case):
    call, _, account, _ = case
    path = batch(call, account, [DEPOSIT, WITHDRAW], **bounds(2, 2))
    options = path + "/options"
    assert call("GET", path)["coverage"] == coverage(2, 2)
    for given, missing in [("coverage_from", "coverage_to"), ("coverage_to", "coverage_from")]:
        single = {given: str(day(2))}
        field_error(upload(call, account, status=400, **single), missing)
        for body in (single, single | {missing: None}):
            field_error(call("PUT", options, 400, json=body), missing)
        field_error(call("PUT", options, 400, json={given: None}), given)
    field_error(upload(call, account, status=400, **bounds(3, 2)), "coverage_to")
    field_error(call("PUT", options, 400, json=bounds(3, 2)), "coverage_to")
    field_error(upload(call, account, kind="trades", status=400, **bounds(2, 3)), "coverage_from")
    call("PUT", options, 202, json=dict.fromkeys(bounds(2, 3)))
    assert call("GET", path)["coverage"] == coverage(2, 3, "inferred")


def test_row_checks_options_and_future(case):
    call, _, account, _ = case
    cases = [
        ("20260303,利息,7,,,,CNY", "skipped", "IMPORT_UNKNOWN_BIZ_TYPE"),
        ("20260303,银证转出,7,,,,USD", "skipped", "IMPORT_UNSUPPORTED_CURRENCY"),
        ("20260302,银证转入,0,,,,CNY", "error", "IMPORT_INVALID_NUMBER"),
        ("20260302,银证转入,bad,,,,CNY", "error", "IMPORT_INVALID_NUMBER"),
        ("20260332,银证转入,7,,,,CNY", "error", "IMPORT_INVALID_DATE"),
        ("20260304,银证转入,7,,,,CNY", "error", "IMPORT_INVALID_DATE"),
        ("20260302,银证转入", "error", "IMPORT_ROW_COLUMN_MISMATCH"),
        ("20260304,银证转入", "error", "IMPORT_INVALID_DATE"),
    ]
    path = batch(call, account, [DEPOSIT, *(row for row, _, _ in cases)], **bounds(1, 3))
    rows = call("GET", path + "/rows")["items"][1:]
    assert [(r["status"], r["findings"][0]["code"]) for r in rows] == [case[1:] for case in cases]
    errors = confirm_error(call, path, "IMPORT_ROW_ERRORS", mode="valid_rows_only")
    assert rows[-1]["findings"][0]["params"]["outside_coverage"] is True
    assert errors["error_rows"] == [5, 6, 7, 9]
    trade_batch = batch(call, account, kind="trades")
    assert call("GET", trade_batch)["coverage"] is None
    for target, parser in [(trade_batch, CASH_CSV), (path, "tdx_trades_v1")]:
        field_error(call("PUT", target + "/options", 400, json={"parser_id": parser}), "parser_id")
    field_error(call("PUT", trade_batch + "/options", 400, json=bounds(4, 5)), "coverage_from")
    call("PUT", path + "/options", 202, json={"parser_id": CASH_TDX, **bounds(4, 5)})
    assert call("GET", path)["status"] == "failed"
    call("PUT", path + "/options", 202, json={"parser_id": CASH_CSV})
    assert call("GET", path)["coverage"] == coverage(4, 5)
    assert call("GET", path + "/rows")["items"][0]["status"] == "error"
    call("PUT", path + "/options", 202, json=bounds(1, 3) | {"coverage_to": "9999-12-31"})
    errors = confirm_error(call, path, "IMPORT_FILE_ERRORS")
    assert errors["findings"][0]["code"] == "IMPORT_FUTURE_DATE"
    missing = batch(call, account, raw=",".join(COLUMNS[:2]).encode("utf-8-sig"))
    assert call("GET", missing)["status"] == "failed"
    errors = confirm_error(call, missing, "IMPORT_FILE_ERRORS")
    assert errors["findings"][0]["code"] == "IMPORT_REQUIRED_COLUMN_MISSING"


@pytest.mark.parametrize("parser", [CASH_CSV, CASH_TDX])
def test_short_rows_keep_identifiable_fields(case, parser):
    call, _, account, conn = case
    records = [COLUMNS, ["20260302", "银行转证券", "100"], ["20260303", "利息"], ["20260304"]]
    raw = (
        "\n".join(",".join(row) for row in records).encode("utf-8-sig")
        if parser == CASH_CSV
        else fixed_width(records)
    )
    path = batch(call, account, raw=raw, **bounds(2, 3))
    valid, skipped, outside = call("GET", path + "/rows")["items"]
    assert valid["status"] == "ok"
    assert (skipped["status"], skipped["findings"][0]["code"]) == (
        "skipped",
        "IMPORT_UNKNOWN_BIZ_TYPE",
    )
    assert outside["findings"][0]["params"]["outside_coverage"] is True
    assert confirm_error(call, path, "IMPORT_ROW_ERRORS")["error_rows"] == [4]
    assert confirm(call, path, mode="valid_rows_only")["written"]["cash_movements"] == 1
    assert conn.execute(moves_for(account)).one().amount == 100


@pytest.mark.parametrize("line", ["20260302,银行转证券", "20260302", DEPOSIT + ",extra"])
def test_unwritable_row_blocks_coverage(case, line):
    call, _, account, conn = case
    path = batch(call, account, [line], **bounds(2, 2))
    for mode in ("valid_rows_only", "all"):
        err = confirm_error(call, path, "IMPORT_ROW_ERRORS", mode=mode)
        assert err["error_rows"] == [2]
        assert err["findings"][0]["code"] == "IMPORT_ROW_COLUMN_MISMATCH"
        assert "outside_coverage" not in err["findings"][0]["params"]
    assert coverage_intervals(conn, UUID(account)) == []


def reordered_cash_file(parser: str, *cells: str) -> bytes:
    records = [[COLUMNS[0], COLUMNS[3], *COLUMNS[1:3]], cells]
    if parser == CASH_CSV:
        return "\n".join(",".join(row) for row in records).encode("utf-8-sig")
    return fixed_width(records)


@pytest.mark.parametrize("parser", [CASH_CSV, CASH_TDX])
@pytest.mark.parametrize("date", ["20260302", "20260304"], ids=["inside", "outside"])
def test_reordered_header_short_row_blocks_coverage(case, parser, date):
    call, _, account, conn = case
    raw = reordered_cash_file(parser, date, "银证转入", "7")
    path = batch(call, account, raw=raw, **bounds(2, 2))
    assert call("GET", path)["parser_id"] == parser
    for mode in ("valid_rows_only", "all"):
        err = confirm_error(call, path, "IMPORT_ROW_ERRORS", mode=mode)
        assert err["error_rows"] == [2]
        (finding,) = err["findings"]
        assert (finding["row_no"], finding["code"]) == (2, "IMPORT_ROW_COLUMN_MISMATCH")
        assert "outside_coverage" not in finding["params"]
        assert call("GET", path)["status"] == "previewed"
        assert conn.execute(moves_for(account)).all() == []
        assert not is_covered(conn, UUID(account), day(2))


@pytest.mark.parametrize("parser", [CASH_CSV, CASH_TDX])
def test_reordered_header_complete_row_imports(case, parser):
    call, _, account, conn = case
    raw = reordered_cash_file(parser, "20260302", "09:31:00", "银证转入", "7")
    path = batch(call, account, raw=raw, **bounds(2, 2))
    assert call("GET", path)["parser_id"] == parser
    assert confirm(call, path)["written"]["cash_movements"] == 1
    move = conn.execute(moves_for(account)).one()
    assert (move.kind, move.amount) == ("deposit", 7)
    assert move.occurred_at.astimezone(BEIJING).time() == dt.time(9, 31)
    assert is_covered(conn, UUID(account), day(2))


def test_tdx_total_with_mapped_business_blocks_coverage(case):
    call, _, account, conn = case
    raw = fixed_width(
        [["备注", *COLUMNS[:3]], ["合计", "20260302", "银证转入", "bad"], ["合计", "0"]]
    )
    path = batch(call, account, raw=raw, **bounds(2, 2))
    err = confirm_error(call, path, "IMPORT_ROW_ERRORS", mode="valid_rows_only")
    assert err["error_rows"] == [2]
    assert err["findings"][0]["code"] == "IMPORT_INVALID_NUMBER"
    assert call("GET", path)["status"] == "previewed"
    assert coverage_intervals(conn, UUID(account)) == []
    assert conn.execute(moves_for(account)).all() == []


def test_duplicate_keeps_original_amount_and_time(case):
    call, _, account, conn = case
    first = batch(call, account, [DEPOSIT.replace("-13.25", "100")], **bounds(1, 2))
    confirm(call, first)
    second = batch(call, account, [DEPOSIT.replace("-13.25,09:31", "120,11:30")], **bounds(2, 3))
    row = call("GET", second + "/rows")["items"][0]
    assert (row["status"], row["findings"][0]["code"]) == ("warning", "IMPORT_DUPLICATE_IN_DB")
    assert confirm(call, second)["written"]["cash_movements"] == 1
    copies = conn.execute(moves_for(account)).all()
    assert len(copies) == 2
    assert len({r.dedup_key for r in copies}) == 1
    assert {r.amount for r in copies} == {100}
    assert {r.occurred_at.astimezone(BEIJING).time() for r in copies} == {dt.time(9, 31)}
    call("POST", first + "/revert")
    retained = conn.execute(moves_for(account)).one()
    assert retained.amount == 100
    assert retained.import_batch_id == UUID(second.rsplit("/", 1)[1])
    assert coverage_intervals(conn, UUID(account)) == [(day(2), day(3))]


def test_trade_confirm_and_revert(case):
    call, _, account, conn = case
    header = [col.name for col in PARSERS["tdx_trades_v1"].columns if col.required]
    raw = fixed_width(
        [
            header,
            ["20260302", "600123", "买入", "100", "10", "1000"],
            ["20260303", "600123", "转托管转入", "50", "0", "0"],
        ]
    )
    path = batch(call, account, kind="trades", raw=raw)
    for field in ("acknowledge_coverage", "unexpected"):
        response = confirm(call, path, 400, **{field: True})
        field_error(response, field)
        assert response["error"]["details"]["fields"][0]["issue"] == "unknown field"
    result = confirm(call, path)["written"]
    assert (result["trades"], result["events"]) == (1, 1)
    # 同幂等键已有成功响应时，显式 false 也必须经过字段校验。
    field_error(confirm(call, path, 400, acknowledge_coverage=False), "acknowledge_coverage")
    bid = UUID(path.rsplit("/", 1)[1])
    trade = select(trades.c.voided_at, trades.c.void_reason).filter_by(import_batch_id=bid)
    event = select(account_events.c.id).filter_by(import_batch_id=bid)
    position = select(holdings.c.quantity).filter_by(account_id=UUID(account))
    assert conn.execute(trade).one().voided_at is None
    assert conn.execute(event).one()
    assert conn.execute(position).scalar_one() == 150
    assert call("POST", path + "/revert")["status"] == "reverted"
    voided = conn.execute(trade).one()
    assert voided.voided_at is not None
    assert voided.void_reason == f"batch_reverted:{bid}"
    assert conn.execute(event).first() is None
    assert conn.execute(position).first() is None


def test_positions_reject_coverage_acknowledgement(case):
    call, _, account, _ = case
    path = batch(call, account, kind="positions")
    field_error(confirm(call, path, 400, acknowledge_coverage=False), "acknowledge_coverage")


@pytest.mark.parametrize(
    ("scenario", "verified", "pending"),
    [
        ("pre-sale", {}, set()),
        ("wrong-pre-sale", {"quantity_mismatch": "-10", "cash_gap": "-10.00"}, set()),
        ("cost-before-sale", {"cost_differs": "-1.0000"}, set()),
        ("post-sale", {}, set()),
        ("manual-no-file", {}, set()),
        ("zero-balance", {}, set()),
        ("tied-last-trades", {}, {"cash_gap"}),
        ("no-snapshot-cash", {}, {"cash_gap"}),
        ("sibling-currency", {}, {"cash_gap", "cost_differs"}),
        ("no-balance", {}, {"cash_gap"}),
        ("partial", {"missing_in_ours": "-100"}, {"cash_gap"}),
        ("chain-before-cut", {"cash_chain_break": "1"}, set()),
        ("chain-after-cut", {}, set()),
        ("chain-continuous", {}, set()),
        ("chain-with-movement", {}, {"cash_chain_break"}),
        ("chain-interleaved", {}, {"cash_chain_break"}),
        ("chain-unknown-time", {}, {"cash_chain_break"}),
        ("chain-tied", {}, {"cash_chain_break"}),
        ("chain-unbound", {}, {"cash_chain_break"}),
        ("chain-duplicate", {}, {"cash_chain_break"}),
        ("chain-no-net", {}, {"cash_chain_break"}),
        ("later-opening", {}, set()),
        ("later-event", {}, set()),
        ("earlier-event", {"quantity_mismatch": "10"}, set()),
        ("undated-event", {}, {"quantity_mismatch"}),
        ("same-second", {}, {"cash_gap", "quantity_mismatch"}),
        ("undated-sale", {}, {"cash_gap", "quantity_mismatch"}),
        ("cash-before-cut", {}, {"cash_gap"}),
        ("cash-after-cut", {}, set()),
        ("unknown-quantity", {}, {"quantity_mismatch"}),
        ("assumed-time", {}, {"cash_gap", "quantity_mismatch"}),
    ],
)
def test_recon_asof(case, scenario, verified, pending):
    """A new reconciliation must not borrow the live ledger's later cash or quantities."""
    from sqlalchemy import insert

    from app.db.tables.accounts import (
        accounts,
        broker_position_snapshot_items,
        broker_position_snapshots,
        import_batches,
        import_files,
        opening_positions,
        reconciliation_items,
        reconciliation_runs,
    )
    from app.importing.pipeline import run_reconciliation

    _, _, ident, conn = case
    aid = UUID(ident)
    owner = conn.execute(select(accounts.c.user_id).where(accounts.c.id == aid)).scalar_one()
    code = "999991.SH"

    def put(table, **values):
        return conn.execute(insert(table).values(**values).returning(table.c.id)).scalar_one()

    def at(n, h):
        return dt.datetime.combine(day(n), dt.time(h), BEIJING).astimezone(dt.UTC)

    chain = scenario.startswith("chain-")
    manual = scenario == "manual-no-file"
    after = scenario in {"post-sale", "no-balance", "partial", "manual-no-file"} or (
        chain and scenario != "chain-after-cut"
    )
    cutoff = at(3, 16 if after else 10)
    source = put(import_batches, account_id=aid, user_id=owner, kind="trades", status="previewed")
    parts = 2 if scenario in {"tied-last-trades", "chain-tied"} else 1
    buys = []
    for i in range(parts):
        # A prior upload is a separate statement unless testing the same file.
        first = (
            source
            if chain
            else put(
                import_batches, account_id=aid, user_id=owner, kind="trades", status="committed"
            )
        )
        buy = put(
            trades,
            account_id=aid,
            user_id=owner,
            source="manual" if manual else "import",
            import_batch_id=None if manual else first,
            import_row_no=i + 2,
            security_code=code,
            side="buy",
            quantity=200 // parts,
            price=5,
            trade_date=day(2),
            traded_at=at(2, 14),
            cash_balance_after=0 if scenario == "zero-balance" else 1000 + i * 500,
        )
        buys.append(buy)
    sale = put(
        trades,
        account_id=aid,
        user_id=owner,
        source="manual" if manual else "import",
        import_batch_id=None if manual else source,
        import_row_no=1,
        security_code=code,
        side="sell",
        quantity=200,
        price=5,
        trade_date=day(3),
        traded_at={"undated-sale": None, "same-second": cutoff}.get(scenario, at(3, 14)),
        cash_balance_after=None if scenario in {"no-balance", "partial"} else 2000,
        net_amount={"chain-continuous": 1000, "chain-no-net": None}.get(
            scenario, 990 if chain else 1000
        ),
    )
    if chain:
        file = put(
            import_files,
            batch_id=source,
            original_filename="synthetic.txt",
            size_bytes=1,
            sha256="f" * 64,
            storage_path="synthetic",
        )
        for n, tid in enumerate((sale, *buys), 1):
            # Reversed file. The source warning can miss a real break or assert a false one.
            flag = n == 2 and scenario != "chain-before-cut"
            put(
                import_rows,
                batch_id=source,
                file_id=None if scenario == "chain-unbound" and n == 1 else file,
                row_no=n,
                kind="trade",
                status="warning",
                committed_trade_id=tid,
                findings=[{"code": "IMPORT_CASH_CHAIN_BREAK"}] if flag else [],
            )
        if scenario == "chain-duplicate":
            put(
                import_rows,
                batch_id=source,
                file_id=file,
                row_no=3,
                kind="trade",
                status="ok",
                committed_trade_id=sale,
            )
    if scenario == "chain-with-movement":
        put(cash_movements, account_id=aid, kind="deposit", amount=10, occurred_at=at(3, 9))
    if scenario == "chain-unknown-time":
        put(account_events, account_id=aid, kind="fee", amount=-10, occurred_on=day(2))
    if scenario == "chain-interleaved":
        other = put(
            import_batches, account_id=aid, user_id=owner, kind="trades", status="committed"
        )
        put(
            trades,
            account_id=aid,
            user_id=owner,
            source="import",
            import_batch_id=other,
            security_code="999992.SH",
            side="buy",
            quantity=100,
            price=5,
            trade_date=day(3),
            traded_at=at(3, 9),
            cash_balance_after=500,
        )
    if scenario == "later-opening":
        put(
            opening_positions,
            account_id=aid,
            security_code="999992.SH",
            as_of_date=day(4),
            quantity=50,
            cost_price=3,
        )
    if scenario.endswith("-event"):
        event = put(
            account_events,
            account_id=aid,
            import_batch_id=source,
            security_code=code,
            occurred_on=day(3),
            kind="bonus_share",
            quantity=10,
            amount=0,
        )
        clock = {"earlier-event": "09:00:00", "later-event": "11:00:00"}.get(scenario)
        put(
            import_rows,
            batch_id=source,
            row_no=3,
            kind="event",
            status="ok",
            committed_event_id=event,
            normalized={"trade_time": clock},
        )
    if scenario.startswith("cash-"):
        put(
            cash_movements,
            account_id=aid,
            kind="deposit",
            amount=50,
            occurred_at=at(3, 9 if scenario == "cash-before-cut" else 11),
        )
    b = put(
        import_batches,
        account_id=aid,
        user_id=owner,
        kind="positions",
        status="committed",
        snapshot_as_of=cutoff,
        file_findings=(
            [{"code": "IMPORT_SNAPSHOT_AS_OF_ASSUMED"}] if scenario == "assumed-time" else []
        ),
    )
    cash = {"wrong-pre-sale": 1010, "zero-balance": 0, "no-snapshot-cash": None}.get(
        scenario, 2000 if after else 1000
    )
    s = put(
        broker_position_snapshots,
        account_id=aid,
        import_batch_id=b,
        version_no=1,
        as_of=cutoff,
        cash_balance=cash,
        currency="USD" if scenario == "sibling-currency" else "CNY",
    )
    qty = {"wrong-pre-sale": 210, "partial": 100, "unknown-quantity": None}.get(
        scenario, 0 if after else 200
    )
    put(
        broker_position_snapshot_items,
        snapshot_id=s,
        security_code=code,
        quantity=qty,
        broker_cost_price=6 if scenario == "cost-before-sale" else 5,
    )
    if scenario == "chain-interleaved":
        put(
            broker_position_snapshot_items,
            snapshot_id=s,
            security_code="999992.SH",
            quantity=100,
            broker_cost_price=5,
        )
    summary = run_reconciliation(conn, aid, s, trigger="import", pending_batch_id=source)
    rows = conn.execute(
        select(reconciliation_items)
        .join(reconciliation_runs)
        .where(reconciliation_runs.c.snapshot_id == s)
    ).all()
    assert summary == {
        "status": "diff" if verified else "not_imported" if pending else "matched",
        "diff_count": len(verified),
    }
    assert len(rows) == len(verified) + len(pending)
    for item in rows:
        if item.kind in pending:
            assert item.diff == {"value": None, "verification": "unknown"}
            assert item.ours == {"value": None}
            assert "不可核" in item.possible_causes[0]
        else:
            assert item.diff == {"value": verified[item.kind]}


def test_recon_asof_rejects_sibling_snapshot(case):
    from sqlalchemy import insert

    from app.common.errors import AppError, ErrorCode
    from app.db.tables.accounts import accounts, broker_position_snapshots, import_batches
    from app.importing.pipeline import run_reconciliation

    _, create, ident, conn = case
    aid, sibling = UUID(ident), UUID(create())
    owner = conn.execute(select(accounts.c.user_id).where(accounts.c.id == aid)).scalar_one()
    b = conn.execute(
        insert(import_batches)
        .values(user_id=owner, account_id=sibling, kind="positions", status="committed")
        .returning(import_batches.c.id)
    ).scalar_one()
    s = conn.execute(
        insert(broker_position_snapshots)
        .values(account_id=sibling, import_batch_id=b, version_no=1)
        .returning(broker_position_snapshots.c.id)
    ).scalar_one()
    with pytest.raises(AppError) as caught:
        run_reconciliation(conn, aid, s, trigger="manual")
    assert caught.value.code == ErrorCode.NOT_FOUND
