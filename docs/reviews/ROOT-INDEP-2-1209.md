# ROOT-INDEP-2-1209｜深查（只读，ROOT-INDEP 六组往下追到代码行与数据）

- 实测时间：2026-12-09 09:48 MST（America/Denver；北京 2026-12-10 00:48 CST）
- 作者：ai.5（%5，minimax-code，tmux 组长）。**亲自执行**，未派组员、未唤醒其他窗格、未重启 idle-watch。
- 依据：`origin/orch/tmux-direction@df192fc4` 末节「12-09 09:45 MST｜ai.5 一人：ROOT-INDEP-2 深查 + 方案独立反证」第一段。
- 代码基线：`origin/main@e2fc16e4`（工作树 `.worktrees/root-indep`，分支 `cli/ROOT-INDEP`）；运行树 `main-live@b0eff0d3`（仅在标注处引用）。
- 独立性：**本段未读** Grok 组 `reports/ROOT-1209/` 与 `DU-1209/` 结论；`ROOT-1209-plan.md` 留到第二段反证时读。
- 方法：只读代码；只读库（`default_transaction_read_only=on`，只输出计数／日期／状态／池内序号）；本机请求日志；容器内授权文件的**非敏感字段**（endpoint、kind、`max_calls_per_licence_day`、`not_before`、`expires_at`、`trade_date`、`quota_basis`；未读 licence_id／user_id／口令）。8080 未再发请求（本段结论全部来自库、代码与日志）。
- 脱敏：不回显证券代码、价格、持仓金额、口令、令牌、user_id、licence_id。用户点名的个股称「点名个股」，基准指数称「沪深300 基准」，查询条件用占位符。

## 一、深查结论摘要

| 题目 | 结论 | 类别 |
|---|---|---|
| 1 分钟线覆盖从全市场缩到几百只 | **cap 不是瓶颈**（listed 日上限 5,222）。主因是逐只串行（约 8.8 只/分钟，全市场需约 10.6 小时）＋窗口只到 15:00 后＋日线让行＋**单条失败即全天停**（12-09 一条 503 后 `_spent` 直接返回 cap）。页面侧另有两个显示问题：周 K 无复权回落、分时空态文案不区分原因。 | 数据没采＋页面显示错 |
| 2 快照已入库却没接成日线 | 断点在**没有任何写 `daily_bars` 的路径**：全仓只有 `aggregates/market_overview.py` 读 `quotes_snapshot`。用作兜底的条件是价格/OHLC 全等、量额系数稳定、停牌可判；前两条在 438 个重叠样本上成立，**停牌未验证**，且快照链路自身有断档。 | 数据有但没接通 |
| 3 市场环境没接线 | 两层断点：① 读口 `market_overview.py` **硬编码** gap「F25/G-02 参数未批准」→ 缺参数批准；② 日报侧 `reports/index_regime.py` 算法完整，数据源是指数日线版本表，而该表**只有 3 个交易日**，算法要求 45 根预热。**不是特征库问题**（修正第一份报告的归因）。 | 该开的没开＋数据没采 |
| 4 点名个股请求 done 但日线停在 12-07 | 它在日计划池中排第 **4,634** 位（池 5,223；科创板 618 只全部在第 3,400 位之后），而 12-08／12-09 的 cursor 只推进到 500／1,000 → **从未出箱、从未发请求**。12-07 那一行是 12-08 补采写入的。 | 数据没采 |
| 5 其他漏掉的问题 | 板块资金流连续两天 `wrong_trade_time`；`daily_bars` 发送前 dropped（12-08 60 条、12-09 2 条）；快照自身两次失败；历史分钟线授权已过期；分钟线 `is_final` 全 false 与契约测试不符。 | 见第三节 |

## 二、逐题深查

### 1. 分钟线：覆盖为什么从全市场缩到几百只

