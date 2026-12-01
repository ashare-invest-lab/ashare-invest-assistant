"""Plan and run serial BJ history requests with a durable attempt ledger."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Connection

from app.bj_offline_volume import CodeReject, qualified_code
from app.ingest.daily_bars import Clock, history_query, parse_history, persist_halt
from app.ingest.daily_bars_plan import ready_for_window
from app.ingest.daily_lists import DailyHaltError
from app.ingest.egress import EgressDenied, EgressResult
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import (
    DailyBarsResult,
    UpsertStats,
    daily_bar_write_allowed,
    listed_codes,
)

# 契约 §10.2，T-B146b V1/V1b 小样本实测。
BJ_ROUTE = "/bj/history/{code}/d/n/"


class OldCodeSkipped(ValueError):  # noqa: N818 - public API
    """Legacy BJ codes are listed for planning and excluded from requests."""


class BjRefusedError(Exception):
    """A fixed token safe for CLI output."""


def bj_history_path(code: str) -> str:
    if isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.BJ", code):
        try:
            if qualified_code(code[:6]) == code:
                if code.startswith("920"):
                    return BJ_ROUTE.format(code=code)
                if code.startswith(("43", "83", "87")):
                    raise OldCodeSkipped("bj_old_code_not_requested")
        except CodeReject:
            pass
    raise DailyHaltError("daily_bars_code_invalid")


def listed_bj_plan(conn: Connection, trade_date: dt.date) -> tuple[list[str], list[str]]:
    requestable, skipped = [], []
    for code in listed_codes(conn, trade_date, ("BJ",)):
        try:
            bj_history_path(code)
        except (OldCodeSkipped, DailyHaltError):
            skipped.append(code)
        else:
            requestable.append(code)
    return requestable, skipped


def bj_write_gate_open(codes: Sequence[str]) -> bool:
    return all(daily_bar_write_allowed(code) for code in codes)


def ready_codes(
    conn: Connection, codes: Sequence[str], days: Sequence[dt.date], licence_id: uuid.UUID,
    now: dt.datetime, user_id: uuid.UUID,
) -> set[str]:
    return {
        code for code in codes if ready_for_window(conn, code, licence_id, days, now=now,
                                                  user_id=user_id)
    }


class AttemptLedger:
    """The caller holds the shared egress lease from construction through reservation."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._attempts: set[tuple[str, str, str]] = set()
        try:
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    record = json.loads(line)
                    if (
                        not line.endswith("\n") or not isinstance(record, list)
                        or len(record) != 3 or not all(isinstance(value, str) for value in record)
                    ):
                        raise BjRefusedError("attempt_ledger_invalid")
                    self._attempts.add((record[0], record[1], record[2]))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            raise BjRefusedError("attempt_ledger_unavailable") from None

    def reserve(self, code: str, start: dt.date, end: dt.date) -> bool:
        key = (code, start.isoformat(), end.isoformat())
        if key in self._attempts:
            return False
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write((json.dumps(key) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        self._attempts.add(key)
        return True


@dataclass
class BjRunResult:
    planned: int = 0
    skipped_ready: int = 0
    skipped_ledger: int = 0
    sent: int = 0
    responses: int = 0
    inserted: int = 0
    unchanged: int = 0
    blocked_bj: int = 0
    missing: int = 0
    stop_reason: str | None = None


def run_batch(
    *, codes: Sequence[str], start: dt.date, end: dt.date, route: Callable[[str], str],
    send: Callable[[str, str], EgressResult],
    write: Callable[[DailyBarsResult, dt.datetime], UpsertStats],
    ledger: AttemptLedger, preflight: Callable[[], None], clock: Clock, halt: Path,
) -> BjRunResult:
    totals = BjRunResult(planned=len(codes))
    query = history_query(start, end)
    for code in codes:
        try:
            preflight()
        except (BjRefusedError, EgressDenied, DailyHaltError) as exc:
            totals.stop_reason = str(exc)
            break
        except Exception:  # noqa: BLE001 - never expose DB or filesystem details
            totals.stop_reason = "preflight_failed"
            break
        try:
            if not ledger.reserve(code, start, end):
                totals.skipped_ledger += 1
                continue
        except OSError:
            totals.stop_reason = "attempt_ledger_write_failed"
            break
        try:
            result = send(route(code), query)
            totals.sent += 1
            if result.signal == Signal.DATA_MISSING:
                totals.missing += 1
                continue
            if (
                result.signal != Signal.OK or result.status != 200
                or not isinstance(result.body, list)
            ):
                raise DailyHaltError(f"daily_bars_{result.signal.value}")
            totals.responses += 1
            stats = write(parse_history(code, start, end, result.body), clock())
        except (EgressDenied, BjRefusedError) as exc:
            totals.stop_reason = str(exc)
            break
        except DailyHaltError as exc:
            persist_halt(halt)
            totals.stop_reason = str(exc)
            break
        except Exception:  # noqa: BLE001 - preserve totals without exposing call or DB details
            totals.stop_reason = "daily_bars_failed_no_retry"
            break
        totals.inserted += stats.inserted
        totals.unchanged += stats.unchanged
        totals.blocked_bj += stats.blocked_bj_unconfirmed
    return totals
