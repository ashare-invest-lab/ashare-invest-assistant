# S-02 短线·超跌反弹 `st_oversold_rebound` — 策略卡 v1

> 草稿 · `lifecycle=draft` · G1–G6 待执行器实跑 · G7 未执行
> 本版用 T 日 RSI 与收复前一有效日高点确认企稳，采用固定比例止损与固定 5 个交易日时间止损。

## 1. 身份

`st_oversold_rebound` · `reversal` · `short`（短线）· 用户挂载策略。

## 2. 来源

通用规则组合，来源为内部 T-R16 草稿。保留短期累计跌幅、收盘企稳及比例止损。原稿差异见 §9.1。出处见 `docs/strategies/T-R16/S-02_st_oversold_rebound.md:9–15,26–43,63–74`。

## 3. 假设与证伪

短期急跌后，收盘收复前一有效日高点，可能反映短期抛压缓解。保留以下研究判据，效果未验证。

- 样本外与同跌幅、同板块且未收复前一有效日高点的对照相比，随后 3 个交易日的成本后超额中位数没有改善。
- 样本外 3 个交易日的成本后超额中位数不高于零，以中证全指为基准。观察长度和零阈值见原稿，基准备选见原稿验证节，基准覆盖未验证。出处见 `docs/strategies/T-R16/S-02_st_oversold_rebound.md:9–11,45–46`。

## 4. 标的范围

