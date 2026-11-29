# ruff: noqa: S101 -- test assertions
"""Only fictional evidence, in a newly migrated local temporary database per case."""

import socket
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, func, insert, select, update
from sqlalchemy.exc import DBAPIError
from src.backend.tests.test_tb172b1a_horizon_versions_pg import world as pg_world  # noqa: F401
from tests.backend.unit.test_gdata_a1b_adjust_factors import (
    END,
    FIRST,
    LICENCE,
    NOW,
    OWNER,
    PRIOR,
    SECOND,
    SHA,
    payload,
)

from app.db.tables.horizon import horizon_input_versions as table
from app.db.tables.users import users
from app.features import horizon_adjust_factors as af
from app.features.pipeline import prepare

D1, D2, T = map(date.fromisoformat, (FIRST, SECOND, END))
EARLY = NOW - timedelta(days=8)
IDENTITY = {"user_id": OWNER, "licence_id": LICENCE, "code": "600000"}
MICRO = timedelta(microseconds=1)


@pytest.fixture
def conn(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    with request.getfixturevalue("pg_world").engine.begin() as db:
        for owner in (OWNER, UUID(int=333)):
            db.execute(insert(users).values(id=owner, username="fictional_" + str(owner.int),
                       role="user", status="approved", password_hash="unusable"))  # noqa: S106
        def denied(*args: object, **kwargs: object) -> None:
            pytest.fail("unexpected egress")
        monkeypatch.setattr(socket.socket, "connect", denied)
        monkeypatch.setattr(socket, "getaddrinfo", denied)
        monkeypatch.setattr(af, "_persisted_at", lambda _: NOW)
        yield db


def dependency(db: Connection, kind: str = "ex_rights", *, sha: str = SHA, day: date | None = None,
               body: af.Payload | None = None, **changes: Any) -> UUID:  # noqa: ANN401
    event = kind == "ex_rights"
    day = day or (D2 if event else D1)
    raw = ({"snapshot_sha256": sha, "ex_date": str(day), "cash_per_share": "1", "rights_price": "0",
            "bonus_ratio": "0", "rights_ratio": "0"} if event else
           {"adj_type": "none", "trade_date": str(day), "close": "10", "pre_close": "500"})
    values = {**IDENTITY, "licence_id": None if event else LICENCE,
              "scope": "public" if event else "per_licence", "kind": kind,
              "source": "tdx_gbbq" if event else "mairui", "data_date": day,
              "source_key": sha if event else "none", "transform_version": "identity",
              "source_version": "synthetic", "available_at": EARLY, "first_seen_at": EARLY,
              "payload": {**(raw if body is None else body), "persisted_receipt": "fictional"},
              "dependency_ids": [], "computed_at": None, "supersedes_id": None, **changes}
    return db.scalar(insert(table).values(**values, version_hash=af.horizon_hash_v1(values),
                                          id=uuid4()).returning(table.c.id))


@pytest.fixture
def deps(conn: Connection) -> list[UUID]:
    return [dependency(conn, day=D1), dependency(conn, "daily_bar", day=date.fromisoformat(PRIOR))]


def register(conn: Connection, deps: list[UUID], **changes: Any) -> UUID:  # noqa: ANN401
    fields = dict(**IDENTITY, data_date=D1, source_key="cumulative", source_version=SHA,
                  payload=payload(), transform_version="v1", dependency_ids=deps)
    return af.register_version(conn, **(fields | changes))


def read(conn: Connection, **changes: Any) -> af.FactorBundle:  # noqa: ANN401
    args = dict(**IDENTITY, dates=[D1, D2], as_of=NOW, snapshot_sha256=SHA)
    return af.read_adjustment_factors(conn, **(args | changes))


def test_register_and_revision_visibility(conn: Connection, deps: list[UUID],
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    original = register(conn, deps)
    assert isinstance(original, UUID)
    assert register(conn, deps[::-1]) == original
    row = conn.execute(select(table).where(table.c.id == original)).one()
    content = {k: v for k, v in row._mapping.items()
               if k not in {"id", "version_hash", "recorded_at"}}
    assert af.horizon_hash_v1(content) == row.version_hash
    assert row.first_seen_at == row.available_at == row.computed_at == NOW
    assert conn.scalar(select(func.count()).where(table.c.kind == "adjust_factor")) == 1
    bundle = read(conn)
    assert bundle.factors == [dict(**v, available_at=NOW, version_id=original)
                              for v in payload()["factors"]]
    assert bundle.dependency_ids == sorted(deps)
    assert bundle.snapshot_sha256 == SHA
    assert bundle.coverage == {"coverage_start": FIRST, "coverage_end": END}
    assert read(conn, as_of=NOW-MICRO).gaps == [f"{af.MISSING}:{s}" for s in (FIRST, SECOND)]
    monkeypatch.setattr(af, "_persisted_at", lambda _: NOW+MICRO)
    revised = register(conn, deps, supersedes_id=original,
                       payload=payload() | {"factors": [{"date": FIRST, "value": "2"}]})
    assert read(conn) == bundle
    later = read(conn, as_of=NOW+MICRO)
    assert later.factors == [{"date": FIRST, "value": "2", "available_at": NOW+MICRO,
                              "version_id": revised}]
    assert later.gaps == [f"{af.MISSING}:{SECOND}"]
    assert conn.execute(select(table).where(table.c.id == original)).one() == row
    with pytest.raises(DBAPIError, match="immutable"), conn.begin_nested():
        conn.execute(update(table).where(table.c.id == original).values(payload={}))


def test_registration_rejections(conn: Connection, deps: list[UUID]) -> None:
    for changes in ({"dependency_ids": []}, {"dependency_ids": [deps[0]]},
                    {"dependency_ids": [deps[1]]}, {"dependency_ids": [uuid4()]},
                    {"kind": "vendor_factor"}, {"source": "mairui"}, {"source": "vendor_factor"},
                    {"user_id": UUID(int=333)}, {"licence_id": None}, {"licence_id": uuid4()},
                    {"supersedes_id": deps[0]},
                    {"payload": payload() | {"snapshot_sha256": "b"*64}},
                    {"dependency_ids": [*deps, dependency(conn, sha="b"*64)]},
                    {"dependency_ids": [*deps, dependency(conn, "vendor_factor")]}):
        with pytest.raises(ValueError, match=r"dependenc|reference_bar|kind_source|timezone|"
                                             "invalid_supersedes|snapshot_sha256"):
            register(conn, deps, **changes)
    assert not conn.scalar(select(table.c.id).where(table.c.kind == "adjust_factor"))


def test_dependency_unknown(conn: Connection, deps: list[UUID]) -> None:
    unknown = dependency(conn, "daily_bar", available_at=None)
    with pytest.raises(ValueError, match="dependency_visibility_unknown"):
        register(conn, [deps[0], unknown])


def test_boundary_isolation_and_unknown(conn: Connection, deps: list[UUID]) -> None:
    visible = NOW + MICRO
    late = dependency(conn, "daily_bar", available_at=visible, day=date.fromisoformat(PRIOR))
    vid = register(conn, [deps[0], late])
    row = conn.execute(select(table).where(table.c.id == vid)).one()
    assert row.first_seen_at == row.computed_at == NOW
    assert row.available_at == visible
    assert read(conn, as_of=visible).factors[0]["version_id"] == vid
    for changes in ({}, {"as_of": visible, "snapshot_sha256": "b"*64},
                    {"as_of": visible, "licence_id": None},
                    {"as_of": visible, "licence_id": uuid4()},
                    {"as_of": visible, "user_id": UUID(int=333)}):
        b = read(conn, **changes)
        assert b.factors == []
        assert len(b.gaps) == 2
    with pytest.raises(ValueError, match="timezone_required"):
        read(conn, as_of=NOW.replace(tzinfo=None))
    dependency(conn, "adjust_factor", source="derived", computed_at=EARLY, available_at=None,
               payload=payload(), code="other")
    assert read(conn, code="other").gaps == [f"{af.MISSING}:{s}" for s in (FIRST, SECOND)]


def prepared(bundle: af.FactorBundle) -> af.Payload:
    bar = dict.fromkeys(("open", "close", "low", "high"), "10")
    instrument = {"adjust": "none", "currency": "CNY", "price_unit": "CNY/share",
                  "amount_unit": "CNY",
                      "volume_unit": "share", "bars": [dict(**bar, trade_date=FIRST, is_final=True,
                                                      first_seen_at=EARLY.isoformat())]}
    return prepare(instrument, [FIRST], as_of=NOW, factors=af.to_prepare_factors(bundle),
                   registry={})


def test_empty_and_prepare(conn: Connection, deps: list[UUID]) -> None:
    original = register(conn, deps)
    assert prepared(read(conn))["series"]["f.close_qfq"] == [Decimal(10)/Decimal(".95")]
    anchor = read(conn, dates=[D1, T])
    assert anchor.factors[-1] == {"date": END, "value": "0.9500",
                                  "available_at": NOW, "version_id": original}
    assert anchor.gaps == []
    assert_prices(anchor, Decimal(10)/Decimal(".95"))
    register(conn, deps, supersedes_id=original, payload=payload() | {"factors": []})
    bundle = read(conn)
    assert bundle.dependency_ids == sorted(deps)
    assert not bundle.factors
    assert af.to_prepare_factors(bundle) == []
    result = prepared(bundle)
    assert result["series"]["f.close_qfq"] == [None]
    assert f"{af.MISSING}:{FIRST}" in result["gaps"]


def assert_prices(bundle: af.FactorBundle, expected: Decimal | None) -> None:
    series = prepared(bundle)["series"]
    assert all(series[f"f.{field}_qfq"] == [expected] for field in ("open", "high", "low", "close"))


def gate(conn: Connection, **changes: Any) -> af.GateResult:  # noqa: ANN401
    args = {"user_id": OWNER, "licence_id": LICENCE, "codes": ["600000", "other"],
            "window_first_day": D1, "T": T, "as_of": NOW, "snapshot_sha256": SHA}
    result = af.formal_rerun_gate(conn, **(args | changes))
    assert not result["other"]["ok"]
    return result["600000"]


def test_synthetic(conn: Connection, deps: list[UUID]) -> None:
    fake = {"scope": "synthetic", "source": "fake", "licence_id": None}
    event = dependency(conn, day=D1, **fake)
    bar = dependency(conn, "daily_bar", day=date.fromisoformat(PRIOR), **fake)
    vid = register(conn, [event, bar])
    stored = conn.execute(select(table.c.scope, table.c.licence_id).where(table.c.id == vid)).one()
    assert stored == ("synthetic", None)
    assert read(conn, licence_id=None).factors[0]["version_id"] == vid
    assert gate(conn)["gaps"] == [f"{af.MISSING}:{FIRST}"]
    with pytest.raises(ValueError, match="mixed_synthetic_dependency"):
        register(conn, [event, deps[1]])


@pytest.mark.parametrize("variant", ["valid", "end", "start", "issue", "undated", "mixed",
                                     "conflict", "late", "no_version", "missing_day"])
def test_formal_gate(conn: Connection, deps: list[UUID], variant: str) -> None:
    p = payload() | {
        "end": {"coverage_end": SECOND}, "start": {"coverage_start": SECOND},
        "issue": {"issues": [f"{af.MISSING}:{SECOND}"]}, "undated": {"issues": [af.MISSING]},
        "missing_day": {"factors": payload()["factors"][:1]},
    }.get(variant, {})
    if variant != "no_version":
        vid = register(conn, deps, payload=p)
    if variant in ("mixed", "conflict"):
        h = "b"*64 if variant == "mixed" else SHA
        other = dependency(conn, sha=h, day=D1, source_version="another")
        register(conn, [other, deps[1]], payload=p | {"snapshot_sha256": h})
        assert not read(conn).factors
        assert len(read(conn).gaps) == 2
    result = gate(conn, as_of=NOW-MICRO if variant == "late" else NOW)
    if variant == "valid":
        assert gate(conn, window_first_day=T)["recomputed"] is False
        assert_prices(read(conn, dates=[D1, D2, T]), Decimal(10)/Decimal(".95"))
        assert result == {"ok": True, "recomputed": True, "version_ids": [vid], "computed_at": NOW,
                              "available_at": NOW, "gaps": []}
    if variant in ("issue", "undated"):
        bundle = read(conn, dates=[D1, D2, T])
        blocked = [SECOND, END] if variant == "issue" else [FIRST, SECOND, END]
        assert bundle.gaps == [f"{af.MISSING}:{day}" for day in blocked]
        assert_prices(bundle, None)
    if variant == "end":
        prices = prepared(read(conn, dates=[D1, T]))
        assert prices["series"]["f.close_qfq"] == [None]
        assert f"{af.MISSING}:{FIRST}" in prices["gaps"]
    assert result["ok"] == (variant == "valid")
    gaps = {"valid": [], "issue": [SECOND, END], "undated": [FIRST, SECOND, END],
            "end": [END], "missing_day": [SECOND]}
    assert result["gaps"] == [f"{af.MISSING}:{day}" for day in gaps.get(variant, [FIRST])]


def produce(conn: Connection, deps: list[UUID], **changes: Any) -> UUID:  # noqa: ANN401
    args = dict(**IDENTITY, trade_dates=[D1, D2, T], ex_rights_version_ids=deps[:1],
                daily_bar_version_ids=deps[1:], transform_version="v1",
                algo_audit={"id": "fictional-algorithm"}, integrity_audit={"synthetic": True})
    return af.produce_adjust_factors(conn, **(args | changes))


def test_producer_raw_close_and_gaps(conn: Connection) -> None:
    deps = [dependency(conn), dependency(conn, "daily_bar")]
    def produced(**changes: Any) -> af.Payload:  # noqa: ANN401
        vid = produce(conn, deps, **changes)
        return conn.scalar(select(table.c.payload).where(table.c.id == vid))
    p = produced()
    assert p["issues"] == []
    assert p["snapshot_sha256"] == SHA
    assert [Decimal(v["value"]) for v in p["factors"]] == [1, Decimal(10)/9, Decimal(10)/9]
    exact = read(conn, dates=[D1, date(2026, 3, 3), T])
    assert exact.gaps == [f"{af.MISSING}:{FIRST}", f"{af.MISSING}:2026-03-03"]
    assert read(conn, dates=[D1]).factors == []  # 03-09 event, 03-02 anchor, 03-10 as_of.
    assert exact.factors[0]["date"] == END
    assert_prices(exact, None)
    incomplete = produced(trade_dates=[D2, T])
    assert incomplete["factors"] == []
    assert incomplete["issues"] == [f"{af.MISSING}:{s}" for s in (SECOND, END)]
    adjusted = dependency(conn, "daily_bar", body={"adj_type": "qfq"})
    late = dependency(conn, "daily_bar", available_at=NOW+MICRO)
    for changes in ({"licence_id": None}, {"daily_bar_version_ids": [late]},
                    {"daily_bar_version_ids": deps[:1], "ex_rights_version_ids": deps[1:]},
                    {"daily_bar_version_ids": [adjusted]},
                    {"ex_rights_version_ids": [dependency(conn, body={"snapshot_sha256": SHA})]}):
        with pytest.raises(ValueError, match=r"dependency|dependencies|reference_bar|invalid_date"):
            produced(**changes)


def test_invalid_persisted_evidence(conn: Connection, deps: list[UUID]) -> None:
    # A legacy SQL row can meet every table CHECK while citing a different snapshot.
    dependency(conn, "adjust_factor", source="derived", payload=payload(), computed_at=EARLY,
               dependency_ids=[*deps, dependency(conn, sha="b"*64)])
    assert read(conn).factors == []
    assert len(read(conn).gaps) == 2


def test_conflicting_retry(conn: Connection, deps: list[UUID],
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    vid = register(conn, deps)
    digest = conn.scalar(select(table.c.version_hash).where(table.c.id == vid))
    monkeypatch.setattr(af, "horizon_hash_v1", lambda obj: digest)
    with pytest.raises(ValueError, match="version_hash_conflict"):
        register(conn, deps, payload=payload() | {"issues": ["changed"]})


def test_producer_revisions(conn: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    deps = [dependency(conn), dependency(conn, "daily_bar")]
    independent = produce(conn, deps, trade_dates=[D1, D2])
    old = produce(conn, deps)
    corrected_bar = {"adj_type": "none", "trade_date": FIRST, "close": "20"}
    corrected = [deps[0], dependency(conn, "daily_bar", body=corrected_bar)]
    new = produce(conn, corrected)
    factor, = read(conn, dates=[T]).factors
    assert new != old
    assert factor["version_id"] == new
    assert Decimal(factor["value"]) == Decimal(20)/19
    monkeypatch.setattr(af, "_persisted_at", lambda _: NOW+MICRO)
    assert produce(conn, corrected) == new
    assert produce(conn, deps, trade_dates=[D1, D2]) == independent
    assert conn.scalar(select(table.c.supersedes_id).where(table.c.id == new)) == old


def test_cross_date_revision(conn: Connection, deps: list[UUID]) -> None:
    old = register(conn, deps)
    with pytest.raises(ValueError, match="invalid_supersedes"):
        register(conn, deps, data_date=T, supersedes_id=old)
    # A fictional legacy row must not retire another business day's version.
    dependency(conn, "adjust_factor", source="derived", data_date=T, source_key="cumulative",
               payload=payload() | {"coverage_start": END}, computed_at=NOW, available_at=NOW,
               dependency_ids=deps, supersedes_id=old)
    assert read(conn, dates=[D1]).factors[0]["version_id"] == old


@pytest.mark.parametrize("ex_date", [None, "invalid"])
def test_unknown_event(conn: Connection, deps: list[UUID], ex_date: str | None) -> None:
    body = {"snapshot_sha256": SHA} if ex_date is None else {"snapshot_sha256": SHA,
                                                            "ex_date": ex_date}
    ids = [dependency(conn, body=body), deps[1]]
    with pytest.raises(ValueError, match="invalid_date"):
        register(conn, ids)
    with pytest.raises(ValueError, match="invalid_date"):
        produce(conn, ids)
    dependency(conn, "adjust_factor", source="derived", payload=payload(), computed_at=NOW,
               available_at=NOW, dependency_ids=ids)
    assert read(conn).gaps == [f"{af.MISSING}:{s}" for s in (FIRST, SECOND)]
    assert not gate(conn)["ok"]


def test_future_trade_day(conn: Connection, deps: list[UUID]) -> None:
    future = T + timedelta(days=1)
    with pytest.raises(ValueError, match="future_trade_date"):
        register(conn, deps, payload=payload() | {"trade_dates": [*payload()["trade_dates"],
                                                                  str(future)]})
    with pytest.raises(ValueError, match="future_trade_date"):
        produce(conn, [dependency(conn), dependency(conn, "daily_bar")],
                trade_dates=[D1, D2, future])


def test_incomplete_calendar(conn: Connection) -> None:
    third, fourth = D1 + timedelta(days=1), D1 + timedelta(days=2)
    event = dependency(conn, day=fourth)
    bar = dependency(conn, "daily_bar", day=third,
                     body={"adj_type": "none", "trade_date": str(third), "close": "20"})
    with pytest.raises(ValueError, match="trade_dates_incomplete"):
        produce(conn, [event, dependency(conn, "daily_bar"), bar], trade_dates=[D1, fourth])


def test_db_persistence_clock(request: pytest.FixtureRequest) -> None:
    with request.getfixturevalue("pg_world").engine.begin() as db:
        before = db.scalar(select(func.clock_timestamp()))
        assert before <= af._persisted_at(db) <= db.scalar(select(func.clock_timestamp()))


def test_sparse_cannot_carry_ineffective_observation(conn: Connection) -> None:
    deps = [dependency(conn), dependency(conn, "daily_bar")]
    register(conn, deps, payload=payload() | {"factors": payload()["factors"][:1]})
    # Only the 03-02 observation exists, before the 03-09 event that this version depends on.
    assert read(conn, dates=[T]).gaps == [f"{af.MISSING}:{END}"]
