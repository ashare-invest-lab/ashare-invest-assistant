"""契约 §2、§3.2–§3.3、§6.3 的真 PG 默认账户、时点及列表验收。"""

import datetime as dt
import json
from copy import deepcopy
from unittest.mock import Mock, call

import pytest
from app.aggregates import service
from app.aggregates.service import select_account
from app.api.v1 import accounts, aggregates, risk_controls
from app.db.tables.market import securities
from app.reports import service as reports
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.unit import be_a19_fixtures as fixtures
from tests.backend.unit.be_a19_fixtures import (
    CODE,
    RollbackEngine,
    a19_client,
    freeze_clock,
    get_json,
    seed_account,
    seed_user,
)
from tests.backend.unit.test_be_a19_pr1_fields_pg import (
    AS_OF_KEY,
    DAY,
    DETAIL,
    FRIDAY,
    MONDAY,
    NOW,
    STALE_KEY,
    THURSDAY,
    archive,
    bj,
    field_pair,
    seed_batch,
    seed_calendar,
    seed_snapshot,
)

a19_conn = fixtures.a19_conn
a19_settings = fixtures.a19_settings


@pytest.fixture
def two_accounts(a19_conn):
    seed_calendar(a19_conn)
    owner = seed_user(a19_conn)
    earlier = seed_account(a19_conn, owner, created_at=bj(THURSDAY, 8))
    later = seed_account(a19_conn, owner, created_at=bj(THURSDAY, 9))
    return owner, earlier, later


@pytest.mark.parametrize(
    "latest_is_earlier", [False, True], ids=["newer-account", "older-account"]
)
def test_u1_default_matches_reports_today_reconciliation_terminal_and_accounts(
    a19_conn,
    a19_settings,
    two_accounts,
    monkeypatch,
    latest_is_earlier,
):
    """契约 §3.2 A19-U1、§3.3 — 两种导入顺序下五个 HTTP 入口与共享选择一致；会让它失败的错误实现：只改了一处入口；排序用 created_at DESC（两种顺序里至少错一次）。"""
    owner, earlier, later = two_accounts
    expected, other = (earlier, later) if latest_is_earlier else (later, earlier)
    expected_stamp = bj(FRIDAY, 15)
    seed_snapshot(a19_conn, owner, expected, expected_stamp, committed_at=NOW)
    seed_snapshot(a19_conn, owner, other, bj(THURSDAY, 15), committed_at=bj(FRIDAY, 16))
    seed_batch(
        a19_conn, owner, other, kind="cash_movements", committed_at=bj(MONDAY, 11)
    )
    freeze_clock(monkeypatch, [aggregates, accounts], NOW)
    report_id = reports.build(a19_conn, owner.id, DAY, NOW)
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        daily = get_json(client, DETAIL)
        today = get_json(client, "/today")
        terminal = get_json(client, "/terminal")
        read = get_json(client, "/reconciliation")
        listed = get_json(client, "/accounts")["items"]
    assert [daily["account_id"], today["account_id"], terminal["account_id"]] == [
        str(expected)
    ] * 3  # 捕获调用方漏传 at 或错用账户创建顺序
    assert (
        archive(a19_conn, report_id).account_id == expected
    )  # 捕获日报正文和存档外键账户不同
    assert [
        field_pair(value)
        for value in (daily["reconciliation"], today["reconciliation"], read)
    ] == [
        (expected_stamp, False),
    ] * 3  # 捕获 /reconciliation 选了别的账户或其它入口漏接快照
    assert [row["id"] for row in listed if row["is_default"] is True] == [
        str(expected)
    ]  # 捕获列表独立选默认
    assert (
        select_account(a19_conn, owner.id, None, at=NOW) == expected
    )  # 捕获共享函数未支持时点选择


def test_u2_uses_confirmation_not_upload_snapshot_time_or_version(
    a19_conn, two_accounts
):
    """契约 §3.2 A19-U2 — 上传早但确认晚的账户优先，即便 as_of 和版本都较旧；会让它失败的错误实现：用 import_batches.created_at；用快照 as_of；用 version_no。"""
    owner, earlier, later = two_accounts
    seed_snapshot(a19_conn, owner, later, bj(THURSDAY, 15), committed_at=NOW)
    seed_snapshot(
        a19_conn,
        owner,
        earlier,
        bj(FRIDAY, 15),
        version=2,
        created_at=bj(FRIDAY, 9),
        committed_at=bj(FRIDAY, 16),
    )
    assert (
        select_account(a19_conn, owner.id, None, at=NOW) == later
    )  # 捕获任一替代排序键


