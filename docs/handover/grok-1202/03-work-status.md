# ③ 分工、未完单、PR/分支/SHA、依赖顺序、待裁与下一动作

> 快照时间：2026-12-02 约 05:00 北京（附录 A 为 05:06 北京 REST 读取）。截至该时刻；之后以 GitHub 现场为准，本表会过时。**接手第一步：先刷新 PR 表**（`gh pr list` / 各 PR 页）。快照之后已知变化（不回溯改表）：#653 已于 12-02 06:17 北京经评审合入（合入前 head 52efe09d，见 G-REVIEW-656）；§1「架构师等 D-M8-1 r3 复审」之后 r4 已交；附录 A 当时 93 个 open，之后数量与 #652/#654 头可能已变。

## 1. 分工（现行）
| 席位 | 职责 | 当前状态 |
|---|---|---|
| 临时项目总管理员 | 对用户负责；裁定方向、验收；本交接的接收方 | — |
| Grok 编排者 | 分诊、派单、核对、汇总；审 PR 并贴「可合入 @sha8」；经合入队列合入（不手动合并）；对总管理员的指令可质疑 | 在岗 |
| Grok 架构师 | 方案与评审（D-M8-1、I-B1-5、#650 等） | 等 D-M8-1 r3 复审 |
| Grok 运维 | **唯一真实采集负责人、唯一出口**；本机同步、健康、补采滚动执行 | 在跑，见 05 |
| Grok 后端 / 测试 / 代码治理员 / 前端 / 策略研究员 | 2026-12-01 起除麦蕊补全与 108 定稿外不再开实现；后端已撤 INGEST-YIELD 单 | 无下一张 |
| tmux 组（用户本机 WSL，组长 ai.1） | 2026-12-01 起接手除上两项外的实现；只推 `ds/` 分支，普通 merge，不 rebase、不 force | **暂停**（见 §4） |

tmux 窗格分工：ai.0 共享限速器、北交所 I-B1-3；ai.1 组长；ai.2 DOCSLUG、I-B1-4；ai.3 I-B1-1 交易日历、D-M8-1 股本；ai.4 ALIGN（在市名录）、I-B1-5；ai.5 #648、I-B1-2、P-LIMITS。

## 2. 未合入 PR（与本交接相关）
| PR | head SHA | draft | base | 内容 | CI（05:00 北京） | 下一动作 |
|---|---|---|---|---|---|---|
| #611 | adc395b4b172a5c7ae94678bc777df84a1c67f63 | 是 | main | 日线自动补拉（经出箱调度核实缺口） | 25 pass | 先普通 merge main；确认夹具只用虚构代码；CI 绿后编排者审转 ready → mergeq |
| #648 | e57ac7f0b31b6390f06540a1b429d9d831f3aa01 | 是 | ds/g-gapfill-daily（#611 分支） | 沪深日线按股合并缺日、按历史请求页累计预算 | 1 fail（backend-shard 矩阵） | 等 Codex L3 评审 REV-648 结论；#611 合入后改基到 main、重跑 CI、合入；同步本机后运维首个真实小批对账（报实际请求、各日新增、覆盖） |
| #651 | 0453f2dd0ec78d92e24703f80a92fbae3a99dc19 | 是 | main | feature_spec F11→F35 编号更正（:212） | 1 fail（gitleaks+secret_scan） | 已核内容；查清 secret 检查红因后批 |
| #652 | f52c5854201076805fac48385238549fca573d4a | 是 | main | I-B1-1 交易日历入库（不调度），迁移工作号 0050 | 5 fail（backend、shard 0/3/4、gitleaks） | ai.3 归因修复，推前回报 |
| #653 | e2bee792f32981deaf58e304eb81d7d2fa56dca2 | 是 | main | 共享麦蕊出站限额与补采预算（限速器），迁移工作号 0049 | 7 fail | ai.0 修；合入后运维逐档放量 |
| #654 | 7b62cb3d690d659be5f5f8b24f8adcf27649d89b | 是 | main | I-B1-2 后复权日线、因子版本、权息对账，迁移工作号 0051 | 6 fail | ai.5 修 |
| #655 | 748bb825487d1c8387bfb240d4893f8c04ae89d2 | 是 | main | ALIGN：按目标日只读核对在市名录 | 1 fail（gitleaks） | ai.4 |
| #630 | aca999b779531b7df38be70d6b15f9b122d60248 | 是 | be/G-BE-READERS-4 | READERS-4 PR-C 资金流/财务版本表迁移 0047（←0046） | 4 fail | 按 #650 §4 取号；随 READERS-4 链 |
| #642 / #643 | 851a4e5f… / 3c08fbcd… | 是 | be/G-BE-READERS-4 | READERS-4 读本人资金流 / 财务版本 | 各 2 fail（backend、shard 0） | 随 READERS-4 链；#642 base 修由 ai.4 另开 |
| #644 | 8db178e53cce25410702927e7f45792bcf82306a | 是 | main | 同步 t1113 用户长期授权文本（gov/） | 1 fail（gitleaks） | 治理席 |
| #640 | c85891fb1e40df28753c4b65e260e221b0152cd2 | 否 | main | gitleaksignore 豁免 #633 公开文档链接 S1 误报 | 25 pass | 走 mergeq；多个 PR 的 gitleaks 红可能与此有关（未验证） |

