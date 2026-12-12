"""M4 index PIT storage and formal reads, using only fictional identities."""

from __future__ import annotations

import datetime as dt
import json
import os
import runpy
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
import yaml
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.aggregates.market_overview import _index_daily_rows, _pool_excludes_bj
from app.aggregates.models import MarketClock
from app.api.v1.securities import security_bars
from app.config import Settings
from app.config_files import IngestConfig
from app.db.migration_check import MigrationLineageError
from app.db.tables.accounts import accounts, holdings, opening_positions
from app.db.tables.market import (
    daily_bars,
    index_daily_bar_versions,
    raw_payloads,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.research import watchlist_items
from app.ingest import egress, index_bars
from app.ingest.core import IngestCore
from app.ingest.index_bars import IndexCollector, IndexWindow, _directory, plan_window
from app.marketdata import owned_daily_read
from app.marketdata.bars_read import BarsQuery, BarsResponse, empty_bars
from app.marketdata.daily_bars import (
    DailyBar,
    DailyBarsResult,
    upsert_daily_bars,
    upsert_index_daily_bars,
)
from app.marketdata.index_bars import DATASET, ENDPOINT, ENDPOINT_KEY, SOURCE, final_at
from app.marketdata.owned_daily_read import OwnedDailyBarsReader
from app.schemas.enums import MarketSession
from psycopg import sql
from sqlalchemy import (
    Connection,
    Engine,
    create_engine,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import make_url
from starlette.datastructures import QueryParams
from starlette.requests import Request

from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    read_three_entries,
    seed_owner,
    seed_security,
)

ROOT = Path(__file__).resolve().parents[3]
DAY = dt.date(2026, 11, 30)
STAMP = final_at(DAY) + dt.timedelta(minutes=15)
INDEX, MISSING, STOCK = "999991.SH", "999992.SH", "999993.SH"
LICENCE, OTHER = uuid.UUID(int=402), uuid.UUID(int=403)
BATCH = uuid.UUID(int=404)
DAYS = [
    DAY - dt.timedelta(days=i)
    for i in reversed(range(140))
    if (DAY - dt.timedelta(days=i)).weekday() < 5
][-61:]


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Engine, Config]]:
    setting = os.getenv("AIA_TEST_DATABASE_URL")
    if not setting:
        pytest.fail("AIA_TEST_DATABASE_URL must point to isolated PostgreSQL")
    url = make_url(setting)
    if url.host not in {"127.0.0.1", "::1", "localhost"} or url.port == 55432:
        pytest.fail("use a disposable loopback PostgreSQL port")
    name = "m4_" + uuid.uuid4().hex
    ident = sql.Identifier(name)
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False), autocommit=True,
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
        config = Config(str(ROOT / "src/backend/alembic.ini"))
        monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
        try:
            command.upgrade(config, "head")
            yield engine, config
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident))


def seed(conn: Connection) -> None:
    conn.execute(insert(securities).values(
        code=INDEX, type="index", name="fictional index", exchange="SH",
    ))
    conn.execute(insert(trading_calendar), [
        {"date": day, "is_open": day in DAYS}
        for day in (DAYS[0] + dt.timedelta(days=n) for n in range((DAY - DAYS[0]).days + 1))
    ])


@pytest.fixture
def index_reader(db, monkeypatch) -> tuple[Engine, OwnedDailyBarsReader, uuid.UUID, uuid.UUID]:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        seed_security(conn, STOCK, kind="stock")
        owner, licence = seed_owner(conn)
    monkeypatch.setattr(owned_daily_read, "_now", lambda: STAMP)
    return engine, OwnedDailyBarsReader(engine), owner, licence


def _put_cache_bar(conn: Connection, code: str, day: dt.date, **fields: object) -> None:
    # Only the disposable PostgreSQL fixture receives these synthetic prices.
    values = {
        "code": code, "trade_date": day, "adj_type": "none", "source": SOURCE,
        "fetched_at": final_at(day), "is_suspended": False,
        "open": Decimal("10"), "high": Decimal("12"),
        "low": Decimal("9"), "close": Decimal("11"),
    }
    conn.execute(insert(daily_bars).values(**(values | fields)))


def _bars_query(raw: str = "freq=d&adjust=none") -> BarsQuery:
    return BarsQuery.parse(QueryParams(raw))


def _nullable_model_payload(code: str) -> dict[str, Any]:
    day = DAY.isoformat()
    return empty_bars(code, "合成名称", _bars_query()) | {
        "data_status": "partial",
        "data_as_of": STAMP.isoformat(),
        "items": [{
            "t": day, "open": "10", "high": "12", "low": "9", "close": "11",
            "pre_close": None, "volume": None, "amount": None, "avg_price": None,
            "is_final": True,
        }],
        "gaps": [
            {"key": f"bars.{day}.{field}", "reason": "no_source", "message": f"{field}未核"}
            for field in ("volume", "amount")
        ],
    }


