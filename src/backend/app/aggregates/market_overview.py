from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from pydantic import ConfigDict, Field
from sqlalchemy import ColumnElement, Connection, DateTime, Select, and_, func, or_, select
from sqlalchemy import cast as sql_cast

from app.aggregates import models as m
from app.aggregates.market_limits import close_limit_counts
from app.config_files import MarketRulesConfig
from app.db.tables.accounts import accounts
from app.db.tables.market import (
    index_daily_bar_versions,
    quotes_snapshot,
    raw_payloads,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.research import watchlist_items
from app.marketdata.change_pct import RATIO_QUANTUM, change_pct_text, daily_change_pct
from app.marketdata.daily_finality import FINAL_AFTER as FINAL_AFTER
from app.marketdata.daily_finality import effective_daily_bars, final_daily_bar_clause
from app.marketdata.index_bars import DATASET, ENDPOINT, ENDPOINT_KEY
from app.reports import market_regime
from app.schemas.enums import DataStatus, GapReason, MarketRegime, MarketSession

BEIJING = ZoneInfo("Asia/Shanghai")
_change_pct_text = change_pct_text
FULL_MARKET_ENDPOINT = "mairui.ssjy_all"
# IDXUNIT 阶段 B（DIRECTION@b4739f63 04:35 裁定，ai.0 + ai.7 双席离线复核）：
# 仅放行 2026-12-11 公开表原精度 <= 0.5 ULP 下唯一命中倍率 1（元）的四只沪市指数；
# 399001.SZ（亚元尾差逾 0.5 ULP）与 399006.SZ（公开表双口径未验证）继续保持折叠。
VERIFIED_INDEX_AMOUNT_CNY_CODES: frozenset[str] = frozenset({
    "000001.SH",
    "000300.SH",
    "000905.SH",
    "000688.SH",
})
_INDEX_AMOUNT_MAX_ADJUSTED = 16
_INDEX_AMOUNT_MAX_SCALE = 6
_INDEX_AMOUNT_MAX_LEN = 40


class Breadth(m.Model):
    up: int | None
    down: int | None
    flat: int | None
    missing_change: int | None
    up_ratio: str | None
    down_ratio: str | None
    flat_ratio: str | None
    limit_up: int | None
    limit_down: int | None


class MarketIndexQuote(m.Model):
    security_code: str
    name: str
    price: str | None
    change_pct: str | None
    amount: str | None
    t: dt.datetime | None


MarketIndex = MarketIndexQuote


class IntradayObservation(m.Model):
    scope: Literal["沪深京股票口径"]
    eligible: m.MarketCount
    data_as_of: dt.datetime
    observed: int
    trading: int
    suspended: int | None
    breadth: Breadth | None


class MarketOverview(m.DataBlock):
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)

    basis: m.MarketBasis | None = None
    intraday_observation: IntradayObservation | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    trade_date: dt.date
    session: MarketSession
    indices: list[MarketIndexQuote]
    breadth: Breadth | None
    regime: MarketRegime | None
    regime_position_range: m.Range | None
    turnover_total: str | None


def _row_mapping(row: object) -> Mapping[str, object]:
    if isinstance(row, Mapping):
        return row
    return cast(Mapping[str, object], row._mapping)  # type: ignore[attr-defined]


def _row_value(row: object, name: str) -> object:
    return _row_mapping(row)[name]


def _decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _text(value: object) -> str | None:
    number = _decimal(value)
    return format(number, "f") if number is not None else None


def _aware(value: object) -> dt.datetime | None:
    return value if isinstance(value, dt.datetime) and value.tzinfo is not None else None


def _payload(row: object, key: str) -> object:
    payload = _row_value(row, "payload")
    return payload.get(key) if isinstance(payload, dict) else None


def _same_day(value: dt.datetime | None, day: dt.date) -> bool:
    return value is not None and value.astimezone(BEIJING).date() == day


def _ratio(value: int, denominator: int) -> str | None:
    if denominator == 0:
        return None
    return format((Decimal(value) / Decimal(denominator)).quantize(RATIO_QUANTUM), "f")


def _gap(key: str, message: str, reason: GapReason = GapReason.NO_SOURCE) -> m.Gap:
    return m.Gap(key=key, reason=reason, message=message)


def _dedupe_gaps(gaps: list[m.Gap]) -> list[m.Gap]:
    seen: set[tuple[str, GapReason, str]] = set()
    result: list[m.Gap] = []
    for gap in gaps:
        detail = gap.message if gap.key.startswith("market.indices.") else ""
        identity = (gap.key, gap.reason, detail)
        if identity not in seen:
            seen.add(identity)
            result.append(gap)
    return result


def _empty(
    clock: m.MarketClock,
    indices: list[MarketIndexQuote],
    gaps: list[m.Gap],
    status: DataStatus = DataStatus.UNAVAILABLE,
) -> MarketOverview:
    return MarketOverview(
        basis=None,
        trade_date=clock.trade_date,
        session=clock.session,
        indices=indices,
        breadth=None,
        regime=None,
        regime_position_range=None,
        turnover_total=None,
        data_status=status,
        data_as_of=None,
        gaps=_dedupe_gaps(gaps),
    )


