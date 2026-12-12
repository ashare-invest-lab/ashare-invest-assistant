# T-MAIN-1206　本机每日使用方案

**基线**　2026-12-06，本地 worktree 的 HEAD 与 origin/main 均为 `42d2289b`。以下“现状”指该提交的源码。目标机的镜像、迁移版本、缓存与页面运行结果均未验证。任务单所列交班记录 `ORCH-HANDOVER-1206-1526.md` 在 box 上未找到，本文未据其内容（未验证）；main 已含 #828 合并提交，本机现场 #827 状态未验证。

**范围**　沿用户 2026-11-21 的顺序，先让本人登录后能看关注证券的行情、辨认市场材料的范围、管理限制、保存并重读复盘。第一轮用少量虚构证券走通整条路径。全市场覆盖率、历史回填和策略收益验证不作交付前置。

**读法**　总表用于派单，各节先列可定位的实现，再列会影响日常操作的缺口。反引号内的“路径#锚点”定位函数、组件、测试原名、配置键或契约章节。每单的验收都是合入条件，本单仅核对源码。

旧的四项验收清单见 `docs/milestones/daily-usable.md#T-A220「每天可用」里程碑验收清单`。其中“限制与复盘仍为占位”的记录早于本基线，当前路由和表单见第③、④节。

**本机入口**　默认 `http://127.0.0.1:8080`。网关将回环地址的 `NGINX_HTTP_PORT`（默认 8080）映射到容器 80，并从前端构建镜像提供页面。出处为 `deploy/compose/docker-compose.yml#NGINX_HTTP_PORT`。

**同源链路**　深链回落到 index.html，API 保留请求路径与含端口的 Host。登录按配置的站点源或同源 Host 校验。见 `deploy/nginx/nginx.conf#try_files $uri /index.html`、`deploy/nginx/nginx.conf#proxy_set_header Host $http_host`、`src/backend/app/api/v1/auth.py#origin_allowed`。

**路由**　首页跳转今日关注，交易终端在主导航，概览、限制、复盘在更多导航。见 `src/frontend/src/app/routes.tsx#routes`、`src/frontend/src/app/nav.ts#NAV_MAIN`、`src/frontend/src/app/nav.ts#NAV_MORE`。本文的 HTTP 资源名省略公共前缀 `/api/v1`，浏览器页面路径直接从站点根开始。

**证据边界**　已核对任务提供的 `/workspace/team/runtime/t-main-1206/open-prs.txt`。下文在途项均未验证（仅据 PR 标题），不计为 main 实现；入主线前按最终差异、依赖、相关测试、指定复核和 CI 核对。

**夹具**　所有下单新增或改用的验收场景只用隔离测试库、模拟传输和虚构身份；证券白名单为 999991–999995，后缀限 .SH、.SZ、.BJ。模拟成交、行情和交易日历现场构造，BJ 只作隔离反例。真实运行核查只留脱敏状态，不把真实标的做成测试。

**授权**　真实调用、恢复出网与解除 HALT 均需本人明确批准。涉及这些操作的整单单列等待；日期到达不自动授权。边界见 `docs/threat-model.md#硬红线`。

| 项目 | main 的现状 | 每日使用的缺口 | 单号 |
|---|---|---|---|
| 实时行情 | 本人行情读口、个人采集、终端和推送都已接线。 | 首屏与推送的涨跌幅、项级时点要对齐，离线链和实收分开验。 | M1206-RT-01、M1206-RT-02、M1206-RT-03、M1206-RT-04 |
| 市场概览 | 概览从库选批，页面可以区分正式日线和盘中观察。 | 顶层时点应对应实际展示行，切板块时旧行业行会留在新标签下。 | M1206-MO-01、M1206-MO-02 |
| 禁投冷静期 | 本人手工增删、候选阻断和重查已有实现。 | 附属原因查询需要完整显示；可选的止损后建限制还缺事件接线。 | M1206-CD-01、M1206-CD-02 |
| 复盘页 | 笔记、成交引用、版本与历史详情均可走现有 API。 | 指标关闭时还会读行情；首版判断标注缺少录入口。 | M1206-RV-01、M1206-RV-02 |

四项共同交付用 M1206-X-01，在已授权的本机配置上按浏览器日常顺序走一遍。发布、迁移生产库及生产网络设置均另按本人授权处理。

## ① 实时行情

### 1. 现状

