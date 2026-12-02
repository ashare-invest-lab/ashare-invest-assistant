"""Capital-history ingestion (D-M8-1) through the shared Mairui egress.

Only the registered ``daily_lists.daily_bars_seam`` injects the test transport;
this module never opens a socket itself.  It creates the reader ledger batch and
receipt, stores the raw response, then appends immutable capital versions.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from app.db.tables.market import (
    raw_payloads,
    reader_ingest_batches,
    reader_ingest_receipts,
    securities,
    security_capital_version_observations,
    security_capital_versions,
    trading_calendar,
)
from app.ingest import daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.egress import EgressLease
from app.ingest.state import Priority
from app.ingest.upstream import Signal

SOURCE = "mairui"
DATASET = "capital"
PATH_TEMPLATE = "/hsstock/financial/capital/{code}/"
ENDPOINT = "/hsstock/financial/capital/{股票代码}/"
NORMALIZATION = "capital-v1"
BEIJING = dt.timezone(dt.timedelta(hours=8))
_CODE = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")
_DAY = re.compile(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}")
_MISSING = {"", "-", None}


class CapitalIngestError(RuntimeError):
    """A response or input that cannot be written as an auditable capital row."""


@dataclass(frozen=True)
class CapitalRow:
    code: str
    bdrq: dt.date
    plrq: dt.date | None
    zgb: Decimal | None
    payload: dict[str, Any]


@dataclass(frozen=True)
class CapitalWrite:
    code: str
    bdrq: dt.date
    revision: int
    version_id: uuid.UUID
    pit_visible_from: dt.datetime


def _path(code: str) -> str:
    if not _CODE.fullmatch(code):
        raise CapitalIngestError("capital code must be six digits plus .SH/.SZ/.BJ")
    return PATH_TEMPLATE.format(code=code)


def _optional_date(value: object) -> dt.date | None:
    if value in _MISSING:
        return None
    return _date(value)


def _date(value: object) -> dt.date:
    text = str(value).strip()
    if not _DAY.fullmatch(text):
        raise CapitalIngestError("capital date must be YYYYMMDD or YYYY-MM-DD")
    try:
        if "-" in text:
            return dt.date.fromisoformat(text)
        return dt.date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    except ValueError as exc:
        raise CapitalIngestError("capital date is not a real date") from exc


def _decimal(value: object) -> Decimal | None:
    if value in _MISSING:
        return None
    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise CapitalIngestError("capital zgb is not numeric") from exc
    if not result.is_finite():
        raise CapitalIngestError("capital zgb is not finite")
    return result


def _readable_zgb(value: object) -> Decimal | None:
    if value is None:
        return None
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    return number if number > 0 else None


def parse_capital_rows(body: object, *, code: str) -> list[CapitalRow]:
    if isinstance(body, dict) and isinstance(body.get("data"), list):
        body = body["data"]
    if not isinstance(body, list):
        raise CapitalIngestError("capital body must be a JSON array")
    rows: list[CapitalRow] = []
    for item in body:
        if not isinstance(item, dict):
            raise CapitalIngestError("capital row must be an object")
        bdrq = _date(item.get("bdrq"))
        plrq = _optional_date(item.get("plrq"))
        zgb = _decimal(item.get("zgb"))
        rows.append(CapitalRow(code=code, bdrq=bdrq, plrq=plrq, zgb=zgb, payload=dict(item)))
    return rows


def _payload_text(payload: object) -> str:
    return json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )


def _is_quarter_end(day: dt.date) -> bool:
    return (day.month, day.day) in {(3, 31), (6, 30), (9, 30), (12, 31)}


def _quarter_end_predicate(row: CapitalRow) -> bool:
    return (
        row.plrq is not None
        and _is_quarter_end(row.bdrq)
        and (row.plrq == row.bdrq or _is_quarter_end(row.plrq))
    )


def _next_day(conn: Connection, day: dt.date) -> dt.date:
    found = conn.execute(
        select(trading_calendar.c.date)
        .where(trading_calendar.c.date > day, trading_calendar.c.is_open.is_(True))
        .order_by(trading_calendar.c.date)
        .limit(1)
    ).scalar_one_or_none()
    if found is None:
        raise CapitalIngestError("trading calendar does not cover the capital date")
    return cast(dt.date, found)


def _at_0930(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(9, 30), BEIJING)


def _next_visible(conn: Connection, first_seen: dt.datetime) -> dt.datetime:
    local_day = first_seen.astimezone(BEIJING).date()
    local_time = first_seen.astimezone(BEIJING).timetz().replace(tzinfo=None)
    if (
        local_time < dt.time(9, 30)
        and conn.execute(
            select(trading_calendar.c.is_open).where(trading_calendar.c.date == local_day)
        ).scalar_one_or_none()
        is True
    ):
        return _at_0930(local_day)
    return _at_0930(_next_day(conn, local_day))


def _deadline(bdrq: dt.date) -> dt.date:
    if bdrq.month == 3:
        return dt.date(bdrq.year, 4, 30)
    if bdrq.month == 6:
        return dt.date(bdrq.year, 8, 31)
    if bdrq.month == 9:
        return dt.date(bdrq.year, 10, 31)
    return dt.date(bdrq.year + 1, 4, 30)


def visible_from(
    conn: Connection,
    row: CapitalRow,
    *,
    first_seen: dt.datetime,
    first_backfill: bool,
    backfill_day: dt.date | None,
) -> tuple[dt.datetime, list[str], bool]:
    if row.plrq is None:
        raise CapitalIngestError("capital row has no plrq")
    is_first = bool(first_backfill and backfill_day is not None and row.plrq < backfill_day)
    if is_first and _quarter_end_predicate(row):
        visible = max(
            _at_0930(_next_day(conn, row.plrq)),
            _at_0930(_next_day(conn, _deadline(row.bdrq))),
        )
        basis = ["capital_deadline"]
    elif is_first:
        visible, basis = _at_0930(_next_day(conn, row.plrq)), ["plrq_only"]
    else:
        visible, basis = (
            max(_at_0930(_next_day(conn, row.plrq)), _next_visible(conn, first_seen)),
            [],
        )
    list_date = conn.execute(
        select(securities.c.list_date).where(securities.c.code == row.code)
    ).scalar_one_or_none()
    if list_date is not None:
        visible = max(visible, _at_0930(cast(dt.date, list_date)))
    return visible, basis, is_first


def _insert_ledger(
    conn: Connection,
    *,
    code: str,
    licence_id: uuid.UUID,
    now: dt.datetime,
    window_start: dt.date,
    window_end: dt.date,
    raw_hash: str,
) -> tuple[uuid.UUID, uuid.UUID]:
    batch_id, receipt_id = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        insert(reader_ingest_batches).values(
            source=SOURCE,
            source_licence_id=licence_id,
            batch_id=batch_id,
            dataset=DATASET,
            window_start=window_start,
            window_end=window_end,
            registered_at=now,
        )
    )
    conn.execute(
        insert(reader_ingest_receipts).values(
            source=SOURCE,
            source_licence_id=licence_id,
            batch_id=batch_id,
            dataset=DATASET,
            window_start=window_start,
            window_end=window_end,
            receipt_id=receipt_id,
            endpoint_template=ENDPOINT,
            subject=code,
            requested_at=now,
            received_at=now,
            result="ok",
            raw_hash=raw_hash,
            normalization_version=NORMALIZATION,
            committed_at=now,
        )
    )
    return batch_id, receipt_id


def _free_window(
    conn: Connection,
    *,
    code: str,
    licence_id: uuid.UUID,
    window_start: dt.date,
    window_end: dt.date,
) -> tuple[dt.date, dt.date]:
    """Keep #630's request uniqueness intact while allowing new observations.

    The response window is an audit field, not the observation identity.  If a
    later response reuses it, move the end forward until the receipt request key
    is free.  A byte-identical replay never reaches this function.
    """
    start, end = window_start, window_end
    for _ in range(3660):
        exists = conn.execute(
            select(reader_ingest_receipts.c.receipt_id)
            .where(
                reader_ingest_receipts.c.source == SOURCE,
                reader_ingest_receipts.c.source_licence_id == licence_id,
                reader_ingest_receipts.c.dataset == DATASET,
                reader_ingest_receipts.c.endpoint_template == ENDPOINT,
                reader_ingest_receipts.c.subject == code,
                reader_ingest_receipts.c.window_start == start,
                reader_ingest_receipts.c.window_end == end,
            )
            .limit(1)
        ).first()
        if exists is None:
            return start, end
        end += dt.timedelta(days=1)
    raise CapitalIngestError("capital ledger has no free window for this observation")


def write_capital_rows(
    conn: Connection,
    code: str,
    rows: Sequence[CapitalRow],
    *,
    licence_id: uuid.UUID,
    now: dt.datetime,
    first_backfill: bool = False,
    backfill_day: dt.date | None = None,
    response: object | None = None,
    window_start: dt.date | None = None,
    window_end: dt.date | None = None,
    supersedes_id: uuid.UUID | None = None,
) -> list[CapitalWrite]:
    if not rows:
        return []
    if not _CODE.fullmatch(code):
        raise CapitalIngestError("capital code must be six digits plus .SH/.SZ/.BJ")
    payload_text = _payload_text(response if response is not None else [r.payload for r in rows])
    raw_hash = hashlib.sha256(payload_text.encode("utf-8")).hexdigest()
    first_window = window_start or min(row.bdrq for row in rows)
    last_window = window_end or max(row.bdrq for row in rows)
    # Observation identity is the response content plus the row's position in
    # that response.  Receipts, capture time and the request window never
    # identify an observation.
    observation_keys = [
        f"{code}:{row.bdrq.isoformat()}:{raw_hash}:{index}" for index, row in enumerate(rows)
    ]
    existing = set(
        conn.execute(
            select(security_capital_version_observations.c.observation_key).where(
                security_capital_version_observations.c.source == SOURCE,
                security_capital_version_observations.c.source_licence_id == licence_id,
                security_capital_version_observations.c.observation_key.in_(observation_keys),
            )
        ).scalars()
    )
    if observation_keys and set(observation_keys) <= existing:
        return []
    params_hash = hashlib.sha256(code.encode("ascii")).hexdigest()
    if not observation_keys:
        seen = conn.execute(
            select(raw_payloads.c.id)
            .where(
                raw_payloads.c.endpoint == ENDPOINT,
                raw_payloads.c.params_hash == params_hash,
                raw_payloads.c.body_hash == raw_hash,
            )
            .limit(1)
        ).first()
        if seen is not None:
            return []
    first_window, last_window = _free_window(
        conn,
        code=code,
        licence_id=licence_id,
        window_start=first_window,
        window_end=last_window,
    )
    batch_id, receipt_id = _insert_ledger(
        conn,
        code=code,
        licence_id=licence_id,
        now=now,
        window_start=first_window,
        window_end=last_window,
        raw_hash=raw_hash,
    )
    conn.execute(
        insert(raw_payloads).values(
            endpoint=ENDPOINT,
            params_hash=params_hash,
            fetched_at=now,
            status="200",
            body=response if response is not None else [r.payload for r in rows],
            body_hash=raw_hash,
        )
    )
    written: list[CapitalWrite] = []
    for index, row in enumerate(rows):
        # Missing plrq has no readable version; the raw response remains in raw_payloads.
        if row.plrq is None:
            continue
        versions = list(
            conn.execute(
                select(security_capital_versions)
                .where(
                    security_capital_versions.c.source == SOURCE,
                    security_capital_versions.c.source_licence_id == licence_id,
                    security_capital_versions.c.code == row.code,
                    security_capital_versions.c.bdrq == row.bdrq,
                )
                .order_by(security_capital_versions.c.revision.desc())
                .with_for_update()
            ).mappings()
        )
        observation_key = observation_keys[index]
        if any(v["observation_key"] == observation_key for v in versions):
            continue
        revision = (versions[0]["revision"] + 1) if versions else 1
        visible, basis, is_first = visible_from(
            conn, row, first_seen=now, first_backfill=first_backfill, backfill_day=backfill_day
        )
        source_published = dt.datetime.combine(row.plrq, dt.time(), BEIJING)
        available_from = max(now, source_published.astimezone(dt.UTC))
        version_id = uuid.uuid4()
        payload = row.payload
        conn.execute(
            insert(security_capital_versions).values(
                source=SOURCE,
                source_licence_id=licence_id,
                revision=revision,
                payload=payload,
                payload_hash=hashlib.sha256(_payload_text(payload).encode("utf-8")).hexdigest(),
                first_seen_at=now,
                fetched_at=now,
                ingested_at=now,
                available_from=available_from,
                source_published_at=source_published,
                batch_id=batch_id,
                receipt_id=receipt_id,
                observation_key=observation_key,
                id=version_id,
                code=row.code,
                bdrq=row.bdrq,
                plrq=row.plrq,
                zgb=_readable_zgb(row.zgb),
                unit_evidence=None,
                is_restated=supersedes_id is not None,
                is_first_backfill=is_first,
                supersedes_id=supersedes_id,
                pit_visible_from=visible,
                pit_basis=basis,
            )
        )
        try:
            conn.execute(
                insert(security_capital_version_observations).values(
                    source=SOURCE,
                    source_licence_id=licence_id,
                    code=row.code,
                    bdrq=row.bdrq,
                    observation_key=observation_key,
                    revision=revision,
                    batch_id=batch_id,
                    receipt_id=receipt_id,
                    payload_hash=hashlib.sha256(_payload_text(payload).encode("utf-8")).hexdigest(),
                    observed_at=now,
                )
            )
        except IntegrityError:  # pragma: no cover - protected by the version check above
            raise CapitalIngestError("capital observation already exists") from None
        written.append(CapitalWrite(code, row.bdrq, revision, version_id, visible))
    return written


def collect_capital(
    engine: Engine,
    code: str,
    *,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    lease: EgressLease | None,
    core: IngestCore | None,
    secret: str,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    sender: Callable[..., tuple[int, object]] | None = None,
    stop: Path = daily_lists.STOP,
    halt: Path = daily_lists.HALT,
    first_backfill: bool = False,
    backfill_day: dt.date | None = None,
) -> list[CapitalWrite]:
    path = _path(code)
    if sender is None:
        result = egress.mairui_get(
            lease=lease,
            core=core,
            engine=engine,
            licence_id=licence_id,
            user_id=user_id,
            path=path,
            secret=secret,
            priority=Priority.P2,
            clock=clock,
            stop=stop,
            halt=halt,
        )
    else:
        result = daily_lists.daily_bars_seam(
            egress.mairui_get,
            lease=lease,
            core=core,
            engine=engine,
            licence_id=licence_id,
            user_id=user_id,
            path=path,
            secret=secret,
            priority=Priority.P2,
            clock=clock,
            stop=stop,
            halt=halt,
            sender=sender,
        )
    if result.status == 404:
        return []
    if result.status != 200 or result.signal is not Signal.OK:
        raise CapitalIngestError(f"capital http {result.status} / {result.signal.value}")
    rows = parse_capital_rows(result.body, code=code)
    with engine.begin() as conn:
        return write_capital_rows(
            conn,
            code,
            rows,
            licence_id=licence_id,
            now=clock(),
            first_backfill=first_backfill,
            backfill_day=backfill_day,
            response=result.body,
            window_start=min(row.bdrq for row in rows) if rows else None,
            window_end=max(row.bdrq for row in rows) if rows else None,
        )
