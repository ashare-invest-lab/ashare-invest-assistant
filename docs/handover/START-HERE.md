# 接手从这里开始

本次更新 2026-12-01（北京）。取证版为 `b556e62c900903db8dcee5b3c8dc99d21e814a1a`（#546 合并）；main 现已到 `c886aa31`（#549），本文事实按取证版记录，不代表当前主线。时刻默认按北京时间，策略报告的取证日期沿用原报告时区。

## 项目目标与用户路径

这套助手供 A 股个人投资者围绕自己的持仓和自选做研究。用已审核账号登录，导入持仓时先预览再确认，或维护自选。在「今日关注」「交易终端」「市场概览」查看行情及其日期，盘后从日报、候选和建议查看依据、风险与数据缺口，再由本人确认计划并复盘。计划确认不会向券商下单。行情证书由本人在「设置 → 数据证书」管理。[主要页面与本地入口](../../README.md)

## 总架构与关键依赖、数据流

Windows/WSL 的 Compose 栈由 Nginx 在回环 8080 提供前端并将 API 请求转给 FastAPI。API 按身份及证书可见范围读 PostgreSQL 16 / TimescaleDB。Redis 用于调度与唤醒。开市日 17:15，beat/worker 为本人范围登记日线 outbox 与运行记录，ingest 按源开关轮询，经授权、停止状态、批额和单出口检查后，通过 `upsert_daily_bars` 写入日线。实时采集另写 `market.quotes_snapshot`。17:30 盘后分析完成后派送日报。报价回落到日线时，须在该交易日北京 15:00 或之后取得且在查询时点可见，日快照另守 17:10。listed 全市场历史只存不推。[总体方案 §2.1](../plan.md) · [REST 接口](../api-contract.md) · [领域契约](../contracts/) · [行情读取语义](../contracts/T-A232-quote-semantics.md)

## 借鉴来源

