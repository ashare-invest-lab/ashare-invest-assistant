"""Daily-report gap precedence and historical scope in disposable PostgreSQL."""

# ruff: noqa: F811 - imported pytest fixtures
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, securities
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.features import horizon_adjust_factors as af
from app.features.horizon_adjust_identity import MAIRUI
from app.features.horizon_adjust_publication import BATCH_STEP
from app.marketdata import daily_snapshot as owned
from app.replay.baseline import VERSION, manifest_hash
from app.reports import adjustments, dimensions
from sqlalchemy import Connection, Engine, RowMapping, insert, select, update

from tests.backend.unit.test_daily_adjustment_s1_pg import (
    CODE,
    D1,
    D2,
    FROZEN_KEYS,
    LICENCE,
    OTHER,
    OWNER,
    pg_world,  # noqa: F401
    produce,
    record,
    snapshot,
    stamp,
    world,  # noqa: F401
)
from tests.backend.unit.test_horizon_adjust_c1_pg import (
    _first_zero,
    _mairui_payload,
    _receipt,
    _reference,
    _write,
)

BOARD, EMPTY, OUTSIDE, BJ = "999992.SZ", "999993.SZ", "999994.SH", "999995.BJ"
SECOND = UUID(int=99404)
ITEMS = {"schema_version", "trade_date", "calendar_basis", "sessions", "instruments", "omitted"}


def _watched(conn: Connection, code: str, board: str | None = "main") -> None:
    conn.execute(insert(securities).values(
        code=code, name="Fictional", type="stock", exchange=code[-2:], board=board,
        listing_status="listed",
    ))
    conn.execute(insert(watchlist_items).values(user_id=OWNER, security_code=code))


def _batch(
    conn: Connection,
    reason: str | None,
    *,
    day: date = D2,
    ident: UUID | None = None,
    licence: UUID | None = LICENCE,
    owner: UUID = OWNER,
    status: str = "partial",
    started: int = 20,
    finished: int | None = 25,
    batch_level: bool = False,
) -> UUID:
    receipt = ident or uuid4()
    conn.execute(insert(pipeline_runs).values(
        id=receipt, kind="daily_batch", step=BATCH_STEP, run_date=day, status=status,
        started_at=stamp(day, started),
        finished_at=stamp(day, finished) if finished is not None else None,
        stats={
            "user_id": str(owner), "licence_id": str(licence) if licence is not None else None,
            "reason": reason if batch_level else None,
            "outcomes": {CODE: reason} if reason and not batch_level else {},
        },
    ))
    return receipt


def _prepare(conn: Connection, day: date = D2, minute: int = 30) -> owned.DailySource:
    source, _ = owned.prepare_owned_snapshot(conn, OWNER, day, now=stamp(day, minute))
    assert source is not None
    return source


def _build(conn: Connection, day: date = D2, minute: int = 30) -> owned.DailySource:
    source = _prepare(conn, day, minute)
    owned.store_owned_snapshot(conn, OWNER, source)
    return source


def _row(conn: Connection, source: owned.DailySource) -> RowMapping:
    return conn.execute(select(data_snapshots).where(data_snapshots.c.id == source.id)
                        ).mappings().one()


def _report(
    conn: Connection, code: str = CODE, day: date = D2,
) -> tuple[dict[str, str], dict[str, Any]]:
    _, groups, evidence = dimensions.build(conn, OWNER, None, code, day, datetime.now(UTC))
    technical = next(group for group in groups if group["dimension"] == "technical")
    assert all(gap["reason"] == "no_source" for gap in technical["gaps"])
    gaps = {
        gap["key"]: gap["message"].removeprefix("六维事实缺口：")
        for gap in technical["gaps"]
    }
    values = {fact["key"]: fact["value"] for fact in evidence}
    return gaps, values


def _reason(conn: Connection, code: str = CODE, day: date = D2) -> str:
    gaps, values = _report(conn, code, day)
    assert values["f.close_qfq"] is None
    unique = set(gaps.values())
    assert len(unique) == 1 and set(gaps) == set(dimensions.GROUPS["technical"])
    return unique.pop()


def _switch(conn: Connection) -> None:
    conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                 .values(status="invalid", deleted_at=datetime.now(UTC), ciphertext=None,
                         licence_hmac=None))
    conn.execute(insert(user_data_licences).values(
        id=SECOND, user_id=OWNER, seal_key_version=1, ciphertext=b"fixture",
        licence_hmac=b"fictional_adjustment_second", tier="diamond", status="active",
    ))


