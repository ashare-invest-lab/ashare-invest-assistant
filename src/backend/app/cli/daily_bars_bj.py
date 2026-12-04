"""Read-only by default; optionally collect BJ history through the shared Mairui exit."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import os
import re
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Never
from urllib.parse import quote

from sqlalchemy import Connection, Engine, cast, insert, literal
from sqlalchemy.dialects.postgresql import JSONB

from app.bj_offline_volume import RowReject, revoke_reviewed_bj_volume
from app.bj_volume_evidence import (
    REVIEWED_MANIFEST,
    BjVolumeConfirmation,
    confirm_reviewed_bj_volume,
)
from app.cli.daily_bars_se1 import _receipt_json
from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.daily_bars import outbox
from app.db.tables.market import raw_payloads
from app.ingest import daily_bars, daily_lists, egress, runtime
from app.ingest import daily_bars_bj as bj
from app.ingest.core import IngestCore
from app.ingest.daily_bars_bj import BjRefusedError, Page
from app.ingest.daily_bars_consumer import _authorized, _halted, _pause
from app.ingest.daily_bars_plan import BEIJING, backfill_start_blocked
from app.ingest.daily_bars_routine import ITEMS, routine
from app.ingest.daily_bars_schedule import delayed_until
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import (
    DailyBar,
    DailyBarsResult,
    _approved_owners,
    daily_bar_write_allowed,
    upsert_daily_bars,
)
from app.marketdata.daily_bars_outbox import CallCap, parse_call_cap, valid_grant
from app.marketdata.daily_bars_recovery import cap_available
from app.workers import ingest as ingest_worker
from app.workers import jobs

FINAL_CUTOFF = dt.time(17, 45)
_DEFERRED = frozenset({
    "higher_priority_pending", "shared_pause", "shared_rate_limited", "shared_limiter_unavailable",
})


@dataclass(frozen=True)
class StopPaths:
    stop: Path = daily_lists.STOP
    shared: Path = daily_lists.HALT
    listed: Path = daily_bars.HALT
    routine: Path = daily_bars.ROUTINE_HALT

    def check(self) -> None:
        if any(path.exists() for path in (self.stop, self.shared, self.listed, self.routine)):
            raise BjRefusedError("halt_present")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise BjRefusedError("arguments_invalid")


def _private_capture_dir(path: Path) -> Path:
    """Accept only an existing or creatable owner-private directory, never a symlink."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info is not None:
        owner = getattr(os, "getuid", lambda: info.st_uid)()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner:
            raise BjRefusedError("capture_dir_not_private")
        if info.st_mode & 0o077:
            raise BjRefusedError("capture_dir_not_private")
    else:
        path.mkdir(parents=True, mode=0o700)
    return path.resolve(strict=True)


def _write_capture(path: Path, raw: bytes) -> str:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(raw)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    return hashlib.sha256(raw).hexdigest()


@dataclass
class Totals:
    reserved: int = 0
    settled: int = 0
    inserted: int = 0
    blocked: int = 0
    missing: int = 0
    stop_reason: str = ""
    deferred_reason: str = ""
    retry_at: dt.datetime | None = None


def _grant(conn: Connection, now: dt.datetime) -> daily_bars.DailyBarsGrant | None:
    grants = [
        grant for owner in _approved_owners(conn)
        if valid_grant(
            grant := daily_bars.read_daily_bars_grant(now=now, user_id=owner), owner, now,
        )
    ]
    return grants[0] if len(grants) == 1 else None


