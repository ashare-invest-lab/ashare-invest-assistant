# DAILY-STOP-FIX｜沪深收盘计划单页隔离与 12-08 补采方案

## 0 范围与出处

本方案针对沪深全市场收盘计划（下称 DCLS），交付状态为待实现、待验收。代码与仓内规则引用统一为 `文件:行@1a95e6cf`，基线为本工作树的 `HEAD = origin/main = 1a95e6cf`。TB-41 原文为 `/workspace/team/tmux-results/TB-41-1208-GAP-ROOT.result.md`，现场取证用运行树 `main-live@b0eff0d3`。现场数据引用该原文的行号。

TB-41 的只读快照显示，2026-12-08 冻结沪深池 5,223 码，首组入队 500 页，其中 77 页已完成、1 页 `daily_bars_network` 已尝试、422 页因同组停发被标为失败且 `attempted_at` 为空。另有 1 条原始例行日线意图。父计划变成 `partial/daily_bars_listed_group_stopped`，停在游标 500，其后 4,723 个池码未入队。原文 `stats.markets` 缺口为沪 2,277 加深 2,865，脚本核算得 5,142。派单转述为 5,144，差 2，未验证。计划池余量、正式读口缺口和 TB-30 的无出箱意图数各有各的分母。`/workspace/team/tmux-results/TB-41-1208-GAP-ROOT.result.md:9`、`/workspace/team/tmux-results/TB-41-1208-GAP-ROOT.result.md:23`、`/workspace/team/tmux-results/TB-41-1208-GAP-ROOT.result.md:25-37`。

设计先对照既有停批、不重放、授权、账务和回退规则。目标表唯一写入口为 `upsert_daily_bars`，BJ 量门闩依据 PR #182 分支契约 §10，契约待合入。北交所与原始例行日线意图均在本方案范围之外。错题本 #4、#9、#10、#11 对照见第 9 节。`docs/threat-model.md:23-33@1a95e6cf`、`docs/threat-model.md:45-55@1a95e6cf`、`docs/plans/auto-backfill.md:51-63@1a95e6cf`、`docs/plans/895-SPLIT.md:50-65@1a95e6cf`。

## 1 停整日判定点

| 判定点 | 基线行为 | 改动要求 |
| --- | --- | --- |
| `advance` 维护轮处理活动组 | `_group` 保留既有已付缺数、重叠缺数及可辨认未发过期的例外，其余子运行 `failed/partial` 归为 `failed`。组成员不齐、有 `failed/halted` 或过期行有发送证据，均调用 `_stop_unsent`，父计划落 `partial/daily_bars_listed_group_stopped` 并退出。随后 `_eligible_plan` 只选 `running`。 `src/backend/app/ingest/daily_market_close.py:201-224@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:264-281@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:329-354@1a95e6cf`。 | 采用共同判定。隔离页视为已结束，活动组结束后允许下一切片入队。硬停原因已持久化时维持终止，组成员不齐或账不明照样停。 |
| `check_group` 逐页发前复核 | 消费者预约时调用 `multi.check_page`，DCLS 前缀触发 `check_group`。核父计划状态、批标签、属主、许可、收据摘要、单日窗口、成员 ID 和冻结池切片，发现组内 `failed/halted` 即拒发。 `src/backend/app/ingest/daily_bars_consumer.py:717-751@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:514-524@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:423-451@1a95e6cf`。 | 保留全部作用域校验，采用与 `advance` 相同的硬停、隔离和熔断判定。直接调用消费入口也须检查。 |
| `allowance` 批额度校验 | 预约数和尝试标记必须相符。已尝试失败须满足已结算缺数或 `_isolated_failure`，否则拒绝后续页。通用 `_isolated_failure` 另识别限流和已清闩的情形。 `src/backend/app/ingest/daily_bars_multiday.py:356-414@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:418-446@1a95e6cf`。 | 启用后的 DCLS 使用同一严格判定。Q 原预约仍计入批额度，U 只计确实消耗的预约。通用限流和旧清闩识别不得授予 DCLS 继续发送。 |

`_stop_unsent` 按计划成员 ID、目标日、许可/收据与子运行归属更新尚为 `pending` 且 `attempted_at IS NULL` 的页，也终结对应的运行中子任务，保留旧尝试标记、已结算和未决账。`src/backend/app/ingest/daily_market_close.py:227-261@1a95e6cf`。

## 2 错误分类

开关启用后的 DCLS 按硬停证据优先、严格白名单放行、其余失败默认硬停的顺序判定。先过原批身份、范围、所有闩和账务复核，再认 U/Q。正常完成、既有经证实的已结算缺格和未发过期继续按既有规则处理，硬停证据优先于这些分支。

