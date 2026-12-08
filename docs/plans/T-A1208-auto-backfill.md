# T-A1208-AUTO-BACKFILL r3｜个人池收盘后自动补采

## 一、为什么做

为让个人池的日线每天可用，给已合入的补采链接上生产输入，并给现有对账判定器补一个只读逐格出口。基线为 `origin/main@07c44512`，下列三张个人池 PR 均待实现、待验收。文中 `app/` 相对 `src/backend/`，业务时刻均为北京时间。

## 二、对账、排队、停机与调度

### 对账

开市日自北京 19:00 起，窗内首次可运行的 ingest 维护轮扫描近 N 个开市日。PR1 从 `app/marketdata/daily_bars_gaps.py` 的 `scan` → `_scan_day` → `_assess` 抽出个人池日线判定，直接产出 `Observation(DailyGap(owner, day, code, licence), status, reason)`。不从汇总区间反推或另写判缺规则。自动读取跳过分钟、历史名单和全市场汇总。
按交易日历取开市日，范围为沪深当前持仓∪有效自选。排除目标日未上市、已退市和已证实停牌，日历或停牌证据不足记待核。正式可读要求同证、目标日及查询时点可见；盘中取得的行不能充收盘价，15:00 至 17:10 前的收盘候选记早到待核。空回包不算齐，已尝试的格仍受旧单保护。只有明确的 `missing/daily_bar_missing` 进入排队筛选。
同一快照、查询时点和扫描窗下，单格与全窗中该格的归属、状态、原因及范围外无结果均一致。CLI 沿用原汇总。心跳日志仅汇总缺格、早到、额度待核和入队数。

### 排队

`app/ingest/daily_bars_gapfill.py:GapfillInputs` 现仅由 `tests/backend/unit/test_daily_bars_gapfill.py:sources` 构造。保留 `scan` 供维护规划全窗扫描，新增 `scan_cell` 供单格即时读。`needed` 中的 `classify(..., only=cell)` 改走单格入口，按本人、日、码和许可当场查库，不跑全窗、不在内存筛全窗结果、不复用规划缓存。生产工厂注入这两个读取入口，`requested` 用 `OriginalRequests` 装入原单 recovery_codes、SE1 指定日与归属、账本与回执元数据路径，原范围不明则阻止重发。`paused` 读现有 Redis 暂停键，`quota` 从配置读一条本人许可、北京当日适用的 rate_only 证据。
`app/ingest/daily_bars_gapfill.py:QuotaEvidence` 的 reference 须为去空白后非空的字符串，daily_history_allowed 严格为 True，remaining 为空。工厂将缺项或畸形输入解析为无证据；无证据或日／证不符时，`app/ingest/daily_bars_gapfill.py:budget` 返回 None，自动项零入队。维护方装入的日线收据经 `app/ingest/daily_bars.py:read_daily_bars_grant` 核权限（root 所有、0444）、有效期与本人，登记时再匹配许可；无有效收据也零入队。
`app/ingest/daily_bars_gapfill.py:enqueue_gaps` 分两段。先在内外层均未持有 `single_egress` 租约时，以独立只读一致性快照完成全窗扫描、`classify` 和候选物化，关闭事务后才尝试登记。沿用 `app/ingest/daily_history_continuation.py:_bounded_plan` 的 5 秒单调钟预算；原函数只在入口设一次 SQL 超时，在途语句可能再占一个超时。PR3 从规划入口起计时，取连接受同一截止约束，逐条执行 SQL 前按剩余预算收紧事务内 `statement_timeout`（保留已有更短值），余量不足 1 ms 即停止，遍历及交付候选前也检查截止。超时或 SQLSTATE 57014 即回滚并丢弃全部候选，本轮自动项零入队。

每次非阻塞获取出口租约只处理一格，短事务提交或回滚即释放。登记阶段另设整轮时限，单格查询与锁等待受剩余时限约束；争锁失败或到期即让出心跳，余格留待后轮复核。锁内以当前时钟重新运行 `classify(only=cell)`，核 `daily_universe`、开市日与窗口、停机／停批、授权及额度。`outstanding(current=None)` 排除已齐、已尝试、已入队／在途和 SE1／旧单占用；证据不明跳过。仅在仍缺且 `booked_today < cap` 时经 `app/marketdata/daily_bars_outbox.py:enqueue` 在同一事务登记 pipeline_runs 和 outbox，单码单日、batch_kind="backfill"、带 auto_cap。发前以当前项 ID 排除自身，再核占用。沿用出箱幂等约束和 `app/marketdata/daily_bars.py:upsert_daily_bars` 唯一行情写入口。

