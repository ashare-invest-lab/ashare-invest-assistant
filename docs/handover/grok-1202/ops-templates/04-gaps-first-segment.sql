-- ④ 首段 13 个交易日（11-13…12-01）各日沪深缺口（无麦蕊不复权行的在市股）。只读。
-- 用法：-v low=2026-11-13 -v high=2026-12-01
with days as (
  select date d from market.trading_calendar where is_open and date between date :'low' and date :'high'
), elig as (
  select d.d, s.code, s.exchange
  from days d
  join market.securities s on s.type = 'stock' and s.exchange in ('SH', 'SZ')
       and (s.list_date is null or s.list_date <= d.d) and (s.delist_date is null or s.delist_date > d.d)
  left join market.security_listing_status_history h
       on h.code = s.code and h.valid_from <= d.d and (h.valid_until is null or h.valid_until > d.d)
  where coalesce(h.listing_status, s.listing_status) = 'listed'
  group by d.d, s.code, s.exchange
)
select to_char(d, 'YYYY-MM-DD') as trade_date,
       count(*) filter (where exchange = 'SH' and not exists (select 1 from market.daily_bars b where b.code = e.code and b.trade_date = e.d and b.adj_type = 'none' and b.source = 'mairui')) as sh_gap,
       count(*) filter (where exchange = 'SZ' and not exists (select 1 from market.daily_bars b where b.code = e.code and b.trade_date = e.d and b.adj_type = 'none' and b.source = 'mairui')) as sz_gap
from elig e group by d order by d desc;
