"""Fixed-list history requests. A durable intent covers one stock's contiguous gap."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING

from redis.exceptions import RedisError
from sqlalchemy import Connection, Text, any_, bindparam, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.market import (
    daily_bars,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.ingest.daily_bars_503 import cleared_503_parent
from app.ingest.daily_bars_plan import BEIJING, DailyBarsPlanError, backfill_start_blocked
from app.ingest.daily_bars_routine import ITEMS
from app.marketdata.daily_finality import FINAL_AFTER
from app.marketdata.local_daily_reference import replaceable_local_day

if TYPE_CHECKING:
    from app.marketdata.daily_bars_outbox import GrantReader


# Request-window assumption; the provider does not publish a per-response row limit.
DEFAULT_PAGE_DAYS = 8
# Local opt-in limit, not a verified provider capacity.
MAX_PAGE_DAYS = 10
MAX_CALLS_PER_TAG = 500
SETTLED_503_PREFIX = "503-"


@dataclass(frozen=True)
class MultidayBatch:
    tag: str
    max_calls: int
    page_days: int = DEFAULT_PAGE_DAYS
    recheck_settled_empty: bool = False
    recheck_settled_503: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.tag, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,31}", self.tag):
            raise DailyBarsPlanError("daily_bars_multiday_tag_invalid")
        if type(self.max_calls) is not int or not 1 <= self.max_calls <= MAX_CALLS_PER_TAG:
            raise DailyBarsPlanError("daily_bars_multiday_cap_invalid")
        if type(self.page_days) is not int or not 1 <= self.page_days <= MAX_PAGE_DAYS:
            raise DailyBarsPlanError("daily_bars_history_page_size_unverified")
        if self.recheck_settled_503 and (
            self.recheck_settled_empty or self.page_days != 1 or self.max_calls != 1
        ):
            raise DailyBarsPlanError("daily_bars_503_single_call_only")


def held(conn: Connection, now: dt.datetime, halt: Path, paused: Callable[[], bool] | None) -> bool:
    from app.ingest import daily_bars, daily_lists, runtime
    from app.ingest.daily_bars_routine import ITEMS, routine
    from app.ingest.state import Priority

    try:
        if (
            paused is None
            or paused()
            or daily_lists.HALT.exists()
            or halt.with_name(daily_bars.ROUTINE_HALT.name).exists()
        ):
            return True
    except (OSError, RedisError):
        return True
    core = runtime.get_ingest_core()
    if (
        core is None
        or core.engine is not conn.engine
        or core.scheduler.has_pending_before(Priority.P2)
    ):
        return True
    candidates = ITEMS.where(
        outbox.c.trade_date == now.astimezone(BEIJING).date(),
        outbox.c.kind == daily_bars.KIND,
        outbox.c.batch_kind == "daily",
        outbox.c.status.in_(("pending", "running")),
    )
    return any(routine(conn, item) for item in conn.execute(candidates).mappings())


def session_digest(days: Sequence[dt.date]) -> str:
    return hashlib.sha256(",".join(d.isoformat() for d in days).encode()).hexdigest()


def missing_runs(days: Sequence[dt.date], missing: set[dt.date]) -> Iterator[tuple[dt.date, ...]]:
    for needed, run in groupby(days, key=missing.__contains__):
        if needed:
            yield tuple(run)


def open_days(conn: Connection, start: dt.date, end: dt.date) -> tuple[dt.date, ...]:
    c = trading_calendar.c
    rows = conn.execute(
        select(c.date, c.is_open).where(c.date.between(start, end)).order_by(c.date)
    ).all()
    if end < start or len(rows) != (end - start).days + 1:
        raise DailyBarsPlanError("calendar_not_covered")
    return tuple(day for day, opened in rows if opened)


def _missing_days_by_code(
    conn: Connection, codes: Sequence[str], first: dt.date, last: dt.date,
) -> dict[str, set[dt.date]]:
    """Resolve the listed pool per session, preserving early and foreign rows."""
    c, s, h, b = trading_calendar.c, securities.c, security_listing_status_history.c, daily_bars.c
    # The manual codes file can exceed PostgreSQL's scalar bind limit.
    requested = bindparam("requested_codes", type_=ARRAY(Text()))
    existing = select(b.code).where(
        b.code == s.code, b.trade_date == c.date, b.trade_date.between(first, last),
        b.adj_type == "none", ~replaceable_local_day(),
    )
    dates = (
        select(s.code, c.date)
        .select_from(
            trading_calendar.join(securities, s.code == any_(requested)).outerjoin(
                security_listing_status_history,
                (h.code == s.code)
                & (h.valid_from <= c.date)
                & (h.valid_until.is_(None) | (h.valid_until > c.date)),
            )
        )
        .where(
            c.date.between(first, last),
            c.is_open.is_(True),
            s.type == "stock",
            s.list_date.is_not(None) | h.code.is_not(None),
            s.exchange == func.right(s.code, 2),
            s.list_date.is_(None) | (s.list_date <= c.date),
            s.delist_date.is_(None) | (s.delist_date > c.date),
            func.coalesce(h.listing_status, s.listing_status) == "listed",
            ~existing.exists(),
        )
    )
    missing: dict[str, set[dt.date]] = {}
    for code, day in conn.execute(dates, {"requested_codes": list(codes)}):
        missing.setdefault(code, set()).add(day)
    return missing


def missing_days(conn: Connection, code: str, first: dt.date, last: dt.date) -> set[dt.date]:
    """Check a single security, including when the consumer revalidates a queued page."""
    return _missing_days_by_code(conn, (code,), first, last).get(code, set())


@dataclass(frozen=True)
class Schedule:
    missing: int
    pages: int
    enqueued: int
    available_calls: int
    limit_issue: str | None
    protected: int
    uncertain_days: int


def _scope(
    owner: uuid.UUID, licence: uuid.UUID, start: dt.date, end: dt.date,
    codes: Sequence[str], batch: MultidayBatch,
) -> str:
    digest = hashlib.sha256(
        f"{owner}:{licence}:{start}:{end}:{batch.page_days}:{','.join(codes)}".encode()
    ).hexdigest()
    if batch.recheck_settled_empty:
        return "empty-" + digest
    if batch.recheck_settled_503:
        return SETTLED_503_PREFIX + digest
    return digest


def _registered_503(
    conn: Connection, owner: uuid.UUID, licence: uuid.UUID, day: dt.date, scope: str,
) -> bool:
    return conn.scalar(select(outbox.c.id).where(
        outbox.c.user_id == owner,
        outbox.c.source_licence_id == licence,
        outbox.c.trade_date == day,
        outbox.c.idempotency_key.contains(f":md={scope}:", autoescape=True),
    ).limit(1)) is not None


def schedule(
    conn: Connection,
    *,
    owner: uuid.UUID,
    codes: Sequence[str],
    start: dt.date,
    end: dt.date,
    batch: MultidayBatch,
    now: dt.datetime,
    apply: bool,
    grant_reader: GrantReader | None = None,
    history_expires_at: dt.datetime | None = None,
) -> Schedule:
    from app.ingest import daily_bars as fetcher
    from app.ingest.daily_bars_consumer import _authorized
    from app.marketdata.daily_bars_outbox import enqueue, parse_call_cap, valid_grant

    if now.utcoffset() is None:
        raise ValueError("multiday clock must include timezone")
    local = now.astimezone(BEIJING)
    if end > local.date() or (end == local.date() and local.time() < FINAL_AFTER):
        raise DailyBarsPlanError("daily_bars_not_final")
    if apply and backfill_start_blocked(now):
        raise DailyBarsPlanError("daily_bars_batch_expired")
    ordered = sorted(set(codes))
    if batch.recheck_settled_empty and start != end:
        raise DailyBarsPlanError("daily_bars_empty_recheck_single_day_only")
    if batch.recheck_settled_503 and (len(ordered) != 1 or start != end):
        raise DailyBarsPlanError("daily_bars_503_single_call_only")
    if not ordered:
        raise DailyBarsPlanError("daily_bars_multiday_empty_list")
    for code in ordered:
        if code.endswith(".BJ"):
            raise DailyBarsPlanError("daily_bars_multiday_sh_sz_only")
        fetcher.history_path(code)
    days = open_days(conn, start, end)
    cap = parse_call_cap({"tag": batch.tag, "max_calls": batch.max_calls})
    if cap["tag"] != batch.tag:
        raise DailyBarsPlanError("daily_bars_multiday_tag_invalid")
    grant = (grant_reader(owner) if grant_reader else
             fetcher.read_daily_bars_grant(now=now, user_id=owner))
    if not valid_grant(grant, owner, now) or not _authorized(conn, {
        "user_id": owner, "source_licence_id": grant.licence_id,
        "receipt_id": grant.receipt_id, "receipt_digest": grant.digest,
    }, grant, now):
        raise DailyBarsPlanError("data_licence_unavailable")
    scope = _scope(owner, grant.licence_id, start, end, ordered, batch)
    if apply:
        from app.marketdata.daily_bars_outbox import batch_budget

        if batch_budget("backfill").kind == "unset":
            raise DailyBarsPlanError("daily_bars_http_budget_unset")
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('multiday'),hashtext(:tag))"),
                     {"tag": batch.tag})
        if batch.recheck_settled_503:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('daily-bars-503'),hashtext(:scope))"),
                {"scope": scope},
            )
    if batch.recheck_settled_503 and _registered_503(conn, owner, grant.licence_id, start, scope):
        missing_count = len(missing_days(conn, ordered[0], start, end))
        return Schedule(
            missing_count, 0, 0, 0,
            "daily_bars_503_already_registered" if missing_count else None, missing_count, 0,
        )
    binding = (owner, grant.licence_id, grant.receipt_id, grant.digest)
    available = allowance(conn, batch, scope, binding)
    # One history lookup per session, independent of the number of symbols.
    excluded = {d: protected(conn, owner, d, grant.licence_id, batch, codes=ordered, now=now)
                for d in days}
    missing_by_code = _missing_days_by_code(conn, ordered, start, end)
    cells = pages = enqueued = skipped = 0
    uncertain: set[dt.date] = set()
    for code in ordered:
        if not (missing := missing_by_code.get(code)):
            continue
        cells += len(missing)
        permitted = set()
        for day in missing:
            previous = excluded[day]
            if previous is None:
                uncertain.add(day)
            elif code not in previous:
                permitted.add(day)
        skipped += len(missing) - len(permitted)
        for run in missing_runs(days, permitted):
            for offset in range(0, len(run), batch.page_days):
                page = run[offset:offset + batch.page_days]
                pages += 1
                if apply and pages <= available:
                    enqueued += enqueue(
                        conn, user_id=owner, trade_date=page[-1], batch_kind="backfill",
                        window_trading_days=len(page), codes=[code], call_cap=cap, now=now,
                        multiday=f"{scope}:{session_digest(page)}:{page[0]}",
                        history_expires_at=history_expires_at,
                        grant_reader=lambda _: grant,
                    )
    issue = None
    if cells and not pages:
        issue = "daily_bars_unverified_attempt" if uncertain else "daily_bars_prior_reservation"
    elif pages and not available:
        issue = fetcher.CALL_CAP_REACHED
    return Schedule(cells, pages, enqueued, available, issue, skipped, len(uncertain))


def _page_key(item: RowMapping, code: str, days: Sequence[dt.date], batch: MultidayBatch) -> str:
    from app.marketdata.daily_bars_outbox import codes_key

    local = item["created_at"].astimezone(BEIJING)
    return (f"{item['user_id']}:{item['trade_date']}:{len(days)}:backfill:0{codes_key([code])}"
            f":universe=multiday_history:d={local:%Y%m%d}:md={item['stats']['multiday']}"
            f":limit={batch.max_calls}:call_cap={batch.tag}")


def exact_unknown_wire(conn: Connection, item: RowMapping, page: tuple[str, ...]) -> bool:
    return _failed_wire_matches(conn, item, page, None, "uncertain_network_result")


def _failed_wire_matches(
    conn: Connection, item: RowMapping, page: tuple[str, ...],
    http_status: int | None, provider_code: str | None,
) -> bool:
    """Prove the intent's only wire, including its actual settlement and bounded response."""
    stats = item["stats"]
    if (
        not re.fullmatch(r"[0-9a-f]{64}:[0-9a-f]{64}:\d{4}-\d{2}-\d{2}", stats["multiday"])
        or stats.get("codes_filter") != [page[0]] or stats.get("plan") != [list(page)]
        or stats.get("transport_evidence_write_failed") or stats.get("recovery_hard_halt")
        or type(stats.get("reserved")) is not int or stats["reserved"] != 1
        or type(stats.get("settled")) is not int or stats["settled"] != int(http_status is not None)
    ):
        return False
    r = ingest_request_log.c
    prefix = f"transport:{item['id']}:"
    wires = conn.execute(select(r.id, r.dedup_key, r.licence_id, r.requester, r.priority,
                                r.dataset, r.endpoint_key, r.symbols_count, r.status,
                                r.http_status, r.mairui_code, r.requested_at, r.finished_at).where(
        r.requested_at >= item["created_at"], r.dedup_key.startswith(prefix, autoescape=True),
    ).limit(2)).all()
    if len(wires) != 1:
        return False
    wire, = wires
    expected = prefix + ":".join(page) + ":"
    return (
        wire.dedup_key.startswith(expected)
        and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
                         wire.dedup_key[len(expected):]) is not None
        and wire.id == uuid.uuid5(uuid.NAMESPACE_URL, wire.dedup_key)
        and wire.licence_id == item["source_licence_id"] and wire.requester == "ingest"
        and wire.priority == "P2" and wire.symbols_count == 1 and wire.dataset == "daily_bars"
        and wire.endpoint_key == "daily_bars.history" and wire.status == "failed"
        and wire.http_status == http_status and wire.mairui_code == provider_code
        and wire.finished_at is not None
        and item["attempted_at"] <= wire.requested_at <= wire.finished_at
    )


