"""P2N-01 fact coverage, not strategy votes. Cached/PIT inputs only; no IO providers.

Financial scalar receipts must retain their existing basis, periods, versions and
availability. A bare cached number cannot establish financial PIT, industry
history, F21 units or the F23 frozen classifier. Missing producers stay gaps.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, and_, insert, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.common.errors import AppError, ErrorCode
from app.db.tables.accounts import accounts
from app.db.tables.market import trading_calendar
from app.db.tables.reviews import data_snapshots
from app.db.tables.strategy import feature_catalog
from app.features.horizon_zero_events import identifier
from app.features.pipeline import FEATURE_SET_VERSION, instant, prepare
from app.marketdata.daily_amount_unit import load_amount_unit, proved_amount_unit
from app.marketdata.daily_finality import effective_daily_bars
from app.marketdata.owned_valuation_scalars import (
    CALC_VERSION,
    PE,
    PRICE_VALUATION_KEYS,
    VALUATION_KEYS,
)
from app.replay.baseline import VERSION
from app.reports import adjustment_gaps
from app.reports.close_limits import LimitObservation
from app.reports.index_regime import FEATURE as INDEX_REGIME
from app.reports.index_regime import IndexRegime
from app.reports.market_regime import FEATURE as MARKET_REGIME
from app.reports.market_regime import MarketRegimeResult
from app.reports.models import DailyDimensionAnalysis
from app.schemas.enums import (
    DataProvider,
    EpistemicType,
    GapReason,
    MarketRegime,
    ReportPeriod,
)
from app.signals.models import Evidence

BEIJING = ZoneInfo("Asia/Shanghai")
SCHEMA = "p2n04-analysis-v1"
ANNOUNCEMENT_RISK = "f.ann_risk_count_10d"
GROUPS = {
    "technical": ("f.close_qfq", "f.high_qfq", "f.low_qfq", "f.rsi14"),
    "capital": ("f.amount", "f.main_net_20d"),
    "fundamental": (
        "f.np_yoy_latest",
        "f.pe_ttm_pit",
        "f.roe_ttm_pit",
        "f.ocf_to_np_ttm_pit",
        "f.debt_ratio_pit",
        "f.pb_pit",
    ),
    "sentiment": ("f.limit_up_count_20d", "f.is_limit_up_close", "f.is_limit_down_close"),
    "sector_market": ("f.sw_l1", "f.market_regime_idx", "f.market_regime", "f.ind_rs20"),
    "news": (ANNOUNCEMENT_RISK,),
}
#: 0300 数据口径裁定（0952，2026-12-04 09:54 MST）：基本面位置另列最近两期已公告的归母净利润原值。
PROFIT_KEY = "financials.net_profit"
PROFIT_PERIODS = 2
_REPORT_PERIOD_LABELS = {
    ReportPeriod.Q1: "一季报",
    ReportPeriod.H1: "半年报",
    ReportPeriod.Q3: "三季报",
    ReportPeriod.FY: "年报",
}


def canonical(value: Any) -> str:  # noqa: ANN401
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def digest(value: Any) -> str:  # noqa: ANN401
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def missing(
    key: str, issue: str = "source_unavailable", reason: str = "no_source"
) -> dict[str, str]:
    return {"key": key, "reason": reason, "message": "六维事实缺口：" + issue}


def catalog(conn: Connection) -> dict[str, Any]:
    return {
        r.feature_key: dict(r._mapping)
        for r in conn.execute(
            select(feature_catalog).where(
                feature_catalog.c.feature_key.in_([k for keys in GROUPS.values() for k in keys])
            )
        )
    }


def _daily_amount_basis(
    conn: Connection,
    owner: uuid.UUID,
    code: str,
    day: dt.date,
    now: dt.datetime,
    seen: dt.datetime,
    amount: Decimal,
    *,
    post_close_bar_recovery: bool = False,
) -> tuple[bool, dict[str, str]]:
    """Bind an owned frame observation to its normalized source row at generation."""
    from app.marketdata.daily_snapshot import active_licence_id, same_day_bar_cutoff

    bar = effective_daily_bars(conn, seen).c
    active = active_licence_id(conn, owner, now)
    source = conn.execute(
        select(bar.source).where(
            bar.code == code,
            bar.trade_date == day,
            bar.adj_type == "none",
            bar.fetched_at == seen,
            bar.amount == amount,
            bar.is_suspended.is_(False),
            bar.close > 0,
            or_(
                and_(bar.source == "fake", bar.source_licence_id.is_(None)),
                and_(
                    bar.source == "mairui",
                    bar.source_licence_id.is_not(None),
                    bar.source_licence_id == active,
                ),
            ),
        )
    ).scalar_one_or_none()
    if source != "mairui":
        return source == "fake", {}
    # This identifies the normalized observation used for display (daily-bars-source §1).
    basis = {
        "source": source,
        "field": "market.daily_bars.amount",
        "trade_date": day.isoformat(),
        "first_seen_at": seen.isoformat(),
    }
    if active is not None and amount.is_finite() and amount >= 0:
        bar_cutoff = same_day_bar_cutoff(day, now, post_close_bar_recovery=post_close_bar_recovery)
        scope = load_amount_unit(bar_cutoff)
        proof = proved_amount_unit(conn, scope, owner, active, code, day, seen, as_of=bar_cutoff)
        if proof is not None:
            basis.update(proof.unit.basis())
            basis["receipt_completed_at"] = proof.completed_at.isoformat()
    return True, basis


def load_inputs(
    conn: Connection,
    owner: uuid.UUID,
    code: str,
    day: dt.date,
    now: dt.datetime,
    registry: dict[str, Any] | None = None,
    *,
    post_close_bar_recovery: bool = False,
) -> dict[str, Any]:
    cutoff = min(now, dt.datetime.combine(day, dt.time.max, BEIJING))
    if registry is None:
        registry = catalog(conn)
    from app.marketdata.daily_snapshot import (
        FINAL_AFTER,
        OWNED_VERSION,
        active_licence_id,
        adjustment_context,
        report_bar_cutoff,
        same_day_bar_cutoff,
    )

    standard_cutoff = report_bar_cutoff(day, now)
    bar_cutoff = same_day_bar_cutoff(day, now, post_close_bar_recovery=post_close_bar_recovery)
    sources = []
    suspended_today = False
    raw, factors, scalars, sessions = None, [], [], []
    valuation_licence = None
    unpriced_source, unpriced_scalars = None, []
    # Kept apart from the price source: the same-day owned row whose context classifies a
    # missing adjustment. A row that does not carry this code never ends the search for the
    # code's own source.
    selected, context, invalid_context = None, None, False
    accepted = (VERSION, OWNED_VERSION)
    for row in conn.execute(
        select(data_snapshots)
        .where(
            data_snapshots.c.user_id == owner,
            data_snapshots.c.purpose == "report",
            data_snapshots.c.created_at <= now,
            data_snapshots.c["items"]["schema_version"].astext.in_(accepted),
        )
        .order_by(data_snapshots.c.created_at.desc(), data_snapshots.c.id.desc())
    ):
        body = row._mapping["items"]
        schema = body.get("schema_version")
        if schema not in accepted:
            continue
        if schema == OWNED_VERSION and body.get("trade_date") != day.isoformat():
            continue
        if digest(body) != row.hash:
            raise ValueError("owned_source_hash_conflict")
        raw = next((i for i in body["instruments"] if i["security_code"] == code), None)
        if schema == OWNED_VERSION and raw is None and unpriced_source is None:
            unpriced_scalars = body.get("unpriced_valuations", {}).get(code, [])
            if unpriced_scalars:
                unpriced_source = row._mapping
        if schema == OWNED_VERSION and (raw is not None or selected is None):
            # The row on display classifies the gap; without one, the newest owned row of
            # the day does.
            selected, context, invalid_context = row._mapping, None, False
            try:
                context = adjustment_context(selected, owner, day)
            except (KeyError, TypeError, ValueError):
                invalid_context = True
        if raw is not None:
            suspended_today = schema == OWNED_VERSION and any(
                gap.get("trade_date") == day.isoformat()
                and gap.get("reason") == GapReason.SUSPENDED.value
                for gap in raw.get("gaps", [])
            )
            factors, scalars, sessions = (
                raw.get("factors", []),
                raw.get("scalars", []),
                body["sessions"],
            )
            if schema == OWNED_VERSION:
                from app.reports.adjustments import frozen_factors

                if (
                    context is not None and context.licence_id is not None and any(
                        scalar.get("feature_key") in VALUATION_KEYS for scalar in scalars
                    ) and active_licence_id(conn, owner, now) == context.licence_id
                ):
                    valuation_licence = str(context.licence_id)
                factors = [] if invalid_context else frozen_factors(
                    conn, owner, code, day, now, raw,
                    allowed_ids=context.eligible_ids if context else None,
                    eval_cutoff=context.cutoff if context else None,
                )
            sources.append({"kind": schema, "id": str(row.id), "hash": row.hash})
            break
    if unpriced_source is not None:
        # The newer report supplies the valuation facts, even if price lookup found an older row.
        scalars = [item for item in scalars if item.get("feature_key") not in VALUATION_KEYS]
        scalars.extend(
            item for item in unpriced_scalars
            if item.get("feature_key") in VALUATION_KEYS - PRICE_VALUATION_KEYS
        )
        valuation_licence = None
        try:
            unpriced_context = adjustment_context(unpriced_source, owner, day)
        except (KeyError, TypeError, ValueError):
            unpriced_context = None
        if (
            unpriced_context is not None and unpriced_context.licence_id is not None
            and active_licence_id(conn, owner, now) == unpriced_context.licence_id
        ):
            valuation_licence = str(unpriced_context.licence_id)
        sources.append({
            "kind": OWNED_VERSION,
            "id": str(unpriced_source["id"]),
            "hash": unpriced_source["hash"],
        })
    instrument = raw
    no_owned_source = raw is None
    if raw is None:
        # Global market rows carry no licence/owner binding. Never use another
        # user's observations to fill this owner's report; only public calendar
        # and catalog metadata may be shared. Production owned adapter is pending.
        raw = {"bars": [], "price_unit": None, "amount_unit": None}
    # Daily completion is not a wall-clock estimate: both final flag and actual
    # acquisition at/after documented 17:10 are required. No previous close fill.
    raw = dict(
        raw,
        bars=[
            r
            for r in raw["bars"]
            if r.get("is_final") is True
            and instant(r.get("final_fetched_at", r["first_seen_at"])) <= cutoff
            and (
                not post_close_bar_recovery or r["trade_date"] == str(day)
                or instant(r.get("final_fetched_at", r["first_seen_at"])) <= standard_cutoff
            )
            and instant(r.get("final_fetched_at", r["first_seen_at"]))
            >= dt.datetime.combine(dt.date.fromisoformat(r["trade_date"]), FINAL_AFTER, BEIJING)
        ],
    )
    frame = None
    frame_error = False
    amount_basis: dict[str, str] = {}
    try:
        frame = (
            {"features": {}, "series": {"f.close_qfq": []}, "data_as_of": None, "visible_dates": []}
            if no_owned_source
            else prepare(raw, sessions, as_of=cutoff, factors=factors, registry=registry)
        )
        amount = frame["features"].get("f.amount")
        if amount is not None and frame["visible_dates"] and frame["visible_dates"][-1] == str(day):
            observation = next(r for r in raw["bars"] if r["trade_date"] == str(day))
            seen = instant(observation.get("final_fetched_at", observation["first_seen_at"]))
            visible = seen <= bar_cutoff
            if visible and sources[0]["kind"] == OWNED_VERSION:
                visible, amount_basis = _daily_amount_basis(
                    conn, owner, code, day, now, seen, amount,
                    post_close_bar_recovery=post_close_bar_recovery,
                )
            if not visible or (seen > standard_cutoff and amount_basis.get("source") != "mairui"):
                frame["features"]["f.amount"] = None
        closes = frame["series"]["f.close_qfq"]
        # Mapping explicitly excludes the flat-series RSI; do not alter card votes.
        if closes and all(v is not None and v == closes[0] for v in closes):
            frame["features"]["f.rsi14"] = None
    except (ValueError, KeyError, TypeError, ArithmeticError):
        frame_error = True
    adjust_gap = None
    if frame is not None and not frame_error and (selected is not None or no_owned_source) and not (
        frame["visible_dates"] and frame["visible_dates"][-1] == str(day)
        and frame["features"].get("f.close_qfq") is not None
    ):
        if invalid_context:
            adjust_gap = adjustment_gaps.NOT_RUN
        else:
            from_selected = (
                instrument is not None and selected is not None
                and sources[0]["id"] == str(selected["id"])
            )
            adjust_gap = adjustment_gaps.classify(
                conn, owner, code, day, now, snapshot=selected, context=context, raw=instrument,
                factors_found=bool(factors), in_snapshot=from_selected,
            )
    return {
        "cutoff": standard_cutoff if post_close_bar_recovery else cutoff,
        "financial_cutoff": standard_cutoff,
        "bar_cutoff": bar_cutoff,
        "post_close_bar_recovery": post_close_bar_recovery,
        "valuation_licence": valuation_licence,
        "owner": owner,
        "suspended_today": suspended_today,
        "registry": registry,
        "raw": raw,
        "frame": frame,
        "frame_error": frame_error,
        "amount_basis": amount_basis,
        "adjust_gap": adjust_gap,
        "scalars": scalars,
        "cached": None,
        "sources": sources,
        "day": day,
        "now": now,
        "code": code,
    }


def financial_pit(conn: Connection, basis: dict[str, Any], cutoff: dt.datetime) -> bool:
    """Verify the supplied normalized calculation's provenance, not invent a formula."""
    required = {
        "period",
        "plrq",
        "versions",
        "pit_basis",
        "calc_version",
        "first_seen_at",
        "available_from",
    }
    if not required <= basis.keys() or not all(basis[k] for k in required):
        return False
    period, plrq = dt.date.fromisoformat(basis["period"]), dt.date.fromisoformat(basis["plrq"])
    if plrq <= period:
        return False
    rows = list(
        conn.execute(
            select(trading_calendar.c.date, trading_calendar.c.is_open)
            .where(
                trading_calendar.c.date >= plrq,
                trading_calendar.c.date <= cutoff.astimezone(BEIJING).date(),
            )
            .order_by(trading_calendar.c.date)
        )
    )
    if not rows or rows[0].date != plrq:
        return False
    next_day = next((r.date for r in rows if r.date > plrq and r.is_open), None)
    if next_day is None or any(
        rows[i].date != rows[0].date + dt.timedelta(days=i) for i in range(len(rows))
    ):
        return False
    minimum = dt.datetime.combine(next_day, dt.time(9, 30), BEIJING)
    return (
        minimum <= instant(basis["available_from"]) <= cutoff
        and instant(basis["first_seen_at"]) <= cutoff
    )


