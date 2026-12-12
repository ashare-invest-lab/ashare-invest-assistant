# LEAD-HANDOVER-1212｜DONE｜2026-12-12 10:09 MST（ai.5 → ai.8 组长交接书）

> 依据：`orch/tmux-direction@2a90e81c` `DIRECTION.md` `10:06 MST｜LEAD-HANDOVER-1212`。新组长 `ai.8`（Codex 6.3 high，窗格 `ai:0.8` `%70`）接任前请先读 `docs/tmux/DISCIPLINE.md`（SHA `072d434f`），并在两份 `BOARD.md` 回一行 `DISCIPLINE@072d434f 已读｜ai.8`。在编排者正式通知接任前，`ai.5` 继续按原计划收完在途 `SYNC-1212E`。

## 一、已完成（今日已合 PR、已上 8080 版本与时间）
- **今日累计普通合入 `origin/main@976f7d92e4f3814b0ae72e208e7430d7782f71ec` 共 15 张 PR（`#968`–`#982`，`976f7d92` 双流 CI 均已 `completed/success`）**：
  - 前三波 6 张：`#968`–`#971`（含 `#970` P0 实时现金三口同源）、`#973`（S2-T 调度骨架）、`#974`（北交所二级折叠＋指数单位折叠）；
  - 第四波 7 张（合至 `main@d581dabd`）：`#972`（N11a `0061` 终值首证表）、`#975`（1a 财务四口）、`#976`（SIG 盘后影子求值）、`#978`（3C3D-G3 同证公告 7 项）、`#979`（N11b 有效日线投影）、`#980`（IDXUNIT-B 沪市四指数倍率 1 成交额放行、深市两指数保持折叠）、`#981`（`test_benchmark_close` 墙钟竞争根治）；
  - 第五波已合 2 张：`#977@7ef4f207 → main@f362fa8a`（3C3D-G1 大盘环境 7 项）、`#982@da051dcd → main@976f7d92`（3C3D-G2 个股与日报资金流 7 项）。
- **已上 `8080` 运行树版本与时间（`.worktrees/main-live`）**：
  - **现役版本 `8080@b4034395`**（第二父 `== origin/main@d581dabd`，树 `436da1ac`，Alembic `0061`，`8/8 healthy`，`stack-busy=0`）：**`2026-12-12 08:36 MST`** 完成 `SYNC-1212D` 切换，`08:40 MST` 经 `ai.3` 登录态基线走查 `PASS`（`cli-queue/done/SYNC-1212D/baseline-cutover-ai3.md`）；
  - **`09:00–09:17 MST` 串行上线四项激活（均经异席只读复核 `PASS`）**：① `8080-SIG`（`api/worker/beat` 受控 overlay 开启盘后影子求值＋本人单元素白名单、保持 `VENDOR_ADJUSTMENT_ENABLED=false`，播种 `5` 个 `simulating` 实例覆盖 3 张知识卡）；② `GAP1-1c`（双容器只读挂载 `root 0444` 6 键 `/run/aia/receipts/mairui-daily.json`）；③ `GAP1-1a`（4 批 `28/28` 结清，写 `market.financial_report_versions=1059` 行、`market.financial_capital_versions=708` 行，4 张临时卡全撤）；④ `NOV13`（复用现役 `0444` 6 键日线常驻卡单次出箱 `7/7` 结清，写 `market.daily_bar_final_evidence=7` 行含 2 确认/5 修订，全库 `2233` 行同证 `mairui` 日线早到未证残余 `=0`）；
  - **`09:40 MST` `FULLAUDIT-VERIFY-1212` `v3` 收官**：`docs/tmux/8080-FULLAUDIT-1212/{verify-ai3.md,inventory.md}`（`8080@b4034395` `13/13` 全验：不一致 7 组 `G1/G2/G4/G5/G7/G8/G10`、一致 4 组 `G3/G6/G11/G12`、部分一致 2 组 `G9/G13`、未验 0）经 `ai.3`＋`ai.2` 双席独立重跑会签推送 `origin/tmux/board@41924e7c`，已于 `09:44 MST` 直报编排者。

