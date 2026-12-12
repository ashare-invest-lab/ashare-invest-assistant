# FULLAUDIT-VERIFY-1212｜verify-ai3（第一阶段源码复核＋第二阶段 8080 实测）｜8080@b4034395｜核查时间 2026-12-12 09:21 MST（丹佛）｜DONE（13/13 全验闭环：不一致 7／一致 4／部分一致 2／未验 0；按 DIRECTION 04:55 须 ai.2 异席会签后生效；walk-prep 硬断言 BLOCK 另记，见文末）

- 源码基准：`origin/main@b513e7e1`；核查时间 2026-12-12 05:05 MST（丹佛）。8080 **尚未切树**（`main-live` 仍 `5a37c2b0`，ai.5 待 main 双绿后下 SYNC-1212C 上线令），本阶段未调 `127.0.0.1:8080`、未读凭据。
- 旧基准对照：inventory v2.2 基准 `8080@556c2d1e`（同 `main@57844a92`）；ROOT-1209 基准 `main@e2fc16e4`，其两份文档只存在于 `orch/tmux-direction` 分支 `docs/reviews/ROOT-1209-{plan,page-map}.md`，**main@b513e7e1 无该路径**（`git ls-tree` 0 命中），故本轮根因一律在现源码上重新定位，不沿用旧报告行号。
- 合入现状：#968–#976 全部 MERGED（#969 07:55Z、#970 10:40Z、#971 08:37Z、#972 11:09Z、#973 09:51Z、#974 10:23Z、#975 11:28Z、#976 11:31Z）；#977 OPEN（FIX1@36b211b4 待签）；#978（G3@6299ad4e）、#979（N11b@7bf7a447）Ready。

## 〇、05:11 MST 自查补正（上一轮目录漏检，已改）
- 漏检事实：上一轮对 G2、G1 只在 `workers/`、`cli/` 检索调度，把「S2-T 17:21 自动产因子」与「#964 板块 17:45」都判成「未挂定时」。实际两条调度的**判定逻辑都在 `src/backend/app/ingest/`**，由常驻 ingest 进程 `workers/ingest.py` 每轮心跳调用，属 `ingest/` 目录，本轮已核清并改写下表两行。
- 补正后结论：G2、G1 由「一致（未挂）」改为「**不一致（调度已挂，inventory 结论过期）**」；是否真跑取决于运行态开关与授权回执，留第二阶段实测。
- 组长指出的 `ingest/horizon_vendor_schedule.py` 属实（S2 双阶段调度确在该文件）；但 #964 板块 17:45 的门在 `ingest/sector_close.py:69`（取 `benchmark_close.PROTECTED_END`=17:45），**不在** `horizon_vendor_schedule.py`，两处均由 `workers/ingest.py` 常驻调用（383-388、395-401）。

