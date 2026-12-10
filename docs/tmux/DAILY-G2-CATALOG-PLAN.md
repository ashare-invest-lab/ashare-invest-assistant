# 日报 G2 五项时点财务特征登记方案

依据 `main@050ece4b`。2026-12-10 08:05:32 MST 以 PostgreSQL 只读事务核对运行目录。这里的 G2 指日报缺口分组，策略发布流程的 G2 是另一道来源审查门。

五项定义均已在研究规格的版本化 YAML 中标为 `declared`，运行库 `app.feature_catalog` 每项均为 0 行。建议先补目录声明，再在隔离环境补齐原始版本、派生和快照生产链，最后按证据逐项开通。登记成功只消除缺目录这一条原因；未接通生产者时日报仍应显示缺口。

## 目录字段与现有门禁

| 字段 | 数据库要求 | 建议登记内容或下游使用 |
| --- | --- | --- |
| `feature_key` | 文本主键，非空、唯一 | YAML 元数据也检查 `f.` 形式、重复键和规范对应关系。沿用五个已有键。 |
| `status`、`updated_at` | 非空，分别默认 `declared`、`now()` | 状态只允许 `declared`、`verified_doc`、`verified_live`、`gap`、`deprecated`。本轮建议五项均声明为 `declared`。 |
| `source`、`derivation`、`unit`、`adjust`、`frequency`、`pit_rule` | 均可空。前者及 `pit_rule` 为 JSONB；`adjust` 只允许 `none/qfq/hfq`，`frequency` 只允许 `1m/daily/quarterly/event` | 每项填有据的输入端点、字段、公式、单位和 PIT 边界。`provider`、`endpoint` 属于 `source`；多输入保留端点列表。`unit` 没有数据库枚举，日报读取需要非空且与标量完全同字。 |
| `description`、`dimension`、`warmup_bars`、`epistemic_type`、`pipeline_version`、`owner` | 均可空 | 展示元数据沿 `FeatureMeta`，五项属于 `fundamental`；财报期数与回退规则写进 PIT 条件，缺确切定义时不把其换成任意 K 线数。登记责任和版本沿经批准的导入路径。 |

运行目录对照如下。端点均为模板，指数端点隐藏了具体标的。

| 对照键 | 状态／单位／复权／频率 | 来源与门槛 |
| --- | --- | --- |
| G3 `f.np_yoy_latest` | `verified_doc / pct / none / quarterly` | `mairui`，`/hsstock/financial/income/{code}`；`source.reviewed_document.matrix` 有 `verified_doc_conditional` 和 `importable_if`，上限 `simulating`。披露的次交易日 09:30；V5f 未结时仅以首见版本作有条件证据。 |
| G3 `f.market_regime` | `declared / enum / qfq / daily` | 运行条目无 provider 和 endpoint；派生依赖指数与 F24 宽度。矩阵要求指数身份、复权与宽度历史回算有据。独立指数口径 `f.market_regime_idx` 为 `verified_doc / enum / none / daily`，不能充作前者的证据。 |
| G4 `f.main_net_20d` | `declared / pending / none / daily` | `mairui`，`/hsstock/history/transaction/{code}`；金额单位、阈值及定稿时间待证。 |
| G4 `f.ind_rs20` | `declared / pct / none / daily` | 运行条目 provider 和 endpoint 均为 `pending`，待裁行业指数来源或合成方法与基准。 |
| G4 `f.sw_l1` | 0 行 | F26 有 `/hszg/zg/{code}` 的文档方向；申万一级身份及编码格式 V9、历史覆盖仍需证。 |

`importable_if` 是 T-R18 来源矩阵的必填字符串，存于嵌套审查证据；`verified_doc_conditional` 是审查建议值。两者都不是表列或状态枚举，也没有日报运行时自动执行其中自然语言的代码。现有审查导入严格限定 T-R18 键集、引用、状态及上限。后续若为五项另建审查范围，需先裁定证据范围和实现路径，直接在旧矩阵添行会触发键集检查。策略来源门对 `declared` 拒绝晋级，`verified_doc` 最多能进入模拟且仍须通过其余门；正式发布条件另见规格 §7C。本次沿用 `declared`，不申请晋级。

