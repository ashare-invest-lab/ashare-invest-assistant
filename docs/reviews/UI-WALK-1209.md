# UI-WALK-1209｜8080 逐页实测走查（只读基线）

- 实测时间：2026-12-09 10:20 MST（2026-12-10 01:20 CST），应用侧交易日 2026-12-10、时段 `pre_open`。
- 工具：Playwright 1.64.1 + `chromium_headless_shell-1234`（缺 `libnss3/libnspr4/libasound2`，用 `apt-get download`＋`dpkg-deb -x` 解到私有目录后以 `LD_LIBRARY_PATH` 启动，未动系统）；视口 1600×1000，另有 900/800/700/600 高实测。
- 范围：`routes.tsx` 全部 49 条 path（52 次页面加载，含 3 只个股样本与终端二轮），逐页打开并记录。
- 边界：只登录与浏览，只发 GET；未点任何写库、下单、启用策略、保存设置的按钮；未改代码、运行树、.env、库；未重启容器；未调麦蕊。
- 脱敏：报告与产物中的数字统一替换为 `#`、uuid 为 `<id>`、证券代码为 `#.SH/#.SZ`；不写证券名称、价格、持仓金额、口令、令牌、user_id、licence_id；持仓只写条数。
- 产物（不进 Git）：`F:/workspace/team/reports/UI-WALK-1209/` 下 `walk.json`（逐页记录）、`apiinv.json`（73 次只读接口探针）、`term2.json`（终端视口实测）、`text/*.txt`（52 份整页文本）、72 张截图。
- 归组口径：`G0–G12` 取 `origin/orch/tmux-direction` 的 `docs/reviews/ROOT-1209-plan.md`（r2，`233d6b62`）；我两份报告的组标为 `INDEP-G1…G7`；对不上的写「新」。

## 一、结论摘要（实测）

1. **49 条路由全部能打开**（文档状态 200），无页面级异常；唯一的控制台错误来自「用不存在 ID 探测详情页」得到的 404（8 条路由）。**没有任何一条路由是「打不开」**——用户看到的全部问题都是「打开后为空／缺失／过期」。
2. **「数据不能自动补全」在页面上可直接量化**：`GET /api/v1/market/overview` 的 `basis.missing=4543`（12-09 收盘口径缺失家数）；管理端告警原文「2026-12-09 19:00 收盘复检（# 人）：仍缺 #；17:40 缺 #，已补齐 #，单列 # 项 `daily_bars.close_recon`」。
3. **点名个股「显示不正常」的直接症状已定位到三处**：① 日线最后一根停在 **2026-12-07**（另两只样本为 12-09），日报逐股卡片显示「归档行情（未复权）· 收盘价 —（缺数据）· 涨跌幅 —（缺数据）」「本卡归档状态 不可用」，而其余 5 只为「部分缺失」且有收盘价；② 终端行情头现价有值但涨跌额/涨跌幅显示「—」；③ 日 K 因 `stale` 在页面显示「数据已过期（截至 2026-11-13 15:06:59）」。
4. **「只见日线看不到分钟线」在个股页是默认周期问题，不是没有数据**：点名个股与深市样本切到「分时」后**确实画出图**（240 根 / 238 根，`data_as_of` 2026-12-09 15:00 / 14:58）；沪主板样本切分时为「不可用」。
5. **但分钟线确有采集缺口**：沪主板样本 `freq=1m` 返回 `items=0 / unavailable / no_source`（库里该码有 12-07 的 480 根，读口只给当前交易日）；分时还带 `auction`（开盘竞价量额归属待核）与 `pre_close`（本人证书无上一开市日终值）两类缺口；`is_final` 全为 `false`。
6. **前复权与周 K 双双恒空**：三只样本 `freq=d&adjust=qfq` 全部 `items=0 / unavailable / no_source`；周 K 对 `adjust=qfq` **与** `adjust=none` 都返回 0 根（前端回落条件只写 `freq==='d'`，周 K 不回落），页面文案「无周 K 数据：无数据源」「数据暂不可用：无数据源（行情读取源尚未接入）」。
7. **财务／资金流／因子／公告四个页签三只样本全部 `unavailable`**，缺口原文统一为「本人证书下此数据集尚无可用来源」；周期分类三只都显示「数据不足」（`suitable` 长度 0、`inputs_missing` 11 项、6 个 `data_missing` 封顶，证据全部 `provider=user_input`）。
8. **信号侧全链路为空**：策略实例 0、候选信号 0、建议 0、计划 0、计划草案 0、提醒 0、复盘 0、通知 0、限制项 0；策略库只有 3 个模板且全部「草稿（该版本暂不可启用）」「暂无健康度」；策略详情「内部检验：未做」。
9. **日报是「有内容但全是缺口」**：2026-12-09 日报已生成（生成于 17:30:16），但「数据截至 2026-11-28 00:00」，页面自述「缺口日报；不代表正式卡或真实闭环验收通过」「模板解释（非 AI 生成）」「提示词版本：未提供」「验证状态未提供（旧版存档）」。
10. **终端分时没有被裁掉**：视口 1600×1000/900/800/700 下分时区完整可见（`top/bottom` 均在视口内），只有 600 高时底部被裁约 22px。**page-map 的 F2 在本机实测基本不成立**。

