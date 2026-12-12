# 日报缺口输入口径契约

## 0. 范围与边界

G-DAILYREPORT-108 §D／§E，代码基线 `3a096821`。本文记录主线读写路径与后续验收断言。12-01 原日报留档，新日报用正常入口生成并独验真实页面，保持策略未启用。本文仅基于静态核对，未运行数据库、测试或采集。

日报读取按本人、获准来源和时点隔离。下文 D 为日报交易日，T 为 `min(生成时点, D 日末)`（北京时间），特征可见性另有更早门槛时两者均须满足。日线收盘输入须核行自身 `fetched_at` ≥ 该日 17:10（`app/marketdata/daily_finality.py` 的 `FINAL_AFTER`）且 ≤ 查询时点；`_fill_close()` 把通过的收盘归于该日 15:00 时点。私有数据和证书材料不进公开仓库。真实采集由 §E 运维在用户授权后执行。

## 1. 缺口统计与代码入口

任务单基线（总管理员口径，未独立复核）：5 只，页面 108 项；25 缺输入或预热、55 缺来源、20 来源或单位未核被读端排除、8 市场／盈亏／策略／建议。本人 `owned-daily-v1` 为 0；近 20 开市日 `market.fund_flow_versions`、`market.factor_value_versions`、`market.feature_bars_daily` 为 0；日报时点可见 `market.financial_report_versions` 为 0，本人 `app.horizon_input_versions` 为 0；11-30 日线 0/5。任务单称收盘、涨跌幅、成交额读端可读 5/5；`app/reports/service.py` 的 `_fill_close()` 单独接本人已绑定且终态的麦蕊收盘／前收，填收盘和涨跌幅，成交额仍按下述帧分支取值。原报告逐条及成交额展示入口未验证（U01）。

| 入口 | 推定条数 | 条件与缺口 |
| --- | ---: | --- |
| `app/reports/dimensions.py` 的 `collect()` | 5 × 5 = 25 | 末个可见交易日须为 D 且帧值非空，否则 `missing_input_or_warmup`。`technical` 四键为 `f.close_qfq`、`f.high_qfq`、`f.low_qfq`、`f.rsi14`，`capital` 另含 `f.amount`。 |
| 同文件 `scalar()` 的普通分支 | 11 × 5 = 55 | 无候选、目录无键或单位为 NULL、或通过前置校验后值仍为空，均可出 `source_unavailable`。`fundamental` 6 键 30 条，与任务单财报 30 条吻合；`sentiment` 3 键 15 条；`sector_market` 2 键 10 条。具体键见 §3。 |
| 同文件 `scalar()` 的硬排除 | 4 × 5 = 20 | 无条件返回空和 `unit_identity_or_frozen_producer_unverified`。四键见 §2，采集后仍需后端改读端。 |
| `app/reports/service.py` 的 `build()` 直接追加 | 1 + 1 + 5 + 1 = 8 | 推定 `market` 1、`pipeline.analysis` 1、`stocks.<code>` 5、`account.pnl_day` 1，条件见 §3。 |

`GROUPS` 每只 20 个键，五只在上述条件下合计 100 条维度缺口，加推定 8 条为 108。`f.amount` 算在 25 条，补数后四个非 RSI 帧键各留一条 `documented_unit_scope_pending_live_verification`（五只最多 20 条），所以补齐数值也不会把计数清零。

### 1.1 与总管理员 25／55／20／8 的差异（按代码复核）

- **25**：条数一致，构成不同。是帧分支 5 键（`technical` 四键 + `capital` 的 `f.amount`），不全是「预热」：基线无本人快照，`load_inputs()` 构造空帧，25 条都是「无输入」；仅在补齐日线与因子后，`f.rsi14` 的 5 条才可能变成真正的预热不足（§4）。
- **55**：条数一致。是 `scalar()` 普通分支 11 键（财报 30 + 涨跌停 15 + 市场环境 10）。不只是「缺来源」：`build_owned_snapshot()` 当前不往快照写 `scalars`，即使全局表补齐也仍为 55，须后端接线（§4）。
- **20**：条数一致，原因不同。不是读端按来源／单位核验后排除，而是 `scalar()` 对四键无条件返回空；补数据不会消失，须后端改读端（§2）。
- **8**：条数一致仅为推定。代码上 `account.pnl_day` 与 `account` 互斥且都计 1；`stocks.change_from_previous`、`cash`、`account.<code>.price` 若出现会使总数超过 108，故推定原日报未触发；`pipeline.<issue>` 可多于 1 条。未查库，逐条构成未验证（U01）。
- **新增发现**：补数后四个非 RSI 帧键每只仍各留 1 条「待实测单位」缺口（最多 20 条），所以「数据缺口」不会降到 0。

`dimensions.py` 的 `missing()` 对维度缺口使用消息「六维事实缺口：」加 issue，默认 reason 为 `no_source`。维度内 key 为特征键，`service.py` 的 `build()` 展平为 `stocks.<code>.<dimension>.<feature_key>`，逐条追加。维度异常由 `build_with_suspension()` 以每个失败维度一条 `stocks.<code>.<dimension>.<dimension>` 降级，reason 为 `upstream_error`，issue 为异常类名。帧准备失败会令 `collect()` 的技术、资金维抛出 `ValueError("daily_frame_invalid")`。读取快照抛错时，同样使帧不可用，并在每个维度另加 `stocks.<code>.<dimension>.source_snapshot`，reason 为 `upstream_error`，issue 为原加载异常类名。

`load_inputs()` 接受本人、用途为 report、已创建且哈希匹配的 `owned-daily-v1` 或回放 `VERSION` 快照，前者须同日。在两种快照都没有该证券时构造空 bars 和空帧。单有 `owned-daily-v1 = 0` 无法断定无回放输入。标量只从选中快照的 `scalars` 取，当前无全局表回退。静态对照见 `src/backend/selfchecks/test_p2n04_daily_dimensions.py` 的 `test_no_sources_unknown_not_neutral_and_flat_rsi`、`test_corrupt_owned_source_is_partial_not_global_fallback`、`test_foreign_and_unowned_global_caches_never_fill_dimensions`。

`scalar()` 取日期 ≤ D、`available_at <= T` 的最新候选，要求目录单位匹配。财务凭证不合格出 `financial_pit_receipt_unavailable`，非财务候选非 D 出 `no_current_session_value`，有空值原因出 `upstream_null_reason`。有值也可能各添 `source_verification_pending`、`upstream_marked_stale`。单位、枚举、布尔、有限数值及计数域错误走维度异常。页面 `src/frontend/src/pages/DailyReportPage.tsx` 的 `DailyReportBody()` 标题计数排除 reason 为 `suspended` 的条目，展开明细仍列出。展示分组见 §8。

