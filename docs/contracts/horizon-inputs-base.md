# Horizon 输入底座契约（T-A192）

## 1. 规格基线与适用范围

本契约裁定 T-B172 的六项阻塞，供 A0/A1 离线实施；不表示实现、真实数据或生产迁移已验收。仓库核对基点为 `ccd3eb2`。
实现以**本契约 + main 上的 T-R78 规格**为准；本契约细化底座，T-A188 的 Q01–Q12 继续约束特征语义及暂缓项，不重开评分、单位或供应商口径。
本次输入为 `.codex-input/T-B172.md`、`.codex-input/T-R78.md`「§T-A188」及 `.codex-input/horizon_inputs_spec.md`；后者是 #205 草稿，当前仓库没有已跟踪的 `docs/strategies/T-R78/` 规格。
#205 定稿须并入 T-A188 裁定引用，逐项指向 Q01–Q12 及共同裁定，修正 horizon API 节号为 §7.4；不得引用尚不存在的 `T-A188-rulings.md` 当作已发布依据。
本契约可先支持 A0/A1 的合成实现；真实特征接入须等待上述规格进入 main，未入 main 的草稿不能单独充当启用基线。

出处简称（均为仓库内文件；引用节号、函数名、表名，不用行号）：
- P＝[plan.md](../plan.md)；N＝[plan-next.md](../plan-next.md)；API＝[api-contract.md](../api-contract.md)。
- C＝[trading-calendar-exrights.md](trading-calendar-exrights.md)；R＝[daily-snapshot-from-bars.md](daily-snapshot-from-bars.md)。
- M＝[multi-source-ingest.md](multi-source-ingest.md)；W＝[daily-bars-source.md](daily-bars-source.md)。
- F＝[mairui-same-source-final-replace.md](mairui-same-source-final-replace.md)；L＝[post-close-synthetic-loop.md](post-close-synthetic-loop.md)。
- D＝`docs/strategies/phase2_daily_dimensions.md`；S＝T-R78 规格（本次仅输入副本）；A188＝输入报告「§T-A188」。下文 `app/` 指 `src/backend/app/`。

统一约束：`as_of` 必须带时区，按瞬时比较，T 为其北京日期；`available_at≤as_of` 且业务生效时间不晚于使用时点。缺即 null，未知不当 0，不猜单位，不用当前主数据补历史。
一轮评估只选一次 d；全部特征及三个分位池固定该 d、本人、证书、日历与来源版本，单键缺数不得自行回退旧日。派生可见时间为全部必要依赖的最大值；已落库派生还不得早于实际产出时间。
TEAM-RULES 第二节原文：「硬红线仍须用户本人批准：真调麦蕊（日K、分钟、单 D）、生产部署、删除用户数据、对外发送、解除 HALT、恢复外网出口、backfill --apply。（通达信真实全量导入已由用户 11-14 t1110u 授权，见本文件「t1110u」条；仍须走 upsert_daily_bars 并过写库门闩，绕开按误放处理。）」（现行口径见 [threat-model](../threat-model.md)「硬红线」两列表）普通已派单登记不需本人重复批准，不将所有真实库 `--apply` 统列为硬红线；既有授权范围不重复批准，BJ 门闩保留。禁止借本单恢复出网、补取或 push。

## 2. 六项裁定

### A0-1 完成证据来源

结论｜`daily_snapshot.daily_bars_ready` 不是逐证券完成证据；当日例行 mairui 路径中只能作为必要批门禁之一。逐证券采用本节的版本化证据判据；无证据不得推断。｜出处｜A188 共同裁定/Q12、R §14、D §2 D 行；`app/marketdata/daily_snapshot.py` 的 `daily_bars_ready`、`_bar_item`；`app.pipeline_runs`。｜验收测试名（待新增）｜`test_a192_finality_requires_visible_symbol_proof`、`test_a192_ready_partial_not_symbol_final`、`test_a192_no_proof_falls_back_or_null`。

设 E(s,t,a) 为在截止 a 可引用的证券 s、交易日 t 的同源定稿证明。E 成立当且仅当以下条件全部满足：
1. 有不可变日线版本，明确 code、trade_date、adj_type=none、source、来源版本摘要与本人/证书范围；该版本已实际持久化，`first_seen_at`、`available_at` 均可证且 ≤a。
2. 有与该版本摘要精确绑定的定稿记录，`is_final=true`，其自身 `available_at≤a`；记录含同源明确的完成声明及可审计回执，能证明该证券该日的数据完成。批成功、接口成功、文件存在、非空 OHLC 均不能代替此声明。
3. 证据来自同一 source/证书/版本，没有未解决的修订冲突；拒绝用旧证据证明新行、用另一证券或另一证书补洞。`tdx_local` 不进入 owned/horizon 日线路径，沿 R §14、M §4；fake 只用于显式合成夹具。
4. mairui 当日例行路径还须有截止 a 前已可见的本人适用例行批就绪回执（ok 或 partial），且该证券无缺行/冲突；回执固定 run_id、运行范围、状态、finished_at、可见时刻与 issues，不能重放时读后来变更的 stats。

例行回执须满足 kind=daily_batch、step=daily_bars.fetch、run_date=T、window_trading_days 缺键或 null，finished_at≤a；无 owner 的全体批还须有该本人/证券属于当时范围的证明。partial 中其他证券失败不阻断已获 E 的证券，partial 本身不生成 E。

`d=T` 的充要条件：日历已覆盖且 T 开市、北京时刻不早于 17:10、E(s,T,as_of) 成立。17:10 是 D §2 的最早使用门禁，**不是**定稿证明；即使到 17:30 或更晚也不能免 E。停牌可有完成的状态证据，但不能据此当有效 K。
否则 d 为 ≤T 且已有 E 的最近开市日（T 未满足上述条件时只选 t<T）；已知休市日取最近完成日。无任何已证日则 d=null，依赖 d 的输入全为 null + gap；日历缺覆盖亦不得按工作日猜 d。
历史 t<T 不要求 t 或 T 的例行批，须有逐证券已证版本；A1 未落地时由注入提供者返回已证明记录，生产默认空提供者，保守退到最近已有证据日；没有则 null，不能直接取“上一根 bar”或机械 T−1。
现状差异：`daily_bars_ready` 接受 ok/partial，按 owner 或无 owner 的批记录选择，且本基点尚未实现 R §14.2 的 window_trading_days 过滤，也不接 as_of；A0 不直接把该布尔值当 PIT 回执。提供者须先滤例行批、再取截止前最新适用批并判状态，失败不得退到旧成功批。
`_bar_item` 的 `first_seen_at=fetched_at`、`is_final=(fetched_at≥FINAL_AFTER)` 及旧快照中的同形字段均标**待迁移、不得供 horizon 认证**。F §2/§6、R §14、L §3 的钟点定义只描述现行写入/快照路径，不足以满足本契约的 E；本单不改旧产物，不放宽或重写其写入规则。
真实供应商完成声明的字段及可核回执来源目前**未验证**；A1b 只能接收验证通过的显式证据，没有则返回缺口，不能发明厂商完成标志或借抓取钟点补证。

### A0-2 17:30 冻结与调用责任

结论｜`collect` 必须接显式 `as_of`，无缺省 now、不自取 now、不内部截到 17:30；冻结由调用方负责。｜出处｜N §1「信号」、A188 Q12；API §7.4；`app/strategy/horizon/inputs.py` 的 `collect`、`app/api/v1/horizon.py` 的 `get_horizon_assessment`。｜验收测试名（待新增）｜`test_a192_collect_explicit_asof_no_clock_or_clamp`、`test_a192_daily_cutoff_http_request_time_replay`。

每日决策调用方传 **T 日 Asia/Shanghai 17:30**，迟到不补跑原决策；HTTP `/horizon-assessments` 由服务端在请求入口捕获一次请求时刻并传入，只公开 security_code，不新增公开 as_of 参数；离线复算传原始 as_of。
明确区分“以原截止复算”与“该时刻已存结果”：后算结果保留真实 computed_at/created_at，不能伪称当时落库。等价时区瞬时必须同结果；缺时区或缺参数直接拒绝。
画像、持仓、成交、状态也受该截止约束；现有 latest_profile、当前 holdings/主数据及 `snapshot_id` 仅哈希 values 的做法不构成历史保证。A0 无版本证据时保留 null，账户版本/FIFO 按 A188 B13；已知缺口：`get_horizon_assessment` 仍返回 `snapshot_id` 函数生成的 values UUID，未履行 API §7.4 的真实快照要求，持久化/复用及本人/证书隔离归正式后继单 T-B177（我方后端），按 L-046 登记，#205 须同步引用 T-B177；实现与验收未验证，本 docs PR 不改后端。

### A0-3 盘中边界

结论｜horizon 的“盘中禁止当日日线”覆盖开市日 **[09:30,15:00)**，含午休；盘前、集合竞价及 15:00 至完成证据成立之间也只能 d<T，且遵守 17:10 最早使用门禁。｜出处｜P §0A.6、§2.13、§6.1 `market_rules.yaml`；`app/aggregates/calendar.py` 的 `market_clock`；A188 共同裁定、D §2；午休纳入 d<T 是本契约对上述约束的明确化。｜验收测试名（待新增）｜`test_a192_session_edges_lunch_close_and_finality`、`test_a188_asof_finality_intraday_close_weekend`。

