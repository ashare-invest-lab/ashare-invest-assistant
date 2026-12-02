"""S2-2 JNFH same-package proof, origin-member check, hole-free calendar, and edge reconciliation."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    daily_bars,
    ex_rights_events,
    raw_payloads,
    trading_calendar,
)
from app.db.tables.users import users
from app.features import horizon_adjust_factors as af
from app.ingest.adjusted_jnfh_package import (
    JNFH,
    decode_verified_receipt,
    encode_json,
    jnfh_params_hash,
    latest_verified_jnfh_package,
    parse_jnfh_package,
    reconcile_bars,
    sha256_hex,
    verify_jnfh_dependency_proof,
)
from sqlalchemy import delete, insert, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.unit.test_minute_bars_today import block_live_io
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CODE = "999991.SH"
USER_A = UUID("00000000-0000-4000-8000-0000000000c1")
USER_B = UUID("00000000-0000-4000-8000-0000000000c2")
LIC_A = UUID("00000000-0000-4000-8000-0000000000d1")
LIC_B = UUID("00000000-0000-4000-8000-0000000000d2")
D10, D11, D12, D15, D16 = (date(2026, 6, d) for d in (10, 11, 12, 15, 16))
NONE_5 = ((D10, Decimal(40)), (D11, Decimal(40)), (D12, Decimal(22)), (D15, Decimal(11)), (D16, Decimal(12)))
HFQ_5 = ((D10, Decimal(40)), (D11, Decimal(40)), (D12, Decimal(44)), (D15, Decimal(44)), (D16, Decimal(48)))
EV1 = {"sdate": "2026-06-10", "cdate": "2026-06-12", "give": "10", "change": "0", "send": "0", "line": "实施"}
EV2 = {"sdate": "2026-06-12", "cdate": "2026-06-15", "give": "10", "change": "0", "send": "0", "line": "实施"}


@pytest.fixture(autouse=True)
def isolated_io(monkeypatch, tmp_path):
    block_live_io(monkeypatch, tmp_path)


def at(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 6, day, hour, 45, tzinfo=UTC)


def seed_world(conn, *, none_prices=NONE_5, hfq_prices=HFQ_5) -> None:
    for uid, lid, name, hm in ((USER_A, LIC_A, "s2p2_a", b"a"), (USER_B, LIC_B, "s2p2_b", b"b")):
        conn.execute(
            pg_insert(users)
            .values(id=uid, username=name, role="user", status="approved", password_hash="x")
            .on_conflict_do_nothing(index_elements=[users.c.id])
        )
        conn.execute(
            pg_insert(user_data_licences)
            .values(
                id=lid, user_id=uid, provider="mairui", ciphertext=b"x",
                seal_key_version=1, licence_hmac=hm, tier="free", status="active",
            )
            .on_conflict_do_nothing(index_elements=[user_data_licences.c.id])
        )
    for adj, series in (("none", none_prices), ("hfq", hfq_prices)):
        for d, price in series:
            conn.execute(
                insert(daily_bars).values(
                    code=CODE, trade_date=d, adj_type=adj, close=price,
                    source="mairui", source_licence_id=LIC_A, fetched_at=at(d.day, 8),
                )
            )
    open_set = {d for d, _ in none_prices}
    cur = min(open_set)
    while cur <= max(open_set):
        conn.execute(insert(trading_calendar).values(date=cur, is_open=cur in open_set))
        cur += timedelta(days=1)


def insert_jnfh(
    conn, rows: list[dict], *, fetched_at: datetime, registered_at: datetime | None = None,
    licence_id: UUID = LIC_A, insert_events: bool = True, raw_override: UUID | None = None,
) -> UUID:
    body_text = encode_json(rows)
    _, events = parse_jnfh_package(rows, code=CODE, licence_id=licence_id)
    raw_id = conn.scalar(
        insert(raw_payloads)
        .values(
            endpoint=JNFH, params_hash=jnfh_params_hash(licence_id, CODE), body=rows,
            body_hash=sha256_hex(body_text), status="200:processed",
            fetched_at=fetched_at, pinned=bool(events),
        )
        .returning(raw_payloads.c.id)
    )
    if insert_events:
        for ev in events:
            conn.execute(
                pg_insert(ex_rights_events)
                .values(
                    code=CODE, ex_date=ev.ex_date, source="mairui_jnfh",
                    announced_on=ev.announced_on, source_licence_id=licence_id,
                    raw_payload_id=raw_override or raw_id, snapshot_sha256=ev.event_digest,
                    registered_at=registered_at or fetched_at, cash_per_share=ev.cash_per_share,
                    rights_price=ev.rights_price, bonus_ratio=ev.bonus_ratio,
                    rights_ratio=ev.rights_ratio,
                )
                .on_conflict_do_nothing()
            )
    return raw_id


def test_parse_package_validation_conflicts_and_order_invariance() -> None:
    sha_ab, ev_ab = parse_jnfh_package([EV1, EV2], code=CODE, licence_id=LIC_A)
    sha_ba, ev_ba = parse_jnfh_package([EV2, EV1, EV1], code=CODE, licence_id=LIC_A)
    assert sha_ab == sha_ba and ev_ab == ev_ba and len(ev_ab) == 2
    assert ev_ab[0].event_digest != ev_ab[1].event_digest != sha_ab

    conflict = {**EV1, "give": "5"}
    for pair in ([EV1, conflict], [conflict, EV1]):
        with pytest.raises(ValueError, match="conflicting dividend event"):
            parse_jnfh_package(pair, code=CODE, licence_id=LIC_A)
    for bad, msg in (
        ("not-a-list", "invalid dividend payload"),
        (["bad-row"], "invalid dividend row"),
        ([{**EV1, "code": "999992.SH"}], "dividend identity mismatch"),
        ([{**EV1, "give": "-1"}], "negative distribution"),
    ):
        with pytest.raises(ValueError, match=msg):
            parse_jnfh_package(bad, code=CODE, licence_id=LIC_A)
    with pytest.raises(ValueError, match="qualified SH/SZ"):
        parse_jnfh_package([EV1], code="920991.BJ", licence_id=LIC_A)
    assert decode_verified_receipt(body_text=None, body_hash="a" * 64, code=CODE, licence_id=LIC_A) is None
    assert decode_verified_receipt(body_text="[]", body_hash="bad", code=CODE, licence_id=LIC_A) is None
    # S2-2 keeps Horizon mairui_jnfh disabled.
    assert af._legal_source(SimpleNamespace(kind="ex_rights", source="mairui_jnfh", scope="per_licence")) is False


def test_same_package_retransmit_reorder_revision_and_dependency_proof(
    isolated_pg,  # noqa: F811
):
    with isolated_pg.begin() as conn:
        seed_world(conn)
        r1 = insert_jnfh(conn, [EV1, EV2], fetched_at=at(16, 10))
        pkg1 = latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 10))
        assert pkg1 is not None and pkg1.receipt_id == r1 and len(pkg1.events) == 2
        span = reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg1, seen=at(16, 10))
        assert span is not None and span.trade_dates == (D10, D11, D12, D15, D16)
        assert [e["observed_step"] for e in span.edge_audits] == [
            "1.000000", "2.000000", "2.000000", "1.000000",
        ]

        # Retransmit & reversed order keep origin r1 and identical package_sha256.
        insert_jnfh(conn, [EV2, EV1], fetched_at=at(16, 11))
        pkg_re = latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 11))
        assert pkg_re is not None and pkg_re.package_sha256 == pkg1.package_sha256
        assert pkg_re.receipt_id == r1 and pkg_re.fetched_at == at(16, 10)

        # Dependency proof passes for matching owner/licence/package/origin; fails on wrong owner/licence/future.
        ev0 = pkg1.events[0]
        dep_payload = {
            "code": CODE, "snapshot_sha256": pkg1.package_sha256,
            "event_snapshot_sha256": ev0.event_digest, "raw_payload_id": str(r1),
            "package_receipt_id": str(r1), "ex_date": ev0.ex_date.isoformat(),
            "cash_per_share": str(ev0.cash_per_share), "bonus_ratio": str(ev0.bonus_ratio),
            "rights_price": str(ev0.rights_price), "rights_ratio": str(ev0.rights_ratio),
        }
        assert verify_jnfh_dependency_proof(
            conn, user_id=USER_A, licence_id=LIC_A, code=CODE, payload=dep_payload, available_at=at(16, 10)
        )
        assert not verify_jnfh_dependency_proof(
            conn, user_id=USER_B, licence_id=LIC_A, code=CODE, payload=dep_payload, available_at=at(16, 10)
        )
        assert not verify_jnfh_dependency_proof(
            conn, user_id=USER_A, licence_id=LIC_A, code=CODE, payload=dep_payload, available_at=at(16, 9)
        )
        assert not verify_jnfh_dependency_proof(
            conn, user_id=USER_A, licence_id=LIC_A, code=CODE,
            payload=dep_payload | {"snapshot_sha256": "0" * 64}, available_at=at(16, 10),
        )

        # Revision creates distinct package_sha256 & new receipt_id; old cutoff keeps pkg1.
        ev2_rev = {**EV2, "give": "5"}
        r3 = insert_jnfh(conn, [EV1, ev2_rev], fetched_at=at(17, 10))
        pkg_old = latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 12))
        pkg_new = latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(17, 10))
        assert pkg_old is not None and pkg_old.package_sha256 == pkg1.package_sha256
        assert pkg_new is not None and pkg_new.receipt_id == r3 and pkg_new.package_sha256 != pkg1.package_sha256


def test_origin_membership_cross_package_and_tamper_refused(isolated_pg):  # noqa: F811
    with isolated_pg.begin() as conn:
        seed_world(conn)
        r_a = insert_jnfh(conn, [EV1], fetched_at=at(16, 9))
        # Cross-package split: only EV1 in r_a -> reconcile fails unexplained D12->D15 jump.
        pkg_a = latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 9))
        assert pkg_a is not None and reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg_a, seen=at(16, 9)) is None

        # Origin without member: EV2 mis-bound to r_a (which only has EV1), then full [EV1, EV2] arrives.
        _, parsed = parse_jnfh_package([EV1, EV2], code=CODE, licence_id=LIC_A)
        ev2 = parsed[1]
        conn.execute(
            insert(ex_rights_events).values(
                code=CODE, ex_date=ev2.ex_date, source="mairui_jnfh", announced_on=ev2.announced_on,
                source_licence_id=LIC_A, raw_payload_id=r_a, snapshot_sha256=ev2.event_digest,
                registered_at=at(16, 9), cash_per_share=ev2.cash_per_share,
                rights_price=ev2.rights_price, bonus_ratio=ev2.bonus_ratio, rights_ratio=ev2.rights_ratio,
            )
        )
        r_ab = insert_jnfh(conn, [EV1, EV2], fetched_at=at(16, 10), insert_events=False)
        assert latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 10)) is None
        bad_dep = {
            "code": CODE, "snapshot_sha256": parse_jnfh_package([EV1, EV2], code=CODE, licence_id=LIC_A)[0],
            "event_snapshot_sha256": ev2.event_digest, "raw_payload_id": str(r_a),
            "package_receipt_id": str(r_ab), "ex_date": ev2.ex_date.isoformat(),
            "cash_per_share": str(ev2.cash_per_share), "bonus_ratio": str(ev2.bonus_ratio),
            "rights_price": str(ev2.rights_price), "rights_ratio": str(ev2.rights_ratio),
        }
        assert not verify_jnfh_dependency_proof(
            conn, user_id=USER_A, licence_id=LIC_A, code=CODE, payload=bad_dep, available_at=at(16, 10)
        )

        # Fixing EV2's raw_payload_id to r_ab (which actually contains EV2) passes both checks.
        conn.execute(
            update(ex_rights_events).where(ex_rights_events.c.ex_date == D15).values(raw_payload_id=r_ab)
        )
        assert latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 10)) is not None
        assert verify_jnfh_dependency_proof(
            conn, user_id=USER_A, licence_id=LIC_A, code=CODE,
            payload=bad_dep | {"raw_payload_id": str(r_ab)}, available_at=at(16, 10),
        )


@pytest.mark.parametrize("tamper", ["endpoint", "params_hash", "status", "body_hash", "empty_body", "extra_event"])
def test_receipt_provenance_tamper_refused(isolated_pg, tamper):  # noqa: F811
    with isolated_pg.begin() as conn:
        seed_world(conn)
        if tamper == "empty_body":
            insert_jnfh(conn, [], fetched_at=at(16, 10))
        else:
            r1 = insert_jnfh(conn, [EV1, EV2], fetched_at=at(16, 10))
            if tamper == "endpoint":
                conn.execute(update(raw_payloads).values(endpoint="/hscp/jnfh/999992/"))
            elif tamper == "params_hash":
                conn.execute(update(raw_payloads).values(params_hash="0" * 64))
            elif tamper == "status":
                conn.execute(update(raw_payloads).values(status="200"))
            elif tamper == "body_hash":
                conn.execute(update(raw_payloads).values(body_hash="f" * 64))
            elif tamper == "extra_event":
                conn.execute(
                    insert(ex_rights_events).values(
                        code=CODE, ex_date=D16, source="mairui_jnfh", announced_on=D15,
                        source_licence_id=LIC_A, raw_payload_id=r1, snapshot_sha256="e" * 64,
                        registered_at=at(16, 10), cash_per_share=0, rights_price=0,
                        bonus_ratio=1, rights_ratio=0,
                    )
                )
        assert latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 11)) is None


def test_calendar_unknown_vs_closed_and_edge_reconcile_tolerance(isolated_pg):  # noqa: F811
    with isolated_pg.begin() as conn:
        seed_world(conn)
        insert_jnfh(conn, [EV1, EV2], fetched_at=at(16, 10))
        pkg = latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=at(16, 10))
        assert pkg is not None

        # Unknown missing calendar day 06-11 refused even when 06-11 bars exist.
        conn.execute(delete(trading_calendar).where(trading_calendar.c.date == D11))
        assert reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg, seen=at(16, 10)) is None

        # Explicit is_open=False closed holiday skips 06-11 and binds 06-12 to true prior open day 06-10.
        conn.execute(insert(trading_calendar).values(date=D11, is_open=False))
        span_closed = reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg, seen=at(16, 10))
        assert span_closed is not None and span_closed.trade_dates == (D10, D12, D15, D16)

        # Restore 06-11 open; verify foreign-licence middle hfq, jump 60, outside tol 0.02 refused, 0.0045 accepted.
        conn.execute(update(trading_calendar).where(trading_calendar.c.date == D11).values(is_open=True))
        conn.execute(update(daily_bars).where(daily_bars.c.trade_date == D15, daily_bars.c.adj_type == "hfq").values(source_licence_id=LIC_B))
        assert reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg, seen=at(16, 10)) is None
        conn.execute(update(daily_bars).where(daily_bars.c.trade_date == D15, daily_bars.c.adj_type == "hfq").values(source_licence_id=LIC_A))

        conn.execute(update(daily_bars).where(daily_bars.c.trade_date == D11, daily_bars.c.adj_type == "hfq").values(close=Decimal(60)))
        assert reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg, seen=at(16, 10)) is None
        conn.execute(update(daily_bars).where(daily_bars.c.trade_date == D11, daily_bars.c.adj_type == "hfq").values(close=Decimal(40)))

        conn.execute(update(daily_bars).where(daily_bars.c.trade_date == D12, daily_bars.c.adj_type == "hfq").values(close=Decimal("43.956")))
        assert reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg, seen=at(16, 10)) is None

        for d, val in ((D12, Decimal("43.99")), (D15, Decimal("43.99")), (D16, Decimal("47.99"))):
            conn.execute(update(daily_bars).where(daily_bars.c.trade_date == d, daily_bars.c.adj_type == "hfq").values(close=val))
        span_tol = reconcile_bars(conn, code=CODE, licence_id=LIC_A, pkg=pkg, seen=at(16, 10))
        assert span_tol is not None and Decimal(0) < Decimal(span_tol.edge_audits[1]["diff_yuan"]) <= Decimal("0.01")


def test_announcement_0930_shanghai_blocks_both_package_and_dependency_at_0929(
    isolated_pg,  # noqa: F811
):
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    t0928 = datetime(2026, 6, 12, 9, 28, tzinfo=sh)
    t0929 = datetime(2026, 6, 12, 9, 29, tzinfo=sh)
    t0930 = datetime(2026, 6, 12, 9, 30, tzinfo=sh)
    with isolated_pg.begin() as conn:
        seed_world(conn)
        r1 = insert_jnfh(conn, [EV1, EV2], fetched_at=t0928, registered_at=t0928)
        pkg_sha, parsed = parse_jnfh_package([EV1, EV2], code=CODE, licence_id=LIC_A)
        ev2 = parsed[1]  # announced_on = 2026-06-12 -> visible at 09:30 Shanghai
        dep_b = {
            "code": CODE, "snapshot_sha256": pkg_sha, "event_snapshot_sha256": ev2.event_digest,
            "raw_payload_id": str(r1), "package_receipt_id": str(r1),
            "ex_date": ev2.ex_date.isoformat(), "cash_per_share": str(ev2.cash_per_share),
            "bonus_ratio": str(ev2.bonus_ratio), "rights_price": str(ev2.rights_price),
            "rights_ratio": str(ev2.rights_ratio),
        }
        assert latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=t0929) is None
        assert not verify_jnfh_dependency_proof(
            conn, user_id=USER_A, licence_id=LIC_A, code=CODE, payload=dep_b, available_at=t0929
        )
        assert latest_verified_jnfh_package(conn, code=CODE, licence_id=LIC_A, seen=t0930) is not None
        assert verify_jnfh_dependency_proof(
            conn, user_id=USER_A, licence_id=LIC_A, code=CODE, payload=dep_b, available_at=t0930
        )
