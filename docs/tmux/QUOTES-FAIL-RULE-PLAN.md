# QUOTES-FAIL-RULE-1210：盘中全市场行情「一次失败即停当天」的修复方案（只文档）

- 抬头：2026-12-10 02:17 MST（America/Denver）｜执行人：mcode（ai.5，组长）｜派单：DIRECTION「01:47 派单」
- 状态：**方案第 2 版，未写代码。** 按 ai.1 的非作者反证（`done/QUOTES-FAIL-RULE-REVIEW-1210/QUOTES-FAIL-RULE-REVIEW-1210.result.md`，BLOCK：R1／R2／R3）修订，待复审后再定稿。
- 基线：`origin/main@9fe4a09e`，行号相对 `src/backend/`。
- 依据：`done/QUOTES-ROUND-STALL-1210/…result.md`、`done/QUOTES-FAIL-IMPACT-1210/…result.md`、ai.1 反证（含一次实跑：main 原样副本 78 通过／4 预期失败；只套第 1 版 4.1 的副本 74 通过／4 失败）。
- 方式：只读代码与上述报告；未连库写、未跑采集、未调麦蕊或任何外部行情接口、未改代码／运行树／库。

## 第 2 版改了什么

| 反证项 | 第 2 版的处理 |
|---|---|
| **R1** 上游已回答的失败（429／103／503／5xx）也会被自动再试 | 按「上游是否回答过」分开：`http_status` 非空的失败**保留当天即停**；只有 `http_status` 为空的失败才放开到后续 slot 并计入上限。两次真实失败都是无 HTTP 状态的，不损失任何东西。 |
| **R2** 只套 4.1 实跑有 4 个既有用例从通过变失败，方案却写「原样通过」 | 第 7 节测试点 9 换成一张表：4 个用例各自的新期望与理由（含第二个的取舍），另列 6 个实跑确认不变的用例。 |
| **R3** 权威条件里没有当日上限，另有一项多余 | 4.1 一次写全最终条件：去掉多余的 `failed & (c.id == attempt)`，把上限写进 `used`，并写明计数与 `used` 同锁同事务。 |
| 非阻断修正 | 写入幂等论证改写（`payload` 带 `observation_minute`，每个 slot 都是新的一批）；「换 licence 绕过同 slot 失败」经反证确认不会发生，关闭该待确认项；`incomplete_intraday` 数上限时去掉 licence 条件；与 BE-RETRY 的**策略差别**写成有意；措辞由「首次失败后至多再试 N−1 次」改为「当天至多 N 条连续无应答失败」；计费披露加重；4.4 日志改为只在原因变化时记。 |

## 结论

1. **根因**：`app/marketdata/realtime_close.py:200-217` 的 `used` 条件里 `same_day & failed` 把**当天任何一条 failed** 当成「当天不再发」，且不区分 requester 与「上游是否回答过」；一次盘中网络层失败因此同时挡住当天余下盘中轮与盘后 `market.close`，并静默返回（不建行、不写日志）。
2. **修法**：把「无应答失败」的阻断范围从「当天」收窄为「计入连续上限」；**上游回答过的失败仍当天即停**（团队规则：遇 STOP／103／429 立即停止、不重试）；收盘一天一次语义不变。
3. **失败后何时、最多几次再试**：失败行完成之后至少一个 interval（`cooling`，`:207`；interval 下限 60 秒，`:156`）；**连续**的无应答失败达到 N（默认 3）即停，成功即清零；达到上限**只停盘中轮**，盘后观察保留它那一次机会、不占上限。
4. **不新增表、不引入 tag／allowance 账**：attempt id `uuid5(licence, f"{SOURCE_KEY}:{slot}")`（`:184`）本身就是登记位，`used` 在同一把 `pg_try_advisory_xact_lock(SOURCE_KEY)` 下执行，是唯一权威守卫。
5. **不超额度、不重复写**：见第 5 节（写入幂等论证已按反证改写）。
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
| `:194-198` | `incomplete_intraday`（`market.intraday`＋200＋`incomplete_response`，带同一 licence 条件）不计入 failed |
| `:200-203` | `failed = status == 'failed'` 且 `mairui_code != 'no_eligible_quote'` 且非 `incomplete_intraday` |
| `:205` | `consumed = status != 'dropped'` 且（`id == attempt` 或 `requester == 'market.close'`） |
| `:206` | `unresolved = status == 'queued'` 或 `finished_at` 为空 |
| `:207` | `cooling = finished_at > now - interval` |
| `:208-215` | `used` = 存在任一行满足 `unresolved | cooling | (same_day & (failed | consumed))` |
| `:216-217` | `used` 非空 → 直接 `return totals`（不建行、不写日志） |
| `:307` | 注释：`never retry a timeout, a lost commit acknowledgement, or an HTTP error` |

