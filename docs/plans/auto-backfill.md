# 本机按缺口自动补采（T-A1207-AUTO-BACKFILL）

## 一、现状：例行采集会启动，缺口仍可能留下

核对基线为 `origin/main@d2d38d18`（分支 docs/auto-backfill-plan）。T-M1207-8080-STALE 在较早的 `ed5c4060` 运行树观察到，12 月 7 日的例行任务已登记，随即因共享停采被丢弃，未实际发送。路由修好后停采标记仍在，当时的 ready 仍报 ingest 正常。这是对**那次故障**的解释。本节其余结论据本基线源码；本机当前闩、证书、余额和缺口规模均未核验。

| 卡点 | 生产者、读者与停止机制 |
| --- | --- |
| 例行有钟点，个人补缺缺接线 | `src/backend/app/workers/jobs.py:slot_jobs` 按开市日北京 17:15（`DAILY_BARS_FETCH_TIME`）排例行，`beat_slots` 投 Redis，`worker_tick` 分派；`src/backend/app/marketdata/daily_bars.py:daily_bars_fetch_task` 经 `src/backend/app/marketdata/daily_bars_outbox.py:enqueue` 持久登记。另一路 `src/backend/app/cli/daily_bars_gaps.py:main` 调 N1 的 `src/backend/app/marketdata/daily_bars_gaps.py:scan`，只读输出汇总。`src/backend/app/workers/ingest.py:write_heartbeat.run_daily_bars` 调日线 tick 时没传 `gapfill`。`src/backend/app/ingest/daily_bars_consumer.py:tick/next_daily_work/process` 只有装配依赖才会调 `src/backend/app/ingest/daily_bars_gapfill.py:enqueue_gaps`，已有自动项在依赖缺失时也被拦。A1 是拟接通的写侧，A2 是拟建的只读投影。当前既不能从 N1 汇总直接发单，也不能从管理页发单。 |
| 日线授权收据 | 维护方按已批授权把文件装入 root 所有的卷，worker 与 ingest 只读挂载。日线读者 `src/backend/app/ingest/daily_bars.py:read_daily_bars_grant/_receipt_permission_ok/_parse_daily_bars_grant` 要求 root 所有的 0444 普通文件、受保护目录、专用 kind（同文件 `KIND`，路径取 `AUTHORIZATION`）、本人和许可、收据 ID、带时区起止。缺件、错属或过期则无 grant。入队保存 ID 和摘要，`src/backend/app/ingest/daily_bars_consumer.py:_authorized` 在执行时核对原绑定、approved 用户与当前许可。文件按有效期失效，代码没有“每天自动签一份”逻辑。通用装卷示例的权限不能代替日线校验。见 `deploy/runbooks/receipts.md`「用一次性 root 容器写入」。 |
| 日额度与历史授权是两种证据 | `src/backend/app/ingest/daily_bars_gapfill.py:QuotaEvidence/budget/booked_today` 要求 N0 提供当北京计费日、本许可、历史端点许可及规则引用，缺证返回未知；当前没有向生产 tick 供证的读口。`booked_today` 仅数本证当天自动出箱登记。分钟的 `src/backend/app/ingest/rate_grant.py:read_rate_grant` 和 `src/backend/app/ingest/personal_minute_close.py:_grant/_spent` 已有按用途装入的 rate_only 回执与每日批准上限，不能替日线证明余额。另有 `src/backend/app/ingest/daily_history_continuation.py:_read_order/advance`，须有操作者装入的有效订单，绑定原日线收据摘要、日期、代码、累计及单批上限。缺单或范围变化不会自行取得新授权。见 `docs/runbook/daily-market-close.md`「已授权历史缺口接续」。 |
| 名单的日额度与 apply 阶段 | 另一条名单链由 `src/backend/app/master/daily_delivery.py:read_grant/request/live_budget_issue` 读维护方所装名单回执。固定来源需 3 次 HTTP，现批 1 次（同文件 `LISTS/DAILY_HTTP_LIMIT`），计划超额即拒登记。通过预算闸后，`publish_pending` 将已取回或需结案的批次交给 worker，`apply_batch` 对 fetched 批核全套来源再应用；名单 apply 不能代日线授权或日线额度。 |
| apply、恢复与回包收据 | `src/backend/app/cli/daily_bars_backfill.py:main` 默认 dry-run，只估算；显式且获批的 `--apply` 才投队列，日历缺覆盖、当日过早、开市日保护窗等仍拒绝。`src/backend/app/cli/daily_bars_recover.py:main` 还核对批准范围摘要和调用上限。单票 SE1 的 `src/backend/app/cli/daily_bars_se1.py:_run/Receipt.save/_apply_receipt` 在发前登记一次性标记，收到响应才写回包和元数据，应用前验摘要、时间和闩；已有尝试或回包不可核就停。这是发送及落库证据。普通 backfill 没有通用的“装一份 apply 收据即批准”接口。 |
| 许可、来源与允许的证券 | `src/backend/app/config.py:Settings.daily_bars_source` 默认 off，fake 仅测试；生产日线走 mairui 分支。`src/backend/app/ingest/daily_bars.py:history_path` 校验沪深代码与市场，`src/backend/app/marketdata/daily_bars.py:daily_universe` 取本人名单。`_authorized` 与 `src/backend/app/ingest/egress.py:_row_active_licence/mairui_get` 再核许可归属、状态和暂停。端点授权、名单、开关须同时有效。配置 `config/ingest.yaml:data_sharing` 禁跨许可回落。`src/backend/selfchecks/tb05_switches.py:switch_cases` 检查 `src/backend/probes/run_all.py:apply_switches` 对探针选项与白名单的解析，仅作用于复测进程。 |
| HALT、STOP、PAUSE 与维护权 | 人工可写 STOP 或共享 HALT，出口故障可经 `src/backend/app/ingest/egress.py:_write_halt`、`src/backend/app/ingest/daily_bars.py:persist_halt` 留闩。共享 `src/backend/app/ingest/daily_lists.py:HALT`、日线的 `HALT/ROUTINE_HALT` 分别影响全部、历史及例行。`src/backend/app/ingest/daily_bars_consumer.py:HALTED/UNCERTAIN/_halted/_intent_halted` 读 outbox 和运行账，识别 halted、带硬停标记的失败及已尝试未结项；自动项还查另一域。文件丢失不会清库闩。Redis 运维 PAUSE、许可或 provider 的计时暂停也能挡发送。运维凭既有批准（含明确覆盖该动作的已批执行卡）按原流程处理对应文件，再经 `src/backend/app/cli/daily_bars_halt_clear.py:main/_check_clear` 以批准号、目标 ID、预期冻结数清指定库闩并核实旧批冻结；解冻和重挂另有动作。`src/backend/migrations/versions/0046_halt_clear_maint_entry.py:upgrade` 用受限维护函数与审计，授 aia_maint 执行，收回 API/ingest 权限。见 `deploy/runbooks/ingest-halt.md`「解除停机标志」。 |
| 出口准入、批 cap 与共享账 | `src/backend/app/marketdata/daily_bars_outbox.py:batch_budget` 和 `src/backend/app/ingest/daily_bars.py:daily_bars_batch_budget` 在收据前验批型和硬上限；非法预算记 unset，拒绝出网。T-B130 验证收据和环境变量不能调大批限（`src/backend/selfchecks/test_tb130_http_budget.py:test_limit_not_widened_by_env_or_receipt`）。`src/backend/app/ingest/egress.py:single_egress/mairui_get` 在 PG 会话独占租约中查共享暂停、本人证和高优先级。`src/backend/app/ingest/egress_limiter.py:reserve/mark_wire/settle` 锁定共享节奏行，在 wire 前持久计 HTTP 次数和额度单位、结算暂停，遗留 token 会触发保护窗。迁移 `src/backend/migrations/versions/0049_mairui_egress_limits.py:upgrade` 建共享账。抢不到租约、等槽、账不可读均不能越过出口。累计数、批 cap 和每分钟速率本身都不能回答“今天还能补多少”。 |
| 现有调度和进度的边界 | `deploy/compose/docker-compose.yml` 的 beat、worker、ingest 常驻；`deploy/scripts/up.sh` 启栈，`deploy/host/dockerd-autostart/install.sh` 装登录时的 daemon 钩子。`docs/runbook/windows-local.md` §3 与 `deploy/host/README.md` 说明启动环境；仓内 deploy 未见专派补缺的 cron、systemd service/timer 或 Windows 计划任务注册，宿主私设任务**未验证**。`deploy/scripts/restart-guard.ps1:Get-LockMetadata` 所在脚本在重启前查已有回填锁，不创建定时任务。`src/backend/app/ingest/scheduler.py:Scheduler.acquire` 从已提交项按优先级和证书分配，不能发现缺口。`src/backend/app/ingest/daily_market_close.py:advance` 可从当日例行意图推进收盘组；历史订单的 advance 也能续已授权组；`src/backend/app/ingest/daily_bars_consumer.py:enqueue_listed_gaps` 核查既有上市池计划。三者都有既定范围。旧 `src/backend/probes/tb140_history_backfill.py:run_batch` 和 `src/backend/probes/tb140_history_supervisor.py:run_supervised` 由操作者给代码文件、本地计数账和 STOP，按 done 集合循环，使用独立连接/持久化回调。把 supervisor 定时拉起无法提供正式缺口、共享占额或写入授权。 |
| 日历、终值与不明发送 | `src/backend/app/ingest/daily_bars_plan.py:window_days/ready_for_window` 需要连续日历与合格终值，N1 的 `_assess` 汇总可能同时含真缺和已有但不可读的格。`src/backend/app/ingest/daily_bars_gapfill.py:GapfillInputs.classify/outstanding/OriginalRequests` 查同键库存、SE1 和旧恢复范围；`src/backend/app/marketdata/daily_bars_recovery.py:prior_attempts` 核已预约页。不能证明未发时会挡重叠工作，即使目标表为空。 |
| 页面与健康状态 | `src/backend/app/workers/ingest.py:_mairui_halt_scope/heartbeat_payload` 报停发域；`src/backend/app/licences/ingest_status.py:_halt_alerts/build` 在可信主实例心跳上生成 `mairui.halted`。`src/backend/app/api/v1/health.py:ingest_state/health_ready` 检查依赖、心跳及 PAUSE，不能证明日线齐备。基线 PR #869 已将八键写入 `docs/api-contract.md` §7.9，章节明示 A2 尚未落地。 |

