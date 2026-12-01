"""Offline CLI entry point for the Shanghai/Shenzhen 1m today adapter."""

from __future__ import annotations

import argparse
import datetime as dt

from app.ingest.daily_lists import DailyHaltError
from app.ingest.minute_bars_today import backfill_today


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="minute-bars-backfill", description="沪深当日 1 分钟线演练（默认 dry-run）"
    )
    parser.add_argument("--code", required=True, metavar="######.SH|######.SZ")
    parser.add_argument("--date", required=True, type=dt.date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--apply", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        result = backfill_today(args.code, args.date, dry_run=not args.apply)
    except (ValueError, DailyHaltError) as exc:
        parser.error(str(exc))
    print(
        f"dry-run code={args.code} date={args.date} "
        f"accepted={len(result.bars)} rejected={result.rejected} written={result.written}"
    )
    return 0
