"""HTTP reads over fictional rows in a freshly migrated disposable PostgreSQL database."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import insert, select

from app.auth import deps
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_holds
from app.db.tables.market import daily_bars
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import daily_reports, pipeline_runs
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import pg_engine as pg_engine
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner

DAY = dt.date(2025, 6, 6)
FROZEN = dt.datetime.combine(DAY, dt.time(9, 30, 4), dt.UTC)
RECEIVED = FROZEN + dt.timedelta(hours=1)


def archive_hash(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            select(daily_reports.c.body, daily_reports.c.gaps, daily_reports.c.summary,
                   daily_reports.c.revision).order_by(daily_reports.c.revision)
        ).mappings()
        return hashlib.sha256(json.dumps([dict(r) for r in rows], sort_keys=True).encode()).digest()


@pytest.mark.parametrize(("amount", "expected", "unit_scope"), [
    (Decimal("1234.5678"), "1234.5678", "verified"), (Decimal("0"), "0.0000", "wrong_parser"),
    (Decimal("1"), "1.0000", "future_proof"), (Decimal("1"), "1.0000", "wrong_market"),
    (Decimal("1"), "1.0000", "paid_empty"),
    (Decimal("1"), "1.0000", "other_target_empty"),
    (Decimal("1"), "1.0000", "no_writes"),
    (None, None, None), (Decimal("-1"), None, None),
])
def test_formal_late_closes_are_an_owner_scoped_read_only_supplement(
    pg_engine, backend, make_client, make_settings, monkeypatch, tmp_path, amount, expected, unit_scope,
):
    codes = [f"99{i:04d}.SH" for i in range(14)]
    stocks = [
        dict(security_code=code, name="合成证券", close=None, change_pct=None,
             data_status="unavailable", max_risk_level=None, suggestion_id=None, suggestion=None,
             change_from_previous=None, change_fields=[], highlights=[], invalidation=[], next_watch=[])
        for code in codes[:-1]
    ]
    stocks[-1]["change_from_previous"] = "removed"
    stocks[-2]["close"] = "8.00"
    gaps = [{"key": "account.pnl_day", "reason": "no_source", "message": "合成归档缺口"}]
    body = dict(date=DAY.isoformat(), generated_at=FROZEN.isoformat(), account_id=None,
                account=None, market=dict(regime=None, regime_position_range=None, breadth=None, summary=[]),
                reconciliation=dict(status="not_imported", as_of=None, diff_count=0, important_count=0),
                pending=dict(plan_drafts=0, active_reasons=0), stocks=stocks, evidence=[], gaps=gaps,
                explanation=dict(source="template", text="合成日报", llm_call_id=None),
                data_as_of=None, data_status="unavailable")
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        other, other_licence = seed_owner(conn)
        conn.execute(insert(daily_reports).values(
            user_id=owner, trade_date=DAY, status="partial", summary={"input_hash": "synthetic"},
            body=body, gaps=gaps, generated_at=FROZEN,
        ))
        bar = dict(trade_date=DAY, fetched_at=RECEIVED, adj_type="none", source="mairui",
                   source_licence_id=licence, is_suspended=False, open=10, high=12, low=8, close=11)
        invalid = [
            {"fetched_at": FROZEN}, {"fetched_at": FROZEN - dt.timedelta(seconds=3)},
            {"source_licence_id": other_licence}, {"adj_type": "qfq"}, {"is_suspended": True},
            {"source": "tdx_local", "source_licence_id": None},
            {"trade_date": DAY - dt.timedelta(days=1)}, {"open": None},
            {"fetched_at": dt.datetime.now(dt.UTC) + dt.timedelta(days=1)}, {"close": 0},
            {}, {}, {},  # priced card, removed card, stock outside the archive
        ]
        # Fictional isolated-DB fixtures only, never an application writer.
        for code, override in zip(codes[1:], invalid, strict=True):
            conn.execute(insert(daily_bars).values(bar | {"code": code} | override))

    identity = SimpleNamespace(user_id=owner)
    app = backend.main.create_app(make_settings())
    monkeypatch.setitem(app.dependency_overrides, deps.current_auth, lambda: identity)
    monkeypatch.setitem(app.dependency_overrides, deps.get_engine, lambda: pg_engine)
    client = make_client(app=app)
    report_url = f"/api/v1/daily-reports/{DAY}"
    path = report_url + "/late-closes"
    query = {"viewer_id": str(owner), "generated_at": FROZEN.isoformat()}
    frozen_hash = archive_hash(pg_engine)
    archived = client.get(report_url)
    assert archived.status_code == 200, archived.text
    empty = client.get(path, params=query)
    assert empty.status_code == 200, empty.text
    assert empty.json()["licence_available"] and empty.json()["items"] == []
    with pg_engine.begin() as conn:
        conn.execute(insert(daily_bars).values(bar | {"code": codes[0], "amount": amount}))
        if unit_scope:
            run_id, item_id = uuid4(), uuid4()
            stats = {"fetched_at": RECEIVED.isoformat(), "inserted": int(unit_scope != "no_writes")}
            if unit_scope in {"paid_empty", "other_target_empty"}:
                stats["target_results"] = [{
                    "code": codes[0] if unit_scope == "paid_empty" else codes[1],
                    "trade_date": DAY.isoformat(), "missing_reason": "empty_response",
                }]
            conn.execute(insert(pipeline_runs).values(
                id=run_id, kind="daily_batch", run_date=DAY, step="daily_bars.fetch",
                status="partial" if "target_results" in stats else "ok",
                started_at=RECEIVED - dt.timedelta(seconds=2), finished_at=RECEIVED,
                stats=stats,
            ))
            conn.execute(insert(outbox).values(
                id=item_id, pipeline_run_id=run_id, user_id=owner, source_licence_id=licence,
                receipt_id=uuid4(), receipt_digest="0" * 64, kind="mairui_daily_bars",
                idempotency_key=str(item_id), trade_date=DAY, batch_kind="daily", batch_seq=0,
                status="done",
            ))
            conn.execute(insert(ingest_request_log).values(
                id=uuid4(), priority="P0", requester="ingest", licence_id=licence,
                dataset="daily_bars", endpoint_key="daily_bars.history", symbols_count=1,
                dedup_key=f"transport:{item_id}:{codes[0]}:{DAY}:{DAY}:{uuid4()}",
                status="done", http_status=200, requested_at=RECEIVED - dt.timedelta(seconds=2),
                finished_at=RECEIVED - dt.timedelta(seconds=1),
            ))
    verified_at = RECEIVED + dt.timedelta(minutes=1)
    if unit_scope:
        from app.ingest import daily_bars as native
        from pathlib import Path

        parser_sha = hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest()
        catalogue = tmp_path / "daily-amount-unit.json"
        catalogue.write_text(json.dumps({
            "source": "mairui", "endpoint": "/hsstock/history/{code}/d/n", "field": "a",
            "markets": ["SZ"] if unit_scope == "wrong_market" else ["SH", "SZ"],
            "unit": "CNY", "multiplier": 1,
            "parser_sha256": "0" * 64 if unit_scope == "wrong_parser" else parser_sha,
            "verified_at": (dt.datetime.now(dt.UTC) + dt.timedelta(days=1)
                            if unit_scope == "future_proof" else verified_at).isoformat(),
            "received_from": FROZEN.isoformat(), "evidence_sha256": "1" * 64,
        }), encoding="utf-8")
        monkeypatch.setenv("DAILY_AMOUNT_UNIT_EVIDENCE", str(catalogue))
    result = client.get(path, params=query)
    assert result.status_code == 200, result.text
    item, = result.json()["items"]
    assert item["security_code"] == codes[0] and item["close"] == "11.0000"
    assert item["amount"] == expected
    assert dt.datetime.fromisoformat(item["fetched_at"]) == RECEIVED
    expected_proof = unit_scope in {"verified", "other_target_empty"}
    assert len(result.json()["amount_items"]) == int(expected_proof)
    if expected_proof:
        amount_item, = result.json()["amount_items"]
        assert amount_item["amount"] == expected and amount_item["unit"] == "CNY"
        assert dt.datetime.fromisoformat(amount_item["verified_at"]) == verified_at
    assert client.get(path, params=query | {"account_id": str(uuid4())}).status_code == 404
    assert client.get(path, params=query | {"generated_at": RECEIVED.isoformat()}).status_code == 404
    identity.user_id = other
    assert client.get(path, params=query).status_code == 404
    assert client.get(path, params=query | {"viewer_id": str(other)}).status_code == 404
    identity.user_id = owner
    with pg_engine.begin() as conn:
        conn.execute(insert(user_data_licence_holds).values(user_id=owner))
    blocked = client.get(path, params=query)
    assert blocked.status_code == 200, blocked.text
    assert not blocked.json()["licence_available"] and blocked.json()["items"] == []
    assert client.get(report_url).json() == archived.json()
    assert archive_hash(pg_engine) == frozen_hash
