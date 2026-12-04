"""Owner-scoped financial report versions and their ingest receipt ledger (0300 segment 1).

Ported from the reviewed G-BE-READERS-4 P1 migration 0047 (#630 Grok, #670 ai.3) onto the current
mainline head, limited to the three tables the formal financials read path needs. Fund-flow
versions and the observation tables stay with their original owners.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import SchemaItem

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

SCHEMA = "market"
BATCH = "reader_ingest_batches"
RECEIPT = "reader_ingest_receipts"
FINANCIAL = "financial_report_versions"
NEW_TABLES = (BATCH, RECEIPT, FINANCIAL)
#: 0027 留下的属主函数在重命名后沿链生效；回退时改回原名。
PREVIOUS_OWNER_FUNCTION = "purge_row_owner_pre0056"
OWNER_KEY = ("source", "source_licence_id")
BATCH_KEY = (*OWNER_KEY, "batch_id")
RECEIPT_KEY = (*BATCH_KEY, "receipt_id")
RECEIPT_OWNER_KEY = (*OWNER_KEY, "receipt_id")
REQUEST_KEY = (*OWNER_KEY, "dataset", "endpoint_template", "subject", "window_start", "window_end")
FINANCIAL_KEY = (*OWNER_KEY, "issuer_id", "security_class", "report_type", "period_end")


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


def _licence_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["source_licence_id"],
        ["app.user_data_licences.id"],
        ondelete="RESTRICT",
        name=op.f(f"fk_{table}_licence"),
    )


def _shared_key_fk(
    table: str, name: str, target: str, key: tuple[str, ...]
) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        key,
        [f"{SCHEMA}.{target}.{column}" for column in key],
        name=op.f(f"fk_{table}_{name}"),
        deferrable=True,
        initially="DEFERRED",
    )


def _owner_columns() -> tuple[SchemaItem, ...]:
    return (
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_licence_id", postgresql.UUID(), nullable=False),
    )


def _ledger_columns() -> tuple[SchemaItem, ...]:
    return (
        *_owner_columns(),
        sa.Column("batch_id", postgresql.UUID(), nullable=False),
        sa.Column("dataset", sa.Text(), nullable=False),
        sa.Column("window_start", sa.Date(), nullable=False),
        sa.Column("window_end", sa.Date(), nullable=False),
    )


def _version_evidence(table: str, available: str) -> tuple[SchemaItem, ...]:
    return (
        *_owner_columns(),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(available, sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_published_at", sa.DateTime(timezone=True)),
        sa.Column("batch_id", postgresql.UUID(), nullable=False),
        sa.Column("receipt_id", postgresql.UUID(), nullable=False),
        sa.Column("observation_key", sa.Text(), nullable=False),
        _licence_fk(table),
        _shared_key_fk(table, "receipt", RECEIPT, RECEIPT_KEY),
        _check(table, "source", "source = 'mairui'"),
        _check(table, "revision_positive", "revision > 0"),
        _check(table, "payload_hash", "payload_hash ~ '^[0-9a-f]{64}$'"),
        _check(
            table,
            "time_order",
            "first_seen_at <= fetched_at AND fetched_at <= ingested_at "
            f"AND ingested_at <= {available}",
        ),
        _check(
            table,
            "source_published_at",
            f"source_published_at IS NULL OR {available} >= source_published_at",
        ),
    )


def upgrade() -> None:
    op.create_table(
        BATCH,
        *_ledger_columns(),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(*BATCH_KEY, name=op.f(f"pk_{BATCH}")),
        _licence_fk(BATCH),
        _check(BATCH, "source", "source = 'mairui'"),
        _check(BATCH, "dataset", "dataset IN ('fund_flow', 'financial_report')"),
        _check(BATCH, "window_order", "window_start <= window_end"),
        schema=SCHEMA,
    )
    op.create_table(
        RECEIPT,
        *_ledger_columns(),
        sa.Column("receipt_id", postgresql.UUID(), nullable=False),
        sa.Column("endpoint_template", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True)),
        sa.Column("result", sa.Text()),
        sa.Column("raw_hash", sa.Text()),
        sa.Column("normalization_version", sa.Text()),
        sa.Column("paused_at", sa.DateTime(timezone=True)),
        sa.Column("committed_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint(*RECEIPT_KEY, name=op.f(f"pk_{RECEIPT}")),
        sa.UniqueConstraint(*RECEIPT_OWNER_KEY, name=op.f(f"uq_{RECEIPT}_owner_receipt")),
        sa.UniqueConstraint(*REQUEST_KEY, name=op.f(f"uq_{RECEIPT}_request")),
        _shared_key_fk(RECEIPT, "batch", BATCH, BATCH_KEY),
        _check(RECEIPT, "received_at", "received_at >= requested_at"),
        _check(RECEIPT, "raw_hash", "raw_hash IS NULL OR raw_hash ~ '^[0-9A-Fa-f]{64}$'"),
        _check(RECEIPT, "committed_at", "committed_at IS NULL OR received_at IS NOT NULL"),
        schema=SCHEMA,
    )
    op.create_table(
        FINANCIAL,
        *_version_evidence(FINANCIAL, "available_from"),
        sa.Column("id", postgresql.UUID(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("issuer_id", sa.Text(), nullable=False),
        sa.Column("security_class", sa.Text(), nullable=False),
        sa.Column("report_type", sa.Text(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("report_period", sa.Text(), nullable=False),
        sa.Column("announce_date", sa.Date(), nullable=False),
        sa.Column("is_restated", sa.Boolean(), nullable=False),
        sa.Column("supersedes_id", postgresql.UUID()),
        sa.Column("currency", sa.Text()),
        sa.Column("amount_unit", sa.Text()),
        sa.Column("accounting_basis_id", sa.Text()),
        sa.Column("consolidation_scope_basis", sa.Text()),
        sa.Column("restatement_chain_id", sa.Text()),
        sa.PrimaryKeyConstraint(*FINANCIAL_KEY, "revision", name=op.f(f"pk_{FINANCIAL}")),
        sa.UniqueConstraint("id", name=op.f(f"uq_{FINANCIAL}_id")),
        sa.UniqueConstraint(*FINANCIAL_KEY, "id", name=op.f(f"uq_{FINANCIAL}_business_id")),
        sa.ForeignKeyConstraint(
            [*FINANCIAL_KEY, "supersedes_id"],
            [f"{SCHEMA}.{FINANCIAL}.{column}" for column in (*FINANCIAL_KEY, "id")],
            name=op.f(f"fk_{FINANCIAL}_supersedes"),
        ),
        _check(
            FINANCIAL,
            "report_type",
            "report_type IN ('balance', 'income', 'cashflow', 'pershareindex')",
        ),
        _check(FINANCIAL, "report_period", "report_period IN ('q1', 'h1', 'q3', 'fy')"),
        _check(FINANCIAL, "announce_date", "announce_date > period_end"),
        _check(FINANCIAL, "payload_object", "jsonb_typeof(payload) = 'object'"),
        _check(FINANCIAL, "restatement_supersedes", "NOT is_restated OR supersedes_id IS NOT NULL"),
        _check(FINANCIAL, "supersedes_not_self", "supersedes_id IS NULL OR supersedes_id <> id"),
        _check(FINANCIAL, "issuer_id_nonempty", "issuer_id <> ''"),
        _check(FINANCIAL, "security_class_nonempty", "security_class <> ''"),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{FINANCIAL}_read",
        FINANCIAL,
        [
            *OWNER_KEY,
            "code",
            "report_type",
            sa.text("period_end DESC"),
            sa.text("available_from DESC"),
            sa.text("revision DESC"),
        ],
        schema=SCHEMA,
    )

    op.execute(f"ALTER FUNCTION app.purge_row_owner(text,jsonb) RENAME TO {PREVIOUS_OWNER_FUNCTION}")
    owner_tables = ", ".join(f"'{SCHEMA}.{table}'" for table in NEW_TABLES)
    op.execute(f"""
        CREATE FUNCTION app.purge_row_owner(tbl text, o jsonb) RETURNS uuid
        LANGUAGE plpgsql STABLE AS $$
        DECLARE base text := regexp_replace(tbl, '_(p[0-9]{{6}}|default)$', '');
        BEGIN
            IF base IN ({owner_tables}) THEN
                RETURN (SELECT user_id FROM app.user_data_licences
                        WHERE id = (o->>'source_licence_id')::uuid);
            END IF;
            RETURN app.{PREVIOUS_OWNER_FUNCTION}(tbl, o);
        END $$;
    """)  # noqa: S608 - 表名只来自本迁移的三表常量
    # 未部署服务角色的空库也能先跑迁移。旧函数在重命名时保留原 ACL。
    op.execute(f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aia_maint') THEN
                GRANT EXECUTE ON FUNCTION app.purge_row_owner(text,jsonb),
                    app.{PREVIOUS_OWNER_FUNCTION}(text,jsonb) TO aia_maint;
            END IF;
        END $$;
    """)
    for table in NEW_TABLES:
        # 回执在提交前仍要补收到时刻、原始摘要与提交时刻，所以只对 DELETE 设不可变触发器；
        # 提交后的回执另由 trg_reader_ingest_receipts_committed 禁改。
        operations = "DELETE" if table == RECEIPT else "UPDATE OR DELETE"
        op.execute(f"""
            CREATE TRIGGER trg_{table}_immutable BEFORE {operations} ON {SCHEMA}.{table}
            FOR EACH ROW EXECUTE FUNCTION app.reject_mutation()
        """)
        op.execute(f"""
            CREATE TRIGGER trg_no_truncate BEFORE TRUNCATE ON {SCHEMA}.{table}
            FOR EACH STATEMENT EXECUTE FUNCTION app.reject_truncate()
        """)
    op.execute(f"""
        CREATE TRIGGER trg_reader_ingest_receipts_committed BEFORE UPDATE ON {SCHEMA}.{RECEIPT}
        FOR EACH ROW WHEN (OLD.committed_at IS NOT NULL)
        EXECUTE FUNCTION app.reject_mutation()
    """)


def downgrade() -> None:
    # 将非空检查与 DROP 放在同一锁范围内，防止期间有并发写入。
    qualified = ", ".join(f"{SCHEMA}.{table}" for table in NEW_TABLES)
    op.execute(f"LOCK TABLE {qualified} IN ACCESS EXCLUSIVE MODE")
    checks = "\n".join(
        f"""
            IF EXISTS (SELECT 1 FROM {SCHEMA}.{table}) THEN
                RAISE EXCEPTION '{SCHEMA}.{table} is nonempty; downgrade refused'
                    USING ERRCODE = '55000';
            END IF;
        """  # noqa: S608 - schema 和表名来自迁移常量
        for table in NEW_TABLES
    )
    op.execute(f"""
        DO $$
        BEGIN
            {checks}
        END;
        $$
    """)

    # DROP TABLE 同时删除该表的触发器和索引。
    for table in reversed(NEW_TABLES):
        op.drop_table(table, schema=SCHEMA)
    op.execute("DROP FUNCTION app.purge_row_owner(text,jsonb)")
    op.execute(
        f"ALTER FUNCTION app.{PREVIOUS_OWNER_FUNCTION}(text,jsonb) RENAME TO purge_row_owner"
    )