| 类别 | 判定条件 | 证据来源 | 处置 |
| --- | --- | --- | --- |
| U，发送前网络失败 | `sending=False` 时 DNS 无结果或 DNS、连接、TLS 抛 `OSError`，返回 `(0, None)`。出口还须证明 `wire_started=False`，本次无发送标志，预约状态可对清，证据无写入故障，无 STOP/HALT。HTTP 状态为零本身证据不足。 | `src/backend/app/ingest/egress.py:285-311@1a95e6cf`、`src/backend/app/ingest/egress.py:354-363@1a95e6cf`、`src/backend/app/ingest/egress.py:897-902@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:335-346@1a95e6cf`、`docs/plans/auto-backfill.md:57@1a95e6cf`。 | 同页有界重试，每次经完整出口准入。明确可退的预约才退。耗尽后记「未发出隔离」，本组可继续。该格可按后续获批补采继续核查。 |
| Q，发送结果不明 | 同一 DCLS 码日页已终结并绑定当前活动组，outbox 与子运行均为 `failed/daily_bars_network`，`attempted_at` 非空，`response.classification == "network"`，`http_status`、`business_code` 均显式为空，`response.network_result == "uncertain_network_result"`，整数 `reserved == 1` 且 `settled == 0`，`multi.exact_unknown_wire(conn,item,page)` 为真，无 STOP/HALT、库硬闩、`recovery_hard_halt` 或 `transport_evidence_write_failed`。子运行结算、收据、原页和唯一实发记录必须一致。 | `src/backend/app/ingest/egress.py:356-363@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:849-864@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:313-353@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:363-390@1a95e6cf`、`docs/plans/auto-backfill.md:62@1a95e6cf`、`docs/plans/auto-backfill.md:77@1a95e6cf`。 | 该格自动路径零第二次发送，保留原范围、占额、原始证据及缺口，隔离清单收录并报 `daily_bars.gapfill.send_uncertain`。其他合格页可继续，原页交获批人工路径，参照 TB-20。 |
| H，限流和额度 | HTTP 103、HTTP 429、业务 103 均视为 IP 限制。HTTP 或业务 101 为额度用尽。 | `src/backend/app/ingest/upstream.py:16-35@1a95e6cf`、`src/backend/app/ingest/daily_lists.py:350-369@1a95e6cf`、`config/ingest.yaml:54-56@1a95e6cf`、`docs/plans/auto-backfill.md:58-60@1a95e6cf`。 | 立即停原计划及其剩余发送，触发页保持原账。101 至少暂停到北京时间次日 00:01，届满按第 5 节复核，原批继续停发。 |
| H，无效许可、503 | HTTP 或业务 102，以及所有 HTTP 或业务 503，含已付缺数、频率型、未知回包和业务码与 HTTP 分类冲突的情形。 | `src/backend/app/ingest/daily_lists.py:350-392@1a95e6cf`、`src/backend/app/ingest/egress.py:967-982@1a95e6cf`、`docs/plans/auto-backfill.md:61-62@1a95e6cf`，t1679u 依据见 `/workspace/team/rules/TEAM-RULES.md:247`。 | 102 停用许可。503 优先停整日计划并保留实发账，随后才细分原因。实现须在响应归一化丢失业务码前保留可信的 503 证据。 |
| H，闩、作用域和其余失败 | STOP、共享或分域 HALT、`_halted` 所见库闩、`stats.recovery_hard_halt`、`status=halted`、`DailyHaltError(transport_or_response_failed_no_retry)`、`call_cap_reached`、任一 `scope_changed`、不满足 Q 的网络不明、预约或发送证据缺坏、证据写入失败、未知错误码和未知异常。 | `src/backend/app/ingest/daily_bars_consumer.py:93-125@1a95e6cf`、`src/backend/app/ingest/daily_bars.py:818-829@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:514-537@1a95e6cf`、`src/backend/app/ingest/egress.py:730-748@1a95e6cf`、`docs/plans/auto-backfill.md:62-63@1a95e6cf`。 | 当前 DCLS 计划硬停，触发后剩余页和后续组新增发送为零。保持独立闩、原账和作用域门禁，HALT 永不自动清除。 |

## 3 改动设计

| 名称 | 默认 | 出处或验证状态 |
| --- | --- | --- |
| `daily_listed_isolate_enabled` | 关 | 拟新增，默认关来自派单；配置装配和生产开关未验证。 |
| `daily_listed_unsent_max_retries` | 2 次重试，最多 3 次出网尝试 | 拟新增，派单建议值，未验证。合法值为有界非负整数，部署允许的上界未验证。 |
| U 退避 `backoff.base_s/max_s` | 1 秒 / 60 秒 | 既有通用配置，拟复用。`config/ingest.yaml:15-17@1a95e6cf`、`src/backend/app/config_files.py:172-179@1a95e6cf`。 |
| 持久暂停下限及许可 `licences.breaker.backoff_s` | 60 秒；许可序列 `[1, 2, 4, 8, 16, 32, 60]` 秒 | 持久暂停取已有状态和 60 秒的较晚值。许可序列属于共享许可状态机。`src/backend/app/ingest/egress.py:569-587@1a95e6cf`、`config/ingest.yaml:50-53@1a95e6cf`、`src/backend/app/ingest/state.py:172-189@1a95e6cf`。 |
| `daily_listed_isolate_consecutive_limit` / `daily_listed_isolate_group_limit` | 连续 3 格 / 单组累计 5 格 | 拟新增，派单建议值，均未验证。 |
| `retry_uncertain_wire` | 关 | 可选，生产启用须编排者就人工路径另行批准，存在重复计费风险。麦蕊是否对失败连接计费未验证。本期自动调度、重开与 U 重试均不读取该选项来发 Q。未交付获批人工接线前只接受关闭值。 |
| `licences.quota_resume_at` / `BACKFILL_LATEST_START` / `MAX_CALLS_PER_TAG` | 次日 00:01 / 22:45（北京）/ 每组 500 页 | 既有配置及常量。`config/ingest.yaml:56@1a95e6cf`、`src/backend/app/ingest/daily_bars_plan.py:22-29@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:43-59@1a95e6cf`。 |

**U 的重试与落账。** 由出口将可证未发信号沿真实适配器显式传给消费者，禁止从通用 `ResponseStopError(Signal.NETWORK)`、异常类型或缺失 wire 日志反推 U。基线 DNS、连接、TLS 发生在 `at_wire` 前，通常尚未做页预约。基线可追到 `pre_send_failed`、`dropped/:pre_send`、适配器抛 `ResponseStopError` 和消费者统一结算分支，U 经各种中断实际产生的 outbox 状态、`attempted_at/reserved/settled` 和事务时序尚未逐路径实测，列为实现前核对项。`src/backend/app/ingest/egress.py:853-900@1a95e6cf`、`src/backend/app/ingest/egress.py:988-995@1a95e6cf`、`src/backend/app/ingest/daily_bars.py:382-388@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:697-705@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:972-976@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:1139-1148@1a95e6cf`。

