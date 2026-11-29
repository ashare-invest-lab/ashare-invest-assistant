"""G-BE-holdings-retire: retain rows that leave the replay result."""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "holdings", sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True), schema="app"
    )


def downgrade() -> None:
    op.drop_column("holdings", "retired_at", schema="app")