def _valuation_pit(
    conn: Connection, data: dict[str, Any], key: str, row: dict[str, Any], basis: dict[str, Any],
) -> bool:
    day = data["day"]
    cutoff = data.get("financial_cutoff", data["cutoff"])
    tags = basis.get("pit_basis")
    versions = basis.get("versions")
    if (
        row.get("date") != str(day)
        or basis.get("calc_version") != CALC_VERSION
        or not isinstance(tags, list) or not tags
        or not all(isinstance(tag, str) and tag for tag in tags)
        or not isinstance(versions, list) or not versions
        or not data.get("valuation_licence")
    ):
        return False
    try:
        for version in versions:
            identifier(version)
        financial = instant(basis["financial_available_from"])
        aggregate = instant(basis["available_from"])
        capital_at = basis.get("capital_available_from")
        capital = instant(capital_at) if capital_at is not None else financial
        if aggregate != max(financial, capital) or aggregate > cutoff:
            return False
        if key == PE and financial > dt.datetime.combine(day, dt.time(9, 30), BEIJING):
            return False
        if not financial_pit(conn, basis, cutoff):
            return False
        price_at = basis.get("price_available_from")
        if price_at is None:
            return instant(row["available_at"]) == aggregate and (
                key not in PRICE_VALUATION_KEYS or row["value"] is None
            )
        price = instant(price_at)
        if (
            key not in PRICE_VALUATION_KEYS
            or basis.get("price_date") != str(day)
            or basis.get("price_licence_id") != data["valuation_licence"]
            or price > data.get("bar_cutoff", cutoff)
            or (price > cutoff and not data.get("post_close_bar_recovery"))
            or instant(row["available_at"]) != max(price, aggregate)
        ):
            return False
        return any(
            bar.get("trade_date") == str(day) and bar.get("is_final") is True
            and instant(bar.get("final_fetched_at", bar["first_seen_at"])) == price
            and bar.get("close") is not None
            and Decimal(str(bar["close"])) == Decimal(basis["close_raw"])
            for bar in data.get("raw", {}).get("bars", [])
        )
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return False


