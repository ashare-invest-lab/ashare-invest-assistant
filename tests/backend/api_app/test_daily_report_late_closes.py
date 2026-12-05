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
    (Decimal("1"), "1.0000", "unavailable_parser"),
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
        if unit_scope == "unavailable_parser":
            from app.marketdata import daily_amount_unit
            parser_sha = None
            monkeypatch.setattr(daily_amount_unit, "parser_sha256", lambda: None)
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


def test_report_freezes_owned_market_close_after_network_pause(
    pg_engine, backend, make_client, make_settings, monkeypatch,
):
    from app.db.tables.licences import user_data_licences
    from app.db.tables.market import quotes_snapshot, securities, trading_calendar
    from app.db.tables.users import users
    from app.ingest.egress import Signal, _persist_pause
    from app.reports.market_close import freeze
    from app.reports.service import build
    from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_security

    close = FROZEN.replace(hour=7, minute=0, second=0)
    request = close + dt.timedelta(minutes=30)
    finish = request + dt.timedelta(seconds=2)
    pause = finish + dt.timedelta(seconds=1)
    resume = pause + dt.timedelta(minutes=3)
    code = "999921.SH"
    batch = uuid4()
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        peer, _ = seed_owner(conn)
        conn.execute(users.update().values(created_at=close, reviewed_at=close))
        conn.execute(user_data_licences.update().values(created_at=close, status_changed_at=close))
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        seed_security(conn, code, "stock")
        conn.execute(securities.update().values(updated_at=close, master_as_of=close, list_date=DAY))
        receipt = dict(
            licence_id=licence, requester="market.close", requested_at=request,
            priority="P0", endpoint_key="mairui.ssjy_all", dataset="quotes_snapshot",
            status="done", finished_at=finish, http_status=200, symbols_count=1,
        )
        conn.execute(insert(ingest_request_log).values(id=batch, **receipt))
        conn.execute(insert(quotes_snapshot).values(
            code=code, ts=close, fetched_at=finish, batch_id=batch, price=12,
            source="mairui", source_licence_id=licence, pct_change=1, volume=100, amount=1200,
            payload={"endpoint": "mairui.ssjy_all", "shares_per_unit": "1"},
        ))

    state = SimpleNamespace(paused_until=None, backoff_until=resume)
    _persist_pause(pg_engine, SimpleNamespace(state=lambda _: state), licence, owner, Signal.NETWORK, pause)
    with pg_engine.begin() as conn:
        assert freeze(conn, owner, DAY, resume - dt.timedelta(microseconds=1)) is None
        assert freeze(conn, peer, DAY, FROZEN) is None
        update_receipt = ingest_request_log.update().where(ingest_request_log.c.id == batch)
        for dataset in (None, "daily_bars"):
            with conn.begin_nested() as scratch:
                conn.execute(update_receipt.values(dataset=dataset))
                assert freeze(conn, owner, DAY, FROZEN) is None
                scratch.rollback()
        for dataset in ("quotes_snapshot", None):
            with conn.begin_nested() as scratch:
                conflict = receipt | {"dataset": dataset}
                conn.execute(insert(ingest_request_log).values(id=uuid4(), **conflict))
                assert freeze(conn, owner, DAY, FROZEN) is None
                scratch.rollback()
        with conn.begin_nested() as scratch:
            conn.execute(insert(user_data_licence_holds).values(user_id=owner))
            assert freeze(conn, owner, DAY, FROZEN) is None
            scratch.rollback()
        with conn.begin_nested() as scratch:
            conn.execute(user_data_licences.update().where(user_data_licences.c.id == licence).values(
                status_changed_at=pause,
            ))
            assert freeze(conn, owner, DAY, FROZEN) is None
            scratch.rollback()
        build(conn, owner, DAY, FROZEN)

    digest = archive_hash(pg_engine)
    identity = SimpleNamespace(user_id=owner)
    app = backend.main.create_app(make_settings())
    monkeypatch.setitem(app.dependency_overrides, deps.current_auth, lambda: identity)
    monkeypatch.setitem(app.dependency_overrides, deps.get_engine, lambda: pg_engine)
    client = make_client(app=app)
    url = f"/api/v1/daily-reports/{DAY}"
    response = client.get(url)
    assert response.status_code == 200, response.text
    market = response.json()["market"]
    assert market["summary"]
    assert market["basis"]["observed"] == 1
    identity.user_id = peer
    assert client.get(url).status_code == 404
    assert archive_hash(pg_engine) == digest


