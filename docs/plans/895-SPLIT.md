为什么要做：服务主线「收盘后自动对账补采，每天日线可用」

# #895-SPLIT｜个人池收盘后自动补采拆分表

后端起草和交付 S1–S3，各单的实现、契约变更（如适用）与必要测试同版审查。本表以 `origin/main@cde4dc74` 及 #895 r3 原文 `c2a988d6` 为基线，A、T 分别指架构与测试复审。A-B1 的「已修」指 r3 设计，其余各项均待实施、待验收。下文业务时刻均为北京时间。

## 总览

| 方案单 | 一句话范围 | 依赖 | 开关或启用门槛 | 单独回退 |
| --- | --- | --- | --- | --- |
| S1 当日最小闭环 | 在现有日线收据、批准和预算边界内，仅为当日沪深个人池补明确缺格，从维护轮走到本人正式读口。 | 实现依赖现有链路与 §11.4 正式终值读侧，缺兼容读侧即停。 | `daily_bars_gapfill_enabled` 默认关，登记和发送都受控。生产首启另受下文裁定与适用契约约束。 | 先关开关，确认零登记、零发送并结清在途，保留账、原停批与审计。确认旧消费者拒发自动项后撤接线，核账后恢复获批人工入口。 |
| S2 共享认领与多日窗口 | 自动、人工、例行、历史订单共用相交页事务认领，再把目标日扩至近 N 个开市日。 | S1。 | 沿用 S1 总开关。多日只在共享认领可用、窗口配置与批准均有效时启用，回退档为 S1 的当日窗口。 | 先停自动扩窗和认领，结算在途并保留已有预约及冻结范围，再撤 S2 协议。恢复 S1 前重验启用前置。 |
| S3 批预算契约与人工交接 | 明确自动入口的批预算契约及机器校验的批准范围，保留 TB-20 未决人工路径，验 TB-09 正反交接。 | S1。与 S2 无实现依赖。 | 沿用 S1 总开关，自动派发另受受控授权及额度证明约束。TB-09 仅凭有效受保护订单和已批准交接生效。 | 关受影响的自动派发并撤销适用授权，保留账与撤销记录。TB-09 撤订单、核清在途，获批后方可接回原入口。 |

依赖顺序为 **S1 → S2，S1 → S3**。建议先审 S3 再开多日窗口，因为自动入口适用的预算契约和批准范围决定了哪些代码、日期与支出可发。若并发风险需要先处理，可先独立验收 S2，生产仍受两项前置约束。三单均可在隔离环境独立验收。回退 S1 时，S2／S3 的自动接线应在缺依赖时拒发，既有人工入口按其批准独立运行。

**共同验收条件。** 发布链和数据库场景用隔离的真实 PostgreSQL，从 `AIA_TEST_DATABASE_URL` 取连接设置，缺隔离连接设置即验收失败，JUnit 对照各卡 nodeid 且 `skip=0`。只用虚构用户与代码 999991–999995，复用 `test_daily_bars_gapfill.py::world` 的 `bj_offline_volume._SH` monkeypatch，并证明夹具确有可补的合格缺格。生产调用链保留到最终假 transport，真实 HTTP 接缝装失败哨兵。行情只经 `upsert_daily_bars`，不得覆盖已齐行或跨许可回落。BJ 默认拦截，PR #182 §10 的门闩契约待合入。HALT 永不自动清除，获批人工清闩按既有维护审计流程。

## S1｜仅补当日缺格

**范围**

