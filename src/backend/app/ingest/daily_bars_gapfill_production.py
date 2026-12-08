"""Read-only evidence for the opt-in personal daily-bar consumer."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass
from functools import partial

from redis import Redis
from sqlalchemy import Connection, and_, func, or_, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import MultipleResultsFound

from app.aggregates.service import select_account
from app.bj_offline_volume import CodeReject, market_of
from app.config import Settings
from app.db.tables.accounts import holdings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import (
    daily_bars,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest.daily_bars_gapfill import (
    CoverageUnverifiedError,
    DailyGap,
    GapfillInputs,
    Observation,
    OriginalRequests,
    QuotaEvidence,
    UnverifiedRange,
    proven_unsent,
)
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata import daily_bars_gaps as gaps
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_finality import final_at, is_final_daily_bar, missing_daily_fields
from app.marketdata.daily_snapshot import active_licence_id


@dataclass(frozen=True)
class ApprovedScope:
    """One authenticated version of the owner's roster and authorized dates.

    codes is the materialized positive holdings / active watchlist union at frozen_at.
    binding_days requires historical owner/hold evidence from the controlled reader.
    None denotes missing evidence, including an unexpandable date rule.
    """

    owner: uuid.UUID
    licence: uuid.UUID
    version: str
    frozen_at: dt.datetime
    dates: frozenset[dt.date] | None
    codes: frozenset[str] | None
    binding_days: frozenset[dt.date]
    historical_cutoff: dt.time | None = None
    frozen_holdings: frozenset[str] | None = None


ScopeReader = Callable[[Connection, dt.datetime, uuid.UUID | None], Iterable[ApprovedScope] | None]


def _open_days(
    conn: Connection, dates: frozenset[dt.date], only: dt.date | None = None
) -> dict[dt.date, bool] | None:
    if not dates:
        return {}
    first, last = min(dates), max(dates)
    c = trading_calendar.c
    count = conn.scalar(
        select(func.count()).select_from(trading_calendar).where(c.date.between(first, last))
    )
    if count != (last - first).days + 1:
        return None
    return dict(
        conn.execute(
            select(c.date, c.is_open).where(c.date.in_((only,) if only is not None else dates))
        ).all()
    )


def _owner_status(
    conn: Connection, scope: ApprovedScope, cutoff: dt.datetime, now: dt.datetime
) -> str | None:
    u, lic = users.c, licences.c
    user = conn.execute(
        select(u.created_at, u.reviewed_at, u.status, u.deleted_at).where(u.id == scope.owner)
    ).one_or_none()
    binding = conn.execute(
        select(lic.user_id, lic.provider, lic.created_at, lic.status_changed_at).where(
            lic.id == scope.licence
        )
    ).one_or_none()
    if user is None or binding is None:
        return "undetermined"
    if (
        user.status != "approved"
        or user.deleted_at is not None
        or user.created_at > cutoff
        or (user.reviewed_at is not None and user.reviewed_at > cutoff)
        or binding.user_id != scope.owner
        or binding.provider != "mairui"
    ):
        return "excluded"
    if (
        user.reviewed_at is None
        or binding.created_at > cutoff
        or binding.status_changed_at > cutoff
        or max(user.created_at, user.reviewed_at, binding.created_at) > scope.frozen_at
        or cutoff.astimezone(BEIJING).date() not in scope.binding_days
        or active_licence_id(conn, scope.owner, now) != scope.licence
    ):
        return "undetermined"
    return None


def _listing(conn: Connection, cell: DailyGap, now: dt.datetime) -> str | None:
    s, h = securities.c, security_listing_status_history.c
    row = conn.execute(
        select(s.type, s.exchange, s.list_date, s.delist_date, h.listing_status.label("history"))
        .select_from(
            securities.outerjoin(
                security_listing_status_history,
                and_(
                    h.code == s.code,
                    h.valid_from <= cell.day,
                    or_(h.valid_until.is_(None), h.valid_until > cell.day),
                    h.recorded_at <= now,
                ),
            )
        )
        .where(s.code == cell.code)
    ).one_or_none()
    if row is None:
        return "undetermined"
    try:
        exchange = market_of(cell.code[:6])
    except CodeReject:
        return "excluded"
    if (
        row.type != "stock"
        or exchange not in {"SH", "SZ"}
        or exchange != row.exchange
        or cell.code != f"{cell.code[:6]}.{exchange}"
    ):
        return "excluded"
    outside = (row.list_date is not None and cell.day < row.list_date) or (
        row.delist_date is not None and cell.day >= row.delist_date
    )
    historically_listed = row.history in ("listed", "delisting_period")
    if outside:
        return "undetermined" if historically_listed else "excluded"
    if historically_listed:
        return None
    if row.history is None and row.list_date is not None and row.delist_date is not None:
        return None
    return "undetermined"


def _daily_evidence(conn: Connection, cell: DailyGap, now: dt.datetime) -> Observation:
    day = cell.day
    c = daily_bars.c
    row = conn.execute(
        select(daily_bars).where(
            c.code == cell.code,
            c.trade_date == day,
            c.adj_type == "none",
            c.fetched_at <= now,
        )
    ).one_or_none()
    if row is None:
        if now < final_at(day):
            return Observation(cell, "undetermined", "final_time_pending")
        return Observation(cell, "missing", "daily_bar_missing")
    if row.source_licence_id == cell.licence and row.source == "mairui_snapshot":
        return Observation(cell, "missing", "snapshot_fallback")
    if row.source != "mairui" or row.source_licence_id != cell.licence:
        return Observation(cell, "undetermined", "daily_row_unreadable")
    if row.fetched_at < dt.datetime.combine(day, dt.time(15), BEIJING):
        return Observation(cell, "unreadable", "intraday_row")
    if row.is_suspended is True:
        minutes = gaps._minutes(conn, {cell.code}, cell.licence, day, now).get(cell.code)
        if ((row.volume is not None and row.volume > 0)
                or (row.amount is not None and row.amount > 0)
                or (minutes and minutes.positive_volume)):
            return Observation(cell, "conflict", "suspension_trade_conflict")
        if (
            recovery.bar_status(conn, row, cell.owner, str(cell.licence), day, now)
            != "suspended_verified"
        ):
            return Observation(cell, "undetermined", "suspension_unverified")
        if is_final_daily_bar(day, row.fetched_at):
            return Observation(cell, "suspended_verified", "suspended_verified")
    elif row.is_suspended is None:
        return Observation(cell, "unreadable", "suspension_unverified")
    elif fields := missing_daily_fields(row._mapping):
        return Observation(cell, "unreadable", "missing_" + "_".join(fields))
    elif is_final_daily_bar(day, row.fetched_at):
        return Observation(cell, "complete", "final_original")
    # No stock §11.4 receipt projection exists in this schema. An early row
    # stays pending even after another page or batch completes.
    return Observation(cell, "early_not_final", "final_evidence_unverified")


def _observe(
    conn: Connection,
    scope: ApprovedScope,
    day: dt.date,
    codes: Iterable[str],
    opened: bool | None,
    now: dt.datetime,
) -> Iterable[Observation]:
    cutoff = min(dt.datetime.combine(day, scope.historical_cutoff or dt.time.max, BEIJING), now)
    owner_status = _owner_status(conn, scope, cutoff, now) if opened else None
    w = watchlist_items.c
    watched = list(
        conn.execute(
            select(w.security_code, w.added_at, w.removed_at).where(
                w.user_id == scope.owner, w.security_code.in_(codes)
            )
        )
    )
    frozen_watch = {
        row.security_code
        for row in watched
        if row.added_at <= scope.frozen_at
        and (row.removed_at is None or scope.frozen_at < row.removed_at)
    }
    historical = None
    if opened and owner_status is None:
        member = gaps.Owner(scope.owner, str(scope.licence), scope.frozen_at, set(), watched)
        historical = gaps._membership(conn, member, day, cutoff, cutoff)
    for code in codes:
        cell = DailyGap(scope.owner, day, code, scope.licence, scope.version)
        if opened is None:
            yield Observation(cell, "undetermined", "calendar_unverified")
        elif not opened:
            yield Observation(cell, "excluded", "closed_day")
        elif owner_status:
            yield Observation(cell, owner_status, "owner_or_binding")
        elif code not in frozen_watch and (
            scope.frozen_holdings is None or code not in scope.frozen_holdings
        ):
            state = "undetermined" if scope.frozen_holdings is None else "excluded"
            yield Observation(cell, state, "frozen_membership")
        elif listing := _listing(conn, cell, now):
            yield Observation(cell, listing, "target_listing")
        elif (
            scope.historical_cutoff is not None
            and historical is not None
            and code not in historical[0]
        ):
            yield Observation(
                cell, "excluded" if historical[1] else "undetermined", "target_membership"
            )
        else:
            observed = _daily_evidence(conn, cell, now)
            member_at_day = (
                True
                if historical and code in historical[0]
                else False
                if historical and historical[1]
                else None
            )
            yield Observation(cell, observed.status, observed.reason, member_at_day)


def _scopes(
    conn: Connection, now: dt.datetime, reader: ScopeReader | None, owner: uuid.UUID | None
) -> list[ApprovedScope]:
    if now.utcoffset() is None:
        raise ValueError("scan_failed")
    scopes = reader(conn, now, owner) if reader else None
    if scopes is None:
        raise CoverageUnverifiedError
    result = list(scopes)
    if len({scope.owner for scope in result}) != len(result):
        raise ValueError("scan_failed")
    if owner is not None and any(scope.owner != owner for scope in result):
        raise CoverageUnverifiedError
    return result


def scan_n1(
    conn: Connection, now: dt.datetime, *, scopes: ScopeReader | None = None
) -> list[Observation | UnverifiedRange] | None:
    result: list[Observation | UnverifiedRange] = []
    try:
        approvals = _scopes(conn, now, scopes, None)
    except CoverageUnverifiedError:
        return [UnverifiedRange(None, None, None)]
    for scope in approvals:
        if (
            not scope.version
            or scope.frozen_at.utcoffset() is None
            or scope.frozen_at > now
            or scope.codes is None
            or scope.dates is None
        ):
            result.append(UnverifiedRange(scope.owner, scope.version, scope.dates))
            continue
        days = _open_days(conn, scope.dates)
        if days is None and not scope.codes:
            result.append(UnverifiedRange(scope.owner, scope.version, scope.dates))
        for day in sorted(scope.dates):
            opened = None if days is None else days[day]
            try:
                result.extend(_observe(conn, scope, day, scope.codes, opened, now))
            except MultipleResultsFound:
                return None
    return result


def _still_member(conn: Connection, cell: DailyGap, now: dt.datetime) -> bool:
    w, h = watchlist_items.c, holdings.c
    if conn.scalar(
        select(w.id)
        .where(
            w.user_id == cell.owner,
            w.security_code == cell.code,
            w.added_at <= now,
            or_(w.removed_at.is_(None), w.removed_at > now),
        )
        .limit(1)
    ):
        return True
    account = select_account(conn, cell.owner, None)
    return account is not None and bool(
        conn.scalar(
            select(h.account_id).where(
                h.account_id == account,
                h.security_code == cell.code,
                h.quantity > 0,
                h.rebuilt_at <= now,
                or_(h.last_trade_at.is_(None), h.last_trade_at <= now),
            )
        )
    )


def inspect_cell(
    conn: Connection, cell: DailyGap, now: dt.datetime, *, scopes: ScopeReader | None = None
) -> Observation | None:
    try:
        approved = _scopes(conn, now, scopes, cell.owner)
        for scope in approved:
            if (
                not scope.version
                or scope.frozen_at.utcoffset() is None
                or scope.frozen_at > now
                or scope.codes is None
                or scope.dates is None
            ):
                return None
            if (
                scope.version == cell.version
                and scope.licence == cell.licence
                and scope.dates
                and cell.day in scope.dates
                and scope.codes
                and cell.code in scope.codes
            ):
                if now > scope.frozen_at and not _still_member(conn, cell, now):
                    return Observation(cell, "undetermined", "current_membership_unverified")
                days = _open_days(conn, scope.dates, cell.day)
                return next(
                    iter(
                        _observe(
                            conn,
                            scope,
                            cell.day,
                            [cell.code],
                            None if days is None else days[cell.day],
                            now,
                        )
                    )
                )
        return Observation(cell, "excluded", "outside_approval")
    except (CoverageUnverifiedError, MultipleResultsFound):
        return None


def requested_codes(
    conn: Connection,
    owner: uuid.UUID,
    day: dt.date,
    current: uuid.UUID | None,
    *,
    originals: OriginalRequests | None,
) -> Set[str] | None:
    """Combine authenticated original assignments, frozen pages and the send ledger."""
    if originals is None:
        return None
    codes = originals(conn, owner, day)
    if codes is None:
        return None
    attempted = recovery.prior_attempts(conn, owner, day)
    if attempted is None:
        return None
    codes.update(attempted)
    from app.ingest.daily_bars_routine import ITEMS

    rows = conn.execute(
        ITEMS.add_columns(licences.c.user_id.label("licence_owner"))
        .outerjoin(licences, licences.c.id == outbox.c.source_licence_id)
        .where(
            or_(
                outbox.c.user_id == owner,
                licences.c.user_id == owner,
                pipeline_runs.c.stats["user_id"].astext == str(owner),
            ),
            outbox.c.kind == "mairui_daily_bars",
            or_(outbox.c.trade_date >= day, pipeline_runs.c.run_date >= day),
        )
    ).mappings()
    for row in rows:
        if row["run_date"] != row["trade_date"]:
            if row["window_trading_days"] not in (1, None) or day in (
                row["run_date"], row["trade_date"],
            ):
                return None
            continue
        if row["trade_date"] != day:
            window = row["window_trading_days"]
            if window in (1, None):
                continue
            later = conn.scalar(
                select(func.count())
                .select_from(trading_calendar)
                .where(
                    trading_calendar.c.is_open,
                    trading_calendar.c.date > day,
                    trading_calendar.c.date <= row["trade_date"],
                )
            )
            if later is not None and later >= window:
                continue
        stats = row["stats"]
        if (
            not isinstance(stats, dict)
            or row["step"] != "daily_bars.fetch"
            or row["run_kind"] != "daily_batch"
            or row["user_id"] != owner
            or row["licence_owner"] != owner
            or stats.get("user_id") != str(owner)
        ):
            return None
        auto = stats.get("auto_gapfill") is True
        if row["id"] == current:
            if not auto or not proven_unsent(conn, row):
                return None
            continue
        if (
            auto
            and row["status"] == "failed"
            and row["error_code"] == "daily_bars_batch_expired"
            and proven_unsent(conn, row)
        ):
            continue
        if not _add_scope(codes, row, day):
            return None
    codes.update(
        conn.scalars(
            select(daily_bars.c.code).where(
                daily_bars.c.trade_date == day,
                daily_bars.c.adj_type == "none",
                daily_bars.c.source == "mairui",
                daily_bars.c.source_licence_id.in_(
                    select(licences.c.id).where(licences.c.user_id == owner)
                ),
            )
        )
    )
    return codes


def _add_scope(codes: set[str], row: RowMapping, day: dt.date) -> bool:
    from app.ingest.daily_bars_consumer import _page_list
    from app.marketdata.daily_bars_outbox import codes_key

    stats = row["stats"]
    pages = stats.get("plan", stats.get("remaining"))
    filtered = stats.get("codes_filter")
    if filtered is not None and (
        not isinstance(filtered, list)
        or not all(isinstance(code, str) and code for code in filtered)
    ):
        return False
    if filtered is not None:
        if "recovery" in stats:
            approval = stats["recovery"]
            if not isinstance(approval, dict):
                return False
            frozen = approval.get("frozen_targets")
            if not isinstance(frozen, dict) or not isinstance(
                target := frozen.get(str(row["user_id"])), dict
            ):
                return False
            if (
                not isinstance(target.get("codes"), list)
                or not all(isinstance(code, str) for code in target["codes"])
                or not set(filtered) <= set(target["codes"])
                or target.get("licence_id") != str(row["source_licence_id"])
                or not isinstance(approval.get("tag"), str)
                or recovery.digest(row["trade_date"], approval["tag"], frozen)
                != approval.get("approved_scope")
            ):
                return False
        elif codes_key(filtered) not in row["idempotency_key"].split(":auto_gapfill=")[0]:
            return False
    if pages is not None:
        if not _page_list(pages):
            return False
        for code, start, end in pages:
            try:
                first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
            except ValueError:
                return False
            if (
                first > last
                or last > row["trade_date"]
                or (filtered is not None and code not in filtered)
                or (row["window_trading_days"] in (None, 1) and first != row["trade_date"])
            ):
                return False
            if first <= day <= last:
                codes.add(code)
    if filtered is not None:
        codes.update(filtered)
    return bool(pages) or filtered is not None


def quota_evidence(conn: Connection, cell: DailyGap, now: dt.datetime) -> QuotaEvidence | None:
    """Return None until a trusted N0 entitlement source exists.

    Repository inspection (schema tables, migrations, rate_grant) found no
    persisted, per-licence, per-billing-day entitlement with an explicit rule
    reference and history-route permission.  active/expires_on/paused_until are
    only availability/cooldown state; has_quant_pro/tier do not prove daily
    history rights.  Do not derive a synthetic rate_only proof from licence id.
    """
    return None


def build_gapfill_inputs(
    *,
    settings: Settings,
    redis_client: Redis,
    scopes: ScopeReader | None = None,
    originals: OriginalRequests | None = None,
) -> GapfillInputs | None:
    """Build the opt-in production wiring; disabled/misconfigured means no input."""
    if getattr(settings, "daily_bars_gapfill_enabled", False) is not True:
        return None
    if getattr(settings, "daily_bars_source", "off") != "mairui":
        return None

    def paused() -> bool:
        return bool(redis_client.exists(settings.ingest_paused_key))

    return GapfillInputs(
        scan=partial(scan_n1, scopes=scopes),
        inspect_cell=partial(inspect_cell, scopes=scopes),
        requested=partial(requested_codes, originals=originals),
        paused=paused,
        quota=quota_evidence,
    )


def startup_self_check(settings: Settings) -> str | None:
    """Fixed startup diagnostic; no DB or transport is opened here."""
    if getattr(settings, "daily_bars_gapfill_enabled", False) is not True:
        return None
    if getattr(settings, "daily_bars_source", "off") != "mairui":
        return "daily_bars_gapfill_source_invalid"
    return None
