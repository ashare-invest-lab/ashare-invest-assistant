"""Fixed-list history requests. A durable intent covers one stock's contiguous gap."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING

from redis.exceptions import RedisError
from sqlalchemy import Connection, Text, any_, bindparam, func, insert, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError

from app.db.tables.daily_bars import outbox, retry_registry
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
#: BE-RETRY-UNCERTAIN-1209（方案 3.4）。一个父页完成这么久之后
#: 才允许登记一次重试。60 秒是本系统现有的等待值（消费者收到响应后等 60 秒再续）；
#: 上游一次在途请求多久落定未验证。
RETRY_DELAY = dt.timedelta(seconds=60)
#: A parent's own scope carries no mode prefix (the retry's scope is ``retry-`` plus a digest).
PARENT_SCOPE = re.compile(r"[0-9a-f]{64}:[0-9a-f]{64}:\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class MultidayBatch:
    tag: str
    max_calls: int
    page_days: int = DEFAULT_PAGE_DAYS
    recheck_settled_empty: bool = False
    recheck_settled_503: bool = False
    retry_failed_page: bool = False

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
        if self.retry_failed_page and (
            self.recheck_settled_empty or self.recheck_settled_503
            or self.page_days != 1 or self.max_calls != 1
        ):
            raise DailyBarsPlanError("daily_bars_multiday_retry_single_call_only")


def held(conn: Connection, now: dt.datetime, halt: Path, paused: Callable[[], bool] | None) -> bool:
    from app.ingest import daily_bars, daily_lists, runtime
    from app.ingest.daily_bars_routine import personal_close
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
    return any(personal_close(conn, item) for item in conn.execute(candidates).mappings())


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
    #: Only set in the explicit retry mode: what the one registered page is a retry of.
    retry_class: str | None = None
    retry_evidence: str | None = None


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
    if batch.retry_failed_page:
        from app.marketdata.daily_bars_outbox import RETRY_PREFIX

        return RETRY_PREFIX + digest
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
    if batch.retry_failed_page and (len(ordered) != 1 or start != end):
        raise DailyBarsPlanError("daily_bars_multiday_retry_single_call_only")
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
    retry_of: RetryParent | None = None
    retry_record: dict[str, str] | None = None
    if batch.retry_failed_page:
        # Prove the parent and take its registration slot before any allowance is read (3.2, 3.5).
        retry_of, retry_record = _retry_prepare(
            conn, owner=owner, licence=grant.licence_id, code=ordered[0], day=start,
            now=now, batch=batch,
        )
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
    excluded = {d: protected(conn, owner, d, grant.licence_id, batch, codes=ordered, now=now,
                            retry=retry_of)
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
                        grant_reader=lambda _: grant, retry=retry_record,
                    )
    issue = None
    if batch.retry_failed_page:
        # Never a normal "0 pages" line here: the driver reads it as nothing to do (3.9).
        if pages != 1:
            raise DailyBarsPlanError("daily_bars_multiday_retry_not_missing")
    elif cells and not pages:
        issue = "daily_bars_unverified_attempt" if uncertain else "daily_bars_prior_reservation"
    elif pages and not available:
        issue = fetcher.CALL_CAP_REACHED
    if apply and retry_of is not None:
        # No fresh intent to point at (its key was taken) is a mismatch: nothing is registered.
        _retry_register(conn, parent=retry_of, owner=owner, tag=batch.tag, now=now)
    return Schedule(
        cells, pages, enqueued, available, issue, skipped, len(uncertain),
        retry_class=retry_of.retry_class if retry_of is not None else None,
        retry_evidence=retry_of.evidence if retry_of is not None else None,
    )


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
        # A retry page (scope ``retry-…``) is an ordinary one-day page here too.
        not re.fullmatch(r"(?:(?:retry|empty)-)?[0-9a-f]{64}:[0-9a-f]{64}:\d{4}-\d{2}-\d{2}",
                         str(stats.get("multiday", "")))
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


@dataclass(frozen=True)
class RetryParent:
    """The one finished attempt that an explicit retry of one code-day names (plan 3.1).

    Every field is rebuilt from that attempt's own outbox, run and wire rows; ``code`` and
    ``day`` are what it was proven for.
    """

    outbox_id: uuid.UUID
    code: str
    day: dt.date
    parent_kind: str
    retry_class: str
    tag: str | None
    finished_at: dt.datetime
    evidence: str

    @property
    def settled(self) -> bool:
        return self.retry_class == "settled_empty"


def _one_page(stats: Mapping[str, object], code: str) -> list[str] | None:
    """The ledger's only page when it is three strings asking for this code, else None."""
    plan = stats.get("plan")
    if not isinstance(plan, list) or len(plan) != 1:
        return None
    page = plan[0]
    if not isinstance(page, list) or len(page) != 3 or not all(isinstance(x, str) for x in page):
        return None
    return page if page[0] == code else None


