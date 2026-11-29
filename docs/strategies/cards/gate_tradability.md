# G-01 可交易性闸门（v1）
文档生命周期为 draft。系统按方向挂载到所有模板，执行层汇总不可执行原因。

```yaml strategy-card
key: gate_tradability
version_no: 1
name: 可交易性闸门
category: risk
horizons: [intraday_t, short, swing, long]
card_id: G-01
mount_policy: system_only
sources:
  - {title: 策略目录 §3 G-01, kind: internal, url_or_ref: "docs/strategies/catalog.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
  - {title: T-R15 系统组件边界, kind: internal, url_or_ref: "docs/strategies/system_components_T-R15.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
principle_text: 风险状态和方向共同决定草案能否执行。持有证券仍评估退出候选信号。每项限制依其证据解除。
hypothesis:
  why_it_works: 逐项检查可区分买入否决和暂时不可成交。
  falsified_by: ["低价买入放行，或低价本身阻断卖出", "缺失状态被判为通过"]
dimensions: [{dimension: technical, role: veto}]
universe: {pool: 持仓 ∪ 自选, boards: {main: true, chinext: true, star: true, bse: false}, security_types: [stock]}

entry: []
counter_evidence:
  - {ref: C1, text: 风险警示或退市整理构成可交易性反证, status: quantified}
  - {text: 停牌标记与同刻成交证据矛盾时须重查快照或分钟记录, expr: null, status: to_quantify}
invalidation:
  - {ref: I1, text: 次日重评时低价否决解除, status: quantified}
exit: []
data_needs:
  - {feature_key: f.close_qfq, frequency: daily, adjust: qfq, available_at: T 日盘后定稿且可见}
  - {feature_key: f.is_suspended, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.is_st, frequency: daily, adjust: none, available_at: 交易所标记生效且已可见}
  - {feature_key: f.is_delisting_period, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.list_days, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.limit_up_price, frequency: daily, adjust: none, available_at: 当日规则及基准价可见后}
  - {feature_key: f.limit_locked_up, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.limit_down_price, frequency: daily, adjust: none, available_at: 当日规则及基准价可见后}
  - {feature_key: f.limit_locked_down, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
epistemic:
  hypothesis: hypothesis
  params_schema.min_list_days: hypothesis
  params_schema.price_floor: hypothesis
validation_summary: {type: rule, window: 未执行, benchmark: T-R15 组件边界, cost_model: 不适用, oos_result: 未验证, trade_log_ref: null}
```

```yaml strategy-spec
key: gate_tradability
version_no: 1
horizons: [intraday_t, short, swing, long]
kind: rule_template
params_schema:
  min_list_days: {type: int, default: 30, min: 30, max: 30, step: 1, desc: 上市交易日下限（未验证）}
  price_floor: {type: int, default: 2, min: 2, max: 2, step: 1, desc: 每股价格下限（未验证）}
rules:
  - {id: C1, role: counter, dimension: technical, eval_time: daily_close, weight: 0, status: quantified, expr: "f.is_st or f.is_delisting_period", required_features: [f.is_st, f.is_delisting_period]}
  - {id: V1, role: veto, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.close_qfq < p.price_floor", required_features: [f.close_qfq]}
  - {id: I1, role: invalidation, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.close_qfq >= p.price_floor", required_features: [f.close_qfq]}
action_map: {}
stops: {stop_loss: null, take_profit: null, time_stop_days: null}
```

买入方向的 C1 的执行后果为下表的 ST_OR_DELISTING；V1 以 T 日 qfq@T 比较，命中为 vetoed，无低价原因码。两项阈值来自 T-R15，经验有效性未验证。本机 qfq 为 0，低价检查缺数。日线 fetched_at 须在该交易日北京时间 15:00 或以后且查询时已可见，日快照另守 17:10 定稿。

| 证据 | 原因与解除 |
|---|---|
| 确认停牌 | SUSPENDED，复牌首根有效日 K 可见后重评 |
| ST 或退市整理 | ST_OR_DELISTING，交易所撤销对应状态后重评 |
| 上市日数低于下限 | NEW_LISTING，达到下限解除 |
| 一字涨停 | LIMIT_LOCKED，盘中打开涨停后重评 |
| 必需字段缺失或停牌证据冲突 | KEY_DATA_MISSING，列出缺失键，新快照补齐且一致后重评。ST 未知保守拦买，年龄未知不得放行 |

卖出方向保留原模板状态，停牌仍记 SUSPENDED，一字跌停仍记 LIMIT_LOCKED，均带 direction=sell。跌停打开或复牌后分别重评。读 market_rules 当日生效段，已确认的无涨跌幅日限价为 null，跳过封板检查；其他未知不可放行。各原因独立解除。组件自身不产生入场、离场或止损。六个虚构边界例中，未列出的检查均满足，方向由被挂载模板提供。

```yaml validation
methods: [fixture, trigger_stats]
feature_requests: []
fixtures:
  - {id: G01-1, desc: 【虚构】低于界限,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, template_state: entry_ok},
     features: {f.close_qfq: 1.9},
     expect: {state: vetoed, reason_codes: []}}
  - {id: G01-2, desc: 【虚构】两项界限相等,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, template_state: entry_ok},
     features: {f.close_qfq: 2, f.list_days: 30},
     expect: {state: entry_ok, reason_codes: []}}
  - {id: G01-3, desc: 【虚构】上市不满且风险警示,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, template_state: entry_ok},
     features: {f.list_days: 29, f.is_st: true},
     expect: {state: entry_ok, reason_codes: [ST_OR_DELISTING, NEW_LISTING]}}
  - {id: G01-4, desc: 【虚构】低价不否决卖出，一字跌停,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: sell, template_state: exit_signal},
     features: {f.close_qfq: 1.9, f.limit_locked_down: true, f.limit_down_price: 1.9},
     expect: {state: exit_signal, reason_codes: [LIMIT_LOCKED], reason_details: {LIMIT_LOCKED: {direction: sell}}}}
  - {id: G01-5, desc: 【虚构】卖出但停牌,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: sell, template_state: weakening},
     features: {f.is_suspended: true},
     expect: {state: weakening, reason_codes: [SUSPENDED], reason_details: {SUSPENDED: {direction: sell}}}}
  - {id: G01-6, desc: 【虚构】停牌标记未知,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, template_state: entry_ok},
     features: {f.is_suspended: null},
     expect: {state: entry_ok, reason_codes: [KEY_DATA_MISSING]}}
```
