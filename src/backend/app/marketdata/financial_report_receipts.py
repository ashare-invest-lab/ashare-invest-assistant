"""Owner-scoped income statement receipts: record what one licence actually received.

One response of the HS income statement endpoint is one piece of evidence.
:func:`record_income_receipt` stores it under the licence that obtained it, append-only: one
ledger batch, one receipt and one version per disclosed report period. A replay of the same
response writes nothing. A later disclosure date or another amount becomes the next revision of
that period, so an earlier cutoff still reads the version it could see then.

The vendor identifies the reporting entity by the stock code only. It states no issuer, share
class or accounting basis, so the stored identity is that subject and the basis columns stay
NULL: two periods of parent net profit are readable, while a year-on-year comparison has no
comparability evidence here.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, cast

from sqlalchemy import Connection, select

from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    financial_report_versions,
    reader_ingest_batches,
    reader_ingest_receipts,
)
from app.marketdata.daily_finality import BEIJING
from app.schemas.enums import ReportPeriod

SOURCE: Final = "mairui"
DATASET: Final = "financial_report"
ENDPOINT_TEMPLATE: Final = "/hsstock/financial/income/{code}"
#: The income statement templates a receipt may name; the formal reader accepts exactly these.
INCOME_ENDPOINTS: Final[frozenset[str]] = frozenset(
    "/hsstock/financial/income/" + placeholder + suffix
    for placeholder in ("{code}", "{code.市场}", "{股票代码}")
    for suffix in ("", "/")
)
NORMALIZATION: Final = "income-v1"
#: The source names no issuer and no share class, so the identity is its own subject.
ISSUER_PREFIX: Final = "hsstock:"
SECURITY_CLASS: Final = "hsstock"
PERIOD_END: Final = "jzrq"
ANNOUNCE_DATE: Final = "plrq"
PARENT_NET_PROFIT: Final = "gsmgsyzzdjlr"
CURRENCY: Final = "CNY"
AMOUNT_UNIT: Final = "yuan"
REPORT_PERIODS: Final[dict[tuple[int, int], ReportPeriod]] = {
    (3, 31): ReportPeriod.Q1,
    (6, 30): ReportPeriod.H1,
    (9, 30): ReportPeriod.Q3,
    (12, 31): ReportPeriod.FY,
}
_CODE: Final = re.compile(r"[0-9]{6}\.(SH|SZ)")
_DATE: Final = re.compile(r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}")
_NUMBER: Final = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")


class IncomeReceiptError(ValueError):
    """Refused receipt: nothing is written when raised."""


@dataclass(frozen=True)
class IncomeRow:
    """One disclosed report period as the vendor sent it."""

    period_end: dt.date
    announce_date: dt.date
    parent_net_profit: Decimal | None
    position: int
    payload: dict[str, Any]


@dataclass(frozen=True)
class IncomeVersion:
    period_end: dt.date
    announce_date: dt.date
    revision: int
    version_id: uuid.UUID


@dataclass(frozen=True)
class Recorded:
    """What one call left behind; both ids are None when nothing was written."""

    batch_id: uuid.UUID | None
    receipt_id: uuid.UUID | None
    inserted: int
    revised: int
    unchanged: int
    versions: tuple[IncomeVersion, ...] = ()


@dataclass(frozen=True)
class _Latest:
    version_id: uuid.UUID
    revision: int
    announce_date: dt.date
    parent_net_profit: Decimal | None


def _text(value: object) -> str | None:
    """The vendor's cell as text; blank, ``-`` and null all mean missing."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return None if stripped in ("", "-") else stripped
    return str(value)


def _date(value: object, field: str) -> dt.date | None:
    text = _text(value)
    if text is None:
        return None
    if not _DATE.fullmatch(text):
        raise IncomeReceiptError(f"{field}_not_a_date")
    try:
        if "-" in text:
            return dt.date.fromisoformat(text)
        return dt.date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    except ValueError as exc:
        raise IncomeReceiptError(f"{field}_not_a_date") from exc


def _amount(value: object) -> Decimal | None:
    """The year-to-date parent net profit as sent; blank, ``-`` and null all mean missing."""
    if isinstance(value, bool):
        raise IncomeReceiptError("parent_net_profit_not_numeric")
    if isinstance(value, int | Decimal):
        return Decimal(value)
    # The JSON parser turns every number into digits; its NaN and Infinity arrive as text.
    text = _text(value)
    if text is None:
        return None
    if not _NUMBER.fullmatch(text):
        raise IncomeReceiptError("parent_net_profit_not_numeric")
    return Decimal(text)


