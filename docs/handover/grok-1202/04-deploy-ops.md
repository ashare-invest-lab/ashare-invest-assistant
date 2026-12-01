# ④ 正式部署、数据库迁移、发布与回滚、健康检查、故障处理、开收盘验收

> 固定基线 main@f26db718。已有 runbook 给固定链接；本机现行做法（仅在云端报告中）写成正文。

## 1. 部署形态与现行版本
- 「正式部署」目前 = **用户本机**（Windows + WSL + Docker Compose），对外服务器部署未做。
- 本机运行树：b556e62c → 8e99f0d6 → 94af77b3（#639，main@394f8cda）→ **f26db718**（SYNC-615，2026-12-02 04:30 北京）；保留本机 ingest.py 一处改动（未入 main，见 inventory 运维行）。
- 本机数据库迁移头：随 f26db718 = **0046**（`0046_halt_clear_maint_entry.py`，down_revision 0043）。SYNC-615 无新迁移。
- Runbook（已入 Git）：
  - 本机启动 [docs/runbook/windows-local.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/runbook/windows-local.md)、[docs/handover/local-operations.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/handover/local-operations.md)
  - 收口部署 [deploy/runbooks/wrapup-deploy.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/wrapup-deploy.md)
  - 里程碑同步与回滚 [deploy/runbooks/milestone-sync.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/milestone-sync.md)
  - 数据库、备份恢复 [deploy/runbooks/database.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/database.md)
  - 采集停闩 [deploy/runbooks/ingest-halt.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/ingest-halt.md)
  - 盘中健康 [deploy/runbooks/intraday-health.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/intraday-health.md)、实时 [deploy/runbooks/intraday-quotes.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/intraday-quotes.md)
  - 主数据 [deploy/runbooks/master-data.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/master-data.md)、网络 [deploy/runbooks/networks.md](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/deploy/runbooks/networks.md)

## 2. 数据库迁移与取号（#650 §4）
- 规则（[docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md §4 与修订记录 r3/r4](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/f26db7183e178ae6b1353ad0c2f88fd2de8c1c06/docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md)）：
  1. 迁移 PR 合入前，先**普通 merge** 最新 main（禁止 rebase、强推）；
  2. 取 main 上**唯一 head** 的下一号作为本迁移号，down_revision 指向该 head；
  3. 禁止多 head，禁止 merge revision；
  4. 按真实合入先后重核父版本与号；顺序变化时同步下游，并重验升级与降级。
- 当前工作号：#630=0047（←0046）、#539 候选含 0048、#653=0049、#652=0050、#654=0051（工作号，以合入先后为准重排）。#650 中残留的 0044 写法按 t1162 回填。
- 迁移须先在隔离库跑「旧库→head」升级两遍 + 降级验证 + 角色校验脚本（deploy/db/roles/verify-roles.sh），再上本机。

## 3. 发布（本机同步）步骤（SYNC-615 实际做法，脱敏）
1. 前置：目标 SHA 已经审核、经 mergeq 合入 main，main CI 绿；总管理员裁定（同类升级长期授权，见 06）。
2. 选空档：补采批已结算（settled==reserved==inserted）且下一批未开始；**重启前只读确认在途批 = 0**。
3. 记录旧状态：运行树 HEAD、本机改动文件的 sha256、各服务镜像，打备份镜像 tag；迁移有变化时先按 database.md 做逻辑备份并验证可恢复。
4. 运行树 `git checkout --detach <目标SHA>`，保留本机改动；核「git 内容 == 工作树」只差已登记的本机改动。
5. 有迁移时执行 alembic upgrade head；无迁移跳过。
6. 重启五服务 api→worker→beat→signal-rt→ingest（今后尽量用一条 compose 命令同时重启）；**禁止 down -v**、不改 compose/.env。
7. 冒烟：五服务 healthy；ingest 存活文件龄 <45 秒；抽核日志无 UUID/密钥/证书/用户标识；目标页面实读。
8. 记录：新 HEAD、文件 sha8、各日覆盖，写进运维账本并回报。

## 4. 回滚
- 代码回滚：运行树 checkout 回上一 SHA（本次为 394f8cda）+ 备份镜像 tag，重启五服务。
- 有迁移时：仅在已演练证明可降级时 `alembic downgrade <上一头>`；否则走备份恢复（db-restore.sh 恢复到新库，不覆盖主库）。见 milestone-sync.md §5。
- 回滚前同样确认在途批 = 0。

## 5. 健康检查
| 项 | 正常 | 说明 |
|---|---|---|
| 容器 health | 五服务 healthy | ingest 健康阈值：存活文件 3×15=45 秒 |
| ingest 存活文件 | 龄 <45 秒 | 补采批在跑时会超时（已知缺陷），批末恢复；**不要重启** |
| Redis ingest 心跳 | 有 key，TTL 600 秒 | 批内不续，批末恢复 |
| 实时行情 | 交易时段每 15 秒一次 tick | 非交易时段记「跳过：交易时段为 pre_open」属正常 |
| 例行日线 | 每交易日约 17:15 北京建批并完成 | 17:50 后仍无 = 例行错过，告警 |
| 补采账本 | 批末 settled==reserved、inserted+suspended==settled、missing=0 | 见 05 §5 |

## 6. 开盘与收盘验收
- **开盘（09:25 前）**：无补采批在途（守卫保证）；五服务 healthy；09:30 后实时行情按 15 秒刷新，本机终端/行情页价格日期为当日。
- **午间**：11:35–12:55 可插补采批（守卫）；12:55 前须结束。
- **收盘后**：15:05 后可补采；17:00–17:50 禁区留给例行；17:15 例行日线建批并完成；当日日线入库数、`/market` 覆盖、个股收盘 is_final=true 抽验；日报（约 17:30 起）生成并核缺口条数。
- 每次验收报：时间（北京）、HEAD、数字及出处（账本/SQL/页面）。

## 7. 故障处理
| 现象 | 处置 |
|---|---|
| 麦蕊 STOP / 103 / 429 | 立即停，不重试；记录下一可用窗口；报编排者/总管理员 |
| 补采批网络错误 | 系统 60 秒后同 tag 自动续跑（≤3 次），等续跑完成再复核；见 05 §6 |
| ingest 进程退出 / 无进展 | 告警停滚动，原运维核处，不盲目重跑 |
| HALT 闩 | **不得自行清除**；halt_clear 须授权，见 ingest-halt.md |
| 例行日线失败 | 只读核原单状态；跨日例行不能用 listed 去领；恢复路径由编排者另裁 |
| 同步后服务不健康 | 按 §4 回滚 |

## 8. 缺项
- 本机实际备份目录、运行树路径、镜像 tag 名：属本机私有定位，不入库；由运维账本记录。
- 对外服务器部署方案：未做。
