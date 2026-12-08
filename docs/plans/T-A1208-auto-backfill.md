# T-A1208-AUTO-BACKFILL r2｜个人池收盘后自动补采

## 一、为什么做

为让个人池的日线每天可用，只给已合入的补采链接上生产输入，并给现有对账判定器补一个只读逐格出口。基线为 `origin/main@07c44512`，下列四张 PR 均待实现、待验收。文中 `app/` 相对 `src/backend/`，业务时刻均为北京时间。

## 二、四件事

### 对账

开市日 19:00 收盘复核槽起，窗内首次可运行的 ingest 心跳扫描近 N 个开市日。沿用 `app/marketdata/daily_bars_gaps.py:scan` → `app/marketdata/daily_bars_gaps.py:_scan_day` → `app/marketdata/daily_bars_gaps.py:_assess`。现有汇总给出计数和按码区间；拟在逐格判定处直接产出 `Observation(DailyGap(owner, day, code, licence), status, reason)`，保留本人和许可归属，不从区间反推或另写判缺规则。
按交易日历取开市日，范围为沪深当前持仓∪有效自选。排除目标日未上市、已退市和已证实停牌，日历或停牌证据不足记待核。正式可读要求同证、目标日及查询时点可见；盘中取得的行不能充收盘价，15:00 至 17:10 前的收盘候选记早到待核。空回包不算齐，已尝试的格仍受旧单保护。只有明确的 `missing/daily_bar_missing` 进入排队筛选。
扩展只读 `app/cli/daily_bars_gaps.py:main`，保留原汇总，按需输出个人池逐格 JSON（日期、代码、状态、原因，按本人范围读取，不输出证书标识）；心跳日志仅汇总缺格、早到、额度待核和入队数。两者用同一判定，无需报告表或新端点。

### 排队

`app/ingest/daily_bars_gapfill.py:GapfillInputs` 现仅由 `tests/backend/unit/test_daily_bars_gapfill.py:sources` 构造。生产工厂接四个提供者：scan 接上述出口，requested 用 `app/ingest/daily_bars_gapfill.py:OriginalRequests` 装入原单 recovery_codes、SE1 指定日与归属、账本与回执元数据路径，原范围不明则阻止重发；paused 读现有 Redis 暂停键；quota 从配置读一条本人许可、北京当日适用的 rate_only 证据。
`app/ingest/daily_bars_gapfill.py:QuotaEvidence` 须有非空 reference、daily_history_allowed 严格为 True、remaining 为空。缺项、畸形或日／证不符即无有效证据，`app/ingest/daily_bars_gapfill.py:budget` 返回 None，自动项零入队。维护方已装入的日线授权收据另由 `app/ingest/daily_bars.py:read_daily_bars_grant` 核验（root 所有、0444、在有效期、匹配本人及许可）；无有效收据也零入队。
`app/ingest/daily_bars_gapfill.py:enqueue_gaps` 经 classify 筛缺，再以 `app/marketdata/daily_bars.py:daily_universe` 限定个人池。沿用 DailyGap.scope_digest 与 outstanding 排除已有行、已尝试、待发／在途、SE1 和旧单占用；`app/ingest/daily_bars_gapfill.py:booked_today` 核同证当日自动项已订数。逐格经 `app/marketdata/daily_bars_outbox.py:enqueue` 在同一事务登记 pipeline_runs 和 outbox，单码单日、batch_kind="backfill"、带 auto_cap。复用现有队列与幂等约束，行情写入仍经 `app/marketdata/daily_bars.py:upsert_daily_bars`。

### 停机告警

入队沿用 STOP、HALT、held、数据库闩 `app/ingest/daily_bars_consumer.py:_halted` 和暂停检查 `app/ingest/daily_bars_consumer.py:_pause`；held 同时检查窗口、例行 HALT、列表 HALT 和暂停。消费选项及实发前沿用 `app/ingest/daily_bars_consumer.py:next_daily_work`、`app/ingest/daily_bars_consumer.py:process` 的 held、needed、budget 与停机复核。
告警沿用 `GET /admin/ingest/status` 的 `mairui.halted`（`app/licences/ingest_status.py:_halt_alerts`）和 `daily_bars.close_recon`（`app/marketdata/close_recon_alert.py:close_recon_alerts`）。STOP 文件能否经心跳显示为 mairui.halted 未验证，PR3 用例核实，缺失时只补此投影。无新告警键、通知或对外发送；HALT 只由授权运维按卡经 `app/cli/daily_bars_halt_clear.py:main` 人工清除，绝不自动清闩。