截至 `b556e62c`，[strategy-references.md（T002）](../strategy-references.md) 首次引入于 `ccf7cbab`，最后修改于 `ffddab6b`。[plan.md §2.11「设计取舍说明」](../plan.md#211-设计取舍说明用户想法--采纳--简化--延后) 的标题和正文自 `faaae84d` 起未改。
T002 §1 调研九项：TSP、KHunter、a-share-quant-selector、OSkhQuant、QuantMind、CTBZStock、QMT-QuantLimit、bondTrader、AlphaGPT_Tushare。方案 §2.11 将 KHunter 的接口与注册方式、OSkhQuant 的 A 股交易规则思路、TSP 的样本外评估与复验列入设计。[THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) 自述「目前尚未引用任何第三方源代码」。
以下逐项沿用策略报告 G-STRAT-D1-doc-refs（团队库，未入仓库）§3「待核清单（点名）」。

| 待核项 | 一位核实人 |
| --- | --- |
| TSP 落盘列数和多租户支持 | 策略研究员 |
| QuantMind `ai_strategy` 的具体实现 | 策略研究员 |
| AlphaGPT_Tushare 许可与上游关系 | 策略研究员 |
| QMT-QuantLimit 编译产物的选股逻辑 | 策略研究员 |
| 特征存储最终选型、日终求值耗时及因子完整口径和各字段空值率 | 后端 |
| KHunter 式基类、两类策略接口、显式注册表、`FeaturePlugin`，以及已存在组件的具体实现出处 | 后端 |
| QuantMind、CTBZStock、bondTrader 的具体实现归属。现有链路证明设计承接，缺逐项构件归属 | 架构师 |
| a-share-quant-selector 六阶段思想所对应实现、QMT 缓存与阈值是否有实际路径、全模板可交易性闸门、RC3 防抖和 ADX 接线、`RiskHook` 类 | 后端 |
| T002 原四个新增 L1 候选与现行《首批候选策略目录》的逐项承接 | 策略研究员 |
| 指标和快照版本在跟踪及复盘的共用范围、盘中缓存与归档、`rule_snippets` 运行引用、派生 diff、维度缺口处理、G6 历史和配额覆盖 | 后端 |
| 市场规则在跟踪与内部评估的共用链路、费用处理、L1 表现回填、降权排序与复审通知、三层链路完整性 | 后端 |
| 内部评估 K 折、每日复验及方案 A 元信息的交付证据；第三阶段 LLM 草稿完整链路（含 AlphaGPT_Tushare 思想的具体落地） | 后端 |
| §2.11「是否启用待用户拍板」与问题 26「第三阶段要做」的文档衔接，以及各阶段交付的裁定出处 | 架构师 |
| 将来是否实际启用内部评估的授权凭据；问题 26 已定的是实施排期 | 用户本人 |

报告 §4 将后续来源清单列在本单范围之外，同名类或文件不足以认定代码归属，上游参数或文档阈值不作启用依据，运行结果亦未核验。

## 已交付与欠缺

按操作顺序查表。已合入能力按取证版 `b556e62c` 记录（main 现已到 `c886aa31`），本机结果取自表中所列只读记录。

| 用户路径 | 已合入能力（仓库出处） | 本机实测结果 | 阻碍 | 证据 | 责任席 |
| --- | --- | --- | --- | --- | --- |
| 导入与持仓 | 上传后先预览，再确认导入并查询持仓。[导入接口](../../src/backend/app/api/v1/imports.py) · [持仓接口](../../src/backend/app/api/v1/portfolio.py) | 只读核过持仓与有效自选的去重范围。导入预览、确认及持仓页待核。 | 缺同一批次从预览到持仓结果的核验记录。 | `confirm_import`、`get_portfolio`；PW-D1-546-ACCEPT-RO.baseline.md「口径出处」 | 后端、测试 |
| 终端与自选 | 在交易终端按范围查看行情，维护本人自选。[页面路由](../../src/frontend/src/app/routes.tsx) · [自选接口](../../src/backend/app/api/v1/watchlist.py) | 终端转到登录，今日关注未显示行情行。 | 缺登录后报价时点和自选变更结果。 | PW-D1-546-ACCEPT-RO.baseline.md、PW-D1-546-ACCEPT-RO.quote-time.md | 前端、只读验收席 |
| 日报与候选 | 按日查看报告，查询候选及其版本。[日报接口](../../src/backend/app/api/v1/daily_reports.py) · [候选接口](../../src/backend/app/api/v1/candidates.py) | 11-30 的 17:30 日报为 `partial`；候选页待核。 | 11-30 的原例行意图能定位 1 位用户；事后重算 5 只，当日收盘 0 只；原日逐只名单没有同时点证据，缺候选页面与依据的对照。 | G-OPS-D1-1715-ro.md、PW-D1-546-ACCEPT-RO.baseline.md | 后端、前端、测试 |
| 策略验证与复跑 | 策略库展示卡片版本，可离线校验卡面和虚构用例。[策略卡接口](../../src/backend/app/api/v1/strategy_cards.py) · [导入器](../../src/backend/app/cli/cards_import.py) | 11-29 快照有草稿、无实例，策略运行记录为 0。 | 前复权日线、权息、因子与基准日线缺数据，部分卡未过导入校验。 | G-STRAT-LIB-ver.md、G-STRAT-23-cards.md、G-STRAT-D1-gate-plan.md | 策略研究员、后端 |
| 计划与复盘 | 本人可查看、确认计划草案，创建复盘并查看修订版本。[计划草案](../../src/backend/app/plans/drafts.py) · [复盘接口](../../src/backend/app/api/v1/reviews.py) | 本机计划确认和复盘版本回读均待核。 | 缺同一计划从确认到复盘回读的证据。 | `confirm`、`create`、`versions`；[页面路由](../../src/frontend/src/app/routes.tsx) | 前端、后端、测试 |

### 策略池四项计数

| 口径 | 数量 | 版本 | 取证日期 | 出处 |
| --- | ---: | --- | --- | --- |
| 目录规划数 | 23 项 | 目录 v0.3.8，含系统组件 | 2026-11-29 MST | G-STRAT-LIB-ver.md；[首批候选策略目录 §2「总表」](../strategies/catalog.md) |
| 离线单卡导入校验通过数 | 7 / 23 张 | 研究分支 r2b，复核后固定为 `c72932ca` | 2026-11-29 MST | G-STRAT-23-cards.md「G-STRAT-23-cards-r2b」。逐张共过 60 个虚构用例，整批校验失败。 |
| 本机策略库草稿数 | 3 张 | 库迁移 `0043`，H-01 v2、S-01 v1、W-01 v2；报告对照代码 `af053c0a` | 2026-11-29 05:25 MST | G-STRAT-LIB-ver.md「本机策略库状态与目录接入核对」 |
| 实际可排正式复跑数 | 0 / 23 张 | 研究分支 `c72932ca`，按卡片输入与本机数据覆盖判断 | 2026-11-29 MST，11-30 MST 复核 | G-STRAT-extern-pool.md「复跑清单」、G-STRAT-D1-gate-plan.md「现有 23 张卡盘点」 |

## 状态三栏与本机 8080 现场

出处：运维本机实读报告 G-OPS-D1-doc-evidence（团队库，北京 2026-12-01，未入仓库）「A 已合入、B 已部署到本机、C 用户路径已验」「版本与运行对应」。00:24:27 开始同步，00:28:28 至 00:29:37 只读核验。

| A 已合入（取证版 b556e62c；main 现已到 c886aa31） | B 已部署到本机（main-live） | C 用户路径已验（8080 只读结果） |
| --- | --- | --- |
| 取证版 `b556e62c` 合并 #546。 | main-live 分离检出（detached）`b556e62c`。api、ingest 各重启一次，沿用原容器和镜像。收尾 8/8 healthy，`/`、`/api/v1/health/live`、`/api/v1/health/ready` 均返回 200。 | 匿名访问「今日关注」「市场概览」只得 SPA 外壳，对应数据接口均返回 `401 AUTH_REQUIRED`。本轮未登录，8080 实际报价时点未取得，**用户路径待核**。 |
| 日线消费器 `daily_bars_consumer.py`、实时采集器 `realtime_collect.py` 的 SHA-256 前 8 位分别为 `1314121a`、`14d04ecd`。 | 消费器在仓库、运行树和 ingest 容器三处一致。实时采集器在仓库与运行树一致。 | 盘前只观察到实时采集跳过，开盘行情待核。 |
| **现场脏文件单列**：`src/backend/app/workers/ingest.py` 仓库原版 SHA-256 前 8 位为 `fa31b745`。 | 运行树仅此文件有修改，SHA-256 前 8 位为 `79a587fc`。 | 该差异对用户可见行情的影响待核。 |

## 当前卡点与验收依据

| 卡点 | 已有只读证据与验收所缺 |
| --- | --- |
| 11-30 本人例行 | 17:15 在 `f6523197` 已入队。旧日线全局闸挡住例行，当时日线 HALT 文件和库中 halted 记录均在，原单保持 pending。#546 同步后，原单于 12-01 00:27:34 以 `failed / daily_bars_batch_expired` 结束，`attempted_at` 为空，未记尝试。见 G-OPS-D1-1715-ro.md、G-OPS-D1-doc-evidence.md、PW-D1-546-ACCEPT-RO.lead.md。 |
| 11-30 原范围与恢复 | 11-30 的原例行意图能定位 1 位用户；事后重算 5 只，当日收盘 0 只；原日逐只名单没有同时点证据（按实读时的持仓与自选重算 `daily_universe`；目标日账户状态未单独归档）。当日全表 0 行，收盘价非空 0 行，全表最大交易日 11-27。架构师已交恢复口径，仅限原日、有原例行意图的用户，保留过期原单与冻结日报。后端另建恢复入口在办，现场未执行。见 PW-D1-546-ACCEPT-RO.baseline.md、G-ARCH-D1-1130-rec.md、G-BE-D1-1130-recover/last.md。 |
| 网页实际报价时点 | 本次补核未取得。交易终端和今日关注均未显示行情行，现有会话未登录。报价时点须从行情行核实；页头交易日仅说明页面所属日期。见 PW-D1-546-ACCEPT-RO.quote-time.md。 |
| 11-18 listed 历史缺口 | 旧批仍 halted，缺 `plan` 等未发凭据，`_unattempted` 无法确定可补页。非例行日线 HALT 留有 `limit_103_or_429`，具体响应未验证。回填批为 13 条 done、1 条 halted、9 条 pending。库存缺行不能证明未发。见 PW-D1-546-ACCEPT-RO.result.md、PW-D1-546-ACCEPT-RO.lead.md。 |
| 实时行情 | 北京 **12-01 09:30** 起自然复验。在同一窗口核自然请求结果、实时快照与日线的行情时间、页面可见报价日期。盘前 `pre_open` 跳过，开盘 404 是否消除待核。 |

## HALT、例行与 listed 分闩

17:15 是本人日线的调度时刻。`routine` 依据原单类型、范围、创建日、开市日及幂等键认定例行。例行用 `mairui-daily-bars-routine.HALTED`，listed 与其余非例行日线用 `mairui-daily-bars.HALTED`，并各查同范围数据库闩。实时与名单另用 `mairui-daily.HALTED`。运维只读时 listed 文件仍在，例行、实时与名单的 HALT 文件以及共用 STOP 均未见。各入口仍须遵守 STOP、授权及共享出口约束。listed 扫描不能接管 11-30 例行。[范围、截止与续接条件](../contracts/daily-bars-auto-backfill.md)

## 仓库与 mergeq 纪律

改动走隔离分支和 PR。mergeq 按当前提交核目标 main、草稿状态、冲突、批准和检查，绑定该提交合并，换提交须重核。单 PR 净增上限 800 行，只有附生成脚本且有重生成检查的合成 golden JSON 可豁免。所有分支禁止强推，从 main 同步用普通 merge。[审查规则](../../AGENTS.md) · [合并队列脚本](../../deploy/mergeq/mergeq.sh)

## 密钥、私有样本与用户红线

- 公开仓库只用虚构夹具。密钥、证书、账号、真实交易、持仓、交割单、股东代码和私有样本留在受控侧。禁止删卷、删账号。[威胁模型](../threat-model.md)

真调麦蕊、生产部署须人类本人批准。真调申请须列对象范围、预计请求数、最大请求数、限额和停止条件。生产写操作、清 HALT、修改或重放历史任务、删除用户数据、启用真实策略等高影响动作，未获人类具体授权时，先报总管理员汇总，由其向人类确认。恢复出网、对外发送和回填 `--apply` 仍受既有红线约束。依据为 TEAM-RULES.md「t251u」第 4 条。**本文档的审查不授权任何现场动作。**

T-A109 的代批仅限 H-01、S-01 两张卡的 G7 审批。
#546 同步单仅准 api 卡住时重启一次、ingest 加载新代码时重启一次。见 G-OPS-D1-doc-evidence.md「同步与回退责任」和 [T-A109「用户本人决定」](../reviews/T-A109-g7-delegation.md)。

- t1110u 仅授权通达信 A 股追加导入，不覆盖旧行。所有日线写入均须经 `upsert_daily_bars` 并过门闩，BJ 默认拦截。审查规则仍标 #182「契约待合入」，整库收口与 BJ 放行待核。[日线来源契约 §10](../contracts/daily-bars-source.md) · [审查规则](../../AGENTS.md)

## 待核点名表

| 负责人 | 需补的裁定或证据 |
| --- | --- |
| 后端日线负责人、测试负责人 | 11-30 恢复口径已交，后端另建限原日、原例行范围的新意图入口，仍在隔离验证。测试核幂等、过期原单与冻结日报保留。G-TEST-D1-1130-rec.md 的 `test_zero_target_rows_leave_full_shortfall_and_snapshot_not_ready` 仅为隔离证据。本机恢复待验。 |
| 后端日线负责人、架构师 | 11-18 listed 旧批缺未发凭据。后端核计划与预留、结算记录，架构师复核可证明的未发段。缺凭据时保持停闩。 |
| 总管理员、架构师、后端 | 裁定 [#546 实现说明](../contracts/daily-bars-auto-backfill.md#旧契约与当前实现差异) 所列四项差异。架构师另核 #182 历史标签，后端逐入口核写入门闩。 |
| 运维、前端、只读验收席 | 运维核运行树脏文件影响；前端与只读席核登录后行情行所示报价时点，留同窗证据。 |
| 开盘观察席 | 自 12-01 09:30 起留自然请求、行情表与页面日期的同窗只读证据。 |
| 策略研究员、后端、架构师、用户本人 | 按[借鉴来源](#借鉴来源)表中分工逐项核实。 |

## 阅读顺序

先查本页[已交付与欠缺](#已交付与欠缺)和[当前卡点与验收依据](#当前卡点与验收依据)，再读 [#546 实现说明](../contracts/daily-bars-auto-backfill.md)。下列旧索引、授权记录和进度草案按各自日期回查。

1. [交接手册](README.md)、[历史进度草案](progress-board.md)、[角色与权限](roles-rules.md)。
2. [团队额度](team/token-rules.md)、[11-08 历史授权范围](team/rules/standing-auth-2026-11-08.md)、[预算](team/rules/budget-2026-11-07.md)、[整理与复核](team/rules/deepseek-offload.md)、[任务衔接](team/rules/no-idle-2026-11-08.md)。
3. [本机操作](local-operations.md)、[私有前置清单](private-prerequisites.md)、[新账号建队](NEW-ACCOUNT-SETUP.md)、[团队资料](team/README.md)与[角色设定](team/bots/bot-profiles.md)。
4. [数据验证交接](data-validation-handoff.md)、[验证索引](data-validation/README.md)、[历史台账摘要](data-validation/t-b86-ledger-summary.json)。
5. [H-01、S-01 的历史 G7 裁定](../reviews/T-A109-g7-delegation.md)、[H-01 v3 裁定](../reviews/T-A112-h01-v3-rulings.md)、[异源复核记录](../reviews/cross-review-R1-R19.md)。
6. [Windows 本地运行](../runbook/windows-local.md)、[收口部署手册](../../deploy/runbooks/wrapup-deploy.md)、[启栈脚本](../../deploy/scripts/wrapup/start-stack.sh)、[主数据](../../deploy/runbooks/master-data.md)、[停闩](../../deploy/runbooks/ingest-halt.md)、[网络](../../deploy/runbooks/networks.md)、[数据库](../../deploy/runbooks/database.md)、[收口预演](../../deploy/runbooks/closeout.md)。
7. [策略目录](../strategies/catalog.md)、[晋级门槛](../strategies/card_promotion_gates.md)、[G7 历史核对](../strategies/T-R41/g7_review_H-01_S-01.md)、[G1–G6 历史抄录](../strategies/T-R54/g1_g6_transcript_H-01_S-01.md)。
8. [总体方案](../plan.md) §0A、§2.1、§2.5 与 §7，[接口契约](../api-contract.md) §1、§6–7，以及[阶段切片](../plan-phase2-next.md)。
