# S-01 v4 候选信号影子运行口径稿

`lifecycle: draft` · G7 ☐ · 以 `st_pullback_ma` v4 为对照。R 锚点、计日和开盘执行规则已定稿，依据编排者裁定 G-STRAT-ARB-1128 的①–④项。G-STRAT-1128b 的 11 个虚构例覆盖了 v4 的 13 条规则；快照供值、撮合、G6 同版本运行和 G7 批准仍待验。见 `docs/strategies/cards/st_pullback_ma.md:2`、`docs/strategies/G-STRAT-1128b/README.md:19–26`、`docs/strategies/G-STRAT-1128b/README.md:151–153`。

## 1. 1R 与逐日账本

设 `t` 为候选信号交易日，`e = next_open_session(t)` 为唯一的入场尝试日，`D` 为求值交易日。所有时点按北京时间。只在 `e` 开盘有当时可见的同证券成交或可复算的模拟开盘成交证据时建账，`E` 固定为入场日实际成交或有证据的模拟成交的不复权开盘每股价格。模拟账本须记录价格证据、可见时刻、成交数量及适用限制；日 K 的 `open` 可用于盘后核对报价，单凭该值不足以证明开盘可成交。费用另记；R 是价格尺度上的风险金额，单位为元/股。依据 `docs/strategies/cards/st_pullback_ma.md:20–23`、`docs/strategies/cards/st_pullback_ma.md:31`、`src/backend/app/tracking/engine.py:154–157`、`src/backend/app/tracking/engine.py:207–235`。

| 步骤 | 定稿口径 |
| --- | --- |
| 冻结初始风险 | 以入场日为 QFQ 锚。入场日归一后的入场价为 `E × A(e)/A(e) = E`。冻结对应计划和版本的 `p.hard_stop_pct`，按 v4 X2 的比例价取 `S0 = E × (1 − p.hard_stop_pct)`。`R = E − S0`。R 分母按未截断的比例止损价计算；执行限价另算。截断适用范围未验证，见 C3。 |
| 逐日收盘 | `A(d)` 为累计因子。冻结开仓时可证的正有限 `A(e)` 及其版本；每日用当次截止时点已生效且可见、与冻结锚同一尺度的因子取 `C_e(D) = close_raw(D) × A(D)/A(e)`。原价、因子和版本均留证，跨除权以此保持价格可比。复杂权息、锚点修订冲突或缺版本时记缺口。 |
| 更新最大 R | 已成交时初始化 `M_before = 0`，开盘时 X3 尚无盘后供值。自入场日定稿收盘起，逐个有效日 K 计算 `m(D) = (C_e(D) − E)/R`，`M(D) = max(M_prev, m(D))`，`ctx.max_r_reached = M(D)`。使用 Decimal 或等价精确计算，比较 `<1` 前不按分或展示精度取整，恰好 1R 即已达到。每个日结仅使用该日盘后截止前可见的数据和此前冻结状态，按计划、交易日、快照版本去重。 |
| 持有计日 | `ctx.holding_days = count(open_sessions where e < session ≤ D)`。入场日为 0；其后的市场交易日含个股停牌日，休市日不计。须有完整日历。成交日定稿收盘可更新 R。平仓后冻结该笔账本，后续新入场单独起算。首日计日口径未验证，见 C2。 |
| 喂给规则 | X3 用上述无量纲 M 和交易日计数；X1、X2 继续使用 v4 的 `qfq@as_of` 日线，X2 入场价为 `E × A(e)/A(D)`，同一因子版本下与当日收盘比较。R 账本的入场日锚仅用于 X3；由正公共因子换锚时，同尺度分子与分母同比例变换。 |

收盘校验同时要求 `trade_date = D`、`fetched_at ≥ D 15:00` 和 `fetched_at ≤ as_of`。自有日快照再要求该行达到 `FINAL_AFTER = 17:10`，当前 `ANALYZE_AS_OF = 17:30`。复核旧日时沿用该日冻结的截止点，晚到或修订数据单列缺口及修订证据，旧候选信号保留原轨迹。现行时点复权和收盘路径的依据见 `src/backend/app/marketdata/quotes_read.py:37–64`、`src/backend/app/marketdata/daily_snapshot.py:23–25`、`src/backend/app/marketdata/daily_snapshot.py:139–156`、`src/backend/app/features/pipeline.py:152–179`、`src/backend/app/tracking/engine.py:300–323`。最后一处是跟踪指标的收盘路径先例。S-01 的 R 累计采用定稿收盘，收盘与最高价两种口径的对照未验证。

| 边界 | 预期行为 |
| --- | --- |
| 入场停牌、封涨停或其他开盘不可成交 | 记录已证阻断和未成交；缺开盘可成交证据记未验证。两种情况均无持仓、E、S0 或 R，X2/X3 对该未成交计划不适用。t+1 开盘仅一次入场机会，失败后结束该次尝试，不自动顺延；新候选独立计算。 |
| 持有期确认为停牌 | 停牌开市日计入持有及固定 N 日观察日数，不增加有效 K，M 沿用此前可信最大值。固定观察端点无有效价格时记缺口，日期不移动。缺当日收盘时，X1/X2 不新增当日确认；已触发状态优先于缺口导致的未知。停牌日按旧 M 新触发 X3 未验证；交易层记 `SUSPENDED`。 |
| 持有期有交易但收盘、身份或因子证据缺失 | 当日 R 路径记缺口，输出 `ctx.max_r_reached = null`。同一持有段后续最大值在路径仍不完整时保持未知，保存已见的最大值仅供诊断。有效日缺失与已证停牌分别记录；已有候选信号及可独立完成的退出规则继续留证。 |
| 除权 | 使用当天可见、已生效且同尺度的因子；待生效或未来发布的因子不参与。入场日除权时按当日原价成交，只有锚点证据完整才计算 R。复权价格变动不用于直接推断现金、送转股数或费用。 |
| 止损价 ≥ 入场价、R ≤ 0 或输入无效 | 初始止损和入场价应为正有限数，且 `S0 < E`；R 须正且有限。违反任一条件，保留成交事实并记缺口，X3 的 R 输入为 `null`，禁止除法、取绝对值或用 0 代值。X1/X2 按其各自可用的输入求值。 |
| 退出遇一字跌停、停牌或 T+1 | 采用方向性限制及开盘可卖证据，分别记录 `LIMIT_LOCKED`、`SUSPENDED`、`T1_NOT_SELLABLE`。退出候选信号和成交状态分别留证；未成交仍为持有，M 按可见数据更新。已触发的退出逐日留证，到下一可成交开盘按实际成交价执行。T+1 仅约束卖出执行，固定观察终点不移动。开盘成交证据、撮合细则及 v4 退出重试接线未验证，见 C4。 |