每页用既有子运行 `stats` 记尝试序位、发送前证据、已用次数及下次最早时点。重试前先持久化尝试名额，避免进程重启重置次数。重试间隔取 `min(max_s, base_s × 2^(重试序位-1))`、60 秒、既有许可/共享暂停及退避所要求的等待中的最大值，默认间隔下界脚本得 `[60, 60]` 秒。跨维护轮等候，释放出口租约及数据库事务，复核收据、目标页、时间窗、共享暂停、限速、预约额度和三处硬闩后再取得出口。拒绝准入不计为一次出网尝试。仅可证未发且已占位的当前页可以调用既有退占逻辑，保留此前全部账。无法对清的崩溃留原占额并硬停。耗尽时同一事务终结页及其子运行，记录可核验的未发重试轨迹并派生 `isolated_unsent`。等到窗外时沿用既有未发超窗处置，不能用超窗伪造耗尽。

**Q 的唯一发送证据。** 基线 `exact_unknown_wire` 读取同一意图下所有 transport 行，要求唯一一条，发送前 `dropped` 标记也会被计入。若同页先遇 U 后实际尝试一次成为 Q，仅在已启用的 DCLS 严格模式中，让此校验识别并排除能逐条对上已持久化 U 尝试的 `dropped/:pre_send` 标记，仍要求唯一真实发送行。未知标记、普通 `wire_reject`、额外发送行或时间、范围、标识不符均拒绝。消费者转换异常时与组判定时使用同一口径。落子运行、出箱、原预约及隔离原因，保留原失败证据，由读侧推导 `isolated_uncertain`。以稳定页 ID 去重告警，只给汇总和受权人工处置所需引用。沿用 wire 后无重试、无自动恢复、无第二次发送的规则。`src/backend/app/ingest/daily_bars_multiday.py:313-353@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:319-390@1a95e6cf`、`src/backend/app/ingest/daily_bars.py:818-826@1a95e6cf`、`docs/plans/auto-backfill.md:77-80@1a95e6cf`。

**组判定、熔断与结算。** 用共同判定供 `advance`、`check_group` 与 DCLS `allowance` 使用，保留成员查询、既有已付缺数校验与过期发送证据检查。按单出口下持久化的页终结顺序计 U/Q，每格只算一次。确认有正常结算的成功页可重置连续数，待发和重试中页均不重置，单组累计数跨成功页保留。任一阈值达到即停组，`daily_bars_listed_network_outage` 写入父计划并经 `_stop_unsent` 标记未尝试成员。当前获准计划发现内部作用域漂移时保留硬停。来自无关意图或错属调用的拒绝证据不能改变其他计划。H 和熔断的终止原因须在释放该次出口租约前持久化，下一页从相同状态复核。触发时独立保留闩和占额，行情写回滚不得撤销停发。落账失败保持拒发，复用既有硬闩或未决占额保护。`advance` 投影终态，`check_group` 不依赖下一次维护轮。

组结束且池耗尽时，有隔离格统一落 `partial/daily_bars_listed_cells_isolated`，即使后来只读覆盖显示无缺口。该错误仅表示完成时有隔离项。父 `stats` 存隔离数和稳定 outbox ID 列表，分类可由既有出箱状态、子运行证据与日志复核，重跑合并去重。上线关闭时保留基线读写、停组和额度行为。开启时只改 DCLS 的拟定范围，沿用现有表和列。`src/backend/app/ingest/daily_market_close.py:362-369@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:454-477@1a95e6cf`、`docs/plans/auto-backfill.md:53@1a95e6cf`。

**写入与审计。** 在现有 `pipeline_runs.stats`、outbox 和 `ingest_request_log` 记录活动组、页重试/终结、证明和额度，硬停记录包含原原因与作用域，结算记录包含隔离 ID 与数量，重开记录包含时间、批准引用、原组、游标及候选摘要。涵盖零候选的获批重开请求，在维护审计保留零候选记录，无业务状态迁移。生产读侧按授权汇总，原始证明留在运维域。行情写入仅走 `upsert_daily_bars`，重开路径使用追加口径，禁止启用对账替换参数；其他调用方按原口径。 `src/backend/app/ingest/daily_bars.py:954-963@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:558-566@1a95e6cf`、`src/backend/app/marketdata/daily_bars.py:443-466@1a95e6cf`、`src/backend/app/marketdata/daily_bars.py:722-752@1a95e6cf`。

## 4 受影响入口

下表覆盖 `rg` 定位的全部生产调用点。仓内测试对 `status` 的直接调用及 CLI 测试另列。仓外调用方待核。表内测试名为拟验收用例。