def _settled_empty_page(
    conn: Connection, row: RowMapping, page: list[str], batch: MultidayBatch,
    binding: tuple[uuid.UUID, uuid.UUID, uuid.UUID, str],
) -> dt.datetime | None:
    """When the one call of a one-day page was answered 200 without rows, else None.

    ``page`` is the ledger's only page for one code (``_one_page``). This is the page the
    consumer already settles as ``missing=1 / empty_response``. It is proven from the page's
    own rows the way an unknown-result page is (``_isolated_failure``), with the answered wire
    (done, 200, no provider code) in place of the failed one.
    """
    from app.ingest.daily_bars import KIND

    stats = row["stats"]
    code, day = page[0], row["trade_date"]
    date = str(day)
    if (
        row["status"] != "failed"
        or row["finished_at"] is None or row["parent_finished"] is None
        or row["parent_status"] != "partial"
        or row["parent_error"] != "daily_bars_multiday_incomplete"
        or row["error_code"] != "daily_bars_multiday_incomplete"
        or row["kind"] != KIND or row["batch_kind"] != "backfill" or row["batch_seq"] != 0
        or (row["run_kind"], row["step"], row["run_date"])
        != ("daily_batch", "daily_bars.fetch", day)
        or (row["user_id"], row["source_licence_id"], row["receipt_id"], row["receipt_digest"])
        != binding or stats.get("user_id") != str(row["user_id"])
        or stats.get("universe") != "multiday_history" or stats.get("window_trading_days") != 1
        or page != [code, date, date]
        or not re.fullmatch(r"[0-9]{6}\.(?:SH|SZ)", code)
        or stats.get("codes_filter") != [code]
        or stats.get("codes") != 1
        or type(stats.get("reserved")) is not int or stats["reserved"] != 1
        or type(stats.get("settled")) is not int or stats["settled"] != 1
        or stats.get("missing") != 1 or stats.get("missing_dates") != [date]
        or stats.get("issues") != [f"daily_bars_missing:{code}"]
        or stats.get("target_results") != [
            {"code": code, "trade_date": date, "missing_reason": "empty_response"}]
        or any(stats.get(key) != 0 for key in ("inserted", "unchanged", "conflicts", "suspended"))
        or stats.get("transport_evidence_write_failed") or stats.get("recovery_hard_halt")
        or "response" in stats or "network_result" in stats
        or not PARENT_SCOPE.fullmatch(str(stats.get("multiday", "")))
        or row["idempotency_key"] != _page_key(row, code, (day,), batch)
    ):
        return None
    r = ingest_request_log.c
    expected = f"transport:{row['id']}:{code}:{day}:{day}:"
    wires = conn.execute(select(
        r.id, r.dedup_key, r.licence_id, r.requester, r.priority, r.symbols_count, r.status,
        r.http_status, r.mairui_code, r.finished_at, r.requested_at,
    ).where(
        r.dataset == "daily_bars", r.endpoint_key == "daily_bars.history",
        r.requested_at >= row["created_at"],
        r.dedup_key.startswith(expected, autoescape=True),
        ~r.dedup_key.endswith(":pre_send", autoescape=True),
    ).limit(2)).all()
    if len(wires) != 1:
        return None
    wire, = wires
    settled = wire.finished_at
    if (
        re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
                     wire.dedup_key[len(expected):]) is None
        or wire.licence_id != row["source_licence_id"] or wire.requester != "ingest"
        or wire.priority != "P2" or wire.symbols_count != 1
        or wire.status != "done" or wire.http_status != 200 or wire.mairui_code is not None
        or wire.id != uuid.uuid5(uuid.NAMESPACE_URL, wire.dedup_key)
        or not isinstance(settled, dt.datetime)
        or not row["attempted_at"] <= wire.requested_at <= settled
    ):
        return None
    return settled


