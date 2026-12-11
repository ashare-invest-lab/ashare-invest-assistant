"""C1 with fictional versions, receipts and bars in a disposable local PG database."""

# ruff: noqa: F811 - pytest fixture injection

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from app.db.tables.market import daily_bars, ex_rights_events, raw_payloads
from app.db.tables.realtime import pipeline_runs
from app.db.tables.reviews import data_snapshots
from app.features import horizon_adjust_factors as af
from app.features import horizon_adjust_publication as publication
from app.features.horizon_adjust_identity import (
    MAIRUI,
    TDX,
    event_key,
    observation_scope_key,
)
from app.features.horizon_zero_events import attestation_digest, zero_events
from app.ingest import gbbq
from app.ingest import horizon_adjust_inputs as inputs
from app.ingest.adjusted_jnfh_package import (
    JNFH,
    encode_json,
    jnfh_params_hash,
    parse_jnfh_package,
    sha256_hex,
)
from app.ingest.horizon_adjust_evidence import DB_ENDPOINT, db_params_hash
from app.marketdata import daily_snapshot as owned
from app.reports import adjustments
from sqlalchemy import Connection, Engine, RowMapping, func, insert, select, update
from sqlalchemy.exc import DBAPIError

from tests.backend.unit.test_daily_adjustment_s1_pg import (
    CODE,
    D1,
    D2,
    LICENCE,
    OWNER,
    RIGHT_DAY,
    framed,
    pg_world,  # noqa: F401 - pytest fixture
    record,
    snapshot,
    stamp,
    world,  # noqa: F401 - pytest fixture
)

PREV = D1 - timedelta(days=1)
DAYS = (D1, D2)
CLOCK = stamp(D2)
TYPE = "owned-s2-fixture"
c = af.versions.c


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), af.BEIJING)


def _raw(
    conn: Connection,
    endpoint: str,
    params_hash: str,
    body: list[dict[str, Any]],
    fetched_at: datetime,
) -> UUID:
    return conn.execute(
        insert(raw_payloads)
        .values(
            endpoint=endpoint,
            params_hash=params_hash,
            body=body,
            fetched_at=fetched_at,
            body_hash=sha256_hex(encode_json(body)),
            status="200:processed",
        )
        .returning(raw_payloads.c.id)
    ).scalar_one()


def _source_payload(source: str, evidence: af.Payload, attestation: af.Payload) -> af.Payload:
    source_fields = (
        {
            key: evidence[key]
            for key in (
                "package_sha256",
                "jnfh_raw_payload_id",
                "hfq_span_sha256",
                "reconciled_days",
            )
        }
        if source == MAIRUI
        else {
            "snapshot_sha256": evidence["gbbq_snapshot_sha256"],
            "receipt_id": af.horizon_hash_v1(evidence),
            "declared_records": evidence["declared_records"],
        }
    )
    audit = {
        "evidence": evidence,
        "source_attestation": attestation,
        "source_receipt": af.horizon_hash_v1(evidence),
    }
    if source == MAIRUI:
        audit["publication_policy"] = publication.PUBLICATION_POLICY
    return {
        "coverage_start": D1.isoformat(),
        "coverage_end": D2.isoformat(),
        "factors": [{"date": day.isoformat(), "value": "1"} for day in DAYS],
        "trade_dates": [day.isoformat() for day in DAYS],
        "issues": [],
        "snapshot_sha256": event_key(source, CODE, LICENCE if source == MAIRUI else None),
        "transform_version": TYPE,
        "algo_audit": {"fixture": True},
        "integrity_audit": audit,
        "zero_events": True,
        "basis": "zero_events",
        "zero_events_source": {
            "source": source,
            "records_verified": True,
            **source_fields,
        },
    }