### 与 v4 及 1128b 对照

| 对照点 | v4 | G-STRAT-1128b | 本稿处理 |
| --- | --- | --- | --- |
| 入场 | t+1 09:30，模拟用开盘价。 `docs/strategies/cards/st_pullback_ma.md:20`、`docs/strategies/cards/st_pullback_ma.md:165` | 夹具供求值器，未验证撮合、成交。 `docs/strategies/G-STRAT-1128b/README.md:26` | 开盘可成交证据成为建账前提，列 C4。 |
| QFQ 锚 | 规则价格与入场价统一 `qfq@as_of`。 `docs/strategies/cards/st_pullback_ma.md:21`、`docs/strategies/cards/st_pullback_ma.md:158` | 要求核对同一 T 锚和入场原价。 `docs/strategies/G-STRAT-1128b/README.md:151` | 规则同 T 锚，R 账本以入场日为锚。边界和因子修订列 C1。 |
| 初始止损 | X2 和 `stops.stop_loss` 是比例价，正文另有有效限价内截断；历史 X4 结构止损待实现后升版。 `docs/strategies/cards/st_pullback_ma.md:9`、`docs/strategies/cards/st_pullback_ma.md:23`、`docs/strategies/cards/st_pullback_ma.md:110`、`docs/strategies/cards/st_pullback_ma.md:157–163` | FX7 和 S01-DOWN 验 X2 与成交方向阻断，无初始 S0 供值验证。 `docs/strategies/G-STRAT-1128b/golden.yaml:8–21`、`docs/strategies/cards/st_pullback_ma.md:307–333` | 选 v4 比例价作为初始 S0，限价处理列 C3，X4 另排期。 |
| X3 与持有 | 满 `time_stop` 且 `max_r_reached < 1`；FX8 写定 `5`、`0.5`。 `docs/strategies/cards/st_pullback_ma.md:160–163`、`docs/strategies/cards/st_pullback_ma.md:334–360` | FX8 复算过规则；轨迹、计日和 1R 供值待证。 `docs/strategies/G-STRAT-1128b/README.md:23–26`、`docs/strategies/G-STRAT-1128b/README.md:89`、`docs/strategies/G-STRAT-1128b/README.md:151` | 按定稿收盘累计最大有利幅度，入场日计 0，见 C1、C2。历史草稿的首日 0/1 口径未验证。 `docs/strategies/T-R71/S-01_st_pullback_ma.md:94` |
| 缺数与交易限制 | 停牌剔除有效 K，预热 25 根；FX7 的持有日为 3、可卖为 0，覆盖执行阻断。 `docs/strategies/cards/st_pullback_ma.md:22–23`、`docs/strategies/cards/st_pullback_ma.md:323–333` | FX3 只有 10 根，只证窗口缺数；一字跌停例沿用 FX7。 `docs/strategies/G-STRAT-1128b/README.md:23–26`、`docs/strategies/G-STRAT-1128b/golden.yaml:6–21` | 入口补验预热、停牌与真缺数、入场日可卖量和连续封板；FX7 的给定字段仅作为聚合测试。 |

## 2. G6／G7 检查清单

| 待核对 | 输入与通过条件 | 应留证据及责任 |
| --- | --- | --- |
| [ ] G6-01/02 规则夹具 | 锁定 v4、内容摘要、默认参数、规则与注册键版本。至少 6 个虚构例，覆盖满足、不满足、缺数、维度分歧、涨跌停或停牌、卖出时可卖量为 0；逐例对 `state/action/rule_ids_passed/reason_codes`，全部一致，任何失败记 `fail`。 | 后端只读 worker 输出同版本逐例 diff 和覆盖矩阵。1128b 的 11 例可作输入证据，维度分歧须按 G6 类别逐例映射，明确归类的同版本报告仓内未找到。 `docs/strategies/card_promotion_gates.md:143–146`、`docs/plan.md:582`、`src/backend/app/strategy/cards/fixtures.py:191–229` |
| [ ] G6-03/05 历史体检 | G6 统计池与验收口径均为个人池（本人持仓 ∪ 有效自选 ∪ 当时已出建议）。最近 120 个交易日，固定 short，逐日冻结成员快照，按证券×交易日去重。复放用原成员快照，缺快照记缺口。非全A，不据此宣称 G6 全A体检通过。剔除北交所等不适用板块、ST、退市整理、已证停牌及上市不足 `min_list_days`（v4 默认 60 个交易日）的股票日，资格未知单列。`N` 为已确认合格的股票日，缺定稿 K、预热或因子仍计入 `N`；输入齐备计入 `E`，其中命中计入 `H`。报告覆盖率 `E/N`、触发率 `H/E`，零分母回 `null` 与原因。触发率为 0 或 >30%、或历史覆盖不足 120 日记警告。 | 后端输出窗口、逐日成员、分母、去重、来源和时点账本。真实 v4 池、覆盖、配额及同版本运行结论未验证。依据编排者裁定 G-STRAT-ARB-1128 的⑤项，见 C5。 `docs/strategies/card_promotion_gates.md:147–149`、`docs/strategies/card_promotion_gates.md:252–256`、`docs/strategies/cards/st_pullback_ma.md:97–109`、`docs/strategies/cards/st_pullback_ma.md:131` |
| [ ] G6-04 重复度 | 同窗口、同池、同周期、同方向的非空可比命中集合，Jaccard 为交集数/并集数，最大值 >0.9 告警。历史不足返回 `null/no_history`；历史够但无可比集合返回 `null/no_comparable_set`。 | 后端留可比版本、集合口径、样本数、最大值或原因码。当前 v4 可比账本仓内未找到。 `docs/strategies/card_promotion_gates.md:148`、`docs/strategies/card_promotion_gates.md:254`、`src/backend/app/strategy/g6.py:33–46` |
| [ ] G6-06 配额 | 冻结特征到端点映射、池规模、刷新频率、缓存去重和同窗口可用预算；可核实增量须在 `per_minute_budget` 余量内。待实现特征使增量未知时填 `quota_delta_per_min = null` 并告警。 | 后端及数据负责人提供预算输入、计算和余量证据。v4 适用预算快照及超额时当前实现的处理证据仓内未找到。空请求列表的源码结果为 0，实际供值配额仍待核。 `docs/strategies/card_promotion_gates.md:150`、`docs/strategies/card_promotion_gates.md:256`、`src/backend/app/strategy/g6.py:13–19` |
| [ ] G6 汇总 | 后端自动、只读、限时执行，夹具失败为 `fail`；夹具通过且有前述告警为 `warn`；夹具与历史、重复度、配额均有完整可核证据且无告警才为 `pass`。 | 附当前版本和内容摘要绑定的 G6 报告及所有原因。源码有空历史默认、可注入历史报告和警告汇总；S-01 v4 在目标运行环境的挂接和报告待核。 `docs/plan.md:582`、`src/backend/app/strategy/g6.py:49–79`、`src/backend/app/strategy/g6_history.py:34–40`、`src/backend/app/strategy/g6_history.py:437–466`、`src/backend/app/strategy/promotions.py:259–293` |
| [ ] G7-01/02 人审和批准 | 研究员提交 v4 原文与规则逐条对照、所有缺口及非过期 G1–G6；架构师复核，报告齐全、无 fail、每个 warn 写入 `ack_warn_gates`、缺证据为 0 后进入人工决策。**本单 G7 须用户本人批准**，通过可信管理员会话确认 v4。仓内 T-A109 另有授权代批程序，历史批准及历史授权记录仅作流程背景。 | 留版本、内容摘要、报告、复核、批准身份和时点、警告确认与决定审计。当前 v4 的有效批准及同版本所需证据仓内未找到。 `docs/strategies/card_promotion_gates.md:153–157`、`docs/reviews/T-A109-g7-delegation.md:11–29`、`src/backend/app/api/v1/promotions.py:181–211`、`src/backend/app/strategy/reviews.py:288–313` |
| [ ] G7-03 文案与结果 | 合规文案通过禁用词校验，同屏有反证、失效和固定风险声明，使用「候选信号」。完整 G1–G7 后只可进入 `simulating`。 | 用户人工审核并留页面核对稿及校验结果。文档清单及后端 lint 所列词项有差异，审核文案见 C6（已裁定）。当前为 `draft`，G7 ☐。 `docs/strategies/card_promotion_gates.md:158–167`、`src/backend/app/strategy/reviews.py:316–326` |

