"""daily-bars-backfill：默认只读演练；--apply 将回填任务入队。"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import uuid
from pathlib import Path
from typing import cast
from zoneinfo import ZoneInfo

import redis
from sqlalchemy import select
from sqlalchemy.engine import Connection

from app.common.errors import AppError
from app.config import Settings
from app.db.tables.market import trading_calendar
from app.db.tables.users import users
from app.ingest.daily_bars import SH_SZ_CODE, listed_sh_sz_history_codes
from app.ingest.daily_bars_plan import (
    BACKFILL_LATEST_START,
    backfill_start_blocked,
    ready_for_window,
)
from app.marketdata.daily_bars import (
    DAILY_BARS_FETCH,
    UPSERT_BATCH_ROWS,
    _approved_owners,
    backfill_window_days,
    daily_universe,
)
from app.marketdata.daily_bars_outbox import CallCap, parse_call_cap
from app.marketdata.daily_snapshot import active_licence_id
from app.reports.service import covered
from app.workers import jobs as jobs_mod

BEIJING = ZoneInfo("Asia/Shanghai")
_FINAL_CUTOFF = dt.time(17, 45)
_APPLY_LOCK_START = dt.time(17, 0)
_APPLY_LOCK_END = dt.time(17, 45)


def _is_open(conn: Connection, day: dt.date) -> bool | None:
    try:
        return bool(covered(conn, day))
    except AppError as exc:
        details = exc.details or {}
        if details.get("issue") == "CALENDAR_NOT_COVERED":
            return None
        raise


def _previous_open(conn: Connection, today: dt.date) -> dt.date | None:
    return conn.execute(
        select(trading_calendar.c.date)
        .where(trading_calendar.c.date < today, trading_calendar.c.is_open.is_(True))
        .order_by(trading_calendar.c.date.desc())
        .limit(1)
    ).scalar_one_or_none()


def _default_trade_date(conn: Connection, bj: dt.datetime) -> dt.date | None:
    today = bj.date()
    cutoff = dt.datetime.combine(today, _FINAL_CUTOFF, bj.tzinfo)
    if _is_open(conn, today) and bj >= cutoff:
        return today
    return _previous_open(conn, today)


def _universe_size(conn: Connection, trade_date: dt.date, codes: list[str] | None = None) -> int:
    owners = list(
        conn.execute(select(users.c.id).where(users.c.status == "approved")).scalars().all()
    )
    universe: set[str] = set()
    for owner in owners:
        universe.update(daily_universe(conn, owner, trade_date))
    return len(universe if codes is None else universe.intersection(codes))


def _capped_list_counts(
    conn: Connection, trade_date: dt.date, codes: list[str], now: dt.datetime
) -> tuple[int, int]:
    selected = set(codes).intersection(listed_sh_sz_history_codes(conn, trade_date))
    if not selected:
        return 0, 0
    unready: set[str] = set()
    for owner in _approved_owners(conn):
        licence = active_licence_id(conn, owner, now)
        if licence is not None:
            unready.update(
                code for code in selected
                if not ready_for_window(conn, code, licence, [trade_date], now=now, user_id=owner)
            )
    return len(selected), len(unready)


def main(
    argv: list[str] | None = None,
    *,
    now: dt.datetime | None = None,
    redis_client: object | None = None,
    settings: Settings | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="daily-bars-backfill",
        description="Plan a daily-bar backfill by years or date range; dry-run by default.",
    )
    parser.add_argument("--years", type=int)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--codes")
    parser.add_argument("--codes-file", type=Path, help="UTF-8 file, one SH/SZ code per line")
    parser.add_argument("--max-calls", type=int, help="total HTTP call cap for a one-day list")
    parser.add_argument("--tag", help="batch identifier for a capped one-day backfill")
    parser.add_argument(
        "--universe",
        choices=["listed-sh-sz"],
        help="range backfill for SH/SZ listed stocks, once per approved owner with a valid grant",
    )
    parser.add_argument("--trade-date", dest="trade_date", default=None)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="enqueue daily_bars_fetch tasks; default is dry-run",
    )
    args = parser.parse_args(argv)
    ranged = args.start is not None or args.end is not None
    universe = "listed_sh_sz" if args.universe == "listed-sh-sz" else None
    if args.codes is not None and args.codes_file is not None:
        print("refused: --codes-file cannot combine with --codes")
        return 1
    if universe is not None:
        if args.codes is not None:
            print("refused: --universe cannot combine with --codes")
            return 1
        if args.codes_file is not None and args.max_calls is None:
            print("refused: --universe with --codes-file requires --max-calls on one day")
            return 1
        if not (args.start and args.end) or args.years is not None or args.trade_date is not None:
            print("refused: --universe requires --start/--end without --years/--trade-date")
            return 1
    if ranged and (args.years is not None or args.trade_date is not None):
        print("refused: --start/--end cannot combine with --years/--trade-date")
        return 1
    if args.years is None and args.start is None:
        parser.error("the following arguments are required: --years")
    if args.years is not None and args.years <= 0:
        print("years must be a positive integer")
        return 1
    codes = None
    if args.codes_file is not None:
        try:
            lines = args.codes_file.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            print("refused: cannot read --codes-file as UTF-8")
            return 1
        codes = sorted({code for line in lines if (code := line.partition("#")[0].strip())})
    elif args.codes is not None:
        codes = sorted(set(args.codes.split(",")))
    if codes is not None:
        if any(code.endswith(".BJ") for code in codes):
            print("refused: --codes BJ not supported")
            return 1
        if not codes or not all(SH_SZ_CODE.fullmatch(code) for code in codes):
            print("refused: --codes invalid")
            return 1
    call_cap: CallCap | None = None
    if args.tag is not None and args.max_calls is None:
        print("refused: --tag requires --max-calls")
        return 1
    if args.max_calls is not None:
        if args.max_calls < 1 or codes is None or not args.start or args.start != args.end:
            print("refused: --max-calls requires a positive limit, explicit codes and one date")
            return 1
        tag = args.tag if args.tag is not None else str(uuid.uuid4())
        try:
            call_cap = parse_call_cap({"tag": tag, "max_calls": args.max_calls})
        except ValueError:
            print("refused: invalid --tag (use a UUID or 1–32 uppercase letters, digits, _ or -)")
            return 1

    cfg = settings if settings is not None else Settings()
    stamp = now if now is not None else dt.datetime.now(dt.UTC)
    if stamp.tzinfo is None:
        print("now must be timezone-aware")
        return 1
    bj = stamp.astimezone(BEIJING)
    if args.apply and backfill_start_blocked(stamp):
        print(f"refused: 北京时间最晚启动守卫 {BACKFILL_LATEST_START.strftime("%H:%M")}")
        return 1

    if ranged:
        try:
            start = dt.date.fromisoformat(args.start)
            end = dt.date.fromisoformat(args.end or "")
            if start.isoformat() != args.start or end.isoformat() != args.end:
                raise ValueError
            if not start <= end <= bj.date():
                raise ValueError
        except ValueError:
            print("refused: --start/--end must be past open trading days")
            return 1
        if end == bj.date() and bj.time() < _FINAL_CUTOFF:
            print("refused: explicit trade-date is today before 17:45 Beijing")
            return 1

    engine = jobs_mod._engine(cfg)
    with engine.connect() as conn:
        chosen: dt.date | None
        if ranged:
            days = []
            for offset in range((end - start).days + 1):
                day = start + dt.timedelta(days=offset)
                opened = _is_open(conn, day)
                if opened is None:
                    print("calendar_not_covered")
                    return 1
                if opened:
                    days.append(day)
            if not days:
                print("calendar_not_covered")
                return 1
            chosen = days[-1]
        elif args.trade_date:
            try:
                chosen = dt.date.fromisoformat(args.trade_date)
            except ValueError:
                print("refused: --trade-date must be a past open trading day")
                return 1
            # 契约 §8.3：显式今天而当前「早于」17:45 时拒绝；17:45:00 起放行。
            cutoff = dt.datetime.combine(bj.date(), _FINAL_CUTOFF, bj.tzinfo)
            if chosen > bj.date() or not _is_open(conn, chosen):
                print("refused: --trade-date must be a past open trading day")
                return 1
            if chosen == bj.date() and bj < cutoff:
                print("refused: explicit trade-date is today before 17:45 Beijing")
                return 1
        else:
            chosen = _default_trade_date(conn, bj)
            if chosen is None:
                print("calendar_not_covered")
                return 1
        day = chosen

        if args.apply and _is_open(conn, bj.date()):
            lock_start = dt.datetime.combine(bj.date(), _APPLY_LOCK_START, bj.tzinfo)
            lock_end = dt.datetime.combine(bj.date(), _APPLY_LOCK_END, bj.tzinfo)
            if lock_start <= bj < lock_end:
                print("refused: open-day 17:00-17:45 Beijing lock window")
                return 1

        window = 1 if ranged else backfill_window_days(conn, day, args.years)
        if window is None:
            print("calendar_not_covered")
            return 1
        if call_cap is not None and codes is not None:
            count, estimated_calls = _capped_list_counts(conn, day, codes, stamp)
            outside = len(codes) - count
            print(f"outside_listed_pool={outside}")
            if universe is not None and outside:
                print("refused: --codes-file contains codes outside the eligible SH/SZ listed pool")
                return 1
        elif universe is not None:
            listed_counts = [len(listed_sh_sz_history_codes(conn, date)) for date in days]
            count = listed_counts[-1]
            estimated_calls = sum(listed_counts)
        else:
            count = _universe_size(conn, day, codes)
            estimated_calls = count * len(days) if ranged else count
        if universe is not None:
            approved_owners = len(_approved_owners(conn))

    if ranged:
        print(f"start={start}")
        print(f"end={end}")
        print(f"open_days={len(days)}")
        print(f"securities={count}")
        print(f"estimated_calls={estimated_calls}")
        if universe is not None:
            print(f"approved_owners={approved_owners}")
    else:
        days = [day]
        rows = count * window
        statements = math.ceil(rows / UPSERT_BATCH_ROWS) if rows else 0
        print(f"trade_date={day.isoformat()}")
        print(f"window_trading_days={window}")
        print(f"securities={count}")
        print(f"estimated_rows={rows}")
        print(f"estimated_statements={statements}")
        print(f"estimated_calls={count}")
    if call_cap is not None:
        print(f"max_calls={call_cap['max_calls']}")
        print(f"capped_calls={min(estimated_calls, call_cap['max_calls'])}")
        print(f"call_cap_tag={call_cap['tag']}")
    if not args.apply:
        print("dry-run")
        return 0

    client = jobs_mod._redis(cfg) if redis_client is None else cast(redis.Redis, redis_client)
    try:
        for day in days:
            payload: dict[str, object] = {
                "trade_date": day.isoformat(),
                "window_trading_days": window,
                "batch_kind": "backfill",
            }
            if codes is not None:
                payload["codes"] = codes
            if universe is not None:
                payload["universe"] = universe
            if call_cap is not None:
                payload["call_cap"] = call_cap
            jobs_mod._push(client, DAILY_BARS_FETCH, payload)
    finally:
        if redis_client is None:
            client.close()
    print(f"enqueued daily_bars_fetch x{len(days)}" if ranged else "enqueued daily_bars_fetch")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
