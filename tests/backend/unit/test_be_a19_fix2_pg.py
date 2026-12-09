"""FIX2 真 PostgreSQL 回归。只在 A19 独立迁移库中提交虚构数据。"""

import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock
from uuid import UUID

import pytest
from app.aggregates import reconciliation, service
from app.api.v1 import accounts, imports
from app.db.tables.accounts import import_batches, import_rows, reconciliation_runs
from app.importing import pipeline
from sqlalchemy import event, func, insert, select, update

from tests.backend.unit import be_a19_fixtures as fx
from tests.backend.unit.test_be_a19_pr3_ignore_pg import audits, ignore, saved_findings

a19_import_engine = fx.a19_import_engine
a19_settings = fx.a19_settings
import_owner = fx.import_owner
NEXT_DAY = fx.TRADE_DAY + dt.timedelta(days=1)
WAIT = 15


def db_clock(conn):
    return conn.scalar(select(func.clock_timestamp()))


def seed_prior_run(conn, account, offset):
    return conn.execute(
        insert(reconciliation_runs)
        .values(account_id=account, created_at=func.clock_timestamp() + offset, status="diff")
        .returning(reconciliation_runs)
    ).one()


def stage_second_snapshot(client, account):
    batch, _ = fx.stage(
        client,
        account,
        "positions",
        fx.snapshot_file(200, 9100),
        expected_rows=1,
        expected_breaks=0,
        snapshot_day=NEXT_DAY,
    )
    return batch


def commit_trades_with_one_break(client, account):
    batch, (finding,) = fx.stage_trades(client, account, fx.TRADE_DAY, fx.T1_BALANCES)
    fx.confirm_ok(client, batch)
    return batch, finding


def assert_read_only_retry(engine, client, batch, finding_id, first, monkeypatch):
    run = Mock(wraps=pipeline.run_reconciliation)
    audit = Mock(wraps=imports._audit)
    write = Mock()

    def observe(conn, statement, multiparams, params, options):
        if statement.is_dml:
            write(statement)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "run_reconciliation", run)
        patch.setattr(imports, "_audit", audit)
        event.listen(engine, "before_execute", observe)
        try:
            retry = ignore(client, batch, finding_id, "虚构重试理由")
            assert retry.status_code == 200
            assert retry.json() == first
        finally:
            event.remove(engine, "before_execute", observe)
    run.assert_not_called()
    audit.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize("minutes", [0, 1], ids=["near-same-time", "clock-rollback"])
def test_run_is_strictly_newer_and_visible_at_its_cutoff(
    a19_import_engine, a19_settings, import_owner, minutes
):
    engine = a19_import_engine
    owner, account = import_owner
    with fx.a19_client(engine, a19_settings, owner) as client:
        batch = stage_second_snapshot(client, account)
        with engine.begin() as conn:
            other = fx.seed_account(conn, owner)
            seed_prior_run(conn, other, dt.timedelta(hours=1))
            prior = seed_prior_run(conn, account, dt.timedelta(minutes=minutes))
        out = fx.confirm_ok(client, batch)
    assert out["reconciliation"] == {"status": "not_imported", "diff_count": 0}
    (fresh,) = [r for r in fx.runs(engine, account) if r.id != prior.id]
    assert fresh.created_at > prior.created_at
    if minutes:
        assert fresh.created_at == prior.created_at + dt.timedelta(microseconds=1)
    with engine.connect() as conn:
        before = reconciliation.read(conn, account, prior.created_at)
        after = reconciliation.read(conn, account, fresh.created_at)
    assert (before["status"], before["as_of"]) == ("diff", prior.created_at)
    assert (after["status"], after["as_of"]) == ("not_imported", fresh.created_at)


@pytest.mark.parametrize("operation", ["confirm", "ignore"])
def test_excessive_clock_skew_rolls_back_entire_request(
    a19_import_engine, a19_settings, import_owner, operation
):
    engine = a19_import_engine
    owner, account = import_owner
    with fx.a19_client(engine, a19_settings, owner) as client:
        trades, finding = commit_trades_with_one_break(client, account)
        fx.confirm_snapshot(client, account, fx.TRADE_DAY, 100, 9100)
        snapshot = stage_second_snapshot(client, account)
        with engine.begin() as conn:
            seed_prior_run(conn, account, dt.timedelta(minutes=6))
        history = fx.runs(engine, account)
        saved = saved_findings(engine, trades)
        logs = audits(engine, owner, trades)
        batch_before = fx.get_json(client, f"/imports/{snapshot}")
        assert batch_before["status"] == "previewed"
        if operation == "confirm":
            response = fx.confirm(client, snapshot)
        else:
            response = ignore(client, trades, finding["id"])
        assert (response.status_code, response.json()["error"]["code"]) == (503, "CLOCK_SKEW")
        assert fx.get_json(client, f"/imports/{snapshot}") == batch_before
    assert fx.runs(engine, account) == history
    assert saved_findings(engine, trades) == saved
    assert audits(engine, owner, trades) == logs
    with engine.connect() as conn:
        assert len(conn.execute(pipeline.live_snapshots(account)).all()) == 1


