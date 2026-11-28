"""复盘读写服务，版本内容由不可变快照投影。"""
# ruff: noqa: ANN401, E501

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Row, insert, select, update

from app.common.errors import AppError, ErrorCode
from app.db.tables.accounts import import_batches, trades
from app.db.tables.market import daily_bars, securities
from app.db.tables.research import action_plans, plan_versions
from app.db.tables.reviews import data_snapshots, review_versions, reviews
from app.reviews.metrics import (
    METRIC_NAMES,
    SHANGHAI,
    _stat,
    empty_metrics,
    normalise_gaps,
    period_pending_state,
    project_metrics,
    status_block,
)

OUTCOME_METRICS_ENABLED = False  # #349 §7.8.4 口径定稿前关闭


class _ExcludedTrade(TypedDict):
    trade_id: str
    reason: str


# fmt: off

BEIJING = ZoneInfo("Asia/Shanghai")

def _bj_iso(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.UTC)
    return value.astimezone(BEIJING).isoformat()

def _bad(field: str, issue: str) -> AppError:
    return AppError(ErrorCode.VALIDATION_ERROR, details={"fields": [{"field": field, "issue": issue}]})


def _owned(conn: Connection, owner: uuid.UUID, identifier: uuid.UUID, *, lock: bool = False) -> Row[Any]:
    statement = select(reviews).where(reviews.c.id == identifier, reviews.c.user_id == owner)
    row = conn.execute(statement.with_for_update() if lock else statement).first()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return row


def _code(raw: str | None) -> str | None:
    if raw is None:
        return None
    value = raw.strip().upper()
    if len(value) == 6 and value.isdigit():
        value = f"{value}.SH" if value.startswith(("5", "6", "9")) else f"{value}.SZ"
    if len(value) != 9 or value[6] != "." or not value[:6].isdigit() or value[7:] not in {"SH", "SZ", "BJ"}:
        raise _bad("security_code", "invalid")
    return value


