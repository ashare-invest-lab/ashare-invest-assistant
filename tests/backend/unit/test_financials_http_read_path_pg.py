"""The formal financials GET along the original entry (0300 read step 3).

Disposable loopback PostgreSQL migrated by Alembic; fictional users and licences, a fictional
issuer, the fictitious codes 999991.SH to 999995.SH and made-up amounts. The evidence is recorded
through the product entry ``record_income_receipt``: the same user and licence obtained last
year's report in 2024 and this year's in 2025. The request dates lie in the past, so the route's
own clock never moves a cutoff ahead of the evidence.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.v1 import security_financials
from app.auth import deps
from app.common.errors import install_exception_handlers
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    securities,
    security_code_history,
    trading_calendar,
)
from app.db.tables.users import users
from app.marketdata import financial_report_receipts as receipts
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

UTC = dt.UTC
MINUTE = dt.timedelta(minutes=1)
STOCK, ETF, INDEX, RENAMED, OLD = (f"99999{n}.SH" for n in range(1, 6))
THIS, LAST = dt.date(2025, 9, 30), dt.date(2024, 9, 30)
DISCLOSED, LAST_DISCLOSED = dt.date(2025, 10, 28), dt.date(2024, 10, 29)
THIS_DAY, LAST_DAY = dt.date(2025, 10, 29), dt.date(2024, 10, 30)
READY, BETWEEN, BEFORE = "2025-11-30", "2025-06-01", "2024-10-01"
PATH = f"/api/v1/securities/{STOCK}/financials"
A, B, C, D, E = (uuid.UUID(int=3000 + n) for n in range(1, 6))
LICENCE_A, LICENCE_B, LICENCE_C, LICENCE_D = (uuid.UUID(int=3100 + n) for n in range(1, 5))


def _times(day: dt.date, hour: int = 2) -> dict[str, dt.datetime]:
    requested = dt.datetime.combine(day, dt.time(hour), tzinfo=UTC)
    return {
        "requested_at": requested,
        "received_at": requested + MINUTE,
        "ingested_at": requested + 6 * MINUTE,
    }


def _response(*rows: tuple[dt.date, dt.date, str]) -> bytes:
    return json.dumps([
        {"jzrq": period.isoformat(), "plrq": announce.isoformat(), "gsmgsyzzdjlr": profit}
        for period, announce, profit in rows
    ]).encode("utf-8")


@pytest.fixture
def world(isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    with isolated_pg.begin() as conn:
        conn.execute(users.insert().values([
            {"id": uid, "username": f"fictional_{uid.int}", "role": "user", "status": "approved",
             "password_hash": "unused"}
            for uid in (A, B, C, D, E)
        ]))
        # A and B hold evidence, C holds an active licence and no evidence, D an invalid licence,
        # E no licence at all.
        conn.execute(user_data_licences.insert().values([
            {"id": lid, "user_id": uid, "status": status, "tier": "free", "seal_key_version": 1,
             "ciphertext": b"", "licence_hmac": bytes([lid.int % 256])}
            for lid, uid, status in (
                (LICENCE_A, A, "active"), (LICENCE_B, B, "active"), (LICENCE_C, C, "active"),
                (LICENCE_D, D, "invalid"),
            )
        ]))
        conn.execute(securities.insert().values([
            {"code": code, "type": kind, "name": f"fictional {code}", "exchange": "SH",
             "listing_status": "listed", "master_as_of": dt.datetime(2025, 11, 30, 4, tzinfo=UTC)}
            for code, kind in ((STOCK, "stock"), (ETF, "etf"), (INDEX, "index"), (RENAMED, "stock"))
        ]))
        conn.execute(security_code_history.insert().values(
            code=RENAMED, old_code=OLD, valid_from=dt.date(2025, 1, 1), source="bse_code_map"
        ))
        day = dt.date(2024, 9, 1)
        rows = []
        while day <= dt.date(2025, 11, 30):
            rows.append({"date": day, "is_open": day.weekday() < 5})
            day += dt.timedelta(days=1)
        conn.execute(trading_calendar.insert().values(rows))
        # Last year's report was obtained in 2024; this year's arrived with a later response.
        for licence, profit in ((LICENCE_A, "80"), (LICENCE_B, "180")):
            receipts.record_income_receipt(
                conn, licence_id=licence, code=STOCK,
                body=_response((LAST, LAST_DISCLOSED, profit)), **_times(LAST_DAY),
            )
        receipts.record_income_receipt(
            conn, licence_id=LICENCE_A, code=STOCK,
            body=_response((THIS, DISCLOSED, "100"), (LAST, LAST_DISCLOSED, "80")),
            **_times(THIS_DAY),
        )
        receipts.record_income_receipt(
            conn, licence_id=LICENCE_B, code=STOCK,
            body=_response((THIS, DISCLOSED, "999")), **_times(THIS_DAY, 3),
        )
    # The same fictional session wiring the B-05 harness uses; auth is not what is measured.
    from app.auth.sessions import SESSION_COOKIE, Session

    sessions = {
        str(uid): Session("synthetic", str(uid), "synthetic", "2025-11-30T08:00:00+00:00")
        for uid in (A, B, C, D, E)
    }
    store = SimpleNamespace(get=sessions.get, delete=lambda session: None, revoke_user=lambda user: None)
    people = {uid: SimpleNamespace(id=uid, status="approved", role="user") for uid in (A, B, C, D, E)}
    monkeypatch.setattr(deps, "load_user", lambda _engine, uid: people.get(uuid.UUID(str(uid))))
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(security_financials.router, prefix="/api/v1")
    app.dependency_overrides[deps.get_engine] = lambda: isolated_pg
    app.dependency_overrides[deps.get_session_store] = lambda: store
    state = SimpleNamespace(engine=isolated_pg, cookie=SESSION_COOKIE)
    with TestClient(app) as client:
        state.client = client
        yield state


def _get(world: SimpleNamespace, who: uuid.UUID, path: str = PATH, **params: str) -> dict[str, Any]:
    world.client.cookies.set(world.cookie, str(who))
    response = world.client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _values(body: dict[str, Any]) -> list[tuple[str, str | None, str | None]]:
    return [(item["period_end"], item["net_profit"], item["net_profit_yoy_pct"]) for item in body["items"]]


def test_the_same_user_reads_both_parent_net_profits(world: SimpleNamespace) -> None:
    body = _get(world, A, as_of=READY, limit="40")
    assert _values(body) == [
        (THIS.isoformat(), "100", "25"),
        (LAST.isoformat(), "80", None),
    ]
    assert (body["security_code"], body["name"]) == (STOCK, f"fictional {STOCK}")
    [this, last] = body["items"]
    assert (this["announce_date"], this["available_from"], this["is_restated"]) == (
        DISCLOSED.isoformat(), dt.date(2025, 10, 29).isoformat(), False,
    )
    assert (last["announce_date"], last["available_from"], last["is_restated"]) == (
        LAST_DISCLOSED.isoformat(), dt.date(2024, 10, 30).isoformat(), False,
    )
    # Only the parent net profit has a qualified number; every other field is named as missing.
    missing = [gap["key"] for gap in body["gaps"]]
    assert missing == [
        key
        for key in (
            f"financials.{period}.{field}"
            for period in (THIS, LAST)
            for field in (
                "revenue", "revenue_yoy_pct", "net_profit_yoy_pct", "deducted_net_profit", "eps",
                "bvps", "roe_pct", "gross_margin_pct", "debt_ratio_pct", "operating_cash_flow",
            )
        )
        # This year's figure is derived from last year's visible version, so it is no gap.
        if key != f"financials.{THIS}.net_profit_yoy_pct"
    ]
    assert {gap["reason"] for gap in body["gaps"]} == {"no_source"}
    assert body["data_status"] == "partial"
    # The reused reader stamps a read with the earliest moment at which one of its items
    # became readable (#643 ``_with_items``); whether that is the fitting "data as of" is left
    # to the duty lead and is not changed here.
    assert body["data_as_of"] == _times(LAST_DAY)["ingested_at"].isoformat()
    assert body["sources"] == [
        {"provider": "mairui", "endpoint": None, "fetched_at": _times(THIS_DAY)["received_at"].isoformat()}
    ]
    assert "licence" not in json.dumps(body) and "version" not in json.dumps(body)


def test_the_cutoff_decides_which_values_were_obtained(world: SimpleNamespace) -> None:
    # Between the two responses only last year's value existed under this licence.
    between = _get(world, A, as_of=BETWEEN)
    assert _values(between) == [(LAST.isoformat(), "80", None)]
    assert between["sources"][0]["fetched_at"] == _times(LAST_DAY)["received_at"].isoformat()
    # Before the first receipt was committed the dataset had no source for this owner.
    none = _get(world, A, as_of=BEFORE)
    assert (none["items"], none["sources"], none["data_as_of"]) == ([], [], None)
    assert none["data_status"] == "unavailable"
    assert [(gap["key"], gap["reason"]) for gap in none["gaps"]] == [("financials", "no_source")]
    # Without a cutoff the route reads as of now, which is after all the evidence.
    assert _values(_get(world, A))[:1] == [(THIS.isoformat(), "100", "25")]
    assert _values(_get(world, A, as_of=READY, limit="1")) == [(THIS.isoformat(), "100", "25")]


def test_another_user_reads_only_that_user_s_own_rows(world: SimpleNamespace) -> None:
    assert _values(_get(world, B, as_of=READY)) == [
        (THIS.isoformat(), "999", "455"),
        (LAST.isoformat(), "180", None),
    ]
    stranger = _get(world, C, as_of=READY)
    assert (stranger["items"], stranger["data_status"]) == ([], "unavailable")
    assert [(gap["key"], gap["reason"], gap["message"]) for gap in stranger["gaps"]] == [
        ("financials", "no_source", "本人证书下此数据集尚无可用来源")
    ]
    for uid in (D, E):
        withdrawn = _get(world, uid, as_of=READY)
        assert (withdrawn["items"], withdrawn["sources"]) == ([], [])
        assert [(gap["reason"], gap["message"]) for gap in withdrawn["gaps"]] == [
            ("data_licence_unavailable", "本人数据证书不可用")
        ]


def test_securities_without_this_dataset_are_refused_not_served(world: SimpleNamespace) -> None:
    assert _get(world, A, f"/api/v1/securities/{ETF}/financials", as_of=READY)["gaps"][0]["reason"] == "not_applicable"
    assert _get(world, A, f"/api/v1/securities/{INDEX}/financials", as_of=READY)["gaps"][0]["reason"] == "no_source"
    # An old code that is not a security of its own is refused, naming the code it became.
    world.client.cookies.set(world.cookie, str(A))
    response = world.client.get(f"/api/v1/securities/{OLD}/financials", params={"as_of": READY})
    assert response.status_code == 404
    assert RENAMED in response.text
    # Without that record the same code is simply unknown.
    with world.engine.begin() as conn:
        conn.execute(delete(security_code_history).where(security_code_history.c.code == RENAMED))
    response = world.client.get(f"/api/v1/securities/{OLD}/financials", params={"as_of": READY})
    assert response.status_code == 404
    assert RENAMED not in response.text
