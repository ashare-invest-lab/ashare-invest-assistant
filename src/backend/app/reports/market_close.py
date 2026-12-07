"""Freeze one owned post-close quote observation. Never read market-wide daily bars."""

from __future__ import annotations

import datetime as dt
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import Connection, Row, func, null, select
from sqlalchemy.dialects.postgresql import insert

from app.aggregates.market_overview import (
    FULL_MARKET_ENDPOINT,
    Breadth,
    _decimal,
    _full_market_receipts,
    _quote_day,
    _tally,
)
from app.aggregates.models import MarketBasis, MarketSnapshotRecord
from app.db.tables.licences import user_data_licence_status
from app.db.tables.market import quotes_snapshot, securities, security_listing_status_history
from app.db.tables.ops import ingest_request_log
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.marketdata import daily_snapshot
from app.marketdata.daily_snapshot import BEIJING, report_bar_cutoff
from app.replay.baseline import manifest_hash
from app.reports.models import LateMarketObservation
from app.reports.service import canonical, covered


@dataclass(frozen=True)
class Observation:
    basis: MarketBasis
    count: int
    earliest: dt.datetime
    fetched: dt.datetime
    trading: int
    up: int | None
    flat: int | None
    down: int | None

    def summary(self) -> str:
        n = self.basis.eligible
        scope = f"本机沪深上市名单共 {n:,} 只" if n is not None else "本机沪深上市名单总数待核"
        at = self.earliest.astimezone(BEIJING)
        return (
            f"{scope}，已核实 {self.count:,} 只股票的麦蕊盘后报价。"
            f"最早报价时点为 {at.date()} {at.time()}（北京时间）。收盘价待正式日线确认。"
        )

    def trade_summary(self) -> str:
        if not self.trading:
            return f"已核价的 {self.count:,} 只股票均缺少可核实的成交方向。"
        return (
            f"盘后观察（沪深）：可证成交样本 {self.trading:,} 只，"
            f"上涨 {self.up:,} 只、平盘 {self.flat:,} 只、下跌 {self.down:,} 只。"
            f"另有 {self.count - self.trading:,} 只已核价股票缺少成交方向佐证。"
        )


def _pool(conn: Connection, day: dt.date, cutoff: dt.datetime) -> tuple[dict[str, str], bool]:
    """The current master cannot prove earlier membership after a late revision."""
    s, h = securities.c, security_listing_status_history.c
    rows = conn.execute(
        select(
            s.code,
            s.exchange,
            s.list_date,
            s.delist_date,
            s.listing_status,
            s.updated_at,
            s.master_as_of,
            h.listing_status.label("status"),
            h.valid_from,
            h.recorded_at,
        )
        .select_from(
            securities.outerjoin(
                security_listing_status_history,
                (h.code == s.code)
                & (h.valid_from <= day)
                & (h.valid_until.is_(None) | (h.valid_until > day)),
            )
        )
        .where(s.type == "stock", s.exchange.in_(("SH", "SZ")))
    )
    members: dict[str, str] = {}
    seen: set[str] = set()
    complete = True
    for row in rows:
        if row.code in seen:
            members.pop(row.code, None)
            complete = False
            continue
        seen.add(row.code)
        if (
            row.updated_at > cutoff
            or (row.master_as_of is not None and row.master_as_of > cutoff)
            or (row.recorded_at is not None and row.recorded_at > cutoff)
        ):
            complete = False
            continue
        if (row.list_date and row.list_date > day) or (row.delist_date and row.delist_date <= day):
            continue
        status = row.status if row.valid_from is not None else row.listing_status
        if status in ("delisted", "delisting_period"):
            continue
        # Absence from a list does not establish delisting.
        if status != "listed" or not row.code.endswith("." + row.exchange):
            complete = False
        else:
            members[row.code] = canonical(tuple(row))
    return members, complete


def _same_time(raw: str | None, stamp: dt.datetime) -> bool:
    if raw is None:
        return True  # The normalized timestamp is mandatory, the payload copy is optional.
    try:
        return dt.datetime.fromisoformat(raw) == stamp
    except ValueError:
        return False


