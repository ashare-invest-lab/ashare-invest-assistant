"""Freeze licensed Horizon evidence for report dimensions only."""

from bisect import bisect_left
from collections.abc import Collection, Sequence
from datetime import date, datetime
from decimal import Decimal
from logging import getLogger
from uuid import UUID

from sqlalchemy import Connection, RowMapping, select

from app.db.tables.horizon import horizon_input_versions
from app.features import horizon_adjust_factors as af
from app.features.horizon_adjust_identity import MAIRUI
from app.features.horizon_adjust_identity import version_intact as _intact
from app.features.horizon_adjust_publication import ReportCandidate, report_selection
from app.features.horizon_zero_events import zero_events
from app.marketdata.daily_snapshot import active_licence_id, report_bar_cutoff

c = horizon_input_versions.c
log = getLogger(__name__)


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
    proof = zero_events(p, row.licence_id)
    if proof is not None:
        source = proof.source
    else:
        if len(events) != len(rights_deps) or len(sources) != 1:
            return False
        source, = sources
    ids = set(row.dependency_ids)
    rights = af._heads(
        conn, c.available_at <= cutoff,
        c.data_date.between(af._day(p["coverage_start"]), min(af._day(p["coverage_end"]), anchor)),
        user_id=row.user_id, code=row.code, kind="ex_rights", source=source,
        licence_id=row.licence_id if source == MAIRUI else None,
        scope="per_licence" if source == MAIRUI else "public",
    )
    if any(r.branches != 1 for r in rights):
        return False
    # A later independent head is not covered by an earlier explicit replacement.
    extra = {
        (r.id, r.source_key) for r in rights
        if r.id not in ids and r.payload.get("retracted") is not True
    }
    if extra and (proof is not None or not extra <= _retired_events(conn, row)):
        return False

    # Only the preceding session of each event is a required reference close.
    days = [af._day(d) for d in p["trade_dates"]]
    positions = {bisect_left(days, day) for day in events}
    preceding = {days[i - 1] for i in positions if i}
    if proof is not None:
        preceding.add(proof.anchor)
    references = af._heads(
        conn, c.data_date.in_(preceding), c.available_at <= cutoff,
        user_id=row.user_id, licence_id=row.licence_id, code=row.code,
        kind="daily_bar", source="mairui", scope="per_licence",
    )
    raw_references = [r for r in references
                      if isinstance(r.payload, dict) and r.payload.get("adj_type") == "none"]
    if proof is not None:
        return len(raw_references) == 1 and raw_references[0].id in ids
    return all(r.id in ids for r in raw_references)


def _ended(row: RowMapping, anchor: date, cutoff: datetime) -> bool:
    if not isinstance(row.payload, dict) or row.available_at >= cutoff:
        return False
    try:
        return af._day(row.payload.get("coverage_end")) < anchor
    except ValueError:
        return False


def _published_head(
    conn: Connection, owner: UUID, licence: UUID, code: str, anchor: date, cutoff: datetime, *,
    first_day: date | None = None,
    selected: Sequence[ReportCandidate] | None = None, allowed_ids: Collection[UUID] | None = None,
) -> RowMapping | None:
    if selected is None:
        selected, _ = report_selection(conn, owner, licence, {code}, anchor, cutoff,
                                       allowed_ids=allowed_ids)
    heads = [
        candidate for candidate in selected
        if candidate.row.code == code and not _ended(candidate.row, anchor, cutoff)
        and (first_day is None or af._overlaps(candidate.row, str(first_day), str(anchor)))
    ]
    # Do not splice different cumulative series, even if their coverage is adjacent.
    if len(heads) != 1 or heads[0].branches != 1:
        return None
    row = heads[0].row
    if row.data_date > anchor or not _intact(row):
        return None
    af.validate_payload(row.payload, row.transform_version)
    return row


def window_qfq_coverage_start(
    conn: Connection, owner: UUID, licence: UUID, code: str, anchor: date, cutoff: datetime,
) -> date | None:
    """Plan a page from a single published head; callers still have to prove its full window."""
    try:
        row = _published_head(conn, owner, licence, code, anchor, cutoff)
        if row is None:
            return None
        floor = af._day(row.payload["coverage_start"])
        return floor if floor <= anchor <= af._day(row.payload["coverage_end"]) else None
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None


