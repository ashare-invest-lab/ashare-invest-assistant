# 只读核对命令（三类）

一律使用只读会话：`PGOPTIONS='-c default_transaction_read_only=on'`，经容器环境中的数据库用户/库名连接，不打印证券代码、许可、用户标识或行 UUID。

包装（与 `common.sh` 的 `RO` 相同）：

```bash
RO() { docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on' aia-local-postgres-1 \
  sh -c 'psql -X -At -v ON_ERROR_STOP=1 -F "|" -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' sh "$@"; }
```

本单已在用户机实测，北京 2026-12-02 05:11 左右；`default_transaction_read_only` 与 `transaction_read_only` 均为 `on`。

## 1. 核对单批（按 tag 逐行）

看同一 tag 的每一行 outbox（网络错误后续跑会出现多行）。实发不要看单行 reserved，更不要用 reserved−1。

```sql
select o.status, coalesce(o.error_code,'-'),
  coalesce(r.stats->>'settled','0'), coalesce(r.stats->>'reserved','0'),
  coalesce(r.stats->>'inserted','-'), coalesce(r.stats->>'missing','-'),
  coalesce(r.stats->>'suspended','-'),
  coalesce(jsonb_array_length(r.stats->'issues'),0),
  to_char(o.attempted_at at time zone 'Asia/Shanghai','HH24:MI:SS'),
  to_char(o.finished_at at time zone 'Asia/Shanghai','HH24:MI:SS')
from app.daily_bars_outbox o
join app.pipeline_runs r on r.id=o.pipeline_run_id
where r.stats->'call_cap'->>'tag' = :'tag'   -- 换成批号，如 FM1126-B1
order by o.created_at;
```

实测 `FM1126-B1`（北京 05:11）：

| 行 | 状态 | 错误码 | settled | reserved | inserted | missing | 起止（北京） |
|---|---|---|---|---|---|---|---|
| 1 | failed | network | 285 | 285 | 285 | 0 | 04:33:10–04:50:58 |
| 2 | done | - | 215 | 215 | 215 | 0 | 04:52:02–05:05:02 |

两行之和才是该批实发。当时在途：`FM1130-B2` running，reserved=94，settled=0（批末才落结算，不能把 94 或 93 当作实发）。

## 2. 按 tag 跨多次尝试聚合

与 `rollq.sh` 批末复核同一口径：同 tag 各行 `settled`/`reserved`/`inserted` 求和；最后一行必须 `done`；前序行只允许 `failed` 且错误码为 `network` 或 `daily_bars_resume_pending`。

```sql
select r.stats->'call_cap'->>'tag' as tag,
  count(*) as nrows,
  count(*) filter (where o.status='done') as done_n,
  count(*) filter (where o.status='failed') as fail_n,
  count(*) filter (where o.status in ('pending','running')) as inflight,
  sum(coalesce((r.stats->>'settled')::int,0)) as settled,
  sum(coalesce((r.stats->>'reserved')::int,0)) as reserved,
  sum(coalesce((r.stats->>'inserted')::int,0)) as inserted,
  sum(coalesce((r.stats->>'missing')::int,0)) as missing,
  sum(coalesce((r.stats->>'suspended')::int,0)) as suspended
from app.daily_bars_outbox o
join app.pipeline_runs r on r.id=o.pipeline_run_id
where r.stats ? 'call_cap'
group by 1
order by min(o.created_at);
```

实测（北京 05:11）：

| tag | 行数 | done | failed | 在途 | settled | reserved | inserted | missing |
|---|---|---|---|---|---|---|---|---|
| FM1201-B1 | 1 | 1 | 0 | 0 | 10 | 10 | 10 | 0 |
| FM1130-B1 | 1 | 1 | 0 | 0 | 500 | 500 | 500 | 0 |
| FM1201-B2 | 1 | 1 | 0 | 0 | 500 | 500 | 500 | 0 |
| FM1127-B1 | 1 | 1 | 0 | 0 | 500 | 500 | 500 | 0 |
| FM1126-B1 | 2 | 1 | 1 | 0 | 500 | 500 | 500 | 0 |
| FM1130-B2 | 1 | 0 | 0 | 1 | 0 | 94 | 0 | 0 |

已完成各批 settled==reserved==inserted。`FM1126-B1` 两行之和 285+215=500，不是 reserved−1。

在途批数（交割前必核）：

```sql
select count(*) from app.daily_bars_outbox o
where o.kind='mairui_daily_bars' and o.status in ('pending','running');
```

当时结果为 1。

## 3. 各日各市场覆盖

口径与 `cov.sh` 相同：目标日 as-of 上市股票（type=stock，list_date/delist、listing_status 历史优先）；有效收盘 = source=mairui 且非停牌且 close、pre_close 非空；核实停牌 = mairui 且 is_suspended；其余为缺口/未知。三者互斥，合计=当日池。可一次查首段全部开市日：

```sql
with days as (
  select date d from market.trading_calendar
  where is_open and date between date '2026-11-13' and date '2026-12-01'
),
elig as (
  select d.d, s.code, s.exchange
  from days d
  join market.securities s on s.type='stock' and s.exchange in ('SH','SZ','BJ')
    and (s.list_date is null or s.list_date<=d.d)
    and (s.delist_date is null or s.delist_date>d.d)
  left join market.security_listing_status_history h
    on h.code=s.code and h.valid_from<=d.d and (h.valid_until is null or h.valid_until>d.d)
  where coalesce(h.listing_status,s.listing_status)='listed'
  group by d.d, s.code, s.exchange
),
j as (
  select e.d, e.exchange,
    bool_or(b.source='mairui' and b.is_suspended is false and b.close is not null and b.pre_close is not null) as ok,
    bool_or(b.source='mairui' and b.is_suspended is true) as susp
  from elig e
  left join market.daily_bars b on b.code=e.code and b.trade_date=e.d and b.adj_type='none'
  group by e.d, e.code, e.exchange
)
select d::text, exchange, count(*) as pool,
  count(*) filter (where ok) as close_ok,
  count(*) filter (where not coalesce(ok,false) and coalesce(susp,false)) as susp,
  count(*) filter (where not coalesce(ok,false) and not coalesce(susp,false)) as gap
from j group by d, exchange order by d, exchange;
```

单日也可：`bash cov.sh YYYY-MM-DD`。完整实测表见 [coverage.md](coverage.md)（查询时刻 2026-12-02 05:11:47–05:11:50 北京时间）。交易日历同窗 13 个开市日已核：11-13、16–20、23–27、30、12-01。
