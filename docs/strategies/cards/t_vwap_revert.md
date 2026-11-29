# T-01 日内均价偏离回归（v1）
文档生命周期为 draft。用户可选模板，仅限盘后统计研究。分钟与 VWAP 延迟未实测，参数默认不生效，不产生盘中候选信号、草案或通知。

```yaml strategy-card
key: t_vwap_revert
version_no: 1
name: 日内均价偏离回归
category: intraday_t
horizons: [intraday_t]
card_id: T-01
mount_policy: user
sources:
  - {title: 策略目录 §3 T-01, kind: internal, url_or_ref: "docs/strategies/catalog.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
  - {title: T-R16 T-01 研究稿, kind: internal, url_or_ref: "docs/strategies/T-R16/T-01_t_vwap_revert.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
principle_text: 偏离当日均价后可能回归。单边趋势日可能继续偏离。按分钟重放时需同时观察回补和未回补的路径。
hypothesis:
  why_it_works: 在有足量昨日可卖底仓的条件下，显著偏离后回到回补带的频率可能高于同股同日随机时点。
  falsified_by: ["截止时刻前的回补率不高于同股同日随机时点", "尾盘未回补比例超过研究稿示例 30%（未验证）"]
dimensions: [{dimension: technical, role: core}, {dimension: sector_market, role: veto}]
universe: {pool: 持仓, boards: {main: true, chinext: true, star: true, bse: false}, security_types: [stock]}
scan: {schedule: daily_close, mode: post_close_stats}
entry:
  - {ref: E1, text: 连续两根已收分钟线达偏离门槛, status: quantified}
counter_evidence:
  - {ref: C1, text: 同侧偏离继续扩大，回归假设承压, status: quantified}
invalidation:
  - {ref: I1, text: 前一日下行环境使先买腿前提失效, status: quantified}
exit:
  - {ref: X1, text: 有未配对腿时进入回补带, status: quantified}
  - {ref: X2, text: 当日未回补腿到时止损, status: quantified}
  - {ref: X3, text: 先卖腿继续上偏的止损边界, status: quantified}
  - {ref: X4, text: 先买腿继续下偏的止损边界, status: quantified}
data_needs:
  - {feature_key: f.vwap_intraday, frequency: 1m, adjust: none, available_at: 当日分钟收完且该时点已可见}
  - {feature_key: f.vwap_dev, frequency: 1m, adjust: none, available_at: 当日分钟收完且该时点已可见}
  - {feature_key: f.intraday_sigma, frequency: 1m, adjust: none, available_at: 当日分钟收完且该时点已可见}
  - {feature_key: f.close_qfq, frequency: daily, adjust: qfq, available_at: T−1 盘后定稿，仅供前收对照}
  - {feature_key: f.limit_up_price, frequency: daily, adjust: none, available_at: T 日开盘前交易规则及基准齐备}
  - {feature_key: f.limit_down_price, frequency: daily, adjust: none, available_at: T 日开盘前交易规则及基准齐备}
  - {feature_key: f.market_regime, frequency: daily, adjust: qfq, available_at: T−1 盘后可见的 G-02 分类}
epistemic:
  hypothesis: hypothesis
  params_schema.k: hypothesis
  params_schema.revert_band: hypothesis
  params_schema.stop_mult: hypothesis
  params_schema.trend_abs_pct: hypothesis
  params_schema.t_ratio: hypothesis
  params_schema.max_t_per_day: hypothesis
  params_schema.min_edge_cost_mult: hypothesis
  params_schema.last_entry_hhmm: hypothesis
  params_schema.time_stop_hhmm: hypothesis
  confirmation_and_warmup: hypothesis
  absolute_deviation_floor: hypothesis
  unpaired_fraction_limit: hypothesis
validation_summary: {type: rule, window: 未执行, benchmark: 同股同日随机时点, cost_model: 分腿按交易日估算（未验证）, oos_result: 未验证, trade_log_ref: null}
```

