"""列出硬闩，或通过维护函数清闩、解冻和重挂。"""

from __future__ import annotations

import argparse
import uuid
from pathlib import Path

from sqlalchemy import ColumnElement, Engine, select, text
from sqlalchemy.exc import DBAPIError

from app.cli.delete_user_data import _maint_url
from app.db.engine import engine_for
from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as bars
from app.ingest.daily_bars_consumer import HALTED as _HARD_HALT
from app.ingest.daily_bars_consumer import halt_file, routine
from app.ingest.daily_lists import STOP
from app.ingest.egress import single_egress

_ITEMS = select(
    outbox.c.id,
    outbox.c.user_id,
    outbox.c.error_code,
    outbox.c.finished_at,
    outbox.c.trade_date,
    outbox.c.batch_kind,
    outbox.c.window_trading_days,
    outbox.c.created_at,
    outbox.c.idempotency_key,
    outbox.c.batch_seq,
    pipeline_runs.c.stats,
    _HARD_HALT.label("hard_halt"),
).join(pipeline_runs)


def main(
    argv: list[str], *, engine: Engine | None = None, stop: Path = STOP, halt: Path = bars.HALT
) -> int:
    parser = argparse.ArgumentParser(prog="daily-bars-halt-clear")
    parser.add_argument("--approval")
    parser.add_argument("--id", type=uuid.UUID, action="append", default=[])
    parser.add_argument("--scope", choices=("listed", "routine"), default="listed")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", action="store_true", help="清除一个获批行并冻结旧批次")
    action.add_argument("--unfreeze", action="store_true", help="恢复一个已冻结的批次")
    action.add_argument("--relatch", action="store_true", help="对一个终态批次重挂库闩")
    parser.add_argument("--reason", choices=("http_429", "mairui_103", "manual_stop"))
    parser.add_argument("--expect-frozen", type=int, help="--apply 所需的预期冻结行数")
    args = parser.parse_args(argv)
    if not args.approval or not args.approval.strip():
        return 4
    is_routine = args.scope == "routine"
    gate = halt_file(halt, is_routine)
    ids = set(args.id)
    if not args.relatch and stop.exists():
        return 2
    if not args.relatch and gate.exists():
        return 3
    if args.relatch and (len(args.id) != 1 or args.reason is None):
        print("--relatch 须恰好指定一次 --id 并提供 --reason")
        return 6
    if not args.relatch and args.reason is not None:
        print("--reason 仅用于 --relatch")
        return 6
    if (args.apply or args.unfreeze) and len(args.id) != 1:
        flag = "--apply" if args.apply else "--unfreeze"
        print(f"{flag} 须恰好指定一次 --id")
        return 6
    if args.apply and (args.expect_frozen is None or not 0 <= args.expect_frozen <= 2**31 - 1):
        print("--apply 须通过 --expect-frozen 指定非负的 PostgreSQL integer 行数")
        return 6
    if engine is None:
        url = _maint_url()
        if not url:
            parser.error("需要 aia_maint 数据库连接")
        engine = engine_for(url)
        with engine.connect() as conn:
            if conn.exec_driver_sql("SELECT current_user").scalar_one() != "aia_maint":
                parser.error("需要 aia_maint 角色")
    target = args.id[0] if args.apply or args.unfreeze else None
    predicate: ColumnElement[bool] = _HARD_HALT
    if args.apply:
        predicate = _HARD_HALT | (outbox.c.id == target)
    elif args.unfreeze:
        predicate = outbox.c.id == target
    try:
        if args.relatch:
            with engine.begin() as conn:
                result = conn.execute(
                    text("SELECT ops.daily_bars_halt_relatch(:approval, :id, :reason)"),
                    {"approval": args.approval, "id": args.id[0], "reason": args.reason},
                ).scalar_one()
            print(result)
            return 0
        with single_egress(engine) as lease, engine.begin() as conn:
            if lease is None:
                return 6
            if target is None:
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            rows = conn.execute(
                _ITEMS.where(outbox.c.kind == bars.KIND, predicate).order_by(outbox.c.id)
            ).mappings()
            selected = set()
            wrong_scope = False
            for row in rows:
                if routine(conn, row) != is_routine:
                    wrong_scope = True
                    continue
                if row["hard_halt"]:
                    print(row["id"], row["user_id"], row["error_code"], row["finished_at"])
                if not ids or row["id"] in ids:
                    selected.add(row["id"])
            if stop.exists():
                return 2
            if gate.exists():
                return 3
            if args.unfreeze:
                if wrong_scope:
                    return 6
                conn.execute(
                    text("SELECT ops.daily_bars_halt_clear_unfreeze(:approval, :id)"),
                    {"approval": args.approval, "id": target},
                )
                return 0
            if not selected and not conn.scalar(
                select(outbox.c.id).where(outbox.c.id.in_(ids)).limit(1)
            ):
                return 5
            if ids and selected != ids:
                return 6
            if target is not None:
                conn.execute(
                    text("SELECT ops.daily_bars_halt_clear(:approval, :id, :expected_frozen)"),
                    {
                        "approval": args.approval,
                        "id": target,
                        "expected_frozen": args.expect_frozen,
                    },
                )
            return 0
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        if state == "P0462":
            return 8
        if state == "P0461":
            return 7
        if state == "P0460":
            return 6
        raise
