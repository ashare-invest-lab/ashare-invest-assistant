# 麦蕊取数审计与交接重点 · 2026-12-08

> 编排者 2026-12-08 04:50 MST 核对后提交（用户 t1919 要求）。草稿由 box Codex L4 读代码写成，编排者抽查了行号与红线（全文无真实代码、无证书）。下面先给一页纸，细节在后面各节。

## 〇、给接手人的一页纸（Grok 组、tmux 组都先读这里）

**一句话：** 本机取麦蕊数据最不合理的是「出了事靠一次性脚本逐只补」，以及「有脚本绕开正式出口、拿证书另走一条网卡直连」。全市场快照 api-245 其实已经接进 ingest（盘中每分钟、收盘 15:05–17:00 一槽），不是只有探针，但它只写 `market.quotes_snapshot` 观察表，不写正式日线。

**P0（直接影响每天能用）：**
1. **A 冻结后靠临时脚本续跑**：12-07 HALT 清闩后 2380 只被冻结，只能手写 `docker exec … python -c` 内联循环（S2）逐只调 api-247 补，跑了 6 小时以上。改法：在正式父计划和 multiday 计划器里加「批准清闩后自动对账续跑」，删掉 S2 内联循环和两个 apply.sh 的重复逻辑（见三-A、五-3）。
2. **B 收盘快照没用来判断「今天缺什么」**：已有一次全市场收盘观察，却没进当日覆盖对账。改法：对账 CLI 同时列「收盘观察可用 / 正式日线已齐 / 明确停牌 / 冻结未发」，先用观察给缺口排优先级；快照能否直接写成正式日线，要等 DIR-SNAP-FALLBACK 那 1 次真调比对、架构裁定后再说（见三-B、五-2、五-4）。
3. **C 同证书另绑网卡直连**：`F:/workspace/team/runtime/G-DATA-D2C/` 把解封证书拷到 Windows 临时文件、绑定另一网卡直连麦蕊，绕过出口锁、预算、HALT 和回执，还有同证书多 IP 触发 103 的风险（2 个 IP 阈值未验证）。改法：退役这类脚本，诊断一律走维护 CLI → ingest 单出口（见三-C、五-1）。

**P1：** D 三份股票名单（api-1/274/285）要 3 次请求，现行许可只批 1 次，18:00 名单交付实际被拦、零发；需架构先裁定授权口径，再改为逐份预留、删掉锁内 sleep 60 秒和临时证书落盘（见三-D、五-5）。

**P2：** E 个人盘中报价每 15 秒全量刷新，与全市场每分钟快照可能重叠，先只读计数再决定是否收窄（见三-E）。

**防再犯卡口（只出方案）：** 建 `docs/mairui/endpoints.yaml` 接口登记清单 + `scripts/ci/check_mairui_endpoints.py`：未登记的麦蕊路径、有已登记批量替代却逐只循环、没写每日调用量估算、仓内脚本绕开正式出口直连，CI 一律失败（见第六节）。

**合理、不用动：** 正式日线逐只 api-247（官网无跨股正式日线接口）、指数、板块资金流、分钟线、财务、复权、个股资金流的现行取法（见第四节）。

**tmux 组能做的：** 只读列清单、只读计数比对（五-1/2/4/6/7 中标 tmux 的部分），在 cli/ 分支提交；状态迁移、限额、消费者改动由 Grok 组后端做。


## 一、结论

12 月 7 日需要人工组织 2,380 只补采，直接原因是清闩冻结了旧回填队列，现有例程没有把这批缺口安全接回；当日正式日线仍须向历史接口逐只确认。
本机已经有定时全市场快照，一次可供全市场观察。它能证明盘后有成交，不能凭此把 2,380 个正式日线缺口记为已补。
P0 先收掉 Windows 另绑网卡直连和临时补采编排，把对账、限额内续跑、正式读口验收接回原有 ingest。保留人工清 HALT。
三份主数据名单需要三次 HTTP，当前授权只准一次，代码实际拦截。指数、板块、分时、财务各有自己的口径和触发条件，不能套用全市场报价替代。

## 二、盘点总表

**证据边界。** 代码行号取自只读检出 `07c44512`。8080 运行树为 `9414a265`，差 47 个提交；取数目录一致据编排者核对。本审计没有读取运行环境。现场来源为 `/workspace/team/runtime/mairui-audit-1208/facts-user-machine.md`（下称“现场”）。能力来源为 `/workspace/team/reports/MAIRUI-API-FULL-AUDIT-1201.md`（下称“1201”）§2、§3、§5。1201 的“已接/仅探针”是旧版本清单，下面按当前调用链重判。兜底评估为 `/workspace/team/runtime/mairui-audit-1208/DIR-SNAP-FALLBACK.md`（下称“快照评估”）。接口均省略主机和认证段。时刻均为北京，现场进度另标 MST。表中“定时”表示代码能触发，实发还取决于交易日、开关、本人许可、执行卡和停止状态。

**谁排、谁发。** Compose 启动三个 Python 模块 `deploy/compose/docker-compose.yml:181`、`deploy/compose/docker-compose.yml:226`、`deploy/compose/docker-compose.yml:286`。beat 每 15 秒跑间隔任务和钟点槽，Redis 去重入队，worker 取出执行。实现见 `src/backend/app/workers/beat.py:16`、`src/backend/app/workers/jobs.py:102`、`src/backend/app/workers/jobs.py:485`、`src/backend/app/workers/jobs.py:556`、`src/backend/app/workers/jobs.py:637`、`src/backend/app/workers/jobs.py:679`。Compose 注释虽写 Celery beat，实际排程入口是这些函数。现场有 beat/worker/ingest 容器，WSL 无 crontab。ingest 另有自己的循环；启用麦蕊日线时每秒让出再调度，维护轮默认 15 秒，见 `src/backend/app/workers/ingest.py:457`、`config/ingest.yaml:26`。行情 15 秒、全市场 60 秒、Pro 两档 60/300 秒是配置；后两档不能据此推定每只每分钟实发，`tier2_enabled: false` 属到期降级配置。见 `config/realtime.yaml:5`、`config/realtime.yaml:38`。

