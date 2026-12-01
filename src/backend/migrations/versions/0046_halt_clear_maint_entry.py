"""G-BE-HALTCLR-PERM：为 aia_maint 增加单行清闩入口。

#630 占用 0044（readers 版本表）；#539 仍误用 0044，将改占空号（很可能是 0045）。
本单使用 0046，避开 #539 可能占用的 0045，父版本仍接主线唯一 head 0043。
0042 已被主线跳过。若与 0044/0045 并行合入形成多头，只能后续做 migration merge，禁止 rebase。
"""

from alembic import op

revision = "0046"
down_revision = "0043"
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
    op.execute("""
        GRANT SELECT (id, kind, step, status, stats),
              INSERT (kind, step, run_date, status, finished_at, stats)
          ON app.pipeline_runs TO aia_halt_clear_owner
    """)
    op.execute("""
        CREATE FUNCTION ops.daily_bars_halt_clear(p_approval text, p_id uuid) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
        AS $halt_clear$
        DECLARE
          item_status text;
          original_error text;
          run_id uuid;
          cleared_at timestamptz;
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

          IF EXISTS (
            SELECT FROM app.pipeline_runs AS r
            WHERE r.kind = 'daily_batch' AND r.step = 'daily_bars.halt_clear' AND r.status = 'ok'
              AND (
                r.stats @> pg_catalog.jsonb_build_object('approval_id', p_approval, 'id', p_id)
                -- The previous CLI recorded approved rows in an array.
                OR r.stats @> pg_catalog.jsonb_build_object(
                  'approval_id', p_approval, 'ids', pg_catalog.jsonb_build_array(p_id)
                )
              )
          ) THEN
            RETURN 'already_cleared';
          END IF;

          -- Keep this predicate aligned with daily_bars_consumer.HALTED.
          IF item_status IS DISTINCT FROM 'halted' AND NOT (
            item_status IS NOT DISTINCT FROM 'failed'
            AND original_error IS DISTINCT FROM 'daily_bars_halt_cleared'
            AND EXISTS (
              SELECT FROM app.pipeline_runs AS r
              WHERE r.id = run_id AND r.stats @> '{"recovery_hard_halt": true}'::jsonb
            )
          ) THEN
            RAISE EXCEPTION 'requested row is no longer hard halted' USING ERRCODE = 'P0460';
          END IF;

          UPDATE app.daily_bars_outbox SET status = 'failed', error_code = 'daily_bars_halt_cleared'
            WHERE id = p_id;
          cleared_at := pg_catalog.clock_timestamp();
          INSERT INTO app.pipeline_runs (kind, step, run_date, status, finished_at, stats)
            VALUES (
              'daily_batch', 'daily_bars.halt_clear',
              (cleared_at AT TIME ZONE 'Asia/Shanghai')::date,
              'ok', cleared_at, pg_catalog.jsonb_build_object(
                'approval_id', p_approval, 'id', p_id, 'original_error_code', original_error
              )
            );
          RETURN 'cleared';
        END
        $halt_clear$;
    """)
    op.execute("ALTER FUNCTION ops.daily_bars_halt_clear(text, uuid) OWNER TO aia_halt_clear_owner")
    op.execute("REVOKE ALL ON FUNCTION ops.daily_bars_halt_clear(text, uuid) FROM PUBLIC")
    op.execute("""
        DO $acl$
        BEGIN
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_api') THEN
            REVOKE ALL ON FUNCTION ops.daily_bars_halt_clear(text, uuid) FROM aia_api;
          END IF;
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_ingest') THEN
            REVOKE ALL ON FUNCTION ops.daily_bars_halt_clear(text, uuid) FROM aia_ingest;
          END IF;
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_maint') THEN
            GRANT EXECUTE ON FUNCTION ops.daily_bars_halt_clear(text, uuid) TO aia_maint;
          END IF;
        END
        $acl$;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION ops.daily_bars_halt_clear(text, uuid)")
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
    op.execute("""
        REVOKE SELECT (id, kind, step, status, stats),
               INSERT (kind, step, run_date, status, finished_at, stats)
          ON app.pipeline_runs FROM aia_halt_clear_owner
    """)
    op.execute("REVOKE USAGE ON SCHEMA app, ops FROM aia_halt_clear_owner")