## 3. 候选信号快照供值

以下字段逐项对照仓内源码和数据侧清单 G-DATA-1128（仓外）。数据侧状态沿用清单记录；只覆盖上游依赖的条目标明差异。规则计算、开盘假设和执行资格各随自身可见时点冻结。

- **实时快照**。`market.quotes_snapshot` 有原报价、报价 `ts`、`fetched_at`、来源和修订；采集返回的停牌与上下限状态目前置空。可辅助核对时点，开盘可成交证明仓内未找到。`read_quotes` 的现行实现读取本人范围的未复权日收盘回退，核对逐行 15:00 与查询时点并标新鲜度。见 `src/backend/app/db/tables/market.py:438–469`、`src/backend/app/marketdata/realtime_collect.py:154–170`、`src/backend/app/marketdata/quotes_read.py:37–64`、`src/backend/app/marketdata/quotes_read.py:98–130`。
- **自有日快照**。`owned-daily-v1` 从 `market.daily_bars` 与日历读取，以 `app.data_snapshots.items` 的 report 快照保存日历、原价行情和缺口。现行自有路径排除 `tdx_local`，检查行情归属；以 `fetched_at` 作为输出 `first_seen_at`，开盘可见性或完整修订链不能由此推知。worker 读取可选 `factors/scalars/lots/entry`，生成器当前未产出它们。见 `src/backend/app/marketdata/daily_snapshot.py:139–182`、`src/backend/app/marketdata/daily_snapshot.py:195–234`、`src/backend/app/marketdata/daily_snapshot.py:290–373`、`src/backend/app/workers/daily.py:204–221`。

