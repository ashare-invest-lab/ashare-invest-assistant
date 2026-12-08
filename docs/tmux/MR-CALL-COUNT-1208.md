# MR-CALL-COUNT-1208｜麦蕊每日调用量只读计数（改前基线）

- 执行：ai.3｜完成：2026-12-08 10:54 MST（丹佛）
- 派单：`origin/orch/tmux-direction@3ef40bbc` 最新一节（编排者 2026-12-08 10:40 MST 直派）
- 服务的主线：日线每天自动采齐；给 M1208-MR-01（能批量绝不逐只）提供「改前」真实数字
- 分支：`cli/MR-CALL-COUNT`，父提交 `origin/main@5092b115`
- 数据时点：2026-12-09 01:44–02:00 北京；全部在只读事务里完成
- 统计范围：最近 5 个交易日（北京 2026-12-02、12-03、12-04、12-07、12-08），另附 12-05（六）、12-06（日）
- 计数边界：只统计正式 ingest 单出口；不调麦蕊，不读证书/密钥/口令，不写库，不动运行树和 HALT；报告只给计数，不含真实证券代码

## 〇、结论（先看这里）

1. **五个交易日实发 HTTP 约 20,699 次**（含两处下限口径）：12-02 约 792、12-03 约 1,046、12-04 5,471、12-07 0、12-08 13,390。12-08 一天占这五天的 64.7%。
2. **12-07（HALT 日）正式出口 0 次**，只有 1 次预发送拒绝（未发）。**12-05（周六）反而实发 7,886 次**：日线回填 2,745、历史 1 分钟 4,356、京市 779、个股资金流 6；12-06（周日）0 次。
3. **日线请求绝大部分不在当天**：五个交易日的 `daily_bars.history` 共 10,672 次，其中 7,912 次（74.1%）在补更早的交易日。12-08 的 6,997 次里，只有 84 次（1.2%）是 12-08 当天；4,925 次补 12-07、1,528 次重取 12-01、438 次重取 12-02。
4. **当日日线「收盘 → 全市场采齐」**（按只数达到收盘快照规模）：
   - 12-04：12-05 11:22:44 采齐，收盘后 **20h22m44s**；
   - 12-02、12-03：到 **12-08 04:35:30** 才补齐全市场规模，分别 **133h35m30s / 109h35m30s**；
   - 12-07：到 12-08 19:46:15 仍只有 **4,928/5,580（88.3%）**，未采齐；
   - 12-08：到 19:35:10 只有 **438/5,580（7.9%）**，未采齐。
5. **收盘快照 api-245 与正式日线同日都有数据的 4 天**（12-02、03、04、08）：交集分别 5,574 / 5,574 / 5,572 / 438；12-08 快照收盘批 5,580 只、正式日线 439 只，只快照 5,142、只日线 1（指数）。12-07 没有快照批。
6. **慢不在上游限频**：可计数部分的逐分钟峰值只有 6、6、21、0、20 次/分钟（12-02/03/04/07/08），远低于任何上游限额；慢在逐只、时序和补采编排。

## 一、口径、来源与接口映射

**时区。** 全文日期与时刻均为北京（Asia/Shanghai）；MST 只用于执行时间。

**「实发次数」定义。** `ops.ingest_request_log` 里一次 wire 尝试算一次，包括 `done`、`failed`，以及窗口内未结算的 `queued`（只有 1 条，见下）；`dedup_key` 以 `:pre_send` 结尾的是预发送标记，**没有发送**，不计入（本窗口 4/1/60 条，见第三节注）。本窗口没有 `wire_reject` 的 `dropped` 行。

