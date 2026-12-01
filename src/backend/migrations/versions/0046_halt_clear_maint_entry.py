"""G-BE-HALTCLR-PERM：为 aia_maint 增加单行清闩入口。

父版本按治理裁定 GOV-MIGRATION-ORDER：#630(0044) → 本单(0046) → #539。
down_revision 为 #630@73f49cdf 的 0044（单一父版本，禁止 merge revision）。
合入前先普通 merge origin/main（不 rebase）；若当时 main 唯一 head 已不是 0044，
再用新提交把单一父版本改为当时 head。
"""

from alembic import op

revision = "0046"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $role$
        BEGIN
          -- Roles are cluster-wide. Serialize creation across databases.
          PERFORM pg_catalog.pg_advisory_xact_lock(46, 1);
          IF NOT EXISTS (
            SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_halt_clear_owner'
          ) THEN
            CREATE ROLE aia_halt_clear_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
              NOREPLICATION NOBYPASSRLS NOINHERIT;
          END IF;
          IF EXISTS (
            SELECT FROM pg_catalog.pg_roles AS r
            WHERE r.rolname = 'aia_halt_clear_owner'
              AND (r.rolcanlogin OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                   OR r.rolreplication OR r.rolbypassrls OR r.rolinherit OR EXISTS (
                     SELECT FROM pg_catalog.pg_auth_members AS m
                     WHERE r.oid IN (m.roleid, m.member)
                   ))
          ) THEN
            RAISE EXCEPTION 'aia_halt_clear_owner has unsafe attributes or memberships';
          END IF;
        END
        $role$;
    """)
    op.execute("GRANT USAGE ON SCHEMA app, ops TO aia_halt_clear_owner")
    op.execute("""
        GRANT SELECT (id, kind, pipeline_run_id, status, error_code), UPDATE (status, error_code)
          ON app.daily_bars_outbox TO aia_halt_clear_owner
    """)
    op.execute("GRANT SELECT (id, stats) ON app.pipeline_runs TO aia_halt_clear_owner")
    op.execute("""
        CREATE TABLE app.daily_bars_halt_clear_audit (
          id pg_catalog.uuid NOT NULL DEFAULT pg_catalog.gen_random_uuid(),
          actor pg_catalog.text NOT NULL,
          cleared_at pg_catalog.timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
          outbox_id pg_catalog.uuid NOT NULL,
          approval pg_catalog.text NOT NULL,
          reason pg_catalog.text NOT NULL,
          old_status pg_catalog.text NOT NULL,
          old_error_code pg_catalog.text,
          CONSTRAINT pk_daily_bars_halt_clear_audit PRIMARY KEY (id),
          CONSTRAINT uq_daily_bars_halt_clear_audit_approval_outbox_id UNIQUE (approval, outbox_id)
        )
    """)
    op.execute("""
        CREATE TRIGGER daily_bars_halt_clear_audit_no_mutation
          BEFORE UPDATE OR DELETE ON app.daily_bars_halt_clear_audit
          FOR EACH ROW EXECUTE FUNCTION app.reject_mutation()
    """)
    op.execute("""
        CREATE TRIGGER daily_bars_halt_clear_audit_no_truncate
          BEFORE TRUNCATE ON app.daily_bars_halt_clear_audit
          FOR EACH STATEMENT EXECUTE FUNCTION app.reject_truncate()
    """)
    op.execute("GRANT SELECT, INSERT ON app.daily_bars_halt_clear_audit TO aia_halt_clear_owner")
    op.execute("""
        CREATE FUNCTION ops.daily_bars_halt_clear(p_approval pg_catalog.text, p_id pg_catalog.uuid)
        RETURNS pg_catalog.text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $halt_clear$
        DECLARE
          item_status pg_catalog.text;
          original_error pg_catalog.text;
          run_id pg_catalog.uuid;
          affected_rows pg_catalog.int8;
        BEGIN
          IF p_approval IS NULL OR p_approval !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'halt clear requires an approval' USING ERRCODE = '22023';
          END IF;
          IF p_id IS NULL THEN
            RAISE EXCEPTION 'halt clear requires an outbox UUID' USING ERRCODE = '22023';
          END IF;

          -- Take the same row lock even on retries so a concurrent call sees the committed audit.
          SELECT o.status, o.error_code, o.pipeline_run_id
            INTO item_status, original_error, run_id
            FROM app.daily_bars_outbox AS o
            WHERE o.id = p_id AND o.kind = 'mairui_daily_bars'
            FOR UPDATE OF o;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'requested row is no longer hard halted' USING ERRCODE = 'P0460';
          END IF;

          IF EXISTS (
            SELECT FROM app.daily_bars_halt_clear_audit AS a
            WHERE a.approval = p_approval AND a.outbox_id = p_id
          ) THEN
            RETURN 'already_cleared';
          END IF;

          -- Keep this predicate aligned with daily_bars_consumer.HALTED.
          IF item_status IS DISTINCT FROM 'halted' AND NOT (
            item_status IS NOT DISTINCT FROM 'failed'
            AND original_error IS DISTINCT FROM 'daily_bars_halt_cleared'
            AND EXISTS (
              SELECT FROM app.pipeline_runs AS r
              WHERE r.id = run_id AND r.stats @> '{"recovery_hard_halt": true}'::pg_catalog.jsonb
            )
          ) THEN
            RAISE EXCEPTION 'requested row is no longer hard halted' USING ERRCODE = 'P0460';
          END IF;

          UPDATE app.daily_bars_outbox SET status = 'failed', error_code = 'daily_bars_halt_cleared'
            WHERE id = p_id;
          GET DIAGNOSTICS affected_rows = ROW_COUNT;
          IF affected_rows <> 1 THEN
            RAISE EXCEPTION 'halt clear expected to update one outbox row, updated %',
              affected_rows;
          END IF;

          INSERT INTO app.daily_bars_halt_clear_audit
            (actor, outbox_id, approval, reason, old_status, old_error_code)
            VALUES (SESSION_USER::pg_catalog.text, p_id, p_approval, 'daily_bars_halt_cleared',
                    item_status, original_error);
          RETURN 'cleared';
        END
        $halt_clear$;
    """)
    op.execute("ALTER FUNCTION ops.daily_bars_halt_clear(text, uuid) OWNER TO aia_halt_clear_owner")
    op.execute("REVOKE ALL ON FUNCTION ops.daily_bars_halt_clear(text, uuid) FROM PUBLIC")
    op.execute("REVOKE ALL ON app.daily_bars_halt_clear_audit FROM PUBLIC")
    op.execute("""
        DO $acl$
        BEGIN
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_api') THEN
            REVOKE ALL ON FUNCTION ops.daily_bars_halt_clear(text, uuid) FROM aia_api;
            REVOKE ALL ON app.daily_bars_halt_clear_audit FROM aia_api;
          END IF;
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_ingest') THEN
            REVOKE ALL ON FUNCTION ops.daily_bars_halt_clear(text, uuid) FROM aia_ingest;
            REVOKE ALL ON app.daily_bars_halt_clear_audit FROM aia_ingest;
          END IF;
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_maint') THEN
            GRANT EXECUTE ON FUNCTION ops.daily_bars_halt_clear(text, uuid) TO aia_maint;
            REVOKE ALL ON app.daily_bars_halt_clear_audit FROM aia_maint;
            GRANT SELECT ON app.daily_bars_halt_clear_audit TO aia_maint;
          END IF;
        END
        $acl$;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION ops.daily_bars_halt_clear(text, uuid)")
    op.execute("DROP TABLE app.daily_bars_halt_clear_audit")
    op.execute("""
        DO $acl$
        BEGIN
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_maint') THEN
            REVOKE SELECT (error_code, finished_at, trade_date, batch_kind, window_trading_days,
                           created_at, idempotency_key, batch_seq, kind, status, pipeline_run_id)
              ON app.daily_bars_outbox FROM aia_maint;
            REVOKE SELECT (id, stats) ON app.pipeline_runs FROM aia_maint;
            REVOKE SELECT (date, is_open) ON market.trading_calendar FROM aia_maint;
          END IF;
        END
        $acl$;
    """)
    # The cluster role may still own the function in another database.
    op.execute("""
        REVOKE SELECT (id, kind, pipeline_run_id, status, error_code), UPDATE (status, error_code)
          ON app.daily_bars_outbox FROM aia_halt_clear_owner
    """)
    op.execute("REVOKE SELECT (id, stats) ON app.pipeline_runs FROM aia_halt_clear_owner")
    op.execute("REVOKE USAGE ON SCHEMA app, ops FROM aia_halt_clear_owner")
