"""Versioned M2 close ratios and M7 announced ex-rights evidence."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "pending_adj_factors"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("adj_factors", "adj_factor_versions"):
        keys = ["code", "trade_date", "source"]
        if name == "adj_factor_versions":
            keys.extend(["source_licence_id", "first_seen_at"])
        op.create_table(
            name,
            sa.Column("code", sa.Text(), nullable=False),
            sa.Column("trade_date", sa.Date(), nullable=False),
            sa.Column("source", sa.Text(), nullable=False),
            sa.Column("source_licence_id", UUID(), nullable=False),
            sa.Column("factor", sa.Numeric(), nullable=False),
            sa.Column("raw_close", sa.Numeric(20, 4), nullable=False),
            sa.Column("hfq_close", sa.Numeric(20, 4), nullable=False),
            sa.Column("calc_version", sa.Text(), nullable=False),
            sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "raw_payload_id", UUID(), sa.ForeignKey("market.raw_payloads.id"), nullable=False
            ),
            sa.PrimaryKeyConstraint(*keys),
            sa.CheckConstraint("factor > 0 AND raw_close > 0 AND hfq_close > 0", name="positive"),
            schema="market",
        )
    events = "ex_rights_events"
    op.add_column(events, sa.Column("announced_on", sa.Date()), schema="market")
    op.add_column(events, sa.Column("source_licence_id", UUID()), schema="market")
    op.add_column(
        events,
        sa.Column("raw_payload_id", UUID(), sa.ForeignKey("market.raw_payloads.id")),
        schema="market",
    )
    op.drop_constraint(op.f("ck_ex_rights_events_source"), events, schema="market")
    op.create_check_constraint(
        "source", events, "source IN ('tdx_gbbq', 'mairui_jnfh')", schema="market"
    )
    op.create_check_constraint(
        "jnfh_provenance",
        events,
        "source <> 'mairui_jnfh' OR (announced_on IS NOT NULL AND "
        "source_licence_id IS NOT NULL AND raw_payload_id IS NOT NULL)",
        schema="market",
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM market.adj_factors UNION ALL "
            "SELECT 1 FROM market.adj_factor_versions UNION ALL "
            "SELECT 1 FROM market.ex_rights_events WHERE source = 'mairui_jnfh')"
        )
    ):
        raise RuntimeError("Refusing to drop retained adjustment evidence")
    events = "ex_rights_events"
    for name in ("ck_ex_rights_events_jnfh_provenance", "ck_ex_rights_events_source"):
        op.drop_constraint(op.f(name), events, schema="market")
    op.create_check_constraint("source", events, "source IN ('tdx_gbbq')", schema="market")
    for column in ("raw_payload_id", "source_licence_id", "announced_on"):
        op.drop_column(events, column, schema="market")
    op.drop_table("adj_factor_versions", schema="market")
    op.drop_table("adj_factors", schema="market")
