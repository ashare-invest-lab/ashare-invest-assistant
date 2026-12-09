"""契约 §4.1 步骤 7–8、§5、§6.1 的真 PG RECON-2 忽略和计数验收。"""

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from app.api.v1 import imports
from app.db.tables.accounts import import_rows
from app.db.tables.users import audit_logs
from app.importing import findings, pipeline
from sqlalchemy import insert, select, update

from tests.backend.unit import be_a19_fixtures as fixtures
from tests.backend.unit.be_a19_fixtures import (
    FINDING_CODE,
    T1_BALANCES,
    T2_BALANCES,
    TRADE_DAY,
    a19_client,
    chain_count,
    confirm_ok,
    confirm_snapshot,
    get_json,
    runs,
    seed_user,
    stage_trades,
)

a19_import_engine = fixtures.a19_import_engine
a19_settings = fixtures.a19_settings
import_owner = fixtures.import_owner

NEXT_DAY = TRADE_DAY + dt.timedelta(days=1)
REASON = "虚构断点已核对"


def ignore(client, batch, finding, reason=REASON):
    return client.post(
        f"/imports/{batch}/findings/{finding}/ignore", json={"reason": reason}
    )


def saved_findings(engine, batch):
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(import_rows.c.findings)
                .where(import_rows.c.batch_id == UUID(batch))
                .order_by(import_rows.c.row_no, import_rows.c.id)
            )
            .scalars()
            .all()
        )
    return {finding["id"]: finding for row in rows for finding in row or []}


def audits(engine, owner, batch):
    with engine.connect() as conn:
        return conn.execute(
            select(audit_logs)
            .where(
                audit_logs.c.actor_id == owner.id,
                audit_logs.c.target_type == "import_batch",
                audit_logs.c.target_id == batch,
            )
            .order_by(audit_logs.c.at, audit_logs.c.id)
        ).all()


def prepare_three_breaks(client, account):
    t1, first = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
    confirm_ok(client, t1)
    t2, second = stage_trades(client, account, NEXT_DAY, T2_BALANCES)
    confirm_ok(client, t2)
    # 成交批次都已确认才对账，独立于 PR-2 的「确认本批」修复。
    confirm_snapshot(client, account, NEXT_DAY, 500, 6300)
    return [(t1, first[0]["id"]), *((t2, finding["id"]) for finding in second)]


def assert_resolution(result, finding_id, owner, reason):
    assert result["finding_id"] == finding_id  # 捕获忽略错行
    resolution = result["resolution"]
    assert set(resolution) == {
        "choice",
        "reason",
        "by",
        "at",
    }  # 捕获档案缺少处理人或时点
    assert (resolution["choice"], resolution["by"], resolution["reason"]) == (
        "ignore",
        str(owner.id),
        reason,
    )  # 捕获未去空白、错记处理人或不存理由
    assert (
        dt.datetime.fromisoformat(resolution["at"]).utcoffset() is not None
    )  # 捕获处理时点不含时区
    return resolution


