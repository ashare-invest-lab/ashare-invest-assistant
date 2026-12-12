"""Verified single-package JNFH proof, member cross-check, and per-day ratio reconciliation."""

from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Text, cast, select
from sqlalchemy.engine import Connection

from app.bj_offline_volume import _decimal, _trade_date
from app.db.tables.licences import user_data_licences
from app.db.tables.market import ex_rights_events, raw_payloads, trading_calendar
from app.ingest.daily_bars import SH_SZ_CODE
from app.ingest.gbbq import ref_price
from app.marketdata.daily_finality import effective_daily_bars, final_daily_bar_clause

JNFH = "/hscp/jnfh/{code}/"
SHANGHAI = ZoneInfo("Asia/Shanghai")
RECONCILE_TOLERANCE_YUAN = Decimal("0.01")
_EVENT_QUANT = Decimal("0.000001")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def encode_json(value: object) -> str:
    """Encode decimal JSON deterministically without changing numeric tokens into floats."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("invalid upstream number")
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(map(encode_json, value)) + "]"
    if isinstance(value, dict):
        items = (
            json.dumps(k, ensure_ascii=False) + ":" + encode_json(value[k])
            for k in sorted(value)
        )
        return "{" + ",".join(items) + "}"
    return json.dumps(value, allow_nan=False, ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def jnfh_params_hash(licence_id: UUID, code: str) -> str:
    return sha256_hex(f"{licence_id}|{JNFH.format(code=code[:6])}|")


@dataclass(frozen=True)
class ParsedJnfhEvent:
    ex_date: date
    announced_on: date
    cash_per_share: Decimal
    bonus_ratio: Decimal
    rights_price: Decimal
    rights_ratio: Decimal
    event_digest: str


@dataclass(frozen=True)
class VerifiedJnfhEvent:
    ex_date: date
    announced_on: date
    cash_per_share: Decimal
    bonus_ratio: Decimal
    rights_price: Decimal
    rights_ratio: Decimal
    event_digest: str
    raw_payload_id: UUID
    registered_at: datetime
    available_at: datetime


@dataclass(frozen=True)
class VerifiedJnfhPackage:
    package_sha256: str
    receipt_id: UUID
    fetched_at: datetime
    events: tuple[VerifiedJnfhEvent, ...]
    code: str
    licence_id: UUID
    verified_as_of: datetime = field(compare=False)


@dataclass(frozen=True)
class ReconciledSpan:
    trade_dates: tuple[date, ...]
    paired: dict[date, tuple[Decimal, Decimal, datetime]]
    effective_events: tuple[VerifiedJnfhEvent, ...]
    edge_audits: list[dict[str, object]]


def parse_jnfh_package(
    body: object, *, code: str, licence_id: UUID
) -> tuple[str, tuple[ParsedJnfhEvent, ...]]:
    """Validate one full JNFH response and return its order-invariant package digest + events."""
    if not SH_SZ_CODE.fullmatch(code):
        raise ValueError("expected a qualified SH/SZ code")
    if not isinstance(body, list):
        raise ValueError("invalid dividend payload")
    allowed_ids = (code, code[:6], code.replace(".", ""))
    row_jsons: list[str] = []
    by_ex_date: dict[date, ParsedJnfhEvent] = {}
    for row in body:
        if not isinstance(row, dict):
            raise ValueError("invalid dividend row")
        for key in ("code", "dm", "symbol", "secu_code", "security"):
            identity = str(row.get(key, "")).strip().upper()
            if identity and identity not in allowed_ids:
                raise ValueError("dividend identity mismatch")
        encoded = encode_json(row)
        row_jsons.append(encoded)
        if row.get("line") != "实施" or row.get("cdate") in ("--", "", None):
            continue
        announced, ex_day = _trade_date(row.get("sdate")), _trade_date(row["cdate"])
        give, change, send = (_decimal(row.get(k), k) for k in ("give", "change", "send"))
        if min(give, change, send) < 0:
            raise ValueError("negative distribution")
        parsed = ParsedJnfhEvent(
            ex_date=ex_day,
            announced_on=announced,
            cash_per_share=(send / Decimal(10)).quantize(_EVENT_QUANT),
            bonus_ratio=((give + change) / Decimal(10)).quantize(_EVENT_QUANT),
            rights_price=Decimal(0).quantize(_EVENT_QUANT),
            rights_ratio=Decimal(0).quantize(_EVENT_QUANT),
            event_digest=sha256_hex(f"mairui_jnfh|{licence_id}|{encoded}"),
        )
        prior = by_ex_date.get(ex_day)
        if prior is not None:
            if (
                prior.announced_on, prior.cash_per_share, prior.bonus_ratio,
                prior.rights_price, prior.rights_ratio,
            ) != (
                parsed.announced_on, parsed.cash_per_share, parsed.bonus_ratio,
                parsed.rights_price, parsed.rights_ratio,
            ):
                raise ValueError("conflicting dividend event")
            if parsed.event_digest < prior.event_digest:
                by_ex_date[ex_day] = parsed
        else:
            by_ex_date[ex_day] = parsed
    canonical_rows = [json.loads(r, parse_float=Decimal) for r in sorted(set(row_jsons))]
    package_sha256 = sha256_hex(
        encode_json(
            {
                "kind": "mairui_jnfh_package.v1",
                "endpoint": JNFH,
                "code": code,
                "licence_id": str(licence_id),
                "rows": canonical_rows,
            }
        )
    )
    return package_sha256, tuple(by_ex_date[d] for d in sorted(by_ex_date))


def decode_verified_receipt(
    *, body_text: str | None, body_hash: str | None, code: str, licence_id: UUID
) -> tuple[str, tuple[ParsedJnfhEvent, ...]] | None:
    if (
        not isinstance(body_text, str)
        or not isinstance(body_hash, str)
        or not _HEX64.fullmatch(body_hash)
    ):
        return None
    try:
        parsed_body = json.loads(body_text, parse_float=Decimal)
        if sha256_hex(encode_json(parsed_body)) != body_hash:
            return None
        return parse_jnfh_package(parsed_body, code=code, licence_id=licence_id)
    except (ValueError, TypeError):
        return None


_DecodedReceipt = tuple[str, tuple[ParsedJnfhEvent, ...], datetime]


def _load_decoded_receipts(
    conn: Connection,
    *,
    code: str,
    licence_id: UUID,
    seen: datetime,
    ids: Sequence[UUID] | None = None,
) -> tuple[list[UUID], dict[UUID, _DecodedReceipt]]:
    r = raw_payloads.c
    stmt = select(r.id, r.fetched_at, r.body_hash, cast(r.body, Text).label("body_text")).where(
        r.endpoint == JNFH,
        r.params_hash == jnfh_params_hash(licence_id, code),
        r.status == "200:processed",
        r.fetched_at <= seen,
    )
    if ids is not None:
        stmt = stmt.where(r.id.in_(tuple(ids)))
    rows = conn.execute(stmt.order_by(r.fetched_at.desc(), r.id.desc())).mappings().all()
    ordered_ids: list[UUID] = []
    decoded_by_id: dict[UUID, _DecodedReceipt] = {}
    for rec in rows:
        ordered_ids.append(rec["id"])
        fetched = rec["fetched_at"]
        if not isinstance(fetched, datetime) or fetched.utcoffset() is None or fetched > seen:
            continue
        decoded = decode_verified_receipt(
            body_text=rec["body_text"], body_hash=rec["body_hash"], code=code, licence_id=licence_id
        )
        if decoded is not None:
            decoded_by_id[rec["id"]] = (decoded[0], decoded[1], fetched)
    return ordered_ids, decoded_by_id


def _event_visible_at(
    announced_on: date, registered_at: datetime, fetched_at: datetime
) -> datetime:
    avail_930 = datetime.combine(announced_on, datetime.min.time(), tzinfo=SHANGHAI).replace(
        hour=9, minute=30
    )
    return max(registered_at, avail_930, fetched_at)


def latest_verified_jnfh_package(
    conn: Connection, *, code: str, licence_id: UUID, seen: datetime
) -> VerifiedJnfhPackage | None:
    """Resolve the latest complete, same-request JNFH package visible at ``seen``."""
    if seen.utcoffset() is None or not SH_SZ_CODE.fullmatch(code):
        return None
    ordered_ids, decoded_by_id = _load_decoded_receipts(
        conn, code=code, licence_id=licence_id, seen=seen
    )
    if not ordered_ids:
        return None
    latest_id = ordered_ids[0]
    latest_decoded = decoded_by_id.get(latest_id)
    if latest_decoded is None:
        return None
    package_sha256, pkg_events, latest_fetched = latest_decoded
    if not pkg_events:
        return None
    origin_id, origin_fetched = latest_id, latest_fetched
    for rec_id in ordered_ids[1:]:
        older = decoded_by_id.get(rec_id)
        if older is None or older[0] != package_sha256:
            break
        origin_id, origin_fetched = rec_id, older[2]

    e = ex_rights_events.c
    db_rows = (
        conn.execute(
            select(ex_rights_events).where(
                e.code == code,
                e.source == "mairui_jnfh",
                e.source_licence_id == licence_id,
                e.registered_at <= seen,
            )
        )
        .mappings()
        .all()
    )
    by_key = {(row["ex_date"], str(row["snapshot_sha256"])): row for row in db_rows}
    expected_keys = {(ev.ex_date, ev.event_digest) for ev in pkg_events}
    if any(
        row["raw_payload_id"] == latest_id
        and (row["ex_date"], str(row["snapshot_sha256"])) not in expected_keys
        for row in db_rows
    ):
        return None
    verified_events: list[VerifiedJnfhEvent] = []
    for ev in pkg_events:
        matched = by_key.get((ev.ex_date, ev.event_digest))
        if matched is None:
            return None
        raw_id, registered, announced = (
            matched["raw_payload_id"], matched["registered_at"], matched["announced_on"],
        )
        if (
            not isinstance(raw_id, UUID)
            or raw_id not in decoded_by_id
            or decoded_by_id[raw_id][2] > latest_fetched
            or ev not in decoded_by_id[raw_id][1]
            or not isinstance(registered, datetime)
            or registered.utcoffset() is None
            or registered > seen
            or announced != ev.announced_on
            or (
                matched["cash_per_share"], matched["bonus_ratio"],
                matched["rights_price"], matched["rights_ratio"],
            )
            != (ev.cash_per_share, ev.bonus_ratio, ev.rights_price, ev.rights_ratio)
        ):
            return None
        first_seen = _event_visible_at(announced, registered, origin_fetched)
        if first_seen > seen:
            return None
        verified_events.append(
            VerifiedJnfhEvent(
                ex_date=ev.ex_date, announced_on=ev.announced_on,
                cash_per_share=ev.cash_per_share, bonus_ratio=ev.bonus_ratio,
                rights_price=ev.rights_price, rights_ratio=ev.rights_ratio,
                event_digest=ev.event_digest, raw_payload_id=raw_id,
                registered_at=registered, available_at=first_seen,
            )
        )
    return VerifiedJnfhPackage(
        package_sha256, origin_id, origin_fetched, tuple(verified_events),
        code=code, licence_id=licence_id, verified_as_of=seen,
    )


def verify_jnfh_dependency_proof(
    conn: Connection,
    *,
    user_id: UUID,
    licence_id: UUID,
    code: str,
    payload: Mapping[str, object],
    available_at: datetime,
) -> bool:
    """Verify one per-licence mairui_jnfh dependency against its raw package and origin receipt."""
    if available_at.utcoffset() is None or not SH_SZ_CODE.fullmatch(code):
        return False
    lic = user_data_licences.c
    if (
        conn.scalar(
            select(lic.id).where(
                lic.id == licence_id, lic.user_id == user_id,
                lic.provider == "mairui", lic.deleted_at.is_(None),
            )
        )
        is None
    ):
        return False
    try:
        pkg_id = UUID(str(payload["package_receipt_id"]))
        raw_id = UUID(str(payload["raw_payload_id"]))
        pkg_sha = str(payload.get("package_sha256") or payload["snapshot_sha256"])
        ev_sha = str(payload["event_snapshot_sha256"])
        ex_day = date.fromisoformat(str(payload["ex_date"]))
        terms = tuple(
            Decimal(str(payload[k])).quantize(_EVENT_QUANT)
            for k in ("cash_per_share", "bonus_ratio", "rights_price", "rights_ratio")
        )
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return False
    if not (_HEX64.fullmatch(pkg_sha) and _HEX64.fullmatch(ev_sha)):
        return False
    _, decoded = _load_decoded_receipts(
        conn, code=code, licence_id=licence_id, seen=available_at, ids=(pkg_id, raw_id)
    )
    if pkg_id not in decoded or raw_id not in decoded:
        return False
    dec_pkg_sha, pkg_events, pkg_fetched = decoded[pkg_id]
    _, origin_events, origin_fetched = decoded[raw_id]
    if dec_pkg_sha != pkg_sha or origin_fetched > pkg_fetched:
        return False
    ev = next((x for x in pkg_events if x.ex_date == ex_day and x.event_digest == ev_sha), None)
    if ev is None or ev not in origin_events:
        return False
    if "announced_on" in payload and payload["announced_on"] != ev.announced_on.isoformat():
        return False
    if (ev.cash_per_share, ev.bonus_ratio, ev.rights_price, ev.rights_ratio) != terms:
        return False
    e = ex_rights_events.c
    ev_row = (
        conn.execute(
            select(ex_rights_events).where(
                e.code == code, e.ex_date == ex_day, e.source == "mairui_jnfh",
                e.source_licence_id == licence_id, e.snapshot_sha256 == ev_sha,
                e.raw_payload_id == raw_id, e.registered_at <= available_at,
            )
        )
        .mappings()
        .first()
    )
    if ev_row is None or ev_row["announced_on"] != ev.announced_on:
        return False
    registered = ev_row["registered_at"]
    if not isinstance(registered, datetime) or registered.utcoffset() is None:
        return False
    visible_at = _event_visible_at(ev.announced_on, registered, max(origin_fetched, pkg_fetched))
    if visible_at > available_at:
        return False
    return (
        ev_row["cash_per_share"], ev_row["bonus_ratio"],
        ev_row["rights_price"], ev_row["rights_ratio"],
    ) == terms



@dataclass(frozen=True)
class PriceEdge:
    prior: date
    current: date
    events: tuple[date, ...]
    observed: Decimal
    expected: Decimal
    implied_ref: Decimal
    expected_ref: Decimal

    def audit(self) -> dict[str, object]:
        return {
            "prev_date": self.prior.isoformat(), "date": self.current.isoformat(),
            "events": [d.isoformat() for d in self.events],
            "observed_step": str(self.observed.quantize(_EVENT_QUANT)),
            "expected_step": str(self.expected.quantize(_EVENT_QUANT)),
            "implied_ref": str(self.implied_ref.quantize(_EVENT_QUANT)),
            "expected_ref": str(self.expected_ref.quantize(_EVENT_QUANT)),
            "diff_yuan": str(abs(self.implied_ref - self.expected_ref).quantize(_EVENT_QUANT)),
        }


def reconcile_price_edges(
    days: Sequence[date],
    pairs: Mapping[date, tuple[Decimal, Decimal, Decimal | None]],
    events: Sequence[ParsedJnfhEvent | VerifiedJnfhEvent],
    *, cumulative: bool = True,
) -> list[PriceEdge]:
    """Return unrounded per-edge factors after the observed ratios meet both tolerances."""
    if not days or any(pairs[d][0] <= 0 or pairs[d][1] <= 0 for d in days):
        raise ValueError("mairui_reconcile_mismatch")
    ordered = sorted(events, key=lambda ev: (ev.ex_date, ev.event_digest))
    steps = []
    total_expected = Decimal(1)
    limit = RECONCILE_TOLERANCE_YUAN
    for prior, current in pairwise(days):
        raw_prior, hfq_prior, _ = pairs[prior]
        raw_cur, hfq_cur, pre_close = pairs[current]
        observed = (hfq_cur / raw_cur) / (hfq_prior / raw_prior)
        edge = [ev for ev in ordered if prior < ev.ex_date <= current]
        expected_ref = raw_prior
        for ev in edge:
            expected_ref = ref_price(
                expected_ref, ev.cash_per_share, ev.rights_price, ev.bonus_ratio, ev.rights_ratio,
            )
            if expected_ref <= 0:
                raise ValueError("mairui_reconcile_mismatch")
        expected = raw_prior / expected_ref
        implied_ref = raw_prior / observed
        if (abs(implied_ref - expected_ref) > limit
                or (not edge and pre_close is not None and abs(pre_close - raw_prior) > limit)):
            raise ValueError("mairui_reconcile_mismatch")
        steps.append(PriceEdge(prior, current, tuple(ev.ex_date for ev in edge),
                               observed, expected, implied_ref, expected_ref))
        total_expected *= expected
    if cumulative:
        raw_first, hfq_first, _ = pairs[days[0]]
        raw_last, hfq_last, _ = pairs[days[-1]]
        ratio = (hfq_last / raw_last) / (hfq_first / raw_first) / total_expected
        if abs(raw_first * ratio - raw_first) > limit or abs(raw_last / ratio - raw_last) > limit:
            raise ValueError("mairui_reconcile_mismatch")
    return steps

def reconcile_bars(
    conn: Connection, *, code: str, licence_id: UUID,
    pkg: VerifiedJnfhPackage | None, seen: datetime,
) -> ReconciledSpan | None:
    """Pair same-licence final closes visible at seen over a hole-free calendar and check edges."""
    if pkg is None or seen.utcoffset() is None or pkg.code != code or pkg.licence_id != licence_id:
        return None
    # A different cutoff can expose an earlier receipt or a superseding revision.
    if pkg.verified_as_of != seen and pkg != latest_verified_jnfh_package(
        conn, code=code, licence_id=licence_id, seen=seen
    ):
        return None
    b = effective_daily_bars(conn, seen).c
    rows = conn.execute(
        select(b.trade_date, b.close, b.adj_type, b.fetched_at).where(
            b.code == code, b.source == "mairui",
            b.source_licence_id == licence_id, b.adj_type.in_(("none", "hfq")),
            b.is_suspended.is_(False),
            final_daily_bar_clause(b.trade_date, b.fetched_at),
            b.fetched_at <= seen,
        )
    ).mappings()
    none_by_day: dict[date, tuple[Decimal, datetime]] = {}
    hfq_by_day: dict[date, tuple[Decimal, datetime]] = {}
    for row in rows:
        fetched, close = row["fetched_at"], row["close"]
        if (
            not isinstance(fetched, datetime)
            or fetched.utcoffset() is None
            or not isinstance(close, Decimal)
            or close <= 0
        ):
            continue
        target = none_by_day if row["adj_type"] == "none" else hfq_by_day
        target[row["trade_date"]] = (close, fetched)
    paired = {
        day: (none_by_day[day][0], hfq_by_day[day][0], max(none_by_day[day][1], hfq_by_day[day][1]))
        for day in sorted(none_by_day.keys() & hfq_by_day.keys())
    }
    if len(paired) < 2:
        return None
    first_day, last_day = min(paired), max(paired)
    cal_rows = conn.execute(
        select(trading_calendar.c.date, trading_calendar.c.is_open)
        .where(trading_calendar.c.date.between(first_day, last_day))
        .order_by(trading_calendar.c.date)
    ).all()
    if len(cal_rows) != (last_day - first_day).days + 1:
        return None
    cal_days = tuple(day for day, opened in cal_rows if opened)
    if len(cal_days) < 2 or cal_days[0] != first_day or cal_days[-1] != last_day:
        return None
    if any(day not in paired for day in cal_days):
        return None

    today_sh = seen.astimezone(SHANGHAI).date()
    effective = tuple(ev for ev in pkg.events if ev.ex_date <= min(last_day, today_sh))
    if not effective or any(ev.ex_date <= first_day for ev in effective):
        return None
    for ev in effective:
        idx = bisect_left(cal_days, ev.ex_date)
        if idx == 0 or cal_days[idx - 1] not in paired:
            return None

    closes = {day: (raw, hfq, None) for day, (raw, hfq, _) in paired.items()}
    try:
        edges = reconcile_price_edges(cal_days, closes, effective, cumulative=False)
    except (ValueError, ArithmeticError):
        return None
    return ReconciledSpan(cal_days, paired, effective, [edge.audit() for edge in edges])
