"""日 K 写入入口与测试假源（T-B127；契约 daily-bars-source §7）。"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from typing import TYPE_CHECKING, Final, Protocol

from sqlalchemy import column, delete, func, insert, select, tuple_, update, values
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, RowMapping

from app.aggregates.service import select_account
from app.api.v1.portfolio import _account
from app.bj_offline_volume import _BJ, _QUALIFIED_RE, _bj_write_unconfirmed, qualified_code
from app.common.errors import AppError
from app.config import Settings
from app.db.tables.market import (
    daily_bar_final_evidence,
    daily_bars,
    index_daily_bar_versions,
    raw_payloads,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest.tdx_local import AMOUNT_ABS_TOL, AMOUNT_REL_TOL
from app.marketdata.daily_finality import BAR_VALUES, EARLY_FINAL, is_final_daily_bar
from app.marketdata.local_daily_reference import replaceable_local_day
from app.reports.service import covered
from app.schemas.enums import GapReason

if TYPE_CHECKING:
    from app.marketdata.daily_bars_recovery import OwnerTarget

DAILY_BARS_FETCH: str = "daily_bars_fetch"
DAILY_BARS_RECOVER: str = "daily_bars_recover"
DELIVERY_DAY: ContextVar[dt.date | None] = ContextVar("daily_bars_delivery_day", default=None)
_NO_CALL_CAP = object()
UPSERT_BATCH_ROWS: Final[int] = 1000
UPSERT_PARAMS_PER_ROW: Final[int] = 14
if UPSERT_BATCH_ROWS * UPSERT_PARAMS_PER_ROW > 65535:
    raise RuntimeError("UPSERT_BATCH_ROWS exceeds PostgreSQL bind parameter limit")
_STEP: str = "daily_bars.fetch"
_KIND: str = "daily_batch"
_MONEY_Q = Decimal("0.0001")
_PRICE_Q = Decimal("0.01")
_VOLUME = Decimal("10000")
_ALLOWED_SOURCES = frozenset({"fake", "mairui"})
# daily-bars-tdx §2 / 0033：通达信本地日线的来源取值；快照侧按 §4 排除。
TDX_LOCAL_SOURCE: Final[str] = "tdx_local"
ReconcileSink = Callable[[dict[str, object]], None]
_reconcile_logger = logging.getLogger("app.marketdata.daily_bars.reconcile")


class DeliveryExpiredError(Exception):
    """The worker delivery expired before it could enqueue an intent."""


def _log_reconcile(record: dict[str, object]) -> None:
    _reconcile_logger.warning("%s", json.dumps(record, ensure_ascii=False, sort_keys=True))


@dataclass(frozen=True)
class DailyBar:
    code: str
    trade_date: dt.date
    adj_type: str
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    pre_close: Decimal | None
    volume: Decimal | None
    amount: Decimal | None
    is_suspended: bool | None  # 通达信行为空（daily-bars-tdx §2）


@dataclass(frozen=True)
class IndexDailyProjection:
    bars: Sequence[DailyBar]


@dataclass(frozen=True)
class BarGap:
    code: str
    trade_date: dt.date | None
    reason: str
    issue: str


@dataclass(frozen=True)
class HistoryConfirmation:
    """Explicit adapter evidence; absent until the source confirms no earlier history."""

    code: str
    window: tuple[dt.date, dt.date]
    first: dt.date
    no_earlier: bool


@dataclass(frozen=True)
class DailyBarsResult:
    bars: Sequence[DailyBar] = ()
    gaps: Sequence[BarGap] = ()
    halted: str | None = None
    history_confirmation: HistoryConfirmation | None = None
    # Count before range filtering, only after a complete response was decoded.
    source_rows: int | None = field(default=None, compare=False)


SF_UNKNOWN = "daily_bars_sf_unknown"


def target_results(
    result: DailyBarsResult,
    codes: Sequence[str],
    days: set[dt.date],
    received_at: dt.datetime,
) -> list[dict[str, str]]:
    """Record only fixed tokens. An empty projection alone cannot prove an empty response."""
    present = {(bar.code, bar.trade_date): bar for bar in result.bars}
    gaps = {(gap.code, gap.trade_date): gap for gap in result.gaps}
    details = []
    ordered_days = sorted(days)
    for code in codes:
        for day in ordered_days:
            bar = present.get((code, day))
            if bar is not None:
                if bar.is_suspended or is_final_daily_bar(day, received_at):
                    continue
                reason = EARLY_FINAL
            elif result.halted or result.source_rows is None:
                reason = "unknown"
            elif gap := gaps.get((code, day)):
                reason = SF_UNKNOWN if gap.issue == SF_UNKNOWN else "unknown"
            elif (code, None) in gaps:
                reason = "unknown"
            else:
                reason = "empty_response" if result.source_rows == 0 else "target_date_missing"
            details.append({"code": code, "trade_date": day.isoformat(), "missing_reason": reason})
    return details


def record_target_results(
    stats: dict[str, object], details: list[dict[str, str]], issues: Sequence[str],
) -> None:
    # A write conflict takes precedence over the observation's finality.
    conflicts = [issue.split(":") for issue in issues if issue.startswith("daily_bar_conflict:")]
    by_target = {(item["code"], item["trade_date"]): item for item in details}
    for reason, code, day in conflicts:
        by_target[code, day] = {"code": code, "trade_date": day, "missing_reason": reason}
    if by_target:
        stats["target_results"] = list(by_target.values())


FetchResult = DailyBarsResult


@dataclass(frozen=True)
class UpsertStats:
    inserted: int
    unchanged: int
    conflicts: int
    issues: tuple[str, ...]
    replaced: int = 0
    _replacement_results: tuple[dict[str, object], ...] = field(default=(), repr=False)
    _reconcile_sink: ReconcileSink | None = field(default=None, repr=False, compare=False)
    blocked_bj_unconfirmed: int = 0
    licence_rows: int = 0
    _hfq_closes: tuple[Decimal | None, Decimal | None] = field(
        default=(None, None), repr=False, compare=False
    )
    withdrawn: int = 0
    final_confirmed: int = 0
    final_revised: int = 0

    def reconcile_after_transaction(self, *, committed: bool) -> None:
        """事务拥有者在提交成功或回滚后调用；不能把 UPDATE 成功当成提交成功。"""
        if self._reconcile_sink is not None:
            for record in self._replacement_results:
                self._reconcile_sink(
                    dict(record, value="committed" if committed else "rolled_back")
                )


class DailyBarsSource(Protocol):
    name: str

    def fetch(
        self, codes: Sequence[str], start: dt.date, end: dt.date, adjust: str
    ) -> DailyBarsResult:
        """按闭区间拉取日 K。"""


def _u64(code: str, day: dt.date, salt: str = "") -> int:
    payload = f"{code}|{day.isoformat()}{salt}".encode()
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")


def _pre_close(code: str, day: dt.date) -> Decimal:
    # [5.00, 50.00]，步进 0.01（4501 档），用 sha256 前 8 字节，不用 hash()
    return (Decimal("5.00") + Decimal(_u64(code, day, "|pre") % 4501) / Decimal(100)).quantize(
        _PRICE_Q
    )


def _price_in_band(code: str, day: dt.date, salt: str, pre_close: Decimal) -> Decimal:
    lo = (pre_close * Decimal("0.8")).quantize(_PRICE_Q, rounding=ROUND_UP)
    hi = (pre_close * Decimal("1.2")).quantize(_PRICE_Q, rounding=ROUND_DOWN)
    if lo > hi:
        lo, hi = hi, lo
    steps = int((hi - lo) / _PRICE_Q)
    picked = lo + _PRICE_Q * (_u64(code, day, salt) % (steps + 1))
    return picked.quantize(_PRICE_Q)


def _high_low(open_: Decimal, close: Decimal, pre_close: Decimal) -> tuple[Decimal, Decimal]:
    """high/low 在可容纳时各扩 0.01 一档（保守「小量」），并夹在 20% 带内。"""
    mx, mn = max(open_, close), min(open_, close)
    hi_cap = (pre_close * Decimal("1.2")).quantize(_PRICE_Q, rounding=ROUND_DOWN)
    lo_cap = (pre_close * Decimal("0.8")).quantize(_PRICE_Q, rounding=ROUND_UP)
    high = mx + _PRICE_Q if mx + _PRICE_Q <= hi_cap else mx
    low = mn - _PRICE_Q if mn - _PRICE_Q >= lo_cap else mn
    return high.quantize(_PRICE_Q), low.quantize(_PRICE_Q)


def _days(start: dt.date, end: dt.date) -> list[dt.date]:
    out: list[dt.date] = []
    cur = start
    while cur <= end:
        out.append(cur)
        cur += dt.timedelta(days=1)
    return out


class FakeDailyBarsSource:
    """仅测试使用的确定日 K 假源。missing 优先于 suspended。"""

    name: str = "fake"

    def __init__(
        self, *, missing: Sequence[str] = (), suspended: Sequence[str] = ()
    ) -> None:
        self._missing = frozenset(missing)
        self._suspended = frozenset(suspended)

    def fetch(
        self, codes: Sequence[str], start: dt.date, end: dt.date, adjust: str
    ) -> DailyBarsResult:
        bars: list[DailyBar] = []
        gaps: list[BarGap] = []
        days = _days(start, end)
        for code in codes:
            if code in self._missing:
                gaps.append(
                    BarGap(
                        code=code,
                        trade_date=None,
                        reason=GapReason.NO_SOURCE,
                        issue=f"daily_bars_missing:{code}",
                    )
                )
                continue
            for day in days:
                if code in self._suspended:
                    bars.append(
                        DailyBar(
                            code=code,
                            trade_date=day,
                            adj_type="none",
                            open=None,
                            high=None,
                            low=None,
                            close=None,
                            pre_close=None,
                            volume=None,
                            amount=None,
                            is_suspended=True,
                        )
                    )
                    continue
                pre = _pre_close(code, day)
                open_ = _price_in_band(code, day, "|open", pre)
                close = _price_in_band(code, day, "|close", pre)
                high, low = _high_low(open_, close, pre)
                bars.append(
                    DailyBar(
                        code=code,
                        trade_date=day,
                        adj_type=adjust or "none",
                        open=open_,
                        high=high,
                        low=low,
                        close=close,
                        pre_close=pre,
                        volume=_VOLUME,
                        amount=(close * _VOLUME).quantize(_MONEY_Q),
                        is_suspended=False,
                    )
                )
        return DailyBarsResult(bars=tuple(bars), gaps=tuple(gaps), source_rows=len(bars))


def _q(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(value).quantize(_MONEY_Q)


def _field(row: object, name: str) -> object:
    mapping = getattr(row, "_mapping", row)
    return mapping[name]  # type: ignore[index]


def _q_field(row: object, name: str) -> Decimal | None:
    value = _field(row, name)
    return _q(value if isinstance(value, Decimal) or value is None else Decimal(str(value)))


def _value_key(row: object) -> tuple[object, ...]:
    suspended = _field(row, "is_suspended")
    return (
        _q_field(row, "open"),
        _q_field(row, "high"),
        _q_field(row, "low"),
        _q_field(row, "close"),
        _q_field(row, "pre_close"),
        _q_field(row, "volume"),
        _q_field(row, "amount"),
        bool(suspended) if suspended is not None else None,
    )


def _bar_key(bar: DailyBar) -> tuple[object, ...]:
    return (
        _q(bar.open),
        _q(bar.high),
        _q(bar.low),
        _q(bar.close),
        _q(bar.pre_close),
        _q(bar.volume),
        _q(bar.amount),
        bar.is_suspended,
    )


def _replacement_audit(
    bar: DailyBar, row: RowMapping | dict[str, object], replacement_id: str, incoming_source: str
) -> list[dict[str, object]]:
    old_source = row["source"]
    common: dict[str, object] = {
        "replacement_id": replacement_id,
        "code": bar.code,
        "trade_date": bar.trade_date.isoformat(),
        "adj_type": bar.adj_type,
        "ts": None,
        "replaced_source": old_source,
        "existing_source": old_source,  # 旧消费者兼容别名，下一版删除
        "incoming_source": incoming_source,
    }
    records: list[dict[str, object]] = []
    for name in ("open", "high", "low", "close", "pre_close", "volume", "amount"):
        old = _q_field(row, name)
        new = getattr(bar, name)
        tolerance = (
            max(AMOUNT_ABS_TOL, abs(old or Decimal(0)) * AMOUNT_REL_TOL)
            if name == "amount"
            else Decimal(0)
        )
        if name in ("open", "high", "low", "close", "pre_close"):
            old = old.quantize(_PRICE_Q) if old is not None else None
            new = new.quantize(_PRICE_Q) if new is not None else None
        same = old == new or (old is not None and new is not None and abs(old - new) <= tolerance)
        if not same:
            records.append(
                dict(
                    common,
                    kind=f"replaced_{old_source}",
                    field=name,
                    existing_value=str(old) if old is not None else None,
                    incoming_value=str(new) if new is not None else None,
                    tolerance=str(tolerance),
                )
            )
    old_suspended = _field(row, "is_suspended")
    if old_suspended != bar.is_suspended:
        records.append(
            dict(
                common, kind=f"replaced_{old_source}", field="is_suspended",
                existing_value=None if old_suspended is None else str(old_suspended),
                incoming_value=None if bar.is_suspended is None else str(bar.is_suspended),
                tolerance="0",
            )
        )
    return records or [
        dict(
            common,
            kind=f"replaced_{old_source}_same",
            field="*",
            existing_value=None,
            incoming_value=None,
            tolerance="0",
        )
    ]


@dataclass(frozen=True)
class SourceLicenceUpdate:
    keys: Sequence[tuple[str, dt.date, str]]
    match: uuid.UUID | None
    apply: bool


def daily_bar_write_allowed(code: str, *, licence_update: bool = False) -> bool:
    """日线和元数据写入共用的身份与当前进程许可门闩。"""
    if (code.endswith(".BJ") or code[:6].startswith(_BJ)) and (
        not _QUALIFIED_RE.fullmatch(code)
        or not code[:6].startswith(_BJ)
        or qualified_code(code[:6]) != code
    ):
        raise ValueError("qualified_code_invalid")
    # licence 迁移完成前，即使本进程已确认量单位，也不允许 BJ 元数据 UPDATE。
    return not (licence_update and code.endswith(".BJ")) and not _bj_write_unconfirmed(
        {"code": code}
    )


def upsert_mairui_hfq_bar(
    conn: Connection, bar: DailyBar, *, licence: uuid.UUID, seen: dt.datetime
) -> tuple[Decimal | None, Decimal | None]:
    """Thin typed delegator into the sole ``market.daily_bars`` writer."""
    stats = upsert_daily_bars(
        conn, source="mairui", licence_id=licence, fetched_at=seen, hfq_bar=bar
    )
    return stats._hfq_closes


@dataclass(frozen=True)
class PageReceipts:
    times: Mapping[tuple[str, dt.date, str], dt.datetime]
    receipt_id: uuid.UUID
    pipeline_run_id: uuid.UUID | None = None
    outbox_id: uuid.UUID | None = None


def _append_final(
    conn: Connection, row: RowMapping, bar: DailyBar, received: dt.datetime,
    pages: PageReceipts | None, *, same: bool,
) -> str:
    """The unique indexes arbitrate concurrent first receipts, including offline sources."""
    evidence = daily_bar_final_evidence
    key = {k: row[k] for k in ("code", "trade_date", "adj_type", "source", "source_licence_id")}
    values = _bar_key(bar)
    # Canonicalize signed zero before hashing the column-precision values.
    canonical = [abs(v) if isinstance(v, Decimal) and not v else v for v in values]
    fingerprint = hashlib.sha256(json.dumps(canonical, default=str).encode()).hexdigest()
    relation = "confirms" if same else "revises"
    inserted = conn.execute(pg_insert(evidence).values(
        **key, **dict(zip(BAR_VALUES, values, strict=True)),
        relation=relation, content_fingerprint=fingerprint,
        fetched_at=received, base_fetched_at=row["fetched_at"],
        receipt_id=pages.receipt_id if pages else None,
        pipeline_run_id=pages.pipeline_run_id if pages else None,
        outbox_id=pages.outbox_id if pages else None,
    ).on_conflict_do_nothing().returning(evidence.c.id)).all()
    if inserted:
        return relation
    first, = conn.execute(select(evidence.c.content_fingerprint).filter_by(**key)).mappings()
    return "unchanged" if first["content_fingerprint"] == fingerprint else "conflict"


def upsert_daily_bars(
    conn: Connection,
    result: FetchResult | None = None,
    *,
    source: str | None,
    licence_id: uuid.UUID | None,
    fetched_at: dt.datetime | None = None,
    reconcile_sink: ReconcileSink | None = None,
    local_reference_only: bool = False,
    source_licence_update: SourceLicenceUpdate | None = None,
    hfq_bar: DailyBar | None = None,
    index_projection: IndexDailyProjection | None = None,
    withdraw_local: bool = False,
    price_only: bool = False,
    pages: PageReceipts | None = None,
) -> UpsertStats:
    """追加日线、对账替换、按 key/match 更新麦蕊 source_licence_id，或写单条麦蕊后复权日线。

    source_licence_update、hfq_bar、index_projection 与 withdraw_local 均为独占模式。

    默认不替换并保留原冲突计数。启用替换须由调用方显式提供 sink，
    sink 必须同步持久化，失败须抛异常。
    本函数不提交调用方事务；事务拥有者须在事务结束后调用返回值的
    reconcile_after_transaction，写 committed/rolled_back 结果。没有 committed
    结果行的对账不得视为已替换；条件更新未命中时立即写 skipped。
    """
    if source is None or not str(source):
        raise ValueError("source is required")
    if not isinstance(source, str):
        raise TypeError("source must be a non-empty str")
    if price_only and (
        source != "mairui" or result is None or fetched_at is None
        or reconcile_sink is not None or local_reference_only
        or source_licence_update is not None or hfq_bar is not None
        or index_projection is not None or withdraw_local
    ):
        raise ValueError("price_only_is_exclusive")
    if price_only and any(
        not bar.code.endswith(".BJ") or bar.adj_type != "none"
        or bar.volume is not None or bar.amount is not None
        or bar.open is None or bar.high is None or bar.low is None or bar.close is None
        for bar in (result.bars if result is not None else ())
    ):
        raise ValueError("price_only_requires_bj_ohlc_without_volume")
    if licence_id is not None and not isinstance(licence_id, uuid.UUID):
        raise TypeError("licence_id must be uuid.UUID or None")

    if withdraw_local:
        if (
            source != TDX_LOCAL_SOURCE or licence_id is not None or fetched_at is None
            or fetched_at.utcoffset() is None or result is None or hfq_bar is not None
            or reconcile_sink is not None or source_licence_update is not None
            or local_reference_only or index_projection is not None
        ):
            raise ValueError("local_withdrawal_scope")
        b = daily_bars.c
        withdrawn = 0
        for offset in range(0, len(result.bars), UPSERT_BATCH_ROWS):
            group = result.bars[offset:offset + UPSERT_BATCH_ROWS]
            withdrawal_keys = [
                (r.code, r.trade_date, r.open, r.high, r.low, r.close, r.volume, r.amount)
                for r in group
            ]
            if any(r.adj_type != "none" or r.pre_close is not None
                   or r.is_suspended is not None for r in group):
                raise ValueError("local_withdrawal_scope")
            withdrawn += len(conn.execute(
                delete(daily_bars).where(
                    replaceable_local_day(), b.fetched_at == fetched_at,
                    tuple_(b.code, b.trade_date, b.open, b.high, b.low, b.close,
                           b.volume, b.amount).in_(withdrawal_keys),
                ).returning(b.code)
            ).all())
        return UpsertStats(0, 0, 0, (), withdrawn=withdrawn)

    if hfq_bar is not None:
        if (
            source != "mairui"
            or result is not None
            or reconcile_sink is not None
            or source_licence_update is not None
            or index_projection is not None
        ):
            raise ValueError("hfq_bar requires exclusive mairui HFQ mode")
        if licence_id is None:
            raise ValueError("licence_id is required for hfq_bar")
        if fetched_at is None or fetched_at.utcoffset() is None:
            raise ValueError("timezone_required")
        if not daily_bar_write_allowed(hfq_bar.code):
            return UpsertStats(
                inserted=0, unchanged=0, conflicts=0,
                issues=("blocked_bj_unconfirmed",), blocked_bj_unconfirmed=1,
            )
        b = daily_bars.c
        key = (b.code == hfq_bar.code) & (b.trade_date == hfq_bar.trade_date)
        unadjusted = conn.execute(
            select(b.close, b.source_licence_id, b.fetched_at)
            .where(key, b.adj_type == "none", b.source == "mairui")
            .with_for_update()
        ).one_or_none()
        if unadjusted and unadjusted.source_licence_id != licence_id:
            return UpsertStats(inserted=0, unchanged=0, conflicts=1, issues=())
        raw = unadjusted.close if unadjusted and unadjusted.fetched_at <= fetched_at else None
        latest = (
            conn.execute(select(daily_bars).where(key, b.adj_type == "hfq").with_for_update())
            .mappings()
            .one_or_none()
        )
        if latest is not None:
            if (
                latest["source"] != "mairui"
                or latest["source_licence_id"] != licence_id
                or latest["fetched_at"] > fetched_at
            ):
                return UpsertStats(inserted=0, unchanged=0, conflicts=1, issues=())
            if latest["fetched_at"] == fetched_at:
                if _bar_key(hfq_bar) == _value_key(latest):
                    return UpsertStats(
                        inserted=0, unchanged=1, conflicts=0, issues=(),
                        _hfq_closes=(raw, latest["close"]),
                    )
                issue = f"daily_bar_conflict:{hfq_bar.code}:{hfq_bar.trade_date.isoformat()}"
                return UpsertStats(inserted=0, unchanged=0, conflicts=1, issues=(issue,))
        fields = dict(
            asdict(hfq_bar),
            adj_type="hfq",
            fetched_at=fetched_at,
            source="mairui",
            source_licence_id=licence_id,
        )
        hfq_keys = ("code", "trade_date", "adj_type")
        hfq = conn.execute(
            pg_insert(daily_bars)
            .values(fields)
            .on_conflict_do_update(
                index_elements=list(hfq_keys),
                set_={k: v for k, v in fields.items() if k not in hfq_keys},
                where=(b.source == "mairui")
                & (b.source_licence_id == licence_id)
                & (b.fetched_at < fetched_at),
            )
            .returning(b.close)
        ).scalar_one_or_none()
        if hfq is None:
            stored = (
                conn.execute(select(daily_bars).where(key, b.adj_type == "hfq"))
                .mappings()
                .one_or_none()
            )
            if (
                stored is not None
                and stored["source"] == "mairui"
                and stored["source_licence_id"] == licence_id
                and stored["fetched_at"] == fetched_at
                and _bar_key(hfq_bar) == _value_key(stored)
            ):
                return UpsertStats(
                    inserted=0, unchanged=1, conflicts=0, issues=(),
                    _hfq_closes=(raw, stored["close"]),
                )
            return UpsertStats(inserted=0, unchanged=0, conflicts=1, issues=())
        return UpsertStats(
            inserted=int(latest is None),
            unchanged=0,
            conflicts=0,
            issues=(),
            replaced=int(latest is not None),
            _hfq_closes=(raw, hfq),
        )

    if source_licence_update is not None:
        if (
            source != "mairui" or result is not None or reconcile_sink is not None
            or index_projection is not None
        ):
            raise ValueError("source_licence_update requires exclusive mairui metadata mode")
        request = source_licence_update
        if request.match is not None and not isinstance(request.match, uuid.UUID):
            raise TypeError("match must be uuid.UUID or None")
        keys = [key for key in request.keys if daily_bar_write_allowed(key[0], licence_update=True)]
        blocked = len(request.keys) - len(keys)
        count = 0
        bars = daily_bars.c
        for offset in range(0, len(keys), _BIND_BATCH):
            batch = values(
                *(column(name, daily_bars.c[name].type) for name in _BIND_KEYS),
                name="manifest_keys",
            ).data(keys[offset : offset + _BIND_BATCH])
            conditions = (
                bars.code == batch.c.code,
                bars.trade_date == batch.c.trade_date,
                bars.adj_type == batch.c.adj_type,
                bars.source == "mairui",
                (
                    bars.source_licence_id == request.match
                    if request.match is not None
                    else bars.source_licence_id.is_(None)
                ),
            )
            if request.apply:
                count += conn.execute(
                    update(daily_bars).where(*conditions).values(source_licence_id=licence_id)
                ).rowcount
            else:
                count += conn.execute(
                    select(func.count()).select_from(daily_bars, batch).where(*conditions)
                ).scalar_one()
        return UpsertStats(
            inserted=0, unchanged=0, conflicts=0,
            issues=("blocked_bj_unconfirmed",) if blocked else (),
            blocked_bj_unconfirmed=blocked, licence_rows=count,
        )

    if index_projection is not None:
        if (
            source != "mairui_index" or result is not None or reconcile_sink is not None
            or source_licence_update is not None or hfq_bar is not None
        ):
            raise ValueError("index_projection requires exclusive mairui_index mode")
        if licence_id is None or fetched_at is None or fetched_at.utcoffset() is None:
            raise ValueError("index projection requires licence and aware fetched_at")
        b = daily_bars.c
        replaced = 0
        for bar in index_projection.bars:
            if bar.adj_type != "none" or not daily_bar_write_allowed(bar.code):
                raise ValueError("invalid index projection")
            replaced += conn.execute(
                update(daily_bars)
                .where(
                    b.code == bar.code, b.trade_date == bar.trade_date,
                    b.adj_type == "none", b.source == source,
                    b.source_licence_id == licence_id, b.fetched_at < fetched_at,
                )
                .values(
                    open=bar.open, high=bar.high, low=bar.low,
                    close=bar.close, fetched_at=fetched_at,
                )
            ).rowcount
        return UpsertStats(inserted=0, unchanged=0, conflicts=0, issues=(), replaced=replaced)

    if result is None or fetched_at is None:
        raise ValueError("result and fetched_at are required for daily bars")

    inserted = unchanged = conflicts = replaced = 0
    confirmed = revised = 0
    issues: list[str] = []
    replacement_results: list[dict[str, object]] = []
    if not result.bars:
        return UpsertStats(inserted=0, unchanged=0, conflicts=0, issues=())

    writable = (
        list(result.bars) if price_only
        else [bar for bar in result.bars if daily_bar_write_allowed(bar.code)]
    )
    blocked_bj = 0 if price_only else len(result.bars) - len(writable)
    if blocked_bj:
        issues.append("blocked_bj_unconfirmed")
    ordered = sorted(writable, key=lambda bar: (bar.code, bar.trade_date, bar.adj_type))
    for offset in range(0, len(ordered), UPSERT_BATCH_ROWS):
        chunk = ordered[offset : offset + UPSERT_BATCH_ROWS]
        if not price_only and any(not daily_bar_write_allowed(bar.code) for bar in chunk):
            raise ValueError("bj_offline_volume_units_unconfirmed")
        payloads = [
            {
                "code": bar.code,
                "trade_date": bar.trade_date,
                "adj_type": bar.adj_type,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "pre_close": bar.pre_close,
                "volume": bar.volume,
                "amount": bar.amount,
                "is_suspended": bar.is_suspended,
                "source": source,
                "source_licence_id": licence_id,
                "fetched_at": fetched_at,
            }
            for bar in chunk
        ]
        ret = conn.execute(
            pg_insert(daily_bars)
            .values(payloads)
            .on_conflict_do_nothing(index_elements=["code", "trade_date", "adj_type"])
            .returning(daily_bars.c.code, daily_bars.c.trade_date, daily_bars.c.adj_type)
        ).all()
        inserted_keys = {(r.code, r.trade_date, r.adj_type) for r in ret}
        inserted += len(inserted_keys)
        leftovers = [
            bar for bar in chunk if (bar.code, bar.trade_date, bar.adj_type) not in inserted_keys
        ]
        if leftovers:
            keys = [(bar.code, bar.trade_date, bar.adj_type) for bar in leftovers]
            query = select(daily_bars).where(tuple_(
                daily_bars.c.code, daily_bars.c.trade_date, daily_bars.c.adj_type
            ).in_(keys))
            if local_reference_only:
                query = query.add_columns(
                    replaceable_local_day().label("local_reference")
                ).with_for_update()
            existing = conn.execute(query).mappings()
            by_pk = {(r["code"], r["trade_date"], r["adj_type"]): r for r in existing}
            for bar in leftovers:
                row = by_pk.get((bar.code, bar.trade_date, bar.adj_type))
                if row is None:
                    continue
                if (
                    source == "mairui"
                    and row["source"] == TDX_LOCAL_SOURCE
                    and reconcile_sink is not None
                    and (not local_reference_only or row["local_reference"])
                ):
                    replacement_id = str(uuid.uuid4())
                    for record in _replacement_audit(bar, row, replacement_id, source):
                        reconcile_sink(record)
                    result_record: dict[str, object] = {
                        "kind": "replace_result",
                        "replacement_id": replacement_id,
                        "code": bar.code,
                        "trade_date": bar.trade_date.isoformat(),
                        "adj_type": bar.adj_type,
                    }
                    if not price_only and not daily_bar_write_allowed(bar.code):
                        raise ValueError("bj_offline_volume_units_unconfirmed")
                    changed = conn.execute(
                        update(daily_bars)
                        .where(
                            daily_bars.c.code == bar.code,
                            daily_bars.c.trade_date == bar.trade_date,
                            daily_bars.c.adj_type == bar.adj_type,
                            daily_bars.c.source == TDX_LOCAL_SOURCE,
                        )
                        .values(
                            **vars(bar),
                            source=source,
                            source_licence_id=licence_id,
                            fetched_at=fetched_at,
                        )
                        .returning(daily_bars.c.code)
                    ).mappings()
                    count = len(list(changed))
                    replaced += count
                    if count:
                        replacement_results.append(result_record)
                    else:
                        reconcile_sink(dict(result_record, value="skipped"))
                    continue
                same = _bar_key(bar) == _value_key(row)
                if (
                    source in {"mairui", "fake", "tdx_local"} and source == row["source"]
                    and (source == "mairui") == (licence_id is not None)
                    and licence_id == row["source_licence_id"]
                    and not is_final_daily_bar(bar.trade_date, row["fetched_at"])
                ):
                    # A direct upsert represents one response. Batched callers must supply
                    # every page timestamp. Never substitute the batch end for a missing key.
                    received = (pages.times[(bar.code, bar.trade_date, bar.adj_type)]
                                if pages is not None else fetched_at)
                    if is_final_daily_bar(bar.trade_date, received):
                        outcome = _append_final(conn, row, bar, received, pages, same=same)
                        if outcome == "confirms":
                            confirmed += 1
                            continue
                        if outcome == "revises":
                            revised += 1
                            issues.append(f"daily_bar_final_revised:{bar.code}:{bar.trade_date}")
                            continue
                        same = outcome == "unchanged"
                if same:
                    unchanged += 1
                else:
                    conflicts += 1
                    issues.append(f"daily_bar_conflict:{bar.code}:{bar.trade_date.isoformat()}")
    return UpsertStats(
        inserted=inserted,
        unchanged=unchanged,
        conflicts=conflicts,
        issues=tuple(sorted(set(issues))),
        replaced=replaced,
        blocked_bj_unconfirmed=blocked_bj,
        final_confirmed=confirmed,
        final_revised=revised,
        _replacement_results=tuple(replacement_results),
        _reconcile_sink=reconcile_sink,
    )

def upsert_index_daily_bars(
    conn: Connection,
    bars: Sequence[DailyBar],
    *,
    code: str,
    licence_id: uuid.UUID,
    receipt_id: uuid.UUID,
    seen_at: dt.datetime,
    batch_id: uuid.UUID | None = None,
) -> tuple[int, int]:
    """Project accepted index bars and retain observed revisions for PIT readers."""
    from app.marketdata.index_bars import DATASET, ENDPOINT, ENDPOINT_KEY, SOURCE, final_at

    if seen_at.tzinfo is None:
        raise ValueError("index_seen_at_must_be_aware")
    for item in bars:
        open_price, high_price = item.open, item.high
        low_price, close_price = item.low, item.close
        if (
            item.code != code or item.adj_type != "none" or open_price is None
            or high_price is None or low_price is None or close_price is None
        ):
            raise ValueError("invalid_index_daily_bar")
        if (
            high_price < max(open_price, close_price, low_price)
            or low_price > min(open_price, close_price, high_price)
        ):
            raise ValueError("invalid_index_daily_bar")
    if conn.scalar(select(securities.c.type).where(securities.c.code == code)) != "index":
        raise ValueError("index_security_identity_unverified")
    eligible = [bar for bar in bars if seen_at >= final_at(bar.trade_date)]
    if not eligible:
        return 0, 0

    payload = raw_payloads.c
    request = ingest_request_log.c
    evidence = conn.execute(
        select(
            payload.endpoint,
            payload.status.label("payload_status"),
            payload.body,
            payload.fetched_at,
            payload.batch_id,
            payload.params_hash,
            request.licence_id,
            request.dataset,
            request.endpoint_key,
            request.dedup_key,
            request.status.label("request_status"),
            request.http_status,
            request.finished_at,
        ).join(ingest_request_log, request.id == payload.request_id).where(payload.id == receipt_id)
    ).mappings().one_or_none()
    if (
        evidence is None or evidence.licence_id != licence_id
        or evidence.dedup_key != evidence.params_hash
    ):
        raise ValueError("index_receipt_request_mismatch")
    if (
        evidence.endpoint != ENDPOINT or evidence.dataset != DATASET
        or evidence.endpoint_key != ENDPOINT_KEY
    ):
        raise ValueError("index_receipt_endpoint_mismatch")
    if (
        evidence.payload_status != "ok" or evidence.request_status != "done"
        or evidence.http_status != 200
    ):
        raise ValueError("index_receipt_not_successful")
    if (
        evidence.fetched_at != seen_at or evidence.finished_at is None
        or evidence.finished_at > seen_at
    ):
        raise ValueError("index_receipt_observation_mismatch")
    if evidence.batch_id != batch_id:
        raise ValueError("index_receipt_batch_mismatch")
    if not isinstance(evidence.body, list):
        raise ValueError("index_receipt_payload_invalid")
    payload_rows = {}
    for row in evidence.body:
        try:
            day = dt.date.fromisoformat(str(row["t"])) if isinstance(row, dict) else None
        except (KeyError, TypeError, ValueError):
            day = None
        if day is None or day in payload_rows:
            raise ValueError("index_receipt_payload_invalid")
        payload_rows[day] = row
    for item in eligible:
        row = payload_rows.get(item.trade_date)
        if row is None:
            raise ValueError("index_receipt_payload_invalid")
        for key in ("dm", "code", "symbol", "secu_code", "security"):
            if key not in row:
                continue
            identity = row[key]
            if identity is None or str(identity).strip().upper() not in (
                code, code[:6], code.replace(".", "")
            ):
                raise ValueError("index_receipt_payload_invalid")
        try:
            matches = all(
                Decimal(str(row[key])) == actual and Decimal(str(row[key])).is_finite()
                for key, actual in zip(
                    ("o", "h", "l", "c"), (item.open, item.high, item.low, item.close), strict=True,
                )
            )
        except (ArithmeticError, KeyError, TypeError, ValueError):
            matches = False
        if not matches:
            raise ValueError("index_receipt_payload_invalid")

    conn.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"index-bars:{code}", 0)))
    )
    versions = index_daily_bar_versions.c
    latest = {
        row.trade_date: row
        for row in conn.execute(
            select(versions.trade_date, versions.seen_at, versions.bar_hash)
            .where(
                versions.code == code,
                versions.licence_id == licence_id,
                versions.trade_date.in_([bar.trade_date for bar in eligible]),
            )
            .distinct(versions.trade_date)
            .order_by(versions.trade_date, versions.seen_at.desc())
        )
    }
    revised: list[DailyBar] = []
    version_rows = []
    for bar in eligible:
        encoded = ":".join(str(v.normalize()) for v in (
            bar.open, bar.high, bar.low, bar.close,
        ) if v is not None)
        bar_hash = hashlib.sha256(encoded.encode()).hexdigest()
        previous = latest.get(bar.trade_date)
        if previous is not None and previous.bar_hash == bar_hash:
            continue
        if previous is not None and seen_at <= previous.seen_at:
            raise ValueError("index_revision_timestamp_conflict")
        revised.append(bar)
        version_rows.append({
            "code": code,
            "licence_id": licence_id,
            "trade_date": bar.trade_date,
            "seen_at": seen_at,
            "close": bar.close,
            "bar_hash": bar_hash,
            "raw_payload_id": receipt_id,
        })
    if revised:
        conn.execute(insert(index_daily_bar_versions), version_rows)
        conn.execute(
            update(raw_payloads).where(raw_payloads.c.id == receipt_id).values(pinned=True)
        )
    initial = [bar for bar in revised if bar.trade_date not in latest]
    new = upsert_daily_bars(
        conn, DailyBarsResult(bars=initial), source=SOURCE, licence_id=licence_id,
        fetched_at=seen_at,
    )
    revisions = [bar for bar in revised if bar.trade_date in latest]
    updated = upsert_daily_bars(
        conn, source=SOURCE, licence_id=licence_id, fetched_at=seen_at,
        index_projection=IndexDailyProjection(revisions),
    )
    return len(revised), new.inserted + updated.replaced


def daily_universe(
    conn: Connection, owner: uuid.UUID, trade_date: dt.date
) -> list[str]:
    """单用户宇宙：合格持仓 ∪ 本人有效自选，去重后升序。

    listing_status 为空视为不合格，不按 listed 推断。不含实例标的。
    """
    raw: set[str] = set()
    account_id = select_account(conn, owner, None)
    if account_id is not None:
        for code in _account(conn, account_id, trade_date).positions:
            raw.add(code)
    raw.update(
        conn.execute(
            select(watchlist_items.c.security_code).where(
                watchlist_items.c.user_id == owner,
                watchlist_items.c.removed_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    if not raw:
        return []
    listed = (
        conn.execute(
            select(securities.c.code).where(
                securities.c.code.in_(sorted(raw)),
                securities.c.type == "stock",
                securities.c.listing_status == "listed",
            )
        )
        .scalars()
        .all()
    )
    return sorted(listed)


def listed_sh_sz_codes(conn: Connection, trade_date: dt.date) -> list[str]:
    """Match the market overview's as-of listing rules for SH/SZ stocks."""
    s = securities.c
    h = security_listing_status_history.c
    return list(
        conn.scalars(
            select(s.code)
            .select_from(
                securities.outerjoin(
                    security_listing_status_history,
                    (h.code == s.code)
                    & (h.valid_from <= trade_date)
                    & (h.valid_until.is_(None) | (h.valid_until > trade_date)),
                )
            )
            .where(
                s.type == "stock",
                s.exchange.in_(("SH", "SZ")),
                s.list_date.is_(None) | (s.list_date <= trade_date),
                s.delist_date.is_(None) | (s.delist_date > trade_date),
                func.coalesce(h.listing_status, s.listing_status) == "listed",
            )
            .distinct()
            .order_by(s.code)
        )
    )