| 入口 | 现状 | 改后 | 对应测试名 |
| --- | --- | --- | --- |
| ingest 维护轮 → `advance`，`src/backend/app/workers/ingest.py:295-322@1a95e6cf` | 例行维护后推进一个组，独立处理计划异常。 | 正常入口跑完隔离页及后续切片，保留例行优先与维护隔离。 | `test_listed_worker_isolated_page_continues` |
| `advance` → `_group`，`src/backend/app/ingest/daily_market_close.py:329-354@1a95e6cf` | 活动组有失败即停，查过期页是否有发送证据。 | 隔离格计终态，账断点和 H 仍硬停。 | `test_advance_projects_isolated_group`、`test_expired_page_with_wire_still_stops` |
| `advance` → `_group`，`src/backend/app/ingest/daily_market_close.py:384-388@1a95e6cf` | 拒绝复用已有成员的标签。 | 按完整成员集防止旧标签复用，隔离成员也构成已用标签。 | `test_listed_tag_with_isolated_member_cannot_be_reused` |
| `advance` → `_group`，`src/backend/app/ingest/daily_market_close.py:399-405@1a95e6cf` | 回读新组 ID，核对登记与计划页数，异常原子回退。 | 继续核全量成员，并校验没有丢失授权范围。 | `test_listed_registration_requires_exact_members` |
| `advance` → `_stop_unsent`，`src/backend/app/ingest/daily_market_close.py:341-352@1a95e6cf` | 仅终结活动组内未发的 pending 页及其运行中子运行。 | 支持带入熔断原因，保留原尝试、已终结行和组外记录。 | `test_outage_stops_only_unattempted_active_members` |
| `advance` → `_eligible_plan` → `_request`，`src/backend/app/ingest/daily_market_close.py:264-296@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:307-319@1a95e6cf` | 只选授权的 `running` 父计划，父锁下按日期新到旧；当日计划由合规原始意图触发。 | `partial` 仍不可选，旧计划只由显式获批重开放回候选；保留新授权计划和原始意图约束。 | `test_eligible_plan_requires_explicit_reopen` |
| `check_group` → `_group`，`src/backend/app/ingest/daily_market_close.py:431-451@1a95e6cf` | 检查作用域后，旧失败状态一律挡住。 | 读取共同判定，隔离页不挡无关合法页，坏范围及 H 仍挡。 | `test_check_group_admits_only_valid_sibling_after_isolation` |
| `process.reserve` → `multi.check_page` → `check_group` → `allowance`，`src/backend/app/ingest/daily_bars_consumer.py:717-751@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:490-537@1a95e6cf` | 每页预约复核组、批额度、缺口和旧尝试。 | 直属消费也复核，Q 继续占额，DCLS 不借宽泛豁免继续发。 | `test_consumer_send_checks_dcls_allowance` |
| `schedule` → `allowance/protected`，`src/backend/app/ingest/daily_bars_multiday.py:245-301@1a95e6cf` | 按批标签和预算登记，排除已尝试格。 | 补采候选与现场只读集合一致，登记及发前查原账。 | `test_reopen_schedules_only_missing_unattempted_cells` |
| `MairuiDailyBarsSource.bind` → consumer `send/record`，`src/backend/app/ingest/daily_bars.py:327-388@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:835-902@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:1098-1108@1a95e6cf` | 将网络结果交消费者终结，保留能核验的实发未知。 | 传递可证 U，持久有界退避；Q 留原账。 | `test_unsent_retry_survives_restart_with_bound`、`test_unknown_wire_sends_once_and_keeps_reservation` |
| 只读 CLI → `status`，`src/backend/app/cli/daily_market_close.py:10-20@1a95e6cf` | 输出覆盖、游标等汇总。 | 保留旧字段与 `no_plan/window_ended`，开启时给出隔离汇总和终态原因。内部清单由获权运维只读获取。 | `test_listed_status_cli_reports_isolated_partial` |
| 基线 `status` 直接调用测试及 CLI 包装测试，`tests/backend/unit/test_daily_market_close_pg.py:109-161@1a95e6cf`、`tests/backend/unit/test_daily_market_close_pg.py:265-266@1a95e6cf`、`tests/backend/unit/test_daily_market_close_pg.py:369@1a95e6cf`、`tests/backend/unit/test_daily_market_close_pg.py:405-406@1a95e6cf`、`tests/backend/unit/test_daily_market_close_pg.py:444-445@1a95e6cf`、`tests/backend/unit/test_daily_market_close_pg.py:576-609@1a95e6cf` | 覆盖无计划、窗口、已完成、续跑、授权让行、市场计数及 CLI 原形状。 | 关闭时完整兼容，开启时原字段语义仍可回读。 | `test_flag_off_matches_legacy_dcls`、`test_listed_status_cli_reports_isolated_partial` |
| 待新增重开 CLI → `reopen_stopped_plan(day)` | 目前只有只读汇总。 | 默认只读演练，获批 `--apply` 才原子重开原父计划。 | `test_reopen_dry_run_zero_writes`、`test_reopen_rejects_invalid_preconditions`、`test_reopen_apply_is_single_audited_transition` |
| 北交所父计划读侧，`src/backend/app/ingest/bj_market_close.py:105-117@1a95e6cf`、`src/backend/app/ingest/bj_market_close.py:130-136@1a95e6cf` | 借用既有父计划 ID、BJ 标记和组上限，有独立工作流。 | 接口与 BJ 门闩维持原口径，重开集合与新开关只作用于沪深。 | `test_listed_reopen_excludes_bj_and_original_daily` |

## 5 2026-12-08 幂等补采流程与闸门

