# DIR-P0-A-READONLY｜清闩后的日线补采与正式计划器接缝

- 作者：ai.2；基线：`origin/main@07c44512775200d96ecf390d52ca36d262b7d912`。
- 方法：只读源码、仓内设计和既有执行回执；未跑 compose、CLI、SQL 或任何采集，未写库、未动 HALT/运行树。
- 下文 `app/` 相对 `src/backend/app/`。临时脚本和执行回执位于团队工作区，不是常驻产品入口。报告不复制其真实标的清单。

> 修订说明：首轮按 ai.3 非作者审查返修五处：补 `_resume` 的 `RESUME_PENDING` 自动后继并限定清闩结论；修正出箱登记与 S2 回执行号；区分两类临时/人工 apply 的原子性；比较现有上市池父计划与滞后尾单入口，并补统一同事务认领；扩充既有测试与明确的端到端缺口。第二轮修正第 95 行的对账证据来源表述，并将表 1 的“旧行不变”改为“旧行状态不变、不被重发”。

## 结论

1. **清闩只恢复发送准入，旧行本身不会被改回 `pending`。** 普通失败项不会自动变成 pending；但带 `daily_bars_resume_pending` 的已完成/失败 routine 会由 `_resume` 自动生成 `batch_seq+1` 的 pending 后继，multiday 明确跳过、另行处理。其他错过的旧日仍须重新判缺并登记新意图。见 `app/ingest/daily_bars_consumer.py:1211-1301,1792-1847,1871,1930` 及 `docs/plans/halt-visible.md:40-45`。
2. **S2 内联循环和两类 `apply.sh` 都不是另一套写库链路。** 它们最终都复用正式 CLI、持久出箱、同一消费者、共享出口和 `upsert_daily_bars`。区别主要在外层如何决定范围、何时启动、何时登记下一批。
3. **不要把 S2 外壳循环变成第二个常驻调度。** `daily_history_continuation.advance` 已有持久父进度、逐批登记、暂停复查和上批未结时不派下一批；它已经接在 ingest 维护心跳中。见 `app/ingest/daily_history_continuation.py:184-356`、`app/workers/ingest.py:306-329`。
4. **个人自动补缺真正缺的是生产装配和证据提供者。** `daily_bars_consumer.tick` 已支持 `gapfill`，但 `workers/ingest.py:295-305` 调它时没有传 `gapfill`。仅补这个参数还不够上线：必须同时提供 N1 判缺、原始范围/预约重叠、N0 当日额度和跨日授权，否则应继续 fail-closed。

## 1. 清闩后有哪些现存入口

| 路径 | 入口与触发 | 清闩后的实际行为 |
|---|---|---|
| 例行个人日线 | `app/workers/jobs.py:129,557-574` 在北京开市日 17:15 产生任务；`jobs.py:637-676` 入 Redis，`jobs.py:679-699` 分派；`app/marketdata/daily_bars.py:1346,1379-1389` 在 `engine.begin` 与 `daily_bars_source == "mairui"` 分支内进入出箱登记 | 只保证新任务按原规则出现，不重放已清闩旧项 |
| routine 自动后继 | `app/ingest/daily_bars_consumer.py:1211-1229` 选择 `status in (done,failed)` 且 `error_code=daily_bars_resume_pending` 的行，`:1285-1298` 用 `intents.enqueue` 创建 `batch_seq+1` 后继；`tick` 在 `:1871,1930` 调用 | 旧行状态不变、不被重发（`error_code` 可在 `:1299-1300` 更新），新 pending 后继自动产生；`:1231` 跳过 multiday，恢复重批与暂停、窗口、授权检查仍生效 |
| 例行收盘组/上市池推进 | `app/ingest/daily_market_close.py:300-417`，由 `app/workers/ingest.py:315-320` 在维护轮调用 | 在既有任务范围内继续，不自行发现所有历史缺口 |
| 手工普通 backfill | `app/cli/daily_bars_backfill.py:99-128`；默认 dry-run，显式 `--apply` 才登记 | 操作者主动运行；不是清闩事件监听器 |
| 手工 multiday | `app/cli/daily_bars_multiday.py:19-40,56-84`；须给本人、日期、清单、tag 和调用上限 | 每次调用只做一次有界计划；是否再次调用由外部决定 |
| 常驻历史接续 | `app/ingest/daily_history_continuation.py:184-356`，由维护心跳唤醒 | 有有效订单时自动分批续跑；无订单、过期、暂停或上批未结则等待 |
| 个人自动 gapfill | `app/ingest/daily_bars_gapfill.py:336-361` 与 `app/ingest/daily_bars_consumer.py:1850-1905` | 代码已存在，但生产心跳未装配 `GapfillInputs`，不能视为现役自动补采 |