| 接口 | endpoint_key / 回执 endpoint | 路径 | 计数来源 |
|---|---|---|---|
| api-247 沪深正式日线历史 | `daily_bars.history` | `/hsstock/history/{code}/d/n` | 请求日志（dedup 第 2 段可 join `app.daily_bars_outbox.id`） |
| api-297 京市日线 | `/bj/history/{code}/d/n/` | `/bj/history/{code}/d/n` | `market.raw_payloads` 的 status=200 回执（请求日志无此 endpoint_key） |
| api-367 当日分钟 | `mairui.hsstock.today.1m` | `/hsstock/today/{code}/1` | 请求日志 |
| api-337 历史 1 分钟（Pro） | `mairui.hsstock.pro.history.1m` | `/hsstock/pro/history/{code}/1/n` | 请求日志 |
| api-245 全市场快照 | `mairui.ssjy_all` | `/hsrl/ssjy/all` | 请求日志；`market.quotes_snapshot` 批次做交叉核对 |
| api-248 个人盘中报价 | 无（日志里没有该 endpoint_key） | `/hsrl/ssjy_more` | `market.quotes_snapshot` 的个人写入批：每批 ≤6 行、单 licence、20 只/请求 → **每批 ≥1 次成功请求**；失败轮次无记录，故是下限 |
| api-113 行业资金流 | `/hibk/zjhhy` | `/hibk/zjhhy` | 请求日志（`raw_payloads` 回执数一致） |
| api-114 概念资金流 | `/hibk/gnbk` | `/hibk/gnbk` | 请求日志（`raw_payloads` 回执数一致） |
| api-251 指数目录 | `index_bars.list` | `/hsindex/list` | 请求日志（`raw_payloads` 回执数一致） |
| api-254 指数历史 | `index_bars.history` | `/hsindex/history/{code}/d` | 请求日志（`raw_payloads` 回执数一致） |
| api-273 个股资金流 | `mairui.stock_fund_flow.history` | `/hsstock/history/transaction/{code}` | 请求日志（`raw_payloads` 回执数一致） |

**其他来源。** `app.daily_bars_outbox` 用于把 api-247 请求归到目标交易日与 `batch_kind`；`market.daily_bars` 用于最终覆盖和 `fetched_at`；`ops.mairui_egress_limits` 是出口累计计数器，只做量级核对，不能按日拆分（见第七节）。

## 二、每交易日 × 每接口实发次数（HTTP 尝试，含失败）

| 接口 | 12-02 三 | 12-03 四 | 12-04 五 | 12-07 一 | 12-08 二 | 5 日合计 |
|---|---:|---:|---:|---:|---:|---:|
| api-247 沪深日线 | 6 | 6 | 3,663 | 0 | 6,997 | 10,672 |
| api-245 全市场快照 | 2 | 178 | 70 | 0 | 174 | 424 |
| api-367 当日分钟 | 0 | 0 | 860 | 0 | 1,191 | 2,051 |
| api-337 历史 1 分钟 | 0 | 0 | 0 | 0 | 3,808 | 3,808 |
| api-113 行业资金流 | 0 | 0 | 1 | 0 | 1 | 2 |
| api-114 概念资金流 | 0 | 0 | 1 | 0 | 1 | 2 |
| api-251 指数目录 | 0 | 0 | 1 | 0 | 1 | 2 |
| api-254 指数历史 | 0 | 0 | 0 | 0 | 1 | 1 |
| api-273 个股资金流 | 0 | 0 | 0 | 0 | 0 | 0 |
| api-297 京市日线（回执下限） | 0\* | 0\* | 1 | 0 | 368 | 369 |
| api-248 个人报价（批次下限） | ≥784 | ≥862 | ≥874 | 0 | ≥848 | ≥3,368 |
| **合计（含下限）** | **792** | **1,046** | **5,471** | **0** | **13,390** | **20,699** |

