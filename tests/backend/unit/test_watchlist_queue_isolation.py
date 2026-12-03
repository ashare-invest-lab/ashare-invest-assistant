"""Natural-entry and direct watchlist queue isolation on an isolated PG and Redis."""

import datetime as dt
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits as limits
from app.db.tables.licences import user_data_licences
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists, runtime, verify_licence
from app.ingest import watchlist_history as history
from app.ingest.state import Priority
from app.workers import ingest as worker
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
from tests.backend.unit.test_watchlist_history import service as wl_service  # noqa: F401

OTHER_OWNER = uuid.UUID("00000000-0000-4000-8000-000000000099")
OTHER_LICENCE = uuid.UUID("00000000-0000-4000-8000-000000000098")


def seed_outbox_row(
    conn, *, user_id: uuid.UUID, licence_id: uuid.UUID, trade_date: dt.date,
    created_at: dt.datetime, idempotency_key: str, status: str = "pending",
    batch_kind: str = "backfill", window_trading_days: int | None = 1,
    attempted_at: dt.datetime | None = None, finished_at: dt.datetime | None = None,
    error_code: str | None = None, receipt_id: uuid.UUID = RID,
    receipt_digest: str = "legacy-digest", stats: dict | None = None,
) -> uuid.UUID:
    run_status = "ok" if status == "done" else ("running" if status == "pending" else status)
    run_id = conn.scalar(
        insert(pipeline_runs)
        .values(
            kind="daily_batch", step="daily_bars.fetch", run_date=trade_date, status=run_status,
            stats=stats or {"user_id": str(user_id), "universe": "listed_sh_sz"},
        )
        .returning(pipeline_runs.c.id)
    )
    return conn.scalar(
        insert(outbox)
        .values(
            kind=fetcher.KIND, user_id=user_id, trade_date=trade_date, batch_kind=batch_kind,
            window_trading_days=window_trading_days, batch_seq=0, idempotency_key=idempotency_key,
            source_licence_id=licence_id, receipt_id=receipt_id, receipt_digest=receipt_digest,
            pipeline_run_id=run_id, status=status, created_at=created_at,
            attempted_at=attempted_at, finished_at=finished_at, error_code=error_code,
        )
        .returning(outbox.c.id)
    )


def seed_wl_row(
    conn, *, user_id: uuid.UUID, licence_id: uuid.UUID, code: str, created_at: dt.datetime,
    tag: str, receipt_id: uuid.UUID = RID, receipt_digest: str = "legacy-digest",
    extra_stats: dict | None = None,
) -> uuid.UUID:
    key = (
        f"{user_id}:{DAYS[-1]}:8:backfill:0:codes={code}:universe=multiday_history:"
        f"d={created_at:%Y%m%d}:watchlist:md=s:d:{DAYS[-8]}:limit=20:call_cap={tag}"
    )
    stats = {
        "user_id": str(user_id), "universe": "multiday_history", "codes_filter": [code],
        "multiday": f"s:d:{DAYS[-8]}", "call_cap": {"tag": tag, "max_calls": 20},
        **(extra_stats or {}),
    }
    return seed_outbox_row(
        conn, user_id=user_id, licence_id=licence_id, trade_date=DAYS[-1], created_at=created_at,
        idempotency_key=key, window_trading_days=8, receipt_id=receipt_id,
        receipt_digest=receipt_digest, stats=stats,
    )


def snapshot_rows(conn, row_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple]:
    cols = [*outbox.c, *(c.label(f"pr_{c.name}") for c in pipeline_runs.c)]
    rows = conn.execute(
        select(*cols).join_from(outbox, pipeline_runs).where(outbox.c.id.in_(row_ids))
    ).mappings().all()
    return {r["id"]: tuple(r.values()) for r in rows}


def quota_usage(conn) -> tuple[int, int]:
    row = conn.execute(
        select(
            func.coalesce(func.sum(limits.c.http_attempts), 0),
            func.coalesce(func.sum(limits.c.quota_units), 0),
        ).where(limits.c.scope == f"licence:{LICENCE}")
    ).one()
    return int(row[0]), int(row[1])