## 2. 四个无条件返回空的指标

四键当前共同入口为 `app/reports/dimensions.py` 的 `scalar()`。目录来源以 `docs/strategies/feature_spec.md` 的版本化 YAML 为准，由 `app/strategy/cards/preflight.py` 的 `feature_registry()` 解析；迁移 `0022_t_a13_feature_metadata.py` 加展示元数据，`app/strategy/cards/feature_meta.py` 的 `import_metadata()` 初写 `declared` 并保留既有状态，正式卡持久化也以 `declared` 初写；来源复核另见 `app/strategy/cards/source_reviews.py`。以下为登记口径，线上目录实值未验证（U01）。

逐键共同验收：有合法生产者与回执，读端以逐键校验替换硬排除，校验证券／日／版本／单位与归属。五只各产生一条 D 日可见标量（或等价的本人不可变输入），新日报值与证据一致且对应 gap key 消失；缺源、迟到、错单位或跨用户输入仍为空并留原因。仅向全局表补行不满足该断言。`market.feature_bars_daily` 可作为建议派生缓存，现有 `computed_at` 和 JSON 值不足以单独证明 PIT 和归属。

### 2.1 `f.main_net_20d`（capital，5 条）

- F21，目录 `declared`，`unit: pending`，来源为麦蕊个股资金流。最近 20 个开市日对有效成交日累加 `zmbtdcje + zmbddcje − zmstdcje − zmsddcje`（主买特大／大单减主卖特大／大单）。有效 K 少于 15，或任一成交日缺资金流或分量，结果为空。15:40 后才有候选，逐日定稿、单位／大单阈值未验证（U06），实测前不取整、不换算。输出 `available_at` 不早于各合格回执可见时间及实际计算时间。
- §E③，`/hsstock/history/transaction/{code}` → `market.fund_flow_versions`。端点、四字段有仓库实测出处，许可未验证（U02）。现有路由为读取入口，采集待建，归后端 `app/ingest/fund_flows.py`（建议位置），运维运行；计算待建，归后端 `app/features/fund_flows.py`。[`docs/mairui-fit-matrix.md`](../mairui-fit-matrix.md)、[`T003-mairui-capability.md`](../handover/team/reports/T003-mairui-capability.md)、[`feature_spec.md`](../strategies/feature_spec.md)
- 验收样本若五只均满 20 个有效日，则 100 条按代码／日唯一的合格行，每只 20 条。停牌组按可信日线剔除明确停牌日，逐只有效日不少于 15 且合格流量行数等于成交日数。定稿以行内 `is_final` 及同证书回执为准。重算四字段精确对照，`stocks.<code>.capital.f.main_net_20d` 消失。`market.factor_value_versions` 的麦蕊 `main_20d_net` 仅作对照，不能代入；`docs/strategies/T-R28/f21_ready_thresholds.json` 锁定对照就绪 5 只、窗 20 日、每只至少 15 日，不等于 F21 上线验收。

### 2.2 `f.ind_rs20`（sector_market，5 条）

- F27，目录 `declared`、`pct`（百分点，2 位），源为 `pending`。用 D 日有效申万一级行业，计算 `(R20(行业指数) − R20(中证全指)) × 100`，各 `R20 = close(D) / close(D−20 开市日) − 1`。任一指数端点缺失、基期无有效正价或行业未知则空。盘后取两指数和当日行业回执，仅当其最大可见时点与计算时点均 ≤ T。
- §E①指数、③行业。基准代码／近况、行业指数来源及许可未验证（U04、U02）；行业指数写入 `market.industry_index_bars`。`docs/mairui-fit-matrix.md` 记载通达信中证全指离线文件仅覆盖旧区间，行业指数源缺失。指数采集和计算待建，归后端（建议 `app/ingest/index_bars.py`、`app/features/sector_strength.py`）。基准指数（中证全指或任何过渡基准）的选定归策略研究员（§5），本文不定；交付前该键保持空。
- 验收：每个涉及的独立行业指数及共享基准均有截止 D 的 21 个开市日收盘证据覆盖（至少 D 与 D−20 两端各有唯一合格收盘），五只各有一条当日可见行业版本；跨日错位或缺端点为空，合格时 `stocks.<code>.sector_market.f.ind_rs20` 消失。[`feature_spec.md` F27](../strategies/feature_spec.md)

### 2.3 `f.sw_l1`（sector_market，5 条）

- F26，目录初写 `declared`、`code`，值为申万一级代码字符串。用归属端点与板块树向上找一级父节点；每周存快照，版本自真正可见且生效时采用，`available_from <= T` 且覆盖 D。旧日无历史快照、身份不唯一、未分类或新股缺归属时为空。
- §E③，麦蕊 `/hszg/zg/{code}` 与 `/hszg/list` 有文档出处；一级编码、父链与实际覆盖未验证（U07），许可未验证（U02）。归属生产者待建，归后端（建议 `app/ingest/industry_memberships.py` 和 `app/features/industry_memberships.py`），写入 `market.industry_memberships`。当前证券主数据不能补造历史行业。
- 验收：五只各有一条 D 时点可用的唯一匹配归属和可重放的板块树版本；调整前后分别命中对应版本，晚到快照不会回填旧日。`scalar()` 须新增行业代码字符串分支并校验代码格式；不得走现有通用 `Decimal` 数值分支（纯数字代码会被误当数值，带前缀代码会抛错）。输出字符串且 `stocks.<code>.sector_market.f.sw_l1` 消失。[`feature_spec.md` F26](../strategies/feature_spec.md)、[`docs/mairui-verified.md` §⑤](../mairui-verified.md)

### 2.4 `f.ann_risk_count_10d`（news，5 条）

