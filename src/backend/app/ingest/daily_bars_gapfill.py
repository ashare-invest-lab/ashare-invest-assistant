"""Schedule N1 daily gaps via the existing durable outbox, with no HTTP transport."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from redis.exceptions import RedisError
from sqlalchemy import Connection, Engine, func, or_, select
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_lists, runtime
from app.ingest.daily_bars_empty import proven_b1_attempts
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING
from app.ingest.egress import single_egress
from app.marketdata import daily_bars_outbox as intents
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import _approved_owners, daily_universe
from app.marketdata.daily_bars_recovery import digest, prior_attempts
from app.marketdata.daily_finality import effective_daily_bars, final_at
from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.local_daily_reference import replaceable_local_day
from app.master.vendor import licence_available

if TYPE_CHECKING:
    from redis import Redis

    from app.config import Settings


@dataclass(frozen=True, order=True)
class DailyGap:
    """An actionable N1 daily cell. Calendar gaps and unknown states are not requests."""

    owner: uuid.UUID
    day: dt.date
    code: str
    licence: uuid.UUID

    def scope_digest(self, cap: int) -> str:
        return digest(
            self.day,
            f"auto-gapfill:cap={cap}",
            {str(self.owner): {"codes": [self.code], "licence_id": str(self.licence)}},
        )

    @classmethod
    def from_intent(cls, item: RowMapping) -> DailyGap | None:
        stats = item["stats"]
        codes, cap = stats.get("codes_filter"), stats.get("auto_cap")
        if (
            not isinstance(codes, list)
            or len(codes) != 1
            or not isinstance(codes[0], str)
            or type(cap) is not int
            or cap <= 0
        ):
            return None
        cell = cls(item["user_id"], item["trade_date"], codes[0], item["source_licence_id"])
        return cell if cell.scope_digest(cap) == stats.get("auto_scope") else None


@dataclass(frozen=True)
class Observation:
    cell: DailyGap
    status: str
    reason: str


@dataclass(frozen=True)
class ScheduleResult:
    enqueued: int = 0
    early_not_final: int = 0
    quota_unknown: int = 0


@dataclass(frozen=True)
class OriginalRequests:
    """The two original assignments remain reserved even before their first send.

    The schedule must supply the original scope, never infer an owner from a
    receipt. A marker without matching metadata cannot release an overlapping day.
    """

    recovery_codes: Callable[[uuid.UUID], Set[str] | None]
    se1_day: dt.date
    se1_target: tuple[uuid.UUID, str] | None
    se1_ledger: Path
    se1_receipts: Path

    def __call__(self, conn: Connection, owner: uuid.UUID, day: dt.date) -> set[str] | None:
        from app.cli.daily_bars_se1 import RESPONSE_META

        codes: set[str] = set()
        if day == recovery.DAY:
            original = self.recovery_codes(owner)
            if original is None:
                return None
            codes.update(original)
        if day != self.se1_day:
            return codes
        if self.se1_target is None:
            return None
        assigned_owner, assigned_code = self.se1_target
        try:
            try:
                self.se1_ledger.lstat()
            except FileNotFoundError:
                pass
            else:
                # SE1 stores the marker before sending, then writes a bounded
                # metadata file. Never open the response body or a credential.
                with (self.se1_receipts / RESPONSE_META).open("rb") as stream:
                    raw = stream.read(4097)
                if len(raw) > 4096:
                    return None
                meta = json.loads(raw)
                if (
                    not isinstance(meta, dict)
                    or meta.get("code") != assigned_code
                    or meta.get("trade_date") != day.isoformat()
                ):
                    return None
        except (ValueError, OSError, RecursionError):
            return None
        if owner == assigned_owner:
            codes.add(assigned_code)
        return codes


@dataclass(frozen=True)
class QuotaEvidence:
    """N0 supplies a dated, licence-specific entitlement; a rate is not a daily balance."""

    day: dt.date
    licence: uuid.UUID
    rule: Literal["rate_only", "daily_remaining"]
    reference: str
    daily_history_allowed: bool | None
    remaining: int | None = None


@dataclass(frozen=True)
class GapfillInputs:
    scan: Callable[[Connection, dt.datetime], Iterable[Observation] | None]
    # Union of the original d1-1130 scope and SE1 scheduled/sent pages. The
    # provider must include old licences and pre-outbox work. Unknown = None.
    requested: Callable[[Connection, uuid.UUID, dt.date], Set[str] | None]
    paused: Callable[[], bool]
    quota: Callable[[Connection, DailyGap, dt.datetime], QuotaEvidence | None]

    def classify(
        self, conn: Connection, now: dt.datetime, only: DailyGap | None = None
    ) -> tuple[set[DailyGap], set[DailyGap]] | None:
        daily_bars = effective_daily_bars(conn, now)
        observations = self.scan(conn, now)
        if observations is None:
            return None
        states: dict[DailyGap, set[tuple[str, str]]] = {}
        for obs in observations:
            if only is not None and obs.cell != only:
                continue
            states.setdefault(obs.cell, set()).add((obs.status, obs.reason))
        missing, early = set(), set()
        for cell, evidence in states.items():
            if any(status == "early_not_final" for status, _ in evidence):
                early.add(cell)
                continue
            # Legacy N1 can call a physically present early row unreadable.
            if evidence <= {
                ("missing", "daily_bar_missing"),
                ("undetermined", "daily_row_unreadable"),
            }:
                fetched = conn.scalar(
                    select(daily_bars.c.fetched_at).where(
                        daily_bars.c.code == cell.code,
                        daily_bars.c.trade_date == cell.day,
                        daily_bars.c.source == "mairui",
                        daily_bars.c.adj_type == "none",
                        daily_bars.c.source_licence_id == cell.licence,
                        daily_bars.c.fetched_at <= now,
                    )
                )
                if fetched is not None and dt.datetime.combine(
                    cell.day, dt.time(15), BEIJING
                ) <= fetched < final_at(cell.day):
                    early.add(cell)
                elif fetched is None and evidence == {("missing", "daily_bar_missing")}:
                    missing.add(cell)
        return missing, early

    def needed(
        self, conn: Connection, cell: DailyGap, current: uuid.UUID, now: dt.datetime
    ) -> bool | None:
        classified = self.classify(conn, now, only=cell)
        if classified is None:
            return None
        return cell in classified[0] and self.outstanding(conn, cell, current, now=now)

    def held(self, halt: Path, now: dt.datetime) -> bool:
        try:
            paused = self.paused()
        except (OSError, RedisError):
            return True
        return (
            not dt.time(19) <= now.astimezone(BEIJING).time() < BACKFILL_LATEST_START
            or halt.with_name(fetcher.ROUTINE_HALT.name).exists()
            or daily_lists.HALT.exists()
            or paused
        )

    def outstanding(
        self, conn: Connection, cell: DailyGap, current: uuid.UUID | None,
        *, now: dt.datetime | None = None,
    ) -> bool | None:
        """Recheck SE1 and queued/attempted work while holding the shared egress lease."""
        sent = self.requested(conn, cell.owner, cell.day)
        if sent is None:
            return None
        if cell.code in sent:
            return False
        exists = conn.scalar(
            select(daily_bars.c.code)
            .where(
                daily_bars.c.code == cell.code,
                daily_bars.c.trade_date == cell.day,
                daily_bars.c.adj_type == "none",
                ~replaceable_local_day(),
            )
            .limit(1)
        )
        if exists is not None:
            return False
        parents = proven_b1_attempts(
            conn, owner=cell.owner, licence=cell.licence, codes=[cell.code], day=cell.day,
            now=now, exclude_outbox_id=current,
        ) if now is not None else {}
        attempted = prior_attempts(conn, cell.owner, cell.day, exempt_settled=parents)
        if attempted is None:
            return None
        if cell.code in attempted:
            return False
        # A pending routine/recovery may not have published its page plan yet.
        pending = (
            select(outbox.c.trade_date, outbox.c.window_trading_days, pipeline_runs.c.stats)
            .join_from(outbox, pipeline_runs)
            .where(
                outbox.c.user_id == cell.owner,
                or_(
                    outbox.c.status.in_(("pending", "running")),
                    pipeline_runs.c.stats["universe"].astext == "listed_sh_sz",
                ),
                outbox.c.trade_date >= cell.day,
            )
        )
        if current is not None:
            pending = pending.where(outbox.c.id != current)
        for day, window, stats in conn.execute(pending):
            if day > cell.day:
                if not window or window <= 1:
                    continue
                later = (
                    select(trading_calendar.c.date)
                    .where(
                        trading_calendar.c.is_open,
                        trading_calendar.c.date > cell.day,
                        trading_calendar.c.date <= day,
                    )
                    .limit(window)
                )
                if len(conn.scalars(later).all()) >= window:
                    continue
            if stats.get("universe") == "listed_sh_sz":
                pages = stats.get("plan", stats.get("remaining"))
                if pages is not None:
                    from app.ingest.daily_bars_consumer import _page_list

                    if not _page_list(pages):
                        return None
                    if any(
                        code == cell.code and start <= cell.day.isoformat() <= end
                        for code, start, end in pages
                    ):
                        return False
                    continue
            codes = stats.get("codes_filter")
            if not isinstance(codes, list) or cell.code in codes:
                return False
        return True


def production_gapfill_inputs(
    settings: Settings, redis_client: Redis,
    *, original: OriginalRequests | None = None,
) -> GapfillInputs:
    """Observe today's personal pools using the same licences and finality as the consumer."""
    def scan(conn: Connection, now: dt.datetime) -> Iterable[Observation]:
        local = now.astimezone(BEIJING)
        day = local.date()
        if not dt.time(19) <= local.time() < BACKFILL_LATEST_START or not conn.scalar(
            select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
        ):
            return
        close = dt.datetime.combine(day, dt.time(15), BEIJING)
        b = effective_daily_bars(conn, now).c
        for owner in _approved_owners(conn):
            grant = fetcher.read_daily_bars_grant(now=now, user_id=owner)
            if (
                not intents.valid_grant(grant, owner, now)
                or grant.licence_id != active_licence_id(conn, owner, now)
            ):
                continue
            codes = daily_universe(conn, owner, day)
            stored = {
                row.code: row for row in conn.execute(select(
                    b.code, b.source, b.source_licence_id, b.fetched_at,
                    replaceable_local_day(b).label("replaceable"),
                ).where(b.code.in_(codes), b.trade_date == day, b.adj_type == "none"))
            }
            for code in codes:
                cell = DailyGap(owner, day, code, grant.licence_id)
                row = stored.get(code)
                if row is None:
                    yield Observation(cell, "missing", "daily_bar_missing")
                elif row.source == "mairui" and row.source_licence_id == cell.licence:
                    if row.fetched_at is not None and close <= row.fetched_at < final_at(day):
                        yield Observation(cell, "early_not_final", "early_bar")
                else:
                    yield Observation(
                        cell, "missing" if row.replaceable else "undetermined",
                        "daily_bar_missing" if row.replaceable else "daily_row_unreadable",
                    )

    def requested(conn: Connection, owner: uuid.UUID, day: dt.date) -> Set[str] | None:
        if day > recovery.DAY:
            return set()
        return original(conn, owner, day) if original is not None else None

    def quota(conn: Connection, cell: DailyGap, now: dt.datetime) -> QuotaEvidence | None:
        if not licence_available(conn, cell.licence, now):
            return None
        return QuotaEvidence(
            day=now.astimezone(BEIJING).date(), licence=cell.licence, rule="rate_only",
            reference="config/ingest.yaml:licences.tier_per_minute", daily_history_allowed=True,
        )

    return GapfillInputs(scan, requested, lambda: bool(redis_client.exists(
        settings.ingest_paused_key,
    )), quota)