def _tdx_payload() -> af.Payload:
    evidence = {
        "gbbq_snapshot_sha256": "a" * 64,
        "declared_records": 0,
        "bytes": 4,
        "decoder_version": "gbbq-bare-v1",
        "obtained_at": _iso(stamp(D2, 16)),
    }
    attestation = {
        "basis": "client_corroboration",
        "trade_date": D2.isoformat(),
        "file_mtime": _iso(stamp(D2, 1)),
        "receipt_generated_at": _iso(stamp(D2, 14)),
        "attestation_sha256": "b" * 64,
    }
    return _source_payload(TDX, evidence, attestation)


def _mairui_payload(conn: Connection, *, scenario: str = "valid") -> af.Payload:
    j_at = _at(D2, 4)
    jnfh_rows = []
    if scenario == "jnfh_event":
        jnfh_rows = [
            {
                "sdate": str(D1),
                "cdate": str(D2),
                "give": "0",
                "change": "0",
                "send": "1",
                "line": "实施",
            }
        ]
    pkg_hash, _ = parse_jnfh_package(jnfh_rows, code=CODE, licence_id=LICENCE)
    jnfh_id = _raw(conn, JNFH, jnfh_params_hash(LICENCE, CODE), jnfh_rows, j_at)
    db_at = stamp(D2, 16)
    dates = DAYS if scenario == "omit_prev" else (PREV, *DAYS)
    db_prices = [(day, "39" if scenario == "ratio" and day == PREV else "40") for day in dates]
    body = [
        {
            "t": day.isoformat(),
            "dm": "999992.SH" if scenario == "wrong_code" else CODE,
            "o": price,
            "h": price,
            "l": price,
            "c": price,
            "pc": None,
            "v": "1",
            "a": "100",
            "sf": 0,
        }
        for day, price in db_prices
    ]
    window_start = PREV if scenario != "wrong_range" else D1
    params = db_params_hash(LICENCE, CODE, window_start, D2)
    db_id = _raw(conn, DB_ENDPOINT, params, body, db_at)
    body_hash = sha256_hex(encode_json(body))
    if scenario == "alter_body":
        conn.execute(
            update(raw_payloads)
            .where(raw_payloads.c.id == db_id)
            .values(body=[*body[:-1], {**body[-1], "a": "123"}])
        )
    # Synthetic bars in the disposable fixture. No application writer is changed.
    conn.execute(
        insert(daily_bars),
        [
            {
                "code": CODE,
                "trade_date": day,
                "adj_type": "hfq",
                "source": "mairui",
                "source_licence_id": LICENCE,
                "open": Decimal(price),
                "high": Decimal(price),
                "low": Decimal(price),
                "close": Decimal(price),
                "is_suspended": False,
                "volume": 100,
                "amount": 100,
                "fetched_at": db_at,
            }
            for day, price in db_prices
        ],
    )
    conn.execute(
        insert(pipeline_runs).values(
            kind="daily_batch",
            step="daily_adjustment.db_receipt",
            status="ok",
            run_date=D2,
            started_at=db_at,
            finished_at=db_at,
            stats={
                "owner": str(OWNER),
                "licence": str(LICENCE),
                "code": CODE,
                "receipt_id": str(db_id),
                "st": PREV.isoformat(),
                "et": D2.isoformat(),
                "body_hash": body_hash,
            },
        )
    )
    digest = af.horizon_hash_v1(
        {
            "schema": "s2.mairui.hfq-span.v1",
            "licence_id": LICENCE,
            "code": CODE,
            "coverage_start": D1.isoformat(),
            "coverage_end": D2.isoformat(),
            "trade_dates": [day.isoformat() for day in DAYS],
            "pairs": [
                [
                    day.isoformat(),
                    "20",
                    None,
                    _iso(stamp(day, 15)),
                    price,
                    _iso(db_at),
                    str(db_id),
                    body_hash,
                ]
                for day, price in db_prices
            ],
        }
    )
    evidence = {
        "package_sha256": pkg_hash,
        "jnfh_raw_payload_id": str(jnfh_id),
        "hfq_span_sha256": digest,
        "reconciled_days": len(DAYS),
        "coverage_start": D1.isoformat(),
        "coverage_end": D2.isoformat(),
        "db_raw_payload_ids": [str(db_id)],
        "db_receipts": [{"id": str(db_id), "st": PREV.isoformat(), "et": D2.isoformat()}],
    }
    attestation = {
        "basis": "licensed_vendor_dual_proof",
        "trade_date": D2.isoformat(),
        "licence_id": str(LICENCE),
        "jnfh_fetched_at": _iso(j_at),
        "bars_final_fetched_at": _iso(db_at),
        "attestation_sha256": "b" * 64,
    }
    payload = _source_payload(MAIRUI, evidence, attestation)
    proof = zero_events(payload, LICENCE)
    assert proof is not None
    attestation["attestation_sha256"] = attestation_digest(proof)
    return payload