def _isolated_failure(
    conn: Connection, row: RowMapping, batch: MultidayBatch,
    binding: tuple[uuid.UUID, uuid.UUID, uuid.UUID, str],
) -> bool:
    from app.ingest.daily_bars import KIND
    from app.ingest.daily_bars_consumer import HALT_CLEARED

    stats = row["stats"]
    response = stats.get("response")
    plan = stats.get("plan")
    if (
        row["status"] != "failed"
        or row["finished_at"] is None or row["parent_finished"] is None
        or row["parent_status"] != "failed"
        or row["kind"] != KIND or row["batch_kind"] != "backfill" or row["batch_seq"] != 0
        or (row["run_kind"], row["step"], row["run_date"]) !=
           ("daily_batch", "daily_bars.fetch", row["trade_date"])
        or (row["user_id"], row["source_licence_id"], row["receipt_id"], row["receipt_digest"])
           != binding or stats.get("user_id") != str(row["user_id"])
        or stats.get("universe") != "multiday_history"
        or not isinstance(response, dict)
        or not isinstance(response.get("recognized_at"), str)
        or not isinstance(plan, list) or len(plan) != 1 or not isinstance(plan[0], list)
        or len(plan[0]) != 3 or not all(isinstance(x, str) for x in plan[0])
    ):
        return False
    http = response.get("http_status", 0)
    business = response.get("business_code", "")
    if row["parent_error"] == "daily_bars_network":
        if (row["error_code"] not in ("daily_bars_network", HALT_CLEARED)
                or response.get("classification") != "network" or http is not None
                or business is not None
                or response.get("network_result") != "uncertain_network_result"):
            return False
        wire_code = "uncertain_network_result"
    elif row["parent_error"] == row["error_code"] == "daily_bars_ip_limited":
        if (response.get("classification") != "ip_limited" or type(http) is not int
                or "network_result" in response or "network_result" in stats
                or not ((http == 429 and business in (None, "103"))
                        or (http == 200 and business == "103"))):
            return False
        wire_code = business
    else:
        return False
    code, start, end = plan[0]
    if not re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", code) or end != str(row["trade_date"]):
        return False
    try:
        days = open_days(conn, dt.date.fromisoformat(start), row["trade_date"])
        recognized = dt.datetime.fromisoformat(response["recognized_at"])
    except (DailyBarsPlanError, ValueError):
        return False
    return (
        1 <= len(days) <= MAX_PAGE_DAYS and len(days) == row["window_trading_days"]
        and recognized.utcoffset() is not None
        and row["attempted_at"] <= recognized <= row["parent_finished"]
        and str(days[0]) == start and stats["multiday"].endswith(f":{session_digest(days)}:{start}")
        and row["idempotency_key"] == _page_key(row, code, days, batch)
        and _failed_wire_matches(conn, row, (code, start, end), http, wire_code)
    )


