-- G1 存量补采卡（12-08、12-09 沪深日线）前置只读核查 SQL（后端写；交 ai.0 本机只读执行）
-- 口径：每段各自 BEGIN READ ONLY … ROLLBACK；一段出错不连累后面各段；只出计数，不输出 owner、许可、回执、DSN。
-- 上市池口径与 multiday 缺格口径一致：ingest/daily_bars_multiday.py:119-155；终值口径 marketdata/daily_finality.py:12,26-30（北京 17:10）。
-- market.daily_bars 无 is_final 列（db/tables/market.py:366-392），「终值」＝ none 行且 fetched_at ≥ 当日北京 17:10。
\pset pager off
SET statement_timeout = '120s';

-- P0 日历：12-08、12-09 是否开市（两行且 is_open 均 true 才继续）
BEGIN READ ONLY;
SELECT 'P0' AS seg, date, is_open FROM market.trading_calendar
WHERE date IN (DATE '2026-12-08', DATE '2026-12-09') ORDER BY date;
ROLLBACK;

-- P1 每日：上市池、终值行（mairui）、停牌行（库内 is_suspended=true）、缺码数（multiday 口径：无 none 行或仅可替换 tdx_local 行）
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
  SELECT b.code, b.trade_date, b.source, b.is_suspended,
         b.fetched_at >= ((b.trade_date + TIME '17:10') AT TIME ZONE 'Asia/Shanghai') AS is_final_t,
         coalesce(b.source = 'tdx_local' AND b.source_licence_id IS NULL AND b.adj_type = 'none'
           AND right(b.code, 3) IN ('.SH', '.SZ') AND b.pre_close IS NULL
           AND b.is_suspended IS NULL AND b.low > 0 AND b.low <= b.open AND b.low <= b.close
           AND b.high >= b.open AND b.high >= b.close AND b.volume >= 0 AND b.amount >= 0, false) AS repl_local
  FROM market.daily_bars b
  WHERE b.adj_type = 'none' AND b.trade_date IN (SELECT date FROM days)
)
SELECT 'P1' AS seg, p.trade_date,
  count(*) AS n_listed,
  count(*) FILTER (WHERE x.source = 'mairui' AND x.is_final_t AND x.is_suspended IS NOT TRUE) AS n_final_mairui,
  count(*) FILTER (WHERE x.source = 'mairui' AND NOT x.is_final_t AND x.is_suspended IS NOT TRUE) AS n_early_mairui,
  count(*) FILTER (WHERE x.is_suspended IS TRUE) AS n_suspended_row,
  count(*) FILTER (WHERE x.code IS NULL) AS n_no_row,
  count(*) FILTER (WHERE x.code IS NOT NULL AND x.repl_local) AS n_replaceable_local_only,
  count(*) FILTER (WHERE x.code IS NULL OR x.repl_local) AS n_missing_multiday
FROM pool p
LEFT JOIN bars x ON x.code = p.code AND x.trade_date = p.trade_date
GROUP BY p.trade_date ORDER BY p.trade_date;
ROLLBACK;

-- P2 688981.SH 单列：两日各有无 none 行、来源、是否终值、是否停牌行
BEGIN READ ONLY;
SELECT 'P2' AS seg, d.date AS trade_date, b.source,
  count(b.code) AS n_rows,
  count(*) FILTER (WHERE b.fetched_at >= ((b.trade_date + TIME '17:10') AT TIME ZONE 'Asia/Shanghai')) AS n_final,
  count(*) FILTER (WHERE b.is_suspended IS TRUE) AS n_suspended_row
FROM (SELECT date FROM market.trading_calendar
      WHERE date IN (DATE '2026-12-08', DATE '2026-12-09')) d
LEFT JOIN market.daily_bars b
  ON b.trade_date = d.date AND b.code = '688981.SH' AND b.adj_type = 'none'
GROUP BY d.date, b.source ORDER BY d.date, b.source;
ROLLBACK;

-- P3 688981.SH 出站流水按 endpoint_key、状态、HTTP、麦蕊业务码分组（dedup_key 形如 transport:<出箱id>:<码>:<起>:<止>:<尝试>，
--    ingest/daily_bars_consumer.py:324-326；按 split_part 第 4/5 段取请求起止日）
BEGIN READ ONLY;
SELECT 'P3' AS seg, endpoint_key, status, http_status, coalesce(mairui_code, '-') AS mairui_code,
  split_part(dedup_key, ':', 4) AS req_start, split_part(dedup_key, ':', 5) AS req_end, count(*) AS n
FROM ops.ingest_request_log
WHERE left(dedup_key, 10) = 'transport:' AND split_part(dedup_key, ':', 3) = '688981.SH'
GROUP BY 2, 3, 4, 5, 6, 7 ORDER BY 2, 6, 7;
ROLLBACK;

-- P4 12-08、12-09 出箱按 batch_kind、状态、错误码、是否已尝试（attempted_at 非空）分组计数
BEGIN READ ONLY;
SELECT 'P4' AS seg, o.trade_date, o.batch_kind, o.status, coalesce(o.error_code, '-') AS err,
  (o.attempted_at IS NOT NULL) AS attempted,
  (position(':universe=multiday_history:' in o.idempotency_key) > 0) AS multiday,
  count(*) AS n
FROM app.daily_bars_outbox o
WHERE o.trade_date IN (DATE '2026-12-08', DATE '2026-12-09')
GROUP BY 2, 3, 4, 5, 6, 7 ORDER BY 2, 3, 4, 5;
ROLLBACK;
