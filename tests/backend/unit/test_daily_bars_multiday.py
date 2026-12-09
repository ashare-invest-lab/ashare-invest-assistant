"""Full history runs through the real daily outbox, shared egress and an isolated PG."""

import datetime as dt
import json
import os
import socket
import stat
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from decimal import Decimal
from functools import partial
from threading import Barrier
from types import SimpleNamespace

import pytest
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_reference_audit as reference
from app.ingest import egress
from app.ingest.daily_bars_multiday import MultidayBatch, missing_runs, schedule
from app.ingest.daily_bars_plan import DailyBarsPlanError
from app.marketdata.daily_bars import DailyBar, _replacement_audit
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from tests.backend.unit.test_daily_bars_gapfill import CODES, NOW, OWNER, world  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

FIRST = dt.date(2025, 12, 22)
CALENDAR = tuple(FIRST + dt.timedelta(days=i) for i in range(18))
HOLIDAYS = {dt.date(2026, 1, 1), dt.date(2026, 1, 2)}
DAYS = tuple(day for day in CALENDAR if day.weekday() < 5 and day not in HOLIDAYS)


def test_calendar_segments_do_not_bridge_existing_bars():
    assert list(missing_runs(DAYS, set(DAYS) - {DAYS[4]})) == [DAYS[:4], DAYS[5:]]


def test_batch_approval_has_a_per_tag_ceiling_without_a_default_daily_ceiling():
    assert MultidayBatch("EDGE", 500).page_days == 8
    with pytest.raises(DailyBarsPlanError, match="daily_bars_multiday_cap_invalid"):
        MultidayBatch("OVER", 501)


@pytest.fixture
def market(world, monkeypatch):  # noqa: F811
    w = world
    with w.engine.begin() as conn:
        conn.execute(update(securities).values(list_date=FIRST))
        conn.execute(
            insert(trading_calendar),
            [{"date": day, "is_open": day in DAYS} for day in CALENDAR],
        )
    connect = socket.socket.connect

    def loopback(sock, address):
        if isinstance(address, tuple):
            assert address[0] in ("127.0.0.1", "::1")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback)
    w.omit = set()
    original = egress.mairui_get.func  # world substituted only its transport

    def wire(path, secret, query, *, decimal):
        assert (
            decimal and path.startswith("/hsstock/history/") and path.endswith("/d/n/")
        )
        code = path.split("/")[3]
        assert query.startswith("?st=") and "&et=" in query and "lt=" not in query
        start, end = (
            dt.date.fromisoformat(part.split("=")[1]) for part in query[1:].split("&")
        )
        w.calls.append((code, start, end))
        returned = [d for d in DAYS if start <= d <= end and d not in w.omit]
        return 200, [
            {"t": d.isoformat(), "o": 10, "h": 10, "l": 10, "c": 10,
             "pc": 10, "v": 1, "a": 10, "sf": 0}
            for d in reversed(returned)
        ]

    monkeypatch.setattr(egress, "mairui_get", partial(original, transport=wire))
    return w


def queue(w, *, codes=None, page=8, cap=10, tag="MULTI", days=DAYS, apply=True, now=NOW):
    with w.engine.begin() as conn:
        counts = schedule(
            conn, owner=OWNER, codes=codes or CODES[:1], start=days[0], end=days[-1],
            batch=MultidayBatch(tag, cap, page), now=now, apply=apply,
            grant_reader=lambda _: w.grant,
        )
        return counts.missing, counts.pages, counts.enqueued


def tick(w):
    return consumer.tick(
        w.engine,
        grant_reader=lambda _: w.grant,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
        transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
        yield_history=True, paused_check=lambda: bool(w.client.exists(w.key)),
    )


def ledger(w):
    with w.engine.connect() as conn:
        return conn.execute(
            select(outbox.c.status, outbox.c.error_code, pipeline_runs.c.stats)
            .join_from(outbox, pipeline_runs)
            .order_by(outbox.c.created_at)
        ).all()


def saved(w):
    with w.engine.connect() as conn:
        return set(conn.execute(select(daily_bars.c.code, daily_bars.c.trade_date)))


@pytest.fixture
def local_cell(market, monkeypatch):
    w = market
    folder = w.root / "audit"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(reference, "AUDIT_DIR", folder)
    with w.engine.begin() as conn:
        conn.execute(insert(daily_bars).values(code=CODES[0], trade_date=DAYS[0], adj_type="none",
                     open=8, high=8, low=8, close=8, volume=100, amount=800, source="tdx_local"))
    return w, folder


def test_audit_boot_concurrent_and_restart(tmp_path, monkeypatch):
    parent = tmp_path / "state"
    parent.mkdir(mode=0o700)
    folder = parent / "daily-bars-reconcile"
    monkeypatch.setattr(reference, "AUDIT_DIR", folder)
    gate = Barrier(2)
    mkdir = os.mkdir

    def simultaneous(name, mode, *, dir_fd):
        gate.wait(timeout=5)
        return mkdir(name, mode, dir_fd=dir_fd)

    with monkeypatch.context() as mp:
        mp.setattr(os, "mkdir", simultaneous)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(reference.prepare_audit_directory) for _ in range(2)]
            assert all(f.result() for f in futures)
    before = folder.stat()
    assert stat.S_IMODE(before.st_mode) == 0o700 and before.st_uid == os.geteuid()
    evidence = folder / "existing"
    evidence.write_bytes(b"prior receipt")
    assert reference.prepare_audit_directory()
    assert os.path.samestat(folder.stat(), before) and evidence.read_bytes() == b"prior receipt"