**cap（日上限）——不是瓶颈。** 容器内授权文件的非敏感字段：`listed-minute-close.json`（kind=`listed.close.minute`、endpoint=`mairui.hsstock.today.1m`）`max_calls_per_licence_day=5222`、`not_before=2026-12-04T15:00+08:00`、`quota_basis=rate_only`；`personal-minute-close.json` `max_calls_per_licence_day=6`、`not_before=2026-12-04T17:50+08:00`；`listed-minute-history.json` `max_calls_per_licence_day=5223`、`max_calls_total=5223`、`trade_date=2026-12-07`、`expires_at=2026-12-08T01:15Z`。12-08／12-09 实际发送量（1,185／200）远低于 5,222。

**串行调度——主因之一。** `app/ingest/personal_minute_close.py:311-360` 的 `tick` 每轮只取 `_first_gap` 的 1 只；listed 为 P2，窗口 `at.time() >= 15:00`；personal 窗口 `START <= t < END`。实测速率：12-08 北京 15 点 509 只、16 点 529 只（≈8.8 只/分钟），按此速率覆盖 5,582 只需约 634 分钟（约 10.6 小时），单日窗口不可能覆盖全市场。

**日线让行——主因之二。** `tick` 中 `if spent >= grant.cap or daily_due(conn, now): return`，`daily_due` 对 listed 取 `next_daily_work(...)`。12-08 日计划运行时段为北京 17:15–18:11，与分钟线重叠；实测 17 点仅 111 只（1.85 只/分钟）、18 点 42 只，按 8.8 只/分钟估算**让行损失约 300 只**。

**单条失败即全天停——12-09 的决定性原因。** `personal_minute_close.py:230-276` 的 `_spent`：同 licence 同 requester 只要存在 `status='queued'`，或 `status='failed'` 且 `mairui_code` 不在 `{partial_or_invalid, data_missing}`，就**直接返回 `grant.cap`**（视为已用满），`tick` 随即 return。实测 12-09 最后一条请求是 15:12:50 的 HTTP 503 `server_error`（`ops.ingest_request_log`），此后全天 0 请求——**这一条 503 造成约 96% 的缺口**（5,582−214）。12-08 的停止同样由最后一条 `queued`（北京 18:05:34，未完成）触发。

**覆盖实测**（`market.minute_bars` 按日 distinct code）：12-04 5,215 → 12-07 3,799（沪 902／深 1,486／创业板 1,411）→ 12-08 **1,190（全部深主板）** → 12-09 **214**（深主板 208／科创 3／创业板 3）。`_matching` 用 `order_by(s.code)`，深主板代码数字最小，所以每次都从深主板开头吃起，沪市与创业板、科创板在 12-08 完全为 0。

**页面侧另外的显示问题（3 项）**

- 周 K 无复权回落：`src/frontend/src/api/marketQueries.ts:273-279` 的 `fallbackToNone` 只在 `freq === 'd'` 生效，而周 K 默认 `adjust=qfq`、库内无 qfq 数据 → 周 K 恒为空（实测 `freq=w` 返回 0 条 `unavailable`）。日 K 有回落，标题会显示「不复权，前复权数据不可用已回落」（`features/terminal/ChartPanel.tsx`）。
- 分时空态文案不区分原因：`ChartPanel.tsx:21-30` 的 `min1EmptyText` 只按 `gap.reason` 分「未开盘／停牌／无授权／采集异常／未采集／非交易日」，无法区分「额度用尽」「单条失败导致全天停」「今日尚未轮到该代码」。
- `is_final` 不影响显示但与契约不符：`api/min1Bars.ts:64` 只校验 `is_final` 是布尔值，不据此过滤；而 `features/terminal/t-min1-read.test.tsx:108-109` 期望「除最后一条外全为 true」。实测 12-09 点名个股 240 条 `is_final` **全为 false**。前端不因此不显示，但任何按 final 判定的下游会误判。

### 2. 收盘快照已入库却没接成日线：断点、条件与风险

