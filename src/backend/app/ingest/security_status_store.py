"""Store observed status and the relevant raw provider fields in one transaction."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from decimal import Decimal
from itertools import batched

from sqlalchemy import Connection, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.tables.market import raw_payloads, security_status_daily, trading_calendar
from app.ingest.security_status import Observation, StatusRequest, parse_status
from app.marketdata.daily_finality import BEIJING

_CURRENT_FIELDS = ("od", "is", "up", "dp", "fv", "tv")
_HISTORY_FIELDS = ("t", "h", "l")
_RAW_SCALAR = re.compile(r"[0-9.eE+-]{1,100}")


def _provider_fields(
    row: object, fields: tuple[str, ...], *, credential: str
) -> dict[str, str | int | bool | None]:
    if not isinstance(row, dict):
        raise ValueError("invalid security status receipt")
    values: dict[str, str | int | bool | None] = {}
    for field in fields:
        if field not in row:
            continue
        item = row[field]
        if item is None or isinstance(item, bool):
            values[field] = item
            continue
        # Persist numeric and date fields only. The response may echo arbitrary
        # text, field aliases or credentials in fields outside this contract.
        if not isinstance(item, (int, float, Decimal, str)):
            raise ValueError("invalid security status receipt field")
        text_value = str(item)
        if not _RAW_SCALAR.fullmatch(text_value) or (credential and credential in text_value):
            raise ValueError("unusable security status receipt")
        values[field] = item if isinstance(item, int) else text_value
    return values


def record_status(
    conn: Connection,
    request: StatusRequest,
    body: object,
    *,
    first_seen_at: dt.datetime,
    credential: str,
) -> int:
    """Append a receipt and write first observed values for confirmed open days."""
    observations = parse_status(request, body, first_seen_at=first_seen_at)
    safe_body: object
    if request.source == "mairui_stopprice":
        if not isinstance(body, list):
            raise ValueError("invalid security status history receipt")
        safe_body = [_provider_fields(row, _HISTORY_FIELDS, credential=credential) for row in body]
    else:
        safe_body = _provider_fields(body, _CURRENT_FIELDS, credential=credential)
    body_hash = hashlib.sha256(
        json.dumps(safe_body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    params_hash = hashlib.sha256(f"{request.path}{request.query}".encode()).hexdigest()
    receipt = conn.execute(
        raw_payloads.insert()
        .values(
            endpoint=f"{request.endpoint}/{{code}}",
            params_hash=params_hash,
            fetched_at=first_seen_at,
            body=safe_body,
            body_hash=body_hash,
            status="200",
        )
        .returning(raw_payloads.c.id)
    ).scalar_one()
    if not observations:
        return 0
    dates = set(
        conn.scalars(
            select(trading_calendar.c.date).where(
                trading_calendar.c.is_open,
                trading_calendar.c.date.in_({row.trade_date for row in observations}),
            )
        )
    )

    def values(row: Observation) -> dict[str, object]:
        return {
            "code": row.code,
            "trade_date": row.trade_date,
            "list_date": row.list_date,
            "limit_up": row.limit_up,
            "limit_down": row.limit_down,
            "source": row.source,
            "first_seen_at": row.first_seen_at,
            "raw_payload_id": receipt,
        }

    today = first_seen_at.astimezone(BEIJING).date()
    # The historical endpoint can include today's record. Reserve that day
    # for M5 so arrival order cannot make M6 preempt the current observation.
    valid = [
        values(row)
        for row in observations
        if row.trade_date in dates and (row.source == "mairui" or row.trade_date < today)
    ]
    if not valid:
        return 0
    statement = pg_insert(security_status_daily).on_conflict_do_nothing(
        index_elements=["code", "trade_date"]
    )
    return sum(
        len(
            conn.scalars(
                statement.values(batch).returning(security_status_daily.c.trade_date)
            ).all()
        )
        for batch in batched(valid, 1000)
    )
