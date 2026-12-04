import datetime as dt
import json
from app.cli import daily_bars_bj as cli
from app.config import Settings
from app.ingest import egress
from app.ingest import daily_bars as fetcher
from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401
from tests.backend.unit.test_daily_bars_bj import (
    D1, FIRST, TAG, bj_world_with_real_gate,
)

def test_capture_only_writes_raw_bytes_without_market_projection(
    bj_world_with_real_gate, redis_url, tmp_path, monkeypatch,
):
    world = bj_world_with_real_gate
    # Non-empty fake 200 response; body bytes are what the capture must preserve.
    path = fetcher.bj_history_path(FIRST, "n")
    query = f"?st={D1:%Y%m%d}&et={D1:%Y%m%d}"
    raw = b'[ { "t" : "2025-12-31", "o":8.00, "h":8.0, "l":8, "c":8.000, "pc":8, "v":1, "a":8, "sf":0 } ]\n'
    body = json.loads(raw)
    world.responses[path, query] = (200, body)
    world.responses[fetcher.bj_history_path(FIRST, "b"), query] = (200, body)
    current = egress.mairui_get
    calls = []
    def capture(**kwargs):
        calls.append((kwargs.get("path"), kwargs.get("query")))
        cb = kwargs.get("on_raw_response")
        if cb is not None:
            cb(raw)
        return current(**kwargs)
    monkeypatch.setattr(egress, "mairui_get", capture)
    out = tmp_path / "capture2"
    settings = Settings(_env_file=None, daily_bars_source="mairui", redis_url=redis_url,
                        ingest_paused_key="ingest:paused:synthetic-bj")
    rc = cli.main([
        "--start", str(D1), "--end", str(D1), "--codes", FIRST,
        "--tag", TAG, "--max-calls", "2", "--capture-only", str(out),
    ], settings=settings, engine=world.engine, clock=lambda: world.clock, stops=world.stops)
    files = list(out.glob("*.bytes"))
    assert rc == 0 and len(calls) == 1 and len(files) == 1
    assert files[0].read_bytes() == raw
    assert out.stat().st_mode & 0o777 == 0o700
    assert files[0].stat().st_mode & 0o777 == 0o600
    with world.engine.connect() as conn:
        from sqlalchemy import func, select
        from app.db.tables.market import daily_bars, raw_payloads
        assert conn.scalar(select(func.count()).select_from(daily_bars)) == 0
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 1
        from app.ingest import daily_bars_bj as bj
        page = bj.Page(FIRST, "n", (D1,), D1)
        assert bj.previously_attempted(conn, page, world.grant.licence_id) is True
        later = bj.Page(FIRST, "n", (D1 + dt.timedelta(days=1),), D1 + dt.timedelta(days=1))
        assert bj.previously_attempted(conn, later, world.grant.licence_id) is False
    rc = cli.main([
        "--start", str(D1), "--end", str(D1), "--codes", FIRST,
        "--tag", TAG, "--max-calls", "21", "--capture-only", str(tmp_path / "too-big"),
    ], settings=settings, engine=world.engine, clock=lambda: world.clock, stops=world.stops)
    assert rc == 1 and len(calls) == 1 and not list((tmp_path / "too-big").glob("*.bytes"))
