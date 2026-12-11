"""Exercise C2 with fictional responses, an isolated database, and an offline gateway."""

# ruff: noqa: F811 - pytest uses the imported fixture names
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from app.db.tables.market import daily_bars, ex_rights_events, raw_payloads, securities
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.features import horizon_adjust_factors as af
from app.features import horizon_adjust_publication as publication
from app.ingest import egress
from app.ingest import horizon_vendor_batch as batch
from app.ingest import horizon_vendor_daily as daily
from app.ingest.adjusted_jnfh_package import (
    encode_json,
    reconcile_price_edges,
    sha256_hex,
)
from app.ingest.daily_lists import DailyHaltError
from app.ingest.horizon_vendor_inputs import (
    VendorRefusedError,
    current_package,
    persist_hfq,
    persist_jnfh,
)
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.reports.adjustments import freeze
from sqlalchemy import Connection, Engine, Text, cast, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from tests.backend.unit.test_daily_adjustment_s1_pg import (  # noqa: F401
    CODE,
    D1,
    D2,
    LICENCE,
    OWNER,
    START,
    pg_world,
    stamp,
    world,
)

PREV = D1 - timedelta(days=1)
FRI = PREV - timedelta(days=3)
SAT = FRI + timedelta(days=1)
SUN = SAT + timedelta(days=1)
NOW = stamp(D2, 21)
FETCHED = stamp(D2, 16)
r = raw_payloads.c
v = af.versions.c


def _event(when: date, announced: date = FRI, **extra: object) -> dict[str, object]:
    return {
        "sdate": str(announced),
        "cdate": str(when),
        "give": 0,
        "change": 0,
        "send": 10,
        "line": "实施",
        **extra,
    }


def _json(body: object) -> bytes:
    return encode_json(body).encode()


def _bar(day: date, close: str = "40", code: str = CODE, **extra: object) -> dict[str, object]:
    return {
        "dm": code,
        "t": str(day),
        "o": close,
        "h": close,
        "l": close,
        "c": close,
        "v": 1,
        "a": 100,
        "pc": None,
        "sf": 0,
        **extra,
    }


def _clock(monkeypatch: pytest.MonkeyPatch, anchor: date = D2) -> None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(anchor, 21))
    monkeypatch.setattr(publication, "_seen_committed_at", lambda _: stamp(anchor, 22))


def _persist_zero(engine: Engine, days: tuple[date, ...] = (PREV, D1, D2)) -> Any:
    with engine.begin() as conn:
        package = persist_jnfh(conn, OWNER, LICENCE, CODE, D2, b"[]", FETCHED)
        if days:
            assert persist_hfq(
                conn, OWNER, LICENCE, CODE, D2, days[0], _json([_bar(day) for day in days]), FETCHED
            )
        return package


def _versions(conn: Connection, kind: str) -> list[Any]:
    return conn.execute(select(af.versions).where(v.kind == kind)).mappings().all()


