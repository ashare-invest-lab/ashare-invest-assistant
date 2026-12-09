"""契约 §4、§4.1、§6.1 的真 PG RECON-1 复现与确认事务验收。"""

import datetime as dt
from uuid import UUID, uuid4

from app.db.tables.accounts import holdings, import_batches, import_rows, trades
from app.importing import findings, pipeline
from sqlalchemy import insert, select

from tests.backend.unit import be_a19_fixtures as fixtures
from tests.backend.unit.be_a19_fixtures import (
    FINDING_CODE,
    T1_BALANCES,
    T2_BALANCES,
    TRADE_DAY,
    a19_client,
    chain_count,
    confirm,
    confirm_ok,
    confirm_snapshot,
    runs,
    seed_account,
    stage_trades,
)

a19_import_engine = fixtures.a19_import_engine
a19_settings = fixtures.a19_settings
import_owner = fixtures.import_owner

NEXT_DAY = TRADE_DAY + dt.timedelta(days=1)


def test_rc1_through_rc5_replay_steps_1_to_5(
    a19_import_engine, a19_settings, import_owner
):
    """契约 §4.1 RC1–RC5、步骤 1–5 — 真实上传、查行、确认与回滚的断点序列；会让它失败的错误实现：只改 :705、漏改 :716；把确认警告当作「已处理」而不再计数；把 reverted 批次计入；漏账户过滤；把未写入的行计入。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(engine, a19_settings, owner) as client:
        t1, _ = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        confirmed = confirm_ok(client, t1)
        assert confirmed["written"]["trades"] == 2  # 捕获 T1 实际未写入
        assert (
            confirmed["reconciliation"] is None and runs(engine, account) == []
        )  # 步骤 1：捕获无快照即造 run
        confirm_snapshot(client, account, TRADE_DAY, 200, 9100)
        after_s1 = runs(engine, account)
        assert len(after_s1) == 1  # 步骤 2：捕获快照确认不对账或重复对账
        assert chain_count(engine, after_s1[-1].id) == 1  # RC2：确认警告不能抵消断点

        t2, _ = stage_trades(client, account, NEXT_DAY, T2_BALANCES)
        assert (
            confirm_ok(client, t2)["written"]["trades"] == 3
        )  # 步骤 3：区分漏计和漏写成交
        after_t2 = runs(engine, account)
        assert (
            len(after_t2) == 2 and after_t2[-1].snapshot_id == after_s1[-1].snapshot_id
        )  # 捕获未复用 S1
        t2_count = chain_count(engine, after_t2[-1].id)

        with engine.begin() as conn:
            other = seed_account(conn, owner)
            # 隔离库虚构夹具：已确认批次内有本行，但没有持久化成交。
            conn.execute(
                insert(import_rows).values(
                    id=uuid4(),
                    batch_id=UUID(t1),
                    row_no=99,
                    kind="trade",
                    status="skipped",
                    findings=[
                        findings.make(
                            FINDING_CODE, row_no=99, field="balance", diff="100.00"
                        )
                    ],
                )
            )
        other_t1, _ = stage_trades(client, other, TRADE_DAY, T1_BALANCES)
        confirm_ok(client, other_t1)
        confirm_snapshot(client, other, TRADE_DAY, 200, 9100)
        assert (
            chain_count(engine, runs(engine, other)[-1].id) == 1
        )  # RC4：确保异户确实有可计断点
        confirm_snapshot(client, account, NEXT_DAY, 500, 6300)
        after_s2 = runs(engine, account)
        assert (
            len(after_s2) == 3 and after_s2[-1].snapshot_id != after_s1[-1].snapshot_id
        )  # 步骤 4：必须用 S2 新建 run
        assert (
            chain_count(engine, after_s2[-1].id) == 3
        )  # RC4/RC5：捕获异户或未写入行混入

        reverted = client.post(f"/imports/{t2}/revert")
        assert (
            reverted.status_code == 200 and reverted.json()["status"] == "reverted"
        )  # 步骤 5：须真实回滚 T2
        assert runs(engine, account) == after_s2  # 捕获回滚时改写原 run
        confirm_snapshot(client, account, NEXT_DAY, 200, 9100)
        after_s3 = runs(engine, account)
        assert (
            len(after_s3) == 4 and chain_count(engine, after_s3[-1].id) == 1
        )  # RC3：回滚后重确认时不计 T2

    assert t2_count == 3  # RC1/RC2：基线 647f1922 预期为 1；本批两个已确认断点当次可见


def test_rc6_zero_written_does_not_commit_or_add_run(
    a19_import_engine, a19_settings, import_owner
):
    """契约 §4.1 RC6 — 两批均先预览，唯一键冲突导致零写入时仍为 previewed；会让它失败的错误实现：提前标记 committed 但漏零写入检查。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(engine, a19_settings, owner) as client:
        first, _ = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        second, _ = stage_trades(
            client, account, TRADE_DAY, T1_BALANCES, memo="同成交不同文件"
        )
        confirm_ok(client, first)
        confirm_snapshot(client, account, TRADE_DAY, 200, 9100)
        before = runs(engine, account)
        rejected = confirm(client, second)
        assert (rejected.status_code, rejected.json()["error"]["code"]) == (
            422,
            "IMPORT_NOTHING_TO_COMMIT",
        )  # 捕获零写入误确认或误报成上传重复
        assert (
            confirm(client, first).status_code == 409
        )  # 捕获无幂等键的已确认批次被重复提交
        with engine.connect() as conn:
            batch = conn.execute(
                select(import_batches).where(import_batches.c.id == UUID(second))
            ).one()
        assert (
            batch.status == "previewed" and batch.committed_at is None
        )  # 捕获提前更新状态却未回滚
        assert runs(engine, account) == before  # 捕获零写入产生 run
        t2, _ = stage_trades(client, account, NEXT_DAY, T2_BALANCES)
        confirm_ok(client, t2)
    after = runs(engine, account)
    assert (
        len(after) == len(before) + 1 and chain_count(engine, after[-1].id) == 3
    )  # 捕获修复零写入后合法确认仍漏本批


