"""Exercise target-day listing evidence in disposable PostgreSQL."""

from __future__ import annotations

import datetime as dt
import hashlib
import json

from app.cli.__main__ import main
from app.db.engine import engine_for
from app.db.tables import market
from app.marketdata.daily_bars import listed_sh_sz_codes
from app.master.listing_pools import listing_preview, read_listing_pools
from sqlalchemy import Connection, Engine, event

from tests.backend.unit.test_master_sync_pg_s2 import conn as conn  # noqa: PLC0414
from tests.backend.unit.test_master_sync_pg_s2 import owned_engine as owned_engine  # noqa: PLC0414

DAY = dt.date(2026, 11, 30)
NEXT = DAY + dt.timedelta(days=1)
PREVIOUS = DAY - dt.timedelta(days=1)
IPO = dt.date(2020, 1, 1)
STAMP = dt.datetime(2026, 11, 30, 12, tzinfo=dt.UTC)
SH_A = "999991.SH"
SH_B = "999992.SH"
SH_C = "999993.SH"
SH_D = "999994.SH"
SH_E = "999995.SH"
BJ_A = "920997.BJ"
BJ_B = "439997.BJ"


def seed(
    conn: Connection,
    code: str,
    *,
    listing_status: str = "listed",
    list_date: dt.date | None = IPO,
    delist_date: dt.date | None = None,
    basis: str = "listing",
) -> None:
    conn.execute(
        market.securities.insert().values(
            code=code,
            exchange=code.split(".")[1],
            type="stock",
            name="合成证券",
            listing_status=listing_status,
            list_date=list_date,
            delist_date=delist_date,
            list_date_basis=basis,
        )
    )


def interval(
    conn: Connection,
    code: str,
    status: str = "listed",
    *,
    start: dt.date = IPO,
    end: dt.date | None = None,
) -> None:
    conn.execute(
        market.security_listing_status_history.insert().values(
            code=code,
            listing_status=status,
            valid_from=start,
            valid_until=end,
            reason="exchange_list",
        )
    )


def snapshot(
    conn: Connection, source: str, day: dt.date = DAY, *, status: str = "ok"
) -> None:
    digest = hashlib.sha256(f"{source}/{day}".encode()).hexdigest()
    conn.execute(
        market.master_snapshots.insert().values(
            source=source,
            url="https://example.invalid/fixture",
            fetched_at=STAMP,
            trade_date=day,
            row_count=1,
            sha256=digest,
            parse_status=status,
        )
    )


def run(
    conn: Connection, source: str, *, day: dt.date = DAY, finished: bool = True
) -> None:
    conn.execute(
        market.master_runs.insert().values(
            started_at=STAMP,
            finished_at=STAMP if finished else None,
            status="partial" if finished else None,
            trigger="manual",
            stats={
                "trade_date": day.isoformat(),
                "sources": {source: {"status": "ok"}},
            },
        )
    )


def test_covered_exchange_counts_and_separate_bj(conn: Connection) -> None:
    snapshot(conn, "sse_list")
    run(conn, "szse_list")  # same content can be deduped in master_snapshots
    snapshot(conn, "bse_list")
    for code in (SH_B, SH_A, BJ_A):
        seed(conn, code, basis="neeq_select" if code == BJ_A else "listing")
        interval(conn, code)
    pools = read_listing_pools(conn, DAY)
    assert pools["SH"].listed == (SH_A, SH_B)
    assert pools["SZ"].listed == ()
    assert pools["BJ"].listed == (BJ_A,)
    assert listing_preview(conn, DAY) == {
        "trade_date": str(DAY),
        "exchanges": {
            "SH": {
                "snapshot_covered": True,
                "listed": 2,
                "pending": 0,
                "pending_reasons": {},
            },
            "SZ": {
                "snapshot_covered": True,
                "listed": 0,
                "pending": 0,
                "pending_reasons": {},
            },
            "BJ": {
                "snapshot_covered": True,
                "listed": 1,
                "pending": 0,
                "pending_reasons": {},
            },
        },
    }