## 二、方案：用一次有界授权驱动每日判缺、排期和复核

本方案沿用 `docs/threat-model.md`「写库门闩」。下述授权版本、接线、续跑和生产验收均为待实施设计。

**验收对象**是人在验收日前已启用的本机系统。一个北京开市日内，系统从库中发现获批范围的既存缺口，按可用窗口、许可额度和优先级补齐，经用户正式读口复核。当日 agent 操作数为零，包括装收据、给名单、开闸、推队列、补跑 CLI。先交付 A（当前用户名单内沪深不复权日线），再交付 B（单独批准的沪深上市池历史区间）。每次验收先冻结预期集合和可用容量，全程跟踪这个分母。遇硬停、容量不足、结果不明或有价未到时要报告未完成的范围和原因；把这些格从分母摘除不能算通过。

### 授权与额度如何跨日生效

生产操作的授权口径以团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 14 行、第 996-998 行为准。

| 可由编排者代批的事项 | 须用户本人批准的事项 |
| --- | --- |
| t1119/t1120 核定范围内的全市场麦蕊补全、真调麦蕊、#639 已批升级、按卡清闩和冻结、`--apply` 续批；国内服务器生产部署（先备份、可回滚，团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 247 行「11-16 05:44 MST 红线审批委托」）。由编排者登记范围、固定版本、唯一运维出口、限额、闩与回退条件，依既有授权执行，无须再次向本人索批。 | 删除用户数据、花钱、以用户名义对外发送、恢复外网出口、启用策略，以及超出本人已批范围或条件的扩权。 |