| 北京时段（开市日） | 交易状态出处与 d 规则 |
| --- | --- |
| 09:15–09:25 | P §2.13 开盘集合竞价；d<T，09:25–09:30 等待阶段同样不得用当日日线 |
| [09:30,11:30)、[13:00,14:57)、[14:57,15:00) | 依次为上午、下午连续竞价及收盘集合竞价；P §2.13 的数值、market_clock 的左闭右开边界；全为 d<T |
| [11:30,13:00) | market_clock 为 lunch_break；不刷新行情不等于日线完成，horizon 仍按盘中 d<T |
| [15:00,17:10)；17:10 以后 E 未成立 | 收市待完成，仍 d<T；15:00、17:10、17:30 均不得单凭钟点放行 |
| 17:10 以后 E 成立 | 恰在证明 available_at 时可引用（含等于）；结合全部条件才 d=T，HTTP 不被内部截时 |

09:15 以前也是 d<T；已知休市与日历缺覆盖须区分，停牌不删交易日。历史特殊交易时段覆盖、真实完成时刻及供应商延迟均未验证，不扩展现有数值来猜测。

### A1-1 表结构与迁移草案

结论｜采用 §3 的两张追加式证据表，承载源/派生版本与逐证券完成证明；复用已有 horizon 快照/评估表，不改共享现值表主键或历史行。｜出处｜A188 Q12/A1；`app/db/tables/market.py` 的 daily_bars、ex_rights_events、factor_values、feature_bars_daily；`app/db/tables/reviews.py` 的 data_snapshots；`app/db/tables/strategy.py` 的 symbol_horizon_assessments；迁移 `0036_tb143_ex_rights_minute_catalog.py`。｜验收测试名（待新增）｜`test_a192_a1a_schema_keys_nullability_indexes`、`test_a192_a1a_append_only_no_history_backfill`。

本地 `src/backend/migrations/versions/` 的唯一 head 为 `0036`（父 `0035`），`paused/0021` 不属活动链；按 §A1-2 拆为两个迁移：`0037`（down_revision=`0036`，be/T-B172b1a，`horizon_input_versions`）与 `0038`（down_revision=`0037`，be/T-B172b1b，`horizon_completion_evidence`），文件名由实现方按既有命名规则定。实施前若 head 前移，重核父节点并改号，不能制造双 head。
**不改 daily_bars 现有写入口**：`upsert_daily_bars`、`daily_bar_write_allowed` 门闩语义保持不变，不另造 INSERT/UPDATE 旁路，不借证据表授权写行情。此基点未找到名为 `daily_bar_write_allowed` 的实现；实际为 `upsert_daily_bars` 调 `_bj_write_unconfirmed`，不得把目标名称当已落地证明（W §10.10–§10.12）。

### A1-2 拆单与规模

结论｜撤销 A1 必须一个 PR 的安排，改为 **A1a＝be/T-B172b1a、b1b（按迁移 0037/0038 拆）；A1b＝be/T-B172b2a、b2b、b2c**（编排者 11-15 裁定），每单独立 PR、净增 ≤800 行，包含迁移/模型/实现/测试及 tests/ci-groups.yaml 登记。｜出处｜A188「后端单草稿」A1 的已有两段估算及 T-B172 阻塞 2；本契约 §3–§5。｜验收测试名（待新增）｜`test_a192_a1a_single_head_empty_upgrade_guarded_downgrade`、`test_a192_a1b_provider_revision_isolation`。

| 单 | 范围与先后 | 验收（均待新增） |
| --- | --- | --- |
| A0（沿用 be/T-B172a） | 显式 as_of、d/窗口、§4 协议及默认空/假提供者；用假提供者测 PIT，不导入 A1 模型。原估算 450–650 行，未验证 | 本节 A0 三项测试；`test_a188_calendar_gap_and_suspension_window` |
| A1a-1（be/T-B172b1a） | 迁移 0037：`horizon_input_versions` 表、模型、约束/索引、不可变性、空库 upgrade/downgrade 与非空拒绝降级；无回填、无生产执行、无外呼。估 400–600 行，未验证；硬上限 ≤800 | A1-1 版本表相关测试及 single_head/upgrade/downgrade 测试 |
| A1a-2（be/T-B172b1b，依赖 b1a） | 迁移 0038：`horizon_completion_evidence` 表、模型、约束/索引及同等迁移验收。估 400–600 行，未验证；硬上限 ≤800 | A1-1 完成证据表相关测试及 single_head/upgrade/downgrade 测试 |
| A1b-1（be/T-B172b2a，依赖 b1a/b1b） | 版本与完成证据登记、校验、依赖链与幂等（register_version/register_completion）。估 422–522 行，未验证；硬上限 ≤800 | 登记幂等、修订链、来源隔离测试 |
| A1b-2（be/T-B172b2b，依赖 b2a） | 版本读取与完成证据提供者（实现 §4 协议），本人/证书/来源隔离。估 352–452 行，未验证；硬上限 ≤800 | provider_revision_isolation；`test_a188_source_revision_and_licence_isolation` |
| A1b-3（be/T-B172b2c，依赖 b2b） | `read_adjustment_factors` 权息可见性适配及向 prepare 的参数转换；仅接已有可证材料，无新采集器、无真实 gbbq 连乘启用，缺因子不补 1。估 292–372 行，未验证；硬上限 ≤800 | §A1-3 测试 |

若估算无法满足，实施前按边界另拆并重新派单，不压缩格式凑行数。两单合计可超过 800，不能合成一个超限 PR；A1b 不包含 B/C 特征算法、FIFO、分位池算法或 T-B177 承接的 C2 快照持久化/复用服务。拆分依据为 reports/T-A192.md 末节的估算（A1b 合计 852–1062 行，未验证）；顺序 A0 → b1a → b1b → b2a → b2b → b2c。

### A1-3 PN-03 权息可见性接口

结论｜已有要求在 C §4.1/§4.2、§11 Q3/Q5、§10 T-B162；已有消费函数为 `features.pipeline.prepare(..., as_of, factors, ...)`，尚无可直接复用的权息可见版本提供者。本契约 §4 定义接口，**归 A1b 实装**，与 PN-03 共用，不再等待一个未定义的 PN-03 前置接口。｜出处｜C 上述各节；M §2.5/§3.4；`market.ex_rights_events`、`app/features/pipeline.py` 的 `prepare`/`factor`；L §4/§11 Q3。｜验收测试名（待新增）｜`test_a192_pn03_unknown_visibility_and_single_snapshot`、`test_a188_qfq_future_event_and_anchor`。

明确采纳 C §11 Q3 的证据定义：事件版本首次进入指定快照且可供计算引用的实际时刻为 available_at，必须有持久化回执；registered_at 等价性仍未验证，不可自动复制。语义已定不代表旧数据已可补齐。
qfq@as_of 只用 `date≤T`、`available_at≤as_of` 且所依赖事件也可见、已生效的因子，价格 `raw(t)×A(t)/A(T)`；每次只用一个明确 snapshot_sha256，禁未来事件、最新展示锚及混锚拼接。
累计因子可按 prepare 取不晚于目标日的最近有效观测，不要求每天一条；覆盖/修订/因子未知时不得靠旧观测掩盖未知事件，缺因子不补 1，返回 `adjust_factor_missing:<date>`。真实 gbbq 连乘式仍“未验证，默认不生效”。

## 3. A1a 存储明细（拟新增，尚未实施）

仅新增下列两张普通 app 表，不建 hypertable。类型沿 `app/db/base.py`：UUID、text、date、timestamptz、jsonb；时间落 UTC，业务日期以北京换算。以下 NN＝NOT NULL，?＝可空；所有可空列无非空默认值，未知不当可见。
共享版本表承载有限的六类输入，payload 必须按下表验证，不允许任意 JSON 绕过证据要求；不会据此自动实现六类生产算法。

### 3.1 app.horizon_input_versions

| 列（完整清单） | 类型/可空性、语义 |
| --- | --- |
| id；user_id；licence_id | UUID NN 主键；UUID NN 本人外键 app.users.id；UUID ? 证书标识（不存证书内容、不以删除证书把历史改为公共数据） |
| kind；source；scope | text NN；kind 限 calendar/daily_bar/vendor_factor/ex_rights/adjust_factor/feature，scope 限 per_licence/public/synthetic；source 为已知源名 |
| code；data_date；source_key | text ?（仅 calendar 可空）；date NN 业务日；text NN 源内逻辑键，见 payload 表 |
| source_version；version_hash；payload | text NN 上游版本/材料摘要；text NN 64 位小写 sha256；jsonb NN 原值及证据包 |
| first_seen_at；available_at；computed_at | timestamptz ? 实际首次可见、可引用、实际产出；不可由事件日或 fetched_at 自动生成，派生种类 computed_at 必填 |
| dependency_ids；transform_version | UUID[] NN 默认空，仅指向本表已存版本；text NN 转换版本（原始可用 identity-v1），不能省略版本归属 |
| supersedes_id；recorded_at | UUID ? 自表外键，指同逻辑键被修订版本；timestamptz NN 默认 now()，仅记录登记时刻，不充当历史可见证据 |

