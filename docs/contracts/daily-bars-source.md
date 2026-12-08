# 正式日 K 数据契约（T-A128，主线补缺第 1 项）

状态：draft，架构契约，不代表已实现。基线 main `965598b`。适用范围是 Phase 2 最小闭环，也就是盘后求值和日报所需的日 K，不含分钟线、快照、财报和公告。引用只写文件名和函数名/配置项名/用例名。**用户本人已裁定 Q1、Q3、Q4、Q5（含 QB1），落地见 §8（T-A135）；本文其余各节与 §8 冲突处以 §8 为准。**

## 0. 现状（核对结论）

- 生产代码没有任何地方写 `market.daily_bars`。`ingest/owned_quotes.record_quote` 没有调用方，`workers/ingest.py` 只写心跳。
- `workers/daily.py:analyze` 在 `app_env` 不是 test 时记 issue `owned_market_cache_adapter_missing` 并跳过。它读的是 `data_snapshots`（purpose=report、`replay/baseline.VERSION`），不直接读 daily_bars。
- `features/pipeline.prepare` 只接受不复权（adjust=none）日 K 加显式复权因子 A(d)。缺因子时 qfq 价格全为 null，并记 `adjust_factor_missing:<date>`，不会默认按 1 处理。所以**只有日 K、没有复权因子时，策略求值仍然全是缺口**（见 §6 Q2）。
- `daily_bars` 的主键是 (code, trade_date, adj_type)。它没有 pre_close、停牌标记、来源和证书列。读它的地方有 `/portfolio`、`reports/service.build`、`risk/rc1`、`tracking/service`、`intraday/engine`，都不按来源过滤。

## 1. 日 K 来源适配器

- 协议：`DailyBarsSource`（Python `typing.Protocol`），放在新模块 `app/marketdata/daily_bars.py`。
  - 属性 `name: str`，取值 fake 或 mairui。
  - 方法 `fetch(codes: Sequence[str], start: date, end: date, adjust: BarAdjust) -> DailyBarsResult`。这是同步调用，不允许重试，也不允许跟随重定向。
  - `DailyBarsResult` 是冻结的 dataclass，包含：
    - `bars: list[DailyBar]`，字段 code、trade_date、open、high、low、close、pre_close、volume、amount、adj_type、is_suspended；
    - `gaps: list[BarGap]`，字段 code、trade_date|None、reason（只用 `schemas/enums.GapReason` 的值）、issue；
    - `halted: str | None`，记录停机原因。
  - 单位固定为 CNY/股、股、CNY，与 `replay/baseline.payload` 和 `features/pipeline.prepare` 的检查一致；指数行按 `tracking/service` 的现有口径。
- 范围：由 `daily_universe(conn, owner, trade_date) -> list[str]` 计算，取下面几类的并集：
  - 持仓：沿用 `api/v1/portfolio._account(...).positions`，与 `analyze` 一致；
  - 自选：~~是否纳入见 Q4。澄清前只取持仓，不读 `watchlist_items`。~~ **已由 T-A135 取代**：纳入本人有效自选，见 §8.2。
  - active 的 `strategy_instances` 中 scope=security 的 `security_code`。scope=account 已被持仓∪自选覆盖；watch_group 本单不展开。是否纳入见 Q4，澄清前不纳入；
  - 基准 `000300.SH`：`tracking/models.benchmark_code` 和 H-01/W-01 的 F50 需要它。它的可得性见 Q6，澄清前只在 fake 源里给出。
  - 只取证券主数据中 type 为 stock 且 listed 的标的，与 `analyze` 的 `security_not_eligible` 判定相同；基准是例外。
- 写入唯一入口：新增 `upsert_daily_bars(conn, result, *, source, licence_id, fetched_at) -> UpsertStats`，放在 `app/marketdata/daily_bars.py`。仓库里现在没有可复用的 daily_bars 写入函数，`record_quote` 写的是 data_snapshots，不能复用。其他模块不得直接 insert daily_bars，由测试做静态断言。
- 幂等键：(code, trade_date, adj_type)，也就是现有主键。
  - 同键、同值：不做任何事。
  - 同键、不同值：**不覆盖**。保留已有行和它的 fetched_at，以免破坏 PIT 的 first_seen_at；记 issue `daily_bar_conflict:<code>:<date>`，留给人工处理（Q8）。
- 表结构（迁移，见实现单 A）：新增可空列 `pre_close`、`is_suspended`，以及 `source`（fake/mairui，非空）和 `source_licence_id`（可空）。`source_licence_id` 暂不进入主键，见 §6 Q7。
- 缺口机制：沿用 analyze 的 `issues` 字符串和 `reports/service._gap`，reason 用 `GapReason`。新增的 issue 名：
  - `daily_bars_source_off`
  - `daily_bars_not_ready`
  - `daily_bars_missing:<code>`
  - `daily_bars_upstream_halted`（reason 为 upstream_error）
  - `daily_bars_quota_deferred`（101，reason 为 quota_deferred）
  - `daily_bars_http_budget_unset`
  - `calendar_not_covered`
- 交易日历：先调用 `reports/service.covered(conn, date)`。
  - 抛出 CALENDAR_NOT_COVERED 时，记 `calendar_not_covered` 并停止，不发起取数。
  - 非交易日直接 no-op。
  - 只为 is_open 的日子写行。
- 停牌：
  - 来源明确报告停牌时，写 `is_suspended=true` 的占位行，OHLC 为空。快照构建时这一天转成 gaps，reason 为 suspended，对应 `prepare` 的停牌语义，停牌日不计入有效 K。
  - 交易日没有任何行，且来源没有说明停牌时，记 `daily_bars_missing`，reason 为 no_source，**不推断为停牌**。
- 记录运行：沿用 `pipeline_runs`，kind=daily_batch，step=`daily_bars.fetch`。stats 只写计数和 issue，不写代码明细之外的私有数据。

## 2. 解除 analyze 的 test-only 闸

- 配置项：`Settings.daily_bars_source: Literal["off","fake","mairui"] = "off"`，环境变量 `DAILY_BARS_SOURCE`，命名沿用 `data_licence_settings_enabled`、`master_snapshot_path` 的扁平 snake_case 风格。
  - fake 只在 `app_env` 为 test 时允许；其他环境由启动校验拒绝，以免假数据流进用户的 `/portfolio`。
  - mairui 另需 §4 的用户授权回执。
- 新的放行条件，替换 `analyze` 中「app_env 不是 test 就跳过」那一支，**三条同时满足才求值**：
  1. `daily_bars_source` 不是 off；
  2. 当日 `daily_bars.fetch` 运行状态为 ok 或 partial；
  3. 本人当日 owned 快照已构建。新增 `build_owned_snapshot(conn, owner, date) -> uuid`，写 data_snapshots，purpose=report，schema_version=`owned-daily-v1`。instrument 结构与 `replay/baseline.payload` 相同：bars、gaps、sessions 取自 trading_calendar，first_seen_at 取 fetched_at；factors 见 Q2。
- 不满足时的处理：
  - off：issue 仍用 `owned_market_cache_adapter_missing`，保持现有日报的 gap 文案和测试不变。
  - 没就绪：记 `daily_bars_not_ready`。
  - 都继续出日报（`report_task` 不变）。
- 部分数据：缺 bar 的标的走现有 `owned_source_security_missing:<code>`，或由 `prepare` 产出 `daily_bar_missing`/`adjust_factor_missing`，进 `evaluated_input_gaps`。**不假造建议、置信度或止损**，也不以前值补齐。
- tb70 合成快照（VERSION）仍只在 `require_isolated` 下可用。owned 快照必须带本人 licence_id，fake 源除外，fake 的 licence_id 为空且只限 test。`analyze` 里 `licence_id.is_(None)` 的过滤要随之区分两种 schema。`reports/dimensions.load_inputs` 同样要接受 `owned-daily-v1`。
- **不在本单**：`workers/signal_rt.tick`、`intraday/engine`（compute/handoff/recover）、`intraday/consumer`、`plans/worker` 的 synthetic 闸都不动。

## 3. 麦蕊调用量估算（不出网，只按代码/文档粒度）

- 接口粒度：仓库里**没有**麦蕊日 K 客户端。plan.md 列的是单标的接口：
  - 历史：`/hsstock/history/{code}.{mkt}/d/{fq}`，带 st/et；
  - 最新：`/hsstock/latest/{code}.{mkt}/d/{fq}?lt=`。
  - 文档里没有批量日 K 接口，ingest.yaml 的 `eod_scope` 写有“批量日 K”，但没有对应接口实测，状态是【待 T003】。
  - 因此按**每标的每复权口径 1 次**估算。
- 持仓数量级：脱敏文档里没有找到。下面按 N≈10–50 只做量级示意，**不是假设**，见 Q1。自选目前为 0，基准 +1。（**已由 T-A135 取代**：范围含自选，调用量与回填量的公式见 §8.3。）
- 首次回填（**已由 T-A135 取代**：近 3 年，见 §8.3）：窗口长度见 Q3。两张卡有 `lookback_trading_days: 120`，预热 62–64 根，这只是参考值。一次 history 调用能否覆盖整个窗口要等 T003 确认。
  - 只要 none：N+1 次，约 11–51 次；
  - 若按 Q2 另取 hfq：约 22–102 次。
- 日常增量：每个交易日 latest 调用 N+1 次，约 11–51 次；若取 hfq 则约 22–102 次。持仓变化时只为新标的补回填。
- 限流（不放宽）：
  - `master/daily_delivery.DAILY_HTTP_LIMIT=1` 和 `live_budget_issue()` 原样保留，它们管的是 18:00 名单，与本单无关、不借用。
  - 新增独立常量 `DAILY_BARS_HTTP_LIMIT`，默认值 0，以 0 作为默认关闭的保险（Q1 裁定后的取值空间与判定见 §8.1，默认值仍为 0）。超出时记 `daily_bars_http_budget_unset` 或 `daily_bars_quota_deferred`，不发请求。改数值必须有用户原话加评审提交，不能通过回执、环境变量或客户端参数放宽。
  - `ingest.yaml` 的 budget/shares/licences 现值不动，日 K 归 other 份额、p1_daily 优先级，并发为 1。
- 停止规则：
  - 只经 `ingest/egress.mairui_get` 出网，它会先检查 STOP/HALT，再按 `ingest/daily_lists.limited` 和 `ingest/upstream.classify` 判 103/429，并 `_write_halt`。
  - 遇到 STOP、HALT、103、429，或 `DailyHaltError`/`EgressDenied`，**整批立即停**，不重试，剩余标的记 `daily_bars_upstream_halted`。
  - HALT 不由代码清除。

## 4. 离线假源与真实开关

- `FakeDailyBarsSource`：确定性合成。种子取 (code, trade_date)，价格落在 20% 涨跌幅内，参照 `replay/baseline.payload` 的写法；因子行只在测试场景显式给出，并标注合成（值 1，带 available_at）；正式口径见 Q2，可选夹具 `selfchecks/fixtures/daily_bars_fake.json`。只在 app_env=test 时可用。
- `MairuiDailyBarsSource`：放在 `app/ingest/daily_bars.py`，只有 ingest 进程可以调用。它在 ingest 的 tick 里消费 outbox，kind=`mairui_daily_bars`，模式同 `master/daily_delivery.request` 和 `ingest/daily_lists.process`。worker 不出网。
- 用户授权开关（默认关）：需要同时满足下面三条才会出网，否则不建 outbox、不取证书、不开 socket。
  - `daily_bars_source=mairui`；
  - 运维安装的只读回执 `/run/aia/receipts/mairui-daily-bars.json`，校验沿用 `daily_delivery.read_grant` 的 root-owned 0444 规则；
  - `DAILY_BARS_HTTP_LIMIT` 不是 0（T-A135 的历史哨兵定义见 §8.1；**C2 当前以 §9.3 双批上限取代哨兵，所选批型上限默认 0，合法开放值按批型为 500／2,000**，不得据旧哨兵出网）。
- 必测用例（建议名）：
  - `test_daily_bars_default_off_no_writes`
  - `test_fake_source_refused_outside_test_env`
  - `test_fake_source_deterministic_and_idempotent`
  - `test_upsert_conflict_never_overwrites`
  - `test_only_writer_inserts_daily_bars`（静态扫描）
  - `test_non_trading_day_noop_and_calendar_not_covered`
  - `test_suspended_placeholder_becomes_gap_not_bar`
  - `test_universe_holdings_watch_instances_benchmark`
  - `test_mairui_off_opens_no_socket`（transport 和 netguard 探针）
  - `test_mairui_requires_receipt_and_budget`
  - `test_stop_103_429_halts_whole_batch_records_gap`
  - `test_daily_http_limit_unchanged`（断言 DAILY_HTTP_LIMIT=1、DAILY_BARS_HTTP_LIMIT=0）
  - `test_analyze_off_keeps_legacy_issue_and_report`
  - `test_analyze_fake_bars_produces_evaluations`
  - `test_analyze_partial_bars_gaps_no_fabricated_suggestion`
  - `test_missing_factor_stays_gap_not_one`

## 5. 实现单（后端，全部可在没有麦蕊授权时离线完成）

用例写法：`用例名`：Given 输入 / When 动作 / Then 返回、写库、缺口名、是否出网。“出网=否”统一用 transport 探针和 `ingest/netguard` 计数断言为 0。

### A｜写入口 + 假源 + 调度｜中
- 澄清：签名、排程、迁移列、假源注入、停牌用例、测试落点以 §7（T-A130）为准，本小节与 §7 冲突处作废。
- 目标：§1 的协议、`daily_universe`（澄清前只含持仓，Q4）、`upsert_daily_bars`、`FakeDailyBarsSource`、迁移、`daily_bars_source` 配置。另在 `workers/jobs` 注册 `daily_bars_fetch`：~~`slot_jobs` 设钟点（时刻见 Q5，澄清前不排程，只能手动入队）~~（**已由 T-A135 取代**：北京时间 17:15 进 `slot_jobs`，见 §8.4），加入 `LOCKED_TASKS`。
- 文件：
  - 新增 `app/marketdata/daily_bars.py`；
  - `app/db/tables/market.py`；
  - `migrations/versions/` 新增一个迁移；
  - `app/config.py`；
  - `app/workers/jobs.py`；
  - `selfchecks/test_tb_dailybars_*.py`。
- 不做：不出网，不改 ingest，不动 analyze，不改 `/portfolio` 等读方。
- 验收：
  - `test_daily_bars_default_off_no_writes`：Given 默认配置（off）和一个交易日 / When 执行 daily_bars_fetch / Then 返回 0，daily_bars 零写入，pipeline_runs 记 issue `daily_bars_source_off`，出网=否。
  - `test_fake_source_refused_outside_test_env`：Given app_env=local 且 `DAILY_BARS_SOURCE=fake` / When 启动校验 Settings / Then 校验失败，零写入，出网=否。
  - `test_fake_no_bars_for_day`：Given fake 源当日对全部标的都不出 bar / When fetch / Then daily_bars 零新增，每个标的记 `daily_bars_missing:<code>`（no_source），运行状态 partial，出网=否。
  - `test_fake_partial_codes_missing`：Given 3 个标的中 1 个无 bar / When fetch / Then 写 2 个标的的行，记 1 条 `daily_bars_missing:<code>`，状态 partial，出网=否。
  - `test_fake_source_deterministic_and_idempotent`：Given 同一日同一范围 / When 连续 fetch 两次 / Then 第二次 inserted=0、unchanged=全部，fetched_at 不变，无新 issue。
  - `test_upsert_conflict_never_overwrites`：Given 已有行，再次写入同键但 close 不同 / When upsert / Then 原值与 fetched_at 不变，记 `daily_bar_conflict:<code>:<date>`。
  - `test_only_writer_inserts_daily_bars`：Given 扫描 src/backend/app / When 静态检查 / Then 只有 `upsert_daily_bars` 含对 daily_bars 的写语句。
  - `test_non_trading_day_noop_and_calendar_not_covered`：Given 休市日；另一组为日历未覆盖的日期 / When fetch / Then 休市日零写入、无 issue；未覆盖日期零写入并记 `calendar_not_covered`；出网=否。
  - `test_suspended_placeholder_becomes_gap_not_bar`：Given fake 源报告某标的当日停牌 / When fetch 后构建快照 / Then 写一行 is_suspended=true、OHLC 为空，快照里该日进 gaps（suspended），不进 bars。
  - ~~`test_universe_holdings_only_until_clarified`~~（**已由 T-A135 取代**，改为 `test_universe_holdings_and_active_watchlist`，见 §8.2）：Given 持仓 2 只、自选 1 只、scope=security 实例 1 个 / When 计算 daily_universe / Then 只返回持仓 2 只（Q4 澄清前）。

### B｜owned 快照 + 解除 analyze 闸｜中｜依赖 A 的接口，可与 C 并发
- 实施契约见 `docs/contracts/daily-snapshot-from-bars.md`（T-A133）。本小节和 §2 与它冲突时，以新文件为准。
- 目标：§2 的 `build_owned_snapshot`、analyze 的三条放行条件、`reports/dimensions.load_inputs` 接受新 schema，以及日报 gap 文案。
- 文件：
  - 新增 `app/marketdata/daily_snapshot.py`；
  - `app/workers/daily.py`；
  - `app/reports/dimensions.py`；
  - `app/reports/service.py`（仅 gap 文案）；
  - 对应 selfchecks。
- 不做：不动 signal_rt、intraday、plans/worker 的闸；不实现真实因子来源（Q2）。
- 验收：
  - `test_analyze_off_keeps_legacy_issue_and_report`：Given off / When 依次跑 daily_analysis 和 daily_report / Then evaluations 为空，issues 含 `owned_market_cache_adapter_missing`，日报照常生成且 gaps 含该项，出网=否。
  - `test_analyze_not_ready_no_bars_today`：Given fake 已开但当日 fetch 未运行 / When 跑 daily_analysis / Then 不求值，issue 为 `daily_bars_not_ready`，suggestions 零写入，日报照常生成。
  - `test_analyze_partial_bars_gaps_no_fabricated_suggestion`：Given 2 只持仓中 1 只当日无 bar / When 跑 analyze / Then 有 bar 的那只正常求值；缺 bar 的那只记 `owned_source_security_missing:<code>` 或 `daily_bar_missing:<date>`，不给它生成建议、置信度或止损。
  - `test_analyze_fake_bars_produces_evaluations`：Given test 环境、fake 源完整、有显式合成因子 / When 跑 analyze / Then 每个标的都有 evaluation，simulation=true，source_hash 等于该 owned 快照的 hash。
  - `test_missing_factor_stays_gap_not_one`：Given 有 bars 但没有因子行 / When 跑 analyze / Then qfq 特征为 null，gaps 含 `adjust_factor_missing:<date>`，不用 1 补。
  - `test_owned_snapshot_idempotent_rerun`：Given 同一 owner、同一日、bars 不变 / When build_owned_snapshot 跑两次，analyze 也跑两次 / Then 快照 id 相同，data_snapshots 只有一行，suggestions 不重复归档。
  - 回归：test_tb76_assembly、test_tb76_daily、test_p2n04 中受影响的用例，以及 p2n10 第一切片，全部保持绿。

### C｜麦蕊适配器（开关默认关）｜中｜依赖 A 的写入口，与 B 文件不重叠
- 目标：§4 的 `MairuiDailyBarsSource`、outbox kind、回执读取、`DAILY_BARS_HTTP_LIMIT=0`、§3 的停止规则；全部用假 transport 测试。
- 文件：
  - 新增 `app/ingest/daily_bars.py`；
  - `app/workers/ingest.py`（tick 挂钩）；
  - `app/master/daily_delivery.py` 只读复用，不修改；
  - selfchecks。
- 不做：不安装回执，不改限额，不做实调。
- 验收：
  - `test_mairui_off_opens_no_socket`：Given `daily_bars_source` 为 off 或 fake / When 跑 ingest tick 加 daily_bars_fetch / Then 不建 outbox、不读证书，transport 调用 0 次，没有任何连到麦蕊主机的连接。
  - `test_mairui_requires_receipt_and_budget`：Given 选了 mairui，但分别缺回执、或 `DAILY_BARS_HTTP_LIMIT=0` / When fetch / Then transport 0 次，分别记 `data_licence_unavailable` 类缺口或 `daily_bars_http_budget_unset`，零写入。
  - `test_budget_cap_reached_defers_rest`：Given 假设上限为 2（只在测试里 monkeypatch）、范围 5 只 / When fetch / Then transport 恰好 2 次，其余 3 只记 `daily_bars_quota_deferred`，不在当日重试。
  - `test_stop_103_429_halts_whole_batch_records_gap`：Given 假 transport 第 2 次返回 103（另两组分别是 429，以及运行前已有 STOP 文件）/ When fetch / Then 103/429 组 transport 只调用 2 次，STOP 组 0 次；写入 HALT（沿用 `_write_halt`），剩余标的记 `daily_bars_upstream_halted`，不重试，下一次 tick 在 HALT 存在时 0 次。
  - `test_daily_http_limit_unchanged`：Given 导入模块 / Then `daily_delivery.DAILY_HTTP_LIMIT` 为 1，`live_budget_issue()` 结果不变，`DAILY_BARS_HTTP_LIMIT` 为 0；test_tb90_* 和 test_tb116b 的现有断言原样通过。
  - `test_mairui_rerun_idempotent_no_extra_calls`：Given 当日已成功取过 / When 再跑一次 / Then transport 0 次（已就绪的标的跳过），daily_bars 不变。

**留给用户**：安装回执、~~给出 DAILY_BARS_HTTP_LIMIT 的数值~~（**已由 T-A135 取代**：用户定为不设上限，见 §8.1）、首次实调。麦蕊实调按 [threat-model](../threat-model.md)「硬红线」两列表审批；本处是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准；出网（恢复外网出口）属该表用户本人批准列。

## 6. 待澄清（澄清前实现单一律按最保守做法）

| # | 问题 | 为何拿不准 | 可选答案 | 澄清前做法 |
|---|---|---|---|---|
| Q1 | 持仓数量级 N 与每日调用上限 | 脱敏文档里没有；原始文件含敏感信息，不读 | 用户给 N 和上限；或按实际持仓数自动计算并设上限 | `DAILY_BARS_HTTP_LIMIT=0`，不出网；估算只作示意。**已裁定（T-A135）**：不设每日上限，以「不限」哨兵表达，默认仍为 0，见 §8.1 |
| Q2 | 复权因子来源/口径 | `prepare` 必须有显式 A(d)；hfq/none 比值有舍入误差；除权接口未实测 | 另取 hfq 推因子（调用翻倍）；用专门的除权接口；只用不复权、qfq 特征暂缺 | 只存 adjust=none，不推因子；求值保持 `adjust_factor_missing` |
| Q3 | 首次回填窗口长度 | 卡的 lookback 是 120，预热 62–64；一次调用能否覆盖整个窗口未实测 | 120 个交易日；按卡的最大预热取；更长 | 实现单 A 把窗口做成参数，不设默认值；没有值就不回填。**已裁定（T-A135）**：首次回填近 3 年；仍是参数、无默认，由 CLI 手动触发，前置为 upsert 分批，见 §8.3 |
| Q4 | 自选与 scope=security 实例是否纳入取数范围 | 契约 eod_scope 写的是“自选与持仓”，但自选没有写入口；实例标的会增加调用量 | 只持仓；持仓+自选；再加实例标的 | 只取持仓。**已裁定（T-A135）**：持仓 + 本人有效自选，不含实例标的，见 §8.2 |
| Q5 | 取数钟点与就绪截止 | plan 写 15:30–16:30；麦蕊日 K 发布时间未实测 | 16:30；17:00；失败后重试一次 | 不进 slot 排程，只能手动或测试入队。**已裁定（T-A135）**：交易日北京时间 17:15 进 `slot_jobs`，不重试，见 §8.4 |
| Q6 | 基准 000300.SH 的接口与主数据 | plan 标注【待 T003】，指数可能不在主数据中 | 用指数接口；不取，F50 记缺口 | 不取，F50 和基准相关的跟踪保持缺口 |
| Q7 | `source_licence_id` 是否进主键 | plan 的 per_licence 规则要求进；当前读方都不过滤 | 现在就升主键并让读方过滤；单用户期只加列 | 只加可空列，记录来源，不用于共享 |
| Q8 | 同键不同值（上游修正）怎么处理 | 覆盖会破坏 PIT；不覆盖可能保留错误值 | 不覆盖并告警；新建版本；人工确认后覆盖 | 不覆盖，记 `daily_bar_conflict` |

