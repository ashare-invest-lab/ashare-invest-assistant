# 日线自动回填：#546 实现说明

本文记录 `b556e62c`（#546）中的日线消费、分闩与续接行为。核对表的「相符」指说明与该版本源码相符。旧契约的不同规定与待裁事项另列如下，现场验收以只读报告为据。时刻均为北京时间。

| 条款 | b556e62c 实现 | 状态 | 待核点名 |
| --- | --- | --- | --- |
| 17:15 本人例行的识别 | `routine` 核 `daily`、无历史窗口、无有效 universe、无 `codes_filter` 键，且北京创建日等于目标开市日、幂等键匹配本人/日期/窗口/批型/序号。17:15 是调度时间，识别旧闩时按原单参数判断。 | 相符 | 后端、测试核异常幂等键与隔日旧闩 |
| 日线分闩 | `halt_file` 为例行选独立文件，其余日线（含 listed）共用另一文件。`_halted` 按相同范围查 DB halted，并按调用条件检查已尝试且仍 pending/running 的批。`process` 在单出口内核 STOP、对应闩、证书与回执。实时/名单另有文件。 | 相符 | 测试核 listed 文件与 DB 双闩下的例行 |
| 单批预算与 CLI | `batch_budget` 按服务端批型取默认值，`daily_bars_batch_budget` 只认上限内的正整数，否则为 unset。daily 每批最多 500 次请求，backfill 最多 2,000 次。`daily_bars_backfill.main` 默认演练，apply 入队的一律为 backfill，包括限定代码的任务。 | 相符 | 后端、测试核预算与无回执拒绝 |
| 保护窗与截止 | `delayed_until` 让历史任务避开开市日 [09:30,11:30)、[13:00,14:57)、[17:00,17:45)。`backfill_start_blocked` 从 22:45 起禁止启动回填。普通 daily 的 `_cutoff` 为创建日次日零点。 | 相符 | 测试核起止边界 |
| 运行中回填的截止 | **实现取创建日 22:45 为截止。** `_cutoff(backfill)`、`process` 内的 `reserve` 在预留和发送前核时，即使批已启动，达到截止也以 `daily_bars_batch_expired` 拒发。 | 待核 | 总管理员裁定截止语义，后端、测试核等待跨界 |
| 限额、疑似限额与数据缺失 | `response_signal` 区分 HTTP 状态、可信业务码和正文疑似限额。503 区分明确频率、数据缺失及结果不明。`process` 记录分类与识别时间，短停至少 60 秒并取更长暂停；明确缺失结束本轮，结果不明硬停。`mairui_get` 在共享出口按单调时钟等待至少 2 秒并复核发送门控。 | 相符 | 后端、测试核停止分类及跨入口间隔 |
| 101 日配额的恢复时点 | `process` 对 quota 按下一北京零点计算本地再准入时刻，并取已有更长暂停。共享出口另按配置持久化暂停，详见下表。供应商实际重置时间未验证。 | 待核 | 架构师、后端区分本地规则与上游证据 |
| 同日续接与不重放 | `process` 在可能发包前持久登记尝试及计划预留位置。旧批已尝试而结果不明时硬停。`_resume` 对待续批重查截止、暂停、授权和对应闩，仅以确认未发段在同一事务内建立下一序号批次并更新原标记。 | 相符 | 后端、测试核中断与重复唤醒 |
| 跨日准入范围 | `tick → enqueue_listed_gaps → _listed_history` 仅查已有的本人、历史目标日、`listed_sh_sz/backfill` 单日窗口链。入队日与目标日均须开市，最新创建日早于今天。只在 [19:00,22:45) 扫描，入队前复查时间。链中有 pending/running/halted 或待续标记则跳过。最新终因须为 expired、halt_cleared、data_missing、quota 或 done 且续接停滞。 | 相符 | 后端、测试核并发扫描与终因 |
| 哪些段可以补 | `_settled_plan` 要求字符串三元组计划及整数计数 `0 < reserved = settled ≤ len(plan)`。`_unattempted` 从候选段扣除可核历史的全部已预留前缀，缺凭据则返回空。无 plan 的最新未尝试过期批，只取 remaining 与更早已结算计划尾段的交集。中间无计划的过期尾段也须核较早凭据。库存缺行不能证明从未发过。 | 相符 | 后端、测试核连续两次跨日及混入不明尝试 |
| 新意图与单日就绪 | `enqueue_listed_gaps` 按链加事务锁，核当前授权、沪深合格名单、同码同日及 `ready_for_window`，只将仍未就绪的可证未发段交 `enqueue/_enqueue`，新创建日从 seq 0 起。单日就绪须同证书、麦蕊、不复权、查询时点可见且取得时间达到该日 17:10，另核停牌或完整字段。本扫描不覆盖本人例行。 | 相符 | 测试核已发与已就绪段的排除 |
| 日线落库 | 本采集路径的 `fetch_mairui_daily_bars` 调 `upsert_daily_bars`，普通追加遇同键保留原行。入库数、就绪数和用户可见报价日期分别核验。 | 相符 | 后端、测试核同键他源及旧盘中行 |
| 人工清闩与批准 | `daily_bars_halt_clear.main` 默认演练，要求非空批准标识。写入分支在单出口和事务内复核 STOP、范围文件与指定记录，仅将对应 halted 改为 failed 并记审计。批准标识仅供追溯。本轮授权范围见下文。 | 待核 | 架构师核实际批准记录，后端、测试核范围与幂等 |

