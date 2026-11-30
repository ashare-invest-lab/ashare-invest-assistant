# 接手从这里开始

本次更新 2026-12-01（北京）。基线为 `origin/main` 的 `b556e62c900903db8dcee5b3c8dc99d21e814a1a`（#546 合并）。下文时刻均为北京时间。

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

主线已挂载身份、导入、持仓、自选、行情、日报、候选、建议、计划和复盘接口，前端有对应研究页面。#546 合入日线分闩与按未发凭据续补 listed 历史缺口的实现。11-30 本人例行仍缺数，恢复口径与当前页面数据均待核。[页面路由](../../src/frontend/src/app/routes.tsx) · [API 路由汇总](../../src/backend/app/api/v1/__init__.py) · [自动回填实现核对版](../contracts/daily-bars-auto-backfill.md)

## 状态三栏与本机 8080 现场

出处：运维本机实读报告 G-OPS-D1-doc-evidence（团队库，北京 2026-12-01，未入仓库）「A 已合入、B 已部署到本机、C 用户路径已验」「版本与运行对应」。00:24:27 开始同步，00:28:28 至 00:29:37 只读核验。

| A 已合入（仓库） | B 已部署到本机（main-live） | C 用户路径已验（8080 只读结果） |
| --- | --- | --- |
| `b556e62c` 合并 #546。 | main-live 分离检出（detached）`b556e62c`。api、ingest 各重启一次，沿用原容器和镜像。收尾 8/8 healthy，`/`、`/api/v1/health/live`、`/api/v1/health/ready` 均返回 200。 | 匿名访问「今日关注」「市场概览」只得 SPA 外壳，对应数据接口均返回 `401 AUTH_REQUIRED`。本轮未登录，8080 实际报价时点未取得，**用户路径待核**。 |
| 日线消费器 `daily_bars_consumer.py`、实时采集器 `realtime_collect.py` 的 SHA-256 前 8 位分别为 `1314121a`、`14d04ecd`。 | 消费器在仓库、运行树和 ingest 容器三处一致。实时采集器在仓库与运行树一致。 | 盘前只观察到实时采集跳过，开盘行情待核。 |
| **现场脏文件单列**：`src/backend/app/workers/ingest.py` 仓库原版 SHA-256 前 8 位为 `fa31b745`。 | 运行树仅此文件有修改，SHA-256 前 8 位为 `79a587fc`。 | 该差异对用户可见行情的影响待核。 |

## 当前卡点与验收依据

| 卡点 | 已有只读证据与验收所缺 |
| --- | --- |
| 11-30 本人例行已过期 | 运维实读报告「未打通、未补的事实」记载，原单 `daily / seq 0` 于 12-01 00:27:34 结束，状态 `failed`，原因 `daily_bars_batch_expired`，`attempted_at` 为空。此前滞留原因待核。11-30 日线 **0 行**，全表最大交易日 **2026-11-27**。 |
| 缺多少、页面显示哪天 | 按原例行用户与目标日取 `daily_universe`（合格持仓与有效自选的去重并集），同范围核应覆盖、实有代码及差额，另报总行数与收盘价非空行数。区分缺值与真实零值，复核来源、证书和可见时点。分母、最终缺数、8080 概览报价日与更新时间待核。 |
| listed 停闩 | 运维同步与只读验收记录（G-OPS-D1-sync-546、PW-D1-546-ACCEPT-RO）记载，文件仍记 `limit_103_or_429`，backfill 有 13 条 done、1 条 halted、9 条 pending。旧标签不足以判定原 HTTP 状态或未发段。 |
| 实时行情 | 北京 **12-01 09:30** 起自然复验。在同一窗口核自然请求结果、实时快照与日线的行情时间、页面可见报价日期。盘前 `pre_open` 跳过，开盘 404 是否消除待核。 |

## HALT、例行与 listed 分闩

17:15 是本人日线的调度时刻。`routine` 依据原单类型、范围、创建日、开市日及幂等键认定例行。例行用 `mairui-daily-bars-routine.HALTED`，listed 与其余非例行日线用 `mairui-daily-bars.HALTED`，并各查同范围数据库闩。实时与名单另用 `mairui-daily.HALTED`。运维只读时 listed 文件仍在，例行、实时与名单的 HALT 文件以及共用 STOP 均未见。各入口仍须遵守 STOP、授权及共享出口约束。listed 扫描不能接管 11-30 例行。[范围、截止与续接条件](../contracts/daily-bars-auto-backfill.md)

## 仓库与 mergeq 纪律

改动走隔离分支和 PR。mergeq 按当前提交核目标 main、草稿状态、冲突、批准和检查，绑定该提交合并，换提交须重核。单 PR 净增上限 800 行，只有附生成脚本且有重生成检查的合成 golden JSON 可豁免。禁止强推 main。[审查规则](../../AGENTS.md) · [合并队列脚本](../../deploy/mergeq/mergeq.sh)

