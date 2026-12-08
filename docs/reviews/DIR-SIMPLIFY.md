# DIR-SIMPLIFY：tools/tmux-ai 与 cli-queue 临时脚本盘点

服务主线：防屎山（DIRECTION 第六节第 6 条）。
执行人：ai.5（组长自领）｜日期：2026-12-08（丹佛）｜分支：cli/DIR-SIMPLIFY（基线 origin/main 07c44512）
本单只出清单：不删、不改、不移动、不改权限。以下「退役」「合并」都是建议，未执行。

## 0. 结论

**两套闲置/看门机制同时在跑，是当前最实的重复**：`cli-queue/idle-watch.sh`（PID 29012，01:59 起，tmux 窗口 2 `idlewatch`）与 `tools/tmux-ai/watchdog-loop.sh`（PID 82618，11-28 起，tmux 会话 `wd`）都在运行，职责重叠；`decide-AI5-WATCHDOG-MCODE-0205.md` 已写明「看门脚本与 idle-watch 重复，待合并或退役，不打补丁」。其余问题主要是**一次性脚本堆积**：`cli-queue` 顶层 185 个 `.sh` 里绝大多数是 12-07 至 12-08 凌晨的一次性派单、抓帧、重启脚本，其中若干个能重启会话、重建窗格、清 HALT 或绕过送达判据直发键入。

## 1. 盘点范围与计数（实测）

| 位置 | 数量 | 说明 |
|---|---|---|
| `cli-queue/*.sh`（顶层） | 185 | 含 `orch-*.sh` 119（其中 `orch-t22*.sh` 48）、`_rs-*.sh` 23、`_peek*.sh` 13、`peek*.sh` 4、`send-*.sh` 6、下划线开头共 41 |
| `cli-queue/tmp-tb01/*.sh` | 13 | 派单封装、补丁副本与测试脚本 |
| `tools/tmux-ai/` | 23 项 | 14 个 `.sh`、3 个 `.ps1`、1 个 `.py`、3 个 `.md`、1 个 `.log`、1 个目录（`receipt-mtime-1205` 是目录，不是脚本） |

## 2. 保留（现役或必需）

| 项 | 理由 |
|---|---|
| `cli-queue/tmux-send.sh` | 现役派单脚本（SHA 9be5ecfa...），协议与回执都引用它；不替换 |
| `cli-queue/tmux-send.sh.bak-1207` | 12-07 替换时的回滚备份 |
| `tools/tmux-ai/watchdog.sh`、`watchdog-loop.sh`、`watchdog-install.ps1`、`watchdog-tick.ps1` | 现役看门；`PANE-PROTOCOL.md` 记录本机任务计划「AI-Tmux-Watchdog」每 5 分钟跑 `watchdog.sh`，`watchdog-loop.sh` 在 tmux 会话 `wd` 常驻 |
| `tools/tmux-ai/send.sh` | 协议写明的备用回执通道（`send.sh 5 <回执文件>`）。**注意名字映射已过时**：脚本把 `gap-ui`→4、`gap-data`→5，而当前 `ai:0.4` 是 codex（ai.4）、`ai:0.5` 是 mcode（ai.5）。按索引 5 仍能发到组长，名字参数 4/5 不可再用 |
| `tools/tmux-ai/patrol.sh`、`capture.sh`、`env.sh`、`ids.sh`、`status.sh` | 只读巡检与基础工具，被协议或看门引用 |
| `cli-queue/tmp-tb01/lead-dispatch.sh` | 组长派单封装（调现役 `tmux-send.sh` 并前后抓帧），当前在用 |
| `cli-queue/tmp-tb01/tmux-send.r-next.sh`、`AI5-SEND-PATCH-rnext.patch`、`run-tests-rnext.sh` | 发送补丁副本与它的回归脚本，等复审与是否替换现役的决定 |
| `cli-queue/mairui-audit-inv-1208.sh`、`-inv2-`、`-inv3-` | 04:19 至 04:21 刚建，ai.2 做 DIR-MAIRUI-LIMITS 正在用，**不要动** |
| `cli-queue/_install-gate.sh`、`_install-gate2.sh` | UTF-8 钩子安装器，已生效（`hooks.json` 已存在时脚本会自行停止）；保留但不要重复运行 |
| `cli-queue/tb09-clear.sh`、`tb09-pre.sh` | TB-09 清闩的执行脚本与前置查看，属审计证据；建议归档但不要删 |

## 3. 合并（重叠）

| 重叠 | 证据 | 建议 |
|---|---|---|
| `cli-queue/idle-watch.sh` 与 `tools/tmux-ai/watchdog.sh` | 两个进程都在跑（PID 29012 / 82618）；`notice-NEXT-STEP-1207.md` 记 idle-watch 常驻窗口 2、12-08 起报警改投组长；`decide-AI5-WATCHDOG-MCODE-0205.md` 已判重复 | 二选一：把闲置报警并入 `watchdog.sh` 后停 `idle-watch.sh`，或保留 idle-watch、把看门里的闲置逻辑去掉。合并前先停掉其中一个的告警投递，避免双份提醒 |
| `watchdog.sh` 的两处已知错指向 | `decide-AI5-WATCHDOG-MCODE-0205.md` 记：第 92 行 `role_prog` 把 ai.5 按 codex 解析；第 173 行新回执判断读 `memory/ai1-claude.md`（旧组长 ai.1） | 合并时一并改成当前席位与当班组长 memory |
| `tmp-tb01` 里的发送脚本副本 | `tmux-send.orig.sh`、`tmux-send.orig-logpath.sh`、`tmux-send.patched.sh`、`tmux-send.r-next.sh` 四份；测试脚本 `run-tests.sh`、`run-tests-rnext.sh`、`run-tests-rnext-oldref.sh` 三份 | 只留 `r-next` 一份副本和 `run-tests-rnext.sh`，其余归档 |

