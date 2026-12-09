-- G1BF-B0-1209 12-09 下午复跑包（架构师）：B0-6、B0-7、B0-8 原样复用 BATCH0-evidence-ro.sql:353-778 ＋ 新增 B0-9
-- 目的：C25 补采后复跑 B0-6/B0-7/B0-8；B0-9 只读查剩余 5 行「发了无行／结果不明」为何未落库。
-- 依据：cli/G1BF-1209-result@dfd946f7 docs/reviews/G1BF-1209-result.md §7.3 :134-142、§7.4 :148；
--       tmux/G1BF-COUNT-SQL-1209@41330e7c docs/reviews/G1BF-COUNT-SQL-1209.md :13-20（四计数口径）、:29-41（复算 12-08=4、12-09=2）；
--       origin/orch/tmux-direction docs/tmux/DIRECTION.md「12-09 15:34 MST · G1BF 收尾裁定」（剩 5 行不另开补采单）。
-- 事务：每段各自 BEGIN READ ONLY; … ROLLBACK;（一段出错不连累后段）。不另套整包外层事务：外层 BEGIN 会被各段自带的 ROLLBACK 提前结束，
--       外层事务随之失效（后续各段仍由各自的 BEGIN READ ONLY 开启只读事务）；因此「只读」由每段自己的 BEGIN READ ONLY 保证。
-- 输出：计数、日期、证券代码（标识）、状态/原因码、owner 组内序号；不出行情数值、原包正文、用户/licence/DSN。
-- 跑法（本机）：psql -X -v ON_ERROR_STOP=0 -f BATCH0-rerun-1209pm.sql   （连接参数用本机既有只读角色配置，命令行不写密码或 DSN 明文）
\pset pager off
SET statement_timeout = '120s';
SET datestyle = 'ISO, YMD';  -- 固定 date::text 为 YYYY-MM-DD（与四计数 SQL 的关联写法一致）

\echo ===== B0-6 全市场 done/200 但无终值落行 =====
-- ============================================================================
-- B0-6 全市场「done/200 但没有终值落行」计数（G1 四计数「发了但无行」的全市场口径；12-08、12-09 分日）
-- 背景：编排者 12-09 10:30（origin/orch/tmux-direction docs/tmux/DIRECTION.md 末节）：688981 两天各有 1 次 daily_bars.history done/200，均未落行；补采预览 protected=2、prior_reservation。
-- 出处：
--   请求日志 ops.ingest_request_log db/tables/ops.py:12-33（status :23、http_status :24、endpoint_key :20、dedup_key :22）
--   done 写入 ingest/daily_bars_consumer.py:375-382（传输分类 ok → done；发生在解析入库之前）
--   dedup_key 段位 ingest/daily_bars_consumer.py:326-327（3=code 4=start 5=end）
--   终值口径：none 行且 fetched_at ≥ 当日北京 17:10（marketdata/daily_finality.py:12,26-30；daily_bars 无 is_final 列 db/tables/market.py:366-392）
-- 能判别什么：全市场有多少「证券×交易日」请求成功（done 且 HTTP 200）却没有终值日线行；其中 688981 单列计数。
-- 结果解读：
--   n_done200_no_final 大 → 「发了无行」是全市场现象，偏入库/解析段；小且只含 688981 → 个股特例。
--   n_done200_no_final_suspended 单列：停牌行不算「发了无行」。
--   注意：done 只证明收到响应，不证明响应里有当日数据（空响应也可能 done）→ 原因待本机输出验证。
-- ============================================================================
BEGIN READ ONLY;
WITH d AS (SELECT DATE '2026-12-08' AS td UNION ALL SELECT DATE '2026-12-09'),
req AS (
  SELECT split_part(l.dedup_key, ':', 3) AS code,
         CASE WHEN split_part(l.dedup_key, ':', 4) ~ '^\d{4}-\d{2}-\d{2}$'
                   AND pg_input_is_valid(split_part(l.dedup_key, ':', 4), 'date')
              THEN split_part(l.dedup_key, ':', 4)::date END AS k_start,
         CASE WHEN split_part(l.dedup_key, ':', 5) ~ '^\d{4}-\d{2}-\d{2}$'
                   AND pg_input_is_valid(split_part(l.dedup_key, ':', 5), 'date')
              THEN split_part(l.dedup_key, ':', 5)::date END AS k_end
  FROM ops.ingest_request_log l
  WHERE l.endpoint_key = 'daily_bars.history'
    AND split_part(l.dedup_key, ':', 1) = 'transport'
    AND l.status = 'done' AND l.http_status = 200
    AND l.requested_at >= TIMESTAMPTZ '2026-12-08 00:00+08'
),
cells AS (
  SELECT DISTINCT d.td, r.code
  FROM d JOIN req r ON r.k_start <= d.td AND d.td <= r.k_end
),
bars AS (
  SELECT d.td, b.code,
         bool_or(b.is_suspended IS TRUE) AS susp_row,
         bool_or(b.adj_type = 'none'
                 AND b.fetched_at >= ((d.td + time '17:10')::timestamp AT TIME ZONE 'Asia/Shanghai')) AS final_row,
         bool_or(b.adj_type = 'none'
                 AND b.fetched_at < ((d.td + time '17:10')::timestamp AT TIME ZONE 'Asia/Shanghai')) AS early_none_row
  FROM d JOIN market.daily_bars b ON b.trade_date = d.td
  GROUP BY d.td, b.code
)
SELECT 'B0-6' AS seg, d.td,
       count(c.code) AS n_done200_cells,
       count(c.code) FILTER (WHERE coalesce(b.final_row, false)) AS n_done200_final,
       count(c.code) FILTER (WHERE NOT coalesce(b.final_row, false)) AS n_done200_no_final,
       count(c.code) FILTER (WHERE NOT coalesce(b.final_row, false) AND coalesce(b.susp_row, false)) AS n_done200_no_final_suspended,
       count(c.code) FILTER (WHERE NOT coalesce(b.final_row, false) AND coalesce(b.early_none_row, false)) AS n_done200_no_final_but_early_none,
       count(c.code) FILTER (WHERE NOT coalesce(b.final_row, false) AND c.code = '688981.SH') AS n_done200_no_final_688981
FROM d
LEFT JOIN cells c ON c.td = d.td
LEFT JOIN bars b ON b.td = c.td AND b.code = c.code
GROUP BY d.td
ORDER BY d.td;
ROLLBACK;


