"""T-B90 serial daily adapter; invoked only after a server-side approval receipt.

No network/secret access on import. Real I/O is isolated to egress.mairui_get
(and its transport) and the existing HPKE vault. Tests substitute only the upstream
and credential boundary,
never persisted batches/history or their results. No retries or redirects.
"""

from __future__ import annotations

import datetime as dt
import inspect
import json
import os
import re
import stat
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import Connection, Engine, insert, select, update

from app.db.tables.licences import user_data_licences
from app.db.tables.market import master_runs, securities
from app.db.tables.vendor import master_vendor_batches as batches
from app.db.tables.vendor import master_vendor_list_rows as rows
from app.ingest.upstream import Signal, classify, scalar_business_code
from app.ingest.vault import LicenceVault, SealedLicence
from app.master.daily_delivery import (
    APPLY,
    DAILY_HTTP_LIMIT,
    KIND,
    LATEST_START,
    LISTS,
    READ_DEADLINE,
    STREAM,
    Grant,
    eligible,
    live_budget_issue,
    read_grant,
)
from app.master.sync import BEIJING

PATHS = dict(zip(LISTS, ("/hslt/list/", "/bj/list/all/", "/kc/list/all/"), strict=True))
TEMP = Path("/run/aia/tmp/mairui-daily.tmp")
STOP = Path(__file__).resolve().parents[2] / "probes/results/STOP"
HALT = Path("/run/aia/state/halt/mairui-daily.HALTED")
GROUP = "mairui-daily-v1"


class DailyHaltError(RuntimeError):
    """Fixed diagnostic only; never chain an upstream exception or URL."""


class DailyDeadlineError(DailyHaltError):
    """The dispatch window closed before a request could be sent."""


def limited(status: int, body: object) -> bool:
    if status in (103, 429):
        return True
    pending: list[Iterator[tuple[object, object]]] = [iter(((None, body),))]
    while pending:
        item = next(pending[-1], None)
        if item is None:
            pending.pop()
            continue
        key, value = item
        if isinstance(value, dict):
            pending.append(iter(value.items()))
        elif isinstance(value, list):
            pending.append((None, element) for element in value)
        else:
            field = str(key).lower()
            if field in {"code", "error_code", "status"} and (
                str(value) in {"103", "429"}
                or (isinstance(value, (int, float)) and value in (103, 429))
            ):
                return True
            if (key is None or field in {"error", "msg", "message"}) and isinstance(
                value, str
            ) and re.search(r"(?<!\d)(103|429)(?!\d)", value):
                return True
    return False


def credential(engine: Engine, lid: uuid.UUID) -> str:
    with engine.connect() as conn:
        row = conn.execute(
            select(
                user_data_licences.c.id,
                user_data_licences.c.user_id,
                user_data_licences.c.seal_key_version,
                user_data_licences.c.ciphertext,
            ).where(user_data_licences.c.id == lid)
        ).one()
    return LicenceVault.from_secrets().open(
        SealedLicence(row.id, row.user_id, row.ciphertext, row.seal_key_version)
    )


def temporary(path: Path, value: str) -> tuple[int, int]:
    """Create an exclusive 0600 regular file for credential material.

    O_EXCL + O_NOFOLLOW refuse clobbering a live peer or following a symlink.
    T-A85 B-2: a leftover *regular* file after SIGKILL is unlinked without reading
    or logging its contents, then recreated — so residue cannot permanently halt
    collection. Non-regular leftovers are refused. Halt flags are never cleared here.
    """
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info is not None:
        if not stat.S_ISREG(info.st_mode):
            raise DailyHaltError("temp_path_not_regular")
        with suppress(FileNotFoundError):
            path.unlink()  # discard residue; never read/print contents
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    identity = os.fstat(fd)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(value.encode())
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        remove_owned(path, (identity.st_dev, identity.st_ino))
        raise
    return identity.st_dev, identity.st_ino


def remove_owned(path: Path, identity: tuple[int, int]) -> None:
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == identity:
            path.unlink()
    except FileNotFoundError:
        pass