def test_rc7_confirm_rollback_restores_rows_and_retry_writes_one_run(
    a19_import_engine,
    a19_settings,
    import_owner,
    monkeypatch,
):
    """契约 §4.1 RC7 — 对账真实写入后抛异常，状态、成交、持仓、run 回滚且重试只新增一条；会让它失败的错误实现：状态更新与对账不在同一事务。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(
        engine, a19_settings, owner, raise_server_exceptions=False
    ) as client:
        t1, _ = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        confirm_ok(client, t1)
        confirm_snapshot(client, account, TRADE_DAY, 200, 9100)
        t2, _ = stage_trades(client, account, NEXT_DAY, T2_BALANCES)
        batch_id = UUID(t2)
        trade_query = (
            select(trades).where(trades.c.account_id == account).order_by(trades.c.id)
        )
        holding_query = (
            select(holdings)
            .where(holdings.c.account_id == account)
            .order_by(holdings.c.security_code)
        )
        batch_query = select(import_batches).where(import_batches.c.id == batch_id)
        rows_query = (
            select(import_rows)
            .where(import_rows.c.batch_id == batch_id)
            .order_by(import_rows.c.row_no)
        )
        with engine.connect() as conn:
            queries = (batch_query, rows_query, trade_query, holding_query)
            before = [conn.execute(query).all() for query in queries]
        before_runs = runs(engine, account)
        original = pipeline.run_reconciliation
        injected = []

        def fail_after_write(*args, **kwargs):
            original(*args, **kwargs)
            injected.append(True)
            raise RuntimeError("虚构夹具注入对账后异常")

        with monkeypatch.context() as patch:
            patch.setattr(pipeline, "run_reconciliation", fail_after_write)
            failed = confirm(client, t2)
        assert failed.status_code == 500 and injected == [
            True
        ]  # 捕获未到达实际对账写入点
        with engine.connect() as conn:
            assert [
                conn.execute(query).all() for query in queries
            ] == before  # 捕获批次、导入明细、成交或持仓残留
        assert runs(engine, account) == before_runs  # 捕获 run 泄漏出失败事务
        assert confirm_ok(client, t2)["written"]["trades"] == 3  # 捕获重试不能完整写入
    after = runs(engine, account)
    assert len(after) == len(before_runs) + 1  # 捕获同批重试新增多个 run
    assert chain_count(engine, after[-1].id) == 3  # 捕获重试成功但对账仍漏算本批


def test_rc8_step_6_voided_trade_exits_count_with_ledger_still_live(
    a19_import_engine,
    a19_settings,
    import_owner,
):
    """契约 §4.1 RC8、步骤 6 — 作废关联断点的成交并保留活跃成交后重确认快照；会让它失败的错误实现：不检查 voided_at。"""
    engine = a19_import_engine
    owner, account = import_owner
    with a19_client(engine, a19_settings, owner) as client:
        t1, finding = stage_trades(client, account, TRADE_DAY, T1_BALANCES)
        confirm_ok(client, t1)
        confirm_snapshot(client, account, TRADE_DAY, 200, 9100)
        assert (
            chain_count(engine, runs(engine, account)[-1].id) == 1
        )  # 捕获作废前就漏计断点
        with engine.connect() as conn:
            trade_id = conn.execute(
                select(import_rows.c.committed_trade_id).where(
                    import_rows.c.batch_id == UUID(t1),
                    import_rows.c.row_no == finding[0]["row_no"],
                )
            ).scalar_one()
        voided = client.post(
            f"/trades/{trade_id}/void", json={"reason": "虚构成交作废"}
        )
        assert voided.status_code == 200, voided.text  # 捕获作废行为未实际执行
        with engine.connect() as conn:
            active = (
                conn.execute(
                    select(trades.c.id).where(
                        trades.c.account_id == account,
                        trades.c.voided_at.is_(None),
                    )
                )
                .scalars()
                .all()
            )
        assert len(active) == 1 and trade_id not in active  # 防止空账本提前返回掩盖错计
        confirmed = confirm_snapshot(client, account, NEXT_DAY, 100, 10000)
    latest = runs(engine, account)[-1]
    assert (
        latest.status == "matched" and confirmed["reconciliation"]["diff_count"] == 0
    )  # 步骤 6 的修复后数值在契约标为未验证
    assert chain_count(engine, latest.id) == 0  # 捕获已作废成交仍计断点
