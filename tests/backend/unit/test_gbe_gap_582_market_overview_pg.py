"""Market overview acceptance against an isolated PostgreSQL DB with fictional rows."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import socket
from argparse import Namespace
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, insert
from sqlalchemy.engine import make_url

from app.aggregates import service
from app.aggregates.market_overview import MarketOverview, _dedupe_gaps, build_market_overview
from app.aggregates.models import Gap, MarketClock
from app.api.v1 import aggregates
from app.api.v1 import quotes as quote_routes
from app.auth import deps
from app.config import Settings
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, quotes_snapshot, securities
from app.db.tables.ops import ingest_request_log
from app.db.tables.users import users
from app.schemas.enums import DataStatus, GapReason, MarketSession
from tests.backend.pg_drop_support import drop_database

NOW = dt.datetime(2026, 11, 13, 2, tzinfo=dt.UTC)  # 10:00 Beijing
CLOCK = MarketClock(trade_date=NOW.date(), session=MarketSession.MORNING)
INCOMPLETE_INDEX = "999991.SH"
COMPLETE_INDEX = "999992.SH"
STOCK = "999993.SH"


@pytest.fixture
def pg_engine(repo_root: Path) -> Iterator[Engine]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    url = make_url(dsn)
    name = f"gbe_gap_582_{uuid4().hex}"
    admin_dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        admin = psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError:
        pytest.fail("AIA_TEST_DATABASE_URL 指向的隔离 PG 连不上", pytrace=False)

    test_url = url.set(drivername="postgresql+psycopg", database=name)
    engine = create_engine(test_url, connect_args={"connect_timeout": 5})
    database = sql.Identifier(name)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            config = Config(
                cmd_opts=Namespace(x=[f"url={test_url.render_as_string(hide_password=False)}"])
            )
            config.set_main_option("script_location", str(repo_root / "src/backend/migrations"))
            command.upgrade(config, "head")
            yield engine
        finally:
            engine.dispose()
            drop_database(admin, name)


def seed_owner(conn: Connection, *, expires_on: dt.date | None = None) -> tuple[UUID, UUID]:
    # Only fictional users and licence metadata in the per-test database.
    owner, licence = uuid4(), uuid4()
    conn.execute(
        insert(users).values(
            id=owner,
            username=f"gap_{owner.hex[:16]}",
            password_hash=owner.hex,
            role="user",
            status="approved",
        )
    )
    conn.execute(
        insert(user_data_licences).values(
            id=licence,
            user_id=owner,
            status="active",
            ciphertext=b"\x00",
            licence_hmac=licence.bytes,
            seal_key_version=1,
            tier="annual",
            expires_on=expires_on,
        )
    )
    return owner, licence


def seed_security(conn: Connection, code: str, kind: str = "index") -> None:
    conn.execute(
        insert(securities).values(
            code=code, type=kind, name=f"虚构证券 {code}", exchange=code.rsplit(".", 1)[-1], listing_status="listed"
        )
    )


def seed_quote(
    conn: Connection,
    licence: UUID,
    code: str,
    batch: UUID,
    *,
    ts: dt.datetime = NOW,
    fetched_at: dt.datetime = NOW,
    complete: bool = True,
    price: int = 120,
) -> None:
    conn.execute(
        insert(quotes_snapshot).values(
            code=code,
            ts=ts,
            fetched_at=fetched_at,
            source="mairui",
            source_licence_id=licence,
            batch_id=batch,
            price=price if complete else None,
            pct_change=1 if complete else None,
            amount=price * 100 if complete else None,
        )
    )


def read_three_entries(
    pg_engine: Engine, owner: UUID, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    *, now: dt.datetime = NOW, clock: MarketClock = CLOCK,
    private_quote_at: dt.datetime | None = None,
) -> MarketOverview:
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    from app.main import create_app

    settings = Settings(app_env="test", database_url=None, redis_url=None, _env_file=None)
    app = create_app(settings)
    # A read-only transaction also rejects any attempt to enqueue via a DB outbox.
    reader = pg_engine.execution_options(postgresql_readonly=True)
    app.dependency_overrides[deps.get_engine] = lambda: reader
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
    app.dependency_overrides[deps.get_settings] = lambda: settings

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    def frozen_clock(_conn: Connection, as_of: dt.datetime, _rules: object) -> MarketClock:
        assert as_of == now
        return clock

    def deny_socket(*_args: object, **_kwargs: object) -> None:
        pytest.fail("market overview attempted a socket connection (queue or upstream)")

    monkeypatch.setattr(aggregates, "dt", SimpleNamespace(datetime=FrozenDateTime, UTC=dt.UTC))
    monkeypatch.setattr(aggregates, "market_clock", frozen_clock)
    # psycopg uses libpq. Python socket connections to Redis or vendors are forbidden.
    monkeypatch.setattr(socket.socket, "connect", deny_socket)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_socket)
    monkeypatch.setattr(socket, "create_connection", deny_socket)

    stale_threshold = settings.business.realtime.intervals.effective_stale_threshold_s
    with TestClient(app) as client:
        response = client.get("/api/v1/market/overview")
        if private_quote_at is not None:
            monkeypatch.setattr(quote_routes, "read_quotes", partial(quote_routes.read_quotes, as_of=now))
            quote = client.get("/api/v1/quotes", params={"codes": STOCK})
            assert quote.status_code == 200, quote.text
            item, = quote.json()["items"]
            assert item["data_status"] == "fresh"
            assert dt.datetime.fromisoformat(item["data_as_of"]) == private_quote_at
    assert response.status_code == 200, response.text
    with reader.connect() as conn:
        intervals = settings.business.realtime.intervals
        via_service = service.market(
            conn, owner, clock, now, stale_threshold,
            market_rules=settings.business.market_rules,
            all_market_interval_s=intervals.all_market_interval_s,
        )
        via_builder = build_market_overview(
            conn, owner, clock, now, stale_threshold,
            market_rules=settings.business.market_rules,
            all_market_interval_s=intervals.all_market_interval_s,
        )

    assert via_builder.data_status != DataStatus.PENDING
    assert (
        response.json()
        == via_service.model_dump(mode="json")
        == via_builder.model_dump(mode="json")
    )
    return via_builder


def assert_unavailable(result: MarketOverview, expected_codes: list[str]) -> None:
    assert result.data_status == DataStatus.UNAVAILABLE
    assert result.data_as_of is None
    assert result.basis is None
    assert result.breadth is None
    assert result.turnover_total is None
    assert [card.security_code for card in result.indices] == expected_codes
    for card in result.indices:
        assert card.price is card.change_pct is card.amount is card.t is None


def test_market_overview_index_null_fields_emit_one_gap_per_code(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        batch = uuid4()
        seed_security(conn, INCOMPLETE_INDEX)
        seed_security(conn, COMPLETE_INDEX)
        seed_quote(conn, licence, INCOMPLETE_INDEX, batch, complete=False)
        seed_quote(conn, licence, COMPLETE_INDEX, batch)

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    assert result.data_status == DataStatus.PARTIAL
    incomplete, complete = result.indices
    assert incomplete.security_code == INCOMPLETE_INDEX
    assert incomplete.price is incomplete.change_pct is incomplete.amount is None
    assert incomplete.t == NOW  # Proves that the persisted row participated in the batch.
    assert complete.security_code == COMPLETE_INDEX
    assert complete.price is not None and complete.change_pct is not None
    assert complete.amount is None
    assert complete.t == NOW
    assert [gap for gap in result.gaps if gap.key.startswith("market.indices.")] == [
        Gap(
            key=f"market.indices.{INCOMPLETE_INDEX}",
            reason=GapReason.NO_SOURCE,
            message="指数行情缺失。",
        ),
        Gap(
            key=f"market.indices.{COMPLETE_INDEX}",
            reason=GapReason.NO_SOURCE,
            message="指数成交额原包字段缺失或异常。",
        ),
    ]


@pytest.mark.parametrize("session", [MarketSession.MORNING, MarketSession.CLOSED])
def test_missing_index_receipt_never_uses_ordinary_amount(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, session: MarketSession,
) -> None:
    # 会让它失败的错误实现：把普通日线或盘中报价的正金额当作已核指数原包。
    sh, sz = "999991.SH", "999994.SZ"
    monkeypatch.setattr(
        "app.aggregates.market_overview.VERIFIED_INDEX_AMOUNT_CNY_CODES", frozenset({sh}),
    )
    clock = MarketClock(trade_date=NOW.date(), session=session)
    closed = session == MarketSession.CLOSED
    now = NOW.replace(hour=10) if closed else NOW
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        batch = uuid4()
        for code in (sh, sz):
            seed_security(conn, code)
            if closed:
                conn.execute(insert(daily_bars).values(
                    code=code, trade_date=now.date(), adj_type="none", source="mairui",
                    source_licence_id=licence, fetched_at=now, pre_close=100, close=101,
                    amount=100, volume=1, is_suspended=False,
                ))
            elif code == sz:
                # Ordinary payloads can restore a missing change, never the amount.
                conn.execute(insert(quotes_snapshot).values(
                    code=code, ts=now, fetched_at=now, source="mairui", source_licence_id=licence,
                    batch_id=batch, price=101, payload={"pct_change": "1", "amount": "100"},
                ))
            else:
                seed_quote(conn, licence, code, batch)
    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path, now=now, clock=clock)
    assert {card.security_code for card in result.indices} == {sh, sz}
    for card in result.indices:
        assert card.price is not None and card.change_pct is not None and card.t is not None
        assert card.amount is None
        assert [gap for gap in result.gaps if gap.key == f"market.indices.{card.security_code}"] == [
            Gap(key=f"market.indices.{card.security_code}", reason=GapReason.NO_SOURCE,
                message="指数成交额原包字段缺失或异常。"),
        ]


@pytest.mark.parametrize("with_card", [True, False], ids=["with-card", "empty-card-list"])
def test_market_overview_no_eligible_batch_emits_market_gap(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, with_card: bool
) -> None:
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        seed_security(conn, STOCK, kind="stock")
        if with_card:
            seed_security(conn, COMPLETE_INDEX)
            seed_quote(
                conn, licence, COMPLETE_INDEX, uuid4(), fetched_at=NOW + dt.timedelta(seconds=1)
            )

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    assert [(gap.key, gap.reason) for gap in result.gaps].count(
        ("market", GapReason.NO_SOURCE)
    ) == 1
    assert_unavailable(result, [COMPLETE_INDEX] if with_card else [])


def test_m1206_mo01_legacy_batch_visibility_on_pg(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    old, middle, latest = (NOW - dt.timedelta(minutes=n) for n in (3, 2, 1))
    competing = NOW - dt.timedelta(seconds=30)
    future = NOW + dt.timedelta(minutes=1)
    visible_batch, future_batch = uuid4(), uuid4()

    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        _, other_licence = seed_owner(conn)
        seed_security(conn, COMPLETE_INDEX)
        seed_security(conn, STOCK, kind="stock")
        # Fictional quotes in the per-test PostgreSQL database.
        conn.execute(insert(quotes_snapshot), [
            dict(code=code, source="mairui", source_licence_id=grant, batch_id=batch,
                 ts=stamp, fetched_at=fetched, revision=revision, price=price,
                 pct_change=change, amount=price * 100, volume=100, is_suspended=False)
            for code, grant, batch, stamp, fetched, revision, price, change in (
                (COMPLETE_INDEX, licence, visible_batch, old, old, 0, 9, -1),
                (STOCK, licence, visible_batch, middle, middle, 0, 20, 2),
                (COMPLETE_INDEX, licence, visible_batch, latest, latest, 0, 11, 1),
                (COMPLETE_INDEX, other_licence, visible_batch, latest, NOW, 0, 97, -3),
                (COMPLETE_INDEX, licence, future_batch, competing, competing, 0, 98, -2),
                (COMPLETE_INDEX, licence, future_batch, competing, future, 1, 99, -1),
            )
        ])

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    card, = result.indices
    assert (card.security_code, card.price, card.t) == (COMPLETE_INDEX, "11.0000", latest)
    assert result.data_as_of == middle
    assert result.basis is not None
    assert (result.basis.mode, result.basis.source, result.basis.snapshot_id) == (
        "intraday", "mairui", None,
    )
    assert (result.basis.eligible, result.basis.observed) == (1, 1)
    assert result.breadth is not None
    assert (result.breadth.up, result.breadth.down) == (1, 0)
    assert result.turnover_total == "2000.0000"
    assert read_three_entries(pg_engine, owner, monkeypatch, tmp_path) == result

    # The competing batch, including its higher revision, becomes visible at the cutoff.
    later = read_three_entries(pg_engine, owner, monkeypatch, tmp_path, now=future)
    later_card, = later.indices
    assert (later_card.price, later_card.t, later.data_as_of) == ("99.0000", competing, competing)


def test_m1206_mo01_future_peer_outside_market_scope_blocks_legacy_batch_on_pg(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    older_batch, competing_batch = uuid4(), uuid4()
    older = NOW - dt.timedelta(minutes=2)
    newer = NOW - dt.timedelta(minutes=1)
    future = NOW + dt.timedelta(minutes=1)
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        seed_security(conn, COMPLETE_INDEX)
        seed_security(conn, INCOMPLETE_INDEX, kind="etf")
        # Fictional quotes in the per-test PostgreSQL database. The ETF is a peer
        # in the same batch but is outside the overview's index and breadth pools.
        conn.execute(insert(quotes_snapshot), [
            dict(code=code, source="mairui", source_licence_id=licence, batch_id=batch,
                 ts=stamp, fetched_at=fetched, price=price)
            for code, batch, stamp, fetched, price in (
                (COMPLETE_INDEX, older_batch, older, older, 11),
                (COMPLETE_INDEX, competing_batch, newer, newer, 98),
                (INCOMPLETE_INDEX, competing_batch, newer, future, 99),
            )
        ])

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    card, = result.indices
    assert (card.security_code, card.price, result.data_as_of) == (
        COMPLETE_INDEX, "11.0000", older,
    )


def test_m1206_mo01_skips_consecutive_legacy_batches_with_future_rows_on_pg(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    oldest_batch, middle_batch, newest_batch = uuid4(), uuid4(), uuid4()
    oldest, middle, newest = (NOW - dt.timedelta(minutes=n) for n in (3, 2, 1))
    future_fetch = NOW + dt.timedelta(seconds=1)
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        seed_security(conn, COMPLETE_INDEX)
        seed_quote(
            conn, licence, COMPLETE_INDEX, oldest_batch, ts=oldest, fetched_at=oldest, price=11,
        )
        for batch, stamp, price in ((middle_batch, middle, 97), (newest_batch, newest, 98)):
            seed_quote(
                conn, licence, COMPLETE_INDEX, batch, ts=stamp, fetched_at=stamp, price=price
            )
            seed_quote(
                conn, licence, COMPLETE_INDEX, batch,
                ts=stamp - dt.timedelta(seconds=1), fetched_at=future_fetch,
            )

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    card, = result.indices
    assert (card.security_code, card.price) == (COMPLETE_INDEX, "11.0000")
    assert result.data_as_of == oldest

    with pg_engine.begin() as conn:
        seed_quote(
            conn, licence, COMPLETE_INDEX, oldest_batch,
            ts=oldest - dt.timedelta(seconds=1), fetched_at=future_fetch,
        )

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    assert_unavailable(result, [COMPLETE_INDEX])
    assert ("market", GapReason.NO_SOURCE) in [(gap.key, gap.reason) for gap in result.gaps]


def test_m1206_mo01_rt03_legacy_batches_switch_at_peer_fetch_cutoff_on_pg(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    oldest = NOW - dt.timedelta(seconds=20)
    middle = NOW - dt.timedelta(seconds=5)
    newest = NOW - dt.timedelta(seconds=3)
    middle_cutoff = NOW + dt.timedelta(seconds=1)
    newest_cutoff = NOW + dt.timedelta(seconds=2)
    oldest_batch, middle_batch, newest_batch = uuid4(), uuid4(), uuid4()
    outside = "999994.SH"

    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        _, other_licence = seed_owner(conn)
        seed_security(conn, COMPLETE_INDEX)
        seed_security(conn, INCOMPLETE_INDEX)
        seed_security(conn, outside, kind="etf")
        for batch, stamp, price in (
            (oldest_batch, oldest, 11), (middle_batch, middle, 12), (newest_batch, newest, 13),
        ):
            seed_quote(
                conn, licence, COMPLETE_INDEX, batch, ts=stamp, fetched_at=stamp, price=price,
            )
        seed_quote(
            conn, licence, outside, middle_batch, ts=middle, fetched_at=middle_cutoff,
        )
        seed_quote(
            conn, licence, INCOMPLETE_INDEX, newest_batch,
            ts=newest + dt.timedelta(seconds=1), fetched_at=newest_cutoff,
        )
        # A future row with the same code and batch under another licence cannot veto the batch.
        seed_quote(
            conn, other_licence, COMPLETE_INDEX, middle_batch,
            ts=middle, fetched_at=newest_cutoff, price=99,
        )

    for cutoff, price, stamp in ((NOW, "11.0000", oldest), (middle_cutoff, "12.0000", middle)):
        result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path, now=cutoff)
        cards = {card.security_code: card for card in result.indices}
        assert (cards[COMPLETE_INDEX].price, cards[COMPLETE_INDEX].t, result.data_as_of) == (
            price, stamp, stamp,
        )
        assert cards[INCOMPLETE_INDEX].price is cards[INCOMPLETE_INDEX].t is None


def test_m1206_mo01_future_ts_blocks_legacy_batch_only_for_same_licence_on_pg(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A future peer can invalidate a legacy batch only within the same licence."""
    old_batch, new_batch = uuid4(), uuid4()
    older = NOW - dt.timedelta(minutes=2)
    newer = NOW - dt.timedelta(minutes=1)
    future_ts = NOW + dt.timedelta(seconds=1)
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        _, other_licence = seed_owner(conn)
        seed_security(conn, COMPLETE_INDEX)
        seed_security(conn, INCOMPLETE_INDEX, kind="etf")
        seed_quote(conn, licence, COMPLETE_INDEX, old_batch, ts=older, fetched_at=older, price=11)
        seed_quote(conn, licence, COMPLETE_INDEX, new_batch, ts=newer, fetched_at=newer, price=98)
        seed_quote(conn, other_licence, INCOMPLETE_INDEX, new_batch, ts=future_ts, fetched_at=NOW)

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    card, = result.indices
    assert (card.security_code, card.price, result.data_as_of) == (COMPLETE_INDEX, "98.0000", newer)

    with pg_engine.begin() as conn:
        seed_quote(conn, licence, INCOMPLETE_INDEX, new_batch, ts=future_ts, fetched_at=NOW)

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    card, = result.indices
    assert (card.security_code, card.price, result.data_as_of) == (COMPLETE_INDEX, "11.0000", older)


