#!/bin/bash
# 用法 cov.sh YYYY-MM-DD...  历史读（psql 只读）：沪/深/北 池 | 收盘(mairui非停牌有收盘价与昨收) | 停牌(mairui is_suspended) | 缺口/未知
. /tmp/b1/common.sh
for d in "$@"; do
RO <<SQL
with elig as (
  select s.code, s.exchange from market.securities s
  left join market.security_listing_status_history h on h.code=s.code and h.valid_from <= date '$d' and (h.valid_until is null or h.valid_until > date '$d')
  where s.type='stock' and s.exchange in ('SH','SZ','BJ') and (s.list_date is null or s.list_date <= date '$d')
    and (s.delist_date is null or s.delist_date > date '$d') and coalesce(h.listing_status, s.listing_status)='listed'
  group by s.code, s.exchange
), j as (
  select e.exchange,
   bool_or(b.source='mairui' and b.is_suspended is false and b.close is not null and b.pre_close is not null) as ok,
   bool_or(b.source='mairui' and b.is_suspended is true) as susp
  from elig e left join market.daily_bars b on b.code=e.code and b.trade_date=date '$d' and b.adj_type='none'
  group by e.code, e.exchange
)
select '$d', exchange, count(*), count(*) filter (where ok), count(*) filter (where not coalesce(ok,false) and coalesce(susp,false)), count(*) filter (where not coalesce(ok,false) and not coalesce(susp,false)) from j group by exchange order by exchange;
SQL
done