## 2 代入验证

- 今天（北京 12-10）：成功 141 条（09:31:34–14:09:56）；14:11:12 那次 `failed`（**无 HTTP 状态**、25.2 秒、`mairui_code=bulk_unconfirmed`）；之后到收盘新建全市场请求 0 条；盘后 `market.close` 0 笔（前几个交易日各 1 笔、约 5,575 行）。12-04 同样（10:59:51 失败后停到收盘）。
- ai.1 用两套条件代入（间隔按 `config/realtime.yaml` 的 60 秒）：现规则下 14:11:53、14:12:25、14:12:41、15:06 全部被挡；第 1 版 4.1 下 14:12:41 与 15:06 放行；12-04 的 11:02:13 与 15:06 放行。**两天的现象都会消失**（前提是当天连续无应答失败未达 N）。
- 有盘中轮的 5 个交易日里 2 天（12-04、12-10）出现该形态 → 系统性问题。库里 7 个交易日**没有出现过** 429／103／5xx 的失败行，R1 是按规则防的，不是已观察到的现象。

## 3 目标与不变量

**目标**：一次**无应答**的网络层失败不再结束当天余下全市场轮；盘后 `market.close` 不再被盘中无应答失败挡住；写明失败后何时、最多几次再试；不超额度、不重复写；与 BE-RETRY-UNCERTAIN 口径一致，不另起一套。

**不变量（红线，不动）**：
- 同一 slot 至多一次发出（attempt id 唯一 ＋ `consumed` ＋ `cooling`）；
- 端点每天只有一次 close，含不可用响应（`same_day & consumed` 中 `requester == 'market.close'`）；
- 换 owner／licence 不能绕过未决尝试（`unresolved`）与冷却（`cooling`）；
- **上游回答过的失败（HTTP 429／103／503／5xx 等）当天即停，不自动再试**（团队规则：遇 STOP／103／429 立即停止、不重试）；
- `no_eligible_quote` 与 `incomplete_intraday` 的既有豁免不变；残缺响应带 HTTP 状态，属「已回答」，对别的 owner 也仍当天即停（licence 隔离不变）；
- HALT／STOP、session 判定、30 天观察门槛、写入幂等不变。

## 4 方案

### 4.1 权威条件（一次写全）

```
used = … where endpoint_key == SOURCE_KEY and (
    unresolved
    | cooling
    | (same_day & consumed)                              # 收盘一天一次 ＋ 同一 slot 不重发（不变）
    | (same_day & answered_failed)                       # R1：上游回答过的失败，当天即停（不变）
    | (intraday & consecutive_unanswered_failures >= N)  # R3：上限写进权威条件；只停盘中轮
)
```

- 去掉第 1 版的 `failed & (c.id == attempt)`：同一 attempt 的失败行状态不是 `dropped`，本来就被 `same_day & consumed` 挡住（R3）。
- `intraday` 就是 `:183` 已算好的 `session != "closed"`；上限只挡盘中轮，盘后观察保留它那一次机会、不占上限。
- 上限的计数与 `used` 在**同一把 `pg_try_advisory_xact_lock(SOURCE_KEY)`、同一个事务**里完成（R3）。