注：
- 失败次数已含在上表：12-02 api-245 1（HTTP 200，`bulk_close_unconfirmed`）；12-03 api-245 1（HTTP 200，`no_eligible_quote`）；12-04 api-247 4（1×503＋3×网络未定）、api-367 1（503）、api-245 2（1×HTTP 200 无资格、1×网络未定）、api-251 1（HTTP 200，payload 无效）；12-08 api-247 12（1×503＋11×网络未定）、api-367 5（HTTP 200，部分/非法）、api-337 9（2×HTTP 200、7×网络未定）、api-113/114 各 1（HTTP 200，`wrong_trade_time`）。
- 12-04 api-367 的 860 = 853 listed + 6 personal + 1 failed；12-08 的 1,191 = 1,185 done + 5 failed + 1 queued（未结算）。
- `\*` 12-02/03 京市没有回执行，不等于 0 次：这两天京市行是 12-05 才补的（见第五节），只是 `raw_payloads` 里没有 12-02/03 的回执（该表最早一行是 12-04 19:28 北京）。
- api-248 的 784/862/874/848 是「成功写入批次数」，每批至少对应 1 次成功 HTTP；个人池只有 1 个 licence、每批最多 6 行，按 20 只/请求不会拆组，所以约等于请求数；失败轮次无法从任何回执计数。

**来源查询（A）。**

```sql
SELECT (requested_at AT TIME ZONE 'Asia/Shanghai')::date AS bj_day, endpoint_key,
       count(*), count(*) FILTER (WHERE status='done'), count(*) FILTER (WHERE status='failed'),
       count(*) FILTER (WHERE status='queued')
FROM ops.ingest_request_log
WHERE requested_at >= timestamptz '2026-12-02 00:00+08' AND requested_at < timestamptz '2026-12-09 00:00+08'
  AND dedup_key NOT LIKE '%:pre_send'
GROUP BY 1,2 ORDER BY 1,2;
```

api-248 来源：`market.quotes_snapshot` 按 `batch_id` 分组，`count(*) < 50` 的批次数（见第五节查询 D）；全部行只有一个 `source_licence_id`。

## 三、补充：两个非交易日与预发送拒绝

| 接口 | 12-05 六 | 12-06 日 |
|---|---:|---:|
| api-247 沪深日线 | 2,745 | 0 |
| api-337 历史 1 分钟 | 4,356 | 0 |
| api-297 京市日线（回执） | 779 | 0 |
| api-273 个股资金流 | 6 | 0 |
| 其他接口 | 0 | 0 |
| **合计** | **7,886** | **0** |

- 12-05 的 2,745 次日线请求的目标日：12-02 62 次、12-03 120 次、12-04 2,563 次；4,356 次历史 1 分钟与 779 次京市也都是历史补采。周末这 7,886 次接近五天交易日总量（20,699）的 38%。
- 预发送拒绝（`pre_send`，未发 HTTP）：12-04 4 次、12-07 1 次、12-08 60 次，均为 api-247。

## 四、api-247 请求按「目标交易日」拆分

| 发出日（北京） | 目标 11-30 | 目标 12-01 | 目标 12-02 | 目标 12-03 | 目标 12-04 | 目标 12-07 | 目标 12-08 | 合计 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 12-02 | 0 | 0 | 6（daily） | 0 | 0 | 0 | 0 | 6 |
| 12-03 | 0 | 0 | 0 | 6（daily） | 0 | 0 | 0 | 6 |
| 12-04 | 0 | 0 | 0 | 999（backfill） | 2,658（backfill）＋6（daily） | 0 | 0 | 3,663 |
| 12-07 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| 12-08 | 15（backfill） | 1,528（backfill） | 438（backfill） | 7（backfill） | 0 | 4,925（backfill） | 78（backfill）＋6（daily） | 6,997 |

**来源查询（B、C）。** 请求日志按 `dedup_key` 第 2 段 join `app.daily_bars_outbox.id` 取 `trade_date`、`batch_kind`；过滤条件同第二节。

要点：
- 12-08 的日线调用里 4,925 次（70.4%）在补 12-07；只有 84 次（1.2%）对应当天。
- 12-08 有 1,528 次目标 12-01、438 次目标 12-02、15 次目标 11-30、7 次目标 12-03，都是更早交易日的重取/补采。
- 12-04 有 999 次（27.3%）在补 12-03。

## 五、当日日线覆盖与「收盘 → 全市场采齐」耗时

