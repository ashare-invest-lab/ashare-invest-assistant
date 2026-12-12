# LEAD-HANDOVER-1212｜DONE｜2026-12-12 10:09 MST（ai.5 → ai.8 组长交接书）

> 依据：`orch/tmux-direction@2a90e81c` `DIRECTION.md` `10:06 MST｜LEAD-HANDOVER-1212`。新组长 `ai.8`（Codex 6.3 high，窗格 `ai:0.8` `%70`）接任前请先读 `docs/tmux/DISCIPLINE.md`（SHA `072d434f`），并在两份 `BOARD.md` 回一行 `DISCIPLINE@072d434f 已读｜ai.8`。在编排者正式通知接任前，`ai.5` 继续按原计划收完在途 `SYNC-1212E`。

## 一、已完成（今日已合 PR、已上 8080 版本与时间）
- **今日累计普通合入 `origin/main@ea9a9c2b5cda2c3d681dd7393bd342a80a004cd2`（树 `15ce768072dafe1a925b727d3dff08ec8d375bf6`）共 16 张 PR（`#968`–`#983` 全部合完，0 张开放 PR）**：
  - 前三波 6 张：`#968`–`#971`（含 `#970` P0 实时现金三口同源）、`#973`（S2-T 调度骨架）、`#974`（北交所二级折叠＋指数单位折叠）；
  - 第四波 7 张（合至 `main@d581dabd`）：`#972`（N11a `0061` 终值首证表）、`#975`（1a 财务四口）、`#976`（SIG 盘后影子求值）、`#978`（3C3D-G3 同证公告 7 项）、`#979`（N11b 有效日线投影）、`#980`（IDXUNIT-B 沪市四指数倍率 1 成交额放行、深市两指数保持折叠）、`#981`（`test_benchmark_close` 墙钟竞争根治）；
  - 第五波 3 张（全合毕）：`#977@7ef4f207 → main@f362fa8a`（3C3D-G1 大盘环境 7 项）、`#982@da051dcd → main@976f7d92`（3C3D-G2 个股与日报资金流 7 项）、`#983@40276d40 → main@ea9a9c2b`（3C3D-G4 申万一级 `0062` 7 项，`10:12 MST` 合入，远端分支与锁定 worktree 已清零）。
- **已上 `8080` 运行树版本与时间（`.worktrees/main-live`）**：
  - **现役版本 `8080@b4034395`**（第二父 `== origin/main@d581dabd`，树 `436da1ac`，Alembic `0061`，`8/8 healthy`，`stack-busy=0`）：**`2026-12-12 08:36 MST`** 完成 `SYNC-1212D` 切换，`08:40 MST` 经 `ai.3` 登录态基线走查 `PASS`（`cli-queue/done/SYNC-1212D/baseline-cutover-ai3.md`）；
  - **`09:00–09:17 MST` 串行上线四项激活（均经异席只读复核 `PASS`）**：① `8080-SIG`（`api/worker/beat` 受控 overlay 开启盘后影子求值＋本人单元素白名单、保持 `VENDOR_ADJUSTMENT_ENABLED=false`，播种 `5` 个 `simulating` 实例覆盖 3 张知识卡）；② `GAP1-1c`（双容器只读挂载 `root 0444` 6 键 `/run/aia/receipts/mairui-daily.json`）；③ `GAP1-1a`（4 批 `28/28` 结清，写 `market.financial_report_versions=1059` 行、`market.financial_capital_versions=708` 行，4 张临时卡全撤）；④ `NOV13`（复用现役 `0444` 6 键日线常驻卡单次出箱 `7/7` 结清，写 `market.daily_bar_final_evidence=7` 行含 2 确认/5 修订，全库 `2233` 行同证 `mairui` 日线早到未证残余 `=0`）；
  - **`09:40 MST` `FULLAUDIT-VERIFY-1212` `v3` 收官**：`docs/tmux/8080-FULLAUDIT-1212/{verify-ai3.md,inventory.md}`（`8080@b4034395` `13/13` 全验：不一致 7 组 `G1/G2/G4/G5/G7/G8/G10`、一致 4 组 `G3/G6/G11/G12`、部分一致 2 组 `G9/G13`、未验 0）经 `ai.3`＋`ai.2` 双席独立重跑会签推送 `origin/tmux/board@41924e7c`，已于 `09:44 MST` 直报编排者。

