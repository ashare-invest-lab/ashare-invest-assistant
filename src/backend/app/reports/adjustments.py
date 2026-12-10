"""Freeze licensed Horizon evidence for report dimensions only."""

from bisect import bisect_left
from datetime import date, datetime
from decimal import Decimal
from logging import getLogger
from uuid import UUID

from sqlalchemy import Connection, RowMapping, select

from app.db.tables.horizon import horizon_input_versions
from app.features import horizon_adjust_factors as af
from app.marketdata.daily_snapshot import active_licence_id, report_bar_cutoff

c = horizon_input_versions.c
log = getLogger(__name__)


def _intact(row: RowMapping) -> bool:
    skip = {"id", "recorded_at", "version_hash", "branches"}
    content = {k: v for k, v in row.items() if k not in skip}
    return af.horizon_hash_v1(content) == str(row.version_hash)


def _retired_events(conn: Connection, row: RowMapping) -> set[tuple[UUID, str]]:
    """A snapshot change leaves the old event heads in their own source keys."""
    if row.supersedes_id is None:
        return set()
    series = conn.execute(select(*c).where(
        c.user_id == row.user_id, c.licence_id == row.licence_id, c.code == row.code,
        c.kind == row.kind, c.source == row.source, c.source_key == row.source_key,
        c.data_date == row.data_date, c.available_at <= row.available_at,
    )).mappings()
    history = {v.id: v for v in series}
    retired: set[tuple[UUID, str]] = set()
    current = row
    while (prior := history.pop(current.supersedes_id, None)) is not None:
        if prior.available_at > current.available_at or not _intact(prior):
            break
        sha = prior.payload["snapshot_sha256"]
        if sha != row.payload["snapshot_sha256"]:
            retired.update((i, sha) for i in prior.dependency_ids)
        current = prior
    return retired


def _materials_current(
    conn: Connection, row: RowMapping, deps: list[RowMapping], anchor: date, cutoff: datetime,
) -> bool:
    p = row.payload
    events = af._check_materials(deps, p)
    rights_deps = [d for d in deps if d.kind == "ex_rights"]
    sources = {d.source for d in rights_deps}
    if len(events) != len(rights_deps) or len(sources) != 1:
        return False
    source, = sources
    ids = set(row.dependency_ids)
    rights = af._heads(
        conn, af._scope(row.licence_id), c.scope != "synthetic", c.available_at <= cutoff,
        c.data_date.between(af._day(p["coverage_start"]), min(af._day(p["coverage_end"]), anchor)),
        user_id=row.user_id, code=row.code, kind="ex_rights", source=source,
    )
    if any(r.branches != 1 for r in rights):
        return False
    # A later independent head is not covered by an earlier explicit replacement.
    extra = {
        (r.id, r.source_key) for r in rights
        if r.id not in ids and r.payload.get("retracted") is not True
    }
    if extra and not extra <= _retired_events(conn, row):
        return False

    # Only the preceding session of each event is a required reference close.
    days = [af._day(d) for d in p["trade_dates"]]
    positions = {bisect_left(days, day) for day in events}
    preceding = {days[i - 1] for i in positions if i}
    references = af._heads(
        conn, c.data_date.in_(preceding), c.available_at <= cutoff,
        user_id=row.user_id, licence_id=row.licence_id, code=row.code,
        kind="daily_bar", source="mairui", scope="per_licence",
    )
    return all(r.id in ids for r in references
               if isinstance(r.payload, dict) and r.payload.get("adj_type") == "none")


def _ended(row: RowMapping, anchor: date, cutoff: datetime) -> bool:
    if not isinstance(row.payload, dict) or row.available_at >= cutoff:
        return False
    try:
        return af._day(row.payload.get("coverage_end")) < anchor
    except ValueError:
        return False