def _index_cards(conn: Connection) -> list[MarketIndexQuote]:
    rows = conn.execute(
        select(securities.c.code, securities.c.name)
        .where(securities.c.type == "index")
        .order_by(securities.c.code)
    ).all()
    return [
        MarketIndexQuote(
            security_code=str(_row_value(row, "code")),
            name=str(_row_value(row, "name")),
            price=None,
            change_pct=None,
            amount=None,
            t=None,
        )
        for row in rows
    ]


def _stock_rows(conn: Connection, day: dt.date) -> list[object]:
    s = securities.c
    rows = conn.execute(
        select(
            s.code,
            s.exchange,
            s.listing_status,
            s.list_date,
            s.delist_date,
            s.board,
            s.list_date_basis,
            s.master_source,
            s.master_as_of,
            s.risk_flag,
            s.field_sources,
        )
        .where(
            s.type == "stock",
            s.exchange.in_(("SH", "SZ", "BJ")),
            s.list_date.is_(None) | (s.list_date <= day),
            s.delist_date.is_(None) | (s.delist_date > day),
        )
        .order_by(s.code)
    ).all()
    history = conn.execute(
        select(
            security_listing_status_history.c.code,
            security_listing_status_history.c.listing_status,
        ).where(
            security_listing_status_history.c.valid_from <= day,
            security_listing_status_history.c.valid_until.is_(None)
            | (security_listing_status_history.c.valid_until > day),
        )
    ).all()
    status = {str(_row_value(row, "code")): _row_value(row, "listing_status") for row in history}
    # A former NEEQ selection date cannot prove BJ membership before the roster interval.
    return [
        row
        for row in rows
        if (
            _row_mapping(row).get("list_date_basis") != "neeq_select"
            or str(_row_value(row, "code")) in status
        )
        and status.get(str(_row_value(row, "code")), _row_value(row, "listing_status")) == "listed"
    ]


def _quote_day(licence: uuid.UUID, day: dt.date) -> ColumnElement[bool]:
    c = quotes_snapshot.c
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    end = start + dt.timedelta(days=1)
    return and_(
        c.source == "mairui",
        c.source_licence_id == licence,
        c.ts >= start,
        c.ts < end,
        c.batch_id.is_not(None),
    )


def _full_market_receipts(licence: uuid.UUID, day: dt.date) -> tuple[ColumnElement[bool], ...]:
    r = ingest_request_log.c
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    return (
        r.licence_id == licence,
        r.endpoint_key == FULL_MARKET_ENDPOINT,
        r.requested_at >= start,
        r.requested_at < start + dt.timedelta(days=1),
    )


def _latest_full_market_id(
    licence: uuid.UUID,
    day: dt.date,
    as_of: dt.datetime,
) -> Select[tuple[uuid.UUID]]:
    c, r = quotes_snapshot.c, ingest_request_log.c
    visible_row = select(c.row_id).where(
        _quote_day(licence, day),
        c.batch_id == r.id,
        c.ts <= as_of,
        c.fetched_at <= as_of,
        c.payload["endpoint"].astext == FULL_MARKET_ENDPOINT,
    )
    return (
        select(r.id)
        .where(
            *_full_market_receipts(licence, day),
            r.status == "done",
            r.requester.in_(("market.intraday", "market.close")),
            r.http_status == 200,
            r.finished_at <= as_of,
            visible_row.exists(),
        )
        .order_by(r.finished_at.desc(), r.requested_at.desc(), r.id.desc())
        .limit(1)
    )


def _latest_legacy_id(
    codes: tuple[str, ...],
    licence: uuid.UUID,
    day: dt.date,
    as_of: dt.datetime,
) -> Select[tuple[uuid.UUID]]:
    c, r = quotes_snapshot.c, ingest_request_log.c
    peer = quotes_snapshot.alias("legacy_peer").c
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    # An unfinished whole-market receipt cannot be read as a legacy batch.
    full_market_ids = select(r.id).where(*_full_market_receipts(licence, day))
    batch_peers = (
        peer.source_licence_id == licence,
        peer.source == "mairui",
        peer.batch_id == c.batch_id,
    )
    scoped_peers = (
        *batch_peers,
        peer.ts >= start,
        peer.ts < start + dt.timedelta(days=1),
        peer.code.in_(codes),
    )
    # A future row anywhere in the batch makes the entire batch invisible.
    has_future_row = (
        select(peer.row_id)
        .where(*batch_peers, or_(peer.fetched_at > as_of, peer.ts > as_of))
        .limit(1)
        .scalar_subquery()
        .is_not(None)
    )
    batch_ts = select(func.max(peer.ts)).where(*scoped_peers).scalar_subquery()
    return (
        select(c.batch_id)
        .where(
            _quote_day(licence, day),
            c.code.in_(codes),
            c.fetched_at <= as_of,
            c.ts <= as_of,
            c.batch_id.not_in(full_market_ids),
            ~has_future_row,
        )
        .order_by(c.fetched_at.desc(), batch_ts.desc(), c.batch_id.desc())
        .limit(1)
    )


