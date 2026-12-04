#!/bin/bash
# 通用发后只读：bash post.sh <TAG> <YYYY-MM-DD>
. /tmp/b1/common.sh; TAG=$1 D=$2
S=$(cat $LOGD/start-$TAG-utc.txt 2>/dev/null || echo '2026-12-01 00:00:00')
echo "now_bj $(date '+%F %T') start_utc=$S"
RO <<SQL
select 'outbox', o.status, coalesce(o.error_code,'-'), r.status, coalesce(r.stats->>'settled','0'), coalesce(r.stats->>'reserved','0'), coalesce(r.stats->>'inserted','-'), coalesce(r.stats->>'missing','-'), coalesce(r.stats->>'suspended','-'),
  coalesce((select string_agg(x||'x'||c,',') from (select x, count(*) c from jsonb_array_elements_text(coalesce(r.stats->'issues','[]')) x group by x) t),'-')
from app.daily_bars_outbox o join app.pipeline_runs r on r.id=o.pipeline_run_id where r.stats->'call_cap'->>'tag'='$TAG' order by o.batch_seq;
select 'cov', count(distinct b.code) from market.daily_bars b join market.securities s on s.code=b.code where b.trade_date='$D' and b.adj_type='none' and s.exchange in ('SH','SZ') and b.source='mairui';
select 'batchrows_by_date', b.trade_date, count(*), count(distinct b.code) from market.daily_bars b where b.source='mairui' and b.fetched_at >= timestamptz '$S+00' group by b.trade_date order by 2;
select 'day_used', coalesce(sum((r.stats->>'settled')::int),0) from app.daily_bars_outbox o join app.pipeline_runs r on r.id=o.pipeline_run_id where r.stats ? 'call_cap' and (o.created_at at time zone 'Asia/Shanghai')::date=(now() at time zone 'Asia/Shanghai')::date;
select 'halted_now', count(*) from app.daily_bars_outbox where status='halted';
SQL
docker exec aia-local-ingest-1 ls /run/aia/state/halt/