def test_rd1_steps_7_and_8_ignore_updates_live_run_and_preserves_history(
    a19_import_engine,
    a19_settings,
    import_owner,
):
    """契约 §5 RD1、§4.1 步骤 7–8 — 逐条忽略后断点由 3 到 2 到 0，同时保全旧 run、原始 finding 和审计；会让它失败的错误实现：忽略后不重算；删除原始 finding；只改展示。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(engine, a19_settings, owner) as client:
        targets = prepare_three_breaks(client, account)
        initial = runs(engine, account)
        assert (
            len(initial) == 1 and chain_count(engine, initial[-1].id) == 3
        )  # 夹具校验：任何 PR-3 实现出发前均有三个断点
        baselines = {
            batch: (saved_findings(engine, batch), audits(engine, owner, batch))
            for batch, _ in targets
        }
        written = {}
        for index, ((batch, finding_id), remaining) in enumerate(
            zip(targets, (2, 1, 0), strict=True), 1
        ):
            response = ignore(client, batch, finding_id, f"  {REASON}  ")
            assert response.status_code == 200, (
                response.text
            )  # 捕获忽略路由缺失或本人有效请求被拒绝
            result = response.json()
            written[(batch, finding_id)] = assert_resolution(
                result, finding_id, owner, REASON
            )
            history = runs(engine, account)
            assert (
                history[: len(initial)] == initial
                and len(history) == len(initial) + index
            )  # 捕获覆写旧 run 或漏新建
            assert history[-1].trigger == "import"  # 捕获未沿用现有 trigger
            assert (
                chain_count(engine, history[-1].id) == remaining
            )  # 捕获只改展示或改错断点数
            latest = get_json(client, "/reconciliation", account_id=account)
            assert (
                dt.datetime.fromisoformat(latest["as_of"]) == history[-1].created_at
            )  # 捕获 HTTP 仍读旧 run
            items = [
                item for item in latest["items"] if item["kind"] == "cash_chain_break"
            ]
            assert [(item["security_code"], item["diff"]) for item in items] == (
                [(None, str(remaining))] if remaining else []
            )  # 捕获 HTTP 拆成多项、漏更新或展示零计数项
            assert result["reconciliation"] == {
                "status": "diff" if remaining else "matched",
                "diff_count": int(remaining > 0),
            }  # 捕获响应把断点数当作 diff_count 或未反映最新状态

    assert chain_count(engine, initial[-1].id) == 3  # 捕获历史项被追改
    for batch, (original, previous_audit) in baselines.items():
        expected = {
            key: value | {"resolution": written[(batch, key)]}
            if (batch, key) in written
            else value
            for key, value in original.items()
        }
        assert (
            saved_findings(engine, batch) == expected
        )  # 捕获原 finding 消失、非目标 finding 被动或 resolution 未持久化
        added = [
            row for row in audits(engine, owner, batch) if row not in previous_audit
        ]
        assert len(added) == sum(
            target == batch for target, _ in targets
        )  # 捕获少审计或每次多记
        for row in added:
            assert row.detail["reason_given"] is True and REASON not in json.dumps(
                row.detail,
                ensure_ascii=False,
            )  # 捕获审计未记理由标记或泄漏自由文本


def test_rd2_only_well_formed_ignore_resolution_excludes_a_finding(
    a19_import_engine,
    a19_settings,
    import_owner,
):
    """契约 §5 RD2 — 缺键、null、非字典、无理由、空理由和其他 choice 都照计；会让它失败的错误实现：缺键 KeyError；把 null 当已处理。"""
    engine = a19_import_engine
    owner, account = import_owner
    malformed = [
        {},
        {"resolution": None},
        {"resolution": "ignore"},
        {"resolution": {"choice": "ignore"}},
        {"resolution": {"choice": "ignore", "reason": ""}},
        {"resolution": {"choice": "keep", "reason": REASON}},
    ]
    # 余额序列逐行偏离同一金额，长度由待覆盖的 JSONB 形态决定。
    balances = tuple(10000 - index * 900 for index in range(len(malformed) + 2))
    with a19_client(engine, a19_settings, owner) as client:
        batch, breaks = stage_trades(client, account, TRADE_DAY, balances)
        confirm_ok(client, batch)
    states = [
        *malformed,
        {
            "resolution": {
                "choice": "ignore",
                "reason": REASON,
                "by": str(owner.id),
                "at": dt.datetime.now(dt.UTC).isoformat(),
            }
        },
    ]
    with engine.begin() as conn:
        for index, (finding, fields) in enumerate(zip(breaks, states, strict=True)):
            if index == len(malformed):
                assert pipeline._chain_breaks(conn, account) == len(
                    breaks
                )  # 捕获任一种异常形态被提前排除
            row = conn.execute(
                select(import_rows).where(
                    import_rows.c.batch_id == UUID(batch),
                    import_rows.c.row_no == finding["row_no"],
                )
            ).one()
            assert row.committed_trade_id is not None  # 夹具校验：每条形态的成交已写入
            updated = [
                {k: v for k, v in item.items() if k != "resolution"} | fields
                if item["id"] == finding["id"]
                else item
                for item in row.findings
            ]
            conn.execute(
                update(import_rows)
                .where(import_rows.c.id == row.id)
                .values(findings=updated)
            )
        assert pipeline._chain_breaks(conn, account) == len(
            malformed
        )  # 捕获异常形态被吞掉或有效 ignore 仍照计


def test_rd3_permission_batch_state_finding_kind_and_committed_trade_gate(
    a19_import_engine,
    a19_settings,
    import_owner,
):
    """契约 §5 RD3 — 他人、未确认批次、其他 finding、无已写入成交分别拒绝；会让它失败的错误实现：越权；放开其它 finding。"""
    engine = a19_import_engine
    owner, account = import_owner
    with engine.begin() as conn:
        other = seed_user(conn)
    with a19_client(engine, a19_settings, owner) as client:
        batch, target = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        confirm_ok(client, batch)
        preview, pending = stage_trades(client, account, NEXT_DAY, T2_BALANCES)
        wrong = findings.make(
            "IMPORT_NET_AMOUNT_MISMATCH",
            row_no=target[0]["row_no"],
            field="net_amount",
            diff="100.00",
        )
        unwritten = findings.make(
            FINDING_CODE, row_no=99, field="balance", diff="100.00"
        )
        with engine.begin() as conn:
            row = conn.execute(
                select(import_rows).where(
                    import_rows.c.batch_id == UUID(batch),
                    import_rows.c.row_no == target[0]["row_no"],
                )
            ).one()
            conn.execute(
                update(import_rows)
                .where(import_rows.c.id == row.id)
                .values(findings=row.findings + [wrong])
            )
            conn.execute(
                insert(import_rows).values(
                    id=uuid4(),
                    batch_id=UUID(batch),
                    row_no=99,
                    kind="trade",
                    status="skipped",
                    findings=[unwritten],
                )
            )
        before = (
            saved_findings(engine, batch),
            saved_findings(engine, preview),
            audits(engine, owner, batch),
        )
        with a19_client(engine, a19_settings, other) as stranger:
            codes = [
                ignore(stranger, batch, target[0]["id"]).status_code,
                ignore(client, preview, pending[0]["id"]).status_code,
                ignore(client, batch, wrong["id"]).status_code,
                ignore(client, batch, unwritten["id"]).status_code,
            ]
    assert codes == [
        404,
        400,
        400,
        400,
    ]  # 捕获越权、放开其他 finding 或把所有请求当未知路由
    assert (
        saved_findings(engine, batch),
        saved_findings(engine, preview),
        audits(engine, owner, batch),
    ) == before  # 捕获拒绝后仍写入
    assert runs(engine, account) == []  # 捕获拒绝后仍生成对账


@pytest.mark.parametrize(
    "same_finding", [True, False], ids=["same-finding", "same-batch-different-findings"]
)
def test_rd4_concurrent_requests_preserve_first_resolution_and_unique_audit(
    a19_import_engine,
    a19_settings,
    import_owner,
    same_finding,
):
    """契约 §5 RD4 — 同一批次并发忽略同一条或不同条，再重发检查首次记录；会让它失败的错误实现：非幂等、覆盖记录。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(engine, a19_settings, owner) as coordinator:
        _, first, second = prepare_three_breaks(coordinator, account)
        batch, first_id = first
        second_id = first_id if same_finding else second[1]
        start = Barrier(2)
        audit_before = audits(engine, owner, batch)
        runs_before = runs(engine, account)

        def request(finding_id, reason):
            # 各 ASGI 客户端均使用真实引擎，由各自的请求事务检验行锁。
            with a19_client(engine, a19_settings, owner) as worker:
                start.wait(timeout=10)
                return ignore(worker, batch, finding_id, reason)

        reasons = (REASON, "第二个虚构理由")
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [
                pool.submit(request, first_id, reasons[0]),
                pool.submit(request, second_id, reasons[1]),
            ]
            responses = [task.result(timeout=25) for task in tasks]
        assert [response.status_code for response in responses] == [
            200,
            200,
        ]  # 捕获并发冲突返回错误或路由缺失
        results = [response.json() for response in responses]
        if same_finding:
            assert (
                results[0]["resolution"] == results[1]["resolution"]
            )  # 捕获第二请求改写首条记录
            assert (
                results[0]["resolution"]["reason"] in reasons
            )  # 捕获首次理由来自两个请求之外
        else:
            for result, finding_id, reason in zip(
                results, (first_id, second_id), reasons, strict=True
            ):
                assert_resolution(result, finding_id, owner, reason)
        repeated = ignore(coordinator, batch, first_id, "重试不能覆盖")
        assert (
            repeated.status_code == 200
            and repeated.json()["resolution"] == results[0]["resolution"]
        )  # 捕获重试改变 at、by 或 reason

    originals = {result["finding_id"]: result["resolution"] for result in results}
    saved = saved_findings(engine, batch)
    assert {
        key: saved[key]["resolution"] for key in originals
    } == originals  # 捕获不同 finding 更新丢失
    assert len(audits(engine, owner, batch)) == len(audit_before) + len(
        originals
    )  # 捕获审计重复或丢失
    after = runs(engine, account)
    assert len(after) == len(runs_before) + len(originals) and chain_count(
        engine, after[-1].id
    ) == (3 - len(originals))  # 捕获重复创建 run 或并发下最后数值过时


