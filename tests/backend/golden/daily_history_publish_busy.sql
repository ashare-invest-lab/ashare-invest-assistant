\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
WITH locks AS (SELECT * FROM pg_locks WHERE locktype='advisory' AND database=(SELECT oid FROM pg_database WHERE datname=current_database()))
SELECT (SELECT count(*) FROM app.daily_bars_outbox WHERE status IN ('pending','running') OR error_code='daily_bars_resume_pending'),
 (SELECT count(*) FROM market.master_vendor_batches WHERE status IN ('requested','fetched')),
 (SELECT count(*) FROM market.master_runs WHERE finished_at IS NULL AND stats->>'task'='mairui_daily_snapshot'),
 (SELECT count(*) FROM ops.ingest_request_log WHERE status='queued' OR (finished_at IS NULL AND NOT COALESCE((status='dropped' AND requester='ingest' AND dataset='daily_bars' AND endpoint_key='daily_bars.history' AND http_status IS NULL AND symbols_count=1 AND right(dedup_key,9)=':pre_send' AND EXISTS(SELECT FROM app.daily_bars_outbox b WHERE b.id::text=split_part(dedup_key,':',2) AND split_part(dedup_key,':',1)='transport' AND b.source_licence_id=licence_id AND b.status IN ('done','failed') AND b.error_code IS DISTINCT FROM 'daily_bars_resume_pending')),false))),
 (SELECT count(*) FROM locks WHERE objsubid=1 AND classid=((hashtext('ingest:single-egress')::bigint)>>32)::oid AND objid=(hashtext('ingest:single-egress')::bigint & x'ffffffff'::bigint)::oid),
 (SELECT count(*) FROM app.pipeline_runs r WHERE status='running' AND NOT EXISTS (
  SELECT FROM app.daily_bars_outbox o JOIN LATERAL (SELECT action FROM app.daily_bars_halt_clear_freeze WHERE outbox_id=o.id ORDER BY at DESC,id DESC LIMIT 1) f ON true
  WHERE o.pipeline_run_id=r.id AND o.status='failed' AND o.error_code='daily_bars_halt_clear_frozen' AND o.attempted_at IS NULL AND f.action='frozen'));
ROLLBACK;