## 7. 单 A 澄清（T-A130）

输入是后端 T-B127 预读（`/workspace/team/reports/T-B127-preread.md`）列出的 9 条歧义，编号 ①–⑨ 与该报告一致。本节只补实现单 A；**本节与 §1、§4、§5.A 不一致处以本节为准**。原则：最小可用，与 §6 Q3/Q5/Q7 的保守默认一致。引用只写文件名、函数名和用例名。

### ① 任务签名、入口与用户范围

- 结论：沿用现网任务约定，**不另立签名**。965598b 里还没有 `daily_bars_fetch`；所谓「现网签名」指 `workers/daily.analysis_task` / `report_task` 的 `(settings, trade_date: str, user_id: str | None = None) -> int`，worker 按 `fn(settings, **args)` 调用（`workers/jobs.worker_tick`）。
  - 任务名常量 `DAILY_BARS_FETCH`，值为 daily_bars_fetch。实现函数 `daily_bars_fetch_task(settings, trade_date: str, user_id: str | None = None, window_trading_days: int | None = None) -> int`，放在 `app/marketdata/daily_bars.py`，由 `workers/jobs.TASKS` 注册，并加入 `LOCKED_TASKS`。**不加入** `RETRY_TASKS`（§1 不允许重试）。
  - 任务只做三件事：按配置选源、开连接、调用纯函数 `fetch_and_record(conn, source, *, trade_date: date, user_id: uuid.UUID | None, window_trading_days: int | None) -> int`（同模块）。测试用它注入自定义假源，不必经 Settings。
  - 返回值是本次 `inserted` 行数（与 `jobs.Task` 注释「处理条数」一致）。off、mairui（C 之前）、休市、日历未覆盖时都返回 0。
  - 用户范围：`user_id` 给定时只取该用户；缺省时取全部 approved 用户（与 `workers/daily.phase` 的 owners 查询同口径），按用户逐个算 `daily_universe` 后去重排序，一次 fetch。
  - `daily_bars_source=mairui` 而 C 未落地：零写入、不出网、不建 outbox；pipeline_runs 记 skipped 和 issue `daily_bars_http_budget_unset`（`DAILY_BARS_HTTP_LIMIT` 默认 0，C 落地后同名 issue 语义不变）。
- 理由：调用方（worker、`recover_task` 风格的手动入队）不必改；返回 int 符合 `Task` 类型。无参入口没有现网先例。
- 迁移路径：无，因为没有旧调用方。
- G/W/T：
  - `test_task_registered_locked_not_retried`：Given 导入 `workers/jobs` / Then `TASKS` 中 daily_bars_fetch 指向 `daily_bars_fetch_task`，它在 `LOCKED_TASKS` 中、不在 `RETRY_TASKS` 中；`inspect.signature` 的参数依次为 settings、trade_date、user_id（默认 None）、window_trading_days（默认 None）。
  - `test_task_user_scope_union_and_single`：Given 用户 u1 持仓 A、B，u2 持仓 C，fake 源 / When 分别以不给 user_id、user_id=u1 执行 / Then 前者写 A、B、C 各 1 行，返回 3；后者在空表上只写 A、B，返回 2。
  - `test_mairui_before_c_is_inert`：Given app_env=test、`daily_bars_source=mairui` / When 执行任务 / Then 返回 0，daily_bars 零写入，pipeline_runs 一行 skipped，issues 含 `daily_bars_http_budget_unset`，出网=否。

### ② 回填窗口参数与单日取数

- 结论：窗口只作为任务参数 `window_trading_days`，**不进 Settings，无默认值**。
  - 为 None 时只取 `trade_date` 当日（start=end=trade_date）。这是单日取数，不算回填，与 Q3「没有值就不回填」不冲突。
  - 为正整数 N 时，取 trading_calendar 中 `date <= trade_date` 且 is_open 的最近 N 天，闭区间 [最早一天, trade_date]，一次 fetch。日历里不足 N 个开市日时，记 `calendar_not_covered`，零写入。
  - 非正整数在任何写库之前抛 ValueError。
  - 只有手动入队或测试会传这个参数（见 ③）。
  - 窗口模式下，同一标的多日缺失只记一条 `daily_bars_missing:<code>`；stats.missing 记（标的，日）对数。
- 理由：Q3 要求参数化、无默认；单日是 A 验收的基本形态。
- G/W/T：
  - `test_single_day_when_no_window`：Given 日历 11-06、11-09、11-10 开市，持仓 1 只 / When 以 trade_date=11-10 执行且不给窗口 / Then 只写 11-10 一行。
  - `test_window_backfills_open_days_only`：Given 同上 / When window_trading_days=3 / Then 写 11-06、11-09、11-10 三行，周末 11-07、11-08 无行。
  - `test_window_exceeds_calendar_records_not_covered`：Given 日历只含上述 5 天 / When window_trading_days=10 / Then 零写入，issues 含 `calendar_not_covered`。
  - `test_window_non_positive_rejected`：Given window_trading_days 为 0 或 -1 / Then ValueError，daily_bars 与 pipeline_runs 都零写入。
  - `test_no_settings_field_for_window`：Given `Settings.model_fields` / Then 不含任何回填窗口字段。

### ③ slot_jobs 与排程

- **本条已由 T-A135 取代**（Q5 已裁定，见 §8.4；「不加入 `schedule()`」仍成立）。原结论：采用预读方案 A。只登记 `TASKS` 和 `LOCKED_TASKS`，不加入 `slot_jobs`，也不加入 `schedule()`，不写恒假开关或注释掉的钟点。§5.A 中「slot_jobs 设钟点」一句作废，Q5 澄清后另开单。
- 理由：`slot_jobs` 一旦列入就会在开市日的钟点窗口入队，`beat_tick` 按间隔入队，两者都违背 Q5「只能手动或测试入队」。
- G/W/T：
  - ~~`test_daily_bars_fetch_never_scheduled`~~（**已由 T-A135 取代**，改为 `test_daily_bars_fetch_slot_1715_open_day_only`，见 §8.4）：Given 一个已覆盖的开市日，北京时间 00:00–23:59 每 5 分钟取一个 now（`covered` 打桩为 True）/ When 调 `slot_jobs(settings, now)` / Then 结果里从不出现 daily_bars_fetch；同时 `schedule(settings)` 的键不含它。

### ④ 迁移与列缺省

- 结论（采用预读方案 A）：
  - `pre_close`：MONEY，可空。
  - `is_suspended`：boolean，可空，无 server_default。旧行保持 NULL；`upsert_daily_bars` 写正常行时写 false，停牌占位行写 true。
  - `source`：text，**可空**。CHECK：为空，或取 fake、mairui 之一。旧行和既有自检里的直接插入保持 NULL；`upsert_daily_bars` 要求 source 非空，否则在写库前抛 ValueError。§1「source 非空」改为「经写入口写入的行非空」。
  - `source_licence_id`：uuid，可空，**不加 FK**（先例是 `market.security_reconciliation_diffs.source_licence_id`），不进主键（Q7）。
  - 复用已有的非空 `fetched_at`，不另加列。
  - 停牌占位行：OHLC、pre_close、volume、amount 全部为空，只有 `is_suspended=true`。
  - downgrade：只要有一行 source 非空就拒绝，抛错且不删数据；否则删除上述 4 列和 CHECK。
- 迁移号：新文件，`down_revision` 为合入时的唯一头。T-A129 的 watchlist 迁移也定为 0031（`docs/contracts/watchlist.md`，分支 docs/T-A129）。**顺延规则**：先合入者用 0031；后合入者把文件名、revision 和 down_revision 顺延到下一个号，并指向先合入者。两边测试都用 alembic `ScriptDirectory.get_current_head()` 动态取头，不写死号码，并断言 `alembic heads` 只有一个。
- 理由：NOT NULL 会让 `test_ta26_rc1`、`test_tb91_fixes`、`test_p2n03_tracking`、`tb49c` 等直接插入 daily_bars 的自检在迁移后失败，而 A 的文件清单不含这些文件。新增一个 legacy 取值又会污染来源语义。
- G/W/T：
  - `test_migration_adds_nullable_columns_single_head`：Given 临时库在 0030 / When upgrade head / Then 4 列存在且都可空，`alembic heads` 只有一个头；插入一行不带 source 的旧式数据成功，插入 source 为非法值的行被 CHECK 拒绝。
  - `test_upsert_requires_source`：Given source=None / When `upsert_daily_bars` / Then ValueError，零写入。
  - `test_downgrade_refuses_when_sourced_rows_exist`：Given 已写一行 fake / When downgrade 到上一版 / Then 失败，行和列都还在；表里没有带 source 的行时 downgrade 成功、列被删除。
  - `test_normal_row_is_suspended_false`：Given fake 正常 bar / When upsert / Then 该行 is_suspended 为 false（不是 NULL）。

### ⑤ UpsertStats、同值比较、issue 和运行状态的落点

- 结论：
  - `UpsertStats` 是冻结 dataclass，字段为 `inserted: int`、`unchanged: int`、`conflicts: int`、`issues: tuple[str, ...]`（只放 `daily_bar_conflict:<code>:<date>`，按字典序）。
  - 同值比较列：open、high、low、close、pre_close、volume、amount、is_suspended。先把入参量化到列精度（MONEY 为 4 位小数）再精确比较，NULL 只与 NULL 相等。**不比较** fetched_at、source、source_licence_id：同值但来源不同算 unchanged，保留原行的来源。
  - 写法：先 `INSERT … ON CONFLICT DO NOTHING RETURNING`；没有插入的键读回比较，分为 unchanged 或 conflict。任何情况都不 UPDATE。
  - 例外（T-A153 裁定 C1，编排者 2026-11-14，见 `multi-source-ingest.md` §4）：已有行 source 为 `tdx_local`、写入方为 mairui 时，先写对账明细（kind 为 replaced_tdx_local），再在同一事务里 UPDATE 整行（source 改为 mairui）；对账明细写失败则不 UPDATE。这是唯一的跨源替换，其他来源组合仍不 UPDATE。
  - 运行记录：`fetch_and_record` 每次执行（休市日除外，见 ⑧）插入一行 pipeline_runs，kind=daily_batch，step=`daily_bars.fetch`，run_date=trade_date。
    - stats 只含：user_id、window_trading_days、codes（标的数）、inserted、unchanged、conflicts、missing、suspended、issues（排序后的字符串列表）。
    - 证券代码可以出现在 issue 字符串里；不得写入数量、成本、账户 id、用户名。
  - 状态：
    - off、mairui（C 之前）、日历未覆盖：skipped；
    - 有 missing 或 conflict：partial；
    - 其余：ok（范围为空时也是 ok，codes=0）；
    - 异常：failed，error 只写异常类型名（同 `workers/daily.phase`）。
  - B 判断「当日就绪」时，取该 run_date 下 started_at 最新的一行（B 的范围，这里只约定 A 不覆盖旧行）。
- 理由：与验收里的 inserted、unchanged 字样对齐；不 UPDATE 满足 Q8；状态取值都在 `pipeline_runs` 现有 CHECK 内，新 step 名与 tb76.* 共存。
- G/W/T：
  - `test_upsert_stats_fields_and_equal_after_quantize`：Given 已有行 close=10.1234，再写 close=10.12340 / Then inserted=0、unchanged=1、conflicts=0。
  - `test_same_values_different_source_is_unchanged`：Given 已有 fake 行，同值以 source=mairui、licence_id 为一个 uuid 写入 / Then unchanged=1，行的 source 仍为 fake。
  - `test_run_row_stats_shape`：Given fake 源、3 只中 1 只缺 / When `fetch_and_record` / Then pipeline_runs 新增一行，step 为 daily_bars.fetch，status partial，stats 键集合恰为上列 9 个，issues 含 `daily_bars_missing:<code>`。

### ⑥ 假源的注入方式与合成算法

- 结论：
  - 构造函数 `FakeDailyBarsSource(*, missing: frozenset[str] = frozenset(), suspended: frozenset[str] = frozenset())`，参数只能按关键字传。
  - **默认对每个请求的标的、[start, end] 内每个日历日各合成一根**；只为 is_open 日写行由 `fetch_and_record` 过滤，非开市日的 bar 被丢弃且不计数。
  - missing 中的标的不出 bar，出 `BarGap(reason=no_source, issue=daily_bars_missing:<code>)`。suspended 中的标的出停牌占位 bar，不出 gap。同一标的两边都有时按 missing 处理。
  - 「全部不出 bar」就是 missing 等于全部标的。不用 json 夹具；§4 提到的 `selfchecks/fixtures/daily_bars_fake.json` 不做。
  - 合成：种子取 sha256(code + "|" + ISO 日期) 的前 8 字节（不用 Python 内置 hash）。
    - pre_close 在 5–50 元之间；
    - close 与 pre_close 的比值在 [0.8, 1.2] 内；
    - open 落在同一带内；
    - high = max(open, close) × (1 + 小量)，low = min(open, close) × (1 − 小量)；
    - 价格量化到 0.01，volume 固定 10000（与 `replay/baseline.payload` 一致），amount = close × volume；
    - adj_type 固定 none（Q2）。
    - 各日独立，不做跨日递推：前一日 close 不必等于后一日 pre_close。
  - 契约不钉死黄金价格。测试只断言：两个实例输出相同；约束成立；同一 (code, date) 结果与调用顺序无关。
  - 不出指数（Q6，A 的范围不含基准），不写 factor_values（因子留给 B）。
- 理由：默认出 bar 符合「确定性合成」的原文，也让 A-5 这类幂等用例成立；无参默认加关键字注入，能让 T-T70 的各个场景同时变绿。
- G/W/T：
  - `test_fake_default_one_bar_per_code_day`：Given `FakeDailyBarsSource()`，两只标的，start=end=11-10 / Then 2 个 bar，is_suspended 为 false，gaps 为空。
  - `test_fake_missing_and_suspended_injection`：Given missing 含 A、suspended 含 B、C 正常 / Then A 只有 gap（no_source），B 是 OHLC 为空、is_suspended 为 true 的占位 bar，C 正常。
  - `test_fake_deterministic_and_bounded`：Given 两个独立实例，同一组 (code, date) / Then 输出完全相同，且 low ≤ min(open, close) ≤ max(open, close) ≤ high，close/pre_close−1 的绝对值不超过 0.2，volume 为 10000。

### ⑦ 停牌验收不依赖 B；suspended 与 GapReason

- 结论：
  - `test_suspended_placeholder_becomes_gap_not_bar` **移到实现单 B**，A 不导入 `app/marketdata/daily_snapshot.py`。
  - A 改用 `test_suspended_placeholder_row_written`（见下）。
  - A 不改 `GapReason`，停牌也不产出 BarGap。快照里「suspended」用哪套字符串空间（`features/pipeline.prepare` 的 gaps 字符串，还是给 `GapReason` 增值）由 B 裁定。
  - 提醒 B：`tracking/service` 读 daily_bars 时不过滤 close 为空的行，B 需要确认这类读方不受占位行影响。`reports/service` 用 close > 0、`/portfolio` 用 close 非空过滤，不受影响。
- 理由：派单要求 A 的验收不依赖 B 的模块（快照、解 analyze 闸）。§1 也写明停牌在「快照构建时」才转成 gap。
- G/W/T：
  - `test_suspended_placeholder_row_written`：Given fake 源 suspended 含 B，当日开市 / When `fetch_and_record` / Then B 一行：is_suspended 为 true，OHLC、pre_close、volume、amount 全为空，source 为 fake；stats.suspended=1；无 `daily_bars_missing:B`；状态 ok。
  - `test_impl_a_imports_no_b_module`：Given 静态扫描 `app/marketdata/daily_bars.py` 与 A 的测试文件 / Then 不引用 daily_snapshot 和 `workers/daily`。

### ⑧ covered() 的错误码与休市日运行记录

- 结论：**按现网 `reports/service.covered` 实现，不改 covered**。
  - covered 返回 False：休市，no-op。不插 pipeline_runs，无 issue，返回 0（与 `workers/daily.phase` 遇到休市时直接返回的做法一致）。
  - covered 抛 AppError，且错误码为 MAINTENANCE、details 的 issue 为 CALENDAR_NOT_COVERED：视为日历未覆盖。插一行 skipped，issues 为 calendar_not_covered，返回 0。其它 AppError 原样抛出。
  - §1「抛出 CALENDAR_NOT_COVERED」改读为上述判定；`aggregates/calendar` 的 `ErrorCode.CALENDAR_NOT_COVERED` 不在本路径上。
  - 判定顺序：off → mairui（C 之前）→ covered → 窗口 → 范围 → fetch → upsert。也就是说，off 在休市日也会记 skipped 和 daily_bars_source_off。
- 理由：改 covered 会牵动日报和钟点任务，超出 A 的范围。
- G/W/T：
  - `test_non_trading_day_noop_and_calendar_not_covered`（覆盖 §5.A 的同名用例）：Given 日历含 11-08 且 is_open 为 false，不含 11-11，fake 源 / When 分别以 11-08、11-11 执行 / Then 11-08：零写入，pipeline_runs 无新增行，返回 0；11-11：零写入，一行 skipped，issues 恰为 calendar_not_covered；两组都不出网。
  - `test_off_recorded_even_on_closed_day`：Given off，trade_date=11-08 / Then 一行 skipped，issue 为 daily_bars_source_off。

### ⑨ licence_id 的类型

- 结论：采用预读方案 A。签名为 `upsert_daily_bars(conn, result, *, source: str, licence_id: uuid.UUID | None, fetched_at: datetime) -> UpsertStats`。fake 和测试一律传 **None**，原样写入 `source_licence_id`。传入空串或其它非 UUID、非 None 的值时，在写库前抛 TypeError，**不做空串到 None 的规范化**。
- 理由：列是 uuid；Q7 只加可空列。
- G/W/T：
  - `test_licence_id_none_written_as_null`：Given licence_id=None / Then 行的 source_licence_id 为 NULL。
  - `test_licence_id_empty_string_rejected`：Given 空串 / Then TypeError，零写入。

### 测试落点、临时库与种子（定死）

- **放哪里**：A 的验收只有一套，放在 `tests/backend/unit/test_daily_bars_source_impl_a_t_t70.py`，由测试组 T-T70 维护（测试左移）。
  - 后端 T-B127 **不新增** `selfchecks/test_tb_dailybars_*.py`；§5.A 文件清单中这一项作废。
  - 依据：selfchecks 的集成库是 `selfchecks/test_tb70_replay.integration`，它断言 alembic 停在 0020，放不下新列；tests/backend/unit 已有 o61 临时库约定（`tests/backend/pg_o61.py`）。
  - T-T70 需要按本节调整：
    - 任务经 `jobs.TASKS` 查到后按 `(settings, trade_date=…, user_id=…)` 调用；
    - 场景用 `fetch_and_record` 加 `FakeDailyBarsSource(missing=…, suspended=…)`；
    - licence_id 传 None；
    - 「返回 0」只断言 int 0；
    - 停牌加快照的用例移给 B。
- **临时库先跑迁移**：
  - 沿用 `pg_o61.guard_temp_pg`（先核端口归属）、`template_db_name()`（默认 o61_tmp_0030）和 `validate_temp_db_name`，以 `CREATE DATABASE <tt70_…> TEMPLATE <模板>` 建库，断言 alembic_version 为 0030。
  - **然后只对临时库**执行 alembic upgrade head：URL 由 `libpq_sqlalchemy_url(临时库)` 经 `-x url=` 传入，不打印。断言版本等于 `ScriptDirectory.get_current_head()`。
  - 不升级、不改模板库；finally 里删除临时库；建库失败时 skip（同 `test_ta95_r6_g1_g3_t_t61`）。
  - 不起新实例，不做端口转发。
  - 纯单元用例不连库：Settings 校验、静态扫描、假源确定性、slot_jobs/schedule、签名。
- **种子**：需要，全部虚构，只写进临时库。
  - trading_calendar：先清空临时库里的这张表，再插 5 行：11-06 开、11-07 休、11-08 休、11-09 开、11-10 开（2026 年）；11-11 不插，用作未覆盖日。
  - securities：3 只 type=stock、listing_status=listed 的标的 A、B、C（列只填非空列 code、type、name、exchange）；外加 1 只 type=etf 的 D，用于资格过滤。代码沿用仓库已有合成夹具里用过的代码，**不得取自用户持仓文件或任何含股东代码的材料**。
  - users：u1、u2，都是 approved。
  - 持仓链（形状同 `test_tb74_candidates.setup`）：每个用户 accounts 1 行 → import_batches 1 行（committed、positions）→ broker_position_snapshots 1 行（version_no=1）→ broker_position_snapshot_items。u1 持 A、B，u2 持 C，D 挂在 u1 下验证资格过滤。
  - 仅 `test_universe_holdings_only_until_clarified` 额外需要：watchlist_items 1 行（u1、代码 E）和 1 个 scope=security 的 active strategy_instance（代码 F，链路同 `test_tb74_candidates.setup`）；断言只返回 A、B。

### 留给用户（不自行假设）

本节没有新增需要用户定的产品问题。~~Q3（窗口长度 N）、Q5（钟点）、Q1、Q2、Q4、Q6、Q7、Q8 仍按 §6 的保守做法执行，等用户答复。~~ **已由 T-A135 取代**：Q1、Q3、Q4、Q5 已裁定（§8）；Q2、Q6、Q7、Q8 仍按 §6 保守做法。

### T-T70 补充裁定（T-A131）

输入是测试 T-T70 报告（`/workspace/team/reports/T-T70.md`，分支 test/T-T70 的 `efc8cb8`）「剩余歧义」一节。该节共 7 条：第 1–6 条是技术歧义，在这里逐条裁定；第 7 条是 Q3/Q5，仍归用户，见文末。本小节只是补充，与 §7 ①–⑨ 和 Q3/Q5 的保守默认（窗口没有默认值、不自动回填；不排程、只能手动入队）一致。本小节与 §5 文首、§7 种子段不一致的地方，以本小节为准。

#### 补1　「回填窗口字段」的名单

- 结论：`Settings.model_fields` 中**任何字段名**（不区分大小写）都不得含有 window、backfill、lookback 这三个子串。另外，以 daily_bars_ 开头的字段只允许 `daily_bars_source` 一个。环境变量由字段名派生，所以不再单列。
- 理由：§7 ② 规定窗口只是任务参数（`daily_bars_fetch_task` / `fetch_and_record` 的 `window_trading_days`）。965598b 的 `app/config.py` 里现在没有字段含这三个子串，按子串断言不会误伤；只列举名字则会漏掉 `daily_bars_backfill_days` 这类变体。
- G/W/T：`test_no_settings_field_for_window`：Given `Settings.model_fields` / When 遍历字段名 / Then 没有字段名含 window、backfill、lookback；以 daily_bars_ 开头的字段名集合恰为 {daily_bars_source}。

#### 补2　`daily_universe` 的返回顺序

- 结论：`daily_universe(conn, owner, trade_date) -> list[str]` 返回**去重后按代码字符串升序**排列的列表（Python `sorted` 的顺序）。`fetch_and_record` 在多用户时，取各用户结果的并集，同样去重升序后再 fetch 一次（与 §7 ① 的「去重排序」相同）。
- 理由：返回值用 list 而不是 set，测试和 stats.codes 才能复现；`api/v1/portfolio` 读 daily_bars 时也用 `sorted(codes)`。
- G/W/T：`test_universe_holdings_only_until_clarified`：Given §7 种子以及 universe 专用的附加种子 / When `daily_universe(conn, u1, 11-10)` / Then 返回值**列表相等**于 sorted([A, B])，不再只比较集合。

#### 补3　种子里的 listing_status 必须写

- 结论：**必须写**。A、B、C、D 都写 `listing_status=listed`（T-A135 起，§8.2 新增的自选种子 E、E2 同样必须写）。§7 种子段「列只填非空列 code、type、name、exchange」改读为「填这 4 个非空列，再加 listing_status」。`daily_universe` 的资格过滤与 `workers/daily.analyze` 的 `security_not_eligible` 判定相同：type 为 stock 且 listing_status 为 listed 才纳入。**listing_status 为空也视为不合格**，不按 listed 推断。
- 理由：`market.securities.listing_status` 是可空列；`workers/daily.analyze` 对空值判为不合格。不写这一列，A、B 会被过滤掉，用例会误红。
- G/W/T：同一个用例 `test_universe_holdings_only_until_clarified`：Given 附加种子里再加一只证券 G（type=stock，listing_status 为空），并把 G 挂进 u1 的持仓快照 / Then 返回值里没有 G，也没有 D（etf）、E（自选）、F（实例）。