def _reference(conn: Connection) -> RowMapping:
    bar = (
        conn.execute(select(daily_bars).filter_by(code=CODE, trade_date=D2, adj_type="none"))
        .mappings()
        .one()
    )
    ref_id = inputs.register_reference_close(
        conn,
        owner=OWNER,
        licence=LICENCE,
        code=CODE,
        bar=bar,
        now=CLOCK,
    )
    return conn.execute(select(af.versions).where(c.id == ref_id)).mappings().one()


def _receipt(conn: Connection, payload: af.Payload, ref: RowMapping) -> tuple[UUID, UUID]:
    proof = zero_events(payload, LICENCE)
    assert proof is not None
    source = proof.source
    origin = datetime.fromisoformat(
        proof.evidence["obtained_at"] if source == TDX else proof.attestation["jnfh_fetched_at"]
    )
    scope = observation_scope_key(OWNER, source, CODE, LICENCE if source == MAIRUI else None)
    observation, ruling = uuid4(), uuid4()
    common = {
        "scope_key": scope,
        "evidence": proof.evidence,
        "attestation_sha256": proof.attestation["attestation_sha256"],
    }
    conn.execute(
        insert(pipeline_runs),
        [
            {
                "id": observation,
                "kind": "daily_batch",
                "step": "daily_adjustment.complete_observation",
                "run_date": D2,
                "status": "ok",
                "started_at": origin,
                "finished_at": CLOCK,
                "stats": common | {"persisted_receipt": af.horizon_hash_v1(proof.evidence)},
            },
            {
                "id": ruling,
                "kind": "daily_batch",
                "step": "daily_adjustment.zero_event_ruling",
                "run_date": D2,
                "status": "ok",
                "started_at": CLOCK,
                "finished_at": CLOCK,
                "stats": common
                | {
                    "complete_observation_id": str(observation),
                    "user_id": str(OWNER),
                    "licence_id": str(LICENCE),
                    "code": CODE,
                    "K": payload["snapshot_sha256"],
                    "reference_bar_version_id": str(ref.id),
                    "coverage_start": str(D1),
                    "coverage_end": str(D2),
                    "skipped_checks": [],
                    "trade_dates_sha256": af.horizon_hash_v1(payload["trade_dates"]),
                },
            },
        ],
    )
    return observation, ruling


def _write(
    conn: Connection, payload: af.Payload, ref: RowMapping, *, produced: bool = True
) -> UUID:
    key = payload["snapshot_sha256"]
    return af._store(
        conn,
        OWNER,
        LICENCE,
        CODE,
        D2,
        "cumulative",
        key,
        payload["transform_version"],
        payload,
        [ref],
        None,
        produced=produced,
    )


def _freeze(conn: Connection, cutoff: datetime) -> dict[str, Any]:
    item: dict[str, Any] = {
        "security_code": CODE,
        "bars": [{"trade_date": str(day), "close": "20", "is_final": True} for day in DAYS],
    }
    adjustments.freeze(conn, OWNER, LICENCE, [item], list(map(str, DAYS)), cutoff)
    return item