### 停机告警

入队沿用 STOP、HALT、held、数据库闩 `app/ingest/daily_bars_consumer.py:_halted` 和暂停检查 `app/ingest/daily_bars_consumer.py:_pause`；held 同时检查窗口、例行 HALT、列表 HALT 和暂停。消费选项及实发前沿用 `app/ingest/daily_bars_consumer.py:next_daily_work`、`app/ingest/daily_bars_consumer.py:process` 的 held、needed、budget 与停机复核。
自动批按本人、许可、outbox 创建日（北京自然日）归集所有 `auto_gapfill=true` 项，可含多个目标交易日。任一 HTTP 或业务 503 均先停整批，再记缺数、频率或未知分类。现有 `daily_lists.response_signal` 未保全 HTTP 200 内的业务 503；PR3 须在自动项响应边界识别明确的业务码并传入结算。触发页保留实发、缺口及占额，不重试、不续接。依据 `docs/plans/auto-backfill.md`「停止、退避与有限续跑」及 `docs/contracts/daily-bars-source.md` §9.3。

在派发租约释放前持久化历史 HALT，独立于行情回滚，在同一结算事务把触发行置为 `halted`，并在其 `pipeline_runs.stats` 记 503 批键与原因。落闩失败保留硬闩或未决实发占用，禁止继续派发。登记、`next_daily_work` 选项及 `process` 锁内实发前均按批键联查触发行与 run；同批未发项保持原样，重启仍零发送。批标记只匹配同批自动项；既有历史 HALT、库闩及暂停仍按原作用域拦截其他工作。次日另批，旧页不跨日续发，换日不解闩。

告警沿用 `GET /admin/ingest/status` 的 `mairui.halted`（`app/licences/ingest_status.py:_halt_alerts`）和 `daily_bars.close_recon`（`app/marketdata/close_recon_alert.py:close_recon_alerts`）。`app/workers/ingest.py:_mairui_halt_scope` 漏了列表 STOP，PR3 将 ingest 可见的 `daily_lists.STOP` 并入既有 `all` 投影。授权运维按批准记录与 runbook 处置文件闩，再经 `app/cli/daily_bars_halt_clear.py:main` 审计清库闩并按预期数量冻结旧补采。批标记保留审计，仅在触发行经此入口成为 `failed/daily_bars_halt_cleared` 后失效；清闩本身不解冻、不重发。

### 调度

`app/workers/jobs.py:slot_jobs` 已排例行和收盘复核。补采自北京 19:00 起走 ingest 常驻心跳；beat 的对账 job 不唤醒 ingest，其成败不影响开窗。当前 `app/workers/ingest.py:write_heartbeat` 内的 `run_daily_bars` 未向消费者传入 `gapfill` 或维护轮标志。

PR3 仅在默认关闭的 `daily_bars_gapfill_enabled` 已启用、`daily_bars_source=mairui` 且 `intents.batch_budget("backfill").kind` 非 `unset` 时传入生产输入。入口在 `enqueue_gaps` 前判开关，`allow_history` 只筛消费项，不阻止 `enqueue_gaps`。缺有效 `read_daily_bars_grant` 收据即零入队，自动项遇 503 按「停机告警」停整批。

`run_daily_bars` 将 `write_heartbeat(maintenance=due)` 的原值经 `daily_bars_seam` 传给消费者 `tick`。仅维护轮且进程内扫描间隔已到才调用 `enqueue_gaps`；先核窗、开市日和停机条件，再按实际扫描开始时间节流，失败也计一次。非维护轮保留消费输入，只做选项和发前单格复核。

## 三、参数与出处

| 参数 | 取值与依据 |
| --- | --- |
| 共享与历史速率 | 同证所有请求含重试滚动 60 秒 ≤5000，仍受提供方共享总闸；历史首档 3000/分钟。TEAM-RULES §t1148、`config/ingest.yaml` 的 `shared_per_minute: 5000`、`history_per_minute: 3000`。 |
| 时窗 | 补采 [19:00,22:45)，22:45 为既有最晚启动时刻，耗时推算未验证（契约 §9.3）。见 `app/ingest/daily_bars_gapfill.py:GapfillInputs.held`、`app/ingest/daily_bars_plan.py:BACKFILL_LATEST_START`；例行保护 [17:00,17:45)，见 `app/ingest/daily_bars_schedule.py:delayed_until`。 |
| 批 cap | 取 intents.batch_budget("backfill")，有效配置上限 2000；budget 再取档位及许可覆盖的较小值。见 `app/marketdata/daily_bars_outbox.py:batch_budget`、`app/ingest/daily_bars.py:daily_bars_batch_budget`。 |
| 既有槽位 | 17:15 例行（DAILY_BARS_FETCH_TIME），17:40、19:00 收盘复核，见 `app/workers/jobs.py:slot_jobs`。 |
| 判齐与扫描窗 | 收盘候选下界 15:00、正式门槛 17:10，见 `app/marketdata/daily_bars_gaps.py:_scan_day`、`app/marketdata/daily_finality.py:final_at`；近 20 个开市日取 `app/cli/daily_bars_gaps.py:main` 默认。 |
| 规划时限与扫描节流 | 5 秒为拟用规划预算，取自 `daily_history_continuation._bounded_plan`；全窗扫描最小间隔、登记阶段时限及两者对心跳的影响未验证，PR3 在 box 无外呼实测后定值。 |
| 额度证据 | 现场 rate_only 依据未验证；频率不能推算日余额，无证据时自动入队数为零。 |

