# 下一阶段：每日收盘后决策流程

## §0 目标与范围

目标：复用现有流水线，让本人持仓与有效自选在每日收盘后形成可追溯的「数据就绪 → 信号 → 风控 → 建议 → 复盘」闭环（`docs/plan.md` §0A、§2、§8）。

本阶段不扩全市场选股、历史回测、新策略平台、自动交易或 LLM 决策；盘中实时、外部通知渠道和完整计划反馈不作为盘后首批前置，暂停任务不自行恢复（`docs/plan-phase2-next.md` §1–§3，P2N-06–09）。不修改策略规则；缺数据仍为 null + gap，不提升来源等级。

状态：T-A154 草案（架构师 2026-11-14，Codex L4 起草、架构师裁取），是路线建议，不是交付或启用证明。下列引用在本文提交时尚未合入 main：`docs/contracts/C2-successors.md`（PR #131）、`docs/contracts/multi-source-ingest.md`（PR #140）、`docs/contracts/strategy-detail.md`（PR #139）、`docs/mairui-fit-matrix.md`（PR #136）；以其定稿裁定为准，较早报告中的待裁定清单不重复派单。「团队 reports/」指团队目录 /workspace/team/reports，不在仓库内。T-B141 状态以团队 `reports/T-B141-review3.md` 第三轮复审（已通过，PR #134）为准。

## §1 端到端流程

以下均为北京时间、交易日；信号、风控、建议是现有 analyze 内部阶段，不新增三个定时任务。日报时序按 `docs/contracts/daily-bars-source.md` §9.1，取代 `docs/plan.md` §0A.5 的旧时刻。代码入口均已在本 worktree 核对；规划名 advice、evaluation、jobs 对应的顶层目录尚无业务实现，实际入口如下，不据规划名发明类或 CLI。

### 1. 数据就绪

- 触发：17:15 例行取数，17:30 分析过闸时惰性建快照；新加入标的的补历史入口按 `docs/contracts/daily-bars-source.md` §9.2，开市日 [17:00, 17:45) 延后。真调麦蕊、恢复出网、backfill --apply——关口：按 [threat-model](threat-model.md)「硬红线」两列表审批；通达信真实全量导入已获用户 t1110u 授权，不列为硬红线，仍须走 `upsert_daily_bars` 并过写库门闩。
- 输入：交易日历、本人合格持仓与有效自选、已有日 K、本人有效数据许可及来源绑定；输出：取数运行状态、owned 快照或明确缺口。
- 现有模块：`src/backend/app/workers/jobs.py` 的 `slot_jobs`、`beat_slots`；`src/backend/app/marketdata/daily_bars.py` 的 `daily_universe`、`daily_bars_fetch_task`；`src/backend/app/ingest/daily_bars_consumer.py` 的 `tick`、`process`；`src/backend/app/marketdata/daily_snapshot.py` 的 `daily_bars_ready`、`build_owned_snapshot`。
- 缺口：`daily_bars_fetch_task` 尚无 codes 入参；`src/backend/app/workers/ingest.py` 的 `write_heartbeat` 未向日 K tick 注入 transport/page_days；DB halted 恢复入口待实现，解除 HALT——关口：按 [threat-model](threat-model.md)「硬红线」两列表及其 HALT 段审批。对应 `docs/contracts/C2-successors.md` (a)–(c)。
- 边界：通达信日线与 gbbq 入库、历史分钟 parquet + 目录表属于 T-B143；日报、today、owned 快照仍不读 tdx_local。日历与复权缺口按 PN-03 收口；来源绑定须核实，不能把 T-B141 通过当成用户库已经完成迁移（`docs/contracts/multi-source-ingest.md` §1、§4–§6；PR #141（T-B143）与团队 `reports/T-B143.md`；`docs/mairui-fit-matrix.md` §3、§6）。

### 2. 信号

- 触发：17:30 analyze，数据可见截止亦为 17:30；输入：本人快照、可运行实例、绑定卡版本、feature_catalog；输出：规则求值、证据、反证、失效条件或 gap，候选在下一段风控后落档。
- 现有模块：`src/backend/app/workers/daily.py` 的 `analyze`、`analysis_task`；`src/backend/app/features/evaluation.py` 的 `evaluate_snapshot`、`RuleEvaluator`；`src/backend/app/signals/service.py` 的 `write_candidate`；`src/backend/app/signals/execution.py` 的 `assess`。
- 缺口：目录播种、来源门禁与复权/日历不足会阻断求值；hold/wait 不生成候选，不能凑齐六维动作。17:30 后到达的行次日才作为历史可见，不自动补跑当日分析（`docs/contracts/daily-snapshot-from-bars.md` §11.3、§12.2、§13；`docs/plan.md` §8 T-B74；`docs/plan-phase2-next.md` §1）。

### 3. 风控

- 触发：17:30 起，同一次 analyze 内、候选持久化之前；输入：规则结果、现金/持仓、用户设置、可见行情与交易规则；输出：风控标记、可执行性、不可执行原因与解除条件，策略原动作保留。
- 现有模块：`src/backend/app/workers/assembly.py` 的 `conclusion`；`src/backend/app/risk/evaluation.py` 的 `inputs`、`assessed`；`src/backend/app/risk/rc1.py` 的 `load`、`assess`；`src/backend/app/suggestions/risk.py` 的 `effective_config`、`apply_risk`；`src/backend/app/risk/events.py` 的 `record`。
- 缺口：现金、ST 时点状态、行业归属、基准与复权证据不足须保留 unknown/gap；RC5/RC6 完整反馈按 P2N-08 与计划版本另切片，不把缺失输入判为安全（`docs/plan-phase2-next.md` §2 P2N-02、P2N-08；`docs/mairui-fit-matrix.md` §3、§5）。

### 4. 建议

- 触发：17:30 起，风控后归档建议；analyze 成功或失败转入重试/最终失败后链式推 REPORT；输入：各策略结论与不可变证据；输出：建议链、六维日报、分歧与缺口、today 入口。
- 现有模块：`src/backend/app/workers/assembly.py` 的 `archive_conclusions`；`src/backend/app/suggestions/service.py` 的 `archive`；`src/backend/app/reports/service.py` 的 `build`；`src/backend/app/reports/dimensions.py` 的 `build`；`src/backend/app/aggregates/service.py` 的 `today`；`src/backend/app/workers/daily.py` 的 `report_task`、`recover_task`。
- 缺口：沿 P2N-04/05 验证真实产物到页面的接线，不能把空集合当缺口解决；策略详情待 T-A151 补只读路由。解释优先模板，LLM 不改动作；以用户名义对外发送——关口：需用户本人批准（`docs/plan-phase2-next.md` §2 P2N-04、P2N-05、P2N-09；`docs/contracts/strategy-detail.md` §0、§2–§6）。
- 后续交互复用 `src/backend/app/plans/drafts.py` 的 `generate`、`confirm`，仅用户显式请求，simulating 禁草案；站内能力复用 `src/backend/app/notify/service.py` 的 `append`、`src/backend/app/notify/transport.py` 的 `publish`，不据函数存在宣称盘后投递已接通（`docs/plan.md` §8；`docs/plan-phase2-next.md` §2 P2N-06、P2N-07）。

