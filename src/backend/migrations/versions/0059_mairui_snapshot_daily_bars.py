"""Allow auditable close-snapshot fallback rows in market.daily_bars."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None

TABLE = "daily_bars"
SCHEMA = "market"
CHECK = "ck_daily_bars_source_allowed"
OLD = "source IS NULL OR source IN ('fake', 'mairui', 'tdx_local', 'mairui_index')"
NEW = OLD[:-1] + ", 'mairui_snapshot')"


def upgrade() -> None:
    op.drop_constraint(CHECK, TABLE, schema=SCHEMA)
    op.create_check_constraint("source_allowed", TABLE, NEW, schema=SCHEMA)


def downgrade() -> None:
    rows = op.get_bind().execute(
        sa.text("SELECT count(*) FROM market.daily_bars WHERE source = 'mairui_snapshot'")
    ).scalar_one()
    if rows:
        raise RuntimeError("refusing downgrade with retained mairui_snapshot daily bars")
    op.drop_constraint(CHECK, TABLE, schema=SCHEMA)
    op.create_check_constraint("source_allowed", TABLE, OLD, schema=SCHEMA)