@pytest.mark.parametrize("fault", [
    "missing_parent", "parent_mode", "child_mode", "parent_link", "child_link",
    "ancestor_link", "other_uid", "file",
])
def test_audit_boot_refuses_untrusted_path(tmp_path, monkeypatch, fault):
    parent = tmp_path / "state"
    target = tmp_path / "untouched"
    target.mkdir(mode=0o700)
    folder = parent / "daily-bars-reconcile"
    if fault == "parent_link":
        parent.symlink_to(target, target_is_directory=True)
    elif fault != "missing_parent":
        parent.mkdir(mode=0o700)
    if fault == "parent_mode":
        parent.chmod(0o750)
    elif fault == "child_mode":
        folder.mkdir(mode=0o755)
    elif fault == "child_link":
        folder.symlink_to(target, target_is_directory=True)
    elif fault == "ancestor_link":
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path, target_is_directory=True)
        folder = alias / "state" / folder.name
    elif fault == "other_uid":
        different_uid = os.geteuid() + 1
        monkeypatch.setattr(os, "geteuid", lambda: different_uid)
    elif fault == "file":
        folder.write_bytes(b"prior")
    monkeypatch.setattr(reference, "AUDIT_DIR", folder)
    assert not reference.prepare_audit_directory()
    assert not list(target.iterdir())
    if fault == "child_mode":
        assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    elif fault == "file":
        assert folder.read_bytes() == b"prior"
    elif fault != "child_link":
        assert not folder.exists()


def test_audit_boot_rejects_replacement_during_sync(tmp_path, monkeypatch):
    folder = tmp_path / "daily-bars-reconcile"
    monkeypatch.setattr(reference, "AUDIT_DIR", folder)
    sync = os.fsync

    def swap(fd):
        folder.rename(tmp_path / "moved")
        folder.mkdir(mode=0o700)
        sync(fd)

    monkeypatch.setattr(os, "fsync", swap)
    assert not reference.prepare_audit_directory()
    assert not list(folder.iterdir())


@pytest.mark.parametrize("unsafe_parent", [False, True])
def test_worker_boot_readies_only_trusted_local_replacements(local_cell, monkeypatch, unsafe_parent):
    from app import config
    from app.workers import ingest as worker

    w, folder = local_cell
    folder.rmdir()
    if unsafe_parent:
        w.root.chmod(0o750)
    # Socket guarding and core bootstrap are exercised separately; keep this process's fixture core.
    monkeypatch.setattr(worker._netguard, "install", lambda: None)
    monkeypatch.setattr(worker, "bootstrap_ingest_core", lambda _: w.engine)
    settings = config.get_settings().model_copy(update={"daily_bars_source": "mairui"})
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    loops = []
    monkeypatch.setattr(worker, "run", lambda name, **kw: loops.append(name) or 0)
    assert worker.main() == 0 and loops == ["ingest"]
    assert folder.is_dir() == (not unsafe_parent)
    assert queue(w, days=DAYS[:1], codes=CODES[:2]) == (2, 2, 2)
    tick(w)
    tick(w)
    assert sorted(call[0] for call in w.calls) == list(CODES[1:2] if unsafe_parent else CODES[:2])
    assert cell_source(w)[0] == ("tdx_local" if unsafe_parent else "mairui")


def cell_source(w):
    with w.engine.connect() as conn:
        return conn.execute(select(daily_bars.c.source, daily_bars.c.source_licence_id,
                                   daily_bars.c.close).where(daily_bars.c.code == CODES[0])).one()


@pytest.mark.parametrize(("previous", "kind"), [
    ("1.00", "replaced_mairui_same"), ("1.01", "replaced_mairui"),
])
def test_replacement_audit_uses_actual_sources(previous: str, kind: str) -> None:
    price = Decimal("1.00")
    bar = DailyBar("999991.SH", FIRST, "none", price, price, price, price, price,
                   Decimal(100), Decimal(100), False)
    row = dict(asdict(bar), source="mairui", close=Decimal(previous))
    record, = _replacement_audit(bar, row, "fixture", "tdx_local")
    assert record["kind"] == kind
    assert record["existing_source"] == record["replaced_source"] == "mairui"
    assert record["incoming_source"] == "tdx_local"


def test_local_day_replaced_once_and_audited(local_cell):
    w, folder = local_cell
    assert queue(w, days=DAYS[:1]) == (1, 1, 1)
    assert tick(w) == 1
    events = [json.loads(line) for line in next(folder.glob("*.jsonl")).read_text().splitlines()]
    assert events[0]["kind"] == "replaced_tdx_local"
    assert events[0]["replaced_source"] == events[0]["existing_source"] == "tdx_local"
    assert events[0]["incoming_source"] == "mairui"
    assert events[-1]["kind"] == "replace_result" and events[-1]["value"] == "committed"
    assert len({event["replacement_id"] for event in events}) == 1
    assert cell_source(w) == ("mairui", w.grant.licence_id, 10)
    assert ledger(w)[0].stats["replaced"] == 1 and ledger(w)[0].stats["inserted"] == 0
    assert queue(w, days=DAYS[:1]) == (0, 0, 0)
    assert len(w.calls) == 1