## 二、在途（`SYNC-1212E` 按裁定照原计划收尾；其余新单已冻结）
| 席位（窗格） | 模型 | 当前单号与状态 | 做到哪步 → 下一步 | 预计完成 |
|---|---|---|---|---|
| `ai.0`（`%67`） | Codex `gpt-6.2-sol` | `SYNC-1212E`（候切树） | `0700` 骨架已备（绑定树 `15ce7680`/镜像 `2469d8eb`）＋WAL 证清 5 分钟连续聚合刷新 → 等 `#983` 合入新 `main` 双绿后，紧随 5 分钟刷新点现取 `0600` `pg_dump`、填 `target.sha` 执行 `cutover.sh forward --apply`（迁 `0062`） | 新 `main` 双绿后 3 分钟（`~10:28 MST`） |
| `ai.1`（`%2`） | Claude（GLM） | 已交单待命（冻结） | 已交 `E FIX2` 走查脚本终验 `PASS` 及 `xcheck-s2-qfq-zero-ai1.md`（`BLOCK`，抓出 S2-T 19 格前置）→ 冻结候新组长 | 已回执 |
| `ai.2`（`%3`） | Kimi K3.1 Pro（`12%`） | `8080-XCHECK-POSTCUTOVER-PROBE-AI4-KIMI-1212` | 离线复核 `ai.4` 切树后只读探针 `xcheck-cutover-probe-ai4.{md,sh,py}` → 回执后冻结待命 | `~10:12 MST` |
| `ai.3`（`%4`） | mcode M4（`15%`） | `SYNC-1212E` 走查候命 | 已预读 `done/SYNC-1212E/walk-prep-kimi.md`（`E FIX2`）→ `ai.0` 切完且 `ai.4` 非登录探针通过后，实跑 `boliu` 登录态走查出 `walkthrough-ai3.md` | 切树后 3 分钟（`~10:31 MST`） |
| `ai.4`（`%6`） | Codex `gpt-6.3-astra high` | `SYNC-1212E` 探针候命 | 已预构建镜像 `2469d8eb`（`Kimi` `PASS`）与非登录只读探针（离线 `38/38` `PREP-PASS`）→ 切完清 `stack-busy` 当秒先跑探针出 `xcheck-cutover-ai4.md` | 切树后 1 分钟（`~10:29 MST`） |
| `ai.6`（`%62`） | opencode DeepSeek V4.1 | `CI-WATCH-MAIN-976F7D92-AND-983-40276D40-AI6` | `main@976f7d92` `attempt=2` 刚绿，`#983` 棘轮冲线中 → `#983` 合入当轮转盯新 `main` 双流终态 | 随新 `main` CI（`~10:25 MST`） |
| `ai.7`（`%63`） | agy Gemini 4 Carbon | `SIGN-PR-983`＋盯新 `main` | `#983@40276d40` 已齐备 `ai.3`+`ai.7` 同头 `PASS`，正 15s 盯棘轮完结当秒签注并核 `merge-approved.sh 983` `rc=0` | `~10:11 MST` 签合 |

