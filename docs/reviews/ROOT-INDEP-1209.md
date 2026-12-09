# ROOT-INDEP-1209｜tmux 组长独立根因调查（只读）

- 实测时间：2026-12-09 09:38 MST（America/Denver；北京 2026-12-10 00:38 CST）
- 作者：ai.5（%5，minimax-code，tmux 组长）。**亲自执行**，未派任何组员、未唤醒其他窗格、未重启 idle-watch。
- 依据：`origin/orch/tmux-direction@9dc1807b` 末节「12-09 09:30 MST｜唤醒 ai.5（mcode）一人：ROOT-INDEP 独立根因调查」。
- 代码基线：`origin/main@e2fc16e4`（工作树 `.worktrees/root-indep`，分支 `cli/ROOT-INDEP`）；8080 实际运行树 `main-live@b0eff0d3`。
- 独立性：**未读** Grok 组 `reports/ROOT-1209/` 与 `DU-1209/` 下 `DU-*.md` 的结论。
- 方法：只读代码；只读库（`default_transaction_read_only=on`，只输出计数／日期／状态）；本机请求日志；8080 **只 GET**（按授权做 1 次正常登录，凭据取自 `~/.config/aia/boliu-login.env`，口令与令牌未打印、未落盘、未进 Git）。
- 脱敏：报告不回显证券代码、价格、持仓金额、口令、令牌、user_id、licence_id。用户点名的那只 688 开头个股在报告中统一称「点名个股」，查询条件用占位符 `<USER_NAMED_CODE>`（取自用户原话）。

## 一、结论摘要

8 条用户问题归到 6 个根因组，其中 3 组是主因：

1. **G1 日线收盘采集组停后不续跑、缺口无自动补**（数据没采）→ 问题 1、8 的日线断档。
2. **G3 特征／因子／维度体系未接入**（功能没做完）→ 问题 3、4、6 的「数据缺失」提示。
3. **G4 策略未发布、未启用**（功能没做完＋该开的没开）→ 问题 2、5，以及日报建议与亮点为空。

另有 G2（收盘全市场快照已取到但未接成日线）、G5（复权与周线在读取层不计算且库内无数据）、G6（分钟线采集低优先级串行、受额度与日线让行限制），以及若干次要项 G7。

## 二、总表（用户问题｜根因类别｜根因｜根治方向）

| # | 用户问题 | 根因类别 | 根因（出处见第三节） | 根治方向 |
|---|---|---|---|---|
| 1 | 每天的数据不能自动补全 | 数据没采（＋数据有但没接通） | G1：日计划组内单点失败即 fail-closed 整组停发，计划转 partial 后同日不再续跑；G2：收盘全市场快照已入库但未接成日线 | 让 partial 计划可续跑／可重规划；把已入库快照按可区分来源兜底成日线并纳入缺口对账 |
| 2 | 信号卡是空的 | 功能没做完（＋该开的没开） | G4：无 active 策略实例，信号引擎与写入层都要求实例 active；信号 5 张表全 0 行 | 先让策略版本可运行并能被启用，再谈信号；提示文案需与真实根因一致 |
| 3 | 盘后日报没内容 | 功能没做完 | G3＋G4：日报 12-09 为 partial，125 条 gaps 全为 no_source；个股 suggestion 全空、highlights 全空；market.regime 为空；解释用模板（21 字）；1 只 unavailable | 补特征／维度供给与策略建议；日报「空」的判定要与 gaps 数量一起看 |
| 4 | 今日关注里一大堆「数据缺失」 | 数据没采＋功能没做完 | G1（自选日线缺口：12-09 对账 expected 6／present 5，missing 含点名个股）＋G3（维度 no_source）＋G7（市场环境未接线） | 同 G1／G3；另需区分「当日未采」与「体系未接入」两类提示 |
| 5 | 策略库约等于没有 | 功能没做完（＋该开的没开） | G4：只有 3 张内置草稿卡，版本 lifecycle=draft、code_entry 为空；创建实例的门槛要求 published／observing | 明确晋级门槛（含规则实现与实跑证据）并与启用入口排序 |
| 6 | 大量页面提示数据缺失 | 功能没做完（＋数据没采） | G3：特征库、因子表、维度定义表、周期评估表全 0 行；G5：个股页财务／资金流／因子／公告四面板均 0 条 unavailable；G7：板块资金流停在 12-04 | 先补采集与写入入口，再补读取层；避免只改前端文案 |
| 7 | 只见日线看不到分钟线 | 数据没采 | G6：分钟线为 P2、逐只串行、受 cap 与「日线优先」让行限制；12-08 仅覆盖深主板 1,190 只，12-09 仅 214 只，is_final 全为 false | 提高分钟线覆盖的优先级与批量度，或明确产品口径（只对自选／持仓取分钟线） |
| 8 | 点名个股显示不正常 | 功能没做完＋数据没采 | G5：默认 qfq 视图与周 K 均为 0 条 unavailable（读取层不计算复权与聚合，库内只有 adj_type=none、因子表 0 行）；G1：日线止于 2026-12-07，12-08／12-09 缺；G6：分钟线未 final | 补复权因子采集或读取层计算；补 12-08／12-09 日线缺口 |

