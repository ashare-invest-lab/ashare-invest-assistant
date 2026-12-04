"""0055 downgrade protection for retained raw_payloads links (request_id / batch_id).

Disposable loopback PostgreSQL migrated by Alembic; synthetic receipts, licences, and
fictional codes only. Never alters merged 0055_mairui_index_bars.py or tt21_mainline.json.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
import uuid
from decimal import Decimal
from io import StringIO
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.runtime.migration import MigrationStep
from app.db.migration_check import MigrationLineageError, require_safe_downgrade, script_directory
from app.db.tables.licences import user_data_licences
from app.db.tables.market import raw_payloads, sector_fund_flows
from app.db.tables.ops import ingest_request_log
from app.db.tables.users import users
from app.marketdata.index_bars import DATASET, ENDPOINT, ENDPOINT_KEY, final_at
from sqlalchemy import Connection, Engine, insert, select, text

from tests.backend.unit.test_minute_bars_today_pg import (
    _migration_config,
    isolated_pg,  # noqa: F401
)

BEIJING = ZoneInfo("Asia/Shanghai")
DAY = dt.date(2026, 11, 30)
STAMP = final_at(DAY) + dt.timedelta(minutes=15)
OWNER, LICENCE, BATCH = (uuid.UUID(int=n) for n in (911, 912, 913))


def _insert_raw_receipt(
    conn: Connection,
    *,
    with_request: bool,
    with_batch: bool,
) -> tuple[uuid.UUID, uuid.UUID | None, uuid.UUID | None]:
    marker = uuid.uuid4().hex
    req_id = uuid.uuid4() if with_request else None
    batch_id = BATCH if with_batch else None
    if req_id is not None:
        conn.execute(insert(ingest_request_log).values(
            id=req_id, requested_at=STAMP, requester="ingest", priority="P2",
            dataset=DATASET, endpoint_key=ENDPOINT_KEY, symbols_count=1,
            dedup_key=marker, status="done", http_status=200,
            licence_id=LICENCE, finished_at=STAMP,
        ))
    raw_id = conn.scalar(insert(raw_payloads).values(
        endpoint=ENDPOINT, params_hash=marker, body_hash=marker, fetched_at=STAMP,
        status="ok", body=[{"t": str(DAY), "o": "10", "h": "10", "l": "10", "c": "10"}],
        request_id=req_id, batch_id=batch_id,
    ).returning(raw_payloads.c.id))
    assert raw_id is not None
    return raw_id, req_id, batch_id


def _step_0055() -> MigrationStep:
    script = script_directory()
    revision = script.get_revision("0055")
    assert revision is not None
    return MigrationStep.downgrade_from_script(script.revision_map, revision)


def _link_columns_count(conn: Connection) -> int:
    return int(conn.scalar(text(
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_schema = 'market' AND table_name = 'raw_payloads' "
        "AND column_name IN ('request_id', 'batch_id')"
    )))


@pytest.fixture
def pg_at_0055(isolated_pg: Engine) -> Engine:
    """The disposable database on 0055 itself.

    Newer steps above 0055 are empty on a fresh database, so stepping down to 0055 passes their
    guards; it keeps "-1" below meaning the 0055 step.
    """
    with isolated_pg.connect() as conn:
        current = conn.scalar(text("SELECT version_num FROM public.alembic_version"))
    if current != "0055":
        command.downgrade(_migration_config(isolated_pg), "0055")
        with isolated_pg.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0055"
    return isolated_pg


@pytest.mark.parametrize(
    ("with_request", "with_batch"),
    [(True, False), (False, True), (True, True)],
    ids=["request_only", "batch_only", "both"],
)
@pytest.mark.usefixtures("pg_at_0055")
def test_downgrade_0055_blocks_retained_raw_payload_links(
    isolated_pg: Engine, with_request: bool, with_batch: bool,
) -> None:
    cfg = _migration_config(isolated_pg)
    with isolated_pg.begin() as conn:
        raw_id, req_id, batch_id = _insert_raw_receipt(
            conn, with_request=with_request, with_batch=with_batch
        )
        projected = conn.execute(text(
            "SELECT (SELECT count(*) FROM market.index_daily_bar_versions), "
            "(SELECT count(*) FROM market.daily_bars WHERE source = 'mairui_index')"
        )).one()
    assert tuple(projected) == (0, 0)

    for target in ("0054", "-1", "0053"):
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0055.*retained mairui_index history"):
            command.downgrade(cfg, target)
        with isolated_pg.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0055"
            assert _link_columns_count(conn) == 2
            assert conn.scalar(text("SELECT to_regclass('market.index_daily_bar_versions')")) is not None
            assert conn.scalar(text("SELECT to_regclass('market.sector_fund_flows')")) is not None
            row = conn.execute(
                select(raw_payloads.c.request_id, raw_payloads.c.batch_id)
                .where(raw_payloads.c.id == raw_id)
            ).one()
            assert (row.request_id, row.batch_id) == (req_id, batch_id)


@pytest.mark.parametrize(
    ("with_request", "with_batch"),
    [(True, False), (False, True)],
    ids=["request_only", "batch_only"],
)
@pytest.mark.usefixtures("pg_at_0055")
def test_downgrade_0055_blocks_concurrent_raw_writer_before_ddl(
    isolated_pg: Engine, with_request: bool, with_batch: bool,
) -> None:
    cfg = _migration_config(isolated_pg)
    result: dict[str, Any] = {}

    def run_downgrade() -> None:
        try:
            command.downgrade(cfg, "0054")
            result["outcome"] = "succeeded"
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc

    with isolated_pg.connect() as writer:
        tx = writer.begin()
        writer_pid = writer.scalar(text("SELECT pg_backend_pid()"))
        raw_id, req_id, batch_id = _insert_raw_receipt(
            writer, with_request=with_request, with_batch=with_batch
        )
        worker = threading.Thread(target=run_downgrade, daemon=True)
        worker.start()

        blocked_query: str | None = None
        deadline = time.monotonic() + 15.0
        with isolated_pg.connect().execution_options(isolation_level="AUTOCOMMIT") as observer:
            while time.monotonic() < deadline and worker.is_alive():
                row = observer.execute(
                    text(
                        "SELECT query FROM pg_stat_activity "
                        "WHERE datname = current_database() "
                        "AND pid <> :wpid "
                        "AND :wpid = ANY(pg_blocking_pids(pid))"
                    ),
                    {"wpid": writer_pid},
                ).first()
                if row is not None:
                    blocked_query = str(row[0])
                    break
                time.sleep(0.05)

        tx.commit()
        worker.join(timeout=15.0)
        assert not worker.is_alive()

    assert blocked_query is not None, "downgrade must block on the uncommitted raw_payloads writer"
    assert "LOCK TABLE" in blocked_query.upper()
    assert "DROP TABLE" not in blocked_query.upper() and "ALTER TABLE" not in blocked_query.upper()
    assert isinstance(result.get("error"), MigrationLineageError)
    assert "UNSAFE_DOWNGRADE_0055" in str(result["error"])

    with isolated_pg.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0055"
        assert _link_columns_count(conn) == 2
        saved = conn.execute(
            select(raw_payloads.c.request_id, raw_payloads.c.batch_id)
            .where(raw_payloads.c.id == raw_id)
        ).one()
        assert (saved.request_id, saved.batch_id) == (req_id, batch_id)


def test_downgrade_0055_tx_lock_isolation_rls_and_offline_fail_closed(isolated_pg: Engine) -> None:
    # 1. Requires an existing transaction; never opens an implicit tx or lock.
    with isolated_pg.connect() as conn:
        assert not conn.in_transaction()
        with pytest.raises(MigrationLineageError) as refused:
            require_safe_downgrade(conn, [_step_0055()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0055: migration transaction required"
        assert not conn.in_transaction()

    # 2. Lock timeout fails closed without leaking SQL details.
    with isolated_pg.begin() as reader, isolated_pg.connect() as migration:
        assert reader.execute(select(raw_payloads).limit(1)).first() is None
        with pytest.raises(MigrationLineageError) as refused, migration.begin():
            migration.execute(text("SET LOCAL lock_timeout = '100ms'"))
            require_safe_downgrade(migration, [_step_0055()])
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0055: index raw-payload check failed"
        assert refused.value.__cause__ is None and refused.value.__suppress_context__

    # 3. Non-READ COMMITTED isolation fails closed even on an empty table.
    with isolated_pg.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0055"), conn.begin():
            require_safe_downgrade(conn, [_step_0055()])

    # 4. Active row-level security on market.raw_payloads fails closed even when no rows are visible.
    role = f"rls_0055_{uuid.uuid4().hex[:8]}"
    with isolated_pg.begin() as conn:
        owner_ident = str(conn.scalar(text("SELECT quote_ident(current_user)")))
        conn.execute(text(f"CREATE ROLE {role} NOBYPASSRLS"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA market TO {role}"))
        conn.execute(text(
            f"GRANT SELECT ON market.raw_payloads, market.index_daily_bar_versions, "
            f"market.daily_bars TO {role}"
        ))
        conn.execute(text(f"ALTER TABLE market.raw_payloads OWNER TO {role}"))
        conn.execute(text(f"ALTER TABLE market.index_daily_bar_versions OWNER TO {role}"))
        conn.execute(text(f"ALTER TABLE market.daily_bars OWNER TO {role}"))
        conn.execute(text("ALTER TABLE market.raw_payloads ENABLE ROW LEVEL SECURITY"))
        conn.execute(text("ALTER TABLE market.raw_payloads FORCE ROW LEVEL SECURITY"))
    try:
        with isolated_pg.connect() as conn, conn.begin():
            conn.execute(text(f"SET LOCAL ROLE {role}"))
            with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0055"):
                require_safe_downgrade(conn, [_step_0055()])
    finally:
        with isolated_pg.begin() as conn:
            conn.execute(text("ALTER TABLE market.raw_payloads NO FORCE ROW LEVEL SECURITY"))
            conn.execute(text("ALTER TABLE market.raw_payloads DISABLE ROW LEVEL SECURITY"))
            conn.execute(text(f"ALTER TABLE market.raw_payloads OWNER TO {owner_ident}"))
            conn.execute(text(f"ALTER TABLE market.index_daily_bar_versions OWNER TO {owner_ident}"))
            conn.execute(text(f"ALTER TABLE market.daily_bars OWNER TO {owner_ident}"))
            conn.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA market FROM {role}"))
            conn.execute(text(f"REVOKE USAGE ON SCHEMA market FROM {role}"))
            conn.execute(text(f"DROP ROLE {role}"))

    # 5. Offline SQL mode refuses before emitting DROP TABLE or ALTER TABLE.
    cfg = _migration_config(isolated_pg)
    for span in ("0055:0054", "0055:0053"):
        cfg.output_buffer = StringIO()
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0055"):
            command.downgrade(cfg, span, sql=True)
        out = cfg.output_buffer.getvalue()
        assert "DROP TABLE" not in out and "ALTER TABLE" not in out


def test_downgrade_0055_allows_empty_or_unlinked_raw_and_cross_step_checks_0054(
    isolated_pg: Engine,
) -> None:
    cfg = _migration_config(isolated_pg)
    # An unrelated pre-0055 raw payload with both link columns NULL does not block empty 0055.
    with isolated_pg.begin() as conn:
        unlinked_id, _, _ = _insert_raw_receipt(conn, with_request=False, with_batch=False)

    command.downgrade(cfg, "0054")
    with isolated_pg.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0054"
        assert _link_columns_count(conn) == 0
        assert conn.scalar(select(raw_payloads.c.id).where(raw_payloads.c.id == unlinked_id)) == unlinked_id
    command.upgrade(cfg, "0055")
    with isolated_pg.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0055"
        assert _link_columns_count(conn) == 2

    # Cross-step 0055 -> 0053 with 0055 empty but 0054 non-empty must stop before any DDL.
    with isolated_pg.begin() as conn:
        conn.execute(insert(users).values(
            id=OWNER, username="fictional_0055_cross", role="user",
            status="approved", password_hash="unused",
        ))
        conn.execute(insert(user_data_licences).values(
            id=LICENCE, user_id=OWNER, status="active", tier="free",
            seal_key_version=1, ciphertext=b"", licence_hmac=LICENCE.bytes,
        ))
        conn.execute(insert(sector_fund_flows).values(
            kind="industry", trade_date=DAY, sector_code="SYN-A", source="mairui",
            source_licence_id=LICENCE, fetched_at=STAMP, first_seen_at=STAMP,
            vendor_updated_at=STAMP, revision=0, content_fingerprint="synthetic-fp",
            name="合成行业", net_inflow=Decimal("0"),
        ))
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0054"):
        command.downgrade(cfg, "0053")
    with isolated_pg.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0055"
        assert conn.scalar(text("SELECT to_regclass('market.index_daily_bar_versions')")) is not None
        assert conn.scalar(text("SELECT count(*) FROM market.sector_fund_flows")) == 1
