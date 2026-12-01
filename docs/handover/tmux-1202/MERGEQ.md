# 合并队列实况与接管办法（脱敏，不含凭据）

核实时刻：2026-12-01 15:42:18 MST（box 本地钟为 MST；北京时间 = MST + 15 小时）。只读核实，未停任何进程、未改脚本、未改白名单。

## 1. 实际运行情况（箱子 = Grok 云端 Linux 主机）
| 项 | 值 |
|---|---|
| 主机 | Grok 云端 Linux box（非用户本机） |
| 队列进程 | bash /workspace/team/rules/mergeq.sh，自 11-30 18:29 MST 起已跑约 21 小时；父进程独立常驻，不依赖任何模型会话 |
| 最后心跳 | 2026-12-01 15:40:45 pid=2959051 阶段=sleep 说明=本轮结束 merged=0 开始 |
| 心跳文件 | /workspace/team/runtime/mergeq.heartbeat（每轮覆盖写，阶段、pid、开始时刻） |
| 日志 | /workspace/team/runtime/mergeq.log（含 MERGED、跳过原因、SIZE-NOTE、GH-FAIL、STOP） |
| 实例锁 | /workspace/team/runtime/mergeq.lock（flock，已有实例则新实例直接退出） |
| 停止开关 | 创建 /workspace/team/runtime/mergeq.STOP，下一轮开头退出（不要现在创建） |
| 配置 | /workspace/team/runtime/mergeq.env：仅一个键 GH_REPO=ashare-invest-lab/ashare-invest-assistant；无凭据。其余可选环境变量（MQ_RT、MQ_SLEEP=180、MQ_GH_TIMEOUT=90、MQ_ONCE、MQ_GAP_WARN、MQ_WAIT_LOG_MIN）用脚本默认值 |
| 轮询节奏 | 每 180 秒一轮；一次只合一个 PR；合完等 main CI 跑完再合下一个 |
| 优先表 / 主线修复表 | runtime/mergeq.priority（现 81 行，均为历史项，无现行优先）、runtime/mergeq.mainfix（305/468/524/527/530）；main CI 红时只放行分支名含 main-fix 或列在 mainfix 的单 |
| 旧监视器 | python3 g-fix-watch2.py，工作目录 runtime/，每 300 秒只读盯 13 个旧 PR 的「可合入」评论并打印事件；不合并、不评论；停点文件 runtime/GROK-STOP-90。已过时，可在交割时由编排者停 |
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

## 4. 两个选项（由总管理员裁，我不替裁）
- A. 继续以云端为唯一队列：无需动作；风险是 box 被替换或 Grok 账号停用时队列消失，且无 GitHub 分支保护兜底。缓解：交割后每天由组长席核心跳（运行时间＞10 分钟未更新即报），并把「队列已不在」写入 INDEX 断点。
- B. 云端停止后由本机接：①先走第 3 节证明旧进程已停（由总管理员或原编排者授权停止：创建 runtime/mergeq.STOP，不 kill）；②本机取 main 上的 deploy/mergeq/ 目录（含 merge-approved.sh 209e477dc99b）；③本机用既有 gh 登录（须与批准名单匹配）、GH_REPO 同上；本机等价于 mergeq.env 的配置只需这一个键，运行目录单独设 MQ_RT（不要与云端共用）；④先用 MQ_ONCE=1 跑一轮，对一张已审 PR 只读核「批准判定通过」（merge-approved.sh <PR号> 只读，不会合并），再由同一队列常驻；⑤仓库版 mergeq.sh（c63b52593dc4）比 box 版多依赖检查，上线前需别席独验；⑥本机运行的是 WSL 内进程，需防睡眠和代理（本机 Windows 的 localhost 代理不镜像到 WSL，gh 需走可达网络）。
