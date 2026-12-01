# 逐岗位云端独有材料清点（2026-12-02 约 05:15 北京）

状态标记：**已入 Git**（路径或 SHA）／**已替代**（被什么替代）／**尚缺**（原因与恢复办法）。
位置写法：「云端」= Grok 云端主机上的团队工作区（Grok 离线后不可达）；「本机」= 用户机团队工作区（WSL 挂载的 F 盘 workspace/team，下称 `<团队目录>`）。私有材料只给本机定位或恢复办法，不入库。

## 0. 跨岗位：队列、决定依据、接管位置
| 材料 | 状态 | 说明 |
|---|---|---|
| tmux 组长待办队列（cli-queue） | 已入 Git：正文在 [03-work-status.md §4–§5](03-work-status.md) | 待办：decide-0430（INGEST-YIELD-1202）、decide-0440（D-M8-1 r3）、I-B1-5 limit_source 裁定、READERS-4 回执待接续。队列文件本体在本机 `<团队目录>/cli-queue/`，回执在 `cli-queue/done/` |
| 任务单 tasks/（云端 607 个） | 已替代：现行单的目标/验收已写入 03 §5、02、05；历史单不再派 | 现行单：G-OPS-MAIRUI-FULLMKT-1201、G-DAILYREPORT-108-PLAN、A-MAIRUI-GAP-INTEGRATION-PLAN、G-DATA-AUTO-GAPFILL、G-STRAT-DATA-MATRIX、G-BE-READERS-4、G-BE-WATCHLIST-BACKFILL、G-BE-REPORT-WIRE-r7。历史版（11-10 前）见 [docs/handover/team/tasks/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/tasks) |
| 审核与合并队列 | 已入 Git：[06 §4](06-governance.md)（规则）、[03 §8](03-work-status.md)（现场）、[deploy/mergeq/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/mergeq) | mergeq 运行在云端，Grok 离线即停；接管办法见 06 §4.3 |
| 看板流水 board.md（云端，约 240KB） | 已替代：近期决定已写入 03/06；旧版镜像 [docs/handover/team/board.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/board.md) | 全文含成员 ID 与会话号，不入库 |
| 决定依据（编排者裁定、总管理员 t 号指令） | 已入 Git：[06 §2–§7](06-governance.md)、[03 §5](03-work-status.md) | 原始对话在 Grok 会话转录中，不入库 |
| 发给总管理员的回执（outbox/reply-orch-*） | 已替代：结论已在 03/05 | 发送通道为本机 Codex 会话，离线后不再使用 |
| 未推实现 | 已保全 | R4-EGRESS → #657；北交所入口 → #658（均 WIP 草稿，禁止随交接合入） |
| 本机运行树改动 ingest.py | 尚缺（本机私有补丁）| 运行树相对 main 只差 `src/backend/app/workers/ingest.py`（+33/−1，sha256 前缀 12a4482c）；原文件备份与 diff 在本机 `<团队目录>/runtime/sync83d5/`（ingest.py.local-79a587fc、ingest.local.diff）。恢复：每次同步保留该文件；要入 main 须另开 PR 审核 |
| 本机回退点 | 尚缺（本机定位）| 代码 394f8cda + 本机备份镜像 tag（名称见运维账本 SYNC-615 行） |
| 私有样本、证书、交割单 | 不入库（规则）| 由用户本人保管；名称与用途见 [docs/handover/private-prerequisites.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/private-prerequisites.md) |

## 1. 编排者
| 材料 | 状态 |
|---|---|
| 编排者记忆摘录（关键决定与授权） | 已入 Git：06 §2–§7、03 §5、README「交付目标」 |
| 团队规则原档 TEAM-RULES/GOVERNANCE/CAPABILITIES/commitments | 已替代：现行条目已写入 06；旧镜像 [docs/handover/team/rules/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/rules)。尚缺全文（含内部 ID） |
| 派单 decide-*（outbox，12-02 共 20 余份） | 已入 Git：仍有效的 0430、0440 正文在 03 §5；其余已执行完毕，已替代 |
| 状态文件 status/编排者.md | 已替代（本目录） |
| 例程（tmux 巡检、PR 合入叫醒） | 尚缺：运行在 Grok 云端，离线即停；接管方需自行巡检 03 列出的 PR 与队列 |

## 2. 架构师
| 材料 | 状态 |
|---|---|
| 麦蕊缺口接入方案 | 已入 Git：main@f26db718 `docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md`（#650） |
| 108 方案定稿 | 已入 Git：main@57adc02b `docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md`（#637） |
| READERS-4 写入链方案 | 已入 Git（PR）：#622@3e9db4ce（open，未合） |
| D-M8-1 评审 r1/r2、I-B1-5 裁定 | 已替代：结论写入 03 §5；原稿在云端 reports/G-REVIEW-D-M8-1*.md、G-REVIEW-I-B1-5-source.md |
| D-M8-1 r3 复审 | 已替代：结论（退回小改 R3-1/R3-2 与最小修法）写入 03 §5；原稿云端 reports/G-REVIEW-D-M8-1-r3.md |