## 一、逐组源码复核（main@b513e7e1）
| 组 | inventory v2.2 引用 | main@b513e7e1 复核结果 | 结论 | 原因 |
|---|---|---|---|---|
| G13 | `WatchTable.tsx:27-44` 拼「—N 只持仓按盘后快照估值」与 PARTIAL 标签；`pnl_day` 独立基准门 | 该区间现为 `AccountStrip`（21–50 行）：「N 只持仓按盘后快照估值」在 **30**、「—（缺少资产分母）」在 **42**、「—（缺少计算基准）」在 **43**；基准门在 `aggregates/pnl_day.py:182`（基准快照缺少持仓数量）与 **323**（缺少上一交易日资产基准） | 根因一致／行号不一致 | #970 合入后文件改写，行号漂移 |
| G8① | `MarketPage.tsx:126` 传 `initial="1m"` 致指数日 K 断链 | **126 行现为 #974 的 `ic-unit-fold` 折叠**；`PriceChartPanel` 调用在 **MarketPage.tsx:143**，已传 `initial="d" adjust="none"` | **不一致（已修）** | 前端断链已由 G8 小单修复并合入，inventory 结论过期 |
| G8② | `PriceChartPanel.tsx:30 → marketQueries.ts:273-279` 恒先发 `adjust=qfq` | `PriceChartPanel.tsx:30` 仍把 `adjust` 透传 `useBarsWindow`；`marketQueries.ts:273-284` 现有 `forceNone=opts.adjust==='none'`（274）与 `fallbackToNone`（279）双路，`267-270` `dailyQfqUnavailable` 仍只认 `data_status=unavailable`＋`gaps[bars].reason=no_source` | 部分一致 | 调用方已传 `none`，回落判据未变 |
| G8③ | `owned_daily_read.py:376-378` 早退 `adjust_held` | 376–378 现为周线聚合（`context.prec`／`aggregate_weekly`／`selected`）；`adjust_held` 实际在 **207**（`_read_owned_daily_qfq` 内 `_qfq_fallback(content, "adjust_held")`），原因码清单在 31–38 | 根因一致／行号不一致 | #969 周线改动使该区间位移 |
| G8④ | `ReportGapDetails.tsx:148` 残留「财报估值PIT / 」文案 | 全文 grep「财报估值PIT」**0 命中**；148 行现为未立项占位摘要 | **不一致（已修）** | 残留文案已删除 |
| G8⑤ | MSW `handlers.ts:247-265` 假返指数 `d+qfq` 掩盖 | 空池与停牌分支已按 `rawDaily=freq==='d'&&adjust==='none'`（278）区分并在 291/298 回 `adjust:'none'`；非空分支（297）仍直接返回夹具 `res` | 部分一致 | 掩盖风险仅剩非空响应 |
| G6 | `reports/service.py:585` 硬编码 `next_watch: []` | 实际在 **service.py:434**，`next_watch: []` 仍在 | 根因一致／行号不一致 | 文件被 #970/#972/#976 改写 |
| G9 | `ChartPanel.tsx:108-110` 分时标题旁「部分缺失」；`owned_minute_read.py` 缺竞价/单位状态 | `ChartPanel.tsx:108-110` 一致（stale/partial 标签）；后端 `owned_minute_read.py:221` 产 `OPENING_AUCTION_PENDING`、**224** 产 `UNIT_PENDING` | 一致 | 缺口已接入，故标题旁报「部分缺失」 |
| G11 | 写侧 `ingest/index_bars.py:162-163`、读侧 `aggregates/market_overview.py:179,427` 置指数 `amount=None` | 写侧 **162-163 完全一致**（注释「量纲未验证」＋`DailyBar(..., None, None, None, False)`）；读侧 amount=None 实际在 **185** 与 **481**（59 为模型字段） | 写侧一致／读侧行号不一致 | 读侧文件被 #974 改写 |
| G3 | 「未修（周 K `qfq` 刚过双审待实现）」 | main 已有 `_read_owned_weekly_qfq`（**owned_daily_read.py:427**），并在 **538/551** 按 `freq=='w' and adjust=='qfq'` 分派 | **不一致（已实现）** | #969 已合入；SYNC-1212B 走查亦见 w/d 200 |
| G10 | `.BJ` T-A172 门闩；沪深300 `<45` 根；`F25/G-02` 未批 | 门闩后端仍在 `market_overview.py:861-862`／**988-992**（gap key `market.breadth.bj_gate`，文案含「本人池无北交所标的，沪深口径照常统计」），前端 `features/daily/gapFields.ts:100` 识别该文案；45 根与 F25/G-02 属数据/未合入（#977 OPEN） | 门闩一致／余项待第二阶段 | — |
| G7 | `/strategy-instances=0`、3 张知识卡全 `draft` | main 已有 `src/backend/app/cli/seed_shadow_strategies.py`（#976 幂等影子研究播种器）与 `strategy/instances/service.py:87/104` `is_shadow_marked` | 需第二阶段实测 | 播种器已合入，是否已建实例属运行态 |
| G2 | S2-T 自动产因子未挂定时；11-13 早到日线阻断 qfq | **定时已挂**：`ingest/horizon_vendor_schedule.py` `tick()` **247–320**；`close` 相 17:21–17:28:30 在 **262**（`prefetch` 相 15:35–17:00 在 **259**，线限 17:00 / 17:28:30）；常驻调用 `workers/ingest.py:395-401`（`tick_adjustment`，前置 **374** `maintenance and core is not None`、**354** 未 pause）。开关链：①`config.py:531` `vendor_adjustment_enabled=False`（compose **237** `VENDOR_ADJUSTMENT_ENABLED:-false`）；②`tick` **252** 需该开关且 `daily_bars_source=="mairui"`（`config.py:530` 默认 `off`，compose **236**）；③**255** `verification_is_offline()` 须为假；④**269** `_grant()`（**55–59**）读 `/run/aia/receipts/s2-adjustment-<day>.json` 授权；⑤`_window` **130–136** 交易日＋`_authorised`＋`routine_close_pending`＋`_halted`×2；⑥`close` 相 **139–141** `daily_bars_ready`＋`_settled`，**145–146** 须满 120 个交易日，**151–153** 仅沪深码；⑦**283** 当日幂等键（`pipeline_runs` uuid5）、**285–286** `adjustment_sources.check_stop()`＋`egress.check_operator_pause()`。11-13 早到日线阻断仍属 N11b（#979 OPEN） | **不一致（调度已挂，inventory 结论过期）** | 上一轮只搜 `workers/`、`cli/`，漏 `ingest/` 调度模块；是否真跑属运行态（env 值＋回执存在性＋`pipeline_runs` 计数），留第二阶段 |
| G1 | `#964` 板块 17:45 已上线，12-14 起跑 | **板块调度在 `ingest/sector_close.py`**（#964 合入 `41b91759`，实现 `e167314e`）：`COLLECT_AFTER` 取 `benchmark_close.PROTECTED_END = dt.time(17, 45)`（`benchmark_close.py:54`），门在 `sector_close.py:69`（`local.time() >= COLLECT_AFTER`）＋**70** 当日为交易日＋**71** `_owner_allowed`（**51–62**：approved 用户、`active_licence_id` 一致、`not upstream_halted`）；授权回执 `/run/aia/receipts/sector-close.json`（**41–48**）；常驻调用 `workers/ingest.py:383-388`（`tick_sectors`，前置 **374**、**354**）。`api/v1/sector_flows.py:4`「nothing is fetched or scheduled here」仍成立（读侧 API 不调度）。日线终值门 17:45 另在 `cli/daily_bars_backfill.py:40`、`cli/daily_bars_bj.py:50` | **不一致（调度已挂，inventory 结论过期）** | 上一轮漏检 `ingest/`；板块是否已按 12-14 起跑、授权回执是否在位属运行态，留第二阶段 |
| G4 | 缺 17:10 风险快照回执 | 0444 回执读取规则在 `ingest/daily_bars.py:424/487`、`ingest/receipt_metadata.py:239`；是否缺回执属运行态 | 待第二阶段 | — |
| G12 | `#920` 告警底座已上线但 `G12=False` | 开关在 `config.py:492`（仅认环境变量），投影在 `ingest/receipt_metadata.py`（G12-ALERT-1209）；是否开启属运行态 | 待第二阶段 | — |
| G5 | 实库财报/股本版本为 0 | 属数据态，源码无法判定 | 待第二阶段 | — |

