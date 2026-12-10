"""Day-close snapshots go through the owned scheduler and an isolated database."""

import datetime as dt
import logging
import uuid
from decimal import Decimal
from unittest.mock import Mock

import pytest
from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig, RealtimeIntervals
from app.db.tables.licences import mairui_egress_limits
from app.db.tables.market import quotes_snapshot
from app.db.tables.ops import ingest_request_log
from app.ingest import egress
from app.ingest import egress_limiter as pacing
from app.ingest.core import IngestCore
from app.ingest.daily_lists import DailyHaltError
from app.ingest.egress import IncompleteResponseError, answered_status
from app.marketdata import realtime_close as bulk
from app.marketdata import realtime_collect as rt
from app.marketdata import realtime_publish as publisher
from app.workers import jobs
from sqlalchemy import select, text

from tests.backend.unit.test_daily_bars_gapfill import CODES, LICENCE, NOW, OWNER, world  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CLOSE = NOW.replace(hour=15, minute=5)
QUOTE = {
    "dm": CODES[0],
    "t": CLOSE.replace(minute=1).isoformat(),
    "p": 10,
    "pc": 2,
    "v": 7,
    "cje": 7000,
    "h": 11,
    "l": 9,
}


def allow_bulk(engine, licence=LICENCE):
    previous = CLOSE - dt.timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(
            ingest_request_log.insert().values(
                licence_id=licence,
                endpoint_key=bulk.SOURCE_KEY,
                priority="P0",
                requested_at=previous,
                finished_at=previous,
                status="done",
                http_status=200,
                requester="market.close",
            )
        )


def test_only_same_session_unique_quotes_with_verified_size():
    rows, counts = bulk.validated_rows(
        CODES,
        [
            QUOTE,
            dict(QUOTE, dm=CODES[1], v=700),
            dict(QUOTE, dm=CODES[2], t=(CLOSE - dt.timedelta(days=1)).isoformat()),
            dict(QUOTE, dm=CODES[3]),
            dict(QUOTE, dm=CODES[3]),
            dict(QUOTE, dm=CODES[4], t=(CLOSE + dt.timedelta(seconds=1)).isoformat()),
        ],
        LICENCE,
        CLOSE,
    )
    assert counts["outside_window"] == 2
    assert counts["duplicate"] == 1
    assert len(rows) == 2 and all(row["volume"] == Decimal(700) for row in rows)
    assert all(row["is_suspended"] is None and row["limit_up"] is None for row in rows)


def test_owned_close_persisted_once(world, monkeypatch, tmp_path):  # noqa: F811
    allow_bulk(world.engine)
    settings = Settings(realtime_quotes_source="mairui")
    stop = tmp_path / "STOP"
    monkeypatch.setattr(rt, "STOP", stop)
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    calls = []

    def send(path, secret):
        calls.append(path)
        return 200, [QUOTE, dict(QUOTE, dm=CODES[1], p=0)]

    def take(now=CLOSE):
        return bulk.request_market(settings, world.engine, OWNER, clock=lambda: now, upstream=send)

    assert not take(CLOSE - dt.timedelta(seconds=1))
    stop.touch()
    assert not take()
    stop.unlink()
    done = take()
    assert done["written"] == done["invalid_price"] == 1
    assert not take(CLOSE + dt.timedelta(minutes=2))
    assert calls == [bulk.ENDPOINT]
    with world.engine.connect() as conn:
        row = conn.execute(select(quotes_snapshot)).one()
        assert row.source_licence_id == LICENCE
        assert row.ts == CLOSE.replace(minute=1) and row.fetched_at == CLOSE
        assert row.price == 10 and row.volume == 700 and row.amount == 7000
        assert row.payload["endpoint"] == bulk.SOURCE_KEY
        result = conn.execute(
            select(ingest_request_log).where(ingest_request_log.c.requested_at == CLOSE)
        ).one()
        assert result.status == "done" and result.http_status == 200


@pytest.mark.parametrize("outcome", ["committed", "empty", "rollback", "redis_error"])
def test_close_refresh_requires_committed_receipt(world, monkeypatch, tmp_path, outcome, repo_root):  # noqa: F811
    allow_bulk(world.engine)
    settings = Settings.model_construct(
        realtime_quotes_source="mairui", redis_url="redis://synthetic",
        business=BusinessConfig.model_validate(load_yaml_dir(repo_root / "config")),
    )
    redis_client = Mock()
    monkeypatch.setattr(jobs, "_redis", lambda _: redis_client)
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setattr(bulk, "verification_is_offline", lambda: False)
    monkeypatch.setattr(rt, "_owned_codes", lambda *_: [CODES[0]])
    monkeypatch.setattr(rt, "_fetch_with_egress", lambda *_a, **_k: (
        200, [dict(QUOTE, p=0) if outcome == "empty" else QUOTE],
    ))

    if outcome == "rollback":
        write = rt._write_rows

        def abort_write(*args, **kwargs):
            write(*args, **kwargs)
            raise RuntimeError("synthetic rollback")

        monkeypatch.setattr(rt, "_write_rows", abort_write)

    events = []

    def capture(_redis, owner, event, data, stamp, token):
        assert owner == OWNER
        with world.engine.connect() as conn:
            row = conn.execute(select(quotes_snapshot)).one()
            receipt = conn.execute(
                select(ingest_request_log).where(ingest_request_log.c.id == row.batch_id)
            ).one()
        assert (receipt.requester, receipt.status, receipt.http_status) == ("market.close", "done", 200)
        events.append((event, data, stamp, token))
        if event == "data_status" and outcome == "redis_error":
            raise RuntimeError("synthetic publisher failure")
        return "created"

    monkeypatch.setattr(publisher, "publish", capture)

    def take():
        return bulk.request_market(
            settings, world.engine, OWNER, clock=lambda: CLOSE,
            secret_loader=lambda *_: pytest.fail("fixture must never load credentials"),
        )

    if outcome == "rollback":
        with pytest.raises(RuntimeError, match="synthetic rollback"):
            take()
    else:
        assert take()["written"] == int(outcome != "empty")
    assert not take()
    with world.engine.connect() as conn:
        batch = conn.scalar(select(quotes_snapshot.c.batch_id))
    if outcome in {"empty", "rollback"}:
        assert batch is None and events == []
    else:
        assert batch is not None
        assert [event[0] for event in events] == ["quote", "data_status"]
        assert events[1][1:] == (
            {"dataset": "quotes", "data_status": "stale", "data_as_of": QUOTE["t"]},
            CLOSE, f"close-observation:{batch}",
        )