def _validate_links(
    conn: Connection,
    owner: uuid.UUID,
    *,
    plan_id: uuid.UUID | None,
    security_code: str | None,
    plan_version_ids: Sequence[uuid.UUID],
    trade_ids: Sequence[uuid.UUID],
    calculation_as_of: dt.datetime | None = None,
    excluded_trades: list[_ExcludedTrade] | None = None,
) -> tuple[str | None, Row[Any] | None]:
    plan = None
    code = _code(security_code)
    if plan_id is None and code is None:
        raise _bad("plan_id", "plan_or_security_required")
    if plan_id is not None:
        plan = conn.execute(select(action_plans).where(action_plans.c.id == plan_id, action_plans.c.user_id == owner)).first()
        if plan is None:
            raise _bad("plan_id", "not_found")
        if code is not None and plan.security_code != code:
            raise _bad("security_code", "inconsistent_with_plan")
        code = str(plan.security_code)
    if plan_version_ids:
        rows = conn.execute(select(plan_versions.c.id, plan_versions.c.plan_id, action_plans.c.security_code).join(action_plans, action_plans.c.id == plan_versions.c.plan_id).where(plan_versions.c.id.in_(plan_version_ids), action_plans.c.user_id == owner)).all()
        if len(rows) != len(set(plan_version_ids)):
            raise _bad("plan_version_ids", "not_owned")
        if plan_id is not None and any(r.plan_id != plan_id for r in rows):
            raise _bad("plan_version_ids", "inconsistent_with_plan")
        if code is not None and any(r.security_code != code for r in rows):
            raise _bad("plan_version_ids", "inconsistent_with_security")
        if code is None:
            code = str(rows[0].security_code)
    if trade_ids:
        cutoff = calculation_as_of if calculation_as_of is not None else _now()
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=dt.UTC)
        # source is deliberately not filtered here. The table's source enum has
        # only real-import values. Simulated rows are excluded in the metric
        # projection, where their epistemic type is visible.
        statement = (
            select(trades.c.id, trades.c.security_code, trades.c.plan_version_id)
            if excluded_trades is None
            else select(trades)
        ).where(trades.c.id.in_(trade_ids), trades.c.user_id == owner)
        if excluded_trades is None:
            # 未传收集器的旧校验仍按截止时点过滤已作废成交。
            # 保存路径会传入收集器：不过滤，校验过后再记 voided_by_cutoff。
            statement = statement.where(trades.c.voided_at.is_(None) | (trades.c.voided_at > cutoff))
        rows = conn.execute(statement).all()
        if len(rows) != len(set(trade_ids)):
            raise _bad("trade_ids", "not_owned")
        if code is not None and any(r.security_code != code for r in rows):
            raise _bad("trade_ids", "inconsistent_with_security")
        if plan_version_ids and any(r.plan_version_id not in plan_version_ids for r in rows):
            raise _bad("trade_ids", "inconsistent_with_plan")
        if plan_id is not None and not plan_version_ids:
            valid = {r.id for r in conn.execute(select(plan_versions.c.id).where(plan_versions.c.plan_id == plan_id)).all()}
            if any(r.plan_version_id not in valid for r in rows):
                raise _bad("trade_ids", "inconsistent_with_plan")
        if code is None:
            code = str(rows[0].security_code)
        if excluded_trades is not None:
            committed_at, _ = _batch_commitments(conn, owner, rows)
            by_id = {row.id: row for row in rows}
            for trade_id in dict.fromkeys(trade_ids):
                row = by_id[trade_id]
                if row.epistemic_type != "execution":
                    reason = "not_execution"
                else:
                    available_at = _available_at(row, committed_at=committed_at.get(trade_id))
                    voided_at = _as_datetime(row.voided_at)
                    if available_at is None or available_at > cutoff:
                        reason = "not_yet_available"
                    elif voided_at is not None and voided_at <= cutoff:
                        reason = "voided_by_cutoff"
                    else:
                        continue
                excluded_trades.append({"trade_id": str(trade_id), "reason": reason})
    return code, plan


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _as_datetime(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


def _executed_at(row: Any) -> dt.datetime | None:
    traded_at = _as_datetime(row.traded_at)
    if traded_at is not None:
        return traded_at
    trade_date = _trade_date(row)
    return _close_time(trade_date) if trade_date is not None else None


def _available_at(row: Any, *, committed_at: dt.datetime | None = None) -> dt.datetime | None:
    values = [_executed_at(row), _as_datetime(row.created_at)]
    if row.import_batch_id is not None:
        committed = _as_datetime(committed_at)
        if committed is None:
            return None
        values.append(committed)
    available = [value for value in values if value is not None]
    return max(available) if available else None


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _trade_rows(conn: Connection, owner: uuid.UUID, trade_ids: Sequence[uuid.UUID]) -> list[Any]:
    if not trade_ids:
        return []
    return list(conn.execute(select(trades).where(trades.c.id.in_(trade_ids), trades.c.user_id == owner)).all())


def _batch_commitments(
    conn: Connection, owner: uuid.UUID, rows: Sequence[Any]
) -> tuple[dict[uuid.UUID, dt.datetime], set[uuid.UUID]]:
    batch_ids = {row.import_batch_id for row in rows if row.import_batch_id is not None}
    if not batch_ids:
        return {}, set()
    batch_rows = conn.execute(
        select(
            import_batches.c.id,
            import_batches.c.user_id,
            import_batches.c.account_id,
            import_batches.c.committed_at,
        ).where(
            import_batches.c.id.in_(batch_ids),
            import_batches.c.user_id == owner,
        )
    ).all()
    by_batch_account = {
        (batch.id, batch.account_id): _as_datetime(batch.committed_at)
        for batch in batch_rows
        if batch.user_id == owner
    }
    committed_at: dict[uuid.UUID, dt.datetime] = {}
    unproven: set[uuid.UUID] = set()
    for row in rows:
        if row.import_batch_id is None:
            continue
        stamp = by_batch_account.get((row.import_batch_id, row.account_id))
        if stamp is None:
            unproven.add(row.id)
        else:
            committed_at[row.id] = stamp
    return committed_at, unproven


def _trade_date(row: Any) -> dt.date | None:
    value = getattr(row, "trade_date", None)
    if isinstance(value, dt.date):
        return value
    return None


def _visible_trade_rows(
    rows: Sequence[Any],
    calculation_as_of: dt.datetime,
    period_start: dt.date,
    period_end: dt.date,
    knowledge: object | None = None,
    batch_committed_at: Mapping[uuid.UUID, dt.datetime] | None = None,
) -> tuple[list[Any], dt.datetime | None]:
    visible: list[Any] = []
    data_as_of: dt.datetime | None = None
    calculation_as_of_normalized = (
        calculation_as_of
        if calculation_as_of.tzinfo
        else calculation_as_of.replace(tzinfo=dt.UTC)
    )
    for row in rows:
        traded_at = _executed_at(row)
        voided_at = _as_datetime(getattr(row, "voided_at", None))
        if (voided_at is not None and voided_at <= calculation_as_of_normalized) or row.epistemic_type != "execution":
            continue
        row_date = _trade_date(row)
        if traded_at is None or row_date is None:
            continue
        committed_at = batch_committed_at.get(row.id) if batch_committed_at is not None else None
        available_at = _available_at(row, committed_at=committed_at)
        if available_at is None or available_at > calculation_as_of_normalized:
            continue
        if row_date < period_start or row_date > period_end:
            continue
        visible.append(row)
        data_as_of = max(data_as_of, available_at) if data_as_of else available_at
    return visible, data_as_of


def _fifo_holding(rows: Sequence[Any]) -> tuple[list[Decimal], bool]:
    """Pair execution cash flows FIFO and report returns for closed lots."""
    openings_by_code: dict[str, list[tuple[Decimal, Decimal]]] = {}
    holding: list[Decimal] = []
    for row in sorted(rows, key=lambda item: (_executed_at(item), str(item.id))):
        quantity = _decimal(row.quantity)
        net_amount = _decimal(row.net_amount)
        openings = openings_by_code.setdefault(str(row.security_code), [])
        if quantity is None or quantity <= 0 or net_amount is None:
            continue
        unit_cash = abs(net_amount) / quantity
        if unit_cash <= 0:
            continue
        if row.side == "buy":
            openings.append((unit_cash, quantity))
            continue
        if row.side != "sell":
            continue
        remaining = quantity
        while remaining > 0 and openings:
            buy_unit_cash, buy_quantity = openings[0]
            matched = min(remaining, buy_quantity)
            holding.append((unit_cash / buy_unit_cash - Decimal(1)) * Decimal(100))
            remaining -= matched
            buy_quantity -= matched
            if buy_quantity == 0:
                openings.pop(0)
            else:
                openings[0] = (buy_unit_cash, buy_quantity)
    return holding, any(openings_by_code.values())


def _closed_trade_observations(rows: Sequence[Any]) -> list[tuple[str, dt.date, dt.date, Decimal]]:
    """Return closed FIFO lots with their exact trade-date interval."""
    openings_by_code: dict[str, list[tuple[Decimal, Decimal, dt.date]]] = {}
    result: list[tuple[str, dt.date, dt.date, Decimal]] = []
    for row in sorted(rows, key=lambda item: (_executed_at(item), str(item.id))):
        quantity = _decimal(row.quantity)
        net_amount = _decimal(row.net_amount)
        row_date = _trade_date(row)
        if quantity is None or quantity <= 0 or net_amount is None or row_date is None:
            continue
        unit_cash = abs(net_amount) / quantity
        if unit_cash <= 0:
            continue
        code = str(row.security_code)
        openings = openings_by_code.setdefault(code, [])
        if row.side == "buy":
            openings.append((unit_cash, quantity, row_date))
            continue
        if row.side != "sell":
            continue
        remaining = quantity
        while remaining > 0 and openings:
            buy_unit_cash, buy_quantity, buy_date = openings[0]
            matched = min(remaining, buy_quantity)
            result.append(
                (
                    code,
                    buy_date,
                    row_date,
                    (unit_cash / buy_unit_cash - Decimal(1)) * Decimal(100),
                )
            )
            remaining -= matched
            buy_quantity -= matched
            if buy_quantity == 0:
                openings.pop(0)
            else:
                openings[0] = (buy_unit_cash, buy_quantity, buy_date)
    return result


def _close_time(trade_date: dt.date) -> dt.datetime:
    return dt.datetime.combine(trade_date, dt.time(15), tzinfo=SHANGHAI).astimezone(dt.UTC)


def _market_rows(
    conn: Connection,
    code: str,
    start: dt.date,
    end: dt.date,
    adj_type: str,
    calculation_as_of: dt.datetime,
) -> list[Any]:
    result = conn.execute(
        select(
            daily_bars.c.code,
            daily_bars.c.trade_date,
            daily_bars.c.adj_type,
            daily_bars.c.close,
            daily_bars.c.fetched_at,
            daily_bars.c.is_suspended,
        ).where(
            daily_bars.c.code == code,
            daily_bars.c.trade_date >= start,
            daily_bars.c.trade_date <= end,
            daily_bars.c.adj_type == adj_type,
            daily_bars.c.fetched_at <= calculation_as_of,
        )
    )
    visible: list[Any] = []
    for row in result.all():
        if row.code != code or row.adj_type != adj_type:
            continue
        trade_date = row.trade_date
        fetched_at = _as_datetime(row.fetched_at)
        close = _decimal(row.close)
        suspended = row.is_suspended
        if not isinstance(trade_date, dt.date) or fetched_at is None or close is None or close <= 0:
            continue
        if fetched_at > calculation_as_of or fetched_at < _close_time(trade_date):
            continue
        if suspended is True:
            continue
        visible.append(row)
    return visible


def _market_as_of(rows: Sequence[Any]) -> dt.datetime | None:
    values: list[dt.datetime] = []
    for row in rows:
        fetched_at = _as_datetime(row.fetched_at)
        if fetched_at is not None:
            values.append(fetched_at)
    return max(values) if values else None


def _benchmark_and_drawdowns(
    conn: Connection,
    pairs: Sequence[tuple[str, dt.date, dt.date, Decimal]],
    calculation_as_of: dt.datetime,
) -> tuple[list[Decimal], list[Decimal], list[Decimal], dt.datetime | None]:
    if not pairs:
        return [], [], [], None
    first = min(item[1] for item in pairs)
    last = max(item[2] for item in pairs)
    benchmark_rows = _market_rows(conn, "000300.SH", first, last, "none", calculation_as_of)
    benchmark = {
        row.trade_date: _decimal(row.close)
        for row in benchmark_rows
    }
    market_as_of = _market_as_of(benchmark_rows)
    by_code: dict[str, list[Any]] = {}
    ranges: dict[str, tuple[dt.date, dt.date]] = {}
    for code, entry, expiry, _ in pairs:
        previous = ranges.get(code)
        if previous is None or entry < previous[0] or expiry > previous[1]:
            first_date = entry if previous is None else min(previous[0], entry)
            last_date = expiry if previous is None else max(previous[1], expiry)
            by_code[code] = _market_rows(
                conn, code, first_date, last_date, "qfq", calculation_as_of
            )
            ranges[code] = first_date, last_date
    benchmark_values: list[Decimal] = []
    drawdowns: list[Decimal] = []
    excess_values: list[Decimal] = []
    for code, entry, expiry, holding_return in pairs:
        start_value = benchmark.get(entry)
        end_value = benchmark.get(expiry)
        if start_value is not None and end_value is not None and start_value > 0:
            benchmark_return = (end_value / start_value - Decimal(1)) * Decimal(100)
            benchmark_values.append(benchmark_return)
            excess_values.append(holding_return - benchmark_return)
        path = [
            (row.trade_date, _decimal(row.close))
            for row in by_code[code]
            if entry <= row.trade_date <= expiry
        ]
        path.sort(key=lambda item: item[0])
        if path and path[0][0] == entry and path[-1][0] == expiry:
            peak: Decimal | None = None
            drawdown: Decimal | None = None
            for _, value in path:
                if value is None or value <= 0:
                    continue
                peak = value if peak is None else max(peak, value)
                current = (value / peak - Decimal(1)) * Decimal(100)
                drawdown = current if drawdown is None else min(drawdown, current)
            if drawdown is not None:
                drawdowns.append(drawdown)
        stock_as_of = _market_as_of(by_code[code])
        if stock_as_of is not None:
            market_as_of = max(market_as_of, stock_as_of) if market_as_of else stock_as_of
    return benchmark_values, drawdowns, excess_values, market_as_of


def _observations(
    rows: Sequence[Any],
    calculation_as_of: dt.datetime,
    period_start: dt.date,
    period_end: dt.date,
    knowledge: object | None = None,
    batch_committed_at: Mapping[uuid.UUID, dt.datetime] | None = None,
) -> tuple[list[Decimal], list[Decimal], list[Decimal], list[str], dt.datetime | None, bool]:
    visible, data_as_of = _visible_trade_rows(
        rows,
        calculation_as_of,
        period_start,
        period_end,
        knowledge,
        batch_committed_at,
    )
    evidence_ids: list[str] = []
    for row in rows:
        if row in visible:
            evidence_ids.append("trade:" + str(row.id))
    holding, has_open_positions = _fifo_holding(visible)
    return holding, [], [], evidence_ids, data_as_of, has_open_positions


def _metric(name: str, window: str, values: Sequence[Decimal]) -> dict[str, Any]:
    value = sum(values, Decimal(0)) / Decimal(len(values)) if values else None
    result = _stat(window, value=value, n=len(values))
    if values and len(values) < 5:
        result["label"] = "未验证"
    return result


def _trade_provider(source: str) -> str:
    return "user_input" if source == "manual" else "user_import"


def _trade_evidence(
    row: Any, *, committed_at: dt.datetime | None = None
) -> dict[str, Any] | None:
    available_at = _available_at(row, committed_at=committed_at)
    if available_at is None:
        return None
    stamp = available_at.isoformat()
    fee_snapshot = _fee_snapshot(row)
    return {
        "id": "trade:" + str(row.id),
        "key": "trade",
        "value": str(row.id),
        "unit": None,
        "provider": _trade_provider(row.source),
        "endpoint": None,
        "data_as_of": stamp,
        "fetched_at": stamp,
        "epistemic_type": row.epistemic_type,
        # Fee/rate shape is intentionally provisional and marked 未验证 until
        # the review contract freezes it.  Values come only from this trade.
        "fee_snapshot": fee_snapshot,
    }


def _fee_snapshot(row: Any) -> dict[str, Any]:
    fields = ("commission", "stamp_tax", "transfer_fee", "other_fee")
    fields_present = all(hasattr(row, field) for field in fields)
    values = {field: _decimal(getattr(row, field, None)) for field in fields}
    fees = [value for value in values.values() if value is not None]
    complete = len(fees) == len(fields)
    return {
        **{field: (str(value) if value is not None else None) for field, value in values.items()},
        "fee_total": str(sum(fees, Decimal(0))) if complete else None,
        "net_amount": (
            str(net_amount) if (net_amount := _decimal(getattr(row, "net_amount", None))) is not None else None
        ),
        # 成交表无费率来源列，费用快照形状仍为【未验证】。
        "label": "未验证",
        "fee_evidence_available": fields_present and complete,
        "fee_fields_present": fields_present,
    }


def _plan_evidence(
    conn: Connection | None, owner: uuid.UUID | None, identifiers: Sequence[uuid.UUID]
) -> list[dict[str, Any]]:
    if conn is None or owner is None or not identifiers:
        return []
    rows = conn.execute(select(plan_versions).where(plan_versions.c.id.in_(identifiers))).all()
    by_id = {row.id: row for row in rows}
    evidence: list[dict[str, Any]] = []
    for identifier in identifiers:
        row = by_id.get(identifier)
        if row is None:
            continue
        stamp = _as_datetime(row.created_at)
        if stamp is None:
            continue
        evidence.append(
            {
                "id": "plan:" + str(identifier),
                "key": "plan_version",
                "value": str(identifier),
                "unit": None,
                "provider": "user_input",
                "endpoint": None,
                "data_as_of": stamp.isoformat(),
                "fetched_at": stamp.isoformat(),
                "epistemic_type": "hypothesis",
            }
        )
    return evidence


def _compute_outcome_metrics(
    conn: Connection,
    owner: uuid.UUID,
    start: dt.date,
    end: dt.date,
    trade_ids: Sequence[uuid.UUID],
    calculation_as_of: dt.datetime,
    *,
    excluded_trade_ids: Sequence[str] = (),
) -> tuple[dict[str, Any], list[dict[str, Any]], dt.datetime | None, dict[str, list[str]]]:
    window = f"{start.isoformat()}/{end.isoformat()}"
    excluded_ids = {uuid.UUID(item) for item in excluded_trade_ids}
    rows = _trade_rows(conn, owner, [*trade_ids, *excluded_ids])
    # 保留导入批次未证实的缺口，只用通过绑定校验的成交生成指标和证据。
    batch_committed_at, unproven_imports = _batch_commitments(conn, owner, rows)
    rows = [row for row in rows if row.id not in excluded_ids]
    pending = period_pending_state(end, now=calculation_as_of, conn=conn)[0]
    holding, _, _, _, data_as_of, has_open_positions = _observations(
        rows,
        calculation_as_of,
        start,
        end,
        batch_committed_at=batch_committed_at,
    )
    visible_rows, _ = _visible_trade_rows(
        rows,
        calculation_as_of,
        start,
        end,
        batch_committed_at=batch_committed_at,
    )
    pairs = _closed_trade_observations(visible_rows)
    benchmark, drawdowns, excess, market_as_of = _benchmark_and_drawdowns(
        conn, pairs, calculation_as_of
    )
    if market_as_of is not None:
        data_as_of = max(data_as_of, market_as_of) if data_as_of else market_as_of
    metrics = {
        "holding_return": _metric("holding_return", window, holding),
        "benchmark_return": _metric("benchmark_return", window, benchmark),
        "max_drawdown": _metric("max_drawdown", window, drawdowns),
    }
    metric_gaps: dict[str, list[str]] = {}
    if not holding:
        metric_gaps["holding_return"] = [
            "user_input_missing" if has_open_positions else "no_source"
        ]
    if has_open_positions:
        metric_gaps["holding_return"] = ["user_input_missing"]
    if excess:
        metrics["excess_return"] = _metric("excess_return", window, excess)
    else:
        metrics["excess_return"] = _metric("excess_return", window, [])
        metric_gaps["excess_return"] = ["no_source"]
    evidence: list[dict[str, Any]] = []
    for row in visible_rows:
        item = _trade_evidence(row, committed_at=batch_committed_at.get(row.id))
        if item is not None:
            evidence.append(item)
    fee_snapshots = [
        {"trade_id": item["value"], **item["fee_snapshot"]}
        for item in evidence
        if item.get("key") == "trade" and item.get("fee_snapshot") is not None
    ]
    if any(
        item["fee_fields_present"]
        and (not item["fee_evidence_available"] or item["net_amount"] is None)
        for item in fee_snapshots
    ):
        # Holding and excess returns depend on frozen fee evidence.  Never
        # substitute simulated tracking or a current fee table.
        for name in ("holding_return", "excess_return"):
            metrics[name]["value"] = None
            metrics[name]["n"] = 0
            metrics[name]["small_sample"] = True
            metric_gaps[name] = ["no_source"]
    if not benchmark:
        metric_gaps["benchmark_return"] = ["no_source"]
    if not drawdowns:
        metric_gaps["max_drawdown"] = ["no_source"]
    if not OUTCOME_METRICS_ENABLED:
        for name in ("holding_return", "benchmark_return", "excess_return", "max_drawdown"):
            metrics[name]["value"] = None
            metrics[name]["n"] = 0
            metrics[name]["small_sample"] = True
            metric_gaps[name] = ["no_source"]
    if pending:
        for name in METRIC_NAMES:
            metric_gaps[name] = ["no_source"]
    if unproven_imports:
        metric_gaps["trades.import_commit_unproven"] = ["no_source"]
    return metrics, evidence, data_as_of, metric_gaps


def _snapshot_items(
    start: dt.date,
    end: dt.date,
    lessons: str | None,
    tags: list[str],
    judgement: list[dict[str, Any]],
    has_trades: bool,
    *,
    conn: Connection | None = None,
    owner: uuid.UUID | None = None,
    trade_ids: Sequence[uuid.UUID] = (),
    plan_version_ids: Sequence[uuid.UUID] = (),
    calculation_as_of: dt.datetime | None = None,
    excluded_trades: Sequence[_ExcludedTrade] = (),
) -> dict[str, Any]:
    calculation_as_of = calculation_as_of or _now()
    if conn is not None and owner is not None:
        metrics, evidence, data_as_of, metric_reasons = _compute_outcome_metrics(
            conn,
            owner,
            start,
            end,
            trade_ids,
            calculation_as_of,
            excluded_trade_ids=[item["trade_id"] for item in excluded_trades],
        )
        fee_snapshots = [
            {"trade_id": item["value"], **item["fee_snapshot"]}
            for item in evidence
            if item.get("key") == "trade" and item.get("fee_snapshot") is not None
        ]
    else:
        metrics, evidence, data_as_of = empty_metrics(start, end), [], None
        fee_snapshots = []
        reason = "no_source" if has_trades else "user_input_missing"
        metric_reasons = {name: [reason] for name in METRIC_NAMES}
    plan_evidence = _plan_evidence(conn, owner, plan_version_ids)
    evidence = plan_evidence + evidence
    block = status_block(
        has_observation=bool(evidence) and OUTCOME_METRICS_ENABLED,
        reason="no_source" if has_trades else "user_input_missing",
    )
    metric_messages = {
        "holding_return": "未验证：按成交可见时点计算；未平仓部分未计入",
        "benchmark_return": "基准价格缺失，指标未验证（待回测）",
        "excess_return": "基准价格缺失，超额收益未验证（待回测）",
        "max_drawdown": "复权价格路径缺失，最大回撤未验证（待回测）",
    }
    metric_gaps = []
    for name, reasons in metric_reasons.items():
        for reason in reasons:
            message = (
                "导入批次提交时点不可证实"
                if name == "trades.import_commit_unproven"
                else metric_messages[name]
            )
            key = name if name == "trades.import_commit_unproven" else f"outcome_metrics.{name}"
            gap = {"key": key, "reason": reason, "message": message}
            if gap not in metric_gaps:
                metric_gaps.append(gap)
    if metric_gaps:
        block["gaps"] = metric_gaps
    plan_snapshot = {
        "plan_version_ids": [str(identifier) for identifier in plan_version_ids],
        "judgement": judgement,
        "lessons": lessons,
        "tags": tags,
    }
    outcome_snapshot = {"trade_ids": [str(identifier) for identifier in trade_ids], "metrics": metrics, "evidence": evidence}
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "outcome_metrics": metrics,
        "attribution": {
            "judgement": judgement,
            "execution": (
                [
                    {
                        "text": "本人实际成交已冻结",
                        "evidence_ids": [item["id"] for item in evidence if item["key"] == "trade"],
                    }
                ]
                if any(item["key"] == "trade" for item in evidence)
                else []
            ),
            "market": [],
        },
        "lessons": lessons,
        "tags": tags,
        "plan_snapshot": plan_snapshot,
        "outcome_snapshot": outcome_snapshot,
        # Fee/rate snapshot shape is 未验证 and remains inside the existing
        # immutable JSON snapshot until the response contract is finalized.
        "fee_snapshots": fee_snapshots,
        "excluded_trades": list(excluded_trades),
        "plan": plan_snapshot,
        "outcome": outcome_snapshot,
        "calculation_as_of": calculation_as_of.isoformat(),
        "data_as_of": data_as_of.isoformat() if data_as_of else None,
        "evidence": evidence,
        **block,
    }