## 二、在途（`SYNC-1212E` 按裁定照原计划收尾；其余新单已冻结）
| 席位（窗格） | 模型 | 当前单号与状态 | 做到哪步 → 下一步 | 预计完成 |
|---|---|---|---|---|
| `ai.0`（`%67`） | Codex `gpt-6.2-sol` | `SYNC-1212E`（已绑 `ea9a9c2b` 候双绿） | `target.sha=ea9a9c2b` 已绑 `0600`（`PREP-PASS`）→ 等 `main@ea9a9c2b`（`ci 49002283845`＋`sec 49002283851`）双绿后，紧随 5 分钟连续聚合刷新点现取 `0600` `pg_dump` 并执行 `cutover.sh forward --apply`（迁 `0062`） | `~10:32 MST` |
| `ai.1`（`%2`） | Claude（GLM） | 已交单待命（冻结） | 已交 `E FIX2` 走查脚本终验 `PASS` 及 `xcheck-s2-qfq-zero-ai1.md`（`BLOCK`，抓出 S2-T 19 格前置）→ 冻结候新组长 | 已回执 |
| `ai.2`（`%3`） | Kimi K3.1 Pro（`15%`） | 已交单待命（冻结） | 已交 `xcheck-probe-ai4-kimi.md`（`PASS`，非作者核过 `ai.4` 切树后 `0062` 只读探针）→ 冻结候新组长 | 已回执 |
| `ai.3`（`%4`） | mcode M4（`15%`） | `SYNC-1212E` 走查候命 | 已预读 `done/SYNC-1212E/walk-prep-kimi.md`（`E FIX2`）→ `ai.0` 切完且 `ai.4` 非登录探针通过后，实跑 `boliu` 登录态走查出 `walkthrough-ai3.md` | 切树后 3 分钟（`~10:35 MST`） |
| `ai.4`（`%6`） | Codex `gpt-6.3-astra high` | `SYNC-1212E` 探针候命 | 已预构建镜像 `2469d8eb`（`Kimi` `PASS`）与非登录只读探针（离线 `38/38` `PREP-PASS`）→ 切完清 `stack-busy` 当秒先跑探针出 `xcheck-cutover-ai4.md` | 切树后 1 分钟（`~10:33 MST`） |
| `ai.6`（`%62`） | opencode DeepSeek V4.1 | `CI-WATCH-MAIN-EA9A9C2B-AI6` | 盯收官 `origin/main@ea9a9c2b` 双流（`ci 49002283845`＋`secret-scan 49002283851`）至 `completed/success`（红灯转 `ai.3`） | `~10:30 MST` |
| `ai.7`（`%63`） | agy Gemini 4 Carbon | 协盯 `main@ea9a9c2b` | 已完成 `#983@40276d40` 全绿签注并合入 `ea9a9c2b`，现协盯 `ea9a9c2b` 双绿秒报触发 `SYNC-1212E` | `~10:30 MST` |