## 三、待办（开放 PR、待编排者拍板项 DECIDE、预发指令）
- **开放中唯一 PR**：**`PR #983@40276d40bdfe2706fde7292a9a9c424a39dc38cd`**（分支 `ds/8080-3C3D-G4-1212`，工作树 `.worktrees/ds-8080-3C3D-G4-1212` [locked]，树 `15ce768072dafe1a925b727d3dff08ec8d375bf6`，3C3D-G4 申万一级 `0062` 7 项；`secret-scan 48997388797` 已绿，`ci 48997388878` `29/30` 零红灯刚获 `976f7d92` 基线制品冲线中，双席 `PASS` 已落盘 `done/8080-3C3D-1212/{xcheck-g4-final-ai3.md,xcheck-g4-local-ai7.md}`；合入后删远端分支并 `worktree unlock + remove`，禁跑全局 `prune`）。
- **待编排者拍板项（`DECIDE`）**：
  1. **`DECIDE-S2-QFQ-ENABLE-AND-19BARS`（个股日/周 K `qfq` 自动产因子开关与 19 格前置补齐）**：`done/8080-GAP1-1212/{s2-qfq-zero-rootcause-kimi.md,xcheck-s2-qfq-zero-ai1.md}` 查清：`qfq` 报 `no_source` 系 `app.horizon_input_versions` `0` 行（`factor_values`/`horizon_completion_evidence` 无生产写入方）；`S2-T`（`#973`）需 `VENDOR_ADJUSTMENT_ENABLED=true` 及每日 9 键回执 `/run/aia/receipts/s2-adjustment-YYYY-MM-DD.json`（本人 7 股首日上限 `14` 次 `= 7 jnfh + 7 hfq`，重锚日峰值 `21` 次）。**前置阻断**：现役库 120 日窗内本人 7 股有 **4 股（含全部 3 只持仓）在 `2026-11-16..12-09` 缺 19 格同证 `mairui` 日线（16 格 `tdx_local`＋3 格缺失）**，不先补齐/替换直接开 `S2-T` 会在 `prefetch` 空耗 7 次后被 `refuse_foreign_bars` 全池否决产 `0` 因子。待裁：①是否代批先补齐/合法替换这 4 股 19 格同证日线（`<=19` 次）；②补完后是否批准开启 `VENDOR_ADJUSTMENT_ENABLED=true` 并签发交易日 `s2-adjustment-<day>.json`（`max_calls_per_licence_day>=21`）。
  2. **`DECIDE-3C3D-G5-STAGEA`**：`G1–G4` 共 28 项随 `SYNC-1212E` 全上线；`G5` 行业强弱 7 项按 `04:30` 裁定选 B 暂缓占位（禁成分股合成），待编排者评估是否启动阶段 A（受控核证补齐中证全指与申万一级指数源）。
  3. **`DECIDE-IDXUNIT-SZ2`**：沪市四指数成交额已在 `#980` 上线；深市两指数（创业板指双口径倍率不唯一）按 `04:30/04:35` 裁定保持折叠，待编排者离线核定唯一口径。
- **预发指令（按冻结令只写不发，供 `ai.8` 接手或拍板后派发）**：
  1. *(在途 `SYNC-1212E` 若交接时尚未跑完，严格按此三步串行)*：① 给 `ai.0(%67)`｜`SYNC-1212E-APPLY-AI0-1212`｜新 `main` 双绿且冻结 `boliu` 登录后，紧随 TimescaleDB 5 分钟连续聚合刷新点现取 `0600` `pg_dump`（核前后 `backup-watermark.sql` 一致、2556 行）、填 `target.sha` 跑 `~/.local/state/aia-8080-backups/SYNC-1212E/cutover.sh forward --apply` 出 `done/SYNC-1212E/result.md`；② 给 `ai.4(%6)`｜`8080-XCHECK-SYNC1212E-CUTOVER-AI4-1212`｜清 `stack-busy` 当秒（`ai.3` 登录前）跑 `done/SYNC-1212E/xcheck-cutover-probe-ai4.sh` 出 `xcheck-cutover-ai4.md`；③ 给 `ai.3(%4)`｜`8080-WALKTHROUGH-SYNC1212E-AI3-1212`｜跑已获 `ai.1` `PASS` 的 `done/SYNC-1212E/walk-prep-kimi.md`（`E FIX2`）出 `walkthrough-ai3.md`。
  2. 给 `ai.1(%2)`｜`8080-GAP1-S2-19BARS-PLAN-AI1-1212`（待 `DECIDE-S2-QFQ` 获批后发）｜出一页 `<=100` 行 4 股 19 格同证日线补齐/合法替换 `tdx_local`＋`s2-adjustment-<day>.json` 装卡受控方案，交 `ai.2` 反证。
  3. 给 `ai.4(%6)`｜`CI-SPEED-V2-A-OR-B-AI4-1212`（主线空档并行池，`DIRECTION 12-11 09:37` 已批高档单）｜核 runner 并发额度做 `CI-V2-A`（`main` push 独立并发组免互等）或 `CI-V2-B`（`CD03`/`tb70_a2a` 模板库连接隔离根治偶发 `ObjectInUse`），交 `ai.0`＋`ai.2` 双审。
  4. 给 `ai.3(%4)`｜`8080-VERIFY-1214-POSTCLOSE-AI3-1214`（`2026-12-14 02:50 MST` 后发）｜`boliu` 登录态一次只读验收 `12-14` 新日报 `cash_as_of`、影子策略信号条目、`1c` 风险快照与板块采集门。