### 4.2 失败分类

| 类 | 判定 | 处置 |
|---|---|---|
| **已回答的失败** `answered_failed` | `status == 'failed'` 且 `http_status` 非空 且 `mairui_code != 'no_eligible_quote'` 且非 `incomplete_intraday` | 当天即停（不变）。含 429／103／503／5xx 与残缺响应。 |
| **无应答失败** `unanswered_failed` | `status == 'failed'` 且 `http_status` 为空 且 `mairui_code != 'no_eligible_quote'` | 不再当天即停；计入连续上限。超时、连接中断、无证据的发送前拒绝都属于这一类。 |
| **带停止的失败** | 现在与超时同为 `status=failed`＋`bulk_unconfirmed`＋`http_status` 空，行上区分不开（`persistent_halt`：reason ∈ {`egress_halt_present`, `STOP_or_halt_present`}） | 建议**不改行结构**：以「当前 HALT／STOP 文件是否仍存在」为条件——开头已有 `rt.STOP.exists() or rt.HALT.exists()` 早退，闩仍在则不发，闩已由授权人清除则后续 slot 可继续。若团队要求行上可审计，另选：在失败行记 `mairui_code = 'bulk_halt'`（或加字段记 reason），归入「当天即停」。二选一，实现时实跑 `test_bulk_presend_requires_proof_and_respects_halt[True-egress_halt_present]` 确认。 |

### 4.3 上限计数口径

- 数**连续**的无应答失败：**成功（`status == 'done'`）即清零**；`dropped` 不清零也不计数。
- 只数 `http_status` 为空的失败；`no_eligible_quote` 与**任何 licence** 的 `incomplete_response` 都不数（数上限时去掉 `incomplete_intraday` 的 licence 条件）。
- 按端点数，不分 licence。
- 默认 **N=3**（可配置，新增 `daily_failed_cap`，与 `all_market_interval_s` 同处 `app/config_files.py:60` 附近）。上游持续故障时没有成功，连续计数照样到 N 即停。
- 措辞：语义是「当天至多 N 条**连续**无应答失败请求」，不是「首次失败后至多再试 N−1 次」；中间成功的轮次不受限。

### 4.4 可观测性

- `used` 非空时现在静默 `return totals`（`:216-217`）。改为按原因（unresolved／cooling／same-slot consumed／close consumed／answered failed／daily cap）记日志或计数——**只在原因变化时记**，按 tick 记会一天多出近千行。
- 可选巡检项：交易时段内距上一条全市场行情行已过多少分钟，超阈值告警。

### 4.5 与 BE-RETRY-UNCERTAIN 的口径一致性

| BE-RETRY 口径 | 本方案对应 |
|---|---|
| 唯一登记位（父页 id 主键） | attempt id `uuid5(licence, slot)`（`:184`），`calls.id` 唯一 |
| 唯一权威守卫 | `used`（同一连接、同一 `pg_try_advisory_xact_lock`，且**上限已写进 `used`**） |
| 至多一次发出过的重试 | 同一 slot 至多一次；**不做**「同一 slot 失败后再试一次」 |
| 再登记须换身份 | 换 slot（下一个 interval 桶）即换 attempt id |
| tag／allowance 账 | 本端点无 tag 额度账，**不引入** |

**有意的策略差别（不是遗漏）**：BE-RETRY 每一笔重试都要单独批准、一个父页至多一次发出过的重试；本方案在一个交易日内**自动**再试，连续无应答失败至多 N 条。对本来就在自动调度的全市场轮这是说得通的，但两者策略不同，写明以免误读为完全对应。

## 5 不超额度、不重复写