主键 id；版本键/唯一索引 `(user_id,licence_id,kind,source,code,data_date,source_key,version_hash)`，采用 NULLS NOT DISTINCT，避免公共源空证书重复。version_hash 覆盖身份、源版本、payload、可见时点、转换、依赖与 supersedes_id，不只哈希数值。
读取索引 `(user_id,licence_id,kind,code,data_date,available_at)`；另建 supersedes_id 索引。CHECK：per_licence 时 licence_id 非空，其他 scope 时为空；sha 格式；available_at 非空须 first_seen_at 非空且不早于它；派生 available_at 不早于 computed_at。
kind 与 source 出处（T-A192 补，编排者 11-15 裁定单 T-B172b1a 第 4、6 条；出处给齐前 b1a 不加 kind/source CHECK，服务层白名单校验，代码注释标「未验证」）：

| kind（原始/派生） | source 允许值 | 出处 |
| --- | --- | --- |
| calendar（原始） | `merged_calendar`（DS `sessions.merged_calendar` 合并结果）；合成夹具 `fake` | trading-calendar-exrights.md §2 主源行、Q4（合成沿用 fake）；源名作为 source 值为本契约约定，未验证 |
| daily_bar（原始） | `mairui`；合成夹具 `fake`；`tdx_local` 不得登记 | `marketdata/daily_bars._ALLOWED_SOURCES`；multi-source-ingest.md §1 源清单；本契约 §2 A0-1 第 3 条（tdx_local 不进 horizon） |
| ex_rights（原始） | `tdx_gbbq`（public）、`mairui_jnfh`（per_licence）；合成夹具 `fake` | multi-source-ingest.md §3.4；S2 麦蕊补篇 §2 |
| vendor_factor（原始） | 未验证：`market.factor_values` 无 source 列，只有 calc_version；源名待 S §3.10/T-R78 horizon_vendor 定稿 | reports/T-R78.md horizon_vendor 节；在出处前 b2a 拒绝登记该 kind |
| adjust_factor（派生） | 派生不取外部源名，固定为算法标识 `derived`，来源由 dependency_ids 指向 ex_rights 与参考价版本 | 本契约 §3.1 payload 表 adjust_factor 行、§A1-3；`derived` 取值为本契约约定，未验证 |
| feature（派生） | 同上 `derived`；仅唯一 features pipeline 产出 | 本契约 §3.1 payload 表 feature 行；`derived` 取值同上未验证 |

派生 kind 清单＝adjust_factor、feature（computed_at 必填、available_at 按依赖取 max）；六类划分本身来自 A188 Q12/A1 的输入清单与本契约 §3.1，不另有外部出处。scope 与 source 搭配：`fake` 只配 synthetic，`mairui` 与 `mairui_jnfh` 只配 per_licence，`tdx_gbbq` 权息配 public。派生范围随依赖。

服务验证 dependency_ids 全部存在、无环、同本人/合法来源范围；supersedes 仅同逻辑键，不跨证书。
麦蕊权息仅用于同一用户自己的证照材料（当前单用户 `boliu`）。读写共用证照、稳定源键、规范包摘要与原件回执校验。
日报可显式读取双源零事件证明。证明须绑定唯一同证最终未复权锚点、逐日全 1 和对应来源的完整观察及裁决；通用 P4 和正式重跑闸门继续报告缺口。
麦蕊派生须有截点前独立读到已提交版本所写的身份绑定凭据，才能参与日报选头。未发布中间版本可用于追溯祖先，合格分叉拒冻。
日报构建在 `known_events` 固定本次证照、截点、候选头 ID 和选定批次凭据，冻证回读仍核现役证照。派生 available_at=max(必要依赖可见时刻、实际 computed_at)，任一依赖未知则整体未知，不跳过 null 取 max。

| kind / source_key | payload 必需内容及条件可空性 |
| --- | --- |
| calendar / merged_calendar | data_date 的 is_open（bool 非空）、覆盖范围、主源版本/sha、重叠核对证据；缺自然日不能形成完整窗口 |
| daily_bar / none | open/high/low/close/pre_close/volume/amount（十进制字符串或 null）、is_suspended（bool 或 null）、原始字段/单位、标准单位、fetched_at（可空）、原表键/摘要、持久化回执；单位未知则原值留存但不可作为已归一输入 |
| vendor_factor / factor_id | factor_id、raw_value/value（十进制字符串或 null）、raw_unit/unit（可空）、窗口与披露/修订证据、原 calc_version；缺单位/PIT/窗口任一项即不输出主值 |
| ex_rights / snapshot_sha256 | code/ex_date、cash_per_share/rights_price/bonus_ratio/rights_ratio（十进制字符串）、snapshot_sha256、事件版本与首次可引用回执；旧 registered_at 只作旁证，未知时点保持 null |
| adjust_factor / 累计因子系列标识 | date/value（正十进制字符串）、snapshot_sha256、事件及参考价 dependency_ids、已验证算法版本、覆盖/完整性证据；纯合成明确 synthetic，不把空事件集合自动解释为因子 1 |
| feature / feature_set_version | values（缺值为 null）、units/raw_values/transforms、window、qfq_anchor=T、全部依赖与完成证据 ID、日历/因子/截面版本、评估 as_of/d；仅唯一 features pipeline 产出，不复制另一套算法 |

payload 的依赖/证据引用均须绑定版本摘要；没有的可选业务值显式 null，不能把必需字段省略当成功。三个分位的原值、ratio、完整成员及池版本由 C1/C2 固化到快照并引用，A1b 不计算分位。

### 3.2 app.horizon_completion_evidence

| 列（完整清单） | 类型/可空性、语义 |
| --- | --- |
| id；bar_version_id | UUID NN 主键；UUID NN 外键 horizon_input_versions.id，必须指 daily_bar；本人/证书/证券/日期从该版本继承 |
| pipeline_run_id | UUID ? 外键 app.pipeline_runs.id；当日 mairui 例行路径必填，历史证据可空；关联本身不证明 ready |
| is_final；available_at | bool ?（未知为 null）；timestamptz ? 该证明首次可引用时刻；is_final=true 必须 available_at 非空 |
| proof_kind；proof_hash；proof | text NN（source_final_receipt 或 synthetic）；text NN 64 位小写 sha256；jsonb NN 不可变证明正文 |
| recorded_at | timestamptz NN 默认 now()，仅登记时刻 |

版本键/唯一约束 `(bar_version_id,proof_hash)`；读取索引 `(bar_version_id,available_at)`、pipeline_run_id 索引；CHECK sha 格式及 true 必须有可见时点。proof_hash 覆盖证明全文、is_final、available_at 与关联版本。
proof 必含同源完成声明、证券/日期/来源/证书/版本摘要、原始回执摘要及持久化证据；例行批另固化 A0-1 第 4 项各字段。验证器校验与 bar 完全一致；synthetic 只能绑定 synthetic 版本。
证据与 bar 两边均通过 PIT 才 E 成立。多条证明矛盾且无法确定修订关系时返回 gap，不按数据库 ID 或任意排序挑一条；未知后来被证明时追加新证明，旧证明不改写。

### 3.3 不可变性、回填与既有表

两表拒绝 UPDATE，A1a 以触发器落实；重试按版本键 DO NOTHING 后比较全包，相同幂等，不同内容冲突即拒绝。保留删除用户数据的既有受控清理权限，不用不可变性绕过隐私删除；本单不执行删除。
迁移只建空表，**不批量回填历史**；旧 daily_bars/factor_values/feature_bars_daily 无版本或归属证明的不提升为 PIT 数据。首次登记仅可证明当前观察，不把旧 fetched_at、registered_at 或日期零点倒填为首次可见。
新写版本的实际持久化/可引用回执才能确立 available_at；事务未提交或回滚不发布完成证明。登记可晚于原始材料可见时刻，但只有原先已保存的不可变回执能证明历史可见，不能事后生成早时刻。
修订必须追加并留旧值；无法恢复的替换前版本留 gap，不能声称现值表能恢复历史。A1b 只登记已经保存的版本材料，不为“补证”修改 upsert 或打开同源替换。
`market.daily_bars`、`ex_rights_events`、`factor_values`、`feature_bars_daily`、`trading_calendar`、`app.pipeline_runs` **均零列变更**，其旧主键/索引/可空性及写行为保留；新表是 horizon 严格读取的版本层，不是新的行情写入口。
`app.data_snapshots`、`app.symbol_horizon_assessments` 同样零列变更。前者已有 purpose=horizon、user_id/licence_id、items/hash/created_at；后者已有 snapshot_id、classifier_version_id、evidence 等，不能重复迁移 purpose 枚举；API §7.4 要求的真实快照及评估落库缺口由 T-B177 承接，未验证。
C2 的新 items 包须含 schema_version、as_of、T、d（可空）、来源/证据/特征/日历/截面版本与缺口；hash/复用键含本人、证书、时点、分类器/转换版本，不能仅 values UUID。同一包复用，变更另存，旧 assessment/snapshot 不回写。T-B177 须验收返回的 snapshot_id 在 data_snapshots 真实存在、评估关联该快照、本人/证书隔离及同一输入重复请求复用；持久化与复用验收未验证。
仅隔离空库可验 upgrade/downgrade；两表有数据时 downgrade 必须拒绝，不以 DROP TABLE 抹历史。生产迁移按 §1 的生产部署批准关口执行；普通已派单的历史材料登记不需本人重复批准，既有授权及 upsert_daily_bars、BJ 门闩仍按 §1 执行。

