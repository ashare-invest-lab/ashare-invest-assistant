# DS-DEADPATH-1209 死路径普查

- 抬头：2026-12-09 13:00 MST（America/Denver；北京 2026-12-10 04:00 CST）｜执行人：ai.3（%4）｜单据：`pane/DS-DEADPATH-1209.md`
- 核对 ref：`origin/main`=`647f1922931b78d48b37b5d6a5dc6cb2c5cfba6b`、`origin/orch/tmux-direction`=`8c284456efa7a40ba4d935f8374f30dd229ed61c`（`git fetch` 后实测）。
- 方法：只读扫描两 ref 的 `docs/`（含 `docs/tmux/`）文本，抽取路径/分支 token；路径用 `git ls-tree -r --name-only <ref>` 核，分支用 `git ls-remote --heads origin` 核。代码相对引用按已知源码根（`src/backend/`、`src/backend/app/`、`src/frontend/src/`、`tests/backend/`、`docs/...` 等）做等价解析；无法解析的代码符号/文档 ID 不冒充死文件，列「未验证」。
- 范围与排除：只扫仓库 docs 文本；未读取 tests/、data/、私有样本、麦蕊数据、运行时日志原文、二进制或 `docs/tmux/**/real|frames` 帧；无写库/容器/运行树/分支实现改动。

## 结论

**DONE。** 发现并按单据判据记录：`tasks/` 引用 **59** 条（相对路径 **50**、绝对外部 **9**）、远端 heads 不存在的分支 **44** 条、literal 文件/目录路径 **291** 条、`git show <ref>:<path>` 中默认 ref 路径不存在 **2** 条；另有外部/未验证 token 与代码符号/文档 ID 若干（见末节）。其中相对 `tasks/` 类为本次事故同类：仓库根无 `tasks/`，`docs/handover/team/README.md` 自述来源为外部共享团队目录；按存在性判「仓库不存在」，但备注外部归档，不据此推断仓库断链修复。绝对 `/workspace/team/tasks/...` 为外部路径，标未验证。未改动任何实现、tests、运行树或既有回执；本报告为唯一仓库变更。

## 1. `tasks/` 引用（事故同类）