def normalize(body: object, known: dict[str, list[str]]) -> list[tuple[str, str]]:
    if not isinstance(body, list) or not body:
        raise DailyHaltError("empty_or_invalid_list")
    found: dict[str, str] = {}
    for item in body:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("dm"), str)
            or not isinstance(item.get("mc"), str)
            or not item["mc"].strip()
        ):
            raise DailyHaltError("list_schema_invalid")
        code, name = item["dm"], item["mc"].strip()
        if re.fullmatch(r"\d{6}", code):
            matches = known.get(code, [])
            if len(matches) != 1:
                continue  # Never infer exchange or create a security.
            code = matches[0]
        elif code not in {x for group in known.values() for x in group}:
            continue
        if code in found and found[code] != name:
            raise DailyHaltError("duplicate_name_conflict")
        found[code] = name
    return sorted(found.items())


def _expire_batch(conn: Connection, bid: uuid.UUID) -> None:
    conn.execute(
        update(batches)
        .where(batches.c.id == bid, batches.c.status == "requested")
        .values(status="expired", error_code="deadline_exceeded")
    )


def process(
    engine: Engine,
    bid: uuid.UUID,
    grant: Grant | None,
    *,
    clock: Callable[[], dt.datetime],
    upstream: Callable[[str, str], tuple[int, object]] | None = None,
    secret_loader: Callable[[Engine, uuid.UUID], str] = credential,
    temp: Path = TEMP,
    stop: Path = STOP,
    halt: Path = HALT,
    pause: Callable[[float], None] = time.sleep,
) -> str:
    if live_budget_issue():
        return "budget_contract_unresolved"
    identity = None
    secret = None
    # T-A87: STOP/HALT before taking single-egress (outermost lock).
    if stop.exists() or halt.exists():
        with engine.begin() as conn:
            b = conn.execute(select(batches).where(batches.c.id == bid).with_for_update()).first()
            if b is not None and b.status == "requested":
                conn.execute(
                    update(batches)
                    .where(batches.c.id == bid)
                    .values(status="failed", error_code="STOP_or_halt_present")
                )
        return "failed"
    from app.ingest.egress import EgressDenied, mairui_get, single_egress
    from app.ingest.runtime import get_ingest_core
    from app.ingest.state import Priority

    # Session lock spans reservation commits and every HTTP request. No retry.
    with single_egress(engine) as lease:
        if lease is None:
            return "busy"
        try:
            with engine.begin() as conn:
                b = conn.execute(
                    select(batches).where(batches.c.id == bid).with_for_update()
                ).first()
                if b is None:
                    return "missing"
                p = conn.execute(
                    select(master_runs).where(master_runs.c.id == b.master_run_id).with_for_update()
                ).one()
                if p.stats.get("task") != KIND:
                    return "not_daily"
                if b.status != "requested":
                    return "noop"
                now = clock()
                day = dt.date.fromisoformat(p.stats["trade_date"])
                attempted = p.stats.get("attempted")
                if now >= b.deadline_at or (
                    not attempted and now >= dt.datetime.combine(day, LATEST_START, BEIJING)
                ):
                    _expire_batch(conn, bid)
                    return "expired"
                issue = None
                current_grant = read_grant()
                if (
                    current_grant != grant
                    or grant is None
                    or grant.digest != p.stats.get("receipt_digest")
                    or grant.licence_id != b.source_licence_id
                    or not eligible(conn, grant, now)
                ):
                    issue = "authorization_unavailable"
                elif stop.exists() or halt.exists():
                    issue = "STOP_or_halt_present"
                elif attempted:
                    issue = "uncertain_prior_attempt_no_retry"
                if issue:
                    conn.execute(
                        update(batches)
                        .where(batches.c.id == bid)
                        .values(status="failed", error_code=issue)
                    )
                    return "failed"
                known: dict[str, list[str]] = {}
                for code in conn.execute(select(securities.c.code)).scalars():
                    known.setdefault(code[:6], []).append(code)
                lid = b.source_licence_id
                parent_id = p.id
            if grant is None:
                raise DailyHaltError("authorization_unavailable")
            read_deadline = dt.datetime.combine(day, READ_DEADLINE, BEIJING)
            parameters = inspect.signature(mairui_get).parameters
            supports_read_deadline = "read_deadline" in parameters or any(
                param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()
            )
            if not supports_read_deadline and upstream is None:
                raise DailyHaltError("read_deadline_unavailable")
            secret = secret_loader(engine, lid)
            identity = temporary(temp, secret)
            all_rows: list[dict[str, Any]] = []
            summaries = []
            for index, dataset in enumerate(LISTS):
                if index:
                    if clock() + dt.timedelta(seconds=60) >= b.deadline_at:
                        raise DailyDeadlineError
                    pause(60)  # At most one request/minute, even override=1.
                if stop.exists() or halt.exists():
                    raise DailyHaltError("STOP_or_halt_present")
                # Durable write-ahead reservation: a restarted process never repeats
                # an uncertain external request, even after a response/commit crash.
                with engine.begin() as conn:
                    parent = conn.execute(
                        select(master_runs).where(master_runs.c.id == parent_id).with_for_update()
                    ).one()
                    now = clock()
                    if now >= b.deadline_at:
                        raise DailyDeadlineError
                    current = read_grant()
                    if (
                        current is None
                        or current.digest != grant.digest
                        or not eligible(conn, grant, now)
                    ):
                        raise DailyHaltError("authorization_expired_or_licence_paused")
                    attempts = list(parent.stats.get("attempted", []))
                    if dataset in attempts or len(attempts) >= DAILY_HTTP_LIMIT:
                        raise DailyHaltError("daily_budget_exhausted")
                    attempts.append(dataset)
                    conn.execute(
                        update(master_runs)
                        .where(master_runs.c.id == parent_id)
                        .values(stats={**parent.stats, "attempted": attempts})
                    )
                if stop.exists() or halt.exists():
                    raise DailyHaltError("STOP_or_halt_present")
                # HTTP only via egress; must not hold an open transaction here.
                try:
                    # T-A88 B-2: default transport lives only inside egress.mairui_get;
                    get_kwargs: dict[str, object] = {
                        "lease": lease,
                        "core": get_ingest_core(),
                        "engine": engine,
                        "licence_id": lid,
                        "user_id": grant.user_id,
                        "path": PATHS[dataset],
                        "secret": secret,
                        "priority": Priority.P1,
                        "before_send": lambda: _check_grant(engine, grant, b.deadline_at, clock),
                        "wire_deadline": b.deadline_at,
                        "clock": clock,
                        "stop": stop,
                        "halt": halt,
                    }
                    if supports_read_deadline:
                        get_kwargs["read_deadline"] = read_deadline
                    if upstream is not None:
                        get_kwargs["transport"] = upstream
                    result = mairui_get(**get_kwargs)  # type: ignore[arg-type]
                except EgressDenied as denied:
                    if denied.code == "wire_authorization_denied":
                        raise DailyDeadlineError from None
                    raise DailyHaltError(denied.code) from None
                status, body = result.status, result.body
                if result.signal != Signal.OK:
                    with engine.begin() as conn:
                        parent = conn.execute(select(master_runs).where(
                            master_runs.c.id == parent_id).with_for_update()).one()
                        conn.execute(update(master_runs).where(master_runs.c.id == parent_id)
                                     .values(stats={**parent.stats, "http_status": status,
                                                    "stop_reason": result.signal.value}))
                    raise DailyHaltError(result.signal.value)
                if status != 200 or isinstance(body, dict):
                    raise DailyHaltError("upstream_failed_no_retry")
                encoded = json.dumps(body, ensure_ascii=False)
                if secret in encoded or quote(secret, safe="") in encoded:
                    raise DailyHaltError("credential_echo_rejected")
                normalized = normalize(body, known)
                all_rows.extend(
                    {
                        "batch_id": bid,
                        "dataset": dataset,
                        "security_code": code,
                        "vendor_name": name,
                        "dup_conflict": False,
                    }
                    for code, name in normalized
                )
                summaries.append({"dataset": dataset, "status": "ok", "row_count": len(normalized)})
            with engine.begin() as conn:
                if all_rows:
                    conn.execute(insert(rows), all_rows)
                conn.execute(
                    update(batches)
                    .where(batches.c.id == bid)
                    .values(
                        status="fetched", fetched_at=clock(), datasets=summaries, error_code=None
                    )
                )
            return "fetched"
        except DailyDeadlineError:
            with engine.begin() as conn:
                _expire_batch(conn, bid)
            return "expired"
        except Exception:  # noqa: BLE001 - sanitize upstream/credential exceptions, never log them
            with engine.begin() as conn:
                conn.execute(
                    update(batches)
                    .where(batches.c.id == bid, batches.c.status == "requested")
                    .values(status="failed", error_code="daily_collection_failed_no_retry")
                )
            return "failed"
        finally:
            secret = None
            if identity is not None:
                remove_owned(temp, identity)


