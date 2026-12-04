"""Capture BJ daily evidence and optionally register verified prices via the shared exit."""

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

from app.cli.bj_listed_prices import HistoryPricePlan, PricePlan, check_tag
from app.cli.daily_bars_se1 import _receipt_json, _sensitive_text
from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars as daily_bars_table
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
from app.marketdata.bj_price_write import (
    BjPriceRefusedError,
    upsert_bj_capture_price,
    upsert_bj_history_prices,
)
from app.marketdata.daily_bars import _approved_owners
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
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info is not None:
        owner = getattr(os, "getuid", lambda: info.st_uid)()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o077:
            raise BjRefusedError("capture_dir_not_private")
    else:
        path.mkdir(parents=True, mode=0o700)
    return path.resolve(strict=True)


def _write_capture(path: Path, raw: bytes) -> str:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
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
    captured: int = 0
    inserted: int = 0
    missing_days: int = 0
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
    attempted = {} if grant is None else bj.attempted_ranges(conn, grant.licence_id)
    pages: list[Page] = []
    protected = 0
    for code, dates in eligible.items():
        for adjust in daily_bars.BJ_ADJUSTMENTS:
            unsent = {
                day for day in dates
                if not any(attempt.includes(day) for attempt in attempted.get((code, adjust), ()))
            }
            protected += len(dates) - len(unsent)
            pages.extend(bj.plan_pages(code, adjust, days, unsent, args.page_days))
    print(f"start={args.start}\nend={args.end}\nopen_days={len(days)}\nlisted_bj={len(listed)}")
    print(f"selected_bj={len(eligible)}\nlisting_unverified={len(unknown & requested)}")
    print(f"old_code_skipped={legacy}\ninvalid_code_skipped={invalid}")
    expected_rows = sum(map(len, eligible.values())) * len(daily_bars.BJ_ADJUSTMENTS)
    print(f"expected_rows={expected_rows}\nprotected_missing={protected}")
    print(f"estimated_calls={len(pages)}")
    print(f"route={daily_bars.BJ_ROUTE}?st=YYYYMMDD&et=YYYYMMDD")
    print(f"page_days={args.page_days} unverified")
    return pages


