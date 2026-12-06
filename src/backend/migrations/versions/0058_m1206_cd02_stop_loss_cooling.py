"""将自动冷静期关联到触发它的 RiskEvent 剧集。"""

import sqlalchemy as sa
from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

SCHEMA = "app"
TABLE = "user_restrictions"
INDEX = "uq_user_restrictions_user_risk_event"
COLUMN = "source_risk_event_id"


def upgrade() -> None:
    op.add_column(
        TABLE,
        sa.Column(COLUMN, sa.Uuid(), nullable=True, comment="来源 RiskEvent 剧集的公开 ID"),
        schema=SCHEMA,
    )
    op.create_index(
        INDEX,
        TABLE,
        ["user_id", COLUMN],
        schema=SCHEMA,
        unique=True,
        postgresql_where=sa.text("source_risk_event_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE, schema=SCHEMA)
    op.drop_column(TABLE, COLUMN, schema=SCHEMA)
