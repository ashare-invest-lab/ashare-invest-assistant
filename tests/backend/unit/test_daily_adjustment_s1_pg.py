"""Fictional S1 evidence in the repository's disposable PostgreSQL fixture."""

# ruff: noqa: S101
import hashlib
import struct
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, RowMapping, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError

from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, ex_rights_events, securities, trading_calendar
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.features import horizon_adjust_factors as af
from app.ingest import gbbq
from app.ingest import horizon_adjust_daily as daily
from app.ingest import horizon_adjust_inputs as inputs
from app.ingest.gbbq import BareGbbqSnapshot, GbbqRefused, read_gbbq_file
from app.marketdata.daily_snapshot import build_owned_snapshot, prepare_owned_snapshot
from app.reports import adjustments, dimensions
from tests.backend.unit.test_gdata_a1b_adjust_factors_pg import pg_world as pg_world

CODE = "999991.SH"
OWNER, LICENCE, OTHER = (UUID(int=i) for i in (99401, 99402, 99403))
START = date(2026, 10, 15)
D1, D2 = date(2026, 11, 24), date(2026, 11, 25)
RIGHT_DAY = date(2026, 11, 10)
ALL_DAYS = [START + timedelta(days=i) for i in range((D2 - START).days + 1)]
OPEN_DAYS = [d for d in ALL_DAYS if d.weekday() < 5]
FROZEN_KEYS = {"snapshot_sha256", "version_id", "version_hash", "dependency_ids", "factors"}
TABLE = af.versions
C = TABLE.c


def stamp(day: date, minute: int = 20) -> datetime:
    return datetime.combine(day, time(17, minute), af.BEIJING)


def record(day: date, *, cash: float = 10.0, category: int = 1) -> bytes:
    data = struct.pack("<B7sIBffff", 1, b"999991\0", int(day.strftime("%Y%m%d")),
                       category, cash, 0.0, 0.0, 0.0)
    return b"".join(data[i+4:i+8] + data[i:i+4] for i in range(0, 24, 8)) + data[24:]


def framed(records: Sequence[bytes]) -> bytes:
    return struct.pack("<I", len(records)) + b"".join(records)


def snapshot(path: Path, day: date, records: Sequence[bytes],
             minute: int = 19) -> BareGbbqSnapshot:
    path.write_bytes(framed(records))
    raw = read_gbbq_file(path, (0,) * 1042)
    return BareGbbqSnapshot(raw.sha256, raw.size, raw.declared_records,
                            stamp(day, minute), raw.events)


def _seed_owner(conn: Connection) -> None:
    conn.execute(insert(users), [
        {"id": owner, "username": f"fictional_adj_{i}", "role": "user", "status": "approved",
         "password_hash": "unusable"}  # noqa: S105 -- synthetic fixture
        for i, owner in enumerate((OWNER, OTHER))
    ])
    conn.execute(insert(user_data_licences).values(
        id=LICENCE, user_id=OWNER, seal_key_version=1, ciphertext=b"fixture",
        licence_hmac=b"fictional_adjustment", tier="diamond", status="active",
    ))
    conn.execute(insert(securities).values(
        code=CODE, name="Fictional", type="stock", exchange="SH", board="main",
        listing_status="listed",
    ))
    conn.execute(insert(watchlist_items).values(user_id=OWNER, security_code=CODE))


@pytest.fixture
def world(pg_world: Engine) -> Engine:
    with pg_world.begin() as conn:
        _seed_owner(conn)
        conn.execute(pg_insert(trading_calendar).values([
            {"date": d, "is_open": d in OPEN_DAYS, "source": "reference"} for d in ALL_DAYS
        ]).on_conflict_do_nothing())
        # Synthetic fixture only, in a disposable migrated database.
        conn.execute(insert(daily_bars), [
            {"code": CODE, "trade_date": d, "source": "mairui", "source_licence_id": LICENCE,
             "is_suspended": False, "open": 21, "high": 22, "low": 19, "close": 20,
             "fetched_at": stamp(d, 15)}
            for d in OPEN_DAYS
        ])
    return pg_world


def produce(world: Engine, monkeypatch: pytest.MonkeyPatch, day: date, image: BareGbbqSnapshot,
            *, complete: bool = True, minute: int = 20, start: date = START) -> UUID | None:
    monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(day, minute))
    return daily.produce_owned_close(
        world, owner=OWNER, code=CODE, start=start, snapshot=image,
        complete_sha256=image.sha256 if complete else None,
    )


