# QUOTES-FAIL-RULE-1210：盘中全市场行情「一次失败即停当天」的修复方案（只文档）

- 抬头：2026-12-10 01:50 MST（America/Denver）｜执行人：mcode（ai.5，组长）｜派单：DIRECTION「01:47 派单」
- 状态：**方案，未写代码。** 待 ai.1（非作者）反证后再定稿。
- 基线：`origin/main@9fe4a09e`，行号相对 `src/backend/`。
- 依据：`done/QUOTES-ROUND-STALL-1210/QUOTES-ROUND-STALL-1210.result.md`、`done/QUOTES-FAIL-IMPACT-1210/QUOTES-FAIL-IMPACT-1210.result.md`。
- 方式：只读代码与两份已交报告；未连库写、未跑采集、未调麦蕊或任何外部行情接口、未改代码／运行树／库。

## 结论

1. **根因**：`app/marketdata/realtime_close.py:200-217` 的 `used` 条件里 `same_day & failed` 把**当天任何一条 failed** 当成「当天不再发」，且 `failed` 不区分 requester；于是一次盘中网络层失败会同时挡住当天余下的盘中轮与盘后 `market.close`，并且静默返回（不建行、不写日志）。
2. **最小修法**：把 `failed` 的阻断范围从「当天」收窄为「同一 slot（同一 attempt id）」；收盘一天一次语义（`same_day & consumed`）保持不变；再加两条护栏——当日失败累计上限 N（默认 3）与跳过／停止原因的可观测性。
3. **不重发同一 slot、不新增登记表**：attempt id `uuid5(licence, f"{SOURCE_KEY}:{slot}")`（`:184`）本身就是登记位，配合 `cooling`（`:207`）与 `consumed`（`:205`）已保证「同一 slot 至多一次发出」。这与 BE-RETRY-UNCERTAIN 的「唯一登记位＋唯一权威守卫＋至多一次发出过的重试」口径一致；本方案**不新增表、不引入 tag／allowance 账**（该端点没有 tag 额度账），不另起一套。
4. **失败后何时、最多几次再试**：至少等一个 interval（`cooling`，`:207`；interval 下限 60 秒，`:156`）；首次失败后当天最多再试 N−1 次（默认 N=3，即最多再试 2 次），累计 `failed` 达到 N 即当天余下全市场轮停止并写一条告警日志。
5. **不超额度、不重复写**：见第 5 节逐条论证。
6. **补今天的数据不在本单**（须人类批准）。

## 1 现象与规则定位（代码事实）

| 位置 | 事实 |
|---|---|
| `realtime_close.py:27-28` | 盘后窗口 `START=15:05`、`END=17:00`（北京） |
| `:127-137` | `_session()`：盘中 session，或 `closed` 且落在 15:05–17:00，才返回非 None |
| `:156` | `interval = max(60, settings.business.realtime.intervals.all_market_interval_s)` |
| `:166-178` | 30 天内须有一条 `done`／`200` 的 `market.close` 或 `market.intraday` 观察，才允许发全市场批 |
| `:182` | slot：盘中 `live:{int(now.timestamp()) // interval}`，盘后 `close:{day}` |
| `:184` | `attempt = uuid.uuid5(licence, f"{SOURCE_KEY}:{slot}")` |
| `:185-186` | 注释：端点每天只有一次 close，含不可用响应；换 owner 不能绕过未决尝试或重发失败调用 |
| `:192` | `same_day = c.requested_at >= day_start` |
| `:194-198` | `incomplete_intraday`（`market.intraday`＋200＋`incomplete_response`）不计入 failed |
| `:200-203` | `failed = status == 'failed'` 且 `mairui_code != 'no_eligible_quote'` 且非 `incomplete_intraday` |
| `:205` | `consumed = status != 'dropped'` 且（`id == attempt` 或 `requester == 'market.close'`） |
| `:206` | `unresolved = status == 'queued'` 或 `finished_at` 为空 |
| `:207` | `cooling = finished_at > now - interval` |
| `:208-215` | `used` = 存在任一行满足 `unresolved | cooling | (same_day & (failed | consumed))` |
| `:216-217` | `used` 非空 → 直接 `return totals`（不建行、不写日志） |
| `:307` | 注释：`never retry a timeout, a lost commit acknowledgement, or an HTTP error` |

## 2 代入验证（只读结论，来自两份已交报告）

- 今天（北京 12-10）：成功 141 条（09:31:34–14:09:56 发出）；14:11:12 那次 `failed`（无 HTTP 状态、25.2 秒、`mairui_code=bulk_unconfirmed`）；之后到收盘新建全市场请求 0 条；盘后 `market.close` 0 笔（前几个交易日各 1 笔、约 5,575 行）。
- 12-04 同样：10:59:51 失败后停到收盘。
- 按现条件代入：14:11 那行满足 `same_day & failed` → `used` 非空 → 之后每个 tick 在建请求之前返回。
- 有盘中轮的 5 个交易日里 2 天（12-04、12-10）出现该形态 → 属系统性问题，不是偶发。