@pytest.mark.parametrize("fault", [
    "missing_dir", "before_update", "before_commit", "after_commit", "wrong_grant",
    "changed_after_send",
])
def test_local_day_audit_failures_preserve_evidence(local_cell, monkeypatch, fault):
    w, folder = local_cell
    assert queue(w, days=DAYS[:1]) == (1, 1, 1)
    if fault == "missing_dir":
        folder.rmdir()
    elif fault == "wrong_grant":
        w.grant = replace(w.grant, licence_id=uuid.UUID(int=99))
    elif fault == "changed_after_send":
        send = egress.mairui_get

        def change_grant(**options):
            result = send(**options)
            w.grant = replace(w.grant, licence_id=uuid.UUID(int=99))
            return result
        monkeypatch.setattr(egress, "mairui_get", change_grant)
    elif fault == "before_commit":
        store = reference.DailyReferenceAudit.store

        def rollback_after_update(self, *args):
            assert store(self, *args).replaced == 1
            raise DailyBarsPlanError("fixture_rollback")

        monkeypatch.setattr(reference.DailyReferenceAudit, "store", rollback_after_update)
    else:
        original = reference.DailyReferenceAudit.append

        def failing(self, event):
            if event and (event["kind"] == "replace_result") == (fault == "after_commit"):
                raise DailyBarsPlanError(reference.UNAVAILABLE)
            original(self, event)

        monkeypatch.setattr(reference.DailyReferenceAudit, "append", failing)
    tick(w)
    if fault == "after_commit":
        assert cell_source(w) == ("mairui", w.grant.licence_id, 10)
        assert ledger(w)[0].error_code == reference.UNCONFIRMED
        assert "committed" not in next(folder.glob("*.jsonl")).read_text()
    else:
        assert cell_source(w) == ("tdx_local", None, 8)
    if fault == "before_commit":
        assert "rolled_back" in next(folder.glob("*.jsonl")).read_text()
    assert ledger(w)[0].status != "done"
    assert len(w.calls) == int(fault not in ("missing_dir", "wrong_grant"))
    assert tick(w) == 0


def test_missing_audit_directory_still_allows_independent_empty_cell(local_cell):
    w, folder = local_cell
    folder.rmdir()
    assert queue(w, days=DAYS[:1], codes=CODES[:2]) == (2, 2, 2)
    tick(w)
    tick(w)
    assert [call[0] for call in w.calls] == [CODES[1]]
    assert cell_source(w) == ("tdx_local", None, 8)


@pytest.mark.parametrize("page_size", [1, 2])
def test_two_dates_explain_local_and_same_page_gaps(local_cell, page_size):
    w, folder = local_cell
    folder.rmdir()
    assert queue(w, days=DAYS[:2], page=page_size) == (2, 3 - page_size, 3 - page_size)
    for _ in range(3):
        tick(w)
    rows = ledger(w)
    failed, = [r for r in rows if r.status == "failed"]
    details = {x["trade_date"]: x["missing_reason"] for x in failed.stats["target_results"]}
    expected = {DAYS[0].isoformat(): reference.UNAVAILABLE}
    if page_size == 2:
        expected[DAYS[1].isoformat()] = reference.PAGE_HELD
        assert w.calls == []
        assert failed.stats["reserved"] == failed.stats["settled"] == 0
    else:
        assert w.calls == [(CODES[0], DAYS[1], DAYS[1])]
        assert len([r for r in rows if r.status == "done"]) == 1
    assert details == expected
    assert failed.stats["missing"] == len(expected)
    assert set(failed.stats["missing_dates"]) == set(expected)


@pytest.mark.parametrize("commit_outcome", ["server_reject", "lost_before", "lost_after"])
def test_commit_boundary_only_records_definite_rollback(local_cell, monkeypatch, commit_outcome):
    w, folder = local_cell
    assert queue(w, days=DAYS[:1]) == (1, 1, 1)
    if commit_outcome == "server_reject":
        with w.engine.begin() as conn:
            conn.exec_driver_sql("""CREATE FUNCTION reject_fixture_commit() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                IF NEW.error_code='daily_bars_reconcile_unconfirmed' THEN
                    RAISE EXCEPTION 'deferred test constraint'; END IF; RETURN NULL; END $$""")
            conn.exec_driver_sql("""CREATE CONSTRAINT TRIGGER fixture_reject AFTER UPDATE
                ON app.daily_bars_outbox DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                EXECUTE FUNCTION reject_fixture_commit()""")
    else:
        target = None
        store = reference.DailyReferenceAudit.store
        commit = w.engine.dialect.do_commit

        def remember_connection(self, conn, *args):
            nonlocal target
            result = store(self, conn, *args)
            assert result.replaced == 1
            target = conn.connection
            return result

        def lose_acknowledgement(connection):
            nonlocal target
            if connection is not target:
                return commit(connection)
            target = None
            if commit_outcome == "lost_after":
                commit(connection)
            else:
                connection.rollback()
            raise ConnectionError("synthetic acknowledgement lost")

        monkeypatch.setattr(reference.DailyReferenceAudit, "store", remember_connection)
        monkeypatch.setattr(w.engine.dialect, "do_commit", lose_acknowledgement)
    tick(w)
    events = [json.loads(x) for x in next(folder.glob("*.jsonl")).read_text().splitlines()]
    assert events[0]["kind"] == "replaced_tdx_local"
    outcomes = [e["value"] for e in events if e["kind"] == "replace_result"]
    row, = ledger(w)
    assert row.status == "failed"
    if commit_outcome == "server_reject":
        assert outcomes == ["rolled_back"] and row.error_code == reference.COMMIT_REJECTED
    else:
        assert outcomes == [] and row.error_code == reference.UNCONFIRMED
    assert cell_source(w)[0] == ("mairui" if commit_outcome == "lost_after" else "tdx_local")
    assert tick(w) == 0 and len(w.calls) == 1