### 5. 复盘

- 触发：17:30 analyze 成功后入队 TRACKING；在后续交易日的同一路径检查 T+1/5/20 到期样本，无独立固定钟点；输入：已存建议/版本、交易日历、入场与区间行情、基准；输出：模拟跟踪、排除原因、样本数及收益统计。
- 现有模块：`src/backend/app/workers/jobs.py` 的 `worker_tick`；`src/backend/app/tracking/worker.py` 的 `tracking_task`；`src/backend/app/tracking/service.py` 的 `run_one`；`src/backend/app/tracking/engine.py` 的 `evaluate`；`src/backend/app/tracking/api.py` 的 `suggestion_tracking_view`、`strategy_tracking_view`。
- 缺口：日历、复权、基准不足时不能宣称模拟结果完整；模拟与实际收益分开。`conclusion` 当前写固定排序权重，不能声称已完成自动降权；完整反馈沿 P2N-08，内部 evaluation 平台不另起（`docs/plan-phase2-next.md` §2 P2N-03、P2N-08；`src/backend/app/workers/assembly.py` 的 `conclusion`）。

## §2 参数与口径表

无出处的参数一律「未验证，默认不生效」；有明确裁定但待实测者保留其裁定状态，不自行改值。

| 参数 | 取值 | 出处（契约章节/报告/代码常量名） |
|---|---|---|
| 日常取数 / 分析截止 / 完成版起点 | 17:15 / 17:30 / 17:10（北京） | `docs/contracts/daily-snapshot-from-bars.md` §11.3；`src/backend/app/workers/jobs.py` 的 `DAILY_BARS_FETCH_TIME`；`src/backend/app/marketdata/daily_snapshot.py` 的 `ANALYZE_AS_OF`、`FINAL_AFTER` |
| 日报 / today 逾时 | analyze 结束后链式 REPORT；17:45 起 not_yet 才逾时，宽限 15 分钟 | `docs/contracts/daily-bars-source.md` §9.1；`docs/contracts/today-view.md` §9 |
| 历史窗口 / 避让时段 | 近 3 年；开市日 [17:00, 17:45) 补历史/回填延后 | `docs/contracts/daily-bars-source.md` §9.2–§9.3 |
| 日常 / 回填批预算 | 当前均为 0；开放值分别 500 / 2,000 次 transport/批；开放——关口：按 [threat-model](threat-model.md)「硬红线」两列表审批；本处是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准 | `docs/contracts/daily-bars-source.md` §9.3–§9.4；`src/backend/app/ingest/daily_bars.py` 的 `DAILY_BARS_BATCH_LIMIT`、`DAILY_BARS_BACKFILL_BATCH_LIMIT` |
| 批型硬边界 | 日常 500，回填 2,000；不互借，不等于每日总量上限 | `src/backend/app/ingest/daily_bars.py` 的 `DAILY_BARS_DAILY_BATCH_CEILING`、`DAILY_BARS_BATCH_CEILING`；`docs/contracts/daily-bars-source.md` §8.1、§9.3 |
| 回填最晚启动 | 北京时间 ≥22:45:00（含）拒绝新批；待实测但已裁定默认生效，不中断已开始批 | 团队 `reports/T-B142-review.md`；`src/backend/app/ingest/daily_bars_plan.py` 的 `BACKFILL_LATEST_START`、`backfill_start_blocked` |
| 跨日 / 熔断 | 北京自然日跨零点旧批失效；STOP/HALT/103/429/503 整批停、不续接；解除 HALT——关口：按 [threat-model](threat-model.md)「硬红线」两列表及其 HALT 段审批 | 团队 `reports/T-A150.md`；`docs/contracts/C2-successors.md` (b)–(c) |
| live adapter 节奏 / 分页 | 单连接、请求间隔至少 2 秒；page_days 与无更早历史响应字段未验证，默认不生效；history_confirmation 默认 None | `docs/contracts/C2-successors.md` (c)；不得用 `docs/mairui-fit-matrix.md` §1 的单次历史样本代替分页验证 |
| 范围 | 本人合格持仓 ∪ 有效自选；全市场只存不推，market 开关约定默认 False、实现待补 | `docs/contracts/daily-bars-source.md` §8.2、§9.6；`docs/contracts/C2-successors.md` (a) |
| 日线单位 / 来源 | 库存 none；量为股（麦蕊日线 v×100），额为元；麦蕊后到替换 tdx_local 是唯一跨源替换，须先留对账记录 | `docs/contracts/multi-source-ingest.md` §2.4、§2.5、§4；现行实现对齐交 T-B143/PN-03 |
| 复权 / 日历 | gbbq 单快照；因子连乘式未验证，默认不生效，落地前缺因子不补 1；历史日历按 merged_calendar，指数日线核对 | `docs/contracts/multi-source-ingest.md` §2.2、§2.5、§5 C5/C8；与 `docs/mairui-fit-matrix.md` §4.1 的主源表述差异见 §6 |
| 离线分钟落点 | parquet + 目录表，不进 PG；只收沪深，按股票日单源；不扩盘后主线 | `docs/contracts/multi-source-ingest.md` §1、§3.2–§3.3、§4–§5 |
| 跟踪周期 / 风控阈值 | T+1/5/20；风控沿现有设置与策略版本，不在路线草案另定值 | `src/backend/app/tracking/service.py` 的 `PERIODS`；`src/backend/app/suggestions/risk.py` 的 `effective_config`；`docs/plan-phase2-next.md` §2 P2N-02、P2N-08 |
| 覆盖率 / 测试范围 | 领域 ≥90%、整体 ≥80% 为既有门槛；切片定点测试，集中全量由编排者派单，不逐单扩跑 | `docs/plan.md` §8.0；`docs/plan-phase2-next.md` §2 P2N-10 |

## §3 任务表（可派单）

PN 为暂定编号，由编排者正式编号；负责与 Codex 档位均为建议，依本任务分工规则分配。旧 P2N 是范围映射，不推断尚未交付；已有功能只核对/补缺。依赖列指集成验收前置，离线桩与测试骨架可先做。