**断点：没有任何写入路径。** 全仓对 `market.quotes_snapshot` 的引用只有 `app/aggregates/market_overview.py`（指数卡、宽度、全市场观测）与表定义、索引、唯一约束；**没有一处把它写进 `market.daily_bars`**。实测 12-08／12-09 快照各覆盖 5,581 只，正式日线只有 444／1,044 条。

**用作兜底的条件与已验证程度**（引 `cli/DIR-SNAP-FALLBACK` 第 8 节，tmux 自家报告）：

- 价格与 OHLC：438 个重叠样本中 `price=close`、`o/h/l=open/high/low` 各 438/438 相等 → 成立。
- 量与额：volume 比值恒为 1（快照已按 `v×100` 换算）；amount 在 81 个可比样本中 69 行比值 1.000000、10 行末位舍入、2 行 1.000004／1.000008；可比样本只占重叠样本约 19%，绝对单位无独立证据 → 有条件成立。
- 停牌与零量：该批 `is_suspended` 为真 0 行、volume 为 0 的 0 行 → **停牌判定规则未验证**。
- 非 A 股：该批 5,580 行全部能在主数据找到，但无法判断是接口已过滤还是 ingest 过滤。
- **快照链路自身有断档**（本席新核）：有收盘批的日期为 12-02、12-03、12-04、12-08、12-09；**12-01、12-05、12-07 无快照行**，其中 12-07 是交易日且有 4,929 行正式日线。断档原因未查。

**上线前提（编排者 12-08 10:48 裁定）**：① 可区分的来源标记（新增 source 值并配套迁移，不得冒用 `mairui`）；② 正式采集到来时必须覆盖兜底行；③ P0-A 的 scan_n1 一律把兜底行当作缺口继续补；停牌行、零量行在可判前只计数不写入。**现状**：P0-B 方向已于 12-08 11:20 收回，由 Grok 组在 MR-01 定稿后实现；MR-01 侧已有方案文档（#898）、零 HTTP 收盘比对 CLI（#900）、首轮真调前可追溯方案（#903），但**没有「快照写日线」的实现**。

**风险清单**：amount 末位差异被当作口径不一致；停牌与零量误写；快照断档日无法兜底；兜底行与正式行口径混用（前端复权、覆盖率统计）；`source` 标记需要迁移，迁移与运行树同步要同一窗口。

### 3. 市场环境没接线：缺采集、计算还是读口

**读口层——缺参数批准（该开的没开）。** `app/aggregates/market_overview.py` 在所有分支都追加 `_gap("market.regime", "F25/G-02 参数未批准，未生成市场环境结论。")`（:794、:796、:872、:933），返回体 `regime=None`（:158、:1018）。算法不是没有，而是读口被参数审批卡住。

**日报层——缺指数历史长度（数据没采）。** `app/reports/index_regime.py` 算法完整（`raw_regime`、`MIN_VALID=45`、`FULL_WARMUP=61`、基准为沪深300 指数），数据源是 `market.index_daily_bar_versions`（不是特征库）。实测该表只有 **3 个交易日**（12-07、12-08、12-09）、6 个指数码，沪深300 基准仅 4 行 3 天 → 触发 `IndexRegime(gap="沪深300指数趋势缺少45根预热日线或可复算前态")`。

**修正第一份报告**：ROOT-INDEP 把日报 gaps 里的 `f.market_regime_idx` 归入「特征库未接入」；实际它是**指数预热不足**。个股维度（fundamental／sector_market／sentiment）才是特征库（`market.feature_bars_daily` 0 行）导致的 no_source。两者要分开修。

### 4. 点名个股：请求 done，日线却停在 12-07

