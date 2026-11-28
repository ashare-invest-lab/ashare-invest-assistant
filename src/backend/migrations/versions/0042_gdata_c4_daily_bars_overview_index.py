"""G-DATA-C4：为行情概览两步查询增加日线索引。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str = "0041"
branch_labels = None
depends_on = None

INDEX = "ix_daily_bars_overview_final"


def upgrade() -> None:
    # 第一步：证书归属、来源和复权类型等值后，按交易日和抓取时间倒序探测，
    # 可按 LIMIT 1 停止；末列 code 供 IN 过滤，避免打断跨代码的倒序。
    # 第二步：相同等值前缀加选定交易日，可按抓取时间范围扫描，结果再按 code 排序。
    # 来源和复权类型由查询绑定参数传入，放在索引键中可供通用计划使用。
    op.create_index(
        INDEX,
        "daily_bars",
        [
            "source_licence_id",
            "source",
            "adj_type",
            sa.literal_column("trade_date DESC"),
            sa.literal_column("fetched_at DESC"),
            "code",
        ],
        schema="market",
        postgresql_using="btree",
        postgresql_where=sa.text(
            "is_suspended IS false AND close IS NOT NULL AND pre_close IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="daily_bars", schema="market")