所有正式发送最终仍由 `app/ingest/daily_bars_consumer.py:1792-1905` 领取、复核和处理；正式写入复用 `app/marketdata/daily_bars.py:443-458` 的唯一写入口。`app/marketdata/daily_bars_outbox.py:128-170` 是共同登记层，不应由临时脚本另写 SQL。

## 2. S2 内联循环：人工控制外层，正式 multiday 内层

### 可证实的控制流

既有回执 `/mnt/f/workspace/team/cli-queue/done/TB-09-DAILY-HALT-CARD.result.md` 记录了这次实际操作：

- 第 35-36 行：人工清闩和冻结后，先用正式 `daily-bars-multiday` 做一页探针，预览、apply、实发、结算、入库逐项对上。
- 第 37 行：随后以有界子批登记，明确“每批回读终态再登记下一批”。后续第 43-58 行逐批记录累计登记、结算、入库和未决。
- 第 52 行与第 54 行分别记录发送前失败页和网络结果不明页，二者证据状态不同；网络不明页保留原占额和防重。
- 第 62 行记录发送前失败页经正式预览后以新意图重新登记；第 63-64 行按原冻结分母对账，只替代已证未发页，未决页不靠新 tag 重发。

因此，S2 的“内联循环”本质是：**操作者持有冻结范围 → 调正式 multiday 预览/apply → 等待并聚合原账 → 终态后换下一子批 tag → 最后重扫分母。** 它不是后台计划器，也没有证据表明通用外壳脚本已入仓；本报告不虚构其源码路径。

### 触发与边界

- 触发是人工清闩、冻结和探针成功后启动，不是文件闩消失触发。
- 内层 `app/ingest/daily_bars_multiday.py:199-301` 每次重算缺日、可用调用量、保护项和登记页数。
- `MultidayBatch` 在 `daily_bars_multiday.py:47-65` 限制 tag、单批调用上限和分页天数；`allowance` 在 `:418-446` 按同 tag 原账计算余量，未决或范围不一致会停。
- 换 tag 不等于换业务身份。scope 由本人、许可、日期、代码集合和批参数派生（`:174-185`），`protected` 还会查旧预约和已尝试页（`:449-484`）。

## 3. `apply.sh` 类临时脚本：人工守卫加正式 CLI

### 固定小清单变体

`/mnt/f/workspace/team/runtime/dep1129h/backfill/apply.sh`：

- 第 4-7 行只用 `[[ -f apply.txt ]]` 预检查拒绝重复提交，第 23 行以 `tee` 写入；这不是原子创建，两个进程可同时通过预检查。第 9-17 行另检查北京最晚启动时刻及既有 dry-run 数字。
- 第 19-21 行检查指定日线 HALT；第 23-29 行才调用正式 `daily-bars-backfill --apply` 并保存退出状态。
- 它的范围是脚本内固定清单和日期。清单本身不属于本报告公开内容。并发时不能把该外壳预检查当作防重，最终必须依赖正式出箱幂等或业务格认领。

### 上市池变体

`/mnt/f/workspace/team/runtime/listed-apply/apply.sh`：

- 第 13-20 行拒绝已有提交和无效干跑凭据；第 22-44 行核对出箱基线及干跑输入摘要。
- 第 46-66 行复查 HALT、凭据新鲜度和最晚启动时刻；第 68-72 行用 `set -o noclobber` 原子创建提交记录，可防两个此外壳同时 apply；正式出箱幂等或业务格认领仍是最终防重边界。
- 第 74-85 行调用同一正式 backfill CLI，并核对实际登记行数。

两者都只在人工执行时生效，都没有持续监听对账结果并自动续批的能力。守卫强弱不同，但正式日历、终值、授权、出箱和消费者门禁仍在内层生效。

## 4. 正式计划器已经能做什么

### `multiday.schedule`：一次有界计划

`app/ingest/daily_bars_multiday.py:199-301` 已包含：连续日历、当日终值、最晚启动、有效授权、同 tag 余量、缺日重算、相交页保护、分页和幂等登记。它适合作为唯一计划原语，不应为 S2 再复制一套分页/占额逻辑。

### `daily_history_continuation.advance`：现有常驻父计划器

`app/ingest/daily_history_continuation.py` 已提供 S2 外壳的大多数正式能力：

