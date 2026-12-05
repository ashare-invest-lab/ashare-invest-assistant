"""Read-only target-day exchange roster evidence."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os

from app.db.engine import engine_for
from app.master.listing_pools import listing_preview


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="master-listing-preview", description="按目标日核对在市名录"
    )
    parser.add_argument(
        "--trade-date", required=True, metavar="YYYY-MM-DD", type=dt.date.fromisoformat
    )
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL 未设置")
    with engine_for(url).connect() as conn:
        conn = conn.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        report = listing_preview(conn, args.trade_date)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0