- 仅在开市日处理近 1 个开市日且目标日为当天，取本人当前持仓与有效自选的沪深并集。真实 Settings → `write_heartbeat` → `run_daily_bars` → `daily_bars_seam` → `tick`。北京 [19:00, 22:45) 登记及发送，与 beat 对账任务成败解耦。仅维护轮按间隔做全窗规划，取连接、逐句查询、迭代及交付候选共用单调钟截止，保留既有更短的语句超时。失败也计节流，超时丢弃所有候选。只读快照在出口租约外完成，关闭后才按一格一个短事务取租约，争锁失败或达到登记时限即让出心跳。
- `scan` 与定点 `scan_cell` 共用正式终值与逐格判定，在相同连接、快照、查询时点和窗参下比较同格归属、状态、原因及范围外空结果。登记、选项、发前均重新定点复核，不复用规划缓存。原 `daily-bars-gaps` CLI 沿用原参数和汇总语义。只有明确的 `missing/daily_bar_missing` 可登记。未上市、已退市、已证停牌排除。上市日未知、日历缺段、停牌证据不足或冲突均待核。空或部分回包只按可见终值销缺。
- 原行按目标交易日的 `fetched_at` 和查询时点判可见，15:00 前是盘中，15:00 至 17:10 前是早到。§11.4 要求有效同证重收从证据实收时刻起可见，原到达时刻保持。异证、错目标日或查询时点以后才可见的证据不销缺，缺有效重收证据的早到行继续待核。基线未找到 §11.4 拟定的 `final_owned_daily_bars`。S1 依赖满足该节的共用正式终值读侧，缺兼容读侧即停自动派发。行访问必须用 `row._mapping[列名]`，禁止 `getattr(row, 列名)`。如涉及原 CLI 统计口径变更，须按既有契约流程列明并同步验收。出处为主线 `docs/contracts/daily-bars-source.md:1153–1161` 及 `src/backend/app/marketdata/daily_finality.py:12–17`。
- 复用 `read_daily_bars_grant` 核本人、许可、有效期及原收据绑定，沿用 `intents.batch_budget("backfill")`、`budget`、`booked_today` 及现有共享出口。缺授权、预算未设、暂停状态不可核、缺可信当日额度证据、错证或错日均不登记、不发。原单、例行、历史接续及 SE1 已占、已尝试或范围不明的格继续拦截。后端在卡内列明实际配置键、schema 与供证来源，从真实装配验缺项和坏值。频率不能推算当日余额。仅在 `daily_bars_source=mairui` 且开关开启时装配可发送的自动输入。
- 对自动项传 `wire_deadline = min(授权到期, 订单截止（适用时）, 当日 22:45)`，在最后 transport 边界以 `now >= wire_deadline` 拦截。订单截止适用但不可证，拒发。主线 `src/backend/app/ingest/daily_bars_consumer.py:723–727` 只在中途 `reserve` 守卫时钟，`src/backend/app/ingest/daily_bars_consumer.py:1100–1101` 现仅对 `_continuation_tag(item) is not None` 传截止。最终检查见主线 `src/backend/app/ingest/egress.py:853–879`。窗后遗留自动页终止，旧页不等次日窗口。
- 自动批沿用本人、许可及 outbox 北京创建日的身份。HTTP 或业务 503（含已付缺数）先停批再分类，即使 HTTP 503 同时带其他业务码也先停。HTTP 101/103/429 及回包业务 101/103 同样立即终止原自动批，并保留各自既有的硬闩或计时暂停语义。触发页不重发，保留实发、缺口及占额。以既有 outbox／`pipeline_runs.stats` 持久保存批身份和终止原因，结算在出口租约释放前落账，独立于行情回滚。部分落闩失败时留硬闩或未决实发占项并拒发。后端列明字段、读写方及旧数据缺字段的拒发条件，登记、选项、最后发送三处复核，混版无法识别安全状态时拒发。
- 人工清闩与原批终止独立。即使触发行转成 `failed/daily_bars_halt_cleared`，旧 `pending`、旧 `running` 未尝试页及同日同批新候选都零发送、零新增登记，暂停到期也不恢复原批。只移除文件闩不能解除库闩。次日新候选用独立批身份，仍须获批并过窗、预算及现有各域闩。旧批页跨日保持零发。STOP 经 ingest 心跳映射既有共享 `all` 投影，继续使用 `mairui.halted` 与 `daily_bars.close_recon`，保留例行和历史续批的既有优先级与调度。

**不做什么。** 不做多日窗口、跨生产者共享认领、新授权机制、预算契约变更、TB-09 交接或 TB-20 退役。不新增表、队列、调度、端点或告警键，不增加逐格 CLI。**删除／替换项。** 无删除，复用原读写与调度入口。

**验收。** 见覆盖表和负例表。正路径从维护心跳经登记、假 transport 与唯一写入口，由正式行情入口 `security_bars` 回读本人当日终值、许可归属、价格和可见时点，后续心跳零新增、零重发。正式读口入口见主线 `src/backend/app/api/v1/securities.py:56–66`。