## 二、第一阶段小结（05:11 补正后）
- **不一致 5 项**：G8①（前端指数日 K 断链已修，行号与结论均过期）、G8④（残留文案已删）、G3（周 K `qfq` 已由 #969 实现，inventory 仍写「未修」）、**G2（S2-T 17:21 双阶段调度已挂 `ingest/horizon_vendor_schedule.py:247-320`，由 `workers/ingest.py:395-401` 常驻调用）**、**G1（#964 板块 17:45 调度已挂 `ingest/sector_close.py:69`，由 `workers/ingest.py:383-388` 常驻调用）**。
- **根因一致但行号漂移 4 项**：G13、G8③、G6、G11 读侧——旧报告行号不可直接引用，v3 须按本表行号重写。
- **部分一致 2 项**：G8②（回落判据未变）、G8⑤（MSW 非空分支仍可能掩盖）。
- **一致 1 项**：G9。
- **待第二阶段实测 5 项**：G4、G5、G7、G10（45 根与 F25/G-02）、G12。
- **新增待第二阶段的运行态核对（由本轮补正带出）**：G2 的 `VENDOR_ADJUSTMENT_ENABLED`／`DAILY_BARS_SOURCE` 实际取值、`/run/aia/receipts/s2-adjustment-<day>.json` 是否在位、`pipeline_runs` 当日 `daily_adjustment.schedule` 行数；G1 的 `/run/aia/receipts/sector-close.json` 是否在位、`sector_fund_flows` 当日行数与板块数据日期。只出计数与字段名，不打印凭据、金额、真码。