def test_owned_index_qfq_fallback_and_paginated_final_raw_bars(index_reader, monkeypatch):
    engine, reader, owner, licence = index_reader
    with engine.begin() as conn:
        _put_cache_bar(conn, INDEX, DAYS[-3], source_licence_id=licence, volume=0)
        for day in DAYS[-2:]:
            _put_cache_bar(conn, INDEX, day, source_licence_id=licence)

    def unexpected_s2(*args, **kwargs):
        pytest.fail("an index entered the stock adjustment chain")

    monkeypatch.setattr(owned_daily_read, "_read_owned_daily_qfq", unexpected_s2)
    qfq = reader.read(owner, INDEX, _bars_query("freq=d&adjust=qfq"))
    assert qfq["adjust"] == "qfq" and qfq["adjust_as_of"] is None
    assert qfq["items"] == [] and qfq["data_status"] == "unavailable"
    assert qfq["gaps"] == [
        {"key": "bars", "reason": "no_source", "message": "前复权不可用：adjust_held"}
    ]

    raw = reader.read(owner, INDEX, _bars_query("freq=d&adjust=none&limit=2"))
    assert [row["t"] for row in raw["items"]] == [str(day) for day in DAYS[-2:]]
    assert raw["adjust"] == "none" and raw["adjust_as_of"] is None
    assert raw["data_status"] == "partial" and raw["next_before"] == str(DAYS[-2])
    assert raw["items"][-1] == {
        "t": str(DAY), "open": "10.0000", "high": "12.0000", "low": "9.0000",
        "close": "11.0000", "pre_close": None, "volume": None, "amount": None,
        "avg_price": None, "is_final": True,
    }
    assert raw["gaps"] == [
        {"key": f"bars.{day}.{field}", "reason": "no_source", "message": f"{field}未核"}
        for day in DAYS[-2:] for field in ("volume", "amount")
    ]
    assert BarsResponse.model_validate(raw) == BarsResponse.model_validate(
        dict(raw), context={"is_index": True},
    )
    with pytest.raises(ValueError):
        BarsResponse.model_validate(dict(raw))

    request = Request({"type": "http", "query_string": b"freq=d&adjust=none&limit=2"})
    response = security_bars(INDEX, request, SimpleNamespace(user_id=owner), reader, None)
    assert response.status_code == 200 and json.loads(response.body) == raw

    older = reader.read(
        owner, INDEX, _bars_query(f"freq=d&before={raw['next_before']}&adjust=none&limit=2"),
    )
    assert [row["t"] for row in older["items"]] == [str(DAYS[-3])]
    assert older["next_before"] is None
    assert older["items"][0]["volume"] == "0.0000" and older["items"][0]["amount"] is None
    assert [gap["key"] for gap in older["gaps"]] == [f"bars.{DAYS[-3]}.amount"]
    BarsResponse.model_validate(older)


def test_stock_model_rejects_nullable_fields_even_with_matching_gaps():
    with pytest.raises(ValueError):
        BarsResponse.model_validate(_nullable_model_payload(STOCK))


@pytest.mark.parametrize("bad_disclosure", ["missing", "reason", "unknown-reason", "day", "status"])
def test_index_model_rejects_mismatched_disclosures(bad_disclosure):
    payload = _nullable_model_payload(INDEX)
    if bad_disclosure == "missing":
        payload["gaps"].pop()
    elif bad_disclosure == "reason":
        payload["gaps"][0]["reason"] = "suspended"
    elif bad_disclosure == "unknown-reason":
        payload["gaps"][0]["reason"] = "invented_reason"
    elif bad_disclosure == "day":
        payload["gaps"][0]["key"] = f"bars.{DAYS[-2]}.volume"
    else:
        payload["data_status"] = "fresh"
    with pytest.raises(ValueError):
        BarsResponse.model_validate(payload, context={"is_index": True})


@pytest.mark.parametrize(
    ("field", "value"), [("open", None), ("high", Decimal(0)), ("low", Decimal(-1))],
)
def test_owned_index_refuses_incomplete_or_nonpositive_prices(index_reader, field, value):
    engine, reader, owner, licence = index_reader
    with engine.begin() as conn:
        _put_cache_bar(conn, INDEX, DAY, source_licence_id=licence, **{field: value})
    result = reader.read(owner, INDEX, _bars_query())
    assert result["items"] == [] and result["data_status"] == "unavailable"
    assert result["gaps"] == [
        {"key": f"bars.{DAY}", "reason": "no_source", "message": "日线缓存字段不完整"}
    ]


def test_owned_stock_rejects_index_source_and_missing_volume_amount(index_reader):
    engine, reader, owner, licence = index_reader
    with engine.begin() as conn:
        _put_cache_bar(conn, STOCK, DAYS[-2], source_licence_id=licence, volume=100, amount=200)
        _put_cache_bar(conn, STOCK, DAY, source_licence_id=licence, source="mairui")
    result = reader.read(owner, STOCK, _bars_query())
    assert result["items"] == []
    assert [(gap["key"], gap["reason"]) for gap in result["gaps"]] == [
        (f"bars.{DAY}", "no_source"),
    ]


def test_owned_index_rejects_stock_fake_and_tdx_sources(index_reader):
    engine, reader, owner, licence = index_reader
    with engine.begin() as conn:
        for day, source in zip(DAYS[-3:], ("mairui", "fake", "tdx_local"), strict=True):
            _put_cache_bar(conn, INDEX, day, source_licence_id=licence, source=source)
    result = reader.read(owner, INDEX, _bars_query())
    assert result["items"] == [] and result["data_status"] == "unavailable"


def test_owned_index_filters_foreign_unbound_nonfinal_and_future_rows(index_reader):
    engine, reader, owner, licence = index_reader
    visible, foreign, unbound, intraday, future_fetch = DAYS[-5:]
    with engine.begin() as conn:
        _, other_licence = seed_owner(conn)
        _put_cache_bar(conn, INDEX, visible, source_licence_id=licence)
        _put_cache_bar(conn, INDEX, foreign, source_licence_id=other_licence)
        _put_cache_bar(conn, INDEX, unbound, source_licence_id=None)
        _put_cache_bar(
            conn, INDEX, intraday, source_licence_id=licence,
            fetched_at=final_at(intraday) - dt.timedelta(seconds=1),
        )
        _put_cache_bar(
            conn, INDEX, future_fetch, source_licence_id=licence,
            fetched_at=STAMP + dt.timedelta(seconds=1),
        )
        _put_cache_bar(conn, INDEX, DAY + dt.timedelta(days=1), source_licence_id=licence)
    result = reader.read(owner, INDEX, _bars_query("freq=d&adjust=none&limit=1"))
    assert [row["t"] for row in result["items"]] == [str(visible)]
    assert result["next_before"] is None
    no_licence = reader.read(uuid.uuid4(), INDEX, _bars_query())
    assert no_licence["items"] == []
    assert no_licence["gaps"][0]["reason"] == "data_licence_unavailable"


@pytest.mark.parametrize("query", ["freq=w&adjust=none", "freq=d&adjust=hfq"])
def test_owned_index_leaves_unsupported_modes_empty(index_reader, query):
    engine, reader, owner, licence = index_reader
    with engine.begin() as conn:
        _put_cache_bar(conn, INDEX, DAY, source_licence_id=licence)
    result = reader.read(owner, INDEX, _bars_query(query))
    assert result["items"] == [] and result["adjust_as_of"] is None
    assert result["data_status"] == "unavailable"