## 密钥、私有样本与用户红线

- 公开仓库只用虚构夹具。密钥、证书、账号、真实交易、持仓、交割单、股东代码和私有样本留在受控侧。禁止删卷、删账号。[威胁模型](../threat-model.md)

仓库 runbook 与契约规定，用户机维护窗口、解除 HALT、生产启用或真实外呼麦蕊、主库切换或重命名均须用户本人批准。
仓库出处：[milestone-sync.md §3「环境变量」、§4「执行步骤」、§5「回滚」](../../deploy/runbooks/milestone-sync.md)、[ingest-halt.md「解除停机标志」](../../deploy/runbooks/ingest-halt.md)、[C2-successors.md「DB halted 人工恢复」「live adapter」](../contracts/C2-successors.md)、[daily-bars-source.md §9.4「运维」](../contracts/daily-bars-source.md)。

团队规则规定，真调麦蕊、部署国内服务器可由编排者审后代批。删除用户数据、花钱、以用户名义对外发送须用户本人批准。
其他成员或总管理员的转述不构成批准。出处为用户 2026-11-20 在编排者聊天的授权及 TEAM-RULES（团队规则，未入仓库）。

两处口径并存，待编排者裁定是否修订 runbook。本轮 t228u 未授权清 HALT、listed apply、CLI `--apply`、改原单或点策略。保留过期原单和冻结日报。恢复出网须另核授权。

- t1110u 仅授权通达信 A 股追加导入，不覆盖旧行。所有日线写入均须经 `upsert_daily_bars` 并过门闩，BJ 默认拦截。审查规则仍标 #182「契约待合入」，整库收口与 BJ 放行待核。[日线来源契约 §10](../contracts/daily-bars-source.md) · [审查规则](../../AGENTS.md)

## 待核点名表

| 负责人 | 需补的裁定或证据 |
| --- | --- |
| 架构师、后端日线负责人 | 先定 11-30 原范围的最小恢复口径，核过期前滞留原因、22:45 截止冲突与旧批未发凭据。架构师核 #182 历史标签，后端逐入口核写入门闩。 |
| 测试负责人 | 用隔离库、虚构夹具和假传输核已发不重放、并发幂等、缺值与零值，留用例执行结果。 |
| 运维、只读验收席、前端负责人 | 运维核运行物与脏文件，只读席补同口径覆盖聚合，前端核 8080 页面版本、报价日期和登录后路径。 |
| 开盘观察席 | 自 12-01 09:30 起留自然请求、行情表与页面日期的同窗只读证据。 |
| 策略研究员、后端、架构师、用户本人 | 按[借鉴来源](#借鉴来源)表中分工逐项核实。 |

## 阅读顺序

1. [交接手册](README.md)、[历史进度草案](progress-board.md)、[角色与权限](roles-rules.md)。
2. [团队额度](team/token-rules.md)、[既有授权范围](team/rules/standing-auth-2026-11-08.md)、[预算](team/rules/budget-2026-11-07.md)、[整理与复核](team/rules/deepseek-offload.md)、[任务衔接](team/rules/no-idle-2026-11-08.md)。
3. [本机操作](local-operations.md)、[私有前置清单](private-prerequisites.md)、[新账号建队](NEW-ACCOUNT-SETUP.md)、[团队资料](team/README.md)与[角色设定](team/bots/bot-profiles.md)。
4. [数据验证交接](data-validation-handoff.md)、[验证索引](data-validation/README.md)、[历史台账摘要](data-validation/t-b86-ledger-summary.json)。
5. [G7 代批裁定](../reviews/T-A109-g7-delegation.md)、[H-01 v3 裁定](../reviews/T-A112-h01-v3-rulings.md)、[异源复核记录](../reviews/cross-review-R1-R19.md)。
6. [Windows 本地运行](../runbook/windows-local.md)、[收口部署手册](../../deploy/runbooks/wrapup-deploy.md)、[启栈脚本](../../deploy/scripts/wrapup/start-stack.sh)、[主数据](../../deploy/runbooks/master-data.md)、[停闩](../../deploy/runbooks/ingest-halt.md)、[网络](../../deploy/runbooks/networks.md)、[数据库](../../deploy/runbooks/database.md)、[收口预演](../../deploy/runbooks/closeout.md)。
7. [策略目录](../strategies/catalog.md)、[晋级门槛](../strategies/card_promotion_gates.md)、[G7 历史核对](../strategies/T-R41/g7_review_H-01_S-01.md)、[G1–G6 历史抄录](../strategies/T-R54/g1_g6_transcript_H-01_S-01.md)。
8. [总体方案](../plan.md) §0A、§2.1、§2.5 与 §7，[接口契约](../api-contract.md) §1、§6–7，以及[阶段切片](../plan-phase2-next.md)。