@pytest.mark.parametrize(
    "edit",
    [
        "flag",
        "basis",
        "source",
        "attestation",
        "sha",
        "trade_date",
        "factors",
        "issues",
        "mtime",
        "obtained",
    ],
)
def test_inline_tdx_truth_table(edit: str) -> None:
    payload = _tdx_payload()
    assert zero_events(payload, LICENCE) is not None
    if edit == "flag":
        payload.pop("zero_events")
    elif edit == "basis":
        payload["basis"] = "invalid"
    elif edit == "source":
        payload["zero_events_source"]["source"] = "unknown"
    elif edit == "attestation":
        payload["integrity_audit"].pop("source_attestation")
    elif edit == "sha":
        payload["zero_events_source"]["snapshot_sha256"] = "f" * 64
    elif edit == "trade_date":
        payload["trade_dates"].reverse()
    elif edit == "factors":
        payload["factors"][0]["value"] = "1.00"
    elif edit == "issues":
        payload["issues"] = ["fictional_gap"]
    elif edit == "mtime":
        payload["integrity_audit"]["source_attestation"]["file_mtime"] = _iso(stamp(D1))
    else:
        payload["integrity_audit"]["evidence"]["obtained_at"] = "invalid"
    with pytest.raises(ValueError):
        zero_events(payload, LICENCE)


def test_tdx_zero_proof_report_only(world: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _tdx_payload()
        with pytest.raises(ValueError, match="zero_events_registrable_only_by_producer"):
            _write(conn, payload, ref, produced=False)
        with pytest.raises(ValueError, match="zero_event_ruling_missing"):
            _write(conn, payload, ref)
        _receipt(conn, payload, ref)
        version = _write(conn, payload, ref)
        item = _freeze(conn, stamp(D2, 30))
        assert item["report_adjustment"]["version_id"] == str(version)
        assert adjustments.frozen_factors(conn, OWNER, CODE, D2, stamp(D2, 30), item)
        assert not af.read_adjustment_factors(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            code=CODE,
            dates=DAYS,
            as_of=stamp(D2, 30),
            snapshot_sha256=payload["snapshot_sha256"],
            version_id=version,
        ).factors
        gate = af.formal_rerun_gate(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            codes=[CODE],
            T=D2,
            window_first_day=D1,
            as_of=stamp(D2, 30),
            snapshot_sha256=payload["snapshot_sha256"],
        )
        assert not gate[CODE]["ok"]


@pytest.mark.parametrize(
    ("scenario", "reason"),
    [
        ("wrong_code", "zero_event_db_receipt_mismatch"),
        ("wrong_range", "zero_event_db_receipt_mismatch"),
        ("alter_body", "zero_event_db_receipt_mismatch"),
        ("omit_prev", "mairui_hfq_bars_incomplete"),
        ("ratio", "mairui_reconcile_mismatch"),
        ("jnfh_event", "zero_event_active_head"),
    ],
)
def test_locked_material_must_match(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    reason: str,
) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn, scenario=scenario)
        _receipt(conn, payload, ref)
        with pytest.raises(ValueError, match=reason):
            _write(conn, payload, ref)
        assert (
            conn.scalar(
                select(func.count()).select_from(af.versions).where(c.kind == "adjust_factor")
            )
            == 0
        )


def test_stale_observation_and_late_write(world: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        obs, _ = _receipt(conn, payload, ref)
        newer = dict(
            conn.execute(select(pipeline_runs).where(pipeline_runs.c.id == obs)).mappings().one()
        )
        newer.update(id=uuid4(), started_at=newer["started_at"] + timedelta(seconds=1))
        conn.execute(insert(pipeline_runs).values(**newer))
        monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
        with pytest.raises(ValueError, match="zero_event_ruling_stale"):
            _write(conn, payload, ref)
        monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2, 30))
        with pytest.raises(ValueError, match="derivation_outside_cutoff"):
            _write(conn, payload, ref)