### 3.4 payload 与 proof 键名表（T-A202）

采纳下列键名及类型/可空约定；借名不代表已有 schema 或真实证据已验证，§3.1/§3.2 已明确的键继续适用。出处中的 A0 模块为草案，horizon.py 为 §3.1/§3.2 拟增列，均未验证；现有实现的借名不证明新包语义。
无出处的六项由架构师命名证据槽，均为必需的非空 JSON 对象，内部结构「未验证」；`raw_units` 是值可为 null 的映射。b2a 对这些槽只校验键存在且为非空对象，缺键、null 或空对象一律拒绝登记，不得视为成功；fake 源测试可用合成对象。
`dependency_ids`、`transform_version` 复用外层字段；payload 如重复引用须与外层一致。依赖、证据及截面引用须绑定版本摘要，`evidence_ids` 须解析到持久化完成证据，不能使用响应内 e1/e2。

**calendar（payload）**

| 项 | 键名 | 类型/可空 | 出处 |
| --- | --- | --- | --- |
| 覆盖范围起点 | `coverage_start` | date 字符串，必填非空 | `src/backend/app/reference_files.py:CalendarReference.coverage_start` |
| 覆盖范围终点 | `coverage_end` | date 字符串，必填非空 | `src/backend/app/reference_files.py:CalendarReference.coverage_end` |
| 主源版本 | `source_version` | string，必填非空 | `app.features.horizon_sources:SourceVersion.source_version`（A0 草案，未验证）；`src/backend/app/db/tables/horizon.py:horizon_input_versions.source_version`（§3.1 拟增列，未验证） |
| 主源 sha | `sha256` | 64 位小写 hex string，必填非空 | `src/backend/app/master/mairui_snapshot.py:apply_delivery/sha256`；`src/backend/app/master/mairui_snapshot.py:apply_delivery/stats.sha256` |
| 重叠核对证据 | `overlap_check` | 非空 JSON 对象，必填；内部结构未验证 | 架构师裁定（未验证，无实现出处） |

**daily_bar（payload）**

| 项 | 键名 | 类型/可空 | 出处 |
| --- | --- | --- | --- |
| 原始字段 | `raw_fields` | 非空 JSON 对象，必填；内部结构未验证 | 架构师裁定（未验证，无实现出处） |
| 原始单位 | `raw_units` | 非空 JSON 对象，必填；内部结构未验证；映射值可为 null | 架构师裁定（未验证，无实现出处） |
| 标准价格单位 | `price_unit` | string 或 null；可用归一输入须非空 | `src/backend/app/features/pipeline.py:prepare/price_unit`；`src/backend/app/marketdata/daily_snapshot.py:_instrument/price_unit` |
| 标准成交量单位 | `volume_unit` | string 或 null；可用归一输入须非空 | `src/backend/app/features/pipeline.py:prepare/volume_unit`；`src/backend/app/marketdata/daily_snapshot.py:_instrument/volume_unit` |
| 标准成交额单位 | `amount_unit` | string 或 null；可用归一输入须非空 | `src/backend/app/features/pipeline.py:prepare/amount_unit`；`src/backend/app/marketdata/daily_snapshot.py:_instrument/amount_unit` |
| 原表主键 | `code`、`trade_date`、`adj_type` | 三个 string，必填非空；trade_date 为 date 字符串 | `src/backend/app/db/tables/market.py:daily_bars.code`；`src/backend/app/db/tables/market.py:daily_bars.trade_date`；`src/backend/app/db/tables/market.py:daily_bars.adj_type`；`src/backend/app/db/tables/market.py:daily_bars/PrimaryKeyConstraint` |
| 原表来源/证书旁证 | `source`、`source_licence_id` | string / UUID string 或 null；两项原列均可空 | `src/backend/app/db/tables/market.py:daily_bars.source`；`src/backend/app/db/tables/market.py:daily_bars.source_licence_id` |
| 原表抓取旁证 | `fetched_at` | payload 为带时区时间字符串或 null（沿 §3.1）；原列非空 | `src/backend/app/db/tables/market.py:daily_bars.fetched_at` 调用 `_now`，由该函数设置 `nullable=False, default_now=True` |
| 原表材料摘要 | `hash` | string，必填非空；覆盖字段集合未验证，算法/覆盖范围/序列化/验收由 T-B179 承接（tasks/T-B179.md）。参考价的材料来源与版本绑定见 §3.5。 | 仅借名：`src/backend/app/db/tables/reviews.py:data_snapshots.items`；`src/backend/app/db/tables/reviews.py:data_snapshots.hash`；两列不能证明原材料 hash 规范 |
| 持久化回执 | `persisted_receipt` | string，已可引用版本必填非空 | `app.features.horizon_sources:SourceVersion.persisted_receipt`（A0 草案，未验证）；`app.features.horizon_sources:permitted/persisted_receipt`（A0 草案，未验证） |

这里区分原列形状与证据包约定：§3.1 的 payload.fetched_at 未知仍可 null，不改变 `market.daily_bars.fetched_at` 的 NOT NULL；原列默认 now() 不证明历史首次可见，不改库。`daily_bar.hash` 的覆盖字段集合无法从上述容器列及当前日线实现确认，延期由 T-B179 承接（tasks/T-B179.md），不能以任意非空字符串宣称材料校验完成。本次仅在仓库外提供 `/workspace/team/reports/T-A202-T-B179-draft.md` 供编排者建单，正式 tasks 文件尚未建立，承接及实现验收仍未完成；该缺口不由下文的 version_hash/proof_hash 规则代替。

**vendor_factor（仅作后续命名，b2a 拒绝登记）**

| 项 | 键名 | 类型/可空 | 出处 |
| --- | --- | --- | --- |
| 窗口 | `window` | date 字符串二元组的 JSON 数组；建议必填非空 | `src/backend/app/marketdata/daily_bars.py:HistoryConfirmation.window` |
| 披露时点旁证 | `available_from`、`first_seen_at` | 带时区时间字符串或 null | `src/backend/app/db/tables/market.py:factor_values.available_from`；`src/backend/app/db/tables/market.py:factor_values.first_seen_at` |
| 披露/修订原始证据 | `disclosure_evidence` | 非空 JSON 对象，必填；内部结构未验证 | 架构师裁定（未验证，无实现出处） |
| 原计算版本与显式修订关联 | `calc_version`、`supersedes_id` | string 或 null；UUID string 或 null | `src/backend/app/db/tables/market.py:factor_values.calc_version`；`src/backend/app/db/tables/horizon.py:horizon_input_versions.supersedes_id`（§3.1 拟增列，未验证） |

**ex_rights（payload）**

| 项 | 键名 | 类型/可空 | 出处 |
| --- | --- | --- | --- |
| 事件版本材料 | `snapshot_sha256` | 64 位小写 hex string，必填非空 | `src/backend/app/db/tables/market.py:ex_rights_events.snapshot_sha256`；`src/backend/app/db/tables/market.py:ex_rights_events/PrimaryKeyConstraint` |
| 事件版本封装 | `source_version`、`version_hash` | string / 64 位小写 hex string，必填非空 | `src/backend/app/db/tables/horizon.py:horizon_input_versions.source_version`（§3.1 拟增列，未验证）；`src/backend/app/db/tables/horizon.py:horizon_input_versions.version_hash`（§3.1 拟增列，未验证） |
| 首次可引用回执 | `persisted_receipt` | string，available_at 非空时必填非空 | `app.features.horizon_sources:SourceVersion.persisted_receipt`（A0 草案，未验证） |

**adjust_factor（payload）**

| 项 | 键名 | 类型/可空 | 出处 |
| --- | --- | --- | --- |
| 已验证算法版本 | `transform_version` | string，必填非空 | `src/backend/app/db/tables/horizon.py:horizon_input_versions.transform_version`（§3.1 拟增列，未验证）；`app.features.horizon_sources:SourceVersion.transform_version`（A0 草案，未验证） |
| 算法已验证的审计证据 | `algo_audit` | 非空 JSON 对象，必填；内部结构未验证 | 架构师裁定（未验证，无实现出处） |
| 覆盖范围 | `coverage_start`、`coverage_end` | date 字符串，建议必填非空 | `src/backend/app/reference_files.py:CalendarReference.coverage_start`；`src/backend/app/reference_files.py:CalendarReference.coverage_end` |
| 覆盖日期与缺口 | `trade_dates`、`issues` | date 字符串数组 / string 数组；建议键必需、数组非 null、允许 [] | `src/backend/app/ingest/gbbq.py:compute_adjust_factors/trade_dates`；`src/backend/app/ingest/gbbq.py:AdjustFactorsResult.issues` |
| 完整性证据 | `integrity_audit` | 非空 JSON 对象，必填；内部结构未验证 | 架构师裁定（未验证，无实现出处） |
| 累计因子序列 | `factors` | 必填 JSON 数组，元素为 `{date, value}`，date 为日期字符串，value 为正十进制字符串；按 date 升序且不重复；允许 []，表示无因子，不得解释为 1 | G-DOC-1129b 补，架构师命名，未验证；值类型沿 §2 A1-3 与 §3.1 |
| 权息快照哈希 | `snapshot_sha256` | 必填非空，64 位小写 hex 字符串；一次计算只用一个快照，其哈希须与依赖的 ex_rights 版本 payload 中的 `snapshot_sha256` 一致 | G-DOC-1129b 补，架构师命名，未验证；类型沿本节 ex_rights 表，单快照沿 §2 A1-3 |