@pytest.mark.parametrize("columns", [
    {"source_licence_id": uuid.UUID(int=90)}, {"source": "fake"}, {"low": None},
])
def test_occupied_nonpublic_key_is_preserved(local_cell, columns):
    w, _ = local_cell
    with w.engine.begin() as conn:
        conn.execute(update(daily_bars).values(**columns))
    assert queue(w, days=DAYS[:1]) == (0, 0, 0)
    assert tick(w) == 0 and not w.calls


def test_schedule_preserves_per_security_listing_and_existing_coverage(market):
    from app.db.tables.market import security_listing_status_history
    from app.ingest.daily_bars_multiday import missing_days

    w = market
    first, last = DAYS[:2]
    expected = {CODES[0]: {last}, CODES[1]: {first}, CODES[2]: set(),
                CODES[3]: {first}, CODES[4]: {first}}
    bar = {"adj_type": "none", "open": 8, "high": 8, "low": 8, "close": 8,
           "volume": 100, "amount": 800}
    with w.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == CODES[0]).values(list_date=last))
        conn.execute(update(securities).where(securities.c.code == CODES[4]).values(delist_date=last))
        conn.execute(insert(security_listing_status_history).values(
            code=CODES[1], listing_status="missing_from_list", valid_from=last, reason="missing_from_list",
        ))
        conn.execute(insert(daily_bars), [
            {**bar, "code": CODES[2], "trade_date": first, "source": "mairui",
             "source_licence_id": uuid.UUID(int=90), "is_suspended": False},
            {**bar, "code": CODES[2], "trade_date": last, "source": "mairui",
             "source_licence_id": w.grant.licence_id, "is_suspended": True},
        ])
        conn.execute(insert(daily_bars), [
            {**bar, "code": CODES[3], "trade_date": first, "source": "tdx_local", "pre_close": None},
            {**bar, "code": CODES[3], "trade_date": last, "source": "tdx_local", "pre_close": 8},
        ])
        assert {code: missing_days(conn, code, first, last) for code in CODES} == expected
    assert queue(w, days=(first, last), codes=[*reversed(CODES), CODES[0]]) == (4, 4, 4)
    with w.engine.connect() as conn:
        planned = conn.execute(select(outbox.c.trade_date, pipeline_runs.c.stats)
                               .join_from(outbox, pipeline_runs)).all()
    assert {(stats["codes_filter"][0], day) for day, stats in planned} == {
        (code, day) for code, days in expected.items() for day in days
    }
    assert not w.calls


def test_protected_window_and_stop_hold_until_normal_send(market):
    w = market
    assert queue(w, days=DAYS[:2], codes=CODES[:2]) == (4, 2, 2)
    w.stamp = NOW.replace(hour=17, minute=15)
    assert tick(w) == 0 and not w.calls
    w.stamp = NOW
    for stop in (w.root / "STOP", w.root / "listed-halt", w.root / "shared-halt"):
        stop.touch()
        assert tick(w) == 0 and not w.calls
        stop.unlink()
    assert tick(w) == tick(w) == 1
    assert len(w.calls) == 2 and len(saved(w)) == 4
    assert queue(w, days=DAYS[:2], codes=CODES[:2]) == (0, 0, 0)


def test_cli_plans_and_enqueues_without_http(market, monkeypatch, tmp_path, capsys):
    from app.cli import daily_bars_multiday as cli
    from app.cli.__main__ import main

    w = market
    monkeypatch.setattr(
        cli, "Settings", lambda: SimpleNamespace(daily_bars_source="mairui")
    )
    monkeypatch.setattr(cli, "_engine", lambda _: w.engine)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: w.grant)
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    listed = tmp_path / "fictional-list.txt"
    listed.write_text(CODES[0], encoding="utf-8")
    args = ["daily-bars-multiday", "--owner", str(OWNER),
            "--start", str(DAYS[0]), "--end", str(DAYS[-1]),
            "--codes-file", str(listed), "--max-calls", "3", "--tag", "CLI"]
    assert main(args) == 0
    preview = capsys.readouterr().out
    assert (
        "estimated_pages=2" in preview
        and "page_days=8 provider_page_limit=未验证" in preview
    )
    assert main([*args, "--page-days", "0"]) == 1
    assert "daily_bars_history_page_size_unverified" in capsys.readouterr().out
    assert main([*args, "--page-days", "6"]) == 0 and not ledger(w)
    assert "estimated_pages=2" in capsys.readouterr().out
    assert main([*args, "--page-days", "6", "--apply"]) == 0 and len(ledger(w)) == 2
    assert not w.calls