## 4. 退役候选（按家族，附理由）

| 家族 | 数量 | 理由 |
|---|---|---|
| `orch-t22*.sh`、`orch-t22r2-*.sh` | 48 | 12-08 01:53 至 02:12 的单次编排操作（查看、编辑、重启尝试），已执行完 |
| `orch-*-0200.sh`、`orch-*-014x.sh`、`orch-*-003x.sh`、`orch-peek-0411*.sh`、`orch-verify-003*.sh`、`orch-pulse-*.sh`、`orch-idle-0237*.sh` 等 | 约 60 | 12-08 凌晨的一次性查看与派单脚本 |
| `_rs-*.sh` | 23 | 12-07 会话重建/重启/检查的一次性脚本 |
| `_peek*.sh`、`peek*.sh` | 17 | 一次性抓帧 |
| `send-*.sh` | 6 | 一次性发送；其中 `send-1650.sh` 与 `ai5-send.sh` 直接 `tmux send-keys -l` 加 Enter，绕过 `tmux-send.sh` 的送达判据，属危险写法 |
| `mon-0707.sh`、`mon2-0707.sh`、`nudge-0707.sh`、`nudge-chk.sh`、`check-bl05i.sh`、`ai5-mcode-start.sh`、`mcode-probe.sh`、`_bridge-probe.sh`、`_mem-probe.sh`、`_enter-ai2.sh` 等 | 十余 | 12-07 及更早的一次性监控、探测与启动辅助 |

## 5. 危险类（先复核再归档，不要直接删）

以下脚本按名字与开头内容会改动运行状态，误运行有实际代价：

- 会话/窗格重启与重建：`_rs-restart-00-1207.sh`、`_rs-restart-01-1207.sh`、`_rs-restart-01b-1207.sh`、`_rs-restart-02-1207.sh`、`_rs-restart-02b-1207.sh`、`_rs-restart-idle-1207.sh`、`_rs-recreate-00-1207.sh`、`orch-t22-restart.sh`。
- 清闩：`tb09-clear.sh`（开头即写明「TB-09 root 清闩」，日志进 `done/TB-09-ROOT-CLEAR-1208.log`）。
- 绕过送达判据直发键入：`ai5-send.sh`、`send-1650.sh`。
- 批量派单：`orch-dispatch-0030.sh`、`orch-dispatch-0145.sh`、`orch-lead-0110.sh`（一次向多席发消息）。

## 6. 待确认（本单不下结论）

`tools/tmux-ai` 里的 `setup.sh`、`start3.sh`、`start-gap-codex.sh`、`oc-up.sh`、`probe-oc.sh`、`open-view.ps1`、`_inspect.py`、`patrol.sh.bak-1234`：没有找到当前引用证据，但也没有证据表明已失效，**不判退役**，需逐个确认后再定。`patrol.sh.bak-1234` 明显是备份，可归档。

## 7. 建议的最小动作（未执行）

1) 先定闲置报警二选一，停掉其中一个的告警投递；
2) 把第 4 节的一次性脚本整体移到 `cli-queue/archive/2026-12-08/` 并去掉执行位，保留文件以便追溯；第 5 节危险类先逐个复核再归档；
3) 修 `tools/tmux-ai/send.sh` 的名字映射（4/5 已过时），或在协议里改成只写索引；
4) `tmp-tb01` 只留 `r-next` 副本与对应测试脚本。

## 8. 未验证项

- 没有逐个打开 185 个脚本核对内容，家族归类依据是文件名、修改时间与抽样开头；归档前应逐个复核。
- Windows 任务计划「AI-Tmux-Watchdog」是否与 `watchdog-loop.sh` 同时触发，未从 Windows 侧核实；本报告只确认两个 shell 进程都在跑。
- 没有检查 `runtime/` 与 `real/` 目录下的产物数量与引用。
## 9. 落地记录（2026-12-08 04:33 MST）

依据：编排者裁定 12-08 04:30 第 3 条（origin/orch/tmux-direction@c890f704）。本节只记录落地，第 2 至 6 节的清单结论未改。

- 停 watchdog-loop：`tmux kill-session -t wd`，PID 82618 已退出；`idle-watch.sh`（PID 29012）保留。核实 Windows 任务计划里没有 AI-Tmux-Watchdog（只有 HuayinMetaWatchdog，Disabled），所以 `watchdog.sh` 此前只由该 loop 触发，停后不再运行。
- 归档 9 个无活引用的危险脚本到 `cli-queue/attic/`，并写 `attic/README.md`；未删除、未改内容：`_rs-restart-00-1207.sh`、`_rs-restart-01-1207.sh`、`_rs-restart-01b-1207.sh`、`_rs-restart-02-1207.sh`、`_rs-restart-02b-1207.sh`、`orch-t22-restart.sh`、`_rs-recreate-00-1207.sh`、`ai5-send.sh`、`send-1650.sh`。
- 留在原处并已列出：`_rs-restart-idle-1207.sh`（被 `cli-queue/orch-t22-m.sh` 第 6 行引用）、`tb09-clear.sh`（被 `cli-queue/mairui-audit-inv3-1208.sh` 第 7 行引用，ai.2 正在用，且是 TB-09 清闩的审计证据）。
- 影响：`runtime/watchdog.log` 的 5 分钟心跳（含各席状态与 pending/lead_bad）停止产生；闲置报警由 `idle-watch.sh` 承担。`watchdog.sh` 已知的两处错指向（第 92 行 role_prog、第 173 行旧组长 memory）随停用一并消失，将来若恢复需先修。
- 落地回执：`cli-queue/done/DIR-SIMPLIFY-LAND.result.md`。

