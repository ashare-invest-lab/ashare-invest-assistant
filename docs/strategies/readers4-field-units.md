# #622 四表字段单位核对（STRAT-R4-UNITS）

- 对象：PR #622 `docs/contracts/readers-4-write.md`@`8247311a`（下称「#622」）§4.4 的四张版本表：资金流 `market.fund_flow_versions`、财务 `market.financial_report_versions`、因子 `market.factor_value_versions`、公告 `market.announcement_versions`。
- 来源范围：仅麦蕊**公开文档页**（[沪深数据 hsdata](https://www.mairuiapi.com/hsdata)、[因子数据 factordata](https://www.mairuiapi.com/factordata)，北京 12-01 22:37 用 curl 取页面，HTML sha256 分别为 `5bcead3f35d9beb2cede2bf270cf87267aaf7c7054ff598ac0cbc5a4afa95ec8`、`8b3b400394cf2fabcba9dac0e14eb40ae048dc53347eb66c2e9dc77cd1580edc`）与仓库文档（主线 `b34e0cfb`，另引 #622@`8247311a`、#617@`4bd53e0d` 分支文件）。**未调麦蕊 API、未用证书、未读 `.env`。**
- 判定规则：
  - 「已定」：公开字段说明或仓库实测登记原文写明了单位（或明确无数值单位）。
  - 「未验证」：只有字段名或中文含义、没有单位原文；演示样例的数值比例只算线索，不据此定单位。
  - 「冲突待裁」：公开文档与仓库、或仓库两处说法不一致，两边原文都列出，不替裁。
- 「契约单位」指 #622 和 `docs/api-contract.md` 要求的入库目标单位，不是源端单位。状态只看**源端单位**是否有证。
- 本文只做研究登记：不改 `src`、不改契约、不启用任何策略。

## 1. 主表（#622 四表字段）

| 表名 | 字段 | 单位（契约目标 → 源端证据） | 出处 | 状态 |
| --- | --- | --- | --- | --- |
| 资金流 | `amount`（当日成交额） | 目标元 → 资金流两个端点的字段表里没有当日总成交额字段；本表的源字段还没定 | 目标：`docs/api-contract.md:710`；源：[资金流向 区间](https://www.mairuiapi.com/hsdata#api-273)、[单日](https://www.mairuiapi.com/hsdata#api-353)；#622:359 | 未验证 |
| 资金流 | `main_net` | 目标元 → 源为四字段和 `zmbtdcje+zmbddcje−zmstdcje−zmsddcje`，四个原始字段都没写单位；另见 §3 冲突 C1 | `docs/api-contract.md:710`；`docs/strategies/feature_spec.md:292`（「单位与盘后定稿时间仍缺证」）；[因子 资金面](https://www.mairuiapi.com/factordata#factor-323-fields) | 冲突待裁 |
| 资金流 | `super_large_net` | 目标元 → `zmbtdcje − zmstdcje`，源字段只写「主买/主卖特大单成交额」，没有单位 | `docs/api-contract.md:710`；[区间](https://www.mairuiapi.com/hsdata#api-273)；`docs/handover/team/reports/T-B81.md:8`（「单位/大单阈值/定稿时间未闭合」） | 未验证 |
| 资金流 | `large_net` | 目标元 → `zmbddcje − zmsddcje`，源字段只写「主买/主卖大单成交额」，没有单位 | 同上 | 未验证 |
| 资金流 | `medium_net` | 目标元 → `zmbzdcje − zmszdcje`（「主买/主卖中单成交额」），没有单位，也未见映射实测 | `docs/api-contract.md:710`；[区间](https://www.mairuiapi.com/hsdata#api-273)；`docs/handover/team/reports/T003-mairui-capability.md:62` | 未验证 |
| 资金流 | `small_net` | 目标元 → `zmbxdcje − zmsxdcje`（「主买/主卖小单成交额」），没有单位，也未见映射实测 | 同上 | 未验证 |
| 资金流 | `main_net_pct` | 目标为百分数 → 源端没有这个字段；分母（因此单位口径）待补测 | `docs/api-contract.md:710`；#622:359（「占比分母 未验证」） | 未验证 |
| 资金流 | `zmbtdcje`（审计原值） | 公开原文「主买特大单成交额」，`number`，没有单位 | [区间](https://www.mairuiapi.com/hsdata#api-273)、[单日](https://www.mairuiapi.com/hsdata#api-353)；`docs/handover/team/reports/T-B81.md:8`（「原始单位」） | 未验证 |
| 资金流 | `zmbddcje`（审计原值） | 公开原文「主买大单成交额」，没有单位 | 同上 | 未验证 |
| 资金流 | `zmstdcje`（审计原值） | 公开原文「主卖特大单成交额」，没有单位 | 同上 | 未验证 |
| 资金流 | `zmsddcje`（审计原值） | 公开原文「主卖大单成交额」，没有单位 | 同上 | 未验证 |
| 财务 | `revenue` | 目标元（累计） → `income.yysr`「营业收入」、`yyzsr`「营业总收入」都没写单位；映射未裁 | `docs/api-contract.md:708`；[利润表](https://www.mairuiapi.com/hsdata#api-256)；#622:360（U5） | 未验证 |
| 财务 | `revenue_yoy_pct` | 目标为百分数 → `pershareindex.zyyrsrzz`「主营收入同比增长」，没有单位 | `docs/api-contract.md:708`；[财务主要指标](https://www.mairuiapi.com/hsdata#api-258) | 未验证 |
| 财务 | `net_profit` | 目标元（累计） → 仓库写 `income.gsmgsyzzdjlr`「已实测；单位为元（麦蕊已把百万元换算成元）」；#622 写「源币种与单位映射 未验证（U5）」；公开页 `jlr`、`gsmgsyzzdjlr` 都没写单位。见 §3 C2 | `docs/strategies/feature_spec.md:441`、`:442`；`docs/plan.md:1386`；#622:360；[利润表](https://www.mairuiapi.com/hsdata#api-256) | 冲突待裁 |
| 财务 | `net_profit_yoy_pct` | 目标为百分数 → `pershareindex.jlrzz`「净利润同比增长」、`gsmgsyzzdjlrzz` 都没写单位；F22 是自算（×100，pct），不是源字段 | `docs/api-contract.md:708`；[财务主要指标](https://www.mairuiapi.com/hsdata#api-258)；`docs/strategies/feature_spec.md:298`–`:300` | 未验证 |
| 财务 | `deducted_net_profit` | 目标元 → `income.jlrhfcjcx`「净利润(扣除非经常性损益后)」，没有单位 | [利润表](https://www.mairuiapi.com/hsdata#api-256)；`docs/mairui-verified.md:134` | 未验证 |
| 财务 | `eps` | 目标元/股 → `jbmgsy`「基本每股收益」、`xsmgsy`「稀释每股收益」，没有单位；基本或稀释也未定 | `docs/api-contract.md:708`；[利润表](https://www.mairuiapi.com/hsdata#api-256)、[财务主要指标](https://www.mairuiapi.com/hsdata#api-258)；`docs/strategies/feature_spec.md:574` | 未验证 |
| 财务 | `bvps` | 目标元/股 → `pershareindex.mgjzc`「每股净资产」，没有单位 | [财务主要指标](https://www.mairuiapi.com/hsdata#api-258) | 未验证 |
| 财务 | `roe_pct` | 目标为百分数 → `jzcsyl`、`jqjzcsyl`、`tbjzcsyl`（净资产收益率三种口径）都没写单位 | [财务主要指标](https://www.mairuiapi.com/hsdata#api-258)；`docs/contracts/finance-inputs.md:17`（B10 自算，单位 pct） | 未验证 |
| 财务 | `gross_margin_pct` | 目标为百分数 → `xsmlv`「销售毛利率」、`mlv`「毛利率」，没有单位 | [财务主要指标](https://www.mairuiapi.com/hsdata#api-258) | 未验证 |
| 财务 | `debt_ratio_pct` | 目标为百分数 → `pershareindex.zcfzl`「资产负债比率」没有单位；派生所需的 `balance.fzhj`、`zczj` 也没写单位 | [财务主要指标](https://www.mairuiapi.com/hsdata#api-258)、[资产负债表](https://www.mairuiapi.com/hsdata#api-255)；`docs/strategies/feature_spec.md:444`（「数值关系未核」） | 未验证 |
| 财务 | `operating_cash_flow` | 目标元（累计） → `cashflow.jyhdcsdxjlxj`／`jyhdcsdxjlje` 都没写单位；同一张表只有 `xzyhyhkjzje` 写了「(万元)」。两字段的会计位置有冲突，见 §3 C3 | [现金流量表](https://www.mairuiapi.com/hsdata#api-257)；`docs/strategies/feature_spec.md:445`；`docs/handover/team/reports/T-R12-rulings.md:10`、`:13` | 冲突待裁 |
| 财务 | `currency` / `amount_unit` | 可空文本 → 源响应没有币种或单位字段 | #622:360；`docs/mairui-verified.md:134`（「字段表里都**没有**币种、单位字段」）、`:142`（V5h 待填） | 未验证 |
| 因子 | `value` | 按因子定义 → 公开页给了 59/85 个因子的单位或取值说明，26 个没有；生产因子集逐个单位尚未登记，见 §2 | [因子数据](https://www.mairuiapi.com/factordata)；`docs/api-contract.md:712`（【待 T003 补测】）；#622:361（U6） | 未验证 |
| 因子 | `unit` | 可空文本 → `/factor/list` 有元数据字段 `unit`「单位」，但取值没有逐项登记 | [factor/list](https://www.mairuiapi.com/factordata#factor-317-fields)；#622:361 | 未验证 |
| 因子 | `market_rank` | 整数名次 → `/factor/rank` 的 `rank`（int）「名次」，「对当日有效样本按 direction 排序；null 不入榜」；样本数 N 的口径没有原文 | [factor/rank](https://www.mairuiapi.com/factordata#factor-331-fields)、[计算方法](https://www.mairuiapi.com/factordata#factor-331-calc)；#622:361（「排名方向与样本数 未验证」） | 未验证 |
| 因子 | `market_rank_pct` | 目标为全市场分位（百分数） → 公开页没有截面排名百分比；`/factor/percentile` 是「0–100 历史分位」（单券历史窗口），不是全市场截面 | [factor/percentile](https://www.mairuiapi.com/factordata#factor-334-fields)；`docs/handover/team/reports/T-A08.md:69`；`docs/api-contract.md:712` | 未验证 |
| 公告 | 全部业务字段 | 没有数值单位：`jb`「级别」、`lx`「类型（0-其他，1-财报类）」是分类码；契约只存原始文本 | [交易所公告](https://www.mairuiapi.com/hsdata#api-295)；#622:362 | 已定 |

**主表统计（28 行）：已定 1／未验证 24／冲突待裁 3。**

「#622:行号」均指 PR #622 head `8247311a` 中 `docs/contracts/readers-4-write.md` 的行号。#622 自列的单位未验证条目是：`:351` 通则；`:359` 资金流（U4，`:391`）；`:360` 财务（U5，`:392`）；`:361` 因子（U6，`:393`）。`:362` 公告明定「无数值单位」。#617@`4bd53e0d` 的 `docs/contracts/daily-report-inputs.md:240`（U06）和 `:246`（U12）是同一组缺口。

公开页上，单位一般写在单个字段的说明里，全页没有统一的单位约定。旁证（端点不同，不能替代 #622 指定的端点）：

- [财务指标 /hscp/cwzb](https://www.mairuiapi.com/hsdata#api-44) 逐项标了单位，例如「净资产收益率(%)」「资产负债率(%)」「销售毛利率(%)」「扣除非经常性损益后的净利润(元)」「每股净资产_调整后(元)」。
- [近一年各季度利润 /hscp/jdlr](https://www.mairuiapi.com/hsdata#api-41) 标「营业收入（万元）」。
- [近一年各季度现金流 /hscp/jdxj](https://www.mairuiapi.com/hsdata#api-42) 标「经营活动产生的现金流量净额（万元）」。

所以「麦蕊同类科目」在不同端点上可能用元，也可能用万元。#622 端点的单位必须逐端点核实。

## 2. 附表：麦蕊公开因子单位（因子表 `value`，共 85 个）

| 类别 | 公开页写明单位或取值（已定） | 公开页未写单位（未验证） | 出处 |
| --- | --- | --- | --- |
| 估值 valuation | `pe_ttm`、`pb`、`ps_ttm`、`pcf_ttm`（倍）；`graham_value`（元）；`price_vs_graham`（%） | `ev_ebitda`（另见 C4）、`peg` | [估值](https://www.mairuiapi.com/factordata#factor-319-fields) |
| 质量 quality | `roe_ttm`、`roa_ttm`、`gross_margin`、`net_margin`、`debt_ratio`（%）；`asset_turnover`（次） | `current_ratio`、`accrual_ratio` | [质量](https://www.mairuiapi.com/factordata#factor-320-fields) |
| 成长 growth | `rev_yoy`、`rev_cagr_3y`、`profit_yoy`、`profit_cagr_3y`、`eps_yoy`、`eps_cagr_3y`（%） | `rev_profit_scissors` | [成长](https://www.mairuiapi.com/factordata#factor-321-fields) |
| 动量 momentum | `momentum_5d/20d/60d/120d`、`high52_distance`、`ma_deviation`（%） | `rs_20d` | [动量](https://www.mairuiapi.com/factordata#factor-322-fields) |
| 资金 capital | `north_5d_net`、`north_20d_net`、`main_5d_net`、`main_20d_net`、`big_order_net_5d`（元）；`north_holding_ratio`（%） | `flow_5d_ratio`、`flow_20d_ratio` | [资金](https://www.mairuiapi.com/factordata#factor-323-fields) |
| 信号 signal | `macd_signal`、`ma5_ma20_cross`、`ma20_ma60_cross`、`kdj_signal`、`boll_position`、`ma_trend`、`volume_price_divergence`（枚举）；`boll_squeeze`（bool） | `volume_ratio`、`rsi_14` | [信号](https://www.mairuiapi.com/factordata#factor-324-fields) |
| 风险 risk | `volatility_20d`、`volatility_60d`、`max_drawdown_252d`（%） | `beta_252d`、`sharpe_252d`、`var_95` | [风险](https://www.mairuiapi.com/factordata#factor-325-fields) |
| 分红 dividend | `dividend_yield`、`payout_ratio`、`dividend_growth_3y`、`dividend_avg_3y`（%）；`dividend_continuous_years`（年数） | — | [分红](https://www.mairuiapi.com/factordata#factor-326-fields) |
| 规模 scale | `total_market_cap`、`float_market_cap`（元）；`float_ratio`、`turnover_20d_avg`（%）；`cap_scale`（档位枚举） | `amihud_20d` | [规模](https://www.mairuiapi.com/factordata#factor-327-fields) |
| 情绪 sentiment | `limit_up_count_20d`、`limit_down_count_20d`、`dragontiger_count`（次数）；`recent_event`（枚举）；`event_date`（YYYYMMDD） | `attention_score`（0–100）、`event_impact`（-100~100）、`limit_up_streak`、`seal_ratio`、`seal_to_float`、`limit_up_break`、`pre_auction_volume_ratio` | [情绪](https://www.mairuiapi.com/factordata#factor-328-fields) |
| 日内 intraday | `intraday_vol_20d`、`intraday_parkinson_20d`、`vwap_deviation_20d`（%） | `overnight_gap_20d`、`intraday_momentum_20d`、`intraday_amplitude_20d`、`intraday_turnover_ratio_20d`、`intraday_skew_20d` | [日内](https://www.mairuiapi.com/factordata#factor-354-fields) |

**附表统计（85 个）：已定 59／未验证 26；其中 `ev_ebitda` 的 ID 冲突见 C4。**

附表只是公开文档的说法。#622 要求按「生产因子集逐 ID、逐版本」登记单位，所以主表的 `value`、`unit` 仍记为未验证。

## 3. 冲突待裁（两边原文并列，不替裁）

- **C1 资金流四字段和与 `main_20d_net`（关系到 `main_net` 的单位）**
  - 公开因子页说法：`main_20d_net` 原文为「主力 20 日净流入，元」，计算方法为「近 N 日主力净流入之和 = Σ(特大+大主买 − 特大+大主卖)」，原料是这四个字段。照此，四字段应当以元计。出处：[资金](https://www.mairuiapi.com/factordata#factor-323-fields)、[计算方法](https://www.mairuiapi.com/factordata#factor-323-calc)。
  - 仓库说法：`docs/handover/team/reports/T-B81.md:8` 记录四字段和与内置 `main_20d_net` 相差约 15 亿（原始单位），「不能等同替代」，「单位/大单阈值/定稿时间未闭合」；`docs/strategies/feature_spec.md:292` 写「单位与盘后定稿时间仍缺证」。
  - 附带：`docs/mairui-fit-matrix.md:32` 写「四字段已实测并定稿；单位、大单阈值未验证」。这里的「定稿」与 T-B81 的「定稿时间未闭合」措辞也不一致，属于定稿问题，不计入单位统计。
- **C2 财务金额的源单位（`net_profit`）**
  - 仓库实测说法：`docs/strategies/feature_spec.md:441` 记录 `income.gsmgsyzzdjlr` 的两只样本与巨潮公告逐分相等，「已实测；单位为元（麦蕊已把百万元换算成元）」；`docs/plan.md:1386` 写「金额一律按人民币“元”处理……已实测」。
  - #622 说法：`:360` 写「源币种与单位映射 **未验证**（U5）」。
  - 公开页说法：利润表各字段都没写单位。
  - 有两点没查清：样本级实测能否推广到全部 `income` 字段及银行、保险；`net_profit` 应映射 `jlr` 还是 `gsmgsyzzdjlr`。
- **C3 经营现金流字段的位置（`operating_cash_flow`）**
  - 公开页：[现金流量表](https://www.mairuiapi.com/hsdata#api-257) 把 `jyhdcsdxjlje`「经营活动产生的现金流量净额」排在「经营活动现金流出小计」之后（主表位置），把 `jyhdcsdxjlxj`「经营活动产生现金流量净额」排在净利润、存货等补充资料项之后。
  - 仓库：`docs/handover/team/reports/T-R12-rulings.md:13` 写 `xj`「即主表『经营活动产生的现金流量净额』」，并推测 `je` 是补充资料（自注「推测，未核实」）。
  - 两字段的单位都没有原文。同一张表里的 `xzyhyhkjzje` 标「(万元)」，`/hscp/jdxj` 的同名科目也标「（万元）」。
- **C4 因子 ID**
  - 公开页：[估值](https://www.mairuiapi.com/factordata#factor-319-fields) 写的是 `ev_ebitda`「企业价值倍数（第三步）」。
  - 仓库：`docs/mairui-fit-matrix.md:33` 写「ev_ebit 与文档写的 ev_ebitda 不一致」，T003 GAP6/7（`docs/handover/team/reports/T003-mairui-capability.md:217`–`:218`）也有记载。
  - 实际返回的 ID，其单位和口径都待登记。

## 4. 仍需人类或后端补证的点（不在本单动手）

- 资金流原始金额的单位、分档阈值、`main_net_pct` 的分母，以及 `amount` 的源字段（对应 U4）。
- 财务各端点（`/hsstock/financial/*`）的单位，逐端点核实（含银行、保险）；`net_profit`、`eps`、`roe_pct` 等的源字段映射（对应 U5）。
- 生产因子集逐 ID 的单位，排名方向和样本数 N，`market_rank_pct` 的公式（对应 U6）。
- 以上都要等真实返回登记后才能改成「已定」。真调麦蕊须经总管理员汇总、由人类确认。本单未调用。
