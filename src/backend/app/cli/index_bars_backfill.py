"""Controlled historical index-bar backfill reusing the benchmark-close grant and ledger."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import uuid
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Connection, Engine, select

from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.market import raw_payloads, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import benchmark_close, daily_lists, egress, runtime
from app.ingest.core import IngestCore
from app.ingest.daily_bars import history_query
from app.ingest.index_bars import (
    BENCHMARK,
    HISTORY_PATH,
    LIST_PATH,
    IndexCollector,
    _body_hash,
    _directory,
    plan_window,
    request_key,
)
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


def _check_closed_day(conn: Connection, at: dt.datetime) -> None:
    local = at.astimezone(BEIJING)
    is_open = conn.scalar(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == local.date())
    )
    if is_open is True:
        raise IndexBackfillError("index_backfill_requires_closed_day")
    if is_open is None:
        raise IndexBackfillError("index_backfill_calendar_uncovered")


def _is_closed_day(conn: Connection, at: dt.datetime) -> bool:
    try:
        _check_closed_day(conn, at)
    except IndexBackfillError:
        return False
    return True


def _has_cached_directory(
    conn: Connection, grant: Grant, at: dt.datetime, codes: tuple[str, ...],
) -> bool:
    r, log = raw_payloads.c, ingest_request_log.c
    link = (r.request_id == log.id) & (r.params_hash == log.dedup_key)
    found = conn.execute(
        select(r.id, r.fetched_at, r.body, r.body_hash)
        .select_from(raw_payloads.join(ingest_request_log, link))
        .where(
            r.endpoint == LIST_PATH,
            r.status == "ok",
            r.fetched_at <= at,
            log.licence_id == grant.licence,
            log.endpoint_key == "index_bars.list",
            log.dataset == "index_directory",
            log.status == "done",
            log.http_status == 200,
            log.finished_at == r.fetched_at,
        )
        .order_by(r.fetched_at.desc(), r.id.desc())
        .limit(1)
    ).one_or_none()
    if found is None:
        return False
    if found.body is None or found.body_hash != _body_hash(found.body):
        raise IndexBackfillError("index_receipt_hash_conflict")
    try:
        verified = _directory(found.body, "__unused_secret__", codes)
    except ValueError:
        return False
    return set(codes).issubset(item["dm"] for item in verified)


def _resolve_codes(raw_codes: str | None, grant_path: Path) -> tuple[str, ...]:
    requested: tuple[str, ...]
    if raw_codes is None:
        requested = (BENCHMARK,)
    else:
        seen: list[str] = []
        for part in raw_codes.split(","):
            code = part.strip()
            if code and code not in seen:
                seen.append(code)
        if not seen:
            raise IndexBackfillError("index_codes_invalid")
        requested = tuple(seen)
    try:
        receipt = json.loads(grant_path.read_text(encoding="utf-8"))
        endpoint_raw = receipt.get("endpoint", "")
    except (OSError, ValueError, TypeError):
        raise IndexBackfillError("index_grant_unavailable") from None
    allowed_endpoints = {
        item.strip() for item in str(endpoint_raw).split(",") if item.strip()
    }
    for code in requested:
        if code not in benchmark_close.CODES:
            raise IndexBackfillError("index_codes_not_authorised")
        if HISTORY_PATH.format(code=code) not in allowed_endpoints:
            raise IndexBackfillError("index_codes_not_authorised")
    return requested


def _all_projected(
    conn: Connection,
    grant: Grant,
    start: dt.date,
    end: dt.date,
    codes: tuple[str, ...] = (BENCHMARK,),
) -> bool:
    query = history_query(start, end)
    keys = [
        request_key(grant.licence, "initial", HISTORY_PATH.format(code=code), query)
        for code in codes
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
    parser.add_argument("--codes", type=str, default=None, metavar="CODE[,CODE...]")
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
        codes = _resolve_codes(args.codes, path)
        with engine.connect() as conn:
            _check_protected_window(conn, now)
            _check_closed_day(conn, now)
            if not benchmark_close._licence_authorised(conn, grant, now):
                raise IndexBackfillError("index_licence_not_authorised")
            if not _has_cached_directory(conn, grant, now, codes):
                raise IndexBackfillError("index_directory_cache_cold")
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
                f"codes={len(codes)} used_today={len(used_today)} "
                f"remaining={remaining} max_calls={run_limit}"
            )
            return 0

        if run_limit <= 0:
            with engine.connect() as conn:
                already_done = _all_projected(conn, grant, window.start, window.end, codes)
            if not already_done:
                raise IndexBackfillError("index_daily_quota_exhausted")

        cap_for_day = min(grant.cap, len(used_today) + run_limit)
        core = runtime.get_ingest_core() or IngestCore(
            cfg=cfg.business.ingest.licences, engine=engine
        )

        def authorised(conn: Connection, at: dt.datetime) -> bool:
            return (
                at.tzinfo is not None
                and at.astimezone(BEIJING).date() == today
                and not verification_is_offline()
                and benchmark_close._grant(path, at) == grant
                and benchmark_close._licence_authorised(conn, grant, at)
                and not _in_protected_window(conn, at)
                and _is_closed_day(conn, at)
                and not core.scheduler.has_pending_before(Priority.P2)
            )

        def allow(conn: Connection, at: dt.datetime, endpoint: str) -> bool:
            if not authorised(conn, at):
                return False
            if endpoint == "index_bars.list":
                return False
            at_day = at.astimezone(BEIJING).date()
            if at_day != today:
                return False
            used = benchmark_close.daily_used_endpoints(conn, grant, at_day)
            return bool(len(used) < cap_for_day)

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
            codes=codes,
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