### 调度

`app/workers/jobs.py:slot_jobs` 已排例行和收盘复核。补采跟在 19:00 槽后，沿用例行日线与历史接续所在的常驻心跳：`app/workers/ingest.py:write_heartbeat` 内的 run_daily_bars 目前调用 daily_bars_seam(tick_bars, …) 未传 gapfill，自动项在生产被拦。PR3 新增默认关闭的 `daily_bars_gapfill_enabled`，开启后传入生产输入，`app/ingest/daily_bars_consumer.py:tick` 即可调用 enqueue_gaps。
消费者与 `app/ingest/egress.py:single_egress` 出口租约均在 ingest，沿用该处发送。扫描提供者按进程内最小间隔节流全窗扫描；待发项按单格复用同一判定器即时复核，不用过期结果放行。无需新增 beat 槽、cron、队列或状态机。

## 三、参数与出处

| 参数 | 取值与依据 |
| --- | --- |
| 共享与历史速率 | 同证所有请求含重试滚动 60 秒 ≤5000，仍受提供方共享总闸；历史首档 3000/分钟。TEAM-RULES §t1148、`config/ingest.yaml` 的 `shared_per_minute: 5000`、`history_per_minute: 3000`。 |
| 时窗 | 补采 [19:00,22:45)，见 `app/ingest/daily_bars_gapfill.py:GapfillInputs.held`、`app/ingest/daily_bars_plan.py:BACKFILL_LATEST_START`；例行保护 [17:00,17:45)，见 `app/ingest/daily_bars_schedule.py:delayed_until`。 |
| 批 cap | 取 intents.batch_budget("backfill")，有效配置上限 2000；budget 再取档位及许可覆盖的较小值。见 `app/marketdata/daily_bars_outbox.py:batch_budget`、`app/ingest/daily_bars.py:daily_bars_batch_budget`。 |
| 既有槽位 | 17:15 例行（DAILY_BARS_FETCH_TIME），17:40、19:00 收盘复核，见 `app/workers/jobs.py:slot_jobs`。 |
| 判齐与扫描窗 | 收盘候选下界 15:00、正式门槛 17:10，见 `app/marketdata/daily_bars_gaps.py:_scan_day`、`app/marketdata/daily_finality.py:final_at`；近 20 个开市日取 `app/cli/daily_bars_gaps.py:main` 默认。 |
| 扫描节流 | 最小间隔未验证，PR3 在 box 实测全窗耗时与对心跳的影响后定值。 |
| 额度证据 | 现场 rate_only 依据未验证；频率不能推算日余额，无证据时自动入队数为零。 |

## 四、PR 拆分

| 编号 | 内容 | 负责角色 | 依赖 | 估计净增行数（含测试） | 独立验收要点 | 回退方式 | 删除项 |
| --- | --- | --- | --- | ---: | --- | --- | --- |
| PR1 | N1 只读逐格出口及 CLI | 后端、测试 | 无 | +300 | 逐格与原汇总同口径，运行零写入 | 撤逐格出口及选项 | 无 |
| PR2 | requested／quota／paused 工厂及配置，接受注入的 scan | 后端、测试 | 无，可与 PR1 并行 | +300 | 不确定证据零入队，原单占用有效 | 撤工厂与配置 | 无 |
| PR3 | 心跳接线、默认关开关、扫描节流及 STOP 投影核实 | 后端、运维、测试 | PR1、PR2 | +250 | 从心跳到出箱，边界、幂等、节流及 STOP 显示可验证 | 关开关停自动项，可撤心跳接线 | 无 |
| PR4 | 停机告警验收及个人池人工流程退役 | 测试、运维 | PR3 | +250 | 发前停机零发送，正常格正式回读齐后退役 | 恢复原人工例程 | TB-20 人工三步例程 |

## 五、验收卡（拟实施）

每张 PR 携带本卡必要测试；以下为拟增或扩展的函数，新增测试登记 `tests/ci-groups.yaml`。数据库场景使用隔离真 PostgreSQL，DSN 只从环境变量 `AIA_TEST_DATABASE_URL` 读取，验收要求 skip=0。仅用虚构代码 999991–999995，模拟上游，不使用生产数据。