**feature（payload）**

| 项 | 键名 | 类型/可空 | 出处 |
| --- | --- | --- | --- |
| 全部依赖版本 ID（含日历/因子） | `dependency_ids` | UUID string 数组；键必需、数组非 null，允许有真实语义的 []；合并为一个集合，按依赖 kind 解析，含必要日历引用及需要复权时的因子引用 | `src/backend/app/db/tables/horizon.py:horizon_input_versions.dependency_ids`（§3.1 拟增列，未验证）；`app.features.horizon_sources:SourceVersion.dependency_ids`（A0 草案，未验证） |
| 完成证据 ID | `evidence_ids` | 建议 UUID string 数组，必填非空 | `src/backend/app/features/evaluation.py:RuleEvaluator.evaluate/evidence_ids`；`src/backend/app/db/tables/horizon.py:horizon_completion_evidence.id`（§3.2 拟增列，未验证） |
| 截面版本引用 | `snapshot_id`、`hash` | UUID string / string，使用截面时必填非空 | `src/backend/app/db/tables/reviews.py:review_versions.snapshot_id`；`src/backend/app/db/tables/reviews.py:data_snapshots.hash` |
| 管线版本 | `feature_set_version` | string，必填非空 | `src/backend/app/features/pipeline.py:prepare/feature_set_version`；`src/backend/app/db/tables/market.py:feature_bars_daily.feature_set_version` |

**proof（§3.2，例行批字段位于 `batches[]`）**

| 项 | 键名 | 类型/可空 | 出处 |
| --- | --- | --- | --- |
| 同源完成声明 | `source_final_receipt` | string；可用于 E 的证明必填非空 | `app.features.horizon_sources:CompletionProof.source_final_receipt`（A0 草案，未验证） |
| 证券 | `code` | string，必填非空 | `app.features.horizon_sources:DailyBarVersion.code`（A0 草案，未验证）；`src/backend/app/db/tables/market.py:daily_bars.code` |
| 日期 | `trade_date` | date 字符串，必填非空 | `app.features.horizon_sources:DailyBarVersion.trade_date`（A0 草案，未验证）；`src/backend/app/db/tables/market.py:daily_bars.trade_date` |
| 来源 | `source` | string，必填非空 | `app.features.horizon_sources:SourceVersion.source`（A0 草案，未验证）；`src/backend/app/db/tables/market.py:daily_bars.source` |
| 证书 | `licence_id` | UUID string 或 null | `app.features.horizon_sources:SourceVersion.licence_id`（A0 草案，未验证）；`src/backend/app/db/tables/horizon.py:horizon_input_versions.licence_id`（§3.1 拟增列，未验证） |
| 本人范围 | `user_id` | UUID string，必填非空 | `app.features.horizon_sources:SourceVersion.user_id`（A0 草案，未验证） |
| 版本摘要 | `version_hash` | 64 位小写 hex string，必填非空 | `app.features.horizon_sources:SourceVersion.version_hash`（A0 草案，未验证）；`src/backend/app/db/tables/horizon.py:horizon_input_versions.version_hash`（§3.1 拟增列，未验证） |
| 源版本标识 | `source_version` | string，必填非空 | `app.features.horizon_sources:SourceVersion.source_version`（A0 草案，未验证） |
| 原始回执摘要 | `sha256` | 64 位小写 hex string，建议必填非空 | `src/backend/app/master/mairui_snapshot.py:apply_delivery/sha256`；`src/backend/app/master/mairui_snapshot.py:apply_delivery/stats.sha256` |
| 持久化证据 | `persisted_receipt` | string；可用于 E 的证明必填非空 | `app.features.horizon_sources:SourceVersion.persisted_receipt`（A0 草案，未验证）；`app.features.horizon_sources:permitted/persisted_receipt`（A0 草案，未验证） |
| 例行批回执集合 | `batches` | object 数组；当日 mairui 路径必需 | `app.features.horizon_sources:BasisEvidence.batches`（A0 草案，未验证） |
| 例行批：run_id | `run_id` | UUID string，当日例行路径必填非空 | `app.features.horizon_sources:BatchReceipt.run_id`（A0 草案，未验证）；`src/backend/app/db/tables/horizon.py:horizon_completion_evidence.pipeline_run_id`（§3.2 拟增列，未验证） |
| 例行批：运行范围（本人） | `owner_id` | UUID string 或 null | `app.features.horizon_sources:BatchReceipt.owner_id`（A0 草案，未验证） |
| 例行批：运行范围（证书） | `licence_id` | UUID string 或 null | `app.features.horizon_sources:BatchReceipt.licence_id`（A0 草案，未验证） |
| 例行批：运行范围（成员） | `members` | [UUID string, code string] 数组，必填；全体批须包含本人/该证券 | `app.features.horizon_sources:BatchReceipt.members`（A0 草案，未验证） |
| 例行批：状态 | `status` | enum string，必填非空 | `app.features.horizon_sources:BatchReceipt.status`（A0 草案，未验证）；`src/backend/app/db/tables/realtime.py:pipeline_runs.status`；`src/backend/app/db/tables/realtime.py:pipeline_runs/status` |
| 例行批：完成时刻 | `finished_at` | 带时区时间字符串，必填非空 | `app.features.horizon_sources:BatchReceipt.finished_at`（A0 草案，未验证）；`src/backend/app/db/tables/realtime.py:pipeline_runs.finished_at` |
| 例行批：可见时刻 | `available_at` | 带时区时间字符串，必填非空 | `app.features.horizon_sources:BatchReceipt.available_at`（A0 草案，未验证） |
| 例行批：issues | `issues` | string 数组；键必需、数组非 null，无问题时为 [] | `app.features.horizon_sources:BatchReceipt.issues`（A0 草案，未验证）；`src/backend/app/marketdata/daily_bars.py:_empty_stats/issues` |
| 例行批：kind | `kind` | enum string，必填非空 | `app.features.horizon_sources:BatchReceipt.kind`（A0 草案，未验证）；`src/backend/app/db/tables/realtime.py:pipeline_runs.kind` |
| 例行批：step | `step` | string，必填非空 | `app.features.horizon_sources:BatchReceipt.step`（A0 草案，未验证）；`src/backend/app/db/tables/realtime.py:pipeline_runs.step` |
| 例行批：run_date | `run_date` | date 字符串，必填非空 | `app.features.horizon_sources:BatchReceipt.run_date`（A0 草案，未验证）；`src/backend/app/db/tables/realtime.py:pipeline_runs.run_date` |
| 例行批：window_trading_days | `window_trading_days` | int 或 null；例行批只允许缺键或 null | `app.features.horizon_sources:BatchReceipt.window_trading_days`（A0 草案，未验证）；`src/backend/app/marketdata/daily_bars.py:_empty_stats/window_trading_days` |

登记门禁：版本 payload／完成证明 proof 在 `available_at` 非空时必须带 `persisted_receipt`（非空字符串，沿用 A0 已有字段，不另起新键），空字符串不算。`available_at` 为空则该版本不可被评估读取，完成证明同样不能用于 E。
哈希裁定：`version_hash`／`proof_hash` 采用独立命名的 **horizon-hash-v1**（本契约规则，实现未验证），覆盖范围仍为 §3.1/§3.2 规定的全部成分。仅借用 origin/main 的 `src/backend/app/strategy/horizon/inputs.py:snapshot_id` 中 `json.dumps` 的 `sort_keys=True`、`ensure_ascii=False`、`separators=(",", ":")` 三项设置。main 另用 `default=str` 后生成 UUIDv5，不先归一 UTC ISO；本规则不沿用其包结构或 `default=str`。
本规则递归归一：非 null 的 UUID 值及声明为 UUID 的字段转为小写带连字符标准字符串；非 null 的 datetime 值及声明为时间的字段须有时区，转 UTC 后按 `isoformat(timespec="microseconds")` 输出并将末尾 `+00:00` 换为 `Z`，固定六位小数，无时区时间拒绝；date 转 `YYYY-MM-DD`；十进制值沿 §3.1 使用十进制字符串；其余 JSON 字符串及 null 保持原值，数组保持顺序。归一后的对象以以上三项设置及 `allow_nan=False` 序列化，不设 `default`，不支持的类型拒绝；这些新增归一及参数要求均为本契约裁定（实现未验证）。对所得文本直接 UTF-8 编码（无 BOM、无尾换行），取 `hashlib.sha256(...).hexdigest()`，结果为 **64 位小写十六进制 sha256**，不是 UUIDv5。

