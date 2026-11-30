"""按批准的精确行范围人工清闩。无迁移故今晚不能对 live 跑 halt-clear。"""

from __future__ import annotations

import argparse
import datetime as dt
import uuid
from pathlib import Path

from sqlalchemy import Engine, insert, select, update

from app.cli.delete_user_data import _maint_url
from app.db.engine import engine_for
from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as bars
from app.ingest.daily_bars_consumer import ITEMS, halt_file, routine
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_lists import STOP
from app.ingest.egress import single_egress

STEP = "daily_bars.halt_clear"
HALT_CLEARED = "daily_bars_halt_cleared"

# Legacy halted rows and failed rows whose own run recorded a durable hard stop.
_HARD_HALT = (outbox.c.status == "halted") | (
    (outbox.c.status == "failed")
    & (outbox.c.error_code != HALT_CLEARED)
    & pipeline_runs.c.stats.contains({"recovery_hard_halt": True})
)


def main(
    argv: list[str], *, engine: Engine | None = None, stop: Path = STOP, halt: Path = bars.HALT
) -> int:
    parser = argparse.ArgumentParser(prog="daily-bars-halt-clear")
    parser.add_argument("--approval")
    parser.add_argument("--id", type=uuid.UUID, action="append", default=[])
    parser.add_argument("--scope", choices=("listed", "routine"), default="listed")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if not args.approval or not args.approval.strip():
        return 4
    is_routine = args.scope == "routine"
    gate = halt_file(halt, is_routine)
    ids = set(args.id)
    if stop.exists():
        return 2
    if gate.exists():
        return 3
    if engine is None:
        url = _maint_url()
        if not url:
            parser.error("需要 aia_maint 数据库连接")
        engine = engine_for(url)
        with engine.connect() as conn:
            if conn.exec_driver_sql("SELECT current_user").scalar_one() != "aia_maint":
                parser.error("需要 aia_maint 角色")
    with single_egress(engine) as lease, engine.begin() as conn:
        if lease is None:
            return 6
        audit = {"approval_id": args.approval, "scope": args.scope, "ids": sorted(map(str, ids))}
        if conn.scalar(
            select(pipeline_runs.c.id).where(
                pipeline_runs.c.step == STEP,
                pipeline_runs.c.status == "ok",
                pipeline_runs.c.stats.contains(audit),
                pipeline_runs.c.stats["ids"] == audit["ids"],
            )
        ):
            return 0
        rows = conn.execute(
            ITEMS.where(outbox.c.kind == bars.KIND, _HARD_HALT)
            .order_by(outbox.c.id)
            .with_for_update(of=outbox)
        ).mappings()
        selected = set()
        reasons = {}
        for row in rows:
            if routine(conn, row) == is_routine:
                print(row["id"], row["user_id"], row["error_code"], row["finished_at"])
                if not ids or row["id"] in ids:
                    selected.add(row["id"])
                    reasons[str(row["id"])] = row["error_code"]
        if stop.exists():
            return 2
        if gate.exists():
            return 3
        if not selected and not conn.scalar(
            select(outbox.c.id).where(outbox.c.id.in_(ids)).limit(1)
        ):
            return 5
        if ids and selected != ids:
            return 6
        if args.apply:
            if not ids:
                print("请用 --id 指定批准范围内的每个行 ID")
                return 6
            changed = conn.scalars(
                update(outbox)
                .where(outbox.c.id.in_(ids), outbox.c.pipeline_run_id == pipeline_runs.c.id,
                       _HARD_HALT)
                .returning(outbox.c.id)
                .values(status="failed", error_code=HALT_CLEARED)
            )
            if set(changed) != ids:
                conn.rollback()
                return 6
            now = dt.datetime.now(BEIJING)
            conn.execute(
                insert(pipeline_runs).values(
                    kind="daily_batch",
                    step=STEP,
                    run_date=now.date(),
                    status="ok",
                    finished_at=now,
                    stats={**audit, "halt_reasons": reasons},
                )
            )
        return 0
