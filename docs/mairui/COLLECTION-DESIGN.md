# 麦蕊取数总设计

M1208-MR-01 · 基线 `origin/main@5092b115` · 除注明 MST 外，时刻均为北京时间。

**当日沪深未复权日线拟在 17:15 用一批 api-245 取得。** 主线仍逐只取 api-247。P0-B 先提供可被正式行覆盖的兜底；分层同日比对及多日影子验收通过、契约就绪并获编排者裁定后，合格板块才切换。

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

- **发送前**按已有 api-342 日历核实 D 开市（含节假日及调休补班），非交易日不发。核实目标日主数据、卡与本人许可，沿用近 30 日同证成功回执、个人优先级、HALT/STOP、冷却与额度检查。按交易日和端点锁父意图，检查跨许可占槽。同证同日授权范围内的 api-245 回执只有发送与实收均在 D 日 ≥17:10 才合格，直接离线重放，新增 0 发；15:05 观察槽早取回执不能用于收盘比对。盘点:182、190、204–210；`app/marketdata/realtime_close.py:150、165、200`。
- **收到后**保留源时间 t、实收时间 fetched_at 和发布时刻。发送与实收均须在 D 日 ≥17:10。先按 §3 处理身份和停牌，再验成交行 t 属于 D 且 ≤ fetched_at：沪、深主板 t ≥15:00，科创板、创业板 t ≥15:30。两板盘后固定价格交易时段按 15:05–15:30 设计（交易所规则原文未取得，阻塞阶段 2 切换，不阻塞首轮，NV-10）。17:15 槽已晚于两档门槛，仍须验证每行源时刻。重放沿用原时刻；原 [15:05,17:00) 观察槽的行永远不能靠晚写晋级。盘点:190–198；`app/marketdata/realtime_close.py:49、127、275`。
- **读出时**按本人同证、交易日和 as_of 过滤。fetched_at 与发布均不得晚于 as_of；日快照继续遵守 FINAL_AFTER 17:10。盘中价及仅价格行均不得计入正式完整覆盖。`app/marketdata/quotes_read.py:49`、`daily_finality.py:12`、`daily_snapshot.py:146、283`（后两者同目录）。
- **失败时**，只有本地拒绝且能证明未发出任何 HTTP（预发送、限频器、HALT/STOP 或开关关）才可在拒绝条件解除、守卫全过后，于 17:15–17:30 原窗重新争槽。实发一次即封槽，含 HTTP 失败、超时；发送状态未决也封槽，卡内不再发。两源共用 60 秒间隔并取更严限制，超窗留缺（NV-02）。盘点:182、190、204–210；`app/ingest/egress_limiter.py:89`。

### 字段、单位与写入资格

**正式股量取 v × 100（股），按手计量会丢失零股精度；成交额取 cje（元），精度为百元。** 单位最终以 §3 同日全量比对的执行结果确认（NV-08）。