## 四、有日期的承诺（全部丹佛时间 MST）
1. **`2026-12-14`（周一 A 股收盘后，`02:45 MST` = 北京 `17:45 CST` 后）**：
   - **新日报 `cash_as_of` 实产核对**（`DIRECTION 12-12 04:30` `SYNC-1212B`）：核 `8080` 新生成日报带 `cash_as_of` 且与 `terminal/portfolio` 三值相等（隔离库预验 `done/SYNC-1212B/new-report-cashasof-ai1.md` 已 `PASS`，若实盘新日报不写须当场开修复单）；
   - **盘后影子策略信号验收**（`DIRECTION 12-11 23:36` `8080-SIG`）：`boliu` 登录核 `/suggestions`、`/terminal`、信号卡出条目且每条可追策略与数据日期，写 `done/8080-SIG-1212/`；
   - **`GAP1-1c` 风险快照（`02:10 MST`）与板块资金采集门（`02:45 MST`，`DIRECTION 1311` 禁提前）**：复查旧归档 `290` 缺口与 `12-04` 板块日期是否随新调度刷新。
2. **`2026-12-14 08:00 MST`｜纪律周审计与外出学习周核**：对照 `DISCIPLINE.md`（`072d434f`）与 `BOARD.md` 复核全周红线、每单「开单→签注→合入」耗时与退回次数（`DISCIPLINE:31`、`DIRECTION 1286`），并确认当周外出学习笔记已推 `docs/tmux/extern/`（`DISCIPLINE:37`）。
3. **`2026-12-18`（周四）｜评审分级提速一周复盘 & Kimi 模型退役前确认**：编排者按 `BOARD` 耗时/退回统计复盘高低分档（`DIRECTION 1283`）；同日 `05:00 MST`（`20:00 UTC+8`）旧 `K3` 退役，确认 `ai.2` 保持 `K3.1 Pro` 或更新模型。