def _witness(conn: Connection, version: UUID, seen: datetime) -> None:
    row = conn.execute(select(af.versions).where(c.id == version)).mappings().one()
    conn.execute(
        insert(pipeline_runs).values(
            id=publication._publication_id(version),
            step=publication.PUBLICATION_STEP,
            run_date=D2,
            kind="daily_batch",
            status="ok",
            started_at=seen,
            finished_at=seen,
            stats=publication._publication_identity(row),
        )
    )


def test_published_lineage_at_report_cutoff(world: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    cutoff = stamp(D2, 30)
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        _receipt(conn, payload, ref)
        a = _write(conn, payload, ref)
        assert "report_adjustment" not in _freeze(conn, cutoff)
        _witness(conn, a, stamp(D2, 21))
        direct = af.read_adjustment_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, dates=DAYS, as_of=cutoff,
            snapshot_sha256=payload["snapshot_sha256"], version_id=a,
        )
        assert not direct.factors and len(direct.gaps) == len(DAYS)
        gate = af.formal_rerun_gate(
            conn, user_id=OWNER, licence_id=LICENCE, codes=[CODE], T=D2, window_first_day=D1,
            as_of=cutoff, snapshot_sha256=payload["snapshot_sha256"],
        )
        assert not gate[CODE]["ok"]
        payload["transform_version"] = "unpublished"
        b = _write(conn, payload, ref)
        assert _freeze(conn, cutoff)["report_adjustment"]["version_id"] == str(a)
        payload["transform_version"] = "published successor"
        new = _write(conn, payload, ref)
        assert conn.scalar(select(c.supersedes_id).where(c.id == new)) == b
        _witness(conn, new, stamp(D2, 22))
        assert _freeze(conn, cutoff)["report_adjustment"]["version_id"] == str(new)
        heads, _ = publication.report_selection(conn, OWNER, LICENCE, {CODE}, D2, cutoff)
        assert [row.id for row in heads] == [new]
        stale_heads, _ = publication.report_selection(
            conn,
            OWNER,
            LICENCE,
            {CODE},
            D2,
            cutoff,
            allowed_ids={a},
        )
        assert [row.id for row in stale_heads] == [a]
        payload["transform_version"] = "late successor"
        late = _write(conn, payload, ref)
        _witness(conn, late, stamp(D2, 31))
        assert _freeze(conn, cutoff)["report_adjustment"]["version_id"] == str(new)
        fork = deepcopy(dict(conn.execute(select(af.versions).where(c.id == new)).mappings().one()))
        fork_id = uuid4()
        fork.update(id=fork_id, supersedes_id=a)
        skip = {"id", "recorded_at", "version_hash"}
        fork["version_hash"] = af.horizon_hash_v1({k: v for k, v in fork.items() if k not in skip})
        conn.execute(insert(af.versions).values(**fork))
        _witness(conn, fork_id, stamp(D2, 23))
        assert "report_adjustment" not in _freeze(conn, cutoff)