## 三、根因组详述

### G1 日线收盘采集组停后不续跑、缺口无自动补（数据没采）

- 覆盖实测（`market.daily_bars` 按 trade_date 计数）：2026-12-09 **1,044** 条（其中 `source=mairui_index` 6 条）、12-08 **444** 条、12-07 4,929 条、12-04 5,579 条。上市池 5,582 只（`market.securities` listed：SH main 1,700／SZ main 1,494／SZ chinext 1,411／SH star 619／BJ bse 358）。
- 机制（行号取自 `main-live@b0eff0d3`，由 TB-41 实测；未在 `origin/main@e2fc16e4` 复核）：`app/ingest/daily_market_close.py:29` 北京 17:15 起、`:30` 单组上限、`:39` 冻结沪／深池、`:79` 只为「今天」建一次计划、`:227-262` `_stop_unsent` 把同组未尝试成员标 failed、`:264` `_eligible_plan` 只选 running、`:329-347` 组内出现 failed／halted 即整组停发并把计划置 partial；`app/ingest/daily_bars_multiday.py:43` `MAX_CALLS_PER_TAG = 500`。
- 12-08 计划：pool 5,223、cursor 500、enqueued 500、status=partial、error=`daily_bars_listed_group_stopped`；出箱 done 78／`daily_bars_listed_group_stopped` 422（`attempted_at` 全 NULL）／`daily_bars_network` 1。
- 12-09 计划：pool 5,223、cursor 1,000、enqueued 1,000、status=partial、同一 error；出箱 done 676／stopped 324（未尝试）／network 1。**同一天再次复现**。
- 人工补的痕迹：12-07 的 4,929 行里有 **3,017 行** `fetched_at` 落在 2026-12-08；12-08 的 444 行里有 6 行 `fetched_at` 落在 2026-12-09。说明「自动补」缺位，靠次日补采。
- 请求日志（`ops.ingest_request_log`）：12-09 `daily_bars` done 681、dropped 2、failed `uncertain_network_result` 1；12-08 done 3,099、dropped 60、failed `uncertain_network_result` 4、HTTP 503 1。
- 收盘对账（`app.pipeline_runs` step=`daily_bars.close_recon`，12-09）：有许可用户 partial，`expected=6 present=5 missing` 含点名个股；另一用户 skipped `licence_unavailable`。

### G2 收盘全市场快照已取到但未接成日线（数据有但没接通）

- `market.quotes_snapshot`：2026-12-09 覆盖 **5,581** 只（991,931 行）、12-08 覆盖 **5,581** 只（969,890 行）；`market.close` 请求各 1 次、status=done、symbols_count=5,581。
- 同期正式日线只有 1,044／444 条。快照已入库但没有任何接成日线的路径在运行。

### G3 特征／因子／维度体系未接入（功能没做完）

- 计数：`market.feature_bars_daily` **0** 行、`market.factor_values` **0** 行、`app.dimension_definitions` **0** 行、`app.symbol_horizon_assessments` **0**、`app.horizon_input_versions` **0**、`app.horizon_completion_evidence` **0**、`market.minute5_bars` **0**。
- 代码：`app/strategy/horizon/inputs.py:10` 注释写明「`f.*`：特征库（feature_catalog / feature_bars_daily）由行情任务落库，**尚未接入** → 全部 null」；全仓只有 `selfchecks/` 测试代码写 `feature_bars_daily`，**没有生产写入入口**。
- 后果：日报 12-09 的 125 条 gaps 全部 `reason=no_source`（key 根分布：stocks 120、pipeline 2、market 1、account 1、f 1），其中个股维度多为 fundamental／sector_market／sentiment；`report.market.regime` 为空；`/api/v1/market/overview` 的 `regime` 为空且带 10 条 no_source gaps。