- `src/backend/app/api/v1/quotes.py#quotes` 按登录用户和配置的有效过期阈值读库，支持条件响应。`src/backend/app/api/v1/quotes.py#parse_codes` 接受 1–200 个带交易所后缀的代码并去重。
- `src/backend/app/marketdata/quotes_read.py#read_quotes` 先查证券身份与本人当前有效许可，未知证券报错。无许可、无来源及停牌有不同缺口，有许可时在盘中批次和可见日线间选取。
- `src/backend/app/marketdata/quotes_read.py#_realtime_snapshots` 过滤本人许可、来源、批次、行情时间和抓取时间，同一时点择可见修订。`src/backend/app/marketdata/quotes_read.py#_daily_closes` 过滤未复权、停牌、缺 OHLC、未来抓取及不合格终值。
- 北京时间 15:00 是收盘行情时点。main 正式日线还执行该交易日 17:10 的抓取下限和查询时点可见性。盘中抓取的行不会因稍晚打开页面而成为正式收盘。见 `src/backend/app/marketdata/quotes_read.py#MARKET_CLOSE`、`src/backend/app/marketdata/daily_finality.py#final_daily_bar_clause`、`src/backend/app/marketdata/daily_snapshot.py#_bar_item`。
- `src/backend/app/marketdata/realtime_collect.py#collect_realtime_quotes` 查交易时段、本人许可、STOP/HALT，分组经共享出口收取后写快照；`src/backend/app/marketdata/realtime_collect.py#_owned_codes` 取本人持仓和未移除自选中的在市股票或 ETF。
- `src/backend/app/workers/ingest.py#tick_realtime_quotes` 驱动轮次；`src/backend/app/marketdata/realtime_collect.py#realtime_quotes_task` 显式指定本人时只走个人轮，自动轮还可能进入市场批次分支。部署默认采集源为 off，见 `deploy/compose/docker-compose.yml#REALTIME_QUOTES_SOURCE`。
- 存储已有快照归属与修订迁移、量额及批次字段。见 `src/backend/migrations/versions/0039_intraday_ownership_i2.py#upgrade`、`src/backend/migrations/versions/0040_tb210_market_overview.py#upgrade`。
- `src/backend/app/marketdata/realtime_publish.py#publish_committed_batch` 在提交后按当前许可回读，`src/backend/app/marketdata/realtime_publish.py#build_quote_data` 以最早项级行情时点给整帧定时。`src/backend/app/api/v1/notifications.py#stream` 校验会话并处理续传。
- 聚合端点见 `src/backend/app/api/v1/aggregates.py#terminal`、`src/backend/app/api/v1/aggregates.py#today`。终端读取各项报价，今日关注带盘中到期阈值，见 `src/backend/app/aggregates/service.py#terminal`、`src/backend/app/aggregates/service.py#today`。
- 页面已接入 `src/frontend/src/features/terminal/TerminalPage.tsx#TerminalPage`、`src/frontend/src/pages/today/TodayPage.tsx#TodayPage`、`src/frontend/src/pages/stock/StockPage.tsx#StockHeader`。推送更新及断线提示见 `src/frontend/src/app/streamEvents.ts#applyStreamEvent`、`src/frontend/src/components/QuoteStreamFallback.tsx#QuoteStreamFallback`。
- 默认个人轮间隔 15 秒，过期阈值配置为空时取两倍，即 30 秒。SSE 心跳和断线轮询配置均为 15 秒。参数出处为 `config/realtime.yaml#quote_interval_s`、`config/realtime.yaml#poll_fallback_s`、`docs/contracts/T-A230-realtime-params.md#硬编码与 YAML 同值`；配置值与目标机实测速率分别核验。
- 字段及时点见 `docs/contracts/T-A232-quote-semantics.md#2.3` 和 `docs/api-contract.md#8. SSE`。已有读口无外呼测试 `tests/backend/unit/test_tt114_realtime_read_chain.py#test_quotes_get_is_read_only_and_never_calls_upstream`，以及终端用例 `src/frontend/src/features/terminal/fe1-terminal-quote-freshness.test.tsx#个人 15:00 报价没有日线证明时保留真实时点`。

### 2. 缺口

- 同一涨跌幅在 HTTP 和 SSE 可得到不同精度。日线回落直接格式化除法结果，推送另行四舍五入。对每天先开个股再收推送的用户，这会改变同一数值的表示。见 `src/backend/app/marketdata/quotes_read.py#read_quotes`、`src/backend/app/marketdata/realtime_publish.py#_quote_change_pct`、`docs/contracts/T-A232-quote-semantics.md#2.2`。
- 多代码帧到达时，个股缓存被写入整帧最早时点；同帧较晚一项的价格与“数据截至”会错配。见 `src/frontend/src/app/streamEvents.ts#applyStreamEvent`、`docs/contracts/T-A232-quote-semantics.md#2.3`。
- 注入模拟传输的采集已有测试，但该路径跳过自动发布。需在测试中显式跨过提交边界，证明新行能经发布、读口到达本人浏览器。见 `src/backend/app/marketdata/realtime_collect.py#collect_realtime_quotes`、`tests/backend/unit/test_tb213_realtime_collect.py#test_replay_transport_runs_collection_without_socket_or_credential`。
- 目标机是否有本人可见行、SSE 是否经实际网关送达、真实回执的单位和时效均未验证。个股无缓存和 SSE 重连已有界面（见上节 StockHeader、QuoteStreamFallback）；验收要分别观察空库、有旧行、可见新行。
- 依赖/续做 #583：核对无快照、无效阈值和今日关注断言，确认对应代码和 CI 后入 main。该 PR 未验证（仅据 PR 标题）；无需再开同一组阈值测试。
- 分时图的延伸工作依赖/续做 #602（本人分钟缓存）、#597（图与空态）、#618/#619（服务端量单位与图上均价）、#613/#624（响应头契约与贯通用例）。各 PR 入 main 前需在共同响应形状上验证来源、未知单位及无数据展示。未验证（仅据 PR 标题）；首屏报价无需等待分钟图齐备。

