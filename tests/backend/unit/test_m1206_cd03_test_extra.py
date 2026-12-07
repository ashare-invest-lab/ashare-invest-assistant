"""CD-03 复测。全部写入仅用于隔离临时 PG 的虚构夹具。"""

from __future__ import annotations

import datetime as dt
import os
import uuid

import pytest
from sqlalchemy import insert, select

from app.db.tables.accounts import broker_position_snapshots, import_batches
from app.db.tables.research import action_plans
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import (
    candidate_signal_events,
    candidate_signals,
    non_executable_reasons,
    plan_drafts,
    reason_status_events,
    user_restrictions,
)
from app.db.tables.strategy import risk_events
from app.intraday import engine as intraday
from app.signals import service
from app.workers import assembly
from tests.backend.unit import test_m1206_cd03_cooling_archive as cases

engine = cases.engine
world = cases.world
BASE = cases.BASE
CODE = cases.CODE
DRAFTS = "/api/v1/plan-drafts"


@pytest.fixture
def batch(request):
    assert os.environ.get("AIA_TEST_DATABASE_URL"), "本组必须使用真 PG"
    return cases.Batch(request.getfixturevalue("world"))


def _risk_writer_race(batch, record_property, archive_first):
    stop = batch.add("hold", stop=True)
    earlier = stop.signal.model_copy(update={"snapshot_id": uuid.uuid4()})
    with batch.world.engine.begin() as conn:
        stored = conn.scalar(
            select(data_snapshots.c["items"]).where(data_snapshots.c.id == stop.signal.snapshot_id)
        )
        older_items = {
            key: value for key, value in stored.items() if key != "risk_control_evaluation"
        }
        older_items["signal_input"] = earlier.model_dump(mode="json")
        assembly.persist(conn, batch.user, earlier.snapshot_id, older_items, BASE)
    batch.archive([stop.model_copy(update={"signal": earlier})])
    assert cases.contents(batch.world, risk_events, user_restrictions) == [[], []]

    def worker():
        batch.world.run(at=BASE)

    def archive():
        return batch.archive([stop])

    pair = (archive, worker) if archive_first else (worker, archive)
    outcomes = cases.serialize(batch, record_property, *pair)
    archived = outcomes[0 if archive_first else 1]
    (event,), (restriction,) = cases.contents(batch.world, risk_events, user_restrictions)
    assert str(restriction.source_risk_event_id) == event.detail["payload"]["id"]
    assert restriction.until == cases._bj(12, 15)
    assert str(event.suggestion_id) == archived["suggestion"]["id"]


def test_worker_creates_episode_before_competing_archive(batch, record_property):
    _risk_writer_race(batch, record_property, archive_first=False)


def test_archive_creates_episode_before_competing_worker(batch, record_property):
    _risk_writer_race(batch, record_property, archive_first=True)


