"""Build an owner-scoped daily snapshot from daily bars and open the analyze gate."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, RowMapping, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.common.errors import AppError, ErrorCode
from app.db.tables.licences import user_data_licence_holds as licence_holds
from app.db.tables.licences import user_data_licence_status as licence_status
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.reviews import data_snapshots
from app.features.horizon_adjust_identity import horizon_hash_v1
from app.features.horizon_adjust_publication import report_selection
from app.features.horizon_zero_events import identifier, stamp
from app.marketdata.daily_bars import TDX_LOCAL_SOURCE, daily_universe
from app.marketdata.daily_finality import BACKFILL_LATEST_START, effective_daily_bars, final_at
from app.marketdata.daily_finality import FINAL_AFTER as FINAL_AFTER
from app.marketdata.owned_financial_versions import latest_np_yoy_scalars
from app.marketdata.owned_readers import ReadScope
from app.marketdata.owned_valuation_scalars import PRICE_VALUATION_KEYS, latest_valuation_scalars
from app.replay.baseline import manifest_hash
from app.reports.service import covered

OWNED_VERSION = "owned-daily-v1"
ANALYZE_AS_OF = dt.time(17, 30)
BEIJING = ZoneInfo("Asia/Shanghai")
_CALENDAR_BASIS = "trading_calendar"
_STEP = "daily_bars.fetch"
_KIND = "daily_batch"
_READY_STATUSES = frozenset({"ok", "partial"})
_MISSING_PREFIX = "daily_bars_missing:"
_CONFLICT_PREFIX = "daily_bar_conflict:"


def _at(day: dt.date, clock: dt.time) -> dt.datetime:
    return dt.datetime.combine(day, clock, BEIJING)


def report_bar_cutoff(day: dt.date, generated_at: dt.datetime) -> dt.datetime:
    """A delayed report cannot extend the trading day's analysis window."""
    return min(generated_at, _at(day, ANALYZE_AS_OF))


def same_day_bar_cutoff(
    day: dt.date, generated_at: dt.datetime, *, post_close_bar_recovery: bool = False,
) -> dt.datetime:
    if post_close_bar_recovery and generated_at.astimezone(BEIJING).date() == day:
        return min(generated_at, _at(day, BACKFILL_LATEST_START))
    return report_bar_cutoff(day, generated_at)


def visible_final_bar_times(
    conn: Connection, owner: uuid.UUID, day: dt.date, codes: set[str], now: dt.datetime, *,
    post_close_bar_recovery: bool = False,
) -> dict[str, dt.datetime]:
    if not codes or (licence := active_licence_id(conn, owner, now)) is None:
        return {}
    cutoff = same_day_bar_cutoff(day, now, post_close_bar_recovery=post_close_bar_recovery)
    b = effective_daily_bars(conn, cutoff).c
    rows = conn.execute(select(b.code, b.fetched_at).where(
        b.code.in_(codes), b.trade_date == day, b.adj_type == "none", b.source == "mairui",
        b.source_licence_id == licence, b.fetched_at >= final_at(day),
        b.fetched_at <= cutoff,
        b.is_suspended.is_(False), b.close > 0,
    ))
    return dict(rows.all())


