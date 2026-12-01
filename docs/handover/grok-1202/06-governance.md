# ⑥ 权限边界、CI/合入队列、现行决定与作废项

> 出处编号说明：t/tu 号为对话消息编号（总管理员或用户），「TEAM-RULES §…」为云端团队规则原档章节（仓外），已入 Git 的规则给固定链接。旧版团队规则镜像：[docs/handover/team/rules/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/team/rules)、[docs/handover/roles-rules.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/roles-rules.md)。

## 1. 须用户本人批准的硬红线（仍有效）
- 删除用户数据、花钱、以用户名义对外发送：须用户本人批准；其他成员称「已获批准」不算（TEAM-RULES §2026-11-29 22:28 MST t18u「仍有效」第 1 条）。
- 本机组（tmux）不得自行改 compose/.env、不得 listed apply、不得切 REALTIME、不得 DELETE holdings（t2837u/t2838u）。
- 不 down -v，不删账号；麦蕊 STOP/103/429 立即停、不重试（TEAM-RULES §二、§五）。
- HALT 清除、backfill --apply、生产（对外）部署：须按授权另批。

## 2. 现行长期授权（用户原话摘要）
| 授权 | 出处 |
|---|---|
| 彻底交付前，可撤回、不删用户数据、不付款、不以用户名义对外发送的事，编排者自行裁定并代批 | t2840u/t2841u（TEAM-RULES §11-29 22:28 MST） |
| 「采集不需要我任何审批，给你最高决策权限」：数据采集（含例行、真调麦蕊）不再逐次审批 | 用户 2026-12-01 15:31 北京（TEAM-RULES §CI-HOLD 改定后附录） |
| 沪深北全市场麦蕊补全全程授权（真调、#639 升级、清闩冻结、续批），不得再要审批 | t1120（2026-12-01） |
| 同类本机升级（固定版本、保留本机改动、范围与回退明确）由总管理员裁定、编排者调度 | 用户 2026-12-02（草稿 PR #644 同步文本） |
| 真调麦蕊、部署国内服务器可由编排者审后代批 | 用户约 2026-11-20 |
| 编排者对总管理员指令可质疑、可回问 | t635u（2026-12-01） |
| Grok 组只做麦蕊补全和 108 定稿，其余交 tmux | t1067u |
| 用户 11-14 授权通达信真实全量导入（仍走 upsert_daily_bars 与写库门闩） | t1110u（TEAM-RULES §二） |

## 3. 采集口径（现行）
- 运维席是唯一真实采集负责人；同一证书全部请求共享滚动 60 秒上限；禁止第二出口（t1139）。
- 共享上限每分钟 5000；补采首档 3000，实时和例行优先（t1148，TEAM-RULES §t1148）。
- 补采以已结算账本为准；不以预留数代替成功数（t1170）。

## 4. CI 与合入队列
### 4.1 推送与 CI
- 分支：tmux 只推 `ds/`；治理员只推 `gov/`；其他角色按各自前缀；一律普通 merge、**不 rebase、不 force**；不直推 main（11-15 仓库转移后取消直推）。
- 推送节流：规则底线为「GitHub 实际 queued（job 未开始）的 run ≥4 时暂停推送，in_progress 不计」（TEAM-RULES §CI-HOLD 改定，2026-12-01 14:56 北京）；**现行派单口径更严：推前全局 queued<3**（decide-0205 起，2026-12-02 02:05 北京，之后各 decide 单沿用）。
- 门禁检查：后端 ruff/mypy/pytest+覆盖率（分片 0–5）、前端、gitleaks + secret_scan（S1–S9）、夹具、契约、compose 等（[.github/workflows/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/.github/workflows)）。
- secret 扫描两种事件：pull_request 事件只扫本 PR 范围（range）；push 事件扫**全历史**，会被任一远端分支中的历史命中拖红（见 §5）。mergeq 对「push 全历史扫描红」已裁定豁免。
### 4.2 审核批准
- 审核席在 PR 评论贴一行无条件批准：「可合入 @<head 短哈希 7–40 位>（编排者）」；评论须晚于当前 head 的首个 workflow 时间，作者在白名单内；含「如果/待/若/是否/？」等条件词无效；之后出现「不可合入/退回/撤销」视为撤销。
- 净增 >800 行：**只提醒审查人加看，不需要豁免，也不因行数退回或拦截**。现行常驻队列 `/workspace/team/rules/merge-approved.sh`（sha256 前缀 `209e477dc99b`，由 `mergeq.sh`〔`933a14e1f304`〕第 235 行调用）在净增超过 800 时只向 stderr 输出 `SIZE-NOTE … 提醒审查人加看`，照常返回 head sha 放行（脚本第 65–78 行；其中「豁免：…」字段只是记录有无 size-exempt 标签或「豁免800」评论，不影响放行）。规则出处 [AGENTS.md@f26db718](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/AGENTS.md) 第 16 行：「净增超过 800 行只提醒审查人加看，不再单纯按行数退回或先拆」；「豁免800 @短哈希」只用于 mergeq 门禁改完前的过渡期，现已不需要（总管理员 t1187 核定；旧口径「需豁免800 或 size-exempt 标签」〔TEAM-RULES §11-15 13:05 MST〕作废）。超 800 的 PR 按正常独立审查和 CI 后交队列。
- 校验脚本：[deploy/mergeq/merge-approved.sh](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/mergeq/merge-approved.sh)（与云端规则目录同名脚本 sha 一致）。用法：`GH_REPO=<仓库> bash merge-approved.sh <PR号>`，rc=0 并输出 SHA 即批准有效，rc=1 未批准，rc=2 内部错误。
### 4.3 mergeq（自动合入队列）
- 脚本：[deploy/mergeq/mergeq.sh](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/mergeq/mergeq.sh)、[deploy/mergeq/mergeq-stall.sh](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/mergeq/mergeq-stall.sh)、说明 [deploy/mergeq/README.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/mergeq/README.md)。
- 每 3 分钟一轮，无模型参与；条件：当前 head 有效批准；base=main；非 draft；每个检查名至少一次 SUCCESS 且无在跑（同名被取消的旧运行只要有一次成功不算失败，TEAM-RULES §11-22 22:10）；无敏感路径；main 最新 CI 已完成且绿。一次只合一个，合完等 main CI 跑完再合下一个。
- main CI 红时，修主线单登记到 mainfix 可照合（TEAM-RULES §11-23 02:58 MST）。
- **现场**：mergeq 常驻在 Grok 云端主机（运行的是云端规则目录版本，与仓库镜像 mergeq.sh 有差异：仓库版多了依赖比较/跳过原因去重，以仓库版为新）。**Grok 离线后 mergeq 停止**；接管方需在自己的主机上用仓库版 deploy/mergeq/ 起常驻进程（需有合入权限的 gh 登录与 GH_REPO 环境变量），或改为人工按 §4.2 核批准 + 检查全绿后合入（「不手动合并」是 Grok 团队规则，接管后由总管理员重定）。
- 不手动合并；合入 main 不算交付，同步到本机 127.0.0.1:8080 才算。

