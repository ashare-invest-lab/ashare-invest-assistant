# T-A220「每天可用」里程碑验收清单

## 结论

- **实时行情**：主线已有本人实时读链、日线回落和 SSE，8080 缺 #883 客户端补丁，本人盘中实收与持续更新未验证。
- **市场概览**：概览与板块切换功能已进入 8080 等价树，本人盘中批次、正式日线及页面覆盖未验证。
- **禁投冷静期**：手工限制和 CD-02 已进入 8080 等价树，本人操作与自动止损触发未验证，CD-03 实现和契约待合入。
- **复盘页**：笔记与不可变版本已进入 8080 等价树，本人保存重读与成交证据未验证，实际成交四项结果指标待定稿。

距「每天可用」还差 **估算 9–12 单**，距「彻底完成」还差 **估算 21–30 单**，后者含三块阶段二 **12–18 单**。四项尚未满足日用放行条件，本地栈大同步暂不放行。估算出处为 2026-12-08 `T-A1208-ROADMAP.md`（团队报告，不在仓库）「总评」。

## 一、版本与运行登记

| 登记项 | 2026-12-08 基线 |
| --- | --- |
| 主线 | `origin/main@07c44512`，#891 于 2026-12-07 23:39 MST 合入。 |
| 8080 运行树 HEAD | `main-live@9414a265`，运行树合并提交 `SYNC-MAIN-1207D`，父提交为 `48a61636` 和 `63804ff7`。 |
| 8080 等价主线树 | `origin/main@63804ff7`（#850）。`T-A1208-ROADMAP.md`（团队报告，不在仓库）记录 `git diff --stat 63804ff7 9414a265` 为空。下文「已上 8080」按等价树中的功能代码判定。 |
| 8080 健康读数 | 2026-12-08 北京时间 16:14 只读 GET `/api/v1/health` 返回 `status=ok`、`db/redis/ingest=ok`、`version=0.1.0`，`/version` 返回 200。健康接口仅确认进程和依赖在线，提交号据运行树查证。出处为 `T-A1208-ROADMAP.md`（团队报告，不在仓库）「版本、停采与证据口径」及 [API 契约](../api-contract.md) §7.10。 |
| 8080 构建、迁移与会话 | 镜像构建标识、数据库实际迁移版本、本人真实会话走页均未验证。 |
| 已有 CI 回执 | `T-A1208-ROADMAP.md`（团队报告，不在仓库）在 2026-12-08 登记 `07c44512` 的 CI（48004018986）与 secret scan（48004018908），以及 `63804ff7` 的 CI（47924913470）成功。下列命名用例已核对定义，逐用例实际执行未验证。 |

已合入主线、未进入 8080 的范围由 `git log 07c44512 ^63804ff7` 列出，共 **47 个提交、14 个第一父级 PR**。按合入顺序为 #873、#875、#874、#877、#878、#880、#879、#881、#884、#885、#883、#888、#889、#891。运行代码差异仅 #883（`0ae4ecdd`），变更 `src/frontend/src/api/aggregateQuoteSource.ts`、`src/frontend/src/api/queries.ts`、`src/frontend/src/app/streamEvents.ts`，包括共享的登录后 `/me` 身份复核和特定报价的 stale 恢复。#891 只改测试钩子隔离，其余为文档。出处为 `git diff --stat 63804ff7 07c44512 -- src tests` 及 `T-A1208-ROADMAP.md`（团队报告，不在仓库）。

<details>
<summary>47 个提交的短 SHA</summary>

```text
7b72806a b9deb842 289deb32 d05508b2 a2dc1e35 84908ae0 f05cfa6f ce2ab800
3bd96356 be475d7e 3fb646c5 e040a50a 647d92ca 7083290f 7be417d2 4c31e677
d868d24b 56a095ec 7519d4b6 f617703d 530125d6 e4270df7 3e4ec3cf 337ed6c7
40d411ba c4418893 373198ad dd477d8a 6ed5b2c2 e432462c 6a7813a9 13cf6a21
5c5ece59 c676637b a4c2f464 c3454913 c05bdb08 a1c096f6 0ae4ecdd d7733610
93f9aa11 6f5f6978 953d4bce f799ecf3 147d57ad c5968ed8 07c44512
```

</details>

每次同步登记新的主线 SHA、8080 运行树 HEAD、等价主线树、目标构建标识、健康读取时间与数据库迁移核实状态，并用新旧基线刷新未同步提交、第一父级 PR 和运行代码差异清单。

## 二、四项验收卡

### 实时行情

| 字段 | 登记 |
| --- | --- |
| 功能代码 | #839 RT-01 日线回落涨跌幅、#835 RT-02 项级时点、#846 RT-03 隔离贯通、#850 正式行选择及双时点约束。#859/#864/#853 补报价投影、回退与恢复，#861/#867 补非法输入，#872 补诊断，#883 补及时 SSE 对特定普通实时 stale 的解除。入口为 `src/backend/app/api/v1/quotes.py` 的 `quotes`、`src/backend/app/api/v1/aggregates.py` 的 `terminal`、`today`，以及 `src/backend/app/api/v1/notifications.py` 的 `stream`。 |
| 关键测试 | `tests/backend/unit/test_m1206_rt01_change_pct.py` 的 `test_rt01_intraday_fetched_daily_row_not_promoted_to_formal_close`，`tests/backend/unit/test_rt03_adj01_quotes_pg.py` 的 `test_rt03_quotes_1500`、`test_rt03_quotes_1710`，`tests/backend/unit/test_tt119_daily_usable_http.py` 的 `test_tt119_realtime_quotes_unusable_certificate_cannot_borrow_other_user`，`tests/backend/unit/test_slice1_be3_sse.py` 的 `test_be1_be3_collection_publishes_owner_quote_frame_in_section8_shape`。#883 前端用例见 `src/frontend/src/api/T-M1207-ADJ06-me-blank.test.tsx` 的「M2 登录 200 后仍执行 Cookie 复核并确认 /me 返回的用户」及 `src/frontend/src/app/T-M1207-ADJ06-stream-stale.test.tsx` 的「S2 北京时间同日的及时 SSE 将超龄 stale 解除为 fresh」。 |
| 已上 8080 | **部分**。后端至 #850、原终端和实时客户端在 `63804ff7`，#883 客户端差异见第一节。目标正式构建未验证。 |
| 真实数据可见 | 未验证。缺本人盘中报价连续进展、真实 SSE 实收、旧缓存及量额口径的现场证据。 |
| 验收层级与日期 | 2026-12-08 核对主线源码、用例定义和已有 CI 回执。同日 ADJ06 隔离浏览器 S2 盘中轮询通过。S3 隔离临时构建 `0ae4ecdd` 有重连后补读 304 和游标续传的时序证据，终端截图和修复版整体验证仍待补。出处为 `M1206-RT-03-ADJ-06/S2-intraday.md`（团队报告，不在仓库）「续做复核与总结论」、`M1206-RT-03-ADJ-06/S3-resync.md`（团队报告，不在仓库）「本轮结论」及同组续跑记录。8080 正式构建与浏览器走查未验证。 |
| 本人使用证据 | 未验证。须在目标网关以本人会话查看首次加载、时点与来源、空态、过期和恢复，以及断线后重读。 |
| 在途 PR 与缺口 | #882 正式行接管和零写入批时点校验，#876 HTTP 入站校验，#862 可空字段及空串规则，#870 局部空值清理，#849 跨时区瞬时排序和北京日渲染。#893 为采集恢复回归候选。RT-04 取本人供数实收，X-01 核正式构建和网关。 |