\echo ===== B0-7 保留证据按来源分组 =====
-- ============================================================================
-- B0-7 按「保留来源」分组计数：补采预览 protected / limit_issue=daily_bars_prior_reservation 来自哪张表哪列
-- 出处（main @e2fc16e4）：
--   预览输出 protected= cli/daily_bars_multiday.py:79；Schedule.protected 字段 ingest/daily_bars_multiday.py:170
--   skipped 累加 ingest/daily_bars_multiday.py:267-283（excluded = protected(...)；missing 中在 excluded 里的计入 skipped）→ :301 作为 protected 返回
--   limit_issue：ingest/daily_bars_multiday.py:296-300（cells 有而 pages=0：uncertain → daily_bars_unverified_attempt，否则 daily_bars_prior_reservation）
--   protected() 函数 ingest/daily_bars_multiday.py:449-486 → 调 marketdata/daily_bars_recovery.py:150 prior_attempts
--   prior_attempts 读：app.daily_bars_outbox（db/tables/daily_bars.py:21-46；attempted_at :37、trade_date :28、window_trading_days :30）
--                     关联 app.pipeline_runs.stats（db/tables/realtime.py:295-309；stats :305 jsonb；外键 outbox.pipeline_run_id :25）
--                     stats 键 "plan"（页列表 [code,start,end]）、"reserved"、"settled"（recovery.py:171-173,192-209）
--   → protected / prior_reservation 不是独立表列，是由 outbox.attempted_at 或 pipeline_runs.stats 的 reserved/settled/plan 计算出的排除集。
-- 能判别什么：12-08、12-09 覆盖到的出箱项里，保留证据分别来自哪种来源（attempted_at / stats.reserved / stats.settled），以及 plan[:reserved] 覆盖该日的页数（全市场、688981 单列）。
-- 结果解读（待本机输出验证）：
--   若 688981 被 plan[:reserved] 覆盖 → 预留机制把它当「已尝试」排除，补采不会再发；与「done/200 未落行」叠加即「发了无行且被保留」。
--   若无覆盖 → protected=2 来自其他来源（legacy 范围或 503/empty 复核分支，multiday.py:455-470），另查。
-- 局限：SQL 只复算 prior_attempts 的主路径（stats.plan[:reserved]），legacy 分支（recovery.py:195-200）与 cleared-listed 校验（multiday.py:475-485）未复算 → 未验证。
--   跨用户：本段不按预览用户过滤（避免输出用户标识），出箱数可能多于该次预览的 protected=2；对不上时以预览用户范围为准（未验证）。
-- 隐私：不输出 code、user_id、licence。
-- ============================================================================
BEGIN READ ONLY;
WITH d AS (SELECT DATE '2026-12-08' AS td UNION ALL SELECT DATE '2026-12-09'),
later AS (
  SELECT o.id, d.td,
         (SELECT count(*) FROM market.trading_calendar tc
           WHERE tc.is_open AND tc.date > d.td AND tc.date <= o.trade_date) AS later_sessions
  FROM d CROSS JOIN app.daily_bars_outbox o
),
ob AS (
  SELECT lt.td, o.id, o.attempted_at, pr.stats,
         pr.stats -> 'plan' AS plan,
         CASE WHEN jsonb_typeof(pr.stats -> 'reserved') = 'number'
                   AND (pr.stats ->> 'reserved') ~ '^\d+$' THEN (pr.stats ->> 'reserved')::numeric END AS reserved,
         CASE WHEN jsonb_typeof(pr.stats -> 'settled') = 'number'
                   AND (pr.stats ->> 'settled') ~ '^\d+$' THEN (pr.stats ->> 'settled')::numeric END AS settled,
         CASE WHEN jsonb_typeof(pr.stats -> 'plan') = 'array' THEN jsonb_array_length(pr.stats -> 'plan') END AS plan_len
  FROM later lt
  JOIN app.daily_bars_outbox o ON o.id = lt.id
  JOIN app.pipeline_runs pr ON pr.id = o.pipeline_run_id
  WHERE (o.trade_date = lt.td
         OR (o.trade_date > lt.td AND o.window_trading_days > 1 AND o.window_trading_days > lt.later_sessions))
),
pages AS (
  SELECT ob.td, ob.id, x.ord, x.pg
  FROM ob
  CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(ob.plan) = 'array' THEN ob.plan ELSE '[]'::jsonb END)
       WITH ORDINALITY AS x(pg, ord)
  WHERE ob.reserved > 0 AND ob.reserved <= ob.plan_len
    AND (ob.settled IS NULL OR ob.settled <= ob.reserved)
    AND x.ord <= ob.reserved
),
cov AS (
  SELECT p.td, p.id,
         CASE WHEN jsonb_typeof(p.pg) = 'array' THEN
           CASE WHEN jsonb_array_length(p.pg) = 3 THEN
             CASE WHEN (p.pg ->> 1) ~ '^\d{4}-\d{2}-\d{2}$' AND pg_input_is_valid(p.pg ->> 1, 'date')
                   AND (p.pg ->> 2) ~ '^\d{4}-\d{2}-\d{2}$' AND pg_input_is_valid(p.pg ->> 2, 'date')
                  THEN (p.pg ->> 1)::date <= p.td AND p.td <= (p.pg ->> 2)::date
                  ELSE false END
           ELSE false END
         ELSE false END AS covers_day,
         (p.pg ->> 0) = '688981.SH' AS is_688981
  FROM pages p
)
SELECT 'B0-7' AS seg, ob.td,
       CASE
         WHEN ob.reserved IS NULL AND (ob.stats ? 'reserved' OR ob.stats ? 'plan') THEN 'ledger_invalid_unverified'
         WHEN ob.reserved IS NOT NULL AND NOT (ob.reserved > 0 AND ob.reserved <= ob.plan_len
                                               AND (ob.settled IS NULL OR ob.settled <= ob.reserved)) THEN 'ledger_invalid_unverified'
         WHEN ob.attempted_at IS NOT NULL AND ob.reserved > 0 THEN 'attempted_at+stats.reserved'
         WHEN ob.attempted_at IS NOT NULL THEN 'outbox.attempted_at'
         WHEN ob.reserved > 0 THEN 'stats.reserved'
         ELSE 'no_reservation_evidence'
       END AS reservation_source,
       count(DISTINCT ob.id) AS n_outbox_items,
       count(cv.*) FILTER (WHERE cv.covers_day) AS n_reserved_pages_cover_day,
       count(cv.*) FILTER (WHERE cv.covers_day AND cv.is_688981) AS n_reserved_pages_cover_day_688981
FROM ob LEFT JOIN cov cv ON cv.id = ob.id AND cv.td = ob.td
GROUP BY ob.td, 3
ORDER BY ob.td, 3;
ROLLBACK;