全部开着的 PR（93 个：草稿 66、非草稿 27）见文末附录 A，含 head SHA、base、CI 计数与失败项。

已合入（参考）：#650 → main@f26db718（方案 r4，2026-12-02 03:55 北京）；#615 → 9b5fd1df；#608 已合入。

## 3. 依赖顺序
1. 迁移号：按 #650 §4「合入前普通 merge main，取唯一 head 的下一号；禁止多 head、merge revision、rebase、强推」。当前候选：#630=0047（←0046），#539 候选含 0048，限速器 0049，#652=0050，#654=0051。**按真实合入先后重核父版本和重号**，顺序变化时同步下游并重验升降级。
2. 补采链：#611 → #648 改基 main → 本机同步 → 运维真实小批对账。
3. 限速器（#653）合入并同步后，运维才在共享上限 5000/分 下逐档提速（首档 3000），以评审和实装证据为准。
4. D-M8-1：r3 → 架构师复审 → 认可后交 ai.3 实现。
5. G-BE-INGEST-YIELD-1202（见 §5）独立，tmux 恢复后开工。

## 4. tmux 暂停与恢复（t1174）
- **已核停点（t1183）**：五个执行窗格已在用户机 `<团队目录>/cli-queue/done/STOP-1202-0506.*` 写下 STOP 停点文件（2026-12-02 05:06 北京），恢复时以该文件为各窗格断点。文件在用户机，未入 Git（Grok 云端无副本）。
- 组长 ai.1 触发五小时额度上限。界面显示重置 2026-12-02 05:15:57（时区未注明），以实际恢复为准。
- 暂停期间：在途单停在安全断点；待派单留在组长队列；**不直派其他窗格、不换组长**。
- 恢复后：ai.1 核对队列和已完成步骤，从原单断点续办，报一次恢复与接续情况。
- 队列中待办（组长队列文件 cli-queue/）：
  - decide-0430：G-BE-INGEST-YIELD-1202（实现席 + 独立验收席）。
  - decide-0440：D-M8-1 r3 补充裁定。
  - I-B1-5 limit_source 裁定（转 ai.4）。
  - G-BE-READERS-4 回执 04:38 更新，未发后续指令，恢复后一并接续。

## 5. 在途单正文（脱敏）
### G-BE-INGEST-YIELD-1202（来源 t1170/t1172）
- 问题：部署版 ingest 主循环里，日线补采批同步跑满 500 次后才调实时；每批约 31 分钟停掉实时 15 秒 tick、存活文件和心跳。
- 要求：补采分段把控制交还主循环；进度按已提交的行和回执记账，中断续跑不重复请求，已结算数不丢。不改共享上限、不加第二出口，预留/结算账本口径不变。
- 验收（独立验收席，不能与实现同席）：用假上游在补采批中模拟两个时段——①长批未完时实时任务仍按 15 秒周期获调度；②收盘任务准点拿到出口；心跳/存活刷新间隔 <45 秒。先红后绿，只用虚构代码 999991–999995.SH，外呼 0。
- 交付：ds/ 分支草稿 PR；回执含实现席、验收席、PR 号、head SHA、两个时段实测间隔。
### D-M8-1 股本变动历史（来源 t1162/t1167）
- 已定：①拆 `pit_visible_from` 与 `pit_basis`；回填记录也进 PIT，可见时点按披露日或首见日；同日多版和修订各留一版；feature_spec 不改。②删除 `unit_unknown` 与逐行单位守卫；zgb 单位按 spec「股」核；「缺证留空」只指 zgb 缺失、为 '-'、或 <=0。③读端只按 `pit_visible_from <= d` 过滤，`committed_at` 仅作审计。④完全平局（同 bdrq、同 pit_visible_from、zgb 不同且无修订先后）两版都入库，读端返回 null + `data_conflict`；能分先后的取最新可见版。
- 约束（t1162）：复用合法载体，先列现有和缺失证据；禁止加 report_type；禁止以报告期代替变动日；用虚构样例验证。
- 进度：r2 关闭架构师 10 条中的 8 条；**r3 已交（2026-12-01 14:03 MST），架构师复审退回小改**（G-REVIEW-D-M8-1-r3，云端）：单位、历史时间比较已改对；两处阻断——
  - R3-1：r3 删掉了回执存在性门；须恢复「所属回执 committed_at IS NOT NULL」（时间戳只作审计、不与 d 比），并加「回执未提交 → 拒读」用例；
  - R3-2：按主键 (source, source_licence_id, code, bdrq, revision) 同业务键 revision 唯一，「完全平局」不可构造。架构师建议最小修法：读端依次按最大 bdrq、最大 pit_visible_from、最大 first_seen_at 取候选；只有写入时有独立修订证据（is_restated=true 且 supersedes_id 指向同业务键前版）才算修订先后、沿链取新；剩余值不同即 null + data_conflict（用例：999991.SH、bdrq 2026-09-15、两版同 PIT 同首见、zgb 900,000,000/950,000,000）。**此修法须编排者/接手方确认后交 ai.3 出 r4**（待裁）。
