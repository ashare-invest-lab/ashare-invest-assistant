"""Weekly SW industry evidence. Never project a present-day tree into older reports."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import re
import uuid
from typing import Any, NamedTuple

from sqlalchemy import Connection, inspect, select
from sqlalchemy.dialects.postgresql import insert

from app.db.tables.market import raw_payloads, trading_calendar
from app.db.tables.market import sw_l1_membership_snapshots as snapshots
from app.db.tables.ops import ingest_request_log
from app.marketdata.daily_snapshot import BEIJING, active_licence_id

TREE = "/hszg/list"
MEMBER = "/hszg/zg/{code}"
KIND = "mairui_sw_l1"
DATASET = "sw_l1_membership"
KEYS = {TREE: "mairui.sw_l1.tree", MEMBER: "mairui.sw_l1.member"}
INVALID = "sw_l1_proof_invalid"
CONFLICT = "sw_l1_conflict"
OPEN = dt.time(9, 30)
NODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
HASH = re.compile(r"[a-f0-9]{64}")


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def effective_from(conn: Connection, received: dt.datetime) -> dt.datetime:
    if received.utcoffset() is None:
        raise ValueError(INVALID)
    start = received.astimezone(BEIJING).date()
    c = trading_calendar.c
    rows = conn.execute(select(c.date, c.is_open).where(c.date >= start).order_by(c.date))
    for offset, (day, opened) in enumerate(rows):
        if (day - start).days != offset:
            break
        opening = dt.datetime.combine(day, OPEN, BEIJING)
        if opened and received < opening:
            return opening
    raise ValueError(INVALID)


def _text(value: object, *, node: bool = False) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(INVALID)
    if node and not NODE.fullmatch(value):
        raise ValueError(INVALID)
    if not value.isprintable() or len(value) > 128:
        raise ValueError(INVALID)
    return value


def decode(raw: bytes, endpoint: str, code: str) -> list[dict[str, Any]]:
    try:
        rows = json.loads(raw)
        json.dumps(rows, allow_nan=False, ensure_ascii=False).encode()
    except (RecursionError, OverflowError) as exc:
        raise ValueError(INVALID) from exc
    if not isinstance(rows, list) or (endpoint == TREE and not rows):
        raise ValueError(INVALID)
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(INVALID)
        key = _text(row.get("code"), node=True)
        if "isleaf" in row and (
            type(row["isleaf"]) not in (int, str) or str(row["isleaf"]) not in {"0", "1"}
        ):
            raise ValueError(INVALID)
        if endpoint == TREE:
            if key in seen:
                raise ValueError(INVALID)
            seen.add(key)
            _text(row.get("name"))
            if row.get("pcode") not in (None, ""):
                _text(row["pcode"], node=True)
        else:
            for field in ("dm", "zq", "stock_code"):
                if field in row and row[field] not in (code, code[:6]):
                    raise ValueError(INVALID)
            if "name" in row:
                _text(row["name"])
            if "pcode" in row:
                _text(row["pcode"], node=True)
    return rows


def resolve(
    tree: list[dict[str, Any]], members: list[dict[str, Any]]
) -> tuple[str | None, str | None, str | None]:
    nodes = {r["code"]: r for r in tree}
    groups: set[str] = set()
    for member in members:
        key = member["code"]
        node = nodes.get(key)
        if not node or any(member[k] != node.get(k) for k in ("pcode", "name") if k in member):
            return None, None, CONFLICT
        visited: set[str] = set()
        while True:
            if key in visited:
                return None, None, CONFLICT
            visited.add(key)
            parent = nodes[key].get("pcode")
            if parent == "swhy":
                if len(visited) > 2 or key == "swhy" or key.startswith("sw2_"):
                    return None, None, CONFLICT
                groups.add(key)
                break
            if not parent:
                if any(k.startswith("sw") for k in visited):
                    return None, None, CONFLICT
                break
            if parent not in nodes:
                return None, None, CONFLICT
            key = parent
    if len(groups) != 1:
        return None, None, CONFLICT
    industry = groups.pop()
    return industry, nodes[industry]["name"], None


def request(
    owner: uuid.UUID,
    licence: uuid.UUID,
    batch: uuid.UUID,
    revision: int,
    week: dt.date,
    code: str,
    receipt: str,
    proof: str,
) -> dict[str, Any]:
    return {
        "owner": str(owner),
        "licence": str(licence),
        "batch": str(batch),
        "revision": revision,
        "week": week.isoformat(),
        "code": code,
        "endpoint": MEMBER if code else TREE,
        "receipt": receipt,
        "v9_sha256": proof,
    }


class Packet(NamedTuple):
    rows: list[dict[str, Any]]
    body_hash: str
    requested: dt.datetime
    fetched: dt.datetime
    finished: dt.datetime
    authorization: tuple[str, str, dt.date]


def _packet(
    conn: Connection,
    raw_id: uuid.UUID,
    owner: uuid.UUID,
    licence: uuid.UUID,
    batch: uuid.UUID,
    revision: int,
    code: str,
    cutoff: dt.datetime,
) -> Packet:
    endpoint = MEMBER if code else TREE
    r, q = raw_payloads.c, ingest_request_log.c
    row = conn.execute(
        select(
            r.body, r.params_hash, r.body_hash, r.fetched_at, q.id, q.requested_at, q.finished_at
        )
        .join_from(raw_payloads, ingest_request_log, r.request_id == q.id)
        .where(
            r.id == raw_id,
            r.batch_id == batch,
            r.endpoint == endpoint,
            r.status == "ok",
            q.requester == KIND,
            q.dataset == DATASET,
            q.endpoint_key == KEYS[endpoint],
            q.symbols_count == int(bool(code)),
            q.licence_id == licence,
            q.status == "done",
            q.http_status == 200,
            q.dedup_key == r.params_hash,
            q.requested_at <= r.fetched_at,
            r.fetched_at <= q.finished_at,
            q.finished_at <= cutoff,
        )
        .limit(2)
    ).all()
    if len(row) != 1:
        raise ValueError(INVALID)
    packet = row[0]
    stamp = packet.requested_at.astimezone(BEIJING)
    info = packet.body["request"]
    receipt = str(uuid.UUID(str(info["receipt"])))
    proof = info["v9_sha256"]
    expected = request(owner, licence, batch, revision, stamp.date(), code, receipt, proof)
    if (
        stamp.weekday() != 5
        or (stamp.hour, stamp.minute) != (12, 0)
        or batch != uuid.uuid5(licence, f"{KIND}:{stamp.date()}")
        or type(info["revision"]) is not int
        or not HASH.fullmatch(proof)
        or packet.body["request_id"] != str(packet.id)
        or info != expected
        or digest(expected) != packet.params_hash
    ):
        raise ValueError(INVALID)
    raw = base64.b64decode(packet.body["content_base64"], validate=True)
    if hashlib.sha256(raw).hexdigest() != packet.body_hash:
        raise ValueError(INVALID)
    return Packet(
        decode(raw, endpoint, code),
        packet.body_hash,
        packet.requested_at,
        packet.fetched_at,
        packet.finished_at,
        (receipt, proof, stamp.date()),
    )


def projection(conn: Connection, binding: dict[str, Any], cutoff: dt.datetime) -> dict[str, Any]:
    common = (
        binding["user_id"],
        binding["source_licence_id"],
        binding["batch_id"],
        binding["revision"],
    )
    tree = _packet(conn, binding["tree_raw_payload_id"], *common, "", cutoff)
    member = _packet(conn, binding["member_raw_payload_id"], *common, binding["code"], cutoff)
    if tree.authorization != member.authorization or tree.finished > member.requested:
        raise ValueError(INVALID)
    industry, name, issue = resolve(tree.rows, member.rows)
    return {
        "fetched_at": member.fetched,
        "effective_from": effective_from(conn, member.fetched),
        "industry_code": industry,
        "industry_name": name,
        "issue": issue,
        "content_fingerprint": digest([tree.body_hash, member.body_hash]),
    }


def append(conn: Connection, binding: dict[str, Any], now: dt.datetime) -> bool:
    if active_licence_id(conn, binding["user_id"], now) != binding["source_licence_id"]:
        raise ValueError(INVALID)
    values = projection(conn, binding, now)
    return bool(
        conn.scalar(
            insert(snapshots)
            .values(**binding, **values, first_seen=now)
            .on_conflict_do_nothing()
            .returning(snapshots.c.id)
        )
    )


def observation(
    conn: Connection,
    owner: uuid.UUID,
    code: str,
    now: dt.datetime,
    cutoff: dt.datetime,
) -> dict[str, Any]:
    empty = {"value": None, "gap": "sw_l1_unavailable"}
    if conn.dialect.name != "postgresql" or not inspect(conn).has_table(
        snapshots.name, schema="market"
    ):
        return empty
    licence = active_licence_id(conn, owner, cutoff)
    if licence is None or active_licence_id(conn, owner, now) != licence:
        return empty
    c = snapshots.c
    row = (
        conn.execute(
            select(snapshots)
            .where(
                c.user_id == owner,
                c.code == code,
                c.source_licence_id == licence,
                c.first_seen <= cutoff,
                c.fetched_at <= cutoff,
                c.effective_from <= cutoff,
            )
            .order_by(c.effective_from.desc(), c.revision.desc(), c.first_seen.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    if row is None:
        # A receipt attesting V9 is required before treating missing membership
        # as a running producer gap. Never look at another owner's observations.
        if not conn.scalar(
            select(c.id)
            .where(c.user_id == owner, c.source_licence_id == licence, c.first_seen <= cutoff)
            .limit(1)
        ):
            return {"value": None, "gap": "sw_l1_v9_pending"}
        return empty
    try:
        checked = projection(conn, dict(row), row["first_seen"])
        if any(row[k] != v for k, v in checked.items()):
            raise ValueError(INVALID)
    except (KeyError, ValueError, TypeError, OverflowError):
        return {"value": None, "gap": INVALID}
    result = {
        "value": row["industry_code"],
        "name": row["industry_name"],
        "revision": row["revision"],
        "fingerprint": row["content_fingerprint"],
        "effective_from": row["effective_from"].astimezone(BEIJING).isoformat(),
        "first_seen": row["first_seen"].astimezone(BEIJING).isoformat(),
        "fetched_at": row["fetched_at"].astimezone(BEIJING).isoformat(),
    }
    if row["issue"]:
        result["gap"] = row["issue"]
    return result