#### 补4　出网探针：测试怎样证明没有出网

- 结论：在单 A 里，「出网=否」只用下面两个探针证明，**不再使用** `ingest/netguard.netguard_blocks()` 的计数（它是恒返回 0 的占位）。测试**不调用** `netguard.install()`，因为钩子装上后无法卸载，会污染同一进程里的其它用例。
  1. socket 探针（写法同 `selfchecks/test_tb90_daily_pipeline` 的 guarded connect）：monkeypatch `socket.socket.connect` 和 `connect_ex`。放行 AF_UNIX，以及 AF_INET/AF_INET6 下的回环地址（127.0.0.0/8、::1，临时库就在回环上）；其它地址一律记录并抛 OSError。用例结束时断言记录为空。
  2. 入口探针：monkeypatch `ingest/egress.mairui_get`，改成计数后抛错的桩，断言计数为 0。
  3. 静态约束：`app/marketdata/daily_bars.py` 不得在模块顶层导入 `app.ingest.egress`、`app.ingest.netguard`、socket、httpx、requests、urllib.request。实现单 C 落地后，选源时需要的 `app/ingest/daily_bars.py` 只能在函数内延迟导入，不在这条禁令的名单里。
- 理由：单 A 没有 transport（transport 属于实现单 C），§5 文首说的「transport 探针」在 A 里没有对象。netguard 计数不能证明任何事。仓库里已有 guarded connect 的先例。
- G/W/T：
  - 所有标「出网=否」的 A 用例：Given 上述两个探针 / When 执行用例 / Then socket 探针的记录为空，并且 mairui_get 计数为 0。
  - `test_impl_a_has_no_network_imports`（新增，纯静态，不连库）：Given 解析 `app/marketdata/daily_bars.py` 的顶层 import / Then 不含上面列出的模块。

#### 补5　第二次 fetch 的 unchanged 落在哪里

- 结论：`fetch_and_record` 和 `daily_bars_fetch_task` 都**只返回 int（inserted）**，不返回 UpsertStats。`UpsertStats` 只是 `upsert_daily_bars` 的返回值。「第二次 unchanged=全部」写在**第二次运行新插入的那一行 pipeline_runs 的 stats.unchanged**。每次运行都插入新行，不更新旧行（§7 ⑤）。
- 理由：§7 ① 规定返回值为 int，这符合 `jobs.Task`；§7 ⑤ 已把 unchanged 列为 stats 的 9 个键之一。两处并不冲突，只是读取的位置不同。
- G/W/T：`test_fake_source_deterministic_and_idempotent`：Given u2（持 C）在 11-10 已用 fake 源跑过一次 / When 在新事务里再跑一次 `fetch_and_record` / Then 返回 0；daily_bars 的（code, trade_date, adj_type, fetched_at）集合不变；最新一行 pipeline_runs 的 stats 中 inserted 为 0、conflicts 为 0、unchanged 等于第一次运行后 daily_bars 的行数，issues 不多于第一次。

#### 补6　任务怎样拿数据库连接

- 结论：沿用 `workers/daily.phase` / `recover_task` 的做法，**不新增 Settings 字段**。
  - `daily_bars_fetch_task` 在函数体内延迟导入 `app.workers.jobs._engine`，避免与 `jobs.TASKS` 循环导入。它用 `_engine(settings)` 取引擎，连接串来自 `Settings.database_url`；值为 None 时 `_engine` 抛 RuntimeError，此时零写入。
  - 任务先校验参数，再开连接。参数错误包括 window_trading_days 不是正整数、user_id 不是合法 uuid 字符串，都抛 ValueError，并且两张表都不写。这一步排在 §7 ⑧ 的 off 判定之前。
  - 校验通过后，任务用一个 `engine.begin()` 事务完成选源、off/mairui 判定和 `fetch_and_record`。bars 和本次 pipeline_runs 行在同一事务里提交。
  - `fetch_and_record(conn, …)` **不自己 begin 或 commit**，事务由调用方负责，测试就是这样用 `engine.begin()` 包着调用的。
  - 事务里抛出异常时整体回滚。任务另开一个 `engine.begin()` 写一行 failed，error 只写异常类型名（同 §7 ⑤），然后原样抛出，由 `jobs.worker_tick` 记录。
  - 不做 advisory lock：并发由 `LOCKED_TASKS` 的 redis 锁负责（§7 ①）；即使重入，upsert 用 ON CONFLICT DO NOTHING，也是幂等的。
- 理由：仓库里每个任务都通过 `jobs._engine(settings)` 拿连接，引擎按 URL 缓存。测试只要把临时库 URL 传给 `Settings.database_url` 就能指向临时库，不必增加注入点。
- G/W/T：
  - `test_task_user_scope_union_and_single`（已有）：Given `Settings(app_env=test, daily_bars_source=fake, database_url=<临时库 URL 的明文字符串>)` / When 经 `jobs.TASKS` 调用 / Then 写入临时库，返回 3。
  - `test_task_without_database_url_raises_no_write`（新增，不连库）：Given 构造 Settings 时显式传 database_url=None（构造参数优先于环境变量和 .env），daily_bars_source 为 fake / When 调用任务 / Then 抛 RuntimeError。
  - 测试注意：`Settings.database_url` 是 SecretStr，必须传字符串。传给它的值应是 SQLAlchemy URL 对象 `render_as_string(hide_password=False)` 的结果，不能直接传 URL 对象，也不能用 `str(url)`（会把密码遮成星号）。这个值不打印、不写日志。

#### 留给用户（不变）

~~Q3（窗口长度 N）和 Q5（取数钟点）仍等用户答复。在答复之前，窗口没有默认值、不自动回填；不进 `slot_jobs`/`schedule()`，只能手动或由测试入队。~~ **已由 T-A135 取代**：见 §8.3（窗口仍无默认、不自动回填）与 §8.4（17:15 进 `slot_jobs`，仍不进 `schedule()`）。本小节不新增需要用户决定的问题。

## 8. 用户裁定落地（T-A135）

依据：`/workspace/team/rules/daily-bars-user-decisions-2026-11-10.md`（编排者记录的用户本人裁定，2026-11-10）。源码按 be/T-B128 `af77bb5` 核对。**本节与 §1–§7、§6 的保守默认冲突处以本节为准**；被推翻的原文已在原处标「已由 T-A135 取代」。Q2（复权因子）本单不改：缺因子仍走 `adjust_factor_missing`，不补 1。Q6、Q7、Q8 不变。

总原则（不因本节放宽）：

- 默认仍不出网。`daily_bars_source` 默认 off；没有运维安装的只读回执就不建 outbox、不开 socket。
- 遇 STOP、HALT、103、429，或 `DailyHaltError`/`EgressDenied`，仍整批立即停、不重试、剩余标的记 `daily_bars_upstream_halted`；HALT 不由代码清除（§3 原文不变）。
- 契约落地并经用户确认的实现合入之前，生产不自动调麦蕊。**真实首次调用按 [threat-model](../threat-model.md)「硬红线」两列表审批**；本处是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准；代理或其他角色转述的「用户同意」不算批准。

### 8.1 Q1：不设每日上限

> 2026-12-01 补注（§ADMIN-t777③）：本文各处「`daily_delivery.DAILY_HTTP_LIMIT=1`、`live_budget_issue()` 原样保留」只对日线各单成立。名单链路的每日上限改按 `docs/contracts/daily-lists-batch.md` 执行；各 `test_daily_http_limit_unchanged` 对 `DAILY_HTTP_LIMIT` 的期望，在名单实现的同一提交里按该文 §4 更新，对日线常量的断言不动。

> **T-A142 修订：** 本节的哨兵 `DAILY_BARS_HTTP_UNLIMITED`、`DAILY_BARS_HTTP_LIMIT` 与 `daily_bars_http_budget` 由 §9.3 的两个每批上限常量取代（单 C2）。「不设每日上限」本身不变：每日总量仍不封顶，靠每批上限加自动续接完成。回执校验（下文 ②）不变。

- 用户原话：不设置上限。表达方式：**一个显式的「不限」取值，而不是把默认值改成不限**。
- 配置名与位置（沿用 `master/daily_delivery.DAILY_HTTP_LIMIT` 的模块常量写法，不进 Settings，不读环境变量或回执）：放在单 C 的 `app/ingest/daily_bars.py`。
  - `DAILY_BARS_HTTP_UNLIMITED`：哨兵常量，值为字符串 unlimited。
  - `DAILY_BARS_HTTP_LIMIT`：默认值仍为整数 0。
- 判定（单 C 新增纯函数 `daily_bars_http_budget(value) -> DailyBarsBudget`，三种结果）：
  - 值为整数 0：**unset**。不建 outbox，transport 0 次，记 `daily_bars_http_budget_unset`，运行状态 skipped。
  - 值等于 `DAILY_BARS_HTTP_UNLIMITED`：**unlimited**。不做每日计数截断；每个标的每复权口径仍只按计划请求，不重试（见下文结构上界）。
  - 值为正整数 n（只允许测试 monkeypatch，生产代码不得出现）：**capped(n)**。第 n 次之后的标的记 `daily_bars_quota_deferred`，当日不重试，沿用 `test_budget_cap_reached_defers_rest`。
  - 其他任何值（负数、布尔、None、其他字符串、浮点）：按 unset 处理，同上，不抛错、不出网。
- 什么时候改成「不限」：单 C 合入时 `DAILY_BARS_HTTP_LIMIT` 仍为 0。另开一张「开放单」（建议单 D），在用户本人批准首次实调之后，以一次经评审的代码提交把它改为 `DAILY_BARS_HTTP_UNLIMITED`，提交说明引用本节与用户 Q1 原话。环境变量、回执字段、客户端参数都不能改变它（§3 原则不变）。
- 「开放真实麦蕊」须同时满足，缺一不出网：
  1. 环境变量 `DAILY_BARS_SOURCE` 为 mairui（运维配置）；
  2. 运维安装的只读回执 `/run/aia/receipts/mairui-daily-bars.json`，按 `daily_delivery.read_grant` 的规则校验（root 属主、0444、目录不可写、在 start–end 有效期内）；
     - **（T-A138 细化，以 be/T-B130=41259c0 的 `ingest/daily_bars.read_daily_bars_grant` 为准，解析方式同 `daily_delivery.read_grant`）**
     - kind：回执的 kind 字段取值为 `mairui_daily_bars`，与日 K outbox 的 kind 共用同一个模块常量 `KIND`。它与名单链路（`daily_delivery`）的 `mairui_daily_snapshot` 是两个不同的值，名单回执 `mairui-daily.json` 不能冒充日 K 回执。
     - 字段集合：JSON 对象的键必须**恰好**是下面 6 个，多一个或少一个都拒绝（例如多带 limit 字段会被拒）：
       - kind；
       - user_id（UUID）；
       - licence_id（UUID）；
       - receipt_id（UUID）；
       - not_before（带时区的 ISO 时间）；
       - expires_at（带时区的 ISO 时间）。
     - 校验项（缺一即拒）：
       - 文件：root 属主、权限恰为 0444、常规文件、不跟随符号链接、不超过 8192 字节；
       - 所在目录：root 属主、组和其他人不可写，路径中不含符号链接；
       - 内容：可解析为 JSON，kind 符合上文；
       - 时间：not_before 与 expires_at 都带时区，且 not_before 早于 expires_at；按注入的 clock 取 now，须满足 not_before ≤ now < expires_at；
       - user_id：与本次拉取的 owner 相同；
       - 不读证书：licence_id 只作记录，不据此读取任何证书或密钥。
     - 违反任意一项时：transport 0 次，零写入，pipeline_runs 记 `data_licence_unavailable`，运行状态为 skipped。
     - 回执里的任何字段都不影响预算。预算只看常量，即 `daily_bars_http_budget(DAILY_BARS_HTTP_LIMIT)`，并且在读回执之前判定（unset 时根本不读回执）。
     - 用例（41259c0 自检）：`test_receipt_expired_is_rejected`、`test_receipt_wrong_kind_is_rejected`、`test_receipt_non_json_is_rejected`、`test_receipt_user_mismatch_is_rejected`，以及正向对照 `test_valid_receipt_still_allows_unlimited_fetch`（仅测试里 monkeypatch 为哨兵）。
  3. `daily_bars_http_budget(DAILY_BARS_HTTP_LIMIT)` 的结果不是 unset（即开放单已合入）；
  4. 单 C 与开放单都已合入。
- 不动：`daily_delivery.DAILY_HTTP_LIMIT` 仍为 1，`live_budget_issue()` 不变；`ingest.yaml` 的 budget/shares/licences 不动；并发仍为 1。
- 结构上界（不是额度，是正确性不变量，单 C 必须满足）：一次运行的 transport 调用次数恰为「计划调用数」，即标的数 × 每标的请求段数（§8.3 的 ceil(W/k)）；提前停止时更少，永不更多。是否在此之外再加一道数值型「每批防失控上限」，见 §8.6 U3；用户答复前不加。
- G/W/T（单 C 测试）：
  - `test_daily_http_limit_unchanged`（改）：Given 导入模块 / Then `DAILY_HTTP_LIMIT` 为 1，`live_budget_issue()` 不变，`DAILY_BARS_HTTP_LIMIT` 为 0，`DAILY_BARS_HTTP_UNLIMITED` 存在且值为 unlimited。开放单合入时，在同一提交里把本例对 `DAILY_BARS_HTTP_LIMIT` 的期望改为哨兵，其余断言不动。
  - `test_http_budget_resolution_table`（新，不连库）：Given 0、哨兵、3、-1、True、None、字符串 0、2.0 / When `daily_bars_http_budget` / Then 依次为 unset、unlimited、capped(3)，其余全部 unset。
  - `test_unlimited_no_cap_calls_equal_planned`（新）：Given monkeypatch 为哨兵、回执与源齐备、假 transport、5 个标的、单日 / When fetch / Then transport 恰 5 次，无 `daily_bars_quota_deferred`，写 5 行。
  - `test_unlimited_still_halts_on_stop_103_429`（新）：Given 哨兵；假 transport 第 2 次返回 103（另两组为 429、运行前已有 STOP）/ Then 103/429 组恰 2 次、STOP 组 0 次，写 HALT，剩余记 `daily_bars_upstream_halted`，不重试；下一次 tick 在 HALT 存在时 0 次。
  - `test_limit_not_widened_by_env_or_receipt`（新）：Given 限额常量为 0，同时设置名为 DAILY_BARS_HTTP_LIMIT 的环境变量为大数、回执 JSON 里多放一个 limit 字段 / Then 仍 transport 0 次，记 `daily_bars_http_budget_unset`。
  - `test_mairui_requires_receipt_and_budget`（不变）。

### 8.2 Q4：范围 = 持仓 + 本人有效自选

- `daily_universe(conn, owner, trade_date) -> list[str]`（签名不变）取并集：
  - 持仓：`api/v1/portfolio._account(...).positions`（不变）；
  - 自选：`watchlist_items` 中 user_id 为 owner、`removed_at IS NULL` 的 security_code（与 `reports/service.build`、`intraday/engine` 读自选的条件相同）。自选代码由 `/watchlist` 写入时已规范化，原样使用，不再变换大小写。
  - **不含**：scope=security 的实例标的（`workers/daily.analyze` 只在代码属于持仓或自选时才求值，实例标的已被覆盖）、watch_group、基准（Q6 不变）、他人的自选。
- 资格过滤对并集整体执行，不变：type 为 stock 且 listing_status 为 listed；listing_status 为空视为不合格。
- 去重升序（`sorted`）。多用户时 `fetch_and_record` 取各用户结果的并集再去重升序（§7 补2 不变）。不按 added_at 做 PIT 过滤：取运行时刻的有效自选。
- 快照范围随之扩大：`daily-snapshot-from-bars.md` 的 `build_owned_snapshot` 直接用 `daily_universe`，自选代码会进本人快照（见该文 §11）。这正好让 `analyze` 对 account 范围实例里的自选代码求值，而不是记 `owned_source_security_missing`。
- 调用量：N 为全体 approved 用户「合格持仓 ∪ 合格有效自选」去重后的个数，N ≤ Σ（持仓数 + 自选条数上限）。自选上限来自权益或 `config/realtime.yaml` 的 `watchlist.per_user_cap`（默认 100）。
- 不需要迁移（`watchlist_items` 已由 0031 提供）。
- G/W/T：
  - `test_universe_holdings_and_active_watchlist`（取代 `test_universe_holdings_only_until_clarified`；§7 种子段与补2、补3 中对旧名的引用都改读为新名）：Given §7 种子与补3 的 G；u1 另有自选 E（stock、listed，有效）、E2（stock、listed，removed_at 有值）、A（与持仓重复）、D（etf）；u2 自选 C2（stock、listed）；实例 F / When `daily_universe(conn, u1, 11-10)` / Then 列表相等于 sorted([A, B, E])：无 E2、D、F、G、C、C2，A 只出现一次。
  - `test_universe_watchlist_only_owner`（新）：Given u1 无持仓、只有有效自选 E / Then 返回 [E]；u2 的结果不含 E。
  - `test_task_user_scope_union_and_single`（Given 加 u2 有效自选 E）：Then 不给 user_id 时写 A、B、C、E；user_id=u1 时不写 E。

### 8.3 Q3：首次回填近 3 年；前置为 upsert 分批

**前置（必须先合入，否则不得触发任何多日窗口的真实回填）：`upsert_daily_bars` 分批。**

- 原因：每行 14 个绑定参数，一条多 VALUES 语句超过 4,681 行（65535 ÷ 14 取整）就会撞 PG 参数上限。3 年窗口下 N 只即约 N × 730 行。
- 做法：
  - 常量 `UPSERT_BATCH_ROWS`，值 1000（`app/marketdata/daily_bars.py`），并在模块导入时断言它乘以每行参数数不超过 65535。
  - 写入前按 (code, trade_date, adj_type) 升序排序，再按 1000 行切块；每块一条 `INSERT … ON CONFLICT DO NOTHING RETURNING`。
  - 每块的读回比较只查本块未插入的键，用 (code, trade_date, adj_type) 元组 IN（顺带完成 T-A132 非阻塞项⑶），不再用三个独立 IN 做笛卡尔范围查询。
  - `UpsertStats` 跨块累加；issues 全局排序去重。签名、返回类型、不 UPDATE 的规则都不变（T-A153 C1 例外：已有行为 `tdx_local`、写入方为 mairui 时按 `multi-source-ingest.md` §4 替换）。
- 事务边界：全部块都在调用方的同一个事务里（`fetch_and_record` 仍不 begin/commit；`daily_bars_fetch_task` 用一个 `engine.begin()`），本次运行只写一行 pipeline_runs。任一块出错整体回滚，任务另开事务写 failed（§7 补6 不变）。不做逐块提交：那会让失败的运行留下半截数据，也与「一次运行一行运行记录」冲突。
- 不需要迁移。

**「3 年」的口径**

- 仍走 `window_trading_days` 参数，不进 Settings，没有默认值（§7 ②、补1 不变：Settings 字段名仍不得含 window、backfill、lookback）。
- 新增纯函数 `backfill_window_days(conn, trade_date: date, years: int) -> int | None`（`app/marketdata/daily_bars.py`）：
  - 起点 start 为 trade_date 往前 years 个公历年的同月同日（2 月 29 日回落到 2 月 28 日）。
  - 返回 trading_calendar 中 start < date ≤ trade_date 且 is_open 的天数，即按日历实际开市日计，不用每年 250 天之类的估算。
  - 日历覆盖检查：[start, trade_date] 内每个公历日都必须有日历行（行数等于天数），不满足时返回 None。
  - years 不是正整数时抛 ValueError。
- 日历覆盖不足：`backfill_window_days` 返回 None，触发方不入队，报 `calendar_not_covered`，**不缩短窗口**。§7 ② 原有的「窗口超出日历时零写入、记 `calendar_not_covered`」仍兜底。
- 量级：每年约 242 个开市日，3 年约 720–735 天，以日历为准。

**怎样触发（用户原文没有要求自动回填，所以不自动）**

- 新增命令 `python -m app.cli daily-bars-backfill --years 3 [--trade-date YYYY-MM-DD] [--apply]`（`app/cli/daily_bars_backfill.py`，注册进 `app/cli/__main__.COMMANDS`）：
  - trade-date 缺省为「数据已是完成版」的最近开市日：今天是开市日且北京时间已过 17:45 时取今天，否则取今天之前最近的开市日。显式给出今天而当前早于 17:45 时拒绝（退出码非零、不入队）。理由：upsert 不覆盖，17:10 之前取到的当日行会一直是非完成版，当日快照只能把它记为 `daily_bars_not_final`。
  - 默认只读演练：输出 window_trading_days、标的数 N、预计行数、预计 SQL 语句数、预计调用数，**不输出证券代码**，不入队、不写库。
  - 加 `--apply` 时只往 `jobs:worker` 推一条 daily_bars_fetch 任务，args 为 trade_date 和 window_trading_days，不带 user_id，然后返回。它不自己取数，所以锁、不重试、出网条件全部沿用任务本身的规则。
  - `--apply` 是运维动作：须在 §8.1 的开放条件都满足、并经用户本人批准后执行。交易日北京时间 17:00–17:45 之间不得运行，以免与 17:15 的钟点任务争 `LOCKED_TASKS` 锁，因为被锁跳过的那次钟点任务不会重排。
- 新进入范围的标的（新买入、新加自选）不自动补历史：从进入范围那天起每天取当日，历史缺日由 `prepare` 如实记 `daily_bar_missing:<date>`。要补就再手动跑一次本命令：已有行是 unchanged，幂等；代价是全体标的重新请求一遍。是否自动补，见 §8.6 U2。

**调用量粗估（不编造持仓数）**

- 记 N 为 §8.2 的标的数，W 为 `backfill_window_days` 的结果（约 730），k 为一次 history 调用最多能返回的交易日数（【待 T003】，未实测）。只取 adjust=none（Q2 不变）。
  - 首次回填调用数 = N × ceil(W / k)；若一次调用就能覆盖整个窗口，即为 N。
  - 回填行数约 N × W（停牌占位行也计在内）；SQL 语句数 = ceil(行数 / 1000)。
  - 每日增量调用数 = N，行数 = N。
  - 示意（不是假设）：N 为 10 时约 7,300 行、8 条语句；N 为 150 时约 110,000 行、110 条语句。
- 单 C 的 history 分段：k 小于 W 时按 k 切段，段与段之间不重试；任何一段触发停止规则就整批停（§3）。

**G/W/T**

- `test_upsert_batches_under_param_limit`：Given 5,000 根 fake bar（例如 10 只 × 500 天，直接构造 `DailyBarsResult`）/ When `upsert_daily_bars` / Then inserted 为 5000；用 SQLAlchemy 的 `before_cursor_execute` 计数，对 daily_bars 的 INSERT 恰为 5 条，每条绑定参数数不超过 65535。
- `test_upsert_batch_constant_bound`（不连库）：Then `UPSERT_BATCH_ROWS` 为 1000，乘以每行参数数后不超过 65535。
- `test_upsert_batched_stats_aggregate`：Given 已有 1,500 行（其中 1 行将以不同 close 再写），再写 2,500 行（含这 1,500 个键）/ Then inserted 为 1000、unchanged 为 1499、conflicts 为 1，issues 恰为那一条冲突。
- `test_upsert_batched_atomic_on_error`：Given 第 2 块执行时注入异常 / When 在 `engine.begin()` 内调用 / Then 回滚后 daily_bars 零新增（第 1 块也不留）。
- `test_backfill_window_days_three_years`：Given 合成日历覆盖 2023-11-10 至 2026-11-10 / When `backfill_window_days(conn, 2026-11-10, 3)` / Then 等于 2023-11-10（不含）到 2026-11-10（含）之间的 is_open 行数；另一组以 2024-02-29 为 trade_date 时，起点为 2021-02-28。
- `test_backfill_window_days_calendar_short`：Given 日历最早只到 2025-01-01 / Then 返回 None；日历中间缺一天时也返回 None。
- `test_backfill_cli_dry_run_default_no_enqueue`：Given 假 Redis / When 不带 `--apply` 运行 / Then 队列长度不变，输出不含任何证券代码，库零写入。
- `test_backfill_cli_apply_enqueues_once`：Given 假 Redis / When 带 `--apply` / Then 队列恰多一条，task 为 daily_bars_fetch，args 恰为 trade_date 与 window_trading_days；日历不足时不入队、退出码非零、输出含 calendar_not_covered。
- `test_backfill_cli_refuses_today_before_1745`：Given 今天为开市日、北京时间 16:00 / When 显式 `--trade-date` 为今天并带 `--apply` / Then 不入队、退出码非零；不给 trade-date 时取上一开市日。
- `test_no_settings_field_for_window`（不变）。