## 3. 策略研究员
| 材料 | 状态 |
|---|---|
| 策略数据对照表 | 已入 Git（PR）：#638@562f4eab（草稿） |
| 四表字段单位核对 | 已入 Git（PR）：#633@d490cdd7、#634@621c5c5f（草稿） |
| S-01 研究 | 已入 Git（PR）：#627、#631（草稿） |
| feature_spec 编号更正 | 已入 Git（PR）：#651@0453f2dd |
| 108 §5 指标预热与涨跌停 15 条待证 | 已入 Git：108 方案 §5 |

## 4. 后端
| 材料 | 状态 |
|---|---|
| 后端交接单（12-02 00:16，全部转 tmux ai.1） | 已入 Git：本节下表为脱敏正文 |
| R4-EGRESS 实现 | 已入 Git（保全）：草稿 PR #657，分支 `preserve/r4-egress-63730de4`@63730de439f89eb7efef7f563a12ecd133f8f566（WIP，禁止随交接合入；未审、未 merge main） |
| 北交所 FULLMKT 入口 | 已入 Git（保全）：草稿 PR #658，分支 `preserve/bj-bf6dd9c8`@bf6dd9c88e0fba154251689f861dafd47a5faa9d（WIP，6 文件 +776/−3，Codex 产出未审完；待 3 项裁定；禁止随交接合入） |
| INGEST-YIELD-1202 | 已替代：t1172 改交 tmux，后端未改代码 |
后端交接表（脱敏）：
| 单 | 固定头 | 下一步 | 接手 |
|---|---|---|---|
| MIN-UNIT r6′ | 已推 ds/g-be-min-unit-r6p（#645） | 按架构 §14 当日最高 revision + 抓取截止；1m 量单位未验证 | tmux |
| WATCHLIST-BACKFILL | 未开工 | 在补采接线分支上普通 merge 后按单开工 | tmux |
| #623 REPORT-WIRE r7 | #646@b7ba603a | B1–B3 + 日盈亏接线 | tmux |
| PORTFOLIO-CERT | 未开工 | 持仓按来源与本人证书过滤 | tmux |
| #630 READERS-4 C | #630@aca999b7 | 三角色夹具 0 skip + 改号 0047（父 0046） | tmux |
| HALTCLR | 已合入（#639→394f8cda） | — | — |

## 5. 前端
| 材料 | 状态 |
|---|---|
| 日报展示时点/三态/缺口归并 | 已入 Git（PR）：#620@7b1c1185（草稿） |
| 分时均价按量单位换算 | 已入 Git（PR）：#619@0f8d9be9（草稿） |
| 状态文件（11-15 起流水） | 已替代：在途工作以 PR 为准 |

## 6. 测试
| 材料 | 状态 |
|---|---|
| 108 独立复算 | 已入 Git：108 方案 §6 |
| 分钟单位 A/B 端到端用例 | 已入 Git（PR）：#624@63cee039 |
| t788 15:00 下限自检 | 已入 Git（PR）：#614@b725ea64 |
| 状态文件（约 300KB 流水） | 已替代：无在途单 |

## 7. 运维（唯一发送席）
| 材料 | 状态 |
|---|---|
| 交班规则、批次、对账、让渡 | 已入 Git：[05-ops-handoff.md](05-ops-handoff.md) |
| 只读命令模板、脚本 sha256、位置、交割步骤 | 已入 Git：[ops-templates/](ops-templates/README.md) |
| 执行脚本（rollq/roll/mon/batch/common 等） | **已入 Git 为留档（含可写/发批脚本，不得当只读模板运行）**：[ops-templates/scripts/](ops-templates/scripts/OPS-README.md)，分类见入口 README「已入库脚本」。只读：01–04 SQL、ro-psql、batch-list.sql、cov/q/post/sqlcheck。可写已入库：batch.sh/roll.sh/mon.sh（与原件 sha256 相同，batch 含 `--apply` 与 `docker run --user 0:0`）；rollq/s615/common/load/bgroll* 为路径改写版。只由唯一发送席按 05 启动条件执行，`--apply` 前须核用户授权范围。用户机原件仍在仓外：`<团队目录>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`（t1183，14 文件，三方 sha256 一致；t1186 实测 rollq.sh 原件 `4222a9c4…bd13`，`/tmp/b1`→`/tmp/roll` 替换后精确等于运行版 `69aefbfe…5618`）；还原见 [ops-templates-t1183.md](ops-templates/ops-templates-t1183.md) |
| 补采账本 ledger.md | 尚缺（含运行细节，持续增长）：以本机文件为准；摘要在 05 §2 |
| 健康核对报告 FM1127-B1-health-t1170 | 已替代：要点写入 04 §5、05 |
| 同步报告 SYNC-615 | 已替代：步骤写入 04 §3 |
| 用户机实际运行副本 sha256 | 已入 Git：ops-templates/MANIFEST.md |
| FM1126-B1 批末 | 已入 Git：05 §2（结算/新增 500，沪 253 深 252 北 0） |
| 首段逐日最新覆盖 | 已入 Git：[ops-templates/coverage.md](ops-templates/coverage.md)（05:11 北京实测，11-30 待 B2 批末重查） |
| 同步守卫自检 | 已入 Git（PR）：#636@7105701f（草稿） |