@pytest.fixture
def second_bulk_owner(world):  # noqa: F811
    import uuid

    from app.db.tables.licences import user_data_licences
    from app.db.tables.users import users

    other = uuid.uuid4()
    licence = uuid.uuid4()
    with world.engine.begin() as conn:
        conn.execute(
            users.insert().values(
                id=other,
                username="synthetic_other",
                role="user",
                status="approved",
                password_hash="unused",
            )
        )
        conn.execute(
            user_data_licences.insert().values(
                id=licence,
                user_id=other,
                status="active",
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=licence.bytes,
            )
        )
    allow_bulk(world.engine, licence)
    return other


@pytest.mark.parametrize("price", [10, 0])
def test_close_is_consumed_across_authorized_owners(
    world, monkeypatch, tmp_path, price, second_bulk_owner  # noqa: F811
):
    allow_bulk(world.engine)
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    sent = []

    def send(path, _secret):
        sent.append(path)
        return 200, [dict(QUOTE, p=price)]

    settings = Settings(realtime_quotes_source="mairui")
    first = bulk.request_market(settings, world.engine, OWNER, clock=lambda: CLOSE, upstream=send)
    assert first["responses"] == 1
    later = CLOSE + dt.timedelta(seconds=61)
    assert not bulk.request_market(
        settings, world.engine, second_bulk_owner, clock=lambda: later, upstream=send
    )
    assert sent == [bulk.ENDPOINT]
    with world.engine.connect() as conn:
        owners = conn.scalars(select(quotes_snapshot.c.source_licence_id)).all()
        assert owners == ([LICENCE] if price else [])


@pytest.mark.parametrize(
    ("failure", "http_status"), [(TimeoutError, None), (IncompleteResponseError, 200)]
)
def test_unconfirmed_attempt_is_not_reissued(
    world, monkeypatch, tmp_path, failure, http_status  # noqa: F811
):
    allow_bulk(world.engine)
    settings = Settings(realtime_quotes_source="mairui")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")

    attempts = []

    def uncertain(*_):
        attempts.append(1)
        raise failure()

    def take(at):
        return bulk.request_market(
            settings, world.engine, OWNER, clock=lambda: at, upstream=uncertain
        )

    with pytest.raises(failure):
        take(CLOSE)
    assert not take(CLOSE + dt.timedelta(minutes=2))
    assert attempts == [1]
    with world.engine.connect() as conn:
        receipt = conn.execute(
            select(ingest_request_log).where(ingest_request_log.c.requested_at == CLOSE)
        ).one()
        assert receipt.status == "failed" and receipt.http_status == http_status
        assert not conn.scalar(select(quotes_snapshot.c.code))


def test_bulk_insert_with_generic_prepared_plan(world):  # noqa: F811
    import uuid

    rows, _ = bulk.validated_rows(CODES, [QUOTE], LICENCE, CLOSE)
    with world.engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL plan_cache_mode=force_generic_plan")
        for i in range(16):
            r = dict(rows[0], ts=CLOSE + dt.timedelta(seconds=i))
            assert rt._write_rows(conn, [r], uuid.uuid4()) == 1
        assert rt._write_rows(conn, [r], uuid.uuid4()) == 0


@pytest.mark.parametrize(
    ("failure", "expected_status", "expected_code"),
    [
        (IncompleteResponseError, 200, "incomplete_response"),
        (TimeoutError, None, "bulk_unconfirmed"),
    ],
)
def test_intraday_bulk_failure_through_the_close(
    world, monkeypatch, tmp_path, failure, expected_status, expected_code  # noqa: F811
):
    allow_bulk(world.engine)
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    settings = Settings(realtime_quotes_source="mairui")
    morning = NOW.replace(hour=10, minute=0, second=0, microsecond=0)
    sent = []

    def tick(at):
        def reply(path, _secret):
            if path == bulk.ENDPOINT:
                sent.append(at)
                if len(sent) == 1:
                    raise failure()
            return 200, [dict(QUOTE, t=at.isoformat())]

        return rt.realtime_quotes_task(
            settings, engine=world.engine, clock=lambda: at, upstream=reply
        )

    with pytest.raises(failure):
        tick(morning)
    with world.engine.connect() as conn:
        log = ingest_request_log.c
        assert conn.execute(
            select(log.status, log.http_status, log.mairui_code).where(
                log.requester == "market.intraday", log.requested_at == morning
            )
        ).one() == ("failed", expected_status, expected_code)
        assert not conn.scalar(select(quotes_snapshot.c.code).where(
            quotes_snapshot.c.payload["endpoint"].astext == bulk.SOURCE_KEY
        ))

    # Plan QUOTES-FAIL-RULE-1210, section 7 table row 1: neither failure ends the day. The
    # slot that failed is not reused; the next slot goes out and so does the close.
    next_slot = morning + dt.timedelta(seconds=60)
    for clock in (morning, morning + dt.timedelta(seconds=59), next_slot, CLOSE, CLOSE):
        tick(clock)
    assert sent == [morning, next_slot, CLOSE]


def test_incomplete_intraday_allowance_stays_with_original_licence(
    world, monkeypatch, tmp_path, second_bulk_owner  # noqa: F811
):
    allow_bulk(world.engine)
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    settings = Settings(realtime_quotes_source="mairui")
    morning = NOW.replace(hour=10, minute=0)

    def incomplete(*_):
        raise IncompleteResponseError()

    with pytest.raises(IncompleteResponseError):
        bulk.request_market(
            settings, world.engine, OWNER, clock=lambda: morning, upstream=incomplete
        )
    for at in (morning + dt.timedelta(minutes=2), CLOSE):
        assert not bulk.request_market(
            settings, world.engine, second_bulk_owner, clock=lambda at=at: at,
            upstream=lambda *_: pytest.fail("an incomplete observation belongs to its licence"),
        )