def retry_parent(
    conn: Connection, *, owner: uuid.UUID, licence: uuid.UUID, code: str, day: dt.date,
    now: dt.datetime,
) -> RetryParent:
    """Prove the one finished attempt that a retry of this code-day may name (plan 3.1).

    Class A is a one-day page whose single call ended with an unknown network result. Class B
    is an empty 200 answer: from a one-day page (B2) or from the routine batch (B1). A page
    that is itself a retry, and every other failure (limit answers, business errors, stopped
    lists), proves nothing. The binding and the batch are the parent row's own, so the retry's
    receipt may differ from the parent's.
    """
    from app.ingest.daily_bars_empty import _later_close, settled_empty_parents
    from app.marketdata.daily_bars_outbox import parse_call_cap

    run = pipeline_runs.c
    candidates = conn.execute(
        ITEMS.add_columns(run.status.label("parent_status"), run.error.label("parent_error"),
                          run.finished_at.label("parent_finished")).where(
            outbox.c.user_id == owner, outbox.c.source_licence_id == licence,
            outbox.c.trade_date == day, outbox.c.batch_kind == "backfill",
            outbox.c.window_trading_days == 1, outbox.c.status == "failed",
            outbox.c.attempted_at.is_not(None), outbox.c.finished_at.is_not(None),
            outbox.c.finished_at <= now, run.stats["universe"].astext == "multiday_history",
        ).order_by(outbox.c.finished_at)
    ).mappings().all()
    for row in candidates:
        if _one_page(row["stats"], code) is not None and "retry" in row["stats"]:
            # A retry page is never a parent: its own slot is the only thing that counts.
            raise DailyBarsPlanError("daily_bars_multiday_retry_is_retry")
    for row in candidates:
        page = _one_page(row["stats"], code)
        if page is None:
            continue
        try:
            cap = parse_call_cap(row["stats"].get("call_cap"))
        except ValueError:
            continue
        parent_batch = MultidayBatch(cap["tag"], cap["max_calls"])
        binding = (row["user_id"], row["source_licence_id"], row["receipt_id"],
                   row["receipt_digest"])
        if (row["parent_error"] == "daily_bars_network"
                and _isolated_failure(conn, row, parent_batch, binding)):
            return RetryParent(row["id"], code, day, "multiday_page", "uncertain_network_result",
                               parent_batch.tag, row["finished_at"], "none")
        if row["parent_error"] == "daily_bars_multiday_incomplete":
            settled = _settled_empty_page(conn, row, page, parent_batch, binding)
            if settled is not None:
                later = _later_close(conn, code, day, licence, settled, now)
                return RetryParent(row["id"], code, day, "multiday_page", "settled_empty",
                                   parent_batch.tag, row["finished_at"],
                                   "later_close" if later else "none")
    routine = settled_empty_parents(conn, owner, day, licence, [code], now).get(code)
    if routine is not None:
        finished = conn.scalar(select(outbox.c.finished_at).where(outbox.c.id == routine[0]))
        if finished is not None:
            later = _later_close(conn, code, day, licence, routine[1], now)
            return RetryParent(routine[0], code, day, "routine_batch", "settled_empty", None,
                               finished, "later_close" if later else "none")
    raise DailyBarsPlanError("daily_bars_multiday_retry_parent_unverified")