| 证据 | 能确认的口径 |
|---|---|
| 官网字段表与返回示例 | api-245 仅写 v「成交总量」、pv「原始成交总量」、tv「成交量」、cje「成交总额」，未注单位，官网层面未验证（NV-08）。其返回示例实际使用 api-264 的 fm、hs、lb、lt、sz 等字段，与自身字段表不一致。[api-245](https://www.mairuiapi.com/hsdata#api-245) · [api-264](https://www.mairuiapi.com/hsdata#api-264) |
| 券商源单位 | T003 GAP2 实测 v 为手、cje 为元，该次样本 pv/v=100。**更正 `DIR-SNAP-FALLBACK.md:18`**：万手属于网络源单股 ssjy，该行误引为 api-245 的单位。`docs/handover/team/reports/T003-mairui-capability.md:213`。 |
| 券商全市场精度 | T-B140 离线对照 ssjy/all 与 20 只 latest，OHLC、前收、v 完全一致；金额取整到百元，2 只差不足 50 元。对照对象是 latest，正式历史行另按 §3 验证。`/workspace/team/reports/T-B140.md:16`。 |

| 正式列 | api-245 → 同码同日 api-247 d/n | 写入条件 |
|---|---|---|
| code、trade_date、adj_type | dm、t → 请求代码、t；快照只映射 none | 用 D 日上市 A 股主数据唯一解裸码；区分重复、歧义、跨日及非 A 股。 |
| open、high、low、close、pre_close | o/h/l/p/yc → o/h/l/c/pc | 五价为正，最低 ≤ 开收 ≤ 最高；收盘竞价及适用盘后成交均须计入。快照 pc 是涨跌幅。 |
| volume（股） | v × 100 → 历史原始 v × 100；pv 原值留在回执 | 两源手量各换算一次，Decimal 精确相等。仅沪深快照记 volume_precision=lot，按手换算会丢零股；京市另过 §3 独立门槛。该标记和金额精度标记一并在契约单落地；是否改用 pv 待影子期取证后再议。 |
| amount（元） | cje → a | 阶段 2 晋级行取 cje，并保留金额精度标记。 |
| is_suspended | 快照无 sf → 历史 sf | 首轮停牌、待核、零量仅作描述性统计（§3）；待核未解的证券不得晋级。缺行、零价、仅昨收、量额冲突分别记录。 |
| 其他字段 | ud/pc/zf、pe/tr/pb_ratio、tv | 保留原值，不参与正式价格或量额换算；百分数尺度与 tv 范围见 NV-08。 |

**NV-11 已裁定（2026-12-08，编排者）：** 成交额取快照的 cje，精度标为百元（`amount_precision=hundred_yuan`），不为补精度再逐只取数；以后哪条策略确实需要精确成交额再议。阶段 2 晋级的正式行金额即取 cje 并带该精度标记；后续契约单落实标记、来源优先级和消费者读法，不再安排为补金额精度的 api-247 补采。库列的小数位数不能恢复百元尾数。`docs/contracts/multi-source-ingest.md:57、64`、`app/db/tables/market.py:366`。

- **复权**另按查询时点可见的权息事件及除权日前收计算。同证 api-38 回执可辅助核验，缺事件留缺。`app/ingest/gbbq.py:152`、`adjusted_events.py:37`（同目录）、`docs/mairui-fit-matrix.md:96`、`docs/contracts/multi-source-ingest.md:75`。
- **写入**均投影到 `market.daily_bars`，统一经 `app/marketdata/daily_bars.py` 的 `upsert_daily_bars`。按自然键 (code, trade_date, adj_type) 保护既有正式行；跨证冲突留缺。保存本人 source_licence_id、来源批、原始响应摘要、原量、单位依据和转换版本。目标行与成员审计同事务，故障按受控回执重放。`app/marketdata/daily_bars.py:443、701、749`。
- **正式读口**关联个人意图与同证收盘批，单独建立 api-245 金额单位证明。现有观察只挑选八个数值字段，投影和比对均需完整证据；不得伪造 api-247 逐码日志。`app/marketdata/realtime_close.py:29、80、104`、`daily_snapshot.py:79`、`daily_amount_unit.py:58、95、130`（同目录）。

覆盖按正式读口中“有效正式有价行 + 权威确认停牌”对目标日授权分母对账，未知单列。字段映射与分流另见 `app/ingest/daily_bars.py:175、189`、`app/ingest/daily_market_close.py:46`、`config/realtime.yaml:10` 及兜底评估 §1–3。

## §3 一次真调比对与切换判据

**首轮最多实发 1 次 api-245，额外 api-247 为 0。** 编排者按 t1120 派单前，后端 CLI 须完成离线验收、经架构师审核，D 日预检须达派槽门槛。本单仅交设计。审批见 `/workspace/team/rules/approvals-mairui.md` 末节（12-08 10:50 MST），阈值见 `reports/RESUME-1208-STRAT-mairui-fullmarket-daily.md` §5 和本轮架构裁定，授权见 `docs/threat-model.md`「硬红线」。

### 预检（precheck，零 HTTP）

- 固定 D、本人许可、as_of 和可见版本，只读库。沪主板、深主板、创业板、科创板分别报告上市分母、合格参照只数和占比，同层同码只计一次。京市本次不判。
- 合格参照须为同码、同证、D 日、`adj_type=none`、`source=mairui` 的正式行。原请求发送与 `market.daily_bars.fetched_at` 都须在北京 [D 日 17:10，次日 00:00) 内，且发送、实收、发布均对 as_of 可见。次日及以后补采不合格。表无发送列，fetched_at 为批末次实收，可能晚于单行自身实收而偏晚，需与请求日志的实收／完成时刻互证。见 `origin/main@5092b115` 的 `app/db/tables/market.py:366–390`。
- 发送时刻取 `ops.ingest_request_log.requested_at`。筛同证、`endpoint_key=daily_bars.history`、`status=done` 的 api-247 实发日志，排除 `:pre_send`。按 `dedup_key`（前缀 `transport:`）第 2 段关联 `app.daily_bars_outbox.id` 核目标日及许可，第 3–5 段解析 code、st、et。对同码且 st ≤ D ≤ et 的请求，只在发送时刻落在北京 [D 日 17:10，次日 00:00) 内的请求中，按 requested_at 升序取最早一次；窗外请求不参与选取。关联或原始时点无法核实即列「参照不足」。见 `origin/main@5092b115` 的 `app/ingest/daily_bars_consumer.py:319–354`（`_transport_evidence`）、`app/db/tables/daily_bars.py:21–45` 和《计数》§一、五。
- 先报日志最早 requested_at（北京时间）。日志为空或 D 早于该日期，D 不合格。日志按 1 天分块，表注释列 30 天运维保留策略，实际留存期未验证；《计数》已观测到 12-02 起的日志。见 `origin/main@5092b115` 的 `app/db/tables/ops.py:12–35`。
- 派槽门槛预登记为每层合格参照／该层上市分母 ≥95%（未验证，架构设定）。低于门槛或无分母的层列「参照不足」，整日预检不过，不派 fetch-once。拟判定的四层全部达标且四层合格参照总数 ≥1,000 才可派 fetch-once；否则另选交易日重做预检。预检可重复，HTTP 始终为 0。
- **预检的两次时点。**①选日：对已过去的交易日跑，找出四层全部达标且四层合格参照总数 ≥1,000 的 D，只作选日依据。②发送前复核：D 日 17:10 后、发送前对 D 日本身再跑一次，须仍满足四层全部达标且四层合格参照总数 ≥1,000，否则当日不发（零 HTTP，槽未用），改日重选。按《计数》§五，近五个交易日的当日采齐覆盖不足（12-08 当日仅 84 次、12-04 次日 11:22 才采齐），现状预计过不了门槛。首轮须待例行日线能当日采齐，或由编排者另行裁定放宽参照口径后再派；本设计不自行放宽。

### 执行卡与只读 CLI 设计

后端实现路径为 `src/backend/app/cli/mairui_close_compare.py`；下列行为及用例待后端实现单验收。

| 步骤 | 执行约束 |
|---|---|
| 派单与时窗 | 预检达到派槽门槛后，编排者派运维或指定 Grok 组成员核实 §2 发送资格，在交易日 D 北京 17:15–17:30 原窗取收盘批。比较可在 18:00 后离线执行。 |
| 输入 | 执行卡绑定版本、本人许可、D、唯一出口、预算及回执保留期。预登记分层分母、阈值、稀有场景及停发、撤回、恢复条件。api-245 原始回执须同证、同日，发送与实收均在 D 日 ≥17:10，排除 15:05 观察槽早取回执。 |
| offline | 从受控目录重放合格回执，新增 HTTP 为 0。同一只读事务固定 as_of、上市分母和参照版本，逐码比较四层的全部合格参照。保留原回执时点，时点或版本证据缺失列「参照不足」。 |
| fetch-once | `mairui_close_compare.enabled=false` 默认关。核实开关、匹配卡、预检及 §2 守卫后走 ingest 唯一出口与限频。卡内 api-245 实发总数 ≤1 次；并发、重启共用持久槽凭据。只有能证明零 HTTP 的本地拒绝才可在原窗重新争槽。已发（含失败、超时）或未决即封槽，后续错误不触发重试；已有合格回执只走 offline。 |

#### 后端实现单验收

| 入口 | 参数 | 输出 | 退出码 | 只读边界 | 验收用例（隔离库、模拟出口） |
|---|---|---|---|---|---|
| `python -m app.cli.mairui_close_compare {precheck\|compare}` | 共用 `--trade-date D`、`--licence-id`（许可引用）、`--card-id`、`--receipt-dir`、`--output-dir`、`--min-ref-coverage`（默认 0.95，预登记入卡） | JSON + Markdown。证券数据只含计数、分布和由计数计算的比例，无证券代码、无逐笔原值。 | 20 守卫拒绝（无匹配卡、非交易日；发送另查开关、HALT/STOP、已用槽），30 内部错误。 | DB 事务先 `SET TRANSACTION READ ONLY`，业务 SQL 只 SELECT，不写任何表。原始回执留受控目录，不入库、不入仓、不交模型。 | 仅用 999991–999995 虚构证券。断言只读事务内试写报错；扫描两种输出，无代码明细、无逐笔原值。 |
| `precheck` | 共用参数 | 先报日志最早 requested_at，再报四层分母、合格数、占比和参照不足层。 | 0 可派槽（四层全部达标且四层合格参照总数 ≥1,000），11 不可派（任一层参照不足、无分母，或总数 <1,000）。 | 零 HTTP，可重复。 | 五码验取证与去重；用虚构的分层汇总量验 95% 两侧、四层皆不足及总数 999／1,000 边界。 |
| `compare --mode offline` | 共用参数，读取合格回执 | 按层报字段分子、分母、差异分布与判定。 | 0 比对完成且四层全通过，10 完成但有层不通过，11 证据不足（预检不过、任一层参照不足或回执缺失；优先于 10）。 | 零 HTTP。 | 重放合格回执得到相同分布；只有 15:05 观察回执时退出 11。 |
| `compare --mode fetch-once` | 共用参数，核对执行卡与槽凭据 | 合格输入按 offline 口径出报告。 | 比对沿用 0／10／11，守卫 20，内部错误 30。 | 仅此模式可经同一出口实发 api-245，卡内 ≤1 次；已发后即使写回执或比对失败也不再发。 | 开关关退出 20、HTTP 为 0；一次实发后并发或重启再取均退出 20、HTTP 计数仍为 1。超时或未决也封槽。 |

### 全量逐码判定

**CLI 必须按以下编号顺序断言。** 沪主板、深主板、创业板、科创板各自判定。北交所单列计数。上市分母自始固定，字段一致率另用可比成交行作分母。

1. 用 D 日主数据唯一匹配身份，登记缺码、多码、重复、歧义及非 A 股；缺席仍在所属层上市分母内。
2. 按编排者裁定，首轮仅描述停牌、待核和零量。以同日可见 api-247 的 `sf=1` 且无正成交冲突标记已证全天停牌（快照缺席、t 陈旧也计）。已有 api-249 的 `is` 仅作旁证，不另调。首轮不调 api-71；首轮比对之后再议是否升 P0 及验证调用，需另批（NV-09）。
3. 已确认交易且无状态冲突的证券先判 t∈D，再判量价。缺合格参照列「参照不足」。
4. 停牌证据与同日正成交冲突、状态未知均列「待核」，零量另计，缺码或零量本身不能证明停牌。停牌、待核、零量均留上市分母，只计数，不进字段一致率分母，不作首轮通过门槛。待核未解的证券不得晋级，阶段 2 的停牌准入条件另议。

| 项目 | 每层必须满足的条件 |
|---|---|
| 覆盖 | 固定上市分母逐项对账。已确认交易且可比的证券须有唯一、完整快照；缺合格参照、缺原始单位证据或全层无可比成交行，列证据不足。停牌、待核、零量按步骤 2、4 单列。 |
| 时点 | D 日沪、深主板 t ≥15:00，科创板、创业板 t ≥15:30，均不晚于实收。批次须过 §2 终值门槛。影子期对有盘后固定价格成交的样本逐码比对 v、cje；缺证据的层沿用 api-247。 |
| 价格 | o/h/l/p/yc 对 o/h/l/c/pc，以 Decimal 按 0.01 元逐位相等；五项各自一致率 100%，不靠舍入消差。除权除息日逐码比 yc ↔ pc，留两侧原值及权息转换依据。 |
| 成交量 | 唯一量门槛为快照原始 v × 100 = api-247 原始 v × 100（股），Decimal 精确相等率 100%。用历史原始回执核 v，禁止由库存反推或对股量再乘 100。单列零股，报告有效 pv 中 pv mod 100 ≠ 0 的行数及占比，并列 pv 与 v × 100 的小于／等于／大于及缺值分布，均不作门槛。 |
| 成交额 | 用 Decimal 原值断言 `abs(cje − a) ≤ 50 元`，含 ±50 两个端点，不先按百元或分位舍入；合格率 100%。报告带符号的零差、正负尾差及超限分布。 |

按层交付上市分母、逐字段分子与分母、一致率、差值分布及各类缺项数。阈值失守判不通过，缺必要证据判证据不足；两者均沿用 api-247。保留首次判定，比对后晚到的修订按原阈值、原分母另作事后离线复核。单日通过的层仍须满足 §4 影子期与契约条件。

**京市仍默认拦截（NV-14）。** 独立准入要求共同单日 ≥20 个不同合法 BJ 代码，两源同码同日，剔除任一源停牌或零量后仍足数。原始麦蕊手量 ×100 与 TDX 股量须 Decimal 精确相等；原值、转换链可追溯，不拼日、不重复、不反推。已为股的量不再乘 100。
所有来源含 tdx_local 均过闩，确认仅当前进程／会话有效，失败立即清旧确认，回滚不能恢复。SQL 会话确认不授权直接写表。依据为 `docs/threat-model.md`「写库门闩」及 PR #182 的 `docs/T-A172` 分支 `docs/contracts/daily-bars-source.md` §10，**契约待合入**。

## §4 替换、删除与回退

三个阶段复用同一投影和唯一写入口。现行来源约束与新契约需一并核对（`docs/contracts/multi-source-ingest.md:64`）。每次切换先按许可与 D 对账，区分已付费、发送未决、冻结和确证未发，保留原意图及审计。

### P0-B 快照兜底与后端实现卡点

**P0-B 已从 tmux 组收回，并入 MR-01 阶段 1，由后端实现。** 12-08 10:48 MST 的 BLOCKED 裁定与三条整改见 `orch/tmux-direction:docs/tmux/DIRECTION.md`。box 无原回执 `F:/workspace/team/cli-queue/done/IMPL-P0-B-STOPPED.result.md`；分支证据为 `origin/cli/IMPL-P0-B` 的 c5cc745c（兜底投影）、91e1a1e9（默认仅标缺）、e0164b5f（来源、迁移及正式覆盖）。分支已有代码，仍待联合验收。

在 `origin/cli/IMPL-P0-B@e0164b5f`，`app/ingest/daily_snapshot_fallback.py:229` 的 `tick` 默认关闭，启用后先标缺，另开写开关才经唯一入口写兜底行（:305–315）。`src/backend/migrations/versions/0059_mairui_snapshot_daily_bars.py:20、25` 放行新来源，有存量时拒绝降级。分支测试 `tests/backend/unit/test_daily_snapshot_fallback.py:136、224` 分别检查仅标缺与正式替换；替换测试未断言旧来源审计。

**K1、K2 均为阶段 1 后端待验收项。** 两项共用来源字段 `market.daily_bars.source`。非空枚举为 `fake`、`mairui`、`tdx_local`、`mairui_index`、`mairui_snapshot`，CHECK 也允许 NULL。出处：`origin/cli/IMPL-P0-B@e0164b5f` 的 `src/backend/app/db/tables/market.py:387`（列与 NULL 条件见 :380–386）。以下证券仅用于隔离测试库的虚构夹具。

1. **K1 仅同证兜底快照新增为可补缺口。** 下列 K1 函数均在 `origin/cli/IMPL-P0-A@8b3c6d58`；`origin/main@5092b115` 无 `scan_n1`。
   - `app/ingest/daily_bars_gapfill_production.py:90` 的 `scan_n1` 按 `row["source"]` 判断（:123–163）。多行仍返回 None。同证 mairui 沿用现有终值和停牌判断。仅 `row["source"] == "mairui_snapshot"` 且 `row["source_licence_id"]` 等于当前 active 证时，产出 `Observation(cell, status="missing", reason="snapshot_fallback")`。其余非 mairui（含 tdx_local、异证快照、未知来源）及异证 mairui 保持 `status="undetermined", reason="daily_row_unreadable"`。
   - `app/ingest/daily_bars_gapfill.py` 的 `GapfillInputs.classify`（:153、170–189）须将单一证据 `("missing", "snapshot_fallback")` 归入 missing。`GapfillInputs.outstanding`（:212–283）现遇物理行即拦；修后其余守卫通过时，同证 mairui_snapshot 返回 True，mairui 正式行返回 False。保留已发、占用和其他来源保护。
   - P0-A 既有问题：`app/ingest/daily_bars_gapfill_production.py` 的 `quota_evidence`（:279–290）固定返回 None，`requested_codes`（:206–252）查询未排除当前 outbox。`app/ingest/daily_bars_gapfill.py` 的 `budget`（:286–300）无证据返回 None，`enqueue_gaps`（:336、365–371、398、415）计 unknown 并跳过。接 N0 另单提供的同证、同计费日、有规则出处的历史权益证据；复查排除当前意图自身的占用，保留其他占用及真实已发证据。
   - 五例：999991 仅同证快照 → 报缺入队；999992 完整正式行 → 不报；999993 先快照后同证正式覆盖 → 以唯一正式行为准；999994 已证全天停牌 → 不入队；999995 来源未知（用 NULL）→ undetermined，不入队。
   - 整链路：在隔离库用虚构主数据、测试行情路由与 N0 权益夹具，走 scan_n1 → classify → outstanding → enqueue_gaps，断言 999991 实际入队一次。`app/ingest/daily_bars_consumer.py:395` 的 `process`（:476、734）以当前 outbox 调 `app/ingest/daily_bars_gapfill.py:192–198` 的 `GapfillInputs.needed`：仍仅同证快照则可交模拟出口，正式行已到则停止。测试路由仅供隔离夹具，生产 `app/ingest/daily_bars.py:116` 的 `history_path` 和 `app/bj_offline_volume.py:33` 的 `market_of` 拒绝 999 前缀。
2. **K2 仅同证正式行可覆盖快照，审计记录实际旧来源。** `origin/main@5092b115` 与 `origin/cli/IMPL-P0-B@e0164b5f` 的 `app/marketdata/daily_bars.py:356` 均定义 `_replacement_audit`（:363、383、394、403 写死 TDX）。下列写入口与事务出口定位均指 P0-B 该文件。
   - `upsert_daily_bars`（:443、748–757）按新旧来源允许替换，当前快照分支未比对许可。拟在快照分支增加 `licence_id is not None and row["source_licence_id"] == licence_id`。UPDATE WHERE（:767–779）保留自然键和旧来源，对快照再加旧许可非 NULL 且等于该入参，防止并发换证后误覆盖。`DailyBar`（:75–86）无许可字段，入参 `licence_id`（:448）才是写入的 `source_licence_id`。tdx_local 沿用原替换及审计条件。
   - 审计取 `old_source = row["source"]`（即 `market.daily_bars.source`）。`replaced_source` 为权威字段，`existing_source` 取同值作旧消费者兼容别名，下一版删除。差异记 `kind=f"replaced_{old_source}"`，同值加 `_same`。
   - 默认路径在 :754–757 由 `_log_reconcile`（:70）记逐字段差异或同值记录；`UpsertStats.reconcile_after_transaction`（:186–192、:803）在 `_reconcile_sink` 为 None 时无事务结果。验收须在默认出口断言同一 replacement_id 的提交记 committed、回滚记 rolled_back，以事务实际结束为准。
   - 探针消费者在 `origin/cli/IMPL-P0-B@e0164b5f` 的 `probes/tb140_history_load.py:506、524–534`（`apply_daily_bars.audit`）。验收 `kind.startswith("replaced_tdx_local")` 仍跟踪 TDX，快照新 kind 只记录，不计入探针的 TDX 待结算集合。
   - 五例：999991 同证快照 → mairui，差异记 replaced_mairui_snapshot；999992 tdx_local → mairui 仍记 replaced_tdx_local；999993 同值替换记对应来源的 _same；999994 正式行拒绝快照反向覆盖；999995 异证快照拒绝覆盖。逐例核旧来源、事务结果及正式读口；两例拒绝均保留旧行且无成功替换记录。

| 阶段 | 变更、进入条件与验收 | 回退 |
|---|---|---|
| 1 · 合入兜底 | 按 10:48 三条整改并复审合入：① 新增 `source=mairui_snapshot` 及迁移；② 同证正式采集到来时覆盖同证兜底；③ P0-A 按 K1 仅将同证兜底快照新增为可补缺口。兜底行不计正式覆盖；停牌、零量只计数不写。沿用 [15:05,17:00) 观察槽触发兜底。 | 停兜底投影，恢复原 api-247 采集；保留来源值与迁移，同证兜底仍作缺口，等待正式覆盖。 |
| 2 · 统一收盘与晋级 | 先按下述影子条件分层验收；契约变更、读写验收完成且编排者裁定后，统一由 17:15 收盘批触发，停旧观察槽的独立触发。仅对该批中满足 §2 终值、正成交、单位和可见性条件的 `mairui_snapshot` 行晋级；保留批回执及精度，拟新增正式来源 `mairui_snapshot_final`。 | 停止晋级，撤回新来源的正式读取资格，按批次重算缺口，切回阶段 1 及原正式计划；仅在核清已付费、未决后补缺。保留版本和实际发布时间。 |
| 2 · 正式覆盖口径 | K1 扫描对晋级且完整的行不再计缺口，同证未晋级兜底继续计缺。旧早取行永不晋级；同证已有 api-247 正式行优先。已切换板块的 api-247 仅用于异常纠错、日常校验抽样、历史回补。 | 依来源版本恢复原扫描口径；不为补金额精度逐只调用 api-247（NV-11 已裁定）。 |
| 3 · 清理旧调度 | 删除清单与阶段 2 同单交付，列明新增来源、精度标记及删除对象。阶段 2 稳定 10 个交易日即删除已停用的 P0-B 独立计划器代码、开关、worker 挂点及 S2 内联循环，详见下表。 | 回退清理版本，默认保留一个活动计划；按原批准卡选择阶段 1 或 2。已发和未决先对账，禁止自动清 HALT 或重跑整池。 |

**阶段 2 的影子期准入条件。** 北京 17:15 生产槽至少观察 10 个交易日。逐层对全部合格参照按 §3 离线比对；除权除息日、涨停、跌停、新股首日、复牌、科创板及创业板盘后固定价格成交等登记场景各至少 1 例，两板分别取盘后成交证据。天数只是下限，缺场景继续影子，缺证层仍走 api-247。影子期 api-247 例行仍为正式，快照只读、不晋级；影子期每日额外 1 次 api-245 须另批。每日按 §5 记录校准计数；取得两板盘后规则原文并完成影子验收方可切换。

### 计划器和脚本清单

阶段 2 同单交付删除清单及日落验收，干跑须证明重启和并发不加发。盘点 §三、§五的 A–E 与对象对应如下。

| 对象与基线定位 | 改动与验收 |
|---|---|
| 个人例行 `daily_bars_fetch_task`、`daily_bars_consumer.process`（A；`app/marketdata/daily_bars.py:1346`、`app/ingest/daily_bars_consumer.py:395`） | 保留个人意图、分母和授权，改为订阅同证收盘批。删已验收板块的逐码例行分发。 |
| 上市收盘父计划（A/B；`app/ingest/daily_market_close.py:46、201、300`、`app/workers/ingest.py:316`） | 保留领取、预留、结算与正式读口对账，移除当日分组派页。验证并发、重启、部分投影后均不加发。 |
| 多日计划与 CLI（A；`app/ingest/daily_bars_multiday.py:199、449`、`app/cli/daily_bars_multiday.py:19`、`app/ingest/daily_history_continuation.py:184`） | 从历史区间拆出 D；旧日仍按连续缺口分页，保留异常/抽样、503 与已结算空响应的专项条件。`app/ingest/daily_bars_empty.py:70`。 |
| 收盘批（B；`app/marketdata/realtime_close.py:127、140`、`realtime_collect.py:713`、`app/workers/ingest.py:148`） | 一个父意图输出观察及获准投影，盘中分钟槽保留。核实早收盘消费者的时效（NV-13）。 |
| P0-B 分支（B；`origin/cli/IMPL-P0-B@e0164b5f` 的 `app/ingest/daily_snapshot_fallback.py:67、116、188、229`、`app/workers/ingest.py:377`、`app/config.py:528`） | 复用投影与护栏测试；旧校准逻辑按 §3 量额判据更新。阶段 2 停旧 tick，稳定 10 个交易日即删独立触发、snapshot_fallback_enabled、snapshot_fallback_write_enabled 及挂点。分支实现未进固定基线。 |
| S2 与仓外包装（A；盘点:63、65、182–184） | 退役 docker exec 内联选码、200 只分组、3 秒等待、12 秒监视。撤下 `dep1129h/backfill/apply.sh` 与 `listed-apply/apply.sh` 的重复编排，保留正式 CLI 的只读计划、预算与人工中止。 |
| 仓外直发（C；盘点:64–65、204–210） | 正式 CLI → ingest → single_egress 接管诊断后，运维逐项撤下 `G-DATA-D2C/d2c_run.ps1`、`d2c_history_once.py` 及旧队列直发项。单独验收，保留离线回放。 |
| 暂停、纠错、对账（盘点:178–180、246–248） | 保留 `daily_bars_halt_clear.py:105`、`close_recon.py:52`、`bj_market_close.py:71` 的人工清闩、冻结审计和京市专项。17:40/19:00 对账不得改写早时点结论；日快照分析上限 17:30。 |
| 名单、个人高频（D/E；`app/master/daily_delivery.py:38`、`app/ingest/daily_lists.py:296、404`、`app/marketdata/realtime_collect.py:416、601`） | 另批三发才改名单逐份预留。仅在同证、同字段且满足时效的交集内复用个人报价。与日线独立验收。 |

部署前用隔离环境复核幂等、冻结与 as_of 读取。迟到、冲突行经获批纠错处理；回退保留历史数据。盘点:184、244–250；`app/marketdata/daily_snapshot.py:27、41`、`docs/threat-model.md`「硬红线」。

## §5 每个交易日能省多少次请求

**改前按实发计，改后按当日已切换沪深板块的正式日线计。** 四板块全部切换时，一个许可在 D 日的常态预算为 21 + X 次 HTTP。按占位上界 300（未验证，架构设定）估算为 21～321 次，实际预算待校准。全接口总量、历史补采和单日冻结积压分别列账。

| 改前观测 | ai.3 只读基线与出处（`origin/cli/MR-CALL-COUNT@972beb48:docs/tmux/MR-CALL-COUNT-1208.md`，下称《计数》） |
|---|---|
| 全接口实发 | 北京 12-02、03、04、07、08 依次为 792／1,046／5,471／0／13,390，五日约 20,699 次（含发送失败，排除预发送拒绝；api-248、297 按成功批／回执计下限）。《计数》§一至三、七。 |
| 沪深逐只日线 | daily_bars.history 五日 10,672 次，其中 74.1% 补更早交易日。12-08 的 6,997 次里仅 84 次对应当天。《计数》§二、四、八。 |
| 当天覆盖与耗时 | 五日当天多数证券未采齐；已达全市场规模的三日从收盘到采齐约 20h22m～133h35m（按只数，截至整分钟，集合有差异）。12-07、12-08 截至统计时仅 88.3%、7.9%。可计数部分峰值 ≤21 次/分钟，慢在逐只排程及多轮补采，未触及上游限频。《计数》§五、六、八。 |
| 规模与积压 | 5,222 仅为沪深全缺时逐只上界（12-01 上市数近似，`G-OPS-MAIRUI-FULLMKT-1201.md:68`）。2,380 是 12-07 冻结积压规模，次日补采，不入日常区间。《计数》§四、五；`RESUME-1208-STRAT-mairui-fullmarket-daily.md` §2。 |

| 已切换的沪深板块（沪主板、深主板、创业板、科创板）及对照范围 | D 日分母 | 改前 → 阶段 2 | 计入 21 + X |
|---|---|---|---|
| 已切换板块当日正式日线 | D 日已切换层上市 A 股数 N | 当天逐只取数、多数未采齐（《计数》§四、五） → 1 次 api-245 + 分层随机 api-247 哨兵 + 异常逐只 api-247 | 是；四层切齐为 1 + 20 + X，部分切换只计已切层各 5 只 |
| 未切换沪深板块 | D 日各未切换层上市数 | 沿用逐只 api-247 例行 | 否 |
| 北交所专项 | D 日专项获批的京市证券数 | 逐只 api-297，依 §3 门闩；京市不在 api-245 的《股票列表》范围内，即使观察批出现京市行也单列 | 否 |
| ETF | D 日现有 ETF 路径的授权目标数 | api-245 名单为《股票列表》，ETF／基金走基金页接口；ETF 日线继续走现有路径，本设计不改造 | 否 |

- **哨兵。** 每层随机抽 5 只，四层共 20 只。按每只独立且异常率均为 p，单日检出率为 1 − (1 − p)²⁰：p=1% 时约 18.2%，p=5% 时约 64.2%。质量准入依 §4 多日影子全量比对和稀有场景覆盖。首轮停牌仅作描述性统计，api-71 预算为 0（NV-09）。
- **常态。** X 为阶段 2 的异常逐只 api-247 数。按码合并待核（含停牌冲突、零量未判、校验失败）、时点不合格、新股首日与复牌，扣除可复用的哨兵。四层切齐时为 1 + 20 + X。**X_max=300，未验证（架构设定）**。校准前 300 仅作预算占位上界，不作任何通过门槛。
- **NV-12 校准。** 影子期每日记录上述四类按码去重的只数，同时用 SELECT 统计同证 D 日库内 is_suspended 为真和零量的行数，逐层列示。取前 10 个交易日每日去重只数的最大值与 P95；X_max 取 max(P95 × 1.5, 观测最大值)，向上取整到 50 的倍数，经编排者裁定写入执行卡。
- **压力回退。** 阶段 2 先计候选再派发，预计超过卡内核定上限则受影响层回退逐只 api-247，已抽、已补、未决均先对账去重。部分层回退合计为已发快照 1 + 回退层上市数，其余层哨兵和异常另计。四层全回退且已抽 20 只时，剩余至多 N − 20 ≈ 5,202；含快照总计 ≤1 + N ≈ 5,223（N≈5,222）。压力上界不含历史补采，仍受原卡预算与 HALT 约束；回退不重发已发或未决的 api-245。

| 其他数据类 | 改前预算（次） | 改后预算（次） | 分母、来源或例外 |
|---|---|---|---|
| 个人当日日线 | 缺 M 只取 M 次 | 复用同证合格收盘批，额外 0 | 个人授权范围不扩大。盘点:40、176；`app/marketdata/daily_bars.py:972`。 |
| 全市场实时报价 | 盘中 0–240，旧收盘槽 0–1 | 盘中不变；17:15 的 1 次已计入已切换板块合计 | 按已占槽去重。盘点:44、190、224；`config/realtime.yaml:6`。 |
| 个人实时 api-248 | ≤960 × ⌈M/20⌉ | 上界不变 | 240 分钟 × 每分钟 4 轮。仅在确认时效后可缩小高频池（NV-13）。盘点:45、224–226；`config/realtime.yaml:5`。 |
| 当日分钟 api-367／历史分钟 api-337 | 当日每缺码 1／历史每缺页 1 | 不变 | 20 码各缺一页为 20。同一缺格只取一次。盘点:51–52、234；`app/ingest/personal_minute_close.py:442、475`。 |
| 历史日线／京市专项 | 沪深每缺日期页 1／京市每获批页 1 | 不变 | 只合并同码连续缺口，显式页长遵守本地最多 10 个开市日。10 个独立缺页为 10，合格回执全命中为 0。盘点:42、46；[京市历史](https://www.mairuiapi.com/bjdata#api-297)。 |
| 基准目录及单指数／行业及概念 | 各组 0–2 | 不变 | 每种回执至多 1 次。盘点:47–50；`app/ingest/index_bars.py:43`、`sector_close.py:296`。 |
| 三市场名单／日历 | 现卡名单 0；日历每缺年 1 | 不变 | 名单另批后 0–3；查当年、次年日历最多 2，许可验证另计。盘点:57–62、216；[沪深](https://www.mairuiapi.com/hsdata#api-1) · [京市](https://www.mairuiapi.com/bjdata#api-274) · [科创](https://www.mairuiapi.com/kcdata#api-285)。 |
| 财务／分红／个股资金流 | 常规 0；获批取单股利润表 1、20 日资金流 1，分红重放 0 | 不变 | 本地复权、周线和报告重放均为 0。盘点:53–56、235–236。 |
| 股池／因子 | 生产 0 | 不变 | 另立项时[涨停](https://www.mairuiapi.com/hsdata#api-14)、[跌停](https://www.mairuiapi.com/hsdata#api-15)、[炸板](https://www.mairuiapi.com/hsdata#api-18)三个日池为 3；因子按每 50 股 × ≤20 因子 1 发，计费 10 次。盘点:103–107、145、178。 |

§3 首轮收盘批最多 1 次 api-245，api-247、api-71 增量均为 0。影子期另批，哨兵与异常补采从阶段 2 切换后起算。

## §6 接口登记与 CI 防再犯

**本单不落盘 endpoints.yaml。** 登记清单须与 `scripts/ci/check_mairui_endpoints.py` 在同一 PR 落地，防止新增调用与登记漂移。初始登记源为 [PLAN-CAPABILITIES](PLAN-CAPABILITIES.md) 的 246 个编号；以下五项展示完整条目格式。盘点:252–263。

每项登记 ID、官网锚点、必填 host（常规 api.mairuiapi.com、Pro 专用 pro.mairuiapi.com 或获准的具体专属子域名）、无鉴权路径、方法、粒度、同义批量替代、额度、套餐、分用途日调用估算、责任人和调用者。无等价替代填 null；受限替代登记范围、证据和启用状态。未接项调用者为空、生产预算为 0。示例 owner 为建议职责，调用者列举已知入口。

```yaml
- id: api-245
  page_anchor: https://www.mairuiapi.com/hsdata#api-245
  host: api.mairuiapi.com
  path: /hsrl/ssjy/all
  method: GET
  granularity: 全市场一次
  batch_alternative: null
  quota: {http_per_minute: 1, shared_egress: true}
  tier: 包年、钻石或有效 Quant Pro
  daily_calls_estimate: {intraday: "0..240", close: "0..1；首轮比对 ≤1，不含影子期", retry: "首轮已发或未决均为 0"}
  owner: 行情采集维护人
  callers: [app.marketdata.realtime_close.request_market]
- id: api-247
  page_anchor: https://www.mairuiapi.com/hsdata#api-247
  host: api.mairuiapi.com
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
  daily_calls_estimate: {history: 缺失连续日期页之和, correction: 按卡异常 X 次, sample: 阶段 2 每个已切层 5 次（四层 20 次）, routine_before_switch: 当日缺码数, routine_after_switch: 正常为 0，超限按层回退}
  owner: 日线采集维护人
  callers: [app.ingest.daily_bars.fetch_mairui_daily_bars]
- id: api-248
  page_anchor: https://www.mairuiapi.com/hsdata#api-248
  host: api.mairuiapi.com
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
  host: api.mairuiapi.com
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
  host: api.mairuiapi.com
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
| 主机未登记或自动跟随跨主机 302 | 出口不自动跟随跨主机 302；目标主机不在该端点登记内即拦，禁止转发鉴权。已登记 Pro 端点直接请求登记主机并纳入同一限频与预算。 |
| 有等价批量却循环逐只发送 | 连同 helper、推导式及每码一任务检查。阶段 2 已过验收的板块逐只扫当日应拦；保留历史、具名异常和有预算的校验。 |
| 缺日预算、超限、混淆 HTTP 与计费 | 复算证券数、页数、分钟、权重与重试。首轮 api-245 已发（含失败、超时）或未决后再次发送必拦；本地拒绝确证零 HTTP 才可在原窗重新争槽。51 股 × 21 因子需 4 发，计费 40 次。重复 ID、模板或缺官网锚点须失败。 |
| 绕单一出口、writer 或消费保护 | 拦截生产脚本直连、跨网卡、直接 SQL 写目标表和逾越授权的探针。POST 上线前须接同一受控出口；仓外队列另预检。 |

边界用例包括 0/1/20/21 只、跨许可、重启未决、重复批、HALT 后回滚、早取晚写和有报价无正式行。逐只例外须绑定调用者、场景、预算、批准依据与期限。失败消息只列定位、端点编号与原因。盘点:257–263；`app/ingest/egress.py:230、656`、`docs/threat-model.md`「写库门闩」。

## §7 未验证项与责任边界

两份文档共用 [PLAN-CAPABILITIES 汇总](PLAN-CAPABILITIES.md#汇总)的 14 个 NV 编号。执行责任如下。

| 事项 | 关闭责任与依据 |
|---|---|
| NV-01～NV-06 套餐、频率、因子与资金流 | 运维核本证授权、限频和回执版本。NV-02 两源暂共用 60 秒间隔，首轮按 §2 封槽，已发或未决不再发；用途方核字段及历史深度。盘点:190、269。 |
| NV-07～NV-10 覆盖、单位、停牌与时点 | 后端实现并测试 §3 CLI，架构师评审后由编排者派单。NV-09 首轮仅统计停牌、待核和零量，api-71 保持 P1；首轮比对之后再议是否升 P0 及验证调用，需另批。NV-10 盘后规则原文阻塞阶段 2 切换，不阻塞首轮；区间和分钟另按回执验收。策略粒度表「重点核实」、`app/ingest/daily_bars.py:170`。 |
| NV-11 金额精度 | **已裁定（2026-12-08，编排者）：** 成交额取快照 cje，精度百元（`amount_precision=hundred_yuan`），不为补精度逐只取数；以后哪条策略确实需要精确成交额再议。来源晋级与读口的契约、迁移及回读验收由后端执行。见 §2、§4。 |
| NV-12 异常补采预算 | X_max=300，未验证（架构设定）；仅作占位。按 §5 前 10 个交易日计数、校准、裁定并入卡。改前实发见《计数》。 |
| NV-13 仓外退役与报价时效 | 运维核旧调度停用记录、旧观察槽消费者及个人池交集；15:05 早取回执不得重放作首轮收盘输入。盘点:267–271。 |
| NV-14 京市完整量价 | 专项依 §3 独立取证，当前仍受默认门闩约束。 |

本轮交付限于离线设计。真调派单、来源契约、生产切换、仓外退役与 CI 实现各按对应审批和验收推进。