def test_market_overview_licence_unavailable_prefers_data_licence_gap(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn, expires_on=CLOCK.trade_date - dt.timedelta(days=1))
        seed_security(conn, COMPLETE_INDEX)
        seed_quote(conn, licence, COMPLETE_INDEX, uuid4())

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    assert_unavailable(result, [COMPLETE_INDEX])
    assert any(gap.reason == GapReason.DATA_LICENCE_UNAVAILABLE for gap in result.gaps)
    assert ("market", GapReason.NO_SOURCE) not in [(gap.key, gap.reason) for gap in result.gaps]


def test_market_overview_dedupes_key_reason_and_preserves_distinct_reasons(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pg_engine.begin() as conn:
        owner, _licence = seed_owner(conn)
        seed_security(conn, COMPLETE_INDEX)

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    pairs = [(gap.key, gap.reason) for gap in result.gaps]
    assert pairs.count(("market.turnover_total", GapReason.NO_SOURCE)) == 1
    assert len(pairs) == len(set(pairs))

    key = "market.indices"
    first = Gap(key=key, reason=GapReason.NO_SOURCE, message="指数行情缺失。")
    duplicate = Gap(key=key, reason=GapReason.NO_SOURCE, message="重复的来源提示。")
    different = Gap(
        key=key, reason=GapReason.DATA_LICENCE_UNAVAILABLE, message="本人数据证书不可用。"
    )
    assert _dedupe_gaps([first, duplicate, different]) == [first, different]

def test_full_market_receipt_and_observation_stay_separate_from_close(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sh_a, sh_b, sh_c, invalid_a, invalid_b = (
        "999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH",
    )
    bj, bj_no_amount, bj_bad_unit, bj_no_volume, bj_suspended = (
        "920991.BJ", "920992.BJ", "920993.BJ", "920994.BJ", "920995.BJ",
    )
    observation_at = dt.datetime(2026, 11, 16, 7, 5, tzinfo=dt.UTC)
    close_at = observation_at.replace(hour=10, minute=0)
    close_clock = MarketClock(trade_date=observation_at.date(), session=MarketSession.CLOSED)
    full_id = uuid4()
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        _, other_licence = seed_owner(conn)
        for code in (
            sh_a, sh_b, sh_c, invalid_a, invalid_b,
            bj, bj_no_amount, bj_bad_unit, bj_no_volume, bj_suspended,
        ):
            seed_security(conn, code, "stock")

        def receipt(
            batch: UUID, grant: UUID, stamp: dt.datetime, finished: dt.datetime | None,
            *, requester: str = "market.close", http_status: int = 200,
        ) -> None:
            conn.execute(insert(ingest_request_log).values(
                id=batch, licence_id=grant, requester=requester, requested_at=stamp,
                priority="P0", status="done" if finished is not None else "queued",
                finished_at=finished, endpoint_key="mairui.ssjy_all",
                http_status=http_status if finished is not None else None,
            ))

        rows = [
            (sh_a, 10, 2, 700, 7000, 100),
            (sh_b, 10, -1, 100, 1000, 100),
            (sh_c, 10, None, 100, 1000, 100),
            (invalid_a, None, 1, 100, 1000, 1),
            (invalid_b, 0, 1, 100, 1000, 1),
            (bj, 10, 1, 100, 1000, 1),
            (bj_no_amount, 10, 1, 100, None, 1),
            (bj_bad_unit, 10, 1, None, 1000, None),
            (bj_no_volume, 10, 1, 0, 1000, 1),
            (bj_suspended, None, None, None, None, 1),
        ]
        receipt(full_id, licence, observation_at, observation_at + dt.timedelta(seconds=30))
        for code, price, change, volume, amount, unit in rows:
            payload = {"endpoint": "mairui.ssjy_all", "pc": "0"}
            if unit is not None:
                payload["shares_per_unit"] = str(unit)
            if code == sh_a:
                payload.update(
                    dm=code, t="2026-11-16T15:05:00+08:00", p="10", h="11",
                    l="9", o="10", pc="2", yc="9.8", v="7", cje="7000",
                )
            conn.execute(insert(quotes_snapshot).values(
                code=code, ts=observation_at, fetched_at=observation_at, batch_id=full_id, price=price,
                pct_change=change, volume=volume, amount=amount, source="mairui",
                is_suspended=True if code == bj_suspended else None,
                source_licence_id=licence,
                payload=payload,
            ))
        # Unreceipted batches retain the old path and are visible only as a whole.
        personal_batch, future_peer_batch = uuid4(), uuid4()
        for code, batch, stamp in (
            (sh_a, personal_batch, observation_at - dt.timedelta(minutes=1)),
            (sh_a, future_peer_batch, observation_at - dt.timedelta(seconds=20)),
            (sh_b, future_peer_batch, observation_at + dt.timedelta(seconds=1)),
        ):
            conn.execute(insert(quotes_snapshot).values(
                code=code, ts=stamp, fetched_at=stamp, source="mairui", source_licence_id=licence,
                batch_id=batch, price=11, pct_change=0, is_suspended=False, volume=100, amount=1100,
            ))
        # A newer personal row, queued receipt, future receipt and the other user's
        # completed batch must each leave the completed full-market width intact.
        later = observation_at + dt.timedelta(minutes=1)
        conn.execute(insert(quotes_snapshot).values(
            code=sh_a, ts=later, fetched_at=later, source="mairui", source_licence_id=licence,
            batch_id=uuid4(), price=11, pct_change=0, is_suspended=False, volume=100, amount=1100,
        ))
        receipt(uuid4(), licence, later, later)  # A completed receipt without quote rows.
        for offset, grant, finish, requester, status in (
            (2, licence, None, "market.close", 200),
            (3, licence, close_at + dt.timedelta(minutes=1), "market.close", 200),
            (4, other_licence, observation_at + dt.timedelta(minutes=4), "market.close", 200),
            (4, licence, observation_at + dt.timedelta(minutes=4), "market.close", 429),
            (5, licence, observation_at + dt.timedelta(minutes=5), "synthetic", 200),
        ):
            batch, stamp = uuid4(), observation_at + dt.timedelta(minutes=offset)
            receipt(batch, grant, stamp, finish, requester=requester, http_status=status)
            conn.execute(insert(quotes_snapshot).values(
                code=sh_a, ts=stamp, fetched_at=stamp, source="mairui", source_licence_id=grant,
                batch_id=batch, price=11, pct_change=0, volume=100, amount=1100,
                payload={"endpoint": "mairui.ssjy_all", "shares_per_unit": "1"},
            ))

    with pg_engine.execution_options(postgresql_readonly=True).connect() as conn:
        before_receipt = build_market_overview(conn, owner, close_clock, observation_at, 30)
        pending_close = build_market_overview(conn, owner, close_clock, close_at, 30)
    live = read_three_entries(
        pg_engine, owner, monkeypatch, tmp_path,
        now=observation_at + dt.timedelta(minutes=5), clock=close_clock,
    )
    assert before_receipt.intraday_observation is None
    assert before_receipt.basis is not None and before_receipt.basis.observed == 1
    assert before_receipt.data_as_of == observation_at - dt.timedelta(minutes=1)
    assert live.basis is not None and live.basis.mode == "intraday"
    assert live.basis.scope == "沪深股票口径" and live.data_as_of == observation_at
    assert (live.basis.eligible, live.basis.observed, live.basis.missing) == (5, 3, 2)
    assert (live.basis.trading, live.basis.suspended) == (3, None)
    assert live.breadth is not None
    assert (live.breadth.up, live.breadth.down, live.breadth.flat) == (1, 1, 0)
    assert live.breadth.missing_change == 1
    assert pending_close.intraday_observation == live.intraday_observation

    with pg_engine.begin() as conn:
        for code, close, suspended in ((sh_a, 9, False), (sh_b, None, True)):
            conn.execute(insert(daily_bars).values(
                code=code, trade_date=observation_at.date(), adj_type="none", source="mairui",
                source_licence_id=licence, fetched_at=close_at - dt.timedelta(minutes=1),
                close=close, pre_close=10, volume=100 if close else 0,
                amount=900 if close else 0, is_suspended=suspended,
            ))

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path, now=close_at, clock=close_clock)
    assert result.basis is not None and result.basis.mode == "close"
    assert (result.basis.eligible, result.basis.observed, result.basis.suspended) == (5, 1, 1)
    assert result.basis.missing == 3
    assert result.data_as_of == observation_at.replace(minute=0)
    assert result.breadth is not None and (result.breadth.up, result.breadth.down) == (0, 1)
    observation = result.intraday_observation
    assert observation is not None and observation == live.intraday_observation
    assert observation.scope == "沪深京股票口径" and observation.eligible == 10
    assert (observation.data_as_of, observation.observed, observation.trading) == (
        observation_at, 8, 4,
    )
    assert observation.suspended is None and observation.breadth is not None
    assert (observation.breadth.up, observation.breadth.down, observation.breadth.flat) == (2, 1, 0)
    assert observation.breadth.missing_change == 1
    assert observation.breadth.limit_up is observation.breadth.limit_down is None



def test_daily_report_freezes_only_owned_after_close_quotes(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy import select

    from app.api.v1.daily_reports import detail
    from app.db.tables.market import trading_calendar
    from app.db.tables.reviews import data_snapshots
    from app.reports.service import latest
    from app.workers import daily, jobs

    date = NOW.date()
    close = NOW.replace(hour=7)
    request = close + dt.timedelta(hours=1)
    finish = request + dt.timedelta(seconds=2)
    cutoff = close + dt.timedelta(hours=2, minutes=30)
    tick = dt.timedelta(microseconds=1)
    codes = ("999991.SH", "999992.SZ", "999993.SH", "999994.BJ")
    with pg_engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=date, is_open=True))
        owner, licence = seed_owner(conn)
        peer, _ = seed_owner(conn)
        conn.execute(users.update().values(created_at=NOW, reviewed_at=NOW))
        conn.execute(user_data_licences.update().values(created_at=NOW, status_changed_at=NOW))
        for code in codes:
            seed_security(conn, code, "stock")
        conn.execute(securities.update().values(updated_at=NOW, master_as_of=NOW, list_date=date))
        batch = uuid4()
        conn.execute(insert(ingest_request_log).values(
            id=batch, licence_id=licence, requester="market.close", requested_at=request,
            priority="P0", endpoint_key="mairui.ssjy_all", status="done",
            finished_at=finish, http_status=200,
        ))
        for code, stamp in zip(codes, (close, close + tick, close - tick, close), strict=True):
            conn.execute(insert(quotes_snapshot).values(
                code=code, ts=stamp, fetched_at=request, batch_id=batch, price=12,
                source="mairui", source_licence_id=licence,
                payload={"endpoint": "mairui.ssjy_all", "t": stamp.isoformat(), "dm": code, "p": "12"},
            ))

    monkeypatch.setattr(jobs, "_engine", lambda _: pg_engine)

    def run(when: dt.datetime, user: UUID = owner):
        monkeypatch.setattr(daily, "_phase_now", lambda: when)
        assert daily.report_task(SimpleNamespace(), str(date), str(user)) == 1
        from app.reports.models import DailyReport

        result = detail(date, SimpleNamespace(user_id=user), pg_engine)
        return DailyReport.model_validate(result).model_dump(mode="json")

    assert not run(finish - tick)["market"]["summary"]
    with pg_engine.connect() as conn:
        original = latest(conn, owner, date)
    body = run(finish)
    market = body["market"]
    assert market["summary"]
    assert market["regime"] is market["breadth"] is None
    assert market["data_status"] == "partial" and body["stocks"] == []
    assert dt.datetime.fromisoformat(str(market["data_as_of"])) == close
    assert dt.datetime.fromisoformat(str(body["data_as_of"])) == close
    basis = market["basis"]
    assert (basis["eligible"], basis["observed"], basis["missing"]) == (3, 2, 1)
    assert basis["trading"] is basis["suspended"] is None
    ref = market["summary"][0]["evidence_ids"][0]
    assert any(e["id"] == ref and e["value"] == 2 for e in body["evidence"])
    assert "盘后报价" in market["summary"][0]["text"]
    assert str(licence) not in str(body) and str(batch) not in str(body)
    assert run(cutoff) == body
    assert not run(cutoff, peer)["market"]["summary"]
    with pg_engine.connect() as conn:
        from app.reports.market_close import freeze
        from app.reports.service import build

        assert freeze(conn, owner, date, close - tick) is None
        for status in ("missing_from_list", "delisting_period", "delisted"):
            with conn.begin_nested() as nested:
                conn.execute(securities.update().where(securities.c.code == codes[1]).values(
                    listing_status=status,
                ))
                build(conn, owner, date, cutoff)
                updated = latest(conn, owner, date).body["market"]
                missing = status == "missing_from_list"
                assert updated["basis"]["eligible"] == (None if missing else 2)
                assert updated["basis"]["observed"] == (None if missing else 1)
                assert ("market.basis" in {g["key"] for g in updated["gaps"]}) == missing
                nested.rollback()

        # PG excludes overlapping history intervals. Exercise the reader's
        # defence on a conflicting result without disabling that constraint.
        from app.reports.market_close import _pool

        with conn.begin_nested() as nested:
            from app.db.tables.market import security_listing_status_history

            conn.execute(insert(security_listing_status_history).values(
                code=codes[0], listing_status="missing_from_list", valid_from=date,
                reason="missing_from_list", recorded_at=NOW,
            ))
            members, complete = _pool(conn, date, cutoff)
            assert not complete and codes[0] not in members and codes[1] in members
            nested.rollback()

        def overlap(statement):
            rows = conn.execute(statement).all()
            row = next(row for row in rows if row.code == codes[0])
            return [*rows, SimpleNamespace(**{**row._mapping, "status": "delisted"})]

        members, complete = _pool(SimpleNamespace(execute=overlap), date, cutoff)
        assert not complete and codes[0] not in members and codes[1] in members
        for invalid in ({"dm": "999995.SH"}, {"p": "10"}, {"t": "broken"}, {"t": NOW.isoformat()}):
            with conn.begin_nested() as nested:
                conn.execute(quotes_snapshot.update().values(
                    payload={"endpoint": "mairui.ssjy_all", **invalid},
                ))
                assert freeze(conn, owner, date, cutoff) is None
                nested.rollback()
        with conn.begin_nested() as nested:
            conn.execute(quotes_snapshot.update().values(payload={"endpoint": "mairui.ssjy_all"}))
            result = freeze(conn, owner, date, cutoff)
            assert result is not None and result.basis.observed == 2
            nested.rollback()
        with conn.begin_nested() as nested:
            # No quote is usable on a disjoint or unlicensed batch.
            conn.execute(ingest_request_log.update().values(id=uuid4()))
            assert freeze(conn, owner, date, cutoff) is None
            nested.rollback()
        with conn.begin_nested() as nested:
            conn.execute(insert(quotes_snapshot).values(
                code=codes[1], ts=close + 2 * tick, fetched_at=request, batch_id=batch,
                price=13, source="mairui", source_licence_id=licence,
                payload={"endpoint": "mairui.ssjy_all"},
            ))
            result = freeze(conn, owner, date, cutoff)
            assert result is not None and result.basis.observed == 1
            nested.rollback()
        with monkeypatch.context() as collision:
            collision.setattr("app.reports.market_close.manifest_hash", lambda _: "invalid")
            collision.setattr("app.reports.market_close.uuid.uuid5", lambda *_: UUID(str(basis["snapshot_id"])))
            with pytest.raises(ValueError, match="report_market_snapshot_conflict"):
                freeze(conn, owner, date, cutoff)
        for changes in (
            {"requester": "market.intraday"},
            {"http_status": 403},
            {"status": "queued"},
            {"finished_at": cutoff + tick},
            {"finished_at": request - tick},
        ):
            with conn.begin_nested() as nested:
                conn.execute(ingest_request_log.update().values(**changes))
                assert freeze(conn, owner, date, cutoff + tick) is None
                nested.rollback()
        with conn.begin_nested() as nested:
            conn.execute(securities.update().where(securities.c.code == codes[1]).values(
                updated_at=cutoff + tick,
            ))
            build(conn, owner, date, cutoff + tick)
            incomplete = latest(conn, owner, date).body
            assert incomplete["market"]["basis"]["eligible"] is None
            assert incomplete["market"]["basis"]["missing"] is None
            assert any(g["key"] == "market.basis" for g in incomplete["market"]["gaps"])
            assert any(e["id"] == ref and e["value"] == 1 for e in incomplete["evidence"])
            nested.rollback()
        with conn.begin_nested() as nested:
            conn.execute(securities.update().where(securities.c.code == codes[0]).values(
                list_date=date + dt.timedelta(days=1),
            ))
            conn.execute(securities.update().where(securities.c.code == codes[1]).values(
                listing_status=None,
            ))
            assert freeze(conn, owner, date, cutoff) is None
            nested.rollback()
    with pg_engine.begin() as conn:
        from app.reports.service import daily_reports

        assert conn.execute(select(daily_reports).where(daily_reports.c.id == original.id)).one() == original
        assert latest(conn, owner, date).revision == original.revision + 1
        record = conn.execute(select(data_snapshots).where(
            data_snapshots.c.id == UUID(str(basis["snapshot_id"])),
        )).one()
        assert record.user_id == owner and record.licence_id == licence and record.purpose == "report"
        assert record.items["batch_id"] == str(batch) and "instruments" not in record.items
        conn.execute(user_data_licences.update().where(user_data_licences.c.id == licence).values(
            paused_until=cutoff + dt.timedelta(days=1),
        ))
    assert not run(cutoff)["market"]["summary"]