源码入口：[消费、续接与跨日扫描](../../src/backend/app/ingest/daily_bars_consumer.py) · [入队与批额选择](../../src/backend/app/marketdata/daily_bars_outbox.py) · [采集与落库](../../src/backend/app/ingest/daily_bars.py) · [就绪与最晚启动](../../src/backend/app/ingest/daily_bars_plan.py) · [保护窗](../../src/backend/app/ingest/daily_bars_schedule.py) · [响应分类](../../src/backend/app/ingest/daily_lists.py) · [共享出口](../../src/backend/app/ingest/egress.py) · [回填 CLI](../../src/backend/app/cli/daily_bars_backfill.py) · [清闩 CLI](../../src/backend/app/cli/daily_bars_halt_clear.py)。

## 旧契约与当前实现差异

旧写法取自[日线来源契约 §1、§9.3](daily-bars-source.md)和 [C2 后继契约 (b)「DB halted 人工恢复」、(c)「live adapter」](C2-successors.md)。四项由总管理员裁定，架构师核契约、后端核实现。

| 事项 | 旧写法 | #546 实现 | 差异与待裁问题 | 待裁人 |
| --- | --- | --- | --- | --- |
| HTTP 503 分类 | 日线来源 §9.3 与 C2 (c) 均要求遇 503 整批即停，不重试、不续接；§9.3 要求写 HALT。 | `response_signal` 先识别可信业务码，再按响应区分明确频控、疑似限额、明确缺数据和结果不明。`process` 对频控及疑似限额设至少 60 秒暂停，受已有更长暂停、未发凭据与截止约束；明确缺数据结束本轮，结果不明硬停。 | 两边都停止当前批次，差异在是否一律写 HALT，以及什么条件下可另续未发段。 | 总管理员（架构师、后端核对） |
| 跨日另建 listed 意图 | §9.3 规定批次跨零点过期，不自动次日续跑，次日由运维重新申请执行回填；C2 (b) 也写明人工恢复后由运维重新发起。 | `enqueue_listed_gaps` 在后续开市日 [19:00,22:45) 用 `_listed_history` 核已有沪深 listed 单日链；闸门、授权等条件满足时，仅就可证未发且仍未就绪的页另建意图。 | 原批维持终态，但触发新意图的主体从运维扩展至自动扫描。待裁此例外的适用范围；11-18 旧链缺凭据，11-30 本人例行不在此范围。 | 总管理员（架构师、后端核对） |
| 22:45 截止 | §9.3 将 22:45 定为最晚启动时刻，届时拒绝新入队或启动续批，过零点待续批过期；未规定已开跑批次在 22:45 停发。 | `_cutoff` 取回填创建日 22:45。`process` 内的 `reserve` 在预留及发送前复核，已启动的回填到点也拒发。 | 待裁最晚启动与逐请求截止是否采用同一时刻。单批耗时与窗口容量未验证。 | 总管理员（架构师、后端核对） |
| 101 日配额恢复时点 | 日线来源 §1 对 101 记 `daily_bars_quota_deferred`，未指定供应商重置钟点。§9.3 的单批预算续接另有条件。 | `response_signal` 识别 quota，`process` 取识别后下一北京零点与已有暂停中较晚者为本地再准入时点；共享出口按 `next_quota_resume` 保留更长暂停，[仓库配置](../../config/ingest.yaml) 为北京时间次日 00:01。仍检查批次截止与授权。 | 待裁本地再准入依据。供应商实际重置时点未验证，旧批届时也不能据此重放。 | 总管理员（架构师、后端核对） |

## 授权口径与本轮范围

真调麦蕊、生产部署须人类本人批准。真调申请须列对象范围、预计请求数、最大请求数、限额和停止条件。生产写操作、清 HALT、修改或重放历史任务、删除用户数据、启用真实策略等高影响动作，未获人类具体授权时，先报总管理员汇总，由其向人类确认。依据为 TEAM-RULES.md「t251u」第 4 条。**本文档的审查不授权任何现场动作。**

T-A109 的历史授权仅涉及 H-01、S-01 两张卡的 G7 审批；#546 同步单中的授权仅限 api 卡住时重启一次、ingest 加载新代码时重启一次。见 G-OPS-D1-doc-evidence.md「同步与回退责任」和 [T-A109「用户本人决定」](../reviews/T-A109-g7-delegation.md)。

## 隔离用例定位

下列名称定位基线已有用例。G-TEST-D1-1130-rec.md「定向结果」记录了其中过期尾段和连续跨日的隔离执行结果；本轮文档修订未重跑用例。

- 分闩、节流、截止与并发：`test_routine_passes_listed_double_gate`、`test_adapter_min_interval_2s`、`test_pacing_across_cutoff_sends_nothing`、`test_next_open_day_concurrent_ticks_skip_sent_and_ready`。[自动回填用例](../../tests/backend/unit/test_daily_bars_auto_backfill.py)
- 尾段凭据与跨日：`test_listed_expired_remaining_without_earlier_proof_is_blocked`、`test_listed_expired_tail_does_not_bypass_nov18_ambiguous_attempt`、`test_listed_two_rollovers_enqueue_only_c_on_third_open`。[过期尾段](../../tests/backend/unit/test_daily_bars_listed_expired_tail.py) · [连续跨日](../../tests/backend/unit/test_daily_bars_listed_expired_tail_twoday.py)
- 批额和回执：`test_http_budget_resolution_table`、`test_open_budget_without_receipt_no_network`。[请求预算用例](../../tests/backend/unit/test_daily_bars_http_budget_t_t73.py)

来源和写入边界见[日线来源契约 §8–10](daily-bars-source.md)。11-30 例行过期与 listed 停闩的只读现场见[交接入口](../handover/START-HERE.md)。