def seed_eleven_legacy(conn, grant, *, overlap: bool) -> list[uuid.UUID]:
    legacy_ids = [
        seed_outbox_row(
            conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[i],
            created_at=NOW - dt.timedelta(days=10 - i),
            idempotency_key=f"{OWNER}:{DAYS[i]}:1:backfill:0:universe=listed_sh_sz",
            stats={"user_id": str(OWNER), "universe": "listed_sh_sz", "window_trading_days": 1},
        )
        for i in range(9)
    ]
    code = CODES[0] if overlap else CODES[1]
    legacy_ids.append(
        seed_outbox_row(
            conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[-1],
            created_at=NOW - dt.timedelta(hours=1),
            idempotency_key=f"{OWNER}:{DAYS[-1]}:1:backfill:0:codes={code}",
            receipt_id=grant.receipt_id, receipt_digest=grant.digest,
            stats={"user_id": str(OWNER), "codes_filter": [code], "window_trading_days": 1},
        )
    )
    legacy_ids.append(
        seed_outbox_row(
            conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[-2],
            created_at=NOW - dt.timedelta(days=2),
            idempotency_key=f"{OWNER}:{DAYS[-2]}:1:backfill:0:legacy-resume", status="done",
            attempted_at=NOW - dt.timedelta(days=2), finished_at=NOW - dt.timedelta(days=2),
            error_code=consumer.RESUME_PENDING,
            stats={
                "user_id": str(OWNER), "universe": "listed_sh_sz",
                "plan": [[CODES[1], DAYS[-2].isoformat(), DAYS[-2].isoformat()]],
                "reserved": 1, "settled": 1,
            },
        )
    )
    return legacy_ids


def wire_heartbeat(w, monkeypatch, *, isolated: bool):
    """Bind worker.write_heartbeat to isolated clock/stop/halt and record sends by intent ID."""
    settings = SimpleNamespace(
        redis_url="redis://127.0.0.1:6379/0", health_check_timeout_s=1,
        ingest_heartbeat_key="synthetic:hb", ingest_paused_key=w.key,
        daily_bars_source="mairui", watchlist_daily_queue_isolation=isolated,
        realtime_quotes_source="off",
        business=SimpleNamespace(ingest=SimpleNamespace(heartbeat=SimpleNamespace(ttl_s=30))),
    )
    sent: list[tuple[uuid.UUID, tuple[dt.date, dt.date]]] = []
    real_process, real_tick = consumer.process, consumer.tick
    real_wl_tick, real_wake = history.tick, consumer.wake_delayed

    def traced_process(engine, item_id, *args, **kwargs):
        n0 = len(w.calls)
        res = real_process(engine, item_id, *args, **kwargs)
        sent.extend((item_id, call) for call in w.calls[n0:])
        return res

    monkeypatch.setattr(w.client, "close", lambda: None)
    monkeypatch.setattr(worker.redis.Redis, "from_url", lambda *a, **kw: w.client)
    monkeypatch.setattr(worker, "tick_realtime_quotes", Mock())
    monkeypatch.setattr(daily_lists, "tick", Mock())
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "")
    monkeypatch.setattr(verify_licence, "tick", Mock())
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(consumer, "process", traced_process)
    iso = {"clock": lambda: w.stamp, "stop": w.root / "STOP", "halt": w.root / "listed-halt"}
    monkeypatch.setattr(consumer, "tick", lambda *a, **kw: real_tick(*a, **iso, **kw))
    monkeypatch.setattr(history, "tick", lambda *a, **kw: real_wl_tick(*a, **iso, **kw))
    monkeypatch.setattr(consumer, "wake_delayed", lambda *a, **kw: real_wake(*a, **iso, **kw))
    return settings, sent


@pytest.mark.parametrize("overlap", [True, False])
def test_heartbeat_isolated_same_and_diff_code_completes_20_days(
    wl_service, monkeypatch, overlap  # noqa: F811
):
    assert Settings(_env_file=None).watchlist_daily_queue_isolation is False
    w = wl_service
    grant = fetcher.read_daily_bars_grant(now=NOW, user_id=OWNER)
    settings, sent = wire_heartbeat(w, monkeypatch, isolated=True)
    with w.engine.begin() as conn:
        legacy_ids = seed_eleven_legacy(conn, grant, overlap=overlap)
        before = snapshot_rows(conn, legacy_ids)

    assert add(w) == 201
    for expected in (1, 2, 3, 3):
        worker.write_heartbeat(settings, maintenance=True)
        assert len(w.calls) == expected

    assert [r["t"] for r in bars(w)] == [d.isoformat() for d in DAYS]
    assert len(sent) == 3 and all(iid not in legacy_ids for iid, _ in sent)
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, legacy_ids) == before
        wl_ids = set(
            conn.scalars(
                select(outbox.c.id).where(
                    outbox.c.idempotency_key.contains(":watchlist:md=", autoescape=True)
                )
            )
        )
        assert {iid for iid, _ in sent} == wl_ids
        non_wl = conn.scalar(
            select(func.count())
            .select_from(outbox)
            .where(~outbox.c.idempotency_key.contains(":watchlist:md=", autoescape=True))
        )
        assert non_wl == 11 and quota_usage(conn) == (3, 3)


