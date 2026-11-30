# 日线自动回填（按 b556e62c 已合入实现核对版）

原稿是未跟踪的工作副本，未入库，#546 的合并提交也不含原稿。本文只收录与 `b556e62c` 源码逐条对上的实现条款。表中「相符」仅指静态核对。原稿与实现的差异及授权疑问列为「待核」，以便裁定。时刻均为北京时间。

| 条款 | b556e62c 实现 | 状态 | 待核点名 |
| --- | --- | --- | --- |
| 17:15 本人例行的识别 | `routine` 核 `daily`、无历史窗口、无有效 universe、无 `codes_filter` 键，且北京创建日等于目标开市日、幂等键匹配本人/日期/窗口/批型/序号。17:15 是调度时间，识别旧闩时按原单参数判断。 | 相符 | 后端、测试核异常幂等键与隔日旧闩 |
| 日线分闩 | `halt_file` 为例行选独立文件，其余日线（含 listed）共用另一文件。`_halted` 按相同范围查 DB halted，并按调用条件检查已尝试且仍 pending/running 的批。`process` 在单出口内核 STOP、对应闩、证书与回执。实时/名单另有文件。 | 相符 | 测试核 listed 文件与 DB 双闩下的例行 |
| 单批预算与 CLI | `batch_budget` 按服务端批型取默认值，`daily_bars_batch_budget` 只认上限内的正整数，否则为 unset。daily 每批最多 500 次请求，backfill 最多 2,000 次。`daily_bars_backfill.main` 默认演练，apply 入队的一律为 backfill，包括限定代码的任务。 | 相符 | 后端、测试核预算与无回执拒绝 |
| 保护窗与截止 | `delayed_until` 让历史任务避开开市日 [09:30,11:30)、[13:00,14:57)、[17:00,17:45)。`backfill_start_blocked` 从 22:45 起禁止启动回填。普通 daily 的 `_cutoff` 为创建日次日零点。 | 相符 | 测试核起止边界 |
| 原稿允许 22:45 前已开跑的回填发至零点 | **实现取创建日 22:45 为截止。** `_cutoff(backfill)`、`process` 内的 `reserve` 在预留和发送前核时，即使批已启动，达到截止也以 `daily_bars_batch_expired` 拒发。 | 待核 | 架构师裁定截止语义，后端、测试核等待跨界 |
| 限额、疑似限额与数据缺失 | `response_signal` 区分 HTTP 状态、可信业务码和正文疑似限额。503 区分明确频率、数据缺失及结果不明。`process` 记录分类与识别时间，短停至少 60 秒并取更长暂停；明确缺失结束本轮，结果不明硬停。`mairui_get` 在共享出口按单调时钟等待至少 2 秒并复核发送门控。 | 相符 | 后端、测试核停止分类及跨入口间隔 |
| 101 日配额的恢复时点 | `process` 对 quota 按下一北京零点计算本地再准入时刻，并取已有更长暂停。原稿要求保留日配额暂停，供应商实际重置时间未验证。 | 待核 | 架构师、后端区分本地规则与上游证据 |
| 同日续接与不重放 | `process` 在可能发包前持久登记尝试及计划预留位置。旧批已尝试而结果不明时硬停。`_resume` 对待续批重查截止、暂停、授权和对应闩，仅以确认未发段在同一事务内建立下一序号批次并更新原标记。 | 相符 | 后端、测试核中断与重复唤醒 |
| 跨日准入范围 | `tick → enqueue_listed_gaps → _listed_history` 仅查已有的本人、历史目标日、`listed_sh_sz/backfill` 单日窗口链。入队日与目标日均须开市，最新创建日早于今天。只在 [19:00,22:45) 扫描，入队前复查时间。链中有 pending/running/halted 或待续标记则跳过。最新终因须为 expired、halt_cleared、data_missing、quota 或 done 且续接停滞。 | 相符 | 后端、测试核并发扫描与终因 |
| 哪些段可以补 | `_settled_plan` 要求字符串三元组计划及整数计数 `0 < reserved = settled ≤ len(plan)`。`_unattempted` 从候选段扣除可核历史的全部已预留前缀，缺凭据则返回空。无 plan 的最新未尝试过期批，只取 remaining 与更早已结算计划尾段的交集。中间无计划的过期尾段也须核较早凭据。库存缺行不能证明从未发过。 | 相符 | 后端、测试核连续两次跨日及混入不明尝试 |
| 新意图与单日就绪 | `enqueue_listed_gaps` 按链加事务锁，核当前授权、沪深合格名单、同码同日及 `ready_for_window`，只将仍未就绪的可证未发段交 `enqueue/_enqueue`，新创建日从 seq 0 起。单日就绪须同证书、麦蕊、不复权、查询时点可见且取得时间达到该日 17:10，另核停牌或完整字段。本扫描不覆盖本人例行。 | 相符 | 测试核已发与已就绪段的排除 |
| 日线落库 | 本采集路径的 `fetch_mairui_daily_bars` 调 `upsert_daily_bars`，普通追加遇同键保留原行。入库数、就绪数和用户可见报价日期分别核验。 | 相符 | 后端、测试核同键他源及旧盘中行 |
| 人工清闩与批准 | `daily_bars_halt_clear.main` 默认演练，要求非空批准标识。写入分支在单出口和事务内复核 STOP、范围文件与指定记录，仅将对应 halted 改为 failed 并记审计。批准标识仅供追溯。原稿所称 listed 清闩代批缺少现场批准凭据，见下文「授权口径与本轮范围」。 | 待核 | 架构师核实际批准记录，后端、测试核范围与幂等 |

