"""Store opening-auction evidence independently of continuous-minute consumers."""

import sqlalchemy as sa
from alembic import op

revision = "min_opening_auction_local"
down_revision = "0052"
branch_labels = None
depends_on = None

SCHEMA = "market"
TABLE = "minute_opening_auctions"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_licence_id", sa.Uuid(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("content_fingerprint", sa.Text(), nullable=False),
        sa.Column("is_final", sa.Boolean(), nullable=False),
        sa.Column("open", sa.Numeric(20, 4), nullable=False),
        sa.Column("high", sa.Numeric(20, 4), nullable=False),
        sa.Column("low", sa.Numeric(20, 4), nullable=False),
        sa.Column("close", sa.Numeric(20, 4), nullable=False),
        sa.Column("volume", sa.Numeric(20, 4)),
        sa.Column("amount", sa.Numeric(20, 4)),
        sa.ForeignKeyConstraint(
            ["source_licence_id"], ["app.user_data_licences.id"], ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("code", "ts", "source", "source_licence_id", "revision"),
        sa.UniqueConstraint(
            "code", "ts", "source", "source_licence_id", "content_fingerprint",
            name=op.f("uq_minute_opening_auction_fingerprint"),
        ),
        sa.CheckConstraint("source = 'mairui'", name="source"),
        sa.CheckConstraint("revision >= 0", name="revision_nonnegative"),
        sa.CheckConstraint("NOT is_final", name="finality_unverified"),
        sa.CheckConstraint(
            "CAST(ts AT TIME ZONE 'Asia/Shanghai' AS time) = TIME '09:30:00'",
            name="opening_timestamp",
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
