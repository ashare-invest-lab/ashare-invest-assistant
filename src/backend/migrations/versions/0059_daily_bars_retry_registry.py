"""BE-RETRY-UNCERTAIN-1209（方案 3.2）：重试登记位，父页出箱行＋代码一行。只加表，不动旧表。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None

SCHEMA = "app"
TABLE = "daily_bars_retry_registry"
OUTBOX_ID = "app.daily_bars_outbox.id"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("parent_outbox_id", postgresql.UUID(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("retry_outbox_id", postgresql.UUID(), nullable=False),
        sa.Column("retry_class", sa.Text(), nullable=False),
        sa.Column("parent_kind", sa.Text(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("tag", sa.Text(), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "re_registrations", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.PrimaryKeyConstraint(
            "parent_outbox_id", "code", name=op.f("pk_daily_bars_retry_registry")
        ),
        sa.ForeignKeyConstraint(
            ["parent_outbox_id"], [OUTBOX_ID], ondelete="CASCADE",
            name=op.f("fk_daily_bars_retry_registry_parent_outbox_id_daily_bars_outbox"),
        ),
        sa.ForeignKeyConstraint(
            ["retry_outbox_id"], [OUTBOX_ID], ondelete="CASCADE",
            name=op.f("fk_daily_bars_retry_registry_retry_outbox_id_daily_bars_outbox"),
        ),
        sa.UniqueConstraint(
            "retry_outbox_id", name=op.f("uq_daily_bars_retry_registry_retry_outbox_id")
        ),
        sa.CheckConstraint(
            "retry_class IN ('uncertain_network_result', 'settled_empty')",
            name=op.f("ck_daily_bars_retry_registry_retry_class"),
        ),
        sa.CheckConstraint(
            "parent_kind IN ('multiday_page', 'routine_batch')",
            name=op.f("ck_daily_bars_retry_registry_parent_kind"),
        ),
        sa.CheckConstraint(
            "evidence IN ('later_close', 'none')",
            name=op.f("ck_daily_bars_retry_registry_evidence"),
        ),
        sa.CheckConstraint(
            "re_registrations >= 0",
            name=op.f("ck_daily_bars_retry_registry_re_registrations_nonnegative"),
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