def test_cli_preserves_large_lists_under_server_side_binding(market, monkeypatch, tmp_path, capsys):
    from app import bj_offline_volume
    from app.cli import daily_bars_multiday as cli
    from sqlalchemy import event
    from sqlalchemy.exc import DBAPIError

    w = market
    codes = [f"{900000 + i:06d}.SH" for i in range(65536)] + [CODES[0]]
    prefixes = tuple(str(i) for i in range(900, 966))
    monkeypatch.setattr(bj_offline_volume, "_SH", (*bj_offline_volume._SH, *prefixes))
    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(daily_bars_source="mairui"))
    monkeypatch.setattr(cli, "_engine", lambda _: w.engine)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: w.grant)
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    listed = tmp_path / "fictional-list.txt"
    listed.write_text("\n".join(codes), encoding="utf-8")
    binds = []

    def capture(_conn, _cursor, statement, params, *_):
        if "market.security_listing_status_history" in statement:
            arrays = [len(value) for value in params.values() if isinstance(value, list)]
            binds.append((len(params), arrays))

    event.listen(w.engine, "before_cursor_execute", capture)
    try:
        exit_code = cli.main([
            "--owner", str(OWNER), "--start", str(DAYS[0]), "--end", str(DAYS[0]),
            "--codes-file", str(listed), "--max-calls", "1", "--tag", "CLI-LARGE",
        ])
    except DBAPIError as error:
        raise AssertionError(
            f"driver={w.engine.dialect.driver} codes={len(codes)} binds={binds}: {error.orig}",
        ) from None
    finally:
        event.remove(w.engine, "before_cursor_execute", capture)
    output = capsys.readouterr().out
    print(f"driver={w.engine.dialect.driver} codes={len(codes)} binds={binds} {output.strip()}")
    assert exit_code == 0 and "missing=1 estimated_pages=1" in output
    assert len(binds) == 1 and binds[0][0] < 32 and binds[0][1] == [len(codes)]
    assert not ledger(w) and not w.calls


@pytest.mark.parametrize("size", [9, 10])
def test_long_page_requires_explicit_cli_size_and_is_one_request(market, monkeypatch, tmp_path, capsys, size):
    from app.cli import daily_bars_multiday as cli
    from app.cli.__main__ import main

    w = market
    days = DAYS[-size:]  # Includes a weekend and holidays between the endpoints.
    monkeypatch.setattr(cli, "Settings", lambda: SimpleNamespace(daily_bars_source="mairui"))
    monkeypatch.setattr(cli, "_engine", lambda _: w.engine)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: w.grant)
    monkeypatch.setattr(cli, "_now", lambda: NOW)
    listed = tmp_path / "fictional-list.txt"
    listed.write_text(CODES[0], encoding="utf-8")
    args = ["daily-bars-multiday", "--owner", str(OWNER), "--start", str(days[0]),
            "--end", str(days[-1]), "--codes-file", str(listed), "--max-calls", "1", "--tag", "EDGE"]
    assert main(args) == 0 and "estimated_pages=2" in capsys.readouterr().out
    assert main([*args, "--page-days", "11", "--apply"]) == 1
    assert "daily_bars_history_page_size_unverified" in capsys.readouterr().out
    with pytest.raises(ValueError, match="one-day"):
        fetcher.validate_backfill_universe("listed_sh_sz", "backfill", CODES[:1],
                                           capped_list=True, window_trading_days=size)
    args += ["--page-days", str(size)]
    assert main(args) == 0 and not ledger(w) and not w.calls
    preview = capsys.readouterr().out
    assert f"missing={size} estimated_pages=1" in preview
    assert f"page_days={size} provider_page_limit=未验证" in preview
    assert main([*args, "--apply"]) == 0 and len(ledger(w)) == 1 and not w.calls
    (w.root / "STOP").touch()
    assert tick(w) == 0 and not w.calls
    (w.root / "STOP").unlink()
    assert tick(w) == 1 and tick(w) == 0
    assert w.calls == [(CODES[0], days[0], days[-1])]
    assert saved(w) == {(CODES[0], d) for d in days}
    row, = ledger(w)
    assert row.status == "done" and row.stats["reserved"] == row.stats["settled"] == 1


def test_pending_high_priority_yields_with_no_history_request(market):
    from app.ingest import runtime
    from app.ingest.state import Priority
    from tests.backend.unit.test_daily_bars_gapfill import LICENCE

    w = market
    queue(w, days=DAYS[:2])
    core = runtime.get_ingest_core()
    core.scheduler.submit(LICENCE, Priority.P0, object())
    assert tick(w) == 0 and not w.calls
    core.scheduler.drop_licence(LICENCE)
    assert tick(w) == 1 and len(w.calls) == 1


def test_cap_and_tag_bind_original_list_across_rounds(market):
    w = market
    w.client.set(w.key, "1")
    assert queue(w, codes=CODES[:2], cap=2) == (24, 4, 2)
    assert tick(w) == 0 and not w.calls
    w.client.delete(w.key)
    assert queue(w, codes=CODES[:2], cap=2) == (24, 4, 0)
    with pytest.raises(DailyBarsPlanError, match="budget_mismatch"):
        queue(w, codes=CODES[1:2], cap=2)
    assert tick(w) == tick(w) == 1
    assert queue(w, codes=CODES[:2], cap=2) == (12, 2, 0)
    assert sorted(w.calls) == [(CODES[0], DAYS[0], DAYS[7]), (CODES[0], DAYS[8], DAYS[-1])]
    assert len(saved(w)) == 12 and tick(w) == 0
    assert all(r.status == "done" and r.stats["reserved"] == r.stats["settled"] == 1
               for r in ledger(w))