def test_jnfh_canonical_jsonb_and_immediate_fk(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    event = _event(D2, nominal=Decimal("1e2"))
    with world.begin() as conn:
        with pytest.raises(IntegrityError) as failure, conn.begin_nested():
            conn.execute(
                insert(ex_rights_events).values(
                    code=CODE,
                    source="mairui_jnfh",
                    ex_date=D2,
                    announced_on=FRI,
                    source_licence_id=LICENCE,
                    snapshot_sha256="0" * 64,
                    raw_payload_id=uuid4(),
                    registered_at=FETCHED,
                    cash_per_share=0,
                    bonus_ratio=0,
                    rights_price=0,
                    rights_ratio=0,
                )
            )
        assert failure.value.orig.sqlstate == "23503"
        pkg = persist_jnfh(
            conn, OWNER, LICENCE, CODE, D2, _json([event, event | {"different": 2}]), FETCHED
        )
        row = conn.execute(
            select(r.status, r.body_hash, cast(r.body, Text)).where(r.id == pkg.id)
        ).one()
        assert row.status == "200:processed"
        assert "1E+2" not in row[2] and '"nominal": 100' in row[2]
        assert row.body_hash == sha256_hex(encode_json(pkg.rows))
        assert current_package(conn, CODE, LICENCE, D2, NOW) == pkg
        assert len(conn.execute(select(ex_rights_events)).all()) == len(pkg.events) == 1


def test_pending_receipt_rolls_back_if_finish_fails(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ingest import horizon_vendor_inputs as inlet

    _clock(monkeypatch)
    finish = Mock(side_effect=ValueError("fictional_write_failure"))
    monkeypatch.setattr(inlet, "_processed", finish)
    with world.begin() as conn:
        with pytest.raises(ValueError, match="fictional_write_failure"):
            persist_jnfh(conn, OWNER, LICENCE, CODE, D2, _json([_event(D2)]), FETCHED)
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 0
        assert conn.scalar(select(func.count()).select_from(ex_rights_events)) == 0
    finish.assert_called_once()


@pytest.mark.parametrize(
    "body",
    [
        b'[{"sdate":"2026-11-20","sdate":"2026-11-23"}]',
        b'[{"nominal": NaN}]',
        _json([_event(D2), _event(D2, send=11)]),
    ],
)
def test_bad_jnfh_leaves_no_processed_receipt(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
) -> None:
    _clock(monkeypatch)
    with world.begin() as conn:
        with pytest.raises(VendorRefusedError, match="mairui_jnfh_malformed"):
            persist_jnfh(conn, OWNER, LICENCE, CODE, D2, body, FETCHED)
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 0


def test_zero_factors_publish_at_cutoff(world: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world)
    factor = daily.produce_vendor_close(
        world,
        owner=OWNER,
        licence=LICENCE,
        code=CODE,
        start=D1,
        anchor=D2,
        package=package,
    )
    with world.begin() as conn:
        row = _versions(conn, "adjust_factor")[0]
        assert row.id == factor
        assert row.payload["factors"] == [{"date": str(day), "value": "1"} for day in (D1, D2)]
        assert len(row.dependency_ids) == 1
        assert all(conn.scalars(select(raw_payloads.c.pinned)))
        item = {
            "security_code": CODE,
            "bars": [{"trade_date": str(day), "close": "20", "is_final": True} for day in (D1, D2)],
        }
        freeze(conn, OWNER, LICENCE, [item], [str(D1), str(D2)], stamp(D2, 30))
        assert item["report_adjustment"]["version_id"] == str(factor)


def test_ordinary_left_edge_and_ipo_rules(world: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.db.tables.market import securities

    _clock(monkeypatch)
    package = _persist_zero(world, (D1, D2))
    with world.begin() as conn, pytest.raises(ValueError, match="mairui_single_day_window_refused"):
        daily.material_window(conn, CODE, D2, D2, package, None)
    with pytest.raises(ValueError, match="mairui_hfq_bars_incomplete"):
        daily.produce_vendor_close(
            world,
            owner=OWNER,
            licence=LICENCE,
            code=CODE,
            start=D1,
            anchor=D2,
            package=package,
        )
    with world.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == CODE).values(list_date=D2))
        assert daily.material_window(conn, CODE, D2, D2, package, None).checked == (D2,)
    assert isinstance(
        daily.produce_vendor_close(
            world,
            owner=OWNER,
            licence=LICENCE,
            code=CODE,
            start=D2,
            anchor=D2,
            package=package,
        ),
        UUID,
    )


def test_price_edges_match_persisted_row_for_two_weekend_events(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch, PREV)
    got = stamp(PREV, 16)
    with world.begin() as conn:
        for day, price in ((FRI, 10), (PREV, 8)):
            conn.execute(
                update(daily_bars)
                .where(
                    daily_bars.c.code == CODE,
                    daily_bars.c.trade_date == day,
                )
                .values(open=price, close=price, high=price, low=price)
            )
        package = persist_jnfh(
            conn, OWNER, LICENCE, CODE, PREV, _json([_event(SAT), _event(SUN)]), got
        )
        assert persist_hfq(
            conn, OWNER, LICENCE, CODE, PREV, FRI, _json([_bar(FRI, "10"), _bar(PREV, "10")]), got
        )
        with pytest.raises(ValueError, match="mairui_jnfh_coverage_short"):
            daily.material_window(conn, CODE, SUN, PREV, package, SAT)
    ident = daily.produce_vendor_close(
        world,
        owner=OWNER,
        licence=LICENCE,
        code=CODE,
        start=SUN,
        anchor=PREV,
        package=package,
        floor=FRI,
    )
    with world.begin() as conn:
        row = _versions(conn, "adjust_factor")[0]
        assert row.id == ident
        assert [Decimal(f["value"]) for f in row.payload["factors"]] == [1, Decimal("1.25")]
        assert len(row.dependency_ids) == 3
        assert row.payload["algo_audit"]["price_edges"][0]["expected_step"] == "1.250000"
        item = {
            "security_code": CODE,
            "bars": [
                {"trade_date": str(day), "close": price, "is_final": True}
                for day, price in ((FRI, "10"), (PREV, "8"))
            ],
        }
        freeze(conn, OWNER, LICENCE, [item], [str(FRI), str(PREV)], stamp(PREV, 30))
        assert item["report_adjustment"]["version_id"] == str(ident)


def test_sub_threshold_edges_do_not_hide_cumulative_drift() -> None:
    pairs = {
        PREV: (Decimal(10), Decimal(10), None),
        D1: (Decimal(10), Decimal("10.009"), None),
        D2: (Decimal(10), Decimal("10.018"), None),
    }
    assert len(reconcile_price_edges((PREV, D1, D2), pairs, (), cumulative=False)) == 2
    with pytest.raises(ValueError, match="mairui_reconcile_mismatch"):
        reconcile_price_edges((PREV, D1, D2), pairs, ())


@pytest.mark.parametrize("floor", [None, START])
def test_omission_requires_floor_and_withdrawal_is_durable(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    floor: date | None,
) -> None:
    _clock(monkeypatch)
    with world.begin() as conn:
        old = persist_jnfh(conn, OWNER, LICENCE, CODE, D2, _json([_event(D2)]), FETCHED)
    with pytest.raises(ValueError, match="mairui_hfq_bars_incomplete"):
        daily.produce_vendor_close(
            world,
            owner=OWNER,
            licence=LICENCE,
            code=CODE,
            start=D1,
            anchor=D2,
            package=old,
        )
    with world.begin() as conn:
        with pytest.raises(ValueError, match="snapshot_out_of_order"):
            persist_jnfh(conn, OWNER, LICENCE, CODE, D2, b"[]", FETCHED)
        new = persist_jnfh(conn, OWNER, LICENCE, CODE, D2, b"[]", FETCHED + timedelta(seconds=1))
        assert persist_hfq(
            conn,
            OWNER,
            LICENCE,
            CODE,
            D2,
            PREV,
            _json([_bar(day) for day in (PREV, D1, D2)]),
            FETCHED,
        )
    reason = "zero_event_active_head" if floor is None else "zero_event_after_retraction"
    with pytest.raises(ValueError, match=reason):
        daily.produce_vendor_close(
            world,
            owner=OWNER,
            licence=LICENCE,
            code=CODE,
            start=D1,
            anchor=D2,
            package=new,
            floor=floor,
        )
    with world.begin() as conn:
        heads = daily._rights_heads(
            conn,
            OWNER,
            LICENCE,
            CODE,
            daily.event_key(
                daily.MAIRUI,
                CODE,
                LICENCE,
            ),
        )
        assert (heads[D2].payload.get("retracted") is True) == (floor is not None)
        assert _versions(conn, "adjust_factor") == []


def test_same_licence_anchor_change_triggers_one_full_recovery(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world, ())
    with world.begin() as conn:
        assert persist_hfq(
            conn,
            OWNER,
            LICENCE,
            CODE,
            D2,
            PREV,
            _json([_bar(day) for day in (PREV, D1, D2)]),
            FETCHED,
        )
        # Model a cached HFQ window whose anchor was not delivered by the earlier request.
        conn.execute(
            daily_bars.delete().where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date == D2,
                daily_bars.c.adj_type == "hfq",
            )
        )
    ctx = _phase(world, monkeypatch)
    calls = Mock(
        side_effect=[
            (_json([_bar(D1, "50"), _bar(D2, "50")]), FETCHED + timedelta(seconds=1)),
            (_json([_bar(d, "50") for d in (PREV, D1, D2)]), FETCHED + timedelta(seconds=2)),
        ]
    )
    monkeypatch.setattr(ctx, "_fetch", calls)
    ctx._hfq(CODE, package)
    assert [invocation.args for invocation in calls.call_args_list] == [(CODE, D1), (CODE, PREV)]
    with world.begin() as conn:
        close = conn.scalar(
            select(daily_bars.c.close).where(
                daily_bars.c.trade_date == D1,
                daily_bars.c.adj_type == "hfq",
            )
        )
        assert close == Decimal(50)


