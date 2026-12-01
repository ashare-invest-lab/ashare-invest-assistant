"""I-B1-1 placeholder: extend trading_calendar with Mairui provenance columns.

Revision/file name are PLACEHOLDERS.  The formal number and parent are assigned by
the lead before push; do not treat this as the final migration graph position.

Down revision is 0046 (current main head at the ticket baseline e36bf7b5).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "placeholder_b1_1_calendar"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "trading_calendar",
        sa.Column("source", sa.Text(), nullable=True),
        schema="market",
    )
    op.add_column(
        "trading_calendar",
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        schema="market",
    )
    op.add_column(
        "trading_calendar",
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
        schema="market",
    )


def downgrade() -> None:
    op.drop_column("trading_calendar", "fetched_at", schema="market")
    op.drop_column("trading_calendar", "first_seen_at", schema="market")
    op.drop_column("trading_calendar", "source", schema="market")
