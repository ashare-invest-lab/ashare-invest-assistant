"""Later responses over stored income statement versions (0300 same-licence ingestion).

Disposable loopback PostgreSQL migrated by Alembic; fictional users and licences, the fictitious
code 999991.SH and made-up amounts. The first receipt, the replay and the refusals are covered by
``test_financial_report_receipts_pg.py``, whose helpers this file imports.
"""

from __future__ import annotations

import datetime as dt
import hashlib

from app.cli import delete_user_data as cli
from sqlalchemy import Engine

from tests.backend.unit.test_financial_report_receipts_pg import (
    CODE,
    DAY,
    DISCLOSED,
    FY,
    LATER_DISCLOSED,
    LATER_TIMES,
    LAST_DISCLOSED,
    LAST_Q3,
    RECEIVED,
    Q3,
    _body,
    _ledger,
    _record,
    _row,
    _versions,
)
from tests.backend.unit.test_financial_report_versions_protection_pg import (  # noqa: F401
    MAINT,
    _owner,
    purge_db,
)
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401


def test_a_new_period_appends_without_touching_earlier_versions(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _record(conn, lid, _body(_row(Q3, DISCLOSED, "100"), _row(LAST_Q3, LAST_DISCLOSED, "80")))
        before = _versions(conn, lid)
        later = _record(
            conn, lid,
            _body(
                _row(Q3, DISCLOSED, "100"),
                _row(FY, dt.date(2026, 3, 26), "120"),
                _row(LAST_Q3, LAST_DISCLOSED, "80", jlr="160"),
            ),
            **LATER_TIMES,
        )
        assert (later.inserted, later.revised, later.unchanged) == (1, 0, 2)
        after = _versions(conn, lid)
        assert (after[0], after[2]) == (before[0], before[1])
        annual = after[1]
        assert (annual["period_end"], annual["report_period"], annual["revision"]) == (FY, "fy", 1)
        assert annual["payload"]["gsmgsyzzdjlr"] == "120"
        assert annual["first_seen_at"] == RECEIVED + DAY
        assert _ledger(conn) == (2, 2)


def test_another_amount_on_the_same_disclosure_day_is_a_new_revision(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _record(conn, lid, _body(_row(Q3, DISCLOSED, "100")))
        corrected = _record(conn, lid, _body(_row(Q3, DISCLOSED, "99.5")), **LATER_TIMES)
        assert (corrected.inserted, corrected.revised, corrected.unchanged) == (0, 1, 0)
        first, second = _versions(conn, lid)
        assert (first["payload"]["gsmgsyzzdjlr"], second["payload"]["gsmgsyzzdjlr"]) == ("100", "99.5")
        assert (second["announce_date"], second["is_restated"], second["supersedes_id"]) == (
            DISCLOSED, True, first["id"],
        )


def test_two_disclosures_of_one_period_in_a_response_form_a_chain(isolated_pg: Engine) -> None:
    body = _body(_row(Q3, LATER_DISCLOSED, "101"), _row(Q3, DISCLOSED, "100"))
    raw_hash = hashlib.sha256(body).hexdigest()
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        recorded = _record(conn, lid, body)
        assert (recorded.inserted, recorded.revised, recorded.unchanged) == (1, 1, 0)
        original, restated = _versions(conn, lid)
        assert (original["announce_date"], original["revision"], original["is_restated"]) == (
            DISCLOSED, 1, False,
        )
        assert (restated["announce_date"], restated["revision"]) == (LATER_DISCLOSED, 2)
        assert (restated["is_restated"], restated["supersedes_id"]) == (True, original["id"])
        assert original["receipt_id"] == restated["receipt_id"] == recorded.receipt_id
        # The response lists the later disclosure first; each key carries the row's own place.
        assert (original["observation_key"], restated["observation_key"]) == (
            f"{CODE}:{Q3}:{raw_hash}:1",
            f"{CODE}:{Q3}:{raw_hash}:0",
        )


def test_an_older_disclosure_does_not_supersede_a_newer_one(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _record(conn, lid, _body(_row(Q3, LATER_DISCLOSED, "101")))
        before = _versions(conn, lid)
        stale = _record(
            conn, lid,
            _body(_row(Q3, DISCLOSED, "100"), _row(Q3, LATER_DISCLOSED, "101")),
            **LATER_TIMES,
        )
        assert (stale.inserted, stale.revised, stale.unchanged) == (0, 0, 2)
        assert (stale.batch_id, stale.receipt_id) == (None, None)
        assert _versions(conn, lid) == before
        assert _ledger(conn) == (1, 1)


def test_each_licence_keeps_its_own_versions(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, mine = _owner(conn)
        _, theirs = _owner(conn)
        body = _body(_row(Q3, DISCLOSED, "100"))
        first = _record(conn, mine, body)
        second = _record(conn, theirs, body)
        # The same response under another licence is its own evidence, not a replay.
        assert first.batch_id != second.batch_id and first.receipt_id != second.receipt_id
        _record(conn, theirs, _body(_row(Q3, LATER_DISCLOSED, "101")), **LATER_TIMES)
        assert [(row["revision"], row["payload"]["gsmgsyzzdjlr"]) for row in _versions(conn, mine)] == [
            (1, "100"),
        ]
        assert [
            (row["revision"], row["payload"]["gsmgsyzzdjlr"]) for row in _versions(conn, theirs)
        ] == [(1, "100"), (2, "101")]
        assert _ledger(conn) == (3, 3)


def test_purge_removes_the_versions_a_licence_recorded(purge_db: Engine) -> None:
    with purge_db.begin() as conn:
        target, bystander = _owner(conn), _owner(conn)
        for owner in (target, bystander):
            _record(conn, owner[1], _body(_row(Q3, DISCLOSED, "100")))
        kept = _versions(conn, bystander[1])
    with purge_db.begin() as conn:
        conn.exec_driver_sql(f"SET LOCAL ROLE {MAINT}")
        plan = cli.build_plan(conn, target[0])
        assert plan.unknown_triggers == [] and plan.blockers == []
        cli.run_purge(conn, plan)
    with purge_db.connect() as conn:
        assert _versions(conn, target[1]) == []
        assert _versions(conn, bystander[1]) == kept
        assert _ledger(conn) == (1, 1)
