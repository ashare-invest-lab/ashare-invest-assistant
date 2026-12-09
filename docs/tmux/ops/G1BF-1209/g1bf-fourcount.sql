-- G1BF-1209 §5.3 四计数（停牌／未发／结果不明／发了无行）只读 SQL
-- 单据 docs/tmux/ops/../pane/G1BF-COUNT-SQL-1209.md；验收线：12-08=4、12-09=2，等于 g1bf-precheck.sql P1 的 n_no_row。
-- 范围与 P1 完全一致：同一上市池 pool、同一「无 adj_type='none' 行」判定；只统计缺 none 行的 (日期, 码)。
-- 同一 (日期, 码) 按以下优先级归一类（互斥、合计=缺数总数）：
--   1 停牌（无行）：无任何出站请求，且 quotes_snapshot 当日 is_suspended=true；
--   2 发了无行：有出站请求，且任一 status='done' AND http_status=200 且 mairui_code <> 'uncertain_network_result'；
--   3 结果不明：有出站请求但不满足 2（含 uncertain_network_result、非 200、状态非 done）；
--   4 未发：无任何出站请求且非停牌。
-- 多条流水时 2 优先于 3；停牌只用于「无请求」场景，不掩盖已发流水的真实结果。
-- 每段各自 BEGIN READ ONLY … ROLLBACK；一段出错不连累后面；SET statement_timeout；只输出 日期｜类别｜条数。
-- 不输出证券代码、价格、owner、licence、DSN、user_id、licence_id。
-- 停牌可判性：quotes_snapshot 为实时快照；若两日无当日快照行，停牌计数为 0（判不出不编）。
\pset pager off
SET statement_timeout = '120s';

-- S1 停牌（无行）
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
)
SELECT d.date AS "日期", '停牌（无行）' AS "类别", count(c.code)::int AS "条数"
FROM days d
LEFT JOIN classified c ON c.trade_date = d.date AND c.category = '停牌（无行）'
GROUP BY d.date ORDER BY d.date;
ROLLBACK;

-- S2 发了无行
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
)
SELECT d.date AS "日期", '发了无行' AS "类别", count(c.code)::int AS "条数"
FROM days d
LEFT JOIN classified c ON c.trade_date = d.date AND c.category = '发了无行'
GROUP BY d.date ORDER BY d.date;
ROLLBACK;

-- S3 结果不明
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
)
SELECT d.date AS "日期", '结果不明' AS "类别", count(c.code)::int AS "条数"
FROM days d
LEFT JOIN classified c ON c.trade_date = d.date AND c.category = '结果不明'
GROUP BY d.date ORDER BY d.date;
ROLLBACK;

-- S4 未发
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
)
SELECT d.date AS "日期", '未发' AS "类别", count(c.code)::int AS "条数"
FROM days d
LEFT JOIN classified c ON c.trade_date = d.date AND c.category = '未发'
GROUP BY d.date ORDER BY d.date;
ROLLBACK;

-- S5 合计（四类之和，应等于 P1 n_no_row）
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
)
SELECT d.date AS "日期", '合计' AS "类别", count(c.code)::int AS "条数"
FROM days d
LEFT JOIN classified c ON c.trade_date = d.date
GROUP BY d.date ORDER BY d.date;
ROLLBACK;