| 暂定编号 | 标题 | 负责 | 建议 Codex 档位 | 依赖（等待编号） | 验收（一句） |
|---|---|---|---|---|---|
| PN-01 | 定稿契约与当前实现差异收口 | Grok | L3 | T-A150、T-A151、T-A152、T-A153 | 按四份定稿及 T-B142 评审列出已兑现/待实现项（§9.3 的 503、跨日与 22:45 含等于边界由 PR #131 落文，本单只核对），不重开已裁定问题。 |
| PN-02 | C2(b) DB halted 人工恢复入口 | Grok | L3 | PN-01 | `docs/contracts/C2-successors.md` (b) 的 dry-run、精确范围、审计、最小权限及不重排队用例通过；解除 HALT——关口：按 [threat-model](threat-model.md)「硬红线」两列表及其 HALT 段审批。 |
| PN-03 | 日历、gbbq 与多源读写对齐 | Grok | L3 | PN-01、T-B143 | 按 `docs/contracts/multi-source-ingest.md` §2、§4–§6 验证历史日历、复权缺口、替换留证与日报排除 tdx_local；未验证算法保持关闭。主线契约见 [trading-calendar-exrights.md](contracts/trading-calendar-exrights.md) §1–§11。 |
| PN-04 | C2(a) 新标的 codes 与研究范围守卫 | Grok | L2 | PN-01、PN-03 | `docs/contracts/C2-successors.md` (a) 的子集校验、codes 幂等续接、日常额度、延后及 market 默认拒绝全部离线通过。 |
| PN-05 | C2(c) 日 K live adapter 离线接线 | Grok | L3 | PN-01、PN-02、T-B141、T-B142 | `docs/contracts/C2-successors.md` (c) 的默认未接线、持有租约、停止及零出网用例通过，K3 绑定核实留证；真调麦蕊——关口：按 [threat-model](threat-model.md)「硬红线」两列表审批。 |
| PN-06 | 盘后信号、风险、建议与跟踪缺口收敛 | Grok | L3 | PN-03、PN-04、PN-05 | 复用 P2N-02/03/04，在合成源串起五段，晚到/缺数仍出有缺口日报，同输入幂等且旧修订不变。主线契约见 [post-close-synthetic-loop.md](contracts/post-close-synthetic-loop.md) §1–§11。 |
| PN-07 | 策略版本与知识卡只读关联 | Grok | L2 | PN-01、T-A151 | `docs/contracts/strategy-detail.md` §2–§6 的读取、版本绑定、分页与越权行为逐项覆盖，空态不猜关联。 |
| PN-08 | today、日报、风险与策略详情实联 | DS 团队 | L2 | PN-06、PN-07 | 按 P2N-05、`docs/contracts/today-view.md` §1、§7–§9 展示缺口、分歧和模拟结果，仅 ready 时取日报，跨时区显示一致。 |
| PN-09 | 盘后闭环定点测试与覆盖缺口 | DS 团队 | L2 | PN-06、PN-07、PN-08 | 按 P2N-10 首切片报告隔离、PIT、不可变性、恢复与零外呼证据，覆盖率缺口按既有门槛交编排者集中收口。 |
| PN-10 | 公开数据与口径交叉核对 | DS 团队 | L2 | PN-01、PN-03、T-A152、T-A153 | 按矩阵 §3–§5 与多源契约 §2、§6 整理日历、单位、来源差异，无法核实者保持未验证，不据核对自行升级特征。 |
| PN-11 | 本地栈与迁移版本同步准备 | DS 团队 | L2 | T-B143、PN-09、PN-10 | 按 PR #141（T-B143）与团队 `reports/T-B143.md` 核对镜像、迁移、只读挂载及文件校验并交可审阅清单；生产部署——关口：按 [threat-model](threat-model.md)「硬红线」两列表审批；本处是否指国内服务器生产部署未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准；通达信真实全量导入已获用户 t1110u 授权，不列为硬红线，仍须走 `upsert_daily_bars` 并过写库门闩。 |
| PN-12 | 阶段评审与合并收口 | Grok | L3 | PN-01–PN-11 | 沿 P2N-10 集中评审首切片及 T-A150 K1–K3，合并与生产启用分开记录，未验证项与用户批准关口均可追溯。 |

T-A160 第②部分实际范围为 PN-03/PN-06；建议编号见契约实施单；§7 原占位冲突见待裁定（[PN-03](contracts/trading-calendar-exrights.md) §10–§11、[PN-06](contracts/post-close-synthetic-loop.md) §10–§11）。

## §4 需用户本人批准的关口

本草案只安排实现、离线验证和可审阅准备，不代表下表任何授权；编排者派单、CI 通过及合并均不能替代用户本人批准。

| 流程位置 / 动作 | 关口 | 出处 |
|---|---|---|
| 数据就绪：真调麦蕊（含验证、首次小实调） | 关口：按 [threat-model](threat-model.md)「硬红线」两列表审批 | `docs/plan-phase2-next.md` §1；`docs/contracts/C2-successors.md` (c) |
| 本地栈交付后：生产部署 | 关口：按 [threat-model](threat-model.md)「硬红线」两列表审批；本处是否指国内服务器生产部署未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准 | `docs/plan.md` §8 T-B79；`docs/plan-phase2-next.md` §2 P2N-10 |
| 存储/维护：删用户数据（含保留策略清理） | 关口：需用户本人批准 | `docs/contracts/C2-successors.md` (b)；PR #141（T-B143）与团队 `reports/T-B143.md` |
| 建议/通知或授权询问：以用户名义对外发送 | 关口：需用户本人批准 | `docs/plan-phase2-next.md` §1；团队 `reports/T-A152.md` |
| 熔断恢复：解除 HALT（文件与 DB 状态均包括） | 关口：按 [threat-model](threat-model.md)「硬红线」两列表及其 HALT 段审批 | `docs/contracts/C2-successors.md` (b) |
| 采集启用：恢复出网 | 关口：需用户本人批准 | `docs/plan-phase2-next.md` §1 |
| 历史补齐：backfill --apply | 关口：按 [threat-model](threat-model.md)「硬红线」两列表审批；本处是否属「`--apply` 续批」未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准 | `docs/contracts/daily-bars-source.md` §9.4、§9.7；`docs/contracts/C2-successors.md` (b) |
| 多源同步：通达信真实全量导入 | 关口：已获用户 t1110u 授权，不列为硬红线，仍须走 `upsert_daily_bars` 并过写库门闩（见 [threat-model](threat-model.md)「硬红线」） | PR #141（T-B143）与团队 `reports/T-B143.md` |

## §5 T-B141 后续单草稿

以下四单逐一对应团队 `reports/T-B141-review3.md`「已知问题清单」第 1–4 条；原复审通过，不把后续改进重写成阻断。优先级与档位为建议：P2 随相邻切片，P3 清理；四单均不阻断已合入的 T-B141。

