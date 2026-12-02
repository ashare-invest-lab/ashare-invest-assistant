"""Watchlist-only queue selection/consumption isolation on an isolated PG and Redis."""

import datetime as dt
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists, runtime
from app.ingest import watchlist_history as history
from app.ingest.state import Priority
from sqlalchemy import func, insert, select, update

from tests.backend.unit.test_daily_bars_gapfill import world  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401
from tests.backend.unit.test_watchlist_history import (
    CODES,
    DAYS,
    LICENCE,
    NOW,
    OWNER,
    RID,
    add,
    bars,
)
from tests.backend.unit.test_watchlist_history import (
    service as wl_service,  # noqa: F401
)

OTHER_OWNER = uuid.UUID("00000000-0000-4000-8000-000000000099")
OTHER_LICENCE = uuid.UUID("00000000-0000-4000-8000-000000000098")


def isolated_tick(w, *, scan_watchlist: bool = True, owners=None, grant_reader=None):
    return history.tick(
        w.engine,
        transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
        grant_reader=grant_reader,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
        paused_check=lambda: bool(w.client.exists(w.key)),
        scan_watchlist=scan_watchlist,
        owners=owners,
        yield_history=True,
    )


def seed_outbox_row(
    conn,
    *,
    user_id: uuid.UUID,
    licence_id: uuid.UUID,
    trade_date: dt.date,
    created_at: dt.datetime,
    idempotency_key: str,
    status: str = "pending",
    batch_kind: str = "backfill",
    window_trading_days: int | None = 1,
    attempted_at: dt.datetime | None = None,
    finished_at: dt.datetime | None = None,
    error_code: str | None = None,
    receipt_id: uuid.UUID = RID,
    receipt_digest: str = "legacy-digest",
    stats: dict | None = None,
) -> uuid.UUID:
    run_status = "ok" if status == "done" else ("running" if status == "pending" else status)
    run_id = conn.scalar(
        insert(pipeline_runs)
        .values(
            kind="daily_batch",
            step="daily_bars.fetch",
            run_date=trade_date,
            status=run_status,
            stats=stats or {"user_id": str(user_id), "universe": "listed_sh_sz"},
        )
        .returning(pipeline_runs.c.id)
    )
    return conn.scalar(
        insert(outbox)
        .values(
            kind=fetcher.KIND,
            user_id=user_id,
            trade_date=trade_date,
            batch_kind=batch_kind,
            window_trading_days=window_trading_days,
            batch_seq=0,
            idempotency_key=idempotency_key,
            source_licence_id=licence_id,
            receipt_id=receipt_id,
            receipt_digest=receipt_digest,
            pipeline_run_id=run_id,
            status=status,
            created_at=created_at,
            attempted_at=attempted_at,
            finished_at=finished_at,
            error_code=error_code,
        )
        .returning(outbox.c.id)
    )


def seed_wl_row(
    conn,
    *,
    user_id: uuid.UUID,
    licence_id: uuid.UUID,
    code: str,
    created_at: dt.datetime,
    tag: str,
    receipt_id: uuid.UUID = RID,
    receipt_digest: str = "legacy-digest",
    extra_stats: dict | None = None,
) -> uuid.UUID:
    key = (
        f"{user_id}:{DAYS[-1]}:8:backfill:0:codes={code}"
        f":universe=multiday_history:d={created_at:%Y%m%d}:watchlist:md=s:d:{DAYS[-8]}"
        f":limit=20:call_cap={tag}"
    )
    stats = {
        "user_id": str(user_id),
        "universe": "multiday_history",
        "codes_filter": [code],
        "multiday": f"s:d:{DAYS[-8]}",
        "call_cap": {"tag": tag, "max_calls": 20},
        **(extra_stats or {}),
    }
    return seed_outbox_row(
        conn,
        user_id=user_id,
        licence_id=licence_id,
        trade_date=DAYS[-1],
        created_at=created_at,
        idempotency_key=key,
        window_trading_days=8,
        receipt_id=receipt_id,
        receipt_digest=receipt_digest,
        stats=stats,
    )