## 三、待办（开放 PR、待编排者拍板项 DECIDE、预发指令）
- **开放中 PR**：**`0` 张**（今日 16 张 PR `#968`–`#983` 已全部合入 `origin/main@ea9a9c2b5cda2c3d681dd7393bd342a80a004cd2`，树 `15ce768072dafe1a925b727d3dff08ec8d375bf6` 与预构建镜像 `2469d8eb` 逐位一致；仅待 `ea9a9c2b` 双流 CI 全绿即切 `SYNC-1212E`）。
- **已批待 `ai.8` 接任后续派的三项裁定（`orch/tmux-direction@62db16e1` `DECIDE-1212-HANDOVER` 已拍板）**：
  1. **`DECIDE-S2-QFQ-ENABLE-AND-19BARS`（已批）**：①批准先受控补齐/合法替换 4 股 19 格（16 格 `tdx_local`＋3 格缺行）同证 `mairui` 日线（真调上限 `19` 次，走受控回执卡、只 `ai.0` 动运行树，一页方案先交 `ai.2` 反证）；②补完异席核验 `0` 残余后，批准开 `VENDOR_ADJUSTMENT_ENABLED=true` 并逐交易日签发 9 键 `s2-adjustment-<day>.json`（`max_calls_per_licence_day=21`），首日产出后 `ai.2` 登录走查 `qfq` 与因子非空（详见 `done/8080-GAP1-1212/{s2-qfq-zero-rootcause-kimi.md,xcheck-s2-qfq-zero-ai1.md}`）。
  2. **`DECIDE-3C3D-G5-STAGEA`（已裁维持 B 暂缓）**：`12-14` 收盘后验收通过、`G1–G4` 在 `8080` 走查无回退后再议阶段 A（禁成分股合成）。
  3. **`DECIDE-IDXUNIT-SZ2`（已裁保持折叠＋离线比对）**：交 `ai.3` 低优先离线比对深市两指数两种口径与公开行情出一页结论后再裁，不改代码。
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
  - 看板、审计与**权威错题本**提交树：`/mnt/f/ashare-invest-assistant/.worktrees/tmux-board/docs/tmux/{BOARD.md,MISTAKES.md}`（分支 `tmux/board`；新错题只追加 `docs/tmux/MISTAKES.md`，现 `#1`–`#79`）
  - 组员结果与席位交接：`/mnt/f/workspace/team/cli-queue/{done/,handoff/}`（旧 `handoff/ai5-1210.md` 与 `done/MISTAKES-DIGEST-1210/digest.md` 冻结备查）
  - 密钥与合入前静态扫描：`python3 <最新main工作树>/scripts/ci/secret_scan.py files <文件...>`；`GH_REPO=ashare-invest-lab/ashare-invest-assistant bash ~/.local/state/ashare-mergeq/merge-approved.sh [--diagnose] <PR> < /dev/null`
  - `8080` 受控切换骨架（仅 `ai.0` 跑）：`~/.local/state/aia-8080-backups/SYNC-1212E/cutover.sh`（严禁削弱同头双绿或 `backup-watermark.sql` 硬门禁）
  - 静默直报编排者（Windows UIA `WIN_PID=11800`，仅在整件收尾、`DECIDE`、规矩内解不了的卡点发送，每行 `ai.8｜` 开头）：`/mnt/f/workspace/team/cli-queue/tmp-tb01/skilltest/grokbot.ps1`（**死规矩**：以 `set -euo pipefail` 先单跑 `-Action inspect -WindowPid 11800 -ExpectHeadingFile .../expect-heading.txt -OutDir <tmp> < /dev/null` 核 `readback.txt <= 2` 字节确认人类未在输入框打字，才许 `-Action set -MessageFile ... -Overwrite < /dev/null` → `-Action send -MessageFile ... < /dev/null` → 再 `-Action inspect` 核 `SUBMITTED_INPUT_CLEARED` 与 `POST_BYTES=1`）。

## 六、调度方法与经验（实证有效做法，≤40 行，附 BOARD 行号与 MISTAKES 编号）
1. **四段式零等待流水线（预构建镜像 → 离线合流预演 → 离线探针异席预审 → 切后即核）**：
   - **离线预构建前端镜像**：趁后端 CI 排队提前按目标合成树构建前端候选镜像并由异席重放校验（Wave4 `dbb8fe68` `BOARD:L842`、Wave5 `2469d8eb` `BOARD:L876`），把 `8080` 切换压到 60–90 秒且免线上构建失败。
   - **多单连合离线预演**：兄弟 PR 共享文件时，先由 `ai.4` 在 `/tmp` 写确定性合流脚本 `resolve.sh` 跑通隔离 PG16 全套单测、交 `ai.2` 核 blob（`BOARD:L851,L854`），真推新头一次零冲突（`#977/#982/#983` 远端退回均 `0` 次，`BOARD:L881,L906`）。
   - **走查与探针切前异席排雷**：切树前离线写好走查脚本与运行树探针并交异席反证，提前拦下误查 `0001` 废表 `financial_reports`、缺 `ON_ERROR_STOP`、持仓抽样假阴性及 `scope=default` `422`（`MISTAKES:#77,#78`、`BOARD:L871,L899,L907`）。
   - **切后先非登录探针、后登录走查**：清 `stack-busy` 当秒先跑 `ai.4` 非登录 PG/容器只读探针，通过后再跑 `ai.3` `boliu` 登录走查，避免登录写认证审计表干扰写水位对账（`BOARD:L888,L901,L903`）。