## 二、逐页总表（49 路由）

「报错」列只记控制台错误与页面异常；接口 4xx/5xx 单列在第五节。截图名均在 `F:/workspace/team/reports/UI-WALK-1209/`。

| # | 路由 | 打开 | 空块或「数据缺失」提示（原文节选） | 报错 | 截图 | 组 |
|---|---|---|---|---|---|---|
| 1 | `/` → `/today` | 是 | 同 2 | 无 | 01-root.png | — |
| 2 | `/today` | 是 | 「大盘环境：未知／不可用」；「2026-12-10 日报尚未生成（收盘后生成）」；重点关注 4 行全为「候选信号 无」「不适用 — 开盘后显示。」「已过期」；「待确认的计划草案 无／风险提示 无／今日解除的不可执行原因 无／今日失效 无／提醒 无／计划触发 无」；「数据缺口 … 数据完整」 | 无 | 02-today.png | G10c、G6、B5、F4、新 |
| 3 | `/terminal` | 是 | 「当日盈亏 —（缺少计算基准）」；「大盘环境 —」；「数据 部分缺失／部分持仓缺少当日现价。」；6 行全「暂无候选信号卡」；「日 K（不复权，前复权数据不可用已回落）」 | 无 | 03-terminal.png | G1、G2、G6、G10 |
| 4 | `/suggestions` | 是 | 「当前筛选没有候选信号卡／可调整卡片状态或证券代码筛选；空列表不代表没有风险或已有模拟结果。」 | 无 | 04-suggestions.png | G6 |
| 5 | `/risk-controls` | 是 | 6 项风控可读；「评价只用缓存，不拉取外部行情；缺口不代表通过。」 | 无 | 05-risk-controls.png | 正常 |
| 6 | `/daily-reports` → `/daily-reports/2026-12-09` | 是 | 见第三节 3 | 无 | 06-daily-reports.png | G1、G2、G4、G5、G6、G10b、新 |
| 7 | `/reports` → 同上 | 是 | 同 6 | 无 | 07-reports.png | 同 6 |
| 8 | `/portfolio` | 是 | 「已过期」；「数据时间 2026-12-07 15:00；exposure.sector：无数据源 — 暂无行业分类数据，行业暴露不展示」 | 无 | 08-portfolio.png | 新、G11 |
| 9 | `/portfolio/import` | 是 | 导入向导，无空块 | 无 | 09-portfolio-import.png | 正常 |
| 10 | `/market` | 是 | 见第三节 6 | 无 | 10-market.png | G1、G4、G9、G10a、G11 |
| 11 | `/market/overview` | 是 | 同 10（同一 MarketPage） | 无 | 11-market-overview.png | 同 10 |
| 12 | `/settings` → `/settings/profile` | 是 | 个人设置（含改密表单） | 无 | 12-settings.png | 正常 |
| 13 | `/settings/profile` | 是 | 同 12 | 无 | 13-settings-profile.png | 正常 |
| 14 | `/settings/data-licence` | 是 | 「状态 可用／档位（自报）钻石版Quant Pro／到期日（自填）未填写到期日／设置时间 2026-11-08 05:00:56／最近验证 2026-11-15 08:16:59／最近错误 —／暂停至 2026-12-09 18:34:49」 | 无 | 14-settings-data-licence.png | G12 |
| 15 | `/discover` → `/strategies` | 是 | 同 16 | 无 | 15-discover.png | G7 |
| 16 | `/strategies` | 是 | 3 个模板全为「暂无健康度」＋「v1／v2 · 草稿（该版本暂不可启用）」 | 无 | 16-strategies.png | G6、G7 |
| 17 | `/strategy-cards` | 是 | 3 张卡「暂无表现记录」 | 无 | 17-strategy-cards.png | B7、G7 |
| 18 | `/strategy-instances` | 是 | 「还没有策略实例。到「策略库」启用一个模板即可创建。」 | 无 | 18-strategy-instances.png | G6 |
| 19 | `/candidate-signals` | 是 | 「没有符合条件的候选信号」 | 无 | 19-candidate-signals.png | G6 |
| 20 | `/candidates` | 是 | 1 行「研究中」，无空块 | 无 | 20-candidates.png | 正常 |
| 21 | `/plan-drafts` | 是 | 「没有符合条件的计划草案」 | 无 | 21-plan-drafts.png | G6 |
| 22 | `/plans` | 是 | 「没有符合条件的计划」 | 无 | 22-plans.png | G6 |
| 23 | `/alerts` | 是 | 「没有符合条件的提醒」 | 无 | 23-alerts.png | G6 |
| 24 | `/reviews` | 是 | 「暂无复盘记录」；「产品计算基准 #.SH（未验证）」 | 无 | 24-reviews.png | G6、新 |
| 25 | `/notifications` | 是 | 「暂无通知」；「实时推送已连接」 | 无 | 25-notifications.png | 正常 |
| 26 | `/restrictions` | 是 | 「暂无限制项。你可以在上方新增禁投、冷静期或屏蔽。」 | 无 | 26-restrictions.png | 正常 |
| 27 | `/admin` → `/admin/users` | 是 | 「没有符合条件的用户」（待审筛选） | 无 | 27-admin.png | 正常 |
| 28 | `/admin/users` | 是 | 同 27 | 无 | 28-admin-users.png | 正常 |
| 29 | `/admin/ingest` | 是 | 「数据新鲜度」空表；告警「2026-12-09 19:00 收盘复检（# 人）：仍缺 #；17:40 缺 #，已补齐 #，单列 # 项 `daily_bars.close_recon`」；24 小时上游错误 6 类 | 无 | 29-admin-ingest.png | B6、G1 |
| 30 | `/admin/data-licences` | 是 | 2 行（1 行「未设置」、1 行「可用」） | 无 | 30-admin-data-licences.png | 正常 |
| 31 | `/admin/securities/reconciliation` | 是 | 「没有未关闭的差异」 | 无 | 31-admin-securities-reconciliation.png | 正常 |
| 32 | `/admin/strategy-gates` | 是 | 3 条晋级记录（各 6 个门禁） | 无 | 32-admin-strategy-gates.png | 正常 |
| 33 | `/admin/*` | 是 | 「管理后台／页面骨架已就位（…），功能在后续任务按契约接入。」 | 无 | 33-admin.png | 占位 |
| 34 | `*` | 是 | 「页面不存在」 | 无 | 34-root.png | 正常 |
| 35 | `/login` | 是 | 已登录仍渲染登录表单（无跳转） | 无 | 35-login.png | 新（轻微） |
| 36 | `/register` | 是 | 「当前不开放注册／本系统为自用部署，账号由管理员通过命令行创建。」 | 无 | 36-register.png | 正常 |
| 37 | `/account-status` | 是 | 「账号正在审核中／管理员审核通过后即可登录。审核期间不会创建登录会话，也不会保存你的任何持仓数据。」 | 无 | 37-account-status.png | 新（误导） |
| 38 | `/suggestions/:id` | 是（探测 ID） | 「加载失败：内容不存在或已删除（NOT_FOUND · req_…）」 | 控制台 1 条 404 | 38-suggestions-id.png | 正常（无实例） |
| 39 | `/strategies/:id` | 是（真实 ID） | 「健康度：暂无健康度」；「内部检验：未做；方法：—；日期：—」；「不可用」；跟踪「—（缺口：样本不足）n=#（样本少）」；「缺口 · no_losing_samples · 无数据源：模拟跟踪缺少已核实依据」 | 无 | 39-strategies-id.png | G7、B7 |
| 40 | `/candidate-signals/:id` | 是（探测 ID） | 「加载失败：内容不存在或已删除（NOT_FOUND · req_…）」 | 控制台 1 条 404 | 40-candidate-signals-id.png | 正常 |
| 41 | `/candidates/:id` | 是（真实 ID） | 「部分数据缺失：尚未发布（研究候选本版只用证券主数据与本人记录，行情、因子类规则尚未接入）；尚未发布（停牌状态尚未接入，反证未列停牌）；无数据源（行业分类数据尚未接入，未做同行业集中度（RC#）提示）」 | 无 | 41-candidates-id.png | G3、G11 |
| 42 | `/plan-drafts/:id` | 是（探测 ID） | 「加载失败：内容不存在或已删除（NOT_FOUND · req_…）」 | 控制台 1 条 404 | 42-plan-drafts-id.png | 正常 |
| 43 | `/plans/:id` | 是（探测 ID） | 整页错误框，无空块 | 控制台 1 条 404 | 43-plans-id.png | 正常 |
| 44 | `/alerts/:id` | 是（探测 ID） | 同 43 | 控制台 1 条 404 | 44-alerts-id.png | 正常 |
| 45 | `/reviews/:id` | 是（探测 ID） | 同 43 | 控制台 1 条 404（2 个 404 请求） | 45-reviews-id.png | 正常 |
| 46 | `/daily-reports/:date` | 是 | 同 6 | 无 | 46-daily-reports-date.png | 同 6 |
| 47 | `/reports/:date` | 是 | 同 6 | 无 | 47-reports-date.png | 同 6 |
| 48 | `/portfolio/import/:batchId` | 是（探测 ID） | 「加载失败：内容不存在或已删除（NOT_FOUND · req_…）」 | 控制台 1 条 404 | 48-portfolio-import-batchId.png | 正常 |
| 49 | `/stocks/:code`（3 样本 × 6 视图） | 是 | 见第三节 4 | 无 | 49-stocks-code-stock-a.png、50-stocks-code-stock-b.png、51-stocks-code-stock-c.png ＋ 18 张视图图（`49-stock-a-*.png` 等） | G1、G2、G3、G5、G9、新 |
| 50 | `/terminal`（二轮：点名行＋视口） | 是 | 见第三节 5 | 无 | 52-terminal-walk2.png、52-terminal-default-row.png、52-terminal-vh800.png | G8（推翻）、G9 |