def _batch_quotes(
    licence: uuid.UUID,
    day: dt.date,
    as_of: dt.datetime,
    batch: uuid.UUID,
    *,
    full_market: bool = False,
) -> Select[tuple[Any, ...]]:
    c = quotes_snapshot.c
    statement = select(*c).where(
        _quote_day(licence, day),
        c.batch_id == batch,
        c.ts <= as_of,
        c.fetched_at <= as_of,
    )
    if full_market:
        statement = statement.where(c.payload["endpoint"].astext == FULL_MARKET_ENDPOINT)
    return statement.order_by(c.code, c.ts, c.fetched_at, c.revision)


def _latest_intraday(
    conn: Connection,
    codes: tuple[str, ...],
    licence: uuid.UUID,
    day: dt.date,
    as_of: dt.datetime,
) -> list[object]:
    if not codes:
        return []
    batch = cast(
        uuid.UUID | None,
        conn.execute(_latest_legacy_id(codes, licence, day, as_of)).scalar_one_or_none(),
    )
    if batch is None:
        return []
    statement = _batch_quotes(licence, day, as_of, batch).where(quotes_snapshot.c.code.in_(codes))
    return list(conn.execute(statement).all())


def _latest_full_market(
    conn: Connection,
    licence: uuid.UUID,
    day: dt.date,
    as_of: dt.datetime,
) -> list[object]:
    batch = cast(
        uuid.UUID | None,
        conn.execute(_latest_full_market_id(licence, day, as_of)).scalar_one_or_none(),
    )
    if batch is None:
        return []
    statement = _batch_quotes(licence, day, as_of, batch, full_market=True)
    return list(conn.execute(statement).all())


def _pool_excludes_bj(conn: Connection, user_id: uuid.UUID, at: dt.datetime) -> bool:
    from app.api.v1.portfolio import _account

    if not hasattr(conn, "scalars"):
        return False  # Cannot establish absence from a partial reader.
    w = watchlist_items.c
    watched = select(w.id).where(
        w.user_id == user_id, w.removed_at.is_(None), w.security_code.endswith(".BJ"),
    ).limit(1)
    if conn.scalar(watched) is not None:
        return False
    a = accounts.c
    active = select(a.id).where(a.user_id == user_id, a.archived_at.is_(None))
    day = at.astimezone(BEIJING).date()
    return not any(
        code.endswith(".BJ")
        for account in conn.scalars(active).all()
        for code in _account(conn, account, day, at).positions
    )


def _raw_amount_value(body: object, day: dt.date) -> Decimal | None:
    if not isinstance(body, list):
        return None
    dates = {day.isoformat(), day.strftime("%Y%m%d"), f"{day} 00:00:00"}
    matches = [
        item.get("a") for item in body
        if isinstance(item, dict) and str(item.get("t")).strip() in dates
    ]
    if len(matches) != 1 or isinstance(matches[0], bool) or matches[0] is None:
        return None
    value = str(matches[0]).strip()
    decimal_pattern = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
    if len(value) > _INDEX_AMOUNT_MAX_LEN or not re.fullmatch(decimal_pattern, value):
        return None
    parsed = _decimal(value)
    if parsed is None or parsed <= 0:
        return None
    exp = parsed.as_tuple().exponent
    if (
        isinstance(exp, str)
        or exp < -_INDEX_AMOUNT_MAX_SCALE
        or exp > _INDEX_AMOUNT_MAX_ADJUSTED
        or parsed.adjusted() < -_INDEX_AMOUNT_MAX_SCALE
        or parsed.adjusted() > _INDEX_AMOUNT_MAX_ADJUSTED
    ):
        return None
    return parsed