def test_normal_scheduler_keeps_personal_first_and_requires_endpoint_access(
    world, monkeypatch, tmp_path  # noqa: F811
):
    settings = Settings(realtime_quotes_source="mairui")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    seen = []
    morning = NOW.replace(hour=10, minute=0)

    def run(now):
        def reply(path, secret):
            bulk_request = path == bulk.ENDPOINT
            seen.append("bulk" if bulk_request else "personal")
            return 200, [dict(QUOTE, t=morning.isoformat() if now < CLOSE else QUOTE["t"])]

        return rt.realtime_quotes_task(
            settings, engine=world.engine, clock=lambda: now, upstream=reply
        )

    run(morning)
    assert seen == ["personal"]
    allow_bulk(world.engine)
    for delay in (0, 59, 60, 61):
        run(morning + dt.timedelta(seconds=delay))
    assert seen == [
        "personal",
        "personal",
        "bulk",
        "personal",
        "personal",
        "bulk",
        "personal",
    ]
    with world.engine.connect() as conn:
        rows = conn.execute(select(quotes_snapshot).where(quotes_snapshot.c.ts == morning)).all()
        assert (
            len({row.batch_id for row in rows if row.payload.get("endpoint") == bulk.SOURCE_KEY})
            == 2
        )
    for when in [
        NOW.replace(hour=12),
        CLOSE.replace(hour=14, minute=58),
        CLOSE,
        CLOSE,
        NOW,
    ]:
        run(when)
    assert seen[-1] == "bulk" and seen.count("bulk") == 3


def test_pre_send_busy_can_yield_and_retry_but_response_error_cannot(world, monkeypatch, tmp_path):  # noqa: F811
    settings = Settings(realtime_quotes_source="mairui")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    allow_bulk(world.engine)
    sends = []

    def guarded(*_, **kwargs):
        kwargs["before_send"]()
        if not sends:
            sends.append("busy")
            raise rt.RealtimeCollectionStoppedError("egress_lease_unavailable")
        sends.append("wire")
        return 429, {}

    monkeypatch.setattr(rt, "_fetch_with_egress", guarded)

    def take(minutes):
        return bulk.request_market(
            settings,
            world.engine,
            OWNER,
            clock=lambda: CLOSE + dt.timedelta(minutes=minutes),
            upstream=guarded,
        )

    with pytest.raises(rt.RealtimeCollectionStoppedError, match="lease_unavailable"):
        take(0)
    with pytest.raises(rt.RealtimeCollectionStoppedError, match="429"):
        take(1)
    assert not take(2) and sends == ["busy", "wire"]
    with world.engine.connect() as conn:
        c = ingest_request_log.c
        assert conn.execute(
            select(c.status, c.http_status).where(c.requested_at >= CLOSE).order_by(c.requested_at)
        ).all() == [("dropped", None), ("failed", 429)]


def test_shared_pause_drops_only_the_unstarted_bulk_attempt(world, monkeypatch, tmp_path, redis_url):  # noqa: F811
    allow_bulk(world.engine)
    settings = Settings(
        _env_file=None, realtime_quotes_source="mairui", redis_url=redis_url,
        ingest_paused_key=world.key,
    )
    monkeypatch.setenv("MAIRUI_MODE", "live")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    core = IngestCore(world.rates, engine=world.engine)
    monkeypatch.setattr(rt, "get_ingest_core", lambda: core)
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    morning = NOW.replace(hour=10, minute=23, second=5)
    now = morning
    pause_until = morning + dt.timedelta(seconds=5)
    monkeypatch.setattr(rt, "_now", lambda stamp: stamp or now)
    monkeypatch.setattr(pacing, "_clock", lambda _conn: now)
    with world.engine.begin() as conn:
        conn.execute(mairui_egress_limits.insert().values(scope=pacing.PROVIDER, paused_until=pause_until))

    sent = []

    def transport(path, _secret):
        assert path == bulk.ENDPOINT
        sent.append(now)
        return 200, [dict(QUOTE, t=now.isoformat())]

    def take(at):
        nonlocal now
        now = at
        return bulk.request_market(
            settings, world.engine, OWNER, clock=lambda: at, upstream=transport,
            secret_loader=lambda *_: "synthetic-placeholder",
        )

    with pytest.raises(rt.RealtimeCollectionStoppedError, match="egress_shared_pause"):
        take(morning)
    assert not take(pause_until - dt.timedelta(seconds=1)) and sent == []
    with world.engine.connect() as conn:
        assert conn.scalar(select(mairui_egress_limits.c.http_attempts).where(
            mairui_egress_limits.c.scope == pacing.PROVIDER
        )) == 0
    mark_wire = pacing.mark_wire

    def pause_after_charge(engine, slot):
        mark_wire(engine, slot)
        world.client.set(settings.ingest_paused_key, "1")

    later = morning + dt.timedelta(minutes=2)
    with monkeypatch.context() as patch:
        patch.setattr(pacing, "mark_wire", pause_after_charge)
        assert take(later)["written"] == 1
    assert sent == [later] and not take(later)
    assert world.client.delete(settings.ingest_paused_key) == 1
    assert take(CLOSE)["written"] == 1 and not take(CLOSE + dt.timedelta(minutes=2))
    assert sent == [later, CLOSE]
    with world.engine.connect() as conn:
        c = ingest_request_log.c
        assert conn.execute(select(c.requester, c.status, c.http_status, c.mairui_code).where(
            c.requested_at >= morning
        ).order_by(c.requested_at)).all() == [
            ("market.intraday", "dropped", None, "bulk_pre_send"),
            ("market.intraday", "done", 200, None),
            ("market.close", "done", 200, None),
        ]