1. **G0，准入。** 修复和开关已合入 main，获批后部署固定版本，先备份并可回滚。真 PG 验收全通过且 `skip=0` 后才可由编排者批准开启。确认有效日线授权收据、许可/属主/冻结范围与现场一致，无 STOP、共享或分域 HALT，`_halted` 两域均为假，共享暂停、优先级及出口要求满足。登记和实发均须早于北京时间 22:45，保留既有历史保护窗。真调、重开 `--apply`、部署分别由编排者在 t1119/t1120 已授权边界内另行批准并登记范围、固定版本、唯一出口、限额、闩和回退。扩权及恢复外网依用户授权规则处理。`src/backend/app/ingest/daily_market_close.py:300-319@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:371-382@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:140-157@1a95e6cf`、`docs/threat-model.md:45-55@1a95e6cf`、`docs/plans/auto-backfill.md:82-92@1a95e6cf`、`/workspace/team/rules/TEAM-RULES.md:14`、`/workspace/team/rules/TEAM-RULES.md:247`、`/workspace/team/rules/TEAM-RULES.md:996-998`。
2. **G1，只读数。** 在隔离于派发事务的只读一致性快照用 SQL 计算并记录集合和基数。取 `app.pipeline_runs.id=_id(2026-12-08)`、`step='daily_bars.listed_close'` 的 `stats.pool`，从中减目标日已有 `(code, trade_date, adj_type='none')` 行，再减 `prior_attempts/protected` 所证已尝试、预约未决和不可安全重发的格。TB-41 的 77 条 done、1 条不明 network、1 条原始 daily 意图为待对账的出箱事实，按同一码日去重并取冻结池交集，禁止用出箱条数直接减。Q 清单、BJ 和原始例行意图排除；422 条停发先证未发再参与候选，其他来源的重叠意图和无从核实的旧范围拒绝派发。缺口数以现场 SQL 为准。 `src/backend/app/ingest/daily_market_close.py:26-43@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:101-125@1a95e6cf`、`src/backend/app/db/tables/market.py:371-384@1a95e6cf`、`src/backend/app/marketdata/daily_bars_recovery.py:150-232@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:449-487@1a95e6cf`。
3. **区分物理行与正式覆盖。** 用现有唯一键排除任一来源的已存不复权行，包括本地可替换参考行、异证行、早到行和不可读行，另行列出需要核对的口径差异。主线 `src/backend/app/marketdata/daily_bars.py:539@1a95e6cf` 是后复权处理中读 `adj_type='none'`、`source='mairui'` 的原行。正式覆盖另沿用同证麦蕊、终值时点、查询可见性及完整价量或明确停牌判断，交易日北京 15:00 前取得的行不会随查询时钟补成收盘，17:10 是正式终值下界。主线 `schedule` 允许发现可替换本地参考行，因此重开须在原 `schedule` 登记和逐页发前增加追加模式下的同键存在过滤。`src/backend/app/marketdata/daily_bars.py:535-544@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:46-76@1a95e6cf`、`src/backend/app/marketdata/daily_finality.py:12-17@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:119-149@1a95e6cf`、`docs/plans/auto-backfill.md:44-49@1a95e6cf`。
4. **G2，演练与重开。** `reopen_stopped_plan(day)` 的 CLI 默认 dry-run，在只读事务输出候选摘要、剔除原因、拒绝条件及预算，不写业务表、预约或数据库审计。仅前一日计划可重开，本次还要求北京当前日期 `> day`，按本方案的「前一日」严格取北京日历昨天，超过即另报批并另定范围。要求父计划 `partial/daily_bars_listed_group_stopped`、`reopen_count<1`、原组和 `group_start` 可核，停发原因证明为单页可隔离故障，旧 H 与证据不足拒绝。TB-41 确认一个 network 失败，是否符合完整 Q 证据未验证，此项未对清则不执行。演练和执行之间持父行锁复核 G0/G1、原组成员、批准范围、批历史及标签唯一性，审计与状态变更同一事务。获批 `--apply` 且候选非空时，在原 `_id(day)` 行设 `status=running`，清 `error`、`finished_at`、`active_tag`、`active_ids`，置 `cursor=group_start`、`stats.reopen_count += 1`，保留冻结池、原子页、旧账和批准引用，回读变更后的原 ID。保留已核隔离及已尝试清单。零候选走第 3 节的零变化审计。 `src/backend/app/ingest/daily_market_close.py:34-36@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:114-125@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:278-296@1a95e6cf`。
5. **G3，续跑。** 沿用 `advance` 逐切片推进。主线 `previous` 已判目标日不同于本地日期，重开前置额外保证目标日在过去，批标签按 `-R<北京创建日>` 后缀生成，与原日标签分离，查重仍拒绝已用标签。冻结池 5,223 按每组最多 500 切分，脚本算得 11 个池切片，实际新增登记随现场缺口而减。范围以原池和审核的缺口相交，每次登记及发送前复核 `protected`、已存日线和已认领页。S2 前要求相交入口在经批维护期间可证无同格在途或并发派发，用现有唯一出口、父计划锁及分组锁复核，无法证明即关闭补采。 `src/backend/app/ingest/daily_market_close.py:314-316@1a95e6cf`、`src/backend/app/ingest/daily_market_close.py:380-420@1a95e6cf`、`src/backend/app/ingest/daily_bars_multiday.py:245-301@1a95e6cf`。
6. **G4，预算与 101。** 用 `allowance` 核每标签批上限，用适用于 DCLS 的 `booked` 核北京计费日同许可已用、未决和预约，并取收据、批准上限及可信权益的最严约束。主线 `booked_today` 只查 `auto_gapfill`，其结果不能直接作 DCLS 日总账。实施须复用或抽取现有共享出口/预约记账，校验跨入口占额并避免重复计费，DCLS 账口与当日证据未验证。登记与发前缺证即拒发，计数与预约原子化。若触发 101，即停当日原计划，至少等北京次日 00:01 和所有实际暂停中的最晚截止。届满只触发复核，收据、窗口、当日新额度证明、既有闩和单独批准齐备时，再以独立批准的续发身份派可证未发页。原批和触发页继续零发，普通 `reopen_stopped_plan` 不用于 101 硬停。按原执行卡及 B2 既有规则核定续发权限，续发接线未验证，本方案开关无此授权。 `src/backend/app/ingest/daily_bars_multiday.py:418-446@1a95e6cf`、`src/backend/app/ingest/daily_bars_gapfill.py:286-333@1a95e6cf`、`src/backend/app/ingest/daily_bars_consumer.py:731-747@1a95e6cf`、`src/backend/app/ingest/state.py:49-53@1a95e6cf`、`src/backend/app/ingest/egress.py:569-585@1a95e6cf`、`docs/plans/auto-backfill.md:59-60@1a95e6cf`。
7. **G5，回读与幂等。** 对照 dry-run 冻结快照、实际新登记、请求账、隔离清单和正式读口，验原已尝试页保持原账。重复执行同一重开动作，新入队和新发送均为零，正常维护轮仍可处理首次已登记且从未发出的合法页。写入只走追加口径 `upsert_daily_bars`，同一键重复到达不增加行或更新已有行，包括写入竞态中后来插入的原行。Q 留人工批准路径（参照 TB-20）。TB-41 中北交所 1 格原因未验证，北交所和原始例行日线意图不由该命令处理。`src/backend/app/marketdata/daily_bars.py:722-752@1a95e6cf`、`src/backend/app/marketdata/daily_bars.py:789-793@1a95e6cf`、`docs/plans/895-SPLIT.md:58-65@1a95e6cf`、`/workspace/team/tmux-results/TB-41-1208-GAP-ROOT.result.md:36-37`。