@pytest.mark.parametrize("overlap", [True, False])
def test_heartbeat_isolated_routine_first_and_unknown_history_protected(
    wl_service, monkeypatch, overlap  # noqa: F811
):
    w = wl_service
    grant = fetcher.read_daily_bars_grant(now=NOW, user_id=OWNER)
    settings, sent = wire_heartbeat(w, monkeypatch, isolated=True)
    assert add(w) == 201
    with w.engine.begin() as conn:
        legacy_ids = seed_eleven_legacy(conn, grant, overlap=overlap)
        legacy_ids.append(
            seed_outbox_row(
                conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[-2],
                created_at=NOW - dt.timedelta(days=2), idempotency_key="old-unknown-history",
                status="done", attempted_at=NOW - dt.timedelta(days=2),
                finished_at=NOW - dt.timedelta(days=2),
                stats={"user_id": str(OWNER), "reserved": 1},
            )
        )
        routine_id = seed_outbox_row(
            conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[-1],
            created_at=NOW - dt.timedelta(minutes=5),
            idempotency_key=f"{OWNER}:{DAYS[-1]}:None:daily:0", batch_kind="daily",
            window_trading_days=None, receipt_id=grant.receipt_id, receipt_digest=grant.digest,
            stats={"user_id": str(OWNER)},
        )
        before = snapshot_rows(conn, legacy_ids)

    worker.write_heartbeat(settings, maintenance=True)
    assert [iid for iid, _ in sent] == [routine_id]
    with w.engine.connect() as conn:
        assert conn.scalar(select(outbox.c.status).where(outbox.c.id == routine_id)) == "done"

    for expected in (2, 3, 4, 4):
        worker.write_heartbeat(settings, maintenance=True)
        assert len(w.calls) == expected

    assert len(bars(w)) == 19 and all(r["t"] != DAYS[-2].isoformat() for r in bars(w))
    assert all(iid not in legacy_ids for iid, _ in sent)
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, legacy_ids) == before and quota_usage(conn) == (4, 4)