### FU-1｜验证前过期日期判定

| 字段 | 内容 |
|---|---|
| 问题 | `src/backend/app/ingest/verify_licence.py` 的 `process_verify_intent` 重置 pending 后，`src/backend/app/ingest/egress.py` 的 `mairui_get` 准入未再次按 expires_on 判过期，可能产生一次验证调用。 |
| 建议做法（最小改动） | 先裁定日期边界与重交语义，再在现有验证入口读 expires_on 并增加前置判定，复用既有日期口径，不另造有效期阈值或重试。 |
| 负责与档位 | Grok，L3；依赖 §6 第 4 项裁定。 |
| 验收 | 合成时钟覆盖已过期、未过期、日期缺失与边界；被拒时 transport 为零，管理员暂停与 STOP/HALT 不误放。 |
| 优先级 | P2（建议）：复审判定修复前同证书换新 id 时已有此行为，无新增风险，只多一次用户触发的验证调用；出处为上述清单第 1 条。 |

### FU-2｜重新 PUT 与 expired 连库覆盖

| 字段 | 内容 |
|---|---|
| 问题 | `tests/backend/unit/test_verify_licence_t_b141.py` 的 `test_tick_same_licence_reput_resets_invalid_memory` 直接改库模拟 PUT，未走 `src/backend/app/licences/service.py` 的 `set_licence`，expired 仅离线探针覆盖。 |
| 建议做法（最小改动） | 保留原例，补纯合成请求经 `src/backend/app/api/v1/data_licence.py` 的 `put_licence`、`set_licence` 到同一 core/tick 的集成用例，transport 打桩，增加 expired 分支。 |
| 负责与档位 | DS 团队，L2；FU-1 改动时同步其拒绝预期。 |
| 验收 | invalid/expired 均经过真实服务链，校验 id、库状态、ACK 与裁定后的调用次数；暂停/STOP/HALT 负例不放宽，零真实外呼。 |
| 优先级 | P2（建议）；出处为上述清单第 2 条。 |

### FU-3｜明确 user_reset 的退避语义

| 字段 | 内容 |
|---|---|
| 问题 | `src/backend/app/ingest/core.py` 的 `IngestCore.user_reset` 经 `src/backend/app/ingest/state.py` 的 `LicenceState.user_reset` 清除 backoff_until、paused_until；这是原有设计语义。 |
| 建议做法（最小改动） | 先由编排者裁定是否改；推荐暂不改行为，在契约/注释写明行级退避清除、用户级升级截止保留；若改，仅调整 reset 分支并补边界例。 |
| 负责与档位 | Grok，L3；依赖 §6 第 4 项裁定。 |
| 验收 | 合成测试与裁定一致，管理员暂停、用户级升级截止、令牌桶、HALT 及 503 停机均保留。 |
| 优先级 | P2（建议）；出处为上述清单第 3 条。 |

### FU-4｜验证测试文件格式清理

| 字段 | 内容 |
|---|---|
| 问题 | `test_tick_same_licence_reput_resets_invalid_memory` 所在的 `tests/backend/unit/test_verify_licence_t_b141.py` 被评审记录有两处多余空行，具体所属用例待核实；CI ruff 仅检查 src/backend，未拦截。 |
| 建议做法（最小改动） | 对该文件定点核实并修正两处格式；不改断言，不顺带扩大 CI 扫描范围。 |
| 负责与档位 | DS 团队，L1。 |
| 验收 | 该文件 ruff 通过，diff 仅格式变化；若基线已修，报告已满足，不制造空改动。 |
| 优先级 | P3（建议）；出处为上述清单第 4 条。 |

## §6 待裁定项

1. **日历来源表述冲突**：矩阵 §4.1/§6 用指数日线为主源，多源契约 §2.2/§5 C8 用 merged_calendar、指数只核对；推荐以较新的 T-A153 定稿为实施口径，PN-01 同步矩阵表述（`docs/mairui-fit-matrix.md`；`docs/contracts/multi-source-ingest.md`）。
2. **gbbq 因子落地前的验证责任**：方向已定，连乘式仍未验证；推荐 PN-03 提最小算法与时点证据、PN-10 独立核对、Grok 评审，关闭前沿现行缺口，不重开来源选择（`docs/contracts/multi-source-ingest.md` §2.5、§5 C5）。
3. **T-B143 后续范围**：迁移随镜像、minute_bars 保留策略 1095 天、退市股日线兜底未完；推荐首切片只依赖所需日线/权息及目录迁移，退市兜底另派，不以历史分钟量扩充 PG；删用户数据——关口：需用户本人批准；生产部署——关口：按 [threat-model](threat-model.md)「硬红线」两列表审批，本处是否指国内服务器生产部署未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准；通达信真实全量导入已获用户 t1110u 授权，不列为硬红线，仍须走 `upsert_daily_bars` 并过写库门闩（PR #141（T-B143）与团队 `reports/T-B143.md`；`docs/contracts/multi-source-ingest.md` §5–§6）。
4. **T-B141 后续行为取舍**：推荐 FU-1 先明确 expires_on 的日期边界与重新 PUT 是否允许验证，不自行增加有效期阈值；FU-3 维持原 reset 语义并写明，行为变更另裁定（团队 `reports/T-B141-review3.md`「已知问题清单」第 1、3 条）。
5. **首切片终点与后续排期**：推荐 PN-06/08/09 以 P2N-02/03/04/05/10 的盘后闭环为终点；P2N-01 映射复用，P2N-06–09 的盘中、计划反馈与增强解释另批派单，不重建已有模块（`docs/plan-phase2-next.md` §1–§3）。
6. **T-A151 路由计数歧义**：§8 称四个只读路由，但 §2–§6 列出五类读取能力，另有生命周期等价路径；推荐 PN-07 按正文逐项验收，由编排者确认正式派单范围，不用摘要数量漏掉卡版本精确读取（`docs/contracts/strategy-detail.md` §2–§6、§8）。

## §7 麦蕊整改路线（T-A158）

### 7.1 范围、证据与派单口径