序列化固定向量（仅验证 horizon-hash-v1 字节规则，不是完整登记包；已用 Python 实算）：输入为 `{"id": UUID("ABCDEFAB-CDEF-4ABC-8DEF-ABCDEFABCDEF"), "t": datetime.fromisoformat("2026-01-02T11:04:05+08:00"), "note": "中文", "missing": None}`。归一并 dumps 后的 UTF-8 文本如下（不含代码块换行）：

```json
{"id":"abcdefab-cdef-4abc-8def-abcdefabcdef","missing":null,"note":"中文","t":"2026-01-02T03:04:05.000000Z"}
```

输出 sha256：`54fd26faaf78fedda4ae870c58c2facdba6f03cd556c79fb954bd2f00461b125`。
`read_versions` 归 b2b；b2a 只做 `register_version`／`register_completion`。真实同源完成声明、原始回执及历史可见性仍「未验证」；非空证据槽或合成测试通过不代表真实材料已验证。

**验收（b2a 实施时须完成）**

- 每个必需键均有缺失拒绝用例；每个要求非空的键均有空值拒绝用例，显式可空及允许空数组按表保留；六个证据槽逐项覆盖缺键、null、空对象与 fake 合成对象。
- `available_at` 非空而 `persisted_receipt` 缺失、null 或空字符串均拒绝登记；`available_at` 为空不可被评估读取。
- horizon-hash-v1 校验上述固定向量、键顺序稳定、同一瞬时不同时区输入同摘要、无时区时间拒绝及 §3.1/§3.2 任一受覆盖成分变化会改变摘要；完整 version_hash/proof_hash 登记包向量由 b2a 实施补齐，未验证。
- 原材料 hash 的字段清单、序列化与固定向量及逐字段变更/缺失/摘要不符拒绝验收由 T-B179 承接（tasks/T-B179.md）；正式建单和实现完成前仍标未验证，不以本节序列化示例冒充材料 hash 验收。
- 不新增 kind/source CHECK；覆盖 vendor_factor 拒绝登记、b2a/b2b 职责边界，真实同源完成声明仍标未验证。

### 3.5 参考价材料摘要与权威原价版本（G-DOC-refpx-材料）

1. **共同材料摘要。** 将权威原价版本冻结的原价材料按 T-B179 规则计算摘要，存入该 `kind=daily_bar` 版本的 `payload.hash`。整包 `version_hash`、§3.1 的 `source_version`、`proof_hash`、`ex_rights` 的 `payload.snapshot_sha256` 和 `data_snapshots.hash` 均不得充当共同材料摘要，horizon-hash-v1 也不能代替本条核对。`market.daily_bars` 无摘要列及 `payload` 列，本单不新增列、不改 `upsert_daily_bars`。事后补入与原表材料无关或无法按同一规则从冻结材料重算的摘要，不能通过真实事件核对。
2. **规范化规则。** 字段集合仍未验证。覆盖及排除字段、序列化、算法、64 位小写 hex 格式、固定向量，以及缺键、格式非法或重算不符即拒绝，均由 T-B179 定稿并实现验收。T-B179 落地前，缺 `payload.hash`、格式非法或无法按该规则从该版本的冻结材料重算对上，一律视为对不上。禁止以任意非空字符串或「整包 `version_hash` 加收盘价相等」替代材料摘要核对。
3. **权威原价版本。** 事件前一交易日的参考价以 `app.horizon_input_versions` 中已登记的那条 `kind=daily_bar` 依赖为准。该行须同时满足 `payload.adj_type="none"` 且 `source_key="none"`、`payload.trade_date=data_date=事件前一交易日`、`available_at` 非空。来源限 `mairui`（scope `per_licence`）或合成 `fake`（scope `synthetic`），`tdx_local` 不得作为参考依赖。登记时，`payload` 中冻结的原价材料必须抄自当时绑定的 `market.daily_bars` 行（同一 `code`、`trade_date`、`adj_type=none`），且 `payload.hash` 必须等于按 T-B179 对该行冻结材料重算的摘要。原表主键行可被对账替换，替换不影响已登记版本。主线生产登记路径未找到，接线状态未验证。接线须遵守本条，禁止先登记缺摘要的正式参考版本再补。
4. **事件与参考依赖绑定。** 沿 `_check_materials` 的 `bisect_left` 口径，对每个事件从因子 `payload.trade_dates` 中选严格早于 `ex_date` 的最后一个日期。`dependency_ids` 必须有且仅有一条 `kind=daily_bar` 且 `data_date` 等于该日的依赖，沿 `_raw_closes` 拒绝同日重复。该依赖的 `id` 即权威原价版本 ID。参考收盘沿 `_raw_closes` 取该行 `payload.close`，A1b 的 `compute_adjust_factors` 数值口径不变。事件与参考价同时可见的时刻沿 `_check_materials` 取两行 `available_at` 的最大值，仍须满足 §6 的历史时点核验。正式预跑脚本与正式取证必须按绑定 ID 读取版本并按 T-B179 重算核对其 `payload.hash`。找不到依赖、缺摘要或核对失败均挡住窗口。

**主线现状。** `app.features.horizon_adjust_factors._raw_closes` 检查 `adj_type`、`close` 键、日期一致性和同日唯一性，`_legal_source` 检查来源与 scope。`register_version` 和 `produce_adjust_factors` 尚未校验参考行材料摘要。隔离 PG 测试 `tests/backend/unit/test_gdata_a1b_adjust_factors_pg.py` 的虚构 `dependency(..., kind="daily_bar")` 无 `payload.hash`，现可供因子登记及产出。后端补写后，相关夹具须带符合规则的虚构摘要，或明确仅用于负例或不受正式核对约束的合成路径。无摘要的夹具不能作为材料已核对的证据。

**受影响入口与验收（L-042/043，后端与脚本待实现，未验证）。**

- `kind=daily_bar` 参考版本登记须核对当时对应原表行的冻结材料，缺摘要、格式非法或重算不符即拒绝。验收须覆盖合法登记及对账替换后旧版本仍可按原材料重算。
- `register_version` / `produce_adjust_factors` 须在正式因子登记／产出时拒绝参考依赖缺摘要、格式非法或重算不符。验收使用虚构夹具，合法摘要下因子数值沿用 A1b 口径。
- 正式预跑脚本须在契约与后端补写落地后才接取证路径。验收须覆盖按绑定 ID 核对成功，以及缺依赖、缺摘要、格式非法或重算不符时挡住窗口。保留现有拦截，整包摘要和收盘价即使都相符也不能放行材料核对失败的窗口。

REST 不升版，§7.1 四项操作口径照旧。合成离线演练不得标为「正式」。

## 4. A0 协议与 A1b 提供者（内部接口草案）

接口类型由 A0 在拟增 `app/features/horizon_sources.py` 定义，不导入数据库表；A1b 在同模块或适配模块实现，供 PN-03/T-B162 与 horizon 共用。以下是签名约定，不是当前已存在函数。
- `collect(conn, user_id, code, features, *, as_of: datetime, evidence_provider: HorizonEvidenceProvider) -> Inputs`。
- `HorizonEvidenceProvider.read_basis(*, user_id: UUID, licence_id: UUID | None, code: str, as_of: datetime) -> BasisEvidence`：返回可见日历版本/覆盖、按日期的日线版本及完成证明、批回执、gaps，A0 负责统一选 d。
- `HorizonEvidenceProvider.read_versions(*, user_id, licence_id, code, kind, dates, as_of) -> VersionBundle`：返回 immutable IDs、源/单位/转换、依赖、可见时点与 gaps；先按范围/PIT 筛选，再按显式修订链选版本，冲突不任意择一。
- `read_adjustment_factors(conn, *, user_id: UUID, licence_id: UUID | None, code: str, dates: Sequence[date], as_of: datetime, snapshot_sha256: str) -> FactorBundle`（A1b/PN-03）：dates 含窗口日期及锚 T，返回 `factors=[{date,value,available_at,version_id}]`、dependency_ids、snapshot_sha256、coverage、gaps。

所有返回包均带来源版本及可见性；licence_id=None 只能读明确 public/synthetic 范围，不能匹配 mairui 的空绑定行；public 引用须显式声明，不作为跨证书回退。来源资格沿现行门禁，授权与 PIT 分开检查。
A0 固定 d 后，日线/窗口和三个分位池只取业务日期≤d；传 prepare 的 sessions 截到 d，as_of 保留原截止、qfq 锚仍为 T，不把 as_of 改成 d 收盘。F14/F15 仍按前一交易日交付、次日生效，d=T 不提前使用 T 日状态。
FactorBundle 先校验事件可见/生效、同快照、完整性、因子来源/转换，再适配为 prepare 的 date/value/available_at；无合格版本返回空 factors + gap，不默认单位或因子 1。未知事件时点不得静默排除后输出“完整”累计因子。
证据登记只消费可审计材料，无采集副作用；读取不抓行情、不建任务、不注册新定时器。旧 ready/快照只作旁证，不能绕过 §2；存量不满足的新鲜结果仍应 null。

## 5. 顺序、验收与仍未验证事项