`docs/threat-model.md`「硬红线」是更保守的基线，二者不一致处以团队规则为准，威胁模型另单对齐。**HALT 永不自动清除。** 人工清除按上表批准，并按本方案「可观测性与人工闸门」下的动作表核验清闩凭据。

1. **首启须有明确的生产执行卡，系统不能自授权。** 自动执行许可默认关闭、可撤销、有版本。只有已授权任务的生产执行卡明确覆盖首次启用自动补采、固定已审版本和运行边界，才由编排者审定、运维按卡启用。t1679u、t1120 均未单独授予本功能的首启权。编排者在原授权边界内核定授权版本，运维经本机受控维护入口登记批准依据、授权人、用途、本人许可绑定、端点、证券范围规则、目标日范围或滚动规则、时区、开始/到期、批上限及每日与全期支出边界。观察开关、旧单次收据、已有手工卡及 TDX 导入批准均不授权本功能。临时停用后再启用须核原卡的范围、条件和有效期。部署所需批准按「可观测性与人工闸门」动作表的三类办理。
2. **授权只建一次，日预算由机器核算。** 拟用独立的新表持久保存受保护的授权版本，调度身份只读，另设写入预算/进度的最小权限。以本地 `origin/main@63804ff7` 为据，`src/backend/app/ingest/daily_bars.py:AUTHORIZATION/read_daily_bars_grant` 仍读 root 所有的 `/run/aia/receipts/mairui-daily-bars.json`，迁移 `src/backend/migrations/versions/0035_c2_daily_bars_outbox.py` 的 `daily_bars_outbox` 仅以 `receipt_id`、`receipt_digest` 绑定原收据，现有迁移没有日线授权版本表。在自动项登记时记录授权版本、摘要、本人许可和计费日；发送前用同一版本重读撤销/过期状态。自动写侧从 `enqueue_gaps` 到 `enqueue`、`next_daily_work/process` 和发送前检查均显式传入受控的授权读者，禁止在某一层悄悄回落到原文件。无旧日线收据、例行未创建意图的开市日，A1 仍能在有效委托下直接从 N1 排缺。旧人工 outbox 继续验证原文件 ID 和摘要。给自动项显式区分授权来源，到期不降级为旧收据，也不从完整性审计或当日证明反向签发权限。这样跨日不需 agent 换文件，后台也无需 root 写收据卷。
3. **N0 提供当日可信证据。** 输入为已核定、带有效期的本人供应商权益记录及同证共享使用账，保留端点、计费边界、来源引用与权益版本。有日上限时，用能重建余额的期初额度/带时点余额、时点后的其他用途消费、已发与未决预约对账；若同证存在账外使用，须有覆盖它的权威余额或使用证据。只有已证此端点无日额时可走 `rate_only`，仍受用户批准的分配额、批 cap 和速率约束。每天按批准规则新建计费日记录，授权撤销、来源变更、证明过期、无法归属或对账差异立即停自动项。首版仅消费已获准的本地证据；新供应商取证接口及其费用、鲜度**未验证**，禁止靠试请求探额度。
4. **同一预约只扣一次。** 为每个业务页与实发尝试关联唯一预约，持锁比较“权益可分配额、用户当日/全期剩余、当前批剩余”后原子预约，再在 wire 边界复核。日预算含例行、手工以及其他数据集对同证共享权益的占用，按同一计量单位计算。把 `booked_today` 已覆盖的自动预约计入一次，不能先从输入余额扣除又在 `budget` 中再扣；未决继续占额，只有可证从未进入发送才可退占。保留授权、预约、实发、结算各自的时点，跨日未决继续关联原尝试，换许可、换批 tag、换收据或重启不得重置它。