def scalar(
    conn: Connection, data: dict[str, Any], key: str
) -> tuple[Any, str | None, dt.datetime | None, list[dict[str, str]], dict[str, Any]]:
    cutoff, day, registry = data["cutoff"], data["day"], data["registry"]
    # Only the archive builder supplies these observations, never a self-declared scalar.
    observation = data.get("limit_facts", {}).get(key)
    if observation is not None:
        gaps = [missing(key, observation.message)] if observation.message else []
        return (
            observation.value, "count" if key == "f.limit_up_count_20d" else "bool",
            observation.cutoff if observation.value is not None else None, gaps, observation.basis,
        )
    if key == "f.limit_up_count_20d":
        issue = "近20个交易日的有效日线和逐日涨停价尚未核实，无法统计收盘涨停次数"
        return None, None, None, [missing(key, issue)], {}
    if key in {"f.is_limit_up_close", "f.is_limit_down_close"}:
        side = "涨停" if key == "f.is_limit_up_close" else "跌停"
        issue = f"当日收盘价与适用的{side}价尚未核对，无法确认收盘是否{side}"
        return None, None, None, [missing(key, issue)], {}
    if key == "f.sw_l1":
        from app.marketdata import sw_l1
        from app.marketdata.daily_snapshot import report_bar_cutoff

        try:
            with conn.begin_nested():
                industry = sw_l1.observation(
                    conn, data["owner"], data["code"], data["now"],
                    report_bar_cutoff(day, data["now"]),
                )
        except (KeyError, TypeError, ValueError, ArithmeticError, SQLAlchemyError):
            industry = {"value": None, "gap": sw_l1.INVALID}
        data["sw_l1"] = industry
        if industry["value"] is None:
            return None, None, None, [missing(key, industry["gap"])], industry
        return industry["value"], "code", instant(industry["effective_from"]), [], industry
    if key == "f.main_net_20d":
        from app.reports.fund_flow_observation import report_flow

        value, at, proof = report_flow(conn, data["owner"], data["code"], day, cutoff)
        return value, "pending", at, [missing(key, str(proof["issue"]))], proof
    if key == ANNOUNCEMENT_RISK:
        from app.marketdata.owned_announcements import observation as announcement_observation

        receipt = announcement_observation(conn, data["owner"], data["code"], day, cutoff)
        issues = [missing(key, receipt["gap"])] if "gap" in receipt else []
        return receipt["count"], "条", instant(receipt["cutoff"]), issues, receipt
    if key == "f.ind_rs20":
        return None, None, None, [missing(key, "unit_identity_or_frozen_producer_unverified")], {}
    entry = registry.get(key)
    candidates = []
    for r in data["scalars"]:
        if r["feature_key"] != key:
            continue
        candidate_cutoff = cutoff
        if key in VALUATION_KEYS:
            candidate_cutoff = data.get("financial_cutoff", cutoff)
            if (
                key in PRICE_VALUATION_KEYS and data.get("post_close_bar_recovery")
                and r.get("date") == str(day)
            ):
                candidate_cutoff = data.get("bar_cutoff", candidate_cutoff)
        if (
            instant(r["available_at"]) <= candidate_cutoff
            and r.get("date", str(day)) <= str(day)
        ):
            candidates.append(r)
    candidates.sort(key=lambda r: instant(r["available_at"]), reverse=True)
    if not candidates or entry is None or entry["unit"] is None:
        return None, None, None, [missing(key)], {}
    row = candidates[0]
    basis = row.get("basis", {})
    if row["unit"] != entry["unit"]:
        raise ValueError("scalar_unit_mismatch")
    if key in VALUATION_KEYS:
        valid = _valuation_pit(conn, data, key, row, basis)
    else:
        valid = key not in GROUPS["fundamental"] or financial_pit(conn, basis, cutoff)
    if not valid:
        return None, row["unit"], None, [missing(key, "financial_pit_receipt_unavailable")], basis
    if key not in GROUPS["fundamental"] and row.get("date") != str(day):
        return None, row["unit"], None, [missing(key, "no_current_session_value")], basis
    value = row["value"]
    if basis.get("null_reason"):
        return None, row["unit"], None, [missing(key, "upstream_null_reason")], basis
    if value is None:
        return None, row["unit"], None, [missing(key)], basis
    if key in {"f.market_regime", "f.market_regime_idx"}:
        if value not in {v.value for v in MarketRegime}:
            raise ValueError("invalid_regime_enum")
    else:
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError("invalid_numeric_feature")
    gaps = [missing(key, "source_verification_pending")] if basis.get("verify_pending") else []
    if row.get("data_status") == "stale":
        gaps.append(missing(key, "upstream_marked_stale"))
    at = instant(row["available_at"])
    if key in GROUPS["fundamental"]:
        at = max(at, instant(basis["available_from"]), instant(basis["first_seen_at"]))
    return value, row["unit"], at, gaps, basis


