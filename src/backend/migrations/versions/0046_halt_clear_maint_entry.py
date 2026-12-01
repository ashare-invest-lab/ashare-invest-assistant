# ruff: noqa: S608
"""G-BE-HALTCLR-PERM：维护角色清闩、冻结旧批次、按行解冻和重挂库闩。

接现场 0043，独立发布；#630 顺延 0047。
"""

# SQL interpolation is limited to static schema definitions and predicates.
from alembic import op

revision = "0046"
down_revision = "0043"
branch_labels = None
depends_on = None


_AUDIT_TABLES = {
    "daily_bars_halt_clear_audit": (
        (
            ("id", "uuid"),
            ("actor", "text"),
            ("cleared_at", "timestamptz"),
            ("outbox_id", "uuid"),
            ("approval", "text"),
            ("reason", "text"),
            ("old_status", "text"),
            ("old_error_code", "text"),
            ("frozen_count", "int4"),
            ("frozen_ids", "uuid[]"),
        ),
        "CONSTRAINT uq_daily_bars_halt_clear_audit_approval_outbox_id "
        "UNIQUE (approval, outbox_id)",
    ),
    "daily_bars_halt_clear_freeze": (
        (
            ("id", "uuid"),
            ("action", "text"),
            ("actor", "text"),
            ("at", "timestamptz"),
            ("approval", "text"),
            ("halt_outbox_id", "uuid"),
            ("outbox_id", "uuid"),
            ("old_status", "text"),
            ("old_error_code", "text"),
            ("reason", "text"),
        ),
        "CONSTRAINT ck_daily_bars_halt_clear_freeze_action "
        "CHECK (action IN ('frozen', 'unfrozen')), "
        "CONSTRAINT uq_daily_bars_halt_clear_freeze_approval_outbox_id_action "
        "UNIQUE (approval, outbox_id, action)",
    ),
    "daily_bars_halt_relatch_audit": (
        (
            ("id", "uuid"),
            ("actor", "text"),
            ("relatched_at", "timestamptz"),
            ("outbox_id", "uuid"),
            ("approval", "text"),
            ("reason", "text"),
            ("old_status", "text"),
            ("old_error_code", "text"),
        ),
        "CONSTRAINT uq_daily_bars_halt_relatch_audit_approval_outbox_id "
        "UNIQUE (approval, outbox_id)",
    ),
}
_TABLES = ", ".join(f"app.{table}" for table in _AUDIT_TABLES)
_RETAINED_SCHEMA = "halt_clear_audit_retained"
_AUDIT_GUARD = f"{_RETAINED_SCHEMA}.reject_change()"
_FUNCTIONS = (
    "ops.daily_bars_halt_clear(text, uuid, integer)",
    "ops.daily_bars_halt_clear_unfreeze(text, uuid)",
    "ops.daily_bars_halt_relatch(text, uuid, text)",
)

# Keep this predicate aligned with daily_bars_consumer.HALTED.
_HARD_HALTED = """
    item_status = 'halted' OR (
      item_status = 'failed'
      AND original_error IS DISTINCT FROM 'daily_bars_halt_cleared'
      AND EXISTS (
        SELECT FROM app.pipeline_runs AS r
        WHERE r.id = run_id AND r.stats @> '{"recovery_hard_halt": true}'::pg_catalog.jsonb
      )
    )
"""