| 字段 | 类型、单位、口径与用途 | 可见时间与仓内供值 | 缺失时行为 | 数据侧条目、状态与差异 |
| --- | --- | --- | --- | --- |
| `as_of`、`trade_date`、`sessions` | 带时区时间、日期、日期列表。北京时间交易日和按序交易日历，供日结、有效期、上市与持有计日。 | 现有自有日快照截止 17:30，要求日历覆盖；`market.trading_calendar`。 `src/backend/app/db/tables/market.py:354–360`、`src/backend/app/marketdata/daily_snapshot.py:23–25`、`src/backend/app/marketdata/daily_snapshot.py:215–234` | 停止该日或受影响的计日与执行确认，记录日历缺口。 | D3「交易日历」仅有 2026 年，待确认写入并补 2022–2025 年，覆盖 `sessions` 和开市日核对。D2「日线 11-14 至 11-27」待补，C3「日报把收盘价和涨跌幅写空」已确认漏接线、待实现，要求行情 `trade_date` 等于报告日。C3 的日报 `data_as_of` 只纳入行情时点；数据侧清单未覆盖影子批次 `as_of` 的冻结。 |
| `security_code`、`board`、证券类型及上市状态 | 字符串/枚举；股票、主板/创业板/科创板，资格和对应交易制度。 | 每个求值或尝试点的有效版本；现有读 `market.securities` 当前字段，日快照仅携带 code/board，历史 PIT 身份接线待证。 `src/backend/app/marketdata/daily_snapshot.py:167–192`、`src/backend/app/workers/daily.py:176–191` | 未知身份/板块不尝试买入，持仓保留风险监控及缺口。 | D4「证券主数据和指数名单」过期、来源待定；C10「主数据过期、指数『未找到』」已定位同步与指数名单缺口，待接通来源。两项覆盖证券名单上游；数据侧清单未覆盖代码、板块、证券类型和上市状态的逐日 PIT 版本供值。 |
| `bars.open/high/low/close/pre_close/volume/amount` | Decimal（可序列化为字符串）；原价元/股、股、元。调整方式 `none`；参考昨收取同日可核验 `pre_close`，价格限制与一字板用原价。 | OHLC 与额量按当日终态首次可见；限制计算用的同日有效参考价须开盘前可见。现有日快照为盘后切片。 `src/backend/app/db/tables/market.py:362–379`、`src/backend/app/marketdata/daily_snapshot.py:139–156` | 原价或量缺失则依赖项未知；不由零量推停牌；不从复权价反推限价。 | D2「日线 11-14 至 11-27」待补，C2「日线任务 skipped」来源关闭，方案待落地；补数对应原始 OHLC、成交量和成交额；GD-TDX-IMPORT 待写，等体检回执、D3 和挂载。通达信补数路线当前仅供研究。C3「日报把收盘价和涨跌幅写空」已确认漏接线、待实现，仅补日报同日定稿收盘价和涨跌幅。数据侧清单未覆盖逐字段的影子快照供值及开盘前可见的当日有效 `pre_close`。 |
| `bars.first_seen_at/is_final`、行来源与修订 | 带时区时间、bool、来源标签及修订标识；关联同所有者快照、源记录、行情日和规则版本。 | 日快照以 `fetched_at` 供 `first_seen_at`，从逐行 17:10 确定终态；逐行修订和来源标识需补可追溯引用。 `src/backend/app/marketdata/daily_snapshot.py:139–156`、`src/backend/app/marketdata/daily_snapshot.py:326–373` | 当日收盘无法确认则规则输入为空，候选信号按对应缺口留证。 | C3「日报把收盘价和涨跌幅写空」已确认漏接线、待实现，含 `fetched_at` 可见性和 17:10 终值要求；C4「市场概览慢查询」两步查询已实测、待实现，要求保留相同约束。数据侧清单未覆盖影子逐行首次可见时点、终态标志、来源及修订链的输出。 |
| `factors[].date/value/available_at`、源版本 | 日期、正有限 Decimal 无量纲、带时区时间、版本标识。累计 `A(d)` 供同尺度复权和 R。 | 权息生效与来源可见均通过才供值；`prepare` 消费显式因子；`market.ex_rights_events` 表结构有事件和登记时刻，QFQ 序列产出与 PIT 覆盖仓内未找到。 `src/backend/app/features/pipeline.py:125–168`、`src/backend/app/db/tables/market.py:389–405` | 相关价格及价位为 `null`，保留缺口；无证时禁止因子默认 1。 | 数据侧清单未覆盖累计复权因子、生效日、可见时刻及来源版本链。 |
| `f.close_qfq`、`f.low_qfq` | Decimal/序列，元/股，规则用 `qfq@as_of`。前者供 E1/E2/E3/C1/I1/X1/X2，后者供 E3。 | 当日终态及因子到齐后，`market.daily_bars` → 日快照 → `prepare`。 `src/backend/app/features/pipeline.py:168–218`、`docs/strategies/cards/st_pullback_ma.md:132–161` | 预热少于 25 根有效日 K 记不足；受影响的窗口保留 `null`。停牌日跳过，未证缺 K 留空。 | D2「日线 11-14 至 11-27」待补，只覆盖原始日线依赖。数据侧清单未覆盖前复权收盘、最低价、因子接线及有效 K 预热。 |
| `f.amount` | Decimal/序列，元，不复权。E4、F1、C2 用含当日的有效 K 均值，按 v4 表达式。 | 日线定稿后，`prepare` 从原日线 amount 取值。 `src/backend/app/features/pipeline.py:219–231`、`docs/strategies/cards/st_pullback_ma.md:141–152` | 缺额量时相关规则未知；缺数不可充 0。 | D2「日线 11-14 至 11-27」待补，涉及日线原始成交额；数据侧清单未覆盖 `f.amount` 的单位核对、有效 K 窗口及影子派生供值。 |
| `f.list_days` | int，交易日；由上市日期、交易日历算截至 T 日的上市交易日数，供 F2/资格。 | F2 只取 T 日 18:00 主数据批次定稿后的供值，取该批实际定稿与其余必需输入实际可见时点的较晚者，另冻影子晚批及 `as_of`。17:30 批次当时无终值则该批 `F2` 保持 `null`，禁止回填。通用 `scalars` 可接日期、可见时点和单位；专用产出及晚批接线未验证，见 C6。 `docs/strategies/cards/st_pullback_ma.md:81`、`docs/strategies/feature_spec.md:1046`、`src/backend/app/db/tables/market.py:66`、`src/backend/app/features/pipeline.py:232–243` | 上市日、日历覆盖或 T 日主数据定稿可见证据缺失时为 `null`，F2 记未知及 `insufficient_data`。 | D4「证券主数据和指数名单」过期、来源待定；D3「交易日历」仅有 2026 年，待确认写入并补历史。两项覆盖上游数据；数据侧清单未覆盖上市年龄派生及 18:00 定稿晚批供值。 |
| `f.market_regime_idx` | 枚举 `uptrend/range/downtrend`；沪深300原始指数点位按 F50 计算 MA20/60、两日防抖，供 V1。 | 当日指数日线入库后；跟踪读器可读指数原价日线，S-01 的 F50 产出接线仓内未找到，可接 `scalars`。 `docs/strategies/feature_spec.md:330–336`、`src/backend/app/tracking/service.py:57–97`、`src/backend/app/features/pipeline.py:232–243` | 缺当日指数或不足窗口为 `null`；V1 未知时可保留技术候选信号，买入标 `KEY_DATA_MISSING`。 `src/backend/app/strategy/cards/fixtures.py:84–95`、`src/backend/app/strategy/cards/fixtures.py:165–166` | D4「证券主数据和指数名单」指数 0 行、来源待定；C10「主数据过期、指数『未找到』」已确认缺指数名单写入链，待定来源与接入方式。两项涉及指数名单；数据侧清单未覆盖沪深 300 定稿日线、F50 的 MA20/60 和两日防抖供值。 |
| `f.limit_up_price`、`f.limit_down_price` | Decimal，原价元/股；按板块、当日制度、风险状态和有效参考价派生。另需能区分已证无涨跌幅与数据未知。 | 开盘前按当日有效段；现有日快照有盘后 `pre_close`，特征装配仓内未找到；`scalars` 可接。 `docs/strategies/feature_spec.md:1069–1070`、`config/market_rules.yaml:4–16`、`src/backend/app/marketdata/daily_snapshot.py:139–156` | 已证无涨跌幅时为 `null` 且有例外证据；未知时标缺口、暂停受影响方向的成交确认。 | 数据侧清单未覆盖当日涨跌限价派生、无涨跌幅例外及开盘前参考价的证据。 |
| `f.limit_locked_up`、`f.limit_locked_down` | bool；同价 OHLC 等于对应原价限价且股量 >0，分买卖方向。 | 指标以当日终态为准；盘中临时状态须有独立证据；实时采集状态置空，通用 `scalars` 可接已验证派生。 `docs/strategies/feature_spec.md:1073–1074`、`src/backend/app/marketdata/realtime_collect.py:154–170`、`src/backend/app/features/pipeline.py:232–243` | 依赖未知则 `null`，保留候选信号且未确认成交；真一字按方向记 `LIMIT_LOCKED`。 | D1「实时快照」相关表 0 行，待部署、准入与开市采集，仅涉及盘中原始输入。数据侧清单未覆盖盘中方向状态及定稿一字板的派生和证明。 |
| `f.is_suspended`、`gaps[].trade_date/reason` | bool、日期、原因枚举；只用可证停牌状态，供有效 K、执行和 M 更新。 | 开盘尝试须有当时证据；盘后按 `daily_bars.is_suspended` 转为当日缺口，`prepare` 对明确停牌给 true，有 K 时给 false。 `docs/strategies/feature_spec.md:1082`、`src/backend/app/marketdata/daily_snapshot.py:131–164`、`src/backend/app/features/pipeline.py:181–192`、`src/backend/app/features/pipeline.py:224–229` | 停牌未知与缺 K 分记，不能用零量或缺 K 推断；方向性成交待证。需核对 K 存在但原 `sf` 未知的语义。 | D1「实时快照」相关表 0 行、待采集，D2「日线 11-14 至 11-27」待补。C3「日报把收盘价和涨跌幅写空」已确认漏接线、待实现，要求停牌或缺数据保持空值。数据侧清单未覆盖影子停牌字段、真实停牌和缺 K 的区分及逐日缺口原因。 |
| `f.is_st`、`f.is_delisting_period` | bool；风险警示、退市整理；用于资格、涨跌限价的时点规则。 | 主数据 d 日 18:00 交付、下一交易日可用；分类器有按前一交易日读历史状态的适配，日快照未接。 `docs/strategies/feature_spec.md:1047–1048`、`src/backend/app/master/mairui_snapshot.py:313–364`、`src/backend/app/strategy/horizon/inputs.py:101–114` | 未知时记录买入缺口；退出继续按可用证据评估。不能用现行主数据回填历史。 | D4「证券主数据和指数名单」过期、来源待定；C10「主数据过期、指数『未找到』」已定位主数据同步缺口，待接通来源。两项涉及证券主数据；数据侧清单未覆盖风险警示、退市整理历史版本及次交易日生效的供值。 |
| `candidate_at/expires_at`、`entry.{date,price,available_at}`、开盘成交证据 | 时间、日期、原价 Decimal 元/股；绑定候选信号、计划、成交量（股）、可见性、价格事件与模拟账本。 | 盘后产出候选信号；t+1 开盘尝试，成交证据到达才入账。跟踪模块仅有开盘价及事实判断参考；`entry` 是可选输入，影子实际成交账本仓内未找到。 `docs/strategies/cards/st_pullback_ma.md:20`、`docs/strategies/cards/st_pullback_ma.md:165`、`src/backend/app/tracking/engine.py:207–259`、`src/backend/app/features/pipeline.py:283–292` | 无归属或价量、开盘证据缺失则标未成交/待确认，依原因留证。 | D1「实时快照」相关表 0 行、待采集，D6「分钟线」相关表 0 行、待核对导入入口，均仅涉及潜在的开盘行情输入。D5「持仓和成交」补数卡在 PW-IMPORT-1128，针对真实账户。数据侧清单未覆盖影子候选信号时效、模拟入场字段和开盘可成交证明。 |
| `holding.qty`、`holding.sellable` | 非负数，股；影子持仓和可卖量，按模拟成交、退出与 T+1 推进。DSL `ctx.sellable_qty` 已允许，v4 的执行层实际消费 `holding.sellable`。 | 截至求值或开盘尝试已经可知的账本；现有 daily worker 是账户仓位输入，影子账本接线仓内未找到。 `src/backend/app/workers/daily.py:218–221`、`src/backend/app/strategy/cards/dsl.py:50–52`、`src/backend/app/strategy/cards/fixtures.py:64–78`、`src/backend/app/strategy/cards/fixtures.py:148–156` | 未知持仓与确认空仓分别记录；未知可卖阻断卖出确认；已证 0 记 `T1_NOT_SELLABLE`。 | D5「持仓和成交」补数卡在 PW-IMPORT-1128，针对真实账户持仓和成交。数据侧清单未覆盖影子持仓账本、股数和按 T+1 推进的可卖量。 |
| `plan.entry_price_qfq` | Decimal，元/股；X2 取已成交入场日价换至 `qfq@as_of`。 | 成交证据与同版本因子在求值点可见；`prepare` 可从 `entry` 派生。 `src/backend/app/features/pipeline.py:283–292`、`docs/strategies/cards/st_pullback_ma.md:157–159` | 无绑定计划时 X2 不适用；已绑定但缺输入时值未知，保留规则缺口。 `src/backend/app/strategy/cards/fixtures.py:70–87` | 数据侧清单未覆盖按同版本因子换锚的模拟入场价。 |
| `ctx.holding_days`、`ctx.max_r_reached` | int 交易日、Decimal 无量纲；X3。留 `entry_anchor_factor`（无量纲）、`initial_stop/R`（元/股）、初始参数、每日日结和缺口以复算。 | 自成交后按 §1 的交易日及已定稿收盘推进；`prepare` 当前只提供部分上下文及最高收盘价，两个 X3 字段的生产适配仓内未找到。 `src/backend/app/features/pipeline.py:257–317`、`src/backend/app/strategy/cards/dsl.py:50–52`、`docs/strategies/cards/st_pullback_ma.md:160–161` | 无持仓不适用；有持仓时缺项给 `null` 并保留原因，禁止当作 0。时间已达且最大 R 未知时 X3 未知。 | D3「交易日历」仅有 2026 年、待确认写入并补历史，提供计日上游。数据侧清单未覆盖影子持有计日上下文、初始风险锚和最大 R 的逐日账本。 |
| `snapshot_id/hash`、来源归属、版本与时点 | 标识、摘要、版本及时间戳；关联行情、参数、日历、因子、账本、规则与缺口，复算使用同一版本。 | 日快照构建时生成并核对摘要，读取按所有者和快照 ID；回放须复核内容与冻结摘要。规则证据记录 as_of 和 registry 信息。 `src/backend/app/marketdata/daily_snapshot.py:348–373`、`src/backend/app/replay/baseline.py:211–225`、`src/backend/app/features/evaluation.py:60–94` | 不可绑定或冲突时搁置本次评估，记不可复算。 | C9「市场概览直接显示 `basis`」已定位展示问题、待修文案，仅涉及市场概览快照依据的显示。数据侧清单未覆盖影子快照标识、摘要、归属隔离及版本、时点审计绑定。 |