建议优先复用展示元数据导入。规范 YAML 已含五键，现有 `feature_catalog_meta.yaml` 未覆盖五键；`import_metadata` 可读规范字段并幂等插入 `declared` 条目，冲突时只更新展示字段。因为策略卡 `data_needs` 的导入也能补建目录行、同时会建策略草稿，建议后续用已批准的定向登记路径调用同一元数据逻辑，避免为登记日报五键而附带重导策略卡。已有条目的来源或 PIT 若需修订，应走单独审查，展示更新不会覆盖它们。

相关依据见 [表结构](../../src/backend/app/db/tables/strategy.py#L374-L398)、[规范解析](../../src/backend/app/strategy/cards/preflight.py#L22-L35)、[元数据导入](../../src/backend/app/strategy/cards/feature_meta.py#L18-L26)与[登记](../../src/backend/app/strategy/cards/feature_meta.py#L82-L115)、[策略卡导入](../../src/backend/app/strategy/cards/persistence.py#L208-L225)、[矩阵审查](../../src/backend/app/strategy/cards/source_reviews.py#L34-L111)与[晋级门](../../src/backend/app/strategy/cards/source_reviews.py#L194-L221)、[T-R18 来源矩阵](../strategies/T-R18_source_matrix.yaml#L16-L19)。

## 五项来源、单位与各自前置

下表端点和公式来自《特征规格》§7A，而 T-R18 的来源矩阵没有这五键的独立评审行。字段名称有据与产品取得可用版本是不同的验收点。所有财报分量检查原始金额币种及单位，按人民币元口径对齐；部分供应响应的币种／单位字段及历史覆盖仍待证（V5h）。`'-'` 等空值保留缺失。金额相除的结果无量纲，也仍需验证跨期、跨表分量单位。

| 键 | 规范来源与口径 | 登记后出值的专属前置 |
| --- | --- | --- |
| F46 `f.debt_ratio_pit` | `/hsstock/financial/balance/{code.市场}`。同一期负债合计 `fzhj` 除资产合计 `zczj`，取可见最新可算报告期；`ratio`、季度、4 位。 | 本人同源 balance 两分量、报告期与披露证据。资产非正按 `component_missing` 并记录数据质量异常。银行、保险按裁定留空，证券公司不随之排除；银行／保险的时点身份待 V5e，未证股票先留缺。闭环待 V5b、V5e、V5h。 |
| F45 `f.ocf_to_np_ttm_pit` | `/hsstock/financial/cashflow/{code.市场}` 与 `/hsstock/financial/income/{code.市场}`。合并口径经营现金流 TTM 除归母净利润 TTM；`ratio`、季度、4 位。逐个 YTD 分量优先 `jyhdcsdxjlxj`，为空才用 `jyhdcsdxjlje`，在 `basis.ocf_field` 记录所用字段。 | 两表同一个 P 整体选期与回退；现金流累计口径、覆盖和主备字段的跨期证据待 V5c。双空保留 `ocf_missing`；利润非正为 `non_positive_earnings`。另需 V5f、V5h。 |
| F47 `f.pb_pit` | `/hsstock/history/{code.市场}/d/n`、`/hsstock/financial/capital/{code.市场}`、`/hsstock/financial/balance/{code.市场}`。当日不复权有效收盘 `c` × 可见总股本 `zgb` ÷ 最新可见单期归母权益 `gsmgdqsyhj`；权益不用 TTM。单位 `times`（倍）、日频、2 位。 | 当日正式未停牌日线，股本及权益的同口径版本。权益非正留空；异常大但有效的 PB 原值保留，可加离群标记。股本来源需 V5d/V5i、送转衔接、股类与量纲 V5g/V5j；权益需 V5b/V5e/V5h、版本 V5f。 |
| F42 `f.pe_ttm_pit` | 同一不复权日线和 capital 端点，财务分母改为 `/hsstock/financial/income/{code.市场}` 的累计归母净利润 `gsmgsyzzdjlr` 按 P 算 TTM。单位 `times`（倍）、日频、2 位。 | 与 PB 共用当日正式日线、可见总股本和股类、送转口径；分母需覆盖全部 TTM 分量，非正留空。现有 income 可提供原料，仍需多期及更正证据（V5f/V5h），股本门与 PB 同。 |
| F44 `f.roe_ttm_pit` | `/hsstock/financial/income/{code.市场}`、`/hsstock/financial/balance/{code.市场}`。归母净利润 TTM ÷ 期末与上年同期归母权益平均 × 100；`pct`、季度、2 位。 | 期末权益非正留空；满足约定时上年同期权益上市前、缺失或非正可用本期，记 `roe_basis=single_period` 与优先顺序的原因。保留负 ROE。银行、保险权益仍需 V5b/V5e，版本与单位需 V5f/V5h。 |

共同选期为最新可算的 P，最多回退 15 个自然月并显式记回退；年报直接用 FY，其余累计 TTM 为本年同期 YTD 加上年 FY 减上年同期 YTD。缺期、单位错误、冲突和占位数据按原规格留空并写原因。PE/PB 的股本需满足变动日 `bdrq` 不晚于交易日，且在计算截止前可见；有已知送转但股本尚未跟上则留空。capital 季末增量以披露门与实际首见开盘取较晚者；历史研究回填才涉及法定截止日特例。实际来源也须证明 A／B／H 股本范围和 CDR 口径；信息不足保留已规定的缺口或待核标记。`mairui` 的 PE、PB、ROE 因子只按旧规范用途作对照。

**仍未查到**五项各自的正式运行生产者、财务派生表的已合迁移及可供日报读取的股本版本接线；本机 `to_regclass` 也未发现 `market.financial_derived`。现存 `market.financial_report_versions` 有三表类型的结构约束，但正式 writer 和版本 reader 仅接收入表的累计归母净利润，尚不能提供 balance、cashflow 或 capital 的合格原料。现行已认可的承接端、首见回执覆盖率、财务更正是否被上游原地覆盖及单位覆盖没有查到新证。V5f 的历史模板仍为待填；本地保存后续取得的版本可保留自己的首见链条，不能证明供应商完整保留更正前版本。

相关依据见 [输入字段、披露与 TTM](../strategies/feature_spec.md#L426-L488)、[F42](../strategies/feature_spec.md#L567-L589)、[F44–F46](../strategies/feature_spec.md#L601-L656)、[F47](../strategies/feature_spec.md#L658-L693)、[V5 清单](../strategies/feature_spec.md#L944-L955)、[历史 V5f 模板](../mairui-verified.md#L41-L53)、[版本表](../../src/backend/app/db/tables/market.py#L1167-L1208)、[收入表写口](../../src/backend/app/marketdata/financial_report_receipts.py#L247-L300)和[正式读链](../../src/backend/app/marketdata/owned_financial_versions.py#L136-L256)。

## 最小接续与日报验收

1. **先声明，再接证据。** 后续单独提交五条 `declared` 目录元数据及合成幂等验证，证明五个键各一行、单位与复权保持固定、旧五个对照键及正式卡状态保持原值。只有目录时，日报继续报缺。本次计划稿仅记录方案。
2. **复用 G3 的本人版本审计。** 让生产者接收同一有效本人许可下、可追溯的回执与版本，对每个实际使用的分量核报告期、披露日、首次见到、抓取、入库、回执提交及上游依赖可见时点。丢弃 `plrq <= jzrq`；财报至少从披露次交易日北京 09:30 可见，采用规范要求的较晚实际首见开盘，并保留现有读取门的实际落库约束。以截止 T 之前最新合格版本计算，同期冲突无值；更正产生新版本，历史报告与证据保持。资产负债表、现金流量表和股本须有各自经审查的写入／读回，不能从裸旧表拼值。
3. **接一条统一日报冻结路径。** 在 G3 的本人范围快照生产链加合格 `scalars` 候选，写明 `feature_key`、`unit`、`value`、`date`、`available_at` 和 `basis`；`available_at` 至少是所有实际输入可用时间的最大值。财务 basis 七项是 `period`、`plrq`、`versions`、`pit_basis`、`calc_version`、`first_seen_at`、`available_from`，其中 `versions` 可追溯各分量。单个 `plrq` 如何代表跨期／跨表证据需裁定，保留逐分量披露并验证单值选择。当前 `financial_pit()` 要求七项均为真值、披露晚于报告期、完整交易日历以及时点不越 T。研究规范允许普通版本的 `pit_basis` 为空数组，当前函数会拒绝，须裁定兼容形状后实现。当前通用标量截止是报告生成时刻与该日北京日终的较早者，日线报告口已有独立 17:30 截止；PE/PB 的日线输入沿原日线限时，财务生产者冻结时点的统一规则另行裁定。旧日报可原样读回。
4. **先跑合成全链，再审查升格。** 用正式日报生成与本人读口覆盖五项名义值与缺值：旧档摘要一致、更正生效前后、晚到／半日历／占位／异许可／版本冲突、TTM 缺一期以及 ROE 规则、PE/PB 的非正分母与未见股本、F46 已证银行保险及分类未知。单位错误在生产端应拒绝或给出明确缺口；当前消费端对不同单位抛 `scalar_unit_mismatch`，需验证不会污染其他证券和旧档。核查有目录但无生产者、证据缺失、未授权和真正零这几类状态，禁止把缺值落成零。后续升 `verified_doc` 或 `verified_live` 以明确批准和证据为条件。

消费端 `dimensions.scalar()` 的 G4 硬拒绝名单只包括资金流、行业相对强度、行业身份及公告风险四键，五个 G2 键都不在名单中。它实际检查目录存在、非空 unit、候选可见性、单位相等和财务 PIT；不会用 catalog 的 status、provider 或 endpoint 自行鉴权。它也只选择最新候选再核证，坏版本不可默默回用。生产者须显式约束来源、许可和可见证据；研究或策略晋级另受来源审查。 `verify_pending` 在当前消费端会附缺口但仍可能显示值，因此未获得日报展示裁定前，建议不把有待核项的估算供给正式日报。

相关依据见 [快照读入与日报时间](../../src/backend/app/reports/dimensions.py#L148-L205)、[财务证据与标量门](../../src/backend/app/reports/dimensions.py#L264-L365)、[生产端当前 instrument 结构](../../src/backend/app/marketdata/daily_snapshot.py#L174-L190)、[日线报告截止](../../src/backend/app/marketdata/daily_snapshot.py#L41-L43)、[线上切换](../strategies/feature_spec.md#L752-L766)。

## 依赖与并行

- G1/S1 供前复权和 RSI，目录登记与其可并行。PE/PB 只用原始不复权日线，独立证明适用总股本；即使复用权息材料判断送转，也需要各自的生效和可见性证据。
- G3 的 `f.np_yoy_latest` 与五项共用财务版本基础、PIT 及本人快照标量生产接线。两方可并行准备规格和合成原料，正式冻结接口由同一席持笔，先约定 shape、T 与失败行为。G3 的市场状态另有宽度证据前置。
- G4 的生产者保持独立且原硬拒绝保留。F46 银行／保险身份需要有权威时点分类，否则采用另经批准的分类凭证，尚未证的范围保持缺口。F44、F47 涉及相同身份的待核标记；五项可按各自输入完备性分批推进。

## 待裁定

- DECIDE｜首段登记入口｜A 复用元数据逻辑定向登记五条 declared（建议）；B 待生产者就绪再统一提交。A 也不改变策略卡生命周期。
- DECIDE｜V5f 与可用输出｜A 先以本人已观察、不可变且有更正链的版本限域出值（建议，缺证留空）；B 五项统一等供应商更正覆盖语义核清。历史回填偏差另立审查，禁止用研究 `plrq_only` 代替当时实际首见。
- DECIDE｜财务派生版本的承载｜A 评审并实现规格中的 `market.financial_derived` 版本表及本人证据；B 在同一本人快照中冻结可核派生和原始依赖。复用相同计算器、原料版本和不可覆写要求。
- DECIDE｜标量 PIT 证据形状及截止｜A 定义普通 `pit_basis` 的受审计非空标记并保留现有七项；B 明确允许有完备独立证据的显式空数组并定点修读门。同步定多源代表 `plrq`、逐分量验证以及通用标量与日线报告各自的截止。
- DECIDE｜分类与待核值｜A 等正式 G4 分类或单独批准的本人时点分类，对未证范围保持缺口（建议）；B 使用明确时限、归属和证据版本的分类清单作为过渡。裁定 `verify_pending` 是否只留诊断证据、正式页面继续空值。
