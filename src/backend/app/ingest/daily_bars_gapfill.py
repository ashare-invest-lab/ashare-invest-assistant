"""Schedule N1 daily gaps via the existing durable outbox, with no HTTP transport."""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
import uuid
from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Literal

from redis.exceptions import RedisError
from sqlalchemy import Connection, Engine, event, func, or_, select, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlalchemy.exc import MultipleResultsFound

from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_lists, runtime
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING
from app.ingest.egress import single_egress
from app.marketdata import daily_bars_outbox as intents
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars_recovery import digest, prior_attempts
from app.marketdata.daily_finality import final_at


@dataclass(frozen=True, order=True)
class DailyGap:
    """An actionable N1 daily cell. Calendar gaps and unknown states are not requests."""

    owner: uuid.UUID
    day: dt.date
    code: str
    licence: uuid.UUID
    version: str = ""

    def scope_digest(self, cap: int) -> str:
        return digest(
            self.day,
            f"auto-gapfill:cap={cap}" + (f":scope={self.version}" if self.version else ""),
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
        version = stats.get("auto_version", "")
        if not isinstance(version, str):
            return None
        cell = cls(
            item["user_id"], item["trade_date"], codes[0], item["source_licence_id"], version
        )
        billing_day = item["created_at"].astimezone(BEIJING).date()
        key = (f"{cell.owner}:{cell.day}:1:backfill:0{intents.codes_key(codes)}"
               f":auto_gapfill={billing_day:%Y%m%d}")
        if (
            item["idempotency_key"] != key or item["batch_kind"] != "backfill"
            or item["window_trading_days"] != 1 or item["batch_seq"] != 0
            or item["run_date"] != cell.day or item["run_kind"] != "daily_batch"
            or item["step"] != "daily_bars.fetch" or stats.get("auto_gapfill") is not True
            or stats.get("user_id") != str(cell.owner) or stats.get("window_trading_days") != 1
            or cell.scope_digest(cap) != stats.get("auto_scope")
        ):
            return None
        return cell


def proven_unsent(conn: Connection, item: RowMapping) -> bool:
    stats = item["stats"]
    cell = DailyGap.from_intent(item)
    if (
        item["attempted_at"] is not None
        or cell is None
        or not isinstance(stats.get("issues"), list)
        or any(issue not in ("data_licence_unavailable", "daily_bars_quota_deferred",
                             "daily_bars_batch_expired") for issue in stats["issues"])
        or any(type(stats.get(k)) is not int or stats[k] != 0 for k in (
            "inserted", "unchanged", "conflicts", "missing", "suspended",
        ))
        or any(
            stats.get(k)
            for k in (
                "target_results",
                "fetched_at",
                "response",
                "prior_stops",
                "transport_evidence_write_failed",
                "replaced",
                "network_result",
            )
        )
    ):
        return False
    if {"plan", "reserved", "settled"} & stats.keys() and any(
        type(stats.get(k)) is not int or stats[k] != 0 for k in ("reserved", "settled")
    ):
        return False
    page = [cell.code, cell.day.isoformat(), cell.day.isoformat()]
    if any(k in stats and stats[k] not in ([], [page]) for k in ("remaining", "plan")):
        return False
    log = ingest_request_log.c
    prefix = f"transport:{item['id']}:"
    page_prefix = prefix + ":".join(page) + ":"
    for row in conn.execute(select(
        log.id, log.dedup_key, log.status, log.http_status, log.mairui_code,
        log.finished_at, log.licence_id, log.endpoint_key,
    ).where(log.dedup_key.startswith(prefix))):
        if (
            not row.dedup_key.startswith(page_prefix)
            or row.id != uuid.uuid5(uuid.NAMESPACE_URL, row.dedup_key)
            or row.licence_id != cell.licence or row.endpoint_key != "daily_bars.history"
            or row.status != "dropped" or row.http_status is not None or row.mairui_code is not None
            or (row.finished_at is None) != row.dedup_key.endswith(":pre_send")
        ):
            return False
    return True


@dataclass(frozen=True)
class Observation:
    cell: DailyGap
    status: str
    reason: str
    target_member: bool | None = None


@dataclass(frozen=True)
class UnverifiedRange:
    owner: uuid.UUID | None
    version: str | None
    dates: frozenset[dt.date] | None
    reason: str = "coverage_unverified"


@dataclass(frozen=True)
class ScheduleResult:
    enqueued: int = 0
    early_not_final: int = 0
    quota_unknown: int = 0
    coverage_unverified: int = 0
    scan_failed: bool = False
    send_uncertain: int = 0
    candidates: int | None = None
    scanned_at: dt.datetime | None = None


def _read_se1_record(path: Path, expected: os.stat_result, limit: int) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(expected, os.fstat(stream.fileno())):
            return None
        data = stream.read(limit + 1)
    return data if len(data) <= limit else None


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
    se1_response_sha256: str | None = None
    se1_licence: uuid.UUID | None = None

    def __call__(
        self, conn: Connection, owner: uuid.UUID, day: dt.date, current: uuid.UUID | None = None
    ) -> set[str] | None:
        from app.cli.daily_bars_se1 import RESPONSE_META, SENT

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
        if self.se1_licence is None or conn.scalar(
            select(licences.c.user_id).where(licences.c.id == self.se1_licence)
        ) != assigned_owner:
            return None
        marker = self.se1_receipts / SENT
        meta_path = self.se1_receipts / RESPONSE_META
        try:
            if any(
                not stat.S_ISDIR(directory.lstat().st_mode)
                for directory in (self.se1_ledger.parent, self.se1_receipts)
            ):
                return None
            files = {}
            for path in {self.se1_ledger, marker, meta_path}:
                try:
                    files[path] = path.lstat()
                except FileNotFoundError:
                    continue
            if files:
                if files.keys() != {self.se1_ledger, marker, meta_path} or not all(
                    stat.S_ISREG(info.st_mode) for info in files.values()
                ):
                    return None
                for path in {self.se1_ledger, marker}:
                    if _read_se1_record(path, files[path], 17) != b"attempt reserved\n":
                        return None
                raw = _read_se1_record(meta_path, files[meta_path], 4096)
                if raw is None:
                    return None
                meta = json.loads(raw)
                if (
                    self.se1_response_sha256 is None
                    or len(self.se1_response_sha256) != 64
                    or any(ch not in "0123456789abcdef" for ch in self.se1_response_sha256)
                    or not isinstance(meta, dict)
                    or meta.get("sha256") != self.se1_response_sha256
                ):
                    return None
                if (
                    meta.get("code") != assigned_code
                    or meta.get("trade_date") != day.isoformat()
                    or meta.get("user_id") != str(assigned_owner)
                    or meta.get("source_licence_id") != str(self.se1_licence)
                    or not isinstance(meta.get("fetched_at"), str)
                ):
                    return None
                received = dt.datetime.fromisoformat(meta["fetched_at"])
                if received.utcoffset() is None or received < final_at(day):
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
    scan: Callable[[Connection, dt.datetime], Iterable[Observation | UnverifiedRange] | None]
    # Union of the original d1-1130 scope and SE1 scheduled/sent pages. The
    # provider must include old licences and pre-outbox work. Unknown = None.
    requested: Callable[[Connection, uuid.UUID, dt.date, uuid.UUID | None], Set[str] | None]
    inspect_cell: Callable[[Connection, DailyGap, dt.datetime], Observation | None]
    paused: Callable[[], bool]
    quota: Callable[[Connection, DailyGap, dt.datetime], QuotaEvidence | None]

    def classify(
        self, conn: Connection, now: dt.datetime
    ) -> tuple[set[DailyGap], set[DailyGap], int] | None:
        observations = self.scan(conn, now)
        if observations is None:
            return None
        states: dict[DailyGap, set[tuple[str, str]]] = {}
        unknown_ranges = 0
        for obs in observations:
            if isinstance(obs, UnverifiedRange):
                unknown_ranges += 1
                continue
            states.setdefault(obs.cell, set()).add((obs.status, obs.reason))
        missing, early = set(), set()
        for cell, evidence in states.items():
            if evidence == {("missing", "snapshot_fallback")}:
                missing.add(cell)
                continue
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
        unknown = sum(
            len(values) > 1 or any(s in {"undetermined", "conflict", "unreadable"}
                                   or reason == "final_evidence_unverified" for s, reason in values)
            for values in states.values()
        )
        return missing, early, unknown + unknown_ranges

    def needed(
        self, conn: Connection, cell: DailyGap, current: uuid.UUID | None, now: dt.datetime
    ) -> bool | None:
        return self.decision(conn, cell, current, now)[0]

    def decision(
        self, conn: Connection, cell: DailyGap, current: uuid.UUID | None, now: dt.datetime
    ) -> tuple[bool | None, str]:
        reason = "coverage_unverified"
        try:
            with conn.begin_nested():
                obs = self.inspect_cell(conn, cell, now)
                if obs is None or obs.cell != cell or obs.status in {
                    "undetermined", "conflict", "unreadable", "early_not_final",
                }:
                    return None, reason
                if obs.status != "missing" or obs.reason not in {
                    "daily_bar_missing", "snapshot_fallback",
                }:
                    return False, obs.reason
                reason = "send_uncertain"
                return self.outstanding(conn, cell, current, now), reason
        except Exception:  # noqa: BLE001 - roll back an unreadable point without taking the slot.
            return None, reason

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
        now: dt.datetime | None = None,
    ) -> bool | None:
        """Recheck SE1 and queued/attempted work while holding the shared egress lease."""
        sent = self.requested(conn, cell.owner, cell.day, current)
        if sent is None:
            return None
        c = daily_bars.c
        try:
            row = conn.execute(
                select(c.source, c.source_licence_id, c.fetched_at).where(
                    c.code == cell.code, c.trade_date == cell.day, c.adj_type == "none",
                )
            ).one_or_none()
        except MultipleResultsFound:
            return None
        if row is not None and row.fetched_at > (now or dt.datetime.now(dt.UTC)):
            return None
        if cell.code in sent:
            return False
        if row is not None and (
            row.source != "mairui_snapshot" or row.source_licence_id != cell.licence
        ):
            return False
        attempted = prior_attempts(conn, cell.owner, cell.day)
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