- F23，目录 `declared`、`count`，按 D 及此前共 10 个开市日的可交易日计数，冻结于 D 09:30。通用 F23 规格写盘中下一分钟，日报拟验收采用较新的 T-R23 v2.1 冻结 matcher：披露或首次观测的带时区时刻若在开市日 09:30 前，归为当日开盘；其余归次一开市日开盘；纯日期也归次一开市日。取两者规整后较晚者作为 `available_from`，仅计窗内且不晚于 D 09:30 的公告。仅披露时间的记录不能充当完整首次观测证据。按链接或「证券＋去版本后缀标题＋可交易日」归并，实体任一标题命中只计一次。
- §E③，`/hsstock/announcement/{code}`（`t/zt/nr`，日精度、盘后更新有据）→ `market.announcement_versions`（保留原始日期精度和来源回执）。采集及分类待建，归后端（建议 `app/ingest/announcements.py`、`app/features/announcement_risk.py`），以冻结词表和参考 matcher 为对照。许可未验证（U02），窗口覆盖／新鲜度与冻结规则正式验收未验证（U08）。[`feature_spec.md` F23、V7](../strategies/feature_spec.md)、[`T-R23/rules_freeze_v2_1.yaml`](../strategies/T-R23/rules_freeze_v2_1.yaml)、[`T-R23/match_f23_v2_1.py`](../strategies/T-R23/match_f23_v2_1.py)
- 验收：5 只各有覆盖完整 10 开市日可交易窗的合格采集回执（50 个证券日覆盖断言，公告行按实际发生数，允许 0 条）；冻结版本与哈希、截止时间和去重均可重放，正式留出验收通过后接线。缺覆盖、时点不明或过期为空；完整且无命中为 0；重复公告和 D 开盘后刚可见公告不抬高当日值。合格时 `stocks.<code>.news.f.ann_risk_count_10d` 消失。

## 3. 其余缺口

表中每个特征键均对应五只、每只一条基线缺口。帧以本人快照供数；其余标量由后端新增生产或接线后给本人快照提供版本化回执。以下为验收要求，详见 `docs/strategies/feature_spec.md`。

| 维度 | 键 | 口径、来源／生产者、逐只验收 |
| --- | --- | --- |
| technical | `f.close_qfq` | D 日前复权收盘，元／股。日线与权息经 `build_owned_snapshot()`、`prepare()`，因子供给见 §4。D 有终态收盘和可见因子，依公式出值。 |
| technical | `f.high_qfq` | 同输入，D 日最高价依法前复权，元／股；核 D 最高与因子回执、出值。 |
| technical | `f.low_qfq` | 同输入，D 日最低价依法前复权，元／股；核 D 最低与因子回执、出值。 |
| technical | `f.rsi14` | `prepare()` 按 Wilder(14)，0–100；满足 §4 窗口，日报值非空且该键缺口消失。 |
| capital | `f.amount` | D 日不复权成交额，契约 CNY；麦蕊日线 `a` 经本人快照和 `prepare()`；逐只核 D 日终态非停牌行有额且归属正确，无复权因子依赖。源单位实测未验证（U09）。 |
| fundamental | `f.np_yoy_latest` | F22，最新可见同口径归母累计利润同比，百分数；`market.financial_report_versions` income。核本期、上年同期两份可见报告，有效正基期。 |
| fundamental | `f.pe_ttm_pit` | F42，D 不复权收盘 × 可见总股本 ÷ 归母利润 TTM，倍；日线、capital 回执、income；核股本和正 TTM，版本满足 PIT。 |
| fundamental | `f.roe_ttm_pit` | F44，归母利润 TTM ÷ 期末与上年同期归母权益均值 × 100，百分数；income＋balance；核同一 P 的 TTM 分量及两期合格权益。 |
| fundamental | `f.ocf_to_np_ttm_pit` | F45，经营现金流 TTM ÷ 归母利润 TTM，ratio；cashflow＋income；核同一 P 的两套分量及正归母利润。 |
| fundamental | `f.debt_ratio_pit` | F46，最新合格 balance 负债／资产，ratio；核一份有效报告、正资产，银行／保险留空。 |
| fundamental | `f.pb_pit` | F47，D 不复权收盘 × 可见总股本 ÷ 当期归母权益，倍；日线、capital 回执、balance；核股本和可见正权益。 |
| sentiment | `f.limit_up_count_20d` | F11，最近 20 开市日有效且有限价的 K 线上收盘封涨停次数，count；后端待建收盘规则派生（建议 `app/features/close_limits.py`）；逐日核覆盖，有效 K 至少 15 根、参与计算日均有合格涨停价，真实零次才给 0。 |
| sentiment | `f.is_limit_up_close` | F37，D 日不复权收盘等于涨停价，bool；同生产者，核 D 日终态收盘与有效规则／涨停价逐分精确比较；停牌、无限价或缺证为空。 |
| sentiment | `f.is_limit_down_close` | F38，D 日不复权收盘等于跌停价，bool；同生产者，同样核 D 日终态收盘与有效规则／跌停价。 |
| sector_market | `f.market_regime_idx` | F50，沪深 300 的收盘、MA20／MA60、连续两日防抖，输出枚举。待建后端指数派生（建议 `app/features/report_market.py`）；完整预热 61 根、最低 45＋1，核 D 有线及已确认状态，五卡可复用同一授权证据。 |
| sector_market | `f.market_regime` | F25，指数条件加 F24 授权全市场宽度 20 日均值及两日防抖，输出同枚举；同后端生产者，核 D 指数及历史宽度，每个使用窗口至少 15 日有效宽度、指数 MA60 至少 45 根；缺一为空，正式阈值未验证（U10）。 |

帧的三个前复权价格与成交额先验收值和回执，四个待实测消息的清除须后端接入实际单位／适用范围核证。限价源文档见 `docs/mairui-fit-matrix.md`，历史涨跌停接口实测及历史 ST 规则覆盖未验证（U11）；候选用同日官方前收、板别及生效规则，有停牌／无限价证据的日子不假作封板。

财务六键统一 §E③，采集与 PIT 派生待建，归后端（建议 `app/ingest/financial_reports.py`、`app/features/report_financials.py`）。原始财报用 `market.financial_report_versions` 追加保留版本；股本回执用本人 `app.data_snapshots`（财务版本表的 `report_type` 不含 capital）。`feature_spec.md` §7A–B 记载的 `market.financial_derived` 未见主线表定义，日报验收落点为本人快照标量，不能把规划表当现表。Q1–Q3 的 TTM 用本年累计、上年全年及上年同期三项，年报直接用全年。逐键复核报告期、披露日、版本、计算版本、单位、首见与可见时点。依据 `financial_pit()`，`plrq > period`，日历连续且 `available_from` 不早于披露日次一开市日 09:30，`available_from`、`first_seen_at` 和标量 `available_at` 均 ≤ T。归属、重述、币种单位与回退边界参照 `docs/plan-finance-inputs.md`、`docs/contracts/finance-inputs.md` 和 F22／§7A–B；该财务契约 B9–B12 不是这六键的生产实现。财务源适配与币种单位／覆盖未验证（U12）。