## 3 目标与不变量

**目标**：一次网络层失败不再结束当天余下全市场轮；盘后 `market.close` 不再被盘中失败挡住；写明失败后何时、最多几次再试；不超额度、不重复写；与 BE-RETRY-UNCERTAIN 口径一致，能复用就复用，不另起一套。

**不变量（红线，不动）**：
- 同一 slot 至多一次发出（attempt id 唯一 ＋ `consumed` ＋ `cooling`）；
- 端点每天只有一次 close，含不可用响应（`same_day & consumed` 中 `requester == 'market.close'`）；
- 换 owner／licence 不能绕过未决尝试（`unresolved`）与冷却（`cooling`）；
- 同一 slot 层面 `never retry a timeout / lost commit acknowledgement / HTTP error`；
- `no_eligible_quote` 与 `incomplete_intraday` 的既有豁免不变；
- HALT／STOP、session 判定、30 天观察门槛、写入幂等不变。

## 4 方案（最小改动）

### 4.1 收窄 failed 的阻断范围

现：

```
used = … where endpoint_key == SOURCE_KEY and (unresolved | cooling | (same_day & (failed | consumed)))
```

改：

```
used = … where endpoint_key == SOURCE_KEY and (
    unresolved
    | cooling
    | (failed & (c.id == attempt))     # 同一 slot 失败后不重发（红线）
    | (same_day & consumed)            # 收盘一天一次（含不可用响应），不变
)
```

- `failed` 不再带 `same_day`，改由 `c.id == attempt` 限定为同一 slot；跨 slot 的后续轮次不再被当天历史失败挡住。
- `consumed` 仍带 `same_day`：收盘一天一次、同一 slot 不重发，两条都不变。
- 失败后的自然退避：`cooling` 保证失败行结束后至少一个 interval 才可能发新 slot。
- 换 owner／licence 绕过失败的防护由 `unresolved | cooling` 保留（两者都不按 licence 过滤）；若还要挡住「同 slot 跨 licence 的失败」，需要在 calls 行上存 slot 或按 `requested_at` 落桶比较——列为**待确认**（第 8 节），默认不做，避免为一个未被观察到的路径增加复杂度。

### 4.2 每日失败上限（护栏）

- 当天该端点 `failed`（口径同现 `failed`，即排除 `no_eligible_quote` 与 `incomplete_intraday`）累计达到 N（默认 3，可配置）→ 当天余下全市场轮停止，并写一条告警日志（含计数与最后一条失败的时刻）。
- 因此首次失败后当天最多再试 N−1 次（默认 2 次），每次间隔 ≥ interval。
- 成功不清零（避免上游持续故障时反复重置）；N 的取值待确认（第 8 节）。
- 达到上限后当天不再自动发；是否人工补跑不在本单（须人类批准）。

### 4.3 可观测性

- 现在 `used` 非空时静默 `return totals`（`:216-217`），既不建行也不写日志。改为按原因（unresolved／cooling／same-slot failed／close consumed／daily-failure-cap）记一条结构化日志或计数，供巡检使用。
- 可选巡检项：交易时段内距上一条全市场行情行已过多少分钟，超阈值告警。

### 4.4 与 BE-RETRY-UNCERTAIN 的口径一致性

| BE-RETRY 口径 | 本方案对应 |
|---|---|
| 唯一登记位（父页 id 主键） | attempt id `uuid5(licence, slot)`（`:184`），`calls.id` 唯一 |
| 唯一权威守卫（锁内查「任何未终结的重试意图」） | `used` 条件本身（同一连接、同一 `pg_try_advisory_xact_lock(SOURCE_KEY)`，`:187-190`） |
| 至多一次发出过的重试 | 同一 slot 至多一次（`consumed`＋`cooling`）；**不做**「同一 slot 失败后再试一次」 |
| 再登记须换身份 | 换 slot（下一个 interval 桶）即换 attempt id |
| 终态过期未发不算占位 | 本端点无「过期未发」态（失败即终态），不适用 |
| tag／allowance 账 | 本端点无 tag 额度账（只有 30 天观察门槛 `:166-178` 与 calls 行），**不引入** |

结论：不新增登记表、不引入 tag 账、不改 BE-RETRY 的表结构。若将来要允许「同一 slot 失败后再试一次」，才需要 BE-RETRY 式登记表（`parent_call_id` 唯一登记位）；本方案明确不做（红线：never retry a timeout／lost ack／HTTP error）。

## 5 不超额度、不重复写（逐条）

