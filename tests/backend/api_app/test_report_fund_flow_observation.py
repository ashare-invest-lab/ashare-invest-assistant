"""Capture one fictional window with the native CLI and read it in its owner's report."""

import datetime as dt
import hashlib
import json
import os
import uuid
from types import SimpleNamespace

from app.auth import deps
from app.cli.__main__ import COMMANDS
from app.db.tables.market import (
    daily_bars,
    quotes_snapshot,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import daily_reports
from app.ingest import daily_lists, egress
from app.ingest import fund_flow_raw as flow
from app.marketdata.daily_finality import final_at
from sqlalchemy import insert, select

from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    pg_engine as pg_engine,  # noqa: PLC0414 - pytest fixture
)
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner


def test_owned_report_reads_one_real_cli_capture(
    pg_engine,
    make_client,
    make_settings,
    backend,
    monkeypatch,
    tmp_path,
):
    start, end = dt.date(2025, 6, 2), dt.date(2025, 6, 27)
    interval = [start + dt.timedelta(days=i) for i in range(26)]
    sessions = [d for d in interval if d.weekday() < 5]
    code = "600001.SH"
    frozen = final_at(end) + dt.timedelta(minutes=20)
    now = frozen + dt.timedelta(hours=1)
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        other, foreign = seed_owner(conn)
        conn.execute(
            insert(securities).values(
                code=code, exchange="SH", type="stock", name="合成甲"
            )
        )
        conn.execute(
            insert(trading_calendar),
            [{"date": d, "is_open": d in sessions} for d in interval],
        )
        conn.execute(
            insert(daily_bars),
            [
                {
                    "code": code,
                    "trade_date": d,
                    "source": "mairui",
                    "source_licence_id": licence,
                    "is_suspended": 15 <= i < 19,
                    "open": 10,
                    "high": 11,
                    "low": 9,
                    "close": 10,
                    "volume": 0 if 15 <= i < 19 else 100,
                    "fetched_at": final_at(d),
                }
                for i, d in enumerate(sessions)
            ],
        )
        for index, source_licence in [(15, foreign), (16, licence)]:
            observed = final_at(sessions[index]) - dt.timedelta(hours=2)
            batch = uuid.uuid4()
            conn.execute(
                insert(ingest_request_log).values(
                    id=batch,
                    licence_id=source_licence,
                    endpoint_key="mairui.ssjy_all",
                    dataset="quotes_snapshot",
                    requested_at=observed,
                    finished_at=observed,
                    status="done",
                    http_status=200,
                    priority="P0",
                    requester="market.close",
                )
            )
            conn.execute(
                insert(quotes_snapshot).values(
                    code=code,
                    ts=observed,
                    fetched_at=observed,
                    source="mairui",
                    source_licence_id=source_licence,
                    batch_id=batch,
                    price=10,
                    amount=10,
                    volume=1,
                    is_suspended=None,
                    payload={"endpoint": "mairui.ssjy_all"},
                )
            )
        from app.marketdata import realtime_collect as rt

        def native_quote(index, minute, ledger=None, forgery=None):
            observed = final_at(sessions[index]) - dt.timedelta(hours=3, minutes=minute)
            batch = uuid.uuid4()
            payload = {
                "dm": code,
                "t": observed.isoformat(),
                "cje": "100.25",
                "p": "10.01",
            }
            rows, _ = rt._match_rows([code], [payload])
            row = rows[0] | {"fetched_at": observed, "source_licence_id": licence}
            if ledger:
                conn.execute(
                    insert(ingest_request_log).values(
                        id=batch,
                        licence_id=ledger[0],
                        endpoint_key=ledger[1],
                        dataset="quotes_snapshot",
                        requested_at=observed,
                        finished_at=observed,
                        status=ledger[2],
                        http_status=200 if ledger[2] == "done" else 503,
                        priority="P0",
                        requester="market.close",
                    )
                )
            if forgery:
                conn.execute(
                    insert(quotes_snapshot).values(
                        **(
                            row
                            | {
                                "batch_id": batch,
                                "content_fingerprint": rt._fingerprint(row),
                            }
                            | forgery
                        )
                    )
                )
            else:
                assert rt._write_rows(conn, [row], batch) == 1

        native_quote(
            15, 0, (foreign, "mairui.ssjy_all", "done"), {"payload": {}, "volume": 1}
        )
        native_quote(15, 1, (licence, "mairui.ssjy_all", "failed"))
        native_quote(15, 2, (licence, "another.endpoint", "done"))
        native_quote(17, 0, forgery={"payload": {}, "volume": 1})
        native_quote(17, 1, forgery={"content_fingerprint": "a" * 64})
        native_quote(18, 0)
        archive = {
            "date": str(end),
            "generated_at": frozen.isoformat(),
            "account_id": None,
            "market": {
                "regime": None,
                "regime_position_range": None,
                "breadth": None,
                "summary": [],
            },
            "account": None,
            "pending": {"plan_drafts": 0, "active_reasons": 0},
            "reconciliation": {
                "status": "not_imported",
                "as_of": None,
                "diff_count": 0,
                "important_count": 0,
            },
            "explanation": {
                "source": "template",
                "text": "合成归档",
                "llm_call_id": None,
            },
            "stocks": [
                {
                    "security_code": code,
                    "name": "合成甲",
                    "close": None,
                    "change_pct": None,
                    "data_status": "unavailable",
                    "max_risk_level": None,
                    "suggestion_id": None,
                    "suggestion": None,
                    "change_from_previous": None,
                    "change_fields": [],
                    "highlights": [],
                    "invalidation": [],
                    "next_watch": [],
                }
            ],
            "gaps": [],
            "evidence": [],
            "data_status": "unavailable",
            "data_as_of": None,
        }
        conn.execute(
            insert(daily_reports).values(
                user_id=owner,
                trade_date=end,
                generated_at=frozen,
                status="partial",
                gaps=[],
                body=archive,
                summary={},
            )
        )
    grant_path = tmp_path / "scope.json"
    grant_path.write_text(
        json.dumps(
            {
                "kind": flow.KIND,
                "user_id": str(owner),
                "licence_id": str(licence),
                "receipt_id": str(uuid.uuid4()),
                "start": str(start),
                "end": str(end),
                "codes": [code],
                "max_calls": 1,
                "not_before": frozen.isoformat(),
                "expires_at": (now + dt.timedelta(hours=2)).isoformat(),
            }
        )
    )
    grant_path.chmod(0o444)
    monkeypatch.setattr(flow, "AUTHORIZATION", grant_path)
    if os.getuid() != 0:
        monkeypatch.setattr(
            flow.daily_bars, "_receipt_permission_ok", lambda p: p == grant_path
        )
    raw = json.dumps(
        [
            {
                "t": str(d),
                "symbol": code,
                "zmbtdcje": "12345678901234567.0001",
                "zmbddcje": 0,
                "zmstdcje": "-1.25",
                "zmsddcje": None if i == 19 else 4,
            }
            for i, d in enumerate(sessions)
            if i < 15 or i == 19
        ]
    ).encode()
    calls = []

    def transport(path, secret, query, *, at_wire, on_raw_response, **kwargs):
        at_wire()
        calls.append(path)
        on_raw_response(raw)
        return 200, json.loads(raw)

    cfg = make_settings(redis_url=None)
    monkeypatch.setattr(egress, "get_settings", lambda: cfg)
    monkeypatch.setattr(egress, "_https_get", transport)
    monkeypatch.setitem(egress.mairui_get.__kwdefaults__, "transport", transport)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture-credential")
    command = COMMANDS["fund-flow-raw"]
    for _ in range(2):
        assert (
            command(
                ["capture", "--code", code],
                engine=pg_engine,
                settings=cfg,
                clock=lambda: now,
            )
            == 0
        )
    assert len(calls) == 1
    grant_path.unlink()  # the API verifies settled transport without installing acquisition authority
    app = backend.main.create_app(cfg)
    identity = SimpleNamespace(user_id=owner)
    monkeypatch.setitem(app.dependency_overrides, deps.current_auth, lambda: identity)
    monkeypatch.setitem(app.dependency_overrides, deps.get_engine, lambda: pg_engine)
    client = make_client(app=app)
    url = f"/api/v1/daily-reports/{end}/fund-flow-observation"
    query = {"viewer_id": str(owner), "generated_at": frozen.isoformat(), "code": code}
    response = client.get(url, params=query)
    assert response.status_code == 200, response.text
    archived = client.get(f"/api/v1/daily-reports/{end}")
    assert archived.status_code == 200, archived.text
    result = response.json()
    assert result["status"] == "received" and len(result["days"]) == 20
    assert result["source"]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert dt.datetime.fromisoformat(result["source"]["received_at"]) == now
    assert result["days"][0]["values"] == {
        "zmbtdcje": "12345678901234567.0001",
        "zmbddcje": "0",
        "zmstdcje": "-1.25",
        "zmsddcje": "4",
    }
    assert (
        result["days"][15]["bar"] == "suspended" and result["days"][15]["values"] == {}
    )
    assert [d["bar"] for d in result["days"][15:19]] == [
        "suspended",
        "disputed",
        "suspended",
        "disputed",
    ]
    assert (
        result["complete_valid_days"] == 15 and result["traded_days_missing_flow"] == 3
    )
    assert client.get(url, params=query | {"code": "000001.SZ"}).status_code == 404
    identity.user_id = other
    assert client.get(url, params=query).status_code == 404
    assert client.get(url, params=query | {"viewer_id": str(other)}).status_code == 404
    with pg_engine.connect() as conn:
        assert conn.scalar(select(daily_reports.c.body)) == archive