## 三、重点页详述

### 1. 首页／今日关注（`/today`）

- 接口：`GET /api/v1/today` → `data_status=partial`、`data_as_of=2026-12-09T15:00:00+08:00`、`trade_date=2026-12-10`、`session=pre_open`、`gaps` 1 条（`no_source`「部分持仓缺少当日现价。」）、`market={regime:null, regime_position_range:null, data_status:unavailable}`、`focus.items` 4 条、每行 `suggestion=null`。
- 页面：大盘环境「未知／不可用」；日报「2026-12-10 日报尚未生成（收盘后生成）」；对账「存在差异差异 # 项，其中重要 # 项（截至 2026-11-29 07:00:31）」；重点关注 4 行的候选信号全「无」、做 T 视图全「不适用 — 开盘后显示。」、数据列全「已过期／数据时间 2026-12-09 15:00」；自选 6 条；计划草案／风险提示／解除原因／今日失效／提醒／计划触发六块全「无」。
- **「数据缺口」块显示「数据完整」，与接口自相矛盾**：接口 `gaps` 有 1 条 `no_source` 且 `data_status=partial`，页面仍显示「数据完整」。这与 page-map 的 B5 口径一致（今日 `data_gaps` 只取 `USER_INPUT_MISSING`），实测确认。
- **做 T 视图把未映射的原因码原样显示**：原文「t_view.session：不适用 — 开盘后显示。」——原因码 `t_view.session` 没有中文映射，直接印在页面上（新）。

