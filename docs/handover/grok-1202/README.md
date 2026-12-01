# Grok 组交接入口（2026-12-02）

> 用途：Grok 组可能失去可用性前，把只存在于 Grok 云端工作区、工单和聊天里的项目规划、现行决定、在途断点和运维续跑方法脱敏存进 Git，供临时项目总管理员完全接手。
> 时间口径：北京时间（UTC+8）；丹佛 MST = 北京 − 15 小时。
> 固定基线：`main@f26db7183e178ae6b1353ad0c2f88fd2de8c1c06`（#650 合入，2026-12-02 03:55 北京）。
> 状态：**第一版**（草稿 PR，CI 待验证）。本目录只放审核过的项目文字；不含凭据、证书、账户、股东代码、持仓、成交、原始回包、原始日志或真实样本。

## 阅读顺序
1. 本文（入口与六类索引）。
2. [03-work-status.md](03-work-status.md)：分工、未完单、PR/分支/SHA、依赖顺序、在途断点、待裁项、下一动作。
3. [05-ops-handoff.md](05-ops-handoff.md)：运维交班——唯一发送席、最新批/在途/下一批、只读对账、去重、让渡和停止、离线后谁能做哪一步。
4. [06-governance.md](06-governance.md)：权限边界、现行决定和授权（第一版为摘要）。
5. 旧交接手册仍有效作历史依据：[../README.md](../README.md)、[../START-HERE.md](../START-HERE.md)（其基线为 2026-11-10，已过时，以本目录为准）。

## 六类索引
| 类 | 本目录文件 | 状态 | 已入 Git 的权威依据（固定 SHA） |
|---|---|---|---|
| ① 产品功能、优先级、路线图、验收 | 01-product.md | **尚缺（第二版补）**；本文「交付目标」节先给摘要 | [docs/plan.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan.md)、[docs/plan-next.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan-next.md) |
| ② 架构、数据源/许可/单位、全市场补采与自动刷新、日报 108、读端、策略历史复跑 | 02-architecture-data.md | **尚缺（第二版补）**；关键裁定已写入 03 和 06 | [docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md)（#650）、[docs/strategies/feature_spec.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/strategies/feature_spec.md)、[docs/contracts/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/contracts) |
| ③ 分工、未完单、PR/分支/SHA、依赖、未推工作、下一动作、待裁 | [03-work-status.md](03-work-status.md) | 第一版已写 | 见文内 PR 表 |
| ④ 正式部署、迁移、发布/回滚、健康检查、故障、开收盘验收 | 04-deploy-ops.md | **尚缺（第二版补）**；本次同步与健康要点已写入 05 | [docs/handover/local-operations.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/local-operations.md)、[docs/runbook/](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/runbook) |
| ⑤ 运维交班 | [05-ops-handoff.md](05-ops-handoff.md) | 第一版已写 | — |
| ⑥ 权限边界、CI/mergeq、现行决定、作废项 | [06-governance.md](06-governance.md) | 第一版为摘要；CI/mergeq 细则与作废项清单第二版补 | [docs/handover/roles-rules.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/roles-rules.md) |
| 逐岗位云端材料清点 | inventory.md | **尚缺（第二版补）** | — |

## 交付目标（摘要，详见 01 第二版）
- 交付 = 用户本机 `http://127.0.0.1:8080/` 上核过、能每天用：实时行情、市场概览、禁投冷静期、复盘，以及日线、名单、权息、复权补到最新。**合入 main 不算交付，同步到本机才算。**
- 数据自动补全：限流不得写成永久停采；盘后可补日线。
- 策略历史复跑是上线前的筛子，不是开发主线；过闸不等于启用。
- 2026-12-01 起：Grok 组只做麦蕊全市场日线补全和日报 108 项定稿，其余交 tmux 组（经组长窗格 ai.1），仍走隔离分支、经审核和 mergeq 合入。

## 仓外资料说明
云端工作区（团队目录 tasks/、reports/、status/、outbox/、board.md、rules/）不随仓库迁移。本目录已把接手必需的内容写成脱敏正文；凡仍只在仓外的，在各文件「缺项」节列明内容、原因和替代办法。