def _plan(
    conn: Connection, days: tuple[dt.date, ...], args: argparse.Namespace,
    grant: daily_bars.DailyBarsGrant | None, now: dt.datetime,
) -> list[Page]:
    listed, unknown = bj.listed_bj_plan(conn, days)
    requested = set(listed) | unknown
    if args.codes is not None:
        requested = set(args.codes.split(","))
        if not requested <= set(listed) | unknown:
            raise BjRefusedError("codes_not_in_bj_pool")
    eligible = {}
    legacy = invalid = 0
    for code in sorted(requested & listed.keys()):
        try:
            daily_bars.bj_history_path(code)
        except daily_bars.OldBjCodeError:
            legacy += 1
        except daily_lists.DailyHaltError:
            invalid += 1
        else:
            eligible[code] = listed[code]

    ready = (
        {} if grant is None else bj.ready_days(conn, tuple(eligible), days, grant.licence_id, now)
    )
    attempted = {} if grant is None else bj.attempted_ranges(conn, grant.licence_id)
    pages: list[Page] = []
    reused = missing = protected = 0
    for code, dates in eligible.items():
        for adjust in daily_bars.BJ_ADJUSTMENTS:
            unfilled = dates - ready.get((code, daily_bars.BJ_STORAGE_ADJUSTMENT[adjust]), set())
            unsent = {
                day for day in unfilled
                if not any(attempt.includes(day) for attempt in attempted.get((code, adjust), ()))
            }
            reused += len(dates) - len(unfilled)
            missing += len(unfilled)
            protected += len(unfilled) - len(unsent)
            pages.extend(bj.plan_pages(code, adjust, days, unsent, args.page_days))

    print(f"start={args.start}\nend={args.end}\nopen_days={len(days)}\nlisted_bj={len(listed)}")
    print(f"selected_bj={len(eligible)}\nlisting_unverified={len(unknown & requested)}")
    print(f"old_code_skipped={legacy}\ninvalid_code_skipped={invalid}")
    expected_rows = sum(map(len, eligible.values())) * len(daily_bars.BJ_ADJUSTMENTS)
    print(f"expected_rows={expected_rows}\nready_reused={reused}")
    print(f"missing_before={missing}\nprotected_missing={protected}\nestimated_calls={len(pages)}")
    print(f"route={daily_bars.BJ_ROUTE}?st=YYYYMMDD&et=YYYYMMDD")
    print(f"page_days={args.page_days} unverified")
    return pages