def allowance(conn: Connection, batch: MultidayBatch, scope: str,
              binding: tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]) -> int:
    from app.ingest.daily_market_close import settled_gap

    stats = pipeline_runs.c.stats
    rows = conn.execute(ITEMS.add_columns(pipeline_runs.c.status.label("parent_status"),
                                         pipeline_runs.c.error.label("parent_error"),
                                         pipeline_runs.c.finished_at.label("parent_finished")).where(
        (stats["call_cap"]["tag"].astext == batch.tag)
        | outbox.c.idempotency_key.endswith(":call_cap=" + batch.tag, autoescape=True)
    )).mappings()
    used = 0
    for row in rows:
        status, attempted, day = row["status"], row["attempted_at"], row["trade_date"]
        error, ledger = row["error_code"], row["stats"]
        if (ledger.get("call_cap") != {"tag": batch.tag, "max_calls": batch.max_calls}
                or not str(ledger.get("multiday", "")).startswith(scope + ":")):
            raise DailyBarsPlanError("daily_bars_budget_mismatch")
        reserved = ledger.get("reserved", 0)
        if type(reserved) is not int or reserved not in (0, 1) or bool(reserved) != bool(attempted):
            raise DailyBarsPlanError("daily_bars_unverified_attempt")
        if reserved and (status != "done" or ledger.get("settled") != 1
                         or ledger.get("missing") != 0) and not settled_gap(
                             batch.tag, day, status, error, ledger,
                             recheck_empty=batch.recheck_settled_empty
                         ) and not _isolated_failure(conn, row, batch, binding):
            raise DailyBarsPlanError("daily_bars_multiday_tag_stopped")
        used += reserved
    return max(0, batch.max_calls - used)