**与自动对账补采衔接。** S1 补当日沪深个人池正式缺格，按持仓、自选、本人许可和获批日期冻结分母。DCLS 沿用全市场父计划的冻结池。两条链共用 `prior_attempts/protected` 所证旧尝试防重发，S2 共享事务认领落地后，重开在登记及发前接入同一认领，覆盖交叉生产者竞态。S1 至 S3 范围沿原拆分，S3 保留 TB-20 未决人工处理。 `docs/plans/auto-backfill.md:42-49@1a95e6cf`、`docs/plans/895-SPLIT.md:19-31@1a95e6cf`、`docs/plans/895-SPLIT.md:50-65@1a95e6cf`、`/workspace/team/reports/T-895-SPLIT.md:5-9`、`/workspace/team/reports/T-895-SPLIT.md:18-24`。

## 6 验收断言与负例

实施任务在隔离真 PostgreSQL 跑真实维护轮、消费者、只读 CLI、预约和写入口。用户、许可及证券夹具均为虚构。证券代码只用 999991–999995 及相应的虚构市场后缀，遇证券识别约束在隔离测试中显式安装虚构识别器，并先证夹具会正常入队。可缩小组容量和阈值验证跨组与熔断，另用配置实际加载校验生产默认与上界。使用假时钟、假 DNS/连接/TLS 和假最终 HTTP 边界。分别计出网尝试、进入 wire 后的页发送、最终真实网络调用；真实边界装失败哨兵。每个拒发场景先以同一合格夹具独立回放可发送正对照，成功组内按实际顺序给出确切发送序列。除闩与输入证据等注入点外，保留生产方法、事务和查验顺序。以下测试均为待实施。

