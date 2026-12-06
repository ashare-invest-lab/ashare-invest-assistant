"""Publish owner-scoped realtime quote snapshots to SSE after commit."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any

import redis
from sqlalchemy import Engine, Row, select

from app.aggregates.market_overview import BEIJING, _change_pct_text, _decimal
from app.config import Settings
from app.db.tables.market import quotes_snapshot, securities
from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.security_types import ETF_PRICE_DP
from app.notify.transport import publish
from app.schemas.enums import SecurityType

log = logging.getLogger(__name__)


def _quote_field(item: object, name: str) -> object:
    if isinstance(item, Row):
        return item._mapping.get(name)
    return getattr(item, name, None)


def _quote_time(value: object) -> tuple[dt.datetime, str] | None:
    if isinstance(value, str):
        try:
            stamp = dt.datetime.fromisoformat(value)
        except ValueError:
            return None
    elif isinstance(value, dt.datetime):
        stamp = value
    else:
        return None
    if stamp.utcoffset() is None:
        return None
    text = value if isinstance(value, str) else stamp.astimezone(BEIJING).isoformat()
    return stamp.astimezone(dt.UTC), text


def _finite_decimal(value: object) -> Decimal | None:
    number = _decimal(value)
    return number if number is not None and number.is_finite() else None


def _number_text(value: object, spec: str = "f") -> str | None:
    number = _finite_decimal(value)
    return format(number, spec) if number is not None else None


def _quote_change_pct(value: object) -> str | None:
    try:
        return _change_pct_text(_finite_decimal(value))
    except InvalidOperation:
        return None


def build_quote_data(
    response: object, *, as_of: dt.datetime | None = None
) -> dict[str, Any] | None:
    """Project items with a visible, timezone-aware quote timestamp into the SSE shape."""
    items: list[dict[str, object]] = []
    times: list[tuple[dt.datetime, str]] = []
    for item in getattr(response, "items", ()) or ():
        quote_time = _quote_time(_quote_field(item, "t"))
        if quote_time is None or (as_of is not None and quote_time[0] > as_of):
            continue
        price_spec = f".{ETF_PRICE_DP}f" if _quote_field(item, "type") == SecurityType.ETF else "f"
        items.append(
            {
                "security_code": _quote_field(item, "security_code"),
                "name": _quote_field(item, "name"),
                "price": _number_text(_quote_field(item, "price"), price_spec),
                "change_pct": _quote_change_pct(_quote_field(item, "change_pct")),
                "amount": _number_text(_quote_field(item, "amount")),
                "t": quote_time[1],
            }
        )
        times.append(quote_time)
    if not items:
        return None
    _, oldest = min(times, key=lambda time: time[0])
    return {"items": items, "data_as_of": oldest}


def _content_token(items: list[dict[str, object]]) -> str:
    encoded = sorted(
        json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for item in items
    )
    return hashlib.sha256("\n".join(encoded).encode()).hexdigest()


def publish_quote(rds: redis.Redis, owner: uuid.UUID, response: object, at: dt.datetime) -> bool:
    """Return whether the transport wrote a new quote event."""
    try:
        data = build_quote_data(response, as_of=at)
        if data is None:
            return False
        return bool(publish(rds, owner, "quote", data, at, _content_token(data["items"])))
    except Exception as exc:  # noqa: BLE001 - publication is best effort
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
    closing_observation: bool = False,
) -> None:
    """Read the committed batch under the owner's currently active licence."""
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
                    q.code.label("security_code"),
                    securities.c.name,
                    securities.c.type,
                    q.price,
                    q.pct_change.label("change_pct"),
                    q.amount,
                    q.ts.label("t"),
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
            rds = _redis(settings)
            try:
                publish_quote(rds, owner, SimpleNamespace(items=rows), at)
                if closing_observation:
                    # The terminal reads the receipt proof through its normal GET.
                    observed = min(row._mapping["t"] for row in rows).astimezone(BEIJING)
                    publish(rds, owner, "data_status", {
                        "dataset": "quotes", "data_status": "stale",
                        "data_as_of": observed.isoformat(),
                    }, at, f"close-observation:{batch_id}")
            finally:
                rds.close()
    except Exception as exc:  # noqa: BLE001 - the collection write has already committed
        log.warning("实时行情 SSE 发布准备或收尾失败：%s", type(exc).__name__)
