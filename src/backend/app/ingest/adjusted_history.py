"""Bounded, unscheduled historical HFQ and dividend collection via the shared egress."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import Text, cast, func, insert, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection, Engine

from app.bj_offline_volume import _decimal, _trade_date
from app.db.tables.market import (
    adj_factor_versions,
    adj_factors,
    daily_bars,
    ex_rights_events,
    raw_payloads,
    trading_calendar,
)
from app.ingest import egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars import HALT, SH_SZ_CODE, history_query, parse_history
from app.ingest.daily_lists import STOP, DailyHaltError
from app.ingest.minute_bars_history import _sensitive_echo
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.adjusted_history import SHANGHAI
from app.marketdata.daily_bars import DailyBar

HFQ = "/hsstock/history/{code}/d/b/"
JNFH = "/hscp/jnfh/{code}/"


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

    def _fetch(self, endpoint: str, code: str, query: str) -> tuple[object, UUID, datetime]:
        if not SH_SZ_CODE.fullmatch(code):
            raise ValueError("expected a qualified SH/SZ code")
        path = endpoint.format(code=code if endpoint == HFQ else code[:6])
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


def _record_bar(
    conn: Connection, bar: DailyBar, licence: UUID, receipt: UUID, seen: datetime
) -> bool:
    b = daily_bars.c
    key = (b.code == bar.code) & (b.trade_date == bar.trade_date)
    unadjusted = conn.execute(
        select(b.close, b.source_licence_id, b.fetched_at)
        .where(key, b.adj_type == "none", b.source == "mairui")
        .with_for_update()
    ).one_or_none()
    if unadjusted and unadjusted.source_licence_id != licence:
        return False
    latest = conn.execute(
        select(b.source_licence_id, b.fetched_at).where(key, b.adj_type == "hfq").with_for_update()
    ).one_or_none()
    if latest and (
        latest.fetched_at > seen or (latest.source_licence_id != licence and unadjusted is None)
    ):
        return False
    fields = dict(
        asdict(bar), adj_type="hfq", fetched_at=seen, source="mairui", source_licence_id=licence
    )
    keys = ("code", "trade_date", "adj_type")
    hfq = conn.execute(
        pg_insert(daily_bars)
        .values(fields)
        .on_conflict_do_update(
            index_elements=list(keys), set_={k: v for k, v in fields.items() if k not in keys}
        )
        .returning(b.close)
    ).scalar_one()
    raw = unadjusted.close if unadjusted and unadjusted.fetched_at <= seen else None
    if raw is None or raw <= 0 or hfq is None or hfq <= 0:
        return False
    values = {
        "code": bar.code,
        "trade_date": bar.trade_date,
        "source": "mairui",
        "source_licence_id": licence,
        "first_seen_at": seen,
        "raw_close": raw,
        "hfq_close": hfq,
        "factor": hfq / raw,
        "calc_version": "hfq/raw.v1",
        "raw_payload_id": receipt,
    }
    a = adj_factors.c
    current = (
        conn.execute(
            select(adj_factors).where(
                a.code == bar.code,
                a.trade_date == bar.trade_date,
                a.source == "mairui",
            )
        )
        .mappings()
        .one_or_none()
    )
    if (
        current
        and current.source_licence_id == licence
        and current.hfq_close == hfq
        and current.raw_close == raw
    ):
        return True
    conn.execute(insert(adj_factor_versions).values(values))
    factor_key = ("code", "trade_date", "source")
    conn.execute(
        pg_insert(adj_factors)
        .values(values)
        .on_conflict_do_update(
            index_elements=list(factor_key),
            set_={k: v for k, v in values.items() if k not in factor_key},
        )
    )
    _pin(conn, receipt)
    return True
