"""Normalize current security status and historical limit-price observations."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from app.ingest.daily_bars import history_query
from app.marketdata.daily_finality import BEIJING

type StatusSource = Literal["mairui", "mairui_stopprice"]

_INSTRUMENT_ENDPOINT = "/hsstock/instrument"
_STOPPRICE_ENDPOINT = "/hsstock/stopprice/history"
_CANONICAL_CODE = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")


@dataclass(frozen=True)
class StatusRequest:
    code: str
    source: StatusSource
    start: dt.date | None = None
    end: dt.date | None = None

    def __post_init__(self) -> None:
        if self.source not in {"mairui", "mairui_stopprice"}:
            raise ValueError("unknown security status source")
        if not _CANONICAL_CODE.fullmatch(self.code):
            raise ValueError("security status requires a canonical exchange code")
        if self.start is None and self.end is None:
            return
        if (
            self.source != "mairui_stopprice"
            or self.start is None
            or self.end is None
            or self.start > self.end
        ):
            raise ValueError("security status history requires a valid date range")

    @property
    def endpoint(self) -> str:
        return _INSTRUMENT_ENDPOINT if self.source == "mairui" else _STOPPRICE_ENDPOINT

    @property
    def path(self) -> str:
        return f"{self.endpoint}/{self.code}"

    @property
    def query(self) -> str:
        if self.start is None or self.end is None:
            return ""
        return history_query(self.start, self.end)


@dataclass(frozen=True)
class Observation:
    code: str
    trade_date: dt.date
    source: StatusSource
    first_seen_at: dt.datetime
    limit_up: Decimal | None
    limit_down: Decimal | None
    list_date: dt.date | None = None


def _date(value: object) -> dt.date:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}", value
    ):
        raise ValueError("invalid security status date")
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid security status date") from None


def _price(value: object) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str, float)):
        raise ValueError("invalid security limit price")
    try:
        price = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("invalid security limit price") from None
    if not price.is_finite() or price < 0:
        raise ValueError("invalid security limit price")
    # A zero provider field is not evidence of a valid executable limit price.
    return price if price > 0 else None


def parse_status(
    request: StatusRequest, body: object, *, first_seen_at: dt.datetime
) -> tuple[Observation, ...]:
    if first_seen_at.utcoffset() is None:
        raise ValueError("security status observation requires a time zone")
    day = first_seen_at.astimezone(BEIJING).date()
    if request.source == "mairui":
        if not isinstance(body, dict) or not {"od", "up", "dp"} & body.keys():
            raise ValueError("invalid current security status payload")
        raw_listing = body.get("od")
        listed = _date(raw_listing) if raw_listing is not None else None
        if listed is not None and listed > day:
            raise ValueError("security listing date follows observation day")
        return (
            Observation(
                request.code,
                day,
                request.source,
                first_seen_at,
                _price(body.get("up")),
                _price(body.get("dp")),
                listed,
            ),
        )
    if not isinstance(body, list):
        raise ValueError("invalid security limit history payload")
    observations: dict[dt.date, Observation] = {}
    for item in body:
        if not isinstance(item, dict) or not {"t", "h", "l"} <= item.keys():
            raise ValueError("invalid security limit history item")
        trade_date = _date(item["t"])
        if (
            trade_date > day
            or (request.start is not None and trade_date < request.start)
            or (request.end is not None and trade_date > request.end)
        ):
            raise ValueError("security limit history date outside request")
        observation = Observation(
            request.code,
            trade_date,
            request.source,
            first_seen_at,
            _price(item["h"]),
            _price(item["l"]),
        )
        if trade_date in observations and observations[trade_date] != observation:
            raise ValueError("conflicting security limit history rows")
        observations[trade_date] = observation
    return tuple(observations[key] for key in sorted(observations))