- `:81-102` 定义有界历史订单，`:93-97` 的身份键刻意不含 cap，避免改 cap 重置进度。
- `:184-204` 在每轮核最晚启动、STOP/HALT、订单有效期、空闲条件和原收据绑定。
- `:213-276` 用固定 run ID 持久化父进度；范围或累计异常、任一域硬闩、暂停、授权失效及已有未结 backfill 都会停。
- `:277-337` 复用 `multiday.schedule` 登记下一子批，并记录 registered、batches、missing、protected；上批登记后不会把父进度误当永久 busy。
- `:333-335` 对保护项设置五分钟后重查；`:300-314` 在计划前后重读订单、授权和窗口，计划查询还有五秒预算（`:41-68`）。
- 生产唤醒已经存在于 `app/workers/ingest.py:324-329`，无需新增 cron、容器或第二个 while 循环。

所以，**若目标只是“有一份已批准历史订单，清闩后自动对账续跑”，当前主要缺的是有效订单与前置条件，不是续跑循环代码。** 若目标是“系统自己从每次故障发现缺口并创建订单”，才需要下节的新接线与证据。

## 5. 自动对账续跑的最小改动位置

### A. 复用现有对账，不让对账任务直接发单

`app/marketdata/close_recon.py:1,52-130` 的 17:40/19:00 对账只把覆盖、缺口和补齐差异写入 `pipeline_runs`，不登记出箱。`app/cli/daily_bars_gaps.py:91-120` 及 `app/marketdata/daily_bars_gaps.py:354-365` 提供更广的只读扫描。

最小职责划分应是：19:00 对账只落 `pipeline_runs`（`app/marketdata/close_recon.py:107-130`）；下一轮维护心跳的 `enqueue_gaps` 在接入 `GapfillInputs.scan` 后重新执行 N1 判缺，不直接读取对账结果——其实际入口是 `inputs.classify`（`app/ingest/daily_bars_gapfill.py:336-364`），由 `daily_bars_consumer.py:1870-1877` 在 `gapfill` 非空时调用。登记与实发仍受 `GapfillInputs.held` 的 **[19:00,22:45)** 窗口约束（`app/ingest/daily_bars_gapfill.py:200-210`）。不要让 `run_close_recon` 直接调用发送，也不要把一次 `missing` 列表当成永久可发清单。

### B. 个人缺口：接通常驻 `gapfill`，不是新增调度器

最小代码接缝：

1. 在 `app/workers/ingest.py:295-305` 构造并传入 `gapfill=GapfillInputs(...)`；`app/ingest/daily_bars_consumer.py:1850-1905` 已会登记、领取并把它传到处理层。
2. 为 `app/ingest/daily_bars_gapfill.py:145-151` 的四个输入提供正式实现：`scan` 用 N1 逐格证据，`requested` 覆盖旧人工/SE1/接续范围，`paused` 读人工暂停，`quota` 提供同证同计费日 N0。
3. 复用 `GapfillInputs.classify/outstanding`（`:153-198,212-283`）做相交核对。消费者在登记后、实发前已经再次调用 `needed` 和预算检查（`app/ingest/daily_bars_consumer.py:472-479,733-741`），不要删除这些复查。
4. 将 `_resume` 的 routine 后继与 `auto_gapfill` 分开：前者走原批 `RESUME_PENDING`，后者由消费者按业务格轮询；`wake_delayed` 在 `app/ingest/daily_bars_consumer.py:1332-1334` 特意跳过 auto/multiday，不能用通用 Redis 唤醒丢失其范围。
5. 跨日无人值守还需把 `app/ingest/daily_bars.py` 的原文件收据与 `daily_bars_gapfill.py:286-333` 的额度证据接到受控、可撤销的版本化授权。否则每天换文件或仅凭旧收据不能算正式自动计划器。完整边界见 `docs/plans/auto-backfill.md:27-49`。

**仅完成第 1 项不是可上线实现。** 缺 N0、原始范围或授权时，`budget/outstanding` 返回未知并停止，这是正确默认。

### C. S2 类上市池：比较现有入口后选择 history order 提供方

现有两个上市池接缝必须先分清：

- `app/ingest/daily_market_close.py:300-420` 的 `advance` 以既有 listed-close 计划为父，已有 `_eligible_plan`（`:264-299`）、`pool`、`cursor`、`group_start`、`active_tag/active_ids` 和批次保护，能推进其当日/滞后组。若把任意历史区间和 N1 自动订单塞入这里，需要扩展父计划身份、范围版本和游标语义，并与原收盘组生命周期拆开；不是最少改动。
- `app/ingest/daily_bars_consumer.py:1508-1650` 的 `enqueue_listed_gaps` 处理 `universe=listed_sh_sz` 的滞后日尾单，带 **[19:00,22:45)**、日历、旧计划、尾部证据和出箱登记。它只扫描既有单日链的过期尾部，不是任意日期×代码集合的父计划器，也没有 S2 所需的总调用预算/多日游标。