### 2. 信号卡（`/candidate-signals`、`/suggestions`、`/strategies`、`/strategy-instances`）

- `GET /api/v1/candidate-signals?limit=50` → `items` 长度 0；`/api/v1/suggestions?status=active` → 0；`/api/v1/strategy-instances?limit=200` → 0；`/api/v1/strategies?limit=200` → 3 条且 `health=null`；`/api/v1/strategy-cards?limit=50` → 3 条且 `performance=null`。
- 页面文案：候选信号「没有符合条件的候选信号」；建议「当前筛选没有候选信号卡／…空列表不代表没有风险或已有模拟结果。」；实例「还没有策略实例。到「策略库」启用一个模板即可创建。」；策略库 3 个模板全「草稿（该版本暂不可启用）」「暂无健康度」。
- 策略详情（真实 ID）：「健康度：暂无健康度」「内部检验：未做；方法：—；日期：—」「不可用」，跟踪表三档全「—（缺口：样本不足）n=#（样本少）」，缺口原文「no_losing_samples · 无数据源：模拟跟踪缺少已核实依据」。
- 与 `G6`（启用路径锁死、求值输入未接线）＋`G7`（卡供给不足）完全一致；**页面侧没有额外过滤条件**（F9 成立），空是因为后端就是 0 条。

### 3. 盘后日报（`/daily-reports` → `/daily-reports/2026-12-09`）