**回退。** 先关开关并从实际消费者验零登记和零发送，包括关停前已建的未过期自动项。已发在途据实结算，保留已用／未决占额、原批停发、冻结与审计。再用待回退版本的消费者验证自动项拒发，撤接线后核清账和旧范围，经批准恢复人工。混版或缺输入时自动项默认拒发。

**启用前置（编排者裁定项）。** S1 可按默认关闭交付，隔离测试可开。生产启用前人工核对无同格人工、例行或历史订单在途，查清旧原单及 SE1 范围和占项。共享事务认领待 S2，核对后仍有跨入口并发竞态。现场 `rate_only` 证据**未验证**，必须查明当日、本人许可、端点和权益来源。缺证保持关闭。通用收据与现有批 cap 未机械化约束执行卡范围（A-B3），人工核对不可替代授权。首启须有覆盖已审版本、代码、目标日期、端点、起止、每日及全期额度的明确生产执行卡，并满足已合入的授权、N0 和预约要求及 §9.3。按既有规则完成授权链和契约变更后方可开。若编排者拟先做受限过渡，须先取得适用批准并落地相应契约，人工核对本身不足以放行。依据主线 `docs/plans/auto-backfill.md:37–40`、`docs/plans/auto-backfill.md:105–107` 与 `docs/contracts/daily-bars-source.md:653–665`。

## S2｜共享认领与多日窗口

- **范围。** 自动、手工 CLI 对应 worker、例行 worker、历史接续及相关旧单入口对同一业务格共用事务认领，复用原冻结范围、预约和出箱。旧许可、旧回执或范围缺失时禁止自动认领。从真实维护与 worker 入口同步竞争，覆盖双进程、争最后额度和历史订单同时登记，按格唯一归属、合计最多一次实发。
- **窗口与批语义。** 近 N 个开市日含当前开市日，仅取获批日期交集。N=20 沿用主线 `src/backend/app/cli/daily_bars_gaps.py:91–94` 的汇总默认，实施时另验自动配置的加载、缺项与日历缺段，均不扩大范围。目标交易日可不同，同一北京创建日仍归同一自动批，触发后所有目标日的同批剩余页都停。过 22:45 或换创建日时旧页不续发，次日只重扫后按独立获批身份登记未占的缺格。旧预约、已发和未决仍关联原账。
- **不做什么。** 不扩全市场，不更改 §9.3，不扩大原批准，不接 TB-09 或退役 TB-20，不引入全市场计时续发。**删除／替换项。** 无删除，以共享事务认领约束既有生产者。
- **验收与回退。** 见 A-B5、A-B7（S2）及负例③、⑦、⑨。先关自动扩窗／认领，拦 S2 旧页、结算在途并保留预约与冻结账，再撤协议及接线。回到 S1 前重核授权、同格在途和旧页。认领依赖或账据不完整时自动派发保持关闭，工人不得重新认领原已预约页。
- **启用前置。** S1 各入口已验，所有相交生产者的认领协议、原范围与旧账已联测，获批目标日覆盖所启用的窗口。生产仍适用 S1 的授权边界及主线的 A1 条件。

## S3｜批预算契约、批准范围与人工交接