def test_report_and_market_share_one_verified_direction_sample(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from sqlalchemy import select

    from app.api.v1.daily_reports import detail
    from app.db.tables.market import trading_calendar
    from app.db.tables.reviews import data_snapshots
    from app.reports.models import DailyReport
    from app.reports.service import daily_reports, latest
    from app.workers import daily, jobs

    day = NOW.date()
    quote_at = NOW.replace(hour=7)
    request = quote_at + dt.timedelta(minutes=5)
    finish = request + dt.timedelta(seconds=1)
    cutoff = NOW.replace(hour=9, minute=30)
    clock = MarketClock(trade_date=day, session=MarketSession.CLOSED)
    batch = uuid4()
    with pg_engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=day, is_open=True))
        owner, licence = seed_owner(conn)
        peer, _ = seed_owner(conn)
        conn.execute(users.update().values(created_at=NOW, reviewed_at=NOW))
        conn.execute(user_data_licences.update().values(created_at=NOW, status_changed_at=NOW))
        conn.execute(insert(ingest_request_log).values(
            id=batch, licence_id=licence, requester="market.close", requested_at=request,
            priority="P0", endpoint_key="mairui.ssjy_all", status="done",
            finished_at=finish, http_status=200,
        ))
        for code, change, volume in (
            ("999991.SH", 1, 100), ("999992.SZ", -1, 100), ("999993.SH", 0, 100),
            ("999994.SZ", 0, 0), ("999995.SH", None, 100), ("920991.BJ", 1, 100),
        ):
            seed_security(conn, code, "stock")
            conn.execute(insert(quotes_snapshot).values(
                code=code, ts=quote_at, fetched_at=request, batch_id=batch, price=10,
                pct_change=change, volume=volume, amount=volume * 10,
                source="mairui", source_licence_id=licence,
                payload={"endpoint": "mairui.ssjy_all", "shares_per_unit": "1"},
            ))
        seed_security(conn, "999996.SZ", "stock")
        conn.execute(securities.update().values(updated_at=NOW, master_as_of=NOW, list_date=day))

    with monkeypatch.context() as patch:
        live = read_three_entries(pg_engine, owner, patch, tmp_path, now=finish, clock=clock)
    assert (live.basis.eligible, live.basis.observed, live.basis.trading) == (6, 5, 4)
    assert live.breadth is not None
    assert (live.breadth.up, live.breadth.flat, live.breadth.down) == (1, 1, 1)
    assert live.breadth.missing_change == 1
    assert live.intraday_observation.trading == 5  # Includes the separately scoped BJ row.
    monkeypatch.setattr(jobs, "_engine", lambda _: pg_engine)

    def generate(user: UUID, when: dt.datetime) -> DailyReport:
        monkeypatch.setattr(daily, "_phase_now", lambda: when)
        assert daily.report_task(SimpleNamespace(), str(day), str(user)) == 1
        return DailyReport.model_validate(detail(day, SimpleNamespace(user_id=user), pg_engine))

    assert not generate(peer, cutoff).market.summary
    assert not generate(owner, finish - dt.timedelta(microseconds=1)).market.summary
    with pg_engine.connect() as conn:
        original = latest(conn, owner, day)
    report = generate(owner, cutoff)
    market = report.market
    assert market.breadth is market.regime is None and report.stocks == []
    assert (market.basis.observed, market.basis.trading, market.basis.missing) == (5, 3, 1)
    note = market.summary[1]
    assert "盘后观察（沪深）：可证成交样本 3 只，上涨 1 只、平盘 1 只、下跌 1 只" in note.text
    assert "2 只已核价股票缺少成交方向佐证" in note.text
    evidence, = [item for item in report.evidence if item.id in note.evidence_ids]
    assert (evidence.value, evidence.endpoint, evidence.data_as_of, evidence.fetched_at) == (
        3, "mairui.ssjy_all", quote_at, request,
    )
    assert generate(owner, cutoff) == report
    with pg_engine.begin() as conn:
        priced_archive = latest(conn, owner, day)
        snap = conn.execute(
            select(data_snapshots).where(data_snapshots.c.id == market.basis.snapshot_id)
        ).one()
        assert snap.items["batch_id"] == str(batch) and snap.licence_id == licence
        sample = snap.items["eligibility_evidence"][0]
        assert sample["trade_sample"] == {
            "verified": 3, "up": 1, "flat": 1, "down": 1, "quoted_without_direction": 2,
        }
        # Same row, price, timestamp and direction. The new amount is still
        # a different input to the trade proof and must have a distinct identity.
        selected = quotes_snapshot.update().where(quotes_snapshot.c.code == "999991.SH")
        conn.execute(selected.values(amount=1100))
    amended = generate(owner, cutoff).market
    assert amended.summary == market.summary
    assert amended.basis.snapshot_id != market.basis.snapshot_id
    with pg_engine.begin() as conn:
        conn.execute(selected.values(volume=0))
    changed = generate(owner, cutoff).market
    assert changed.basis.snapshot_id != market.basis.snapshot_id
    assert changed.basis.trading == 2
    assert "上涨 0 只、平盘 1 只、下跌 1 只" in changed.summary[1].text
    with pg_engine.begin() as conn:
        for archived in (original, priced_archive):
            assert conn.execute(
                select(daily_reports).where(daily_reports.c.id == archived.id)
            ).one() == archived
        conn.execute(quotes_snapshot.update().values(amount=None))
    sparse = generate(owner, cutoff).market
    assert sparse.breadth is None and sparse.basis.trading is None
    assert "均缺少可核实的成交方向" in sparse.summary[1].text
    assert "盘后观察" not in sparse.summary[1].text