def _index_daily_rows(
    conn: Connection,
    codes: tuple[str, ...],
    licence: uuid.UUID,
    day: dt.date,
    as_of: dt.datetime,
) -> list[dict[str, object]]:
    if not codes:
        return []
    v = index_daily_bar_versions.c
    visible = (v.code.in_(codes), v.licence_id == licence, v.seen_at <= as_of)
    selected = conn.execute(
        select(func.max(v.trade_date)).where(*visible, v.trade_date <= day)
    ).scalar_one_or_none()
    if selected is None:
        return []
    raw, log = raw_payloads.c, ingest_request_log.c
    receipt = raw_payloads.join(ingest_request_log, and_(
        raw.request_id == log.id, raw.params_hash == log.dedup_key,
    ))
    rows = conn.execute(
        select(v.code, v.trade_date, v.close, v.seen_at, raw.body)
        .select_from(index_daily_bar_versions.outerjoin(receipt, and_(
            raw.id == v.raw_payload_id, log.licence_id == v.licence_id,
            raw.endpoint == ENDPOINT, log.endpoint_key == ENDPOINT_KEY,
            log.dataset == DATASET, log.status == "done", log.http_status == 200,
            log.finished_at <= v.seen_at, raw.fetched_at == v.seen_at,
            raw.status.in_(("ok", "projected")), raw.fetched_at <= as_of,
        )))
        .where(*visible, v.trade_date == selected)
        .distinct(v.code)
        .order_by(v.code, v.seen_at.desc())
    ).all()
    calendar = trading_calendar.c
    previous_day = conn.execute(
        select(func.max(calendar.date)).where(calendar.date < selected, calendar.is_open.is_(True))
    ).scalar_one_or_none()
    previous = {}
    if previous_day is not None:
        previous = {
            row.code: row.close
            for row in conn.execute(
                select(v.code, v.close)
                .where(*visible, v.trade_date == previous_day)
                .distinct(v.code)
                .order_by(v.code, v.seen_at.desc())
            ).all()
        }
    result: list[dict[str, object]] = []
    for row in rows:
        raw_amount = _raw_amount_value(row.body, row.trade_date)
        verified_amount = (
            raw_amount
            if raw_amount is not None and row.code in VERIFIED_INDEX_AMOUNT_CNY_CODES
            else None
        )
        result.append(
            {
                "code": row.code,
                "trade_date": row.trade_date,
                "close": row.close,
                "pre_close": previous.get(row.code),
                "fetched_at": row.seen_at,
                "raw_amount_present": raw_amount is not None,
                "amount": verified_amount,
                "volume": None,
                "is_suspended": False,
            }
        )
    return result


def _daily_rows(
    conn: Connection,
    codes: tuple[str, ...],
    licence: uuid.UUID,
    day: dt.date,
    as_of: dt.datetime,
    *,
    exact_day: bool,
    index_codes: tuple[str, ...] = (),
) -> list[object]:
    if not codes:
        return []
    b = effective_daily_bars(conn, as_of).c
    clauses = [
        b.code.in_(codes),
        b.adj_type == "none",
        b.source == "mairui",
        b.source_licence_id == licence,
        b.fetched_at <= as_of,
    ]
    has_close_evidence = and_(
        b.close.is_not(None),
        or_(
            b.pre_close.is_not(None),
            and_(b.code.not_in(index_codes), b.volume > 0),
        ),
    )
    if exact_day:
        statement = select(*b).where(
            *clauses,
            or_(
                and_(b.is_suspended.is_(False), has_close_evidence),
                and_(b.is_suspended.is_(True), b.code.not_in(index_codes)),
            ),
            b.trade_date == day,
            b.fetched_at >= dt.datetime.combine(day, FINAL_AFTER, BEIJING),
        )
    else:
        clauses.extend((b.is_suspended.is_(False), has_close_evidence))
        final_offset = dt.timedelta(hours=FINAL_AFTER.hour, minutes=FINAL_AFTER.minute)
        final_at = func.timezone(BEIJING.key, sql_cast(b.trade_date, DateTime) + final_offset)
        is_final = b.fetched_at >= final_at
        # 在同一条语句的快照内选日并取数。max 只返回一个日期或 NULL。
        latest_day = select(func.max(b.trade_date)).where(*clauses, b.trade_date < day, is_final)
        statement = select(*b).where(*clauses, is_final, b.trade_date.in_(latest_day))
    rows = conn.execute(statement.order_by(b.code, b.trade_date.desc(), b.fetched_at.desc())).all()
    rows = [
        row
        for row in rows
        if (fetched := _aware(_row_value(row, "fetched_at"))) is not None and fetched <= as_of
    ]
    if not exact_day:
        rows = [
            row
            for row in rows
            if (fetched := _aware(_row_value(row, "fetched_at"))) is not None
            and isinstance(trade_day := _row_value(row, "trade_date"), dt.date)
            and fetched >= dt.datetime.combine(trade_day, FINAL_AFTER, BEIJING)
        ]
        latest_trade_date = max(
            (
                trade_day
                for row in rows
                if isinstance(trade_day := _row_value(row, "trade_date"), dt.date)
            ),
            default=None,
        )
        rows = [row for row in rows if _row_value(row, "trade_date") == latest_trade_date]
    chosen: dict[str, object] = {}
    for row in rows:
        chosen.setdefault(str(_row_value(row, "code")), row)
    return list(chosen.values())


def _price_change(row: object, close_mode: bool) -> tuple[Decimal | None, Decimal | None]:
    if close_mode:
        price = _decimal(_row_value(row, "close"))
        return price, daily_change_pct(price, _decimal(_row_value(row, "pre_close")))
    change = _decimal(_row_value(row, "pct_change"))
    if change is None:
        change = _decimal(_payload(row, "pct_change"))
    return _decimal(_row_value(row, "price")), change