### 顶层直接追加项

入口 `app/reports/service.py` 的 `build()`，除另注外 reason 均为 `no_source`。

| 键，推定条数 | 当前触发与原消息 | 来源、生产者及新日报验收 |
| --- | --- | --- |
| `market`，1 | 固定追加「市场环境、宽度与现金估值基准尚未接线，不作默认推断。」 | §E①授权同日全市场汇总、指数与账户估值证据；G-DAILYREPORT-108 §A 后端接线。核有效范围及数据时点，能读即显示，否则逐项列实际缺什么；5 只不能推宽度。 |
| `pipeline.analysis`／`pipeline.<issue>`，共推定 1 | 当日无本人 `tb76.daily_analysis` 的 ok／partial 结果「盘后策略装配尚无本人完成记录。」；有结果时按 issues 每项追加「策略装配缺口；未填造置信度、止损或正式卡批准。」 | `app.pipeline_runs`，`app/workers/daily.py` 的 `phase()`／`analyze()`；核本人结果与 issue 一一对应。无 active 实例的分析若已产生结果，可是 `pipeline.active_instances_missing`，因此仅凭总数无法区分。 |
| `stocks.<code>`，5 | 无本人可用建议「没有可用的本人建议；正式卡运行门禁或结论装配尚待完成。」 | `app.suggestions` 与本人账户策略实例，后端建议链；核 5 张事实卡可读，未启策略无建议；有建议场景另验本人归属、有效期与门禁。 |
| `account.pnl_day`，推定 1 | 估值可计算则固定追加「缺上日持仓/前收净值；日盈亏保持null。」 | 账户账本、前开市日仓位／收盘及净现金流；§C 负责日报接线，已有聚合入口 `app/aggregates/pnl_day.py` 的 `account_pnl_day()`。核当日净值减上日净值再减净流入，缺基准则明确提示。 |
| `account.<code>.price`，未计入 | 个股无可用价格且已知成本「缺现价，按已知成本估值（非实时市值）。」 | 后端估值接合格收盘或合法时点报价；成本只可标估算。主线账户分支用当前时钟比收盘，未按行检查最早收盘采集时间，验收须拒旧盘中行。 |
| `cash`，未计入 | 估值可计算但未录现金，`user_input_missing`，「未录入现金，按portfolio约定展示0.00，不代表已核实资金。」 | 账户现金与用户录入；核确知零现金可与未录分辨。 |
| `account`，未计入 | 没有可用账户估值「无账户/持仓现金数据，或估值整体不可计算。」 | 本人账户／持仓／现金投影；核时点正确且整体可算才消除此条。 |
| `stocks.change_from_previous`，未计入 | `app/reports/comparison.py` 的 `apply()` 返回 false，「最近开市日没有完成版日报，不推断全部为新增。」 | `market.trading_calendar`、本人 `app.daily_reports`；最近开市日须有 ready／partial 报告，取最高修订。无此前日报时变更字段为空，无从证实原日报是否触发。 |
| `stocks.<code>.bars`，不进标题计数 | `build_with_suspension()` 证实同日 owned 快照停牌，`suspended`，「当日停牌」。 | 本人日线停牌证据经快照生产；核详情保留停牌且不计标题，不用零量占位作有效 K。 |

## 4. 快照生产与 RSI14 窗口

- `app/marketdata/daily_snapshot.py` 的 `build_owned_snapshot()` 产出 `OWNED_VERSION = "owned-daily-v1"`，用途 report，写 `app.data_snapshots`。现有调用方 `app/workers/daily.py` 的 `analyze()`，在可运行的 active 实例分支、行情源开启并经 `daily_bars_ready()` 后构建；`report_task()` 自身不建该输入快照。无策略也产本人行情快照是任务单 §A 的接线要求。
- 生成器取开市日持仓／自选范围，检查板别、日历及本人有效证书绑定；`_load_bars()` 排除 `tdx_local`。同日日线采集时间须落在 17:10 至 17:30；`FINAL_AFTER` 来自 `app/marketdata/daily_finality.py`，`ANALYZE_AS_OF` 为 17:30。读端 `load_inputs()` 再要求各 bar 的 `is_final` 为真、该日实际首见不早于 17:10 且 ≤ T。
- `daily_snapshot.py` 的 `_instrument()` 由 `build_owned_snapshot()` 调用，只携带 bars 与 gaps 等行情元数据，当前不携带 factors、scalars 或公告。§E①可用现有 `app/features/horizon_adjust_factors.py` 的 `produce_adjust_factors()`、`read_adjustment_factors()` 与 `to_prepare_factors()` 生产／读取已登记的 `app.horizon_input_versions` 证据。日报接线待建。派生可见时点取必要依赖与计算时点的最大值。依据 `docs/contracts/horizon-inputs-base.md`、`docs/contracts/trading-calendar-exrights.md` 及 `docs/contracts/daily-snapshot-from-bars.md`。
- `app/features/pipeline.py` 的 `prepare()` 核原始 none／CNY／CNY/share／share 单位。对当日及历史输入按可见版本取累计因子 A，前复权价为 `raw(d) × A(d) / A(D)`。因子须正且有限，并且 `available_at <= T`；取截至对应日期最新已知观测，缺因子不补 1。成交额直接来自日线。
- RSI14 的实际最小窗口为 **28 根有效前复权收盘**（27 个相邻变化），显式停牌日跳过。完整选中序列都须非空，缺口即使在最新 28 根以前也会阻断；从固定可得起点重算，末日须为 D。先以 14 个变化初始化，再 Wilder 递推，保留两位。全平盘在 `prepare()` 可得 100，日报 `load_inputs()` 显式清空；非平盘且无下跌可为 100。仅采近 20 开市日不够，五只最低 140 根有效收盘及对应因子覆盖，停牌时需回溯更远。因子按「取日期 ≤ 该日的最新可见观测」生效，所以每只须有一条日期不晚于序列首日的可见因子观测，且 `A(D)` 可见，否则全序列前复权价为空、RSI 随之为空。

## 5. 策略侧输入与裁定

本节合并策略研究员于 2026-12-01 21:45（北京）交付的 R1.3 输入总表、R2 第一轮最小补采集、R3 四指标策略侧输入和 R4 Q-S1..S8，并写入架构师裁定。代码基线为 `3a096821`，未连库、未外呼、未调麦蕊。未与 `trading_calendar` 核对的日期窗口标为「未验证」。