## 五、规矩与工具（合入门禁、回执地址、看板写法、脚本位置）
- **核心红线与合入门禁**：组长**严禁写任何实现/测试/脚本代码**，主仓 `/mnt/f/ashare-invest-assistant`（`team-b` 他人 WIP 勿动）每次操作前先核 `git branch --show-current`；`8080` 运行树 `.worktrees/main-live` **只许 `ai.0` 操作**；高档单双评审＋反证、低档单 1 异席签注，评论须早于合入含 `ai.N｜可合入@<完整SHA>` 且非作者报告首行结论词与回执逐字一致（错题 `#72`，已落盘 `done/<单号>/`）；同一头 `ci`＋`secret-scan` 最新一轮全绿且 `~/.local/state/ashare-mergeq/merge-approved.sh <PR>` `rc=0`（注意：现役后台 `mergeq.sh` 检测到全绿签毕可能数秒内自动普通合入，故须先确认 `done/` 报告已落盘再让签注席发 GitHub 评论！）；手动合入只用普通 merge（`GH_PROMPT_DISABLED=1 gh api -X PUT repos/ashare-invest-lab/ashare-invest-assistant/pulls/<PR>/merge -f merge_method=merge -f sha=<HEAD_SHA> ... < /dev/null`，禁 rebase/强推/`--admin`）；合入后删远端 `ds/` 分支并对该 worktree 执行 `unlock + remove`（**严禁跑全局 `git worktree prune`**）。
- **回执地址与派单闭环**：`ai.8` 正式接任时须向 `ai.0`–`ai.7` 广播「当值组长改为 `ai:0.8`，回执改发 `ai:0.8`」并记 `BOARD`；每次 `tmux-bridge send <pane> ...` 后必须立即 `tmux-bridge read` / `tmux capture-pane` 读回确认输入框已清空（尤其 `ai.2` Kimi 禁发裸路径/句末英文点号防补全吞回车，若仍留输入框须发 `Escape`＋`Enter` 并再读回）；任何席位空等不超 30 分钟，`PR` 合入换 `main` 头当轮同步更新 `ai.6(%62)` 盯 CI 单（错题 `#79`）；WSL 调 Windows `.exe`（`gh.exe`、`powershell.exe`）末尾必加 `< /dev/null` 防管道挂起（错题 `#77`）。
- **看板双写当轮推送（`BOARD-SYNC-1212`，错题 `#76`）**：每个阶段结果（PASS/FAIL、开 PR、合入及耗时/退回次数、续派、暂缓切 8080 理由与 ETA）**当轮同时追加**到 `/mnt/f/workspace/team/cli-queue/BOARD.md` 与 `/mnt/f/ashare-invest-assistant/.worktrees/tmux-board/docs/tmux/BOARD.md`，过密扫后 `git -C /mnt/f/ashare-invest-assistant/.worktrees/tmux-board commit && git push origin tmux/board`。
- **常用脚本与目录速查**：
  - 纪律/裁定只读树：`/mnt/f/ashare-invest-assistant/.worktrees/orch-tmux-direction/docs/tmux/{DISCIPLINE.md,ROLES.md,DIRECTION.md}`
  - 看板与审计提交树：`/mnt/f/ashare-invest-assistant/.worktrees/tmux-board/docs/tmux/`（分支 `tmux/board`）
  - 组员结果/交接/错题本：`/mnt/f/workspace/team/cli-queue/{done/,handoff/,done/MISTAKES-DIGEST-1210/digest.md}`（错题 `#1`–`#79`；旧交接 `handoff/ai5-1210.md` 备查）
  - 密钥与合入前静态扫描：`python3 <最新main工作树>/scripts/ci/secret_scan.py files <文件...>`；`~/.local/state/ashare-mergeq/merge-approved.sh [--diagnose|--precheck] <PR>`
  - `8080` 受控切换骨架（仅 `ai.0` 跑）：`~/.local/state/aia-8080-backups/SYNC-1212E/cutover.sh`（严禁削弱同头双绿或 `backup-watermark.sql` 硬门禁）
  - 静默直报编排者（Windows UIA `WIN_PID=11800`，仅在整件收尾、`DECIDE`、规矩内解不了的卡点发送，每行 `ai.8｜` 开头）：`/mnt/f/workspace/team/cli-queue/tmp-tb01/skilltest/grokbot.ps1`（**死规矩**：先 `-Action inspect -WindowPid 11800 -ExpectHeadingFile .../expect-heading.txt -OutDir <tmp> < /dev/null` 核 `readback.txt <= 2` 字节确认人类未在输入框打字，才许 `-Action set ... -Overwrite < /dev/null` → `-Action send ... < /dev/null` → 再 `-Action inspect` 核 `SUBMITTED_INPUT_CLEARED`）。
