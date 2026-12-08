# DIR-P0-C-READONLY｜绕过 ingest 单出口直连麦蕊的入口清单

- 作者：ai.3；依据：编排者 2026-12-08 06:52 裁定第 2 条（origin/orch/tmux-direction@cb142682）。
- 方法：只读搜索与静态核对；仓库内 `src`、`scripts`、`deploy`、`docs`、`tests`，团队工作区 `runtime`、`probes`、`cli-queue`、`outbox`，以及容器内只读列目录/脚本；未运行任何会发请求的脚本。
- 边界：未调麦蕊、未发起厂商请求、未读证书/密钥内容（只记录路径与存在性）、未写库、未动 HALT/运行树、未重启服务、未跑 compose/CLI/SQL。本文不含真实证券代码、持仓、价格、连接串或证书内容。

## 结论

- 共归并出 **7 类直接入口**。它们都没有经过 `app.ingest` 的 `single_egress` 租约或 `EgressDenied` 门禁，也不走正式 `fetcher`；均为 `http.client`、`requests` 或 `urllib` 直接打 `api.mairuiapi.com`。
- **当前未发现任何 cron、systemd timer、Windows 计划任务、容器 entrypoint 或常驻进程在定时运行这些入口**；`monitor-timer.log` 记录的是 AI 巡检心跳，不是麦蕊采集任务。Windows 计划任务只有与本审计无关的禁用/系统任务。
- **近 7 天未发现成功厂商请求**：D2C 最近证据是 2026-11-29；TB140/T-B144/T-B146c/T-B203 证据分别是 11-14、11-14、11-21；T003 探针最近结果早于 11-09；`snap_once.py` 在 **2026-12-08 04:53** 有一次人工执行，但因容器无 `MAIRUI_LICENCE` 在发请求前退出（`NO_LICENCE_ENV`），发送数为 0，未重试。
- 当前最大风险是 **G-DATA-D2C**（最近一次真实 GET）和 **snap_once.py**（新近创建、直接读取环境证书）；历史 TB140 系列和 T-B203 是遗留一次性代码，虽无定时器，仍应退役或隔离。

## 入口清单

> “最后修改”对仓库文件用 `git log -1` 的提交时间；团队工作区文件用文件 mtime。所有 `D2C`/TB140/T-B 脚本的证书来源只按代码记录，未读取值。