### I-B1-5 涨跌停来源（架构师裁定）
- 继续共用 (code, trade_date) 一行；新增可空封闭枚举列 `limit_source`（vendor_instrument / vendor_stopprice / derived_pc / 空）；不拆表、不复用 source；M5 的 is 保留原证并标 U12 未验证；F35/F36 只从 pc 派生。

## 6. 未推工作
- 限速器候选 5baaa984（迁移工作号 0049）已是 #653 head e2bee792 的祖先（git merge-base 核过），即已推；#653 仍草稿、CI 红。
- DOCSLUG（ai.2）未推 PR。
- 运维滚动脚本：脱敏模板已入本目录 ops-templates/scripts/，原件与位置见 ops-templates/MANIFEST.md。
- 已保全为 WIP 草稿 PR（禁止随交接自动合入）：#657 `preserve/r4-egress-63730de4`（R4-EGRESS）、#658 `preserve/bj-bf6dd9c8`（北交所日线 CLI）。

## 7. 待裁项
- D-M8-1 R3-2 平局口径（架构师最小修法，见 §5）是否采纳。
- #657/#658 保全 PR 续做还是关闭。
- #651/#655/#644 等 gitleaks+secret_scan 红因是否同一误报（与 #640 关系），未核。
- 补采「系统自动续跑」是否保留，由后端设计决定（见 05 §6）。
- 北交所 355 只/日无回补路由，待正式路由验收后纳入（t1161）。
- 11-13 以前全市场缺口未核，只登记。

## 8. 审核与合并队列（现场）
- 合入队列 mergeq 在 Grok 云端主机上常驻（每 3 分钟一轮，无模型参与）；05:02 北京最后一轮：#617、#622 缺当前 head 批准跳过，#640 命中敏感路径待人工，#656 草稿跳过，merged=0。
- 主线修复登记（mainfix）：#305、#468、#524、#527、#530（历史登记）。
- 优先队列（priority）：#639、#637、#601、#607、#598、#595、#604、#605、#599、#597（均为已合入的历史项，无现行优先）。
- **Grok 离线后 mergeq 停止**；接管见 06 §4。

## 9. 缺项
- 各 PR 的逐项处置建议：本版只给现场状态和本文 §2 的重点下一动作。

## 附录 A：全部开着的 PR（2026-12-02 05:06 北京，gh api pulls + check-runs）
CI 计数为该 head 的 check-runs 结论计数（success/failure/skipped/cancelled/in_progress 等）。gitleaks + secret_scan 红多为 push 事件的全历史扫描命中 #633 分支已知 S1 误报（见 06 §5），不一定是该 PR 内容。