|编号|数据|接口与编号（1201）|上游粒度|触发|代码位置|是否合理|
|---|---|---|---|---|---|---|
|U-01|个人例行未复权日线|/hsstock/history/{code}/d/n · api-247|每只每个连续日期页一次；当日一页|交易日 17:15，15 分钟投递窗口，worker 登记、ingest 发|src/backend/app/workers/jobs.py:566、src/backend/app/marketdata/daily_bars.py:1383、src/backend/app/ingest/daily_bars.py:120、src/backend/app/ingest/daily_bars.py:764|正式价取法合理；恢复见第三节|
|U-02|全上市沪深当日缺口|同 U-01 · api-247|全池筛缺，按只发；每组上限 500 页|ingest 从 17:15 后有效个人例行派生日计划；回填避让至 17:45，22:45 起不启动|src/backend/app/workers/ingest.py:316、src/backend/app/ingest/daily_market_close.py:79、src/backend/app/ingest/daily_market_close.py:371、src/backend/app/ingest/daily_bars_schedule.py:25、src/backend/app/ingest/daily_bars_multiday.py:43|已有自动计划；整组停后接续不足|
|U-03|沪深历史回填、缺口复查|同 U-01 · api-247，st/et|每只每段缺失交易日分页；入队数量不等于 HTTP 实发数|手工 daily-bars-backfill / daily-bars-multiday；另有 ingest 按批准历史订单、空闲窗口续排|src/backend/app/cli/daily_bars_backfill.py:110、src/backend/app/cli/daily_bars_multiday.py:44、src/backend/app/ingest/daily_bars_multiday.py:264、src/backend/app/workers/ingest.py:324、src/backend/app/ingest/daily_history_continuation.py:184|合理；保留已付费请求保护|
|U-04|指定事件的日线核验与恢复|同 U-01 · api-247|SE1 一只一天；恢复按批准范围登记|手工 daily-bars-se1；daily-bars-recover 只支持指定事件日；daily-bars-gaps 和 daily_market_close 状态查询零外呼|src/backend/app/cli/daily_bars_se1.py:405、src/backend/app/cli/daily_bars_recover.py:47、src/backend/app/cli/daily_bars_gaps.py:1、src/backend/app/cli/daily_market_close.py:14|限定用途合理，不能作每日全市场恢复器|
|U-05|全市场实时报价、收盘观察|/hsrl/ssjy/all · api-245|一次全市场，按主数据匹配；库内 200 行分组|自动 ingest，上午/下午连续交易时段至少隔 60 秒；收盘 [15:05,17:00) 一个日槽|src/backend/app/workers/ingest.py:148、src/backend/app/marketdata/realtime_collect.py:713、src/backend/app/marketdata/realtime_close.py:127、src/backend/app/marketdata/realtime_close.py:182|合理；冷启动和正式价边界见第三节|
|U-06|个人盘中报价|/hsrl/ssjy_more · api-248|每位用户已上市持仓与自选去重，每组 ≤20|盘中每 15 秒一轮，个人轮先于全市场轮|src/backend/app/marketdata/realtime_collect.py:53、src/backend/app/marketdata/realtime_collect.py:416、src/backend/app/marketdata/realtime_collect.py:601、src/backend/app/marketdata/realtime_collect.py:698|已批量；与同证分钟快照有交集，见第三节|
|U-07|BJ 日线证据、仅价格路径|/bj/history/{code}/d/{adjust} · api-297|每只每页；与沪深分池|daily-bars-bj 手工预览／采证／价格专项；ingest 当日 [17:45,22:45) 有条件推进|src/backend/app/ingest/daily_bars.py:106、src/backend/app/cli/daily_bars_bj.py:50、src/backend/app/cli/daily_bars_bj.py:332、src/backend/app/cli/bj_listed_prices.py:110、src/backend/app/ingest/bj_market_close.py:86、src/backend/app/marketdata/bj_price_write.py:199|专项分开合理；量额为空的价格行不能报完整量价|
|U-08|指数目录|/hsindex/list · api-251|一次整份目录|基准维护按需取；优先复用可用目录回执|src/backend/app/ingest/index_bars.py:43、src/backend/app/ingest/index_bars.py:310、src/backend/app/ingest/benchmark_close.py:213|合理|
|U-09|指数收盘|/hsindex/history/{code}/d · api-254|每个指定指数一次区间，当日可带前一交易日|ingest 17:10 后的合格交易日；需授权，避让个人例行，17:15–17:30 另查例行已结算；目录加基准最多两发|src/backend/app/workers/ingest.py:370、src/backend/app/ingest/benchmark_close.py:37、src/backend/app/ingest/benchmark_close.py:118、src/backend/app/ingest/benchmark_close.py:193、src/backend/app/marketdata/index_bars.py:10|合理；股票快照不能给指数历史|
|U-10|行业资金流|/hibk/zjhhy · api-113|一次全部行业|交易日 15:40 起 ingest 每维护轮择一个缺口；sector_close 模块 CLI 可执行一次或本地重放|src/backend/app/workers/ingest.py:364、src/backend/app/marketdata/sector_fund_flows.py:32、src/backend/app/ingest/sector_close.py:209、src/backend/app/cli/sector_close.py:25|合理|
|U-11|概念资金流|/hibk/gnbk · api-114|一次全部概念|同 U-10；两类合计最多两发，已有回执先投影 market.sector_fund_flows|src/backend/app/marketdata/sector_fund_flows.py:34、src/backend/app/ingest/sector_close.py:225、src/backend/app/ingest/sector_close.py:296|合理；两个维度没有同义单接口|
|U-12|当日分钟线|/hsstock/today/{code}/1 · api-367|一只一次取当日分钟序列|minute-bars-backfill 手工；ingest 个人 [17:50,17:58)，上市池 15:00 后授权、空闲且日线优先|src/backend/app/ingest/minute_bars_today.py:43、src/backend/app/cli/minute_bars_backfill.py:72、src/backend/app/ingest/personal_minute_close.py:48、src/backend/app/ingest/personal_minute_close.py:338、src/backend/app/workers/ingest.py:380|合理；先查完整分钟格和已发记录|
|U-13|历史 1 分钟|/hsstock/pro/history/{code}/1/n · api-337|单只区间 st/et；通用规划按缺槽、行数上限分页|上市池历史执行卡，跨日续采需空闲及交易日历证明；复用历史采集器|src/backend/app/ingest/minute_bars_history.py:128、src/backend/app/ingest/minute_bars_history.py:345、src/backend/app/ingest/personal_minute_close.py:66、src/backend/app/ingest/personal_minute_close.py:322、src/backend/app/ingest/personal_minute_close.py:425|按缺口合理；深历史另评 api-347，仍逐只|
|U-14|分红送转事件及复权依据|/hscp/jnfh/{code} · api-38|上游每只一包；本地模块零外呼|采样见探针；业务侧用同证、在查询时点可见的原始回执校验、投影事件、核对复权；未找到定时生产下载器|src/backend/app/ingest/adjusted_jnfh_package.py:27、src/backend/app/ingest/adjusted_jnfh_package.py:188、src/backend/app/ingest/adjusted_jnfh_package.py:394、src/backend/app/ingest/adjusted_events.py:37|复用合理；该接口给事件，不能视为现成复权因子|
|U-15|原始利润表|/hsstock/financial/income/{code} · api-256|每个获批证券一发|income-statement-raw capture 手工；有范围、时窗、调用余额，无每日定时|src/backend/app/cli/income_statement_raw.py:54、src/backend/app/ingest/income_statement_raw.py:234、src/backend/app/ingest/income_statement_raw.py:348|受限采证合理，不能报全市场三表已覆盖|
|U-16|财报回执与时点版本|同 U-15 · api-256|按回执入版本、按许可及可见时间读；零发|采证交付与业务查询|src/backend/app/marketdata/financial_report_receipts.py:247、src/backend/app/marketdata/financial_report_receipts.py:392、src/backend/app/marketdata/owned_financial_versions.py:115|合理；不要给两个读写层各排下载|
|U-17|个股资金流|/hsstock/history/transaction/{code} · api-273|一只一次 st/et 覆盖获批 20 个开市日|fund-flow-raw capture 手工；read 只读；命中原回执即返回|src/backend/app/cli/fund_flow_raw.py:54、src/backend/app/ingest/fund_flow_raw.py:244、src/backend/app/ingest/fund_flow_raw.py:270、src/backend/app/ingest/fund_flow_raw.py:362|合理；排行和单日明细不是该区间序列|
|U-18|沪深股票名单|/hslt/list · api-1|一次全表|交易日 18:00 名单交付计划，当前预算门拦截|src/backend/app/workers/jobs.py:575、src/backend/app/master/daily_delivery.py:38、src/backend/app/ingest/daily_lists.py:43|接口合理，交付受阻|
|U-19|京市名单|/bj/list/all · api-274|一次全表|同 U-18|src/backend/app/ingest/daily_lists.py:43、src/backend/app/ingest/daily_lists.py:404|同 U-18|
|U-20|科创名单|/kc/list/all · api-285|一次全表|同 U-18|src/backend/app/ingest/daily_lists.py:43、src/backend/app/ingest/daily_lists.py:286|同 U-18|
|U-21|名称、上市及风险状态快照|U-18 至 U-20 · api-1/274/285|三份已完成数据一次交付，投影零发|18:00 意图，60 秒交付扫尾；18:00 与次日 07:30 的交易所名单任务另走主数据来源|src/backend/app/master/mairui_snapshot.py:89、src/backend/app/master/mairui_snapshot.py:121、src/backend/app/master/daily_delivery.py:240、src/backend/app/ingest/vendor_lists.py:94、src/backend/app/workers/jobs.py:491、src/backend/app/workers/jobs.py:537、config/securities.yaml:10|复用合理；注入 fetch_results 的对账接口本身不证明另有 HTTP 循环|
|U-22|许可验证|/tcalendar/list/{year} · api-342|当前北京年份一次|用户绑定／请求测试后，由 ingest 消费验证意图；每小时验证上限 5|src/backend/app/ingest/verify_licence.py:4、src/backend/app/ingest/verify_licence.py:69、src/backend/app/workers/ingest.py:341、config/ingest.yaml:58|合理；响应不写交易日历|
|U-23|交易日历|/tcalendar/list/{year} · api-342|每个去重年份一次|库函数支持今年和明年，未注册 beat/worker；calendar-seed 读取本地配置|src/backend/app/ingest/trading_calendar.py:208、src/backend/app/ingest/trading_calendar.py:311、src/backend/app/ingest/trading_calendar.py:353、src/backend/app/cli/calendar_seed.py:28|按年合理；单列覆盖监控，勿把验证次数算作更新|
|U-24|现场 S2 冻结后补日线|同 U-01 · api-247|2,380 个单码目标，每 200 个组成 CLI 批|一次性 docker exec 内联循环，再起监视进程|/workspace/team/runtime/mairui-audit-1208/facts-user-machine.md:7、src/backend/app/ingest/daily_bars_multiday.py:284|不合理的是外层补采编排；内层走正式 CLI|
|U-25|Windows 历史日线诊断|同 U-01 · api-247|一只一次|手工从容器取凭据，另绑网卡直连|F:/workspace/team/runtime/G-DATA-D2C/d2c_run.ps1、F:/workspace/team/runtime/G-DATA-D2C/d2c_history_once.py；现场第 10 行|不合理；绕过正式出口及总账|
|U-26|其他本机补采和验证|日线 api-247；个别验证脚本接口未验证|指定小清单或全上市清单|手工 apply、一次性探查|F:/workspace/team/runtime/dep1129h/backfill/apply.sh、F:/workspace/team/runtime/listed-apply/apply.sh、F:/workspace/team/cli-queue/done/**；现场第 11–13 行|正式 CLI 可留，自制排程／直发须收掉；需逐件核实|

**探针索引。** 下表一行一个接口，重复采样列在同一行。仅“另见 U-xx”的接口另有业务路径。探针入口是手工 `src/backend/probes/run_all.py:65` 或专项脚本。参数矩阵、压测频率与行情样本均不能作为每日运行证据。离线回放、mock、结果分析、通达信导入及 TB143 本地文件校验不增加麦蕊调用。

<details>
<summary>展开逐接口探针表（包括专项取证和重复性测试）</summary>

|编号|数据|接口与编号|粒度|触发|代码位置|是否合理|
|---|---|---|---|---|---|---|
|U-27|实时交易数据（券商数据源）|/hsstock/real/time/{code} · api-243|每只|手工探针|src/backend/probes/p01_realtime.py:10、src/backend/probes/p09_ratelimit.py:14、src/backend/probes/p10_stability.py:6、src/backend/probes/p11_gaps.py:833|仅探针，限验证；限频试验勿常驻|
|U-28|买卖五档盘口|/hsstock/real/five/{code} · api-244|每只|手工探针|src/backend/probes/p01_realtime.py:15|仅探针，限验证|
|U-29|实时交易数据（网络数据源）|/hsrl/ssjy/{code} · api-54|每只|手工探针|src/backend/probes/p01_realtime.py:19、src/backend/probes/p11_gaps.py:834|仅探针，限验证|
|U-30|实时交易数据（多股）|/hsrl/ssjy_more?stock_codes={codes} · api-248|多码一批|手工探针|src/backend/probes/p01_realtime.py:21、src/backend/probes/p10_stability.py:7|探针；业务另见 U-06|
|U-31|实时交易数据（全部 ｜ 券商数据源）|/hsrl/ssjy/all · api-245|全表／全市场截面|手工探针|src/backend/probes/p01_realtime.py:25、src/backend/probes/p12_code_lists.py:34、src/backend/probes/tb140_daily_bars.py:154|探针；业务另见 U-05|
|U-32|实时交易数据（全部 ｜ 网络数据源）|/hsrl/real/all · api-264|全表／全市场截面|手工探针|src/backend/probes/p01_realtime.py:28、src/backend/probes/p12_code_lists.py:35|仅探针，限验证|
|U-33|最新分时交易|/hsstock/latest/{code}/{period}/{adjust} · api-246|每只|手工探针|src/backend/probes/p02_kline.py:18、src/backend/probes/p11_gaps.py:926、src/backend/probes/tb140_daily_bars.py:150|仅探针，限验证|
|U-34|历史分时交易|/hsstock/history/{code}/{period}/{adjust} · api-247|每只|手工探针|src/backend/probes/p02_kline.py:21、src/backend/probes/p11_gaps.py:1002、src/backend/probes/p13_fin_pit.py:68、src/backend/probes/tb81.py:33、src/backend/probes/tb86_history.py:63、src/backend/probes/tb140_daily_bars.py:164、src/backend/probes/tb140_history_backfill.py:273|探针；业务另见 U-01；专项直发见第三节|
|U-35|最新分时交易（Pro版）|/hsstock/pro/latest/{code}/1/{adjust} · api-336|每只|手工探针|src/backend/probes/p02_kline.py:33、src/backend/probes/p10_stability.py:8|仅探针，限验证|
|U-36|历史分时交易（Pro版）|/hsstock/pro/history/{code}/1/{adjust} · api-337|每只|手工探针|src/backend/probes/p02_kline.py:34|探针；业务另见 U-13|
|U-37|完整历史分时交易（Pro版）|/hsstock/history/full/{stock_code}/{period}/{dividend} · api-347|每只|手工探针|src/backend/probes/p02_kline.py:43|仅探针，限验证|
|U-38|历史分时MACD（Pro版·1分钟）|/hsstock/pro/history/macd/{code}/1/{adjust} · api-355|每只|手工探针|src/backend/probes/p02_kline.py:46|仅探针，限验证|
|U-39|历史分时MACD|/hsstock/history/macd/{code}/{period}/{adjust} · api-265|每只|手工探针|src/backend/probes/p02_kline.py:49|仅探针，限验证|
|U-40|历史分时MA|/hsstock/history/ma/{code}/{period}/{adjust} · api-266|每只|手工探针|src/backend/probes/p02_kline.py:49|仅探针，限验证|
|U-41|历史分时BOLL|/hsstock/history/boll/{code}/{period}/{adjust} · api-267|每只|手工探针|src/backend/probes/p02_kline.py:49|仅探针，限验证|
|U-42|历史分时KDJ|/hsstock/history/kdj/{code}/{period}/{adjust} · api-268|每只|手工探针|src/backend/probes/p02_kline.py:49|仅探针，限验证|
|U-43|行情指标|/hsstock/indicators/{code} · api-263|每只|手工探针|src/backend/probes/p02_kline.py:51|仅探针，限验证|
|U-44|历史涨跌停价格|/hsstock/stopprice/history/{code} · api-250|每只|手工探针|src/backend/probes/p02_kline.py:53|仅探针，限验证|
|U-45|股票基础信息|/hsstock/instrument/{code} · api-249|每只|手工探针|src/backend/probes/p02_kline.py:55、src/backend/probes/p11_gaps.py:1001|仅探针，限验证|
|U-46|交易日历|/tcalendar/list/{year} · api-342|每年一表|手工探针|src/backend/probes/p02_kline.py:56、src/backend/probes/p11_gaps.py:824|探针；业务另见 U-22|
|U-47|资金流向数据|/hsstock/history/transaction/{stock_code} · api-273|每只|手工探针|src/backend/probes/p03_moneyflow.py:7、src/backend/probes/p10_stability.py:9、src/backend/probes/tb81.py:45|探针；业务另见 U-17|
|U-48|历史资金流向数据|/hsstock/history/transaction/{yyyyMMdd}/{stock_code} · api-353|每只|手工探针|src/backend/probes/p03_moneyflow.py:10、src/backend/probes/tb81.py:54|仅探针，限验证|
|U-49|主力净流入额排名|/higg/zljlr · api-117|全表／全市场截面|手工探针|src/backend/probes/p03_moneyflow.py:12|仅探针，限验证|
|U-50|主力连续净流入/流出|/hizj/lxlr · api-125|全表／全市场截面|手工探针|src/backend/probes/p03_moneyflow.py:13|仅探针，限验证|
|U-51|个股阶段统计|/hizj/ggjd/{n} · api-124|全表／全市场截面|手工探针|src/backend/probes/p03_moneyflow.py:14|仅探针，限验证|
|U-52|概念板块资金路线图|/hizj/bk · api-122|全表／全市场截面|手工探针|src/backend/probes/p03_moneyflow.py:15|仅探针，限验证|
|U-53|每日详情|/hilh/mrxq · api-78|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:9|仅探针，限验证|
|U-54|个股上榜统计|/hilh/ggsb/{n} · api-79|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:10|仅探针，限验证|
|U-55|机构席位追踪|/hilh/jgxw/{n} · api-81|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:11|仅探针，限验证|
|U-56|涨停股池|/hslt/ztgc/{day} · api-14|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:13、src/backend/probes/p11_gaps.py:1112|仅探针，限验证|
|U-57|跌停股池|/hslt/dtgc/{day} · api-15|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:13|仅探针，限验证|
|U-58|强势股池|/hslt/qsgc/{day} · api-16|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:13|仅探针，限验证|
|U-59|次新股池|/hslt/cxgc/{day} · api-17|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:13|仅探针，限验证|
|U-60|炸板股池|/hslt/zbgc/{day} · api-18|全表／全市场截面|手工探针|src/backend/probes/p04_lhb_pool_auction.py:13|仅探针，限验证|
|U-61|涨跌停表现|/hsstock/lup/limit/{stock_code} · api-292|每只|手工探针|src/backend/probes/p04_lhb_pool_auction.py:17|仅探针，限验证|
|U-62|集合竞价表现|/hsstock/lup/auction/{stock_code} · api-293|每只|手工探针|src/backend/probes/p04_lhb_pool_auction.py:18|仅探针，限验证|
|U-63|资产负债表|/hsstock/financial/balance/{code} · api-255|每只|手工探针|src/backend/probes/p05_fundamental.py:8、src/backend/probes/p11_gaps.py:960、src/backend/probes/p13_fin_pit.py:61|仅探针，限验证|
|U-64|利润表|/hsstock/financial/income/{code} · api-256|每只|手工探针|src/backend/probes/p05_fundamental.py:8、src/backend/probes/p11_gaps.py:954、src/backend/probes/p13_fin_pit.py:63|探针；业务另见 U-15|
|U-65|现金流量表|/hsstock/financial/cashflow/{code} · api-257|每只|手工探针|src/backend/probes/p05_fundamental.py:8、src/backend/probes/p11_gaps.py:960、src/backend/probes/p13_fin_pit.py:59|仅探针，限验证|
|U-66|财务主要指标|/hsstock/financial/pershareindex/{code} · api-258|每只|手工探针|src/backend/probes/p05_fundamental.py:8|仅探针，限验证|
|U-67|公司股本表|/hsstock/financial/capital/{code} · api-259|每只|手工探针|src/backend/probes/p05_fundamental.py:8、src/backend/probes/p13_fin_pit.py:64|仅探针，限验证|
|U-68|公司十大股东|/hsstock/financial/topholder/{code} · api-260|每只|手工探针|src/backend/probes/p05_fundamental.py:8|仅探针，限验证|
|U-69|公司十大流通股东|/hsstock/financial/flowholder/{code} · api-261|每只|手工探针|src/backend/probes/p05_fundamental.py:8|仅探针，限验证|
|U-70|公司股东数|/hsstock/financial/hm/{code} · api-262|每只|手工探针|src/backend/probes/p05_fundamental.py:8|仅探针，限验证|
|U-71|财务指标|/hscp/cwzb/{code} · api-44|每只|手工探针|src/backend/probes/p05_fundamental.py:12|仅探针，限验证|
|U-72|近年业绩预告|/hscp/yjyg/{code} · api-43|每只|手工探针|src/backend/probes/p05_fundamental.py:12|仅探针，限验证|
|U-73|基金持股|/hscp/jjcg/{code} · api-48|每只|手工探针|src/backend/probes/p05_fundamental.py:12|仅探针，限验证|
|U-74|十大股东|/hscp/sdgd/{code} · api-45|每只|手工探针|src/backend/probes/p05_fundamental.py:12|仅探针，限验证|
|U-75|近年分红|/hscp/jnfh/{code} · api-38|每只|手工探针|src/backend/probes/p05_fundamental.py:12、src/backend/probes/p13_fin_pit.py:70、src/backend/probes/tb86_history.py:66|探针取数；U-14 读回执|
|U-76|业绩报表|/hicw/yjbb/{year}/{quarter} · api-105|每年季一表|手工探针|src/backend/probes/p05_fundamental.py:13|仅探针，限验证|
|U-77|业绩预告|/hicw/yjyg/{year}/{quarter} · api-106|每年季一表|手工探针|src/backend/probes/p05_fundamental.py:14|仅探针，限验证|
|U-78|机构持股汇总|/hijg/jgcghz/{year}/{quarter} · api-109|每年季一表|手工探针|src/backend/probes/p05_fundamental.py:15|仅探针，限验证|
|U-79|基金重仓|/hijg/jj/{year}/{quarter} · api-110|每年季一表|手工探针|src/backend/probes/p05_fundamental.py:16|仅探针，限验证|
|U-80|因子列表|/factor/list · api-317|全表／全市场截面|手工探针|src/backend/probes/p06_factors.py:20、src/backend/probes/p11_gaps.py:1153|仅探针，限验证|
|U-81|因子分类树|/factor/categories · api-318|全表／全市场截面|手工探针|src/backend/probes/p06_factors.py:21|仅探针，限验证|
|U-82|估值因子|/factor/valuation/{code} · api-319|每只|手工探针|src/backend/probes/p06_factors.py:25、src/backend/probes/p10_stability.py:10|仅探针，限验证|
|U-83|质量因子|/factor/quality/{code} · api-320|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-84|成长因子|/factor/growth/{code} · api-321|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-85|动量因子|/factor/momentum/{code} · api-322|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-86|资金面因子|/factor/capital/{code} · api-323|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-87|技术信号因子|/factor/signal/{code} · api-324|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-88|风险因子|/factor/risk/{code} · api-325|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-89|分红因子|/factor/dividend/{code} · api-326|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-90|规模流动性因子|/factor/scale/{code} · api-327|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-91|情绪事件因子|/factor/sentiment/{code} · api-328|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-92|日内因子|/factor/intraday/{code} · api-354|每只|手工探针|src/backend/probes/p06_factors.py:25|仅探针，限验证|
|U-93|单股全因子|/factor/all/{code} · api-329|每只|手工探针|src/backend/probes/p06_factors.py:30、src/backend/probes/p11_gaps.py:1125|仅探针，限验证|
|U-94|因子历史序列|/factor/history/{factor_id}/{code} · api-333|每只每因子|手工探针|src/backend/probes/p06_factors.py:31、src/backend/probes/p11_gaps.py:1057、src/backend/probes/tb81.py:58|仅探针，限验证|
|U-95|因子分位数|/factor/percentile/{factor_id}/{code} · api-334|每只每因子|手工探针|src/backend/probes/p06_factors.py:32|仅探针，限验证|
|U-96|因子排名|/factor/rank/{factor_id} · api-331|每个因子一榜|手工探针|src/backend/probes/p06_factors.py:33|仅探针，限验证|
|U-97|因子 Top N|/factor/top/{factor_id}/{n} · api-332|每个因子一榜|手工探针|src/backend/probes/p06_factors.py:34|仅探针，限验证|
|U-98|批量因子查询POST|/factor/batch · api-330|多码一批|手工探针|src/backend/probes/p06_factors.py:35、src/backend/probes/p11_gaps.py:1186|仅探针，限验证|
|U-99|多因子筛选POST|/factor/screen · api-335|一次筛选一页|手工探针|src/backend/probes/p06_factors.py:38|仅探针，限验证|
|U-100|指数、行业、概念树|/hszg/list · api-4|全表／全市场截面|手工探针|src/backend/probes/p07_sector_index.py:7、src/backend/probes/p13_fin_pit.py:66、src/backend/probes/tb81.py:68|仅探针，限验证|
|U-101|根据股票找相关指数、行业、概念|/hszg/zg/{code} · api-6|每只|手工探针|src/backend/probes/p07_sector_index.py:8、src/backend/probes/p13_fin_pit.py:67、src/backend/probes/tb81.py:69|仅探针，限验证|
|U-102|根据指数、行业、概念找相关股票|/hszg/gg/{node} · api-5|每节点|手工探针|src/backend/probes/p07_sector_index.py:9、src/backend/probes/p13_fin_pit.py:127|仅探针，限验证|
|U-103|概念指数列表（券商数据）|/hslt/sectorslist · api-288|全表／全市场截面|手工探针|src/backend/probes/p07_sector_index.py:10|仅探针，限验证|
|U-104|一级市场板块列表（券商数据）|/hslt/primarylist · api-289|全表／全市场截面|手工探针|src/backend/probes/p07_sector_index.py:11|仅探针，限验证|
|U-105|概念板块|/hibk/gnbk · api-114|全表／全市场截面|手工探针|src/backend/probes/p07_sector_index.py:12|探针；业务另见 U-11|
|U-106|证监会行业|/hibk/zjhhy · api-113|全表／全市场截面|手工探针|src/backend/probes/p07_sector_index.py:13|探针；业务另见 U-10|
|U-107|沪深主要指数列表接口|/hsindex/list · api-251|全表／全市场截面|手工探针|src/backend/probes/p07_sector_index.py:14、src/backend/probes/tb81.py:61|探针；业务另见 U-08|
|U-108|实时交易数据|/hsindex/real/time/{index} · api-252|每指数|手工探针|src/backend/probes/p07_sector_index.py:15|仅探针，限验证|
|U-109|最新分时交易|/hsindex/latest/{index}/{period} · api-253|每指数|手工探针|src/backend/probes/p07_sector_index.py:16|仅探针，限验证|
|U-110|历史分时交易|/hsindex/history/{index}/{period} · api-254|每指数|手工探针|src/backend/probes/p07_sector_index.py:17、src/backend/probes/tb81.py:65|探针；业务另见 U-09|
|U-111|最新分时交易（Pro版）|/hsindex/pro/latest/{index}/1 · api-338|每指数|手工探针|src/backend/probes/p07_sector_index.py:18|仅探针，限验证|
|U-112|交易所公告数据|/hsstock/announcement/{stock_code} · api-295|每只|手工探针|src/backend/probes/p08_news.py:7、src/backend/probes/p11_gaps.py:1037|仅探针，限验证|
|U-113|问董秘数据|/hsstock/interactiveqa/{stock_code} · api-294|每只|手工探针|src/backend/probes/p08_news.py:8|仅探针，限验证|
|U-114|今日交易提示|/hitc/jrts · api-71|全表／全市场截面|手工探针|src/backend/probes/p08_news.py:9|仅探针，限验证|
|U-115|解禁限售|/hscp/jjxs/{code} · api-40|每只|手工探针|src/backend/probes/p08_news.py:10|仅探针，限验证|
|U-116|解禁限售|/hitc/jjxs · api-75|全表／全市场截面|手工探针|src/backend/probes/p08_news.py:11|仅探针，限验证|
|U-117|股票列表|/hslt/list · api-1|全表／全市场截面|手工探针|src/backend/probes/p11_gaps.py:993、src/backend/probes/p12_code_lists.py:31|探针；名单业务门拦截|
|U-118|京市股票列表|/bj/list/all · api-274|全表／全市场截面|手工探针|src/backend/probes/p12_code_lists.py:32|探针；名单业务门拦截|
|U-119|科创股票列表|/kc/list/all · api-285|全表／全市场截面|手工探针|src/backend/probes/p12_code_lists.py:33|探针；名单业务门拦截|
|U-120|京市历史分时交易|/bj/history/{code}/{period}/{adjust} · api-297|每只|手工探针|src/backend/probes/tb140_history_backfill.py:277|探针；业务另见 U-07；专项直发见第三节|
|U-121|错误码试验|/hsstock/real/notexist/{code} · 无 api 编号（故意构造）|单只|手工探针|src/backend/probes/p09_ratelimit.py:17|仅负例|

</details>

## 三、不合理项逐条

### A．冻结后的当日日线依赖一次性脚本续跑（U-01 至 U-04、U-24、U-26）

**现状和调用量。** 17:15 槽针对交易日，个人池是同一用户的合格持仓与有效自选并集。worker 只登记 `app.daily_bars_outbox`。ingest 核准后按“代码 × 日期页”请求，解析历史行并写正式日线。一位用户当日尚须取 M 只就是 M 发，历史多日则是各只连续缺口的页数之和；相同股票在不同许可下分别核算。代码的例行 500、回填 2,000 是各自的每批请求上限，实际还受已批准 cap、预留、已覆盖和中止影响。依据为 `src/backend/app/marketdata/daily_bars.py:972`、`src/backend/app/marketdata/daily_bars.py:1383`、`src/backend/app/workers/ingest.py:295`、`src/backend/app/ingest/daily_bars.py:57`、`src/backend/app/ingest/daily_bars.py:693`、`src/backend/app/ingest/daily_bars.py:742`、`src/backend/app/ingest/daily_bars.py:959`、`src/backend/app/ingest/daily_reference_audit.py:141`。

全上市另有 `daily_market_close.advance`。它用合格例行意图和原授权建当日池，优先避让个人任务，按同证正式行和明确停牌计算覆盖。沪深约 5,222 只是 1201 §1.2 的规模示例；若全池全缺，api-247 约 5,222 发。存在正式覆盖的格先筛掉。组内遇不可核实、失败或已发未决时，父计划可终止为 partial；有证明的未发且过期页有专门续排分支。见 `src/backend/app/ingest/daily_market_close.py:46`、`src/backend/app/ingest/daily_market_close.py:326`、`src/backend/app/ingest/daily_market_close.py:341`、`src/backend/app/ingest/daily_market_close.py:355`。旧的上市缺口续排也只认特定历史链、窗口和已结算前缀。19:00–22:45 查前一日或更早的无 cap 上市链；另一套 `GapfillInputs` 只有被注入才启用，当前驻留调用没有传它。17:40、19:00 两次收盘对账面向个人池，记录缺口与后续补齐数。见 `src/backend/app/ingest/daily_bars_consumer.py:1487`、`src/backend/app/ingest/daily_bars_consumer.py:1508`、`src/backend/app/ingest/daily_bars_consumer.py:1533`、`src/backend/app/ingest/daily_bars_consumer.py:1870`、`src/backend/app/marketdata/close_recon.py:18`、`src/backend/app/marketdata/close_recon.py:91`。

**事件与原因。** 现场第 7–8 行记录了上市范围 HALT 文件、本人批准、`F:/workspace/team/cli-queue/tb09-clear.sh` 归档及维护 CLI 清闩。代码区分个人例行与上市 HALT，不能从 2,380 反推个人池大小或首次上游错误。硬停写闩，不能等超时自动清掉。`daily-bars-halt-clear` 需要指定审批、对象和预期冻结行数；维护函数锁定清理时刻之前、未尝试、仍 pending 的 backfill（排除被清对象），校验精确数量，将候选置 failed/frozen 并逐笔审计。其谓词没有用“仅出错一只”或“仅这一交易日”缩小旧队列。被清对象另记 cleared。CLI 遇 STOP 或作用域 HALT 文件仍在时拒绝维护；单行 unfreeze 是另一个有审计的维护动作，清闩不会把冻结行自动置回 pending。另见 `src/backend/app/cli/daily_bars_halt_clear.py:158`。出处为 `src/backend/app/ingest/daily_bars.py:62`、`src/backend/app/ingest/daily_bars.py:670`、`src/backend/app/ingest/daily_bars.py:950`、`src/backend/app/cli/daily_bars_halt_clear.py:105`、`src/backend/app/cli/daily_bars_halt_clear.py:178`、`src/backend/migrations/versions/0046_halt_clear_maint_entry.py:276`、`src/backend/migrations/versions/0046_halt_clear_maint_entry.py:305`。

这次筛出 2,380 个单码运行。S2 每批 200 个代码，调用正式 multiday 做计划、登记意图；同日一只一页，若均需发，则是 12 批、2,380 次 HTTP。据现场记录，S2 按批间隔 3 秒、监视间隔 12 秒运行，遇 101/102/103/429/5xx 或 HALT 停。现场 03:58 MST 为 1,801/2,380，04:20 已运行 6 小时 21 分；最终实发及正式入库数未知。人工重复编写筛选条件、批界、等待、停止判断、监视和验收，换人或重启时都得重建进度。这才是需要替换的环节。

**正确用法与替换。** 单个已清闩的确定 503 还有精确回执特例（`src/backend/app/ingest/daily_bars_503.py:25`、`src/backend/app/ingest/daily_bars_multiday.py:466`），不覆盖所有 frozen。历史未复权用 api-247 的同码 st/et；1201 §3“沪深A股·行情数据”未列跨股正式日线。基于 `daily_market_close.coverage` 和 `daily_bars_multiday.schedule` 增加同一父计划的“批准清闩后对账”。读取冻结审计、原范围、许可、日期、交易日历、正式覆盖和所有请求预留。明确未发且仍缺的格才生成新意图；已齐、明确停牌、已付费、未决、暂停、超预算分别计数。有冲突时保留原因并停止相关范围。重启或两次扫描不得加发；执行前消费者再核。仅在原批准允许续跑的范围、时窗和限额内自动执行，超出条件只给只读计划。保留原冻结行，供回溯。删除 S2 内联循环、监视轮询及两个 apply.sh 中重复的选码、分组、截止时间逻辑，保留正式 CLI 的干跑和单出口。人工清闩、冻结和审计继续按执行卡操作。

**估算与负责。** P0，后端、测试、运维。约 250–500 行、4–7 个文件，含隔离测试。tmux 组可先用只读 CLI 输出每类格数和预计请求数；状态迁移、限额与消费者由 Grok 组实现。

### B．一次全市场观察尚不能成为正式日线的替代来源（U-05、U-24）

**实际调用链。** ingest 未暂停且报价源为 mairui 时，每轮由 `tick_realtime_quotes` → `realtime_quotes_task` → `request_market` 进入。显式指定某个 owner 的请求只处理本人的证券。自动批还要求批准用户、有效许可、同许可过去 30 天已有该接口成功回执；冷启动没有这条证据会直接返回。盘中按分钟槽；收盘槽从 15:05（含）到 17:00（不含），每日最多一个已消耗的收盘尝试。锁与当日收盘占槽按端点检查，其他用户不能靠切换 owner 再发；观察行仍归原许可，不能跨证补齐。未决记录、冷却及当天失败均可挡住请求；已知发送前拒绝与真正已发区分。见 `src/backend/app/workers/ingest.py:155`、`src/backend/app/workers/ingest.py:335`、`src/backend/app/marketdata/realtime_collect.py:713`、`src/backend/app/marketdata/realtime_close.py:150`、`src/backend/app/marketdata/realtime_close.py:165`、`src/backend/app/marketdata/realtime_close.py:200`。有定时调用链，12 月 7 日是否成功发出或写入仍缺现场回执。

**写了什么。** 上游报价时间必须落在所属交易日且 ≤ 实收时间；收盘观察另要求 ≥15:00。代码只在量价额关系唯一吻合时把量折成股，候选倍数为 1 和 100，否则量可为空。报价带真实 `ts`、`fetched_at`、许可和 `payload.endpoint=mairui.ssjy_all`，按批写 `market.quotes_snapshot`；`ops.ingest_request_log` 记录回执。有个人成员才发相应收盘观察通知。此链没有调用正式日线 writer。见 `src/backend/app/marketdata/realtime_close.py:60`、`src/backend/app/marketdata/realtime_close.py:88`、`src/backend/app/marketdata/realtime_close.py:221`、`src/backend/app/marketdata/realtime_close.py:285`、`src/backend/app/marketdata/realtime_close.py:331`、`src/backend/app/marketdata/realtime_collect.py:398`。

**为什么没有挡住这批请求。** `daily_bars_empty.confirmed_empty` 只为已结算的个人例行找证据。原 outbox 须为 done、无错、唯一 empty_response、同码同日唯一 P1 历史 HTTP 200。`_later_close` 用批号把报价连到 market.close 的成功回执；行与回执的 SOURCE_KEY 必须相同，同证、同日，价、量、额均为正，且该观察请求必须发生在历史响应结算之后。已有不可替代的正式行排除。显式 `--recheck-settled-empty` 仅放行再问一次 api-247 的机会。见 `src/backend/app/ingest/daily_bars_empty.py:16`、`src/backend/app/ingest/daily_bars_empty.py:41`、`src/backend/app/ingest/daily_bars_empty.py:81`、`src/backend/app/ingest/daily_bars_empty.py:113`、`src/backend/app/ingest/daily_bars_empty.py:150`、`src/backend/app/ingest/daily_bars_multiday.py:449`。12 月 7 日这批是 failed/frozen 的回填，不具备上述父记录。通常 17:15 例行后的空响应也晚于当天自动收盘观察窗口；早到的报价不满足“稍后”。前移时间戳、重复抓取或把观察直接填进正式行都会改变口径。

**正确用法与替换。** api-245 用于一次取得全市场当日观察，api-247 用于历史终值（1201 §2、§3“实时交易／行情数据”）。让 A 的对账读已存在的同证观察，分别展示“收盘观察可用”和“正式日线已齐”。一次批量观察可以替代逐只问“今天看到了什么”，据此优先处理正式缺口；它证明不了某只没有成交，也不能取消正式终值需求。没有可用批次时输出具体原因，例如无能力回执、窗口错过或未决；首次资格的取得继续走既有授权渠道。删除运维交接中“只要补一轮快照就算日线补完”的计算方法，不另开全市场定时器。

快照评估 §1–5 记录过一次约 1.3 秒、约八千行的样本，含非 A 股；评估把 v 记为万手，与当前观察代码的候选倍数不能直接互证。若拟扩展为当日未复权备用来源，先由 tmux 只读比对同证同码同日两种回执的 OHLC、量额原值和单位、停牌/零量、覆盖与排除原因。再由架构裁定来源标记、优先级、正式可见时点和验收口径。通过裁定后也只准经 `src/backend/app/marketdata/daily_bars.py:443`；保护已有正式行，保留实际收件时间。17:10 前取得的观察不能通过延迟写库变成 17:10 后取得的数据。严禁扩展到复权、往日、指数、板块或 BJ 量价。当前阶段按观察验收。

**估算与负责。** P0，后端、测试、架构、tmux 组。状态与对账约 80–180 行、2–4 个文件，可随 A 验收。等价性证据单独交付；正式备用来源待裁定，未计入本次工作量。

### C．同证书另绑网卡直连，费用和停止条件脱离总账（U-25，以及 U-26 中的直发探针）

**现状和影响。** 现场第 10 行记载 `F:/workspace/team/runtime/G-DATA-D2C/d2c_run.ps1`、`F:/workspace/team/runtime/G-DATA-D2C/d2c_history_once.py` 将解封凭据移到 Windows 临时文件并绑定另一网卡直连。即使只发一笔，容器里的出口锁、预算、HALT 和请求回执也看不到它。现场第 13 行只说明队列中少数探查脚本会碰正式库或接口，不足以判定数十个脚本全都直连。仓库同类历史工具可直接发送，例如 `src/backend/probes/tb81.py:196`、`src/backend/probes/tb86_history.py:236`、`src/backend/probes/tb140_daily_bars.py:93`、`src/backend/probes/tb140_history_backfill.py:410`；`src/backend/probes/tb140_history_supervisor.py:117` 可驱动批次。它们不在驻留调度链，不能作为线上故障旁路。

**限频证据。** `config/ingest.yaml:6` 的每证书默认预算 3,000/分钟，配置份额 800/2,000/200。`config/ingest.yaml:35` 起另设全证共享 5,000/分钟、历史 3,000/分钟、完整历史分钟 60/分钟；钻石／年／月／体验／免费／其他分别 5,000/1,500/500/500/150/150。运行取档位或显式 override，不能把这几个数相加。并发配置单证 1、全局 2；真实 GET 还须同一数据库单出口租约。发送前持久预留，按共享、许可和适用的端点／历史档限速；因子操作按权重计费。103/429 可触发共享暂停，具体任务还有更严的 HALT。见 `src/backend/app/ingest/core.py:94`、`src/backend/app/ingest/egress.py:230`、`src/backend/app/ingest/egress.py:843`、`src/backend/app/ingest/egress.py:910`、`src/backend/app/ingest/egress_limiter.py:52`、`src/backend/app/ingest/egress_limiter.py:89`、`src/backend/app/ingest/egress_limiter.py:138`、`config/ingest.yaml:54`。应用自己的间隔不能约束容器外的程序。

1201 §2、§5 给出标准档钻石 6,000/分钟与专属服务器“不限频”的文案差异。api-245 页面为 1 次/分钟，套餐材料约 3 次/分钟；按较低值规划。**“同一证书滚动 60 秒最多 2 个 IP，超出返回 103”在 1201 无条款可核，标为未验证。** 快照评估 §1、§3 转述曾测得 103。网卡地址与服务商看到的公网 NAT 地址要分开统计。两条出口构成冲突风险，不能据此认定 12 月 7 日的 HALT 就是 103。

**正确用法与替换。** 诊断历史日线仍用 api-247（1201 §3“沪深A股·行情数据”），在既有授权内走维护 CLI → ingest → `single_egress` → `mairui_get`，查同证发送及结算回执。移除这两个直连脚本的运维入口，退役复制解封凭据、绑定网卡和直连 GET 的代码；不迁移临时凭据文件。历史探针保留离线夹具、分析和可复现参数；线上采证由正式入口承接。已有回执优先重放。维护者按清单复核旧队列，保留纯测试，撤掉其生产调用能力。项目内 CI 与仓库外脚本的执行控制分见第六节。

**估算与负责。** P0，运维、后端、测试。撤下两份脚本和调用点，收敛诊断约 50–150 行、2–5 个文件；队列清理按清单计。tmux 组只读列入口及调用人；运维在本机执行退役。

### D．名单有三个上游请求，现行许可只容一个（U-18 至 U-21）

**现状和影响。** 18:00 有槽，`src/backend/app/master/daily_delivery.py:38` 明定三份请求、批准上限一发。`request` 和驻留 `tick` 都直接返回，当前该链实发为零；60 秒扫尾不会修复预算不一致。下游拒绝缺份、错日和过早的交付。样本里的科创和沪深名单可能重叠，并不能据此删除其中一份或用不带名称的报价代替主数据。见 `src/backend/app/master/daily_delivery.py:136`、`src/backend/app/ingest/daily_lists.py:413`、`src/backend/app/master/mairui_snapshot.py:124`。另有潜在代价：若预算解开，当前实现会在单出口租约内把凭据临时落盘，并在两次间隔各 sleep 60 秒，可能占住其他任务的出口。网络调用实际使用内存参数。见 `src/backend/app/ingest/daily_lists.py:196`、`src/backend/app/ingest/daily_lists.py:244`、`src/backend/app/ingest/daily_lists.py:286`、`src/backend/app/ingest/daily_lists.py:347`。这是静态发现，没有证据表明 12 月 7 日名单占锁。

**正确用法与替换。** api-1/274/285 各取完整名单一次（1201 §3 沪深、京市、科创“股票列表”）。先裁定三份来源与授权，若保持一发上限，保留关闩并报告最后完整交付的日期；只有同证、同日、满足 18:00 时点且获准复用的完整三份才可零发重放。若批准三发，改为逐份有持久预留的调度，等待期间释放出口，下一份发送前重验授权、间隔及停止条件。三份成功才交付一次；进程重启不重复已发或未决请求。删除跨请求持锁 sleep 和无必要的临时凭据文件逻辑。不能通过改常量或把三次算一次交差。

**估算与负责。** P1，架构、后端、测试、运维。裁定后约 100–250 行、3–5 个文件。交易所主数据另有路径，现有证据不能把此门闩直接归因为当日日线缺失。

### E．重叠盘中取数范围缺少量化依据（U-05、U-06）

**现状和影响。** `src/backend/app/marketdata/realtime_collect.py:416` 选全部合格个人证券，未收窄为 focus；每 15 秒按 20 只分组，之后才尝试全市场轮。设个人合格数 M、连续交易时段约 240 分钟，满速上界约为每用户每日 960 × ⌈M/20⌉ 次，加全市场至多约 240 个盘中槽和 1 个收盘槽。这里只是预算估算，实际受许可、时窗、限频和执行耗时影响。若某证券只要求分钟新鲜度，而同证同分钟已有足够字段，它同时进入两条路径会多发；需要 15 秒的消费场景有独立价值。

**正确用法与替换。** api-248 最多 20 只、api-245 一次全市场（1201 §2、§3“实时交易”、§5 第 9 项）。先用已有同证回执统计字段、证券交集、数据年龄、批次数以及下游时延要求。若批准的 15 秒服务只覆盖重点池，再用它替换目前所有个人证券同频刷新的范围。其余证券只在同证、相同字段语义及新鲜度满足时复用已提交的批；缺失仍按原 SLA 分组。保留显式个人请求的范围。无可复用证据则维持现行批量路径，不能因配置有 focus_cap 就自行削减服务。

**估算与负责。** P2，tmux 组、架构、后端、测试。只读计数约 30–80 行、1–2 个文件；若证实重复，替换选池和批次复用约 80–180 行、2–4 个文件。

## 四、合理、不用动的项

- **正式日线和覆盖口径。** api-247 逐只取正式历史有其必要性，多日用 st/et 合并连续缺口。按股票及交易日保存真实收件时间，读时要求 `fetched_at <= as_of`。至少比较该行所属北京交易日 15:00，日快照继续执行更严的 17:10。停牌须有明确依据；缺数、停牌、价格观察分别计数。所有正式日线写入经 `upsert_daily_bars`。见 `src/backend/app/marketdata/daily_bars.py:443`、`src/backend/app/marketdata/quotes_read.py:61`、`src/backend/app/marketdata/daily_finality.py:12`、`docs/contracts/daily-snapshot-from-bars.md:21`。
- **BJ 分开验收。** 当前专项存在 price_only 路径，保留空量额及原因，单独统计。完整 BJ 量价默认拦截，所有来源含 tdx_local 均过门闩。仅能按同一日 ≥20 个不同合法 BJ 代码、两源同码同日、双方排除停牌和零量后仍足数，原始麦蕊 v × 100 与 tdx 股量 Decimal 精确相等来确认。只能在实际写进程／会话内生效，失败立即清旧确认，回滚不能复活；SQL 会话确认不授权直接写目标表。PR #182 的 `docs/T-A172` 分支 `docs/contracts/daily-bars-source.md` §10 **契约待合入**。上述为验收要求。本次没有验收 BJ。主线代码位置为 `src/backend/app/marketdata/daily_bars.py:419`、`src/backend/app/marketdata/bj_price_write.py:213`。
- **指数、板块和分钟线。** 基准查同证目录与正式指数版本；行业和概念各一张截面，有原始回执先重放；个人及上市池分钟线按缺槽、时窗与预算取。一次全市场时点报价没有整天每分钟的 OHLCV。深历史完整分钟 api-347 仍按只、另限 60 次/分钟，适合另有长区间需求时估算；不替换普通当日一分钟接口。
- **财务、复权与资金流。** api-256 一次采回原始利润表，再解析回执、维护版本、按披露与系统可见时点读取。api-38 是分红实施事件，已有包先复用。api-273 同码一次覆盖批准的 20 个开市日。三者都没有从报告查到与既有字段、区间、时点等价的全市场替代接口。季度汇总、因子截面和资金排行榜各有不同用途。
- **纯本地工作。** 周线聚合、行情读口、正式日快照、离线分钟目录、TDX/gbbq、主数据交付解析及交易所名单工作不另计麦蕊请求。探针的 mock、P11 回放、P13 分析、TB81 证据处理、TB86 离线分析、TB140 导入和 TB143 本地校验也不应重复抓取。当前 TB140 的 SQL 产物只做 staging，实际导入调公共 writer，见 `src/backend/probes/tb140_history_load.py:266`、`src/backend/probes/tb140_history_load.py:557`；它的历史 HTTP 抓取端仍属 C 项。

## 五、整改规划

按依赖先后执行。下表是待实施计划。生产验收只读已有脱敏计数；新增请求、清闩、恢复外网等操作各依既有批准范围。本审计未授予生产权限。

|顺序、依赖|交付与删除项|服务的主线|分工|可独立验收的结果|
|---|---|---|---|---|
|1 · 立即，C|盘点并退役另一网卡直连、凭据搬运及生产探针入口；统一诊断走原有出口。保留本机批准和审计记录|可靠、避免同证冲突打断例行|tmux 组只读列清单，运维撤换本机入口；Grok 组补正式诊断缺项|合成诊断只产生一条原出口预留；运维能按同一许可核算全部实发，仓外脚本无法直接外呼|
|2 · 与 1 并行，A+B|给现有当日状态/对账 CLI 增加观察覆盖、正式完整、明确停牌、冻结未发、已付费、未决和未知计数；按许可及市场分组|当日是否齐全一眼可判|tmux 组只读/CLI 分支，测试复核集合与截至时点|同一虚构股票仅有报价时正式缺口仍为 1；个人池与上市池分别有分母；计数能回指原回执|
|3 · 依赖 1、2，A|在原父计划和 multiday 计划器接入清闩后对账。删除 S2、外层轮询、重复 apply 包装，保留人工清闩工具。与必要测试同一 PR|尽量不用人工补，缺口有终态|Grok 组后端与测试；运维对照当次执行卡|隔离库复演一组已冻结和一组未决；仅确证未发、仍缺且获批者登记。重复运行、重启、并发不增加实发。HALT 下零发；最终以同证正式市场读口逐类对账|
|4 · 依赖 2，B|复用现有收盘观察回执；验证是否能成为当日未复权备用源。取得口径裁定前，交付仅为观察状态和缺口优先级|盘后一次取观察，保证收盘可信|tmux 组只读比对；架构裁定。若获准再由 Grok 组改写入与读口|列出同日两源的覆盖、时点、字段、单位、停牌和差异数量。任何未知保持缺口；不得用评估样本作 BJ 确认|
|5 · 依赖授权口径裁定，D|对齐三份名单的范围及请求预算；可复用时直接交付。获准三发才拆开逐份持锁，删除临时凭据和锁内等待|保障当日股票池可靠|架构、运维明确批准范围；Grok 组后端、测试；tmux 组核覆盖|一发上限下零发且可见未交付原因；三发授权的隔离测试中每份至多一发，缺一份即保持上次完整状态|
|6 · 可从 1 开始，第六节|建立接口登记、静态检查、调用量检查。原有默认关闭检查保留，避免新增临时出口|防止相同问题再次上线|tmux 组只读补齐目录，Grok 组接入 CI，架构与运维维护规则|未登记路径、等价批量可用却逐只扫全池、无调用预算、生产脚本直连均能被合成负例拦住|
|7 · 依赖 2，E|核算每轮同证重叠及 SLA，证实等价才收窄个人高频池。财务、复权等增量采集另按实际数据需求立项|降低无效拉取，给当日行情留额度|tmux 组只读计数；架构确认消费口径；Grok 组实现|以实发和行情年龄比对前后；个人许可隔离、交易时段、字段完整性及更新时效满足原要求|

## 六、防再犯机械卡口方案

|落点（均为规划）|检查方式与失败条件|维护人|
|---|---|---|
|`docs/mairui/endpoints.yaml`|每个接口登记主机、HTTP 方法、无认证路径模板、api 编号、数据语义、许可范围、粒度、批量上限、可等价替代的场景、时点/单位、端点限频、计费权重及出处。每条调用链登记正式/手工/探针/仅回执、调度、调用者、预算公式及 owner。缺必填、重复主键、证据来源不明却声明等价即失败。没有同义批量接口明确写“无”，待核实写“未验证”。|后端提交变更，架构核对等价性，运维维护限额出处|
|`scripts/ci/check_mairui_endpoints.py`、`.github/workflows/ci.yml`|参照 `scripts/ci/check_mairui_defaults.py:266` 的 AST 检查和 `.github/workflows/ci.yml:869` 的接入方式。扫描 src/backend 的 Python、shell、PowerShell、SQL 中的麦蕊 URL／路径。规范化 f-string、占位符、拼接、格式化、分支路由及 query；常量到请求函数做回溯。遇到动态路由无法解析、已登记模板挂到新调用者、探针变为 worker 入口或生产请求未走受控出口，均失败。仅回执的 SELECT／投影登记为零外呼；离线负例只允许在指定测试位置。|Grok 组后端、测试维护解析器和合成用例|
|同一检查器与 `scripts/ci/tests/test_mairui_endpoints.py`|识别 for、推导式、批任务分发到“每只一次”的 helper，包括循环藏在调用方、HTTP 藏在被调方。按同一许可、数据类型、字段、时点、范围匹配批量替代项。例：全市场报价逐只轮询，存在 api-245 或满足需求的 api-248 即失败；api-247 正式日线与 api-245 的语义不同，正常放行。静态分析无法证明范围时，要求显式声明并审查。|架构维护对照，测试负责应拦/应放双向验证|
|`scripts/ci/check_mairui_endpoints.py`、`deploy/scripts/` 下的维护入口|扫仓内临时脚本、docker exec 内联 Python、curl、requests、PowerShell HTTP、凭据导出及网卡绑定。生产补采必须调已登记 app.cli，或调用已批准的 CLI 模块；临时直接 HTTP 或另起自动循环失败。CI 看不到 F: 工作区。运维对维护队列在执行前用同规则预检，仅服务出口可达上游，其他宿主脚本不能取得解封凭据；脚本改名不构成授权。|运维维护入口与执行权限，测试维护跨语言负例|
|`docs/mairui/endpoints.yaml` 的调用量字段、同一 CI 测试|新增取数必须给出每日 HTTP 数、配额单位和峰值/分钟，公式含证券数、交易分钟、频率、批大小、日期页、许可数、重试/续查上限；说明未决、停牌和冷却如何记账。检查上限和代表性输入，缺预算或超批准日/分钟预算失败。例如 api-248 一轮 M 只需 ⌈M/20⌉ 发，api-245 收盘一槽一发，api-247 当日 K 个正式缺口需 K 发。|后端给算式，运维给上限，测试保留边界例|
|`docs/mairui/endpoints.yaml` 的例外记录|只对调用方式的已评审特例使用紧邻调用者的注释，例如 `# mairui-exemption: AUDIT-EXAMPLE`。须与清单的唯一 ID、路径、函数、场景、审批角色、理由、最大次数和到期日一一对应；缺项、跨调用者复用或超期即失败。业务授权、单出口、禁止凭据外移、HALT、写入口和正式数据可见性不能用注释豁免。|架构与运维复核；调用者维护人负责到期移除|

用虚构夹具覆盖边界：有观察无正式行、已有正式行、确证空后遇稍后同证观察、冻结未发、已有预留未结算、其他许可、截止时点之后才到、进程重启、同时扫描。CI 只使用离线 transport 和隔离库。报告只输出位置、接口编号、原因及计数。机器卡口须随实现和测试一起评审，本次仅形成方案。

## 七、未验证项

1. 本次没有本机数据库、运行日志和最终 S2 回执。12 月 7 日首次 HALT 的请求和原因码、当日 api-245 是否成功、最终付费请求数、正式覆盖数、补齐耗时均未验证。现场的 2,380 是冻结目标数。
2. 需要同证同日的盘后原始快照和 api-247 正式回执核对单位、精度、上游时间、停牌、品种与排除数量。快照评估 §5 的小样本验证尚未执行。非交易日返回上日行情也不应算当日覆盖；复权、历史、指数与 BJ 不能套用结论。
3. 精确 IP 数阈值、实际公网 NAT、此次 103 因果关系未验证；全市场 1 或约 3 次/分钟、钻石 6,000 或不限频的冲突见 1201 §5。以当前较严的正式限制为执行边界。
4. 1201 §5 未核实 api-248 对 ETF、BJ 的覆盖，历史区间返回上限和截断也未定。财务、分红、资金流的受限路径与回执存在，不代表当前生产已全量、定时且可见。配置开关、cap、许可覆盖及 30 日能力回执均未在运行树取值。
5. 现场列出的机器外部脚本按现场记录归类；未逐份读取 Windows 脚本。当前检出不能独立复核旧运行提交的全部调用者差异；1201 的历史接入数量不作当前验收。本文为既有问题盘点和规划，没有实现、部署或生产验收结论。
