"""Plan Pro 1m history requests or validate one full session through controlled egress."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import uuid
from decimal import Decimal

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.cli.minute_bars_backfill import _select_licence, _utc_now
from app.config import Settings
from app.db.engine import engine_for
from app.ingest import daily_lists, egress
from app.ingest import minute_bars_history as history
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_lists import DailyHaltError
from app.ingest.minute_bars_history import DEFAULT_ROW_CAP, HistoryItem, HistoryWindow
from app.ingest.minute_bars_today import TodayEgress
from app.ingest.tdx_local import UNIT_REJECT_RATIO, UNIT_TOLERANCE
from app.ingest.upstream import Signal


def validate_probe(result: history.HistoryResult, window: HistoryWindow) -> int | str:
    bars = result.response_bars or result.bars
    slots = history.expected_slots(window.et.astimezone(BEIJING).date())
    coverage = history.classify_truncation(window, (bar.ts for bar in bars))
    if window.slots != slots or len(bars) != len(slots) or coverage != "complete":
        return "分钟结束标签不全"
    # 与 G-BE-MIN-UNIT minute_units.share_factor 同规则，合入后改调。
    tolerance = Decimal(str(UNIT_TOLERANCE))
    checked, bad = 0, {1: 0, 100: 0}
    for bar in bars:
        volume, low, high, amount = (bar.ohlcva.get(k) for k in ("volume", "low", "high", "amount"))
        if volume is None or volume <= 0 or low is None or high is None or amount is None:
            continue
        checked += 1
        for factor in bad:
            average = amount / (volume * factor)
            bad[factor] += not low * (1 - tolerance) <= average <= high * (1 + tolerance)
    passing = [factor for factor, n in bad.items() if checked and n / checked <= UNIT_REJECT_RATIO]
    return passing[0] if len(passing) == 1 else "单位待核"


def _probe_item(plan: history.HistoryPlan) -> HistoryItem:
    first = plan.items[0]
    slots = history.expected_slots(first.st.date())
    missing = tuple(
        ts for item in plan.items if item.code == first.code
        for ts in item.window.missing if slots[0] <= ts <= slots[-1]
    )
    start = slots[0] - dt.timedelta(seconds=59)
    return HistoryItem(first.code, HistoryWindow(start, slots[-1], slots, missing, DEFAULT_ROW_CAP))


def _run_probe(engine: Engine, licence_id: uuid.UUID, user_id: uuid.UUID, item: HistoryItem) -> int:
    core = IngestCore(cfg=Settings().business.ingest.licences, engine=engine)
    with egress.single_egress(engine) as lease:
        if lease is None:
            raise egress.EgressDenied("single_egress_not_held")
        live = TodayEgress(engine=engine, core=core, lease=lease, user_id=user_id,
                           licence_id=licence_id, clock=_utc_now)
        result = history.backfill_history(item, dry_run=False, live=live, max_calls=1)
    unit = validate_probe(result, item.window)
    if isinstance(unit, str):
        return _failure(True, unit)
    print(f"probe=OK unit={'股' if unit == 1 else '手'}")
    return 0


def _failure(apply: bool, reason: str) -> int:
    print(f"probe=FAIL reason={reason} 不合格即停，不续发" if apply
          else f"dry-run=FAIL reason={reason}")
    return 2


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="minute-bars-history", description="沪深历史 1 分钟线（默认 dry-run）",
        allow_abbrev=False, exit_on_error=False,
    )
    parser.add_argument("--days", required=True, metavar="YYYY-MM-DD,...")
    parser.add_argument("--limit-codes", type=int, default=5)
    parser.add_argument("--max-window-days", type=int, default=5)
    parser.add_argument("--row-cap", type=int, default=DEFAULT_ROW_CAP)
    parser.add_argument("--licence-id", type=uuid.UUID)
    parser.add_argument("--probe-one", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--max-calls", type=int)
    try:
        args, extra = parser.parse_known_args(argv)
        days = tuple(sorted({dt.date.fromisoformat(day.strip()) for day in args.days.split(",")}))
    except (argparse.ArgumentError, ValueError):
        parser.error("参数格式无效，请查看 --help")
    if extra:
        parser.error("存在未识别的参数，请查看 --help")
    if args.apply and not args.probe_one:
        parser.error("批量真发待 1 只验证合格后另行放行")
    if args.apply and args.max_calls != 1:
        parser.error("--apply 必须带 --max-calls 1")
    if min(args.limit_codes, args.max_window_days, args.row_cap) < 1:
        parser.error("--limit-codes、--max-window-days、--row-cap 必须为正整数")
    try:
        if args.apply and (daily_lists.STOP.exists() or daily_lists.HALT.exists()):
            raise egress.EgressDenied("halt_present")
        if not (url := os.environ.get("DATABASE_URL")):
            return _failure(args.apply, "DATABASE_URL 未设置")
        engine = engine_for(url, profile="ingest")
        licence, user_id = _select_licence(engine, args.licence_id)
        now = _utc_now()
        with engine.connect() as conn:
            roster = history.current_history_codes(conn, user_id, now.astimezone(BEIJING).date())
            codes = tuple(sorted(roster)[:args.limit_codes])
            inputs = history.read_history_inputs(conn, codes, days, licence_id=licence, as_of=now)
        bounds = {"max_window_days": args.max_window_days, "row_cap": args.row_cap}
        plan = history.plan_history_backfill(inputs, codes, days, **bounds)
        if args.apply and not plan.items:
            return _failure(True, "没有可验证的缺口")
        if args.probe_one and plan.items:
            item = _probe_item(plan)
            if args.apply:
                return _run_probe(engine, licence, user_id, item)
            codes, days = (item.code,), (item.et.date(),)
            plan = history.HistoryPlan((item,))
        stats = history.estimate_requests(inputs, codes, days, max_window_days=args.max_window_days,
                                          row_cap_options=(args.row_cap,))
        for item in plan.items:
            print(f"{item.code} {item.st.isoformat()} {item.et.isoformat()} "
                  f"{item.expected_rows} {item.gap_count}")
        print(f"codes={len(codes)} days={len(days)} missing_rows={stats.missing_rows} "
              f"gap_count={stats.gap_count} requests={plan.request_count}")
        return 0
    except egress.EgressDenied as exc:
        return _failure(args.apply, exc.code)
    except (RuntimeError, SQLAlchemyError, ValueError, OSError, ArithmeticError) as exc:
        reason = str(exc).removeprefix("minute-bars history stopped: ") if isinstance(
            exc, DailyHaltError) else ""
        return _failure(args.apply, reason if reason in set(Signal) else "历史分钟线读取或处理失败")
