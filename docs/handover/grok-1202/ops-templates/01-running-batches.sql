-- ① 核对批次：在途（pending/running）补采批数量与其 tag、预留数。只读。
-- 判读：在途 0 才能入队新批、重启或同步；reserved 只说明批在推进，不作实发依据（实发以批末 settled 为准）。
select o.status,
       r.stats->'call_cap'->>'tag'                       as tag,
       coalesce((r.stats->>'reserved')::int, 0)          as reserved,
       coalesce((r.stats->>'settled')::int, 0)           as settled,
       to_char(o.created_at   at time zone 'Asia/Shanghai', 'MM-DD HH24:MI:SS') as created_bj,
       to_char(o.attempted_at at time zone 'Asia/Shanghai', 'MM-DD HH24:MI:SS') as attempted_bj
from app.daily_bars_outbox o
join app.pipeline_runs r on r.id = o.pipeline_run_id
where o.kind = 'mairui_daily_bars' and o.status in ('pending', 'running')
order by o.created_at;