def bar(code: str, price: Decimal, day: dt.date = DAY) -> DailyBar:
    return DailyBar(code, day, "none", price, price, price, price, None, None, None, False)


def payload(day: dt.date, price: Decimal) -> list[dict[str, str]]:
    return [{"t": str(day), **{key: str(price) for key in "ohlc"}}]


def receipt(
    conn: Connection, seen_at: dt.datetime, body: object, *,
    endpoint: str = ENDPOINT, status: str = "ok", licence_id: uuid.UUID = LICENCE,
    request_status: str = "done", http_status: int = 200, dataset: str = DATASET,
    endpoint_key: str = ENDPOINT_KEY, batch_id: uuid.UUID | None = None,
    linked: bool = True, matching_params: bool = True,
) -> uuid.UUID:
    marker = uuid.uuid4().hex
    request_id = uuid.uuid4() if linked else None
    if request_id is not None:
        conn.execute(insert(ingest_request_log).values(
            id=request_id, requested_at=seen_at, requester="ingest", priority="P2",
            dataset=dataset, endpoint_key=endpoint_key, symbols_count=1,
            dedup_key=marker if matching_params else uuid.uuid4().hex,
            status=request_status, http_status=http_status, licence_id=licence_id,
            finished_at=seen_at,
        ))
    return conn.scalar(insert(raw_payloads).values(
        endpoint=endpoint, params_hash=marker, body_hash=marker, fetched_at=seen_at,
        status=status, body=body, request_id=request_id, batch_id=batch_id,
    ).returning(raw_payloads.c.id))


def write(
    conn: Connection, price: Decimal, seen_at: dt.datetime, *, code: str = INDEX,
    day: dt.date = DAY, batch_id: uuid.UUID | None = None,
    receipt_batch_id: uuid.UUID | None = None, body: object | None = None,
    licence_id: uuid.UUID = LICENCE, **receipt_options,
):
    raw = receipt(
        conn, seen_at, payload(day, price) if body is None else body,
        batch_id=receipt_batch_id, licence_id=licence_id, **receipt_options,
    )
    return upsert_index_daily_bars(
        conn, [bar(code, price, day)], code=code, licence_id=licence_id,
        receipt_id=raw, seen_at=seen_at, batch_id=batch_id,
    )


def make_collector(engine, owner, licence, tmp_path, wire, clock=lambda: STAMP):
    ingest = IngestConfig.model_validate(yaml.safe_load((ROOT / "config/ingest.yaml").read_text()))
    return IndexCollector(
        engine, core=IngestCore(ingest.licences, engine=engine), owner=owner, licence_id=licence,
        secret="synthetic", clock=clock, stop=tmp_path / "STOP", halt=tmp_path / "HALT", sender=wire,
    )


def test_observed_revisions_survive_a_b_a_and_cutoffs(db) -> None:
    engine, config = db
    early = final_at(DAY) - dt.timedelta(seconds=1)
    with engine.begin() as conn:
        seed(conn)
        assert write(conn, Decimal(10), early) == (0, 0)
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 0

        original = STAMP
        assert write(conn, Decimal(10), original, batch_id=BATCH, receipt_batch_id=BATCH) == (1, 1)
        assert write(conn, Decimal(10), original, batch_id=BATCH, receipt_batch_id=BATCH) == (0, 0)
        corrected = original + dt.timedelta(days=1)
        assert write(conn, Decimal(50), corrected, batch_id=BATCH, receipt_batch_id=BATCH) == (1, 1)
        restored = corrected + dt.timedelta(days=1)
        assert write(conn, Decimal(10), restored, batch_id=BATCH, receipt_batch_id=BATCH) == (1, 1)

    with engine.connect() as conn:
        revisions = conn.execute(select(index_daily_bar_versions).order_by(
            index_daily_bar_versions.c.seen_at
        )).all()
        assert [row.close for row in revisions] == [Decimal(10), Decimal(50), Decimal(10)]
        assert conn.scalar(select(daily_bars.c.close).where(daily_bars.c.source == "mairui_index")) == Decimal(10)

    with engine.begin() as conn, pytest.raises(ValueError, match="index_revision_timestamp_conflict"):
        write(conn, Decimal(40), restored, batch_id=BATCH, receipt_batch_id=BATCH)
    # An absolute target: "-1" names whichever step sits on top of the checkout's head.
    with pytest.raises(RuntimeError, match="retained mairui_index history"):
        command.downgrade(config, "0054")
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 3


def test_receipt_binding_rejects_bad_sources_without_current_projection(db) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        for n, day in enumerate(DAYS[-46:-1]):
            assert write(conn, Decimal(100 + n), STAMP, day=day) == (1, 1)
        valid = conn.begin_nested()
        raw = receipt(conn, STAMP, payload(DAY, Decimal(145)))
        assert upsert_index_daily_bars(
            conn, [bar(INDEX, Decimal(145))], code=INDEX, licence_id=LICENCE,
            receipt_id=raw, seen_at=STAMP,
        ) == (1, 1)
        assert conn.scalar(select(daily_bars.c.close).where(daily_bars.c.trade_date == DAY)) == 145
        valid.rollback()

        cases = [
            ("wrong_endpoint", "index_receipt_endpoint_mismatch", {"endpoint": "/synthetic/non-index/"}),
            ("failed_payload", "index_receipt_not_successful", {"status": "invalid_payload"}),
            ("failed_request", "index_receipt_not_successful", {"request_status": "failed", "http_status": 500}),
            ("foreign_licence", "index_receipt_request_mismatch", {"licence_id": OTHER}),
            ("wrong_dataset", "index_receipt_endpoint_mismatch", {"dataset": "daily_bars"}),
            ("wrong_endpoint_key", "index_receipt_endpoint_mismatch", {"endpoint_key": "daily_bars.history"}),
            ("request_params", "index_receipt_request_mismatch", {"matching_params": False}),
            ("orphan_payload", "index_receipt_request_mismatch", {"linked": False}),
            ("payload_price", "index_receipt_payload_invalid", {"body": payload(DAY, Decimal(999))}),
            ("payload_day", "index_receipt_payload_invalid", {"body": payload(DAY - dt.timedelta(days=1), Decimal(145))}),
            ("code_alias", "index_receipt_payload_invalid", {
                "body": [{**payload(DAY, Decimal(145))[0], "code": MISSING}],
            }),
            ("conflicting_aliases", "index_receipt_payload_invalid", {
                "body": [{**payload(DAY, Decimal(145))[0], "dm": INDEX, "code": MISSING}],
            }),
            ("explicit_null", "index_receipt_payload_invalid", {
                "body": [{**payload(DAY, Decimal(145))[0], "code": None}],
            }),
            ("explicit_null_matching_dm", "index_receipt_payload_invalid", {
                "body": [{**payload(DAY, Decimal(145))[0], "dm": INDEX, "code": None}],
            }),
            ("batch", "index_receipt_batch_mismatch", {"batch_id": BATCH}),
        ]
        for name, message, options in cases:
            savepoint = conn.begin_nested()
            body = options.pop("body", payload(DAY, Decimal(145)))
            raw = receipt(conn, STAMP, body, **options)
            with pytest.raises(ValueError, match=message):
                upsert_index_daily_bars(
                    conn, [bar(INDEX, Decimal(145))], code=INDEX, licence_id=LICENCE,
                    receipt_id=raw, seen_at=STAMP,
                )
            assert not conn.scalar(select(raw_payloads.c.pinned).where(raw_payloads.c.id == raw)), name
            assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions).where(
                index_daily_bar_versions.c.trade_date == DAY)) == 0, name
            assert conn.scalar(select(func.count()).select_from(daily_bars).where(
                daily_bars.c.trade_date == DAY)) == 0, name
            savepoint.rollback()


