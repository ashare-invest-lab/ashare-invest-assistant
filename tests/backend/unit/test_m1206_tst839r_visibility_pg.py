"""隔离 PostgreSQL 中用虚构证券验证同时间戳多批次的事务可见性。"""

import datetime as dt
import os
from argparse import Namespace
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.aggregates.market_overview import build_market_overview
from app.db.tables.market import quotes_snapshot
from app.marketdata import realtime_publish
from app.marketdata.quotes_read import read_quotes
from app.workers import jobs
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, insert
from sqlalchemy.engine import make_url

from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    CLOCK,
    NOW,
    seed_owner,
    seed_security,
)

CODE = "999994.SH"
QUOTE_TS = NOW - dt.timedelta(seconds=5)


@pytest.fixture
def isolated_engine(repo_root: Path) -> Iterator[Engine]:
    url = make_url(os.environ["AIA_TEST_DATABASE_URL"]).set(drivername="postgresql")
    assert url.host == "127.0.0.1" and url.port in {5432, 55431, 55432} and not url.query
    name = f"t839r_{uuid4().hex}"
    identifier = sql.Identifier(name)
    test_url = url.set(drivername="postgresql+psycopg", database=name)
    engine = create_engine(test_url, connect_args={"connect_timeout": 5})
    with psycopg.connect(url.render_as_string(hide_password=False), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            config = Config(
                cmd_opts=Namespace(x=[f"url={test_url.render_as_string(hide_password=False)}"])
            )
            config.set_main_option("script_location", str(repo_root / "src/backend/migrations"))
            command.upgrade(config, "head")
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(identifier))


def seed_batch(
    conn: Connection, licence: UUID, batch: UUID, revision: int, fetched_at: dt.datetime, pct: str
) -> None:
    conn.execute(insert(quotes_snapshot).values(
        code=CODE, source="mairui", source_licence_id=licence, batch_id=batch,
        ts=QUOTE_TS, revision=revision, fetched_at=fetched_at, price=120,
        pct_change=Decimal(pct), amount=12000,
    ))


def test_readers_see_new_batch_only_after_commit(
    isolated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, revised, late_insert = uuid4(), uuid4(), uuid4()
    publish = Mock(return_value=True)
    monkeypatch.setattr(realtime_publish, "publish", publish)
    monkeypatch.setattr(jobs, "_redis", lambda _: Mock(spec=["close"]))

    with isolated_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        seed_security(conn, CODE)
        seed_batch(conn, licence, first, 1, QUOTE_TS + dt.timedelta(seconds=2), "1.23445")

    def assert_readers(at: dt.datetime, expected: str, *, revision_visible: bool) -> None:
        with isolated_engine.connect() as reader:
            quotes = read_quotes(reader, owner=owner, codes=(CODE,), as_of=at)
            overview = build_market_overview(reader, owner, CLOCK, at, 30)
        item, = quotes.items
        card, = overview.indices
        assert item.change_pct == card.change_pct == expected
        assert item.t is not None and dt.datetime.fromisoformat(item.t) == card.t == QUOTE_TS

        publish.reset_mock()
        settings = SimpleNamespace(redis_url=True)
        for batch in (first, revised):
            realtime_publish.publish_committed_batch(
                isolated_engine, settings, owner=owner, batch_id=batch, codes=(CODE,),
                clock=lambda: at,
            )
        assert [call.args[3]["items"][0]["change_pct"] for call in publish.call_args_list] == (
            ["1.2345", expected] if revision_visible else ["1.2345"]
        )
        for call in publish.call_args_list:
            assert dt.datetime.fromisoformat(call.args[3]["data_as_of"]) == QUOTE_TS

    # Readers use separate connections while two newer inserts are uncommitted.
    before_revision = NOW - dt.timedelta(seconds=2)
    with isolated_engine.begin() as writer:
        seed_batch(writer, licence, revised, 2, NOW, "-2.34565")
        seed_batch(writer, licence, late_insert, 0, QUOTE_TS, "9.88")
        assert_readers(NOW, "1.2345", revision_visible=False)

    # A historical read still cannot see the revision, even after commit.
    assert_readers(before_revision, "1.2345", revision_visible=False)
    assert_readers(
        NOW.astimezone(dt.timezone(dt.timedelta(hours=8))), "-2.3457", revision_visible=True,
    )
