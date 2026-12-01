"""M4 index regime and PIT, using only fictional index identities."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
import yaml
from alembic import command
from alembic.config import Config
from app.config import Settings
from app.config_files import IngestConfig
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import (
    daily_bars,
    index_daily_bar_versions,
    raw_payloads,
    securities,
    trading_calendar,
)
from app.db.tables.realtime import daily_reports
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.strategy import feature_catalog
from app.db.tables.users import users
from app.features.pipeline import prepare
from app.ingest import egress, egress_limiter
from app.ingest.core import IngestCore
from app.ingest.index_bars import LIST_PATH, IndexCollector, IndexWindow, plan_window
from app.marketdata import daily_snapshot
from app.marketdata.daily_bars import (
    DailyBar,
    DailyBarsResult,
    upsert_daily_bars,
    upsert_index_daily_bars,
)
from app.marketdata.index_bars import (
    FEATURE,
    IndexClose,
    final_at,
    market_regime,
    read_regime,
)
from app.reports import service
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, func, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

ROOT = Path(__file__).resolve().parents[3]
DAY = dt.date(2026, 11, 30)
STAMP = final_at(DAY) + dt.timedelta(minutes=15)
INDEX, SECOND, ABSENT, COLLISION, STOCK = (
    "999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH",
)
OWNER = uuid.UUID(int=400)
LICENCE = uuid.UUID(int=402)
OTHER = uuid.UUID(int=403)
FIXTURE_TEXT = "fictional index test"
DAYS = [
    DAY - dt.timedelta(days=i)
    for i in reversed(range(140))
    if (DAY - dt.timedelta(days=i)).weekday() < 5
][-61:]


def test_f50_warmup_and_missing_current() -> None:
    rows = [IndexClose(day, Decimal(n + 10), STAMP) for n, day in enumerate(DAYS)]
    assert market_regime(DAYS[-45:], rows[-45:]).reason == "index_warmup_insufficient"
    assert market_regime(DAYS[-46:], rows[-46:]).value == "uptrend"
    assert market_regime(DAYS, rows[:-1]).reason == "missing_current_index_bar"
    full = market_regime(DAYS, rows)
    assert full.value == "uptrend"
    assert full.sessions == 61


def test_f50_needs_two_consecutive_sessions_to_switch() -> None:
    rising = [IndexClose(day, Decimal(100) + Decimal(n) / 100, STAMP) for n, day in enumerate(DAYS[:-3])]
    low = [IndexClose(day, Decimal(1), STAMP) for day in DAYS[-3:]]
    assert market_regime(DAYS[:-2], [*rising, low[0]]).value == "uptrend"
    assert market_regime(DAYS[:-1], [*rising, *low[:2]]).value == "downtrend"
    assert market_regime(DAYS, [*rising, low[0], low[2]]).value == "uptrend"
    flat = [IndexClose(day, Decimal(10), STAMP) for day in DAYS]
    assert market_regime(DAYS, flat).value == "range"


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch, redis_url: str) -> Iterator[tuple[Engine, Config]]:
    settings = Settings(_env_file=None, redis_url=redis_url)
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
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
    conn.execute(insert(users).values(
        id=OWNER, username="m4_fictional", display_name=FIXTURE_TEXT,
        password_hash="unusable", role="user", status="approved",
    ))
    conn.execute(insert(user_data_licences).values(
        id=LICENCE, user_id=OWNER, ciphertext=b"fictional", licence_hmac=b"fixture-scope",
        seal_key_version=1, tier="diamond", status="active",
    ))
    conn.execute(insert(securities), [
        {"code": code, "type": "stock", "name": FIXTURE_TEXT, "exchange": "SH",
         "board": "main", "listing_status": "listed"}
        for code in (STOCK, COLLISION)
    ])
    open_days = {*DAYS, DAY + dt.timedelta(days=1), DAY + dt.timedelta(days=2)}
    conn.execute(insert(trading_calendar), [
        {"date": DAYS[0] + dt.timedelta(days=n),
         "is_open": DAYS[0] + dt.timedelta(days=n) in open_days}
        for n in range((DAY - DAYS[0]).days + 3)
    ])
    conn.execute(insert(watchlist_items).values(user_id=OWNER, security_code=STOCK))
    conn.execute(insert(feature_catalog).values(
        feature_key=FEATURE, unit="enum", status="verified_doc",
    ))
    price = Decimal(10)
    bar = DailyBar(STOCK, DAY, "none", price, price, price, price, price, None, None, False)
    upsert_daily_bars(
        conn, DailyBarsResult(bars=[bar]), source="mairui", licence_id=LICENCE,
        fetched_at=dt.datetime.combine(DAY, dt.time(9, 15), dt.UTC),
    )


@dataclass
class Wire:
    at: dt.datetime = STAMP
    days: list[dt.date] = field(default_factory=lambda: list(DAYS))
    correction: Decimal | None = None
    status: int = 200
    calls: list[tuple[str, str]] = field(default_factory=list)

    def __call__(
        self, path: str, supplied: str, query: str = "", *, decimal: bool = False,
    ) -> tuple[int, object]:
        assert supplied == FIXTURE_TEXT
        assert decimal
        self.calls.append((path, query))
        if self.status != 200:
            return self.status, {"msg": "synthetic failure"}
        if path == LIST_PATH:
            return 200, [
                {"dm": code, "jys": "SH", "mc": FIXTURE_TEXT.replace(" index", "")}
                for code in (INDEX, SECOND, COLLISION)
            ]
        return 200, [
            {"t": day.isoformat(), "o": price, "h": price, "l": price, "c": price,
             "v": Decimal("2.0150"), "a": Decimal("3.0123")}
            for day, price in (
                (day, self.correction if day == DAY and self.correction is not None
                 else Decimal(10 + i))
                for i, day in enumerate(self.days)
            )
        ]


def collector(engine: Engine, tmp_path: Path, wire: Wire) -> IndexCollector:
    config = IngestConfig.model_validate(
        yaml.safe_load((ROOT / "config/ingest.yaml").read_text(encoding="utf-8"))
    )
    return IndexCollector(
        engine, core=IngestCore(config.licences, engine=engine), owner=OWNER, licence_id=LICENCE,
        secret=FIXTURE_TEXT, clock=lambda: wire.at, stop=tmp_path / "STOP",
        halt=tmp_path / "HALT", sender=wire,
    )


def test_index_collection_snapshot_and_report(db, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
    wire = Wire()
    fetcher = collector(engine, tmp_path, wire)
    window = plan_window(engine, authorised_start=DAYS[0], through=DAY, kind="history")
    assert window == IndexWindow(DAYS[0], DAY, "history")
    assert plan_window(engine, authorised_start=DAYS[0], through=DAY, kind="daily") == IndexWindow(
        DAY, DAY, "daily",
    )
    assert plan_window(engine, authorised_start=DAYS[0], through=DAY, kind="weekly") == IndexWindow(
        DAYS[-20], DAY, "weekly",
    )
    with pytest.raises(ValueError, match="index_window_invalid"):
        fetcher.collect(window, authorised_start=DAYS[1], codes=(INDEX,))
    assert wire.calls == []
    selected = (INDEX, SECOND, ABSENT, COLLISION)
    outcome = fetcher.collect(window, authorised_start=DAYS[0], codes=selected)
    assert outcome.wire_calls == 3
    assert outcome.projected == outcome.revisions == 122
    assert outcome.issues == ("bj_index_endpoint_unverified", "index_directory_coverage_incomplete")
    from app.ingest.daily_bars import history_query

    query = history_query(DAYS[0], DAY)
    assert wire.calls == [
        (LIST_PATH, ""), (f"/hsindex/history/{INDEX}/d/", query),
        (f"/hsindex/history/{SECOND}/d/", query),
    ]
    assert fetcher.collect(window, authorised_start=DAYS[0], codes=selected).wire_calls == 0

    # Bind the product benchmark at the read boundary to the fictional index.
    # The normal snapshot and report entry points still select the owner's licence.
    def synthetic_regime(conn, licence, day, cutoff):
        return read_regime(conn, licence, day, cutoff, code=INDEX)

    monkeypatch.setattr(daily_snapshot, "read_regime", synthetic_regime)
    monkeypatch.setattr(service, "read_regime", synthetic_regime)
    with engine.begin() as conn:
        bars = daily_bars.c
        assert conn.scalar(select(func.count()).where(
            bars.source == "mairui_index", bars.adj_type == "none",
            bars.source_licence_id == LICENCE,
        )) == 122
        assert conn.scalar(select(securities.c.type).where(securities.c.code == SECOND)) == "index"
        assert conn.scalar(select(securities.c.type).where(
            securities.c.code == COLLISION
        )) == "stock"
        assert conn.scalar(select(func.count()).where(raw_payloads.c.pinned)) == 2
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 3
        limits = mairui_egress_limits.c
        usage = {scope: (attempts, units) for scope, attempts, units in conn.execute(
            select(limits.scope, limits.http_attempts, limits.quota_units)
        )}
        assert usage["provider"] == (3, 3) and usage["history"] == (3, 3)
        history = conn.execute(select(raw_payloads.c.body).where(raw_payloads.c.pinned)).first()
        assert Decimal(history.body[0]["a"]) == Decimal("3.0123")
        assert read_regime(conn, OTHER, DAY, STAMP, code=INDEX).value is None
        before_seen = STAMP - dt.timedelta(microseconds=1)
        assert read_regime(conn, LICENCE, DAY, before_seen, code=INDEX).value is None
        assert read_regime(conn, LICENCE, DAY, STAMP, code=INDEX).sessions == 61
        now = dt.datetime.combine(DAY, dt.time(9, 20), dt.UTC)
        snap_id, issues = daily_snapshot.build_owned_snapshot(conn, OWNER, DAY, now=now)
        assert issues == () and snap_id is not None
        snapshot = conn.execute(
            select(data_snapshots.c["items"]).where(data_snapshots.c.id == snap_id)
        ).scalar_one()
        scalar = snapshot["instruments"][0]["scalars"][0]
        assert scalar["feature_key"] == FEATURE
        assert scalar["value"] == "uptrend"
        assert scalar["basis"]["valid_sessions"] == 61
        instrument = snapshot["instruments"][0]
        frame = prepare(
            instrument, snapshot["sessions"], as_of=now, factors=[],
            registry={FEATURE: {"unit": "enum"}}, scalars=instrument["scalars"],
        )
        assert frame["features"][FEATURE] == "uptrend"
        report_id = service.build(conn, OWNER, DAY, now)
        report = conn.execute(select(daily_reports).where(daily_reports.c.id == report_id)).one()
        market = report.body["market"]
        assert market["data_status"] == "partial"
        assert market["regime"] is None and market["breadth"] is None
        assert "上行" in market["summary"][0]["text"]
        evidence = report.body["evidence"]
        market_id = market["summary"][0]["evidence_ids"][0]
        assert next(e for e in evidence if e["id"] == market_id)["value"] == "uptrend"
        per_stock = next(d for d in report.body["stocks"][0]["dimensions"]
                         if d["dimension"] == "sector_market")
        ref = next(r for r in per_stock["feature_refs"] if r["feature_key"] == FEATURE)
        assert next(e for e in evidence if e["id"] == ref["evidence_ids"][0])["value"] == "uptrend"
        assert any(e["key"] == "f.market_regime" and e["value"] is None for e in evidence)


def test_observed_revisions_survive_a_b_a_and_pre_final_read(db, tmp_path, monkeypatch) -> None:
    engine, config = db
    with engine.begin() as conn:
        seed(conn)
    wire = Wire(at=final_at(DAY) - dt.timedelta(seconds=1), days=[DAY])
    fetcher = collector(engine, tmp_path, wire)
    initial_window = IndexWindow(DAY, DAY, "daily")
    early = fetcher.collect(initial_window, authorised_start=DAYS[0], codes=(INDEX,))
    assert early.wire_calls == early.revisions == 0
    assert "index_daily_bar_not_yet_final" in early.issues
    with engine.begin() as conn:
        conn.execute(insert(securities).values(
            code=INDEX, type="index", name="fictional", exchange="SH",
        ))
        raw_id = conn.scalar(insert(raw_payloads).values(
            endpoint="/hsindex/history/{code}/d/", params_hash="early-fixture",
            fetched_at=wire.at, status="ok", body=[], body_hash="early-fixture",
        ).returning(raw_payloads.c.id))
        price = Decimal(10)
        bar = DailyBar(INDEX, DAY, "none", price, price, price, price, None, None, None, False)
        assert upsert_index_daily_bars(
            conn, [bar], code=INDEX, licence_id=LICENCE, receipt_id=raw_id, seen_at=wire.at,
        ) == (0, 0)
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 0
        assert read_regime(conn, LICENCE, DAY, wire.at, code=INDEX).reason == (
            "index_not_final_at_cutoff"
        )
    # A later receipt is required; the stored provisional observation stays ineligible.
    wire.at = STAMP
    assert fetcher.collect(initial_window, authorised_start=DAYS[0], codes=(INDEX,)).revisions == 1
    later = IndexWindow(DAYS[-2], DAY, "weekly")
    original = wire.at
    wire.at += dt.timedelta(days=1)
    wire.correction = Decimal(50)
    assert fetcher.collect(later, authorised_start=DAYS[0], codes=(INDEX,)).revisions == 1
    corrected = wire.at
    wire.at += dt.timedelta(days=1)
    wire.correction = None
    assert fetcher.collect(later, authorised_start=DAYS[0], codes=(INDEX,)).revisions == 1
    with engine.connect() as conn:
        revisions = conn.execute(select(index_daily_bar_versions).order_by(
            index_daily_bar_versions.c.seen_at
        )).all()
        assert [r.close for r in revisions] == [Decimal(10), Decimal(50), Decimal(10)]
        assert revisions[0].seen_at == original
        assert revisions[1].seen_at == corrected
        assert read_regime(conn, LICENCE, DAY, original, code=INDEX).reason == (
            "index_warmup_insufficient"
        )
        assert (
            read_regime(conn, LICENCE, DAY, original, code=INDEX).input_hash
            != read_regime(conn, LICENCE, DAY, corrected, code=INDEX).input_hash
        )
        assert conn.scalar(select(daily_bars.c.close).where(
            daily_bars.c.source == "mairui_index"
        )) == Decimal(10)

    def synthetic_regime(conn, licence, day, cutoff):
        return read_regime(conn, licence, day, cutoff, code=INDEX)

    monkeypatch.setattr(service, "read_regime", synthetic_regime)
    with engine.begin() as conn:
        report_id = service.build(conn, OWNER, DAY, original)
        report = conn.execute(select(daily_reports).where(daily_reports.c.id == report_id)).one()
        assert report.body["market"]["summary"] == []
        assert any("预热不足" in g["message"] for g in report.body["market"]["gaps"])
        sector = next(d for d in report.body["stocks"][0]["dimensions"]
                      if d["dimension"] == "sector_market")
        assert any(g["key"] == FEATURE and "warmup_insufficient" in g["message"]
                   for g in sector["gaps"])
    with pytest.raises(RuntimeError, match="retained mairui_index history"):
        command.downgrade(config, "-1")
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 3


def test_history_protection_defers_without_a_wire_or_attempt_receipt(
    db, tmp_path, monkeypatch,
) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
    wire = Wire(at=dt.datetime.combine(DAY, dt.time(9, 15), dt.UTC), days=[DAY])
    fetcher = collector(engine, tmp_path, wire)
    window = IndexWindow(DAY, DAY, "history")
    denied = fetcher.collect(window, authorised_start=DAYS[0], codes=(INDEX,))
    assert denied.deferred_reason == "higher_priority_pending"
    assert denied.retry_at == dt.datetime.combine(DAY, dt.time(9, 45), dt.UTC)
    assert denied.wire_calls == 0 and wire.calls == []
    assert (denied.projected, denied.revisions) == (0, 0)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 0
        assert conn.scalar(select(func.count()).select_from(mairui_egress_limits)) == 0

    def store_unavailable(*_args):
        raise SQLAlchemyError("synthetic ledger error")

    wire.at = denied.retry_at
    with monkeypatch.context() as scoped:
        scoped.setattr(egress_limiter, "mark_wire", store_unavailable)
        late = fetcher.collect(window, authorised_start=DAYS[0], codes=(INDEX,))
    assert late.deferred_reason == "shared_limiter_unavailable"
    assert late.wire_calls == 0 and wire.calls == []
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 0
        assert not conn.scalar(select(func.sum(mairui_egress_limits.c.http_attempts)))
    assert not fetcher.halt.exists()
    result = fetcher.collect(window, authorised_start=DAYS[0], codes=(INDEX,))
    assert result.wire_calls == 2 and result.revisions == 1


def test_shared_halt_and_429_do_not_send_the_tail_or_retry(db, tmp_path) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
    wire = Wire(status=429)
    fetcher = collector(engine, tmp_path, wire)
    window = IndexWindow(DAY, DAY, "daily")
    fetcher.halt.touch()
    result = fetcher.collect(window, authorised_start=DAYS[0], codes=(INDEX, SECOND))
    assert result.wire_calls == 0 and "halt_present" in result.issues
    fetcher.halt.unlink()  # This fixture owns this temporary file.
    result = fetcher.collect(window, authorised_start=DAYS[0], codes=(INDEX, SECOND))
    assert result.wire_calls == 1 and "index_upstream_ip_limited" in result.issues
    assert wire.calls == [(LIST_PATH, "")]
    assert fetcher.collect(window, authorised_start=DAYS[0], codes=(INDEX, SECOND)).wire_calls == 0
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 1
        assert conn.scalar(select(user_data_licences.c.paused_until)) > wire.at
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 0


def test_empty_migration_downgrade_and_upgrade(db) -> None:
    engine, config = db
    command.downgrade(config, "-1")
    with engine.connect() as conn:
        assert conn.scalar(select(func.to_regclass("market.index_daily_bar_versions"))) is None
    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert conn.scalar(select(func.to_regclass("market.index_daily_bar_versions"))) is not None
