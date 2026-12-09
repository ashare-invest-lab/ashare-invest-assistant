"""契约 §1、§3.1、§3.3、§6.1 的真 PG 快照字段与日报存档验收。"""

import datetime as dt
from copy import deepcopy
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.aggregates import reconciliation
from app.api.v1 import aggregates, portfolio
from app.db.tables.accounts import (
    broker_position_snapshots,
    import_batches,
    reconciliation_runs,
)
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import daily_reports
from app.reports import service as reports
from sqlalchemy import Select, delete, event, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.unit import be_a19_fixtures as fixtures
from tests.backend.unit.be_a19_fixtures import (
    BEIJING,
    RollbackEngine,
    a19_client,
    freeze_clock,
    get_json,
    seed_account,
    seed_user,
)

a19_conn = fixtures.a19_conn
a19_settings = fixtures.a19_settings

# 12-05 15:00 来自 F1，其余日期为合成日历，实际开市状态未验证。
THURSDAY = dt.date(2026, 12, 3)
FRIDAY = THURSDAY + dt.timedelta(days=1)
SATURDAY = FRIDAY + dt.timedelta(days=1)
SUNDAY = SATURDAY + dt.timedelta(days=1)
MONDAY = SUNDAY + dt.timedelta(days=1)
TUESDAY = MONDAY + dt.timedelta(days=1)
DAY = FRIDAY
DETAIL = f"/daily-reports/{DAY}"
AS_OF_KEY = "account_snapshot_as_of"
STALE_KEY = "account_snapshot_stale"


def bj(day, hour):
    return dt.datetime.combine(day, dt.time(hour), BEIJING)


NOW = bj(MONDAY, 10)
CONFIRMED = bj(SUNDAY, 16)
UPLOADED = bj(THURSDAY, 9)


def seed_calendar(conn):
    fixtures = [
        (THURSDAY, True),
        (FRIDAY, True),
        (SATURDAY, False),
        (SUNDAY, False),
        (MONDAY, True),
        (TUESDAY, True),
    ]
    for day, opened in fixtures:
        stmt = pg_insert(trading_calendar).values(date=day, is_open=opened)
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["date"], set_={"is_open": opened}
            )
        )


def seed_batch(
    conn,
    owner,
    account,
    *,
    status="committed",
    kind="positions",
    committed_at=CONFIRMED,
    created_at=UPLOADED,
):
    return conn.execute(
        insert(import_batches)
        .values(
            id=uuid4(),
            user_id=owner.id,
            account_id=account,
            status=status,
            kind=kind,
            created_at=created_at,
            committed_at=committed_at,
        )
        .returning(import_batches.c.id)
    ).scalar_one()


def seed_snapshot(conn, owner, account, as_of, *, version=1, **batch_values):
    batch = seed_batch(conn, owner, account, **batch_values)
    conn.execute(
        insert(broker_position_snapshots).values(
            id=uuid4(),
            account_id=account,
            import_batch_id=batch,
            version_no=version,
            as_of=as_of,
            cash_balance=1000,
            created_at=bj(SUNDAY, 15),
        )
    )
    return batch


def archive(conn, report_id):
    return conn.execute(
        select(daily_reports).where(daily_reports.c.id == report_id)
    ).one()


def field_pair(block):
    stamp = block[AS_OF_KEY]
    if isinstance(stamp, str):
        stamp = dt.datetime.fromisoformat(stamp)
    stale = block[STALE_KEY]
    assert type(stale) is bool  # 捕获空值或非布尔 stale 字段
    return stamp, stale


@pytest.fixture
def snapshot_case(a19_conn):
    seed_calendar(a19_conn)
    owner = seed_user(a19_conn)
    return owner, seed_account(a19_conn, owner, created_at=bj(THURSDAY, 8))


