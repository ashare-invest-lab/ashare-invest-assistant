-- G1 存量补采：生成 --codes-file 用的缺码清单（只读；只输出证券代码与批次号，不含 owner/许可/DSN）
-- 缺码口径＝multiday 缺格口径（ingest/daily_bars_multiday.py:119-155）。688981.SH 单列文件，不进主清单。
-- 批次：按代码排序，每 200 只一批（先例 TB-09 S2 每批 200，reports/RESUME-1208-STRAT-mairui-fullmarket-daily.md:39）。
-- 输出用 psql -At -F $'\t'，再按 batch 列切分文件。
\pset pager off
SET statement_timeout = '120s';
BEGIN READ ONLY;
WITH days AS (
  SELECT date FROM market.trading_calendar
  WHERE date IN (DATE '2026-12-08', DATE '2026-12-09') AND is_open
), pool AS (
  SELECT DISTINCT s.code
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
), missing AS (
  SELECT p.code
  FROM pool p
  WHERE EXISTS (
    SELECT 1 FROM days d
    WHERE NOT EXISTS (
      SELECT 1 FROM market.daily_bars b
      WHERE b.code = p.code AND b.trade_date = d.date AND b.adj_type = 'none'
        AND NOT coalesce(b.source = 'tdx_local' AND b.source_licence_id IS NULL
          AND right(b.code, 3) IN ('.SH', '.SZ') AND b.pre_close IS NULL
          AND b.is_suspended IS NULL AND b.low > 0 AND b.low <= b.open AND b.low <= b.close
          AND b.high >= b.open AND b.high >= b.close AND b.volume >= 0 AND b.amount >= 0, false)
    )
  )
)
SELECT code,
  'C' || lpad(((row_number() OVER (ORDER BY code) - 1) / 200)::text, 2, '0') AS batch
FROM (SELECT code FROM missing WHERE code <> '688981.SH') m
UNION ALL SELECT '688981.SH', 'KCB-688981' WHERE EXISTS (SELECT 1 FROM missing WHERE code = '688981.SH')
ORDER BY 2, 1;
ROLLBACK;