本节是整改路线，不是实现完成、数据就绪或生产启用证明；只补齐 §1 的盘后闭环，不修改策略规则，不扩大本人持仓与有效自选范围。
依据为团队 `tasks/T-A158.md`、`reports/T-R72.md` §1–§6、表A、表B及末尾「最该先做的 3 件事」。以下 A/B 编号均指该报告，优先级按表B原标记：B01–B12 为 P1，B13–B34 为 P2，B35–B37 为 P3。
本节「源契」指 `docs/contracts/daily-bars-source.md`；「快照契」指 `docs/contracts/daily-snapshot-from-bars.md`；「多源契」指 `docs/contracts/multi-source-ingest.md`（T-A153）。
源契 §10 采用分支 `docs/T-A157`（PR #152，尚未合入本基线）的定稿文本；矩阵采用分支 `docs/T-A152` 的 `docs/mairui-fit-matrix.md`（PR #136，尚未合入）。引用定稿不代表实现已合入。
已核对 T-A156、T-A157、T-B146、T-B146a/b/c、T-B147、T-B148、T-B149、T-T81、T-T82 任务及 T-B146b、T-A157、T-A155 报告；沿用已有单，不按旧报告重复开单。
建议新单仅占位：契约从 T-A160、后端从 T-B151、测试从 T-T83、研究从 T-R73 起，**编号由编排者最终分配**；本节不创建任务文件。
已遵守的限制归入对应步骤做回归，不宣称仍需重做；未验证项不得当定稿。每步覆盖的是整改责任，接口能力仍须经过契约、实现、离线验收及获批实测分别留证。

### 7.2 整改步骤（按合并根因派单）

先交付 S01 北交所路由、S02 日终定稿与版本链、S03 错误包络和限额统一，再集成其余 P1；同一步中的 P2 能力排后，不阻断 P1 验收。
下表真调栏所列真调均为执行关口，审批按 [threat-model](threat-model.md)「硬红线」两列表；离线实现可先做，不能因派单、测试通过或 PR 合并而默认执行真调。

| 步骤号 | 内容 | 覆盖 A/B | 负责角色 | 对应已有单号或建议新单 | 依赖（前置步骤/单号/PR） | 是否需真调 | 验收信号 |
|---|---|---|---|---|---|---|---|
| S01 | 北交所历史分路由、920 判定共用映射；旧码识别后跳过，不自动转码；错后缀只读盘点。以源契 §10.2–§10.7 为准，BJ 单位未确认不写库。 | A01；B01 | 架构师、后端、测试、运维 | 已有 T-A157→T-B149；T-B146c 实测 | T-B146b 结论；PR #152；T-B143w 在 T-B149 前 | 实现不需；§10.7 剩余项需，按 [threat-model](threat-model.md)「硬红线」两列表审批；仅引用 T-B146c 原授权 | 源契 §10.6 的全部 `test_ta157_*` 通过、CI 绿；只读 SQL 按代码/来源/日期及目标缺失、同值、异值输出计数；§10.7 各项逐项标已验证或未验证。 |
| S02 | 日 K 完成版、同源非完成版替换和证据版本链；晚批指标/榜单独立留存。以快照契 §14 为准；替换仅待 T-A156 定稿后实施，不倒灌旧快照。 | A02、A03、A04；B14、B20、B33 | 架构师、后端、测试、运维 | 已有 T-A156、T-B148；建议新单 T-B151、T-T83 | S01；T-A156 在 T-B146b 后；T-B148 依赖 PR #150、T-B143w、T-B149 | 离线不需；补取需，按 [threat-model](threat-model.md)「硬红线」两列表审批；真实条件更新亦按 [threat-model](threat-model.md)「硬红线」两列表审批；若属删改用户数据，归该表用户本人批准列「删除用户数据」（见本节 §7.7） | 非完成版只读统计有日期/标的/来源分布；T-A156 定稿；快照契 §14.3 用例及补写的 `test_backfill_rows_visible_next_snapshot` 通过；旧快照指纹不变。 |
| S03 | 统一传输与业务错误包络、证书/模块权益、接口独立限流及加权配额；区分无效证书、缺包、参数错误、缺数据与停机，覆盖域名/重定向/解压和本人隔离。以源契 §9.3–§9.4、§10.5 为准。 | A05–A19、A39、A43 | 架构师、后端、测试、运维 | 建议新单 T-A160、T-B152、T-T83；复用 T-B146、T-B147、T-T82 | S01、S02 集成口径；T-B146 在 T-B144 后，T-B147 在 T-B145 后，T-T82 在 T-B146 后 | 合成包络不需；模块权益和出口实测需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | T-A160 定稿；合成 HTTP/文本/业务码矩阵全部有分类；停止后无重试/续接，预算拒绝时无外呼；T-T82 连库链及加权扣账、独立桶用例通过，CI 绿。 |
| S04 | 沪深全历史窗口贯穿请求、规范化、落盘和重读；旧账本另列扩窗缺口；复权仍存 none，gbbq 缺因子保留 gap。以源契 §9.2、§10.4 及多源契 §2.5、§4 为准。 | A20、A21、A31；B02 | 后端、研究员、测试 | 已有 T-B149、T-B146c、T-T81；复用 PN-03 | S01–S03、S05 日历；T-A153；全历史实跑前须 §10.7 证据 | 实现不需；深度核验需，按 [threat-model](threat-model.md)「硬红线」两列表审批；不沿用旧验证余额 | `test_ta157_optional_window_url`、`test_ta157_explicit_window`、`test_ta157_validate_early_bar`、`test_ta157_old_window_not_complete` 通过；首末日期/缺口/截断证据齐备才称完整。 |
| S05 | 历史业务日历、未来覆盖与验证日历分离；麦蕊年历仅作可选核对，不能把验证消费者成功当业务日历已补齐。以多源契 §2.2、§5 C8 为准。 | B03 | 架构师、后端、测试、DS | 建议新单 T-A161、T-B153；复用 PN-03、PN-10 | S03；T-A153；矩阵 PR #136 表述同步 | 离线补齐不需；麦蕊核对需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 合并日历与指数日集合差异清单、来源摘要及未覆盖年份可读；跨年窗口合成用例通过；未知未来日期保留 `calendar_not_covered`。 |
| S06 | 主数据批次、全市场/多股快照统一过滤去重；科创和京市名单先规范，专用盘口为后续旁证；快照不代替最终历史日 K。以源契 §9.6 为准。 | A33、A34；B04、B05、B25、B26 | 架构师、后端、测试 | 建议新单 T-A162、T-B154、T-T83 | S01、S03、S05；P1 先接 B04/B05，P2 盘口后排 | 合成适配不需；快照端点核验需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 非 A 股/重复/错市场/旧批次被剔除的计数可读；多股分批边界、HTTP 成功业务失败负例通过；全市场行不扩大 owned 日报范围。 |
| S07 | instrument、历史涨跌停价与 sf 分开解释；缺字段、缺行、零成交不等同可交易或停牌；用时点状态支撑风控。以多源契 §2.6、§3.1 为准。 | A32；B06 | 研究员、后端、测试 | 建议新单 T-B155、T-R73；复用 T-T81 | S01–S03、S05、S06；矩阵 §3 | 离线不需；价格边界与字段核对需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 合成停牌/正常/缺字段/零量/缺行用例区分结果；非完成或未知状态不能给可执行结论；普通、Pro、full 同名字段不互套。 |
| S08 | 财务三表、每股指标、股本分红按披露时点和首次可见时点留版本；京市财务、季度横截面及机构持股为 P2 扩展。以矩阵 §5 N2 的参考结论门禁为准。 | A22、A37；B07、B08、B27、B30、B31 | 架构师、研究员、后端、测试 | 建议新单 T-A163、T-B156、T-R73、T-T84 | S03、S05–S07；`docs/mairui-verified.md` ①–⑨ | 合成 PIT 不需；修订语义/单位等核验需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | T-A163 明确 jzrq/plrq/first_seen 与版本选择；合成更正前后查询不先知；①–⑨逐项有结论或未验证，币种/股类/送转不明仍 null，不关闭相关门禁。 |
| S09 | 公告/问答时间与事件出处，五股池持续留存、竞价结果及投资参考分数据日；P1 先接公告，不把标题当正文或盘后竞价当盘中信号。以矩阵 §5 N5/N6 为准。 | A25、A35、A38；B09、B13、B15、B29 | 研究员、后端、测试 | 建议新单 T-A164、T-B157、T-T84 | S02、S03、S05、S06 | 离线不需；接口过滤与覆盖核验需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 日期精度公告次日生效用例通过；缺正文有 gap；股池历史缺口不补造；竞价/两融/大宗按数据归属日查询，参数边界未知仍标未验证。 |
| S10 | 资金流区间分片与单日补洞统一；板块和个股批量排名作口径对照，缺日不补零、金额不等同逐笔净买。以矩阵 §5 N3 为准，维持 declared。 | A23、A24；B10、B32 | 研究员、后端、测试 | 建议新单 T-B158、T-R74、T-T84 | S03、S05、S06；与 S09 共享可见时点约定 | 离线不需；单位/阈值实测需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 成对日期、自然日分片、单日路径及去重用例通过；缺日统计可复核；单位/大单阈值无证据不晋级，刷新冲突不决定排程。 |
| S11 | 指数基准、行业树和成分版本接入信号/风控/复盘；行业当前归属标非时点，北向季频只作 P2 背景。以矩阵 §4.3、§5 N1 为准，不自行改卡。 | A41；B11、B12、B34 | 架构师、研究员、后端、DS | 建议新单 T-A165、T-B159、T-R74；复用 PN-10 | S03、S05、S06；矩阵 PR #136 | 离线历史核对不需；指数增量/成分核验需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 股票/指数同号不会串读；行业树与成分留采集版本；板块名称编码用例通过；基准缺日可见，过渡基准与卡面差异显式展示。 |
| S12 | P2 分钟历史补底与当日增量：latest 不补长缺口，today 清键回查 history，full 年片补近端；逐笔仅低频复盘。以多源契 §1、§3–§4 为准。 | A27、A28、A29、A30、A36；B16、B17、B18、B19、B28 | 架构师、后端、研究员、测试 | 建议新单 T-A166、T-B160、T-R75、T-T85 | P1 闭环交付后；S03、S05、S06；T-T81 | 离线不需；时间标签/量单位/深度核验需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 合成年片加近端数据按时间去重、清键不判停牌；字段未确认不写；离线分钟仍为文件加目录，`test_msi_minute_not_written_to_pg` 通过。 |
| S13 | P2 因子元数据、批取筛选、排名历史和日内主题：按计算版本留痕、分窗核对；加权计次复用 S03，派生值仅交叉核验。 | A26、A40；B21、B22、B23、B24 | 架构师、研究员、后端、测试 | 建议新单 T-A167、T-B161、T-R75、T-T85 | P1 闭环交付后；S03、S08、S10、S11；日内主题另依赖 S12 | 离线不需；因子回写/PIT 核验需，按 [threat-model](threat-model.md)「硬红线」两列表审批 | 元数据变更可追踪，不硬编码因子总数；历史分窗去重及 POST 分批用例通过；空值不补零；历史可变性未验证时不做时点回测结论。 |
| S14 | P3 观察：转债、基金行情/净值及基金数据中心暂不接；超出当前 A 股盘后主线，不能复用股票路径或把净值当成交价。 | A42；B35、B36、B37 | 研究员、架构师 | 暂不派单；复审建议并入 T-R75 | P1 终点及扩展范围另裁定 | 暂不需；以后启用真调仍按 [threat-model](threat-model.md)「硬红线」两列表审批 | 观察清单保留接口开放状态和数据类型边界，无新增采集任务；未开放能力不列交付承诺。 |