def test_uncovered_dates_and_sources_fail_closed(conn: Connection) -> None:
    snapshot(conn, "sse_list", PREVIOUS)
    snapshot(conn, "sse_list", NEXT, status="rejected")
    snapshot(
        conn, "mairui_list"
    )  # Risk/flag snapshot cannot prove the exchange roster.
    snapshot(conn, "sse_delist")
    run(conn, "sse_list", finished=False)
    seed(conn, SH_A)
    interval(conn, SH_A)
    seed(conn, BJ_A)
    interval(conn, BJ_A)
    for day in (DAY, NEXT):
        pools = read_listing_pools(conn, day)
        assert pools["SH"].listed == ()
        assert pools["SH"].pending == {SH_A: "snapshot_uncovered"}
        assert pools["BJ"].pending == {BJ_A: "snapshot_uncovered"}
        assert not pools["SZ"].snapshot_covered
    assert listed_sh_sz_codes(conn, NEXT) == [SH_A]


def test_target_day_requires_its_own_coverage(conn: Connection) -> None:
    snapshot(conn, "sse_list", NEXT)
    seed(conn, SH_A)
    interval(conn, SH_A)
    assert read_listing_pools(conn, DAY)["SH"].pending == {SH_A: "snapshot_uncovered"}
    assert read_listing_pools(conn, NEXT)["SH"].listed == (SH_A,)


def test_missing_evidence_and_known_nonlisted_states(conn: Connection) -> None:
    snapshot(conn, "sse_list")
    seed(conn, SH_A)
    seed(conn, SH_B, list_date=None)
    interval(conn, SH_B)
    seed(conn, SH_C)
    interval(conn, SH_C, "delisting_period")
    seed(conn, SH_D)
    interval(conn, SH_D, "missing_from_list")
    seed(conn, SH_E, list_date=NEXT)
    interval(conn, SH_E, start=DAY)

    pool = read_listing_pools(conn, DAY)["SH"]
    assert pool.listed == ()
    assert pool.pending == {SH_A: "listing_status_uncovered", SH_B: "list_date_unknown"}
    assert listed_sh_sz_codes(conn, DAY) == [SH_A, SH_B]


def test_delisting_and_relisting_boundaries(conn: Connection) -> None:
    for day in (PREVIOUS, DAY, NEXT):
        snapshot(conn, "sse_list", day)
    seed(conn, SH_A, listing_status="delisted", delist_date=DAY)
    interval(conn, SH_A, start=IPO, end=DAY)
    interval(conn, SH_A, "delisted", start=DAY)
    seed(conn, SH_B)
    interval(conn, SH_B, end=DAY)
    interval(conn, SH_B, "delisted", start=DAY, end=NEXT)
    interval(conn, SH_B, start=NEXT)
    assert read_listing_pools(conn, PREVIOUS)["SH"].listed == (SH_A, SH_B)
    assert read_listing_pools(conn, DAY)["SH"].listed == ()
    assert read_listing_pools(conn, NEXT)["SH"].listed == (SH_B,)


def test_bj_neeq_boundary_is_unverified_before_exchange_open(conn: Connection) -> None:
    before_open = dt.date(2021, 11, 14)
    open_day = dt.date(2021, 11, 15)
    for day in (before_open, open_day):
        snapshot(conn, "bse_list", day)
    seed(conn, BJ_B, basis="neeq_select")
    interval(conn, BJ_B)
    assert read_listing_pools(conn, before_open)["BJ"].pending == {
        BJ_B: "bse_listing_date_unverified"
    }
    assert read_listing_pools(conn, open_day)["BJ"].listed == (BJ_B,)


def test_preview_cli_runs_read_only(
    owned_engine: Engine,
    monkeypatch,
    capsys,
) -> None:
    url = owned_engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    engine = engine_for(url)
    read_only = []

    def observe(conn, *_args):
        read_only.append(conn.get_execution_options().get("postgresql_readonly"))

    event.listen(engine, "before_cursor_execute", observe)
    try:
        assert main(["master-listing-preview", "--trade-date", str(DAY)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["trade_date"] == str(DAY)
        assert all(
            not values["snapshot_covered"] for values in result["exchanges"].values()
        )
        assert read_only and all(read_only)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
        engine.dispose()