@dataclass
class _Capture:
    engine: Engine
    cfg: Settings
    clock: daily_bars.Clock
    stops: StopPaths
    grant: daily_bars.DailyBarsGrant
    core: IngestCore
    cap: CallCap
    capture_dir: Path
    write_price: bool = False
    price_plan: PricePlan | HistoryPricePlan | None = None
    until: dt.datetime | None = None

    def check_window(self, page: Page, now: dt.datetime) -> None:
        if self.until is not None and now >= self.until:
            raise BjRefusedError("price_plan_window_ended")
        local = now.astimezone(BEIJING)
        if backfill_start_blocked(now):
            raise BjRefusedError("backfill_start_blocked")
        if page.end > local.date() or (page.end == local.date() and local.time() < FINAL_CUTOFF):
            raise BjRefusedError("trade_date_not_final")

    def preflight(self, page: Page, *, at_wire: bool = False) -> None:
        self.stops.check()
        now = daily_bars._stamp(self.clock)
        self.check_window(page, now)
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
            if not at_wire:
                current = daily_bars.read_daily_bars_grant(now=now, user_id=grant.user_id)
                if not _authorized(conn, scope, current, now):
                    raise BjRefusedError("data_licence_unavailable")
            if until := delayed_until(conn, now, "backfill", len(page.days)):
                raise egress.EgressDenied("higher_priority_pending", until=until)
            pending = ITEMS.where(
                outbox.c.kind == daily_bars.KIND,
                outbox.c.trade_date == now.astimezone(BEIJING).date(),
                outbox.c.batch_kind == "daily", outbox.c.status.in_(("pending", "running")),
            )
            if any(routine(conn, row) for row in conn.execute(pending).mappings()):
                raise egress.EgressDenied(
                    "higher_priority_pending", until=now + dt.timedelta(seconds=1),
                )
            if at_wire and not _authorized(conn, scope, grant, daily_bars._stamp(self.clock)):
                raise BjRefusedError("data_licence_unavailable")
        if at_wire:
            current = daily_bars.read_daily_bars_grant(
                now=daily_bars._stamp(self.clock), user_id=grant.user_id,
            )
        self.stops.check()
        if at_wire:
            final_time = daily_bars._stamp(self.clock)
            self.check_window(page, final_time)
            if current != grant or not valid_grant(current, grant.user_id, final_time):
                raise BjRefusedError("data_licence_unavailable")

    def check_budget(self, conn: Connection) -> None:
        if self.price_plan:
            check_tag(conn, self.cap["tag"], self.price_plan.digest)
        if not cap_available(
            conn, self.cap["tag"], self.cap["max_calls"], additional=1, scope="call_cap",
        ):
            raise BjRefusedError("call_cap_reached_or_unverified")

    def collect(self, page: Page, totals: Totals) -> bool:
        grant = self.grant
        run_id: uuid.UUID | None = None
        stats: dict[str, object] = {}
        received_at: dt.datetime | None = None
        wire_refusal: Exception | None = None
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
                        run_id, stats = bj.reserve(
                            conn, page, self.cap, grant.licence_id,
                            daily_bars._stamp(self.clock),
                            price_plan=self.price_plan.digest if self.price_plan else None,
                            history_prices=isinstance(self.price_plan, HistoryPricePlan),
                        )
                    totals.reserved += 1
                    if not egress.lease_is_valid(
                        lease, time.monotonic() + egress.WINDOW_RECHECK_BUDGET_S,
                    ):
                        raise BjRefusedError("single_egress_not_held")
                    self.stops.check()

                raw_response: bytes | None = None
                response_text: str | None = None
                licence = grant.licence_id

                def observe_raw(raw: bytes) -> None:
                    nonlocal raw_response
                    raw_response = raw

                def plan_wire_allowed() -> bool:
                    nonlocal wire_refusal
                    if self.price_plan is None:
                        return False
                    try:
                        with self.engine.connect() as conn:
                            if isinstance(self.price_plan, HistoryPricePlan):
                                self.price_plan.check_wire(conn, page, grant, self.cap,
                                                           daily_bars._stamp(self.clock))
                            else:
                                days = bj.open_days(conn, page.start, page.end)
                                if days != (page.start,):
                                    raise BjRefusedError("price_plan_requires_open_day")
                                if self.cap["tag"] == self.price_plan.tag:
                                    current = PricePlan.read(conn, days, grant, self.cap)
                                else:
                                    current = PricePlan.listed(
                                        conn, page.start, grant, self.price_plan.tag
                                    )
                                if current != self.price_plan:
                                    raise BjRefusedError("price_plan_changed")
                                stamp = daily_bars._stamp(self.clock)
                                for suspended in (False, True):
                                    visible = current.projected(grant, stamp, suspended=suspended)
                                    target = visible.where(daily_bars_table.c.code == page.code)
                                    if conn.scalar(target):
                                        raise BjRefusedError("already_priced_before_wire")
                        self.preflight(page, at_wire=True)
                    except (BjRefusedError, daily_lists.DailyHaltError, egress.EgressDenied) as exc:
                        wire_refusal = exc
                    return wire_refusal is None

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
                        licence_id=grant.licence_id, user_id=grant.user_id,
                        path=daily_bars.bj_history_path(page.code, page.adjust), secret=secret,
                        priority=Priority.P2, clock=self.clock, stop=self.stops.stop,
                        halt=self.stops.shared,
                        query=daily_bars.history_query(page.start, page.end), decimal=True,
                        preflight=lambda: self.preflight(page), before_send=before_send,
                        wire_allowed=plan_wire_allowed if self.price_plan else None,
                        on_response=observe, on_raw_response=observe_raw,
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
                                fetched_at=received_at, status=str(result.status),
                                body=cast(literal(response_text), JSONB),
                                body_hash=hashlib.sha256(response_text.encode()).hexdigest(),
                            ).returning(raw_payloads.c.id)
                        ).scalar_one()
                    stats["raw_payload_id"] = str(raw_id)
                if (
                    raw_response is None or received_at is None
                    or result.status != 200 or result.signal != Signal.OK
                    or not isinstance(result.body, list)
                ):
                    raise BjRefusedError("bj_response_evidence_unavailable")
                raw_text = raw_response.decode("utf-8", errors="replace")
                if redaction.search(raw_text) or _sensitive_text(raw_text, redaction):
                    raise BjRefusedError("bj_capture_echo_rejected")
                name = f"{page.code}.{page.adjust}.{page.start}-{page.end}.bytes"
                target = self.capture_dir / name
                digest = _write_capture(target, raw_response)
                stats.update(settled=1, captured=1, capture_only=True, capture_file=name,
                             captured_sha256=digest)
                with self.engine.begin() as conn:
                    bj.finish(conn, run_id, stats, received_at, status="partial")
                    if isinstance(self.price_plan, HistoryPricePlan):
                        try:
                            inserted, missing = upsert_bj_history_prices(
                                conn, run_id, owner=grant.user_id, licence_id=grant.licence_id,
                                code=page.code, days=page.days, capture_dir=self.capture_dir,
                                now=daily_bars._stamp(self.clock),
                            )
                        except BjPriceRefusedError as exc:
                            raise BjRefusedError(str(exc)) from None
                        totals.inserted += inserted
                        totals.missing_days += missing
                if self.write_price and not isinstance(self.price_plan, HistoryPricePlan):
                    try:
                        with self.engine.begin() as conn:
                            _evidence, written = upsert_bj_capture_price(
                                conn, run_id, owner=grant.user_id,
                                licence_id=grant.licence_id, code=page.code,
                                day=page.start, capture_dir=self.capture_dir,
                                now=daily_bars._stamp(self.clock),
                            )
                        totals.inserted += written.inserted
                    except BjPriceRefusedError as exc:
                        raise BjRefusedError(str(exc)) from None
                totals.settled += 1
                totals.captured += 1
                return False
        except egress.EgressDenied as exc:
            # False at the transport boundary refunds the shared pacing debit.
            declined = exc.code == "wire_authorization_denied" and wire_refusal is not None
            if run_id is not None and (declined or exc.code in _DEFERRED):
                with self.engine.begin() as conn:
                    bj.release_unsent(conn, run_id)
                totals.reserved -= 1
                run_id = None
            if declined:
                if isinstance(wire_refusal, egress.EgressDenied):
                    exc = wire_refusal
                else:
                    totals.stop_reason = str(wire_refusal)
                    return True
            if exc.code in _DEFERRED:
                totals.deferred_reason = exc.code
                totals.retry_at = exc.until
                return True
            totals.stop_reason = exc.code
        except (BjRefusedError, daily_lists.DailyHaltError) as exc:
            totals.stop_reason = str(exc)
        except Exception:  # noqa: BLE001 - never output database or vendor input
            totals.stop_reason = "daily_bars_bj_failed_no_retry"
        if run_id is not None:
            settled = int(received_at is not None)
            stats["settled"] = settled
            totals.settled += settled
            with self.engine.begin() as conn:
                bj.finish(
                    conn, run_id, stats, daily_bars._stamp(self.clock), status="failed",
                    reason=totals.stop_reason,
                )
        return True


