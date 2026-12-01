"""Store observed status and the relevant raw provider fields in one transaction."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal
from itertools import batched
from typing import cast

from sqlalchemy import Connection, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.tables.market import raw_payloads, securities, security_status_daily, trading_calendar
from app.ingest.security_status import StatusRequest, parse_status

_CURRENT_FIELDS = ("od", "is", "up", "dp", "fv", "tv")
_HISTORY_FIELDS = ("t", "h", "l")
_RAW_SCALAR = re.compile(r"[0-9.eE+-]{1,100}")
_LIMIT_AUDIT = "security_status.limit_reconciliation"
_INSTRUMENT = "vendor_instrument"
_STOPPRICE = "vendor_stopprice"
type Limits = tuple[Decimal | None, Decimal | None]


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


def _append_limit_gap(
    conn: Connection,
    code: str,
    day: dt.date,
    observed_at: dt.datetime,
    prior_source: str,
    prior: Limits,
    new_source: str,
    new: Limits,
) -> None:
    """Record a comparison once, without copying the raw upstream payload into the gap."""
    evidence = {source: [str(price) if price is not None else None for price in limits]
                for source, limits in zip(("existing", "incoming"), (prior, new), strict=True)}
    body = {
        "trade_date": day.isoformat(),
        "existing_source": prior_source,
        "incoming_source": new_source,
        **evidence,
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    # A replay from the losing source reverses the arrival order, not the conflict.
    parties = sorted(
        json.dumps((source, evidence[role])) for role, source in
        (("existing", prior_source), ("incoming", new_source))
    )
    key = hashlib.sha256(json.dumps((code, day.isoformat(), parties)).encode()).hexdigest()
    if conn.scalar(select(raw_payloads.c.id).where(
        raw_payloads.c.endpoint == _LIMIT_AUDIT, raw_payloads.c.params_hash == key,
    ).limit(1)) is None:
        conn.execute(raw_payloads.insert().values(
            endpoint=_LIMIT_AUDIT, params_hash=key, body_hash=digest,
            fetched_at=observed_at, body=body, status="limit_conflict",
        ))


def record_derived_limit_comparison(
    conn: Connection, *, code: str, day: dt.date, observed_at: dt.datetime, derived: Limits,
) -> None:
    """Audit against the current normalized vendor value at comparison time.

    The first receipt's timestamp is retained across takeovers. This comparison
    records today's evidence and is not an as-of view of superseded vendor values.
    """
    table = security_status_daily
    row = conn.execute(select(table).where(
        table.c.code == code, table.c.trade_date == day,
        table.c.limit_first_seen_at <= observed_at,
        table.c.limit_source.in_((_INSTRUMENT, _STOPPRICE)),
    ).with_for_update()).mappings().one_or_none()
    if row is None:
        return
    observed = (row["limit_up"], row["limit_down"])
    cent = Decimal("0.01")
    differs = any(
        p is not None and d is not None and p.is_finite() and d.is_finite()
        and p.quantize(cent, rounding=ROUND_HALF_UP) != d.quantize(cent, rounding=ROUND_HALF_UP)
        for p, d in zip(observed, derived, strict=True)
    )
    if differs:
        _append_limit_gap(
            conn, code, day, observed_at, row["limit_source"], observed, "derived_pc", derived,
        )


def record_status(
    conn: Connection,
    request: StatusRequest,
    body: object,
    *,
    first_seen_at: dt.datetime,
    credential: str,
) -> int:
    """Append the provider receipt and update only the observed field family."""
    observations = parse_status(request, body, first_seen_at=first_seen_at)
    current = request.source == "mairui"
    safe_body: object
    if current:
        safe_body = _provider_fields(body, _CURRENT_FIELDS, credential=credential)
    else:
        if not isinstance(body, list):
            raise ValueError("invalid security status history receipt")
        safe_body = [_provider_fields(row, _HISTORY_FIELDS, credential=credential) for row in body]
    # Serialize even when the candidate (code, trade_date) row does not exist yet.
    if observations and conn.scalar(select(securities.c.code).where(
        securities.c.code == request.code
    ).with_for_update()) is None:
        raise ValueError("security status requires an exchange master security")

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
    dates = set(conn.scalars(select(trading_calendar.c.date).where(
        trading_calendar.c.is_open,
        trading_calendar.c.date.in_({row.trade_date for row in observations}),
    )))
    table = security_status_daily
    existing = {
        row["trade_date"]: row for row in conn.execute(select(table).where(
            table.c.code == request.code, table.c.trade_date.in_(dates),
        )).mappings()
    }

    changes = []
    incoming_source = _INSTRUMENT if current else _STOPPRICE
    for row in observations:
        if row.trade_date not in dates:
            continue
        prior = existing.get(row.trade_date)
        incoming = (row.limit_up, row.limit_down)
        has_limits = any(price is not None for price in incoming)
        if not current and not has_limits:
            # Neither null nor zero proves an explicitly unlimited session upstream.
            continue
        values: dict[str, object] = {
            "code": row.code,
            "trade_date": row.trade_date,
            "source": None,
            "list_date": None,
            "limit_up": None,
            "limit_down": None,
            "limit_source": None,
            "limit_first_seen_at": None,
            "first_seen_at": first_seen_at,
            "raw_payload_id": receipt,
        }
        if prior is not None:
            values.update({key: prior[key] for key in values})
        original = dict(values)
        if current and values["source"] is None:
            values.update(source="mairui_instrument", list_date=row.list_date)
        old_source = cast(str | None, values["limit_source"])
        if has_limits:
            old = (cast(Decimal | None, values["limit_up"]),
                   cast(Decimal | None, values["limit_down"]))
            if old_source is not None and old != incoming:
                _append_limit_gap(
                    conn, row.code, row.trade_date, first_seen_at,
                    old_source, old, incoming_source, incoming,
                )
            if old_source is None or (current and old_source == _STOPPRICE):
                values.update(
                    limit_up=row.limit_up, limit_down=row.limit_down, limit_source=incoming_source,
                    limit_first_seen_at=values["limit_first_seen_at"] or first_seen_at,
                )
        if prior is None or values != original:
            changes.append(values)

    changed = 0
    for batch in batched(changes, 1000):
        statement = pg_insert(table).values(list(batch))
        conn.execute(statement.on_conflict_do_update(
            index_elements=[table.c.code, table.c.trade_date],
            set_={
                field: statement.excluded[field] for field in
                ("source", "list_date", "limit_up", "limit_down", "limit_source",
                 "limit_first_seen_at")
            },
        ))
        changed += len(batch)
    return changed