```yaml strategy-spec
key: t_vwap_revert
version_no: 1
horizons: [intraday_t]
kind: rule_template
params_schema:
  k: {type: float, default: 2, min: 1, max: 4, step: 0.5, desc: 偏离的波动倍数（未验证）}
  revert_band: {type: float, default: 0.5, min: 0.2, max: 1, step: 0.1, desc: 回补带波动倍数（未验证）}
  stop_mult: {type: float, default: 1.5, min: 1, max: 3, step: 0.5, desc: 偏离扩大倍数（未验证）}
  trend_abs_pct: {type: float, default: 0.05, min: 0.02, max: 0.08, step: 0.01, desc: 单边趋势幅度（未验证）}
  t_ratio: {type: float, default: 0.3, min: 0.1, max: 0.5, step: 0.1, desc: 可卖底仓比例上限（未验证）}
  max_t_per_day: {type: int, default: 1, min: 1, max: 2, step: 1, desc: 每天配对次数上限（未验证）}
  min_edge_cost_mult: {type: float, default: 2, min: 1, max: 5, step: 0.5, desc: 偏离与往返费用的最小倍数（未验证）}
  last_entry_hhmm: {type: int, default: 1430, min: 1430, max: 1430, step: 1, desc: 末次开腿前界（北京时间 HHMM）（未验证）}
  time_stop_hhmm: {type: int, default: 1450, min: 1450, max: 1450, step: 1, desc: 当日时间止损（北京时间 HHMM）（未验证）}
rules:
  - {id: E1, role: entry, dimension: technical, eval_time: intraday_1m, weight: 1, status: quantified,
     expr: "(f.vwap_dev >= max2(0.012, p.k * f.intraday_sigma) or f.vwap_dev <= -max2(0.012, p.k * f.intraday_sigma)) for 2 bars", required_features: [f.vwap_dev, f.intraday_sigma]}
  - {id: F1, role: filter, dimension: technical, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "f.vwap_dev * ref(f.vwap_dev, 1) > 0 and f.intraday_sigma > 0 and ref(f.intraday_sigma, 1) > 0 and ref(f.vwap_intraday, 29) > 0", required_features: [f.vwap_dev, f.intraday_sigma, f.vwap_intraday]}
  - {id: H1, role: hold, dimension: technical, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "ctx.sellable_qty > 0 and ctx.now_hhmm >= 945 and ctx.now_hhmm < p.last_entry_hhmm", required_features: []}
  - {id: C1, role: counter, dimension: technical, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "f.vwap_dev * ref(f.vwap_dev, 1) > 0 and f.vwap_dev * f.vwap_dev > ref(f.vwap_dev, 1) * ref(f.vwap_dev, 1)", required_features: [f.vwap_dev]}
  - {id: I1, role: invalidation, dimension: sector_market, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "f.market_regime == 'downtrend'", required_features: [f.market_regime]}
  - {id: X1, role: exit, dimension: technical, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "between(f.vwap_dev, -p.revert_band * f.intraday_sigma, p.revert_band * f.intraday_sigma) and f.intraday_sigma > 0", required_features: [f.vwap_dev, f.intraday_sigma]}
  - {id: X2, role: exit, dimension: technical, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "ctx.now_hhmm >= p.time_stop_hhmm", required_features: []}
  - {id: X3, role: exit, dimension: technical, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "f.vwap_dev >= p.stop_mult * p.k * f.intraday_sigma and f.intraday_sigma > 0", required_features: [f.vwap_dev, f.intraday_sigma]}
  - {id: X4, role: exit, dimension: technical, eval_time: intraday_1m, weight: 0, status: quantified,
     expr: "f.vwap_dev <= -p.stop_mult * p.k * f.intraday_sigma and f.intraday_sigma > 0", required_features: [f.vwap_dev, f.intraday_sigma]}
action_map: {entry_all_core_pass: wait, exit: wait, held_hold: wait, else: wait}
stops: {stop_loss: null, take_profit: null, time_stop_days: 1}
```