### 8.4 Q5 / QB1：交易日北京时间 17:15 自动取数；analyze 仍 17:30

- 推翻 §7 ③「不进 `slot_jobs`」。仍然**不进 `schedule()`**（间隔排程），仍然**不进 `RETRY_TASKS`**，仍在 `LOCKED_TASKS`。
- 接入（`app/workers/jobs.py`，照现有 18:00、17:30 分支的写法）：
  - 新常量 `DAILY_BARS_FETCH_TIME`，值为 17:15（与 `CODE_MAP_TIME` 同风格；不进 Settings，补1 不变）。
  - `slot_jobs` 新增一支：北京时间落在 [17:15, 17:15 + `SLOT_WINDOW_S`)，即 [17:15, 17:30) 时，用 `_engine(settings).connect()` 调 `reports/service.covered(conn, 北京日期)`；为 True 才排 (DAILY_BARS_FETCH, 17:15, {trade_date: 北京日期 ISO})。不带 user_id（全体 approved 用户），不带 window_trading_days（只取当日）。
  - 交易日判定就是 `covered`：休市不排；日历未覆盖时与现有 17:30 分支一样由 `covered` 抛错，本单不改这一既有行为。
  - `beat_slots` 对它不调用 `record_intent`、不调用 `read_grant`（beat 容器不挂回执卷；出网条件在 worker/ingest 里判，见 §8.1）。去重键沿用 `beat:slot:<task>:<YYYYMMDD>:1715`，同一窗口只推一次。
  - 源为 off 时照样排；任务自己记 skipped 和 `daily_bars_source_off`（§7 ⑧ 不变），「没开源」在运行记录里可见。
- 与 17:10–17:30 完成版窗口的关系：
  - 钟点窗口 [17:15, 17:30) 落在完成版窗口内。正常情况下取到的行 fetched_at 不早于 17:10，`is_final` 为真，且早于 17:30 截止。
  - fetched_at 口径（单 C 必须遵守）：真实源写入的 fetched_at **不得早于该行数据实际收到的时刻**；一次运行只用一个 fetched_at 时，取最后一个响应收到之后的时刻。fake 源可沿用 `fetch_and_record` 的开始时刻或注入值。
  - 取数拖过 17:30：这些行的 fetched_at 晚于 17:30，当日快照把对应标的放进 omitted 并记 `daily_bars_after_asof:<code>`，当日不求值；不改 as_of，不等待，不补跑。这些行仍是完成版，次日起作为历史 bar 进入快照（`daily-snapshot-from-bars.md` §10 J14）。
  - 若 17:30 时取数事务还没提交，analyze 看不到运行记录，记 `daily_bars_not_ready`。compose 里 worker 未设 replicas（默认 1），按 FIFO 执行；单副本时 analyze 会排在取数之后，此时走上一条。
- 重试与锁：失败不重试（不进 `RETRY_TASKS`，`_after_failure` 对它无动作）；运行中又到达同名任务时 worker 返回 locked 并丢弃，不重排。当日错过即为如实缺口，次日钟点照常。
- 快照仍由 analyze 惰性生成：`daily_bars_ready`、`build_owned_snapshot` 不注册任务、不进 `slot_jobs`/`schedule()`（`daily-snapshot-from-bars.md` §1 不变）。
- 「此前卡上的 18:30 作废」指此前卡里「每天 18:30 取数」那个选项。`CODE_MAP_TIME` 不变。~~它不改变 `REPORT` 的 18:30 钟点~~：用户 11-10 答卡「日报提前到17:30」，`REPORT` 改为紧跟 analyze 生成，见 §9.1。
- 17:15 时麦蕊当日数据是否已经完整，没有实测（【待 T003】）。首次实调时由运维记录，结果不符再报编排者。
- G/W/T：
  - `test_daily_bars_fetch_slot_1715_open_day_only`（取代 `test_daily_bars_fetch_never_scheduled`；后端 `selfchecks/test_tb127_daily_bars.py` 里的同名副本一并改）：Given `covered` 打桩为 True、`_engine` 打桩，北京时间 00:00–23:59 每 5 分钟一个 now / When `slot_jobs(settings, now)` / Then daily_bars_fetch 恰在 17:15、17:20、17:25 三个 now 出现，slot 为「当日 YYYYMMDD:1715」，args 恰为 {trade_date}；`covered` 为 False 时一次也不出现；`schedule(settings)` 的键不含它。
  - `test_task_registered_locked_not_retried`（不变）。
  - `test_beat_slots_fetch_once_no_intent_no_grant`（新）：Given 假 Redis，now 为开市日 17:16 / When 连续两次 `beat_slots` / Then 只推一次；`record_intent` 与 `read_grant` 的计数桩都为 0 次。
  - `test_fetch_locked_skip_not_retried`（新）：Given 锁已被占 / When `worker_tick` / Then 结果为 locked，`jobs:delayed` 为空。
  - `test_mairui_fetched_at_not_before_last_response`（单 C，新）：Given 假 transport 的最后一个响应在 t / Then 写入行的 fetched_at 不早于 t。
  - 快照侧用例见 `daily-snapshot-from-bars.md` §11。

**例行收盘状态发布现行规则（#861）**

- 当前批 A1 由 `app/ingest/daily_bars_consumer.py:_publish_routine_close` 在提交后检查。有写入、状态为 `ok` 或 `partial` 的例行批须提供字符串 `stats.fetched_at`，按 API 契约 §1 严格解析为 UTC 瞬时且不晚于发布钟（含等号）。该时点须能转北京，归日等于批次交易日且钟面严格晚于 15:00，否则零发布、零认领。帧的 `data_as_of` 为该采集时点转北京后的 `isoformat()`（`+08:00`）。
- 整日完成由同文件 `_routine_close_complete` 核验。对参与批，除 `inserted`、`replaced` 均为整数 0（`replaced` 缺省按 0）外，均须提供可严格解析且不晚于发布钟的字符串 `fetched_at`。未来或无效证据阻断整日完成，合格当前批至多发 `partial` 且不占当日 `fresh` 认领键。参与批的该项检查只核格式与上界。
- H1 现行例外（待加固）。`inserted` 为整数 0 且 `replaced` 缺省或为整数 0 时，先免核 `fetched_at`，再检查批次状态，覆盖零写入的 `ok` 批和通过后续检查的限额续批 `partial` 批。采集路径仅在有日线写入且 `last_received` 非 `None` 时记录该字段，出处为 `app/ingest/daily_bars.py:fetch_mairui_daily_bars`。
  - 限额续批的 `issues` 集合须恰为 `{"daily_bars_quota_deferred"}`。`_settled_plan` 要求 `plan` 为每页含三个字符串的列表，`reserved` 与 `settled` 为整数，且 `0 < reserved <= len(plan)`、`settled == reserved`。尾部 `plan[reserved:]` 须非空，并与序号紧接、同一证书的下一批 `remaining` 一致。下一批 `plan` 也须符合页列表形状，未纳入其计划的尾部页须通过 `ready_for_window` 核验。整日完成仍要求最后一批为 `ok`，完成检查通过后，合格的当前 `ok` 批可认领 `fresh`。
- H2 现行去重处理。每用户、每交易日的 `fresh` 键用 `SET NX` 认领，TTL 为 24 小时。仅当本次自己取得认领且 `publish(..., daily-close:<id>)` 返回空串（批次去重、未写新帧）时，去重分支释放该键。NX 失败直接返回并保留已有键，写出新 `fresh` 帧后保留该键至过期。Redis 异常分支仍尝试释放本次取得的键。当前用普通 `DEL`，认领 token 与 Lua 比对删除待加固。出处为 `_publish_routine_close` 与 `app/notify/transport.py:publish`。
- HTTP 正式日线要求 `fetched_at` 不早于行自身交易日北京时间 17:10，且不晚于查询 `as_of`。出处为 `quotes_read.py:_daily_closes` 与 `daily_finality.py:final_daily_bar_clause`。发布器现行按当前批钟面严格晚于 15:00 检查，人工构造的 17:10 前批仍可能发出状态帧。该差异是基线 ADJ-04（#850 暂缓）。
- 本人日线快照由 `daily_snapshot.py:build_owned_snapshot` 构建，仅对快照日当日行要求 `fetched_at` 落在快照日北京时间 [17:10, 17:30]。历史行的入选时点条件由 `_include_historical` 检查，要求 `fetched_at` 不晚于快照日 `as_of`（17:30）。`_bar_item` 仍按行自身交易日北京时间 17:10 标记 `is_final`。见 [日线快照契约 §10 J14](daily-snapshot-from-bars.md)。

### 8.5 改动清单与迁移

- 无新迁移（分批、范围、排程、常量都只改代码）。
- 建议拆单（都可离线完成，不出网）：
  - A 补丁单：`upsert_daily_bars` 分批；`daily_universe` 加自选；`slot_jobs` 17:15 接入；`backfill_window_days` 与 `daily-bars-backfill` 命令；`fetch_and_record` 改用源对象的 name 写 source，不再写死 fake（T-A132 非阻塞项⑴，单 C 前必须完成）。
  - 单 C：`DAILY_BARS_HTTP_LIMIT` 为 0 与 `DAILY_BARS_HTTP_UNLIMITED` 哨兵、`daily_bars_http_budget`、fetched_at 口径、结构上界。
  - 开放单 D（用户本人批准首次实调后才开）：常量改为哨兵；运维装回执、设 `DAILY_BARS_SOURCE`。

### 8.6 只有用户能定的（本单新增）

> **T-A142：** U1、U2、U3 已由用户 11-10 答卡 t809s2732 答复，落地见 §9.1、§9.2、§9.3。下表只作历史记录。

| # | 问题 | 答复前做法 |
|---|---|---|
| U1 | 用户原文是「analyze / 日报仍在 17:30 出」。但现网 `slot_jobs` 里 analyze 在 17:30，`REPORT`（daily_report 生成）在 18:30。日报保持 18:30 生成，还是要求提前？ | 不改 `REPORT` 的 18:30 |
| U2 | 新进入范围的标的（新买入、新加自选）要不要自动补近 3 年历史？ | 不自动；手动 `daily-bars-backfill` |
| U3 | 在「不设每日上限」之外，要不要再加一道数值型「每批防失控上限」（一次运行超过若干次调用就停）？架构建议加，作为兜底，数值由用户定 | 不加；只靠结构上界和 STOP/103/429 停止规则 |

## 9. 用户 11-10 答卡落地（T-A142）

依据：`rules/daily-bars-user-decisions-2026-11-10.md` 末节，用户答卡 t809s2732 原话：「日报提前到17:30」「新加的股票自动补3年历史」「按不突破上限设置，然后多次续接」。编排者裁定与原话的出入见 `reports/T-A142.md`；本节以原话为准。

**S3-5 修订依据（G-STAGE3-1113，用户 t1062u「好，按这个执行」）：** §9.3 改为日常 500／回填 2,000 两个每批开放值，默认仍都为 0；§9.6 全市场「只存不推」结案。阶段令参数表转引上述规则文件中「编排者据此落实」及用户 t863u「你自己拿主意」后的裁定；`reports/T-A142.md` 原「不采用回填 2,000」由本次授权取代，保留为历史，不再适用于当前 §9.3。旧报告及规则文件原件本次未取得，转引未独立核实；本次可核依据为阶段令与 main 现行契约。日报、自动补历史、串行停止规则与通达信 T-A143 语义不变，文档合入不代表批准实调。

**不变的红线：** 真实调用仍不放开。§8.1 的四个前提仍须同时满足，其中「开放」只能由开放单 D 的一次经评审的代码提交完成，并且单 D 按 [threat-model](../threat-model.md)「硬红线」两列表审批首次实调后才开；本处是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准。本节所有新增常量的默认值都使默认部署 0 次出网。

### 9.1 日报 17:30：REPORT 紧跟 analyze

- 时序（北京时间，开市日）：17:15 `daily_bars_fetch`（§8.4 不变）→ 17:30 analyze（`ANALYZE_AS_OF` 17:30、`FINAL_AFTER` 17:10 不变）→ analyze 结束后立即 REPORT。
- 依赖：REPORT 读 analyze 的结果，所以必须在 analyze **结束之后**运行；两者仍是两个任务，不合并。理由：`reports/service.build` 与 analyze 的事务、幂等、`recover_task` 的恢复都按两个任务设计，合并改动更大。
- 最小改动（`workers/jobs.py`）：
  - `slot_jobs` 的日终分支只保留 17:30 一个窗口；REPORT 的钟点由 18:30 改为 17:30，`beat_slots` 仍在 17:30 对 ANALYZE 与 REPORT 各调一次 `record_intent`（恢复用），但**只推 ANALYZE**，不直接推 REPORT。
  - `worker_tick` 里 analyze 结束时（成功，或失败但已转入重试/最终失败，二者都算）推一次 REPORT，参数取 analyze 的 trade_date 与 user_id；成功时照旧再推 TRACKING。analyze 的重试后来成功时，再推一次 REPORT，日报按既有指纹规则生成新修订或不变。
  - 为什么不让 beat 在 17:30 同时推两个：worker 多副本时 REPORT 可能先于 analyze 完成，日报会误记 `pipeline.analysis`。链式推送在单副本、多副本下都成立。
  - 推链若丢失（worker 在推 REPORT 前崩溃），由已有的 REPORT intent 与 `recover_task` 补推。
- 17:30 时取数未完成或失败（与 §8.4、`daily-snapshot-from-bars.md` §11.3 一致，不另设规则）：日报照常生成，不等取数，不重跑 analyze。
  - 取数事务未提交或失败：analyze 记 `daily_bars_not_ready`，日报 gaps 有 `pipeline.daily_bars_not_ready`（today S6）。
  - 取数在 17:30 后才完成的标的：记 `daily_bars_after_asof:<code>`，当日不求值，当天不回填进日报；这些行仍是完成版，次日作为历史 bar。
  - 不采用「等取数完成再出日报」：会让 17:30 日报变成不定时，且与 as_of 截止口径冲突。
- 容量提示（非阻断，运维观测）：实测串行约 1.85 秒/次，17:15–17:30 的 15 分钟最多约 480 次。日常范围（持仓 ∪ 自选）超过约 480 只时，超出部分必然落入 `daily_bars_after_asof`，属于如实缺口。
- 日报 17:30 只改钟点，不改 `CODE_MAP_TIME`（18:30，每月一次的北交所代码对照）。

G/W/T（新单 N1，后端）：
- `test_report_slot_is_1730_chained_after_analyze`（新）：Given `covered` 为 True，北京时间每 5 分钟一个 now / When `slot_jobs` / Then ANALYZE 与 REPORT 只在 17:30、17:35、17:40 出现，slot 为「当日 YYYYMMDD:1730」；18:30 窗口里没有 REPORT（只剩月初的 SYNC_CODE_MAP）。
- `test_beat_1730_pushes_analyze_only_records_both_intents`（新）：Given 假 Redis、开市日 17:31 / When `beat_slots` 两次 / Then 队列只有一个 ANALYZE；ANALYZE 与 REPORT 的 intent 各一条。
- `test_worker_pushes_report_after_analyze_ok_or_failed`（新）：Given 队列里一个 ANALYZE，分别让它成功、抛错 / When `worker_tick` / Then 成功时队列为 TRACKING 与 REPORT；失败时队列有 REPORT，`jobs:delayed` 有 ANALYZE 的重试。
- `test_report_1730_with_fetch_not_done_lists_gap`（新，连库，归测试隔离库）：Given 当日无取数运行记录 / When analyze 与 REPORT 依次运行 / Then 日报 ready，gaps 含 `pipeline.daily_bars_not_ready`，没有等待或重跑。

### 9.2 新加持仓、自选自动补 3 年历史

- 触发点：`confirm_import`（导入持仓确认成功，事务提交后）与 `add_watchlist`（POST /watchlist 返回 201 后）。只对「本次新进入 `daily_universe` 的代码」触发；导入撤销、自选删除不触发。
- 入队：复用 `daily_bars_fetch` 任务，不新增任务名。`daily_bars_fetch_task` 新增可选参数 codes（已规范化的代码列表，非空时只取这些代码，且须是该 owner `daily_universe` 的子集，否则任务记 `ValueError` 失败，不出网）。参数为：
  - trade_date：取「最近一个已可取的开市日」，即复用 `cli/daily_bars_backfill._default_trade_date` 的规则（开市日 17:45 前取前一开市日）。所以开市日 17:00–17:45 期间加入的股票**不补当日**，当日 bar 由 17:15 批或次日批负责；
  - window_trading_days：`backfill_window_days(conn, trade_date, 3)`；日历不足 3 年时为 None，此时不入队，记一条 skipped 运行，issue 为 `calendar_not_covered`；
  - user_id：本人；codes：新代码；trigger：import 或 watchlist。
- 时间窗：开市日北京时间 [17:00, 17:45) 内触发的，不立即入队，放进 `jobs:delayed`，到 17:45 再放出；这一窗口与 17:15 批共用串行单连接（§9.3），避免把 17:15 批挤成 locked。回填批在开市日运行到 17:00 时，剩余标的按 §9.3 顺延到 17:45。
- 去重（已有足够历史不重复补）：新增 `backfill_ready(conn, code, trade_date, window)`，满足任一即视为已就绪、不入队、不请求：
  - daily_bars 里该代码在窗口内每个开市日都有行（停牌行也算）；
  - 该代码已有一次 ok 的回填运行覆盖同一窗口，且最早一行晚于窗口起点（上市晚于窗口，源已确认没有更早历史）。
  - 同一代码同一 trade_date 的入队另用 Redis `SET NX` 去重键，TTL 同 `SLOT_TTL_S`，防止反复添加删除自选导致重复入队。
- 默认 LIMIT=0、源为 off 或不出网时：照常入队；任务记 skipped 运行，issue 为 `daily_bars_source_off` 或 `daily_bars_http_budget_unset`，stats 带 codes 与 window。这条运行记录就是「待补」记录；API 不报错、不改变 201 或确认结果，也不出网。单 D 开放后，待补项不靠另一张表：由 `backfill_ready` 从数据推出，运维跑一次 `daily-bars-backfill --years 3 --apply` 即可补齐，已就绪的自动跳过。
- 无新迁移。

G/W/T（单 A2，后端）：
- `test_confirm_import_enqueues_backfill_for_new_codes_only`（新）：Given 已有持仓 A 的完整 3 年行，导入新增 B / When `confirm_import` 成功 / Then 队列恰有一个 daily_bars_fetch，codes 只含 B，window 等于 `backfill_window_days` 的结果。
- `test_add_watchlist_enqueues_single_code_backfill`（新）：Given 开市日 16:00 / When POST /watchlist 加 C / Then 201，队列有一个 daily_bars_fetch，codes 只含 C，trade_date 为前一开市日。
- `test_backfill_trigger_1700_1745_delayed_not_today`（新）：Given 开市日 17:10 加自选 / Then 队列为空，`jobs:delayed` 一条，放出时刻为当日 17:45，trade_date 为前一开市日；17:44:59 仍在 delayed，17:45:00 放出。
- `test_backfill_ready_skips_enqueue`（新）：Given C 的窗口行齐全，或已有 ok 回填运行且最早行晚于窗口起点 / Then 不入队。
- `test_backfill_dedupe_key_once_per_day`（新）：Given 同日两次添加、删除、再添加 C / Then 只入队一次。
- `test_backfill_limit_zero_records_pending_no_network`（新）：Given 源为 mairui、上限常量为 0 / When 运行 / Then transport 0 次、`egress.mairui_get` 0 次，skipped 运行带 codes 与 `daily_bars_http_budget_unset`；POST /watchlist 仍为 201。
- `test_fetch_task_codes_must_be_universe_subset`（新）：Given codes 含不在本人范围内的代码 / Then 任务失败为 ValueError，transport 0 次。

### 9.3 每批上限与断点续跑（取代 §8.1 哨兵与 §8.6 U3 的保守默认）

- 用户原话「按不突破上限设置，然后多次续接」。落地为：**每批**有上限，**每日**仍不封顶（Q1 不变），一批用完自动接下一批。
- 常量（`app/ingest/daily_bars.py` 模块常量，不进 Settings，不读环境变量、回执或 CLI 参数）：
  - `DAILY_BARS_BATCH_LIMIT`：日常批上限，默认整数 0；开放后的值为 500。仅用于 17:15 例行批和 §9.2 新股／新加自选补历史批。
  - `DAILY_BARS_BACKFILL_BATCH_LIMIT`：回填批上限，默认整数 0；开放后的值为 2,000。仅用于 `daily-bars-backfill --apply`，包括 §9.6 的 market 回填。
  - 硬上界 `DAILY_BARS_BATCH_CEILING` 为 2,000，覆盖回填开放值；日常批另受 500 的批型边界约束，不能借用回填额度。批型由服务端触发入口确定，新股补历史即使带 `window_trading_days` 也仍属日常批，不能仅凭窗口非空选回填上限；环境变量、回执及外部调用参数不能提升额度。
  - 出处：G-STAGE3-1113 参数表（日常 ≤500／回填 ≤2,000，转引 11-10 用户决定文件「编排者据此落实」），用户 t1062u 本次确认；取代 `reports/T-A142.md` 原「统一 500、不采用回填 2,000」（原件本次未取得，见本节依据）。两项默认 0 与 Q1「每日总量不封顶」不变。
- 删除：`DAILY_BARS_HTTP_UNLIMITED`、`DAILY_BARS_HTTP_LIMIT`、`daily_bars_http_budget`、`DailyBarsBudget` 的 unlimited 分支。不再有「不限」取值。
- 判定（纯函数 `daily_bars_batch_budget(value, *, batch_kind="daily") -> DailyBarsBudget`，只接受服务端派生的 daily 或 backfill，未知批型为 unset；两种结果）：
  - 正整数 n、不超过 `DAILY_BARS_BATCH_CEILING` 且符合所选批型边界（日常 ≤500、回填 ≤2,000）：**capped(n)**；
  - 其他一切（0、负数、布尔、None、字符串、浮点、超过硬上界或批型边界的整数）：**unset**，不建 outbox，transport 0 次，记 `daily_bars_http_budget_unset`，运行 skipped。超界不截断，而是拒绝。先选本批的上限常量再判定，回填常量非零不能使日常常量 0 的批次出网，反之亦然。
- 开放：单 D 以一次经评审的代码提交，按用户本人批准的范围把日常 `DAILY_BARS_BATCH_LIMIT` 从 0 改为 500、回填 `DAILY_BARS_BACKFILL_BATCH_LIMIT` 从 0 改为 2,000；未批准的仍为 0。首次实调按 [threat-model](../threat-model.md)「硬红线」两列表审批；本处是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准，提交说明引用本节与用户原话。其他任何途径都不能改变它们；C2 只实现默认 0 的结构与离线测试，不执行单 D。
- 「直到做完」：续接不设批数上限。停止条件只有：做完；STOP、HALT、103、429、503；下文的「无进展」保护（防空转，不是额度）；以及跨北京自然日（见下文「批次当日有效」）。（503 与跨日两条为 T-A150 已裁定 11-14 编排者。）
- 一批的执行：
  - 串行、单连接：日常批、补历史批、回填批共用同一把锁（`LOCKED_TASKS` 里的 daily_bars_fetch 锁），同一时刻只有一个批在出网；`ingest.yaml` 并发仍为 1。
  - 计数单位是 transport 调用次数，不是标的数。回填标的的计划次数为 ceil(W/k)（§8.3）；只有剩余额度不少于该标的的计划次数时才开始它，否则它和其后的标的都顺延，避免半个标的。
  - 结构上界保留：一批的调用次数不超过 min(计划次数, 上限)。
  - 遇 STOP、HALT、103、429、503：整批立即停，不重试，写 HALT，剩余标的记 `daily_bars_upstream_halted`；**不续接**，HALT 由运维人工清除后才恢复（§8.1 规则不变）。
    - 503 一并即停。这条对回填批和 live adapter 全部生效，依据是用户卡片 t1088s3682「遇 STOP/103/429/503 即停」（T-A150 已裁定 11-14 编排者）。
    - HALT 的人工恢复入口见 `C2-successors.md` (b)。
  - 批次当日有效（T-A150 已裁定 11-14 编排者）：
    - 一批及其续接，只在创建当日（北京时间）内有效。
    - 跨北京零点后，待续批记 `daily_bars_batch_expired` 并结束，不自动次日续跑。
    - 要补齐剩余标的，由运维在次日重新执行 `daily-bars-backfill --apply`，已就绪的标的自动跳过。
  - 命令行回填最晚启动守卫：
    - 北京时间 ≥ 守卫时刻（含等于，即 22:45:00 起；22:44:59 放行）时，`daily-bars-backfill --apply` 拒绝入队，退出码非 0；此后也不启动新的续接批，剩余标的按跨日规则处理。dry-run 和日常批不受此守卫约束。判定只按北京时间，与本机时区无关。实现见 T-B142（PR #138）。
    - 运维提示：守卫前最后一刻入队成功、但消费端在守卫后才取到首批时，该批按跨日规则记过期且不出网；命令行显示成功，但当晚无数据。
    - 守卫时刻为 22:45，**未验证**。推导：零点减去一整批的时长，即 2,000 次 × 每次 2 秒约 67 分钟，取整为 75 分钟。2 秒的依据是 t1080s3653 和 t1088s3682；单次耗时没有实测，待 T-B140g 回填测出单批实际耗时后复核。
    - 实现由后端另开单负责；本契约修订不改代码。