def reported_profits(
    conn: Connection, data: dict[str, Any], code: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dt.datetime], list[dict[str, str]]]:
    """List the owner's latest announced parent net profits as raw values.

    Each value keeps its own report period, unit, disclosure and availability, and the cutoff
    shared by the set is named next to them. The source states no issuer, accounting basis or
    restatement evidence, so the values are listed apart and never compared here; the
    year-on-year feature keeps its own gap. A failure of this listing leaves the rest of the
    dimension untouched.
    """
    owner = data.get("owner")
    if owner is None:
        return [], [], [], []
    from app.marketdata import owned_readers

    try:
        with conn.begin_nested():
            read = owned_readers.read_financials(
                conn,
                owned_readers.ReadScope.for_owner(conn, owner, data["now"]),
                (code,),
                as_of=data["cutoff"],
                window=owned_readers.FinancialWindow(limit=PROFIT_PERIODS),
            )
    except (ValueError, KeyError, TypeError, ArithmeticError, SQLAlchemyError, AppError):
        return [], [], [], [missing(PROFIT_KEY, "financial_versions_unreadable", "upstream_error")]
    facts, proof, stamps = [], [], []
    for item in read[code].items:
        if item.net_profit is None or item.evidence is None or item.announce_date is None:
            continue
        period = item.period_end.isoformat()
        available = item.evidence.available_at
        identifier = code + ":financials:" + period
        proof.append(
            Evidence(
                id=identifier,
                key=f"financials.{period}.net_profit",
                value=str(item.net_profit),
                unit="yuan",
                provider=DataProvider.MAIRUI,
                endpoint=None,  # the formal GET names no endpoint template either
                data_as_of=available,
                fetched_at=item.evidence.first_seen_at,
                epistemic_type=EpistemicType.FACT,
            ).model_dump(mode="json")
        )
        facts.append(
            {
                "text": (
                    f"归母净利润（年初至报告期末累计）：{_REPORT_PERIOD_LABELS[item.report_period]}"
                    f" {period} = {item.net_profit} 元；公告 {item.announce_date.isoformat()}"
                    f"，可用 {available.isoformat()}；集合截点 {data['cutoff'].isoformat()}"
                ),
                "expr": None,
                "evidence_ids": [identifier],
            }
        )
        stamps.append(available)
    return facts, proof, stamps, []


