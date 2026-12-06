"""Same-licence supply of Horizon adjustment factors from verified Mairui material (I-B1-2).

One formal entry. The licence's verified JNFH package (one snapshot), its own final raw bars and
the post-adjusted bars that reconcile with them are registered as Horizon input versions at the
instants they actually became visible, and the existing producer derives the factor series.

Nothing here fetches or fills a Horizon row by hand: every version goes through the registration
gate of ``horizon_adjust_factors``, and the material has to pass the package proof of
``adjusted_jnfh_package`` again on every later use.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Connection, Text, cast, select
from sqlalchemy.engine import RowMapping

from app.db.tables.horizon import horizon_input_versions as versions
from app.db.tables.market import daily_bars, raw_payloads, securities
from app.features.horizon_adjust_factors import (
    Payload,
    horizon_hash_v1,
    produce_adjust_factors,
    register_version_at,
)
from app.ingest.adjusted_jnfh_package import (
    JNFH,
    VerifiedJnfhEvent,
    decode_verified_receipt,
    jnfh_params_hash,
    latest_verified_jnfh_package,
    reconcile_bars,
)
from app.ingest.daily_bars import SH_SZ_CODE
from app.marketdata.daily_finality import final_daily_bar_clause
from app.marketdata.daily_snapshot import active_licence_id

INPUT_TRANSFORM = "identity-v1"
RAW_BAR_KEY = "none"
BAR_FIELDS = ("open", "high", "low", "close", "pre_close", "volume", "amount")
EVENT_TERMS = ("cash_per_share", "rights_price", "bonus_ratio", "rights_ratio")


class SupplyRefused(ValueError):  # noqa: N818 - 契约用语「拒绝」
    """Fixed reason; a refused supply leaves nothing behind."""


@dataclass(frozen=True)
class SupplyResult:
    """What the entry left behind for one security of one licence."""

    code: str
    licence_id: UUID
    snapshot_sha256: str
    package_receipt_id: UUID
    trade_dates: tuple[dt.date, ...]
    ex_rights_version_ids: tuple[UUID, ...]
    daily_bar_version_ids: tuple[UUID, ...]
    factor_version_id: UUID
    factors: tuple[tuple[str, str], ...]


def _text(value: object) -> str | None:
    if value is None:
        return None
    number = Decimal(str(value))
    if not number.is_finite():
        raise SupplyRefused("reference_bar_invalid")
    return format(number, "f")


def _raw_bars(
    conn: Connection, *, code: str, licence_id: UUID, seen: dt.datetime
) -> dict[dt.date, RowMapping]:
    """The licence's own final unadjusted bars, one per day, observed no later than ``seen``."""
    b = daily_bars.c
    rows = conn.execute(
        select(daily_bars).where(
            b.code == code, b.source == "mairui", b.source_licence_id == licence_id,
            b.adj_type == "none", final_daily_bar_clause(b.trade_date, b.fetched_at),
            b.fetched_at <= seen,
        ).order_by(b.trade_date)
    ).mappings()
    return {row["trade_date"]: row for row in rows}


def _bar_version(code: str, bar: RowMapping) -> tuple[Payload, str]:
    fields: Payload = {"trade_date": bar["trade_date"].isoformat()}
    for key in BAR_FIELDS:
        fields[key] = _text(bar[key])
    fields["is_suspended"] = bar["is_suspended"]
    receipt = horizon_hash_v1(
        {"code": code, "adj_type": "none", **fields, "fetched_at": bar["fetched_at"]}
    )
    payload: Payload = {
        "code": code, "adj_type": "none", **fields,
        "fetched_at": bar["fetched_at"].isoformat(), "persisted_receipt": receipt,
    }
    return payload, receipt


def _event_version(
    code: str, package_sha256: str, receipt_id: UUID, event: VerifiedJnfhEvent
) -> Payload:
    terms = {key: format(getattr(event, key), "f") for key in EVENT_TERMS}
    return {
        "code": code, "ex_date": event.ex_date.isoformat(),
        "announced_on": event.announced_on.isoformat(), **terms,
        "snapshot_sha256": package_sha256, "event_snapshot_sha256": event.event_digest,
        "raw_payload_id": str(event.raw_payload_id), "package_receipt_id": str(receipt_id),
        # The receipt of the persisted material is the verified package's own origin receipt,
        # the first one from which this event could be referenced.
        "persisted_receipt": str(receipt_id),
        # The recorder's own instant is evidence only; the first referenceable instant is the
        # version's available_at.
        "registered_at": event.registered_at.isoformat(),
    }


def _latest_digests(
    conn: Connection, *, code: str, licence_id: UUID, seen: dt.datetime,
) -> list[str]:
    """Package digests among the processed receipts fetched at the latest instant up to ``seen``."""
    r = raw_payloads.c
    rows = conn.execute(
        select(r.fetched_at, r.body_hash, cast(r.body, Text).label("body_text")).where(
            r.endpoint == JNFH, r.params_hash == jnfh_params_hash(licence_id, code),
            r.status == "200:processed", r.fetched_at <= seen,
        ).order_by(r.fetched_at.desc(), r.id.desc())
    ).mappings().all()
    if not rows:
        return []
    digests: list[str] = []
    for row in rows:
        if row["fetched_at"] != rows[0]["fetched_at"]:
            break
        decoded = decode_verified_receipt(
            body_text=row["body_text"], body_hash=row["body_hash"],
            code=code, licence_id=licence_id,
        )
        if decoded is not None and decoded[0] not in digests:
            digests.append(decoded[0])
    return digests