依赖顺序：**本契约 → A0 协议/纯计算（假提供者验收）→ A1a → A1b 实装提供者 → B/C 装配**。A1a 可在协议确定后独立建模；A0 不依赖 A1 表，A1b 不再等待外部未定义权息接口，循环依赖解除。
A0 假提供者验证算法，A1b 必须另测真实适配器读取隔离合成库；两者不能互相冒充集成验收。PN-03 日历补齐/真实 gbbq 算法仍按 C §10 分工；已有/后续 PN-03 提供者应实现同一协议，不重复造导入器。
六项裁定所列测试全部**待新增**；输入仅虚构证券、合成自然日覆盖及固定时钟，额外统一断言：available_at 等于/晚于截止、晚到修订不改旧值、跨用户/证书拒绝、缺单位/缺因子为 null、外呼次数为零。
边界测试必须覆盖 09:15/09:30/11:30/13:00/14:57/15:00/17:10/17:30、午休、周末、日历缺日、停牌保留日历、晚到证明以及无已证日；17:30 前后的值不能仅靠 fetched_at 改变完成状态。
未解决的数据/验证条件：真实定稿声明映射、历史首次可见证据、PN-03 真因子与日历覆盖、#205 合入、A188 暂缓的 Q01–Q06/Q08–Q10 真实口径；均未验证，不阻止协议和缺口路径离线实现，也不得以合成 PASS 宣称已解除。
本次仅文档验收：文件范围、行数、六项裁定/测试名/引用结构及本地迁移图；未运行上述业务测试、接口、数据库或迁移，不宣称生产接线完成。

## 6. 正式重跑前置条件（G-DOC-1129b / G-DOC-1129d）

§2 六项裁定属 A0/A1，§7 六项待裁口径属 S-01。编排者所称 `cd9ef34e` 是 #507（S-01 影子口径稿）头，本文件在 main 的最近提交为 `835ed5ad`（T-A202）且无冻结标记，本节不据该稿头改 `docs/strategies/`。

**正式重跑**指产出要留作 G6 历史体检、S-01 影子账本、QFQ-1 `plan.stop_loss_qfq` 等可引用证据的运行。用合成夹具的离线演练不受本节约束，结果不得标作「正式」。定义未验证（架构师本条建议）。

- **P1 存放**。A1b 产出的权息累计因子只落在 `app.horizon_input_versions`，`kind=adjust_factor`、`source=derived`；沿 §3.1，`derived` 取值为本契约约定（未验证），来源由 `dependency_ids` 指向 ex_rights 与参考价版本，scope 随依赖为 public 或 per_licence。不另建表或列，不用 `market.factor_values`、`feature_bars_daily`、文件、环境变量或内存缓存充当因子来源。
- **P2 payload**。`factors` 与 `snapshot_sha256` 按 §3.4 的 G-DOC-1129b 补充行存入 payload。既有 `transform_version`、`algo_audit`、`coverage_start`、`coverage_end`、`trade_dates`、`issues`、`integrity_audit` 均必填，任一必需键缺失即拒绝登记。
- **P3 时点**。登记行 `available_at`、`computed_at` 必填非空；沿 §3.1，`available_at=max(必要依赖可见时刻, computed_at)`。任一必要依赖可见时刻未知则整体未知，拒绝登记为可用。不得由 `ex_date` 或 `fetched_at` 推导可见时刻；晚到修订以 `supersedes_id` 关联并追加新版本，旧版本不改。
- **P4 读取**。`read_adjustment_factors` 沿 §4 只从 `app.horizon_input_versions` 取数，返回的 `factors` 各带 `date,value,available_at,version_id`，同一返回包使用同一 `snapshot_sha256`。只取 `date≤T` 且 `available_at≤as_of` 的合格版本，同时遵守 §2 A1-3 的事件可见与生效条件及 §4 的本人／证书范围。无合格版本返回空 `factors` 与 `adjust_factor_missing:<date>` 缺口；缺因子不补 1，不用旧观测掩盖未知事件。外呼次数为零。
- **P5 重跑闸门**。废止「版本 `available_at` 的北京日期必须 ≤ 窗口首日」这一正式资格条件。回补或正式重跑可使用窗口首日后登记的 `adjust_factor` 版本，须在本轮启动时可引用（`available_at≤运行启动时刻`）。正式运行须冻结启动时刻与所用版本 ID，在运行记录标注「事后重算」，记录实际 `computed_at`、`available_at`、依赖与 `snapshot_sha256`。本条不新增表或列，不强制新增键。无出处或本条新定的命名与字段须标「未验证」，包括运行记录或 payload 的新增键名。
  - 仅标注「事后重算」的路径按 P5 调用 P4 读取及 `prepare`。以冻结启动时刻核验派生版本的 `available_at≤启动时刻`，按固定 `version_id` 读取并消费该版本，两处均不得再以各历史 `as_of` 过滤该版本的可见性。调用时须显式保留窗口约定的历史锚 T，两处仍按 `date≤T` 过滤，不得把启动时刻作为 `as_of` 传入而以其北京日期推导 T。
  - 各历史求值截止在本条仅用于事件与参考价的 PIT 核验（在对应截止下均须可见且已生效），以及常规 P4 或「当时可得」路径的历史 `as_of`。凡主张信号或成交「当时可得」，派生版本自身仍须 `available_at≤该决策截止`。晚产版本仅可用于标明时点的事后重算。沿 §3.3，禁止生成早于实际持久化的 `available_at` 或 `first_seen_at`，不得事后倒填。
  - 逐证券核对 `coverage_start≤窗口首日`、`coverage_end≥T`、`issues` 无阻断项。窗口内每个实际交易日和锚 T 均须经上述读取及 `prepare` 路径解析到同一 `snapshot_sha256`。按 §2 A1-3 可取不晚于目标日的最近有效累计因子，声明覆盖至 T 不能代替实际可解析性，也不得以旧观测掩盖未知事件。锚 T 不可解析或锚日／窗内实际交易日四价缺证时拒绝正式资格，受影响四价与价位为 null，沿用 `adjust_factor_missing:<date>` 与既有缺口。不得补 1 或使用未登记的临时因子，不新增错误码。

**受影响入口与逐入口验收（L-042/043）**

共用虚构夹具（隔离测试库）：证券代码 `600000`，窗口 `2026-03-02` 至 `2026-03-10`（T），因子 `[{"date":"2026-03-02","value":"1.0000"},{"date":"2026-03-09","value":"0.9500"}]`，快照哈希 `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`，另一快照哈希 `bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`。

逐入口覆盖合法基线及以下变体：缺少 `snapshot_sha256` 或格式并非 64 位小写 hex，`value` 为 0、负数或非十进制字符串，`available_at` 为 null 或在常规 P4 下晚于 `as_of`，依赖可见时刻未知，`source` 并非 `derived` 或 kind 不匹配，空 `factors`，混用两个快照，跨 user/licence。消费链须拒绝无效或越权输入，空序列不得当作 1。另以 `coverage_end<T` 验证闸门输出，以迁移图断言本节无新增表或列。

P5 正例仅用上述两条因子，覆盖证据完整且无未知事件，读 T 应沿用 `0.9500`。设历史求值截止早于版本 `available_at`，版本在启动前可引用，启动时刻的北京日期晚于 T。P5 负例保留相同因子及 `coverage_end≥T` 声明，但在 03-09 之后至 T 存在未知权息事件，按 §2 A1-3 不得沿用 `0.9500`，锚 T 不可解析。正例只断言闸门的正式资格，夹具运行结果不得标作「正式」。

| 入口 | 验收（后端待实现、未验证，虚构夹具） |
| --- | --- |
| `register_version`（A1b-1，`kind=adjust_factor`） | 合法版本通过；逐个删除必填键均拒绝；拒绝哈希缺失、格式错误或与 ex_rights 不符、非法值或日期顺序、时间缺失或依赖未知、kind/source 不匹配、混快照及越权依赖；空数组可登记为无因子；晚产正例按 P3 追加，保留实际时刻，启动前可引用，常规 P4 在原历史截止不可引用。登记不得倒填 `available_at` 或 `first_seen_at`。 |
| `read_adjustment_factors`（A1b-3） | 合法版本返回 P4 四项，常规 P4 下 `available_at=as_of` 可见，晚到修订不改变原截止读取。事后重算正例按冻结 `version_id` 返回因子且限 `date≤2026-03-10`，读 T 得 `0.9500`。事件或参考价在历史截止后才可见或生效，即使启动时已可见且生效，仍须拒绝该依赖。未知事件负例读 T 为缺口 `adjust_factor_missing:2026-03-10`。窗内实际交易日和锚 T 的因子解析结论须与闸门一致。失配、不可见、未知、越权、混快照与空序列均无可用因子并保留缺口，外呼零次。 |
| `features.pipeline.prepare` 消费 | 事后重算正例按 §2 A1-3 消费同一冻结快照，锚仍为 `2026-03-10`，以 `0.9500` 为锚因子计算四价。未知事件负例的锚因子不可解析，受影响四价与价位为 null，保留 `adjust_factor_missing:2026-03-10`。上游拒绝或返回空序列时受影响值为 null 并保留缺口；不补 1，不用旧观测掩盖未知事件。 |
| 正式重跑闸门（P5） | 晚产正例通过事后重算资格检查，全窗同一快照，锚 T 不漂移，留存 P5 运行记录；同一版本不得作「当时可得」证据。倒填 `available_at` 或 `first_seen_at`、`available_at` 晚于启动、混快照、阻断 `issues`、合成演练标正式、事件或参考价在历史求值截止后才可见或生效，以及其他无效输入均拒绝正式。覆盖不足或任一实际交易日／锚 T 不可解析（含上述未知事件负例）均拒绝正式，受影响四价与价位为 null，保留 `adjust_factor_missing:<date>` 缺口。迁移图断言无新增表或列。 |
| 对外 HTTP（无变化） | `/today`、`/terminal`、`/portfolio` 与 horizon 相关 API 的合法请求沿用既有响应契约，适用的上游拒绝变体沿用既有缺口表达；断言端点、字段、错误码、枚举均无新增。 |