\echo ===== B0-8 覆盖 688981 的保留页按起止日分组 =====
-- ============================================================================
-- B0-8 区分 DU-1 假设 A / B：覆盖 688981 的保留页，按页起止日、页型（当日/跨日）、来源路径（主路径/legacy）分组计数
-- 基线：main @647f1922。B0-8 引用的后端文件中，仅 ingest/daily_bars.py 与 e2fc16e4 有差异（import 折行），KIND :72、SH_SZ_CODE :75 行号未变；其余引用文件 diff 为空。路径相对 src/backend/app/。
-- 列出处（错题本 #15）：
--   app.daily_bars_outbox：db/tables/daily_bars.py:21-45 —— id :24、pipeline_run_id :25、idempotency_key :26、kind :27、trade_date :28、
--     user_id :29、window_trading_days :30、batch_kind :31、batch_seq :32、status :36、attempted_at :37、finished_at :39、error_code :40
--   app.pipeline_runs：db/tables/realtime.py:295-305 —— id :298、kind（ITEMS 中 label 为 run_kind）:299、run_date :300、step :301、stats :305
--   ops.ingest_request_log：db/tables/ops.py:12-33 —— requested_at :16、endpoint_key :20、dedup_key :22、status :23、http_status :24
--   market.trading_calendar：db/tables/market.py:355-359 —— date :358、is_open :359
-- 保留逻辑出处：
--   prior_attempts marketdata/daily_bars_recovery.py:150-232：候选出箱 :165-189（trade_date=day 或更晚的多日窗；attempted_at/stats.reserved/stats.settled 任一非空）
--     legacy 分支 :195-200（plan、reserved、settled 全空 → legacy_attempt_scope）；主路径 :202-231（plan[:reserved]，页 [code,start,end] :209-216）
--   legacy_attempt_scope :125-147（出箱 status=done、error_code 空、attempted_at/finished_at 非空、kind=mairui_daily_bars（ingest/daily_bars.py:72）、
--     batch_kind=backfill、window=1、batch_seq=0、step=daily_bars.fetch、run_kind=daily_batch、run_date=trade_date、stats.user_id=user_id、
--     stats 不含 plan/remaining/reserved/settled/universe/call_cap/recovery/auto_gapfill；codes_filter 为有序去重沪深码列表；
--     idempotency_key = user:trade_date:1:backfill:0:codes=<sha256 前 16 位>，codes_key 见 marketdata/daily_bars_outbox.py:35-37）
--   dedup_key 段位 ingest/daily_bars_consumer.py:325-327（2=item_id 3=code 4=start 5=end）；done/200 写入 :375-382
-- 页型：same_day＝页起止均为 td；cross_day_earlier_start＝页起点 < td ≤ 页止点；other＝其他（含坏日期）。
-- 同一出箱项＋同一页在两个 td 可各出现一次（按 td 分组）。页计数按（出箱项, 页序号）计；同一代码被多个出箱项保留会重复计。
-- done/200 匹配：ops.ingest_request_log 中 endpoint_key='daily_bars.history'、status='done'、http_status=200、dedup 第 3 段=688981.SH、
--   第 4/5 段＝页起止日。另给「同一出箱项」匹配（dedup 第 2 段 = 出箱 id，daily_market_close.py:186 中比较的两个值均为出箱 id）。
-- legacy 页无起止：legacy 要求 window=1，覆盖日＝出箱 trade_date（legacy 范围是代码列表，recovery.py:140-147）→ 页起止＝出箱 trade_date。
-- 坏日期防御：沿用 B0-7 分层 CASE（先判类型/正则/pg_input_is_valid，再转 date）。
-- 隐私：只出计数、日期、分类标签、owner 组内序号（dense_rank，不是用户值）；不出 id/UUID/用户/licence。
-- owner 分列（B0-8-R2 第 2 条）：后端按 owner 先限定（recovery.py:177）；本段不知补采预览的 owner，故按出箱 user_id 分组，
--   每个 (td, owner_seq) 单独计数；同一出箱项匹配（k_item = 出箱 id）天然限定 owner；同跨度匹配可能命中其他 owner 的日志，判读以 same_outbox 列为准。
-- 无效账本（B0-8-R2 第 5/6 条）：item_class 按后端顺序分类每个候选出箱（recovery.py:192-226）：
--   plan/reserved/settled 全空 → legacy_valid / legacy_invalid（legacy_attempt_scope :125-147 全套条件）；
--   否则主路径头条件不合或已保留前缀内任一页坏（含其他股票的页）→ main_invalid，否则 main_valid。
--   任一无效 → 该 owner/日 后端返回 None（uncertain），owner_ledger_state = owner_uncertain_backend_returns_none。
--   每个 (td, owner) 固定另出一行 row_kind=owner_state（UNION ALL，不依赖是否有 688981 页）；pages_kept 剔除无效出箱项的页，
--   故无效账本中格式正确的 688981 页不计入保留页/done200 计数（与后端整体返回 None 一致）。
--   跳过条件按原始 JSON 模拟 Python 真值（recovery.py:193-194）：reserved/settled 为缺失、JSON null、数值 0、空串、false、空数组、空对象 → 假；
--   负数、非空字符串等 → 真（随后账本校验拒绝，计为 main_invalid）。
--   覆盖 td 的页型（后端 first ≤ day ≤ last，recovery.py:227）：same_day、cross_day_earlier_start（起点 < td）、cross_day_later_end（起点 = td < 止点）；
--   other＝不覆盖 td。owner_state 行的 n_reserved_pages_688981 只计覆盖 td 的页（同样条件），与页型口径一致。
--   pages_kept 还剔除「同 owner/日 另有无效出箱项」的页：后端此时对该 owner/日 整体返回 None（recovery.py:195-226）。
--   未尝试且 reserved/settled 为空的出箱不进候选（ob 的 WHERE 同 recovery.py:184-188）。
-- exempt_settled（recovery.py:227-231）仅在 batch.recheck_settled_empty/503 开启时生效（multiday.py:459-471）；本段不模拟豁免，
--   G1 任务卡 tasks/G1-BACKFILL-1208-1209.md:58,85 明确不用这两项，cli/daily_bars_multiday.py:35-45 须显式传参；deploy/ 配置零命中，实际运行参数未验证。
--   若补采开启了这两个开关，豁免的当日单页会被多计入保留页。
-- 日期格式：本段页日期只认 YYYY-MM-DD；后端 date.fromisoformat 还接受紧凑格式和 ISO 周日期（recovery.py:216-220），
--   这类页在本段会被计为 main_invalid，偏保守。
-- 判读（错题本 #11）：见 BATCH0-evidence-ro.md「B0-8 判读对照」与 ROOT.md「DU-1 根因判定（批 0 输出）」末尾追加。
-- ============================================================================
BEGIN READ ONLY;
WITH d AS (SELECT DATE '2026-12-08' AS td UNION ALL SELECT DATE '2026-12-09'),
later AS (
  SELECT o.id, d.td,
         (SELECT count(*) FROM market.trading_calendar tc
           WHERE tc.is_open AND tc.date > d.td AND tc.date <= o.trade_date) AS later_sessions
  FROM d CROSS JOIN app.daily_bars_outbox o
),
ob AS (
  SELECT lt.td, o.id, o.trade_date, o.window_trading_days, o.attempted_at, o.finished_at,
         o.status AS ob_status, o.error_code, o.kind AS ob_kind, o.batch_kind, o.batch_seq,
         o.idempotency_key, o.user_id,
         pr.stats, pr.kind AS run_kind, pr.step, pr.run_date,
         pr.stats -> 'plan' AS plan,
         CASE WHEN jsonb_typeof(pr.stats -> 'reserved') = 'number' THEN
           CASE WHEN (pr.stats ->> 'reserved') ~ '^\d+$' THEN (pr.stats ->> 'reserved')::numeric END
         END AS reserved,
         CASE WHEN jsonb_typeof(pr.stats -> 'settled') = 'number' THEN
           CASE WHEN (pr.stats ->> 'settled') ~ '^\d+$' THEN (pr.stats ->> 'settled')::numeric END
         END AS settled,
         CASE WHEN jsonb_typeof(pr.stats -> 'plan') = 'array' THEN jsonb_array_length(pr.stats -> 'plan') END AS plan_len
  FROM later lt
  JOIN app.daily_bars_outbox o ON o.id = lt.id
  JOIN app.pipeline_runs pr ON pr.id = o.pipeline_run_id
  WHERE (o.trade_date = lt.td
         OR (o.trade_date > lt.td AND o.window_trading_days > 1 AND o.window_trading_days > lt.later_sessions))
    AND (o.attempted_at IS NOT NULL
         OR (pr.stats ->> 'reserved') IS NOT NULL
         OR (pr.stats ->> 'settled') IS NOT NULL)
),
main_pages AS (
  SELECT ob.td, ob.id, x.ord, ob.trade_date AS ob_trade_date, ob.window_trading_days, ob.user_id AS ob_user,
         CASE WHEN jsonb_typeof(x.pg) = 'array' THEN
           CASE WHEN jsonb_array_length(x.pg) = 3 THEN
             CASE WHEN jsonb_typeof(x.pg -> 0) = 'string' AND jsonb_typeof(x.pg -> 1) = 'string'
                       AND jsonb_typeof(x.pg -> 2) = 'string'
                       AND (x.pg ->> 0) <> '' AND (x.pg ->> 1) <> '' AND (x.pg ->> 2) <> ''
                  THEN x.pg ->> 0 END
           END
         END AS p_code,
         CASE WHEN jsonb_typeof(x.pg) = 'array' THEN
           CASE WHEN jsonb_array_length(x.pg) = 3 THEN
             CASE WHEN (x.pg ->> 1) ~ '^\d{4}-\d{2}-\d{2}$' AND pg_input_is_valid(x.pg ->> 1, 'date')
                  THEN (x.pg ->> 1)::date END
           END
         END AS p_start,
         CASE WHEN jsonb_typeof(x.pg) = 'array' THEN
           CASE WHEN jsonb_array_length(x.pg) = 3 THEN
             CASE WHEN (x.pg ->> 2) ~ '^\d{4}-\d{2}-\d{2}$' AND pg_input_is_valid(x.pg ->> 2, 'date')
                  THEN (x.pg ->> 2)::date END
           END
         END AS p_end
  FROM ob
  CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(ob.plan) = 'array' THEN ob.plan ELSE '[]'::jsonb END)
       WITH ORDINALITY AS x(pg, ord)
  WHERE ob.reserved > 0 AND ob.reserved <= ob.plan_len
    AND ((ob.stats -> 'settled') IS NULL OR jsonb_typeof(ob.stats -> 'settled') = 'null'
         OR (ob.settled IS NOT NULL AND ob.settled <= ob.reserved))
    AND x.ord <= ob.reserved
),
legacy_items AS (
  SELECT ob.td, ob.id, ob.trade_date, ob.idempotency_key, ob.user_id, ob.stats,
         CASE WHEN jsonb_typeof(ob.stats -> 'codes_filter') = 'array' THEN ob.stats -> 'codes_filter' END AS cf
  FROM ob
  WHERE (ob.stats ->> 'plan') IS NULL AND (ob.stats ->> 'reserved') IS NULL AND (ob.stats ->> 'settled') IS NULL
    AND ob.ob_status = 'done' AND ob.error_code IS NULL
    AND ob.attempted_at IS NOT NULL AND ob.finished_at IS NOT NULL
    AND ob.ob_kind = 'mairui_daily_bars' AND ob.batch_kind = 'backfill'
    AND ob.window_trading_days = 1 AND ob.batch_seq = 0
    AND ob.step = 'daily_bars.fetch' AND ob.run_kind = 'daily_batch'
    AND ob.run_date = ob.trade_date
    AND jsonb_typeof(ob.stats) = 'object'
    AND (ob.stats ->> 'user_id') = ob.user_id::text
    AND jsonb_typeof(ob.stats -> 'window_trading_days') = 'number'
    AND (ob.stats ->> 'window_trading_days') = '1'
    AND NOT (ob.stats ?| ARRAY['plan','remaining','reserved','settled','universe','call_cap','recovery','auto_gapfill'])
),
legacy_pages AS (
  SELECT li.td, li.id, li.trade_date AS p_start, li.trade_date AS p_end, li.user_id AS ob_user
  FROM legacy_items li
  WHERE li.cf IS NOT NULL
    AND EXISTS (SELECT 1 FROM jsonb_array_elements(li.cf) e(v)
                WHERE jsonb_typeof(e.v) = 'string' AND e.v #>> '{}' = '688981.SH')
    AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(li.cf) e(v)
                    WHERE jsonb_typeof(e.v) <> 'string' OR (e.v #>> '{}') !~ '^\d{6}\.(SH|SZ)$')
    AND jsonb_typeof(li.stats -> 'codes') = 'number'
    AND (li.stats ->> 'codes') = jsonb_array_length(li.cf)::text
    AND (SELECT count(*) = count(DISTINCT e.v #>> '{}')
                AND bool_and(e.ord = 1 OR (prev.v COLLATE "C") <= ((e.v #>> '{}') COLLATE "C"))
         FROM jsonb_array_elements(li.cf) WITH ORDINALITY AS e(v, ord)
         LEFT JOIN LATERAL (SELECT p2.v #>> '{}' AS v FROM jsonb_array_elements(li.cf) WITH ORDINALITY AS p2(v, ord)
                            WHERE p2.ord = e.ord - 1) prev ON true)
    AND li.idempotency_key = li.user_id::text || ':' || to_char(li.trade_date, 'YYYY-MM-DD') || ':1:backfill:0:codes='
        || left(encode(sha256(convert_to(
             (SELECT string_agg(e.v #>> '{}', ',' ORDER BY e.ord)
                FROM jsonb_array_elements(li.cf) WITH ORDINALITY AS e(v, ord)), 'UTF8')), 'hex'), 16)
),
legacy_ok AS (
  SELECT li.td, li.id FROM legacy_items li
  WHERE li.cf IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(li.cf) e(v)
                    WHERE jsonb_typeof(e.v) <> 'string' OR (e.v #>> '{}') !~ '^\d{6}\.(SH|SZ)$')
    AND jsonb_typeof(li.stats -> 'codes') = 'number'
    AND (li.stats ->> 'codes') = jsonb_array_length(li.cf)::text
    AND (SELECT count(*) = count(DISTINCT e.v #>> '{}')
                AND bool_and(e.ord = 1 OR (prev.v COLLATE "C") <= ((e.v #>> '{}') COLLATE "C"))
         FROM jsonb_array_elements(li.cf) WITH ORDINALITY AS e(v, ord)
         LEFT JOIN LATERAL (SELECT p2.v #>> '{}' AS v FROM jsonb_array_elements(li.cf) WITH ORDINALITY AS p2(v, ord)
                            WHERE p2.ord = e.ord - 1) prev ON true)
    AND li.idempotency_key = li.user_id::text || ':' || to_char(li.trade_date, 'YYYY-MM-DD') || ':1:backfill:0:codes='
        || left(encode(sha256(convert_to(
             (SELECT string_agg(e.v #>> '{}', ',' ORDER BY e.ord)
                FROM jsonb_array_elements(li.cf) WITH ORDINALITY AS e(v, ord)), 'UTF8')), 'hex'), 16)
),
main_head_ok AS (
  SELECT ob.td, ob.id FROM ob
  WHERE jsonb_typeof(ob.plan) = 'array'
    AND ob.reserved > 0 AND ob.reserved <= ob.plan_len
    AND ((ob.stats -> 'settled') IS NULL OR jsonb_typeof(ob.stats -> 'settled') = 'null'
         OR (ob.settled IS NOT NULL AND ob.settled <= ob.reserved))
),
main_bad_page AS (
  SELECT DISTINCT mp.td, mp.id FROM main_pages mp
  WHERE NOT coalesce(mp.p_code IS NOT NULL AND mp.p_start IS NOT NULL AND mp.p_end IS NOT NULL
         AND mp.p_start <= mp.p_end AND mp.p_end <= mp.ob_trade_date
         AND (coalesce(mp.window_trading_days, 1) > 1
              OR (mp.p_start = mp.ob_trade_date AND mp.p_end = mp.ob_trade_date)), false)
),
item_class AS (
  SELECT ob.td, ob.id, ob.user_id AS ob_user,
         CASE
           WHEN (ob.stats ->> 'plan') IS NULL AND (ob.stats ->> 'reserved') IS NULL
                AND (ob.stats ->> 'settled') IS NULL THEN
             CASE WHEN EXISTS (SELECT 1 FROM legacy_ok lo WHERE lo.id = ob.id AND lo.td = ob.td)
                  THEN 'legacy_valid' ELSE 'legacy_invalid' END
           WHEN EXISTS (SELECT 1 FROM main_head_ok mh WHERE mh.id = ob.id AND mh.td = ob.td)
                AND NOT EXISTS (SELECT 1 FROM main_bad_page mb WHERE mb.id = ob.id AND mb.td = ob.td)
             THEN 'main_valid'
           ELSE 'main_invalid'
         END AS cls
  FROM ob
  WHERE ob.attempted_at IS NOT NULL
     OR (CASE jsonb_typeof(ob.stats -> 'reserved')
           WHEN 'number' THEN (ob.stats ->> 'reserved')::numeric <> 0
           WHEN 'string' THEN (ob.stats ->> 'reserved') <> ''
           WHEN 'boolean' THEN (ob.stats ->> 'reserved') = 'true'
           WHEN 'array' THEN jsonb_array_length(ob.stats -> 'reserved') > 0
           WHEN 'object' THEN (ob.stats -> 'reserved') <> '{}'::jsonb
           ELSE false END)
     OR (CASE jsonb_typeof(ob.stats -> 'settled')
           WHEN 'number' THEN (ob.stats ->> 'settled')::numeric <> 0
           WHEN 'string' THEN (ob.stats ->> 'settled') <> ''
           WHEN 'boolean' THEN (ob.stats ->> 'settled') = 'true'
           WHEN 'array' THEN jsonb_array_length(ob.stats -> 'settled') > 0
           WHEN 'object' THEN (ob.stats -> 'settled') <> '{}'::jsonb
           ELSE false END)
),
owner_state AS (
  SELECT d.td, ic.ob_user,
         dense_rank() OVER (PARTITION BY d.td ORDER BY ic.ob_user::text) AS owner_seq,
         bool_or(ic.cls IN ('main_invalid', 'legacy_invalid')) AS owner_invalid
  FROM d JOIN item_class ic ON ic.td = d.td
  GROUP BY d.td, ic.ob_user
),
pages AS (
  SELECT mp.td, 'main_plan_reserved' AS source_path, mp.p_start, mp.p_end, mp.id, mp.ob_user
  FROM main_pages mp
  WHERE mp.p_code = '688981.SH'
    AND mp.p_start <= mp.p_end AND mp.p_end <= mp.ob_trade_date
    AND (coalesce(mp.window_trading_days, 1) > 1
         OR (mp.p_start = mp.ob_trade_date AND mp.p_end = mp.ob_trade_date))
  UNION ALL
  SELECT lp.td, 'legacy_codes_filter', lp.p_start, lp.p_end, lp.id, lp.ob_user
  FROM legacy_pages lp
),
pages_kept AS (
  SELECT p.* FROM pages p
  WHERE EXISTS (SELECT 1 FROM item_class ic WHERE ic.td = p.td AND ic.id = p.id
                AND ic.cls IN ('main_valid', 'legacy_valid'))
    AND NOT EXISTS (SELECT 1 FROM item_class ic2 WHERE ic2.td = p.td AND ic2.ob_user = p.ob_user
                    AND ic2.cls IN ('main_invalid', 'legacy_invalid'))
),
done200 AS (
  SELECT split_part(l.dedup_key, ':', 2) AS k_item,
         CASE WHEN split_part(l.dedup_key, ':', 4) ~ '^\d{4}-\d{2}-\d{2}$'
                   AND pg_input_is_valid(split_part(l.dedup_key, ':', 4), 'date')
              THEN split_part(l.dedup_key, ':', 4)::date END AS k_start,
         CASE WHEN split_part(l.dedup_key, ':', 5) ~ '^\d{4}-\d{2}-\d{2}$'
                   AND pg_input_is_valid(split_part(l.dedup_key, ':', 5), 'date')
              THEN split_part(l.dedup_key, ':', 5)::date END AS k_end,
         (l.requested_at AT TIME ZONE 'Asia/Shanghai')::date AS req_day
  FROM ops.ingest_request_log l
  WHERE l.endpoint_key = 'daily_bars.history'
    AND split_part(l.dedup_key, ':', 1) = 'transport'
    AND split_part(l.dedup_key, ':', 3) = '688981.SH'
    AND l.status = 'done' AND l.http_status = 200
)
SELECT * FROM (
SELECT 'B0-8' AS seg, 'page' AS row_kind, p.td,
       p.source_path,
       p.p_start AS page_start, p.p_end AS page_end,
       CASE
         WHEN p.p_start = p.td AND p.p_end = p.td THEN 'same_day'
         WHEN p.p_start < p.td AND p.td <= p.p_end THEN 'cross_day_earlier_start'
         WHEN p.p_start = p.td AND p.td < p.p_end THEN 'cross_day_later_end'
         ELSE 'other'
       END AS span_kind,
       os.owner_seq,
       count(*) AS n_reserved_pages_688981,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM done200 r
                                      WHERE r.k_start = p.p_start AND r.k_end = p.p_end)) AS n_with_done200_same_span,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM done200 r
                                      WHERE r.k_start = p.p_start AND r.k_end = p.p_end
                                        AND r.req_day = p.td)) AS n_with_done200_same_span_req_on_td,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM done200 r
                                      WHERE r.k_item = p.id::text
                                        AND r.k_start = p.p_start AND r.k_end = p.p_end)) AS n_with_done200_same_outbox,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM done200 r
                                      WHERE r.k_item = p.id::text
                                        AND r.k_start = p.p_start AND r.k_end = p.p_end
                                        AND r.req_day = p.td)) AS n_with_done200_same_outbox_req_on_td,
       NULL::bigint AS n_main_valid_items, NULL::bigint AS n_main_invalid_items,
       NULL::bigint AS n_legacy_valid_items, NULL::bigint AS n_legacy_invalid_items,
       NULL::text AS owner_ledger_state
FROM pages_kept p
JOIN owner_state os ON os.td = p.td AND os.ob_user = p.ob_user
WHERE p.p_start IS NULL OR p.p_end IS NULL OR (p.p_start <= p.td AND p.td <= p.p_end)
GROUP BY p.td, p.source_path, p.p_start, p.p_end, os.owner_seq
UNION ALL
SELECT 'B0-8', 'owner_state', os.td, '-', NULL::date, NULL::date, '-', os.owner_seq,
       (SELECT count(*) FROM pages_kept p WHERE p.td = os.td AND p.ob_user = os.ob_user
          AND p.p_start <= p.td AND p.td <= p.p_end),
       NULL, NULL, NULL, NULL,
       (SELECT count(*) FROM item_class ic WHERE ic.td = os.td AND ic.ob_user = os.ob_user AND ic.cls = 'main_valid'),
       (SELECT count(*) FROM item_class ic WHERE ic.td = os.td AND ic.ob_user = os.ob_user AND ic.cls = 'main_invalid'),
       (SELECT count(*) FROM item_class ic WHERE ic.td = os.td AND ic.ob_user = os.ob_user AND ic.cls = 'legacy_valid'),
       (SELECT count(*) FROM item_class ic WHERE ic.td = os.td AND ic.ob_user = os.ob_user AND ic.cls = 'legacy_invalid'),
       CASE WHEN os.owner_invalid THEN 'owner_uncertain_backend_returns_none' ELSE 'owner_ledger_ok' END
FROM owner_state os
) u
ORDER BY td, owner_seq, row_kind DESC, source_path, page_start, page_end;
ROLLBACK;

\echo ===== B0-9 剩余 5 行「发了无行／结果不明」未落库原因（逐行只读取证） =====
-- ============================================================================
-- B0-9 针对 G1BF 补采后剩余的 5 行「发了无行／结果不明」（结果报告 §7.3 :141；四计数复算 docs/reviews/G1BF-COUNT-SQL-1209.md :31-34）
-- 目标行定义（与四计数 SQL tmux/G1BF-COUNT-SQL-1209@41330e7c docs/tmux/ops/G1BF-1209/g1bf-fourcount.sql 同口径，逐字沿用其 pool/missing/req/susp）：
--   上市池 pool：stock、(list_date 非空或有上市状态历史)、exchange = 代码右二码、上市日 ≤ td、退市日 > td、as-of 上市状态 = listed
--   缺行 missing：池内当日无 adj_type='none' 行
--   出站 req：dedup_key 以 'transport:' 开头，第 3 段＝码，第 4 段（请求起始日）＝td
--   发了无行：有出站且任一 status='done' AND http_status=200 AND mairui_code <> 'uncertain_network_result'
--   结果不明：有出站但不满足上条
--   北交所「未发」1 行（范围外）不在 5 行内，不取。
-- 代码基线：origin/main @224faf3f，路径相对 src/backend/app/。
-- 列出处（错题本 #15）：
--   market.securities db/tables/market.py:67-94 —— code :70、type :71、exchange :73、list_date :75、listing_status :76、delist_date :79
--   market.security_listing_status_history db/tables/market.py:252-262 —— code :255、listing_status :256、valid_from :257、valid_until :258
--   market.trading_calendar db/tables/market.py:355-359 —— date :358、is_open :359
--   market.daily_bars db/tables/market.py:366-391 —— code :369、trade_date :370、adj_type :371、is_suspended :379、source :380、fetched_at :382
--   market.quotes_snapshot db/tables/market.py:449-478 —— code :451、ts :452、is_suspended :463
--   ops.ingest_request_log db/tables/ops.py:12-33 —— id :15、requested_at :16、endpoint_key :20、dedup_key :22、status :23、http_status :24、mairui_code :25
--   app.daily_bars_outbox db/tables/daily_bars.py:21-51 —— id :24、pipeline_run_id :25、trade_date :28、window_trading_days :30、status :36、attempted_at :37、error_code :40
--   app.pipeline_runs db/tables/realtime.py:295-310 —— id :298、status :302、stats :305、error :306
--   market.raw_payloads db/tables/market.py:948-969 —— request_id :958（北交所日线 cli/daily_bars_bj.py:355-367 写入原包但未填 request_id；沪深日线路径未写入原包）→ n_raw_payload=0 只说明「无按流水 id 关联的原包」，不能说明响应为空
-- 机制出处：
--   dedup_key ＝ transport:{出箱 id}:{code}:{start}:{end}:{attempt}，ingest/daily_bars_consumer.py:325-327
--   done/200 是传输层结果，在解析、入库之前写入，ingest/daily_bars_consumer.py:375-382
--   逐目标缺失原因 stats.target_results[].missing_reason：empty_response（source_rows=0）/ target_date_missing（响应有行但无当日）/ unknown，
--     marketdata/daily_bars.py:125-152；写入冲突 daily_bar_conflict，marketdata/daily_bars.py:155-164；
--     ingest/daily_bars.py 逐页路径 :853 的 details.extend 在 :850 的 if 之外，HTTP 200 也会记录逐目标结果（成功解析的空数组 → source_rows=0 → empty_response）；
--     出箱项 issues 追加 daily_bars_missing:{code}，ingest/daily_bars.py:939-941
--   stats.response（响应停止证据：http_status/business_code/classification/network_result）ingest/daily_bars.py:270-281,1007-1009；stats.network_result :1010-1011
--   保留页 plan[:reserved]，marketdata/daily_bars_recovery.py:150-232（沿用 B0-7 主路径复算）
-- 隐私：本段按编排者要求输出证券代码（标识）＋日期＋计数＋状态/原因码；不出价格、成交量、原包正文、用户/licence/DSN、出箱 id。
-- ============================================================================
BEGIN READ ONLY;
WITH days AS (
  SELECT date FROM market.trading_calendar
  WHERE date IN (DATE '2026-12-08', DATE '2026-12-09') AND is_open
), pool AS (
  SELECT d.date AS trade_date, s.code
  FROM days d
  JOIN market.securities s ON true
  LEFT JOIN market.security_listing_status_history h
    ON h.code = s.code AND h.valid_from <= d.date
   AND (h.valid_until IS NULL OR h.valid_until > d.date)
  WHERE s.type = 'stock'
    AND (s.list_date IS NOT NULL OR h.code IS NOT NULL)
    AND s.exchange = right(s.code, 2)
    AND (s.list_date IS NULL OR s.list_date <= d.date)
    AND (s.delist_date IS NULL OR s.delist_date > d.date)
    AND coalesce(h.listing_status, s.listing_status) = 'listed'
), bars AS (
  SELECT b.code, b.trade_date
  FROM market.daily_bars b
  WHERE b.adj_type = 'none' AND b.trade_date IN (SELECT date FROM days)
), missing AS (
  SELECT p.trade_date, p.code
  FROM pool p
  LEFT JOIN bars x ON x.code = p.code AND x.trade_date = p.trade_date
  WHERE x.code IS NULL
), req AS (
  SELECT split_part(l.dedup_key, ':', 3) AS code,
         split_part(l.dedup_key, ':', 4) AS trade_date,
         count(*) AS n_req,
         bool_or(l.status = 'done' AND l.http_status = 200
                 AND coalesce(l.mairui_code, '') <> 'uncertain_network_result') AS has_done_200
  FROM ops.ingest_request_log l
  WHERE left(l.dedup_key, 10) = 'transport:'
    AND split_part(l.dedup_key, ':', 4) IN ('2026-12-08', '2026-12-09')
  GROUP BY 1, 2
), susp AS (
  SELECT DISTINCT q.code, (q.ts AT TIME ZONE 'Asia/Shanghai')::date AS trade_date
  FROM market.quotes_snapshot q
  WHERE q.is_suspended IS TRUE
    AND (q.ts AT TIME ZONE 'Asia/Shanghai')::date IN (DATE '2026-12-08', DATE '2026-12-09')
), classified AS (
  SELECT m.trade_date, m.code,
    CASE
      WHEN r.n_req IS NULL AND s.code IS NOT NULL THEN '停牌（无行）'
      WHEN r.has_done_200 THEN '发了无行'
      WHEN r.n_req IS NOT NULL THEN '结果不明'
      ELSE '未发'
    END AS category
  FROM missing m
  LEFT JOIN req r ON r.code = m.code AND r.trade_date = m.trade_date::text
  LEFT JOIN susp s ON s.code = m.code AND s.trade_date = m.trade_date
), tgt AS (
  SELECT c.trade_date AS td, c.code, c.category
  FROM classified c
  WHERE c.category IN ('发了无行', '结果不明')
),
-- 出站流水明细（同一码、请求起始日＝td、transport 前缀；与目标定义同一关联）
rl AS (
  SELECT t.td, t.code, l.id AS log_id,
         split_part(l.dedup_key, ':', 2) AS k_item,
         l.endpoint_key, l.status, l.http_status, coalesce(l.mairui_code, '-') AS mc,
         right(l.dedup_key, 9) = ':pre_send' AS is_presend,  -- 发送前拒绝标记（B0-2 同判法），不是一次真实出站
         CASE WHEN split_part(l.dedup_key, ':', 5) ~ '^\d{4}-\d{2}-\d{2}$'
                   AND pg_input_is_valid(split_part(l.dedup_key, ':', 5), 'date')
              THEN split_part(l.dedup_key, ':', 5)::date END AS k_end
  FROM tgt t
  JOIN ops.ingest_request_log l
    ON split_part(l.dedup_key, ':', 3) = t.code
   AND split_part(l.dedup_key, ':', 4) = t.td::text
  WHERE left(l.dedup_key, 10) = 'transport:'
),
rl_agg AS (
  SELECT td, code,
         count(*) AS n_log_rows,
         count(*) FILTER (WHERE is_presend) AS n_presend_marker,
         count(*) FILTER (WHERE NOT is_presend) AS n_outbound_rows,
         count(*) FILTER (WHERE endpoint_key = 'daily_bars.history' AND NOT is_presend) AS n_outbound_history,
         count(*) FILTER (WHERE status = 'done' AND http_status = 200) AS n_done200,
         count(*) FILTER (WHERE status = 'done' AND http_status = 200 AND mc <> 'uncertain_network_result') AS n_done200_not_uncertain,
         count(*) FILTER (WHERE mc = 'uncertain_network_result') AS n_uncertain,
         count(*) FILTER (WHERE status = 'failed') AS n_failed,
         count(*) FILTER (WHERE status = 'queued') AS n_queued,
         count(*) FILTER (WHERE status = 'dropped' AND NOT is_presend) AS n_dropped_sent_path,
         count(*) FILTER (WHERE status = 'dropped' AND is_presend) AS n_dropped_presend,
         count(*) FILTER (WHERE k_end > td) AS n_req_span_cross_day,
         string_agg(DISTINCT coalesce(http_status::text, 'null'), ',') AS http_status_set,
         string_agg(DISTINCT mc, ',') AS mairui_code_set
  FROM rl
  GROUP BY td, code
),
-- 原包：raw_payloads.request_id 关联出站流水 id
rp_agg AS (
  SELECT rl.td, rl.code, count(rp.id) AS n_raw_payload
  FROM rl JOIN market.raw_payloads rp ON rp.request_id = rl.log_id
  GROUP BY rl.td, rl.code
),
-- 出站流水所属出箱项（dedup 第 2 段＝出箱 id）及其 pipeline_runs.stats
ob_link AS (
  SELECT DISTINCT rl.td, rl.code, o.id AS ob_id, o.status AS ob_status, o.error_code, pr.status AS run_status, pr.stats
  FROM rl
  JOIN app.daily_bars_outbox o ON o.id::text = rl.k_item
  JOIN app.pipeline_runs pr ON pr.id = o.pipeline_run_id
),
tr AS (
  SELECT ol.td, ol.code, e.v ->> 'missing_reason' AS missing_reason
  FROM ob_link ol
  CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(ol.stats -> 'target_results') = 'array'
                                               THEN ol.stats -> 'target_results' ELSE '[]'::jsonb END) e(v)
  WHERE jsonb_typeof(e.v) = 'object'
    AND e.v ->> 'code' = ol.code
    AND e.v ->> 'trade_date' = ol.td::text
),
iss AS (
  SELECT ol.td, ol.code, e.v #>> '{}' AS issue
  FROM ob_link ol
  CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(ol.stats -> 'issues') = 'array'
                                               THEN ol.stats -> 'issues' ELSE '[]'::jsonb END) e(v)
  WHERE jsonb_typeof(e.v) = 'string'
    AND (e.v #>> '{}' = 'daily_bars_missing:' || ol.code
         OR e.v #>> '{}' = 'daily_bar_conflict:' || ol.code || ':' || to_char(ol.td, 'YYYY-MM-DD'))
),
ob_agg AS (
  SELECT ol.td, ol.code,
         count(DISTINCT ol.ob_id) AS n_linked_outbox,
         string_agg(DISTINCT ol.ob_status, ',') AS outbox_status_set,
         string_agg(DISTINCT coalesce(ol.error_code, '-'), ',') AS outbox_error_code_set,
         string_agg(DISTINCT ol.run_status, ',') AS run_status_set,
         count(DISTINCT ol.ob_id) FILTER (WHERE jsonb_typeof(ol.stats -> 'response') = 'object') AS n_outbox_with_response_stop,
         string_agg(DISTINCT coalesce(ol.stats -> 'response' ->> 'classification', '-'), ',') AS response_classification_set,
         string_agg(DISTINCT coalesce(ol.stats ->> 'network_result', '-'), ',') AS network_result_set
  FROM ob_link ol
  GROUP BY ol.td, ol.code
),
tr_agg AS (
  SELECT td, code, count(*) AS n_target_results,
         string_agg(DISTINCT coalesce(missing_reason, '-'), ',') AS target_missing_reason_set
  FROM tr GROUP BY td, code
),
iss_agg AS (
  SELECT td, code,
         count(*) FILTER (WHERE issue LIKE 'daily\_bars\_missing:%') AS n_issue_missing_by_code,
         count(*) FILTER (WHERE issue LIKE 'daily\_bar\_conflict:%') AS n_issue_conflict_code_day
  FROM iss GROUP BY td, code
),
-- 当日全部 daily_bars 行（任意 adj_type；目标定义只看 none 行，这里看是否有别的复权类型行）
db_agg AS (
  SELECT t.td, t.code,
         count(b.code) AS n_bars_any_adj,
         count(b.code) FILTER (WHERE b.adj_type = 'none') AS n_bars_none,
         count(b.code) FILTER (WHERE b.is_suspended IS TRUE) AS n_bars_suspended,
         string_agg(DISTINCT b.adj_type, ',') AS adj_type_set,
         string_agg(DISTINCT coalesce(b.source, '-'), ',') AS source_set
  FROM tgt t LEFT JOIN market.daily_bars b ON b.code = t.code AND b.trade_date = t.td
  GROUP BY t.td, t.code
),
-- 保留页（B0-7 主路径：stats.plan[:reserved]），按目标码匹配
later AS (
  SELECT o.id, d.date AS td,
         (SELECT count(*) FROM market.trading_calendar tc
           WHERE tc.is_open AND tc.date > d.date AND tc.date <= o.trade_date) AS later_sessions
  FROM days d CROSS JOIN app.daily_bars_outbox o
),
rob AS (
  SELECT lt.td, o.id,
         pr.stats -> 'plan' AS plan,
         CASE WHEN jsonb_typeof(pr.stats -> 'reserved') = 'number'
                   AND (pr.stats ->> 'reserved') ~ '^\d+$' THEN (pr.stats ->> 'reserved')::numeric END AS reserved,
         CASE WHEN jsonb_typeof(pr.stats -> 'settled') = 'number'
                   AND (pr.stats ->> 'settled') ~ '^\d+$' THEN (pr.stats ->> 'settled')::numeric END AS settled,
         CASE WHEN jsonb_typeof(pr.stats -> 'plan') = 'array' THEN jsonb_array_length(pr.stats -> 'plan') END AS plan_len
  FROM later lt
  JOIN app.daily_bars_outbox o ON o.id = lt.id
  JOIN app.pipeline_runs pr ON pr.id = o.pipeline_run_id
  WHERE (o.trade_date = lt.td
         OR (o.trade_date > lt.td AND o.window_trading_days > 1 AND o.window_trading_days > lt.later_sessions))
),
rpages AS (
  SELECT rob.td, rob.id, x.ord, x.pg
  FROM rob
  CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(rob.plan) = 'array' THEN rob.plan ELSE '[]'::jsonb END)
       WITH ORDINALITY AS x(pg, ord)
  WHERE rob.reserved > 0 AND rob.reserved <= rob.plan_len
    AND (rob.settled IS NULL OR rob.settled <= rob.reserved)
    AND x.ord <= rob.reserved
),
rcov AS (
  SELECT p.td, p.id, p.pg ->> 0 AS p_code,
         CASE WHEN jsonb_typeof(p.pg) = 'array' THEN
           CASE WHEN jsonb_array_length(p.pg) = 3 THEN
             CASE WHEN (p.pg ->> 1) ~ '^\d{4}-\d{2}-\d{2}$' AND pg_input_is_valid(p.pg ->> 1, 'date')
                   AND (p.pg ->> 2) ~ '^\d{4}-\d{2}-\d{2}$' AND pg_input_is_valid(p.pg ->> 2, 'date')
                  THEN (p.pg ->> 1)::date <= p.td AND p.td <= (p.pg ->> 2)::date
                  ELSE false END
           ELSE false END
         ELSE false END AS covers_day
  FROM rpages p
)
SELECT 'B0-9' AS seg, t.td, t.code, t.category,
       (t.code = '688981.SH') AS is_k_688981,
       coalesce(ra.n_log_rows, 0) AS n_log_rows,
       coalesce(ra.n_presend_marker, 0) AS n_presend_marker,
       coalesce(ra.n_outbound_rows, 0) AS n_outbound_rows,
       coalesce(ra.n_outbound_history, 0) AS n_outbound_history,
       coalesce(ra.n_done200, 0) AS n_done200,
       coalesce(ra.n_done200_not_uncertain, 0) AS n_done200_not_uncertain,
       coalesce(ra.n_uncertain, 0) AS n_uncertain,
       coalesce(ra.n_failed, 0) AS n_failed,
       coalesce(ra.n_queued, 0) AS n_queued,
       coalesce(ra.n_dropped_sent_path, 0) AS n_dropped_sent_path,
       coalesce(ra.n_dropped_presend, 0) AS n_dropped_presend,
       coalesce(ra.n_req_span_cross_day, 0) AS n_req_span_cross_day,
       coalesce(ra.http_status_set, '-') AS http_status_set,
       coalesce(ra.mairui_code_set, '-') AS mairui_code_set,
       coalesce(rp.n_raw_payload, 0) AS n_raw_payload,
       coalesce(oa.n_linked_outbox, 0) AS n_linked_outbox,
       coalesce(oa.outbox_status_set, '-') AS outbox_status_set,
       coalesce(oa.outbox_error_code_set, '-') AS outbox_error_code_set,
       coalesce(oa.run_status_set, '-') AS run_status_set,
       coalesce(oa.n_outbox_with_response_stop, 0) AS n_outbox_with_response_stop,
       coalesce(oa.response_classification_set, '-') AS response_classification_set,
       coalesce(oa.network_result_set, '-') AS network_result_set,
       coalesce(ta.n_target_results, 0) AS n_target_results,
       coalesce(ta.target_missing_reason_set, '-') AS target_missing_reason_set,
       coalesce(ia.n_issue_missing_by_code, 0) AS n_issue_missing_by_code,
       coalesce(ia.n_issue_conflict_code_day, 0) AS n_issue_conflict_code_day,
       coalesce(da.n_bars_any_adj, 0) AS n_bars_any_adj,
       coalesce(da.n_bars_none, 0) AS n_bars_none,
       coalesce(da.n_bars_suspended, 0) AS n_bars_suspended,
       coalesce(da.adj_type_set, '-') AS adj_type_set,
       coalesce(da.source_set, '-') AS source_set,
       (SELECT count(*) FROM rcov rc WHERE rc.td = t.td AND rc.p_code = t.code AND rc.covers_day) AS n_reserved_pages_cover
FROM tgt t
LEFT JOIN rl_agg ra ON ra.td = t.td AND ra.code = t.code
LEFT JOIN rp_agg rp ON rp.td = t.td AND rp.code = t.code
LEFT JOIN ob_agg oa ON oa.td = t.td AND oa.code = t.code
LEFT JOIN tr_agg ta ON ta.td = t.td AND ta.code = t.code
LEFT JOIN iss_agg ia ON ia.td = t.td AND ia.code = t.code
LEFT JOIN db_agg da ON da.td = t.td AND da.code = t.code
ORDER BY t.td, t.code;
ROLLBACK;