def test_f1_f4_snapshot_as_of_reaches_all_three_http_responses(
    a19_conn,
    a19_settings,
    snapshot_case,
    monkeypatch,
):
    """契约 §3.1 A19-F1、A19-F4 — 三个 HTTP 入口在契约所定位置返回同一快照字段；会让它失败的错误实现：取 committed_at、created_at、run.created_at 或 now；只改了 dict 而模型未声明，被 response_model 静默丢键；只改一个入口。"""
    owner, account = snapshot_case
    other = seed_account(a19_conn, owner, created_at=NOW)
    seed_snapshot(a19_conn, owner, other, bj(THURSDAY, 15), committed_at=bj(FRIDAY, 16))
    snapshot_at = bj(SATURDAY, 15)
    request_at = bj(TUESDAY, 10)
    seed_snapshot(a19_conn, owner, account, snapshot_at)
    run_at = bj(SUNDAY, 17)
    a19_conn.execute(
        insert(reconciliation_runs).values(
            account_id=account,
            trigger="import",
            status="matched",
            created_at=run_at,
        )
    )
    freeze_clock(monkeypatch, [aggregates], request_at)
    reports.build(a19_conn, owner.id, DAY, request_at)
    clock = Mock(wraps=aggregates.dt.datetime.now)
    choose = Mock(wraps=aggregates.service.select_account)
    reader = Mock(wraps=reconciliation.read)
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        daily = get_json(client, DETAIL)["reconciliation"]
        today = get_json(client, "/today")["reconciliation"]
        listed = get_json(client, "/daily-reports")["items"]
        with monkeypatch.context() as patch:
            patch.setattr(aggregates.dt.datetime, "now", clock)
            patch.setattr(aggregates.service, "select_account", choose)
            patch.setattr(reconciliation, "read", reader)
            read = get_json(client, "/reconciliation")
    assert all(
        value["as_of"] is not None for value in (daily, today, read)
    )  # 捕获旧 run 时间丢失
    assert [
        dt.datetime.fromisoformat(value["as_of"]) for value in (daily, today, read)
    ] == [
        run_at,
        run_at,
        run_at,
    ]  # 捕获把旧 as_of 改成快照时刻或选中另一账户
    assert all(
        {AS_OF_KEY, STALE_KEY} <= block.keys() for block in (daily, today, read)
    )  # 捕获模型或投影漏键
    assert [field_pair(block) for block in (daily, today, read)] == [
        (snapshot_at, True),
        (snapshot_at, True),
        (snapshot_at, True),
    ]  # 捕获取 committed_at、created_at、run.created_at 或 now
    assert (
        len(listed) == 1 and listed[0]["reconciliation_status"] == "matched"
    )  # 捕获旧日报列表对账状态变化
    assert not (
        {AS_OF_KEY, STALE_KEY, "reconciliation"} & listed[0].keys()
    )  # 捕获误改日报列表投影
    clock.assert_called_once_with(dt.UTC)  # 捕获 /reconciliation 二次采样请求时钟
    choose.assert_called_once_with(
        a19_conn, owner.id, None, at=request_at
    )  # 捕获账户选择未用同一个时点
    reader.assert_called_once_with(
        a19_conn, account, request_at
    )  # 捕获对账读取使用另一个时点


@pytest.mark.parametrize(
    "latest_as_of", [bj(THURSDAY, 15), None], ids=["version", "null-as-of"]
)
def test_f2_max_live_version_even_without_run(a19_conn, snapshot_case, latest_as_of):
    """契约 §3.1 A19-F2、§3.3 — 选最新有效版本，保留该版本的空 as_of，并覆盖有快照无 run；会让它失败的错误实现：取 max(as_of)；把未确认/已回滚批次计入。"""
    owner, account = snapshot_case
    seed_snapshot(a19_conn, owner, account, bj(FRIDAY, 15), version=1)
    seed_snapshot(a19_conn, owner, account, latest_as_of, version=2)
    seed_snapshot(
        a19_conn, owner, account, bj(SATURDAY, 15), version=3, status="previewed"
    )
    seed_snapshot(
        a19_conn, owner, account, bj(SUNDAY, 15), version=4, status="reverted"
    )
    result = reconciliation.read(a19_conn, account, NOW)
    assert result["status"] == "not_imported"  # 捕获用快照伪造 run
    assert field_pair(result) == (
        latest_as_of,
        latest_as_of is not None,
    )  # 捕获早返漏字段、错取版本或回落旧时点


@pytest.mark.parametrize(
    "have_account", [True, False], ids=["no-live-snapshot", "no-account"]
)
def test_f3_empty_snapshot_fields(a19_conn, snapshot_case, have_account):
    """契约 §3.1 A19-F3 — 无有效快照或无账户时返回 null/false；会让它失败的错误实现：空值抛 500；无快照时判 stale=true。"""
    owner, account = snapshot_case
    seed_snapshot(a19_conn, owner, account, bj(FRIDAY, 15), status="previewed")
    result = reconciliation.read(a19_conn, account if have_account else None, NOW)
    assert field_pair(result) == (
        None,
        False,
    )  # 捕获早返回漏键、无效快照被读取或空值被标过期


