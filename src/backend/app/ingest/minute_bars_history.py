"""Plan and parse historical SH/SZ 1m gaps, with a single controlled send entry.

编排者 20:02 裁定：完整性只按 240 个分钟结束标签统计，本地可见行均计入，
不因 is_final 为 false、true 或 NULL 重拉。写入仍沿用当日分钟入口的语义。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Set
from dataclasses import dataclass, field, replace
from decimal import Decimal
from fractions import Fraction
from itertools import groupby
from threading import Lock
from typing import Literal, cast
from urllib.parse import quote

from sqlalchemy import Connection, select
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.portfolio import _account
from app.db.tables.accounts import accounts
from app.db.tables.market import minute_bars, securities, trading_calendar
from app.db.tables.research import watchlist_items
from app.ingest import daily_bars, daily_lists, egress, tdx_local
from app.ingest import minute_bars_today as today
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_lists import DailyHaltError
from app.ingest.state import Priority
from app.ingest.upstream import Signal

_ONE_MINUTE = dt.timedelta(minutes=1)
_SESSION_CLOSE = dt.time(15)
_SLOTS_PER_DAY = 240
# cap、截断方向、et 包含性和 lt 优先级均未验证，待②单次实测后由编排者裁定。
# 默认按一个普通交易日的根数保守规划。
DEFAULT_ROW_CAP = 240
_PLAN_LOCK = Lock()

type Gap = tuple[dt.datetime, dt.datetime]  # inclusive end labels on the session grid
type RequestKey = tuple[str, dt.datetime, dt.datetime]
type ListingDates = tuple[dt.date | None, dt.date | None]
type Truncation = Literal["complete", "head_missing", "tail_missing", "interior_missing", "empty"]


@dataclass(frozen=True)
class HistoryInputs:
    calendar_days: Mapping[dt.date, bool]
    listings: Mapping[str, ListingDates]
    existing: Mapping[str, Collection[dt.datetime]]
    # Optional evidence supplied by the caller for suspensions or special sessions.
    excluded_slots: Mapping[str, Collection[dt.datetime]] = field(default_factory=dict)


@dataclass(frozen=True)
class HistoryWindow:
    """A planned wire window and its ordered calendar/listing-approved labels."""

    st: dt.datetime
    et: dt.datetime
    slots: tuple[dt.datetime, ...]
    missing: tuple[dt.datetime, ...]
    row_cap: int


@dataclass(frozen=True)
class HistoryItem:
    code: str
    window: HistoryWindow

    @property
    def st(self) -> dt.datetime:
        return self.window.st

    @property
    def et(self) -> dt.datetime:
        return self.window.et

    @property
    def expected_rows(self) -> int:
        return len(self.window.missing)

    @property
    def gap_count(self) -> int:
        return len(_segments(self.window.slots, set(self.window.missing)))


@dataclass(frozen=True)
class HistoryPlan:
    items: tuple[HistoryItem, ...]

    @property
    def request_count(self) -> int:
        return len(self.items)


@dataclass(frozen=True)
class HistoryRequestEstimate:
    gap_count: int
    missing_rows: int
    requests_by_row_cap: Mapping[int, int]


@dataclass(frozen=True)
class HistoryResult:
    bars: tuple[today.MinuteBar, ...]
    rejected: int
    duplicate: int
    conflict: int  # number of timestamps with competing values
    truncated: bool
    remaining: tuple[Gap, ...]
    written: int = 0

    @property
    def accepted(self) -> int:
        return len(self.bars)


def history_path(code: str) -> str:
    try:
        today.today_path(code)  # Same market_of validation and code/market consistency.
    except ValueError:
        raise ValueError("minute-bars history requires a valid SH or SZ A-share code") from None
    return f"/hsstock/pro/history/{code}/1/n/"


def _beijing(ts: dt.datetime) -> dt.datetime:
    if ts.tzinfo is None or ts.utcoffset() is None:
        return ts.replace(tzinfo=BEIJING)
    return ts.astimezone(BEIJING)


def history_query(st: dt.datetime, et: dt.datetime, lt: int | None = None) -> str:
    # 端点格式未验证。选北京时间 YYYYMMDDhhmmss；本地校验按闭区间处理。
    st, et = _beijing(st), _beijing(et)
    if st > et or st.microsecond or et.microsecond:
        raise ValueError("minute-bars history requires an ordered window in whole seconds")
    if lt is not None and (type(lt) is not int or lt < 1):
        raise ValueError("minute-bars history requires a positive lt")
    query = f"?st={st:%Y%m%d%H%M%S}&et={et:%Y%m%d%H%M%S}"
    return query if lt is None else f"{query}&lt={lt}"


def expected_slots(day: dt.date) -> tuple[dt.datetime, ...]:
    return tuple(
        dt.datetime.combine(day, opened, BEIJING) + offset * _ONE_MINUTE
        for opened in (dt.time(9, 30), dt.time(13))
        for offset in range(1, 121)
    )


def volume_unit_factor(
    bars_a: Iterable[today.MinuteBar | tdx_local.TdxBar],
    bars_b: Iterable[today.MinuteBar | tdx_local.TdxBar],
) -> int | None:
    """Return the factor from A to B given two or more distinct, positive matching pairs."""
    # 麦蕊 v 单位未验证，待②实测与 .lc1 复测。仅比较样本，写入继续保留原值。
    indexed: list[dict[tuple[str, dt.datetime], Decimal | None]] = []
    for bars in (bars_a, bars_b):
        volumes: dict[tuple[str, dt.datetime], Decimal | None] = {}
        for bar in bars:
            if bar.ts is None:
                continue
            key = (bar.code, _beijing(bar.ts))
            if key in volumes:
                return None
            volume = bar.ohlcva.get("volume") if isinstance(bar, today.MinuteBar) else bar.volume
            volumes[key] = volume
        indexed.append(volumes)

    volumes_a, volumes_b = indexed
    factor = None
    matched = 0
    for key in volumes_a.keys() & volumes_b.keys():
        a, b = volumes_a[key], volumes_b[key]
        if a is None or b is None or not a.is_finite() or not b.is_finite() or min(a, b) <= 0:
            continue
        if a == b:
            pair_factor = 1
        elif Fraction(a) * 100 == Fraction(b):
            pair_factor = 100
        else:
            return None
        if factor is not None and pair_factor != factor:
            return None
        factor = pair_factor
        matched += 1
    return factor if matched >= 2 else None


def session_grid(
    calendar_days: Mapping[dt.date, bool],
    list_date: dt.date | None,
    delist_date: dt.date | None,
    days: Collection[dt.date],
) -> tuple[dt.datetime, ...]:
    return tuple(
        ts
        for day in sorted(set(days))
        if calendar_days.get(day) is True
        and (list_date is None or list_date <= day)
        and (delist_date is None or day < delist_date)
        for ts in expected_slots(day)
    )


def _segments(grid: Iterable[dt.datetime], selected: Set[dt.datetime]) -> tuple[Gap, ...]:
    segments: list[Gap] = []
    for included, run in groupby(grid, key=selected.__contains__):
        if included:
            slots = tuple(run)
            segments.append((slots[0], slots[-1]))
    return tuple(segments)


def _calendar_spans(
    calendar: Mapping[dt.date, bool], requested: set[dt.date],
) -> Iterator[tuple[dt.date, ...]]:
    """Only confirmed closed days may bridge requested open sessions."""
    span: list[dt.date] = []
    previous: dt.date | None = None
    for day, opened in sorted(calendar.items()):
        unknown_between = previous is not None and (day - previous).days > 1
        omitted_open = opened and day not in requested
        if span and (unknown_between or omitted_open):
            yield tuple(span)
            span.clear()
        if opened and day in requested:
            span.append(day)
        previous = day
    if span:
        yield tuple(span)


def _windows(
    grid: tuple[dt.datetime, ...],
    existing: set[dt.datetime],
    excluded: set[dt.datetime],
    *,
    max_window_days: int,
    row_cap: int,
) -> Iterator[HistoryWindow]:
    gaps = [index for index, ts in enumerate(grid) if ts not in existing and ts not in excluded]
    cursor = 0
    while cursor < len(gaps):
        first_gap = cursor
        first = last = gaps[cursor]
        first_day = first // _SLOTS_PER_DAY
        cursor += 1
        while cursor < len(gaps):
            index = gaps[cursor]
            day = index // _SLOTS_PER_DAY
            # A multi-day request ends at the last day's 15:00. Count the whole
            # requested span against the cap, including locally covered labels.
            boundary = index if day == first_day else (day + 1) * _SLOTS_PER_DAY - 1
            if day - first_day >= max_window_days or boundary - first + 1 > row_cap:
                break
            last = boundary
            cursor += 1

        # Start just after the prior minute, so the first target is inside either
        # upstream start convention. Upstream end inclusion is still unverified.
        st = grid[first] - _ONE_MINUTE + dt.timedelta(seconds=1)
        yield HistoryWindow(
            st=st,
            et=grid[last],
            slots=tuple(ts for ts in grid[first:last + 1] if ts not in excluded),
            missing=tuple(grid[index] for index in gaps[first_gap:cursor]),
            row_cap=row_cap,
        )


def current_history_codes(
    conn: Connection, user_id: uuid.UUID, today_date: dt.date,
) -> tuple[str, ...]:
    """Current active watchlist and holdings across the owner's unarchived accounts."""
    raw = set(conn.scalars(select(watchlist_items.c.security_code).where(
        watchlist_items.c.user_id == user_id,
        watchlist_items.c.removed_at.is_(None),
    )))
    owner_accounts = conn.scalars(select(accounts.c.id).where(
        accounts.c.user_id == user_id, accounts.c.archived_at.is_(None),
    )).all()
    for account in owner_accounts:
        raw.update(_account(conn, account, today_date).positions)
    if not raw:
        return ()
    stocks = conn.scalars(select(securities.c.code).where(
        securities.c.code.in_(raw),
        securities.c.type == "stock",
        securities.c.exchange.in_(("SH", "SZ")),
    ).order_by(securities.c.code))
    codes: list[str] = []
    for code in stocks:
        try:
            history_path(code)
        except ValueError:
            continue
        codes.append(code)
    return tuple(codes)


