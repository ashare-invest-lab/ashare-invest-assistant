"""First final observation of an early daily bar, scoped to the original source."""

from alembic import op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None

SCHEMA = "market"
TABLE = "daily_bar_final_evidence"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE market.daily_bar_final_evidence (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            code text NOT NULL, trade_date date NOT NULL, adj_type text NOT NULL,
            source text NOT NULL, source_licence_id uuid,
            open numeric(20,4), high numeric(20,4), low numeric(20,4), close numeric(20,4),
            pre_close numeric(20,4), volume numeric(20,4), amount numeric(20,4),
            is_suspended boolean, content_fingerprint text NOT NULL, relation text NOT NULL,
            base_fetched_at timestamptz NOT NULL, fetched_at timestamptz NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            pipeline_run_id uuid, outbox_id uuid, receipt_id uuid,
            CONSTRAINT ck_daily_bar_final_evidence_adj_type CHECK
                (adj_type IN ('none','qfq','hfq')),
            CONSTRAINT ck_daily_bar_final_evidence_source_licence_relation CHECK (
                (source = 'mairui' AND source_licence_id IS NOT NULL) OR
                (source IN ('fake','tdx_local') AND source_licence_id IS NULL)),
            CONSTRAINT ck_daily_bar_final_evidence_relation CHECK
                (relation IN ('confirms','revises')),
            CONSTRAINT ck_daily_bar_final_evidence_finality CHECK (
                base_fetched_at < ((trade_date + TIME '17:10') AT TIME ZONE 'Asia/Shanghai')
                AND fetched_at >= ((trade_date + TIME '17:10') AT TIME ZONE 'Asia/Shanghai')),
            CONSTRAINT uq_daily_final_owned UNIQUE
                (code, trade_date, adj_type, source, source_licence_id)
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_daily_final_offline ON market.daily_bar_final_evidence
        (code, trade_date, adj_type, source) WHERE source_licence_id IS NULL
    """)
    op.execute("ALTER FUNCTION app.purge_row_owner(text,jsonb) RENAME TO purge_row_owner_pre0061")
    op.execute("""
        CREATE FUNCTION app.purge_row_owner(tbl text, o jsonb) RETURNS uuid
        LANGUAGE plpgsql STABLE AS $$
        BEGIN
            IF tbl = 'market.daily_bar_final_evidence' THEN
                RETURN (SELECT user_id FROM app.user_data_licences
                        WHERE id = (o->>'source_licence_id')::uuid);
            END IF;
            RETURN app.purge_row_owner_pre0061(tbl, o);
        END $$;
    """)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aia_maint') THEN
                GRANT EXECUTE ON FUNCTION app.purge_row_owner(text,jsonb),
                    app.purge_row_owner_pre0061(text,jsonb) TO aia_maint;
            END IF;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER trg_daily_bar_final_evidence_immutable
        BEFORE UPDATE OR DELETE ON market.daily_bar_final_evidence
        FOR EACH ROW EXECUTE FUNCTION app.reject_mutation()
    """)
    op.execute("""
        CREATE TRIGGER trg_no_truncate BEFORE TRUNCATE ON market.daily_bar_final_evidence
        FOR EACH STATEMENT EXECUTE FUNCTION app.reject_truncate()
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE market.daily_bar_final_evidence IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR row_security_active('market.daily_bar_final_evidence')
               OR EXISTS (SELECT 1 FROM market.daily_bar_final_evidence) THEN
                RAISE EXCEPTION 'market.daily_bar_final_evidence not provably empty'
                    USING ERRCODE = '55000';
            END IF;
        END $$;
    """)
    op.drop_table(TABLE, schema=SCHEMA)
    op.execute("DROP FUNCTION app.purge_row_owner(text,jsonb)")
    op.execute(
        "ALTER FUNCTION app.purge_row_owner_pre0061(text,jsonb) RENAME TO purge_row_owner"
    )
