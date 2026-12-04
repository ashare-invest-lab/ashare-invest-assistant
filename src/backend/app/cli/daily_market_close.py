"""Display aggregate progress of an existing daily market close plan."""

from __future__ import annotations

import argparse
import datetime as dt
import json

from app.config import Settings
from app.ingest.daily_market_close import status
from app.workers.jobs import _engine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="查看已登记全市场日线进度及仍缺家数")
    parser.add_argument("--day", required=True, type=dt.date.fromisoformat)
    args = parser.parse_args(argv)
    with _engine(Settings()).connect() as conn:
        print(json.dumps(status(conn, args.day, dt.datetime.now(dt.UTC)), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