def freeze(conn: Connection, day: date, minute: int = 30) -> dict[str, object]:
    source, _ = prepare_owned_snapshot(conn, OWNER, day, now=stamp(day, minute))
    assert source is not None
    raw = source.items["instruments"][0]
    proof: dict[str, object] = raw.get("report_adjustment", {})
    return proof


def version(conn: Connection, key: UUID | None) -> RowMapping:
    assert key is not None
    return conn.execute(select(TABLE).where(C.id == key)).mappings().one()


def heads(conn: Connection) -> dict[date, RowMapping]:
    return inputs.rights_heads(conn, OWNER, CODE)


def event_rows(conn: Connection) -> int:
    return conn.scalar(select(func.count()).select_from(TABLE).where(C.kind == "ex_rights"))


def test_two_reports_and_source_receipts(world: Engine, monkeypatch: pytest.MonkeyPatch,
                                         tmp_path: Path) -> None:
    path = tmp_path / "gbbq"
    one = snapshot(path, D1, [record(RIGHT_DAY)])
    two = snapshot(path, D2, [record(RIGHT_DAY), record(D1, category=2)])
    first = produce(world, monkeypatch, D1, one)
    assert produce(world, monkeypatch, D1, one, minute=21) == first
    with world.begin() as conn:
        proof = freeze(conn, D1)
        assert set(proof) == FROZEN_KEYS and proof["version_id"] == str(first)
        first_head = heads(conn)[RIGHT_DAY]
    second = produce(world, monkeypatch, D2, two)
    with world.begin() as conn:
        assert freeze(conn, D1) == proof
        current = freeze(conn, D2)
        assert set(current) == FROZEN_KEYS and current["version_id"] == str(second)
        event = heads(conn)[RIGHT_DAY]
        assert event.id == first_head.id and event.source_key == event.payload["snapshot_sha256"]
        assert event.scope == "public" and event.licence_id is None and event.payload["code"] == CODE
        assert event.payload["evidence"] == inputs.source_evidence(one)
        assert event.payload["persisted_receipt"] == af.horizon_hash_v1(event.payload["evidence"])
        derived = version(conn, second)
        audit = derived.payload["integrity_audit"]
        assert audit["evidence"] == inputs.source_evidence(two)
        assert len(audit["evidence"]) == 5 and audit["evidence"]["obtained_at"].endswith("000000Z")
        assert audit["source_receipt"] == af.horizon_hash_v1(audit["evidence"])
        assert audit["source_receipt"] != event.payload["persisted_receipt"]
        payload = dict(derived.payload)
        receipt = payload.pop("persisted_receipt")
        assert receipt == af.horizon_hash_v1(dict(
            payload=payload, dependency_ids=sorted(derived.dependency_ids),
            computed_at=derived.computed_at))
        assert adjustments._intact(event) and adjustments._intact(derived)
        bar, = conn.execute(select(TABLE).where(C.kind == "daily_bar", C.data_date == D2)).mappings()
        assert bar.scope == "per_licence" and bar.licence_id == LICENCE and bar.source_key == "none"
        for day in (D1, D2):
            built, _ = build_owned_snapshot(conn, OWNER, day, now=stamp(day, 30))
            assert built is not None
            report = dimensions.load_inputs(conn, OWNER, CODE, day, datetime.now(UTC), {})
            features = report["frame"]["features"]
            assert all(features.get(f"f.{name}_qfq") is not None for name in ("high", "low", "close"))
            assert features["f.rsi14"] is not None
        assert bar.payload["is_final"] is True and bar.payload["code"] == CODE
        assert adjustments._intact(bar)
        assert conn.scalar(select(func.count()).select_from(ex_rights_events)) == 2
        for kind in ("ex_rights", "daily_bar"):
            with pytest.raises(ValueError, match="kind_source"):
                af.register_version(
                    conn, user_id=OWNER, licence_id=LICENCE, code=CODE, data_date=D2,
                    source_key="none", source_version="fixture", transform_version="fixture",
                    payload={}, dependency_ids=[], kind=kind,
                )


