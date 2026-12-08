"""日 K 分型批次预算与 ingest 侧拉取（C2，契约 §9.3）。

日常与回填有效常量各自默认0（unset），仅接受各自硬界内的正整数。
不进Settings、不读环境或回执放宽预算；移除旧unlimited路径。
打开任一生效常量仍属单D，须用户本人批准，本模块不提供切换入口。

麦蕊出网只经 egress.mairui_get。k 未测得前，单日按每标的一段计计划调用。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict, cast

from sqlalchemy.engine import Connection, Engine

from app.bj_offline_volume import CodeReject, _decimal, _is_suspended, _trade_date, market_of
from app.common.errors import AppError
from app.ingest import daily_lists, egress, runtime
from app.ingest.daily_bars_multiday import MAX_PAGE_DAYS
from app.ingest.daily_bars_plan import BEIJING, DailyBarsPlanError, segments, window_days
from app.ingest.daily_bars_schedule import HistoryWindowDeferredError
from app.ingest.daily_lists import STOP as LISTS_STOP
from app.ingest.daily_lists import DailyHaltError, response_signal
from app.ingest.daily_reference_audit import DailyReferenceAudit
from app.ingest.egress import HALT_HARD, EgressDenied, WireNetworkError
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import (
    SF_UNKNOWN,
    BarGap,
    DailyBar,
    DailyBarsResult,
    HistoryConfirmation,
    _empty_stats,
    _record_run,
    daily_universe,
    listed_sh_sz_codes,
    record_target_results,
    target_results,
    upsert_daily_bars,
)
from app.marketdata.daily_snapshot import FINAL_AFTER
from app.reports.service import covered

if TYPE_CHECKING:
    from app.ingest.daily_bars_gapfill import GapfillInputs


# 契约 §9.3 开放值，依据 TEAM-RULES 11-29 08:05 北京 单D 代批。
DAILY_BARS_BATCH_LIMIT: int = 500
DAILY_BARS_BACKFILL_BATCH_LIMIT: int = 2000
DAILY_BARS_BATCH_CEILING = 2000
DAILY_BARS_DAILY_BATCH_CEILING = 500
AUTHORIZATION = Path("/run/aia/receipts/mairui-daily-bars.json")
HALT = Path("/run/aia/state/halt/mairui-daily-bars.HALTED")
ROUTINE_HALT = HALT.with_name("mairui-daily-bars-routine.HALTED")
# 日 K 回执与日 K outbox 共用。
KIND = "mairui_daily_bars"
RECOVERY_STOPPED = "daily_bars_recovery_stopped"
CALL_CAP_REACHED = "daily_bars_call_cap_reached"
SH_SZ_CODE = re.compile(r"[0-9]{6}\.(SH|SZ)")
BJ_ROUTE = "/bj/history/{code}/d/{adjust}/"
BjAdjustment = Literal["n", "b"]
BJ_ADJUSTMENTS: tuple[BjAdjustment, ...] = ("n", "b")
BJ_STORAGE_ADJUSTMENT = {"n": "none", "b": "hfq"}


def persist_halt(halt: Path, payload: bytes = HALT_HARD) -> bool:
    """O_EXCL 0600 fsync. FileExistsError counts as success. Returns False on I/O error."""
    try:
        fd = os.open(halt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        return True
    except FileExistsError:
        return True
    except Exception:  # noqa: BLE001
        return False


Transport = Callable[[str, dt.date, dt.date], tuple[int, DailyBar | DailyBarsResult | None]]
GrantReader = Callable[[], object | None]
Clock = Callable[[], dt.datetime]


@dataclass(frozen=True)
class DailyBarsBudget:
    kind: Literal["unset", "capped"]
    cap: int | None = None


class OldBjCodeError(DailyHaltError):
    """A historical BJ identity that is deliberately excluded from requests."""


def bj_history_path(code: str, adjust: BjAdjustment = "n") -> str:
    if not re.fullmatch(r"[0-9]{6}\.BJ", code):
        raise DailyHaltError("bj_code_invalid")
    if code.startswith(("43", "83", "87")):
        raise OldBjCodeError("bj_old_code_not_requested")
    if not code.startswith("920") or adjust not in BJ_ADJUSTMENTS:
        raise DailyHaltError("bj_code_invalid")
    return BJ_ROUTE.format(code=code, adjust=adjust)


def history_path(code: str) -> str:
    if isinstance(code, str) and SH_SZ_CODE.fullmatch(code):
        try:
            if market_of(code[:6]) == code[-2:]:
                return f"/hsstock/history/{code}/d/n/"
        except CodeReject:
            pass
    raise DailyHaltError("daily_bars_code_invalid")


def listed_sh_sz_history_codes(conn: Connection, trade_date: dt.date) -> list[str]:
    """Filter bad master codes before any request can turn them into a HALT."""
    codes = []
    for code in listed_sh_sz_codes(conn, trade_date):
        try:
            history_path(code)
        except DailyHaltError:
            continue
        codes.append(code)
    return codes


def validate_backfill_universe(
    universe: str | None,
    batch_kind: str,
    codes: Sequence[str] | None,
    *,
    capped_list: bool = False,
    window_trading_days: int | None = None,
) -> None:
    if universe == "multiday_history":
        if (not capped_list or batch_kind != "backfill" or type(window_trading_days) is not int
                or not 1 <= window_trading_days <= MAX_PAGE_DAYS or not codes or len(codes) != 1):
            raise DailyBarsPlanError("daily_bars_multiday_scope_changed")
        history_path(codes[0])
        return
    if capped_list and (
        batch_kind != "backfill"
        or type(window_trading_days) is not int
        or window_trading_days != 1
        or not codes
        or any(not isinstance(code, str) or not SH_SZ_CODE.fullmatch(code) for code in codes)
    ):
        raise ValueError("call_cap requires an explicit SH/SZ list and one-day backfill")
    if universe is None:
        return
    if universe != "listed_sh_sz":
        raise ValueError("invalid daily-bar universe")
    if batch_kind != "backfill":
        raise ValueError("universe requires batch_kind=backfill")
    if codes is not None and not capped_list:
        raise ValueError("universe and codes are mutually exclusive without a call cap")


def history_query(start: dt.date, end: dt.date) -> str:
    """两端均发；上游单日 st=et 的行为未验证。"""
    return f"?st={start.isoformat().replace('-', '')}&et={end.isoformat().replace('-', '')}"


def _history_row(code: str, day: dt.date, row: dict[str, object]) -> DailyBar | BarGap:
    for key in ("code", "dm", "symbol", "secu_code", "security"):
        identity = str(row.get(key, "")).upper().replace(" ", "")
        if identity and identity not in (code, code[:6], code.replace(".", "")):
            raise ValueError
    sf: object = row.get("sf")
    if not (
        (type(sf) is int and sf in (0, 1))
        or (isinstance(sf, str) and sf in ("0", "1"))
        or (isinstance(sf, float) and sf in (0, 1))
        or (isinstance(sf, Decimal) and sf.is_finite() and sf in (0, 1))
    ):
        return BarGap(code, day, "no_source", SF_UNKNOWN)
    suspended = _is_suspended(int(sf))
    open_, high, low, close, pc, lots, amount = (
        None if (suspended or k == "pc") and row.get(k) in (None, "")
        else _decimal(row.get(k), k)
        for k in ("o", "h", "l", "c", "pc", "v", "a")
    )
    if any(p is not None and p <= 0 for p in (open_, high, low, close, pc)):
        raise ValueError
    if (
        not suspended
        and open_ is not None and high is not None and low is not None and close is not None
        and not low <= min(open_, close) <= max(open_, close) <= high
    ):
        raise ValueError
    if amount is not None and amount < 0:
        raise ValueError
    shares = None
    if lots is not None:
        sign, digits, exponent = lots.as_tuple()
        if not isinstance(exponent, int):
            raise ValueError
        shares = Decimal((sign, digits, exponent + 2))
        if shares < 0 or shares != shares.to_integral_value():
            raise ValueError
    return DailyBar(code, day, "none", open_, high, low, close, pc, shares, amount, suspended)


def parse_history(code: str, start: dt.date, end: dt.date, body: object) -> DailyBarsResult:
    if not isinstance(body, list):
        raise DailyHaltError("daily_bars_payload_invalid")
    seen: set[dt.date] = set()
    bars: list[DailyBar] = []
    gaps: list[BarGap] = []
    complete = True
    try:
        for row in body:
            if not isinstance(row, dict):
                raise ValueError
            day = _trade_date(row.get("t"))
            in_window = start <= day <= end
            try:
                if day in seen:
                    raise ValueError
                seen.add(day)
                parsed = _history_row(code, day, row)
            except (ValueError, ArithmeticError):
                if in_window:
                    raise
                # Keep ignoring off-window rows for writes. A malformed one
                # cannot support a conclusion that the target was absent.
                complete = False
                continue
            if not in_window:
                continue
            if isinstance(parsed, BarGap):
                gaps.append(parsed)
            else:
                bars.append(parsed)
    except (ValueError, ArithmeticError):
        raise DailyHaltError("daily_bars_payload_invalid") from None
    return DailyBarsResult(
        bars=tuple(bars), gaps=tuple(gaps), source_rows=len(body) if complete else None,
    )


_WIRE_NETWORK_TOKENS = frozenset({
    "uncertain_network_result",
    "transport_or_response_failed_no_retry",
    "incomplete_response",
})
_UNKNOWN_NETWORK_RESULT = "unknown_network_result"


def _wire_token(value: str) -> str:
    return value if value in _WIRE_NETWORK_TOKENS else _UNKNOWN_NETWORK_RESULT


class ResponseStopError(DailyHaltError):
    """Sanitized HTTP and business evidence, shared by the adapter and offline seam."""

    def __init__(self, status: int, signal: Signal, code: str | None,
                 network_result: str | None = None) -> None:
        self.signal = signal
        self.network_result = None if network_result is None else _wire_token(network_result)
        self.evidence = {"http_status": status or None, "business_code": code,
                         "classification": signal.value}
        if self.network_result is not None:
            self.evidence["network_result"] = self.network_result
        super().__init__(f"daily_bars_{signal.value}")

    @property
    def hard(self) -> bool:
        return self.signal in {Signal.UNKNOWN_RESPONSE, Signal.INVALID, Signal.NOT_ENTITLED,
                               Signal.CLIENT_ERROR, Signal.SERVER_ERROR}


class AutomaticPageDeferredError(HistoryWindowDeferredError):
    """The claimed automatic page lost its evidence before plan creation."""


class PageAlreadyReadyError(Exception):
    """Recovery's final check found the requested close before reserving HTTP."""