def _eligible(
    conn: Connection, owner: UUID, licence: UUID, raw: af.Payload,
    days: list[date], cutoff: datetime, *,
    selected: Sequence[ReportCandidate] | None = None, allowed_ids: Collection[UUID] | None = None,
) -> RowMapping | None:
    code = raw["security_code"]
    row = _published_head(
        conn, owner, licence, code, days[-1], cutoff, first_day=days[0],
        selected=selected, allowed_ids=allowed_ids,
    )
    if row is None:
        return None
    p = row.payload
    declared = set(p["trade_dates"])
    if (str(days[-1]) not in declared or af._issue_dates(p, "trade_dates_incomplete")
            or any(str(d) not in declared for d in days if str(d) >= p["coverage_start"])):
        return None
    deps = af._dependencies(conn, row.dependency_ids, owner, licence, code)
    if af._dependency_scope(deps) != row.scope:
        return None
    bars = {b["trade_date"]: b for b in raw["bars"]}
    # Never upgrade a frozen bar here. Verify explicit N11 receipts against
    # the same licence and factor decision cutoff; legacy archives stay intact.
    revised = {d: b for d, b in bars.items() if "final_fetched_at" in b}
    if revised:
        from app.marketdata.daily_finality import final_owned_daily_bars

        observations = final_owned_daily_bars(
            conn, codes=[code], start=date.fromisoformat(min(revised)),
            end=date.fromisoformat(max(revised)), licence_id=licence, as_of=cutoff,
        )
        matched = {
            str(r["trade_date"]) for r in observations
            if (bar := revised.get(str(r["trade_date"]))) and r["is_final"]
            and not r["is_suspended"] and bar["is_final"]
            and r["fetched_at"] == datetime.fromisoformat(bar["final_fetched_at"])
            and r["first_seen_at"] == datetime.fromisoformat(bar["first_seen_at"])
            and r["close"] == Decimal(bar["close"])
        }
        if matched != revised.keys():
            return None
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
    days: list[date], cutoff: datetime, *, selected: Sequence[ReportCandidate],
) -> None:
    row = _eligible(conn, owner, licence, raw, days, cutoff, selected=selected)
    if row is None:
        return
    bundle = af.read_adjustment_factors(
        conn, user_id=owner, licence_id=licence, code=raw["security_code"], dates=days,
        anchor=days[-1], as_of=cutoff, snapshot_sha256=row.payload["snapshot_sha256"],
        version_id=row.id, allow_zero_events=True,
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
    sessions: list[str], cutoff: datetime, *, selected: Sequence[ReportCandidate] | None = None,
) -> None:
    if not instruments or not sessions:
        return
    days = [date.fromisoformat(d) for d in sessions]
    if selected is None:
        selected, _ = report_selection(
            conn, owner, licence, {i["security_code"] for i in instruments}, days[-1], cutoff,
        )
    by_code: dict[str, list[ReportCandidate]] = {}
    for candidate in selected:
        by_code.setdefault(candidate.row.code, []).append(candidate)
    capture_errors = 0
    for raw in instruments:
        candidates = by_code.get(raw["security_code"])
        if not candidates:
            continue
        try:
            _capture(conn, owner, licence, raw, days, cutoff, selected=candidates)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            # Malformed material must not suppress unadjusted report facts.
            capture_errors += 1
    if capture_errors:
        log.warning("report_adjustment_capture_errors count=%d", capture_errors)


def frozen_factors(
    conn: Connection, owner: UUID, code: str, day: date, now: datetime, raw: af.Payload,
    *, allowed_ids: Collection[UUID] | None = None, eval_cutoff: datetime | None = None,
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
        cutoff = report_bar_cutoff(day, now)
        if eval_cutoff is not None:
            cutoff = min(cutoff, eval_cutoff)
        row = _eligible(conn, owner, licence, raw, days, cutoff, allowed_ids=allowed_ids)
        if (row is None or str(row.id) != proof["version_id"]
                or row.version_hash != proof["version_hash"]
                or row.payload["snapshot_sha256"] != proof["snapshot_sha256"]
                or sorted(map(str, row.dependency_ids)) != proof["dependency_ids"]):
            return []
        return factors
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return []


def select_window_qfq_factors(
    conn: Connection,
    owner: UUID,
    lid: UUID,
    code: str,
    raw_bars: Sequence[af.Payload],
    *,
    first_day: date,
    anchor: date,
    cutoff: datetime,
) -> dict[date, Decimal] | None:
    """Select one published S2 factor version covering [first_day, anchor] for qfq bar reads."""
    if not raw_bars or first_day > anchor:
        return None
    try:
        days = sorted({date.fromisoformat(b["trade_date"]) for b in raw_bars})
        if not days or days[-1] != anchor:
            return None
        raw: af.Payload = {"security_code": code, "bars": list(raw_bars)}
        row = _eligible(conn, owner, lid, raw, days, cutoff)
        if row is None:
            return None
        p = row.payload
        first_iso, anchor_iso = first_day.isoformat(), anchor.isoformat()
        if not (p["coverage_start"] <= first_iso <= anchor_iso <= p["coverage_end"]):
            return None
        bundle = af.read_adjustment_factors(
            conn,
            user_id=owner,
            licence_id=lid,
            code=code,
            dates=days,
            anchor=anchor,
            as_of=cutoff,
            snapshot_sha256=p["snapshot_sha256"],
            version_id=row.id,
            allow_zero_events=True,
        )
        if bundle.gaps or not bundle.factors:
            return None
        if {f["version_id"] for f in bundle.factors} != {row.id}:
            return None
        factors: dict[date, Decimal] = {}
        for item in bundle.factors:
            val = Decimal(str(item["value"]))
            if not val.is_finite() or val <= 0:
                return None
            factors[date.fromisoformat(item["date"])] = val
        if set(factors) != set(days) or anchor not in factors:
            return None
        return factors
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None