@pytest.mark.parametrize(
    "as_of,expected",
    [(bj(FRIDAY, 15), False), (bj(THURSDAY, 15), True)],
    ids=["friday", "thursday"],
)
def test_f5_stale_uses_previous_open_session(a19_conn, snapshot_case, as_of, expected):
    """契约 §3.1 A19-F5 — 周一按周五开市日判定新旧；会让它失败的错误实现：用日历日减一天（周一会把周五判 stale）。"""
    from app.aggregates.reconciliation import account_snapshot_status

    owner, account = snapshot_case
    seed_snapshot(a19_conn, owner, account, as_of)
    assert account_snapshot_status(a19_conn, account, NOW) == (
        as_of,
        expected,
    )  # 捕获周末休市仍按自然日


@pytest.mark.parametrize(
    "as_of,at,stale",
    [
        (bj(THURSDAY, 15), dt.datetime.combine(FRIDAY, dt.time(16, 30), dt.UTC), True),
        (dt.datetime.combine(THURSDAY, dt.time(17), dt.UTC), NOW, False),
    ],
    ids=["beijing-base-day", "beijing-snapshot-day"],
)
def test_f6_uses_beijing_day_at_both_boundaries(
    a19_conn, snapshot_case, as_of, at, stale
):
    """契约 §3.1 A19-F6 — 基准日与快照日期均取北京日界；会让它失败的错误实现：base_day 或 as_of 日期用 UTC 日期。"""
    owner, account = snapshot_case
    seed_snapshot(a19_conn, owner, account, as_of, committed_at=bj(FRIDAY, 15))
    assert field_pair(reconciliation.read(a19_conn, account, at)) == (
        as_of,
        stale,
    )  # 分别捕获两个 UTC 日界错误


def test_f7_calendar_hole_uses_new_fallback(a19_conn, snapshot_case):
    """契约 §3.1 A19-F7 — 保留上一个开市日并制造其后的休市日缺口；会让它失败的错误实现：沿用旧口径在缺日历时报 stale；用「日历日减一」兜底。"""
    owner, account = snapshot_case
    stamp = bj(THURSDAY, 15)
    seed_snapshot(a19_conn, owner, account, stamp, committed_at=bj(FRIDAY, 16))
    a19_conn.execute(
        delete(trading_calendar).where(trading_calendar.c.date == SATURDAY)
    )
    previous = portfolio.previous_open_day(a19_conn, SUNDAY)
    assert previous is None  # 捕获只做 MAX(date) 导致漏识别缺口
    assert portfolio.snapshot_stale_message(
        stamp, previous
    )  # 捕获把旧提示误改成新字段口径
    assert field_pair(reconciliation.read(a19_conn, account, bj(SUNDAY, 18))) == (
        stamp,
        False,
    )  # 捕获遗漏 as_of 或仍判旧


def test_f8_report_persists_generation_clock_and_detail_does_not_query(
    a19_conn,
    a19_settings,
    snapshot_case,
    monkeypatch,
):
    """契约 §3.1 A19-F8 — 日报以生成时钟落库，详情保持归档值且不查快照或日历；会让它失败的错误实现：在 GET 详情时按请求时间重算；生成时漏写。"""
    owner, account = snapshot_case
    stamp = bj(THURSDAY, 15)
    seed_snapshot(a19_conn, owner, account, stamp)
    report_id = reports.build(a19_conn, owner.id, DAY, NOW)
    later = bj(TUESDAY, 10)
    renewed = bj(MONDAY, 15)
    seed_snapshot(
        a19_conn, owner, account, renewed, version=2, committed_at=bj(TUESDAY, 9)
    )
    assert field_pair(reconciliation.read(a19_conn, account, later)) == (
        renewed,
        False,
    )  # 捕获实时读口未随生成日推进
    body = archive(a19_conn, report_id).body
    assert field_pair(body["reconciliation"]) == (
        stamp,
        True,
    )  # 捕获按 trade_date 算或漏存归档键
    calendar_spy = Mock(wraps=portfolio.previous_open_day)
    monkeypatch.setattr(portfolio, "previous_open_day", calendar_spy)
    table_queries = []

    def observe(_conn, clause, *_rest):
        if isinstance(clause, Select):
            for entity in (broker_position_snapshots, trading_calendar):
                if any(
                    source.is_derived_from(entity)
                    for source in clause.get_final_froms()
                ):
                    table_queries.append(entity.name)

    freeze_clock(monkeypatch, [aggregates], later)
    event.listen(a19_conn, "before_execute", observe)
    try:
        with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
            detail = get_json(client, DETAIL)
    finally:
        event.remove(a19_conn, "before_execute", observe)
    assert field_pair(detail["reconciliation"]) == (
        stamp,
        True,
    )  # 捕获 GET 按当前日期重算
    assert (
        calendar_spy.call_count == 0 and table_queries == []
    )  # 捕获读归档时仍发出快照或日历查询


