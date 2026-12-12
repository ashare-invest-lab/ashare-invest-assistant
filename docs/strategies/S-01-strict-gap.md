# S-01 严格时点回放缺口

> 非正式研究文档，不含有效性结论。策略未启用（lifecycle `draft`）。不建议花钱。所列外呼均未执行。

代码基线为本地 `origin/main b34e0cfb`。历史盘点见 `reports/G-STRAT-REPLAY-scope.md:139–147`，摘要见 PR #627（草稿）。

## 1. 目的与「严格」定义

样本为（证券 × 信号日 T）。某层严格可验 ⇔ 该层使用的每个字段在 `as_of(T)`（T 日北京时间 18:30）截止时有当时可见的证据，且所用值与当时可见的版本一致。按层统计 M，每个合格样本在该层计一次。缺字段、缺版本或证据超时即不计。规则为真、为假都有可能通过证据验收。成交及费用用各自观察或决策截止，只能追加到对应层，不能回流到 T 日信号。

| 层 | 验证内容 |
| --- | --- |
| 行情 | 冻结不复权个股及指数日线、交易日历、停牌与状态证据。用当时可见的权息和参考收盘派生复权因子。 |
| 信号 | 未持有时的入场评估 E1–E4、F1/F2、V1、C1/C2、I1，含停牌、ST 与上市资格。留存各规则的输入与结果。 |
| 成交 | T+1（下一开市日）开盘、停牌、一字板、可卖量。X1–X3 退出仅在持有场景评估，X2/X3 另需计划与持仓上下文。 |
| 费用 | 按成交日有效规则及实际费率核算。缺值、估算另记。 |

分层依赖以规则实际输入为准。正式卡另列涨跌停价与封板字段，本试点在成交层核验，不据离线入场结果声称已覆盖正式卡全路径。依据 `docs/strategies/cards/st_pullback_ma.md:77–85`、`docs/strategies/cards/st_pullback_ma.md:131–161`、`reports/G-STRAT-REPLAY-scope.md:175–190`。

## 2. 最低证据口径

