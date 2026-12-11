# ruff: noqa: S101 -- test assertions
"""Only fictional evidence, in a newly migrated local temporary database per case."""

import os
import socket
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, func, insert, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.db.tables.horizon import horizon_input_versions as table
from app.db.tables.users import users
from app.features import horizon_adjust_factors as af
from app.features.pipeline import prepare
from tests.backend.pg_drop_support import drop_database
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

D1, D2, T = map(date.fromisoformat, (FIRST, SECOND, END))
EARLY = NOW - timedelta(days=8)
IDENTITY = {"user_id": OWNER, "licence_id": LICENCE, "code": "600000"}
MICRO = timedelta(microseconds=1)


@pytest.fixture
def pg_world(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    url = make_url(preset)
    name = "tb172b1a_" + uuid4().hex
    try:
        admin = psycopg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False),
            autocommit=True,
            connect_timeout=3,
        )
    except psycopg.OperationalError:
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的测试 PostgreSQL", pytrace=False)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
            try:
                config = Config()
                config.set_main_option(
                    "script_location",
                    str(Path(__file__).resolve().parents[3] / "src/backend/migrations"),
                )
                monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
                command.upgrade(config, "head")
                yield engine
            finally:
                engine.dispose()
        finally:
            drop_database(admin, name)


