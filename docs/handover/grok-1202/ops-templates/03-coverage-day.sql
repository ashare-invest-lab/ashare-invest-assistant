-- ③ 查覆盖：目标交易日沪/深/北 按当日在市名录的 收盘/停牌/缺口（麦蕊不复权）。只读。
-- 用法：-v day=2026-11-26
-- 收盘 = 麦蕊非停牌且 close、pre_close 均非空；停牌 = 麦蕊 is_suspended；其余为缺口/未知。
-- 仅收盘后跑；本查询无 fetched_at 收盘时点/查询时点过滤，盘中行会记作「收盘」，盘中结果不得当终态。是否有 fetched_at 列未在本交接中核，标未验证。
with elig as (
  select s.code, s.exchange
  from market.securities s
  left join market.security_listing_status_history h
    on h.code = s.code and h.valid_from <= date :'day' and (h.valid_until is null or h.valid_until > date :'day')
  where s.type = 'stock' and s.exchange in ('SH', 'SZ', 'BJ')
    and (s.list_date is null or s.list_date <= date :'day')
    and (s.delist_date is null or s.delist_date > date :'day')
    and coalesce(h.listing_status, s.listing_status) = 'listed'
  group by s.code, s.exchange
), j as (
  select e.exchange,
         bool_or(b.source = 'mairui' and b.is_suspended is false and b.close is not null and b.pre_close is not null) ok,
         bool_or(b.source = 'mairui' and b.is_suspended is true) susp
  from elig e
  left join market.daily_bars b on b.code = e.code and b.trade_date = date :'day' and b.adj_type = 'none'
  group by e.code, e.exchange
)
select exchange, count(*) as pool,
       count(*) filter (where ok) as closed,
       count(*) filter (where not coalesce(ok, false) and coalesce(susp, false)) as suspended,
       count(*) filter (where not coalesce(ok, false) and not coalesce(susp, false)) as gap
from j group by exchange order by exchange;