def _as_str(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _iso(value: dt.datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("fetched_at must be timezone-aware")
    return value.astimezone(BEIJING).isoformat()


def _stats_user(stats: object) -> str | None:
    if not isinstance(stats, dict):
        return None
    value = stats.get("user_id")
    if value is None or value == "":
        return None
    return str(value)


def _issue_code(issue: str) -> str | None:
    if issue.startswith(_MISSING_PREFIX):
        return issue[len(_MISSING_PREFIX) :]
    if issue.startswith(_CONFLICT_PREFIX):
        rest = issue[len(_CONFLICT_PREFIX) :]
        code, sep, _date = rest.rpartition(":")
        return code if sep else rest
    return None


def daily_bars_ready(
    conn: Connection, owner: uuid.UUID, trade_date: dt.date, *,
    now: dt.datetime | None = None, post_close_bar_recovery: bool = False,
) -> tuple[bool, tuple[str, ...]]:
    rows = conn.execute(
        select(pipeline_runs)
        .where(
            pipeline_runs.c.kind == _KIND,
            pipeline_runs.c.step == _STEP,
            pipeline_runs.c.run_date == trade_date,
        )
        .order_by(pipeline_runs.c.started_at.desc(), pipeline_runs.c.finished_at.desc())
    ).all()
    chosen = None
    for row in rows:
        # Exclude history batches before choosing the latest applicable routine run.
        if isinstance(row.stats, dict) and (
            row.stats.get("window_trading_days") is not None
            or row.stats.get("batch_kind") == "backfill"
            or "b1_retry" in row.stats or "codes_filter" in row.stats
        ):
            continue
        uid = _stats_user(row.stats)
        if uid is None or uid == str(owner):
            chosen = row
            break
    if chosen is None or chosen.status not in _READY_STATUSES:
        return False, ()
    universe = set(daily_universe(conn, owner, trade_date))
    raw = chosen.stats.get("issues") if isinstance(chosen.stats, dict) else None
    carried: list[str] = []
    for issue in raw or []:
        if not isinstance(issue, str):
            continue
        if not (issue.startswith(_MISSING_PREFIX) or issue.startswith(_CONFLICT_PREFIX)):
            continue
        code = _issue_code(issue)
        if code in universe:
            carried.append(issue)
    missing = {
        issue[len(_MISSING_PREFIX):] for issue in carried if issue.startswith(_MISSING_PREFIX)
    }
    if missing:
        repaired = visible_final_bar_times(
            conn, owner, trade_date, missing, now or dt.datetime.now(dt.UTC),
            post_close_bar_recovery=post_close_bar_recovery,
        )
        carried = [issue for issue in carried if issue not in {
            _MISSING_PREFIX + code for code in repaired
        }]
    return True, tuple(sorted(set(carried)))


def _col(row: object, name: str) -> object:
    mapping = getattr(row, "_mapping", None)
    if mapping is not None:
        return mapping[name]
    return getattr(row, name)


def _today_row(rows: list[object], day: dt.date) -> object | None:
    sourced = [row for row in rows if _col(row, "source") and _col(row, "trade_date") == day]
    return sourced[0] if sourced else None


def _include_historical(row: object, as_of: dt.datetime) -> bool:
    fetched = _col(row, "fetched_at")
    if not isinstance(fetched, dt.datetime) or fetched.tzinfo is None:
        return False
    return fetched <= as_of


def _is_placeholder(row: object) -> bool:
    return bool(_col(row, "is_suspended"))


def _has_ohlc(row: object) -> bool:
    return all(_col(row, name) is not None for name in ("open", "high", "low", "close"))


def _bar_item(row: object) -> dict[str, Any]:
    fetched = _col(row, "fetched_at")
    if not isinstance(fetched, dt.datetime):
        raise TypeError("fetched_at")
    first = getattr(row, "_mapping", {}).get("first_seen_at", fetched)
    trade_date = _col(row, "trade_date")
    if not isinstance(trade_date, dt.date):
        raise TypeError("trade_date")
    return {
        "trade_date": trade_date.isoformat(),
        "open": _as_str(_col(row, "open")),
        "high": _as_str(_col(row, "high")),
        "low": _as_str(_col(row, "low")),
        "close": _as_str(_col(row, "close")),
        "pre_close": _as_str(_col(row, "pre_close")),
        "volume": _as_str(_col(row, "volume")),
        "amount": _as_str(_col(row, "amount")),
        "first_seen_at": _iso(first),
        **({"final_fetched_at": _iso(fetched)} if first != fetched else {}),
        "is_final": fetched >= _at(trade_date, FINAL_AFTER),
    }


def _gap_item(row: object) -> dict[str, str]:
    trade_date = _col(row, "trade_date")
    if not isinstance(trade_date, dt.date):
        raise TypeError("trade_date")
    return {"trade_date": trade_date.isoformat(), "reason": "suspended"}


def _instrument(
    code: str,
    board: str,
    bars: list[dict[str, Any]],
    gaps: list[dict[str, str]],
    scalars: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "security_code": code,
        "board": board,
        "adjust": "none",
        "currency": "CNY",
        "price_unit": "CNY/share",
        "volume_unit": "share",
        "amount_unit": "CNY",
        "bars": bars,
        "gaps": gaps,
        "scalars": list(scalars or []),
    }


def _load_boards(conn: Connection, codes: list[str]) -> dict[str, str | None]:
    if not codes:
        return {}
    rows = conn.execute(
        select(securities.c.code, securities.c.board).where(securities.c.code.in_(codes))
    ).all()
    return {row.code: row.board for row in rows}


def _load_bars(
    conn: Connection, codes: list[str], trade_date: dt.date,
    cutoff: dt.datetime, day_cutoff: dt.datetime,
) -> dict[str, list[Any]]:
    daily_bars = effective_daily_bars(conn, cutoff, recovery=(trade_date, day_cutoff))
    grouped: dict[str, list[Any]] = {code: [] for code in codes}
    if not codes:
        return grouped
    rows = conn.execute(
        select(daily_bars)
        .where(
            daily_bars.c.code.in_(codes),
            daily_bars.c.adj_type == "none",
            daily_bars.c.trade_date <= trade_date,
            # daily-bars-tdx §4：通达信行不进 owned 快照 / analyze / 日报；NULL 与 mairui 照旧。
            or_(daily_bars.c.source.is_(None), daily_bars.c.source != TDX_LOCAL_SOURCE),
        )
        .order_by(daily_bars.c.code, daily_bars.c.trade_date)
    ).all()
    for row in rows:
        grouped.setdefault(row.code, []).append(row)
    return grouped


def _calendar_dates(conn: Connection, start: dt.date, end: dt.date) -> dict[dt.date, bool]:
    rows = conn.execute(
        select(trading_calendar.c.date, trading_calendar.c.is_open).where(
            trading_calendar.c.date >= start,
            trading_calendar.c.date <= end,
        )
    ).all()
    return {row.date: bool(row.is_open) for row in rows}


def _sessions(calendar: dict[dt.date, bool], start: dt.date, end: dt.date) -> list[str] | None:
    cursor = start
    open_days: list[str] = []
    while cursor <= end:
        if cursor not in calendar:
            return None
        if calendar[cursor]:
            open_days.append(cursor.isoformat())
        cursor += dt.timedelta(days=1)
    return open_days


def _snapshot_id(
    owner: uuid.UUID, trade_date: dt.date, digest: str, context: dict[str, Any] | None = None,
) -> uuid.UUID:
    key = f"{OWNED_VERSION}:{owner}:{trade_date.isoformat()}:{digest}"
    if context is not None:
        key += ":" + horizon_hash_v1(context)
    return uuid.uuid5(uuid.NAMESPACE_URL, key)


@dataclass(frozen=True)
class AdjustmentContext:
    licence_id: uuid.UUID | None
    cutoff: dt.datetime
    eligible_ids: frozenset[uuid.UUID]
    batch_receipt_id: uuid.UUID | None


def adjustment_context(
    row: RowMapping, owner: uuid.UUID, trade_date: dt.date,
) -> AdjustmentContext | None:
    items = row["items"]
    if (row["user_id"] != owner or items.get("schema_version") != OWNED_VERSION
            or items.get("trade_date") != trade_date.isoformat()
            or manifest_hash(items) != row["hash"]):
        raise ValueError("owned_adjustment_context_invalid")
    context = row["known_events"]
    if context is None:
        return None
    if (not isinstance(context, dict) or context.get("schema") != "s2.mairui.report.v1"
            or context.get("trade_date") != trade_date.isoformat()
            or row["id"] != _snapshot_id(owner, trade_date, row["hash"], context)):
        raise ValueError("owned_adjustment_context_invalid")
    licence = context["licence_id"]
    receipt = context["batch_receipt_id"]
    ids = context["eligible_version_ids"]
    cutoff = stamp(context["eval_cutoff"])
    if (not isinstance(ids, list) or (licence is None and ids)
            or cutoff > report_bar_cutoff(trade_date, row["created_at"])):
        raise ValueError("owned_adjustment_context_invalid")
    parsed = frozenset(identifier(value) for value in ids)
    if ids != sorted(map(str, parsed)):
        raise ValueError("owned_adjustment_context_invalid")
    return AdjustmentContext(
        identifier(licence) if licence is not None else None,
        cutoff,
        parsed,
        identifier(receipt) if receipt is not None else None,
    )


def active_licence_id(
    conn: Connection, owner: uuid.UUID, now: dt.datetime, *, include_paused: bool = False,
) -> uuid.UUID | None:
    """``owner``'s currently usable active licence (also used by owned daily reads)."""
    v = licence_status.c
    stmt = (
        select(v.id)
        .select_from(licence_status.outerjoin(licence_holds, licence_holds.c.user_id == v.user_id))
        .where(
            v.user_id == owner,
            v.deleted_at.is_(None),
            v.status == "active",
            licence_holds.c.user_id.is_(None),
            or_(v.expires_on.is_(None), v.expires_on >= now.astimezone(BEIJING).date()),
        )
    )
    if not include_paused:
        stmt = stmt.where(or_(v.paused_until.is_(None), v.paused_until <= now))
    return conn.execute(stmt).scalar_one_or_none()


def _mairui_unbound(row: object, active: uuid.UUID | None) -> bool:
    """T-B141: a mairui bar counts only when bound to the owner's current active licence.

    NULL ``source_licence_id``, another licence, or no active licence stay unbound.
    """
    if _col(row, "source") != "mairui":
        return False
    return active is None or _col(row, "source_licence_id") != active


@dataclass
class DailySource:
    id: uuid.UUID
    hash: str
    items: dict[str, Any]
    known_events: dict[str, Any] | None = None


def _position_inputs(
    conn: Connection,
    owner: uuid.UUID,
    account: uuid.UUID,
    raw: dict[str, Any],
    close: Decimal,
    day: dt.date,
    cutoff: dt.datetime,
) -> None:
    """Reconcile remaining FIFO quantities before using any entry prices."""
    from app.db.tables.accounts import broker_position_snapshots, holdings, import_batches, trades

    code = raw["security_code"]
    h = holdings.c
    qty = conn.scalar(
        select(h.quantity).where(
            h.account_id == account, h.security_code == code, h.quantity > 0, h.rebuilt_at <= cutoff
        )
    )
    if not qty:
        return
    snap = broker_position_snapshots.c
    assets = conn.scalar(
        select(snap.total_assets_ref)
        .outerjoin(import_batches, import_batches.c.id == snap.import_batch_id)
        .where(
            snap.account_id == account,
            snap.as_of <= cutoff,
            snap.created_at <= cutoff,
            or_(
                snap.import_batch_id.is_(None),
                (import_batches.c.status == "committed") & (import_batches.c.created_at <= cutoff),
            ),
        )
        .order_by(snap.as_of.desc(), snap.version_no.desc())
        .limit(1)
    )
    if assets and assets.is_finite() and assets >= qty * close > 0:
        raw["position_weight"] = {
            "value": str(qty * close / assets),
            "available_at": cutoff.isoformat(),
        }
    t = trades.c
    lots: list[dict[str, Any]] = []
    for trade in conn.execute(
        select(t.side, t.quantity, t.price, t.trade_date)
        .where(
            t.user_id == owner,
            t.account_id == account,
            t.security_code == code,
            t.trade_date <= day,
            t.created_at <= cutoff,
            or_(t.traded_at.is_(None), t.traded_at <= cutoff),
            t.voided_at.is_(None),
        )
        .order_by(t.trade_date, t.traded_at, t.created_at, t.id)
    ):
        left = trade.quantity
        if left <= 0 or trade.price <= 0:
            return
        if trade.side == "buy":
            lots.append(
                {
                    "date": str(trade.trade_date),
                    "price": str(trade.price),
                    "qty": left,
                    "available_at": cutoff.isoformat(),
                }
            )
        elif trade.side == "sell":
            while lots and left > 0:
                used = min(left, lots[0]["qty"])
                left -= used
                lots[0]["qty"] -= used
                if not lots[0]["qty"]:
                    lots.pop(0)
            if left:
                return
        else:
            return
    factors = {
        r["date"]
        for r in raw.get("report_adjustment", {}).get("factors", [])
        if r.get("value") is not None
    }
    if sum(lot["qty"] for lot in lots) == qty and all(lot["date"] in factors for lot in lots):
        raw["lots"] = [{**lot, "qty": str(lot["qty"])} for lot in lots]
        raw["entry"] = raw["lots"][0]


def _freeze_strategy_inputs(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID,
    instruments: list[dict[str, Any]],
    grouped: dict[str, list[Any]],
    day: dt.date,
    cutoff: dt.datetime,
) -> None:
    from app.aggregates.market_limits import VerifiedLimitDay, verified_limit_days
    from app.aggregates.service import select_account
    from app.db.tables.strategy import strategy_instances
    from app.reports.index_regime import read
    from app.strategy.runtime import SHADOW_BATCH

    account = select_account(conn, owner, None)
    inst = strategy_instances.c
    if not account or not conn.scalar(
        select(inst.id)
        .where(
            inst.account_id == account,
            inst.user_id == owner,
            inst.status == "active",
            inst.risk_settings_snapshot["shadow_batch"].astext == SHADOW_BATCH,
        )
        .limit(1)
    ):
        return
    bars = {
        r.code: r._mapping
        for i in instruments
        for r in grouped[i["security_code"]]
        if r.trade_date == day
        and r.source == "mairui"
        and r.source_licence_id == licence
        and final_at(day) <= r.fetched_at <= cutoff
    }
    stocks = {
        r.code: dict(r._mapping)
        for r in conn.execute(
            select(securities).where(
                securities.c.code.in_(bars),
                securities.c.master_source == "exchange",
                securities.c.master_as_of <= cutoff,
                securities.c.list_date_basis == "listing",
                securities.c.list_date <= day,
            )
        )
    }
    limits = verified_limit_days(conn, list(stocks.values()), bars, day, cutoff, licence=licence)
    regime = read(conn, licence, day, cutoff)
    cal = trading_calendar.c
    for raw in instruments:
        code = raw["security_code"]
        if code not in bars:
            continue
        values: dict[str, tuple[str, object]] = {}
        if regime.value:
            values["f.market_regime_idx"] = ("enum", regime.value.value)
        if code in stocks:
            start = stocks[code]["list_date"]
            calendar = dict(
                conn.execute(
                    select(cal.date, cal.is_open).where(
                        cal.date.between(start, day),
                        cal.source.in_(("mairui", "reference")),
                        cal.first_seen_at <= cutoff,
                        cal.fetched_at <= cutoff,
                    )
                ).all()
            )
            sessions = _sessions(calendar, start, day)
            if sessions and sessions[0] == str(start) and sessions[-1] == str(day):
                values["f.list_days"] = ("trading_days", len(sessions))
        bar = bars[code]
        prices = [bar[field] for field in ("open", "high", "low", "close")]
        if (
            bar["is_suspended"] is False
            and bar["volume"]
            and bar["volume"] > 0
            and all(v and v.is_finite() and v > 0 for v in prices)
        ):
            _position_inputs(conn, owner, account, raw, bar["close"], day, cutoff)
            proof = limits.get(code)
            if isinstance(proof, VerifiedLimitDay) and all(
                proof.lower <= v <= proof.upper for v in prices
            ):
                for key, limit in (("up", proof.upper), ("down", proof.lower)):
                    values[f"f.limit_{key}_price"] = ("CNY_per_share", str(limit))
                    values[f"f.limit_locked_{key}"] = ("bool", all(v == limit for v in prices))
        raw["shadow_scalars"] = [
            {
                "feature_key": k,
                "unit": u,
                "value": v,
                "date": str(day),
                "available_at": cutoff.isoformat(),
            }
            for k, (u, v) in values.items()
        ]


def prepare_owned_snapshot(
    conn: Connection, owner: uuid.UUID, trade_date: dt.date, *, now: dt.datetime | None = None,
    post_close_bar_recovery: bool = False,
) -> tuple[DailySource | None, tuple[str, ...]]:
    is_open = covered(conn, trade_date)
    if not is_open:
        return None, ()
    codes = daily_universe(conn, owner, trade_date)
    if not codes:
        return None, ()

    boards = _load_boards(conn, codes)
    as_of = _at(trade_date, ANALYZE_AS_OF)
    final_after = _at(trade_date, FINAL_AFTER)
    instruments: list[dict[str, Any]] = []
    omitted: list[dict[str, str]] = []
    unpriced_valuations: dict[str, list[dict[str, Any]]] = {}
    included_dates: list[dt.date] = []
    if now is None:
        now = dt.datetime.now(dt.UTC)
    active = active_licence_id(conn, owner, now)
    day_cutoff = same_day_bar_cutoff(
        trade_date, now, post_close_bar_recovery=post_close_bar_recovery,
    )
    # Financial point-in-time never widens with the bars: it stays at the report window.
    fin_cutoff = report_bar_cutoff(trade_date, now)
    grouped = _load_bars(conn, codes, trade_date, fin_cutoff, day_cutoff)
    selected, batch_id = report_selection(conn, owner, active, codes, trade_date, fin_cutoff)
    financial_scalars = latest_np_yoy_scalars(conn, owner, active, codes, as_of=fin_cutoff)
    valuations = latest_valuation_scalars(
        conn, owner, active, codes, trade_date=trade_date, as_of=fin_cutoff,
        price_cutoff=day_cutoff, checked_at=now, post_close_bar_recovery=post_close_bar_recovery,
        resolved_scope=ReadScope(owner, active, now), published_candidates=selected,
    )

    def bar_cutoff(row: object) -> dt.datetime:
        if (
            post_close_bar_recovery and _col(row, "trade_date") == trade_date
            and _col(row, "source") == "mairui" and active is not None
            and _col(row, "source_licence_id") == active
        ):
            return day_cutoff
        return as_of

    for code in codes:
        board = boards.get(code)
        if board is None or board == "":
            omitted.append({"security_code": code, "issue": f"security_board_missing:{code}"})
            continue
        rows = grouped.get(code, [])
        today = _today_row(rows, trade_date)
        # T-B141: mairui 行仅当 source_licence_id 等于当前 active 证书才计入；
        # 其它未绑定（NULL / 别的 licence / 无 active 证书）仍标 unbound。
        if today is not None and (
            _mairui_unbound(today, active) or any(
                _mairui_unbound(row, active) and _include_historical(row, as_of) for row in rows
            )
        ):
            omitted.append(
                {"security_code": code, "issue": f"owned_snapshot_licence_unbound:{code}"}
            )
            continue
        fetched = _col(today, "fetched_at") if today is not None else None
        if (
            isinstance(fetched, dt.datetime)
            and fetched.tzinfo is not None
            and fetched < final_after
        ):
            omitted.append({"security_code": code, "issue": f"daily_bars_not_final:{code}"})
            continue
        if today is None or (
            isinstance(fetched, dt.datetime)
            and fetched.tzinfo is not None
            and fetched > bar_cutoff(today)
        ):
            issue = "daily_bars_missing" if today is None else "daily_bars_after_asof"
            omitted.append({"security_code": code, "issue": f"{issue}:{code}"})
            # Keep these report facts outside the instrument list used by strategy evaluation.
            independent = [
                row for row in valuations.get(code, [])
                if row["feature_key"] not in PRICE_VALUATION_KEYS
            ]
            if independent:
                unpriced_valuations[code] = independent
            continue
        bars: list[dict[str, Any]] = []
        gaps: list[dict[str, str]] = []
        for row in rows:
            if not _col(row, "source") or not _include_historical(row, bar_cutoff(row)):
                continue
            if _is_placeholder(row):
                gaps.append(_gap_item(row))
                included_dates.append(row.trade_date)
            elif _has_ohlc(row):
                bars.append(_bar_item(row))
                included_dates.append(row.trade_date)
        instruments.append(
            _instrument(
                code, str(board), bars, gaps,
                [*financial_scalars.get(code, []), *valuations.get(code, [])],
            )
        )

    omitted.sort(key=lambda row: row["security_code"])
    issues = tuple(sorted({row["issue"] for row in omitted}))
    if included_dates:
        start = min(included_dates)
        calendar = _calendar_dates(conn, start, trade_date)
        sessions = _sessions(calendar, start, trade_date)
        if sessions is None:
            return None, ("calendar_not_covered",)
    else:
        sessions = []

    if active and sessions:
        from app.reports.adjustments import freeze
        licensed = [
            i for i in instruments
            if i["bars"] and all(
                r.source == "mairui" and r.source_licence_id == active
                and r.fetched_at <= fin_cutoff
                for r in grouped[i["security_code"]] if _include_historical(r, bar_cutoff(r))
            )
        ]
        freeze(conn, owner, active, licensed, sessions, fin_cutoff, selected=selected)
        if licensed:
            _freeze_strategy_inputs(conn, owner, active, licensed, grouped, trade_date, fin_cutoff)

    items: dict[str, Any] = {
        "schema_version": OWNED_VERSION,
        "trade_date": trade_date.isoformat(),
        "calendar_basis": _CALENDAR_BASIS,
        "sessions": sessions,
        "instruments": instruments,
        "omitted": omitted,
    }
    if unpriced_valuations:
        items["unpriced_valuations"] = unpriced_valuations
    digest = manifest_hash(items)
    context = {
        "schema": "s2.mairui.report.v1", "trade_date": trade_date.isoformat(),
        "licence_id": str(active) if active is not None else None,
        "eval_cutoff": fin_cutoff.astimezone(dt.UTC).isoformat(timespec="microseconds"),
        "eligible_version_ids": sorted({str(row.id) for row in selected}),
        "batch_receipt_id": str(batch_id) if batch_id is not None else None,
    }
    ident = _snapshot_id(owner, trade_date, digest, context)
    source = DailySource(ident, digest, items, context)
    _existing_owned_snapshot(conn, owner, source)
    return source, issues


def _existing_owned_snapshot(conn: Connection, owner: uuid.UUID, source: DailySource) -> bool:
    prior = conn.execute(select(data_snapshots).where(data_snapshots.c.id == source.id)).first()
    if prior is None:
        return False
    row = prior._mapping
    if row["user_id"] != owner or row["hash"] != source.hash:
        raise ValueError("owned_snapshot_hash_conflict")
    if row["purpose"] != "report" or row["licence_id"] is not None:
        raise AppError(ErrorCode.NOT_FOUND)
    if (row["items"] != source.items or manifest_hash(row["items"]) != source.hash
            or row["known_events"] != source.known_events):
        raise ValueError("owned_snapshot_hash_conflict")
    return True


def store_owned_snapshot(conn: Connection, owner: uuid.UUID, source: DailySource) -> None:
    ident, digest, items = source.id, source.hash, source.items
    if _existing_owned_snapshot(conn, owner, source):
        return
    conn.execute(
        pg_insert(data_snapshots)
        .values(
            id=ident,
            user_id=owner,
            licence_id=None,
            purpose="report",
            items=items,
            known_events=source.known_events,
            hash=digest,
            created_at=dt.datetime.now(dt.UTC),
        )
        .on_conflict_do_nothing(index_elements=[data_snapshots.c.id])
    )
    if not _existing_owned_snapshot(conn, owner, source):
        raise ValueError("owned_snapshot_hash_conflict")


def build_owned_snapshot(
    conn: Connection, owner: uuid.UUID, trade_date: dt.date, *, now: dt.datetime | None = None,
    post_close_bar_recovery: bool = False,
) -> tuple[uuid.UUID | None, tuple[str, ...]]:
    source, issues = prepare_owned_snapshot(
        conn, owner, trade_date, now=now, post_close_bar_recovery=post_close_bar_recovery,
    )
    if source is None:
        return None, issues
    store_owned_snapshot(conn, owner, source)
    return source.id, issues
