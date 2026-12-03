"""I-B2-5 / M12 sector fund flows (segment 1): synthetic receipts recorded under a licence.

Disposable loopback PostgreSQL migrated by alembic; fictional users, licences, sectors, concepts
and leader codes (all synthetic). Sockets may only reach loopback and egress is forbidden, so
nothing here fetches. The vendor shape follows the published field lists of #api-113 / #api-114.
"""

from __future__ import annotations

import datetime as dt
import json
import socket
import uuid
from collections.abc import Iterator
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.runtime.migration import MigrationStep
from app.db.migration_check import MigrationLineageError, require_safe_downgrade, script_directory
from app.db.tables.licences import user_data_licences
from app.db.tables.market import sector_fund_flows, trading_calendar
from app.db.tables.users import users
from app.marketdata import sector_fund_flows as flows
from app.schemas.enums import SectorKind
from sqlalchemy import insert, select, text

from tests.backend.unit.test_minute_bars_today_pg import (
    _migration_config,
    isolated_pg,  # noqa: F401
)

OWNER, OTHER, IDLE = (uuid.UUID(int=n) for n in (761, 762, 766))
LICENCE, OTHERS, IDLE_LICENCE = (uuid.UUID(int=n) for n in (763, 764, 765))
BEIJING = ZoneInfo("Asia/Shanghai")
DAY, NEXT, MONDAY = dt.date(2026, 12, 3), dt.date(2026, 12, 4), dt.date(2026, 12, 7)
INDUSTRY, CONCEPT = SectorKind.INDUSTRY, SectorKind.CONCEPT

# Raw JSON text on purpose: the long decimals must arrive exactly as written.
INDUSTRY_RECEIPT = """[
 {"t":"2026-12-0315:40:02","mc":"合成同名板块","dm":"SYN-A","zdf":1.5,"lrzj":50.5,"lczj":30.25,
  "jlr":20.25,"jlrl":40.1,"lzgmc":"合成甲","lzgdm":"999991.SH"},
 {"t":"2026-12-0315:40:02","mc":"合成零值行业","dm":"SYN-B","zdf":2.5,"lrzj":0,"lczj":0,"jlr":0,"jlrl":0},
 {"t":"2026-12-0315:40:02","mc":"合成缺值行业","dm":"SYN-C","zdf":"-2.25","lrzj":"--","lczj":null,
  "jlr":123456789.123456789,"lzgdm":""}
]"""
CONCEPT_RECEIPT = json.dumps(
    [
        {
            "t": "2026-12-0315:40:02", "mc": "合成同名板块", "dm": "SYN-K", "zdf": 3.5,
            "lrzj": 500.5, "lczj": 100.25, "jlr": 400.25, "jlrl": 79.95,
            "lzgmc": "合成乙", "lzgdm": "999992.SH",
        }
    ],
    ensure_ascii=False,
)


def at(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).replace(tzinfo=BEIJING)


def row(code: str, name: str, **fields: object) -> dict[str, object]:
    """One vendor row; numeric fields that the source did not carry are simply absent."""
    return {"t": "2026-12-0315:40:02", "mc": name, "dm": code} | fields


def receipt(*rows: dict[str, object]) -> str:
    return json.dumps(list(rows), ensure_ascii=False)


@pytest.fixture
def world(isolated_pg: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    engine = isolated_pg
    connect = socket.socket.connect

    def loopback_only(sock: socket.socket, address: object) -> Any:
        if isinstance(address, tuple):
            assert address[0] in ("127.0.0.1", "::1"), "sector flow tests never leave loopback"
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                [
                    {"id": uid, "username": f"fictional_sector_{uid.int}", "role": "user",
                     "status": "approved", "password_hash": "unused"}
                    for uid in (OWNER, OTHER, IDLE)
                ]
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                [
                    {"id": lic, "user_id": uid, "status": status, "tier": "free",
                     "seal_key_version": 1, "ciphertext": b"", "licence_hmac": lic.bytes}
                    for uid, lic, status in (
                        (OWNER, LICENCE, "active"), (OTHER, OTHERS, "active"),
                        (IDLE, IDLE_LICENCE, "expired"),
                    )
                ]
            )
        )
        # Four weeks around the fixed day: weekdays open, weekends closed.
        conn.execute(
            insert(trading_calendar).values(
                [
                    {"date": DAY + dt.timedelta(days=offset),
                     "is_open": (DAY + dt.timedelta(days=offset)).weekday() < 5}
                    for offset in range(-7, 22)
                ]
            )
        )

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("recording must never send or read credentials")

    from app.ingest import daily_lists, egress

    monkeypatch.setattr(egress, "mairui_get", forbidden)
    monkeypatch.setattr(daily_lists, "credential", forbidden)
    yield SimpleNamespace(engine=engine)