### 市场概览

| 字段 | 登记 |
| --- | --- |
| 功能代码 | #359 契约、#834 MO-02 行业/概念独立加载和空错状态、#836 MO-01 实际入选行情与截至时点、#841 MO-03 正式日线覆盖与缺量额处理。见 `src/backend/app/api/v1/aggregates.py` 的 `overview`、`src/backend/app/aggregates/market_overview.py` 的 `build_market_overview`、`_daily_rows`。板块资金流走独立端点。 |
| 关键测试 | `tests/backend/unit/test_gbe_gap_582_market_overview_pg.py` 的 `test_m1206_mo01_future_peer_outside_market_scope_blocks_legacy_batch_on_pg`，`tests/backend/unit/test_m1206_mo03_daily_rows_pg.py` 的 `test_daily_rows_selects_latest_visible_fetch_despite_insert_order`，`tests/backend/unit/test_tt129_market_overview.py` 的 `test_http_basis_partial_batch_keeps_null_components`，`src/frontend/src/pages/market/m1206-mo-02-sector-kind.test.tsx` 的「M1206-MO-02 概念延迟时不显示行业回执，指数和主宽度仍可读」。 |
| 已上 8080 | **是**。市场页和概览、板块接口功能在 `63804ff7`，共享登录差异见第一节。目标正式构建未验证。 |
| 真实数据可见 | 未验证。正式日线停采见第三节，个人盘中批次、指数、板块回执、资格池覆盖率、实际涨跌停与 regime 供数均待现场取证。 |
| 验收层级与日期 | 2026-12-08 核对主线源码、用例定义和已有 CI 回执。目标浏览器的小样本、空样本、收盘边界、晚到及板块切换走查未验证。 |
| 本人使用证据 | 未验证。须核对本人可见的指数、实际入选样本、覆盖范围、截至时间与缺口。 |
| 在途 PR 与缺口 | #876 涉及市场查询层，#545/#541 是覆盖提示与视觉旧稿，#360 是默认关闭指标出处候选，#832/#642 涉及资金流授权与 PIT。X-01 验收有限且可证的概览范围，完整供数与 BJ 准入另见第五、八节。 |

### 禁投冷静期

| 字段 | 登记 |
| --- | --- |
| 功能代码 | #837 CD-01 同模板原因独立空态、续页和错误处理，#580/#584 删除和连库重判，#842 CD-02 止损事件与冷静期同事务、幂等和交易日历边界。见 `src/backend/app/api/v1/restrictions.py` 的 `list_restrictions`、`create_restriction`、`delete_restriction`，以及 `src/backend/app/risk/events.py` 的 `record`、`configured_cooling_off_days`。 |
| 关键测试 | `tests/backend/unit/test_tt127_restrictions_e2e.py` 的 `test_concurrent_delete_rechecks_and_empty_state_are_http_visible`，`tests/backend/unit/test_tt127_delete_recheck_real_pg.py` 的 `test_tt127_delete_keeps_reason_covered_by_other_restriction_on_real_pg`，`tests/backend/unit/test_m1206_cd02_cooling_off.py` 的 `test_event_and_restriction_same_transaction_rollback`、`test_archive_and_worker_share_episode`。CD-03 专项在 #865，主线同名用例未验证。 |
| 已上 8080 | **是（手工、CD-02）**。#837/#842/#584 在 `63804ff7`。CD-03 **否**，主线实现待合入。目标正式构建与迁移未验证。 |
| 真实数据可见 | 未验证。手工记录依赖本人输入和数据库，可独立于行情。生产止损开关、实际事件及可用日历数据尚无本人证据。 |
| 验收层级与日期 | 2026-12-08 核对手工与 CD-02 源码、用例定义和已有 CI 回执。目标浏览器新增、删除重判、到期重读及 CD-02 自动触发未验证。CD-03 审查进展见第四节。 |
| 本人使用证据 | 未验证。须以本人会话新增、重读、删除并看到候选重判，另核已授权的止损事件与冷静期生成。 |
| 在途 PR 与缺口 | #865 CD-03 实现和 #890 契约定稿草稿待合入并在合成最终 SHA 验证。#541、#413、#363 为显示、规则依据和重查/PIT 旧稿。 |

### 复盘页

