"""Index owned quote batches used by the market overview."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0050"
branch_labels = None
depends_on = None

FETCH_INDEX = "ix_quotes_snapshot_licence_fetch"
INDEX = "ix_quotes_snapshot_licence_batch_ts"


def upgrade() -> None:
    op.create_index(
        INDEX,
        "quotes_snapshot",
        ["source_licence_id", "batch_id", "ts"],
        schema="market",
        postgresql_include=["fetched_at", "code", "source"],
        postgresql_where=sa.text("batch_id IS NOT NULL"),
    )

    op.create_index(
        FETCH_INDEX,
        "quotes_snapshot",
        ["source_licence_id", sa.text("fetched_at DESC")],
        schema="market",
        postgresql_include=["code", "source", "batch_id", "ts"],
        postgresql_where=sa.text("batch_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(FETCH_INDEX, table_name="quotes_snapshot", schema="market")
    op.drop_index(INDEX, table_name="quotes_snapshot", schema="market")
