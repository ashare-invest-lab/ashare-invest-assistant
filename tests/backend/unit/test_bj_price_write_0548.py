import hashlib
import json
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import func, insert, select, update
from starlette.datastructures import QueryParams
from starlette.responses import Response

from app.aggregates.market_overview import _bj_price_counts
from app.api.v1.public_daily_reference import public_daily_reference
from app.cli import daily_bars_bj as bj
from app.config import Settings
from app.db.tables.licences import data_licence_events, mairui_egress_limits, user_data_licences
from app.db.tables.realtime import pipeline_runs
from app.db.tables.market import (
    daily_bars, master_snapshots, raw_payloads, securities, security_code_history,
    security_listing_status_history,
)
from app.ingest import daily_bars as fetcher
from app.ingest import daily_lists, egress, egress_limiter, runtime
from app.ingest.core import IngestCore
from app.ingest.upstream import Signal
from app.marketdata.bars_read import BarsQuery, BarsResponse
from app.marketdata.bj_price_write import (
    BjPriceRefusedError, _number, _prices, _target_row, upsert_bj_capture_price,
)
from app.marketdata.owned_daily_read import OwnedDailyBarsReader
from tests.backend.unit.test_daily_bars_consumer_c2 import DAY, GRANT, NOW, world as c2_world

CODE = "920001.BJ"
RAW = b'[ { "t" : "2026-11-12", "o":8.00, "h":8.0, "l":8, "c":8.000, "pc":8, "v":1, "a":8, "sf":0 } ]\n'


def _capture(world, tmp_path, monkeypatch, redis_url, *, write_price=False, raw=RAW, expected_exit=0):
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        for table in (securities, master_snapshots, security_code_history, security_listing_status_history, raw_payloads,
                      user_data_licences, data_licence_events, mairui_egress_limits):
            table.create(conn)
        conn.execute(insert(user_data_licences).values(
            id=GRANT.licence_id, user_id=GRANT.user_id, seal_key_version=1,
            ciphertext=b"\x00", licence_hmac=b"\x00", status="active", tier="diamond"))
        conn.execute(insert(securities).values(
            code=CODE, type="stock", name="synthetic", exchange="BJ",
            listing_status="listed", list_date=DAY))

    def send(**kwargs):
        before = kwargs.get("before_send")
        if before is not None:
            before()
        cb = kwargs.get("on_raw_response")
        if cb is not None:
            cb(raw)
        observer = kwargs.get("on_response")
        if observer is not None:
            observer(json.loads(raw))
        return egress.EgressResult(200, json.loads(raw), Signal.OK, [])

    monkeypatch.setattr(egress, "mairui_get", send)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: GRANT)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "synthetic-placeholder")
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 20)
    settings = Settings(_env_file=None, daily_bars_source="mairui", redis_url=redis_url,
                        ingest_paused_key="ingest:paused:synthetic-bj")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: IngestCore(
        cfg=settings.business.ingest.licences, engine=world.engine))
    monkeypatch.setattr(egress_limiter, "_clock", lambda _: NOW)
    stops = bj.StopPaths(*(tmp_path / name for name in ("STOP", "SHARED", "BJ", "D1")))
    extra = ["--price-only"] if write_price else []
    assert bj.main(["--start", DAY.isoformat(), "--end", DAY.isoformat(), "--codes", CODE,
                    "--tag", "BJ-PRICE", "--max-calls", "1", "--capture-only", str(tmp_path / "c"),
                    *extra],
                   settings=settings, engine=world.engine, clock=lambda: NOW, stops=stops) == expected_exit
    with world.engine.connect() as conn:
        run = conn.execute(select(pipeline_runs).where(
            pipeline_runs.c.step == "daily_bars.bj_history")).mappings().one()
    return run["id"], tmp_path / "c", run