@dataclass
class _Collector:
    engine: Engine
    cfg: Settings
    clock: daily_bars.Clock
    stops: StopPaths
    grant: daily_bars.DailyBarsGrant
    core: IngestCore
    cap: CallCap
    unit_evidence: BjVolumeConfirmation | None
    capture_dir: Path | None = None

    def preflight(self, page: Page) -> None:
        self.stops.check()
        now = daily_bars._stamp(self.clock)
        local = now.astimezone(BEIJING)
        if backfill_start_blocked(now):
            raise BjRefusedError("backfill_start_blocked")
        if page.end > local.date() or (page.end == local.date() and local.time() < FINAL_CUTOFF):
            raise BjRefusedError("trade_date_not_final")
        client = jobs._redis(self.cfg)
        try:
            if client.exists(self.cfg.ingest_paused_key):
                raise BjRefusedError("ingest_paused")
        finally:
            client.close()
        grant = self.grant
        scope: dict[str, object] = {
            "user_id": grant.user_id, "source_licence_id": grant.licence_id,
            "receipt_id": grant.receipt_id, "receipt_digest": grant.digest, "stats": {},
        }
        with self.engine.connect() as conn:
            if _halted(conn, False) or _halted(conn, True, uncertain_blocks=False):
                raise BjRefusedError("db_halt_present")
            if _pause(conn, scope, now, core=self.core):
                raise BjRefusedError("licence_cooldown")
            current = daily_bars.read_daily_bars_grant(now=now, user_id=grant.user_id)
            if not _authorized(conn, scope, current, now):
                raise BjRefusedError("data_licence_unavailable")
            if until := delayed_until(conn, now, "backfill", len(page.days)):
                raise egress.EgressDenied("higher_priority_pending", until=until)
            pending = ITEMS.where(
                outbox.c.kind == daily_bars.KIND, outbox.c.trade_date == local.date(),
                outbox.c.batch_kind == "daily", outbox.c.status.in_(("pending", "running")),
            )
            if any(routine(conn, row) for row in conn.execute(pending).mappings()):
                raise egress.EgressDenied(
                    "higher_priority_pending", until=now + dt.timedelta(seconds=1),
                )
        self.stops.check()
        if self.capture_dir is None and not daily_bar_write_allowed(page.code):
            raise BjRefusedError("bj_write_gate_closed")

    def check_budget(self, conn: Connection) -> None:
        if not cap_available(
            conn, self.cap["tag"], self.cap["max_calls"], additional=1, scope="call_cap",
        ):
            raise BjRefusedError("call_cap_reached_or_unverified")

    def collect(self, page: Page, totals: Totals) -> bool:
        """Return whether the rest of this segment should be skipped."""
        grant = self.grant
        run_id: uuid.UUID | None = None
        stats: dict[str, object] = {}
        received_at: dt.datetime | None = None
        try:
            self.preflight(page)
            with egress.single_egress(self.engine) as lease:
                if lease is None:
                    raise BjRefusedError("single_egress_not_held")
                with self.engine.connect() as conn:
                    if bj.previously_attempted(conn, page, grant.licence_id):
                        return False
                    self.check_budget(conn)

                def before_send() -> None:
                    nonlocal run_id, stats
                    self.preflight(page)
                    with self.engine.begin() as conn:
                        self.check_budget(conn)
                        reservation = bj.reserve(
                            conn, page, self.cap, grant.licence_id, daily_bars._stamp(self.clock),
                            unit_evidence=(self.unit_evidence.audit(page.code)
                                           if self.unit_evidence is not None else None),
                        )
                    run_id, stats = reservation
                    totals.reserved += 1
                    if not egress.lease_is_valid(
                        lease, time.monotonic() + egress.WINDOW_RECHECK_BUDGET_S,
                    ):
                        raise BjRefusedError("single_egress_not_held")
                    self.stops.check()

                response_text: str | None = None
                raw_response: bytes | None = None
                licence = grant.licence_id

                def observe_raw(raw: bytes) -> None:
                    nonlocal raw_response
                    raw_response = raw

                def observe(body: object) -> None:
                    nonlocal received_at, response_text
                    received_at = daily_bars._stamp(self.clock)
                    response_text = _receipt_json(body, redaction)

                secret = daily_lists.credential(self.engine, grant.licence_id)
                if not secret:
                    raise BjRefusedError("data_licence_unavailable")
                try:
                    redaction = re.compile(
                        "|".join(re.escape(value) for value in (
                            quote(secret, safe=""), secret, str(licence), licence.hex,
                        )),
                        re.IGNORECASE,
                    )
                    result = egress.mairui_get(
                        lease=lease, core=self.core, engine=self.engine,
                        licence_id=grant.licence_id,
                        user_id=grant.user_id,
                        path=daily_bars.bj_history_path(page.code, page.adjust), secret=secret,
                        priority=Priority.P2, clock=self.clock, stop=self.stops.stop,
                        halt=self.stops.shared,
                        query=daily_bars.history_query(page.start, page.end),
                        decimal=True, preflight=lambda: self.preflight(page),
                        before_send=before_send, on_response=observe,
                        on_raw_response=observe_raw if self.capture_dir is not None else None,
                        persist_network_backoff=True,
                    )
                finally:
                    secret = ""
                if result.status and received_at is None:
                    received_at = daily_bars._stamp(self.clock)
                if run_id is None:
                    raise BjRefusedError("daily_bars_network")
                if received_at is not None:
                    if response_text is None:
                        raise BjRefusedError("bj_response_evidence_unavailable")
                    with self.engine.begin() as conn:
                        raw_id = conn.execute(
                            insert(raw_payloads).values(
                                endpoint=daily_bars.BJ_ROUTE.format(
                                    code="{code}", adjust=page.adjust,
                                ),
                                params_hash=hashlib.sha256(
                                    f"{page.code}:{page.start}:{page.end}".encode(),
                                ).hexdigest(),
                                fetched_at=received_at,
                                status=str(result.status),
                                body=cast(literal(response_text), JSONB),
                                body_hash=hashlib.sha256(response_text.encode()).hexdigest(),
                            ).returning(raw_payloads.c.id)
                        ).scalar_one()
                    stats["raw_payload_id"] = str(raw_id)
                if self.capture_dir is not None:
                    if (
                        raw_response is None or received_at is None
                        or result.status != 200 or result.signal != Signal.OK
                        or not isinstance(result.body, list)
                    ):
                        raise BjRefusedError("bj_response_evidence_unavailable")
                    if redaction.search(raw_response.decode("utf-8", errors="replace")):
                        raise BjRefusedError("bj_capture_echo_rejected")
                    name = f"{page.code}.{page.adjust}.{page.start}-{page.end}.bytes"
                    target = self.capture_dir / name
                    digest = _write_capture(target, raw_response)
                    stats.update(captured=1, capture_only=True, capture_file=name,
                                 captured_sha256=digest)
                    with self.engine.begin() as conn:
                        bj.finish(conn, run_id, stats, received_at, status="partial")
                    totals.settled += 1
                    return False
                return self.store(page, run_id, stats, result, received_at, totals)

        except egress.EgressDenied as exc:
            if exc.code in _DEFERRED:
                if run_id is not None:
                    # Only discard the provisional row from this confirmed unsent call.
                    with self.engine.begin() as conn:
                        bj.release_unsent(conn, run_id)
                    totals.reserved -= 1
                totals.deferred_reason = exc.code
                totals.retry_at = exc.until
                return True
            reason = exc.code
        except (BjRefusedError, daily_lists.DailyHaltError) as exc:
            reason = str(exc)
        except Exception:  # noqa: BLE001 - never output database or vendor input
            reason = "daily_bars_bj_failed_no_retry"
        totals.stop_reason = reason
        if reason == "bj_write_gate_closed":
            totals.blocked += len(page.days)
        if run_id is not None:
            closed_at = daily_bars._stamp(self.clock)
            stats.update(
                settled=int(received_at is not None), blocked=len(page.days),
                missing_days=[day.isoformat() for day in page.days],
            )
            totals.settled += int(received_at is not None)
            totals.missing += len(page.days)
            if reason != "bj_write_gate_closed":
                totals.blocked += len(page.days)
            try:
                with self.engine.begin() as conn:
                    bj.finish(conn, run_id, stats, closed_at, status="failed", reason=reason)
            except Exception:  # noqa: BLE001 - existing reservation remains durable
                totals.stop_reason = "bj_ledger_settlement_failed"
        return True

    def store(
        self, page: Page, run_id: uuid.UUID, stats: dict[str, object],
        result: egress.EgressResult, received_at: dt.datetime | None, totals: Totals,
    ) -> bool:
        if received_at is None:
            raise BjRefusedError("daily_bars_network")
        bars: tuple[DailyBar, ...]
        if result.signal == Signal.DATA_MISSING:
            bars = ()
        elif result.signal == Signal.OK and result.status == 200:
            parsed = daily_bars.parse_history(
                page.code, page.start, page.end, result.body,
                adj_type=daily_bars.BJ_STORAGE_ADJUSTMENT[page.adjust],
            )
            bars = tuple(bar for bar in parsed.bars if bar.trade_date in page.days)
        else:
            if result.signal in {
                Signal.INVALID, Signal.NOT_ENTITLED, Signal.CLIENT_ERROR, Signal.UNKNOWN_RESPONSE,
            }:
                daily_bars.persist_halt(self.stops.listed)
            raise BjRefusedError(f"daily_bars_{result.signal.value}")
        gap_days = set(page.days) - {bar.trade_date for bar in bars}
        short_page = bool(gap_days)
        with self.engine.begin() as conn:
            self.stops.check()
            written = upsert_daily_bars(
                conn, DailyBarsResult(bars=bars), source="mairui",
                licence_id=self.grant.licence_id, fetched_at=received_at,
            )
            blocked = written.blocked_bj_unconfirmed + written.conflicts
            if blocked:
                adjustment = daily_bars.BJ_STORAGE_ADJUSTMENT[page.adjust]
                ready = bj.ready_days(
                    conn, (page.code,), page.days, self.grant.licence_id, received_at,
                )
                gap_days |= set(page.days) - ready.get((page.code, adjustment), set())
            stats.update(
                settled=1, inserted=written.inserted, blocked=blocked,
                missing_days=[day.isoformat() for day in sorted(gap_days)],
            )
            bj.finish(
                conn, run_id, stats, received_at,
                status="partial" if gap_days or blocked else "ok",
            )
        totals.settled += 1
        totals.inserted += written.inserted
        totals.blocked += blocked
        totals.missing += len(gap_days)
        return short_page or bool(blocked)