| 引用出处 | 路径/分支 | 核对 ref | 是否存在 | 备注 |
|---|---|---|---|---|
| `origin/main:docs/api-contract.md:2368` | `tasks/DS-B-1115b.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/api-contract.md:2368` | `tasks/T-F48.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/api-contract.md:2383` | `tasks/T-B178.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/contracts/T-A209-market-wiring.md:3` | `/workspace/team/tasks/BACKLOG-1116-gaps.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/contracts/daily-bars-source.md:745` | `tasks/T-A157.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/contracts/daily-bars-source.md:1125` | `tasks/G-DATA-AUTO-GAPFILL.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/contracts/horizon-inputs-base.md:193` | `tasks/T-B179.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/contracts/intraday-bars.md:335` | `tasks/T-B134c.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/contracts/tracking-benchmark-pit-and-groups.md:161` | `/workspace/team/tasks/T-A201-ruling.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/handover/README.md:44` | `tasks/reports/rules` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/data-validation-handoff.md:50` | `/workspace/team/tasks/T-B86-F21-D.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/handover/data-validation-handoff.md:71` | `/workspace/team/tasks/T-B86.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/handover/progress-board.md:12` | `tasks/T-T23-checklist.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:11` | `tasks/T-B01.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:12` | `tasks/T-B02.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:13` | `tasks/T-B02a.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:14` | `tasks/T-B48.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:15` | `tasks/T-B81.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:16` | `tasks/T-B86.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:17` | `tasks/T-F00.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:18` | `tasks/T-F01.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:19` | `tasks/T-F02.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:20` | `tasks/T-O01.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:21` | `tasks/T-O02.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:22` | `tasks/T-O08.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:23` | `tasks/T-T01.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:24` | `tasks/T-T01a.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:25` | `tasks/T001.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:26` | `tasks/T002.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:27` | `tasks/T003.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:28` | `tasks/T004.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:29` | `tasks/T005.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:30` | `tasks/T006.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/README.md:31` | `tasks/T006a.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:3` | `tasks/G-DAILYREPORT-108-PLAN.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:163` | `tasks/G-BE-REPORT-WIRE-r7.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:250` | `/workspace/team/tasks/G-DAILYREPORT-108.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/handover/team/reports/T-B03.md:3` | `/workspace/team/tasks/T-B03.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/handover/team/reports/T-R88.md:2` | `tasks/T-R88.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/mairui/COLLECTION-DESIGN.md:7` | `tasks/M1208-MR-01.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/mairui/PLAN-CAPABILITIES.md:3` | `/workspace/team/tasks/M1208-MR-01.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/n0-evidence-source.md:9` | `tasks/M1208-P0AC-FIX.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/plan-finance-inputs.md:65` | `tasks/T-A199.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/plan-finance-inputs.md:65` | `tasks/T-R86.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/plan-next.md:163` | `tasks/T-A158.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/plan-next.md:293` | `tasks/T-B146c.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/plan-phase2-next.md:10` | `/workspace/team/tasks/T-B81.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/main:docs/plan.md:7` | `/workspace/team/tasks/T001.md` | origin/main＋origin/orch/tmux-direction | 未验证（外部） | 外部共享目录路径/未验证 |
| `origin/orch/tmux-direction:docs/reviews/ROOT-1209-plan.md:254` | `tasks/extern-study-questions.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/reviews/T-R58c-rereview.md:68` | `tasks/T-B135.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/strategies/T-R58/retest_plan.md:7` | `tasks/T-A148.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/strategies/T-R58/retest_plan.md:7` | `tasks/T-R58b.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/strategies/T-R58/retest_plan.md:7` | `tasks/T-R58c.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/strategies/T-R58/retest_plan.md:7` | `tasks/T-R58d.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/main:docs/strategies/T-R71/README.md:7` | `tasks/T-R60.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:598` | `tasks/ROOT-r2-RULING-1209` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:620` | `tasks/BE-A19-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/orch/tmux-direction:docs/tmux/contracts/BE-A19-1209.md:6` | `tasks/G8-FE-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:3` | `tasks/ROOT-r2-RULING-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | 仓库根无 tasks/；README 声明为外部共享目录归档 |

## 2. 远端 heads 不存在的分支名

| 引用出处 | 路径/分支 | 核对 ref | 是否存在 | 备注 |
|---|---|---|---|---|
| `origin/main:docs/api-contract.md:2337`；+1 处 | `be/G-BE-RECON-DIFF@ad106f5e` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | @SHA=ad106f5e |
| `origin/main:docs/plan.md:712`；+1 处 | `be/T-B133` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/plan.md:3818`；+1 处 | `be/T-B116` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/plan.md:3820`；+1 处 | `be/T-B116c` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/START-HERE.md:4`；+1 处 | `be/T-B123` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/B-03.md:3`；+1 处 | `ds/B-03` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/B-05-consolidation.md:2`；+1 处 | `ds/B-05-consolidated` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-01-strategy-entry-gap.md:3`；+1 处 | `ds/T-F34b` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-07-nullable-data-as-of.md:3`；+1 处 | `ds/F-07` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-08-bars-mock-alignment.md:3`；+1 处 | `ds/F-08` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-09-plans-emptystate.md:3`；+1 处 | `ds/F-09` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-10-factors-nullable.md:3`；+1 处 | `ds/F-10` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-11.md:3`；+1 处 | `ds/F-11` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-14.md:3`；+1 处 | `ds/F-14` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/F-15.md:4`；+1 处 | `ds/F-15` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/O-03.md:2`；+1 处 | `ds/O-03` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/O-CI1-PROFILE-CONTRACT.md:3`；+1 处 | `ds/O-CI1-PROFILE-CONTRACT` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/R-02.md:2`；+1 处 | `ds/R-02` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/T-B94.md:3`；+1 处 | `team-b/T-B94` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/T-DATA-ST.md:2`；+1 处 | `ds/T-DATA-ST` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/handover/team/reports/T-O40.md:2`；+1 处 | `team-b/T-O40` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/strategies/T-R78/README.md:17`；+1 处 | `origin/docs/T-A192` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/strategies/T-R78/horizon_inputs_spec.md:101`；+1 处 | `be/T-B172b1` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/strategies/T-R78/horizon_inputs_spec.md:101`；+1 处 | `be/T-B172b2` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/strategies/S1-7/asset-map.json:3`；+1 处 | `ds/S1-7-research-successor` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/strategies/T-R41/g7_review_H-01_S-01.md:63`；+1 处 | `be/T-B113` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/strategies/T-R83/README.md:9`；+1 处 | `origin/docs/T-R78` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:4`；+1 处 | `origin/tb-T-B99e` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:4`；+1 处 | `origin/team-b` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 本地 team-b 存在；远端 heads 无 |
| `origin/main:docs/reviews/T-A72-0030-backlog.md:3`；+1 处 | `be/T-B109` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/reviews/T-A76-tb110-review.md:1`；+1 处 | `be/T-B110` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/reviews/T-F36b-review.md:3`；+1 处 | `fe/T-F36b` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/reviews/cross-review-R1-R19.md:3`；+1 处 | `be/T-B116f` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/T-A219-market-overview.md:334`；+1 处 | `tst/T-T113` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/daily-bars-source.md:416`；+1 处 | `be/T-B128` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/daily-bars-source.md:443`；+1 处 | `be/T-B130` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/daily-bars-tdx.md:71`；+1 处 | `be/T-B135` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/daily-snapshot-from-bars.md:3`；+1 处 | `be/T-B127` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/horizon-inputs-base.md:69`；+1 处 | `be/T-B172b1a` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/horizon-inputs-base.md:69`；+1 处 | `be/T-B172b1b` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/horizon-inputs-base.md:78`；+1 处 | `be/T-B172a` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/today-view.md:168`；+1 处 | `fe/T-F34` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/main:docs/contracts/watchlist.md:192`；+1 处 | `be/T-B126` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |
| `origin/orch/tmux-direction:docs/reviews/ROOT-1209-plan.md:63` | `cli/daily-bars-gaps` | `git ls-remote --heads origin`（562 heads） | 否（origin heads 无） | 远端 heads 无该分支 |

## 3. literal 文件/目录路径（两 ref 均无）

| 引用出处 | 路径/分支 | 核对 ref | 是否存在 | 备注 |
|---|---|---|---|---|
| `origin/main:docs/api-contract.md:44`；+1 处 | `reports/T-M1206-RT-03-ADJ.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/api-contract.md:316`；+1 处 | `src/types/contract.ts` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/api-contract.md:1151`；+1 处 | `components/common` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/api-contract.md:1183`；+1 处 | `reports/G-FE-MIN1-READ.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/api-contract.md:1975`；+1 处 | `docs/strategies/T-R116/review-metrics.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/api-contract.md:2336`；+1 处 | `tests/backend/unit/test_gbe_recon_diff.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/api-contract.md:2337`；+1 处 | `tests/backend/unit/test_gbe_recon_diff_pg.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/T-A209-market-wiring.md:260`；+1 处 | `src/[^` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/T-A232-quote-semantics.md:20`；+1 处 | `reports/G-FIX-1128d-后端.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/daily-bars-source.md:90`；+1 处 | `selfchecks/fixtures/daily_bars_fake.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/daily-bars-source.md:601`；+1 处 | `reports/T-A142.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/daily-bars-source.md:886`；+1 处 | `reports/T-B146c.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/daily-snapshot-from-bars.md:339`；+1 处 | `tests/backend/milestone/tt71_regress_plugin.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/daily-snapshot-from-bars.md:394`；+1 处 | `reports/T-A135.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/daily-snapshot-from-bars.md:479`；+1 处 | `reports/T-B144.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/finance-inputs.md:149`；+1 处 | `src/backend/probes/p11_gaps` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/horizon-inputs-base.md:85`；+1 处 | `reports/T-A192.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/horizon-inputs-base.md:121`；+1 处 | `reports/T-R78.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/horizon-inputs-base.md:340`；+1 处 | `reports/G-STRAT-ARB-1128.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/horizon-inputs-base.md:342`；+1 处 | `docs/strategies/G-STRAT-1128c/S-01_shadow_spec.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/horizon-inputs-base.md:359`；+1 处 | `reports/S-01-prerun-review-r2.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/intraday-bars.md:296`；+1 处 | `reports/T-B134.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/intraday-bars.md:315`；+1 处 | `reports/T-B134b.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/intraday-bars.md:323`；+1 处 | `reports/T-B134b-arch.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/today-view.md:6`；+1 处 | `pages/today/TodayPage` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/today-view.md:170`；+1 处 | `pages/today/todayView` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/trading-calendar-exrights.md:7`；+1 处 | `reports/T-A159.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/contracts/watchlist.md:192`；+1 处 | `auth/body_order` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/coverage-ratchet.md:22`；+1 处 | `reports/T-O104.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/coverage-ratchet.md:26`；+1 处 | `reports/T-O109.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/handover/MAIRUI-USAGE-AUDIT-1208.md:18`；+1 处 | `docs/mairui/endpoints.yaml` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/handover/MAIRUI-USAGE-AUDIT-1208.md:258` | `scripts/ci/tests/test_mairui_endpoints.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/data-validation-handoff.md:131`；+1 处 | `docs/strategies/T-R26/evidence/` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/data-validation-handoff.md:131`；+1 处 | `src/backend/probes/results/` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/grok-1202/ops-templates/README.md:20`；+1 处 | `scripts/OPS-README.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/grok-1202/ops-templates/README.md:22`；+1 处 | `tests/mon-selftest.sh` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/grok-1202/ops-templates/README.md:23`；+1 处 | `scripts/SHA256SUMS` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/board.md:88`；+1 处 | `auth/imports` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/board.md:155`；+1 处 | `probes/results/run-20261101-190106` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/A-08.md:3`；+1 处 | `src/backend/retest/t_r58` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/B-03.md:13`；+1 处 | `frontend/node_modules` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/F-02-stock-sub-pending-checklist.md:21`；+1 处 | `docs/handover/team/tasks/T-B` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:123`；+1 处 | `reports/G-OPS-MAIRUI-FULLMKT-1201.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:133`；+1 处 | `reports/G-DAILYREPORT-108-PLAN-BE.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:198`；+1 处 | `reports/R4-units-work/hsdata.txt:9616-9630` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:423`；+1 处 | `reports/G-ARCH-REPORT-INPUTS.md:11` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:472`；+1 处 | `reports/G-DAILYREPORT-108-PLAN-arch-work/s0.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:667`；+1 处 | `reports/ADMIN-DATA-COVERAGE-20261201.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/G-DAILYREPORT-108-PLAN.md:668`；+1 处 | `docs/strategies/strategy-data-matrix.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/P2N-08-handoff.md:34`；+1 处 | `feedback/core.health/priority_weight` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/P2N-08-handoff.md:34`；+1 处 | `feedback/plans.assess/select_plan` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/P2N-08-handoff.md:38`；+1 处 | `deploy/CI/aia_maint` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-A02.md:14`；+1 处 | `components/bands` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-A06.md:56`；+1 处 | `pages/auth/OnboardingPage.tsx` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-A06.md:58`；+1 处 | `mocks/compliance.ts` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-A14-migrations-backend.md:14`；+1 处 | `docs/tests/frontend/deploy/CI` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-A152.md:3`；+1 处 | `probes/migrations` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-A153.md:15`；+1 处 | `config/plan` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-A41-reproduce.md:75`；+1 处 | `reports/deepseek/T-A41/metadata.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B-probe-codelist.md:10`；+1 处 | `src/frontend/package-lock.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B01.md:5`；+1 处 | `src/backend/probes/results/STOP` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B02.md:315`；+1 处 | `src/backend/migration` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B03.md:34`；+1 处 | `app/auth/risk_assessment.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B05-recheck.md:34`；+1 处 | `probes/README` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B05-run-howto.md:12`；+1 处 | `probes/results` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B10.md:13`；+1 处 | `migrations/versions/0016_` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B16-core.md:68`；+1 处 | `suggestions/daily_reports` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B16.md:17`；+1 处 | `auth/consents.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B16.md:17`；+1 处 | `auth/risk_assessment.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B16.md:68`；+1 处 | `scripts/check_contract.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B49.md:81`；+1 处 | `deploy/docker/cooldown-purge.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B60.md:3`；+1 处 | `reports/T-B61-history/T-B60-misnumbered-20261107.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B61.md:3`；+1 处 | `tests/docs/config/frontend/CI` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B70.md:18`；+1 处 | `tests/docs/frontend/deploy/CI` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B76.md:11`；+1 处 | `reports/deepseek/T-B76/assembly-fixture-metadata.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B77.md:13`；+1 处 | `reports/deepseek/T-B77/aggregation-fixture-metadata.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B80-T-R18.md:12`；+1 处 | `docs/config` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B81.md:11`；+1 处 | `src/backend/probes/results/run-20261107-190759-T-B81` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B84.md:13`；+1 处 | `reports/T-B84-gates.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B86.md:14`；+1 处 | `src/backend/probes/results/T-B86` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-B90-grants.md:4`；+1 处 | `deploy/grants/CI` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F00.md:10`；+1 处 | `src/mock/data.ts` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F00.md:63`；+1 处 | `src/scripts/index.html/dist` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F00.md:68`；+1 处 | `src/frontend/prototype/dist` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F01.md:254`；+1 处 | `src/frontend/node_modules` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F02b.md:58`；+1 处 | `src/frontend/README` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F22.md:13`；+1 处 | `mocks/licence.ts` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F22a.md:11`；+1 处 | `src/frontend/src/mocks/licence.ts` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F28.md:10`；+1 处 | `reports/T-F28-vitest-5runs.log` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-F32.md:6`；+1 处 | `types/react` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O01a.md:65`；+1 处 | `probes/results/x` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O01b.md:105`；+1 处 | `src/backend/probes/common` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O03.md:13`；+1 处 | `deploy/backups` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O09.md:16`；+1 处 | `deploy/secrets` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O11.md:151`；+1 处 | `scripts/ci/__pycache__` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O11.md:198`；+1 处 | `config/aia/secrets` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O16.md:16`；+1 处 | `src/tests` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O19.md:9`；+1 处 | `tests/test_frontend_deploy.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O24-push-upgrade.md:2`；+1 处 | `reports/deepseek/T-O24/draft.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-O37.md:5`；+1 处 | `src/frontend/dist` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-R12.md:3`；+1 处 | `src/tests/deploy/CI/config/plan` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-R12a.md:4`；+1 处 | `src/tests/deploy/config/CI/plan` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-R13-material.md:3`；+1 处 | `reports/T-B59-logs/v5h-fields.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-R65.md:2`；+1 处 | `data/retest-inputs` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T01.md:5`；+1 处 | `src/docs/deploy/CI` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T01.md:40`；+1 处 | `tests/.venv/bin/pytest` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T01a.md:55`；+1 处 | `docs/src` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T20.md:14`；+1 处 | `reports/T-T20-logs/runtime/commands.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T20.md:15`；+1 处 | `reports/T-T20-logs/failures.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T21-20261107.md:17`；+1 处 | `reports/T-T21-logs/commands.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T22-before-closeout-20261108.md:18`；+1 处 | `reports/T-T22-logs/commands.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T25.md:21`；+1 处 | `docs/DB` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T27.md:14`；+1 处 | `tests/node_modules` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T28.md:7`；+1 处 | `src/selfchecks` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-T28.md:13`；+1 处 | `reports/T-T28-logs/commands.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-live-0f8129b.md:46`；+1 处 | `tests/requirements` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T-live-83a031c.md:34`；+1 处 | `components/schemas/ErrorCode` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T003-gaps-catalog.md:3`；+1 处 | `src/backend/probes/results/run-20261101-190106/p11_gaps.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/T003-mairui-capability.md:202`；+1 处 | `src/backend/probes/results/run-20261101-190106/summary.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/p13-signoff.md:2`；+1 处 | `src/backend/probes/results/run-20261107-130324` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-2d46332.md:21`；+1 处 | `deploy/scripts/secret-env.sh:17-19` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-5c282da.md:11`；+1 处 | `signals/CandidateSignalDetailPage.tsx` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-666cd6e.md:16`；+1 处 | `deploy/compose/docker-compose.override.yml` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-7a3e9cb.md:15`；+1 处 | `app/AppShell.tsx` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-7a3e9cb.md:17`；+1 处 | `features/signals/signals.ts` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-T-B03.md:44`；+1 处 | `app/auth/consents.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-T-B03a-B03b-B04a-B16-B45.md:126`；+1 处 | `deploy/nginx.conf` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-T-F02b-F05-F22-F03.md:85`；+1 处 | `scripts/check-dist` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-d0c7ccb.md:11`；+1 处 | `src/frontend/src/features/signals/stateTransition.ts:18` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/review-f72b8c7.md:22`；+1 处 | `scripts/ci/check_contract` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/reports/suggestions-refresh.md:7`；+1 处 | `app/candidates.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/handover/team/tasks/T004.md:5`；+1 处 | `tests/fixtures/broker_txt/README.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui-fit-matrix.md:8`；+1 处 | `reports/T-A136.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui-fit-matrix.md:11`；+1 处 | `reports/T-B140.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui-fit-matrix.md:12`；+1 处 | `reports/T-T81.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui-fit-matrix.md:13`；+1 处 | `reports/T-DATA-SRC.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui-fit-matrix.md:14`；+1 处 | `reports/T-R69.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/COLLECTION-DESIGN.md:7` | `reports/M1208-MR-01-STRAT-endpoint-granularity.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/COLLECTION-DESIGN.md:65` | `reports/RESUME-1208-STRAT-mairui-fullmarket-daily.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/COLLECTION-DESIGN.md:126` | `app/ingest/daily_snapshot_fallback.py:229` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/COLLECTION-DESIGN.md:126` | `src/backend/migrations/versions/0059_mairui_snapshot_daily_bars.py:20` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/COLLECTION-DESIGN.md:126` | `tests/backend/unit/test_daily_snapshot_fallback.py:136` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/COLLECTION-DESIGN.md:209`；+1 处 | `scripts/ci/check_mairui_endpoints.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/PLAN-CAPABILITIES.md:359` | `reports/M1208-MR-01/strat-diff.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/TRACEABILITY-IMPL2.md:674` | `src/backend/app/ingest/daily_bars_gapfill_production.py:70` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/mairui/TRACEABILITY-IMPL2.md:781`；+1 处 | `reports/M1208-MR01-IMPL2.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/n0-evidence-source.md:8`；+1 处 | `app/ingest/daily_bars_gapfill_production.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/n0-evidence-source.md:9` | `reports/P0A-REVIEW.report.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/n0-evidence-source.md:9` | `reports/RESUME-1208-P0AC-REVIEW-arch.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/n0-evidence-source.md:11` | `reports/T-G1208-897-REVIEW.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/n0-evidence-source.md:110` | `reports/T-G1207-AUTO-BACKFILL-REV.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/n0-evidence-source.md:271` | `reports/T-G1208-895-REVIEW.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:65`；+1 处 | `reports/T-R86.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:72`；+1 处 | `app/features/finance_evidence.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:72`；+1 处 | `tests/backend/integration/test_ta199_storage.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:72`；+1 处 | `tests/backend/unit/test_ta199_receipts.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:73`；+1 处 | `app/features/horizon_financial.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:73`；+1 处 | `app/features/horizon_vendor.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:73`；+1 处 | `tests/backend/unit/test_ta199_financial.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:74`；+1 处 | `app/features/horizon_dividend.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:74`；+1 处 | `tests/backend/unit/test_ta199_dividend.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:75`；+1 处 | `app/features/finance_jobs.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:75`；+1 处 | `tests/backend/api_app/test_ta199_horizon_http.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:75`；+1 处 | `tests/backend/unit/test_ta199_horizon.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:76`；+1 处 | `tests/backend/api_app/test_ta199_finance_entries.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:77`；+1 处 | `tests/backend/integration/test_ta199_drill.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:77`；+1 处 | `tests/backend/unit/test_ta199_probes.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-finance-inputs.md:88`；+1 处 | `docs/strategies/T-R86/reference_values.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-next.md:9`；+1 处 | `reports/T-B141-review3.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-next.md:21`；+1 处 | `reports/T-B143.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-next.md:59`；+1 处 | `reports/T-B142-review.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-next.md:60`；+1 处 | `reports/T-A150.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-next.md:163`；+1 处 | `reports/T-R72.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-next.md:275`；+1 处 | `reports/T-A157.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-next.md:305`；+1 处 | `reports/T-A158.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:32`；+1 处 | `deploy/CI` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:40`；+1 处 | `tests/backend/unit/test_p2n01_dimension_mapping.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:47`；+1 处 | `tests/backend/integration/test_p2n02_risk_controls.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:54`；+1 处 | `tests/backend/unit/test_p2n03_tracking.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:61`；+1 处 | `tests/backend/integration/test_p2n04_daily_dimensions.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:75`；+1 处 | `tests/backend/integration/test_p2n06_intraday.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:82`；+1 处 | `tests/backend/integration/test_p2n07_plans.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:89`；+1 处 | `tests/backend/unit/test_p2n08_risk_feedback.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan-phase2-next.md:96`；+1 处 | `tests/backend/unit/test_p2n09_explanations.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:282`；+1 处 | `deploy/runbooks/ingest-failover.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:282`；+1 处 | `deploy/scripts/migrate.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:956`；+1 处 | `app/strategy/registry.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:992`；+1 处 | `data/master/inbox` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:1801`；+1 处 | `shared/user` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:2481`；+1 处 | `docs/data-sources/security_master.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:2510`；+1 处 | `data/master/` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:3576`；+1 处 | `tests/ci/secret_scan` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:3715`；+1 处 | `auth/accounts/imports/trades/portfolio/horizon/candidates` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:3904`；+1 处 | `probes/selfchecks` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan.md:3935`；+1 处 | `tests/selfchecks` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md:229`；+1 处 | `src/backend/migrations/versions/0047_readers_4_p1_versions.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plans/895-SPLIT.md:73`；+1 处 | `tests/backend/unit/test_daily_bars_gapfill_heartbeat.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plans/895-SPLIT.md:75`；+1 处 | `tests/backend/unit/test_daily_bars_gaps_cells.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plans/895-SPLIT.md:130` | `docs/plans/T-A1208-auto-backfill.md:56–58` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/plans/halt-visible.md:25`；+1 处 | `probes/results/STOP` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A150-C2-effective.md:41`；+1 处 | `reports/T-B141-arch.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A158-factors-empty-state-ruling.md:28`；+1 处 | `types/mocks` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A42-review.md:19`；+1 处 | `deploy/tests/docs` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A65-p1p2-merge-plan.md:40`；+1 处 | `reviews/T-A48-horizon-ruling.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A65-p1p2-merge-plan.md:41`；+1 处 | `reports/T-A49.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A65-p1p2-merge-plan.md:64`；+1 处 | `docs/handover/team/reports/T-A48.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A65-p1p2-merge-plan.md:64`；+1 处 | `docs/reviews/T-A48-horizon-ruling.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A65-p1p2-merge-plan.md:96`；+1 处 | `src/backend/.venv/bin/python` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:3`；+1 处 | `src/tests/deploy` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:50`；+1 处 | `src/backend/app/ingest/shared_gate.py:32-51` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:50`；+1 处 | `src/backend/selfchecks/test_tb99_gate.py:139-140` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:52`；+1 处 | `src/backend/app/ingest/send_control.py:36-73` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:53`；+1 处 | `src/backend/app/ingest/live.py:42` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A70-tb99e-0029-review.md:54`；+1 处 | `docs/handover/team/reports/T-B99b.md:15` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A72-0030-backlog.md:27`；+1 处 | `src/backend/app/ingest/certificate_bindings.py:81-82` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-A74-rulings.md:59`；+1 处 | `auth/cache` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-F36b-review.md:91`；+1 处 | `pages/stock/StockTabs` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-F36b-review.md:95`；+1 处 | `pages/today/tView` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-R58b-review.md:16`；+1 处 | `data/tdx-pack` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/T-R58b-review.md:78`；+1 处 | `data/hf-1min/2022plus` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/cross-review-R1-R19.md:95`；+1 处 | `src/backend/migrations/versions/0001` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/cross-review-R1-R19.md:135`；+1 处 | `src/backend/selfchecks/test_tb111_` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/reviews/cross-review-R1-R19.md:238`；+1 处 | `src/backend/selfchecks/test_tb116` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/P2N-R10/horizon_inventory.json:575`；+1 处 | `src/tests/config/deploy` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/S1-7/README.md:6`；+1 处 | `docs/strategies/T-R65/check_sh_st_vs_eastmoney.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/S1-7/asset-map.json:5`；+1 处 | `reports/S1-7-chief-ruling.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/S1-7/asset-map.json:244`；+1 处 | `src/backend/retest/t_r58/judgement.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/S1-7/asset-map.json:255`；+1 处 | `src/backend/retest/t_r58/runner.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/S1-7/asset-map.json:266`；+1 处 | `src/backend/retest/t_r58/runner_data.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R18_source_matrix.yaml:14`；+1 处 | `src/backend/probes/results/run-20261107-190759-T-B81/analysis.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R26/completeness_list.yaml:2`；+1 处 | `docs/strategies/T-R23/known_risk_` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R26/daily_check.py:7`；+1 处 | `docs/strategies/T-R26/evidence/tb86_D1.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R26/daily_check.py:12`；+1 处 | `docs/strategies/T-R26/evidence/tb86_completeness.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R62/README.md:4`；+1 处 | `docs/strategies/T-R60/sampling_plan.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R62/fetch_titles.py:15`；+1 处 | `docs/strategies/T-R61/fetch_titles.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:4`；+1 处 | `data/` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:76`；+1 处 | `tests/backend/retest` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:76`；+1 处 | `tests/backend/retest/test_status_inputs.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:82`；+1 处 | `docs/strategies/T-R65/check_status_inputs.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:83`；+1 处 | `data/retest-inputs/listing_history.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:83`；+1 处 | `data/retest-inputs/st_history.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:84`；+1 处 | `data/retest-inputs/termination_list.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:85`；+1 处 | `data/hf-1min/2022plus/manifest_files.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:86`；+1 处 | `data/hf-1min/raw/metadata/coverage_by_instrument.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/README.md:88`；+1 处 | `data/hf-1min/raw/metadata/market_calendar.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/build_listing_history.py:18`；+1 处 | `data/retest-inputs/delisting_period.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/build_st_history_sh.py:16`；+1 处 | `data/retest-inputs/st_history_sz.csv` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R65/build_st_history_sz.py:7`；+1 处 | `src/backend/retest/t_r58/data.py::load_status_history` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R71/README.md:7`；+1 处 | `docs/strategies/T-R59/daily_retest_readiness.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R79/README.md:32`；+1 处 | `docs/strategies/check_` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/T-R79/benchmark_spec.md:77`；+1 处 | `reports/codex/T-R72/web/txt/hszsdata.txt` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/f23_lexicon_spec.md:5`；+1 处 | `docs/reviews/T-A151-f23-dual-metric-ruling.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/feature_spec.md:10`；+1 处 | `src/tests/deploy/config/plan` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/golden/P2N-R09_README.md:74`；+1 处 | `reports/deepseek/P2N-R09b/review.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategies/security_master.md:113`；+1 处 | `src/backend/probes/results/run-20261101-190106/diff_` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategy-references.md:44`；+1 处 | `data/strategies` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategy-references.md:53`；+1 处 | `docs/market-phase.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategy-references.md:79`；+1 处 | `config/strategy_params.yaml` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategy-references.md:193`；+1 处 | `src/hqCenter` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/strategy-references.md:195`；+1 处 | `data/trigger.json` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:8` | `docs/reviews/DIR-SNAP-FALLBACK.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:38` | `docs/reviews/DIR-INDEX-SECTOR.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:41` | `docs/reviews/DIR-MAIRUI-LIMITS.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:44` | `docs/reviews/DIR-SIMPLIFY.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:169` | `docs/reviews/DIR-P0-C-READONLY.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:232` | `docs/tmux/MR-CALL-COUNT-1208.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:443` | `docs/mairui/DAILY-STOP-FIX.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:530`；+1 处 | `docs/tmux/SYNC-PLAN-NEXT.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:552` | `docs/reviews/ROOT-INDEP-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:565` | `docs/reviews/ROOT-INDEP-2-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:567` | `docs/reviews/ROOT-REDTEAM-INDEP-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:576` | `docs/reviews/UI-WALK-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:588`；+1 处 | `docs/reviews/G1BF-1209-result.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:635`；+1 处 | `reports/BE-A19-verify.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:641` | `docs/tmux/BOARD.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:648` | `docs/reviews/DS-DEADPATH-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:649` | `docs/reviews/DS-LINT-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/DIRECTION.md:650` | `docs/reviews/DS-CHANGELOG-1209.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/contracts/BE-A19-1209.md:210` | `reports/BE-A19-1209/recon-prefix.txt` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/contracts/BE-A19-1209.md:211` | `reports/BE-A19-1209/recon-postfix.txt` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/main:docs/tmux/kimi-send-1208/msg/msg-tb32-baseline.txt:1` | `docs/tmux/TB-31-SYNC-ACCEPT.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G12-RENEW-1209/renew-g12.sh:11` | `reports/UI-PATROL-TRIAGE-1209/sql/renew-sector-close.sh` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G12-RENEW-1209/renew_g12.py:5` | `reports/UI-PATROL-TRIAGE-1209/sql/renew_receipt.py` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:3` | `reports/ROOT-1209/ROOT.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:3` | `reports/ROOT-1209/data-chain.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:22` | `reports/ROOT-1209/data-chain-sql.out.txt:6-8` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:28` | `reports/G1-BACKFILL-1209/g1bf-precheck.sql` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:38`；+1 处 | `reports/DU-1209/DU-1b-impl.md` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:41` | `reports/G1-BACKFILL-1209/g1bf-codes.sql` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:84` | `reports/T-A1208-AUTO-BACKFILL-inputs/TB-09-19-20-21-cards.md:38-40` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |
| `origin/orch/tmux-direction:docs/tmux/ops/G1BF-1209/CARD.md:122` | `reports/G1-BACKFILL-1209/g1bf-readback.sql` | origin/main＋origin/orch/tmux-direction | 否（两 ref 均无） | literal path；按已知源码根/文档根解析后仍不存在 |

## 4. `git show <ref>:<path>` 引用

| 引用出处 | 引用的 ref:path | 是否存在 | 备注 |
|---|---|---|---|
| `origin/main:docs/handover/team/reports/review-457a211.md:3` | `7afbc06:docs/api-contract.md` | 是（路径） | 指定 SHA/ref=7afbc06；SHA 提交存在；路径存在于 origin/main |
| `origin/main:docs/strategies/T-R83/README.md:24` | `dd683be9:docs/strategies/T-R78/horizon_inputs_spec.md` | 是（路径） | 指定 SHA/ref=dd683be9；SHA 提交存在；路径存在于 origin/main |
| `origin/main:docs/reviews/cross-review-R1-R19.md:369` | `713958e:deploy/scripts/wrapup/lib.sh` | 是（路径） | 指定 SHA/ref=713958e；SHA 提交存在；路径存在于 origin/main |
| `origin/main:docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md:697` | `aca999b7:src/backend/migrations/versions/0047_readers_4_p1_versions.py` | 否（路径两 ref 均无） | 指定 SHA/ref=aca999b7；SHA 提交存在；目标默认 ref 路径不存在 |
| `origin/orch/tmux-direction:docs/handover/team/reports/review-457a211.md:3` | `7afbc06:docs/api-contract.md` | 是（路径） | 指定 SHA/ref=7afbc06；SHA 提交存在；路径存在于 origin/main |
| `origin/orch/tmux-direction:docs/strategies/T-R83/README.md:24` | `dd683be9:docs/strategies/T-R78/horizon_inputs_spec.md` | 是（路径） | 指定 SHA/ref=dd683be9；SHA 提交存在；路径存在于 origin/main |
| `origin/orch/tmux-direction:docs/reviews/cross-review-R1-R19.md:369` | `713958e:deploy/scripts/wrapup/lib.sh` | 是（路径） | 指定 SHA/ref=713958e；SHA 提交存在；路径存在于 origin/main |
| `origin/orch/tmux-direction:docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md:697` | `aca999b7:src/backend/migrations/versions/0047_readers_4_p1_versions.py` | 否（路径两 ref 均无） | 指定 SHA/ref=aca999b7；SHA 提交存在；目标默认 ref 路径不存在 |

## 5. 外部/未验证与代码符号（不冒充死文件）

- 外部绝对/相对路径 token：1217 个（去重 token 计数）；Top 前缀：`workspace` 121、`hsstock` 90、`tmp` 76、`bj` 58、`hscp` 41、`strategies` 38、`hsindex` 37、`admin` 34、`api` 34、`..` 34、`hicw` 30、`js` 30、`hslt` 29、`factor` 28、`ht` 21。这些是 `/workspace`、主机路径、外部项目或 URL 路径，未在仓库两 ref 核对，标未验证。
- 无扩展名模块/代码符号（module.symbol）与疑似文档 ID：815 个去重条目；未按 literal 文件路径判死，标未验证。
- 运行时/未跟踪路径：2 个（如 `deploy/env/.env`、`src/backend/.venv`），不是仓库提交文件，标未验证。
- 疑似笔误：3 个（`github/workflows/ci.yml`；按 `.github/workflows/ci.yml` 存在，原文缺前导点）。

## 6. 汇总与未验证

- 扫描 docs 文件：origin/main 920、origin/orch/tmux-direction 908；跳过二进/日志帧 44 个。
- 分支 heads：562；路径 token 核对：命中 8106、literal 死路径 291；`tasks/` 引用 59；远端死分支 44；gitref 死路径 2。
- 未验证：外部/未跟踪路径、无扩展名代码符号与文档 ID、以及 `docs/handover/team/README.md` 的 reports/rules 外部归档清单未逐条列入；未读取私有样本/麦蕊数据/日志原文；未执行任何修复。

## 越界与自述

- 只读：未改实现代码、tests、运行树、容器、.env、密钥、HALT/STOP；未重启、未删数据、未推 main、未开 PR。仅新建本报告并推 `cli/DS-DEADPATH-1209`。
- 未读取密钥、麦蕊数据、私有样本、股东代码、持仓、日志原文；未输出真实证券代码、价格、连接串、证书、口令、Cookie、令牌或环境值。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/方法/各表/未验证/越界/门禁齐全；数字与两 ref 实测一致；无真实证券代码/持仓/价格/连接串/证书。

