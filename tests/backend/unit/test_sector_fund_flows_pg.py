"""I-B2-5 / M12 sector fund flows: synthetic receipts recorded under a licence, served by the formal GET.

Disposable loopback PostgreSQL migrated by alembic; fictional users, licences, sectors, concepts
and leader codes (all synthetic). Sockets may only reach loopback and egress is forbidden, so
nothing here fetches. The vendor shape follows the published field lists of #api-113 / #api-114.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import socket
import uuid
from decimal import Decimal
from functools import partial
from collections.abc import Iterator, Sequence
from io import StringIO
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.runtime.migration import MigrationStep
from app.api.v1 import router
from app.api.v1 import sector_flows as endpoint
from app.auth import deps
from app.auth.sessions import SESSION_COOKIE, Session
from app.common.errors import install_exception_handlers
from app.db.migration_check import MigrationLineageError, require_safe_downgrade, script_directory
from app.db.tables.licences import user_data_licences
from app.db.tables.market import raw_payloads, sector_fund_flows, trading_calendar
from app.db.tables.users import users
from app.config import Settings
from app.ingest import daily_lists, egress, sector_close
from app.ingest.core import IngestCore
from app.ingest.rate_grant import Grant
from app.marketdata import sector_fund_flows as flows
from app.schemas.enums import SectorKind
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis import RedisError
from sqlalchemy import RowMapping, insert, select, text

from tests.backend.unit.test_minute_bars_today_pg import (
    _migration_config,
    isolated_pg,  # noqa: F401
)

OWNER, OTHER, IDLE = (uuid.UUID(int=n) for n in (761, 762, 766))
LICENCE, OTHERS, IDLE_LICENCE = (uuid.UUID(int=n) for n in (763, 764, 765))
PATH = "/api/v1/market/sector-flows"
BEIJING = ZoneInfo("Asia/Shanghai")
DAY, NEXT, MONDAY = dt.date(2026, 12, 3), dt.date(2026, 12, 4), dt.date(2026, 12, 7)
INDUSTRY, CONCEPT = SectorKind.INDUSTRY, SectorKind.CONCEPT
SERVED_KEYS = {
    "kind", "taxonomy", "trade_date", "items", "sources", "data_status", "data_as_of", "gaps",
    "query_as_of",
}
CONTROLLED_GET = egress.mairui_get
MAIN_NET_GAP = {
    "key": "sector_flows.{kind}.main_net",
    "reason": "no_source",
    "message": "来源不提供主力净流入口径，改按流入资金排序",
}

# Raw JSON text on purpose: the long decimals must arrive exactly as written.
INDUSTRY_RECEIPT = """[
 {"t":"2026-12-0315:40:02","mc":"合成同名板块","dm":"SYN-A","zdf":1.5,"lrzj":50.5,"lczj":30.25,
  "jlr":20.25,"jlrl":40.1,"lzgmc":"合成甲","lzgdm":"999991.SH"},
 {"t":"2026-12-0315:40:02","mc":"合成零值行业","dm":"SYN-B","zdf":2.5,"lrzj":0,"lczj":0,"jlr":0,"jlrl":0},
 {"t":"2026-12-0315:40:02","mc":"合成缺值行业","dm":"SYN-C","zdf":"-2.25","lrzj":"--","lczj":null,
  "jlr":123456789.123456789,"lzgdm":""}
]"""
CONCEPT_RECEIPT = json.dumps(
    [
        {
            "t": "2026-12-0315:40:02", "mc": "合成同名板块", "dm": "SYN-K", "zdf": 3.5,
            "lrzj": 500.5, "lczj": 100.25, "jlr": 400.25, "jlrl": 79.95,
            "lzgmc": "合成乙", "lzgdm": "999992.SH",
        }
    ],
    ensure_ascii=False,
)


def at(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=BEIJING)


def row(code: str, name: str, **fields: object) -> dict[str, object]:
    """One vendor row; numeric fields that the source did not carry are simply absent."""
    return {"t": "2026-12-0315:40:02", "mc": name, "dm": code} | fields


def receipt(*rows: dict[str, object]) -> str:
    return json.dumps(list(rows), ensure_ascii=False)


@pytest.fixture
def world(isolated_pg: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    engine = isolated_pg
    connect = socket.socket.connect

    def loopback_only(sock: socket.socket, address: object) -> Any:
        if isinstance(address, tuple):
            assert address[0] in ("127.0.0.1", "::1"), "sector flow tests never leave loopback"
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                [
                    {"id": uid, "username": f"fictional_sector_{uid.int}", "role": "user",
                     "status": "approved", "password_hash": "unused"}
                    for uid in (OWNER, OTHER, IDLE)
                ]
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                [
                    {"id": lic, "user_id": uid, "status": status, "tier": "free",
                     "seal_key_version": 1, "ciphertext": b"", "licence_hmac": lic.bytes}
                    for uid, lic, status in (
                        (OWNER, LICENCE, "active"), (OTHER, OTHERS, "active"),
                        (IDLE, IDLE_LICENCE, "expired"),
                    )
                ]
            )
        )
        # Four weeks around the fixed day: weekdays open, weekends closed.
        conn.execute(
            insert(trading_calendar).values(
                [
                    {"date": DAY + dt.timedelta(days=offset),
                     "is_open": (DAY + dt.timedelta(days=offset)).weekday() < 5}
                    for offset in range(-7, 22)
                ]
            )
        )
    clock = SimpleNamespace(now=at("2026-12-03T16:00:00"))
    monkeypatch.setattr(endpoint, "_now", lambda: clock.now)
    sessions = {
        key: Session("synthetic", str(uid), "synthetic", dt.datetime.now(dt.UTC).isoformat())
        for key, uid in (("a", OWNER), ("b", OTHER), ("c", IDLE))
    }
    store = SimpleNamespace(
        get=sessions.get, delete=lambda session: None, revoke_user=lambda user: None
    )
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[deps.get_engine] = lambda: engine
    app.dependency_overrides[deps.get_session_store] = lambda: store
    monkeypatch.setattr(
        deps, "load_user", lambda _engine, uid: SimpleNamespace(id=uid, status="approved")
    )

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("recording and the sector GET must never send or read credentials")

    from app.ingest import daily_lists, egress

    monkeypatch.setattr(egress, "mairui_get", forbidden)
    monkeypatch.setattr(daily_lists, "credential", forbidden)
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE, "a")
        yield SimpleNamespace(client=client, engine=engine, clock=clock)


def record(
    world: SimpleNamespace, body: str, *, kind: SectorKind = INDUSTRY,
    licence: uuid.UUID = LICENCE, when: str = "2026-12-03T15:45:00",
) -> flows.Recorded:
    with world.engine.begin() as conn:
        return flows.record_sector_fund_flows(
            conn, kind=kind, licence_id=licence, fetched_at=at(when), body=body
        )


def stored(world: SimpleNamespace) -> list[tuple[Any, ...]]:
    c = sector_fund_flows.c
    columns = (
        c.kind, c.trade_date, c.sector_code, c.source_licence_id, c.revision, c.fetched_at,
        c.first_seen_at, c.net_inflow,
    )
    with world.engine.connect() as conn:
        return [tuple(r) for r in conn.execute(select(*columns).order_by(c.kind, c.sector_code, c.revision))]


def get(world: SimpleNamespace, kind: str, **params: object) -> dict[str, Any]:
    response = world.client.get(PATH, params={"kind": kind, **params})
    assert response.status_code == 200, response.text
    return response.json()


def by_code(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["sector_code"]: item for item in body["items"]}


@pytest.fixture
def collector(world, monkeypatch, tmp_path):
    world.clock.now = at("2026-12-03T17:50:00")
    settings = Settings(_env_file=None, app_env="test", redis_url=None)
    core = IngestCore(settings.business.ingest.licences, engine=world.engine)
    with world.engine.begin() as conn:
        conn.execute(user_data_licences.update().values(tier="diamond"))
    grant = Grant(OWNER, LICENCE, 2, "synthetic-scope")
    case = SimpleNamespace(
        grant=grant, calls=[], replies=[INDUSTRY_RECEIPT, CONCEPT_RECEIPT], before_reply=None
    )
    def transport(path, _credential, query, *, decimal):
        assert query == "" and decimal is True
        case.calls.append(path)
        if case.before_reply:
            case.before_reply()
        raw = case.replies.pop(0)
        if isinstance(raw, Exception):
            raise raw
        return 200, json.loads(raw, parse_float=Decimal)

    monkeypatch.setattr(sector_close, "_grant", lambda _: case.grant)
    monkeypatch.setenv("MAIRUI_MODE", "live")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(egress, "mairui_get", partial(CONTROLLED_GET, transport=transport))
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture")
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "stop")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "halt")
    case.tick = lambda: sector_close.tick(world.engine, core, clock=lambda: world.clock.now)
    return case


def _sector_requests(world: SimpleNamespace) -> Sequence[RowMapping]:
    calls = sector_close.calls
    with world.engine.connect() as conn:
        return conn.execute(
            select(calls).where(calls.c.requester == sector_close.REQUESTER)
        ).mappings().all()


@pytest.mark.parametrize("clock", ["15:39:59", "15:40:05", "17:15:00", "17:44:59"])
def test_collection_before_protected_end_is_inactive(world, collector, monkeypatch, clock):
    world.clock.now = at(f"2026-12-03T{clock}")

    def unexpected(*args, **kwargs):
        pytest.fail("early collection reached authorization or the shared lease")

    monkeypatch.setattr(sector_close, "_grant", unexpected)
    monkeypatch.setattr(egress, "single_egress", unexpected)
    assert collector.tick() == "inactive"
    assert collector.calls == []
    assert _sector_requests(world) == []


def test_collection_rechecks_window_before_reserving(world, collector, monkeypatch):
    world.clock.now = at("2026-12-03T17:45:00")

    def grant_after_clock_change(_):
        world.clock.now = at("2026-12-03T17:44:59")
        return collector.grant

    monkeypatch.setattr(sector_close, "_grant", grant_after_clock_change)
    with pytest.raises(daily_lists.DailyHaltError, match="sector_scope_changed"):
        collector.tick()
    assert collector.calls == []
    assert _sector_requests(world) == []


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (egress.EgressDenied("shared_pause"), "shared_pause"),
        (RedisError("synthetic pause store unavailable"), "shared_limiter_unavailable"),
    ],
    ids=["paused", "redis-error"],
)
def test_collection_pause_guard_refuses_before_reserving(
    world, collector, monkeypatch, failure, reason,
):
    def fail_pause():
        raise failure

    monkeypatch.setattr(egress, "check_operator_pause", fail_pause)
    with pytest.raises(egress.EgressDenied, match=reason):
        collector.tick()
    assert collector.calls == []
    assert _sector_requests(world) == []


def test_collection_pause_after_reserve_drops_claim_and_can_recollect_same_second(
    world, collector, monkeypatch,
):
    now = world.clock.now
    queued_ids = []

    def pause_after_commit():
        queued = [row for row in _sector_requests(world) if row["status"] == "queued"]
        if queued:
            (claim,) = queued
            queued_ids.append(claim["id"])
            raise egress.EgressDenied("shared_pause")

    with monkeypatch.context() as paused:
        # The real final_check reads the pause again after before_send commits its claim.
        paused.setattr(egress, "_check_operator_pause", pause_after_commit)
        with pytest.raises(egress.EgressDenied, match="shared_pause"):
            collector.tick()
    assert collector.calls == []
    (dropped,) = _sector_requests(world)
    assert queued_ids == [dropped["id"]]
    assert (dropped["status"], dropped["mairui_code"], dropped["http_status"]) == (
        "dropped", "shared_pause", None,
    )
    assert dropped["requested_at"] == dropped["finished_at"] == now
    with world.engine.connect() as conn:
        assert conn.execute(select(raw_payloads.c.id)).first() is None

    assert [collector.tick(), collector.tick(), collector.tick()] == ["recorded", "recorded", "no_work"]
    assert world.clock.now == now
    assert collector.calls == ["/hibk/zjhhy/", "/hibk/gnbk/"]
    done = [row for row in _sector_requests(world) if row["status"] == "done"]
    assert len(done) == 2
    retried = next(row for row in done if row["dedup_key"] == dropped["dedup_key"])
    assert retried["id"] != dropped["id"] and retried["requested_at"] == now
    assert sorted(row["status"] for row in _sector_requests(world)) == ["done", "done", "dropped"]
    with world.engine.connect() as conn:
        receipts = dict(conn.execute(select(raw_payloads.c.id, raw_payloads.c.request_id)).all())
    assert receipts == {uuid.UUID(row["dedup_key"]): row["id"] for row in done}


def test_collect_both_after_close_with_real_shared_egress_and_owner_get(world, collector):
    world.clock.now = at("2026-12-03T17:45:00")
    collector.before_reply = lambda: setattr(world.clock, "now", at("2026-12-03T17:45:05"))
    assert [collector.tick(), collector.tick(), collector.tick()] == ["recorded", "recorded", "no_work"]
    assert collector.calls == ["/hibk/zjhhy/", "/hibk/gnbk/"]
    assert by_code(get(world, "industry"))["SYN-C"]["net_inflow"] == "123456789.123456789"
    assert codes(get(world, "concept")) == ["SYN-K"]
    world.clock.now = at("2026-12-03T15:44:59")
    assert get(world, "industry")["items"] == []
    world.clock.now = at("2026-12-03T16:00:00")
    world.client.cookies.set(SESSION_COOKIE, "b")
    assert get(world, "industry")["items"] == []


def test_collection_reprojects_received_body_without_second_wire(world, collector, monkeypatch):
    original = sector_close.record_sector_fund_flows
    def fail_after_rows(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("synthetic transaction failure")

    monkeypatch.setattr(sector_close, "record_sector_fund_flows", fail_after_rows)
    with pytest.raises(RuntimeError, match="synthetic"):
        collector.tick()
    assert stored(world) == []
    monkeypatch.setattr(sector_close, "record_sector_fund_flows", original)
    assert collector.tick() == "recorded"
    assert len(stored(world)) == 3 and collector.calls == ["/hibk/zjhhy/"]


def test_collection_halt_unknown_wire_scope_and_cap(world, collector):
    with daily_lists.HALT.open("w"):
        with pytest.raises(egress.EgressDenied, match="halt_present"):
            collector.tick()
    daily_lists.HALT.unlink()
    collector.grant = Grant(OTHER, LICENCE, 1, "other")
    assert collector.tick() == "ineligible"
    collector.grant = Grant(OWNER, LICENCE, 1, "cap")
    collector.replies = [egress.WireNetworkError("uncertain_network_result")]
    with pytest.raises(daily_lists.DailyHaltError):
        collector.tick()
    assert collector.tick() == "ineligible"  # Shared egress persisted network backoff.
    world.clock.now += dt.timedelta(hours=2)
    assert collector.tick() == "budget_used"
    assert collector.calls == ["/hibk/zjhhy/"] and not stored(world)


def test_collection_does_not_promote_empty_or_wrong_date(world, collector):
    collector.replies = ["[]", CONCEPT_RECEIPT.replace("2026-12-03", "2026-12-02")]
    assert [collector.tick(), collector.tick(), collector.tick()] == [
        "empty", "wrong_trade_time", "already_attempted"
    ]
    assert not stored(world)
    assert get(world, "concept")["items"] == []


def test_second_before_publication_uses_observation_and_replays_without_wire(world, collector, monkeypatch):
    collector.replies = [body.replace("15:40:02", "15:39:57") for body in collector.replies]
    with monkeypatch.context() as old:
        old.setattr(sector_close, "close_observation", lambda *_: False, raising=False)
        assert [collector.tick(), collector.tick()] == ["wrong_trade_time", "wrong_trade_time"]
    calls = sector_close.calls.c
    with world.engine.connect() as conn:
        originals = dict(conn.execute(select(calls.id, calls.finished_at)).all())
    assert not stored(world)
    assert sector_close.replay_received(world.engine, DAY, world.clock.now) == {
        "industry": "recorded", "concept": "recorded",
    }
    assert set(sector_close.replay_received(world.engine, DAY, world.clock.now).values()) == {"done"}
    assert collector.tick() == "no_work" and len(collector.calls) == 2
    with world.engine.connect() as conn:
        audits = conn.execute(select(calls.id, calls.finished_at, calls.mairui_code)).all()
    assert len(audits) == 2
    assert all(t == originals[i] and reason == "recorded_after_wrong_trade_time" for i, t, reason in audits)
    for kind in ("industry", "concept"):
        page = get(world, kind)
        assert page["trade_date"] == DAY.isoformat()
        assert page["data_as_of"] == "2026-12-03T15:39:57+08:00"
        assert page["data_status"] == "partial"
    world.clock.now = at("2026-12-03T15:39:58")
    assert not get(world, "industry")["items"]


@pytest.mark.parametrize("stamp", ["14:59:59", "23:59:59"])
def test_close_rejects_intraday_and_future_vendor_time(world, collector, stamp):
    collector.replies = [INDUSTRY_RECEIPT.replace("15:40:02", stamp)]
    assert collector.tick() == "wrong_trade_time"
    assert sector_close.replay_received(world.engine, DAY, world.clock.now)["industry"] == "wrong_trade_time"
    assert not stored(world) and len(collector.calls) == 1


def test_recovering_an_old_failure_preserves_later_projection(world, collector, monkeypatch):
    collector.replies = [INDUSTRY_RECEIPT.replace("15:40:02", "15:39:57")]
    with monkeypatch.context() as old:
        old.setattr(sector_close, "close_observation", lambda *_: False)
        assert collector.tick() == "wrong_trade_time"
    record(world, INDUSTRY_RECEIPT, when="2026-12-03T18:00:00")
    original = stored(world)
    later = at("2026-12-03T18:01:00")
    assert sector_close.replay_received(world.engine, DAY, later)["industry"] == "newer_projection_exists"
    assert stored(world) == original and len(collector.calls) == 1


def test_existing_projection_and_withdrawal_while_in_flight(world, collector):
    record(world, INDUSTRY_RECEIPT)
    collector.replies = [CONCEPT_RECEIPT]
    collector.before_reply = lambda: setattr(collector, "grant", None)
    assert collector.tick() == "scope_changed"
    assert collector.calls == ["/hibk/gnbk/"]
    assert get(world, "concept")["items"] == []


@pytest.mark.parametrize("funds", [None, {"jlr": 15}, {"lrzj": 0}, {"lczj": 0}, {"jlrl": 0}])
def test_collection_existing_rows_need_a_fund_value(world, collector, funds):
    record(world, receipt(row("EMPTY", "仅有涨幅", zdf=1)))
    if funds is not None:
        record(world, receipt(row("OBSERVED", "已收资金", **funds)))
        collector.replies = [CONCEPT_RECEIPT]
        expected = ["/hibk/gnbk/"]
    else:
        expected = ["/hibk/zjhhy/", "/hibk/gnbk/"]
    for _ in expected:
        assert collector.tick() == "recorded"
    assert collector.tick() == "no_work"
    assert collector.calls == expected
    industry = by_code(get(world, "industry"))
    assert industry["EMPTY"]["net_inflow"] is None
    if funds is None:
        assert industry["SYN-A"]["net_inflow"] == "20.25"


def test_collection_confirmed_no_money_receipt_never_resends(world, collector):
    collector.replies = [receipt(row("EMPTY", "仅有涨幅", zdf=1)), CONCEPT_RECEIPT]
    assert [collector.tick(), collector.tick(), collector.tick()] == [
        "no_fund_fields", "recorded", "already_attempted"
    ]
    assert collector.calls == ["/hibk/zjhhy/", "/hibk/gnbk/"]
    assert get(world, "industry")["items"] == []


def test_collection_cli_and_shared_lease(world, collector, monkeypatch):
    from app.cli import sector_close as cli

    settings = Settings(_env_file=None, app_env="test", database_url=world.engine.url.render_as_string())
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "engine_for", lambda *_a, **_k: world.engine)
    monkeypatch.setattr(cli, "_now", lambda: world.clock.now)
    monkeypatch.setattr(egress, "install_guard", lambda: None)  # In-process test socket guard already active.
    assert cli.main([]) == 0
    assert cli.main(["--replay-day", str(DAY)]) == 1
    with egress.single_egress(world.engine) as held:
        assert held is not None
        assert cli.main(["--run-one"]) == 1
    assert collector.calls == []
    assert cli.main(["--run-one"]) == 0
    assert collector.tick() == "recorded"
    assert cli.main(["--replay-day", str(DAY)]) == 0
    assert len(collector.calls) == 2


def test_replay_after_midnight_and_foreign_licence(world, collector, monkeypatch):
    original = sector_close.record_sector_fund_flows
    def fail(*_args, **_kwargs):
        raise RuntimeError("stop at projection")
    monkeypatch.setattr(sector_close, "record_sector_fund_flows", fail)
    with pytest.raises(RuntimeError, match="stop at projection"):
        collector.tick()
    monkeypatch.setattr(sector_close, "record_sector_fund_flows", original)
    later = at("2026-12-04T09:00:00")
    other = Grant(OTHER, OTHERS, 2, "other")
    own = collector.grant
    collector.grant = other
    assert sector_close.replay_received(world.engine, DAY, later)["industry"] == "no_receipt"
    collector.grant = own
    assert sector_close.replay_received(world.engine, DAY, later)["industry"] == "recorded"
    assert sector_close.replay_received(world.engine, DAY, later)["industry"] == "done"
    assert collector.calls == ["/hibk/zjhhy/"]


def test_replay_projects_legacy_attempt_id_and_historical_receipt(world, collector):
    attempt = sector_close._key(collector.grant, DAY, INDUSTRY)
    endpoint = flows.ENDPOINTS[INDUSTRY]
    received = at("2026-12-03T15:45:00")
    with world.engine.begin() as conn:
        conn.execute(sector_close.calls.insert().values(
            id=attempt, requested_at=at("2026-12-03T15:40:05"),
            requester=sector_close.REQUESTER, priority="P1", endpoint_key=endpoint,
            licence_id=LICENCE, status="queued", http_status=200,
        ))
        conn.execute(raw_payloads.insert().values(
            id=attempt, request_id=attempt, endpoint=endpoint, status="200", fetched_at=received,
            params_hash=hashlib.sha256(str(attempt).encode()).hexdigest(), body=INDUSTRY_RECEIPT,
            body_hash=hashlib.sha256(INDUSTRY_RECEIPT.encode()).hexdigest(),
        ))
    assert sector_close.replay_received(world.engine, DAY, received)["industry"] == "recorded"
    assert collector.calls == []
    (finished,) = _sector_requests(world)
    assert (finished["id"], finished["status"], finished["finished_at"]) == (attempt, "done", received)


def codes(body: dict[str, Any]) -> list[str]:
    return [item["sector_code"] for item in body["items"]]


def test_one_industry_and_a_same_named_concept_are_written_then_served(
    world: SimpleNamespace,
) -> None:
    assert record(world, INDUSTRY_RECEIPT) == flows.Recorded(3, 0, 0, (DAY,))
    assert record(world, CONCEPT_RECEIPT, kind=CONCEPT) == flows.Recorded(1, 0, 0, (DAY,))
    # Same name, two kinds: kept apart by kind and by the sector's own identifier.
    assert {(r[0], r[1], r[2], r[4]) for r in stored(world)} == {
        ("industry", DAY, "SYN-A", 0), ("industry", DAY, "SYN-B", 0),
        ("industry", DAY, "SYN-C", 0), ("concept", DAY, "SYN-K", 0),
    }
    assert all(r[3] == LICENCE for r in stored(world))

    body = get(world, "industry")
    assert set(body) == SERVED_KEYS
    assert (body["kind"], body["taxonomy"], body["trade_date"]) == ("industry", "csrc", "2026-12-03")
    assert body["data_status"] == "partial"
    assert body["sources"] == [
        {"provider": "mairui", "endpoint": "/hibk/zjhhy", "fetched_at": "2026-12-03T15:45:00+08:00"}
    ]
    assert body["data_as_of"] == "2026-12-03T15:40:02+08:00"
    assert body["query_as_of"] == "2026-12-03T16:00:00+08:00"
    assert [gap | {"key": gap["key"].replace("industry", "{kind}")} for gap in body["gaps"]] == [MAIN_NET_GAP]
    assert codes(body) == ["SYN-A", "SYN-B", "SYN-C"], "main_net_desc falls back to inflow descending"
    items = by_code(body)
    # Reported numbers come back exactly as received; what the source does not carry stays null.
    assert items["SYN-A"] == {
        "sector_code": "SYN-A", "name": "合成同名板块", "change_pct": "1.5",
        "main_net": None, "amount": None, "up_count": None, "down_count": None,
        "leader": {"security_code": "999991.SH", "name": "合成甲", "change_pct": None},
        "net_inflow": "20.25", "net_inflow_pct": "40.1", "inflow": "50.5", "outflow": "30.25",
        "received_at": "2026-12-03T15:45:00+08:00", "is_revision": False,
    }
    zero = items["SYN-B"]
    assert (zero["net_inflow"], zero["inflow"], zero["outflow"], zero["change_pct"]) == (
        "0", "0", "0", "2.5"
    )
    missing = items["SYN-C"]
    assert (missing["net_inflow"], missing["inflow"], missing["outflow"]) == (
        "123456789.123456789", None, None
    )
    assert (missing["change_pct"], missing["leader"], missing["net_inflow_pct"]) == ("-2.25", None, None)

    concept = get(world, "concept")
    assert (concept["kind"], concept["taxonomy"], concept["trade_date"]) == ("concept", None, "2026-12-03")
    assert concept["sources"] == [
        {"provider": "mairui", "endpoint": "/hibk/gnbk", "fetched_at": "2026-12-03T15:45:00+08:00"}
    ]
    assert codes(concept) == ["SYN-K"]
    assert by_code(concept)["SYN-K"]["name"] == "合成同名板块"
    assert by_code(concept)["SYN-K"]["net_inflow"] == "400.25"
    # Serving reads only: the GETs above left the stored rows untouched.
    assert len(stored(world)) == 4


def test_sort_and_limit_keep_the_published_parameters(world: SimpleNamespace) -> None:
    record(world, INDUSTRY_RECEIPT)
    assert codes(get(world, "industry", sort="change_pct_desc")) == ["SYN-B", "SYN-A", "SYN-C"]
    assert codes(get(world, "industry", sort="change_pct_asc")) == ["SYN-C", "SYN-A", "SYN-B"]
    assert codes(get(world, "industry", sort="main_net_asc")) == ["SYN-B", "SYN-A", "SYN-C"]
    assert codes(get(world, "industry", sort="change_pct_desc", limit=2)) == ["SYN-B", "SYN-A"]
    assert codes(get(world, "industry", limit=1)) == ["SYN-A"]


def test_replaying_a_received_response_writes_nothing(world: SimpleNamespace) -> None:
    record(world, INDUSTRY_RECEIPT)
    before = stored(world)
    assert record(world, INDUSTRY_RECEIPT, when="2026-12-03T16:30:00") == flows.Recorded(0, 0, 3, (DAY,))
    assert record(world, INDUSTRY_RECEIPT, when="2026-12-03T18:00:00") == flows.Recorded(0, 0, 3, (DAY,))
    assert stored(world) == before
    # The vendor not having updated yet repeats yesterday's content under today's arrival time.
    stale = receipt(row("SYN-A", "合成同名板块", zdf=1.5, lrzj=50.5, lczj=30.25, jlr=20.25, jlrl=40.1,
                        lzgmc="合成甲", lzgdm="999991.SH"))
    assert record(world, stale, when="2026-12-04T15:45:00") == flows.Recorded(0, 0, 1, (DAY,))
    assert stored(world) == before
    world.clock.now = at("2026-12-04T16:00:00")
    body = get(world, "industry")
    assert body["trade_date"] == "2026-12-03"
    assert [(gap["key"], gap["reason"]) for gap in body["gaps"]] == [
        ("sector_flows.industry.main_net", "no_source"),
        ("sector_flows.industry.2026-12-04", "not_yet_published"),
    ]
    assert by_code(body)["SYN-A"]["received_at"] == "2026-12-03T15:45:00+08:00"


def test_late_revision_keeps_the_value_at_the_earlier_cutoff(world: SimpleNamespace) -> None:
    first = receipt(row("SYN-A", "合成板块", zdf=1.0, lrzj=100, lczj=40, jlr=60, jlrl=60))
    record(world, first)
    world.clock.now = at("2026-12-03T16:00:00")
    early = get(world, "industry")
    assert by_code(early)["SYN-A"]["net_inflow"] == "60"
    assert by_code(early)["SYN-A"]["is_revision"] is False

    changed = receipt(row("SYN-A", "合成板块", t="2026-12-0318:00:00", zdf=1.2, lrzj=150, lczj=40,
                          jlr=110, jlrl=73.33))
    assert record(world, changed, when="2026-12-03T18:05:00") == flows.Recorded(0, 1, 0, (DAY,))
    world.clock.now = at("2026-12-03T18:30:00")
    late = get(world, "industry")
    item = by_code(late)["SYN-A"]
    assert (item["net_inflow"], item["is_revision"], item["received_at"]) == (
        "110", True, "2026-12-03T18:05:00+08:00"
    )
    # Reading as of the earlier cutoff again still gives the value it had then.
    world.clock.now = at("2026-12-03T16:00:00")
    assert by_code(get(world, "industry"))["SYN-A"] == by_code(early)["SYN-A"]
    rows = [r for r in stored(world) if r[2] == "SYN-A"]
    assert [(r[4], r[5], r[6], str(r[7])) for r in rows] == [
        (0, at("2026-12-03T15:45:00"), at("2026-12-03T15:45:00"), "60"),
        (1, at("2026-12-03T18:05:00"), at("2026-12-03T15:45:00"), "110"),
    ]

    # Intraday on the next trading day the previous day's version is what is served.
    world.clock.now = at("2026-12-04T10:00:00")
    intraday = get(world, "industry")
    assert (intraday["trade_date"], by_code(intraday)["SYN-A"]["net_inflow"]) == ("2026-12-03", "110")
    # A revision received intraday with a server time before 15:40 belongs to the previous open day.
    morning = receipt(row("SYN-A", "合成板块", t="2026-12-0410:00:00", zdf=1.2, lrzj=150, lczj=40,
                          jlr=111, jlrl=74))
    assert record(world, morning, when="2026-12-04T10:05:00") == flows.Recorded(0, 1, 0, (DAY,))
    # Still at 10:00 (before the 10:05 arrival): no lookahead, keeps 110.
    assert by_code(get(world, "industry"))["SYN-A"]["net_inflow"] == "110"
    world.clock.now = at("2026-12-04T10:05:00")
    assert by_code(get(world, "industry"))["SYN-A"]["net_inflow"] == "111"
    # Over the weekend the same previous trading day is still the one served.
    world.clock.now = at("2026-12-05T12:00:00")
    assert get(world, "industry")["trade_date"] == "2026-12-03"
    assert get(world, "industry")["gaps"][1]["key"] == "sector_flows.industry.2026-12-04"


def test_data_of_another_licence_is_invisible(world: SimpleNamespace) -> None:
    record(world, INDUSTRY_RECEIPT)
    record(world, CONCEPT_RECEIPT, kind=CONCEPT, licence=OTHERS)
    # The other user has only concept data: industry stays unavailable and never sees owner's rows.
    world.client.cookies.set(SESSION_COOKIE, "b")
    other_industry = get(world, "industry")
    assert (other_industry["items"], other_industry["sources"], other_industry["trade_date"]) == (
        [], [], None
    )
    assert (other_industry["data_status"], other_industry["data_as_of"]) == ("unavailable", None)
    assert [(gap["key"], gap["reason"]) for gap in other_industry["gaps"]] == [
        ("sector_flows.industry", "no_source")
    ]
    assert codes(get(world, "concept")) == ["SYN-K"]
    # Owner has only industry data: concept stays unavailable and never sees the other user's rows.
    world.client.cookies.set(SESSION_COOKIE, "a")
    owner_concept = get(world, "concept")
    assert (owner_concept["items"], owner_concept["sources"], owner_concept["trade_date"]) == (
        [], [], None
    )
    assert (owner_concept["data_status"], owner_concept["data_as_of"]) == ("unavailable", None)
    assert [(gap["key"], gap["reason"]) for gap in owner_concept["gaps"]] == [
        ("sector_flows.concept", "no_source")
    ]
    assert codes(get(world, "industry")) == ["SYN-A", "SYN-B", "SYN-C"]


def test_rows_under_an_unusable_licence_are_not_served(world: SimpleNamespace) -> None:
    record(world, INDUSTRY_RECEIPT, licence=IDLE_LICENCE)
    world.client.cookies.set(SESSION_COOKIE, "c")
    body = get(world, "industry")
    assert set(body) == SERVED_KEYS - {"query_as_of"}, "the empty state keeps its eight keys"
    assert (body["items"], body["sources"], body["trade_date"]) == ([], [], None)
    assert (body["data_status"], body["data_as_of"]) == ("unavailable", None)
    assert [(gap["key"], gap["reason"], gap["message"]) for gap in body["gaps"]] == [
        ("sector_flows.industry", "data_licence_unavailable", "本人数据证书不可用")
    ]


def test_a_kind_never_obtained_keeps_the_published_empty_state(world: SimpleNamespace) -> None:
    record(world, INDUSTRY_RECEIPT)
    body = get(world, "concept")
    assert set(body) == SERVED_KEYS - {"query_as_of"}
    assert (body["kind"], body["taxonomy"], body["trade_date"]) == ("concept", None, None)
    assert (body["items"], body["sources"]) == ([], [])
    assert (body["data_status"], body["data_as_of"]) == ("unavailable", None)
    assert [(gap["key"], gap["reason"], gap["message"]) for gap in body["gaps"]] == [
        ("sector_flows.concept", "no_source", "本人板块资金缓存尚无可用读取源")
    ]


@pytest.mark.parametrize(
    ("body", "when", "code"),
    [
        ("not json", "2026-12-03T15:45:00", "receipt_not_json"),
        ('{"data": []}', "2026-12-03T15:45:00", "receipt_not_a_list"),
        ("[1]", "2026-12-03T15:45:00", "row_not_an_object"),
        (receipt({"t": "2026-12-0315:40:02", "mc": "合成"}), "2026-12-03T15:45:00", "row_identity_missing"),
        (receipt(row("SYN-A", "合成一"), row("SYN-A", "合成二")), "2026-12-03T15:45:00", "row_code_repeated"),
        (receipt(row("SYN-A", "合成", t="2026-12-03")), "2026-12-03T15:45:00", "vendor_update_time_invalid"),
        # A valid row followed by a bad one: the whole receipt is refused, nothing is written.
        (receipt(row("SYN-A", "合成"), {"t": "bad", "mc": "合成二", "dm": "SYN-B"}),
         "2026-12-03T15:45:00", "vendor_update_time_invalid"),
        # The calendar ends on 2026-12-24, so a later arrival cannot be qualified.
        (receipt(row("SYN-A", "合成", t="2027-01-0515:40:02")),
         "2027-01-05T15:45:00", "no_qualified_trade_date"),
    ],
)
def test_refused_receipts_write_nothing(
    world: SimpleNamespace, body: str, when: str, code: str
) -> None:
    with pytest.raises(flows.SectorFlowReceiptError, match=code):
        record(world, body, when=when)
    assert stored(world) == []
    with pytest.raises(flows.SectorFlowReceiptError, match="fetched_at_without_timezone"):
        with world.engine.begin() as conn:
            flows.record_sector_fund_flows(
                conn, kind=INDUSTRY, licence_id=LICENCE, fetched_at=dt.datetime(2026, 12, 3, 15, 45),
                body=receipt(row("SYN-A", "合成")),
            )
    assert stored(world) == []


def test_rows_arriving_after_the_cutoff_are_invisible_until_then(world: SimpleNamespace) -> None:
    record(world, receipt(row("SYN-A", "合成")), when="2026-12-03T15:45:00")
    world.clock.now = at("2026-12-03T15:50:00")
    assert codes(get(world, "industry")) == ["SYN-A"]
    world.clock.now = at("2026-12-03T15:39:00")
    body = get(world, "industry")
    assert (body["items"], body["data_status"]) == ([], "unavailable")


def _sector_flows_downgrade_step() -> MigrationStep:
    script = script_directory()
    revision = script.get_revision("0054")
    assert revision is not None
    return MigrationStep.downgrade_from_script(script.revision_map, revision)


def test_downgrade_0054_requires_tx_lock_and_read_committed(isolated_pg: Any) -> None:
    with isolated_pg.connect() as conn:
        assert not conn.in_transaction()
        with pytest.raises(MigrationLineageError) as refused:
            require_safe_downgrade(conn, [_sector_flows_downgrade_step()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0054: migration transaction required"
        assert not conn.in_transaction()

    with isolated_pg.begin() as reader, isolated_pg.connect() as migration:
        # Hold ACCESS SHARE until the guard's ACCESS EXCLUSIVE lock request times out.
        assert reader.execute(select(sector_fund_flows).limit(1)).first() is None
        with pytest.raises(MigrationLineageError) as refused, migration.begin():
            migration.execute(text("SET LOCAL lock_timeout = '100ms'"))
            require_safe_downgrade(migration, [_sector_flows_downgrade_step()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0054: sector fund flows check failed"
        assert refused.value.__cause__ is None and refused.value.__suppress_context__

    with isolated_pg.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with pytest.raises(MigrationLineageError) as refused, conn.begin():
            require_safe_downgrade(conn, [_sector_flows_downgrade_step()])
        assert str(refused.value) == (
            "UNSAFE_DOWNGRADE_0054: sector fund flows table is not provably empty; keep 0054"
        )


def test_downgrade_0054_preserves_nonempty_rows_and_allows_empty_roundtrip(
    world: SimpleNamespace,
) -> None:
    cfg = _migration_config(world.engine)
    # Empty table: 0054 -> 0053 -> 0054 succeeds cleanly.
    command.downgrade(cfg, "0053")
    with world.engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0053"
        assert conn.scalar(text("SELECT to_regclass('market.sector_fund_flows')")) is None
    command.upgrade(cfg, "0054")
    with world.engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0054"

    # Offline SQL cannot prove emptiness and must emit no DROP TABLE.
    cfg.output_buffer = StringIO()
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0054"):
        command.downgrade(cfg, "0054:0053", sql=True)
    assert "DROP TABLE" not in cfg.output_buffer.getvalue()

    # Non-empty table (industry + concept): any downgrade removing 0054 fails closed and keeps rows.
    assert record(world, receipt(row("SYN-A", "合成同名板块", jlr=0, lrzj=100))) == flows.Recorded(
        1, 0, 0, (DAY,)
    )
    assert record(
        world, receipt(row("SYN-K", "合成同名板块", jlr=-50, lrzj=100)), kind=CONCEPT
    ) == flows.Recorded(1, 0, 0, (DAY,))
    before = stored(world)
    assert len(before) == 2
    for target in ("0053", "-1", "0052"):
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0054"):
            command.downgrade(cfg, target)
        with world.engine.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0054"
        assert stored(world) == before