### 缺口与排期

- **冻结分母。** A 从 `src/backend/app/marketdata/daily_bars_gaps.py:_owners/_eligible/_scan_day/_assess` 提取逐格只读判断，按当前持仓与有效自选、本人许可、获批日期、目标日已上市沪深股票取交集。扫描窗口可沿用 20 个开市日（`src/backend/app/cli/daily_bars_gaps.py:main` 默认），不越过授权边界。B 按获批起止、已到终值的开市日和当日在册名单冻结池、范围摘要与父单游标；先前 B 草案首段下界为 2026-11-13（T-M1207-MR-AUTOBACKFILL-plan §0），具体上界以本次批准记录为准。B 只存不推。日历缺段或归属不可证的日期标待核。
- **以正式可读值结案。** 北京 15:00 是收盘候选下界，17:10 是终值门槛（`docs/api-contract.md` §7.9、`src/backend/app/marketdata/daily_finality.py:FINAL_AFTER/final_at`）。判原行时比较该行的 `fetched_at` 与目标交易日门槛，且不晚于查询时点。依 `docs/contracts/daily-bars-source.md` §11.4 取同证可见原终值或有效重收值，后者以证据时点为终值可见时间，保留原到达时间。已齐、已证停牌跳过，早到、停牌待核、同键异证或不可读单列。仅为终值后已证实无行的格排期。盘中值、分钟数据和 TDX 公共行不能填成本人正式日线。
- **把扫描与发送解耦。** 维护轮在只读一致性快照中取得候选；释放快照后，复用 `src/backend/app/ingest/daily_bars_gapfill.py:GapfillInputs` 的 scan、requested、paused、quota 输入。在登记与 wire 前定点复核，避免在出口锁中反复全量扫描。requested 取旧 d1-1130、SE1、手工、例行及接续单原始冻结范围、预约、回执与当前 outbox；旧记录含旧许可，重叠或不能证明未发则不派。A 每项一码一开市日，依据 `src/backend/app/marketdata/daily_bars_outbox.py:_enqueue`；拟在同级内沿用每证轮转，同证先处理当日仍可完成的缺口，再按最老未结目标日和代码稳定推进。剩余集与游标落 PG，保证已纳入的旧范围可复查。B 由父单在旧批结清后才登记下一组。A/B、例行、历史接续与手工在相交页上共用事务锁和唯一认领，幂等键与原业务格绑定。rollq 保持暂停，切换前核清旧账。
- **节奏。** 在 ingest 的 `write_heartbeat` 接维护轮唤醒，进度以 PG 为准；重启或 Redis 唤醒丢失即从上次已提交进度复核。`_history_can_start` 和 `src/backend/app/ingest/egress.py:_history_yield` 让实时、例行先行，按 P2 逐页让出。自动项只在开市日北京 **[19:00, 22:45)** 登记及实发（`src/backend/app/ingest/daily_bars_gapfill.py:GapfillInputs.held`、`src/backend/app/ingest/daily_bars_plan.py:BACKFILL_LATEST_START`）。传 `wire_deadline` 取授权到期、订单截止、窗口结束中最早者，等槽跨线也停止。另尊重既有保护窗（开市日北京 [09:30, 11:30)、[13:00, 14:57)、[17:00, 17:45)，取自 `src/backend/app/ingest/daily_bars_schedule.py:delayed_until`）。Windows/WSL 和 Linux 均由 Compose 常驻路径派单，重启恢复的验收包含无交互登录的情形。
- **速率与批量。** 全出口滚动 60 秒共享上限 5000、历史首档 3000/分钟，逐页取剩余共享量、历史量、端点限制、证书档位和覆盖值中适用的最严限制。完整历史分时端点另限 60/分钟，不套到普通日线。出处为 `config/ingest.yaml:licences`、`src/backend/app/ingest/egress_limiter.py:WINDOW/_pacing_rates/_quota_policy`、`docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md` §0。按 HTTP 次数和额度单位分别记账。有更严的历史调用节拍时保留两次请求至少间隔 2 秒，出自 `docs/contracts/C2-successors.md` (c)；跨进程重启能否守住这个间隔**未验证**，上线前在共享出口验。例行每批 500、backfill 每批至多 2000 来自 `src/backend/app/ingest/daily_bars.py:DAILY_BARS_BATCH_LIMIT/DAILY_BARS_BACKFILL_BATCH_LIMIT` 及同文件两项 CEILING；既有历史接续每批最多 500 页（`docs/runbook/daily-market-close.md`「已授权历史缺口接续」），对应 `src/backend/app/ingest/daily_bars_multiday.py:MAX_CALLS_PER_TAG`，拟 B 取该较小上限及授权剩余的交集。现行 `budget` 还会取回补批 cap、档位限频、本人覆盖值与可证剩余的最小值，再以 `booked_today` 比较，这是对自动登记量的保守约束。任一批达 cap 只结束本批，有核实余量和时间才另开下一批。
- **完成判据。** 新页只经 `src/backend/app/ingest/daily_bars.py:MairuiDailyBarsSource.bind/fetch_mairui_daily_bars`、`src/backend/app/marketdata/daily_bars.py:upsert_daily_bars` 追加缺行。重复到达走既有同键核查，禁止旁路 SQL 或覆盖异证行。某页已发并结算为空仍记缺口及已用额度。只有冻结集合逐格终值可读或已证停牌、未核数和发送待对账数均为零才报完成；每次仅登记任务、队列排空或 HTTP 成功都不足以结案。