def test_correction_withdrawal_reappearance(world: Engine, monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
    path = tmp_path / "gbbq"
    assert produce(world, monkeypatch, D1, snapshot(path, D1, [], 17), minute=18) is None
    first = produce(world, monkeypatch, D1, snapshot(path, D1, [record(RIGHT_DAY)]))
    with world.begin() as conn:
        original = heads(conn)[RIGHT_DAY]
        old_proof = freeze(conn, D1)
        assert old_proof["version_id"] == str(first)
    revised = snapshot(path, D2, [record(RIGHT_DAY, cash=20)])
    corrected = produce(world, monkeypatch, D2, revised)
    with world.begin() as conn:
        changed = heads(conn)[RIGHT_DAY]
        assert changed.supersedes_id == original.id and changed.id != original.id
        assert freeze(conn, D2)["version_id"] == str(corrected)
    assert produce(world, monkeypatch, D2, snapshot(path, D2, [], 21), minute=22) is None
    with world.begin() as conn:
        tomb = heads(conn)[RIGHT_DAY]
        assert tomb.payload["retracted"] is True and tomb.supersedes_id == changed.id
        assert freeze(conn, D1) == old_proof and freeze(conn, D2) == {}
        d = version(conn, corrected)
        with pytest.raises(ValueError, match="retracted_dependency"):
            af.produce_adjust_factors(
                conn, user_id=OWNER, licence_id=LICENCE, code=CODE, trade_dates=OPEN_DAYS,
                ex_rights_version_ids=[tomb.id],
                daily_bar_version_ids=[i for i in d.dependency_ids if i != changed.id],
                transform_version="fixture", algo_audit={"fixture": True},
                integrity_audit={"fixture": True},
            )
    revived = produce(world, monkeypatch, D2,
        snapshot(path, D2, [record(RIGHT_DAY, cash=20)], 23), minute=24)
    with world.begin() as conn:
        head = heads(conn)[RIGHT_DAY]
        assert head.supersedes_id == tomb.id and head.branches == 1
        assert freeze(conn, D2)["version_id"] == str(revived)


def test_bad_frames_and_incomplete_snapshot_do_not_withdraw(
    world: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    path = tmp_path / "gbbq"
    produce(world, monkeypatch, D1, snapshot(path, D1, [record(RIGHT_DAY)]))
    for damaged, reason in (
        (framed([record(RIGHT_DAY)])[:-1], "truncated_file"),
        (framed([record(RIGHT_DAY), record(RIGHT_DAY)]), "duplicate_event"),
        (struct.pack("<I", 1) + record(RIGHT_DAY) * 2, "unproved_frame_count"),
        (struct.pack("<I", 0) + record(RIGHT_DAY), "unproved_frame_count"),
    ):
        path.write_bytes(damaged)
        with pytest.raises(GbbqRefused, match=reason):
            read_gbbq_file(path, (0,) * 1042)
    with pytest.raises(ValueError, match="replacement_snapshot_incomplete"):
        produce(world, monkeypatch, D2, snapshot(path, D2, []), complete=False)
    with world.begin() as conn:
        assert event_rows(conn) == 1 and heads(conn)[RIGHT_DAY].payload.get("retracted") is None
        assert freeze(conn, D2) == {}


def clone(conn: Connection, row: RowMapping, **overrides: object) -> UUID:
    columns = {k: v for k, v in row.items() if k not in {"id", "recorded_at", "version_hash", "branches"}}
    columns.update(overrides)
    clone_id = uuid4()
    conn.execute(insert(TABLE).values(id=clone_id, **columns,
                                     version_hash=af.horizon_hash_v1(columns)))
    return clone_id


def test_fork_and_uncovered_active_head_fail_closed(world: Engine, monkeypatch: pytest.MonkeyPatch,
                                                     tmp_path: Path) -> None:
    path = tmp_path / "gbbq"
    old = snapshot(path, D2, [record(RIGHT_DAY)])
    derived = produce(world, monkeypatch, D2, old)
    with world.begin() as conn:
        assert freeze(conn, D2)["version_id"] == str(derived)
        first = heads(conn)[RIGHT_DAY]
        savepoint = conn.begin_nested()
        try:
            live = clone(conn, first, payload=first.payload | {"cash_per_share": "2"},
                         supersedes_id=first.id, available_at=stamp(D2, 21))
            clone(conn, first, payload=first.payload | {"retracted": True},
                  supersedes_id=first.id, available_at=stamp(D2, 21))
            with pytest.raises(ValueError, match="event_head_conflict"):
                heads(conn)
            d = version(conn, derived)
            monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2, 22))
            would_freeze = af.produce_adjust_factors(
                conn, user_id=OWNER, licence_id=LICENCE, code=CODE, trade_dates=OPEN_DAYS,
                ex_rights_version_ids=[live],
                daily_bar_version_ids=[i for i in d.dependency_ids if i != first.id],
                transform_version="fixture", algo_audit={"fixture": True},
                integrity_audit={"fixture": True},
            )
            assert would_freeze != derived
            assert freeze(conn, D2) == {}
        finally:
            savepoint.rollback()
        assert freeze(conn, D2)["version_id"] == str(derived)
        updated = snapshot(path, D2, [record(RIGHT_DAY), record(D2)], 21)
        monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2, 22))
        inputs.register_rights(conn, owner=OWNER, code=CODE, snapshot=updated,
                               complete_sha256=None, cutoff=stamp(D2, 30))
        assert freeze(conn, D2) == {}