**口径。** 沪深用「请求日志里每个 code 对目标日 D 的首次成功（done）api-247 请求」作为首次取得时间（该请求的 `start..end` 覆盖 D）；京市用 `market.daily_bars` 的 `fetched_at`（api-297 路径）。「参照规模」取当日收盘快照批的 distinct code 数；12-07 没有快照，用 12-08 收盘批的 5,580 只作参照。百分比只是规模对照，集合差异见第六节。

| 交易日 | 收盘 | 当日 23:59 前覆盖 | 沪深正式日线只数 | 京市价格行只数 | 合计股票 | 参照规模 | 50% | 90% | 99% | 最后一只/最后写入 | 收盘→采齐 | 采齐? |
|---|---|---:|---:|---:|---:|---:|---|---|---|---|---|---|
| 12-02 | 15:00 | 6（0.1%） | 5,223 | 356 | 5,579 | 5,575 | 12-05 01:01 | 12-05 19:14 | 12-08 02:18 | 12-08 04:35:30 | 133h35m30s | 是（12-08 才齐） |
| 12-03 | 15:00 | 6（0.1%） | 5,223 | 356 | 5,579 | 5,575 | 12-05 00:05 | 12-05 03:56 | 12-05 19:12 | 12-08 04:35:30 | 109h35m30s | 是（12-08 才齐） |
| 12-04 | 15:00 | 2,660（47.7%） | 5,221 | 358 | 5,579 | 5,575 | 12-04 22:38 | 12-05 03:38 | 12-05 05:03 | 12-05 11:22:44 | 20h22m44s | 是 |
| 12-07 | 15:00 | 0（0%） | 4,920 | 8 | 4,928 | 5,580 | 12-08 09:06 | 12-08 19:04 | 12-08 19:42 | 12-08 19:46:15 | 28h46m15s | 否（88.3%） |
| 12-08 | 15:00 | 438（7.9%） | 81 | 357 | 438 | 5,580 | — | — | — | 19:35:10（京市）/ 18:10:25（沪深） | 4h35m10s | 否（7.9%） |

注：
- 50%/90%/99% 分位只对沪深 api-247 的首次成功时间计算；京市单独看 `fetched_at`：12-02 的京市 12-05 08:32–18:41、12-03 的京市 12-04 19:47–12-05 18:41、12-04 的京市 12-05 05:53–11:22、12-07 的京市 12-08 00:46–00:47、12-08 的京市 17:45–19:35。
- 12-02/03 的「合计」已达到/略超收盘快照规模，但集合不完全相同（「只日线」5–7 只，「只快照」1–3 只），见第六节；因此写「按只数达到」而不是「逐只完全相同」。
- 12-08 的沪深只数不含 1 只指数行（`mairui_index`）；12-07 同。12-02/03/04 的沪深只数含 5/1/0 只 `tdx_local` 本地导入行（无 HTTP）。
- 12-07 的两波补采：12-08 00:23–09:14 约 2,541 只沪深，12-08 12:00–13:00 约 48 只，12-08 15:00–19:46 约 2,331 只（含 S2 的 2,380 只批次）；京市 8 只只在 00:46 补到。
- 12-08 当日计划了 501 个 `app.daily_bars_outbox` 项：78 done（其中 1 条个人例行，最终发 6 次）、422 个 `listed_group_stopped`（请求日志里没有对应 wire 行，按未发计）、1 个网络失败；另有 60 次 `pre_send` 拒绝。当日正式出口只为 12-08 发出 84 次日线请求，覆盖 81 只沪深股（另 1 只指数）；京市另走 api-297，当日共 368 次回执，其中 357 次在 17:45–19:35 写入 12-08 的 357 只价格行、11 次在 00:43 补 12-07 的京市行。

**来源查询（D、E、F、H）。** 覆盖只数来自 `market.daily_bars`（`trade_date=D AND adj_type='none'`，按 `right(code,3)` 分交易所）；京市 `fetched_at` 的 min/max 同表；首次成功时间用请求日志按 `split_part(dedup_key,':',3..5)` 解析 code/start/end 后归到 D，再按 code 取 `min(requested_at)`。分位用 `percentile_cont` 对 epoch 秒计算。