### 停止、退避与有限续跑

读 `src/backend/app/ingest/daily_lists.py:response_signal` 的 HTTP 与业务码，结合 `src/backend/app/ingest/egress.py:_persist_pause/mairui_get`、`src/backend/app/ingest/daily_bars_consumer.py:_pause/_transport_evidence/process` 的截止、预约和实发记录。拟在子项结算事务锁住批状态，下一页从同一状态复核，避免父任务稍后投影期间继续发送。

| 观察到的事实 | 调度决定与再次可调度的条件 |
| --- | --- |
| 尚未发送，实时优先、等槽、窗外或临时抢锁失败 | 只释放可证明未实发的本页占用；取共享槽的最早时点与下个合法窗口，到时重查缺口、授权、所有暂停和预算。Redis/PG 状态不可核时不发。维护轮在本地继续，不忙循环。 |
| HTTP 103 或 HTTP 429；HTTP 200 等回包内识别出业务 103 | 立即整批停，触发页永不自动重试。记录实际协议层与来源；只有原记录丢失细分且能确认 IP 限制时用合并分类。配置暂停 120 秒，3600 秒内累计 3 次升级为 3600 秒（`config/ingest.yaml:licences.ip_limited_pause_s/ip_limited_escalate`）。取 provider、许可、升级和 retry_at 的可证最晚截止。 |
| HTTP 101 或业务 101 | 标记 QUOTA 并立即整批停，不重试触发页。配置北京次日 00:01（`config/ingest.yaml:licences.quota_resume_at`、`src/backend/app/ingest/state.py:next_quota_resume`），实际等待还取已持久化的最晚暂停。到点须取得新计费日有效证据。在供证与共享占额核对前，不能仅凭 101 推算日余额。 |
| 上述 103/429/101 的计时暂停到期 | B2 生产开关在 P1 批准单前保持关闭。编排者核准这项恢复语义后，须按执行卡启用开关并续发。计时须有明确截止，届满只触发复核；硬闩与运维 PAUSE 均未生效、原账完整、窗口及新预算均通过时，才可另派**可证未发页**。A 保持停批；截止不明则停批并待核。依据团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 15 行及 `docs/api-contract.md` §7.9。 |
| HTTP 或业务 503（含已付缺数） | 所有 503 先立即停发、停整批，触发页不重试，剩余页不得继续发。随后按 `response_signal` 区分已知缺数、频率型和未知回包，记录缺口及已付占额，按适用执行卡核查和人工处理。依据 t1679u「503 即停」（团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 247 行）及 `docs/contracts/daily-bars-source.md`「503 一并即停」。 |
| 其他 HTTP、业务或传输失败 | 102/禁用/过期停用该许可。当前配置一般退避基数 1 秒、上限 60 秒（`config/ingest.yaml:backoff.base_s/max_s`），不能借通用退避重放已发日线页。超时、半包、wire 后崩溃、预约/回执缺失均保留占额及原范围，不能排除实发即隔离并报不明。 |
| STOP、共享/分域文件 HALT、DB 硬闩、路由保护、人工 PAUSE、撤权或已达硬截止 | 规划、领取、等槽后实发前逐层复核。相应范围停止，保留在途结算和账；系统绝不自动清 HALT、解冻、清 Redis 人工暂停或恢复出网。文件闩、库闩及原始审批归属独立。关闭自动派单立即拦新登记与尚未实发的自动页，已发项据实结算。 |

### 可观测性与人工闸门

`/api/v1/health/ready` 继续回答服务就绪。验收另看管理员采集状态及正式数据读口。拟 A2 默认关闭 `daily_bars_gapfill_alerts_enabled`，独立于派发开关；开启后由服务端在 `GET /admin/ingest/status` 汇总以下事实。管理页按原顺序显示契约固定文案，保留原权限（非管理员 404）。所有键及原因取自 `docs/api-contract.md` §7.9，不新增键。

