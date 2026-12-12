"""T-A14 read-only mainline guard. Never stamps, repairs or downgrades a database."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationStep
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.db.engine import engine_for

BACKEND = Path(__file__).resolve().parents[2]


class MigrationLineageError(RuntimeError):
    """Safe schema-identity error; no connection URLs or credentials."""


def script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))


def require_single_head(script: ScriptDirectory) -> str:
    heads = script.get_heads()
    if len(heads) != 1:
        raise MigrationLineageError(
            "MIGRATION_HEADS_NOT_UNIQUE: expected exactly one mainline head"
        )
    return str(heads[0])


def require_database_mainline(
    conn: Connection, script: ScriptDirectory, *, allow_empty: bool = False
) -> None:
    require_single_head(script)
    exists = conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar_one()
    versions = (
        conn.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
        if exists
        else []
    )
    if not versions:
        if allow_empty:
            return
        raise MigrationLineageError("DATABASE_SCHEMA_UNINITIALIZED: migrate before startup")
    mainline = {revision.revision for revision in script.walk_revisions()}
    if len(versions) != 1 or any(version not in mainline for version in versions):
        safe = [
            str(v) if str(v).isascii() and str(v).isalnum() and len(str(v)) <= 40 else "<invalid>"
            for v in versions
        ]
        raise MigrationLineageError(
            "DATABASE_REVISION_NOT_MAINLINE: "
            + ",".join(safe)
            + "; stop; no automatic stamp/downgrade"
        )


def _require_empty_auctions(conn: Connection | None) -> None:
    if conn is None:
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0053: offline SQL cannot check auctions")
    if not conn.in_transaction():
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0053: migration transaction required")
    try:
        # Take DROP's lock now. A fresh statement snapshot must include any writer
        # that committed while we waited, and no policy may hide retained rows.
        conn.execute(text("LOCK TABLE market.minute_opening_auctions IN ACCESS EXCLUSIVE MODE"))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.minute_opening_auctions') "
            "AND NOT EXISTS (SELECT 1 FROM market.minute_opening_auctions)"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0053: auction check failed") from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0053: auction table is not provably empty; keep 0053"
        )


def _require_empty_sector_flows(conn: Connection | None) -> None:
    if conn is None:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0054: offline SQL cannot check sector fund flows"
        )
    if not conn.in_transaction():
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0054: migration transaction required")
    try:
        # Take DROP's lock now. A fresh statement snapshot must include any writer
        # that committed while we waited, and no policy may hide retained rows.
        conn.execute(text("LOCK TABLE market.sector_fund_flows IN ACCESS EXCLUSIVE MODE"))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.sector_fund_flows') "
            "AND NOT EXISTS (SELECT 1 FROM market.sector_fund_flows)"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0054: sector fund flows check failed"
        ) from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0054: sector fund flows table is not provably empty; keep 0054"
        )


def _require_empty_index_bars(conn: Connection | None) -> None:
    if conn is None:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0055: offline SQL cannot check index history or raw payloads"
        )
    if not conn.in_transaction():
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0055: migration transaction required")
    try:
        # Lock raw_payloads first (matching writers) together with the index tables before any DDL,
        # so a fresh read-committed snapshot after the lock sees every committed writer and holds
        # all three tables through the downgrade transaction.
        conn.execute(text(
            "LOCK TABLE market.raw_payloads, market.index_daily_bar_versions, "
            "market.daily_bars IN ACCESS EXCLUSIVE MODE"
        ))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.raw_payloads') "
            "AND NOT row_security_active('market.index_daily_bar_versions') "
            "AND NOT row_security_active('market.daily_bars') "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM market.raw_payloads "
            "  WHERE request_id IS NOT NULL OR batch_id IS NOT NULL"
            ") "
            "AND NOT EXISTS (SELECT 1 FROM market.index_daily_bar_versions) "
            "AND NOT EXISTS (SELECT 1 FROM market.daily_bars WHERE source = 'mairui_index')"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0055: index raw-payload check failed"
        ) from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0055: retained mairui_index history or raw payload links exist; "
            "keep 0055"
        )


def _require_empty_financial_versions(conn: Connection | None) -> None:
    if conn is None:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0056: offline SQL cannot check financial report versions"
        )
    if not conn.in_transaction():
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0056: migration transaction required")
    try:
        # Take DROP's lock now, in the ledger's write order (batch, receipt, version). A fresh
        # statement snapshot must include any writer that committed while we waited, no policy
        # may hide retained rows, and all three tables stay locked through the downgrade.
        conn.execute(text(
            "LOCK TABLE market.reader_ingest_batches, market.reader_ingest_receipts, "
            "market.financial_report_versions IN ACCESS EXCLUSIVE MODE"
        ))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.reader_ingest_batches') "
            "AND NOT row_security_active('market.reader_ingest_receipts') "
            "AND NOT row_security_active('market.financial_report_versions') "
            "AND NOT EXISTS (SELECT 1 FROM market.reader_ingest_batches) "
            "AND NOT EXISTS (SELECT 1 FROM market.reader_ingest_receipts) "
            "AND NOT EXISTS (SELECT 1 FROM market.financial_report_versions)"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0056: financial report versions check failed"
        ) from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0056: retained financial report versions or receipts exist; "
            "keep 0056"
        )


def _require_empty_index_projection_visibility(conn: Connection | None) -> None:
    if conn is None or not conn.in_transaction():
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0057: online migration transaction required"
        )
    try:
        conn.execute(text("LOCK TABLE market.raw_payloads IN ACCESS EXCLUSIVE MODE"))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.raw_payloads') "
            "AND NOT EXISTS (SELECT 1 FROM market.raw_payloads "
            "WHERE index_projected_at IS NOT NULL)"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0057: index projection visibility check failed"
        ) from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0057: retained index projection visibility exists; keep 0057"
        )


def _require_empty_financial_capital(conn: Connection | None) -> None:
    if conn is None or not conn.in_transaction():
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0060: online migration transaction required"
        )
    try:
        conn.execute(text("LOCK TABLE market.financial_capital_versions IN ACCESS EXCLUSIVE MODE"))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.financial_capital_versions') "
            "AND NOT EXISTS (SELECT 1 FROM market.financial_capital_versions)"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0060: capital check failed") from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0060: capital versions are not provably empty; keep 0060"
        )


def _require_empty_daily_final(conn: Connection | None) -> None:
    if conn is None or not conn.in_transaction():
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0061: online migration transaction required"
        )
    try:
        conn.execute(text("LOCK TABLE market.daily_bar_final_evidence IN ACCESS EXCLUSIVE MODE"))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.daily_bar_final_evidence') "
            "AND NOT EXISTS (SELECT 1 FROM market.daily_bar_final_evidence)"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0061: final evidence check failed") from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0061: final evidence table is not provably empty; keep 0061"
        )


def _require_empty_sw_l1(conn: Connection | None) -> None:
    if conn is None or not conn.in_transaction():
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0062: online migration transaction required"
        )
    try:
        conn.execute(text("LOCK TABLE market.sw_l1_membership_snapshots IN ACCESS EXCLUSIVE MODE"))
        safe = conn.execute(text(
            "SELECT current_setting('transaction_isolation') = 'read committed' "
            "AND NOT row_security_active('market.sw_l1_membership_snapshots') "
            "AND NOT EXISTS (SELECT 1 FROM market.sw_l1_membership_snapshots)"
        )).scalar_one()
    except SQLAlchemyError:
        raise MigrationLineageError("UNSAFE_DOWNGRADE_0062: SW industry check failed") from None
    if safe is not True:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0062: SW industry table is not provably empty; keep 0062"
        )


def require_safe_downgrade(conn: Connection | None, steps: Iterable[MigrationStep]) -> None:
    """Guard the entire resolved plan before any DDL, even for a one-shot iterable."""
    removed = {
        revision
        for step in steps if step.is_downgrade
        for revision in step.from_revisions_no_deps
    }
    if "0062" in removed:
        _require_empty_sw_l1(conn)
    if "0061" in removed:
        _require_empty_daily_final(conn)
    if "0057" in removed:
        _require_empty_index_projection_visibility(conn)
    if "0056" in removed:
        _require_empty_financial_versions(conn)
    if "0060" in removed:
        _require_empty_financial_capital(conn)
    if "0055" in removed:
        _require_empty_index_bars(conn)
    if "0054" in removed:
        _require_empty_sector_flows(conn)
    if "0053" in removed:
        _require_empty_auctions(conn)
    if "0028" not in removed:
        return
    if conn is None:
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0028: offline SQL cannot check cleared overrides; "
            "use the guarded online migration path"
        )
    # Keep settings writers out until the migration transaction completes.
    conn.execute(text("LOCK TABLE app.risk_control_settings IN SHARE MODE"))
    if conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM app.risk_control_settings WHERE NOT override_active)")
    ).scalar_one():
        raise MigrationLineageError(
            "UNSAFE_DOWNGRADE_0028: cleared overrides exist; keep 0028; "
            "a separately reviewed state-preserving rollback is required"
        )


def check_startup(settings: Settings) -> None:
    script = script_directory()
    require_single_head(script)
    if settings.database_url is None:
        return
    engine = engine_for(settings.database_url.get_secret_value())
    try:
        with engine.connect() as conn:
            require_database_mainline(conn, script)
            from app.engine_policies import check, load

            check(conn, load(settings.config_dir))
    except SQLAlchemyError as exc:
        raise MigrationLineageError(
            "DATABASE_REVISION_CHECK_FAILED: " + type(exc).__name__
        ) from None
    finally:
        engine.dispose()


def main() -> None:
    print(require_single_head(script_directory()) + " (single mainline head)")


if __name__ == "__main__":
    main()