| 编号 | 测试名 | 可执行断言 | 会让它失败的错误实现 |
| --- | --- | --- | --- |
| A01 | `test_listed_worker_isolated_page_continues` | 夹具三格分两组，维护轮回放首格 Q、首组次格成功、下一组成功。按业务格记录假 wire 序列等于首格、次格、下一组格，下一组新登记恰一，原例行任务先于历史页。 | 保留基线 `blocked` 对网络失败的一刀切，首组次格或后组不会发。 |
| A02 | `test_advance_projects_isolated_group` | 预置已完成的 Q 和一个正常终结页，尚有一个池切片。只调 `advance`，断言计划仍为 `running`，新组 ID 集合、游标和隔离 ID 与预期相等。 | 只改逐页 `check_group`，`advance` 仍把已结束的 Q 当作阻断。 |
| A03 | `test_check_group_admits_only_valid_sibling_after_isolation` | 预置 Q 后，维护轮停在原组。直接从消费入口尝试合法同组页，假 wire 恰一。逐项替换 `active_tag`、属主、许可、摘要、窗口、ID 和切片代码，直接调用 `check_group` 均抛 `scope_changed`，各自再经消费入口确认发送增量 `call_count == 0`。 | 只改 `advance` 则合法同组页零发；省略切片校验会让错码项通过该层。 |
| A04 | `test_consumer_send_checks_dcls_allowance` | 临时缩组，预置一份 Q 占额。批剩余额度恰一时下一格恰发一次，随后检查剩余为零；只有通常限流豁免证据的 DCLS 组，直接查 DCLS allowance 抛批停异常，消费入口的兄弟页 `call_count == 0`。 | 从 allowance 的用量中扣掉 Q，结算后仍报有余量；沿用宽泛限流豁免则拒发对照泄漏。 |
| A05 | `test_unsent_retry_survives_restart_with_bound` | 参数化 DNS、连接、TLS 三处 U，默认出网尝试恰三、首末两段间隔按 `[60, 60]` 秒，首败后重启，耗尽时该格 wire 次数零、预约余额零、状态为未发隔离，同组健康格恰发一次。 | 重启把次数清零，或以 1、2 秒直接重试；耗尽走硬停也会让健康格零发。 |
| A06 | `test_unsent_retry_rechecks_egress_and_config` | 载入不同的次数及退避配置并核确切时序。中途注入较长共享暂停或限速，禁入阶段出网尝试增量零、次数账不动，解除后只到配置上限。再将时钟推过 22:45，实际 wire 增量零。 | 重试直接调用已有 socket 或绕过出口准入，暂停期间尝试数增加；用硬编码间隔则配置序列不符。 |
| A07 | `test_unsent_refunds_only_proven_current_reservation` | 在明确未发证据与已有本页预约同现时恰退当前一份，模拟无证据、写证据失败及已进入 wire 时旧预约逐字段保留、该页后续发送计数为零。 | 写成捕获网络异常就退预约，Q/无证据对照的占额随之消失。 |
| A08 | `test_unknown_wire_sends_once_and_keeps_reservation` | 首格在 wire 后抛 `uncertain_network_result`，随后重复维护轮、重启和重开演练。该格累计假 wire 恰一，`reserved/settled == (1,0)`，原页范围保持，清单恰收该 ID，告警键去重后恰一。 | 重试循环捕获 `WireNetworkError` 或重开排除集漏掉未决占项，原页会再次进入 wire。 |
| A09 | `test_pre_send_evidence_does_not_hide_extra_wire` | 同格先 U 后 Q，有可核的 `dropped/:pre_send` 时恰一次 wire，后续健康格发一次。另各加一条伪掉线标记或额外 wire 后，下一格发送增量 `call_count == 0`。 | 仍把所有日志当实发则合法 Q 被硬停；无条件忽略 dropped 则伪造标记也放行。 |
| A10 | `test_q_allowlist_rejects_each_missing_condition` | 按 Q 表逐项独立变更出箱状态/错误、子运行终态/错误、`attempted_at`、分类、HTTP 空值、业务空值、网络令牌、预约、结算、页身份、许可/收据、精确日志、STOP、HALT、库闩、硬停位、证据写失败。回包键缺失与非空分别覆盖，整数布尔替代单列。仅合法对照判 Q 且兄弟页发送恰一。每个反例共同判定为 H、隔离清单为空且同一兄弟页发送增量 `call_count == 0`。对重叠谓词仅撤单个字段或门闩，精确日志谓词用完整字段下的错日志单独验证。 | 把缺失的 HTTP/业务键默认读成空值，会误放缺键反例；仅按 `error_code=='daily_bars_network'` 判 Q 会让缺实发证据的反例出现隔离或发送。 |
| A11 | `test_hard_stops_block_remaining_plan_sends` | 参数化 HTTP/业务 101、HTTP/业务 103、HTTP 429、HTTP/业务 102、HTTP/业务 503（含缺数、频率、未知）、STOP、各域 HALT、库闩、`recovery_hard_halt`、`status=halted`、指定 `DailyHaltError`、cap、scope、未知错误码和未知异常。预置待发同组页和后续组候选，分别驱动直接消费与维护轮。断言硬停后同组及后组新增发送 `call_count == 0`，后组新增登记为零。手工移除合成文件闩或推进时钟后验证原批仍零发，原账不动。 | 把 HTTP 503 缺数归入已结算放行、把 429 走历史豁免，或先发一次再记停发。各对应子场景的计数会红。 |
| A12 | `test_expired_page_with_wire_still_stops` | 可证未发过期的旧页在获准时用新标签只发一次。相同旧页加入非 dropped 发送证据，维护轮拒发且后续 `call_count == 0`，旧预约与日志数不变。 | 看到过期且 `attempted_at` 为空就续派，忽略过期页的发送证据。 |
| A13 | `test_listed_tag_with_isolated_member_cannot_be_reused` | 向待登记标签预置仅含隔离页的旧组，调用 `advance` 后断言报 `daily_bars_listed_tag_already_used`、新写出箱为零，旧行全字段相等。 | 为了放行兄弟页而从 `_group` 的成员键删除所有隔离项。 |
| A14 | `test_listed_registration_requires_exact_members` | 注入登记返回恰好预期数、实存成员少一个的事务内故障；断言计划报 `daily_bars_listed_plan_unverified`、游标未动，保存点内已插的页和子运行全部回滚。 | 只信 `schedule.enqueued` 且省去对 ID 的读取，提交残组和游标。 |
| A15 | `test_outage_stops_only_unattempted_active_members` | 验默认连续 3 格触发；再配置累计阈值 3、连续阈值 3，用隔离、隔离、成功、隔离、待发送夹具独立触发累计熔断。父计划及选中的未尝试 pending 成员错误为 `daily_bars_listed_network_outage`，已尝试、已终结、组外记录保持全字段，触发后 `call_count == 0`。另验独立的子运行也同时终结。 | 成功时清空单组累计，会让累计反例的待发页被放行；把停止谓词扩大到已尝试成员会改掉旧账。 |
| A16 | `test_listed_isolated_pool_never_finishes_ok` | 用公共 upsert 写入合格虚构行，使池覆盖读口缺口为零。带隔离清单的耗尽计划必须为 `partial/daily_bars_listed_cells_isolated`，隔离数等于唯一 ID 数，重新投影无重复。 | 沿用仅据 `markets.missing == 0` 的 `ok` 判定，或每轮累加相同隔离 ID。 |
| A17 | `test_listed_status_cli_reports_isolated_partial` | CLI 与 `status` 返回同一汇总，精确比较无计划、22:45 的 `window_ended`、已完成隔离态、常规字段和脱敏输出。隔离终态对照连同 `issue` 和隔离数量逐值断言。 | CLI 仍只输出市场覆盖，或把终态也映射成 `window_ended`。 |
| A18 | `test_flag_off_matches_legacy_dcls` | 省略开关与显式关闭分别回放旧数据，比较基线的出箱、子运行、父游标、原因、状态汇总及发送序列。具备 Q 证据的失败仍令旧组停发，之后新增 `call_count == 0`，另有独立健康批成功对照。 | 在 `_group` 无条件启用隔离，旧组在关闭时仍推进。 |
| A19 | `test_eligible_plan_requires_explicit_reopen` | 注入新旧父计划，未重开的 partial 零登记零发，有效较新的 running 优先。获批重开后选择原身份，缺有效授权仍拒发。无合规原始例行意图的当日不新建父计划。 | 放宽 `_eligible_plan` 到全部 partial，或去掉 `_request` 的例行意图过滤。 |
| A20 | `test_reopen_dry_run_zero_writes` | 执行默认 CLI，断言事务确为只读、对所有业务连接记录的业务写语句尝试次数为零，输出候选和剔除原因，真实发送 `call_count == 0`。 | 演练里尝试写审计后回滚，前后行数虽一致，写语句监测会报错。 |
| A21 | `test_reopen_rejects_invalid_preconditions` | 参数化逐项撤销 G0/G2 前置，包括开关、批卡批准、日期为今天或更早、窗口、授权收据、各闩、相交在途、额度证明、计划身份、状态、错误、次数、原组/游标、Q/U 证据和已用后缀。断言各自拒绝，无父迁移、业务写入或新增假 wire。 | 仅校验 `status=partial` 就重开，会把 101 或同日被停批重新置 running；去掉授权复核则无收据的对照写库。 |
| A22 | `test_reopen_apply_is_single_audited_transition` | 用两个并发获批请求，在父行锁前同步。只有一次成功，计划 ID 与池不变，逐字段核游标等于非零 `group_start`、其余清空字段、`reopen_count=1` 和单条审计时间及批准引用。模拟审计写失败时整笔回滚。 | 新建父行、把游标清零或先提交状态再写审计，精确字段或原子回滚断言会红。 |
| A23 | `test_reopen_schedules_only_missing_unattempted_cells` | 分组夹具包含健康缺格、已付缺格、Q、正式已有行及本地参考行。用独立只读 SQL 求候选，重开后的新登记与假 wire 集合都精确等于候选，标签含重开当天 `-R` 日期，原不可发集合增量为零。 | 跳过 `protected` 会重发已付缺格或 Q；只按麦蕊行减集会多登记本地参考行。 |
| A24 | `test_listed_reopen_excludes_bj_and_original_daily` | 同一虚构码范围另置带 BJ 后缀的独立工作流和一条原例行意图，执行沪深重开。两类旧记录逐字段相等，各自新登记和发送增量为零，合法沪深格恰发一次。 | 补采用全部市场的应有集合，或对原始例行意图执行清空重挂。 |
| A25 | `test_reopen_repeated_apply_and_tick_enqueue_and_send_zero` | 首次已完成的真实入口流程精确登记及发送合格格。第二次同参数 `--apply` 以及后续重复维护轮的新登记、发送及重复业务写尝试计数全为零，旧账、游标、冻结集合保持。 | 每次重开都生成新后缀并重置游标、对已发格跳过保护，第二次会有登记/发送。 |
| A26 | `test_reopen_upsert_retains_existing_key_on_conflict` | 向相同 `(code, trade_date, adj_type)` 重复回放，并在发前复核与生产 upsert 之间插入独立合格行。断言每键恰一行，原价量、来源、许可、时点保持，只有首次真实缺行增加一行。 | 改成 `ON CONFLICT DO UPDATE`，或重开沿 `DailyReferenceAudit` 启用替换，会改原行。 |
| A27 | `test_dcls_budget_and_101_next_beijing_day` | 两个候选同争一份合法余量，共享旧账包含其他入口和 Q。原子预约与假 wire 均恰一，输家零发。独立回放 101 后至北京次日 00:01 前、以及到期但还有暂停/闩、缺批准、缺新额度或窗口关闭的变体，增量均为零；续发条件齐全的正对照用独立获批身份只发经证明未发的格一次，原标签和触发页仍为零。 | 只把自动个人项计入 booked 会超发；把 UTC 当北京日或到点直接唤醒原批可产生本应为零的发送。 |
| A28 | `test_disable_blocks_existing_fix_work_without_refund` | 先开启并留下已排的重开页、已领取未 wire 页及待 U 重试页，关闭后各自假 wire 增量为零。已发未决、原账和停发标记保持，进行中的结算走原键。 | 只禁止新建计划而让旧重开页继续消费，待发页会泄漏；回退若退 Q 预约，持久账断言会红。 |
| A29 | `test_listed_fix_pg_gate_rejects_skips_and_real_transport` | 门禁验同一待发布 SHA 的预期测试清单与真 PG JUnit 完整匹配，实际使用隔离 PostgreSQL，全部通过且 `skip=0`，真出网计数 `call_count == 0`，夹具代码白名单满足。分别给门禁含跳过、缺用例、错提交、非 PG、真实边界被调用及越出虚构码的报告，均拒绝。 | 只检查退出码会接受跳过及缺用例；只在日线业务入口装 Mock 会漏掉真实 HTTP 调用。 |
| A30 | `test_reopen_empty_candidate_has_audit_without_state_change` | 已获批且现场候选为空时，原 partial 和重开计数保持，无出箱/预约/行情写、假 wire 为零，维护审计恰记录一次空集和批准引用。 | 见空集直接返回，漏留占位审计；或仍切换为 running。 |