def collect(
    conn: Connection, data: dict[str, Any], dimension: str,
    *,
    index_signal: IndexRegime | None = None,
    regime_signal: MarketRegimeResult | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    code, day = data["code"], data["day"]
    evidence, facts, refs, gaps, basis_by_key, stamps = [], [], [], [], {}, []
    for key in GROUPS[dimension]:
        basis: dict[str, Any] = {}
        unit: str | None
        amount_verified = False
        index_proof = None
        regime_proof = None
        if key == INDEX_REGIME and index_signal is not None:
            value, unit, at = index_signal.value, "enum", index_signal.available_at
            basis = index_signal.basis()
            local_gaps = [missing(key, index_signal.gap)] if index_signal.gap else []
            if value is not None:
                index_proof = index_signal.evidence(code + ":dimension")
        elif key == MARKET_REGIME and regime_signal is not None:
            value, unit, at = regime_signal.regime, "enum", regime_signal.available_at
            basis = regime_signal.dimension_basis()
            local_gaps = (
                [missing(key, regime_signal.gap_message)] if regime_signal.gap_message else []
            )
            if value is not None:
                regime_proof = regime_signal.evidence(code + ":dimension")
        elif key in {"f.close_qfq", "f.high_qfq", "f.low_qfq", "f.rsi14", "f.amount"}:
            if data["frame_error"]:
                raise ValueError("daily_frame_invalid")
            frame = data["frame"]
            value = (
                frame["features"].get(key)
                if frame["visible_dates"] and frame["visible_dates"][-1] == str(day)
                else None
            )
            unit = data["registry"].get(key, {}).get("unit")
            if unit is None and key != "f.rsi14":
                unit = data["raw"].get("amount_unit" if key == "f.amount" else "price_unit")
            at = frame["data_as_of"] if value is not None else None
            issue = data.get("adjust_gap") if key != "f.amount" else None
            local_gaps = (
                [] if value is not None else [missing(key, issue or "missing_input_or_warmup")]
            )
            if key == "f.amount" and value is not None and data.get("amount_basis"):
                basis = data["amount_basis"]
                unit = data["raw"]["amount_unit"]
                at = instant(basis["first_seen_at"])
            amount_verified = key == "f.amount" and "unit_verified_at" in basis
            if amount_verified:
                unit = "CNY"
            if key != "f.rsi14" and value is not None and not amount_verified:
                local_gaps.append(missing(key, "documented_unit_scope_pending_live_verification"))
        else:
            value, unit, at, local_gaps, basis = scalar(conn, data, key)
        limit_verified = value is not None and key in data.get("limit_facts", {})
        if index_proof is not None:
            proof = index_proof
        elif regime_proof is not None:
            proof = regime_proof
        else:
            # Null evidence describes a missing-source assessment.
            assessment = dt.datetime.combine(day, dt.time.min, BEIJING)
            proof = Evidence(
                id=code + ":dimension:" + key,
                key=key,
                value=None if value is None else str(value),
                unit=unit,
                provider=DataProvider.MAIRUI if amount_verified else DataProvider.SYSTEM,
                endpoint=(
                    "reports:verified-close-limits:" if limit_verified else "reports:cached-facts:"
                ) + code,
                data_as_of=at or assessment,
                fetched_at=(
                    instant(basis["fetched_at"])
                    if key == "f.sw_l1" and value is not None else at or assessment
                ),
                epistemic_type=(
                    EpistemicType.FACT if amount_verified or limit_verified else
                    EpistemicType.ESTIMATE if value is not None else EpistemicType.HYPOTHESIS
                ),
            )
        identifier = proof.id
        evidence.append(proof.model_dump(mode="json"))
        refs.append(
            {
                "feature_key": key,
                "status": data["registry"].get(key, {}).get("status"),
                "evidence_ids": [identifier],
            }
        )
        if value is not None:
            reading = key + " = " + str(value)
            if key == "f.sw_l1":
                reading = f"申万一级行业：{basis['name']}（{value}）"
            if index_proof is not None and index_signal is not None:
                reading = index_signal.text
            elif regime_proof is not None and regime_signal is not None:
                reading = regime_signal.text
            facts.append({"text": reading, "expr": None, "evidence_ids": [identifier]})
            if at is not None:
                stamps.append(at)
        gaps.extend(local_gaps)
        if basis:
            basis_by_key[key] = basis
    if dimension == "news":
        for row in data.get("raw", {}).get("announcements", []):
            published, first_seen = instant(row["published_at"]), instant(row["first_seen_at"])
            if max(published, first_seen) > data["cutoff"]:
                continue
            link = row.get("url")
            if (
                not link
                or urlsplit(link).scheme not in {"http", "https"}
                or urlsplit(link).username
            ):
                continue
            identifier = code + ":announcement:" + str(row.get("id", digest(row)))
            evidence.append(
                Evidence(
                    id=identifier,
                    key="announcement.title",
                    value=row["title"],
                    unit=None,
                    provider=DataProvider.SYSTEM,
                    endpoint=link,
                    data_as_of=published,
                    fetched_at=first_seen,
                    epistemic_type=EpistemicType.FACT,
                ).model_dump(mode="json")
            )
            facts.append(
                {
                    "text": "公告标题：" + row["title"] + "；原文：" + link,
                    "expr": None,
                    "evidence_ids": [identifier],
                }
            )
            stamps.append(max(published, first_seen))
    if dimension == "fundamental":
        listed, listed_proof, listed_at, local_gaps = reported_profits(conn, data, code)
        evidence.extend(listed_proof)
        facts.extend(listed)
        stamps.extend(listed_at)
        gaps.extend(local_gaps)
    result = DailyDimensionAnalysis.model_validate(
        {
            "dimension": dimension,
            "facts": facts,
            "feature_refs": refs,
            "data_status": "unavailable"
            if not facts
            else "stale"
            if any(g["message"].endswith("upstream_marked_stale") for g in gaps)
            else "partial"
            if gaps
            else "fresh",
            "data_as_of": max(stamps) if stamps else None,
            "gaps": gaps,
        }
    ).model_dump(mode="json")
    return result, evidence, basis_by_key


def build(
    conn: Connection,
    owner: uuid.UUID,
    account: uuid.UUID | None,
    code: str,
    day: dt.date,
    now: dt.datetime,
) -> tuple[uuid.UUID, list[dict[str, Any]], list[dict[str, Any]]]:
    """Build the analysis snapshot, dimensions, and evidence."""
    snapshot, groups, evidence, _ = build_with_suspension(conn, owner, account, code, day, now)
    return snapshot, groups, evidence


def build_with_suspension(
    conn: Connection,
    owner: uuid.UUID,
    account: uuid.UUID | None,
    code: str,
    day: dt.date,
    now: dt.datetime,
    *,
    fund_flow_summary: dict[str, Any] | None = None,
    index_signal: IndexRegime | None = None,
    regime_signal: MarketRegimeResult | None = None,
    limit_facts: dict[str, LimitObservation] | None = None,
    post_close_bar_recovery: bool = False,
    sw_l1_summary: dict[str, Any] | None = None,
    announcements: dict[str, Any] | None = None,
) -> tuple[uuid.UUID, list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Also report whether the selected owned inputs confirm suspension for the day."""
    if (
        account is not None
        and conn.execute(
            select(accounts.c.id).where(accounts.c.id == account, accounts.c.user_id == owner)
        ).scalar_one_or_none()
        is None
    ):
        raise AppError(ErrorCode.NOT_FOUND)
    registry = catalog(conn)
    load_error = None
    try:
        with conn.begin_nested():
            data = load_inputs(
                conn, owner, code, day, now, registry=registry,
                **({"post_close_bar_recovery": True} if post_close_bar_recovery else {}),
            )
    except (ValueError, KeyError, TypeError, ArithmeticError, SQLAlchemyError) as exc:
        load_error = type(exc).__name__
        data = {
            "code": code,
            "day": day,
            "now": now,
            "owner": owner,
            "cutoff": min(now, dt.datetime.combine(day, dt.time.max, BEIJING)),
            "registry": registry,
            "frame_error": True,
            "frame": None,
            "scalars": [],
            "cached": None,
            "sources": [],
        }
    data["limit_facts"] = limit_facts or {}
    if sw_l1_summary is not None:
        sw_l1_summary[code] = {"value": None, "gap": "sw_l1_proof_invalid"}
    dimensions, evidence, bases = [], [], {}
    for dimension in GROUPS:
        try:
            with conn.begin_nested():
                result, proof, basis = collect(
                    conn, data, dimension,
                    index_signal=index_signal, regime_signal=regime_signal,
                )
            if dimension == "sector_market" and sw_l1_summary is not None and "sw_l1" in data:
                sw_l1_summary[code] = data["sw_l1"]
        except (ValueError, KeyError, TypeError, ArithmeticError, SQLAlchemyError) as exc:
            result = {
                "dimension": dimension,
                "facts": [],
                "feature_refs": [
                    {
                        "feature_key": key,
                        "status": data["registry"].get(key, {}).get("status"),
                        "evidence_ids": [],
                    }
                    for key in GROUPS[dimension]
                ],
                "data_status": "unavailable",
                "data_as_of": None,
                "gaps": [missing(dimension, type(exc).__name__, "upstream_error")],
            }
            proof, basis = [], {}
            for ref in result["feature_refs"]:
                identifier = code + ":dimension:" + ref["feature_key"]
                at = dt.datetime.combine(day, dt.time.min, BEIJING)
                proof.append(
                    Evidence(
                        id=identifier,
                        key=ref["feature_key"],
                        value=None,
                        unit=None,
                        provider=DataProvider.SYSTEM,
                        endpoint="reports:missing-source",
                        data_as_of=at,
                        fetched_at=at,
                        epistemic_type=EpistemicType.HYPOTHESIS,
                    ).model_dump(mode="json")
                )
                ref["evidence_ids"] = [identifier]
        if load_error:
            result["gaps"].append(missing("source_snapshot", load_error, "upstream_error"))
            if result["data_status"] == "fresh":
                result["data_status"] = "partial"
        dimensions.append(result)
        evidence.extend(proof)
        bases[dimension] = basis
        if dimension == "capital" and fund_flow_summary is not None and "f.main_net_20d" in basis:
            fund_flow_summary[code] = basis["f.main_net_20d"]
        if announcements is not None and dimension == "news":
            announcements[code] = basis.get(
                ANNOUNCEMENT_RISK, {"count": None, "gap": "announcement_source_error"}
            )
    body = {
        "schema_version": SCHEMA,
        "mapping_version": "P2N-01/7.11.1",
        "algorithm_version": "p2n04-fact-coverage-v1",
        "feature_set_version": FEATURE_SET_VERSION,
        "catalog_fingerprint": digest(
            {
                k: {"status": v["status"], "unit": v["unit"], "source": v["source"]}
                for k, v in data["registry"].items()
            }
        ),
        "user_id": str(owner),
        "account_id": str(account) if account else None,
        "security_code": code,
        "date": str(day),
        "dimensions": dimensions,
        "evidence": evidence,
        "basis": bases,
        "sources": data["sources"],
    }
    fingerprint = digest(body)
    identifier = uuid.uuid5(uuid.NAMESPACE_URL, "p2n04:" + fingerprint)
    prior = conn.execute(select(data_snapshots).where(data_snapshots.c.id == identifier)).first()
    if prior is None:
        conn.execute(
            insert(data_snapshots).values(
                id=identifier,
                user_id=owner,
                purpose="report",
                hash=fingerprint,
                items=json.loads(canonical(body)),
                created_at=now,
            )
        )
    elif (
        prior.user_id != owner
        or prior.hash != fingerprint
        or digest(prior._mapping["items"]) != fingerprint
    ):
        raise ValueError("analysis_snapshot_hash_or_owner_conflict")
    return identifier, dimensions, evidence, data.get("suspended_today") is True
