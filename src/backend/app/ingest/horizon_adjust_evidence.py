"""Recheck the actual Mairui evidence for single-user self-use, without egress."""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import cast
from uuid import UUID

from sqlalchemy import Connection, RowMapping, Text, func, select
from sqlalchemy import cast as sql_cast
from sqlalchemy.exc import DBAPIError

from app.bj_offline_volume import _trade_date
from app.db.tables.market import raw_payloads, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.features.horizon_adjust_identity import horizon_hash_v1
from app.features.horizon_adjust_publication import BEIJING
from app.features.horizon_zero_events import (
    ZeroProof,
    attestation_digest,
    day,
    identifier,
    need,
    stamp,
)
from app.ingest.adjusted_jnfh_package import (
    JNFH,
    decode_verified_receipt,
    encode_json,
    jnfh_params_hash,
    reconcile_price_edges,
    sha256_hex,
)
from app.ingest.daily_bars import parse_history
from app.ingest.daily_lists import DailyHaltError
from app.marketdata.daily_bars import DailyBar
from app.marketdata.daily_finality import FINAL_AFTER, effective_daily_bars

DB_ENDPOINT = "/hsstock/history/{code}/d/b/"
DB_RECEIPT_STEP = "daily_adjustment.db_receipt"
IDENTITY_FIELDS = ("code", "dm", "symbol", "secu_code", "security")
HFQ_FIELDS = ("open", "high", "low", "close", "pre_close", "volume", "amount", "is_suspended")
r = raw_payloads.c
runs = pipeline_runs.c


def db_params_hash(licence: UUID, code: str, start: date, end: date) -> str:
    return horizon_hash_v1(
        {
            "licence_id": licence,
            "code": code,
            "endpoint": DB_ENDPOINT,
            "st": start.isoformat(),
            "et": end.isoformat(),
        }
    )


def _not_implemented_in_window(row: dict[str, object], start: date, end: date) -> bool:
    if row.get("line") == "实施" and row.get("cdate") not in ("--", "", None):
        return False
    dates = []
    for field in ("sdate", "cdate"):
        value = row.get(field)
        if value not in ("--", "", None):
            dates.append(_trade_date(value))
    return not dates or any(start <= item <= end for item in dates)


