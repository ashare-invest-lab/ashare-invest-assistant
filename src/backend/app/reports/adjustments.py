"""Freeze licensed Horizon evidence for report dimensions only."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Connection, RowMapping, select

from app.db.tables.horizon import horizon_input_versions
from app.features import horizon_adjust_factors as af
from app.marketdata.daily_snapshot import active_licence_id, report_bar_cutoff

c = horizon_input_versions.c


def _intact(row: RowMapping) -> bool:
    skip = {"id", "recorded_at", "version_hash", "branches"}
    content = {k: v for k, v in row.items() if k not in skip}
    return af.horizon_hash_v1(content) == str(row.version_hash)


def _capture(
    conn: Connection, owner: UUID, licence: UUID, raw: af.Payload,
    days: list[date], cutoff: datetime,
) -> None:
    code = raw["security_code"]
    heads = [
        r for r in af._visible(conn, owner, licence, code, cutoff)
        if r.scope == "per_licence" and af._overlaps(r, str(days[0]), str(days[-1]))
    ]
    # Do not splice different cumulative series, even if their coverage is adjacent.
    if len(heads) != 1:
        return
    row = heads[0]
    if row.branches != 1 or row.data_date > days[-1] or not _intact(row):
        return
    af.validate_payload(row.payload, row.transform_version)
    p = row.payload
    declared = set(p["trade_dates"])
    if (str(days[-1]) not in declared or af._issue_dates(p, "trade_dates_incomplete")
            or any(str(d) not in declared for d in days if str(d) >= p["coverage_start"])):
        return
    deps = af._dependencies(conn, row.dependency_ids, owner, licence, code)
    bars = {b["trade_date"]: b for b in raw["bars"]}
    for dep in deps:
        if not _intact(dep) or dep.data_date > days[-1]:
            return
        if dep.kind == "daily_bar" and dep.data_date >= days[0]:
            bar = bars.get(str(dep.data_date))
            if (not bar or not bar["is_final"]
                    or Decimal(bar["close"]) != Decimal(dep.payload["close"])):
                return
    if conn.scalar(select(c.id).where(
        c.user_id == owner, c.code == code, af._scope(licence),
        c.supersedes_id.in_(row.dependency_ids), c.available_at <= cutoff,
    ).limit(1)):
        return
    bundle = af.read_adjustment_factors(
        conn, user_id=owner, licence_id=licence, code=code, dates=days, anchor=days[-1],
        as_of=cutoff, snapshot_sha256=p["snapshot_sha256"], version_id=row.id,
    )
    if not bundle.factors or bundle.factors[-1]["date"] != str(days[-1]):
        return
    raw["report_adjustment"] = {
        "snapshot_sha256": bundle.snapshot_sha256,
        "version_id": str(row.id),
        "version_hash": row.version_hash,
        "dependency_ids": [str(i) for i in bundle.dependency_ids],
        "factors": af.to_prepare_factors(bundle),
    }


def freeze(
    conn: Connection, owner: UUID, licence: UUID, instruments: list[af.Payload],
    sessions: list[str], cutoff: datetime,
) -> None:
    if not instruments or not sessions:
        return
    # One indexed probe for the whole pool. No day-by-day SQL.
    codes = set(conn.scalars(select(c.code).where(
        c.user_id == owner, c.licence_id == licence, c.kind == "adjust_factor",
        c.code.in_([i["security_code"] for i in instruments]), c.available_at <= cutoff,
    ).distinct()))
    days = [date.fromisoformat(d) for d in sessions]
    for raw in instruments:
        if raw["security_code"] not in codes:
            continue
        try:
            _capture(conn, owner, licence, raw, days, cutoff)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            # Malformed material must not suppress unadjusted report facts.
            continue


def frozen_factors(
    conn: Connection, owner: UUID, code: str, day: date, now: datetime, raw: af.Payload,
) -> list[af.Payload]:
    proof = raw.get("report_adjustment")
    if not proof:
        return []
    licence = active_licence_id(conn, owner, now)
    if licence is None:
        return []
    # The caller verifies the owned manifest digest. Recheck entitlement without
    # reselecting today's head or placing a licence identifier in the manifest.
    allowed = conn.scalar(select(c.id).where(
        c.id == UUID(proof["version_id"]), c.user_id == owner, c.code == code,
        c.kind == "adjust_factor", c.source == "derived", c.licence_id == licence,
        c.version_hash == proof["version_hash"], c.available_at <= report_bar_cutoff(day, now),
    ))
    return list(proof["factors"]) if allowed else []