| 字段 | 登记 |
| --- | --- |
| 功能代码 | #349/#356/#362 接入复盘、pending 和证据可见性，#840 RV-01 冻结本人可见成交及提交证据并支持纯证券笔记，#838 RV-02 加判断标注和并发草稿交互，#858 补空值和编辑边界。见 `src/backend/app/api/v1/reviews.py` 的 `create`、`revise`、`version_detail`，以及 `src/backend/app/reviews/service.py` 的 `_visible_trade_rows`、`_new_version`。 |
| 关键测试 | `tests/backend/unit/test_tt128_reviews_e2e.py` 的 `test_versions_keep_old_snapshot_metrics_and_evidence_frozen`、`test_import_commit_visibility_and_pit_do_not_make_zero_samples`、`test_timeline_separates_simulated_tracking_from_actual_trade_evidence`，`tests/backend/unit/test_m1206_rv01_review_frozen_evidence.py` 的 `test_rv01_save_first_and_next_paired_versions_without_market_reads`、`test_rv01_security_note_without_account_or_trades_survives_detail_refresh`。 |
| 已上 8080 | **是**。上述代码在 `63804ff7`，目标正式构建未验证。 |
| 真实数据可见 | 未验证。纯证券笔记可不填账户或成交。实际证据依赖本人导入、匹配与按时点可见，现有笔记、已提交导入和数据齐全性待核。 |
| 验收层级与日期 | 2026-12-08 核对主线源码、用例定义和已有 CI 回执。目标浏览器新建、刷新、修订冲突时保留草稿及历史版本重读未验证。 |
| 本人使用证据 | 未验证。须核实本人保存、修订、重读旧版及真实导入证据可见性。 |
| 在途 PR 与缺口 | #442 开放、非草稿，为 RV-04/05/06 的未合入候选。#379/#408/#535 为接口、指标及零与空值的旧草稿。#865 可能影响上游建议和草案引用，复盘版本接口可单独验收。 |

## 三、实时与概览共用时点矩阵

时点口径以主线 [API 契约](../api-contract.md) §1、§7.3、§8 为基线。下表登记主线行为与待验收差异，各场景的 8080 本人现场结果均未验证。

| 场景 | 实时与概览共用判据 | 基线或待核证据 |
| --- | --- | --- |
| 空态 | 无可用本人证书时不借证书、不展示旧价。无合格行情用 `unavailable`、缺值和相应 gap。持证缺缓存的 `/quotes` 现行使用 `not_yet_published`，概览可保留指数主数据卡片并给 `no_source`，概览读取不入队。 | #835/#878、API §7.3、[市场概览契约](../contracts/T-A219-market-overview.md)§8。 |
| 旧缓存 | 有合格旧值时显示 `stale` 和原行情时间，同一响应按实际使用数据计算截至时点，缺组件保留 `partial` 或相应缺口。 | `src/backend/app/marketdata/quotes_read.py` 的 `read_quotes`、#836/#883。 |
| 停采 | 按数据集登记停采及最后回执，行情读取继续遵守本人缓存、时点和空态规则。 | 日线、实时登记见下表。#875/#879 已落停采观测契约，ready 扩展与普通用户 `GET /ingest/status` 待实现。 |
| 跨时区 | 严格解析带偏移时点，按同一瞬时排序，按北京时间判交易日。服务端零容差，SSE 客户端接收钟容差为 +5 分钟，依据和部署钟差未验证。 | API §1、§8，`src/frontend/src/app/streamEventTime.ts` 的 `isTrustedEventTime`。#849 排序与北京日呈现、#876 HTTP 入站校验待合入。 |
| 15:00 与正式行 | 以行自身交易日北京时间 15:00 为盘中边界，收盘前取得的行不能随墙钟过 15:00 获得收盘资格。日线状态帧有写入批的采集时点须严格晚于 15:00，收到帧后按正式读口重读。 | #850、API §8。日线与实时实收见下表，正式行接管加固见 #882。 |
| 17:10 日快照 | HTTP 正式日线要求 `fetched_at` 不早于行自身交易日北京时间 17:10 且已到查询 `as_of`。本人日快照当日行另受 [日线快照契约](../contracts/daily-snapshot-from-bars.md) §10 J14 的 17:10–17:30 窗口约束。终值凭 REST 核证。 | `src/backend/app/marketdata/daily_finality.py` 的 `FINAL_AFTER`、`final_daily_bar_clause`，`src/backend/app/marketdata/quotes_read.py` 的 `_daily_closes`，`src/backend/app/aggregates/market_overview.py` 的 `_daily_rows`。 |
| PIT 与晚到 | 行情观测时间与采集时间均不得晚于查询截止，概览按可见批次与实际参与样本计算截至及覆盖，晚到数据仅在到达可见后纳入。资金流独立核 PIT。 | #836/#841/#850，第二节时点和批次用例，资金流供数见 #642。 |
| 合法 SSE JSON `null` | 主线 `quotePatch` 已接纳 `change_pct=null`、`amount=null`，个股旧值被清空时也清原收盘证据及 `quotes.close_pending`。价格空值清旧价、空简称拒收及满足等值条件时保留收盘证据为待交付行为。概览按自身 HTTP 字段与缺口验收。 | `src/frontend/src/app/streamEvents.ts` 的 `quotePatch`，API §8、§9.1，#862/#870 待合入。 |
| 断线补读 | 终端与今日断线按至少 15 秒间隔带 ETag 补读，支持 `Last-Event-ID` 在保留窗口续传。游标未知或过窗触发 `reset` 后全量 REST 重读。概览另核断线期间的缓存呈现与恢复后的 HTTP 样本。 | API §8，第二节 ADJ06 隔离回执。8080 本人端到端补读未验证。 |

| 数据集 | 最后可证实回执 | 停采与恢复状态 |
| --- | --- | --- |
| 正式日线 | 最后可核证的现场记录为 `mairui-daily-bars` HALT，原因 `limit_103_or_429`。最后成功的同许可采集回执及日期未验证。 | 最后可核证状态仍未清。2026-12-08 北京时间 12:46，t1828/t1834u 授权本次 TB-09 正式清闩。清闩执行回执、库内状态及之后同许可采集回执未验证，授权后的闩状态与恢复未验证。出处为 `T-A1208-ROADMAP.md`（团队报告，不在仓库）「版本、停采与证据口径」。 |
| 盘中实时 | 本人实时实收的最后回执、时点及连续更新未验证。2026-12-08 ADJ06 S2/S3 为隔离浏览器回执，出处见第二节「实时行情」。 | 盘中实时停采及恢复状态独立核证，目前未验证。出处为 `T-A1208-ROADMAP.md`（团队报告，不在仓库）「实时行情」。 |

## 四、冷静期与复盘专项登记