- `GET /api/v1/daily-reports/2026-12-09` → `generated_at=2026-12-09T09:30:16Z`（北京 17:30:16）；`market={regime:null, regime_position_range:null, breadth:null, data_status:partial, gaps 4 条}`；`account={data_as_of:2026-11-27T16:00:00Z, pnl_day:null, position_vs_regime:null}`；`reconciliation={status:diff, as_of:2026-11-28T23:00:31…}`。
- 页面抬头：「日报日期 2026-12-09／生成于 2026-12-09 17:30:16／**数据截至 2026-11-28 00:00**」，状态「不可变快照／部分缺失」。
- 缺口原文（节选）：「market：无数据源 — 盘后报价待正式日线确认，市场宽度与涨跌停数量未核实；市场环境参数尚未批准；全市场成交额未核实；沪深有 # 只缺少合格的盘后报价。」；「pipeline.active_instances_missing：无数据源 — 策略装配缺口；未填造置信度、止损或正式卡批准。」；「pipeline.daily_bars_missing:#.SH：无数据源 — 策略装配缺口…」；「account.pnl_day：无数据源 — 部分持仓缺少当日收盘价，日盈亏不计算。」；每只股票「没有可用的本人建议；正式卡运行门禁或结论装配尚待完成。」；六维事实缺口四类码 `missing_input_or_warmup`、`unit_identity_or_frozen_producer_unverified`、`documented_unit_scope_pending_live_verification`、`source_unavailable`；情绪类「未登记适用于该交易日的限价规则版本；截止前未核实当日适用的风险警示状态；证券主档的观察日期晚于被核交易日；本许可截止前缺已确认的收盘日线」；「f.market_regime_idx：无数据源 — 日报截止前缺少本人同许可的当日沪深#指数日线」。
- 汇总块：「数据缺口 # 项（缺失不臆测；相关维度标为“未知”）」「涉及 # 只股票 · 市场 # 项 · 策略装配 # 项 · 日线 # 项 · 账户 # 项 · 本人建议 # 项 · 六维事实 # 项」。
- 本期总览自述：「日报整体解释 · 模板解释（非 AI 生成）」「提示词版本：未提供 · 验证状态：验证状态未提供（旧版存档）」「模板兜底」「缺口日报；不代表正式卡或真实闭环验收通过。」「未附段落引用；不补造出处。」
- 账户与市场：「存在差异 · # 处差异／对账于 2026-11-29 07:00:31」「当日盈亏 —（缺少计算基准）」「大盘环境 未知参考仓位区间：缺失」「市场宽度：缺失」；市场段「本机沪深上市名单共 # 只，已核实 # 只股票的麦蕊盘后报价…收盘价待正式日线确认」。
- 逐股卡片（持仓＋自选共 # 只）：5 只为「无变化／归档行情（未复权）· 收盘价 # · 涨跌幅 ±#%／本卡归档状态 部分缺失」，**点名个股为「收盘价 —（缺数据）· 涨跌幅 —（缺数据）／本卡归档状态 不可用」**；全部「本期未归档策略建议 · 盘后装配未找到启用的策略实例」「要点 无」「失效条件 无」「次日关注 无」。
- 归组：`G1`（日线缺口与收盘复检）、`G2`（`close_qfq` 等复权序列 `missing_input_or_warmup`）、`G4`（单位／生产者未核验、限价规则未登记）、`G5`（财务 `source_unavailable`、资金流）、`G6`（`active_instances_missing`、无本人建议）、`G10b`（指数日线缺）；**新**：账户与对账时点停在 11-27／11-28、解释层为模板兜底且验证状态缺失。

### 4. 个股页（3 样本 × 日K／分时／周K ＋ 财务／资金流／因子／公告）

样本：A＝点名个股（科创板，`board=star`）、B＝沪主板样本（`board=main`）、C＝深市样本（`board=main`）。

| 视图 | A 点名个股 | B 沪主板 | C 深市 |
|---|---|---|---|
| 日K `d&qfq` | `items=0 / unavailable / no_source` | 同左 | 同左 |
| 日K `d&none`（前端回落） | 250 根，`first=2025-11-24`、**`last=2026-12-07`**，`stale` | 250 根，`last=2026-12-09`，`fresh` | 250 根，`last=2026-12-09`，`fresh` |
| 日K 页面提示 | 「已过期」＋「数据已过期（截至 2026-11-13 15:06:59）」 | 「最新」 | 「最新」 |
| 分时 `1m&none` | **240 根**（09:31→15:00），`partial`，缺口 2 条 | **`items=0 / unavailable`** | **238 根**（09:31→14:58），`partial`，缺口 3 条 |
| 分时页面提示 | 「部分数据缺失：无数据源（开盘竞价量额归属待核）；无数据源（本人证书无上一开市日终值）」 | 「数据暂不可用：无数据源（该时段无可见的本人分钟行情）」＋空态「无分时数据（停牌或尚未开盘）：无数据源」 | 「部分数据缺失：无数据源（开盘竞价量额归属待核）；无数据源（缺 # 分钟）；无数据源（本人证书无上一开市日终值）」 |
| 周K `w&qfq`／`w&none` | 均 `items=0 / unavailable / no_source` | 同左 | 同左 |
| 周K 页面提示 | 「不可用」＋「数据暂不可用：无数据源（行情读取源尚未接入）」＋「无周 K 数据：无数据源」 | 同左 | 同左 |
| 财务／资金流／因子／公告 | 四个页签全 `unavailable`，缺口「本人证书下此数据集尚无可用来源」 | 同左（财务另有「暂无财务数据」） | 同左 |
| 周期分类 | 「数据不足」（`suitable` 0、`inputs_missing` 11、6 个 `data_missing` 封顶、证据 `provider=user_input`、`data_as_of=2026-11-09`） | 同左 | 同左 |
| 档案 | `partial`，5 条 `not_yet_published`「本人证书资料尚未取得」；行业 `null`、概念 0、总股本/流通股本 `null` | 同左 | 同左（另有 3 条曾用名） |
| 行情 | `t=2026-12-09T15:00:01`、`stale`、缺口 1 条「盘后快照 2026-12-09 15:00:01（北京时间）」 | `t=15:00:00`、`stale`、无缺口 | 同 B |