### 3. 拆单

**M1206-RT-01　统一 HTTP 与推送的涨跌幅表示**

- 主角色：后端。依赖：无。麦蕊真调：否。
- 范围：`src/backend/app/marketdata/quotes_read.py`、`src/backend/app/marketdata/realtime_publish.py`、`src/backend/app/aggregates/market_overview.py` 与 `tests/backend/unit`。复用现有 Decimal 格式规则，保留空值。
- 验收：用 999991.SH 的合成前收 3、收盘 4，经 GET /quotes 得到字符串 33.3333（四位小数按 `src/backend/app/aggregates/market_overview.py#_change_pct_text` 的 RATIO_QUANTUM 与 ROUND_HALF_UP 口径）；对同一输入形成的推送及概览字段逐值比较，短小数和缺前收分别保精度、留空。浏览器从个股详情重新加载，可在网络面板查看这次 GET 的原始字段，排除页面格式化的影响。
  再给该股一行盘中抓取的日线和一行查询时点之后的修订；前者不得升为正式收盘，后者在 GET 中不可见。
- 回退：回退该 PR 的格式化调用与配套测试，无存量写入。

**M1206-RT-02　个股推送使用自己的行情时点**

- 主角色：前端。依赖：无；与 #583 的阈值断言分别审查。麦蕊真调：否。
- 范围：`src/frontend/src/app/streamEvents.ts`、`src/frontend/src/pages/stock/StockPage.tsx` 及前端相邻测试。只改项级报价投影。
- 验收：给已打开的 999991.SH、999992.SZ 送入同帧两个不同时点，再重放旧帧。两只证券各显示自己的价格与截至时点，帧级时间仍取较早者。
  模拟断线再恢复，未收到新价格时心跳不能推进报价时间；无有效阈值时保留服务端状态。
- 回退：回退前端投影和用例，服务端帧结构无需迁移。

**M1206-RT-03　离线贯通个人模拟采集、提交后读取和推送**

- 主角色：测试。依赖：M1206-RT-01、M1206-RT-02；依赖/续做 #583 的无效阈值场景。麦蕊真调：否。
- 范围：`tests/backend/unit`、`tests/e2e`；复用采集注入点和提交后的发布入口，不在运行时代码中开放模拟授权。
- 验收：隔离库只有虚构自选 999991.SH、999992.SZ。假上游交付一轮，提交前无新帧，提交后从同一批次发布，终端、个股 HTTP 与 SSE 读到同码同价同项级时点。
  换成第二个虚构用户或关闭许可，重读无第一人的价格。拒绝真实传输及凭据加载；假上游失败时旧价仍带原时间，页面显示过期或缺口。
- 回退：移除该贯通用例及专用夹具，保留已有单元测试。

**M1206-RT-04　等用户 12-07 回来恢复｜本人个人轮实收核验**

- 整单状态：等用户 12-07 回来恢复。主角色：后端。依赖：M1206-RT-03、M1206-X-01 和本人届时对范围、出网及所需门闩操作的明确批准。麦蕊真调：是。
- PR 范围：`deploy/runbooks/intraday-quotes.md` 中补个人轮实收判据与停机条件；运行核验仅限本人批准的目标机、个人范围和时段。不得借自动轮顺带请求全市场。
- 验收：本人在本机看到获准个人轮的行情时点前进，终端和个股一致；停止后只读缓存，旧报价按时点降级。只记录检查是否满足，不附真实响应、代码名单或账户截图。
- 回退：停止该轮、恢复原关闭状态，回退运行手册增量；保留已存在的门闩事实及审计记录。

## ② 市场概览

### 1. 现状

