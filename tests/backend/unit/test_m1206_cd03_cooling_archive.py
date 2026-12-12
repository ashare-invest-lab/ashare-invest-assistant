"""CD-03 uses only fictional rows in the CD-02 fixture's disposable migrated PG database."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from decimal import Decimal
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import AsyncHTTPTransport, HTTPTransport, Response
from redis import Redis
from sqlalchemy import (
    Connection,
    CursorResult,
    Engine,
    Executable,
    Row,
    RowMapping,
    Table,
    bindparam,
    delete,
    event,
    insert,
    literal,
    select,
    text,
    update,
)
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlalchemy.sql.functions import Function
from sqlalchemy.sql.visitors import replacement_traverse

from app.db.tables.accounts import broker_position_snapshots, import_batches
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import (
    intraday_candidate_refs,
    signal_event_projections,
    signal_events,
    suggestion_threads,
    suggestions,
)
from app.db.tables.research import action_plans, plan_versions, watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import (
    candidate_signal_events,
    candidate_signals,
    non_executable_reasons,
    plan_draft_confirmations,
    plan_drafts,
    reason_status_events,
    user_restrictions,
)
from app.db.tables.strategy import (
    engine_policies,
    market_rule_versions,
    risk_events,
    strategies,
    strategy_instances,
    strategy_versions,
)
from app.ingest.owned_quotes import SCHEMA as QUOTE_SCHEMA
from app.plans import drafts, generation
from app.risk import events
from app.risk.evaluation import observation
from app.schemas.enums import Action, DataStatus
from app.signals import service
from app.signals.execution import condition as release_condition
from app.signals.models import MarketFacts
from app.suggestions.models import Conclusion
from app.workers import assembly
from tests.backend.unit import test_m1206_cd02_cooling_off as cd02
from tests.backend.unit.test_m1206_cd02_cooling_off import (
    API,
    CODE,
    _bj,
    _id,
    _stop_loss_control,
)

engine = cd02.engine
world = cd02.world

WATCHDOG = 10
BASE = _bj(2)
TABLES = (
    candidate_signals,
    non_executable_reasons,
    reason_status_events,
    candidate_signal_events,
    user_restrictions,
    suggestions,
    suggestion_threads,
    risk_events,
    data_snapshots,
)


@pytest.fixture(autouse=True)
def _isolated_pg_port(request: pytest.FixtureRequest) -> None:
    if "engine" in request.fixturenames:
        url = cd02._loopback_pg_url(os.environ.get("AIA_TEST_DATABASE_URL"))
        if url.port not in {5432, 55431, 55432}:
            pytest.skip("未执行，隔离 PG 仅允许回环地址的 5432、55431 或 55432 端口")


def contents(world: cd02.World, *tables: Table) -> list[Sequence[Row[Any]]]:
    with world.engine.connect() as conn:
        return [
            conn.execute(select(table).order_by(*table.primary_key)).all()
            for table in tables
        ]


class Batch:
    def __init__(self, world: cd02.World) -> None:
        self.world = world
        self.owner = world.owner(with_suggestion=False)
        self.account = self.owner.account
        self.user = self.owner.user
        self.rows: list[Conclusion] = []
        world.switch(True)
        with world.engine.begin() as conn:
            self.policy = conn.execute(
                insert(engine_policies)
                .values(version_no=1, config={"content_sha256": "synthetic"})
                .returning(*engine_policies.c)
            ).one()
            batch = _id(
                conn,
                import_batches,
                account_id=self.account,
                user_id=self.user,
                status="committed",
                kind="positions",
            )
            _id(
                conn,
                broker_position_snapshots,
                account_id=self.account,
                import_batch_id=batch,
                as_of=_bj(1),
                created_at=_bj(1),
                cash_balance=50000,
                cash_available=50000,
                version_no=1,
            )
            self.spec = conn.execute(
                select(strategy_versions.c.config)
                .join(
                    strategy_instances,
                    strategy_instances.c.strategy_version_id == strategy_versions.c.id,
                )
                .where(strategy_instances.c.id == self.owner.instance)
            ).scalar_one()
        self.versions = iter(sorted(uuid.uuid4() for _ in range(16)))

    def add(
        self,
        action: str = "buy",
        *,
        at: dt.datetime = BASE,
        stop: bool = False,
        code: str = CODE,
        connection: Connection | None = None,
        high_id: bool | None = None,
        valid_until: dt.datetime | None = None,
        feature_set_version: str | None = None,
    ) -> Conclusion:
        signal = self.world.signal(at).model_copy(update={"proposed_action": Action(action)})
        evidence = observation(
            "rc1.event_at:stop_loss", at.isoformat(), at, "synthetic"
        )
        signal = signal.model_copy(
            update={
                "security_code": code,
                "valid_until": valid_until,
                "feature_set_version": feature_set_version or signal.feature_set_version,
                "evidence": [*signal.evidence, evidence],
            }
        )
        facts = MarketFacts(
            price=Decimal(12),
            required_cash=Decimal(1200),
            is_suspended=False,
            list_days=100,
            limit_locked_up=False,
            limit_locked_down=False,
        )
        with (
            nullcontext(connection)
            if connection is not None
            else self.world.engine.begin()
        ) as conn:
            if not conn.scalar(
                select(securities.c.code).where(securities.c.code == code)
            ):
                conn.execute(
                    insert(securities).values(
                        code=code,
                        type="stock",
                        name="虚构证券",
                        exchange=code.rsplit(".", 1)[1],
                        board="main",
                        listing_status="listed",
                    )
                )
            if code != CODE and not conn.scalar(
                select(watchlist_items.c.id).where(
                    watchlist_items.c.user_id == self.user,
                    watchlist_items.c.security_code == code,
                )
            ):
                _id(conn, watchlist_items, user_id=self.user, security_code=code)
            label = "fictional_" + uuid.uuid4().hex
            template = _id(
                conn, strategies, key=label, name=label, owner_user_id=self.user
            )
            version = next(self.versions)
            conn.execute(
                insert(strategy_versions).values(
                    id=version,
                    strategy_id=template,
                    version_no=1,
                    config_hash=label,
                    config=self.spec,
                    lifecycle="published",
                    published_at=at,
                )
            )
            instance = _id(
                conn,
                strategy_instances,
                user_id=self.user,
                account_id=self.account,
                strategy_version_id=version,
                scope="account",
                horizon="short",
                origin="user",
                status="active",
                created_at=at,
            )
            if high_id is not None:
                while True:
                    identity = (
                        f"{self.user}:{instance}:{version}:{signal.snapshot_id}:{code}"
                    )
                    if (
                        uuid.uuid5(uuid.NAMESPACE_URL, "tb74:" + identity).int >= 2**127
                    ) == high_id:
                        break
                    signal = signal.model_copy(update={"snapshot_id": uuid.uuid4()})
            items = {
                **service.snapshot_items(signal, facts),
                "engine_policy_version_no": 1,
                "content_sha256": "synthetic",
                "risk_account_id": str(self.account),
            }
            if stop:
                items["risk_control_evaluation"] = [_stop_loss_control([evidence.id])]
            assembly.persist(conn, self.user, signal.snapshot_id, items, at)
            sid = None
            if action in {"buy", "sell"}:
                sid = service.write_candidate(
                    conn,
                    user_id=self.user,
                    instance_id=instance,
                    content=signal,
                    facts=facts,
                    market_rules=self.world.settings.business.market_rules,
                    same_template_cooldown_days=0,
                )["id"]
                assert sid
            row = Conclusion.model_validate(
                {
                    "strategy_version_id": version,
                    "strategy_key": label,
                    "strategy_name": label,
                    "version_no": 1,
                    "instance_id": instance,
                    "horizon": "short",
                    "lifecycle": "published",
                    "state": "entry_ok" if sid else "hold_ok",
                    "signal": signal,
                    "candidate_signal_id": sid,
                    "priority_weight": "1",
                    "priority_downweighted": False,
                    "dimension_views": [],
                    "reasons": [],
                    "confidence_components": {
                        "data_completeness": 1,
                        "dimension_agreement": None,
                        "condition_margin": None,
                        "margin_rules": [],
                    },
                }
            )
        self.rows.append(row)
        return row

    def archive(self, rows: list[Conclusion] | None = None, **kwargs: Any) -> dict[str, Any]:
        rows = self.rows if rows is None else rows
        with self.world.engine.begin() as conn:
            return assembly.archive_conclusions(
                conn,
                self.user,
                rows[0].signal.security_code if rows else CODE,
                rows,
                self.policy,
                settings=self.world.settings,
                **kwargs,
            )

    def restrict(
        self,
        until: dt.datetime | None,
        *,
        code: str = CODE,
        at: dt.datetime = BASE,
        owner: uuid.UUID | None = None,
    ) -> uuid.UUID:
        with self.world.engine.begin() as conn:
            return _id(
                conn,
                user_restrictions,
                user_id=owner or self.user,
                kind="cooling_off",
                target_type="security",
                target_id=code,
                created_at=at,
                until=until,
            )

    def schedule(self, at: dt.datetime) -> list[uuid.UUID]:
        with self.world.engine.begin() as conn:
            return service.release_due_schedule_reasons(conn, user_id=self.user, at=at)


@pytest.fixture
def batch(world):
    return Batch(world)


@pytest.mark.parametrize("mixed", [False, True])
def test_archive_first_view_and_retry_share_post_block_hash(batch, mixed):
    early = batch.add(at=_bj(1)) if mixed else None
    both = [batch.add(), batch.add()]
    batch.add("hold", stop=True)
    first = batch.archive()
    data = contents(batch.world, *TABLES)
    signals, reasons = data[:2]
    expected = {
        "status": "executable" if mixed else "blocked",
        "executable_signal_ids": [str(early.candidate_signal_id)] if early else [],
        "blocked_signal_ids": sorted(str(r.candidate_signal_id) for r in both),
        "reason_ids": sorted(str(r.id) for r in reasons),
    }
    assert first["changed"] and first["suggestion"]["executability"] == expected
    assert {s.id for s in signals if s.state == "blocked"} == {
        r.candidate_signal_id for r in both
    }
    assert sorted(r.signal_id for r in reasons if r.status == "active") == sorted(
        s.candidate_signal_id for s in both
    )
    (saved,), (thread,) = data[5:7]
    assert thread.current_suggestion_id == saved.id and saved.seq_no == 1
    assert saved.executability == expected
    body = saved.holding_context["suggestion_view"].copy()
    body.pop("snapshot_id")
    assert (
        hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == saved.holding_context["input_hash"]
    )
    client = batch.world.client(batch.owner)
    assert (
        client.get(f"/api/v1/suggestions/{saved.id}").json()["executability"]
        == expected
    )
    summary = client.get("/api/v1/suggestions").json()["items"][0]
    assert summary["executability_status"] == expected["status"]
    assert sorted(a["action"] for a in summary["actions"]) == sorted(
        r.signal.proposed_action for r in batch.rows
    )
    again = batch.archive()
    assert not again["changed"] and again["suggestion"]["id"] == str(saved.id)
    assert contents(batch.world, *TABLES) == data


@pytest.mark.parametrize("case", ["retained", "hold", "wait", "empty", "no-controls"])
def test_archive_only_new_bound_candidates_receive_cooling(batch, case):
    if case == "empty":
        before = contents(batch.world, *TABLES)
        with pytest.raises(ValueError, match="empty"):
            batch.archive([])
        assert contents(batch.world, *TABLES) == before
        return
    if case in {"hold", "wait"}:
        batch.add(case, stop=True)
        batch.archive()
        signals, reasons, restrictions = contents(
            batch.world, candidate_signals, non_executable_reasons, user_restrictions
        )
        assert not signals and not reasons and len(restrictions) == 1
        return
    row = batch.add()
    old = batch.archive()
    batch.restrict(_bj(8))
    before = contents(batch.world, candidate_signal_events)
    carry = uuid.UUID(old["suggestion"]["snapshot_id"]) if case == "retained" else None
    reply = batch.archive(carry_from_snapshot_id=carry)
    assert reply["suggestion"]["executability"]["blocked_signal_ids"] == (
        [] if carry else [str(row.candidate_signal_id)]
    )
    if carry:
        assert contents(batch.world, candidate_signal_events) == before


@pytest.mark.parametrize("reuse", [False, True])
def test_archive_risk_link_and_rollback_are_atomic(batch, reuse):
    buy = batch.add()
    stop = batch.add("hold", stop=True)
    if reuse:
        # An older, otherwise identical hold snapshot had no control evaluation.
        batch.restrict(_bj(13))
        older = stop.signal.model_copy(update={"snapshot_id": uuid.uuid4()})
        with batch.world.engine.begin() as conn:
            frozen = (
                conn.execute(
                    select(data_snapshots.c["items"]).where(
                        data_snapshots.c.id == stop.signal.snapshot_id
                    )
                )
                .scalar_one()
                .copy()
            )
            del frozen["risk_control_evaluation"]
            frozen["signal_input"] = older.model_dump(mode="json")
            assembly.persist(conn, batch.user, older.snapshot_id, frozen, BASE)
        prior = batch.archive([buy, stop.model_copy(update={"signal": older})])[
            "suggestion"
        ]["id"]
    before = contents(batch.world, *TABLES)

    def fault(*_):
        raise RuntimeError("injected final append failure")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(events, "append_projections", fault)
        with pytest.raises(RuntimeError, match="final append"):
            batch.archive()
    assert contents(batch.world, *TABLES) == before
    out = batch.archive()
    assert out["changed"] is (not reuse)
    if reuse:
        assert out["suggestion"]["id"] == prior
    (risk,), restrictions = contents(batch.world, risk_events, user_restrictions)
    assert (
        str(risk.suggestion_id)
        == risk.detail["payload"]["suggestion_id"]
        == out["suggestion"]["id"]
    )
    assert [
        str(r.source_risk_event_id) for r in restrictions if r.source_risk_event_id
    ] == [risk.detail["payload"]["id"]]


@pytest.mark.parametrize(
    "mode", ["schedule", "soft-delete", "UTC", "before", "indefinite"]
)
def test_schedule_then_old_archive_preserves_release_history(batch, mode):
    row = batch.add(code="999993.SH")
    deadline = None if mode == "indefinite" else _bj(8)
    rid = batch.restrict(deadline, code=row.signal.security_code)
    batch.archive()
    if mode == "soft-delete":
        batch.world.at = _bj(3)
        assert batch.world.client(batch.owner).delete(f"{API}/{rid}").status_code == 200
    else:
        at = _bj(8).astimezone(dt.UTC) if mode == "UTC" else _bj(8)
        if mode == "before":
            at -= dt.timedelta(microseconds=1)
        assert len(batch.schedule(at)) == (mode in {"schedule", "UTC"})
    tables = (
        candidate_signals,
        candidate_signal_events,
        non_executable_reasons,
        reason_status_events,
    )
    before = contents(batch.world, *tables)
    expected = "blocked" if mode in {"before", "indefinite"} else "released"
    assert before[0][0].state == expected
    batch.archive()
    assert contents(batch.world, *tables) == before


def test_archive_refreshes_single_reason_to_live_union(batch):
    code = "999994.SH"
    batch.add(code=code)
    short = _bj(8)
    batch.restrict(short, code=code)
    batch.archive()
    history = contents(batch.world, candidate_signal_events, reason_status_events)
    ((original,),) = contents(batch.world, non_executable_reasons)
    batch.add("hold", code=code, stop=True)
    batch.archive()
    ((updated,),) = contents(batch.world, non_executable_reasons)
    expected = _bj(12, 15)
    assert updated.id == original.id and updated.next_check_at == expected
    assert dt.datetime.fromisoformat(updated.release_condition["at"]) == expected
    batch.restrict(_bj(3), code=code)
    with batch.world.engine.begin() as conn:
        conn.execute(
            update(non_executable_reasons).values(
                next_check_at=short,
                release_condition={
                    **updated.release_condition,
                    "at": expected.astimezone(dt.UTC).isoformat(),
                },
            )
        )
    batch.archive()
    ((fixed,),) = contents(batch.world, non_executable_reasons)
    assert fixed.id == original.id and fixed.next_check_at == expected
    assert {k: v for k, v in fixed.release_condition.items() if k != "at"} == {
        k: v for k, v in service.condition("COOLING_OFF").items() if k != "at"
    }
    batch.archive()
    assert (
        contents(batch.world, candidate_signal_events, reason_status_events) == history
    )


def test_cooling_off_rejects_manual_release(batch: Batch) -> None:
    sid = batch.add().candidate_signal_id
    deadline = _bj(8)
    batch.restrict(deadline)
    batch.archive()
    tables = (
        non_executable_reasons, candidate_signals, candidate_signal_events, reason_status_events
    )
    before = contents(batch.world, *tables)
    (reason,) = before[0]
    (signal,) = before[1]
    assert (reason.code, reason.status, reason.machine_checkable, reason.next_check_at) == (
        "COOLING_OFF", "active", True, deadline
    )
    assert (reason.signal_id, signal.id, signal.state) == (sid, sid, "blocked")

    response = batch.world.client(batch.owner).post(
        f"/api/v1/non-executable-reasons/{reason.id}/release",
        json={"confirm": True, "note": None},
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "REASON_NOT_MANUALLY_RELEASABLE"
    assert contents(batch.world, *tables) == before


@pytest.mark.parametrize("indefinite", [False, True], ids=["finite", "indefinite"])
def test_first_cooling_off_release_condition(batch: Batch, indefinite: bool) -> None:
    sid = batch.add().candidate_signal_id
    batch.restrict(_bj(3))
    expected = None if indefinite else _bj(8)
    batch.restrict(expected)
    batch.archive()

    ((reason,),) = contents(batch.world, non_executable_reasons)
    assert (reason.signal_id, reason.code, reason.status) == (sid, "COOLING_OFF", "active")
    condition = reason.release_condition
    assert condition["kind"] == "time"
    assert condition["check_on"] == ["schedule"]
    assert condition["machine_checkable"] is True
    assert reason.next_check_at == expected
    if expected is None:
        assert condition["at"] is None
    else:
        assert dt.datetime.fromisoformat(condition["at"]) == expected
    assert condition["expr"] is None
    assert condition["event"] is None
    assert condition["action"] is None


def test_delete_recomputes_finite_and_indefinite_deadlines(batch):
    batch.add()
    other = batch.world.owner(with_suggestion=False)
    batch.restrict(None, owner=other.user)
    batch.restrict(None, at=BASE + dt.timedelta(seconds=1))
    short, long = batch.restrict(_bj(8)), batch.restrict(_bj(12))
    batch.archive()
    ((r,),) = contents(batch.world, non_executable_reasons)
    inf = batch.restrict(None)
    batch.archive()
    assert batch.schedule(_bj(8)) == []
    batch.world.at = _bj(3)
    for restriction, expected in [(inf, _bj(12)), (long, _bj(8)), (short, None)]:
        ((before,),) = contents(batch.world, non_executable_reasons)
        if restriction == inf:
            assert (
                before.next_check_at is None and before.release_condition["at"] is None
            )
        out = batch.world.client(batch.owner).delete(f"{API}/{restriction}")
        assert out.status_code == 200
        state = out.json()["recheck"]
        assert state["remaining_reason_ids"] == ([str(r.id)] if expected else [])
        assert state["released_reason_ids"] == ([] if expected else [str(r.id)])
        ((after,),) = contents(batch.world, non_executable_reasons)
        if expected:
            assert (
                after.next_check_at
                == dt.datetime.fromisoformat(after.release_condition["at"])
                == expected
            )
        else:
            assert after.status == "released" and after.release_evidence[
                "restriction_id"
            ] == str(short)


def _draft(
    batch: Batch, at: dt.datetime = BASE, generated_at: dt.datetime | None = None,
    *, count: int = 2, valid_until: dt.datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any], TestClient]:
    """Seed fictional market inputs. Both generation and confirmation use the HTTP routes."""
    code = "999992.SH"
    deadline = valid_until or _bj(13, 15)
    rows = [batch.add(at=at, code=code, valid_until=deadline) for _ in range(count)]
    world = batch.world
    world.at = generated_at or at + dt.timedelta(minutes=2)

    class BusinessClock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return world.at.astimezone(tz)

    world.patch.setattr(
        drafts,
        "dt",
        SimpleNamespace(
            datetime=BusinessClock,
            UTC=dt.UTC,
            timedelta=dt.timedelta,
            timezone=dt.timezone,
        ),
    )
    observed = {
        key: observation(key, value, at, "synthetic")
        for key, value in [
            ("limit_down_price", 5),
            ("limit_up_price", 15),
            ("total_assets", 100000),
            ("security_value", 0),
        ]
    }
    world.patch.setattr(
        generation,
        "inputs",
        lambda *a, **kw: SimpleNamespace(
            context=SimpleNamespace(observations=observed)
        ),
    )
    with world.engine.begin() as conn:
        segment = world.settings.business.market_rules.segment_for(at.date())
        rules = segment.model_dump(mode="json")
        rules["fees"]["commission_rate_default_pct"] = "0.03"
        _id(
            conn,
            market_rule_versions,
            effective_from=at.date(),
            rules=rules,
            created_at=at,
        )
        licence = _id(
            conn,
            user_data_licences,
            user_id=batch.user,
            status="active",
            seal_key_version=1,
            ciphertext=b"",
            licence_hmac=b"",
            tier="free",
        )
        raw = {
            "schema_version": QUOTE_SCHEMA,
            "security_code": code,
            "price": "12",
            "data_as_of": at.isoformat(),
            "available_at": at.isoformat(),
            "expires_at": _bj(13, 15).isoformat(),
            "is_suspended": False,
            "adj_type": "none",
            "data_status": "fresh",
        }
        _id(
            conn,
            data_snapshots,
            user_id=batch.user,
            licence_id=licence,
            purpose="signal",
            created_at=at,
            items=raw,
            hash=hashlib.sha256(assembly.canonical(raw).encode()).hexdigest(),
        )
    client = world.client(batch.owner)
    response = client.post(
        "/api/v1/plan-drafts",
        json={"signal_ids": [str(r.candidate_signal_id) for r in rows]},
    )
    assert response.status_code == 201, response.json()
    draft = response.json()
    body = {
        "checklist_answers": [
            {"id": q["id"], "answer": "yes"} for q in draft["judgment_checklist"]
        ],
        "risk_ack": True,
        "chosen_qty": draft["qty_range"]["min"],
        "chosen_price": "12",
        "deviation_ack": True,
    }
    return draft, body, client


@pytest.mark.parametrize("driver", ["schedule", "delete"])
def test_pending_draft_confirms_after_last_cooling_release(batch, driver):
    draft, body, client = _draft(batch)
    url = f"/api/v1/plan-drafts/{draft['id']}"
    original = contents(batch.world, plan_drafts)
    rid = batch.restrict(_bj(8), code=draft["security_code"])
    batch.archive()
    response = client.post(url + "/confirm", json=body)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "SIGNAL_NOT_EXECUTABLE"
    reasons, plans = contents(batch.world, non_executable_reasons, action_plans)
    assert set(error["details"]["reason_ids"]) == {str(r.id) for r in reasons}
    assert plans == []
    batch.world.at = _bj(8)
    if driver == "schedule":
        assert set(batch.schedule(batch.world.at)) == {r.id for r in reasons}
    else:
        assert client.delete(f"{API}/{rid}").status_code == 200
    assert contents(batch.world, plan_drafts) == original
    states, history = contents(batch.world, candidate_signals, candidate_signal_events)
    assert [s.state for s in states] == ["drafted", "drafted"]
    for s in states:
        (block,) = [
            e for e in history if e.signal_id == s.id and e.to_state == "blocked"
        ]
        (resume,) = [
            e for e in history if e.signal_id == s.id and e.from_state == "blocked"
        ]
        assert block.detail["pending_draft_ids"] == [draft["id"]]
        assert resume.cause == "reason_released" and resume.detail[
            "interruption_ids"
        ] == [str(block.id)]
        response = client.get(f"/api/v1/candidate-signals/{s.id}/events")
        assert response.status_code == 200
        public = response.json()["items"]
        assert all(set(e) == {"id", "from", "to", "at", "cause"} for e in public)
        for saved in (block, resume):
            (item,) = [event for event in public if event["id"] == str(saved.id)]
            assert dt.datetime.fromisoformat(item["at"]) == saved.at
            assert item == {
                "id": str(saved.id),
                "from": saved.from_state,
                "to": saved.to_state,
                "at": item["at"],
                "cause": saved.cause,
            }
    first = client.post(url + "/confirm", json=body)
    again = client.post(url + "/confirm", json=body)
    assert (
        first.status_code == again.status_code == 201 and first.json() == again.json()
    )
    assert len(contents(batch.world, action_plans)[0]) == 1


@pytest.mark.parametrize(
    "case",
    [
        "discarded",
        "stale",
        "expired",
        "foreign",
        "terminal",
        "unmarked",
        "consumed",
        "multiple",
        "other-first",
        "cooling-first",
        "budget-last",
        "plan-last",
        "ambiguous",
        "open",
        "released",
    ],
)
def test_draft_resume_requires_same_live_binding_and_no_active_reason(batch, case):
    row = batch.add()
    sid = row.candidate_signal_id
    foreign = batch.world.owner(with_suggestion=False) if case == "foreign" else None
    with batch.world.engine.begin() as conn:

        def state():
            return service.owned_signal(conn, batch.user, sid, lock=True)

        def draft(owner):
            return _id(
                conn,
                plan_drafts,
                user_id=owner,
                security_code=CODE,
                action="buy",
                signal_ids=[sid],
                expires_at=_bj(9),
                created_at=BASE,
            )

        first = draft(foreign.user if foreign else batch.user)
        if case == "multiple":
            draft(batch.user)
        if case == "released":
            service.transition(conn, state(), "blocked", "executability_check", BASE)
            service.transition(conn, state(), "released", "reason_released", BASE)
        elif case != "open":
            service.transition(conn, state(), "drafted", "user", BASE)
        if case == "unmarked":
            # Legacy interrupted row without a paired event.
            conn.execute(
                update(candidate_signals)
                .where(candidate_signals.c.id == sid)
                .values(state="blocked")
            )
        if case == "consumed":
            service.transition(conn, state(), "blocked", "executability_check", BASE)
            conn.execute(
                update(plan_drafts)
                .where(plan_drafts.c.id == first)
                .values(status="discarded")
            )
            service.release_last_reason(conn, state(), BASE)
            assert state().state == "released"
        if case == "budget-last":
            from app.plans import budgets

            budgets.block(conn, batch.user, [state()], [], BASE)
        if case == "plan-last":
            condition = {
                "kind": "event",
                "event": "plan.closed",
                "at": None,
                "check_on": ["plan_change"],
                "human_text": "虚构同向计划结束",
                "machine_checkable": True,
            }
            service.add_reason(
                conn,
                signal_id=sid,
                user_id=batch.user,
                snapshot_id=row.signal.snapshot_id,
                code="SAME_DIRECTION_PLAN_EXISTS",
                release=condition,
                evidence=[],
                at=BASE,
            )
            service.transition(conn, state(), "blocked", "executability_check", BASE)
        other = None
        if case in {"cooling-first", "other-first"}:
            other = service.add_reason(
                conn,
                signal_id=sid,
                user_id=batch.user,
                snapshot_id=row.signal.snapshot_id,
                code="LOSS_STREAK_PAUSE",
                release=service.condition("LOSS_STREAK_PAUSE"),
                evidence=[],
                at=BASE,
            )
            service.transition(conn, state(), "blocked", "executability_check", BASE)
    batch.restrict(_bj(8))
    batch.archive()
    with batch.world.engine.begin() as conn:
        if case in {"discarded", "stale", "multiple"}:
            conn.execute(
                update(plan_drafts)
                .where(plan_drafts.c.id == first)
                .values(status="stale" if case == "stale" else "discarded")
            )
        if case == "ambiguous":
            conn.execute(
                insert(candidate_signal_events).values(
                    id=uuid.uuid4(),
                    signal_id=sid,
                    from_state="drafted",
                    to_state="blocked",
                    cause="executability_check",
                    at=BASE,
                    detail={"pending_draft_ids": [str(first)]},
                )
            )
        if case == "terminal":
            service.transition(
                conn,
                service.owned_signal(conn, batch.user, sid, lock=True),
                "dismissed",
                "user",
                BASE,
            )

    def release_other():
        response = batch.world.client(batch.owner).post(
            f"/api/v1/non-executable-reasons/{other}/release",
            json={"confirm": True, "note": None},
        )
        assert response.status_code == 200, response.json()

    if case == "other-first":
        release_other()
        assert contents(batch.world, candidate_signals)[0][0].state == "blocked"
    batch.schedule(_bj(9) if case == "expired" else _bj(8))
    if case in {"budget-last", "plan-last", "cooling-first"}:
        # Replaying after a scheduled release cannot reattach its expired reason,
        # even though the other active reason kept state_changed_at at BASE.
        before = contents(batch.world, non_executable_reasons, candidate_signal_events)
        batch.archive()
        assert (
            contents(batch.world, non_executable_reasons, candidate_signal_events)
            == before
        )
    if case in {"budget-last", "plan-last"}:
        with batch.world.engine.begin() as conn:
            if case == "budget-last":
                from app.plans import budgets

                budgets.refresh_reasons(
                    conn,
                    batch.user,
                    [service.owned_signal(conn, batch.user, sid, lock=True)],
                    _bj(8),
                )
            else:
                from app.plans.service import release_closed_plan_reasons

                assert (
                    len(
                        release_closed_plan_reasons(
                            conn, batch.user, CODE, uuid.uuid4()
                        )
                    )
                    == 1
                )
    if case == "cooling-first":
        assert contents(batch.world, candidate_signals)[0][0].state == "blocked"
        release_other()
    states, plans, saved = contents(
        batch.world, candidate_signals, action_plans, plan_drafts
    )
    assert states[0].state == (
        "dismissed"
        if case == "terminal"
        else "drafted"
        if case
        in {"multiple", "other-first", "cooling-first", "budget-last", "plan-last"}
        else "released"
    )
    assert plans == [] and len(saved) == 1 + (case == "multiple")


def _wait_for(check: Callable[[], object]) -> None:
    end = time.monotonic() + WATCHDOG
    while not check():
        if time.monotonic() >= end:
            pytest.fail("database wait watchdog expired")
        time.sleep(0.01)


@contextmanager
def _watch_engine(engine, listener):
    def timeout(conn):
        conn.exec_driver_sql(f"SET LOCAL statement_timeout = '{WATCHDOG}s'")

    event.listen(engine, "begin", timeout)
    event.listen(engine, "after_cursor_execute", listener)
    try:
        yield
    finally:
        event.remove(engine, "after_cursor_execute", listener)
        event.remove(engine, "begin", timeout)


def serialize[A, B](
    batch: Batch,
    record_property: Callable[[str, object], None],
    first: Callable[[], A],
    second: Callable[[], B],
) -> tuple[A, B]:
    """Observe both real backend PIDs and their one-way owner lock dependency."""
    engine = batch.world.engine
    held, waiting, resume = Event(), Event(), Event()
    pids = {}
    waiter_context = None
    wait_started = 0.0

    def is_owner_lock(statement, parameters):
        return "pg_advisory_xact_lock" in statement and parameters.get("owner") == str(
            batch.user
        )

    def arriving(conn, cursor, statement, parameters, context, many):
        nonlocal waiter_context, wait_started
        if (
            held.is_set()
            and not waiting.is_set()
            and is_owner_lock(statement, parameters)
        ):
            pids["waiter"] = conn.connection.driver_connection.info.backend_pid
            waiter_context = context
            wait_started = time.monotonic()
            waiting.set()

    def acquired(conn, cursor, statement, parameters, context, many):
        if context is waiter_context:
            record_property(
                "owner_lock_wait_ms", (time.monotonic() - wait_started) * 1000
            )
        elif not held.is_set() and is_owner_lock(statement, parameters):
            pids["holder"] = conn.connection.driver_connection.info.backend_pid
            held.set()
            assert resume.wait(WATCHDOG)

    with _watch_engine(engine, acquired), ThreadPoolExecutor(max_workers=2) as pool:
        event.listen(engine, "before_cursor_execute", arriving)
        try:
            head = pool.submit(first)
            assert held.wait(WATCHDOG)
            tail = pool.submit(second)
            assert waiting.wait(WATCHDOG)
            assert pids["waiter"] != pids["holder"]
            with engine.connect() as observer:
                query = text("SELECT :holder=ANY(pg_blocking_pids(:waiter))")
                _wait_for(lambda: observer.scalar(query, pids))
        finally:
            resume.set()
            event.remove(engine, "before_cursor_execute", arriving)
        return head.result(WATCHDOG), tail.result(WATCHDOG)


def test_waiting_archive_uses_db_wall_clock_after_lock(batch):
    engine = batch.world.engine
    with engine.begin() as conn:
        now = conn.scalar(text("select clock_timestamp()"))
        day = now.astimezone(BASE.tzinfo).date() - dt.timedelta(days=1)
        at = dt.datetime.combine(day, dt.time(10), BASE.tzinfo)
        conn.execute(insert(trading_calendar).values(date=day, is_open=True))
    row = batch.add(at=at)
    started, proceed = Event(), Event()

    def archive():
        with engine.begin() as conn:
            pid, tx = conn.execute(
                text("SELECT pg_backend_pid(), transaction_timestamp()")
            ).one()
            stamps.append((pid, tx))
            started.set()
            assert proceed.wait(WATCHDOG)
            assembly.archive_conclusions(
                conn,
                batch.user,
                CODE,
                [row],
                batch.policy,
                settings=batch.world.settings,
            )
            return conn.scalar(text("select clock_timestamp()"))

    stamps = []
    with _watch_engine(engine, lambda *_: None), ThreadPoolExecutor(1) as pool:
        with engine.begin() as holder:
            service.owner_lock(holder, batch.user)
            future = pool.submit(archive)
            assert started.wait(WATCHDOG)
            pid, tx = stamps[0]
            until = holder.scalar(
                text("select clock_timestamp() + interval '350 milliseconds'")
            )
            _id(
                holder,
                user_restrictions,
                user_id=batch.user,
                kind="cooling_off",
                target_type="security",
                target_id=CODE,
                created_at=at,
                until=until,
            )
            proceed.set()
            _wait_for(
                lambda: holder.scalar(
                    text("SELECT pg_backend_pid()=ANY(pg_blocking_pids(:pid))"),
                    {"pid": pid},
                )
            )
            _wait_for(
                lambda: holder.scalar(
                    text("SELECT clock_timestamp() >= :until"), {"until": until}
                )
            )
        assert tx < until <= future.result(WATCHDOG)
    assert contents(batch.world, non_executable_reasons) == [[]]
    assert contents(batch.world, candidate_signals)[0][0].state == "open"


@pytest.mark.parametrize("order", ["archive-first", "schedule-first"])
def test_archive_vs_schedule_inverse_candidate_order(batch, order, record_property):
    pair = [batch.add(high_id=True), batch.add(high_id=False)]
    assert pair[0].candidate_signal_id > pair[1].candidate_signal_id
    stop = batch.add("hold", stop=True)
    other = [batch.add(code=c) for c in ("999992.SH", "999993.SH")]
    for row in other:
        batch.restrict(_bj(3), code=row.signal.security_code)
        batch.archive([row])

    def archive():
        return batch.archive([*pair, stop])

    def schedule():
        return batch.schedule(_bj(3))

    calls = (archive, schedule) if order == "archive-first" else (schedule, archive)
    with _business_sql(batch.world.engine) as log:
        serialize(batch, record_property, *calls)
    pids = list(dict.fromkeys(pid for pid, sql, _, _ in log if ",74)" in sql))
    assert len(pids) == 2
    archive_pid, schedule_pid = pids if order == "archive-first" else pids[::-1]
    archive_keys, _ = _first_keys([row for row in log if row[0] == archive_pid])
    schedule_keys, _ = _first_keys([row for row in log if row[0] == schedule_pid])
    assert archive_keys["candidate_signals"] == sorted((r.candidate_signal_id, BASE) for r in pair)
    scheduled = other + (pair if order == "archive-first" else [])
    assert schedule_keys["candidate_signals"] == sorted(
        (r.candidate_signal_id, BASE) for r in scheduled
    )
    assert "suggestions" not in schedule_keys and "suggestion_threads" not in schedule_keys
    states, reasons, history, threads, saved = contents(
        batch.world,
        candidate_signals,
        non_executable_reasons,
        reason_status_events,
        suggestion_threads,
        suggestions,
    )
    assert {s.id for s in states if s.state == "blocked"} == {
        r.candidate_signal_id for r in pair
    }
    assert {s.id for s in states if s.state == "released"} == {
        r.candidate_signal_id for r in other
    }
    assert len(history) == 6
    assert [r.next_check_at for r in reasons if r.status == "active"] == [
        _bj(12, 15)
    ] * 2
    assert {t.current_suggestion_id for t in threads} == {s.id for s in saved}
    assert not archive()["changed"]


@pytest.mark.parametrize("operation", ["post", "delete", "record", "worker"])
@pytest.mark.parametrize("first", [True, False], ids=["archive-first", "writer-first"])
def test_restriction_record_delete_and_archive_serialize(
    batch, operation, first, record_property
):
    row = batch.add(stop=True)
    foreign = batch.world.owner(with_suggestion=False)
    if operation == "worker":
        # Give the worker a real current suggestion before it races with a retry.
        batch.archive()
    manual = batch.restrict(_bj(13)) if operation == "delete" else None
    client = batch.world.client(batch.owner)

    def writer():
        if operation == "post":
            assert (
                client.post(
                    API,
                    json={
                        "kind": "cooling_off",
                        "target_type": "security",
                        "target_id": CODE,
                        "until": _bj(13).isoformat(),
                    },
                ).status_code
                == 201
            )
        elif operation == "delete":
            batch.world.at = _bj(3) if first else BASE
            assert client.delete(f"{API}/{manual}").status_code == 200
        elif operation == "record":
            from tests.backend.unit.test_m1206_cd02_cooling_off import Owner

            batch.world.record(
                Owner(batch.user, batch.account, row.instance_id),
                BASE.isoformat(),
                at=BASE,
            )
        else:
            batch.world.run(at=BASE)

    calls = (batch.archive, writer) if first else (writer, batch.archive)
    with _business_sql(batch.world.engine) as log:
        serialize(batch, record_property, *calls)
    pids = list(dict.fromkeys(pid for pid, sql, _, _ in log if ",74)" in sql))
    assert len(pids) == 2
    writer_pid = pids[int(first)]
    writer_keys, _ = _first_keys([entry for entry in log if entry[0] == writer_pid])
    if operation != "delete":
        assert "candidate_signals" not in writer_keys and "plan_drafts" not in writer_keys
    else:
        assert writer_keys.get("candidate_signals", []) == (
            [(row.candidate_signal_id, BASE)] if first else []
        )
    reasons, restrictions = contents(
        batch.world, non_executable_reasons, user_restrictions
    )
    assert len(reasons) == 1 and reasons[0].status == "active"
    assert len([r for r in restrictions if r.source_risk_event_id]) == 1
    assert all(r.user_id != foreign.user for r in restrictions)
    if manual:
        assert next(r for r in restrictions if r.id == manual).removed_at is not None
        assert reasons[0].next_check_at == _bj(12, 15)
    if operation == "post":
        batch.archive()
        ((refreshed,),) = contents(batch.world, non_executable_reasons)
        assert refreshed.id == reasons[0].id and refreshed.next_check_at == _bj(13)


@pytest.mark.parametrize("operation", ["release", "schedule", "archive", "discard"])
@pytest.mark.parametrize("confirm_first", [True, False])
def test_draft_confirm_vs_cooling_release_serializes(
    batch, operation, confirm_first, record_property
):
    draft, body, client = _draft(batch)
    url = f"/api/v1/plan-drafts/{draft['id']}"
    if operation != "discard":
        batch.restrict(_bj(8), code=draft["security_code"])
    if operation in {"release", "schedule"}:
        batch.archive()
    if operation == "schedule":
        batch.world.at = _bj(8)

    # HTTP checks still see the live restriction until the competing explicit DELETE commits.
    reason_ids = {r.id for r in contents(batch.world, non_executable_reasons)[0]}
    signal_ids = {uuid.UUID(i) for i in draft["signal_ids"]}
    assert len(signal_ids) == 2
    assert signal_ids == {r.candidate_signal_id for r in batch.rows}

    def cooling_bindings(rows, status):
        bindings = {}
        for sid in signal_ids:
            owned = [r for r in rows if r.user_id == batch.user and r.signal_id == sid
                     and r.code == "COOLING_OFF"]
            assert len(owned) == 1
            assert owned[0].status == status
            bindings[sid] = owned[0].id
        assert len(set(bindings.values())) == 2
        return bindings

    initial = contents(batch.world, non_executable_reasons)[0]
    if operation in {"schedule", "release"}:
        original = cooling_bindings(initial, "active")
    else:
        assert initial == []
    confirmed_body = {}

    def confirm():
        response = client.post(url + "/confirm", json=body)
        confirmed_body.update(response.json())
        return response.status_code

    def other():
        if operation == "schedule":
            return batch.schedule(batch.world.at)
        if operation == "release":
            ((r,),) = contents(batch.world, user_restrictions)
            response = client.delete(f"{API}/{r.id}")
            assert response.status_code == 200
            return response.json()
        if operation == "discard":
            response = client.post(url + "/discard", json={})
            assert response.status_code == (409 if confirm_first else 200)
            return response.json()
        if confirm_first:
            # A fresh archive of a confirmed candidate retains its original terminal guard.
            with pytest.raises(ValueError, match="terminal") as error:
                batch.archive()
            return str(error.value)
        return batch.archive()

    calls = (confirm, other) if confirm_first else (other, confirm)
    result = serialize(batch, record_property, *calls)
    expected = (
        201
        if operation == "schedule" or (operation == "release") != confirm_first
        else 409
    )
    assert result[0 if confirm_first else 1] == expected
    plans, confirmations = contents(batch.world, action_plans, plan_draft_confirmations)
    assert len(plans) == len(confirmations) == int(expected == 201)
    peer = result[1 if confirm_first else 0]
    (stored,), states, reasons = contents(
        batch.world, plan_drafts, candidate_signals, non_executable_reasons
    )
    if expected == 201:
        assert confirmed_body == {"plan_id": str(plans[0].id), "plan_version_no": 1}
        assert stored.status == "confirmed"
    else:
        assert confirmed_body["error"]["code"] == (
            "INVALID_STATE_TRANSITION"
            if operation == "discard"
            else "SIGNAL_NOT_EXECUTABLE"
        )
    if operation == "release":
        ((restriction,),) = contents(batch.world, user_restrictions)
        assert restriction.removed_at is not None
        assert peer["id"] == str(restriction.id) and peer["status"] == "removed"
        assert set(peer["recheck"]["released_reason_ids"]) == {
            str(i) for i in reason_ids
        }
        assert all(r.status == "released" for r in reasons)
        if confirm_first:
            assert stored.status == "pending" and {s.state for s in states} == {
                "drafted"
            }
    elif operation == "schedule":
        assert set(peer) == (set() if confirm_first else reason_ids)
        assert all(r.status == "released" for r in reasons)
    elif operation == "discard":
        if confirm_first:
            assert peer["error"]["code"] == "INVALID_STATE_TRANSITION"
        else:
            assert (
                peer["id"] == draft["id"]
                and peer["status"] == stored.status == "discarded"
            )
    elif confirm_first:
        assert peer == "suggestion_candidate_mismatch_or_terminal"
        assert contents(batch.world, suggestions) == [[]]
    else:
        ((saved,),) = contents(batch.world, suggestions)
        assert peer["changed"] and peer["suggestion"]["id"] == str(saved.id)
        assert saved.executability["status"] == "blocked"
        assert stored.status == "pending" and {s.state for s in states} == {"blocked"}
    if operation in {"release", "schedule"}:
        assert cooling_bindings(reasons, "released") == original
        ids = sorted(str(i) for i in original.values())
        if operation == "release":
            assert sorted(peer["recheck"]["released_reason_ids"]) == ids
        else:
            assert sorted(map(str, peer)) == ([] if confirm_first else ids)
    elif operation == "archive" and not confirm_first:
        ids = sorted(str(i) for i in cooling_bindings(reasons, "active").values())
        execution = peer["suggestion"]["executability"]
        assert execution["blocked_signal_ids"] == sorted(map(str, signal_ids))
        assert execution["reason_ids"] == ids
    if expected == 409 and operation != "discard":
        assert confirmed_body["error"]["details"]["reason_ids"] == ids
        assert stored.status == "pending" and plans == confirmations == []
    if plans:
        assert confirmations[0].plan_id == plans[0].id
        assert (
            plans[0].user_id == batch.user
            and str(confirmations[0].draft_id) == draft["id"]
        )


def test_daily_prelocks_shared_securities_and_bounds_lock_batches(batch):
    """Reverse discovery order in the actual daily transaction, including a full lock group."""
    from app.signals.locks import LOCK_BATCH
    from app.workers import daily

    codes = ["999993.SH", "999992.SH", CODE]
    for code in codes:
        batch.add(code=code)
    with batch.world.engine.begin() as conn:
        conn.execute(
            insert(user_restrictions),
            [
                {
                    "id": uuid.uuid4(),
                    "user_id": batch.user,
                    "kind": "cooling_off",
                    "target_type": "security",
                    "target_id": CODE,
                    "created_at": BASE,
                    "until": _bj(3),
                }
                for _ in range(LOCK_BATCH + 1)
            ],
        )
    sizes = []
    masters = []
    row_locks = []

    def observe(conn, cursor, statement, parameters, context, many):
        if " FOR " in statement and " OF " in statement:
            row_locks.append(statement.rsplit(" FOR ", 1)[-1])
        if "FOR UPDATE OF user_restrictions" in statement:
            sizes.append(cursor.rowcount)
        if "FOR SHARE OF securities" in statement:
            assert "ORDER BY market.securities.code" in statement
            masters.append(cursor.rowcount)

    # No daily market cache is needed for discovering and locking the complete owner scope.
    batch.world.patch.setattr(
        daily, "daily_bars_ready", lambda *_: (False, ["synthetic_empty_cache"])
    )
    cfg = batch.world.settings.model_copy(update={"daily_bars_source": "fake"})
    with _watch_engine(batch.world.engine, observe), batch.world.engine.begin() as conn:
        daily.analyze(conn, cfg, batch.user, BASE.date(), "user", batch.policy)
    assert masters == [len(codes)] and sizes == [LOCK_BATCH, 1]
    assert row_locks[:5] == [
        "SHARE OF users",
        "SHARE OF securities",
        "UPDATE OF strategy_instances",
        "UPDATE OF accounts",
        "SHARE OF strategy_versions",
    ]


@pytest.mark.parametrize(
    "case", ["valid", "deadline-equal", "candidate-expired", "terminal"]
)
def test_late_archive_checks_locked_lifecycle_time(batch, case):
    row = batch.add(valid_until=_bj(8) if case == "candidate-expired" else None)
    changed = _bj(8)
    with batch.world.engine.begin() as conn:
        signal = service.owned_signal(
            conn, batch.user, row.candidate_signal_id, lock=True
        )
        service.transition(
            conn,
            signal,
            "dismissed" if case == "terminal" else "drafted",
            "user",
            changed,
        )
    batch.restrict(changed if case == "deadline-equal" else _bj(9))
    if case == "terminal":
        with pytest.raises(ValueError, match="terminal"):
            batch.archive()
    else:
        batch.archive()
    reasons, history = contents(
        batch.world, non_executable_reasons, candidate_signal_events
    )
    assert len(reasons) == int(case == "valid")
    if reasons:
        assert reasons[0].detected_at == changed
        assert [e.at for e in history if e.to_state == "blocked"] == [changed]


def test_duplicate_active_cooling_aborts_archive(batch):
    row = batch.add()
    batch.restrict(_bj(8))
    batch.archive()
    with batch.world.engine.begin() as conn:
        service.add_reason(
            conn,
            signal_id=row.candidate_signal_id,
            user_id=batch.user,
            snapshot_id=row.signal.snapshot_id,
            code="COOLING_OFF",
            release=service.condition("COOLING_OFF", at=_bj(9)),
            evidence=[],
            at=BASE,
            salt="fictional-legacy-duplicate",
        )
    before = contents(batch.world, *TABLES)
    with pytest.raises(ValueError, match=str(row.candidate_signal_id)):
        batch.archive()
    assert contents(batch.world, *TABLES) == before


@pytest.mark.parametrize("stored", [False, True], ids=["pending", "persisted"])
def test_clear_copies_original_episode_binding(batch, stored):
    """Copied payload retains its opening suggestion, while the new row gets the final FK."""
    first = batch.add("hold")
    old = uuid.UUID(batch.archive()["suggestion"]["id"])
    batch.add()
    chosen = uuid.UUID(batch.archive()["suggestion"]["id"])
    assert old != chosen
    pulse = {"id": "stop", "key": events.STOP_LOSS_TIME, "value": BASE.isoformat()}
    check = {"id": "check", "key": "rc1.price_check", "value": "ok"}
    args = {
        "owner": batch.user,
        "instance_id": first.instance_id,
        "account_id": batch.account,
        "code": CODE,
        "name": "虚构证券",
        "cooling_off_days": 3,
    }
    pending = []
    with batch.world.engine.begin() as conn:
        events.prepare(
            conn,
            pending,
            controls=[_stop_loss_control(["stop"])],
            evidence=[pulse],
            at=BASE,
            **args,
        )
        if stored:
            events.append_projections(conn, pending, old)
            pending.clear()
        else:
            events.prepare(
                conn,
                pending,
                controls=[_stop_loss_control(["stop"])],
                evidence=[pulse],
                at=BASE,
                **args,
            )
            assert len(pending) == 1
        events.prepare(
            conn,
            pending,
            controls=[{"control": "stop_take", "flags": [], "state": "ok"}],
            evidence=[check],
            at=_bj(3),
            **args,
        )
        events.append_projections(conn, pending, chosen)
    projections = batch.world.rows(risk_events)
    assert [e.detail["payload"]["status"] for e in projections] == ["active", "cleared"]
    assert len({e.detail["payload"]["id"] for e in projections}) == 1
    assert projections[-1].suggestion_id == chosen
    assert {e.detail["payload"]["suggestion_id"] for e in projections} == {
        str(old if stored else chosen)
    }
    ((restriction,),) = contents(batch.world, user_restrictions)
    assert (
        str(restriction.source_risk_event_id) == projections[0].detail["payload"]["id"]
    )


def recent_session(batch: Batch) -> dt.datetime:
    """Give the fictional account cash and an open session before the actual PG clock."""
    with batch.world.engine.begin() as conn:
        now = conn.scalar(text("SELECT clock_timestamp()"))
        day = now.astimezone(BASE.tzinfo).date() - dt.timedelta(days=1)
        at = dt.datetime.combine(day, dt.time(10), BASE.tzinfo)
        conn.execute(insert(trading_calendar).values(date=day, is_open=True))
        source = _id(
            conn,
            import_batches,
            account_id=batch.account,
            user_id=batch.user,
            status="committed",
            kind="positions",
        )
        _id(
            conn,
            broker_position_snapshots,
            account_id=batch.account,
            import_batch_id=source,
            as_of=at,
            created_at=at,
            cash_balance=50000,
            cash_available=50000,
            version_no=2,
        )
    return at


def test_multi_round_cooling_history_over_http(batch):
    sid = batch.add().candidate_signal_id
    reasons_path = "/api/v1/non-executable-reasons"
    signals_path = "/api/v1/candidate-signals"
    client = batch.world.client(batch.owner)
    history = {}
    for day in (3, 8):
        batch.restrict(_bj(day))
        batch.archive()
        (reason,) = batch.schedule(_bj(day))
        (released,) = [
            r
            for r in contents(batch.world, non_executable_reasons)[0]
            if r.id == reason
        ]
        history[str(reason)] = released
    batch.restrict(_bj(9))
    # The legacy fallback can project only one row even with two released rounds.
    (projected,) = client.get(signals_path, params={"state": "blocked"}).json()["items"]
    assert projected["id"] == str(sid)
    assert client.get(f"{signals_path}/{sid}").json() == projected
    batch.archive()
    (active,) = [
        r
        for r in contents(batch.world, non_executable_reasons)[0]
        if r.status == "active"
    ]

    def listed(status):
        response = client.get(
            reasons_path, params={"signal_id": str(sid), "status": status}
        )
        assert response.status_code == 200
        return response.json()["items"]

    assert [r["id"] for r in listed("active")] == [str(active.id)]
    released = listed("released")
    assert {r["id"] for r in released} == history.keys()
    for item in released:
        saved = history[item["id"]]
        assert item["status"] == "released"
        assert dt.datetime.fromisoformat(item["released_at"]) == saved.released_at
        assert item["release_evidence"] == saved.release_evidence
        assert client.get(f"{reasons_path}/{saved.id}").json() == item
    (item,) = client.get(signals_path, params={"state": "blocked"}).json()["items"]
    assert item["id"] == str(sid)
    assert client.get(f"{signals_path}/{sid}").json() == item


def test_late_opposite_marks_regenerated_draft(batch):
    session = recent_session(batch)
    with batch.world.engine.begin() as conn:
        processed = conn.scalar(text("SELECT clock_timestamp()"))
        at = processed - dt.timedelta(minutes=20)
        evaluated = at + dt.timedelta(minutes=5)
        day = evaluated.astimezone(BASE.tzinfo).date()
        if day != session.date():
            conn.execute(insert(trading_calendar).values(date=day, is_open=True))
    first, body, client = _draft(batch, at=session, generated_at=at)
    path = "/api/v1/plan-drafts"
    batch.world.at = at + dt.timedelta(minutes=10)
    response = client.post(path, json={"signal_ids": first["signal_ids"]})
    assert response.status_code == 201, response.json()
    second = response.json()
    assert second["id"] != first["id"]
    assert client.post(f"{path}/{first['id']}/discard", json={}).status_code == 200
    batch.world.at = processed
    batch.add("sell", code=first["security_code"], at=evaluated)
    states, events, reasons = contents(
        batch.world, candidate_signals, candidate_signal_events, non_executable_reasons
    )
    for sid in first["signal_ids"]:
        (state,) = [s for s in states if str(s.id) == sid]
        assert state.state == "blocked"
        (block,) = [
            e for e in events if e.signal_id == state.id and e.from_state == "drafted"
        ]
        assert block.detail["pending_draft_ids"] == [second["id"]]
        (reason,) = [
            r for r in reasons if r.signal_id == state.id and r.status == "active"
        ]
        response = client.post(
            f"/api/v1/non-executable-reasons/{reason.id}/release",
            json={"confirm": True, "note": None},
        )
        assert response.status_code == 200, response.json()
        assert (
            client.get(f"/api/v1/candidate-signals/{sid}").json()["state"] == "drafted"
        )
    response = client.post(f"{path}/{second['id']}/confirm", json=body)
    assert response.status_code == 201, response.json()


@pytest.mark.parametrize(
    "endpoint", ["signal", "signals", "reason", "reasons", "draft"]
)
def test_read_wait_crosses_cooling_deadline(batch, endpoint):
    engine = batch.world.engine
    at = recent_session(batch)
    sid = batch.add(at=at).candidate_signal_id
    rid = batch.restrict(None, at=at)
    batch.archive()
    ((reason,),) = contents(batch.world, non_executable_reasons)
    client = batch.world.client(batch.owner)

    def read():
        if endpoint == "draft":
            with engine.begin() as conn:
                return drafts.candidates(conn, batch.user, [sid])[0].state
        paths = {
            "signal": f"candidate-signals/{sid}",
            "signals": "candidate-signals",
            "reason": f"non-executable-reasons/{reason.id}",
            "reasons": "non-executable-reasons?status=all",
        }
        response = client.get("/api/v1/" + paths[endpoint])
        assert response.status_code == 200
        item = response.json()
        if "items" in item:
            (item,) = item["items"]
        return item.get("state", item.get("status"))

    with ThreadPoolExecutor(1) as pool, _watch_engine(engine, lambda *_: None):
        with engine.begin() as holder:
            service.owner_lock(holder, batch.user)
            future = pool.submit(read)
            _wait_for(
                lambda: holder.scalar(
                    text(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))"
                    )
                )
            )
            until = holder.scalar(
                text("SELECT clock_timestamp() + interval '200 milliseconds'")
            )
            holder.execute(
                update(user_restrictions)
                .where(user_restrictions.c.id == rid)
                .values(until=until)
            )
            holder.execute(
                update(non_executable_reasons)
                .where(non_executable_reasons.c.id == reason.id)
                .values(
                    release_condition=service.condition("COOLING_OFF", at=until),
                    next_check_at=until,
                )
            )
            _wait_for(
                lambda: holder.scalar(
                    text("SELECT clock_timestamp() >= :until"), {"until": until}
                )
            )
        assert future.result(WATCHDOG) == "released"


def test_delayed_first_admission_skips_expired_cooling(batch):
    at = recent_session(batch)
    batch.restrict(at + dt.timedelta(minutes=5), at=at)
    row = batch.add(at=at, valid_until=_bj(8))
    first = batch.archive()["suggestion"]
    assert contents(batch.world, non_executable_reasons) == [[]]
    assert contents(batch.world, candidate_signals)[0][0].state == "open"
    assert first["executability"] == {
        "status": "executable",
        "executable_signal_ids": [str(row.candidate_signal_id)],
        "blocked_signal_ids": [],
        "reason_ids": [],
    }


def test_foreign_instance_fk_compatible_with_master_prelock(batch):
    from app.signals.locks import prelock

    row = batch.add()
    other = batch.world.owner(with_suggestion=False)
    with batch.world.engine.begin() as conn:
        conn.execute(
            update(strategies)
            .where(strategies.c.key == row.strategy_key)
            .values(owner_user_id=None)
        )
    with batch.world.engine.begin() as holder, batch.world.engine.begin() as writer:
        service.owner_lock(holder, batch.user)
        prelock(holder, batch.user, {CODE}, [row.instance_id])
        writer.exec_driver_sql("SET LOCAL lock_timeout = '500ms'")
        _id(
            writer,
            strategy_instances,
            user_id=other.user,
            account_id=other.account,
            security_code=CODE,
            strategy_version_id=row.strategy_version_id,
            scope="security",
            horizon="short",
            origin="user",
            status="active",
        )


def test_instance_creation_waits_before_locking_account(batch):
    from app.strategy.instances import creation

    batch.spec = {**batch.spec, "horizons": ["short"]}
    row = batch.add()

    def create():
        with batch.world.engine.begin() as conn:
            return creation.create(
                conn,
                batch.user,
                is_admin=False,
                version_id=row.strategy_version_id,
                account_id=batch.account,
                security_code=None,
                scope="account",
                horizon="short",
                overrides=None,
                budget=None,
                risk_config=batch.world.settings.business.risk_controls,
            )

    with (
        ThreadPoolExecutor(1) as pool,
        _watch_engine(batch.world.engine, lambda *_: None),
    ):
        with batch.world.engine.begin() as holder:
            service.owner_lock(holder, batch.user)
            holder.execute(
                select(cd02.users)
                .where(cd02.users.c.id == batch.user)
                .with_for_update()
            )
            future = pool.submit(create)
            _wait_for(
                lambda: holder.scalar(
                    text(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))"
                    )
                )
            )
            holder.execute(
                select(cd02.accounts)
                .where(cd02.accounts.c.id == batch.account)
                .with_for_update(nowait=True)
            ).one()
        assert future.result(WATCHDOG)["status"] == "active"


def test_lock_rows_disappearance_after_discovery(batch):
    from app.signals.locks import lock_rows

    first, second = batch.restrict(None), batch.restrict(None)

    def remove(conn, cursor, statement, parameters, context, many):
        if "ORDER BY" in statement and "FOR UPDATE" not in statement:
            with batch.world.engine.begin() as other:
                other.execute(
                    delete(user_restrictions).where(user_restrictions.c.id == first)
                )

    with batch.world.engine.begin() as conn:
        event.listen(conn, "after_cursor_execute", remove)
        lock_rows(
            conn,
            user_restrictions,
            select(user_restrictions).where(user_restrictions.c.user_id == batch.user),
        )
        event.remove(conn, "after_cursor_execute", remove)
        assert conn.scalars(select(user_restrictions.c.id)).all() == [second]
        with batch.world.engine.begin() as other:
            available = other.scalars(
                select(user_restrictions.c.id).with_for_update(skip_locked=True)
            ).all()
            assert available == []


def test_archive_serializes_delisting_after_listed_check(batch):
    row = batch.add()

    def delist():
        with batch.world.engine.begin() as writer:
            writer.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
            return writer.execute(
                update(securities)
                .where(securities.c.code == CODE)
                .values(listing_status="delisted")
                .returning(securities.c.listing_status)
            ).scalar_one()

    with ThreadPoolExecutor(1) as pool:
        with batch.world.engine.begin() as archive:
            result = assembly.archive_conclusions(
                archive,
                batch.user,
                CODE,
                [row],
                batch.policy,
                settings=batch.world.settings,
            )
            assert result["suggestion"]["executability"]["status"] == "executable"
            writer = pool.submit(delist)
            _wait_for(lambda: writer.done() or _has_waiter(archive))
            assert not writer.done(), "delisting committed before the archive"
        assert writer.result(WATCHDOG) == "delisted"
    with pytest.raises(ValueError, match="security_not_supported"):
        batch.archive()


def _has_waiter(holder):
    return holder.scalar(
        text(
            "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
            "AND pg_backend_pid()=ANY(pg_blocking_pids(pid)))"
        )
    )


def test_draft_prelock_allows_pause_actor_fk(batch):
    from app.strategy.instances import service as instance_service
    from app.strategy.instances.state import InstanceOp

    row = batch.add()

    def lock_draft():
        with batch.world.engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '3s'")
            drafts.s.owner_lock(conn, batch.user)
            drafts.lock_draft_inputs(conn, batch.user, [row.candidate_signal_id])
            return instance_service.owned(conn, batch.user, row.instance_id).status

    with ThreadPoolExecutor(1) as pool:
        with batch.world.engine.begin() as pause:
            pause.exec_driver_sql("SET LOCAL lock_timeout = '500ms'")
            instance_service.owned(pause, batch.user, row.instance_id, lock=True)
            waiter = pool.submit(lock_draft)
            _wait_for(lambda: _has_waiter(pause))
            assert (
                instance_service.operate(
                    pause, batch.user, row.instance_id, InstanceOp.PAUSE
                ).status
                == "paused"
            )
        assert waiter.result(WATCHDOG) == "paused"


def _add_before_cooling_deadline(
    batch: Batch,
    conn: Connection,
    at: dt.datetime,
    until: dt.datetime,
    valid_until: dt.datetime,
) -> Conclusion:
    _id(
        conn,
        user_restrictions,
        user_id=batch.user,
        kind="cooling_off",
        target_type="security",
        target_id=CODE,
        created_at=at,
        until=until,
    )

    def replace_clock(element):
        if isinstance(element, Function) and element.name == "clock_timestamp":
            return literal(at)
        return None

    def admission_clock(conn, clause, multi, params, options):
        return replacement_traverse(clause, {}, replace_clock), multi, params

    # 只控制准入 SQL 内嵌的时钟。归档及后续查询使用 PG 实时钟。
    with _listen(conn, "before_execute", admission_clock, retval=True):
        return batch.add(at=at, valid_until=valid_until, connection=conn)


def test_archive_releases_cooling_expired_after_admission(batch):
    """会让它失败的错误实现：归档沿用准入时的冷却阻断而不按当前数据库时钟重判，
    截止之后仍留下 blocked 候选和 active 原因。
    """
    at = recent_session(batch)
    until = at + dt.timedelta(minutes=5)
    with batch.world.engine.begin() as conn:
        row = _add_before_cooling_deadline(batch, conn, at, until, _bj(8))
        sid = row.candidate_signal_id
        assert service.owned_signal(conn, batch.user, sid).state == "blocked"
        first = assembly.archive_conclusions(
            conn, batch.user, CODE, [row], batch.policy, settings=batch.world.settings
        )
    expected = {
        "status": "executable",
        "executable_signal_ids": [str(sid)],
        "blocked_signal_ids": [],
        "reason_ids": [],
    }
    assert first["suggestion"]["executability"] == expected
    (saved,), (reason,), (signal,) = contents(
        batch.world, suggestions, non_executable_reasons, candidate_signals
    )
    assert saved.seq_no == 1 and saved.executability == expected
    assert signal.state == reason.status == "released"
    assert dt.datetime.fromisoformat(reason.release_evidence["scheduled_at"]) == until
    assert (
        batch.world.client(batch.owner)
        .get(f"/api/v1/candidate-signals/{sid}")
        .json()["state"]
        == "released"
    )
    assert not batch.archive()["changed"]


def test_legacy_cooling_coexists_with_active_other_code(batch):
    row = batch.add()
    sid = row.candidate_signal_id
    batch.restrict(_bj(3))
    batch.archive()
    (cooling,) = batch.schedule(_bj(3))
    batch.restrict(_bj(9))
    with batch.world.engine.begin() as conn:
        other = service.add_reason(
            conn,
            signal_id=sid,
            user_id=batch.user,
            snapshot_id=row.signal.snapshot_id,
            code="LOSS_STREAK_PAUSE",
            release=service.condition("LOSS_STREAK_PAUSE"),
            evidence=[],
            at=_bj(3),
        )
        service.transition(
            conn,
            service.owned_signal(conn, batch.user, sid),
            "blocked",
            "executability_check",
            _bj(3),
        )
    client = batch.world.client(batch.owner)
    path = "/api/v1/non-executable-reasons"
    result = client.get(path, params={"signal_id": str(sid), "status": "active"})
    assert result.status_code == 200
    assert {r["id"]: r["code"] for r in result.json()["items"]} == {
        str(cooling): "COOLING_OFF",
        str(other): "LOSS_STREAK_PAUSE",
    }
    for reason in (cooling, other):
        assert client.get(f"{path}/{reason}").json()["status"] == "active"


def test_daily_excludes_pause_committed_before_prelock(batch, monkeypatch):
    from app.strategy.instances import service as instance_service
    from app.strategy.instances.state import InstanceOp
    from app.workers import daily

    row = batch.add()
    original = daily.prelock

    def concurrent_pause(conn, *args, **kwargs):
        with batch.world.engine.begin() as writer:
            writer.exec_driver_sql("SET LOCAL lock_timeout = '500ms'")
            instance_service.operate(
                writer, batch.user, row.instance_id, InstanceOp.PAUSE
            )
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(daily, "prelock", concurrent_pause)
    monkeypatch.setattr(daily, "daily_bars_ready", lambda *_: (False, []))
    cfg = batch.world.settings.model_copy(update={"daily_bars_source": "fake"})
    with batch.world.engine.begin() as conn:
        result = daily.analyze(conn, cfg, batch.user, BASE.date(), "user", batch.policy)
    assert [r["instance_id"] for r in result["bindings"]] == [str(batch.owner.instance)]


@pytest.mark.parametrize(
    "marker", ["invalid-uuid", "missing", "null", "empty", "not-array", "other-candidate"]
)
def test_malformed_interruption_releases_without_restoring_draft(
    batch: Batch, marker: str
) -> None:
    row = batch.add()
    sid = row.candidate_signal_id
    draft_sid = batch.add().candidate_signal_id if marker == "other-candidate" else sid
    assert sid is not None and draft_sid is not None
    if marker == "other-candidate":
        assert draft_sid != sid
    with batch.world.engine.begin() as conn:
        draft = _id(
            conn,
            plan_drafts,
            user_id=batch.user,
            security_code=CODE,
            action="buy",
            signal_ids=[draft_sid],
            expires_at=_bj(9),
            created_at=BASE,
        )
        conn.execute(
            update(candidate_signals)
            .where(candidate_signals.c.id == sid)
            .values(state="blocked", state_changed_at=BASE)
        )
        values = {
            "invalid-uuid": [str(draft), "invalid-draft"],
            "null": None,
            "empty": [],
            "not-array": str(draft),
            "other-candidate": [str(draft)],
        }
        detail = {} if marker == "missing" else {"pending_draft_ids": values[marker]}
        mark = _history_event(conn, sid, "drafted", "blocked", detail)
    batch.restrict(_bj(8), at=BASE)
    batch.archive([row])
    ((reason,),) = contents(batch.world, non_executable_reasons)
    assert reason.signal_id == sid
    assert batch.schedule(_bj(8)) == [reason.id]
    signals, history, (original,), plans = contents(
        batch.world, candidate_signals, candidate_signal_events, plan_drafts, action_plans
    )
    (signal,) = [candidate for candidate in signals if candidate.id == sid]
    assert signal.state == "released"
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [draft_sid])
    assert plans == []
    (release,) = [e for e in history if e.signal_id == sid and e.from_state == "blocked"]
    assert (release.to_state, release.cause) == ("released", "reason_released")
    if marker == "missing":
        assert "interruption_ids" not in (release.detail or {})
    else:
        assert release.detail["interruption_ids"] == [str(mark)]


def _seed_prior(conn: Connection, batch: Batch, items: object, **references: object) -> None:
    src = _id(
        conn,
        data_snapshots,
        user_id=batch.user,
        purpose="suggestion",
        items=items,
        hash="legacy",
        created_at=BASE,
    )
    thread = _id(conn, suggestion_threads, user_id=batch.user, security_code=CODE)
    current = _id(
        conn,
        suggestions,
        user_id=batch.user,
        thread_id=thread,
        security_code=CODE,
        snapshot_id=src,
        seq_no=1,
        origin="daily_batch",
        data_status="fresh",
        **references,
    )
    conn.execute(
        update(suggestion_threads)
        .where(suggestion_threads.c.id == thread)
        .values(current_suggestion_id=current)
    )


def _zero_match_event(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, conclusions: object, *, items: object = None,
    source: object = None, trigger: str = "flip", seed_prior: bool = True, at: dt.datetime = BASE,
) -> uuid.UUID:
    from app.intraday import engine as intraday
    from app.strategy.instances.service import operate
    from app.strategy.instances.state import InstanceOp

    with batch.world.engine.begin() as conn:
        licence = _id(
            conn,
            user_data_licences,
            user_id=batch.user,
            status="active",
            seal_key_version=1,
            ciphertext=b"",
            licence_hmac=b"",
            tier="free",
        )
        if seed_prior:
            prior_items = {"input": {"conclusions": conclusions}} if items is None else items
            _seed_prior(conn, batch, prior_items)
        version = conn.scalar(
            select(strategy_instances.c.strategy_version_id).where(
                strategy_instances.c.id == batch.owner.instance
            )
        )
        event_snapshot = _id(
            conn,
            data_snapshots,
            user_id=batch.user,
            licence_id=licence,
            purpose="signal",
            items={"account_id": str(batch.account)} if source is None else source,
            hash="synthetic-tick",
            created_at=at,
        )
        eid = _id(
            conn,
            signal_events,
            source_licence_id=licence,
            scope="shared",
            security_code=CODE,
            trigger_kind=trigger,
            detail={"kind": "rule_flip"},
            engine_policy_id=batch.policy.id,
            input_snapshot_id=event_snapshot,
            strategy_version_id=version,
            params_hash=hashlib.sha256(b"{}").hexdigest(),
            rule_id="R1",
            tick_id="synthetic-flip",
            from_state="false",
            to_state="true",
            quote_ts=at,
            created_at=at,
        )
        # The event still has a valid source and version; its instance paused before handoff.
        operate(conn, batch.user, batch.owner.instance, InstanceOp.PAUSE)

    def check_fixture(conn: Connection, *, app_env: str) -> None:
        assert app_env == "test" and conn.engine is batch.world.engine
        assert str(conn.scalar(text("select current_database()"))).startswith("m1206_cd02_")

    monkeypatch.setattr(intraday, "require_isolated", check_fixture)
    return eid


def test_intraday_zero_match_projects_despite_legacy_snapshot(batch, monkeypatch):
    from app.intraday import engine as intraday

    eid = _zero_match_event(
        batch, monkeypatch, [{"instance_id": str(batch.owner.instance)}]
    )
    assert intraday.handoff(batch.world.settings, eid, None) == 0
    ((projection,),) = contents(batch.world, intraday.signal_event_projections)
    assert (projection.event_id, projection.user_id, projection.instance_ids) == (
        eid,
        batch.user,
        [],
    )


def test_zero_match_null_conclusions_replay(batch, monkeypatch):
    from app.intraday import engine as intraday

    eid = _zero_match_event(batch, monkeypatch, None)
    for _ in range(2):
        assert intraday.handoff(batch.world.settings, eid, None) == 0
        ((projection,),) = contents(batch.world, intraday.signal_event_projections)
        assert (projection.event_id, projection.user_id) == (eid, batch.user)
        assert projection.instance_ids == []
        assert projection.instance_id is None and projection.candidate_signal_id is None


def _daily_without_market_data(batch: Batch, conn: Connection) -> dict[str, Any]:
    from app.workers import daily

    cfg = batch.world.settings.model_copy(update={"daily_bars_source": "fake"})
    return daily.analyze(conn, cfg, batch.user, BASE.date(), "user", batch.policy)


def _overlap_daily_with_writer(batch, table, writer):
    """Pause after the first head update until PG observes the daily reader waiting."""
    engine = batch.world.engine
    held, resume = Event(), Event()
    holder_pid = None

    def observe(conn, cursor, statement, parameters, context, many):
        nonlocal holder_pid
        if (
            statement.startswith(f"UPDATE {table.fullname} SET")
            or (
                table is securities
                and "SELECT market.securities.code, market.securities.name" in statement
                and "ORDER BY market.securities.code FOR UPDATE" in statement
            )
        ) and not held.is_set():
            holder_pid = conn.connection.driver_connection.info.backend_pid
            held.set()
            assert resume.wait(WATCHDOG)

    def analyze():
        with engine.begin() as conn:
            return _daily_without_market_data(batch, conn)

    with _watch_engine(engine, observe), ThreadPoolExecutor(2) as pool:
        updating = pool.submit(writer)
        try:
            _wait_for(lambda: held.is_set() or updating.done())
            if updating.done():
                updating.result()
            assert held.is_set()
            reading = pool.submit(analyze)
            with engine.connect() as conn:
                wait = text(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                    "AND :holder = ANY(pg_blocking_pids(pid)))"
                )
                _wait_for(lambda: conn.scalar(wait, {"holder": holder_pid}))
        finally:
            resume.set()
        return updating.result(WATCHDOG), reading.result(WATCHDOG)


@pytest.mark.parametrize("terms", ["sync", "combined", "terms"])
def test_daily_and_sync_reverse_securities(batch, tmp_path, terms):
    from app.master import sync
    from tests.backend.unit import test_master_sync_pg_s2 as master

    high = "999992.SH"
    batch.add("hold", code=high)
    delists = {
        "result": [
            {
                "A_STOCK_CODE": CODE[:6],
                "COMPANY_ABBR": "合成退市",
                "DELIST_DATE": "2024-01-05",
            }
        ]
    }
    items = [
        master.fetched([(high[:6], "合成在市")]),
        sync.Fetched(
            "sse_delist",
            [
                sync.Part(
                    "https://example.invalid/synthetic", json.dumps(delists).encode()
                )
            ],
        ),
    ]

    def synchronize():
        with batch.world.engine.begin() as conn:
            if terms == "terms":
                from app.master.terms import rebuild

                return rebuild(conn, [high, CODE])
            return sync.apply_run(
                conn,
                items,
                master.CFG,
                trigger="manual",
                trade_date=master.DAY,
                now=dt.datetime.combine(master.DAY, dt.time(12), dt.UTC),
                raw_root=tmp_path,
                rebuild_search_terms=terms == "combined",
            )

    result, daily = _overlap_daily_with_writer(batch, securities, synchronize)
    assert daily["bindings"]
    if terms == "terms":
        assert result["changed_securities"] == 2
        return
    assert result.status == "ok" and result.stats["delisted"] == 1
    with batch.world.engine.connect() as conn:
        assert master.security(conn, CODE).listing_status == "delisted"
        assert master.security(conn, high).name == "合成在市"


def test_daily_and_import_reverse_strategies(batch):
    from app.strategy.cards.persistence import import_batch
    from tests.backend.milestone.tt21_synthetic import document, registry

    docs = {key: document(key) for key in ("fictional_alpha", "fictional_beta")}
    with batch.world.engine.begin() as conn:
        v1 = import_batch(conn, list(docs.values()), registry())
        for version in v1:
            _id(
                conn,
                strategy_instances,
                user_id=batch.user,
                account_id=batch.account,
                strategy_version_id=uuid.UUID(version["version_id"]),
                scope="account",
                horizon="swing",
                origin="user",
                status="active",
            )
    reverse = [
        row["key"] for row in sorted(v1, key=lambda v: v["strategy_id"], reverse=True)
    ]
    v2 = [docs[key].replace("version_no: 1", "version_no: 2") for key in reverse]

    def import_versions():
        with batch.world.engine.begin() as conn:
            return import_batch(conn, v2, registry())

    result, daily = _overlap_daily_with_writer(batch, strategies, import_versions)
    assert [r["key"] for r in result] == reverse
    assert {r["version_id"] for r in v1} <= {r["version_id"] for r in daily["bindings"]}
    with batch.world.engine.connect() as conn:
        heads = conn.execute(
            select(strategies.c.key, strategies.c.current_version_id).where(
                strategies.c.key.in_(reverse)
            )
        )
        assert dict(heads.all()) == {
            r["key"]: uuid.UUID(r["version_id"]) for r in result
        }


def test_archive_equal_candidate_and_cooling_deadlines(batch):
    """会让它失败的错误实现：归档解除冷却时把与冷却同刻到期的候选当成可执行
    （候选 valid_until <= 当前时刻仍放行），推荐或创建草案错误放行。
    """
    at = recent_session(batch)
    until = at + dt.timedelta(minutes=5)
    engine = batch.world.engine
    with engine.begin() as conn:
        row = _add_before_cooling_deadline(batch, conn, at, until, until)
        sid = row.candidate_signal_id
        assert service.owned_signal(conn, batch.user, sid).state == "blocked"
        first = assembly.archive_conclusions(
            conn, batch.user, CODE, [row], batch.policy, settings=batch.world.settings
        )
    client = batch.world.client(batch.owner)
    get = client.get(f"/api/v1/candidate-signals/{sid}")
    draft = client.post("/api/v1/plan-drafts", json={"signal_ids": [str(sid)]})
    assert (
        draft.status_code == 409
        and draft.json()["error"]["code"] == "INVALID_STATE_TRANSITION"
    )
    assert first["suggestion"]["executability"] == {
        "status": "blocked",
        "reason_ids": [],
        "executable_signal_ids": [],
        "blocked_signal_ids": [str(sid)],
    }
    assert get.status_code == 200 and get.json()["state"] == "expired"
    (saved,), (reason,) = contents(batch.world, suggestions, non_executable_reasons)
    assert reason.status == "released"
    assert (
        saved.seq_no == 1
        and saved.executability == first["suggestion"]["executability"]
    )
    view = dict(saved.holding_context["suggestion_view"])
    assert view["executability"] == saved.executability
    view.pop("snapshot_id")
    assert (
        saved.holding_context["input_hash"]
        == hashlib.sha256(
            json.dumps(view, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )
    assert not batch.archive()["changed"]


def test_daily_locks_security_inserted_after_prelock(batch, monkeypatch):
    from app.workers import daily
    from sqlalchemy.exc import OperationalError

    code = "999995.SH"
    with batch.world.engine.begin() as conn:
        _id(conn, watchlist_items, user_id=batch.user, security_code=code)
    original = daily.prelock
    inserted = False

    def insert_after_prelock(*args, **kwargs):
        nonlocal inserted
        result = original(*args, **kwargs)
        if not inserted:
            with batch.world.engine.begin() as writer:
                writer.execute(
                    insert(securities).values(
                        code=code,
                        name="合成补录",
                        exchange="SH",
                        type="stock",
                        listing_status="listed",
                    )
                )
            inserted = True
        return result

    monkeypatch.setattr(daily, "prelock", insert_after_prelock)
    lock = (
        select(securities.c.code)
        .where(securities.c.code == code)
        .with_for_update(nowait=True)
    )
    with batch.world.engine.begin() as conn:
        _daily_without_market_data(batch, conn)
        with (
            pytest.raises(OperationalError) as caught,
            batch.world.engine.begin() as observer,
        ):
            observer.execute(lock)
        assert caught.value.orig.sqlstate == "55P03"
    with batch.world.engine.begin() as observer:
        assert observer.scalar(lock) == code


def _interrupted_candidate(
    batch: Batch, driver: str, *, prior_cycle: bool = False, at: dt.datetime = BASE,
    valid_until: dt.datetime | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID | None]:
    from app.plans import budgets

    row = batch.add(at=at, valid_until=valid_until)
    sid = row.candidate_signal_id
    with batch.world.engine.begin() as conn:
        draft = _id(
            conn,
            plan_drafts,
            user_id=batch.user,
            security_code=CODE,
            action="buy",
            signal_ids=[sid],
            created_at=at,
            expires_at=_bj(9),
        )

        def state():
            return service.owned_signal(conn, batch.user, sid, lock=True)

        service.transition(conn, state(), "drafted", "user", at)
        old = None
        if prior_cycle:
            service.transition(conn, state(), "blocked", "executability_check", at)
            old = conn.scalar(select(candidate_signal_events.c.id).where(
                candidate_signal_events.c.signal_id == sid, candidate_signal_events.c.to_state == "blocked"))
            service.release_last_reason(conn, state(), at)
            assert state().state == "drafted"
        if driver == "budget":
            budgets.block(conn, batch.user, [state()], [], at)
        elif driver in {"manual", "plan"}:
            code = "LOSS_STREAK_PAUSE" if driver == "manual" else "SAME_DIRECTION_PLAN_EXISTS"
            condition = service.condition("LOSS_STREAK_PAUSE")
            if driver == "plan":
                condition.update(kind="event", event="plan.closed", machine_checkable=True)
            service.add_reason(
                conn,
                user_id=batch.user,
                signal_id=sid,
                snapshot_id=row.signal.snapshot_id,
                code=code,
                release=condition,
                at=at,
                evidence=[],
            )
            service.transition(conn, state(), "blocked", "executability_check", at)
    restriction = None
    if driver in {"delete", "schedule"}:
        restriction = batch.restrict(_bj(8))
        batch.archive()
    reasons, events = contents(batch.world, non_executable_reasons, candidate_signal_events)
    if old:
        (resume,) = [e for e in events if e.from_state == "blocked" and e.to_state == "drafted"]
        assert resume.detail["interruption_ids"] == [str(old)]
    (mark,) = [e for e in events if e.from_state == "drafted" and e.to_state == "blocked" and e.id != old]
    assert mark.detail["pending_draft_ids"] == [str(draft)]
    return sid, draft, mark.id, reasons[0].id, restriction


def _history_event(
    conn: Connection,
    sid: uuid.UUID,
    source: str | None,
    target: str,
    detail: object,
    *,
    event_id: uuid.UUID | None = None,
) -> uuid.UUID:
    identifier = event_id or uuid.uuid4()
    conn.execute(
        insert(candidate_signal_events).values(
            id=identifier,
            signal_id=sid,
            from_state=source,
            to_state=target,
            cause="executability_check",
            at=BASE,
            detail=detail,
        )
    )
    return identifier


@pytest.mark.parametrize("shape", ["null", "array", "scalar"])
def test_consumption_requires_object_detail(batch: Batch, shape: str) -> None:
    sid, draft, mark, reason = _blocked_candidate_with_history(batch)
    detail = {"null": None, "array": [str(mark)], "scalar": str(mark)}[shape]
    with batch.world.engine.begin() as conn:
        _history_event(conn, sid, "blocked", "released", detail)

    assert batch.schedule(_bj(8)) == [reason]
    (signal,), (original,), history = contents(
        batch.world, candidate_signals, plan_drafts, candidate_signal_events
    )
    assert (signal.id, signal.state) == (sid, "drafted")
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [sid])
    (exit_event,) = [e for e in history if e.from_state == "blocked" and e.at == _bj(8)]
    assert (exit_event.to_state, exit_event.cause) == ("drafted", "reason_released")
    assert exit_event.detail["interruption_ids"] == [str(mark)]


@pytest.mark.parametrize("driver", ["schedule", "delete", "manual", "budget", "plan"])
def test_last_reason_restores_live_draft_with_legacy_consumption(batch, driver):
    from app.plans import budgets
    from app.plans.service import release_closed_plan_reasons

    sid, draft, mark, reason, restriction = _interrupted_candidate(batch, driver, prior_cycle=True)
    with batch.world.engine.begin() as conn:
        _history_event(conn, sid, "blocked", "released", {"interruption_ids": None})
        _history_event(conn, sid, "blocked", "released", {"interruption_ids": [str(mark), "bad"]})
    if driver == "schedule":
        assert batch.schedule(_bj(8)) == [reason]
    elif driver in {"manual", "delete"}:
        client = batch.world.client(batch.owner)
        if driver == "delete":
            batch.world.at = _bj(8)
            response = client.delete(f"{API}/{restriction}")
        else:
            response = client.post(
                f"/api/v1/non-executable-reasons/{reason}/release",
                json={"confirm": True, "note": None},
            )
        assert response.status_code == 200, response.text
    else:
        with batch.world.engine.begin() as conn:
            if driver == "budget":
                budgets.refresh_reasons(
                    conn, batch.user, [service.owned_signal(conn, batch.user, sid)], _bj(8)
                )
            else:
                assert release_closed_plan_reasons(conn, batch.user, CODE, uuid.uuid4()) == [
                    str(reason)
                ]
    (signal,), (released,), history = contents(
        batch.world, candidate_signals, non_executable_reasons, candidate_signal_events
    )
    (original,), plans, changes = contents(batch.world, plan_drafts, action_plans, reason_status_events)
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [sid])
    assert plans == []
    assert [e.reason_id for e in changes if e.to_status == "released"] == [reason]
    assert released.status == "released" and signal.state == "drafted"
    assert any(
        e.to_state == "drafted" and e.detail and e.detail.get("interruption_ids") == [str(mark)]
        for e in history
    )


@pytest.mark.parametrize(
    "shape",
    [
        "null",
        "string",
        "object",
        "mixed",
        "nested",
        "number",
        "empty",
        "missing",
        "uppercase",
        "extra_pending_draft_ids",
        "multiple",
        "dismiss",
    ],
)
def test_consumption_marker_requires_uuid_array(batch, shape):
    sid, draft, mark, reason, _ = _interrupted_candidate(batch, "schedule")
    key = str(mark)
    payload = {
        "null": None,
        "string": key,
        "object": {key: True},
        "mixed": [key, "bad"],
        "nested": [[key]],
        "number": 7,
        "empty": [],
        "uppercase": [key.upper()],
    }
    with batch.world.engine.begin() as conn:
        detail = {} if shape == "missing" else {"interruption_ids": payload.get(shape)}
        if shape == "extra_pending_draft_ids":
            detail.update(pending_draft_ids=[str(draft)], interruption_ids=[key])
        if shape == "multiple":
            _history_event(conn, sid, "drafted", "blocked", {"pending_draft_ids": [str(draft)]})
        _history_event(conn, sid, "blocked", "released", detail)
    if shape == "dismiss":
        client = batch.world.client(batch.owner)
        response = client.post(f"/api/v1/candidate-signals/{sid}/dismiss", json={"note": None})
        assert response.status_code == 200, response.text
    assert batch.schedule(_bj(8)) == [reason]
    (signal,), history = contents(batch.world, candidate_signals, candidate_signal_events)
    expected = (
        "dismissed"
        if shape == "dismiss"
        else "released"
        if shape in {"uppercase", "multiple", "extra_pending_draft_ids"}
        else "drafted"
    )
    assert signal.state == expected
    if shape == "dismiss":
        (dismissed,) = [e for e in history if e.to_state == "dismissed"]
        assert dismissed.detail["interruption_ids"] == [key]


def _blocked_candidate_with_history(
    batch: Batch, *, source: str = "drafted", uppercase_draft_id: bool = False
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    sid = batch.add().candidate_signal_id
    mark = uuid.UUID("aaaaaaaa-0000-4000-8000-0000000000bc")
    draft = uuid.UUID("bbbbbbbb-0000-4000-8000-0000000000ca")
    draft_id = str(draft).upper() if uppercase_draft_id else str(draft)
    with batch.world.engine.begin() as conn:
        conn.execute(
            insert(plan_drafts).values(
                id=draft,
                user_id=batch.user,
                security_code=CODE,
                action="buy",
                signal_ids=[sid],
                created_at=BASE,
                expires_at=_bj(9),
            )
        )
        _history_event(
            conn, sid, source, "blocked", {"pending_draft_ids": [draft_id]}, event_id=mark
        )
        conn.execute(
            update(candidate_signals)
            .where(candidate_signals.c.id == sid)
            .values(state="blocked", state_changed_at=BASE)
        )
    batch.restrict(_bj(8))
    batch.archive()
    ((reason,),) = contents(batch.world, non_executable_reasons)
    return sid, draft, mark, reason.id


UUID_SPELLINGS = ["braced", "braced-uppercase", "hex", "hex-uppercase", "urn", "urn-uppercase"]


def _uuid_spelling(mark: uuid.UUID, case: str) -> str:
    lower = str(mark)
    upper = lower.upper()
    return {
        "lowercase": lower,
        "uppercase": upper,
        "mixed": lower.capitalize(),
        "braced": "{" + lower + "}",
        "braced-uppercase": "{" + upper + "}",
        "hex": mark.hex,
        "hex-uppercase": mark.hex.upper(),
        "urn": mark.urn,
        "urn-uppercase": "urn:uuid:" + upper,
    }[case]


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("open", "drafted"),
        ("released", "drafted"),
        ("blocked", "open"),
        ("blocked", "confirmed"),
        (None, "drafted"),
    ],
)
@pytest.mark.parametrize("case", ["lowercase", "uppercase", *UUID_SPELLINGS])
def test_illegal_direction_consumption_never_counts(
    batch: Batch, source: str | None, target: str, case: str
) -> None:
    sid, draft, mark, reason = _blocked_candidate_with_history(batch)
    spelling = _uuid_spelling(mark, case)
    with batch.world.engine.begin() as conn:
        _history_event(conn, sid, source, target, {"interruption_ids": [spelling]})

    with _business_sql(batch.world.engine) as log:
        assert batch.schedule(_bj(8)) == [reason]
    keys, writes = _first_keys(log)
    assert writes[0] == "non_executable_reasons"
    assert keys.get("plan_drafts") == [(draft,)]

    (signal,), (original,), history = contents(
        batch.world, candidate_signals, plan_drafts, candidate_signal_events
    )
    assert (signal.id, signal.state) == (sid, "drafted")
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [sid])
    (exit_event,) = [e for e in history if e.from_state == "blocked" and e.at == _bj(8)]
    assert (exit_event.to_state, exit_event.cause) == ("drafted", "reason_released")
    assert exit_event.detail["interruption_ids"] == [str(mark)]


@pytest.mark.parametrize(
    "target", ["drafted", "released", "dismissed", "expired", "invalidated", "superseded"]
)
@pytest.mark.parametrize(
    "case", ["lowercase", "uppercase", "mixed", "braced", "hex32", "urn", "urn_upper", "urn_mixed"]
)
def test_legal_direction_consumption_accepts_uuid_spelling(
    batch: Batch, target: str, case: str
) -> None:
    sid, draft, mark, reason = _blocked_candidate_with_history(batch)
    lower = str(mark)
    spelling = {
        "lowercase": lower,
        "uppercase": lower.upper(),
        "mixed": lower.capitalize(),
        "braced": "{" + lower + "}",
        "hex32": mark.hex,
        "urn": mark.urn,
        "urn_upper": mark.urn.upper(),
        "urn_mixed": "Urn:Uuid:" + lower.capitalize(),
    }
    with batch.world.engine.begin() as conn:
        # 契约允许的历史出边由一次性隔离库夹具补齐。
        _history_event(conn, sid, "blocked", target, {"interruption_ids": [spelling[case]]})

    with _business_sql(batch.world.engine) as log:
        assert batch.schedule(_bj(8)) == [reason]
    keys, writes = _first_keys(log)
    assert writes[0] == "non_executable_reasons"
    assert "plan_drafts" not in keys

    (signal,), (original,), history = contents(
        batch.world, candidate_signals, plan_drafts, candidate_signal_events
    )
    assert (signal.id, signal.state) == (sid, "released")
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [sid])
    (exit_event,) = [e for e in history if e.from_state == "blocked" and e.at == _bj(8)]
    assert (exit_event.to_state, exit_event.cause) == ("released", "reason_released")
    assert "interruption_ids" not in (exit_event.detail or {})


@pytest.mark.parametrize(
    "target", ["drafted", "released", "dismissed", "expired", "invalidated", "superseded"]
)
@pytest.mark.parametrize("case", ["lowercase", "uppercase", "mixed", *UUID_SPELLINGS])
def test_consumption_preserves_original_history_payload(
    batch: Batch, target: str, case: str
) -> None:
    sid, draft, mark, reason = _blocked_candidate_with_history(batch)
    exit_detail = {"interruption_ids": [_uuid_spelling(mark, case)], "legacy": {"format": case}}
    with batch.world.engine.begin() as conn:
        prior_exit = _history_event(conn, sid, "blocked", target, exit_detail)

    assert batch.schedule(_bj(8)) == [reason]
    with batch.world.engine.connect() as observer:
        assert service.owned_signal(observer, batch.user, sid).state == "released"
        original_events = observer.execute(
            select(candidate_signal_events.c.id, candidate_signal_events.c.detail).where(
                candidate_signal_events.c.id.in_([mark, prior_exit])
            )
        )
        assert {e.id: e.detail for e in original_events} == {
            mark: {"pending_draft_ids": [str(draft)]},
            prior_exit: exit_detail,
        }


def test_invalid_urn_consumption_marker_never_counts(batch: Batch) -> None:
    sid, draft, mark, reason = _blocked_candidate_with_history(batch)
    with batch.world.engine.begin() as conn:
        _history_event(
            conn,
            sid,
            "blocked",
            "released",
            {"interruption_ids": [str(mark), "urn:uuid:zzzzzzzz-0000-4000-8000-0000000000bc"]},
        )

    assert batch.schedule(_bj(8)) == [reason]
    (signal,), (original,), history = contents(
        batch.world, candidate_signals, plan_drafts, candidate_signal_events
    )
    assert (signal.id, signal.state) == (sid, "drafted")
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [sid])
    (exit_event,) = [e for e in history if e.from_state == "blocked" and e.at == _bj(8)]
    assert (exit_event.to_state, exit_event.cause) == ("drafted", "reason_released")
    assert exit_event.detail["interruption_ids"] == [str(mark)]


@pytest.mark.parametrize("uppercase", [False, True], ids=["lowercase", "uppercase"])
def test_illegal_interruption_direction_never_restores(batch: Batch, uppercase: bool) -> None:
    sid, draft, _, reason = _blocked_candidate_with_history(
        batch, source="open", uppercase_draft_id=uppercase
    )
    assert batch.schedule(_bj(8)) == [reason]
    (signal,), (original,), history = contents(
        batch.world, candidate_signals, plan_drafts, candidate_signal_events
    )
    assert (signal.id, signal.state) == (sid, "released")
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [sid])
    (exit_event,) = [e for e in history if e.from_state == "blocked"]
    assert (exit_event.to_state, exit_event.cause) == ("released", "reason_released")
    assert "interruption_ids" not in (exit_event.detail or {})


def test_multiple_unconsumed_interruptions_stay_in_current_cycle(batch: Batch) -> None:
    sid, draft, mark, reason, _ = _interrupted_candidate(batch, "schedule", prior_cycle=True)
    with batch.world.engine.begin() as conn:
        second = _history_event(
            conn, sid, "drafted", "blocked", {"pending_draft_ids": [str(draft)]}
        )

    assert batch.schedule(_bj(8)) == [reason]
    (signal,), (original,), history = contents(
        batch.world, candidate_signals, plan_drafts, candidate_signal_events
    )
    assert (signal.id, signal.state) == (sid, "released")
    assert (original.id, original.status, original.signal_ids) == (draft, "pending", [sid])
    (exit_event,) = [e for e in history if e.from_state == "blocked" and e.to_state == "released"]
    assert exit_event.cause == "reason_released"
    assert set(exit_event.detail["interruption_ids"]) == {str(mark), str(second)}

    client = batch.world.client(batch.owner)
    response = client.get(f"/api/v1/candidate-signals/{sid}/events")
    assert response.status_code == 200, response.text
    public = response.json()["items"]
    assert {e["id"] for e in public} == {str(e.id) for e in history}
    assert all("detail" not in e for e in public)


def _intraday_products(batch: Batch) -> list[Sequence[Row[Any]]]:
    from app.db.tables.notify import notifications

    return contents(
        batch.world,
        candidate_signals,
        data_snapshots,
        suggestion_threads,
        suggestions,
        notifications,
        intraday_candidate_refs,
    )


def _task_replay(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, eid: uuid.UUID
) -> list[dict[str, Any]]:
    from app.intraday import engine as intraday
    from app.workers import jobs

    ((source,),) = contents(batch.world, signal_events)
    assert source._mapping["id"] == eid
    monkeypatch.setattr(intraday, "compute", lambda *_: [eid])
    monkeypatch.setattr(jobs, "_redis", lambda _: SimpleNamespace(close=lambda: None))
    published = []
    monkeypatch.setattr(
        intraday, "publish", lambda _, owner, kind, data, *args: published.append((kind, data))
    )
    monkeypatch.setattr(intraday, "flush", lambda *_: None)
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    calls = []
    handoff = intraday.handoff

    def observe(settings, identifier, redis):
        calls.append((identifier, handoff(settings, identifier, redis)))
        return calls[-1][1]

    monkeypatch.setattr(intraday, "handoff", observe)
    # task calls handoff, reads its committed projection, then recovers the very same event.
    assert (
        intraday.task(
            batch.world.settings,
            {
                "v": 1,
                "licence_id": source.source_licence_id,
                "tick_id": "20301002T100000",
                "dataset": "quotes",
                "codes": [CODE],
                "quote_ts_max": BASE,
                "published_at": BASE,
            },
        )
        == 1
    )
    assert calls == [(eid, 0), (eid, 0)]
    return [data for kind, data in published if kind == "signal"]


@pytest.mark.parametrize(
    "items",
    [
        [],
        {},
        {"input": None},
        {"input": "legacy"},
        {"input": {"conclusions": None}},
        {"input": {"conclusions": 3}},
        {"input": {"conclusions": [None, 5, {}, {"instance_id": "bad"}]}},
    ],
)
def test_intraday_zero_match_projects_legacy_items(batch, monkeypatch, caplog, items):
    from app.intraday import engine as intraday

    eid = _zero_match_event(batch, monkeypatch, [], items=items)
    before = _intraday_products(batch)
    (view,) = _task_replay(batch, monkeypatch, eid)
    assert view["instance_ids"] == [] and view["signal_event_id"] == str(eid)
    ((projection,),) = contents(batch.world, intraday.signal_event_projections)
    assert (projection.event_id, projection.user_id) == (eid, batch.user)
    assert (
        projection.instance_ids == []
        and projection.instance_id is projection.candidate_signal_id is None
    )
    assert _intraday_products(batch) == before
    assert "intraday_handoff_failed" not in caplog.text


def test_prior_key_discovery_retains_usable_uuid_fields():
    from app.intraday import engine as intraday

    instance, version = uuid.uuid4(), uuid.uuid4()
    items = {
        "input": {
            "conclusions": [
                None,
                1,
                {},
                {"instance_id": "bad"},
                {"instance_id": str(instance), "strategy_version_id": str(version)},
            ]
        }
    }
    assert intraday._prior_ids(items, "instance_id") == {instance}
    assert intraday._prior_ids(items, "strategy_version_id") == {version}


def _runnable_event(
    batch: Batch,
    monkeypatch: pytest.MonkeyPatch,
    *,
    prior: object = None,
    trigger: str = "flip",
    seed_prior: bool = True,
    at: dt.datetime = BASE,
) -> uuid.UUID:
    from app.db.tables.strategy import (
        feature_catalog,
        strategy_card_versions,
        strategy_cards,
    )
    from app.strategy.instances.service import operate
    from app.strategy.instances.state import InstanceOp
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    with batch.world.engine.begin() as conn:
        card = _id(
            conn,
            strategy_cards,
            key="synthetic",
            title="虚构",
            source_kind="user",
            owner_user_id=batch.user,
        )
        fields = {"mount_policy": "user", "universe": batch.spec["universe"]}
        cv = _id(conn, strategy_card_versions, card_id=card, version_no=1, fields=fields)
        spec = {
            "params_schema": {},
            "rules": [
                {
                    "id": role,
                    "role": role,
                    "dimension": "technical",
                    "eval_time": "daily_close",
                    "expr": "f.close_qfq > 0" if role == "entry" else "f.close_qfq < 0",
                    "weight": 1,
                }
                for role in ("entry", "exit", "counter", "invalidation")
            ],
            "action_map": {
                "entry_all_core_pass": "buy",
                "held_hold": "hold",
                "exit": "sell",
                "else": "wait",
            },
            "dimension_view_thresholds": {"bullish": 0.67, "bearish": 0.33},
            "valid_until": {"trading_days": 1},
        }
        template = _id(conn, strategies, key="runnable", name="虚构策略", owner_user_id=batch.user)
        version = _id(
            conn,
            strategy_versions,
            strategy_id=template,
            version_no=1,
            config_hash="fixture",
            params_schema={"period": {"type": "int", "min": 1, "max": 10, "default": 1}},
            lifecycle="published",
            card_version_id=cv,
            config={**fields, "horizons": ["short"], "spec": spec},
        )
        conn.execute(
            update(strategy_instances)
            .where(strategy_instances.c.id == batch.owner.instance)
            .values(strategy_version_id=version)
        )
        conn.execute(
            pg_insert(feature_catalog)
            .values(
                feature_key="f.close_qfq",
                unit="CNY/share",
                status="verified_live",
                source={"synthetic": True},
            )
            .on_conflict_do_nothing()
        )
        previous = (at - dt.timedelta(days=1)).replace(hour=16)
        day, stamp = previous.date().isoformat(), previous.isoformat()
        bar = {
            "trade_date": day,
            "first_seen_at": stamp,
            "is_final": True,
            "open": "10",
            "close": "10",
            "high": "11",
            "low": "9",
            "amount": "100",
            "volume": 10,
        }
        instrument = {
            "security_code": CODE,
            "adjust": "none",
            "currency": "CNY",
            "board": "main",
            "price_unit": "CNY/share",
            "volume_unit": "share",
            "amount_unit": "CNY",
            "bars": [bar],
            "gaps": [],
        }
        raw = {
            "account_id": str(batch.account),
            "security_code": CODE,
            "instrument": instrument,
            "sessions": [day],
            "factors": [{"date": day, "available_at": stamp, "value": "1"}],
            "quote": {"price": "10", "t": at.isoformat(), "is_suspended": False},
        }
    eid = _zero_match_event(
        batch, monkeypatch, [], items=prior, source=raw, trigger=trigger,
        seed_prior=seed_prior, at=at,
    )
    with batch.world.engine.begin() as conn:
        operate(conn, batch.user, batch.owner.instance, InstanceOp.RESUME)
    return eid


def test_intraday_match_without_conclusion_keeps_instance(batch, monkeypatch, caplog):
    from app.intraday import engine as intraday

    eid = _runnable_event(batch, monkeypatch, trigger="stale")
    with batch.world.engine.begin() as conn:
        conn.execute(update(suggestion_threads).values(current_suggestion_id=None))
    before = _intraday_products(batch)
    (view,) = _task_replay(batch, monkeypatch, eid)
    assert view["instance_ids"] == [str(batch.owner.instance)]
    ((p,),) = contents(batch.world, intraday.signal_event_projections)
    assert (
        p.instance_ids == [p.instance_id] == [batch.owner.instance]
        and p.candidate_signal_id is None
    )
    assert before == _intraday_products(batch)
    assert "intraday_handoff_failed" not in caplog.text


@pytest.mark.parametrize("stage", ["discovery", "write"])
def test_intraday_invalid_carried_row_rolls_back_projection(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, stage: str
) -> None:
    from app.intraday import engine as intraday

    invalid = {"instance_id": str(uuid.uuid4())}
    eid = _runnable_event(
        batch,
        monkeypatch,
        prior={"input": {"conclusions": [invalid]}},
        seed_prior=stage == "discovery",
    )
    if stage == "write":
        # A downstream validation failure must still roll back already-issued projection writes.
        def reject_archive(*_args: object) -> None:
            Conclusion.model_validate(invalid)

        monkeypatch.setattr(intraday, "write_archive", reject_archive)
    before = _intraday_products(batch)
    with _business_sql(batch.world.engine) as log:
        assert intraday.handoff(batch.world.settings, eid, Mock()) == 0
    writes = [
        match[1]
        for _, sql, _, _ in log
        if (
            match := re.search(
                r"\b(?:INSERT INTO|UPDATE|DELETE FROM)\s+((?:app|market)\.\w+)", sql, re.I
            )
        )
    ]
    if stage == "discovery":
        assert not writes
    else:
        assert "app.signal_event_projections" in writes and "app.candidate_signals" in writes
    assert "intraday_handoff_failed:ValidationError" in caplog.text
    assert contents(batch.world, signal_event_projections) == [[]]
    assert _intraday_products(batch) == before


@pytest.mark.parametrize(
    "shape",
    ["missing-input", "missing-conclusions", "candidate-mismatch", "version-mismatch", "intact"],
)
def test_intraday_preserves_paused_prior_references(batch, monkeypatch, caplog, shape):
    from app.features.pipeline import FEATURE_SET_VERSION
    from app.intraday import engine as intraday
    from app.strategy.instances.service import operate
    from app.strategy.instances.state import InstanceOp

    peer = batch.add(feature_set_version=FEATURE_SET_VERSION)
    if shape == "intact":
        batch.archive()
    eid = _runnable_event(batch, monkeypatch, seed_prior=False)
    with batch.world.engine.begin() as conn:
        operate(conn, batch.user, peer.instance_id, InstanceOp.PAUSE)
        if shape != "intact":
            items = {
                "missing-input": {},
                "missing-conclusions": {"input": {}},
                "candidate-mismatch": {"input": {"conclusions": []}},
                "version-mismatch": {"input": {"conclusions": []}},
            }[shape]
            _seed_prior(
                conn,
                batch,
                items,
                candidate_signal_ids=[peer.candidate_signal_id] if shape != "version-mismatch" else [],
                strategy_version_ids=[peer.strategy_version_id] if shape != "candidate-mismatch" else [],
            )

    monkeypatch.setattr(intraday, "publish", lambda *_: None)
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    before = _intraday_products(batch)
    result = intraday.handoff(batch.world.settings, eid, None)
    if shape == "intact":
        assert result == 1
        ((projection,),) = contents(batch.world, intraday.signal_event_projections)
        assert projection.instance_ids == [batch.owner.instance]
        (current,) = [row for row in contents(batch.world, suggestions)[0] if row.seq_no == 2]
        assert set(current.candidate_signal_ids) == {
            peer.candidate_signal_id, projection.candidate_signal_id
        }
        ((source,),) = contents(batch.world, intraday.signal_events)
        assert set(current.strategy_version_ids) == {
            peer.strategy_version_id, source.strategy_version_id
        }
    else:
        assert result == 0
        assert "intraday_handoff_failed:ValueError" in caplog.text
        assert contents(batch.world, intraday.signal_event_projections) == [[]]
        assert _intraday_products(batch) == before


@pytest.mark.parametrize("scenario", ["flip", "stale", "zero-match"])
def test_intraday_without_prior_commits_projection(batch, monkeypatch, caplog, scenario):
    from app.intraday import engine as intraday

    if scenario == "zero-match":
        eid = _zero_match_event(batch, monkeypatch, [], seed_prior=False)
    else:
        eid = _runnable_event(batch, monkeypatch, seed_prior=False, trigger=scenario)
    monkeypatch.setattr(intraday, "publish", lambda *_: None)
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    assert intraday.handoff(batch.world.settings, eid, None) == int(scenario == "flip")
    (projection,), versions = contents(batch.world, intraday.signal_event_projections, suggestions)
    assert projection.event_id == eid
    assert projection.instance_ids == ([] if scenario == "zero-match" else [batch.owner.instance])
    assert (projection.candidate_signal_id is not None) == (scenario == "flip")
    assert [row.seq_no for row in versions] == ([1] if scenario == "flip" else [])
    assert "intraday_handoff_failed" not in caplog.text


@pytest.mark.parametrize("change", ["resume-before", "resume-after", "resume-empty", "create", "derive", "pause"])
def test_intraday_freezes_rechecked_instances(batch, monkeypatch, caplog, change):
    from app.intraday import engine as intraday
    from app.signals import locks
    from app.strategy.instances import creation
    from app.strategy.instances.service import operate
    from app.strategy.instances.state import InstanceOp

    eid = _runnable_event(batch, monkeypatch)
    engine = batch.world.engine
    a, b = batch.owner.instance, uuid.UUID(int=1)
    peer = batch.add("sell")
    with engine.begin() as conn:
        version = conn.scalar(
            select(strategy_instances.c.strategy_version_id).where(strategy_instances.c.id == a)
        )
        operate(conn, batch.user, peer.instance_id, InstanceOp.PAUSE)
        _id(
            conn,
            plan_drafts,
            user_id=batch.user,
            security_code=CODE,
            action="buy",
            signal_ids=[peer.candidate_signal_id],
            created_at=BASE,
            expires_at=_bj(9),
        )
        service.transition(
            conn,
            service.owned_signal(conn, batch.user, peer.candidate_signal_id),
            "drafted",
            "user",
            BASE,
        )
        service.add_reason(
            conn,
            user_id=batch.user,
            signal_id=peer.candidate_signal_id,
            snapshot_id=peer.signal.snapshot_id,
            code="LOSS_STREAK_PAUSE",
            release=service.condition("LOSS_STREAK_PAUSE"),
            at=BASE,
            evidence=[],
        )
        if change == "resume-empty":
            operate(conn, batch.user, a, InstanceOp.PAUSE)
        if change != "create":
            conn.execute(
                insert(strategy_instances).values(
                    id=b,
                    user_id=batch.user,
                    account_id=batch.account,
                    scope="account",
                    horizon="short",
                    strategy_version_id=version,
                    origin="user",
                    status="active",
                    created_at=BASE,
                )
            )
            if change == "derive":
                derived = creation.patch(conn, batch.user, b, {"param_overrides": {"period": 2}})
                assert derived.derived_strategy_version_id is not None
            else:
                operate(conn, batch.user, b, InstanceOp.PAUSE)

    checkpoint, committed = Event(), Event()
    reader = []
    statements = []
    held = []
    match_ranges = []
    original_prelock, original_matching = locks.prelock, intraday.matching

    def barrier():
        checkpoint.set()
        assert committed.wait(WATCHDOG)

    def prelock(conn, *args, **kwargs):
        if change in {"create", "derive", "pause"} and not checkpoint.is_set():
            barrier()
        result = original_prelock(conn, *args, **kwargs)
        if change in {"resume-before", "resume-empty"} and not checkpoint.is_set():
            barrier()
        return result

    def matching(conn, *args):
        if change == "resume-after" and not checkpoint.is_set():
            barrier()
        start = len(statements)
        result = original_matching(conn, *args)
        match_ranges.append((start, len(statements)))
        return result

    def trace(conn, cursor, sql, params, context, many):
        if not reader and "pg_advisory_xact_lock" in sql:
            reader.append(conn.connection.driver_connection.info.backend_pid)
        if reader and conn.connection.driver_connection.info.backend_pid == reader[0]:
            statements.append(sql)
            if "FOR UPDATE OF strategy_instances" in sql:
                held.append((len(statements) - 1, [v for k, v in params.items() if "param_" in k]))

    monkeypatch.setattr(locks, "prelock", prelock)
    monkeypatch.setattr(intraday, "matching", matching)
    monkeypatch.setattr(intraday, "publish", lambda *_: None)
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    with _watch_engine(engine, trace), ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(intraday.handoff, batch.world.settings, eid, None)
        try:
            assert checkpoint.wait(WATCHDOG)
            with engine.begin() as writer:
                assert writer.connection.driver_connection.info.backend_pid != reader[0]
                if change == "create":
                    b = creation.create(
                        writer,
                        batch.user,
                        is_admin=False,
                        version_id=version,
                        account_id=batch.account,
                        scope="account",
                        security_code=None,
                        horizon="short",
                        overrides=None,
                        budget=None,
                        risk_config=batch.world.settings.business.risk_controls,
                    )["id"]
                elif change == "derive":
                    creation.patch(writer, batch.user, b, {"param_overrides": {}})
                elif change == "pause":
                    operate(writer, batch.user, a, InstanceOp.PAUSE)
                else:
                    operate(writer, batch.user, b, InstanceOp.RESUME)
            with engine.connect() as observer:
                row = observer.execute(
                    select(strategy_instances).where(
                        strategy_instances.c.id == (a if change == "pause" else b)
                    )
                ).one()
                assert row.status == ("paused" if change == "pause" else "active")
                assert (row.derived_strategy_version_id or row.strategy_version_id) == version
        finally:
            committed.set()
        assert future.result(WATCHDOG) == int(change != "pause")
    expected = {"resume-after": {a}, "pause": set(), "resume-empty": {b}}.get(change, {a, b})
    with engine.connect() as observer:
        ordered = observer.scalars(
            select(strategy_instances.c.id)
            .where(strategy_instances.c.id.in_(expected))
            .order_by(strategy_instances.c.created_at, strategy_instances.c.id)
        ).all()
    ((projection,),) = contents(batch.world, intraday.signal_event_projections)
    assert (projection.event_id, projection.user_id, projection.instance_ids) == (
        eid,
        batch.user,
        ordered,
    )
    if ordered:
        assert projection.instance_id == ordered[0] and projection.candidate_signal_id is not None
    if change.startswith("resume"):
        assert b < a
    if change == "resume-before":
        assert ordered == [a, b]
    initial_savepoint = next(i for i, sql in enumerate(statements) if sql.startswith("SAVEPOINT"))
    outer = statements[:initial_savepoint]
    assert "pg_advisory_xact_lock" in outer[0] and "pg_advisory_xact_lock" in outer[1]
    assert "FROM app.signal_event_projections" in outer[2]
    (span,) = match_ranges
    assert all("FOR UPDATE" not in sql for sql in statements[slice(*span)])
    rollbacks = [i for i, sql in enumerate(statements) if sql.startswith("ROLLBACK TO SAVEPOINT")]
    if change == "resume-after":
        assert not rollbacks and b not in held[0][1]
    else:
        (rollback,) = rollbacks
        assert not any(
            sql.startswith(("INSERT", "UPDATE", "DELETE")) for sql in statements[:rollback]
        )
        if expected:
            locked_at, keys = next((i, keys) for i, keys in held if i > rollback)
            assert keys == sorted(expected)
            assert "ORDER BY app.strategy_instances.id" in statements[locked_at]
            for table in ["non_executable_reasons", "plan_drafts"]:
                assert any(
                    f"FOR UPDATE OF {table}" in sql for sql in statements[locked_at + 1 : span[0]]
                )
    before = _intraday_products(batch)
    (view,) = _task_replay(batch, monkeypatch, eid)
    assert view["instance_ids"] == list(map(str, ordered))
    assert contents(batch.world, intraday.signal_event_projections) == [[projection]]
    assert _intraday_products(batch) == before and "intraday_handoff_failed" not in caplog.text


SIGNALS_PATH = "/api/v1/candidate-signals"
DISMISS_TABLES = (*TABLES, plan_drafts, plan_draft_confirmations, action_plans, plan_versions)


def _post_dismiss(client: TestClient, sid: uuid.UUID) -> Response:
    response: Response = client.post(f"{SIGNALS_PATH}/{sid}/dismiss", json={"note": "虚构备注"})
    return response


def _assert_transition_error(
    response: Response, source: str = "expired", target: str = "dismissed"
) -> None:
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "INVALID_STATE_TRANSITION"
    assert error["details"] == {"from": source, "to": target, "allowed": []}


def _backend_pid(conn: Connection) -> int:
    driver = conn.connection.driver_connection
    assert driver is not None
    return int(driver.info.backend_pid)


@contextmanager
def _sql_trace(engine: Engine) -> Iterator[dict[int, list[tuple[str, Any]]]]:
    """Record attempted writes (including CTEs), clock queries and transaction outcomes by PID."""
    trace: dict[int, list[tuple[str, Any]]] = {}

    def entries(conn: Connection) -> list[tuple[str, Any]]:
        return trace.setdefault(_backend_pid(conn), [])

    def before(
        conn: Connection,
        cursor: object,
        statement: str,
        parameters: Mapping[str, Any],
        context: object,
        many: bool,
    ) -> None:
        log = entries(conn)
        if re.search(r"\b(?:INSERT INTO|UPDATE [\w.]+ SET|DELETE FROM)\b", statement, re.I):
            log.append(("write", statement))
        if "pg_advisory_xact_lock" in statement and ",74)" in statement:
            log.append(("owner", parameters["owner"]))
        if "clock_timestamp()" in statement:
            log.append(("clock_sql", statement))
        if "checked_at" in parameters:
            log.append(("predicate", parameters["checked_at"]))

    def commit(conn: Connection) -> None:
        entries(conn).append(("commit", None))

    def rollback(conn: Connection) -> None:
        entries(conn).append(("rollback", None))

    with (
        _listen(engine, "before_cursor_execute", before),
        _listen(engine, "commit", commit),
        _listen(engine, "rollback", rollback),
    ):
        yield trace


@contextmanager
def _listen(
    target: Connection | Engine, name: str, callback: Callable[..., object], **options: bool
) -> Iterator[None]:
    event.listen(target, name, callback, **options)
    try:
        yield
    finally:
        event.remove(target, name, callback)


def _trace_values(log: list[tuple[str, Any]], kind: str) -> list[Any]:
    return [value for name, value in log if name == kind]


def _dismiss_history(batch: Batch, sid: uuid.UUID) -> list[RowMapping]:
    with batch.world.engine.connect() as conn:
        return [
            row._mapping
            for row in conn.execute(
                select(candidate_signal_events).where(candidate_signal_events.c.signal_id == sid)
            )
        ]


@pytest.mark.parametrize("offset", ["Z", "+08:00"])
@pytest.mark.parametrize("delta", [-1, 0, 1, None], ids=["minus1us", "equal", "plus1us", "null"])
def test_dismiss_production_expiry_predicate(
    batch: Batch, offset: str, delta: int | None, record_property: Callable[[str, object], None]
) -> None:
    sample = BASE + dt.timedelta(hours=2)
    tz = dt.UTC if offset == "Z" else BASE.tzinfo
    until = None if delta is None else sample.astimezone(tz) + dt.timedelta(microseconds=delta)
    sid = batch.add(valid_until=until).candidate_signal_id
    db = batch.world.engine
    c = candidate_signals.c
    predicate = select(service.expired_at(c, bindparam("checked_at", sample)).is_(True)).where(
        c.id == sid, c.user_id == batch.user, c.created_at == BASE
    )
    executed: list[tuple[str, dict[str, Any]]] = []

    def capture(
        conn: Connection,
        cursor: object,
        statement: str,
        params: dict[str, Any],
        context: object,
        many: bool,
    ) -> None:
        executed.append((statement, params.copy()))

    with db.connect() as conn, _listen(conn, "after_cursor_execute", capture):
        rejected = delta is not None and delta <= 0
        assert conn.execute(predicate).scalar_one() is rejected
    ((sql, params),) = executed
    assert params["checked_at"] == sample
    record_property("expiry_select", f"{sql} {params}")

    client = batch.world.client(batch.owner)
    before = contents(batch.world, *DISMISS_TABLES)
    hits: list[Connection] = []

    def fixed_sample(
        conn: Connection,
        clause: Executable,
        multi: list[dict[str, Any]],
        params: dict[str, Any],
        options: Mapping[str, object],
    ) -> tuple[Executable, list[dict[str, Any]], dict[str, Any]]:
        if options.get("signal_clock_sample"):
            assert "clock_timestamp()" in str(clause)
            hits.append(conn)
            return text("SELECT CAST(:sample AS timestamptz)"), [], {"sample": sample}
        return clause, multi, params

    # Only the HTTP transaction gets the fixed SQL scalar. Never change database_now itself.
    with ExitStack() as listeners, _sql_trace(db) as trace:

        def attach(conn: Connection) -> None:
            listeners.enter_context(_listen(conn, "before_execute", fixed_sample, retval=True))

        listeners.enter_context(_listen(db, "engine_connect", attach))
        response = _post_dismiss(client, sid)
    assert len(hits) == 1
    (log,) = trace.values()
    assert _trace_values(log, "predicate") == [sample]
    if rejected:
        _assert_transition_error(response)
        assert not _trace_values(log, "write")
        assert contents(batch.world, *DISMISS_TABLES) == before
    else:
        assert response.status_code == 200
        assert response.json() == {"state": "dismissed"}
        (stored,) = contents(batch.world, candidate_signals)[0]
        assert stored._mapping["state"] == "dismissed"
        assert stored._mapping["state_changed_at"] == sample
        assert len(_trace_values(log, "write")) == 2
        (change,) = [e for e in _dismiss_history(batch, sid) if e["to_state"] == "dismissed"]
        assert change["at"] == sample
        assert change["from_state"] == "open"
        saved = contents(batch.world, *DISMISS_TABLES)
        with _sql_trace(db) as retry:
            again = _post_dismiss(client, sid)
        assert again.status_code == 200
        assert again.json() == response.json()
        (second,) = retry.values()
        assert not _trace_values(second, "clock_sql")
        assert not _trace_values(second, "write")
        assert contents(batch.world, *DISMISS_TABLES) == saved


def _enabled_candidate_trigger(conn: Connection, sid: uuid.UUID) -> bool:
    return (
        conn.scalar(
            text("""
        SELECT t.tgenabled IN ('O', 'A') AND current_setting('session_replication_role') = 'origin'
        FROM pg_trigger t
        WHERE t.tgrelid = (SELECT tableoid FROM app.candidate_signals WHERE id = :id)
          AND t.tgname = 'trg_candidate_signals_restrict_update'
    """),
            {"id": sid},
        )
        is True
    )


def _dismiss_wait(
    batch: Batch, variant: str, record_property: Callable[[str, object], None]
) -> None:
    db = batch.world.engine
    client = batch.world.client(batch.owner)
    at = recent_session(batch)
    with db.connect() as conn:
        start = service.database_now(conn)
    until = start + dt.timedelta(seconds=120)
    cross_clock = start if variant == "cross" else None
    sid = batch.add(at=at, valid_until=until).candidate_signal_id
    initial = at if variant != "future-row" else until - dt.timedelta(seconds=10)
    where = candidate_signals.c.id == sid
    if initial != at:
        with db.begin() as conn:
            conn.execute(update(candidate_signals).where(where).values(state_changed_at=initial))
    before = contents(batch.world, *DISMISS_TABLES)
    consumed: list[tuple[str, dt.datetime]] = []
    pids: list[int] = []
    arrived = Event()

    def observe_result(
        conn: Connection,
        clause: Executable,
        multi: object,
        params: object,
        options: Mapping[str, object],
        result: CursorResult[Any],
    ) -> None:
        sql = result.context.statement
        pid = _backend_pid(conn)
        if "pg_advisory_xact_lock" in sql and ",74)" in sql:
            pids.append(pid)
            arrived.set()
        if not pids or pid != pids[0]:
            return
        # Observe the caller's actual fetch, without fetching a second value/row.
        if "FROM app.candidate_signals" in sql and sql.endswith("FOR UPDATE"):
            one_or_none = result.one_or_none

            def locked() -> Row[Any]:
                row = one_or_none()
                assert row is not None
                consumed.append(("locked", row._mapping["state_changed_at"]))
                return row

            fetches.enter_context(patch.object(result, "one_or_none", locked))
        if "clock_timestamp()" in sql:
            scalar_one = result.scalar_one

            def sampled() -> dt.datetime:
                value: dt.datetime = scalar_one()
                if cross_clock is not None and options.get("signal_clock_sample"):
                    value = cross_clock
                consumed.append(("sampled", value))
                return value

            fetches.enter_context(patch.object(result, "scalar_one", sampled))
        if "checked_at" in result.context.compiled_parameters[0]:
            consumed.append(("predicate", result.context.compiled_parameters[0]["checked_at"]))

    with (
        ThreadPoolExecutor(1) as pool,
        _watch_engine(db, lambda *_: None),
        _sql_trace(db) as trace,
        ExitStack() as fetches,
        _listen(db, "after_execute", observe_result),
    ):
        with db.begin() as holder, db.connect() as observer:
            assert _enabled_candidate_trigger(holder, sid)
            service.owned_signal(holder, batch.user, sid, lock=True)
            holder_pid = holder.scalar(text("SELECT pg_backend_pid()"))
            pending = pool.submit(_post_dismiss, client, sid)
            assert arrived.wait(WATCHDOG)
            (waiter,) = pids
            assert waiter != holder_pid
            _wait_for(
                lambda: observer.scalar(
                    text("SELECT :holder = ANY(pg_blocking_pids(:waiter))"),
                    {"holder": holder_pid, "waiter": waiter},
                )
            )
            if cross_clock is not None:
                # waiter 仍被行锁挡住时，推进它将读取的时钟。
                assert cross_clock < until
                cross_clock = until
            else:
                assert service.database_now(observer) < until
            if variant == "reread":
                holder.execute(
                    update(candidate_signals).where(where).values(state_changed_at=until)
                )
        result = pending.result(WATCHDOG)
    holder_writes = _trace_values(trace[holder_pid], "write")
    if variant == "reread":
        (only_update,) = holder_writes
        assert re.search(r"SET state_changed_at=[^,]+ WHERE ", only_update)
    else:
        assert not holder_writes
    expected_row = until if variant == "reread" else initial
    assert consumed[0] == ("locked", expected_row)
    assert consumed[1][0] == "sampled"
    t = consumed[1][1]
    checked = max(t, expected_row)
    assert consumed[2] == ("predicate", checked)
    log = trace[waiter]
    record_property("row_lock_pids", (holder_pid, waiter))
    record_property("dismiss_clock", (t.isoformat(), expected_row.isoformat(), until.isoformat()))
    (sql,) = _trace_values(log, "clock_sql")
    assert sql.lower().startswith("select clock_timestamp()")
    assert _trace_values(log, "predicate") == [checked]
    if variant == "cross":
        assert initial <= start < until <= t
        assert t == until
    elif variant == "future-row":
        assert t < initial < until
    else:
        assert initial <= t < until

    with db.connect() as conn:
        assert _enabled_candidate_trigger(conn, sid)
    after = contents(batch.world, *DISMISS_TABLES)
    if variant in {"cross", "reread"}:
        _assert_transition_error(result)
        assert len(consumed) == 3
        assert log[-1][0] == "rollback"
        assert not _trace_values(log, "write")
        (original,), (stored,) = before[0], after[0]
        assert dict(stored._mapping) == {**original._mapping, "state_changed_at": expected_row}
        assert after[1:] == before[1:]
    else:
        assert result.status_code == 200
        (stored,) = after[0]
        assert stored._mapping["state"] == "dismissed"
        assert stored._mapping["state_changed_at"] == checked
        (change,) = [e for e in _dismiss_history(batch, sid) if e["to_state"] == "dismissed"]
        assert change["at"] == checked
        assert change["from_state"] == "open"
        kinds = [kind for kind, _ in log]
        assert kinds.index("predicate") < kinds.index("write")
        assert kinds[-1] == "commit"


@pytest.mark.parametrize("variant", ["wall-clock", "future-row"])
def test_dismiss_samples_database_clock_after_row_lock(
    batch: Batch, variant: str, record_property: Callable[[str, object], None]
) -> None:
    """会让它失败的错误实现：wall-clock 抓 dismiss 在拿到行锁之前采样时钟（锁前采样）；
    future-row 抓 checked_at 未取 max(锁后采样, 行 state_changed_at)，只用锁后采样。
    """
    _dismiss_wait(batch, variant, record_property)


@pytest.mark.parametrize("variant", ["cross", "reread"])
def test_dismiss_wait_crosses_valid_until(
    batch: Batch, variant: str, record_property: Callable[[str, object], None]
) -> None:
    """会让它失败的错误实现：cross 抓 dismiss 在拿到行锁之前采样时钟、过期判定把
    valid_until <= checked_at 写成 <（等锁期间时钟恰好走到 valid_until 时放行）、过期仍写入 dismissed；
    reread 抓 checked_at 用锁前读到的旧行或忽略锁后重读行的 state_changed_at，使本应过期的候选被放行。
    """
    _dismiss_wait(batch, variant, record_property)


def test_dismiss_expired_replays_without_writes(batch: Batch) -> None:
    at = recent_session(batch)
    sid, draft, mark, _, _ = _interrupted_candidate(
        batch, "manual", at=at, valid_until=at + dt.timedelta(hours=1)
    )
    history = _dismiss_history(batch, sid)
    assert any(
        e["id"] == mark and e["detail"]["pending_draft_ids"] == [str(draft)] for e in history
    )
    assert all(e["to_state"] not in {"expired", "dismissed"} for e in history)
    before = contents(batch.world, *DISMISS_TABLES)
    client = batch.world.client(batch.owner)
    for _ in range(3):
        with _sql_trace(batch.world.engine) as trace:
            _assert_transition_error(_post_dismiss(client, sid))
        (log,) = trace.values()
        assert log[-1][0] == "rollback"
        assert not _trace_values(log, "write")
        assert contents(batch.world, *DISMISS_TABLES) == before


@pytest.mark.parametrize(
    "state",
    ["dismissed", "confirmed", "expired", "invalidated", "superseded", "foreign", "missing"],
)
def test_dismiss_terminal_and_ownership_before_clock(batch: Batch, state: str) -> None:
    at = recent_session(batch)
    sid = batch.add(at=at, valid_until=at + dt.timedelta(hours=1)).candidate_signal_id
    user = batch.owner
    if state == "missing":
        sid = uuid.uuid4()
    elif state == "foreign":
        user = batch.world.owner(with_suggestion=False)
    else:
        with batch.world.engine.begin() as conn:
            service.transition(conn, service.owned_signal(conn, batch.user, sid), state, "user", at)
    client = batch.world.client(user)
    before = contents(batch.world, *DISMISS_TABLES)
    with _sql_trace(batch.world.engine) as trace:
        response = _post_dismiss(client, sid)
    (log,) = trace.values()
    assert not _trace_values(log, "write")
    assert not _trace_values(log, "clock_sql")
    if state == "dismissed":
        assert response.status_code == 200
        assert response.json() == {"state": state}
    elif state in {"foreign", "missing"}:
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "NOT_FOUND"
    else:
        _assert_transition_error(response, state)
    assert contents(batch.world, *DISMISS_TABLES) == before


@pytest.mark.parametrize("delta", [0, 1], ids=["equal", "after"])
def test_dismiss_future_row_get_still_open(batch: Batch, delta: int) -> None:
    at = recent_session(batch)
    with batch.world.engine.connect() as conn:
        until = service.database_now(conn) + dt.timedelta(days=1)
    sid = batch.add(at=at, valid_until=until).candidate_signal_id
    with batch.world.engine.begin() as conn:
        conn.execute(
            update(candidate_signals)
            .where(candidate_signals.c.id == sid)
            .values(state_changed_at=until + dt.timedelta(microseconds=delta))
        )
    client = batch.world.client(batch.owner)
    before = contents(batch.world, *DISMISS_TABLES)
    assert client.get(f"{SIGNALS_PATH}/{sid}").json()["state"] == "open"
    _assert_transition_error(_post_dismiss(client, sid))
    with batch.world.engine.connect() as conn:
        assert service.database_now(conn) < until
    assert contents(batch.world, *DISMISS_TABLES) == before


@pytest.mark.parametrize("peer", ["archive", "schedule", "confirm", "dismiss", "list", "detail"])
@pytest.mark.parametrize("dismiss_first", [True, False], ids=["dismiss-first", "peer-first"])
def test_dismiss_concurrent_entry_points(
    batch: Batch, record_property: Callable[[str, object], None], peer: str, dismiss_first: bool
) -> None:
    if peer == "confirm":
        draft, body, client = _draft(batch, count=1)
        sid = uuid.UUID(draft["signal_ids"][0])
    else:
        client = batch.world.client(batch.owner)
        sid = batch.add().candidate_signal_id
    if peer in {"archive", "schedule"}:
        batch.restrict(_bj(8))
    if peer == "schedule":
        batch.archive()
        (reason,) = contents(batch.world, non_executable_reasons)[0]
        reason_id = reason._mapping["id"]
    before = dict(zip(DISMISS_TABLES, contents(batch.world, *DISMISS_TABLES), strict=True))
    prior = {e["id"] for e in _dismiss_history(batch, sid)}

    def dismiss() -> Response:
        return _post_dismiss(client, sid)

    def other() -> object:
        if peer == "archive":
            if dismiss_first:
                with pytest.raises(
                    ValueError, match=r"^suggestion_candidate_mismatch_or_terminal$"
                ):
                    batch.archive()
                return None
            return batch.archive()
        if peer == "schedule":
            return batch.schedule(_bj(8))
        if peer == "confirm":
            return client.post(f"/api/v1/plan-drafts/{draft['id']}/confirm", json=body)
        if peer == "dismiss":
            return dismiss()
        if peer == "detail":
            return client.get(f"{SIGNALS_PATH}/{sid}")
        return client.get(SIGNALS_PATH)

    calls = (dismiss, other) if dismiss_first else (other, dismiss)
    with _sql_trace(batch.world.engine) as trace:
        first, second = serialize(batch, record_property, *calls)
    actors = [log for log in trace.values() if _trace_values(log, "owner")]
    assert len(actors) == 2
    (response, result), (own_log, peer_log) = (
        ((first, second), actors) if dismiss_first else ((second, first), actors[::-1])
    )
    confirmed = peer == "confirm" and not dismiss_first
    if confirmed:
        _assert_transition_error(response, "confirmed")
    else:
        assert response.status_code == 200
        assert response.json() == {"state": "dismissed"}
    writes = _trace_values(own_log, "write")
    if confirmed or (peer == "dismiss" and not dismiss_first):
        assert not writes
        assert not _trace_values(own_log, "clock_sql")
    else:
        assert len(writes) == 2
        assert len(_trace_values(own_log, "clock_sql")) == 1
    assert own_log[-1][0] == ("rollback" if confirmed else "commit")
    assert peer_log[-1][0] == (
        "rollback" if dismiss_first and peer in {"archive", "confirm"} else "commit"
    )

    after = dict(zip(DISMISS_TABLES, contents(batch.world, *DISMISS_TABLES), strict=True))
    (stored,) = after[candidate_signals]
    changed_tables = {table for table in DISMISS_TABLES if before[table] != after[table]}
    expected_tables = {candidate_signals, candidate_signal_events}
    terminal = "confirmed" if confirmed else "dismissed"
    assert stored._mapping["state"] == terminal
    changes = [e for e in _dismiss_history(batch, sid) if e["id"] not in prior]
    assert all("interruption_ids" not in (e["detail"] or {}) for e in changes)
    expected = [("open", "dismissed")]
    if peer == "archive":
        if dismiss_first:
            assert result is None
        else:
            expected_tables.update(
                {
                    non_executable_reasons,
                    reason_status_events,
                    data_snapshots,
                    suggestions,
                    suggestion_threads,
                }
            )
            (reason,) = after[non_executable_reasons]
            (version,) = after[suggestions]
            (thread,) = after[suggestion_threads]
            assert reason._mapping["status"] == "active"
            assert reason._mapping["code"] == "COOLING_OFF"
            assert thread._mapping["current_suggestion_id"] == version._mapping["id"]
            execution = version._mapping["executability"]
            assert execution["status"] == "blocked"
            assert result["suggestion"]["executability"] == execution
            assert execution["blocked_signal_ids"] == [str(sid)]
            assert execution["reason_ids"] == [str(reason._mapping["id"])]
            assert len(after[data_snapshots]) == len(before[data_snapshots]) + 1
            expected = [("open", "blocked"), ("blocked", "dismissed")]
    elif peer == "schedule":
        expected_tables.update({non_executable_reasons, reason_status_events})
        (reason,) = after[non_executable_reasons]
        statuses = after[reason_status_events]
        assert result == [reason_id]
        assert reason._mapping["status"] == "released"
        assert [
            r._mapping["reason_id"] for r in statuses if r._mapping["to_status"] == "released"
        ] == [reason_id]
        expected = (
            [("blocked", "dismissed")]
            if dismiss_first
            else [("blocked", "released"), ("released", "dismissed")]
        )
    elif peer == "confirm":
        expected = [("drafted", terminal)]
        (original,) = after[plan_drafts]
        if dismiss_first:
            _assert_transition_error(result, "dismissed", "drafted")
            assert not _trace_values(peer_log, "write")
            assert original._mapping["status"] == "pending"
        else:
            assert result.status_code == 201, result.text
            expected_tables.update(
                {plan_drafts, plan_draft_confirmations, action_plans, plan_versions}
            )
            (confirmation,) = after[plan_draft_confirmations]
            (plan,) = after[action_plans]
            assert str(plan._mapping["id"]) == result.json()["plan_id"]
            assert confirmation._mapping["plan_id"] == plan._mapping["id"]
            assert confirmation._mapping["draft_id"] == original._mapping["id"]
            (version,) = after[plan_versions]
            assert version._mapping["plan_id"] == plan._mapping["id"]
            assert version._mapping["version_no"] == result.json()["plan_version_no"] == 1
            assert original._mapping["status"] == "confirmed"
    elif peer == "dismiss":
        assert result.status_code == 200
        assert result.json() == response.json()
        assert len(_trace_values(peer_log, "write")) == (0 if dismiss_first else 2)
        assert len(_trace_values(peer_log, "clock_sql")) == int(not dismiss_first)
    else:
        assert result.status_code == 200
        view = result.json() if peer == "detail" else result.json()["items"][0]
        assert view["id"] == str(sid)
        assert view["state"] == ("dismissed" if dismiss_first else "open")
        assert not _trace_values(peer_log, "write")
        assert client.get(f"{SIGNALS_PATH}/{sid}").json()["state"] == "dismissed"
    assert sorted((e["from_state"], e["to_state"]) for e in changes) == sorted(expected)
    assert changed_tables == expected_tables


def test_expired_candidate_pagination_and_legacy_cooling(batch: Batch) -> None:
    at = recent_session(batch)
    until = at + dt.timedelta(hours=1)
    first = batch.add(at=at, valid_until=until)
    second = batch.add(at=at, valid_until=until)
    live = batch.add(at=at, code="999993.SH")
    terminal = batch.add(at=at, valid_until=until)
    sid = first.candidate_signal_id
    with batch.world.engine.begin() as conn:
        service.transition(
            conn,
            service.owned_signal(conn, batch.user, terminal.candidate_signal_id),
            "dismissed",
            "user",
            at,
        )
        rid = service.add_reason(
            conn,
            user_id=batch.user,
            signal_id=sid,
            snapshot_id=first.signal.snapshot_id,
            code="COOLING_OFF",
            release=release_condition("COOLING_OFF", at=until),
            at=at,
            evidence=[],
        )
        assert service.release_due_schedule_reasons(conn, user_id=batch.user, at=until) == [rid]
    batch.restrict(None, at=at)
    with batch.world.engine.connect() as conn:
        legacy = service.legacy_cooling(batch.user, service.database_now(conn))
        assert conn.scalar(select(legacy.c.cooling_reason_id).where(legacy.c.id == sid)) == rid

    client = batch.world.client(batch.owner)
    params = {"state": "expired", "limit": 1}
    page = client.get(SIGNALS_PATH, params=params).json()
    (one,) = page["items"]
    assert page["next_cursor"]
    last = client.get(SIGNALS_PATH, params={**params, "cursor": page["next_cursor"]}).json()
    (two,) = last["items"]
    assert last["next_cursor"] is None
    assert {one["id"], two["id"]} == {str(sid), str(second.candidate_signal_id)}
    assert one["state"] == two["state"] == "expired"
    (only_open,) = client.get(SIGNALS_PATH, params={"state": "open"}).json()["items"]
    assert only_open["id"] == str(live.candidate_signal_id)
    assert (
        client.get(f"{SIGNALS_PATH}/{terminal.candidate_signal_id}").json()["state"] == "dismissed"
    )
    _assert_transition_error(_post_dismiss(client, sid))
    assert client.get(f"{SIGNALS_PATH}/{sid}").json()["state"] == "expired"
    history = client.get(f"{SIGNALS_PATH}/{sid}/events").json()["items"]
    assert {e["to"] for e in history} == {"open"}


@pytest.mark.parametrize(
    "case", ["single", "mixed", "expired-terminal", "version", "foreign", "missing"]
)
def test_expired_candidate_generate_precedence(batch: Batch, case: str) -> None:
    at = recent_session(batch)
    row = batch.add(at=at, valid_until=at + dt.timedelta(hours=1))
    sid = row.candidate_signal_id
    ids = [sid]
    if case == "foreign":
        foreign = batch.world.owner(with_suggestion=False)
        batch.world.candidate_reasons(foreign, at)
        with batch.world.engine.connect() as conn:
            ids.append(
                conn.execute(
                    select(candidate_signals.c.id).where(
                        candidate_signals.c.user_id == foreign.user
                    )
                ).scalar_one()
            )
    elif case == "missing":
        ids.append(uuid.uuid4())
    elif case == "mixed":
        ids.append(batch.add(at=at).candidate_signal_id)
    elif case in {"expired-terminal", "version"}:
        with batch.world.engine.begin() as conn:
            if case == "version":
                conn.execute(
                    update(strategy_versions)
                    .where(strategy_versions.c.id == row.strategy_version_id)
                    .values(lifecycle="retired")
                )
            else:
                service.transition(
                    conn, service.owned_signal(conn, batch.user, sid), "dismissed", "user", at
                )
    before = contents(batch.world, *DISMISS_TABLES)
    response = batch.world.client(batch.owner).post(
        "/api/v1/plan-drafts", json={"signal_ids": list(map(str, ids))}
    )
    if case in {"foreign", "missing"}:
        assert response.status_code == 400
        assert response.json()["error"]["details"]["fields"] == [
            {"field": "signal_ids", "issue": "not_found"}
        ]
    elif case == "version":
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "STRATEGY_VERSION_NOT_RUNNABLE"
    else:
        _assert_transition_error(response, target="drafted")
    assert contents(batch.world, *DISMISS_TABLES) == before


@pytest.mark.parametrize("case", ["candidate", "draft", "confirmed"])
def test_expired_candidate_confirm_precedence(batch: Batch, case: str) -> None:
    # The candidate expires before the draft; the real confirm route observes each instant.
    draft, body, client = _draft(batch, count=1, valid_until=BASE + dt.timedelta(minutes=3))
    url = f"/api/v1/plan-drafts/{draft['id']}/confirm"
    if case == "confirmed":
        original = client.post(url, json=body)
        assert original.status_code == 201, original.text
    batch.world.at = BASE + dt.timedelta(minutes=3)
    if case in {"draft", "confirmed"}:
        batch.world.at = dt.datetime.fromisoformat(draft["valid_until"])
    else:
        # Current generation aligns these deadlines. Model a stored pending draft with
        # a later deadline at INSERT so confirm reaches its candidate recheck.
        with batch.world.engine.begin() as conn:
            legacy_id = _id(
                conn,
                plan_drafts,
                user_id=batch.user,
                security_code=draft["security_code"],
                signal_ids=[uuid.UUID(i) for i in draft["signal_ids"]],
                action="buy",
                created_at=BASE,
                expires_at=batch.world.at + dt.timedelta(hours=1),
            )
        url = f"/api/v1/plan-drafts/{legacy_id}/confirm"
    before = contents(batch.world, *DISMISS_TABLES)
    response = client.post(url, json=body)
    if case == "candidate":
        _assert_transition_error(response, target="drafted")
    elif case == "draft":
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "PLAN_DRAFT_STALE"
    else:
        assert response.status_code == 201
        assert response.json() == original.json()
        changed = client.post(url, json={**body, "deviation_ack": not body["deviation_ack"]})
        assert changed.status_code == 409
        assert changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert contents(batch.world, *DISMISS_TABLES) == before


@pytest.mark.parametrize("driver", ["manual", "schedule", "delete", "budget", "plan"])
def test_expired_candidate_reason_release(batch: Batch, driver: str) -> None:
    from app.plans import budgets
    from app.plans.service import release_closed_plan_reasons

    at = recent_session(batch)
    until = at + dt.timedelta(hours=1)
    client = batch.world.client(batch.owner)
    db = batch.world.engine
    if driver in {"schedule", "delete"}:
        restriction = batch.restrict(_bj(8), at=at)
        sid = batch.add(at=at, valid_until=until).candidate_signal_id
        (reason,) = contents(batch.world, non_executable_reasons)[0]
        reason_id = reason._mapping["id"]
    else:
        sid, draft_id, _, reason_id, _ = _interrupted_candidate(
            batch, driver, at=at, valid_until=until
        )
    assert client.get(f"{SIGNALS_PATH}/{sid}").json()["state"] == "expired"
    listed = client.get("/api/v1/non-executable-reasons", params={"signal_ids": str(sid)})
    assert [r["id"] for r in listed.json()["items"]] == [str(reason_id)]
    if driver == "schedule":
        assert batch.schedule(_bj(8)) == [reason_id]
    elif driver == "delete":
        response = client.delete(f"{API}/{restriction}")
        assert response.status_code == 200
        assert response.json()["recheck"]["released_reason_ids"] == [str(reason_id)]
    elif driver == "manual":
        response = client.post(
            f"/api/v1/non-executable-reasons/{reason_id}/release",
            json={"confirm": True, "note": None},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "released"
    else:
        with db.begin() as conn:
            if driver == "budget":
                budgets.refresh_reasons(
                    conn,
                    batch.user,
                    [service.owned_signal(conn, batch.user, sid)],
                    service.database_now(conn),
                )
            else:
                assert release_closed_plan_reasons(conn, batch.user, CODE, uuid.uuid4()) == [
                    str(reason_id)
                ]
    (stored,), (reason,), drafts_ = contents(
        batch.world, candidate_signals, non_executable_reasons, plan_drafts
    )
    assert stored._mapping["state"] == ("blocked" if driver == "plan" else "released")
    assert reason._mapping["status"] == "released"
    if driver not in {"schedule", "delete"}:
        assert [(r._mapping["id"], r._mapping["status"]) for r in drafts_] == [
            (draft_id, "pending")
        ]
    assert client.get(f"{SIGNALS_PATH}/{sid}").json()["state"] == "expired"


def test_expired_candidate_opposite_and_frozen_products(batch: Batch) -> None:
    from app.aggregates import products
    from app.suggestions.service import carried_candidate

    at = recent_session(batch)
    until = at + dt.timedelta(minutes=10)
    row = batch.add(at=at, valid_until=until)
    sid = row.candidate_signal_id
    client = batch.world.client(batch.owner)
    assert client.get(f"{SIGNALS_PATH}/{sid}").json()["state"] == "expired"
    archived = batch.archive()["suggestion"]
    path = f"/api/v1/suggestions/{archived['id']}"
    frozen = client.get(path).json()
    assert str(sid) in frozen["candidate_signal_ids"]
    with batch.world.engine.connect() as conn:
        inst = conn.execute(
            select(strategy_instances).where(strategy_instances.c.id == row.instance_id)
        ).one()
        assert carried_candidate(conn, batch.user, row, inst, service.database_now(conn)) == {
            "blocked": True,
            "reason_ids": [],
        }
        assert CODE in products.owned_suggestions(conn, batch.user, batch.account, at)
        assert CODE not in products.owned_suggestions(conn, batch.user, batch.account, until)
    opposite = batch.add("sell", at=until + dt.timedelta(minutes=1))
    history = _dismiss_history(batch, sid)
    assert any(e["from_state"] == "open" and e["to_state"] == "blocked" for e in history)
    assert not any(e["to_state"] == "expired" for e in history)
    params = {
        "signal_ids": f"{sid},{opposite.candidate_signal_id}",
        "suggestion_id": archived["id"],
    }
    listed = client.get("/api/v1/non-executable-reasons", params=params)
    (reason,) = listed.json()["items"]
    assert reason["signal_id"] == str(sid)
    assert reason["code"] == "STRATEGY_CONFLICT"
    assert client.get(path).json() == frozen
    assert client.get(path + "/chain").json() == [frozen]
    (item,) = client.get("/api/v1/suggestions").json()["items"]
    assert item["id"] == archived["id"]
    assert item["executability_status"] == frozen["executability"]["status"]


def test_expired_candidate_intraday_publishes_stored_state(
    batch: Batch, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.intraday import engine as intraday

    at = recent_session(batch) - dt.timedelta(days=1)
    with batch.world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=at.date(), is_open=True))
    eid = _runnable_event(batch, monkeypatch, seed_prior=False, at=at)
    pushes: list[tuple[str, uuid.UUID, dict[str, Any], dt.datetime]] = []
    monkeypatch.setattr(
        intraday,
        "publish",
        lambda _, user, kind, body, at, key: pushes.append((kind, user, body, at)),
    )
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    assert intraday.handoff(batch.world.settings, eid, Mock()) == 1
    (signal,) = contents(batch.world, candidate_signals)[0]
    sid = signal._mapping["id"]
    ((_, owner, data, stamp),) = [message for message in pushes if message[0] == "candidate_signal"]
    assert (owner, data["id"], data["state"], stamp) == (
        batch.user,
        str(sid),
        signal._mapping["state"],
        at,
    )
    assert data["state"] not in service.TERMINAL
    view = batch.world.client(batch.owner).get(f"{SIGNALS_PATH}/{sid}").json()
    assert view["id"] == data["id"]
    assert view["state"] == "expired"
    assert all(e["to_state"] != "expired" for e in _dismiss_history(batch, sid))


def test_candidate_sse_replay_keeps_published_state(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, redis_url: str
) -> None:
    from unittest.mock import AsyncMock

    from fastapi import Request

    from app.api.v1 import notifications
    from app.auth.deps import get_redis, get_session_store
    from app.intraday import engine as intraday
    from app.notify.transport import publish

    at = recent_session(batch) - dt.timedelta(days=1)
    with batch.world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=at.date(), is_open=True))
    eid = _runnable_event(batch, monkeypatch, seed_prior=False, at=at)
    after_publish = at + dt.timedelta(seconds=1)
    replay_at = at

    class ReplayClock:
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return replay_at.astimezone(tz)

    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    monkeypatch.setattr(
        notifications,
        "dt",
        SimpleNamespace(datetime=ReplayClock, UTC=dt.UTC, timedelta=dt.timedelta),
    )
    # 初始重放完成后结束流，避免 TestClient 等待实时推送。
    monkeypatch.setattr(Request, "is_disconnected", AsyncMock(return_value=True))
    client = batch.world.client(batch.owner)
    assert isinstance(client.app, FastAPI)
    store = Mock()
    store.get.return_value = SimpleNamespace(user_id=str(batch.user))
    client.app.dependency_overrides[get_session_store] = lambda: store

    prefix = f"p2n06:sse:{batch.user}:"
    with Redis.from_url(redis_url, socket_timeout=2, socket_connect_timeout=2) as rds:
        client.app.dependency_overrides[get_redis] = lambda: rds
        try:
            anchor = publish(rds, batch.user, "data_status", {"synthetic": True}, at)
            assert intraday.handoff(batch.world.settings, eid, rds) == 1
            ((signal,),) = contents(batch.world, candidate_signals)
            assert signal.state in {"open", "blocked"}
            headers = {"Last-Event-ID": anchor}
            first = client.get("/api/v1/stream", headers=headers)
            assert first.status_code == 200
            assert first.headers["content-type"].startswith("text/event-stream")
            (frame,) = [
                frame for frame in first.text.split("\n\n")
                if "event: candidate_signal" in frame.splitlines()
            ]
            identifier, event, data = frame.splitlines()
            assert identifier.startswith("id: ")
            assert int(identifier.removeprefix("id: ")) > int(anchor)
            assert event == "event: candidate_signal"
            assert data.startswith("data: ")
            payload = json.loads(data.removeprefix("data: "))
            assert (payload["id"], payload["state"]) == (str(signal.id), signal.state)

            # 隔离库的虚构候选已自然到期，仅改变发布后的存储态。
            with batch.world.engine.begin() as conn:
                assert signal.valid_until < service.database_now(conn)
                conn.execute(
                    update(candidate_signals)
                    .where(candidate_signals.c.id == signal.id)
                    .values(state="drafted", state_changed_at=after_publish)
                )
            http = client.get(f"{SIGNALS_PATH}/{signal.id}")
            assert http.status_code == 200, http.text
            assert (http.json()["id"], http.json()["state"]) == (str(signal.id), "expired")
            ((updated,),) = contents(batch.world, candidate_signals)
            assert updated.state == "drafted"

            replay_at = after_publish
            replayed = client.get("/api/v1/stream", headers=headers)
            assert replayed.status_code == 200
            assert replayed.text == first.text
        finally:
            keys = list(rds.scan_iter(match=prefix + "*"))
            if keys:
                rds.delete(*keys)


def test_expired_candidate_aggregate_draft_and_release_visibility(batch: Batch) -> None:
    from app.aggregates import products

    at = recent_session(batch)
    sid, draft_id, _, reason_id, _ = _interrupted_candidate(
        batch, "manual", at=at, valid_until=at + dt.timedelta(hours=1)
    )
    client = batch.world.client(batch.owner)
    reason_path = "/api/v1/non-executable-reasons"
    release = client.post(
        f"{reason_path}/{reason_id}/release", json={"confirm": True, "note": None}
    )
    assert release.status_code == 200
    stamp = dt.datetime.fromisoformat(release.json()["released_at"])
    params = {"signal_ids": str(sid)}
    assert client.get(reason_path, params=params).json()["items"] == []
    (released,) = client.get(reason_path, params={**params, "status": "all"}).json()["items"]
    assert released["id"] == str(reason_id)
    assert released["status"] == "released"
    with batch.world.engine.connect() as conn:
        assert (
            products.reasons(conn, batch.user, batch.account, at - dt.timedelta(microseconds=1))
            == []
        )
        for check in (stamp - dt.timedelta(microseconds=1), stamp):
            reasons = products.reasons(conn, batch.user, batch.account, check)
            assert [r._mapping["id"] for r in reasons] == [reason_id]
            blocks = products.blocks(
                conn,
                batch.user,
                batch.account,
                check,
                stamp.astimezone(BASE.tzinfo).date(),
                {},
                {},
                reasons,
            )
            assert [d.id for d in blocks["pending_plan_drafts"].items] == [draft_id]
            assert [r.reason_id for r in blocks["released_reasons"].items] == (
                [reason_id] if check == stamp else []
            )
    assert client.get(f"{SIGNALS_PATH}/{sid}").json()["state"] == "expired"


@contextmanager
def _business_sql(engine: Engine) -> Iterator[list[tuple[int, str, dict[str, Any], int]]]:
    rows: list[tuple[int, str, dict[str, Any], int]] = []

    def record(
        conn: Connection,
        cursor: DBAPICursor,
        statement: str,
        params: object,
        context: object,
        many: bool,
    ) -> None:
        rows.append(
            (
                _backend_pid(conn),
                statement,
                dict(params) if isinstance(params, dict) else {},
                cursor.rowcount,
            )
        )

    with _listen(engine, "after_cursor_execute", record):
        yield rows


def _first_keys(
    log: list[tuple[int, str, dict[str, Any], int]],
) -> tuple[dict[str, list[tuple[Any, ...]]], list[str]]:
    stages = [
        "users",
        "securities",
        "strategy_instances",
        "accounts",
        "strategy_versions",
        "strategies",
        "action_plans",
        "user_restrictions",
        "candidate_signals",
        "non_executable_reasons",
        "suggestion_threads",
        "suggestions",
        "plan_drafts",
        "plan_conditions",
        "alert_rules",
        "data_snapshots",
        "engine_policies",
        "signal_events",
        "notifications",
        "user_data_licences",
        "market_rule_versions",
    ]
    keys: dict[str, list[tuple[Any, ...]]] = {}
    writes = []
    last = -1
    for _, sql, params, count in log:
        dml = re.search(r"\b(?:INSERT INTO|UPDATE|DELETE FROM)\s+(?:app|market)\.(\w+)", sql, re.I)
        if dml:
            writes.append(dml[1])
        lock = re.search(r"FOR (UPDATE|SHARE|KEY SHARE) OF (\w+)", sql)
        if not lock or not any(k.startswith("param_") for k in params):
            continue
        mode, table = lock.groups()
        assert mode == (
            "KEY SHARE"
            if table
            in {
                "plan_conditions",
                "alert_rules",
                "data_snapshots",
                "engine_policies",
                "signal_events",
                "user_data_licences",
                "market_rule_versions",
            }
            else "SHARE"
            if table in {"users", "securities", "strategy_versions", "strategies"}
            else "UPDATE"
        )
        width = 2 if table == "candidate_signals" else 1
        bound = [v for k, v in params.items() if k.startswith("param_")]
        group = [tuple(bound[i : i + width]) for i in range(0, len(bound), width)]
        assert len(group) == count
        assert count <= 128
        assert "ORDER BY" in sql
        assert group == sorted(set(group))
        assert stages.index(table) >= last
        assert not writes
        last = stages.index(table)
        keys.setdefault(table, []).extend(group)
    for group in keys.values():
        assert group == sorted(set(group))
    return {
        t: k
        for t, k in keys.items()
        if t
        not in {
            "plan_conditions",
            "alert_rules",
            "data_snapshots",
            "engine_policies",
            "signal_events",
        }
    }, writes


@pytest.mark.parametrize(
    ("action", "status", "account"),
    [
        ("buy", 409, True),
        ("add", 201, True),
        ("add", 201, False),
    ],
)
def test_manual_plan_first_keys_and_write(
    batch: Batch, action: str, status: int, account: bool
) -> None:
    client = batch.world.client(batch.owner)
    path = "/api/v1/plans"
    body = {"security_code": CODE, "action": "buy", "rationale": "虚构计划"}
    with _business_sql(batch.world.engine) as initial:
        assert client.post(path, json=body).status_code == 201
    initial_keys, initial_writes = _first_keys(initial)
    assert initial_keys == {"users": [(batch.user,)], "securities": [(CODE,)]}
    assert initial_writes[0] == "action_plans"
    with _business_sql(batch.world.engine) as log:
        reply = client.post(
            path,
            json={**body, "action": action, "account_id": str(batch.account) if account else None},
        )
    assert reply.status_code == status, reply.text
    keys, writes = _first_keys(log)
    expected = {"users": [(batch.user,)], "securities": [(CODE,)]}
    if account:
        expected["accounts"] = [(batch.account,)]
    assert keys == expected
    heads, versions = contents(batch.world, action_plans, plan_versions)
    assert len(heads) == len(versions) == (2 if status == 201 else 1)
    if status == 409:
        assert writes == []
    else:
        assert writes[0] == "action_plans"
        head = next(h for h in heads if str(h._mapping["id"]) == reply.json()["id"])
        assert head._mapping["origin"] == "manual"
        assert head._mapping["user_id"] == batch.user
        version = next(
            v for v in versions if v._mapping["id"] == head._mapping["current_version_id"]
        )
        assert version._mapping["action"] == action
        assert version._mapping["version_no"] == 1


def _resume_between_reads(batch: Batch, monkeypatch: pytest.MonkeyPatch, count: int) -> list[int]:
    from app.signals.locks import LockScope
    from app.strategy.instances.service import operate
    from app.strategy.instances.state import InstanceOp

    with batch.world.engine.begin() as conn:
        v = conn.scalar(
            select(strategy_instances.c.strategy_version_id).where(
                strategy_instances.c.id == batch.owner.instance
            )
        )
        pending = []
        for _ in range(count):
            i = _id(
                conn,
                strategy_instances,
                user_id=batch.user,
                account_id=batch.account,
                scope="account",
                horizon="short",
                strategy_version_id=v,
                origin="user",
                status="active",
                created_at=BASE,
            )
            operate(conn, batch.user, i, InstanceOp.PAUSE)
            pending.append(i)

    rounds: list[int] = []
    acquire = LockScope.acquire

    def change(scope: LockScope, conn: Connection) -> None:
        acquire(scope, conn)
        rounds.append(_backend_pid(conn))
        if pending:
            with batch.world.engine.begin() as writer:
                assert _backend_pid(writer) != rounds[-1]
                writer.exec_driver_sql("SET LOCAL lock_timeout = '1s'")
                operate(writer, batch.user, pending.pop(), InstanceOp.RESUME)

    monkeypatch.setattr(LockScope, "acquire", change)
    return rounds


@pytest.mark.parametrize("entry", ["analysis_task", "task", "recover", "post_close_for_user"])
def test_scope_budget_transaction_owner(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    from app.db.tables.realtime import pipeline_runs
    from app.intraday import engine as intraday
    from app.signals.locks import ScopeUnstableError
    from app.workers import daily

    cfg = batch.world.settings.model_copy(update={"daily_bars_source": "fake"})
    if entry in {"task", "recover"}:
        eid = _runnable_event(batch, monkeypatch, seed_prior=False)
        with batch.world.engine.connect() as conn:
            licence = conn.execute(
                select(signal_events.c.source_licence_id).where(signal_events.c.id == eid)
            ).scalar_one()
    if entry == "analysis_task":
        from app.engine_policies import load, seed

        reference = load(cd02.ROOT / "config").model_copy(update={"version_no": 2})
        with batch.world.engine.begin() as conn:
            seed(conn, reference)
    monkeypatch.setattr(daily, "_phase_now", lambda: BASE)
    monkeypatch.setattr(daily, "daily_bars_ready", lambda *_: (False, []))
    rounds = _resume_between_reads(batch, monkeypatch, 3)
    before = contents(batch.world, *TABLES)
    with _business_sql(batch.world.engine) as log, pytest.raises(ScopeUnstableError) as exc:
        if entry == "analysis_task":
            daily.analysis_task(cfg, BASE.date().isoformat(), str(batch.user))
        elif entry == "task":
            _task_replay(batch, monkeypatch, eid)
        elif entry == "recover":
            intraday.recover(cfg, licence, Mock(), BASE)
        else:
            with batch.world.engine.begin() as conn:
                service.post_close_for_user(
                    conn,
                    user_id=batch.user,
                    produce=lambda _: [],
                    market_rules=cfg.business.market_rules,
                )
    assert exc.value.details == {"issue": "scope_unstable"}
    assert len(rounds) == 3
    assert len(set(rounds)) == 1
    sql = [s for pid, s, _, _ in log if pid == rounds[0]]
    assert sum(s.startswith("SAVEPOINT") for s in sql) == 3
    assert sum(s.startswith("ROLLBACK TO SAVEPOINT") for s in sql) == 3
    attempts = sql[
        sql.index(next(s for s in sql if s.startswith("SAVEPOINT"))) : max(
            i for i, s in enumerate(sql) if s.startswith("ROLLBACK TO")
        )
        + 1
    ]
    assert not any(
        re.search(r"\b(?:INSERT INTO|UPDATE \w+\.\w+ SET|DELETE FROM)\b", s) for s in attempts
    )
    assert contents(batch.world, *TABLES) == before
    with batch.world.engine.begin() as observer:
        if entry == "analysis_task":
            run = observer.execute(
                select(pipeline_runs).where(pipeline_runs.c.step == "tb76.daily_analysis")
            ).one()
            assert (run._mapping["status"], run._mapping["error"]) == (
                "failed",
                "ScopeUnstableError",
            )
            # Use a different session; advisory locks are re-entrant on their owner PID.
            with batch.world.engine.connect() as other:
                probe = observer if _backend_pid(observer) != rounds[0] else other
                assert _backend_pid(probe) != rounds[0]
                assert probe.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,76))"),
                    {"key": f"tb76:daily_analysis:{BASE.date()}"},
                )
        if entry in {"task", "recover"}:
            assert observer.scalar(select(signal_events.c.id)) == eid
            assert observer.execute(select(signal_event_projections)).all() == []


@pytest.mark.parametrize(
    "case", ["unstable", "limited_and_invalid", "invalid", "stale_wait", "stale_scope"]
)
def test_refresh_validates_scope_before_rate_charge(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from app.api.v1 import suggestions as api
    from app.auth.deps import get_redis
    from app.signals.locks import LockScope
    from app.suggestions.models import SuggestionInput
    from app.suggestions.service import snapshot_items

    at = BASE

    clock = BASE + dt.timedelta(seconds=2)

    class RefreshClock:
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return clock.astimezone(tz)

    monkeypatch.setattr(api, "dt", SimpleNamespace(datetime=RefreshClock, UTC=dt.UTC))
    contents_by_id = []
    for j in range(4 if case == "unstable" else 1):
        row = batch.add(at=at + dt.timedelta(microseconds=j))
        if case in {"invalid", "limited_and_invalid"}:
            row = row.model_copy(update={"instance_id": uuid.uuid4()})
        content = SuggestionInput(
            security_code=CODE,
            snapshot_id=uuid.uuid4(),
            feature_set_version=row.signal.feature_set_version,
            conclusions=[row],
            data_status=DataStatus.FRESH,
            data_as_of=row.signal.created_at,
            gaps=[],
            suitable=[],
            user_overridden=False,
            created_at=row.signal.created_at,
        )
        contents_by_id.append(content)

    def add_snapshot(index: int) -> None:
        item = contents_by_id[index]
        payload = snapshot_items(item)
        with batch.world.engine.begin() as writer:
            assembly.persist(writer, batch.user, item.snapshot_id, payload, item.created_at)

    add_snapshot(0)
    attempts = []
    acquire = LockScope.acquire

    def advance(scope: LockScope, conn: Connection) -> None:
        nonlocal clock
        acquire(scope, conn)
        attempts.append(_backend_pid(conn))
        if case == "unstable":
            add_snapshot(len(attempts))
        elif case == "stale_scope":
            clock += dt.timedelta(seconds=2)

    monkeypatch.setattr(LockScope, "acquire", advance)
    monkeypatch.setattr(api, "live_status", lambda *_: "active")
    monkeypatch.setattr(api, "refresh_interval", lambda *_: 60)
    redis = Mock()
    redis.set.return_value = case in {"invalid", "stale_wait", "stale_scope"}
    redis.ttl.return_value = 30
    client = batch.world.client(batch.owner)
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[get_redis] = lambda: redis
    with _business_sql(batch.world.engine) as log:
        if case in {"stale_wait", "stale_scope"}:
            threshold = batch.world.settings.business.realtime.intervals.effective_stale_threshold_s
            clock = at + dt.timedelta(seconds=threshold - 1)
        if case == "stale_wait":
            from app.signals.locks import owner_lock

            with ThreadPoolExecutor(1) as pool:
                with batch.world.engine.begin() as holder:
                    owner_lock(holder, batch.user)
                    future = pool.submit(
                        client.post, "/api/v1/suggestions/refresh", json={"security_code": CODE}
                    )
                    _wait_for(lambda: _has_waiter(holder))
                    clock += dt.timedelta(seconds=2)
                reply = future.result(WATCHDOG)
        else:
            reply = client.post("/api/v1/suggestions/refresh", json={"security_code": CODE})
    if case in {"stale_wait", "stale_scope"}:
        assert len(attempts) == 1
        assert reply.status_code == 503, reply.text
        assert reply.json()["error"]["code"] == "FRESH_DATA_REQUIRED"
        redis.set.assert_not_called()
        assert contents(batch.world, suggestions, suggestion_threads) == [[], []]
    elif case == "unstable":
        assert len(attempts) == 3
        assert reply.status_code == 503
        error = reply.json()["error"]
        assert error["code"] == "MAINTENANCE"
        assert error["details"] == {"issue": "scope_unstable"}
        redis.set.assert_not_called()
    else:
        assert len(attempts) == 1
        redis.set.assert_called_once()
        if case == "limited_and_invalid":
            assert reply.status_code == 409
            assert reply.json()["error"]["code"] == "SUGGESTION_REFRESH_TOO_FREQUENT"
        else:
            assert reply.status_code == 404
            assert reply.json()["error"]["code"] == "NOT_FOUND"
    assert not any(
        re.search(r"\b(?:INSERT INTO|UPDATE \w+\.\w+ SET|DELETE FROM)\b", s)
        for pid, s, _, _ in log
        if pid == attempts[0]
    )


def test_manual_refresh_uses_frozen_snapshot(batch: Batch, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1 import suggestions as api
    from app.auth.deps import get_redis
    from app.db.tables.membership import entitlement_overrides
    from app.ingest import egress
    from app.ingest.owned_quotes import record_quote
    from app.suggestions.models import SuggestionInput
    from app.suggestions.service import snapshot_items

    row = batch.add()
    content = SuggestionInput(
        security_code=CODE,
        snapshot_id=uuid.uuid4(),
        engine_policy_id=batch.policy.id,
        feature_set_version=row.signal.feature_set_version,
        conclusions=[row],
        data_status=DataStatus.FRESH,
        data_as_of=row.signal.data_as_of,
        gaps=[],
        suitable=[],
        user_overridden=False,
        created_at=BASE,
    )
    payload = snapshot_items(content)
    now = BASE + dt.timedelta(seconds=2)

    class RefreshClock:
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return now.astimezone(tz)

    with batch.world.engine.begin() as conn:
        assembly.persist(conn, batch.user, content.snapshot_id, payload, BASE)
        licence = _id(
            conn,
            user_data_licences,
            user_id=batch.user,
            status="active",
            seal_key_version=1,
            ciphertext=b"",
            licence_hmac=b"",
            tier="free",
            created_at=BASE,
        )
        conn.execute(
            insert(entitlement_overrides).values(
                user_id=batch.user, key="realtime.min_notify_interval_s", value=60
            )
        )
    quote_at = BASE + dt.timedelta(seconds=1)
    with batch.world.engine.begin() as conn:
        quote = record_quote(
            conn,
            batch.world.settings,
            licence_id=licence,
            code=CODE,
            observed_at=quote_at,
            fetched_at=quote_at,
            now=quote_at,
            price=Decimal(37),
            prev_close=Decimal(36),
            is_suspended=False,
        )
    (snapshots,) = contents(batch.world, data_snapshots)
    by_id = {snapshot.id: snapshot for snapshot in snapshots}
    assert by_id[quote].items["price"] == "37"
    assert by_id[content.snapshot_id].items == payload
    ((candidate,),) = contents(batch.world, candidate_signals)
    assert candidate.snapshot_id == row.signal.snapshot_id
    monkeypatch.setattr(api, "dt", SimpleNamespace(datetime=RefreshClock, UTC=dt.UTC))
    external_fetch = Mock(side_effect=AssertionError("手工刷新不能请求外部行情"))
    monkeypatch.setattr(egress, "_https_get", external_fetch)
    monkeypatch.setattr(HTTPTransport, "handle_request", external_fetch)
    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", external_fetch)
    rds = Mock()
    rds.set.return_value = True
    client = batch.world.client(batch.owner)
    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[get_redis] = lambda: rds

    response = client.post("/api/v1/suggestions/refresh", json={"security_code": CODE})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["changed"] is True
    assert result["superseded_id"] is None
    suggestion = result["suggestion"]
    assert suggestion["origin"] == "manual_refresh"
    assert suggestion["snapshot_id"] == str(content.snapshot_id)
    assert suggestion["candidate_signal_ids"] == [str(row.candidate_signal_id)]
    assert dt.datetime.fromisoformat(result["data_as_of"]) == content.data_as_of
    (strategy,) = suggestion["strategies"]
    assert (strategy["instance_id"], strategy["action"], strategy["score"]) == (
        str(row.instance_id), row.signal.proposed_action, row.signal.score
    )
    assert suggestion["evidence"] == [
        {**item.model_dump(mode="json"), "id": f"{row.instance_id}:{item.id}"}
        for item in row.signal.evidence
    ]
    ((saved,),) = contents(batch.world, suggestions)
    assert (str(saved.id), saved.snapshot_id) == (suggestion["id"], content.snapshot_id)
    body = saved.holding_context["suggestion_view"]
    assert all(suggestion[key] == value for key, value in body.items())
    expected_hash = hashlib.sha256(
        json.dumps(
            {key: value for key, value in body.items() if key != "snapshot_id"},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    assert saved.holding_context["input_hash"] == expected_hash
    assert contents(batch.world, data_snapshots, candidate_signals) == [snapshots, [candidate]]
    external_fetch.assert_not_called()
    rds.set.assert_called_once_with(f"suggestion-refresh:{batch.user}:{CODE}", "1", nx=True, ex=60)


@pytest.mark.parametrize("legacy", ["null_snapshot", "foreign_snapshot", "contradictory_instance"])
def test_legacy_handoff_first_lock_order(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, legacy: str
) -> None:
    from app.features.pipeline import FEATURE_SET_VERSION
    from app.intraday import engine as intraday

    peer = batch.add(feature_set_version=FEATURE_SET_VERSION)
    eid = _runnable_event(batch, monkeypatch, seed_prior=False)
    with batch.world.engine.begin() as conn:
        raw = peer.model_copy(update={"instance_id": batch.owner.instance}).model_dump(mode="json")
        if legacy == "contradictory_instance":
            _seed_prior(
                conn,
                batch,
                {"input": {"conclusions": [raw]}},
                candidate_signal_ids=[peer.candidate_signal_id],
                strategy_version_ids=[peer.strategy_version_id],
            )
        else:
            snapshot = None
            if legacy == "foreign_snapshot":
                foreign = batch.world.owner(with_suggestion=False)
                snapshot = _id(
                    conn,
                    data_snapshots,
                    user_id=foreign.user,
                    purpose="suggestion",
                    items={},
                    hash="fictional",
                )
            thread = _id(conn, suggestion_threads, user_id=batch.user, security_code=CODE)
            current = _id(
                conn,
                suggestions,
                user_id=batch.user,
                thread_id=thread,
                security_code=CODE,
                snapshot_id=snapshot,
                origin="daily_batch",
                seq_no=1,
                data_status=DataStatus.FRESH,
            )
            conn.execute(
                update(suggestion_threads)
                .where(suggestion_threads.c.id == thread)
                .values(current_suggestion_id=current)
            )
    monkeypatch.setattr(intraday, "publish", lambda *_: None)
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    with _business_sql(batch.world.engine) as log:
        intraday.handoff(batch.world.settings, eid, Mock())
    assert "intraday_handoff_failed" not in caplog.text
    _first_keys(log)


@pytest.mark.parametrize(
    "entry",
    [
        "candidate_list",
        "candidate_detail",
        "reason_list",
        "reason_detail",
        "schedule",
        "manual",
        "delete",
        "budget",
        "close",
        "keep_add",
        "release_closed",
    ],
)
def test_release_first_locks_by_entry(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    from app.plans import budgets
    from app.plans.service import release_closed_plan_reasons

    driver = (
        entry
        if entry in {"manual", "delete", "budget"}
        else ("plan" if entry in {"close", "keep_add", "release_closed"} else "schedule")
    )
    sid, draft, _, rid, restriction = _interrupted_candidate(batch, driver)
    client = batch.world.client(batch.owner)
    ids = {
        "candidate_signals": [(sid, BASE)],
        "non_executable_reasons": [(rid,)],
        "plan_drafts": [(draft,)],
    }
    if restriction:
        ids["user_restrictions"] = [(restriction,)]
    if entry in {"close", "keep_add"}:
        body = {"security_code": CODE, "action": "buy", "rationale": "虚构计划"}
        reply = client.post("/api/v1/plans", json=body)
        assert reply.status_code == 201
        head = reply.json()["id"]
        ids["action_plans"] = [(uuid.UUID(head),)]
        if entry == "keep_add":
            assert client.post("/api/v1/plans", json={**body, "action": "add"}).status_code == 201
            del ids["plan_drafts"]
    batch.world.at = _bj(8)
    if entry in {"candidate_list", "candidate_detail", "reason_list", "reason_detail"}:
        monkeypatch.setattr(service, "database_now", lambda _: _bj(8))
    with batch.world.engine.connect() as conn:
        other = batch.world.owner(with_suggestion=False)
        batch.restrict(None, owner=other.user)
        signal = service.owned_signal(conn, batch.user, sid)
        instance = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.id == signal._mapping["instance_id"]
            )
        ).one()
        if entry == "budget":
            ids["strategy_instances"] = [(instance._mapping["id"],)]
            ids["accounts"] = [(batch.account,)]
    expected_write = "non_executable_reasons"
    with _business_sql(batch.world.engine) as log:
        if entry in {"close", "keep_add"}:
            expected_write = "action_plans"
            reply = client.post(f"/api/v1/plans/{head}/close", json={"status": "done"})
        elif entry == "manual":
            reply = client.post(
                f"/api/v1/non-executable-reasons/{rid}/release",
                json={"confirm": True, "note": None},
            )
        elif entry == "delete":
            expected_write = "user_restrictions"
            reply = client.delete(f"{API}/{restriction}")
        elif entry in {"budget", "schedule", "release_closed"}:
            with batch.world.engine.begin() as conn:
                if entry == "budget":
                    budgets.refresh_reasons(conn, batch.user, [signal], _bj(8))
                elif entry == "schedule":
                    assert service.release_due_schedule_reasons(
                        conn, user_id=batch.user, at=_bj(8)
                    ) == [rid]
                else:
                    assert release_closed_plan_reasons(conn, batch.user, CODE, uuid.uuid4()) == [
                        str(rid)
                    ]
        else:
            path = "/api/v1/" + (
                "candidate-signals" if entry.startswith("candidate") else "non-executable-reasons"
            )
            if entry.endswith("detail"):
                path += "/" + str(sid if entry.startswith("candidate") else rid)
            reply = client.get(path)
        if entry not in {"budget", "schedule", "release_closed"}:
            assert reply.status_code == 200, reply.text
    keys, writes = _first_keys(log)
    assert writes[0] == expected_write
    assert keys == ids
    with batch.world.engine.connect() as observer:
        reason = observer.execute(
            select(non_executable_reasons).where(non_executable_reasons.c.id == rid)
        ).one()
        assert reason._mapping["status"] == ("active" if entry == "keep_add" else "released")
        assert (
            observer.scalar(select(plan_drafts.c.status).where(plan_drafts.c.id == draft))
            == "pending"
        )
        assert observer.scalar(
            select(candidate_signals.c.state).where(candidate_signals.c.id == sid)
        ) == ("blocked" if entry == "keep_add" else "drafted")


@pytest.mark.parametrize("entry", ["generate", "confirm"])
def test_draft_first_locks_by_entry(batch: Batch, entry: str) -> None:
    from app.db.tables.accounts import accounts

    other = batch.world.owner(with_suggestion=False)
    decoy = batch.restrict(None, owner=other.user)
    unrelated = batch.restrict(None, code="999995.SH")
    if entry == "generate":
        with _business_sql(batch.world.engine) as all_sql:
            draft, _, _ = _draft(batch, count=1)
        # The fixture prepares candidate/quote inputs in earlier, committed transactions.
        start = max(idx for idx, (_, sql, _, _) in enumerate(all_sql) if "7707" in sql)
        log = all_sql[start:]
    else:
        draft, body, client = _draft(batch, count=1)
        with batch.world.engine.begin() as conn:
            current = _id(conn, accounts, user_id=batch.user, name="虚构当前账户")
            conn.execute(
                update(strategy_instances)
                .where(strategy_instances.c.id == batch.rows[0].instance_id)
                .values(account_id=current)
            )
        with _business_sql(batch.world.engine) as log:
            reply = client.post(f"/api/v1/plan-drafts/{draft['id']}/confirm", json=body)
        assert reply.status_code == 201, reply.text
    keys, writes = _first_keys(log)
    expected_accounts = [batch.account] if entry == "generate" else [batch.account, current]
    assert keys["accounts"] == sorted((a,) for a in expected_accounts)
    assert keys["candidate_signals"] == [(batch.rows[0].candidate_signal_id, BASE)]
    assert keys["user_restrictions"] == [(unrelated,)]
    assert (decoy,) not in keys["user_restrictions"]
    if entry == "confirm":
        assert keys["plan_drafts"] == [(uuid.UUID(draft["id"]),)]
        assert writes[0] == "action_plans"
    else:
        assert "plan_drafts" not in keys
        assert writes[0] == "data_snapshots"


@pytest.mark.parametrize(
    "case",
    [
        "date",
        "quote_existing_rule",
        "merged_notice",
        "deduplicated",
        "empty_check",
        "empty_task",
        "replayed_task",
        "unapproved",
        "revise",
        "version_conflict",
    ],
)
def test_plan_worker_close_revise_first_locks(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from app.db.tables.notify import notification_refs, notifications
    from app.db.tables.research import alert_rules, alerts, plan_conditions
    from app.db.tables.users import audit_logs, users
    from app.notify import transport
    from app.notify.service import bucket_key
    from app.plans import worker
    from app.workers import jobs

    client = batch.world.client(batch.owner)
    engine = batch.world.engine
    expected: dict[str, list[tuple[Any, ...]]] = {"users": [(batch.user,)]}
    task = case in {"empty_task", "replayed_task", "unapproved", "merged_notice"}
    pushed = []
    monkeypatch.setattr(jobs, "_redis", lambda *_: Mock())
    monkeypatch.setattr(transport, "publish", lambda *args: pushed.append(args))
    monkeypatch.setattr(transport, "enqueue", lambda *args: pushed.append(args))
    monkeypatch.setattr(transport, "flush", lambda *_: None)

    def isolated(conn: Connection, *, app_env: str) -> None:
        assert app_env == "test"
        assert conn.scalar(text("select current_database()")).startswith("m1206_cd02_")

    monkeypatch.setattr(worker, "require_isolated", isolated)
    head = None
    snapshot = None
    if case not in {"empty_check", "empty_task", "replayed_task", "unapproved"}:
        cond = {
            "kind": "trigger",
            "description": "虚构条件",
            "type": "date",
            "params": {"on": BASE.date().isoformat()},
        }
        if case == "quote_existing_rule":
            cond.update(type="price_above", params={"price": "1"})
        body = {
            "security_code": CODE,
            "action": "buy",
            "rationale": "虚构计划",
            "conditions": [cond],
        }
        response = client.post("/api/v1/plans", json=body)
        assert response.status_code == 201
        head = uuid.UUID(response.json()["id"])
        expected["action_plans"] = [(head,)]
        if case in {"revise", "version_conflict"}:
            del expected["users"]
        with engine.begin() as conn:
            condition_id = conn.execute(select(plan_conditions.c.id)).scalar_one()
            if case == "quote_existing_rule":
                conn.execute(
                    insert(alert_rules).values(
                        id=uuid.uuid5(condition_id, "alert_rule"),
                        user_id=batch.user,
                        origin="plan_condition",
                        plan_condition_id=condition_id,
                        security_code=CODE,
                        type="price_above",
                        params={"price": "1"},
                    )
                )
                snapshot = uuid.uuid4()
                stamp = BASE.isoformat()
                assembly.persist(
                    conn,
                    batch.user,
                    snapshot,
                    {
                        "schema_version": worker.SCHEMA,
                        "synthetic": True,
                        "security_code": CODE,
                        "account_id": None,
                        "data_as_of": stamp,
                        "available_at": stamp,
                        "expires_at": (BASE + dt.timedelta(minutes=1)).isoformat(),
                        "price": "10",
                        "data_status": "fresh",
                        "is_suspended": False,
                    },
                    BASE,
                )
            if case == "merged_notice":
                key = bucket_key("plan_triggered", CODE, "plan_condition", str(condition_id), BASE)
                notice = _id(
                    conn,
                    notifications,
                    user_id=batch.user,
                    kind="plan_triggered",
                    severity="attention",
                    dedup_key=key,
                    title="虚构提醒",
                    security_code=CODE,
                    created_at=BASE,
                    updated_at=BASE,
                    merged_count=1,
                )
                expected["notifications"] = [(notice,)]
            if case == "deduplicated":
                assert len(worker.check(conn, batch.user, BASE, app_env="test")["triggered"]) == 1
    elif case == "unapproved":
        with engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == batch.user).values(status="pending"))
    elif case == "replayed_task":
        assert worker.task(batch.world.settings, str(batch.user), BASE.isoformat()) == 0

    with _business_sql(engine) as log:
        if case in {"revise", "version_conflict"}:
            reply = client.post(
                f"/api/v1/plans/{head}/versions",
                json={
                    **body,
                    "change_reason": "虚构修订",
                    "base_version_no": 1 if case == "revise" else 2,
                },
            )
            assert reply.status_code == (201 if case == "revise" else 409), reply.text
        elif task:
            count = worker.task(batch.world.settings, str(batch.user), BASE.isoformat())
            assert count == int(case == "merged_notice")
        else:
            with engine.begin() as conn:
                result = worker.check(conn, batch.user, BASE, app_env="test")
            assert len(result["triggered"]) == int(case in {"date", "quote_existing_rule"})
    keys, writes = _first_keys(log)
    assert keys == expected
    foreign_keys = [
        (sql.split("FOR KEY SHARE OF ")[1].split()[0], value)
        for _, sql, params, _ in log
        if "FOR KEY SHARE OF" in sql
        for key, value in params.items()
        if key.startswith("param_")
    ]
    if case in {"date", "merged_notice"}:
        assert foreign_keys == [("plan_conditions", condition_id)]
    elif case == "quote_existing_rule":
        assert foreign_keys == [
            ("alert_rules", uuid.uuid5(condition_id, "alert_rule")),
            ("data_snapshots", snapshot),
        ]
    else:
        assert not foreign_keys
    first = {
        "revise": "plan_versions",
        "date": "alert_rules",
        "quote_existing_rule": "alerts",
        "merged_notice": "alert_rules",
        "empty_task": "data_snapshots",
    }.get(case)
    assert writes[:1] == ([first] if first else [])
    alert_rows, refs, audits = contents(batch.world, alerts, notification_refs, audit_logs)
    if case in {"date", "quote_existing_rule", "merged_notice", "deduplicated"}:
        assert len(alert_rows) == len(refs) == 1
        assert alert_rows[0]._mapping["snapshot_id"] == snapshot
        assert sum(row._mapping["action"] == "plan.condition_triggered" for row in audits) == 1
    if case == "merged_notice":
        assert pushed
        (notices,) = contents(batch.world, notifications)
        assert [row._mapping["merged_count"] for row in notices] == [2]
    if case in {"empty_task", "replayed_task", "unapproved"}:
        (receipts,) = contents(batch.world, data_snapshots)
        assert len(receipts) == int(case != "unapproved")
        if receipts:
            assert receipts[0]._mapping["items"]["observations"] == []


@pytest.mark.parametrize(
    "case",
    [
        "attach",
        "attach_empty",
        "archive",
        "archive_replay",
        "archive_gates",
        "archive_terminal",
        "write_hold",
        "post_close_mixed",
        "post_close_no_result",
    ],
)
def test_archive_candidate_first_locks_by_entry(batch: Batch, case: str) -> None:
    from app.suggestions import service as suggestions_service
    from app.suggestions.models import SuggestionInput

    engine = batch.world.engine
    row = batch.add()
    signal_id = row.candidate_signal_id
    assert signal_id is not None
    restriction = batch.restrict(_bj(8))
    other = batch.add(code="999995.SH")
    with engine.connect() as conn:
        strategy = conn.scalar(
            select(strategy_versions.c.strategy_id).where(
                strategy_versions.c.id == row.strategy_version_id
            )
        )
    expected: dict[str, list[tuple[Any, ...]]] = {
        "users": [(batch.user,)],
        "securities": [(CODE,)],
        "strategy_instances": [(row.instance_id,)],
        "accounts": [(batch.account,)],
        "strategy_versions": [(row.strategy_version_id,)],
        "strategies": [(strategy,)],
        "candidate_signals": [(signal_id, BASE)],
    }
    content = SuggestionInput(
        engine_policy_id=batch.policy._mapping["id"],
        security_code=CODE,
        snapshot_id=uuid.uuid4(),
        feature_set_version=row.signal.feature_set_version,
        conclusions=[row],
        data_status=DataStatus.FRESH,
        data_as_of=BASE,
        gaps=[],
        suitable=[],
        user_overridden=False,
        created_at=BASE,
    )
    if case in {"archive", "archive_replay", "archive_terminal"}:
        with engine.begin() as conn:
            assembly.persist(
                conn,
                batch.user,
                content.snapshot_id,
                suggestions_service.snapshot_items(content),
                BASE,
            )
            if case == "archive_replay":
                suggestions_service.archive(conn, user_id=batch.user, content=content)
                expected["suggestion_threads"] = [(conn.scalar(select(suggestion_threads.c.id)),)]
                expected["suggestions"] = [(conn.scalar(select(suggestions.c.id)),)]
            elif case == "archive_terminal":
                service.transition(
                    conn,
                    service.owned_signal(conn, batch.user, signal_id),
                    "dismissed",
                    "user",
                    BASE,
                )
    if case == "attach":
        expected = {
            "users": [(batch.user,)],
            "user_restrictions": [(restriction,)],
            "candidate_signals": [(signal_id, BASE)],
        }
    if case == "archive_gates":
        expected["user_restrictions"] = [(restriction,)]
    if case == "write_hold":
        expected = {"users": [(batch.user,)]}
    facts = MarketFacts(
        price=Decimal("12"),
        required_cash=Decimal("1200"),
        is_suspended=False,
        list_days=100,
        limit_locked_up=False,
        limit_locked_down=False,
    )
    with _business_sql(engine) as log, engine.begin() as conn:
        if case.startswith("attach"):
            service.attach_cooling_to_candidates(
                conn, batch.user, {signal_id} if case == "attach" else set(), BASE
            )
        elif case == "archive_gates":
            assert assembly.archive_conclusions(
                conn, batch.user, CODE, [row], batch.policy, settings=batch.world.settings
            )["changed"]
        elif case == "archive_terminal":
            with pytest.raises(ValueError, match="suggestion_candidate_mismatch_or_terminal"):
                suggestions_service.archive(conn, user_id=batch.user, content=content)
        elif case in {"archive", "archive_replay"}:
            result = suggestions_service.archive(conn, user_id=batch.user, content=content)
            assert result["changed"] is (case == "archive")
        elif case == "write_hold":
            result = service.write_candidate(
                conn,
                user_id=batch.user,
                instance_id=row.instance_id,
                content=row.signal.model_copy(update={"proposed_action": "hold"}),
                facts=facts,
                market_rules=batch.world.settings.business.market_rules,
            )
            assert result["diagnostic"] == "no_candidate_action"
        else:

            def produce(instance: Row[Any]) -> list[tuple[Any, MarketFacts]]:
                if instance._mapping["id"] == other.instance_id:
                    if case == "post_close_no_result":
                        conn.execute(select(strategy_instances.c.id).where(False)).one()
                    raise ValueError("invalid_fictional_input")
                if instance._mapping["id"] == row.instance_id:
                    return [(row.signal, facts)]
                return []

            result_rows = service.post_close_for_user(
                conn,
                user_id=batch.user,
                produce=produce,
                market_rules=batch.world.settings.business.market_rules,
            )
            assert sorted(r["diagnostic"] for r in result_rows) == [
                "instance_failed",
                "snapshot_already_evaluated",
            ]
            if case == "post_close_no_result":
                failed = next(r for r in result_rows if r["diagnostic"] == "instance_failed")
                assert (failed["instance_id"], failed["error_type"]) == (
                    str(other.instance_id),
                    "NoResultFound",
                )
                healthy = next(
                    r for r in result_rows if r["diagnostic"] == "snapshot_already_evaluated"
                )
                assert healthy["id"] == str(signal_id)
            expected.pop("candidate_signals")
            expected["user_restrictions"] = [(restriction,)]
    keys, writes = _first_keys(log)
    assert keys == ({} if case == "attach_empty" else expected)
    first = {
        "archive": "suggestion_threads",
        "archive_gates": "data_snapshots",
        "attach": "non_executable_reasons",
    }
    assert writes[:1] == ([first[case]] if case in first else [])
    if case in {"archive_gates", "attach"}:
        (reason_rows,) = contents(batch.world, non_executable_reasons)
        assert [(r._mapping["signal_id"], r._mapping["code"]) for r in reason_rows] == [
            (signal_id, "COOLING_OFF")
        ]


@pytest.mark.parametrize("source", ["owned", "offline", "wrong_purpose"])
def test_daily_scope_expands_before_first_dml(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    from decimal import Decimal

    from app.db.tables.realtime import pipeline_runs
    from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
    from app.replay.baseline import VERSION, manifest_hash
    from app.workers import daily

    _runnable_event(batch, monkeypatch, seed_prior=False)
    with batch.world.engine.begin() as conn:
        codes = [CODE, "999992.SZ"]
        conn.execute(
            insert(securities).values(
                code=codes[1],
                type="stock",
                name="虚构证券",
                exchange="SZ",
                board="main",
                listing_status="listed",
            )
        )
        _id(conn, watchlist_items, user_id=batch.user, security_code=codes[1])
        if source != "offline":
            ten = Decimal(10)
            bars = [
                DailyBar(code, BASE.date(), "none", ten, ten, ten, ten, None, ten, ten, None)
                for code in codes
            ]
            # Fictional OHLCV, disposable fixture DB, same daily-bar writer as the reader's source.
            licence = conn.scalar(
                select(user_data_licences.c.id).where(user_data_licences.c.user_id == batch.user)
            )
            upsert_daily_bars(
                conn,
                DailyBarsResult(bars),
                source="mairui",
                licence_id=licence,
                fetched_at=_bj(2, 17, 11),
            )
            _id(
                conn,
                pipeline_runs,
                kind="daily_batch",
                step="daily_bars.fetch",
                run_date=BASE.date(),
                status="ok",
                stats={"user_id": str(batch.user)},
                started_at=BASE,
            )
        else:
            raw = conn.scalar(
                select(data_snapshots.c["items"]).where(data_snapshots.c.licence_id.is_not(None))
            )
            assert isinstance(raw, dict)
            instruments = [
                {**raw["instrument"], "security_code": code, "factors": raw["factors"]}
                for code in codes
            ]
            payload = {
                "schema_version": VERSION,
                "sessions": raw["sessions"],
                "instruments": instruments,
            }
            _id(
                conn,
                data_snapshots,
                user_id=batch.user,
                purpose="report",
                items=payload,
                hash=manifest_hash(payload),
                created_at=BASE,
            )

    def isolated(conn: Connection, *, app_env: str) -> None:
        assert app_env == "test"
        assert conn.scalar(text("select current_database()")).startswith("m1206_cd02_")

    monkeypatch.setattr(daily, "require_isolated", isolated)
    cfg = batch.world.settings.model_copy(
        update={"daily_bars_source": "off" if source == "offline" else "fake"}
    )
    if source == "wrong_purpose":
        from app.common.errors import AppError, ErrorCode

        # The owned snapshot ID includes the evaluation cutoff. Both builds must
        # identify the same snapshot before the worker validates its purpose.
        snapshot_at = _bj(2, 17, 30)

        class SnapshotClock(dt.datetime):
            @classmethod
            def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
                return snapshot_at.astimezone(tz) if tz else snapshot_at.replace(tzinfo=None)

        monkeypatch.setattr(daily, "dt", SimpleNamespace(datetime=SnapshotClock, UTC=dt.UTC))
        with batch.world.engine.begin() as conn:
            prepared, _ = daily.prepare_owned_snapshot(
                conn, batch.user, BASE.date(), now=snapshot_at
            )
            assert prepared is not None
            conn.execute(
                insert(data_snapshots).values(
                    id=prepared.id,
                    user_id=batch.user,
                    purpose="alert",
                    items=prepared.items,
                    known_events=prepared.known_events,
                    hash=prepared.hash,
                    created_at=BASE,
                )
            )
        evaluate = Mock(wraps=daily.evaluate_payload)
        monkeypatch.setattr(daily, "evaluate_payload", evaluate)
        with pytest.raises(AppError) as exc, batch.world.engine.begin() as conn:
            daily.analyze(conn, cfg, batch.user, BASE.date(), "user", batch.policy)
        assert exc.value.code == ErrorCode.NOT_FOUND
        evaluate.assert_not_called()
        assert contents(batch.world, suggestions, suggestion_threads) == [[], []]
        return
    rounds = _resume_between_reads(batch, monkeypatch, 1)
    with _business_sql(batch.world.engine) as log, batch.world.engine.begin() as conn:
        result = daily.analyze(conn, cfg, batch.user, BASE.date(), "user", batch.policy)
    assert len(rounds) == 2
    assert rounds[0] == rounds[1]
    own = [entry for entry in log if entry[0] == rounds[0]]
    rollback = next(i for i, (_, sql, _, _) in enumerate(own) if sql.startswith("ROLLBACK TO"))
    _, first_writes = _first_keys(own[:rollback])
    keys, writes = _first_keys(own[rollback + 1 :])
    assert first_writes == []
    assert writes[0] == "data_snapshots"
    assert keys["securities"] == [(code,) for code in codes]
    assert len(keys["strategy_instances"]) == 2
    assert len(result["suggestion_ids"]) == 2
    with batch.world.engine.connect() as conn:
        heads = conn.execute(
            select(suggestion_threads).where(suggestion_threads.c.user_id == batch.user)
        ).all()
        assert {str(h._mapping["current_suggestion_id"]) for h in heads} == set(
            result["suggestion_ids"]
        )
        assert {h._mapping["security_code"] for h in heads} == set(codes)
        if source == "owned":
            stored = conn.execute(
                select(data_snapshots).where(
                    data_snapshots.c.id == uuid.UUID(result["owned_snapshot_id"])
                )
            ).one()
            assert stored._mapping["hash"] == manifest_hash(stored._mapping["items"])


def test_handoff_scope_expands_before_first_dml(
    batch: Batch, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.features.pipeline import FEATURE_SET_VERSION
    from app.intraday import engine as intraday
    from app.strategy.instances.service import operate
    from app.strategy.instances.state import InstanceOp

    retained = batch.add(feature_set_version=FEATURE_SET_VERSION)
    batch.archive()
    eid = _runnable_event(batch, monkeypatch, seed_prior=False)
    with batch.world.engine.begin() as conn:
        operate(conn, batch.user, retained.instance_id, InstanceOp.PAUSE)
    rounds = _resume_between_reads(batch, monkeypatch, 1)
    deliveries = []
    monkeypatch.setattr(intraday, "publish", lambda *args: deliveries.append(args[2]))
    monkeypatch.setattr(intraday, "enqueue", lambda *_: None)
    with _business_sql(batch.world.engine) as log:
        assert intraday.handoff(batch.world.settings, eid, Mock()) == 1
    assert len(rounds) == 2
    assert rounds[0] == rounds[1]
    own = [entry for entry in log if entry[0] == rounds[0]]
    rollback = next(i for i, (_, sql, _, _) in enumerate(own) if sql.startswith("ROLLBACK TO"))
    assert _first_keys(own[:rollback])[1] == []
    keys, writes = _first_keys(own[rollback + 1 :])
    assert writes[0] == "data_snapshots"
    assert (retained.instance_id,) in keys["strategy_instances"]
    assert "suggestion" in deliveries
    with batch.world.engine.begin() as conn:
        projection = conn.execute(select(signal_event_projections)).one()
        assert len(projection._mapping["instance_ids"]) == 2
        assert retained.instance_id not in projection._mapping["instance_ids"]
        refs = conn.scalars(select(intraday_candidate_refs.c.candidate_id)).all()
        latest = conn.execute(select(suggestions).where(suggestions.c.status == "active")).one()
        assert set(latest._mapping["candidate_signal_ids"]) == {*refs, retained.candidate_signal_id}
    assert intraday.handoff(batch.world.settings, eid, Mock()) == 0


def test_scope_rollback_releases_rows_before_advisories(
    batch: Batch, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db.tables.users import users

    rounds = _resume_between_reads(batch, monkeypatch, 1)
    checked = []
    rolled_back = False

    def probe(
        conn: Connection,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        many: bool,
    ) -> None:
        nonlocal rolled_back
        if statement.startswith("ROLLBACK TO SAVEPOINT scope_discovery"):
            rolled_back = True
        if not rolled_back or not statement.startswith("RELEASE SAVEPOINT scope_discovery"):
            return
        rolled_back = False
        with batch.world.engine.begin() as other:
            pid = _backend_pid(other)
            assert pid != _backend_pid(conn)
            assert (
                other.scalar(
                    select(users.c.id).where(users.c.id == batch.user).with_for_update(nowait=True)
                )
                == batch.user
            )
            assert not other.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,74))"),
                {"key": str(batch.user)},
            )
            assert not other.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": "risk-events:" + str(batch.user)},
            )
            checked.append(pid)

    with (
        _listen(batch.world.engine, "after_cursor_execute", probe),
        batch.world.engine.begin() as conn,
    ):
        _daily_without_market_data(batch, conn)
    assert len(checked) == 1
    assert len(rounds) == 2


@pytest.mark.parametrize("error", ["lock_timeout", "validation"])
def test_discovery_does_not_retry_other_failures(batch: Batch, error: str) -> None:
    from sqlalchemy.exc import OperationalError

    from app.db.tables.users import users
    from app.signals.locks import LockScope, verified

    with batch.world.engine.begin() as blocker:
        blocker.execute(select(users.c.id).where(users.c.id == batch.user).with_for_update())
        calls = []

        def discover(scope: LockScope) -> None:
            calls.append(1)
            if error == "validation":
                raise ValueError("invalid_fixture_input")
            scope.include(conn, users, select(users).where(users.c.id == batch.user))

        with (
            pytest.raises((ValueError, OperationalError)) as exc,
            batch.world.engine.begin() as conn,
        ):
            conn.exec_driver_sql("SET LOCAL lock_timeout = '100ms'")
            verified(conn, discover)
        if error == "lock_timeout":
            assert isinstance(exc.value, OperationalError)
            assert getattr(exc.value.orig, "sqlstate", None) == "55P03"
        else:
            assert str(exc.value) == "invalid_fixture_input"
        assert calls == [1]


def test_archive_conclusions_freezes_gate_inputs(batch: Batch) -> None:
    from app.features.pipeline import FEATURE_SET_VERSION
    from app.strategy.instances.service import operate
    from app.strategy.instances.state import InstanceOp

    retained = batch.add(stop=True, feature_set_version=FEATURE_SET_VERSION)
    saved = batch.archive([retained])
    carry = uuid.UUID(saved["suggestion"]["snapshot_id"])
    with batch.world.engine.begin() as conn:
        operate(conn, batch.user, retained.instance_id, InstanceOp.PAUSE)
        conn.execute(
            update(user_restrictions)
            .where(user_restrictions.c.user_id == batch.user)
            .values(removed_at=BASE)
        )
    fresh = batch.add(stop=True, feature_set_version=FEATURE_SET_VERSION)
    assert fresh.candidate_signal_id is not None
    history_owner = cd02.Owner(batch.user, batch.account, fresh.instance_id)
    batch.world.record(history_owner, BASE.isoformat(), at=BASE)
    with batch.world.engine.begin() as conn:
        draft = _id(
            conn,
            plan_drafts,
            user_id=batch.user,
            security_code=CODE,
            action="buy",
            signal_ids=[fresh.candidate_signal_id],
            created_at=BASE,
            expires_at=_bj(9),
        )
        service.transition(
            conn,
            service.owned_signal(conn, batch.user, fresh.candidate_signal_id),
            "drafted",
            "user",
            BASE,
        )
        stored = conn.execute(select(user_restrictions)).all()
        assert len(stored) == 2
        conn.execute(
            update(user_restrictions)
            .where(user_restrictions.c.user_id == batch.user)
            .values(removed_at=BASE)
        )
        by_instance = {
            r._mapping["detail"]["event_key"].split(":")[2]: uuid.UUID(
                r._mapping["detail"]["payload"]["id"]
            )
            for r in conn.execute(select(risk_events))
        }
        placeholder = next(
            r._mapping["id"]
            for r in stored
            if r._mapping["source_risk_event_id"] == by_instance[str(fresh.instance_id)]
        )
    extra = batch.add("hold", stop=True, feature_set_version=FEATURE_SET_VERSION)
    before = contents(batch.world, risk_events, non_executable_reasons)
    with _business_sql(batch.world.engine) as log:
        result = batch.archive([fresh, extra, retained], carry_from_snapshot_id=carry)
    keys, writes = _first_keys(log)
    assert keys["user_restrictions"] == [(placeholder,)]
    assert writes[0] == "data_snapshots"
    assert keys["plan_drafts"] == [(draft,)]
    assert result["changed"]
    with batch.world.engine.connect() as observer:
        for prior in stored:
            assert (
                observer.scalar(
                    select(user_restrictions.c.removed_at).where(
                        user_restrictions.c.id == prior._mapping["id"]
                    )
                )
                == BASE
            )
        prior_ids = {r._mapping["id"] for r in before[0]}
        changed = observer.execute(
            select(risk_events).where(risk_events.c.id.not_in(prior_ids))
        ).all()
        assert changed
        assert all(str(r._mapping["suggestion_id"]) == result["suggestion"]["id"] for r in changed)
        old_reasons = {r._mapping["id"] for r in before[1]}
        assert set(
            observer.scalars(
                select(non_executable_reasons.c.signal_id).where(
                    non_executable_reasons.c.id.not_in(old_reasons)
                )
            )
        ) == {fresh.candidate_signal_id}


@pytest.mark.parametrize("entry", ["prepare", "record", "risk_worker"])
def test_risk_first_locks_by_entry(batch: Batch, entry: str) -> None:
    from app.risk import worker

    row = batch.add(stop=True)
    batch.archive()
    owner = cd02.Owner(batch.user, batch.account, row.instance_id)
    with batch.world.engine.begin() as conn:
        head = conn.execute(select(suggestions)).one()
        suggestion_id = head._mapping["id"]
        placeholder = conn.scalar(select(user_restrictions.c.id))
        conn.execute(
            update(user_restrictions)
            .where(user_restrictions.c.id == placeholder)
            .values(removed_at=BASE)
        )
    expected = {"users": [(batch.user,)], "user_restrictions": [(placeholder,)]}
    if entry != "prepare":
        expected["suggestions"] = [(suggestion_id,)]
    if entry == "risk_worker":
        batch.world.run(at=BASE)
        other = batch.world.owner()
        with batch.world.engine.connect() as conn:
            second = conn.scalar(
                select(suggestions.c.id).where(suggestions.c.user_id == other.user)
            )
        expected["users"] = sorted([(batch.user,), (other.user,)])
        expected["suggestions"] = sorted([(suggestion_id,), (second,)])
    with _business_sql(batch.world.engine) as log:
        if entry == "risk_worker":
            assert worker.task(batch.world.settings) == 2
        else:
            point = observation("rc1.event_at:stop_loss", BASE.isoformat(), BASE, "synthetic")
            args: dict[str, Any] = {
                "owner": owner.user,
                "account_id": owner.account,
                "instance_id": owner.instance,
                "code": CODE,
                "name": "虚构证券",
                "controls": [_stop_loss_control([point.id])],
                "evidence": [point.model_dump(mode="json")],
                "at": BASE,
                "cooling_off_days": 3,
            }
            with batch.world.engine.begin() as conn:
                if entry == "prepare":
                    events.prepare(conn, [], **args)
                else:
                    events.record(conn, suggestion_id=suggestion_id, **args)
    keys, _ = _first_keys(log)
    assert keys == expected
    if entry == "risk_worker":
        owners = sorted([batch.user, other.user])
        advisory = [(sql, params) for _, sql, params, _ in log if "pg_advisory_xact_lock" in sql]
        assert [params["owner"] for _, params in advisory[:2]] == list(map(str, owners))
        assert [params["key"] for _, params in advisory[2:]] == [
            "risk-events:" + str(u) for u in owners
        ]
    with batch.world.engine.connect() as conn:
        assert (
            conn.scalar(
                select(user_restrictions.c.removed_at).where(user_restrictions.c.id == placeholder)
            )
            == BASE
        )


def test_plan_fk_locks_use_referenced_parents(batch: Batch) -> None:
    from sqlalchemy.exc import OperationalError

    from app.db.tables.research import alert_rules, alerts, plan_conditions
    from app.plans import worker

    client = batch.world.client(batch.owner)
    body = {
        "security_code": CODE,
        "action": "buy",
        "rationale": "虚构计划",
        "conditions": [
            {
                "kind": "trigger",
                "description": "虚构日期",
                "type": "date",
                "params": {"on": BASE.date().isoformat()},
            }
        ],
    }
    assert client.post("/api/v1/plans", json=body).status_code == 201
    with batch.world.engine.begin() as conn:
        cid = conn.execute(select(plan_conditions.c.id)).scalar_one()
        rule = uuid.uuid5(cid, "alert_rule")
        conn.execute(
            insert(alert_rules).values(
                id=rule,
                user_id=batch.user,
                origin="plan_condition",
                plan_condition_id=cid,
                security_code=CODE,
                type="date",
                params={"on": BASE.date().isoformat()},
            )
        )
    with batch.world.engine.begin() as writer, batch.world.engine.begin() as observer:
        assert _backend_pid(writer) != _backend_pid(observer)
        parents = set(
            observer.scalars(
                text("""
            SELECT confrelid::regclass::text FROM pg_constraint
             WHERE conrelid='app.alerts'::regclass AND contype='f'
        """)
            )
        )
        assert {"app.alert_rules", "app.users", "app.data_snapshots"} <= parents
        assert len(worker.check(writer, batch.user, BASE)["triggered"]) == 1
        query = select(alert_rules.c.id).where(alert_rules.c.id == rule)
        assert observer.scalar(query.with_for_update(key_share=True, nowait=True)) == rule
        with pytest.raises(OperationalError) as exc, observer.begin_nested():
            observer.execute(query.with_for_update(nowait=True))
        assert getattr(exc.value.orig, "sqlstate", None) == "55P03"
    with batch.world.engine.connect() as conn:
        alert = conn.execute(select(alerts)).one()
        assert alert._mapping["rule_id"] == rule
        assert alert._mapping["snapshot_id"] is None


@pytest.mark.parametrize("operation", ["close", "revise"])
@pytest.mark.parametrize("worker_first", [True, False], ids=["worker_first", "user_first"])
def test_plan_worker_serializes_first_locks(
    batch: Batch, record_property: Callable[[str, Any], None], operation: str, worker_first: bool
) -> None:
    from app.db.tables.research import alerts
    from app.plans import worker

    client = batch.world.client(batch.owner)
    body = {
        "security_code": CODE,
        "action": "buy",
        "rationale": "虚构计划",
        "conditions": [
            {
                "kind": "trigger",
                "description": "虚构日期",
                "type": "date",
                "params": {"on": BASE.date().isoformat()},
            }
        ],
    }
    reply = client.post("/api/v1/plans", json=body)
    assert reply.status_code == 201
    head = uuid.UUID(reply.json()["id"])

    def check() -> dict[str, Any]:
        with batch.world.engine.begin() as conn:
            return worker.check(conn, batch.user, BASE)

    def change() -> None:
        path = f"/api/v1/plans/{head}"
        if operation == "close":
            assert client.post(path + "/close", json={"status": "done"}).status_code == 200
        else:
            revised = {**body, "conditions": [], "base_version_no": 1, "change_reason": "虚构修订"}
            assert client.post(path + "/versions", json=revised).status_code == 201

    with _business_sql(batch.world.engine) as log:
        if worker_first:
            result, _ = serialize(batch, record_property, check, change)
        else:
            _, result = serialize(batch, record_property, change, check)
    assert len(result["triggered"]) == int(worker_first)
    pids = list(
        dict.fromkeys(pid for pid, sql, _, _ in log if "hashtextextended" in sql and ",74)" in sql)
    )
    assert len(pids) == 2
    for i, pid in enumerate(pids):
        keys, _ = _first_keys([entry for entry in log if entry[0] == pid])
        is_worker = (i == 0) == worker_first
        expected = {"users": [(batch.user,)]} if is_worker else {}
        if not (is_worker and not worker_first and operation == "close"):
            expected["action_plans"] = [(head,)]
        assert keys == expected
    (saved,), versions, hits = contents(batch.world, action_plans, plan_versions, alerts)
    assert saved._mapping["status"] == ("done" if operation == "close" else "active")
    current = next(v for v in versions if v._mapping["id"] == saved._mapping["current_version_id"])
    assert current._mapping["version_no"] == (2 if operation == "revise" else 1)
    assert len(hits) == int(worker_first)


@pytest.mark.parametrize("entry", ["direct", "post_close"])
def test_new_candidates_lock_all_reverse_drafts(batch: Batch, entry: str) -> None:
    from app.signals.models import SignalInput

    codes = [CODE, "999992.SZ"] if entry == "post_close" else [CODE]
    facts = MarketFacts(
        price=Decimal("12"),
        required_cash=Decimal("1200"),
        is_suspended=False,
        list_days=100,
        limit_locked_up=False,
        limit_locked_down=False,
    )
    inputs: dict[uuid.UUID, SignalInput] = {}
    peers: dict[uuid.UUID, uuid.UUID] = {}
    snapshots: set[uuid.UUID] = set()
    rules = batch.world.settings.business.market_rules
    for code in codes:
        seller = batch.add("sell", code=code)
        buyer = batch.add("hold", code=code)
        signal = buyer.signal.model_copy(
            update={"proposed_action": Action.BUY, "snapshot_id": uuid.uuid4()}
        )
        inputs[buyer.instance_id] = signal
        snapshots.update([signal.snapshot_id, seller.signal.snapshot_id])
        peer = seller.candidate_signal_id
        assert peer is not None
        with batch.world.engine.begin() as conn:
            assembly.persist(
                conn, batch.user, signal.snapshot_id, service.snapshot_items(signal, facts), BASE
            )
            peers[peer] = _id(
                conn,
                plan_drafts,
                user_id=batch.user,
                security_code=code,
                action="sell",
                signal_ids=[peer],
                created_at=BASE,
                expires_at=_bj(9),
            )
            service.transition(
                conn, service.owned_signal(conn, batch.user, peer), "drafted", "user", BASE
            )

    with _business_sql(batch.world.engine) as log, batch.world.engine.begin() as conn:
        if entry == "direct":
            ((instance, signal),) = inputs.items()
            outcomes = [
                service.write_candidate(
                    conn,
                    user_id=batch.user,
                    instance_id=instance,
                    content=signal,
                    facts=facts,
                    market_rules=rules,
                )
            ]
        else:

            def produce(instance: Row[Any]) -> list[tuple[SignalInput, MarketFacts]]:
                identifier = instance._mapping["id"]
                return [(inputs[identifier], facts)] if identifier in inputs else []

            outcomes = service.post_close_for_user(
                conn, user_id=batch.user, produce=produce, market_rules=rules
            )
    keys, writes = _first_keys(log)
    assert keys["plan_drafts"] == sorted((draft,) for draft in peers.values())
    assert keys["candidate_signals"] == sorted((sid, BASE) for sid in peers)
    assert keys["strategy_instances"] == sorted((identifier,) for identifier in inputs)
    assert keys["securities"] == sorted((code,) for code in codes)
    assert writes[0] == "candidate_signals"
    assert {
        v
        for _, sql, params, _ in log
        if "FOR KEY SHARE OF data_snapshots" in sql
        for k, v in params.items()
        if k.startswith("param_")
    } == snapshots
    new = {uuid.UUID(str(result["id"])) for result in outcomes}
    reasons, history = contents(batch.world, non_executable_reasons, candidate_signal_events)
    assert {
        r._mapping["signal_id"] for r in reasons if r._mapping["code"] == "STRATEGY_CONFLICT"
    } == new | peers.keys()
    for sid, draft in peers.items():
        marks = [
            e._mapping["detail"]
            for e in history
            if e._mapping["signal_id"] == sid and e._mapping["from_state"] == "drafted"
        ]
        assert [m["pending_draft_ids"] for m in marks] == [[str(draft)]]


@pytest.mark.parametrize("entry", ["schedule", "manual", "budget", "plan", "delete"])
def test_release_scope_keeps_original_draft_at_deadline(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    from app.plans import budgets
    from app.plans.service import release_closed_plan_reasons

    sid, draft, _, rid, restriction = _interrupted_candidate(batch, entry)
    with batch.world.engine.begin() as conn:
        decoy = _id(
            conn,
            plan_drafts,
            user_id=batch.user,
            security_code=CODE,
            action="buy",
            signal_ids=[sid],
            created_at=BASE,
            expires_at=_bj(12),
        )
    at = batch.world.at = _bj(9)
    monkeypatch.setattr(service, "database_now", lambda _: at)
    client = batch.world.client(batch.owner)
    with _business_sql(batch.world.engine) as log:
        if entry == "delete":
            assert client.delete(f"{API}/{restriction}").status_code == 200
        elif entry == "manual":
            assert (
                client.post(
                    f"/api/v1/non-executable-reasons/{rid}/release",
                    json={"confirm": True, "note": None},
                ).status_code
                == 200
            )
        else:
            with batch.world.engine.begin() as conn:
                if entry == "schedule":
                    assert service.release_due_schedule_reasons(
                        conn, user_id=batch.user, at=at
                    ) == [rid]
                elif entry == "budget":
                    budgets.refresh_reasons(
                        conn, batch.user, [service.owned_signal(conn, batch.user, sid)], at
                    )
                else:
                    assert release_closed_plan_reasons(conn, batch.user, CODE, uuid.uuid4()) == [
                        str(rid)
                    ]
    keys, _ = _first_keys(log)
    assert keys["plan_drafts"] == [(draft,)]
    assert (decoy,) not in keys["plan_drafts"]
    signals, reasons = contents(batch.world, candidate_signals, non_executable_reasons)
    assert signals[0]._mapping["state"] == reasons[0]._mapping["status"] == "released"


def test_nested_scope_budget_and_waiter(batch: Batch, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.risk.events import lock_risk
    from app.signals.locks import LockScope, ScopeUnstableError, discover_before_write, verified

    engine = batch.world.engine
    rounds = _resume_between_reads(batch, monkeypatch, 3)
    ready = Event()
    waiting_pid = []
    attempts = []

    def waiting_writer() -> None:
        assert ready.wait(WATCHDOG)
        with engine.begin() as conn:
            waiting_pid.append(_backend_pid(conn))
            lock_risk(conn, batch.user)
            service.post_close_for_user(
                conn,
                user_id=batch.user,
                produce=lambda _: [],
                market_rules=batch.world.settings.business.market_rules,
            )

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(waiting_writer)
        with pytest.raises(ScopeUnstableError), engine.begin() as conn:
            lock_risk(conn, batch.user)

            def attempt() -> None:
                attempts.append(_backend_pid(conn))
                if len(attempts) == 3:
                    ready.set()
                    with engine.connect() as probe:
                        _wait_for(
                            lambda: (
                                waiting_pid
                                and probe.scalar(
                                    text("SELECT :pid=ANY(pg_blocking_pids(:waiter))"),
                                    {"pid": attempts[0], "waiter": waiting_pid[0]},
                                )
                            )
                        )

                def discover(scope: LockScope) -> None:
                    scope.include(
                        conn,
                        strategy_instances,
                        select(strategy_instances).where(
                            strategy_instances.c.user_id == batch.user,
                            strategy_instances.c.status == "active",
                        ),
                    )

                verified(conn, discover)

            discover_before_write(conn, attempt)
        future.result(WATCHDOG)
    assert attempts == [attempts[0]] * 3
    assert rounds == [*attempts, *waiting_pid]
    assert attempts[0] != waiting_pid[0]


@pytest.mark.parametrize("entry", ["scoped_schedule", "replay", "standalone_last_reason", "empty"])
def test_schedule_orphan_and_explicit_reason_scope(batch: Batch, entry: str) -> None:
    owner, engine = batch.user, batch.world.engine
    if entry == "standalone_last_reason":
        sid, draft, _, active_id, _ = _interrupted_candidate(batch, "manual")
        with engine.begin() as conn:
            conn.execute(
                update(non_executable_reasons)
                .where(non_executable_reasons.c.id == active_id)
                .values(status="released", released_by="system", released_at=BASE)
            )
        with _business_sql(engine) as log, engine.begin() as conn:
            service.release_last_reason(conn, service.owned_signal(conn, owner, sid), BASE)
        keys, writes = _first_keys(log)
        assert keys == {"candidate_signals": [(sid, BASE)], "plan_drafts": [(draft,)]}
        assert writes[0] == "candidate_signals"
        with engine.connect() as conn:
            assert service.owned_signal(conn, owner, sid)._mapping["state"] == "drafted"
        return

    orphan = uuid.uuid4()
    rid = None
    if entry != "empty":
        row = batch.add("hold")
        with engine.begin() as conn:
            rid = service.add_reason(
                conn,
                signal_id=orphan,
                snapshot_id=row.signal.snapshot_id,
                user_id=owner,
                code="COOLING_OFF",
                release=release_condition("COOLING_OFF", at=_bj(8)),
                at=BASE,
                evidence=[],
            )
            if entry == "replay":
                assert service.release_due_schedule_reasons(conn, user_id=owner, at=_bj(8)) == [rid]
    with _business_sql(engine) as log, engine.begin() as conn:
        released = service.release_due_schedule_reasons(
            conn,
            user_id=owner,
            at=_bj(8),
            cooling_ids=[orphan],
            extra_reason_id=rid if entry == "replay" else None,
        )
    keys, writes = _first_keys(log)
    assert keys == ({"non_executable_reasons": [(rid,)]} if rid else {})
    assert released == ([rid] if entry == "scoped_schedule" else [])
    assert writes == (["non_executable_reasons", "reason_status_events"] if released else [])


@pytest.mark.parametrize("covered", [True, False], ids=["covered", "last"])
def test_standalone_recheck_first_locks(batch: Batch, covered: bool) -> None:
    sid, draft, _, rid, target = _interrupted_candidate(batch, "delete")
    other = batch.restrict(_bj(12)) if covered else None
    with batch.world.engine.begin() as conn:
        restriction = conn.execute(
            update(user_restrictions)
            .where(user_restrictions.c.id == target)
            .values(removed_at=_bj(7))
            .returning(*user_restrictions.c)
        ).one()
    with _business_sql(batch.world.engine) as log, batch.world.engine.begin() as conn:
        released, remaining, gaps = service.recheck_restriction(
            conn, user_id=batch.user, restriction=restriction, at=_bj(7)
        )
    keys, writes = _first_keys(log)
    expected = {
        "user_restrictions": sorted((k,) for k in [target, other] if k is not None),
        "candidate_signals": [(sid, BASE)],
        "non_executable_reasons": [(rid,)],
    }
    if not covered:
        expected["plan_drafts"] = [(draft,)]
    assert keys == expected
    assert writes[0] == "non_executable_reasons"
    assert (released, remaining, gaps) == (([], [rid], []) if covered else ([rid], [], []))
    with batch.world.engine.connect() as observer:
        assert service.owned_signal(observer, batch.user, sid)._mapping["state"] == (
            "blocked" if covered else "drafted"
        )


def test_archive_rejects_instance_committed_after_verification(batch: Batch) -> None:
    from app.common.errors import AppError, ErrorCode
    from app.suggestions import service as archive_service
    from app.suggestions.models import SuggestionInput

    engine = batch.world.engine
    with engine.connect() as creator, engine.connect() as writer:
        assert _backend_pid(creator) != _backend_pid(writer)
        row = batch.add("hold", connection=creator)
        content = SuggestionInput(
            security_code=CODE,
            snapshot_id=uuid.uuid4(),
            feature_set_version=row.signal.feature_set_version,
            conclusions=[row],
            data_status=DataStatus.FRESH,
            data_as_of=BASE,
            created_at=BASE,
            suitable=[],
            gaps=[],
            user_overridden=False,
        )
        with writer.begin():
            assembly.persist(
                writer,
                batch.user,
                content.snapshot_id,
                archive_service.snapshot_items(content),
                BASE,
            )

        def publish(conn, cursor, sql, params, ctx, many):
            if sql == "RELEASE SAVEPOINT scope_discovery":
                creator.commit()

        with _listen(writer, "after_cursor_execute", publish):
            with pytest.raises(AppError) as exc, writer.begin():
                archive_service.archive(writer, user_id=batch.user, content=content)
        assert exc.value.code == ErrorCode.NOT_FOUND
    with engine.connect() as observer:
        assert (
            observer.scalar(
                select(strategy_instances.c.id).where(strategy_instances.c.id == row.instance_id)
            )
            == row.instance_id
        )
    assert contents(batch.world, suggestions, suggestion_threads) == [[], []]


def test_generate_locks_actual_fk_parents_before_first_write(batch: Batch) -> None:
    from sqlalchemy.exc import OperationalError

    first, _, client = _draft(batch, count=1)
    checked = []
    with batch.world.engine.connect() as observer:
        rule = uuid.UUID(first["market_rule_version_id"])
        licence = observer.execute(
            select(data_snapshots.c.licence_id).where(
                data_snapshots.c.user_id == batch.user, data_snapshots.c.purpose == "plan"
            )
        ).scalar_one()

        def probe(conn, cursor, sql, params, ctx, many):
            if checked or not re.search(
                r"\b(?:INSERT INTO|UPDATE|DELETE FROM) (?:app|market)\.", sql
            ):
                return
            assert _backend_pid(conn) != _backend_pid(observer)
            for table, identifier in ((user_data_licences, licence), (market_rule_versions, rule)):
                query = select(table.c.id).where(table.c.id == identifier)
                try:
                    with observer.begin_nested():
                        assert observer.scalar(query.with_for_update(nowait=True)) == identifier
                except OperationalError as error:
                    checked.append(error.orig.sqlstate)
                else:
                    checked.append("unlocked")
                    observer.rollback()

        with _listen(batch.world.engine, "before_cursor_execute", probe):
            response = client.post("/api/v1/plan-drafts", json={"signal_ids": first["signal_ids"]})
        assert response.status_code == 201, response.text
        assert checked == ["55P03", "55P03"]
        stored = observer.execute(
            select(data_snapshots.c.licence_id, plan_drafts.c.market_rule_version_id)
            .join(plan_drafts, plan_drafts.c.snapshot_id == data_snapshots.c.id)
            .where(plan_drafts.c.id == uuid.UUID(response.json()["id"]))
        ).one()
        assert (stored._mapping["licence_id"], stored._mapping["market_rule_version_id"]) == (
            licence,
            rule,
        )


def test_stale_draft_with_list_snapshot(batch: Batch) -> None:
    draft, body, client = _draft(batch, count=1)
    with batch.world.engine.begin() as conn:
        snapshot = _id(
            conn,
            data_snapshots,
            user_id=batch.user,
            purpose="plan",
            items=[],
            hash=hashlib.sha256(b"[]").hexdigest(),
            created_at=BASE,
        )
        stale = _id(
            conn,
            plan_drafts,
            user_id=batch.user,
            security_code=draft["security_code"],
            signal_ids=[uuid.UUID(i) for i in draft["signal_ids"]],
            action="buy",
            status="stale",
            snapshot_id=snapshot,
            created_at=BASE,
            expires_at=_bj(13),
        )
    reply = client.post(f"/api/v1/plan-drafts/{stale}/confirm", json=body)
    assert reply.status_code == 409, reply.text
    assert reply.json()["error"]["code"] == "PLAN_DRAFT_STALE"