def _new_version(
    conn: Connection,
    owner: uuid.UUID,
    review_id: uuid.UUID,
    version_no: int,
    *,
    start: dt.date,
    end: dt.date,
    plan_version_ids: list[uuid.UUID],
    trade_ids: list[uuid.UUID],
    lessons: str | None,
    tags: list[str],
    judgement: list[dict[str, Any]],
    calculation_as_of: dt.datetime | None = None,
    excluded_trades: Sequence[_ExcludedTrade] = (),
) -> Row[Any]:
    snapshot_id, version_id = uuid.uuid4(), uuid.uuid4()
    if calculation_as_of is None:
        calculation_as_of = _now()
    excluded_ids = {item["trade_id"] for item in excluded_trades}
    trade_ids = [trade_id for trade_id in trade_ids if str(trade_id) not in excluded_ids]
    items = _snapshot_items(
        start,
        end,
        lessons,
        tags,
        judgement,
        bool(trade_ids),
        conn=conn,
        owner=owner,
        trade_ids=trade_ids,
        plan_version_ids=plan_version_ids,
        calculation_as_of=calculation_as_of,
        excluded_trades=excluded_trades,
    )
    raw = json.dumps(items, sort_keys=True, default=str, ensure_ascii=False).encode()
    conn.execute(insert(data_snapshots).values(id=snapshot_id, user_id=owner, purpose="review", items=items, hash=hashlib.sha256(raw).hexdigest()))
    conn.execute(insert(review_versions).values(id=version_id, review_id=review_id, version_no=version_no, plan_version_ids=plan_version_ids, trade_ids=trade_ids, outcome_metrics=items["outcome_metrics"], attribution=items["attribution"], lessons=lessons, tags=tags, snapshot_id=snapshot_id))
    return conn.execute(select(review_versions).where(review_versions.c.id == version_id)).one()