def _approved_owners(conn: Connection) -> list[uuid.UUID]:
    return list(
        conn.execute(select(users.c.id).where(users.c.status == "approved").order_by(users.c.id))
        .scalars()
        .all()
    )


def _union_universe(
    conn: Connection, owners: Sequence[uuid.UUID], trade_date: dt.date
) -> list[str]:
    codes: set[str] = set()
    for owner in owners:
        codes.update(daily_universe(conn, owner, trade_date))
    return sorted(codes)


def _empty_stats(
    user_id: uuid.UUID | None,
    window_trading_days: int | None,
    *,
    codes: int = 0,
    inserted: int = 0,
    unchanged: int = 0,
    conflicts: int = 0,
    missing: int = 0,
    suspended: int = 0,
    issues: Sequence[str] = (),
) -> dict[str, object]:
    return {
        "user_id": str(user_id) if user_id is not None else None,
        "window_trading_days": window_trading_days,
        "codes": codes,
        "inserted": inserted,
        "unchanged": unchanged,
        "conflicts": conflicts,
        "missing": missing,
        "suspended": suspended,
        "issues": list(issues),
    }


def _record_run(
    conn: Connection,
    trade_date: dt.date,
    user_id: uuid.UUID | None,
    window_trading_days: int | None,
    *,
    status: str,
    stats: dict[str, object],
    error: str | None = None,
) -> None:
    conn.execute(
        insert(pipeline_runs).values(
            kind=_KIND,
            run_date=trade_date,
            step=_STEP,
            status=status,
            finished_at=dt.datetime.now(dt.UTC),
            stats=stats,
            error=error,
        )
    )