def main(
    argv: list[str] | None = None, *, settings: Settings | None = None,
    engine: Engine | None = None, clock: daily_bars.Clock = lambda: dt.datetime.now(dt.UTC),
    stops: StopPaths | None = None,
) -> int:
    parser = _Parser(prog="daily-bars-bj", allow_abbrev=False)
    parser.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--codes")
    parser.add_argument("--page-days", type=int, default=bj.DEFAULT_PAGE_DAYS,
                        help="open trading days per request; provider limit unverified")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--tag")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--capture-only", type=Path, metavar="DIR",
                        help="capture raw HTTP response bytes without market/projection writes")
    parser.add_argument("--unit-evidence", type=Path, metavar="DIR",
                        help="directory containing the reviewed JSON and TDX .day files")
    totals = Totals()
    revoke_reviewed_bj_volume()
    try:
        args = parser.parse_args(argv)
        cap = None
        if args.apply and args.capture_only is not None:
            raise BjRefusedError("capture_and_apply_are_exclusive")
        if args.capture_only is not None and args.unit_evidence is not None:
            raise BjRefusedError("capture_and_unit_evidence_are_exclusive")
        if args.capture_only is not None:
            codes = (
                [] if args.codes is None
                else [c.strip() for c in args.codes.split(",") if c.strip()]
            )
            if not codes or len(codes) > 20 or len(set(codes)) != len(codes):
                raise BjRefusedError("capture_requires_explicit_codes")
            args.codes = ",".join(codes)
        if (
            args.apply or args.capture_only is not None
            or args.max_calls is not None or args.tag is not None
        ):
            try:
                cap = parse_call_cap({"tag": args.tag, "max_calls": args.max_calls})
            except ValueError:
                raise BjRefusedError("tag_and_max_calls_required") from None
            if cap["max_calls"] > daily_bars.DAILY_BARS_BACKFILL_BATCH_LIMIT:
                raise BjRefusedError("max_calls_invalid")
            if args.capture_only is not None and cap["max_calls"] > 20:
                raise BjRefusedError("capture_cap_exceeds_twenty")
        if args.page_days < 1:
            raise BjRefusedError("page_days_invalid")
        now = daily_bars._stamp(clock)
        local = now.astimezone(BEIJING)
        try:
            start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
            if (start.isoformat(), end.isoformat()) != (args.start, args.end):
                raise ValueError
        except ValueError:
            raise BjRefusedError("date_range_invalid") from None
        if not start <= end <= local.date():
            raise BjRefusedError("date_range_invalid")
        if args.capture_only is not None and start != end:
            raise BjRefusedError("capture_requires_single_date")
        if end == local.date() and local.time() < FINAL_CUTOFF:
            raise BjRefusedError("trade_date_not_final")
        cfg = settings if settings is not None else Settings(_env_file=None)
        production = engine is None
        if engine is None:
            if ingest_worker.legacy_licence_present() or ingest_worker.master_key_present():
                raise BjRefusedError("ingest_environment_refused")
            if cfg.database_url is None:
                raise BjRefusedError("database_unavailable")
            egress.install_guard()
            engine = engine_for(cfg.database_url.get_secret_value(), profile="ingest")
        with engine.connect() as conn:
            days = bj.open_days(conn, start, end)
            grant = _grant(conn, now)
            pages = _plan(conn, days, args, grant, now)
        if args.capture_only is not None:
            args.capture_only = _private_capture_dir(args.capture_only)
        unit_evidence = None
        if args.apply and args.unit_evidence is not None:
            unit_evidence = confirm_reviewed_bj_volume(args.unit_evidence, REVIEWED_MANIFEST)
        if args.capture_only is not None:
            pages = [page for page in pages if page.adjust == "n"]
            if len(pages) > 20:
                raise BjRefusedError("capture_too_many_pages")
        gate_closed = {page.code for page in pages if not daily_bar_write_allowed(page.code)}
        print(f"bj_write_gate={'closed' if gate_closed else 'open'}")
        if not args.apply and args.capture_only is None:
            print(f"grant={'available' if grant is not None else 'unavailable'}")
            print("dry-run sent=0")
            return 0
        if grant is None or cap is None:
            raise BjRefusedError("data_licence_unavailable")
        if cfg.daily_bars_source != "mairui":
            raise BjRefusedError("daily_bars_source_off")
        if gate_closed and args.capture_only is None:
            totals.blocked = sum(len(page.days) for page in pages if page.code in gate_closed)
            raise BjRefusedError("bj_write_gate_closed")
        stop_paths = stops or StopPaths()
        core = runtime.get_ingest_core() or IngestCore(
            cfg=cfg.business.ingest.licences, engine=engine,
        )
        if production:
            ingest_worker._probe_halt_directory()
        collector = _Collector(
            engine, cfg, clock, stop_paths, grant, core, cap, unit_evidence, args.capture_only,
        )
        suppressed: tuple[str, daily_bars.BjAdjustment, dt.date] | None = None
        for page in pages:
            segment = (page.code, page.adjust, page.segment_end)
            if suppressed == segment:
                continue
            if collector.collect(page, totals):
                suppressed = segment
            if totals.stop_reason or totals.deferred_reason:
                break
    except (BjRefusedError, RowReject) as exc:
        totals.stop_reason = str(exc)
    except Exception:  # noqa: BLE001 - do not expose aborted connection or upstream inputs
        totals.stop_reason = "daily_bars_bj_failed_no_retry"
    finally:
        revoke_reviewed_bj_volume()

    for key in ("reserved", "settled", "inserted", "blocked", "missing", "stop_reason"):
        print(f"{key}={getattr(totals, key)}")
    if totals.deferred_reason:
        print(f"deferred_reason={totals.deferred_reason}")
        if totals.retry_at is not None:
            print(f"retry_at={totals.retry_at.isoformat()}")
    return int(bool(totals.stop_reason))