仅使用同一交易日已收完且 available_at ≤ t 的 1 分钟不复权数据，开日重置，当日终值不回填。VWAP 用当日累计成交额除以累计股数，累计量为零或停牌缺数。dev 为现价相对 VWAP 的比例，σ 为已收分钟收益样本标准差乘有效收益数的平方根，不含隔夜。特征规范至少 15 个收益，本卡另要求 30 根已收 bar；09:45 ≤ t < 14:30、1.2% 绝对界与连续两次确认是 catalog 示例，正式稿按已收分钟采样，均未验证。

先卖后买看正偏离，先买后卖看负偏离，两方向都需足量 T−1 及以前的可卖底仓；无底仓对应 NO_POSITION，可卖不足对应 T1_NOT_SELLABLE。不得卖出当日新买入的股份。按市场整手规则、底仓比例、日次数和每腿往返费用约束，预期价差需覆盖规定倍数的往返费用。H1 只核对底仓和开腿时窗，按旧股数量限制配对规模仍需腿级控制。用当时可比的前收与分钟价排除单边涨跌超趋势界限，当日除权且无可比基准则跳过。前日环境缺失、H-01 转弱或离场均不能放行先买腿。G-01/N-01 按方向独立检查。

只对已开且同一笔未配对 T 腿解释 X1–X4。上、下偏止损分别用于先卖、先买腿。时间止损为当日 14:50，1 表示同一个交易日；遇停牌或封板记未能回补，不能假定成交。通用求值器只核对数值边界；趋势过滤、费用与底仓配对未完整接线，action_map 全为 wait。窗口、次数、时刻、比例、两次确认与 30% 证伪界均未验证；分钟覆盖、延迟和回补统计均未验证，缺数据不启动盘中运行。

```yaml validation
methods: [fixture, trigger_stats]
feature_requests: []
horizon_days: [1]
min_n: 30
fixtures:
  - id: T01-1
    desc: 【虚构】正偏等于双倍且同侧扩大
    security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}
    as_of: "2026-11-26"
    series: {f.vwap_dev: [0.02, 0.022], f.intraday_sigma: [0.01, 0.011], f.vwap_intraday: [10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10]}
    holding: {qty: 1000, sellable: 1000}
    ctx: {ctx.sellable_qty: 1000, ctx.now_hhmm: 1010}
    expect: {state: hold_ok, action: wait, rule_ids_passed: [E1, F1, H1, C1]}
  - id: T01-2
    desc: 【虚构】仅一根偏离，前根未确认
    security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}
    as_of: "2026-11-26"
    series: {f.vwap_dev: [0, -0.02], f.intraday_sigma: [0.01, 0.01]}
    holding: {qty: 1000, sellable: 1000}
    expect: {state: hold_ok, action: wait, rule_ids_passed: []}
  - id: T01-3
    desc: 【虚构】前日下行且下偏到止损界
    security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}
    as_of: "2026-11-26"
    features: {f.market_regime: downtrend, f.vwap_dev: -0.03, f.intraday_sigma: 0.01}
    holding: {qty: 1000, sellable: 1000}
    expect: {state: exit_signal, action: wait, rule_ids_passed: [I1, X4]}
  - id: T01-4
    desc: 【虚构】回补带边界
    security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}
    as_of: "2026-11-26"
    features: {f.vwap_dev: 0.005, f.intraday_sigma: 0.01}
    holding: {qty: 1000, sellable: 1000}
    expect: {state: exit_signal, action: wait, rule_ids_passed: [X1]}
  - id: T01-5
    desc: 【虚构】截止时刻且上偏仍扩大
    security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}
    as_of: "2026-11-26"
    features: {f.vwap_dev: 0.03, f.intraday_sigma: 0.01}
    holding: {qty: 1000, sellable: 1000}
    ctx: {ctx.now_hhmm: 1450}
    expect: {state: exit_signal, action: wait, rule_ids_passed: [X2, X3]}
  - id: T01-6
    desc: 【虚构】分钟全缺且无底仓
    security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}
    as_of: "2026-11-26"
    features: {}
    expect: {state: insufficient_data, action: wait, rule_ids_passed: []}
```