@pytest.mark.parametrize(("proven_pre_send", "reason"), [
    (False, "egress_shared_pause"),
    (True, "egress_halt_present"),
])
def test_bulk_presend_requires_proof_and_respects_halt(
    world, monkeypatch, tmp_path, proven_pre_send, reason,  # noqa: F811
):
    allow_bulk(world.engine)
    settings = Settings(_env_file=None, realtime_quotes_source="mairui")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    # One latch file for every check, as in production (plan QUOTES-FAIL-RULE-1210, section 4.2).
    latch = tmp_path / "HALT"
    monkeypatch.setattr(rt, "HALT", latch)
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    attempted = []

    def stop_after_evidence(*_args, on_pre_send_refusal, **_kwargs):
        attempted.append(1)
        if proven_pre_send:
            on_pre_send_refusal()
        if reason == "egress_halt_present":
            latch.touch()
        raise rt.RealtimeCollectionStoppedError(reason)

    monkeypatch.setattr(rt, "_fetch_with_egress", stop_after_evidence)

    def take(at):
        with pytest.raises(rt.RealtimeCollectionStoppedError, match=reason):
            bulk.request_market(
                settings, world.engine, OWNER, clock=lambda: at, upstream=stop_after_evidence
            )

    morning = NOW.replace(hour=10, minute=23)
    take(morning)
    # Unchanged, with or without proof of a pre-wire rejection (plan section 7 table, rows 3 and
    # 4): the row is a failure without an HTTP status. A halt is never released as a refusal.
    assert market_rows(world) == [("market.intraday", "failed", None, "bulk_unconfirmed")]
    if proven_pre_send:
        # Row 4: the latch file sits there, so nothing else is sent that day, the close included.
        assert not bulk.request_market(
            settings, world.engine, OWNER, clock=lambda: morning + SLOT,
            upstream=stop_after_evidence,
        )
        assert not bulk.request_market(
            settings, world.engine, OWNER, clock=lambda: CLOSE, upstream=stop_after_evidence,
        )
        assert attempted == [1]
        return
    # Row 3: no status means the upstream did not answer. The next slots are sent again, up to
    # the cap, and the post-close observation keeps its one chance.
    take(morning + SLOT)
    take(morning + 2 * SLOT)
    assert not bulk.request_market(
        settings, world.engine, OWNER, clock=lambda: morning + 3 * SLOT,
        upstream=stop_after_evidence,
    )
    take(CLOSE)
    assert market_rows(world) == [("market.intraday", "failed", None, "bulk_unconfirmed")] * 3 + [
        ("market.close", "failed", None, "bulk_unconfirmed"),
    ]


def test_invalid_numbers_or_unknown_units_do_not_poison_other_symbols():
    rows, counts = bulk.validated_rows(
        CODES,
        [
            dict(QUOTE, p="NaN"),
            dict(QUOTE, dm=CODES[1], t="invalid"),
            dict(QUOTE, dm=CODES[2], pc=True, o="0" * 60, cje="invalid", l=0, v="-1"),
            dict(QUOTE, dm=CODES[3], cje=1, p=1, h=2, l=1, v=1),
        ],
        LICENCE,
        CLOSE,
    )
    assert counts["invalid_price"] == counts["invalid_time"] == 1
    assert len(rows) == 2 and all(row["volume"] is None for row in rows)
    assert rows[0]["pct_change"] is rows[0]["amount"] is None


def test_open_with_only_auction_quotes_waits_for_a_new_slot(world, monkeypatch, tmp_path):  # noqa: F811
    settings = Settings(realtime_quotes_source="mairui")
    allow_bulk(world.engine)
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    opening = NOW.replace(hour=9, minute=30)
    sent = []

    def take(delay):
        def reply(*_):
            sent.append(delay)
            ts = opening.replace(minute=25) if delay == 0 else opening
            return 200, [dict(QUOTE, t=ts.isoformat())]

        return bulk.request_market(
            settings,
            world.engine,
            OWNER,
            clock=lambda: opening + dt.timedelta(seconds=delay),
            upstream=reply,
        )

    assert take(0)["outside_window"] == 1
    assert not take(59)
    assert take(60)["written"] == 1
    assert sent == [0, 60]


def test_bulk_is_accounted_by_existing_egress(world, monkeypatch, tmp_path):  # noqa: F811
    from app.ingest import runtime

    from tests.backend.unit.test_daily_bars_gapfill import wire_charges

    allow_bulk(world.engine)
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setattr(rt, "get_ingest_core", runtime.get_ingest_core)
    monkeypatch.setenv("MAIRUI_MODE", "live")
    arrived = []

    def receive(path, _):
        arrived.append(path)
        return 200, [QUOTE]

    written = rt.realtime_quotes_task(
        Settings(realtime_quotes_source="mairui"),
        engine=world.engine,
        clock=lambda: CLOSE,
        upstream=receive,
        secret_loader=lambda *_: "fictional-test-placeholder",
    )
    assert arrived == [bulk.ENDPOINT] and written == 1
    charges = wire_charges(world)
    assert charges["provider"] == charges[f"licence:{LICENCE}"] == (1, 1)


def test_midnight_does_not_release_unresolved_bulk(world, monkeypatch, tmp_path):  # noqa: F811
    allow_bulk(world.engine)
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    with world.engine.begin() as conn:
        conn.execute(
            ingest_request_log.insert().values(
                licence_id=LICENCE,
                endpoint_key=bulk.SOURCE_KEY,
                requester="market.close",
                priority="P0",
                status="queued",
                requested_at=CLOSE - dt.timedelta(days=1),
            )
        )
    assert not bulk.request_market(
        Settings(realtime_quotes_source="mairui"),
        world.engine,
        OWNER,
        clock=lambda: CLOSE,
        upstream=lambda *_: pytest.fail("unresolved bulk attempt"),
    )


# ---------------------------------------------------------------------------------
# QUOTES-FAIL-RULE-1210: the plan's fourth version, section 7. Test points 1-13. Every
# upstream is a fake, every code is one of the five fictitious ones, nothing calls Mairui.

MORNING = NOW.replace(hour=10, minute=0, second=0, microsecond=0)
SLOT = dt.timedelta(seconds=60)
LOGGER = "app.marketdata.realtime_close"


@pytest.fixture(autouse=True)
def fresh_skip_state():
    """One test's logged stall must not silence the next one's (same owner, same process)."""
    bulk._last_skip.clear()
    bulk._skip_counts.clear()
    yield
    bulk._last_skip.clear()
    bulk._skip_counts.clear()


