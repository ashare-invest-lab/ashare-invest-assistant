"""HTTP reads over fictional rows in a freshly migrated disposable PostgreSQL database."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import insert, select

from app.auth import deps
from app.db.tables.licences import user_data_licence_holds
from app.db.tables.market import daily_bars
from app.db.tables.realtime import daily_reports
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


def test_formal_late_closes_are_an_owner_scoped_read_only_supplement(
    pg_engine, backend, make_client, make_settings, monkeypatch,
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
        conn.execute(insert(daily_bars).values(bar | {"code": codes[0]}))
    result = client.get(path, params=query)
    assert result.status_code == 200, result.text
    item, = result.json()["items"]
    assert item["security_code"] == codes[0] and item["close"] == "11.0000"
    assert dt.datetime.fromisoformat(item["fetched_at"]) == RECEIVED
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
