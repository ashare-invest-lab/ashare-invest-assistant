"""One synchronous daily-bar request with an independent attempt ledger."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from sqlalchemy import Engine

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
_SEND_LOCK = Lock()
_attempted = False
_SENSITIVE_FIELD = re.compile(
    r"authorization|secret|licen[cs]e|(?:api|access)[_-]?key|token", re.IGNORECASE
)
_SENSITIVE_TEXT = re.compile(
    r"\b(?:authorization|secret|licen[cs]e[ _-]?id)\s*[:=]", re.IGNORECASE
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
        _attempted = True


def _receipt_json(body: object, redaction: re.Pattern[str]) -> str:
    """Encode JSON with the original precision of JSON numbers."""
    if isinstance(body, dict):
        fields = (
            f"{json.dumps(key)}:{_receipt_json(value, redaction)}"
            for key, value in body.items()
            if not (_SENSITIVE_FIELD.search(key) or redaction.search(key))
        )
        return "{" + ",".join(fields) + "}"
    if isinstance(body, list):
        return "[" + ",".join(_receipt_json(value, redaction) for value in body) + "]"
    if isinstance(body, str):
        value = "[REDACTED]" if _SENSITIVE_TEXT.search(body) else redaction.sub("[REDACTED]", body)
        return json.dumps(value)
    if isinstance(body, Decimal) and body.is_finite():
        return '"[REDACTED]"' if redaction.search(str(body)) else str(body)
    value = json.dumps(body, allow_nan=False)
    return '"[REDACTED]"' if redaction.search(value) else value


@dataclass
class Receipt:
    path: Path
    clock: daily_bars.Clock
    received_at: dt.datetime | None = field(init=False, default=None)
    digest: bytes | None = field(init=False, default=None)

    def save(self, body: object, redaction: re.Pattern[str]) -> None:
        try:
            self.received_at = daily_bars._stamp(self.clock)
            content = (_receipt_json(body, redaction) + "\n").encode()
            _write_once(self.path, content)
        except (OSError, ValueError, TypeError, RecursionError):
            # Let egress settle the original upstream signal even if the receipt failed.
            return
        self.digest = hashlib.sha256(content).digest()

    def load(self) -> object:
        content = self.path.read_bytes()
        if hashlib.sha256(content).digest() != self.digest:
            raise Se1RefusedError("response_receipt_changed")
        return json.loads(content, parse_float=Decimal)


@contextmanager
def _handle_hard_stop(_stops: StopPaths) -> Iterator[None]:
    try:
        yield
    except daily_lists.DailyHaltError as exc:
        if isinstance(exc, daily_bars.ResponseStopError):
            reason = str(exc)
        else:
            reason = "daily_bars_collection_failed_no_retry"
        # One-shot ledger already blocks retry; do not plant routine/shared HALT files.
        raise Se1RefusedError(reason) from None


def _check_global_pause(settings: Settings) -> None:
    client = jobs._redis(settings)
    try:
        if client.exists(settings.ingest_paused_key):
            raise Se1RefusedError("ingest_paused")
    finally:
        client.close()


def _run(
    code: str,
    day: dt.date,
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
        if apply and (
            _attempted or any(os.path.lexists(path) for path in (ledger, marker, receipt.path))
        ):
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
    scope: dict[str, object] = {
        "user_id": grant.user_id,
        "source_licence_id": grant.licence_id,
        "receipt_id": grant.receipt_id,
        "receipt_digest": grant.digest,
        "stats": {},
    }

    def preflight() -> None:
        check_files()
        _check_global_pause(settings)
        now = daily_bars._stamp(receipt.clock)
        local = now.astimezone(BEIJING)
        if day > local.date() or (day == local.date() and local.time() < dt.time(17, 45)):
            raise Se1RefusedError("trade_date_not_final")
        with engine.connect() as conn:
            if _halted(conn, is_routine=True):
                raise Se1RefusedError("routine_db_halt_present")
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

    preflight()
    if not apply:
        print("dry-run sent=0")
        return

    with egress.single_egress(engine) as lease, _handle_hard_stop(stops):
        if lease is None:
            raise Se1RefusedError("single_egress_not_held")

        def before_send() -> None:
            preflight()
            _reserve(ledger, marker)
            if not egress.lease_is_valid(lease, time.monotonic() + egress.WINDOW_RECHECK_BUDGET_S):
                raise Se1RefusedError("single_egress_not_held")
            stops.check()

        preflight()
        for directory in {receipt.path.parent, ledger.parent}:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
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
                path=daily_bars.history_path(code),
                secret=secret,
                priority=Priority.P1,
                clock=receipt.clock,
                stop=stops.stop,
                halt=stops.shared,
                query=daily_bars.history_query(day, day),
                decimal=True,
                preflight=preflight,
                before_send=before_send,
                on_response=lambda body: receipt.save(body, redaction),
            )
        finally:
            secret = ""
        signal, business_code = daily_lists.response_signal(result.status, result.body)
        if signal == Signal.OK:
            signal = result.signal
        if signal == Signal.OK and (result.status != 200 or not isinstance(result.body, list)):
            signal = Signal.UNKNOWN_RESPONSE
        if signal != Signal.OK:
            raise daily_bars.ResponseStopError(result.status, signal, business_code)
        if receipt.digest is None or receipt.received_at is None:
            raise Se1RefusedError("response_receipt_failed")
        stops.check()
        bars = daily_bars.parse_history(code, day, day, receipt.load())
        if not bars.bars:
            print("sent=1 eligible_rows=0")
            return
        if receipt.received_at.astimezone(BEIJING) < dt.datetime.combine(day, dt.time(15), BEIJING):
            raise Se1RefusedError("response_before_close")
        with engine.begin() as conn:
            stops.check()
            upsert_daily_bars(
                conn, bars, source="mairui", licence_id=grant.licence_id,
                fetched_at=receipt.received_at,
            )
        print(f"sent=1 eligible_rows={len(bars.bars)}")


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
        receipt = Receipt(receipt_dir / RESPONSE, clock)
        print(f"code={code} trade_date={day} window={day}..{day} estimated_calls=1")
        print(f"receipt={receipt.path} ledger={ledger}")
        stops.check()
        cfg = settings if settings is not None else Settings(_env_file=None)
        if cfg.daily_bars_source != "mairui":
            raise Se1RefusedError("daily_bars_source_off")
        if engine is None:
            if ingest_worker.legacy_licence_present() or ingest_worker.master_key_present():
                raise Se1RefusedError("ingest_environment_refused")
            if cfg.database_url is None:
                raise Se1RefusedError("database_unavailable")
            egress.install_guard()
            if args.apply:
                ingest_worker._probe_halt_directory()
            engine = engine_for(cfg.database_url.get_secret_value(), profile="ingest")
        core = IngestCore(cfg=cfg.business.ingest.licences, engine=engine)
        _run(code, day, receipt, ledger, apply=args.apply, engine=engine, core=core,
             settings=cfg, stops=stops)
        return 0
    except egress.EgressDenied as exc:
        reason = exc.code if exc.until is None else f"{exc.code} until={exc.until.isoformat()}"
    except Se1RefusedError as exc:
        reason = str(exc)
    except AppError:
        reason = "calendar_unavailable"
    except Exception:  # noqa: BLE001 - never print upstream, filesystem or DB exception detail
        reason = "se1_failed_no_retry"
    print(f"refused: {reason}")
    if (reason != "response_receipt_failed" and receipt is not None
            and receipt.received_at is not None and receipt.digest is None):
        print("response_receipt_failed")
    return 1
