# DIR-REVIEW-P0-A｜清闩后补采入口与正式计划器接缝的非作者审查

- 审查人：ai.3；被审作者：ai.2；审查时间：2026-12-08 06:14 MST。
- 被审：`cli/P0-A-READONLY@7c6e29a09e91882b4dd7c6d574f20689d4466df3`，基线 `origin/main@07c44512`；仅新增 `docs/reviews/DIR-P0-A-READONLY.md` 135 行，无产品代码。
- 方法：只读源码、仓内设计、被审报告和既有执行回执；未跑 compose/CLI/SQL，未写库，未调麦蕊，未动 HALT/运行树。本文不记录真实标的、持仓或价格。
- **结论：BLOCKED。** 方向基本正确，但清闩入口遗漏 `_resume` 的自动 successor 路径，且有一处关键源码行号错误、S2 最小接缝漏评现有上市池入口、第 6 节把非原子外壳写成原子、第 7 节验收集合不足；这些会误导后续实现。不涉及产品代码或运行树。

## 一、入口与行号：大部分准确，一处错误

### 已核通过的入口

| 被审报告 | 仓库现状 | 结论 |
|---|---|---|
| 例行个人日线 `jobs.py:129,557-574,637-676,679-699` | 常量、`slot_jobs`、`beat_slots`、`worker_tick` 均存在且职责相符 | 通过 |
| 手工 backfill 默认 dry-run、`--apply` 登记 | `cli/daily_bars_backfill.py:99-128` 确有 `--apply` 与默认 dry-run | 通过 |
| 手工 multiday 参数和单批预算 | `cli/daily_bars_multiday.py:19-40,56-84` 与 `MultidayBatch` 相符 | 通过 |
| 常驻历史接续 | `daily_history_continuation.py:184-356`、`workers/ingest.py:306-329` 存在；父进度和上批未结检查相符 | 通过 |
| 个人 gapfill 未装配 | `workers/ingest.py:295-305` 的 `daily_bars_seam(tick_bars, ...)` 未传 `gapfill`；`daily_bars_consumer.tick` 已有参数 | 通过 |
| 正式写入/共同登记 | `marketdata/daily_bars.py:443-458` 与 `daily_bars_outbox.py:128-170` 相符 | 通过 |

### 必须更正的行号

1. **第 18 行把出箱登记写成 `daily_bars.py:1346-1361`。** `1346-1361` 只是 `daily_bars_fetch_task` 的函数头和参数/初始校验；真正的 `daily_bars_outbox.enqueue` 在 `1379-1389`（`with engine.begin()` 后，`settings.daily_bars_source == "mairui"` 分支）。应改为 `daily_bars.py:1346,1379-1389` 或等价表述。

2. **第 35 行对 TB-09 回执的 `52-54` 引用不精确。** 第 52 行是发送前失败页、第 54 行是网络不明页；真正的“原发送前失败页经正式预览重新登记”在第 62 行（`TB09-R5-S2-RP01`）。若只引用 `52-54`，读者找不到“重新登记”的动作。该回执行本身可用，但引用范围应改。

### 被漏掉的入口：`_resume` 的自动 successor

- 第 9、12 行以及结论 1/4 的核心表述是“清闩不会把旧 `halted/failed/frozen` 变回 pending，旧日必须重新判缺并登记新意图”。这只对没有 `RESUME_PENDING` 标记的旧项成立。
- `daily_bars_consumer._resume`（`:1211-1301`）明确选择 `status IN ('done','failed') AND error_code='daily_bars_resume_pending'`（`:1224-1229`），并在 `:1285-1298` 通过 `intents.enqueue` 创建**新的 pending successor**；`tick` 在 `:1871` 每轮调用 `_resume`。因此：
  - 旧行本身不会被改回 pending；
  - 但 routine 的 `failed + RESUME_PENDING` 项可在清闩/暂停到期后**自动**生成后继工作，且不经过“重新判缺”；
  - `_resume` 会跳过 `multiday`（`:1231`），所以 S2/历史多日项不走这条路，但报告不能把它写成所有旧 failed 都不会自动续跑。