def response_signal(status: int, body: object) -> tuple[Signal, str | None]:
    """Classify bounded upstream evidence without retaining the response text."""
    fields = body if isinstance(body, dict) else {}
    message = fields.get("error", fields.get("message", fields.get("msg", body)))
    message = message.strip().lower() if isinstance(message, str) else ""
    raw_code = fields.get("error_code", fields.get("code", ""))
    value = "" if isinstance(raw_code, (dict, list)) else str(raw_code)
    match = re.match(r"^(?:错误码\s*[:：]?\s*)?(10[123])"
                     r"(?:$|[:：]|\s+(?:ip|证书|当日额度|额度|quota|invalid|daily quota))", message)
    code = scalar_business_code(body) if status == 200 else None
    if value in {"101", "102", "103"}:
        code = value
    elif match:
        code = match[1]
    if status == 102 or code == "102":
        return Signal.INVALID, code
    if status == 101 or code == "101":
        return Signal.QUOTA, code
    if status in (103, 429) or code == "103":
        return Signal.IP_LIMITED, code
    if status == 503:
        message = re.sub(r"^503[：:\s]+", "", message)
        if message.startswith(("redis history miss", "数据缺失", "数据不存在")):
            return Signal.DATA_MISSING, code
        compact = "".join(message.split())
        if re.fullmatch(
            r"(?:请求过于频繁|请求频率超限|请求频率过高|访问过于频繁|toomanyrequests|ratelimitexceeded|"
            r"requeststoofrequent|(?:已?触发)?(?:单ip多线程|同一ip多线程|多ip限额)"
            r"(?:请求|访问)?(?:限制)?(?:已触发|超限|被限流)?)"
            r"(?:[，,。:：;；]?(?:请)?(?:稍后(?:再试|重试)|降低请求频率))?[。.!！]?", compact
        ):
            return Signal.RATE_LIMITED, code
        if re.search(r"(?:未|没有|并非)(?:触发|超限|限流|超过)", compact) and re.search(
                r"ip多线程|ip限额|频率|频繁", compact):
            return Signal.UNKNOWN_RESPONSE, code
    if limited(status, body):
        return Signal.SUSPECTED_LIMIT, code
    if status == 503:
        return Signal.UNKNOWN_RESPONSE, code
    if status == 0:
        return Signal.NETWORK, code
    # Business codes above require a top-level number, field, or anchored error message.
    return classify(status, {"error": ""} if "error" in fields else None), code