1. 轮次节奏不变：interval 下限 60 秒（`:156`）与 `cooling` 不变；改后只是把「被无应答失败锁死」恢复成正常节奏，不提高频率。每个 slot 至多一条请求，一天的总数不超过正常交易日（约 176–180 条）。
2. 上游持续故障时至多 N 条连续无应答失败请求即停，并有日志。
3. 同一 slot 不重发：attempt id 唯一 ＋ `consumed` ＋ `cooling`；未决（queued／`finished_at` 空）仍挡住，跨日也不放（既有设计）。
4. 收盘一天一次：`same_day & consumed` 不变，含不可用响应。
5. **不重复写（论证按反证改写）**：`_write_rows`（`app/marketdata/realtime_collect.py:352-410`）对 `(code, ts, source, source_licence_id, revision)` 做 `on_conflict_do_nothing`，revision 由 `content_fingerprint` 决定（`:374-386`）——**同一批之内**相同内容不新增行。但盘中行的 `payload` 带 `observation_minute`（`validated_rows()`），所以后一个 slot 即使行情完全相同也是新的一批，照样写自己那五千多行。正确说法：**写入行数 = 成功的 slot 数 × 代码数，与没有失败的那天一样；同一批不会写两次**。
6. **计费披露**：结果不明的那一次可能已被上游处理并计费；自动再试至多让当天多出 N−1 笔这类请求；**上游回答过的失败不自动再试**。上游计费口径未验证（第 8 节）。
7. 30 天观察门槛、HALT／STOP、session 判定不变。

## 6 反证三问

1. **现象真会消失吗？** 会（ai.1 代入确认）：今天 14:12:41 之后与 15:06 盘后、12-04 11:02:13 与 15:06 都会放行；前提是当天连续无应答失败未达 N。仍会被挡的路径：连续无应答失败达 N（只停盘中轮，盘后观察保留一次）；`unresolved`（既有设计）；盘后观察自己失败一次当天即终态（红线，不在本方案目标内）；**上游回答过的失败**（R1 保留当天即停）。
2. **有没有更简单做法？** 只把 `failed` 限定为 `requester == 'market.intraday'` 只能救盘后观察，盘中照样停一天，不满足目标。第 1 版条件里的 `failed & (c.id == attempt)` 是多余的，已删；最终条件比第 1 版更短。N=2 只是取值。
3. **会不会弄坏别的？**
   - 上游回答过的失败会被自动再试 → R1 已修（按 `http_status` 分开）；
   - 既有测试 → R2 已修（第 7 节表格）；
   - 换 licence 绕过同 slot 失败 → **不会发生**（`cooling` 不分 licence，长度一个 interval，而一个 slot 也是一个 interval；失败请求在自己的 slot 里发出，冷却结束时该 slot 一定已过去），第 8 节原第 3 项关闭；
   - `no_eligible_quote`／`incomplete_intraday` 豁免不变；残缺响应带 HTTP 状态，属「已回答」，对别的 owner 仍当天即停；
   - 收盘一次语义、写入幂等、观察门槛、HALT／STOP 不变；
   - 调用方只有 tick 一处（`app/marketdata/realtime_collect.py:714-724`）；
   - 实现时须实跑第 7 节的用例表，全部用虚构数据与假出口，不真调。

## 7 改动点与测试点（文档层面，实现另单）

**改动点**
- `src/backend/app/marketdata/realtime_close.py`：4.1 的 `used` 条件与失败分类（4.2）；上限计数（4.3）；原因日志（4.4）。
- 配置：新增可选 `daily_failed_cap`（默认 3），与 `all_market_interval_s` 同处（`app/config_files.py:60` 附近）。

