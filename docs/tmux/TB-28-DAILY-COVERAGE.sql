BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL statement_timeout = '60s';
SELECT now() AS snapshot_at,current_setting('transaction_read_only') AS read_only;

-- Q1: TB-12-compatible expected/actual/gap cells; actual is a distinct in-scope code-day.
WITH days AS (
  SELECT date AS d FROM market.trading_calendar
  WHERE is_open AND date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
), exp AS (
  SELECT d.d,s.code,s.exchange FROM days d JOIN market.securities s
    ON s.listing_status='listed' AND s.list_date<=d.d
   AND (s.delist_date IS NULL OR s.delist_date>=d.d)
), act AS (
  SELECT DISTINCT b.code,b.trade_date FROM market.daily_bars b
  WHERE b.source='mairui' AND b.adj_type='none'
    AND b.trade_date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
)
SELECT e.d,e.exchange,count(*) expected,count(a.code) actual,
       count(*)-count(a.code) gap
FROM exp e LEFT JOIN act a ON a.code=e.code AND a.trade_date=e.d
GROUP BY e.d,e.exchange ORDER BY e.d,e.exchange;

-- Q2: Mutually exclusive broad reasons. BJ stopped days follow TB-04's two observed gaps.
WITH days AS (
  SELECT date AS d FROM market.trading_calendar
  WHERE is_open AND date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
), exp AS (
  SELECT d.d,s.code,s.exchange,s.list_date,s.delist_date
  FROM days d JOIN market.securities s
    ON s.listing_status='listed' AND s.list_date<=d.d
   AND (s.delist_date IS NULL OR s.delist_date>=d.d)
), act AS (
  SELECT DISTINCT code,trade_date FROM market.daily_bars
  WHERE source='mairui' AND adj_type='none'
    AND trade_date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
), qs AS (
  SELECT code,(ts AT TIME ZONE 'Asia/Shanghai')::date AS d,
         bool_or(is_suspended) suspended
  FROM market.quotes_snapshot
  WHERE ts>=TIMESTAMPTZ '2026-11-29 16:00+00'
    AND ts<TIMESTAMPTZ '2026-12-08 16:00+00'
  GROUP BY 1,2
), missing AS (
  SELECT e.*,q.suspended FROM exp e
  LEFT JOIN act a ON a.code=e.code AND a.trade_date=e.d
  LEFT JOIN qs q ON q.code=e.code AND q.d=e.d
  WHERE a.code IS NULL
)
SELECT d,exchange,
  CASE WHEN list_date=d THEN 'new_listing'
       WHEN delist_date IS NOT NULL AND delist_date<=d THEN 'delisted'
       WHEN suspended THEN 'suspended_confirmed'
       WHEN exchange='BJ' AND d IN (DATE '2026-11-30',DATE '2026-12-07') THEN 'bj_stopped'
       ELSE 'true_gap' END reason,count(*)
FROM missing GROUP BY 1,2,3 ORDER BY 1,2,3;

-- Q3: S1/S2 terminal page ledger and unique code-day reconciliation.
WITH tagged AS (
  SELECT CASE
    WHEN p.stats->'call_cap'->>'tag' LIKE 'ORCH1207-S1-%' THEN 'S1'
    WHEN p.stats->'call_cap'->>'tag' LIKE 'ORCH1207-S2-%' THEN 'S2_original'
    WHEN p.stats->'call_cap'->>'tag' LIKE 'TB09-R5-S2-%' THEN 'S2_r5'
  END grp,o.status,o.attempted_at
  FROM app.daily_bars_outbox o JOIN app.pipeline_runs p ON p.id=o.pipeline_run_id
  WHERE p.stats->'call_cap'->>'tag' LIKE ANY
    (ARRAY['ORCH1207-S1-%','ORCH1207-S2-%','TB09-R5-S2-%'])
)
SELECT grp,count(*) pages,count(*) FILTER(WHERE status='done') done,
  count(*) FILTER(WHERE status='failed') failed,
  count(*) FILTER(WHERE status='pending') pending,
  count(*) FILTER(WHERE status='running') running,
  count(*) FILTER(WHERE status='halted') halted,count(attempted_at) attempted