v1 只覆盖用户当时的「持仓 ∪ 自选」，仅含沪深主板、创业板、科创板 A 股股票。北交所、CDR、ETF、转债及已退市标的排除。停牌、ST/*ST、退市整理、上市日数不足及风险状态未知按 §5–6、§17 处理。风险警示或退市整理的买入限制与持仓退出分开评估。全市场扫描另立项，不属本卡。自选仅 6 只是架构评审引用（`out.txt:225–231`），未验证。出处见 `src/backend/app/signals/screen.py:19–45`、`src/backend/app/signals/service.py:1337–1350,1363–1371`、`/workspace/team/reports/STRAT-CARDS-1209-REVIEW-arch.md:49–51`。

## 5. 数据、时点、单位、复权与预热

使用正式日线、时点可见的复权因子、证券主数据和交易日历。T 日盘后按北京时间冻结快照。收盘行须满足本行交易日 15:00 ≤ `fetched_at` ≤ 求值时点，正式日快照使用的收盘行还须在该交易日 `FINAL_AFTER` 17:10 或之后取得；输入 `available_at` 也须不晚于求值时点。价格比较用 `qfq@as_of`，成交额及限价不复权。缺预热、复权因子、有效 T 日 K 线或核心键时，记 `insufficient_data`，不补零或前向填充。出处见 `docs/strategies/backtest_gate.md:73–82`、`src/backend/app/marketdata/daily_finality.py:11–31`、`src/backend/app/features/pipeline.py:137–178,189–224`。

入场至少 30 根有效日 K（原稿 §5），Wilder RSI 最少 28 根并从固定可见起点重算（F20）。T 日必须有效，确认停牌日跳过，未知缺口保留缺失。

| 特征 | 复权 | 预热参考（根） | 可见时点（北京时间） | 数据集、单位与核实状态 |
|---|---|---:|---|---|
| `f.close_qfq` | qfq | 30 | T 日盘后正式数据可见后 | 日线收盘价与可见复权因子，元/股（F16，`verified_doc`） |
| `f.high_qfq` | qfq | 2 | T 日盘后正式数据可见后 | 日线最高价与可见复权因子，元/股（F17，`verified_doc`） |
| `f.low_qfq` | qfq | 6 | T 日盘后正式数据可见后 | 日线最低价与可见复权因子，元/股（F18，`verified_doc`） |
| `f.rsi14` | qfq | 28 | T 日盘后正式数据可见后 | Wilder RSI(14)，0–100（F20，`verified_doc`）。现行代码 `loss == 0`（含 `gain == 0` 全平盘）返回 100，全平盘不满足 `f.rsi14 < p.rsi_os` |
| `f.amount` | none | 21 | T 日盘后正式数据可见后 | 日线成交额，元（F19，`verified_doc`）。T 日及前 20 根有效 K 的成交额 |
| `f.list_days` | none | — | 待裁定 A/B | 上市日和日历，交易日（F13，`verified_doc`）。A 取 T−1 已可见主数据，门槛边界可能仍被挡；B 取分析前可见 T 日主数据，达到门槛可继续评估 |
| `f.is_st` | none | — | 待裁定 A/B | 风险警示标记（F14，`declared`，历史未验证）。A 保留 T−1 戴帽状态；B 可及时反映 T 日戴帽/摘帽 |
| `f.is_delisting_period` | none | — | 待裁定 A/B | 上市状态（F15，`declared`，历史未验证）。A 保留 T−1 状态；B 可及时反映 T 日进入退市整理 |
| `f.is_suspended` | none | 1 | T 日盘后正式数据可见后 | 日线停牌标记（F49，`verified_doc`），缺行或缺标记不推断停牌 |
| `f.limit_up_price` | none | — | T 日适用规则及参考价可见后 | 不复权涨停价，元/股（F35，`verified_doc`） |
| `f.limit_down_price` | none | — | T 日适用规则及参考价可见后 | 不复权跌停价，元/股（F36，`verified_doc`） |
| `f.limit_locked_up` | none | 1 | T 日盘后正式数据可见后 | 不复权四价、股量和涨停价派生的全天一字涨停（F39，`verified_doc`） |
| `f.limit_locked_down` | none | 1 | T 日盘后正式数据可见后 | 不复权四价、股量和跌停价派生的全天一字跌停（F40，`verified_doc`） |

**待裁定**。A 用上一交易日主数据（T−1 18:00 批次且当时可见）；B 将 T 日主数据提前到分析前且实际入库可见。现行源码名义排程为候选分析 17:30、主数据 18:00，实际可见先后未验证。两种解释都须按原始可见时间校验，T 日 18:00 之后才可见的状态不得回填到当日 17:30。本卡保留 A/B 待裁定。出处见 `src/backend/app/workers/jobs.py:575–609`、`/workspace/team/reports/STRAT-CARDS-1209-REVIEW-arch.md:49–53,61–62`、`docs/strategies/feature_spec.md:228–261,1046–1053`。

## 6. 选股

在「持仓 ∪ 自选」内应用 §4 的板块、品种与风险资格。非持仓且不在自选里的代码给出 `outside_universe`，产品候选数为零。入场要求前 20 根有效日 K 均额达到门槛、上市日数达标、30 根有效收盘及 T 日成交额有效。前窗均额非正、T 日成交额非正或历史缺口需按数据不足留痕。数据供给对非正值的缺口归类未验证。出处见 `src/backend/app/signals/screen.py:23–45`、`docs/strategies/T-R16/S-02_st_oversold_rebound.md:14–24,32`。

## 7. 反证与失效

| 编号 | 角色 | 规则 | 表达式 |
|---|---|---|---|
| C1 | 反证 | 收盘低于前收且成交额超过前 20 根均额的反证倍数 | `f.close_qfq < ref(f.close_qfq, 1) and f.amount > ref(ma(f.amount, 20), 1) * p.counter_amount_mult` |
| I1 | 失效 | 收盘严格跌破前 5 根有效日 K 的最低价 | `f.close_qfq < ref(lowest(f.low_qfq, 5), 1)` |

E2 的分母须为正。C1 和 I1 与候选信号并列展示，I1 说明结构失效，退出取 X1/X3。全平盘在现行代码为 RSI=100，E1 为假，规则状态 `not_triggered`。F20 原文要求全平盘为缺失，此口径下规则状态为 `insufficient_data`。两种口径均无候选信号，差异待后端裁定，本卡不改 F20。出处见 `src/backend/app/features/pipeline.py:244–258`、`docs/strategies/feature_spec.md:280–285,1053`、`src/backend/app/strategy/cards/fixtures.py:123–145`。

## 8. 入场

T 日盘后生成候选信号。E1–E6 同时成立才有入场候选信号，E7 是情绪维度的辅助观察，只描述一字涨停对买方的限制。执行时独立复核 §17。模拟入场最早用 T+1 交易日 09:30 开盘价，以 §9 的同一复权口径计算。T+1 开盘处于一字涨停视为不可买，不能借用当日稍晚的成交证明开盘可买。T+1 停牌记不可成交，跳过该日。入场候选信号有效 1 个交易日，因此该次入场到期，复牌后等新的盘后候选信号。退出顺延见 §9。S-01 说明跳过停牌和次日开盘，S-02 的到期处理沿原稿的 1 日有效期。出处见 `docs/strategies/cards/st_pullback_ma.md:9,20–23,30–31`、`docs/plan.md:1283–1286`、`src/backend/app/tracking/engine.py:150–157,205–224,249–264`、`docs/strategies/T-R16/S-02_st_oversold_rebound.md:42–43`。

| 编号 | 角色 | 规则 | 表达式 |
|---|---|---|---|
| E1 | 成立条件 | T 日 RSI(14) 严格低于超卖阈值 | `f.rsi14 < p.rsi_os` |
| E2 | 成立条件 | T 日相对前第 5 根有效日 K 的累计跌幅达到阈值 | `pct_change(f.close_qfq, 5) <= -p.drop_5d` |
| E3 | 成立条件 | T 日收盘严格高于前一有效日最高价 | `f.close_qfq > ref(f.high_qfq, 1)` |
| E4 | 成立条件 | 前 20 根均额与上市交易日数达到门槛 | `ref(ma(f.amount, 20), 1) >= p.min_amount and f.list_days >= p.min_list_days` |
| E5 | 数据资格 | 30 根收盘窗口有效且 T 日成交额为正 | `ma(f.close_qfq, 30) > 0 and f.amount > 0` |
| E6 | 入场资格 | 非 ST、非退市整理且 T 日未停牌 | `f.is_st == False and f.is_delisting_period == False and f.is_suspended == False` |
| E7 | 辅助观察 | T 日未出现买方一字涨停约束 | `f.limit_locked_up == False` |

## 9. 退出

设实际模拟入场日为 U，通常为 T+1。冻结 U 日可见的不复权开盘价 `open_raw(U)` 与入场日 U。任一退出评估日 D 用当时可见因子重算 `plan.entry_price_qfq = open_raw(U) × A(U) / A(D)`，与 D 日收盘同为 `qfq@D`。基价缺失时 X1 未知。X1 只在盘后用收盘判断，次一交易日模拟验价时把参考价换回当时的不复权单位，有适用限价时截断并按不利侧估算。出处见 `docs/strategies/cards/st_pullback_ma.md:20–23`、`docs/plan.md:1067–1072`、`src/backend/app/features/pipeline.py:284–303`。

U 为第 0 日，按交易所日历累计其后的交易日，停牌日计入。第 5 个交易日触发固定时间止损。S-01 明示 T+1 开盘是起点，未指定第 0/1 日。本卡保留草稿的第 0 日口径，与合成研究示例一致。入场基价与持有日计数接线均未验证。出处见 `docs/strategies/cards/st_pullback_ma.md:15,20–23`、`docs/strategies/golden/T-R73_README.md:87`、`/workspace/team/reports/STRAT-CARDS-1209-REVIEW-arch.md:13–16`。

任一 X 规则满足即记录退出候选信号。从下一交易日开盘核验模拟卖出，停牌、卖方封板或可卖为零时保留退出候选信号与原因，顺延到首个有可卖量且开盘可成交的交易日。缺报价保留缺口，到期事实继续留痕。一字跌停、无可卖及停牌均不记成交。顺延是研究模拟口径，接线未验证。出处见 `docs/strategies/cards/st_pullback_ma.md:30–31`、`docs/strategies/T-R16/S-02_st_oversold_rebound.md:48–55`、`docs/strategies/T-R71/README.md:78`。

| 编号 | 角色 | 规则 | 表达式 |
|---|---|---|---|
| X1 | 退出 | 收盘达到固定比例止损线 | `f.close_qfq <= plan.entry_price_qfq * (1 - p.stop_pct)` |
| X3 | 退出 | 固定 5 个交易日时间止损 | `ctx.holding_days >= 5` |

### 9.1 变体（本版未纳入）

| 变体 | 原稿及目录 | 本版取舍 |
|---|---|---|
| 固定比例止盈 | T-R16 §7 X2，`docs/strategies/T-R16/S-02_st_oversold_rebound.md:38` | v1 退出保留 X1/X3。止盈阈值及成交验证未完成 |
| 反弹衰竭退出 | T-R16 §7 X3，`docs/strategies/T-R16/S-02_st_oversold_rebound.md:39` | v1 退出保留 X1/X3。RSI 与收盘回落组合的有效性未验证 |
| 下跌环境否决（大盘/板块） | `docs/strategies/T-R16/S-02_st_oversold_rebound.md:12,33,51–52`、`docs/strategies/catalog.md:131–135` | 本版使用个股价量。板块资金可得性及行业归属生产者缺口见 `/workspace/team/reports/DAILY-USABLE-1209.md:45–46`，大盘/板块否决有效性未验证 |
| 财报否决（最近已披露财报亏损扩大） | `docs/strategies/catalog.md:131–135`，T-R16 §7 规则表 `docs/strategies/T-R16/S-02_st_oversold_rebound.md:29–40` 未列财报表达式 | 财报采集无排程、个股资金流为占位读口与手工采集，见 `/workspace/team/reports/DAILY-USABLE-1209.md:42–43`。本版不引入这些输入 |
| 结构止损 QFQ-1 | T-R16 §7 X1b，`docs/strategies/T-R16/S-02_st_oversold_rebound.md:36–37` | QFQ-1 的 `plan.stop_loss_qfq` 派生待实现，I1 仍为结构失效解释。出处见 `docs/strategies/first_batch_import.md:106` |

上述任一变体纳入时另立版本并重走 G1–G7。

## 10. 仓位

候选信号层单只比例上限取 `single_cap`（默认 5%，未验证）与用户 RC2 中更严者。总量受用户 RC3 约束。比例用于研究模拟与候选信号解释。出处见 `docs/plan.md:765–766`。

## 11. 验证方案

G1–G6 待执行器实跑。虚构夹具、逐项证据、120 交易日触发与覆盖体检方案见 [夹具手算](../golden/S-02_README.md) 和 [DU-5 证据](../evidence/S-02-DU-5.md)。

1/3/5 个交易日是原稿研究观察窗口，固定的 5 个交易日时间止损见 §9。按同期跌幅、板块与流动性匹配企稳和未企稳组，分上涨、下跌、震荡行情，保留当时在池且随后退市的样本。冻结版本、时点池、输入与复权因子版本、成本、基准。样本内滚动切分时隔离持有期重叠；样本外区间待定，批准后锁定一次，打开后不调参。缺关键数据、费用或样本不足时保留缺口。出处见 `docs/strategies/T-R16/S-02_st_oversold_rebound.md:45–46`、`docs/strategies/backtest_gate.md:13–89,162–174`。

## 14. 不可执行原因与解除条件

入场基价与持有日计数接线、A/B 主数据时点、F20 边界、同基准复权、退市整理持仓退出与超跌后可成交性均未验证。缺日线、状态或因子时留缺口，取得时点可追溯数据再复评。方向不可成交需等下一有效时点并按 §8–9 的入场有效期和退出顺延处理。G7 未执行。

## 16. 扫描节奏

每日盘后在 §4 的用户池评估，入场候选信号有效 1 个交易日。主数据时点待 §5 裁定。

## 17. A 股约束

- 按交易日读取有效规则段。主板普通股 10%，沪深主板 ST/*ST 在配置建模期内至 2026-07-05 为 5%，自 2026-07-06 起为 10%。创业板、科创板含风险警示均为 20%，北交所含风险警示为 30%，本卡排除北交所。沪深注册制新股前 5 个交易日、北交所新股首日及退市整理首日是配置中的无涨跌幅例外。2023-04-10 以前未建模。涨跌停价以当日 `pc` 规则参考价和最小价位计算，有适用限价才截断模拟止损验价。出处见 `config/market_rules.yaml:4–16,66–76,126–136`、`docs/strategies/feature_spec.md:407–412`。
- T+1 当日新增份额不可当日卖出，最早下一交易日；可卖为零记 `T1_NOT_SELLABLE`。停牌阻断双向成交，记 `SUSPENDED`。一字涨停阻买、一字跌停阻卖，记 `LIMIT_LOCKED` 和方向。退出候选信号可留档。缺可交易性状态、可卖量或有效报价须留缺口，盘中缺数据时不产生卖出或减仓候选。ST/*ST、退市整理排除入场，已有观察持仓继续评估退出。出处见 `config/market_rules.yaml:36,57–60`、`docs/strategies/_template.md:125–135`、`src/backend/app/signals/execution.py:132–156,174–178`。
- 主板、创业板买入为 100 股整数倍。科创板申报至少 200 股，以上按 1 股递增的依据部分核实，完整依据未验证。零股余额一次性卖出。出处见 `config/market_rules.yaml:17–24`、`docs/strategies/market_rules_T-R10.md:34–105`。

## 18. 成本与滑点（估算）

- 佣金按实际费率逐笔双向估算，单笔最低 5 元。配置未提供通用费率，实际费率未验证，缺费率时成本后结果保留缺失。出处见 `config/market_rules.yaml:45–46`。
- 印花税只在卖出侧计费，2023-04-10 至 2023-08-27 为 0.1%，自 2023-08-28 起为 0.05%。按成交日取有效段。过户费按成交金额每边 0.001%。出处见 `config/market_rules.yaml:4,42–44,66,126,163–164`。
- 基础滑点每边默认 10 bp（0.1%）。冲击成本按拟成交额除以近 20 个有效交易日均额分档，上界依次为 0.1%、0.5%、1%、2%，对应 0/5/15/30 bp，超过 2% 取 60 bp。日均额为零或有效 K 不足 5 根时按最高档并标估算不可靠。停牌或方向封板无模拟成交。单边价格成本为基础滑点加冲击成本，往返逐边计价并各自计费。成本校准未验证。出处见 `config/market_rules.yaml:47–60`、`docs/strategies/cards/st_pullback_ma.md:34–41`、`docs/strategies/_template.md:240–269`。

## 22. 参数与敏感性

| 参数 | 默认 | 最小 | 最大 | 步长 | 出处 |
|---|---:|---:|---:|---:|---|
| `rsi_os` | 30 | 20 | 35 | 1 | T-R16 §22，本版改为 T 日读值，有效性未验证 |
| `drop_5d` | 0.08 | 0.05 | 0.15 | 0.01 | T-R16 §22，未验证 |
| `counter_amount_mult` | 1.5 | 1.2 | 2 | 0.1 | T-R16 §7 默认值，范围、步长及有效性未验证 |
| `stop_pct` | 0.03 | 0.02 | 0.05 | 0.005 | T-R16 §22，未验证 |
| `min_amount` | 50000000 | 10000000 | 500000000 | 10000000 | T-R16 §22，未验证 |
| `min_list_days` | 60 | 30 | 120 | 10 | T-R16 §22，未验证 |
| `single_cap` | 0.05 | 0.01 | 0.1 | 0.01 | 本稿假设，未验证。RC2/RC3 见 `docs/plan.md:765–766` |
| `slippage_bp` | 10 | 0 | 50 | 1 | `config/market_rules.yaml:47` 默认估算，范围、步长与校准未验证 |

原稿参数见 `docs/strategies/T-R16/S-02_st_oversold_rebound.md:34,63–74`。逐参比较默认值 ±1 个合法步长，其余冻结；记录候选、反证、退出与成本后的变化，方向翻转或效果集中在单点视为不稳健。固定 5 个交易日的时间止损不进参数邻域，持有期敏感性作为变体研究另立版本。出处见 `docs/strategies/validation.md:139–147`。

## 23. 版本与待办

卡片、规则规格和虚构夹具均为 v1 草稿证据。后端隔离库 G1–G6 待执行器实跑，`lifecycle=draft`，G7 未执行。

## 24. 合规文案

仅展示候选信号及其反证、失效条件与数据缺口。不荐股，不承诺收益。

```yaml strategy-card
key: st_oversold_rebound
version_no: 1
name: 短线·超跌反弹
category: reversal
horizons: [short]
card_id: S-02
risk_level: normal
mount_policy: user
sources:
  - {title: "T-R16 S-02 内部草稿", kind: internal, url_or_ref: "docs/strategies/T-R16/S-02_st_oversold_rebound.md", source_version: v1, license_status: idea_only}
hypothesis:
  why_it_works: "短期急跌后，收盘收复前一有效日高点，可能反映短期抛压缓解。"
  falsified_by:
    - "样本外与同跌幅、同板块且未收复前一有效日高点的对照相比，随后 3 个交易日的成本后超额中位数没有改善。"
    - "样本外 3 个交易日的成本后超额中位数不高于零，以中证全指为基准。"
dimensions:
  - {dimension: technical, role: core}
  - {dimension: sentiment, role: auxiliary}
entry:
  - {ref: E1, text: "T 日 RSI(14) 严格低于超卖阈值", expr: "f.rsi14 < p.rsi_os", status: quantified}
  - {ref: E2, text: "T 日相对前第 5 根有效日 K 的累计跌幅达到阈值", expr: "pct_change(f.close_qfq, 5) <= -p.drop_5d", status: quantified}
  - {ref: E3, text: "T 日收盘严格高于前一有效日最高价", expr: "f.close_qfq > ref(f.high_qfq, 1)", status: quantified}
  - {ref: E4, text: "前 20 根均额与上市交易日数达到门槛", expr: "ref(ma(f.amount, 20), 1) >= p.min_amount and f.list_days >= p.min_list_days", status: quantified}
  - {ref: E5, text: "30 根收盘窗口有效且 T 日成交额为正", expr: "ma(f.close_qfq, 30) > 0 and f.amount > 0", status: quantified}
  - {ref: E6, text: "非 ST、非退市整理且 T 日未停牌", expr: "f.is_st == False and f.is_delisting_period == False and f.is_suspended == False", status: quantified}
  - {ref: E7, text: "辅助观察：T 日未出现买方一字涨停约束", expr: "f.limit_locked_up == False", status: quantified}
counter_evidence:
  - {ref: C1, text: "收盘低于前收且成交额超过前 20 根均额的反证倍数", expr: "f.close_qfq < ref(f.close_qfq, 1) and f.amount > ref(ma(f.amount, 20), 1) * p.counter_amount_mult", status: quantified}
invalidation:
  - {ref: I1, text: "收盘严格跌破前 5 根有效日 K 的最低价", expr: "f.close_qfq < ref(lowest(f.low_qfq, 5), 1)", status: quantified}
exit:
  - {ref: X1, text: "收盘达到固定比例止损线", expr: "f.close_qfq <= plan.entry_price_qfq * (1 - p.stop_pct)", status: quantified}
  - {ref: X3, text: "固定 5 个交易日时间止损", expr: "ctx.holding_days >= 5", status: quantified}
data_needs:
  - {feature_key: f.close_qfq, frequency: daily, adjust: qfq, available_at: "T 日盘后正式数据可见后", warmup_bars: 30}
  - {feature_key: f.high_qfq, frequency: daily, adjust: qfq, available_at: "T 日盘后正式数据可见后", warmup_bars: 2}
  - {feature_key: f.low_qfq, frequency: daily, adjust: qfq, available_at: "T 日盘后正式数据可见后", warmup_bars: 6}
  - {feature_key: f.rsi14, frequency: daily, adjust: qfq, available_at: "T 日盘后正式数据可见后", warmup_bars: 28}
  - {feature_key: f.amount, frequency: daily, adjust: none, available_at: "T 日盘后正式数据可见后", warmup_bars: 21}
  - {feature_key: f.list_days, frequency: daily, adjust: none, available_at: "待裁定 A/B：T−1 18:00 已可见或 T 日主数据入库提前至分析前"}
  - {feature_key: f.is_st, frequency: daily, adjust: none, available_at: "待裁定 A/B：T−1 18:00 已可见或 T 日主数据入库提前至分析前"}
  - {feature_key: f.is_delisting_period, frequency: daily, adjust: none, available_at: "待裁定 A/B：T−1 18:00 已可见或 T 日主数据入库提前至分析前"}
  - {feature_key: f.is_suspended, frequency: daily, adjust: none, available_at: "T 日盘后正式数据可见后", warmup_bars: 1}
  - {feature_key: f.limit_up_price, frequency: daily, adjust: none, available_at: "T 日适用的规则参考可见后"}
  - {feature_key: f.limit_down_price, frequency: daily, adjust: none, available_at: "T 日适用的规则参考可见后"}
  - {feature_key: f.limit_locked_up, frequency: daily, adjust: none, available_at: "T 日盘后正式数据可见后", warmup_bars: 1}
  - {feature_key: f.limit_locked_down, frequency: daily, adjust: none, available_at: "T 日盘后正式数据可见后", warmup_bars: 1}
epistemic:
  hypothesis: hypothesis
  params_schema.rsi_os: hypothesis
  params_schema.drop_5d: hypothesis
  params_schema.counter_amount_mult: hypothesis
  params_schema.stop_pct: hypothesis
  params_schema.min_amount: hypothesis
  params_schema.min_list_days: hypothesis
  params_schema.single_cap: hypothesis
  params_schema.slippage_bp: estimate
universe:
  pool: "持仓 ∪ 自选"
  boards: {main: true, chinext: true, star: true, bse: false}
  security_types: [stock]
eligibility: "仅用户池。上市交易日数、前窗均额、T 日有效数据、ST/退市整理和停牌按 E4–E6；时点待裁定 A/B。"
scan_schedule: "每日盘后确认。入场候选信号有效 1 个交易日。"
valid_until: {trading_days: 1}
params_schema:
  rsi_os: {type: float, default: 30, min: 20, max: 35, step: 1, desc: "RSI 超卖门槛", unit: "指数值", source_note: "T-R16 §22，改成 T 日现值后未验证"}
  drop_5d: {type: float, default: 0.08, min: 0.05, max: 0.15, step: 0.01, desc: "5 根有效日 K 跌幅门槛", unit: "ratio", source_note: "T-R16 §22，未验证"}
  counter_amount_mult: {type: float, default: 1.5, min: 1.2, max: 2, step: 0.1, desc: "续跌的成交额反证倍数", unit: "倍", source_note: "T-R16 §7 的默认值，范围与步长未验证"}
  stop_pct: {type: float, default: 0.03, min: 0.02, max: 0.05, step: 0.005, desc: "固定收盘止损比例", unit: "ratio", source_note: "T-R16 §22，未验证"}
  min_amount: {type: float, default: 50000000, min: 10000000, max: 500000000, step: 10000000, desc: "前 20 根日均成交额下限", unit: "CNY", source_note: "T-R16 §22，未验证"}
  min_list_days: {type: int, default: 60, min: 30, max: 120, step: 10, desc: "上市交易日数下限", unit: "交易日", source_note: "T-R16 §22，未验证"}
  single_cap: {type: float, default: 0.05, min: 0.01, max: 0.1, step: 0.01, desc: "候选层单只上限占比", unit: "ratio", source_note: "本稿，未验证。RC2/RC3 见 docs/plan.md:765–766"}
  slippage_bp: {type: float, default: 10, min: 0, max: 50, step: 1, desc: "单边基础滑点", unit: "bp", source_note: "config/market_rules.yaml:47 默认估算，范围、步长与实盘校准未验证"}
stops: {stop_loss: "plan.entry_price_qfq * (1 - p.stop_pct)", take_profit: null, time_stop_days: 5}
risk_suggestions:
  RC2_single_cap: 0.05
  RC3: 按用户设置
costs:
  slippage_bp: 10
  commission_rate_default_pct: null
  commission_min_yuan: 5
  transfer_fee_pct: 0.001
  stamp_duty: 按成交日有效段且仅卖出
  impact_cost: config/market_rules.yaml 有效段
validation_summary: {type: rule, window: 待执行器实跑, benchmark: "同期匹配对照及中证全指", cost_model: 见正文 §18, oos_result: 未验证, trade_log_ref: null}
```

```yaml strategy-spec
key: st_oversold_rebound
version_no: 1
kind: rule_template
horizons: [short]
params_schema:
  rsi_os: {type: float, default: 30, min: 20, max: 35, step: 1, desc: "RSI 超卖门槛", unit: "指数值", source_note: "T-R16 §22，改成 T 日现值后未验证"}
  drop_5d: {type: float, default: 0.08, min: 0.05, max: 0.15, step: 0.01, desc: "5 根有效日 K 跌幅门槛", unit: "ratio", source_note: "T-R16 §22，未验证"}
  counter_amount_mult: {type: float, default: 1.5, min: 1.2, max: 2, step: 0.1, desc: "续跌的成交额反证倍数", unit: "倍", source_note: "T-R16 §7 的默认值，范围与步长未验证"}
  stop_pct: {type: float, default: 0.03, min: 0.02, max: 0.05, step: 0.005, desc: "固定收盘止损比例", unit: "ratio", source_note: "T-R16 §22，未验证"}
  min_amount: {type: float, default: 50000000, min: 10000000, max: 500000000, step: 10000000, desc: "前 20 根日均成交额下限", unit: "CNY", source_note: "T-R16 §22，未验证"}
  min_list_days: {type: int, default: 60, min: 30, max: 120, step: 10, desc: "上市交易日数下限", unit: "交易日", source_note: "T-R16 §22，未验证"}
  single_cap: {type: float, default: 0.05, min: 0.01, max: 0.1, step: 0.01, desc: "候选层单只上限占比", unit: "ratio", source_note: "本稿，未验证。RC2/RC3 见 docs/plan.md:765–766"}
  slippage_bp: {type: float, default: 10, min: 0, max: 50, step: 1, desc: "单边基础滑点", unit: "bp", source_note: "config/market_rules.yaml:47 默认估算，范围、步长与实盘校准未验证"}
rules:
  - {id: E1, dimension: technical, role: entry, weight: 1, eval_time: daily_close, status: quantified,
     expr: "f.rsi14 < p.rsi_os", required_features: [f.rsi14]}
  - {id: E2, dimension: technical, role: entry, weight: 1, eval_time: daily_close, status: quantified,
     expr: "pct_change(f.close_qfq, 5) <= -p.drop_5d", required_features: [f.close_qfq]}
  - {id: E3, dimension: technical, role: entry, weight: 1, eval_time: daily_close, status: quantified,
     expr: "f.close_qfq > ref(f.high_qfq, 1)", required_features: [f.close_qfq, f.high_qfq]}
  - {id: E4, dimension: technical, role: entry, weight: 1, eval_time: daily_close, status: quantified,
     expr: "ref(ma(f.amount, 20), 1) >= p.min_amount and f.list_days >= p.min_list_days", required_features: [f.amount, f.list_days]}
  - {id: E5, dimension: technical, role: entry, weight: 0, eval_time: daily_close, status: quantified,
     expr: "ma(f.close_qfq, 30) > 0 and f.amount > 0", required_features: [f.close_qfq, f.amount]}
  - {id: E6, dimension: technical, role: entry, weight: 0, eval_time: daily_close, status: quantified,
     expr: "f.is_st == False and f.is_delisting_period == False and f.is_suspended == False", required_features: [f.is_st, f.is_delisting_period, f.is_suspended]}
  - {id: E7, dimension: sentiment, role: entry, weight: 1, core: false, eval_time: daily_close, status: quantified,
     expr: "f.limit_locked_up == False", required_features: [f.limit_locked_up]}
  - {id: C1, dimension: technical, role: counter, weight: 0, eval_time: daily_close, status: quantified,
     expr: "f.close_qfq < ref(f.close_qfq, 1) and f.amount > ref(ma(f.amount, 20), 1) * p.counter_amount_mult", required_features: [f.close_qfq, f.amount]}
  - {id: I1, dimension: technical, role: invalidation, weight: 0, eval_time: daily_close, status: quantified,
     expr: "f.close_qfq < ref(lowest(f.low_qfq, 5), 1)", required_features: [f.close_qfq, f.low_qfq]}
  - {id: X1, dimension: technical, role: exit, weight: 0, eval_time: daily_close, status: quantified,
     expr: "f.close_qfq <= plan.entry_price_qfq * (1 - p.stop_pct)", required_features: [f.close_qfq]}
  - {id: X3, dimension: technical, role: exit, weight: 0, eval_time: daily_close, status: quantified,
     expr: "ctx.holding_days >= 5", required_features: []}
action_map: {entry_all_core_pass: buy, held_hold: hold, exit: sell, else: wait}
stops: {stop_loss: "plan.entry_price_qfq * (1 - p.stop_pct)", take_profit: null, time_stop_days: 5}
dimension_view_thresholds: {bullish: 0.67, bearish: 0.33}
valid_until: {trading_days: 1}
```

```yaml validation
methods: [fixture, trigger_stats]
window: {lookback_trading_days: 120, universe: "持仓 ∪ 自选"}
metrics: [trigger_rate, coverage]
pass_criteria:
  - {metric: trigger_rate, op: "<=", value: 0.30}
  - {metric: trigger_rate, op: ">", value: 0}
fixtures:
  - id: S02-FX1
    desc: 【虚构】全平盘，现行 RSI=100；F20 缺失口径也无候选
    as_of: '2026-10-19'
    security: {code: '999991', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20]
      f.high_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20]
      f.low_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000]
    features:
      f.rsi14: 100
      f.list_days: 90
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 22
      f.limit_down_price: 18
      f.limit_locked_up: false
      f.limit_locked_down: false
    expect:
      state: not_triggered
      action: wait
      rule_ids_passed: [E4, E5, E6, E7]
      reason_codes: []
  - id: S02-FX2A
    desc: 【虚构】首日一字跌停，按第 4 个交易日评估持仓退出
    as_of: '2026-10-21'
    security: {code: '999992', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 18]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 18]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 18]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 108000000]
    features:
      f.rsi14: 0
      f.list_days: 90
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 22
      f.limit_down_price: 18
      f.limit_locked_up: false
      f.limit_locked_down: true
    holding: {qty: 100, sellable: 100}
    ctx: {ctx.holding_days: 4}
    plan: {plan.entry_price_qfq: 20}
    expect:
      state: exit_signal
      action: sell
      rule_ids_passed: [E1, E2, E4, E5, E6, E7, C1, I1, X1]
      reason_codes: [LIMIT_LOCKED]
      reason_details: {LIMIT_LOCKED: {direction: sell}}
  - id: S02-FX2B
    desc: 【虚构】连续第二日一字跌停，第 5 个交易日另触发 X3
    as_of: '2026-10-22'
    security: {code: '999992', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 18, 16.2]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 18, 16.2]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 18, 16.2]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 108000000, 97200000]
    features:
      f.rsi14: 0
      f.list_days: 91
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 19.8
      f.limit_down_price: 16.2
      f.limit_locked_up: false
      f.limit_locked_down: true
    holding: {qty: 100, sellable: 100}
    ctx: {ctx.holding_days: 5}
    plan: {plan.entry_price_qfq: 20}
    expect:
      state: exit_signal
      action: sell
      rule_ids_passed: [E1, E2, E4, E5, E6, E7, C1, I1, X1, X3]
      reason_codes: [LIMIT_LOCKED]
      reason_details: {LIMIT_LOCKED: {direction: sell}}
  - id: S02-FX3
    desc: 【虚构】确认停牌，无有效 T 日 K 线
    as_of: '2026-10-20'
    security: {code: '999993', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 19.6, 19.2, 18.5, 18, 18.3, null]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 19.7, 19.3, 18.6, 18.1, 18.4, null]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.5, 19.1, 18.4, 17.9, 18.2, null]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, null]
    features:
      f.rsi14: null
      f.list_days: 91
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: true
      f.limit_up_price: null
      f.limit_down_price: null
      f.limit_locked_up: null
      f.limit_locked_down: null
    expect:
      state: insufficient_data
      action: wait
      rule_ids_passed: [E4]
      reason_codes: [SUSPENDED]
      reason_details: {SUSPENDED: {direction: buy}}
  - id: S02-FX4
    desc: 【虚构】模拟开盘入场当天触发比例止损，可卖为零
    as_of: '2026-10-20'
    security: {code: '999994', board: star}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 19.6, 19.2, 18.5, 18, 18.3, 17.5]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 19.7, 19.3, 18.6, 18.1, 18.4, 18.5]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.5, 19.1, 18.4, 17.9, 18.2, 17.4]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000]
    features:
      f.rsi14: 10.54
      f.list_days: 61
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 21.96
      f.limit_down_price: 14.64
      f.limit_locked_up: false
      f.limit_locked_down: false
    holding: {qty: 200, sellable: 0}
    ctx: {ctx.holding_days: 0}
    plan: {plan.entry_price_qfq: 18.4}
    expect:
      state: exit_signal
      action: sell
      rule_ids_passed: [E1, E2, E4, E5, E6, E7, I1, X1]
      reason_codes: [T1_NOT_SELLABLE]
  - id: S02-FX5
    desc: 【虚构】上市不足 60 个交易日，前窗均额和价格条件成立
    as_of: '2026-10-21'
    security: {code: '999995', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 19.6, 19.2, 18.5, 18, 18.3]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 19.7, 19.3, 18.6, 18.1, 18.4]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.5, 19.1, 18.4, 17.9, 18.2]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000]
    features:
      f.rsi14: 15.11
      f.list_days: 59
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 19.8
      f.limit_down_price: 16.2
      f.limit_locked_up: false
      f.limit_locked_down: false
    expect:
      state: not_triggered
      action: wait
      rule_ids_passed: [E1, E2, E3, E5, E6, E7]
      reason_codes: []
  - id: S02-FX6
    desc: 【虚构】ST 排除入场，价格与流动性条件成立
    as_of: '2026-10-22'
    security: {code: '999995', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 19.6, 19.2, 18.5, 18, 18.3]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 19.7, 19.3, 18.6, 18.1, 18.4]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.5, 19.1, 18.4, 17.9, 18.2]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000]
    features:
      f.rsi14: 15.11
      f.list_days: 90
      f.is_st: true
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 19.8
      f.limit_down_price: 16.2
      f.limit_locked_up: false
      f.limit_locked_down: false
    expect:
      state: not_triggered
      action: wait
      rule_ids_passed: [E1, E2, E3, E4, E5, E7]
      reason_codes: []
  - id: S02-FX7
    desc: 【虚构】满足入场，上市 60 个交易日恰好达标，科创板申报单位
    as_of: '2026-10-19'
    security: {code: '999994', board: star}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 19.6, 19.2, 18.5, 18, 18.3]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 19.7, 19.3, 18.6, 18.1, 18.4]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.5, 19.1, 18.4, 17.9, 18.2]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000]
    features:
      f.rsi14: 15.11
      f.list_days: 60
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 21.6
      f.limit_down_price: 14.4
      f.limit_locked_up: false
      f.limit_locked_down: false
    expect:
      state: entry_ok
      action: buy
      rule_ids_passed: [E1, E2, E3, E4, E5, E6, E7]
      reason_codes: []
      lot_rule: {min_buy: 200, step: 1, odd_lot_sell_all: false}
  - id: S02-FX8
    desc: 【虚构】已有 RSI 但仅 29 根有效 K 线，预热不足
    as_of: '2026-10-23'
    security: {code: '999991', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 19.6, 19.2, 18.5, 18, 18.3]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 19.7, 19.3, 18.6, 18.1, 18.4]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.5, 19.1, 18.4, 17.9, 18.2]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000]
    features:
      f.rsi14: 15.11
      f.list_days: 94
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 19.8
      f.limit_down_price: 16.2
      f.limit_locked_up: false
      f.limit_locked_down: false
    expect:
      state: insufficient_data
      action: wait
      rule_ids_passed: [E1, E2, E3, E4, E6, E7]
      reason_codes: []
  - id: S02-FX9
    desc: 【虚构】技术条件成立，情绪维度的一字涨停约束与买入方向相反
    as_of: '2026-10-23'
    security: {code: '999993', board: main}
    series:
      f.close_qfq: [20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 20, 19, 18, 16.5, 15, 16.5]
      f.high_qfq: [20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 20.1, 19.1, 18.1, 16.6, 15.1, 16.5]
      f.low_qfq: [19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 19.9, 18.9, 17.9, 16.4, 14.9, 16.5]
      f.amount: [60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 60000000, 99000000]
    features:
      f.rsi14: 26.18
      f.list_days: 94
      f.is_st: false
      f.is_delisting_period: false
      f.is_suspended: false
      f.limit_up_price: 16.5
      f.limit_down_price: 13.5
      f.limit_locked_up: true
      f.limit_locked_down: false
    expect:
      state: entry_ok
      action: buy
      rule_ids_passed: [E1, E2, E3, E4, E5, E6]
      reason_codes: [LIMIT_LOCKED]
      reason_details: {LIMIT_LOCKED: {direction: buy}}
```
