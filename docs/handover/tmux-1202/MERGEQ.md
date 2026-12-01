# 合并队列实况与接管办法（脱敏，不含凭据）

核实时刻：2026-12-01 15:42:18 MST（box 本地钟为 MST；北京时间 = MST + 15 小时）。只读核实，未停任何进程、未改脚本、未改白名单。
修订：2026-12-01 15:48 MST，按总管理员 t1203 裁定改写 §4–§6。仍未停任何进程。

## 1. 实际运行情况（箱子 = Grok 云端 Linux 主机）
| 项 | 值 |
|---|---|
| 主机 | Grok 云端 Linux box（非用户本机） |
| 队列进程 | bash /workspace/team/rules/mergeq.sh，pid 2959051，自 11-30 18:29 MST 起已跑约 21 小时；父进程独立常驻，不依赖任何模型会话 |
| 最后心跳 | 2026-12-01 15:40:45 pid=2959051 阶段=sleep 说明=本轮结束 merged=0 开始 |
| 心跳文件 | /workspace/team/runtime/mergeq.heartbeat（每轮覆盖写，阶段、pid、开始时刻） |
| 日志 | /workspace/team/runtime/mergeq.log（含 MERGED、跳过原因、SIZE-NOTE、GH-FAIL、STOP） |
| 实例锁 | /workspace/team/runtime/mergeq.lock（flock，已有实例则新实例直接退出） |
| 停止开关 | 创建 /workspace/team/runtime/mergeq.STOP，下一轮开头退出（不要现在创建） |
| 配置 | /workspace/team/runtime/mergeq.env：仅一个键 GH_REPO=ashare-invest-lab/ashare-invest-assistant；无凭据。其余可选环境变量（MQ_RT、MQ_SLEEP=180、MQ_GH_TIMEOUT=90、MQ_ONCE、MQ_GAP_WARN、MQ_WAIT_LOG_MIN）用脚本默认值 |
| 轮询节奏 | 每 180 秒一轮；一次只合一个 PR；合完等 main CI 跑完再合下一个 |
| 优先表 / 主线修复表 | runtime/mergeq.priority（现 81 行，均为历史项，无现行优先）、runtime/mergeq.mainfix（305/468/524/527/530）；main CI 红时只放行分支名含 main-fix 或列在 mainfix 的单 |
| 旧监视器 | python3 g-fix-watch2.py，pid 3271917，工作目录 runtime/，每 300 秒只读盯 13 个旧 PR 的「可合入」评论并打印事件；不合并、不评论；停点文件 runtime/GROK-STOP-90。已过时，可在交割时由编排者停 |
| 巡检脚本 | rules/mergeq-stall.sh（心跳超 10 分钟报 MERGEQ-HEARTBEAT），由 rules/ds-quickcheck.sh 调用，依赖 Grok 会话，离线后无人跑 |

## 2. 依赖
- gh 命令行（登录账号为仓库默认批准名单中的那一个；令牌在 box 的 gh 配置里，本文不记）、jq、flock、timeout。
- 仓库 main **未设分支保护**（API 返回 404 Branch not protected）：队列脚本是唯一的合入门，没有 GitHub 侧后备。
- 批准评论格式：由白名单账号发「可合入 @短哈希（角色）」，哈希为当前 PR 头的 7–40 位前缀，评论必须晚于该头的首个工作流运行；撤销用「不可合入 @…」「撤销」「退回」开头；含「如果/待/是否/？」等条件词的评论不算。净增 >800 行只输出 SIZE-NOTE 提醒，不拦截。
- 其他放行条件：非草稿、base=main、mergeable、同名检查至少一次成功且无在跑、gitleaks 红另有规则、文件路径不命中敏感模式、main 最新 CI 已完成且绿（红时仅 main-fix）。
- 脚本摘要（sha256 前缀）：
  - box rules/merge-approved.sh = 209e477dc99b；仓库 main@6048edf6 deploy/mergeq/merge-approved.sh = 209e477dc99b（逐字相同）。
  - box rules/mergeq.sh = 933a14e1f304（306 行）；仓库 main@6048edf6 deploy/mergeq/mergeq.sh = c63b52593dc4（更新）。
  - mergeq-stall.sh 两边逐字相同。
- 仓库版相对 box 版的差异（diff 摘要，只增不删）：新增 DEPENDENCY_COMPARE_BUDGET（默认 90 秒）、run_with_gh_result、skip_pr、compare_ancestor、dependency_skip_reason，以及每轮 failed_prs/dependency_compare_cache 初始化——即「某 PR merge 失败后，检查同轮后序候选是否依赖失败 PR，依赖或无法判定则跳过并记原因」。box 版没有这段，其余相同。对应 #612、#595（均为草稿，未合入）一类修复。用仓库版替换前须先让别席独验（见 HANDOVER-TMUX-1202.md）。