def create(conn: Connection, owner: uuid.UUID, body: Any) -> uuid.UUID:
    if body.period_end < body.period_start:
        raise _bad("period_end", "before_period_start")
    calculation_as_of = _now()
    excluded_trades: list[_ExcludedTrade] = []
    code, _ = _validate_links(
        conn,
        owner,
        plan_id=body.plan_id,
        security_code=body.security_code,
        plan_version_ids=body.plan_version_ids,
        trade_ids=body.trade_ids,
        calculation_as_of=calculation_as_of,
        excluded_trades=excluded_trades,
    )
    review_id = uuid.uuid4()
    conn.execute(insert(reviews).values(id=review_id, user_id=owner, plan_id=body.plan_id, security_code=code, period_start=body.period_start, period_end=body.period_end))
    version = _new_version(
        conn,
        owner,
        review_id,
        1,
        start=body.period_start,
        end=body.period_end,
        plan_version_ids=list(body.plan_version_ids),
        trade_ids=list(body.trade_ids),
        lessons=body.lessons,
        tags=list(body.tags),
        judgement=[j.model_dump(mode="json") for j in body.judgement],
        calculation_as_of=calculation_as_of,
        excluded_trades=excluded_trades,
    )
    conn.execute(update(reviews).where(reviews.c.id == review_id).values(current_version_id=version.id))
    return review_id