def read_history_inputs(
    conn: Connection,
    codes: Collection[str],
    days: Collection[dt.date],
    *,
    licence_id: uuid.UUID,
    as_of: dt.datetime,
) -> HistoryInputs:
    """Read only minute coverage belonging to the caller's selected licence."""
    if not codes or not days:
        return HistoryInputs({}, {}, {})
    as_of = _beijing(as_of)
    first, last = min(days), max(days)
    calendar_rows = conn.execute(select(trading_calendar.c.date, trading_calendar.c.is_open).where(
        trading_calendar.c.date.between(first, last),
    ))
    calendar_days = dict(calendar_rows.all())
    listing_rows = conn.execute(select(
        securities.c.code, securities.c.list_date, securities.c.delist_date,
    ).where(securities.c.code.in_(codes), securities.c.type == "stock"))
    listings = {code: (listed, delisted) for code, listed, delisted in listing_rows}
    existing: dict[str, set[dt.datetime]] = {}
    bars = minute_bars.c
    for code, ts in conn.execute(select(bars.code, bars.ts).where(
        bars.code.in_(listings),
        bars.ts.between(
            dt.datetime.combine(first, dt.time(9, 31), BEIJING),
            dt.datetime.combine(last, _SESSION_CLOSE, BEIJING),
        ),
        bars.ts <= as_of,
        bars.fetched_at <= as_of,
        bars.source == "mairui",
        bars.source_licence_id == licence_id,
    ).distinct()):
        existing.setdefault(code, set()).add(ts)
    return HistoryInputs(calendar_days, listings, existing)


