"""交易时段内按用户证书采集并写入 ``market.quotes_snapshot``。

``REALTIME_QUOTES_SOURCE=off`` 是默认值，关闭时不会创建数据库或麦蕊连接。
生产请求必须经过既有 ``single_egress`` / ``mairui_get``，测试可通过登记的窄缝
注入无网络 ``transport``。一轮先完成所有响应校验，再在一个事务中写入同一 ``batch_id``。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from inspect import Parameter, signature
from pathlib import Path
from typing import Final
from urllib.parse import quote
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, literal, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.aggregates.calendar import market_clock
from app.aggregates.models import MarketClock
from app.aggregates.service import select_account
from app.api.v1.portfolio import _account
from app.common.errors import AppError
from app.config import Settings
from app.db.tables.market import quotes_snapshot, securities
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest.daily_lists import HALT as DAILY_HALT
from app.ingest.daily_lists import STOP as STOP
from app.ingest.daily_lists import credential, response_signal
from app.ingest.egress import EgressDenied, answered_status, mairui_get, single_egress
from app.ingest.mode import verification_is_offline
from app.ingest.runtime import get_ingest_core
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.realtime_publish import publish_committed_batch

log = logging.getLogger("app.marketdata.realtime_collect")

# 麦蕊既有 egress halt 路径；不为实时任务另造 halt 文件。
HALT = DAILY_HALT
SOURCE = "mairui"
# Endpoint documented in docs/plan.md §2.1 and §0A.6.
PATH = "/hsrl/ssjy_more/"
# docs/plan.md §0A.6 / §2.1: the multi-stock endpoint accepts at most 20 codes.
MAX_CODES_PER_REQUEST = 20
OPEN_SESSIONS = frozenset({"morning", "afternoon"})
_TIMESTAMP_TEXT = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_LOCAL_TIMESTAMP_TEXT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
_CODE_GAP_REASONS = ("dm_missing", "dm_format", "unmatched", "duplicate", "coverage")

# 出处：T003 §1 与 T-B195 U8 Q2 实测映射登记，实测键优先于兼容键。
# t 无时区时按 Asia/Shanghai 解释为约定，尚未验证。
# volume、停牌、涨跌停暂不映射，保持 null。
REALTIME_FIELD_MAP: Final[Mapping[str, tuple[str, ...]]] = {
    "code": ("dm",),
    "ts": ("t", "ts"),
    "price": ("p", "price"),
    "pct_change": ("pc", "pct_change"),
    "volume": (),
    "amount": ("cje", "amount"),
    "is_suspended": (),
    "limit_up": (),
    "limit_down": (),
}

Transport = Callable[[str, str], tuple[int, object]]
SecretLoader = Callable[[Engine, uuid.UUID], str]


class RealtimeCollectionStoppedError(RuntimeError):
    """本轮因 STOP、上游错误或响应校验失败而停止，调用方不得重试。"""


def _now(value: dt.datetime | None) -> dt.datetime:
    stamp = value if value is not None else dt.datetime.now(dt.UTC)
    if stamp.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return stamp


def _chunks(values: Sequence[str], size: int) -> Iterable[tuple[str, ...]]:
    for start in range(0, len(values), size):
        yield tuple(values[start : start + size])


def _response_rows(body: object) -> list[Mapping[str, object]]:
    value = body
    if isinstance(value, Mapping) and "data" in value:
        value = value["data"]
    if not isinstance(value, list):
        raise RealtimeCollectionStoppedError("realtime_json_invalid")
    rows: list[Mapping[str, object]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise RealtimeCollectionStoppedError("realtime_json_invalid")
        rows.append(item)
    return rows


def _mapped_value(row: Mapping[str, object], field: str) -> object | None:
    for key in REALTIME_FIELD_MAP[field]:
        if (value := row.get(key)) is not None:
            return value
    return None


def _quote_timestamp(value: object) -> dt.datetime:
    if value is None:
        raise RealtimeCollectionStoppedError("realtime_timestamp_missing")
    if isinstance(value, dt.datetime):
        stamp = value
    elif isinstance(value, str):
        text = value.strip()
        if not _TIMESTAMP_TEXT.fullmatch(text):
            raise RealtimeCollectionStoppedError("realtime_timestamp_invalid")
        try:
            stamp = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise RealtimeCollectionStoppedError("realtime_timestamp_invalid") from exc
    else:
        raise RealtimeCollectionStoppedError("realtime_timestamp_invalid")
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise RealtimeCollectionStoppedError("realtime_timestamp_invalid")
    return stamp.astimezone(dt.UTC)


def _mapped_quote_timestamp(row: Mapping[str, object]) -> dt.datetime:
    value = _mapped_value(row, "ts")
    if (
        row.get("t") is not None
        and isinstance(value, str)
        and _LOCAL_TIMESTAMP_TEXT.fullmatch(value)
    ):
        try:
            stamp = dt.datetime.fromisoformat(value)
        except ValueError as exc:
            raise RealtimeCollectionStoppedError("realtime_timestamp_invalid") from exc
        value = stamp.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    return _quote_timestamp(value)


def _parse_response_code(value: object) -> tuple[str, str | None] | None:
    if not isinstance(value, str):
        return None
    code = value.strip()
    if re.fullmatch(r"\d{6}", code):
        return code, None
    if suffix := re.fullmatch(r"(\d{6})\.(?ai:(SH|SZ|BJ))", code):
        return suffix[1], suffix[2].upper()
    if prefix := re.fullmatch(r"(?ai:(SH|SZ|BJ))(\d{6})", code):
        return prefix[2], prefix[1].upper()
    return None


def _match_response_code(
    parsed: tuple[str, str | None] | None, requested_by_digits: Mapping[str, list[str]]
) -> str | None:
    if parsed is None:
        return None
    digits, exchange = parsed
    candidates = requested_by_digits.get(digits, [])
    if len(candidates) != 1:
        return None
    code = candidates[0]
    return code if exchange is None or code.partition(".")[2] == exchange else None


def _match_response_rows(
    requested: Sequence[str], rows: Iterable[Mapping[str, object]]
) -> tuple[dict[str, Mapping[str, object]], dict[str, int]]:
    requested_by_digits: dict[str, list[str]] = {}
    for code in requested:
        requested_by_digits.setdefault(code.split(".", 1)[0], []).append(code)
    reasons = dict.fromkeys(_CODE_GAP_REASONS, 0)
    forms = {"form_digits": 0, "form_suffix": 0, "form_prefix": 0, "form_other": 0}
    matched: dict[str, Mapping[str, object]] = {}
    seen: set[str] = set()
    for row in rows:
        dm_value = _mapped_value(row, "code")
        parsed_dm = _parse_response_code(dm_value)
        if parsed_dm is None:
            reasons["dm_missing" if dm_value is None else "dm_format"] += 1
            forms["form_other"] += 1
            continue
        if parsed_dm[1] is None:
            forms["form_digits"] += 1
        elif "." in str(dm_value):
            forms["form_suffix"] += 1
        else:
            forms["form_prefix"] += 1

        dm_code = _match_response_code(parsed_dm, requested_by_digits)
        code_value = row.get("code")
        if dm_code is None or (
            code_value is not None
            and _match_response_code(_parse_response_code(code_value), requested_by_digits)
            != dm_code
        ):
            reasons["unmatched"] += 1
            continue
        if dm_code in seen:
            # duplicate 计每个代码首条之后的多余记录，所有重复记录均不入库。
            reasons["duplicate"] += 1
            matched.pop(dm_code, None)
            continue
        seen.add(dm_code)
        matched[dm_code] = row

    reasons["coverage"] = len(set(requested) - matched.keys())
    counts = {
        "requested": len(requested),
        "rows": sum(forms.values()),
        "matched": len(matched),
        **reasons,
        **forms,
    }
    return matched, counts


def _assemble_rows(matched: Mapping[str, Mapping[str, object]]) -> list[dict[str, object]]:
    # 只对通过代码校验的记录处理时间戳和行情字段。
    output: list[dict[str, object]] = []
    for code, row in matched.items():
        payload = dict(row)
        quote_ts = _mapped_quote_timestamp(row)
        output.append(
            {
                "code": code,
                "ts": quote_ts,
                "price": _mapped_value(row, "price"),
                "pct_change": _mapped_value(row, "pct_change"),
                "payload": payload,
                "source": SOURCE,
                "volume": _mapped_value(row, "volume"),
                "amount": _mapped_value(row, "amount"),
                # T-B195 未验证（U8）：响应字段不足以确认这些状态。
                "is_suspended": None,
                "limit_up": None,
                "limit_down": None,
            }
        )
    return output


def _match_rows(
    requested: Sequence[str], rows: Iterable[Mapping[str, object]]
) -> tuple[list[dict[str, object]], dict[str, int]]:
    matched, counts = _match_response_rows(requested, rows)
    return _assemble_rows(matched), counts


def _log_code_counts(counts: Mapping[str, int], *, batch_id: str | None = None) -> None:
    heading = "实时行情代码部分覆盖" if counts["matched"] else "实时行情代码校验失败"
    details = " ".join(f"{key}={count}" for key, count in counts.items())
    if batch_id is not None:
        details = f"batch_id={batch_id} {details}"
    log.warning("%s %s", heading, details)


def _normalise_rows(
    requested: Sequence[str], rows: Iterable[Mapping[str, object]], fetched_at: dt.datetime
) -> list[dict[str, object]]:
    matched, counts = _match_response_rows(requested, rows)
    if not matched or any(counts[reason] for reason in _CODE_GAP_REASONS):
        _log_code_counts(counts)
    if not matched:
        raise RealtimeCollectionStoppedError("realtime_code_invalid")
    return _assemble_rows(matched)


def _validate_response(
    status: int, body: object, *, halt: Path | None = None
) -> list[Mapping[str, object]]:
    signal, _ = response_signal(status, body)
    if signal in {Signal.UNKNOWN_RESPONSE, Signal.INVALID} and halt is not None:
        _persist_halt(halt, signal.value)
    if status != 200:
        if status in (103, 429):
            log.error("实时行情上游触发限流，停止本轮")
        raise RealtimeCollectionStoppedError(f"realtime_http_{status}")
    if signal != Signal.OK:
        raise RealtimeCollectionStoppedError("realtime_upstream_error")
    return _response_rows(body)


def _reject_credential_echo(secret: str, body: object) -> None:
    encoded = json.dumps(body, ensure_ascii=False, default=str)
    if secret in encoded or quote(secret, safe="") in encoded:
        raise RealtimeCollectionStoppedError("credential_echo_rejected")


def _fingerprint(row: Mapping[str, object]) -> str:
    content = {
        key: row.get(key)
        for key in (
            "price",
            "pct_change",
            "payload",
            "volume",
            "amount",
            "is_suspended",
            "limit_up",
            "limit_down",
        )
    }
    return hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _persist_halt(halt: Path, reason: str) -> None:
    try:
        halt.parent.mkdir(parents=True, exist_ok=True)
        halt.touch(exist_ok=True)
    except OSError:
        log.exception("实时行情无法写入 HALT（%s）", reason)


def _revision_key(row: Mapping[str, object]) -> str:
    return "|".join(
        (
            str(row["code"]),
            str(row["ts"]),
            str(row["source"]),
            str(row["source_licence_id"]),
        )
    )


def _lock_revision_keys(conn: Connection, rows: Sequence[Mapping[str, object]]) -> None:
    """Serialize revision allocation for each ownership key in this transaction."""
    keys = sorted({_revision_key(row) for row in rows})
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(k, 0)) "
             "FROM unnest(CAST(:keys AS text[])) WITH ORDINALITY AS keys(k, n) ORDER BY n"),
        {"keys": keys},
    )


def _write_rows(conn: Connection, rows: Sequence[dict[str, object]], batch_id: uuid.UUID) -> int:
    if not rows:
        return 0
    _lock_revision_keys(conn, rows)
    fingerprints = [_fingerprint(row) for row in rows]
    source_licences = {row["source_licence_id"] for row in rows}
    codes = {row["code"] for row in rows}
    timestamps = {row["ts"] for row in rows}
    existing = conn.execute(
        select(
            quotes_snapshot.c.code,
            quotes_snapshot.c.ts,
            quotes_snapshot.c.source_licence_id,
            quotes_snapshot.c.revision,
            quotes_snapshot.c.content_fingerprint,
        ).where(
            quotes_snapshot.c.source == SOURCE,
            quotes_snapshot.c.source_licence_id.in_(source_licences),
            quotes_snapshot.c.code.in_(codes),
            quotes_snapshot.c.ts.in_(timestamps),
        )
    ).mappings()
    revisions: dict[tuple[object, object, object], list[tuple[int, object | None]]] = {}
    for item in existing:
        key = (item["code"], item["ts"], item["source_licence_id"])
        revisions.setdefault(key, []).append(
            (int(item["revision"]), item["content_fingerprint"])
        )
    values: list[dict[str, object]] = []
    for row, fingerprint in zip(rows, fingerprints, strict=True):
        key = (row["code"], row["ts"], row["source_licence_id"])
        known = revisions.setdefault(key, [])
        same = next((revision for revision, fp in known if fp == fingerprint), None)
        if same is None:
            revision = max((item[0] for item in known), default=-1) + 1
            known.append((revision, fingerprint))
        else:
            revision = same
        values.append(
            {
                **row,
                "batch_id": batch_id,
                "revision": revision,
                "content_fingerprint": fingerprint,
            }
        )
    stmt = pg_insert(quotes_snapshot).values(values)
    stmt = stmt.on_conflict_do_nothing(
        index_elements=[
            quotes_snapshot.c.code,
            quotes_snapshot.c.ts,
            quotes_snapshot.c.source,
            quotes_snapshot.c.source_licence_id,
            quotes_snapshot.c.revision,
        ],
        # PostgreSQL must see the partial index's fixed source even in a generic plan.
        index_where=quotes_snapshot.c.source_licence_id.is_not(None)
        & (quotes_snapshot.c.source == literal(SOURCE, literal_execute=True)),
    )
    # psycopg 在 INSERT 结果关闭后可能不再提供 rowcount。
    result = conn.execute(stmt.execution_options(preserve_rowcount=True))
    return max(int(result.rowcount or 0), 0)


def _owned_codes(conn: Connection, owner: uuid.UUID, trade_date: dt.date) -> list[str]:
    raw: set[str] = set()
    account_id = select_account(conn, owner, None)
    if account_id is not None:
        raw.update(_account(conn, account_id, trade_date).positions)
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
                securities.c.type.in_({"stock", "etf"}),
                securities.c.listing_status == "listed",
            )
        )
        .scalars()
        .all()
    )
    return sorted(listed)


def _approved_owners(conn: Connection) -> list[uuid.UUID]:
    return list(
        conn.execute(
            select(users.c.id).where(users.c.status == "approved", users.c.deleted_at.is_(None))
        )
        .scalars()
        .all()
    )


def _open_clock(conn: Connection, settings: Settings, now: dt.datetime) -> MarketClock | None:
    try:
        return market_clock(conn, now, settings.business.market_rules)
    except AppError as exc:
        log.info("实时行情跳过：交易日历不可用（%s）", exc.code.value)
        return None


def realtime_quotes_seam[T](
    operation: Callable[..., T],
    *args: object,
    sender: Transport | None,
    **options: object,
) -> T:
    if sender is None:
        return operation(*args, **options)
    if (before_send := options.get("before_send")) is not None:
        params = signature(operation).parameters
        if not any(
            p.kind == Parameter.VAR_KEYWORD
            or (p.name == "before_send"
                and p.kind in {Parameter.KEYWORD_ONLY, Parameter.POSITIONAL_OR_KEYWORD})
            for p in params.values()
        ):
            assert callable(before_send)  # noqa: S101 - supplied by collection.
            before_send()
            del options["before_send"]
    return operation(*args, transport=sender, **options)


def _transport_with_query(upstream: Transport) -> Callable[..., tuple[int, object]]:
    # Injected realtime transports take two arguments and return decoded bodies.
    def send(
        path: str, secret: str, query: str = "", decimal: bool = False
    ) -> tuple[int, object]:
        del decimal
        return upstream(path.removesuffix("/") + query if query else path, secret)

    return send


def _fetch_with_egress(
    engine: Engine,
    settings: Settings,
    *,
    owner: uuid.UUID,
    licence_id: uuid.UUID,
    now: dt.datetime,
    path: str,
    upstream: Transport | None,
    secret_loader: SecretLoader,
    stop: Path,
    halt: Path,
    query: str = "",
    before_send: Callable[[], None] | None = None,
    on_pre_send_refusal: Callable[[], None] | None = None,
) -> tuple[int, object]:
    if stop.is_file():
        _persist_halt(halt, "STOP")
        raise RealtimeCollectionStoppedError("STOP_or_halt_present")
    if halt.is_file():
        raise RealtimeCollectionStoppedError("STOP_or_halt_present")
    sender = _transport_with_query(upstream) if upstream is not None else None
    if sender is not None and verification_is_offline():
        # Replay transport is an explicit offline seam. It never loads a
        # credential or enters the live egress path.
        return sender(path, "", query)
    core = get_ingest_core()
    if core is None:
        raise RealtimeCollectionStoppedError("ingest_core_unavailable")
    try:
        with single_egress(engine) as lease:
            if lease is None:
                raise RealtimeCollectionStoppedError("egress_lease_unavailable")
            secret = secret_loader(engine, licence_id)
            result = realtime_quotes_seam(
                mairui_get,
                lease=lease,
                core=core,
                engine=engine,
                licence_id=licence_id,
                user_id=owner,
                path=path,
                query=query,
                secret=secret,
                priority=Priority.P0,
                clock=lambda: _now(None),
                stop=stop,
                halt=halt,
                sender=sender,
                **({"before_send": before_send} if before_send is not None else {}),
                **(
                    {"on_pre_send_refusal": on_pre_send_refusal}
                    if on_pre_send_refusal is not None else {}
                ),
            )
    except EgressDenied as exc:
        raise RealtimeCollectionStoppedError(f"egress_{exc.code}") from None
    if result.status == 200:
        # The answer is in. A rejection raised from here on carries its status, so the request
        # row reads "answered" and the day stops (plan QUOTES-FAIL-RULE-1210, 4.2).
        try:
            _reject_credential_echo(secret, result.body)
        except Exception as exc:
            answered_status(exc, result.status)
            if str(exc) == "credential_echo_rejected":
                # A fixed token only: never the answer, never the credential.
                log.error("realtime_credential_echo_rejected http_status=%s", result.status)
            raise
    return result.status, result.body


def collect_realtime_quotes(
    conn: Connection,
    settings: Settings,
    *,
    owner: uuid.UUID,
    now: dt.datetime | None = None,
    clock: Callable[[], dt.datetime] | None = None,
    upstream: Transport | None = None,
    transport: Transport | None = None,
    secret_loader: SecretLoader = credential,
    engine: Engine | None = None,
    stop: Path = STOP,
    halt: Path | None = None,
) -> int:
    """采集一个用户持仓与自选的一轮行情，所有响应通过后才写库。"""
    halt_path = HALT if halt is None else halt
    hook = transport if transport is not None else upstream
    if verification_is_offline() and hook is None:
        log.info("实时行情跳过：当前为 replay/离线模式")
        return 0
    if settings.realtime_quotes_source != "mairui":
        return 0
    read_clock = clock or (lambda: _now(now))
    stamp = _now(read_clock())
    initial_clock = _open_clock(conn, settings, stamp)
    if initial_clock is None:
        return 0
    if initial_clock.session.value not in OPEN_SESSIONS:
        log.info("实时行情跳过：交易时段为 %s", initial_clock.session.value)
        return 0
    licence_id = active_licence_id(conn, owner, stamp)
    if licence_id is None:
        log.info("实时行情跳过：用户没有 active 证书")
        return 0
    codes = _owned_codes(conn, owner, initial_clock.trade_date)
    if not codes:
        return 0
    if engine is None:
        raise ValueError("engine is required for a live realtime collection")
    fetched_rows: list[dict[str, object]] = []
    counts: Counter[str] = Counter()
    for group in _chunks(codes, MAX_CODES_PER_REQUEST):
        request_stamp = _now(read_clock())
        request_clock = _open_clock(conn, settings, request_stamp)
        if request_clock is None or request_clock.session.value not in OPEN_SESSIONS:
            raise RealtimeCollectionStoppedError("realtime_session_closed")
        request_licence = active_licence_id(conn, owner, request_stamp)
        if request_licence is None:
            raise RealtimeCollectionStoppedError("realtime_licence_unavailable")
        query = "?stock_codes=" + quote(",".join(code.split(".", 1)[0] for code in group), safe=",")

        def check_session(licence: uuid.UUID = request_licence) -> None:
            stamp = _now(read_clock())
            current = _open_clock(conn, settings, stamp)
            if current is None or current.session.value not in OPEN_SESSIONS:
                raise RealtimeCollectionStoppedError("realtime_session_closed")
            if active_licence_id(conn, owner, stamp) != licence:
                raise RealtimeCollectionStoppedError("realtime_licence_unavailable")

        status, body = _fetch_with_egress(
            engine,
            settings,
            owner=owner,
            licence_id=request_licence,
            now=request_stamp, before_send=check_session,
            path=PATH,
            query=query,
            upstream=hook,
            secret_loader=secret_loader,
            stop=stop,
            halt=halt_path,
        )
        rows, group_counts = _match_rows(group, _validate_response(status, body, halt=halt_path))
        counts.update(group_counts)
        fetched_rows.extend(
            {
                **row,
                "source_licence_id": request_licence,
                "fetched_at": request_stamp,
            }
            for row in rows
        )
    if not fetched_rows:
        _log_code_counts(counts, batch_id="-")
        raise RealtimeCollectionStoppedError("realtime_code_invalid")
    if stop.is_file() or halt_path.is_file():
        raise RealtimeCollectionStoppedError("STOP_or_halt_present")
    batch_id = uuid.uuid4()
    if any(counts[reason] for reason in _CODE_GAP_REASONS):
        _log_code_counts(counts, batch_id=str(batch_id))
    with engine.begin() as write_conn:
        written = _write_rows(write_conn, fetched_rows, batch_id)
    if written > 0 and hook is None:
        publish_committed_batch(
            engine, settings, owner=owner, batch_id=batch_id, codes=tuple(codes), clock=read_clock
        )
    return written


def realtime_quotes_task(
    settings: Settings,
    *,
    now: dt.datetime | None = None,
    clock: Callable[[], dt.datetime] | None = None,
    owner: uuid.UUID | str | None = None,
    upstream: Transport | None = None,
    transport: Transport | None = None,
    secret_loader: SecretLoader = credential,
    engine: Engine | None = None,
) -> int:
    """运维入口：``market.realtime_quotes_fetch``，依赖 DB、日历、market_rules 与 active 证书。"""
    hook = transport if transport is not None else upstream
    if verification_is_offline() and hook is None:
        log.info("实时行情跳过：当前为 replay/离线模式")
        return 0
    if settings.realtime_quotes_source != "mairui":
        return 0
    if engine is None:
        raise RealtimeCollectionStoppedError("engine_unavailable")

    selected_owner: uuid.UUID | None
    if isinstance(owner, uuid.UUID):
        selected_owner = owner
    elif isinstance(owner, str):
        try:
            selected_owner = uuid.UUID(owner)
        except (ValueError, TypeError) as exc:
            raise ValueError("owner must be a UUID string") from exc
    else:
        selected_owner = None
    read_clock = clock or (lambda: _now(now))
    if selected_owner is not None:
        owners = [selected_owner]
    else:
        with engine.connect() as owner_conn:
            owners = _approved_owners(owner_conn)

    total = 0
    for current_owner in owners:
        with engine.connect() as owner_conn:
            total += collect_realtime_quotes(
                owner_conn,
                settings,
                owner=current_owner,
                clock=read_clock,
                upstream=hook,
                secret_loader=secret_loader,
                engine=engine,
                stop=STOP,
                halt=HALT,
            )
    # Complete the high-frequency personal rounds first. Explicit owner requests
    # remain scoped to those securities. Automatic bulk requires licensed evidence.
    if selected_owner is None and getattr(settings, "business", None) is not None:
        from app.marketdata.realtime_close import request_market

        for current_owner in owners:
            result = request_market(
                settings, engine, current_owner, clock=read_clock, upstream=hook,
                secret_loader=secret_loader,
            )
            total += result["written"]
    return total