@pytest.mark.parametrize("status", ["previewed", "reverted", "failed", "discarded"])
def test_u3_excludes_non_committed_status_even_with_timestamp(
    a19_conn, two_accounts, status
):
    """契约 §3.2 A19-U3 — 非 committed 批次即便有更晚的确认时刻也不参与默认选择；会让它失败的错误实现：不过滤 status。"""
    owner, earlier, later = two_accounts
    seed_batch(a19_conn, owner, later)
    seed_batch(a19_conn, owner, earlier, status=status, committed_at=NOW)
    assert select_account(a19_conn, owner.id, None, at=NOW) == later  # 捕获忽略批次状态


def test_u4_archived_latest_is_not_default_or_listed(
    a19_conn, a19_settings, two_accounts, monkeypatch
):
    """契约 §3.2 A19-U4 — 最晚确认的归档户既不参与选择也不出现在列表；会让它失败的错误实现：不排除归档。"""
    owner, _, later = two_accounts
    archived = seed_account(a19_conn, owner, archived_at=NOW)
    seed_batch(a19_conn, owner, archived, committed_at=NOW)
    seed_batch(a19_conn, owner, later)
    freeze_clock(monkeypatch, [accounts], NOW)
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        listed = get_json(client, "/accounts")["items"]
    assert str(archived) not in {row["id"] for row in listed}  # 捕获归档账户泄漏到列表
    assert select_account(a19_conn, owner.id, None, at=NOW) == later  # 捕获归档账户胜出


@pytest.mark.parametrize("batches", ["absent", "tie", "null", "cash", "foreign"])
def test_u5_default_tiebreaks_and_batch_ownership(a19_conn, two_accounts, batches):
    """契约 §3.2 A19-U5、§3.3 — 无时间、并列、现金批次及异主批次按定稿排序；会让它失败的错误实现：无导入时返回 None；并列不稳定；批次只校验 account_id 或漏算现金。"""
    owner, earlier, later = two_accounts
    twin = seed_account(a19_conn, owner, created_at=bj(THURSDAY, 8))
    expected = min(earlier, twin)
    if batches == "tie":
        for account in (earlier, later, twin):
            seed_batch(a19_conn, owner, account, committed_at=NOW)
    elif batches == "null":
        seed_batch(a19_conn, owner, later, committed_at=None)
    elif batches in {"cash", "foreign"}:
        seed_batch(a19_conn, owner, later, kind="cash_movements")
        expected = later
        if batches == "foreign":
            stranger = seed_user(a19_conn)
            seed_batch(a19_conn, stranger, earlier, committed_at=NOW)
    assert (
        select_account(a19_conn, owner.id, None, at=NOW) == expected
    )  # 捕获错用 NULL 排序、错误归属或不稳定并列键


def test_u6_explicit_archived_account_and_foreign_not_found(
    a19_conn,
    a19_settings,
    two_accounts,
    monkeypatch,
):
    """契约 §3.2 A19-U6 — 显式归档账户仍可访问，另一用户的账户 HTTP 404；会让它失败的错误实现：显式 id 也走新排序；归属校验丢失。"""
    owner, _, _ = two_accounts
    archived = seed_account(a19_conn, owner, archived_at=NOW)
    foreign = seed_account(a19_conn, seed_user(a19_conn))
    stamp = bj(FRIDAY, 15)
    seed_snapshot(a19_conn, owner, archived, stamp)
    freeze_clock(monkeypatch, [aggregates], NOW)
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        assert (
            client.get("/reconciliation", params={"account_id": foreign}).status_code
            == 404
        )  # 捕获账户归属漏校验
        selected = get_json(client, "/today", account_id=archived)
    assert selected["account_id"] == str(archived)  # 捕获把显式归档账户排除
    assert (
        select_account(a19_conn, owner.id, archived, at=NOW) == archived
    )  # 捕获显式选择走默认排序或漏接新参数
    assert field_pair(selected["reconciliation"]) == (
        stamp,
        False,
    )  # 捕获显式账户快照丢失