def plan_history_backfill(
    conn_or_inputs: Connection | HistoryInputs,
    codes: Collection[str],
    days: Collection[dt.date],
    *,
    max_window_days: int,
    row_cap: int = DEFAULT_ROW_CAP,
    planned_or_inflight: set[RequestKey] | None = None,
    licence_id: uuid.UUID | None = None,
    as_of: dt.datetime | None = None,
) -> HistoryPlan:
    """Plan t758 gaps for the supplied current roster, without any upstream access."""
    if type(max_window_days) is not int or max_window_days < 1:
        raise ValueError("minute-bars history requires positive max_window_days")
    if type(row_cap) is not int or row_cap < 1:
        raise ValueError("minute-bars history requires a positive row_cap")
    unique_codes = tuple(dict.fromkeys(codes))
    for code in unique_codes:
        history_path(code)
    if isinstance(conn_or_inputs, HistoryInputs):
        inputs = conn_or_inputs
    else:
        if not isinstance(licence_id, uuid.UUID) or as_of is None:
            raise ValueError("minute-bars history DB planning requires licence_id and as_of")
        inputs = read_history_inputs(
            conn_or_inputs, unique_codes, days, licence_id=licence_id, as_of=as_of,
        )

    spans = tuple(_calendar_spans(inputs.calendar_days, set(days)))
    items: list[HistoryItem] = []
    for code in unique_codes:
        if code not in inputs.listings:
            continue
        existing = {_beijing(ts) for ts in inputs.existing.get(code, ())}
        excluded = {_beijing(ts) for ts in inputs.excluded_slots.get(code, ())}
        listed, delisted = inputs.listings[code]
        for span in spans:
            grid = session_grid(inputs.calendar_days, listed, delisted, span)
            items.extend(HistoryItem(code, window) for window in _windows(
                grid, existing, excluded, max_window_days=max_window_days, row_cap=row_cap,
            ))

    if planned_or_inflight is None:
        return HistoryPlan(tuple(items))
    # The Redis intents and daily outbox have no minute-window key. The caller owns
    # the set for its planning/dispatch scope and releases keys after settlement.
    pending: list[HistoryItem] = []
    with _PLAN_LOCK:
        for item in items:
            key = (item.code, item.st, item.et)
            if key not in planned_or_inflight:
                planned_or_inflight.add(key)
                pending.append(item)
    return HistoryPlan(tuple(pending))


