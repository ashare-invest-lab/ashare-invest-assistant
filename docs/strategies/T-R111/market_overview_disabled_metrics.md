# T-R111 市场概览三项默认关闭指标出处与评估卡

- `lifecycle: draft`
- `G7: ☐`
- 角色：策略研究员。本卡只整理可审计的候选信号口径，不构成荐股、交易指令或生产开启授权。
- 本卡评估涨跌停统计（本文 §3，T-A219 §5.2 的 `market.overview.limit_counts.enabled`）、数据覆盖率（本文 §4，T-A219 §3.1 的 `market.overview.coverage_threshold.enabled`）和 F25/G-02 大盘环境（本文 §5，T-A219 §7）。
- T-A219 §7.1 MK-04 的三项门控分别为 `market.regime`（本文 §5）、`market.breadth.limit_counts`（本文 §3）和 `market.turnover_total`（T-A219 §5.3，本卡范围之外）。本文 §4 的覆盖率阈值单列于 T-A219 §3.1。
- #359（T-A219）已于 2026-11-22 合入 `main`，合入前的分支头为 `3c209228`。`/market/overview` 字段形状与可空性见 `docs/api-contract.md`，其中 `breadth`、`regime`、`regime_position_range` 可为空。本卡的开启评估和研究建议仍属候选口径。

## 1. 统一时点、来源和禁止前视

观察日 `T` 必须来自交易日历。收盘计算只接受 `trade_date=T`、行情逻辑时点为北京时间 15:00、`fetched_at <= query_as_of` 且满足日线 `FINAL_AFTER=17:10` 的行。盘中行即使在 15:00 后取得也不能改标为收盘行。所有滚动窗口只使用 `available_from <= T` 的记录，任何窗口不得读到 T+1 或之后的值。

盘中模式只能使用同一知识截止、同一来源批次的 `quotes_snapshot`，并且字段来源和本人证书归属已经可解释。收盘模式使用合格的 `daily_bars`。缺字段不是零值，缺行不是停牌，不能跨日拼接，也不能用当前时钟替代 `query_as_of`。

以下来源状态沿用此前 `curl -sS -L -o /dev/null -w '%{http_code}'` 的记录。200 表示 HTTP 探测返回成功状态，规则核验以各条证据为准。403、000 等状态不作为已验证规则证据。

## 2. 公开出处登记