def test_writer_rejects_naive_time_and_unverified_identity(db) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        with pytest.raises(ValueError, match="index_seen_at_must_be_aware"):
            write(conn, Decimal(10), STAMP.replace(tzinfo=None))
        with pytest.raises(ValueError, match="index_security_identity_unverified"):
            write(conn, Decimal(10), STAMP, code=MISSING)
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 0


def test_empty_migration_downgrade_and_upgrade(db) -> None:
    engine, config = db
    command.downgrade(config, "0054")
    with engine.connect() as conn:
        assert conn.scalar(select(func.to_regclass("market.index_daily_bar_versions"))) is None
    command.upgrade(config, "0055")
    with engine.connect() as conn:
        assert conn.scalar(select(func.to_regclass("market.index_daily_bar_versions"))) is not None
    command.upgrade(config, "head")


def test_projection_visibility_recovers_committed_receipt_without_wire(
    db, monkeypatch, tmp_path,
) -> None:
    engine, config = db
    command.downgrade(config, "0056")
    with engine.begin() as conn:
        seed(conn)
        owner, licence = seed_owner(conn)
        _, other_licence = seed_owner(conn)
        legacy = receipt(conn, STAMP, payload(DAY, Decimal(11)), licence_id=other_licence)
        assert upsert_index_daily_bars(
            conn, [bar(INDEX, Decimal(11))], code=INDEX, licence_id=other_licence,
            receipt_id=legacy, seen_at=STAMP,
        ) == (1, 1)
        conn.execute(update(raw_payloads).where(raw_payloads.c.id == legacy).values(
            status="projected",
        ))
    command.upgrade(config, "head")
    monkeypatch.setattr(egress, "get_settings", lambda: Settings(_env_file=None, app_env="test"))
    calls = []

    def send(path, supplied, query="", *, decimal):
        assert supplied == "synthetic" and decimal
        calls.append(path)
        if path == index_bars.LIST_PATH:
            return 200, [{"dm": INDEX, "mc": "合成指数", "jys": "SH"}]
        assert path == ENDPOINT.format(code=INDEX)
        return 200, payload(DAY, Decimal(12))

    collector = make_collector(engine, owner, licence, tmp_path, send)
    window = IndexWindow(DAY, DAY, "daily")
    stamp = raw_payloads.c.index_projected_at
    observation = select(stamp).where(raw_payloads.c.id == index_daily_bar_versions.c.raw_payload_id,
        index_daily_bar_versions.c.licence_id == licence)

    class ObservationInterrupted(Exception):
        pass

    observe = collector._observe_projection

    def interrupt_after_projection(code, receipt_id=None):
        if receipt_id is None:
            observe(code)
            return
        with engine.connect() as conn:
            assert conn.execute(observation).one() == (None,)
        raise ObservationInterrupted

    with monkeypatch.context() as patch:
        patch.setattr(collector, "_observe_projection", interrupt_after_projection)
        with pytest.raises(ObservationInterrupted):
            collector.collect(window, authorised_start=DAY, codes=(INDEX,))
    with engine.connect() as conn:
        before_retry = conn.scalar(select(func.clock_timestamp()))
    retry = collector.collect(window, authorised_start=DAY, codes=(INDEX,))
    assert (retry.wire_calls, retry.projected, retry.revisions) == (0, 0, 0)
    with engine.connect() as conn:
        first = conn.execute(observation).scalar_one()
        assert before_retry <= first <= conn.scalar(select(func.clock_timestamp()))
        assert conn.scalar(select(stamp).where(raw_payloads.c.id == legacy)) is None
    assert collector.collect(window, authorised_start=DAY, codes=(INDEX,)).wire_calls == 0
    with engine.connect() as conn:
        assert conn.execute(observation).scalar_one() == first
    assert calls == [index_bars.LIST_PATH, ENDPOINT.format(code=INDEX)]
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0057"):
        command.downgrade(config, "0056")
    print("committed_projection_recovered=true replay_wire=0 first_stamp_kept=true legacy_other_licence=null")