## 3. 本机接管前，如何证明旧进程已停（只读）
仅凭 GitHub「没有新合入」不算：队列空转时也不合入。须同时满足下列三项，且由接管席和另一席各自核一次：
1. 进程：在 box 上 `ps -eo pid,etime,cmd | grep -E 'mergeq.sh|g-fix-watch'` 无输出；`ls -l /proc/2959051` 不存在。（只读；需有 box 会话。若无 box 访问，用第 2、3 项。）
2. 心跳：mergeq.heartbeat 的时刻停在原地，不再前进；至少观察 2 个轮询周期（≥ 7 分钟）。同时 mergeq.log 无新行；锁文件可被 `flock -n` 获取（只读测试：对锁文件试 flock -n 后立刻释放）。
3. GitHub 侧：用本机 gh 只读查「已合入 PR」，最近一次由队列合入的评论形如「已合入 <短哈希>（自动合并队列）」，其时刻与心跳末次一致；之后在有符合条件的 PR（有当前头批准、CI 全绿、非草稿）的情况下超过 2 个周期仍无合入评论。若此时仍有符合条件的 PR 被合入，说明旧队列还活着，禁止接管。
- 额度耗尽不等于旧进程已退出：box 常驻进程是否在 Grok 额度耗尽后继续运行，未实证（未知）；以上述第 1–2 项的实测为准。
- 接管后 15 分钟内再核一次：确认只有一个队列实例在合入（看 PR 上「已合入」评论来源时间不重叠）。

## 4. 总管理员裁定（t1203，12-01 15:48 MST 记录）
- **目前沿用云端单队列**，不另起本机队列，不在此时创建 `mergeq.STOP`，不 kill 现有进程。
- **Grok 正式退出前走选项 B**：有序停旧（见 §5），把退出与锁释放的可核证据落到本机 `F:/workspace/team/handoff/`。
- **交割后由总管理员决定何时启动唯一新队列**。在那之前本机不得常驻第二份 mergeq。

## 5. 有序停旧与可核证据（到时执行，现在不要做）
授权停止后（总管理员或原编排者明确同意创建 STOP 文件，不 kill）：
1. 在 box 创建 `/workspace/team/runtime/mergeq.STOP`，等下一轮开头自行退出（日志出现单独一行 `STOP`）。旧监视器停点是创建 `runtime/GROK-STOP-90`。
2. 只读核：`ps -eo pid,cmd | grep -E 'mergeq.sh|g-fix-watch'` 无输出；对应 `/proc/<原 pid>` 不存在。
3. 心跳文件时刻停住，至少再观察 2 个轮询周期（≥7 分钟）无新日志。
4. 锁释放：对 `runtime/mergeq.lock` 执行 `flock -n` 能立刻获得并立刻释放（只读测试）。
5. 把下列副本落到本机 `F:/workspace/team/handoff/mergeq-stop-<时刻>/`：`mergeq.log` 末段（含 STOP 行）、当时的 `mergeq.heartbeat`、`flock -n` 的命令与输出、`ps` 空输出、文件时间戳。仅凭 GitHub「没有新合入」不算停旧证据。
6. 停旧完成不等于新队列已启动。启动须另等总管理员一句。

## 6. 本机接续时的只读预检与依赖（启动前的准备，不是现在启动）
- **不要用 `MQ_ONCE=1` 做只读预检。** `MQ_ONCE=1` 是让队列**真实执行一轮**，条件满足时会 `gh pr merge`，可能真实合并。
- **只读预检只能单独运行** `deploy/mergeq/merge-approved.sh <PR号>`（或 box 上同摘要的 `rules/merge-approved.sh`）：通过时 stdout 只打完整 40 位 head SHA，失败时拒绝并退出码 1，**不会合并**。
- 接收侧已用相同脚本核过（总管理员 t1203）：`#611` 返回正确完整 head；`#656` 未批返回拒绝；无实际合并。本机再预检时沿用同一脚本、同一批准名单，另选一张已审和一张未批即可。
- 脚本摘要仍为 merge-approved.sh `209e477dc99b`。仓库版 mergeq.sh `c63b52593dc4` 比云端常驻版 `933a14e1f304` 多依赖检查，若新队列采用仓库版，须别席先独验再启动。
- 本机 WSL：**jq 已在 PATH**；**gh 只有 Windows 的 `gh.exe`**。常驻队列用 `timeout … gh …`，需要的是可被 GNU `timeout` 发信号、可被干净结束的 **Linux `gh` 命令**。Windows `gh.exe` 经 WSL 互调用通常不能被 `timeout` 可靠终止，不宜直接当队列里的 `gh`。
- 做法建议（**不复制凭据**）：在 WSL 内安装官方 Linux `gh`（按 cli.github.com 的 Linux 安装，不要从 Windows 复制 `hosts.yml`、token 或任何密钥文件）；用同一 GitHub 账号在 WSL 里重新 `gh auth login`（设备码或浏览器），使 `gh auth status` 显示的登录名与仓库默认批准名单一致；确认 `command -v gh` 指向 ELF 文件，且 `timeout -k 10 5 gh --version` 能正常结束。配置仍只需 `GH_REPO=ashare-invest-lab/ashare-invest-assistant`，`MQ_RT` 必须用本机单独目录，不得与云端 runtime 共用。
- 本机 WSL 的 localhost 代理不镜像到 WSL，启动前还须确认 `gh api user` 在 WSL 内可达。防睡眠另行安排。