- 达到上限：剩余标的记 `daily_bars_quota_deferred`（沿用现有 issue），运行状态 partial。
- 断点续跑（幂等）：
  - 不存游标。每一批开始时按代码排序（`daily_universe` 的顺序，补2）重新算「未就绪」集合，只请求未就绪的：17:15 例行批的就绪是该代码当日已有完成版行；§9.2 新股补历史和 CLI 回填的就绪均为 `backfill_ready`（按历史窗口判断，不因新股使用日常预算而退化为只查当日；`tdx_local` 不计已就绪，见 `daily-bars-tdx.md` §2）。已就绪的不再请求；写入仍是 DO NOTHING 幂等。
  - 续接：一批以 `daily_bars_quota_deferred` 结束，且本批至少让一个标的变为就绪、没有 HALT 时，`worker_tick` 立即推下一批（同参数，另带 batch_seq 加 1）。本批没有任何进展时不续接，记一条 issue `daily_bars_resume_stalled`，防止空转。
  - 开市日 17:00–17:45 窗口内不跑回填批与补历史批：运行中到 17:00 时剩余标的顺延（issue 同上），续接批放进 `jobs:delayed`，17:45 放出。17:15 例行批不受此限；新股补历史即使使用日常预算也仍按 §9.2 延后。
  - 日常批续接到 17:30 之后取到的行，按 §9.1 当日不进日报，次日作为历史。
- fetched_at 口径（§8.4）、回执校验（§8.1 ②）、`DAILY_HTTP_LIMIT` 为 1 与 `live_budget_issue()`：都不变。

G/W/T（单 C2，后端）：
- `test_batch_limits_default_zero`（取代 `test_daily_http_limit_unchanged` 中关于 `DAILY_BARS_HTTP_LIMIT` 与哨兵的断言，其余断言不动）：Given 导入模块 / Then `DAILY_BARS_BATCH_LIMIT` 与 `DAILY_BARS_BACKFILL_BATCH_LIMIT` 均为整数 0，`DAILY_BARS_BATCH_CEILING` 为 2,000，模块里没有 `DAILY_BARS_HTTP_UNLIMITED`；`DAILY_HTTP_LIMIT` 为 1，`live_budget_issue()` 不变。单 D 按本人批准范围在同一提交更新对应期望为 500／2,000，未开放的一项仍为 0。
- `test_batch_budget_resolution_table`（取代 `test_http_budget_resolution_table`）：Given 0、1、500、501、2000、2001、-1、True、None、字符串 500、500.0 / Then 日常批仅 1、500 为 capped；回填批 1、500、501、2000 为 capped；其余均 unset，未知批型也 unset。
- `test_batch_kind_selects_own_limit`（新）：Given 日常 0／回填 2,000（另组日常 500／回填 0，仅测试 monkeypatch）/ Then 未开放批型 transport 0 次、不建 outbox；17:15 与新股补历史只取日常常量，CLI owned／market 回填只取回填常量；即使新股任务 window 非空也不能借回填额度。
- `test_batch_cap_defers_rest_and_continues`（取代 `test_budget_cap_reached_defers_rest`）：Given monkeypatch 日常上限为 3，5 个标的 / When 第一批 / Then transport 3 次，2 条 `daily_bars_quota_deferred`，队列有续接批；续接批 transport 2 次，前 3 个不再请求，合计写 5 行。
- `test_resume_skips_ready_codes_idempotent`（新）：Given 5 个标的里 3 个当日已有完成版行 / When 一批 / Then transport 恰 2 次。
- `test_resume_stalled_no_infinite_loop`（新）：Given 假 transport 始终返回空数据 / Then 不续接，记 `daily_bars_resume_stalled`。
- `test_batch_halts_on_stop_halt_103_429_no_continue`（取代 `test_unlimited_still_halts_on_stop_103_429` 与 T-T73 的三条 `test_unlimited_halts_on_*`）：Given 上限 monkeypatch 为 5，四组分别为运行前有 STOP、有 HALT、第 2 次 103、第 2 次 429 / Then STOP 与 HALT 组 0 次，103、429 组恰 2 次，剩余记 `daily_bars_upstream_halted`，不续接、不重试。
- `test_backfill_whole_code_or_defer`（新）：Given 上限 monkeypatch 为 3，每标的计划 2 次 / Then 第一批只做 1 个标的（2 次），第 2 个顺延。
- `test_backfill_batch_stops_at_1700_resumes_1745`（新）：Given 开市日 16:59:58 开始的回填批，假时钟每次调用推进 1 秒 / Then 到 17:00 停，剩余顺延，续接批在 `jobs:delayed`，放出时刻 17:45。
- `test_limit_not_widened_by_env_or_receipt`（改）：断言对象换成两个上限常量，其余不动。
- `test_calls_never_exceed_plan_or_cap`（取代 `test_unlimited_no_cap_calls_equal_planned`）：Given 上限 10、5 个标的单日 / Then transport 恰 5 次。

### 9.4 运维（单 D 之前可做的只读准备，及单 D 内容）

- 固定出口 IP：ingest 出网只走一个固定出口，避免 60 秒内超过 2 个 IP 触发 103；Windows 部署上同样只允许一个出网进程。
- 单连接：`ingest.yaml` 并发保持 1。
- 单 D 的批准内容须写明：要开放的批型及各自每批上限（日常 500／回填 2,000，未批准项仍为 0）、首次实调的次数与时段、`DAILY_BARS_SOURCE` 设为 mairui、回执安装。用户本人批准后才开单；本次文档修订与摘要确认均不代替该批准。

### 9.5 §8.6 的 U1–U3 结案

- U1：日报 17:30，见 §9.1。U2：自动补 3 年，见 §9.2。U3：每批上限加续接，见 §9.3。
- 全市场「只存不推」已结案，见 §9.6；不再等待卡片 t811s2739 的答复。仍未答：Q2 复权因子（保守不变）；5 次小实调与退市股（单 D 前置）。
- 通达信融合另见 `daily-bars-tdx.md`。

### 9.6 全市场数据只存不推（已结案，t863u 裁定／t1062u 再次确认）

- 含义：全市场（market 主数据里 stock 且 listed 的全部代码）的日 K 只进 `market.daily_bars`，只供策略复测等研究用途；**不进** Q4 的日报范围，不进 analyze、owned 快照、日报、today。
- 边界（不随数据量变化）：
  - 日报范围只由 `daily_universe`（持仓 ∪ 本人有效自选）决定，本节不改它；
  - `build_owned_snapshot` 与 `_load_bars` 只按 `daily_universe` 的代码读，库里多出的代码不进快照；
  - `reports/service.build` 与 `aggregates/service.today` 不新增任何按全库扫描 daily_bars 的读取；
  - 不新增读取全市场日 K 的 API；研究读取入口另开单定。
- 写入入口：`daily-bars-backfill` 新增参数 scope，取值 owned（默认）或 market。market 由模块常量 `RESEARCH_MARKET_SCOPE_ENABLED`（默认 False）把关，为 False 时 CLI 拒绝，退出码非 0，不入队。「只存不推」语义已由编排者依 t863u「你自己拿主意」裁定、并由 t1062u 本次确认（G-STAGE3-1113 参数表转引）；开关打开仍须一次经评审的代码提交，本次不改为 True。经麦蕊写入还须单 D，真实执行按 [threat-model](../threat-model.md)「硬红线」两列表审批；本处是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准；经通达信离线导入不需要单 D；通达信真实导入已获用户 t1110u 授权，不列为硬红线，仍须走 `upsert_daily_bars` 并过写库门闩；在用户电脑只读挂载通达信目录是否已被 t1110u 覆盖未验证，未证实前仍须用户本人同意，默认不挂载、不导入（`daily-bars-tdx.md` §3.1）。
- 规模示意（沿用 T-A136 的旧样本，非本次核实的当前全市场数量）：若 N=5,577、且一次 history 可覆盖全部 3 年窗口，则计划 5,577 次、按回填开放值 2,000 约 3 批。k 仍未验证；实际调用数按 §8.3 的 N×ceil(W/k)，批数还受整标的预算约束。默认 0 时不执行上述批次，不据旧样本宣称已完成容量实测。
- G/W/T（单 A2 / 测试）：
  - `test_market_rows_not_in_snapshot_report_today`（新，连库，测试隔离库）：Given 库里有不在本人范围内的代码 Z 的完成版行 / When analyze、REPORT、GET /today / Then 快照 instruments、日报 body、today 响应里都没有 Z。
  - `test_backfill_scope_market_refused_by_default`（新，不连库）：Given 常量为 False / When `daily-bars-backfill --scope market --apply` / Then 退出码非 0，队列为空。
  - `test_daily_universe_unchanged_by_market_rows`（新）：Given 同上 / Then `daily_universe` 的结果与没有 Z 时相同。

### 9.7 哪些现在就能做，哪些要等单 D

「现在」指离线、fake 源或打桩 transport 下可开发可测，默认部署 0 次出网；「单 D 后」指用户本人批准首次实调之后。

| 项 | 现在就能做 | 单 D 后才能做 |
| --- | --- | --- |
| §9.1 日报 17:30（N1） | 全部：`slot_jobs`、`beat_slots`、`worker_tick` 链式推送、today 常量 | — |
| §9.2 自动补 3 年（A2） | 触发、入队、`backfill_ready` 去重、17:00–17:45 延后、LIMIT=0 记待补 | 真实补齐（运维跑一次 `daily-bars-backfill --years 3 --apply`） |
| §9.3 每批上限与续接（C2） | 两项常量默认 0 与批型判定、续接与幂等、停止规则，全部用打桩 transport 测 | 本人批准后将对应日常／回填常量改为 500／2,000；固定出口 IP 的实网核验 |
| §9.6 全市场只存不推 | 已结案的边界与拒绝用例；开关默认 False，打开另经评审提交 | 经麦蕊写全市场仍须单 D 与真实执行批准；不再要求重答 §9.6 |
| 通达信（`daily-bars-tdx.md`） | 迁移、离线导入、核对 CLI（对 fake 行或已有行） | 与真实麦蕊行的交叉核对；「麦蕊回填被拒」兜底的实际触发 |

## 10. 北交所路由、代码后缀与回填窗口（T-A157 定稿；T-A172 补充 BJ 写库确认）

状态：定稿（编排者 11-15 裁定）。按 tasks/T-A157.md 编号：① 北交所走 `/bj/history`、② `mkt` 改用单一映射、④ 只用 920 新码（旧码不请求），依据 T-B146b V1/V1b/V1c 定稿；③ 回填默认不带 `--st` 的规则已定稿，沪深两只样本不设 st/et 已返回自上市日至 2026-11-13 的可见历史（T-B146c，见 §10.7），不推广为全体覆盖或单次容量结论。原路由与窗口调研基线为 `7285e88`，本次入口状态复核基线为本地 `origin/main` `08331bd`，不代表已实现或已修复用户数据。路由及窗口调整只适用于 T-B140 回填；BJ 写库准入规则适用于全部日线写入口与全部来源。不改 §9.2 产品自动补三年、§9.6 只存不推等既有边界。实测边界见 §10.7。

T-A172 补充：BJ 写库确认规则适用于所有日线写入口及所有来源（含 tdx_local），不局限于历史回填；写库准入以 §10.2、§10.10–§10.11 为准。依据 `/workspace/team/reports/T-A171.md` 第六节及编排者对共同单日、停牌排除、唯一写入口的裁定；入口状态以 §10.11 记录的当前本地 `origin/main` 复核结果为准。

### 10.1 出处与现状

- 公开文档：<https://www.mairuiapi.com/bjdata>「京市历史分时交易」、<https://www.mairuiapi.com/hsdata>「历史分时交易」。题定快照 `/workspace/team/reports/codex/T-R72/web/bjdata.html`、`hsdata.html` 在本工作环境缺失；本次只读同目录 `bjdata.txt`、`hsdata.txt` 的对应章节，以下简称「京文」「沪深文」。HTML 原件及文本与原件的一致性未验证，未联网补取。
- 调研出处：`/workspace/team/reports/T-R72.md` §1–§6、§「给后端/架构师的修改建议」（下称 R72）；`/workspace/team/reports/codex/T-R72/code.md` §1–§5（下称代码核查）。报告基线较早，现状以本次源码核对为准。
- `src/backend/probes/tb140_history_backfill.py` 的 `history_path`、`history_path_log` 都固定使用沪深历史路由；`load_codes`、`qualified_code` 复用 `tb140_history_load.market_of`，920/43/83/87 已判 BJ。`Backfill.call_history` 用 `history_path` 请求，`tb140_history_supervisor.run_supervised` 复用 `run_batch`，没有另一套映射。
- `src/backend/probes/tb140_daily_bars.py` 的 `mkt` 先匹配 6/9，导致 920 命中 SH，后面的 92→BJ 不可达；未知前缀还会回落 SZ。`main` 的 history 分支固定走沪深路由，`latest20` 也调用 `mkt`（代码核查 §1–§2）。
- `src/backend/probes/tb140_history_load.py` 的 `market_of` 是六位裸码白名单判定；`qualified_code` 负责加后缀。`src/backend/app/api/v1/trades.py` 的 `normalize_code` 则先接受显式市场，裸码查主数据后才调用 `app/importing/preview.py` 的 `infer_market`；后者把 920 及 4/8 开头判 BJ，但支持范围更宽，也接受非 A 股类别。本回填链采用无数据库依赖的 `market_of`，不把 `normalize_code` 当等价校验器。
- backfill/supervisor 的 `build_parser`、`main`（调用 `parse_args`）、`run_batch`/`run_supervised` 默认窗口来自 load 模块的 `HIST_ST/HIST_ET`；旧 daily 模块另有同名常量，均固定为 2023-11-13 至 2026-11-13。
- `validate_bar` 当前拒绝窗口外行；`normalize_history` 继承固定窗口；`run_batch` 虽把 CLI 日期传给请求，却未传给 `normalize_history`；`write_normalized` 写死窗口元数据，`load_normalized` 再校验也用固定默认值。因此仅删 URL 的 st 不足以接收早年行。

### 10.2 北交所端点与代码后缀规则

| 市场 | 历史请求路径模板 | 出处与边界 |
| --- | --- | --- |
| BJ | `/bj/history/{code}.BJ/{级别}/{除权}/<LICENCE>`，可带 `?st={开始}&et={结束}` | 已实测可用（T-B146b V1、V1b，样本 2 只、lt=5 小窗口）；全体 BJ 覆盖仍未验证；920682 不设 st 的深度见 §10.7 第 5 项（小样本）；本回填用 d/n，即日线、不复权 |
| SH/SZ | `/hsstock/history/{code}.{市场}/{级别}/{除权}/<LICENCE>`，查询参数同上 | 沪深文、`history_path`；保持 d/n 及原路由 |

- 主机沿用 `https://api.mairuiapi.com`（京文、沪深文、backfill 的 `HOST`）；日期省略规则见 §10.4，不发送空的 st/et。`lt` 表示最新条数（两文说明），全历史回填不默认添加 lt；V1 的 lt 只用于小样本验证。
- 六位裸码通过 `market_of` 后再加一次后缀：920、43xxxx、83xxxx、87xxxx → BJ；沪仅 600/601/603/605/688/689 → SH，深仅 000/001/002/003/300/301/302 → SZ。不是所有 6xx 都准入，也不把所有 9xx 当 SH；未知前缀拒绝，不请求（出处：load 的 `_SH/_SZ/_BJ`、`market_of`；`multi-source-ingest.md` §2.1）。
- 834682.BJ 在 BJ 路由返回 HTTP 503（T-B146b V1c，`redis history unavailable (cold fallback disabled): redis history miss`），按规则整单停。回填只用 920 新码请求；43/83/87 旧码由 `market_of` 仍判 BJ 用于识别，但回填前跳过并记「旧码不请求」。920682 新码挂接改码前历史已验证（T-B146c，小样本 n=1），不推广全体。
- 保持 `multi-source-ingest.md` §2.1：旧码不推算成 920、不直接拼接新旧历史、不改写旧码库存。R72 的旧码先转新码建议尚未采纳；须有可追溯官方对照及新码历史归属证据另行裁定，不能只替换前三位。
- 两文的历史响应均列 `t,o,h,l,c,v,a,pc,sf`：交易时间、开高低收、成交量、成交额、前收、停牌标志（1 停牌、0 正常）；文档字段同构，但 BJ 实际返回尚未逐字段对照公开源，字段同构仍未完全验证；除成交量外的字段语义不得称已完全验证。解析 `sf` 时先排除 `type(sf) is bool`（布尔值一律视为未知），仅将整数 `0`/`1`、字符串 `"0"`/`"1"`、有限且恰好等于 `0` 或 `1` 的 `Decimal`/`float`（含生产使用 `parse_float=Decimal` 解析 JSON `0.0`/`1.0` 得到的值）归一为对应的整数（精确比较，不取整、不使用容差），缺键、`None`、`""`、`"x"`、`"true"`、`"0.0"`、`"1.0"`、`2`、`0.5`、其他非 `0`/`1` 数值、非有限值及 `True`/`False` 等未知值均记 `daily_bars_sf_unknown`，跳过该行写入且不触发整批 `HALT`，归一为 `0` 的行走正常行四价校验，归一为 `1` 的行走现有停牌处理，REST 不升版本，上游 JSON `1.0` 是否出现【未验证】、按此口径认定后本窗 6 行能否通过四价与量校验【未验证】、可写行数【未验证】。日期格式沿用 `multi-source-ingest.md` §2.2、§5 C9，包括零时分秒格式。
- BJ 日线原始 v 按手转换，目标 volume 单位为股；小样本依据仍限 T-B146c 的 1 只 920682.BJ、1 个交易日 2026-11-13（§10.7 第 4 项）。`validate_bar`、`normalize_history` 的规范化通过不等于写库确认通过，价额仍按元原值。
- BJ 放行须有**同一共同交易日、≥20 只不同合法 `.BJ`** 的真实对照。共同单日指麦蕊与 tdx_local 两个来源在同一交易日都有该码的非停牌行；不得跨日拼接、借用相邻日或用同码重复计数。
- 任一来源停牌或成交量为零（包括原始 v 为 0）的该码该日对照均排除，不计入 20 只；缺行不能推断为停牌，也不能补零凑数。排除后仍须达到 ≥20 只。
- 每一对必须同码同日，满足**原始麦蕊 v（手）×100 精确等于 tdx_local.volume（股）**。使用 `Decimal` 按可追溯原始精度精确比较，无容差；不得浮点近似、四舍五入对齐或采用 ±50 股。
- 非有限、负量、非法代码、错后缀、错码错日及换算后非整数股均拒绝；不能仅因字符串带 `.BJ` 就承认身份合法。合法性沿用 `market_of`、`qualified_code` 的白名单，不改变旧码不请求的规则。
- 原始响应、接口族、代码、交易日、原始字段精度、转换链及 tdx_local 离线来源必须可追溯。库存 volume/100、伪造来源标签、人工拼造原始 v 或摘要结论均不能替代真实原始响应。
- 公开页面及成交额／均价自洽诊断不得作为放行依据；均价自洽仅作单位诊断，不产生确认状态。一个等式数值成立不能弥补来源不可信。
- 原始手量只转换一次；已是股的规范化行、文件重读行及 tdx_local 行不得再 ×100。转换链须能区分原始手量与股量，不能依据数值大小猜测单位。
- 未确认时 BJ 默认跳过／拒绝，沪深原有行为不受影响；tdx_local 写 BJ 同样必须经过门闩。确认生命周期、取证顺序见 §10.10，逐入口约束与验收见 §10.11。

### 10.3 mkt() 修正规则与影响

- 保留 `mkt` 为 `market_of` 的薄调用以兼容旧调用方，移除其独立前缀分支和默认 SZ；也可停用旧入口，但必须清除其使用路径。请求路由、日志路径、入库后缀均复用这一来源，不能各自再写一份判断。
- 旧入口读取裸码时统一 strip 并校验；已带后缀的输入按现有 `load_codes` 契约拒绝，避免双后缀。修 `mkt` 同时影响 `latest20` 的市场判定，但本节不授权扩展 BJ latest 接口；历史路由修复必须覆盖旧 `main` 的 history 分支。
- 已入库 `920xxx.SH` 的数量、来源及日期范围未验证。下列仅为未来只读统计 SQL 思路，本任务不执行；由只读连接运行 SELECT，代码匹配限定六位 920 段：

```sql
SELECT code, source, adj_type, count(*) AS row_count,
       min(trade_date) AS first_date, max(trade_date) AS last_date
FROM market.daily_bars
WHERE code ~ '^920[0-9]{3}[.]SH$'
GROUP BY code, source, adj_type
ORDER BY code, source, adj_type;
```

- 再以同六位裸码的 `.BJ` 行按 trade_date、adj_type 左连接，只读汇总「目标不存在／同键同值／同键异值」及来源；字段比较采用空值安全比较，覆盖 OHLC、pre_close、volume、amount、is_suspended。另核对证券主数据身份，统计不证明原请求或单位正确（代码核查 §5）。
- 修正方案：先冻结受影响行清单及回滚副本，逐类形成改前/改后差异；无目标时仅在身份、内容确认后拟改后缀；已有目标时先对账，异值不得覆盖，同值去重也须列明将移除的行。保留来源、抓取时间和审计依据，不把错后缀修正当新抓取。
- **任何 DELETE/UPDATE 改写用户数据均须用户本人批准**：先提交具体行范围、冲突处理、事务及回滚方案，批准后才另单执行；包括改后缀、去重和冲突替换。本节不附可执行修库 DML，不允许启动脚本自动清理。§10.4 的源优先级不构成清理错后缀库存的授权。

### 10.4 回填 --st 默认不带的规则

- 两文说明及 R72 §5：不设置开始与结束时间即请求全部历史。本批沪深两只样本的可见历史起点、行数及未见截断结论已按 T-B146c 更新，见 §10.7；全体覆盖、单次上限与分页仍未验证。仅取消 st 而保留旧 et，仍不能称无界全历史。
- st、et 均默认缺省（内部 `None`）；移除上述入口与 load 模块的固定历史日期默认值。未传 `--st` 时 URL 完全没有 `st=`；未传 `--et` 时没有 `et=`；两者都缺省时不留下空查询串，不用空字符串、零日期或伪造极早日期替代。
- `--st`、`--et` 仍可显式传 YYYYMMDD（日线 CLI 约定；两文亦支持带时分秒，本单不扩展 CLI 格式）。显式值必须为合法日期；两者同时存在时开始不得晚于结束，失败在请求前报错。仅给一端时只发送该端，另端不补旧默认值；上游单端行为待实测。
- `validate_bar`、`normalize_history` 接受可空日期边界：有 st 才检查下限，有 et 才检查上限，边界日包含在内；无 st 时合法早年行可接纳，不能再按 2023-11-13 拒绝。其余身份、日期格式、有限数、OHLC、量额及重复主键校验不放宽。
- `run_batch` 必须把同一组解析后的日期传给请求、`normalize_history`、`write_normalized`；后者如实记录缺省边界，`load_normalized` 重读时沿用记录的窗口，不偷偷恢复 HIST_ST/HIST_ET；旧文件已有显式窗口则保留其含义。
- 2023-11-13 前与 tdx_local 重叠时，按 `multi-source-ingest.md` §4（T-A153）执行：mairui 优先，替换前对账落盘，条件更新仅命中仍为 tdx_local 的行，事务后记结果及 replaced 计数；既有 mairui/fake/其他来源仍 DO NOTHING，不按日期豁免。任何真实 UPDATE 仍须用户本人批准，本节不是执行批准。
- 当前 `render_insert_sql`、`apply_daily_bars` 及 `INSERT_DAILY_BARS_SQL` 仍为 DO NOTHING，不能宣称已落实跨源替换；后端须先按 §10.10 收口到 `upsert_daily_bars`，并落实 `multi-source-ingest.md` §4（T-A153）的受控写入逻辑后才能将重叠区标为处理完成，不能换成无条件 upsert。

