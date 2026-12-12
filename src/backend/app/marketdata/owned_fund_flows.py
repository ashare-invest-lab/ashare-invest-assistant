"""Owned stock flow receipts. Display finality does not imply replay availability."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from sqlalchemy import Connection, select

from app.db.tables.market import daily_bars
from app.ingest.fund_flow_raw import owned_receipts
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause

BANDS = ("td", "dd", "zd", "xd")
FIELDS = ("super_large_net", "large_net", "medium_net", "small_net")


def number(value: object) -> Decimal | None:
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        return None
    return n if n.is_finite() else None


@dataclass(frozen=True)
class Flow:
    received_at: dt.datetime
    final: bool
    amounts: tuple[Decimal | None, ...]
    sha256: str

    @property
    def nets(self) -> dict[str, Decimal | None]:
        return {
            key: buy - sell if buy is not None and sell is not None else None
            for key, buy, sell in zip(FIELDS, self.amounts[::2], self.amounts[1::2], strict=True)
        }

    @property
    def main(self) -> Decimal | None:
        nets = self.nets
        a, b = nets["super_large_net"], nets["large_net"]
        return a + b if a is not None and b is not None else None

    def available_at(self, following: dt.date) -> dt.datetime:
        return max(self.received_at, dt.datetime.combine(following, dt.time(9, 30), BEIJING))

    def display(self, day: dt.date, amount: Decimal | None) -> dict[str, Any]:
        with localcontext() as ctx:
            ctx.prec = 64
            main = self.main
            pct = None
            buys = self.amounts[::2]
            if (
                self.final
                and main is not None
                and amount is not None
                and amount > 0
                and all(x is not None and x >= 0 for x in buys)
                and sum(x for x in buys if x is not None) <= amount
            ):
                pct = (main * 100 / amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            values = {**self.nets, "main_net": main, "amount": amount, "main_net_pct": pct}
            return {
                "trade_date": str(day),
                "is_final": self.final,
                **{k: format(v, "f") if v is not None else None for k, v in values.items()},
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
    b = daily_bars.c
    bars = {
        r.trade_date: r
        for r in conn.execute(
            select(daily_bars).where(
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
        for row in json.loads(receipt.raw, parse_float=Decimal):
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