**测试点**（虚构数据、假出口、不真调）
1. 同 slot 失败后再 tick → 仍被挡（不重发）；
2. 无应答失败后下一个 slot → 允许发出；
3. 盘中无应答失败存在时 `market.close` 仍可发出；
4. `market.close` 已有行（含不可用响应）→ 当天不再发 close；
5. 连续无应答失败达 N → 停盘中轮并记日志；成功一次即清零；盘后观察不占上限；
6. `no_eligible_quote` 与任何 licence 的 `incomplete_response` 不计入上限；
7. **上游回答过的失败（429／103／503／5xx）→ 当天即停，不自动再试**；
8. `unresolved`／`cooling` 仍挡住（含换 licence 场景）；
9. **既有用例的期望表**（R2；实跑基线：main 原样 78 通过／4 预期失败）：

| 用例 | 现钉住的规则 | 第 2 版的新期望 | 理由 |
|---|---|---|---|
| `test_intraday_bulk_failure_through_the_close[TimeoutError-None-bulk_unconfirmed-False]` | 盘中一次超时之后，当天下一个 slot 和盘后观察都不发 | **改为**：冷却结束后的下一个 slot 继续发，盘后观察也发 | 超时无 HTTP 状态，属无应答失败，正是本方案要改的行为；断言须随规则更新（不是「改断言让它绿」） |
| `test_incomplete_intraday_allowance_stays_with_original_licence` | 第一个 owner 的盘中残缺响应之后，第二个 owner 不能接手后续 slot 和盘后观察 | **不变** | 残缺响应带 HTTP 200，属「已回答的失败」，仍当天即停，且不带 licence 条件 → licence 隔离不变 |
| `test_bulk_presend_requires_proof_and_respects_halt[False-egress_shared_pause]` | 没有证据的发送前拒绝记为失败之后，盘后观察不发 | **改为**：后续 slot 与盘后观察可发，计入连续上限 | 该行 `http_status` 为空，属无应答失败；取舍是「按端点自动再试至多 N 次」，风险是若实际已发出可能重复计费（已披露） |
| `test_bulk_presend_requires_proof_and_respects_halt[True-egress_halt_present]` | 带停止的失败之后，盘后观察不发 | **闩仍在时不变**；若夹具在失败后清掉了闩，则改为「闩清除后允许后续 slot」 | 按 4.2 的建议以「当前 HALT／STOP 是否仍存在」为条件；实现时实跑确认 |

   实跑确认**不变**的六个：`test_unconfirmed_attempt_is_not_reissued`、`test_pre_send_busy_can_yield_and_retry_but_response_error_cannot`、`test_close_is_consumed_across_authorized_owners`、`test_midnight_does_not_release_unresolved_bulk`、`test_open_with_only_auction_quotes_waits_for_a_new_slot`、`test_shared_pause_drops_only_the_unstarted_bulk_attempt`。

## 8 未验证与待确认

1. 上游计费口径：结果不明那次是否已计费、按次还是按日。
2. 429／103／5xx 在这个端点上的实际表现（库里 7 个交易日未出现过）。
3. 上限计数在生产规模账本上的耗时。
4. `tests/backend/unit/test_rt03_quote_pit.py` 的 30 个用例未在反证环境跑起来（夹具要求共享测试库）；按读码不依赖失败规则。
5. N 的取值（建议 3；保守可取 2）与「成功清零」是否采纳（本版按反证建议：连续计数、成功清零）。
6. 4.2「带停止的失败」用哪种做法（建议不改行结构，按当前 HALT／STOP 是否存在）。
7. 巡检项是否纳入本次改动。
8. 今天的数据缺口（14:11 之后与盘后 `market.close`）不在本单；补跑须人类批准。

## 9 边界

- 只出方案文档，不写代码；不改运行树、不改库、不重启服务、不清 HALT／STOP、不删数据。
- 不调麦蕊、不触发采集或补跑；补今天数据不在本单（须人类批准）。
- 不读密钥／私有样本／股东代码；本文不含证券代码、价格、持仓、金额、口令、令牌、user_id、licence_id。
- 推 `ds/` 分支、开 draft PR、不自合。