def test_index_window_planning_and_collection_time_guards(db, monkeypatch, tmp_path) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        owner, licence = seed_owner(conn)
    assert plan_window(engine, authorised_start=DAYS[0], through=DAY, kind="history") == IndexWindow(
        DAYS[0], DAY, "history",
    )
    assert plan_window(engine, authorised_start=DAYS[0], through=DAY, kind="daily") == IndexWindow(
        DAY, DAY, "daily",
    )
    assert plan_window(engine, authorised_start=DAYS[0], through=DAY, kind="weekly") == IndexWindow(
        DAYS[-20], DAY, "weekly",
    )
    closed = DAY - dt.timedelta(days=1)
    assert plan_window(engine, authorised_start=DAYS[0], through=closed, kind="daily") is None
    with pytest.raises(ValueError, match="index_window_invalid"):
        plan_window(engine, authorised_start=DAY, through=closed, kind="daily")
    with pytest.raises(ValueError, match="index_window_invalid"):
        plan_window(engine, authorised_start=DAYS[0], through=DAY, kind="monthly")  # type: ignore[arg-type]

    monkeypatch.setattr(egress, "get_settings", lambda: Settings(_env_file=None, app_env="test"))
    now = STAMP

    def unexpected_wire(*_args, **_kwargs):
        pytest.fail("time guard attempted an upstream request")

    collector = make_collector(engine, owner, licence, tmp_path, unexpected_wire, clock=lambda: now)
    window = IndexWindow(DAY, DAY, "daily")
    with pytest.raises(ValueError, match="index_selection_not_authorised"):
        collector.collect(window, authorised_start=DAY, codes=())
    now = STAMP.replace(tzinfo=None)
    with pytest.raises(ValueError, match="index_clock_must_be_aware"):
        collector.collect(window, authorised_start=DAY, codes=(INDEX,))
    now = final_at(DAY) - dt.timedelta(seconds=1)
    early = collector.collect(window, authorised_start=DAY, codes=(INDEX,))
    assert (early.wire_calls, early.projected, early.revisions) == (0, 0, 0)
    assert early.issues == ("bj_index_endpoint_unverified", "index_daily_bar_not_yet_final")
    now = final_at(closed) + dt.timedelta(minutes=15)
    closed_result = collector.collect(
        IndexWindow(closed, closed, "daily"), authorised_start=closed, codes=(INDEX,),
    )
    assert closed_result.wire_calls == 0
    assert closed_result.issues == ("bj_index_endpoint_unverified", "index_calendar_uncovered_or_closed")
    now = STAMP
    with pytest.raises(ValueError, match="index_weekly_window_exceeds_20_sessions"):
        collector.collect(IndexWindow(DAYS[0], DAY, "weekly"), authorised_start=DAYS[0], codes=(INDEX,))


@pytest.mark.parametrize(("suffix", "exchange"), [("SH", "sh"), ("SZ", "sz"), ("SH", "SH")])
def test_directory_accepts_vendor_exchange_spelling(suffix, exchange) -> None:
    record = {"dm": f"999991.{suffix}", "jys": exchange, "mc": "示例指数"}
    assert _directory([record], "synthetic", (record["dm"],)) == [{**record, "jys": suffix}]
    wrong = "sz" if suffix == "SH" else "sh"
    with pytest.raises(ValueError, match="index_directory_entry_invalid"):
        _directory([{**record, "jys": wrong}], "synthetic", (record["dm"],))



def test_directory_discards_all_ambiguous_unrelated_rows() -> None:
    target = {"dm": INDEX, "jys": "SH", "mc": "合成目标"}
    noisy = {"dm": MISSING, "jys": "SH", "mc": "合成其他"}
    clean = {"dm": STOCK, "jys": "sh", "mc": "合成补充"}
    body = [noisy, target, {**noisy, "jys": "SZ"}, clean, 42]
    assert _directory(body, "fictional-secret", (INDEX,)) == [target, {**clean, "jys": "SH"}]
    with pytest.raises(ValueError, match="index_directory_entry_invalid"):
        _directory([target, {**target, "dm": INDEX.lower()}], "fictional-secret", (INDEX,))


@pytest.mark.parametrize(
    ("target", "name"),
    [(INDEX, "  "), (index_bars.BENCHMARK, "上证指数"), (index_bars.BENCHMARK, "沪深300全收益")],
    ids=["blank", "wrong-name", "total-return"],
)
def test_legacy_same_intent_directory_with_untrusted_name_is_not_reused_or_resent(
    db, monkeypatch, tmp_path, target, name,
) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        owner, licence = seed_owner(conn)
        body = [{"dm": target, "jys": "SH", "mc": name}]
        raw_id = receipt(
            conn, STAMP, body, endpoint=index_bars.LIST_PATH,
            endpoint_key="index_bars.list", dataset="index_directory", licence_id=licence,
        )
        key = index_bars.request_key(licence, DAY.isoformat(), index_bars.LIST_PATH, "")
        request_id = conn.scalar(select(raw_payloads.c.request_id).where(raw_payloads.c.id == raw_id))
        conn.execute(raw_payloads.update().where(raw_payloads.c.id == raw_id).values(
            params_hash=key, body_hash=index_bars._body_hash(body),
        ))
        conn.execute(ingest_request_log.update().where(ingest_request_log.c.id == request_id).values(
            dedup_key=key,
        ))

    monkeypatch.setattr(egress, "get_settings", lambda: Settings(_env_file=None, app_env="test"))

    def no_wire(*_args, **_kwargs):
        pytest.fail("a settled same-intent directory must not be resent or read history")

    collector = make_collector(engine, owner, licence, tmp_path, no_wire)
    outcome = collector.collect(
        IndexWindow(DAY, DAY, "daily"), authorised_start=DAY, codes=(target,), reuse_directory=True,
    )
    assert outcome.wire_calls == outcome.projected == 0
    assert outcome.issues == ("bj_index_endpoint_unverified", "index_previous_attempt_unresolved")
    with engine.connect() as conn:
        stored = conn.execute(select(
            raw_payloads.c.id, raw_payloads.c.params_hash, raw_payloads.c.status,
            raw_payloads.c.body, raw_payloads.c.body_hash,
        )).one()
        assert stored == (raw_id, key, "ok", body, index_bars._body_hash(body))
        assert conn.scalar(select(func.count()).select_from(ingest_request_log)) == 1

