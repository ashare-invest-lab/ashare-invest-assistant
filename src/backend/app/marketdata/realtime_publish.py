"""Publish owner-scoped realtime quote snapshots to the SSE transport."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from decimal import InvalidOperation
from types import SimpleNamespace
from typing import Any

import redis
from sqlalchemy import Engine, select

from app.aggregates.market_overview import BEIJING, _change_pct_text, _decimal
from app.config import Settings
from app.db.tables.market import quotes_snapshot, securities
from app.marketdata.daily_snapshot import active_licence_id
from app.notify.transport import publish
from app.schemas.enums import SecurityType

log = logging.getLogger("app.marketdata.realtime_publish")


def _value(item: object, name: str) -> object | None:
    return getattr(item, name, None)


def _quote_time(value: object) -> tuple[dt.datetime, str] | None:
    if isinstance(value, dt.datetime):
        if value.utcoffset() is not None:
            return value, value.astimezone(BEIJING).isoformat()
    elif isinstance(value, str):
        try:
            timestamp = dt.datetime.fromisoformat(value)
        except ValueError:
            return None
        if timestamp.utcoffset() is not None:
            return timestamp, value
    return None


def _number_text(value: object, spec: str = "f") -> str | None:
    number = _decimal(value)
    return format(number, spec) if number is not None and number.is_finite() else None


def _rounded_change(value: object) -> str | None:
    number = _decimal(value)
    if number is None or not number.is_finite():
        return None
    try:
        return _change_pct_text(number)
    except InvalidOperation:
        return None


def build_quote_data(
    response: object, *, as_of: dt.datetime | None = None,
) -> dict[str, Any] | None:
    """Project a ``QuotesResponse`` into the strict SSE quote shape."""
    raw_items = getattr(response, "items", ()) or ()
    items: list[dict[str, object]] = []
    times: list[tuple[dt.datetime, str]] = []
    for raw in raw_items:
        quote_time = _quote_time(_value(raw, "t"))
        if quote_time is None or (as_of is not None and quote_time[0] > as_of):
            continue
        times.append(quote_time)
        items.append(
            {
                "security_code": _value(raw, "security_code"),
                "name": _value(raw, "name"),
                "price": _number_text(
                    _value(raw, "price"), ".3f" if _value(raw, "type") == SecurityType.ETF else "f",
                ),
                "change_pct": _rounded_change(_value(raw, "change_pct")),
                "amount": _number_text(_value(raw, "amount")),
                "t": quote_time[1],
            }
        )
    if not items:
        return None
    _, data_as_of = min(times, key=lambda entry: entry[0])
    return {"items": items, "data_as_of": data_as_of}


def _content_token(data: dict[str, Any]) -> str:
    fingerprint = [
        {
            "security_code": item["security_code"],
            "price": item["price"],
            "change_pct": item["change_pct"],
            "amount": item["amount"],
            "t": item["t"],
        }
        for item in data["items"]
    ]
    fingerprint.sort(key=lambda item: str(item["security_code"]))
    raw = json.dumps(fingerprint, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def publish_quote(
    rds: redis.Redis,
    owner: uuid.UUID,
    response: object,
    at: dt.datetime,
) -> bool:
    """Best-effort quote publication. Redis failures never fail collection."""
    try:
        data = build_quote_data(response, as_of=at)
        if data is None:
            return False
        return bool(publish(rds, owner, "quote", data, at, _content_token(data)))
    except Exception as exc:  # noqa: BLE001 - publication is deliberately best effort
        log.warning("实时行情 SSE 发布失败：%s", type(exc).__name__)
        return False


def publish_committed_batch(
    engine: Engine,
    settings: Settings,
    *,
    owner: uuid.UUID,
    batch_id: uuid.UUID,
    codes: tuple[str, ...],
    clock: Callable[[], dt.datetime],
) -> None:
    """Read the just-committed batch and publish it to its owner's SSE stream."""
    if not getattr(settings, "redis_url", None):
        return

    try:
        from app.workers.jobs import _redis

        at = clock()
        q = quotes_snapshot.c
        with engine.connect() as conn:
            licence = active_licence_id(conn, owner, at)
            if licence is None:
                return
            rows = conn.execute(
                select(
                    q.code.label("security_code"), securities.c.name, securities.c.type,
                    q.price, q.pct_change.label("change_pct"), q.amount, q.ts.label("t"),
                )
                .join(securities, q.code == securities.c.code)
                .where(
                    q.batch_id == batch_id,
                    q.source == "mairui",
                    q.source_licence_id == licence,
                    q.code.in_(codes),
                    q.ts <= at,
                    q.fetched_at <= at,
                )
                .order_by(q.code)
            ).all()
        if rows:
            with _redis(settings) as rds:
                publish_quote(rds, owner, SimpleNamespace(items=rows), at)
    except Exception as exc:  # noqa: BLE001 - publication cannot change the committed result
        log.warning("实时行情 SSE 发布准备失败：%s", type(exc).__name__)