1. 轮次节奏不变：interval 下限 60 秒（`:156`）与 `cooling` 不变；改后只是把「当天被失败锁死」恢复成正常节奏，不提高频率。
2. 每日失败上限 N：上游持续故障时当天最多多发 N−1 次即停，并有告警。
3. 同一 slot 不重发：attempt id 唯一 ＋ `consumed` ＋ `cooling`；未决（queued／`finished_at` 空）仍挡住。
4. 收盘一天一次：`same_day & consumed` 不变，含不可用响应。
5. 不重复写：`_write_rows`（`app/marketdata/realtime_collect.py:352-410`）按 `(code, ts, source, source_licence_id, revision)` 做 `on_conflict_do_nothing`，revision 由 `content_fingerprint` 决定（`:374-386`）——相同内容不新增行，内容变化才追加新 revision（既有设计）。失败后新 slot 拿到相同内容不会产生重复行。
6. 计费披露：结果不明的那一次可能已被上游计费；改后当天请求数回到正常水平。上游计费口径未验证（第 8 节）。
7. 30 天观察门槛、HALT／STOP、session 判定不变。

## 6 反证三问

1. **现象真会消失吗？** 会。代入今天：14:11:12 的 failed 行 id = `uuid5(licence, "mairui.ssjy_all:live:{bucket}")`；新条件下它只阻断同一 slot（且 `cooling` 覆盖同一 interval）；14:12 之后的新 slot 不再被 `same_day & failed` 挡 → 盘中轮次恢复；15:05 的 `market.close` 走 `close:{day}`，其阻断只来自 `same_day & consumed`（market.close 自己的行）与 `failed & id == attempt`（close 自己的 slot）→ 不再被盘中失败挡住。12-04 同理。前提是当日失败未达 N。
2. **有没有更简单做法？** 把 `failed` 限定为 `requester == 'market.intraday'`（只让收盘不被挡）更简单，但盘中仍整日停摆、当天数据仍受损，不满足目标；本方案只改一处条件即可同时覆盖两者，且不动 attempt／收盘语义。另一保守取值是 N=2（失败后只再试一次），见第 8 节。
3. **会不会弄坏别的？** 风险与护栏：
   - 上游持续故障时按 interval 继续打 → 每日失败上限 N ＋ 告警日志；
   - 换 licence 绕过同 slot 失败 → 列为待确认，默认不堵（未观察到该路径）；
   - `no_eligible_quote`／`incomplete_intraday` 豁免不变；
   - 收盘一次语义、写入幂等、观察门槛、HALT／STOP 不变；
   - 调用方只有 tick 一处（`app/marketdata/realtime_collect.py:714-724`），无其他依赖「当天失败即停」的调用方；
   - 实现时须补测试（第 7 节），全部用虚构数据与假出口，不真调。

## 7 改动点与测试点（文档层面，实现另单）

**改动点**
- `src/backend/app/marketdata/realtime_close.py`：`used` 条件（4.1）；每日失败上限与告警（4.2）；跳过原因日志（4.3）。
- 配置：新增可选 `daily_failed_cap`（默认 3），与 `all_market_interval_s` 同处（`app/config_files.py:60` 附近）。

**测试点**（虚构数据、假出口、不真调）
1. 同 slot 失败后再 tick → 仍被挡（不重发）；
2. 失败后下一个 slot → 允许发出；
3. 盘中 failed 存在时 `market.close` 仍可发出；
4. `market.close` 已有行（含不可用响应）→ 当天不再发 close；
5. 当日 failed 达 N → 停止并告警；
6. `no_eligible_quote` 与 `incomplete_intraday` 不计入失败上限；
7. 失败后新 slot 返回相同内容 → 行数与 revision 不变（不重复写）；
8. `unresolved`／`cooling` 仍挡住（含换 licence 场景）；
9. 现有 realtime_close 相关测试原样通过。

## 8 未验证与待确认

1. 上游计费口径：结果不明那次是否已计费、按次还是按日。
2. 每日失败上限 N 的取值（建议 3；保守可取 2）；是否需要「成功清零」。
3. 是否需要堵「换 licence 绕过同 slot 失败」（需在 calls 行存 slot 或按时间落桶）。
4. 巡检项是否纳入本次改动。
5. 今天的数据缺口（14:11 之后与盘后 `market.close`）不在本单；补跑须人类批准。
6. 12-04 盘后观察为何仍发出——无法判定（当时运行树已含该规则、日志已轮转），不影响本方案。

## 9 边界

- 只出方案文档，不写代码；不改运行树、不改库、不重启服务、不清 HALT／STOP、不删数据。
- 不调麦蕊、不触发采集或补跑；补今天数据不在本单（须人类批准）。
- 不读密钥／私有样本／股东代码；本文不含证券代码、价格、持仓、金额、口令、令牌、user_id、licence_id。
- 推 `ds/` 分支、开 draft PR、不自合。