**总则**：补采只服务 T≥2026-12-02 的新日报；已冻结的历史日报不回写、不重算。

### 5.1 输入总表（R1.3）

| 输入 | 口径（公式·对齐·时点·禁未来） | 数据源（仅引用已有记载，未实测） | 写入表 | 验收依赖 |
|---|---|---|---|---|
| I1 个股不复权日线 | adj=none；按 `trading_calendar` 开市日对齐；行可见 = `fetched_at`；历史行 ≤T 17:30、T 日行 17:10–17:30；不得用 tdx_local 行、不得用他人证书行 | 麦蕊 `/hsstock/history/{<6d>.SH\|SZ}/d/n/`，`st/et` 区间（`ingest/daily_bars.py:91-98`；`reports/T003-mairui-capability.md:46-50`） | `market.daily_bars`（经 `upsert_daily_bars`，source=mairui，`source_licence_id`=当前 active 证书） | §5.2 窗口内逐日有行、无洞；证书绑定；后端 A 建出 owned 快照 |
| I2 权息事件 | 除权除息日 `ex_date`；送/转/配/派按 gbbq；表内无 `available_at` 时，可见时点取该行入库时点（§5.4 Q-S3，实际列**未验证**，`docs/contracts/trading-calendar-exrights.md:39`） | 通达信本地 gbbq（`ingest/gbbq.py:21-35`）；本地文件，不外呼 | `market.ex_rights_events`（`cli/tb143_export.py gbbq` + `probes/tb143_load_meta.sql`） | 覆盖 5 只在窗口内的全部 ex_date；snapshot_sha256 一致 |
| I3 累计复权因子 A(d) | 由 I2 + I1 参考收盘（除权前一交易日）派生；available_at ≥ 依赖与落库时点；A(T) 只用 T 已可得事件；无事件时也须有**显式** A 观测（不得默认 1） | 本地派生（`horizon_adjust_factors.py:210-230`） | `app.horizon_input_versions` kind=adjust_factor（依赖 kind=daily_bar/ex_rights 版本也在此表） | **接线**：后端须调用生产函数并把 factors 挂进快照（`daily_snapshot.py:167-183` 缺）；否则 qfq/RSI 恒空 |
| I4 沪深 300（`<6d>`）指数日线（F50／regime 原料） | adj=none（指数不复权，F50 裁定③）；单位 `index_points`；按开市日对齐；可见时点 = 落库后，具体时刻**待核**（`feature_spec.md:333`）；F50：收盘 vs MA20/MA60 三态、连续 2 日确认；MA60 有效 K<45 或当日缺 → null | 麦蕊 `/hsindex/history/<6d>.SH/d`（`feature_spec.md:332`；`docs/mairui-fit-matrix.md:43` T-B81 实测 64 根，未落库）；备选 tdx `sh<6d>.day`（同行，2005 起） | 主数据 `market.securities` type=index（基线 0）；日线 `market.daily_bars` adj=none（tracking 读法 `tracking/service.py:58-99`，单位 :96-98） | 指数主数据行先建；例行池只取 `type='stock'`（`marketdata/daily_bars.py:581-586`），须另接指数写入；F50 生产者与 F25/G-02 参数未批（见上一单 S3）⇒ **入库后日报 regime 仍为空，第一轮只验原料入库**（§5.4 Q-S4） |
| I5 交易日历 | 开市日序列，快照必须连续覆盖首槽到 T，否则 `calendar_not_covered` | 既有 | `market.trading_calendar` | 覆盖 §5.2 最早日到 T |
| I6 标量（基本面/情绪/regime） | 经快照 `scalars` 传入，须 unit 与目录一致、available_at ≤ cutoff、非基本面须 date=T、基本面须 PIT 凭据 | 生产者未接 | 快照 `scalars`（现缺） | 接线（后端/架构），不在第一轮采集 |

目录状态（运维 §补查 Q2）：`f.close_qfq/high/low/market_regime_idx/rsi14/np_yoy_latest` = verified_doc，`f.main_net_20d` = declared；verified_doc 只许 simulating（`strategy/cards/source_reviews.py:194-221`，上一单引）。这影响策略运行，不影响日报六维取值。

### 5.2 第一轮最小补采集（R2）

本小节以 **T 表示新日报交易日**，窗口按开市日倒数；示例 T=2026-12-02（周三）。日期按周一至周五推算，仅 11-28/29 休市已有库证（运维节交易日历），其余**未与 `trading_calendar` 核对，未验证**，运维以日历表为准。

| 优先 | 输入 | 标的 | 日期范围（T=12-02 示例） | 根数 | 为什么 | 必须/可缓 |
|---|---|---|---|---|---|---|
| P1 | I1 个股不复权日线（mairui，绑定当前证书） | 5 只（按本机获准范围） | **10-26 ～ 12-01**（T−27…T−1）；T 日 12-02 由例行 17:10–17:30 采 | 28 槽（含 T） | RSI14 代码门槛 28；同时覆盖「近 20 开市日」（11-05～12-02）与 MA20/20 日涨幅（21） | **必须** |
| P1a | 同上，补洞规则 | 5 只 | 首轮补采窗口首日至 T−1 的每个开市日；计算起点固定为首轮窗口首日（§5.4 Q-S2） | 视库存 | 运维先只读查每只 `min(trade_date)` 与窗口内缺日；起点前零散行不进快照序列。起点后任一开市日缺行则 RSI／ATR 整体 null，不得插补（`pipeline.py:248`、`pipeline.py:58-60`） | **必须** |
| P1b | 同上，参考收盘缓冲 | 5 只 | 10-23（T−28） | +1 | 若某只 ex_date 恰为 10-26，因子需前一交易日收盘 | 可缓（有该情形才必须） |
| P2 | I2 权息 gbbq | 5 只（gbbq 为全市场整包，按代码过滤入库即可） | ex_date ∈ (窗口首日, T]，另录窗口首日前最近一次事件以便给出显式 A 观测 | — | qfq 跨除权日不失真；无事件也要能产出显式因子 | **必须**（本地文件，非外呼） |
| P2a | I3 因子派生 | 5 只 | 同 P1 窗口逐日 | — | 第一轮只能**备料**；派生与挂快照属后端接线，未接前日报 qfq/RSI 仍空 | 必须（备料）/接线归后端 |
| P3 | I4 指数主数据 + 日线（`<6d>.SH`） | 1 只指数 | T−60…T（61 根；最低 46 根 = 45+1） | 61 | F50 MA60+2 日确认；tracking 基准 | 原料**必须**入第一轮（E 单①）；但对本次日报验收**无可见效果**（当前无 F50 生产者，regime 为空；见 §5.4 Q-S4） |
| P4 | I1 扩到策略卡预热 | 5 只 | T−64…T（W-01 65 / H-01 62） | 65 | 只在将来用户决定启用策略时才需要 | **可缓**（不为过验收启用策略） |
| — | 1 分钟、资金流、行业、公告、财报 | — | — | — | E 单②③另轮；四个硬缺口见 §5.3 | 可缓 |