def _as_day(trade_date: dt.date | str) -> dt.date:
    return trade_date if isinstance(trade_date, dt.date) else dt.date.fromisoformat(trade_date)


def _as_user(user_id: uuid.UUID | str | None) -> uuid.UUID | None:
    if user_id is None:
        return None
    return user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))



def backfill_window_days(conn: Connection, trade_date: dt.date, years: int) -> int | None:
    """[start, trade_date] 日历齐全时，返回 (start, trade_date] 的开市日数；否则 None。"""
    if type(years) is not int or years <= 0:
        raise ValueError("years must be a positive integer")
    try:
        start = trade_date.replace(year=trade_date.year - years)
    except ValueError:
        start = trade_date.replace(year=trade_date.year - years, day=28)
    span = (trade_date - start).days + 1
    rows = conn.execute(
        select(trading_calendar.c.date, trading_calendar.c.is_open).where(
            trading_calendar.c.date >= start,
            trading_calendar.c.date <= trade_date,
        )
    ).all()
    if len(rows) != span:
        return None
    present = {row.date for row in rows}
    expected = {start + dt.timedelta(days=offset) for offset in range(span)}
    if present != expected:
        return None
    return sum(1 for row in rows if row.is_open and start < row.date <= trade_date)


def fetch_and_record(
    conn: Connection,
    source: DailyBarsSource,
    *,
    trade_date: dt.date | str,
    user_id: uuid.UUID | str | None,
    window_trading_days: int | None,
    fetched_at: dt.datetime | None = None,
) -> int:
    day = _as_day(trade_date)
    uid = _as_user(user_id)
    if window_trading_days is not None and (
        type(window_trading_days) is not int or window_trading_days <= 0
    ):
        raise ValueError("window_trading_days must be a positive integer")
    if fetched_at is not None and fetched_at.tzinfo is None:
        raise ValueError("fetched_at must be timezone-aware")
    stamp = fetched_at if fetched_at is not None else dt.datetime.now(dt.UTC)
    # 事务由调用方负责，这里不 begin / commit。
    return _run_fetch(conn, source, day, uid, window_trading_days, stamp)