def test_persisted_201_char_reason_is_counted_repaired_and_replayed(
    a19_import_engine, a19_settings, import_owner, monkeypatch
):
    engine = a19_import_engine
    owner, account = import_owner
    with fx.a19_client(engine, a19_settings, owner) as client:
        batch, finding = commit_trades_with_one_break(client, account)
        with engine.begin() as conn:
            row = conn.execute(
                select(import_rows).where(
                    import_rows.c.batch_id == UUID(batch), import_rows.c.row_no == finding["row_no"]
                )
            ).one()
            invalid = {
                "choice": "ignore",
                "by": str(owner.id),
                "at": db_clock(conn).isoformat(),
                "reason": "假" * 201,
            }
            broken = [
                item | {"resolution": invalid} if item["id"] == finding["id"] else item
                for item in row.findings
            ]
            conn.execute(
                update(import_rows).where(import_rows.c.id == row.id).values(findings=broken)
            )
            assert pipeline._chain_breaks(conn, account) == 1
        fx.confirm_snapshot(client, account, fx.TRADE_DAY, 200, 9100)
        (previous,) = fx.runs(engine, account)
        assert fx.chain_count(engine, previous.id) == 1
        logs = audits(engine, owner, batch)
        # 业务时钟停在快照确认之后、首次忽略之前。幂等回读须看见 DB 时钟上的新 run。
        with engine.connect() as conn:
            fx.freeze_clock(monkeypatch, [imports], db_clock(conn))
        repaired_reason = "虚构修复" * 50
        response = ignore(client, batch, finding["id"], " " + repaired_reason + " ")
        assert response.status_code == 200
        first = response.json()
        assert first["resolution"]["reason"] == repaired_reason
        assert first["resolution"]["by"] == str(owner.id)
        assert first["reconciliation"] == {"status": "matched", "diff_count": 0}
        assert saved_findings(engine, batch)[finding["id"]]["resolution"] == first["resolution"]
        assert_read_only_retry(engine, client, batch, finding["id"], first, monkeypatch)
    before, after = fx.runs(engine, account)
    assert before == previous and fx.chain_count(engine, before.id) == 1
    assert fx.chain_count(engine, after.id) == 0
    (added,) = [row for row in audits(engine, owner, batch) if row not in logs]
    assert added.detail["reason_given"] and "虚构修复" not in str(added.detail)


