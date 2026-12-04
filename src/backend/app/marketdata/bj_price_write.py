"""Write one settled BJ capture's four prices through the sole daily-bars writer."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Select, select

from app.bj_offline_volume import _is_suspended, _trade_date
from app.db.tables.market import daily_bars, raw_payloads
from app.db.tables.realtime import pipeline_runs
from app.ingest.daily_bars import BJ_ROUTE
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, UpsertStats, upsert_daily_bars
from app.marketdata.daily_bars_recovery import BJ_HISTORY_STEP
from app.marketdata.daily_finality import final_daily_bar_clause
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
    _check_identity(row, code)
    return row


def _check_identity(row: dict[str, Any], code: str) -> None:
    for key in ("code", "dm", "symbol", "secu_code", "security"):
        identity = str(row.get(key, "")).upper().replace(" ", "")
        if identity and identity not in (code, code[:6], code.replace(".", "")):
            raise BjPriceRefusedError("identity_mismatch")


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


def _verified_payload(
    conn: Connection,
    run_id: uuid.UUID,
    *,
    owner: uuid.UUID,
    licence_id: uuid.UUID,
    code: str,
    start: dt.date, end: dt.date, sessions: tuple[dt.date, ...] | None = None,
    capture_dir: Path | str,
    now: dt.datetime,
) -> tuple[object, object, dict[str, object], dt.datetime]:
    """Verify the original bytes and the same-licence, settled database mirror."""
    stats, raw, run = _capture_row(conn, run_id)
    if str(stats.get("licence")) != str(licence_id):
        raise BjPriceRefusedError("licence_mismatch")
    if stats.get("code") != code or stats.get("adjust") != "n":
        raise BjPriceRefusedError("code_or_adjust_mismatch")
    if stats.get("start") != start.isoformat() or stats.get("end") != end.isoformat():
        raise BjPriceRefusedError("day_mismatch")
    if sessions is not None and stats.get("price_sessions") != [str(day) for day in sessions]:
        raise BjPriceRefusedError("history_sessions_mismatch")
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
    expected = hashlib.sha256(f"{code}:{start.isoformat()}:{end.isoformat()}".encode()).hexdigest()
    if raw["params_hash"] != expected:
        raise BjPriceRefusedError("params_hash_mismatch")
    file_name, file_sha = stats.get("capture_file"), stats.get("captured_sha256")
    if sessions is not None and (file_name != f"{code}.n.{start}-{end}.bytes"
                                 or stats.get("reserved") != 1):
        raise BjPriceRefusedError("history_capture_binding_mismatch")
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
    return original_body, raw["body"], {
        "fetched_at": raw["fetched_at"].isoformat(), "raw_payload_id": str(raw["id"]),
        "captured_sha256": file_sha, "params_hash": raw["params_hash"],
        "body_hash": raw["body_hash"], "formal_coverage_increased": False,
    }, raw["fetched_at"]


def _checked_bar(
    code: str, day: dt.date, row: dict[str, Any], mirrored: dict[str, Any],
) -> DailyBar | None:
    open_, high, low, close, pre_close, suspended = _prices(row)
    if _prices(mirrored) != (open_, high, low, close, pre_close, suspended):
        raise BjPriceRefusedError("body_bytes_mismatch")
    if suspended:
        return None
    if open_ is None or high is None or low is None or close is None:
        raise BjPriceRefusedError("ohlc_inconsistent")
    if not low <= min(open_, close) <= max(open_, close) <= high:
        raise BjPriceRefusedError("ohlc_inconsistent")
    return DailyBar(code, day, "none", open_, high, low, close, pre_close,
                   None, None, False)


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
    body, mirror, evidence, received = _verified_payload(
        conn, run_id, owner=owner, licence_id=licence_id, code=code, start=day, end=day,
        capture_dir=capture_dir, now=now,
    )
    bar = _checked_bar(code, day, _target_row(body, code, day), _target_row(mirror, code, day))
    if bar is None:
        raise BjPriceRefusedError("suspended_has_no_price_only_bar")
    evidence.update({
        "code": code, "trade_date": day.isoformat(), "open": str(bar.open),
        "high": str(bar.high), "low": str(bar.low), "close": str(bar.close),
        "pre_close": None if bar.pre_close is None else str(bar.pre_close),
        "volume": None, "amount": None,
        "volume_reason": "scale_unverified_null", "amount_reason": "unit_unverified_null",
    })
    return bar, received, evidence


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

def _history_rows(
    body: object, code: str, days: tuple[dt.date, ...],
) -> dict[dt.date, dict[str, Any]]:
    if not isinstance(body, list):
        raise BjPriceRefusedError("payload_not_list")
    rows = {}
    for row in body:
        if not isinstance(row, dict):
            raise BjPriceRefusedError("payload_row_invalid")
        try:
            day = _trade_date(row.get("t"))
        except ValueError:
            raise BjPriceRefusedError("payload_day_invalid") from None
        if day not in days or day in rows:
            raise BjPriceRefusedError("history_day_outside_page_or_duplicate")
        _check_identity(row, code)
        for key in ("adjust", "adj_type", "fq"):
            if key in row and row[key] not in ("none", "n"):
                raise BjPriceRefusedError("code_or_adjust_mismatch")
        rows[day] = row
    return rows


def verified_history_prices(
    conn: Connection, run_id: uuid.UUID, *, owner: uuid.UUID, licence_id: uuid.UUID,
    code: str, days: tuple[dt.date, ...], capture_dir: Path, now: dt.datetime,
) -> tuple[dict[dt.date, DailyBar], dt.datetime]:
    """Use the exact requested sessions and one settled receipt for all returned prices."""
    body, mirror, _, received = _verified_payload(
        conn, run_id, owner=owner, licence_id=licence_id, code=code, start=days[0], end=days[-1],
        capture_dir=capture_dir, now=now, sessions=days,
    )
    original = _history_rows(body, code, days)
    mirrored = _history_rows(mirror, code, days)
    if original.keys() != mirrored.keys():
        raise BjPriceRefusedError("body_bytes_mismatch")
    bars = {}
    for day, row in original.items():
        bar = _checked_bar(code, day, row, mirrored[day])
        if bar is not None:
            bars[day] = bar
    return bars, received


def owned_bj_prices(licence_id: uuid.UUID, now: dt.datetime) -> Select[tuple[str, dt.date]]:
    bar = daily_bars.c
    return select(bar.code, bar.trade_date).where(
        bar.source == "mairui", bar.source_licence_id == licence_id,
        bar.adj_type == "none", bar.is_suspended.is_(False), bar.fetched_at <= now,
        *(bar[field].is_not(None) for field in ("open", "high", "low", "close")),
    )


def upsert_bj_history_prices(
    conn: Connection, run_id: uuid.UUID, *, owner: uuid.UUID, licence_id: uuid.UUID,
    code: str, days: tuple[dt.date, ...], capture_dir: Path, now: dt.datetime,
) -> tuple[int, int]:
    bars, received = verified_history_prices(
        conn, run_id, owner=owner, licence_id=licence_id, code=code, days=days,
        capture_dir=capture_dir, now=now,
    )
    written = upsert_daily_bars(
        conn, DailyBarsResult(bars=tuple(bars.values())), source="mairui", licence_id=licence_id,
        fetched_at=received, price_only=True,
    )
    # A shared primary key can be occupied by another source or licence. Re-read the
    # formal rows in this transaction and compare them to the original settled receipt.
    bar = daily_bars.c
    rows = conn.execute(owned_bj_prices(licence_id, now).where(
        bar.code == code, bar.trade_date.in_(tuple(bars)),
        final_daily_bar_clause(bar.trade_date, bar.fetched_at),
    ).add_columns(bar.open, bar.high, bar.low, bar.close))
    visible = 0
    for row in rows:
        expected = bars[row.trade_date]
        if (row.open, row.high, row.low, row.close) == (
            expected.open, expected.high, expected.low, expected.close
        ):
            visible += 1
    return written.inserted, len(days) - visible