- `src/backend/app/api/v1/aggregates.py#overview` 捕获一次查询时点，取交易日历时钟并传本人身份。`src/backend/app/aggregates/service.py#market` 的单时钟兼容调用返回空形状；正式 HTTP 分支传连接后调用 `src/backend/app/aggregates/market_overview.py#build_market_overview`。
- `src/backend/app/aggregates/market_overview.py#_overview` 过滤本人有效许可，在盘中批次、正式日线、前次可见收盘间选取。沪深主统计排除 BJ，独立批量观察可展示含 BJ 的范围；regime 与参考区间为空，含参数未批准缺口。
- `src/backend/app/aggregates/market_overview.py#_latest_full_market_id` 查同许可已完成且在查询时点可见的回执，`src/backend/app/aggregates/market_overview.py#_latest_legacy_id` 对旧批次另做时点过滤，`src/backend/app/aggregates/market_overview.py#_daily_rows` 对正式日线施加抓取门槛。
- `src/backend/app/aggregates/market_overview.py#_index_cards` 从指数主数据建卡；`src/backend/app/aggregates/market_overview.py#_tally` 按有效比较行计算宽度，合计材料不完整时成交额可为空。板块由独立 `src/backend/app/api/v1/sector_flows.py#sector_flows` 读取本人许可的盘后材料。
- `src/backend/migrations/versions/0040_tb210_market_overview.py#upgrade` 已增加批次、量额、停牌与涨跌停列，`src/backend/migrations/versions/0051_market_quote_batch_indexes.py#upgrade` 已有按许可读取批次的索引。目标机迁移状态未验证。
- 两个前端路径 /market 和 /market/overview 指向同页。见 `src/frontend/src/app/routes.tsx#routes`。页面显示指数卡、宽度、隔离的盘中观察和板块资金，也提供本机历史、已登记日线入口。见 `src/frontend/src/pages/market/MarketPage.tsx#LiveMarket`、`src/frontend/src/pages/market/MarketPage.tsx#IntradayObservationPanel`。
- `src/frontend/src/pages/market/MarketBasis.tsx#MarketBasis` 标注观察日期、范围、旧批与部分批；`src/frontend/src/api/marketQueries.ts#useMarketOverview` 有 15 秒刷新并在窗口重新获得焦点时复查。板块读取走 `src/frontend/src/api/marketQueries.ts#useSectorFlows`。
- 契约见 `docs/contracts/T-A219-market-overview.md#2.1 MK-03`、`docs/api-contract.md#7.3 自选、行情与证券`。草案“固定返回空”和“须迁移”的历史描述应对照上面的正式入口与 0040 阅读。
- 测试落点有 `tests/backend/unit/test_tt129_market_overview.py#test_http_get_is_read_only_and_supports_conditional_cache`、`tests/backend/unit/test_gbe_gap_582_market_overview_pg.py#test_full_market_receipt_and_observation_stay_separate_from_close`，以及 `src/frontend/src/pages/market/t-f61.test.tsx#初始指数名单为空时显示独立空态，且不请求指数图`。

### 2. 缺口

- 旧盘中批次允许同码多行。取数按时点排序，卡片和统计经代码映射择行，但顶层 data_as_of 遍历全部原行；被替代的旧价可能拉早展示时间。见 `src/backend/app/aggregates/market_overview.py#_batch_quotes`、`src/backend/app/aggregates/market_overview.py#_overview`、T-A219 的 MK-03。
- 行业切概念时查询保留上一结果，表列按新选择渲染，行和来源却来自上一结果。延迟窗口内可把行业看成概念。见 `src/frontend/src/api/marketQueries.ts#useSectorFlows`、`src/frontend/src/pages/market/MarketPage.tsx#SectorPanel`。
- 本机日历是否覆盖当天、是否有任何本人可见批次和指数身份，未验证。无许可、零覆盖、部分批次、接口失败各有不同的页面含义；X-01 需通过真实本机网关验证可区分。无需新建市场页或为填空触发补采。
- 全市场涨跌停证据、启用 regime 的条件见 `docs/contracts/T-A219-market-overview.md#3.1 资格池` 及 `src/backend/app/aggregates/market_overview.py#_overview`。覆盖门槛和 F25/G-02 参数未验证，本轮不以这些值决定页面可用性。
- 依赖/续做 #655 的指定日期名录核对、#660 的证券状态区间、#649 的日报涨跌停，分别需验证时点、归属和正式口径后入 main；它们属于后续扩展，不挡概览读已有缓存。#761/#686/#664 的采证、准入及补采不纳入本轮。未验证（仅据 PR 标题）。

### 3. 拆单

**M1206-MO-01　让概览截至时间与实际采用的行一致**

- 主角色：后端。依赖：无。麦蕊真调：否。
- 范围：`src/backend/app/aggregates/market_overview.py` 与 `tests/backend/unit`，在已有批次和日期选择之后，用最终参与各组件的行投影顶层时点。
- 验收：隔离旧批次为 999991.SH 构造先后两条可见报价，再给 999992.SZ 一条中间时点报价；GET /market/overview 返回末价，顶层取两个实际入选时点的较早者。
  增加本人未来修订、他人同码同日行和 999993.BJ；前两者不能进入结果，BJ 不计入沪深主宽度。重读不写快照，无材料仍为缺口。含未来行的旧批整批不可见，按旧批选择规则回落。刷新 /market，页头“更新于”与实际入选的最早行情时间一致。
- 回退：回退聚合投影与定点用例，索引、库内批次和历史快照都无需处理。

**M1206-MO-02　板块切换时只显示所选种类的回执**

- 主角色：前端。依赖：无。麦蕊真调：否。
- 范围：`src/frontend/src/api/marketQueries.ts`、`src/frontend/src/pages/market/MarketPage.tsx` 及 `src/frontend/src/pages/market` 内组件测试。
- 验收：先显示合成行业，再切同名概念并延迟概念响应；等待期间显示该类型的加载态，行业金额、领涨股和来源不能出现在概念列下。
  概念无记录时显示该种类空态；概念请求失败时显示错误。切回行业可重用行业自身缓存。指数和主宽度在切换过程中仍可读。