- 这条路径必须进入第 1 节入口表和结论 1 的限定语；否则“旧日必须重新判缺并登记新意图”与代码不符。建议结论改为：“旧行不变；普通失败项不会变成 pending，但带 `RESUME_PENDING` 的已完成/失败 routine 会由 `_resume` 生成后继；multiday 另行处理。”

## 二、触发条件与第 6 节防重

- 第 6 节的总原则正确：业务格身份不能由 `tag`、`universe` 或外壳决定；`GapfillInputs.outstanding`（`:212-283`）以及 `multiday.protected/prior_attempts`（`:418-484`）确实按代码/日期/所有者/旧预约核验，不是按换 tag 重发。
- `multiday` 的 `scope`（`:174-185`）实际含 owner、licence、start/end、codes、page_days，不含 tag；报告“换 tag 不等于换业务身份”成立。
- **但第 6 节表格把“两个手工 apply”统一写成“外壳原子标记只是第一层”不准确。**
  - `listed-apply/apply.sh:68-72` 才使用 `noclobber` 原子创建 `apply.txt`；
  - `dep1129h/backfill/apply.sh:4-7` 只是 `[[ -f apply.txt ]]` 预检查，`:23` 用 `tee` 写入，**不是原子创建**；两个进程可同时通过预检查。应写成“listed 变体有原子外壳；固定小清单变体没有，最终必须依赖正式出箱幂等/业务格认领”，并给出可验证的 outbox 行为，不能把两类混为“外壳原子标记”。
- **跨 A/B/手工统一认领**：第 6 节只说“不能靠 universe/批名各自发送”。这与 `docs/plans/auto-backfill.md:42-49,94-114` 的“相交页认领单独实现”一致，但本报告第 5 节 C 没有把该统一认领列入最小改动；如果 A/B 与手工同时上线，仅保留 `multiday.protected` 和 `GapfillInputs.outstanding` 不足以证明三者统一。报告应明确：同事务认领是新增的必要项，或明确 A/B 不在同一交易日同时启用。

## 三、第 5 节最小接缝：A/B可行，C 漏评现有上市池入口

### A. 复用对账

- `close_recon.py:52-130` 只写 `pipeline_runs`，不登记 outbox；`cli/daily_bars_gaps.py:91-120` 与 `marketdata/daily_bars_gaps.py:354-365` 是只读扫描。报告“对账只出证据、计划器发送前重新判缺”的方向正确。
- 但报告没有指出 A 的最小触发位置：`close_recon` 的 17:40/19:00 窗口与自动补缺 [19:00,22:45) 的衔接、以及由哪个常驻 tick 读取证据，仍需具名；目前只是职责原则，不足以称为“最小改动位置”。

### B. 个人 gapfill

- `workers/ingest.py:295-305` 未传 `gapfill`；`daily_bars_seam` 会把 `**options` 转发给 `tick`（`daily_lists.py:453-464`），所以从机械上只需在该调用加入 `gapfill=GapfillInputs(...)`，报告这一点可行。
- `GapfillInputs` 四个 provider 的实际实现仍不存在（`daily_bars_gapfill.py:145-151`）；报告已明确 N1、requested、paused、quota，且指出“仅补参数不够”。这一点与代码相符。
- `GapfillInputs.outstanding`、消费者登记后/发送前的 `needed`/预算复查路径均存在（`daily_bars_consumer.py:472-479,733-741`）。报告应补充：需要把 `_resume` 的 `RESUME_PENDING` 与 `auto_gapfill` 分开，否则“自动补缺”可能被旧 routine 的后继路径干扰；当前 `wake_delayed` 也特意跳过 `auto_gapfill`（`:1332-1334`），说明该边界重要。

### C. 上市池父订单