def revise(conn: Connection, owner: uuid.UUID, identifier: uuid.UUID, body: Any) -> uuid.UUID:
    review = _owned(conn, owner, identifier, lock=True)
    if review.current_version_id is None:
        raise AppError(ErrorCode.NOT_FOUND)
    current = conn.execute(select(review_versions).where(review_versions.c.id == review.current_version_id)).first()
    if current is None:
        raise AppError(ErrorCode.NOT_FOUND)
    if body.base_version_no != current.version_no:
        raise AppError(ErrorCode.VERSION_CONFLICT, details={"current_version_no": current.version_no})
    plan_id, code = body.plan_id, body.security_code
    start, end = body.period_start, body.period_end
    if end < start:
        raise _bad("period_end", "before_period_start")
    ids, tids = list(body.plan_version_ids), list(body.trade_ids)
    calculation_as_of = _now()
    excluded_trades: list[_ExcludedTrade] = []
    code, _ = _validate_links(
        conn,
        owner,
        plan_id=plan_id,
        security_code=code,
        plan_version_ids=ids,
        trade_ids=tids,
        calculation_as_of=calculation_as_of,
        excluded_trades=excluded_trades,
    )
    _new_version(
        conn,
        owner,
        identifier,
        current.version_no + 1,
        start=start,
        end=end,
        plan_version_ids=ids,
        trade_ids=tids,
        lessons=body.lessons,
        tags=list(body.tags),
        judgement=[j.model_dump(mode="json") for j in body.judgement],
        calculation_as_of=calculation_as_of,
        excluded_trades=excluded_trades,
    )
    # The parent row points only to the new immutable version. Existing versions
    # and their snapshots are never updated.
    newest = conn.execute(select(review_versions).where(review_versions.c.review_id == identifier).order_by(review_versions.c.version_no.desc())).first()
    conn.execute(update(reviews).where(reviews.c.id == identifier).values(plan_id=plan_id, security_code=code, period_start=start, period_end=end, current_version_id=newest.id if newest else current.id))
    return identifier