### 10.5 后端可实施规则

| 文件／函数 | 改动内容 |
| --- | --- |
| `tb140_history_load.market_of`、`qualified_code` | 作为唯一映射来源，保持白名单与未知前缀拒绝；回填入口跳过 43/83/87 并记「旧码不请求」 |
| `tb140_history_backfill.history_path`、`history_path_log` | BJ 分流京市路径；共用市场和查询串构造；真实路径编码占位证书，日志始终替换为 `***`，异常及摘要同样打码 |
| backfill/supervisor 的 `build_parser`、`main`、`run_batch`、`run_supervised`、`Backfill.call_history` | 可空 st/et 贯通；CLI 显式日期在取证书及请求前验证；不再调用缺省日期的 `strftime` |
| `tb140_history_load` 的 `HIST_ST/HIST_ET`、`validate_bar`、`normalize_history`、`write_normalized`、`load_normalized` | 移除硬编码窗口默认，校验与落盘按 §10.4；保持旧文件显式窗口可读 |
| `tb140_daily_bars.mkt`、`main`、`HIST_ST/HIST_ET` | `mkt` 调用单一来源；history 复用路由构造，默认无日期并支持显式日期；不得再保留独立沪深模板 |
| `render_insert_sql`、`apply_daily_bars` 及 supervisor 写入调用 | 现有直接写表链列为待迁移，须按 §10.10 收口到 `upsert_daily_bars`，落实 `multi-source-ingest.md` §4（T-A153）的对账和条件替换；SQL 产物仅可写临时表，真实执行受批准关口约束 |

- 断点目前仅按代码记 `done_history`（backfill 的 `run_batch`、旧入口 `main`）。换路由或扩窗口后，旧完成状态不能证明全历史完成；推荐另列扩窗待补清单并关联原账本，不清空调用计数、不解除 HALT、不自动重拉已完成标的（已裁定见 §10.9）。
- 限速与停止规则只引用 `/workspace/team/rules/TEAM-RULES.md` 对应任务的已批准口径：T-B146b 按 §「11-15 11:53 北京」；续跑按其自身适用授权，不套用其他任务提速值。遇 STOP/101/103/429/503 停止；不以本节增加请求额度、重试、并发或自动恢复。
- 本单只改契约；后端可先用虚构数据完成代码与测试。不得借此读密钥、联网、写运行时库、执行修库 DML、清除证书状态或 HALT；真实调用和入库仍受已有任务授权范围限制。

### 10.6 测试用例清单（G/W/T）

全部为建议测试名，尚未实施。以下代码、日期、价格、量额均为人工合成夹具，不对应真实证券样本；只用假 transport、内存行和假连接，真调次数为零。手换股用例只证明规范化，不代替 ≥20 只真实原始对照或任何写入口验收。

| 用例 | G（给定） | W（动作） | T（预期） |
| --- | --- | --- | --- |
| `test_ta157_market_single_source` | 虚构裸码 920997、439997、839997、879997 | 分别调用 `mkt`、`market_of`、`qualified_code` | 全部 BJ；标准码仅一个 `.BJ`，旧码不变成 920 |
| `test_ta157_sh_sz_and_reject` | 虚构 600997、688997、000997、300997；999997、123997、920997.BJ | 判市场及输入校验 | 前四个为 SH/SH/SZ/SZ；其余拒绝，零请求；不泛化为所有 6xx/9xx |
| `test_ta157_history_routes` | 虚构 920997、439997、839997、879997、600997、000997 | 新旧回填入口筛选后构造路径，用假 transport 执行 | 920 走 `/bj/history/{code}.BJ/d/n/<LICENCE>`，SH/SZ 路由不变；43/83/87 仍识别为 BJ，但跳过、记「旧码不请求」且零请求 |
| `test_ta157_log_redaction` | 虚构证书占位及 BJ、SH 两种路径 | 调 `history_path_log`，模拟异常、摘要 | 路由和查询参数一致，日志只含 `***`，不含原占位或编码后值 |
| `test_ta157_optional_window_url` | 三个入口均未给 st/et；另组只给 et 为 20201231 | 解析参数、构造请求 | 首组无 st/et/lt 和空查询串；另组只带 et，不出现 `st=` |
| `test_ta157_explicit_window` | st 为 20100104、et 为 20201231；另组只给 st；非法日与逆序组 | CLI → 请求 → 规范化 → 文件重读 | 显式边界贯通，单端不补默认值；非法与逆序组零请求 |
| `test_ta157_validate_early_bar` | 虚构 600997.SH、日期 2001-01-04、OHLC 均 10、v 为 2、a 为 2000 | `validate_bar` 无边界；另组有 st 为 20100104 | 首组接受并按既有沪深规则得 200 股，另组拒绝为窗口外；非法字段仍拒绝 |
| `test_ta157_tdx_priority` | 虚构同键 tdx_local 行与有效 mairui 行 | 假连接经公共入口执行 `multi-source-ingest.md` §4（T-A153）替换；模拟对账失败或来源并发变化 | 对账成功且来源仍匹配才替换并记结果；否则不替换；既有 mairui 不覆盖 |
| `test_ta157_wrong_suffix_read_only` | 虚构 920997.SH 及同日 BJ 的缺失、同值、异值三组 | 假连接运行统计方案 | 分组计数与范围正确，仅 SELECT，无 DML/DDL、无状态改写 |
| `test_ta157_bj_volume_lots_to_shares` | 虚构 BJ 响应字段齐全，v 为 2 手、价格 10 元、额 2000 元（均为合成夹具） | 调用 `validate_bar`、`normalize_history`；未确认时另试假连接写入 | 规范化为 200 股；不得仅凭该结果写 BJ，假连接 BJ 写入数为 0；非法字段仍拒绝 |
| `test_ta157_old_window_not_complete` | 虚构旧三年窗口的完成记录 | 规划无边界回填 | 显示待补，不冒充全历史完成，不重置账本或自动请求 |

**T-A172 契约级给定／当／则**（改写自 T-A171 EX04、EX11、EX12、EX13、EX14、EX10 等）：

统一使用 `T-A171-synthetic-v1` 语义及 `source=fake` 的隔离夹具；扩展夹具只增加入口格式适配，不改数值与预期。
基准组为同一交易日的 20 只不同、符合白名单的虚构 `.BJ`；每只原始 v 为 100 手，tdx_local 量为 10000 股，两源均非停牌。
夹具中的原始响应与 tdx_local 证据只由测试装配，不可作为实际行情确认凭证。
下表的「确认」指拟新增的确认入口 `confirm_bj_offline_volume_units`；该函数在当前 `origin/main` 尚不存在。SQL 会话判定仅供隔离测试或临时表 staging 验证，不能替代 `upsert_daily_bars` 入口收口，也不能授权 SQL 直接写目标行情表。

| 建议测试名／依据 | G（给定） | W（动作） | T（预期） |
| --- | --- | --- | --- |
| `test_ta172_confirm_twenty_distinct_same_day`／EX11 | 基准 20 只完整可追溯合成对照 | 在隔离进程确认后调用假写入口 | 测试环境确认通过；写入股量不再乘 100；不据此宣称真实确认完成 |
| `test_ta172_confirm_nineteen_or_duplicates_rejected`／EX11 | 仅 19 只；另组同码重复 20 次 | 分组提交确认 | 均不放行，BJ 零写入 |
| `test_ta172_confirm_empty_or_missing_evidence_rejected` | 空集合、缺原始 v、缺 tdx_local 行三组 | 分组提交确认 | 不补字段、不补零，均不放行 |
| `test_ta172_confirm_suspended_or_zero_excluded`／EX04 | 基准组中 1 只任一源停牌；另组原始 v 或 tdx 量为 0 | 排除无效对照后确认 | 仅余 19 只，不放行；不除零、不把零量视为精确证据 |
| `test_ta172_confirm_twenty_after_suspension_exclusion`／EX04、EX11 | 同日 21 只不同合法码，其中 1 只任一源停牌，其余 20 只满足基准等式 | 排除停牌对照后确认 | 有效数为 20，测试环境可通过；不把停牌行计入匹配数 |
| `test_ta172_confirm_wrong_code_or_date_rejected`／EX12 | 其中一对错码或错日；另组 20 对分散在不同日期 | 分组确认 | 拒绝，不拼成共同单日 |
| `test_ta172_confirm_exact_decimal_no_tolerance`／EX13 | 一对原始 v 为 1 手、tdx 量为 98 股，其余合格 | 用 Decimal 精确确认 | 100 与 98 不等，拒绝；不得舍入或套用容差 |
| `test_ta172_confirm_decimal_fraction_exact_shares`／EX13 | 基准组一对改为原始 v 为 1.23 手、tdx 量为 123 股，精度可追溯 | 用 Decimal 确认 | 精确相等，不因原始手量含小数拒绝，也不先取整为 1 手 |
| `test_ta172_confirm_invalid_values_rejected`／EX09 | 负量、NaN、无穷、非整数股乘积或非法代码 | 分组确认 | 拒绝且清除旧放行，BJ 零写入 |
| `test_ta172_confirm_stock_divided_volume_rejected`／EX10 | 仅有库存 Q 为 10000 股，构造原始 v 为 Q/100 | 以派生值或改标签提交证据 | 来源审核拒绝；算术恒等不证明原始性 |
| `test_ta172_confirm_diagnostics_or_public_source_rejected`／EX16 | 仅公开页面，或额为 100000 元、量为 100 手且价在 9–11 元的自洽单例 | 尝试替代原始对照确认 | 只能诊断单位，不放行；来源可信链不能只校验标签 |
| `test_ta172_confirmation_not_inherited_by_process`／EX14 | 进程 A 已确认、进程 B 尚未确认 | B 调用各 Python 写入口 | 不继承 A 状态，B 的 BJ 零写入 |
| `test_ta172_confirmation_not_inherited_by_sql_session`／EX14 | 会话 A 已确认、会话 B 新建 | B 执行 SQL 或 runner | 不继承 A 状态，默认跳过 BJ |
| `test_ta172_failed_confirmation_revokes_python_and_sql`／EX14 | 当前进程／会话先成功，后提交不足或不一致对照 | 再次确认后尝试写入 | 失败清除旧放行；不能保留上一次成功状态 |
| `test_ta172_shares_never_multiplied_twice`／EX02 | 原始 100 手已规范化为 10000 股；另组 tdx_local 原本为 10000 股 | 文件往返、确认后分别写入假连接 | 两组仍为 10000 股；不再 ×100 |
| `test_ta172_unconfirmed_tdx_bj_and_sh_sz_mixed` | 未确认、同批含 BJ 与沪深的 tdx_local 股量行 | 调用公共写入口及 CLI | BJ 跳过／拒绝，沪深按原规则处理，股量保持原值 |
| `test_ta172_confirmation_never_triggers_live_fetch` | 现有可信原始响应不足 20 只，未获用户本人真调批准 | 尝试形成确认材料或调用确认入口 | 保持未确认，transport 为 0；不能自动补调取证 |

逐入口执行时，每组均断言 BJ 写入、更新／替换及 SQL 产物中的 BJ 写语句数量；未放行必须为 0。
失败、缺来源、停牌排除和数量边界必须经过实际入口，不能只测试独立算术帮助函数。
进程用例须创建独立解释器，会话用例须建立独立 SQL 会话；同进程重置变量不能冒充隔离验收。
同一进程／会话先成功后失败的用例须同时覆盖数量不足、数值不一致及来源不合格三类失败。
可信输入链须验证原始响应与离线副本的关联，不能让任意数值加一个可伪造来源字符串获得确认。
以上是实现验收要求；本次仅修改契约，未运行生产门闩、SQL 会话或 Windows 入口验收。

### 10.7 实测结果与验证边界
**已实测（T-B146b）**：证据限报告「调用结果」「三条结论」；共调用 3 次，未写库。

| 项 | 结果 | 据此定下的规则 |
| --- | --- | --- |
| V1 | `/bj/history/920682.BJ/d/n/<LICENCE>?lt=5`：HTTP 200，5 行，2026-11-09～2026-11-13 | 920 样本的 BJ 路由可用，不证明全历史深度 |
| V1b | `/bj/history/920000.BJ/d/n/<LICENCE>?lt=5`：HTTP 200，5 行，2026-11-09～2026-11-13 | 两只样本支持路径可用，不推广为全体 BJ 覆盖 |
| V1c | `/bj/history/834682.BJ/d/n/<LICENCE>?lt=5`：HTTP 503，0 行，正文见 §10.2 | 整单停止；回填跳过 43/83/87 旧码，不请求、不自动转码；失败不证明历史不存在 |

**已实测（T-B146c）**：原待实测第 1–5 项已据 `reports/T-B146c.md`「调用结果」「公开出处与对照」「T-A157 §10.7 第 1–5 项」按以下限定结案。报告对应 C1/C2/C3 共 3 次调用、未写库；本次仅更新契约，不追加调用。

| 项 | 最终状态 | 样本、判据与证据边界 | 出处 |
| --- | --- | --- | --- |
| 1. 300502.SZ 不设 st/et（V2） | 已验证 | C1 HTTP 200，2600 行，2016-03-03～2026-11-13；最早日早于旧窗口 2023-11-13，且等于上市日（报告引公司投资者关系页／巨潮），满足突破旧窗口判据 | `reports/T-B146c.md` |
| 2. 600519.SH 不设 st/et（V2b） | 已验证 | C2 HTTP 200，6116 行，2001-08-27～2026-11-13；起点与官网上市首日一致。行数贴近估计点 6118，落在区间 6071–6580，未见明显缺口；缺口核对用工作日估计，并非官方交易日历逐日对账 | `reports/T-B146c.md` |
| 3. 分页／单次行数上限 | 已验证（本批未见截断，至少到 6116 行）；单次上限与分页机制仍未验证 | C1 2600 行、C2 6116 行均一次返回上市日至 2026-11-13；6116 高于常见 5000 档且非整齐上限取值。本批未碰到上限，无上游说明、无分页参数；原判据要求可重复边界或明确说明才支持上限结论，无分页证据不等于无分页 | `reports/T-B146c.md` |
| 4. BJ 字段与成交量单位 | 成交量单位已验证（小样本：1 只 920682.BJ、1 个交易日 2026-11-13），单位为手；字段同构仍未完全验证 | C3 HTTP 200，1212 行，2021-11-15～2026-11-13，单位核对只取最末日：额÷量÷收盘接近 100、与中财网同日「手」及大盘宝「万股」按×100 吻合；对应 1 手=100 股，略偏可用均价≠收盘解释。原始 v 按 ×100 规范化为股，价额按元原值；写库另须 §10.2 的批次精确确认，公开页与均价自洽不放行。t/o/h/l/c/v/a/pc/sf 未逐字段对照公开源，除成交量外的字段语义不得称已完全验证 | `reports/T-B146c.md` |
| 5. 920 新码含改码前历史 | 已验证（小样本 n=1，920682.BJ） | C3 不设 st，HTTP 200，1212 行，2021-11-15～2026-11-13；最早日早于 2025-05-06 改码日（报告引兴业证券，834682→920682），满足挂接判据。第三方页另写上市日期 2020-07-27（更像新三板挂牌日），本批未再调核对，完整上市以来区间仍未验证；不推广全体 920 | `reports/T-B146c.md` |

C1/C2 行数与应有交易日估计的比值分别为 1.0015、0.9997，支持「不设 st 返回全部可见历史」，仅限本批两只沪深样本。第 3 项与编排者要求第 1–5 项均改为无限定「已验证」存在边界差异：按原判据与本批证据，仅能验证本批未见截断，单次上限与分页机制仍未验证，必须保留限定。

仍未验证的边界：单次上限与分页仍未验证；全体覆盖、920 完整上市史、字段同构、正式交易日历逐日对账、单端日期行为仍未验证，详见 §10.8。本节不授权真实全历史回填或写库存，任何 DELETE/UPDATE 修库仍须用户本人批准。

### 10.8 未验证清单

- 题定 HTML 快照缺失及同目录文本的原件一致性；本次可核对的是文本、调研报告与源码。
- 全体 BJ 及沪深标的覆盖仍未验证；920682 挂接改码前历史仅为 n=1，其他 920 不作推广，920 完整上市以来区间仍未验证。834682 之外旧码的受理情况未验证，统一跳过是依据 V1c 的回填规则；503 的真实根因不能由路径缺陷单独证明。
- 单次上限与分页仍未验证；本批至少到 6116 行未见截断，不证明无上限。单端日期行为、官方交易日历逐日对账仍未验证，不预设参数阈值。
- BJ 实际字段与沪深是否同构仍未完全验证，除成交量外未逐字段对照公开源；成交量为手的小样本结论及价额按元原值规则见 §10.7 第 4 项。正式回填日历对早年行的覆盖亦未验证，不能把日历缺口伪装为数据不存在。
- 当前库存错后缀数量、历史修正结果、运行中的部署版本、跨源替换实现及实际重叠量均未验证；没有执行任何统计 SQL 或修库动作。

### 10.9 已裁定结论与结案状态

| 项 | 已裁定结论 |
| --- | --- |
| st 缺省后的 et 策略 | 同时默认不发 et，显式 et 继续有效；与官方「两端均不设」一致。按 §10.4 实施；本批可见历史深度见 §10.7，不影响产品自动三年窗口 |
| 旧入口保留还是停用 | 先让 `mkt` 薄调用 `market_of`，history 复用同一路由与窗口，兼容现有入口；不保留两份判断 |
| 旧码 43/83/87 是否从回填名单剔除 | 剔除不请求并记「旧码不请求」（依据 T-B146b V1c）；`market_of` 仍判 BJ 用于识别，不改写旧码库存 |
| 旧码是否自动映射新码 | 暂不映射；官方对照及新码历史归属证据齐备后另裁定，维持 T-A153 不改写旧码规则 |
| `--st` 默认不带的实施时点 | 已结案：T-B146c 已完成 V2/V2b，代码按 §10.4 实现；真跑全历史回填仍须单独授权，且须知单次上限与分页仍未验证 |
| 旧账本的扩窗续跑 | 单列待补范围并关联原账本、保留累计计数与 HALT；评审完成状态如何区分路由和窗口后，才按授权执行，不能简单清空 done_history |
| 错后缀库存修复 | 先只读盘点和逐行方案；任何 DELETE/UPDATE 均须用户本人批准，不随代码部署自动修库 |
| BJ 单位与历史完整性边界 | 一只一日手单位证据已具备；≥20 只共同单日的批次精确确认未完成，支持入口验收未闭环，不能据小样本放行；全体历史完整性仍见 §10.8 |
| 共同单日与停牌样本 | 两源同日都有该码的非停牌行；任一来源停牌或零量均不计入 20 只，不降低数量或精度条件 |
| BJ 来源与唯一写入口 | 所有来源含 tdx_local 均受门闩约束；唯一公共行情写入口为 `upsert_daily_bars`。现有直接写表旁路与独立 UPDATE 均待迁移，完成收口与验收前不提供 BJ 写入支持并阻断对应承诺；共享判定不能替代入口收口（§10.10） |
| 真实确认顺序与批准 | 先查既有可信原始响应，再等后续通达信导出；仍不足由编排者申请 ≤20 次真调，按 [threat-model](../threat-model.md)「硬红线」两列表审批；该专项是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准，本契约不预先授权 |

### 10.10 确认证据、生命周期与写入约束（T-A172）

**取证顺序**（不放宽 §10.2）：

1. 先核查既有可信原始响应及其转换链，与已提供的 tdx_local 离线副本寻找共同单日；不能由库存反推原始 v。
2. 数量、日期或原始性不足时，等待用户后续通达信导出形成共同单日；不得自动补请求，也不操作用户电脑导出。
3. 仍不够时，由编排者向用户申请 ≤20 次真实麦蕊调用，列出具体代码、共同日期、请求预算和停止条件；按 [threat-model](../threat-model.md)「硬红线」两列表审批；该专项是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人明确批准后另单执行。本契约不预先授权。

旧的少量实调许可、任务派单或合成测试通过均不能代替此次批准。
获批方案遇 STOP、103、429 等既有停止条件立即停、不重试；不得为了凑够 20 只追加请求或放宽精度。
不足 20 只合格精确对照则继续阻断，不能把「最多 20 次请求」解释为「允许少于 20 只样本」。
应记录候选数、排除原因、有效不同代码数、共同日期、精确匹配数、差异数及原始证据关联。

| 证据项 | 必须保留的关联 |
| --- | --- |
| 麦蕊原始输入 | 可信原始响应、接口族、代码、交易日、未转换 v 及其精度；不能只有规范化后的 volume |
| tdx_local 输入 | 用户提供的离线副本及对应记录、代码、交易日、股量与非停牌条件；不能仅改 source 标签 |
| 转换与计数 | 原始手量到股量的一次转换链、去重规则、停牌／零量排除数及每对精确比较结果 |
| 执行上下文 | 确认与写入所属进程／会话、成功或失败结果；审计记录本身不作为下一上下文的放行凭证 |

一只一日的单位证据、355 只当日库存或 20 只合成数据均不证明真实批次已确认。
即使严格确认通过，也不证明全体历史完整、字段同构或每条库存正确。

**确认作用域**：

- Python 确认仅限当前进程。实际写入进程须调用 `confirm_bj_offline_volume_units` 或同一判定重新确认；新进程默认未确认。
- SQL 确认仅限当前会话；若保留临时表 staging 或隔离测试判定，须在该会话重建原始对照并完成同一精确判定，新会话默认未确认。确认成功也不得由 SQL 独立写目标行情表；最终目标表写入仍须收口到公共入口并在实际 Python 进程确认。
- 不得从父进程、另一解释器、持久文件、环境标志或另一 SQL 会话继承放行；普通布尔开关不是凭证。
- 每次失败确认都必须清除当前进程／会话的旧放行，包括来源不合格、样本不足、错码错日和数值不一致。
- SQL 失败不能因回滚恢复旧放行；会话内再次写入前必须重新获得有效确认，不得捕获错误后沿用成功状态。
- 只规范化、读取或 dry-run 不产生确认；带 BJ INSERT 的可执行 SQL 产物不能因在另一进程生成过就获得执行放行。
- 失败原因及跳过／拒绝数量须可核查，不能把 BJ 未写入标为全量完成；沪深仍按原有规则处理。

**唯一写入路径与旁路**：

