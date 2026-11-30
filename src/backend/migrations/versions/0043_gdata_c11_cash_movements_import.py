"""G-DATA-C11: cash movement imports and declared/inferred coverage."""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0041"
branch_labels = None
depends_on = None

S = "app"
CASH = "cash_movements"
BATCHES = "import_batches"
KINDS = {
    BATCHES: ("'trades', 'positions'", CASH),
    "import_rows": ("'trade', 'event', 'ignored', 'snapshot_position'", "cash_movement"),
}


def _kinds(add: bool) -> None:
    for table, (previous, added) in KINDS.items():
        name = op.f(f"ck_{table}_kind")
        kinds = f"{previous}, '{added}'" if add else previous
        op.drop_constraint(name, table, schema=S, type_="check")
        op.create_check_constraint(name, table, f"kind IN ({kinds})", schema=S)


def upgrade() -> None:
    fk = sa.ForeignKey(
        "app.import_batches.id", name=op.f("fk_cash_movements_import_batch_id_import_batches")
    )
    op.add_column(CASH, sa.Column("import_batch_id", sa.Uuid(), fk), schema=S)
    op.add_column(CASH, sa.Column("dedup_key", sa.Text()), schema=S)
    unique = op.f("uq_cash_movements_account_id_import_batch_id_dedup_key")
    op.create_unique_constraint(
        unique, CASH, ["account_id", "import_batch_id", "dedup_key"], schema=S
    )
    for name in ("coverage_from", "coverage_to"):
        op.add_column(BATCHES, sa.Column(name, sa.Date()), schema=S)
    op.add_column(BATCHES, sa.Column("coverage_source", sa.Text()), schema=S)
    op.create_check_constraint(
        op.f("ck_import_batches_coverage_source"),
        BATCHES,
        "coverage_source IN ('declared', 'inferred')",
        schema=S,
    )
    _kinds(True)


def downgrade() -> None:
    _kinds(False)
    op.drop_constraint(op.f("ck_import_batches_coverage_source"), BATCHES, schema=S)
    for name in ("coverage_source", "coverage_to", "coverage_from"):
        op.drop_column(BATCHES, name, schema=S)
    # PostgreSQL drops local constraints that depend on either column.
    for name in ("dedup_key", "import_batch_id"):
        op.drop_column(CASH, name, schema=S)
