# TB-22｜8080 现场「每天可用」四项只读验收

- 执行：ai.2，2026-12-08 02:09–02:11 MST（北京 17:09–17:11）。
- 验收判据：`origin/main@07c44512775200d96ecf390d52ca36d262b7d912` 的 `docs/milestones/daily-usable.md`；`origin/docs/T-A1208-MILESTONE-DOC` 仅作现状参考。
- 8080 运行树：`9414a26568bc7bbe5893f932c98d7266b125f2a4`；数据库版本 `0058`；8 个 `aia-local` 服务均 healthy。
- 方法：无 cookie、无会话的 HTTP GET；数据库仅 READ ONLY 聚合；日志仅提取固定原因。未登录、未读/输入密码、未写库、未真调麦蕊、未重启、未改运行树或 HALT。

## 总结论

**四项均不能据此签署“每天可用”。** 页面 SPA 路由和健康入口可达，但全部业务 API 的匿名结果都是 401 `AUTH_REQUIRED`；按派单要求，需登录的页面数据、交互和 SSE 均标为「需登录、未测」。实时后端供数已恢复是独立证据，不等于本人页面已验收。市场概览另缺当日正式日线和指数版本，不能判为完整可用。

| 项目 | 功能/路由现场证据 | 真实数据与时戳 | 报错/空数据 | 本轮结论 |
|---|---|---|---|---|
| 实时行情 | `/terminal` 200；`/quotes`、`/terminal`、`/today`、`/stream` 均 401 | 当日快照 5,581 码，max(ts)=北京 15:05:06，max(fetched_at)=15:06:17；最近 `market.close` 请求 15:05:13 done/HTTP 200 | 匿名 API 为 `AUTH_REQUIRED`；本人页面与 SSE 未测 | **后端快照恢复；本人功能需登录、未测，不放行** |
| 市场概览 | `/market`、`/market/overview` 200；概览和板块 API 均 401 | 当日正式 `daily_bars`=0、指数版本=0；行业/概念资金流最后交易日均为 12-04 | 当日正式供数为空，资金流不是当日；匿名 API `AUTH_REQUIRED` | **供数不完整；本人功能需登录、未测，不放行** |
| 禁投冷静期 | `/restrictions` 200；`GET /restrictions` 401 | 未读取本人记录，无数据时戳 | `AUTH_REQUIRED`；新增、删除、到期重读和候选重判未做 | **需登录、未测，不放行** |
| 复盘页 | `/reviews` 200；`GET /reviews` 401 | 未读取本人笔记/版本，无数据时戳 | `AUTH_REQUIRED`；保存、修订、旧版和证据重读未做 | **需登录、未测，不放行** |

## HTTP 实测矩阵

观测起点 `2026-12-08T09:09:37.649698Z`。所有页面响应均为相同 SPA HTML（1,661 bytes，标题「A股投资研究与决策助手」）；因此 200 只证明网关和路由回退可达，不证明已登录组件渲染成功。

| 请求 | HTTP | 脱敏结果 |
|---|---:|---|
| `/api/v1/health` | 200 | `status/db/redis/ingest=ok` |
| `/api/v1/health/ready` | 200 | `status/db/redis/ingest=ok` |
| `/terminal` | 200 | SPA HTML |
| `/market` | 200 | SPA HTML |
| `/market/overview` | 200 | SPA HTML |
| `/restrictions` | 200 | SPA HTML |
| `/reviews` | 200 | SPA HTML |
| `/api/v1/quotes?codes=600000.SH` | 401 | `AUTH_REQUIRED / 未登录或会话已过期` |
| `/api/v1/terminal` | 401 | 同上 |
| `/api/v1/today` | 401 | 同上 |
| `/api/v1/stream` | 401 | 同上 |
| `/api/v1/market/overview` | 401 | 同上 |
| `/api/v1/market/sector-flows?kind=industry` | 401 | 同上 |
| `/api/v1/restrictions` | 401 | 同上 |
| `/api/v1/reviews` | 401 | 同上 |

本轮没有 5xx。401 是正确的匿名认证边界，不算业务数据通过，也不把它误判为功能故障。

## TB-03 实时链复核（已并入本单）

### 快照：恢复结论仍成立，闭市后停更是正常

北京 12-08 当日 `market.quotes_snapshot`：

- **969,890 行 / 5,581 码**；BJ 358、SH 2,318、SZ 2,905。
- `max(ts)=2026-12-08T07:05:06Z`（北京 **15:05:06**），`max(fetched_at)=07:06:17.922781Z`（北京 **15:06:17**）。
- 最近请求为 15:05:13 `market.close / done / HTTP 200`；此前 `market.intraday` 也成功。
- 17:09 后日志持续为 `实时行情跳过：交易时段为 closed`。STOP/shared/listed/routine 文件门均 absent，近 120 分钟 `STOP_or_halt_present=0`、`shared_rate_limited=0`。闭市后无新快照是正常调度，不是旧故障复发。

