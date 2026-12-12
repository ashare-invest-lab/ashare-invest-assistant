# T-R116 复盘页指标口径与出处

- `lifecycle: draft`
- `G7: ☐`
- 口径范围：只统计用户本人持仓、自选和已出候选信号的自然积累，不跑全市场。
- 角色：策略研究员。本文只定义模拟跟踪指标，不荐股、不构成交易指令、不承诺收益。依 `docs/api-contract.md:1293` §7.8.4 RV-03，实际成交的 `ReviewOutcomeMetrics` 定稿前须为 `value=null, n=0`，并保留 `outcome_metrics.<名>/no_source`。前端不得用 `TrackingResult` 填充。
- 基准分支为 `origin/main`。路径与行号已在当前工作树核对。表中“主线”描述现有实现，“需后端补”指复盘指标所需字段或计算链。
- 所有 `created_at`、`entry_at`、`exit_at`、`fetched_at` 和证据时间均按带时区的北京时间比较。收盘日线须已入库，且 `fetched_at` 不早于该交易日 15:00、不晚于查询 `as_of`。若使用日快照，沿用 `src/backend/app/marketdata/daily_snapshot.py:25,156` 的 `FINAL_AFTER` 17:10 门槛。触发判定只使用当时已可见的输入。

## 共同分母与价格口径

有效样本只包含 `state=complete` 且所需值非空的观测。`pending` 是尚未到期，`unavailable` 是到期但缺计算数据，`untradable` 是停牌或涨跌停等不可成交，`excluded` 是 `wait`、`forced_hold` 或其他规则排除。以上四类不进入有效样本 `n`，但必须分别计数并展示原因。无结果显示 `unavailable` 数据状态和 gap，不能把缺数当失败。

模拟入场按信号时点固定。盘后取下一交易日开盘价，盘中取交易时段下一根 1 分钟 bar 的开盘价。指定时点已知不可成交记 `untradable`，到期缺数据记 `unavailable` 并保留 gap，均不顺延。主线盘中已锁定该分钟时段，缺分钟 bar 或缺可核实的分钟复权衔接时保留相应 gap，盘中复权收益仍未验证。见 `docs/plan.md:1276,1282-1285` §2.8–2.8.1、`src/backend/app/tracking/engine.py:144-173,206-259,330-338`。

T+1 只约束真实或模拟卖出执行。卖出执行时点不得早于按买入日起算的可卖日，独立 `sellable_at` 需后端补。主线 `TrackingResult.exit_at` 表示建议生成后第 N 个交易日的收盘观察端点，入场、观察端点及命中判定均按各自口径取时。RC1 事件仍按其证据时点记录，买入当日也可触发。见 `docs/plan.md:1276-1277,1282-1285` §2.8–2.8.1、`src/backend/app/tracking/engine.py:34-44,144-170`。

两项 RC1 触发统计共用 `docs/api-contract.md:1415-1419` §7.11.2 T-A26②。盘中仅用未超鲜度门槛且当时可见的不复权最新成交价，事件时点取价格时间戳。收盘后等符合上述可见性条件的当日不复权日线入库，再用 low/high 补判，补判事件时点记当日北京时间 15:00。同日两阈值均满足时，日统计只记止损。持有期间除权除息后，原 `stops` 不自动换算，重新生成前价格触发为 `unknown` 并记 `stops_ex_rights` gap。缺合格价格证据同样记 `unknown` 和对应 gap。

退出是否可成交单独判定。一字涨停锁买，一字跌停锁卖，停牌或缺可成交价时也不得记为卖出成交。RC1 用价格证据记录风控事件与提醒，卖出受阻时仍可凭合格价格证据认定触发。见 `docs/plan.md:849,1284` §2.5.9、§2.8.1。

现行收益口径是主线毛收益。`return_pct`、`benchmark_return_pct` 和 `excess_pct` 使用同一 as-of 的 qfq 序列，原始成交可成交性使用不复权价格。`候选口径（需后端补费用字段）` 才可使用佣金、印花税、过户费和其他费用计算净收益及净超额收益，当前不进入现行指标公式。A 股适用费率和指标效果仍未验证；现有上交所费率页仅作参考。

## 指标表