def test_bj_capture_price_enters_formal_read_and_keeps_volume_null(c2_world, tmp_path, monkeypatch, redis_url):
    world = c2_world
    run_id, capture_dir, run = _capture(world, tmp_path, monkeypatch, redis_url)
    with world.engine.begin() as conn:
        evidence, stats = upsert_bj_capture_price(
            conn, run_id, owner=GRANT.user_id, licence_id=GRANT.licence_id,
            code=CODE, day=DAY, capture_dir=capture_dir, now=NOW,
        )
        assert stats.inserted == 1 and stats.blocked_bj_unconfirmed == 0
        assert Decimal(evidence["close"]) == Decimal("8")
        assert evidence["volume"] is None and evidence["amount"] is None
    reader = OwnedDailyBarsReader(world.engine)
    content = reader.read(GRANT.user_id, CODE, BarsQuery("d", "none", None, None, None, 10))
    response = BarsResponse.model_validate(content)
    assert len(response.items) == 1 and response.items[0].close == "8.0000"
    assert response.items[0].volume is None and response.items[0].amount is None
    assert any(gap.key == f"bars.{DAY}.volume" for gap in response.gaps)
    assert any(gap.key == f"bars.{DAY}.amount" for gap in response.gaps)
    request = SimpleNamespace(query_params=QueryParams({"code": CODE, "day": DAY.isoformat()}))
    auth = SimpleNamespace(user_id=GRANT.user_id)
    ref = public_daily_reference(request, Response(), auth, world.engine, CODE, DAY)
    assert ref.reference is not None and ref.reference.close == "8.0000"
    other = public_daily_reference(request, Response(), SimpleNamespace(user_id=uuid.uuid4()),
                                   world.engine, CODE, DAY)
    assert other.reference is None
    with world.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(daily_bars)) == 1
        assert _bj_price_counts(conn, GRANT.licence_id, DAY, NOW) == (1, 0)
    with world.engine.connect() as conn:
        with pytest.raises(BjPriceRefusedError, match="licence_unavailable"):
            upsert_bj_capture_price(
                conn, run_id, owner=uuid.uuid4(), licence_id=GRANT.licence_id,
                code=CODE, day=DAY, capture_dir=capture_dir, now=NOW,
            )
    capture_file = next(capture_dir.glob("*.bytes"))
    original = capture_file.read_bytes()
    tampered = original.replace(b'"c":8.000', b'"c":9.000')
    assert tampered != original
    capture_file.write_bytes(tampered)
    with world.engine.connect() as conn:
        with pytest.raises(BjPriceRefusedError, match="captured_bytes_hash_mismatch"):
            upsert_bj_capture_price(
                conn, run_id, owner=GRANT.user_id, licence_id=GRANT.licence_id,
                code=CODE, day=DAY, capture_dir=capture_dir, now=NOW,
            )
    price_tamper = original.replace(b'"c":8.000', b'"c":9.000')
    capture_file.write_bytes(price_tamper)
    price_sha = hashlib.sha256(price_tamper).hexdigest()
    with world.engine.begin() as conn:
        changed = dict(run["stats"])
        changed["captured_sha256"] = price_sha
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(stats=changed))
    with world.engine.connect() as conn:
        with pytest.raises(BjPriceRefusedError, match="body_bytes_mismatch"):
            upsert_bj_capture_price(
                conn, run_id, owner=GRANT.user_id, licence_id=GRANT.licence_id,
                code=CODE, day=DAY, capture_dir=capture_dir, now=NOW,
            )
    wrong_security = original.replace(b'"t"', b'"dm":"000001.SZ","t"', 1)
    capture_file.write_bytes(wrong_security)
    wrong_sha = hashlib.sha256(wrong_security).hexdigest()
    with world.engine.begin() as conn:
        changed = dict(run["stats"])
        changed["captured_sha256"] = wrong_sha
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(stats=changed))
    with world.engine.connect() as conn:
        with pytest.raises(BjPriceRefusedError, match="identity_mismatch"):
            upsert_bj_capture_price(
                conn, run_id, owner=GRANT.user_id, licence_id=GRANT.licence_id,
                code=CODE, day=DAY, capture_dir=capture_dir, now=NOW,
            )
    capture_file.write_bytes(original)
    with world.engine.begin() as conn:
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(stats=run["stats"]))
    assert len(BarsResponse.model_validate(content).items) == 1


def test_cli_price_only_is_the_controlled_entry(c2_world, tmp_path, monkeypatch, redis_url):
    world = c2_world
    _run_id, _capture_dir, _run = _capture(world, tmp_path, monkeypatch, redis_url, write_price=True)
    with world.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(daily_bars)) == 1
        assert _bj_price_counts(conn, GRANT.licence_id, DAY, NOW) == (1, 0)


def test_suspended_capture_keeps_original_without_formal_price(c2_world, tmp_path, monkeypatch, redis_url):
    # Carried prices and nonzero raw volume/amount still cannot establish a trade.
    row = {"t": DAY.isoformat(), "sf": 1, "o": 8, "h": 8, "l": 8, "c": 8, "v": 1, "a": 8}
    raw = json.dumps([row]).encode()
    _, folder, run = _capture(
        c2_world, tmp_path, monkeypatch, redis_url, write_price=True, raw=raw, expected_exit=1,
    )
    assert (run["status"], run["error"]) == ("failed", "suspended_has_no_price_only_bar")
    stats = run["stats"]
    assert stats["settled"] == stats["captured"] == 1
    assert (folder / stats["capture_file"]).read_bytes() == raw
    with c2_world.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(daily_bars)) == 0
        assert _bj_price_counts(conn, GRANT.licence_id, DAY, NOW) == (0, 0)


def test_price_only_private_rejections_cover_fixed_failures():
    with pytest.raises(BjPriceRefusedError):
        _number(None, "o")
    with pytest.raises(BjPriceRefusedError):
        _number("bad", "o")
    with pytest.raises(BjPriceRefusedError):
        _number(0, "o")
    with pytest.raises(BjPriceRefusedError):
        _target_row(None, CODE, DAY)
    with pytest.raises(BjPriceRefusedError):
        _target_row([1], CODE, DAY)
    with pytest.raises(BjPriceRefusedError):
        _target_row([{"t": "bad"}], CODE, DAY)
    with pytest.raises(BjPriceRefusedError):
        _target_row([], CODE, DAY)
    with pytest.raises(BjPriceRefusedError):
        _prices({"sf": "bad"})


def test_price_only_upsert_rejects_non_bj_or_measured_inputs(c2_world):
    world = c2_world
    from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
    from decimal import Decimal
    with world.engine.connect() as conn:
        for bar in (
            DailyBar("600000.SH", DAY, "none", Decimal("1"), Decimal("1"),
                     Decimal("1"), Decimal("1"), None, None, None, False),
            DailyBar(CODE, DAY, "none", Decimal("1"), Decimal("1"),
                     Decimal("1"), Decimal("1"), None, Decimal("1"), None, False),
        ):
            with pytest.raises(ValueError):
                upsert_daily_bars(
                    conn, DailyBarsResult(bars=(bar,)), source="mairui",
                    licence_id=GRANT.licence_id, fetched_at=NOW, price_only=True,
                )
        with pytest.raises(ValueError):
            upsert_daily_bars(
                conn, DailyBarsResult(bars=()), source="fake",
                licence_id=GRANT.licence_id, fetched_at=NOW, price_only=True,
            )