def record(
    world: SimpleNamespace, body: str, *, kind: SectorKind = INDUSTRY,
    licence: uuid.UUID = LICENCE, when: str = "2026-12-03T15:45:00",
) -> flows.Recorded:
    with world.engine.begin() as conn:
        return flows.record_sector_fund_flows(
            conn, kind=kind, licence_id=licence, fetched_at=at(when), body=body
        )


def stored(world: SimpleNamespace) -> list[tuple[Any, ...]]:
    c = sector_fund_flows.c
    columns = (
        c.kind, c.trade_date, c.sector_code, c.source_licence_id, c.revision, c.fetched_at,
        c.first_seen_at, c.net_inflow,
    )
    with world.engine.connect() as conn:
        return [tuple(r) for r in conn.execute(select(*columns).order_by(c.kind, c.sector_code, c.revision))]


def test_one_industry_and_a_same_named_concept_are_written(world: SimpleNamespace) -> None:
    assert record(world, INDUSTRY_RECEIPT) == flows.Recorded(3, 0, 0, (DAY,))
    assert record(world, CONCEPT_RECEIPT, kind=CONCEPT) == flows.Recorded(1, 0, 0, (DAY,))
    # Same name, two kinds: kept apart by kind, sector_code and licence; 0 and null stay distinct.
    rows = stored(world)
    assert {(r[0], r[1], r[2], r[4]) for r in rows} == {
        ("industry", DAY, "SYN-A", 0), ("industry", DAY, "SYN-B", 0),
        ("industry", DAY, "SYN-C", 0), ("concept", DAY, "SYN-K", 0),
    }
    assert all(r[3] == LICENCE for r in rows)
    c = sector_fund_flows.c
    with world.engine.connect() as conn:
        by_code = {
            r.sector_code: r
            for r in conn.execute(select(sector_fund_flows).where(c.kind == "industry")).all()
        }
    assert by_code["SYN-B"].net_inflow == Decimal("0") and by_code["SYN-B"].inflow == Decimal("0")
    assert by_code["SYN-C"].inflow is None and by_code["SYN-C"].outflow is None
    assert by_code["SYN-C"].net_inflow == Decimal("123456789.123456789")
    # Another licence stores its own series for the same sector and trade date without colliding.
    assert record(world, CONCEPT_RECEIPT, kind=CONCEPT, licence=OTHERS) == flows.Recorded(1, 0, 0, (DAY,))
    assert len(stored(world)) == 5


def test_replaying_a_received_response_writes_nothing(world: SimpleNamespace) -> None:
    record(world, INDUSTRY_RECEIPT)
    before = stored(world)
    assert record(world, INDUSTRY_RECEIPT, when="2026-12-03T16:30:00") == flows.Recorded(0, 0, 3, (DAY,))
    assert record(world, INDUSTRY_RECEIPT, when="2026-12-03T18:00:00") == flows.Recorded(0, 0, 3, (DAY,))
    assert stored(world) == before
    # The vendor not having updated yet repeats yesterday's content under today's arrival time.
    stale = receipt(row("SYN-A", "合成同名板块", zdf=1.5, lrzj=50.5, lczj=30.25, jlr=20.25, jlrl=40.1,
                        lzgmc="合成甲", lzgdm="999991.SH"))
    assert record(world, stale, when="2026-12-04T15:45:00") == flows.Recorded(0, 0, 1, (DAY,))
    assert stored(world) == before


def test_late_and_intraday_revisions_append_next_revision(world: SimpleNamespace) -> None:
    first = receipt(row("SYN-A", "合成板块", zdf=1.0, lrzj=100, lczj=40, jlr=60, jlrl=60))
    assert record(world, first) == flows.Recorded(1, 0, 0, (DAY,))
    changed = receipt(row("SYN-A", "合成板块", t="2026-12-0318:00:00", zdf=1.2, lrzj=150, lczj=40,
                          jlr=110, jlrl=73.33))
    assert record(world, changed, when="2026-12-03T18:05:00") == flows.Recorded(0, 1, 0, (DAY,))
    # Intraday before 15:40 on the next trading day still qualifies for the previous open day.
    morning = receipt(row("SYN-A", "合成板块", t="2026-12-0410:00:00", zdf=1.2, lrzj=150, lczj=40,
                          jlr=111, jlrl=74))
    assert record(world, morning, when="2026-12-04T10:05:00") == flows.Recorded(0, 1, 0, (DAY,))
    rows = [r for r in stored(world) if r[2] == "SYN-A"]
    assert [(r[1], r[4], r[5], r[6], str(r[7])) for r in rows] == [
        (DAY, 0, at("2026-12-03T15:45:00"), at("2026-12-03T15:45:00"), "60"),
        (DAY, 1, at("2026-12-03T18:05:00"), at("2026-12-03T15:45:00"), "110"),
        (DAY, 2, at("2026-12-04T10:05:00"), at("2026-12-03T15:45:00"), "111"),
    ]


