"""从对账运行记录与交易日历派生管理看板告警。"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Connection, String, cast, func, or_, select

from app.auth.service import BEIJING
from app.db.tables.licences import user_data_licence_holds as holds
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users as user_table
from app.marketdata.daily_finality import effective_daily_bars

#: 收盘对账 pipeline_runs.step；close_recon 从这里引用（本模块被 ingest_status 引入，须保持轻依赖）
STEP = "daily_bars.close_recon"
_LABELS = {"17:40": "收盘对账", "19:00": "收盘复检"}


def _warning(message: str) -> list[dict[str, str]]:
    return [{"level": "warning", "key": STEP, "message": message}]


def _late_closes(conn: Connection, ids: list[UUID], day: dt.date, now: dt.datetime) -> int:
    """Count only original user/code gaps. A replaced licence has a new ID and creation time."""
    if not ids:
        return 0
    daily_bars = effective_daily_bars(conn, now)
    r, u, v, h, b = pipeline_runs.c, user_table.c, licences.c, holds.c, daily_bars.c
    gaps = select(
        r.stats["user_id"].astext.label("owner"),
        func.jsonb_array_elements_text(r.stats["missing"]).label("code"),
        r.started_at, r.finished_at,
    ).where(
        r.id.in_(ids), r.status == "partial", r.error.is_(None),
        r.started_at <= r.finished_at,
        r.finished_at >= dt.datetime.combine(day, dt.time(19), BEIJING),
        func.jsonb_typeof(r.stats["missing"]) == "array",
    ).subquery()
    # Match daily_snapshot.active_licence_id and the late-closes formal price checks.
    received = (
        select(u.id, b.code)
        .select_from(
            gaps.join(user_table, gaps.c.owner == cast(u.id, String))
            .join(licences, v.user_id == u.id)
            .outerjoin(holds, h.user_id == u.id)
            .join(daily_bars, (b.code == gaps.c.code) & (b.source_licence_id == v.id))
        )
        .where(
            u.status == "approved", u.deleted_at.is_(None),
            v.created_at <= gaps.c.started_at, v.status == "active", v.deleted_at.is_(None),
            h.user_id.is_(None), or_(v.paused_until.is_(None), v.paused_until <= now),
            or_(v.expires_on.is_(None), v.expires_on >= now.astimezone(BEIJING).date()),
            b.trade_date == day, b.adj_type == "none", b.source == "mairui",
            b.fetched_at > gaps.c.finished_at, b.fetched_at <= now,
            b.is_suspended.is_(False), b.low > 0, b.low <= b.open, b.low <= b.close,
            b.high >= b.open, b.high >= b.close, b.high < Decimal("Infinity"),
        )
        .distinct().subquery()
    )
    return int(conn.execute(select(func.count()).select_from(received)).scalar_one())


def close_recon_alerts(conn: Connection, now: dt.datetime) -> list[dict[str, str]]:
    local = now.astimezone(BEIJING)
    today, clock = local.date(), local.time()
    runs = pipeline_runs.c
    slot = runs.stats["slot"].astext
    rows = list(
        conn.execute(
            select(
                runs.run_date, slot.label("slot"), runs.stats, runs.id,
                (runs.finished_at < now).label("elapsed"),
            )
            .where(
                runs.kind == "daily_batch",
                runs.step == STEP,
                runs.run_date.between(today - dt.timedelta(days=3), today),
                slot.in_(_LABELS),
                runs.finished_at <= now,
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
    day, latest_slot = rows[0].run_date, rows[0].slot
    latest = [row for row in rows if row.run_date == day and row.slot == latest_slot]
    stats = [row.stats for row in latest]
    users = {item["user_id"] for item in stats}
    missing = sum(len(item["missing"]) for item in stats)
    first_missing = sum(len(item["first_missing"] or []) for item in stats)
    incomplete = 0
    if latest_slot == "19:00":
        missing_rechecks = {
            row.stats["user_id"]: len(row.stats["missing"])
            for row in rows
            if row.run_date == day
            and row.slot == "17:40"
            and row.stats["missing"]
            and row.stats["user_id"] not in users
        }
        first_missing += sum(missing_rechecks.values())
        skipped_users = {
            item["user_id"] for item in stats if item["unavailable"] and item["first_missing"]
        }
        incomplete = len(missing_rechecks) + len(skipped_users)
        users.update(missing_rechecks)

    excluded = sum(
        len(item["suspended"])
        + len(item.get("bj_gate", []))
        + (item["unavailable"] in {"licence_unavailable", "calendar_unknown"})
        for item in stats
    )
    if not (missing or first_missing or excluded):
        return []

    message = f"{day} {latest_slot} {_LABELS[latest_slot]}（{len(users)} 人）："
    if missing and latest_slot == "17:40":
        message += f"缺 {missing}"
    elif missing or incomplete:
        filled = sum(len(item["filled"]) for item in stats)
        comparison = f"17:40 缺 {first_missing}，已补齐 {filled}"
        if missing:
            ids = [
                row.id for row in latest
                if row.elapsed and row.stats["missing"] and not row.stats["unavailable"]
            ]
            late = _late_closes(conn, ids, day, now)
            if late:
                message += (
                    f"复检时缺 {missing}，其中 {late} 项复检后已取得正式收盘价；"
                    f"17:40 缺 {first_missing}，复检时已补齐 {filled}"
                )
            else:
                message += f"仍缺 {missing}；{comparison}"
            if incomplete:
                message += f"；复检未完成 {incomplete} 人"
        else:
            message += f"复检未完成 {incomplete} 人（{comparison}）"
    elif first_missing:
        message += f"已补齐（17:40 缺 {first_missing}）"
    else:
        message += "无缺口"
    if excluded:
        message += f"，单列 {excluded} 项"
    return _warning(message)