def budget(conn: Connection, cell: DailyGap, inputs: GapfillInputs, now: dt.datetime) -> int | None:
    try:
        with conn.begin_nested():
            proof = inputs.quota(conn, cell, now)
    except Exception:  # noqa: BLE001 - an unreadable entitlement is quota_unverified.
        return None
    if (
        proof is None
        or proof.day != now.astimezone(BEIJING).date()
        or proof.licence != cell.licence
        or proof.daily_history_allowed is not True
        or not isinstance(proof.reference, str)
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


def booking_covered(
    conn: Connection, cell: DailyGap, inputs: GapfillInputs, now: dt.datetime
) -> bool:
    cap = budget(conn, cell, inputs, now)
    if not cap:
        return False
    open_today = conn.scalar(select(trading_calendar.c.is_open).where(
        trading_calendar.c.date == now.astimezone(BEIJING).date()
    ))
    return open_today is True and 0 < booked_today(conn, cell, now) <= cap


class CoverageUnverifiedError(ValueError):
    """The approved range or its frozen roster has no trusted projection."""


def _discover(
    engine: Engine, inputs: GapfillInputs, now: dt.datetime
) -> tuple[set[DailyGap], set[DailyGap], int] | None:
    deadline = monotonic() + 5

    def remaining_ms() -> int:
        left = int((deadline - monotonic()) * 1000)
        if left < 1:
            raise TimeoutError("scan_failed")
        return left

    def limit_statement(_: Connection, cursor: DBAPICursor, *args: object) -> None:
        cursor.execute(
            "SELECT set_config('statement_timeout', LEAST(NULLIF(setting::int, 0), %s)::text, true)"
            " FROM pg_settings WHERE name = 'statement_timeout'",
            (remaining_ms(),),
        )

    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        event.listen(conn, "before_cursor_execute", limit_statement)
        try:
            result = inputs.classify(conn, now)
            remaining_ms()
            return result
        finally:
            event.remove(conn, "before_cursor_execute", limit_statement)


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

    try:
        now = fetcher._stamp(clock).astimezone(BEIJING)
    except ValueError:
        return ScheduleResult(scan_failed=True)
    if stop.exists() or halt.exists() or inputs.held(halt, now):
        return ScheduleResult()
    try:
        observations = _discover(engine, inputs, now)
    except CoverageUnverifiedError:
        return ScheduleResult(coverage_unverified=1)
    except Exception:  # noqa: BLE001 - discard the entire failed read-only snapshot.
        observations = None
    if observations is None:
        return ScheduleResult(scan_failed=True)
    missing, early, pending = observations
    scanned_at = now
    candidates = None if pending else len(missing)
    if not missing:
        return ScheduleResult(early_not_final=len(early), coverage_unverified=pending,
                              candidates=candidates, scanned_at=scanned_at)
    count = unknown = uncertain = 0
    with single_egress(engine) as lease, engine.begin() as conn:
        if (
            lease is None
            or _halted(conn, False)
            or _halted(conn, True)
            or not conn.scalar(
                select(trading_calendar.c.is_open).where(trading_calendar.c.date == now.date())
            )
        ):
            return ScheduleResult(early_not_final=len(early), coverage_unverified=pending,
                                  candidates=candidates, scanned_at=scanned_at)
        scanned_day = now.date()
        for cell in sorted(missing):
            now = fetcher._stamp(clock).astimezone(BEIJING)
            if (
                now.date() != scanned_day
                or stop.exists()
                or halt.exists()
                or inputs.held(halt, now)
            ):
                break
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
            grant = grant_reader(cell.owner) if grant_reader else None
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
            needed, reason = inputs.decision(conn, cell, None, now)
            if needed is not True:
                uncertain += int(needed is None and reason == "send_uncertain")
                pending += int(needed is None and reason == "coverage_unverified")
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
                auto_version=cell.version,
                grant_reader=same_grant,
                now=stamp,
            )
    return ScheduleResult(count, len(early), unknown, pending, send_uncertain=uncertain,
                          candidates=candidates, scanned_at=scanned_at)
