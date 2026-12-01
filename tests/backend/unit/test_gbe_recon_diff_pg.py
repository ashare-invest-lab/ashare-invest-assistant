"""Build and read account reconciliation with fictional fixtures in a disposable test database."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
from argparse import Namespace
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import Connection, Row, create_engine, insert, select
from sqlalchemy.engine import make_url

from app.aggregates import models, reconciliation
from app.api.v1 import aggregates, daily_reports
from app.auth import deps
from app.db.tables.accounts import accounts, reconciliation_items, reconciliation_runs
from app.db.tables.realtime import daily_reports as reports
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.reports import service
from app.schemas.enums import MarketSession

OWNER = UUID(int=611)
ACCOUNT = UUID(int=612)
FIRST_RUN = UUID(int=613)
AT = dt.datetime(2026, 11, 18, 10, tzinfo=dt.UTC)
LATER = AT + dt.timedelta(minutes=1)
DAY = AT.date()


@pytest.fixture
def pg() -> Iterator[Connection]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.skip("DSN missing")
    url = make_url(preset)
    if url.host != "127.0.0.1" or url.query:
        pytest.skip("PG skip: an isolated loopback test URL is required")
    admin_url = url.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        admin = psycopg.connect(admin_url, hostaddr="127.0.0.1", autocommit=True, connect_timeout=3)
    except psycopg.Error:
        pytest.skip("PG skip: test service unreachable")
    name = "gbe_recon_diff_" + uuid4().hex
    database = sql.Identifier(name)
    test_url = url.set(drivername="postgresql+psycopg", database=name)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        engine = create_engine(test_url, hide_parameters=True)
        try:
            config = Config(
                cmd_opts=Namespace(x=[f"url={test_url.render_as_string(hide_password=False)}"])
            )
            config.set_main_option(
                "script_location",
                str(Path(__file__).resolve().parents[3] / "src/backend/migrations"),
            )
            command.upgrade(config, "head")
            with engine.begin() as conn:
                yield conn
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(database))


def get_report(pg: Connection, report_id: UUID) -> Row:
    return pg.execute(select(reports).where(reports.c.id == report_id)).one()


def test_rebuild_uses_first_completed_reconciliation(
    pg: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    pg.execute(
        insert(users).values(
            id=OWNER,
            username="fictional_recon",
            role="user",
            status="approved",
            password_hash="unusable",  # noqa: S106 - fictional fixture
        )
    )
    pg.execute(insert(accounts).values(id=ACCOUNT, user_id=OWNER, name="Fictional"))
    pg.execute(insert(reports).values(user_id=OWNER, trade_date=DAY, status="failed"))
    pg.execute(
        insert(reconciliation_runs).values(
            id=FIRST_RUN,
            account_id=ACCOUNT,
            status="diff",
            created_at=AT,
        )
    )
    pg.execute(
        insert(reconciliation_items).values(
            run_id=FIRST_RUN,
            kind="quantity_mismatch",
            security_code="FICTIONAL-Q",
            ours={"value": "49021"},
            broker={"value": "1"},
            diff={"value": "49020"},
        )
    )
    first_id = service.build(pg, OWNER, DAY, AT)
    first = get_report(pg, first_id)
    assert (first.revision, first.status) == (2, "partial")
    original = first.body

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return LATER.astimezone(tz) if tz is not None else LATER.replace(tzinfo=None)

    monkeypatch.setattr(aggregates, "dt", SimpleNamespace(datetime=FixedDateTime, UTC=dt.UTC))
    app = FastAPI()
    app.include_router(daily_reports.router)
    app.include_router(aggregates.router)
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=OWNER)
    app.dependency_overrides[deps.get_engine] = lambda: SimpleNamespace(
        connect=lambda: nullcontext(pg)
    )
    app.dependency_overrides[deps.get_settings] = lambda: SimpleNamespace(
        page_limit_default=20,
        business=SimpleNamespace(
            market_rules=None,
            realtime=SimpleNamespace(
                intervals=SimpleNamespace(pro_tier1_interval_s=60, effective_stale_threshold_s=180)
            ),
        ),
    )
    monkeypatch.setattr(
        aggregates,
        "market_clock",
        lambda *_: models.MarketClock(trade_date=DAY, session=MarketSession.CLOSED),
    )
    client = TestClient(app)
    archive_url = f"/daily-reports/{DAY}"
    before = client.get(archive_url)
    today_before = client.get("/today")
    assert today_before.status_code == 200
    pg.execute(
        insert(reconciliation_runs).values(account_id=ACCOUNT, status="matched", created_at=LATER)
    )
    assert reconciliation.read(pg, ACCOUNT, LATER)["status"] == "matched"
    live = client.get("/reconciliation")
    assert before.status_code == live.status_code == 200
    assert live.json()["status"] == "matched"
    assert service.build(pg, OWNER, DAY, LATER) == first_id
    assert client.get("/daily-reports").json()["items"][0]["reconciliation_status"] == "diff"

    # Simulate a previously archived revision from the old behavior, then force a new
    # revision through a change in an unrelated input to build().
    drift = original | {
        "reconciliation": {
            "status": "matched",
            "as_of": LATER.isoformat(),
            "diff_count": 0,
            "important_count": 0,
        }
    }
    pg.execute(
        insert(reports).values(
            user_id=OWNER,
            account_id=ACCOUNT,
            trade_date=DAY,
            revision=3,
            status="ready",
            generated_at=LATER,
            body=drift,
        )
    )
    pg.execute(
        insert(pipeline_runs).values(
            kind="daily_batch",
            run_date=DAY,
            step="tb76.daily_analysis",
            status="ok",
            stats={"users": {str(OWNER): {"issues": []}}},
            finished_at=LATER,
        )
    )
    built_at = LATER + dt.timedelta(minutes=1)
    rebuilt_id = service.build(pg, OWNER, DAY, built_at)
    rebuilt = get_report(pg, rebuilt_id)
    assert rebuilt.revision == 4
    assert rebuilt.body["reconciliation"] == original["reconciliation"]
    assert first.body == get_report(pg, first_id).body
    assert service.build(pg, OWNER, DAY, built_at) == rebuilt_id

    frozen = {
        "status": "diff",
        "diff_count": 1,
        "important_count": 1,
        "diff_types": [{"kind": "quantity_mismatch", "count": 1, "important": True}],
    }
    stored = dict(rebuilt.body["reconciliation"])
    assert dt.datetime.fromisoformat(stored.pop("as_of")) == AT
    assert stored == frozen
    after = client.get(archive_url)
    assert after.status_code == 200
    assert after.json()["reconciliation"] == before.json()["reconciliation"]
    item = client.get("/daily-reports").json()["items"][0]
    assert item["reconciliation_status"] == "diff"
    assert item["reconciliation"] == after.json()["reconciliation"]
    assert today_before.json()["reconciliation"] == before.json()["reconciliation"]
    today_after = client.get("/today")
    assert today_after.status_code == 200
    current = today_after.json()["reconciliation"]
    assert current["status"] == "matched"
    assert current["diff_types"] == live.json()["diff_types"] == []


def test_rebuild_preserves_legacy_reconciliation(pg: Connection) -> None:
    pg.execute(
        insert(users).values(
            id=OWNER,
            username="fictional_legacy",
            role="user",
            status="approved",
            password_hash="unusable",  # noqa: S106 - fictional fixture
        )
    )
    pg.execute(insert(accounts).values(id=ACCOUNT, user_id=OWNER, name="Fictional"))
    legacy = {
        "status": "diff",
        "as_of": "2026-11-18T18:00:00+08:00",
        "diff_count": 1,
        "important_count": 1,
    }
    first_id = pg.execute(
        insert(reports)
        .values(
            user_id=OWNER,
            account_id=ACCOUNT,
            trade_date=DAY,
            status="ready",
            generated_at=AT,
            body={"reconciliation": legacy},
        )
        .returning(reports.c.id)
    ).scalar_one()
    pg.execute(
        insert(reconciliation_runs).values(account_id=ACCOUNT, status="matched", created_at=LATER)
    )

    report_id = service.build(pg, OWNER, DAY, LATER)
    assert get_report(pg, report_id).body["reconciliation"] == legacy
    assert get_report(pg, first_id).body == {"reconciliation": legacy}
    assert service.build(pg, OWNER, DAY, LATER) == report_id