def _retry_intents(conn: Connection, parent: uuid.UUID, code: str) -> list[RowMapping]:
    """Every outbox row whose ledger names this code-day of this parent (plan 3.2).

    No index on the audit block yet (plan note); registration is a rare, manual step.
    """
    audit = pipeline_runs.c.stats["retry"]
    return list(conn.execute(
        ITEMS.where(audit["parent"].astext == str(parent), audit["code"].astext == code)
    ).mappings().all())


def expired_unsent(row: RowMapping) -> bool:
    """The consumer ended this intent before any reservation: no call was possible (plan 3.2)."""
    reserved = row["stats"].get("reserved")
    return (
        row["status"] == "failed" and row["error_code"] == "daily_bars_batch_expired"
        and row["attempted_at"] is None and row["finished_at"] is not None
        and (reserved is None or (type(reserved) is int and reserved == 0))
    )


def _registry_row(conn: Connection, parent: uuid.UUID, code: str) -> RowMapping | None:
    """The registry slot of one code-day: a routine batch holds one per code."""
    return conn.execute(
        select(retry_registry).where(
            retry_registry.c.parent_outbox_id == parent, retry_registry.c.code == code,
        )
    ).mappings().first()


def _retry_guard(conn: Connection, parent: uuid.UUID, code: str) -> list[RowMapping]:
    """The one registration guard, run under the parent's advisory lock (plan 3.2).

    The registry slot of this code-day and its intents must agree, and every intent must
    be a terminal expired-unsent one; anything else is still holding the slot. Another
    code-day of the same parent has a slot of its own and is not looked at. Returns the
    intents (all expired and unsent when this returns).
    """
    current = _registry_row(conn, parent, code)
    intents = _retry_intents(conn, parent, code)
    ids = {row["id"] for row in intents}
    if (current is None) != (not ids):
        raise DailyBarsPlanError("daily_bars_multiday_retry_registry_mismatch")
    if current is not None and current["retry_outbox_id"] not in ids:
        raise DailyBarsPlanError("daily_bars_multiday_retry_registry_mismatch")
    for row in intents:
        if not expired_unsent(row):
            raise DailyBarsPlanError("daily_bars_multiday_retry_already_registered")
    return intents


def _retry_register(
    conn: Connection, *, parent: RetryParent, owner: uuid.UUID, tag: str, now: dt.datetime,
) -> None:
    """Point the code-day's slot at the intent enqueued in this transaction (plan 3.2, 3.3)."""
    stats = pipeline_runs.c.stats
    intents = conn.execute(
        select(outbox.c.id).join_from(outbox, pipeline_runs).where(
            outbox.c.user_id == owner, outbox.c.trade_date == parent.day,
            outbox.c.created_at == now, stats["retry"]["parent"].astext == str(parent.outbox_id),
            stats["retry"]["code"].astext == parent.code,
        )
    ).scalars().all()
    if len(intents) != 1:
        raise DailyBarsPlanError("daily_bars_multiday_retry_registry_mismatch")
    values: dict[str, object] = {
        "retry_outbox_id": intents[0], "retry_class": parent.retry_class,
        "parent_kind": parent.parent_kind, "evidence": parent.evidence, "tag": tag,
        "registered_at": now,
    }
    try:
        slot = (retry_registry.c.parent_outbox_id == parent.outbox_id)
        moved = conn.execute(retry_registry.update().where(
            slot, retry_registry.c.code == parent.code,
        ).values(re_registrations=retry_registry.c.re_registrations + 1, **values)).rowcount
        if moved:
            return
        conn.execute(insert(retry_registry).values(
            parent_outbox_id=parent.outbox_id, code=parent.code, re_registrations=0, **values))
    except IntegrityError:
        # A second applicant that got past the advisory lock: the primary key lets one in.
        raise DailyBarsPlanError("daily_bars_multiday_retry_already_registered") from None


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
    retry: RetryParent | None = None,
    b1_parents: Mapping[str, frozenset[uuid.UUID]] | None = None,
) -> set[str] | None:
    from app.ingest.daily_bars_consumer import HALT_CLEARED, ITEMS, _cleared_listed_prefix
    from app.ingest.daily_bars_empty import confirmed_empty, proven_b1_attempts
    from app.ingest.daily_market_close import PREFIX
    from app.marketdata.daily_bars_recovery import prior_attempts

    parents: dict[str, uuid.UUID | Set[uuid.UUID]] = {}
    uncertain: dict[str, uuid.UUID] = {}
    if batch.retry_failed_page:
        # Only the one named page is left out, and only for the caller that proved it (3.1):
        # an unknown-result page through ``exempt_uncertain``, a settled one through
        # ``exempt_settled``. Every other covering row still excludes the code.
        if (retry is None or len(codes) != 1 or codes[0] != retry.code or day != retry.day):
            raise DailyBarsPlanError("daily_bars_unverified_attempt")
        if retry.settled:
            parents[retry.code] = retry.outbox_id
        else:
            uncertain[retry.code] = retry.outbox_id
    if batch.recheck_settled_empty:
        if now is None:
            raise DailyBarsPlanError("daily_bars_empty_recheck_clock_missing")
        if batch.tag.startswith(PREFIX):
            if b1_parents is None:
                b1_parents = proven_b1_attempts(
                    conn, owner=owner, licence=licence, codes=codes, day=day, now=now,
                )
            parents.update(b1_parents)
        else:
            parents.update(confirmed_empty(conn, owner, day, licence, codes, now))
    if batch.recheck_settled_503:
        if now is None or len(codes) != 1:
            raise DailyBarsPlanError("daily_bars_503_single_call_only")
        code, = codes
        parent = cleared_503_parent(conn, owner, licence, code, day, now)
        if parent is not None:
            parents[code] = parent
    result = prior_attempts(
        conn, owner, day, exempt_settled=parents, exempt_uncertain=uncertain or None,
    )
    if result is not None and (
        (batch.recheck_settled_empty and not batch.tag.startswith(PREFIX))
        or batch.recheck_settled_503
    ):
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