补充：`/api/v1/signals?security_code=…` 三只均 0 条；`/api/v1/candidates?…&security_code=…` 三只均 0 条；`is_final` 在 A、C 的分钟线里全为 `false`。

### 5. 终端页分时（`/terminal`）

- 列表 6 行（4 持仓＋2 自选），全部「暂无候选信号卡」「共识 无」「满足度 —」；账户条「当日盈亏 —（缺少计算基准）」「大盘环境 —」「数据 部分缺失／部分持仓缺少当日现价。」。
- 默认第一行：日 K 先请求 `d&qfq`（0 根、`unavailable`）→ 回落 `d&none`（120 根、`fresh`），页面「日 K（不复权，前复权数据不可用已回落）…已载入 # 根日 K」；分时 `1m&none` 240 根、`fresh`，图正常绘制（`min1-as-of` 显示 15:00）。
- 点名个股行：日 K 回落 `none` 120 根但 `stale`；分时 240 根、`partial`，缺口原文「bars.#.SH.1m.2026-12-09.auction：无数据源 — 开盘竞价量额归属待核」「bars.#.SH.1m.pre_close：无数据源 — 本人证书无上一开市日终值」；行情头现价有值、涨跌额/涨跌幅为「—」。
- **分时区可见性（推翻 F2）**：`1600×1000` `top=575/bottom=745`；`900` `499/669`；`800` `452/622`；`700` `452/622`；`600` `452/622`（`bottom` 超出视口约 22px，底部被裁）。即**只有视口高度低于约 620px 才会裁掉分时底部**。

### 6. 市场环境（`/market`、`/market/overview`）

- `GET /api/v1/market/overview` → `data_status=partial`、`gaps` **10 条**、`basis.missing=4543`、`indices` 6 条且每条 `amount=null`、`breadth.{limit_up,limit_down}=null`、`regime=null`、`regime_position_range=null`、`turnover_total=null`。
- 页面缺口原文：6 条「market.indices.#.SH／#.SZ：无数据源 — 指数成交额未验证。」；「market.breadth.limit_counts：无数据源 — 涨跌停来源字段和规则版本未验证。」；「market.regime：无数据源 — F#/G-# 参数未批准，未生成市场环境结论。」；「market.breadth：无数据源 — BJ 门闩待 T-A# §# 可信证据」；「market.turnover_total：无数据源 — 成交额批次覆盖或单位未验证。」
- 指数卡：6 张均「成交 —」「行情时点 15:00」＋「行情来源缺口：无数据源（指数成交额未验证。）」；指数图默认「分时」→ 「不可用」＋「bars.#.SH.1m：无数据源 — 该时段无可见的本人分钟行情」＋空态「无分时数据（停牌或尚未开盘）：无数据源」。
- 涨跌分布：上涨/平盘/下跌有值，**涨停「—」、跌停「—」、两市成交额「—」**；「大盘状态：市场状态 —　参考仓位区间暂不可用」。
- 板块资金：`GET /api/v1/market/sector-flows?kind=industry&sort=main_net_desc&limit=20` → `data_status=partial`、**`trade_date=2026-12-04`**、`data_as_of=2026-12-04T15:39:57+08:00`、20 行、`main_net=null`、`amount=null`、`up_count/down_count=null`、`leader.change_pct=null`；页面「盘后数据（2026-12-04 · 证监会行业）· 查询截至 2026-12-10 01:15:03」，缺口「sector_flows.industry.2026-12-09：尚未发布 — 2026-12-09 的板块资金尚无本人回执，显示 2026-12-04」与「来源不提供主力净流入口径，改按流入资金排序」。

## 四、新发现清单（对不上 G0–G12 或我两份报告的组）