def _eligible(
    conn: Connection, owner: UUID, licence: UUID, raw: af.Payload,
    days: list[date], cutoff: datetime,
) -> RowMapping | None:
    code = raw["security_code"]
    heads = [
        r for r in af._visible(conn, owner, licence, code, cutoff)
        if r.scope == "per_licence" and not _ended(r, days[-1], cutoff)
        and af._overlaps(r, str(days[0]), str(days[-1]))
    ]
    # Do not splice different cumulative series, even if their coverage is adjacent.
    if len(heads) != 1:
        return None
    row = heads[0]
    if row.branches != 1 or row.data_date > days[-1] or not _intact(row):
        return None
    af.validate_payload(row.payload, row.transform_version)
    p = row.payload
    declared = set(p["trade_dates"])
    if (str(days[-1]) not in declared or af._issue_dates(p, "trade_dates_incomplete")
            or any(str(d) not in declared for d in days if str(d) >= p["coverage_start"])):
        return None
    deps = af._dependencies(conn, row.dependency_ids, owner, licence, code)
    if af._dependency_scope(deps) != row.scope:
        return None
    bars = {b["trade_date"]: b for b in raw["bars"]}
    for dep in deps:
        receipt = dep.payload.get("persisted_receipt")
        if (not _intact(dep) or dep.data_date > days[-1] or dep.available_at > row.available_at
                or not isinstance(receipt, str) or not receipt.strip()):
            return None
        if dep.kind == "ex_rights" and (
            dep.source_key != dep.payload.get("snapshot_sha256")
            or dep.payload.get("ex_date") != str(dep.data_date)
        ):
            return None
        if dep.kind == "daily_bar" and dep.source_key != "none":
            return None
        if dep.kind == "daily_bar" and dep.data_date >= days[0]:
            bar = bars.get(str(dep.data_date))
            if (not bar or not bar["is_final"]
                    or Decimal(bar["close"]) != Decimal(dep.payload["close"])):
                return None
    if conn.scalar(select(c.id).where(
        c.user_id == owner, c.code == code, af._scope(licence),
        c.supersedes_id.in_(row.dependency_ids), c.available_at <= cutoff,
    ).limit(1)):
        return None
    return row if _materials_current(conn, row, deps, days[-1], cutoff) else None


def _capture(
    conn: Connection, owner: UUID, licence: UUID, raw: af.Payload,
    days: list[date], cutoff: datetime,
) -> None:
    row = _eligible(conn, owner, licence, raw, days, cutoff)
    if row is None:
        return
    bundle = af.read_adjustment_factors(
        conn, user_id=owner, licence_id=licence, code=raw["security_code"], dates=days,
        anchor=days[-1], as_of=cutoff, snapshot_sha256=row.payload["snapshot_sha256"],
        version_id=row.id,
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
    capture_errors = 0
    for raw in instruments:
        if raw["security_code"] not in codes:
            continue
        try:
            _capture(conn, owner, licence, raw, days, cutoff)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            # Malformed material must not suppress unadjusted report facts.
            capture_errors += 1
    if capture_errors:
        log.warning("report_adjustment_capture_errors count=%d", capture_errors)


def frozen_factors(
    conn: Connection, owner: UUID, code: str, day: date, now: datetime, raw: af.Payload,
) -> list[af.Payload]:
    proof = raw.get("report_adjustment")
    if not proof:
        return []
    licence = active_licence_id(conn, owner, now)
    if licence is None:
        return []
    # A content-addressed rebuild can reuse an older snapshot without a proof.
    # The newest creation timestamp alone cannot authorize the intervening proof.
    # Only veto frozen factors here. Never fill from newly arrived versions.
    try:
        factors = list(proof["factors"])
        days = [date.fromisoformat(f["date"]) for f in factors]
        if not days or days[-1] != day or raw["security_code"] != code:
            return []
        row = _eligible(conn, owner, licence, raw, days, report_bar_cutoff(day, now))
        if (row is None or str(row.id) != proof["version_id"]
                or row.version_hash != proof["version_hash"]
                or row.payload["snapshot_sha256"] != proof["snapshot_sha256"]
                or sorted(map(str, row.dependency_ids)) != proof["dependency_ids"]):
            return []
        return factors
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return []