@pytest.mark.parametrize("days,omitted", [(DAYS[:3], DAYS[1:2]), (DAYS[-10:], DAYS[-2:])])
def test_short_page_never_refunds_or_replays_missing_day(market, days, omitted):
    w = market
    w.omit = set(omitted)
    assert queue(w, codes=CODES[:2], days=days, page=len(days)) == (2 * len(days), 2, 2)
    assert tick(w) == 1
    code = w.calls[0][0]
    w.engine.dispose()
    assert tick(w) == 1 and len(w.calls) == 1
    row, unsent = sorted(ledger(w), key=lambda r: -r.stats["reserved"])
    assert unsent.status == "failed" and unsent.error_code == "daily_bars_multiday_tag_stopped"
    assert unsent.stats["reserved"] == unsent.stats["settled"] == 0
    assert row.status == "failed" and row.stats["missing_dates"] == [str(d) for d in omitted]
    assert row.stats["reserved"] == row.stats["settled"] == 1
    assert w.calls == [(code, days[0], days[-1])]
    assert saved(w) == {(code, d) for d in days if d not in omitted}
    assert queue(w, codes=[code], days=days, tag="NEW") == (len(omitted), 0, 0)
    with w.engine.begin() as conn:
        assert enqueue(conn, trade_date=omitted[0], user_id=OWNER, batch_kind="backfill",
                       window_trading_days=1, codes=[code], universe="listed_sh_sz",
                       call_cap={"tag": "OTHER", "max_calls": 1}, now=NOW,
                       grant_reader=lambda _: w.grant) == 1
    assert tick(w) == 1 and len(w.calls) == 1
    assert any(r.error_code == "daily_bars_unverified_attempt" for r in ledger(w))
    assert tick(w) == 0 and len(w.calls) == 1


@pytest.mark.parametrize("change", ["legacy", "missing_proof", "licence", "list", "calendar", "ledger"])
def test_recheck_after_enqueue_before_wire(market, change):
    from dataclasses import replace

    w = market
    assert queue(w, days=DAYS[:3]) == (3, 1, 1)
    with w.engine.begin() as conn:
        if change == "licence":
            w.grant = replace(w.grant, digest="changed")
        elif change == "ledger":
            conn.execute(update(pipeline_runs).values(stats=pipeline_runs.c.stats.concat({"reserved": 0})))
        elif change == "list":
            conn.execute(update(pipeline_runs).values(
                stats=pipeline_runs.c.stats.concat({"codes_filter": CODES[2:3]})))
        elif change == "calendar":
            conn.execute(update(trading_calendar).where(trading_calendar.c.date == DAYS[1])
                         .values(is_open=False))
        else:
            assert enqueue(conn, trade_date=DAYS[1], user_id=OWNER, batch_kind="backfill",
                           window_trading_days=1, codes=CODES[:2], now=NOW,
                           grant_reader=lambda _: w.grant) == 1
            prior = conn.scalar(update(outbox).where(outbox.c.trade_date == DAYS[1]).values(
                status="done", attempted_at=NOW, finished_at=NOW,
            ).returning(outbox.c.pipeline_run_id))
            count = 2 if change == "legacy" else 1
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == prior).values(
                stats=pipeline_runs.c.stats.concat({"codes": count})))
    assert tick(w) == 1 and not w.calls
    new, = [r for r in ledger(w) if "multiday" in r.stats]
    assert new.status == "failed" and new.error_code and not new.stats.get("reserved")


@pytest.mark.parametrize("overlap", [False, True])
@pytest.mark.parametrize("size", [3, 10])
def test_old_cleared_single_day_does_not_replay_or_block_other_symbols(market, overlap, size):
    w = market
    day = DAYS[1]
    old_at = NOW - dt.timedelta(days=int(overlap))
    with w.engine.begin() as conn:
        assert enqueue(conn, trade_date=day, user_id=OWNER, batch_kind="backfill",
                       window_trading_days=1, codes=CODES[:2], universe="listed_sh_sz",
                       call_cap={"tag": "OLD", "max_calls": 2}, now=old_at,
                       grant_reader=lambda _: w.grant) == 1
        conn.execute(update(outbox).values(status="failed", error_code=consumer.HALT_CLEARED,
                                           attempted_at=old_at, finished_at=old_at))
        plan = [[c, str(day), str(day)] for c in CODES[:2]]
        conn.execute(update(pipeline_runs).values(status="failed", finished_at=old_at,
                     stats=pipeline_runs.c.stats.concat({"plan": plan, "reserved": 2, "settled": 1})))
    code = CODES[1] if overlap else CODES[2]
    pages = 2 if overlap else 1
    assert queue(w, codes=[code], days=DAYS[:size], page=size) == (size, pages, pages)
    for _ in range(pages):
        assert tick(w) == 1
    assert tick(w) == 0
    assert len(w.calls) == pages
    if overlap:
        assert all(not start <= day <= end for _, start, end in w.calls)
    assert saved(w) == {(code, d) for d in DAYS[:size] if not overlap or d != day}