def estimate_requests(
    inputs: HistoryInputs,
    codes: Collection[str],
    days: Collection[dt.date],
    *,
    max_window_days: int,
    row_cap_options: Collection[int] = (240, 480, 1200, 4800),
) -> HistoryRequestEstimate:
    """Count merged t758 gaps and estimate requests under each batching cap."""
    if type(max_window_days) is not int or max_window_days < 1:
        raise ValueError("minute-bars history requires positive max_window_days")
    # Count across each full calendar span so batching cannot split a logical gap.
    span_days = max(1, len(set(days)))
    coverage = plan_history_backfill(
        inputs, codes, days, max_window_days=span_days, row_cap=span_days * _SLOTS_PER_DAY,
    )
    requests_by_row_cap = {
        cap: plan_history_backfill(
            inputs, codes, days, max_window_days=max_window_days, row_cap=cap,
        ).request_count
        for cap in row_cap_options
    }
    return HistoryRequestEstimate(
        gap_count=sum(item.gap_count for item in coverage.items),
        missing_rows=sum(item.expected_rows for item in coverage.items),
        requests_by_row_cap=requests_by_row_cap,
    )


def classify_truncation(window: HistoryWindow, returned_ts: Iterable[dt.datetime]) -> Truncation:
    """Classify grid coverage, using interior_missing for mixed gaps at both ends as well."""
    returned = {_beijing(ts) for ts in returned_ts}
    covered = tuple(ts in returned for ts in window.slots if window.st <= ts <= window.et)
    count = sum(covered)
    if not count:
        return "empty"
    if count == len(covered):
        return "complete"
    if all(covered[-count:]):
        return "head_missing"
    if all(covered[:count]):
        return "tail_missing"
    return "interior_missing"