class Round:
    """The scheduler task with a scripted upstream for the market-wide endpoint.

    ``outcomes`` gives the answer to the n-th market-wide send (the last one repeats): "ok",
    "timeout", "incomplete", "no_quotes" (an empty 200 answer), "103" or an HTTP status.
    ``sent`` lists the clocks of the market-wide requests the upstream saw.
    """

    def __init__(self, w, monkeypatch, tmp_path, outcomes, settings=None, halt=None):
        allow_bulk(w.engine)
        self.w = w
        self.settings = settings or Settings(realtime_quotes_source="mairui")
        monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
        monkeypatch.setattr(rt, "HALT", halt or tmp_path / "HALT")
        monkeypatch.setenv("MAIRUI_MODE", "replay")
        self.outcomes = outcomes
        self.sent = []

    def answer(self, outcome, at):
        if outcome == "timeout":
            raise TimeoutError()
        if outcome == "incomplete":
            raise IncompleteResponseError()
        if outcome == "no_quotes":
            return 200, [dict(QUOTE, t=(at - dt.timedelta(days=1)).isoformat())]
        if outcome == "103":
            return 200, {"code": 103}
        if isinstance(outcome, int):
            return outcome, {}
        return 200, [dict(QUOTE, t=at.isoformat())]

    def upstream(self, at):
        def reply(path, _secret):
            if path != bulk.ENDPOINT:
                return 200, [QUOTE]
            self.sent.append(at)
            return self.answer(self.outcomes[min(len(self.sent) - 1, len(self.outcomes) - 1)], at)

        return reply

    def tick(self, at):
        return rt.realtime_quotes_task(self.settings, engine=self.w.engine, clock=lambda: at,
                                      upstream=self.upstream(at))

    def take(self, owner, at):
        return bulk.request_market(self.settings, self.w.engine, owner, clock=lambda: at,
                                  upstream=self.upstream(at))


def market_rows(w, since=None):
    """This endpoint's request rows since ``since`` (by default today), oldest first.

    The fixture's own observation of the day before is left out.
    """
    c = ingest_request_log.c
    with w.engine.connect() as conn:
        return [tuple(row) for row in conn.execute(
            select(c.requester, c.status, c.http_status, c.mairui_code)
            .where(c.endpoint_key == bulk.SOURCE_KEY,
                   c.requested_at >= (since or NOW.replace(hour=0, minute=0)))
            .order_by(c.requested_at))]


def skip_lines(caplog, token):
    return [record.getMessage() for record in caplog.records if token in record.getMessage()]


def test_point_1_the_slot_that_failed_is_not_reused(world, monkeypatch, tmp_path):  # noqa: F811
    round_ = Round(world, monkeypatch, tmp_path, ["timeout"])
    with pytest.raises(TimeoutError):
        round_.tick(MORNING)
    round_.tick(MORNING)
    round_.tick(MORNING + dt.timedelta(seconds=59))
    assert round_.sent == [MORNING]
    assert market_rows(world) == [("market.intraday", "failed", None, "bulk_unconfirmed")]


def test_points_2_and_3_the_next_slot_and_the_close_go_out_after_an_unanswered_failure(
    world, monkeypatch, tmp_path,  # noqa: F811
):
    round_ = Round(world, monkeypatch, tmp_path, ["timeout", "ok"])
    with pytest.raises(TimeoutError):
        round_.tick(MORNING)
    # Point 2: cooling over, a new slot goes out.
    round_.tick(MORNING + SLOT)
    # A healthy round keeps its rhythm: one request per slot.
    round_.tick(MORNING + 2 * SLOT)
    round_.tick(MORNING + 2 * SLOT + dt.timedelta(seconds=30))
    # Point 3: the post-close observation is not held back by the intraday failure.
    assert round_.tick(CLOSE) == 1
    round_.tick(CLOSE + SLOT)
    assert round_.sent == [MORNING, MORNING + SLOT, MORNING + 2 * SLOT, CLOSE]
    assert market_rows(world) == [
        ("market.intraday", "failed", None, "bulk_unconfirmed"),
        ("market.intraday", "done", 200, None),
        ("market.intraday", "done", 200, None),
        ("market.close", "done", 200, None),
    ]


@pytest.mark.parametrize(("outcome", "row", "error"), [
    ("timeout", ("market.close", "failed", None, "bulk_unconfirmed"), TimeoutError),
    ("no_quotes", ("market.close", "failed", 200, "no_eligible_quote"), None),
    (503, ("market.close", "failed", 503, "bulk_unconfirmed"), rt.RealtimeCollectionStoppedError),
])
def test_point_4_the_close_is_taken_once_whatever_the_answer(
    world, monkeypatch, tmp_path, outcome, row, error,  # noqa: F811
):
    round_ = Round(world, monkeypatch, tmp_path, [outcome])
    if error is None:
        round_.tick(CLOSE)
    else:
        with pytest.raises(error):
            round_.tick(CLOSE)
    round_.tick(CLOSE + SLOT)
    round_.tick(CLOSE + 10 * SLOT)
    assert round_.sent == [CLOSE] and market_rows(world) == [row]


def test_point_5_three_unanswered_failures_in_a_row_stop_the_round_till_the_close(
    world, monkeypatch, tmp_path, caplog,  # noqa: F811
):
    caplog.set_level(logging.INFO, logger=LOGGER)
    round_ = Round(world, monkeypatch, tmp_path, ["timeout"])
    for at in (MORNING, MORNING + SLOT, MORNING + 2 * SLOT):
        with pytest.raises(TimeoutError):
            round_.tick(at)
    # The cap is reached: later slots are not even attempted, and the stall is named once.
    round_.tick(MORNING + 3 * SLOT)
    round_.tick(MORNING + 4 * SLOT)
    assert round_.sent == [MORNING, MORNING + SLOT, MORNING + 2 * SLOT]
    # The post-close observation keeps its one chance and is not limited by the cap.
    with pytest.raises(TimeoutError):
        round_.tick(CLOSE)
    round_.tick(CLOSE + SLOT)
    assert len(round_.sent) == 4 and round_.sent[-1] == CLOSE
    skipped = [record for record in caplog.records if "market_round_skipped" in record.getMessage()]
    assert [record.getMessage() for record in skipped] == [
        "market_round_skipped reason=daily_failed_cap"]
    assert skipped[0].levelno == logging.WARNING
    assert [m for m in skip_lines(caplog, "market_round_resumed") if "after=daily_failed_cap" in m]
    assert bulk._skip_counts["daily_failed_cap"] == 2
    # Only the cap stop and its end were logged: nothing per tick.
    assert [record.getMessage() for record in caplog.records if record.name == LOGGER] == [
        "market_round_skipped reason=daily_failed_cap",
        "market_round_resumed after=daily_failed_cap",
    ]