### 7.3 A/B 编号 → 步骤覆盖对照

本表为主归属，每项只列一次；跨步骤依赖见上表。共覆盖 A01–A43 与 B01–B37，P3 也保留明确去向。

| 步骤 | 表A 编号 | 表B 编号 |
|---|---|---|
| S01 | A01 | B01 |
| S02 | A02、A03、A04 | B14、B20、B33 |
| S03 | A05、A06、A07、A08、A09、A10、A11、A12、A13、A14、A15、A16、A17、A18、A19、A39、A43 | — |
| S04 | A20、A21、A31 | B02 |
| S05 | — | B03 |
| S06 | A33、A34 | B04、B05、B25、B26 |
| S07 | A32 | B06 |
| S08 | A22、A37 | B07、B08、B27、B30、B31 |
| S09 | A25、A35、A38 | B09、B13、B15、B29 |
| S10 | A23、A24 | B10、B32 |
| S11 | A41 | B11、B12、B34 |
| S12 | A27、A28、A29、A30、A36 | B16、B17、B18、B19、B28 |
| S13 | A26、A40 | B21、B22、B23、B24 |
| S14 | A42 | B35、B36、B37 |

### 7.4 P1 接入 §1 的盘后闭环

P1 是数据能力优先级，不代表已经达到产品可用等级。全市场采集用于完整性核对与研究，只有本人范围内、来源合格且截止前可见的证据才可进入既有规则链。

