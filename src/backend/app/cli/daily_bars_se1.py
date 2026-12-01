"""One synchronous daily-bar request with an independent attempt ledger."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from io import StringIO
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from sqlalchemy import Connection, Engine

from app.common.errors import AppError
from app.config import Settings
from app.db.engine import engine_for
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_consumer import _authorized, _halted, _pause
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_bars_schedule import delayed_until
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import _approved_owners, upsert_daily_bars
from app.marketdata.daily_bars_outbox import valid_grant
from app.reports.service import covered
from app.workers import ingest as ingest_worker
from app.workers import jobs

DEFAULT_RECEIPT_DIR = Path("/run/aia/state/daily-bars-se1")
SENT = "sent"
RESPONSE = "response.json"
RESPONSE_META = "response-meta.json"
_SEND_LOCK = Lock()
_attempted = False
_SENSITIVE_FIELD = re.compile(
    r"authorization|secret|licen[cs]e|(?:api|access)[_-]?key|token|"
    r"certificate|cert|account|password|private[_-]?key|credential|账号|证书",
    re.IGNORECASE,
)
_TEXT_MEMBER = re.compile(
    r"""(?<![\w-])([\w-]++(?:[ \t]+id\b)?)(?:\\?["'])?\s*[:=]""", re.IGNORECASE
)
_QUOTED_TEXT = re.compile(r'("(?:[^"\\]++|\\.)*+")(?:\s*([:=]))?')
_TEXT_ESCAPE = re.compile(
    r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2}|.)", re.DOTALL
)


class Se1RefusedError(Exception):
    """Fixed diagnostic token safe for CLI output."""


@dataclass(frozen=True)
class StopPaths:
    stop: Path = daily_lists.STOP
    shared: Path = daily_lists.HALT
    routine: Path = daily_bars.ROUTINE_HALT

    def check(self) -> None:
        for path, reason in (
            (self.stop, "stop_present"),
            (self.shared, "shared_halt_present"),
            (self.routine, "routine_halt_present"),
        ):
            if path.exists():
                raise Se1RefusedError(reason)