### 当日分时：已有实收，但不能称完整恢复

- 北京 12-08 `minute_bars` 当前 **1,038 码 / 249,110 行**，全部 SZ；1,033 码各 240 行，原 TB-16 的 5 码仍各 238 行。
- 最近成功请求为北京 **16:59:55**，done/HTTP 200/complete；max(fetched_at) 同为 16:59:55。
- 17:00 后 listed close minute 出现 `EgressDenied reason=higher_priority_pending`；至 17:10 的日志聚合计数为 144。这是高优先级任务让行，不是 STOP/HALT 或上游 103/429，但实际结果是分时覆盖仍未完成。
- `market.realtime_quotes=0` 与 `market.minute5_bars=0` 仍是无现行写入方/TDX 专用表的预期空态，不能作为麦蕊实时恢复判据。

因此对 AI5-RT-DIAG 与 TB-03 的更新是：**快照恢复已成立；分时已从“未开窗”推进到“有当日实收”，但覆盖未完成且当前受优先级让行；闭市正常与供数缺口必须分开。**

## 市场概览供数空态

只读聚合没有输出任何行情数值或用户标识：

```text
index_daily_bar_versions: total=0, max_trade_date=null, max_seen_at=null
2026-12-08 formal daily_bars: rows=0, codes=0, max_fetched_at=null
sector_fund_flows industry: rows=496, max_trade_date=2026-12-04
sector_fund_flows concept:  rows=562, max_trade_date=2026-12-04
trading_calendar 2026-12-08: is_open=true
```

这些后台数据不能替代登录后的 `/market/overview` 响应断言，但足以否定“当日正式概览供数完整”。指数、宽度和板块在实际页面如何呈现仍为「需登录、未测」。

## 未验证/风险

1. 未使用任何现有浏览器会话，未验证本人首次加载、数据标签、图表、SSE、断线恢复，以及 restrictions/reviews 的本人读写交互。
2. 未做 POST/DELETE，未读取个人限制、笔记、版本、持仓或成交，符合只读红线。
3. 新版里程碑文档指出 8080 尚缺 #883 客户端补丁；本轮 SPA 200 不能证明该 stale 恢复行为，需另在登录验收中核对。
4. 当日正式日线、指数版本和分时完整覆盖仍是供数缺口；本报告只记录，不执行补采或清闩。


## Beat 后复查（TB-23）

- 固定复查时刻：2026-12-08 **02:48:08 MST** / 北京 **17:48:08**（数据库 `clock_timestamp=2026-12-08T09:48:08.901012Z`），晚于 17:15 日线 Beat。
- 方法：与 TB-22 相同的 READ ONLY 聚合；未登录、未写库、未真调麦蕊、未改运行树或清 HALT。

| 数据项 | 最新交易日 | 最新交易日行数 | 12-08 当日行数/码数 | 最新采集时标（北京） | Beat 后判定 |
|---|---|---:|---:|---|---|
| 正式日线（`daily_bars`，mairui/none） | **2026-12-08** | **13** | 13 / 13 | 17:47:55；13 行均不早于 17:10 | **已补上，采集仍在推进**；不是 TB-22 所见的持续零行 |
| 指数版本（`index_daily_bar_versions`） | **2026-12-08** | **1** | 1 / 1 | 17:45:23；全表共 2 行 | **已补上首个当日版本**；完整指数覆盖仍未证明 |
| 行业板块资金流 | 2026-12-04 | 496 | **0 / 0** | 最近 fetched_at 仍为 12-04 19:28:35 | **真缺**：Beat 后仍无当日行 |
| 概念板块资金流 | 2026-12-04 | 562 | **0 / 0** | 最近 fetched_at 仍为 12-04 19:28:52 | **真缺**：Beat 后仍无当日行 |

17:47–17:48 的 `daily_bars` 请求连续为 `ingest / done / HTTP 200`，最近一笔 17:48:08，和当日行数增长相互印证。由此修正 TB-22 的时序解释：

1. **正式日线与指数版本的“当日为空”是验收早于 Beat 的时序现象，不应据此要求后端修复。** 但当前仅 13 行日线、1 行指数版本，仍不能扩写成全市场覆盖完成或概览已可用。
2. **行业与概念板块资金流在 Beat 后仍停留于 12-04，属于真实数据缺口。** 后续应单独诊断其供数/调度与授权，不与日线、指数混为同一根因；本单不修改实现。
3. 页面与正式 `/market/overview` 响应仍为「需登录、未测」；本次 SQL 只判定供数是否到达，不替代本人概览结构、空态和页面验收。
