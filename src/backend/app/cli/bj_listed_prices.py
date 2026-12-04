"""Single open-day BJ price plan, bound to the current native grant and listed pool."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Connection, Engine, Select, select

from app.db.tables.market import daily_bars
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars_bj as bj
from app.ingest.daily_bars import DailyBarsGrant, bj_history_path
from app.marketdata.bars_read import BarsQuery
from app.marketdata.bj_price_write import (
    BjPriceRefusedError,
    owned_bj_prices,
    verified_capture_price,
    verified_history_prices,
)
from app.marketdata.daily_bars_outbox import CallCap
from app.marketdata.daily_bars_recovery import BJ_HISTORY_STEP
from app.marketdata.daily_finality import final_daily_bar_clause
from app.marketdata.owned_daily_read import OwnedDailyBarsReader


def check_tag(conn: Connection, tag: str, digest: str) -> None:
    stats = pipeline_runs.c.stats
    wrong = select(pipeline_runs.c.id).where(
        stats["call_cap"]["tag"].astext == tag,
        stats["listed_price_plan"].astext.is_distinct_from(digest),
    )
    if conn.scalar(select(wrong.exists())):
        raise bj.BjRefusedError("price_plan_tag_already_bound")


def formal_prices(
    grant: DailyBarsGrant, now: dt.datetime, *, suspended: bool = False,
) -> Select[tuple[str, dt.date]]:
    bar = daily_bars.c
    final = final_daily_bar_clause(bar.trade_date, bar.fetched_at)
    if not suspended:
        return owned_bj_prices(grant.licence_id, now).where(final)
    return select(bar.code, bar.trade_date).where(
        bar.source == "mairui", bar.source_licence_id == grant.licence_id,
        bar.adj_type == "none", bar.is_suspended.is_(True), bar.fetched_at <= now, final,
    )


@dataclass(frozen=True)
class PricePlan:
    day: dt.date
    codes: tuple[str, ...]
    digest: str
    pool_digest: str
    tag: str

    @classmethod
    def read(
        cls, conn: Connection, days: tuple[dt.date, ...], grant: DailyBarsGrant, cap: CallCap
    ) -> PricePlan:
        if len(days) != 1:
            raise bj.BjRefusedError("price_plan_requires_open_day")
        plan = cls.listed(conn, days[0], grant, cap["tag"])
        if len(plan.codes) != cap["max_calls"]:
            raise bj.BjRefusedError("price_plan_listed_pool_or_budget_differs")
        return plan

    @classmethod
    def listed(cls, conn: Connection, day: dt.date, grant: DailyBarsGrant, tag: str) -> PricePlan:
        pool, unknown = bj.listed_bj_plan(conn, (day,))
        codes = tuple(sorted(code for code, dates in pool.items() if day in dates))
        if unknown or not codes:
            raise bj.BjRefusedError("price_plan_listed_pool_or_budget_differs")
        for code in codes:
            bj_history_path(code)
        pool_hash = hashlib.sha256(("\n".join(codes) + "\n").encode()).hexdigest()
        binding = (
            day.isoformat(),
            pool_hash,
            len(codes),
            tag,
            str(grant.user_id),
            str(grant.licence_id),
            str(grant.receipt_id),
            grant.digest,
        )
        digest = hashlib.sha256(json.dumps(binding, separators=(",", ":")).encode()).hexdigest()
        return cls(day, codes, digest, pool_hash, tag)

    def check_tag(self, conn: Connection, tag: str) -> None:
        check_tag(conn, tag, self.digest)

    def projected(
        self, grant: DailyBarsGrant, now: dt.datetime, *, suspended: bool
    ) -> Select[tuple[str]]:
        bar = daily_bars.c
        terminal = formal_prices(grant, now, suspended=suspended)
        return terminal.with_only_columns(bar.code).where(
            bar.trade_date == self.day, bar.code.in_(self.codes)
        )

    def priced(self, grant: DailyBarsGrant, now: dt.datetime) -> Select[tuple[str]]:
        return self.projected(grant, now, suspended=False)

    def remaining(self, conn: Connection, grant: DailyBarsGrant, now: dt.datetime) -> list[bj.Page]:
        attempted = bj.attempted_ranges(conn, grant.licence_id)
        formal = {row.code for row in conn.execute(self.priced(grant, now))}
        suspended = {row.code for row in conn.execute(self.projected(grant, now, suspended=True))}
        pages = [
            bj.Page(code, "n", (self.day,), self.day)
            for code in self.codes
            if code not in formal and code not in suspended
            and not any(a.includes(self.day) for a in attempted.get((code, "n"), ()))
        ]
        print(f"formal_prices={len(formal)}\nunattempted={len(pages)}")
        print(f"known_suspended={len(suspended)}")
        protected = len(self.codes) - len(formal) - len(suspended) - len(pages)
        print(f"protected_without_price={protected}")
        return pages

    def require_pilot(
        self, engine: Engine, grant: DailyBarsGrant, folder: Path, now: dt.datetime,
        *, pilot: str | None = None, retained: Path | None = None,
    ) -> None:
        code, day = pilot or self.codes[0], self.day
        if code not in self.codes:
            raise bj.BjRefusedError("price_plan_pilot_out_of_scope")
        stats = pipeline_runs.c.stats
        with engine.connect() as conn:
            receipts = conn.execute(
                select(pipeline_runs.c.id, stats["start"].astext, stats["end"].astext,
                       stats["price_sessions"]).where(
                    pipeline_runs.c.step == BJ_HISTORY_STEP,
                    stats["licence"].astext == str(grant.licence_id),
                    stats["code"].astext == code,
                    stats["adjust"].astext == "n",
                    stats["start"].astext <= day.isoformat(),
                    stats["end"].astext >= day.isoformat(),
                )
            ).all()
            if len(receipts) != 1:
                raise bj.BjRefusedError("price_plan_pilot_not_settled")
            run_id, start, end, sessions = receipts[0]
            try:
                first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
                name = f"{code}.n.{first}-{last}.bytes"
                if retained is not None and not (folder / name).exists():
                    folder = retained
                if sessions is None:
                    bar, received, _ = verified_capture_price(
                        conn, run_id, owner=grant.user_id, licence_id=grant.licence_id,
                        code=code, day=day, capture_dir=folder, now=now,
                    )
                else:
                    days = bj.open_days(conn, first, last)
                    if not 1 <= len(days) <= 20 or day not in days:
                        raise BjPriceRefusedError("history_sessions_mismatch")
                    bars, received = verified_history_prices(
                        conn, run_id, owner=grant.user_id, licence_id=grant.licence_id,
                        code=code, days=days, capture_dir=folder, now=now,
                    )
                    if day not in bars:
                        raise BjPriceRefusedError("history_pilot_day_missing")
                    bar = bars[day]
            except BjPriceRefusedError as exc:
                raise bj.BjRefusedError("price_plan_pilot_not_verified") from exc
        read = OwnedDailyBarsReader(engine).read(
            grant.user_id, code, BarsQuery("d", "none", day, day, None, 1)
        )
        rows = read["items"]
        if (
            len(rows) != 1
            or rows[0]["t"] != day.isoformat()
            or not rows[0]["is_final"]
            or not read["data_as_of"]
            or dt.datetime.fromisoformat(read["data_as_of"]) != received
            or any(Decimal(rows[0][k]) != getattr(bar, k) for k in ("open", "high", "low", "close"))
        ):
            raise bj.BjRefusedError("price_plan_pilot_not_visible")


@dataclass(frozen=True)
class HistoryPricePlan:
    """Bind the requested open sessions and eligible stock/days independently of prior attempts."""

    start: dt.date
    end: dt.date
    days: tuple[dt.date, ...]
    listed: dict[str, set[dt.date]]
    page_days: int
    digest: str

    @classmethod
    def read(cls, conn: Connection, start: dt.date, end: dt.date, grant: DailyBarsGrant,
             cap: CallCap, page_days: int) -> HistoryPricePlan:
        if not 1 <= page_days <= 20:
            raise bj.BjRefusedError("history_page_days_out_of_range")
        days = bj.open_days(conn, start, end)
        listed, unknown = bj.listed_bj_plan(conn, days)
        if not listed or unknown:
            raise bj.BjRefusedError("history_listing_unverified")
        for code in listed:
            bj_history_path(code)
        pool = [(code, sorted(dates)) for code, dates in sorted(listed.items())]
        binding = ("bj-history-prices-v1", start, end, days, pool, page_days, cap["tag"],
                   cap["max_calls"], grant.user_id, grant.licence_id,
                   grant.receipt_id, grant.digest)
        digest = hashlib.sha256(json.dumps(binding, default=str, separators=(",", ":")).encode())
        return cls(start, end, days, listed, page_days, digest.hexdigest())

    def remaining(self, conn: Connection, grant: DailyBarsGrant, now: dt.datetime) -> list[bj.Page]:
        bounds = (daily_bars.c.code.in_(tuple(self.listed)), daily_bars.c.trade_date.in_(self.days))
        covered = set(conn.execute(formal_prices(grant, now).where(*bounds)))
        suspended = set(conn.execute(formal_prices(grant, now, suspended=True).where(*bounds)))
        covered.update(suspended)
        print(f"known_suspended={len(suspended)}")
        attempted = bj.attempted_ranges(conn, grant.licence_id)
        pages = []
        protected = 0
        for code, dates in sorted(self.listed.items()):
            missing = {day for day in dates if (code, day) not in covered}
            eligible = {day for day in missing
                        if not any(a.includes(day) for a in attempted.get((code, "n"), ()))}
            protected += len(missing) - len(eligible)
            for page in bj.plan_pages(code, "n", self.days, eligible, self.page_days):
                # Unknown delivery protects this request only, not later unrequested pages.
                pages.append(bj.Page(code, "n", page.days, page.end))
        print(f"estimated_calls={len(pages)}\nunattempted_days={sum(len(p.days) for p in pages)}")
        print(f"protected_without_price={protected}")
        return pages

    def check_wire(self, conn: Connection, page: bj.Page, grant: DailyBarsGrant, cap: CallCap,
                   now: dt.datetime) -> None:
        if self != self.read(conn, self.start, self.end, grant, cap, self.page_days):
            raise bj.BjRefusedError("price_plan_changed")
        for suspended in (False, True):
            terminal = formal_prices(grant, now, suspended=suspended).where(
                daily_bars.c.code == page.code, daily_bars.c.trade_date.in_(page.days))
            if conn.scalar(select(terminal.exists())):
                raise bj.BjRefusedError("already_priced_before_wire")