def parse_history(code: str, window: HistoryWindow, body: object) -> HistoryResult:
    history_path(code)
    if not isinstance(body, list):
        raise ValueError("minute-bars history response must be a list")
    allowed = {ts for ts in window.slots if window.st <= ts <= window.et}
    values_by_slot: dict[dt.datetime, set[tuple[Decimal | None, ...]]] = {}
    invalid_values: set[dt.datetime] = set()
    rejected = duplicate = 0
    for row in body:
        if not isinstance(row, dict):
            rejected += 1
            continue
        try:
            ts = today._bar_end(row.get("t"))
        except (ValueError, OverflowError):
            rejected += 1
            continue
        if ts not in allowed:
            rejected += 1
            continue
        try:
            # v/a units are unverified. Preserve validated raw values, including zero and NULL.
            values = tuple(today._value(row.get(key), nullable=key in {"v", "a"})
                           for key in today._FIELDS)
        except (ValueError, ArithmeticError):
            rejected += 1
            invalid_values.add(ts)
            continue
        variants = values_by_slot.setdefault(ts, set())
        duplicate += int(values in variants)
        variants.add(values)

    confirmed: dict[dt.datetime, tuple[Decimal | None, ...]] = {}
    conflict = 0
    for ts, variants in values_by_slot.items():
        if ts in invalid_values or len(variants) > 1:
            conflict += 1
        else:
            confirmed[ts] = next(iter(variants))

    # Each run of verified labels is usable. Never bridge an interior missing label
    # or pad the response at either end, even if the wire row count reached the cap.
    bars = tuple(
        today.MinuteBar(code, ts, dict(zip(today._FIELDS.values(), confirmed[ts], strict=True)))
        for ts in window.missing if ts in confirmed
    )
    return HistoryResult(
        bars=bars,
        rejected=rejected,
        duplicate=duplicate,
        conflict=conflict,
        truncated=(
            len(body) >= window.row_cap or classify_truncation(window, confirmed) != "complete"
        ),
        remaining=_segments(window.slots, set(window.missing).difference(confirmed)),
    )


# 与 #590 r5 _sensitive_text 同规则，#590 合入后合并为一处。
_SENSITIVE_FIELD = re.compile(
    r"authorization|secret|licen[cs]e|(?:api|access)[_-]?key|token|"
    r"certificate|cert|account|password|private[_-]?key|credential|账号|证书",
    re.IGNORECASE,
)
_TEXT_MEMBER = re.compile(
    r"""(?<![\w-])([\w-]++(?:[ \t]+id\b)?)(?:\\?["'])?\s*[:=]""", re.IGNORECASE,
)
_QUOTED_TEXT = re.compile(r'("(?:[^"\\]++|\\.)*+")(?:\s*([:=]))?')
_TEXT_ESCAPE = re.compile(
    r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2}|.)", re.DOTALL,
)
_REDACTED = "[REDACTED]"


def _decode_text_escape(match: re.Match[str]) -> str:
    escape = match[0][1:]
    if len(escape) > 1:
        codepoint = int(escape[1:], 16)
        return chr(codepoint) if codepoint <= 0x10FFFF else ""
    return {"n": "\n", "t": "\t", "r": "\r"}.get(escape, escape)