def _ensure_audit_table(
    table: str, columns: tuple[tuple[str, str], ...], constraints: str
) -> None:
    # One declaration for both the DDL and the retained-table column check.
    definitions = []
    expected = []
    for name, data_type in columns:
        required = name != "old_error_code"
        default = (
            "gen_random_uuid()" if name == "id" else
            "clock_timestamp()" if data_type == "timestamptz" else None
        )
        type_name = f"pg_catalog.{data_type}"
        definitions.append(
            f"{name} {type_name}" + (" NOT NULL" if required else "")
            + (f" DEFAULT pg_catalog.{default}" if default else "")
        )
        default_value = f"'{default}'::pg_catalog.text" if default else "NULL::pg_catalog.text"
        expected.append(
            f"('{name}', '{type_name}'::pg_catalog.regtype::pg_catalog.oid, "
            f"{required}, {default_value})"
        )
    op.execute(f"ALTER TABLE IF EXISTS {_RETAINED_SCHEMA}.{table} SET SCHEMA app")
    op.execute(f"""
        CREATE TABLE IF NOT EXISTS app.{table} (
          {", ".join(definitions)},
          CONSTRAINT pk_{table} PRIMARY KEY (id),
          {constraints}
        )
    """)
    op.execute(f"LOCK TABLE app.{table} IN ACCESS EXCLUSIVE MODE")
    op.execute(f"""
        DO $shape$
        BEGIN
          IF NOT EXISTS (
            SELECT FROM pg_catalog.pg_class AS c
            WHERE c.oid = 'app.{table}'::pg_catalog.regclass AND c.relkind = 'r'
              AND c.relpersistence = 'p' AND NOT c.relispartition
          ) OR EXISTS (
            WITH expected(name, type_oid, required, default_expr) AS (VALUES {", ".join(expected)}),
            actual AS (
              SELECT a.attname::pg_catalog.text AS name, a.atttypid, a.atttypmod, a.attnotnull,
                     a.attidentity, a.attgenerated,
                     pg_catalog.replace(pg_catalog.pg_get_expr(d.adbin, d.adrelid),
                                        'pg_catalog.', '') AS default_expr
              FROM pg_catalog.pg_attribute AS a
              LEFT JOIN pg_catalog.pg_attrdef AS d
                ON d.adrelid = a.attrelid AND d.adnum = a.attnum
              WHERE a.attrelid = 'app.{table}'::pg_catalog.regclass
                AND a.attnum > 0 AND NOT a.attisdropped
            )
            SELECT FROM expected AS e FULL JOIN actual AS a USING (name)
            WHERE e.type_oid IS DISTINCT FROM a.atttypid
              OR e.required IS DISTINCT FROM a.attnotnull
              OR e.default_expr IS DISTINCT FROM a.default_expr
              OR a.atttypmod <> -1 OR a.attidentity <> '' OR a.attgenerated <> ''
          ) THEN
            RAISE EXCEPTION 'incompatible retained audit table app.{table}';
          END IF;
        END
        $shape$;
    """)
    _protect_audit_table(table)
    op.execute(f"GRANT SELECT, INSERT ON app.{table} TO aia_halt_clear_owner")


def _ensure_audit_guard() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {_RETAINED_SCHEMA}")
    op.execute(f"REVOKE ALL ON SCHEMA {_RETAINED_SCHEMA} FROM PUBLIC")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {_AUDIT_GUARD} RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $guard$
        BEGIN
          RAISE EXCEPTION '%.% 只追加/不可变：禁止 %', TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP
            USING ERRCODE = 'restrict_violation';
        END;
        $guard$;
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {_AUDIT_GUARD} FROM PUBLIC")