def _run_fetch(
    conn: Connection,
    source: DailyBarsSource,
    day: dt.date,
    uid: uuid.UUID | None,
    window_trading_days: int | None,
    fetched_at: dt.datetime,
) -> int:
    try:
        is_open = covered(conn, day)
    except AppError as exc:
        if exc.details is not None and exc.details.get("issue") == "CALENDAR_NOT_COVERED":
            stats = _empty_stats(uid, window_trading_days, issues=["calendar_not_covered"])
            _record_run(conn, day, uid, window_trading_days, status="skipped", stats=stats)
            return 0
        raise
    if not is_open:
        return 0

    if window_trading_days is None:
        start, end = day, day
        open_days = {day}
    else:
        recent = (
            conn.execute(
                select(trading_calendar.c.date)
                .where(
                    trading_calendar.c.date <= day,
                    trading_calendar.c.is_open.is_(True),
                )
                .order_by(trading_calendar.c.date.desc())
                .limit(window_trading_days)
            )
            .scalars()
            .all()
        )
        if len(recent) < window_trading_days:
            stats = _empty_stats(uid, window_trading_days, issues=["calendar_not_covered"])
            _record_run(conn, day, uid, window_trading_days, status="skipped", stats=stats)
            return 0
        start, end = min(recent), day
        open_days = set(
            conn.execute(
                select(trading_calendar.c.date).where(
                    trading_calendar.c.date >= start,
                    trading_calendar.c.date <= end,
                    trading_calendar.c.is_open.is_(True),
                )
            )
            .scalars()
            .all()
        )

    owners = [uid] if uid is not None else _approved_owners(conn)
    codes = _union_universe(conn, owners, day)
    if not codes:
        stats = _empty_stats(uid, window_trading_days, codes=0)
        _record_run(conn, day, uid, window_trading_days, status="ok", stats=stats)
        return 0

    raw = source.fetch(codes, start, end, "none")
    kept = tuple(bar for bar in raw.bars if bar.trade_date in open_days)
    present = {(bar.code, bar.trade_date) for bar in kept}
    missing_codes: set[str] = {gap.code for gap in raw.gaps}
    missing_pairs = 0
    for code in codes:
        for open_day in open_days:
            if (code, open_day) not in present:
                missing_pairs += 1
                missing_codes.add(code)
    upsert = upsert_daily_bars(
        conn,
        DailyBarsResult(bars=kept, gaps=raw.gaps, halted=raw.halted),
        source=source.name,
        licence_id=None,
        fetched_at=fetched_at,
    )
    missing_issues = [f"daily_bars_missing:{code}" for code in missing_codes]
    issues = sorted(set(missing_issues) | set(upsert.issues))
    suspended = sum(1 for bar in kept if bar.is_suspended)
    status = (
        "partial" if upsert.conflicts or missing_pairs or upsert.blocked_bj_unconfirmed
        or upsert.final_revised else "ok"
    )
    stats = _empty_stats(
        uid,
        window_trading_days,
        codes=len(codes),
        inserted=upsert.inserted,
        unchanged=upsert.unchanged,
        conflicts=upsert.conflicts,
        missing=missing_pairs,
        suspended=suspended,
        issues=issues,
    )
    if upsert.final_confirmed or upsert.final_revised:
        stats.update(final_confirmed=upsert.final_confirmed, final_revised=upsert.final_revised)
    # Unowned fake runs aggregate multiple owners; keep per-target details private.
    if uid is not None:
        details = target_results(raw, codes, open_days, fetched_at)
        record_target_results(stats, details, upsert.issues)
    _record_run(conn, day, uid, window_trading_days, status=status, stats=stats)
    return upsert.inserted