## 三、边界
- 本阶段全程 `git show`／`git grep` 只读，未改任何源码；未调 8080、未读凭据、未打印金额/真码/UUID；0 外呼、0 调麦蕊；临时容器与 /tmp 副本已清零（`ai3-n11b-*` 0 个）。
- 第二阶段（待 ai.5 通知 8080 切至 b513e7e1 后）：boliu 登录态只读实测每组页面与 API，核外呼增量=0，交付本文件终稿与 inventory v3（每行带 8080 版本 SHA、核查时间、接口/页面/文件行号证据、一致/不一致结论及原因），由 ai.3 签注。

## 四、第二阶段实测（8080@b4034395，核查时间 2026-12-12 09:21 MST，ai.3 签注）
- 基准：8080@b4034395（树 436da1ac == `origin/main@d581dabd`，Alembic 0061，6 个 aia 容器 healthy）。旧基准：ROOT-1209=`main@e2fc16e4`（12-09）、inventory v2.2=`8080@556c2d1e`（12-12 00:18 MST）。
- 探针：`done/8080-FULLAUDIT-1212/stage2-prep-ai3.md`（FIX3）实跑 `EGRESS_READ_ONLY delta=0`、`walk_rc=1`——`G8_G10` 中止，原因是其 bundle 抓取不容忍非 200 资产（实测 38 个资产非 200）；该组证据改由 404 容忍等价只读探针补齐，断言口径不变。
- 偏离披露：`stage2-prep-ai3.md` 的凭据键名白名单缺 `AIA_LOGIN_USER`／`AIA_LOGIN_PASS`（凭据文件仅此两键），原样执行必在登录前中止；本次仅放宽该白名单取证据，其余行未改。该文件须补 FIX4。
- 关键实测：G1 板块 `industry`／`concept` 各 200、items=100、trade_date=2026-12-04、资金字段非空；G2 持仓 `d/qfq` 与 `w/qfq` items=0、`data_status=unavailable`、reason=`no_source`，`d/adjust=none` 360 条 fresh，`any_adjust_no_bars=False`，证据表 7 行覆盖 3/3；G4 日报缺口 290（含 limit/amount 56，reason 全 `no_source`）；G5 `financial_report_versions`=1059、`financial_capital_versions`=708、旧表 0；G6 suggestions=0 且 `next_watch` 非空=False；G7 instances=5／simulating=5、cards=3／draft=0；G9 1m 两只 120 条无缺口、一只 0 条 `no_source`，竞价/单位两原因码未触发；G10 indices=6、沪深300 61 根、bj_gate 存在；G11 沪四 amount 非空、深二为空且 2 条单位折叠；G13 实时三口四布尔全 True、日报旧档 `report_archived_before_sync=True`。
- 结论计数（对 v2.2@556c2d1e，09:25 MST 回填 G4／G12 后）：**不一致 7 组**（G1、G2、G4、G5、G7、G8、G10）、**一致 4 组**（G3、G6、G11、G12）、**部分一致 2 组**（G9、G13）、**未验 0 组**。
- 行号复核：第一阶段行号基于 `main@b513e7e1`，本轮已在 `d581dabd` 逐条重核并更新（如 `_read_owned_weekly_qfq` 现为 `owned_daily_read.py:437`／分派 `561`、`next_watch: []` 现为 `reports/service.py:436`、`bj_gate` 现为 `aggregates/market_overview.py:1033`、分时原因码现为 `owned_minute_read.py:222/225`）。
- 边界：内存 CookieJar 用后 `clear()`；0 打印口令/cookie/金额/价格/持仓股数/六位真码/UUID；未调 candidate-signals（只读 `SELECT count(*)`）；未写库、未动运行树与主树 team-b；外呼增量 0。
- 签注：ai.3@b4034395｜2026-12-12 09:21 MST；非作者复核签注位：待 ai.2（Kimi）独立复核会签。