## 六、收盘快照 api-245 与正式日线同日覆盖

「收盘批」取当日最后一个 ≥4,000 行的快照批次（与请求日志里 `requester='market.close'` 的时刻对齐）；12-02 只有 1 个全市场批（16:00 收盘）；12-03 有 09:31–14:56 的盘中批 + 15:05 收盘批；12-04 只有 09:31–10:58 的盘中批 + 20:22 收盘批；12-08 有 09:31–14:56 盘中批 + 15:06 收盘批；12-07 全天没有快照。

| 交易日 | 收盘批写入时刻 | 快照只数 | 日线只数（全来源） | 交集 | 只快照 | 只日线 |
|---|---|---:|---:|---:|---:|---:|
| 12-02 | 16:00:36 | 5,575 | 5,579 | 5,574 | 1 | 5 |
| 12-03 | 15:05:30 | 5,575 | 5,579 | 5,574 | 1 | 5 |
| 12-04 | 20:22:46 | 5,575 | 5,579 | 5,572 | 3 | 7 |
| 12-07 | 无快照 | — | 4,929（含指数 1） | — | — | — |
| 12-08 | 15:06:17 | 5,580 | 439（含指数 1） | 438 | 5,142 | 1 |

12-08 按交易所（快照 / 日线 / 交集）：沪 2,318 / 42（含指数 1）/ 41；深 2,904 / 40 / 40；京 358 / 357 / 357。即当天快照独有 5,142 只，主要集中在沪、深；日线独有 1 只是指数。

**来源查询（G）。** `market.quotes_snapshot` 按 `batch_id` 分组取 `count(*)>=4000` 的当日最后一批，与 `market.daily_bars`（同日、`adj_type='none'`）按 code 求交。

## 七、交叉核对与已知盲区

**出口累计计数器（ops.mairui_egress_limits，只做量级核对）。** 截至 2026-12-08 19:46:17 北京：provider `http_attempts`=30,629、`quota_units`=30,629；history 26,700；licence 30,629。它是累计值，不能按日/接口拆分。本次 12-02 至 12-08 的全口径统计约 28,585 次（含 api-248 下限），差约 2,044 次，与请求日志最早一行 2026-12-02 15:55:51 北京（更早的流量不在日志里）方向一致；只能说明量级对得上，不作为逐日数字。

**回执互证。** `market.raw_payloads` 里 `/hibk/zjhhy`、`/hibk/gnbk`、`/hsindex/list/`、`/hsindex/history/{code}/d/`、`/hsstock/history/transaction/{code}/` 的条数与请求日志逐项一致；京市 `/bj/history/{code}/d/n/` 是 1,148 条（12-04 1、12-05 779、12-08 368）。

**盲区。**
- api-248 不在请求日志：上表是「成功写入批次」下限；失败/空响应轮次无法计数。
- 京市 api-297 只有 `raw_payloads` 回执（12-04 起）；12-02/03 的京市行由 12-05 补采写入，但回执不在表里，不能用 0 当「没调」。
- 请求日志最早一行是 2026-12-02 15:55:51 北京，之前的历史不在库内；五个交易日的日志接口数据完整，12-02 开盘到 15:55 之间若有失败重试无法从日志补出（快照显示 12-02 开盘段没有全市场批，只有个人批）。
- 只统计正式 ingest 单出口。P0-C 审计（`cli/P0-C-READONLY@dc39067a`）已核：近 7 天没有成功的旁路直连麦蕊请求；`snap_once.py` 在 12-08 04:53 有一次人工执行，`NO_LICENCE_ENV`，发送 0 次、未重试。旁路脚本即使另发也不在回执里，本报告无法覆盖。
- 「首次成功请求」是日志口径的近似：成功请求也可能返回空/停牌，或写入被后续修订覆盖；`market.daily_bars.fetched_at` 是最后一次写入时间，不等于首次。对 12-02/03 的 100% 判断以「请求日志首次成功 + 最终只数」共同核对，最终写入时刻与首次时刻一致（都在 12-08 04:35）。