| # | 路径（含全部位置） | 最后修改 | 谁调用 | 定时/例程 | 近 7 天痕迹 | 是否绕过单出口 | 建议 |
|---|---|---|---|---|---|---|---|
| 1 | `/mnt/f/workspace/team/runtime/G-DATA-D2C/d2c_history_once.py`；`d2c_run.ps1`；`d2c_unseal.py` | 2026-11-29 01:19–01:23 MST | `d2c_run.ps1` 人工从 Windows 启动；`d2c_unseal.py` 仅解封当前 active grant 到临时文件；无父调度器 | 无 | `LIVE_GET_SENT` 11-29 01:23；`response-redacted.json`、`summary.json` 11-29；近 7 天无 | **是**：`http.client.HTTPSConnection` 直连；Windows 绑定固定本地地址；无 `single_egress`/`EgressDenied`；`d2c_unseal` 使用正式 grant 但不经过出口租约 | **退役**；保留脱敏证据；如确需快照，改走正式读口/`market.quotes_snapshot` |
| 2 | `/mnt/f/workspace/team/cli-queue/tmp-tb01/snap_once.py` | 2026-12-08 04:48 MST | 2026-12-08 04:53 人工在 `aia-local-ingest-1` 容器内执行一次；无父调度器 | 无 | **有 7 天内一次零发送执行**：`RESULT=NO_LICENCE_ENV`，未发请求、未重试；无 `/tmp/snap-raw.json` 或成功输出 | **是**：`urllib.request.urlopen` 直接打全市场快照；从 `MAIRUI_LICENCE` 环境读证书，无 `single_egress`/`EgressDenied` | **退役/删除**；不要作为正式快照入口；改走已有快照表或正式 fetcher |
| 3 | `src/backend/probes/common.py`；`_helpers.py`；`run_all.py`；`p01_realtime.py`–`p13_analyze.py`；另见下方 `pane-wt` 同族副本 | 2026-11-01–2026-11-09（`p13` 11-07；各提交不同） | 人工运行 `python3 run_all.py [pXX]`；没有外层调度 | 无 | `probes/results` 无近期结果文件；主共享树最近结果早于 11-10；7 天内无运行记录 | **是**：`common.call` 用 `requests.Session.request` 直连 `api.mairuiapi.com`；证书仅从 `MAIRUI_LICENCE` 环境读；不使用 `app.ingest.single_egress` | **保留为离线能力验证**，但移出生产镜像/强制 `--dry-run`；任何真实调用须改经正式 egress |
| 4 | `src/backend/probes/tb140_history_backfill.py`；`tb140_history_supervisor.py`；`tb140_daily_bars.py`；另见下方 `pane-wt` 同族副本；T-B144 备份 `/mnt/f/workspace/team/runtime/T-B144-backup/{run3.sh,run6.sh,tb140_history_backfill.py,tb140_history_supervisor.py}`（同族不同版本） | 仓库 2026-11-15 11:35；T-B144 备份 11-14 15:55 | 人工 shell/Windows 启动；T-B144 的 `run3/run6` 调 supervisor；无定时器 | 无 | T-B144 的 `run6/runs.jsonl`、`stdout.log` 截止 11-14；近 7 天无 | **是**：`tb140_history_backfill` 用 `http.client`；supervisor 逐批直连；有自己的计数器/STOP，不是共享 `single_egress` | **退役**；历史回填改用正式 backfill/multiday；仅保留 archive 证据 |
| 5 | `/mnt/f/workspace/team/runtime/T-B146c/host-run.ps1`；`tb146c-scripts.tgz` 内 `run_tb146c.py` | 2026-11-14 22:02 MST | 人工 Windows `host-run.ps1`；解包后在容器内一次性执行；无父调度器 | 无 | `summary.json` 11-14 22:03；近 7 天无 | **是**：`run_tb146c.py` 用 `urllib.request` 直连；从 active licence 解封临时文件；无 `single_egress` | **退役**；保留一次性验收摘要 |
| 6 | `/mnt/f/workspace/team/runtime/T-B203/host-run-tb203.ps1`；`run_tb203.py` | 2026-11-21 14:52 MST | 人工 PowerShell，按批次 A1/A2/B/C 启动；无定时器 | 无 | T-B203 目录没有运行输出/收据；脚本最后的运行证据未找到 | **是**：`urllib.request.urlopen` 直连；从 active licence 解封并临时写 `/tmp`；无 `single_egress` | **退役**；不再使用；若需同类验证，改正式 egress |
| 7 | `src/backend/probes/tb81.py`；另见下方 `pane-wt` 同族副本 | 2026-11-07 19:09 MST | 人工运行；无外层调度 | 无 | 未发现近 7 天结果/输出 | **是**：`requests.Session.get` 直连 `api.mairuiapi.com`；根目录自己的 STOP/计数器；无共享出口 | **退役**；仅保留历史输出；如确需继续验证，改为离线探针，真实调用走正式 egress |

## 去重与判定

- **D2C 是一个入口，不是一个“脚本集合”**：`d2c_history_once.py` 是唯一 HTTP 发送器，`d2c_run.ps1` 是人工编排，`d2c_unseal.py` 只解封证书；三者合并为 #1，不重复计数。
- **TB140 系列**：#4 的仓库三件与 T-B144 备份中的同名文件属于**同一实现族的不同版本**；两边 SHA-256 不同，不能称逐字节副本。T-B144 的 `run3/run6` 只是人工外层；合并为一项并列出全部位置。T-B146c 和 T-B203 是不同的一次性脚本，分别列 #5/#6，不冒充 TB140 副本。
- **现役 `pane-wt` 同族副本**：以下 12 个已登记 worktree 均存在 `src/backend/probes/common.py`、`tb140_history_backfill.py`、`tb140_history_supervisor.py`、`tb81.py`；它们不是新入口类别，按 #3/#4/#7 同族归并，且可被人工执行：
  `/mnt/f/workspace/team/pane-wt/{CLI-478-fix,CLI-M3-fix1,CLI-RT-audit-1,CLI-RT-sse-pub-1,PW-485-1,PW-488-1,PW-489-2,PW-492-1,PW-493-1,PW-495-0,PW-496-1,PW-499-C7}/src/backend/probes/`。
  这 12 个 worktree 的当前分支/HEAD均存在；无定时器或常驻进程证据，但“无定时”不等于“不可人工执行”。
