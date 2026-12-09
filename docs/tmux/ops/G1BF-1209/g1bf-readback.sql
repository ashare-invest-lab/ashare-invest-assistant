-- G1 存量补采：每批读回（只读；只出计数）。参数 :'tag' ＝本批 tag（psql -v tag=G1BF-1209-C00）。
\pset pager off
SET statement_timeout = '120s';

-- R1 本批 tag 的 multiday 出箱：状态、错误码、账本 reserved/settled/missing 合计
BEGIN READ ONLY;
SELECT 'R1' AS seg, o.status, coalesce(o.error_code, '-') AS err,
  count(*) AS n_pages,
  count(*) FILTER (WHERE o.attempted_at IS NOT NULL) AS n_attempted,
  sum(CASE WHEN jsonb_typeof(r.stats->'reserved') = 'number' THEN (r.stats->>'reserved')::int ELSE 0 END) AS sum_reserved,
  sum(CASE WHEN jsonb_typeof(r.stats->'settled') = 'number' THEN (r.stats->>'settled')::int ELSE 0 END) AS sum_settled,
  sum(CASE WHEN jsonb_typeof(r.stats->'missing') = 'number' THEN (r.stats->>'missing')::int ELSE 0 END) AS sum_missing
FROM app.daily_bars_outbox o
JOIN app.pipeline_runs r ON r.id = o.pipeline_run_id
WHERE r.stats->'call_cap'->>'tag' = :'tag'
GROUP BY o.status, 3 ORDER BY o.status, 3;
ROLLBACK;

-- R2 本批 tag 关联的出站流水：HTTP、麦蕊业务码、状态分组（经 dedup_key 第 2 段＝出箱 id 关联）
BEGIN READ ONLY;
SELECT 'R2' AS seg, l.status, l.http_status, coalesce(l.mairui_code, '-') AS mairui_code, count(*) AS n
FROM ops.ingest_request_log l
JOIN app.daily_bars_outbox o ON split_part(l.dedup_key, ':', 2) = o.id::text
JOIN app.pipeline_runs r ON r.id = o.pipeline_run_id
WHERE left(l.dedup_key, 10) = 'transport:'
  AND r.stats->'call_cap'->>'tag' = :'tag'
GROUP BY 2, 3, 4 ORDER BY 2, 3, 4;
ROLLBACK;

-- R3 全库当日停止信号计数：HTTP 429 或麦蕊业务码 103/101/102（近 2 个北京日）
BEGIN READ ONLY;
SELECT 'R3' AS seg, (l.requested_at AT TIME ZONE 'Asia/Shanghai')::date AS bj_day,
  count(*) FILTER (WHERE l.http_status = 429) AS n_http_429,
  count(*) FILTER (WHERE l.mairui_code = '103') AS n_103,
  count(*) FILTER (WHERE l.mairui_code = '101') AS n_101,
  count(*) FILTER (WHERE l.mairui_code = '102') AS n_102
FROM ops.ingest_request_log l
WHERE l.requested_at >= TIMESTAMPTZ '2026-12-09 00:00+08'
GROUP BY 2 ORDER BY 2;
ROLLBACK;