| PR | head SHA | draft | base | 分支 | CI 计数 | 失败项 | 标题 |
|---|---|---|---|---|---|---|---|
| #656 | `77e40449fe22d88ada9db9c67a6894e6dbde7605` | 是 | main | docs/handover-grok-1202 | failure 1,skipped 12,success 17 | gitleaks + secret_scan | docs(handover): Grok 组交接第一版（2026-12-02） |
| #655 | `748bb825487d1c8387bfb240d4893f8c04ae89d2` | 是 | main | ds/g-master-data-align | failure 1,skipped 10,success 24 | gitleaks + secret_scan | G-MASTER-DATA-ALIGN：按目标日只读核对在市名录 |
| #654 | `7b62cb3d690d659be5f5f8b24f8adcf27649d89b` | 是 | main | ds/g-mairui-b1-2-adjfactors | failure 6,skipped 10,success 19 | backend/backend-shard/gitleaks + secret_scan | M2/M7：后复权日线、因子版本和权息对账 |
| #653 | `e2bee792f32981deaf58e304eb81d7d2fa56dca2` | 是 | main | ds/g-egress-shared-limiter | failure 7,skipped 10,success 18 | backend/backend-shard/gitleaks + secret_scan | 共享麦蕊出站限额与补采预算 |
| #652 | `f52c5854201076805fac48385238549fca573d4a` | 是 | main | ds/g-mairui-b1-1-calendar | failure 5,skipped 10,success 20 | backend/backend-shard/gitleaks + secret_scan | I-B1-1: M1 trading-calendar ingest (not scheduled) |
| #651 | `0453f2dd0ec78d92e24703f80a92fbae3a99dc19` | 是 | main | strat/S-F35-typo | failure 1,skipped 10,success 24 | gitleaks + secret_scan | docs(strategies): feature_spec F11 涨停价编号更正为 F35 |
| #649 | `22ff70a80098b26df40d46c048487b3b334b8c81` | 是 | ds/g-be-dailyreport-p2 | ds/g-be-dailyreport-plimits | failure 3,skipped 10,success 22 | backend/backend-shard/gitleaks + secret_scan | 日报写入收盘涨跌停和近二十个开市日的涨停次数 |
| #648 | `e57ac7f0b31b6390f06540a1b429d9d831f3aa01` | 是 | ds/g-gapfill-daily | ds/g-gapfill-daily-multiday | cancelled 26,skipped 10,success 25 | — | 沪深日线按股合并缺日，按历史请求页累计预算 |
| #647 | `c2330153ad1bb1dc2cda7f3aabfad3ef25506e31` | 是 | ds/g-be-report-wire-r7 | ds/g-be-dailyreport-p2 | failure 3,skipped 10,success 22 | backend/backend-shard/gitleaks + secret_scan | P2：日报复权因子接线与 RSI14 |
| #646 | `b7ba603a3175545235b170069af5e99f502ca80b` | 是 | be/G-BE-REPORT-WIRE | ds/g-be-report-wire-r7 | failure 3,skipped 10,success 22 | backend/backend-shard/gitleaks + secret_scan | #623 r7：日报选价证书边界与 PNLDAY 终版口径 |
| #645 | `4c613c2f0d5843631fd788976bf0eef8661aca96` | 是 | ds/g-be-min1-read | ds/g-be-min-unit-r6p | failure 1,skipped 10,success 24 | gitleaks + secret_scan | MIN-UNIT r6′：当日分钟按抓取截止放行未定稿值 |
| #644 | `8db178e53cce25410702927e7f45792bcf82306a` | 是 | main | gov/t1113-standing-auth | failure 1,skipped 12,success 17 | gitleaks + secret_scan | docs(team): 同步 t1113 用户长期授权（同类本机升级不再逐次请示） |
| #643 | `3c08fbcd8ea94941a2728b4d52df3c497cebf0dd` | 是 | be/G-BE-READERS-4 | ds/readers-4-fin | failure 4,skipped 20,success 42 | backend/backend-shard | READERS-4：读取本人财务版本 |
| #642 | `851a4e5fee570fcec6e3bef1313b0332bf9706a8` | 是 | be/G-BE-READERS-4 | ds/readers-4-flows | failure 4,skipped 20,success 42 | backend/backend-shard | READERS-4：读取本人资金流版本 |
| #640 | `c85891fb1e40df28753c4b65e260e221b0152cd2` | 否 | main | ops/G-OPS-GITLEAKSIGNORE-633 | skipped 10,success 25 | — | ci(G-OPS-GITLEAKSIGNORE-633): 豁免 #633 公开文档链接的 S1 误报 |
| #638 | `562f4eaba2b9ccb4a356e2748c4c5a700e119aba` | 是 | main | strat/data-matrix | failure 1,skipped 10,success 24 | gitleaks + secret_scan | docs(strategies): 策略数据对照四栏表（G-STRAT-DATA-MATRIX，草稿） |
| #636 | `7105701fa118659b93ebc08dd95322032905ecfb` | 是 | main | ops/sync-guard | skipped 10,success 25 | — | ops(sync-guard): SYNC-EXEC 8e99 复盘——同步执行守卫函数与自检（draft） |
| #635 | `2830d5f9c3700be870abd259ecaa737c462e4004` | 是 | main | docs/g-arch-r4-scope | failure 1,skipped 10,success 24 | gitleaks + secret_scan | docs(contracts): G-ARCH-R4-SCOPE 资金流/利润表出口范围、发前授权与发后回执 |
| #634 | `621c5c5f534944ae64119cb97b8780602f989d50` | 是 | main | docs/g-arch-r4-units-followup | failure 1,skipped 10,success 24 | gitleaks + secret_scan | docs: R4-units 跟进（G-REVIEW-633-ARCH）：fit-matrix:32、plan 1386/629/2336（草稿） |
| #633 | `d490cdd7f5e1afe3e768285b8c8e3a1bf0d5428f` | 是 | main | strat/R4-units | failure 1,skipped 10,success 24 | gitleaks + secret_scan | docs(strategies): #622 四表字段单位核对（STRAT-R4-UNITS，草稿） |
| #632 | `edc513c7468c821a206d98cc9c37990d59c4bfc2` | 是 | main | ops/ci-shard-selfchecks | failure 7,skipped 10,success 18 | backend/backend-shard | ci: 把 src/backend/selfchecks 纳入后端分片（draft） |
| #631 | `fa22df05602b5560d5ba53fa2310ea083237bfd2` | 是 | main | strat/S-01-strict-gap | skipped 10,success 25 | — | docs(strategies): S-01 严格时点缺口与最短路径（研究文档） |
| #630 | `aca999b779531b7df38be70d6b15f9b122d60248` | 是 | be/G-BE-READERS-4 | be/G-BE-READERS-4-C | failure 8,skipped 20,success 38 | backend/backend-shard | G-BE-READERS-4 PR-C: P1 资金流/财务版本表迁移 0047（←0046）（叠 #626） |
| #629 | `32c0f5931b45f23386ba88261c045f7f5cbb3134` | 是 | main | ds/tdx-lc1-parquet | cancelled 26,skipped 20,success 46 | — | G-TDX-LOCAL-VERIFY-CONVERTER: offline TDX lc1 Parquet converter |
| #628 | `9d8e45e5fe9d765f73e2e4bc2afb7cd80f569170` | 是 | main | be/G-BE-1130-SE1-B | skipped 10,success 25 | — | G-BE-1130-SE1-B: 11-30 隔离批量补发（冻结目标，双闩拒发） |
| #627 | `1edc8b8470f7249d2b40fecae29cf6eaf05d1f4c` | 是 | main | strat/S-01-sec6 | failure 2,skipped 10,success 23 | backend/backend-shard | docs(strategies): S-01 §6 离线复算摘要（交测试复算） |
| #626 | `9523486baef1fd87c46bb4bc4a7fa1c92ec6ed52` | 是 | be/G-BE-READERS-4-A | be/G-BE-READERS-4 | failure 3,skipped 10,success 22 | backend/backend-shard | G-BE-READERS-4 PR-B: 个股页与日报快照共用 Reader（虚构股四点） |
| #625 | `ea8289e3a62001198fba98f781ab104b33516886` | 是 | main | be/G-BE-READERS-4-A | failure 6,skipped 10,success 19 | backend/backend-shard | G-BE-READERS-4 PR-A: 四工厂接共用读取层 fail-closed 去占位 |
| #624 | `63cee039b4080ed7c354a98ef444a04169c8e727` | 是 | main | ds/min-unit-test | cancelled 30 | — | test(backend): add minute-unit A/B end-to-end cases across ingest, bars API and page series (G-FIX-MIN-UNIT) |
| #623 | `b3de312d9b2fa35c8125fe3e06603707b985a4fb` | 是 | main | be/G-BE-REPORT-WIRE | failure 3,skipped 10,success 22 | backend/backend-shard | G-BE-REPORT-WIRE: 无策略用户 owned 快照 + 日报收盘/成交额/市场缺项/日盈亏接线 |
| #622 | `3e9db4ce56659e90fee166e3c1976dc81ccd4359` | 否 | main | docs/g-arch-readers-4-write | skipped 10,success 25 | — | docs: G-ARCH-READERS-4-WRITE 四表写入链与行业概念表方案 |
| #621 | `8b2f1002a79565df5b9fe23e55878fc325c27e56` | 是 | be/G-DATA-AUTO-GAPFILL-MIN-HIST | be/G-DATA-AUTO-GAPFILL-MIN-HIST-SW | skipped 10,success 25 | — | feat(backend): G-DATA-AUTO-GAPFILL-MIN-HIST 短窗 t878 minute-bars-history CLI (dry-run + one-symbol probe) |
| #620 | `7b1c118517c4b3e17049f0e51ea34b7766b87879` | 是 | main | fe/G-FE-REPORT-CARDS | skipped 10,success 25 | — | feat(frontend): 日报展示时点、三态、缺口归并与旧快照入口 (G-FE-REPORT-CARDS) |
| #619 | `0f8d9be91546c510207977626c829a95c39307c4` | 是 | main | fe/G-FE-MIN-UNIT | skipped 10,success 25 | — | fix(frontend): 分时均价按量单位换算，单位待核不参与提示 (G-FE-MIN-UNIT) |
| #618 | `97fef3427d9ad3f568a12abe70086b41382814ce` | 是 | main | be/G-BE-MIN-UNIT | skipped 10,success 25 | — | fix(backend): t_view 分钟量按数据自洽核定股数因子，单位不明标单位待核 (G-BE-MIN-UNIT) |
| #617 | `3bd84e625b7cdaf903c38c7b785dd6e011252e05` | 否 | main | docs/g-arch-report-inputs | skipped 10,success 25 | — | docs: G-ARCH-REPORT-INPUTS 日报缺口输入口径与数据源 |
| #616 | `5093e70da39ef9ddc19b0b3008fdbf9b8c356f56` | 是 | main | ds/g-gapfill-lists | failure 1,skipped 20,success 45 | trusted main coverage readiness | feat(backend): 按可证额度执行每日名单批次 |
| #614 | `b725ea64ab69a8a51cbd54ee48ccaa8728704478` | 是 | tst/G-DATA-AUTO-GAPFILL-t788 | tst/G-DATA-AUTO-GAPFILL-1500 | skipped 10,success 25 | — | test(backend): 为 t788 自检补北京 15:00 下限 (G-DATA-AUTO-GAPFILL) |
| #613 | `4aaf2c273e798793368f6912410ce8de00cb8fc0` | 是 | main | docs/doc-xvu-1201 | skipped 10,success 25 | — | docs(api-contract): 补登 X-Volume-Unit 响应头契约（DOC-XVU-1201） |
| #612 | `6da858e14223c7cd2d65d7cebf8687268bb1c8e8` | 是 | main | gov/mergeq-unknown-retry3 | skipped 10,success 25 | — | fix(mergeq): mergeable=UNKNOWN 最多等待重查 3 次再跳过 |
| #611 | `adc395b4b172a5c7ae94678bc777df84a1c67f63` | 是 | main | ds/g-gapfill-daily | skipped 20,success 46 | — | 日线自动补拉：经现有出箱调度已核实的缺口 |
| #602 | `e47665d80b217b1f2e326f787853eecd8fdf4c14` | 是 | main | ds/g-be-min1-read | skipped 10,success 25 | — | G-BE-MIN1-READ 接通本人分钟线缓存读取 |
| #600 | `98f0aa4ef6c624998feeaf2a115cc40eb69fdfb5` | 是 | main | ds/g-data-1201-min-audit | skipped 20,success 46 | — | 分钟回填：留存原始响应并记录逐笔请求 |
| #597 | `a819320604c9cdf85370d3f06b97846972bafb4a` | 是 | main | fe/G-FE-MIN1-CHART | skipped 10,success 25 | — | feat(frontend): 分时图展示交易日、末价和量单位，1m 空态对齐未采集 (G-FE-MIN1-CHART) |
| #595 | `1edbacba2ccfd0b4c4a4ec5869210473712d1c76` | 否 | main | tst/G-GOV-MERGEQ-ALIGN-unapproved | skipped 10,success 25 | — | test(mergeq): merge 失败后下一张双签不全不得带合 (G-GOV-MERGEQ-ALIGN) |
| #593 | `5c70f0e24badba433754ecb380c3022586ed097b` | 是 | be/G-DATA-1201-SE1 | tst/G-DATA-1201-SE1-t707 | skipped 10,success 25 | — | test(backend): concurrent two-process SE1 send cap (G-DATA-1201 t707) |
| #589 | `c7bb3be2e6ab379eca15d68c8d255b024c0c2775` | 否 | main | docs/G-DOC-546-ALIGN | skipped 10,success 25 | — | docs(contracts): 103/429 对齐 #546 定时暂停 (G-DOC-546-ALIGN) |
| #584 | `805f38217bfd6fd80ca76f84d79992a6a4113898` | 是 | main | tst/G-REVIEW-580-pg | skipped 10,success 25 | — | test(backend): 补 DELETE 限制重查真实 PG 释放与 remaining 路径 (G-REVIEW-580) |
| #583 | `72ec719a8a0b1c89ebada66d20afd2ff151d2c20` | 是 | main | tst/G-TEST-573-N3 | skipped 10,success 25 | — | test(frontend): G-TEST-573-N3 quote 帧无快照/无效阈值与 Today 页无效阈值断言 |
| #582 | `9849202dd92cea033bb82a55870e2d32c839e381` | 是 | main | fe/G-FE-DAILYUSE-S4 | skipped 10,success 25 | — | feat(frontend): 市场概览指数区说明有无数据和行情时间 (G-FE-DAILYUSE-S4) |
| #580 | `dcb28dfb49f79f82fa49398bd598fd3924eac07b` | 否 | main | docs/G-ARCH-578-CONTRACT | skipped 10,success 25 | — | docs(api-contract): §7.5 /restrictions 三处按实现收口 (G-ARCH-578-CONTRACT) |
| #567 | `e63c376ae9cd7d2f686a256f56fdbef961de0299` | 是 | main | arch/dailyuse-contract | skipped 10,success 25 | — | docs(G-ARCH-DAILYUSE-CONTRACT): 澄清行级 data_as_of 与 SSE quote 恢复口径 |
| #561 | `2b75573e91e68e7bb9b2f3cffc29c6956eb449b9` | 否 | main | docs/g-arch-day-recover | skipped 12,success 18 | — | docs(plans): G-ARCH-DAY-RECOVER 方案稿 |
| #548 | `c8f6019481e9512fc0f7e0f08f4b2f4df98ac9b2` | 是 | main | docs/D1-doc-handoff | skipped 10,success 25 | — | docs(handover): G-ARCH-D1-doc-handoff 交接入口对齐 b556e62c |
| #545 | `b72d170c1c46da3a9f4b0f9418e33cda13a658f1` | 是 | main | fe/G-FE-D1-overview-gap | skipped 10,success 25 | — | fix(frontend): 市场概览 5/5222 不显示成全市场涨跌（G-FE-D1-overview-gap） |
| #543 | `f7f110daf1af52ae03a54f08b596f744c9cccbdb` | 是 | main | be/G-BE-D1-tick-reason | skipped 10,success 25 | — | fix(G-BE-D1-tick-reason): realtime tick warning 补枚举校验后的 reason |
| #542 | `baf23f679eb30ab1e4115a9da315cb6723529abc` | 是 | main | ops/G-OPS-A9-compose | skipped 10,success 25 | — | deploy(G-OPS-A9-compose): 入库 D1 实时覆盖，仅显式 -f 生效 |
| #541 | `f9f41a9eee6513172b5c0f58bb12158cf68e9346` | 是 | main | fe/G-FE-viz-opt | skipped 10,success 25 | — | fix(G-FE-viz-opt): 概览图条旁展示覆盖范围，禁投与账户栏突出已加载状态 |
| #540 | `c2191d163d293cf72264ba91921386100698a29f` | 是 | main | fe/G-FE-watch-sameprice | skipped 10,success 25 | — | fix(G-FE-watch-sameprice): 同价更新后按已提交行定向刷新现价列 |
| #539 | `a3b06f9be7a19b745daada9dda4570817d8b3d22` | 是 | main | be/G-BE-holdings-retire | failure 4,skipped 10,success 21 | backend/backend-shard | G-BE-holdings-retire：持仓不删，retired_at 退役替代 DELETE（契约 holdings-retire） |
| #538 | `aaa17db26c086cf1d52edf64576192fd5bf2e201` | 是 | main | be/G-DATA-C10-master | skipped 10,success 25 | — | G-DATA-C10-master：离线导入交易所公开名单（沪 1/8 JSON、深 1110 tab1；北交所/指数保持关闭） |
| #537 | `5992d063cfa7bc35def69ac44e0873c4047d4483` | 是 | main | be/G-DATA-ovw-limits | skipped 10,success 25 | — | feat(overview): 收盘涨跌停计数 close 路径（G-DATA-ovw-limits） |
| #535 | `9ab7010b77d5c6372133b2ca5e0b400cf74ac582` | 是 | main | cli/pw-495-0 | skipped 10,success 25 | — | PW-495-0 R08：复盘详情区分指标 0 与 null 空态 |
| #532 | `542f105c37331dc9145cf48db892110cda88064c` | 否 | main | docs/G-DOC-refpx-材料 | skipped 10,success 25 | — | docs(G-DOC-refpx-材料): §3.5 参考价材料摘要 / 权威原价版本 / 事件前一日绑定 |
| #525 | `99480e1a86081c3bd2c2c456e387a24cd499f503` | 否 | main | docs/G-DOC-C11UI | failure 1,skipped 10,success 24 | backend | G-DOC-C11UI：资金流水导入页面契约 |
| #513 | `5dce7e75c3cd4a478659ada0369946c9c447a23e` | 是 | main | cli/pw-485-1 | skipped 20,success 46 | — | PW-485-1 实时行情：SSE 心跳与续传窗口改由 config/realtime.yaml 驱动 |
| #512 | `1a847119d167f336b20def2b45c6933c17757be7` | 是 | main | cli/pw-493-1 | skipped 10,success 25 | — | PW-493-1 储备单 R06：将 breaker_cooldown_s 接入实时采集调度 |
| #511 | `8fed8b8250023abc8b6944db461d5763974a5f93` | 是 | main | cli/pw-496-1 | skipped 31,success 69 | — | PW-496-1 储备单 R09：本人日线期望日截止改用已有 FINAL_AFTER（17:10） |
| #507 | `8c5d8ec9f36470c80ae9390644b410a296a2bd36` | 否 | docs/G-STRAT-1128b | docs/G-STRAT-1128c | skipped 10,success 25 | — | docs(strategies): G-STRAT-1128c S-01 影子运行口径稿 |
| #505 | `2337051d9eabf555d90790e95b43914533b4e605` | 否 | docs/G-STRAT-1128 | docs/G-STRAT-1128b | skipped 10,success 25 | — | docs(strategies): G-STRAT-1128b S-01/S-02 补门槛 |
| #504 | `546ed1b6b38ab667bf9b286bb6ea1eb880174b34` | 否 | main | docs/G-STRAT-1128 | skipped 10,success 25 | — | docs(strategies): G-STRAT-1128 日线候选策略盘点与影子运行方案 |
| #503 | `4a9bb733f20bb6318b6c2b390d9cdae4e8b81114` | 是 | main | cli/pw-489-2 | skipped 30,success 67 | — | PW-489-2 实时行情 R02：/quotes 实时优先读 quotes_snapshot，缺失再回落日线 |
| #501 | `92a0487499a944af17919eb9a420828e5d61c654` | 是 | main | cli/pw-492-1 | skipped 20,success 46 | — | PW-492-1 实时行情 R05：采集写库成功后发布 /stream 的 quote 帧 |
| #500 | `074f55c3d2b0ff5d7e4349e013a1664ceb202372` | 是 | main | cli/pw-488-1 | skipped 20,success 46 | — | PW-488-1 实时行情 R01：日线回落 change_pct 四位舍入且 data_as_of=t |
| #480 | `c090ee0e1a3280ddd28098444d13c02ac098e071` | 否 | main | ds/s14-a3-a4-daily-bars-r2 | skipped 10,success 25 | — | ops(M1): gate daily bars and install authorization receipts (clean) |
| #478 | `99cf2bbdeb3bdd02287c2a3db970655de16494ae` | 否 | main | ds/s14-a1-a2-daily-bars | skipped 10,success 25 | — | feat: wire configurable daily bar ingest A1+A2 |
| #445 | `bfec0d7bbba6d76c71d1df8ed9213b31d42ed6f0` | 否 | main | fe/T-F94 | skipped 10,success 25 | — | T-F94: 三页来源可追溯展示（缺证不补零） |
| #442 | `c0ee96c54d6eca06c22d70d51349bda016c1d446` | 否 | main | be/T-B246 | skipped 10,success 25 | — | feat(reviews): T-B246 落地复盘页 RV-04/05/06 后端验收 |
| #441 | `0a212ca8fa2340cee83cdd94e405a9c1fb670a14` | 是 | docs/T-R86r-b | docs/T-R86r-c | skipped 10,success 25 | — | docs(T-R86r-c): T-R86 README 与生成脚本（#249 拆分 3/3） |
| #440 | `cfb5399316c6edd2bbd4e7f9e3295b63bf490547` | 是 | docs/T-R86r-a | docs/T-R86r-b | skipped 10,success 25 | — | docs(T-R86r-b): T-R86 上市清单、来源账本与参考值（#249 拆分 2/3） |
| #439 | `99b9c0e55cca761e44c19f2fd262fad729576b4a` | 是 | main | docs/T-R86r-a | skipped 10,success 25 | — | docs(T-R86r-a): T-R86 交易日历输入切片（#249 拆分 1/3） |
| #426 | `d3b3d3cb7eff9627c1a42eef4d85faf0a34d9386` | 否 | main | tst/T-T131 | skipped 10,success 25 | — | test(T-T131): 补 eventStream 断线轮询启停精确断言 |
| #413 | `0a7ec8095b61e2c755732c0cbb918c784fcc9105` | 否 | main | docs/T-R117 | skipped 10,success 25 | — | T-R117 禁投冷静期规则依据 |
| #412 | `20f2818b6d4cecab4a995c825d840b2a0111128a` | 否 | main | ops/T-O134 | skipped 10,success 25 | — | ci(T-O134): secret-scan PR 新推送取消旧 run |
| #408 | `2ad350fd466e6d4fa90adaf41c5d88fcacaa4392` | 否 | main | docs/T-R116 | skipped 10,success 25 | — | T-R116 复盘页指标口径与出处 |
| #403 | `ce12c6911d3267d5da6b7b394971d9af49bfa441` | 否 | main | docs/T-R115 | skipped 10,success 25 | — | T-R115 未验证参数跟踪验证方案 |
| #401 | `a6e28f77db8cc012e520b5045c38dfd6c3f13671` | 否 | main | docs/T-R114 | skipped 10,success 25 | — | T-R114 T-R112 剩余未验证参数补证追踪 |
| #397 | `d240fdd821f5bcfdfb196f7d680734e8e95f36ca` | 否 | main | tst/T-T120 | skipped 10,success 25 | — | test(T-T120): 实时行情降级场景契约测试 |
| #383 | `77d7151f014ff5c9f2d7863d7e2df07c69484d3d` | 否 | main | docs/T-R112 | skipped 10,success 25 | — | T-R112 主线四功能参数出处核查 |
| #379 | `3942ef0ccaae1e5c2297a289fca12a06d404c7e0` | 否 | main | be/T-B220 | skipped 10,success 25 | — | T-B220: 复盘接口对齐 #349@daefbbe7（含 T-A225） |
| #363 | `eea8a6adf2b1b7f1e560481706bba75de45b9ec5` | 否 | main | tst/T-T112-r5r6 | skipped 10,success 25 | — | test(T-T112): 拆出 R5 重查与 R6 PIT 契约测试（来自 #358） |
| #360 | `ac0de5f9b1989a1085a96eba0d94a46c33548723` | 否 | main | docs/T-R111 | skipped 10,success 25 | — | docs(T-R111): 市场概览三项默认关闭指标出处 |
| #283 | `5c68c65bd701f60240e9f178b7ce04fb2265402c` | 是 | main | comm/ds-grok | success 17 | — | 【通讯通道】DS ↔ Grok 编排者（永不合入） |