- 唯一公共行情写入口为 `src/backend/app/marketdata/daily_bars.py` 的 `upsert_daily_bars`，延续 §1、§5A；这是收口要求，不是当前仓库已无旁路的声明。所有来源的 BJ INSERT、UPDATE、跨源替换发生前均须判定准入。
- ingest、CLI、reconcile、probe 及间接业务调用均须经该入口；共享判定不能替代入口收口。现有直接写 `market.daily_bars` 的旁路和独立 UPDATE 一律列为「待迁移」，完成收口与逐入口验收前不提供 BJ 写入支持，并阻断对应承诺，不能仅标未验证后继续宣称支持。
- `tb140_history_load.render_insert_sql` 生成的直接 INSERT 产物、`apply_daily_bars` 的参数化 INSERT、`tb140_history_backfill.run_batch` 的 SQL 产物／持久化回调、`tb140_history_supervisor` 的持久化链均待迁移；须停用 BJ 直接写表产物与执行能力，改经公共入口。不能只给各旁路补局部门闩就保留独立写实现。
- `src/backend/probes/tb143_load_day.sql` 及 `tb143_day_load_runner.ps1` 的执行链待迁移；若保留 staging SQL，只能写临时表，不得直接写目标行情表。runner 每个新会话默认未确认，不得传递上一次子进程的放行开关；会话确认不能授权其执行独立目标表 INSERT。
- `mairui-licence-bind` CLI（`src/backend/app/cli/mairui_licence_bind.py` 的 `bind`、`rollback`）→ `update_mairui_source_licence_id` 是已存在的独立 UPDATE 函数，绑定、改绑和回滚均待迁移。即使仅改 `source_licence_id`、即使与 upsert 位于同一文件，也不满足唯一入口；须将写操作收口到 `upsert_daily_bars` 并在所有 BJ UPDATE 前执行准入，完成前阻断相应 BJ 绑定／改绑／回滚写入支持。
- `deploy/scripts/db-restore-drill.sh` → `deploy/db/drill/sample-data.sql` 的直接写表演练链待迁移；当前使用临时容器与隔离演练库，样例模型按 `sample-schema.sql` 使用 `security_id`，不是业务表的 `code` 映射，不能算作合法 BJ 生产入口。隔离用途不构成直接写目标行情表的生产例外，完成收口与验收前无 BJ 写入支持。（本条由 §10.12 第 3 条修订。）
- `src/backend/probes/tb143_pg_selfcheck.sh` 的直接 seed 与调用 load_day SQL 的链也待迁移，当前仅用于自建临时 PG 自检；其执行链不得转为生产 BJ 旁路。`src/backend/selfchecks`、`tests/backend` 中的 seed、UPDATE、DELETE、TRUNCATE 等 DML 仅属隔离测试，fake seed 仅限隔离库，不能产生生产 BJ 放行凭证，也不算生产支持入口。
- 拟新增的 `tb143_reconcile_load`、`repo.insert`、`apply_insert_artifact` 不得引入独立写实现，须经公共入口；产物重读跨进程不继承放行。已存在的 `apply_insert_offline` 仅为内存模拟，同样接受反例验收，不能将模拟结果当生产确认。
- tdx_local 自身就是股量，受门闩约束不意味着再做单位转换；用于提供对照的离线读取不要求先写 BJ 库存。
- 技术确认通过不替代既有真实写库、跨源替换、修库或真调所需的用户授权。

### 10.11 受影响入口与逐入口验收（L-043，T-A172）

复核基线为当前本地 `origin/main` 的短 SHA `08331bd`；通过 `git show origin/main:<path>` 与 `git grep origin/main` 核实，未联网。范围为 `src/backend/app`、`src/backend/probes`、`deploy/db/drill`、`deploy/scripts`、`src/backend/selfchecks` 与 `tests/backend` 中的相关写入实现、执行链和隔离测试。
`/workspace/team/reports/T-B149.md` 涉及的 #151/#163 仅为「分支记录，未核验，不作为 main 状态」。入口存在性、BJ 门闩、收口状态与平台验收分别记录；本次只做源码复核，不宣称运行过功能验收。
表内 `test_ta172_` 测试名均为待新增的契约要求，不声称已存在或已通过。「唯一入口」表示公共入口本身或调用链已走公共入口，仍须补齐 BJ 门闩与验收；「待迁移」一律阻断对应 BJ 写入支持，包含当前在隔离环境执行的工具链。第四种状态「未落地」及演练两行的修订状态见 §10.12 第 3、4 条。`app.cli.tb143_day_load` 与 `tb143_load_day.sql` 两行由 T-A195 按 L-046 在合入前提前落实并取代 T-A185 旧安排，分支实现基线为 #197 head `444dae9`；SQL 行另对照 main `ccd3eb2`，其余行保留既有基线；本 PR 与 #197 同批合入。

| 入口 | main 是否存在/写入类型 | BJ 门闩是否实现 | 收口状态（唯一入口/待迁移/隔离测试/未落地） | 验收测试名 | 已验证平台与结果 |
| --- | --- | --- | --- | --- | --- |
| `marketdata.daily_bars.upsert_daily_bars` | 已存在，INSERT / ON CONFLICT DO NOTHING；对账后条件 UPDATE 替换 tdx_local | 未实现 | 唯一入口；全部来源 BJ 门闩与替换前判定待验收 | `test_ta172_upsert_daily_bars_bj_gate_all_sources` | 仅 main 源码复核；BJ 功能／平台未验证 |
| `app.ingest.daily_bars` | 已存在，调用 `upsert_daily_bars` | 未实现（依赖公共入口） | 唯一入口（经 upsert）；规范化不放行 | `test_ta172_ingest_daily_bars_uses_bj_gate` | 仅 main 源码复核；BJ 功能／平台未验证 |
| `app.cli.tdx_import` | 已存在，`DbDeps.write` 调用 `upsert_daily_bars`，传入股量 | 未实现（依赖公共入口） | 唯一入口（经 upsert）；tdx_local 同受准入、股量不再 ×100 | `test_ta172_tdx_import_bj_gate_shares_unchanged` | 仅 main 源码复核；BJ 功能／平台未验证 |
| `marketdata.daily_bars.fetch_and_record` | 已存在，经 `_run_fetch` 调用 `upsert_daily_bars` | 未实现（依赖公共入口） | 唯一入口（经 upsert）；未确认 BJ 不落库 | `test_ta172_fetch_and_record_uses_bj_gate` | 仅 main 源码复核；BJ 功能／平台未验证 |
| `mairui-licence-bind` → `update_mairui_source_licence_id` | 已存在，绑定／改绑／回滚的独立元数据 UPDATE | 未实现 | 待迁移；三类 UPDATE 均须收口并在 BJ 更新前准入 | `test_ta172_licence_bind_rebind_rollback_bj_gate` | 仅 main 源码复核；三类 BJ UPDATE 未验证 |
| `tb143_reconcile_load --apply` | main 不存在，拟新增；分支记录未核验 | main 未实现 | 未落地（§10.12 第 4 条；落地即按待迁移验收，拟新增链须经 upsert，dry-run 不放行） | `test_ta172_reconcile_apply_bj_gate` | main 无此入口；平台未验证 |
| `repo.insert`（reconcile） | main 不存在，拟新增；分支记录未核验 | main 未实现 | 未落地（§10.12 第 4 条；落地即按待迁移验收，拟新增链须经 upsert，不得另设直接写函数） | `test_ta172_repo_insert_no_bypass` | main 无此入口；平台未验证 |
| `tb140_history_load.render_insert_sql` | 已存在，生成可独立执行的直接 INSERT 产物 | 未实现 | 待迁移；停用 BJ 直接写表产物，SQL 仅可写临时表 | `test_ta172_render_insert_sql_bj_gate` | 仅 main 源码复核；产物执行未验证 |
| `tb140_history_load.apply_daily_bars` | 已存在，参数化 executemany 直接 INSERT | 未实现 | 待迁移；须改经 upsert | `test_ta172_apply_daily_bars_bj_gate` | 仅 main 源码复核；BJ 写库未验证 |
| `tb140_history_load.apply_insert_artifact` | main 不存在，拟新增；分支记录未核验 | main 未实现 | 待迁移（拟新增链须经 upsert，重读不继承放行） | `test_ta172_apply_insert_artifact_bj_gate` | main 无此入口；平台未验证 |
| `tb140_history_load.apply_insert_offline` | 已存在，仅内存模拟；复制并修改 set，不写 PostgreSQL | 未实现（模拟确认） | 隔离测试；不算生产入口或确认凭证 | `test_ta172_apply_insert_offline_bj_gate` | 仅 main 源码复核；模拟反例未运行 |
| `tb140_history_backfill.run_batch` | 已存在，生成直接写表 SQL，并可调用持久化回调 | 未实现 | 待迁移；产物和回调均须收口，规范化完成不等于写入完成 | `test_ta172_backfill_run_batch_bj_gate` | 仅 main 源码复核；BJ 逐入口未验证 |
| `tb140_history_supervisor.run_supervised` | 已存在，持久化回调直接调用 `apply_daily_bars` | 未实现 | 待迁移；恢复或子进程不继承确认 | `test_ta172_supervisor_persistence_bj_gate` | 仅 main 源码复核；BJ 持久化未验证 |
| `app.cli.tb143_day_load`（`load_day`） | #197 新增（head `444dae9`，待合入），整年单事务，经 `upsert_daily_bars` 追加，已有行不覆盖 | 已接公共门闩（`daily_bar_write_allowed`）；未确认 BJ 跳过并报 INCOMPLETE，确认不跨进程继承；§10.12 第 1 条可信材料落地前的目标口径「生产 BJ 恒跳过」由 T-B163r3/#197 按 T-A195 在 head `444dae9` 实现，须在合入前完成验收；#197 合入前生产恒阻断尚未在 main 落地，完成前禁止生产 BJ 写入，§10.12 第 1 条保持不变 | 唯一入口（经 upsert）；§10.12 第 2 条拒绝信息所列替代入口之一；before 之前已有麦蕊行即拒绝，麦蕊行数变化则整年回滚 | `test_load_day_copies_validates_calls_writer_and_commits`、`test_load_day_batch_guards_roll_back`、`test_load_day_rejects_active_transaction`、`test_main_reports_success_or_bj_incomplete` | Linux 假连接用例原记录通过，本轮未验证；#197 head `444dae9` 整体 CI 排队中（本次读取），尚非全绿；真实 PG 会话与 Windows 未验证 |
| `src/backend/probes/tb143_load_day.sql` | main `ccd3eb2` 仍直接 INSERT 目标表并 COMMIT；#197 head `444dae9` 已改为只 COPY 到临时 day_stage 并校验，不含目标表 DML，不含事务提交／回滚语句（T-A195） | main 未实现；#197 分支不适用（不写目标表；目标表写入由 `load_day` 经 upsert） | 待迁移（当前 main）；#197 分支已改 staging、待合入／验收；仅作 `app.cli.tb143_day_load` 的固定语句来源，分支 SQL 直接 psql 执行不写目标表 | `test_ta172_load_day_sql_session_bj_gate` | 已复核 main `ccd3eb2` 与 #197 head `444dae9` 源码；真实 SQL 会话未验证 |
| `src/backend/probes/tb143_day_load_runner.ps1` | 已存在，按年新建 psql 会话执行 load_day SQL | 未实现 | 待迁移；不得传递旧放行或执行目标表旁路 | `test_ta172_day_load_runner_new_session_bj_gate` | 仅 main 源码复核；Windows／真实会话未验证 |
| `deploy/db/drill/sample-data.sql` | 已存在，按 security_id 聚合直接 INSERT 同名演练表 | 未实现；无合法 BJ code 映射 | 隔离测试（演练例外，保留直接 DML，§10.12 第 3 条）；不提供 BJ 生产支持 | `test_ta172_drill_sample_data_bj_gate` | 仅 main 源码复核；演练／BJ 未运行验收 |
| `deploy/scripts/db-restore-drill.sh` | 已存在，临时容器／演练库建样例 schema 后执行 sample-data SQL | 未实现；隔离不产生生产准入 | 隔离测试（演练例外，保留直接 DML，§10.12 第 3 条）；不算生产支持入口 | `test_ta172_restore_drill_no_production_bj_support` | 仅 main 源码复核；恢复演练未运行 |
| `src/backend/probes/tb143_pg_selfcheck.sh` | 已存在，临时 PG 直接 seed，并执行 load_day SQL | 未实现；fake seed 不产生生产准入 | 待迁移（当前隔离自检链）；不得成为生产旁路 | `test_ta172_pg_selfcheck_isolated_seed_only` | 仅 main 源码复核；临时 PG 自检未运行 |
| `src/backend/selfchecks` 隔离 DML（清单见下） | 已存在，直接 seed／UPDATE／DELETE／TRUNCATE；含失败场景 DDL | 未实现生产 BJ 门闩；不用于生产准入 | 隔离测试；仅限隔离库，不算生产支持入口 | `test_ta172_selfcheck_dml_isolated_only` | 仅 main 源码复核；隔离库测试未运行 |
| `tests/backend` 隔离 DML（清单见下） | 已存在，直接 seed／UPDATE／DELETE／TRUNCATE；含动态隔离 schema／触发器 | 未实现生产 BJ 门闩；不用于生产准入 | 隔离测试；fake seed 不生成生产凭证 | `test_ta172_test_dml_no_production_confirmation` | 仅 main 源码复核；数据库测试未运行 |

隔离 DML 文件登记（仅说明边界，不授予生产旁路）：

- `src/backend/selfchecks/`：`tb49c.py`、`test_tb91_fixes.py`、`test_tb91_closing.py`、`test_tb127_daily_bars.py`、`test_tb128_daily_snapshot.py`、`test_p2n03_tracking.py`、`test_s2_owned_daily_bars.py`、`test_ta26_rc1.py`、`test_tb133_tdx_db.py`、`test_tb141_verify_and_owned_snapshot.py`。
- `tests/backend/unit/`：`test_daily_bars_plan_c2.py`、`test_daily_bars_resume_c2.py`、`test_daily_bars_window_consumer_c2.py`、`test_daily_bars_late_history_c2.py`、`test_daily_snapshot_impl_b.py`、`test_mairui_licence_bind_t_b141.py`、`test_set_licence_retain_id_t_b141.py`、`test_daily_bars_source_impl_a_t_t70.py`、`test_tb143_multi_source_pg.py`；另有 `tests/backend/api_app/test_rulings_t_b46_47_t_t25d.py`。

每行都须用 §10.6 的同一份合成输入逐项执行；每个函数、CLI、SQL 产物、runner 和演练执行链分别记录结果，不得以一个新入口通过代替其他入口、SQL 或 Windows 验收。隔离测试结果不能产生生产 BJ 放行凭证。
已有 `test_only_writer_inserts_daily_bars` 约束继续有效，不得为旁路删除或放宽断言；现有检查只扫描 app 并按文件放行，不能证明同文件的独立 UPDATE 或 probes、SQL、ps1、deploy 已收口。后续须覆盖这些范围并按函数核验，证明所有目标表写入实际经过 `upsert_daily_bars`，不能只检查导入了共同判定函数。
SQL staging 验收须证明仅写临时表、无目标行情表直接 DML；确认成功也不允许恢复独立目标表写路径。新进程／会话及产物重读须覆盖未确认默认拒绝和失败撤销旧状态。
应分别记录实现 SHA、平台、测试名、通过／失败／跳过；Linux 假连接通过不能填写成 Windows 或真实 SQL 会话通过。
所有待迁移链完成收口与逐入口验收前不提供 BJ 写入支持；唯一入口的 BJ 门闩验收未完成也保持阻断。分支历史通过数不得替代当前 main 结果。
本次交付仅为契约同步：门闩实现、旁路及独立 UPDATE 收口、可信原始对照、独立进程／SQL 会话和 Windows 验收仍待后续任务完成。

### 10.12 可信确认材料、tb143 SQL 定位与演练链（T-A180）

状态：架构师裁定（T-A180），tb143 部分依编排者裁定。本节第 2 条把 §10.11 中 load_day SQL、runner、pg_selfcheck 三行的验收口径收紧为「只 staging／启动即拒绝」；第 3 条修订 §10.10「唯一写入路径与旁路」中的演练链条款和 §10.11 的两行演练链；第 4 条修订 §10.11 的两行拟新增入口并新增「未落地」状态；其余不放宽 §10.10、§10.11 的任何要求。

**1. 可信确认材料（T-A179 残项 R1）**

- 现状：`confirm_bj_offline_volume_units` 仍接受调用方已解析的 code/t/v 和 source 标签，不满足本条。改造完成前该接口不得作为生产确认依据，BJ 继续阻断。
- 改造后，输入为「确认材料包」：每只代码一份麦蕊 `/bj/history` 原始响应字节（接口族、代码、请求范围），以及一份 tdx_local 离线文件字节（.day 或 CSV）和其中的记录定位。调用方给出的已解析字段和 source 一律不作依据。
- 函数自行从字节解析：麦蕊 v 按十进制文本解析，不经 float；tdx 股量由离线文件解析；来源由实际使用的解析器决定。
- 可信锚是一份「原始响应哈希清单」，按 sha256 绑定接口族、代码和请求范围。该清单由编排者交架构师审定后入库，生产调用方不能修改。
  - 既有可信原始响应（如 T-B86、F21 的响应记录）可以经审定后补入清单；
  - 后续新取数的响应在收到时登记，同样经审定后才生效；新取数本身仍按 §10.10 取证顺序第 3 条，按 [threat-model](../threat-model.md)「硬红线」两列表审批（真调麦蕊是硬红线）；该专项是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准。
- 清单只是可信锚，不是放行凭证；每个进程或会话仍须按 §10.10 的确认作用域重新确认，不从清单或其他持久文件继承放行。
- 清单通过参数注入确认函数（生产传审定清单，测试传隔离清单），不得用环境变量或全局开关切换。
- 清单为空或不含所需条目时确认不可达，BJ 继续阻断。tdx 文件的 sha256 和只读路径记入确认审计。
- 验收：#194 的 `pairs()` 和 `confirm`、`revoke`、`setup_scenario` 及子进程正控改用标注为合成的原始字节夹具和隔离清单，并保留全部精度、停牌、日期和撤销反例。数值反例须先具备有效清单条目，避免只测到哈希拒绝。另补三个反控：
  - 只给已解析对加自填 source，应拒绝；
  - sha256 不在清单中，应拒绝；
  - 字节被改动一位，应拒绝。

**2. tb143 SQL 只做 staging（编排者裁定）**