| 告警键 | 级别 | 证据及原因 |
| --- | --- | --- |
| `daily_bars.gapfill.missing` | warning | 终值后确有缺口，terminal_gap。 |
| `daily_bars.gapfill.quota_unverified` | warning | 已评估范围缺额度证明、证明过期、错属或对不上共享账，quota_unverified。 |
| `daily_bars.gapfill.quota_exhausted` | warning | 有待处理项，可信权益与账本共同证明当日可分配量已尽，quota_exhausted。 |
| `daily_bars.gapfill.batch_stopped` | warning | 限制已停批，upstream_103、upstream_429、upstream_101；仅有可信合并记录时用 upstream_ip_limited。 |
| `daily_bars.gapfill.halted` | critical | 有硬停证据，hard_halt。 |
| `daily_bars.gapfill.paused` | warning | 有运维暂停证据，operator_pause。 |
| `daily_bars.gapfill.send_uncertain` | critical | 原范围、占额、实发或响应有断点，不能排除已经发送，send_uncertain。 |
| `daily_bars.gapfill.pending` | warning | 扫描失败、已授权读失败、快照失鲜或覆盖未证，分别为 scan_failed、projection_read_failed、snapshot_unverified、coverage_unverified。 |

同键按影响域、目标开市日段与原因去重；先 critical 后 warning。既有 `mairui.halted` 保留共享优先及四条范围文案，可信主心跳时在同级新增键之前，可与补缺硬停并存，计时停批本身不生成硬停。截止缺证时省略截止并报待核；独立事实继续展示。API 只读已授权的运行账、N1 和心跳脱敏投影，禁止用 API 身份直读出口限速表。摘要仅按 §7.9 白名单显示范围、日期、原因、可公开的计数及有效截止；不含用户、许可标识、代码明细、绝对商业额度或原始诊断。PAUSE 中也可查，局部投影失败返回 pending 并保留既有结果；关闭观察开关即省略新增块与八键。告警留在本机。

| 动作 | 审批与执行边界 |
| --- | --- |
| 首次启用自动补采 | 已授权任务的生产执行卡须明确覆盖首启、固定已审版本和运行边界，由编排者审定、运维按卡启用。t1679u、t1120 均无本功能的单独首启授权。自动项凭有效授权版本在合法交易日派发。 |
| 真实调用麦蕊、人工 `backfill --apply` 续批、授权版本落库 | 编排者依「授权与额度如何跨日生效」的两列表在原授权内审定并登记依据，运维按卡经唯一获批出口实发。t1679u 的真调须遵守即停条件、记录代批依据并事后向用户报告。人工续批走独立 CLI，授权版本经受控维护入口落实。例行采集、看板账号及自动服务均无权授予委托。 |
| 国内服务器生产部署 | 按 t1679u 由编排者审后代批并登记依据，先备份、可回滚，事后向用户报告。 |
| 本机 #639 限定升级 | 按原批准卡执行，核对卡上固定版本、服务、迁移范围与回退条件。 |
| 同类本机后续升级 | 按 t1113 核验已审核的固定版本，保留本机改动，明确交付范围与回退办法，由总管理员裁定、Grok 调度，完成后向用户报告。新部署或升级须符合相应类别的批准条件，方可按既有批准执行。 |
| 恢复外网出口与原出口续发 | 恢复外网出口须用户本人批准，t1679u、t1120 均未覆盖。仅在原已授权出口按卡清闩后续发时适用原卡，须核现有闩和暂停；有明确截止的计时续发走 B2，生产开关须等 P1 批准单并按执行卡。 |
| 按卡清 HALT、冻结 | t1120 已覆盖，按卡清闩、冻结无须再次向本人索批。由授权运维核路由、全部受影响范围、文件闩与库闩、维护角色和审计，凭原批准号及对应目标和冻结范围执行。超出执行卡的清闩须用户本人批准。HALT 永不自动清除。 |
| 解冻原批、解除人工停发 | 分别核对原批解冻和解除人工停发各自的原批准，由授权运维按对应流程执行；自动服务没有清闩权限，重启不能代替解除。 |
| 原卡内核定与扩权 | 编排者可在原卡范围内核定对象、日期和运行额度。删除用户数据、花钱、以用户名义对外发送、启用策略，以及超出用户本人已批范围或条件的扩权，均须用户本人明确批准。扩权含无新增费用的扩市场、超获批期限或日期及超出已批上限的提额。 |

### 实现单与依赖顺序（均待实现、待验收）

下表共 13 张实现单。每单独立验收和回退，连同必要测试净增超过 800 行时提醒审查人加看。以下 PG 均指隔离的真实 PostgreSQL、虚构证券和用户、受控时钟、本地假 transport；不使用实证或生产数据。后端验收从实际入口走到持久化与相应读口，不能仅断言函数被调用。可复用 `tests/backend/unit/test_daily_bars_gapfill.py`、`tests/backend/unit/test_daily_bars_halt_clear_pg.py`、`src/backend/selfchecks/test_tb130_http_budget.py`。测试随实现提交，独立复核。

