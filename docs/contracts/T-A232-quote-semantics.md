# T-A232 行情口径契约

## 1. 范围与 #387 的关系

本文件裁定 `/quotes`、聚合行情与 SSE `quote` 的五项语义，配套主契约为 `docs/api-contract.md` §1、§5.1、§7.3、§8。它只补充语义，不改既有端点行内字段清单。

PR #387 的 `/quotes` 行尾时段表给出计龄口径。`[09:30,11:30)`、`[13:00,15:00)` 是盘中，午休参照当日 11:30，收盘后（含 15:00 整点）参照当日 15:00。前端 `lib/quoteDisplay.ts:referenceTime` 在闭市日使用响应提供的最近开市日收盘，在盘前使用已明确给出的上一开市日收盘。

RT-04：见 PR #405 docs/contracts/T-A233-*（合入后生效）。

### 1.1 RT-03 时点、过期阈值与降级覆盖

本节记录 RT-03 的时点规则，逐入口验收要求列在下方。

- 北京时间 15:00 是市场收盘、收盘后展示计龄及日线回落项级 `t` 的参照。正式日线须满足 `fetched_at` 不早于该行交易日北京 17:10 且 `fetched_at <= as_of`。当前交易日的正式日线自 17:10 起才有资格读出。出处为 `marketdata/quotes_read.py:_daily_closes` 与 `marketdata/daily_finality.py:final_daily_bar_clause`。
- `stale_threshold_s` 由 `config/realtime.yaml` 配置，当前默认取两倍报价间隔（2 × 15 秒），见 T-A230。该值用于行情计龄。§7.3、§8 的降级轮询下限仍为每次至少 15 秒并带 `If-None-Match`，适用于 `/terminal`、`/today`。
- **共用读口**。`GET /quotes` 的 `read_quotes` 用同一查询时点读取实时与日线。`GET /terminal` 的聚合行情调用该读口，`GET /today` 的关注行情沿用终端聚合结果。
- **独立选批**。`GET /market/overview` 独立选择市场行情批次，其正式收盘数据同样受 17:10 门槛与查询时点约束。
- **独立发布**。`GET /stream` 的新 SSE 行情由发布方按发布钟筛选已提交实时批及项级 `t`，续传库存原值，见 API 契约 §8。
- 实时快照合查（`quotes_read._realtime_snapshots`，多证券一次读取）每代码取最新行：同一 `(code, ts)` 先取最高 `revision`，再按 `(ts, revision, fetched_at)` 降序取一整行，价量时点同行，不按整次请求只选一个批次；后到的旧 `ts` 不覆盖新 `ts`，不以 `fetched_at` 优先。PIT 双截止（`ts`/`fetched_at`）及未来 `fetched_at` 不可见维持既有。出处：`reports/G-FIX-1128d-后端.md` §r3（裁定（G-FIX-1128d-r3））。

RT-03 验收（按入口）：

- `GET /quotes`：覆盖 15:00 前后、17:10 前后、午休、闭市和未来 `fetched_at`，断言盘中回退、stale 判定、`t`/`data_as_of` 及无新增错误码。
- `GET /terminal`：断言行级行情沿用同一 `query_as_of`，SSE 断线后按至少 15 秒并带 `If-None-Match` 轮询，不能把旧盘中行当收盘。
- `GET /market/overview`：断言 17:10 前不读当日正式日线批次。选取正式日线批次时只读单一可见交易日批次，跨日不拼接。
- `GET /stream`：断言 `quote` 帧按项级 `t` 判 stale，帧级 `data_as_of` 取最早可信 `t`，断线降级不改变帧字段或错误码。

## 2. 五项裁定

### 2.1 市场收盘与日线终值