def _snapshot(conn: Connection, owner: uuid.UUID, snapshot_id: uuid.UUID | None) -> dict[str, Any]:
    if snapshot_id is None:
        return status_block()
    row = conn.execute(select(data_snapshots.c["items"]).where(data_snapshots.c.id == snapshot_id, data_snapshots.c.user_id == owner)).first()
    items = row.items if row is not None else None
    return dict(items) if items else status_block()


def _status_for(
    snap: dict[str, Any], period_end: dt.date | None, conn: Connection | None = None
) -> dict[str, Any]:
    del period_end, conn
    projected = project_metrics(
        snap.get("outcome_metrics"), outcome_metrics_enabled=OUTCOME_METRICS_ENABLED
    )
    gaps: list[dict[str, Any]] = []
    for gap in normalise_gaps(snap.get("gaps"), "outcome_metrics"):
        if gap.get("key") == "outcome_metrics":
            continue
        if str(gap.get("key", "")).startswith("outcome_metrics"):
            continue
        gaps.append(gap)
    for name in METRIC_NAMES:
        gaps.append(
            {
                "key": f"outcome_metrics.{name}",
                "reason": "no_source",
                "message": "指标未验证（待回测）",
            }
        )
    for name, metric in (snap.get("outcome_metrics") or {}).items():
        for gap in normalise_gaps(metric.get("gaps"), f"outcome_metrics.{name}"):
            if not str(gap.get("key", "")).startswith("outcome_metrics") and gap not in gaps:
                gaps.append(gap)
    all_missing = all(item.get("value") is None and item.get("n", 0) == 0 for item in projected.values())
    return {
        "data_status": "unavailable" if all_missing else snap.get("data_status", "unavailable"),
        "data_as_of": snap.get("data_as_of"),
        "gaps": gaps,
    }