| 实现单 / 建议归属 | 范围与依赖 | 独立验收 | 单独回退 |
| --- | --- | --- | --- |
| 授权版本迁移 / 后端 | 独立先交付。仅建受保护的日线授权版本表、约束与索引，提供 `upgrade` 和 `downgrade`。受控入口、角色授予和消费者行为归下一单。 | 隔离真 PG 跑 `upgrade` → `downgrade` → `upgrade`，逐步核对本单对象创建、撤除和重建，确认原有对象和数据完整。有授权或撤销记录时验证拒绝降级并保留记录。 | 在行为单未启用、无依赖读写且无授权或撤销记录时可单独 `downgrade`；已有记录时按行为单回退并保留表及历史。 |
| 授权版本与开关 / 后端、运维 | 首个行为单，依赖已独立交付的授权版本迁移。定义在原授权内登记授权版本和撤销的受控入口、只读执行角色、默认关闭的开关及自动项授权来源识别。先让所有消费者识别新类型并默认拒发。 | 真 PG 经正式入口验证获批维护身份可登记、未获批身份被拒；默认、错属、过期、撤销、未知类型零发送。两日读取同一有效授权，无文件换装；旧收据绑定仍验。 | 禁用自动授权读者，保留授权及撤销历史。 |
| N0 权益证明 / 后端、运维 | 依赖授权版本。接本地可信权益，按计费日生成可复核证明，接口明确余额时点及已含占用。 | 真 PG 跨北京午夜、许可更换、证明过期、账外使用无法核对及两种规则测试；缺证停自动项，原例行按原规则。 | 关闭证明提供者，自动项回到缺证。 |
| 日额度迁移 / 后端 | 仅建日额度表、约束与索引，提供 `upgrade` 和 `downgrade`，不改任何行为。 | 隔离真 PG 跑 `upgrade` → `downgrade` → `upgrade`，逐步核对本单对象创建、撤除和重建，确认原有对象和数据保持完整。 | 独立发布阶段可执行 `downgrade` 撤除本单对象。已有占项时按预约对账单回退，保留账表。 |
| 角色授权与预约对账 / 后端 | 依赖 N0 和日额度迁移。授予可收回的最小角色权限，复用共享出口，持久关联所有共享用途、业务页和实发尝试，原子预约日/全期额度并对账。 | 真 PG 验证角色授权与收回，两会话并发争最后一份，例行/手工先占、预约后崩溃、wire 拒绝、wire 后崩溃及换日逐项对账，同时验证共享上限、较慢节拍和未决不退款。 | 停用自动预约并收回本单授予的角色权限，保留已占项、共享节奏账和未决状态。 |
| N1 逐格判缺 / 后端 | 可与授权单并行。抽取日线逐格可见性与历史范围解释，只读输出 A1 输入。 | 真 PG 通过扫描入口核已齐、早到、同证重收前后 as_of、停牌冲突、异证同键、休市与缺日历；保留原 CLI 汇总语义，零写零发送。 | 退回原只读扫描；消费者缺输入即停。 |
| 相交页认领 / 后端 | 依赖授权版本与 N1。为手工、例行、遗留订单及自动候选提供同事务仲裁，识别冻结计划相交、旧许可与缺损历史。 | 真 PG 从旧 CLI 投递的 worker 入口和新候选同时登记，一页只归一方；SE1 标记缺回执或旧范围缺失时禁止自动认领。 | 停自动认领，保留旧任务与已有预约。 |
| A1 驻留派发 / 后端 | 依赖 N0、角色授权与预约对账、N1 和相交页认领。装配 GapfillInputs、自动项开关及授权读者；登记、发前均复核，失败与例行隔离。 | 真 PG 从生产维护 tick、outbox、假上游直到正式读口；含双实例、重复 tick、丢唤醒、窗口边界、撤权、旧 SE1 账不全和手工重叠。无旧日线收据、例行未登记也能在新授权内补齐；次轮已齐零发送。各类 503 均立即停发，触发页和剩余页无新增发送。 | 关闭 A 派发，保留账与在途结算，确认旧版本不会消费自动项后再退版本。 |
| A2 只读状态 / 后端 | 依赖 A1 状态，沿用 §7.9 契约，补心跳投影和 API。 | 真 PG 运行账加隔离 Redis 驱动管理 GET，逐键触发/撤去、排序、失鲜、404、开关关闭省略、PAUSE 可读；与 ready 对照，全程无出箱增长。 | 关闭独立告警开关。 |
| A2 管理页 / 前端 | 依赖 A2 API。复用采集页轮询、固定文案和原鉴权。 | 联调真 PG 测试后端，逐键呈现；关闭、待核、无告警及无权限均符合契约；无客户端写操作。 | 回退页面组件，API 和采集照原策略工作。 |
| B1 冻结范围与分批 / 后端 | 依赖 A1、角色授权与预约对账和原任务对账。按编排者在原卡内核定的上市池和日期建父单、分批游标，原收盘组优先；旧 rollq 和相交多日单先交接。扩权按人工闸门动作表报批。 | 真 PG 经维护轮由两个竞争进程派批，批 cap 用完且已对清才换 tag；同格跨 A/B/旧计划最多实发一次；重启保留预算、剩余集和已付空页，能独立复核完成。已付缺数 503 先停发，保留缺口和占额，剩余页零发送。 | 关闭 B 派发并隔离尚未实发的 B 子项，核账后方可交还人工。 |
| B2 计时续跑 / 后端 | 依赖 B1、编排者核准的恢复语义及独立默认关的恢复开关。B2 生产开关在 P1 批准单前保持关闭，按执行卡只续明确截止已届满且可证未发的页。 | 真 PG 回放 HTTP 103/429/101 和 HTTP 200 内业务 103/101；缺 P1 批准、执行卡不适用、截止不明、仍有硬闩、缺证或越窗均保持零发。STOP、HALT、102、503、发送结果不明走人工。到期且全部条件通过才发未发页；重启无重复、无清闩权限。 | 关闭 B2 即停自动恢复，保留 B1 正常结算与原暂停证据。 |
| 本机无人值守验收 / 运维、后端 | A1/A2 后验 A，B1/B2 后按相应获批范围另验 B。复用本机 Windows/WSL 的正常启动入口和常驻角色，验证睡眠/重启后仅有一个派发者。升级与部署按动作表核各自批准。 | 按下述交易日剧本，保存脱敏起止快照、正式读口和账本对照。已授权任务的生产执行卡须明确覆盖首启、固定已审版本和运行边界，由编排者审定、运维按卡在验收日前启用。若验 B2，生产开关在 P1 批准单前保持关闭，批准后按执行卡启用。隔离测试成功后仍须独立验本机正常运行日。 | 关相应派发/恢复开关，核实无新增实发；保留数据、审计与旧硬闩。 |

