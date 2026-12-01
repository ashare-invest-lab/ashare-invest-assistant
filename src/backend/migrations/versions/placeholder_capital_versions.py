"""D-M8-1 placeholder: owner-scoped capital versions and observations.

Revision/file name are PLACEHOLDERS.  The formal number is assigned after #630
merges and the single main head is known; down_revision is the #630 head 0047 on
this working branch.

Kept deliberately close to 0047: two new tables, two observation tables?  No:
one version table and one observation table, same ledger, four triggers, the
shared dataset CHECK extended by DROP/ADD, and the purge-owner chain extended.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "placeholder_capital_versions"
down_revision = "0047"
branch_labels = None
depends_on = None

SCHEMA = "market"
BATCH = "reader_ingest_batches"
RECEIPT = "reader_ingest_receipts"
VERSIONS = "security_capital_versions"
OBSERVATIONS = "security_capital_version_observations"
OWNER = ("source", "source_licence_id")
VERSION_KEY = (*OWNER, "code", "bdrq")


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


def _licence_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["source_licence_id"],
        ["app.user_data_licences.id"],
        ondelete="RESTRICT",
        name=op.f(f"fk_{table}_licence"),
    )


def _shared_key_fk(
    table: str, name: str, target: str, key: tuple[str, ...]
) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        key,
        [f"{SCHEMA}.{target}.{column}" for column in key],
        name=op.f(f"fk_{table}_{name}"),
        deferrable=True,
        initially="DEFERRED",
    )


def _owner_columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_licence_id", postgresql.UUID(), nullable=False),
    )


def _version_evidence(table: str) -> tuple[sa.Column, ...]:
    return (
        *_owner_columns(),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_published_at", sa.DateTime(timezone=True)),
        sa.Column("batch_id", postgresql.UUID(), nullable=False),
        sa.Column("receipt_id", postgresql.UUID(), nullable=False),
        sa.Column("observation_key", sa.Text(), nullable=False),
        _licence_fk(table),
        _shared_key_fk(table, "receipt", RECEIPT, (*OWNER, "batch_id", "receipt_id")),
        _check(table, "source", "source = 'mairui'"),
        _check(table, "revision_positive", "revision > 0"),
        _check(table, "payload_hash", "payload_hash ~ '^[0-9a-f]{64}$'"),
        _check(
            table,
            "time_order",
            "first_seen_at <= fetched_at AND fetched_at <= ingested_at "
            "AND ingested_at <= available_from",
        ),
        _check(
            table,
            "source_published_at",
            "source_published_at IS NULL OR available_from >= source_published_at",
        ),
    )


def _create_versions() -> None:
    op.create_table(
        VERSIONS,
        *_version_evidence(VERSIONS),
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("bdrq", sa.Date(), nullable=False),
        sa.Column("plrq", sa.Date(), nullable=False),
        sa.Column("zgb", sa.Numeric(), nullable=True),
        sa.Column("unit_evidence", sa.Text(), nullable=True),
        sa.Column("is_restated", sa.Boolean(), nullable=False),
        sa.Column("is_first_backfill", sa.Boolean(), nullable=False),
        sa.Column("supersedes_id", postgresql.UUID()),
        sa.Column("pit_visible_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("pit_basis", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint(*VERSION_KEY, "revision", name=op.f(f"pk_{VERSIONS}")),
        sa.UniqueConstraint("id", name=op.f(f"uq_{VERSIONS}_id")),
        sa.UniqueConstraint(*VERSION_KEY, "id", name=op.f(f"uq_{VERSIONS}_business_id")),
        sa.ForeignKeyConstraint(
            [*VERSION_KEY, "supersedes_id"],
            [f"{SCHEMA}.{VERSIONS}.{column}" for column in (*VERSION_KEY, "id")],
            name=op.f(f"fk_{VERSIONS}_supersedes"),
            deferrable=True,
            initially="DEFERRED",
        ),
        _check(VERSIONS, "code_nonempty", "code <> ''"),
        _check(
            VERSIONS,
            "payload_nonempty",
            "jsonb_typeof(payload) = 'object' AND payload <> '{}'::jsonb",
        ),
        _check(
            VERSIONS,
            "restatement_supersedes",
            "is_restated = (supersedes_id IS NOT NULL)",
        ),
        _check(VERSIONS, "supersedes_not_self", "supersedes_id IS NULL OR supersedes_id <> id"),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{VERSIONS}_read",
        VERSIONS,
        [
            *OWNER,
            "code",
            sa.text("bdrq DESC"),
            sa.text("pit_visible_from DESC"),
            sa.text("first_seen_at DESC"),
            sa.text("revision DESC"),
        ],
        schema=SCHEMA,
    )


def _create_observations() -> None:
    op.create_table(
        OBSERVATIONS,
        *_owner_columns(),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("bdrq", sa.Date(), nullable=False),
        sa.Column("observation_key", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("batch_id", postgresql.UUID(), nullable=False),
        sa.Column("receipt_id", postgresql.UUID(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(*VERSION_KEY, "observation_key", name=op.f(f"pk_{OBSERVATIONS}")),
        _shared_key_fk(OBSERVATIONS, "version", VERSIONS, (*VERSION_KEY, "revision")),
        _shared_key_fk(OBSERVATIONS, "receipt", RECEIPT, (*OWNER, "batch_id", "receipt_id")),
        schema=SCHEMA,
    )


def _purge_owner_sql(tables: tuple[str, ...]) -> str:
    names = ", ".join(f"'{SCHEMA}.{table}'" for table in tables)
    return f"""
        CREATE OR REPLACE FUNCTION app.purge_row_owner(tbl text, o jsonb) RETURNS uuid
        LANGUAGE plpgsql STABLE AS $$
        DECLARE base text := regexp_replace(tbl, '_(p[0-9]{{6}}|default)$', '');
        BEGIN
            IF base IN ({names}) THEN
                RETURN (SELECT user_id FROM app.user_data_licences
                        WHERE id = (o->>'source_licence_id')::uuid);
            END IF;
            RETURN app.purge_row_owner_pre0044(tbl, o);
        END $$;
    """  # noqa: S608 - names are migration constants


def upgrade() -> None:
    op.drop_constraint(
        op.f("ck_reader_ingest_batches_dataset"), BATCH, schema=SCHEMA, type_="check"
    )
    op.create_check_constraint(
        op.f("ck_reader_ingest_batches_dataset"),
        BATCH,
        "dataset IN ('fund_flow', 'financial_report', 'capital')",
        schema=SCHEMA,
    )
    _create_versions()
    _create_observations()
    op.execute(
        _purge_owner_sql(
            (
                "fund_flow_versions",
                "fund_flow_version_observations",
                "financial_report_versions",
                "financial_report_version_observations",
                BATCH,
                RECEIPT,
                VERSIONS,
                OBSERVATIONS,
            )
        )
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aia_maint') THEN
                GRANT EXECUTE ON FUNCTION app.purge_row_owner(text,jsonb) TO aia_maint;
                GRANT EXECUTE ON FUNCTION app.purge_row_owner_pre0044(text,jsonb) TO aia_maint;
            END IF;
        END $$;
        """
    )
    for table in (VERSIONS, OBSERVATIONS):
        op.execute(
            f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {SCHEMA}.{table} "
            "FOR EACH ROW EXECUTE FUNCTION app.reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER trg_no_truncate BEFORE TRUNCATE ON {SCHEMA}.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION app.reject_truncate()"
        )