def main(
    argv: list[str] | None = None, *, settings: Settings | None = None,
    engine: Engine | None = None, clock: daily_bars.Clock = lambda: dt.datetime.now(dt.UTC),
    stops: StopPaths | None = None,
) -> int:
    parser = _Parser(prog="daily-bars-bj", allow_abbrev=False)
    parser.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--codes")
    parser.add_argument("--page-days", type=int)
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--tag")
    parser.add_argument("--capture-only", type=Path, metavar="DIR")
    parser.add_argument("--price-only", action="store_true",
                        help="after a single-code capture, write its four prices via upsert")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--listed-prices", choices=("preview", "pilot", "continue"),
                        help="preview a listed pool, verify the first bar, or continue the plan")
    parser.add_argument("--history-prices", choices=("preview", "run"),
                        help="group missing listed BJ prices by stock and consecutive open days")
    parser.add_argument("--pilot-evidence-dir", type=Path, metavar="DIR",
                        help="read the settled pilot capture from another retained private volume")
    parser.add_argument("--plan-digest")
    parser.add_argument("--until", help="end this listed-price run at an offset-aware timestamp")
    totals = Totals()
    try:
        args = parser.parse_args(argv)
        if args.page_days is None:
            args.page_days = 20 if args.history_prices else bj.DEFAULT_PAGE_DAYS
        if args.pilot_evidence_dir is not None:
            if (args.listed_prices not in ("pilot", "continue")
                    or not args.pilot_evidence_dir.is_dir()):
                raise BjRefusedError("pilot_evidence_dir_invalid")
            args.pilot_evidence_dir = _private_capture_dir(args.pilot_evidence_dir)
        if args.apply:
            raise BjRefusedError("formal_apply_not_in_capture_slice")
        preview = "preview" in (args.listed_prices, args.history_prices)
        if args.capture_only is None and not preview:
            raise BjRefusedError("capture_only_required")
        codes = [] if args.codes is None else [
            code.strip() for code in args.codes.split(",") if code.strip()
        ]
        if args.history_prices:
            if args.listed_prices or args.codes is not None or args.price_only:
                raise BjRefusedError("history_requires_listed_pool")
            if args.history_prices == "run" and args.until is None:
                raise BjRefusedError("price_plan_window_required")
        elif args.listed_prices:
            if args.codes is not None or args.price_only or args.page_days != bj.DEFAULT_PAGE_DAYS:
                raise BjRefusedError("price_plan_requires_listed_pool")
        elif args.plan_digest is not None or args.until is not None:
            raise BjRefusedError("price_plan_required")
        elif not codes or len(codes) > 20 or len(set(codes)) != len(codes):
            raise BjRefusedError("capture_requires_explicit_codes")
        args.codes = ",".join(codes)
        if args.price_only and len(codes) != 1:
            raise BjRefusedError("price_only_requires_single_code")
        try:
            cap = parse_call_cap({"tag": args.tag, "max_calls": args.max_calls})
        except ValueError:
            raise BjRefusedError("tag_and_max_calls_required") from None
        if cap["max_calls"] > daily_bars.DAILY_BARS_BACKFILL_BATCH_LIMIT:
            raise BjRefusedError("max_calls_invalid")
        if not (args.listed_prices or args.history_prices) and cap["max_calls"] > 20:
            raise BjRefusedError("capture_cap_exceeds_twenty")
        if args.page_days < 1:
            raise BjRefusedError("page_days_invalid")
        now = daily_bars._stamp(clock)
        until = None
        if args.until is not None:
            try:
                until = dt.datetime.fromisoformat(args.until)
            except ValueError:
                raise BjRefusedError("price_plan_window_invalid") from None
            if until.utcoffset() is None:
                raise BjRefusedError("price_plan_window_invalid")
            if now >= until:
                raise BjRefusedError("price_plan_window_ended")
        local = now.astimezone(BEIJING)
        try:
            start = dt.date.fromisoformat(args.start)
            end = dt.date.fromisoformat(args.end)
        except ValueError:
            raise BjRefusedError("date_range_invalid") from None
        if (start.isoformat(), end.isoformat()) != (args.start, args.end):
            raise BjRefusedError("date_range_invalid")
        if not start <= end <= local.date() or (start != end and not args.history_prices):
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
        plan: PricePlan | HistoryPricePlan | None = None
        with engine.connect() as conn:
            grant = _grant(conn, now)
            if args.history_prices:
                if grant is None:
                    raise BjRefusedError("data_licence_unavailable")
                plan = HistoryPricePlan.read(conn, start, end, grant, cap, args.page_days)
                check_tag(conn, cap["tag"], plan.digest)
                print(f"listed_bj={len(plan.listed)}\nplan_digest={plan.digest}")
                pages = plan.remaining(conn, grant, now)
                if args.history_prices == "preview":
                    return 0
                if args.plan_digest != plan.digest:
                    raise BjRefusedError("price_plan_digest_mismatch")
            elif args.listed_prices:
                days = bj.open_days(conn, start, end)
                if grant is None:
                    raise BjRefusedError("data_licence_unavailable")
                plan = PricePlan.read(conn, days, grant, cap)
                plan.check_tag(conn, cap["tag"])
                print(f"listed_bj={len(plan.codes)}\npool_sha256={plan.pool_digest}")
                print(f"plan_digest={plan.digest}")
                pages = plan.remaining(conn, grant, now)
                if args.listed_prices == "preview":
                    return 0
                if args.plan_digest != plan.digest:
                    raise BjRefusedError("price_plan_digest_mismatch")
                pilot = args.listed_prices == "pilot"
                pages = [p for p in pages if (p.code == plan.codes[0]) == pilot]
            else:
                days = bj.open_days(conn, start, end)
                pages = [p for p in _plan(conn, days, args, grant, now) if p.adjust == "n"]
                if len(pages) > 20:
                    raise BjRefusedError("capture_too_many_pages")
        capture_dir = _private_capture_dir(args.capture_only)
        if grant is None:
            raise BjRefusedError("data_licence_unavailable")
        if cfg.daily_bars_source != "mairui":
            raise BjRefusedError("daily_bars_source_off")
        stop_paths = stops or StopPaths()
        core = runtime.get_ingest_core() or IngestCore(
            cfg=cfg.business.ingest.licences, engine=engine,
        )
        if production:
            ingest_worker._probe_halt_directory()
        collector = _Capture(
            engine, cfg, clock, stop_paths, grant, core, cap, capture_dir,
            write_price=args.price_only or plan is not None, price_plan=plan, until=until,
        )
        if isinstance(plan, PricePlan) and args.listed_prices == "continue":
            plan.require_pilot(engine, grant, capture_dir, now, retained=args.pilot_evidence_dir)
        for page in pages:
            if collector.collect(page, totals):
                break
            if totals.stop_reason or totals.deferred_reason:
                break
        if (isinstance(plan, PricePlan) and args.listed_prices == "pilot"
                and not totals.stop_reason and not totals.deferred_reason):
            plan.require_pilot(engine, grant, capture_dir, daily_bars._stamp(clock),
                               retained=args.pilot_evidence_dir)
            print("pilot_readback=verified")
    except BjRefusedError as exc:
        totals.stop_reason = str(exc)
    except Exception:  # noqa: BLE001 - never expose DB or vendor details
        totals.stop_reason = "daily_bars_bj_failed_no_retry"
    for key in ("reserved", "settled", "captured", "inserted", "stop_reason"):
        print(f"{key}={getattr(totals, key)}")
    if totals.missing_days:
        print(f"received_without_price={totals.missing_days}")
    if totals.deferred_reason:
        print(f"deferred_reason={totals.deferred_reason}")
        if totals.retry_at is not None:
            print(f"retry_at={totals.retry_at.isoformat()}")
    return int(bool(totals.stop_reason))