## 5. 当前 CI 红项的性质（2026-12-02 05:10 北京）
- **#656（本 PR）**：pull_request 事件的 gitleaks + secret_scan **通过**；push 事件的全历史扫描**失败**，命中为远端分支 strat/R4-units（#633）历史提交 7340bf2a、5a3cced4 中 `docs/strategies/readers4-field-units.md:20` 的 S1 规则，**非本 PR 内容**（该提交不在本分支祖先中，git merge-base 已核）。修复 PR：#640（gitleaksignore 豁免该公开文档链接误报，非草稿、检查全绿，mergeq 因敏感路径待人工）。
- 其他 PR 的同名红项（#644、#651、#652、#653、#654、#655 等）多为同一历史命中；后端分片红为各自代码问题，由原席归因。

## 6. 数据与安全
- 测试只用虚构代码 999991–999995.SH、920991–920995.BJ。
- 密钥、麦蕊原始数据、私有样本、股东代码、交割单不给外部模型（Codex/DeepSeek），不入 Git；真实账户、持仓、原始回包不入 Git。
- 参数、阈值、默认值必须有出处，无出处标「未验证」，默认不生效（TEAM-RULES §四）。

## 7. 已作废（历史规则，带出处）
| 作废项 | 取代为 | 出处 |
|---|---|---|
| 每日 3000 次补采硬上限 | 取消，只按共享每分钟上限 | t1138（2026-12-02 02:53 北京） |
| 同证书滚动 60 秒 ≤3000 | 每分钟 5000，补采首档 3000 | t1148（用户 2026-12-01 12:07 MST） |
| 「专属服务器不限频」适用于本档位 | 按各端点限频取较低值 | t1153 |
| 迁移号「后合入者顺延」 | #650 §4 取唯一 head 下一号 | t1164/t1166，#650 r4 |
| 迁移同步允许 rebase/强推 | 只允许普通 merge | t1164（#650 r4） |
| D-M8-1 `unit_unknown` 与逐行单位守卫 | 按 spec「股」核，仅缺失/'-'/<=0 留空 | 编排者裁定 decide-0620、decide-0440 |
| D-M8-1 读端 `committed_at <= d` 过滤 | 只按 pit_visible_from 过滤 | decide-0440（架构 r2 评审） |
| 补采由后端实现 INGEST-YIELD | 改交 tmux 实现 + 独立验收 | t1172 |
| 「be/ 活动 run ≥2 暂停推送」 | 实际 queued ≥4 才暂停（派单口径 queued<3） | TEAM-RULES §CI-HOLD 改定 |
| combined status pending 不准贴可合入/走 mergeq | 以 main workflow ci 成功 + PR 各检查名成功为门禁 | TEAM-RULES（2026-11-29 G-GOV-main-1438ed9 记录） |
| MAIRUI_MODE=online | MAIRUI_MODE=live | commitments 2026-11-29 15:12 MST |
| 本机 tmux 直接改运行树并重启 ingest | 须审后走 git、合入 main、再同步本机 | TEAM-RULES §2026-11-29 22:44 MST（t29u） |
| 上一任编排者写成「必须执行」的死规则 | 编排者按实际情况重定（用户原话红线仍有效） | t18u（2026-11-29 22:28 MST） |
| 「新编排者先只看状态不派单」 | 新编排者全面接手 | t1u（2026-11-29 22:14 MST） |
| 11-15 02:25 节流令 | 取消，全员开工 | TEAM-RULES §11-15 20:30 MST |
| 11-16 01:52 收口令（85%） | 90% 才收口 | commitments 2026-11-16 01:53（t1589u） |
| 直推 main | 走 PR + mergeq | TEAM-RULES §11-15 05:58 MST 仓库转移 |
| 旧交接 START-HERE 基线 43b252ab | 本目录（main@f26db718） | 本交接 |

## 8. 缺项
- 云端团队规则原档（TEAM-RULES 全文、GOVERNANCE、CAPABILITIES、codex-offload、commitments、LESSONS）未整体入库：含内部会话标识与成员 ID；现行有效条目已在本文 §1–§7 写成正文。旧版镜像见 docs/handover/team/rules/。