| 冷静期范围 | 功能与现状 | 合成最终 SHA／测试实际执行／最终签字 |
| --- | --- | --- |
| 手工限制 | #837/#580/#584。本人列表、新建、到期、删除及候选重判可以独立走查。 | 等价树 `63804ff7` 收录实现。目标验收合成最终 SHA、逐用例实际执行和本人最终签字均未验证。 |
| CD-02 止损冷静期 | #842 事务、幂等与日历边界。`config/risk_controls.yaml` 的 `cooling_off_after_stop` 默认关闭，`days=3`。生产开关、N 的适用依据、事件及日历可用性未验证。 | 等价树 `63804ff7` 收录实现。目标验收合成最终 SHA、隔离 PG 用例实际执行和最终签字均未验证。 |
| CD-03 | #865 同批次候选归档、符合条件的原草案恢复、统一锁序及保存点复核，#890 契约定稿草稿。两者待合入。 | `8c26fc4d` 复审关闭了旧头 `bea0145e` 的当轮专项阻断，#890 引用该头 CI 47983104495；但随后 `T-T1208-CD03-COVER.md`（团队报告，不在仓库）的架构复核（对象同为 `8c26fc4d`）判定 7 条覆盖缺口（021、022、023、083、097、118、124）挡 #865 合入，已派测试补进 #865 分支。截至 2026-12-08 01:40 MST #865 头为 `b5910dd4`，这 7 条是否已补齐、同头 CI 48018073958 结果均未验证。#865 与 #890 合成最终 SHA、该 SHA 的专项/隔离 PG 和 CI 实跑结果、最终签字均未验证。出处为 `T-T1208-CD03-COVER.md`（团队报告，不在仓库）「架构复核」、`M1206-CD-03-review-arch.md`（团队报告，不在仓库）对应复审及 `T-A1208-ROADMAP.md`（团队报告，不在仓库）。 |

| 复盘范围 | 当前基线 | 待核证据 |
| --- | --- | --- |
| 笔记与版本 | #349/#356/#362/#840/#838/#858。支持纯证券笔记、整体替换、乐观并发和不可变版本，按提交与可见时点冻结本人证据。未能证明导入提交时保留 `trades.import_commit_unproven`。 | 本人保存、刷新、修订冲突、历史版本和证据重读未验证。 |
| 模拟跟踪引用 | 已有 T+1/5/20 模拟链路，见 `src/backend/app/tracking/engine.py` 的 `evaluate`、`src/backend/app/tracking/service.py` 的 `run_one`、`view`，及 `tests/backend/unit/test_tt128_reviews_e2e.py` 的 `test_timeline_separates_simulated_tracking_from_actual_trade_evidence`。 | 本人连续结果、建议与策略版本引用、基准和 PIT 重放未验证。模拟跟踪与实际成交证据独立呈现。 |
| 实际结果指标 | `holding_return`、`benchmark_return`、`excess_return`、`max_drawdown` 口径未定稿，保留 `value=null`、`n=0`、`small_sample=true` 和逐项 `outcome_metrics.<name>/no_source`。出处为 API §7.8.4、`src/backend/app/reviews/service.py` 的 `_compute_outcome_metrics`。 | 口径定稿、本人真实样本、导入证据与版本接线均待验收。 |

## 五、开放单、责任与解阻证据

下表按交付角色登记责任，实际签字以对应工单和验收回执为准。

| 开放单 | 责任 | 解阻证据、本人核验及授权 |
| --- | --- | --- |
| RT-03 后续 #882/#876/#862/#870/#849 | 后端、前端与验收 | 固定 SHA 的正式行接管、畸形输入、合法空值、跨时区和恢复回归。本人走查纳入 X-01。 |
| RT-04 与正式日线恢复 | 授权运维、供数与验收 | 分别取得本人实时批次、连续更新与 SSE，及正式日线同许可回执和闩状态。TB-09 有本次清闩授权，执行与采集恢复未验证。真实采集和清闩按第七节审批，#893 归恢复回归。 |
| 停采可见性 #875/#879 | 后端与运维 | ready 与普通用户状态读口的接线、权限、原因和时点可重读证据。本人可核与行情标签的一致性。 |
| 概览样本与来源 | 市场数据、前端与验收 | 核指数、实际资格池、批次、板块来源与缺量额。#832/#642 的出口授权与资金流 PIT 各留证据。本人确认可证范围与展示，真实出口按第七节。 |
| CD-03 #865/#890 | 契约、后端、测试与架构复核 | 两方合成最终 SHA，按第四节登记专项、隔离 PG 和 CI 实跑及签字，补同刻跨轮 T-B1208-CD03-TIE 证据。本人查看候选归档与草案恢复，生产开关或扩权依授权执行。 |
| X-01 四页正式构建与网关 | 构建交付、验收与用户本人 | 固定构建、确认迁移，在实际网关完成本人走查四卡场景并按第六节签字。若涉及生产部署，走第七节授权。 |
| 供数扩展 | 供数与授权运维 | 全市场恢复及 BJ 准入须按唯一写入口及门闩验收，相关草稿 #761/#686/#664。个人日用概览可按可证的有限覆盖验收。 |

阶段二按 `T-A1208-ROADMAP.md`（团队报告，不在仓库）「第二阶段余量」登记，估算沿用报告。

| 大块 | 估算 | 责任与解阻证据 |
| --- | --- | --- |
| 知识卡转规则与启用 | 4–6 单 | 策略、验证与用户本人。H-01、S-01、W-01 规则版本与夹具对齐，补 G1–G7 和模拟隔离回归。真实导入、G7、生产启用未验证。启用策略须用户本人批准。 |
| 内部回测闸刀 | 4–6 单 | 研究、后端验证与用户本人。T-A213 待本人拍板，须冻结数据、卡片和 OOS，补 PIT 回放、成本、可成交性、可重现证据与 G6 接线。启用及 OOS 方案由本人拍板。 |
| 建议跟踪与实际成交复盘指标 | 4–6 单 | 跟踪、复盘与验收。闭合模拟结果时点、基准、重放与读链，定稿实际指标并按版本接通本人证据、冻结历史快照。两路实联以及本人结果未验证。 |

## 六、放行判据

