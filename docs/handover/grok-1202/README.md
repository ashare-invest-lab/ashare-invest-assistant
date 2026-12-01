# Grok 组交接入口（2026-12-02）

> 用途：Grok 组可能失去可用性前，把只存在于 Grok 云端工作区、工单和聊天里的项目规划、现行决定、在途断点和运维续跑方法脱敏存进 Git，供临时项目总管理员完全接手。
> 时间口径：北京时间（UTC+8）；丹佛 MST = 北京 − 15 小时。
> 固定基线：`main@f26db7183e178ae6b1353ad0c2f88fd2de8c1c06`（#650 合入，2026-12-02 03:55 北京）。
> 状态：**完整版**（草稿 PR，CI 见文末自证）。本目录只放审核过的项目文字；不含凭据、证书、账户、股东代码、持仓、成交、原始回包、原始日志或真实样本。

## 阅读顺序
1. 本文（入口、六类索引、自证结果、保留例外）。
2. [03-work-status.md](03-work-status.md)：分工、在途断点、PR/SHA（附录 A 全部 93 个 open PR）、依赖、待裁。
3. [05-ops-handoff.md](05-ops-handoff.md) + [ops-templates/](ops-templates/README.md)：运维交班、只读 SQL、脚本模板、MANIFEST、交割。
4. [06-governance.md](06-governance.md)：权限、CI/mergeq、现行决定、作废项。
5. [01-product.md](01-product.md)、[02-architecture-data.md](02-architecture-data.md)、[04-deploy-ops.md](04-deploy-ops.md)。
6. [inventory.md](inventory.md)：逐岗位清点；§11 单列按文件名找不到的原稿去向。
7. 仓外原稿脱敏副本：[mairui-api-audit-1201.md](mairui-api-audit-1201.md)（麦蕊 246 接口审计）、[product-baseline-quote-time.md](product-baseline-quote-time.md)（产品基线与报价时点口径）。
8. 旧交接手册（2026-11-10 基线，仅历史）：[../README.md](../README.md)、[../START-HERE.md](../START-HERE.md)。

