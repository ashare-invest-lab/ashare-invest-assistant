"""D-M8-1 capital writer: PIT, first-backfill, revisions and missing values."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import pytest
from app.cli import delete_user_data
from app.db.tables import licences as licence_tables
from app.db.tables.market import (
    raw_payloads,
    reader_ingest_batches,
    reader_ingest_receipts,
    securities,
    security_capital_version_observations,
    security_capital_versions,
    trading_calendar,
)
from app.db.tables.users import users
from app.ingest import capital_versions, egress
from app.ingest.upstream import Signal
from app.marketdata.owned_capital_versions import select_capital_version
from sqlalchemy import Connection, create_engine, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, OperationalError

pytestmark = pytest.mark.unit
CODE = "999991.SH"
LICENCE_ID = uuid.UUID("00000000-0000-4000-8000-000000000201")
USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000202")
NOW = dt.datetime(2026, 6, 15, 20, 0, tzinfo=dt.UTC)
BJ = dt.timezone(dt.timedelta(hours=8))


@pytest.fixture
def conn() -> Iterator[Connection]:
    import os

    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    url = make_url(dsn).set(drivername="postgresql+psycopg")
    engine = create_engine(
        url, hide_parameters=True, connect_args={"connect_timeout": 3}
    )
    try:
        try:
            connection = engine.connect()
        except OperationalError:
            pytest.skip("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PostgreSQL")
        transaction = connection.begin()
        try:
            connection.execute(
                insert(users).values(
                    id=USER_ID,
                    username="d_m8_1_" + uuid.uuid4().hex[:8],
                    password_hash="x",
                    role="user",
                    status="approved",
                )
            )
            connection.execute(
                insert(licence_tables.user_data_licences).values(
                    id=LICENCE_ID,
                    user_id=USER_ID,
                    provider="mairui",
                    ciphertext=b"x",
                    seal_key_version=1,
                    licence_hmac=b"y",
                    tier="diamond",
                    status="active",
                    expires_on=dt.date(2029, 9, 11),
                )
            )
            start, end = dt.date(2025, 12, 1), dt.date(2026, 12, 31)
            days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
            connection.execute(
                pg_insert(trading_calendar)
                .values([{"date": d, "is_open": d.weekday() < 5} for d in days])
                .on_conflict_do_nothing(index_elements=[trading_calendar.c.date])
            )
            yield connection
        finally:
            transaction.rollback()
            connection.close()
            engine.dispose()
    finally:
        pass


def _rows(*items: dict[str, str]) -> list[capital_versions.CapitalRow]:
    return capital_versions.parse_capital_rows(list(items), code=CODE)


def _write(conn: Connection, items: list[dict[str, str]], *, now=NOW, **kwargs):
    return capital_versions.write_capital_rows(
        conn,
        CODE,
        _rows(*items),
        licence_id=LICENCE_ID,
        now=now,
        **kwargs,
    )


def _versions(conn: Connection) -> list[dict[str, object]]:
    return [
        dict(row)
        for row in conn.execute(
            select(security_capital_versions)
            .where(security_capital_versions.c.code == CODE)
            .order_by(security_capital_versions.c.revision)
        ).mappings()
    ]


def test_write_capital_rows_sets_pit_and_first_backfill(conn: Connection) -> None:
    item = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}
    written = _write(conn, [item], now=NOW)
    assert len(written) == 1
    row = _versions(conn)[0]
    assert row["zgb"] == Decimal(1000000000)
    assert row["pit_basis"] == []
    assert row["is_first_backfill"] is False
    assert row["pit_visible_from"] == dt.datetime(2026, 6, 16, 9, 30, tzinfo=BJ)
    assert row["plrq"] == dt.date(2026, 6, 15)


def test_first_backfill_uses_deadline_and_keeps_ledger_gate(conn: Connection) -> None:
    item = {"bdrq": "20251231", "plrq": "20251231", "zgb": "800000000"}
    written = _write(
        conn,
        [item],
        now=dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC),
        first_backfill=True,
        backfill_day=dt.date(2026, 12, 1),
    )
    assert written
    row = _versions(conn)[0]
    assert row["is_first_backfill"] is True
    assert row["pit_basis"] == ["capital_deadline"]
    assert row["pit_visible_from"] == dt.datetime(2026, 5, 1, 9, 30, tzinfo=BJ)
    assert row["available_from"] >= row["ingested_at"]


def test_repeated_observation_is_idempotent_and_new_value_revises(
    conn: Connection,
) -> None:
    item = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}
    assert len(_write(conn, [item])) == 1
    assert len(_write(conn, [item])) == 0
    changed = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1050000000"}
    assert (
        len(
            _write(
                conn,
                [changed],
                now=NOW + dt.timedelta(minutes=1),
                window_end=NOW.date() + dt.timedelta(days=1),
            )
        )
        == 1
    )
    rows = _versions(conn)
    assert [row["revision"] for row in rows] == [1, 2]
    assert [row["zgb"] for row in rows] == [Decimal(1000000000), Decimal(1050000000)]


def test_same_pit_conflict_candidates_are_both_retained(conn: Connection) -> None:
    first = {"bdrq": "20260615", "plrq": "20260615", "zgb": "900000000"}
    second = {"bdrq": "20260615", "plrq": "20260615", "zgb": "950000000"}
    _write(conn, [first])
    _write(conn, [second], window_end=NOW.date() + dt.timedelta(days=1))
    rows = _versions(conn)
    assert [row["revision"] for row in rows] == [1, 2]
    assert rows[0]["pit_visible_from"] == rows[1]["pit_visible_from"]
    assert rows[0]["zgb"] != rows[1]["zgb"]


def test_missing_plrq_and_zgb_are_not_written_as_readable_versions(
    conn: Connection,
) -> None:
    _write(conn, [{"bdrq": "20260615", "plrq": "-", "zgb": "1000000000"}])
    _write(conn, [{"bdrq": "20260616", "plrq": "20260616", "zgb": "-"}])
    rows = _versions(conn)
    assert len(rows) == 1
    assert rows[0]["bdrq"] == dt.date(2026, 6, 16)
    assert rows[0]["zgb"] is None
    assert (
        conn.execute(select(security_capital_version_observations)).first() is not None
    )
    assert conn.execute(select(reader_ingest_batches)).first() is not None
    assert conn.execute(select(reader_ingest_receipts)).first() is not None


def test_capital_versions_are_append_only_and_allowlisted(conn: Connection) -> None:
    _write(conn, [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}])
    version_id = _versions(conn)[0]["id"]
    with pytest.raises(DBAPIError), conn.begin_nested():
        conn.execute(
            update(security_capital_versions)
            .where(security_capital_versions.c.id == version_id)
            .values(zgb=Decimal(1))
        )
    with pytest.raises(DBAPIError), conn.begin_nested():
        conn.execute(
            delete(security_capital_versions).where(
                security_capital_versions.c.id == version_id
            )
        )
    assert (
        "market.security_capital_versions",
        "trg_security_capital_versions_immutable",
        "app.reject_mutation",
    ) in delete_user_data.TRIGGER_ALLOWLIST
    assert (
        "market.security_capital_version_observations",
        "trg_security_capital_version_observations_immutable",
        "app.reject_mutation",
    ) in delete_user_data.TRIGGER_ALLOWLIST


def test_collect_capital_uses_registered_seam(conn: Connection, monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_get(**kwargs: object) -> egress.EgressResult:
        calls.append(kwargs)
        return egress.EgressResult(
            status=200,
            body=[{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}],
            signal=Signal.OK,
            transitions=[],
        )

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    monkeypatch.setattr(capital_versions, "write_capital_rows", lambda *a, **k: [])
    result = capital_versions.collect_capital(
        conn.engine,
        CODE,
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        lease=None,
        core=None,
        secret="",
        clock=lambda: NOW,
        sender=lambda *a, **k: (200, []),
        stop=Path("/nonexistent/STOP"),
        halt=Path("/nonexistent/HALT"),
    )
    assert result == []
    assert calls and calls[0]["path"] == "/hsstock/financial/capital/999991.SH/"


def _at(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(10), tzinfo=BJ)


def test_reader_honours_pit_and_latest_bdrq(conn: Connection) -> None:
    _write(
        conn,
        [{"bdrq": "20260331", "plrq": "20260331", "zgb": "800000000"}],
        now=dt.datetime(2026, 4, 1, 18, tzinfo=dt.UTC),
        window_end=dt.date(2026, 4, 1),
    )
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}],
        now=dt.datetime(2026, 6, 15, 20, tzinfo=dt.UTC),
        window_end=dt.date(2026, 6, 15),
    )
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1050000000"}],
        now=dt.datetime(2026, 7, 10, 11, tzinfo=dt.UTC),
        window_end=dt.date(2026, 7, 10),
    )
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000", "tag": "b3"}],
        now=dt.datetime(2026, 7, 20, 18, tzinfo=dt.UTC),
        window_end=dt.date(2026, 7, 20),
    )
    expected = [
        (dt.date(2026, 4, 1), None),
        (dt.date(2026, 4, 2), Decimal(800000000)),
        (dt.date(2026, 6, 12), Decimal(800000000)),
        (dt.date(2026, 6, 15), Decimal(800000000)),
        (dt.date(2026, 6, 16), Decimal(1000000000)),
        (dt.date(2026, 7, 10), Decimal(1000000000)),
        (dt.date(2026, 7, 13), Decimal(1050000000)),
        (dt.date(2026, 7, 20), Decimal(1050000000)),
        (dt.date(2026, 7, 21), Decimal(1000000000)),
    ]
    for day, zgb in expected:
        picked = select_capital_version(
            conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(day)
        )
        if zgb is None:
            assert picked is None, day
        else:
            assert picked is not None, day
            assert picked.zgb == zgb, day


def test_reader_returns_conflict_for_same_pit_without_chain(conn: Connection) -> None:
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "900000000"}],
        window_end=dt.date(2026, 6, 15),
    )
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "950000000"}],
        window_end=dt.date(2026, 6, 16),
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 16))
    )
    assert picked is not None and picked.conflict is True and picked.zgb is None


def test_reader_follows_proven_correction_chain(conn: Connection) -> None:
    first = _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "900000000"}],
        window_end=dt.date(2026, 6, 15),
    )
    assert first
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "950000000"}],
        window_end=dt.date(2026, 6, 16),
        supersedes_id=first[0].version_id,
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 16))
    )
    assert (
        picked is not None
        and picked.conflict is False
        and picked.zgb == Decimal(950000000)
    )


def test_reader_uses_first_seen_as_second_key(conn: Connection) -> None:
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "900000000"}],
        now=dt.datetime(2026, 6, 15, 10, tzinfo=dt.UTC),
        window_end=dt.date(2026, 6, 15),
    )
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "950000000"}],
        now=dt.datetime(2026, 6, 15, 11, tzinfo=dt.UTC),
        window_end=dt.date(2026, 6, 16),
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 16))
    )
    assert (
        picked is not None
        and picked.conflict is False
        and picked.zgb == Decimal(950000000)
    )


def test_backfilled_row_is_visible_after_commit(conn: Connection) -> None:
    _write(
        conn,
        [{"bdrq": "20251231", "plrq": "20251231", "zgb": "800000000"}],
        now=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC),
        first_backfill=True,
        backfill_day=dt.date(2026, 12, 1),
        window_end=dt.date(2026, 12, 1),
    )
    before = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 4, 30))
    )
    assert before is None
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 5, 1))
    )
    assert picked is not None and picked.zgb == Decimal(800000000)


def test_parse_rejects_invalid_shapes_and_values() -> None:
    assert capital_versions.parse_capital_rows(
        {"data": [{"bdrq": "2026-06-15", "plrq": "2026-06-15", "zgb": "1"}]}, code=CODE
    )
    for bad in ("x", {"x": 1}, [1]):
        with pytest.raises(capital_versions.CapitalIngestError):
            capital_versions.parse_capital_rows(bad, code=CODE)
    for bad in (
        {"bdrq": "2026-13-01", "plrq": "2026-06-15", "zgb": "1"},
        {"bdrq": "20260615", "plrq": "20261301", "zgb": "1"},
        {"bdrq": "20260615", "plrq": "20260615", "zgb": "abc"},
        {"bdrq": "20260615", "plrq": "20260615", "zgb": "NaN"},
    ):
        with pytest.raises(capital_versions.CapitalIngestError):
            capital_versions.parse_capital_rows([bad], code=CODE)


def test_invalid_code_empty_rows_and_no_plrq(conn: Connection) -> None:
    with pytest.raises(capital_versions.CapitalIngestError):
        capital_versions.write_capital_rows(
            conn,
            "999991",
            _rows({"bdrq": "20260615", "plrq": "20260615", "zgb": "1"}),
            licence_id=LICENCE_ID,
            now=NOW,
        )
    assert (
        capital_versions.write_capital_rows(
            conn, CODE, [], licence_id=LICENCE_ID, now=NOW
        )
        == []
    )
    row = capital_versions.CapitalRow(
        code=CODE,
        bdrq=dt.date(2026, 6, 15),
        plrq=None,
        zgb=Decimal(1),
        payload={},
    )
    with pytest.raises(capital_versions.CapitalIngestError):
        capital_versions.visible_from(
            conn, row, first_seen=NOW, first_backfill=False, backfill_day=None
        )


def test_deadline_branches_and_calendar_gap(conn: Connection) -> None:
    assert capital_versions._deadline(dt.date(2026, 3, 31)) == dt.date(2026, 4, 30)
    assert capital_versions._deadline(dt.date(2026, 6, 30)) == dt.date(2026, 8, 31)
    assert capital_versions._deadline(dt.date(2026, 9, 30)) == dt.date(2026, 10, 31)
    assert capital_versions._deadline(dt.date(2026, 12, 31)) == dt.date(2027, 4, 30)
    far = capital_versions.CapitalRow(
        code=CODE,
        bdrq=dt.date(2035, 1, 1),
        plrq=dt.date(2035, 1, 1),
        zgb=Decimal(1),
        payload={},
    )
    with pytest.raises(capital_versions.CapitalIngestError):
        capital_versions.visible_from(
            conn, far, first_seen=NOW, first_backfill=False, backfill_day=None
        )


def test_first_backfill_non_quarter_uses_plrq_only(conn: Connection) -> None:
    _write(
        conn,
        [{"bdrq": "20260515", "plrq": "20260515", "zgb": "1000000000"}],
        now=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC),
        first_backfill=True,
        backfill_day=dt.date(2026, 12, 1),
        window_end=dt.date(2026, 12, 1),
    )
    row = _versions(conn)[0]
    assert row["pit_basis"] == ["plrq_only"]
    assert row["is_first_backfill"] is True


def test_collect_capital_direct_egress_and_errors(
    conn: Connection, monkeypatch
) -> None:
    monkeypatch.setattr(capital_versions, "write_capital_rows", lambda *a, **k: [])
    bodies = iter(
        [
            egress.EgressResult(status=200, body=[], signal=Signal.OK, transitions=[]),
            egress.EgressResult(
                status=404, body=None, signal=Signal.CLIENT_ERROR, transitions=[]
            ),
            egress.EgressResult(
                status=500, body=None, signal=Signal.SERVER_ERROR, transitions=[]
            ),
        ]
    )
    monkeypatch.setattr(egress, "mairui_get", lambda **k: next(bodies))
    assert (
        capital_versions.collect_capital(
            conn.engine,
            CODE,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            lease=None,
            core=None,
            secret="",
            clock=lambda: NOW,
            sender=None,
            stop=Path("/nonexistent/STOP"),
            halt=Path("/nonexistent/HALT"),
        )
        == []
    )
    assert (
        capital_versions.collect_capital(
            conn.engine,
            CODE,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            lease=None,
            core=None,
            secret="",
            clock=lambda: NOW,
            sender=None,
            stop=Path("/nonexistent/STOP"),
            halt=Path("/nonexistent/HALT"),
        )
        == []
    )
    with pytest.raises(capital_versions.CapitalIngestError):
        capital_versions.collect_capital(
            conn.engine,
            CODE,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            lease=None,
            core=None,
            secret="",
            clock=lambda: NOW,
            sender=None,
            stop=Path("/nonexistent/STOP"),
            halt=Path("/nonexistent/HALT"),
        )


def test_reader_rejects_naive_and_empty_scope(conn: Connection) -> None:
    with pytest.raises(ValueError):
        select_capital_version(
            conn,
            licence_id=LICENCE_ID,
            code="999992.SH",
            as_of=NOW.replace(tzinfo=None),
        )
    assert (
        select_capital_version(
            conn,
            licence_id=LICENCE_ID,
            code="999992.SH",
            as_of=_at(dt.date(2026, 6, 16)),
        )
        is None
    )


def test_capital_version_constraints_reject_bad_rows(conn: Connection) -> None:
    _write(conn, [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}])
    base = _versions(conn)[0].copy()
    variants = {
        "missing_time": lambda r: r.pop("first_seen_at"),
        "bad_licence": lambda r: r.update(source_licence_id=uuid.uuid4()),
        "payload_not_object": lambda r: r.update(payload="x"),
        "payload_hash_not_hex": lambda r: r.update(payload_hash="x"),
        "empty_code": lambda r: r.update(code=""),
    }
    for mutate in variants.values():
        row = base.copy()
        row["id"] = uuid.uuid4()
        row["revision"] = 99
        row["bdrq"] = dt.date(2026, 6, 16)
        row["payload_hash"] = "0" * 64
        mutate(row)
        with pytest.raises(DBAPIError), conn.begin_nested():
            conn.execute(insert(security_capital_versions).values(**row))


def test_capital_fk_modes(conn: Connection) -> None:
    rows = conn.execute(
        __import__("sqlalchemy").text(
            "SELECT conname, condeferred, confdeltype FROM pg_constraint "
            "WHERE conname IN ('fk_security_capital_versions_licence', "
            "'fk_security_capital_versions_receipt', 'fk_security_capital_versions_supersedes')"
        )
    ).all()
    by_name = {row[0]: row for row in rows}
    assert by_name["fk_security_capital_versions_licence"][2] == "r"
    assert by_name["fk_security_capital_versions_receipt"][1] is True
    assert by_name["fk_security_capital_versions_supersedes"][1] is True


def test_same_payload_replay_ignores_window_and_ledger(conn: Connection) -> None:
    item = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}
    assert len(_write(conn, [item], window_start=dt.date(2026, 6, 15))) == 1
    assert (
        len(
            _write(
                conn,
                [item],
                window_start=dt.date(2026, 1, 1),
                window_end=dt.date(2026, 12, 31),
            )
        )
        == 0
    )
    assert len(_versions(conn)) == 1
    assert len(conn.execute(select(reader_ingest_receipts)).all()) == 1
    assert len(conn.execute(select(security_capital_version_observations)).all()) == 1


def test_same_window_different_payload_gets_new_receipt_and_version(
    conn: Connection,
) -> None:
    first = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}
    second = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1050000000", "tag": "x"}
    window = {"window_start": dt.date(2026, 6, 15), "window_end": dt.date(2026, 6, 15)}
    assert len(_write(conn, [first], **window)) == 1
    assert len(_write(conn, [second], **window)) == 1
    assert len(_versions(conn)) == 2
    assert len(conn.execute(select(security_capital_version_observations)).all()) == 2
    receipts = conn.execute(
        select(
            reader_ingest_receipts.c.window_start, reader_ingest_receipts.c.window_end
        )
    ).all()
    assert receipts == [(dt.date(2026, 6, 15), dt.date(2026, 6, 15))] * 2


def test_all_missing_plrq_replay_does_not_add_receipt_or_raw(conn: Connection) -> None:
    item = {"bdrq": "20260615", "plrq": "-", "zgb": "1000000000"}
    assert _write(conn, [item]) == []
    assert _write(conn, [item]) == []
    assert len(_versions(conn)) == 0
    assert len(conn.execute(select(reader_ingest_receipts)).all()) == 1
    assert len(conn.execute(select(raw_payloads)).all()) == 1


def test_mixed_missing_plrq_replay_does_not_add_receipt_or_raw(
    conn: Connection,
) -> None:
    rows = _rows(
        {"bdrq": "20260615", "plrq": "-", "zgb": "1000000000"},
        {"bdrq": "20260616", "plrq": "20260616", "zgb": "1000000000"},
    )
    assert (
        len(
            capital_versions.write_capital_rows(
                conn,
                CODE,
                rows,
                licence_id=LICENCE_ID,
                now=dt.datetime(2026, 6, 16, 20, tzinfo=dt.UTC),
            )
        )
        == 1
    )
    assert (
        capital_versions.write_capital_rows(
            conn,
            CODE,
            rows,
            licence_id=LICENCE_ID,
            now=dt.datetime(2026, 6, 16, 21, tzinfo=dt.UTC),
        )
        == []
    )
    assert len(_versions(conn)) == 1
    assert len(conn.execute(select(security_capital_version_observations)).all()) == 1
    assert len(conn.execute(select(reader_ingest_receipts)).all()) == 1
    assert len(conn.execute(select(raw_payloads)).all()) == 1


def test_missing_plrq_then_same_window_later_is_readable(conn: Connection) -> None:
    window = {"window_start": dt.date(2026, 6, 15), "window_end": dt.date(2026, 6, 15)}
    assert (
        _write(conn, [{"bdrq": "20260615", "plrq": "-", "zgb": "1000000000"}], **window)
        == []
    )
    assert len(_versions(conn)) == 0
    assert len(conn.execute(select(raw_payloads)).all()) == 1
    assert (
        len(
            _write(
                conn,
                [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}],
                **window,
            )
        )
        == 1
    )
    assert len(conn.execute(select(reader_ingest_receipts)).all()) == 2
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 16))
    )
    assert picked is not None and picked.zgb == Decimal(1000000000)


def test_mixed_response_keeps_readable_row_and_raw_for_missing_plrq(
    conn: Connection,
) -> None:
    rows = _rows(
        {"bdrq": "20260615", "plrq": "-", "zgb": "1000000000"},
        {"bdrq": "20260616", "plrq": "20260616", "zgb": "1000000000"},
    )
    assert (
        len(
            capital_versions.write_capital_rows(
                conn,
                CODE,
                rows,
                licence_id=LICENCE_ID,
                now=dt.datetime(2026, 6, 16, 20, tzinfo=dt.UTC),
            )
        )
        == 1
    )
    assert len(_versions(conn)) == 1
    assert len(conn.execute(select(raw_payloads)).all()) == 1
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 17))
    )
    assert picked is not None and picked.bdrq == dt.date(2026, 6, 16)


class _SameTransactionEngine:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    @contextmanager
    def begin(self) -> Iterator[Connection]:
        yield self.connection


def test_collect_capital_normal_entry_passes_nine_row_table(
    conn: Connection, monkeypatch
) -> None:
    bodies = [
        (
            [{"bdrq": "20260331", "plrq": "20260331", "zgb": "800000000"}],
            dt.datetime(2026, 4, 1, 18, tzinfo=dt.UTC),
        ),
        (
            [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}],
            dt.datetime(2026, 6, 15, 20, tzinfo=dt.UTC),
        ),
        (
            [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1050000000"}],
            dt.datetime(2026, 7, 10, 11, tzinfo=dt.UTC),
        ),
        (
            [
                {
                    "bdrq": "20260615",
                    "plrq": "20260615",
                    "zgb": "1000000000",
                    "tag": "b3",
                }
            ],
            dt.datetime(2026, 7, 20, 18, tzinfo=dt.UTC),
        ),
    ]
    calls = iter(bodies)

    def fake_get(**kwargs: object) -> egress.EgressResult:
        body, _ = next(calls)
        return egress.EgressResult(
            status=200, body=body, signal=Signal.OK, transitions=[]
        )

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    for _, now in bodies:
        capital_versions.collect_capital(
            _SameTransactionEngine(conn),
            CODE,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            lease=None,
            core=None,
            secret="",
            clock=lambda now=now: now,
            sender=None,
            stop=Path("/nonexistent/STOP"),
            halt=Path("/nonexistent/HALT"),
        )
    rows = _versions(conn)
    assert len(rows) == 4
    assert [row["revision"] for row in rows if row["bdrq"] == dt.date(2026, 6, 15)] == [
        1,
        2,
        3,
    ]
    expected = [
        (dt.date(2026, 4, 1), None),
        (dt.date(2026, 4, 2), Decimal(800000000)),
        (dt.date(2026, 6, 12), Decimal(800000000)),
        (dt.date(2026, 6, 15), Decimal(800000000)),
        (dt.date(2026, 6, 16), Decimal(1000000000)),
        (dt.date(2026, 7, 10), Decimal(1000000000)),
        (dt.date(2026, 7, 13), Decimal(1050000000)),
        (dt.date(2026, 7, 20), Decimal(1050000000)),
        (dt.date(2026, 7, 21), Decimal(1000000000)),
    ]
    for day, zgb in expected:
        picked = select_capital_version(
            conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(day)
        )
        if zgb is None:
            assert picked is None, day
        else:
            assert picked is not None and picked.zgb == zgb, day


def test_same_response_tie_keeps_both_and_maps_conflict(conn: Connection) -> None:
    rows = _rows(
        {"bdrq": "20260915", "plrq": "20260915", "zgb": "101"},
        {"bdrq": "20260915", "plrq": "20260915", "zgb": "102"},
    )
    assert (
        len(
            capital_versions.write_capital_rows(
                conn,
                CODE,
                rows,
                licence_id=LICENCE_ID,
                now=dt.datetime(2026, 9, 15, 20, tzinfo=dt.UTC),
            )
        )
        == 2
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 9, 16))
    )
    assert picked is not None
    assert picked.zgb is None
    assert picked.conflict is True
    assert picked.conflict_reason == "data_conflict"
    assert len(_versions(conn)) == 2


def test_same_response_tie_reverse_keeps_both(conn: Connection) -> None:
    rows = _rows(
        {"bdrq": "20260915", "plrq": "20260915", "zgb": "102"},
        {"bdrq": "20260915", "plrq": "20260915", "zgb": "101"},
    )
    assert (
        len(
            capital_versions.write_capital_rows(
                conn,
                CODE,
                rows,
                licence_id=LICENCE_ID,
                now=dt.datetime(2026, 9, 15, 20, tzinfo=dt.UTC),
            )
        )
        == 2
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 9, 16))
    )
    assert picked is not None and picked.zgb is None and picked.conflict is True
    assert len(_versions(conn)) == 2


def test_reader_prefers_later_pit_before_correction_chain(conn: Connection) -> None:
    later = _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "201"}],
        now=dt.datetime(2026, 10, 13, 18, tzinfo=dt.UTC),
    )
    assert later
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "202"}],
        now=dt.datetime(2026, 10, 12, 18, tzinfo=dt.UTC),
        supersedes_id=later[0].version_id,
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 10, 14))
    )
    assert picked is not None and picked.zgb == Decimal(201)


def test_reader_exposes_pit_basis(conn: Connection) -> None:
    _write(
        conn,
        [{"bdrq": "20251231", "plrq": "20251231", "zgb": "800000000"}],
        now=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC),
        first_backfill=True,
        backfill_day=dt.date(2026, 12, 1),
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 5, 1))
    )
    assert picked is not None and picked.pit_basis == ("capital_deadline",)
    _write(
        conn,
        [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}],
        now=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC),
        first_backfill=True,
        backfill_day=dt.date(2026, 12, 1),
    )
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 12, 2))
    )
    assert picked is not None and picked.pit_basis == ("plrq_only",)


def test_reader_rejects_inactive_admin_hold_and_deleted_licence(
    conn: Connection,
) -> None:
    _write(conn, [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}])
    conn.execute(insert(licence_tables.user_data_licence_holds).values(user_id=USER_ID))
    assert (
        select_capital_version(
            conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 16))
        )
        is None
    )
    conn.execute(
        delete(licence_tables.user_data_licence_holds).where(
            licence_tables.user_data_licence_holds.c.user_id == USER_ID
        )
    )
    conn.execute(
        update(licence_tables.user_data_licences)
        .where(licence_tables.user_data_licences.c.id == LICENCE_ID)
        .values(status="ip_limited")
    )
    assert (
        select_capital_version(
            conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 16))
        )
        is None
    )
    conn.execute(
        update(licence_tables.user_data_licences)
        .where(licence_tables.user_data_licences.c.id == LICENCE_ID)
        .values(
            status="active",
            deleted_at=NOW,
            ciphertext=None,
            licence_hmac=None,
        )
    )
    assert (
        select_capital_version(
            conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 16))
        )
        is None
    )


def test_reader_maps_nonpositive_zgb_to_null(conn: Connection) -> None:
    _write(conn, [{"bdrq": "20260615", "plrq": "20260615", "zgb": "0"}])
    _write(
        conn,
        [{"bdrq": "20260616", "plrq": "20260616", "zgb": "-1"}],
        now=NOW + dt.timedelta(days=1),
    )
    rows = _versions(conn)
    assert [row["zgb"] for row in rows] == [None, None]
    picked = select_capital_version(
        conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 6, 17))
    )
    assert picked is not None and picked.zgb is None


def test_listing_date_floors_pit(conn: Connection) -> None:
    conn.execute(
        insert(securities).values(
            code=CODE,
            type="stock",
            name="D-M8-1",
            exchange="SH",
            list_date=dt.date(2026, 8, 3),
            listing_status="listed",
        )
    )
    _write(
        conn,
        [{"bdrq": "20260701", "plrq": "20260701", "zgb": "1000000000"}],
        now=dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC),
        first_backfill=True,
        backfill_day=dt.date(2026, 12, 1),
    )
    row = _versions(conn)[0]
    assert row["pit_visible_from"] == dt.datetime(2026, 8, 3, 9, 30, tzinfo=BJ)
    assert (
        select_capital_version(
            conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 7, 1))
        )
        is None
    )
    assert (
        select_capital_version(
            conn, licence_id=LICENCE_ID, code=CODE, as_of=_at(dt.date(2026, 8, 3))
        )
        is not None
    )