运维每批回执建议附：每只 `count(*)`、`min/max(trade_date)`、窗口内缺日列表、`source/source_licence_id` 是否全绑定当前证书、`max(fetched_at)`；权息附 snapshot_sha256 与 5 只命中事件数。验收顺序：原料入库 → 后端 A 建出 owned 快照 → 后端挂 factors → 新日报 T 日六维 technical 非空；任一步未到，页面应写「研究数据不足：<具体缺项>」而不是「策略未启用」。

### 5.3 四个硬缺口指标的策略侧输入（R3）

| 指标 | 与现行策略卡关系 | 策略侧需要的输入（口径） | 原料与端点（已有记载） | 生产者建议（架构师指定） |
|---|---|---|---|---|
| F21 `f.main_net_20d` 20 日主力净流入 | **相关**：W-01 data_needs（`sw_ma_trend_pullback.md:99`，「待T003验证」）、A1 入场加分 `>0`（`sw_ma_trend_pullback.md:179`，缺失=dimension_unknown）、C2 反证 `<0`（`sw_ma_trend_pullback.md:186`） | `Σ最近20交易日(zmbtdcje+zmbddcje−zmstdcje−zmsddcje)`；有效 K<15 → null；某日有成交缺资金流 → 整体 null（不得当 0）；可得 T 日 15:40 后；单位与盘后定稿时刻**未验证**，实测前不换算；不得用内置 `main_20d_net` 替代（`feature_spec.md:291-296`） | 麦蕊 `/hsstock/history/transaction/{code}?st&et`、按日 `/hsstock/history/transaction/{yyyyMMdd}/{code}`（`reports/T003-mairui-capability.md:59-62`）；原料表 `market.fund_flow_versions`（基线 0） | 建议：运维采原料（5 只 × 与 §5.2 相同的 20 开市日，示例 11-05～12-02，未验证，E 单③核单位后）；后端写派生任务产标量并挂快照 scalars；`dimensions.py:219-222` 对该键的硬缺口须经架构师先批单位／身份方可放开（§5.4 Q-S6）。W-01 未启用前此项只影响六维 capital 一格 |
| F27 `f.ind_rs20` 行业相对强弱 | **现行卡不用**：W-01 v2 起删除 C1 与该 data_need（`sw_ma_trend_pullback.md:48`） | 六维用申万一级行业指数 20 日收益 − 中证全指 20 日收益，pct（`feature_spec.md:346-351`）；需 F26 归属及两条指数各 21 根；基准按 §5.4 Q-S7 裁定为中证全指 `<6d>` | 申万行业指数行情无接口；tdx 中证全指只到 2016-06-13（`docs/mairui-fit-matrix.md:55`）；当前无可用历史源，历史覆盖未验证 | 留架构师；策略侧无需求，可缓；无可用历史源前 `f.ind_rs20` 保持 null |
| F26 `f.sw_l1` 行业分类 | 现行卡不作规则输入；H-01 G3 只说明「来源仍 declared、无历史成分」（`hold_risk_monitor.md:185`） | 交易日有效的申万一级代码，有效期快照，未落库前 null（`feature_spec.md:339-344`） | 麦蕊 `/hszg/list`、`/hszg/gg/{板块}`（`T003-mairui-capability.md:100-103`），周更 | 留架构师；策略侧无需求 |
| F23 `f.ann_risk_count_10d` 10 日公告风险次数 | 现行三卡规则无该键（rg cards 无命中） | 近 10 交易日风险标题命中数，`max(t, first_seen_at)` 定可见、盘后按次一交易日开盘；源缺失 null，齐备无命中 0（`feature_spec.md:305-310`） | 麦蕊 `/hsstock/announcement/{code}`（`T003-mairui-capability.md:107`）；原料 `market.announcement_versions` | 留架构师；策略侧无需求 |

### 5.4 架构师裁定 Q-S1..S8

#### Q-S1 采纳

- **原文要点**　owned 快照当前只在实例循环内生成（`workers/daily.py:125-134`）。建议无策略也建本人快照，禁止以建实例或启用策略绕过。
- **裁定**　owned 快照须移出实例／lifecycle 判断，无策略用户也建本人快照（`workers/daily.py:125-134`）；禁止以建实例或启用策略过验收。
- **归属**　后端 A。

#### Q-S2 裁定

- **原文要点**　代码从快照首槽起算，RSI／ATR 要求整段无洞（`pipeline.py:248`、`pipeline.py:58-60`）；F20 要求固定起点并记录 PIT 元数据（`docs/strategies/feature_spec.md:280-285`）。建议取首轮补采窗口首日并写入元数据，或限定快照回看长度。
- **裁定**　RSI／ATR 计算起点固定为首轮补采窗口首日（示例 10-26，以运维回执的实际首日为准，未验证），写入快照元数据（字段名建议 `calc_start_date`，由后端定名并登契约）。起点前的零散早期行不进快照序列；起点后任一开市日缺行则该指标为 null，不得插补。
- **归属**　架构师裁定，后端改代码。

#### Q-S3 裁定

- **原文要点**　`ex_rights_events` 无 `available_at`，登记时点能否作为可得时点未验证（`docs/contracts/trading-calendar-exrights.md:39`），交架构师裁定。
- **裁定**　`ex_rights_events` 无 `available_at` 时，可见时点取该行入库时点（`fetched_at`／`created_at`，以表实际列为准，未验证）；不得以除权除息日或公告日当可得时点。快照只用入库时点 ≤ 快照截止的权息行。后端后续补 `available_at` 列须走契约变更。
- **归属**　架构师裁定，后端按契约接线。

#### Q-S4 采纳

- **原文要点**　F25／G-02 未批、F50 无生产者，`service.py` 将 regime 置空。建议第一轮只验指数原料，页面沿用现有提示。
- **裁定**　第一轮指数只验原料入库，不作日报 regime 验收项；页面沿用「F25/G-02 参数未批准」。
- **归属**　架构师／编排者。

#### Q-S5 采纳