## 7 回退

开启范围以编排者批准的固定版本和执行卡为准，关 `daily_listed_isolate_enabled` 即退行为，无迁移。关闭时旧计划使用基线规则。对已登记的重开页、已领取未 wire 页及等待中的 U 重试页，用现有 `stats` 中的来源字段在选取及最后实发同时拦截，关闭后新增发送为零。实施前锁定兼容回退目标，确证旧版本也会挡住这些页后方可回退版本。需要处置旧挂起页时，先以仍认识这些字段的版本冻结并回读，再处理在途和回退。Q 继续留原占额及原记录，已进入 wire 的页只在原身份下结算。保留批准、撤销、冻结、隔离、停发和重开审计。旧版兼容和生产回退目标未验证。HALT 永不自动清除。`docs/plans/auto-backfill.md:63@1a95e6cf`、`docs/plans/auto-backfill.md:100-107@1a95e6cf`、`docs/plans/auto-backfill.md:114@1a95e6cf`、`docs/plans/895-SPLIT.md:55-56@1a95e6cf`、`docs/threat-model.md:47-55@1a95e6cf`。

## 8 未验证清单

- 现场口径。12-08 `stats.markets` 缺口与编排者转述差 2。TB-30 无意图集与冻结计划池的精确边界、实际可补集合及其基数、北交所单格原因、该网络故障根因与 Q 全套证据均未验证。
- 传输与配置。U 的完整落库与重启/退占组合、U 后 Q 的严格日志解析、重试默认上限及生产合适节拍、连续与累计阈值、服务商对失败连接是否计费均未验证。
- 执行条件。G0 收据、授权与现场闩态，适用 DCLS 的 booked 账口、共享权益与当日额度证据、S2 前相交在途证明、101 次日获批续发接线、回退目标和仓外调用方均未验证。
- 发布验证。方案尚未实现，隔离真 PG、假传输端到端、JUnit `skip=0` 与全量负例均待实施。本轮只运行文档、引用和工作树检查。

## 9 错题本对照

- #4 先对照现有即停、退避、授权和回退，U 只重试可证未发页，Q 保留占额并走人工。 `/workspace/team/rules/MISTAKES.md:18`、`docs/plans/auto-backfill.md:57-63@1a95e6cf`。
- #9 逐写入点说明审计，空候选获批执行也留审计并验收，采用既有字段承载。 `/workspace/team/rules/MISTAKES.md:30-32`。
- #10 演练验只读模式及写尝试为零，回退验既有待发项的真实调用边界零调用。 `/workspace/team/rules/MISTAKES.md:34-35`。
- #11 每条断言写会使其失败的具体错误实现，拒发用真实边界计数并设正对照，行数和独立测试名由脚本统计。 `/workspace/team/rules/MISTAKES.md:38-40`、`/workspace/team/rules/MISTAKES.md:50-54`。

[^验收计数]: `断言行数=30；不同测试名数=30；有错误实现列=30/30；每条都有错误实现列=true`

验收断言及负例表的脚本统计见脚注。[^验收计数]