def snapshot_rows(conn, row_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple]:
    rows = (
        conn.execute(
            select(
                outbox.c.id,
                outbox.c.status,
                outbox.c.attempted_at,
                outbox.c.finished_at,
                outbox.c.error_code,
                outbox.c.created_at,
                outbox.c.trade_date,
                outbox.c.batch_kind,
                outbox.c.window_trading_days,
                outbox.c.idempotency_key,
                outbox.c.source_licence_id,
                outbox.c.receipt_id,
                outbox.c.receipt_digest,
                pipeline_runs.c.status.label("run_status"),
                pipeline_runs.c.stats,
            )
            .join_from(outbox, pipeline_runs)
            .where(outbox.c.id.in_(row_ids))
        )
        .mappings()
        .all()
    )
    return {r["id"]: tuple(r.values()) for r in rows}


def test_nine_frozen_legacy_in_cutoff_and_resume_rows_untouched_while_watchlist_completes(
    wl_service,  # noqa: F811
):
    w = wl_service
    legacy_ids: list[uuid.UUID] = []
    with w.engine.begin() as conn:
        for i in range(9):
            day = DAYS[i]
            legacy_ids.append(
                seed_outbox_row(
                    conn,
                    user_id=OWNER,
                    licence_id=LICENCE,
                    trade_date=day,
                    created_at=NOW - dt.timedelta(days=10 - i),
                    idempotency_key=f"{OWNER}:{day}:1:backfill:0:universe=listed_sh_sz",
                    stats={
                        "user_id": str(OWNER),
                        "universe": "listed_sh_sz",
                        "window_trading_days": 1,
                    },
                )
            )
        legacy_ids.append(
            seed_outbox_row(
                conn,
                user_id=OWNER,
                licence_id=LICENCE,
                trade_date=DAYS[-1],
                created_at=NOW - dt.timedelta(hours=1),
                idempotency_key=f"{OWNER}:{DAYS[-1]}:1:backfill:0:codes={CODES[1]}",
                stats={
                    "user_id": str(OWNER),
                    "codes_filter": [CODES[1]],
                    "window_trading_days": 1,
                },
            )
        )
        legacy_ids.append(
            seed_outbox_row(
                conn,
                user_id=OWNER,
                licence_id=LICENCE,
                trade_date=DAYS[-2],
                created_at=NOW - dt.timedelta(days=2),
                idempotency_key=f"{OWNER}:{DAYS[-2]}:1:backfill:0:legacy-resume",
                status="done",
                attempted_at=NOW - dt.timedelta(days=2),
                finished_at=NOW - dt.timedelta(days=2),
                error_code=consumer.RESUME_PENDING,
                stats={
                    "user_id": str(OWNER),
                    "universe": "listed_sh_sz",
                    "plan": [[CODES[1], DAYS[-2].isoformat(), DAYS[-2].isoformat()]],
                    "reserved": 1,
                    "settled": 1,
                },
            )
        )
        before = snapshot_rows(conn, legacy_ids)

    assert add(w) == 201
    assert isolated_tick(w, owners=(OWNER,)) == 1
    assert isolated_tick(w, owners=(OWNER,)) == 1
    assert isolated_tick(w, owners=(OWNER,)) == 1
    assert isolated_tick(w, owners=(OWNER,)) == 0

    assert len(w.calls) == 3 and len(bars(w)) == 20
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, legacy_ids) == before
        non_wl = conn.scalar(
            select(func.count())
            .select_from(outbox)
            .where(~outbox.c.idempotency_key.contains(":watchlist:md=", autoescape=True))
        )
        assert non_wl == 11 and set(conn.scalars(select(daily_bars.c.code))) == {CODES[0]}


def test_legacy_uncertain_and_halted_rows_block_without_mutating_rows_or_writing_halt(
    wl_service,  # noqa: F811
):
    w = wl_service
    assert add(w) == 201
    with w.engine.begin() as conn:
        assert (
            history.scan(
                conn,
                w.stamp,
                grant_reader=None,
                stop=w.root / "STOP",
                halt=w.root / "listed-halt",
                paused=lambda: False,
            )
            == 1
        )
        wl_id = conn.scalar(select(outbox.c.id))
        uncertain_id = seed_outbox_row(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            trade_date=DAYS[0],
            created_at=NOW - dt.timedelta(days=3),
            idempotency_key=f"{OWNER}:{DAYS[0]}:1:backfill:0:legacy-uncertain",
            status="running",
            attempted_at=NOW - dt.timedelta(days=3),
        )
        before = snapshot_rows(conn, [wl_id, uncertain_id])

    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    assert not (w.root / "listed-halt").exists()
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, [wl_id, uncertain_id]) == before

    with w.engine.begin() as conn:
        conn.execute(
            update(outbox)
            .where(outbox.c.id == uncertain_id)
            .values(status="halted", error_code="daily_bars_upstream_halted")
        )
        before_halted = snapshot_rows(conn, [wl_id, uncertain_id])
    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, [wl_id, uncertain_id]) == before_halted