| 编号 | 外部公开来源与用途 | 既有状态 |
|---|---|---:|
| R1 | [上海证券交易所交易规则（2026 年修订）](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)，上证发〔2026〕41号，发布日期 2026-04-24，网页通知一至二及附件1入口；主板风险警示、科创板 20%、无涨跌幅日的附件条款页码未验证 | 200，部分锚点已验证 |
| R2 | [深圳证券交易所交易规则（2026 年修订）](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf)，深证上〔2026〕551号，发布日期 2026-04-24，PDF 第 13–14 页第 3.3.13–3.3.19 条，主板、创业板比例、无涨跌幅日、公式与取整 | 200，锚点已验证 |
| R3 | [深交所风险警示板交易事项指南（2026 年修订）](https://www.szse.cn/lawrules/service/member/t20260630_621404.html)，2026-07-06 起主板风险警示制度调整的生效说明。HTTP 200 和页面超时分别首次记入 `6f6377ea` 和 `75210dc2`（作者日期均为 2026-11-21），实际探测日期【未验证】 | 既有 HTTP 200 记录及页面超时记录，版本和条款锚点未验证 |
| R4 | [北交所交易规则发布页](https://www.bse.cn/jygl_list/200028217.html) | 403，未验证 |
| R5 | [北交所投教问答 PDF](https://www.bse.cn/uploads/6/file/public/202509/20250916143055_4sxt0kkec4.pdf)，文件发布日期 2025-09-16，30%和上市首日、退市整理期首日无涨跌幅说明；扫描 PDF 页码和条款锚点未验证 | 200，扫描 PDF，锚点未验证 |
| R6 | [上交所市场数据文件交换接口规格说明书](https://www.sse.com.cn/services/tradingtech/development/c/10822594/files/2096257019bf484f9b9935fa73f94721.pdf)，3.540 版，2026-06；第 3.11 节及 PDF 第 99–100 页的 `csiYYYYMMDD`/`mktdte` 文件与行情字段 | 200，锚点已验证 |
| R7 | [深交所数据文件交换接口规范目录](https://www.szse.cn/marketServices/technicalservice/interface/index.html)，深市行情字段公开接口入口；目录版本、具体文件名及页码未验证 | 200，锚点未验证 |
| R8 | [中证指数公司沪深 300 指数编制方案](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/000300_Index_Methodology_cn.pdf)，文件名 `000300_Index_Methodology_cn.pdf`，第 4.3 节实时计算、第 12.1–12.2 节代码与发布渠道；发布日期/版本号未验证 | 200，条款锚点已验证 |
| R9 | [上交所指数概览](https://www.sse.com.cn/market/sseindex/overview/)，页面标题“上证系列指数简介”，正文“上证指数体系与多层次蓝筹股市场”段；页面版本/发布日期未标注 | 200，锚点未验证 |
| R10 | [深交所指数编制方案目录](https://www.szse.cn/marketServices/message/index/project/)，深证指数公开编制入口；目录版本、具体方案文件和条款页码未验证 | 200，锚点未验证 |
| R11 | [上交所交易规则（2023 年修订，已失效）](https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/c_20250612_10824490.shtml)，上证发〔2023〕32号，发布日期 2023-02-17，失效规则附件1；历史主板风险警示 5%对应条款页码未验证 | 200，历史规则，锚点未验证 |
| R12 | [深交所风险警示股票问答（2021）](https://www.szse.cn/www/investor/knowledge/stock/deal/t20210127_584469.html)，页面发布日期/版本和历史主板风险警示 5%对应问答段落未验证 | 200，历史问答，锚点未验证 |
| R13 | [北交所交易规则征求意见稿 PDF](https://www.bse.cn/uploads/6/file/public/202604/20260410155845_1uju6jlbe3.pdf)，文件发布日期 2026-04-10，30%、上市首日与退市整理期首日、最小价位单位和停牌条款页码未验证 | 200，征求意见稿，锚点未验证 |
| R14 | [北交所相关条款实施公告转载](https://www.investor.org.cn/zczx/qwzx/hsjysfb/202608/t20260824_929235.shtml)，页面发布日期 2026-08-24；转载正文条款锚点未验证 | 200，转载，锚点未验证 |
| R15 | [北交所相关条款实施公告转载](https://www.investor.org.cn/zczx/qwzx/hsjysfb/202610/t20261019_937859.shtml)，页面发布日期 2026-10-19；转载正文条款锚点未验证 | 200，转载，锚点未验证 |
| R16 | [北交所核心交易规则图解](https://www.investor.org.cn/xxzx/tzzkt/gp/jczs/202610/t20261008_935993.shtml)，页面发布日期 2026-10-08；图解页码/条款锚点未验证 | 200，图文材料，锚点未验证 |
| R17 | [证监会系统转载的 A 股交易新规说明](https://www.csrc.gov.cn/shanghai/c105566/c7643909/content.shtml)，转载页面版本/发布日期及北交所 30%段落锚点未验证 | 200，转载，锚点未验证 |
| R18 | [北交所修订发布交易规则新闻稿转载](https://www.investor.org.cn/zczx/qwzx/hsjysfb/202604/t20260427_908650.shtml)，页面发布日期 2026-04-27；新闻稿具体条款锚点未验证 | 200，转载，锚点未验证 |
| P1 | [Market Breadth Indicators，爱丁堡大学公开论文 PDF](https://www.pure.ed.ac.uk/ws/portalfiles/portal/16837254/Jacobsen_SSRN_id2449344.pdf)，章节“Daily Total Market Advances & Declines”及公式“Percentage Net Advances”；论文版本/发布日期和页码未验证 | 200，锚点未验证 |
| P2 | [Two Centuries of Trend Following，arXiv](https://arxiv.org/abs/1404.3274)，arXiv:1404.3274v1，提交 2014-04-12，摘要段及 17 页说明趋势跟随 | 200，锚点已验证 |
| P3 | [Improving on the Markov-Switching Regression Model，arXiv](https://arxiv.org/abs/2208.11574)，arXiv:2208.11574v1，提交 2022-08-24，摘要段说明 regime detection 与多状态分段 | 200，锚点已验证 |

P1–P3 只能证明文献采用过相近指标或方法。它们不证明本卡阈值对 A 股有效，A 股有效性均为**未验证（待复测）**。交易所接口来源只证明字段公开存在，不证明供应商已完成全市场批次。

## 3. 指标一：涨跌停统计

### 3.1 口径和公式

观察集合 `E_T` 是同一 T 日、同一来源批次中，属于沪深股票、上市状态可在 T 日确认、非停牌、成交量大于零、`close` 与 `pre_close` 完整且可取得 T 日规则版本的行。北交所不进入默认集合。

对 `i ∈ E_T`，按交易所、板块、风险警示状态和上市阶段取得限制比例 `p_i,T`，并取得当日最小价位单位 `tick_i,T`。价格中间量使用 `Decimal`，按规则要求的价位单位取整。

```text
limit_up_price_i   = tick_round(pre_close_i × (1 + p_i,T))
limit_down_price_i = tick_round(pre_close_i × (1 - p_i,T))
limit_up   = count_i(close_i = limit_up_price_i)
limit_down = count_i(close_i = limit_down_price_i)
```

“收盘封板”只表示收盘价等于有效限制价。若需要候选信号“一字板”，另加 `volume>0` 且 `open=high=low=close=limit_up_price`，跌停对称。若需要“触板”，使用 `high=limit_up_price` 或 `low=limit_down_price`，不能把触板数写成封板数。上述一字板和触板是**仓内定义**，R6、R7 只提供所需行情字段。

分母是 `E_T`，但各证券必须同时有有效限制价。停牌、零量、缺规则、缺最小价位单位、`pre_close<=0`、除权除息参考关系不明或无涨跌幅日均不计入涨跌停计数。`E_T` 为空时两个计数为 `null`，不能写 0。缺行不能推断停牌。

### 3.2 阈值和出处

| 参数或门槛 | 候选口径 | 出处与状态 |
|---|---|---|
| 普通沪深主板限制比例 | 按 T 日规则版本读取，不能用统一 ±10% 猜测 | R1、R2，200 |
| 主板风险警示历史段 | 2026-07-05 及以前的历史段为 5% | R11、R12，200，历史规则 |
| 主板风险警示现行段 | 2026-07-06 起按新规则版本读取。R1 的上交所修订说明将主板风险警示由 5% 调整为 10%，R3 说明深交所调整自该日施行。该日期后不得继续硬编码 5% | R1（200）、R3（探测记录与未验证项见 §2） |
| 创业板 | 有价格涨跌幅限制日取 20% | R2，200 |
| 科创板 | 有价格涨跌幅限制日取 20% | R1，200 |
| 北交所 | 单列时取 30%，默认排除，不混入沪深分母 | R5、R13、R16、R17，200；R4 为 403，正式规则条款完整性未验证 |
| 开启门槛 | 来源封板字段，或规则版本、逐证券状态、最小价位单位和同批行情均可追溯；任一缺失时候选输出 `enabled=false`、字段 `null`、`no_source` | 门控见已合入主线的 T-A219。外部规则见 R1–R7，字段形状与可空性见 `docs/api-contract.md` |

交易所没有公开统一的“涨停家数达到多少才算市场信号”阈值。任何数量阈值或情绪分级均为**未验证、待回测**，本卡不设默认数值。

### 3.3 建议

**建议保持关闭，不建议开启。** 可评估开启的前置条件是：取得 T 日逐证券规则版本和生效段，能审计 ST/板块/新股状态、最小价位单位、无涨跌幅日和同批行情，完成来源覆盖与单位复核，并在不含未来数据的回测中预注册计数阈值。缺证时的 `limit_up/limit_down=null` 与 `no_source` gap 见已合入主线的 T-A219。`/market/overview` 的字段形状和可空性见 `docs/api-contract.md`。

## 4. 指标二：数据覆盖率

### 4.1 口径和公式

对同一 T、同一来源批次定义资格池 `Q_T`。`Q_T` 只包含沪深股票，且证券代码、交易所、证券类型、T 日上市状态均能在 `query_as_of` 时点按 PIT 证明。ETF、基金、指数、债券和北交所默认排除。本文概览 `MarketBasis` 计数与宽度分母已按 T-A219 §3.1A 收口。资格池细节、覆盖率阈值和启用开关的研究评估仍属候选口径。

先确定证券身份、T 日上市状态、所选批次和 PIT 时点，再读取行级 `is_suspended`、`volume` 和比较字段 `pct_change` 或 `close/pre_close`。主数据字段须满足 `available_from <= query_as_of`。行情行须属于 `trade_date=T`，按 §1 和 T-A219 §4 选批并满足 `fetched_at <= query_as_of`。收盘行仍须满足北京时间 15:00 的行情逻辑时点及日线 `FINAL_AFTER=17:10`。任何字段都不得读取 T+1 或之后的值，不能用当前时钟替代 `query_as_of`。

- `eligible_T = Q_T`，`basis.eligible` 为该资格池的成员数。
- `observed_T` 为 `Q_T` 中在所选来源批次有 PIT 可见 T 日行的成员，包含停牌、零量和缺比较字段的行。盘中 `batch_id=NULL` 的行不计入。
- `suspended_T` 为 `observed_T` 中规范化 `is_suspended=true` 的成员。`trading_T` 为 `observed_T` 中确认非停牌（`is_suspended=false`）且 `volume>0` 的成员，沿用契约 `trading` 口径。零量非停牌行计入 `observed_T`，排除在 `trading_T` 外。
- `other_observed_T` 为同批有行且既未计入 `trading_T` 也未计入 `suspended_T` 的成员，例如非停牌但零量或缺量、停牌状态未知的有行成员。
- `missing_T = eligible_T − observed_T`，只含在所选批次无合格可见 T 日行的成员，例如缺行或仅有来源批次不可解释的行。零量、状态未知或缺比较字段本身不造成缺行。
- 宽度分母 `N_T` 只计 `trading_T` 中有完整有效 `pct_change` 或 `close/pre_close` 的成员。缺比较字段的行仍计入 `observed_T`。符合正量和非停牌条件时仍计入 `trading_T`，从 `N_T` 和平盘计数中排除，并记 `market.breadth/no_source`。

三个有行子集两两不交。计数满足 `|observed_T| = |trading_T| + |suspended_T| + |other_observed_T|`、`|eligible_T| = |observed_T| + |missing_T|` 及 `N_T ≤ |trading_T| ≤ |observed_T| − |suspended_T|`。

覆盖率为 `coverage_T = |observed_T| / |eligible_T|`，候选成交覆盖率为 `trading_coverage_T = |trading_T| / |eligible_T|`。资格池或所需批次事实缺失时，五项 basis 计数及两种覆盖率均为 `null`。证实资格池为零时，两种覆盖率也为 `null`。不能用样本数、指数成分数、持仓数或成交额反推资格池。

虚构算例中，100 个合资格成员有 80 个成交成员（其中 5 个缺比较字段）、10 个停牌成员、5 个零量非停牌成员和 5 个无可见行成员。因此 `|observed_T|=95`、`|missing_T|=5`、`N_T=75`、`coverage_T=0.95`、`trading_coverage_T=0.80`。

当前主线 `src/backend/app/aggregates/market_overview.py` 的 `_overview` 在判定正量前已累加 `trading`，实现是否符合冻结口径另行验收。

### 4.2 阈值和出处

| 参数或门槛 | 当前口径 | 出处与状态 |
|---|---|---|
| 分母 | `basis.eligible`，即 T 日沪深资格池 `Q_T` 的成员数 | 资格池、排除条件和分母是**仓内定义**；R6、R7（200）仅证明行情字段接口 |
| 分子 | `basis.observed`，即 `Q_T` 中在所选批次有 PIT 可见 T 日行的成员数，含停牌、零量和缺比较字段行 | T-A219 §3.1A。R6、R7（200）不证明供应商覆盖 |
| 比例 | `coverage_T = basis.observed / basis.eligible`，Decimal，范围 `[0,1]` | 资格池、阈值和启用条件仍是本卡研究候选。T-A219 已合入主线，无交易所统一覆盖率标准，**未验证** |
| 成交覆盖率（另列） | 候选 `trading_coverage_T = basis.trading / basis.eligible`，不得替代覆盖率 | 本卡研究候选，分子按 T-A219 §3.1A 为所选批次的非停牌正量成员数 |
| 放行阈值 | 没有外部公开数值；任何候选数值均标**待回测**，本轮不设默认放行值 | 未找到交易所、证监会或指数公司统一门槛，**未验证** |
| 零分母 | `basis.eligible=0` 时两种覆盖率均为 `null`，是否附 `no_source` 仍属本卡候选 gap | T-A219 已合入主线，字段形状与可空性见 `docs/api-contract.md` |

P1 的文献宽度分母是研究定义，不能替代本卡资格池。R6、R7 的公开字段也不能证明某一供应商达到 90%、95% 或 100% 覆盖。

### 4.3 建议

**建议保持关闭，不建议开启。** 可评估开启的前置条件是：有 T 日 PIT 证券主数据、上市状态历史、停牌和零量事实，能证明同一批次的来源完成事实，并在回测中比较不同覆盖率候选阈值的缺失偏差和稳定性。已合入主线的 T-A219 规定 `market.overview.coverage_threshold.enabled=false`。缺失时的 `null`/`no_source` 仍是本卡候选输出。`/market/overview` 的字段形状和可空性见 `docs/api-contract.md`，不得用任意百分比放行或把部分样本外推成全市场。

## 5. 指标三：大盘环境（regime）

### 5.1 候选公式和字段

候选状态只在收盘模式计算，使用已完成的 000300.SH 收盘序列与同一 T 日沪深宽度序列。指数身份可由 R8 证明，指数行情接入、来源归属和窗口完成事实仍需单独证明。

```text
ma_short_T = mean(index_close[T-19:T])
ma_long_T  = mean(index_close[T-59:T])
width_T    = (up_T - down_T) / N_T
width_ma_T = mean(width[T-19:T])
```

候选分类器为：`uptrend` 当 `index_close_T > ma_short_T > ma_long_T` 且 `width_ma_T > 0.50`，`downtrend` 当 `index_close_T < ma_short_T < ma_long_T` 且 `width_ma_T < 0.40`，其余候选为 `range`。防抖候选为连续 2 个交易日满足条件。公式、状态名、窗口和阈值均是**仓内候选定义**，不是交易所或指数公司标准。

与 `docs/strategies/feature_spec.md` 的 F24/F25 和 `docs/strategies/catalog.md` 的 G-02 示例对照，本卡沿用 F24 的沪深有效样本范围，将宽度由上涨家数占比改为净上涨家数占比，`N_T` 按 §4.1 计。本卡沿用 F25 的窗口、阈值数值和 2 日防抖作为待回测候选，指数条件增加收盘价与 MA20 的顺序要求。宽度公式变化后，阈值含义须重新验证。指数有效值下限的 45 根候选沿用 F25，替代 `docs/strategies/system_components_T-R15.md` 的 G-02 原 60 根有效日 K 下限。MA60 的 60 个交易日窗口及宽度至少 15 个有效值的候选继续沿用。

F25 输入字段为 `market.feature_bars_daily.values` 的候选特征、000300.SH 正式收盘和宽度窗口。只有 `computed_at <= query_as_of`、`trade_date<=T`、`feature_catalog.status='verified_live'` 且规则版本完整的特征才可读。盘中不得临时推导 regime，不得沿用前一日，不得在缺证时返回 `range`。

### 5.2 阈值和出处

| 参数 | 候选值 | 状态与出处 |
|---|---:|---|
| 指数 | 000300.SH | R8 200 证明指数编制身份；接入覆盖和 A 股有效性**未验证（待复测）** |
| 价格口径 | 不复权收盘 | 未找到指数公司将本分类器规定为该口径，**未验证** |
| 短均线窗口 | 20 个交易日 | 未找到公开标准，**待回测** |
| 长均线窗口 | 60 个交易日 | 未找到公开标准，**待回测** |
| 宽度均值窗口 | 20 个交易日 | 未找到公开市场宽度标准，**待回测** |
| 上行宽度阈值 | `width_ma_T > 0.50` | 未找到公开阈值，**待回测** |
| 下行宽度阈值 | `width_ma_T < 0.40` | 未找到公开阈值，**待回测** |
| 最少指数有效值 | 45 根 | 未找到公开阈值，**待回测** |
| 最少宽度有效值 | 15 个 | 未找到公开阈值，**待回测** |
| 防抖 | 连续 2 个交易日 | 未找到公开阈值，**待回测** |
| 参考区间 | `uptrend [60,90]`、`range [40,60]`、`downtrend [0,30]` | RC3 仓内配置，无外部出处，**未验证、待回测** |
| 文献采用 | 市场宽度、移动平均或 regime 分段在 P1–P3 中出现 | 仅证明文献采用，A 股有效性**未验证（待复测）** |

阈值、窗口、状态映射和参考区间均没有可直接授权开启的外部出处。P1–P3 不提供本项目数值的 A 股验证。

### 5.3 建议

**建议保持关闭，不建议开启。** 可评估开启的前置条件是：冻结版本化公式和参数，取得可审计的 000300.SH 正式收盘及宽度完整窗口，逐项通过 PIT 检查，并用 A 股历史样本做样本外复测、交易成本和结构变化敏感性分析。关闭时的 `regime=null`、`regime_position_range=null` 与 `no_source` gap 见已合入主线的 T-A219。这两个字段的形状和可空性见 `docs/api-contract.md`，不能据此生成仓位区间或交易动作。

## 6. A 股约束逐条对照

| 约束 | T 日处理 | 外部出处与状态 |
|---|---|---|
| 沪深主板风险警示历史 5% | 2026-07-05 及以前按 5%历史段；只在 T 日生效段匹配时使用 | R11、R12，200，历史规则/问答 |
| 沪深主板风险警示新段 | 2026-07-06 起按新规则版本读取。上交所由 5% 调整为 10%，深交所指南自该日施行调整。不能把历史 5%延续到新段 | R1（200）、R3（探测记录与未验证项见 §2） |
| 创业板 | 有限制日取 20%；无涨跌幅限制日取 `null` | R2，200 |
| 科创板 | 有限制日取 20%；无涨跌幅限制日取 `null` | R1，200 |
| 北交所 | 30%只用于独立 BJ 口径；当前默认排除，不进入沪深宽度分母、涨跌停统计或成交额 | R5、R13、R16、R17，200；R4 403，正式条款未完整核验 |
| 新股上市首日 | 无涨跌幅限制时限制价为 `null`，不计涨停/跌停、触板或一字板。宽度按 §4.1 仅计同批非停牌正量且有完整有效 `pct_change` 或 `close/pre_close` 的合资格成员 | R1、R2 200；北交所 R5、R13 200但 R13 为征求意见稿 |
| 其他无涨跌幅日 | 逐证券按 T 日规则标记，限制价为 `null`，不计涨跌停统计。不能用前一交易日比例补齐 | R1、R2 200；北交所正式条款完整性未验证 |
| 退市整理期首日 | 按交易所规则视为无涨跌幅日，后续日按生效段取值；状态不明时排除并留缺口 | 沪深 R1、R2 200；北交所 R5、R13 200，正式稿条款未完整核验 |
| 停牌、零量 | 不进入有效涨跌停计数和宽度分母；缺行保留为缺口，不能补成平盘 | R6、R7 200 仅证明字段，排除规则为**仓内定义** |
| BJ 20 码门闩 | 默认拦截。单列启用前需同一日两来源同码、排除停牌和零量后仍有至少 20 个不同合法代码，证据可追溯 | R13 等外部规则 200；门闩依据为待合入契约的**仓内审查要求**，不是已验收事实 |

## 7. 结论和未决项

三项均保持默认关闭。涨跌停统计有交易所规则出处，但来源字段、逐证券规则映射和批次覆盖尚未形成可审计闭环。覆盖率只有仓内分母和公式，未找到外部统一门槛。regime 有指数身份和文献采用出处，窗口、阈值、参考区间及 A 股有效性仍未验证。

后续只能以“候选信号”方式复测。任何开启前都必须补齐版本化规则、PIT 可见时点、来源覆盖、A 股样本外回测和缺失偏差审计。未满足条件时，本卡沿用已合入主线的 T-A219 中 `null` 与 `no_source` 的缺证处理，不以默认值、前一日值或当前时间收盘状态替代缺证。