| 口径 | 推荐 | 待架构师裁定？ |
| --- | --- | --- |
| D1 可见时间上界 | 采纳首次入库时间（须绑定不可变行版本），或采用 `as_of` 前完成并留存 SHA-256 与带时区采集时刻的文件／行版本快照。只验快照启动日 D 起的 T（T≥D）。较早交易日的 K 若收录于截止前快照，可作 T 的可见历史输入。不得反填其原交易日的首见时点或补证历史窗口。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:9–11`、`reports/G-STRAT-REPLAY-scope.md:200` | 是，裁定前向离线研究准入。 |
| D2 停牌 | F49 现行规格只认 `sf`。麦蕊例行行保留 `sf` 原值。通达信可选「当日合格 K 各价为正且量为正 ⇒ 未停牌」，标「派生」。无 K 或价量不足 ⇒ 未知，缺行或零量均不据此认定停牌。`docs/strategies/feature_spec.md:246–250`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:9` | 是，仅申请通达信研究派生口径。 |
| D3 前收 `pc` | 麦蕊例行行取原始 `pc`。通达信候选由前一开市日合格收盘与当日 `gbbq` 权息派生参考价，标来源。F35/F36 现行规格只认原始 `pc`。缺失、无效或冲突则留缺口。`docs/strategies/feature_spec.md:407–411`、`reports/G-STRAT-REPLAY-scope.md:185` | 是，裁定派生参考价能否用于研究成交层。 |
| D4 权息可见 | 取首个包含该事件的合格 `gbbq` 快照采集时刻为可见上界。无事件须由截止前、标的和区间覆盖完整的快照证明，其中无 `ex_date` 落入该区间的事件。对应 `reports/G-ARCH-REPORT-INPUTS.md` 策略节 Q-S3 的入库时间原则，版本可见时间须有采集／入库证据，除权日与公告日不充当可见时间。现表只有 `registered_at`。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:14`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:10–11` | 是，确认 Q-S3 在本地快照上的证据映射与空区间覆盖。 |
| D5 ST／上市状态 | T 日 17:30 和 18:30 均只用 T−1（上一开市日）成功交付。按 `read_flags` 查运行与状态版本，缺批、迟到或缺码均留未知。若另取交易所公开名单，需新外呼（非麦蕊），须经总管理员汇总、由人类确认。`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:12–13`、`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:15–16` | 是，确认试点沿用现行点时交付口径。 |
| D6 F50 | `f.market_regime_idx` 为 `verified_doc`，主线未见生产者。建议固定版本脚本按沪深300 `<6d>` 不复权日线、MA20/MA60 及连续两日切换离线产出，记录输入版本与可见时点，不用 F25/G-02 替代。`docs/strategies/feature_spec.md:330–336`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:14` | 是，裁定固定版本离线脚本能否作为本试点的严格验收生产者。 |

收盘行须有该交易日北京时间 15:00 后的合格采集证据，且截止前可见。日快照保留 `FINAL_AFTER` 17:10 门槛。已过收盘的时钟不能改变早采行。主线 Horizon 另要求绑定同源同版本的定稿声明和可审计回执，当日麦蕊例行行还需可见批回执。`tdx_local` 的使用限于获批的离线研究口径，现行 owned／Horizon 日线路径排除此源。D1 的首次入库时间与快照只证明版本可见上界。供应商完成声明来源待验证，17:10、文件存在和批成功都不能充当定稿证明。依据 `docs/threat-model.md:41`、`docs/contracts/horizon-inputs-base.md:24–41`。

## 3. 缺口表

端点仅列来源取证中已登记的麦蕊钻石版＋Quant Pro 项目，例行登记不保证实际交付。真调麦蕊须经总管理员汇总、由人类确认；其他新增外部调用同此，本文不执行任何调用。判据供后续试点机检，当前未验收。`docs/threat-model.md:45–48`。

### 信号层 M 转正的最少集合

| 编号 | 字段 | 合法来源（本机已有／麦蕊已登记／公开来源） | 需新增外部调用？ | 层 | 责任角色 | 可机检验收判据 |
| --- | --- | --- | --- | --- | --- | --- |
| G1 | 日线首次可见上界、值冻结与收盘定稿 | 本机方面，例行行版本或通达信 `.day` 与已有日历。麦蕊方面，个股 `/hsstock/history/{code.市场}/d/n` 与 `/hsstock/latest/{code.市场}/d/n` 已登记，例行内复用既有批。公开来源方面，可用已留存的交易所休市公告核日历，未见可用的历史行情版本证据。 | 否，复用本机与已有例行交付。 | 行情 | 运维／行情后端（A 单） | 按证券、交易日和来源匹配不可变不复权版本，逐个哈希复验、时间戳≤截止。连续 25 根有效个股 K 无停牌行、无插补。`daily_bars` 仅有 `fetched_at`，跨源对账可改原值。owned 快照仅在实例循环内建，A 单验收须在无策略实例下仍建快照。`horizon_completion_evidence` 未接例行/API，正式路径另核同版本定稿回执。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:8–11`、`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:23`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:7–8`、`src/backend/app/workers/daily.py:71–78`、`src/backend/app/workers/daily.py:125–134` |
| G2 | `sf`／`f.is_suspended` | 本机方面，通达信无 `sf`，保留可核正价正量 K。麦蕊方面，G1 个股日线有 `sf`，例行行已映射。公开来源方面，未见已留存的同码同日点时真值。 | 否，例行 `sf` 或获批的 D2 派生。 | 行情／信号／成交 | 行情后端／测试 | 同码同日的 `sf=1/0` 映射停牌／正常，非法或缺失为未知。派生值记录版本及标记。未知不得放行，停牌不得计有效 K。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:8`、`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:11`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:9` |
| G3 | 权息 `available_at` 与因子 | 本机方面，`gbbq` 快照及合格不复权参考收盘。麦蕊方面，无已登记完整权息／前后复权因子端点，`/hscp/jnfh/{code}` 仅可选对照。公开来源方面，已有公告可核事件参数。 | 否，走本地。若用麦蕊权息端点对照，真调麦蕊须经总管理员汇总、由人类确认。 | 行情／信号 | 运维／Horizon 后端 | 按 D4 验事件或空区间证明，因子只用 `ex_date≤T` 且截止可见的依赖，前复权锚定 T。登记版 `available_at` 取依赖可见时间与实际计算时间的最大值。`produce_adjust_factors`、`read_adjustment_factors`、`formal_rerun_gate` 的外部调用只找到测试，例行接线待办。试点以冻结输入复算并比对。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:12–14`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:10–11`、`reports/G-STRAT-REPLAY-scope.md:177`、`reports/G-STRAT-REPLAY-scope.md:206` |
| G4 | 沪深300 不复权指数日线及 F50 | 本机方面，通达信 `sh<6d>.day` 已有。麦蕊方面，`/hsindex/history/<6d>.SH/d` 已登记，例行池只取 `stock`。公开来源方面，未见已留存的可验版本。 | 否，走本机文件。若改用麦蕊指数端点，真调麦蕊须经总管理员汇总、由人类确认。 | 行情／信号 | 运维／策略研究员 | 哈希复验截止前的同批指数快照，含 T 日与完整 61 根有效预热 K。固定输入、脚本版本及指数序列起点，独立复算 MA20/MA60、两日切换及 F50 scalar，缺当日行或预热不足则不计严格。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:17–18`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:14–15`、`reports/G-STRAT-REPLAY-scope.md:157` |
| G5 | ST／上市状态及上市年龄 | 本机方面，T-R65 公开重建止于 11-10。麦蕊方面，`mairui_list` 北京 18:00 例行链已接，须满足授权、预算、无 HALT 等条件。公开来源方面，交易所在市／终止上市名单、深市简称变更。 | 否，沿用获授权例行成功交付。若新取公开名单（非麦蕊），须经总管理员汇总、由人类确认。 | 行情／信号 | 主数据后端／运维 | 每码绑定 T−1 成功运行 ID、名单快照、覆盖和状态有效区间。核验完成与快照时间均≤截止，用已证上市日和冻结日历计算上市交易日数。当前主数据、缺日回退和 11-10 后外推均不作证据。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:15–16`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:12–13`、`reports/G-STRAT-REPLAY-scope.md:169–171` |

### 非必需／后续

以下项目不挡首个未持有入场评估样本。成交和费用的判据按各层适用，正式线上接线另行验收。

| 编号 | 字段 | 合法来源（本机已有／麦蕊已登记／公开来源） | 需新增外部调用？ | 层 | 责任角色 | 可机检验收判据 |
| --- | --- | --- | --- | --- | --- | --- |
| G6 | 涨跌停价与一字板 | 本机方面，`pc`＋当日有效规则段＋ST，2026-07-06 段覆盖当前。麦蕊方面，`/hsstock/stopprice/history/{code.市场}?st=&et=` 已登记未实测。公开来源方面，已留存交易所规则。 | 否，本地派生。若调用 `stopprice` 对照，真调麦蕊须经总管理员汇总、由人类确认。 | 成交 | 市场规则后端／测试 | 按 D3 和当日开盘前截止选 `pc` 与状态，按生效段及 0.01 元半入和边界条款复算。无涨跌幅或停牌留空。全天同一限价的 OHLC 且正量只用于事后判定一字不可成交，盘后 `pc` 不补作开盘前证据。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:20–21`、`reports/G-STRAT-REPLAY-scope.md:185–186`、`config/market_rules.yaml:6–9` |
| G7 | `ctx.holding_days`／`ctx.max_r_reached`／`plan.entry_price_qfq` | 本机方面，无运行时生产者，离线从模拟已成交事件与入场计划派生。麦蕊及公开来源均无用户上下文来源。 | 否。 | 成交（退出） | 回放后端／策略研究员 | 固定入场价、日期、初始风险和当时可见因子，按交易日逐步复算持有日数与最大 R。计划价按入场日和求值日因子换算，校验 T+1 可卖量与 X1–X3 退出，禁止后到观察值回注。`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:16–17`、`reports/G-STRAT-REPLAY-scope.md:188–189` |
| G8 | 费用、实际佣金费率 | 本机方面，规则段有税费，默认佣金费率为 `null`。麦蕊及公开来源均无用户实际费率来源。实际费率属用户私有，须用户本人提供，或由架构师裁定为估算。 | 否；实际费率属用户私有，须用户本人提供，不入仓库。 | 费用 | 用户／架构师／成交模拟 | 费率来源与生效时间可核，对有效段逐笔复算并应用最低佣金。费率缺失不填零，估算不计严格。`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:20`、`reports/G-STRAT-REPLAY-scope.md:190` |
| G9 | 2023-04-10 前交易规则段 | 本机方面，未建模。麦蕊方面，无已登记规则源。公开来源方面，规则核对文档登记部分早期交易所条文。 | 否，前向路径无此需求。 | 成交／费用（早期历史） | 市场规则／测试 | 早于首段时 `market_rule_version=null`，标「交易规则未建模」。按交易日匹配有效段，禁止套用后来的规则。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:24–25`、`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:19` |
| G10 | 指数历史成分 | 本机方面，只有当前相关配置，无点时版本。麦蕊方面，`/hscp/sszs` 已登记、未实测，按股票反查。公开来源方面，交易所调样公告可作变更证据。 | 否，S-01 不消费。若调用 `sszs`，真调麦蕊须经总管理员汇总、由人类确认。 | 信号（仅其他研究的基准对照） | 研究／行情数据 | S-01 输入清单及复算无成分依赖。如其他研究采用，逐日验证已归档版本的完整成员、入出日期及可见时间。`reports/G-STRAT-REPLAY-scope-work/strict/codexE-sources.md:19`、`reports/G-STRAT-REPLAY-scope.md:207` |
| G11 | owned 快照 `factors/scalars`、求值入口 | 本机方面，冻结的 instrument、sessions、因子和 scalars。麦蕊及公开来源均无运行时接线来源。 | 否。 | 信号（正式运行接线） | 策略后端／测试 | owned 快照当前无 `factors/scalars`，`evaluate_snapshot` 首参为 `Connection`。离线用纯 `prepare → RuleEvaluator`，两次同版本同输入输出哈希一致，核对入场规则轨迹。保持线上归属校验。本试点无需改 `src`。`reports/G-STRAT-REPLAY-scope-work/strict/codexF-code.md:18`、`src/backend/app/features/evaluation.py:108–151` |

## 4. 最短路径

1. **历史窗口维持 M=0。** 含 11-23～27，现有原料可做容量盘点和非严格回放，缺逐字段当时版本。保留缺口，不为补证花钱或扩采。`reports/G-STRAT-REPLAY-scope.md:145–147`、`reports/G-STRAT-REPLAY-scope.md:196–200`。
2. **从 D 起冻结前向输入。** D1 获批后，只验 T≥D 的信号日。每个 T 在 18:30 前同步留存 G1 日线行／文件、G3 `gbbq`、G4 本机指数不复权日线的冻结快照，记录同一批次及各自采集时刻、SHA-256。冻结 G5 的 T−1 交付及 G2 的例行 `sf` 或经 D2 批准的派生。按获批 D4 算因子，经 D6 批准的固定版本离线脚本产出 F50 并留存依赖版本与真实产出时间，所计因子和 F50 须在截止前可用。沿用本机文件和已授权的例行来源，无需新增外呼。任一所需交付未到齐即留缺口。改用麦蕊指数端点时，真调麦蕊须经总管理员汇总、由人类确认。
3. **此步先使信号层 M>0。** 首个证据齐全并至少有一个样本的开市日，用冻结输入验未持有的入场评估。样本覆盖该日预定池内所有通过 G1–G5 的证券。逐字段核版本、截止和单位，同一输入独立复算两次、比对哈希和入场规则轨迹。严格计数独立于规则是否触发。晚算只能据冻结输入复核，并保留实际计算时间。该步验收限于获批的离线信号层。
4. **成交最早再晚 1 个开市日。** 留存 T+1 开盘快照，按当时的停牌、限价、可卖量证据验执行，全天一字只追加事后判定。退出待 G7。费用待 G8，用户提供实际费率前不计严格。`reports/G-STRAT-REPLAY-scope.md:159–161`、`reports/G-STRAT-REPLAY-scope.md:185–190`。

建议先用例行采集池（持仓∪自选，报告内标的统一打码 `<6d>`）或少量公开标的，只做离线输入验收。沿用户 11-21 方向，实际运行范围维持原限定，不跑全市场证明有效。`reports/G-STRAT-REPLAY-scope.md:167–173`。

| 责任角色 | 交付 |
| --- | --- |
| 运维 | 前向快照采集、时点记录、哈希留存和既有例行交付凭据。 |
| 后端 | A 单将 owned 快照与实例／lifecycle 解耦。后续接版本化因子生产、读取及重跑门禁。 |
| 架构师 | 裁定 D1–D6 的研究准入、证据边界及与正式契约的衔接。 |
| 策略研究员 | 固定版本 F50 离线产出脚本及验收判据。 |
| 测试 | 独立复算并核对哈希、版本、规则轨迹与各层 M。 |

## 5. 不做

- 不花钱，不扩大真实采集，不启用策略，不调麦蕊，不改 `src`。