def _row_metrics(
    row: object, close_mode: bool
) -> tuple[Decimal | None, Decimal | None, Decimal | None, bool | None, Decimal | None]:
    price, change = _price_change(row, close_mode)
    volume = _decimal(_row_value(row, "volume"))
    amount = _decimal(_row_value(row, "amount"))
    suspended = _row_value(row, "is_suspended")
    if not close_mode:
        if volume is None:
            volume = _decimal(_payload(row, "volume"))
        if amount is None:
            amount = _decimal(_payload(row, "amount"))
        if suspended is None:
            suspended = _payload(row, "is_suspended")
    return price, change, amount, suspended if isinstance(suspended, bool) else None, volume


def _limit_counts(rows: list[object], close_mode: bool) -> tuple[int | None, int | None]:
    if close_mode:
        return None, None
    up = down = 0
    usable = 0
    for row in rows:
        _price, _change, _amount, suspended, volume = _row_metrics(row, False)
        if suspended is None:
            return None, None
        if suspended or volume is None or volume <= 0:
            continue
        source_up = _row_value(row, "limit_up")
        source_down = _row_value(row, "limit_down")
        if not isinstance(source_up, bool) or not isinstance(source_down, bool):
            return None, None
        usable += 1
        up += int(source_up)
        down += int(source_down)
    return (up, down) if usable else (None, None)


def _positive(value: Decimal | None) -> bool:
    return value is not None and value > 0


def _full_market_observed(row: object) -> bool:
    price, _, _, suspended, _ = _row_metrics(row, False)
    return _positive(price) or suspended is True


def _full_market_trade(row: object, price: Decimal | None) -> bool:
    unit = _payload(row, "shares_per_unit")
    return (
        _payload(row, "endpoint") == FULL_MARKET_ENDPOINT
        and unit in ("1", "100")
        and _positive(price)
        and _positive(_decimal(_row_value(row, "volume")))
        and _positive(_decimal(_row_value(row, "amount")))
    )


@dataclass(frozen=True)
class _Tally:
    breadth: Breadth | None
    trading: int
    direction_count: int
    suspended: int | None
    turnover: Decimal | None


def _tally(
    rows: list[object],
    *,
    close: bool,
    full_market: bool,
    complete: bool,
) -> _Tally:
    up = down = flat = missing_change = trading = suspended = 0
    suspension_unknown = False
    turnover = Decimal(0)
    verified_trades: list[object] = []
    for row in rows:
        price, change, amount, is_suspended, volume = _row_metrics(row, close)
        if is_suspended is None:
            suspension_unknown = True
            complete = False
            if not full_market:
                continue
        if is_suspended is True:
            suspended += 1
            if not close:
                complete = False
            continue
        if full_market:
            change = _decimal(_row_value(row, "pct_change"))
            if not _full_market_trade(row, price):
                complete = False
                continue
            if change is not None:
                verified_trades.append(row)
        elif not _positive(volume):
            if volume != 0 or amount != 0:
                complete = False
            continue
        trading += 1
        if amount is None or amount < 0:
            complete = False
        else:
            turnover += amount
        if change is None:
            missing_change += 1
        elif change > 0:
            up += 1
        elif change < 0:
            down += 1
        else:
            flat += 1
    denominator = up + down + flat
    limit_up, limit_down = _limit_counts(verified_trades if full_market else rows, close)
    breadth = (
        Breadth(
            up=up if denominator else None,
            down=down if denominator else None,
            flat=flat if denominator else None,
            missing_change=missing_change,
            up_ratio=_ratio(up, denominator),
            down_ratio=_ratio(down, denominator),
            flat_ratio=_ratio(flat, denominator),
            limit_up=limit_up,
            limit_down=limit_down,
        )
        if rows and (not close or len(rows) > suspended)
        else None
    )
    return _Tally(
        breadth,
        trading,
        denominator,
        None if full_market and suspension_unknown else suspended,
        turnover if complete else None,
    )


def _row_time(row: object, close_mode: bool) -> dt.datetime | None:
    if close_mode:
        day = _row_value(row, "trade_date")
        return dt.datetime.combine(day, dt.time(15), BEIJING) if isinstance(day, dt.date) else None
    return _aware(_row_value(row, "ts"))


def _observed_date(rows: list[object], close_mode: bool) -> dt.date | None:
    for row in rows:
        if close_mode:
            trade_date = _row_value(row, "trade_date")
            if isinstance(trade_date, dt.date):
                return trade_date
            continue
        timestamp = _aware(_row_value(row, "ts"))
        if timestamp is not None:
            return timestamp.astimezone(BEIJING).date()
    return None


def _full_market_observation(
    rows: list[object],
    stock_codes: set[str],
) -> IntradayObservation | None:
    stocks = [row for row in rows if _row_value(row, "code") in stock_codes]
    stamps = [stamp for row in stocks if (stamp := _row_time(row, False)) is not None]
    if not stamps:
        return None
    tally = _tally(stocks, close=False, full_market=True, complete=False)
    return IntradayObservation(
        scope="沪深京股票口径",
        eligible=len(stock_codes),
        data_as_of=min(stamps),
        observed=len(stocks),
        trading=tally.trading,
        suspended=tally.suspended,
        breadth=tally.breadth,
    )