def test_invalid_directory_is_settled_without_retry(db, monkeypatch, tmp_path) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        owner, licence = seed_owner(conn)
    monkeypatch.setattr(egress, "get_settings", lambda: Settings(_env_file=None, app_env="test"))
    calls = []

    def invalid_directory(path: str, supplied: str, query: str = "", *, decimal: bool = False):
        assert path == "/hsindex/list/" and supplied == "synthetic" and not query and decimal
        calls.append(path)
        return 200, {"not": "a directory list"}

    collector = make_collector(engine, owner, licence, tmp_path, invalid_directory)
    window = IndexWindow(DAY, DAY, "daily")
    outcome = collector.collect(window, authorised_start=DAY, codes=(INDEX,))
    assert (outcome.wire_calls, outcome.projected, outcome.revisions) == (1, 0, 0)
    assert outcome.issues == ("bj_index_endpoint_unverified", "index_invalid_payload")
    with engine.connect() as conn:
        raw = conn.execute(select(raw_payloads.c.status, raw_payloads.c.body)).one()
        assert raw.status == "invalid_payload" and raw.body is None
        request = conn.execute(select(ingest_request_log.c.status, ingest_request_log.c.http_status)).one()
        assert request.status == "failed" and request.http_status == 200
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 0
    repeated = collector.collect(window, authorised_start=DAY, codes=(INDEX,))
    assert repeated.wire_calls == 0
    assert repeated.issues == ("bj_index_endpoint_unverified", "index_previous_attempt_unresolved")
    assert calls == ["/hsindex/list/"]


def test_bj_gate_only_folds_for_empty_personal_bj_pool(db) -> None:
    engine, _ = db
    with engine.begin() as conn:
        owner, _ = seed_owner(conn)
        other, _ = seed_owner(conn)
        bj = "999995.BJ"
        conn.execute(insert(watchlist_items).values(user_id=other, security_code=bj))
        assert _pool_excludes_bj(conn, owner, STAMP)
        conn.execute(insert(watchlist_items).values(user_id=owner, security_code=bj))
        assert not _pool_excludes_bj(conn, owner, STAMP)
        conn.execute(update(watchlist_items).where(
            watchlist_items.c.user_id == owner
        ).values(removed_at=STAMP))
        assert _pool_excludes_bj(conn, owner, STAMP)
        account = uuid.uuid4()
        conn.execute(insert(accounts).values(id=account, user_id=owner, name="fictional"))
        position = dict(account_id=account, security_code=bj, quantity=1)
        conn.execute(insert(opening_positions).values(**position, as_of_date=DAY))
        conn.execute(insert(holdings).values(**position))
        assert not _pool_excludes_bj(conn, owner, STAMP)
        conn.execute(update(accounts).where(accounts.c.id == account).values(archived_at=STAMP))
        assert _pool_excludes_bj(conn, owner, STAMP)


def test_market_get_uses_visible_index_close_versions(db, monkeypatch, tmp_path) -> None:
    engine, _ = db
    previous_day = DAYS[-2]
    with engine.begin() as conn:
        seed(conn)
        conn.execute(delete(securities))
        seed_security(conn, STOCK, kind="stock")
        owner, licence = seed_owner(conn)
        other, other_licence = seed_owner(conn)
        price = Decimal(11)
        stock = DailyBar(STOCK, previous_day, "none", price, price, price, price, Decimal(10), Decimal(100), Decimal(1100), False)
        assert upsert_daily_bars(
            conn, DailyBarsResult(bars=[stock]), source="mairui", licence_id=licence,
            fetched_at=final_at(previous_day) + dt.timedelta(hours=2),
        ).inserted == 1
    calls = []

    def wire(path: str, supplied: str, query: str = "", *, decimal: bool = False):
        assert supplied == "synthetic" and decimal
        calls.append(path)
        if path == "/hsindex/list/":
            return 200, [{"dm": code, "jys": "sh", "mc": "fictional index"} for code in (INDEX, MISSING)]
        code = path.split("/")[3]
        days = (previous_day, DAY) if code == INDEX else (DAY,)
        close = {previous_day: Decimal(10), DAY: Decimal(12)}
        amounts = {"a": "1"} if code == INDEX else {}
        return 200, [
            {"t": str(day), **amounts, **{key: close[day] for key in "ohlc"}}
            for day in days
        ]

    monkeypatch.setattr(egress, "get_settings", lambda: Settings(_env_file=None, app_env="test"))
    ingest = IngestConfig.model_validate(yaml.safe_load((ROOT / "config/ingest.yaml").read_text()))
    collector = IndexCollector(
        engine, core=IngestCore(ingest.licences, engine=engine), owner=owner, licence_id=licence,
        secret="synthetic", clock=lambda: STAMP, stop=tmp_path / "STOP", halt=tmp_path / "HALT", sender=wire,
    )
    window = IndexWindow(previous_day, DAY, "history")
    outcome = collector.collect(window, authorised_start=previous_day, codes=(INDEX, MISSING))
    assert (outcome.wire_calls, outcome.projected, outcome.revisions) == (3, 3, 3), outcome
    assert collector.collect(window, authorised_start=previous_day, codes=(INDEX, MISSING)).wire_calls == 0
    with engine.connect() as conn:
        logs = conn.execute(select(ingest_request_log.c.status, ingest_request_log.c.licence_id)).all()
        assert len(logs) == 3 and all(row.status == "done" and row.licence_id == licence for row in logs)
        assert conn.scalar(select(func.count()).select_from(raw_payloads).where(raw_payloads.c.request_id.is_not(None))) == 3
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 3
    clock = MarketClock(trade_date=DAY, session=MarketSession.CLOSED)

    def get(user=owner, at=STAMP + dt.timedelta(hours=2)):
        with monkeypatch.context() as mp:
            return read_three_entries(engine, user, mp, tmp_path, now=at, clock=clock)

    result = get()
    cards = {card.security_code: card for card in result.indices}
    assert cards[INDEX].price == "12" and Decimal(cards[INDEX].change_pct) == 20
    assert cards[INDEX].amount is None and cards[INDEX].t == dt.datetime.combine(DAY, dt.time(15), final_at(DAY).tzinfo)
    assert cards[MISSING].price == "12" and cards[MISSING].change_pct is None
    messages = {code: [g.message for g in result.gaps if g.key == "market.indices." + code] for code in (INDEX, MISSING)}
    assert messages[INDEX] == ["指数成交额单位核实中。"]
    assert messages[MISSING] == ["指数前收/涨跌幅未验证。", "指数成交额原包字段缺失或异常。"]
    with engine.connect() as conn:
        v = index_daily_bar_versions.c
        receipt = conn.scalar(select(v.raw_payload_id).where(v.code == INDEX, v.trade_date == DAY))
        assert receipt is not None
        raw = raw_payloads.c
        request_id = conn.scalar(select(raw.request_id).where(raw.id == receipt))
        assert request_id is not None

    with engine.begin() as conn:
        def present():
            return _index_daily_rows(conn, (INDEX,), licence, DAY, STAMP)[0]["raw_amount_present"]

        assert present() is True
        change_log = update(ingest_request_log).where(ingest_request_log.c.id == request_id)
        conn.execute(change_log.values(licence_id=other_licence))
        assert present() is False
        conn.execute(change_log.values(licence_id=licence))
        change_raw = update(raw_payloads).where(raw.id == receipt)
        conn.execute(change_raw.values(index_projected_at=None, fetched_at=STAMP + dt.timedelta(days=1)))
        assert present() is False
        conn.execute(change_raw.values(fetched_at=STAMP, status="ok"))
        assert present() is True
        conn.execute(change_raw.values(status="failed"))
        assert present() is False
        conn.execute(change_raw.values(status="projected"))
        missing_id = conn.scalar(select(v.raw_payload_id).where(v.code == MISSING, v.trade_date == DAY))
        conn.execute(update(raw_payloads).where(raw.id == missing_id).values(body=[{"t": str(DAY), "a": "1"}]))
    assert [g.message for g in get().gaps if g.key == "market.indices." + MISSING] == [
        "指数前收/涨跌幅未验证。"
    ]
    for fields in ({}, {"a": "bad"}, {"a": "-1"}, {"a": "NaN"}, {"a": "0"}, {"a": "Infinity"}):
        with engine.begin() as conn:
            body = [{"t": str(previous_day), "a": "1"}, {"t": str(DAY), **fields}]
            conn.execute(update(raw_payloads).where(raw_payloads.c.id == receipt).values(body=body))
        invalid = get()
        assert [g.message for g in invalid.gaps if g.key == "market.indices." + INDEX] == [
            "指数成交额原包字段缺失或异常。"
        ]
    assert result.basis and result.basis.observed_date == previous_day and result.basis.observed == 1
    assert result.breadth and result.breadth.up == 1 and Decimal(result.turnover_total) == 1100
    early = {card.security_code: card for card in get(at=STAMP - dt.timedelta(microseconds=1)).indices}
    assert early[INDEX].price is None and early[MISSING].price is None
    assert all(card.price is None for card in get(user=other).indices)
    with engine.begin() as conn:
        assert write(conn, Decimal(20), STAMP + dt.timedelta(days=1), licence_id=licence) == (1, 1)
    assert {c.security_code: c.price for c in get().indices}[INDEX] == "12"
    assert {c.security_code: c.price for c in get(at=STAMP + dt.timedelta(days=1, hours=2)).indices}[INDEX] == "20"


