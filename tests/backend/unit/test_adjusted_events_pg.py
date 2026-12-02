"""S1 source evidence: licensed JNFH rows keep PIT provenance and replay idempotently."""
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

from app.db.tables.market import ex_rights_events, raw_payloads
from app.ingest.adjusted_events import record_jnfh_events
from sqlalchemy import insert, select

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CODE = "999991.SH"
LICENCE = uuid4()
AT = datetime(2026, 6, 15, 10, tzinfo=UTC)


def _payload(conn, body):
    return conn.execute(insert(raw_payloads).values(
        endpoint="/hscp/jnfh/{code}/", params_hash="a" * 64,
        body=body, body_hash="b" * 64, fetched_at=AT,
    ).returning(raw_payloads.c.id)).scalar_one()


def _row(**extra):
    row = {"code": CODE, "line": "实施", "sdate": "2026-06-12", "cdate": "2026-06-15",
           "give": "1", "change": "0", "send": "0"}
    row.update(extra)
    return row


def test_provenance_and_replay_idempotence(isolated_pg):  # noqa: F811
    with isolated_pg.begin() as conn:
        raw = _payload(conn, {"synthetic": True})
        assert record_jnfh_events(conn, [_row()], code=CODE, licence_id=LICENCE,
                                  raw_payload_id=raw, registered_at=AT) == 1
        assert record_jnfh_events(conn, [_row()], code=CODE, licence_id=LICENCE,
                                  raw_payload_id=raw, registered_at=AT) == 0
        rows = conn.execute(select(ex_rights_events).order_by(
            ex_rights_events.c.registered_at)).mappings().all()
        assert len(rows) == 1
        first = rows[0]
        assert (first["announced_on"], first["source_licence_id"], first["raw_payload_id"]) == (
            date(2026, 6, 12), LICENCE, raw)
        assert first["source"] == "mairui_jnfh" and first["registered_at"] == AT

        # A later, different snapshot is a new visible revision; the old PIT row stays put.
        late = AT.replace(day=17)
        assert record_jnfh_events(conn, [_row(send="2")], code=CODE, licence_id=LICENCE,
                                  raw_payload_id=raw, registered_at=late) == 1
        rows = conn.execute(select(ex_rights_events).order_by(
            ex_rights_events.c.registered_at)).mappings().all()
        assert len(rows) == 2
        assert rows[0]["announced_on"] == date(2026, 6, 12)
        assert rows[0]["registered_at"] == AT
        assert rows[1]["registered_at"] == late and rows[1]["cash_per_share"] == Decimal("0.2")


def test_incomplete_nonimplemented_and_foreign_rows_are_rejected_or_skipped(isolated_pg):  # noqa: F811
    with isolated_pg.begin() as conn:
        raw = _payload(conn, {"synthetic": True})
        assert record_jnfh_events(conn, [_row(line="预案")], code=CODE, licence_id=LICENCE,
                                  raw_payload_id=raw, registered_at=AT) == 0
        assert record_jnfh_events(conn, [_row(cdate="--")], code=CODE, licence_id=LICENCE,
                                  raw_payload_id=raw, registered_at=AT) == 0
        for bad in (_row(code="999992.SH"), _row(give="-1")):
            try:
                record_jnfh_events(conn, [bad], code=CODE, licence_id=LICENCE,
                                   raw_payload_id=raw, registered_at=AT)
            except ValueError:
                pass
            else:
                raise AssertionError(bad)
        assert conn.execute(select(ex_rights_events)).all() == []