class _SendChecks(TypedDict, total=False):
    preflight: Callable[[], None]
    before_send: Callable[[], None]
    wire_deadline: dt.datetime


class _TransportObserver(TypedDict, total=False):
    automatic_daily: bool
    persist_network_backoff: bool
    on_transport: Callable[[str, dict[str, object]], None]


class MairuiDailyBarsSource:
    """沪深日 K 只在绑定本批用户、证书及租约后可拉取。"""

    name = "mairui"

    def __init__(self, *, secret_loader: Callable[[Engine, uuid.UUID], str] | None = None) -> None:
        self._secret_loader = secret_loader

    def __call__(self, code: str, start: dt.date, end: dt.date) -> tuple[int, None]:
        raise DailyHaltError("daily_bars_transport_unbound")

    def bind(
        self,
        *,
        engine: Engine,
        lease: egress.EgressLease,
        licence_id: uuid.UUID,
        user_id: uuid.UUID,
        clock: Clock,
        stop: Path,
        halt: Path,
        priority: Priority = Priority.P1,
        before_send: Callable[[], None] | None = None,
        preflight: Callable[[], None] | None = None,
        wire_deadline: dt.datetime | None = None,
        on_transport: Callable[[str, dict[str, object]], None] | None = None,
        persist_network_backoff: bool = False,
        automatic: bool = False,
    ) -> Transport:
        def send(code: str, start: dt.date, end: dt.date) -> tuple[int, DailyBarsResult | None]:
            if code.endswith(".BJ"):
                return 200, None
            path = history_path(code)
            attempt_id = uuid.uuid4()
            wire_seen = False

            def observe(phase: str, data: dict[str, object]) -> None:
                nonlocal wire_seen
                if phase in {"wire", "wire_reject"}:
                    wire_seen = True
                if on_transport is not None:
                    on_transport(phase, {
                        **data, "attempt_id": str(attempt_id), "code": code,
                        "start": start.isoformat(), "end": end.isoformat(),
                    })

            loader = self._secret_loader or daily_lists.credential
            secret = loader(engine, licence_id)
            try:
                result = egress.mairui_get(
                    lease=lease,
                    core=runtime.get_ingest_core(),
                    engine=engine,
                    licence_id=licence_id,
                    user_id=user_id,
                    path=path,
                    secret=secret,
                    priority=priority,
                    clock=clock,
                    stop=stop,
                    halt=halt,
                    query=history_query(start, end),
                    decimal=True,
                    **cast(_TransportObserver, {
                        **({"automatic_daily": True} if automatic else {}),
                        **({"on_transport": observe} if on_transport is not None else {}),
                        **({"persist_network_backoff": True} if persist_network_backoff else {}),
                    }),
                    **cast(_SendChecks, {
                        key: check for key, check in
                        (("preflight", preflight), ("before_send", before_send),
                         ("wire_deadline", wire_deadline))
                        if check is not None
                    }),
                )
            except BaseException as exc:
                if (
                    on_transport is not None
                    and not wire_seen
                    and not isinstance(exc, (WireNetworkError, ResponseStopError))
                ):
                    observe("pre_send", {"path": path, "reason": "rejected"})
                raise
            finally:
                secret = ""
            signal, code_value = (
                response_signal(result.status, result.body, automatic_daily=True)
                if automatic else response_signal(result.status, result.body)
            )
            if signal == Signal.OK:
                signal = result.signal
            if signal != Signal.OK or result.status != 200 or not isinstance(result.body, list):
                raise ResponseStopError(result.status, signal if signal != Signal.OK
                                        else Signal.UNKNOWN_RESPONSE, code_value)
            return 200, parse_history(code, start, end, result.body)

        return send


