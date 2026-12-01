"""Plan BJ daily-bar history and apply via the exclusive Mairui egress."""

from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Never

from sqlalchemy import Connection, Engine

from app.common.errors import AppError
from app.config import Settings
from app.db.engine import engine_for
from app.ingest import daily_bars, daily_lists, egress, runtime
from app.ingest.core import IngestCore
from app.ingest.daily_bars_bj import (
    BJ_ROUTE,
    AttemptLedger,
    BjRefusedError,
    BjRunResult,
    bj_history_path,
    bj_write_gate_open,
    listed_bj_plan,
    ready_codes,
    run_batch,
)
from app.ingest.daily_bars_consumer import _authorized, _halted, _pause
from app.ingest.daily_bars_plan import BEIJING, backfill_start_blocked
from app.ingest.daily_bars_schedule import delayed_until
from app.ingest.state import Priority
from app.marketdata.daily_bars import (
    DailyBarsResult,
    UpsertStats,
    _approved_owners,
    upsert_daily_bars,
)
from app.marketdata.daily_bars_outbox import valid_grant
from app.reports.service import covered
from app.workers import ingest as ingest_worker

DEFAULT_LEDGER = Path("/run/aia/state/daily-bars-bj/attempts.jsonl")
FINAL_CUTOFF = dt.time(17, 45)


@dataclass(frozen=True)
class StopPaths:
    stop: Path = daily_lists.STOP
    shared: Path = daily_lists.HALT
    halt: Path = daily_bars.HALT

    def check(self) -> None:
        if any(path.exists() for path in (self.stop, self.shared, self.halt)):
            raise BjRefusedError("halt_present")


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise BjRefusedError("arguments_invalid")


def _grant(conn: Connection, now: dt.datetime) -> daily_bars.DailyBarsGrant | None:
    grants = [
        grant for owner in _approved_owners(conn)
        if valid_grant(
            grant := daily_bars.read_daily_bars_grant(now=now, user_id=owner), owner, now,
        )
    ]
    return grants[0] if len(grants) == 1 else None


def _collect(
    *, args: argparse.Namespace, engine: Engine, cfg: Settings, clock: daily_bars.Clock,
    stops: StopPaths, grant: daily_bars.DailyBarsGrant, pending: list[str], days: list[dt.date],
    start: dt.date, end: dt.date, production: bool,
) -> BjRunResult:
    core = runtime.get_ingest_core() or IngestCore(cfg=cfg.business.ingest.licences, engine=engine)
    scope: dict[str, object] = {
        "user_id": grant.user_id, "source_licence_id": grant.licence_id,
        "receipt_id": grant.receipt_id, "receipt_digest": grant.digest, "stats": {},
    }

    def preflight() -> None:
        stops.check()
        now = daily_bars._stamp(clock)
        with engine.connect() as conn:
            if _halted(conn, False):
                raise BjRefusedError("db_halt_present")
            if _pause(conn, scope, now, core=core):
                raise BjRefusedError("licence_cooldown")
            current = daily_bars.read_daily_bars_grant(now=now, user_id=grant.user_id)
            if not _authorized(conn, scope, current, now):
                raise BjRefusedError("data_licence_unavailable")
            if delayed_until(conn, now, "backfill", len(days)):
                raise BjRefusedError("history_window_deferred")
        stops.check()

    def write(parsed: DailyBarsResult, fetched_at: dt.datetime) -> UpsertStats:
        if fetched_at < dt.datetime.combine(days[-1], dt.time(15), BEIJING):
            raise BjRefusedError("response_before_close")
        with engine.begin() as conn:
            stops.check()
            return upsert_daily_bars(
                conn, parsed, source="mairui", licence_id=grant.licence_id, fetched_at=fetched_at,
            )

    preflight()
    if not pending:
        return BjRunResult()
    if production:
        ingest_worker._probe_halt_directory()
    with egress.single_egress(engine) as lease:
        if lease is None:
            raise BjRefusedError("single_egress_not_held")
        args.ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ledger = AttemptLedger(args.ledger)

        def send(path: str, query: str) -> egress.EgressResult:
            secret = daily_lists.credential(engine, grant.licence_id)
            if not secret:
                raise BjRefusedError("data_licence_unavailable")
            try:
                return egress.mairui_get(
                    lease=lease, core=core, engine=engine, licence_id=grant.licence_id,
                    user_id=grant.user_id, path=path, secret=secret, priority=Priority.P1,
                    clock=clock, stop=stops.stop, halt=stops.halt, query=query, decimal=True,
                    preflight=preflight, before_send=preflight, persist_network_backoff=True,
                )
            finally:
                secret = ""

        return run_batch(
            codes=pending, start=start, end=end, route=bj_history_path, send=send, write=write,
            ledger=ledger, preflight=preflight, clock=clock, halt=stops.halt,
        )