## 八、给 M1208-MR-01 的对照数字（只列事实）

- 五日逐日总发：792 / 1,046 / 5,471 / 0 / 13,390。
- 五日 api-247 共 10,672 次；其中 74.1% 补更早的交易日；单日最高 6,997 次（12-08），当天自身的只有 84 次。
- 当日从收盘到全市场规模：12-04 20h22m；12-02/03 分别 133h36m、109h36m（跨 5 个/4 个交易日）；12-07、12-08 到统计时点仍未采齐（88.3% / 7.9%）。
- 收盘快照每天 1 个全市场批（12-02 仅 1 次成功收盘批；12-03/04/08 有盘中批 + 收盘批），单批约 5,575–5,580 只；12-08 快照 5,580 只 vs 正式日线 439 只。
- 可计数部分的分钟峰值 20–21 次/分钟，远低于上游额度；时间花在逐只、慢速时序和多轮补采上。

## 九、只读与越界检查

- 全程只读：`docker exec -i aia-local-postgres-1 psql -X ... --single-transaction`，`PGOPTIONS='-c default_transaction_read_only=on'`，只有 SELECT / WITH。
- 未调麦蕊，未读证书/密钥/口令，未写库，未改运行树，未动 HALT，未删除任何文件，未合入 main、未部署。
- 报告与回执不含真实证券代码、持仓、价格、连接串或证书内容；api-248 用快照批次反推，京市用回执 endpoint 聚合。
- 工作树：`/mnt/f/ashare-invest-assistant/.worktrees/MR-CALL-COUNT`，分支 `cli/MR-CALL-COUNT`，基于 `origin/main@5092b115`；本单只新增本文件。

## 附录：复现查询（只读）

统一入口：`docker exec -i -e 'PGOPTIONS=-c default_transaction_read_only=on' aia-local-postgres-1 psql -X -qAt -F '|' -U aia -d aia -v ON_ERROR_STOP=1`，每条都在只读事务内执行。

**(B/C) api-247 按目标交易日拆分**

```sql
WITH r AS (
  SELECT (requested_at AT TIME ZONE 'Asia/Shanghai')::date AS bj_day,
         CASE WHEN endpoint_key='daily_bars.history' AND dedup_key LIKE 'transport:%'
              THEN split_part(dedup_key, ':', 2)::uuid END AS item_id
  FROM ops.ingest_request_log
  WHERE requested_at >= timestamptz '2026-12-02 00:00+08'
    AND requested_at <  timestamptz '2026-12-09 00:00+08'
    AND endpoint_key='daily_bars.history' AND dedup_key NOT LIKE '%:pre_send'
)
SELECT r.bj_day, o.trade_date AS target_date, o.batch_kind, count(*)
FROM r LEFT JOIN app.daily_bars_outbox o ON o.id = r.item_id
GROUP BY 1,2,3 ORDER BY 1,2,3;
```

**(D) api-248 下限：快照个人批 / 全市场批**

```sql
WITH b AS (
  SELECT batch_id, min(fetched_at) AS f, count(*) AS n
  FROM market.quotes_snapshot
  WHERE fetched_at >= timestamptz '2026-12-01 00:00+08'
    AND fetched_at <  timestamptz '2026-12-09 00:00+08'
  GROUP BY 1
)
SELECT (f AT TIME ZONE 'Asia/Shanghai')::date AS bj_day,
       count(*) FILTER (WHERE n <  50) AS personal_batches_ge_1_req,
       count(*) FILTER (WHERE n >= 4000) AS market_batches
FROM b GROUP BY 1 ORDER BY 1;
```

**(E) 京市 api-297 回执**

```sql
SELECT (fetched_at AT TIME ZONE 'Asia/Shanghai')::date AS bj_day, count(*)
FROM market.raw_payloads
WHERE endpoint='/bj/history/{code}/d/n/' AND status='200'
  AND fetched_at >= timestamptz '2026-12-01 00:00+08'
  AND fetched_at <  timestamptz '2026-12-09 00:00+08'
GROUP BY 1 ORDER BY 1;
```