def test_heartbeat_isolated_fm1119_and_applicable_latches_zero_send(
    wl_service, monkeypatch  # noqa: F811
):
    w = wl_service
    grant = fetcher.read_daily_bars_grant(now=NOW, user_id=OWNER)
    settings, sent = wire_heartbeat(w, monkeypatch, isolated=True)
    assert add(w) == 201
    with w.engine.begin() as conn:
        legacy_ids = seed_eleven_legacy(conn, grant, overlap=True)
        assert history.scan(
            conn, w.stamp, grant_reader=None, stop=w.root / "STOP",
            halt=w.root / "listed-halt", paused=lambda: False,
        ) == 1
        wl_id = conn.scalar(
            select(outbox.c.id).where(
                outbox.c.idempotency_key.contains(":watchlist:md=", autoescape=True)
            )
        )
        fm_id = seed_outbox_row(
            conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[0],
            created_at=NOW - dt.timedelta(days=1),
            idempotency_key=f"{OWNER}:{DAYS[0]}:1:backfill:0:fm1119-uncertain",
            status="running", attempted_at=NOW - dt.timedelta(days=1),
            stats={"user_id": str(OWNER), "universe": "listed_sh_sz", "reserved": 122, "settled": 0},
        )
        non_routine_daily = seed_outbox_row(
            conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[-1],
            created_at=NOW - dt.timedelta(minutes=10), batch_kind="daily",
            idempotency_key=f"{OWNER}:{DAYS[-1]}:1:daily:0:codes={CODES[1]}",
            stats={"user_id": str(OWNER), "codes_filter": [CODES[1]]},
        )
        legacy_ids.append(non_routine_daily)
        tracked = [*legacy_ids, wl_id, fm_id]
        before, before_usage = snapshot_rows(conn, tracked), quota_usage(conn)

    worker.write_heartbeat(settings, maintenance=True)
    assert sent == [] and not (w.root / "listed-halt").exists()
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, tracked) == before and quota_usage(conn) == before_usage

    with w.engine.begin() as conn:
        conn.execute(
            update(outbox).where(outbox.c.id == fm_id).values(
                status="halted", error_code="daily_bars_upstream_halted"
            )
        )
        before_halted = snapshot_rows(conn, tracked)
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, tracked) == before_halted and quota_usage(conn) == before_usage

    with w.engine.begin() as conn:
        conn.execute(
            update(outbox).where(outbox.c.id == fm_id).values(
                status="done", error_code=None, finished_at=NOW
            )
        )
        fm_run = select(outbox.c.pipeline_run_id).where(outbox.c.id == fm_id).scalar_subquery()
        conn.execute(
            update(pipeline_runs).where(pipeline_runs.c.id == fm_run).values(
                status="ok",
                stats={
                    "user_id": str(OWNER), "universe": "listed_sh_sz",
                    "plan": [[CODES[1], DAYS[0].isoformat(), DAYS[0].isoformat()]],
                    "reserved": 1, "settled": 1,
                },
            )
        )
        before_clear = snapshot_rows(conn, [*legacy_ids, wl_id])

    for path, content in (
        (w.root / "STOP", "stop"),
        (w.root / "listed-halt", "limit_103_or_429"),
        (w.root / fetcher.ROUTINE_HALT.name, "routine_halt"),
    ):
        path.write_text(content, encoding="utf-8")
        worker.write_heartbeat(settings, maintenance=True)
        assert sent == [] and path.read_text(encoding="utf-8") == content
        path.unlink()

    shared_halt = w.root / "shared-halt"
    shared_halt.write_text("shared", encoding="utf-8")
    monkeypatch.setattr(daily_lists, "HALT", shared_halt)
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    shared_halt.unlink()

    w.client.set(w.key, "1")
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    w.client.delete(w.key)

    core = runtime.get_ingest_core()
    core.scheduler.submit(LICENCE, Priority.P0, object())
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    core.scheduler.drop_licence(LICENCE)

    saved_stamp = w.stamp
    w.stamp = NOW.replace(hour=22, minute=45)
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    w.stamp = NOW.replace(hour=17, minute=15)
    worker.write_heartbeat(settings, maintenance=False)
    assert sent == []
    w.stamp = saved_stamp

    saved_term = w.term.read_text(encoding="utf-8")
    w.term.unlink()
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    w.term.write_text(saved_term, encoding="utf-8")

    saved_receipt = w.receipt.read_text(encoding="utf-8")
    w.receipt.write_text("{}", encoding="utf-8")
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    w.receipt.write_text(saved_receipt, encoding="utf-8")

    with w.engine.connect() as conn:
        assert snapshot_rows(conn, [*legacy_ids, wl_id]) == before_clear
        assert quota_usage(conn) == before_usage

    worker.write_heartbeat(settings, maintenance=True)
    assert [iid for iid, _ in sent] == [wl_id]


def test_heartbeat_default_false_preserves_generic_policy(wl_service, monkeypatch):  # noqa: F811
    """Control: watchlist_daily_queue_isolation=False keeps original generic heartbeat policy."""
    w = wl_service
    settings, sent = wire_heartbeat(w, monkeypatch, isolated=False)
    assert add(w) == 201
    with w.engine.begin() as conn:
        expired_id = seed_outbox_row(
            conn, user_id=OWNER, licence_id=LICENCE, trade_date=DAYS[0],
            created_at=NOW - dt.timedelta(days=5),
            idempotency_key=f"{OWNER}:{DAYS[0]}:1:backfill:0:universe=listed_sh_sz",
        )
        stop, halt = w.root / "STOP", w.root / "listed-halt"
        assert history.scan(conn, NOW, grant_reader=None, stop=stop, halt=halt, paused=lambda: False) == 1
    # A second member with no intent yet: a scan on the generic path would add one for it.
    assert w.api.post("/watchlist", json={"security_code": CODES[1]}).status_code == 201
    worker.write_heartbeat(settings, maintenance=True)
    worker.write_heartbeat(settings, maintenance=True)
    assert sent == []
    with w.engine.connect() as conn:
        row = conn.execute(
            select(outbox.c.status, outbox.c.error_code).where(outbox.c.id == expired_id)
        ).one()
        assert row == ("failed", "daily_bars_batch_expired")
        # No intent was created for the new member, and the existing one was not consumed.
        assert sorted(conn.scalars(select(outbox.c.status))) == ["failed", "pending"]


