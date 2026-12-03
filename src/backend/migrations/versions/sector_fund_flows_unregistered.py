"""Store per-licence sector fund-flow versions (I-B2-5 / M12).

Local placeholder revision id: the duty lead assigns the working number in merge order after 0053.
"""

import sqlalchemy as sa
from alembic import op

revision = "sector_fund_flows_unregistered"
down_revision = "0053"
branch_labels = None
depends_on = None

SCHEMA = "market"
TABLE = "sector_fund_flows"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("kind", sa.Text(), nullable=False, comment="industry=证监会行业；concept=概念板块"),
        sa.Column("trade_date", sa.Date(), nullable=False),
        sa.Column("sector_code", sa.Text(), nullable=False, comment="来源板块代码 dm"),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_licence_id", sa.Uuid(), nullable=False, comment="取数所用数据证书"),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, comment="本版本实际到达时刻"),
        sa.Column(
            "first_seen_at", sa.DateTime(timezone=True), nullable=False,
            comment="该证书下该板块该交易日首个版本的实际到达时刻",
        ),
        sa.Column("vendor_updated_at", sa.DateTime(timezone=True), nullable=False, comment="来源字段 t：服务端更新时间"),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("content_fingerprint", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False, comment="来源字段 mc"),
        sa.Column("change_pct", sa.Numeric(), comment="zdf 涨跌幅（%），原值不换算"),
        sa.Column("inflow", sa.Numeric(), comment="lrzj 流入资金（元），原值不换算"),
        sa.Column("outflow", sa.Numeric(), comment="lczj 流出资金（元），原值不换算"),
        sa.Column("net_inflow", sa.Numeric(), comment="jlr 净流入（元），原值不换算"),
        sa.Column("net_inflow_pct", sa.Numeric(), comment="jlrl 净流入率（%），原值不换算"),
        sa.Column("leader_code", sa.Text(), comment="lzgdm 领涨股代码"),
        sa.Column("leader_name", sa.Text(), comment="lzgmc 领涨股名称"),
        sa.ForeignKeyConstraint(
            ["source_licence_id"], ["app.user_data_licences.id"], ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "kind", "trade_date", "sector_code", "source", "source_licence_id", "revision"
        ),
        sa.UniqueConstraint(
            "kind", "trade_date", "sector_code", "source", "source_licence_id",
            "content_fingerprint", name=op.f("uq_sector_fund_flow_fingerprint"),
        ),
        sa.CheckConstraint("kind IN ('industry', 'concept')", name=op.f("kind")),
        sa.CheckConstraint("source IN ('mairui')", name=op.f("source")),
        sa.CheckConstraint("revision >= 0", name=op.f("revision_nonnegative")),
        sa.CheckConstraint("first_seen_at <= fetched_at", name=op.f("first_seen_not_after_receipt")),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
