"""Read-only coverage of current and evidenced former watchlist/holding symbols.

Regular minute coverage counts the 240 visible end labels (09:31–11:30,
13:01–15:00 Beijing time, including 14:58–15:00). The is_final flag only
informs reference-only backtest candidates and never changes gap counts.

read_side_sha="8315c766" uses final_daily_bar_clause, as does quotes_read.
The threshold is 17:10 in the exchange timezone (02:10 MST).
Deployed b7dc78c4/8e99f0d6 use 15:00 in the exchange timezone (00:00 MST).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Row, and_, extract, func, or_, select
from sqlalchemy.exc import MultipleResultsFound

from app.bj_offline_volume import CodeReject, market_of
from app.db.tables.licences import user_data_licence_status
from app.db.tables.market import daily_bars, minute_bars, securities, trading_calendar
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.ingest.daily_bars_bj import listed_bj_plan
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import listed_sh_sz_codes
from app.marketdata.daily_finality import BEIJING, FINAL_AFTER, final_at, final_daily_bar_clause
from app.marketdata.daily_snapshot import ANALYZE_AS_OF, OWNED_VERSION

CLOSE = dt.time(15)
MINUTE_SESSIONS = ((dt.time(9, 31), dt.time(11, 30)), (dt.time(13, 1), CLOSE))
MINUTE_SLOTS = 240
ONE_DAY = dt.timedelta(days=1)
# The plan's early_not_final means 15:00 <= fetched_at < 17:10 on the Beijing trade date.
EARLY_FINAL = "daily_early_final_unverified"


def _at(day: dt.date, clock: dt.time) -> dt.datetime:
    return dt.datetime.combine(day, clock, BEIJING)


@dataclass
class Coverage:
    denominator_symbol_days: int = 0
    has_rows: Counter[str] = field(default_factory=lambda: Counter(rows=0, symbol_days=0))
    terminal_readable: Counter[str] = field(default_factory=lambda: Counter(
        bars=0, expected=0, missing=0, suspended_symbol_days=0,
        special_session_symbol_days=0, pending_symbol_days=0,
    ))
    as_of_backtestable: Counter[str] = field(default_factory=lambda: Counter(
        bars=0, evidenced_symbol_days=0,
    ))
    issues: Counter[str] = field(default_factory=Counter)
    gap_targets: set[tuple[uuid.UUID, str]] = field(default_factory=set)
    readable_targets: set[tuple[uuid.UUID, str]] = field(default_factory=set)

    def inventory(self, codes: Iterable[str], raw: dict[str, int]) -> None:
        for code in codes:
            self.denominator_symbol_days += 1
            self.has_rows["rows"] += raw.get(code, 0)
            self.has_rows["symbol_days"] += code in raw

    def merge(self, other: Coverage) -> None:
        self.denominator_symbol_days += other.denominator_symbol_days
        self.has_rows.update(other.has_rows)
        self.terminal_readable.update(other.terminal_readable)
        self.as_of_backtestable.update(other.as_of_backtestable)
        self.issues.update(other.issues)

    def output(self, *, market: bool, minute: bool) -> dict[str, object]:
        terminal = {} if market else dict(self.terminal_readable)
        if not market and not minute:
            terminal.setdefault("early_final_unverified_symbol_days", 0)
        return {
            "denominator_symbol_days": self.denominator_symbol_days,
            "has_rows": {**self.has_rows, "no_row_symbol_days":
                         self.denominator_symbol_days - self.has_rows["symbol_days"]},
            "terminal_readable": {
                "status": "unverified" if market or minute else "source_rule_match",
                **terminal,
            },
            "as_of_backtestable": {
                "status": "unverified",
                **({"reference_only": True} if minute else {}),
                **({} if market else self.as_of_backtestable),
            },
            "issues": dict(self.issues),
        }


@dataclass
class ScopeReport:
    market: bool = False
    days: list[dict[str, object]] = field(default_factory=list)
    totals: dict[str, Coverage] = field(default_factory=lambda: {
        "daily": Coverage(), "minute": Coverage(),
    })
    gap_intervals: dict[str, dict[str, list[list[str]]]] = field(default_factory=lambda: {
        "daily": {}, "minute": {},
    })
    early_daily: list[dict[str, str | bool]] = field(default_factory=list)
    gap_count: dict[str, int] = field(default_factory=lambda: {"daily": 0, "minute": 0})
    terminal_readable_target_days: int = 0
    list_date_unknown: Counter[str] = field(default_factory=Counter)

    def add(self, day: dt.date, daily: Coverage, minute: Coverage, *,
            unknown_list_dates: Iterable[str] = ()) -> None:
        self.list_date_unknown.update(unknown_list_dates)
        entry: dict[str, object] = {"date": day.isoformat()}
        readable_codes: set[str] = set()
        for kind, coverage in (("daily", daily), ("minute", minute)):
            self.totals[kind].merge(coverage)
            entry[kind] = coverage.output(market=self.market, minute=kind == "minute")
            self.gap_count[kind] += len({code for _, code in coverage.gap_targets})
            # Match the owner's evidence at the same frequency, then count each code once.
            readable_codes.update(code for _, code in
                                  coverage.gap_targets & coverage.readable_targets)
        self.terminal_readable_target_days += len(readable_codes)
        self.days.append(entry)

    def gap(self, kind: str, code: str, day: dt.date, previous: dt.date | None) -> None:
        intervals = self.gap_intervals[kind].setdefault(code, [])
        label = day.isoformat()
        if intervals and previous and intervals[-1][1] == previous.isoformat():
            intervals[-1][1] = label
        elif not intervals or intervals[-1][1] != label:
            intervals.append([label, label])

    def output(self) -> dict[str, object]:
        return {
            "days": self.days,
            "list_date_unknown": dict(sorted(self.list_date_unknown.items())),
            "totals": {key: counts.output(market=self.market, minute=key == "minute")
                       for key, counts in self.totals.items()},
            **({} if self.market else {
                "gap_intervals": self.gap_intervals,
                EARLY_FINAL: self.early_daily,
            }),
        }


@dataclass
class Owner:
    id: uuid.UUID
    licence: str
    binding_since: dt.datetime
    current: set[str]
    watched: list[Row[*tuple[Any, ...]]]


def _owners(conn: Connection, now: dt.datetime, start: dt.date,
            issues: Counter[str]) -> list[Owner]:
    u, lic, watch = users.c, user_data_licence_status.c, watchlist_items.c
    result = []
    for owner, created, reviewed in conn.execute(select(u.id, u.created_at, u.reviewed_at).where(
        u.status == "approved", u.deleted_at.is_(None), u.created_at <= now,
        or_(u.reviewed_at.is_(None), u.reviewed_at <= now),
    ).order_by(u.id)):
        try:
            target = recovery.owner_target(conn, owner, now.date(), now)
        except MultipleResultsFound:
            issues["licence_ambiguous"] += 1
            continue
        licence = target["licence_id"]
        binding = conn.execute(select(lic.created_at, lic.status_changed_at).where(
            lic.id == uuid.UUID(licence), lic.provider == "mairui",
            lic.created_at <= now, lic.status_changed_at <= now,
        )).one_or_none() if licence else None
        if licence is None or binding is None:
            issues["licence_unavailable"] += 1
            continue
        watched = list(conn.execute(select(watch.security_code, watch.added_at, watch.removed_at)
            .where(watch.user_id == owner, watch.added_at <= now,
                   or_(watch.removed_at.is_(None), watch.removed_at > _at(start, dt.time.min)))))
        result.append(Owner(
            owner, licence, max(created, reviewed or created, *binding), set(target["codes"]),
            watched,
        ))
    return result


def _membership(
    conn: Connection, owner: Owner, day: dt.date, cutoff: dt.datetime, removed_after: dt.datetime
) -> tuple[set[str], bool]:
    watched = {row.security_code for row in owner.watched if row.added_at <= cutoff
               and (row.removed_at is None or row.removed_at > removed_after)}
    s = data_snapshots.c
    snapshot = conn.execute(select(s["items"]["instruments"], s["items"]["omitted"]).where(
        s.user_id == owner.id, s.purpose == "report", s.created_at > _at(day, CLOSE),
        s.created_at <= cutoff, s["items"]["schema_version"].astext == OWNED_VERSION,
        s["items"]["trade_date"].astext == day.isoformat(),
    ).order_by(s.created_at.desc(), s.id.desc()).limit(1)).first()
    if snapshot is None:
        return watched, False
    instruments, omitted = snapshot
    if not isinstance(instruments, list) or not isinstance(omitted, list):
        return watched, False
    codes: set[str] = set()
    for item in instruments + omitted:
        code = item.get("security_code") if isinstance(item, dict) else None
        if not isinstance(code, str) or not code:
            return watched, False
        codes.add(code)
    return watched | codes, True


def _eligible(
    master: dict[str, Row[*tuple[Any, ...]]], codes: set[str], day: dt.date, issues: Counter[str]
) -> set[str]:
    eligible = set()
    for code in sorted(codes):
        security = master.get(code)
        if security is None:
            issues["security_missing"] += 1
        elif (
            security.type != "stock"
            or (security.list_date is not None and day < security.list_date)
            or (security.delist_date is not None and day >= security.delist_date)
        ):
            continue
        elif security.delist_date is None and security.listing_status in (
            "delisted", "delisting_period",
        ):
            issues["delist_date_unverified"] += 1
        else:
            try:
                exchange = market_of(code[:6])
                supported = (exchange in ("SH", "SZ") and exchange == security.exchange
                             and code == f"{code[:6]}.{exchange}")
            except CodeReject:
                supported = False
            if supported:
                eligible.add(code)
            else:
                issues["unsupported_security"] += 1
    return eligible


def _minutes(
    conn: Connection, codes: set[str], licence: uuid.UUID, day: dt.date, cutoff: dt.datetime
) -> dict[str, Row[Any]]:
    """Count one visible revision per end label and tally backtest candidates separately."""
    if not codes or cutoff < _at(day, MINUTE_SESSIONS[0][0]):
        return {}
    m = minute_bars.c
    versions = select(
        m.code, m.ts, m.fetched_at, m.is_final, m.open, m.high, m.low, m.close, m.volume,
        func.row_number().over(
            partition_by=(m.code, m.ts),
            order_by=(m.revision.desc(), m.fetched_at.desc(), m.row_id.desc()),
        ).label("version_rank"),
    ).where(
        m.code.in_(sorted(codes)), m.source == "mairui", m.source_licence_id == licence,
        m.fetched_at <= cutoff, m.ts <= cutoff, extract("second", m.ts) == 0,
        or_(*(m.ts.between(_at(day, start), _at(day, end)) for start, end in MINUTE_SESSIONS)),
    ).subquery().c
    # Replay candidates require valid OHLC. Numeric bounds exclude special values.
    bounds = (Decimal("0.0001"), Decimal("9999999999999999.9999"))
    valid = and_(*(versions[key].between(*bounds) for key in ("open", "high", "low", "close")))
    return {row.code: row for row in conn.execute(select(
        versions.code,
        func.count().label("label_count"),
        func.count().filter(
            valid, versions.is_final.is_(True), versions.fetched_at >= versions.ts,
        ).label("backtest_candidates"),
        func.bool_or(versions.volume.between(*bounds)).label("positive_volume"),
    ).where(versions.version_rank == 1).group_by(versions.code))}


def _assess(
    conn: Connection, owner: Owner, codes: set[str], bars: dict[str, Row[Any]],
    day: dt.date, cutoff: dt.datetime, replay_codes: set[str], replay_at: dt.datetime,
    daily: Coverage, minute: Coverage, *, special: bool, scope: ScopeReport,
    previous: dt.date | None,
) -> None:
    if not codes:
        return
    licence = uuid.UUID(owner.licence)
    minutes = {} if special else _minutes(conn, codes, licence, day, cutoff)
    replay_minutes = {} if special else _minutes(conn, replay_codes, licence, day, replay_at)
    daily.as_of_backtestable["evidenced_symbol_days"] += len(replay_codes)
    minute.as_of_backtestable.update(
        evidenced_symbol_days=len(replay_codes),
        bars=sum(row.backtest_candidates for row in replay_minutes.values()),
    )
    before_final, before_close = cutoff < final_at(day), cutoff < _at(day, CLOSE)

    for code in sorted(codes):
        target = (owner.id, code)
        row = bars.get(code)
        if row is None or row.fetched_at is None or row.fetched_at > cutoff:
            status = "missing"
        elif row.source_licence_id == licence and row.close_candidate:
            status = "readable" if row.meets_finality else EARLY_FINAL
        elif row.is_suspended is True:
            status = recovery.bar_status(conn, row, owner.id, owner.licence, day, cutoff)
        else:
            status = "business_row_unreadable"
        d = daily.terminal_readable
        if status == "suspended_verified":
            d["suspended_symbol_days"] += 1
        elif status == EARLY_FINAL:
            d["early_final_unverified_symbol_days"] += 1
            scope.early_daily.append({
                "date": day.isoformat(), "owner_id": str(owner.id), "code": code,
                "reason": EARLY_FINAL, "enqueue_eligible": False,
            })
        elif before_final or status == "suspension_unverified":
            d["pending_symbol_days"] += 1
            daily.issues["daily_before_final" if before_final else status] += 1
        else:
            d["expected"] += 1
            if status == "readable" and row is not None:
                daily.readable_targets.add(target)
                d["bars"] += 1
                daily.as_of_backtestable["bars"] += (
                    code in replay_codes and row.fetched_at <= replay_at
                )
            else:
                scope.gap("daily", code, day, previous)
                daily.gap_targets.add(target)
                d["missing"] += 1
                daily.issues[status] += 1
        m = minute.terminal_readable
        coverage = minutes.get(code)
        labels = coverage.label_count if coverage is not None else 0
        if special:
            m["special_session_symbol_days"] += 1
        elif status == "suspended_verified" and coverage is not None and coverage.positive_volume:
            m["pending_symbol_days"] += 1
            minute.issues["suspension_minute_conflict"] += 1
        elif status == "suspended_verified":
            m["suspended_symbol_days"] += 1
        else:
            m["bars"] += labels
            if before_close:
                m["pending_symbol_days"] += 1
                minute.issues["minute_before_close"] += 1
            else:
                m["expected"] += MINUTE_SLOTS
                m["missing"] += MINUTE_SLOTS - labels
                if labels < MINUTE_SLOTS:
                    scope.gap("minute", code, day, previous)
                    minute.gap_targets.add(target)
                else:
                    minute.readable_targets.add(target)


def scan(
    conn: Connection, days: int, now: dt.datetime, *, special_days: dict[dt.date, str]
) -> dict[str, object]:
    """Survey a single MVCC snapshot, using Beijing dates and per-row visibility cutoffs."""
    if days < 1 or now.utcoffset() is None:
        raise ValueError("positive days and timezone-aware now required")
    now = now.astimezone(BEIJING)
    today_or_last_closed = now.date() - ONE_DAY if now.time() < CLOSE else now.date()
    calendar = trading_calendar.c
    session_days = list(reversed(conn.scalars(select(calendar.date).where(
        calendar.date <= today_or_last_closed, calendar.is_open.is_(True),
    ).order_by(calendar.date.desc()).limit(days)).all()))
    current, historical, market = ScopeReport(), ScopeReport(), ScopeReport(market=True)
    issues: Counter[str] = Counter()
    windows: dict[str, str] = {}
    uncovered = None
    if session_days:
        start = session_days[0]
        known = set(conn.scalars(select(calendar.date).where(
            calendar.date.between(start, today_or_last_closed),
        )))
        uncovered = (today_or_last_closed - start).days + 1 - len(known)
        master = {row.code: row for row in conn.execute(select(
            securities.c.code, securities.c.type, securities.c.exchange,
            securities.c.listing_status, securities.c.list_date, securities.c.delist_date,
        ))}
        owners = _owners(conn, now, start, issues)
        if not owners:
            issues["owner_scope_unavailable"] += 1
        for index, day in enumerate(session_days):
            previous = session_days[index - 1] if index else None
            if previous and any(previous + i * ONE_DAY not in known
                                for i in range(1, (day - previous).days)):
                previous = None
            window = recovery.window_issue(conn, day, now)
            if window:
                windows[day.isoformat()] = window
            _scan_day(conn, day, now, previous, owners, master, day in special_days,
                      current, historical, market)
    if len(session_days) != days or uncovered:
        issues["calendar_not_covered"] += 1
    return {
        "as_of": now.isoformat(), "requested_trading_days": days,
        "known_trading_days": len(session_days), "calendar_uncovered_dates": uncovered,
        "recovery_window_issues": windows, "requested_calls": 0,
        "batch_counts": {
            "gap_count": current.gap_count,
            "deduped_enqueued": 0,
            "requests": 0,
            "receipts": 0,
            "filled": 0,
            "terminal_readable_target_days": current.terminal_readable_target_days,
        },
        "batch_counts_notes": (
            "N1 为只读 dry-run，不入队、不发实际 HTTP、不接收回执、不补入，各项单独计数。"
            "缺口按当前名单的股票日分频率统计，排除该频率的早到待验证、停牌和待核。"
            "终端可读目标日按同一用户和对应频率匹配查询时点可见的缺口与可读证据，"
            "股票日只计一次。本批无补入，同一查询快照中的缺口仍未达到对应的可读条件。"
        ),
        "issues": dict(issues),
        "scope_units": {"current": "owner_symbol_day", "historical": "owner_symbol_day",
                        "market": "listed_stock_symbol_day"},
        "read_side_sha": "8315c766", "read_side_predicate": final_daily_bar_clause.__name__,
        "daily_final_after_beijing": FINAL_AFTER.isoformat(), "daily_final_after_mst": "02:10",
        "deployed_read_side": {
            "shas": ["b7dc78c4", "8e99f0d6"], "final_after_beijing": "15:00",
            "final_after_mst": "00:00",
        },
        "backtest_cutoff_beijing": ANALYZE_AS_OF.isoformat(),
        "unverified": [
            "deployed_daily_terminal_version", "minute_terminal_integration",
            "minute_provider_completion_and_session_coverage",
            "historical_licence_hold_timeline", "complete_historical_membership_and_backtest",
        ],
        "minute_policy": {
            "coverage_basis": "distinct_visible_end_labels",
            "expected_end_labels": MINUTE_SLOTS,
            "is_final_affects_coverage": False,
            "end_label_sessions": [[start.isoformat(), end.isoformat()]
                                   for start, end in MINUTE_SESSIONS],
            "special_days": {day.isoformat(): special_days[day]
                             for day in session_days if day in special_days},
        },
        "current": current.output(), "historical": historical.output(), "market": market.output(),
    }


def listed_market_gap_codes(conn: Connection, day: dt.date) -> list[str]:
    """Use the exchange-specific listing rules for the shared gap survey."""
    bj_listed, _unknown = listed_bj_plan(conn, (day,))
    bj_codes = {code for code in bj_listed if code.endswith(".BJ")}
    return sorted(set(listed_sh_sz_codes(conn, day)) | bj_codes)


def _scan_day(
    conn: Connection, day: dt.date, now: dt.datetime, previous: dt.date | None,
    owners: list[Owner], master: dict[str, Row[*tuple[Any, ...]]], special: bool,
    current: ScopeReport, historical: ScopeReport, market: ScopeReport,
) -> None:
    d, m = daily_bars.c, minute_bars.c
    cutoff = min(now, _at(day, dt.time.max))
    replay_at = min(now, _at(day, ANALYZE_AS_OF))
    after_close = d.fetched_at >= _at(day, CLOSE)
    raw_daily: dict[str, int] = dict(conn.execute(
        select(d.code, func.count()).where(d.trade_date == day, after_close).group_by(d.code)
    ).all())
    raw_minute: dict[str, int] = dict(conn.execute(
        select(m.code, func.count()).where(
            m.ts >= _at(day, dt.time.min), m.ts < _at(day + ONE_DAY, dt.time.min),
        ).group_by(m.code)
    ).all())
    market_daily, market_minute = Coverage(), Coverage()
    listed = listed_market_gap_codes(conn, day)
    market_daily.inventory(listed, raw_daily)
    market_minute.inventory(listed, raw_minute)
    market.add(day, market_daily, market_minute,
               unknown_list_dates=(code for code in listed if master[code].list_date is None))
    lookups = []
    owned_codes: set[str] = set()
    for owner in owners:
        former, snapshot = _membership(conn, owner, day, cutoff, _at(day, dt.time.min))
        replay, _ = _membership(conn, owner, day, replay_at, replay_at)
        owned_codes.update(owner.current | former)
        lookups.append((owner, former - owner.current, replay, snapshot))
    bars = {row.code: row for row in conn.execute(select(
        daily_bars,
        and_(
            d.source == "mairui", d.is_suspended.is_(False),
            *(d[key].is_not(None) for key in ("open", "high", "low", "close")),
        ).label("close_candidate"),
        final_daily_bar_clause(d.trade_date, d.fetched_at).label("meets_finality"),
    ).where(
        d.trade_date == day, after_close, d.adj_type == "none", d.code.in_(sorted(owned_codes)),
    ))} if owned_codes else {}
    for scope in (current, historical):
        daily, minute = Coverage(), Coverage()
        historical_scope = scope is historical
        unknown_list_dates: set[str] = set()
        for owner, former, replay, snapshot in lookups:
            candidates, visible_at = (former, cutoff) if historical_scope else (owner.current, now)
            reasons: Counter[str] = Counter()
            codes = _eligible(master, candidates, day, reasons)
            unknown_list_dates.update(code for code in codes if master[code].list_date is None)
            daily.inventory(codes, raw_daily)
            minute.inventory(codes, raw_minute)
            if historical_scope:
                if not snapshot:
                    reasons["historical_snapshot_unavailable"] += 1
                if owner.binding_since > cutoff:
                    reasons["historical_licence_unverified"] += bool(codes)
                    daily.terminal_readable["pending_symbol_days"] += len(codes)
                    minute.terminal_readable["pending_symbol_days"] += len(codes)
                    codes = set()
            daily.issues.update(reasons)
            minute.issues.update(reasons)
            _assess(conn, owner, codes, bars, day, visible_at,
                    codes & replay if owner.binding_since <= replay_at else set(),
                    replay_at, daily, minute, special=special, scope=scope, previous=previous)
        scope.add(day, daily, minute, unknown_list_dates=unknown_list_dates)