- **范围。** 修订 `docs/contracts/daily-bars-source.md` §9.3 中「仅用于人工 CLI `--apply`」的适用入口，明确获批自动入口的条件、批型与上限，保留服务端选型和上界，环境、收据及外部参数不能提额。逐入口核对自动维护登记／领取／实发、人工 `daily-bars-backfill` dry-run 与 owned／market `--apply`、`daily-bars-recover`、上市池及现有历史接续、例行和新股／新加自选补历史。保留原语义或在本单契约列明批准的变更。以受控授权版本、N0 当日可信证明和原子预约链落实执行卡的代码、目标日期、端点、起止、每日与全期额度。登记、选项、实发共用范围及版本，核撤权、换证、错属、过期、缺证及越范围，均零发送。共享占额只扣一次，未决不退款。沿用主线 `docs/plans/auto-backfill.md:37–40`、`docs/plans/auto-backfill.md:100–107` 的依赖与保留账语义，具体物理迁移沿用既有方案归属。
- **TB-20。** 保留原卡五个 `reserved=1/settled=0` 网络未决页的获批人工路径，用新 tag 和独立 cap 5，保留旧账、批准和正式回读。自动路径继续排除这五个及同类未决页，只允许退役已证可由自动补齐且无原尝试、无占用的个人池人工三步例程。依据原 TB-20 卡及 A-B9，现场状态未验证。
- **TB-09。** 旧 S2 指原 TB-09 后台派发器。先冻结旧入口并保留旧页 ID、在途和账，唯一派发者交接前以闩阻止新登记和发送。获批人工清闩后，仅以同收据的虚构固定范围订单经维护轮 `advance` 推进。用本人、收据、起止日、代码独立算订单 key，验证 `HIST-<key前20位大写>-<6位十六进制批序>` 且批序递增，改 cap 不换 key。至少两轮有进展、重启不重发，旧页与卡外页零发送，达到 cap 或截止即停。主线锚点为 `src/backend/app/ingest/daily_history_continuation.py:82–104`、`src/backend/app/ingest/daily_history_continuation.py:165–176` 与 `src/backend/app/ingest/daily_history_continuation.py:279`。
- **不做什么。** 不变更现有批硬上限，不扩获批范围，不接 TB-19，不启自动清闩或全市场计时续跑。**删除／替换项。** 仅在独立验收后退役上述限定范围内的 TB-20 人工 dry-run → apply → 正式回读三步。五个未决类页的人工入口继续保留。TB-09 交接验收前保留旧循环。
- **验收与回退。** 见 A-B3、A-B7（S3）、A-B9、T-B5。关闭受影响的自动入口、撤销受控授权、等在途结算并保留预约、授权和撤销记录。已有授权／撤销／占项时只退行为，保留记录及承载表账。TB-09 反向交接先撤新订单，验零新发送、已发结算和原冻结页保持，核清账与唯一派发者，按批准范围接回原入口。TB-20 如回退退役，仅在对清已发及未决后恢复该适用范围的人工例程。
- **启用前置。** §9.3 变更已获批准且逐入口验收完成，授权版本和 N0／预约链可用，批准范围及现场证据对得上。TB-09 须有可核对的原卡余额、截止、旧账、冻结和反向交接条件。任一未证即不切换。TB-20 退役须验证限定边界并保留未决人工路径。

## 阻断覆盖表

路径标记按 `origin/main@cde4dc74` 核对。「已存在」指文件，表中测试均为拟新增或拟扩展。同一方案单的断言与实现一并交付。