| # | 现象（出处） | 判断 |
|---|---|---|
| N1 | 日 K `d&none` 响应的 `data_as_of` 在三只样本上**同为 `2026-11-13T15:06:59.x+08:00`**，与最后一根 bar（12-07／12-09）无关；A 因 `stale` 在页面显示「数据已过期（截至 2026-11-13 15:06:59）」，与实际「最后一根 12-07」不符（`apiinv.json` `bars_*_d_none`；截图 49-stocks-code-stock-a.png） | 读侧 `data_as_of` 取值可疑，会让用户误判缺口规模；建议查 `marketdata` 读口的 `data_as_of` 来源 |
| N2 | 持仓页 `/portfolio` 数据时间 **2026-12-07 15:00**，而 `/today` 与终端为 **2026-12-09 15:00**（截图 08-portfolio.png／02-today.png） | 两个页面估值时点不一致，用户会看到互相矛盾的「已过期」 |
| N3 | 日报「数据截至 2026-11-28 00:00」、`account.data_as_of=2026-11-27T16:00:00Z`、对账 `as_of=2026-11-28T23:00:31Z`（北京 11-29 07:00），而日报日期是 12-09 | 账户/对账链路的时点比日报日期早 11 天；plan 的 G1–G12 未单列此链路 |
| N4 | 日报「本期总览」为「模板解释（非 AI 生成）」「提示词版本：未提供」「验证状态未提供（旧版存档）」「模板兜底」「缺口日报；不代表正式卡或真实闭环验收通过」 | 解释层处于兜底状态且自述未验证；plan 未列 |
| N5 | 个股档案 5 条缺口原文为「本人证书资料尚未取得」，行业 `null`、概念 0、总股本/流通股本 `null`（三只样本一致） | 档案缺口的归因是「证书资料未取得」而非未采集；page-map 只记了空字段未给原因 |
| N6 | 做 T 视图把未映射原因码原样印在页面：「t_view.session：不适用 — 开盘后显示。」 | 前端原因码缺映射（`/today`） |
| N7 | 分时空态文案把「无数据源」说成「停牌或尚未开盘」：个股页「无分时数据（停牌或尚未开盘）：无数据源」、市场页指数同款 | F3 实测成立；终端页 `ChartPanel` 已按 gap 原因区分（未开盘/停牌/无授权/采集异常/非交易日/未采集），个股页与市场页未区分 |
| N8 | 周 K 对 `adjust=none` 也不回落（前端回落条件只写 `freq==='d'`），三只样本 `w&none` 均 0 根 | G3 的修复若只补 qfq，周 K 仍空；实测把「none 也要做」钉死 |
| N9 | 沪主板样本 `1m` 返回 `items=0/unavailable`，而库内该码有 12-07 的 480 根 | 分钟线读口只给当前交易日，历史交易日分钟线取不到；与采集覆盖（G9）是两件事 |
| N10 | 登录成功后默认落在 `/terminal`，而应用首页 `/` 指向 `/today` | 入口不一致（轻微） |
| N11 | 已登录用户访问 `/account-status`（无参数）显示「账号正在审核中／管理员审核通过后即可登录」 | 与实际已登录状态矛盾（轻微、误导） |
| N12 | 已登录访问 `/login` 仍渲染登录表单、不跳转 | 轻微 |
| N13 | 复盘页「产品计算基准 #.SH（未验证）」 | 基准证券未验证（轻微） |
| N14 | 数据证书页「到期日（自填）未填写到期日」「最近验证 2026-11-15 08:16:59」「暂停至 2026-12-09 18:34:49」（该时点已过，状态仍「可用」） | 归 G12（回执/授权生命周期），但「暂停至已过仍显示可用」需单独看 |

## 五、与 page-map（B1–B9／F1–F15）的实测对照

| 条目 | 实测结论 |
|---|---|
| B1 大盘环境/仓位区间/市场宽度恒未知 | **证实**：`/today`「大盘环境：未知／不可用」、`/market`「市场状态 —　参考仓位区间暂不可用」、日报「市场宽度：缺失」、风控页无评价缺口原文外，接口 `regime/regime_position_range/breadth` 全 `null` |
| B2 前复权日K空、周K恒空 | **证实**，并补一条：周 K 对 `none` 也空（N8） |
| B3 日报六维四键恒缺口 | **证实**：`main_net_#d`、`sw_l#`、`ind_rs#`、`ann_risk_count_#d` 均为 `unit_identity_or_frozen_producer_unverified` |
| B4 日报「次日关注」恒无、本股解释无供给 | **证实**：6 张逐股卡片「次日关注 无」，且「本期未归档策略建议 · 盘后装配未找到启用的策略实例」 |
| B5 今日失效／计划触发恒空 | **证实**：两块均「无」；另实测「数据缺口」块显示「数据完整」而接口有 1 条 `no_source` |
| B6 管理端「数据新鲜度」恒空表 | **证实**：`/api/v1/admin/ingest/status` 的 `freshness` 长度为 0，页面该区块无行 |
| B7 策略「内部检验」未做、卡「暂无表现记录」、跟踪三档 unavailable | **证实**：`internal_check` 页面「未做；方法：—；日期：—」，`performance=null`，跟踪三档「—（缺口：样本不足）」 |
| B8 门禁待执行时回放/统计空 | **未见空**：`/admin/strategy-gates` 3 条记录、每条 6 个门禁且首项 `result=pass`，`stale=false` |
| B9 数据证书无服务端筛选、暂停理由不返回 | **未验**（未点筛选、未核暂停理由字段） |
| F1 个股页默认日K | **证实**：`StockPage` 初始 `d`，需手点「分时」；A、C 点开后确有图 |
| F2 终端分时被裁 | **基本推翻**：700–1000 高完整可见，仅 600 高底部裁约 22px |
| F3 分时空态不区分原因 | **证实**（个股页与市场页）；终端页已区分 |
| F4 「数据完整」与日报失败并存 | **未见日报失败**：本次 `/api/v1/daily-reports/2026-12-09` 返回 200，未触发该分支；但「数据完整」与接口 `partial` 并存已实测 |
| F5 通知弹层把加载/失败画成「暂无通知」 | **未见失败**：通知接口 200 且 0 条，「暂无通知」为真实空；未读数 `count=0` |
| F6 建议详情「不生成候选信号」误判 | **未验**（无建议实例可开） |
| F7 建议列表不随 SSE 失效 | **未验**（列表为空） |
| F8 市场页 `isError` 整页替换 | **未触发**（市场接口 200） |
| F9 策略库实例查询出错整页报错 | **未触发**（接口 200）；空是因为 0 实例 |
| F10 「含已归档」不请求归档 | **未验**（0 实例） |
| F11 研究候选「未填写/未导入」不区分 | **部分证实**：`/candidates/:id` 显示「尚未发布（…行情、因子类规则尚未接入）」等，属后端缺口而非用户未填 |
| F12 数据证书 `isSet` 只凭 `status!==not_set` | **部分证实**：管理端 2 行中 1 行「未设置」、1 行「可用」；未验暂停后显示 |
| F13 列表失败仍渲染空表 | **未触发**（所有列表接口 200） |
| F14 候选信号冲突二次请求失败被吞 | **未验**（0 条候选信号） |
| F15 只取首批导致「查不到」 | **部分证实**：`/api/v1/accounts?limit=50`、`/admin/*?limit=50`、`/strategies?limit=200` 均为首批；`/api/v1/daily-reports?limit=20` 返回 20 条且 `next_cursor` 非空（日报索引有后续页） |

