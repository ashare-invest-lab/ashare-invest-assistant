. /tmp/b1/common.sh
RO <<'SQL'
select o.kind, o.status, to_char(o.created_at at time zone 'Asia/Shanghai','HH24:MI:SS'), to_char(o.attempted_at at time zone 'Asia/Shanghai','HH24:MI:SS'), o.pipeline_run_id, r.stats->>'reserved', r.stats->>'settled', r.stats->'call_cap'->>'tag' from app.daily_bars_outbox o left join app.pipeline_runs r on r.id=o.pipeline_run_id order by o.created_at desc limit 4;
SQL