def protected(
    conn: Connection, owner: uuid.UUID, day: dt.date, licence: uuid.UUID, batch: MultidayBatch,
    *, codes: Sequence[str] = (), now: dt.datetime | None = None,
) -> set[str] | None:
    from app.ingest.daily_bars_consumer import HALT_CLEARED, ITEMS, _cleared_listed_prefix
    from app.ingest.daily_bars_empty import confirmed_empty
    from app.marketdata.daily_bars_recovery import prior_attempts

    parents = {}
    if batch.recheck_settled_empty:
        if now is None:
            raise DailyBarsPlanError("daily_bars_empty_recheck_clock_missing")
        parents = confirmed_empty(conn, owner, day, licence, codes, now)
    if batch.recheck_settled_503:
        if now is None or len(codes) != 1:
            raise DailyBarsPlanError("daily_bars_503_single_call_only")
        code, = codes
        parent = cleared_503_parent(conn, owner, licence, code, day, now)
        if parent is not None:
            parents[code] = parent
    result = prior_attempts(conn, owner, day, exempt_settled=parents)
    if result is not None and (batch.recheck_settled_empty or batch.recheck_settled_503):
        result.update(set(codes) - parents.keys())
    if result is None or not result:
        return result
    # A cleared listed continuation must still match its parents and original file.
    rows = conn.execute(ITEMS.where(
        outbox.c.user_id == owner, outbox.c.trade_date == day,
        outbox.c.window_trading_days == 1, outbox.c.attempted_at.is_not(None),
        outbox.c.idempotency_key.contains(":universe=listed_sh_sz:", autoescape=True),
    )).mappings().all()
    for row in rows:
        stats = row["stats"]
        if row["error_code"] == HALT_CLEARED and stats.get("reserved") != stats.get("settled"):
            probe = {"trade_date": day, "user_id": owner, "source_licence_id": licence,
                     "stats": {"call_cap": {"tag": batch.tag, "max_calls": batch.max_calls}}}
            if _cleared_listed_prefix(row, probe, rows) is None:
                return None
    return result