## 六、未验证与限制

- 走查时点为 2026-12-10 盘前（`session=pre_open`）：「今日关注」的日报未生成属正常业务空态，**盘后状态未实测**；12-10 收盘后的页面表现需复走。
- 未点任何写操作，因此所有「保存/启用/下单/导入」路径未验；未点筛选、分页、排序、展开「查看全部缺口」等交互，折叠区内的六维明细只取了页面已渲染的原文。
- 8 条详情路由因无实例只能以不存在 ID 探测，**真实详情页（建议/候选信号/计划/计划草案/提醒/复盘/导入批次）未打开**。
- 报告中的数字在产物里已被脱敏为 `#`；需要精确条数时看 `apiinv.json` 的 `items_len`／`gaps._len` 等字段（未脱敏的只有条数与枚举）。
- `walk.json` 里接口路径的查询串已统一为单 `?`（脚本早期版本多写了一个 `?`，已在收尾统一修正；`%2C` 等编码同步还原）。
- 浏览器为 headless chromium（`chromium_headless_shell-1234`），未测 Firefox/Safari；未测移动端与 `<1280` 宽的「请使用电脑端」罩层。
- 8080 运行树为 `main-live@b0eff0d3`，与 `origin/main@e2fc16e4` 的前端差异未逐字比对（plan r2 已单列该项）。

## 七、复现命令（形状）

```bash
# 浏览器依赖（无 root）：解包到私有目录
D=/tmp/walk-libs; mkdir -p $D/debs $D/root; cd $D/debs
apt-get download libnspr4
curl -sSLO http://archive.ubuntu.com/ubuntu/pool/main/n/nss/libnss3_3.98-1ubuntu0.3_amd64.deb
curl -sSLO http://archive.ubuntu.com/ubuntu/pool/main/a/alsa-lib/libasound2t64_1.2.11-1build2_amd64.deb
for f in *.deb; do dpkg-deb -x "$f" $D/root; done

# 走查（登录凭据从 ~/.config/aia/boliu-login.env 读，不打印）
cd F:/workspace/team/reports/UI-WALK-1209
LD_LIBRARY_PATH=$D/root/usr/lib/x86_64-linux-gnu \
WALK_EXEC=~/.cache/ms-playwright/chromium_headless_shell-1234/chrome-headless-shell-linux64/chrome-headless-shell \
WALK_CODE_A=<点名个股> WALK_CODE_B=<沪主板样本> WALK_CODE_C=<深市样本> \
node walk.mjs        # 逐页走查 → walk.json + text/ + 截图
node apiinv.mjs      # 73 次只读接口探针 → apiinv.json
node term2.mjs       # 终端点名行 + 视口高度 → term2.json
```

## 八、越界与脱敏自述

- 只读：全程只做登录与 GET；未点任何写库、下单、启用策略、保存设置按钮；未改代码、运行树、`.env`、数据库；未重启容器；未调麦蕊真接口；未唤醒组员。
- 口令与令牌：仅在浏览器内填入登录表单，未打印、未落盘、未进 Git、未进截图文件名或日志。
- 报告与产物不含证券名称、证券代码、价格、持仓金额、口令、令牌、user_id、licence_id；持仓只写条数（4 行持仓、6 条自选、6 行终端列表）。
- 截图与整页文本留在 `F:/workspace/team/reports/UI-WALK-1209/`（不进 Git，可能含持仓）；报告本身只引用文件名。
- 本报告所有提示原文均取自本次实测的页面文本或接口响应，未改写；数字按脱敏规则替换为 `#`。