## 7. 待裁口径与正式裁定（G-DOC-1129b / G-DOC-1129c）

六项＝S-01 影子口径稿 C1–C6（#507，`reports/G-STRAT-ARB-1128.md`，与 §2 六项裁定无关）。C5、C6 由 G-DOC-1129b 当场裁定。G-DOC-1129c 按编排者 ARB①–④ 定稿正式裁定 C1–C4，保留各行未验证子项。

表中 ARB①–④ 见上述报告「策略研究员落稿」。S-01 口径稿指 `docs/strategies/G-STRAT-1128c/S-01_shadow_spec.md`（#507，`8c5d8ec9`），v4 卡指 `docs/strategies/cards/st_pullback_ma.md`（`7a2990e4`），T-R71 指 `docs/strategies/T-R71/S-01_st_pullback_ma.md`（`3613e1a5`）。

**防过拟合。** 本节只裁定锚、计日、截断对象和成交机会，不根据样本外回测、影子运行或正式重跑的绩效增删规则或选择数值参数。参数依据仅限公开文献定义、卡内已登记先验或样本内已固化规则。`hard_stop_pct` 等数值沿用 v4 卡已登记值，本单不重估、不另选。无出处的数值不得因样本外结果被采纳。

| 项 | 内容 | 裁定（含出处） | 状态 |
| --- | --- | --- | --- |
| C1 | R 锚点 | 以入场日实际成交（或有证据的模拟入场）开盘原价 E 为固定锚，`S0=E×(1−hard_stop_pct)`，`1R=E−S0`。自入场日起用定稿收盘累计最大有利幅度，R 分母不截断，执行限价另算。见编排者 ARB① 定稿、S-01 口径稿 §1/C1、v4 卡 X2/X3。Van Tharp 的 R-multiple 定义仅支持「1R＝入场价与初始止损之差」，不提供止损百分比依据。未验证：定稿收盘与盘中最高价的对照，本裁定不采纳改用盘中最高价；T-R71 §9 仍标待裁定，出处未闭合。 | 已裁 |
| C2 | 持有首日计 0/1 与停牌 | 入场日计第 0 日，成交日定稿收盘可更新 R，其后开市日依次计 1、2…。停牌日计入持有与观察日数，不增有效 K，R 沿用此前可信最大值。观察端点无有效价则记缺口，日期不移动。见编排者 ARB②③ 定稿、S-01 口径稿 §1「持有计日」/C2。未验证：停牌日按旧 R 新触发 X3；T-R71 §9 首日 0/1 出处未闭合，冲突时以本裁定及编排者定稿为准。 | 已裁 |
| C3 | 冻结 R 是否受当日限价截断 | 冻结 R 用未截断比例价，限价只约束执行价，不改已冻结的 1R 分母。结构止损未来升版另定。见编排者 ARB① 定稿（同 C1）、S-01 口径稿 C3、v4 卡 X2。未验证：截断适用范围的卡文依据，X2 比较价取计划止损还是实际执行价，仍待策略研究员核对卡正文。 | 已裁 |
| C4 | 开盘成交证明与退出重试 | 入场不自动顺延，t+1 开盘只有一次机会，失败不建账，新候选另算。退出逐日留证，到下一可成交开盘按实际价执行。见编排者 ARB④ 定稿、S-01 口径稿 §1/C4、v4 卡 `valid_until`（入场有效期）。未验证：开盘可成交证据与撮合粒度（G-DATA 对接），以及 S-01 退出遇停牌／T+1／跌停的重试接线。 | 已裁 |
| C5 | G6 统计池 | G6 统计池与验收口径为个人池（本人持仓 ∪ 有效自选 ∪ 当时已出建议），逐日冻结，按证券×交易日去重，缺快照记缺口；范围非全 A，不得据此宣称 G6 全 A 体检通过。出处为编排者 ARB⑤ 裁定（r3/r4 复核已确认 #507 落稿）及 S-01 口径稿 §2 G6-03/05 与 C5。 | 已裁；真实 v4 池、覆盖与配额未验证，另待后端／数据（随 G6 实跑单） |
| C6 | F2 18:00 供值与审核文案 | F2 只取 T 日 18:00 主数据定稿后的独立晚批，17:30 批当时无终值则该批 F2 保持 null、禁止回填，晚批缺证亦 null，早批缺值不得取消或清空晚批。审核文案「F2 取 18:00 晚批定稿值，17:30 批缺证为 null，禁止回填，晚批缺证亦 null，未验证」。出处为 v4 卡 data_needs（f.list_days「T 日 18:00 主数据后」）、编排者 ARB⑥ 裁定及 S-01 口径稿 §3/§4/C6。 | 已裁；晚批接线与审核页禁用词清单覆盖仍未验证（随 F2 接线单） |

本节六项均已裁定（C1–C4 见 G-DOC-1129c，C5–C6 见 G-DOC-1129b）；未验证子项见各行，不阻止本裁定生效，也不得把未验证子项当作已兑现。

### 7.1 正式预跑脚本待修口径（G-DOC-1129c r2）

#521 的 C1–C4 正式裁定与 `reports/S-01-prerun-review-r2.md` 口径一致、无冲突：以入场开盘原价锚定 1R，分母不截断；入场日计 0；停牌计入持有但不增有效 K；入场不自动顺延，退出可顺延至下一可成交开盘。仅凭这些裁定不足以一次改完评审所列四项待修。下列为脚本可照做的操作口径。参数与数值沿用 v4 卡已登记先验，本小节不重估；无出处标为未验证。

1. **读取真实因子并重算四价。** 依 §6 P1–P4、§2 A1-3、§3.1/§3.4，从 `app.horizon_input_versions` 读取 `kind=adjust_factor`、`source=derived`，不得无条件装载空因子列表。可见时点只用登记行外层 `available_at`，不得用 `available_from`、`fetched_at`、`recorded_at` 或事件日替代。按同一截止、同一系列、同一 `snapshot_sha256` 复取每根 A(d) 与锚日 A(T)，依冻结的 `prepare` 用已证原价按 `raw(d)×A(d)/A(T)` 重算开、高、低、收，核对归一基准、单位与舍入。不得以常数比例统一缩放后标为已证。开盘也须有当日锚与可见时刻。缺证、冲突、跨用户或跨证书、覆盖不完整均记缺口，不补 1。未验证：真实登记接线与开盘取证尚未落地。
2. **按已证版本重建跨除权窗口。** 两条路径均按已证版本复算，窗口价格与该路径的持仓成本或比较价须使用同一锚点。X2 以求值日 T 为锚，按同一因子版本用 `raw(d)×A(d)/A(T)` 重建窗口价格，并以入场价 `E×A(e)/A(T)` 与窗口内 T 日收盘比较。X3 沿 C1 保留入场日 e 的冻结锚 A(e)，自入场日起用 `raw(d)×A(d)/A(e)` 重建定稿收盘，与入场原价 E 比较以累计最大有利幅度，沿用冻结的 1R，分母不截断。依据 C1、S-01 口径稿 §1「喂给规则」和 `reports/S-01-prerun-review-r2.md`，读取与重跑沿 §2 A1-3、§6 P4–P5。不得仅因窗口跨已知除权日或 A 比例不同就整段置空，只在实际不可复原的日期保留缺口。未验证：完整复算夹具与真实除权样本。
3. **将持有期身份缺证传入 R 路径。** 持有期某日是否计入持有或是否有合格身份证据未知时，将未知传入 R 路径，不得给出数值 `max_r` 并据此触发 X3。沿 C2，观察端点无有效价则记缺口、日期不移动；已证停牌沿用此前可信最大 R，与身份缺证区分。停牌日按旧 R 新触发 X3 仍为 C2 的未验证子项。
4. **在决策时冻结样本池。** 沿 C5 的个人池定义，正式历史验证使用决策时已冻结的成员或可按日还原的成员版本，冻结时刻不得晚于该决策日。逐日冻结，按证券×交易日去重，缺快照记缺口；不得用运行时最新持仓或自选回填历史日。未验证：逐日成员版本存证尚未接线。

落实以上四项后，须用有证、缺证、冲突三类虚构夹具验证，才能将运行标为正式预跑；本小节不根据任何样本外绩效增删规则或选择数值。
