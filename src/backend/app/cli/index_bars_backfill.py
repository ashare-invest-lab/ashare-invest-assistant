"""Controlled historical index-bar backfill reusing the benchmark-close grant and ledger."""

from __future__ import annotations

import argparse
import datetime as dt
import uuid
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Connection, Engine, select

from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.market import raw_payloads, trading_calendar
from app.ingest import benchmark_close, daily_lists, egress, runtime
from app.ingest.core import IngestCore
from app.ingest.daily_bars import history_query
from app.ingest.index_bars import HISTORY_PATH, IndexCollector, plan_window, request_key
from app.ingest.mode import verification_is_offline
from app.ingest.rate_grant import Grant
from app.ingest.state import Priority
from app.marketdata.index_bars import BEIJING, final_at
from app.workers import ingest

PROTECTED_START = benchmark_close.PROTECTED_START
PROTECTED_END = benchmark_close.PROTECTED_END


class IndexBackfillError(RuntimeError):
    """Fixed refusal token safe for operator output."""


def _clock() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _check_protected_window(conn: Connection, at: dt.datetime) -> None:
    local = at.astimezone(BEIJING)
    if not (PROTECTED_START <= local.time() < PROTECTED_END):
        return
    is_open = conn.scalar(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == local.date())
    )
    if is_open is True:
        raise IndexBackfillError("protected_close_window")
    if is_open is None:
        raise IndexBackfillError("calendar_uncovered_for_protected_window")


def _in_protected_window(conn: Connection, at: dt.datetime) -> bool:
    try:
        _check_protected_window(conn, at)
    except IndexBackfillError:
        return True
    return False


def _all_projected(
    conn: Connection, grant: Grant, start: dt.date, end: dt.date
) -> bool:
    query = history_query(start, end)
    keys = [
        request_key(grant.licence, "initial", HISTORY_PATH.format(code=code), query)
        for code in benchmark_close.CODES
    ]
    raw = raw_payloads.c
    found = set(
        conn.scalars(
            select(raw.params_hash).where(
                raw.endpoint == HISTORY_PATH,
                raw.params_hash.in_(keys),
                raw.status == "projected",
            )
        )
    )
    return len(found) == len(keys)


def _select_grant(now: dt.datetime, licence_id: uuid.UUID | None) -> tuple[Path, Grant]:
    matches: list[tuple[Path, Grant]] = []
    for path in sorted(benchmark_close.ROOT.glob(f"{benchmark_close.PREFIX}*.json")):
        grant = benchmark_close._grant(path, now)
        if grant is None:
            continue
        if licence_id is not None and grant.licence != licence_id:
            continue
        matches.append((path, grant))
    if not matches:
        raise IndexBackfillError("index_grant_unavailable")
    if len(matches) > 1:
        raise IndexBackfillError("multiple_index_grants")
    return matches[0]