FROM tagged GROUP BY grp ORDER BY grp;
WITH tagged AS (
  SELECT CASE
    WHEN p.stats->'call_cap'->>'tag' LIKE 'ORCH1207-S1-%' THEN 'S1'
    WHEN p.stats->'call_cap'->>'tag' LIKE 'ORCH1207-S2-%' THEN 'S2_original'
    WHEN p.stats->'call_cap'->>'tag' LIKE 'TB09-R5-S2-%' THEN 'S2_r5'
  END grp,c.code,o.status,p.stats
  FROM app.daily_bars_outbox o JOIN app.pipeline_runs p ON p.id=o.pipeline_run_id
  CROSS JOIN LATERAL jsonb_array_elements_text(p.stats->'codes_filter') c(code)
  WHERE p.stats->'call_cap'->>'tag' LIKE ANY
    (ARRAY['ORCH1207-S1-%','ORCH1207-S2-%','TB09-R5-S2-%'])
)
SELECT grp,count(DISTINCT code) unique_code_days,
  count(DISTINCT code) FILTER(WHERE status='done') settled_unique_code_days,
  sum((stats->>'reserved')::int) reserved,sum((stats->>'settled')::int) settled,
  sum((stats->>'inserted')::int) inserted
FROM tagged GROUP BY grp ORDER BY grp;

-- Q4: Queue/error subreason for every gap; no security identifiers are emitted.
WITH days AS (
  SELECT date AS d FROM market.trading_calendar
  WHERE is_open AND date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
), exp AS (
  SELECT d.d,s.code,s.exchange FROM days d JOIN market.securities s
    ON s.listing_status='listed' AND s.list_date<=d.d
   AND (s.delist_date IS NULL OR s.delist_date>=d.d)
), act AS (
  SELECT DISTINCT code,trade_date FROM market.daily_bars
  WHERE source='mairui' AND adj_type='none'
    AND trade_date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
), missing AS (
  SELECT e.* FROM exp e LEFT JOIN act a ON a.code=e.code AND a.trade_date=e.d
  WHERE a.code IS NULL
), oc AS (
  SELECT o.trade_date AS d,c.code,o.status,o.error_code,o.attempted_at
  FROM app.daily_bars_outbox o JOIN app.pipeline_runs p ON p.id=o.pipeline_run_id
  CROSS JOIN LATERAL jsonb_array_elements_text(p.stats->'codes_filter') c(code)
  WHERE o.trade_date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
), per_gap AS (
  SELECT m.d,m.exchange,m.code,count(o.code) intents,
    bool_or(o.status IN ('pending','running')) queued,
    bool_or(o.error_code ILIKE '%network%' OR o.error_code='uncertain_network_result') network,
    bool_or(o.attempted_at IS NULL) has_unattempted
  FROM missing m LEFT JOIN oc o ON o.d=m.d AND o.code=m.code
  GROUP BY m.d,m.exchange,m.code
)
SELECT d,exchange,
  CASE WHEN intents=0 THEN 'no_intent' WHEN queued THEN 'queued'
       WHEN network THEN 'network_unresolved'
       WHEN has_unattempted THEN 'unattempted_or_gate'
       ELSE 'attempted_failed' END gap_state,count(*)
FROM per_gap GROUP BY 1,2,3 ORDER BY 1,2,3;

SELECT listing_status,exchange,count(*) AS out_of_scope_delisted
FROM market.securities
WHERE listing_status<>'listed' AND delist_date IS NOT NULL
  AND delist_date BETWEEN DATE '2026-11-30' AND DATE '2026-12-08'
GROUP BY 1,2 ORDER BY 1,2;
COMMIT;