def test_index_amount_phase_b_releases_only_verified_sh_four_and_rejects_invalid(
    db, monkeypatch, tmp_path,
) -> None:
    # 会让它失败的错误实现：放行未唯一核实的深市两只指数、对沪市四指数乘错倍率或未清单位缺口，
    # 或放行极端科学计数/布尔/重复日/错证/未完成原包而不退回异常缺口。
    from app.aggregates.market_overview import (
        VERIFIED_INDEX_AMOUNT_CNY_CODES,
        _raw_amount_value,
    )

    sh_000001 = "000001.SH"  # real-code-allow: 000001.SH 理由=IDXUNIT 阶段 B 沪市已核实唯一倍率1指数白名单验收
    sh_000300 = "000300.SH"  # real-code-allow: 000300.SH 理由=IDXUNIT 阶段 B 沪市已核实唯一倍率1指数白名单验收
    sh_000905 = "000905.SH"  # real-code-allow: 000905.SH 理由=IDXUNIT 阶段 B 沪市已核实唯一倍率1指数白名单验收
    sh_000688 = "000688.SH"  # real-code-allow: 000688.SH 理由=IDXUNIT 阶段 B 沪市已核实唯一倍率1指数白名单验收
    sz_399001 = "399001.SZ"  # real-code-allow: 399001.SZ 理由=IDXUNIT 阶段 B 核验深证成指亚元尾差未唯一放行仍折叠
    sz_399006 = "399006.SZ"  # real-code-allow: 399006.SZ 理由=IDXUNIT 阶段 B 核验创业板指双口径未验证仍折叠
    verified = (sh_000001, sh_000300, sh_000905, sh_000688)
    folded = (sz_399001, sz_399006)
    assert VERIFIED_INDEX_AMOUNT_CNY_CODES == frozenset(verified)
    assert all(code not in VERIFIED_INDEX_AMOUNT_CNY_CODES for code in (*folded, INDEX))

    # Pure bounded-decimal guards on _raw_amount_value (prevent 1e999999 / 1e-999999 / bool / dup).
    assert _raw_amount_value("not-a-list", DAY) is None
    assert _raw_amount_value([{"t": str(DAY), "a": "1"}, {"t": str(DAY), "a": "2"}], DAY) is None
    for bad in (
        None, True, False, "", "bad", "0", "-1", "NaN", "Infinity",
        "1e999999", "1e-999999", "1e17", "1e-7", "9" * 41,
    ):
        assert _raw_amount_value([{"t": str(DAY), "a": bad}], DAY) is None
    assert _raw_amount_value([{"t": str(DAY), "a": "469911555007.80"}], DAY) == Decimal(
        "469911555007.80"
    )

    engine, _ = db
    previous_day = DAYS[-2]
    all_codes = (*verified, *folded, INDEX)
    sample_amounts = {
        sh_000001: "851878483470",
        sh_000300: "469911555007.80",
        sh_000905: "336650518647",
        sh_000688: "134881270009",
        sz_399001: "862334786079",
        sz_399006: "391944805816",
        INDEX: "123456.78",
    }
    with engine.begin() as conn:
        seed(conn)
        conn.execute(delete(securities))
        for code in all_codes:
            seed_security(conn, code, kind="index")
        seed_security(conn, STOCK, kind="stock")
        owner, licence = seed_owner(conn)
        _, other_licence = seed_owner(conn)

    def wire(path: str, supplied: str, query: str = "", *, decimal: bool = False):
        assert supplied == "synthetic" and decimal
        if path == "/hsindex/list/":
            return 200, [
                {
                    "dm": code,
                    "jys": code[-2:].lower(),
                    "mc": "沪深300" if code == sh_000300 else f"合成指数{i}",
                }
                for i, code in enumerate(all_codes)
            ]
        code = path.split("/")[3]
        return 200, [
            {"t": str(previous_day), "a": sample_amounts[code], **dict.fromkeys("ohlc", Decimal(10))},
            {"t": str(DAY), "a": sample_amounts[code], **dict.fromkeys("ohlc", Decimal(12))},
        ]

    monkeypatch.setattr(egress, "get_settings", lambda: Settings(_env_file=None, app_env="test"))
    ingest = IngestConfig.model_validate(yaml.safe_load((ROOT / "config/ingest.yaml").read_text()))
    collector = IndexCollector(
        engine, core=IngestCore(ingest.licences, engine=engine), owner=owner, licence_id=licence,
        secret="synthetic", clock=lambda: STAMP, stop=tmp_path / "STOP", halt=tmp_path / "HALT", sender=wire,
    )
    window = IndexWindow(previous_day, DAY, "history")
    outcome = collector.collect(window, authorised_start=previous_day, codes=all_codes)
    assert outcome.revisions == len(all_codes) * 2, outcome

    clock = MarketClock(trade_date=DAY, session=MarketSession.CLOSED)

    def get(user=owner, at=STAMP + dt.timedelta(hours=2)):
        with monkeypatch.context() as mp:
            return read_three_entries(engine, user, mp, tmp_path, now=at, clock=clock)

    overview = get()
    cards = {c.security_code: c for c in overview.indices}
    gaps_by_code = {
        code: [g.message for g in overview.gaps if g.key == f"market.indices.{code}"]
        for code in all_codes
    }
    # 1. Verified SH 4 indices release multiplier-1 CNY amount with zero index-card gaps.
    for code in verified:
        assert cards[code].amount == sample_amounts[code]
        assert gaps_by_code[code] == []
    # 2. Unverified SZ 2 indices & fictional unverified index stay amount=None + folded notice.
    for code in (*folded, INDEX):
        assert cards[code].amount is None
        assert gaps_by_code[code] == ["指数成交额单位核实中。"]

    # 3. Corrupted / extreme / foreign / failed / late raw payload on a verified SH index fails closed.
    with engine.connect() as conn:
        v = index_daily_bar_versions.c
        raw_id = conn.scalar(select(v.raw_payload_id).where(v.code == sh_000300, v.trade_date == DAY))
        assert raw_id is not None
        req_id = conn.scalar(select(raw_payloads.c.request_id).where(raw_payloads.c.id == raw_id))
        assert req_id is not None

    for bad_body in (
        [{"t": str(previous_day), "a": "1"}, {"t": str(DAY), "a": "1e999999"}],
        [{"t": str(previous_day), "a": "1"}, {"t": str(DAY), "a": "1e-999999"}],
        [{"t": str(previous_day), "a": "1"}, {"t": str(DAY), "a": True}],
        [{"t": str(previous_day), "a": "1"}, {"t": str(DAY), "a": "0"}],
        [{"t": str(previous_day), "a": "1"}, {"t": str(DAY), "a": "1"}, {"t": str(DAY), "a": "2"}],
    ):
        with engine.begin() as conn:
            conn.execute(update(raw_payloads).where(raw_payloads.c.id == raw_id).values(body=bad_body))
        bad_ov = get()
        bad_card = {c.security_code: c for c in bad_ov.indices}[sh_000300]
        assert bad_card.amount is None
        assert [g.message for g in bad_ov.gaps if g.key == f"market.indices.{sh_000300}"] == [
            "指数成交额原包字段缺失或异常。"
        ]

    # Restore valid body, then break licence/status/fetched_at to confirm strict receipt provenance.
    valid_body = [
        {"t": str(previous_day), "a": sample_amounts[sh_000300]},
        {"t": str(DAY), "a": sample_amounts[sh_000300]},
    ]
    with engine.begin() as conn:
        conn.execute(update(raw_payloads).where(raw_payloads.c.id == raw_id).values(body=valid_body))
    assert {c.security_code: c for c in get().indices}[sh_000300].amount == sample_amounts[sh_000300]

    with engine.begin() as conn:
        conn.execute(update(ingest_request_log).where(ingest_request_log.c.id == req_id).values(licence_id=other_licence))
    assert {c.security_code: c for c in get().indices}[sh_000300].amount is None
    with engine.begin() as conn:
        conn.execute(update(ingest_request_log).where(ingest_request_log.c.id == req_id).values(licence_id=licence))
        conn.execute(
            update(raw_payloads)
            .where(raw_payloads.c.id == raw_id)
            .values(status="failed", index_projected_at=None)
        )
    assert {c.security_code: c for c in get().indices}[sh_000300].amount is None
    with engine.begin() as conn:
        conn.execute(
            update(raw_payloads)
            .where(raw_payloads.c.id == raw_id)
            .values(status="ok", fetched_at=STAMP + dt.timedelta(days=1))
        )
    assert {c.security_code: c for c in get().indices}[sh_000300].amount is None


def test_repeatable_read_downgrade_fails_closed(db) -> None:
    engine, _ = db
    migration = runpy.run_path(str(ROOT / "src/backend/migrations/versions/0055_mairui_index_bars.py"))
    with engine.connect() as conn:
        conn = conn.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            context = MigrationContext.configure(conn)
            with Operations.context(context), pytest.raises(RuntimeError, match="unsafe visibility"):
                migration["downgrade"]()
            assert conn.scalar(select(func.to_regclass("market.index_daily_bar_versions"))) is not None


def test_revision_does_not_recreate_missing_projection(db) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        assert write(conn, Decimal(10), STAMP) == (1, 1)
        conn.execute(delete(daily_bars).where(daily_bars.c.code == INDEX))
        revised_at = STAMP + dt.timedelta(days=1)
        assert write(conn, Decimal(50), revised_at) == (1, 0)
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 2
        assert conn.scalar(select(func.count()).select_from(daily_bars).where(daily_bars.c.code == INDEX)) == 0