共用资格再核对 G-01。低价检查使用当日原价等值的 `qfq@as_of` 收盘，上市共用门槛和卡内 F2 分别记录。复牌资格需要停牌历史；若 `sf` 与可见成交证据冲突，记数据缺失，受影响日不进入指标。指数、公司行动、交易限制或开盘证据未覆盖时，在影子层保留规则轨迹及执行缺口。当前求值入口对 V1 缺数与若干执行缺数的处理层次不同，尤其封板原因需方向标志为真且限价非空。见 `src/backend/app/strategy/cards/fixtures.py:148–166`、`docs/strategies/system_components_T-R15.md:7–18`、`docs/strategies/_template.md:125–135`。

## 4. QFQ-1 后端排期需求

仓内需求登记同时列 S-01/S-02，原记录优先级 P1。当前 `CONTEXT` 有 `plan.stop_loss`、`plan.entry_price_qfq`、`ctx.holding_days`、`ctx.max_r_reached`、`ctx.highest_close_since_entry_qfq`，缺 `plan.stop_loss_qfq`。解析先验符号，S-02 X1b 原式 `f.close_qfq < plan.stop_loss_qfq` 返回 `dsl_unknown_symbol`；只有通过白名单才到角色检查。1128b 的脚本把该拒绝锁为现状，后续实现时须伴随同版本正负例重核。见 `docs/strategies/T-R16/engine_gaps.md:7–10`、`src/backend/app/strategy/cards/dsl.py:40–58`、`src/backend/app/strategy/cards/dsl.py:84–109`、`docs/strategies/G-STRAT-1128b/check_G-STRAT-1128b.py:76–82`、`docs/strategies/G-STRAT-1128b/README.md:24–26`。