建议开关分别沿用前案的 `daily_bars_gapfill_enabled`（A1）、`daily_bars_fullmarket_autobackfill_enabled`（B1）和 `daily_bars_fullmarket_cooldown_resume_enabled`（B2），均拟默认关闭。B2 依赖 B1，生产开关在 P1 批准单前保持关闭，获批后按执行卡启用。回退顺序为先以仍能识别自动项的版本拦住实发，确认在途结算，再回退代码，保留历史占额。

**交易日端到端剧本。** 在隔离真 PG 预置已启用的虚构授权、有效当日权益、连续日历，以及足以在窗口内完成的缺口。冻结本人正式读口分母和初始缺口，放入已齐、已证停牌和旧单已占等对照。通过正常 beat → worker → ingest 路径过例行与补缺窗口，使用假上游时仅替换最终 HTTP 边界，中途重启 ingest 并让另一实例竞争。核对每个新终值的归属、可见时点、唯一写入口、每次发送与占额一一对应；以 N1 同证终值复扫全部目标日，并对当日样本用 `src/backend/app/api/v1/quotes.py:quotes` 核收盘价与时间，B 用 `src/backend/app/aggregates/market_overview.py:build_market_overview` 核同证收盘覆盖；缺口为零、无未决、再 tick 实发增量为零，其他任务未饥饿。另用独立故障剧本验证闩、限流和缺证均正确停住，不能用停住代替补齐验收。

本机正式验收在事先批准的单个交易日被动记录相同的开盘前基线、盘后终值与收窗结果，核查当日无 agent 命令、临时 grant、人工 apply 或清闩事件。若机器未运行、出现硬停、超额或待核，分别列出剩余股票日、影响范围和可证原因，当日目标记未达成。验收输出只保留脱敏汇总。

### 风险与未决

- 钻石档目录资料见 `docs/mairui-fit-matrix.md` §2，`docs/mairui-verified.md` 开篇明确所列新实测栏为模板。目标许可的端点权利、可用日额、计费日、账外消费、权益来源及鲜度**未验证**。N0 供证失败时不能承诺自动实发。
- 长期授权版本的具体范围、已批费用边界、期限和撤销入口，待编排者在既有授权内核定并登记。首启所需卡面、固定已审版本和运行边界，以及适用的部署或升级批准待核。B2 生产开关在 P1 批准单前保持关闭，获批后按执行卡启用和续发；生产启用记录、旧手工单/SE1/rollq 的冻结范围及账是否可对清**未验证**。当前遗留单保留原到期、标记和审计。
- 单页实际耗时、每窗可补页数、自动扫描间隔/查询预算的新取值、多日分页天数、重启后的最小节拍、机器无登录时的在线时段及物理直连状态**未验证**。达到窗口或预算边界就记剩余量，不预测无限积压可在一日清空。
- 分钟可复用权益/预约/观测框架，但要另定会话分钟分母、停牌及当日/历史端点；快照和实时需另核可重建性，禁止用日线复造。BJ 默认拦截，按任务指定的 PR #182、`docs/contracts/daily-bars-source.md` §10 门闩归为**契约待合入**，本方案没有 BJ 验收。复权及任何其他数据集须单列授权、来源和独立写入口后才排入实施。
