"""Allow mairui_index in the shared day-bar projection and retain PIT revisions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None

SCHEMA = "market"
DAILY = "daily_bars"
VERSIONS = "index_daily_bar_versions"
SELECT_OLD = "source IS NULL OR source IN ('fake', 'mairui', 'tdx_local')"
SELECT_NEW = "source IS NULL OR source IN ('fake', 'mairui', 'tdx_local', 'mairui_index')"


def upgrade() -> None:
    op.drop_constraint("ck_daily_bars_source_allowed", DAILY, schema=SCHEMA)
    op.create_check_constraint("source_allowed", DAILY, SELECT_NEW, schema=SCHEMA)
    op.add_column("raw_payloads", sa.Column("request_id", UUID()), schema=SCHEMA)
    op.add_column("raw_payloads", sa.Column("batch_id", UUID()), schema=SCHEMA)
    op.create_table(
        VERSIONS,
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("licence_id", UUID(), nullable=False),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("bar_hash", sa.Text(), nullable=False),
        sa.Column("raw_payload_id", UUID(), nullable=False),
        sa.PrimaryKeyConstraint("code", "licence_id", "trade_date", "seen_at"),
        sa.ForeignKeyConstraint(["raw_payload_id"], ["market.raw_payloads.id"]),
        sa.CheckConstraint(
            "seen_at >= ((trade_date + time '15:30') AT TIME ZONE 'Asia/Shanghai')",
            name="final_at",
        ),
        schema=SCHEMA,
    )
    op.execute("""
        CREATE TRIGGER index_daily_bar_versions_no_mutation
        BEFORE UPDATE OR DELETE ON market.index_daily_bar_versions
        FOR EACH ROW EXECUTE FUNCTION app.reject_mutation()
    """)
    op.execute("""
        CREATE TRIGGER index_daily_bar_versions_no_truncate
        BEFORE TRUNCATE ON market.index_daily_bar_versions
        FOR EACH STATEMENT EXECUTE FUNCTION app.reject_truncate()
    """)


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text(
        "LOCK TABLE market.index_daily_bar_versions, market.daily_bars IN ACCESS EXCLUSIVE MODE"
    ))
    safe = bind.scalar(sa.text("""
        SELECT current_setting('transaction_isolation') = 'read committed'
            AND NOT row_security_active('market.index_daily_bar_versions')
            AND NOT row_security_active('market.daily_bars')
            AND NOT EXISTS (SELECT 1 FROM market.index_daily_bar_versions)
            AND NOT EXISTS (SELECT 1 FROM market.daily_bars WHERE source = 'mairui_index')
    """))
    if not safe:
        raise RuntimeError("refusing downgrade with retained mairui_index history or unsafe visibility")
    op.drop_table(VERSIONS, schema=SCHEMA)
    op.drop_column("raw_payloads", "batch_id", schema=SCHEMA)
    op.drop_column("raw_payloads", "request_id", schema=SCHEMA)
    op.drop_constraint("ck_daily_bars_source_allowed", DAILY, schema=SCHEMA)
    op.create_check_constraint("source_allowed", DAILY, SELECT_OLD, schema=SCHEMA)
