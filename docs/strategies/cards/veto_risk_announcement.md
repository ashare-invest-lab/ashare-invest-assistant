# N-01 风险公告否决（v1）
文档生命周期为 draft。系统挂载到含买入动作的模板，单独记录持仓反证。

```yaml strategy-card
key: veto_risk_announcement
version_no: 1
name: 风险公告否决
category: event
horizons: [intraday_t, short, swing, long]
card_id: N-01
mount_policy: system_only
sources:
  - {title: 策略目录 §3 N-01, kind: internal, url_or_ref: "docs/strategies/catalog.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
  - {title: T-R15 系统组件边界, kind: internal, url_or_ref: "docs/strategies/system_components_T-R15.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
principle_text: 用带版本的标题词表识别风险事件。只在当时可见的公告窗口内计数。标题误命中或漏抓会影响判定。
hypothesis:
  why_it_works: 买入草案须有可核查的风险公告覆盖。
  falsified_by: ["公告源未验证或过期时买入草案仍获放行", "持仓反证单独触发退出"]
dimensions: [{dimension: news, role: veto}]

entry: []
counter_evidence:
  - {ref: C1, text: 已持有仅记录反证, status: quantified}
invalidation:
  - {ref: I1, text: 零命中使既有标题命中失效，能否解除草案阻断另查来源和新鲜度, status: quantified}
exit: []
data_needs:
  - {feature_key: f.ann_risk_count_10d, frequency: event, adjust: none, available_at: 日期公告在次一交易日 09:30 及首次可见后, missing_policy: veto_unknown}
epistemic:
  hypothesis: hypothesis
  risk_window_10d: hypothesis
  positive_count_threshold: hypothesis
validation_summary: {type: rule, window: 未执行, benchmark: T-R15 组件边界, cost_model: 不适用, oos_result: 未验证, trade_log_ref: null}
```

```yaml strategy-spec
key: veto_risk_announcement
version_no: 1
horizons: [intraday_t, short, swing, long]
kind: rule_template
params_schema: {}
rules:
  - {id: V1, role: veto, dimension: news, eval_time: event, weight: 0, status: quantified,
     expr: "f.ann_risk_count_10d > 0", required_features: [f.ann_risk_count_10d]}
  - {id: C1, role: counter, dimension: news, eval_time: event, weight: 0, status: quantified,
     expr: "f.ann_risk_count_10d > 0", required_features: [f.ann_risk_count_10d]}
  - {id: I1, role: invalidation, dimension: news, eval_time: event, weight: 0, status: quantified, expr: "f.ann_risk_count_10d == 0", required_features: [f.ann_risk_count_10d]}
action_map: {}
stops: {stop_loss: null, take_profit: null, time_stop_days: null}
```

近 10 个交易日按版本化风险词表匹配标题，缺失与过期不计为零。发布时刻与 first_seen_at 取较晚者，仅日期公告还须等次一交易日北京时间 09:30。按 T-R15，已知命中优先：买入为 vetoed，同项不重复报缺数。无已知命中时，计数缺失、数据过期或公告源非 verified_live，保留模板状态与候选信号展示，但以 KEY_DATA_MISSING 阻断买入草案，missing 为 [f.ann_risk_count_10d]。只有新鲜新快照中字段非空且公告源 verified_live 才解除缺数，再判命中。

对持仓只加 counter，保留原离场判断，不触发卖出、止损或减仓。当前公告源尚无 verified_live 证据。10 日和命中数 > 0 为 T-R15 规则，经验有效性未验证。六例的 source_status 只是虚构输入，买入例以模板已达 entry_ok 为前提。

```yaml validation
methods: [fixture, trigger_stats]
feature_requests: []
fixtures:
  - {id: N01-1, desc: 【虚构】已知命中优先,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, source_status: declared, fresh: true},
     features: {f.ann_risk_count_10d: 1},
     expect: {state: vetoed, reason_codes: []}}
  - {id: N01-2, desc: 【虚构】未知计数,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, source_status: verified_live, fresh: true},
     features: {f.ann_risk_count_10d: null},
     expect: {state: entry_ok, reason_codes: [KEY_DATA_MISSING]}}
  - {id: N01-3, desc: 【虚构】零计数但来源未验证,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, source_status: declared, fresh: true},
     features: {f.ann_risk_count_10d: 0},
     expect: {state: entry_ok, reason_codes: [KEY_DATA_MISSING]}}
  - {id: N01-4, desc: 【虚构】过期零计数,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, source_status: verified_live, fresh: false},
     features: {f.ann_risk_count_10d: 0},
     expect: {state: entry_ok, reason_codes: [KEY_DATA_MISSING]}}
  - {id: N01-5, desc: 【虚构】新鲜且确认零命中,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: buy, source_status: verified_live, fresh: true},
     features: {f.ann_risk_count_10d: 0},
     expect: {state: entry_ok, reason_codes: []}}
  - {id: N01-6, desc: 【虚构】持仓命中只加反证,
     security: {code: SYNTH-A, board: main, list_date: "2020-01-02"}, as_of: "2026-11-26",
     component_input: {direction: held, source_status: verified_live, fresh: true},
     features: {f.ann_risk_count_10d: 1},
     expect: {state: hold_ok, rule_ids_passed: [C1], reason_codes: []}}
```