| 阻断 | 单 | 验收测试名 | 可执行断言 | 测试文件 |
| --- | --- | --- | --- | --- |
| A-B1 已修，保持 | S1 | `test_two_ticks_enqueue_once` | 两维护 tick 竞争同格或最后额度，outbox 和 run 仅各增一条。规划后若已齐或被预占，零新增。 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py`（新建） |
| A-B1 已修，保持 | S1 | `test_planning_timeout_without_egress_lock`、`test_send_rechecks_cell` | 规划期间另一连接可获出口租约，超时丢弃部分候选，单格登记提交即释放租约。禁用全窗后选项和发前仍可定点查，期间补齐或预占则零发送。 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py`（新建，规划）及 `tests/backend/unit/test_daily_bars_gapfill.py`（已存在，发前） |
| A-B1 已修，保持 | S1 | `test_cells_match_summary`、`test_window_and_scan_interval` | 全窗、单格及原 CLI 汇总符合相同快照的固定期望。交替驱动维护／非维护轮，只有到期维护轮规划，节流期至多一扫，非维护轮仍能消费。 | `tests/backend/unit/test_daily_bars_gaps_cells.py`（新建，读侧）及 `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py`（新建，心跳） |
| A-B2 | S1 | `test_503_stops_auto_batch_survives_clear` | 对 HTTP 503 与业务 503 各回放缺数／频率／未知，另验 HTTP 503 与其他业务码共存，触发页一发、留占额且无重试，重启及仅去文件闩时余页零发送。 | `tests/backend/unit/test_daily_bars_gapfill.py`（已存在） |
| A-B2 | S1 | `test_cleared_batch_old_running_and_same_day_candidate_zero_send`、`test_auto_batch_latch_failure_keeps_charge` | 真实维护清闩入口核批准、冻结计数、触发行转态和审计。旧 pending、running 未尝试及同日新候选零发且同日零新增，部分落闩失败也保留占项并停止后续发送。 | `tests/backend/unit/test_daily_bars_halt_clear_pg.py`（已存在，清闩）及 `tests/backend/unit/test_daily_bars_gapfill.py`（已存在，落闩失败） |
| A-B3 | S3 | `test_budget_scope_zero_send_outside_card` | 分别变更代码、目标日、端点、开始／到期、每日／全期额度、授权版本及许可，逐一断言登记、领取、最终实发都拒绝越界，缺证与撤权零发送。合规页在唯一预约内能发送。 | `tests/backend/unit/test_daily_bars_gapfill.py`（已存在） |
| A-B3 | S3 | `test_auto_batch_budget_entry_cli_compat` | 参数化走 S3 所列真实入口，验各自选对批型、dry-run 零发、获批 apply 与受控自动入口取回填 cap、老入口行为符合修订契约，unset／越界／提额均零发送。 | `tests/backend/unit/test_daily_bars_outbox_c2.py`（已存在） |
| A-B4 | S1 | `test_101_103_429_stop_auto_batch` | 分别回放 HTTP 101/103/429 和业务 101/103，触发页仅发一次、分类入账，暂停届满或人工清闩后旧页及同批新候选依旧零发。 | `tests/backend/unit/test_daily_bars_gapfill.py`（已存在） |
| A-B5 | S2 | `test_concurrent_registration_one_owner`、`test_two_producers_same_cell_send_once` | 真实维护轮与手工、例行、历史订单 worker／登记入口逐对并发争相交格，数据库仅一方获认领，最终 transport 合计最多一次，旧单账不被抢占。 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py`（S1 新建，S2 扩展） |
| A-B6 | S1 | `test_auto_item_wire_deadline_2245`、`test_queued_wait_crosses_2245_zero_transport` | 自动项及适用订单传三个截止中的最早值，分别验证截止前可发、达到截止零发，排队等槽或最终门闩检查后推进时钟越界也零 transport。 | `tests/backend/unit/test_daily_bars_gapfill.py`（已存在） |
| A-B7 | S1 | `test_switch_off_zero_send_preexisting_auto_items`、`test_rollback_settles_inflight_keeps_ledger`、`test_old_consumer_refuses_auto_items` | 关闭后已有自动项和新候选均零登记、零发送，已实发据实结算且未决／停批／审计保留。旧版拒发自动项，撤接线并核账后获批人工可走原入口。 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py`（新建） |
| A-B7 | S2 | `test_claim_rollback_keeps_reserved_ledger` | 禁用自动认领及多日窗口后撤协议，已预约与已发账和原冻结范围保持可对账，S1 与旧生产者都不重领它们。 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py`（S1 新建，S2 扩展） |
| A-B7 | S3 | `test_tb09_reverse_handoff`、`test_budget_grant_revocation_keeps_reservations` | 撤订单及适用批准后新发为零，结算在途并保留已发、旧冻结、已预约及撤销记录。只有获批且核账后才能重接旧派发。 | `tests/backend/unit/test_daily_market_close_pg.py`（已存在，交接）及 `tests/backend/unit/test_daily_bars_gapfill.py`（已存在，撤权） |
| A-B8 | S1 | `test_same_licence_rereceipt_visibility`、`test_listing_date_unknown_pending_review`、`test_row_access_uses_mapping` | 同证原行在有效重收前仍非终值，达到重收时点后报告、逐格与正式读口一致，原时点保持。异证／超 as-of 不销缺，未知上市日或日历缺段待核零入队，Row 禁用列属性访问后读侧仍通过。 | `tests/backend/unit/test_daily_bars_gaps_cells.py`（新建） |
| A-B9 | S3 | `test_tb20_unsettled_pages_manual_path_kept` | 五个虚构 `reserved=1/settled=0` 页均不自动发送，既有人工入口凭批准、新 tag 和独立 cap 5 可处理并正式回读，原占账仍在。 | `tests/backend/unit/test_daily_bars_gapfill.py`（已存在） |
| T-B2 | S1 | `test_cells_readonly_transaction` | 真 PG 对全窗及单格断言 `transaction_read_only=on` 和 `repeatable read`，各在保存点明确探测虚构写入并断言 `ReadOnlySqlTransaction`。 | `tests/backend/unit/test_daily_bars_gaps_cells.py`（新建），沿用 `src/backend/tests/test_g_data_autogapfill_n1.py::test_complete_readonly`（已存在） |
| T-B4 | S1 | `test_switch_off_zero_send_preexisting_auto_items` | 从真实默认 Settings 心跳驱动预置未过期且其余条件满足的 auto_gapfill 待发项，关闭时 transport 为零，同夹具开启则实际到达假 transport。 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py`（新建） |
| T-B5 | S3 | `test_frozen_s2_order_derives_key_prefix_and_batch_seq` | 冻结旧入口后，获批人工清闩使虚构订单经至少两轮维护心跳生成预期 `HIST-<key前20位大写>-<6位十六进制批序>` 且批序递增，旧页 ID 与卡外页零发送，重启不重发、cap 或截止即停。 | `tests/backend/unit/test_daily_market_close_pg.py`（已存在） |