def _legacy(conn: Connection, items: dict[str, Any], day: date = D2) -> owned.DailySource:
    digest = manifest_hash(items)
    source = owned.DailySource(owned._snapshot_id(OWNER, day, digest), digest, items)
    owned.store_owned_snapshot(conn, OWNER, source)
    return source


def test_owned_omissions_and_bj_outrank_receipts(world: Engine) -> None:
    with world.begin() as conn:
        _watched(conn, BOARD, None)
        _watched(conn, EMPTY)
        _watched(conn, BJ, "bse")
        _batch(conn, "mairui_jnfh_missing", batch_level=True)
        source = _build(conn)
        assert set(source.items) == ITEMS
        assert {"security_code": BJ, "issue": f"daily_bars_missing:{BJ}"} in source.items["omitted"]
        assert _reason(conn, BJ) == "adjust_held"
        assert _reason(conn, OUTSIDE) == "adjust_held"
        assert _reason(conn, BOARD) == "adjust_board_missing"
        assert _reason(conn, EMPTY) == "adjust_no_bars"
        assert _reason(conn) == "adjust_proof_missing"


def test_batch_reason_matrix_with_real_report_entry(world: Engine) -> None:
    expected = {
        "zero_event_after_retraction": "adjust_held",
        "reference_bar_required": "adjust_no_bars",
        "mairui_hfq_bars_incomplete": "adjust_no_bars",
        "mairui_hfq_licence_conflict": "adjust_no_bars",
        "mairui_upstream_timeout_db": "adjust_no_bars",
        "window_calendar_incomplete": "adjust_calendar_incomplete",
        "reference_calendar_missing": "adjust_calendar_incomplete",
        "mairui_jnfh_missing": "adjust_proof_missing",
        "mairui_jnfh_malformed": "adjust_proof_missing",
        "mairui_jnfh_unimplemented_in_window": "adjust_proof_missing",
        "mairui_jnfh_coverage_short": "adjust_proof_missing",
        "mairui_single_day_window_refused": "adjust_proof_missing",
        "mairui_reconcile_mismatch": "adjust_proof_missing",
        "mairui_hfq_malformed": "adjust_proof_missing",
        "mairui_upstream_timeout_jnfh": "adjust_proof_missing",
        "mairui_egress_busy": "adjust_proof_missing",
        "mairui_rate_or_pause_denied": "adjust_proof_missing",
        "halt_present": "adjust_proof_missing",
        "event_head_conflict": "adjust_proof_missing",
        "derivation_outside_cutoff": "adjust_not_run",
        "cap_overflow_deferred": "adjust_not_run",
    }
    with world.begin() as conn:
        assert _reason(conn) == "adjust_not_run"
        for i, (reason, gap) in enumerate(expected.items(), 1):
            _batch(conn, reason, ident=UUID(int=i), batch_level=i % 2 == 0)
            _build(conn)
            assert _reason(conn) == gap, reason
        _batch(conn, "daily_adjustment_batch_failed", licence=None, status="failed",
               ident=UUID(int=100), batch_level=True)
        _build(conn)
        assert _reason(conn) == "adjust_not_run"


def test_unpublished_or_later_candidate_cannot_rewrite_snapshot_gap(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.backend.unit.test_horizon_adjust_c1_pg import _witness

    monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2))
    with world.begin() as conn:
        ref = _reference(conn)
        payload = _mairui_payload(conn)
        _receipt(conn, payload, ref)
        ident = _write(conn, payload, ref)
        _batch(conn, "mairui_jnfh_missing")
        before = _build(conn)
        assert before.known_events is not None and before.known_events["eligible_version_ids"] == []
        assert _reason(conn) == "adjust_proof_missing"
        _witness(conn, ident, stamp(D2, 21))
        assert _reason(conn) == "adjust_proof_missing"
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == D2, daily_bars.c.adj_type == "none",
        ).values(close=21))
        _batch(conn, "mairui_jnfh_missing", finished=27)
        after = _build(conn)
        assert after.known_events is not None and after.known_events["eligible_version_ids"] == [str(ident)]
        assert "report_adjustment" not in after.items["instruments"][0]
        assert _reason(conn) == "adjust_reader_refused"