在固定的目标构建和迁移基线上，四项逐项记录 `功能存在 / 真实数据可见 / 本人验收` 的结论、日期和回执。功能以已合入契约、源码及目标用例实跑核实，真实数据以本人会话中的合法来源、时间及实际可见记录核实，本人验收以四页目标网关走查和本人签字核实。合入 PR、通用 CI、隔离浏览器和健康检查各自作为对应层级证据。

| 项目 | 功能存在 | 真实数据可见 | 本人验收 |
| --- | --- | --- | --- |
| 实时行情 | 主线是，8080 部分。见 #850/#883 及第二节。 | 未验证。见第三节实时实收登记。 | 未验证。待 RT-04 与 X-01。 |
| 市场概览 | 是。见 #359/#834/#836/#841。 | 未验证。待本人批次、指数、板块和可证覆盖回执。 | 未验证。待 X-01。 |
| 禁投冷静期 | 手工、CD-02 是，见 #837/#584/#842。CD-03 待 #865/#890。 | 未验证。待本人记录、止损触发和日历证据。 | 未验证。待 X-01 及第四节专项签字。 |
| 复盘页 | 笔记与版本是，见 #349/#356/#362/#840/#838/#858。实际指标见第四节。 | 未验证。待本人笔记版本或可见导入证据。 | 未验证。待 X-01。 |

本地栈大同步须完成上述登记及四页正式构建和网关验收。目标测试须留下 15:00、17:10、PIT、证书隔离、前视排除及缺口处理的可复现断言，验证概览空态、批次键、`MarketBasis` 计数和复盘 pending 缺口。BJ 默认拦截、Decimal 单位及写入口按第八节把关。未验证参数保持关闭或 `null + gap`，仓库无真实交易数据、证书或个人信息。交付版本须通过 `git diff --check`、`python3 scripts/ci/check_contract.py`、目标后端/前端测试和 secret scan。验收夹具只用虚构数据，涉及生产操作时按第七节留授权与执行凭据。

## 七、需用户本人确认

- 真调麦蕊按 [threat-model](../threat-model.md)「硬红线」两列表审批；切 live（`MAIRUI_MODE=live`）和打开盘中定时器是否属该表「启用策略」未验证，未证实前须用户本人明确批准。未批准时保持离线 replay，live 关闭。（现行口径见 [threat-model](../threat-model.md)「硬红线」）
- 本人查看四页真实浏览器布局、空态、`stale`、`partial`、`unavailable` 标签和图表可读性。
- 删除用户数据须用户本人明确批准；真实证书行情验证、真实持仓导入、解除 HALT 或 `backfill --apply` 按 [threat-model](../threat-model.md)「硬红线」两列表及其 HALT 段审批；其中真实证书行情验证、真实持仓导入是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准。`backfill --apply` 是否属该表「`--apply` 续批」未验证，未证实前同样按该表「超出本人已批范围或条件的扩权」须用户本人批准。（现行口径见 [threat-model](../threat-model.md)「硬红线」）
- 真调麦蕊按 [threat-model](../threat-model.md)「硬红线」两列表审批后开启；`MAIRUI_MODE=live` 和盘中定时器是否属该表「启用策略」未验证，未证实前仅在用户本人明确批准后开启；未批准时离线 replay。（现行口径见 [threat-model](../threat-model.md)「硬红线」）

生产操作授权沿用 [threat-model](../threat-model.md)「硬红线」两列表。

| 可由编排者代批的事项 | 须用户本人批准的事项 |
| --- | --- |
| t1119/t1120 核定范围内的全市场麦蕊补全、真调麦蕊、#639 已批升级、按卡清闩和冻结、`--apply` 续批。国内服务器生产部署（先备份、可回滚）依「11-16 05:44 MST 红线审批委托」。由编排者登记范围、固定版本、唯一运维出口、限额、闩与回退条件，依既有授权执行，无须再次向本人索批。 | 删除用户数据、花钱、以用户名义对外发送、恢复外网出口、启用策略，以及超出本人已批范围或条件的扩权。 |

**HALT 永不自动清除。** 人工清除 HALT 按上表批准：已知 HALT 事件须由授权运维按既有 runbook 人工清除，清闩凭据只认维护审计＋用户本人批准记录；依 t1120 按卡清闩、冻结的，以该本人授权和对应执行卡为批准记录，无须再次向本人索批；超出执行卡的清闩须用户本人批准。出处为 [threat-model](../threat-model.md)「硬红线」。

## 八、未验证参数

| 参数 | 保持方式与依据 |
| --- | --- |
| U1/U4/U8 字段、单位、覆盖、涨跌停与实时 `tv` | 未获证实的字段、量额单位、累计语义、覆盖和涨跌停来源维持 `null` 或 `enabled=false`。#347 为历史候选，概览使用 #359 及后续已合入的市场概览口径。 |
| F25/G-02 regime、参考区间、覆盖率 | #359 已合入，门控仍关闭，`regime=null`、`regime_position_range=null`，保留 `market.regime/no_source`。窗口、阈值、防抖、最小有效样本和真实覆盖未验证。出处为 [市场概览契约](../contracts/T-A219-market-overview.md)。 |
| BJ 双源同日 20 码门闩 | 默认拦截。共同单日至少 20 个不同合法代码，两源同码同日，任一来源停牌或零量均排除。原始麦蕊手量 ×100 与 tdx 股量用 Decimal 精确相等，原始证据与转换链可追溯，已为股的量不再乘 100。所有来源经 `src/backend/app/marketdata/daily_bars.py` 的 `upsert_daily_bars` 并过闩，确认只限当前进程或会话、失败即清旧放行、回滚不得恢复，SQL 确认不授权直接写表。#182 的 `docs/T-A172` 分支 `docs/contracts/daily-bars-source.md` §10 契约待合入，主线既有旁路收口及准入验收未完成。出处为 [threat-model](../threat-model.md)「写库门闩」。 |
| F21 资金流可见时点 | 板块页面和独立端点已有代码，资金流真实 PIT 未验证。未满足 PIT 时保持 `items=[]` 或字段 `null` 加 `no_source`。#352 为旧候选，后续供数见 #832/#642。 |
| 复盘四项结果指标 | #349/#356/#362 已合入，指标定稿仍待完成。保留第四节的 `null + gap`、`n=0`、`small_sample=true`，已提交成交数不直接当作指标分母。 |
| 冷静期参数和运行条件 | CD-02 仓库默认关、`days=3`。生产 N 的研究依据、看门狗与吞吐、关联入口统一时钟、前端模拟对齐仍未验证，见第四节及 #890。 |
| 实时接收时钟 | SSE 客户端 +5 分钟容差的取值依据及部署钟差未验证，HTTP 等价入站校验待 #876。出处为 API §8。 |