def _receipt(
    conn: Connection, owner: uuid.UUID, licence: uuid.UUID, day: dt.date, cutoff: dt.datetime,
    *, for_archive: bool,
) -> Row[Any, Any, Any, Any, Any] | None:
    close = dt.datetime.combine(day, dt.time(15), BEIJING)
    if cutoff < close:
        return None
    r, v, u = ingest_request_log.c, user_data_licence_status.c, users.c
    query = (
        select(
            r.id, r.requested_at, r.finished_at, r.symbols_count,
            (
                r.dataset.is_not_distinct_from("quotes_snapshot")
                | v.paused_until.is_(None)
                | (v.paused_until <= r.requested_at)
            ).label("request_cooldown_cleared"),
        )
        .join(user_data_licence_status, v.id == r.licence_id)
        .join(users, u.id == v.user_id)
        .where(
            *_full_market_receipts(licence, day),
            r.requester == "market.close",
            r.status == "done",
            r.http_status == 200,
            r.requested_at >= close,
            r.finished_at >= r.requested_at,
            r.finished_at <= cutoff,
            u.id == owner,
            u.status == "approved",
            u.deleted_at.is_(None),
            u.created_at <= r.requested_at,
            v.provider == "mairui",
            v.created_at <= r.requested_at,
        )
        .limit(2)
    )
    if for_archive:
        query = query.where(
            u.reviewed_at.is_(None) | (u.reviewed_at <= r.requested_at),
            v.status_changed_at <= r.requested_at,
        )
    else:
        query = query.where(r.dataset == "quotes_snapshot")
    receipts = conn.execute(query).all()
    # The endpoint admits one close per day. Never combine conflicting completions.
    if len(receipts) != 1 or not covered(conn, day):
        return None
    receipt = receipts[0]
    # The current collector checks the licence before sending and before
    # completing the batch. A later pause end cannot date an earlier pause.
    # Older receipts still need the original request-time check.
    if for_archive and not receipt.request_cooldown_cleared:
        return None
    return receipt


def _verified_quotes(
    conn: Connection, licence: uuid.UUID, day: dt.date, batch: Row[Any, Any, Any, Any, Any],
) -> dict[str, Row[*tuple[Any, ...]]]:
    close = dt.datetime.combine(day, dt.time(15), BEIJING)
    q = quotes_snapshot.c
    rows = conn.execute(
        select(
            q.code,
            q.row_id,
            q.price,
            q.ts,
            q.fetched_at,
            q.is_suspended,
            q.payload["dm"].astext.label("symbol"),
            q.payload["t"].astext.label("at"),
            q.payload["p"].astext.label("quoted"),
            q.pct_change,
            q.volume,
            q.amount,
            # This observation claims no limit-up/down facts.
            null().label("limit_up"),
            null().label("limit_down"),
            func.jsonb_build_object(
                "endpoint", q.payload["endpoint"],
                "shares_per_unit", q.payload["shares_per_unit"],
                "is_suspended", q.payload["is_suspended"],
            ).label("payload"),
        ).where(
            _quote_day(licence, day),
            q.batch_id == batch.id,
            q.payload["endpoint"].astext == FULL_MARKET_ENDPOINT,
            q.ts >= close,
            q.ts <= q.fetched_at,
            q.fetched_at >= batch.requested_at,
            q.fetched_at <= batch.finished_at,
        )
    ).all()
    frequencies = Counter(row.code for row in rows)
    return {
        row.code: row
        for row in rows
        if frequencies[row.code] == 1
        and row.is_suspended is not True
        and row.price is not None
        and row.price.is_finite()
        and row.price > 0
        and row.symbol in (None, row.code)
        and (row.quoted is None or _decimal(row.quoted) == row.price)
        and _same_time(row.at, row.ts)
    }