def test_no_snapshot_uses_only_final_same_licence_d_n(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2))
    with world.begin() as conn:
        assert _reason(conn, OUTSIDE) == "adjust_held"
        _batch(conn, "event_head_conflict")
        assert _reason(conn) == "adjust_proof_missing"
        _first_zero(conn, MAIRUI)
        assert _reason(conn) == "adjust_reader_refused"
        bar = daily_bars.c
        today = (bar.code == CODE, bar.trade_date == D2, bar.adj_type == "none")
        for changed in ({"fetched_at": stamp(D2, 9)}, {"fetched_at": stamp(D2, 31)},
                        {"source_licence_id": SECOND, "fetched_at": stamp(D2, 15)}):
            conn.execute(update(daily_bars).where(*today).values(**changed))
            assert _reason(conn) == "adjust_no_bars"
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                     .values(status="invalid"))
        assert _reason(conn) == "adjust_licence_unbound"


def test_candidate_from_prior_day_does_not_mean_reader_refusal(
    world: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    older = produce(world, monkeypatch, D1, snapshot(tmp_path / "gbbq", D1, [record(D1)]))
    assert older is not None
    with world.begin() as conn:
        source = _build(conn)
        assert source.known_events is not None and source.known_events["eligible_version_ids"] == [
            str(older),
        ]
        assert "report_adjustment" not in source.items["instruments"][0]
        assert _reason(conn) == "adjust_not_run"


def test_null_capture_and_legacy_unknown_keep_distinct_reasons(world: Engine) -> None:
    with world.begin() as conn:
        _watched(conn, EMPTY)
        _legacy(conn, _prepare(conn).items)
        _batch(conn, "event_head_conflict")
        assert _reason(conn) == "adjust_not_run"
        assert _reason(conn, EMPTY) == "adjust_no_bars"
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                     .values(paused_until=stamp(D2, 31)))
        source = _build(conn)
        ctx = owned.adjustment_context(_row(conn, source), OWNER, D2)
        assert ctx is not None and ctx.licence_id is None and not ctx.eligible_ids
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                     .values(paused_until=None))
        assert _reason(conn, EMPTY) == "adjust_licence_unbound"


@pytest.mark.parametrize("legacy", [False, True])
def test_frozen_proof_uses_live_licence_for_revoke_or_switch(
    world: Engine, monkeypatch: pytest.MonkeyPatch, legacy: bool,
) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2))
    with world.begin() as conn:
        ident = _first_zero(conn, MAIRUI)
        source = _prepare(conn)
        (instrument,) = source.items["instruments"]
        assert set(instrument["report_adjustment"]) == FROZEN_KEYS
        assert instrument["report_adjustment"]["version_id"] == str(ident)
        if legacy:
            _legacy(conn, source.items)
        else:
            owned.store_owned_snapshot(conn, OWNER, source)
        gaps, values = _report(conn)
        assert values["f.close_qfq"] is not None
        assert not any(reason.startswith("adjust_") for reason in gaps.values())

        original = adjustments.frozen_factors
        monkeypatch.setattr(adjustments, "frozen_factors", lambda *_args, **_kwargs: [])
        assert _reason(conn) == "adjust_reader_refused"
        monkeypatch.setattr(adjustments, "frozen_factors", original)
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                     .values(status="invalid"))
        assert _reason(conn) == "adjust_licence_unbound"
        _switch(conn)
        assert _reason(conn) == "adjust_licence_unbound"
        assert not adjustments.frozen_factors(conn, OWNER, CODE, D2, datetime.now(UTC), instrument)

        if legacy:
            broken = deepcopy(source.items)
            broken["instruments"][0]["report_adjustment"]["version_hash"] = "0" * 64
            _legacy(conn, broken)
            _batch(conn, "event_head_conflict", licence=SECOND)
            assert _reason(conn) == "adjust_not_run"


