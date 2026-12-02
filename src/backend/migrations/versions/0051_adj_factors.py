"""M7 announced ex-rights evidence on the existing event table."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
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
            "SELECT EXISTS (SELECT 1 FROM market.ex_rights_events WHERE source = 'mairui_jnfh')"
        )
    ):
        raise RuntimeError("Refusing to drop retained adjustment evidence")
    events = "ex_rights_events"
    for name in ("ck_ex_rights_events_jnfh_provenance", "ck_ex_rights_events_source"):
        op.drop_constraint(op.f(name), events, schema="market")
    op.create_check_constraint("source", events, "source IN ('tdx_gbbq')", schema="market")
    for column in ("raw_payload_id", "source_licence_id", "announced_on"):
        op.drop_column(events, column, schema="market")
