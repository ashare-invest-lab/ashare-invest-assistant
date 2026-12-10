# 日报 G2 五项时点财务特征登记方案

依据 `main@050ece4b`。2026-12-10 08:05:32 MST 以 PostgreSQL 只读事务核对运行目录。这里的 G2 指日报缺口分组，策略发布流程的 G2 是另一道来源审查门。

五项定义均已在研究规格的版本化 YAML 中标为 `declared`，运行库 `app.feature_catalog` 每项均为 0 行。按 08:38 MST 裁定先单独登记五条目录声明，再在隔离环境补齐原始版本、派生和快照生产链，最后按证据逐项开通。登记成功只消除缺目录这一条原因；未接通生产者时日报仍应显示缺口。

## 目录字段与现有门禁

| 字段 | 数据库要求 | 建议登记内容或下游使用 |
| --- | --- | --- |
| `feature_key` | 文本主键，非空、唯一 | YAML 元数据也检查 `f.` 形式、重复键和规范对应关系。沿用五个已有键。 |
| `status`、`updated_at` | 非空，分别默认 `declared`、`now()` | 状态只允许 `declared`、`verified_doc`、`verified_live`、`gap`、`deprecated`。首段按裁定登记五项为 `declared`。 |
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

登记入口采用裁定 A。规范 YAML 已含五键，现有 `feature_catalog_meta.yaml` 尚未覆盖。后续新增独立受限入口，按五键白名单读取规范元数据，在正式导入的串行约定下，同事务复用 `import_metadata` 幂等插入 `declared` 条目。对已存在的条目，先核对单位、复权、状态及其他规范字段，冲突须显式报出。已有条目的展示更新沿原规则，来源和 PIT 修订另经审查。此入口的产物仅为目录登记，不经过策略卡或 T-R18 批量导入。