def downgrade() -> None:
    op.execute(
        f"LOCK TABLE {SCHEMA}.{VERSIONS}, {SCHEMA}.{OBSERVATIONS}, "
        f"{SCHEMA}.{BATCH}, {SCHEMA}.{RECEIPT} IN ACCESS EXCLUSIVE MODE"
    )
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM {SCHEMA}.{VERSIONS})
               OR EXISTS (SELECT 1 FROM {SCHEMA}.{OBSERVATIONS})
               OR EXISTS (SELECT 1 FROM {SCHEMA}.{BATCH} WHERE dataset = 'capital')
               OR EXISTS (SELECT 1 FROM {SCHEMA}.{RECEIPT} WHERE dataset = 'capital') THEN
                RAISE EXCEPTION 'capital reader tables or ledger rows are nonempty; downgrade refused'
                    USING ERRCODE = '55000';
            END IF;
        END $$;
        """
    )
    op.drop_table(OBSERVATIONS, schema=SCHEMA)
    op.drop_table(VERSIONS, schema=SCHEMA)
    op.drop_constraint(
        op.f("ck_reader_ingest_batches_dataset"), BATCH, schema=SCHEMA, type_="check"
    )
    op.create_check_constraint(
        op.f("ck_reader_ingest_batches_dataset"),
        BATCH,
        "dataset IN ('fund_flow', 'financial_report')",
        schema=SCHEMA,
    )
    op.execute(
        _purge_owner_sql(
            (
                "fund_flow_versions",
                "fund_flow_version_observations",
                "financial_report_versions",
                "financial_report_version_observations",
                BATCH,
                RECEIPT,
            )
        )
    )