- 北京时间 15:00 是市场收盘时点，用于日线回落的项级 `t` 与收盘后展示计龄。出处为 `src/backend/app/marketdata/quotes_read.py:read_quotes` 与前端 `lib/quoteDisplay.ts:referenceTime`。
- HTTP 正式日线以北京时间 17:10 为资格门槛。`fetched_at` 须不早于该行交易日 17:10，且不晚于查询 `as_of`。出处为 `quotes_read.py:_daily_closes`、`daily_finality.py:final_daily_bar_clause` 及 `aggregates/market_overview.py`。
- 共用个股读口当前在每码选取最近合格正式行前要求 OHLC 非空。`pre_close` 缺失、非有限或小于等于零时，`change_pct=null`，正式行仍可采用。选中行的 `close` 非有限时，涨跌幅也为 `null`。出处为 `quotes_read.py:_daily_closes`、`read_quotes` 与 `change_pct.py:daily_change_pct`。REV-850 A4 所述「每码选行前排除非有限 `close`，因而可回落到较早的合格正式行」尚未在本基线实现，选行查询没有 A4 所述的 `close < Infinity` 比较。
- 本人日线快照由 `daily_snapshot.py:build_owned_snapshot` 构建，仅对快照日当日行要求 `fetched_at` 落在快照日北京时间 [17:10, 17:30]。历史行的入选时点条件是 `fetched_at` 不晚于快照日 `as_of`（17:30），`is_final` 仍按行自身交易日北京时间 17:10 判定。见 [日线快照契约 §10 J14](daily-snapshot-from-bars.md)。
- 厂商仅称预计 17:10 完成，实际每日完成时刻未实测，门槛仍按本仓契约执行。见 [麦蕊沪深历史分时交易](https://www.mairuiapi.com/hsdata)与[麦蕊指数历史分时交易](https://www.mairuiapi.com/hszsdata)。

- （T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足） 风控、建议风险项、计划草稿和日报估值取本人日线收盘时，与个股行情终值读取共用逐行资格：在 `DISTINCT ON (code)` 按每码选最近交易日之前，要求 `trade_date` 不晚于 `as_of` 的北京日期、该交易日北京时间 17:10 ≤ `fetched_at` ≤ `as_of`、`adj_type='none'`、OHLC 完整、`close` 非空且有限为正、明确未停牌、合格 `source='mairui'` 且匹配本人有效许可；终值判定沿用 [daily-bars-source §11.4](daily-bars-source.md#114-读取最终可用)：原行未达 17:10 但本人终值证据满足 17:10 ≤ 证据采集时刻 ≤ `as_of` 时，以证据值入选，可见时刻取证据采集时刻；调用侧选中后再丢弃会丧失回落机会，不满足此门禁。
- （T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足） **编排者 12-07 19:13 裁定（编排者暂定，未验证）**。允许对全部控制项使用最近一个合格的前日终值，最多回落 1 个交易日并标注「已回落」，超过 1 个交易日按 `unknown` 记缺口；券商价只用于持仓市值，不用于止损和 RC 门禁，过了导入当日即按 `unknown`。指定基准日或到期日（`exact_trade_date`）须精确匹配，无合格值时记缺口，不回落。

#### `formal_close_at` 逐入口验收（T-M1206-RT-03-ADJ）

下表为待验收预期。时点均为北京时间，17:10 边界场景沿用 RT-03，当日正式日线自 17:10:00 可见，门槛前选中实时行。回落场景须选中较早交易日可见的正式日线。正式收盘键须按主契约 §1 以 `+08:00` 格式输出，并与同一行情的 `t` 相等；无更早建议时三者（键、`t`、行级 `data_as_of`）相同，有更早建议时行级 `data_as_of` 取较早者，该场景须单独验收。

| 入口 | 17:09:59 | 17:10:00 与 17:10:01 | 闭市与周末回落 | 盘中实时行 | 无合格行情 | 用例 |
|---|---|---|---|---|---|---|
| `GET /terminal` 的 `rows[].quote` | 无键 | 有键且等于 `quote.t` | 有键且等于回落行的 `quote.t`，新鲜度看行级 `data_status` | 无键 | `quote=null`，无键 | 17:10 边界沿用 RT-03 的 `test_rt03_terminal_1710`（工作树中未找到定义，未验证）。其他场景新增，待测试席 |
| `GET /today` 的 `focus.items[].quote` | 无键 | 有键且等于 `quote.t` | 有键且等于回落行的 `quote.t`，新鲜度看行级 `data_status` | 无键 | `quote=null`，无键 | 新增，待测试席 |
| `GET /quotes` 的 `items[]` | 无键 | 即使采用正式收盘且 `t` 为 15:00，仍无键 | 无键 | 无键 | 行情字段可为 `null`，项级无 `quote` 容器且无该键 | 新增，待测试席 |

**`closing_snapshot_at` 逐入口验收**

对实际采用的实时行，快照的 `ts` 和 `fetched_at` 均须在查询时点可见。证据要求快照来自批量取价端点，有本人同许可、同批次的成功批量回执，且回执在查询时点已完成。回执请求与快照观察时点须属同一北京时间日期，快照取回时点须落在请求至完成的区间，含两端。匹配回执的请求方为 `market.close`，或请求时点达到北京时间 15:00，即归为盘后快照。证据键还要求实际观察时点达到该日北京时间 15:00，值取该快照的实际观察时点。无匹配回执时，观察晚于 15:00 的快照可产生盘后 gap，证据键仍省略。当前时钟过 15:00 不会给旧盘中行情补签。

`closing_snapshot_at` 证明对应的盘后观察。`formal_close_at` 由可见且满足其交易日北京时间 17:10 终值门槛的正式日线给出。消费端须检查本项价格可用、`t` 可解析，并对照同项原串。禁止跨项、跨响应或跨入口借证，也不得仅凭 gap、等值异写的时点或北京时间 15:00 推定任一证明。下表为待验收断言。

| 入口 | 采用匹配回执的盘后快照（观察时点为北京时间 15:00 或 15:12） | 无匹配回执、观察早于 15:00 或无合格行情 | 采用正式日线 |
|---|---|---|---|
| `GET /quotes` 的 `items[]` | 有 `closing_snapshot_at`，与同项 `t` 原串相等，值为实际观察时点（15:00 或更晚，如 15:12）。省略 `formal_close_at` | 省略两证据键，无匹配回执时可有盘后 gap | 省略两证据键，`t` 取日线交易日北京时间 15:00 |
| `GET /terminal` 的 `rows[].quote` | 非空行情有 `closing_snapshot_at`，与 `quote.t` 原串相等，值为实际观察时点（15:00 或更晚，如 15:12）。省略 `formal_close_at` | 省略两证据键，无行情时 `quote=null` | 省略 `closing_snapshot_at`，`formal_close_at` 为日线交易日北京时间 15:00 |
| `GET /today` 的 `focus.items[].quote` | 同终端行 | 同终端行 | 同终端行 |
| `GET /stream` 的 `quote` 帧 | 出帧时省略两证据键 | 出帧时省略两证据键 | 出帧时省略两证据键 |

REST 的省略场景须断言键缺席。消费端分别覆盖同项原串相同、同一瞬时但原串不同、证据缺席三种情况。只有同项原串相同才可用相应证据。可见性另覆盖快照 `ts`、`fetched_at` 或回执完成时点晚于查询时点的场景。

`/quotes` 的 `t` 由 `.isoformat()` 生成，证据键由模型序列化 datetime。聚合将 `t` 解析为 datetime 后随模型重新序列化。所有子秒及偏移写法下证据键与 `t` 是否逐字相等，以及上表逐入口的运行验收，均未验证。

### 2.2 `change_pct` 与价格小数位

- 类型仍为 `string(decimal)`。`quotes_read.py:read_quotes` 的实时分支使用 `change_pct_text`，日线分支先用 `daily_change_pct` 计算 `(close - pre_close) / pre_close * 100`，再调用相同的格式化函数。两函数见 `marketdata/change_pct.py`，有效百分数用 `ROUND_HALF_UP` 保留最多四位小数，短小数可保留原精度，例如 `"1.386"`。前收缺失或非正时日线涨跌幅为 `null`。
- ETF `price` 最多三位小数，沿 v0.2.8 与 `/quotes` 既有说明及 ETF `format(..., ".3f")`；股票不强制补齐两位尾零，沿现有 `format(..., "f")`。前端展示位数自定，字段类型不变。

### 2.3 `data_as_of` 是行情时点

- 遵循 A-12（§1.1、§5.1 `DataStatusBlock`），`data_as_of` 取实际参与内容的数据时点中最早的非空值，不能用生成、评估、当前、发布或心跳时刻替代。Evidence 示例已区分 `data_as_of=2026-11-02T15:00:00+08:00` 与 `fetched_at=2026-11-02T16:40:00+08:00`。
- 现行 HTTP `/quotes` 的实时与日线回落有效项均输出 `data_as_of = t`。实时的 `t` 取行情 `ts` 转北京后的时点，日线回落取交易日 15:00（北京时间）。`fetched_at` 是内部可见性证据，不在项级输出。出处为 `marketdata/quotes_read.py:read_quotes` 的两个分支与 `QuoteItem`。

- （T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足） 风控 `observation` 及 `Evidence` 的市场时点与实际可用时刻按 [API §5.1](../api-contract.md#51-通用对象) 分别留证；缺可信时点时记缺口，例示的盘后采集时刻仅用于说明字段含义，正式日线估值资格见 §2.1。

### 2.4 `volume` 与 `amount`

`volume` 单位为股，`amount` 单位为元，类型均为 `string(decimal)`，与 §5.1 `Bar` 一致。上游若返回手，由 ingest 换算为股；接口不改成手，前端按手展示时自行除以 100（1 手 = 100 股/份）。不强制固定小数位或尾零。出处为 §5.1 `Bar`；上游量额单位仍【待 T003 核实】。

### 2.5 SSE `quote` 帧与发布返回值

- `marketdata/realtime_publish.py:build_quote_data` 按 API 契约 §8 逐项检查 `t` 格式及发布截止。投影允许时点合格的回落项和旧 stale 项同帧，生产路径 `publish_committed_batch` 的输入来自已提交的实时快照。帧形状沿用 §8。
- 帧级 `data_as_of` 按 UTC 瞬时取已纳入项中最早的 `t` 字符串，同瞬时取输入第一项。客户端按项级 `t`、#387 时段表和 `stale_threshold_s` 计龄，见 `streamEvents.ts:updateQuoteRows` 与 `quoteDisplay.ts:withQuoteFreshness`。
- `marketdata/realtime_publish.py:publish_quote` 现行仅在 transport 写出新帧时返回 `True`。无合格项、发布失败或 `notify/transport.py:publish` 去重返回空串时，均返回 `False`。
- **R1（T-M1206-RT-03-ADJ）**　17:10 是 REST 日线终值的资格门槛（见 §1.1），到达该时点本身不触发自动 `quote` 终值帧（SSE 不负责 17:10 终值帧，终值以 REST 为准），仓库内也未找到专为该时点发布行情终值帧的定时任务（调度全量未验证）。例行日线收盘批写入并提交后，可发 `data_status(dataset=daily_bars)`（`fresh` 或 `partial`，`data_as_of` 为批次采集时点），让 `/terminal`、`/today` 重读。发帧要求采集时点晚于 15:00，可能早于 17:10，重读以当时可见的 REST 行情为准。正常调度下的先后待 ADJ-04 核实。
- **R2（T-M1206-RT-03-ADJ）**　实时采集实际写入并提交后才尝试发布新 `quote`。午休、闭市、周末及节假日无周期性或补发的新 `quote`，交易日北京时间 15:05（含）至 17:00（不含）的收盘观察批可发布，也可独立去重发送 `data_status(dataset=quotes, data_status=stale)`，无需以 `publish_quote` 返回值为门。客户端沿用本节的过期判定和主契约 §8 的续传与 `reset` 重读规则。

## 3. 实现与后续

- 后端已按 §2.2、§2.3、§2.5 实现日线涨跌幅四舍五入、项级 `data_as_of=t` 和新帧发布返回值。正式日线可见门槛见 §2.1。
- 前端已按 SSE 项级 `t` 计龄，展示位数由前端自定。SSE 接收的小数秒精度仍待另单收紧，见 API 契约 §8。
- T-M1206-RT-03-ADJ／ADJ-04（后端）：核实正常调度下 `data_status(daily_bars)` 与 17:10 的先后（未验证）。R1 兜底（后端补发或前端过 17:10 只读一次）暂缓，待取得证据。

## 4. 未验证清单

- 厂商所称 17:10 为预计完成时刻，本仓未实测实际每日完成时刻。
- 上游量额单位待 T003 核实，本文件不据此关闭 §5.1 `Bar` 的待办。
- T-M1206-RT-03-ADJ／ADJ-04：正常调度的 `data_status(daily_bars)` 能否早于 17:10、页面重读时终值是否可见，均未验证。R1 兜底（后端补发或前端过 17:10 只读一次）暂缓待证据。
