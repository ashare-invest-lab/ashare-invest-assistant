"""Add M5 and M6 security status observations.

The revision number is assigned against main's sole head before pushing.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b1_5_placeholder"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "security_status_daily",
        sa.Column("code", sa.Text, nullable=False),
        sa.Column("trade_date", sa.Date, nullable=False),
        sa.Column("list_date", sa.Date, comment="M5 vendor observation for reconciliation only"),
        sa.Column("suspend_days", sa.Integer),
        sa.Column("limit_up", sa.Numeric),
        sa.Column("limit_down", sa.Numeric),
        sa.Column("float_shares", sa.Numeric),
        sa.Column("total_shares", sa.Numeric),
        sa.Column("source", sa.Text, comment="Origin of the status fields only"),
        sa.Column("limit_source", sa.Text),
        sa.Column("limit_first_seen_at", sa.DateTime(timezone=True)),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_payload_id", postgresql.UUID),
        sa.PrimaryKeyConstraint("code", "trade_date"),
        sa.ForeignKeyConstraint(["code"], ["market.securities.code"]),
        sa.ForeignKeyConstraint(
            ["raw_payload_id"], ["market.raw_payloads.id"], ondelete="SET NULL"
        ),
        sa.CheckConstraint("source IN ('mairui_instrument')", name="source"),
        sa.CheckConstraint(
            "limit_source IN ('vendor_instrument', 'vendor_stopprice', 'derived_pc')",
            name="limit_source",
        ),
        sa.CheckConstraint(
            "source IS NOT NULL OR (list_date IS NULL AND suspend_days IS NULL "
            "AND float_shares IS NULL AND total_shares IS NULL)",
            name="status_fields_require_source",
        ),
        sa.CheckConstraint(
            "limit_source IS NOT NULL OR (limit_up IS NULL AND limit_down IS NULL)",
            name="limit_fields_require_source",
        ),
        sa.CheckConstraint(
            "(limit_source IS NULL) = (limit_first_seen_at IS NULL)",
            name="limit_source_seen_together",
        ),
        schema="market",
        comment="M5 observed status and M5/M6 vendor limit evidence",
    )


def downgrade() -> None:
    status_table = sa.table("security_status_daily", schema="market")
    has_rows = op.get_bind().scalar(sa.select(sa.select(1).select_from(status_table).exists()))
    if has_rows:
        raise RuntimeError("Refusing to drop nonempty security status observations")
    op.drop_table("security_status_daily", schema="market")