## 非阻断建议与负例缺口分配表

| 来源 | 单 | 拟验收动作 |
| --- | --- | --- |
| T-B1 | S1 | `test_cells_match_summary` 复用 `world` 的 `_SH` monkeypatch，先断言代码可识别且确有合格缺格，后跑负例。 |
| T-B3 | S1 | `test_planning_timeout_without_egress_lock` 夹住取连接，再分别模拟部分候选后 SQL 取消或晚返回。断言同一预算贯穿入口至交付，候选丢弃且 outbox／run 零新增。 |
| 负例① | S1 | `test_window_and_scan_interval` 验北京 18:59:59／19:00:00／22:44:59／22:45:00 的拦／放／放／拦及 Z 与 +08:00 等价。休市日 19:00 即使有缺格和已备自动项也零登记零发送。 |
| 负例② | S1 | `test_partial_response_keeps_missing_cell` 用两格回放正常及空／缺目标日或缺 OHLC 应答，正式回读仅第一格齐，第二格留缺口和实发账。 |
| 负例③ | S2 | `test_window_first_last_open_day` 走实际窗口加载，以跨周末的 N+1 个开市日断言近 N 首尾均纳入，前一开市日和休市日排除。另验缺日历与缺配置不扩窗。 |
| 负例④ | S1 | `test_upsert_conflict_keeps_complete_row` 在最后复核后注入已齐行、让假响应给异值，断言 upsert 冲突后原 OHLC、来源、许可与时间全保留。 |
| 负例⑤ | S1 | `test_empty_response_and_visibility` 参数化 Z／+08:00 的 14:59:59、15:00:00、17:09:59、17:10:00，分别验盘中、早到、早到、正式可见。19:00 回看盘中行仍不可正式回读。 |
| 负例⑥ | S1 | `test_booked_today_counts_paid_failure_per_licence_day` 验 wire 后断流不重放且计入原北京日、本许可 cap，次日与其他许可的计数独立。 |
| 负例⑦ | S2 | `test_two_producers_same_cell_send_once` 在同一隔离 PG 使用两个独立进程争同格及最后额度，验合计登记与真正到假 transport 各至多一次。 |
| 负例⑧ | S1、S2、S3 | 各卡对表内 nodeid 查 JUnit 执行记录、通过数与 `skip=0`，并在真实 HTTP 边界装失败哨兵，确认仅访问隔离 PG 和假 transport。 |
| 负例⑨ | S1、S2 | S1 的 `test_503_stops_auto_batch_survives_clear` 验旧批跨日仍零发、次日新获批批仅过其独立门槛和现存闩。S2 的 `test_multiday_batch_stays_stopped_across_creation_day` 验不同目标日同批全部终止。 |
| A 建议／维护、CLI、日志与参数 | S1 | 保持维护轮、原汇总 CLI、19:00 开窗及 beat 解耦。`test_planning_timeout_without_egress_lock` 补失败节流、保留更短 SQL 超时、争锁后再复核。实际规划脱敏记录原因、耗时、候选及入队数，区分缺收据、超时及未取租约。规划 5 秒有原方案先例，定值和性能待无外呼实测。 |
| A 建议／供证装配与窗口 | S1、S2、S3 | S1 `test_provider_evidence_fails_closed`、`test_grant_and_original_reservations` 经真实配置装配，验证空白或非字符串 `reference`、非布尔许可、`rate_only` 含余额、权限／暂停读失败、错误日证、原单／SE1 缺失或坏值均拒发。S2 `test_window_first_last_open_day` 验窗口加载。S3 `test_budget_scope_zero_send_outside_card` 验每日批准上限的加载和缺项拒发。 |
| A 建议／开关、STOP、批字段与正式回读 | S1 | `test_stop_heartbeat_projection`、`test_stop_between_enqueue_and_send`、`test_personal_gap_closes_without_manual_apply` 从真实入口逐一触发 STOP／HALT／PAUSE。授权管理 GET 核共享／分域、既有键排序和权限，告警移除仍保留库闩。普通 HTTP 200 假响应作正对照，正式读口核目标日、许可、价格与 as-of。按批键独立验证其他批、手工项和例行项服从原作用域，同批字段和落闩失败见 A-B2。 |
| A 建议／TB-09、TB-20 与仓外依赖 | S3 | 正、反向交接分别用 T-B5、A-B7 验证，旧循环保持至获批交接。用 A-B9 验 TB-20 退役边界。仓外清闩、监控及历史脚本逐项查调用方，活跃状态未验证，不列入退役。 |
| A 建议／估算及现场数字 | S1、S2、S3 | 只沿用 r3 分项区间，按下表归属，不计独立整体估计的无拆项余量。历史页数、PID 和额度不作为当前事实，性能和现场状态保留未验证。 |