def test_point_5_a_success_resets_the_count(world, monkeypatch, tmp_path):  # noqa: F811
    round_ = Round(world, monkeypatch, tmp_path,
                   ["timeout", "timeout", "ok", "timeout"])
    for index in range(6):
        at = MORNING + index * SLOT
        if index == 2:
            round_.tick(at)
        else:
            with pytest.raises(TimeoutError):
                round_.tick(at)
    # Two failures, a success, then three in a row: the cap comes after the sixth send only.
    round_.tick(MORNING + 6 * SLOT)
    round_.tick(MORNING + 7 * SLOT)
    assert round_.sent == [MORNING + index * SLOT for index in range(6)]


def test_point_5_the_cap_comes_from_the_configuration(world, monkeypatch, tmp_path, repo_root):  # noqa: F811
    files = load_yaml_dir(repo_root / "config")
    files["realtime"]["intervals"]["daily_failed_cap"] = 1
    settings = Settings.model_construct(
        realtime_quotes_source="mairui", business=BusinessConfig.model_validate(files))
    round_ = Round(world, monkeypatch, tmp_path, ["timeout"], settings=settings)
    with pytest.raises(TimeoutError):
        round_.tick(MORNING)
    round_.tick(MORNING + SLOT)
    round_.tick(MORNING + 2 * SLOT)
    assert round_.sent == [MORNING]
    with pytest.raises(TimeoutError):
        round_.tick(CLOSE)
    assert round_.sent == [MORNING, CLOSE]


@pytest.mark.parametrize("other_licence", [False, True])
def test_point_6_an_incomplete_answer_resets_the_count(
        world, monkeypatch, tmp_path, other_licence, second_bulk_owner,  # noqa: F811
):
    round_ = Round(world, monkeypatch, tmp_path,
                   ["timeout", "timeout", "incomplete", "timeout"])
    for index, error in enumerate((TimeoutError, TimeoutError, IncompleteResponseError,
                                  TimeoutError, TimeoutError, TimeoutError)):
        at = MORNING + index * SLOT
        if index == 2 and other_licence:
            # Plan 4.3: an incomplete answer is left out for every licence, not only for the
            # licence that received it. The other owner holds a licence of its own.
            with pytest.raises(error):
                round_.take(second_bulk_owner, at)
        else:
            with pytest.raises(error):
                round_.tick(at)
    round_.tick(MORNING + 6 * SLOT)
    # Had the incomplete answer counted, the round would have stopped after the third send.
    assert len(round_.sent) == 6
    assert ("market.intraday", "failed", 200, "incomplete_response") in market_rows(world)


def test_point_6_an_empty_answer_neither_counts_nor_stops_the_day(
    world, monkeypatch, tmp_path,  # noqa: F811
):
    round_ = Round(world, monkeypatch, tmp_path, ["timeout", "timeout", "no_quotes", "timeout"])
    for index, error in enumerate((TimeoutError, TimeoutError, None, TimeoutError,
                                  TimeoutError, TimeoutError)):
        if error is None:
            assert round_.tick(MORNING + index * SLOT) == 0  # an empty answer writes nothing
        else:
            with pytest.raises(error):
                round_.tick(MORNING + index * SLOT)
    round_.tick(MORNING + 6 * SLOT)
    assert len(round_.sent) == 6
    assert ("market.intraday", "failed", 200, "no_eligible_quote") in market_rows(world)


@pytest.mark.parametrize(("outcome", "status"), [(429, 429), ("103", 200), (503, 503), (500, 500)])
def test_point_7_a_failure_the_upstream_answered_ends_the_day(
    world, monkeypatch, tmp_path, outcome, status,  # noqa: F811
):
    round_ = Round(world, monkeypatch, tmp_path, [outcome])
    with pytest.raises(rt.RealtimeCollectionStoppedError):
        round_.take(OWNER, MORNING)
    # Only the market-wide round is driven: a 503 also makes the collector persist a latch,
    # which would stop the personal phase of the scheduler task for its own reason.
    for at in (MORNING + SLOT, MORNING + 2 * SLOT, MORNING + 3 * SLOT, CLOSE, CLOSE + SLOT):
        assert not round_.take(OWNER, at)
    assert round_.sent == [MORNING]
    assert market_rows(world) == [("market.intraday", "failed", status, "bulk_unconfirmed")]


def test_point_8_the_cooling_after_a_failure_applies_to_every_owner(
    world, monkeypatch, tmp_path, second_bulk_owner,  # noqa: F811
):
    round_ = Round(world, monkeypatch, tmp_path, ["timeout", "ok"])
    with pytest.raises(TimeoutError):
        round_.tick(MORNING)
    # Half a minute later another owner is still inside the cooling of that failure.
    assert not round_.take(second_bulk_owner, MORNING + dt.timedelta(seconds=30))
    # The next slot is a new attempt: it goes out, and the count is per endpoint.
    assert round_.take(second_bulk_owner, MORNING + SLOT)["written"] == 1
    assert round_.sent == [MORNING, MORNING + SLOT]
    assert market_rows(world)[:1] == [("market.intraday", "failed", None, "bulk_unconfirmed")]


@pytest.mark.parametrize("yesterday", [2, 3])
def test_point_9_yesterdays_failures_do_not_count_today(world, monkeypatch, tmp_path, yesterday):  # noqa: F811
    round_ = Round(world, monkeypatch, tmp_path, ["timeout", "ok"])
    with world.engine.begin() as conn:
        for index in range(yesterday):
            # The day before closed on unanswered failures, 20 seconds apart.
            at = MORNING - dt.timedelta(days=1) + dt.timedelta(seconds=20 * index)
            conn.execute(ingest_request_log.insert().values(
                licence_id=LICENCE, endpoint_key=bulk.SOURCE_KEY, requester="market.intraday",
                priority="P0", status="failed", http_status=None,
                mairui_code="bulk_unconfirmed", requested_at=at, finished_at=at))
    with pytest.raises(TimeoutError):
        round_.tick(MORNING)
    # Today's first slot went out, and today's one failure leaves two more before the cap.
    round_.tick(MORNING + SLOT)
    assert round_.sent == [MORNING, MORNING + SLOT]