def _write_once(path: Path, content: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    # Persist the directory entry along with the contents.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _reserve(ledger: Path, receipt_marker: Path) -> None:
    global _attempted
    with _SEND_LOCK:
        if _attempted:
            raise Se1RefusedError("already_attempted")
        try:
            _write_once(ledger, b"attempt reserved\n")
            if receipt_marker != ledger:
                _write_once(receipt_marker, b"attempt reserved\n")
        except FileExistsError:
            raise Se1RefusedError("already_attempted") from None
        except OSError:
            raise Se1RefusedError("stage=reserve reason=attempt_ledger_write_failed") from None
        _attempted = True


def _decode_text_escape(match: re.Match[str]) -> str:
    escape = match[0][1:]
    if len(escape) > 1:
        codepoint = int(escape[1:], 16)
        return chr(codepoint) if codepoint <= 0x10FFFF else ""
    return {"n": "\n", "t": "\t", "r": "\r"}.get(escape, escape)


def _has_sensitive_text_member(body: str) -> bool:
    return any(_SENSITIVE_FIELD.search(match[1]) for match in _TEXT_MEMBER.finditer(body))


def _sensitive_text(body: str, redaction: re.Pattern[str]) -> bool:
    # Undecodable UTF-16/32 payloads contain NULs when received as fallback UTF-8 text.
    if "\x00" in body or _has_sensitive_text_member(body):
        return True
    for match in _QUOTED_TEXT.finditer(body):
        token, separator = match.groups()
        if "\\" in token:
            try:
                token = json.loads(token)
            except ValueError:
                if separator:
                    return True
                continue
            if redaction.search(token):
                return True
        if separator and _SENSITIVE_FIELD.search(token):
            return True
    for _ in range(3):
        if "\\" not in body:
            break
        decoded = _TEXT_ESCAPE.sub(_decode_text_escape, body)
        if decoded == body:
            break
        # Combine surrogate pairs emitted by separate escapes before matching.
        body = decoded.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        if redaction.search(body) or _has_sensitive_text_member(body):
            return True
    return False


def _receipt_scalar(body: object, redaction: re.Pattern[str]) -> str:
    if isinstance(body, str):
        if _sensitive_text(body, redaction):
            return '"[REDACTED]"'
        value = redaction.sub("[REDACTED]", body)
        return json.dumps(value)
    if isinstance(body, Decimal) and body.is_finite():
        return '"[REDACTED]"' if redaction.search(str(body)) else str(body)
    value = json.dumps(body, allow_nan=False)
    return '"[REDACTED]"' if redaction.search(value) else value


def _receipt_items(
    body: dict[str, object] | list[object], redaction: re.Pattern[str],
) -> Iterator[tuple[str, object]]:
    if isinstance(body, dict):
        fields = (
            (key, value) for key, value in body.items()
            if not (_SENSITIVE_FIELD.search(key) or redaction.search(key))
        )
        for index, (key, value) in enumerate(fields):
            yield ("," if index else "") + json.dumps(key) + ":", value
    else:
        for index, value in enumerate(body):
            yield ("," if index else ""), value


def _receipt_json(body: object, redaction: re.Pattern[str]) -> str:
    """Preserve JSON number precision and redact without recursing into containers."""
    output = StringIO()
    pending: list[tuple[str, Iterator[tuple[str, object]]]] = [("", iter((("", body),)))]
    while pending:
        closing, items = pending[-1]
        item = next(items, None)
        if item is None:
            output.write(closing)
            pending.pop()
            continue
        prefix, value = item
        if prefix:
            output.write(prefix)
        if isinstance(value, dict):
            output.write("{")
            pending.append(("}", _receipt_items(value, redaction)))
        elif isinstance(value, list):
            output.write("[")
            pending.append(("]", _receipt_items(value, redaction)))
        else:
            output.write(_receipt_scalar(value, redaction))
    return output.getvalue()


@dataclass
class Receipt:
    path: Path
    clock: daily_bars.Clock
    code: str
    day: dt.date
    received_at: dt.datetime | None = field(init=False, default=None)
    digest: bytes | None = field(init=False, default=None)

    def save(self, body: object, redaction: re.Pattern[str]) -> None:
        try:
            self.received_at = daily_bars._stamp(self.clock)
            content = (_receipt_json(body, redaction) + "\n").encode()
            digest = hashlib.sha256(content)
            _write_once(self.path, content)
            meta = {
                "code": self.code,
                "trade_date": self.day.isoformat(),
                "fetched_at": self.received_at.isoformat(),
                "sha256": digest.hexdigest(),
            }
            _write_once(self.path.with_name(RESPONSE_META), (json.dumps(meta) + "\n").encode())
        except (OSError, ValueError, TypeError, RecursionError):
            # Let egress settle the original upstream signal even if the receipt failed.
            return
        self.digest = digest.digest()

    def load(self) -> object:
        content = self.path.read_bytes()
        if hashlib.sha256(content).digest() != self.digest:
            raise Se1RefusedError("stage=receipt_read reason=response_receipt_changed")
        return json.loads(content, parse_float=Decimal)


@contextmanager
def _handle_hard_stop() -> Iterator[None]:
    try:
        yield
    except egress.WireNetworkError:
        raise Se1RefusedError("stage=transport reason=daily_bars_network") from None
    except daily_lists.DailyHaltError as exc:
        reason = str(exc)
        if reason == "backoff_persist_failed":
            raise Se1RefusedError(
                "stage=upstream_settlement reason=backoff_persist_failed"
            ) from None
        if reason == "response_too_large":
            raise Se1RefusedError("stage=response_format reason=response_too_large") from None
        raise Se1RefusedError(
            "stage=transport reason=daily_bars_collection_failed_no_retry"
        ) from None


def _apply_receipt(
    receipt: Receipt, engine: Engine, stops: StopPaths, licence_id: uuid.UUID,
) -> int:
    if receipt.digest is None or receipt.received_at is None:
        raise Se1RefusedError("stage=receipt_write reason=response_receipt_failed")
    stops.check()
    try:
        body = receipt.load()
    except RecursionError:
        raise Se1RefusedError("stage=response_format reason=daily_bars_payload_invalid") from None
    except (OSError, ValueError):
        raise Se1RefusedError("stage=receipt_read reason=response_receipt_unreadable") from None
    if not isinstance(body, list) or any(not isinstance(row, dict) for row in body):
        raise Se1RefusedError("stage=response_format reason=daily_bars_payload_invalid")
    try:
        bars = daily_bars.parse_history(receipt.code, receipt.day, receipt.day, body)
    except RecursionError:
        raise Se1RefusedError("stage=response_format reason=daily_bars_payload_invalid") from None
    except Exception:  # noqa: BLE001 - parsing diagnostics must not include response content
        raise Se1RefusedError("stage=parse_history reason=daily_bars_payload_invalid") from None
    if not bars.bars:
        reason = "daily_bars_sf_unknown" if bars.gaps else "target_date_missing"
        raise Se1RefusedError(f"stage=parse_history reason={reason}")
    if receipt.received_at.astimezone(BEIJING) < dt.datetime.combine(
        receipt.day, dt.time(15), BEIJING,
    ):
        raise Se1RefusedError("stage=finality reason=response_before_close")
    try:
        with engine.begin() as conn:
            stops.check()
            upsert_daily_bars(
                conn, bars, source="mairui", licence_id=licence_id, fetched_at=receipt.received_at,
            )
    except Se1RefusedError:
        raise
    except Exception:  # noqa: BLE001 - do not expose DB exceptions or parameters
        raise Se1RefusedError("stage=upsert_daily_bars reason=daily_bars_write_failed") from None
    return len(bars.bars)


def _check_global_pause(settings: Settings) -> None:
    client = jobs._redis(settings)
    try:
        if client.exists(settings.ingest_paused_key):
            raise Se1RefusedError("ingest_paused")
    finally:
        client.close()


def _preflight(
    day: dt.date,
    clock: daily_bars.Clock,
    grant: daily_bars.DailyBarsGrant,
    *,
    engine: Engine,
    core: IngestCore,
    settings: Settings,
    check_files: Callable[[], None],
    check_extra_halts: Callable[[Connection], None] | None = None,
) -> None:
    scope: dict[str, object] = {
        "user_id": grant.user_id,
        "source_licence_id": grant.licence_id,
        "receipt_id": grant.receipt_id,
        "receipt_digest": grant.digest,
        "stats": {},
    }

    check_files()
    _check_global_pause(settings)
    now = daily_bars._stamp(clock)
    local = now.astimezone(BEIJING)
    if day > local.date() or (day == local.date() and local.time() < dt.time(17, 45)):
        raise Se1RefusedError("trade_date_not_final")
    with engine.connect() as conn:
        if _halted(conn, is_routine=True):
            raise Se1RefusedError("routine_db_halt_present")
        if check_extra_halts is not None:
            check_extra_halts(conn)
        if _pause(conn, scope, now, core=core):
            raise Se1RefusedError("licence_cooldown")
        current = daily_bars.read_daily_bars_grant(now=now, user_id=grant.user_id)
        if not _authorized(conn, scope, current, now):
            raise Se1RefusedError("data_licence_unavailable")
        if not covered(conn, day):
            raise Se1RefusedError("trade_date_not_open")
        if delayed_until(conn, now, "backfill", 1):
            raise Se1RefusedError("history_window_deferred")
    check_files()


def _send_one(
    receipt: Receipt,
    grant: daily_bars.DailyBarsGrant,
    lease: egress.EgressLease,
    *,
    engine: Engine,
    core: IngestCore,
    stops: StopPaths,
    preflight: Callable[[], None],
    ledger_dir: Path,
    reserve: Callable[[], None],
    apply_receipt: Callable[[Receipt, Engine, StopPaths, uuid.UUID], int] = _apply_receipt,
) -> int:
    def before_send() -> None:
        preflight()
        reserve()
        if not egress.lease_is_valid(lease, time.monotonic() + egress.WINDOW_RECHECK_BUDGET_S):
            raise Se1RefusedError("single_egress_not_held")
        stops.check()

    preflight()
    try:
        for directory in {receipt.path.parent, ledger_dir}:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise Se1RefusedError("stage=reserve reason=attempt_directory_unavailable") from None
    secret = daily_lists.credential(engine, grant.licence_id)
    if not secret:
        raise Se1RefusedError("data_licence_unavailable")
    try:
        redaction = re.compile(
            "|".join(re.escape(value) for value in (
                quote(secret, safe=""), secret, str(grant.licence_id), grant.licence_id.hex,
            )),
            re.IGNORECASE,
        )
        result = egress.mairui_get(
            lease=lease,
            core=core,
            engine=engine,
            licence_id=grant.licence_id,
            user_id=grant.user_id,
            path=daily_bars.history_path(receipt.code),
            secret=secret,
            priority=Priority.P1,
            clock=receipt.clock,
            stop=stops.stop,
            halt=stops.shared,
            query=daily_bars.history_query(receipt.day, receipt.day),
            decimal=True,
            preflight=preflight,
            before_send=before_send,
            on_response=lambda body: receipt.save(body, redaction),
            persist_network_backoff=True,
        )
    finally:
        secret = ""
    # Egress classifies and settles business codes before SE1 validates the payload format.
    if result.signal != Signal.OK:
        raise Se1RefusedError(
            f"stage=upstream_response reason=daily_bars_{result.signal.value} "
            f"http={result.status}"
        )
    if result.status != 200 or not isinstance(result.body, list):
        raise Se1RefusedError("stage=response_format reason=daily_bars_payload_invalid")
    return apply_receipt(receipt, engine, stops, grant.licence_id)


def _run(
    receipt: Receipt,
    ledger: Path,
    *,
    apply: bool,
    engine: Engine,
    core: IngestCore,
    settings: Settings,
    stops: StopPaths,
) -> None:
    marker = receipt.path.with_name(SENT)

    def check_files() -> None:
        stops.check()
        reserved_paths = (ledger, marker, receipt.path, receipt.path.with_name(RESPONSE_META))
        if apply and (_attempted or any(os.path.lexists(path) for path in reserved_paths)):
            raise Se1RefusedError("already_attempted")

    check_files()
    now = daily_bars._stamp(receipt.clock)
    with engine.connect() as conn:
        grants = [
            grant for owner in _approved_owners(conn)
            if valid_grant(
                grant := daily_bars.read_daily_bars_grant(now=now, user_id=owner), owner, now
            )
        ]
    if len(grants) != 1:
        raise Se1RefusedError("data_licence_unavailable")
    grant = grants[0]

    def preflight() -> None:
        _preflight(receipt.day, receipt.clock, grant, engine=engine, core=core,
                   settings=settings, check_files=check_files)

    preflight()
    if not apply:
        print("dry-run sent=0")
        return

    with egress.single_egress(engine) as lease, _handle_hard_stop():
        if lease is None:
            raise Se1RefusedError("single_egress_not_held")

        eligible = _send_one(
            receipt, grant, lease, engine=engine, core=core, stops=stops, preflight=preflight,
            ledger_dir=ledger.parent, reserve=lambda: _reserve(ledger, marker),
        )
        print(f"sent=1 eligible_rows={eligible}")


def _runtime_engine(settings: Settings, engine: Engine | None, *, apply: bool) -> Engine:
    if engine is not None:
        return engine
    if ingest_worker.legacy_licence_present() or ingest_worker.master_key_present():
        raise Se1RefusedError("ingest_environment_refused")
    if settings.database_url is None:
        raise Se1RefusedError("database_unavailable")
    egress.install_guard()
    if apply:
        ingest_worker._probe_halt_directory()
    return engine_for(settings.database_url.get_secret_value(), profile="ingest")


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    engine: Engine | None = None,
    clock: daily_bars.Clock = lambda: dt.datetime.now(dt.UTC),
    stops: StopPaths | None = None,
    ledger: Path | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="daily-bars-se1", allow_abbrev=False)
    parser.add_argument("--code", action="append", required=True, metavar="<6位>.SH|SZ")
    parser.add_argument("--trade-date", required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--receipt-dir", type=Path, metavar="DIR")
    parser.add_argument("--apply", action="store_true", help="send once; default is dry-run")
    args = parser.parse_args(argv)
    stops = stops or StopPaths()
    try:
        if len(args.code) != 1:
            raise ValueError
        code = args.code[0]
        daily_bars.history_path(code)
        day = dt.date.fromisoformat(args.trade_date)
        if day.isoformat() != args.trade_date:
            raise ValueError
    except (ValueError, daily_lists.DailyHaltError):
        print("refused: expected one SH/SZ code and YYYY-MM-DD")
        return 1

    receipt: Receipt | None = None
    try:
        default_dir = Path(os.environ.get("DAILY_BARS_SE1_RECEIPT_DIR") or DEFAULT_RECEIPT_DIR)
        receipt_dir = (args.receipt_dir or default_dir).resolve()
        # An explicit output directory cannot reset the production attempt ledger.
        ledger = ledger or DEFAULT_RECEIPT_DIR / SENT
        ledger = ledger.parent.resolve() / ledger.name
        receipt = Receipt(receipt_dir / RESPONSE, clock, code, day)
        print(f"code={code} trade_date={day} window={day}..{day} estimated_calls=1")
        print(f"receipt={receipt.path} ledger={ledger}")
        stops.check()
        cfg = settings if settings is not None else Settings(_env_file=None)
        if cfg.daily_bars_source != "mairui":
            raise Se1RefusedError("daily_bars_source_off")
        engine = _runtime_engine(cfg, engine, apply=args.apply)
        core = IngestCore(cfg=cfg.business.ingest.licences, engine=engine)
        _run(receipt, ledger, apply=args.apply, engine=engine, core=core,
             settings=cfg, stops=stops)
        return 0
    except egress.EgressDenied as exc:
        reason = exc.code if exc.until is None else f"{exc.code} until={exc.until.isoformat()}"
        if receipt is not None and receipt.received_at is not None:
            reason = f"stage=upstream_settlement reason={reason}"
    except Se1RefusedError as exc:
        reason = str(exc)
    except AppError:
        reason = "calendar_unavailable"
    except Exception:  # noqa: BLE001 - never print upstream, filesystem or DB exception detail
        reason = "se1_failed_no_retry"
    received_at = receipt.received_at if receipt is not None else None
    sent = f" sent=1 fetched_at={received_at.isoformat()}" if received_at is not None else ""
    print(f"refused: {reason}{sent}")
    if ("stage=receipt_write" not in reason and receipt is not None
            and receipt.received_at is not None and receipt.digest is None):
        print("refused: stage=receipt_write reason=response_receipt_failed")
    return 1