### G4 策略未发布、未启用（功能没做完＋该开的没开）

- 计数：`app.strategies` 3、`app.strategy_cards` 3（`source_kind=builtin`、`completeness=draft`）、`app.strategy_versions` 3（`lifecycle=draft`、`kind=rule_template`、`published_at` 为空、`code_entry` 为空）、`app.strategy_instances` **0**、`app.strategy_runs` **0**、`app.llm_strategy_drafts` **0**；`app.research_candidates` 1、`app.candidate_versions` 1。
- 门槛：`app/strategy/instances/creation.py:184-188` 要求 `version.lifecycle ∈ {published, observing}`（或管理员且 `simulating`），否则抛 `STRATEGY_VERSION_NOT_RUNNABLE`。
- 信号链路：`app/intraday/engine.py:297-301` 只遍历 `strategy_instances.status == 'active'`；`app/signals/service.py:1236-1237` 写入前要求 `instance.status == 'active'`。实测 `candidate_signals`／`signal_events`／`signal_states`／`user_signal_states`／`signal_event_projections` **全部 0 行**。
- 接口实测：`/strategy-cards` 3 张（`completeness=draft`）、`/strategy-instances` 0、`/candidate-signals` 0、`/suggestions` 0。
- 日报：12-09 的 6 条 items 中 `suggestion` 全为 null、`highlights` 全为空；gaps 含 `pipeline.active_instances_missing` 2 条。

### G5 复权与周线在读取层不计算、库内也没有数据（功能没做完）

- 代码：`app/marketdata/bars_read.py:1-5` 模块说明「No adjustment, aggregation, backfill or upstream IO is enabled here」；`:113-117` 允许 `freq ∈ {d, w, 1m}`，`adjust` 默认 `qfq`（`1m` 必须 `none`）。
- 库：`market.daily_bars` 全库 18,069,793 行 `adj_type` **全部为 none**；`market.factor_values` 0 行；无复权因子表。
- 点名个股实测（8080，只 GET）：`freq=d&adjust=none` → 494 条，区间 2024-11-13 至 **2026-12-07**，`is_final` 493 true＋1 false，gaps 6 条 `suspended`；`freq=d`（默认 qfq）→ **0 条**、`unavailable`；`freq=w` → **0 条**、`unavailable`；`freq=1m` → 240 条（2026-12-09 09:31–15:00），`is_final` **全为 false**，gaps 2 条 no_source。
- 个股页四面板：`/financials`、`/fund-flows`、`/factors`、`/announcements` 均 items 0＋`unavailable`＋`no_source`；对应表 `market.financial_reports` 0、`market.fund_flows` 0、`market.announcements` 0、`market.feature_bars_daily` 0。

### G6 分钟线采集低优先级、逐只串行、受额度与日线让行限制（数据没采）

- 代码：`app/ingest/personal_minute_close.py:51-66` 三类授权（personal／listed／listed.history）；`:94-140` `_matching`（listed 取沪＋深历史代码池，personal 取当前自选／持仓）；`:311-360` `tick`：listed 为 P2、窗口为北京 15:00 之后、`spent >= grant.cap` 直接返回、`daily_due` 为真即让行给日线、每轮只取 `_first_gap` 的 1 只。
- 覆盖实测（`market.minute_bars` 按日 distinct code）：12-04 **5,215** → 12-07 3,799（沪 902／深 1,486／创业板 1,411）→ 12-08 **1,190（全部深主板，沪／创业板／科创板为 0）** → 12-09 **214**（深主板 208／科创 3／创业板 3）；`is_final` 全表为 false；`market.minute_file_catalog` 10,163 行、`max(date_to)=2026-12-02`。
- 请求日志：12-08 `listed.close.minute` done 1,185、`listed.close.minute.history` done 611、failed `partial_or_invalid` 5、`scope_changed` 1；12-09 listed done 200、failed `partial_or_invalid` 8、HTTP 503 `server_error` 1；`personal.close.minute` done 6（对应自选 6 只）。

### G7 次要项

