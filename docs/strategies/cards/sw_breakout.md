# W-02 波段收敛放量突破（v1）
文档生命周期为 draft。用户可选模板。只在盘后对收敛、突破、放量三个条件同时成立的样本研究候选信号。

```yaml strategy-card
key: sw_breakout
version_no: 1
name: 波段收敛放量突破
category: momentum
horizons: [swing]
card_id: W-02
mount_policy: user
sources:
  - {title: 策略目录 §3 W-02, kind: internal, url_or_ref: "docs/strategies/catalog.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
  - {title: T-R16 W-02 研究稿, kind: internal, url_or_ref: "docs/strategies/T-R16/W-02_sw_breakout.md", source_version: 25fc72ed, license: 项目文档, license_status: idea_only}
principle_text: 当日带宽处于自身低分位时，放量越过此前高点可能表示波动扩张。等于前高仍落在原区间。封板可使次日无法成交。
hypothesis:
  why_it_works: 收敛与放量同时出现的突破，其假突破频率可能低于只看收盘新高的样本。
  falsified_by: ["三日内跌回原突破位下方 3% 的比例与基准无差异", "样本外十日扣费超额中位数不大于零"]
dimensions: [{dimension: technical, role: core}, {dimension: sector_market, role: veto}]
universe: {pool: 持仓 ∪ 自选, boards: {main: true, chinext: true, star: true, bse: false}, security_types: [stock]}
scan: {schedule: daily_close}
entry:
  - {ref: E1, text: 当日带宽处于低分位, status: quantified}
  - {ref: E2, text: 收盘严格越过截至昨日的二十日最高收盘, status: quantified}
  - {ref: E3, text: 当日成交额达到放量门槛, status: quantified}
counter_evidence:
  - {ref: C1, text: 收在涨停价，次日成交约束须独立评估, status: quantified}
  - {text: 主板单日涨幅超 9.5% 的近涨停反证须按板块和当日规则区分，其他板块换算未验证, expr: null, status: to_quantify}
invalidation:
  - {ref: I2, text: 适用的上涨或震荡环境失效, status: quantified}
  - {text: 研究稿 I1 跟踪入场后三日内相对入场价回落超过 fail_pct，持仓锚仅用于事后跟踪, expr: null, status: to_quantify}
exit:
  - {ref: X1, text: 同基准入场价比例止损, status: quantified}
  - {ref: X2, text: 连续两日收盘低于十日均线, status: quantified}
  - {ref: X3, text: 最长持有期届满, status: quantified}
  - {ref: X4, text: 三日后仍未达半个 R 的时间止损, status: quantified}
  - {text: 原突破位回撤超过 fail_pct 的结构退出待 QFQ-2 派生可用, expr: null, status: to_quantify}
data_needs:
  - {feature_key: f.close_qfq, frequency: daily, adjust: qfq, available_at: T 日盘后定稿且可见}
  - {feature_key: f.boll_bw20, frequency: daily, adjust: qfq, available_at: T 日盘后定稿且可见}
  - {feature_key: f.boll_bw20_pct120, frequency: daily, adjust: qfq, available_at: T 日盘后定稿且可见}
  - {feature_key: f.market_regime, frequency: daily, adjust: qfq, available_at: T 日盘后定稿且可见}
  - {feature_key: f.amount, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.amount_20d_avg, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.list_days, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.is_limit_up_close, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.is_suspended, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.limit_locked_up, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
  - {feature_key: f.limit_locked_down, frequency: daily, adjust: none, available_at: T 日盘后定稿且可见}
epistemic:
  hypothesis: hypothesis
  params_schema.bw_pct120_th: hypothesis
  params_schema.vol_mult: hypothesis
  params_schema.fail_pct: hypothesis
  params_schema.stop_pct: hypothesis
  params_schema.max_hold: hypothesis
  params_schema.min_amount: hypothesis
  params_schema.min_list_days: hypothesis
  params_schema.slippage_bp: estimate
  fixed_windows_and_thresholds: hypothesis
  costs.impact_tiers: estimate
validation_summary: {type: rule, window: 未执行, benchmark: 无收敛筛选的二十日新高, cost_model: 按交易日选段与冲击分档估算，未验证, oos_result: 未验证, trade_log_ref: null}
```

