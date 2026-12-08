# 麦蕊取数总设计

M1208-MR-01 · 基线 `origin/main@5092b115` · 除注明 MST 外，时刻均为北京时间。

**当日沪深未复权日线拟在 17:15 用一批 api-245 取得。** 主线仍逐只取 api-247。P0-B 先提供可被正式行覆盖的兜底；同日比对通过、契约就绪并获编排者裁定后，合格板块才切换。

依据为 `tasks/M1208-MR-01.md`（含 10:34 追加）及[套餐能力清单](PLAN-CAPABILITIES.md)。团队工作区 `runtime/mr01-docs/` 下的 `AUDIT-1208.md` 简称“盘点”，`DIR-SNAP-FALLBACK.md` 简称“兜底评估”。粒度依据见 `reports/M1208-MR-01-STRAT-endpoint-granularity.md`；`app/`、`probes/` 相对 `src/backend/`。

## §1 选择数据接口的原则

**能批量绝不逐只。** 先核对字段、单位、品类、许可和可见时点，再选能完整交付的最大批次。同证已有合格回执时先重放。

| 所需数据 | 首选粒度及边界 | 依据 |
|---|---|---|
| 当日沪深未复权日线 | 验收后取当日收盘全市场一批，个人与上市范围共享回执，各自按授权投影。 | 盘点:40–41、182；[api-245](https://www.mairuiapi.com/hsdata#api-245) |
| 历史日线、纠错 | 一只一段连续缺口。八页共 246 项，无按指定日期返回全市场正式历史日线的接口。 | `app/ingest/daily_bars_multiday.py:103`；[api-247](https://www.mairuiapi.com/hsdata#api-247) |
| 实时报价 | 全市场按分钟取截面；有 15 秒时效要求的个人池按 ≤20 只一批。 | 盘点:44–45、224；[api-245](https://www.mairuiapi.com/hsdata#api-245) · [api-248](https://www.mairuiapi.com/hsdata#api-248) |
| 分钟线 | 无跨股全天分钟线。按只选当日序列、历史区间或完整历史；同一缺格只排一次。 | 盘点:51–52；[当日](https://www.mairuiapi.com/hsdata#api-367) · [历史区间](https://www.mairuiapi.com/hsdata#api-337) · [完整历史](https://www.mairuiapi.com/hsdata#api-347) |
| 指数、板块、名单 | 指数目录和板块资金流各取整表；指数线按指数，三市场名单各一份，日历按年。 | 盘点:46–50、57–62、216；[指数](https://www.mairuiapi.com/hszsdata#api-254) · [板块](https://www.mairuiapi.com/hanalyse#api-113) · [日历](https://www.mairuiapi.com/hsdata#api-342) |
| 财务、分红、资金流 | 单股原表按获批事件取，按披露时点和版本重放；市场概览另用报告期汇总。 | 盘点:53–56；[利润表](https://www.mairuiapi.com/hsdata#api-256) · [分红](https://www.mairuiapi.com/hsdata#api-38) · [资金流](https://www.mairuiapi.com/hsdata#api-273) · [业绩预告](https://www.mairuiapi.com/hanalyse#api-106) |
| 复盘股池、因子 | api-14～18 按日取股池子集，api-350/352/353 指定日期仍需代码。因子批查每发 ≤50 股 × ≤20 因子，计费 10 次。 | 盘点:103–107、145；[涨停池](https://www.mairuiapi.com/hsdata#api-14) · [单日资金流](https://www.mairuiapi.com/hsdata#api-353) · [因子批查](https://www.mairuiapi.com/factordata#api-330) |

## §2 当日正式日线如何从一批收盘报价取得

**只有目标日收盘后实收、同证可见、达到终值条件的行，才有资格晋级。** api-247 日线自 15:30 开始更新，预计 17:10 完成；api-245 提供请求时的最新截面。[api-247](https://www.mairuiapi.com/hsdata#api-247) · [api-245](https://www.mairuiapi.com/hsdata#api-245)

### 取数和时点

阶段 2 以 D 日 17:15 为收盘槽，按实际发送和实收时间判定。

- **发送前**核实交易日、目标日主数据、卡与本人许可。沿用首次资格检查（近 30 日同证成功回执）、个人优先级、HALT/STOP、冷却和额度。按交易日与端点锁住父意图，检查跨许可占槽，复用只限同证。当日授权范围内已有合格收盘回执时，直接重放，新增 0 发。盘点:182、190、204–210；`app/marketdata/realtime_close.py:150、165、200`。
- **收到后**保留源时间 t、实收时间 fetched_at 和发布时刻。批开始与实收均在 D 日 17:10 后，逐行满足 D 日 15:00 ≤ t ≤ fetched_at。重放沿用原时刻；原 [15:05,17:00) 观察槽的行永远不能靠晚写晋级。盘点:190–198；`app/marketdata/realtime_close.py:49、127、275`。
- **读出时**按本人同证、交易日和 as_of 过滤。fetched_at 与发布均不得晚于 as_of；日快照继续遵守 FINAL_AFTER 17:10。盘中价及仅价格行均不得计入正式完整覆盖。`app/marketdata/quotes_read.py:49`、`daily_finality.py:12`、`daily_snapshot.py:146、283`（后两者同目录）。
- **失败时**已发送或未决都占用本次预算。常规无自动重发；能证明未发的拒绝可在 17:15–17:30 重新争取原槽。另行重试须获卡授权、首次已结算且限频允许。两源保守共用 60 秒间隔，取更严限制，超窗留缺（NV-02）。盘点:182、190、204–210；`app/ingest/egress_limiter.py:89`。

### 字段、单位与写入资格

**映射采用 volume（股）= v × 100 = pv，amount（元）= cje，金额精度为百元。** 单位最终以 §3 同日全量比对的执行结果确认（NV-08）。

| 证据 | 能确认的口径 |
|---|---|
| 官网字段表与返回示例 | api-245 仅写 v「成交总量」、pv「原始成交总量」、tv「成交量」、cje「成交总额」，未注单位，官网层面未验证（NV-08）。其返回示例实际使用 api-264 的 fm、hs、lb、lt、sz 等字段，与自身字段表不一致。[api-245](https://www.mairuiapi.com/hsdata#api-245) · [api-264](https://www.mairuiapi.com/hsdata#api-264) |
| 券商源单位 | T003 GAP2 实测 v 为手、cje 为元，pv/v=100，即 pv 为股。**更正 `DIR-SNAP-FALLBACK.md:18`**：万手属于网络源单股 ssjy，该行误引为 api-245 的单位。`docs/handover/team/reports/T003-mairui-capability.md:213`。 |
| 券商全市场精度 | T-B140 离线对照 ssjy/all 与 20 只 latest，OHLC、前收、v 完全一致；金额取整到百元，2 只差不足 50 元。对照对象是 latest，正式历史行另按 §3 验证。`/workspace/team/reports/T-B140.md:16`。 |

| 正式列 | api-245 → 同码同日 api-247 d/n | 写入条件 |
|---|---|---|
| code、trade_date、adj_type | dm、t → 请求代码、t；快照只映射 none | 用 D 日上市 A 股主数据唯一解裸码；区分重复、歧义、跨日及非 A 股。 |
| open、high、low、close、pre_close | o/h/l/p/yc → o/h/l/c/pc | 五价为正，最低 ≤ 开收 ≤ 最高；收盘竞价及适用盘后成交均须计入。快照 pc 是涨跌幅。 |
| volume（股） | v × 100 → 历史原始 v × 100；另核 pv = v × 100 | 两项用 Decimal 精确相等，股量仅换算一次；tv 留作旁证。 |
| amount（元） | cje → a | 阶段 2 晋级行取 cje，并保留金额精度标记。 |
| is_suspended | 快照无 sf → 历史 sf | 停牌、零量只计数不投影。缺行、零价、仅昨收、量额冲突均留缺，分别记录原因。 |
| 其他字段 | ud/pc/zf、pe/tr/pb_ratio、tv | 保留原值，不参与正式价格或量额换算；百分数尺度与 tv 范围见 NV-08。 |

**NV-11 已裁定（2026-12-08，编排者）：** 成交额取快照的 cje，精度标为百元（`amount_precision=hundred_yuan`），不为补精度再逐只取数；以后哪条策略确实需要精确成交额再议。阶段 2 晋级的正式行金额即取 cje 并带该精度标记；后续契约单落实标记、来源优先级和消费者读法，不再安排为补金额精度的 api-247 补采。库列的小数位数不能恢复百元尾数。`docs/contracts/multi-source-ingest.md:57、64`、`app/db/tables/market.py:366`。

- **复权**另按查询时点可见的权息事件及除权日前收计算。同证 api-38 回执可辅助核验，缺事件留缺。`app/ingest/gbbq.py:152`、`adjusted_events.py:37`（同目录）、`docs/mairui-fit-matrix.md:96`、`docs/contracts/multi-source-ingest.md:75`。
- **写入**均投影到 `market.daily_bars`，统一经 `app/marketdata/daily_bars.py` 的 `upsert_daily_bars`。按自然键 (code, trade_date, adj_type) 保护既有正式行；跨证冲突留缺。保存本人 source_licence_id、来源批、原始响应摘要、原量、单位依据和转换版本。目标行与成员审计同事务，故障按受控回执重放。`app/marketdata/daily_bars.py:443、701、749`。
- **正式读口**关联个人意图与同证收盘批，单独建立 api-245 金额单位证明。现有观察只挑选八个数值字段，投影和比对均需完整证据；不得伪造 api-247 逐码日志。`app/marketdata/realtime_close.py:29、80、104`、`daily_snapshot.py:79`、`daily_amount_unit.py:58、95、130`（同目录）。

覆盖按正式读口中“有效正式有价行 + 权威确认停牌”对目标日授权分母对账，未知单列。字段映射与分流另见 `app/ingest/daily_bars.py:175、189`、`app/ingest/daily_market_close.py:46`、`config/realtime.yaml:10` 及兜底评估 §1–3。

## §3 一次真调比对与切换判据

**编排者审完再派执行；本单不真调。**

按 t1120 最小方案，api-245 共 **1 次**，api-247 **额外 0 次**。对象为同许可、同交易日 D 库内**全部** api-247 正式未复权行，逐码比较。15:05 时点仅可复用已有观察。审批见 `/workspace/team/rules/approvals-mairui.md` 末节（12-08 10:50 MST）；阈值依据 `reports/RESUME-1208-STRAT-mairui-fullmarket-daily.md` §5 及本轮架构裁定；授权边界见 `docs/threat-model.md`「硬红线」。

### 执行卡与只读 CLI 设计

后端按派单实现并测试维护 CLI，建议路径 `src/backend/app/cli/mairui_close_compare.py`，交架构师评审。

| 步骤 | 执行约束 |
|---|---|
| 派单与时窗 | 编排者派运维或指定 Grok 组成员在运行树执行。选交易日北京时间 18:00–18:30（MST 03:00–03:30）。发送前 SELECT 确认已过 17:10、D 日同证 api-247 例行已落库，并记录分层行数；条件未满足则停在发送前。 |
| 输入 | `--trade-date D`、`--licence-id`（许可引用，不含证书值）、`--mode offline\|fetch-once`。执行卡绑定版本、许可、D、唯一出口、上限、停止条件与回执保留期。 |
| offline | 仅读受控目录已存的同证同日 api-245 原始回执；同一只读数据库事务读取上市分母和正式参照。证据不足即报告缺项。 |
| fetch-once | 配置 `mairui_close_compare.enabled=false` 默认关。开关开启、有匹配执行卡号且非 HALT/STOP，三者同时满足才走现有 ingest 单一出口与限频。卡内只容一次 api-245，包括同卡并发、重启在内，已发、未决或失败均不再发；重跑用 offline。 |
| 存取与输出 | 比对数据库事务只执行 SELECT，含 `market.daily_bars` 在内的所有表均只读。api-245 原始回执留受控目录，不入库、不入仓、不交任何模型。对外 JSON 和 Markdown 只含计数和差异分布，不列真实代码或逐笔原值。 |

### 全量逐码判定

先按 D 日主数据核覆盖，再与同证库内正式行逐码对照。**沪主板、深主板、创业板、科创板各自判定；北交所单列计数，不参与本次判定。**

| 项目 | 每层必须满足的条件 |
|---|---|
| 覆盖 | 分母为该层目标日上市 A 股，快照缺失 = 0。分别计唯一匹配、缺码、多码、重复、歧义、非 A 股及正式参照缺失。可比成交行缺参照、原始单位证据缺失或无可比成交行，均不能判该层通过。 |
| 时点 | t 属于 D 且 ≥15:00，不晚于实收。批次实收须符合 §2 的终值门槛。跨日、盘中、盘后交易未计入或时点不明均判不合格。 |
| 价格 | o/h/l/p/yc 对 o/h/l/c/pc，以 Decimal 按 0.01 元逐位相等；五个字段各自一致率 100%，不靠舍入消差。 |
| 成交量 | 快照原始 v × 100 = api-247 原始 v × 100（股），并且 pv = 快照 v × 100。Decimal 精确相等，两项一致率均为 100%。以正式行关联已有原始回执核历史 v，已规范为股的库存不可反推原值或再乘 100。 |
| 成交额 | 逐码检查 `abs(cje − a) ≤ 50 元`，合格率 100%；同时报告带符号差值直方图，区分零差、正负尾差和超限。 |
| 停牌及零量 | 任一侧停牌或零量都单列计数，不判量价、不投影；快照无 sf，缺失不能认作停牌。覆盖分母保留这些证券。 |

每层交付逐字段分子、分母、一致率、差值直方图和时点不合格数。成交额按上表 `|cje − a| ≤ 50 元` 判定候选一致性；百元精度本身已按 NV-11 裁定接受，不再作为不通过理由。任一阈值不达标即该层不通过、不切换，沿用 api-247。通过结果交编排者裁定是否切换，来源晋级与读口验收见 §4（NV-07～NV-10）。

**京市仍默认拦截（NV-14）。** 独立准入要求共同单日 ≥20 个不同合法 BJ 代码，两源同码同日，剔除任一源停牌或零量后仍足数。原始麦蕊手量 ×100 与 TDX 股量须 Decimal 精确相等；原值、转换链可追溯，不拼日、不重复、不反推。已为股的量不再乘 100。
所有来源含 tdx_local 均过闩，确认仅当前进程／会话有效，失败立即清旧确认，回滚不能恢复。SQL 会话确认不授权直接写表。依据为 `docs/threat-model.md`「写库门闩」及 PR #182 的 `docs/T-A172` 分支 `docs/contracts/daily-bars-source.md` §10，**契约待合入**。

## §4 替换、删除与回退

三个阶段复用同一投影和唯一写入口。现行来源约束与新契约需一并核对（`docs/contracts/multi-source-ingest.md:64`）。每次切换先按许可与 D 对账，区分已付费、发送未决、冻结和确证未发，保留原意图及审计。

### P0-B 快照兜底的最终结论

**并入，不另存。** 12-08 10:48 MST 裁定维持 P0-B 的 BLOCKED 判定。P0-B 按该裁定三条整改后作为本设计阶段 1 合入，阶段 2 起由 17:15 收盘批统一触发，不保留第二条写路径。依据为 `orch/tmux-direction` 分支 `docs/tmux/DIRECTION.md`「编排者裁定（12-08 10:48 MST，P0-B 快照兜底口径）」。

- “替换删除”会重做第一阶段所需的三条护栏。来源值、配套迁移、正式覆盖及缺口扫描都应复用。
- “保持独立兜底”会让观察槽计划器和正式收盘批争写同一自然键，叠加去重、覆盖与恢复补丁。统一触发后只保留一条投影路径。

| 阶段 | 变更、进入条件与验收 | 回退 |
|---|---|---|
| 1 · 合入兜底 | 按 10:48 三条整改并复审合入：① 新增 `source=mairui_snapshot` 及迁移；② 同证正式采集到来时必须覆盖兜底行；③ P0-A 的 `scan_n1` 一律视兜底为缺口，继续补。兜底行不计正式覆盖；停牌、零量只计数不写。沿用 [15:05,17:00) 观察槽触发兜底。 | 停兜底投影，恢复原 api-247 采集；保留来源值与迁移，存量兜底仍作缺口，等待正式覆盖。 |
| 2 · 统一收盘与晋级 | §3 分层通过、契约变更与读写验收完成且编排者裁定后，将收盘批移至 17:15。删除旧观察槽的独立触发关系。仅对该批中满足 §2 终值、正成交、单位和可见性条件的 `mairui_snapshot` 行晋级；保留批回执及精度，拟新增正式来源 `mairui_snapshot_final`。 | 停止晋级，撤回新来源的正式读取资格，按批次重算缺口，切回阶段 1 及原正式计划；仅在核清已付费、未决后补缺。保留版本和实际发布时间。 |
| 2 · 正式覆盖口径 | `scan_n1` 对晋级且完整的行不再计缺口，其余兜底继续计缺。旧早取行永不晋级；同证已有 api-247 正式行优先。已切换板块的 api-247 仅用于异常纠错、日常校验抽样、历史回补。 | 依来源版本恢复原扫描口径；不为补金额精度逐只调用 api-247（NV-11 已裁定）。 |
| 3 · 清理旧调度 | 在统一计划稳定、干跑证明重启和并发不加发后，删除已停用的 P0-B 独立计划器代码、开关、worker 挂点及 S2 内联循环，详见下表。 | 回退清理版本，默认保留一个活动计划；按原批准卡选择阶段 1 或 2。已发和未决先对账，禁止自动清 HALT 或重跑整池。 |

### 计划器和脚本清单

阶段 2 取消重复调度，阶段 3 清理已停用代码。盘点 §三、§五的 A–E 与对象对应如下。

| 对象与基线定位 | 改动与验收 |
|---|---|
| 个人例行 `daily_bars_fetch_task`、`daily_bars_consumer.process`（A；`app/marketdata/daily_bars.py:1346`、`app/ingest/daily_bars_consumer.py:395`） | 保留个人意图、分母和授权，改为订阅同证收盘批。删已验收板块的逐码例行分发。 |
| 上市收盘父计划（A/B；`app/ingest/daily_market_close.py:46、201、300`、`app/workers/ingest.py:316`） | 保留领取、预留、结算与正式读口对账，移除当日分组派页。验证并发、重启、部分投影后均不加发。 |
| 多日计划与 CLI（A；`app/ingest/daily_bars_multiday.py:199、449`、`app/cli/daily_bars_multiday.py:19`、`app/ingest/daily_history_continuation.py:184`） | 从历史区间拆出 D；旧日仍按连续缺口分页，保留异常/抽样、503 与已结算空响应的专项条件。`app/ingest/daily_bars_empty.py:70`。 |
| 收盘批（B；`app/marketdata/realtime_close.py:127、140`、`realtime_collect.py:713`、`app/workers/ingest.py:148`） | 一个父意图输出观察及获准投影，盘中分钟槽保留。核实早收盘消费者的时效（NV-13）。 |
| P0-B 分支（B；`origin/cli/IMPL-P0-B@c5cc745c` 的 `app/ingest/daily_snapshot_fallback.py:51、100、172、213`、`app/workers/ingest.py:377`、`app/config.py:528`） | 复用投影与护栏测试；旧校准逻辑按 §2 的原始量双校验更新。阶段 2 停旧 tick，阶段 3 删独立分支、开关 `daily_bars_snapshot_fallback_enabled` 及挂点。分支实现未进固定基线。 |
| S2 与仓外包装（A；盘点:63、65、182–184） | 退役 docker exec 内联选码、200 只分组、3 秒等待、12 秒监视。撤下 `dep1129h/backfill/apply.sh` 与 `listed-apply/apply.sh` 的重复编排，保留正式 CLI 的只读计划、预算与人工中止。 |
| 仓外直发（C；盘点:64–65、204–210） | 正式 CLI → ingest → single_egress 接管诊断后，运维逐项撤下 `G-DATA-D2C/d2c_run.ps1`、`d2c_history_once.py` 及旧队列直发项。单独验收，保留离线回放。 |
| 暂停、纠错、对账（盘点:178–180、246–248） | 保留 `daily_bars_halt_clear.py:105`、`close_recon.py:52`、`bj_market_close.py:71` 的人工清闩、冻结审计和京市专项。17:40/19:00 对账不得改写早时点结论；日快照分析上限 17:30。 |
| 名单、个人高频（D/E；`app/master/daily_delivery.py:38`、`app/ingest/daily_lists.py:296、404`、`app/marketdata/realtime_collect.py:416、601`） | 另批三发才改名单逐份预留。仅在同证、同字段且满足时效的交集内复用个人报价。与日线独立验收。 |

部署前用隔离环境复核幂等、冻结与 as_of 读取。迟到、冲突行经获批纠错处理；回退保留历史数据。盘点:184、244–250；`app/marketdata/daily_snapshot.py:27、41`、`docs/threat-model.md`「硬红线」。

## §5 每个交易日能省多少次请求

**当日正式日线的阶段 2 预算为 21 + X 次 HTTP。** 下表按一个获批许可、同一交易日、无重试比较。2,380 与 5,222 是两个全缺规模口径，实际发送量待核。

| 数据类 | 改前（次） | 改后，阶段 2（次） | 分母、来源或例外 |
|---|---|---|---|
| **当日正式日线** | **2,380～5,222 次逐只 api-247** | **1 次 api-245 + 每日校验抽样 20 次 api-247 + 异常补采 X 次** | 2,380 为任务单口径及 12-07 冻结规模（12 个 CLI 批）；5,222 为沪深上市全量分母。X 含停牌/零量未判、校验失败，数量未验证（NV-12）。`RESUME-1208-STRAT-mairui-fullmarket-daily.md` §2、`G-OPS-MAIRUI-FULLMKT-1201.md:68`、盘点:176–182。 |
| 个人当日日线 | 缺 M 只取 M 次 | 复用同证合格收盘批，额外 0 | 个人授权范围不扩大。盘点:40、176；`app/marketdata/daily_bars.py:972`。 |
| 全市场实时报价 | 盘中 0–240，旧收盘槽 0–1 | 盘中不变；17:15 的 1 次已计入首行 | 按已占槽去重。盘点:44、190、224；`config/realtime.yaml:6`。 |
| 个人实时 api-248 | ≤960 × ⌈M/20⌉ | 上界不变 | 240 分钟 × 每分钟 4 轮。仅在确认时效后可缩小高频池（NV-13）。盘点:45、224–226；`config/realtime.yaml:5`。 |
| 当日分钟 api-367／历史分钟 api-337 | 当日每缺码 1／历史每缺页 1 | 不变 | 20 码各缺一页为 20。同一缺格只取一次。盘点:51–52、234；`app/ingest/personal_minute_close.py:442、475`。 |
| 历史日线／京市专项 | 沪深每缺日期页 1／京市每获批页 1 | 不变 | 只合并同码连续缺口，显式页长遵守本地最多 10 个开市日。10 个独立缺页为 10，合格回执全命中为 0。盘点:42、46；[京市历史](https://www.mairuiapi.com/bjdata#api-297)。 |
| 基准目录及单指数／行业及概念 | 各组 0–2 | 不变 | 每种回执至多 1 次。盘点:47–50；`app/ingest/index_bars.py:43`、`sector_close.py:296`。 |
| 三市场名单／日历 | 现卡名单 0；日历每缺年 1 | 不变 | 名单另批后 0–3；查当年、次年日历最多 2，许可验证另计。盘点:57–62、216；[沪深](https://www.mairuiapi.com/hsdata#api-1) · [京市](https://www.mairuiapi.com/bjdata#api-274) · [科创](https://www.mairuiapi.com/kcdata#api-285)。 |
| 财务／分红／个股资金流 | 常规 0；获批取单股利润表 1、20 日资金流 1，分红重放 0 | 不变 | 本地复权、周线和报告重放均为 0。盘点:53–56、235–236。 |
| 股池／因子 | 生产 0 | 不变 | 另立项时[涨停](https://www.mairuiapi.com/hsdata#api-14)、[跌停](https://www.mairuiapi.com/hsdata#api-15)、[炸板](https://www.mairuiapi.com/hsdata#api-18)三个日池为 3；5,222 股 × ≤20 因子需 105 发，计费 1,050 次。盘点:103–107、145、178。 |

tmux 组 ai.3 正在 `cli/MR-CALL-COUNT` 分支只读核算实发，待 `docs/tmux/MR-CALL-COUNT-1208.md` 合入后回填基线（NV-12）。每日 20 次校验属于切换后的运行预算；§3 一次性比对的 api-247 增量始终为 0。

## §6 接口登记与 CI 防再犯

**本单不落盘 endpoints.yaml。** 登记清单须与 `scripts/ci/check_mairui_endpoints.py` 在同一 PR 落地，防止新增调用与登记漂移。初始登记源为 [PLAN-CAPABILITIES](PLAN-CAPABILITIES.md) 的 246 个编号；以下五项展示完整条目格式。盘点:252–263。

每项登记 ID、官网锚点、无鉴权路径、方法、粒度、同义批量替代、额度、套餐、分用途日调用估算、责任人和调用者。无等价替代填 null；受限替代登记范围、证据和启用状态。未接项调用者为空、生产预算为 0。示例 owner 为建议职责，调用者列举已知入口。

```yaml
- id: api-245
  page_anchor: https://www.mairuiapi.com/hsdata#api-245
  path: /hsrl/ssjy/all
  method: GET
  granularity: 全市场一次
  batch_alternative: null
  quota: {http_per_minute: 1, shared_egress: true}
  tier: 包年、钻石或有效 Quant Pro
  daily_calls_estimate: {intraday: "0..240", close: "0..1", retry: "默认 0，超出须另批"}
  owner: 行情采集维护人
  callers: [app.marketdata.realtime_close.request_market]
- id: api-247
  page_anchor: https://www.mairuiapi.com/hsdata#api-247
  path: /hsstock/history/{code}/{period}/{adjust}
  method: GET
  granularity: 按只+区间
  batch_alternative:
    id: api-245
    scope: 同一许可、同日收盘、已获批板块、未复权正式日线
    evidence: 待比对及契约裁定
    active: false
  quota: {diamond_http_per_minute: 6000, shared_egress: true}
  tier: 标准
  daily_calls_estimate: {history: 缺失连续日期页之和, correction: 按卡异常 X 次, sample: 阶段 2 每日 20 次, routine_before_switch: 当日缺码数, routine_after_switch: 0}
  owner: 日线采集维护人
  callers: [app.ingest.daily_bars.fetch_mairui_daily_bars]
- id: api-248
  page_anchor: https://www.mairuiapi.com/hsdata#api-248
  path: /hsrl/ssjy_more
  method: GET
  granularity: 多码一批（stock_codes）
  batch_alternative: null
  quota: {diamond_http_per_minute: 6000, max_codes: 20, shared_egress: true}
  tier: 标准
  daily_calls_estimate: {personal: "960 × ceil(M/20) 以内"}
  owner: 实时报价维护人
  callers: [app.marketdata.realtime_collect]
- id: api-367
  page_anchor: https://www.mairuiapi.com/hsdata#api-367
  path: /hsstock/today/{code}/{period}
  method: GET
  granularity: 按只取当日分钟序列
  batch_alternative: null
  quota: {diamond_http_per_minute: 6000, shared_egress: true}
  tier: 标准，1 分钟需 Quant Pro
  daily_calls_estimate: {today: 每个当日缺码一次}
  owner: 分钟线维护人
  callers: [app.ingest.minute_bars_today]
- id: api-330
  page_anchor: https://www.mairuiapi.com/factordata#api-330
  path: /factor/batch
  method: POST
  granularity: POST 批量 50 股 × 20 因子
  batch_alternative: null
  quota: {billing_units_per_http: 10, max_codes: 50, max_factors: 20}
  tier: 因子包
  daily_calls_estimate: {production: 0, proposed: "ceil(M/50) * ceil(F/20)"}
  owner: 因子采集维护人
  callers: [probes.p06_factors.main]
```

CI 对登记与实际调用做双向核对。将现有默认关闭检查的接线作为参考，正反例只用隔离库与虚构夹具。见 `scripts/ci/check_mairui_defaults.py:266`、`.github/workflows/ci.yml:869` 和盘点:252–263。

| 失败条件 | 验收例 |
|---|---|
| 未登记端点、方法、动态路由或生产调用者 | 沿 AST、队列、模板及 shell/PowerShell 定位调用。未解析的出网地址、探针接入 worker 均拦；已登记的离线投影为 0 发。 |
| 有等价批量却循环逐只发送 | 连同 helper、推导式及每码一任务检查。阶段 2 已过验收的板块逐只扫当日应拦；保留历史、具名异常和有预算的校验。 |
| 缺日预算、超限、混淆 HTTP 与计费 | 复算证券数、页数、分钟、权重与重试。51 股 × 21 因子需 4 发，计费 40 次。重复 ID、模板或缺官网锚点须失败。 |
| 绕单一出口、writer 或消费保护 | 拦截生产脚本直连、跨网卡、直接 SQL 写目标表和逾越授权的探针。POST 上线前须接同一受控出口；仓外队列另预检。 |

边界用例包括 0/1/20/21 只、跨许可、重启未决、重复批、HALT 后回滚、早取晚写和有报价无正式行。逐只例外须绑定调用者、场景、预算、批准依据与期限。失败消息只列定位、端点编号与原因。盘点:257–263；`app/ingest/egress.py:230、656`、`docs/threat-model.md`「写库门闩」。

## §7 未验证项与责任边界

两份文档共用 [PLAN-CAPABILITIES 汇总](PLAN-CAPABILITIES.md#汇总)的 14 个 NV 编号。执行责任如下。

| 事项 | 关闭责任与依据 |
|---|---|
| NV-01～NV-06 套餐、频率、因子与资金流 | 运维核本证授权、端点限频与回执版本；用途方核实字段及历史深度。盘点:190、269。 |
| NV-07～NV-10 覆盖、单位与终值、停牌、历史和分钟 | 后端实现并测试 §3 CLI，架构师评审，编排者派人执行；区间和分钟另按对应回执验收。策略粒度表「重点核实」、`app/ingest/daily_bars.py:170`。 |
| NV-11 金额精度 | **已裁定（2026-12-08，编排者）：** 成交额取快照 cje，精度百元（`amount_precision=hundred_yuan`），不为补精度逐只取数；以后哪条策略确实需要精确成交额再议。来源晋级与读口的契约、迁移及回读验收由后端执行。见 §2、§4。 |
| NV-12～NV-13 实发与仓外退役 | 运维以出口账、计数报告和旧调度停用记录验收。盘点:267–271。 |
| NV-14 京市完整量价 | 专项依 §3 独立取证，当前仍受默认门闩约束。 |

本轮交付限于离线设计。真调派单、来源契约、生产切换、仓外退役与 CI 实现各按对应审批和验收推进。