def main(
    argv: list[str],
    *,
    engine: Engine | None = None,
    settings: Settings | None = None,
    clock: Callable[[], dt.datetime] | None = None,
) -> int:
    """Dry-run or apply historical index-bar warmup under the shared benchmark-close grant."""
    parser = argparse.ArgumentParser(prog="index-bars-backfill", allow_abbrev=False)
    parser.add_argument("--start", required=True, type=dt.date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--end", required=True, type=dt.date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--max-calls", type=int, default=None, metavar="N")
    parser.add_argument("--licence-id", type=uuid.UUID, default=None, metavar="UUID")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    moment = clock or _clock
    try:
        now = moment()
        if now.tzinfo is None:
            raise IndexBackfillError("index_clock_must_be_aware")
        today = now.astimezone(BEIJING).date()
        if args.start > args.end or args.end > today:
            raise IndexBackfillError("index_window_invalid")
        if now < final_at(args.end):
            raise IndexBackfillError("index_daily_bar_not_yet_final")
        if args.max_calls is not None and args.max_calls <= 0:
            raise IndexBackfillError("index_max_calls_invalid")
        if verification_is_offline():
            raise IndexBackfillError("verification_offline")
        if daily_lists.STOP.exists() or daily_lists.HALT.exists():
            raise egress.EgressDenied("halt_present")

        cfg = settings if settings is not None else Settings(_env_file=None)
        if engine is None:
            if (
                ingest.legacy_licence_present()
                or ingest.master_key_present()
                or cfg.database_url is None
            ):
                raise IndexBackfillError("ingest_environment_unavailable")
            if args.apply:
                egress.install_guard()
                ingest._probe_halt_directory()
            engine = engine_for(cfg.database_url.get_secret_value(), profile="ingest")

        path, grant = _select_grant(now, args.licence_id)
        with engine.connect() as conn:
            _check_protected_window(conn, now)
            if not benchmark_close._licence_authorised(conn, grant, now):
                raise IndexBackfillError("index_licence_not_authorised")
            used_today = benchmark_close.daily_used_endpoints(conn, grant, today)
        remaining = max(0, grant.cap - len(used_today))

        window = plan_window(engine, authorised_start=args.start, through=args.end, kind="history")
        if window is None:
            raise IndexBackfillError("index_calendar_uncovered_or_closed")

        if args.max_calls is not None:
            if args.max_calls > remaining:
                raise IndexBackfillError("index_max_calls_exceeds_remaining")
            run_limit = args.max_calls
        else:
            run_limit = remaining

        if not args.apply:
            print(
                f"mode=dry-run start={window.start} end={window.end} "
                f"codes={len(benchmark_close.CODES)} used_today={len(used_today)} "
                f"remaining={remaining} max_calls={run_limit}"
            )
            return 0

        if run_limit <= 0:
            with engine.connect() as conn:
                already_done = _all_projected(conn, grant, window.start, window.end)
            if not already_done:
                raise IndexBackfillError("index_daily_quota_exhausted")

        cap_for_day = min(grant.cap, len(used_today) + run_limit)
        core = runtime.get_ingest_core() or IngestCore(
            cfg=cfg.business.ingest.licences, engine=engine
        )

        def authorised(conn: Connection, at: dt.datetime) -> bool:
            return (
                not verification_is_offline()
                and benchmark_close._grant(path, at) == grant
                and benchmark_close._licence_authorised(conn, grant, at)
                and not _in_protected_window(conn, at)
                and not core.scheduler.has_pending_before(Priority.P2)
            )

        def allow(conn: Connection, at: dt.datetime, endpoint: str) -> bool:
            if not authorised(conn, at):
                return False
            at_day = at.astimezone(BEIJING).date()
            if at_day != today:
                return False
            used = benchmark_close.daily_used_endpoints(conn, grant, at_day)
            if len(used) >= cap_for_day:
                return False
            return endpoint != "index_bars.list" or endpoint not in used

        def wire_allowed() -> bool:
            at = moment()
            with engine.connect() as conn:
                return authorised(conn, at)

        batch = IndexCollector(
            engine,
            core=core,
            owner=grant.owner,
            licence_id=grant.licence,
            secret=daily_lists.credential(engine, grant.licence),
            clock=moment,
            stop=daily_lists.STOP,
            halt=daily_lists.HALT,
            allow_reservation=allow,
            wire_allowed=wire_allowed,
            requester=benchmark_close.KIND,
        ).collect(
            window,
            authorised_start=args.start,
            codes=benchmark_close.CODES,
            reuse_directory=True,
        )
        issues = [item for item in batch.issues if item != "bj_index_endpoint_unverified"]
        capped = (
            args.max_calls is not None
            and issues == ["index_reservation_denied"]
            and batch.wire_calls == run_limit
        )
        if batch.deferred_reason is not None:
            print(
                f"refused={batch.deferred_reason} "
                f"wire_calls={batch.wire_calls} projected={batch.projected}"
            )
            return 1
        if issues and not capped:
            print(
                f"refused={','.join(issues)} "
                f"wire_calls={batch.wire_calls} projected={batch.projected}"
            )
            return 1
        print(
            f"mode=apply start={window.start} end={window.end} "
            f"wire_calls={batch.wire_calls} projected={batch.projected} "
            f"revisions={batch.revisions} capped={str(capped).lower()}"
        )
        return 0
    except IndexBackfillError as exc:
        print(f"refused={exc}")
    except egress.EgressDenied as exc:
        print(f"refused={exc.code}")
    except Exception:  # noqa: BLE001 - keep vault, DB, and upstream text off operator output
        print("refused=index_bars_backfill_failed")
    return 1
