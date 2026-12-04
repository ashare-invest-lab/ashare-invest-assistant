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
from app.marketdata.bj_price_write import BjPriceRefusedError, verified_capture_price
from app.marketdata.daily_bars_outbox import CallCap
from app.marketdata.daily_bars_recovery import BJ_HISTORY_STEP
from app.marketdata.daily_finality import final_at
from app.marketdata.owned_daily_read import OwnedDailyBarsReader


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
        stats = pipeline_runs.c.stats
        wrong = select(pipeline_runs.c.id).where(
            stats["call_cap"]["tag"].astext == tag,
            stats["listed_price_plan"].astext.is_distinct_from(self.digest),
        )
        if conn.scalar(select(wrong.exists())):
            raise bj.BjRefusedError("price_plan_tag_already_bound")

    def projected(
        self, grant: DailyBarsGrant, now: dt.datetime, *, suspended: bool
    ) -> Select[tuple[str]]:
        bar = daily_bars.c
        query = select(bar.code).where(
            bar.source == "mairui",
            bar.source_licence_id == grant.licence_id,
            bar.trade_date == self.day,
            bar.adj_type == "none",
            bar.is_suspended.is_(suspended),
            bar.fetched_at.between(final_at(self.day), now),
            bar.code.in_(self.codes),
        )
        if suspended:
            return query
        return query.where(*(bar[k].is_not(None) for k in ("open", "high", "low", "close")))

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
        *, pilot: str | None = None,
    ) -> None:
        code, day = pilot or self.codes[0], self.day
        if code not in self.codes:
            raise bj.BjRefusedError("price_plan_pilot_out_of_scope")
        stats = pipeline_runs.c.stats
        with engine.connect() as conn:
            ids = conn.scalars(
                select(pipeline_runs.c.id).where(
                    pipeline_runs.c.step == BJ_HISTORY_STEP,
                    stats["licence"].astext == str(grant.licence_id),
                    stats["code"].astext == code,
                    stats["adjust"].astext == "n",
                    stats["start"].astext == day.isoformat(),
                    stats["end"].astext == day.isoformat(),
                )
            ).all()
            if len(ids) != 1:
                raise bj.BjRefusedError("price_plan_pilot_not_settled")
            try:
                bar, received, _ = verified_capture_price(
                    conn,
                    ids[0],
                    owner=grant.user_id,
                    licence_id=grant.licence_id,
                    code=code,
                    day=day,
                    capture_dir=folder,
                    now=now,
                )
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