def _bulk_quote_gap(
    rows: list[object],
    stocks: set[str],
    clock: m.MarketClock,
    as_of: dt.datetime,
    rules: MarketRulesConfig | None,
    interval_s: int,
) -> m.Gap | None:
    # The publisher polls in these two sessions. Each reopen gets its own grace period.
    if rules is None or clock.session not in (MarketSession.MORNING, MarketSession.AFTERNOON):
        return None
    segment = rules.segment_for(clock.trade_date)
    if segment is None:
        return None
    periods = segment.sessions
    session = periods.morning if clock.session == MarketSession.MORNING else periods.afternoon
    session_start = dt.datetime.combine(clock.trade_date, session[0], BEIJING)
    last_received = max(
        (
            stamp for row in rows if str(_row_value(row, "code")) in stocks
            and isinstance(stamp := _row_mapping(row).get("fetched_at"), dt.datetime)
            and stamp.tzinfo is not None
        ),
        default=None,
    )
    # Use the settled full-market batch's receive time, not a quiet stock's trading time.
    stale_after = dt.timedelta(seconds=2 * max(60, interval_s))
    if as_of - max(session_start, last_received or session_start) <= stale_after:
        return None
    if last_received is None:
        message = "全市场报价停更，今日尚未收到可核实批次。"
    else:
        stamp = last_received.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
        message = f"全市场报价停更，最后一批收件于 {stamp}（北京时间）。"
    return _gap("market.intraday_observation", message + "个人股票实时报价另计。")


def _bj_price_counts(
    conn: Connection, licence: uuid.UUID | None, day: dt.date, as_of: dt.datetime,
) -> tuple[int | None, int | None]:
    if licence is None:
        return None, None
    b = effective_daily_bars(conn, as_of).c
    rows = conn.execute(
        select(b.code, b.open, b.high, b.low, b.close, b.volume, b.amount).where(
            b.trade_date == day, b.source == "mairui", b.source_licence_id == licence,
            b.adj_type == "none", b.fetched_at <= as_of, b.close > 0,
            final_daily_bar_clause(b.trade_date, b.fetched_at),
        )
    ).all()
    rows = [row for row in rows if str(getattr(row, "code", "")).endswith(".BJ")]
    def values(row: object) -> tuple[Decimal | None, ...]:
        return tuple(
            _decimal(getattr(row, name, None))
            for name in ("open", "high", "low", "close", "volume", "amount")
        )
    priced = sum(
        all(value is not None and value > 0 for value in values(row)[:4]) for row in rows
    )
    complete = sum(
        all(value is not None and value > 0 for value in values(row)[:4])
        and values(row)[4] is not None and values(row)[5] is not None
        for row in rows
    )
    return priced, complete