def live_round(w, monkeypatch, redis_url, tmp_path, transport):
    """The market-wide round in live mode: the real egress, a fake transport."""
    allow_bulk(w.engine)
    monkeypatch.setenv("MAIRUI_MODE", "live")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    settings = Settings(_env_file=None, realtime_quotes_source="mairui", redis_url=redis_url,
                        ingest_paused_key=w.key)
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(rt, "get_ingest_core", lambda: IngestCore(w.rates, engine=w.engine))

    def take(at):
        return bulk.request_market(settings, w.engine, OWNER, clock=lambda: at,
                                  upstream=transport,
                                  secret_loader=lambda *_: "fictional-test-placeholder")

    return take


def test_point_10_a_credential_echo_in_the_answer_ends_the_day(
    world, monkeypatch, redis_url, tmp_path, caplog,  # noqa: F811
):
    # One level for the capturing handler: a second set_level would tighten it and drop the line.
    caplog.set_level(logging.INFO)
    seen = []

    def transport(path, secret):
        seen.append(path)
        if path != bulk.ENDPOINT:
            return 200, [dict(QUOTE, t=MORNING.isoformat())]
        # The upstream answers 200 and its rows carry the credential back.
        return 200, [dict(QUOTE, t=MORNING.isoformat(), note=secret)]

    take = live_round(world, monkeypatch, redis_url, tmp_path, transport)
    with pytest.raises(rt.RealtimeCollectionStoppedError, match="credential_echo_rejected"):
        take(MORNING)
    for at in (MORNING + SLOT, MORNING + 2 * SLOT, CLOSE, CLOSE + SLOT):
        take(at)
    assert seen == [bulk.ENDPOINT]
    # The row keeps the status of the answer, so it reads "answered" and stops the day.
    assert market_rows(world) == [("market.intraday", "failed", 200, "bulk_unconfirmed")]
    tokens = skip_lines(caplog, "realtime_credential_echo_rejected")
    assert len(tokens) == 1 and "fictional-test-placeholder" not in tokens[0]
    assert skip_lines(caplog, "reason=answered_failed") == [
        "market_round_skipped reason=answered_failed"]


def test_point_11_once_an_operator_clears_the_latch_later_slots_are_sent(
    world, monkeypatch, tmp_path,  # noqa: F811
):
    # Plan section 7, the second half of table row 4: the halt failure of the test above, then
    # an authorized operator clears the latch and the next slot goes out again.
    allow_bulk(world.engine)
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    latch = tmp_path / "HALT"
    monkeypatch.setattr(rt, "HALT", latch)
    attempted = []

    def stop_after_evidence(*_args, on_pre_send_refusal, **_kwargs):
        attempted.append(1)
        on_pre_send_refusal()
        latch.touch()
        raise rt.RealtimeCollectionStoppedError("egress_halt_present")

    with monkeypatch.context() as patch:
        patch.setattr(rt, "_fetch_with_egress", stop_after_evidence)
        settings = Settings(realtime_quotes_source="mairui")
        with pytest.raises(rt.RealtimeCollectionStoppedError, match="egress_halt_present"):
            bulk.request_market(
                settings, world.engine, OWNER, clock=lambda: MORNING, upstream=stop_after_evidence
            )
    assert attempted == [1] and latch.exists()
    assert market_rows(world) == [("market.intraday", "failed", None, "bulk_unconfirmed")]
    latch.unlink()  # an authorized operator clears it
    round_ = Round(world, monkeypatch, tmp_path, ["ok"], halt=latch)
    round_.tick(MORNING + SLOT)
    round_.tick(MORNING + SLOT + dt.timedelta(seconds=30))
    assert round_.sent == [MORNING + SLOT]
    assert market_rows(world)[1:] == [("market.intraday", "done", 200, None)]


@pytest.mark.parametrize("wrap_up_error", [RuntimeError, OSError, DailyHaltError])
def test_point_13_a_local_failure_after_the_answer_ends_the_day(
    world, monkeypatch, redis_url, tmp_path, caplog, wrap_up_error,  # noqa: F811
):
    # The three ways the egress's wrap-up can fail: an ordinary error, a network error and
    # one that is a daily halt already. The egress wraps the first two into new errors.
    caplog.set_level(logging.INFO, logger=LOGGER)
    sends = []
    failed_once = []
    settle = pacing.settle

    def transport(path, _secret):
        sends.append(path)
        return 200, [dict(QUOTE, t=MORNING.isoformat())]

    def fail_once(*args, **kwargs):
        # The egress's own bookkeeping fails after the upstream has answered.
        if not failed_once:
            failed_once.append(1)
            raise wrap_up_error("transport_or_response_failed_no_retry")
        return settle(*args, **kwargs)

    monkeypatch.setattr(pacing, "settle", fail_once)
    take = live_round(world, monkeypatch, redis_url, tmp_path, transport)
    with pytest.raises(DailyHaltError, match="transport_or_response_failed_no_retry") as caught:
        take(MORNING)
    for at in (MORNING + SLOT, MORNING + 2 * SLOT, CLOSE, CLOSE + SLOT):
        take(at)
    assert sends == [bulk.ENDPOINT] and failed_once == [1]
    # Whatever error the egress raised in the end, the answered status travelled with it.
    assert caught.value.http_status == 200
    # The answer had arrived: its status is on the row, which ends the day.
    assert market_rows(world) == [("market.intraday", "failed", 200, "bulk_unconfirmed")]
    assert skip_lines(caplog, "reason=answered_failed") == [
        "market_round_skipped reason=answered_failed"]


