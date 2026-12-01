"""Dry-run or fetch a single Shanghai/Shenzhen symbol through controlled egress."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import uuid

from pydantic import ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError

from app.config import ConfigError, Settings
from app.db.engine import engine_for
from app.db.tables.licences import user_data_licences
from app.ingest import daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_lists import DailyHaltError
from app.ingest.minute_bars_audit import MinuteRequest, minute_request
from app.ingest.minute_bars_today import (
    LIVE_CALL_BUDGETS,
    TodayEgress,
    TodayResult,
    backfill_today,
    check_today_date,
    today_path,
)


def _select_licence(engine: Engine, licence_id: uuid.UUID | None) -> tuple[uuid.UUID, uuid.UUID]:
    licences = user_data_licences.c
    stmt = select(licences.id, licences.user_id).where(
        licences.status == "active", licences.deleted_at.is_(None)
    )
    if licence_id is not None:
        stmt = stmt.where(licences.id == licence_id)
    with engine.connect() as conn:
        rows = conn.execute(stmt.limit(2)).all()
    if not rows:
        if licence_id is not None:
            raise DailyHaltError("指定的 --licence-id 不是有效的 active 许可")
        raise DailyHaltError("本机库没有 active 许可")
    if len(rows) > 1:
        raise DailyHaltError("本机库有多份 active 许可，请指定 --licence-id")
    return rows[0].id, rows[0].user_id


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _apply_today(
    code: str, day: dt.date, *, max_calls: int, licence_id: uuid.UUID | None, audit: MinuteRequest
) -> TodayResult:
    today_path(code)
    check_today_date(day, _utc_now())
    if daily_lists.STOP.exists() or daily_lists.HALT.exists():
        raise egress.EgressDenied("halt_present")
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise DailyHaltError("DATABASE_URL 未设置")
    engine = engine_for(url, profile="ingest")
    chosen_id, user_id = _select_licence(engine, licence_id)
    core = IngestCore(cfg=Settings().business.ingest.licences, engine=engine)
    with egress.single_egress(engine) as lease:
        if lease is None:
            raise egress.EgressDenied("single_egress_not_held")
        live = TodayEgress(
            engine=engine, core=core, lease=lease, user_id=user_id, licence_id=chosen_id,
            clock=_utc_now,
        )
        return backfill_today(code, day, dry_run=False, live=live, max_calls=max_calls, audit=audit)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="minute-bars-backfill", description="沪深当日 1 分钟线（默认 dry-run）",
        allow_abbrev=False,
        epilog="实取证据目录由 AIA_MINUTE_AUDIT_DIR 指定，须由当前用户独占（0700）。",
    )
    parser.add_argument("--code", required=True, metavar="######.SH|######.SZ")
    parser.add_argument("--date", required=True, type=dt.date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--apply", action="store_true", help="实取一只标的的当日分钟线并写库")
    parser.add_argument(
        "--max-calls", type=int, choices=LIVE_CALL_BUDGETS, metavar="N",
        help="实取必填，范围 1–5。每次命令最多发出 1 次请求",
    )
    parser.add_argument("--licence-id", type=uuid.UUID, metavar="UUID", help="指定本机 active 许可")
    args = parser.parse_args(argv)
    try:
        if args.apply:
            if args.max_calls is None:
                parser.error("--apply 必须带 --max-calls N（1–5）")
            with minute_request(args.code) as audit:
                result = _apply_today(
                    args.code, args.date, max_calls=args.max_calls,
                    licence_id=args.licence_id, audit=audit,
                )
        else:
            result = backfill_today(args.code, args.date)
    except (ConfigError, SQLAlchemyError, ValidationError) as exc:
        parser.error(f"minute-bars today setup failed: {type(exc).__name__}")
    except (ValueError, DailyHaltError, egress.EgressDenied) as exc:
        parser.error(str(exc))
    mode = "apply" if args.apply else "dry-run"
    print(
        f"{mode} code={args.code} date={args.date} "
        f"accepted={len(result.bars)} rejected={result.rejected} written={result.written}"
    )
    return 0