| 卡 | 测试文件与函数 | 断言 |
| --- | --- | --- |
| PR1 | `tests/backend/unit/test_daily_bars_gaps_cells.py` · `test_cells_match_cli_summary`、`test_empty_response_and_visibility` | 真 PG 核本人、许可、交易日、空池、未上市与核实停牌；早到、未来才可见的行和空回包均不销缺。逐格结果与摘要逐类核对，扫描前后库计数相同。 |
| PR2 | `tests/backend/unit/test_daily_bars_gapfill.py` · `test_provider_evidence_fails_closed`、`test_grant_and_original_reservations` | 真 PG 参数化缺额度、空白引用、错日错证、字符串布尔、畸形原单、无效或缺收据，均零入队；SE1／旧单重叠格零新增，有效配置只排未占用的缺格。 |
| PR3 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py` · `test_window_and_scan_interval`、`test_two_ticks_enqueue_once`、`test_stop_heartbeat_projection` | 北京 18:59:59／19:00:00／22:44:59／22:45:00 分别拦／放／放／拦，同一瞬间 Z 与 +08:00 一致。默认关零新增；开关启用后真 PG 双 tick 并发、观察乱序仍只登记一次，重复运行零新增；间隔内整段只扫一次，发前已齐则零发送。造 STOP 从心跳读回既有告警键。 |
| PR4 | `tests/backend/unit/test_daily_bars_gapfill.py` · `test_stop_between_enqueue_and_send`、`test_personal_gap_closes_without_manual_apply` | 真 PG 在入队后、发送前分别置 HALT／STOP／暂停，模拟出口计数为零、闩保持；从现有 GET 核停机与收盘复核各自适用的告警。正常格经心跳补齐，本人正式读口可见，重跑零新增、零重发，再退役人工例程。 |

## 六、新增、删除与净增复杂度

新增一个逐格只读出口、一个生产提供者工厂、原单与额度配置、一个默认关开关、进程内节流及上表测试。不新增表、队列、状态机、调度、端点或告警键；若实施评估确需加表，须先在本节写明理由。
删除项仅 TB-20 个人显式代码、新 tag、cap 5 的人工 dry-run → apply → 回读例程（依据 TB-09-19-20-21-cards.md）。这是人工流程，无对应脚本；只在个人池替代路径验收后退役，已尝试或占用的旧页仍受保护。
既有补采链约 430 行已合入，缺生产输入。r1 估计 16 张 PR、约 +6000 行；本版四张约 +1100 行，其中约 70% 为测试。

## 七、以后再说

- 历史窗口关闭后的正规路径和关窗申请另案处理，本次沿用原截止条件。
- TDX 补充涉及独立来源与读写口径，另案处理。
- 新可观测端点、A2 八键和管理页留待有额外读侧需求时设计。
- 真实日余额、计费单位及 N0 的额度精算留待取得可信证据。
- 日线授权收据自动签发与续签留待另案，当前由维护方装入。
- 全市场上市池 B1/B2 才能替代 TB-09 的 S2 窗格后台续跑循环（WSL PID 35590、multiday 2,380 页）；个人池无此覆盖，保留该循环。
- TB-19 分钟历史窗已闭，日线补采不能接手续发。
- tb09-pre.sh、tb09-clear.sh、tmp-e4/clear-halt.sh、_rs-monitor-00-1207.sh、仓外 cli-queue、仓内 probes/tb140_* 及 11-30 专用 recover 各有清闩、监控或历史任务调用方，待逐项验明替代后再批量清理。
- 若编排者坚持字面 beat 槽，另估约 +150 行用于唤醒 ingest，本版不计入。
- 日报保留期待留存需求明确后再定。
- 更严的 2 秒节拍及跨重启验证另案处理，仍遵守适用执行卡。

## 八、需用户本人批准的事项

无新增。启用 `daily_bars_gapfill_enabled` 生产开关会真调麦蕊，核定范围内沿用 t1119/t1120 既有编排者代批。

风险与未决（未验证清单）：现场 rate_only 证据及原单配置须核实；全窗扫描节流间隔待 PR3 在 box 实测；STOP 文件到 mairui.halted 的投影待 PR3 验证；真 PG、正式回读和 TB-20 退役待各卡验收。