- 回退：回退板块查询和渲染变更，无接口变更。

## ③ 禁投冷静期

### 1. 现状

- `src/backend/app/api/v1/restrictions.py#list_restrictions` 按本人、类别、目标类型、游标列出未软删项；`src/backend/app/api/v1/restrictions.py#_status` 根据截止和删除时点投影状态。名称缺证可伴随 gap。
- `src/backend/app/api/v1/restrictions.py#create_restriction` 支持幂等键；`src/backend/app/api/v1/restrictions.py#_validate_target` 校验证券、可见策略、本人实例；`src/backend/app/api/v1/restrictions.py#_validate_until` 要求冷静期给出有时区的未来时刻。
- `src/backend/app/api/v1/restrictions.py#delete_restriction` 在本人事务锁下软删并重查，返回已释放、仍阻断的原因 ID 和缺口。`src/backend/app/signals/service.py#recheck_restriction` 结合候选发生时点与其他限制决定是否释放。
- `src/backend/app/signals/service.py#write_candidate` 创建候选时匹配限制区间，产生 BLOCKLISTED、COOLING_OFF 或 USER_MUTED。`src/backend/app/signals/service.py#release_due_schedule_reasons` 处理定时释放；`src/backend/app/api/v1/candidate_signals.py#list_reasons` 提供原因读口。
- `src/backend/migrations/versions/0001_baseline.py#upgrade` 建 user_restrictions；`src/backend/app/db/tables/signals.py#user_restrictions` 有本人、目标、until、removed_at 等字段。`src/backend/migrations/versions/0041_tb244_same_template_cooldown.py#upgrade` 加入同模板冷却专用原因码。
- 同模板冷却由 `src/backend/app/signals/service.py#same_template_cooldown` 判定。止损事件则由 `src/backend/app/risk/rc1.py#assess` 判别，`src/backend/app/risk/worker.py#task` 驱动，`src/backend/app/risk/events.py#record` 留证。
- 手工冷静期由本人填截止时间。另两种规则在 `config/risk_controls.yaml#cooling_off_after_stop`、`config/risk_controls.yaml#same_template_cooldown_days` 各有配置：止损后自动冷静期默认关闭、配置 3 天；同模板冷却配置 3 个交易日。规则语义见 `docs/api-contract.md#RS-02 同模板冷却`、`docs/api-contract.md#RS-03 止损后冷静期`。
- `src/frontend/src/pages/restrictions/RestrictionsPage.tsx#RestrictionsPage` 已有列表空态、筛选、分页、新增、删除和重查结果。`src/frontend/src/pages/restrictions/RestrictionTargetPicker.tsx#RestrictionTargetPicker` 按目标种类切换选择器。`src/frontend/src/api/restrictionQueries.ts#invalidateRestrictionDependents` 更新相关候选和聚合查询。
- 接口契约见 `docs/api-contract.md#7.5 L3 实例、限制与风控`。已有 `tests/backend/unit/test_tt127_restrictions_e2e.py#test_cooling_off_requires_timezone_and_future_until`、`tests/backend/unit/test_tt127_restrictions_e2e.py#test_delete_recheck_gap_is_not_reported_as_release`、`src/frontend/src/pages/restrictions/t-f68-restrictions.test.tsx#创建限制使用官方字段且不带 user_id`。

### 2. 缺口

- 页面额外读取 active 的 SAME_TEMPLATE_COOLDOWN，但只渲染第一页非空 items；失败或仍在加载时该区消失，第二页原因不可达。见 `src/frontend/src/pages/restrictions/RestrictionsPage.tsx#RestrictionsPage`。手工限制主表已有分页，两条查询要各自验收。
- RS-03 要求可选止损事件生成限制。现行 worker 调 record，record 写 risk_events；两者未见依据该开关创建 user_restrictions 的分支。见 `src/backend/app/risk/worker.py#task`、`src/backend/app/risk/events.py#record`、`docs/api-contract.md#RS-03 止损后冷静期`。默认关闭，可先交付手工日用。
- RS-03 的事件引用、到期交易日 15:00 解除条件在契约标未验证；首日计入规则、日历缺失的处理需先定稿。手工单不套用 3 日默认值。来源同上。
- 依赖/续做 #580 对齐 §7.5 三处接口描述；依赖/续做 #584 在隔离 PG 证明 DELETE 释放与 remaining 路径。入 main 前用同一最终契约核对释放 ID、剩余 ID、缺口与软删持久化；未验证（仅据 PR 标题）。不另拆 DELETE 修复单。
- 本机已登录会话的新增、删除、刷新后仍可重读，以及候选原因与同一用户一致，均未验证，纳入 X-01 的隔离账户验收。

### 3. 拆单

**M1206-CD-01　限制页完整呈现同模板原因的查询结果**