@pytest.mark.parametrize(
    ("body", "when", "code"),
    [
        ("not json", "2026-12-03T15:45:00", "receipt_not_json"),
        ('{"data": []}', "2026-12-03T15:45:00", "receipt_not_a_list"),
        ("[1]", "2026-12-03T15:45:00", "row_not_an_object"),
        (receipt({"t": "2026-12-0315:40:02", "mc": "合成"}), "2026-12-03T15:45:00", "row_identity_missing"),
        (receipt(row("SYN-A", "合成一"), row("SYN-A", "合成二")), "2026-12-03T15:45:00", "row_code_repeated"),
        (receipt(row("SYN-A", "合成", t="2026-12-03")), "2026-12-03T15:45:00", "vendor_update_time_invalid"),
        # A valid row followed by a bad one: the whole receipt is refused, nothing is written.
        (receipt(row("SYN-A", "合成"), {"t": "bad", "mc": "合成二", "dm": "SYN-B"}),
         "2026-12-03T15:45:00", "vendor_update_time_invalid"),
        # The calendar ends on 2026-12-24, so a later arrival cannot be qualified.
        (receipt(row("SYN-A", "合成", t="2027-01-0515:40:02")),
         "2027-01-05T15:45:00", "no_qualified_trade_date"),
    ],
)
def test_refused_receipts_write_nothing(
    world: SimpleNamespace, body: str, when: str, code: str
) -> None:
    with pytest.raises(flows.SectorFlowReceiptError, match=code):
        record(world, body, when=when)
    assert stored(world) == []
    with pytest.raises(flows.SectorFlowReceiptError, match="fetched_at_without_timezone"):
        with world.engine.begin() as conn:
            flows.record_sector_fund_flows(
                conn, kind=INDUSTRY, licence_id=LICENCE, fetched_at=dt.datetime(2026, 12, 3, 15, 45),
                body=receipt(row("SYN-A", "合成")),
            )
    assert stored(world) == []


def _sector_flows_downgrade_step() -> MigrationStep:
    script = script_directory()
    revision = script.get_revision("0054")
    assert revision is not None
    return MigrationStep.downgrade_from_script(script.revision_map, revision)


def test_downgrade_0054_requires_tx_lock_and_read_committed(isolated_pg: Any) -> None:
    with isolated_pg.connect() as conn:
        assert not conn.in_transaction()
        with pytest.raises(MigrationLineageError) as refused:
            require_safe_downgrade(conn, [_sector_flows_downgrade_step()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0054: migration transaction required"
        assert not conn.in_transaction()

    with isolated_pg.begin() as reader, isolated_pg.connect() as migration:
        # Hold ACCESS SHARE until the guard's ACCESS EXCLUSIVE lock request times out.
        assert reader.execute(select(sector_fund_flows).limit(1)).first() is None
        with pytest.raises(MigrationLineageError) as refused, migration.begin():
            migration.execute(text("SET LOCAL lock_timeout = '100ms'"))
            require_safe_downgrade(migration, [_sector_flows_downgrade_step()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0054: sector fund flows check failed"
        assert refused.value.__cause__ is None and refused.value.__suppress_context__

    with isolated_pg.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with pytest.raises(MigrationLineageError) as refused, conn.begin():
            require_safe_downgrade(conn, [_sector_flows_downgrade_step()])
        assert str(refused.value) == (
            "UNSAFE_DOWNGRADE_0054: sector fund flows table is not provably empty; keep 0054"
        )


def test_downgrade_0054_preserves_nonempty_rows_and_allows_empty_roundtrip(
    world: SimpleNamespace,
) -> None:
    cfg = _migration_config(world.engine)
    # Empty table: 0054 -> 0053 -> 0054 succeeds cleanly.
    command.downgrade(cfg, "0053")
    with world.engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0053"
        assert conn.scalar(text("SELECT to_regclass('market.sector_fund_flows')")) is None
    command.upgrade(cfg, "0054")
    with world.engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0054"

    # Offline SQL cannot prove emptiness and must emit no DROP TABLE.
    cfg.output_buffer = StringIO()
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0054"):
        command.downgrade(cfg, "0054:0053", sql=True)
    assert "DROP TABLE" not in cfg.output_buffer.getvalue()

    # Non-empty table (industry + concept): any downgrade removing 0054 fails closed and keeps rows.
    assert record(world, receipt(row("SYN-A", "合成同名板块", jlr=0, lrzj=100))) == flows.Recorded(
        1, 0, 0, (DAY,)
    )
    assert record(
        world, receipt(row("SYN-K", "合成同名板块", jlr=-50, lrzj=100)), kind=CONCEPT
    ) == flows.Recorded(1, 0, 0, (DAY,))
    before = stored(world)
    assert len(before) == 2
    for target in ("0053", "-1", "0052"):
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0054"):
            command.downgrade(cfg, target)
        with world.engine.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0054"
        assert stored(world) == before