def test_registered_day_reference_requires_current_public_raw_stock_evidence(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.main import create_app

    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    app = create_app(Settings(app_env="test", database_url=None, redis_url=None, _env_file=None))
    app.dependency_overrides[deps.get_engine] = lambda: pg_engine.execution_options(
        postgresql_readonly=True
    )
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=uuid4())
    stamp = dt.datetime(2002, 1, 4, 9, tzinfo=dt.UTC)
    day = dt.date(2002, 1, 3)
    base = {
        "code": STOCK, "trade_date": day, "adj_type": "none", "source": "tdx_local",
        "fetched_at": stamp, "open": "5.0501", "high": "5.1502",
        "low": "4.9503", "close": "5.1204",
    }
    with pg_engine.begin() as conn:
        seed_security(conn, STOCK, "stock")
        conn.execute(insert(daily_bars).values(**base))
    with TestClient(app) as client:
        path = "/api/v1/market/local-daily-reference"
        params = {"code": STOCK, "day": day.isoformat()}
        response = client.get(path, params=params)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        ref = response.json()["reference"]
        assert (ref["open"], ref["high"], ref["low"], ref["close"]) == (
            "5.0501",
            "5.1502",
            "4.9503",
            "5.1204",
        )
        assert ref["source"] == "tdx_local"
        assert ref["adj_type"] == "none"
        assert dt.datetime.fromisoformat(ref["first_registered_at"]) == stamp
        for change in ({"day": "2002-01-02"}, {"code": "999994.SZ"}):
            assert client.get(path, params=params | change).json()["reference"] is None
        assert client.get(path, params=params | {"code": "999993.BJ"}).status_code == 200
        for query in (
            params | {"as_of": "2002-01-03"},
            [*params.items(), ("code", STOCK)],
        ):
            assert client.get(path, params=query).status_code == 400
        for change in (
            {"source_licence_id": uuid4()},
            {"source": "mairui"},
            {"adj_type": "hfq"},
            {"fetched_at": dt.datetime(2099, 1, 1, tzinfo=dt.UTC)},
            {"open": None},
            {"low": "5.1000"},
            {"open": "0"},
        ):
            with pg_engine.begin() as conn:
                conn.execute(
                    daily_bars.update().values(**(base | {"source_licence_id": None} | change))
                )
            assert client.get(path, params=params).json() == {
                "code": STOCK,
                "trade_date": day.isoformat(),
                "reference": None,
            }