def _retry_prepare(
    conn: Connection, *, owner: uuid.UUID, licence: uuid.UUID, code: str, day: dt.date,
    now: dt.datetime, batch: MultidayBatch,
) -> tuple[RetryParent, dict[str, str]]:
    """Registration-time checks of the retry mode, all before ``allowance()`` (3.1, 3.2, 3.4).

    Returns the proven parent and the audit block for the new intent's ledger (3.7).
    """
    parent = retry_parent(conn, owner=owner, licence=licence, code=code, day=day, now=now)
    if parent.tag == batch.tag:
        raise DailyBarsPlanError("daily_bars_multiday_retry_tag_conflicts_parent")
    if now < parent.finished_at + RETRY_DELAY:
        raise DailyBarsPlanError("daily_bars_multiday_retry_too_early")
    # The lock keeps the parent's granularity: coarser than the slot and still correct,
    # because what occupies a slot is judged per code-day below.
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('multiday-retry'),hashtext(:parent))"),
        {"parent": str(parent.outbox_id)},
    )
    # The slot comes before the coverage read: once a retry was sent, that is what refuses.
    intents = _retry_guard(conn, parent.outbox_id, parent.code)
    today = now.astimezone(BEIJING).date()
    for row in intents:
        cap = row["stats"].get("call_cap")
        if (isinstance(cap, dict) and cap.get("tag") == batch.tag
                and row["created_at"].astimezone(BEIJING).date() == today):
            # Same owner, day, list, scope, limit, tag and registration day: the expired
            # unsent intent still holds that idempotency key, so nothing new can be enqueued.
            raise DailyBarsPlanError("daily_bars_multiday_retry_intent_exists")
    covered = protected(conn, owner, day, licence, batch, codes=[code], now=now, retry=parent)
    if covered is None:
        raise DailyBarsPlanError("daily_bars_unverified_attempt")
    if code in covered:
        raise DailyBarsPlanError("daily_bars_multiday_retry_other_attempt_covers")
    return parent, {
        "parent": str(parent.outbox_id), "code": parent.code,
        "class": parent.retry_class,
        "parent_kind": parent.parent_kind, "evidence": parent.evidence,
        "registered_at": now.isoformat(),
    }