def record_legacy_wire(record_property, name, bodies, *, account=None):
    # 用 JUnit 属性在同一夹具下留存基线和修复后的完整业务响应，排除两项新字段。
    wire = deepcopy(bodies)
    for path, body in wire.items():
        recon = body if path == "/reconciliation" else body["reconciliation"]
        recon.pop(AS_OF_KEY, None)
        recon.pop(STALE_KEY, None)
        if account is not None and body.get("account_id") == str(account):
            body["account_id"] = "synthetic-account"
    record_property(name, json.dumps(wire, ensure_ascii=False, sort_keys=True))


def test_u7_no_unarchived_account_preserves_empty_projection(
    a19_conn,
    a19_settings,
    monkeypatch,
    record_property,
):
    """契约 §3.2 A19-U7 — 无未归档账户时保留日报和今日入口的空账户语义；会让它失败的错误实现：抛错或编出默认账户。"""
    seed_calendar(a19_conn)
    owner = seed_user(a19_conn)
    archived = seed_account(a19_conn, owner, archived_at=NOW)
    seed_snapshot(a19_conn, owner, archived, bj(FRIDAY, 15))
    freeze_clock(monkeypatch, [aggregates], NOW)
    reports.build(a19_conn, owner.id, DAY, NOW)
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        daily = get_json(client, DETAIL)
        today = get_json(client, "/today")
    record_legacy_wire(
        record_property, "be_a19_u7_wire", {DETAIL: daily, "/today": today}
    )
    assert (
        daily["account_id"] is today["account_id"] is None and daily["account"] is None
    )  # 捕获以归档账户充当默认
    assert today["focus"] == {"items": [], "more": False}  # 捕获空账户返回意外持仓
    assert (
        select_account(a19_conn, owner.id, None, at=NOW) is None
    )  # 捕获无候选回退到归档账户
    assert [field_pair(body["reconciliation"]) for body in (daily, today)] == [
        (None, False)
    ] * 2  # 捕获无账户时新字段缺失


def test_u8_single_account_keeps_legacy_projection(
    a19_conn, a19_settings, monkeypatch, record_property
):
    """契约 §3.2 A19-U8 — 单账户的默认和显式入口逐字段一致并保留旧对账投影；会让它失败的错误实现：无意改变单账户行为。"""
    seed_calendar(a19_conn)
    owner = seed_user(a19_conn)
    account = seed_account(a19_conn, owner)
    stamp = bj(FRIDAY, 15)
    seed_snapshot(a19_conn, owner, account, stamp)
    freeze_clock(monkeypatch, [aggregates], NOW)
    row = archive(a19_conn, reports.build(a19_conn, owner.id, DAY, NOW))
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        daily = get_json(client, DETAIL)
        today = get_json(client, "/today")
        explicit_today = get_json(client, "/today", account_id=account)
        recon = get_json(client, "/reconciliation")
        explicit_recon = get_json(client, "/reconciliation", account_id=account)
    record_legacy_wire(
        record_property,
        "be_a19_u8_wire",
        {DETAIL: daily, "/today": today, "/reconciliation": recon},
        account=account,
    )
    assert (
        today == explicit_today and recon == explicit_recon
    )  # 捕获单账户默认路径和原显式路径的正文差异
    assert (
        daily["account_id"] == today["account_id"] == str(account)
    )  # 捕获空账户或选错账户
    legacy_recon = {"status": "not_imported", "as_of": None}
    assert {
        k: v for k, v in recon.items() if k not in (AS_OF_KEY, STALE_KEY)
    } == legacy_recon | {"items": []}  # 捕获旧扁平对账字段变化
    for body in (daily, today, row.body):
        assert {
            k: v
            for k, v in body["reconciliation"].items()
            if k not in (AS_OF_KEY, STALE_KEY)
        } == (
            legacy_recon | {"diff_count": 0, "important_count": 0}
        )  # 捕获旧嵌套对账字段变化
    assert [
        field_pair(block)
        for block in (daily["reconciliation"], today["reconciliation"], recon)
    ] == [
        (stamp, False),
    ] * 3  # 捕获单账户新字段未穿透


def test_u9_as_of_sort_excludes_later_commit_but_includes_equality(
    a19_conn, two_accounts
):
    """契约 §3.2 A19-U9、§3.3 — 过去的选取时点看不到未来确认，等于时点则可见；会让它失败的错误实现：忽略 at。"""
    owner, earlier, later = two_accounts
    seed_batch(a19_conn, owner, earlier)
    assert (
        select_account(a19_conn, owner.id, None, at=NOW) == earlier
    )  # 捕获初始账户不按已有确认排序
    later_commit = bj(MONDAY, 11)
    seed_batch(a19_conn, owner, later, committed_at=later_commit)
    assert (
        select_account(a19_conn, owner.id, None, at=NOW) == earlier
    )  # 捕获读取未来确认
    assert (
        select_account(a19_conn, owner.id, None, at=later_commit) == later
    )  # 捕获严格小于而非含边界
    assert (
        select_account(a19_conn, owner.id, None) == later
    )  # 捕获旧调用方不传 at 时仍按账户创建时间选取