## 九、历史基线

| 历史记录 | 当前登记 |
| --- | --- |
| #359（`77ce1235`） | 已合入市场概览契约。旧版待合入的字段、空态、批次键和 `MarketBasis` 改由第二、三节登记实现与待验收项。#280 是历史草案。 |
| #349（`6de08f5f`）、#356/#362 | 已合入复盘、pending 与证据可见性。旧版曾引用 #349 草稿头 `3d93af9c`；现以 API §7.8.4 和第四节为准。 |
| #333、#347、#352、#335 | 分别保留为复盘页跟进、实时字段与单位候选、资金流 PIT 候选、策略历史记录。当前日用状态见四卡及未验证参数。 |
| #833（基线 `42d2289b`） | 旧版派单曾列 11 单，后续合入及待验收进展按 `T-A1208-ROADMAP.md`（团队报告，不在仓库） 2026-12-08 的四项表、总评和阶段二表登记。 |

## 十、可复现验收步骤

以下各项使用虚构夹具或 mock 栈。标为「需真 PG」的用例使用隔离 PostgreSQL 测试库；另需 Redis 的用例使用隔离 Redis。验收预期按 `origin/main@07c44512` 的实现和测试静态核对，所列命令的执行结果及 8080 本人现场结果均**未验证**。以下后端入口统一省略 `/api/v1` 前缀。使用已批准的测试用户登录会话，写请求携带与会话及 Cookie 一致的 `X-CSRF-Token`，预期 200 的首次读取不发送 `If-None-Match`。

1. **页面路由。** 访问以下四个前端页面，期望页面 HTTP 200。分别核对对应主读 API 的 200 和响应字段。
   - `/terminal` → `GET /terminal`，断言 `rows` 为数组。前端见 `src/frontend/src/api/queries.ts` 的 `useTerminal`。
   - `/market` → `GET /market/overview`，断言存在 `trade_date`。前端见 `src/frontend/src/api/marketQueries.ts` 的 `useMarketOverview`。
   - `/restrictions` → `GET /restrictions`，断言 `items` 为数组。前端见 `src/frontend/src/api/restrictionQueries.ts` 的 `useRestrictions`。
   - `/reviews` → `GET /reviews`，断言 `items` 为数组。前端见 `src/frontend/src/api/reviewQueries.ts` 的 `useReviews`。

   API 用例见 `tests/backend/unit/test_tt119_daily_usable_http.py` 的 `test_tt119_terminal_without_account_or_rows_is_fresh`、`test_tt119_market_overview_empty_shape`、`test_tt119_restrictions_empty_list_shape`、`test_tt119_reviews_empty_http_matrix_cell`。前端 mock 渲染见 `src/frontend/src/app/routes.test.tsx` 中「终端：三栏 + 底部面板、分隔条、恢复默认布局按钮、候选信号卡共识条」「/restrictions 渲染真实限制页」「/reviews 及详情渲染真实页，不回退占位」。市场页组件在概念请求延迟时的显示见 `src/frontend/src/pages/market/m1206-mo-02-sector-kind.test.tsx` 中「M1206-MO-02 概念延迟时不显示行业回执，指数和主宽度仍可读」。四页逐一断言页面 HTTP 200 并联查对应 API 的浏览器端到端用例**待新增**，联验结果**未验证**。

   ```sh
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_quotes_empty_s3.py tests/backend/unit/test_tt119_daily_usable_http.py -q
   pnpm -C src/frontend test src/app/routes.test.tsx src/pages/market/m1206-mo-02-sector-kind.test.tsx
   ```

2. **实时行情。**
   - `GET /quotes?codes=999991.SH` 使用已录入隔离证券主数据的虚构代码，期望 200。缺少 `codes`、空值或格式错误期望 400，格式合法但主数据未收录期望 404。有合格报价时验 `items[*].price`、`items[*].data_as_of`。空态在对应 `items[*]` 验 `data_status="unavailable"`、价格和时点为 `null`，以及 `gaps[*].reason`。持证但无可用报价或合格日线回落时为 `not_yet_published`，本人证书不可用时为 `data_licence_unavailable`，识别到停牌时为 `suspended`。
   - `GET /terminal` 无必填查询参数，`scope` 默认 `all`，`account_id` 可省略。用 `GET /terminal?scope=watchlist` 选取含虚构证券的自选夹具，期望 200，有合格报价时验 `rows[*].quote.price`、`rows[*].quote.t` 和行级 `rows[*].data_as_of`。无合格报价的行验 `quote=null`、`data_status="unavailable"`。本人证书缺口在响应顶层 `gaps` 检查。无持仓夹具用 `scope=holdings` 验 200、`rows=[]`、顶层 `data_as_of=null`。
   - `GET /stream` 无必填查询参数，`Last-Event-ID` 为可选请求头。以有效会话建立连接，期望 200 和 `text/event-stream`。模拟采集产出 `quote` 事件时，在该事件的 `data` JSON 中验 `items[*].price` 及顶层 `data_as_of`，后者等于事件内各条 `items[*].t` 的最早时刻。断线后采集任务不入队的专门断言**待新增**，该行为**未验证**。
   - 报价日线回落、缺缓存、无证书和未知证券见 `tests/backend/unit/test_quotes_empty_s3.py` 的 `test_bound_daily_close_is_stale_with_real_timestamps_and_stable_etag`、`test_incomplete_latest_bar_falls_back_or_reports_no_source`、`test_no_active_licence_skips_even_existing_daily_bars`、`test_unknown_security_is_404_without_creating_a_quote_or_querying_licence`。HTTP 空读不入队见 `tests/backend/unit/test_tt119_daily_usable_http.py` 的 `test_tt119_realtime_quotes_empty_cache_is_unavailable_without_enqueue`。这两份文件复用第 1 项命令。
   - `tests/backend/unit/test_rt03_adj01_quotes_pg.py` 的 `test_rt03_quotes_empty_and_malformed_codes`、`test_rt03_adj01_active_licence_keeps_suspended_gap`、`test_rt03_terminal_empty_and_conditional_get` 核对非法报价参数、停牌和空持仓列表。该文件的 `test_rt03_quotes_1500`、`test_rt03_terminal_1500`、`test_rt03_quotes_1710` 核对 15:00 前后报价与终端选价，以及当日正式日线在 17:10 的切换（需真 PG）。终端行无报价及顶层证书缺口见 `src/backend/tests/test_terminal_quotes.py` 的 `test_review_terminal_propagates_licence_gap`。SSE 响应、事件和断线模拟见 `tests/backend/unit/test_slice1_be3_sse.py` 的 `test_be1_be3_collection_publishes_owner_quote_frame_in_section8_shape` 及辅助函数 `read_stream`（需真 PG 和 Redis）。

   ```sh
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini src/backend/tests/test_terminal_quotes.py::test_review_terminal_propagates_licence_gap -q
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_rt03_adj01_quotes_pg.py tests/backend/unit/test_slice1_be3_sse.py -q
   ```