def version_body(conn: Connection, owner: uuid.UUID, row: Row[Any], *, period_end: dt.date | None = None) -> dict[str, Any]:
    snap = _snapshot(conn, owner, row.snapshot_id)
    frozen_end = period_end
    if isinstance(snap.get("period_end"), str):
        with contextlib.suppress(ValueError):
            frozen_end = dt.date.fromisoformat(snap["period_end"])
    metrics = project_metrics(
        snap.get("outcome_metrics", {}),
        outcome_metrics_enabled=OUTCOME_METRICS_ENABLED,
    )
    status = _status_for(snap, frozen_end, conn)
    return {
        "id": str(row.id),
        "version_no": row.version_no,
        "plan_version_ids": [str(x) for x in row.plan_version_ids or []],
        "trade_ids": [str(x) for x in row.trade_ids or []],
        "excluded_trade_ids": [item["trade_id"] for item in snap.get("excluded_trades", [])],
        "snapshot_id": str(row.snapshot_id) if row.snapshot_id else None,
        "lessons": row.lessons,
        "tags": list(row.tags or []),
        "attribution": row.attribution or snap.get("attribution", {"judgement": [], "execution": [], "market": []}),
        "outcome_metrics": metrics,
        "evidence": list(snap.get("evidence", [])),
        # Fee/rate snapshot shape is 未验证; GET only echoes the frozen snapshot.
        "fee_snapshots": list(snap.get("fee_snapshots", [])),
        "created_at": _bj_iso(row.created_at),
        "data_status": status.get("data_status", "unavailable"),
        "data_as_of": status.get("data_as_of"),
        "gaps": status.get("gaps", []),
    }


