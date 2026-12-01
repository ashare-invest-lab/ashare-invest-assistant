> 入库说明（编排者）：本文为运维席 HANDOVER-OPS-1202 说明原文（05:20 版），随模板入库；原文同目录链接已按 Git 位置改指 `../`（runbook、queries、coverage、MANIFEST、ops-templates-t1183 在上一级 ops-templates/），文中「templates/」即本目录 scripts/。用户机盘符路径以 `<团队目录>` 代替。

# 全市场麦蕊日线补采交接（HANDOVER-OPS-1202）

让滚动补采在 Grok 不在线时也能由接手席按同一出口、同一账本续跑。本目录只含说明与脱敏模板，**不改原脚本、不推 PR、不入队、不外呼**。

版本（本机实测，北京 2026-12-02）：仓库 HEAD `f26db718` + 本机 `ingest.py` sha8 `12a4482c`。完整哈希与脚本 sha256 见 [MANIFEST.md](../MANIFEST.md)。

## 接手先看

1. 唯一发送席是用户机 WSL 上的**一个** `rollq` 进程（`flock` 持 `roll.lock`），经 ingest 容器的 `single_egress` 顾问锁出网。禁止第二出口。
2. 实发数一律以已结算账本 `sum(stats.settled)`（按 tag 汇总）为准，**不要用 reserved−1**。在途批会出现 reserved 递增而 settled=0，属批末落库设计。
3. 网络错误（非 103/429）由系统按同一 tag 自动续跑；103/429、错误率>5%、截断、告警 11–17 为硬停。详见 [runbook.md](../runbook.md)。
4. 只读核对命令见 [queries.md](../queries.md)；首段 13 个交易日覆盖见 [coverage.md](../coverage.md)。
5. 交割步骤（停滚动进程 → 核在途为零 → 移交锁与状态 → 接手方重启）见 runbook「唯一发送席交割」。**本单未执行交割停批。**
6. `/tmp` 丢失时从用户机 用户机 `b1-exec` 恢复，不要假定编排箱工作区副本可用。见 [ops-templates-t1183.md](../ops-templates-t1183.md)。

## 环境变量（模板必设，勿写入个人用户路径或许可明文）

| 变量 | 含义 |
|---|---|
| `AIA_ROOT` / `SYNC_LIVE` | 本机 live worktree 根目录 |
| `TEAM_RUNTIME` / `SYNC_RUNTIME` | 团队 runtime 目录（账本锁、roll-state、stack-busy 所在树） |
| `TEAM_REPORTS` | 团队 reports 目录（rollq 自动写 ledger） |
| `OBS` | 脚本暂存目录（`b1/` 源、`ledger-auto.md` 镜像） |
| `SYNC_BASE` / `SYNC_TARGET` | 同步回退点 / 目标 HEAD（完整值见 MANIFEST） |
| `SYNC_DIRTY_SHA` | 本机保留的 `ingest.py` sha256（完整值见 MANIFEST） |
| `MAIRUI_LICENCE` | 麦蕊许可，仅由运行环境注入，禁止写入本目录任何文件 |
| `B1_DIR` | 部署目录，默认 `/tmp/b1`（`load.sh` 会重建此目录） |
| `ROLL_DIR` | 在跑副本，默认 `/tmp/roll`（与 B1_DIR 分离，避免 load 清掉在跑脚本） |

数据库用户与库名取容器环境 `POSTGRES_USER` / `POSTGRES_DB`，不要写进脚本。

## 脚本怎么用

- 从本目录 `templates/` 填好环境变量后，同步到 `${OBS}/b1/`，再 `bash load.sh …` 落到 `${B1_DIR}`。
- 滚动进程用 `bgrollq.sh` 启动：拷到 `/tmp/roll` 并改写路径，持 `flock`；已有进程则退出。**不要用 `bgroll.sh`（会覆盖 `roll-prev.txt`）。**
- `load.sh` 会删除并重建 `B1_DIR`，不得对正在被执行的目录使用。
- **用户机持久恢复源**（t1183 起）：`<团队目录>\reports\G-OPS-MAIRUI-FULLMKT-1201-work\b1-exec\`（WSL `<团队目录WSL>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`）。由当时 WSL `/tmp/b1` 只拷不改写入，两端 sha256 已核。`/tmp` 丢失时从此恢复，步骤见 [ops-templates-t1183.md](../ops-templates-t1183.md)。
- 运行时：`/tmp/b1` 为部署目录；`/tmp/roll` 为在跑副本（`rollq.sh`/`batch.sh` 仅路径改写，哈希不同）。编排箱工作区 `reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/` 是另一文件系统，**不能**当作用户机恢复源。见 MANIFEST 与 t1183 文档。

## 已有验证

- se1 抽核（SYNC-615，北京 2026-12-02 04:31）：`reports/G-OPS-SYNC-615.md`、`reports/FM1127-B1-health-t1170.md`「## t1172」③。结论：UUID/密钥/证书/用户标识 0，仅脱敏代码回显；se1 文件 sha8 `2b8812c7`（本机=容器）。本单未再跑 se1（避免误外呼）。
- 7 项告警：`templates/tests/mon-selftest.sh` 伪造输入 30/30 通过（见 health 报告「## t1175 接续」②）。真实故障注入未做，标「逻辑已验证，实战未验证」。
- 模板脱敏扫描：见 [templates/SCAN.md](SCAN.md)。

## 本单约束与工具

只写本目录与工作区 ledger 一行。用户机只做 sha256sum / ls / 只读 SELECT。未改原脚本、未停滚动批、未重启服务、未入队、未外呼。未用 Codex（无新代码需审）；未用 DS（无公开提交清单，且禁区资料不外发）。