def late_observation(
    conn: Connection, owner: uuid.UUID, day: dt.date, generated_at: dt.datetime, now: dt.datetime,
) -> LateMarketObservation | None:
    licence = daily_snapshot.active_licence_id(conn, owner, now)
    if licence is None:
        return None
    batch = _receipt(conn, owner, licence, day, now, for_archive=False)
    if batch is None or batch.finished_at <= report_bar_cutoff(day, generated_at):
        return None
    # The close collector records the number of listed SH/SZ/BJ stocks it
    # requested, before it sees the reply. Retain that historical denominator.
    used = _verified_quotes(conn, licence, day, batch)
    if not used or not batch.symbols_count or len(used) > batch.symbols_count:
        return None
    received = max(row.fetched_at for row in used.values())
    # The original collector timestamps the batch once and rejects a reply
    # received on another Shanghai date. The commit may finish later.
    if received.astimezone(BEIJING).date() != day:
        return None
    tally = _tally(list(used.values()), close=False, full_market=True, complete=False)
    breadth = cast(Breadth, tally.breadth)
    return LateMarketObservation(
        trade_date=day, source=FULL_MARKET_ENDPOINT, scope="沪深京上市股票",
        first_quote_at=min(row.ts for row in used.values()),
        last_quote_at=max(row.ts for row in used.values()),
        fetched_at=received, finished_at=batch.finished_at,
        requested=batch.symbols_count, observed=len(used), trading=tally.direction_count,
        up=breadth.up, flat=breadth.flat, down=breadth.down,
    )


def freeze(
    conn: Connection, owner: uuid.UUID, day: dt.date, now: dt.datetime
) -> Observation | None:
    cutoff = report_bar_cutoff(day, now)
    licence = daily_snapshot.active_licence_id(conn, owner, now)
    if licence is None:
        return None
    batch = _receipt(conn, owner, licence, day, cutoff, for_archive=True)
    if batch is None:
        return None
    pool, complete = _pool(conn, day, cutoff)
    used = {code: row for code, row in _verified_quotes(conn, licence, day, batch).items()
            if code in pool}
    if not used or daily_snapshot.active_licence_id(conn, owner, now) != licence:
        return None
    earliest = min(row.ts for row in used.values())
    fetched = max(row.fetched_at for row in used.values())
    tally = _tally(list(used.values()), close=False, full_market=True, complete=False)
    # With positive quote rows the market reader always returns a Breadth, even
    # when every direction is unknown. Freeze only the verified sample counts.
    breadth = cast(Breadth, tally.breadth)
    verified_trading = tally.direction_count
    members_hash = manifest_hash(pool)
    quotes_hash = manifest_hash({code: canonical(tuple(row)) for code, row in used.items()})
    sid = uuid.uuid5(
        uuid.NAMESPACE_URL,
        canonical(
            [
                "report-close-quotes-v2",
                owner,
                licence,
                day,
                (batch.id, batch.requested_at, batch.finished_at),
                members_hash,
                complete,
                quotes_hash,
            ]
        ),
    )
    basis = MarketBasis(
        snapshot_id=sid,
        observed_date=day,
        source=FULL_MARKET_ENDPOINT,
        # Neither an intraday batch nor the official close. These are quote counts.
        eligible=len(pool) if complete else None,
        observed=len(used) if complete else None,
        trading=verified_trading if complete and verified_trading else None,
        missing=len(pool) - len(used) if complete else None,
    )
    items = MarketSnapshotRecord(
        snapshot_id=sid,
        user_id=owner,
        licence_id=licence,
        batch_id=batch.id,
        source_as_of=earliest,
        fetched_at=fetched,
        basis=basis,
        eligibility_evidence=[
            {
                "schema": "report-close-quotes-v2",
                "pool_sha256": members_hash,
                "quotes_sha256": quotes_hash,
                "positive_quotes": len(used),
                "trade_sample": {
                    "verified": verified_trading,
                    "up": breadth.up,
                    "flat": breadth.flat,
                    "down": breadth.down,
                    "quoted_without_direction": len(used) - verified_trading,
                },
                "requested_at": batch.requested_at.isoformat(),
                "finished_at": batch.finished_at.isoformat(),
            }
        ],
    ).model_dump(mode="json")
    digest = manifest_hash(items)
    s = data_snapshots.c
    conn.execute(
        insert(data_snapshots)
        .values(
            id=sid,
            user_id=owner,
            licence_id=licence,
            purpose="report",
            created_at=now,
            hash=digest,
            items=items,
        )
        .on_conflict_do_nothing(index_elements=[s.id])
    )
    stored = conn.execute(
        select(s.hash, s["items"]).where(
            s.id == sid,
            s.user_id == owner,
            s.licence_id == licence,
            s.purpose == "report",
            s.created_at <= now,
        )
    ).one_or_none()
    if stored is None or stored.hash != digest or stored.items != items:
        raise ValueError("report_market_snapshot_conflict")
    return Observation(
        basis, len(used), earliest, fetched,
        verified_trading, breadth.up, breadth.flat, breadth.down,
    )
