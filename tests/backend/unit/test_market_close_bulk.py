"""Day-close snapshots go through the owned scheduler and an isolated database."""

import datetime as dt
from decimal import Decimal
from unittest.mock import Mock

import pytest
from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.licences import mairui_egress_limits
from app.db.tables.market import quotes_snapshot
from app.db.tables.ops import ingest_request_log
from app.ingest import egress
from app.ingest import egress_limiter as pacing
from app.ingest.core import IngestCore
from app.ingest.egress import IncompleteResponseError
from app.marketdata import realtime_close as bulk
from app.marketdata import realtime_collect as rt
from app.marketdata import realtime_publish as publisher
from app.workers import jobs
from sqlalchemy import select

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
    ("failure", "expected_status", "expected_code", "resumes"),
    [
        (IncompleteResponseError, 200, "incomplete_response", True),
        (TimeoutError, None, "bulk_unconfirmed", False),
    ],
)
def test_intraday_bulk_failure_through_the_close(
    world, monkeypatch, tmp_path, failure, expected_status, expected_code, resumes  # noqa: F811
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

    next_slot = morning + dt.timedelta(seconds=60)
    for clock in (morning, morning + dt.timedelta(seconds=59), next_slot, CLOSE, CLOSE):
        tick(clock)
    assert sent == ([morning, next_slot, CLOSE] if resumes else [morning])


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
    monkeypatch.setattr(rt, "HALT", tmp_path / "HALT")
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    attempted = []

    def stop_after_evidence(*_args, on_pre_send_refusal, **_kwargs):
        attempted.append(1)
        if proven_pre_send:
            on_pre_send_refusal()
        raise rt.RealtimeCollectionStoppedError(reason)

    monkeypatch.setattr(rt, "_fetch_with_egress", stop_after_evidence)
    morning = NOW.replace(hour=10, minute=23)
    with pytest.raises(rt.RealtimeCollectionStoppedError, match=reason):
        bulk.request_market(settings, world.engine, OWNER, clock=lambda: morning, upstream=stop_after_evidence)
    assert not bulk.request_market(settings, world.engine, OWNER, clock=lambda: CLOSE, upstream=stop_after_evidence)
    assert len(attempted) == 1
    with world.engine.connect() as conn:
        c = ingest_request_log.c
        assert conn.execute(select(c.status, c.http_status, c.mairui_code).where(
            c.requested_at == morning
        )).one() == ("failed", None, "bulk_unconfirmed")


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