## 四、PR 拆分

| 编号 | 内容 | 负责角色 | 依赖 | 估计净增行数（含测试） | 独立验收要点 | 回退方式 | 删除项 |
| --- | --- | --- | --- | ---: | --- | --- | --- |
| PR1 | 进程内只读逐格出口，支持全窗与单格 | 后端、测试 | 无 | 125～170 | 逐格与原汇总同口径，运行零写入 | 撤逐格出口 | 无 |
| PR2 | requested／quota／paused 工厂及配置，接受注入的读取入口 | 后端、测试 | 无，可与 PR1 并行 | 185～240 | 不确定证据零入队，原单占用有效 | 撤工厂与配置 | 无 |
| PR3 | 心跳接线、默认关开关、维护轮有界全窗规划、单格即时复核、503 停批、STOP 投影、停机及正式回读验收、TB-20 退役说明 | 后端、运维、测试 | PR1、PR2 | 300～410 | 从心跳到出箱验窗口、幂等与规划时限，验停发、告警及正式回读 | 关开关停自动项，可撤心跳接线并恢复原人工例程 | TB-20 人工三步例程 |

## 五、验收卡（拟实施）

个人池各 PR 携带本卡必要测试，新增测试登记 `tests/ci-groups.yaml`。以下为拟增或扩展的函数。各卡数据库场景使用隔离真 PostgreSQL，DSN 只从环境变量 `AIA_TEST_DATABASE_URL` 读取，验收要求 skip=0。仅用虚构代码 999991–999995，模拟上游，不使用生产数据。