- 主角色：前端。依赖：无，沿用原因读口。麦蕊真调：否。
- 范围：`src/frontend/src/pages/restrictions/RestrictionsPage.tsx`、`src/frontend/src/api/restrictionQueries.ts` 与 `src/frontend/src/pages/restrictions` 的页面测试。
- 验收：分别返回加载中、明确空列表、两页合成原因和请求失败；能读到第二页 999992.SZ 的原因与解除时点，失败时显示“无法读取”并可重试。
  主表即使为空或查询成功，也不能替另一项失败查询断言“无限制”。切用户后只展示新用户的原因。
- 回退：回退附属原因区和专用查询，原手工增删仍沿原接口。

**M1206-CD-02　按已确认的止损规则生成本人冷静期**

- 主角色：后端。依赖：续做 #580 的限制契约，并在本 PR 先确认 RS-03 日期与事件关联口径。麦蕊真调：否。
- 范围：`src/backend/app/risk/events.py`、`src/backend/app/risk/worker.py`、`src/backend/app/db/tables/signals.py`、`src/backend/migrations/versions`、`docs/api-contract.md` 与 `tests/backend/unit`。仅在需持久化事件关联时增加向后兼容的可空字段及唯一约束。
- 验收：用虚构账户及本地合成日历，关开关仅留风险事件；开启后同一次止损反复检查只生一条可追溯的本人限制，止盈和他人事件均不触发。事件与限制同事务成功或回滚。
  节假日按已确认的开市序列跨日，到期前候选带 COOLING_OFF，到期重查后只解除到期原因。缺日历保留可诊断缺口，重试不重复生成。在 /restrictions 按冷静期筛选，刷新后能看到唯一一条本人证券限制及正确的北京时间截止。
- 回退：关闭事件生成开关并回退写入逻辑，已生效限制继续按既有到期/软删规则处理。保留可空列和审计事实，禁止为降级清记录。

## ④ 复盘页

### 1. 现状

- 本人复盘列表和详情由 `src/backend/app/api/v1/reviews.py#listing`、`src/backend/app/api/v1/reviews.py#detail` 提供；创建首版走 `src/backend/app/api/v1/reviews.py#create`，版本列表、指定版、追加版本分别走 `src/backend/app/api/v1/reviews.py#versions`、`src/backend/app/api/v1/reviews.py#version_detail`、`src/backend/app/api/v1/reviews.py#revise`。
- `src/backend/app/reviews/service.py#_validate_links` 要求计划或证券至少其一，检查计划及关联版本；选择成交时同时校验成交与账户归属。`src/backend/app/reviews/service.py#_visible_trade_rows` 按保存时点、是否实际成交及作废时点筛选证据。
- `src/backend/app/reviews/service.py#_new_version` 将版本、选入的成交和快照关联；`src/backend/app/reviews/service.py#revise` 校验底版号后追加。`src/backend/app/reviews/service.py#version_body` 从冻结快照投影版本。
- `src/backend/migrations/versions/0001_baseline.py#upgrade` 创建 reviews、review_versions 及版本号唯一约束；`src/backend/app/db/tables/reviews.py#review_versions` 有计划版本、成交引用与 snapshot_id。首版笔记和续版可以沿用该结构。
- 四项结果指标的计算口径待定。契约要求暂存/展示 null、样本数 0、small_sample=true，逐指标说明 no_source。见 `docs/api-contract.md#7.8.4 指标、证据与时点`、`src/backend/app/reviews/service.py#OUTCOME_METRICS_ENABLED`、`src/backend/app/reviews/service.py#_compute_outcome_metrics`。
- `src/frontend/src/pages/reviews/ReviewsPage.tsx#Reviews` 有新建、筛选、空列表和追加加载，保存后跳详情。`src/frontend/src/pages/reviews/ReviewTrades.tsx#useReviewTrades` 按本人账户、证券与区间选择成交；无可选成交时仍可写笔记。
- `src/frontend/src/pages/reviews/ReviewDetailPage.tsx#OwnedDetail` 显示历史版本、判断及排除成交提示；`src/frontend/src/pages/reviews/ReviewDetailPage.tsx#ReviewVersionEditor` 在版本冲突后保留草稿、提示核对最新版。
- `src/frontend/src/api/reviewQueries.ts#useReviewIdemMutation` 管理提交的幂等键；`src/frontend/src/api/reviewQueries.ts#reviewKeys` 把用户纳入详情缓存键。用例见 `src/frontend/src/pages/reviews/g-test-568-review-version.test.tsx#验收5：版本冲突 409 后，未保存笔记和已改标签仍留在草稿中`。
- 保存、重读及隔离的测试见 `tests/backend/unit/test_tt128_reviews_e2e.py#test_post_reviews_freezes_four_empty_outcome_metrics_and_gaps`、`tests/backend/unit/test_tt128_reviews_e2e.py#test_versions_keep_old_snapshot_metrics_and_evidence_frozen`、`tests/backend/unit/test_tt128_reviews_e2e.py#test_review_trade_and_account_must_both_be_owned`。

### 2. 缺口