因此，对 S2 的任意获批历史区间，**保留 `daily_history_continuation.advance` 和 `multiday.schedule` 作为通用父计划/分页原语，新增受控的持久化 history order 提供方更合适**；不要把 `daily_market_close.advance` 或滞后尾单登记器改造成第三个通用计划器。需要改动的边界集中在：

- `app/ingest/daily_history_continuation.py:81-162`：订单来源、范围版本和有效期的读取；人工旧订单仍按原格式兼容。
- 同文件 `:184-356`：复用现有父进度和批次推进，只补自动范围版本/撤销复核，不另写发送循环。
- `app/ingest/daily_bars_multiday.py:264-301,418-484`：继续负责逐格重扫、同 tag 余量和旧预约保护。
- **必要新增：跨 A/B/手工的同事务相交页认领。** 现有 `GapfillInputs.outstanding` 与 `multiday.protected` 是重要复查，但不能证明三类生产者同时登记时只有一方获胜；必须在共同登记路径增加原子业务格认领，按 `docs/plans/auto-backfill.md:42-49,94-114` 单独验收。除非发布约束明确 A/B 不在同一交易日同时启用，本报告不作此假设，因此统一认领是最小上线集合的一部分。

不需要修改 `next_daily_work`、共享出口或 `upsert_daily_bars` 来容纳 S2 自动续跑；它们已经消费同一出箱。

## 6. 重叠与防重必须按业务格，不按外壳或 tag

| 相交情形 | 必须保留的判定 |
|---|---|
| 例行与自动个人补缺同码同日 | `GapfillInputs.outstanding` 查 pending/running、原始请求和旧预约；发送前再查 |
| 固定小清单临时/人工 apply 并发 | `[[ -f ]]` 预检查与 `tee` 写入不是原子防重；两个进程可同时通过，最终必须依赖正式出箱幂等或业务格认领 |
| 上市池临时/人工 apply 并发 | `noclobber` 原子创建外壳标记可挡同脚本并发，但最终仍依赖正式出箱幂等或业务格认领 |
| S2 新 tag 与清闩前旧页 | `multiday.protected/prior_attempts` 核旧实发、占额和未决；网络不明页不得换 tag 重发 |
| 上市池父订单与个人自动补缺相交 | **必要新增**统一同事务业务格认领；不能靠 `universe` 或批名不同各自发送，也不能把现有复查误当全局仲裁 |
| 已结算空页/已付缺数 | 保留原额度和证据，只走各自明确复核入口，不能因目标表仍空就普通重发 |

共用原语为 `app/marketdata/daily_bars_outbox.py:128-170`、`app/ingest/daily_bars_multiday.py:418-484`、`app/ingest/daily_bars_gapfill.py:212-333` 和 `app/ingest/daily_bars_consumer.py:1792-1905`。

## 7. 建议的最小验收集合

1. 清闩并冻结旧项后，普通旧项不自动复活；`RESUME_PENDING` routine 只生成合法后继，multiday 不走该路；其他新一轮只登记仍缺且可证未发的格。
2. 同一业务格同时由手工 apply、S2/multiday 和自动补缺竞争，最终至多一个实发尝试。
3. 上批未结、网络未决、撤权、暂停、越窗和重启均不重复发送；保护项到时可重新评估。
4. 每批以原冻结分母重扫，不以“队列空”或“HTTP 成功”结案；最终仍缺、已证停牌和未决分别计数。
5. 正式读口能读到新增终值，第二轮维护零新增发送；其他例行任务未被新计划器饿死。

既有可复用用例包括 `tests/backend/unit/test_daily_bars_multiday.py`、`test_daily_bars_gapfill.py`、`test_daily_market_close_pg.py`、`test_close_recon.py`、`test_daily_bars_auto_backfill.py`、`test_daily_bars_first_batch_cap.py`、`test_daily_bars_listed_expired_tail.py` 和 `test_daily_bars_listed_expired_tail_twoday.py`，分别覆盖计划原语、清闩后新 listed 意图/并发 tick、首批 cap 和过期尾单证据。

**覆盖缺口不得省略：第 2、3、5 条目前没有直接对应的生产组合用例。** 现有文件可证明单原语，但不能证明生产 heartbeat 装配、A/B/手工统一认领和正式读口闭环。需新增端到端用例，从生产 `write_heartbeat` 装配出发，让跨来源生产者竞争同一业务格，回放未结、网络未决与进程重启，最后经正式读口核新增值及第二轮零新增发送。本单仅文档审查，未运行这些测试。