def _storable(value: object) -> object:
    """The parsed row as stored JSON: a decimal number keeps its digits as text."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {str(key): _storable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_storable(item) for item in value]
    return value


def _rows(body: object) -> list[dict[str, Any]]:
    if not isinstance(body, list):
        raise IncomeReceiptError("receipt_not_a_list")
    for item in body:
        if not isinstance(item, dict):
            raise IncomeReceiptError("row_not_an_object")
    return body


def parse_income_receipt(body: str | bytes) -> tuple[IncomeRow, ...]:
    """The disclosed periods of one income response, ordered by period then disclosure.

    Rows without a disclosure date and the vendor's placeholder rows (disclosure on or before
    the period end) carry no report yet and are dropped. Two rows of one period disclosed on the
    same day with different amounts cannot be ordered, so the whole receipt is refused.
    """
    try:
        parsed = json.loads(body, parse_float=Decimal)
    except (ValueError, UnicodeDecodeError) as exc:
        raise IncomeReceiptError("receipt_not_json") from exc
    rows: list[IncomeRow] = []
    for position, item in enumerate(_rows(parsed)):
        period_end = _date(item.get(PERIOD_END), "period_end")
        if period_end is None:
            raise IncomeReceiptError("period_end_missing")
        if (period_end.month, period_end.day) not in REPORT_PERIODS:
            raise IncomeReceiptError("period_end_not_a_quarter_end")
        announce_date = _date(item.get(ANNOUNCE_DATE), "announce_date")
        if announce_date is None or announce_date <= period_end:
            continue
        rows.append(
            IncomeRow(
                period_end=period_end,
                announce_date=announce_date,
                parent_net_profit=_amount(item.get(PARENT_NET_PROFIT)),
                position=position,
                payload=cast(dict[str, Any], _storable(item)),
            )
        )
    rows.sort(key=lambda row: (row.period_end, row.announce_date, row.position))
    ordered: list[IncomeRow] = []
    for row in rows:
        previous = ordered[-1] if ordered else None
        if previous is None or (previous.period_end, previous.announce_date) != (
            row.period_end,
            row.announce_date,
        ):
            ordered.append(row)
        elif previous.parent_net_profit != row.parent_net_profit:
            raise IncomeReceiptError("conflicting_rows_for_one_period")
    return tuple(ordered)


def _stored_profit(text: str | None) -> Decimal | None:
    """The stored amount. This writer stores decimal digits or nothing; anything else fails."""
    return None if text is None else Decimal(text)


def _request_key_conflict(
    conn: Connection,
    *,
    licence_id: uuid.UUID,
    endpoint_template: str,
    code: str,
    day: dt.date,
    receipt_id: uuid.UUID,
) -> bool:
    """Another receipt already holds the ledger's request key for this owner and day."""
    c = reader_ingest_receipts.c
    return (
        conn.execute(
            select(c.receipt_id)
            .where(
                c.source == SOURCE,
                c.source_licence_id == licence_id,
                c.dataset == DATASET,
                c.endpoint_template == endpoint_template,
                c.subject == code,
                c.window_start == day,
                c.window_end == day,
                c.receipt_id != receipt_id,
            )
            .limit(1)
        ).first()
        is not None
    )