def test_foreign_occupied_bar_forbids_hfq_gateway(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world, ())
    with world.begin() as conn:
        conn.execute(
            update(daily_bars).where(daily_bars.c.trade_date == D1).values(source_licence_id=None)
        )
    ctx = _phase(world, monkeypatch)
    request = Mock(side_effect=AssertionError("unexpected wire request"))
    monkeypatch.setattr(ctx, "_fetch", request)
    with pytest.raises(ValueError, match="mairui_hfq_licence_conflict"):
        ctx._hfq(CODE, package)
    request.assert_not_called()


@pytest.mark.parametrize("case", ["missing", "wrong", "conflicting", "duplicate"])
def test_db_reply_identity_and_duplicate_conflict(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    _clock(monkeypatch)
    row = _bar(D2)
    bad = {
        "missing": {k: y for k, y in row.items() if k != "dm"},
        "wrong": row | {"dm": "999992.SH"},
        "conflicting": row | {"code": "999993.SH"},
        "duplicate": _bar(D2, "41"),
    }
    payload = [bad[case]] if case != "duplicate" else [row, bad[case]]
    with world.begin() as conn:
        with pytest.raises(ValueError, match="mairui_hfq_malformed"):
            persist_hfq(conn, OWNER, LICENCE, CODE, D2, D2, _json(payload), FETCHED)
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 0


def _phase(
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    *,
    source: Any = None,
    now: Any = None,
    request_cap: int = 1,
) -> batch.PhaseContext:
    monkeypatch.setattr(batch.adjustment_sources, "check_stop", lambda: None)
    monkeypatch.setattr(batch, "_halted", lambda *_, **__: False)
    if source is not None:
        with engine.begin() as conn:
            conn.execute(insert(pipeline_runs).values(
                kind="daily_batch", step="daily_bars.fetch", status="ok", run_date=D2,
                started_at=stamp(D2, 15), finished_at=stamp(D2, 17),
                stats={"user_id": str(OWNER)},
            ))
    return batch.PhaseContext(
        engine,
        OWNER,
        LICENCE,
        D2,
        D1,
        None,
        "close",
        batch._at(D2, 17, 28, 30),
        SimpleNamespace(),
        lambda: True,
        now or (lambda: NOW),
        lambda _: None,
        source or Mock(side_effect=AssertionError("unexpected source")),
        batch.RequestBudget(request_cap),
    )


def _source_factory(run: Any, *, expected: Priority = Priority.P1) -> Any:
    def build(*args: Any, priority: Priority) -> Any:
        assert priority == expected
        _, _, _, _, now, authorize, begin, receive, deadline = args

        def jnfh(code: str) -> egress.EgressResult:
            return run(code, now, authorize, begin, receive, deadline)

        def db(code: str, start: date, end: date) -> egress.EgressResult:
            assert start <= end
            return jnfh(code)

        return SimpleNamespace(jnfh=jnfh, hs_history_db=db)

    return build


def _reply() -> egress.EgressResult:
    return egress.EgressResult(200, [], Signal.OK, [])


def test_cap_counts_new_attempts_and_last_attempt_can_still_recheck(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def send(code: str, now: Any, authorize: Any, begin: Any, receive: Any, deadline: Any) -> Any:
        assert code == CODE and now() < deadline
        authorize()
        begin()
        authorize()
        begin()
        authorize()
        receive(b"[]")
        return _reply()

    request = Mock(side_effect=send)
    ctx = _phase(world, monkeypatch, source=_source_factory(request))
    assert ctx._fetch(CODE, None)[0] == b"[]"
    assert ctx.budget.used == 1
    with pytest.raises(ValueError, match="cap_overflow_deferred"):
        ctx._fetch(CODE, D1)
    request.assert_called_once()


@pytest.mark.parametrize(
    "reason,outcome,attempts",
    [
        ("single_egress_not_held", "mairui_egress_busy", 4),
        ("higher_priority_pending", "mairui_egress_busy", 1),
        ("core_denied", "mairui_egress_busy", 1),
        ("core_unavailable", "mairui_egress_busy", 1),
        ("wire_authorization_denied", "mairui_egress_busy", 1),
        ("shared_pause", "mairui_rate_or_pause_denied", 1),
        ("shared_rate_limited", "mairui_rate_or_pause_denied", 1),
        ("halt_present", "halt_present", 1),
    ],
)
def test_presend_refusal_forbids_wire(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    outcome: str,
    attempts: int,
) -> None:
    wire = Mock()
    preflight = Mock(side_effect=egress.EgressDenied(reason))

    def send(code: str, now: Any, authorize: Any, begin: Any, receive: Any, deadline: Any) -> Any:
        preflight()
        begin()
        wire(code)
        receive(b"[]")
        return _reply()

    ctx = _phase(world, monkeypatch, source=_source_factory(send))
    with pytest.raises(ValueError, match=outcome):
        ctx._fetch(CODE, None)
    assert preflight.call_count == attempts and ctx.budget.used == 0
    wire.assert_not_called()


@pytest.mark.parametrize(
    "late,outcome",
    [
        (False, "mairui_upstream_timeout_db"),
        (True, "derivation_outside_cutoff"),
    ],
)
def test_inflight_timeout_never_retries(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    late: bool,
    outcome: str,
) -> None:
    seen = [batch._at(D2, 17, 28, 20)]
    retry_request = Mock(side_effect=AssertionError("unexpected retry"))

    def send(code: str, now: Any, authorize: Any, begin: Any, receive: Any, deadline: Any) -> Any:
        if call.call_count > 1:
            retry_request()
        authorize()
        begin()
        seen[0] = stamp(D2, 31) if late else batch._at(D2, 17, 28, 40)
        raise DailyHaltError("fictional_timeout")

    call = Mock(side_effect=send)
    ctx = _phase(world, monkeypatch, source=_source_factory(call), now=lambda: seen[0])
    with pytest.raises(ValueError, match=outcome):
        ctx._fetch(CODE, D1)
    assert ctx.budget.used == 1
    retry_request.assert_not_called()


def test_cap_four_reports_fifth_and_preserves_holding_priority(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    _phase(world, monkeypatch)
    codes = [f"99999{i}.SH" for i in range(1, 6)]
    with world.begin() as conn:
        conn.execute(
            insert(securities),
            [
                {
                    "code": code,
                    "name": "Fictional",
                    "type": "stock",
                    "exchange": "SH",
                    "board": "main",
                    "listing_status": "listed",
                }
                for code in codes[1:]
            ],
        )
        conn.execute(
            insert(watchlist_items),
            [{"user_id": OWNER, "security_code": code} for code in codes[1:]],
        )
    monkeypatch.setattr(batch, "select_account", lambda *_: uuid4())
    monkeypatch.setattr(batch, "_account", lambda *_: SimpleNamespace(positions={codes[3]: 1}))
    calls = []

    def send(code: str, now: Any, authorize: Any, begin: Any, receive: Any, deadline: Any) -> Any:
        authorize()
        begin()
        calls.append(code)
        receive(b"[]")
        return _reply()

    result = batch.run_vendor_adjustment_batch(
        world,
        SimpleNamespace(),
        owner=OWNER,
        anchor=D2,
        start=D1,
        phase="prefetch",
        enabled=lambda: True,
        cap=4,
        clock=lambda: batch._at(D2, 16, 0),
        pause=lambda _: None,
        source_factory=_source_factory(send, expected=Priority.P2),
    )
    assert calls == [codes[3], *codes[:3]]
    assert (result.status, result.passed, result.universe, result.requests) == ("partial", 4, 5, 4)
    assert result.outcomes[codes[4]] == "cap_overflow_deferred"


@pytest.mark.parametrize("late_commit", [False, True])
def test_close_rolls_back_before_commit_or_stays_unpublished_after_commit(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    late_commit: bool,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world)
    clock = [NOW]
    if late_commit:
        observed = publication._seen_committed_at

        def witness(conn: Connection) -> datetime:
            assert _versions(conn, "adjust_factor")
            observed(conn)
            return stamp(D2, 30)

        monkeypatch.setattr(publication, "_seen_committed_at", witness)
    else:
        store = af._store

        def late(*args: Any, **kwargs: Any) -> UUID:
            ident = store(*args, **kwargs)
            clock[0] = stamp(D2, 30)
            return ident

        monkeypatch.setattr(af, "_store", late)
        monkeypatch.setattr(af, "_persisted_at", lambda _: clock[0])
    with pytest.raises(ValueError, match="derivation_outside_cutoff"):
        daily.produce_vendor_close(
            world,
            owner=OWNER,
            licence=LICENCE,
            code=CODE,
            start=D1,
            anchor=D2,
            package=package,
        )
    with world.begin() as conn:
        assert len(_versions(conn, "adjust_factor")) == int(late_commit)
        assert (
            conn.scalar(
                select(func.count())
                .select_from(pipeline_runs)
                .where(
                    pipeline_runs.c.step == publication.PUBLICATION_STEP,
                )
            )
            == 0
        )
        heads, _ = publication.report_selection(conn, OWNER, LICENCE, {CODE}, D2, stamp(D2, 30))
        assert heads == []
        item = {
            "security_code": CODE,
            "bars": [{"trade_date": str(d), "close": "20", "is_final": True} for d in (D1, D2)],
        }
        freeze(conn, OWNER, LICENCE, [item], [str(D1), str(D2)], stamp(D2, 30))
        assert "report_adjustment" not in item


@pytest.mark.parametrize("late", [False, True])
def test_response_settlement_respects_hard_cutoff(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    late: bool,
) -> None:
    at = [batch._at(D2, 17, 28, 20)]

    def send(code: str, now: Any, authorize: Any, begin: Any, receive: Any, deadline: Any) -> Any:
        begin()
        authorize()
        at[0] = batch._at(D2, 17, 28, 29)
        receive(b"[]")
        at[0] = stamp(D2, 30) if late else batch._at(D2, 17, 29, 40)
        return _reply()

    ctx = _phase(world, monkeypatch, source=_source_factory(send), now=lambda: at[0])
    if late:
        with pytest.raises(ValueError, match="derivation_outside_cutoff"):
            ctx._fetch(CODE, None)
    else:
        assert ctx._fetch(CODE, None) == (b"[]", batch._at(D2, 17, 28, 29))
    assert ctx.budget.used == 1


def test_claimed_request_forbids_wire_when_cutoff_moves_after_claim(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at = [batch._at(D2, 17, 28, 28)]
    wire = Mock(side_effect=AssertionError("wire must be skipped"))

    def send(code: str, now: Any, authorize: Any, begin: Any, receive: Any, deadline: Any) -> Any:
        begin()
        at[0] = deadline
        authorize()
        wire(code)
        receive(b"[]")
        return _reply()

    ctx = _phase(world, monkeypatch, source=_source_factory(send), now=lambda: at[0])
    with pytest.raises(ValueError, match="derivation_outside_cutoff"):
        ctx._fetch(CODE, None)
    assert ctx.budget.used == 1
    wire.assert_not_called()


def test_close_reuses_prefetch_and_publishes_via_batch_entry(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    _phase(world, monkeypatch)
    _persist_zero(world, ())
    with world.begin() as conn:
        conn.execute(
            insert(pipeline_runs).values(
                kind="daily_batch",
                step="daily_bars.fetch",
                status="ok",
                run_date=D2,
                started_at=stamp(D2, 11),
                finished_at=stamp(D2, 16),
                stats={"user_id": str(OWNER)},
            )
        )
    jnfh_request = Mock(side_effect=AssertionError("prefetch should be reused"))
    db_request = Mock()

    def source(*args: Any, priority: Priority) -> Any:
        assert priority == Priority.P1
        _, _, _, _, _, authorize, begin, receive, deadline = args

        def db(code: str, start: date, end: date) -> egress.EgressResult:
            assert (code, start, end) == (CODE, PREV, D2)
            assert deadline == batch._at(D2, 17, 28, 30)
            authorize()
            begin()
            db_request(code)
            receive(_json([_bar(day) for day in (PREV, D1, D2)]))
            return _reply()

        return SimpleNamespace(jnfh=jnfh_request, hs_history_db=db)

    result = batch.run_vendor_adjustment_batch(
        world,
        SimpleNamespace(),
        owner=OWNER,
        anchor=D2,
        start=D1,
        phase="close",
        enabled=lambda: True,
        clock=lambda: NOW,
        pause=lambda _: None,
        source_factory=source,
    )
    jnfh_request.assert_not_called()
    db_request.assert_called_once_with(CODE)
    assert result.outcomes == {CODE: "adjustment_factor_registered"}
    assert result.requests == result.passed == 1
    with world.begin() as conn:
        heads, batch_id = publication.report_selection(
            conn,
            OWNER,
            LICENCE,
            {CODE},
            D2,
            stamp(D2, 30),
        )
        assert len(heads) == 1 and batch_id == result.id


def test_bad_code_response_does_not_discard_earlier_or_later_facts(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    _phase(world, monkeypatch)
    codes = [CODE, "999992.SH", "999993.SH"]
    with world.begin() as conn:
        conn.execute(
            insert(securities),
            [
                {
                    "code": code,
                    "name": "Fictional",
                    "type": "stock",
                    "exchange": "SH",
                    "board": "main",
                    "listing_status": "listed",
                }
                for code in codes[1:]
            ],
        )
        conn.execute(
            insert(watchlist_items),
            [{"user_id": OWNER, "security_code": code} for code in codes[1:]],
        )

    def send(code: str, now: Any, authorize: Any, begin: Any, receive: Any, deadline: Any) -> Any:
        authorize()
        begin()
        receive(b'{"fixture":"invalid"}' if code == codes[1] else b"[]")
        return _reply()

    result = batch.run_vendor_adjustment_batch(
        world,
        SimpleNamespace(),
        owner=OWNER,
        anchor=D2,
        start=D1,
        phase="prefetch",
        enabled=lambda: True,
        clock=lambda: batch._at(D2, 16, 0),
        pause=lambda _: None,
        source_factory=_source_factory(send, expected=Priority.P2),
    )
    assert result.outcomes == {
        codes[0]: "jnfh_ready",
        codes[1]: "mairui_jnfh_malformed",
        codes[2]: "jnfh_ready",
    }
    assert (result.status, result.passed, result.universe, result.requests) == ("partial", 2, 3, 3)
    with world.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 2


def test_prior_trading_day_withdrawal_can_transition_to_zero(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch, D1)
    with world.begin() as conn:
        got = stamp(D1, 16)
        persist_jnfh(conn, OWNER, LICENCE, CODE, D1, _json([_event(D1)]), got, floor=START)
        persist_jnfh(conn, OWNER, LICENCE, CODE, D1, b"[]", got + timedelta(seconds=1), floor=START)
        rows = _versions(conn, "ex_rights")
        assert len(rows) == 2 and any(row.payload.get("retracted") for row in rows)
    _clock(monkeypatch)
    package = _persist_zero(world)
    assert daily.produce_vendor_close(
        world,
        owner=OWNER,
        licence=LICENCE,
        code=CODE,
        start=D1,
        anchor=D2,
        package=package,
        floor=START,
    )


@pytest.mark.parametrize("blocked", ["disabled", "too_early", "closed"])
def test_batch_gate_forbids_gateway_before_phase_is_ready(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
    blocked: str,
) -> None:
    from app.db.tables.market import trading_calendar

    if blocked == "closed":
        with world.begin() as conn:
            conn.execute(
                update(trading_calendar).where(trading_calendar.c.date == D2).values(is_open=False)
            )
    prepare = Mock(side_effect=AssertionError("phase cannot dispatch"))
    tick = batch._at(D2, 17, 20, 59) if blocked == "too_early" else NOW
    result = batch.run_vendor_adjustment_batch(
        world,
        SimpleNamespace(),
        owner=OWNER,
        anchor=D2,
        start=D1,
        phase="close",
        enabled=lambda: blocked != "disabled",
        clock=lambda: tick,
        source_factory=prepare,
    )
    assert result.status == ("disabled" if blocked == "disabled" else "failed")
    assert result.requests == 0
    prepare.assert_not_called()


def test_receipt_loss_before_pin_rolls_back_derived_version(
    world: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world)
    store = af._store

    def missing_receipt(conn: Connection, *args: Any, **kwargs: Any) -> UUID:
        version = store(conn, *args, **kwargs)
        # Force the retention race after the last read using only the disposable fixture.
        conn.execute(raw_payloads.delete().where(r.endpoint != "/hscp/jnfh/{code}/"))
        return version

    monkeypatch.setattr(af, "_store", missing_receipt)
    with pytest.raises(VendorRefusedError, match="zero_event_db_receipt_mismatch"):
        daily.produce_vendor_close(
            world,
            owner=OWNER,
            licence=LICENCE,
            code=CODE,
            start=D1,
            anchor=D2,
            package=package,
        )
    with world.begin() as conn:
        assert _versions(conn, "adjust_factor") == []
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 2