- **原文要点**　owned 快照排除 `tdx_local`（`daily_snapshot.py:205-206`），因子依赖白名单也不收该来源（`features/horizon_adjust_factors.py:127-131,210-230`）。建议仅用已绑定证书的麦蕊行预热。
- **裁定**　`tdx_local` 日线不作 RSI／ATR 预热，也不作因子参考收盘；预热只用 `source=mairui` 且绑定当前 active 证书的行。本次不改契约放开 tdx。
- **归属**　架构师。

#### Q-S6 采纳

- **原文要点**　F21 的单位与盘后定稿时刻未验证（`feature_spec.md:291-296`）。建议 E 单③先核证，核前保留硬缺口。
- **裁定**　E 单③先核 F21 单位与盘后定稿时刻，核前不放开 `dimensions.py:219-222` 对 `f.main_net_20d` 的硬缺口；有成交但缺资金流时整体为 null，不当作 0。
- **归属**　架构师／运维。

#### Q-S7 裁定

- **原文要点**　建议沿用规格的中证全指（`feature_spec.md:346-351`），无源前保持 null；如变更基准，须由架构师裁定并改规格版本。
- **裁定**　F27 基准沿用规格的中证全指（`feature_spec.md:346-351`），无可用历史源前 `f.ind_rs20` 保持 null；不得以沪深 300 静默替代，改基准须架构师裁定并升规格版本。
- **归属**　架构师。

#### Q-S8 采纳

- **原文要点**　架构师简报第 22 行与策略节一致：RSI 28 根、整段无空、首日前须有因子观测（`pipeline.py:245-258`、`pipeline.py:137-139,153-169,201-219`）。建议纳入补采时点、预热来源与快照生成位置三点。
- **裁定**　① 验收 T 必须晚于补采行 `fetched_at`，补采行不进早于其 `fetched_at` 的快照（PIT，`daily_snapshot.py:124-128,156,310-322`）。② `tdx_local` 不可作预热。③ 快照当前只在实例循环内生成，须由 A 单改掉（见 Q-S1），改前不得以建实例绕过。
- **归属**　架构师，快照接线归后端 A。

## 6. §E 按数据源分轮

条数为该来源能支持的基线缺口键数，同一键跨来源只计一次；清除仍取决于生产、读端和核证。先完成 11-30 原单并防双发。各轮让路实时与例行，小批串行，限额不明零发，103／429 即停。每批回报请求、回执、合格入库和页面可读情况。已核财报／资金流／复权接线与采集准备可并行，分钟批量仅使用共享出口剩余容量。

| 轮 | 数据源 | 目标表／证据 | 能支持的缺口键 | 条数 | 前置核证 |
| --- | --- | --- | --- | ---: | --- |
| ① | 已有本人麦蕊不复权日线，`/hsstock/history/{code.mkt}/d/n` | `market.daily_bars` → `app.data_snapshots` | 五个帧键的共同日线（RSI 需每只 ≥ 28 个有效开市日，不是近 20 日）；账户基准及三项限价指标亦依赖 | 帧 25（与下一行重叠） | 路径和规范化量有依据；本人许可 U02、额和 qfq 适用范围 U09。出处 `docs/mairui-fit-matrix.md`。 |
| ① | 通达信 gbbq 权息与不复权参考价 | `market.ex_rights_events`、`app.horizon_input_versions` → 本人快照 | `f.close_qfq`、`f.high_qfq`、`f.low_qfq`、`f.rsi14` | 20 | 麦蕊无因子接口，`/hscp/jnfh` 不能证明权息完整；事件映射、可见性、逐事件对齐 U03；gbbq 无再分发许可。出处 `docs/mairui-fit-matrix.md`、`docs/plan-finance-inputs.md`。 |
| ① | 指数日线，沪深 300 候选通达信或麦蕊 `/hsindex/history/000300.SH/d` | 拟用 `app.data_snapshots` 存指数版本 | `f.market_regime_idx`、`f.market_regime`、`f.ind_rs20`，并支持顶层 `market` | 15＋1（后两特征有跨源依赖） | 沪深 300 麦蕊路径有实测；指数时效／语义、F27 两指数 U04，许可 U02。出处 `docs/mairui-fit-matrix.md`。 |
| ① | 授权同日全市场汇总，候选麦蕊 `/hsrl/ssjy/all` | 拟用 `app.data_snapshots` 存汇总和覆盖回执 | `f.market_regime`、`market` | 5＋1（与上一行重叠） | 端点、涨跌幅字段有文档；本次授权 U02、完整覆盖和同日口径 U10。出处 `T003-mairui-capability.md`、`feature_spec.md` F24。 |
| ② | 麦蕊 `/hsstock/pro/history/{code.市场}/1/n` | `market.minute_bars`（拟接线）；通达信本地 `.lc1` 已有 `app/cli/tdx_import.py` 的 `intraday_main()` | 先以五只短窗验交易时段、单位和重复请求幂等；当前日报六维无直接分钟依赖 | 0 | 文档有路径及不复权口径，实际覆盖、边界、单位和去重 U05，许可 U02。出处 `T003-mairui-capability.md` §2。 |
| ③ | 麦蕊财报／股本 `/hsstock/financial/` 下的 income、balance、cashflow、capital | `market.financial_report_versions`、本人 `app.data_snapshots` | §3 六个 fundamental 键 | 30 | 披露字段及路径有据；U12、U02。出处 `docs/plan-finance-inputs.md`。 |
| ③ | 麦蕊申万归属与板块树 | `market.industry_memberships`；行业指数 `market.industry_index_bars` | `f.sw_l1`、`f.ind_rs20` | 5＋5（F27 与①重叠） | 路径见 §2.3；身份及历史覆盖 U07，许可 U02。 |
| ③ | 麦蕊个股日资金流 | `market.fund_flow_versions` → 本人标量凭证 | `f.main_net_20d` | 5 | 路径和字段见 §2.1；单位、终态 U06，许可 U02。 |
| ③ | 止价／官方前收及生效规则，麦蕊候选 `/hsstock/stopprice/history` | `market.daily_bars` 提供收盘及官方前收；拟用 `app.data_snapshots` 保存规则／止价回执 | `f.limit_up_count_20d`、`f.is_limit_up_close`、`f.is_limit_down_close` | 15 | 路径文档有据，实际止价及规则覆盖 U11，许可 U02。出处 `docs/mairui-fit-matrix.md`。 |
| ③ | 麦蕊交易所公告 | `market.announcement_versions` → 本人分类凭证 | `f.ann_risk_count_10d` | 5 | 路径与日精度有实测出处；窗口和正式验收 U08，许可 U02。见 §2.4。 |

