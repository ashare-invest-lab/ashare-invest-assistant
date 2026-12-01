"""Read-only per-event comparison of observed HFQ factors with ex-rights snapshots."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import asdict
from datetime import date, datetime
from uuid import UUID

from app.db.engine import engine_for
from app.marketdata.adjusted_history import compare_event


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="adj-factors-reconcile")
    parser.add_argument("--code", required=True)
    parser.add_argument("--licence-id", type=UUID, required=True)
    parser.add_argument("--ex-date", type=date.fromisoformat, required=True)
    parser.add_argument("--as-of", type=datetime.fromisoformat, required=True)
    args = parser.parse_args(argv)
    if args.as_of.utcoffset() is None:
        parser.error("--as-of requires a UTC offset")
    with engine_for(os.environ["DATABASE_URL"]).connect() as conn:
        conn = conn.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        rows = compare_event(conn, args.code, args.licence_id, args.ex_date, args.as_of)
    print(json.dumps({"comparisons": [asdict(row) for row in rows]}, default=str))
    if not any(row.source == "tdx_gbbq" for row in rows):
        return 2
    return 0 if all(row.matches for row in rows) else 1
