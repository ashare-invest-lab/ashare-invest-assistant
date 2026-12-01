"""I-B1-1 placeholder: extend trading_calendar with Mairui provenance columns.

Working number assigned by the lead at 12:42 MST: revision 0050, down_revision 0046
(0047 = #630, 0048 = #539, 0049 = shared limiter).  The lead re-checks the parent
and number at merge time after an ordinary main merge; no rebase.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0050"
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
