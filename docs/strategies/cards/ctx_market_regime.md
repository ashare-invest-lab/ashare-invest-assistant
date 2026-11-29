# G-02 大盘环境上下文（v1）
文档生命周期为 draft。仅向 RC3 和引用模板提供 f.market_regime。

```yaml strategy-card
key: ctx_market_regime
version_no: 1
name: 大盘环境上下文
category: trend
horizons: [intraday_t, short, swing, long]
card_id: G-02
mount_policy: system_only
sources:
  - {title: 策略目录 §3 G-02, kind: internal, url_or_ref: "docs/strategies/catalog.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
  - {title: T-R15 系统组件边界, kind: internal, url_or_ref: "docs/strategies/system_components_T-R15.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
principle_text: 指数和宽度同时确认才划分方向。有效数据下其余组合归入震荡。缺数时环境未知。
hypothesis:
  why_it_works: 指数趋势与上涨家数占比共同反映市场方向。
  falsified_by: ["样本外下行状态与其他状态的趋势卡结果无区分度"]
dimensions: [{dimension: sector_market, role: core}]

entry: []
counter_evidence:
  - {text: 指数与市场宽度背离，单看指数会误分环境, expr: null, status: to_quantify}
invalidation:
  - {text: 任一最小输入不足时当日分类失效，输出 null, expr: null, status: to_quantify}
exit: []
index_input: {series: 沪深300收盘, frequency: daily, adjust: none, available_at: 日快照定稿且查询时可见}
data_needs:
  - {feature_key: f.market_breadth, frequency: daily, adjust: none, available_at: 当日全市场宽度快照盘后可见}
epistemic:
  hypothesis: hypothesis
  context_policy.windows: hypothesis
  context_policy.thresholds: hypothesis
  context_policy.confirm_days: hypothesis
validation_summary: {type: rule, window: 未执行, benchmark: T-R15 组件边界, cost_model: 不适用, oos_result: 未验证, trade_log_ref: null}
```

```yaml strategy-spec
key: ctx_market_regime
version_no: 1
horizons: [intraday_t, short, swing, long]
kind: rule_template
params_schema: {}
rules: []
action_map: {}
context_policy: {output: f.market_regime, values: [uptrend, range, downtrend], windows: {fast: 20, slow: 60, breadth: 20, min_breadth: 15}, thresholds: {up: 0.50, down: 0.40}, confirm_days: 2}
stops: {stop_loss: null, take_profit: null, time_stop_days: null}
```

取沪深300 不复权指数有效收盘与同日截点的上涨家数占比。宽度按当天有成交的沪深 A 股计数，平盘留在分母，停牌剔除。日线行须在该交易日北京时间 15:00 后（含）取得且当时可见，日快照另守 17:10。指数至少 60 根，宽度近 20 日至少 15 个有效值，均值只除以有效值数。指数收盘及 MA20 都严格高于 MA60 且宽度均值 > 0.50 为 uptrend；都严格低于 MA60 且宽度 < 0.40 为 downtrend；其余为 range。新状态连续 2 个交易日成立才切换，期间沿用已有有效状态。最小输入缺失即输出 null，不能沿用旧值或填 range。只用 as_of 及以前定稿且当时可见的输入。

上述窗口、阈值与确认日数来自 catalog 示例及 T-R15，分类效果未验证。本机沪深300 日线为 0，历史宽度覆盖未验证。引用此键的 veto 遇 null 时，买入草案记 KEY_DATA_MISSING，RC3 区间留空。情绪周期六阶段有条件，涨停池覆盖与阶段阈值未验证。组件不挂交易规则，入场、离场和止损均不适用。六个虚构例的 component_input 为指数与宽度的窗口摘要。

```yaml validation
methods: [fixture, trigger_stats]
feature_requests: []
fixtures:
  - {id: G02-1, desc: 【虚构】上行连续确认,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {previous: range, index_n: 61, breadth_n: 20, close: 12, ma20: 11, ma60: 10, breadth_mean: 0.51, streak: 2},
     expect: {f.market_regime: uptrend}}
  - {id: G02-2, desc: 【虚构】上行仅一日,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {previous: range, index_n: 61, breadth_n: 20, close: 12, ma20: 11, ma60: 10, breadth_mean: 0.51, streak: 1},
     expect: {f.market_regime: range}}
  - {id: G02-3, desc: 【虚构】宽度恰等上界,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {previous: range, index_n: 61, breadth_n: 15, close: 12, ma20: 11, ma60: 10, breadth_mean: 0.50, streak: 2},
     expect: {f.market_regime: range}}
  - {id: G02-4, desc: 【虚构】下行连续确认,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {previous: range, index_n: 61, breadth_n: 20, close: 8, ma20: 9, ma60: 10, breadth_mean: 0.39, streak: 2},
     expect: {f.market_regime: downtrend}}
  - {id: G02-5, desc: 【虚构】宽度缺数,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {previous: range, index_n: 61, breadth_n: 14},
     expect: {f.market_regime: null}}
  - {id: G02-6, desc: 【虚构】指数不足,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {previous: range, index_n: 59, breadth_n: 20},
     expect: {f.market_regime: null}}
```