```yaml strategy-spec
key: sw_breakout
version_no: 1
horizons: [swing]
kind: rule_template
params_schema:
  bw_pct120_th: {type: float, default: 0.2, min: 0.05, max: 0.4, step: 0.05, desc: 带宽分位上界（未验证）}
  vol_mult: {type: float, default: 1.5, min: 1.2, max: 3, step: 0.1, desc: 当日成交额相对均额倍数（未验证）}
  fail_pct: {type: float, default: 0.03, min: 0.01, max: 0.05, step: 0.01, desc: 突破失败回撤界（未验证）}
  stop_pct: {type: float, default: 0.05, min: 0.03, max: 0.1, step: 0.01, desc: 入场价止损比例（未验证）}
  max_hold: {type: int, default: 20, min: 10, max: 40, step: 5, desc: 最长持有交易日（未验证）}
  min_amount: {type: float, default: 50000000, min: 10000000, max: 500000000, step: 10000000, desc: 研究用二十日均额下限（未验证）}
  min_list_days: {type: int, default: 120, min: 60, max: 250, step: 10, desc: 上市交易日下限（未验证）}
  slippage_bp: {type: float, default: 15, min: 0, max: 50, step: 1, desc: 单边滑点估算（未验证）}
rules:
  - {id: E1, role: entry, dimension: technical, eval_time: daily_close, weight: 1, status: quantified,
     expr: "f.boll_bw20_pct120 <= p.bw_pct120_th", required_features: [f.boll_bw20_pct120]}
  - {id: E2, role: entry, dimension: technical, eval_time: daily_close, weight: 1, status: quantified,
     expr: "f.close_qfq > ref(highest(f.close_qfq, 20), 1)", required_features: [f.close_qfq]}
  - {id: E3, role: entry, dimension: technical, eval_time: daily_close, weight: 1, status: quantified,
     expr: "f.amount >= f.amount_20d_avg * p.vol_mult", required_features: [f.amount, f.amount_20d_avg]}
  - {id: F1, role: filter, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.amount_20d_avg >= p.min_amount and f.list_days >= p.min_list_days", required_features: [f.amount_20d_avg, f.list_days]}
  - {id: F2, role: filter, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "ref(f.close_qfq, 139) > 0", required_features: [f.close_qfq]}
  - {id: V1, role: veto, dimension: sector_market, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.market_regime == 'downtrend'", required_features: [f.market_regime]}
  - {id: C1, role: counter, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.is_limit_up_close == True", required_features: [f.is_limit_up_close]}
  - {id: I2, role: invalidation, dimension: sector_market, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.market_regime == 'downtrend'", required_features: [f.market_regime]}
  - {id: X1, role: exit, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.close_qfq <= plan.entry_price_qfq * (1 - p.stop_pct)", required_features: [f.close_qfq]}
  - {id: X2, role: exit, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "f.close_qfq < ma(f.close_qfq, 10) for 2 days", required_features: [f.close_qfq]}
  - {id: X3, role: exit, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "ctx.holding_days >= p.max_hold", required_features: []}
  - {id: X4, role: exit, dimension: technical, eval_time: daily_close, weight: 0, status: quantified,
     expr: "ctx.holding_days >= 3 and ctx.max_r_reached < 0.5", required_features: []}
min_list_days: 120
screen: null
valid_until: {trading_days: 1}
applicability: {market_regime: [uptrend, range]}
action_map: {entry_all_core_pass: buy, exit: sell, held_hold: hold, else: wait}
stops: {stop_loss: "plan.entry_price_qfq * (1 - p.stop_pct)", take_profit: null, time_stop_days: 20}
```

T 日使用 qfq@T，同一窗口只取截至 T 已生效且可见的权息。停牌不计有效 K。日线 fetched_at ≥ 该交易日北京时间 15:00 且查询时可见，日快照还须达到 17:10 并已定稿。带宽为 20 根价格的 4 倍总体标准差除以均线，120 日分位至少 90 个有效值；均额依 F01 取 20 日窗口至少 15 个有效值。卡另要求 140 根有效 K。任何核心输入不足即 insufficient_data，本机 qfq、权息及指数日线为 0，无法计算完整候选信号。