3. **市场概览。** 调用 `GET /market/overview`，期望 200。断言 `trade_date`、`session`、`indices`、`breadth`、`regime`、`regime_position_range`、`turnover_total`、`data_status`、`data_as_of`、`gaps` 和 `basis` 路径存在。HTTP 字段检查见第一项的 `test_tt119_market_overview_empty_shape`。`tests/backend/unit/test_s12_market_public_json.py` 的 `test_public_market_model_preserves_every_json_field` 覆盖模型 JSON 往返，`tests/backend/unit/test_tt99_market_clock_fixed.py` 的 `test_open_day_sessions` 覆盖北京时间 15:00 进入闭市（需真 PG）。
   - `tests/backend/unit/test_tt113_market_overview.py` 的 `test_market_overview_1500_and_1710_selection`、`test_market_overview_complete_intraday_batch` 分别验 `basis.mode` 的收盘切换和盘中同批宽度、成交额。两例在 `require_component` 识别到未接入的空态时走 `xfail`。同文件的 `test_market_overview_bj_gate_stays_closed_below_twenty_clean_rows` 用 19 对干净记录加零量与停牌夹具，断言 `basis=null` 且宽度为空或涨跌平计数之和为 0。该用例在概览读口未接入时走 `xfail`。正例 `test_market_overview_bj_gate_positive_requires_twenty_clean_pairs` 标为严格 `xfail`。BJ 契约待合入，准入未验收，见第八节。
   - `tests/backend/unit/test_gbe_gap_582_market_overview_pg.py` 的 `test_m1206_mo01_future_peer_outside_market_scope_blocks_legacy_batch_on_pg` 覆盖范围外同批未来行阻止提前读取旧格式批次（需真 PG）。

   ```sh
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_s12_market_public_json.py tests/backend/unit/test_tt113_market_overview.py -q
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_tt99_market_clock_fixed.py tests/backend/unit/test_gbe_gap_582_market_overview_pg.py -q
   ```

4. **市场空态与资金流。**
   - `GET /market/overview` 期望 200。无证券主数据和可见行情的空态夹具验 `indices=[]`、`basis=null`、`data_status="unavailable"`、`data_as_of=null` 及顶层 `gaps`。见第 1 项的 `test_tt119_market_overview_empty_shape`。有指数主数据时可保留指数卡片，缺行情按组件给出 `no_source`；本人证书不可用时另有 `market.indices/data_licence_unavailable` 缺口，见 `src/backend/app/aggregates/market_overview.py` 的 `_overview`。
   - `GET /market/sector-flows?kind=industry` 期望 200。`kind` 必填，接受 `industry`、`concept`，缺失或无效时返回 400。`sort`、`limit` 可省略。资金流空态验 `items=[]`、`sources=[]`、`taxonomy=null`、`trade_date=null`、`data_status="unavailable"`、`data_as_of=null`。本人持证但无可读回执时验 `gaps[*].reason="no_source"`，证书不可用时验 `data_licence_unavailable`。见 `tests/backend/unit/test_sector_flows_empty_s3.py` 的 `test_sector_never_obtained_has_all_six_explicit_empty_fields`、`test_sector_client_owner_cannot_borrow_another_users_licence`、`test_sector_invalid_query_is_400_before_sql`。
   - 资金流 PIT 依据 `src/backend/app/marketdata/sector_fund_flows.py` 的 `read_sector_fund_flows`。在已过发布时点的隔离夹具中，查询截止早于回执到达时验 `items=[]`、`data_status="unavailable"`，截止晚于回执到达时验该条目可见。见 `tests/backend/unit/test_sector_fund_flows_pg.py` 的 `test_rows_arriving_after_the_cutoff_are_invisible_until_then`（需真 PG）。真实数据的 PIT **未验证**，供数进展见第八节。

   ```sh
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_sector_flows_empty_s3.py tests/backend/unit/test_sector_fund_flows_pg.py -q
   ```

5. **restrictions。** `GET /restrictions` 期望 200，空列表验顶层 `items=[]`、`next_cursor=null`、`gaps=[]`。用 `kind="blocklist"`、`target_type="security"` 及已录入主数据的虚构证券 `target_id` 调用 `POST /restrictions`，期望 201，验返回的 `id` 和目标字段。用返回的 UUID 调用 `DELETE /restrictions/{id}`，期望 200；并发重复删除仍为 200，且保留同一 `removed_at` 和 `status="removed"`。删除他人或不存在的合法 UUID 期望 404。
   - 请求与响应见 `src/backend/app/api/v1/restrictions.py` 的 `list_restrictions`、`create_restriction`、`delete_restriction`。`tests/backend/unit/test_tt119_daily_usable_http.py` 的 `test_tt119_restrictions_empty_list_shape` 断言空 `items` 与空游标，`test_tt119_restrictions_create_returns_201_and_json_paths`、`test_tt119_restrictions_missing_resource_is_404`、`test_tt119_restrictions_other_user_resource_is_404` 覆盖创建和删除的两个 404，复用第 1 项命令。
   - `tests/backend/unit/test_tt127_restrictions_e2e.py` 的 `test_concurrent_delete_rechecks_and_empty_state_are_http_visible` 覆盖创建、并发重复删除和删后空列表，`test_list_projects_active_expired_missing_name_and_top_level_gaps` 断言缺目标名称时列表顶层 `gaps` 含 `no_source`。`tests/backend/unit/test_tt127_delete_recheck_real_pg.py` 的 `test_tt127_delete_keeps_reason_covered_by_other_restriction_on_real_pg` 检查仍被其他限制覆盖的原因留在 `recheck.remaining_reason_ids`。两份文件均需真 PG。

   ```sh
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_tt127_restrictions_e2e.py tests/backend/unit/test_tt127_delete_recheck_real_pg.py -q
   ```