def test_4_4_the_other_silent_returns_are_named(world, monkeypatch, tmp_path, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    settings = Settings(realtime_quotes_source="mairui")

    def take(at):
        return bulk.request_market(settings, world.engine, OWNER, clock=lambda: at,
                                  upstream=lambda *_: pytest.fail("nothing may be sent"))

    # No observation in the last 30 days: the round stays away, and says why once.
    assert not take(MORNING) and not take(MORNING + SLOT)
    assert skip_lines(caplog, "market_round_skipped") == [
        "market_round_skipped reason=no_observation"]
    assert bulk._skip_counts["no_observation"] == 2
    allow_bulk(world.engine)
    (tmp_path / "HALT").touch()
    assert not take(MORNING + 2 * SLOT)
    assert skip_lines(caplog, "market_round_skipped")[-1] == (
        "market_round_skipped reason=halt_or_stop")
    (tmp_path / "HALT").unlink()
    # Outside the session nothing is sent and nothing is logged: that is the normal rhythm.
    assert not take(NOW.replace(hour=20))
    assert bulk._skip_counts["outside_session"] == 1
    assert skip_lines(caplog, "outside_session") == []


def test_4_4_the_streak_follows_the_window_rules():  # plan 4.3
    failure = ("failed", None, "bulk_unconfirmed")

    # Newest first: two unanswered failures, then a success ends the count.
    assert bulk._unanswered_streak([failure, failure, ("done", 200, None), failure]) == 2
    # Any row with an HTTP status ends it, answered failures included.
    assert bulk._unanswered_streak([failure, ("failed", 200, "incomplete_response"), failure]) == 1
    assert bulk._unanswered_streak([failure, ("failed", 200, "no_eligible_quote"), failure]) == 1
    # Dropped rows are skipped: not counted, and not an end.
    assert bulk._unanswered_streak(
        [("dropped", None, None), failure, ("dropped", None, None), failure]) == 2
    # A queued row is not a failure.
    assert bulk._unanswered_streak([("queued", None, None), failure]) == 1
    assert bulk._unanswered_streak([]) == 0


def test_4_2_an_answer_keeps_its_status_on_a_local_error():
    error = RuntimeError("synthetic")
    assert answered_status(error, 200) is error and error.http_status == 200
    # A status already there is kept; no answer means no status.
    kept = IncompleteResponseError()
    assert answered_status(kept, 503) is kept and kept.http_status == 200
    unanswered = RuntimeError("synthetic")
    assert answered_status(unanswered, None) is unanswered
    assert not hasattr(unanswered, "http_status")


def test_4_3_the_cap_is_an_optional_key_and_must_be_a_positive_integer():
    def intervals(**changes):
        return RealtimeIntervals.model_validate({
            "quote_interval_s": 15, "all_market_interval_s": 60, "pro_tier1_interval_s": 60,
            "pro_tier2_interval_s": 300, "stale_threshold_s": None, **changes})

    # Optional: a file that does not carry the key starts with a cap of 3, and a dump of the
    # config does not invent the key. A file that carries it keeps it in the dump.
    absent = intervals()
    assert absent.daily_failed_cap is None and absent.effective_daily_failed_cap == 3
    assert "daily_failed_cap" not in absent.model_dump()
    assert "daily_failed_cap" not in absent.model_dump(mode="json")
    given = intervals(daily_failed_cap=1)
    assert given.effective_daily_failed_cap == 1
    assert given.model_dump(mode="json")["daily_failed_cap"] == 1
    # An integer of at least 1, strictly: not zero, not negative, not a fraction, not a string.
    for value in (0, -1, 2.5, 2.0, "3", "three", True, False):
        with pytest.raises(ValueError):
            intervals(daily_failed_cap=value)


def test_4_3_an_override_of_the_realtime_config_does_not_invent_the_cap_key(repo_root):
    # The runtime override layer dumps the business config, merges the override into the dump
    # and validates the result (Settings.with_business_overrides). The repository's realtime.yaml
    # does not carry the key, so the dump must not either; the cap is in force all the same.
    files = load_yaml_dir(repo_root / "config")
    assert "daily_failed_cap" not in files["realtime"]["intervals"]
    settings = Settings(_env_file=None, realtime_quotes_source="mairui")
    overridden = settings.with_business_overrides(
        {"realtime": {"intervals": {"quote_interval_s": 30}}})
    assert overridden.business.model_dump(mode="json")["realtime"] == {
        **files["realtime"],
        "intervals": {**files["realtime"]["intervals"], "quote_interval_s": 30},
    }
    assert overridden.business.realtime.intervals.effective_daily_failed_cap == 3
    assert settings.business.realtime.intervals.quote_interval_s == 15  # the original is unchanged


def test_4_4_every_silent_return_has_a_name(world, monkeypatch, tmp_path, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger=LOGGER)
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    monkeypatch.setattr(rt, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    allow_bulk(world.engine)
    settings = Settings(realtime_quotes_source="mairui")

    def upstream(*_):
        pytest.fail("nothing may be sent")

    # Replay mode without a transport: the round is switched off for this process.
    assert not bulk.request_market(settings, world.engine, OWNER, clock=lambda: MORNING)
    assert bulk._skip_counts["source_disabled"] == 1
    # An owner without a usable licence.
    assert not bulk.request_market(settings, world.engine, uuid.uuid4(), clock=lambda: MORNING,
                                  upstream=upstream)
    assert bulk._skip_counts["owner_not_allowed"] == 1
    # Another connection holds the endpoint's lock: this tick gives way without waiting.
    with world.engine.connect() as other:
        other.execute(text("SELECT pg_advisory_lock(hashtext(:key))"), {"key": bulk.SOURCE_KEY})
        try:
            assert not bulk.request_market(settings, world.engine, OWNER, clock=lambda: MORNING,
                                          upstream=upstream)
            assert bulk._skip_counts["lock_busy"] == 1
        finally:
            other.execute(
                text("SELECT pg_advisory_unlock(hashtext(:key))"), {"key": bulk.SOURCE_KEY})
    # An empty universe.
    monkeypatch.setattr(bulk, "_stock_rows", lambda *_: [])
    assert not bulk.request_market(settings, world.engine, OWNER, clock=lambda: MORNING,
                                  upstream=upstream)
    assert bulk._skip_counts["no_codes"] == 1
    # Two of these are stalls and are named in the log when they start, once each.
    assert [record.getMessage() for record in caplog.records if record.name == LOGGER] == [
        "market_round_skipped reason=owner_not_allowed",
        "market_round_skipped reason=no_codes",
    ]