def budget(conn: Connection, cell: DailyGap, inputs: GapfillInputs, now: dt.datetime) -> int | None:
    proof = inputs.quota(conn, cell, now)
    if (
        proof is None
        or proof.day != now.astimezone(BEIJING).date()
        or proof.licence != cell.licence
        or proof.daily_history_allowed is not True
        or not proof.reference.strip()
    ):
        return None
    if proof.rule == "daily_remaining":
        if type(proof.remaining) is not int or proof.remaining < 0:
            return None
    elif proof.rule != "rate_only" or proof.remaining is not None:
        return None
    core = runtime.get_ingest_core()
    if core is None or core.engine is not conn.engine:
        return None
    row = conn.execute(
        select(licences.c.tier, licences.c.per_minute_limit_override).where(
            licences.c.id == cell.licence,
            licences.c.user_id == cell.owner,
            licences.c.status == "active",
        )
    ).first()
    cap = intents.batch_budget("backfill").cap
    if row is None or not cap:
        return None
    default = getattr(core.cfg.tier_per_minute, row.tier, None)
    if type(default) is not int or default <= 0:
        return None
    configured = min(cap, default, row.per_minute_limit_override or default)
    return min(configured, proof.remaining) if proof.remaining is not None else configured


def booked_today(conn: Connection, cell: DailyGap, now: dt.datetime) -> int:
    start = dt.datetime.combine(now.astimezone(BEIJING).date(), dt.time(), BEIJING)
    stmt = (
        select(func.count())
        .select_from(outbox.join(pipeline_runs))
        .where(
            outbox.c.source_licence_id == cell.licence,
            outbox.c.created_at >= start,
            outbox.c.created_at < start + dt.timedelta(days=1),
            pipeline_runs.c.stats.contains({"auto_gapfill": True}),
        )
    )
    return conn.scalar(stmt) or 0