- 若选入能组成已平仓配对的成交，保存仍会先查询基准与个股日线，再将四指标置空。`src/backend/app/reviews/service.py#_compute_outcome_metrics` 会合并 market_as_of；`src/backend/app/reviews/service.py#_market_rows` 的查询没有本人许可谓词。这使未用于输出指标的行情也可能进入新版本的截至时点。
- `src/backend/app/api/v1/reviews.py#Judgement` 已有条件文字、三态判断及备注；首版表单却固定发送空 judgement，修订表单只透传当版判断。见 `src/frontend/src/pages/reviews/ReviewsPage.tsx#Reviews`、`src/frontend/src/pages/reviews/ReviewDetailPage.tsx#ReviewVersionEditor`。用户可写自由笔记，但无法从页面记录“这个判断是否兑现”。
- 本机按批准账户打开空列表、仅写笔记、刷新后按版重读，以及无许可时仍可保存的组合未验证。测量结果页应能显示缺口；不能用模拟跟踪收益填四项实际指标。口径见 `docs/api-contract.md#7.8.4 指标、证据与时点`。
- 已开 #620 涉及盘后日报的卡片与旧快照，#626 涉及个股页与日报的共用读取层；未验证（仅据 PR 标题）。两者入 main 前各按日报或个股入口核验，均不承接复盘不可变版本写入。复盘日用不依赖这两个 PR。

### 3. 拆单

**M1206-RV-01　指标关闭时只冻结本人可见证据**

- 主角色：后端。依赖：无。麦蕊真调：否。
- 范围：`src/backend/app/reviews/service.py`、`src/backend/app/reviews/metrics.py` 与 `tests/backend/unit`。在行情读取前处理关闭分支，继续做计划、成交、导入提交时点和作废校验。
- 验收：给隔离本人账户两笔可配对的虚构 999991.SH 成交，保存首版及续版；对行情读取设失败哨兵，两次保存都成功。改变他人行情时点不会改变本版 data_as_of。
  四指标均为 null、n=0，逐项带 no_source；已剔除的引用仍记录为 excluded_trade_ids，旧版仍返回原冻结值。无账户、无成交的纯证券笔记也可保存。从 /reviews 打开该笔记，刷新后仍能读到原文、空指标及缺口。
- 回退：回退计算分支；只影响其后新建版本的计算。保留既有版本与快照，不对历史复盘重算。

**M1206-RV-02　在复盘中录入和修订判断标注**

- 主角色：前端。依赖：无，复用既有 Judgement 接口。麦蕊真调：否。
- 范围：`src/frontend/src/pages/reviews/ReviewsPage.tsx`、`src/frontend/src/pages/reviews/ReviewDetailPage.tsx` 和同目录页面测试。
- 验收：从“暂无复盘记录”新建 999992.SZ 的笔记，可选填判断文字、已满足/未满足/未知及备注。保存后在第一个版本详情逐项可见；不填时原有新建流程仍可用。
  修订后第二版可见新判断，第一版仍显示原文；模拟并发返回 409，保留草稿，展示冲突，用户核对最新版后才可再次提交。禁止用收益推断 fulfilled。
- 回退：回退编辑控件与提交映射，已经保存的判断仍能用原详情读出。

## 依赖、派单与交付

### 共用的本机验收单

**M1206-X-01　从回环网关完成一次每日流程**

- 主角色：测试。依赖：M1206-RT-03、M1206-MO-01、M1206-MO-02、M1206-CD-01、M1206-RV-01、M1206-RV-02；依赖/续做 #580、#584 的删除契约与隔离库结果。麦蕊真调：否。
- 范围：`tests/e2e` 内增加四入口的隔离浏览器用例，在 `deploy/runbooks/wrapup-deploy.md` 的验证清单补本机走查。走现有网关、API 与构建后的页面，使用预置的虚构已批准账户，不连接真实账户。
- 启动依据：`deploy/runbooks/wrapup-deploy.md#新网络层在 Windows Docker Desktop 上的启动顺序` 给出 postgres/redis 健康、迁移、Timescale、角色、策略种子、应用服务与网关的顺序；`deploy/runbooks/wrapup-deploy.md#验证清单` 给出网关存活及页面抽查。
- 环境：在与用户库分离的本机复演栈执行，关闭真实采集和外呼；新库走既有迁移。直接用浏览器访问网关，不用前端开发服务器替代。目标机若已有服务，先核对已部署版本和监听地址。

验收顺序如下，各步均以用户可见行为和本机读口为准。

1. 浏览器打开 `http://127.0.0.1:8080/health/live` 得到成功响应；再访问站点根并使用虚构已批准账户登录，进入今日关注。用同一回环地址刷新深链，页面与 API 均能重新加载。
2. 在交易终端和个股查看合成自选。分别送入有时点、已过期、缺来源、停牌材料。断开并恢复模拟推送，观察原时点与状态。无许可时任何读取都不触发外呼。
3. 从更多进入市场概览。本人只有部分行情时能看日期、主范围、缺口和空指数；模拟无日历时看到接口错误而非“全市场零成交”。切换行业/概念与直接刷新 /market 均可恢复。
4. 从更多进入限制页。创建同一虚构证券的禁投和带北京时间截止的手工冷静期，加一条命中的合成候选；核对候选原因和到期信息。删除其中一个，刷新后仍能看见另一原因及软删后的重查结果。
5. 从更多进入复盘页。无成交先存笔记和判断，再追加一版；重新载入详情、旧版和列表筛选，验证值仍在。第二个虚构用户用相同详情地址不可读。使用的合成账户与真实账本隔离。
6. 关掉模拟上游，保留数据库和本人测试会话，重新打开四页；仍能读合格旧数据、维护限制与笔记。留存仅含版本、步骤和通过/失败原因的记录。