def daily_bars_batch_budget(value: object, batch_kind: str = "daily") -> DailyBarsBudget:
    """Reject caps outside this batch type's bound; defaults never borrow backfill quota."""
    if batch_kind not in {"daily", "backfill"}:
        return DailyBarsBudget(kind="unset")
    ceiling = DAILY_BARS_DAILY_BATCH_CEILING if batch_kind == "daily" else DAILY_BARS_BATCH_CEILING
    if type(value) is int and 0 < value <= ceiling:
        return DailyBarsBudget(kind="capped", cap=value)
    return DailyBarsBudget(kind="unset")


def _transport_disabled(code: str, start: dt.date, end: dt.date) -> tuple[int, DailyBar | None]:
    raise RuntimeError("daily bars HTTP transport is not enabled")


@dataclass(frozen=True)
class DailyBarsGrant:
    user_id: uuid.UUID
    licence_id: uuid.UUID
    receipt_id: uuid.UUID
    start: dt.datetime
    end: dt.datetime
    digest: str


def _receipt_permission_ok(path: Path) -> bool:
    """root 属主、0444 常规文件、目录不可写、拒绝符号链接目录。"""
    try:
        parent = path.parent.stat()
        if (
            path.parent.resolve() != path.parent.absolute()
            or parent.st_uid != 0
            or stat.S_IMODE(parent.st_mode) & 0o022
        ):
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        return bool(
            stat.S_ISREG(st.st_mode) and st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o444
        )
    finally:
        os.close(fd)