§E③ 表名以 #622 readers-4-write 为准（编排者 12-01 22:32 D1），实施不做映射。

其余推定顶层 7 条（策略装配 1、建议 5、盈亏 1）由 §A／§C 与既有策略、账户链路按真实状态验收。保持策略关闭时，装配／建议提示可以保留。

## 7. 未验证清单

1. **U01**　原日报逐条值与顶层 8 条实配、是否有前日报／停牌／回放输入、成交额展示来源、线上目录行和实际表基线。文中数字仅引任务单。
2. **U02**　①②③ 各候选麦蕊端点在本次本人范围内的许可、实际限额及调用批准。
3. **U03**　gbbq 权息历史完整性、复杂事件转换、逐事件参考价对齐及 PIT 回执到日报接线。
4. **U04**　指数落库时刻和供应商复权语义，F27 申万指数行情源／覆盖、中证全指供应商身份与近况。
5. **U05**　1 分钟历史实际深度、时段边界、价格／量额单位、重复与增量重叠验证。
6. **U06**　个股四字段资金流原始单位、大单阈值、逐日定稿回执和时间。
7. **U07**　申万一级代码格式、板块父链、每周来源快照覆盖与可见版本，历史不可由当前归属补齐。
8. **U08**　公告完整窗口／新鲜度、可交易时点端到端回执、F23 v2.1 正式留出验收。
9. **U09**　日报成交额上游单位及四个非 RSI 帧键在本人授权来源下的单位／适用范围实测。
10. **U10**　授权全市场汇总的同日完整范围、历史覆盖、除权日比较口径及 F25 正式规则阈值。
11. **U11**　历史涨跌停价路径实测、单位、官方前收和历史 ST／板别／限价规则的时点覆盖。
12. **U12**　财报币种单位、披露／首见及重述版本覆盖、股本版本和经营现金流累计口径的源适配。

## 8. 展示分组

本节规定日报页面对 `DailyReport.gaps[]` 的展示分组。组名不得写成数据源或供应商；不得把 `key` 第一个 `.` 之前的片段当作来源。#620 `@7b1c1185` 已按此表实现，专节与该头对齐。

`gaps[]` 沿用 `docs/api-contract.md` §1.1 的 `Gap`：`{key, reason, message}`（`docs/api-contract.md:369`），不增设 `dataset` / `provider` / `source`。不得用 `/today` 的 `TodayDataGap` 解释或改写这些条目。真实日报 key 形态见本文 §1（`:30`，`service.py` 的 `build()` 展平为 `stocks.<code>.<dimension>.<feature_key>`）与「顶层直接追加项」（`:93`）。前端算法见 `src/frontend/src/pages/DailyReportPage.tsx` 的 `reportGapGroup()`、`ReportGapDetails()`（#620 `@7b1c1185`，`:240-285`）。拟稿与 r2 跟改见团队报告 `reports/G-FE-REPORT-CARDS.md` 架构裁定第 2 条（`:128-141`）及 r2 节（`:190-202`）。

下文 `<code>` 均含交易所两位后缀（如 `.SH`／`.SZ`），与实现正则一致。

### 8.1 分组依据的字段

只根据 `gaps[].key` 分组，不看 `reason` 或 `message`（`DailyReportPage.tsx:240-252,256`）。

| key 形态 | 组名 | 出处 |
| --- | --- | --- |
| `stocks.<code>.<dimension>.*`，其中 `<dimension>` 为 `technical`／`capital`／`fundamental`／`sentiment`／`sector_market`／`news` | 该 `<dimension>` | `DailyReportPage.tsx:249-251`；维度名与本文 §1 `:30` 展平一致 |
| `stocks.<code>`、`stocks.<code>.bars`、`stocks.change_from_previous` | `stocks` | `:247-251`；停牌键见本文顶层项 `stocks.<code>.bars`（`:107`） |
| `market` 或 `market.*` | `market` | `:245` |
| `account`、`account.pnl_day`、`account.<code>.price`、`cash` | `account` | `:242-243` |
| `pipeline` 或 `pipeline.*` | `pipeline` | `:246` |
| 其余未列形态 | 单独一组，组名用该条 `key` 原文，并标「未验证」 | `:256-270`；例如裸 `news`、`stocks.<code>.other.*` |

`account.<code>.price` 与 `stocks.<code>`／`stocks.<code>.bars`／六维形态均要求代码后接两位交易所后缀，否则落入未列形态（`:242,249`）。组名保持上表用语，不得改写成资金流、财报、公告等数据源名称。

### 8.2 组的顺序

组的展示顺序为 `r.gaps[]` 中该组首条出现的先后；组内条目保持该组在数组中的相对顺序。实现以 `Map` 保插入序，代码未见按组名或固定枚举再排序（`DailyReportPage.tsx:255-267`）。本契约不另规定与数组无关的稳定组序；若需要固定组序，未验证，须另裁。

### 8.3 缺数与未知分组的显示

- `r.gaps.length === 0` 时不渲染缺口专节（`DailyReportPage.tsx:369`）。
- 标题计数 `gapCount` 排除 `reason === "suspended"` 的条目（`:336`；与本文 §1 `DailyReportBody()` 及顶层 `stocks.<code>.bars` 一致）。`gapCount > 0` 时标题为「数据缺口」，提示「数据缺口 N 项（缺失不臆测；相关维度标为“未知”）」；若数组非空但 `gapCount` 为 0，标题为「停牌说明」，提示「已确认停牌」（`:336-374`）。停牌条目仍出现在展开明细中，不从分组中删除。
- 未列入 §8.1 的 key：每条单独成组，组名用 key 原文，组标题旁及 `aria-label` 标「未验证」（`:256-270`）。不得把这些组名或夹具前缀写成已核维度或数据源。
- 组内逐条展示完整 `key`、`reason` 文案和 `message`，默认展开、可单独收起（`:272-280`）。`reason` 文案取 `GAP_REASON`（`src/frontend/src/i18n/labels.ts:89-91`）；枚举外的 `reason` 显示「未知」（`:276`，`labelOf(...) ?? '未知'`）。
- #623 的 `reports/G-BE-REPORT-WIRE.md` §10：`change_from_previous == "removed"` 的卡不回填 `close`／`amount`／`close_trade_date`。若此类证券仍出现缺口，按 §8.1 归组（通常为 `stocks` 或 `account`）；§10 本身不定义分组算法。