@pytest.fixture
def conn(pg_world: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    with pg_world.begin() as db:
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
    seen = EARLY if event else datetime.combine(day, NOW.timetz())
    raw = ({"snapshot_sha256": sha, "ex_date": str(day), "cash_per_share": "1", "rights_price": "0",
            "bonus_ratio": "0", "rights_ratio": "0"} if event else
           {"adj_type": "none", "trade_date": str(day), "open": "9", "high": "11",
            "low": "8", "close": "10", "pre_close": "500"})
    values = {**IDENTITY, "licence_id": None if event else LICENCE,
              "scope": "public" if event else "per_licence", "kind": kind,
              "source": "tdx_gbbq" if event else "mairui", "data_date": day,
              "source_key": sha if event else "none", "transform_version": "identity",
              "source_version": "synthetic", "available_at": seen, "first_seen_at": seen,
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


@pytest.mark.parametrize("n", [2, 28])
def test_owned_report_freezes_only_compatible_factors(
    conn: Connection, monkeypatch: pytest.MonkeyPatch, n: int,
) -> None:
    from app.marketdata import daily_snapshot as owned
    from app.reports import adjustments, dimensions

    code = "999991.SH"
    monkeypatch.setitem(IDENTITY, "code", code)
    span = [T - timedelta(days=i) for i in range(50)]
    calendar = {d: d.weekday() < 5 for d in span}
    days = sorted(d for d in calendar if calendar[d])[-n:]
    ref = 0 if n == 2 else 11
    event = dependency(conn, day=days[ref+1])
    previous = dependency(conn, "daily_bar", day=days[ref])

    def produce_window(window: list[date]) -> UUID:
        return af.produce_adjust_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=code, trade_dates=window,
            ex_rights_version_ids=[event], daily_bar_version_ids=[previous],
            transform_version="v1", algo_audit={"test": True}, integrity_audit={"test": True},
        )

    bars = [SimpleNamespace(
        source="mairui", source_licence_id=LICENCE, trade_date=d, is_suspended=False,
        open=10, high=11, low=8, close=10, amount=None, volume=10, pre_close=None,
        fetched_at=datetime.combine(d, owned.FINAL_AFTER, owned.BEIJING),
    ) for d in days]
    monkeypatch.setattr(owned, "covered", lambda *_: True)
    monkeypatch.setattr(owned, "daily_universe", lambda *_: [code])
    monkeypatch.setattr(owned, "_calendar_dates", lambda *_: calendar)
    monkeypatch.setattr(owned, "_load_boards", lambda *_: {code: "main"})
    monkeypatch.setattr(owned, "_load_bars", lambda *_: {code: bars})
    for module in (owned, adjustments):
        monkeypatch.setattr(module, "active_licence_id", lambda *_: LICENCE)
    stamp = datetime.combine(T, owned.ANALYZE_AS_OF, owned.BEIJING)
    empty_id, _ = owned.build_owned_snapshot(conn, OWNER, T, now=stamp)
    version = produce_window(days)
    ident, _ = owned.build_owned_snapshot(conn, OWNER, T, now=stamp)
    assert ident != empty_id
    now = max(stamp, datetime.now(af.BEIJING))
    loaded = dimensions.load_inputs(conn, OWNER, code, T, now, {})
    assert loaded["sources"][0]["id"] == str(ident)
    raw = loaded["raw"]
    evidence = raw["report_adjustment"]
    assert "factors" not in raw
    assert str(LICENCE) not in str(evidence)
    assert evidence["version_id"] == str(version)
    assert evidence["snapshot_sha256"] == SHA != loaded["sources"][0]["hash"]
    assert set(evidence["dependency_ids"]) == {str(event), str(previous)}
    features = loaded["frame"]["features"]
    assert [features[f"f.{p}_qfq"] for p in ("high", "low", "close")] == [11, 8, 10]
    assert (features["f.rsi14"] is not None) == (n == 28)
    assert adjustments.frozen_factors(conn, OWNER, code, T, NOW - MICRO, raw) == []
    assert adjustments.frozen_factors(conn, UUID(int=333), code, T, now, raw) == []
    for bad in ({"factors": []}, {"version_id": "missing"}, {"version_hash": "changed"},
                {"snapshot_sha256": "changed"}, {"dependency_ids": []}, {"factors": [{}]}):
        altered = dict(raw, report_adjustment=evidence | bad)
        assert adjustments.frozen_factors(conn, OWNER, code, T, now, altered) == []
    malformed = {"security_code": code, "bars": [{"trade_date": str(days[ref])}]}
    adjustments.freeze(conn, OWNER, LICENCE, [malformed], list(map(str, days)), stamp)
    assert "report_adjustment" not in malformed
    adjustments.freeze(conn, OWNER, LICENCE, [], list(map(str, days)), stamp)
    if n == 28:
        with conn.begin_nested() as scenario:
            monkeypatch.setattr(af, "_persisted_at", lambda _: stamp)
            assert produce_window(days[:-3]) != version
            blocked_id, _ = owned.build_owned_snapshot(conn, OWNER, T, now=stamp)
            assert blocked_id not in {empty_id, ident}
            replay_at = max(now, datetime.now(af.BEIJING))
            replay = dimensions.load_inputs(conn, OWNER, code, T, replay_at, {})
            assert replay["sources"][0]["id"] == str(blocked_id)
            assert "report_adjustment" not in replay["raw"]
            assert not replay["frame_error"]
            assert replay["frame"]["features"]["f.rsi14"] is None
            assert replay["frame"]["features"]["f.close_qfq"] is None
            assert adjustments.frozen_factors(conn, OWNER, code, T, stamp - MICRO, raw)
            scenario.rollback()
    for active in (None, uuid4()):
        monkeypatch.setattr(adjustments, "active_licence_id", lambda *_, v=active: v)
        revoked = dimensions.load_inputs(conn, OWNER, code, T, now, {})
        assert revoked["frame"]["features"]["f.close_qfq"] is None
    monkeypatch.setattr(adjustments, "active_licence_id", lambda *_: LICENCE)
    bars[ref].close = 9
    changed, _ = owned.build_owned_snapshot(conn, OWNER, T, now=stamp)
    assert changed != ident
    newest = dimensions.load_inputs(conn, OWNER, code, T, max(now, datetime.now(af.BEIJING)), {})
    assert "report_adjustment" not in newest["raw"]
    bars[ref].close = 10
    # A late dependency revision cannot extend the report's fixed evidence cutoff.
    dependency(conn, "daily_bar", day=days[ref], supersedes_id=previous,
               available_at=stamp + MICRO)
    assert owned.build_owned_snapshot(conn, OWNER, T, now=stamp + MICRO)[0] == ident
    assert adjustments.frozen_factors(conn, OWNER, code, T, stamp + MICRO, raw)
    # A visible revision cannot be silently paired with the original factor.
    dependency(conn, "daily_bar", day=days[ref], supersedes_id=previous, available_at=stamp)
    assert adjustments.frozen_factors(conn, OWNER, code, T, stamp, raw) == []
    assert adjustments.frozen_factors(conn, OWNER, code, T, stamp - MICRO, raw)
    assert owned.build_owned_snapshot(conn, OWNER, T, now=stamp)[0] != ident
    newest = dimensions.load_inputs(conn, OWNER, code, T, max(now, datetime.now(af.BEIJING)), {})
    assert "report_adjustment" not in newest["raw"]


def test_report_rechecks_visible_material_heads(
    conn: Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.reports import adjustments

    code = "999991.SH"
    monkeypatch.setitem(IDENTITY, "code", code)
    monkeypatch.setattr(adjustments, "active_licence_id", lambda *_: LICENCE)
    days = [D1, D2, T]
    stamp = NOW + MICRO
    raw_bar = {"trade_date": FIRST, "is_final": True, "close": "10"}
    previous = dependency(conn, "daily_bar", day=D1)
    event = dependency(conn, day=D2)

    def capture(at: datetime) -> af.Payload:
        raw: af.Payload = {"security_code": code, "bars": [raw_bar]}
        adjustments.freeze(conn, OWNER, LICENCE, [raw], list(map(str, days)), at)
        return raw

    def produce(eid: UUID) -> UUID:
        return af.produce_adjust_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=code, trade_dates=days,
            ex_rights_version_ids=[eid], daily_bar_version_ids=[previous],
            transform_version="v1", algo_audit={"test": True}, integrity_audit={"test": True},
        )

    version = produce(event)
    frozen = capture(NOW)
    assert frozen["report_adjustment"]["version_id"] == str(version)
    # Unrelated dates, scopes, adjusted bars and late arrivals cannot veto this version.
    other = "b" * 64
    dependency(conn, day=T + timedelta(days=1), sha=other)
    dependency(conn, day=D2, sha=other, user_id=UUID(int=333))
    dependency(conn, day=D2, sha=other, available_at=stamp + MICRO)
    dependency(conn, "daily_bar", day=D1, licence_id=uuid4())
    dependency(conn, "daily_bar", day=D1, source_key="qfq", body={"adj_type": "qfq"})
    dependency(conn, "daily_bar", day=D2)
    assert capture(stamp) == frozen
    assert adjustments.frozen_factors(conn, OWNER, code, T, stamp, frozen)

    for day, sha in ((D2, SHA), (T, SHA), (D2, other), (D1, None)):
        with conn.begin_nested() as scenario:
            if sha is None:
                dependency(conn, "daily_bar", day=day, available_at=stamp,
                           body={"trade_date": FIRST, "adj_type": "none", "close": "9"})
            else:
                dependency(conn, day=day, sha=sha, available_at=stamp,
                           body={"snapshot_sha256": sha, "ex_date": str(day),
                                 "cash_per_share": "2"})
            assert capture(NOW) == frozen
            assert adjustments.frozen_factors(conn, OWNER, code, T, NOW, frozen)
            assert "report_adjustment" not in capture(stamp)
            assert adjustments.frozen_factors(conn, OWNER, code, T, stamp, frozen) == []
            scenario.rollback()

    # An explicit replacement retires only its predecessor's event, even across snapshots.
    monkeypatch.setattr(af, "_persisted_at", lambda _: stamp)
    replacement = produce(dependency(conn, day=D2, sha=other, available_at=stamp, body={
        "snapshot_sha256": other, "ex_date": SECOND, "cash_per_share": "2",
        "rights_price": "0", "bonus_ratio": "0", "rights_ratio": "0",
    }))
    assert replacement != version
    assert adjustments.frozen_factors(conn, OWNER, code, T, stamp, frozen) == []
    revised = capture(stamp)
    assert revised["report_adjustment"]["version_id"] == str(replacement)
    assert revised["report_adjustment"]["factors"] != frozen["report_adjustment"]["factors"]
    assert adjustments.frozen_factors(conn, OWNER, code, T, stamp, revised)
    dependency(conn, day=D2, sha="c" * 64, available_at=stamp)
    assert "report_adjustment" not in capture(stamp)
    assert adjustments.frozen_factors(conn, OWNER, code, T, stamp, revised) == []


def test_report_requires_receipts_and_consistent_keys_and_dates(
    conn: Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.reports import adjustments

    code = "999991.SH"
    monkeypatch.setitem(IDENTITY, "code", code)
    monkeypatch.setattr(adjustments, "active_licence_id", lambda *_: LICENCE)
    receipt = {"persisted_receipt": "fictional"}
    valid_case = (receipt, receipt, SHA, "none")
    for event_fields, bar_fields, event_key, bar_key in [
        valid_case, (receipt, receipt, "b" * 64, "none"), (receipt, receipt, SHA, "qfq"),
        ({}, receipt, SHA, "none"), ({"persisted_receipt": " "}, receipt, SHA, "none"),
        ({"persisted_receipt": 1}, receipt, SHA, "none"),
        (receipt | {"ex_date": END}, receipt, SHA, "none"),
        (receipt, {"persisted_receipt": "\t"}, SHA, "none"),
        (receipt, {"persisted_receipt": None}, SHA, "none"),
    ]:
        with conn.begin_nested() as scenario:
            event = dependency(conn, day=D2, source_key=event_key, payload={
                "snapshot_sha256": SHA, "ex_date": SECOND, "cash_per_share": "1",
                **event_fields,
            })
            previous = dependency(conn, "daily_bar", day=D1, source_key=bar_key, payload={
                "trade_date": FIRST, "adj_type": "none", "close": "10",
                **bar_fields,
            })
            extra = dependency(conn, "daily_bar", day=D2)
            version = register(conn, [event, previous, extra], data_date=T,
                               payload=full_observations())
            raw: af.Payload = {"security_code": code, "bars": [
                {"trade_date": d, "is_final": True, "close": "10"} for d in (FIRST, SECOND)
            ]}
            adjustments.freeze(conn, OWNER, LICENCE, [raw], [FIRST, SECOND, END], NOW)
            valid = (event_fields, bar_fields, event_key, bar_key) == valid_case
            assert ("report_adjustment" in raw) == valid
            # Recheck a proof frozen by the old reader, with a correct content hash.
            bundle = read(conn, dates=[D1, D2, T], anchor=T)
            assert len(bundle.factors) == 3
            raw["report_adjustment"] = {
                "version_id": str(version), "snapshot_sha256": SHA,
                "version_hash": conn.scalar(
                    select(table.c.version_hash).where(table.c.id == version)),
                "dependency_ids": list(map(str, bundle.dependency_ids)),
                "factors": af.to_prepare_factors(bundle),
            }
            assert bool(adjustments.frozen_factors(conn, OWNER, code, T, NOW, raw)) == valid
            scenario.rollback()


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
    assert later.factors == [{"date": day, "value": "2", "available_at": NOW+MICRO,
                              "version_id": revised} for day in (FIRST, SECOND)]
    assert later.gaps == []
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


@pytest.mark.parametrize("variant", ["valid", "end", "start", "issue", "issue_after", "undated",
                                     "mixed", "conflict", "late", "no_version", "missing_day"])
def test_formal_gate(conn: Connection, deps: list[UUID], variant: str) -> None:
    p = payload() | {
        "end": {"coverage_end": SECOND}, "start": {"coverage_start": SECOND},
        "issue": {"issues": [f"{af.MISSING}:{SECOND}"]},
        "issue_after": {"issues": [f"{af.MISSING}:{SECOND}"], "factors": payload()["factors"][:1]},
        "undated": {"issues": [af.MISSING]},
        "missing_day": {"factors": payload()["factors"][:1]},
    }.get(variant, {})
    bars = window_bars(conn)
    if variant == "missing_day":
        deps = [*deps, dependency(conn, day=D2), bars[D1]]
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
    if variant in ("issue", "issue_after", "undated"):
        bundle = read(conn, dates=[D1, D2, T])
        blocked = [FIRST, SECOND, END] if variant == "undated" else [SECOND, END]
        assert bundle.gaps == [f"{af.MISSING}:{day}" for day in blocked]
        assert_prices(bundle, None)
    if variant == "end":
        prices = prepared(read(conn, dates=[D1, T]))
        assert prices["series"]["f.close_qfq"] == [None]
        assert f"{af.MISSING}:{FIRST}" in prices["gaps"]
    assert result["ok"] == (variant == "valid")
    gaps = {"valid": [], "issue": [FIRST, SECOND, END], "undated": [FIRST, SECOND, END],
            "issue_after": [FIRST, SECOND, END], "end": [FIRST, SECOND, END],
            "missing_day": [FIRST, SECOND, END]}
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


def test_db_persistence_clock(pg_world: Engine) -> None:
    with pg_world.begin() as db:
        before = db.scalar(select(func.clock_timestamp()))
        assert before <= af._persisted_at(db) <= db.scalar(select(func.clock_timestamp()))


def test_sparse_cannot_carry_ineffective_observation(conn: Connection) -> None:
    deps = [dependency(conn), dependency(conn, "daily_bar")]
    register(conn, deps, payload=payload() | {"factors": payload()["factors"][:1]})
    # Only the 03-02 observation exists, before the 03-09 event that this version depends on.
    assert read(conn, dates=[T]).gaps == [f"{af.MISSING}:{END}"]


def window_bars(conn: Connection, *, omit: date | None = None) -> dict[date, UUID]:
    return {d: dependency(conn, "daily_bar", day=d) for d in (D1, D2, T) if d != omit}


@pytest.mark.parametrize(("gap", "has_earlier"), [
    ("2026-03-03", True), (SECOND, True), (SECOND, False),
])
def test_read_from_observation_on_or_after_gap(conn: Connection, gap: str,
                                              has_earlier: bool) -> None:
    ids = [dependency(conn, day=D2), dependency(conn, "daily_bar", day=D1)]
    p = payload() | {"issues": [f"{af.MISSING}:{gap}"]}
    if not has_earlier:
        p["factors"] = p["factors"][1:]
    vid = register(conn, ids, payload=p)
    bundle = read(conn, dates=[D2, T], anchor=T)
    if gap == SECOND:
        assert bundle.factors == []
        assert bundle.gaps == [f"{af.MISSING}:{d}" for d in (SECOND, END)]
        return
    assert bundle.factors == [{"date": d, "value": "0.9500", "version_id": vid,
                               "available_at": NOW} for d in (SECOND, END)]
    assert bundle.gaps == []


@pytest.mark.parametrize(("first", "gap", "blocked"), [
    (D1, "2026-03-03", ["2026-03-03"]), (date(2026, 3, 3), "2026-03-03", ["2026-03-03"]),
    (D2, "2026-03-03", []), (T, "2026-03-03", []), (T, SECOND, [END]),
])
def test_gate_dated_gap_relative_to_window(conn: Connection, first: date, gap: str,
                                          blocked: list[str]) -> None:
    bars = window_bars(conn)
    issue = f"{af.MISSING}:{gap}"
    register(conn, [dependency(conn, day=D2), bars[D1]], payload=payload() | {"issues": [issue]})
    result = gate(conn, window_first_day=first)
    assert result["ok"] == (not blocked)
    assert result["gaps"] == [f"{af.MISSING}:{d}" for d in blocked]


def test_late_frozen_version_and_historical_anchor(conn: Connection, deps: list[UUID],
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    persisted = NOW.replace(day=15)
    launch = NOW.replace(day=20)
    next_day = T + timedelta(days=1)
    p = payload()
    p["coverage_end"] = str(next_day)
    p["trade_dates"].append(str(next_day))
    p["factors"].append({"date": str(next_day), "value": "0.50"})
    monkeypatch.setattr(af, "_persisted_at", lambda _: persisted)
    old = register(conn, deps, payload=p)
    window_bars(conn)
    qualified = gate(conn, as_of=launch)
    monkeypatch.setattr(af, "_persisted_at", lambda _: persisted + MICRO)
    register(conn, deps, supersedes_id=old, payload=p | {"factors": []})
    dates = [D1, T, next_day]
    frozen = read(conn, as_of=launch, version_id=old, anchor=T, dates=dates)
    assert [(f["date"], f["value"], f["version_id"]) for f in frozen.factors] == [
        (FIRST, "1.0000", old), (END, "0.9500", old)]
    assert qualified["ok"]
    assert qualified["recomputed"]
    assert qualified["version_ids"] == [old]
    assert frozen.gaps == [f"{af.MISSING}:{next_day}"]
    historical = NOW.replace(hour=9, minute=30)
    for overrides in ({}, {"version_id": old}):
        assert read(conn, dates=[T], as_of=historical, **overrides).gaps == [f"{af.MISSING}:{END}"]
    for overrides in ({"code": "other"}, {"user_id": UUID(int=333)}, {"licence_id": None},
                      {"snapshot_sha256": "b"*64}, {"version_id": deps[0]}):
        args = {"version_id": old, "as_of": launch, "dates": [T]} | overrides
        assert read(conn, **args).gaps == [f"{af.MISSING}:{END}"]

    instrument = {"adjust": "none", "currency": "CNY", "price_unit": "CNY/share",
                  "amount_unit": "CNY", "volume_unit": "share", "bars": [
                      dict.fromkeys(("open", "high", "low", "close"), "10") | {
                          "trade_date": day, "first_seen_at": day + "T16:00:00+08:00",
                          "is_final": True}
                      for day in (FIRST, END)]}
    sessions = [FIRST, END, str(launch.date())]
    anchored = prepare(instrument, sessions, as_of=launch, anchor=T,
                       factors=af.to_prepare_factors(frozen), registry={})
    assert anchored["visible_dates"] == [FIRST, END]
    for field in ("open", "high", "low", "close"):
        assert anchored["series"][f"f.{field}_qfq"] == [Decimal(10) / Decimal(".95"), 10]
    unanchored = read(conn, as_of=launch, version_id=old, dates=dates)
    shifted = prepare(instrument, sessions, as_of=launch,
                      factors=af.to_prepare_factors(unanchored), registry={})
    assert shifted["visible_dates"] == sessions
    assert shifted["series"]["f.close_qfq"][0] == 20


@pytest.mark.parametrize("unreflected", [False, True])
def test_sparse_calendar_event_interval(conn: Connection, unreflected: bool) -> None:
    bars = window_bars(conn)
    ids = [dependency(conn, day=D2), bars[D1]]
    if unreflected:
        ids.append(dependency(conn, day=T))
    vid = register(conn, ids)
    bundle = read(conn, dates=[T])
    result = gate(conn)
    if unreflected:
        assert bundle.gaps == [f"{af.MISSING}:{END}"]
        assert not result["ok"]
        assert f"{af.MISSING}:{END}" in result["gaps"]
    else:
        assert bundle.factors == [{"date": END, "value": "0.9500",
                                   "version_id": vid, "available_at": NOW}]
        assert result["ok"]
        assert result["gaps"] == []


@pytest.mark.parametrize("late", ["event", "reference"])
def test_dependency_historical_cutoff(conn: Connection, late: str) -> None:
    cutoff = NOW.replace(hour=9, minute=30)
    at = cutoff + MICRO
    event = dependency(conn, day=T, available_at=at if late == "event" else cutoff)
    ref = dependency(conn, "daily_bar", day=D2, available_at=at if late == "reference" else cutoff)
    dependency(conn, "daily_bar", day=T)
    p = payload()
    p["factors"].append({"date": END, "value": "0.90"})
    register(conn, [event, ref], payload=p)
    def check(**kwargs: Any) -> af.GateResult:  # noqa: ANN401
        return gate(conn, window_first_day=T, as_of=NOW + timedelta(days=1), **kwargs)
    assert check()["gaps"] == [f"{af.MISSING}:{END}"]
    assert not check()["ok"]
    assert check(eval_cutoff=lambda _: at)["ok"]


def full_observations() -> af.Payload:
    p = payload()
    p["factors"].append({"date": END, "value": "0.9500"})
    return p


@pytest.mark.parametrize("bad", ["missing", "close", "receipt", "late", "wrong_code", "qfq",
                                 "other_owner", "fake", "wrong_source", "invalid_price"])
def test_gate_needs_preparable_bar(conn: Connection, deps: list[UUID], bad: str) -> None:
    window_bars(conn, omit=D2)
    p = dict.fromkeys(("open", "high", "low", "close"), "10") | {
        "adj_type": "none", "trade_date": SECOND, "persisted_receipt": "fictional"}
    overrides = {"receipt": {"payload": p | {"persisted_receipt": None}},
                 "close": {"payload": p | {"close": None}},
                 "qfq": {"payload": p | {"adj_type": "qfq"}},
                 "invalid_price": {"payload": p | {"low": "unknown"}},
                 "wrong_code": {"code": "other"}, "other_owner": {"user_id": UUID(int=333)},
                 "fake": {"scope": "synthetic", "source": "fake", "licence_id": None},
                 "wrong_source": {"source": "tdx_gbbq"}, "late": {"available_at": NOW}}
    if bad != "missing":
        dependency(conn, "daily_bar", day=D2, **overrides[bad])
    register(conn, deps, payload=full_observations())
    result = gate(conn)
    assert not result["ok"]
    assert result["gaps"] == [f"{af.MISSING}:{SECOND}"]


def test_register_calendar_omits_reference(conn: Connection, deps: list[UUID]) -> None:
    omitted = D1 + timedelta(days=1)
    with pytest.raises(ValueError, match="trade_dates_incomplete"):
        register(conn, [*deps, dependency(conn, "daily_bar", day=omitted)])


def test_gate_calendar_omits_visible_bar(conn: Connection, deps: list[UUID]) -> None:
    omitted = D1 + timedelta(days=1)
    window_bars(conn)
    dependency(conn, "daily_bar", day=omitted)
    register(conn, deps, payload=full_observations())
    assert gate(conn)["gaps"] == [f"{af.MISSING}:{omitted}"]


@pytest.mark.parametrize(("suffix", "gap"), [("", FIRST), (":" + SECOND, SECOND)])
def test_gate_calendar_issue(conn: Connection, deps: list[UUID], suffix: str, gap: str) -> None:
    window_bars(conn)
    issues = ["trade_dates_incomplete" + suffix]
    register(conn, deps, payload=full_observations() | {"issues": issues})
    result = gate(conn)
    assert not result["ok"]
    assert result["gaps"] == [f"{af.MISSING}:{gap}"]


def test_pit_gap_is_local_to_decision_day(conn: Connection) -> None:
    bars = window_bars(conn)
    event = dependency(conn, day=D2, available_at=NOW)
    register(conn, [event, bars[D1]])
    result = gate(conn)
    assert not result["ok"]
    assert result["gaps"] == [f"{af.MISSING}:{SECOND}"]


@pytest.mark.parametrize("field", ["open", "high", "low", "close"])
def test_gate_checks_each_prepared_price(conn: Connection, deps: list[UUID],
                                         monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    window_bars(conn)
    register(conn, deps)
    launch = NOW + timedelta(days=1)

    def prepare_missing_price(instrument: af.Payload, sessions: list[str],
                              **kwargs: Any) -> af.Payload:  # noqa: ANN401
        assert kwargs["as_of"] == launch
        assert kwargs["anchor"] == T
        frame = prepare(instrument, sessions, **kwargs)
        prices = frame["series"][f"f.{field}_qfq"]
        assert all(v is not None for v in prices)
        prices[sessions.index(SECOND)] = None
        return frame

    monkeypatch.setattr(af, "prepare", prepare_missing_price)
    assert gate(conn, as_of=launch)["gaps"] == [f"{af.MISSING}:{SECOND}"]


def test_future_event_does_not_block_an_effective_sparse_observation(
    conn: Connection, deps: list[UUID], monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The second event will only affect the next session. The first is already reflected.
    next_day = T + timedelta(days=1)
    launch = NOW + timedelta(days=2)
    monkeypatch.setattr(af, "_persisted_at", lambda _: launch)
    register(conn, [*deps, dependency(conn, day=next_day)])
    result = read(conn, as_of=launch, dates=[T])
    assert result.gaps == []
    assert result.factors[0]["value"] == "0.9500"


def test_frozen_id_does_not_make_future_only_evidence_effective(conn: Connection) -> None:
    vid = register(conn, [dependency(conn, day=D2), dependency(conn, "daily_bar", day=D1)])
    for selection in ({}, {"version_id": vid}):
        bundle = read(conn, dates=[D1], anchor=D1, **selection)
        assert bundle.gaps == [f"{af.MISSING}:{FIRST}"]


def test_window_can_start_on_a_non_session(conn: Connection, deps: list[UUID]) -> None:
    first = D2 - timedelta(days=1)
    window_bars(conn)
    old = register(conn, deps)
    assert gate(conn, window_first_day=first)["ok"]
    register(conn, deps, supersedes_id=old, payload=payload() | {"coverage_start": SECOND})
    assert gate(conn, window_first_day=first)["gaps"] == [f"{af.MISSING}:{first}"]