def _parse_daily_bars_grant(
    raw: bytes, *, now: dt.datetime, user_id: uuid.UUID
) -> DailyBarsGrant | None:
    """按 ``read_grant`` 解析 JSON，并用注入的 clock 与 user_id 绑定校验。不读证书。"""
    if len(raw) > 8192:
        return None
    try:
        obj = json.loads(raw)
        if (
            set(obj) != {"kind", "user_id", "licence_id", "receipt_id", "not_before", "expires_at"}
            or obj["kind"] != KIND
        ):
            return None
        start, end = (
            dt.datetime.fromisoformat(obj["not_before"]),
            dt.datetime.fromisoformat(obj["expires_at"]),
        )
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            return None
        if now.tzinfo is None or not (start <= now < end):
            return None
        uid = uuid.UUID(obj["user_id"])
        if uid != user_id:
            return None
        return DailyBarsGrant(
            uid,
            uuid.UUID(obj["licence_id"]),
            uuid.UUID(obj["receipt_id"]),
            start,
            end,
            hashlib.sha256(raw).hexdigest(),
        )
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def read_daily_bars_grant(
    path: Path = AUTHORIZATION,
    *,
    now: dt.datetime,
    user_id: uuid.UUID,
) -> DailyBarsGrant | None:
    """按 ``read_grant`` 的规则读日 K 回执：root / 0444 / 目录不可写 / JSON / 有效期 / user_id。

    不读证书。回执里的额外字段（含 limit）会使集合校验失败，不能放宽限额。
    """
    if not _receipt_permission_ok(path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        raw = os.read(fd, 8193)
        return _parse_daily_bars_grant(raw, now=now, user_id=user_id)
    finally:
        os.close(fd)


def _stamp(clock: Clock) -> dt.datetime:
    value = clock()
    if value.tzinfo is None:
        raise ValueError("clock must return a timezone-aware datetime")
    return value


def _history_first(value: object, code: str, days: tuple[dt.date, ...]) -> dt.date | None:
    if not isinstance(value, HistoryConfirmation) or value.no_earlier is not True:
        return None
    if (
        value.code != code
        or type(value.first) is not dt.date
        or not isinstance(value.window, tuple)
        or len(value.window) != 2
        or any(type(day) is not dt.date for day in value.window)
        or value.window != (days[0], days[-1])
        or value.first not in days
        or value.first <= days[0]
    ):
        return None
    return value.first


class HistoryCheckpoint(TypedDict):
    """Evidence from committed pages of the security currently being fetched."""

    code: str
    first: str | None
    earliest_seen: str | None
    seen_count: int
    missing: int
    final_rows: bool
    consistent: bool
    all_pages_ok: bool


def fetch_mairui_daily_bars(
    conn: Connection,
    *,
    trade_date: dt.date,
    user_id: uuid.UUID,
    transport: Transport | None = None,
    stop_path: Path | None = None,
    halt_path: Path | None = None,
    grant_reader: GrantReader | None = None,
    clock: Clock | None = None,
    window_trading_days: int | None = None,
    receipt_path: Path | None = None,
    batch_kind: str = "daily",
    run_recorder: Callable[..., None] | None = None,
    code_ready: Callable[[str], bool | None] | None = None,
    page_days: int | None = None,
    codes_filter: Sequence[str] | None = None,
    universe: str | None = None,
    capped_list: bool = False,
    auto_intent_id: uuid.UUID | None = None,
    auto_inputs: GapfillInputs | None = None,
    remaining: Sequence[list[str]] | None = None,
    save_plan: Callable[[list[list[str]]], list[list[str]]] | None = None,
    yield_after_page: bool = False,
    prior_calls: int = 0,
    history_checkpoint: HistoryCheckpoint | None = None,
    reference_audit: DailyReferenceAudit | None = None,
) -> int:
    """按预算与停止规则拉取一日（或窗口）日 K。不读证书，默认不出网。"""
    validate_backfill_universe(
        universe, batch_kind, codes_filter,
        capped_list=capped_list, window_trading_days=window_trading_days,
    )
    send = transport if transport is not None else _transport_disabled
    stop = stop_path if stop_path is not None else LISTS_STOP
    halt = halt_path if halt_path is not None else HALT
    now = clock if clock is not None else (lambda: dt.datetime.now(dt.UTC))
    receipt = receipt_path if receipt_path is not None else AUTHORIZATION

    def _default_grant_reader() -> DailyBarsGrant | None:
        return read_daily_bars_grant(receipt, now=_stamp(now), user_id=user_id)

    reader = grant_reader if grant_reader is not None else _default_grant_reader
    record_run = _record_run if run_recorder is None else run_recorder

    value = DAILY_BARS_BACKFILL_BATCH_LIMIT if batch_kind == "backfill" else DAILY_BARS_BATCH_LIMIT
    budget = daily_bars_batch_budget(value, batch_kind)
    if budget.kind == "unset":
        record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="skipped",
            stats=_empty_stats(
                user_id, window_trading_days, issues=["daily_bars_http_budget_unset"]
            ),
        )
        return 0

    grant = reader()
    if (
        not isinstance(grant, DailyBarsGrant)
        or grant.user_id != user_id
        or not isinstance(grant.licence_id, uuid.UUID)
        or not isinstance(grant.receipt_id, uuid.UUID)
        or grant.start.tzinfo is None
        or grant.end.tzinfo is None
        or not (grant.start <= _stamp(now) < grant.end)
    ):
        record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="skipped",
            stats=_empty_stats(user_id, window_trading_days, issues=["data_licence_unavailable"]),
        )
        return 0

    try:
        is_open = covered(conn, trade_date)
    except AppError as exc:
        if exc.details is not None and exc.details.get("issue") == "CALENDAR_NOT_COVERED":
            record_run(
                conn,
                trade_date,
                user_id,
                window_trading_days,
                status="skipped",
                stats=_empty_stats(user_id, window_trading_days, issues=["calendar_not_covered"]),
            )
            return 0
        raise
    if not is_open:
        record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="skipped",
            stats=_empty_stats(user_id, window_trading_days, issues=["calendar_not_covered"]),
        )
        return 0

    # The page size is verified offline by the caller; production has no default k.
    try:
        if window_trading_days not in (None, 1) and page_days is None:
            raise DailyBarsPlanError("daily_bars_history_page_size_unverified")
        days = (
            window_days(conn, trade_date, window_trading_days)
            if window_trading_days not in (None, 1)
            else (trade_date,)
        )
        pages = segments(days, page_days)
    except DailyBarsPlanError as exc:
        issue = str(exc)
        record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="failed",
            error=issue,
            stats=_empty_stats(user_id, window_trading_days, issues=[issue]),
        )
        return 0

    if auto_intent_id is not None:
        from app.db.tables.daily_bars import outbox
        from app.ingest.daily_bars_gapfill import DailyGap, booking_covered, proven_unsent
        from app.ingest.daily_bars_routine import ITEMS

        if auto_inputs is None or grant_reader is None:
            raise DailyBarsPlanError("daily_bars_gapfill_scope_changed")
        item = conn.execute(ITEMS.where(
            outbox.c.id == auto_intent_id, outbox.c.kind == KIND, outbox.c.status == "running",
            outbox.c.receipt_id == grant.receipt_id, outbox.c.receipt_digest == grant.digest,
        )).mappings().one_or_none()
        cell = DailyGap.from_intent(item) if item and item["stats"].get("auto_gapfill") else None
        if (item is None or cell is None or (cell.owner, cell.day, cell.licence) !=
                (user_id, trade_date, grant.licence_id) or batch_kind != "backfill"
                or window_trading_days != 1 or list(codes_filter or ()) != [cell.code]):
            raise DailyBarsPlanError("daily_bars_gapfill_scope_changed")
        stamp = _stamp(now)
        if (item["created_at"].astimezone(BEIJING).date() != stamp.astimezone(BEIJING).date()
                or not proven_unsent(conn, item)):
            raise DailyBarsPlanError("daily_bars_gapfill_scope_changed")
        if auto_inputs.held(halt, stamp) or not booking_covered(conn, cell, auto_inputs, stamp):
            raise AutomaticPageDeferredError("daily_bars_gapfill_unverified")
        needed = auto_inputs.needed(conn, cell, auto_intent_id, stamp)
        if needed is None:
            raise AutomaticPageDeferredError("daily_bars_gapfill_unverified")
        history_path(cell.code)
        codes = [cell.code] if needed else []
    elif universe == "multiday_history":
        codes = list(codes_filter or ())
    elif universe == "listed_sh_sz" or capped_list:
        codes = listed_sh_sz_history_codes(conn, trade_date)
    else:
        codes = daily_universe(conn, user_id, trade_date)
    if codes_filter is not None:
        selected = set(codes_filter)
        codes = [code for code in codes if code in selected]
    if (halt_path is None and batch_kind == "daily" and window_trading_days is None
            and universe is None and codes_filter is None
            and trade_date == _stamp(now).astimezone(BEIJING).date()):
        halt = ROUTINE_HALT
    allowed = None if remaining is None else set(map(tuple, remaining))
    page_keys = {(x.isoformat(), y.isoformat()) for x, y in pages}
    if allowed and any((a, b) not in page_keys for _, a, b in allowed):
        raise DailyBarsPlanError("daily_bars_page_plan_changed")
    ready: set[str] = set()
    withheld: set[str] = set()

    def skip_code(code: str) -> bool:
        state = code_ready(code) if code_ready else False
        if state is None:
            withheld.add(code)
        elif state:
            ready.add(code)
        return state is not False

    if not yield_after_page:
        for code in codes:
            skip_code(code)
    skipped = ready | withheld
    plan = [[code, a.isoformat(), b.isoformat()] for code in codes if code not in skipped
            for a, b in pages if allowed is None or (code, a.isoformat(), b.isoformat()) in allowed]
    auto_page = [codes[0], trade_date.isoformat(), trade_date.isoformat()] if (
        auto_intent_id is not None and plan
    ) else None
    saved = save_plan(plan) if save_plan else plan
    if auto_intent_id is not None and saved and (auto_page is None or saved != [auto_page]):
        raise DailyBarsPlanError("daily_bars_gapfill_scope_changed")
    planned: dict[str, list[tuple[dt.date, dt.date]]] = {}
    for code, first_day, last_day in saved:
        planned.setdefault(code, []).append((dt.date.fromisoformat(first_day),
                                             dt.date.fromisoformat(last_day)))
    if not planned:
        issues: list[str] = ["daily_bars_unverified_attempt"] if plan else []
        record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="partial" if issues else "ok",
            stats=_empty_stats(user_id, window_trading_days, codes=len(ready | withheld),
                               issues=issues),
        )
        return 0
    codes = list(planned)

    issues = []
    bars: list[DailyBar] = []
    last_received: dt.datetime | None = None
    calls = prior_calls
    yielded = False
    missing = 0
    history_evidence: dict[str, dict[str, object]] = {}
    details: list[dict[str, str]] = []
    next_checkpoint: HistoryCheckpoint | None = None

    if halt.is_file() or stop.is_file():
        issues.extend(["daily_bars_upstream_halted"] * len(codes))
        record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="skipped",
            stats=_empty_stats(user_id, window_trading_days, codes=len(codes), issues=issues),
        )
        return 0

    cap = budget.cap or 0
    plan_issue = None
    batch_halted = expired = False
    response_stop = None
    network_result: str | None = None
    window_deferred = False
    for index, code in enumerate(codes):
        if yield_after_page:
            if calls > prior_calls:
                yielded = True
                break
            # Read readiness only for the portion examined on this round.
            if skip_code(code):
                continue
        if cap - calls < len(planned[code]):
            issues.extend(["daily_bars_quota_deferred"] * (len(codes) - index))
            break
        previous = (
            history_checkpoint if history_checkpoint and history_checkpoint["code"] == code
            else None
        )
        code_missing = previous["missing"] if previous else 0
        detail_start = len(details)
        code_start = len(bars)
        first_text = previous["first"] if previous else None
        first = dt.date.fromisoformat(first_text) if first_text else None
        all_pages_ok = previous["all_pages_ok"] if previous else len(planned[code]) == len(pages)
        consistent = previous["consistent"] if previous else all_pages_ok
        for start, end in planned[code]:
            if yield_after_page and calls > prior_calls:
                yielded = True
                break
            if halt.exists() or stop.exists():
                batch_halted = True
                break
            expected_days = {day for day in days if start <= day <= end}
            try:
                http_status, payload = send(code, start, end)
                signal, business_code = (
                    response_signal(http_status, payload, automatic_daily=True)
                    if auto_intent_id is not None else response_signal(http_status, payload)
                )
                if signal != Signal.OK:
                    raise ResponseStopError(http_status, signal, business_code)
            except ResponseStopError as exc:
                response_stop = exc
                if exc.network_result is not None:
                    network_result = exc.network_result
                batch_halted = exc.hard or (auto_intent_id is not None and (
                    exc.evidence["http_status"] == 503 or exc.evidence["business_code"] == "503"
                ))
                last_received = _stamp(now)
                if exc.signal == Signal.IP_LIMITED:
                    details.extend(
                        {"code": bar.code, "trade_date": bar.trade_date.isoformat(),
                         "missing_reason": "daily_bars_ip_limited"}
                        for bar in bars[code_start:]
                    )
                    del bars[code_start:]
                    history_evidence.pop(code, None)
                if exc.signal == Signal.DATA_MISSING:
                    code_missing += len(expected_days)
                if exc.evidence["http_status"]:
                    reason = (Signal.DATA_MISSING.value if exc.signal == Signal.DATA_MISSING
                              else f"daily_bars_{exc.signal.value}")
                    details.extend(
                        {"code": code, "trade_date": day.isoformat(), "missing_reason": reason}
                        for day in sorted(expected_days)
                    )
                break
            except PageAlreadyReadyError:
                ready.add(code)
                break
            except DailyBarsPlanError as exc:
                if str(exc) in {
                    "daily_bars_recovery_scope_changed", "daily_bars_recovery_cap_exceeded",
                    RECOVERY_STOPPED, CALL_CAP_REACHED,
                }:
                    plan_issue = str(exc)
                    break
                if str(exc) != "daily_bars_batch_expired":
                    raise
                expired = True
                break
            except HistoryWindowDeferredError:
                window_deferred = True
                break
            except WireNetworkError as exc:
                # Keep the network class and its fixed uncertain-delivery token before
                # the generic DailyHaltError branch erases it.  This is still a hard
                # stop: no retry, no automatic resume, and no second send.
                response_stop = ResponseStopError(0, Signal.NETWORK, None, str(exc))
                network_result = response_stop.network_result
                batch_halted = True
                last_received = _stamp(now)
                break
            except (DailyHaltError, EgressDenied):
                batch_halted = True
                break
            last_received = _stamp(now)
            calls += 1
            if isinstance(payload, DailyBarsResult) and payload.halted is not None:
                batch_halted = True
                break
            received = (
                (payload,)
                if isinstance(payload, DailyBar)
                else tuple(payload.bars)
                if isinstance(payload, DailyBarsResult)
                else ()
            )
            page = (
                payload if isinstance(payload, DailyBarsResult) else DailyBarsResult(bars=received)
            )
            if http_status != 200:
                all_pages_ok = False
                page = DailyBarsResult()  # No complete successful history response.
            details.extend(target_results(page, [code], expected_days, last_received))
            if http_status == 200 and isinstance(payload, DailyBarsResult) and window_trading_days:
                candidate = _history_first(payload.history_confirmation, code, days)
                if payload.history_confirmation is not None and candidate is None:
                    consistent = False
                if candidate is not None:
                    consistent = consistent and (first is None or first == candidate)
                    first = candidate
            if http_status != 200 or not received:
                code_missing += len(expected_days)
                continue
            keys = [(bar.code, bar.trade_date, bar.adj_type) for bar in received]
            if len(set(keys)) != len(keys) or any(
                bar.code != code or bar.trade_date not in expected_days or bar.adj_type != "none"
                for bar in received
            ):
                raise ValueError("daily_bars_history_payload_outside_plan")
            bars.extend(received)
            code_missing += len(expected_days - {bar.trade_date for bar in received})
        seen = {bar.trade_date for bar in bars[code_start:]}
        # The page plan partitions the window, so distinct pages cannot return the same date.
        seen_count = len(seen) + (previous["seen_count"] if previous else 0)
        earliest_text = previous["earliest_seen"] if previous else None
        if earliest_text:
            seen.add(dt.date.fromisoformat(earliest_text))
        earliest = min(seen) if seen else None
        final_rows = False
        if last_received is not None:
            stamp = last_received
            final_rows = all(
                stamp >= dt.datetime.combine(bar.trade_date, FINAL_AFTER, BEIJING)
                and (
                    bar.is_suspended is True
                    or (
                        bar.is_suspended is False
                        and all(
                            value is not None
                            for value in (
                                bar.open,
                                bar.high,
                                bar.low,
                                bar.close,
                                bar.volume,
                                bar.amount,
                            )
                        )
                    )
                )
                for bar in bars[code_start:]
            )
        if previous:
            final_rows = final_rows and previous["final_rows"]
        if yielded:
            # Keep per-security coverage proof until its last page; partly read
            # pre-listing dates may only be classified after all pages arrive.
            next_checkpoint = {
                "code": code, "first": first.isoformat() if first else None,
                "earliest_seen": earliest.isoformat() if earliest else None,
                "seen_count": seen_count, "missing": code_missing,
                "final_rows": final_rows, "consistent": consistent, "all_pages_ok": all_pages_ok,
            }
            break
        if (
            universe != "multiday_history" and first is not None
            and final_rows
            and consistent
            and all_pages_ok
            and not expired
            and not response_stop
            and not batch_halted
            and not window_deferred
            and earliest == first
            and seen_count == sum(day >= first for day in days)
        ):
            del details[detail_start:]  # Confirmed pre-listing dates are outside the target.
            code_missing = 0
            history_evidence[code] = {
                "status": "ok",
                "code": code,
                "window": [day.isoformat() for day in days],
                "first": first.isoformat(),
                "no_earlier": True,
                "user_id": str(user_id),
                "source_licence_id": str(grant.licence_id),
            }
        # An unsent segmented round leaves provisional missing days in the checkpoint.
        if code_missing and not (yield_after_page and window_deferred):
            missing += code_missing
            issues.append(f"daily_bars_missing:{code}")
        if plan_issue:
            issues.append(plan_issue)
            break
        if window_deferred:
            issues.extend(["daily_bars_quota_deferred"] * (len(codes) - index))
            break
        if expired:
            issues.append("daily_bars_batch_expired")
            break
        if response_stop and not batch_halted:
            issues.append(str(response_stop))
            break
        if batch_halted:
            persist_halt(halt, HALT_HARD)
            issues.extend(["daily_bars_upstream_halted"] * (len(codes) - index))
            break

    fetched_at = last_received if last_received is not None else _stamp(now)
    written = 0
    if bars:
        received_bars = DailyBarsResult(bars=tuple(bars))
        if reference_audit is None:
            upsert = upsert_daily_bars(conn, received_bars, source=MairuiDailyBarsSource.name,
                                       licence_id=grant.licence_id, fetched_at=fetched_at)
        else:
            upsert = reference_audit.store(conn, received_bars, grant.licence_id, fetched_at)
        written = upsert.inserted + upsert.replaced
        if upsert.unchanged:
            issues.append("daily_bars_existing_key")
        issues.extend(upsert.issues)
        if upsert.blocked_bj_unconfirmed:
            history_evidence = {
                code: evidence for code, evidence in history_evidence.items()
                if not code.endswith(".BJ")
            }

    run_status = (
        "partial"
        if issues
        else ("ok" if last_received is not None or bars or ready else "skipped")
    )
    stats = _empty_stats(
        user_id,
        window_trading_days,
        codes=len(set(codes) | ready),
        inserted=upsert.inserted if bars else 0,
        unchanged=upsert.unchanged if bars else 0,
        conflicts=upsert.conflicts if bars else 0,
        missing=missing,
        issues=issues,
    )
    record_target_results(stats, details, upsert.issues if bars else ())
    if bars and upsert.replaced:
        stats["replaced"] = upsert.replaced
    if universe == "multiday_history":
        observed = {b.trade_date for b in bars}
        stats["missing_dates"] = [str(d) for d in days if d not in observed]
    if yielded:
        stats["segment_yielded"] = True
    if next_checkpoint is not None:
        if bars and upsert.blocked_bj_unconfirmed:
            next_checkpoint["all_pages_ok"] = False
        stats["history_checkpoint"] = next_checkpoint
    if written and last_received is not None:
        stats["fetched_at"] = fetched_at.isoformat()
    if response_stop:
        assert last_received is not None  # noqa: S101 - recorded with response_stop.
        stats["response"] = {**response_stop.evidence, "recognized_at": last_received.isoformat()}
        if network_result is not None:
            stats["network_result"] = network_result
        run_status = "failed"
    if history_evidence and not batch_halted:
        stats["history_evidence"] = history_evidence
    record_run(
        conn,
        trade_date,
        user_id,
        window_trading_days,
        status="failed" if expired or plan_issue else run_status,
        error="daily_bars_batch_expired"
        if expired
        else str(response_stop)
        if response_stop
        else plan_issue,
        stats=stats,
    )
    return written