def test_market_overview_reports_bulk_stall_using_received_batch_not_stock_clock(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    afternoon = dt.datetime(2026, 11, 16, 5, tzinfo=dt.UTC)
    received = afternoon + dt.timedelta(minutes=3)
    morning = afternoon - dt.timedelta(hours=3)
    bad = received + dt.timedelta(seconds=130)
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        _, foreign = seed_owner(conn)
        seed_security(conn, STOCK, "stock")
        close_received = afternoon.replace(hour=9, minute=10)
        for code, grant, stamp, volume, amount in (
            (STOCK, licence, close_received, 100, 1000),
            ("999994.BJ", licence, close_received, None, None),
            ("999995.BJ", licence, close_received, 100, 1000),
            ("999996.BJ", licence, morning, 100, 1000),
            ("999997.BJ", foreign, close_received, 100, 1000),
        ):
            if code != STOCK:
                seed_security(conn, code, "stock")
            conn.execute(insert(daily_bars).values(
                code=code, trade_date=afternoon.date(), fetched_at=stamp,
                source="mairui", source_licence_id=grant, adj_type="none", is_suspended=False,
                open=10, high=11, low=9, close=10, pre_close=9, volume=volume, amount=amount,
            ))

        def batch(grant: UUID, stamp: dt.datetime, finished: bool = True) -> None:
            identifier = uuid4()
            conn.execute(insert(ingest_request_log).values(
                id=identifier, licence_id=grant, requester="market.intraday",
                dataset="quotes_snapshot", requested_at=stamp - dt.timedelta(seconds=1),
                priority="P0", status="done" if finished else "queued",
                finished_at=stamp if finished else None, endpoint_key="mairui.ssjy_all",
                http_status=200 if finished else None,
            ))
            conn.execute(insert(quotes_snapshot).values(
                code=STOCK, ts=morning, fetched_at=stamp, batch_id=identifier, price=10,
                revision=int((stamp - morning).total_seconds()),
                pct_change=0, amount=1000, volume=100, source="mairui", source_licence_id=grant,
                payload={"endpoint": "mairui.ssjy_all", "shares_per_unit": "1"},
            ))

        batch(licence, morning)
        batch(licence, received)  # provider batch arrived now, despite one quiet stock's old ts
        batch(foreign, bad - dt.timedelta(seconds=1))
        batch(licence, bad - dt.timedelta(seconds=1), finished=False)
        conn.execute(insert(quotes_snapshot).values(
            code=STOCK, ts=bad - dt.timedelta(seconds=2), fetched_at=bad - dt.timedelta(seconds=1),
            source="mairui", source_licence_id=licence, batch_id=uuid4(), price=10,
            pct_change=0, amount=1000, volume=100,
        ))

    def market(
        now: dt.datetime, session: MarketSession, *, private_at: dt.datetime | None = None,
    ) -> MarketOverview:
        return read_three_entries(
            pg_engine, owner, monkeypatch, tmp_path,
            now=now, clock=MarketClock(trade_date=afternoon.date(), session=session),
            private_quote_at=private_at,
        )

    def bulk_gaps(result: MarketOverview) -> list[str]:
        return [g.message for g in result.gaps if g.key == "market.intraday_observation"]

    def notice(now: dt.datetime, session: MarketSession) -> list[str]:
        return bulk_gaps(market(now, session))

    assert not notice(afternoon - dt.timedelta(minutes=30), MarketSession.LUNCH_BREAK)
    assert not notice(afternoon + dt.timedelta(seconds=25), MarketSession.AFTERNOON)
    assert not notice(received + dt.timedelta(seconds=101), MarketSession.AFTERNOON)
    assert not notice(received + dt.timedelta(seconds=120), MarketSession.AFTERNOON)
    stalled = market(bad, MarketSession.AFTERNOON, private_at=bad - dt.timedelta(seconds=2))
    assert stalled.basis is not None
    assert (stalled.basis.bj_priced, stalled.basis.bj_complete) == (0, 0)
    missing = bulk_gaps(stalled)
    assert len(missing) == 1
    assert "全市场报价停更" in missing[0] and "最后一批收件" in missing[0]
    assert "13:03:00" in missing[0] and "个人股票实时报价另计" in missing[0]
    assert not notice(bad, MarketSession.NON_TRADING_DAY)
    closed = market(afternoon.replace(hour=10), MarketSession.CLOSED)
    assert not bulk_gaps(closed)
    assert closed.basis is not None
    assert (closed.basis.bj_priced, closed.basis.bj_complete) == (2, 1)
    assert not notice(afternoon.replace(hour=6, minute=58), MarketSession.CLOSING_AUCTION)


def test_m1206_mo01_future_peer_outside_trade_day_blocks_legacy_batch_on_pg(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    old_batch, new_batch = uuid4(), uuid4()
    older = NOW - dt.timedelta(minutes=2)
    newer = NOW - dt.timedelta(minutes=1)
    next_day = NOW + dt.timedelta(days=1)

    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        seed_security(conn, COMPLETE_INDEX)
        seed_quote(conn, licence, COMPLETE_INDEX, old_batch, ts=older, fetched_at=older, price=11)
        seed_quote(conn, licence, COMPLETE_INDEX, new_batch, ts=newer, fetched_at=newer, price=98)

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    (card,) = result.indices
    assert (card.security_code, card.price, card.t, result.data_as_of) == (
        COMPLETE_INDEX, "98.0000", newer, newer,
    )

    with pg_engine.begin() as conn:
        # This fictional peer is fetched by the cutoff but stamped 10:00 Beijing the next day.
        seed_quote(conn, licence, COMPLETE_INDEX, new_batch, ts=next_day, fetched_at=NOW, price=99)

    result = read_three_entries(pg_engine, owner, monkeypatch, tmp_path)
    (card,) = result.indices
    assert (card.security_code, card.price, card.t, result.data_as_of) == (
        COMPLETE_INDEX, "11.0000", older, older,
    )