def test_applicable_stop_halt_pause_window_and_priority_preserve_latches_and_send_zero(
    wl_service, monkeypatch  # noqa: F811
):
    w = wl_service
    assert add(w) == 201
    with w.engine.begin() as conn:
        assert (
            history.scan(
                conn,
                w.stamp,
                grant_reader=None,
                stop=w.root / "STOP",
                halt=w.root / "listed-halt",
                paused=lambda: False,
            )
            == 1
        )
        wl_id = conn.scalar(select(outbox.c.id))
        before = snapshot_rows(conn, [wl_id])

    for path, content in (
        (w.root / "STOP", "stop"),
        (w.root / "listed-halt", "limit_103_or_429"),
        (w.root / fetcher.ROUTINE_HALT.name, "routine_halt"),
    ):
        path.write_text(content, encoding="utf-8")
        assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
        assert path.read_text(encoding="utf-8") == content
        path.unlink()

    shared_halt = w.root / "shared-halt"
    shared_halt.write_text("shared", encoding="utf-8")
    monkeypatch.setattr(daily_lists, "HALT", shared_halt)
    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    shared_halt.unlink()

    w.client.set(w.key, "1")
    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    w.client.delete(w.key)

    core = runtime.get_ingest_core()
    core.scheduler.submit(LICENCE, Priority.P0, object())
    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    core.scheduler.drop_licence(LICENCE)

    today = NOW.date()
    with w.engine.begin() as conn:
        routine_id = seed_outbox_row(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            trade_date=today,
            created_at=NOW - dt.timedelta(minutes=5),
            idempotency_key=f"{OWNER}:{today}:None:daily:0",
            batch_kind="daily",
            window_trading_days=None,
            stats={"user_id": str(OWNER)},
        )
        routine_before = snapshot_rows(conn, [routine_id])
    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    with w.engine.begin() as conn:
        assert snapshot_rows(conn, [routine_id]) == routine_before
        conn.execute(update(outbox).where(outbox.c.id == routine_id).values(status="done"))

    saved_stamp = w.stamp
    for stamp in (NOW.replace(hour=22, minute=45), NOW.replace(hour=17, minute=15)):
        w.stamp = stamp
        assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    w.stamp = saved_stamp

    with w.engine.connect() as conn:
        assert snapshot_rows(conn, [wl_id]) == before
    assert isolated_tick(w, owners=(OWNER,)) == 1 and len(w.calls) == 1