def test_direct_authorized_set_isolation_and_fail_closed_edges(
    wl_service, monkeypatch  # noqa: F811
):
    w = wl_service
    grant = fetcher.read_daily_bars_grant(now=NOW, user_id=OWNER)
    with w.engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=OTHER_OWNER, username="other_user", password_hash="x",
                status="approved", role="user",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=OTHER_LICENCE, user_id=OTHER_OWNER, provider="mairui", tier="diamond",
                status="active", ciphertext=b"cipher-other", seal_key_version=1,
                licence_hmac=b"other-hmac", last_verified_at=NOW - dt.timedelta(days=2),
            )
        )
        conn.execute(insert(watchlist_items).values(user_id=OTHER_OWNER, security_code=CODES[1]))
        skipped = [
            seed_wl_row(
                conn, user_id=OTHER_OWNER, licence_id=OTHER_LICENCE, code=CODES[1],
                created_at=NOW - dt.timedelta(minutes=30), tag="WL20-OTHER",
            ),
            seed_wl_row(
                conn, user_id=OWNER, licence_id=LICENCE, code=CODES[0],
                created_at=NOW - dt.timedelta(minutes=25), tag="WL20-STALE",
                receipt_id=grant.receipt_id, receipt_digest="stale-digest",
            ),
            seed_wl_row(
                conn, user_id=OWNER, licence_id=LICENCE, code=CODES[0],
                created_at=NOW - dt.timedelta(days=1), tag="WL20-YDAY",
                receipt_id=grant.receipt_id, receipt_digest=grant.digest,
            ),
            seed_wl_row(
                conn, user_id=OWNER, licence_id=LICENCE, code=CODES[0],
                created_at=NOW - dt.timedelta(minutes=20), tag="WL20-CRAFTED",
                receipt_id=grant.receipt_id, receipt_digest=grant.digest,
                extra_stats={"recovery": {"tag": "d1-1130"}},
            ),
        ]
        before = snapshot_rows(conn, skipped)

    assert add(w) == 201
    t = fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: "")
    kw = {"clock": lambda: w.stamp, "stop": w.root / "STOP", "halt": w.root / "listed-halt"}
    assert history.tick(
        w.engine, transport=t, paused_check=lambda: False, scan_watchlist=True, owners=(), **kw
    ) == 0
    assert history.tick(w.engine, transport=None, paused_check=lambda: False) == 0
    assert history.tick(w.engine, transport=t, paused_check=None) == 0
    with w.engine.connect() as conn:
        assert history.select_authorized(
            conn, NOW, stop=w.root / "STOP", halt=w.root / "listed-halt",
            paused=lambda: False, owners=(),
        ) is None
        with pytest.raises(ValueError, match="timezone"):
            history.select_authorized(conn, NOW.replace(tzinfo=None))
    with monkeypatch.context() as mp:
        mp.setattr(history, "batch_budget", lambda _k: fetcher.DailyBarsBudget(kind="unset"))
        assert history.tick(
            w.engine, transport=t, paused_check=lambda: False, owners=(OWNER,), **kw
        ) == 0
        with w.engine.connect() as conn:
            assert history.select_authorized(
                conn, NOW, stop=w.root / "STOP", halt=w.root / "listed-halt",
                paused=lambda: False, owners=(OWNER,),
            ) is None
    bad_stop = Mock(spec=Path)
    bad_stop.exists.side_effect = OSError("io")
    assert history.tick(
        w.engine, transport=t, clock=lambda: w.stamp, stop=bad_stop, halt=w.root / "listed-halt",
        paused_check=lambda: False, scan_watchlist=True, owners=(OWNER,),
    ) == 0
    assert history.tick(
        w.engine, transport=t, grant_reader=lambda u: grant if u == OWNER else None,
        paused_check=lambda: False, scan_watchlist=True, owners=(OWNER,), **kw
    ) == 1
    assert w.calls == [(DAYS[-8], DAYS[-1])]
    with w.engine.connect() as conn:
        assert snapshot_rows(conn, skipped) == before