def _timeline_data(
    conn: Connection, owner: uuid.UUID, identifier: uuid.UUID, current: Row[Any] | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    result: list[dict[str, Any]] = []
    all_evidence: dict[str, dict[str, Any]] = {}
    versions = conn.execute(select(review_versions).where(review_versions.c.review_id == identifier).order_by(review_versions.c.version_no.asc())).all()
    for version in versions:
        snap = _snapshot(conn, owner, version.snapshot_id)
        for item in snap.get("evidence", []):
            if item.get("id"):
                all_evidence[str(item["id"])] = item
        ids = [str(item.get("id")) for item in snap.get("evidence", []) if item.get("id")]
        result.append({"kind": "review_version", "at": _bj_iso(version.created_at), "resource_id": str(version.id), "version_no": version.version_no, "evidence_ids": ids})
    if current is not None and current.plan_version_ids:
        plan_rows = conn.execute(select(plan_versions).where(plan_versions.c.id.in_(current.plan_version_ids))).all()
        plan_evidence = {str(item.get("value")): str(item.get("id")) for item in _snapshot(conn, owner, current.snapshot_id).get("evidence", []) if item.get("key") == "plan_version"}
        result.extend({"kind": "plan_version", "at": _bj_iso(r.created_at), "resource_id": str(r.id), "version_no": r.version_no, "evidence_ids": [plan_evidence[str(r.id)]] if str(r.id) in plan_evidence else []} for r in plan_rows)
    if current is not None and current.trade_ids:
        trade_rows = conn.execute(select(trades).where(trades.c.id.in_(current.trade_ids), trades.c.user_id == owner)).all()
        current_snapshot = _snapshot(conn, owner, current.snapshot_id)
        raw_calculation_as_of = current_snapshot.get("calculation_as_of")
        calculation_as_of: dt.datetime | None = None
        if isinstance(raw_calculation_as_of, str):
            with contextlib.suppress(ValueError):
                calculation_as_of = dt.datetime.fromisoformat(raw_calculation_as_of)
        calculation_as_of = _as_datetime(calculation_as_of)
        trade_evidence = {
            str(item.get("value")): item
            for item in current_snapshot.get("evidence", [])
            if item.get("key") == "trade"
        }
        for row in trade_rows:
            evidence = trade_evidence.get(str(row.id))
            if evidence is None:
                continue
            raw_at = evidence.get("data_as_of") or evidence.get("fetched_at")
            available_at: dt.datetime | None = None
            with contextlib.suppress(ValueError):
                available_at = _as_datetime(dt.datetime.fromisoformat(raw_at)) if raw_at else None
            if calculation_as_of is not None and available_at is not None and available_at > calculation_as_of:
                continue
            if available_at is None:
                continue
            result.append(
                {
                    "kind": "trade",
                    "at": _bj_iso(available_at),
                    "resource_id": str(row.id),
                    "version_no": None,
                    "evidence_ids": [str(evidence.get("id"))],
                }
            )
    result.sort(key=lambda item: item["at"])
    return result, list(all_evidence.values())


def _timeline(conn: Connection, owner: uuid.UUID, identifier: uuid.UUID, current: Row[Any] | None) -> list[dict[str, Any]]:
    return _timeline_data(conn, owner, identifier, current)[0]


def full(conn: Connection, owner: uuid.UUID, identifier: uuid.UUID) -> dict[str, Any]:
    review = _owned(conn, owner, identifier)
    current = None if review.current_version_id is None else conn.execute(select(review_versions).where(review_versions.c.id == review.current_version_id)).first()
    sec = conn.execute(select(securities.c["name"]).where(securities.c.code == review.security_code)).scalar()
    snap = _snapshot(conn, owner, current.snapshot_id) if current is not None else status_block()
    status = _status_for(snap, review.period_end, conn) if current is not None else snap
    timeline, timeline_evidence = _timeline_data(conn, owner, identifier, current)
    evidence = timeline_evidence
    return {
        "id": str(review.id),
        "plan_id": str(review.plan_id) if review.plan_id else None,
        "security_code": review.security_code,
        "name": sec or review.security_code,
        "period_start": review.period_start.isoformat(),
        "period_end": review.period_end.isoformat(),
        "current_version_no": current.version_no if current is not None else None,
        "created_at": _bj_iso(review.created_at),
        "current_version": version_body(conn, owner, current, period_end=review.period_end) if current is not None else None,
        "timeline": timeline,
        "evidence": evidence,
        **status,
    }


def summary(conn: Connection, row: Row[Any]) -> dict[str, Any]:
    version = None if row.current_version_id is None else conn.execute(select(review_versions).where(review_versions.c.id == row.current_version_id)).first()
    sec = conn.execute(select(securities.c["name"]).where(securities.c.code == row.security_code)).scalar()
    snap = _snapshot(conn, row.user_id, version.snapshot_id) if version is not None else status_block()
    status = _status_for(snap, row.period_end, conn) if version is not None else snap
    return {
        "id": str(row.id),
        "plan_id": str(row.plan_id) if row.plan_id else None,
        "security_code": row.security_code,
        "name": sec or row.security_code,
        "period_start": row.period_start.isoformat(),
        "period_end": row.period_end.isoformat(),
        "current_version_no": version.version_no if version is not None else None,
        "created_at": _bj_iso(row.created_at),
        **status,
    }