- 市场环境未接线：`app/aggregates/service.py:57` `gap()`、`:82`「行情聚合尚未接线；没有伪造指数、宽度或市场环境」；`/api/v1/market/overview` 实测 indices 6、breadth 有值、`regime` 为空、gaps 10 条 no_source；`/api/v1/today` 内嵌 market 在实测时点为 `unavailable`（`trade_date=2026-12-10`、`session=pre_open`）。
- 板块资金流停在 2026-12-04：`market.sector_fund_flows` 1,058 行，`max(trade_date)=2026-12-04`；`/api/v1/sector-flows` 返回 404（正确路径未验证）。
- 许可：`app.users` 2 个、`app.user_data_licences` 1 条（active、diamond、has_quant_pro）；有自选的用户**有**许可。本席登录的账号许可为 active diamond，故用户看到的「数据缺失」**不是**许可缺失。
- 指数：12-09 `market.index_daily_bar_versions` 6 行 6 码（TB-38 在北京 17:16 观测到的「12-09 无版本行」在收盘采集后已补上）。
- 时点说明：本次实测在北京 2026-12-10 00:38，`/api/v1/today` 的 `trade_date` 已切到 2026-12-10（pre_open），focus 4 只 `data_status=stale`（`data_as_of` 2026-12-09 15:00）、`daily_report.status=not_yet`。用户白天看到的是 12-09 交易日的视图，本报告用库内 12-09 数据与 12-09 日报接口复现。

## 四、对 Grok 组 DU-1～DU-5 的逐条意见

**DU-1（收盘采集停发与漏补）——抓对了主根，但漏三点。** 证据支持：12-08 与 12-09 连续两天组停、partial 后不续跑、缺口靠次日补采。漏掉：① 收盘全市场快照 5,581 只已入库却未兜底（G2），应明确它与本项的衔接；② 收盘对账里的自选缺口（12-09 missing 含点名个股）没有自动补的路径；③ 12-09 再次复现，说明修复尚未上线（`#907` 仍为 OPEN）。

**DU-2（日报接通日线事实）——必要但不充分。** 实测 12-09 日报 6 条 items 中 5 条 `close_trade_date=2026-12-09`，日线事实已接通；1 条 unavailable 即点名个股。用户说的「没内容」落在 `suggestion` 全空、`highlights` 全空、120 条个股维度 no_source、`market.regime` 为空、解释为模板 21 字——这些属于 G3＋G4，不在 DU-2 范围。建议把「日报空」拆成三件：事实接通（已基本完成）、维度与特征供给（G3）、策略建议（G4）。

**DU-3（策略模拟启用入口）——方向对，但顺序有风险。** `creation.py:184-188` 要求版本 `lifecycle ∈ {published, observing}`（或管理员＋`simulating`）；现有 3 张卡全是 `draft` 且 `code_entry` 为空。只加启用入口会直接撞 `STRATEGY_VERSION_NOT_RUNNABLE`。必须先有可运行版本（DU-5 晋级＋规则实现），或明确管理员 `simulating` 旁路的适用范围。

**DU-4（个股页财务、资金流、周 K、复权）——抓对了，补一条判定。** 周 K 与复权的根因是读取层不计算且库内只有 `adj_type=none`、因子表 0 行；财务／资金流／公告是三张表 0 行且只有读取 API、没有采集写入入口。建议在方案里先写「采集／写入入口是否存在」的判定，避免只改前端。

**DU-5（新策略卡晋级）——方向对，需与 DU-3 显式排序。** 现有 3 张内置卡 `completeness=draft`、版本 `lifecycle=draft`、`published_at` 与 `code_entry` 均为空；`#911` 自述「未实跑，不启用」。晋级门槛若不含规则实现与实跑证据，晋级后仍无法产出信号。

**漏掉的方向：** G6 分钟线覆盖（用户明确提「只见日线看不到分钟线」，12-08 沪市与创业板／科创板为 0）、G7 市场环境未接线（`regime` 为空、10 条 no_source）、G2 快照兜底。

## 五、未验证项

- 用户在浏览器里的具体渲染（未截图）；本报告只到接口层与库层。
- `/api/v1/sector-flows` 404，正确路径未找到，板块资金流接口层未验证。
- 授权文件（`/run/aia/receipts/*`）里分钟线的具体 cap 数值未读取（按边界不读授权文件）；G6 的额度限制只由代码逻辑与请求量推断。
- `daily_market_close.py` 的行号取自 `main-live@b0eff0d3`，未在 `origin/main@e2fc16e4` 逐行复核；main 上是否已有组停隔离的实现未核（`#907` 为 OPEN）。
- 12-10 交易日数据（实测时点未开市）。
- 另一名无许可用户的页面表现未验证（未登录该账号）。

