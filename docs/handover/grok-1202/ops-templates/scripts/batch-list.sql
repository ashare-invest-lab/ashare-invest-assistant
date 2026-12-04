-- t1161：目标日 :d 沪深 as-of 上市、无 mairui 不复权行；SH/SZ 各自按代码序，交错合并（SH,SZ,SH,SZ…），一市不足另一市补足；取 :n 只
with elig as (
  select s.code, s.exchange from market.securities s
  left join market.security_listing_status_history h on h.code=s.code and h.valid_from <= :'d'::date and (h.valid_until is null or h.valid_until > :'d'::date)
  where s.type='stock' and s.exchange in ('SH','SZ') and (s.list_date is null or s.list_date <= :'d'::date)
    and (s.delist_date is null or s.delist_date > :'d'::date) and coalesce(h.listing_status, s.listing_status)='listed'
  group by s.code, s.exchange
), miss as (
  select e.code, e.exchange, row_number() over (partition by e.exchange order by e.code) rn from elig e
  where not exists (select 1 from market.daily_bars b where b.code=e.code and b.trade_date=:'d'::date and b.adj_type='none' and b.source='mairui')
)
select code from miss order by rn, exchange limit :n;
