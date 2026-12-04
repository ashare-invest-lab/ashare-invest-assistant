import json
from pathlib import Path

import pytest
from app.cli import daily_bars_bj as bj
from app.config import Settings
from app.db.tables.licences import data_licence_events, mairui_egress_limits, user_data_licences
from app.db.tables.market import (
    daily_bars, master_snapshots, raw_payloads, securities, security_listing_status_history,
)
from app.ingest import daily_bars as fetcher
from app.ingest import daily_lists, egress, egress_limiter, runtime
from app.ingest.core import IngestCore
from app.ingest.upstream import Signal
from sqlalchemy import func, insert, select
from tests.backend.unit.test_daily_bars_consumer_c2 import DAY, GRANT, NOW, world as c2_world

CODES = [f"9209{i:02d}.BJ" for i in range(21)]


def test_capture_twenty_pages_only_raw_bytes(c2_world, redis_url, tmp_path, monkeypatch):
    assert fetcher.history_path("600000.SH") == "/hsstock/history/600000.SH/d/n/"
    with pytest.raises(fetcher.DailyHaltError):
        fetcher.history_path("920000.BJ")
    w = c2_world
    with w.engine.begin() as conn:
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        for table in (securities, master_snapshots, security_listing_status_history, raw_payloads,
                      user_data_licences, data_licence_events, mairui_egress_limits):
            table.create(conn)
        conn.execute(insert(user_data_licences).values(
            id=GRANT.licence_id, user_id=GRANT.user_id, seal_key_version=1,
            ciphertext=b"\x00", licence_hmac=b"\x00", status="active", tier="diamond"))
        for code in CODES:
            conn.execute(insert(securities).values(
                code=code, type="stock", name="synthetic", exchange="BJ",
                listing_status="listed", list_date=DAY))
    raw = b'[ { "t" : "2026-11-12", "o":8.00, "h":8.0, "l":8, "c":8.000, "pc":8, "v":1, "a":8, "sf":0 } ]\n'
    calls = []

    def send(**kwargs):
        before = kwargs.get("before_send")
        if before is not None:
            before()
        if raw is None:
            raise egress.EgressDenied("higher_priority_pending", until=NOW)
        calls.append(kwargs.get("path"))
        body = json.loads(raw)
        cb = kwargs.get("on_raw_response")
        if cb is not None:
            cb(raw)
        observer = kwargs.get("on_response")
        if observer is not None:
            observer(body)
        return egress.EgressResult(200, body, Signal.OK, [])

    monkeypatch.setattr(egress, "mairui_get", send)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: GRANT)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "synthetic-placeholder")
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 21)
    settings = Settings(_env_file=None, daily_bars_source="mairui", redis_url=redis_url,
                        ingest_paused_key="ingest:paused:synthetic-bj")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: IngestCore(
        cfg=settings.business.ingest.licences, engine=w.engine))
    monkeypatch.setattr(egress_limiter, "_clock", lambda _: NOW)
    stops = bj.StopPaths(*(tmp_path / name for name in ("STOP", "SHARED", "BJ", "D1")))
    argv = ["--start", DAY.isoformat(), "--end", DAY.isoformat(), "--codes", ",".join(CODES[:20]),
            "--tag", "BJ-SYNTHETIC", "--max-calls", "20", "--capture-only", str(tmp_path / "c")]
    def run(*extra):
        return bj.main(argv + list(extra), settings=settings, engine=w.engine, clock=lambda: NOW, stops=stops)

    rc = run()
    files = list((tmp_path / "c").glob("*.bytes"))
    assert rc == 0 and len(calls) == 20 and len(files) == 20
    assert all(path.read_bytes() == raw for path in files)
    with w.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(daily_bars)) == 0
    assert run() == 0 and len(calls) == 20
    next_page = ("--codes", CODES[-1], "--tag", "BJ-SYNTHETIC-NEXT")
    raw = None
    assert run(*next_page) == 0 and len(calls) == 20
    raw = b'[ { "echo" : "synthetic-placeholder" } ]'
    assert run(*next_page) == 1 and len(calls) == 21
    assert len(list((tmp_path / "c").glob("*.bytes"))) == 20
    for option, value in (("--max-calls", "21"), ("--page-days", "0"), ("--start", "bad"), ("--tag", "")):
        assert run(option, value) == 1