def test_archive_cooling_uses_right_open_http_deadline_in_both_offsets(batch):
    deadline = cases._bj(8)
    client = batch.world.client(batch.owner)
    for code, until in (
        ("999992.SH", deadline.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("999993.SH", deadline.isoformat()),
    ):
        earlier = batch.add(code=code, at=deadline - dt.timedelta(microseconds=1))
        at_end = batch.add(code=code, at=deadline)
        batch.world.at = BASE
        response = client.post(
            cases.API,
            json={
                "kind": "cooling_off",
                "target_type": "security",
                "target_id": code,
                "until": until,
            },
        )
        assert response.status_code == 201, response.json()
        first = batch.archive([earlier])["suggestion"]["executability"]
        second = batch.archive([at_end])["suggestion"]["executability"]
        assert first["blocked_signal_ids"] == [str(earlier.candidate_signal_id)]
        assert second["executable_signal_ids"] == [str(at_end.candidate_signal_id)]
        assert second["reason_ids"] == []
    restrictions, reasons = cases.contents(batch.world, user_restrictions, non_executable_reasons)
    assert len(restrictions) == len(reasons) == 2
    assert {r.until for r in restrictions} == {deadline}
    assert {r.next_check_at for r in reasons} == {deadline}
    assert set(batch.schedule(deadline)) == {r.id for r in reasons}


def test_archive_does_not_modify_existing_foreign_candidate(batch):
    other = batch.world.owner(with_suggestion=False)
    with batch.world.engine.begin() as conn:
        source = cases._id(
            conn,
            import_batches,
            user_id=other.user,
            account_id=other.account,
            status="committed",
            kind="positions",
        )
        cases._id(
            conn,
            broker_position_snapshots,
            account_id=other.account,
            import_batch_id=source,
            as_of=cases._bj(1),
            created_at=cases._bj(1),
            cash_balance=50000,
            cash_available=50000,
            version_no=1,
        )
    batch.world.candidate_reasons(other, BASE)
    signals, history, reasons = cases.contents(
        batch.world, candidate_signals, candidate_signal_events, non_executable_reasons
    )
    (foreign,) = signals
    assert foreign.user_id == other.user and foreign.state == "open" and reasons == []
    own = batch.add()
    batch.restrict(cases._bj(9), owner=other.user)
    before_stop = batch.archive()["suggestion"]["executability"]
    assert before_stop["executable_signal_ids"] == [str(own.candidate_signal_id)]
    batch.add("hold", stop=True)
    first = batch.archive()["suggestion"]["executability"]
    assert first["blocked_signal_ids"] == [str(own.candidate_signal_id)]
    client = batch.world.client(other)
    response = client.get(f"/api/v1/candidate-signals/{foreign.id}")
    assert response.status_code == 200, response.json()
    assert response.json()["state"] == "open" and response.json()["reason_ids"] == []
    signals, events, reasons = cases.contents(
        batch.world, candidate_signals, candidate_signal_events, non_executable_reasons
    )
    assert [row for row in signals if row.id == foreign.id] == [foreign]
    assert [row for row in events if row.signal_id == foreign.id] == history
    assert {row.signal_id for row in reasons} == {own.candidate_signal_id}


def test_empty_archive_rejects_before_snapshot_write(batch, monkeypatch):
    def unexpected_write(*args, **kwargs):
        pytest.fail("空批已进入快照写入口")

    monkeypatch.setattr(assembly, "persist", unexpected_write)
    with pytest.raises(ValueError, match="empty_archive_conclusions"):
        batch.archive([])


def test_blocked_suggestion_http_matches_public_projection(batch):
    batch.add()
    batch.add("hold", stop=True)
    archived = batch.archive()["suggestion"]
    client = batch.world.client(batch.owner)
    path = "/api/v1/suggestions"
    detail = client.get(f"{path}/{archived['id']}")
    listing = client.get(path, params={"security_code": CODE})
    assert detail.status_code == listing.status_code == 200
    assert set(detail.json()) == {
        "id",
        "security_code",
        "name",
        "created_at",
        "status",
        "origin",
        "snapshot_id",
        "feature_set_version",
        "candidate_signal_ids",
        "executability",
        "plan_draft_ids",
        "horizon_assessment",
        "consensus",
        "strategies",
        "dimension_matrix",
        "divergence",
        "risk_flags",
        "evidence",
        "explanation",
        "supersedes_id",
        "superseded_by_id",
        "engine_policy",
        "data_status",
        "data_as_of",
        "gaps",
    }
    assert set(detail.json()["executability"]) == {
        "status",
        "reason_ids",
        "executable_signal_ids",
        "blocked_signal_ids",
    }
    assert detail.json()["executability"] == archived["executability"]
    assert detail.json()["executability"]["status"] == "blocked"
    assert set(listing.json()) == {"items", "next_cursor"}
    (item,) = listing.json()["items"]
    assert set(item) == {
        "id",
        "security_code",
        "name",
        "created_at",
        "status",
        "consensus",
        "actions",
        "executability_status",
        "divergent_dimensions",
        "top_score",
    }
    assert item["id"] == archived["id"] and item["executability_status"] == "blocked"
    assert len(item["actions"]) == 2
    assert all(
        set(action) == {"strategy_key", "strategy_name", "action", "t_leg", "lifecycle"}
        for action in item["actions"]
    )


def _draft_write_race(batch, record_property, action, archive_first):
    draft, confirm_body, client = cases._draft(batch)
    batch.restrict(cases._bj(8), code=draft["security_code"])

    def write():
        if action == "discard":
            return client.post(f"{DRAFTS}/{draft['id']}/discard", json={})
        if action == "confirm":
            return client.post(f"{DRAFTS}/{draft['id']}/confirm", json=confirm_body)
        return client.post(DRAFTS, json={"signal_ids": draft["signal_ids"]})

    pair = (batch.archive, write) if archive_first else (write, batch.archive)
    result = cases.serialize(batch, record_property, *pair)
    response = result[1 if archive_first else 0]
    archived = result[0 if archive_first else 1]
    assert set(archived["suggestion"]["executability"]["blocked_signal_ids"]) == set(
        draft["signal_ids"]
    )
    drafts, reasons, plans = cases.contents(
        batch.world, plan_drafts, non_executable_reasons, action_plans
    )
    assert plans == []
    assert len(reasons) == 2 and all(r.status == "active" for r in reasons)
    if action == "discard":
        # §7.7 allows abandoning a pending draft during a restriction.
        assert response.status_code == 200, response.json()
        assert response.json()["id"] == draft["id"]
        assert len(drafts) == 1 and drafts[0].status == "discarded"
        assert set(batch.schedule(cases._bj(8))) == {r.id for r in reasons}
        states = cases.contents(batch.world, candidate_signals)[0]
        assert {s.state for s in states} == {"released"}
    elif archive_first:
        assert response.status_code == 409, response.json()
        assert response.json()["error"]["code"] == "SIGNAL_NOT_EXECUTABLE"
        assert response.json()["error"]["details"]["reason_ids"] == sorted(
            str(r.id) for r in reasons
        )
        assert len(drafts) == 1 and drafts[0].status == "pending"
    else:
        assert response.status_code == 201, response.json()
        assert response.json()["id"] != draft["id"]
        assert {str(row.id) for row in drafts} == {draft["id"], response.json()["id"]}
        assert {row.status for row in drafts} == {"pending"}


def test_archive_then_generate_serializes_and_reports_live_reasons(batch, record_property):
    _draft_write_race(batch, record_property, "generate", archive_first=True)


def test_generate_then_archive_serializes_and_preserves_drafts(batch, record_property):
    _draft_write_race(batch, record_property, "generate", archive_first=False)


def test_confirm_waits_for_archive_and_reports_both_cooling_reasons(batch, record_property):
    _draft_write_race(batch, record_property, "confirm", archive_first=True)


def test_archive_then_discard_serializes_and_prevents_draft_restoration(batch, record_property):
    _draft_write_race(batch, record_property, "discard", archive_first=True)


def test_discard_then_archive_serializes_and_releases_without_draft(batch, record_property):
    _draft_write_race(batch, record_property, "discard", archive_first=False)


def test_release_tolerates_null_legacy_interruption_ids(batch):
    draft, _, _ = cases._draft(batch)
    batch.restrict(cases._bj(8), code=draft["security_code"])
    batch.archive()
    with batch.world.engine.begin() as conn:
        conn.execute(
            insert(candidate_signal_events).values(
                id=uuid.uuid4(),
                signal_id=uuid.UUID(draft["signal_ids"][0]),
                from_state="released",
                to_state="drafted",
                cause="user",
                at=BASE,
                detail={"interruption_ids": None},
            )
        )
    reasons, history = cases.contents(batch.world, non_executable_reasons, reason_status_events)
    assert all(r.status == "active" for r in reasons)
    assert set(batch.schedule(cases._bj(8))) == {r.id for r in reasons}
    states, events, after = cases.contents(
        batch.world, candidate_signals, candidate_signal_events, reason_status_events
    )
    assert {s.state for s in states} == {"drafted"}
    assert {e.signal_id for e in events if e.cause == "reason_released"} == {s.id for s in states}
    assert len(after) == len(history) + 2


def test_intraday_zero_match_projects_with_null_legacy_snapshot_input(batch, monkeypatch):
    write_fixture = cases._id

    def legacy_snapshot(conn, table, **values):
        if table is data_snapshots and values.get("purpose") == "suggestion":
            values["items"] = {"input": None}
        return write_fixture(conn, table, **values)

    monkeypatch.setattr(cases, "_id", legacy_snapshot)
    event_id = cases._zero_match_event(batch, monkeypatch, None)
    for _ in range(2):
        assert intraday.handoff(batch.world.settings, event_id, None) == 0
        ((projection,),) = cases.contents(batch.world, intraday.signal_event_projections)
        assert projection.event_id == event_id
        assert projection.user_id == batch.user
        assert projection.instance_ids == []
        assert projection.candidate_signal_id is None


def test_retained_same_template_reason_releases_on_candidate_read(batch):
    created = cases.recent_session(batch)
    row = batch.add(at=created)
    first = batch.archive()["suggestion"]
    sid = row.candidate_signal_id
    deadline = created + dt.timedelta(minutes=1)
    with batch.world.engine.begin() as conn:
        original_reason = service.add_reason(
            conn,
            signal_id=sid,
            user_id=batch.user,
            snapshot_id=row.signal.snapshot_id,
            code="SAME_TEMPLATE_COOLDOWN",
            release=service.same_template_release(deadline),
            at=created,
            evidence=[],
        )
        service.transition(
            conn,
            service.owned_signal(conn, batch.user, sid),
            "blocked",
            "executability_check",
            created,
        )
    before = cases.contents(batch.world, non_executable_reasons, candidate_signal_events)
    carried = batch.archive(carry_from_snapshot_id=uuid.UUID(first["snapshot_id"]))
    assert carried["suggestion"]["executability"]["reason_ids"] == [str(original_reason)]
    assert cases.contents(batch.world, non_executable_reasons, candidate_signal_events) == before

    response = batch.world.client(batch.owner).get(f"/api/v1/candidate-signals/{sid}")
    assert response.status_code == 200, response.json()
    assert response.json()["state"] == "released"
    assert response.json()["reason_ids"] == [str(original_reason)]
    ((reason,),) = cases.contents(batch.world, non_executable_reasons)
    assert reason.id == original_reason and reason.status == "released"