- **符号和角色**。显式登记 `plan.stop_loss_qfq`，价格用 Decimal、元/股、`qfq@as_of`。沿用 `plan.*` 和持仓 `ctx.*` 的 `hold/weakening/exit` 角色限制，X1b 为 `exit/daily_close`。`entry/filter/veto/counter/invalidation` 引用须拒绝；保留未知符号拒绝和 `ctx.now_hhmm` 的现行时段规则。已有 X2、X3 字段需接供值。上下文字段由相同所有者、证券、计划和可见账本的可信适配器派生。见 `src/backend/app/strategy/cards/dsl.py:95–109`、`src/backend/app/strategy/cards/dsl.py:183–196`、`src/backend/app/strategy/cards/fixtures.py:70–87`。
- **冻结和逐日供值**。计划保存 `L_raw(s)`、冻结日 `s`、窗口证据、冻结及首次可见时间、计划版本和因子链。S-02 按 §7/§9 取候选信号日和之前 4 根有效 K，各自换至 `qfq@s` 再取低点，以 s 日原价尺度保存。到 T 用当时已生效且可见的同版本因子派生 `plan.stop_loss_qfq = L_raw(s) × A(s)/A(T)`，与同锚定稿收盘比较。晚到、缺因子或跨权息不兼容时为 `null` 并留证。无已绑定计划的规则不适用；已绑定且缺结构阈值须可见为未知。勿把原价 `plan.stop_loss` 用作隐式替代。见 `docs/strategies/T-R71/S-02_st_oversold_rebound.md:88`、`docs/strategies/T-R71/S-02_st_oversold_rebound.md:94–100`、`src/backend/app/features/pipeline.py:152–179`。
- **范围**。本单交付需求。S-01 v4 的 X1–X3 表达式、默认值和比例初始止损语义以现行卡为准；研究草稿的 X4 若采用 QFQ-1，需另单确定结构低点窗口、升版和重跑门禁。QFQ-2、特征状态变更、持久化/API 迁移、接线部署、实际数据接入、G6 实跑和 G7 决策另行处理。见 `docs/strategies/cards/st_pullback_ma.md:2–9`、`docs/strategies/cards/st_pullback_ma.md:155–163`、`docs/strategies/T-R16/S-01_st_pullback_ma.md:36–39`、`docs/strategies/T-R16/engine_gaps.md:9–10`。

| 后续验收用例（均用虚构输入） | 预期 |
| --- | --- |
| S-02 X1b 原式及非法角色 | 实现后原式解析通过；同一表达式置入 entry/filter/veto/counter/invalidation 时返回 `dsl_context_role`，任意其他未登记的 plan 键仍返回 `dsl_unknown_symbol`。移除 1128b 中对 X1b 固定拒绝的现状假定须以此证据为前提。 `docs/strategies/G-STRAT-1128b/check_G-STRAT-1128b.py:76–82` |
| S-02 X1b 冻结位与严格比较 | 在 1128b 的 S02-DOWN 基础补同计划冻结位和因子证据；等号不触发，仅盘中低于不触发，终态收盘严格低于才触发。加跨除权窗口、未来/缺因子、无计划和错误归属；旧候选信号回放保持原值。验证 X1b 真值，避免由已命中的 X1/X3/X4 掩盖。 `docs/strategies/G-STRAT-1128b/golden.yaml:82–89`、`docs/strategies/T-R71/S-02_st_oversold_rebound.md:96–100` |
| S-02 X1b 成交与顺延 | 收盘触发后最早下一交易日开盘卖出；停牌、连续封跌停或无可卖量逐日留阻断，到首个开盘可成交且有可卖量时按执行日开盘价；期间价回升不撤销该结构退出。终点仍不可卖记未完成退出。 `docs/strategies/T-R71/S-02_st_oversold_rebound.md:100` |
| S-01 X1、X2 回归 | X1 验有效 K 连续窗口与等号，X2 恰等比例止损价时命中；跨除权两价同锚。沿用 FX7 与 S01-DOWN，分别见 T+1 和一字跌停阻断。另以独立开盘证据验证未成交。 `docs/strategies/cards/st_pullback_ma.md:155–159`、`docs/strategies/cards/st_pullback_ma.md:307–333`、`docs/strategies/G-STRAT-1128b/golden.yaml:8–21` |
| S-01 X3 供值 | 先复跑给定 5 日、0.5R 的 FX8，再从虚构开盘成交、止损及逐日收盘独立生成上下文。覆盖入场日收盘、满 5 交易日时略低于 1R、恰好 1R、曾达 1R 后回落、盘中高点但收盘未达、停牌与缺 K、涨停未成交、除权、止损等于或高于入场价。单独检查 X3 真/假/未知，避免 FX8 的 X1 替代 X3 验证。 `docs/strategies/cards/st_pullback_ma.md:160–161`、`docs/strategies/cards/st_pullback_ma.md:334–360` |
| 快照端到端 | 同一冻结输入重复运行结果一致；盘中所得同日日行在 15:00 以后仍不能作为收盘，17:10 前记录不能进入自有日快照的终态序列，17:30 后才见的数据不回填该批结论。17:30 批次当时无终值则该批 `F2` 保持 `null`，禁止回填。F2 只取 T 日 18:00 主数据定稿后的独立晚批，晚批缺定稿证据时亦为 `null`，早批缺值不得取消或清空晚批。检查其他必需输入晚于主数据定稿时继续等待，缺值时不回退旧值、不推断，复放沿用原批次。覆盖外部归属、旧修订、预热 24/25 根有效 K，以及缺字段和真 0。 `src/backend/app/marketdata/quotes_read.py:37–64`、`src/backend/app/marketdata/daily_snapshot.py:23–25`、`src/backend/app/marketdata/daily_snapshot.py:309–335`、`docs/strategies/cards/st_pullback_ma.md:22` |