## 六类索引
| 类 | 文件 | 已入 Git 的权威依据（固定 SHA） |
|---|---|---|
| ① 产品功能、优先级、路线图、验收 | [01-product.md](01-product.md)、[product-baseline-quote-time.md](product-baseline-quote-time.md) | [docs/plan.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)、[vision](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/vision.md) |
| ② 架构、数据源/许可/单位、补采与自动刷新、日报 108、读端、策略复跑 | [02-architecture-data.md](02-architecture-data.md)、[mairui-api-audit-1201.md](mairui-api-audit-1201.md) | [#650 方案](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md)、[108 方案](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md) |
| ③ 分工、未完单、PR/分支/SHA、依赖、未推工作、下一动作、待裁 | [03-work-status.md](03-work-status.md) | 保全 PR #657、#658 |
| ④ 部署、迁移、发布/回滚、健康、故障、开收盘验收 | [04-deploy-ops.md](04-deploy-ops.md) | [deploy/runbooks/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks) |
| ⑤ 运维交班 | [05-ops-handoff.md](05-ops-handoff.md)、[ops-templates/](ops-templates/README.md) | — |
| ⑥ 权限、CI/mergeq、现行决定、作废项 | [06-governance.md](06-governance.md) | [deploy/mergeq/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/mergeq) |
| 逐岗位清点 | [inventory.md](inventory.md) | — |

## 已入库脚本（与「不入库」例外分开）
已入库：只读 SQL（[ops-templates/01–04](ops-templates/README.md)、[batch-list.sql](ops-templates/scripts/batch-list.sql)、[ro-psql.sh.example](ops-templates/ro-psql.sh.example)）；**含写/发批能力的脚本（batch/rollq/s615/roll 等）已入库为留档，不得作为只读模板运行，只由运维席（唯一发送席）按 [05](05-ops-handoff.md) 启动条件执行，`--apply` 前须核用户授权范围**。

| 已入 Git（`ops-templates/`） | 与原件关系 | 能力与风险 |
|---|---|---|
| `01–04 *.sql`、`ro-psql.sh.example`、`scripts/batch-list.sql` | 只读模板（新写或与原件相同） | 只读核验，可作只读模板运行 |
| `scripts/cov.sh`、`q.sh`、`post.sh`、`sqlcheck.sh` | sha256 与用户机原件逐字相同 | 只读查询/核验；`q.sh` 会打出运行 UUID，回报时不要原样粘贴 |
| `scripts/batch.sh`、`roll.sh`、`mon.sh` | sha256 与用户机原件逐字相同 | **可写**：`batch.sh` 含 `daily-bars-backfill --apply`（写入任务队列）与 `docker run --user 0:0`；`roll.sh` 调用 `batch.sh apply`；`mon.sh` 追加 `ALERT.txt`/`roll-state.txt`。留档，不得当只读模板运行 |
| `scripts/rollq.sh`、`s615.sh`、`common.sh`、`load.sh`、`bgroll.sh`、`bgrollq.sh` | 路径/环境变量改写版（哈希不同于原件，见 MANIFEST） | **可写/可发批**：`rollq.sh` 持 `flock` 并调 `batch.sh apply`；`s615.sh` 可重启服务；`load.sh` 会删除并重建 `/tmp/b1`；`bgroll.sh` 会覆盖 `roll-prev.txt`。同上，只由唯一发送席按 05 启动条件执行 |
| `scripts/tests/*` | 自测 | 伪造输入，不碰真实批/服务 |

## 保留例外（确不入库）
| 项 | 原因 | 定位/恢复 |
|---|---|---|
| 麦蕊证书、数据库口令、密钥 | 凭据 | 运行环境注入；见 [private-prerequisites](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/private-prerequisites.md) |
| 私有样本、交割单、持仓/成交、股东代码 | 个人数据 | 用户本人保管 |
| 补采账本 ledger、roll-state、ALERT、完成代码清单 | 运行态、持续增长、含代码清单 | 用户机运行目录，见 ops-templates/MANIFEST.md |
| 用户机运行原件与在跑副本（`b1-exec`、`/tmp/b1`、`/tmp/roll`）及未复制的 `s67-clear.sh` | 本机路径、运行态；`s67-clear.sh` 含 outbox 标识 | Git 中已有脱敏/改写留档（见上节），不替代本机原件。原件在 `<团队目录>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`（t1183 保全 14 文件，三方 sha256 一致；rollq.sh 原件 4222a9c4，`/tmp/b1`→`/tmp/roll` 替换后 = 运行版 69aefbfe，t1186 实测）。还原见 ops-templates/README.md §1。编排箱同名目录是另一文件系统，不能当恢复源 |
| 本机 ingest.py 补丁（+33/−1） | 运行树私有改动，未审 | 本机运行目录备份 ingest.py.local-12a4482c |
| 产品基线汇总 SQL | 读用户账户与持仓表 | 用户机 cli-queue/done/ 原件 |
| tmux 停点文件 STOP-1202-0506.*、cli-queue 队列本体 | 用户机运行态 | 正文已写入 03 §4–§5 |
| 团队规则原档、看板全文、会话转录 | 含成员/会话 ID | 现行条目已写入 06/03 |
| 麦蕊官网抓取页（约 19MB） | 公开页面，可重抓 | 以 api 编号查官网 |
| 截图 | 含界面个人信息 | 不入库 |

## 交付目标（摘要，详见 01 第二版）
- 交付 = 用户本机 `http://127.0.0.1:8080/` 上核过、能每天用：实时行情、市场概览、禁投冷静期、复盘，以及日线、名单、权息、复权补到最新。**合入 main 不算交付，同步到本机才算。**
- 数据自动补全：限流不得写成永久停采；盘后可补日线。
- 策略历史复跑是上线前的筛子，不是开发主线；过闸不等于启用。
- 2026-12-01 起：Grok 组只做麦蕊全市场日线补全和日报 108 项定稿，其余交 tmux 组（经组长窗格 ai.1），仍走隔离分支、经审核和 mergeq 合入。

## 仓外资料说明
云端工作区（团队目录 tasks/、reports/、status/、outbox/、board.md、rules/）不随仓库迁移。本目录已把接手必需的内容写成脱敏正文；凡仍只在仓外的，在各文件「缺项」节与上表「保留例外」列明内容、原因和恢复办法。

## 交付自证
自证时间：2026-12-02 约 06:40 北京（G-REVIEW-656 两项订正后重跑）；方法可复跑（脚本思路：抽取本目录全部 .md 中的链接，固定 SHA 链接逐条 `git cat-file -e <sha>:<path>`，相对链接逐条检查文件存在，PR 链接对 `gh api pulls` 的 open 列表核；另把文中 `#PR@sha` 与 gh 读取的 head 逐条比对）。

**链接**：文件 40（其中 md 18）；去重后固定 SHA 链接 39、相对链接 53、PR 链接 1，断链 0；不去重出现次数：固定 SHA 61（与 G-REVIEW-656 一致）、相对链接 76。方法：固定 SHA 逐条 `git cat-file -e`，相对路径逐条核存在。`#PR@sha` 写法与 gh 读到的 head 比对 22 处一致、0 处不符（#349@daefbbe7 为非 open PR 的历史引用，未比对）。

**各节齐全**（总管理员 t1178 六类 + t1179/t1181/t1183 追加）：
| 要求 | 位置 | 状态 |
|---|---|---|
| ① 产品功能、优先级、路线图、验收 | 01-product.md；product-baseline-quote-time.md | 齐 |
| ② 架构、数据源/许可/单位、补采与自动刷新、日报 108、读端、策略复跑 | 02-architecture-data.md §1–§8；mairui-api-audit-1201.md | 齐 |
| ③ 分工、未完单、PR/分支/SHA、依赖、未推工作、下一动作、待裁 | 03-work-status.md §1–§8 + 附录 A | 齐 |
| ④ 部署、迁移（含 #650 §4 取号）、发布/回滚、健康、故障、开收盘验收 | 04-deploy-ops.md §1–§7 | 齐 |
| ⑤ 唯一发送席、最新/在途/下一批、只读对账、去重、让渡停止、离线分工 | 05-ops-handoff.md §1–§9；ops-templates/ | 齐（运维 runbook/queries/coverage 原文已入库） |
| ⑥ 权限、CI/mergeq（merge-approved 流程、queued 规则）、现行决定、作废项（带出处） | 06-governance.md §1–§7 | 齐 |
| 逐岗位清点（已入 Git/已替代/尚缺） | inventory.md §0–§10 | 齐 |
| 三类只读命令（核批次、按 tag 聚合、查覆盖）+ 首段缺口 | ops-templates/01–04 *.sql | 齐，隔离库跑通 |
| 脚本位置、sha256、恢复来源、锁、账本、交割、续批与硬停区别 | ops-templates/README.md、MANIFEST.md、scripts/ | 齐（t1183 保全与恢复路径已写回） |
| 实发以已结算账本为准（不用 reserved−1） | 05 §5、ops-templates §4 | 齐 |
| 首段 13 个交易日与全历史目标分开 | 05 §2「首段与全历史目标」、02 §5 | 齐 |
| 按文件名找不到的原稿去向（baseline、quote-time、全量审计、#638） | inventory.md §11 | 齐，无失佚 |
| 云端独有未推实现保全 | #657、#658（WIP 草稿，禁止随交接合入） | 齐 |

**CI 红项性质**：
- #656 首版 77e40449：pull_request 事件的 gitleaks + secret_scan 通过；push 事件的全历史扫描失败，命中远端分支 strat/R4-units（#633）历史提交 7340bf2a、5a3cced4 的 `docs/strategies/readers4-field-units.md:20`（S1），**属历史扫描，非本 PR 新增内容**（两提交不在本分支祖先中）；修复见 #640。
- a76d506b：被后续推送取消（cancelled 9），无失败项。最新 head 的结果以 PR 页面为准；本目录每次推送前本地 `secret_scan staged` 阻断 0、`gitleaks protect --staged` 无泄漏。