@pytest.mark.parametrize(
    "reason", ["核", "核" * 200], ids=["min-trimmed", "max-trimmed"]
)
def test_rd5_without_snapshot_stores_resolution_and_does_not_make_run(
    a19_import_engine,
    a19_settings,
    import_owner,
    reason,
):
    """契约 §5 RD5 — 无有效快照仍可处理，理由的 1 和 200 字边界按去空白后计算；会让它失败的错误实现：无快照时报错或造空 run。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(engine, a19_settings, owner) as client:
        batch, targets = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        confirm_ok(client, batch)
        finding_id = targets[0]["id"]
        response = ignore(client, batch, finding_id, f"  {reason}  ")
    assert response.status_code == 200, (
        response.text
    )  # 捕获无快照误报或理由先限长后去空格
    body = response.json()
    resolution = assert_resolution(body, finding_id, owner, reason)
    assert (
        body["reconciliation"] is None and runs(engine, account) == []
    )  # 捕获无快照产生空 run 或假对账
    assert (
        saved_findings(engine, batch)[finding_id]["resolution"] == resolution
    )  # 捕获处理只返回而未落库


@pytest.mark.parametrize("reason", ["   ", "核" * 201], ids=["blank", "too-long"])
def test_rd5_invalid_reason_has_no_side_effects(
    a19_import_engine, a19_settings, import_owner, reason
):
    """契约 §5 RD5、修法 1 — 无快照时仍拒绝去空白后越界的理由；会让它失败的错误实现：允许空理由或截断超长理由后写入。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(engine, a19_settings, owner) as client:
        batch, targets = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        confirm_ok(client, batch)
        before = saved_findings(engine, batch), audits(engine, owner, batch)
        rejected = ignore(client, batch, targets[0]["id"], reason)
    assert rejected.status_code in {400, 422}, (
        rejected.text
    )  # 契约限定拒绝，未指定参数校验状态码
    assert (
        saved_findings(engine, batch),
        audits(engine, owner, batch),
    ) == before  # 捕获校验失败已有持久副作用
    assert runs(engine, account) == []  # 捕获校验失败仍触发对账