def test_f9_old_archive_detail_keeps_null_false_with_live_snapshot(
    a19_conn,
    a19_settings,
    snapshot_case,
):
    """契约 §3.1 A19-F9、§6.1 — 真实旧正文缺键时详情返回 null/false；会让它失败的错误实现：字段无默认值 → 校验报错 500；详情里临时计算填值。"""
    owner, account = snapshot_case
    seed_snapshot(a19_conn, owner, account, bj(FRIDAY, 15))
    existing = archive(a19_conn, reports.build(a19_conn, owner.id, DAY, NOW))
    old = deepcopy(existing.body)
    old["reconciliation"].pop(AS_OF_KEY, None)
    old["reconciliation"].pop(STALE_KEY, None)
    old_id = uuid4()
    a19_conn.execute(
        insert(daily_reports).values(
            id=old_id,
            user_id=owner.id,
            account_id=account,
            trade_date=DAY,
            revision=2,
            status="building",
            body=old,
            generated_at=NOW,
        )
    )
    a19_conn.execute(
        update(daily_reports)
        .where(daily_reports.c.id == old_id)
        .values(status="partial")
    )
    with a19_client(RollbackEngine(a19_conn), a19_settings, owner) as client:
        detail = get_json(client, DETAIL)
    assert field_pair(detail["reconciliation"]) == (
        None,
        False,
    )  # 捕获无缺省值或 GET 偷用实时快照
    assert archive(a19_conn, old_id).body == old  # 捕获读取时回写旧归档


def test_f10_report_revision_tracks_stale_change(a19_conn, snapshot_case):
    """契约 §3.1 A19-F10 — 同日仅改生成时刻去重，跨日 stale 翻转新增一条 revision；会让它失败的错误实现：指纹排除新字段（丢变化）；时间戳混入指纹（永远新增）。"""
    owner, account = snapshot_case
    stamp = bj(FRIDAY, 15)
    seed_snapshot(a19_conn, owner, account, stamp)
    first = reports.build(a19_conn, owner.id, DAY, NOW)
    assert (
        reports.build(a19_conn, owner.id, DAY, bj(MONDAY, 11)) == first
    )  # 捕获把生成时间写进指纹
    changed = reports.build(a19_conn, owner.id, DAY, bj(TUESDAY, 10))
    assert changed != first  # 捕获指纹漏掉新字段或错误使用报告交易日
    assert [archive(a19_conn, rid).revision for rid in (first, changed)] == [
        1,
        2,
    ]  # 捕获 revision 跳号
    assert [
        field_pair(archive(a19_conn, rid).body["reconciliation"])
        for rid in (first, changed)
    ] == [
        (stamp, False),
        (stamp, True),
    ]  # 捕获跨日因其它输入新增版本但 stale 没变


def test_f11_commit_cutoff_inclusive_and_future_as_of_retained(a19_conn, snapshot_case):
    """契约 §3.1 A19-F11、§1.1 — 排除未来确认和空确认时刻，等于 at 可见且可返回未来 as_of；会让它失败的错误实现：忽略 at、看到未来数据。"""
    owner, account = snapshot_case
    original = bj(FRIDAY, 15)
    seed_snapshot(a19_conn, owner, account, original)
    assert field_pair(reconciliation.read(a19_conn, account, NOW)) == (
        original,
        False,
    )  # 捕获漏接快照字段
    seed_snapshot(
        a19_conn, owner, account, bj(MONDAY, 11), version=3, committed_at=bj(MONDAY, 11)
    )
    seed_snapshot(
        a19_conn, owner, account, bj(MONDAY, 12), version=4, committed_at=None
    )
    assert field_pair(reconciliation.read(a19_conn, account, NOW)) == (
        original,
        False,
    )  # 捕获读到未来或 NULL 确认时间
    boundary = bj(MONDAY, 15)
    batch = seed_snapshot(
        a19_conn, owner, account, boundary, version=2, committed_at=NOW
    )
    assert field_pair(reconciliation.read(a19_conn, account, NOW)) == (
        boundary,
        False,
    )  # 捕获用严格小于或错误排除未来 as_of
    a19_conn.execute(
        update(import_batches)
        .where(import_batches.c.id == batch)
        .values(status="reverted")
    )
    assert field_pair(reconciliation.read(a19_conn, account, NOW)) == (
        original,
        False,
    )  # 捕获以历史时间复活已回滚批次