| §1 环节 | P1 输入与步骤 | 交接产物与缺口处理 |
|---|---|---|
| 数据就绪 | B01/B02 北交所与沪深历史（S01/S04）；B03 日历（S05）；B04/B05 快照（S06） | 历史覆盖清单、日历版本、名单与快照批次；S02 判完成版和例行就绪，S03 管出网和错误。快照不替代历史日 K，缺失仍报 gap。 |
| 信号 | B07/B08 财务股本（S08）、B10 资金流（S10）、B11 基准（S11） | 可见时点、版本、单位与来源随证据传递；复用现有特征目录和规则，财务验证、资金流等级、复权缺口未关闭则保持参考或不可用。 |
| 风控 | B06 基础信息/涨跌停价（S07）、B09 公告（S09）、B12 行业成分（S11），并使用 B11 环境 | 停牌/未知分开，公告可见性保守，行业非时点显式标注；缺证据不给安全结论，不改策略动作或阈值。 |
| 建议 | 汇合上述 P1 与 S02 冻结证据 | 沿 PN-06/PN-08 进入现有建议、日报、today；输出出处、缺口和不可执行原因，不能因全市场数据增加而扩大日报范围。 |
| 复盘 | B02 历史、B03 日历、B11 基准、B12 成分版本 | 沿 PN-06/PN-09 复用模拟跟踪；保存排除原因、样本与基准版本，当前成分不回填历史，缺基准不宣称统计完整。 |

| 分批顺序 | 启动边界 | 交付终点 |
|---|---|---|
| 首批整改 | S01→S02→S03 的集成验收优先 | 路由正确、版本链有规则、错误/预算不漏判；未获实测证据的分支继续关闭。 |
| P1 数据闭环 | S04–S11 的 P1 子项 | PN-06/08/09 合成链能从数据就绪走到复盘，有缺口仍可生成可解释日报；不是全市场选股平台。 |
| P2 增强 | S02/S06/S08–S11 内的 P2 子项及 S12/S13 | 仅补研究旁证，另验时点/单位/权益；不拖延 P1，不恢复 §0 暂缓功能。 |
| P3 观察 | S14 | 保留原因和重新评估入口，暂不采集。 |

### 7.5 时间、参数与证据边界

本节时间均为北京时间。下表列值的出处与用途；官方描述不是完成保证，冲突或未说明部分一律「未验证，默认不生效」。

| 参数/时间 | 出处 | 路线约束 |
|---|---|---|
| 日线预计 17:10 完成；例行 17:15 取数、17:30 分析截止 | A02；源契 §9.1；快照契 §14.1 | S02 同时验行时点与例行运行，不以过钟点代替有效行；晚到数据不回填当天建议。 |
| 行情指标 16:30–20:00；技术指标 15:35；龙虎榜 20:00、市场表现多数 20:10 | A03、A04 | S02 分接口留就绪状态，晚批只供后续可见快照/研究，不自动重跑当日分析；市场表现例外不套统一时刻。 |
| 财务每日 0 点更新 | A37 | S08 仍按披露日、首次可见时点及版本使用，不能把更新时刻当报告当时已可见。 |
| 产品自动补 3 年；探针回填 st/et 默认均缺省 | 源契 §9.2、§10.4 | S04 区分两个入口；无边界是请求规则，历史起点、完整性和单次容量仍未验证。 |
| 日常/回填开放值 500/2,000 次 transport/批，默认均为 0 | 源契 §9.3–§9.4 | S03 保留批型预算且叠加上游权益/日额/总额/接口限流；每请求加权扣费不能改变本地 transport 计数。 |
| 全市场两接口合计每证书不高于 1 次/分的保守规划；公告约 3 次/分有冲突 | A06 | 上游真实上限未验证，T-A160 待裁定；S06 不据较快宣传值启用，亦不把规划写成实测事实。 |
| 完整分钟每证书 60 次/分；多股快照每批不超过 20 股 | A07；https://www.mairuiapi.com/hsdata「多股实时交易数据」 | S03 叠加接口桶，S06 验分批；套餐通用频率不能覆盖端点限制。 |
| 资金流区间不超过 365 自然日；因子历史不超过 365 点 | A23、A26 | S10/S13 分开计量，日期格式与参数名按端点处理；未知边界语义不得默认为已验证。 |
| 因子主题/排名类/全因子及历史/批取及筛选分别计 1/3/5/10；批取最多 50 股×20 因子 | A39 | S03 统一扣账、S13 分批，批取和筛选用 POST；不能沿用每请求只扣一次的额度算法。 |
| latest 最多 5 条；today 归档后清键；完整分钟当年月更 | A27–A29 | S12 用历史补缺，普通指数 latest 上限及 today 的 lt 上限未验证，不外推统一限制。 |
| 量、复权、停牌和基准窗口 | 多源契 §2.4–§2.6；源契 §10.2、§10.7；矩阵 §4.3 | 沪深既定换算不外推 BJ；gbbq 连乘验证未关闭不补因子；分钟标签/单位未知不落库，不新定容差或收益阈值。 |

S03 的离线包络矩阵至少覆盖下列分支，测试须贯穿传输解析、分类、状态持久化与调度，不能只证明分类函数识别成功。

| 输入/限制 | 出处 | 验收观察点 |
|---|---|---|
| HTTP 200 内的顶层 code、error 包络，以及非 JSON 纯文本 101/102 | A12、A13 | 三种载体均保留业务错误；101 停止且不自动次日续跑，102 进入无效证书处理，不被误判为空行情。 |
| HTTP 403、业务码 108、因子缺包 | A14 | 证书健康与模块权益分开；禁止靠重试解决权限，不把缺包归为证券无数据。 |
| 404、422 | A17 | 分别保留资源/年份未覆盖与参数错误；不判坏证书、不进入限流恢复，也不据此断言证券无历史。 |
| 503 与 redis history/cold fallback 文本 | A15、A16；源契 §10.5 | 停机且保留脱敏原因；根因和恢复条件仍未验证，不换域名试探、不删除证券。 |
| 单出口、串行、证书/模块独立有效期与预算交集 | A05–A11；源契 §9.3–§9.4 | 合成并发和过期边界不越过任一预算；独立模块权益未定前不放宽现行拒绝；单连接不冒充公网出口已核验。 |
| 普通统一域名、完整分钟专用域名及重定向/压缩响应 | A18、A19 | 普通端点不回退已停服域名；完整分钟适配显式处理目标域名和解压，重定向及客户端内置重试不能绕开计数与停机。 |
| 本人证书绑定及跨证书回退 | A43；源契 §9.6；快照契 §14.1 | 合成多用户查询不能串读，当前绑定失效时保留缺口，不以其他证书补洞。 |

### 7.6 依赖、并行与已有单交接

关键路径：T-B146b 结论 → T-A157／PR #152 → T-B149（S01，前置 T-B143w）→ T-B148（S02，PR #150）与 T-A156→T-B151 的版本链汇合 → S03 → S05 → S04/S06 → S07–S11 的 P1 子项 → PN-06/08/09 盘后闭环验收。
T-B146c 是 S01/S04 的实测证据支路：可与离线实现并行，但未取得相应证据不能放行 BJ 写库或无界全历史实跑；不得用等待实测阻塞纯离线修复。