仅在环境可判、G-01/N-01 允许且满足执行约束时考虑草案。日收盘不能作为当日成交价，模拟最早 T+1 开盘；停牌及一字板按方向记录原因，T+1 可卖限制照常。原稿 I1 的入场价观察与 X5 的原突破位分别记录；跨除权要用同一基准折算已冻结的原突破位，缺 QFQ-2 时留空，不能拿入场价或滚动新高替代。C1 是已登记的收盘涨停反证，板块近涨停另待 RUL-3。持有规模服从 RC2/RC3。隔日有效期、固定窗口、预热、阈值和费用模型的本卡适用性均未验证。

```yaml validation
methods: [fixture, trigger_stats]
feature_requests:
  - {name: plan.breakout_level_qfq, desc: QFQ-2 计划上下文派生待实现，只列需求, source_hint: 冻结突破位及点时权息, frequency: daily}
  - {name: 分板块近涨停标记, desc: RUL-3 换算待定，未作为规则键, source_hint: 当日有效交易规则与不复权限价, frequency: daily}
horizon_days: [3, 10]
min_n: 30
fixtures:
  - id: W02-1
    desc: 【虚构】恰满预热且突破，分位放量均取等号
    security: {code: SYNTH-A, board: main, list_date: "2026-01-05"}
    as_of: "2026-11-26"
    series: {f.close_qfq: [9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10.01]}
    features: {f.boll_bw20_pct120: 0.2, f.amount: 90000000, f.amount_20d_avg: 60000000, f.list_days: 217, f.market_regime: range}
    expect: {state: entry_ok, action: buy, rule_ids_passed: [E1, E2, E3, F1, F2]}
  - id: W02-2
    desc: 【虚构】恰等前高，仅一项未达
    security: {code: SYNTH-A, board: main, list_date: "2026-01-05"}
    as_of: "2026-11-26"
    series: {f.close_qfq: [9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10]}
    features: {f.boll_bw20_pct120: 0.1042, f.amount: 90000000, f.amount_20d_avg: 60000000, f.list_days: 217, f.market_regime: range}
    expect: {state: not_triggered, action: wait, rule_ids_passed: [E1, E3, F1, F2]}
  - id: W02-3
    desc: 【虚构】窗口跨停牌，剔除占位行后少一根有效 K
    security: {code: SYNTH-A, board: main, list_date: "2026-01-05"}
    as_of: "2026-11-26"
    series: {f.close_qfq: [9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 9.9, 10.1, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10, 10.01]}
    features: {f.boll_bw20_pct120: 0.2, f.amount: 90000000, f.amount_20d_avg: 60000000, f.list_days: 217, f.market_regime: range}
    expect: {state: insufficient_data, action: wait, rule_ids_passed: [E1, E2, E3, F1]}
  - id: W02-4
    desc: 【虚构】下行且收于涨停，反证并列
    security: {code: SYNTH-A, board: main, list_date: "2026-01-05"}
    as_of: "2026-11-26"
    features: {f.market_regime: downtrend, f.is_limit_up_close: true}
    expect: {state: vetoed, action: wait, rule_ids_passed: [V1, C1, I2]}
  - id: W02-5
    desc: 【虚构】比例止损取等号，当日新买部分尚不可卖
    security: {code: SYNTH-A, board: main, list_date: "2026-01-05"}
    as_of: "2026-11-26"
    holding: {qty: 100, sellable: 0}
    plan: {plan.entry_price_qfq: 10}
    features: {f.close_qfq: 9.5, f.is_suspended: false}
    expect: {state: exit_signal, action: sell, rule_ids_passed: [X1], reason_codes: [T1_NOT_SELLABLE]}
  - id: W02-6
    desc: 【虚构】满三日仍未达半 R
    security: {code: SYNTH-A, board: main, list_date: "2026-01-05"}
    as_of: "2026-11-26"
    holding: {qty: 2, sellable: 2}
    ctx: {ctx.holding_days: 3, ctx.max_r_reached: 0.49}
    expect: {state: exit_signal, action: sell, rule_ids_passed: [X4]}
```
