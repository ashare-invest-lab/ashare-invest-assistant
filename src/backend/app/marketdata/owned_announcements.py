"""Owned raw announcement receipts, public title projection and frozen F23 observation."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import itertools
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, inspect, select

from app.db.tables.market import raw_payloads, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import announcement_raw as source
from app.marketdata import f23_lexicon_v3 as rules
from app.marketdata.daily_snapshot import BEIJING, active_licence_id

OPEN = dt.time(9, 30)


@dataclass(frozen=True)
class Packet:
    target: dt.date
    fetched: dt.datetime
    finished: dt.datetime
    sha: str
    rows: list[dict[str, Any]]


def packets(
    conn: Connection, owner: uuid.UUID, code: str, now: dt.datetime, cutoff: dt.datetime
) -> list[Packet]:
    if conn.dialect.name != "postgresql" or not inspect(conn).has_table(
        "raw_payloads", schema="market"
    ):
        return []
    licence = active_licence_id(conn, owner, now)
    if licence is None or active_licence_id(conn, owner, cutoff) != licence:
        return []
    r, q = raw_payloads.c, ingest_request_log.c
    meta = r.body["request"]
    stmt = (
        select(
            r.body, r.params_hash, r.body_hash, r.fetched_at, q.finished_at, q.requested_at, q.id
        )
        .join_from(raw_payloads, ingest_request_log, r.request_id == q.id)
        .where(
            r.endpoint == source.ENDPOINT,
            r.status == "ok",
            q.dataset == source.DATASET,
            q.endpoint_key == source.KEY,
            q.requester == source.KIND,
            q.symbols_count == 1,
            q.status == "done",
            q.http_status == 200,
            q.licence_id == licence,
            q.dedup_key == r.params_hash,
            meta["owner"].astext == str(owner),
            meta["code"].astext == code,
            meta["licence_id"].astext == str(licence),
            q.requested_at <= r.fetched_at,
            r.fetched_at <= q.finished_at,
            q.finished_at <= cutoff,
        )
        .order_by(r.fetched_at, r.id)
    )
    result = []
    for row in conn.execute(stmt):
        try:
            request = row.body["request"]
            day, window = source.slot(conn, row.requested_at)
            end = row.requested_at.astimezone(BEIJING).date()
            expected = source.identity(owner, licence, code, day, window, end)
            if (
                row.body["request_id"] != str(row.id)
                or request != expected
                or source.digest(expected) != row.params_hash
            ):
                continue
            raw = base64.b64decode(row.body["content_base64"], validate=True)
            if hashlib.sha256(raw).hexdigest() != row.body_hash:
                continue
            items = source.decode(raw, code, end)
        except (ValueError, KeyError, TypeError):
            continue
        result.append(Packet(day, row.fetched_at, row.finished_at, row.body_hash, items))
    return result


def titles(receipts: list[Packet]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for receipt in receipts:
        for row in receipt.rows:
            stamp = source.published(row["t"])
            # A date-only row is displayed at the end of its disclosure date, never at midnight.
            when = (
                stamp
                if isinstance(stamp, dt.datetime)
                else dt.datetime.combine(stamp, dt.time.max, BEIJING)
            )
            link = row.get("nr") if isinstance(row.get("nr"), str) else None
            title = row["zt"].strip()
            identifier = source.digest({"t": when.isoformat(), "title": title, "url": link or ""})
            kind = str(row["lx"]) if row.get("lx") is not None else ""
            fmt = (row.get("gs") or "").lower()
            unique.setdefault(
                identifier,
                {
                    "id": identifier,
                    "published_at": when.isoformat(),
                    "title": title,
                    "category": "periodic_report" if kind == "1" else "other",
                    "category_raw": kind or None,
                    "level_raw": str(row["jb"]) if row.get("jb") is not None else None,
                    "url": link,
                    "url_host": None,
                    "file_format": fmt if fmt in {"pdf", "html"} else "other",
                    "first_seen_at": receipt.fetched.isoformat(),
                },
            )
    return list(unique.values())


def observation(
    conn: Connection, owner: uuid.UUID, code: str, day: dt.date, now: dt.datetime
) -> dict[str, Any]:
    cutoff = dt.datetime.combine(day, OPEN, BEIJING)
    basis: dict[str, Any] = {"cutoff": cutoff.isoformat(), "version": "v3", "count": None}
    if now < cutoff:
        return basis | {"gap": "announcement_before_open"}
    cal = trading_calendar.c
    days = list(
        conn.scalars(
            select(cal.date).where(cal.date <= day, cal.is_open).order_by(cal.date.desc()).limit(11)
        )
    )[::-1]
    if len(days) < 11 or days[-1] != day:
        return basis | {"gap": "announcement_calendar_incomplete"}
    start = days[-10]
    fresh = dt.datetime.combine(days[-2], dt.time(17, 45), BEIJING)
    receipts = [p for p in packets(conn, owner, code, now, cutoff) if p.fetched < cutoff]
    basis.update(start=start.isoformat(), fresh_from=fresh.isoformat())
    # D-10 evening and the next open morning both first become usable on
    # D-9. Require one complete collection per effective session, not an
    # old title or a single later page spanning a hole in first-seen history.
    lower = min(days[0], receipts[0].fetched.astimezone(BEIJING).date()) if receipts else days[0]
    calendar = conn.execute(
        select(cal.date, cal.is_open).where(cal.date.between(lower, day)).order_by(cal.date)
    ).all()
    if len(calendar) != (day - lower).days + 1:
        return basis | {"gap": "announcement_calendar_incomplete"}
    trading = [d.isoformat() for d, opened in calendar if opened]
    deadlines = {
        prev: dt.datetime.combine(current, OPEN, BEIJING)
        for prev, current in itertools.pairwise(days)
    }
    covered = set()
    for p in receipts:
        if len(p.rows) >= source.LIMIT and p.fetched >= dt.datetime.combine(days[0], OPEN, BEIJING):
            return basis | {"gap": "announcement_page_truncated"}
        if p.target in deadlines and p.finished < deadlines[p.target]:
            covered.add(p.target)
    if days[-2] not in covered:
        return basis | {"gap": "announcement_fresh_receipt_missing"}
    for target, deadline in deadlines.items():
        if target not in covered:
            return basis | {
                "gap": "announcement_window_incomplete",
                "missing_open": deadline.date().isoformat(),
            }
    first: dict[tuple[str, str, str], dict[str, Any]] = {}
    for p in receipts:
        for item in p.rows:
            t = source.published(item["t"])
            link = item.get("nr")
            nr = link.strip() if isinstance(link, str) else ""
            title = item["zt"].strip()
            first.setdefault(
                (item["t"], nr, title),
                {"nr": nr, "code": code, "title": title, "t": t, "seen": p.fetched},
            )
    visible = []
    for row in first.values():
        t = row["t"]
        same_or_later = t >= cutoff if isinstance(t, dt.datetime) else t >= day
        if same_or_later:
            continue
        # For an older publication its effective time cannot exceed the observed open.
        seen = row["seen"]
        if (t.date() if isinstance(t, dt.datetime) else t) < lower:
            t = seen
        row["available_from"] = rules.available_from(t, seen, trading)
        visible.append(row)
    basis.update(count=rules.count(visible, cutoff, trading), receipts=[p.sha for p in receipts])
    return basis