源码入口：[消费、续接与跨日扫描](../../src/backend/app/ingest/daily_bars_consumer.py) · [入队与批额选择](../../src/backend/app/marketdata/daily_bars_outbox.py) · [采集与落库](../../src/backend/app/ingest/daily_bars.py) · [就绪与最晚启动](../../src/backend/app/ingest/daily_bars_plan.py) · [保护窗](../../src/backend/app/ingest/daily_bars_schedule.py) · [响应分类](../../src/backend/app/ingest/daily_lists.py) · [共享出口](../../src/backend/app/ingest/egress.py) · [回填 CLI](../../src/backend/app/cli/daily_bars_backfill.py) · [清闩 CLI](../../src/backend/app/cli/daily_bars_halt_clear.py)。

## 授权口径与本轮范围

仓库 runbook 与契约规定，用户机维护窗口、解除 HALT、生产启用或真实外呼麦蕊、主库切换或重命名均须用户本人批准。
仓库出处：[milestone-sync.md §3「环境变量」、§4「执行步骤」、§5「回滚」](../../deploy/runbooks/milestone-sync.md)、[ingest-halt.md「解除停机标志」](../../deploy/runbooks/ingest-halt.md)、[C2-successors.md「DB halted 人工恢复」「live adapter」](C2-successors.md)、[daily-bars-source.md §9.4「运维」](daily-bars-source.md)。

团队规则规定，真调麦蕊、部署国内服务器可由编排者审后代批。删除用户数据、花钱、以用户名义对外发送须用户本人批准。
其他成员或总管理员的转述不构成批准。出处为用户 2026-11-20 在编排者聊天的授权及 TEAM-RULES（团队规则，未入仓库）。

两处口径并存，待编排者裁定是否修订 runbook。本轮 t228u 未授权清 HALT、listed apply、CLI `--apply`、改原单或点策略。

## 隔离用例定位

以下为基线已有用例名，本次仅核对源码，执行结果待测试负责人补证。

- 分闩、节流、截止与并发：`test_routine_passes_listed_double_gate`、`test_adapter_min_interval_2s`、`test_pacing_across_cutoff_sends_nothing`、`test_next_open_day_concurrent_ticks_skip_sent_and_ready`。[自动回填用例](../../tests/backend/unit/test_daily_bars_auto_backfill.py)
- 尾段凭据与跨日：`test_listed_expired_remaining_without_earlier_proof_is_blocked`、`test_listed_expired_tail_does_not_bypass_nov18_ambiguous_attempt`、`test_listed_two_rollovers_enqueue_only_c_on_third_open`。[过期尾段](../../tests/backend/unit/test_daily_bars_listed_expired_tail.py) · [连续跨日](../../tests/backend/unit/test_daily_bars_listed_expired_tail_twoday.py)
- 批额和回执：`test_http_budget_resolution_table`、`test_open_budget_without_receipt_no_network`。[请求预算用例](../../tests/backend/unit/test_daily_bars_http_budget_t_t73.py)

来源和写入边界见[日线来源契约 §8–10](daily-bars-source.md)。11-30 例行过期与 listed 停闩的只读现场见[交接入口](../handover/START-HERE.md)。
