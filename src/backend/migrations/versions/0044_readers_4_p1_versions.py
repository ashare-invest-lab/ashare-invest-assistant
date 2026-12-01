"""G-BE-READERS-4 P1: append-only owner-scoped fund-flow and financial versions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import SchemaItem

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

SCHEMA = "market"
FUND_FLOW = "fund_flow_versions"
FINANCIAL = "financial_report_versions"
OWNER_KEY = ("source", "source_licence_id")
FINANCIAL_KEY = (*OWNER_KEY, "issuer_id", "security_class", "report_type", "period_end")
MUTATION_GUARD = "market.reject_reader_version_mutation"


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


def _version_evidence(table: str, available: str) -> tuple[SchemaItem, ...]:
    return (
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_licence_id", postgresql.UUID(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(available, sa.DateTime(timezone=True), nullable=False),
        # #622 §1.2 defines these references. Ledger DDL and its FKs need a complete contract.
        sa.Column("batch_id", postgresql.UUID(), nullable=False),
        sa.Column("receipt_id", postgresql.UUID(), nullable=False),
        sa.Column("observation_key", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["source_licence_id"],
            ["app.user_data_licences.id"],
            ondelete="RESTRICT",
            name=op.f(f"fk_{table}_licence"),
        ),
        _check(table, "source", "source = 'mairui'"),
        _check(table, "revision_positive", "revision > 0"),
        _check(table, "payload_hash", "payload_hash ~ '^[0-9a-f]{64}$'"),
        _check(
            table,
            "time_order",
            "first_seen_at <= fetched_at AND fetched_at <= ingested_at "
            f"AND ingested_at <= {available}",
        ),
    )


def upgrade() -> None:
    op.create_table(
        FUND_FLOW,
        *_version_evidence(FUND_FLOW, "available_at"),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric()),
        sa.Column("main_net", sa.Numeric()),
        sa.Column("super_large_net", sa.Numeric()),
        sa.Column("large_net", sa.Numeric()),
        sa.Column("medium_net", sa.Numeric()),
        sa.Column("small_net", sa.Numeric()),
        sa.Column("main_net_pct", sa.Numeric()),
        sa.Column("is_final", sa.Boolean(), nullable=False),
        sa.Column("is_suspended", sa.Boolean(), nullable=False),
        sa.Column("is_correction", sa.Boolean(), nullable=False),
        sa.Column("finality_receipt_id", postgresql.UUID()),
        sa.PrimaryKeyConstraint(
            *OWNER_KEY, "code", "trade_date", "revision", name=op.f(f"pk_{FUND_FLOW}")
        ),
        _check(
            FUND_FLOW,
            "payload_object",
            "jsonb_typeof(payload) = 'object' AND payload <> '{}'::jsonb",
        ),
        _check(FUND_FLOW, "finality_receipt", "NOT is_final OR finality_receipt_id IS NOT NULL"),
        _check(FUND_FLOW, "correction_final", "NOT is_correction OR is_final"),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{FUND_FLOW}_read",
        FUND_FLOW,
        [
            *OWNER_KEY,
            "code",
            sa.text("trade_date DESC"),
            sa.text("available_at DESC"),
            sa.text("revision DESC"),
        ],
        schema=SCHEMA,
    )

    op.create_table(
        FINANCIAL,
        *_version_evidence(FINANCIAL, "available_from"),
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("issuer_id", sa.Text(), nullable=False),
        sa.Column("security_class", sa.Text(), nullable=False),
        sa.Column("report_type", sa.Text(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("report_period", sa.Text(), nullable=False),
        sa.Column("announce_date", sa.Date(), nullable=False),
        sa.Column("is_restated", sa.Boolean(), nullable=False),
        sa.Column("supersedes_id", postgresql.UUID()),
        sa.Column("currency", sa.Text()),
        sa.Column("amount_unit", sa.Text()),
        sa.Column("accounting_basis_id", sa.Text()),
        sa.Column("consolidation_scope_basis", sa.Text()),
        sa.Column("restatement_chain_id", sa.Text()),
        sa.PrimaryKeyConstraint(*FINANCIAL_KEY, "revision", name=op.f(f"pk_{FINANCIAL}")),
        sa.UniqueConstraint("id", name=op.f(f"uq_{FINANCIAL}_id")),
        sa.UniqueConstraint(*FINANCIAL_KEY, "id", name=op.f(f"uq_{FINANCIAL}_business_id")),
        sa.ForeignKeyConstraint(
            [*FINANCIAL_KEY, "supersedes_id"],
            [f"{SCHEMA}.{FINANCIAL}.{column}" for column in (*FINANCIAL_KEY, "id")],
            name=op.f(f"fk_{FINANCIAL}_supersedes"),
        ),
        _check(
            FINANCIAL,
            "report_type",
            "report_type IN ('balance', 'income', 'cashflow', 'pershareindex')",
        ),
        _check(FINANCIAL, "report_period", "report_period IN ('q1', 'h1', 'q3', 'fy')"),
        _check(FINANCIAL, "announce_date", "announce_date > period_end"),
        _check(FINANCIAL, "payload_object", "jsonb_typeof(payload) = 'object'"),
        _check(FINANCIAL, "restatement_supersedes", "NOT is_restated OR supersedes_id IS NOT NULL"),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{FINANCIAL}_read",
        FINANCIAL,
        [
            *OWNER_KEY,
            "code",
            "report_type",
            sa.text("period_end DESC"),
            sa.text("available_from DESC"),
            sa.text("revision DESC"),
        ],
        schema=SCHEMA,
    )

    op.execute(f"""
        CREATE FUNCTION {MUTATION_GUARD}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: % rejected', TG_TABLE_NAME, TG_OP
                USING ERRCODE = '55000';
        END;
        $$
    """)
    for table in (FUND_FLOW, FINANCIAL):
        op.execute(f"""
            CREATE TRIGGER reject_version_mutation BEFORE UPDATE OR DELETE ON {SCHEMA}.{table}
            FOR EACH ROW EXECUTE FUNCTION {MUTATION_GUARD}()
        """)


def downgrade() -> None:
    # Dropping these tables also drops their row triggers and indexes.
    op.drop_table(FINANCIAL, schema=SCHEMA)
    op.drop_table(FUND_FLOW, schema=SCHEMA)
    op.execute(f"DROP FUNCTION {MUTATION_GUARD}()")