6. **reviews。** 复盘状态块由对象顶层平铺的 `data_status`、`data_as_of`、`gaps` 组成。按以下响应形状验收。
   - **列表。** `GET /reviews` 期望 200，验分页的 `items` 和 `next_cursor`。逐条验 `items[*]` 的状态块，有版本且指标未启用的夹具核对四项指标的 `gaps`。
   - **创建与详情。** 用虚构 `security_code` 或本人夹具的 `plan_id`，提交 `period_start`、`period_end` 调用 `POST /reviews`，期望 201。创建新版本时，用同类请求体和当前 `base_version_no` 调用 `POST /reviews/{id}/versions`，期望 201；基线版本号与当前版本不一致时验 409 `VERSION_CONFLICT` 及 `error.details.current_version_no`。用返回的 UUID 读 `GET /reviews/{id}`，期望 200。创建、追加版本和详情均验响应顶层状态块。有版本时，在 `current_version` 验版本状态块及四项指标。无版本的详情夹具验 `current_version=null`、`current_version_no=null`、`data_status="unavailable"`、`data_as_of=null` 和汇总缺口 `outcome_metrics/no_source`。
   - **版本列表与详情。** `GET /reviews/{id}/versions` 和 `GET /reviews/{id}/versions/{n}` 期望 200，`n` 为版本号。列表在 `items[*]`、详情在响应顶层验版本对象的状态块和四项指标。用他人或不存在的合法复盘 UUID 验资源读取 404；已有复盘的缺失版本号也期望 404，后者由 `src/backend/app/api/v1/reviews.py` 的 `version_detail` 处理。
   - **指标与证据。** 主线四项 `outcome_metrics` 为 `holding_return`、`benchmark_return`、`excess_return`、`max_drawdown`，各验 `value=null`、`n=0`、`small_sample=true`。有版本时在状态块查逐项 `outcome_metrics.<name>/no_source`。未提交或晚于冻结时点提交的导入成交不进入该版本的证据；未提交批次夹具验 `data_status="unavailable"` 及 `trades.import_commit_unproven/no_source`。可见成交的 `evidence[*].id` 为 `trade:<UUID>`，`value` 可解析为成交 UUID，详情对应成交事件的 `timeline[*].evidence_ids` 引用该证据 ID。
   - **手工成交。** 独立调用 `POST /trades`，提交本人虚构账户的 `account_id`、`trade_date`、`security_code`、`side` 及十进制字符串 `qty`、`price`，带费用夹具再传字符串 `fee_total`。期望 201，在 `Trade` 验 `id`、归一化的 `security_code`、`source="manual"`，带费用夹具验 `fee_total`、`net_amount=null`。模型和入口见 `src/backend/app/api/v1/trades.py` 的 `Trade`、`create_trade`。录入状态、代码归一和费用见 `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py` 的 `test_r6_manual_trade_code_and_fee`（需真 PG）。
   - 复盘分页与资源读取见 `src/backend/app/api/v1/reviews.py` 的 `listing`、`versions`、`version_detail`，对象形状见 `src/backend/app/reviews/service.py` 的 `summary`、`full`、`version_body`。空列表 200、未知复盘的版本列表 404 和已提交批次的可见时点见 `tests/backend/unit/test_tt119_daily_usable_http.py` 的 `test_tt119_reviews_empty_http_matrix_cell`、`test_tt119_reviews_versions_http_matrix_cell`、`test_tt119_reviews_available_at_pit_pending_mainline`，复用第 1 项命令。
   - `tests/backend/unit/test_tt128_reviews_e2e.py` 的 `test_get_reviews_projects_summary_status_and_metric_gaps` 验列表项状态块和逐项缺口，`test_post_reviews_freezes_four_empty_outcome_metrics_and_gaps` 验创建的四项空指标，`test_get_review_detail_without_version_has_empty_state_and_status` 验无版本详情，`test_versions_keep_old_snapshot_metrics_and_evidence_frozen` 验版本列表顺序和历史版本冻结，`test_import_commit_visibility_and_pit_do_not_make_zero_samples` 验未提交与未来提交成交不可见（需真 PG）。
   - `tests/backend/unit/test_tt110_reviews_v1_v4.py` 的 `test_v1_detail_has_current_version_timeline_and_parseable_empty_stats` 验有版本详情的指标，`test_v1_missing_current_version_is_nullable_and_consistent` 验无版本时列表项与详情的汇总缺口，`test_v2_version_save_freezes_old_content` 验版本列表 200 和旧版本内容冻结。`test_v1_unknown_or_other_owner_is_404_without_leak`、`test_v2_version_base_conflict_has_current_version_no`、`test_v4_null_traded_at_beijing_1500_cutoff` 分别验复盘详情 404、版本 409 和成交证据 ID、成交 UUID 与时点。`tests/backend/unit/test_tb204_reviews_followup.py` 的 `test_tb216_manual_trade_keeps_created_and_traded_visibility`、`test_g_status_for_pending_keeps_non_outcome_snapshot_gaps` 在服务层核对手工成交的证据时点，以及 pending 夹具已有的非指标缺口仍被保留。

   ```sh
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_tt110_reviews_v1_v4.py tests/backend/unit/test_tb204_reviews_followup.py -q
   PYTHONPATH=src/backend python3 -m pytest -c tests/pytest.ini tests/backend/unit/test_tt128_reviews_e2e.py tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py::test_r6_manual_trade_code_and_fee -q
   ```