| 卡 | 测试文件与函数 | 断言 |
| --- | --- | --- |
| PR1 | `tests/backend/unit/test_daily_bars_gaps_cells.py` · `test_cells_match_summary`、`test_empty_response_and_visibility` | 真 PG 核本人、许可、交易日、空池、未上市与核实停牌。早到、未来才可见的行和空回包均不销缺。逐格结果与原汇总同口径；固定同一快照和时点，按格核归属、状态、原因及范围外无结果，单格调用零全窗扫描，扫描前后库计数相同。 |
| PR2 | `tests/backend/unit/test_daily_bars_gapfill.py` · `test_provider_evidence_fails_closed`、`test_grant_and_original_reservations` | 真 PG 参数化缺额度、空白或非字符串引用、错日错证、字符串布尔、畸形原单、无效或缺收据，均零入队；SE1／旧单重叠格零新增，有效配置只排未占用的缺格。 |
| PR3 心跳 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py` · `test_window_and_scan_interval`、`test_stop_heartbeat_projection` | 北京 18:59:59／19:00:00／22:44:59／22:45:00 分别拦／放／放／拦，同一瞬间 Z 与 +08:00 一致，beat 未跑或失败仍开窗。从 `write_heartbeat` 交替驱动维护／非维护轮。默认关、来源非 mairui、backfill 预算 unset 均不调用 enqueue_gaps；开启后非维护轮零规划、仍可消费。单进程节流期至多扫一次。对 ingest 可见的 STOP 从心跳读回既有告警键。 |
| PR3 规划 | 同上 · `test_planning_timeout_without_egress_lock`、`test_two_ticks_enqueue_once` | 全窗扫描时另一连接可取出口租约。已产出部分候选、临近截止再发慢 SQL，断言该语句超时不超过剩余毫秒数，取消或返回越界均回滚，pipeline_runs 与 outbox 零新增。多候选时每格释放租约，登记到期即让出。规划后另一路补齐、入队或新增 SE1／旧单占用，该格均零新增；双 tick 争同格或最后一个额度仍只登记一次，乱序重跑零新增。 |
| PR3 派发 | `tests/backend/unit/test_daily_bars_gapfill.py` · `test_stop_between_enqueue_and_send`、`test_send_rechecks_cell`、`test_personal_gap_closes_without_manual_apply` | 选项至实发之间补齐或占用，禁用全窗入口后仍可定点复核，零发送。入队后分别置 HALT／STOP／暂停，零发送、闩保持。从既有 GET 核停机与收盘复核告警。正常格经心跳补齐，本人正式读口可见，重跑零新增、零重发，再退役 TB-20 人工例程。 |
| PR3 停批 | 同上 · `test_503_stops_auto_batch` | 同批至少两格两条独立 outbox，目标交易日不同。从模拟响应回放 HTTP 503 和 HTTP 200 内业务 503，各覆盖缺数、频率、未知三型。触发页一次、占额保留且无 retry_at，其余页状态不变、零发送；竞争 tick、重启和跨日均不能绕过。单独核批键只命中同批自动项及既有硬闩的实际作用域；单去文件闩仍停，经批准人工清库闩后旧页仍冻结、触发页不再发。 |

### TB-09 交接验收

独立 PR，只在 `docs/runbook/daily-market-close.md` 新增冷交接与回退说明（约 20～35 行），在 `tests/backend/unit/test_daily_market_close_pg.py` 新增真 PG 用例 `test_frozen_s2_order_advances_after_manual_clear`（约 65～100 行）。合计约 85～135 行，生产代码 0 行。

冻结旧 S2 后，断言文件闩在时零登记、零发送。授权运维人工清闩后，两轮以上维护心跳推进新 tag，重启不重发，卡外页与旧页零发送，达到批准的 cap 或截止即停。

现有 `daily-bars-history-continuation.json` 只表达固定日期区间、明确代码和同一收据，`end` 须早于当前北京日，生效时间受 `not_before` 和 `expires_at` 限制。原卡剩余额度、截止与旧账须现场核对，仓库内无法证实。个人池自动补采不依赖此卡。

## 六、新增、删除与净增复杂度

新增进程内逐格只读出口、生产提供者工厂、原单与额度配置、默认关开关、有界规划及上表测试。不新增表、队列、状态机、调度、端点或告警键；若实施评估确需加表，须先在本节写明理由。
删除项仅 TB-20 个人显式代码、新 tag、cap 5 的人工 dry-run → apply → 回读例程（依据 TB-09-19-20-21-cards.md）。这是人工流程，无对应脚本；只在个人池替代路径验收后退役，已尝试或占用的旧页仍受保护。
既有补采链约 430 行已合入，缺生产输入。r1 估计 16 张 PR、约 +6000 行。评审对本版个人池三张 PR 的整体估计为 610～845 行（含测试），逐卡区间相加为 610～820 行。TB-09 交接验收另计约 85～135 行。

## 七、以后再说

- 历史窗口关闭后的正规路径和关窗申请另案处理，本次沿用原截止条件。
- TDX 补充涉及独立来源与读写口径，另案处理。
- 新可观测端点、A2 八键和管理页留待有额外读侧需求时设计。
- 真实日余额、计费单位及 N0 的额度精算留待取得可信证据。
- 日线授权收据自动签发与续签留待另案，当前由维护方装入。
- TB-09 的 S2 窗格后台续跑（r2 记录 WSL PID 35590、multiday 2,380 页）可能由现有历史订单承接，待独立验收。验收前保留该循环；冷交接先停旧派发，再启订单，回退前核清在途与旧账。
- TB-19 分钟历史窗已闭，日线补采不能接手续发。
- tb09-pre.sh、tb09-clear.sh、tmp-e4/clear-halt.sh、_rs-monitor-00-1207.sh、仓外 cli-queue、仓内 probes/tb140_* 及 11-30 专用 recover 各有清闩、监控或历史任务调用方，待逐项验明替代后再批量清理。
- 若要求 beat 显式唤醒 ingest，评审另估提示信号约 80～150 行，作为硬前置约 150～250 行以上，本版不计入。
- 日报保留期待留存需求明确后再定。
- 更严的 2 秒节拍及跨重启验证另案处理，仍遵守适用执行卡。

## 八、需用户本人批准的事项

无新增。启用 `daily_bars_gapfill_enabled` 生产开关会真调麦蕊，核定范围内沿用 t1119/t1120 既有编排者代批。

风险与未决（未验证清单）：首启前核对执行卡覆盖的窗口、代码、额度及期限，核实现场 rate_only 证据与原单配置。扫描间隔、登记时限和单页实际耗时待实测；STOP 投影、真 PG、正式回读及 TB-20 退役待各卡验收；TB-09 原卡剩余额度、截止与旧账待现场核对。