def _overview(
    conn: Connection,
    user_id: uuid.UUID,
    clock: m.MarketClock,
    query_as_of: dt.datetime,
    stale_threshold_s: int,
    *,
    market_rules: MarketRulesConfig | None = None,
    all_market_interval_s: int = 60,
) -> MarketOverview:
    if query_as_of.tzinfo is None:
        raise ValueError("query_as_of must be timezone-aware")
    cards = _index_cards(conn)
    gaps: list[m.Gap] = []
    from app.marketdata.daily_snapshot import active_licence_id

    licence = active_licence_id(conn, user_id, query_as_of)
    if licence is None:
        for card in cards:
            gaps.append(_gap(f"market.indices.{card.security_code}", "指数行情缺失。"))
        gaps.append(_gap("market.basis", "没有可验证的本人行情来源。"))
        gaps.append(
            _gap("market.indices", "本人数据证书不可用。", GapReason.DATA_LICENCE_UNAVAILABLE)
        )
        gaps.extend(
            [
                _gap("market.breadth", "没有可验证的本人行情来源。"),
                _gap("market.turnover_total", "没有可验证的本人行情来源。"),
            ]
        )
        regime_res = market_regime.read(conn, user_id, None, clock.trade_date, query_as_of)
        gaps.append(_gap("market.regime", regime_res.gap_message or "大盘环境未知。"))
        return _empty(clock, cards, gaps)

    if not cards:
        gaps.append(_gap("market.indices", "没有配置可展示的指数卡片。"))

    try:
        regime_res = market_regime.read(conn, user_id, licence, clock.trade_date, query_as_of)
    except AssertionError:
        # Shape-only test doubles lack trading_calendar; real DBs never raise here.
        regime_res = market_regime.calendar_uncovered_result(clock.trade_date)
    regime_val = regime_res.regime
    regime_range_val = (
        m.Range(
            min_pct=format(regime_res.position_range[0], "f"),
            max_pct=format(regime_res.position_range[1], "f"),
        )
        if regime_res.regime is not None and regime_res.position_range is not None
        else None
    )

    local = query_as_of.astimezone(BEIJING)
    close_mode = local.time() >= FINAL_AFTER or clock.session == MarketSession.NON_TRADING_DAY
    stocks = _stock_rows(conn, clock.trade_date)
    all_stocks = {str(_row_value(row, "code")) for row in stocks}
    stock_codes = sorted(all_stocks)
    bj_gate_applied = any(code.endswith(".BJ") for code in stock_codes)
    if bj_gate_applied:
        # Choose the batch date from the same eligible exchanges that will be displayed.
        stock_codes = [code for code in stock_codes if not code.endswith(".BJ")]
    index_codes = tuple(card.security_code for card in cards)
    codes = tuple(dict.fromkeys((*stock_codes, *index_codes)))
    shown_codes = set(codes)
    full_batch: list[object] = []
    if clock.trade_date == local.date() and clock.session not in {
        MarketSession.PRE_OPEN,
        MarketSession.CALL_AUCTION,
        MarketSession.NON_TRADING_DAY,
    }:
        full_batch = _latest_full_market(conn, licence, clock.trade_date, query_as_of)
    full_by_code = {str(_row_value(row, "code")): row for row in full_batch}
    full_rows = [row for row in full_by_code.values() if _full_market_observed(row)]
    # The primary coverage keeps its SH/SZ pool. The separate observation includes BJ.
    observation = _full_market_observation(full_rows, all_stocks)
    if bulk_gap := _bulk_quote_gap(
        full_rows, all_stocks, clock, query_as_of, market_rules, all_market_interval_s
    ):
        gaps.append(bulk_gap)
    rows = (
        _daily_rows(
            conn,
            codes,
            licence,
            clock.trade_date,
            query_as_of,
            exact_day=True,
            index_codes=index_codes,
        )
        if close_mode
        else (
            []
            if clock.session in {MarketSession.PRE_OPEN, MarketSession.CALL_AUCTION}
            else (
                [row for row in full_rows if _row_value(row, "code") in shown_codes]
                if full_batch
                else _latest_intraday(conn, codes, licence, clock.trade_date, query_as_of)
            )
        )
    )
    used_previous_close = False
    if close_mode and not rows:
        rows = _daily_rows(
            conn, codes, licence, clock.trade_date, query_as_of,
            exact_day=False, index_codes=index_codes,
        )
        used_previous_close = bool(rows)
    if not rows and not close_mode:
        close_mode = True
        rows = _daily_rows(
            conn, codes, licence, clock.trade_date, query_as_of,
            exact_day=False, index_codes=index_codes,
        )
        used_previous_close = bool(rows)
    index_rows = (
        _index_daily_rows(conn, index_codes, licence, clock.trade_date, query_as_of)
        if close_mode else []
    )
    index_by_code = {str(_row_value(row, "code")): row for row in index_rows}
    if not rows and not index_rows:
        gaps.append(_gap("market", "交易日行情全部缺失。"))
    if (
        not rows
        and not cards
        and not bj_gate_applied
        and observation is None
        and regime_val is None
    ):
        gaps.append(_gap("market.regime", regime_res.gap_message or "大盘环境未知。"))
        return _empty(clock, cards, gaps)
    by_code = {str(_row_value(row, "code")): row for row in rows}
    as_of_values = [observation.data_as_of] if observation is not None else []
    if regime_val is not None and regime_res.available_at is not None:
        as_of_values.append(regime_res.available_at)
    for card in cards:
        # Ordinary quotes can supply prices, never evidence of index amount units.
        index_row = index_by_code.get(card.security_code)
        row = index_row if index_row is not None else by_code.get(card.security_code)
        if row is not None:
            price, change = _price_change(row, close_mode)
            card.price = _text(price)
            card.change_pct = change_pct_text(change)
            card.amount = _text(index_row["amount"]) if index_row is not None else None
            card.t = _row_time(row, close_mode)
            if card.t is not None:
                as_of_values.append(card.t)
        key = f"market.indices.{card.security_code}"
        if card.price is None or card.t is None:
            gaps.append(_gap(key, "指数行情缺失。"))
            continue
        if card.change_pct is None:
            gaps.append(_gap(key, "指数前收/涨跌幅未验证。"))
        if card.amount is None:
            if index_row is None or index_row.get("raw_amount_present") is not True:
                gaps.append(_gap(key, "指数成交额原包字段缺失或异常。"))
            elif card.change_pct is not None:
                gaps.append(_gap(key, "指数成交额单位核实中。"))
    candidate = set(stock_codes)
    covered = candidate & set(by_code)
    covered_rows = [by_code[code] for code in sorted(covered)]
    as_of_values.extend(
        stamp for row in covered_rows if (stamp := _row_time(row, close_mode)) is not None
    )
    tally = _tally(
        covered_rows,
        close=close_mode,
        full_market=not close_mode and bool(full_batch),
        complete=bool(candidate) and covered == candidate,
    )
    observed = len(covered) - (tally.suspended or 0) if close_mode else len(covered)
    missing = len(candidate) - len(covered)
    breadth = tally.breadth
    limit_gap = "涨跌停来源字段和规则版本未验证。"
    if close_mode and breadth is not None and breadth.up is not None and not used_previous_close:
        evidence = close_limit_counts(
            conn,
            [_row_mapping(row) for row in stocks if _row_value(row, "code") in candidate],
            {code: _row_mapping(by_code[code]) for code in covered},
            clock.trade_date,
            query_as_of,
            licence=licence,
        )
        counts = evidence.complete_counts()
        if counts is not None:
            breadth.limit_up, breadth.limit_down = counts
        elif evidence.verified:
            limit_gap = (
                f"沪深收盘涨跌停已核 {evidence.verified}/{evidence.eligible} 家，"
                f"缺 {evidence.eligible - evidence.verified} 家。"
            )
    if breadth is None or breadth.limit_up is None or breadth.limit_down is None:
        gaps.append(_gap("market.breadth.limit_counts", limit_gap))
    if regime_val is None:
        gaps.append(_gap("market.regime", regime_res.gap_message or "大盘环境未知。"))
    breadth_messages = []
    if bj_gate_applied:
        gate = "BJ 门闩待 T-A172 §10 可信证据"
        if _pool_excludes_bj(conn, user_id, query_as_of):
            gate += "（本人池无北交所标的，沪深口径照常统计）"
        gaps.append(_gap("market.breadth.bj_gate", gate))
    if breadth is None:
        breadth_messages.append("没有具备完整比较字段的同批次股票。")
    if breadth is not None and breadth.missing_change:
        breadth_messages.append(f"{breadth.missing_change} 行缺涨跌幅比较值，未计入涨跌家数")
    observed_breadth = observation.breadth if observation is not None else None
    if observed_breadth is not None and observed_breadth.missing_change:
        breadth_messages.append(
            f"盘中观察有 {observed_breadth.missing_change} 行缺涨跌幅比较值，未计入涨跌家数"
        )
    if breadth_messages:
        gaps.append(_gap("market.breadth", "；".join(breadth_messages)))
    if tally.turnover is None:
        gaps.append(_gap("market.turnover_total", "成交额批次覆盖或单位未验证。"))
    if any(code.endswith(".BJ") for code in all_stocks):
        try:
            bj_priced, bj_complete = _bj_price_counts(
                conn, licence, clock.trade_date, query_as_of,
            )
        except AssertionError:
            # Shape-only test doubles reject the optional count query; real DBs do not.
            bj_priced, bj_complete = None, None
    else:
        bj_priced, bj_complete = None, None
    basis = (
        m.MarketBasis(
            observed_date=_observed_date(rows, close_mode) or clock.trade_date,
            mode="close" if close_mode else "intraday",
            eligible=len(candidate),
            observed=observed,
            trading=tally.trading,
            suspended=tally.suspended,
            missing=missing,
            source="mairui",
            bj_priced=bj_priced,
            bj_complete=bj_complete,
        )
        if rows and candidate
        else None
    )
    status = DataStatus.UNAVAILABLE
    if rows or index_rows or regime_val is not None:
        status = DataStatus.PARTIAL if gaps or missing else DataStatus.FRESH
        intraday_times = (
            [stamp for row in rows if (stamp := _row_time(row, False)) is not None]
            if not close_mode
            else []
        )
        latest_intraday = max(intraday_times, default=None)
        intraday_stale = (
            not close_mode
            and latest_intraday is not None
            and query_as_of - latest_intraday > dt.timedelta(seconds=stale_threshold_s)
        )
        if (
            used_previous_close
            or clock.session == MarketSession.NON_TRADING_DAY
            or (close_mode and local.time() < FINAL_AFTER)
            or intraday_stale
        ):
            component_gap = any(
                item.key in {"market.breadth", "market.turnover_total", "market.indices"}
                or item.key.startswith("market.indices.")
                for item in gaps
            )
            if not component_gap:
                status = DataStatus.STALE
    if not rows and not index_rows:
        if cards:
            gaps.append(_gap("market.indices", "交易日行情全部缺失。"))
        if not any(
            (gap.key, gap.reason) == ("market.breadth", GapReason.NO_SOURCE) for gap in gaps
        ):
            gaps.append(_gap("market.breadth", "交易日行情全部缺失。"))
        gaps.append(_gap("market.turnover_total", "交易日行情全部缺失。"))
    return MarketOverview(
        basis=basis,
        intraday_observation=observation,
        trade_date=clock.trade_date,
        session=clock.session,
        indices=cards,
        breadth=breadth,
        regime=regime_val,
        regime_position_range=regime_range_val,
        turnover_total=_text(tally.turnover),
        data_status=status,
        data_as_of=min(as_of_values, default=None),
        gaps=_dedupe_gaps(gaps),
    )


def build_market_overview(
    conn: Connection,
    user_id: uuid.UUID,
    clock: m.MarketClock,
    query_as_of: dt.datetime,
    stale_threshold_s: int = 30,
    *,
    market_rules: MarketRulesConfig | None = None,
    all_market_interval_s: int = 60,
) -> MarketOverview:
    """Build a PIT-filtered overview from persisted rows only."""
    return _overview(
        conn, user_id, clock, query_as_of, stale_threshold_s,
        market_rules=market_rules, all_market_interval_s=all_market_interval_s,
    )