**(F) 正式日线覆盖（按交易所）**

```sql
SELECT trade_date, right(code,3) AS exch, count(*),
       count(*) FILTER (WHERE volume IS NULL) AS vol_null
FROM market.daily_bars
WHERE trade_date BETWEEN date '2026-12-02' AND date '2026-12-08' AND adj_type='none'
GROUP BY 1,2 ORDER BY 1,2;
```

**(G) 收盘快照 vs 同日正式日线**

```sql
WITH b AS (
  SELECT batch_id, min(fetched_at) AS f, count(DISTINCT code) AS codes
  FROM market.quotes_snapshot
  WHERE fetched_at >= timestamptz '2026-12-01 00:00+08'
    AND fetched_at <  timestamptz '2026-12-09 00:00+08'
  GROUP BY 1
), last_full AS (
  SELECT DISTINCT ON ((f AT TIME ZONE 'Asia/Shanghai')::date)
         (f AT TIME ZONE 'Asia/Shanghai')::date AS d, batch_id, f, codes
  FROM b WHERE codes >= 4000
  ORDER BY (f AT TIME ZONE 'Asia/Shanghai')::date, f DESC
), snap AS (
  SELECT lf.d, s.code FROM last_full lf
  JOIN market.quotes_snapshot s ON s.batch_id=lf.batch_id GROUP BY 1,2
), daily AS (
  SELECT trade_date AS d, code FROM market.daily_bars
  WHERE trade_date BETWEEN date '2026-12-02' AND date '2026-12-08' AND adj_type='none'
)
SELECT lf.d, lf.f AT TIME ZONE 'Asia/Shanghai' AS close_batch_time, lf.codes,
       (SELECT count(*) FROM daily WHERE daily.d=lf.d) AS daily_codes,
       (SELECT count(*) FROM snap JOIN daily USING (d, code) WHERE snap.d=lf.d) AS both
FROM last_full lf ORDER BY lf.d;
```

**(H) 首次成功 api-247 请求的分位与最后时刻**

```sql
WITH req AS (
  SELECT split_part(dedup_key,':',3) AS code,
         split_part(dedup_key,':',4)::date AS st,
         split_part(dedup_key,':',5)::date AS et,
         requested_at
  FROM ops.ingest_request_log
  WHERE endpoint_key='daily_bars.history' AND status='done' AND dedup_key LIKE 'transport:%'
), days AS (
  SELECT gs::date AS d FROM generate_series(date '2026-12-02', date '2026-12-08', interval '1 day') gs
  WHERE extract(isodow from gs) < 6
), cov AS (
  SELECT days.d, req.code, min(req.requested_at) AS first_at
  FROM days JOIN req ON req.st <= days.d AND req.et >= days.d
  GROUP BY 1,2
)
SELECT d, count(*),
       min(first_at) AT TIME ZONE 'Asia/Shanghai',
       to_timestamp(percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch from first_at))) AT TIME ZONE 'Asia/Shanghai',
       to_timestamp(percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch from first_at))) AT TIME ZONE 'Asia/Shanghai',
       to_timestamp(percentile_cont(0.99) WITHIN GROUP (ORDER BY extract(epoch from first_at))) AT TIME ZONE 'Asia/Shanghai',
       max(first_at) AT TIME ZONE 'Asia/Shanghai'
FROM cov GROUP BY d ORDER BY d;
```

**(J) 出口累计计数器**

```sql
SELECT scope, http_attempts, quota_units, finished_at AT TIME ZONE 'Asia/Shanghai'
FROM ops.mairui_egress_limits ORDER BY scope;
```

表 `ops.ingest_request_log` 的最早/最晚行：

```sql
SELECT min(requested_at) AT TIME ZONE 'Asia/Shanghai',
       max(requested_at) AT TIME ZONE 'Asia/Shanghai'
FROM ops.ingest_request_log;
```