def _jnfh(
    conn: Connection, licence: UUID, code: str, proof: ZeroProof, seen: datetime
) -> tuple[datetime, bool]:
    earliest = datetime.combine(proof.anchor, time(3, 30), BEIJING)
    row = (
        conn.execute(
            select(
                r.id,
                r.fetched_at,
                r.body_hash,
                sql_cast(r.body, Text).label("body_text"),
            )
            .where(
                r.endpoint == JNFH,
                r.params_hash == jnfh_params_hash(licence, code),
                r.status == "200:processed",
                r.fetched_at >= earliest,
                r.fetched_at <= seen,
            )
            .order_by(r.fetched_at.desc(), r.id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    if row is None or row.id != identifier(proof.evidence["jnfh_raw_payload_id"]):
        raise ValueError("zero_event_observation_receipt_mismatch")
    decoded = decode_verified_receipt(
        body_text=row.body_text, body_hash=row.body_hash, code=code, licence_id=licence
    )
    if decoded is None or decoded[0] != proof.evidence["package_sha256"]:
        raise ValueError("zero_event_observation_receipt_mismatch")
    body = json.loads(row.body_text, parse_float=Decimal)
    need(
        not any(proof.start <= event.ex_date <= proof.anchor for event in decoded[1]),
        "zero_event_active_head",
    )
    need(
        not any(_not_implemented_in_window(item, proof.start, proof.anchor) for item in body),
        "mairui_jnfh_unimplemented_in_window",
    )
    return cast(datetime, row.fetched_at), not decoded[1]


def _check_days(
    conn: Connection, code: str, proof: ZeroProof, empty_package: bool
) -> tuple[date, ...]:
    cal = trading_calendar.c
    first, anchor = proof.start, proof.anchor
    previous = conn.scalar(
        select(func.max(cal.date)).where(cal.date < first, cal.is_open.is_(True))
    )
    left = previous or first
    calendar = conn.execute(
        select(cal.date, cal.is_open)
        .where(
            cal.date.between(left, anchor),
        )
        .order_by(cal.date)
    ).all()
    inside = [item for item in calendar if item.date >= first]
    need(
        len(inside) == (anchor - first).days + 1
        and tuple(item.date for item in inside if item.is_open) == proof.days,
        "window_calendar_incomplete",
    )
    listed = conn.scalar(select(securities.c.list_date).where(securities.c.code == code))
    if listed == proof.days[0]:
        need(len(proof.days) > 1 or empty_package, "mairui_single_day_window_refused")
        return proof.days
    need(len(proof.days) >= 2, "mairui_single_day_window_refused")
    if previous is None:
        raise ValueError("reference_calendar_missing")
    need(len(calendar) == (anchor - previous).days + 1, "window_calendar_incomplete")
    return (previous, *proof.days)


def _valid_hfq_rows(code: str, start: date, end: date, body: object) -> dict[date, DailyBar]:
    if not isinstance(body, list):
        raise ValueError("mairui_hfq_malformed")
    unique: dict[date, DailyBar] = {}
    for row in body:
        if not isinstance(row, dict) or not any(
            str(row.get(key) or "").strip() for key in IDENTITY_FIELDS
        ):
            raise ValueError("mairui_hfq_malformed")
        result = parse_history(code, start, end, [row])
        if result.gaps or len(result.bars) != 1:
            raise ValueError("mairui_hfq_malformed")
        bar = result.bars[0]
        if unique.setdefault(bar.trade_date, bar) != bar:
            raise ValueError("mairui_hfq_malformed")
    return unique


def _db_receipts(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    proof: ZeroProof,
    seen: datetime,
) -> dict[UUID, tuple[RowMapping, dict[date, DailyBar]]]:
    ids = proof.evidence["db_raw_payload_ids"]
    rows = (
        conn.execute(
            select(
                r.id,
                r.params_hash,
                r.fetched_at,
                r.body_hash,
                sql_cast(r.body, Text).label("body_text"),
                runs.stats,
            )
            .join(pipeline_runs, runs.stats["receipt_id"].astext == sql_cast(r.id, Text))
            .where(
                r.id.in_([identifier(value) for value in ids]),
                r.endpoint == DB_ENDPOINT,
                r.status == "200:processed",
                r.fetched_at <= seen,
                runs.kind == "daily_batch",
                runs.step == DB_RECEIPT_STEP,
                runs.status == "ok",
                runs.finished_at <= seen,
                runs.stats["owner"].astext == str(owner),
                runs.stats["licence"].astext == str(licence),
                runs.stats["code"].astext == code,
            )
        )
        .mappings()
        .all()
    )
    need(len(rows) == len(ids) == len({row.id for row in rows}), "zero_event_db_receipt_mismatch")
    by_id = {row.id: row for row in rows}
    sources = {}
    for descriptor in proof.evidence["db_receipts"]:
        receipt_id = identifier(descriptor["id"])
        start, end = day(descriptor["st"]), day(descriptor["et"])
        row = by_id[receipt_id]
        try:
            body = json.loads(row.body_text, parse_float=Decimal)
            body_hash = sha256_hex(encode_json(body))
            bars = _valid_hfq_rows(code, start, end, body)
        except (ValueError, TypeError, ArithmeticError, DailyHaltError) as exc:
            raise ValueError("zero_event_db_receipt_mismatch") from exc
        need(
            row.params_hash == db_params_hash(licence, code, start, end)
            and row.body_hash == body_hash == row.stats.get("body_hash")
            and row.stats.get("st") == descriptor["st"]
            and row.stats.get("et") == descriptor["et"],
            "zero_event_db_receipt_mismatch",
        )
        sources[receipt_id] = row, bars
    return sources


def _locked_pairs(
    conn: Connection,
    licence: UUID,
    code: str,
    days: tuple[date, ...],
    seen: datetime,
) -> dict[tuple[date, str], RowMapping]:
    from app.db.tables.market import daily_bars

    base = daily_bars.c
    visible = effective_daily_bars(
        conn, seen, lock_raw=(
            (base.code == code) & base.trade_date.in_(days)
            & base.adj_type.in_(("none", "hfq")) & (base.source == "mairui")
            & (base.source_licence_id == licence) & (base.fetched_at <= seen)
        ),
    )
    b = visible.c
    stmt = (
        select(visible)
        .where(
            b.code == code,
            b.trade_date.in_(days),
            b.adj_type.in_(("none", "hfq")),
            b.source == "mairui",
            b.source_licence_id == licence,
            b.is_suspended.is_(False),
            b.close > 0,
            b.fetched_at <= seen,
        )
        .order_by(b.trade_date, b.adj_type)
    )
    try:
        rows = conn.execute(stmt).mappings().all()
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise ValueError("mairui_hfq_material_busy") from exc
        raise
    paired = {
        (row.trade_date, row.adj_type): row
        for row in rows
        if datetime.combine(row.trade_date, FINAL_AFTER, BEIJING) <= row.fetched_at
    }
    need(len(paired) == 2 * len(days), "mairui_hfq_bars_incomplete")
    return paired


def _price(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _match_hfq(
    hfq: RowMapping,
    trade_day: date,
    receipts: dict[UUID, tuple[RowMapping, dict[date, DailyBar]]],
) -> tuple[UUID, RowMapping]:
    matches = [
        (ident, receipt)
        for ident, (receipt, bars) in receipts.items()
        if (bar := bars.get(trade_day)) is not None
        and receipt.fetched_at == hfq.fetched_at
        and all(getattr(bar, key) == hfq[key] for key in HFQ_FIELDS)
    ]
    if len(matches) != 1:
        raise ValueError("zero_event_db_receipt_mismatch")
    return matches[0]


@dataclass(frozen=True)
class VendorBarEvidence:
    pairs: dict[tuple[date, str], RowMapping]
    prices: dict[date, tuple[Decimal, Decimal, Decimal | None]]
    digest: str


def vendor_bar_evidence(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    proof: ZeroProof,
    days: tuple[date, ...],
    seen: datetime,
) -> VendorBarEvidence:
    receipts = _db_receipts(conn, owner, licence, code, proof, seen)
    pairs = _locked_pairs(conn, licence, code, days, seen)
    prices = {}
    evidence_pairs = []
    used = set()
    for trade_day in days:
        dn, hfq = pairs[trade_day, "none"], pairs[trade_day, "hfq"]
        raw_id, receipt = _match_hfq(hfq, trade_day, receipts)
        used.add(raw_id)
        prices[trade_day] = (dn.close, hfq.close, dn.pre_close)
        evidence_pairs.append(
            [
                trade_day.isoformat(),
                _price(dn.close),
                _price(dn.pre_close) if dn.pre_close is not None else None,
                _utc(dn.fetched_at),
                _price(hfq.close),
                _utc(hfq.fetched_at),
                str(raw_id),
                receipt.body_hash,
            ]
        )
    need(used == receipts.keys(), "zero_event_db_receipt_mismatch")
    digest = horizon_hash_v1(
        {
            "schema": "s2.mairui.hfq-span.v1",
            "licence_id": licence,
            "code": code,
            "coverage_start": proof.start.isoformat(),
            "coverage_end": proof.anchor.isoformat(),
            "trade_dates": [value.isoformat() for value in proof.days],
            "pairs": evidence_pairs,
        }
    )
    return VendorBarEvidence(pairs, prices, digest)


def check_vendor_evidence(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    proof: ZeroProof,
    reference: RowMapping,
    seen: datetime,
) -> None:
    jnfh_at, empty_package = _jnfh(conn, licence, code, proof, seen)
    days = _check_days(conn, code, proof, empty_package)
    evidence = vendor_bar_evidence(conn, owner, licence, code, proof, days, seen)
    reconcile_price_edges(days, evidence.prices, ())
    dn, hfq = evidence.pairs[proof.anchor, "none"], evidence.pairs[proof.anchor, "hfq"]
    need(
        Decimal(reference.payload["close"]) == dn.close
        and stamp(reference.payload.get("fetched_at")) == dn.fetched_at,
        "zero_event_ruling_mismatch",
    )
    need(
        evidence.digest == proof.evidence["hfq_span_sha256"]
        and jnfh_at == stamp(proof.attestation["jnfh_fetched_at"])
        and max(dn.fetched_at, hfq.fetched_at) == stamp(proof.attestation["bars_final_fetched_at"])
        and attestation_digest(proof) == proof.attestation["attestation_sha256"],
        "zero_event_observation_receipt_mismatch",
    )