@pytest.mark.parametrize("boundary", ["audit", "reconciliation"])
def test_rd6_failure_rolls_back_resolution_run_and_audit(
    a19_import_engine,
    a19_settings,
    import_owner,
    monkeypatch,
    boundary,
):
    """契约 §5 RD6 — 审计写入后或对账写入后抛错，resolution、run 和审计同回滚；会让它失败的错误实现：先写 resolution 后失败留脏数据。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(
        engine, a19_settings, owner, raise_server_exceptions=False
    ) as client:
        batch, target = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        confirm_ok(client, batch)
        confirm_snapshot(client, account, TRADE_DAY, 200, 9100)
        before = (
            saved_findings(engine, batch),
            runs(engine, account),
            audits(engine, owner, batch),
        )
        method_owner, name = (
            (imports.auth_service, "audit")
            if boundary == "audit"
            else (pipeline, "run_reconciliation")
        )
        original = getattr(method_owner, name)
        injected = []

        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            injected.append(True)
            raise RuntimeError("虚构夹具注入忽略事务异常")

        with monkeypatch.context() as patch:
            patch.setattr(method_owner, name, fail_after_write)
            response = ignore(client, batch, target[0]["id"])
        assert response.status_code == 500 and injected == [
            True
        ]  # 捕获缺路由、绕过审计/对账或异常被吞
        assert (
            saved_findings(engine, batch),
            runs(engine, account),
            audits(engine, owner, batch),
        ) == before  # 捕获任一副作用逃出失败事务
        retry = ignore(client, batch, target[0]["id"])
    assert (
        retry.status_code == 200
        and chain_count(engine, runs(engine, account)[-1].id) == 0
    )  # 捕获失败后误以为已忽略
