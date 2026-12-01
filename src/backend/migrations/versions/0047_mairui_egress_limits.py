"""Persist shared Mairui request pacing and the provider-wide stop."""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mairui_egress_limits",
        sa.Column("scope", sa.Text(), primary_key=True),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("paused_until", sa.DateTime(timezone=True)),
        sa.Column("token", sa.Uuid()),
        sa.Column("wire_charged", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("http_attempts", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("quota_units", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_quota_units", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.CheckConstraint(
            "scope = 'provider' OR (paused_until IS NULL AND token IS NULL AND NOT wire_charged)",
            name=op.f("ck_mairui_egress_limits_provider_pause_and_token"),
        ),
        schema="ops",
    )
    op.execute("""
        DO $$
        BEGIN
          REVOKE ALL ON ops.mairui_egress_limits FROM PUBLIC;
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'aia_api') THEN
            REVOKE ALL ON ops.mairui_egress_limits FROM aia_api;
          END IF;
          IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'aia_ingest') THEN
            REVOKE ALL ON ops.mairui_egress_limits FROM aia_ingest;
            GRANT SELECT, INSERT, UPDATE ON ops.mairui_egress_limits TO aia_ingest;
          END IF;
        END
        $$
    """)


def downgrade() -> None:
    op.drop_table("mairui_egress_limits", schema="ops")