## 8. 代码治理员
| 材料 | 状态 |
|---|---|
| t1113 长期授权文本 | 已入 Git（PR）：#644@8db178e5（草稿） |
| mergeq UNKNOWN 重查 | 已入 Git（PR）：#612@6da858e1（草稿） |
| gitleaksignore 豁免 #633 误报 | 已入 Git（PR）：#640@c85891fb（非草稿，检查全绿，待人工过敏感路径） |
| LESSONS 教训库 | 尚缺：云端规则目录原档，含 PR 证据链；需要时脱敏另提 |

## 9. 副编排
| 材料 | 状态 |
|---|---|
| 副编排交接（2026-11-29） | 已替代：其在飞单已由新编排者接手，结论在后续 PR/本目录 |

## 10. tmux 各窗格（本机 WSL）
| 窗格 | 在途 | Git 位置 | 未推/本机 |
|---|---|---|---|
| ai.0 | 共享限速器、北交所 I-B1-3 | #653@e2bee792（含 5baaa984） | I-B1-3 未见 PR |
| ai.1 组长 | 队列与派工（额度暂停中） | — | 队列见 §0；五席停点文件 cli-queue/done/STOP-1202-0506.*（用户机） |
| ai.2 | DOCSLUG、I-B1-4 | 未见 PR | DOCSLUG 未推 |
| ai.3 | I-B1-1 日历、D-M8-1 股本 | #652@f52c5854 | D-M8-1 r3 已交、退回小改待 r4；回执在本机 cli-queue/done/ |
| ai.4 | ALIGN、I-B1-5 | #655@748bb825 | I-B1-5 实现未见 PR |
| ai.5 | #648、I-B1-2、P-LIMITS | #648@e57ac7f0、#654@7b62cb3d、#649@22ff70a8 | — |
tmux 组的 worktree 在本机仓库 `.worktrees/` 下；恢复后由 ai.1 核对队列从断点续办（t1174）。

## 11. 单列缺项：按文件名在 main@f26db718 找不到的原稿（t1181）
查找范围：Grok 云端 `/workspace`（含 `/workspace/team` 全部子目录、各工作树）与 `/tmp`（`find -name`）；本地仓库 `git log --all -- '*baseline.md' '*quote-time.md' '*MAIRUI-API-FULL-AUDIT*'`、`git log --all --diff-filter=DR --name-status`（删除/改名，无命中）、`git log --all -S 'PW-D1-546-ACCEPT-RO'`（命中 2 个提交）、`git grep` origin/main。

| 文件 | 确切去向 | Git 固定引用 | 状态 |
|---|---|---|---|
| `baseline.md`（全名 PW-D1-546-ACCEPT-RO.baseline.md，11-30 产品基线，ai.0） | 从未单独入 Git。原件在用户机 `<团队目录>/cli-queue/done/`；云端副本 `reports/G-OPS-D1-doc-evidence-inputs/` 与工作树 `wt-ops-G-OPS-D1-doc-evidence/inputs/`（两份内容一致，6976 字节） | 结论入草稿 PR #548 `docs/D1-doc-handoff`@c8f6019481e9512fc0f7e0f08f4b2f4df98ac9b2 的 `docs/handover/START-HERE.md` 第 73–74 行（提交 eb00c66e）；#547@01df597b 已关闭未合 | 已入 Git（脱敏正文）：[product-baseline-quote-time.md](product-baseline-quote-time.md) §1 |
| `quote-time.md`（全名 PW-D1-546-ACCEPT-RO.quote-time.md，报价时点，ai.4） | 同上（577 字节，结论「实际报价时点未取得」）；附打码截图在云端 G-DATA-1128 目录，不入库 | #548@c8f60194 `docs/handover/START-HERE.md` 第 75 行 | 已入 Git（脱敏正文）：[product-baseline-quote-time.md](product-baseline-quote-time.md) §2 |
| `MAIRUI-API-FULL-AUDIT-1201.md`（麦蕊 246 接口全量审计，808 行） | 从未入 Git；云端 `reports/` 与 `outbox/` 两份一致。#650 方案第 9 行以云端路径引用它 | 结论被 main@f26db718 `docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md` 复核采用 | 已入 Git（脱敏全文）：[mairui-api-audit-1201.md](mairui-api-audit-1201.md)（删官网链接、证书占位、套餐日期） |
| 审计抓取页 `/workspace/mairui-audit/`（官网 8 个文档页 HTML 与解析结果 apis.json） | 仅云端 | — | 尚缺：官网公开页面，可重新抓取；#650 附录 A 的「chk_*.html#api-N」引用离线后不可打开，以官网同名 api 编号代替 |
| 策略四栏表（G-STRAT-DATA-MATRIX） | 草稿 PR | [#638](https://github.com/ashare-invest-lab/ashare-invest-assistant/pull/638) `strat/data-matrix`@562f4eaba2b9ccb4a356e2748c4c5a700e119aba | 已入 Git（草稿，未合） |
| 失佚 | 无：以上三份原稿均已找到 | — | — |