def main(
    argv: list[str] | None = None, *, settings: Settings | None = None,
    engine: Engine | None = None, clock: daily_bars.Clock = lambda: dt.datetime.now(dt.UTC),
    stops: StopPaths | None = None,
) -> int:
    parser = _Parser(prog="daily-bars-bj", allow_abbrev=False)
    parser.add_argument("--start", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--end", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--codes")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--apply", action="store_true")
    try:
        args = parser.parse_args(argv)
        limit = daily_bars.DAILY_BARS_BACKFILL_BATCH_LIMIT
        if (args.apply and args.max_calls is None) or (
            args.max_calls is not None and not 1 <= args.max_calls <= limit
        ):
            raise BjRefusedError("max_calls_invalid")
        stamp = daily_bars._stamp(clock)
        local = stamp.astimezone(BEIJING)
        try:
            start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
            if (start.isoformat(), end.isoformat()) != (args.start, args.end):
                raise ValueError
            if not start <= end <= local.date():
                raise ValueError
        except ValueError:
            raise BjRefusedError("date_range_invalid") from None
        if end == local.date() and local.time() < FINAL_CUTOFF:
            raise BjRefusedError("trade_date_not_final")
        if args.apply and backfill_start_blocked(stamp):
            raise BjRefusedError("backfill_start_blocked")

        production = engine is None
        cfg = settings if settings is not None else Settings(_env_file=None)
        if engine is None:
            if ingest_worker.legacy_licence_present() or ingest_worker.master_key_present():
                raise BjRefusedError("ingest_environment_refused")
            if cfg.database_url is None:
                raise BjRefusedError("database_unavailable")
            egress.install_guard()
            engine = engine_for(cfg.database_url.get_secret_value(), profile="ingest")
        with engine.connect() as conn:
            days = []
            for ordinal in range(start.toordinal(), end.toordinal() + 1):
                day = dt.date.fromordinal(ordinal)
                if covered(conn, day):
                    days.append(day)
            if not days:
                print("calendar_not_covered")
                return 1
            if (
                args.apply and dt.time(17) <= local.time() < FINAL_CUTOFF
                and covered(conn, local.date())
            ):
                raise BjRefusedError("backfill_lock_window")
            codes, skipped = listed_bj_plan(conn, end)
            listed_count = len(codes) + len(skipped)
            if args.codes is not None:
                requested = set(args.codes.split(","))
                if not requested <= set(codes).union(skipped):
                    raise BjRefusedError("--codes not in listed BJ universe")
                codes = [code for code in codes if code in requested]
            grant = _grant(conn, stamp)
            ready = set() if grant is None else ready_codes(
                conn, codes, days, grant.licence_id, stamp, grant.user_id,
            )

        pending = [code for code in codes if code not in ready]
        gate_open = bj_write_gate_open(codes)
        print(f"start={start}\nend={end}\nopen_days={len(days)}\nlisted_bj={listed_count}")
        print(f"old_code_skipped={len(skipped)}\nready_reused={len(ready)}")
        print(f"estimated_calls={len(pending)}\nestimated_rows={len(pending) * len(days)}")
        print(f"route={BJ_ROUTE}?st=YYYYMMDD&et=YYYYMMDD\npacing_s>=2")
        print(f"bj_write_gate={'open' if gate_open else 'closed'}")
        if grant is None:
            print("grant=unavailable")
        if not args.apply:
            print("dry-run sent=0")
            return 0
        if grant is None:
            raise BjRefusedError("data_licence_unavailable")
        if not gate_open:
            raise BjRefusedError("bj_write_gate_closed")
        if len(pending) > args.max_calls:
            raise BjRefusedError("max_calls_exceeded")
        stops = stops or StopPaths()
        stops.check()
        if cfg.daily_bars_source != "mairui":
            raise BjRefusedError("daily_bars_source_off")
        result = _collect(
            args=args, engine=engine, cfg=cfg, clock=clock, stops=stops, grant=grant,
            pending=pending, days=days, start=start, end=end, production=production,
        )
    except BjRefusedError as exc:
        print(f"refused: {exc} sent=0")
        return 1
    except AppError as exc:
        if (exc.details or {}).get("issue") == "CALENDAR_NOT_COVERED":
            print("calendar_not_covered")
        else:
            print("refused: calendar_unavailable")
        return 1
    except Exception:  # noqa: BLE001 - never print exception data or credentials
        print("refused: daily_bars_bj_failed_no_retry")
        return 1

    for key in (
        "sent", "responses", "inserted", "unchanged", "blocked_bj", "missing", "skipped_ledger",
    ):
        print(f"{key}={getattr(result, key)}")
    print(f"stop_reason={result.stop_reason or ''}")
    return int(result.stop_reason is not None)
