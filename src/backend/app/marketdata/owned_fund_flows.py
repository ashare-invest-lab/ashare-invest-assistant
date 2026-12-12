"""Owned stock flow receipts. Display finality does not imply replay availability."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from sqlalchemy import Connection, select

from app.marketdata.daily_finality import BEIJING, effective_daily_bars, final_daily_bar_clause

ENDPOINT = "/hsstock/history/transaction/{code}/"
BANDS = ("td", "dd", "zd", "xd")
FIELDS = ("super_large_net", "large_net", "medium_net", "small_net")
PRIMARY_AMOUNT_KEYS = ("zmbtdcje", "zmbddcje", "zmstdcje", "zmsddcje")
OPTIONAL_AMOUNT_KEYS = ("zmbzdcje", "zmszdcje", "zmbxdcje", "zmsxdcje")
# Align input scale to numeric(20, 4) (<=4 decimals) while preserving existing 17-digit fixtures,
# and bound derived 20-day totals to prevent decimal.Overflow or huge fixed-point expansion.
MAX_AMOUNT_ADJUSTED = 16
MAX_DERIVED_ADJUSTED = 18
MAX_AMOUNT_SCALE = 4
MAX_DECIMAL_TEXT_LEN = 40


def parse_bounded_decimal(
    value: object,
    *,
    max_adjusted: int = MAX_AMOUNT_ADJUSTED,
    max_scale: int = MAX_AMOUNT_SCALE,
) -> Decimal | None:
    """Parse a finite Decimal strictly bounded in magnitude and fractional scale."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    if isinstance(value, Decimal):
        n = value
    elif isinstance(value, int):
        if abs(value) >= 10 ** (max_adjusted + 1):
            return None
        n = Decimal(value)
    else:
        text = str(value).strip()
        if not text or len(text) > MAX_DECIMAL_TEXT_LEN:
            return None
        try:
            n = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
    if not n.is_finite():
        return None
    exp = n.as_tuple().exponent
    if isinstance(exp, str) or exp < -max_scale or exp > max_adjusted:
        return None
    if n.is_zero():
        return Decimal(0)
    adjusted = n.adjusted()
    if adjusted < -max_scale or adjusted > max_adjusted:
        return None
    return n


def safe_sub(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    """Subtract two bounded input decimals without overflow."""
    left = parse_bounded_decimal(a)
    right = parse_bounded_decimal(b)
    if left is None or right is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 64
        return parse_bounded_decimal(left - right, max_adjusted=MAX_DERIVED_ADJUSTED)


def safe_add(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    """Add two bounded derived decimals without overflow."""
    left = parse_bounded_decimal(a, max_adjusted=MAX_DERIVED_ADJUSTED)
    right = parse_bounded_decimal(b, max_adjusted=MAX_DERIVED_ADJUSTED)
    if left is None or right is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 64
        return parse_bounded_decimal(left + right, max_adjusted=MAX_DERIVED_ADJUSTED)


def safe_main_net_pct(main: Decimal, amount: Decimal) -> Decimal | None:
    """Compute bounded 2-decimal main_net_pct without overflow."""
    bounded_main = parse_bounded_decimal(main, max_adjusted=MAX_DERIVED_ADJUSTED)
    bounded_amount = parse_bounded_decimal(amount)
    if bounded_main is None or bounded_amount is None or bounded_amount <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 64
        pct = (bounded_main * 100 / bounded_amount).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    return parse_bounded_decimal(pct, max_adjusted=MAX_DERIVED_ADJUSTED, max_scale=2)


def format_bounded(value: Decimal | None) -> str | None:
    """Format a bounded Decimal in fixed-point without huge expansion."""
    bounded = parse_bounded_decimal(value, max_adjusted=MAX_DERIVED_ADJUSTED)
    return format(bounded, "f") if bounded is not None else None


def number(value: object) -> Decimal | None:
    return parse_bounded_decimal(value)


@dataclass(frozen=True)
class Flow:
    received_at: dt.datetime
    final: bool
    amounts: tuple[Decimal | None, ...]
    sha256: str

    def _band_net(self, index: int) -> Decimal | None:
        return safe_sub(self.amounts[index * 2], self.amounts[index * 2 + 1])

    @property
    def nets(self) -> dict[str, Decimal | None]:
        return {key: self._band_net(idx) for idx, key in enumerate(FIELDS)}

    @property
    def main(self) -> Decimal | None:
        # Primary net depends solely on super_large and large; optional bands stay isolated.
        return safe_add(self._band_net(0), self._band_net(1))

    def available_at(self, following: dt.date) -> dt.datetime:
        return max(self.received_at, dt.datetime.combine(following, dt.time(9, 30), BEIJING))

    def display(self, day: dt.date, amount: Decimal | None) -> dict[str, Any]:
        main = self.main
        bounded_amount = number(amount)
        buys = tuple(number(x) for x in self.amounts[::2])
        pct = None
        if (
            self.final
            and main is not None
            and bounded_amount is not None
            and bounded_amount > 0
            and all(x is not None and x >= 0 for x in buys)
        ):
            buy_total: Decimal | None = Decimal(0)
            for x in buys:
                buy_total = safe_add(buy_total, x)
            if buy_total is not None and buy_total <= bounded_amount:
                pct = safe_main_net_pct(main, bounded_amount)
        values = {**self.nets, "main_net": main, "amount": bounded_amount, "main_net_pct": pct}
        return {
            "trade_date": str(day),
            "is_final": self.final,
            **{k: format_bounded(v) for k, v in values.items()},
        }


def load(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID,
    code: str,
    days: list[dt.date],
    cutoff: dt.datetime,
) -> tuple[dict[dt.date, Flow | None], dict[dt.date, Any]]:
    """Keep first equal final, newest provisional and irreversible conflict per visible day."""
    from app.ingest.fund_flow_raw import owned_receipts

    visible = effective_daily_bars(conn, cutoff)
    b = visible.c
    bars = {
        r.trade_date: r
        for r in conn.execute(
            select(visible).where(
                b.trade_date.in_(days),
                b.code == code,
                b.source == "mairui",
                b.adj_type == "none",
                b.source_licence_id == licence,
                b.fetched_at <= cutoff,
                final_daily_bar_clause(b.trade_date, b.fetched_at),
            )
        )
    }
    receipts = owned_receipts(conn, owner, licence, code, days[0], days[-1], cutoff)
    flows: dict[dt.date, Flow | None] = {}
    for receipt in sorted(receipts, key=lambda r: (r.received_at, r.sha256)):
        seen: set[dt.date] = set()
        for row in json.loads(receipt.raw, parse_float=str):
            stamp = dt.datetime.fromisoformat(row["t"])
            d = stamp.astimezone(BEIJING).date() if stamp.tzinfo else stamp.date()
            if d not in days or d > receipt.received_at.astimezone(BEIJING).date():
                continue
            values = tuple(number(row.get(f"zm{side}{band}cje")) for band in BANDS for side in "bs")
            final = receipt.received_at >= dt.datetime.combine(d, dt.time(15, 40), BEIJING)
            previous = flows.get(d)
            if d in seen or (previous and previous.final and previous.amounts != values):
                flows[d] = None
            elif d not in flows or (previous and not previous.final):
                flows[d] = Flow(receipt.received_at, final, values, receipt.sha256)
            seen.add(d)
    return flows, bars