- `src/backend/probes/tb143_load_day.sql` 只写会话临时表，不对目标行情表执行任何 DML，不含 COMMIT/ROLLBACK 事务提交／回滚语句（允许临时表的 `ON COMMIT DROP` 子句）；事务归调用方 `app.cli.tb143_day_load.load_day`（`conn.transaction()` 包裹 staging 与公共 writer，任一异常整年回滚，成功才提交）。直接 psql 执行时只建 `ON COMMIT DROP` 临时表，不写目标表（T-A195 修订：原「以 ROLLBACK 结束」作废，T-A183 已认可此实现；验收 `test_tb143_load_day_sql_has_no_target_dml_commit_or_rollback`（#197 head `444dae9` 已新增并登记，本轮未验证）、`test_load_day_batch_guards_roll_back`（已存在））。沪深与北交所一样处理；目标表写入只经 `upsert_daily_bars`。
- `tb143_day_load_runner.ps1`、`tb143_pg_selfcheck.sh` 的旧直写路径启动即拒绝并非零退出，保留本地产物。拒绝信息须给出可执行的替代命令：通达信导入用 `python -m app.cli daily-bars-import-tdx`（`app.cli.tdx_import`）。
- `app.cli.tdx_import` 经 `run_import`→`DbDeps.write`→`upsert_daily_bars` 写库，可读根目录下 sh/sz/bj 的 lday/*.day。用户授权 t1110u 的导入走该入口：只导 A 股，只追加、不覆盖麦蕊行，仍受日历、窗口和 BJ 门闩约束；绕开门闩按误放处理。runner 停用不算 Windows 部署必然失败，也不算 Windows 已验收。
- 原 SQL 承担的整批保护须在 Python 写入路径中补齐：同一事务内先校验整批（日期边界、已有麦蕊区间、跨年），再调用 `upsert_daily_bars`，最后核对麦蕊行计数未变；任一步失败整批回滚。
- 逐入口验收：
  - `test_ta172_load_day_sql_session_bj_gate`：断言只写临时表；
  - `test_ta172_day_load_runner_new_session_bj_gate`、`test_ta172_pg_selfcheck_isolated_seed_only`：断言启动即拒绝、非零退出、保留产物、给出替代命令；不得要求为过测保留不可达分支，也不得只匹配不可达正文中的字符串；
  - `test_tb143_multi_source_pg.py` 的 `test_msi_existing_mairui_never_overwritten`、`test_day_load_refuses_invalid_batch`、`test_load_mairui_count_change_rolls_back`（共 6 个参数例）改为验 Python 整批写入路径。须保留来源和全字段不变、三类无效批拒绝、触发器计数反例回滚这些语义，不得删除用例，也不得只断言目标表未变；
  - `app.cli.tdx_import`：沿用 `daily-bars-tdx.md` 的验收。

**3. 恢复演练链为隔离例外**

- `deploy/db/drill/sample-data.sql` 与 `deploy/scripts/db-restore-drill.sh` 只在带 `aia.drill` 标签的一次性容器和演练库中执行。样例按 `security_id` 建模，不含北交所代码，也没有 `code` 列映射。恢复演练需要真实表数据，因此保留其直接 DML。
- 该链不是生产入口，不提供 BJ 写入支持，也不产生确认凭证。
- 脚本须拒绝非演练目标：执行 SQL 前核对容器带 `aia.drill` 标签、库名为演练库；不得经直连模式绕过容器。
- 验收：`test_ta172_drill_sample_data_bj_gate`、`test_ta172_restore_drill_no_production_bj_support` 改为断言以下三点，不再要求只 staging：
  - 样例中没有北交所代码，也没有 `code` 列映射；
  - 目标只能是演练容器和演练库；
  - 指向非演练目标或直连模式时拒绝。

**4. 拟新增入口与「未落地」状态**

- 在 §10.11 三态之外新增第四种收口状态「未落地」：入口在 main 中不存在，本轮也不新增。不存在不构成旁路；一旦出现，即按「待迁移」强制阻断并按原行验收，须经 `upsert_daily_bars` 写入。
- `tb143_reconcile_load --apply` 与 `repo.insert` 两行改为「未落地」。
- 此状态只适用于这两行，不扩及同为拟新增的 `apply_insert_artifact`，后者仍按 §10.11 原行（待迁移）验收。
- 演练两行（第 3 条）改为「隔离测试（演练例外，保留直接 DML）」。§10.11「待迁移一律阻断」那句不再适用于这两行；它们仍不提供 BJ 写入支持，也不产生确认凭证。

### 10.13 北交所写库前确认方法（T-A171）

**结论与适用状态**：现有材料不能完成真实确认；可立即离线盘点、解析和准备验收，不能立即解锁 355 只 BJ。先用既有可信原始响应和已提供的 TDX 离线副本找共同单日，必要时由用户补充 TDX 副本，再按 R1 校验原始字节。材料仍不足时保持阻断。（出处：§10.2、§10.10–§10.12；团队报告 T-B149「T-B149b」）
本节报告引用均指团队报告 T-B149、T-B140、T-B143、T-B146c（仓库外，团队工作区 reports/），不要求读取其指向的其他文件。库存仅有 2026-11-13、旧包止于 2026-11-10 为报告事实，本次未连库或读取行情包复核。
合并基线 `afb71ab7` 的 `app.bj_offline_volume` 已将确认绑定到 PID，写入前检查当前 PID，放行码仅限显式注入的隔离测试清单。PID 绑定和 fork 不继承仍须按目标版本验收。R1 原始字节校验尚未落地，已解析对的对算结果仅供隔离验证，生产 BJ 继续阻断。（出处：§10.10、§10.12 第 1 条；`confirm_bj_offline_volume_units`、`_bj_write_unconfirmed`）

**候选方案比较**（所有“能”均以 R1 落地、真实材料合格及生命周期验收通过为前提）：

| 方案 | 能否满足门闩／所需材料 | 用户本人操作 | 前视、口径风险与出处 |
| --- | --- | --- | --- |
| A：补新 TDX 包，与既有麦蕊原始响应同日对照（B 不足时采用） | 有条件能；新包须实际含共同日（如 2026-11-13）的 TDX 记录，另须找到该日可信 `/bj/history` 原始响应。按步骤 4–5 审定、排除和精确对算后仍须满 20 只 | 团队已有获准副本可直接离线读；若仅在用户电脑，须用户本人导出并提供，团队不得读电脑 | 以记录交易日为准；晚取得的包只供此次确认，不倒填历史可得时间。§10.2、§10.10 取证顺序第 2 条、§10.12 第 1 条；T-B149「T-B149b」 |
| B：找既有历史原始响应，与旧包共同日对照（先核查） | 有条件能；须在旧包实际覆盖范围内找到一个共同交易日（据报告最晚为 2026-11-10），以可信 `/bj/history` 原始响应和 TDX 记录按步骤 4–5 审定、排除和精确对算后仍须满 20 只；麦蕊响应可未入库 | 获准副本在团队侧时无需本人操作；缺失不自动向电脑或网络找 | 不得把各码不同日拼成 20 只；现有报告未证明材料存在。§10.10 取证顺序第 1 条、§10.12 第 1 条 |
| C：库存股量反推手量 | 不得作为确认输入。库存量仅供审计核对；确认须使用原始 v。审计保留原始字节、接口族、代码和交易日、转换版本、一次 ×100 的记录、舍入和覆盖历史及哈希关联 | 已提供审计副本无需本人操作；缺失不得自行读用户库／电脑补齐 | T-B140 当日批不等于 `/bj/history`；库存整百不证明未丢零股，严禁 volume/100 冒充 v。§10.2、§10.10、§10.12 第 1 条；T-B140「写入用户本地库」；T-B143「样本对算」 |
| D：仅查 TDX 内部额量价自洽 | 仅用于单位诊断；可用 .day 字节、`parse_day_bytes`、`unit_suspect` | 已提供副本无需本人操作；新导出同 A | 仍须第二来源的可信原始响应；T-B149 的 20 只、12,391 根统计只供诊断。§10.2、§10.10、§10.12 第 1 条；T-B149「T-A158 第 5 项」 |

T-B146c 的 920682 单码证据不足 20 只，报告还称原始 K 线仅在内存解析，是否留存合格原始字节未验证；公开页面和报告数字不能补作原始响应。T-B143 的沪深 ±50 股诊断不适用于 BJ 准入，不新增容差。（出处：§10.7 第 4 项、§10.10；T-B146c「授权」「调用结果」；T-B143「样本对算」）

**推荐执行清单**（后端按顺序执行；本任务仅修文档，不执行数据步骤）：

1. 冻结输入清单：仅盘点已获准、已提供的离线副本，登记实际接口族、代码、请求范围、日期覆盖、原始字节是否存在及转换链；先尝试 B，无合格共同日再走 A。不能把 T-B140 的 ssjy/all 或 latest 标签改成 `/bj/history`，扩大 R1 接口族须另行裁定。材料扫描／覆盖汇总入口：**未落地，需后端实现**。（出处：§10.10 取证顺序、§10.12 第 1 条；T-B140「写入用户本地库」）
2. 补齐副本：若缺 TDX 共同日，由用户本人从自己电脑导出含 BJ 日线的新包并提供；若缺原始响应，登记缺口并保持阻断。后续真调按 §10.10 取证顺序第 3 条另行申请。包实际路径、覆盖日、有效代码数均**未验证**；`python -m app.cli daily-bars-import-tdx` 使用根目录下 `sh/sz/bj` 的 `lday/*.day` 结构，R1 取证可单独读取 BJ 的 `.day` 或 CSV 原始字节。（出处：§10.10 取证顺序第 2、3 条、§10.12 第 1、2 条；`tdx_local.kind_dirs`、`scan`）
3. 离线解析 TDX：复用 `file_sha256`、`parse_day_bytes`、`unit_suspect`，解析前后核哈希；保留只读路径、文件哈希、记录定位、拒绝原因。自洽检查沿用额÷量在 [low, high]±1%、异常比例 >5% 整文件拒绝，不将此容差用于两源量比较。取证编排：**未落地，需后端实现**；无需先导入 BJ。（出处：`tdx_local.run_import`、`unit_suspect`；`test_file_unit_check_exact_five_percent_boundary`；§10.10）
4. 组装 R1 材料包：保留每码 `/bj/history` 原始响应字节及请求元数据、TDX 字节及记录定位。原始响应 sha256 清单按接口族／代码／请求范围绑定，由编排者交架构师审定后入库。清单经参数注入，仅供验证原始响应；生产调用方不得自签或改清单，空清单或缺所需条目时保持阻断。材料包校验与清单装载：**未落地，需后端实现**。（出处：§10.12 第 1 条）
5. 从字节选取一个共同交易日，校验合法同码同日，排除任一侧停牌、零量及缺行；排除后至少 20 只不同合法 `.BJ`。逐对用 `Decimal` 计算原始 v×100，与 TDX 整数股量精确比较。非有限、负量、错码错日、错后缀、换算后非整数股、精度丢失或任一有效对不等均拒绝，不靠舍入或删除差异掩盖失败。输出共同交易日、候选数、排除原因、有效不同代码数、匹配／差异数和证据关联。（出处：§10.2、§10.10、§10.12 第 1 条）
   `.day` 的 `TdxBar` 未携带停牌标志；非停牌判据及其证据装配**未落地，需后端实现并验收**，不得把缺标志默认解释为非停牌。复权口径沿用日线 none／d/n，旧新代码不得推算拼接；不更改数据日期以制造重叠。（出处：§10.2；`tdx_local.TdxBar`、`parse_day_bytes`；`tdx_import.DbDeps.write`）
6. 在隔离测试中完成 R1 和确认生命周期，再准备生产执行：实际写进程须自行校验材料并调用改造后的 `app.bj_offline_volume.confirm_bj_offline_volume_units`；成功绑定本 PID，失败先撤销旧许可，fork／新解释器重新确认。确认到 `tdx_import.daily_main` 的同进程接线：**未落地，需后端实现**；禁止先在一个 `python` 确认、再另开 CLI 继承。（出处：§10.10–§10.12；T-B149「T-B163r③」）
7. 导入预演只用已有入口；以下为参数模板，在 `src/backend` 下执行，尖括号须替换，实际路径与截止日值均**未验证**：

   ```text
   python -m app.cli daily-bars-import-tdx --root <已提供的TDX根目录> --audit-dir <根目录外已存在的审计目录> --until <已核验的YYYY-MM-DD> --scope owned
   ```

   参数出处：`tdx_import._parser`、`_execute`、`tdx_local.check_audit_dir`；不带 `--apply` 为 dry-run，不写行情或 pipeline_runs。此命令是导入预演，不能生成 R1 原始证据或确认状态。（出处：`test_daily_execute_dry_run_captures_safe_defaults`、`test_run_uses_expected_transaction_and_rollback`）
   当前 `_execute` 仍要求过去开市日且 until≤recommended_until，market 范围拒绝、owned 不保证覆盖 355 只；不能填写 `--until 2026-11-13` 就声称可跑全量。解除既有窗口与覆盖范围的实现差异须另行验收，不在本节改参数绕过。纯文件取证复用第 3 步，不借导入扩大窗口。（出处：`recommended_until`、`_past_open`、`_execute`；`test_daily_execute_refusals_stop_before_import`）
   当前无 deps 注入时 `_run` 会构造 Settings 并连库，CLI 不能当作完全无配置的文件工具。此次禁读 `.env`／密钥、禁止网络时不执行该命令；离线测试用 `daily_main(..., deps=隔离依赖)`，生产预演须由已配置的授权运行环境承接。（出处：`tdx_import._run`、`daily_main`；`test_public_wrappers_accept_injected_dependencies`）
8. 仅在材料、R1、PID 与逐入口验收均通过后，BJ 才可进入导入；在此之前 BJ 继续阻断。导入范围、差异、预期计数和事务回滚方案写入结案记录。t1110u 范围内的 TDX 导入沿用既有授权，在第 7 步命令加 `--apply`，经 `app.cli.tdx_import` 只导 A 股、只追加、不覆盖麦蕊行，仍受日历、窗口和 BJ 门闩约束。实际写进程须重新确认 BJ，并经 `run_import`→`DbDeps.write`→`upsert_daily_bars` 写入。TDX 股量保持原单位；BJ 被拦须报 partial／非零退出。（出处：§10.10–§10.12；`tdx_import._execute`、`DbDeps.write`；`test_dbdeps_write_daily_uses_do_nothing_adapter`）

**其他入口的验收边界**（§10.10–§10.12）：生产目标表写入统一经过 `src/backend/app/marketdata/daily_bars.py` 的 `upsert_daily_bars`。`tb143_load_day.sql` 只做会话临时表 staging，不含目标表 DML 或独立 COMMIT／ROLLBACK；允许 `ON COMMIT DROP`。年度 CSV 由 `app.cli.tb143_day_load.load_day` 在同一 `conn.transaction()` 内完成 staging、日期边界／已有麦蕊区间／跨年校验、公共写入及麦蕊行数复核；任一步失败整年回滚，成功才提交。SQL 会话确认只供 staging 或隔离验证，失败撤销不能因回滚恢复。旧 `tb143_day_load_runner.ps1` 和 `tb143_pg_selfcheck.sh` 直写路径须启动即拒绝、非零退出、保留产物并提示 `python -m app.cli daily-bars-import-tdx`。

恢复演练的 `db-restore-drill.sh` 与 `sample-data.sql` 按 §10.12 第 3 条仅在带 `aia.drill` 标签的一次性容器和演练库中保留直接 DML。验收须覆盖拒绝非演练目标和直连模式；样例使用 `security_id`，无 BJ 代码或 `code` 映射。该链仅供隔离恢复验证，生产 BJ 确认仍须由实际写进程按 R1 完成。

**硬红线与前视边界**：硬红线以 [threat-model](../threat-model.md)「硬红线」两列表为准——真调麦蕊（日K、分钟、单 D）、生产部署、删除用户数据、以用户名义对外发送、解除 HALT、恢复外网出口、backfill --apply 按两列表对应列审批，人工清除 HALT 按该节 HALT 段；通达信真实全量导入已由用户 t1110u 授权，仍须走 `upsert_daily_bars` 并过写库门闩，绕开按误放处理。团队不动用户电脑。用户导出由本人操作，团队不读其电脑；本方法仅处理已提供副本，不读 `.env`／密钥、不联网。若离线材料不足，结束为“未确认”，不得自动请求；后续真调另按 §10.10 申请。（出处：本任务约束；§10.10、§10.12）
晚于历史时点取得的包和原始响应须分别记录交易日、实际取得时间、审定时间、确认时间；只能证明本次单位确认，不回填为历史当时已知，不证明全体历史覆盖或每条数据正确。取证／导入日不改交易日，不能跨日借量。（出处：§10.2、§10.10；本节新增审计约束）

**后端实现／测试验收清单**（本次不新增或运行功能测试）：

| 测试名与状态 | 必须满足的断言／出处 |
| --- | --- |
| `test_invalid_evidence_revokes`、`test_insufficient_or_malformed`、`test_writer_gate`（已存在于 `test_tb163r2_bj_gate.py`） | 保留精度、停牌零量、19 只／重复／分散日期、身份及写入口反例；按 R1 改用合成原始字节和隔离清单，不让旧自填标签正控成为生产后门。§10.2、§10.12 |
| `test_ta171_r1_raw_bytes_twenty_same_day`（待新增） | 审定隔离清单＋20 只同日正量非停牌字节通过；解析精度不经 float、TDX 量不再 ×100；合成通过不产生生产凭证。§10.12 |
| `test_ta171_r1_reject_parsed_pairs_and_db_reverse`（待新增） | 已解析对、自填 source、库存 volume/100、ssjy/latest 冒充 history 均拒绝。§10.2、§10.12；步骤 1、4 |
| `test_ta171_r1_reject_unlisted_or_tampered_bytes`（待新增） | 清单空／缺条目、请求元数据不符、响应改一字节、TDX 哈希变化均拒绝；数值反例先具备有效清单条目。§10.12；步骤 3、4 |
| `test_ta171_missing_overlap_or_tdx_only_stays_blocked`（待新增） | 新包不含共同日、跨日拼接、只用自洽／报告均不确认；未知停牌状态不可计数，排除后不足 20 只拒绝。§10.2；步骤 2、5 |
| `test_ta171_exact_volume_no_rounding_tolerance`（待新增） | 一股差、±50 股、float、超长小数精度丢失不得通过；不得丢掉有效差异对后重试伪装成功。§10.2；步骤 5 |
| `test_ta171_pid_reconfirm_and_failure_revokes`（待新增） | 同 PID 通过后可走假 writer；失败立即撤销，fork、新解释器、产物重读／清单重放均不继承，须重新验字节。§10.10；步骤 6 |
| `test_ta171_offline_confirmation_has_no_side_effects`（待新增） | 禁网、禁凭据／用户电脑访问、假连接禁止 DML；取证与确认不调用 provider、不写行情，审计只写获准本地目录。步骤 1–7、硬红线 |
| `test_ta171_import_confirmation_same_process`（待新增） | 材料失败时 BJ 不进 writer；通过时同进程经公共入口，股量不变；新 CLI 默认拒绝，拒绝数／partial／非零退出正确。§10.10–§10.12；步骤 6、8 |
| `test_ta171_evidence_dates_and_import_limits`（待新增） | 分别记交易日和取得／审定／确认时间；导入日期、owned 范围与取证日分离，不能默改窗口或宣称已覆盖 355 只。步骤 7、前视边界 |

沿用 §10.11–§10.12 全部逐入口验收；上述清单不替代 SQL staging、整批回滚及平台验收。结案记录须列实现 SHA、测试名、平台、通过／失败／跳过及未验证项；真实原始材料齐备、R1 落地、PID 隔离与逐入口验收是独立条件，缺一 BJ 继续阻断；TDX 写库授权沿用 t1110u，不另设条件。

## 11. 终值取数证据：早到行与 17:10 后重收并存（§ADMIN-t796，架构师 2026-12-01）

### 11.1 出处与问题
- 本节四项收口口径按编排者 2026-12-01 20:10 裁定（`tasks/G-DATA-AUTO-GAPFILL.md`「## 20:10 t796 方案（#606@012aed84）编排者裁定」）。
- `app/marketdata/daily_bars.py:upsert_daily_bars` 对 `(code, trade_date, adj_type)` 只插入不覆盖（§7 ⑤；「同键、不同值：不覆盖」）；终值判定 `app/marketdata/daily_finality.py:final_daily_bar_clause` 只看该行 `fetched_at ≥ 交易日北京 17:10`（#577 起各读端统一为 17:10）。
- 因此 17:10 前写入的早到行永远不是终值，17:10 后原路重收同值只记 unchanged。出箱和 `pipeline_runs.stats` 只有批次级时间，证明不了某码某日何时、以何值被重新收到。
- 本节规则：**不改旧行，不伪造采集时间**；另记一份只追加的终值取数证据。

### 11.2 表 `market.daily_bar_final_evidence`（新迁移，编号取合入时最大号 +1）
- 键：`code`、`trade_date`、`adj_type`（指向 daily_bars 的同键行；hypertable 能否加外键【未验证】，不加外键）。
- 归属：`source` 非空；`source_licence_id` 与 source 的关系同 `market.minute_bars` 的 `source_licence_relation`。
- 值：daily_bars 的全部行情列（open、high、low、close、pre_close、volume、amount、is_suspended），量化到列精度；`content_fingerprint` 按 §7 ⑤ 的同值比较列计算。
- `relation`：`confirms`（与原行同值）或 `revises`（与原行异值，即修订）。
- `fetched_at`：**该次响应的实收时刻**，不得早于收到该页的时刻，不得用批次开始时刻，且必须 ≥ 行交易日北京 17:10。`base_fetched_at`：写入时原行 fetched_at 的拷贝。`recorded_at`：落库时刻。
- 出处：可空的 `pipeline_run_id`、`outbox_id`、`receipt_id`。
- 唯一：每个 (code, trade_date, adj_type, source, source_licence_id) 最多一条（证书为空时用部分唯一索引，写法同 `uq_minute_bars_ownership_licence_revision`）。第一份终值生效。

### 11.3 写入分支（`upsert_daily_bars` 内，同一事务）
| 情形 | 行为 | 统计 |
| --- | --- | --- |
| 无原行 | 照旧插入；本身 ≥17:10 即终值，不写证据 | inserted |
| 本次实收 < 17:10 | 照旧，不写证据 | unchanged / conflicts |
| 原行已是终值 | 已裁定维持此口径：之后收到异值只记 conflict，留人工（Q8；20:10 出处见 §11.1） | unchanged / conflicts |
| 原行早到、本次 ≥17:10、归属相同、同值 | 写 confirms 证据，原行不动 | `final_confirmed` |
| 原行早到、本次 ≥17:10、归属相同、异值 | 写 revises 证据，原行不动 | `final_revised`，issue `daily_bar_final_revised:<code>:<date>` |
| 该归属已有证据 | do nothing；同指纹 unchanged，异指纹 conflict | 幂等 |
| 原行归属不同 | 已裁定：别的证书重收到同一早到行，首版不写证据，照旧 unchanged / conflict（20:10 出处见 §11.1） | unchanged / conflicts |
| 原行为 `tdx_local` 且调用方提供 `reconcile_sink` | 走 `upsert_daily_bars` 的既有替换路径，含更新 `fetched_at`；不适用「归属不同则不写证据、只记 unchanged / conflict」 | replaced |
- 终值证据路径（N11a 写、N11b 读）和麦蕊重收路径不得 UPDATE `daily_bars.fetched_at`，也不得把证据时刻写回原行。上表中 `upsert_daily_bars` 对 `tdx_local` 原行且提供 `reconcile_sink` 的既有替换是唯一例外，优先于此 UPDATE 禁令。
- 真源整批共用「最后一个响应之后」的 fetched_at（T-A135 §8.4）只用于原行；证据必须用逐页实收时刻，由 `app/ingest/daily_bars_consumer.py:process` 的发送路径在每个响应返回后取时钟传入（取点【未验证】）。

### 11.4 读取「最终可用」
- 新增共用函数（`app/marketdata/daily_finality.py`，建议名 `final_owned_daily_bars`），入参为键或日期范围、本人证书、as_of：
  1. 原行属本人且已是终值、fetched_at ≤ as_of → 用原行；
  2. 否则本人归属的证据 fetched_at ≤ as_of → 用证据的值，`final_fetched_at` 取证据时刻，`first_seen_at` 仍取原行 fetched_at，标 `final_via`；
  3. 都没有 → 非终值，各读端按现有口径回退或记缺。
- 读端以 `final_fetched_at` 作为「以终值可见」的门槛；快照 bar 的 `first_seen_at` 仍是原行时刻（PIT 不变），`is_final` 按本函数。
- 行访问一律用 `row._mapping[...]`，不用 `getattr(row, col)`。

**已知限制**（T-A1207-RISK-LOOKAHEAD-A）（编排者 12-07 19:13 裁定）。本人日线终值「可见」按 `fetched_at` 判断：采用原行时取原行采集时刻，采用本节 `final_owned_daily_bars` 的终值证据时取证据采集时刻（`final_fetched_at`），保留原行 `first_seen_at` 的含义。普通 `daily_bars` 没有 `recorded_at`，采集时刻无法证明提交时刻，本次不加迁移；其主键为 `(code, trade_date, adj_type)`，无 `revision`，被替换的旧版不可重建时只能按 [T-A232 §2.1](T-A232-quote-semantics.md#21-市场收盘与日线终值) 回落或记缺口。

### 11.5 受影响入口与逐入口验收
用例跑隔离真实 PG：夹具读 `AIA_TEST_DATABASE_URL`（`tests/backend/conftest.py:pg_url`），JUnit 0 skip，假 transport，真外呼 0。

（T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足） 下列新增入口拟用隔离真 PG 的虚构夹具（仅 999991–999995）验收：交易日北京时间 17:10:00 评估时，17:09:59 未定稿、17:10:01 晚一秒，两者均应在选行前排除并回落至合格前日终值；17:10:00 采集行恰等于上下界，应可见。符合其他资格的 17:10:01 行在截点推进至 17:10:01 时才可见；他人许可和 `tdx_local` 行即使在截点前采集也须排除。反例中 RC2 的 20% 是否为生产配置、生产发生频率均未验证。

| 入口 | 改动 | 验收 |
| --- | --- | --- |
| `app/marketdata/daily_bars.py:upsert_daily_bars` | 11.3 | `test_final_evidence_confirms_early_row`、`test_final_evidence_revises_early_row`、`test_final_evidence_idempotent_and_concurrent`、`test_final_evidence_boundary_1710`、`test_final_row_conflict_unchanged`（均新增）；回归 `test_daily_bars_source_impl_a_t_t70.py:test_upsert_conflict_never_overwrites`、`test_same_values_different_source_is_unchanged`、`test_fake_source_deterministic_and_idempotent` |
| `app/ingest/daily_bars.py:fetch_mairui_daily_bars`、`app/ingest/daily_bars_consumer.py:process` | 传逐页实收时刻与出处 | `test_final_evidence_uses_page_receipt_time`（新增）；静态断言终值证据路径（N11a 写、N11b 读）和麦蕊重收路径内无 UPDATE `daily_bars.fetched_at`，白名单仅豁免 §11.3 中 `upsert_daily_bars` 对 `tdx_local` 原行且提供 `reconcile_sink` 的既有替换路径 |
| `app/marketdata/daily_finality.py` 新函数 | 11.4 | `test_final_owned_daily_bars_as_of_gate`、`test_final_owned_daily_bars_owner_isolation`（新增）；回归 `tests/backend/unit/test_daily_finality.py` |
| `app/marketdata/quotes_read.py:_daily_closes`；`app/aggregates/service.py:terminal`、`today` | 改用新函数 | 有证据 → 当日收盘可用；回归 `test_quotes_empty_s3.py:test_quotes_early_row_falls_back_to_older_final`、`test_be_1710a_s1_terminal.py:test_terminal_early_row_falls_back_to_prior_final_stale`（无证据时） |
| `app/aggregates/market_overview.py:_daily_rows` | 改用新函数 | 回归 `test_gdata_c4_overview_pg.py:test_fallback_includes_171000_and_excludes_170959_beijing` |
| `app/ingest/daily_bars_plan.py:ready_for_window` | 改用新函数 | 回归 `test_daily_bars_plan_c2.py:test_ready_only_complete_final_owned_mairui_rows`；早到 + 证据 → 就绪 |
| `app/marketdata/daily_snapshot.py:_load_bars`、`_bar_item`、`build_owned_snapshot` | is_final 按 11.4 | 回归 `selfchecks/test_tb128_daily_snapshot.py:test_snapshot_today_bar_outside_final_window_omitted`、`test_snapshot_conflict_keeps_first_row`；证据时刻晚于快照 as_of → 仍记 `daily_bars_not_final` |
| `app/reports/service.py:_fill_close` | 改用新函数 | 回归 `test_gdata_c3_report_close_pg.py:test_fetch_time_visibility` |
| `app/risk/evaluation.py:_inputs` | （T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足） 现经 `portfolio.latest_daily_close`；B 删除旧入口并改调公共 helper | 同一截点核对风控估值、门禁与所选行的双时钟证据 |
| `app/plans/generation.py` | （T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足） 计划草稿经 `inputs` 使用同一资格与截点 | 核对草稿数量和最大亏损在晚到行可见前不受该行影响 |
| `app/workers/assembly.py` | （T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足） 候选风险项与归档经 `inputs` 使用同一资格与截点 | 核对候选风险标记、可执行性和归档证据均排除不合格行 |
| `app/tracking/service.py:instrument`、`app/marketdata/owned_daily_read.py:OwnedDailyBarsReader.read` | is_final 按 11.4 | 回归 `test_be_rd1_tracking.py:test_tracking_instrument_marks_early_bar_not_final`（无证据时） |
| `app/marketdata/daily_bars_recovery.py:bar_status`、`app/marketdata/close_recon.py:_coverage` | 新增状态 `early_not_final`（15:00 ≤ fetched_at < 17:10 且无证据） | 早到无证据 → `early_not_final`；有证据 → readable |
| 迁移 | 只加表 | `test_final_evidence_migration_round_trip`（新增）：upgrade → downgrade → upgrade，daily_bars 不变 |

### 11.6 迁移与回退
- 只加表和索引，不回填、不改 daily_bars。
- 分两步实现、各自可回退：① 表 + 写入 + 新函数（读端不切换，行为与现状相同）；② 读端切换。回退先撤②，再撤①（downgrade 删表），两步都不动 daily_bars。
- 11-13 的五份早到行最多重收 5 次；须待 N11a、N11b 合入并经测试独立验证后执行，走现有 outbox 出口；执行前报总管理员审过再放行（20:10 出处见 §11.1）。

### 11.7 已裁定与未验证
- 以下四项均据 `tasks/G-DATA-AUTO-GAPFILL.md`「## 20:10 t796 方案（#606@012aed84）编排者裁定」（编排者 2026-12-01 20:10）：
  1. 归属不同的重收，首版不写证据，维持 §11.3 的 unchanged / conflict 口径。
  2. 原行已是终值后收到异值，只记 conflict，留人工处理，维持 §11.3 口径。
  3. 11-13 的五份早到行最多重收 5 次；待 N11a、N11b 合入并经测试独立验证后执行，走现有 outbox 出口，执行前报总管理员审过再放行。
  4. `pnl_day._read_base_closes` 使用 15:00 口径的差异另开 G-BE-PNLDAY-1710 交后端处理，在 N1 首版之后做。
- 【未验证】hypertable 外键；逐页实收时刻在 `daily_bars_consumer.process` 中的取点；迁移编号。