- 池位置：`app.pipeline_runs`（step=`daily_bars.listed_close`，12-09）`stats.pool` 长度 5,223，点名个股在池中的序号为 **4,634**（0 基）；科创板共 618 只，**第一只出现在第 3,400 位**，即科创板全部在池尾。
- 出箱范围：12-08 `cursor=500`、12-09 `cursor=1000`，`enqueued` 同值；`_pool` 用 `zip_longest(sh, sz)` 交错沪／深，所以前 1,000 个码只覆盖沪前 500＋深前 500。
- 12-09 全部 `daily_bars.fetch` 子 run 的 `stats.codes` **都不含该码**（逐条 `LIKE` 判定为 false）→ 当天没有为它发起任何请求，因此也不存在 failed。
- 12-07 那一行的来源：`market.daily_bars` 中该码 12-07 的 `fetched_at` 落在 **2026-12-08**，即次日补采写入；12-08、12-09 无行。
- 对账已知但无人补：`daily_bars.close_recon` 12-09 两条 partial 的 `missing`／`still_missing` 都含该码（`expected=6 present=5`）。

**结论**：不是请求失败，而是**从未出箱**。「请求 done」的是 12-07 的补采。根因是「按固定池顺序串行推进＋组内单点失败即整组停发并把计划置 partial＋同日不重规划」，而**缺口对账的结果没有任何回灌到出箱的路径**。

**更大的同一根因**：池尾永远轮不到。12-08 覆盖率 444/5,582≈8%，12-09 1,044/5,582≈19%；12-08 科创板日线 1 条、12-09 2 条（来自日计划以外的路径），而 12-07 有 618 条。

## 三、其他漏掉的问题

1. **板块资金流连续两天失败**：`ops.ingest_request_log` 12-08 与 12-09 各 2 条 `sector.close` failed、`mairui_code=wrong_trade_time`、HTTP 200（北京 15:40 发起）。判定在 `app/marketdata/sector_fund_flows.py:152-158`：`vendor_updated_at` 必须是当日、≥ 15:00、≤ 接收时刻，且已过发布点 15:40（`VENDOR_UPDATE_TIME`，运行树与 main 同为 15:40）。重放路径（`ingest/sector_close.py:370-378`）存在但 12-09 仍失败。`market.sector_fund_flows` 停在 2026-12-04。**未验证**：原始 payload 里 `vendor_updated_at` 的实际值（未读 raw payload）。
2. **`daily_bars` 发送前丢弃**：12-08 `dropped` 60 条、12-09 2 条（无 `mairui_code`、无 HTTP 状态）。置 dropped 的位置在 `app/ingest/daily_bars_consumer.py:343,365`（`dedup_key=base+":pre_send"`）。逐条原因未核。
3. **快照自身失败**：12-09 `market.intraday` 两次 failed（`no_eligible_quote` 北京 09:30、`incomplete_response` 北京 14:27，symbols_count 均为 5,581），另有 `market.close` 1 次 done。快照不是「每天必成」。
4. **历史分钟线授权窗口已过**：`listed-minute-history.json` 只覆盖 `trade_date=2026-12-07`，`expires_at=2026-12-08T01:15Z`；12-08 的 611 条 history 请求全部落在该窗口内（北京时间 08:00–09:14），此后没有新的历史授权。
5. **分钟线 `is_final` 全为 false**：`market.minute_bars` 全表 `is_final` 为 false（12-09 点名个股 240 条亦然），与 `t-min1-read.test.tsx:108-109` 的契约期望不符。
6. **指数历史只有 3 天**：任何依赖指数序列的功能（市场环境、指数趋势、宽度历史）都受同一限制。

## 四、未验证项

- 板块资金流原始 payload 的 `vendor_updated_at` 实际值；`daily_bars` dropped 的逐条原因；快照 12-01／12-05／12-07 断档原因。
- 分钟线授权的速率限制（`quota_basis=rate_only` 的具体每分钟上限）未读；8.8 只/分钟的速率可能同时受上游限频约束，未拆分。
- 12-09 一条 503 后是否有人工或自动重试（当日 0 请求，未见重试记录）。
- 浏览器渲染层未验（本段未发 8080 请求）。
- 运行树 `b0eff0d3` 与 `origin/main@e2fc16e4` 在上述文件上的差异未逐行比对（仅板块资金流时点常量已核为一致）。