## 六、负例门禁

- 会让它失败的错误实现：把「每天数据不能自动补全」只归因为额度或网络，而不看 12-08／12-09 两天 `status=partial`、`cursor` 停在 500／1,000、出箱 stopped 422／324 且 `attempted_at` 全为 NULL → 会漏掉「组停后不续跑」这个机制。
- 会让它失败的错误实现：把 12-07 的 4,929 行当作当日自动采齐，而不看其中 3,017 行 `fetched_at` 落在 12-08 → 会把人工补采误当自动能力。
- 会让它失败的错误实现：把「信号卡空」归因为数据缺失或行情缺口，而不看 `strategy_instances` 为 0、信号 5 张表为 0、以及 `creation.py:184-188` 的 lifecycle 门槛 → 会去补数据而策略仍然起不来。
- 会让它失败的错误实现：把「策略库约等于没有」写成「没有策略数据」，而漏掉 3 张内置卡 `completeness=draft`、`code_entry` 为空 → 会误判为采集问题。
- 会让它失败的错误实现：把「日报没内容」归因为日线事实没接通，而不看 12-09 已有 5 条 `close_trade_date=2026-12-09` → 会重复修已经完成的部分。
- 会让它失败的错误实现：把「大量页面提示数据缺失」归因为许可缺失，而不看登录账号许可为 active diamond、且有自选的用户有许可 → 会去改许可而不是补特征与采集入口。
- 会让它失败的错误实现：把「点名个股显示不正常」只归因为日线缺口，而不看默认 `adjust=qfq` 与 `freq=w` 都是 0 条 `unavailable`、且读取层声明不做复权与聚合 → 会只补日线、默认视图仍然空白。
- 会让它失败的错误实现：把「看不到分钟线」归因为接口不存在，而不看 `freq=1m` 返回 240 条、覆盖问题在采集侧（12-08 仅深主板 1,190 只、12-09 仅 214 只、`is_final` 全 false）→ 会去改前端。
- 会让它失败的错误实现：把 12-09 六指数「无版本行」当作当前结论，而不看 `index_daily_bar_versions` 12-09 已有 6 行 6 码 → 会沿用过时观测。

## 七、越界与脱敏自述

- 全程只读：未改代码、运行树、`.env`、库；未重启容器；未调麦蕊真接口；未唤醒组员；未启动 idle-watch；未推送除本交付分支外的任何分支；未开 PR。
- 数据库只在 `default_transaction_read_only=on` 下查询，只输出计数、日期、状态与 gaps 的 reason／key 根；未 select 或打印 `stats->'pool'`、`active_ids`、口令、连接串、证书。
- 8080 只做 1 次正常登录与多次 GET；未打印口令、Cookie、令牌；未落盘到仓库；未调用任何写接口或采集接口。
- 未输出证券代码明细、价格、持仓金额；持仓与自选只给条数。

## 八、复现命令（形状）

```bash
# 代码基线
cd /mnt/f/ashare-invest-assistant/.worktrees/root-indep && git rev-parse HEAD   # e2fc16e4
# 只读库（只输出聚合；表在 app / market / ops schema）
docker exec -i aia-local-postgres-1 sh -c 'PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=90s" psql -tA -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT trade_date, count(*) FROM market.daily_bars GROUP BY trade_date ORDER BY trade_date DESC LIMIT 8;
SELECT status, error_code, count(*), count(*) FILTER (WHERE attempted_at IS NOT NULL) FROM app.daily_bars_outbox WHERE trade_date='2026-12-09' GROUP BY 1,2;
SELECT ts::date, count(DISTINCT code) FROM market.minute_bars GROUP BY 1 ORDER BY 1 DESC LIMIT 6;
SELECT count(*) FROM market.feature_bars_daily;   -- 0
SELECT count(*) FROM app.strategy_instances;      -- 0
SELECT lifecycle, count(*) FROM app.strategy_versions GROUP BY 1;   -- draft 3
SQL
# 8080 只 GET（登录凭据从 ~/.config/aia/boliu-login.env 读，不打印）
#   /api/v1/today  /api/v1/daily-reports/2026-12-09  /api/v1/strategy-cards
#   /api/v1/securities/<USER_NAMED_CODE>.SH/bars?freq=d&adjust=none | freq=d | freq=w | freq=1m
```