| 可并行工作 | 汇合条件 |
|---|---|
| S01 路由离线测试、T-A156 只读统计方案、S03 错误包络契约和合成矩阵 | 优先验收前三件；S02 条件替换须等 T-A156 定稿，S03 不抢改 T-B146/T-B147 的已开范围。 |
| S05 日历离线核对与 S06 主数据/快照桩 | S03 准入契约确定后集成；S04 全历史覆盖结论依赖日历，避免相互循环依赖。 |
| S07 可交易性、S08 财务、S09 公告、S10 资金流、S11 基准行业 | 共用 S03/S05/S06 接口与时点约定；P1 合成证据在 PN-06 汇合，未验证字段继续输出缺口。 |
| S12 分钟与 S13 非日内因子 | 仅在 P1 后排期；S13 日内主题等待 S12，二者共用 S03 配额实现。 |
| 测试与 DS 核对 | T-T81 保持多源契 §7 的合成口径，T-T82 专管重交证书连库；T-T83/84/85 按本节切片补测，DS 只处理公开或虚构材料。 |

T-B146a/b 是既往验证记录，既往授权余额不结转；T-B146c 承接源契 §10.7 第 1–5 项。T-A157 §10.9 已由 `reports/T-A157.md`「编排者裁定」全按推荐结案，不另开同题裁定。
T-B148 按其任务单顺带拒绝「回填批型＋空窗口」，是快照契 §14.4 Q4 的后续实施安排；T-B147 只写明现行 user_reset 清退避语义，不借 S03 修改或自动解除停机。

### 7.7 用户本人批准关口

本节只安排方案、实现与离线验收。下表均为关口，不是计划内默认动作；只读统计先形成可审阅范围，不自动执行后续修正。

| 动作 | 关口与准备材料 |
|---|---|
| 真调麦蕊，含日历、权益、快照、历史、分钟和因子核验 | **按 [threat-model](threat-model.md)「硬红线」两列表审批**；先列端点、次数、目的与停止条件；各步骤均不得借 T-B146c 扩端点或追加次数。 |
| 生产部署 | **按 [threat-model](threat-model.md)「硬红线」两列表审批；本处是否指国内服务器生产部署未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准**；提交版本、迁移、回滚和离线验收结果，CI 绿不等于批准部署。 |
| 删改用户数据，含错后缀库存修正、去重、跨源及同源条件替换 | **需用户本人批准**；先给只读分组计数、逐类差异、审计与回滚方案，不随启动或部署自动修库。 |
| backfill --apply | **按 [threat-model](threat-model.md)「硬红线」两列表审批；本处是否属「`--apply` 续批」未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准**；先提交具体范围、批型预算、覆盖证据和原账本关联，不清空已完成标记伪造新额度。 |
| 恢复出网 | **需用户本人批准**；提交出口与进程核对方案，沿用任务适用授权，不因换域名或修路由默认恢复。 |
| 解除 HALT（文件、数据库或证书相关停机） | **按 [threat-model](threat-model.md)「硬红线」两列表及其 HALT 段审批**；保留原因、累计计数和停止证据；上游宣称次日恢复不等于本地获准续跑。 |
| 通达信真实全量导入 | **已获用户 t1110u 授权，不列为硬红线，仍须走 `upsert_daily_bars` 并过写库门闩**（见 [threat-model](threat-model.md)「硬红线」）；先核对来源清单、摘要、只读挂载和多源契验收（在用户电脑只读挂载通达信目录是否已被 t1110u 覆盖未验证，未证实前挂载仍须用户本人同意）；本节不扩展既往导入授权。 |
| 以用户名义对外发送或共享研究材料 | **需用户本人批准**；保留 A43 本人隔离边界，不把技术可读当分发授权。 |

T-B146c 唯一引用的专项授权：`/workspace/team/rules/TEAM-RULES.md`「11-14 21:53 MST｜用户 t1203s4075 原话」及 `tasks/T-B146c.md`，总计最多 3 次、间隔至少 2 秒，仅覆盖源契 §10.7 第 1–5 项，不写库、不外发行情行；遇 STOP、101、103、429、503 或其他报错立即停。
该授权不保证五项全部验证完成；剩余不确定项继续标未验证，不追加调用，不借用 T-B146a/b 或其他回填授权，不自动解除旧 HALT。此次文档任务不执行真调或库存统计。

### 7.8 验收证据与待裁定

| 验收层 | 必须可观察的证据 |
|---|---|
| 路线覆盖 | 覆盖表 A43 项、B37 项全部有且仅有一个主归属；P1 B01–B12 都进入 §7.4，P2/P3 有后续或暂缓理由。 |
| 前三件 | S01 取得源契 §10.6 测试结果；S02 取得快照契 §14.3 及同源替换新契约对应测试结果；S03 包络、权益、预算、停止和本人隔离合成用例通过。 |
| 库存与版本 | 只读统计按来源/日期/标的分组，报告运行口径和时间、不贴行情；替换前后摘要与旧快照不可变性由合成库验证。未运行统计时不填写估计数量。 |
| 产品闭环 | T-T83 对 PN-06/08/09 验证同输入幂等、晚到留缺口、不同本人证书不串读、旧建议不变、复盘缺基准可见；相关 CI 绿，并分别记录待实测项。 |

以下边界已由编排者裁定（见团队 `reports/T-A158.md` 末节），不重新推翻已定稿结论。

| 已裁定项 | 裁定（对应步骤） |
|---|---|
| 日历主源同步 | 已裁定，按推荐：以 T-A153 为准、指数仅核对，S05/T-A161 承接 §6 第 1 项同步，麦蕊年历不直接换主源。 |
| 同源完成版替换例外 | 已裁定，按推荐：由 T-A156 明确受控例外、审计与失败语义，再由 T-B151 同步契约和测试；定稿前维持原行为（S02）。 |
| 上游自动恢复与本地停机 | 已裁定，按推荐：由 T-A160 区分上游状态和本地执行授权，沿源契 §10.5 与 TEAM-RULES 停止，不自动重试、提速或解除 HALT（S03）。 |
| 权益与限额冲突 | 已裁定，按推荐：由 T-A160 分证书/模块/接口裁定，未知权益保持拒绝；T-B146 先完成既定边界，T-T82 不借此放宽验证（S03/S06）。 |
| 旧码、BJ 单位与历史覆盖 | 已裁定：北交所量单位先用 tdx_local 离线对算至少 20 只北交所股票，单位一致后乘 100 换成股再写库；不自动转码（S01/S04）。 |
| 财务 PIT 与行业历史证据 | 已裁定，按推荐：由 T-A163/T-A165 补首次可见与版本规则，DAT-2 未关闭仍只参考、行业标非时点，不修改策略卡（S08/S11）。 |
