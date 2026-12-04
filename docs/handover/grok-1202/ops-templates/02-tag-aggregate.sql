-- ② 按 tag 跨多次尝试聚合（网络错误后系统同 tag 自动续跑会新增一行）。只读。
-- 用法：-v tag=FM1126-B1
-- 通过条件（全部满足才算本批完成）：
--   last_status=done 且 last_error='-'；前序行全部为 failed 且错误码 network / daily_bars_resume_pending（okfail = nrows-1）；
--   settled = reserved；inserted + suspended = settled；missing = 0；last_issues = 0。
-- 实发数 = settled（已结算账本），不是 reserved。
-- 订正（2026-12-03，1750 维护单）：settled 是已结算的页数，不等于供应商实收数。
--   reserved - settled 是未决预留（发前预留后中断、传输错误或事务未结算），是否实收未知：
--   缺证据记未知并保留原请求记录，不并入实发，也不据此重发。settled 随每页即时写库，并非只在批末。
--   inserted 已含停牌行。页与行是两种单位：settled 数页、inserted 数行，数值相等只是碰巧；
--   「inserted + suspended = settled」不作任何判断（上面通过条件里的这一项按本订正读）。
--   完成判断用：last_status=done、okfail = nrows-1、settled = reserved、missing = 0、last_issues = 0。
--   目标日实际新增以去重库行为准（03-coverage-day.sql：有价 / 核实停牌 / 需另查）。详见 README.md §4.1。
-- 本查询不含「是否写入了其它交易日」的跨日核查；批末通过判断须配合 05-ops-handoff.md 的人工核查。
with x as (
  select o.status, o.error_code, o.created_at, o.attempted_at, o.finished_at, r.stats
  from app.daily_bars_outbox o
  join app.pipeline_runs r on r.id = o.pipeline_run_id
  where r.stats->'call_cap'->>'tag' = :'tag'
), l as (select * from x order by created_at desc limit 1),
a as (
  select count(*) nrows,
         count(*) filter (where status = 'failed' and error_code in ('network', 'daily_bars_resume_pending')) okfail,
         sum(coalesce((stats->>'settled')::int, 0))   settled,
         sum(coalesce((stats->>'reserved')::int, 0))  reserved,
         sum(coalesce((stats->>'inserted')::int, 0))  inserted,
         sum(coalesce((stats->>'suspended')::int, 0)) suspended,
         sum(coalesce((stats->>'missing')::int, 0))   missing,
         min(attempted_at) t0, max(finished_at) t1
  from x)
select l.status as last_status, coalesce(l.error_code, '-') as last_error,
       a.nrows, a.okfail, a.settled, a.reserved, a.inserted, a.suspended, a.missing,
       coalesce(jsonb_array_length(l.stats->'issues'), 0) as last_issues,
       to_char(a.t0 at time zone 'Asia/Shanghai', 'MM-DD HH24:MI:SS') as start_bj,
       to_char(a.t1 at time zone 'Asia/Shanghai', 'MM-DD HH24:MI:SS') as end_bj
from l, a;
