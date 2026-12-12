"""Read-only F24/F25 market regime derivation (8080-3C3D-G1, display-only, unverified params).

Parameter provenance (plan-g1-ai4.md v2):
- Martin Zweig, *Winning on Wall Street* (1986); StockCharts Breadth Thrust / TeleChart T2103
  traceability only. A-share denominator includes flat stocks, 20-day SMA, 2-day confirmation:
  thresholds 0.5 / 0.4 are display-only examples (参数未验证｜仅供展示).
- Engineering coverage guard: SH and SZ each independently require a complete non-empty
  listed-stock universe and ``100 * valid >= 95 * universe``
  (工程覆盖保护门槛（95%，参数未验证）).
- F24 window: fixed latest 20 open trading days with ``>= 15`` valid days (feature_spec.md §F24).
- Historical daily bars are read through a single wrapper ``final_history_bar_clause``
  delegating to ``daily_finality.final_daily_bar_clause`` (decoupled from N11a; N11b switches
  this single hook).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any

from sqlalchemy import ColumnElement, Connection, select

from app.config import get_settings
from app.db.tables.market import (
    daily_bars,
    quotes_snapshot,
    securities,
    security_listing_status_history,
)
from app.db.tables.ops import ingest_request_log
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause
from app.marketdata.index_bars import SOURCE as INDEX_SOURCE
from app.marketdata.index_bars import final_at as index_final_at
from app.reports import index_regime
from app.schemas.enums import DataProvider, EpistemicType, MarketRegime
from app.signals.models import Evidence

FEATURE = "f.market_regime"
ALGO_VERSION = "g1-market-regime-v1"
DISPLAY_NOTICE = "参数未验证｜仅供展示"
COVERAGE_NOTICE = "工程覆盖保护门槛（95%，参数未验证）"
EX_RIGHTS_NOTE = "除权日按源前收（V2口径未核）"
FULL_MARKET_ENDPOINT = "mairui.ssjy_all"
UP_THRESHOLD = Decimal("0.5")
DOWN_THRESHOLD = Decimal("0.4")
COVERAGE_PCT = 95
BREADTH_WINDOW = 20
BREADTH_MIN_VALID = 15
INDEX_MA20_WINDOW = 20
INDEX_MA60_WINDOW = 60
INDEX_MA60_MIN_VALID = 45
CONFIRM_DAYS = 2
_SNAPSHOT_CLOSE_TIME = dt.time(15, 5)
_MARKET_CLOSE_TIME = dt.time(15, 0)
LABELS = {
    MarketRegime.UPTREND: "上行",
    MarketRegime.RANGE: "震荡",
    MarketRegime.DOWNTREND: "下行",
}


@dataclass(frozen=True)
class BreadthDay:
    trade_date: dt.date
    sh_valid: int
    sh_total: int
    sz_valid: int
    sz_total: int
    advancing: int
    value: Decimal | Fraction | None
    source: str
    available_at: dt.datetime | None
    issue: str | None = None
    sh_complete: bool = True
    sz_complete: bool = True

    @property
    def ratio(self) -> Fraction | None:
        valid = self.sh_valid + self.sz_valid
        if self.value is None or not 0 <= self.advancing <= valid or not valid:
            return None
        return Fraction(self.advancing, valid)


@dataclass(frozen=True)
class MarketRegimeResult:
    regime: MarketRegime | None
    position_range: tuple[Decimal, Decimal] | None
    available_at: dt.datetime | None
    gap_message: str | None
    summary_meta: dict[str, Any]
    received_at: dt.datetime | None = None
    input_hash: str = ""

    @property
    def text(self) -> str:
        if self.regime is None or self.position_range is None:
            raise ValueError("missing_market_regime")
        lo, hi = self.position_range
        sma20 = self.summary_meta.get("breadth_sma20") or "—"
        b_valid = self.summary_meta.get("breadth_window_valid", 0)
        i_valid = self.summary_meta.get("index_ma60_valid", 0)
        return (
            f"大盘环境（F25，{DISPLAY_NOTICE}）：{LABELS[self.regime]}，"
            f"参考仓位区间 {format(lo, 'f')}–{format(hi, 'f')}%；"
            f"近20开市日宽度均值 {sma20}（有效 {b_valid}/{BREADTH_WINDOW} 日，{COVERAGE_NOTICE}），"
            f"沪深300 60日均线有效 {i_valid}/{INDEX_MA60_WINDOW} 根（{EX_RIGHTS_NOTE}）。"
        )

    def evidence(self, namespace: str) -> Evidence:
        if self.regime is None or self.available_at is None or not self.input_hash:
            raise ValueError("missing_market_regime_evidence")
        return Evidence(
            id=f"{namespace}:{FEATURE}:{self.input_hash}",
            key=FEATURE,
            value=self.regime,
            unit="enum",
            provider=DataProvider.SYSTEM,
            endpoint=f"reports:market-regime:{ALGO_VERSION}",
            data_as_of=self.available_at,
            fetched_at=self.received_at or self.available_at,
            epistemic_type=EpistemicType.ESTIMATE,
        )

    def dimension_basis(self) -> dict[str, Any]:
        return {
            "algo_version": ALGO_VERSION,
            "display_notice": DISPLAY_NOTICE,
            "coverage_notice": COVERAGE_NOTICE,
            "unverified": True,
            "input_hash": self.input_hash,
            "index_ma60_valid": self.summary_meta.get("index_ma60_valid"),
            "breadth_window_valid": self.summary_meta.get("breadth_window_valid"),
            "issue": self.summary_meta.get("issue"),
        }


def final_history_bar_clause(
    trade_date_col: ColumnElement[dt.date], fetched_at_col: ColumnElement[dt.datetime],
) -> ColumnElement[bool]:
    """Single wrapper for historical final daily bars; N11b switches this hook."""
    return final_daily_bar_clause(trade_date_col, fetched_at_col)


def _canonical(value: Any) -> str:  # noqa: ANN401
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def _digest(value: Any) -> str:  # noqa: ANN401
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _decimal(value: object) -> Decimal | None:
    from app.marketdata.realtime_close import _number

    return _number(value)


def _positive(value: object) -> bool:
    number = _decimal(value)
    return number is not None and number > 0


def _same_time(raw: object, stamp: dt.datetime) -> bool:
    if raw is None:
        return True
    if not isinstance(raw, str):
        return False
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed == stamp


def _display_ratio(value: Fraction | None) -> str | None:
    if value is None:
        return None
    scaled = (20_000 * value.numerator + value.denominator) // (2 * value.denominator)
    return f"{scaled // 10000}.{scaled % 10000:04d}"


def _iso_utc(stamp: dt.datetime | None) -> str | None:
    return stamp.astimezone(dt.UTC).isoformat() if stamp is not None else None


def _base_meta(day: dt.date) -> dict[str, Any]:
    return {
        "algo_version": ALGO_VERSION,
        "display_notice": DISPLAY_NOTICE,
        "coverage_notice": COVERAGE_NOTICE,
        "thresholds": {
            "breadth_up": str(UP_THRESHOLD),
            "breadth_down": str(DOWN_THRESHOLD),
            "confirm_days": CONFIRM_DAYS,
            "breadth_window": BREADTH_WINDOW,
            "breadth_min_valid": BREADTH_MIN_VALID,
            "index_ma20_window": INDEX_MA20_WINDOW,
            "index_ma60_window": INDEX_MA60_WINDOW,
            "index_ma60_min_valid": INDEX_MA60_MIN_VALID,
            "coverage_pct": COVERAGE_PCT,
            "unverified": True,
        },
        "sources": {
            "index": INDEX_SOURCE,
            "index_code": index_regime.BENCHMARK,
            "today_breadth": f"quotes_snapshot:{FULL_MARKET_ENDPOINT}",
            "history_breadth": "daily_bars:mairui:none",
            "ex_rights_pre_close_note": EX_RIGHTS_NOTE,
        },
        "target_day": day.isoformat(),
    }


def _fail_result(
    day: dt.date,
    issue: str,
    message: str,
    extra_meta: Mapping[str, Any] | None = None,
) -> MarketRegimeResult:
    meta = {**_base_meta(day), **(extra_meta or {}), "regime": None, "issue": issue}
    return MarketRegimeResult(None, None, None, message, meta, None, _digest(meta))


def calendar_uncovered_result(day: dt.date) -> MarketRegimeResult:
    """Fail-closed result when trading_calendar lacks verifiable open-day proof."""
    return _fail_result(
        day,
        "calendar_uncovered",
        f"大盘环境（{DISPLAY_NOTICE}）：{day} 交易日历缺少可核开市证据",
    )


def _classify_raw(
    close: Decimal,
    closes20: Sequence[Decimal],
    closes60: Sequence[Decimal],
    bvals: Sequence[Fraction],
) -> MarketRegime:
    # Exact cross-multiplication avoids Decimal division rounding at threshold boundaries.
    n20, n60, nb = len(closes20), len(closes60), len(bvals)
    sum20 = sum(closes20, Decimal(0))
    sum60 = sum(closes60, Decimal(0))
    sum_b = sum(bvals, Fraction())
    if close * n60 > sum60 and sum20 * n60 > sum60 * n20 and sum_b > Fraction(UP_THRESHOLD) * nb:
        return MarketRegime.UPTREND
    if close * n60 < sum60 and sum20 * n60 < sum60 * n20 and sum_b < Fraction(DOWN_THRESHOLD) * nb:
        return MarketRegime.DOWNTREND
    return MarketRegime.RANGE


def confirm_regime_series(
    raw_series: Sequence[MarketRegime | None],
) -> MarketRegime | None:
    """Confirm regime via 2 consecutive identical states; single-day flip holds prior state.

    Missing evidence (``None``) breaks confirmation and clears prior state.
    """
    confirmed: MarketRegime | None = None
    prev_raw: MarketRegime | None = None
    for raw in raw_series:
        if raw is None:
            confirmed = None
            prev_raw = None
            continue
        if prev_raw is not None and raw == prev_raw:
            confirmed = raw
        prev_raw = raw
    return confirmed


def _regime_range(regime: MarketRegime | None) -> tuple[Decimal, Decimal] | None:
    if regime is None:
        return None
    ranges = get_settings().business.risk_controls.rc3_total_exposure.regime_ranges
    band = getattr(ranges, regime.value, None)
    if band is None:
        return None
    return (Decimal(str(band[0])), Decimal(str(band[1])))


def _coverage_ok(valid: int, total: int, complete: bool) -> bool:
    return complete and total > 0 and 100 * valid >= COVERAGE_PCT * total


@dataclass(frozen=True)
class _DailyUniverse:
    sh: frozenset[str]
    sz: frozenset[str]
    sh_complete: bool
    sz_complete: bool


def _listed_sh_sz_universes(
    conn: Connection, days: Sequence[dt.date], cutoff: dt.datetime,
) -> dict[dt.date, _DailyUniverse]:
    """Batch PIT SH/SZ listed stock universes for ``days`` (excludes BJ and non-stocks)."""
    if not days:
        return {}
    min_day, max_day = min(days), max(days)
    s = securities.c
    stock_rows = index_regime.projection_rows(
        conn,
        select(
            s.code,
            s.exchange,
            s.list_date,
            s.delist_date,
            s.listing_status,
            s.updated_at,
            s.master_as_of,
        ).where(s.type == "stock", s.exchange.in_(("SH", "SZ"))),
        require_complete=True,
    )
    h = security_listing_status_history.c
    hist_rows = index_regime.projection_rows(
        conn,
        select(h.code, h.listing_status, h.valid_from, h.valid_until, h.recorded_at).where(
            h.valid_from <= max_day,
            h.valid_until.is_(None) | (h.valid_until > min_day),
        ),
        require_complete=True,
    )
    hist_by_code: dict[str, list[Any]] = {}
    for hr in hist_rows:
        hist_by_code.setdefault(hr.code, []).append(hr)

    result: dict[dt.date, _DailyUniverse] = {}
    for day in days:
        sh: set[str] = set()
        sz: set[str] = set()
        sh_complete = sz_complete = True
        for row in stock_rows:
            ex = row.exchange
            matching = [
                hr
                for hr in hist_by_code.get(row.code, ())
                if hr.valid_from <= day and (hr.valid_until is None or hr.valid_until > day)
            ]
            if len(matching) > 1:
                if ex == "SH":
                    sh_complete = False
                else:
                    sz_complete = False
                continue
            hist = matching[0] if matching else None
            if (
                row.updated_at > cutoff
                or (row.master_as_of is not None and row.master_as_of > cutoff)
                or (hist is not None and hist.recorded_at > cutoff)
            ):
                if ex == "SH":
                    sh_complete = False
                else:
                    sz_complete = False
                continue
            if (row.list_date is not None and row.list_date > day) or (
                row.delist_date is not None and row.delist_date <= day
            ):
                continue
            status = hist.listing_status if hist is not None else row.listing_status
            if status in ("delisted", "delisting_period"):
                continue
            if status != "listed" or not row.code.endswith("." + ex):
                if ex == "SH":
                    sh_complete = False
                else:
                    sz_complete = False
                continue
            if ex == "SH":
                sh.add(row.code)
            else:
                sz.add(row.code)
        result[day] = _DailyUniverse(frozenset(sh), frozenset(sz), sh_complete, sz_complete)
    return result


def _breadth_from_history_batch(
    conn: Connection,
    licence: uuid.UUID,
    days: Sequence[dt.date],
    cutoff: dt.datetime,
    universes: Mapping[dt.date, _DailyUniverse],
) -> tuple[dict[dt.date, BreadthDay], set[str]]:
    """Read historical final mairui daily bars in one batch query and return prev-day closes."""
    if not days:
        return {}, set()
    b = daily_bars.c
    rows = index_regime.projection_rows(
        conn,
        select(b.trade_date, b.code, b.close, b.pre_close, b.volume, b.is_suspended, b.fetched_at)
        .where(
            b.trade_date.in_(days),
            b.adj_type == "none",
            b.source == "mairui",
            b.source_licence_id == licence,
            b.fetched_at <= cutoff,
            final_history_bar_clause(b.trade_date, b.fetched_at),
        )
        .order_by(b.trade_date.asc(), b.code.asc(), b.fetched_at.desc()),
        require_complete=True,
    )
    rows_by_day: dict[dt.date, list[Any]] = {d: [] for d in days}
    for r in rows:
        rows_by_day[r.trade_date].append(r)

    prev_open = days[-1]
    prev_closes: set[str] = set()
    out: dict[dt.date, BreadthDay] = {}
    for day in days:
        uni = universes[day]
        seen: set[str] = set()
        sh_valid = sz_valid = advancing = 0
        latest_at: dt.datetime | None = None
        for r in rows_by_day[day]:
            if r.code in seen:
                continue
            in_sh = r.code in uni.sh
            in_sz = r.code in uni.sz
            if not (in_sh or in_sz):
                continue
            seen.add(r.code)
            if r.is_suspended is not False:
                continue
            close = _decimal(r.close)
            if day == prev_open and close is not None and close > 0:
                prev_closes.add(r.code)
            pre_close = _decimal(r.pre_close)
            volume = _decimal(r.volume)
            if close is None or close <= 0 or pre_close is None or pre_close <= 0:
                continue
            if volume is None or volume <= 0:
                continue
            if in_sh:
                sh_valid += 1
            else:
                sz_valid += 1
            if close > pre_close:
                advancing += 1
            if latest_at is None or r.fetched_at > latest_at:
                latest_at = r.fetched_at
        ok = _coverage_ok(sh_valid, len(uni.sh), uni.sh_complete) and _coverage_ok(
            sz_valid, len(uni.sz), uni.sz_complete
        )
        if not ok:
            issue = (
                "universe_incomplete"
                if not (uni.sh_complete and uni.sz_complete)
                else "coverage_below_95pct"
            )
            out[day] = BreadthDay(
                day, sh_valid, len(uni.sh), sz_valid, len(uni.sz), advancing,
                None, "daily_bars", latest_at, issue, uni.sh_complete, uni.sz_complete,
            )
        else:
            val = Fraction(advancing, sh_valid + sz_valid)
            out[day] = BreadthDay(
                day, sh_valid, len(uni.sh), sz_valid, len(uni.sz), advancing,
                val, "daily_bars", latest_at, None, uni.sh_complete, uni.sz_complete,
            )
    return out, prev_closes


def _breadth_from_snapshot(
    conn: Connection,
    licence: uuid.UUID,
    day: dt.date,
    cutoff: dt.datetime,
    uni: _DailyUniverse,
    prev_closes: set[str],
) -> BreadthDay:
    """Read D-day breadth from the first verifiable 15:05+ full-market close snapshot batch."""
    log = ingest_request_log.c
    close_start = dt.datetime.combine(day, _SNAPSHOT_CLOSE_TIME, BEIJING)
    close_mark = dt.datetime.combine(day, _MARKET_CLOSE_TIME, BEIJING)
    next_day_start = dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, BEIJING)
    receipts = index_regime.projection_rows(
        conn,
        select(log.id, log.requested_at, log.finished_at)
        .where(
            log.licence_id == licence,
            log.endpoint_key == FULL_MARKET_ENDPOINT,
            log.requester == "market.close",
            log.status == "done",
            log.http_status == 200,
            log.requested_at >= close_start,
            log.requested_at < next_day_start,
            log.finished_at >= log.requested_at,
            log.finished_at <= cutoff,
        )
        .order_by(log.requested_at.asc(), log.finished_at.asc(), log.id.asc()),
        require_complete=True,
    )
    q = quotes_snapshot.c
    selected_batch = None
    selected_rows: list[Any] = []
    for receipt in receipts:
        rows = index_regime.projection_rows(
            conn,
            select(
                q.code, q.price, q.pct_change, q.volume, q.amount,
                q.is_suspended, q.ts, q.fetched_at, q.payload,
            ).where(
                q.source == "mairui",
                q.source_licence_id == licence,
                q.batch_id == receipt.id,
            ),
            require_complete=True,
        )
        if not rows:
            continue
        # Whole-batch visibility and receive-window integrity.
        if any(
            r.fetched_at > cutoff
            or r.fetched_at > receipt.finished_at
            or r.fetched_at < receipt.requested_at
            or r.ts > cutoff
            for r in rows
        ):
            continue
        has_verifiable_close_row = any(
            isinstance(r.payload, Mapping)
            and r.payload.get("endpoint") == FULL_MARKET_ENDPOINT
            and close_mark <= r.ts < next_day_start
            and r.ts <= r.fetched_at
            for r in rows
        )
        if has_verifiable_close_row:
            selected_batch = receipt
            selected_rows = list(rows)
            break

    if selected_batch is None:
        return BreadthDay(
            day, 0, len(uni.sh), 0, len(uni.sz), 0, None,
            "quotes_snapshot", None, "snapshot_batch_missing", uni.sh_complete, uni.sz_complete,
        )

    from app.marketdata.realtime_close import validated_rows

    frequencies = Counter(r.code for r in selected_rows)
    sh_valid = sz_valid = advancing = 0
    latest_at: dt.datetime = selected_batch.finished_at
    for r in selected_rows:
        if frequencies[r.code] != 1:
            continue
        in_sh = r.code in uni.sh
        in_sz = r.code in uni.sz
        if not (in_sh or in_sz):
            continue
        payload = r.payload if isinstance(r.payload, Mapping) else None
        if payload is None or payload.get("endpoint") != FULL_MARKET_ENDPOINT:
            continue
        if not (close_mark <= r.ts < next_day_start and r.ts <= r.fetched_at):
            continue
        if payload.get("dm") not in (None, r.code):
            continue
        if payload.get("p") is not None and _decimal(payload.get("p")) != _decimal(r.price):
            continue
        if not _same_time(payload.get("t"), r.ts):
            continue
        flag = payload.get("is_suspended")
        if r.is_suspended is True or (flag is not None and flag is not False):
            continue
        if payload.get("shares_per_unit") not in ("1", "100"):
            continue
        if not (_positive(r.price) and _positive(r.volume) and _positive(r.amount)):
            continue
        pct = _decimal(r.pct_change)
        if pct is None:
            continue
        if r.is_suspended is None and flag is None:
            # The close writer leaves suspension NULL. Re-prove a unique share
            # conversion and reconcile the complete trade with the stored row.
            trades, _ = validated_rows([r.code], [payload], licence, r.fetched_at)
            if not trades or any(
                trades[0][key] != getattr(r, key)
                for key in ("ts", "price", "volume", "amount", "pct_change")
            ):
                continue
            proof = trades[0]["payload"]
            if (
                not isinstance(proof, Mapping)
                or proof.get("shares_per_unit") != payload["shares_per_unit"]
            ):
                continue
        raw_yc = payload.get("yc")
        yc = _decimal(raw_yc)
        has_pre_close = (yc is not None and yc > 0) or (raw_yc is None and r.code in prev_closes)
        if not has_pre_close:
            continue
        if in_sh:
            sh_valid += 1
        else:
            sz_valid += 1
        if pct > 0:
            advancing += 1

    ok = _coverage_ok(sh_valid, len(uni.sh), uni.sh_complete) and _coverage_ok(
        sz_valid, len(uni.sz), uni.sz_complete
    )
    if not ok:
        issue = (
            "universe_incomplete"
            if not (uni.sh_complete and uni.sz_complete)
            else "coverage_below_95pct"
        )
        return BreadthDay(
            day, sh_valid, len(uni.sh), sz_valid, len(uni.sz), advancing,
            None, "quotes_snapshot", latest_at, issue, uni.sh_complete, uni.sz_complete,
        )
    val = Fraction(advancing, sh_valid + sz_valid)
    return BreadthDay(
        day, sh_valid, len(uni.sh), sz_valid, len(uni.sz), advancing,
        val, "quotes_snapshot", latest_at, None, uni.sh_complete, uni.sz_complete,
    )


def _coverage_record(bd: BreadthDay) -> dict[str, Any]:
    return {
        "date": bd.trade_date.isoformat(),
        "source": bd.source,
        "sh_valid": bd.sh_valid,
        "sh_total": bd.sh_total,
        "sz_valid": bd.sz_valid,
        "sz_total": bd.sz_total,
        "sh_complete": bd.sh_complete,
        "sz_complete": bd.sz_complete,
        "advancing": bd.advancing,
        "breadth": _display_ratio(bd.ratio),
        "available_at": _iso_utc(bd.available_at),
        "issue": bd.issue,
    }


def evaluate_from_series(
    days: Sequence[dt.date],
    index_closes: Mapping[dt.date, Decimal],
    breadth_days: Mapping[dt.date, BreadthDay],
    *,
    target_day: dt.date,
    available_at: dt.datetime | None = None,
    received_at: dt.datetime | None = None,
    extra_meta: Mapping[str, Any] | None = None,
    candidate_count: int | None = None,
) -> MarketRegimeResult:
    """Pure deterministic F24/F25 evaluator over ordered open trading days ending at target_day."""
    base_meta = {**_base_meta(target_day), **(extra_meta or {})}
    if not days or days[-1] != target_day or len(days) < BREADTH_WINDOW + 1:
        msg = (
            f"大盘环境（{DISPLAY_NOTICE}）：{target_day} 连续已证开市日不足"
            f"（{len(days)}/{BREADTH_WINDOW + 1}）"
        )
        return _fail_result(target_day, "calendar_short", msg, extra_meta)

    d_breadth = breadth_days.get(target_day)
    raw_states: list[MarketRegime | None] = []
    candidate_issues: dict[dt.date, str | None] = {}
    target_c20 = target_c60 = target_b = 0
    target_sma20: Fraction | None = None
    target_win20: Sequence[dt.date] = ()

    start_idx = BREADTH_WINDOW - 1
    if candidate_count is not None:
        start_idx = max(start_idx, len(days) - max(CONFIRM_DAYS, candidate_count))
    for idx in range(len(days) - 1, start_idx - 1, -1):
        cand = days[idx]
        idx_close = index_closes.get(cand)
        win20 = days[idx - INDEX_MA20_WINDOW + 1 : idx + 1]
        win60 = days[max(0, idx - INDEX_MA60_WINDOW + 1) : idx + 1]
        closes20 = [index_closes[d] for d in win20 if d in index_closes]
        closes60 = [index_closes[d] for d in win60 if d in index_closes]
        bvals: list[Fraction] = [
            v
            for d in win20
            if d in breadth_days and (v := breadth_days[d].ratio) is not None
        ]
        if cand == target_day:
            target_c20, target_c60, target_b = len(closes20), len(closes60), len(bvals)
            target_win20 = win20
            if len(bvals) >= BREADTH_MIN_VALID:
                target_sma20 = sum(bvals, Fraction()) / len(bvals)

        cand_issue: str | None = None
        own_day = breadth_days.get(cand)
        if own_day is None or own_day.ratio is None:
            cand_issue = (own_day.issue if own_day else None) or "candidate_breadth_missing"
        elif (
            idx_close is None
            or len(closes20) < INDEX_MA20_WINDOW
            or len(closes60) < INDEX_MA60_MIN_VALID
        ):
            cand_issue = f"index_warmup_short:{len(closes60)}/{INDEX_MA60_MIN_VALID}"
        elif len(bvals) < BREADTH_MIN_VALID:
            cand_issue = f"breadth_window_short:{len(bvals)}/{BREADTH_MIN_VALID}"

        candidate_issues[cand] = cand_issue
        if cand_issue is not None or idx_close is None:
            raw_states.append(None)
            break
        raw_states.append(_classify_raw(idx_close, closes20, closes60, bvals))

        if len(raw_states) >= CONFIRM_DAYS and raw_states[-1] == raw_states[-2]:
            break

    confirmed = confirm_regime_series(raw_states[::-1])
    pos_range = _regime_range(confirmed)
    if confirmed is not None and pos_range is None:
        confirmed = None

    span = BREADTH_WINDOW + len(raw_states) - 1
    cov_days = [breadth_days[d] for d in days[-span:] if d in breadth_days]
    sma20_text = _display_ratio(target_sma20)
    meta: dict[str, Any] = {
        **base_meta,
        "candidate_count": len(raw_states),
        "candidates_latest_first": [
            {"date": d.isoformat(), "state": state.value if state else None, "issue": reason}
            for (d, reason), state in zip(candidate_issues.items(), raw_states, strict=True)
        ],
        "chain_broken": raw_states[-1] is None,
        "index_ma20_valid": target_c20,
        "index_ma60_valid": target_c60,
        "breadth_window_valid": target_b,
        "breadth_sma20": sma20_text,
        "daily_coverage": [_coverage_record(bd) for bd in cov_days],
        "regime": confirmed.value if confirmed else None,
        "position_range": (
            {"min_pct": format(pos_range[0], "f"), "max_pct": format(pos_range[1], "f")}
            if pos_range is not None
            else None
        ),
        "available_at": _iso_utc(available_at) if confirmed is not None else None,
    }

    if confirmed is None:
        shortages: list[str] = []
        issue_codes: list[str] = []
        if d_breadth is None or d_breadth.ratio is None:
            d_issue = d_breadth.issue if d_breadth else "snapshot_batch_missing"
            issue_codes.append(d_issue or "snapshot_batch_missing")
            if d_breadth is None or d_issue == "snapshot_batch_missing":
                shortages.append(f"{target_day} 缺少15:05起全市场定版快照批")
            else:
                shortages.append(
                    f"{target_day} 当日定版快照覆盖不足"
                    f"（沪 {d_breadth.sh_valid}/{d_breadth.sh_total}、"
                    f"深 {d_breadth.sz_valid}/{d_breadth.sz_total}，{COVERAGE_NOTICE}）"
                )
        idx_progress = (
            f"20日 {target_c20}/{INDEX_MA20_WINDOW}、60日 {target_c60}/{INDEX_MA60_MIN_VALID}"
        )
        if target_day not in index_closes:
            issue_codes.append(f"index_warmup_short:{target_c60}/{INDEX_MA60_MIN_VALID}")
            shortages.append(f"{target_day} 缺少沪深300当日收盘终值（{idx_progress}）")
        elif target_c20 < INDEX_MA20_WINDOW or target_c60 < INDEX_MA60_MIN_VALID:
            issue_codes.append(f"index_warmup_short:{target_c60}/{INDEX_MA60_MIN_VALID}")
            shortages.append(f"{target_day} 沪深300指数预热不足（{idx_progress}）")
        if target_b < BREADTH_MIN_VALID:
            issue_codes.append(f"breadth_window_short:{target_b}/{BREADTH_MIN_VALID}")
            failed_days = [
                breadth_days[d]
                for d in reversed(target_win20)
                if d in breadth_days and breadth_days[d].ratio is None
            ]
            sample = ""
            if failed_days:
                lf = failed_days[0]
                sample = (
                    f"，如 {lf.trade_date} 沪 {lf.sh_valid}/{lf.sh_total}、"
                    f"深 {lf.sz_valid}/{lf.sz_total}"
                )
            shortages.append(
                f"{target_day} 近20开市日宽度有效不足"
                f"（{target_b}/{BREADTH_MIN_VALID}，{COVERAGE_NOTICE}{sample}）"
            )
        if not shortages:
            prev_day = days[-len(raw_states)]
            prev_issue = candidate_issues.get(prev_day)
            issue_codes.append("two_day_confirmation_pending")
            detail = (
                f"候选日 {prev_day} 条件未齐（{prev_issue}）"
                if prev_issue
                else "已证历史内未形成连续两日同态"
            )
            shortages.append(f"{target_day} 双日同态确认不足（{detail}）")
        meta["issue"] = ";".join(issue_codes)
        msg = f"大盘环境（{DISPLAY_NOTICE}）：{'；'.join(shortages)}"
        return MarketRegimeResult(None, None, None, msg, meta, None, _digest(meta))

    meta["issue"] = None
    digest = _digest(meta)
    return MarketRegimeResult(confirmed, pos_range, available_at, None, meta, received_at, digest)


def read(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID | None,
    day: dt.date,
    cutoff: dt.datetime,
) -> MarketRegimeResult:
    """Single read-only producer for F24/F25 market regime (never writes DB or triggers egress)."""
    from app.marketdata.daily_snapshot import active_licence_id

    if licence is None or active_licence_id(conn, owner, cutoff) != licence:
        return _fail_result(
            day,
            "no_licence",
            f"大盘环境（{DISPLAY_NOTICE}）：缺少本人可用数据证照（{day}）",
        )

    series = index_regime.read_benchmark_series(conn, licence, day, cutoff)
    if not series.day_verified_open:
        return calendar_uncovered_result(day)

    if cutoff < index_final_at(day):
        return _fail_result(
            day,
            "before_close_cutoff",
            f"大盘环境（{DISPLAY_NOTICE}）：{day} 尚未到当日15:30指数收盘终值与15:05定版快照时点",
            {"calendar_available_at": _iso_utc(series.calendar_available_at)},
        )

    try:
        return _read_breadth(conn, licence, day, cutoff, series)
    except index_regime.IncompleteProjectionError:
        return _fail_result(
            day, "incomplete_projection", f"大盘环境（{DISPLAY_NOTICE}）：市场宽度证据字段不完整",
        )


def _read_breadth(
    conn: Connection, licence: uuid.UUID, day: dt.date, cutoff: dt.datetime,
    series: index_regime.BenchmarkSeries,
) -> MarketRegimeResult:
    open_days = series.open_days
    if len(open_days) < BREADTH_WINDOW + 1:
        msg = (
            f"大盘环境（{DISPLAY_NOTICE}）：{day} 连续已证开市日不足"
            f"（{len(open_days)}/{BREADTH_WINDOW + 1}）"
        )
        return _fail_result(
            day,
            "calendar_short",
            msg,
            {"calendar_available_at": _iso_utc(series.calendar_available_at)},
        )

    breadth_days_seq = open_days[-(BREADTH_WINDOW + 1):]
    history_days = breadth_days_seq[:-1]
    universes = _listed_sh_sz_universes(conn, breadth_days_seq, cutoff)
    breadth_map, prev_closes = _breadth_from_history_batch(
        conn, licence, history_days, cutoff, universes
    )
    d_breadth = _breadth_from_snapshot(
        conn, licence, day, cutoff, universes[day], prev_closes
    )
    breadth_map[day] = d_breadth

    index_closes = {d: pt.close for d, pt in series.closes.items()}
    # Extend only on alternating candidates. Never read through a broken chain.
    while True:
        probe = evaluate_from_series(
            open_days, index_closes, breadth_map, target_day=day,
            candidate_count=len(breadth_map) - BREADTH_WINDOW + 1,
        )
        end = len(open_days) - len(breadth_map)
        if probe.regime is not None or probe.summary_meta["chain_broken"] or end == 0:
            break
        older = open_days[max(0, end - len(breadth_map)):end]
        history, _ = _breadth_from_history_batch(
            conn, licence, older, cutoff, _listed_sh_sz_universes(conn, older, cutoff)
        )
        breadth_map.update(history)

    count = int(probe.summary_meta["candidate_count"])
    eval_days = open_days[-(INDEX_MA60_WINDOW + count - 1):]
    calendar_at = series.calendar_stamps[eval_days[0]]
    used_days = open_days[-(BREADTH_WINDOW + count - 1):]
    used_index_pts = [series.closes[d] for d in eval_days if d in series.closes]
    index_proof_digest = _digest(
        [
            {
                "date": pt.trade_date.isoformat(),
                "bar_hash": pt.bar_hash,
                "seen_at": _iso_utc(pt.seen_at),
                "projected_at": _iso_utc(pt.projected_at),
            }
            for pt in used_index_pts
        ]
    )

    avail_stamps = [calendar_at]
    recv_stamps: list[dt.datetime] = []
    for pt in used_index_pts:
        avail_stamps.append(pt.projected_at)
        recv_stamps.append(pt.seen_at)
    for used_day in used_days:
        bd = breadth_map[used_day]
        if bd.value is not None and bd.available_at is not None:
            avail_stamps.append(bd.available_at)
            recv_stamps.append(bd.available_at)

    latest_avail = max(avail_stamps) if avail_stamps else None
    latest_recv = max(recv_stamps) if recv_stamps else latest_avail
    return evaluate_from_series(
        eval_days,
        index_closes,
        breadth_map,
        target_day=day,
        available_at=latest_avail,
        received_at=latest_recv,
        extra_meta={
            "calendar_available_at": _iso_utc(calendar_at),
            "index_series_digest": index_proof_digest,
        },
        candidate_count=count,
    )