| 指标 | 计算公式（现行口径、时点与可卖约束） | 所需字段与现有来源（路径:行号） | 小样本处理 | 公开出处 URL 或同类产品做法 | 结论 |
|---|---|---|---|---|---|
| 候选信号命中率 | `wins / n`。`wins` 是 `state=complete` 且 `direction_correct=true` 的条数，`n` 是 `state=complete` 且 `direction_correct` 非空条数。主线按毛 `excess_pct` 判定，买入/加仓要求 `excess_pct > 0`，卖出/减仓要求 `< 0`，持有沿用周期阈值，`wait` 不判定。T+1 只约束卖出执行，触发、观察和命中时点沿各自可见 as-of。 | `Result` 字段见 `src/backend/app/tracking/models.py:14-39`；毛收益计算和超额收益见 `src/backend/app/tracking/engine.py:261-290`；方向判定见 `src/backend/app/tracking/engine.py:76-83,334-351`；聚合见 `src/backend/app/tracking/api.py:95-125`。净费用字段、`sellable_at`、逐项费率和费用金额需后端补。 | `n<5` 的 value 为 `null`，`n<30` 标 `small_sample=true`。 | 同类产品公开定义胜率为盈利交易数除总交易数：[QuantConnect PortfolioStatistics](https://www.quantconnect.com/docs/v2/cloud-platform/api-reference/backtest-management/read-backtest/backtest-statistics)。 | 仓内定义（主线毛收益方向统计已实现） |
| 候选信号盈亏比 | 只取有效 `buy/add/hold` 的毛 `return_pct`，零收益不计。`平均盈利 ÷ abs(平均亏损)`，无亏损为 `null + no_losing_samples`，样本达门槛且有亏损无盈利为 0。主线聚合不扣费用。`候选口径（需后端补费用字段）` 可另行评估净费用版本。 | 主线 `profit_loss` 取毛 `return_pct`，见 `src/backend/app/tracking/service.py:173-197`；聚合入口见 `src/backend/app/tracking/api.py:95-125`；契约定义见 `docs/api-contract.md:1482,1494` §7.11.3 RV-03、T-A27②。费用金额与费率需后端补。 | 沿 `Stat` 规则 `n<5` 为 `null`，`n<30` 为 `small_sample`，缺亏损 gap 不变。 | QuantConnect 将 profit-loss ratio 定义为平均盈利与平均亏损的比值，并展示交易费：[Backtest Statistics](https://www.quantconnect.com/docs/v2/cloud-platform/api-reference/backtest-management/read-backtest/backtest-statistics)。 | 仓内定义（现行公式为毛收益；候选口径（需后端补费用字段）未验证） |
| 候选信号后 N 日表现 | N 取 `1、5、20` 个交易日，结果为 `return_pct` 毛收益和 `excess_pct` 毛超额收益。盘后入场取下一交易日开盘，盘中取下一根 1 分钟 bar 开盘。指定时点不可成交记 `untradable`，到期缺数据记 `unavailable`，均不顺延。`exit_at` 为建议生成后第 N 个交易日的收盘观察端点。T+1 可卖边界只用于卖出执行。 | 主线接口保留 `t1/t5/t20`，见 `src/backend/app/tracking/models.py:60-67`。N 值、结果字段、qfq 与状态见 `docs/api-contract.md:1478-1485` §7.11.3。入场与观察端点见 `docs/plan.md:1276-1285` §2.8–2.8.1、`src/backend/app/tracking/engine.py:144-173,206-259`。费用和独立 `sellable_at` 需后端补。 | 各 N 独立计数，`n<5` 不显示数值，`n<30` 显示 `small_sample`。 | N 值为仓内契约定义。T+1 结算的公开同类说明见 [Investor.gov T+1](https://www.investor.gov/introduction-investing/investing-basics/glossary/settling-securities-transactions-t1)，不据此证明 A 股全部细则。 | 仓内定义（N 为仓内定义，费用与 T+1 执行边界待补） |
| 止损触发统计 | 对有明确 `stop_loss` 的买入/持有计划，盘中以新鲜不复权最新价 `last <= stop_loss` 判定，收盘日线入库后用当日 `low <= stop_loss` 补判。两阈值同日均满足只记止损。沿用共同 RC1 的事件时点和除权除息后 `unknown + gap` 规则，统计 `triggered / eligible`。实际卖出另看 T+1 可卖边界及成交条件，跌停锁卖、停牌或缺可成交价均不记成交。 | 契约见 `docs/api-contract.md:1415-1419` §7.11.2 T-A26②。主线原价读取与触发判定见 `src/backend/app/risk/rc1.py:231-271,316-373`。复盘的触发事件、命中价、退出可成交状态和事件快照的投影需后端补。 | `eligible<5` 显示 `null` 和原因。`eligible` 只含阈值有效且证据足以判定的观测，`unknown` 与 gap 单列。卖出受阻状态单列。 | 未找到可直接证明本项目规则的公开出处，外部同类产品通常记录 stop/take-profit 事件。 | 未验证，不建议默认启用 |
| 止盈触发统计 | 对有明确 `take_profit` 的买入/持有计划，盘中以新鲜不复权最新价 `last >= take_profit` 判定，收盘日线入库后用当日 `high >= take_profit` 补判。同日也满足止损时只记止损。沿用共同 RC1 的事件时点和除权除息后 `unknown + gap` 规则，统计 `triggered / eligible`。实际卖出另看 T+1 可卖边界及成交条件，跌停锁卖、停牌或缺可成交价均不记成交。 | 契约见 `docs/api-contract.md:1415-1419` §7.11.2 T-A26②。主线原价读取与触发判定见 `src/backend/app/risk/rc1.py:231-271,316-373`。复盘的触发事件、命中价、退出可成交状态和事件快照的投影需后端补。 | `eligible<5` 显示 `null` 和原因。`eligible` 只含阈值有效且证据足以判定的观测，`unknown` 与 gap 单列。卖出受阻状态单列。 | 未验证，未找到可直接证明本项目规则的公开 URL。 | 未验证，不建议默认启用 |
| 违反自身计划次数 | 现行只按 RC6 两项投影。计划版本有效期为半开区间 `[生效时刻, 被替代/关闭时刻)`，与 `executed_at` 比较。同方向计划内累计未冲正/未撤销成交数量 **>** 计划数量才触发 `qty_over_plan`，等于不触发，每个版本和检查只记一次。没有同方向计划时才判 `opposite_side`。仅有日期的成交按当日 15:00 比较，当日版本有变更则该笔 `unknown + gap`，不出 flag。RC6 启用时，已知触发优先为 `triggered`，同时保留 flag 和 gap；无已知触发且有缺口时才记 `unknown`。 | 两项判定见 `docs/api-contract.md:1504-1505` §7.11.3 T-A33⑥⑦，状态优先级见 §7.11.2 `docs/api-contract.md:1429`、`src/backend/app/risk/evaluation.py:424-456`。主线版本选择与累计见 `src/backend/app/feedback/plans.py:87-123,152-164,195-244`，库表投影见 `src/backend/app/feedback/plan_source.py:58-182`。计划违反事件持久化、完整 qty/price 可执行投影及扩展项需后端补。 | `eligible_trades<5` 不显示比率，次数可显示但注明样本不足。因缺字段无法判定的观测列 `unavailable`，已知违反仍按对应 flag 去重计数。 | 未验证，未找到同类产品对“自身计划违反”的统一公开定义。 | 仓内定义（RC6 两项投影已有，事件链和扩展项待后端补） |
| 分策略汇总 | 按不可变 `strategy_version_id` 分组，分别计算命中率、盈亏比、N 日表现、止损/止盈触发和计划违反。观测唯一键为 `(suggestion_id, strategy_version_id, horizon_days)`，同一建议多个实例只保留一条，不跨策略合并。收益沿现行毛收益口径。 | 版本聚合表见 `src/backend/app/db/tables/strategy.py:266-297`；建议绑定与去重见 `src/backend/app/tracking/service.py:136-166`；事件明细需后端补。 | 每个策略版本独立执行 `n<5`、`n<30` 规则，不用总记录数替代有效 n。 | 同类产品提供按策略/回测结果的胜率和盈亏比汇总：[QuantConnect Backtest Results](https://www.quantconnect.com/docs/v2/cloud-platform/backtesting/results)。 | 仓内定义（策略聚合已有部分字段） |
| 分周期汇总 | 按策略声明周期分组，做 T `intraday_t→1`、短线 `short→5`、波段 `swing→20`、中长线 `long→20` 个交易日。多周期版本没有唯一声明时跳过并记 gap，不能取数组首项。每组沿用毛收益、qfq、可见时点和状态分母规则，T+1 只约束卖出执行。 | 映射与多周期回退参考 RC5，见 `docs/api-contract.md:1500` §7.11.3 T-A33②（T-A36、T-A37）。结果仅有 `horizon_days`，见 `src/backend/app/tracking/models.py:14-19`。策略声明周期绑定与分组字段需后端补。 | 每个周期独立标记 `small_sample`，不跨周期合并凑 n。 | 周期值为仓内契约定义，未找到能证明本项目映射的外部 URL。 | 仓内定义（多周期完整投影未实现） |
| 样本量与窗口展示 | 复盘页窗口取用户填写的 `period_start` 至 `period_end` 闭区间，`Stat.window` 为 `YYYY-MM-DD/YYYY-MM-DD`。窗口内有效观测仍受 `as_of` 可见性截断，`n<5` 的比率和均值为 `null`，`5≤n<30` 有值时标 `small_sample`，`n≥30` 才作常规描述。 | 复盘窗口见 `docs/api-contract.md:1237,1258,1267` §7.8.1–7.8.2 及 `src/backend/app/reviews/service.py:520,694-700`。策略模拟聚合的展示门槛见 `src/backend/app/tracking/service.py:507-515`。`src/backend/app/strategy/reviews.py:178,190-194` 的 `120 trading days` 字面量仅供 G6 触发率与覆盖率的空值占位。120 日研究窗口的数值仍未验证。 | 以上规则是展示门槛，不为显示而虚增 n，不把 `pending/unavailable/untradable/excluded` 计入有效 n。 | `n>=30` 仅为统计经验法则，A 股有效性未验证，不把它写成收益保证。 | 未验证 |
| 状态与可见时点审计 | 对每条观测保存建议生成、入场、退出、数据快照 `as_of`、首次可见时间、交易日历和证据哈希。任何在触发或观察时点不可见的数据都不得进入公式。停牌、涨停锁买、跌停锁卖进入 `untradable`，`wait/forced_hold` 进入 `excluded`，日历缺失或复权桥缺失进入 `unavailable`。 | 交易日历和 `fetched_at` 截断见 `src/backend/app/tracking/service.py:62-108,121-133`；结果证据与 gap 见 `src/backend/app/tracking/models.py:34-39`；状态计数见 `src/backend/app/tracking/api.py:115-125`。费用、`sellable_at` 和事件快照需后端补。 | 无法证明可见时点即不计有效样本，保留 gap 和状态计数。 | 主线契约 `docs/api-contract.md:1480-1484` §7.11.3 规定 `pending/unavailable/untradable/excluded` 的处理，外部 URL 未验证。 | 仓内定义（主线已有大部分状态保护，可见性审计链待补） |

## 主线现状与待实现边界

- 主线已实现建议级 1、5、20 交易日结果结构、交易日历、北京时间收盘可见性、qfq 结果字段、原始价格证据、停牌/涨跌停/`wait`/`forced_hold` 状态和策略级匿名聚合。
- 主线 `return_pct` 为毛收益，`cost_applied` 可为 `false`。逐笔费用与费率快照、独立 `sellable_at`、计划违反事件持久化仍需后端补。主线已有 RC1 判定和 worker 写入风控事件的路径，见 `src/backend/app/risk/worker.py:109-146`、`src/backend/app/risk/events.py:120-136`。RC1 从触发到复盘投影的事件链、同日汇总及指标效果仍未验证。RC6 已有两项投影，历史覆盖不完整时保留 gap。
- §7.11.2–7.11.3 的草案条款与本页的候选口径仍待验收。T-R112 `#383@3fd9c9fc` 与 T-R115 `#403@7e6e3a99` 的提交尚未进入本页核对的主线，T-R115 仅作验证计划参考。
- 展示文案统一使用“候选信号”和“模拟，不代表实际收益”。不输出荐股结论，不跑全市场规则有效性检验。

## 需后端补字段清单与计数

需后端补 7 项，按评审合并同类项排列。

- P1：`sellable_at` 与 T+1 卖出执行约束；净收益费用拆分与费率快照（先由架构师裁定契约）；可见时点审计链。
- P2：策略版本分组与周期映射；止损与止盈触发事件的复盘投影；计划违反事件与计划版本 qty/price 可执行投影；A 股适用费率与指标效果。

按 10 行指标的结论逐行计数，有据 0、仓内定义 7、未验证 3。补字段清单只计待补项。
