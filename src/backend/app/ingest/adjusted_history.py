"""Bounded, unscheduled historical HFQ and dividend collection via the shared egress."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import sleep
from typing import cast as tcast
from uuid import UUID, uuid4

from sqlalchemy import Text, cast, func, insert, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Engine

from app.bj_offline_volume import _decimal, _trade_date
from app.db.tables.horizon import horizon_input_versions
from app.db.tables.market import (
    daily_bars,
    ex_rights_events,
    raw_payloads,
    trading_calendar,
)
from app.features.horizon_adjust_factors import _register_version_at, horizon_hash_v1
from app.ingest import egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars import HALT, SH_SZ_CODE, history_query, parse_history
from app.ingest.daily_lists import STOP, DailyHaltError
from app.ingest.minute_bars_history import _sensitive_echo
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.adjusted_history import SHANGHAI
from app.marketdata.daily_bars import DailyBar, upsert_mairui_hfq_bar

HFQ = "/hsstock/history/{code}/d/b/"
JNFH = "/hscp/jnfh/{code}/"
_UNSENT_DEFERRALS = frozenset(
    {
        "higher_priority_pending",
        "shared_pause",
        "shared_rate_limited",
        "shared_limiter_unavailable",
    }
)


def history_pages(
    conn: Connection,
    earliest: date,
    latest: date,
    *,
    page_days: int = 250,
) -> Iterator[tuple[date, ...]]:
    """One stock per request. The provider's maximum page size remains unverified."""
    if earliest > latest or page_days < 1:
        raise ValueError("invalid historical interval")
    days = conn.scalars(
        select(trading_calendar.c.date)
        .where(
            trading_calendar.c.is_open,
            trading_calendar.c.date.between(earliest, latest),
        )
        .order_by(trading_calendar.c.date)
    )
    for page in days.partitions(page_days):
        yield tuple(page)


