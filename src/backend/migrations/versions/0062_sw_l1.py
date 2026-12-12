"""Append-only owner-scoped SW industry observations. Keep catalog history on rollback."""

from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None

SCHEMA = "market"
TABLE = "sw_l1_membership_snapshots"


def upgrade() -> None:
    op.execute("""
        INSERT INTO app.feature_catalog (
            feature_key, description, dimension, warmup_bars, epistemic_type, source,
            derivation, unit, adjust, frequency, pit_rule, status,
            pipeline_version, owner, updated_at
        ) VALUES (
            'f.sw_l1', '申万一级行业（周快照）', 'sector_market', NULL, 'estimate',
            '{"provider":"mairui","endpoint":"/hszg/zg/{code}","field":"pending"}'::jsonb,
            '申万行业按 /hszg/list 父节点归一级', 'code', 'none', 'daily',
            '{"history":"weekly_snapshots_from_ingest_start"}'::jsonb,
            'declared', 'sw-l1-v1', NULL, now()
        ) ON CONFLICT (feature_key) DO NOTHING
    """)
    op.execute("""
        CREATE TABLE market.sw_l1_membership_snapshots (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id uuid NOT NULL, source_licence_id uuid NOT NULL, code text NOT NULL,
            batch_id uuid NOT NULL, revision integer NOT NULL,
            tree_raw_payload_id uuid NOT NULL, member_raw_payload_id uuid NOT NULL,
            industry_code text, industry_name text, issue text,
            first_seen timestamptz NOT NULL, fetched_at timestamptz NOT NULL,
            effective_from timestamptz NOT NULL, content_fingerprint text NOT NULL,
            CONSTRAINT uq_sw_l1_batch_revision UNIQUE
                (user_id, source_licence_id, code, batch_id, revision),
            CONSTRAINT ck_sw_l1_binding CHECK
                (revision > 0 AND first_seen >= fetched_at AND effective_from > fetched_at
                 AND tree_raw_payload_id <> member_raw_payload_id
                 AND ((industry_code IS NOT NULL AND industry_name IS NOT NULL AND issue IS NULL)
                   OR (industry_code IS NULL AND industry_name IS NULL AND issue IS NOT NULL)))
        )
    """)
    op.execute("ALTER FUNCTION app.purge_row_owner(text,jsonb) RENAME TO purge_row_owner_pre0062")
    op.execute("""
        CREATE FUNCTION app.purge_row_owner(tbl text, o jsonb) RETURNS uuid
        LANGUAGE plpgsql STABLE AS $$
        BEGIN
            IF tbl = 'market.sw_l1_membership_snapshots' THEN
                RETURN (o->>'user_id')::uuid;
            END IF;
            RETURN app.purge_row_owner_pre0062(tbl, o);
        END $$;
    """)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'aia_maint') THEN
                GRANT EXECUTE ON FUNCTION app.purge_row_owner(text,jsonb),
                    app.purge_row_owner_pre0062(text,jsonb) TO aia_maint;
            END IF;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER trg_sw_l1_membership_snapshots_immutable
        BEFORE UPDATE OR DELETE ON market.sw_l1_membership_snapshots
        FOR EACH ROW EXECUTE FUNCTION app.reject_mutation()
    """)
    op.execute("""
        CREATE TRIGGER trg_no_truncate BEFORE TRUNCATE ON market.sw_l1_membership_snapshots
        FOR EACH STATEMENT EXECUTE FUNCTION app.reject_truncate()
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE market.sw_l1_membership_snapshots IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR row_security_active('market.sw_l1_membership_snapshots')
               OR EXISTS (SELECT 1 FROM market.sw_l1_membership_snapshots) THEN
                RAISE EXCEPTION 'market.sw_l1_membership_snapshots not provably empty'
                    USING ERRCODE = '55000';
            END IF;
        END $$;
    """)
    op.drop_table(TABLE, schema=SCHEMA)
    op.execute("DROP FUNCTION app.purge_row_owner(text,jsonb)")
    op.execute(
        "ALTER FUNCTION app.purge_row_owner_pre0062(text,jsonb) RENAME TO purge_row_owner"
    )
