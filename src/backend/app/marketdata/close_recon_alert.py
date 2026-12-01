"""从对账运行记录与交易日历派生管理看板告警。"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import Connection, select

from app.auth.service import BEIJING
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs

#: 收盘对账 pipeline_runs.step；close_recon 从这里引用（本模块被 ingest_status 引入，须保持轻依赖）
STEP = "daily_bars.close_recon"
_LABELS = {"17:40": "收盘对账", "19:00": "收盘复检"}


def _warning(message: str) -> list[dict[str, str]]:
    return [{"level": "warning", "key": STEP, "message": message}]


def close_recon_alerts(conn: Connection, now: dt.datetime) -> list[dict[str, str]]:
    local = now.astimezone(BEIJING)
    today, clock = local.date(), local.time()
    runs = pipeline_runs.c
    slot = runs.stats["slot"].astext
    rows = list(
        conn.execute(
            select(runs.run_date, slot.label("slot"), runs.stats)
            .where(
                runs.kind == "daily_batch",
                runs.step == STEP,
                runs.run_date.between(today - dt.timedelta(days=3), today),
                slot.in_(_LABELS),
            )
            .order_by(runs.run_date.desc(), slot.desc())
        )
    )
    today_slots = {row.slot for row in rows if row.run_date == today}
    missed = None
    if clock >= dt.time(19, 5) and "19:00" not in today_slots:
        missed = "19:00"
    elif clock >= dt.time(17, 45) and "17:40" not in today_slots:
        missed = "17:40"
    if missed and conn.scalar(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == today)
    ):
        return _warning(f"{today} {missed} {_LABELS[missed]}漏检：后台未按时运行")

    if not rows:
        return []
    day, latest_slot, _ = rows[0]
    stats = [row.stats for row in rows if row.run_date == day and row.slot == latest_slot]
    expected = sum(item["expected"] for item in stats)
    present = sum(item["present"] for item in stats)
    missing = sum(len(item["missing"]) for item in stats)
    first_missing = sum(len(item["first_missing"] or []) for item in stats)
    suspended = sum(len(item["suspended"]) for item in stats)
    unavailable = sum(item["unavailable"] == "licence_unavailable" for item in stats)
    calendar_unknown = any(item["unavailable"] == "calendar_unknown" for item in stats)
    if not (missing or first_missing or suspended or unavailable or calendar_unknown):
        return []

    message = f"{day} {latest_slot} {_LABELS[latest_slot]}：应覆盖 {expected}，已有 {present}"
    if missing:
        codes = sorted({code for item in stats for code in item["missing"]})
        listed = "、".join(codes[:10])
        if len(codes) > 10:
            listed += f"等 {len(codes)} 只"
        if latest_slot == "17:40":
            message += f"，缺 {missing}（{listed}）"
        else:
            filled = sum(len(item["filled"]) for item in stats)
            message += f"，仍缺 {missing}（{listed}）；17:40 缺 {first_missing}，已补齐 {filled}"
    elif first_missing:
        message += f"，已补齐（17:40 缺 {first_missing}）"
    if suspended:
        message += f"；停牌 {suspended}"
    if unavailable:
        message += f"；证书不可用 {unavailable} 人"
    if calendar_unknown:
        message += "；日历未知"
    return _warning(message)