2. **各席擅长与禁派边界（基于今日 16 单实绩）**：
   - `ai.0(Codex 6.2-sol)`：**唯一动 `8080` 运行树席**＋隔离 PG 探针评审（拦下 `MISTAKES:#43–#45,#52,#55,#60,#65,#68,#69,#71`）；禁派杂活或未授权特权操作。
   - `ai.4(Codex 6.3-astra high)`：后端/迁移/合流主力实现、前端镜像预构建、切树后非作者运行树核验（`BOARD:L881,L896,L903`）；禁自审（`MISTAKES:#21`）。
   - `ai.1(Claude)`：**推前/切前深度反证王牌**＋现役库 `READ ONLY` 根因穿透（抓出 `1a` 废表 `MISTAKES:#78`、`NOV13` 6 键常驻卡机制 `BOARD:L877`、`S2-T` 19 格前置阻断 `BOARD:L905`）；写方案须先交 `<=100` 行裁定卡，禁写带未裁分支长稿。
   - `ai.2(Kimi K3.1 Pro, 1M)`：契约时序反证（抓 `T-R106` 自锁 `MISTAKES:#64`）、走查模板主笔、全表行号审计与异席重跑会签（`inventory v3` 13/13 会签 `BOARD:L890`）；禁改生产代码。
   - `ai.3(mcode M4)`：**CI 红灯收尾唯一负责人**（抓日志判 `ObjectInUse` 瞬态并 `rerun --failed` `BOARD:L895`）＋`8080` `boliu` 登录态走查专员（`BOARD:L873,L884`）；禁主笔复杂方案。
   - `ai.6(opencode DeepSeek V4.1)`：**盯 CI 终态唯一负责人**＋大 diff 统计初筛（`BOARD:L889`）；禁派长链路自证单或改 PR 正文（`MISTAKES:#9`）。
   - `ai.7(Gemini 4 Carbon)`：组长热备＋线上同头 B 席深度对证与全绿秒签（抓假连接桩 `MISTAKES:#73`、双源过滤 `MISTAKES:#74`、`BOARD:L885,L906`）；代任外不合入、不动运行树。
3. **派单写法与送达卡口**：首句写明「服务主线：每天能用（具体改善）」、禁触边界（`0` 调 `8080`/`0` 写库/`0` 外呼）、行数上限（`<=10–12` 行）、落盘路径及「报告首行结论词与回执逐字一致」（`MISTAKES:#72`）；发 `ai.2(Kimi)` 禁裸路径与句尾英文点号防 `.agents/` 补全吞回车（`MISTAKES:#1`），**所有 `send` 后必立即 `read/capture` 确认输入框已空**（未空补 `Escape`＋`Enter` 再读回，`MISTAKES:#1,#2`）。
4. **催办、防闲置与看板双写**：收回执**当轮**完成「核首行结论词 → 双写两份 `BOARD` 并 `push tmux/board` → 派下一单」（`MISTAKES:#72,#76`、`BOARD:L879–L907`）；**每次 PR 合入换 `main` 头或 PR 换头，同回合必向 `ai.6(%62)` 续派带 `SHA+runId` 盯守单**防 `>30m` 空等（`MISTAKES:#79`、`BOARD:L889,L906`）；签注超 30m 换席，同方向连退 2 轮即收回改派（`MISTAKES:#60,#69`）。
5. **会话轮换规范**：已用上下文 **`>50%`** 或连跑 **`>4h`** 等当单交完即轮换（`ai.2` `51%` 轮换 `BOARD:L902`、`ai.3` 轮换 `BOARD:L895`；注意 **`mcode(%4)` 底栏 `XX% left` 为剩余比例**，仅 `left<50%` 才换，`MISTAKES:#39`）；轮换先向 `cli-queue/handoff/<席位>-<日期>.md` 补 3 行（已交路径＋未完边界＋0 脏树）→ 退旧会话（`Kimi/mcode` `/exit`、`opencode` `Ctrl-C`，`MISTAKES:#33`）→ 裸 shell 先 `cd / && cd -P /mnt/f/ashare-invest-assistant` 免确认重开（`MISTAKES:#17,#35,#41`）→ 首句读 `DISCIPLINE@072d434f` 记 `BOARD` 回执就位（`BOARD:L897,L904`）。
6. **试过无效的做法（直接规避）**：① 对确定性墙钟竞争盲目 `rerun`（`b513e7e1` 连败 4 轮浪费 1h+，派 `#981` 虚拟时钟按字节推进一单根治，`BOARD:L833,L838`）；② 切树前过早打 `pg_dump` 期待复用（TimescaleDB 每 5 分钟连续聚合刷新写 4 张内表致水位必变；正确做法是**不削弱守卫，在双绿后紧随 5 分钟刷新点现备现切**，`BOARD:L894,L896`）；③ 按 `0001_baseline` 猜表名写验收 SQL（必从消费器 `INSERT` 源码反推版本表，`MISTAKES:#78`）；④ WSL 调 `gh.exe`/`powershell.exe` 漏加 `< /dev/null`（`MISTAKES:#77`）、开 PR 后改描述自相取消（`MISTAKES:#9`）、多席并行跑全局 `git worktree prune`（`MISTAKES:#59`）。
