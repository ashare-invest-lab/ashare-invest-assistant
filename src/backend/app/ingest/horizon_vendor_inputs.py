"""Persist and identify the raw materials used by the licensed adjustment producer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, NoReturn
from typing import cast as typed_cast
from uuid import UUID

from sqlalchemy import Connection, RowMapping, Text, cast, insert, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.tables.market import daily_bars, ex_rights_events, raw_payloads
from app.db.tables.realtime import pipeline_runs
from app.features import horizon_adjust_factors as af
from app.features.horizon_adjust_identity import (
    MAIRUI,
    event_key,
    lock_observation,
    observation_scope_key,
    version_intact,
)
from app.features.horizon_adjust_publication import decision_cutoff
from app.ingest import horizon_adjust_inputs as inputs
from app.ingest.adjusted_jnfh_package import (
    JNFH,
    ParsedJnfhEvent,
    encode_json,
    jnfh_params_hash,
    parse_jnfh_package,
    sha256_hex,
)
from app.ingest.daily_lists import DailyHaltError
from app.ingest.horizon_adjust_evidence import (
    DB_ENDPOINT,
    DB_RECEIPT_STEP,
    _not_implemented_in_window,
    _valid_hfq_rows,
    db_params_hash,
)
from app.marketdata.daily_bars import upsert_mairui_hfq_bar
from app.marketdata.daily_finality import effective_daily_bars, final_daily_bar_clause

raw = raw_payloads.c
bars = daily_bars.c
runs = pipeline_runs.c
TRANSFORM = "owned-mairui-jnfh-v1"
EVENT_TERMS = ("cash_per_share", "bonus_ratio", "rights_price", "rights_ratio")


@dataclass(frozen=True)
class VendorPackage:
    id: UUID
    fetched_at: datetime
    digest: str
    rows: list[dict[str, Any]]
    events: tuple[ParsedJnfhEvent, ...]

    @property
    def evidence(self) -> af.Payload:
        return {"package_sha256": self.digest, "jnfh_raw_payload_id": str(self.id)}


class VendorRefusedError(ValueError):
    """Stable reason code suitable for the batch ledger."""


def require(condition: object, reason: str) -> None:
    if not condition:
        raise VendorRefusedError(reason)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate_json_key")
        obj[key] = value
    return obj


def _nonfinite(_: str) -> NoReturn:
    raise ValueError("nonfinite_json_number")


def _decode(body: str | bytes) -> object:
    return json.loads(
        body, parse_float=Decimal, parse_constant=_nonfinite, object_pairs_hook=_unique
    )


def _pending(
    conn: Connection,
    endpoint: str,
    params_hash: str,
    body: bytes,
    fetched_at: datetime,
) -> tuple[UUID, object, str]:
    parsed = _decode(body)
    try:
        stored = conn.execute(
            insert(raw_payloads)
            .values(
                endpoint=endpoint,
                params_hash=params_hash,
                fetched_at=fetched_at,
                status="200:pending",
                body=cast(literal(encode_json(parsed), Text), JSONB),
            )
            .returning(raw.id, cast(raw.body, Text).label("body_text"))
        ).one()
    except UnicodeError as exc:
        raise ValueError("invalid_json_body") from exc
    canonical = _decode(stored.body_text)
    return stored.id, canonical, sha256_hex(encode_json(canonical))


def _processed(conn: Connection, ident: UUID, digest: str, *, pinned: bool = False) -> None:
    conn.execute(
        update(raw_payloads)
        .where(raw.id == ident, raw.status == "200:pending")
        .values(
            status="200:processed",
            body_hash=digest,
            pinned=True,
        )
    )


def _package(
    ident: UUID,
    code: str,
    licence: UUID,
    body: object,
    fetched_at: datetime,
) -> VendorPackage:
    digest, events = parse_jnfh_package(body, code=code, licence_id=licence)
    return VendorPackage(ident, fetched_at, digest, typed_cast(list[dict[str, Any]], body), events)


def current_package(
    conn: Connection,
    code: str,
    licence: UUID,
    anchor: date,
    seen: datetime,
) -> VendorPackage | None:
    lower = datetime.combine(anchor, datetime.min.time(), af.BEIJING).replace(hour=3, minute=30)
    row = conn.execute(
        select(
            raw.id,
            raw.fetched_at,
            raw.body_hash,
            cast(raw.body, Text).label("body_text"),
        )
        .where(
            raw.endpoint == JNFH,
            raw.params_hash == jnfh_params_hash(licence, code),
            raw.status == "200:processed",
            raw.fetched_at >= lower,
            raw.fetched_at <= seen,
            raw.fetched_at < decision_cutoff(anchor),
        )
        .order_by(raw.fetched_at.desc(), raw.id.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        return None
    try:
        body = _decode(row.body_text)
        require(sha256_hex(encode_json(body)) == row.body_hash, "mairui_jnfh_malformed")
        return _package(row.id, code, licence, body, row.fetched_at)
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise VendorRefusedError("mairui_jnfh_malformed") from exc


def _rights_heads(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    key: str,
) -> dict[date, RowMapping]:
    heads = af._heads(
        conn,
        user_id=owner,
        licence_id=licence,
        source=MAIRUI,
        scope="per_licence",
        code=code,
        kind="ex_rights",
        source_key=key,
    )
    require(all(r.branches == 1 and version_intact(r) for r in heads), "event_head_conflict")
    return {r.data_date: r for r in heads}


def _record_rights(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    pkg: VendorPackage,
    anchor: date,
    floor: date | None,
    now: datetime,
    key: str,
) -> dict[date, RowMapping]:
    heads = _rights_heads(conn, owner, licence, code, key)
    origins = ex_rights_events.c
    event_dates: set[date] = set()
    for event in pkg.events:
        event_dates.add(event.ex_date)
        origin_id = conn.scalar(
            select(origins.raw_payload_id).where(
                origins.code == code,
                origins.source == MAIRUI,
                origins.source_licence_id == licence,
                origins.ex_date == event.ex_date,
                origins.snapshot_sha256 == event.event_digest,
            )
        )
        require(isinstance(origin_id, UUID), "unverified_jnfh_dependency")
        value = {
            "code": code,
            "ex_date": event.ex_date.isoformat(),
            "announced_on": event.announced_on.isoformat(),
            "snapshot_sha256": key,
            "package_sha256": pkg.digest,
            "event_snapshot_sha256": event.event_digest,
            "raw_payload_id": str(origin_id),
            "package_receipt_id": str(pkg.id),
            **{field: str(getattr(event, field)) for field in EVENT_TERMS},
        }
        value["persisted_receipt"] = af.horizon_hash_v1(value)
        prior = heads.get(event.ex_date)
        if prior is None or prior.payload != value:
            seen = max(
                now,
                datetime.combine(
                    event.announced_on,
                    datetime.min.time(),
                    af.BEIJING,
                ).replace(hour=9, minute=30),
            )
            inputs._append(
                conn,
                owner=owner,
                licence=licence,
                kind="ex_rights",
                source=MAIRUI,
                code=code,
                day=event.ex_date,
                key=key,
                source_version=pkg.digest,
                transform=TRANSFORM,
                payload=value,
                now=seen,
                prior=prior,
            )
    if floor is not None:
        # A bad or undated row makes this package unsuitable as omission evidence.
        try:
            covers = not any(_not_implemented_in_window(row, floor, anchor) for row in pkg.rows)
        except (ValueError, TypeError):
            covers = False
        if covers:
            for event_day, old in sorted(heads.items()):
                if (
                    floor <= event_day <= anchor
                    and event_day not in event_dates
                    and old.payload.get("retracted") is not True
                ):
                    removed = old.payload | {
                        "retracted": True,
                        "package_sha256": pkg.digest,
                        "package_receipt_id": str(pkg.id),
                    }
                    removed["persisted_receipt"] = af.horizon_hash_v1(
                        {k: v for k, v in removed.items() if k != "persisted_receipt"}
                    )
                    inputs._append(
                        conn,
                        owner=owner,
                        licence=licence,
                        kind="ex_rights",
                        source=MAIRUI,
                        code=code,
                        day=event_day,
                        key=key,
                        source_version=pkg.digest,
                        transform=TRANSFORM,
                        payload=removed,
                        now=now,
                        prior=old,
                    )
    return _rights_heads(conn, owner, licence, code, key)


def register_package_observation(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    anchor: date,
    package: VendorPackage,
    floor: date | None,
    seen: datetime,
) -> dict[date, RowMapping]:
    """Keep the independent source observation and replacement facts with their raw receipt."""
    lock_observation(conn, owner, MAIRUI, code, licence)
    current = current_package(conn, code, licence, anchor, seen)
    require(current is not None and current.id == package.id, "snapshot_out_of_order")
    key = event_key(MAIRUI, code, licence)
    scope = observation_scope_key(owner, MAIRUI, code, licence)
    step = "daily_adjustment.jnfh_observation"
    evidence = package.evidence
    stats = {
        "scope_key": scope,
        "evidence": evidence,
        "persisted_receipt": af.horizon_hash_v1(evidence),
    }
    prior = (
        conn.execute(
            select(pipeline_runs)
            .where(
                runs.kind == "daily_batch",
                runs.status == "ok",
                runs.step == step,
                runs.stats["scope_key"].astext == scope,
            )
            .order_by(runs.started_at.desc(), runs.finished_at.desc(), runs.id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    if prior is not None:
        require(
            prior.started_at < package.fetched_at
            or (prior.started_at == package.fetched_at and prior.stats == stats),
            "snapshot_out_of_order",
        )
    heads = _record_rights(conn, owner, licence, code, package, anchor, floor, seen, key)
    if prior is None or prior.started_at < package.fetched_at:
        conn.execute(
            insert(pipeline_runs).values(
                kind="daily_batch",
                step=step,
                run_date=anchor,
                status="ok",
                started_at=package.fetched_at,
                finished_at=seen,
                stats=stats,
            )
        )
    return heads


def persist_jnfh(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    anchor: date,
    body: bytes,
    fetched_at: datetime,
    *,
    floor: date | None = None,
) -> VendorPackage:
    """Commit the canonical package and its immediate-FK children together."""
    lock_observation(conn, owner, MAIRUI, code, licence)
    written_at = af._persisted_at(conn)
    af._require_owned_close_scope(conn, owner, licence, code, anchor, written_at)
    earliest = datetime.combine(anchor, datetime.min.time(), af.BEIJING).replace(hour=3, minute=30)
    require(
        earliest <= fetched_at <= written_at < decision_cutoff(anchor), "derivation_outside_cutoff"
    )
    prior = current_package(conn, code, licence, anchor, written_at)
    with conn.begin_nested() as pending:
        try:
            ident, canonical, body_hash = _pending(
                conn,
                JNFH,
                jnfh_params_hash(licence, code),
                body,
                fetched_at,
            )
            pkg = _package(ident, code, licence, canonical, fetched_at)
        except (ValueError, TypeError, ArithmeticError) as exc:
            raise VendorRefusedError("mairui_jnfh_malformed") from exc
        if prior is not None:
            require(
                prior.fetched_at < fetched_at
                or (prior.fetched_at == fetched_at and prior.digest == pkg.digest),
                "snapshot_out_of_order",
            )
            if prior.fetched_at == fetched_at:
                pending.rollback()
                return prior
        for event in pkg.events:
            conn.execute(
                pg_insert(ex_rights_events)
                .values(
                    code=code,
                    ex_date=event.ex_date,
                    source=MAIRUI,
                    announced_on=event.announced_on,
                    source_licence_id=licence,
                    raw_payload_id=ident,
                    registered_at=written_at,
                    snapshot_sha256=event.event_digest,
                    **{key: getattr(event, key) for key in EVENT_TERMS},
                )
                .on_conflict_do_nothing()
            )
        _processed(conn, ident, body_hash, pinned=bool(pkg.events))
        register_package_observation(conn, owner, licence, code, anchor, pkg, floor, written_at)
    return pkg


def refuse_foreign_bars(
    conn: Connection,
    licence: UUID,
    code: str,
    days: tuple[date, ...],
) -> None:
    clash = conn.scalar(
        select(bars.code)
        .where(
            bars.code == code,
            bars.trade_date.in_(days),
            bars.adj_type.in_(("none", "hfq")),
            or_(
                bars.source.is_distinct_from("mairui"),
                bars.source_licence_id.is_distinct_from(licence),
            ),
        )
        .limit(1)
    )
    require(clash is None, "mairui_hfq_licence_conflict")


def hfq_rows(
    conn: Connection, licence: UUID, code: str, days: tuple[date, ...]
) -> dict[date, RowMapping]:
    refuse_foreign_bars(conn, licence, code, days)
    return {
        r.trade_date: r
        for r in conn.execute(
            select(daily_bars).where(
                bars.code == code,
                bars.trade_date.in_(days),
                bars.adj_type == "hfq",
                bars.source == "mairui",
                bars.source_licence_id == licence,
            )
        ).mappings()
    }


def require_unadjusted(
    conn: Connection,
    licence: UUID,
    code: str,
    days: tuple[date, ...],
    seen: datetime,
) -> None:
    refuse_foreign_bars(conn, licence, code, days)
    bars = effective_daily_bars(conn, seen).c
    final = set(
        conn.scalars(
            select(bars.trade_date).where(
                bars.code == code,
                bars.trade_date.in_(days),
                bars.adj_type == "none",
                bars.source == "mairui",
                bars.source_licence_id == licence,
                bars.is_suspended.is_(False),
                bars.close > 0,
                bars.fetched_at <= seen,
                final_daily_bar_clause(bars.trade_date, bars.fetched_at),
            )
        )
    )
    require(days[-1] in final, "reference_bar_required")
    require(final == set(days), "mairui_hfq_bars_incomplete")


def persist_hfq(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    anchor: date,
    start: date,
    body: bytes,
    fetched_at: datetime,
    *,
    reanchor: bool = False,
) -> bool:
    """Persist same-licence d/b data. Return False before changing a mismatched anchor."""
    lock_observation(conn, owner, MAIRUI, code, licence)
    now = af._persisted_at(conn)
    af._require_owned_close_scope(conn, owner, licence, code, anchor, now)
    require(fetched_at <= now < decision_cutoff(anchor), "derivation_outside_cutoff")
    old = hfq_rows(conn, licence, code, (start, anchor))
    with conn.begin_nested() as pending:
        try:
            ident, canonical, digest = _pending(
                conn,
                DB_ENDPOINT,
                db_params_hash(licence, code, start, anchor),
                body,
                fetched_at,
            )
            decoded = _valid_hfq_rows(code, start, anchor, canonical)
        except (DailyHaltError, ValueError, TypeError, ArithmeticError) as exc:
            raise VendorRefusedError("mairui_hfq_malformed") from exc
        require(decoded and anchor in decoded, "mairui_hfq_bars_incomplete")
        refuse_foreign_bars(conn, licence, code, tuple(decoded))
        prior, new = old.get(start), decoded.get(start)
        if (
            not reanchor
            and prior is not None
            and new is not None
            and prior.close != new.close
            and prior.fetched_at < fetched_at
        ):
            pending.rollback()
            return False
        for day in sorted(decoded):
            bar = decoded[day]
            require(not bar.is_suspended, "mairui_hfq_bars_incomplete")
            _, price = upsert_mairui_hfq_bar(conn, bar, licence=licence, seen=fetched_at)
            if price is None:
                refuse_foreign_bars(conn, licence, code, (day,))
                raise VendorRefusedError("mairui_hfq_bars_incomplete")
        _processed(conn, ident, digest)
        conn.execute(
            insert(pipeline_runs).values(
                kind="daily_batch",
                step=DB_RECEIPT_STEP,
                run_date=anchor,
                status="ok",
                started_at=fetched_at,
                finished_at=now,
                stats={
                    "owner": str(owner),
                    "licence": str(licence),
                    "code": code,
                    "st": start.isoformat(),
                    "et": anchor.isoformat(),
                    "receipt_id": str(ident),
                    "body_hash": digest,
                },
            )
        )
    return True