def _event_version_id(
    conn: Connection, *, user_id: UUID, licence_id: UUID, package_sha256: str,
    receipt_id: UUID, code: str, event: VerifiedJnfhEvent,
) -> UUID:
    return register_version_at(
        conn, user_id=user_id, licence_id=licence_id, kind="ex_rights", source="mairui_jnfh",
        code=code, data_date=event.ex_date, source_key=package_sha256,
        source_version=event.event_digest, transform_version=INPUT_TRANSFORM,
        payload=_event_version(code, package_sha256, receipt_id, event),
        first_seen_at=event.available_at, available_at=event.available_at,
    )


def _bar_version_id(
    conn: Connection, *, user_id: UUID, licence_id: UUID, code: str, bar: RowMapping
) -> UUID:
    payload, receipt = _bar_version(code, bar)
    return register_version_at(
        conn, user_id=user_id, licence_id=licence_id, kind="daily_bar", source="mairui",
        code=code, data_date=bar["trade_date"], source_key=RAW_BAR_KEY, source_version=receipt,
        transform_version=INPUT_TRANSFORM, payload=payload,
        first_seen_at=bar["fetched_at"], available_at=bar["fetched_at"],
    )


def _supply(
    conn: Connection, *, user_id: UUID, licence_id: UUID, code: str, seen: dt.datetime,
    transform_version: str, algo_audit: Payload, integrity_audit: Payload,
) -> SupplyResult:
    if active_licence_id(conn, user_id, seen) != licence_id:
        raise SupplyRefused("licence_unavailable")
    if conn.scalar(select(securities.c.code).where(
        securities.c.code == code, securities.c.type == "stock",
    )) is None:
        raise SupplyRefused("security_unknown")
    package = latest_verified_jnfh_package(conn, code=code, licence_id=licence_id, seen=seen)
    if package is None:
        raise SupplyRefused("jnfh_package_unverified")
    if len(_latest_digests(conn, code=code, licence_id=licence_id, seen=seen)) > 1:
        # Two packages claim the same latest instant; row order cannot pick one of them.
        raise SupplyRefused("jnfh_package_conflict")
    span = reconcile_bars(conn, code=code, licence_id=licence_id, pkg=package, seen=seen)
    if span is None:
        raise SupplyRefused("materials_not_reconciled")
    days = list(span.trade_dates)
    bars = _raw_bars(conn, code=code, licence_id=licence_id, seen=seen)
    if any(day not in bars for day in days):
        raise SupplyRefused("reference_bar_required")
    events = tuple(
        _event_version_id(
            conn, user_id=user_id, licence_id=licence_id,
            package_sha256=package.package_sha256, receipt_id=package.receipt_id,
            code=code, event=event,
        )
        for event in package.events
    )
    raw_ids = tuple(
        _bar_version_id(conn, user_id=user_id, licence_id=licence_id, code=code, bar=bars[day])
        for day in days
    )
    # An announced event only enters the series once its ex-date has passed inside the span.
    effective = [version for event, version in zip(package.events, events, strict=True)
                 if event.ex_date <= days[-1]]
    factor_id = produce_adjust_factors(
        conn, user_id=user_id, licence_id=licence_id, code=code, trade_dates=days,
        ex_rights_version_ids=effective, daily_bar_version_ids=list(raw_ids),
        transform_version=transform_version, algo_audit=algo_audit, integrity_audit=integrity_audit,
    )
    stored = conn.execute(select(versions.c.payload).where(versions.c.id == factor_id)).scalar_one()
    return SupplyResult(
        code=code, licence_id=licence_id, snapshot_sha256=package.package_sha256,
        package_receipt_id=package.receipt_id, trade_dates=tuple(days),
        ex_rights_version_ids=events,
        daily_bar_version_ids=raw_ids, factor_version_id=factor_id,
        factors=tuple((item["date"], item["value"]) for item in stored["factors"]),
    )


def register_jnfh_supply(
    conn: Connection, *, user_id: UUID, licence_id: UUID, code: str, seen: dt.datetime,
    transform_version: str, algo_audit: Payload, integrity_audit: Payload,
) -> SupplyResult:
    """Register one licence's verified material for one security and derive its factor series.

    Everything the entry needs is already stored: the package receipt and its events, the raw
    bars and the post-adjusted bars. ``seen`` is the instant at which the material is read. A
    refusal writes nothing; the same material read again adds no version.
    """
    if seen.utcoffset() is None:
        raise SupplyRefused("timezone_required")
    if not SH_SZ_CODE.fullmatch(code):
        raise SupplyRefused("code_invalid")
    try:
        with conn.begin_nested():
            return _supply(conn, user_id=user_id, licence_id=licence_id, code=code, seen=seen,
                           transform_version=transform_version, algo_audit=algo_audit,
                           integrity_audit=integrity_audit)
    except SupplyRefused:
        raise
    except ValueError as exc:
        raise SupplyRefused(str(exc)) from None