def test_u10_risk_evaluation_uses_today_default_at_same_time(
    a19_conn,
    a19_settings,
    two_accounts,
    monkeypatch,
):
    """契约 §3.2 A19-U10、§3.3 — 未显式传账户的风控评估与今日入口按同一时点取账户；会让它失败的错误实现：风险评估漏改，仍用旧排序。"""
    owner, earlier, later = two_accounts
    stmt = pg_insert(securities).values(
        code=CODE,
        type="stock",
        name="虚构证券",
        exchange="SH",
        board="main",
        listing_status="listed",
    )
    a19_conn.execute(stmt.on_conflict_do_nothing())
    seed_batch(a19_conn, owner, later, committed_at=NOW)
    seed_batch(a19_conn, owner, earlier, committed_at=bj(MONDAY, 11))
    freeze_clock(monkeypatch, [aggregates, risk_controls], NOW)
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        risk = get_json(client, "/risk-controls/evaluation", security_code=CODE)
        today = get_json(client, "/today")
    assert (
        risk["account_id"] == today["account_id"] == str(later)
    )  # 捕获两个入口都误选旧户或风控漏传 at


@pytest.mark.parametrize("mode", ["first-page", "second-page", "archived-only"])
def test_u11_account_list_marks_only_global_default_and_post_shape(
    a19_conn,
    a19_settings,
    monkeypatch,
    mode,
):
    """契约 §3.2 A19-U11、§2.3、§6.3 — 列表只标全局默认户，分页和仅归档场景保持语义，创建响应沿用原字段；会让它失败的错误实现：多标或不标；用 created_at desc 的第一条当默认。"""
    owner = seed_user(a19_conn)
    archived = mode == "archived-only"
    default = seed_account(
        a19_conn,
        owner,
        created_at=bj(THURSDAY, 8),
        archived_at=NOW if archived else None,
    )
    seed_batch(a19_conn, owner, default)
    count = {"first-page": 1, "second-page": 50, "archived-only": 0}[mode]
    for offset in range(count):
        seed_account(
            a19_conn, owner, created_at=bj(FRIDAY, 8) + dt.timedelta(minutes=offset)
        )
    freeze_clock(monkeypatch, [accounts], NOW)
    selector = Mock(wraps=select_account)
    monkeypatch.setattr(service, "select_account", selector)
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        first = get_json(client, "/accounts", limit=50)
        second = (
            get_json(client, "/accounts", limit=50, cursor=first["next_cursor"])
            if first["next_cursor"]
            else None
        )
        with a19_conn.begin_nested() as transaction:
            created = client.post(
                "/accounts", json={"alias": "虚构新账户", "broker_name": "虚构券商"}
            )
            transaction.rollback()
    assert created.status_code == 201, created.text  # 捕获把列表必填字段塞进创建响应
    assert set(created.json()) == {
        "id",
        "alias",
        "broker_name",
        "shareholder_code_masked",
        "fund_account_masked",
        "created_at",
    }  # 捕获创建响应新增或遗漏键
    assert len(first["items"]) == min(
        50, count + (not archived)
    )  # 捕获归档泄漏或分页改变
    assert [item["id"] for item in first["items"] if item["is_default"] is True] == (
        [str(default)] if mode == "first-page" else []
    )  # 捕获漏键或按当前页首条当默认
    assert all(
        type(item["is_default"]) is bool for item in first["items"]
    )  # 捕获可空或非布尔字段
    if mode == "second-page":
        assert [(item["id"], item["is_default"]) for item in second["items"]] == [
            (str(default), True)
        ]  # 捕获默认项离开第一页后标错
    assert selector.call_args_list == [
        call(a19_conn, owner.id, None, at=NOW),
    ] * (2 if mode == "second-page" else 1)  # 捕获列表逐行重算、漏时点或绕过共享入口
    assert select_account(a19_conn, owner.id, None, at=NOW) == (
        None if archived else default
    )  # 捕获全局选择与列表标记不一致