相关依据见 [表结构](../../src/backend/app/db/tables/strategy.py#L374-L398)、[规范解析](../../src/backend/app/strategy/cards/preflight.py#L22-L35)、[元数据导入](../../src/backend/app/strategy/cards/feature_meta.py#L18-L26)与[登记](../../src/backend/app/strategy/cards/feature_meta.py#L82-L115)、[策略卡导入](../../src/backend/app/strategy/cards/persistence.py#L208-L225)、[矩阵审查](../../src/backend/app/strategy/cards/source_reviews.py#L34-L111)与[晋级门](../../src/backend/app/strategy/cards/source_reviews.py#L194-L221)、[T-R18 来源矩阵](../strategies/T-R18_source_matrix.yaml#L16-L19)。

## 五项来源、单位与各自前置

下表端点和公式来自《特征规格》§7A，而 T-R18 的来源矩阵没有这五键的独立评审行。字段名称有据与产品取得可用版本是不同的验收点。所有财报分量检查原始金额币种及单位，按人民币元口径对齐；部分供应响应的币种／单位字段及历史覆盖仍待证（V5h）。`'-'` 等空值保留缺失。金额相除的结果无量纲，也仍需验证跨期、跨表分量单位。

| 键 | 规范来源与口径 | 登记后出值的专属前置 |
| --- | --- | --- |
| F46 `f.debt_ratio_pit` | `/hsstock/financial/balance/{code.市场}`。同一期负债合计 `fzhj` 除资产合计 `zczj`，取可见最新可算报告期；`ratio`、季度、4 位。 | 本人同源 balance 两分量、报告期与披露证据。资产非正按 `component_missing` 并记录数据质量异常。银行、保险按裁定留空，证券公司不随之排除；银行／保险的时点身份待 V5e，未证股票先留缺。闭环待 V5b、V5e、V5h。 |
| F45 `f.ocf_to_np_ttm_pit` | `/hsstock/financial/cashflow/{code.市场}` 与 `/hsstock/financial/income/{code.市场}`。合并口径经营现金流 TTM 除归母净利润 TTM；`ratio`、季度、4 位。逐个 YTD 分量优先 `jyhdcsdxjlxj`，为空才用 `jyhdcsdxjlje`，在 `basis.ocf_field` 记录所用字段。 | 两表同一个 P 整体选期与回退；现金流累计口径、覆盖和主备字段的跨期证据待 V5c。双空保留 `ocf_missing`；利润非正为 `non_positive_earnings`。另需 V5f、V5h。 |
| F47 `f.pb_pit` | `/hsstock/history/{code.市场}/d/n`、`/hsstock/financial/capital/{code.市场}`、`/hsstock/financial/balance/{code.市场}`。当日不复权有效收盘 `c` × 可见总股本 `zgb` ÷ 最新可见单期归母权益 `gsmgdqsyhj`；权益不用 TTM。单位 `times`（倍）、日频、2 位。 | 当日正式未停牌日线，按 F47 自身定义取 T 时点可见权益，股本按 V5i 及生效口径。权益非正留空。异常大但有效的 PB 原值保留，可加离群标记。股本待 V5d/V5i、送转衔接、股类与量纲 V5g/V5j，权益待 V5b/V5e/V5h 及 V5f 本人观察版本证据。 |
| F42 `f.pe_ttm_pit` | 同一不复权日线和 capital 端点，财务分母改为 `/hsstock/financial/income/{code.市场}` 的累计归母净利润 `gsmgsyzzdjlr` 按 P 算 TTM。单位 `times`（倍）、日频、2 位。 | 与 PB 共用当日正式日线、可见总股本和股类、送转口径。d 日用于 PE 的全部 TTM 财报分量可用时间须 ≤ d 09:30（北京），实际回执、抓取和落库也须在该截点内。日线按实际定稿并在日报日线截止内准入。17:30 或日终只约束日报与日线，不能放宽 F42 分母。分母非正留空。现有 income 可提供原料，多期及更正证据仍按 V5f 本人观察范围和 V5h 验收，股本按 V5i。 |
| F44 `f.roe_ttm_pit` | `/hsstock/financial/income/{code.市场}`、`/hsstock/financial/balance/{code.市场}`。归母净利润 TTM ÷ 期末与上年同期归母权益平均 × 100；`pct`、季度、2 位。 | 期末权益非正留空；满足约定时上年同期权益上市前、缺失或非正可用本期，记 `roe_basis=single_period` 与优先顺序的原因。保留负 ROE。银行、保险权益仍需 V5b/V5e，版本与单位需 V5f/V5h。 |

共同选期为最新可算的 P，最多回退 15 个自然月并显式记回退；年报直接用 FY，其余累计 TTM 为本年同期 YTD 加上年 FY 减上年同期 YTD。缺期、单位错误、冲突和占位数据按原规格留空并写原因。PE/PB 的股本需满足变动日 `bdrq` 不晚于交易日，且在计算截止前可见；有已知送转但股本尚未跟上则留空。capital 季末增量以披露门与实际首见开盘取较晚者；历史研究回填才涉及法定截止日特例。实际来源也须证明 A／B／H 股本范围和 CDR 口径；信息不足保留已规定的缺口或待核标记。`mairui` 的 PE、PB、ROE 因子只按旧规范用途作对照。

**仍未查到**五项各自的正式运行生产者、财务派生表的已合迁移及可供日报读取的股本版本接线；本机 `to_regclass` 也未发现 `market.financial_derived`。现存 `market.financial_report_versions` 有三表类型的结构约束，但正式 writer 和版本 reader 仅接收入表的累计归母净利润，尚不能提供 balance、cashflow 或 capital 的合格原料。现行已认可的承接端、首见回执覆盖率、财务更正是否被上游原地覆盖及单位覆盖没有查到新证。V5f 的历史模板仍待证。日报可按裁定 A 使用本人实际观察期内的合格不可变版本，完整记下首见、回执及更正链。供应商更正前版本的保存和历史覆盖继续列未验证。

相关依据见 [输入字段、披露与 TTM](../strategies/feature_spec.md#L426-L488)、[F42](../strategies/feature_spec.md#L567-L589)、[F44–F46](../strategies/feature_spec.md#L601-L656)、[F47](../strategies/feature_spec.md#L658-L693)、[V5 清单](../strategies/feature_spec.md#L944-L955)、[历史 V5f 模板](../mairui-verified.md#L41-L53)、[版本表](../../src/backend/app/db/tables/market.py#L1167-L1208)、[收入表写口](../../src/backend/app/marketdata/financial_report_receipts.py#L247-L300)和[正式读链](../../src/backend/app/marketdata/owned_financial_versions.py#L136-L256)。

## 最小接续与日报验收

1. **先声明，再接证据。** 非作者复审通过后，单独提交五条 `declared` 目录元数据及合成幂等验证。执行两次，核五个键各一行、单位与复权符合规范，旧五个对照键及正式卡状态仍按原记录读回。只有目录时，日报继续报缺。
2. **生产端逐分量核证。** 复用 G3 的本人版本审计，逐项核实际来源、本人范围、报告类型和报告期、原始披露或更正版本、首见、抓取、入库、回执提交和依赖可见时点。丢弃 `plrq <= jzrq`。财报至少从披露次交易日北京 09:30 可见，采用规范要求的较晚实际首见开盘及既有落库约束，按各特征截点选最新合格版本。证据缺落、时序不可信或冲突则拒绝该键的值。更正按可见时点生效，已知被取代的版本不用于掩盖坏更正。资产负债表、现金流量表和股本各需经审查的写入和读回。
3. **接统一日报冻结路径。** 在 G3 本人快照生产链冻结合格 `scalars`、计算版本及实际原料证据，生成新快照指针和摘要。写明 `feature_key`、`unit`、`value`、`date`、`available_at` 和 `basis`。`available_at` 至少为实际输入可用时间最大值，仍受本键截点约束。财务 basis 保留 `period`、`plrq`、`versions`、`pit_basis`、`calc_version`、`first_seen_at`、`available_from`。顶层 `period` 为所选 P，`plrq` 汇总为参与运算的财报分量中最晚的可信披露日，逐分量披露、股本及日线时点仍各自留证。F42 的财报分量在 d 日北京 09:30 截止。F47 按自身定义取 T 可见权益，股本按 V5i，任何将 F42 与 F47 共用的财务冻结时点须另行裁明。F47 及纯财务项各自的 T 要在生成证据中明确。正式日线另过原定稿门，截止取报告生成时刻与当日北京 17:30 的较早者。通用标量读口取报告生成时刻与当日北京日终的较早者。
4. **先跑合成全链，再审查升格。** 用正式日报生成和本人读口核五项正值、真零、晚到与缺值。覆盖 d 日 09:30 前后到账、半日历、占位、异许可、更正、同序冲突、TTM 缺一期、ROE 回退、PE/PB 非正分母、股本未见、F46 分类未知或过期。当前单位不符或坏形状抛错，外层会把该证券整个基本面组标为 `unavailable`，连同组有效 G3 事实也会消失。生产端在冻结前按键把坏单位、坏证据和坏形状转成明示缺口。定点验收同证券 G3 和其他正常 G2 键仍可读、旧档摘要一致。后续升 `verified_doc` 或 `verified_live` 各有明确批准和证据。

**现有读门与生产证据门。** 当前 `financial_pit()` 只验七项真值、代表披露日、返回日历片段从披露日起连续且含次开盘，以及两个汇总时点不越界。末端覆盖、逐分量版本归属与真实性、首见晚于声称可用、分量间冲突或最新候选并列均超出现有读门。生产端先完成第 2 步核证，证据齐全后读门才对五个新键接受显式空数组，并按原契约读既有键及已归档摘要。

**消费端与并列。** `dimensions.scalar()` 检查目录存在、非空单位、候选可见、单位相等及财务 PIT。来源、本人范围、版本和回执由生产者核证。同 `available_at` 的候选目前依输入顺序，生产端须查明版本次序，证据仍并列且异值即 `data_conflict`。正式生产者只投合格候选，坏版本留明确缺口。G4 资金流、行业相对强度、行业身份及公告风险的原硬拒绝路径照原规则运行。当前 `verify_pending` 会附缺口但仍可能显示值，正式 G2 快照为待核项只保留缺口及原因。研究端仍可保存规范要求的标记和证据。

相关依据见 [快照读入与日报时间](../../src/backend/app/reports/dimensions.py#L148-L205)、[财务证据与标量门](../../src/backend/app/reports/dimensions.py#L264-L365)、[生产端当前 instrument 结构](../../src/backend/app/marketdata/daily_snapshot.py#L174-L190)、[日线报告截止](../../src/backend/app/marketdata/daily_snapshot.py#L41-L43)、[线上切换](../strategies/feature_spec.md#L752-L766)。

## 依赖与并行

- G1/S1 供前复权和 RSI，目录登记与其可并行。PE/PB 只用原始不复权日线，独立证明适用总股本；即使复用权息材料判断送转，也需要各自的生效和可见性证据。
- G3 的 `f.np_yoy_latest` 与五项共用财务版本基础及本人快照标量生产接线。正式冻结接口由同一席持笔，明确各键证据、截点和单键缺口。G3 继续按原 PIT 读门和旧档指针读回，市场状态另验宽度证据。
- G4 维护自己的生产者和读门。F46 的银行、保险身份默认以正式 G4 或单独批准的本人时点分类为准。过渡期可用经批准且当时有效的清单，未知范围仍缺。F44、F47 的相关待核标记保留于研究证据，正式日报只展示缺口与原因。五项可按各自输入完备性分批推进。

## 已定裁定

出处为 2026-12-10 08:38 MST 裁定（`orch/tmux-direction@4c4c84ed`），按 ai.0 非作者复审推荐执行。

| 项 | 选定方案与交付边界 |
| --- | --- |
| ① 登记入口 | **A**。单独用受限入口复用 `import_metadata`，按五键白名单登记五条 `declared`。复审通过后可先实现。供值仍需本人生产与冻结的证据。 |
| ② V5f 与可用输出 | **A，仅限本人实际观察**。合格首见版从实际可用时点起生效，后续更正另存新版本。已标更正却缺前件、回执或实际可见性时留缺。过去的供应商可见版本仍待证，研究 `plrq_only` 不用于正式本人日报。 |
| ③ 派生版本承载 | **B，仅限日报**。同一本人快照冻结计算结果、计算版本、逐分量原料版本引用、回执摘要、可用时间、单位和回退或异常。新快照有新指针及摘要，旧报告沿原指针读取。独立按时点产品或策略仍各按原契约验收。 |
| ④ 标量证据与截点 | **B**。逐分量实际证据齐全才允许普通 `pit_basis` 显式空数组，保留既有七字段及类型。顶层披露日是摘要，各分量分别过适用截点。F42、F47、股本和日线各按第 3 步。 |
| ⑤ 分类与待核 | **默认 A，过渡用 B**。优先正式 G4 或单独批准的本人时点分类。过渡名单须经批准，带适用范围、来源和版本、生效和已知时点、有效期与过期回落规则。名单未覆盖或过期时留缺，确认银行或保险按 F46 规则留空。正式日报的待核项按键留缺，研究端保留规范标记。 |

仍待验证的是 V5b–j 原料、单位和历史覆盖的各自证据，供应商 V5f 更正覆盖与历史可见性，balance、cashflow、capital 正式接线，获准的分类清单及期限，以及正式生成、本人读回、旧档摘要和同证券单键隔离。目录登记与日报供值分别验收。
