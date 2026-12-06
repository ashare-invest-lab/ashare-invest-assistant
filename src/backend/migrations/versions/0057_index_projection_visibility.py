"""Record verified visibility of committed index daily-bar projections."""

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

SCHEMA = "market"
TABLE = "raw_payloads"
CONSTRAINT = "ck_raw_payloads_index_projection_visibility"


def upgrade() -> None:
    op.add_column(
        TABLE,
        sa.Column(
            "index_projected_at", sa.DateTime(timezone=True),
            comment="指数正式投影提交后首次观察到的时刻",
        ),
        schema=SCHEMA,
    )
    op.create_check_constraint(
        op.f(CONSTRAINT), TABLE,
        "index_projected_at IS NULL OR (endpoint = '/hsindex/history/{code}/d/' "
        "AND status IS NOT DISTINCT FROM 'projected' AND index_projected_at >= fetched_at)",
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint(op.f(CONSTRAINT), TABLE, type_="check", schema=SCHEMA)
    op.drop_column(TABLE, "index_projected_at", schema=SCHEMA)