def test_late_market_close_uses_the_historical_requested_pool(
    pg_engine, backend, make_client, make_settings, monkeypatch,
):
    from app.db.tables.licences import user_data_licences
    from app.db.tables.market import quotes_snapshot, trading_calendar
    from app.db.tables.ops import ingest_request_log
    from app.db.tables.users import users

    quote_time = FROZEN.replace(hour=7, minute=0, second=0)
    request = RECEIVED - dt.timedelta(seconds=2)
    finish = RECEIVED + dt.timedelta(seconds=1)
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        peer, other = seed_owner(conn)
        conn.execute(users.update().values(created_at=quote_time, reviewed_at=quote_time))
        conn.execute(user_data_licences.update().values(created_at=quote_time, status_changed_at=quote_time))
        # A cooldown recorded after receipt has already expired at viewing time.
        conn.execute(user_data_licences.update().where(user_data_licences.c.id == licence).values(
            paused_until=finish + dt.timedelta(minutes=10)))
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        conn.execute(insert(daily_reports).values(user_id=owner, trade_date=DAY, generated_at=FROZEN,
                     status="partial", body={}, summary={}, gaps=[]))
        def batch(lic, requester):
            rid = uuid4()
            conn.execute(insert(ingest_request_log).values(
                id=rid, licence_id=lic, requester=requester, requested_at=request, priority="P0",
                endpoint_key="mairui.ssjy_all", dataset="quotes_snapshot", symbols_count=3,
                status="done", finished_at=finish,
                http_status=200,
            ))
            return rid

        def quote(rid, lic, code, **overrides):
            values=dict(code=code, source="mairui", source_licence_id=lic, batch_id=rid, ts=quote_time,
                        fetched_at=RECEIVED, price=10, volume=100, amount=1000, pct_change=1,
                        payload={"endpoint":"mairui.ssjy_all","shares_per_unit":"1"})
            conn.execute(insert(quotes_snapshot).values(values | overrides))

        rid = batch(licence, "market.close")
        quote(rid, licence, "999991.SH")
        quote(rid, licence, "999992.BJ", pct_change=-1)
        quote(batch(other, "market.close"), other, "999993.SZ")
        quote(batch(licence, "market.intraday"), licence, "999994.SH")
    identity = SimpleNamespace(user_id=owner)
    app = backend.main.create_app(make_settings())
    monkeypatch.setitem(app.dependency_overrides, deps.current_auth, lambda: identity)
    monkeypatch.setitem(app.dependency_overrides, deps.get_engine, lambda: pg_engine)
    client = make_client(app=app)
    url = f"/api/v1/daily-reports/{DAY}/late-market-observation"
    query = {"generated_at": FROZEN.isoformat(), "viewer_id": str(owner)}
    digest = archive_hash(pg_engine)
    response = client.get(url, params=query)
    assert response.status_code == 200, response.text
    obs = response.json()
    assert [obs[k] for k in ("requested","observed","trading","up","flat","down")] == [3,2,2,1,0,1]
    assert dt.datetime.fromisoformat(obs["first_quote_at"]) == quote_time
    assert dt.datetime.fromisoformat(obs["fetched_at"]) == RECEIVED
    assert dt.datetime.fromisoformat(obs["finished_at"]) == finish
    identity.user_id = peer
    assert client.get(url, params=query).status_code == 404
    identity.user_id = owner
    with pg_engine.begin() as conn:
        conn.execute(ingest_request_log.update().where(ingest_request_log.c.id == rid).values(
            dataset="daily_bars"))
    assert client.get(url, params=query).json() is None
    midnight = quote_time.replace(hour=16)
    with pg_engine.begin() as conn:
        conn.execute(ingest_request_log.update().where(ingest_request_log.c.id == rid).values(
            dataset="quotes_snapshot", finished_at=midnight + dt.timedelta(seconds=1)))
        conn.execute(quotes_snapshot.update().where(quotes_snapshot.c.batch_id == rid).values(
            fetched_at=midnight))
    assert client.get(url, params=query).json() is None
    with pg_engine.begin() as conn:
        conn.execute(quotes_snapshot.update().where(quotes_snapshot.c.batch_id == rid).values(
            fetched_at=midnight - dt.timedelta(microseconds=1)))
    confirmed = client.get(url, params=query).json()
    assert dt.datetime.fromisoformat(confirmed["finished_at"]) == midnight + dt.timedelta(seconds=1)
    with pg_engine.begin() as conn:
        conn.execute(ingest_request_log.update().where(ingest_request_log.c.id == rid).values(
            finished_at=dt.datetime.now(dt.UTC) + dt.timedelta(days=1)))
    assert client.get(url, params=query).json() is None
    assert archive_hash(pg_engine) == digest