def enqueue_gaps(
    engine: Engine,
    inputs: GapfillInputs,
    *,
    grant_reader: intents.GrantReader | None,
    clock: fetcher.Clock,
    stop: Path,
    halt: Path,
) -> ScheduleResult:
    from app.ingest.daily_bars_consumer import _authorized, _halted, _pause

    now = fetcher._stamp(clock).astimezone(BEIJING)
    if stop.exists() or halt.exists() or inputs.held(halt, now):
        return ScheduleResult()
    count = unknown = 0
    with single_egress(engine) as lease, engine.begin() as conn:
        if (
            lease is None
            or _halted(conn, False)
            or _halted(conn, True)
            or not conn.scalar(
                select(trading_calendar.c.is_open).where(trading_calendar.c.date == now.date())
            )
        ):
            return ScheduleResult()
        observations = inputs.classify(conn, now)
        if observations is None:
            return ScheduleResult()
        missing, early = observations
        for cell in sorted(missing):
            cap = budget(conn, cell, inputs, now)
            if cap is None:
                unknown += 1
                continue
            if not cap or booked_today(conn, cell, now) >= cap:
                continue
            if cell.day > now.date() or not conn.scalar(
                select(trading_calendar.c.is_open).where(trading_calendar.c.date == cell.day)
            ):
                continue
            try:
                fetcher.history_path(cell.code)
            except daily_lists.DailyHaltError:
                continue
            if cell.code not in daily_universe(conn, cell.owner, cell.day):
                continue
            grant = (
                grant_reader(cell.owner)
                if grant_reader
                else fetcher.read_daily_bars_grant(now=now, user_id=cell.owner)
            )
            if not intents.valid_grant(grant, cell.owner, now) or cell.licence != grant.licence_id:
                continue
            scope = {
                "user_id": cell.owner,
                "source_licence_id": grant.licence_id,
                "receipt_id": grant.receipt_id,
                "receipt_digest": grant.digest,
                "stats": {},
            }
            if _pause(conn, scope, now) or not _authorized(conn, scope, grant, now):
                continue
            if not inputs.outstanding(conn, cell, None, now=now):
                continue
            stamp = fetcher._stamp(clock).astimezone(BEIJING)
            if (
                stamp.date() != now.date()
                or inputs.held(halt, stamp)
                or stop.exists()
                or halt.exists()
            ):
                break

            def same_grant(
                _: uuid.UUID,
                value: fetcher.DailyBarsGrant = grant,
            ) -> fetcher.DailyBarsGrant:
                return value

            count += intents.enqueue(
                conn,
                user_id=cell.owner,
                trade_date=cell.day,
                codes=[cell.code],
                window_trading_days=1,
                batch_kind="backfill",
                auto_cap=cap,
                grant_reader=same_grant,
                now=stamp,
            )
    return ScheduleResult(count, len(early), unknown)