@pytest.mark.parametrize("pause", [False, True])
def test_only_unsent_reservation_can_resume(market, monkeypatch, redis_url, pause):
    w = market
    queue(w, days=DAYS[:3], cap=1)
    get = egress.mairui_get

    def defer(*, before_send, **kwargs):
        def after_reserve():
            before_send()
            if not pause:
                raise egress.EgressDenied("shared_rate_limited")
            w.client.set(w.key, "1")

        return get(before_send=after_reserve, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(egress, "mairui_get", defer)
        patch.setattr(egress, "get_settings", lambda: SimpleNamespace(
            redis_url=redis_url, health_check_timeout_s=1, ingest_paused_key=w.key))
        assert tick(w) == 0 and not w.calls
    row, = ledger(w)
    assert row.status == "pending" and row.stats["reserved"] == row.stats["settled"] == 0
    w.client.delete(w.key)
    w.engine.dispose()
    assert tick(w) == 1 and tick(w) == 0 and len(w.calls) == 1


@pytest.mark.parametrize("legacy_halt", [False, True])
def test_exact_network_unknown_leaves_other_pages_consumable(market, monkeypatch, legacy_halt):
    from app.ingest import runtime
    from app.ingest.core import IngestCore
    from app.ingest.egress import WireNetworkError

    w = market
    original = egress.mairui_get
    transport = original.keywords["transport"]

    def second_unknown(path, secret, query, *, decimal):
        result = transport(path, secret, query, decimal=decimal)
        if len(w.calls) == 2:
            raise WireNetworkError("uncertain_network_result")
        return result

    monkeypatch.setattr(egress, "mairui_get", partial(original.func, transport=second_unknown))
    days = DAYS[:2]
    assert queue(w, codes=CODES[:3], days=days, cap=3) == (6, 3, 3)
    assert tick(w) == 1 and tick(w) == 1
    assert not (w.root / "listed-halt").exists()
    failed, = [r for r in ledger(w) if r.status == "failed"]
    assert (failed.error_code, failed.stats["reserved"], failed.stats["settled"]) == (
        "daily_bars_network", 1, 0,
    )
    assert failed.stats["response"]["network_result"] == "uncertain_network_result"
    unknown = w.calls[1][0]
    w.engine.dispose()
    fresh = IngestCore(w.rates, engine=w.engine)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: fresh)
    with w.engine.connect() as conn:
        until = conn.scalar(select(licences.c.paused_until).where(licences.c.id == w.grant.licence_id))
    assert until >= w.stamp + dt.timedelta(seconds=60)
    w.stamp = until - dt.timedelta(milliseconds=1)
    assert tick(w) == 0
    assert len(w.calls) == 2
    w.stamp = until + dt.timedelta(milliseconds=1)
    if legacy_halt:
        # Model the pre-fix hard stop and the existing maintenance transitions in isolation.
        halted_file = w.root / "listed-halt"
        halted_file.touch()
        with w.engine.begin() as conn:
            unknown_id = conn.scalar(update(outbox).where(outbox.c.status == "failed")
                                     .values(status="halted").returning(outbox.c.id))
        assert tick(w) == 0 and halted_file.exists()
        halted_file.unlink()
        assert tick(w) == 0
        with w.engine.begin() as conn:
            conn.execute(update(outbox).where(outbox.c.id == unknown_id).values(
                status="failed", error_code=consumer.HALT_CLEARED))
    assert queue(w, codes=[unknown], days=days, tag="OVERLAP", now=w.stamp) == (2, 0, 0)
    assert tick(w) == 1
    assert tick(w) == 0
    assert len(w.calls) == len({call[0] for call in w.calls}) == 3
    assert sorted(r.status for r in ledger(w)) == ["done", "done", "failed"]
    assert saved(w) == {(code, day) for code in CODES[:3] if code != unknown for day in days}
    with w.engine.connect() as conn:
        wires = conn.execute(select(ingest_request_log).where(
            ingest_request_log.c.endpoint_key == "daily_bars.history"
        )).mappings().all()
    assert len(wires) == 3
    wire, = [r for r in wires if r["status"] == "failed"]
    assert (wire["http_status"], wire["mairui_code"]) == (None, "uncertain_network_result")
    assert wire["finished_at"] is not None


def use_first_responses(w, monkeypatch, responses):
    original = egress.mairui_get
    transport = original.keywords["transport"]

    def respond(path, secret, query, *, decimal):
        result = transport(path, secret, query, decimal=decimal)
        return responses[len(w.calls) - 1] if len(w.calls) <= len(responses) else result

    monkeypatch.setattr(egress.pacing, "_clock", lambda conn: w.stamp)
    monkeypatch.setattr(egress, "mairui_get", partial(original.func, transport=respond))


