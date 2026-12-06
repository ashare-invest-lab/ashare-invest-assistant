"""候选信号原因的 HTTP 时间输出，使用测试库内回滚的虚构夹具。"""

from collections.abc import Iterator
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url

from app.api.v1.candidate_signals import router
from app.auth.deps import current_auth, get_engine
from app.config import get_settings
from app.db.tables.market import securities
from app.db.tables.signals import candidate_signals, non_executable_reasons
from app.db.tables.strategy import strategies, strategy_versions
from app.db.tables.users import users

pytestmark = pytest.mark.integration

DETECTED_AT = datetime(2026, 11, 6, 18, 4, 5, 123456, tzinfo=UTC)
EVIDENCE = [
    {"id": "synthetic", "provider": "system", "fetched_at": "2026-11-06T18:03:00Z"}
]
RELEASE_CONDITION = {"kind": "manual", "at": None, "human_text": "虚构条件"}
REASONS = "/api/v1/non-executable-reasons"


@pytest.fixture
def seeded_reason(pg_url: str) -> Iterator[tuple[TestClient, Connection, UUID, UUID]]:
    engine = create_engine(
        make_url(pg_url).set(drivername="postgresql+psycopg"), hide_parameters=True
    )
    try:
        with engine.connect() as conn:
            conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))
            owner, strategy, version, signal, reason = (uuid4() for _ in range(5))
            code = "999991.SH"
            conn.execute(
                insert(users).values(
                    id=owner,
                    username="m1206_" + owner.hex[:16],
                    password_hash=owner.hex,
                    role="user",
                    status="approved",
                )
            )
            conn.execute(
                pg_insert(securities)
                .values(
                    code=code,
                    type="stock",
                    name="虚构证券",
                    exchange="SH",
                    board="main",
                    listing_status="listed",
                )
                .on_conflict_do_nothing()
            )
            conn.execute(
                insert(strategies).values(
                    id=strategy,
                    key="synthetic_" + strategy.hex,
                    name="虚构策略",
                    owner_user_id=owner,
                )
            )
            conn.execute(
                insert(strategy_versions).values(
                    id=version,
                    strategy_id=strategy,
                    version_no=1,
                    config={},
                    config_hash=version.hex,
                )
            )
            conn.execute(
                insert(candidate_signals).values(
                    id=signal,
                    user_id=owner,
                    strategy_version_id=version,
                    security_code=code,
                    horizon="swing",
                    proposed_action="buy",
                    state="blocked",
                    rule_refs=[
                        {
                            "rule_id": "synthetic",
                            "role": "entry",
                            "dimension": "technical",
                            "passed": True,
                        }
                    ],
                    evidence=EVIDENCE,
                    counter_evidence=[
                        {"text": "虚构反证", "evidence_ids": ["synthetic"]}
                    ],
                    invalidation=[
                        {"text": "虚构失效条件", "evidence_ids": ["synthetic"]}
                    ],
                    model_refs=[],
                )
            )
            conn.execute(
                insert(non_executable_reasons).values(
                    id=reason,
                    signal_id=signal,
                    user_id=owner,
                    code="DATA_STALE",
                    detected_at=DETECTED_AT,
                    evidence=EVIDENCE,
                    release_condition=RELEASE_CONDITION,
                    machine_checkable=False,
                )
            )
            app = FastAPI()
            app.include_router(router, prefix="/api/v1")
            app.dependency_overrides[current_auth] = lambda: SimpleNamespace(
                user_id=owner
            )
            app.dependency_overrides[get_engine] = lambda: SimpleNamespace(
                begin=lambda: nullcontext(conn)
            )
            app.dependency_overrides[get_settings] = lambda: SimpleNamespace(
                page_limit_default=20,
                page_limit_max=200,
            )
            with TestClient(app) as client:
                yield client, conn, signal, reason
    finally:
        engine.dispose()


def test_reason_detected_at_is_plus_0800(
    seeded_reason: tuple[TestClient, Connection, UUID, UUID],
) -> None:
    client, _, signal, reason = seeded_reason
    responses = [
        client.get(REASONS, params={"signal_id": str(signal)}),
        client.get(REASONS, params={"signal_ids": str(signal)}),
        client.get(f"{REASONS}/{reason}"),
    ]
    for response in responses:
        assert response.status_code == 200
    for item in [
        responses[0].json()["items"][0],
        responses[1].json()["items"][0],
        responses[2].json(),
    ]:
        assert item["id"] == str(reason)
        assert item["detected_at"].endswith("+08:00")
        assert datetime.fromisoformat(item["detected_at"]) == DETECTED_AT
        assert item["evidence"] == EVIDENCE
        assert item["release_condition"] == RELEASE_CONDITION


def test_reason_released_at_is_plus_0800_and_null_stays_null(
    seeded_reason: tuple[TestClient, Connection, UUID, UUID],
) -> None:
    client, conn, signal, reason = seeded_reason
    before = client.get(f"{REASONS}/{reason}")
    assert before.status_code == 200
    assert before.json()["released_at"] is None

    response = client.post(
        f"{REASONS}/{reason}/release", json={"confirm": True, "note": None}
    )
    assert response.status_code == 200
    stored = conn.execute(
        select(
            non_executable_reasons.c.detected_at, non_executable_reasons.c.released_at
        ).where(non_executable_reasons.c.id == reason)
    ).one()
    assert stored.detected_at == DETECTED_AT
    assert stored.released_at is not None
    detail = client.get(f"{REASONS}/{reason}")
    listing = client.get(
        REASONS, params={"signal_id": str(signal), "status": "released"}
    )
    assert detail.status_code == listing.status_code == 200
    (listed_reason,) = listing.json()["items"]
    for item in (response.json(), detail.json(), listed_reason):
        assert item["id"] == str(reason)
        assert item["released_at"].endswith("+08:00")
        assert datetime.fromisoformat(item["released_at"]) == stored.released_at
        assert item["detected_at"].endswith("+08:00")
        assert datetime.fromisoformat(item["detected_at"]) == DETECTED_AT