def _sensitive_echo(text: str, secret: str) -> str:
    known = re.compile("|".join(re.escape(value) for value in (quote(secret, safe=""), secret)),
                       re.IGNORECASE) if secret else None

    def sensitive(value: str) -> bool:
        return "\x00" in value or bool(known and known.search(value)) or any(
            _SENSITIVE_FIELD.search(match[1]) for match in _TEXT_MEMBER.finditer(value)
        )

    if sensitive(text):
        return _REDACTED
    for match in _QUOTED_TEXT.finditer(text):
        token, separator = match.groups()
        if "\\" in token:
            try:
                token = json.loads(token)
            except ValueError:
                if separator:
                    return _REDACTED
                continue
            if known and known.search(token):
                return _REDACTED
        if separator and _SENSITIVE_FIELD.search(token):
            return _REDACTED
    decoded = text
    for _ in range(3):
        unescaped = _TEXT_ESCAPE.sub(_decode_text_escape, decoded)
        if unescaped == decoded:
            break
        # Combine UTF-16 surrogate pairs before matching.
        decoded = unescaped.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        if sensitive(decoded):
            return _REDACTED
    return text


def backfill_history(
    item: HistoryItem,
    *,
    dry_run: bool = True,
    body: object = None,
    live: today.TodayEgress | None = None,
    max_calls: int = 0,
) -> HistoryResult:
    if dry_run:
        return parse_history(item.code, item.window, [] if body is None else body)
    response = fetch_history(item, live=live, max_calls=max_calls)
    if response.signal is not Signal.OK:
        raise DailyHaltError(f"minute-bars history stopped: {response.signal.value}")
    if response.status != 200:
        raise DailyHaltError(f"minute-bars history unexpected HTTP status: {response.status}")
    live = cast(today.TodayEgress, live)  # fetch_history validated the live source.
    fetched_at = live.clock()
    parsed = parse_history(item.code, item.window, response.body)
    if not parsed.bars:
        return parsed
    try:
        with live.engine.begin() as conn:
            written = today._write_bars(
                conn, parsed.bars, licence_id=live.licence_id, fetched_at=fetched_at,
            )
    except (DailyHaltError, SQLAlchemyError):
        raise DailyHaltError("minute-bars history write failed") from None
    return replace(parsed, written=written)


def fetch_history(
    item: HistoryItem, *, live: today.TodayEgress | None, max_calls: int,
    before_send: Callable[[], None] | None = None,
    wire_allowed: Callable[[], bool] | None = None,
) -> egress.EgressResult:
    if type(max_calls) is not int or max_calls != 1:
        raise DailyHaltError("minute-bars history requires an explicit max_calls of 1")
    if live is None or not isinstance(live.licence_id, uuid.UUID):
        raise DailyHaltError(
            "minute-bars history requires controlled egress and a source licence ID"
        )
    if live.core is None:
        raise egress.EgressDenied("core_unavailable")
    path = history_path(item.code)
    query = history_query(item.st, item.et)
    stop, halt = daily_lists.STOP, daily_lists.HALT

    def check_egress() -> None:
        for gate in (stop, halt, daily_bars.ROUTINE_HALT):
            try:
                gate.stat()
            except FileNotFoundError:
                continue
            except OSError:
                # Failed state reads also deny egress.
                pass
            raise egress.EgressDenied("halt_present")
        now = _beijing(live.clock())
        if item.et > now:
            raise DailyHaltError("minute-bars history window ends in the future")
        today._check_db_egress(live, now)

    def at_wire() -> None:
        check_egress()
        if before_send is not None:
            before_send()

    check_egress()
    try:
        secret = daily_lists.credential(live.engine, live.licence_id)
    except Exception:  # noqa: BLE001 — no vault diagnostics leave this boundary
        raise DailyHaltError("minute-bars history credential unavailable") from None
    try:
        try:
            return egress.mairui_get(
                lease=live.lease, core=live.core, engine=live.engine, licence_id=live.licence_id,
                user_id=live.user_id, path=path, secret=secret, query=query, priority=Priority.P2,
                clock=live.clock, stop=stop, halt=halt, decimal=True,
                preflight=check_egress, before_send=at_wire, wire_allowed=wire_allowed,
            )
        except DailyHaltError as exc:
            reason = _sensitive_echo(str(exc), secret)
            if reason == _REDACTED:
                raise DailyHaltError(reason) from None
            raise
    finally:
        secret = ""