def _json(value: object) -> str:
    """Encode egress decimal JSON without changing numeric tokens into strings or floats."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("invalid upstream number")
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(map(_json, value)) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                json.dumps(k, ensure_ascii=False) + ":" + _json(value[k]) for k in sorted(value)
            )
            + "}"
        )
    return json.dumps(value, allow_nan=False, ensure_ascii=False)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class PageResult:
    received: int
    covered: int
    missing: tuple[date, ...] = ()
    deferred: tuple[date, ...] = ()


@dataclass(frozen=True)
class AdjustedHistorySource:
    engine: Engine
    core: IngestCore
    user_id: UUID
    licence_id: UUID
    credential: Callable[[], str]
    clock: Callable[[], datetime]
    stop: Path = STOP
    halt: Path = HALT
    wait: Callable[[float], None] = sleep

    def _request(self, path: str, query: str) -> tuple[egress.EgressResult, datetime, str]:
        with egress.single_egress(self.engine) as lease:
            secret = self.credential()
            if not secret:
                raise DailyHaltError("credential_unavailable")
            captured: list[object] = []
            result = egress.mairui_get(
                lease=lease,
                engine=self.engine,
                core=self.core,
                user_id=self.user_id,
                licence_id=self.licence_id,
                path=path,
                query=query,
                secret=secret,
                priority=Priority.P2,
                clock=self.clock,
                stop=self.stop,
                halt=self.halt,
                decimal=True,
                on_response=captured.append,
                persist_network_backoff=True,
            )
            seen = self.clock()
            if not result.status:
                raise DailyHaltError(f"adjusted_history_{result.signal.value}")
            body = _json(captured[-1] if captured else result.body)
            if _sensitive_echo(body, secret) != body:
                raise DailyHaltError("credential_echo_rejected")
        return result, seen, body

    def _fetch(self, endpoint: str, code: str, query: str) -> tuple[object, UUID, datetime]:
        if not SH_SZ_CODE.fullmatch(code):
            raise ValueError("expected a qualified SH/SZ code")
        path = endpoint.format(code=code if endpoint == HFQ else code[:6])
        while True:
            try:
                result, seen, body = self._request(path, query)
                break
            except egress.EgressDenied as exc:
                if exc.code not in _UNSENT_DEFERRALS:
                    raise
                # The lease has been released. Some operator/limiter gates provide no deadline.
                delay = (exc.until - self.clock()).total_seconds() if exc.until else 60.0
                self.wait(delay if delay > 0 else 1.0)
        with self.engine.begin() as conn:
            receipt = conn.execute(
                insert(raw_payloads)
                .values(
                    endpoint=endpoint,
                    params_hash=_digest(f"{self.licence_id}|{path}|{query}"),
                    fetched_at=seen,
                    status=str(result.status),
                    body_hash=_digest(body),
                    body=cast(cast(body, Text), JSONB),
                )
                .returning(raw_payloads.c.id)
            ).scalar_one()
        if result.signal != Signal.OK or result.status != 200:
            raise DailyHaltError(f"adjusted_history_{result.signal.value}")
        return result.body, receipt, seen

    def hfq(self, code: str, days: Sequence[date]) -> PageResult:
        """Collect one bounded page; explicitly return missing dates, including absent raw bars."""
        if not days or list(days) != sorted(set(days)):
            raise ValueError("expected sorted distinct open days")
        body, receipt, seen = self._fetch(HFQ, code, history_query(days[0], days[-1]))
        parsed = parse_history(code, days[0], days[-1], body)
        wanted = set(days)
        built = set()
        with self.engine.begin() as conn:
            _serialize_code(conn, code)
            for bar in parsed.bars:
                if bar.trade_date in wanted and _record_bar(
                    conn, bar, self.licence_id, receipt, seen
                ):
                    built.add(bar.trade_date)
            _sync_factors(
                conn, user_id=self.user_id, licence_id=self.licence_id, code=code, seen=seen
            )
        represented = {bar.trade_date for bar in parsed.bars}
        represented.update(gap.trade_date for gap in parsed.gaps if gap.trade_date is not None)
        return PageResult(len(wanted & represented), len(built), tuple(sorted(wanted - built)))

    def dividends(self, code: str) -> PageResult:
        body, receipt, seen = self._fetch(JNFH, code, "")
        if not isinstance(body, list):
            raise ValueError("invalid dividend payload")
        written = 0
        with self.engine.begin() as conn:
            _serialize_code(conn, code)
            for row in body:
                if not isinstance(row, dict):
                    raise ValueError("invalid dividend row")
                for key in ("code", "dm", "symbol", "secu_code", "security"):
                    identity = str(row.get(key, "")).strip().upper()
                    if identity and identity not in (code, code[:6], code.replace(".", "")):
                        raise ValueError("dividend identity mismatch")
                if row.get("line") != "实施" or row.get("cdate") in ("--", "", None):
                    continue
                announced = _trade_date(row.get("sdate"))
                ex_day = _trade_date(row["cdate"])
                give, change, send = (_decimal(row.get(k), k) for k in ("give", "change", "send"))
                if min(give, change, send) < 0:
                    raise ValueError("negative distribution")
                digest = _digest(f"mairui_jnfh|{self.licence_id}|{_json(row)}")
                event = (
                    pg_insert(ex_rights_events)
                    .values(
                        code=code,
                        ex_date=ex_day,
                        source="mairui_jnfh",
                        announced_on=announced,
                        source_licence_id=self.licence_id,
                        raw_payload_id=receipt,
                        cash_per_share=send / 10,
                        bonus_ratio=(give + change) / 10,
                        rights_price=0,
                        rights_ratio=0,
                        registered_at=seen,
                        snapshot_sha256=digest,
                    )
                    .on_conflict_do_nothing()
                    .returning(ex_rights_events.c.code)
                )
                if conn.scalar(event) is not None:
                    written += 1
            conn.execute(
                update(raw_payloads)
                .where(raw_payloads.c.id == receipt)
                .values(status="200:processed", pinned=written > 0)
            )
            _sync_factors(
                conn, user_id=self.user_id, licence_id=self.licence_id, code=code, seen=seen
            )
        return PageResult(len(body), written)

    def sync(
        self,
        code: str,
        earliest: date,
        latest: date,
        *,
        page_days: int = 250,
    ) -> Iterator[PageResult]:
        """An operator supplies either the authorized full range or a rolling repair window.

        A weekly M7 receipt counts only after successful processing. An empty successful list
        counts too. Missing HFQ dates remain explicit. No scheduler or second rate limiter.
        """
        with self.engine.connect() as conn:
            pages = tuple(history_pages(conn, earliest, latest, page_days=page_days))
        for index, days in enumerate(pages):
            result = self.hfq(code, days)
            if result.received < len(days):
                tail = tuple(day for page in pages[index + 1 :] for day in page)
                yield replace(result, deferred=tail)
                break
            yield result
        now = self.clock().astimezone(SHANGHAI)
        week = datetime.combine(
            now.date() - timedelta(days=now.weekday()), datetime.min.time(), tzinfo=SHANGHAI
        )
        params_hash = _digest(f"{self.licence_id}|{JNFH.format(code=code[:6])}|")
        with self.engine.connect() as conn:
            already_processed = conn.scalar(
                select(raw_payloads.c.id)
                .where(
                    raw_payloads.c.endpoint == JNFH,
                    raw_payloads.c.params_hash == params_hash,
                    raw_payloads.c.status == "200:processed",
                    raw_payloads.c.fetched_at.between(week, now),
                )
                .limit(1)
            )
        if already_processed is None:
            yield self.dividends(code)


def _pin(conn: Connection, receipt: UUID) -> None:
    conn.execute(update(raw_payloads).where(raw_payloads.c.id == receipt).values(pinned=True))


def _serialize_code(conn: Connection, code: str) -> None:
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("m2m7:" + code, 0))))


@dataclass(frozen=True)
class _FactorBar:
    code: str
    trade_date: date
    raw_close: Decimal
    hfq_close: Decimal


def _dependency_id(
    conn: Connection,
    *,
    user_id: UUID,
    licence_id: UUID,
    kind: str,
    source: str,
    code: str,
    data_date: date,
    source_key: str,
    source_version: str,
    payload: dict[str, object],
    first_seen_at: datetime,
    available_at: datetime,
) -> UUID:
    content_version = _digest(_json(payload))
    h = horizon_input_versions.c
    existing = conn.scalar(
        select(h.id).where(
            h.user_id == user_id,
            h.licence_id == licence_id,
            h.kind == kind,
            h.source == source,
            h.code == code,
            h.data_date == data_date,
            h.source_key == source_key,
            h.source_version == content_version,
        )
    )
    if existing is not None:
        return tcast(UUID, existing)
    values = {
        "user_id": user_id,
        "licence_id": licence_id,
        "kind": kind,
        "source": source,
        "scope": "per_licence",
        "code": code,
        "data_date": data_date,
        "source_key": source_key,
        "source_version": content_version,
        "transform_version": "identity-v1",
        "payload": payload,
        "first_seen_at": first_seen_at,
        "available_at": available_at,
        "computed_at": None,
        "dependency_ids": [],
    }
    values["version_hash"] = horizon_hash_v1(values)
    inserted = conn.scalar(
        pg_insert(horizon_input_versions)
        .values(**values, id=uuid4())
        .on_conflict_do_nothing()
        .returning(h.id)
    )
    if inserted is not None:
        return tcast(UUID, inserted)
    fallback = conn.scalar(
        select(h.id).where(
            h.user_id == user_id,
            h.licence_id == licence_id,
            h.kind == kind,
            h.source == source,
            h.code == code,
            h.data_date == data_date,
            h.source_key == source_key,
            h.version_hash == values["version_hash"],
        )
    )
    if fallback is None:
        raise ValueError("dependency insert lost")
    return tcast(UUID, fallback)


def _event_dependency(
    conn: Connection, *, user_id: UUID, licence_id: UUID, event: Mapping[str, object]
) -> tuple[UUID, str, datetime]:
    snapshot = str(event["snapshot_sha256"])
    announced = event["announced_on"]
    registered = event["registered_at"]
    if not isinstance(announced, date) or not isinstance(registered, datetime):
        raise ValueError("event announcement missing")
    available = datetime.combine(announced, datetime.min.time(), tzinfo=SHANGHAI)
    available = available.replace(hour=9, minute=30)
    first_seen = max(registered, available)
    dep = _dependency_id(
        conn,
        user_id=user_id,
        licence_id=licence_id,
        kind="ex_rights",
        source="mairui_jnfh",
        code=str(event["code"]),
        data_date=event["ex_date"],
        source_key=snapshot,
        source_version=snapshot,
        payload={
            "code": str(event["code"]),
            "snapshot_sha256": snapshot,
            "ex_date": str(event["ex_date"]),
            "cash_per_share": str(event["cash_per_share"]),
            "rights_price": str(event["rights_price"]),
            "bonus_ratio": str(event["bonus_ratio"]),
            "rights_ratio": str(event["rights_ratio"]),
        },
        first_seen_at=first_seen,
        available_at=first_seen,
    )
    return dep, snapshot, first_seen


def _sync_factors(
    conn: Connection, *, user_id: UUID, licence_id: UUID, code: str, seen: datetime
) -> None:
    event = (
        conn.execute(
            select(ex_rights_events)
            .where(
                ex_rights_events.c.code == code,
                ex_rights_events.c.source == "mairui_jnfh",
                ex_rights_events.c.source_licence_id == licence_id,
            )
            .order_by(ex_rights_events.c.registered_at.desc())
            .limit(1)
        )
        .mappings()
        .one_or_none()
    )
    if event is None:
        return
    event_id, snapshot, event_available = _event_dependency(
        conn, user_id=user_id, licence_id=licence_id, event=event
    )
    b = daily_bars.c
    rows = (
        conn.execute(
            select(b.code, b.trade_date, b.close, b.adj_type, b.fetched_at)
            .where(
                b.code == code,
                b.source == "mairui",
                b.source_licence_id == licence_id,
                b.adj_type.in_(("none", "hfq")),
            )
            .order_by(b.trade_date)
        )
        .mappings()
        .all()
    )
    by_day: dict[date, dict[str, Decimal | datetime | None]] = {}
    for row in rows:
        by_day.setdefault(row["trade_date"], {})[row["adj_type"]] = row["close"]
        by_day[row["trade_date"]]["fetched_at"] = row["fetched_at"]
    ordered_days = sorted(by_day)
    for index, day in enumerate(ordered_days):
        values = by_day[day]
        raw_close = values.get("none")
        hfq_close = values.get("hfq")
        if not isinstance(raw_close, Decimal) or not isinstance(hfq_close, Decimal):
            continue
        if raw_close <= 0 or hfq_close <= 0:
            continue
        prior_day = ordered_days[index - 1] if index else None
        if day >= event["ex_date"] and prior_day is None:
            continue
        factor = hfq_close / raw_close
        bar_dep = _dependency_id(
            conn,
            user_id=user_id,
            licence_id=licence_id,
            kind="daily_bar",
            source="mairui",
            code=code,
            data_date=day,
            source_key="none",
            source_version="hfq/raw.v1",
            payload={
                "code": code,
                "adj_type": "none",
                "trade_date": day.isoformat(),
                "close": str(raw_close),
            },
            first_seen_at=seen,
            available_at=seen,
        )
        bar_deps = [bar_dep]
        if prior_day is not None:
            prior_raw_close = by_day[prior_day].get("none")
            if not isinstance(prior_raw_close, Decimal):
                continue
            bar_deps.append(
                _dependency_id(
                    conn,
                    user_id=user_id,
                    licence_id=licence_id,
                    kind="daily_bar",
                    source="mairui",
                    code=code,
                    data_date=prior_day,
                    source_key="none",
                    source_version="hfq/raw.v1",
                    payload={
                        "code": code,
                        "adj_type": "none",
                        "trade_date": prior_day.isoformat(),
                        "close": str(prior_raw_close),
                    },
                    first_seen_at=seen,
                    available_at=seen,
                )
            )
        deps = sorted((event_id, *bar_deps))
        coverage_start = day if prior_day is None else min(prior_day, day)
        trade_dates = (
            [coverage_start.isoformat(), day.isoformat()] if prior_day else [day.isoformat()]
        )
        payload = {
            "transform_version": "hfq/raw.v1",
            "algo_audit": {"rule": "hfq_close/raw_close"},
            "integrity_audit": {"source": "mairui"},
            "coverage_start": coverage_start.isoformat(),
            "coverage_end": day.isoformat(),
            "trade_dates": sorted(set(trade_dates)),
            "factors": [{"date": day.isoformat(), "value": str(factor)}],
            "snapshot_sha256": snapshot,
            "persisted_receipt": snapshot,
            "issues": [],
        }
        h = horizon_input_versions.c
        latest = (
            conn.execute(
                select(h.id, h.payload, h.dependency_ids)
                .where(
                    h.user_id == user_id,
                    h.licence_id == licence_id,
                    h.kind == "adjust_factor",
                    h.source == "derived",
                    h.code == code,
                    h.data_date == day,
                    h.source_key == "hfq/raw.v1",
                )
                .order_by(h.first_seen_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        if (
            latest is not None
            and latest["payload"] == payload
            and sorted(latest["dependency_ids"]) == deps
        ):
            continue
        supersedes = None if latest is None else latest["id"]
        _register_version_at(
            conn,
            user_id=user_id,
            licence_id=licence_id,
            code=code,
            data_date=day,
            source_key="hfq/raw.v1",
            source_version=snapshot,
            transform_version="hfq/raw.v1",
            payload=payload,
            dependency_ids=deps,
            supersedes_id=supersedes,
            computed_at=max(seen, event_available),
        )


def _record_bar(
    conn: Connection, bar: DailyBar, licence: UUID, receipt: UUID, seen: datetime
) -> bool:
    raw, hfq = upsert_mairui_hfq_bar(conn, bar, licence=licence, seen=seen)
    if raw is None or raw <= 0 or hfq is None or hfq <= 0:
        return False
    _pin(conn, receipt)
    return True