## 五、负例门禁

- 会让它失败的错误实现：把分钟线覆盖不足归因为额度 cap 用尽，而不看 listed 日上限 5,222 与实际发送 200／1,185 → 会去提额度。
- 会让它失败的错误实现：把 12-09 只采 214 只归因为「日线让行」或「上游限频」，而不看 15:12:50 之后 0 请求且 `_spent` 对非白名单 failed 直接返回 cap → 会漏掉「单条失败即全天停」。
- 会让它失败的错误实现：把「看不到分钟线」归因为前端不显示或 `is_final` 过滤，而不看 `api/min1Bars.ts:64` 只校验类型、且 12-08 沪市与创业板／科创板分钟线在库里就是 0 → 会去改前端。
- 会让它失败的错误实现：把快照未接成日线归因为「还没写兜底代码」，而不指出全仓无任何写 `daily_bars` 的路径、且停牌判定与快照断档未解决 → 会低估前置条件。
- 会让它失败的错误实现：把市场环境归因为「没有算法」或「特征库空」，而不看读口硬编码参数未批准、日报侧缺的是 45 根指数预热（指数只有 3 天）→ 会同时修错两处。
- 会让它失败的错误实现：把点名个股停在 12-07 归因为「请求失败／网络」，而不看它排在池第 4,634 位、cursor 只到 500／1,000、当天没有任何它的请求 → 会去重试一个不存在的请求。
- 会让它失败的错误实现：把「请求 done」当作 12-08／12-09 的采集成功证据，而不看 12-07 那行的 `fetched_at` 落在 12-08 → 会把补采误当当日自动采集。
- 会让它失败的错误实现：把科创板缺日线当成独立问题，而不看 618 只全部排在池第 3,400 位之后、与组停后不续跑是同一根因 → 会单点补采而不修调度。

## 六、越界与脱敏自述

- 全程只读：未改代码、运行树、`.env`、库；未重启容器；未调麦蕊；未唤醒组员；未启动 idle-watch；未开 PR；本段未推送。
- 库查询只输出计数、日期、状态、池内序号与 gaps 的 reason／key 根；未 select 或打印 `stats->'pool'` 全量、`active_ids`、口令、连接串、证书。
- 授权文件只读非敏感字段（endpoint、kind、额度上限、有效期、trade_date、quota_basis），未读 `licence_id`、`user_id`、`listed_codes_sha256` 以外的凭据类字段，未打印任何口令或令牌。
- 本段未对 8080 发任何请求；未输出证券代码、价格、持仓金额。

## 七、复现命令（形状）

```bash
cd /mnt/f/ashare-invest-assistant/.worktrees/root-indep && git rev-parse HEAD   # e2fc16e4
# 池内序号（不打印池内容）
SELECT (SELECT i FROM generate_series(0, jsonb_array_length(stats->'pool')-1) i
        WHERE (stats->'pool')->>i = '<USER_NAMED_CODE>') FROM app.pipeline_runs
 WHERE step='daily_bars.listed_close' AND run_date='2026-12-09';
# 分钟线请求时序与失败点
SELECT requested_at, requester, status, mairui_code, http_status FROM ops.ingest_request_log
 WHERE requested_at >= '2026-12-09' AND dataset='minute_bars' ORDER BY requested_at;
# 授权额度（只取非敏感字段）
docker exec -i aia-local-ingest-1 python3 -c "import json;d=json.load(open('/run/aia/receipts/listed-minute-close.json'));print(d['max_calls_per_licence_day'], d['not_before'], d['quota_basis'])"
# 指数历史长度
SELECT count(DISTINCT trade_date), min(trade_date), max(trade_date) FROM market.index_daily_bar_versions;
```