def _protect_audit_table(table: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE TRIGGER {table}_no_mutation
          BEFORE UPDATE OR DELETE ON app.{table}
          FOR EACH ROW EXECUTE FUNCTION {_AUDIT_GUARD}
    """)
    op.execute(f"""
        CREATE OR REPLACE TRIGGER {table}_no_truncate
          BEFORE TRUNCATE ON app.{table}
          FOR EACH STATEMENT EXECUTE FUNCTION {_AUDIT_GUARD}
    """)
    op.execute(f"""
        ALTER TABLE app.{table}
          ENABLE TRIGGER {table}_no_mutation, ENABLE TRIGGER {table}_no_truncate
    """)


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
        GRANT SELECT (id, kind, pipeline_run_id, status, error_code, attempted_at, created_at,
                      batch_kind), UPDATE (status, error_code)
          ON app.daily_bars_outbox TO aia_halt_clear_owner
    """)
    op.execute("GRANT SELECT (id, stats) ON app.pipeline_runs TO aia_halt_clear_owner")
    _ensure_audit_guard()
    for table, (columns, constraints) in _AUDIT_TABLES.items():
        _ensure_audit_table(table, columns, constraints)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION ops.daily_bars_halt_clear(
          p_approval pg_catalog.text, p_id pg_catalog.uuid, p_expected_frozen pg_catalog.int4
        )
        RETURNS pg_catalog.text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $halt_clear$
        DECLARE
          item_status pg_catalog.text;
          original_error pg_catalog.text;
          run_id pg_catalog.uuid;
          affected_rows pg_catalog.int8;
          v_at pg_catalog.timestamptz;
          frozen_ids pg_catalog.uuid[];
          frozen_errors pg_catalog.text[];
          frozen_count pg_catalog.int4;
          hard_halted boolean;
        BEGIN
          IF p_approval IS NULL OR p_approval !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'halt clear requires an approval' USING ERRCODE = '22023';
          END IF;
          IF p_id IS NULL THEN
            RAISE EXCEPTION 'halt clear requires an outbox UUID' USING ERRCODE = '22023';
          END IF;
          IF p_expected_frozen IS NULL OR p_expected_frozen < 0 THEN
            RAISE EXCEPTION 'halt clear requires a nonnegative expected frozen count'
              USING ERRCODE = '22023';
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

          hard_halted := ({_HARD_HALTED});
          IF EXISTS (
            SELECT FROM app.daily_bars_halt_clear_audit AS a
            WHERE a.approval = p_approval AND a.outbox_id = p_id
          ) THEN
            IF hard_halted THEN
              RAISE EXCEPTION 're-latched row needs a new approval' USING ERRCODE = 'P0460';
            END IF;
            RETURN 'already_cleared';
          END IF;

          IF NOT hard_halted THEN
            RAISE EXCEPTION 'requested row is no longer hard halted' USING ERRCODE = 'P0460';
          END IF;

          v_at := pg_catalog.clock_timestamp();
          SELECT COALESCE(pg_catalog.array_agg(c.id ORDER BY c.id), '{{}}'::pg_catalog.uuid[]),
                 pg_catalog.array_agg(c.error_code ORDER BY c.id)
            INTO frozen_ids, frozen_errors
            FROM (
              SELECT o.id, o.error_code
              FROM app.daily_bars_outbox AS o
              WHERE o.kind = 'mairui_daily_bars' AND o.status = 'pending'
                AND o.attempted_at IS NULL AND o.batch_kind = 'backfill'
                AND o.created_at < v_at AND o.id <> p_id
              ORDER BY o.id
              FOR UPDATE OF o
            ) AS c;
          frozen_count := pg_catalog.cardinality(frozen_ids);

          IF EXISTS (
            SELECT FROM app.daily_bars_outbox AS o JOIN app.pipeline_runs AS r
              ON r.id = o.pipeline_run_id
            WHERE o.id = ANY (frozen_ids)
              AND r.stats @> '{{"recovery_hard_halt": true}}'::pg_catalog.jsonb
          ) THEN
            RAISE EXCEPTION 'cannot freeze a pending outbox row with a recovery hard halt'
              USING ERRCODE = 'P0461';
          END IF;
          IF frozen_count <> p_expected_frozen THEN
            RAISE EXCEPTION 'halt clear found % freeze candidates, expected %',
              frozen_count, p_expected_frozen USING ERRCODE = 'P0461';
          END IF;

          UPDATE app.daily_bars_outbox
            SET status = 'failed', error_code = 'daily_bars_halt_clear_frozen'
            WHERE id = ANY (frozen_ids);
          GET DIAGNOSTICS affected_rows = ROW_COUNT;
          IF affected_rows <> frozen_count THEN
            RAISE EXCEPTION 'halt clear froze % outbox rows, expected %',
              affected_rows, frozen_count USING ERRCODE = 'P0461';
          END IF;

          INSERT INTO app.daily_bars_halt_clear_freeze
            (action, actor, at, approval, halt_outbox_id, outbox_id, old_status, old_error_code,
             reason)
            SELECT 'frozen', SESSION_USER::pg_catalog.text, v_at, p_approval, p_id,
                   c.id, 'pending', frozen_errors[c.n::pg_catalog.int4],
                   'daily_bars_halt_clear_frozen'
            FROM pg_catalog.unnest(frozen_ids) WITH ORDINALITY AS c(id, n);

          UPDATE app.daily_bars_outbox SET status = 'failed', error_code = 'daily_bars_halt_cleared'
            WHERE id = p_id;
          GET DIAGNOSTICS affected_rows = ROW_COUNT;
          IF affected_rows <> 1 THEN
            RAISE EXCEPTION 'halt clear expected to update one outbox row, updated %',
              affected_rows;
          END IF;

          INSERT INTO app.daily_bars_halt_clear_audit
            (actor, cleared_at, outbox_id, approval, reason, old_status, old_error_code,
             frozen_count, frozen_ids)
            VALUES (SESSION_USER::pg_catalog.text, v_at, p_id, p_approval,
                    'daily_bars_halt_cleared', item_status, original_error,
                    frozen_count, frozen_ids);
          RETURN 'cleared';
        END
        $halt_clear$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION ops.daily_bars_halt_clear_unfreeze(
          p_approval pg_catalog.text, p_id pg_catalog.uuid
        )
        RETURNS pg_catalog.text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $unfreeze$
        DECLARE
          item_status pg_catalog.text;
          item_error pg_catalog.text;
          frozen app.daily_bars_halt_clear_freeze%ROWTYPE;
          affected_rows pg_catalog.int8;
        BEGIN
          IF p_approval IS NULL OR p_approval !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'unfreeze requires an approval' USING ERRCODE = '22023';
          END IF;
          IF p_id IS NULL THEN
            RAISE EXCEPTION 'unfreeze requires an outbox UUID' USING ERRCODE = '22023';
          END IF;

          SELECT o.status, o.error_code INTO item_status, item_error
            FROM app.daily_bars_outbox AS o
            WHERE o.id = p_id AND o.kind = 'mairui_daily_bars'
            FOR UPDATE OF o;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'requested frozen outbox row does not exist' USING ERRCODE = 'P0461';
          END IF;

          IF EXISTS (
            SELECT FROM app.daily_bars_halt_clear_freeze AS f
            WHERE f.approval = p_approval AND f.outbox_id = p_id AND f.action = 'unfrozen'
          ) THEN
            RETURN 'already_unfrozen';
          END IF;
          IF item_status IS DISTINCT FROM 'failed'
             OR item_error IS DISTINCT FROM 'daily_bars_halt_clear_frozen' THEN
            RAISE EXCEPTION 'requested outbox row is not frozen' USING ERRCODE = 'P0461';
          END IF;

          SELECT f.* INTO frozen
            FROM app.daily_bars_halt_clear_freeze AS f
            WHERE f.outbox_id = p_id AND f.action = 'frozen'
            ORDER BY f.at DESC, f.id DESC LIMIT 1;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'requested outbox row has no freeze record' USING ERRCODE = 'P0461';
          END IF;

          UPDATE app.daily_bars_outbox
            SET status = frozen.old_status, error_code = frozen.old_error_code
            WHERE id = p_id;
          GET DIAGNOSTICS affected_rows = ROW_COUNT;
          IF affected_rows <> 1 THEN
            RAISE EXCEPTION 'unfreeze expected to update one outbox row, updated %', affected_rows
              USING ERRCODE = 'P0461';
          END IF;

          INSERT INTO app.daily_bars_halt_clear_freeze
            (action, actor, approval, halt_outbox_id, outbox_id, old_status, old_error_code, reason)
            VALUES ('unfrozen', SESSION_USER::pg_catalog.text, p_approval, frozen.halt_outbox_id,
                    p_id, item_status, item_error, 'daily_bars_halt_clear_unfrozen');
          RETURN 'unfrozen';
        END
        $unfreeze$;
    """)
    op.execute(f"""
        CREATE OR REPLACE FUNCTION ops.daily_bars_halt_relatch(
          p_approval pg_catalog.text, p_id pg_catalog.uuid, p_reason pg_catalog.text
        )
        RETURNS pg_catalog.text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $relatch$
        DECLARE
          item_status pg_catalog.text;
          original_error pg_catalog.text;
          run_id pg_catalog.uuid;
          affected_rows pg_catalog.int8;
        BEGIN
          IF p_approval IS NULL OR p_approval !~ '[^[:space:]]' THEN
            RAISE EXCEPTION 'halt relatch requires an approval' USING ERRCODE = '22023';
          END IF;
          IF p_reason IS NULL OR p_reason NOT IN ('http_429', 'mairui_103', 'manual_stop') THEN
            RAISE EXCEPTION 'invalid halt relatch reason' USING ERRCODE = '22023';
          END IF;

          SELECT o.status, o.error_code, o.pipeline_run_id
            INTO item_status, original_error, run_id
            FROM app.daily_bars_outbox AS o
            WHERE o.id = p_id AND o.kind = 'mairui_daily_bars'
            FOR UPDATE OF o;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'requested outbox row does not exist' USING ERRCODE = 'P0462';
          END IF;

          IF EXISTS (
            SELECT FROM app.daily_bars_halt_relatch_audit AS a
            WHERE a.approval = p_approval AND a.outbox_id = p_id
          ) THEN
            RETURN 'already_relatched';
          END IF;
          IF {_HARD_HALTED} THEN
            RAISE EXCEPTION 'already hard halted' USING ERRCODE = 'P0462';
          END IF;
          IF item_status NOT IN ('done', 'failed') THEN
            RAISE EXCEPTION 'halt relatch requires a terminal outbox row' USING ERRCODE = 'P0462';
          END IF;

          UPDATE app.daily_bars_outbox
            SET status = 'halted', error_code = 'daily_bars_halt_relatched:' || p_reason
            WHERE id = p_id;
          GET DIAGNOSTICS affected_rows = ROW_COUNT;
          IF affected_rows <> 1 THEN
            RAISE EXCEPTION 'halt relatch expected to update one outbox row, updated %',
              affected_rows USING ERRCODE = 'P0462';
          END IF;

          INSERT INTO app.daily_bars_halt_relatch_audit
            (actor, relatched_at, outbox_id, approval, reason, old_status, old_error_code)
            VALUES (SESSION_USER::pg_catalog.text, pg_catalog.clock_timestamp(), p_id,
                    p_approval, p_reason, item_status, original_error);
          RETURN 'relatched';
        END
        $relatch$;
    """)
    for signature in _FUNCTIONS:
        op.execute(f"ALTER FUNCTION {signature} OWNER TO aia_halt_clear_owner")
    functions = ", ".join(_FUNCTIONS)
    op.execute(f"REVOKE ALL ON FUNCTION {functions} FROM PUBLIC")
    op.execute(f"REVOKE ALL ON {_TABLES} FROM PUBLIC")
    op.execute(f"""
        DO $acl$
        BEGIN
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_api') THEN
            REVOKE ALL ON FUNCTION {functions} FROM aia_api;
            REVOKE ALL ON {_TABLES} FROM aia_api;
          END IF;
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_ingest') THEN
            REVOKE ALL ON FUNCTION {functions} FROM aia_ingest;
            REVOKE ALL ON {_TABLES} FROM aia_ingest;
          END IF;
          IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'aia_maint') THEN
            GRANT EXECUTE ON FUNCTION {functions} TO aia_maint;
            REVOKE ALL ON {_TABLES} FROM aia_maint;
          END IF;
        END
        $acl$;
    """)


def downgrade() -> None:
    op.execute(f"LOCK TABLE {_TABLES} IN ACCESS EXCLUSIVE MODE")
    for signature in _FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {signature}")
    op.execute(f"REVOKE SELECT, INSERT ON {_TABLES} FROM aia_halt_clear_owner")
    # Rebind tables from early 0046 builds before 0003 removes its generic guard.
    _ensure_audit_guard()
    for table in _AUDIT_TABLES:
        _protect_audit_table(table)
    any_audit_rows = " OR ".join(f"EXISTS (SELECT FROM app.{table})" for table in _AUDIT_TABLES)
    op.execute(f"""
        DO $drop_empty$
        BEGIN
          IF NOT ({any_audit_rows}) THEN
            DROP TABLE {_TABLES};
            DROP FUNCTION {_AUDIT_GUARD};
            DROP SCHEMA {_RETAINED_SCHEMA};
          END IF;
        END
        $drop_empty$;
    """)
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
        REVOKE SELECT (id, kind, pipeline_run_id, status, error_code, attempted_at, created_at,
                       batch_kind), UPDATE (status, error_code)
          ON app.daily_bars_outbox FROM aia_halt_clear_owner
    """)
    op.execute("REVOKE SELECT (id, stats) ON app.pipeline_runs FROM aia_halt_clear_owner")
    op.execute("REVOKE USAGE ON SCHEMA app, ops FROM aia_halt_clear_owner")
