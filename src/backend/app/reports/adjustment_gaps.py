"""Classify a report's missing adjustments using its captured selection."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, Connection, RowMapping, and_, any_, cast, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.db.tables.horizon import horizon_input_versions
from app.db.tables.realtime import pipeline_runs
from app.features.horizon_adjust_factors import Payload
from app.features.horizon_adjust_identity import version_intact
from app.features.horizon_adjust_publication import (
    read_selection,
    report_selection,
    terminal_batch_clause,
    terminal_batch_order,
)
from app.features.horizon_zero_events import hex_digest, identifier
from app.marketdata.daily_bars import daily_universe
from app.marketdata.daily_finality import effective_daily_bars, final_daily_bar_clause
from app.marketdata.daily_snapshot import AdjustmentContext, active_licence_id, report_bar_cutoff

UNBOUND = "adjust_licence_unbound"
REFUSED = "adjust_reader_refused"
HELD = "adjust_held"
NO_BARS = "adjust_no_bars"
NOT_RUN = "adjust_not_run"

_OMITTED_NO_BARS = {"daily_bars_missing", "daily_bars_not_final", "daily_bars_after_asof"}
_BATCH_NO_BARS = {
    "reference_bar_required",
    "mairui_hfq_bars_incomplete",
    "mairui_hfq_licence_conflict",
    "mairui_upstream_timeout_db",
}
_BATCH_CALENDAR = {"window_calendar_incomplete", "reference_calendar_missing"}
_BATCH_PROOF = {
    "mairui_jnfh_missing",
    "mairui_jnfh_malformed",
    "mairui_jnfh_unimplemented_in_window",
    "mairui_jnfh_coverage_short",
    "mairui_single_day_window_refused",
    "mairui_reconcile_mismatch",
    "mairui_hfq_malformed",
    "mairui_upstream_timeout_jnfh",
    "mairui_egress_busy",
    "mairui_rate_or_pause_denied",
    "halt_present",
    "event_head_conflict",
    # Other proof-class refusals C2 records (contract §1.2 rank 7): a conflicting reference head,
    # an out-of-order snapshot, a zero-event receipt or ruling that does not match, an unverified
    # JNFH dependency, a conflicting active zero-event head, and busy evidence material.
    "reference_head_conflict",
    "snapshot_out_of_order",
    "zero_event_observation_receipt_mismatch",
    "zero_event_db_receipt_mismatch",
    "zero_event_ruling_missing",
    "zero_event_ruling_stale",
    "zero_event_ruling_mismatch",
    "unverified_jnfh_dependency",
    "zero_event_active_head",
    "mairui_hfq_material_busy",
}


def _factor_identity(owner: UUID, code: str, day: date) -> ColumnElement[bool]:
    c = horizon_input_versions.c
    return and_(
        c.user_id == owner,
        c.code == code,
        c.data_date == day,
        c.kind == "adjust_factor",
        c.scope == "per_licence",
        c.source == "derived",
    )


def _original_factor(
    conn: Connection, owner: UUID, code: str, day: date, proof: object,
) -> RowMapping | None:
    if not isinstance(proof, dict) or not hex_digest(proof.get("version_hash")):
        return None
    try:
        version = identifier(proof["version_id"])
    except (KeyError, ValueError):
        return None
    c = horizon_input_versions.c
    row = conn.execute(select(horizon_input_versions).where(
        _factor_identity(owner, code, day),
        c.id == version,
        c.version_hash == proof.get("version_hash"),
        c.licence_id.is_not(None),
    )).mappings().one_or_none()
    return row if row is not None and version_intact(row) else None


def _has_final_bar(
    conn: Connection, code: str, day: date, licence: UUID, cutoff: datetime,
) -> bool:
    c = effective_daily_bars(conn, cutoff).c
    return conn.scalar(select(c.code).where(
        c.code == code,
        c.trade_date == day,
        c.adj_type == "none",
        c.source == "mairui",
        c.source_licence_id == licence,
        final_daily_bar_clause(c.trade_date, c.fetched_at),
        c.fetched_at <= cutoff,
        or_(
            c.is_suspended.is_(True),
            and_(
                c.open.is_not(None), c.high.is_not(None), c.low.is_not(None), c.close.is_not(None),
            ),
        ),
    )) is not None


def _batch_gap(
    conn: Connection,
    owner: UUID,
    code: str,
    day: date,
    licence: UUID | None,
    cutoff: datetime,
    receipt: UUID | None,
    *,
    legacy: bool,
) -> str:
    if receipt is None and not (legacy and licence is not None):
        return NOT_RUN
    c = pipeline_runs.c
    stmt = select(c.stats).where(terminal_batch_clause(owner, day, cutoff))
    if legacy:
        stmt = stmt.order_by(*terminal_batch_order()).limit(1)
    else:
        stmt = stmt.where(c.id == receipt)
    stats = conn.scalar(stmt)
    if not isinstance(stats, dict) or stats.get("reason") == "daily_adjustment_batch_failed":
        return NOT_RUN
    if licence is None or stats.get("licence_id") != str(licence):
        return NOT_RUN
    outcomes = stats.get("outcomes")
    cause = outcomes.get(code) if isinstance(outcomes, dict) else None
    if cause is None:
        cause = stats.get("reason")
    if not isinstance(cause, str):
        return NOT_RUN
    if cause == "zero_event_after_retraction":
        return HELD
    if cause in _BATCH_NO_BARS:
        return NO_BARS
    if cause in _BATCH_CALENDAR:
        return "adjust_calendar_incomplete"
    if cause in _BATCH_PROOF:
        return "adjust_proof_missing"
    return NOT_RUN


def classify(
    conn: Connection,
    owner: UUID,
    code: str,
    day: date,
    now: datetime,
    *,
    snapshot: RowMapping | None,
    context: AdjustmentContext | None,
    raw: Payload | None,
    factors_found: bool,
    in_snapshot: bool,
) -> str:
    """Called only when the report has no adjusted close. A legacy licence needs a proof.

    ``raw`` is the instrument on display. ``in_snapshot`` tells whether the selected owned row
    carries it; when it does not (an older offline row supplies the prices, or no row does), ranks
    1b and 3 treat the code as outside the selected snapshot."""
    proof = raw.get("report_adjustment") if raw is not None else None
    original = _original_factor(conn, owner, code, day, proof)
    cutoff = report_bar_cutoff(day, now)
    legacy = snapshot is not None and context is None
    if context is not None:
        licence, cutoff = context.licence_id, context.cutoff
        candidates, batch = context.eligible_ids, context.batch_receipt_id
    else:
        candidates, batch = frozenset(), None
        if snapshot is None:
            licence = active_licence_id(conn, owner, now)
        else:
            cutoff = min(cutoff, snapshot["created_at"])
            licence = original.licence_id if original is not None else None

    if original is not None and not factors_found:
        if original.licence_id != active_licence_id(conn, owner, now):
            return UNBOUND
        if original.id in candidates or (
            legacy and original.available_at <= cutoff
            and read_selection(
                conn, owner, code, horizon_input_versions.c.scope == "per_licence",
                cutoff, original.id,
            )
        ):
            return REFUSED

    omitted = next(
        (entry["issue"].partition(":")[0] for entry in snapshot["items"]["omitted"]
         if entry["security_code"] == code),
        None,
    ) if snapshot is not None else None
    if omitted == "owned_snapshot_licence_unbound" or (not legacy and licence is None):
        return UNBOUND
    outside_snapshot = not in_snapshot and omitted is None
    if code.endswith(".BJ") or (outside_snapshot and code not in daily_universe(conn, owner, day)):
        return HELD
    if omitted == "security_board_missing":
        return "adjust_board_missing"
    if omitted in _OMITTED_NO_BARS or (
        outside_snapshot and licence is not None
        and not _has_final_bar(conn, code, day, licence, cutoff)
    ):
        return NO_BARS

    if snapshot is None:
        chosen, batch = report_selection(conn, owner, licence, {code}, day, cutoff)
        if any(candidate.row.data_date == day for candidate in chosen):
            return REFUSED
    elif proof is None and licence is not None and candidates:
        c = horizon_input_versions.c
        if conn.scalar(select(c.id).where(
            _factor_identity(owner, code, day), c.licence_id == licence,
            c.id == any_(cast(list(candidates), ARRAY(PG_UUID))),
        ).limit(1)) is not None:
            return REFUSED

    return _batch_gap(conn, owner, code, day, licence, cutoff, batch, legacy=legacy)