def _check_grant(
    engine: Engine, grant: Grant, deadline: dt.datetime, clock: Callable[[], dt.datetime]
) -> None:
    now = clock()
    if now >= deadline:
        raise DailyDeadlineError
    current = read_grant()
    with engine.connect() as conn:
        if current != grant or not eligible(conn, grant, now):
            raise DailyHaltError("authorization_expired_or_licence_paused")


def tick(
    engine: Engine,
    rds: Any,  # noqa: ANN401 - Redis sync response type varies by client version
    *,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    grant: Grant | None = None,
    pause: Callable[[float], None] = time.sleep,
) -> int:
    """Own consumer group on existing stream; other intent consumers unaffected."""
    if live_budget_issue():
        return 0
    from redis.exceptions import ResponseError

    try:
        rds.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise RuntimeError("daily_stream_unavailable") from None
    pending = rds.xautoclaim(
        STREAM, GROUP, "daily-single", min_idle_time=60000, start_id="0-0", count=1
    )[1]
    messages = (
        pending
        or (rds.xreadgroup(GROUP, "daily-single", {STREAM: ">"}, count=1) or [(None, [])])[0][1]
    )
    count = 0
    for mid, fields in messages:
        if fields.get(b"kind") == KIND.encode():
            try:
                bid = uuid.UUID(fields[b"batch_id"].decode())
                result = process(
                    engine,
                    bid,
                    grant if grant is not None else read_grant(),
                    clock=clock,
                    pause=pause,
                )
                if result == "busy":
                    continue
                rds.lpush(
                    "jobs:worker", json.dumps({"task": APPLY, "args": {"batch_id": str(bid)}})
                )
            except (ValueError, KeyError):
                pass
            count += 1
        rds.xack(STREAM, GROUP, mid)
    return count


def daily_bars_seam[T](
    operation: Callable[..., T],
    *args: object,
    sender: Callable[..., object],
    **options: object,
) -> T:
    """Keep daily-bar callback injection in the registered daily-lists seam.

    The consumer owns locks, authority checks and attempts; this adapter only
    forwards its explicitly supplied callback, never credentials or live I/O.
    """
    return operation(*args, transport=sender, **options)