def record_income_receipt(
    conn: Connection,
    *,
    licence_id: uuid.UUID,
    code: str,
    requested_at: dt.datetime,
    received_at: dt.datetime,
    ingested_at: dt.datetime,
    body: str | bytes,
    endpoint_template: str = ENDPOINT_TEMPLATE,
) -> Recorded:
    """Append the disclosed periods of one received response under ``licence_id``.

    The three moments are the caller's evidence: the request was sent, the response arrived
    under this licence, and the rows were ingested. The endpoint takes no period parameter, so
    the ledger window of the request is its own Beijing day; a second, different response for
    the same licence, template, code and day is refused rather than guessed at. The ledger's own
    request key stays the final guard.
    """
    if not _CODE.fullmatch(code):
        raise IncomeReceiptError("code_not_a_sh_or_sz_stock")
    if endpoint_template not in INCOME_ENDPOINTS:
        raise IncomeReceiptError("endpoint_template_not_income")
    moments = (
        ("requested_at", requested_at),
        ("received_at", received_at),
        ("ingested_at", ingested_at),
    )
    for name, moment in moments:
        if moment.utcoffset() is None:
            raise IncomeReceiptError(f"{name}_without_timezone")
    if not requested_at <= received_at <= ingested_at:
        raise IncomeReceiptError("receipt_times_out_of_order")
    licence = user_data_licences.c
    if conn.execute(select(licence.id).where(licence.id == licence_id)).first() is None:
        raise IncomeReceiptError("licence_unknown")

    raw = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    raw_hash = hashlib.sha256(raw).hexdigest()
    # A whole-response replay is identified by content, owner and security before anything is
    # written, so the same response received twice leaves one receipt.
    receipt_id = uuid.uuid5(uuid.NAMESPACE_URL, f"financial_income:{licence_id}:{code}:{raw_hash}")
    receipt = reader_ingest_receipts.c
    replay = conn.execute(
        select(receipt.batch_id)
        .where(
            receipt.source == SOURCE,
            receipt.source_licence_id == licence_id,
            receipt.dataset == DATASET,
            receipt.receipt_id == receipt_id,
        )
        .limit(1)
    ).first()
    rows = parse_income_receipt(raw)
    if replay is not None:
        return Recorded(replay.batch_id, receipt_id, 0, 0, len(rows))
    if not rows:
        return Recorded(None, None, 0, 0, 0)

    version = financial_report_versions.c
    history = conn.execute(
        select(
            version.id,
            version.period_end,
            version.announce_date,
            version.revision,
            version.payload[PARENT_NET_PROFIT].astext,
        )
        .where(
            version.source == SOURCE,
            version.source_licence_id == licence_id,
            version.code == code,
            version.report_type == "income",
            version.period_end.in_(sorted({row.period_end for row in rows})),
        )
        .order_by(version.period_end, version.revision)
    ).all()
    latest: dict[dt.date, _Latest] = {}
    for stored in history:
        latest[stored.period_end] = _Latest(
            stored.id, stored.revision, stored.announce_date, _stored_profit(stored[4])
        )

    planned: list[tuple[IncomeRow, int, uuid.UUID, uuid.UUID | None]] = []
    inserted = revised = unchanged = 0
    for row in rows:
        known = latest.get(row.period_end)
        already = known is not None and (
            row.announce_date < known.announce_date
            or (
                row.announce_date == known.announce_date
                and row.parent_net_profit == known.parent_net_profit
            )
        )
        if already:
            unchanged += 1
            continue
        revision = known.revision + 1 if known else 1
        version_id = uuid.uuid4()
        planned.append((row, revision, version_id, known.version_id if known else None))
        inserted += known is None
        revised += known is not None
        latest[row.period_end] = _Latest(
            version_id, revision, row.announce_date, row.parent_net_profit
        )
    if not planned:
        return Recorded(None, None, 0, 0, unchanged)

    day = requested_at.astimezone(BEIJING).date()
    if _request_key_conflict(
        conn,
        licence_id=licence_id,
        endpoint_template=endpoint_template,
        code=code,
        day=day,
        receipt_id=receipt_id,
    ):
        raise IncomeReceiptError("receipt_request_already_recorded")
    batch_id = uuid.uuid4()
    ledger = {
        "source": SOURCE,
        "source_licence_id": licence_id,
        "batch_id": batch_id,
        "dataset": DATASET,
        "window_start": day,
        "window_end": day,
    }
    conn.execute(reader_ingest_batches.insert().values(**ledger, registered_at=requested_at))
    conn.execute(
        reader_ingest_receipts.insert().values(
            **ledger,
            receipt_id=receipt_id,
            endpoint_template=endpoint_template,
            subject=code,
            requested_at=requested_at,
            received_at=received_at,
            result="ok",
            raw_hash=raw_hash,
            normalization_version=NORMALIZATION,
            committed_at=ingested_at,
        )
    )
    written: list[IncomeVersion] = []
    for row, revision, version_id, supersedes_id in planned:
        conn.execute(
            financial_report_versions.insert().values(
                source=SOURCE,
                source_licence_id=licence_id,
                revision=revision,
                payload=row.payload,
                payload_hash=hashlib.sha256(
                    json.dumps(
                        row.payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                ).hexdigest(),
                first_seen_at=received_at,
                fetched_at=received_at,
                ingested_at=ingested_at,
                available_from=ingested_at,
                source_published_at=None,
                batch_id=batch_id,
                receipt_id=receipt_id,
                observation_key=(
                    f"{code}:{row.period_end.isoformat()}:{raw_hash}:{row.position}"
                ),
                id=version_id,
                code=code,
                issuer_id=ISSUER_PREFIX + code,
                security_class=SECURITY_CLASS,
                report_type="income",
                report_period=REPORT_PERIODS[(row.period_end.month, row.period_end.day)],
                period_end=row.period_end,
                announce_date=row.announce_date,
                is_restated=supersedes_id is not None,
                supersedes_id=supersedes_id,
                currency=CURRENCY,
                amount_unit=AMOUNT_UNIT,
            )
        )
        written.append(IncomeVersion(row.period_end, row.announce_date, revision, version_id))
    return Recorded(batch_id, receipt_id, inserted, revised, unchanged, tuple(written))