def _retry_send_check(
    conn: Connection, item: RowMapping, *, code: str, day: dt.date, now: dt.datetime,
) -> RetryParent:
    """Right before the call: this intent is the registered and still proven retry (plan 3.5)."""
    from app.marketdata.daily_bars_outbox import parse_call_cap

    record = item["stats"].get("retry")
    named = record.get("parent") if isinstance(record, dict) else None
    named_code = record.get("code") if isinstance(record, dict) else None
    cap = parse_call_cap(item["stats"]["call_cap"])
    try:
        parent = retry_parent(
            conn, owner=item["user_id"], licence=item["source_licence_id"], code=code,
            day=day, now=now,
        )
        if (not isinstance(named, str) or parent.outbox_id != uuid.UUID(named)
                or named_code != code):
            raise DailyBarsPlanError("daily_bars_unverified_attempt")
    except (DailyBarsPlanError, ValueError):
        # A parent that no longer proves, a ledger without a parent or with another
        # code, an unparsable id.
        raise DailyBarsPlanError("daily_bars_unverified_attempt") from None
    if parent.tag == cap["tag"]:
        raise DailyBarsPlanError("daily_bars_multiday_retry_tag_conflicts_parent")
    current = _registry_row(conn, parent.outbox_id, code)
    if current is None or current["retry_outbox_id"] != item["id"]:
        raise DailyBarsPlanError("daily_bars_unverified_attempt")
    return parent


def check_page(
    conn: Connection, item: RowMapping, days: tuple[dt.date, ...], now: dt.datetime,
) -> uuid.UUID | Set[uuid.UUID] | None:
    from app.ingest import daily_market_close
    from app.ingest.daily_bars_empty import proven_b1_attempts
    from app.marketdata.daily_bars_outbox import RETRY_PREFIX, parse_call_cap

    stats = item["stats"]
    cap = parse_call_cap(stats["call_cap"])
    code, = stats["codes_filter"]
    scope, sessions, first = stats["multiday"].split(":")
    recheck_503 = scope.startswith(SETTLED_503_PREFIX)
    retrying = scope.startswith(RETRY_PREFIX)
    batch = MultidayBatch(
        cap["tag"], cap["max_calls"], recheck_settled_empty=scope.startswith("empty-"),
        page_days=1 if recheck_503 or retrying else DEFAULT_PAGE_DAYS,
        recheck_settled_503=recheck_503, retry_failed_page=retrying,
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
    retry_of = None
    if batch.retry_failed_page:
        # Before any allowance is read: the parent is proven again from this intent's own
        # ledger, the registry slot points at this intent, and the tag differs (plan 3.5).
        retry_of = _retry_send_check(conn, item, code=code, day=day, now=now)
    binding = (owner, licence, item["receipt_id"], item["receipt_digest"])
    if not allowance(conn, batch, scope, binding):
        raise DailyBarsPlanError("daily_bars_call_cap_reached")
    b1_parents = (
        proven_b1_attempts(
            conn, owner=owner, licence=licence, codes=[code], day=day, now=now,
            exclude_outbox_id=item["id"],
        )
        if batch.recheck_settled_empty and batch.tag.startswith(daily_market_close.PREFIX) else None
    )
    for target in days:
        excluded = protected(
            conn, owner, target, item["source_licence_id"], batch, codes=[code], now=now,
            retry=retry_of, b1_parents=b1_parents,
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
    # The caller lets this one page through its older-attempt check (plan 3.5, step 5).
    return retry_of.outbox_id if retry_of is not None else (b1_parents or {}).get(code)


def guard_previous(
    conn: Connection, owner: uuid.UUID, page: tuple[str, ...], *,
    exempt_parent: uuid.UUID | Set[uuid.UUID] | None = None,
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
        ids = (exempt_parent,) if isinstance(exempt_parent, uuid.UUID) else exempt_parent
        query = query.where(c.id.not_in(ids))
    for key in conn.scalars(query):
        match = re.search(r":([0-9]{4}-[0-9]{2}-[0-9]{2}):limit=", key)
        if match is None or match[1] <= end:
            raise DailyBarsPlanError("daily_bars_unverified_attempt")