def test_observation_skips_are_lossless_and_keep_old_head(
    world: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image_path = tmp_path / "fictional-bare"
    keys = (0,) * 1042
    good = snapshot(image_path, D1, [record(RIGHT_DAY)])
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    with world.begin() as conn:
        first = inputs.register_rights(
            conn,
            owner=OWNER,
            code=CODE,
            snapshot=good,
            complete_sha256=good.sha256,
            cutoff=stamp(D2, 30),
        )
        head_id = next(iter(first.heads))
    invalid = bytearray(record(D2))
    invalid[4] = 3  # The first decoded byte (market) under the all-zero test table.
    image_path.write_bytes(framed([bytes(invalid)]))
    inspected = gbbq.read_gbbq_file(image_path, keys, observation_only=True)
    assert inspected.skipped is not None and len(inspected.skipped) == 1
    frame = inspected.skipped[0]
    assert (frame.symbol, frame.category, frame.market, frame.ex_date) == (
        "999991",
        1,
        3,
        D2,
    )
    gbbq.check_observation_frames(inspected, "999992.SZ")
    with world.begin() as conn:
        with pytest.raises(gbbq.GbbqRefused, match="zero_event_skipped_records"):
            inputs.register_rights(
                conn,
                owner=OWNER,
                code=CODE,
                snapshot=inspected,
                complete_sha256=inspected.sha256,
                cutoff=stamp(D2, 30),
            )
        assert inputs.rights_heads(conn, OWNER, CODE)[RIGHT_DAY].id == head_id


def _licensed_event(conn: Connection, *, seen: datetime = CLOCK) -> UUID:
    body = [
        {
            "sdate": str(D1),
            "cdate": str(D2),
            "give": "0",
            "change": "0",
            "send": "1",
            "line": "实施",
        }
    ]
    received = _at(D2, 4)
    receipt = _raw(conn, JNFH, jnfh_params_hash(LICENCE, CODE), body, received)
    package, (event,) = parse_jnfh_package(body, code=CODE, licence_id=LICENCE)
    terms = {
        name: getattr(event, name)
        for name in ("cash_per_share", "rights_price", "bonus_ratio", "rights_ratio")
    }
    conn.execute(
        insert(ex_rights_events).values(
            code=CODE,
            ex_date=D2,
            source=MAIRUI,
            announced_on=D1,
            source_licence_id=LICENCE,
            raw_payload_id=receipt,
            registered_at=received,
            snapshot_sha256=event.event_digest,
            **terms,
        )
    )
    key = event_key(MAIRUI, CODE, LICENCE)
    payload = {
        "code": CODE,
        "ex_date": str(D2),
        "announced_on": str(D1),
        "snapshot_sha256": key,
        "package_sha256": package,
        "event_snapshot_sha256": event.event_digest,
        "raw_payload_id": str(receipt),
        "package_receipt_id": str(receipt),
        "persisted_receipt": af.horizon_hash_v1({"package": package, "receipt": str(receipt)}),
        **{field: str(value) for field, value in terms.items()},
    }
    return inputs._append(
        conn,
        owner=OWNER,
        licence=LICENCE,
        kind="ex_rights",
        source=MAIRUI,
        code=CODE,
        day=D2,
        key=key,
        source_version=package,
        transform="fixture",
        payload=payload,
        now=seen,
        prior=None,
    )


def test_licensed_package_dependency_is_shared(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    with world.begin() as conn:
        event = _licensed_event(conn)
        assert af._dependencies(conn, [event], OWNER, LICENCE, CODE)[0].id == event
        for owner, licence in [(OWNER, None), (OWNER, uuid4()), (uuid4(), LICENCE)]:
            with pytest.raises(ValueError, match="invalid_dependencies"):
                af._dependencies(conn, [event], owner, licence, CODE)
        ref = _reference(conn)
        with pytest.raises(ValueError, match="mairui_event_requires_edge_producer"):
            af.produce_adjust_factors(
                conn,
                user_id=OWNER,
                licence_id=LICENCE,
                code=CODE,
                trade_dates=DAYS,
                ex_rights_version_ids=[event],
                daily_bar_version_ids=[ref.id],
                transform_version=TYPE,
                algo_audit={"test": True},
                integrity_audit={"test": True},
            )
        receipt = conn.scalar(select(raw_payloads.c.id).where(raw_payloads.c.endpoint == JNFH))
        conn.execute(
            update(raw_payloads).where(raw_payloads.c.id == receipt).values(body_hash="0" * 64)
        )
        with pytest.raises(ValueError, match="unverified_jnfh_dependency"):
            af._dependencies(conn, [event], OWNER, LICENCE, CODE)


@pytest.mark.parametrize("in_cutoff", [False, True])
def test_same_source_event_is_checked_at_cutoff(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    in_cutoff: bool,
) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    cutoff = stamp(D2, 30)
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        _receipt(conn, payload, ref)
        factor = _write(conn, payload, ref)
        _witness(conn, factor, stamp(D2, 21))
        item = _freeze(conn, cutoff)
        assert len(item["report_adjustment"]) == 5
        _licensed_event(conn, seen=stamp(D2, 23 if in_cutoff else 31))
        again = _freeze(conn, cutoff)
        assert ("report_adjustment" in again) is not in_cutoff
        assert (
            bool(adjustments.frozen_factors(conn, OWNER, CODE, D2, cutoff, item)) is not in_cutoff
        )


def test_publication_witness_reads_committed_version(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        _receipt(conn, payload, ref)
        version = _write(conn, payload, ref)
        digest = conn.scalar(select(c.version_hash).where(c.id == version))
        params = {
            "version_id": version, "version_hash": digest, "user_id": OWNER,
            "licence_id": LICENCE, "code": CODE, "anchor": D2,
        }
        assert not publication.publish_committed(world, **params)
    # Actual late observation is refused, despite the pre-cutoff row timestamps.
    assert not publication.publish_committed(world, **params)
    monkeypatch.setattr(publication, "_seen_committed_at", lambda _: stamp(D2, 22))
    assert not publication.publish_committed(world, **(params | {"version_hash": "0" * 64}))
    assert publication.publish_committed(world, **params)
    monkeypatch.setattr(publication, "_seen_committed_at", lambda _: stamp(D2, 31))
    assert publication.publish_committed(world, **params)
    with world.begin() as conn:
        saved = (
            conn.execute(
                select(pipeline_runs).where(
                    pipeline_runs.c.id == publication._publication_id(version)
                )
            )
            .mappings()
            .one()
        )
        assert saved.finished_at == stamp(D2, 22)
        selected, _ = publication.report_selection(conn, OWNER, LICENCE, {CODE}, D2, stamp(D2, 30))
        assert [row.id for row in selected] == [version]


def test_post_insert_cutoff_forbids_factors_and_egress(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http_request = Mock(side_effect=AssertionError("unexpected upstream request"))
    monkeypatch.setattr(httpx.Client, "send", http_request)
    monkeypatch.setattr(httpx.AsyncClient, "send", http_request)
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        _receipt(conn, payload, ref)
        stamps = iter([CLOCK, stamp(D2, 30)])
        monkeypatch.setattr(af, "_persisted_at", lambda _: next(stamps))
        with pytest.raises(ValueError, match="derivation_outside_cutoff"):
            _write(conn, payload, ref)
        assert conn.scalar(select(c.id).where(c.kind == "adjust_factor")) is None
    http_request.assert_not_called()


def test_derived_write_locks_observation_before_head(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = {
        "observation": observation_scope_key(OWNER, MAIRUI, CODE, LICENCE),
        "derived": af.horizon_hash_v1(
            {
                "user_id": OWNER,
                "licence_id": LICENCE,
                "kind": "adjust_factor",
                "source": "derived",
                "code": CODE,
                "data_date": D2,
                "source_key": "cumulative",
            }
        ),
    }

    def lock(conn: Connection, key: str) -> None:
        conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(keys[key], 0))))

    barrier = Barrier(2)

    def opposite(first: str, second: str) -> str | None:
        try:
            with world.begin() as conn:
                lock(conn, first)
                barrier.wait(timeout=5)
                lock(conn, second)
        except DBAPIError as error:
            return error.orig.sqlstate
        return None

    # Control: both lock orders against the same pair of real PostgreSQL keys.
    with ThreadPoolExecutor(max_workers=2) as executor:
        one = executor.submit(opposite, "derived", "observation")
        two = executor.submit(opposite, "observation", "derived")
        errors = [one.result(timeout=10), two.result(timeout=10)]
        assert errors.count("40P01") == 1 and errors.count(None) == 1

    before = af.lock_observation

    def verify_order(conn: Connection, *args: Any) -> None:
        before(conn, *args)
        with world.begin() as peer:
            lock(peer, "derived")
            assert (
                peer.scalar(
                    select(
                        func.pg_try_advisory_xact_lock(
                            func.hashtextextended(keys["observation"], 0)
                        )
                    )
                )
                is False
            )

    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        _receipt(conn, payload, ref)
        monkeypatch.setattr(af, "lock_observation", verify_order)
        monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
        assert isinstance(_write(conn, payload, ref), UUID)


def test_optional_decoder_package_states() -> None:
    from importlib.util import find_spec

    if find_spec("pytdx") is None:
        with pytest.raises(gbbq.GbbqRefused, match="pytdx_unavailable"):
            gbbq.load_pytdx_keys()
    else:
        assert len(gbbq.load_pytdx_keys()) == 1042
    assert gbbq.decode_gbbq(framed([]), (0,) * 1042) == []


def test_skipped_frame_whitelist_checks_date_attribution_and_category(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = tmp_path / "fictional-skip"
    keys = (0,) * 1042
    monkeypatch.setattr(gbbq, "ZERO_EVENT_SKIP_WHITELIST", frozenset({2, 5}))

    def inspect(frame: bytes) -> gbbq.BareGbbqSnapshot:
        image.write_bytes(framed([frame]))
        return gbbq.read_gbbq_file(image, keys, observation_only=True)

    gbbq.check_zero_event_frames(inspect(record(PREV, category=2)), CODE, D1)
    for day, category in ((D1, 2), (D2, 2), (PREV, 5)):
        with pytest.raises(gbbq.GbbqRefused, match="zero_event_skipped_records"):
            gbbq.check_zero_event_frames(inspect(record(day, category=category)), CODE, D1)
    invalid = bytearray(record(PREV, category=2))
    invalid[5] = ord("x")
    with pytest.raises(gbbq.GbbqRefused, match="zero_event_skipped_unattributable"):
        gbbq.check_observation_frames(inspect(bytes(invalid)), "999992.SZ")


def test_owned_snapshot_binds_published_candidates_and_batch(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: CLOCK)
    monkeypatch.setattr(owned, "covered", lambda *_: True)
    cutoff = stamp(D2, 30)
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        _receipt(conn, payload, ref)
        version = _write(conn, payload, ref)
        batch = uuid4()
        conn.execute(insert(pipeline_runs).values(
            id=batch, kind="daily_batch", step=publication.BATCH_STEP, run_date=D2, status="ok",
            started_at=CLOCK, finished_at=stamp(D2, 21),
            stats={"user_id": str(OWNER), "licence_id": str(LICENCE)},
        ))
        # Keep the snapshot items equal while the eligible candidate set changes.
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == D2,
            daily_bars.c.adj_type == "none",
        ).values(close=Decimal(21)))
        orig, _ = owned.build_owned_snapshot(conn, OWNER, D2, now=cutoff)
        _witness(conn, version, stamp(D2, 22))
        changed, _ = owned.build_owned_snapshot(conn, OWNER, D2, now=cutoff)
        assert orig is not None and changed is not None and orig != changed
        assert owned.build_owned_snapshot(conn, OWNER, D2, now=cutoff)[0] == changed
        rows = {row.id: row for row in conn.execute(select(data_snapshots).where(
            data_snapshots.c.id.in_([orig, changed])
        )).mappings()}
        assert rows[orig].hash == rows[changed].hash
        assert len(rows[orig]["items"]) == 6
        assert rows[orig].known_events["licence_id"] == str(LICENCE)
        assert rows[changed].known_events["batch_receipt_id"] == str(batch)
        assert owned.adjustment_context(rows[orig], OWNER, D2) == (frozenset(), cutoff)
        assert owned.adjustment_context(rows[changed], OWNER, D2) == (frozenset({version}), cutoff)
