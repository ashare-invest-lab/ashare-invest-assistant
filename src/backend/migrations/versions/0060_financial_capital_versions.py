"""Append-only owner-scoped capital disclosures (DAILY-MISS-3B-B1-1211)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import SchemaItem

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None

SCHEMA = "market"
TABLE = "financial_capital_versions"
RECEIPT = "reader_ingest_receipts"
PREVIOUS_OWNER_FUNCTION = "purge_row_owner_pre0060"
OWNER_KEY = ("source", "source_licence_id")
RECEIPT_KEY = (*OWNER_KEY, "batch_id", "receipt_id")
BUSINESS_KEY = (*OWNER_KEY, "issuer_id", "security_class", "change_date")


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


def _owner_columns() -> tuple[SchemaItem, ...]:
    return (
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_licence_id", postgresql.UUID(), nullable=False),
    )


def _version_evidence(table: str, available: str) -> tuple[SchemaItem, ...]:
    return (
        *_owner_columns(),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(available, sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_published_at", sa.DateTime(timezone=True)),
        sa.Column("batch_id", postgresql.UUID(), nullable=False),
        sa.Column("receipt_id", postgresql.UUID(), nullable=False),
        sa.Column("observation_key", sa.Text(), nullable=False),
        _licence_fk(table),
        _shared_key_fk(table, "receipt", RECEIPT, RECEIPT_KEY),
        _check(table, "source", "source = 'mairui'"),
        _check(table, "revision_positive", "revision > 0"),
        _check(table, "payload_hash", "payload_hash ~ '^[0-9a-f]{64}$'"),
        _check(
            table,
            "time_order",
            "first_seen_at <= fetched_at AND fetched_at <= ingested_at "
            f"AND ingested_at <= {available}",
        ),
        _check(
            table,
            "source_published_at",
            f"source_published_at IS NULL OR {available} >= source_published_at",
        ),
    )


def upgrade() -> None:
    op.create_table(
        TABLE,
        *_version_evidence(TABLE, "available_from"),
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("issuer_id", sa.Text(), nullable=False),
        sa.Column("security_class", sa.Text(), nullable=False),
        sa.Column("change_date", sa.Date(), nullable=False),
        sa.Column("announce_date", sa.Date(), nullable=False),
        sa.Column("is_restated", sa.Boolean(), nullable=False),
        sa.Column("supersedes_id", postgresql.UUID()),
        sa.Column("is_initial_backfill", sa.Boolean(), nullable=False),
        sa.Column("share_unit", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint(*BUSINESS_KEY, "revision", name=op.f(f"pk_{TABLE}")),
        sa.UniqueConstraint("id", name=op.f(f"uq_{TABLE}_id")),
        sa.UniqueConstraint(*BUSINESS_KEY, "id", name=op.f(f"uq_{TABLE}_business_id")),
        sa.ForeignKeyConstraint(
            [*BUSINESS_KEY, "supersedes_id"],
            [f"{SCHEMA}.{TABLE}.{column}" for column in (*BUSINESS_KEY, "id")],
            ondelete="RESTRICT",
            name=op.f(f"fk_{TABLE}_supersedes"),
        ),
        _check(TABLE, "code", r"code ~ '^[0-9]{6}\.(SH|SZ)$'"),
        _check(TABLE, "share_unit", "share_unit = 'share'"),
        _check(TABLE, "payload_object", "jsonb_typeof(payload) = 'object'"),
        _check(TABLE, "issuer_id_nonempty", "issuer_id <> ''"),
        _check(TABLE, "security_class_nonempty", "security_class <> ''"),
        _check(TABLE, "restatement_supersedes", "NOT is_restated OR supersedes_id IS NOT NULL"),
        _check(
            TABLE,
            "supersedes_chain",
            "(revision = 1 AND supersedes_id IS NULL) OR "
            "(revision > 1 AND supersedes_id IS NOT NULL AND supersedes_id <> id)",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{TABLE}_read",
        TABLE,
        [*OWNER_KEY, "code", sa.text("change_date DESC"), sa.text("revision DESC")],
        schema=SCHEMA,
    )
    op.create_index(f"ix_{TABLE}_receipt", TABLE, RECEIPT_KEY, schema=SCHEMA)
    op.execute(f"ALTER FUNCTION app.purge_row_owner(text,jsonb) RENAME TO {PREVIOUS_OWNER_FUNCTION}")
    op.execute(f"""
        CREATE FUNCTION app.purge_row_owner(tbl text, o jsonb) RETURNS uuid
        LANGUAGE plpgsql STABLE AS $$
        BEGIN
            IF tbl = '{SCHEMA}.{TABLE}' THEN
                RETURN (SELECT user_id FROM app.user_data_licences
                        WHERE id = (o->>'source_licence_id')::uuid);
            END IF;
            RETURN app.{PREVIOUS_OWNER_FUNCTION}(tbl, o);
        END $$;
    """)
    op.execute(f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aia_maint') THEN
                GRANT EXECUTE ON FUNCTION app.purge_row_owner(text,jsonb),
                    app.{PREVIOUS_OWNER_FUNCTION}(text,jsonb) TO aia_maint;
            END IF;
        END $$;
    """)
    op.execute(f"""
        CREATE TRIGGER trg_{TABLE}_immutable BEFORE UPDATE OR DELETE ON {SCHEMA}.{TABLE}
        FOR EACH ROW EXECUTE FUNCTION app.reject_mutation()
    """)
    op.execute(f"""
        CREATE TRIGGER trg_no_truncate BEFORE TRUNCATE ON {SCHEMA}.{TABLE}
        FOR EACH STATEMENT EXECUTE FUNCTION app.reject_truncate()
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE market.financial_capital_versions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR row_security_active('market.financial_capital_versions')
               OR EXISTS (SELECT 1 FROM market.financial_capital_versions) THEN
                RAISE EXCEPTION 'market.financial_capital_versions not provably empty'
                    USING ERRCODE = '55000';
            END IF;
        END $$;
    """)
    op.drop_table(TABLE, schema=SCHEMA)
    op.execute("DROP FUNCTION app.purge_row_owner(text,jsonb)")
    op.execute(
        f"ALTER FUNCTION app.{PREVIOUS_OWNER_FUNCTION}(text,jsonb) RENAME TO purge_row_owner"
    )