@pytest.mark.parametrize(("http", "body", "business"), [(429, {}, None), (200, {"code": 103}, "103")])
def test_confirmed_limit_keeps_its_receipt_and_original_pause(market, monkeypatch, http, body, business):
    w = market
    use_first_responses(w, monkeypatch, [(http, body)])
    assert queue(w, codes=CODES[:2], days=DAYS[:2], cap=2) == (4, 2, 2)
    assert tick(w) == 1
    failed, = [r for r in ledger(w) if r.status == "failed"]
    assert failed.error_code == "daily_bars_ip_limited"
    assert (failed.stats["reserved"], failed.stats["settled"]) == (1, 1)
    response = failed.stats["response"]
    assert (response["http_status"], response["business_code"], response["classification"]) == (
        http, business, "ip_limited",
    )
    assert "network_result" not in response
    assert tick(w) == 0 and not saved(w)
    with w.engine.connect() as conn:
        wire, = conn.execute(select(ingest_request_log).where(
            ingest_request_log.c.endpoint_key == "daily_bars.history"
        )).mappings().all()
        assert wire["status"] == "failed" and wire["http_status"] == http
        assert wire["finished_at"] is not None
        until = conn.scalar(select(licences.c.paused_until))
        assert until == w.stamp + dt.timedelta(seconds=w.rates.ip_limited_pause_s)
    first_wire, first_stats = dict(wire), dict(failed.stats)
    w.stamp = until - dt.timedelta(microseconds=1)
    assert tick(w) == 0 and len(w.calls) == 1
    w.stamp = until
    assert tick(w) == 1 and len(w.calls) == 2
    assert tick(w) == 0
    limited, succeeded = (call[0] for call in w.calls)
    assert limited != succeeded
    assert saved(w) == {(succeeded, day) for day in DAYS[:2]}
    assert queue(w, codes=[limited], days=DAYS[:2], tag="LIMITOVERLAP", now=w.stamp) == (2, 0, 0)
    with w.engine.connect() as conn:
        wire_again = conn.execute(select(ingest_request_log).where(
            ingest_request_log.c.id == first_wire["id"]
        )).mappings().one()
    assert dict(wire_again) == first_wire
    assert [r.stats for r in ledger(w) if r.status == "failed"] == [first_stats]
    assert sum(r.stats["reserved"] for r in ledger(w)) == 2


@pytest.mark.parametrize(("http", "body", "wrong_http", "wrong_code"), [
    (429, {}, 200, None), (200, {"code": 103}, 200, None),
])
def test_limit_response_without_matching_wire_stops_tag(
    market, monkeypatch, http, body, wrong_http, wrong_code,
):
    w = market
    use_first_responses(w, monkeypatch, [(http, body)])
    assert queue(w, codes=CODES[:2], days=DAYS[:2], cap=2) == (4, 2, 2)
    assert tick(w) == 1
    with w.engine.begin() as conn:
        conn.execute(update(ingest_request_log).where(
            ingest_request_log.c.endpoint_key == "daily_bars.history"
        ).values(http_status=wrong_http, mairui_code=wrong_code))
        w.stamp = conn.scalar(select(licences.c.paused_until))
    assert tick(w) == 1 and tick(w) == 0 and len(w.calls) == 1
    assert not saved(w)
    assert any(r.error_code == "daily_bars_multiday_tag_stopped" for r in ledger(w))


def test_repeated_confirmed_limits_observe_original_escalation(market, monkeypatch):
    w = market
    escalation = w.rates.ip_limited_escalate
    count = escalation.count
    limited = [(429, {}) if n % 2 == 0 else (200, {"code": 103}) for n in range(count)]
    use_first_responses(w, monkeypatch, limited)
    codes = CODES[:count + 1]
    assert len(codes) == count + 1
    assert queue(w, codes=codes, days=DAYS[:1], cap=len(codes)) == (len(codes),) * 3
    for attempt in range(1, count + 1):
        assert tick(w) == 1 and len(w.calls) == attempt
        with w.engine.connect() as conn:
            until = conn.scalar(select(licences.c.paused_until))
        pause = escalation.pause_s if attempt == count else w.rates.ip_limited_pause_s
        assert until == w.stamp + dt.timedelta(seconds=pause)
        w.stamp = until - dt.timedelta(microseconds=1)
        assert tick(w) == 0 and len(w.calls) == attempt
        w.stamp = until
    assert tick(w) == 1 and tick(w) == 0
    assert len(w.calls) == len({r[0] for r in w.calls}) == len(codes)
    assert saved(w) == {(w.calls[-1][0], DAYS[0])}


@pytest.mark.parametrize("contradiction", [
    "unsettled", "mixed_response", "two_wires", "invalid_recognition_time",
])
def test_confirmed_limit_requires_consistent_settlement_and_one_wire(
    market, monkeypatch, contradiction,
):
    w = market
    use_first_responses(w, monkeypatch, [(200, {"code": 103})])
    assert queue(w, codes=CODES[:2], days=DAYS[:2], cap=2) == (4, 2, 2)
    assert tick(w) == 1 and len(w.calls) == 1
    with w.engine.begin() as conn:
        run_id, stats = conn.execute(select(pipeline_runs.c.id, pipeline_runs.c.stats)
                                     .where(pipeline_runs.c.error == "daily_bars_ip_limited")).one()
        if contradiction == "two_wires":
            wire = dict(conn.execute(select(ingest_request_log).where(
                ingest_request_log.c.endpoint_key == "daily_bars.history"
            )).mappings().one())
            key = wire["dedup_key"].rsplit(":", 1)[0] + ":" + str(uuid.uuid4())
            wire.update(dedup_key=key, id=uuid.uuid5(uuid.NAMESPACE_URL, key))
            conn.execute(insert(ingest_request_log).values(**wire))
        else:
            if contradiction == "unsettled":
                stats["settled"] = 0
            elif contradiction == "mixed_response":
                stats["response"]["network_result"] = "uncertain_network_result"
            else:
                stats["response"]["recognized_at"] = "invalid"
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(stats=stats))
        w.stamp = conn.scalar(select(licences.c.paused_until))
    assert tick(w) == 1 and tick(w) == 0
    assert len(w.calls) == 1 and not saved(w)
    assert any(r.error_code == "daily_bars_multiday_tag_stopped" for r in ledger(w))