def check_page(
    conn: Connection, item: RowMapping, days: tuple[dt.date, ...], now: dt.datetime,
) -> uuid.UUID | None:
    from app.ingest import daily_market_close
    from app.marketdata.daily_bars_outbox import parse_call_cap

    stats = item["stats"]
    cap = parse_call_cap(stats["call_cap"])
    code, = stats["codes_filter"]
    scope, sessions, first = stats["multiday"].split(":")
    recheck_503 = scope.startswith(SETTLED_503_PREFIX)
    batch = MultidayBatch(
        cap["tag"], cap["max_calls"], recheck_settled_empty=scope.startswith("empty-"),
        page_days=1 if recheck_503 else DEFAULT_PAGE_DAYS,
        recheck_settled_503=recheck_503,
    )
    if batch.recheck_settled_empty and len(days) != 1:
        raise DailyBarsPlanError("daily_bars_empty_recheck_single_day_only")
    owner, day = item["user_id"], item["trade_date"]
    licence = item["source_licence_id"]
    if batch.recheck_settled_503 and (
        days != (day,) or scope != _scope(owner, licence, day, day, [code], batch)
    ):
        raise DailyBarsPlanError("daily_bars_503_single_call_only")
    if batch.tag.startswith(daily_market_close.PREFIX):
        daily_market_close.check_group(conn, batch.tag, day, item, code)
    expected = _page_key(item, code, days, batch)
    if (item["idempotency_key"] != expected or not 1 <= len(days) <= MAX_PAGE_DAYS
            or first != str(days[0]) or session_digest(days) != sessions
            or open_days(conn, days[0], day) != days
            or missing_days(conn, code, days[0], day) != set(days)):
        raise DailyBarsPlanError("daily_bars_multiday_scope_changed")
    binding = (owner, licence, item["receipt_id"], item["receipt_digest"])
    if not allowance(conn, batch, scope, binding):
        raise DailyBarsPlanError("daily_bars_call_cap_reached")
    for target in days:
        excluded = protected(
            conn, owner, target, item["source_licence_id"], batch, codes=[code], now=now,
        )
        if (
            excluded is not None and code in excluded
            and batch.tag.startswith(daily_market_close.PREFIX)
            and item["attempted_at"] is None
            and daily_market_close.prior_paid_gap(conn, item, code, target)
        ):
            raise DailyBarsPlanError(daily_market_close.OVERLAPPING_GAP)
        if excluded is None or code in excluded:
            raise DailyBarsPlanError("daily_bars_unverified_attempt")
    if batch.recheck_settled_503:
        parent = cleared_503_parent(conn, owner, licence, code, day, now)
        if parent is None:
            raise DailyBarsPlanError("daily_bars_unverified_attempt")
        return parent
    return None


def guard_previous(
    conn: Connection, owner: uuid.UUID, page: tuple[str, ...], *,
    exempt_parent: uuid.UUID | None = None,
) -> None:
    """An older single-day consumer must not replay a charged multiday gap."""
    from app.marketdata.daily_bars_outbox import codes_key

    code, start, end = page
    c = outbox.c
    marker = codes_key([code]) + ":universe=multiday_history:"
    query = select(c.idempotency_key).where(
        c.user_id == owner, c.attempted_at.is_not(None),
        c.trade_date >= dt.date.fromisoformat(start),
        c.idempotency_key.contains(marker, autoescape=True),
    )
    if exempt_parent is not None:
        query = query.where(c.id != exempt_parent)
    for key in conn.scalars(query):
        match = re.search(r":([0-9]{4}-[0-9]{2}-[0-9]{2}):limit=", key)
        if match is None or match[1] <= end:
            raise DailyBarsPlanError("daily_bars_unverified_attempt")