def test_earlier_ignore_transaction_writes_after_later_confirm(
    a19_import_engine, a19_settings, import_owner, monkeypatch
):
    engine = a19_import_engine
    owner, account = import_owner
    with (
        fx.a19_client(engine, a19_settings, owner) as client,
        fx.a19_client(engine, a19_settings, owner) as concurrent_client,
    ):
        batch, finding = commit_trades_with_one_break(client, account)
        fx.confirm_snapshot(client, account, fx.TRADE_DAY, 100, 9100)
        staged = stage_second_snapshot(client, account)
        original_ids = {r.id for r in fx.runs(engine, account)}
        logs = audits(engine, owner, batch)
        ignore_ready, confirm_locked, ignore_entering, midpoint_read = (Event() for _ in range(4))
        locked_batch = imports._owned_batch
        lock_account = pipeline.lock_reconciliation_account
        sessions = {}
        roles = {}

        def observe_batch(conn, auth, batch_id, **kwargs):
            row = locked_batch(conn, auth, batch_id, **kwargs)
            role = "ignore" if str(batch_id) == batch else "confirm"
            roles[conn] = role
            sessions[role] = conn.exec_driver_sql(
                "SELECT pg_backend_pid(), transaction_timestamp(), current_setting('transaction_isolation')"
            ).one()
            return row

        def ordered_lock(conn, account_id, user_id):
            if roles[conn] == "ignore":
                ignore_ready.set()
                assert confirm_locked.wait(WAIT)
                ignore_entering.set()
                lock_account(conn, account_id, user_id)
                assert midpoint_read.wait(WAIT)
            else:
                lock_account(conn, account_id, user_id)
                confirm_locked.set()
                assert ignore_entering.wait(WAIT)

        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(imports, "_owned_batch", observe_batch)
            patch.setattr(pipeline, "lock_reconciliation_account", ordered_lock)
            future = pool.submit(ignore, concurrent_client, batch, finding["id"])
            try:
                assert ignore_ready.wait(WAIT)
                confirmed = fx.confirm_ok(client, staged)
                assert confirmed["reconciliation"] == {"status": "diff", "diff_count": 1}
                (confirm_run,) = [r for r in fx.runs(engine, account) if r.id not in original_ids]
                with engine.connect() as conn:
                    midpoint = db_clock(conn)
                    at_midpoint = reconciliation.read(conn, account, midpoint)
                assert at_midpoint["as_of"] == confirm_run.created_at
            finally:
                confirm_locked.set()
                midpoint_read.set()
            ignored = future.result(timeout=WAIT)
        assert ignored.status_code == 200
        a, b = sessions["ignore"], sessions["confirm"]
        assert a[0] != b[0] and a[1] < b[1] and a[2] == b[2] == "read committed"
        (ignore_run,) = [
            r for r in fx.runs(engine, account) if r.id not in original_ids | {confirm_run.id}
        ]
        assert confirm_run.created_at <= midpoint < ignore_run.created_at
        assert fx.chain_count(engine, confirm_run.id) == 1
        assert fx.chain_count(engine, ignore_run.id) == 0
        with engine.connect() as conn:
            assert reconciliation.read(conn, account, midpoint) == at_midpoint
        latest = fx.get_json(client, "/reconciliation", account_id=account)
        assert dt.datetime.fromisoformat(latest["as_of"]) == ignore_run.created_at
        assert latest["status"] == "matched" and latest["items"] == []
        first = ignored.json()
        assert first["reconciliation"] == {"status": "matched", "diff_count": 0}
        assert_read_only_retry(engine, client, batch, finding["id"], first, monkeypatch)
        assert len(audits(engine, owner, batch)) == len(logs) + 1


@pytest.mark.parametrize("change", ["earlier-account", "committed-import"])
def test_accounts_marks_default_from_one_read_only_snapshot(
    a19_import_engine, a19_settings, monkeypatch, change
):
    engine = a19_import_engine
    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    with engine.begin() as conn:
        owner = fx.seed_user(conn)
        x = fx.seed_account(conn, owner, created_at=base)
        if change == "committed-import":
            y = fx.seed_account(conn, owner, created_at=base + dt.timedelta(days=1))
            batch = conn.scalar(
                insert(import_batches)
                .values(user_id=owner.id, account_id=y, kind="trades", status="previewed")
                .returning(import_batches.c.id)
            )

    selector = service.select_account
    masks = Mock(wraps=accounts._masked_codes)
    monkeypatch.setattr(accounts, "_masked_codes", masks)
    with fx.a19_client(engine, a19_settings, owner) as client, engine.connect() as writer:
        if change == "earlier-account":
            y = fx.seed_account(writer, owner, created_at=base - dt.timedelta(days=1))
        else:
            writer.execute(
                select(import_batches.c.id).where(import_batches.c.id == batch).with_for_update()
            )
            writer.execute(
                update(import_batches)
                .where(import_batches.c.id == batch)
                .values(status="committed", committed_at=base)
            )
        writer_pid = writer.scalar(select(func.pg_backend_pid()))
        page_read, committed = Event(), Event()

        def between_reads(reader, user_id, requested, *, at):
            assert reader.scalar(select(func.pg_backend_pid())) != writer_pid
            assert (
                reader.exec_driver_sql("SHOW transaction_isolation").scalar_one()
                == "repeatable read"
            )
            assert reader.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
            page_read.set()
            assert committed.wait(WAIT)
            return selector(reader, user_id, requested, at=at)

        choose = Mock(side_effect=between_reads)
        monkeypatch.setattr(service, "select_account", choose)
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(fx.get_json, client, "/accounts")
            try:
                assert page_read.wait(WAIT)
                writer.commit()
            finally:
                committed.set()
            old = first.result(timeout=WAIT)
        new = fx.get_json(client, "/accounts")

    def markers(page):
        assert page["next_cursor"] is None
        return [(UUID(row["id"]), row["is_default"]) for row in page["items"]]

    if change == "earlier-account":
        assert markers(old) == [(x, True)]
        assert markers(new) == [(x, False), (y, True)]
    else:
        assert markers(old) == [(y, False), (x, True)]
        assert markers(new) == [(y, True), (x, False)]
    assert choose.call_count == masks.call_count == 2
    for selection, masking in zip(choose.call_args_list, masks.call_args_list, strict=True):
        assert selection.args[0] is masking.args[0]