- 回退：回退本单的冒烟用例和走查说明，保留其他单的定点用例。无需关停用户服务、清库或降级迁移。

### 依赖图

箭头表示后单的验收前置，方括号为已开 PR。不同分支可并行。

```text
M1206-RT-01 ─┐
M1206-RT-02 ─┼─→ M1206-RT-03 ───────────┐
[#583] ──────┘                          │
M1206-MO-01、M1206-MO-02 ───────────────┤
M1206-CD-01、[#580]、[#584] ────────────┼─→ M1206-X-01
M1206-RV-01、M1206-RV-02 ───────────────┘
[#580] + RS-03 口径确认 ─→ M1206-CD-02（可选事件链）
M1206-RT-03 + M1206-X-01 + 本人批准 ─→ M1206-RT-04（等用户 12-07 回来恢复）
```

### 建议派单顺序

- 第一批立即并行：M1206-RT-01、M1206-RT-02、M1206-MO-01、M1206-MO-02、M1206-CD-01、M1206-RV-01、M1206-RV-02。两项后端行情工作若共用百分比格式函数，由 RT-01 负责该函数，MO-01 只改选行与时点，分别验收。
- 同步由现有作者续做 #583、#580、#584，复核最终 SHA，查明与 main 是否仍有实际差异。若已等价落地，记录入口和命名测试，直接使用该证据，不复制提交。
- 第二批先交 M1206-RT-03 的离线个人链；各功能合入后交 M1206-X-01 的本机走查。模拟采集可贯通时，不要求用户先恢复外呼。
- 可选事件链 M1206-CD-02 在 RS-03 规则确认后单独交付，默认关闭。它可与贯通验收并行，手工建立或到期的冷静期应独立可用。
- M1206-RT-04 整单等用户 12-07 回来恢复。届时先确认本人批准的目标与范围；继续暂停时仍可交付离线日用成果。

### 风险与未验证清单

| 条件 | 对每天使用的影响 | 验证责任与处置 |
|---|---|---|
| 回环端口被覆盖、Windows 服务版本落后或同源配置不符（未验证） | 登录、刷新深链或保存可能失败。 | X-01 按实际网关、正式前端构建、迁移版本和 Host 验；生产部署另行授权。 |
| 本人缓存为空、许可不可用、当日日历未覆盖（目标机未验证） | 无法显示当天行情，空数据与请求失败需要区别。 | RT-03/X-01 用隔离材料逐类复演，允许页面显示缺口；手工限制和笔记独立验。 |
| 真实行情时效、供应商量额单位、可持续频率与额度未验证 | 数据可能滞后，成交量解释可能有误。 | RT-04 等用户 12-07 回来恢复；有单位证据才展示换算，不以工程轮询值承诺供应商时效。 |
| 市场资格池覆盖、真实限价材料和 regime 阈值未验证 | 小样本不能代表全市场，参考区间可能为空。 | MO-01 保留范围、观察日和缺口；真实全市场验证后置，不作为开页条件。 |
| 止损事件起算与解除条件未验证 | 自动限制可能提早或过迟解除。 | CD-02 先固定日历边界、重复事件和缺证处理，再验开关两态；手工截止按本人输入。 |
| 实际成交四指标仍待正式口径卡 | 可保存复盘笔记和证据，收益数值暂缺。 | RV-01 核验空指标与归属；留待口径定稿后另审，禁止把模拟收益作为实际收益。 |
| 在途 PR 的内容、冲突与 CI 未验证 | 标题相似不保证相同的接口或用例已合入。 | 各主角色合前按最终差异核对；分钟历史补采 #621/#600、自选补采 #738/#740 与主线读缓存分开。 |
| BJ 日线门闩契约待合入 | 单只 BJ 夹具和盘中观察不能作为正式日线写入准入。 | 按 `docs/threat-model.md#写库门闩`，依据为 #182 分支契约；本轮不写市场日线，也不据样本授予确认。 |

现场记录分两份：X-01 记本机门户与离线日用的结果；RT-04 等用户 12-07 回来恢复，单记上游实收结果。
例如未配置隔离 PG 时复盘验收会跳过，见 `tests/backend/unit/test_tt128_reviews_e2e.py#_database_url`。派单后须看到相关用例实际执行再登记通过。

**拆单总数：11 单**，其中实时行情 4、市场概览 2、禁投冷静期 2、复盘 2、共用 1。10 单可离线实施；其中 CD-02 另有规则前置。仅 RT-04 涉及麦蕊真调。已有 PR 均按续做或后续扩展处理，未计入新增数。