## 五、FIX4 与 G4／G12 运行树回填（2026-12-12 09:25 MST，ai.3 签注）
- `stage2-prep-ai3.md` 升至 FIX4：①凭据键名白名单补入 `AIA_LOGIN_USER`／`AIA_LOGIN_PASS`（原白名单缺这两键，凭据文件仅此两键，原样执行必在登录前中止）；②G8_G10 的 bundle 抓取改为仅容忍 404 非关键资产并显式计数，其余 HTTP 错误照抛，另加 `#976` 研究标签硬断言防「容忍 404 把关键资产一并吞掉」。
- FIX4 原样实跑（8080@b4034395）：`WALK done=True`、`walk_rc=0`、`EGRESS_READ_ONLY delta=0`；`G8` 行 `assets_seen=132`／`assets_404_tolerated=38`、`research_label=True`；13 组与 `N972` 全部出数（`final_evidence_rows=7`）。内嵌 Python `ast.parse` 0 错、`bash -n` rc=0。
- G4 运行树回填（引 `done/8080-FULLAUDIT-1212/g4-g12-runtime-readonly-ai0.md`，ai.0@09:24 MST，首行 PASS）：worker／ingest 的 `mairui-daily.json` 均在固定只读卷、root 0444、非软链、精确六键、`read_grant` 通过 → v2.2「缺 17:10 风险快照回执」过期，改判**不一致**；但日报 290 缺口属 1c 安装前的旧归档，下一开市日 2026-12-14 02:10 MST 采集产出待验。
- G12 运行树回填（同上报告）：api／worker／beat／ingest 四容器 `INGEST_RECEIPT_ALERTS_ENABLED` 均未设置、现役默认 false；容器内 `licences/ingest_status.py` 可读且 `receipt_alerts` 分支与顶层 `alerts` 键在位；未认证 `GET /api/v1/admin/ingest/status` 返 404（线上管理员响应键未探测）→ 与 v2.2 `G12=False` 相符，判**一致**，本组由「未验」转为已验。
- 结论升级：13/13 全验闭环（不一致 7／一致 4／部分一致 2／未验 0），`verify-ai3.md` 与 `inventory.md` 首行由 PARTIAL 升为 DONE；按 DIRECTION 2026-12-12 04:55 MST，该 DONE 须 ai.2 异席会签后生效，ai.3 会签栏仍留空待签。
- 仍存阻断（不因 DONE 抹去）：`walk-prep-kimi.md`（FIX3）`NOV13_QFQ` 硬断言未过、`walkthrough-ai3.md` 首行 BLOCK，真因 `no_source`（S2 因子未产，`VENDOR_ADJUSTMENT_ENABLED=false`）；G2／G3 须另开单。

## 六、ai.2 非作者独立复核会签（8080@b4034395｜2026-12-12 09:36 MST）
- 文档机械核验：两文件首行及 G1–G13 全部 13 行均含 `b4034395` 与丹佛 MST；inventory 每行恰 11 列，统计 `7+4+2+0=13`。`b4034395` 与 `d581dabd` 的树均为 `436da1ac`；ROOT-1209=`e2fc16e4`、v2.2=`556c2d1e`（`57844a92`）旧基准及 ROOT 文档分支归属核对一致。
- 源码核验：以 `d581dabd` 原 blob 逐项核 31 个精确行号及其余区域引用，覆盖 G1–G13；板块调度、周线分派、财报双版本表写入、`next_watch`、指数/分时/BJ、0061 回执与账户基准均实存，无漂移。
- 独立实测：非作者重跑 FIX4，`walk_rc=0`、内层及外层 `BEGIN TRANSACTION READ ONLY` 外呼增量均 `0`；G1/G5/G7 等计数与终稿一致。补充精确压缩 JS 正则核得 `adjust=none=True`、研究标签在场；实时三口 present/default_eq/all_eq/cash_as_of_eq 全 True，沪四出值、深二空值折叠全 True；CookieJar 已清理，未打印敏感值。
- 正式会签：**ai.2@b4034395｜2026-12-12 09:36 MST**。非作者独立复核未发现偏差，同意 inventory v3 首行 `DONE`（不一致 7／一致 4／部分一致 2／未验 0）生效；既有 G2/G3、G4 新日报及 walkthrough BLOCK 后续项按原文继续跟踪。