def test_cutoff_and_conflicting_current_series(world: Engine, monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
    path = tmp_path / "gbbq"
    first = produce(world, monkeypatch, D1, snapshot(path, D1, [record(RIGHT_DAY)]))
    second = produce(world, monkeypatch, D2, snapshot(path, D2, [record(RIGHT_DAY)]))
    with world.begin() as conn:
        assert freeze(conn, D2)["version_id"] == str(second)
        old = version(conn, first)
        for minute, coverage_end, admitted in (
            (30, str(D1), False), (29, str(D1), True), (29, "invalid", False)
        ):
            savepoint = conn.begin_nested()
            try:
                clone(conn, old, supersedes_id=first, available_at=stamp(D2, minute),
                      payload=old.payload | {"coverage_end": coverage_end})
                observed = freeze(conn, D2)
                assert bool(observed) is admitted
                if admitted:
                    assert observed["version_id"] == str(second)
            finally:
                savepoint.rollback()
        clone(conn, version(conn, second), source_key="independent")
        assert freeze(conn, D2) == {}


def test_calendar_reference_scope_and_late_snapshot(world: Engine, monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    path = tmp_path / "gbbq"
    image = snapshot(path, D2, [record(RIGHT_DAY)])
    with pytest.raises(ValueError, match="registration_outside_cutoff"):
        produce(world, monkeypatch, D2, image, minute=30)
    with pytest.raises(ValueError, match="owned_scope_required"):
        monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2))
        daily.produce_owned_close(world, owner=OTHER, code=CODE, start=START, snapshot=image)
    prev = OPEN_DAYS[OPEN_DAYS.index(RIGHT_DAY) - 1]
    with world.begin() as conn:
        conn.execute(daily_bars.delete().where(daily_bars.c.trade_date == prev))
    with pytest.raises(ValueError, match="reference_bar_required"):
        produce(world, monkeypatch, D2, image, start=RIGHT_DAY)
    with world.begin() as conn:
        hidden = OPEN_DAYS[2]
        conn.execute(trading_calendar.delete().where(trading_calendar.c.date == hidden))
        conn.execute(daily_bars.delete().where(daily_bars.c.trade_date == hidden))
    with pytest.raises(ValueError, match="window_calendar_incomplete"):
        produce(world, monkeypatch, D2, image)


@contextmanager
def connected(engine: Engine) -> Iterator[tuple[Connection, Connection]]:
    with engine.connect() as writer, engine.connect() as reader:
        yield writer, reader