## 5. 参数及口径出处

分级沿用 1128b 定义。有据指仓内登记的公开出处支持同用途取值；「机制有据数值未验证」指旁证仅覆盖机制、相邻值或其他口径；「仓内定义」指仅有可定位的本地定义；「未验证」含草案取值及尚无裁定的细节。分级说明取值来源，S-01 数值在 A 股的样本外有效性仍未验证。见 `docs/strategies/G-STRAT-1128b/README.md:46–48`。

| 参数或同用途参数组 | 值 | 出处分级及定位 |
| --- | --- | --- |
| `rs_min` | 0.15，范围 0.10–0.30，步 0.05 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:122`、`docs/strategies/T-R74/param_audit.md:46` |
| `touch_pct` | 0.01，范围 0–0.03，步 0.005 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:123`、`docs/strategies/T-R74/param_audit.md:47` |
| `shrink_ratio` | 0.7，范围 0.5–0.9，步 0.05 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:124`、`docs/strategies/T-R74/param_audit.md:48` |
| `exit_confirm_days` | 2 根，范围 1–3，步 1 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:125`、`docs/strategies/T-R74/param_audit.md:49` |
| `hard_stop_pct` | 0.08，范围 0.05–0.12，步 0.01 | 机制有据数值未验证 · 公开研究的 8% 为动态扣费止损网格；范围、步长均为卡内定义。 `docs/strategies/cards/st_pullback_ma.md:126`、`docs/strategies/T-R74/param_audit.md:50` |
| `time_stop` | 5 交易日，范围 3–10，步 1 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:127`、`docs/strategies/cards/st_pullback_ma.md:163`、`docs/strategies/T-R74/param_audit.md:51` |
| `min_amount` | 5000 万元，范围 1000 万–5 亿元，步 1000 万元 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:128`、`docs/strategies/T-R74/param_audit.md:52` |
| `min_list_days` | 60 交易日，范围 30–250，步 10 | 机制有据数值未验证 · 国证采用 45，60 更严；范围、步长均为卡内定义。 `docs/strategies/cards/st_pullback_ma.md:19`、`docs/strategies/cards/st_pullback_ma.md:119–129`、`docs/strategies/G-STRAT-1128b/README.md:61` |
| `slippage_bp` | 10 bp，范围 0–50，步 1 | 仓内定义 · 基础估计，费用账本与模拟成交校准独立。 `docs/strategies/cards/st_pullback_ma.md:38`、`docs/strategies/cards/st_pullback_ma.md:130` |
| E2/E3/I1/X1 均线窗口 | 5/10/20 根 | 有据 · 公开取值参见 `docs/strategies/T-R74/param_audit.md:55–57`、`docs/strategies/G-STRAT-1128b/README.md:83` |
| E1 动量窗口 | 20 根，至少 21 根有效 K | 有据 · 20 日收益观察窗口有公开取值；计算所需 21 根由规则导出。 `docs/strategies/cards/st_pullback_ma.md:132–134`、`docs/strategies/T-R74/param_audit.md:58` |
| E4 均额 | 含当日 5 根 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:141–142` |
| F1/C2 均额 | 含当日 20 根 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:143–152` |
| C1 跌幅 | 1 日偏移，严格 < −5% | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:149–150` |
| C2 放量 | 严格 >1.5 倍 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:151–152` |
| X3 阈值 | 严格 <1R | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:160–161` |
| 卡预热 | 25 根有效 K | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:22` |
| 候选信号有效期与时间 | 1 交易日，最早 t+1 09:30 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:20`、`docs/strategies/cards/st_pullback_ma.md:165` |
| 证伪观察窗与门槛 | 5 日行业超额中位数 ≤0 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:57` |
| 证伪数量与胜率 | n≥30，5 日胜率 <45% | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:58` |
| 参数邻域 | `rs_min ±0.05`、`shrink_ratio ±0.1` | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:59` |
| 维度展示 | 0.67/0.33 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:164` |
| 验证观察与样本 | 1/5 日、min_n 30 | 仓内定义 · `docs/strategies/cards/st_pullback_ma.md:172–174` |
| F50 窗口与防抖 | MA20/60，有效最少 45 根，连续 2 日；预热 61 根，最低 45+1 | 仓内定义 · `docs/strategies/feature_spec.md:330–336` |
| 快照截止点 | 北京时间收盘 15:00、自有日快照终态 17:10、该快照观察截点 17:30 | 仓内定义 · `src/backend/app/marketdata/quotes_read.py:37–64`、`src/backend/app/marketdata/daily_snapshot.py:23–25` |
| 主数据可见时点 | F2 取 T 日 18:00 主数据批次定稿后的晚批；T 日新风险状态供次交易日 | 卡面与特征时点见 `docs/strategies/cards/st_pullback_ma.md:81`、`docs/strategies/feature_spec.md:986–987`；S-01 晚批接线未验证，见 C6 |
| G6 六类夹具、历史窗与触发边界 | ≥6 例、最近 120 交易日、0 或 >30% 告警 | 仓内定义 · `docs/strategies/card_promotion_gates.md:143–150`、`docs/strategies/cards/st_pullback_ma.md:171–177` |
| G6 重复度阈值及 G7 缺证要求 | Jaccard >0.9 告警；缺证据须为 0 | 仓内定义 · `docs/strategies/card_promotion_gates.md:148`、`docs/strategies/card_promotion_gates.md:156` |
| S-02 X1b 冻结窗口及执行 | 候选信号日及前 4 根共 5 根；退出最早次日开盘 | 仓内定义 · `docs/strategies/T-R71/S-02_st_oversold_rebound.md:96–100` |
| 交易制度与成本配置 | 板块/风险状态限价、例外日、整手及 T+1；费率和冲击档沿有效段 | 仓内定义 · `config/market_rules.yaml:4–60`、`docs/strategies/cards/st_pullback_ma.md:25–41`；个别数值的实际适用性和费用校准按卡面证据边界 |
| 共用资格 | G-01 上市满 30 交易日、低价 <2 元阻断；长停牌 ≥5 交易日的复牌首日入场预热 | 仓内定义 · `docs/strategies/system_components_T-R15.md:13–18`、`docs/strategies/_template.md:125–131`；F2 另用卡内 60 日 |
| R 轨迹与锚点 | 入场日 QFQ、只用收盘、最大值从 0 起；修订不改旧账 | 未验证 · 口径已裁定，收盘与最高价两种口径的对照未验证。 `docs/strategies/T-R71/S-01_st_pullback_ma.md:94`、`docs/strategies/G-STRAT-1128b/README.md:151` |
| 持有首日、停牌与退出重试 | 首日 0、停牌计开市日；退出逐日留证，到下一可成交开盘按实际成交价执行 | 未验证 · 口径已裁定，首日口径、停牌日按旧 R 新触发 X3 和退出重试接线未验证。 `docs/strategies/T-R71/S-01_st_pullback_ma.md:94–96` |
| 初始 S0 限价边界 | 用未截断比例价冻结 R，以限价约束执行价 | 未验证 · R 分母已裁定，截断适用范围未验证。 `docs/strategies/cards/st_pullback_ma.md:23`、`docs/strategies/cards/st_pullback_ma.md:110`、`docs/strategies/cards/st_pullback_ma.md:157–163` |
| 开盘可成交证据及模拟执行价格细则 | 采用可复算成交证据；具体粒度、滑点与多笔归并待定 | 未验证 · 开盘价有仓内依据，撮合证据仓内未找到。 `docs/strategies/cards/st_pullback_ma.md:20`、`docs/strategies/G-STRAT-1128b/README.md:26` |

## 裁定状态

依据编排者裁定 G-STRAT-ARB-1128 的①–⑥项。

- **C1（已裁定）** 以入场日实际成交或有证据的模拟成交的开盘原价 E 为固定锚，自入场日用定稿收盘累计最大有利幅度，日结逐日冻结，修订保留原轨迹。v4 与 1128b 现有规则仍按各求值日锚。收盘与最高价两种口径的对照未验证。
- **C2（已裁定）** 入场成交日计第 0 日，此后依交易所开市日计 1、2……，成交日定稿收盘可更新 R。停牌照计持有及固定 N 日观察日数，沿用此前可信最大 R，不增加有效 K；端点无有效价记缺口，日期不移动，已触发状态优先于未知。首日计日口径及停牌日按旧 R 新触发 X3 未验证。
- **C3（已裁定）** 冻结比例初始止损 `S0 = E × (1 − p.hard_stop_pct)`、`1R = E − S0`，R 分母不截断，执行限价另算。截断适用范围未验证；结构止损未来升版另定。
- **C4（已裁定）** 入场只在 t+1 开盘尝试一次，失败不建账、不自动顺延；新候选独立计算。已触发的退出遇阻逐日留证，到下一可成交开盘按实际成交价执行。开盘成交证据、撮合细则及 v4 退出重试接线未验证。
- **C5（已裁定）** G6 统计池与验收口径均为 §2 的个人池（本人持仓 ∪ 有效自选 ∪ 当时已出建议），逐日冻结成员快照，按证券×交易日去重，缺快照记缺口。非全A，不据此宣称 G6 全A体检通过。G6 报告列出分母 `n`，覆盖率取 `N`，触发率取 `E`；现行 `g6_history._stat` 在 `n < 30` 标 `small_sample: true`，`n < 5` 不展示数值。S-01 接线及该阈值在个人池的统计有效性未验证。研究性收益指标另走验证。
- **C6（F2 已裁定）** F2 只取 T 日 18:00 主数据批次定稿后的供值，主数据实际定稿和其他必需输入实际可见取较晚者，另冻晚批。17:30 批次当时无终值则该批 `F2` 保持 `null`，禁止回填。独立晚批缺定稿可见证据时亦为 `null`，早批缺值不得取消或清空晚批。缺值时不回退旧值、不推断。T 日新风险状态从次交易日生效。实际定稿可见时刻、晚批调度、供值接线及与卡文的一致性未验证。卡面时点见 `docs/strategies/cards/st_pullback_ma.md:81`。
- **C6（审核文案已裁定）** 审核页文案写「F2 取 18:00 晚批定稿值，17:30 批缺证为 null，禁止回填，晚批缺证亦 null，未验证」；依据编排者裁定 G-STRAT-ARB-1128。

## 需后端／数据确认项

- **数据**按 §3 与数据侧清单 G-DATA-1128（仓外）核对后续供值；确认证券/日历历史版本、字段单位、盘后与开盘的来源及首次可见时刻、逐日终态、修订链、本人数据隔离和可用覆盖。
- **数据**确认 F50 的实际指数定稿时点及历史防抖回放、F2 上市日与计日、停牌空值语义、主数据次日生效、一字板和无涨跌幅日的证据、除权参考价及复权因子版本链。
- **后端**交付影子开盘成交与持仓账本、日快照上下文字段的接线和 QFQ-1 角色/PIT 用例；同版本验预热、缺口、候选信号与方向性执行状态。
- **后端**提供 S-01 v4 G6 合格池与覆盖账本、可比集合、夹具覆盖和配额来源；研究员及架构师复核同版本证据后，G7 由用户本人批准。

## 各分级计数

以上参数表按行计，同用途组计一项；用例中的虚构输入不计策略参数。具名参数的范围和步长随默认值成组，出处边界在行内注明。

| 有据 | 机制有据数值未验证 | 仓内定义 | 未验证 | 合计 |
| ---: | ---: | ---: | ---: | ---: |
| 2 | 2 | 27 | 4 | 35 |