def test_authorized_set_isolation_skips_other_owner_stale_grant_crafted_and_fail_closed(
    wl_service, monkeypatch  # noqa: F811
):
    w = wl_service
    grant = fetcher.read_daily_bars_grant(now=NOW, user_id=OWNER)
    with w.engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=OTHER_OWNER,
                username="other_user",
                password_hash="x",
                status="approved",
                role="user",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=OTHER_LICENCE,
                user_id=OTHER_OWNER,
                provider="mairui",
                tier="diamond",
                status="active",
                ciphertext=b"cipher-other",
                seal_key_version=1,
                licence_hmac=b"other-hmac",
                last_verified_at=NOW - dt.timedelta(days=2),
                expires_on=None,
            )
        )
        conn.execute(insert(watchlist_items).values(user_id=OTHER_OWNER, security_code=CODES[1]))
        skipped_ids = [
            seed_wl_row(
                conn,
                user_id=OTHER_OWNER,
                licence_id=OTHER_LICENCE,
                code=CODES[1],
                created_at=NOW - dt.timedelta(minutes=30),
                tag="WL20-OTHER",
            ),
            seed_wl_row(
                conn,
                user_id=OWNER,
                licence_id=LICENCE,
                code=CODES[0],
                created_at=NOW - dt.timedelta(minutes=25),
                tag="WL20-STALE",
                receipt_id=grant.receipt_id,
                receipt_digest="stale-digest",
            ),
            seed_wl_row(
                conn,
                user_id=OWNER,
                licence_id=LICENCE,
                code=CODES[0],
                created_at=NOW - dt.timedelta(days=1),
                tag="WL20-YDAY",
                receipt_id=grant.receipt_id,
                receipt_digest=grant.digest,
            ),
            seed_wl_row(
                conn,
                user_id=OWNER,
                licence_id=LICENCE,
                code=CODES[0],
                created_at=NOW - dt.timedelta(minutes=20),
                tag="WL20-CRAFTED",
                receipt_id=grant.receipt_id,
                receipt_digest=grant.digest,
                extra_stats={"recovery": {"tag": "d1-1130"}},
            ),
        ]
        before = snapshot_rows(conn, skipped_ids)

    assert add(w) == 201
    assert isolated_tick(w, owners=()) == 0 and w.calls == []
    with w.engine.connect() as conn:
        assert (
            history.select_authorized(
                conn,
                NOW,
                stop=w.root / "STOP",
                halt=w.root / "listed-halt",
                paused=lambda: False,
                owners=(),
            )
            is None
        )
        with pytest.raises(ValueError, match="timezone"):
            history.select_authorized(conn, NOW.replace(tzinfo=None))

    saved_term = w.term.read_text(encoding="utf-8")
    w.term.unlink()
    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    w.term.write_text(saved_term, encoding="utf-8")

    saved_receipt = w.receipt.read_text(encoding="utf-8")
    w.receipt.write_text("{}", encoding="utf-8")
    assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
    w.receipt.write_text(saved_receipt, encoding="utf-8")

    assert history.tick(w.engine, transport=None, paused_check=lambda: False) == 0
    assert (
        history.tick(
            w.engine,
            transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
            paused_check=None,
        )
        == 0
    )
    with monkeypatch.context() as mp:
        mp.setattr(history, "batch_budget", lambda _k: fetcher.DailyBarsBudget(kind="unset"))
        assert isolated_tick(w, owners=(OWNER,)) == 0 and w.calls == []
        with w.engine.connect() as conn:
            assert (
                history.select_authorized(
                    conn,
                    NOW,
                    stop=w.root / "STOP",
                    halt=w.root / "listed-halt",
                    paused=lambda: False,
                    owners=(OWNER,),
                )
                is None
            )

    bad_stop = Mock(spec=Path)
    bad_stop.exists.side_effect = OSError("io")
    assert (
        history.tick(
            w.engine,
            transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
            clock=lambda: w.stamp,
            stop=bad_stop,
            halt=w.root / "listed-halt",
            paused_check=lambda: False,
            scan_watchlist=True,
            owners=(OWNER,),
        )
        == 0
    )

    assert (
        isolated_tick(
            w,
            owners=(OWNER,),
            grant_reader=lambda u: grant if u == OWNER else None,
        )
        == 1
    )
    assert w.calls == [(DAYS[-8], DAYS[-1])]
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, skipped_ids) == before


def test_generic_consumer_tick_policy_unchanged(wl_service):  # noqa: F811
    """Control: generic daily_bars_consumer.tick keeps its existing system-level policy."""
    w = wl_service
    with w.engine.begin() as conn:
        expired_id = seed_outbox_row(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            trade_date=DAYS[0],
            created_at=NOW - dt.timedelta(days=5),
            idempotency_key=f"{OWNER}:{DAYS[0]}:1:backfill:0:universe=listed_sh_sz",
        )
    assert (
        consumer.tick(
            w.engine,
            clock=lambda: w.stamp,
            stop=w.root / "STOP",
            halt=w.root / "listed-halt",
            paused_check=lambda: False,
            scan_watchlist=False,
            yield_history=True,
            transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
        )
        == 1
    )
    assert w.calls == []
    with w.engine.connect() as conn:
        row = conn.execute(
            select(outbox.c.status, outbox.c.error_code).where(outbox.c.id == expired_id)
        ).one()
        assert row == ("failed", "daily_bars_batch_expired")