def test_atomic_move_with_actual_insert_rollback(world: Engine, monkeypatch: pytest.MonkeyPatch,
                                                tmp_path: Path) -> None:
    path = tmp_path / "gbbq"
    before = snapshot(path, D2, [record(RIGHT_DAY), record(D1)])
    after = snapshot(path, D2, [record(RIGHT_DAY), record(D2)], 22)
    valid = produce(world, monkeypatch, D2, before)
    with connected(world) as (writer, reader):
        with reader.begin():
            old = heads(reader)
            old_proof = freeze(reader, D2)
            assert old_proof["version_id"] == str(valid)

        def observed_snapshot() -> None:
            with reader.begin():
                assert {r.id for r in heads(reader).values()} == {r.id for r in old.values()}
                assert freeze(reader, D2) == old_proof

        original = inputs._record_event

        def read_between(*args: object, **kwargs: object) -> None:
            original(*args, **kwargs)
            if kwargs.get("retracted") is True:
                observed_snapshot()

        monkeypatch.setattr(inputs, "_record_event", read_between)
        monkeypatch.setattr(af, "_persisted_at", lambda _: stamp(D2, 23))
        registration = dict(owner=OWNER, code=CODE, snapshot=after,
                      complete_sha256=after.sha256, cutoff=stamp(D2, 30))
        with writer.begin():
            writer.exec_driver_sql("ALTER TABLE app.horizon_input_versions ADD CONSTRAINT "
                "s1_fail_new_date CHECK (kind <> 'ex_rights' OR data_date <> DATE '2026-11-25')")
        with pytest.raises(IntegrityError, match="s1_fail_new_date"), writer.begin():
            inputs.register_rights(writer, **registration)
        observed_snapshot()
        with writer.begin():
            writer.exec_driver_sql("ALTER TABLE app.horizon_input_versions "
                                   "DROP CONSTRAINT s1_fail_new_date")
        with writer.begin():
            inputs.register_rights(writer, **registration)
        with reader.begin():
            now = heads(reader)
            assert now[D1].payload["retracted"] is True and now[D2].branches == 1
            assert freeze(reader, D2) == {}
    updated = produce(world, monkeypatch, D2, after, minute=24)
    with world.begin() as conn:
        assert freeze(conn, D2)["version_id"] == str(updated)


def test_capture_counts_without_disclosing_error(world: Engine, monkeypatch: pytest.MonkeyPatch,
                                                 tmp_path: Path, caplog: pytest.LogCaptureFixture,
                                                 ) -> None:
    image = snapshot(tmp_path / "gbbq", D2, [record(RIGHT_DAY)])
    produce(world, monkeypatch, D2, image)

    def invalid(*_: object) -> None:
        raise ValueError("fictional_detail")

    monkeypatch.setattr(adjustments, "_capture", invalid)
    with world.begin() as conn:
        assert freeze(conn, D2) == {}
    assert "report_adjustment_capture_errors count=1" in caplog.text
    assert "fictional_detail" not in caplog.text


def test_pytdx_projection_is_exact_and_auditable(monkeypatch: pytest.MonkeyPatch,
                                                  caplog: pytest.LogCaptureFixture) -> None:
    bare = bytes(1042 * 4)
    tail = bytes(range(8))
    packaged = bare + tail
    monkeypatch.setattr(gbbq, "_PYTDX_LAYOUT_SHA256", hashlib.sha256(packaged).hexdigest())
    assert gbbq._project_pytdx_table(bare, "native") == bare
    with pytest.raises(GbbqRefused, match="pytdx_layout_changed_decide"):
        gbbq._project_pytdx_table(bare, "1.72")
    assert gbbq._project_pytdx_table(packaged, "1.72") == bare
    assert "version=1.72 omitted_bytes=8" in caplog.text
    assert hashlib.sha256(tail).hexdigest() in caplog.text
    assert tail.hex() not in caplog.text
    with pytest.raises(GbbqRefused, match="invalid_keys"):
        gbbq._project_pytdx_table(packaged[:-1], "1.72")
    with pytest.raises(GbbqRefused, match="pytdx_layout_changed_decide"):
        gbbq._project_pytdx_table(packaged, "unknown")
    with pytest.raises(GbbqRefused, match="pytdx_layout_changed_decide"):
        gbbq._project_pytdx_table(packaged[:-1] + b"X", "1.72")
    with pytest.raises(GbbqRefused, match="invalid_keys"):
        gbbq.decode_gbbq(framed([]), (0,) * 1044)


def test_projection_version_comes_from_original_distribution(tmp_path: Path) -> None:
    module = tmp_path / "pytdx" / "reader" / "gbbq_reader.py"
    with pytest.raises(GbbqRefused, match="pytdx_layout_changed_decide"):
        gbbq._installed_pytdx_version(str(module))
    metadata = tmp_path / "pytdx-1.72.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: pytdx\nVersion: 1.72\n", encoding="utf-8")
    assert gbbq._installed_pytdx_version(str(module)) == "1.72"
    with pytest.raises(GbbqRefused, match="pytdx_layout_changed_decide"):
        gbbq._installed_pytdx_version(str(tmp_path / "reader.py"))