def _validate_task_args(
    trade_date: str, user_id: str | None, window_trading_days: int | None
) -> tuple[dt.date, uuid.UUID | None]:
    day = dt.date.fromisoformat(trade_date)
    if user_id is not None:
        try:
            uid = uuid.UUID(user_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("user_id must be a UUID string") from exc
    else:
        uid = None
    if window_trading_days is not None and (
        type(window_trading_days) is not int or window_trading_days <= 0
    ):
        raise ValueError("window_trading_days must be a positive integer")
    return day, uid


def daily_bars_recover_task(
    settings: Settings, trade_date: str, user_id: str, codes: list[str], recovery: str,
    *, approved_scope: str | None = None, frozen_targets: dict[str, OwnerTarget] | None = None,
    max_calls: int | None = None, approved_on: str | None = None,
) -> int:
    from app.ingest import daily_bars as ingest
    from app.ingest import daily_lists
    from app.ingest.daily_bars_plan import BEIJING
    from app.marketdata import daily_bars_outbox
    from app.marketdata import daily_bars_recovery as rules
    from app.workers.jobs import _engine

    unapproved = daily_bars_outbox.RECOVERY_APPROVED_AT.get() is None
    day, uid = _validate_task_args(trade_date, user_id, 1)
    if uid is None:
        raise ValueError("user_id is required for recovery")
    if settings.daily_bars_source != "mairui":
        raise ValueError("recovery requires the mairui outbox")
    if (
        not isinstance(codes, list) or not codes
        or any(not isinstance(code, str) or not code for code in codes)
    ):
        raise ValueError("codes must be a nonempty list of nonempty strings")
    if not isinstance(recovery, str) or not recovery:
        raise ValueError("recovery tag is required")
    if (
        day != rules.DAY or recovery != rules.TAG or not isinstance(frozen_targets, dict)
        or approved_scope != rules.digest(day, recovery, frozen_targets)
        or type(max_calls) is not int or not 0 < len(set(codes)) <= max_calls
    ):
        return 0
    target = frozen_targets.get(str(uid))
    if (
        not isinstance(target, dict) or not isinstance(target.get("licence_id"), str)
        or not isinstance(target.get("codes"), list)
        or not all(isinstance(code, str) for code in target["codes"])
        or not set(codes) <= set(target["codes"])
    ):
        return 0
    approval = {
        "approved_scope": approved_scope, "frozen_targets": frozen_targets,
        "max_calls": max_calls, "approved_on": approved_on,
    }
    with _engine(settings).begin() as conn:
        def blocked() -> bool:
            now = daily_bars_outbox.utcnow()
            return (
                approved_on != now.astimezone(BEIJING).date().isoformat()
                or daily_lists.STOP.exists() or ingest.HALT.exists() or ingest.ROUTINE_HALT.exists()
                or rules.window_issue(conn, day, now) is not None
                or not conn.scalar(select(trading_calendar.c.is_open).where(
                    trading_calendar.c.date == day
                ))
            )

        if not unapproved and blocked():
            return 0
        daily_bars_outbox.enqueue(
            conn, trade_date=day, user_id=uid, window_trading_days=1,
            batch_kind="backfill", codes=codes, recovery=recovery, approval=approval,
        )
        if not unapproved and blocked():
            raise DeliveryExpiredError
    return 0


def daily_bars_fetch_task(
    settings: Settings,
    trade_date: str,
    user_id: str | None = None,
    window_trading_days: int | None = None,
    batch_kind: str = "daily",
    batch_seq: int = 0,
    codes: list[str] | None = None,
    universe: str | None = None,
    call_cap: object = _NO_CALL_CAP,
) -> int:
    from app.ingest.daily_bars import validate_backfill_universe
    from app.marketdata import daily_bars_outbox
    from app.workers.jobs import _engine

    cap = None if call_cap is _NO_CALL_CAP else daily_bars_outbox.parse_call_cap(call_cap)
    validate_backfill_universe(
        universe, batch_kind, codes,
        capped_list=cap is not None, window_trading_days=window_trading_days,
    )
    day, uid = _validate_task_args(trade_date, user_id, window_trading_days)
    if batch_kind == "backfill" and window_trading_days is None:
        raise ValueError("window_trading_days is required for backfill")
    stamp = None
    if universe is not None:
        from app.ingest.daily_bars_plan import BEIJING

        stamp = daily_bars_outbox.utcnow()
        expected = DELIVERY_DAY.get()
        if expected is not None and stamp.astimezone(BEIJING).date() != expected:
            raise DeliveryExpiredError
    engine = _engine(settings)
    try:
        with engine.begin() as conn:
            if settings.daily_bars_source == "mairui":
                from functools import partial

                enqueue = daily_bars_outbox.enqueue
                enqueue_intent = enqueue if stamp is None else partial(enqueue, now=stamp)
                enqueue_intent(
                    conn, trade_date=day, user_id=uid, window_trading_days=window_trading_days,
                    batch_kind=batch_kind, batch_seq=batch_seq, codes=codes, universe=universe,
                    call_cap=cap,
                )
                # The worker schedules only; inserted bars remain zero until ingest consumes.
                return 0
            with daily_bars_outbox._guard_delivery_writes(conn, universe):
                if settings.daily_bars_source == "off":
                    stats = _empty_stats(uid, window_trading_days, issues=["daily_bars_source_off"])
                    _record_run(conn, day, uid, window_trading_days, status="skipped", stats=stats)
                    return 0
                return fetch_and_record(
                    conn,
                    FakeDailyBarsSource(),
                    trade_date=day,
                    user_id=uid,
                    window_trading_days=window_trading_days,
                )
    except DeliveryExpiredError:
        raise
    except Exception as exc:
        with engine.begin() as conn, daily_bars_outbox._guard_delivery_writes(conn, universe):
            _record_run(
                conn,
                day,
                uid,
                window_trading_days,
                status="failed",
                stats=_empty_stats(uid, window_trading_days),
                error=type(exc).__name__,
            )
        raise


_BIND_BATCH: Final[int] = 5000
_BIND_KEYS: Final[tuple[str, ...]] = ("code", "trade_date", "adj_type")


def update_mairui_source_licence_id(
    conn: Connection,
    keys: Sequence[tuple[str, dt.date, str]],
    *,
    match: uuid.UUID | None,
    value: uuid.UUID | None,
    apply: bool,
) -> int:
    """T-B141：只改 mairui 行的 source_licence_id（绑定、改绑或回滚）。"""
    return upsert_daily_bars(
        conn, source="mairui", licence_id=value,
        source_licence_update=SourceLicenceUpdate(keys, match, apply),
    ).licence_rows