- 报告提出的结构（保留 `daily_history_continuation`/`multiday.schedule`，新增授权范围提供方）在历史多日范围上可行，但“最小”未证明：
  - `daily_market_close.advance`（`daily_market_close.py:300-420`）已经是现有上市池父计划器，包含 `pool`、`cursor`、`active_tag`、`active_ids`、`group_start`、批次保护；它只服务当日例行，但覆盖了报告所说“父订单来源”的当前实现。
  - `daily_bars_consumer.enqueue_listed_gaps`（`:1508-1650`）已经处理 `universe=listed_sh_sz` 的滞后日尾单，带 19:00–22:45、日历、旧计划、尾部证据和出箱认领。
  - 报告第 1/4 节提到了这两个入口，但第 5 节 C 只把它们作为背景，未回答“为何不能扩展现有 `listed_close`/`enqueue_listed_gaps`，而必须新建 history order 提供方”。对 S2 的历史区间，history continuation 可能更合适；但必须给出与这两个现有入口的比较和取舍，否则“最小改动位置”的结论不成立。
- `daily_market_close` 不消费 `GapfillInputs`，`enqueue_listed_gaps` 也不经过统一 auto 认领；这说明 A/B/C 同格相交必须有独立的同事务认领，而不是仅在文档中写“统一业务格”。这是本报告最需要补齐的设计缺口之一。

## 四、第 7 节验收集合：可复用，但不足以验收 A/B

- 报告列出的 `test_daily_bars_multiday.py`、`test_daily_bars_gapfill.py`、`test_daily_market_close_pg.py`、`test_close_recon.py` 均存在，适合作为隔离 PG/虚构传输的基础。
- 但缺少直接相关且已存在的用例：
  - `tests/backend/unit/test_daily_bars_auto_backfill.py`：routine/listed 双门禁、清闩后新 listed 意图、并发 tick 等，正是第 5/6 节的核心；
  - `tests/backend/unit/test_daily_bars_first_batch_cap.py` 与 `test_daily_bars_listed_expired_tail*.py`：首批 cap、过期尾单和旧证据，直接覆盖 C 的父订单/尾单边界；
  - `test_daily_market_close_pg.py` 内的 restart/after-wire 用例虽存在，但报告没有指定要跑哪些。
- 第 7 节第 2/3/5 条要求“跨 A/B/手工竞争、上批未结/网络未决/重启、实际读口零新增”，现有四个文件的列举没有直接对应的验收用例；当前集合只能证明单原语，不足以证明生产装配和跨来源仲裁。建议至少加入上述 auto-backfill/first-batch/tail 用例，并明确新增生产 heartbeat 装配与统一认领的端到端用例。

## 五、越界与敏感数据

- 报告只新增文档；未发现真实证券代码、用户标识、持仓或价格清单。第 3 节明确不复制固定清单，审查未见其泄露。
- 未发现产品代码、运行树、HALT 或数据库写入；报告声明的方法与内容一致。该部分通过。
- 但报告引用了团队工作区脚本路径与回执行号；这些不是仓库产品入口，引用时应保留“临时/人工”限定，避免后续实现把它们当成常驻入口。报告已有此限定，建议保留。

## 结论

**BLOCKED。** 主要问题不是方向错误，而是三处会误导实现的事实/边界：

1. 必须补 `_resume`（`RESUME_PENDING`）自动后继路径，修正“旧 failed 都必须重新判缺”的绝对结论；
2. 修正 `daily_bars.py:1346-1361` 出箱登记行号，及 TB-09 的 52-54 引用；
3. 第 6 节不要把非原子固定 scripts 写成原子；第 5 节 C 必须比较/交代 `daily_market_close.advance` 和 `enqueue_listed_gaps`，并把跨 A/B/手工同事务认领列为必要改动或明确不同时启用；第 7 节补入相应的既有测试。

完成上述文档修正后可再审为 PASS；无需改产品代码。