- **T003 探针族**：`p01`–`p13` 都通过 `common.py` 的同一个 `call` 直连，合并为 #3；`run_all.py` 只是入口，不单独计数。`p11_replay.py`、`dryrun_mock.py` 是离线/重放，不计为直接入口。
- **未计入正式/安全路径**：
  - `src/backend/app/cli/daily_bars_se1.py`、`daily_bars_bj.py`、`daily_bars_backfill.py`、`daily_bars_multiday.py` 及 `workers/ingest.py` 走 `egress.single_egress`/`mairui_get`；
  - `/mnt/f/workspace/team/runtime/dep1129h/backfill/apply.sh`、`listed-apply/apply.sh` 调正式 `daily-bars-backfill`，不是直连；
  - `/mnt/f/workspace/team/probes/probe_runtime.py` 明确阻断网络、只读验证；
  - `src/backend/probes/tb86_history.py` 面向交易所公开文件，不是麦蕊；`src/backend/app/master/sources.py` 面向交易所公开源；
  - `G-DATA-1201-SE1-REGRESS` 的 `launch.py` 设置 `MAIRUI_MODE=replay`、`MAIRUI_LICENCE=''`，不是真实直连；
  - `tests` 内的假 transport/回环服务不计入。

## 判定方法与证据

1. **源码静态证据**：直接入口均调用 `http.client.HTTPSConnection`、`requests.Session.request` 或 `urllib.request.urlopen`，目标为 `api.mairuiapi.com`；未出现 `app.ingest.egress.single_egress`、`mairui_get` 或 `EgressDenied`。有自有 STOP/计数账的脚本（TB140、T-B81、T-B203、T-B146c）只证明单脚本自保，不等同共享租约。
2. **入口/调度证据**：`ps` 没有上述脚本的当前进程；用户 `crontab` 为空；本机无 systemd init；Windows 计划任务仅见与本审计无关的禁用/系统任务；`monitor-timer.log` 是 AI 心跳；容器 entrypoint 是正式 `python -m app.workers.ingest`，`/tmp` 无 D2C 临时文件。
3. **时间/运行痕迹**：D2C 的 `LIVE_GET_SENT` 与输出文件为 2026-11-29；T-B144 输出为 11-14；T-B146c 摘要为 11-14；T-B203 未找到输出；T003 的 `results` 无近期文件；`snap_once.py` 有 12-08 04:53 的一次零发送执行。近 7 天没有成功厂商请求，但有一次零发送人工执行。
4. **运行痕迹补充证据**：`BOARD.md:3544` 与 `tmp-tb01/skilltest/msg-orch-blocked-0453.txt` 明确记录 `snap_once.py` 在 12-08 04:53 于 ingest 容器执行一次，因 `NO_LICENCE_ENV` 在发送前退出；这是“执行过、零发送”，不是“未执行”。
5. **仓库修改时间**：`git log -1 -- <path>`；团队工作区文件用 `stat`。未把 checkout mtime 误作提交时间。

## 未覆盖与未验证

- 未检查 shell 历史、Windows 事件日志、网络设备/代理的完整出站日志；因此不能证明过去 7 天绝无手工调用，只能证明上述工作区无结果/日志。
- 未读取任何证书或密钥内容；对 `MAIRUI_LICENCE`/临时 licence 文件只记录“存在/环境变量名”。因此“同一证书”只在代码路径上确认（D2C/T-B146c/T-B203 使用 active licence；其余为调用方提供），未做值级身份比对。
- 已枚举 12 个 `pane-wt` 工作树中的同族副本，但没有逐工作树检查运行历史/本地结果；它们可人工执行，不能因无定时器就当作不可执行。未把 `handoff`/`backup` 中的历史补丁逐份展开。
- `T-B203` 没有找到运行输出，不能确认其最后是否成功执行；`snap_once.py` 已确认有过一次零发送执行，但没有成功输出。
- 没有查询 `pipeline_runs` 或写库；本单不需要数据库证据。

## 建议汇总

- **立即退役/删除**：`G-DATA-D2C` 的直连发送器与临时编排；`snap_once.py` 的一次性直连；历史 T-B146c、T-B203、T-B144/TB140 直连回填器。
- **只保留离线**：T003 探针族和 T-B81 仅用于离线/dry-run；移出生产容器，真实调用改经正式 `egress.mairui_get`。
- **统一入口**：后续任何日线补采、快照、历史回填都通过正式 CLI/outbox/consumer/`single_egress`；不再新增“单脚本自保”的直连实现。
