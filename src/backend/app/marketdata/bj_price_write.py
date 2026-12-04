"""Write one settled BJ capture's four prices through the sole daily-bars writer."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, select

from app.bj_offline_volume import _is_suspended, _trade_date
from app.db.tables.market import raw_payloads
from app.db.tables.realtime import pipeline_runs
from app.ingest.daily_bars import BJ_ROUTE
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, UpsertStats, upsert_daily_bars
from app.marketdata.daily_bars_recovery import BJ_HISTORY_STEP
from app.marketdata.daily_snapshot import active_licence_id


class BjPriceRefusedError(ValueError):
    """Fixed reason; never contains raw bytes or credentials."""


def _number(value: object, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise BjPriceRefusedError(f"price_invalid:{field}")
    try:
        number = Decimal(str(value).strip())
    except (ValueError, ArithmeticError) as exc:
        raise BjPriceRefusedError(f"price_invalid:{field}") from exc
    if not number.is_finite() or number <= 0:
        raise BjPriceRefusedError(f"price_invalid:{field}")
    return number


def _target_row(body: object, code: str, day: dt.date) -> dict[str, Any]:
    if not isinstance(body, list):
        raise BjPriceRefusedError("payload_not_list")
    target: list[dict[str, Any]] = []
    for row in body:
        if not isinstance(row, dict):
            raise BjPriceRefusedError("payload_row_invalid")
        try:
            row_day = _trade_date(row.get("t"))
        except ValueError:
            raise BjPriceRefusedError("payload_day_invalid") from None
        if row_day == day:
            target.append(row)
    if len(target) != 1:
        raise BjPriceRefusedError("target_day_missing_or_duplicate")
    row = target[0]
    for key in ("code", "dm", "symbol", "secu_code", "security"):
        identity = str(row.get(key, "")).upper().replace(" ", "")
        if identity and identity not in (code, code[:6], code.replace(".", "")):
            raise BjPriceRefusedError("identity_mismatch")
    return row


def _prices(
    row: dict[str, Any],
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None, Decimal | None, bool]:
    sf = row.get("sf")
    if isinstance(sf, bool) or sf not in (0, 1, "0", "1"):
        raise BjPriceRefusedError("suspension_unknown")
    suspended = _is_suspended(int(sf))
    def value(key: str) -> Decimal | None:
        raw = row.get(key)
        if raw in (None, "") and (suspended or key == "pc"):
            return None
        return _number(raw, key)
    return value("o"), value("h"), value("l"), value("c"), value("pc"), suspended


def _capture_row(conn: Connection, run_id: uuid.UUID) -> tuple[Any, Any, Any]:
    run = conn.execute(select(pipeline_runs).where(pipeline_runs.c.id == run_id)).mappings().first()
    if run is None or run["step"] != BJ_HISTORY_STEP or run["status"] != "partial":
        raise BjPriceRefusedError("capture_not_settled")
    stats = run["stats"]
    if not isinstance(stats, dict) or (
        stats.get("capture_only") is not True or stats.get("captured") != 1
        or stats.get("settled") != 1 or not stats.get("raw_payload_id")
    ):
        raise BjPriceRefusedError("capture_not_settled")
    try:
        raw_id = uuid.UUID(str(stats["raw_payload_id"]))
    except (TypeError, ValueError):
        raise BjPriceRefusedError("raw_payload_id_invalid") from None
    raw = conn.execute(select(raw_payloads).where(raw_payloads.c.id == raw_id)).mappings().first()
    if raw is None:
        raise BjPriceRefusedError("raw_payload_missing")
    return stats, raw, run


def verified_capture_price(
    conn: Connection,
    run_id: uuid.UUID,
    *,
    owner: uuid.UUID,
    licence_id: uuid.UUID,
    code: str,
    day: dt.date,
    capture_dir: Path | str,
    now: dt.datetime,
) -> tuple[DailyBar, dt.datetime, dict[str, object]]:
    """Verify the original bytes and the same-licence, settled database mirror."""
    stats, raw, run = _capture_row(conn, run_id)
    if str(stats.get("licence")) != str(licence_id):
        raise BjPriceRefusedError("licence_mismatch")
    if stats.get("code") != code or stats.get("adjust") != "n":
        raise BjPriceRefusedError("code_or_adjust_mismatch")
    if stats.get("start") != day.isoformat() or stats.get("end") != day.isoformat():
        raise BjPriceRefusedError("day_mismatch")
    if active_licence_id(conn, owner, now) != licence_id:
        raise BjPriceRefusedError("licence_unavailable")
    if run["finished_at"] is None or raw["fetched_at"] is None:
        raise BjPriceRefusedError("capture_not_settled")
    if raw["fetched_at"] != run["finished_at"] or raw["fetched_at"] > now:
        raise BjPriceRefusedError("fetched_at_not_bound")
    if str(raw["status"]) != "200":
        raise BjPriceRefusedError("http_status_not_200")
    if raw["endpoint"] != BJ_ROUTE.format(code="{code}", adjust="n"):
        raise BjPriceRefusedError("endpoint_mismatch")
    expected = hashlib.sha256(f"{code}:{day.isoformat()}:{day.isoformat()}".encode()).hexdigest()
    if raw["params_hash"] != expected:
        raise BjPriceRefusedError("params_hash_mismatch")
    file_name, file_sha = stats.get("capture_file"), stats.get("captured_sha256")
    if not isinstance(file_name, str) or "/" in file_name or "\\" in file_name:
        raise BjPriceRefusedError("capture_evidence_missing")
    try:
        original = (Path(capture_dir) / file_name).read_bytes()
    except OSError:
        raise BjPriceRefusedError("captured_bytes_unreadable") from None
    if not isinstance(file_sha, str) or hashlib.sha256(original).hexdigest() != file_sha:
        raise BjPriceRefusedError("captured_bytes_hash_mismatch")
    try:
        original_body = json.loads(original, parse_float=Decimal)
    except (ValueError, UnicodeError, json.JSONDecodeError):
        raise BjPriceRefusedError("payload_not_list") from None
    row = _target_row(original_body, code, day)
    if not isinstance(raw["body"], list):
        raise BjPriceRefusedError("payload_not_list")
    mirrored = _target_row(raw["body"], code, day)
    open_, high, low, close, pre_close, suspended = _prices(row)
    if _prices(mirrored) != (open_, high, low, close, pre_close, suspended):
        raise BjPriceRefusedError("body_bytes_mismatch")
    if suspended:
        raise BjPriceRefusedError("suspended_has_no_price_only_bar")
    if open_ is None or high is None or low is None or close is None:
        raise BjPriceRefusedError("ohlc_inconsistent")
    if not low <= min(open_, close) <= max(open_, close) <= high:
        raise BjPriceRefusedError("ohlc_inconsistent")
    bar = DailyBar(code, day, "none", open_, high, low, close, pre_close,
                   None, None, False)
    evidence = {
        "code": code, "trade_date": day.isoformat(), "open": str(open_),
        "high": str(high), "low": str(low), "close": str(close),
        "pre_close": None if pre_close is None else str(pre_close),
        "volume": None, "amount": None,
        "volume_reason": "scale_unverified_null", "amount_reason": "unit_unverified_null",
        "fetched_at": raw["fetched_at"].isoformat(), "raw_payload_id": str(raw["id"]),
        "captured_sha256": file_sha, "params_hash": raw["params_hash"],
        "body_hash": raw["body_hash"], "formal_coverage_increased": False,
    }
    return bar, raw["fetched_at"], evidence


def upsert_bj_capture_price(
    conn: Connection, run_id: uuid.UUID, *, owner: uuid.UUID, licence_id: uuid.UUID,
    code: str, day: dt.date, capture_dir: Path | str, now: dt.datetime,
) -> tuple[dict[str, object], UpsertStats]:
    bar, received, evidence = verified_capture_price(
        conn, run_id, owner=owner, licence_id=licence_id, code=code, day=day,
        capture_dir=capture_dir, now=now,
    )
    written = upsert_daily_bars(
        conn, DailyBarsResult(bars=(bar,)), source="mairui", licence_id=licence_id,
        fetched_at=received, price_only=True,
    )
    return evidence, written