def test_pinned_receipt_and_cutoff_survive_switch_between_prepare_and_store(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[datetime] = []
    active = owned.active_licence_id

    def counted(conn: Connection, owner: UUID, now: datetime) -> UUID | None:
        calls.append(now)
        return active(conn, owner, now)

    monkeypatch.setattr(owned, "active_licence_id", counted)
    with world.begin() as conn:
        winner = _batch(conn, "event_head_conflict", day=D1, ident=UUID(int=20))
        _batch(conn, "window_calendar_incomplete", day=D1, ident=UUID(int=90), started=19)
        _batch(conn, "reference_bar_required", day=D1, ident=UUID(int=10))
        _batch(conn, "reference_bar_required", day=D1, status="running", finished=None)
        _batch(conn, "reference_bar_required", day=D1, finished=28)
        _batch(conn, "reference_bar_required", day=D1, owner=OTHER, finished=26)
        source = _prepare(conn, D1, 26)
        assert calls == [stamp(D1, 26)]
        assert _prepare(conn, D1, 26).id == source.id
        expected = owned.AdjustmentContext(LICENCE, stamp(D1, 26), frozenset(), winner)
        _switch(conn)
        owned.store_owned_snapshot(conn, OWNER, source)
        row = _row(conn, source)
        assert row["licence_id"] is None and owned.adjustment_context(row, OWNER, D1) == expected
        assert _reason(conn, day=D1) == "adjust_proof_missing"
        _batch(conn, "reference_bar_required", day=D1, licence=SECOND, finished=26)
        _batch(conn, "reference_calendar_missing", day=D1, finished=26)
        _build(conn, D2)
        assert _reason(conn, day=D2) == "adjust_licence_unbound"
        assert _reason(conn, day=D1) == "adjust_proof_missing"

        for patch in ({"user_id": OTHER}, {"hash": "0" * 64}, {"id": uuid4()},
                      {"known_events": dict(row["known_events"], licence_id=str(SECOND))}):
            altered = cast(RowMapping, dict(row) | patch)
            with pytest.raises(ValueError, match="owned_adjustment_context_invalid"):
                owned.adjustment_context(altered, OWNER, D1)
        with pytest.raises(ValueError, match="owned_adjustment_context_invalid"):
            owned.adjustment_context(row, OWNER, D2)


def test_latest_receipt_with_other_licence_cannot_fall_back_to_earlier_match(world: Engine) -> None:
    with world.begin() as conn:
        _batch(conn, "event_head_conflict")
        _batch(conn, "reference_bar_required", licence=SECOND, finished=26)
        _build(conn)
        assert _reason(conn) == "adjust_not_run"


def test_invalid_context_cannot_attribute_a_receipt(world: Engine) -> None:
    with world.begin() as conn:
        receipt = _batch(conn, "event_head_conflict")
        source = _prepare(conn)
        assert source.known_events is not None and source.known_events["batch_receipt_id"] == str(receipt)
        conn.execute(insert(data_snapshots).values(
            id=uuid4(), user_id=OWNER, purpose="report", items=source.items, hash=source.hash,
            created_at=datetime.now(UTC), known_events=source.known_events,
        ))
        assert _reason(conn) == "adjust_not_run"


def test_offline_replay_still_uses_its_own_factors(world: Engine) -> None:
    with world.begin() as conn:
        body = _prepare(conn).items
        body["schema_version"] = VERSION
        (instrument,) = body["instruments"]
        instrument["factors"] = [
            {"date": day, "value": "1", "available_at": stamp(date.fromisoformat(day)).isoformat()}
            for day in body["sessions"]
        ]
        conn.execute(insert(data_snapshots).values(
            id=uuid4(), user_id=OWNER, purpose="report", items=body, hash=manifest_hash(body),
            created_at=datetime.now(UTC),
        ))
        _batch(conn, "mairui_jnfh_missing")
        gaps, values = _report(conn)
        assert values["f.close_qfq"] is not None
        assert not any(reason.startswith("adjust_") for reason in gaps.values())


def _offline(conn: Connection, *, with_today: bool = True) -> UUID:
    """A legacy (offline) report snapshot of the owner that carries CODE with its own factors."""
    body = deepcopy(_prepare(conn).items)
    body["schema_version"] = VERSION
    (instrument,) = body["instruments"]
    instrument["factors"] = [
        {"date": day, "value": "1", "available_at": stamp(date.fromisoformat(day)).isoformat()}
        for day in body["sessions"]
    ]
    if not with_today:
        instrument["bars"] = [
            bar for bar in instrument["bars"] if bar["trade_date"] != D2.isoformat()
        ]
    ident = uuid4()
    conn.execute(insert(data_snapshots).values(
        id=ident, user_id=OWNER, purpose="report", items=body, hash=manifest_hash(body),
        created_at=datetime.now(UTC),
    ))
    return ident


def _leave_and_watch_another(conn: Connection) -> None:
    """The owner drops CODE and starts watching another code that has a final bar today."""
    conn.execute(update(watchlist_items).where(
        watchlist_items.c.user_id == OWNER, watchlist_items.c.security_code == CODE,
    ).values(removed_at=datetime.now(UTC)))
    _watched(conn, EMPTY)
    # Fictional fixture row in the disposable database only.
    conn.execute(insert(daily_bars).values(
        code=EMPTY, trade_date=D2, open=20, high=20, low=20, close=20,
        source="mairui", source_licence_id=LICENCE, is_suspended=False, fetched_at=stamp(D2, 15),
    ))


def _newer_row_without_code(conn: Connection) -> owned.DailySource:
    newer = _build(conn)
    assert [item["security_code"] for item in newer.items["instruments"]] == [EMPTY]
    assert not any(entry["security_code"] == CODE for entry in newer.items["omitted"])
    return newer


def test_unrelated_owned_row_does_not_hide_the_offline_report_source(world: Engine) -> None:
    """A same-day owned row without this code must not replace the code's own offline source."""
    with world.begin() as conn:
        offline = _offline(conn)
        _leave_and_watch_another(conn)
        _newer_row_without_code(conn)
        data = dimensions.load_inputs(conn, OWNER, CODE, D2, datetime.now(UTC))
        assert [source["id"] for source in data["sources"]] == [str(offline)]
        assert data["adjust_gap"] is None
        gaps, values = _report(conn)
        assert Decimal(values["f.close_qfq"]) == Decimal(20)
        assert not any(reason.startswith("adjust_") for reason in gaps.values())


def test_older_owned_row_with_the_code_still_prices_and_classifies(world: Engine) -> None:
    """Two owned rows: the newer one without the code neither blanks the older one nor
    classifies it."""
    with world.begin() as conn:
        first = _batch(conn, "reference_bar_required")
        older = _build(conn)
        assert (older.known_events is not None
                and older.known_events["batch_receipt_id"] == str(first))
        _leave_and_watch_another(conn)
        _batch(conn, "event_head_conflict", finished=26)
        newer = _build(conn)
        assert [item["security_code"] for item in newer.items["instruments"]] == [EMPTY]
        assert newer.known_events is not None
        assert newer.known_events["batch_receipt_id"] != older.known_events["batch_receipt_id"]
        data = dimensions.load_inputs(conn, OWNER, CODE, D2, datetime.now(UTC))
        assert [source["id"] for source in data["sources"]] == [str(older.id)]
        assert data["adjust_gap"] == "adjust_no_bars"  # the displayed row's own captured receipt
        assert _reason(conn) == "adjust_no_bars"


def test_offline_row_of_a_code_outside_the_owned_row_is_held(world: Engine) -> None:
    """The displayed offline row does not count as "in the owned snapshot" for rank 1b."""
    with world.begin() as conn:
        _offline(conn, with_today=False)
        _leave_and_watch_another(conn)
        _newer_row_without_code(conn)
        assert _reason(conn) == "adjust_held"


@pytest.mark.parametrize("issue, expected", [
    ("security_board_missing", "adjust_board_missing"),
    ("daily_bars_missing", "adjust_no_bars"),
])
def test_owned_omission_outranks_an_older_offline_row(
    issue: str, expected: str, world: Engine,
) -> None:
    """An explicit `omitted` record keeps its rank although the prices come from an offline row."""
    with world.begin() as conn:
        offline = _offline(conn, with_today=False)
        if issue == "security_board_missing":
            conn.execute(update(securities).where(securities.c.code == CODE).values(board=None))
        else:
            conn.execute(daily_bars.delete().where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == D2,
            ))
        assert {"security_code": CODE, "issue": f"{issue}:{CODE}"} in _build(conn).items["omitted"]
        data = dimensions.load_inputs(conn, OWNER, CODE, D2, datetime.now(UTC))
        assert [source["id"] for source in data["sources"]] == [str(offline)]
        assert data["adjust_gap"] == expected
        assert _reason(conn) == expected


C2_PROOF_REASONS = [
    "reference_head_conflict",
    "snapshot_out_of_order",
    "zero_event_observation_receipt_mismatch",
    "zero_event_db_receipt_mismatch",
    "zero_event_ruling_missing",
    "zero_event_ruling_stale",
    "zero_event_ruling_mismatch",
    "unverified_jnfh_dependency",
    "zero_event_active_head",
    "mairui_hfq_material_busy",
]


@pytest.mark.parametrize("reason", C2_PROOF_REASONS)
def test_c2_proof_refusals_are_proof_missing_at_the_report_entry(
    reason: str, world: Engine,
) -> None:
    """Contract §1.2 rank 7: every proof-class refusal C2 can record, per code and for the batch."""
    with world.begin() as conn:
        _batch(conn, reason)
        _build(conn)
        assert _reason(conn) == "adjust_proof_missing"
        _batch(conn, reason, batch_level=True)
        _build(conn)
        assert _reason(conn) == "adjust_proof_missing"