## 返修约束

- 启动返修先读团队 `MISTAKES.md` 同类条目，回执注明对照条目。只改被点名处及全文同口径处，全文 grep 后在回执列关键词、命中行和对应改动（#1／#2）。不新增需求或扩大范围，新范围另申请。
- 拟修法先 grep 既有 rules／docs 并在回执引用（#4），重点核授权、窗口、停批、回退和保留账。数字和前提逐项注明出处，无出处写「未验证」（#3）。
- 返修单第二次退回前先读实现人的修法，按其实际改动和全文同口径处复核，再形成退回结论。

## 取舍与未验证清单

S1 同版交付只读逐格、生产装配、停发和正式回读，便于验证默认关闭、开关正对照与旧版回退。S2 集中处理跨入口竞争和多日批语义。S3 集中处理获批范围与历史人工交接。S1 「可发布」与「获准启用」分开，裁定项见 S1 启用前置。已合入的立即停批、禁自动清闩和账务回退见主线 `docs/plans/auto-backfill.md:58–63`、`docs/plans/auto-backfill.md:100–107`。

| 原估算来源 | 新归属 | 估算，沿用原方案，未验证 |
| --- | --- | --- |
| PR1 只读逐格 | S1 承接当日读侧，S2 承接多日窗边界 | 125–170 行，共用原区间，未作子项拆价 |
| PR2 工厂、原单及额度证据 | S1 承接现有输入装配，S2 承接认领所需原范围，S3 承接批准范围和预算入口 | 185–240 行，共用原区间，未作子项拆价 |
| PR3 接线、派发与回退 | S1 承接接线、停发和最小回退，S2 承接多日批及认领回退，S3 承接契约／授权回退与 TB-20 | 300–410 行，共用原区间，未作子项拆价 |
| TB-09 交接 | S3 | 85–135 行 |

出处为 `c2a988d6` 原方案 `docs/plans/T-A1208-auto-backfill.md:56–58`、`docs/plans/T-A1208-auto-backfill.md:75`。四个原区间分别只计一次，算术合计 695–955 行。新增阻断修法的实际净增与逐单行数均未验证，实施后按同单实现和必要测试重估。

- **现场权益与授权未验证。** `rate_only`、计费日及单位、真实日余额、共享账与账外占用、现有收据及原单／SE1 证据的实际来源、S1 首启卡和适用过渡契约。速度或批上限不能推出权益。
- **性能与读侧未验证。** 19:00 和 22:45 有主线时窗依据（`src/backend/app/ingest/daily_bars_gapfill.py:200–210`、`src/backend/app/ingest/daily_bars_plan.py:22–29`），22:45 的耗时推导及实际余量、扫描间隔、取连接和登记时限、单页耗时、重启节拍、正式终值读侧可用性及真 PG 发布链仍待验。原方案拟用的 5 秒取自 `src/backend/app/ingest/daily_history_continuation.py:33–49`。规划的逐句执行与毫秒量化效果未验证。
- **人工交接未验证。** TB-09 实际剩余额度、截止、旧账与旧派发器当前状态，TB-20 未决页现状和可退役范围，均待现场核对。隔离测试只验证虚构交接。

自检：阻断 12 条（A-B1–B9 + T-B2/B4/B5）全部有归属、有测试名。
