# T-A232 行情口径契约

## 1. 范围与 #387 的关系

本文件裁定 `/quotes`、聚合行情与 SSE `quote` 的五项语义，配套主契约为 `docs/api-contract.md` §1、§5.1、§7.3、§8。它只补充语义，不改既有端点行内字段清单。

PR #387 的 `/quotes` 行尾时段表给出计龄口径。`[09:30,11:30)`、`[13:00,15:00)` 是盘中，午休参照当日 11:30，收盘后（含 15:00 整点）参照当日 15:00。前端 `lib/quoteDisplay.ts:referenceTime` 在闭市日使用响应提供的最近开市日收盘，在盘前使用已明确给出的上一开市日收盘。

RT-04：见 PR #405 docs/contracts/T-A233-*（合入后生效）。

### 1.1 RT-03 时点、过期阈值与降级覆盖

本节记录 RT-03 的时点规则，逐入口验收要求列在下方。

- 北京时间 15:00 是市场收盘、收盘后展示计龄及日线回落项级 `t` 的参照。正式日线须满足 `fetched_at` 不早于该行交易日北京 17:10 且 `fetched_at <= as_of`。当前交易日的正式日线自 17:10 起才有资格读出。出处为 `marketdata/quotes_read.py:_daily_closes` 与 `marketdata/daily_finality.py:final_daily_bar_clause`。
- `stale_threshold_s` 由 `config/realtime.yaml` 配置，当前默认取两倍报价间隔（2 × 15 秒），见 T-A230。该值用于行情计龄。§7.3、§8 的降级轮询下限仍为每次至少 15 秒并带 `If-None-Match`，适用于 `/terminal`、`/today`。
- `GET /quotes` 的 `read_quotes` 用同一查询时点读取实时与日线。`GET /terminal` 的聚合报价调用该读口，`GET /market/overview` 的正式收盘也受 17:10 与查询时点约束。SSE 新发布使用发布钟筛选已提交实时批及项级 `t`，`GET /stream` 续传库存原值，见 API 契约 §8。
- 实时快照合查（`quotes_read._realtime_snapshots`，多证券一次读取）每代码取最新行：同一 `(code, ts)` 先取最高 `revision`，再按 `(ts, revision, fetched_at)` 降序取一整行，价量时点同行，不按整次请求只选一个批次；后到的旧 `ts` 不覆盖新 `ts`，不以 `fetched_at` 优先。PIT 双截止（`ts`/`fetched_at`）及未来 `fetched_at` 不可见维持既有。出处：`reports/G-FIX-1128d-后端.md` §r3（裁定（G-FIX-1128d-r3））。

RT-03 验收（按入口）：

- `GET /quotes`：覆盖 15:00 前后、17:10 前后、午休、闭市和未来 `fetched_at`，断言盘中回退、stale 判定、`t`/`data_as_of` 及无新增错误码。
- `GET /terminal`：断言行级行情沿用同一 `query_as_of`，SSE 断线后按至少 15 秒并带 `If-None-Match` 轮询，不能把旧盘中行当收盘。
- `GET /market/overview`：断言 17:10 前不读正式日线收口，17:10 后只读单一可见交易日批次，跨日不拼接。
- `GET /stream`：断言 `quote` 帧按项级 `t` 判 stale，帧级 `data_as_of` 取最早可信 `t`，断线降级不改变帧字段或错误码。

## 2. 五项裁定

### 2.1 市场收盘与日线终值

- 北京时间 15:00 是市场收盘时点，用于日线回落的项级 `t` 与收盘后展示计龄。出处为 `src/backend/app/marketdata/quotes_read.py:read_quotes` 与前端 `lib/quoteDisplay.ts:referenceTime`。
- HTTP 正式日线要求 `fetched_at` 不早于行自身交易日北京时间 17:10，且不晚于查询 `as_of`。出处为 `quotes_read.py:_daily_closes`、`daily_finality.py:final_daily_bar_clause` 及 `aggregates/market_overview.py`。`quotes_read.py:_fresh_close_day` 在开市日 17:10 前不认定当日 fresh 收盘日。
- 本人日线快照由 `daily_snapshot.py:build_owned_snapshot` 构建，仅对快照日当日行要求 `fetched_at` 落在快照日北京时间 [17:10, 17:30]。历史行的入选时点条件是 `fetched_at` 不晚于快照日 `as_of`（17:30），`is_final` 仍按行自身交易日北京时间 17:10 判定。见 [日线快照契约 §10 J14](daily-snapshot-from-bars.md)。
- 厂商仅称预计 17:10 完成，实际每日完成时刻未实测，门槛仍按本仓契约执行。见 [麦蕊沪深历史分时交易](https://www.mairuiapi.com/hsdata)与[麦蕊指数历史分时交易](https://www.mairuiapi.com/hszsdata)。

#### `formal_close_at` 逐入口验收（T-M1206-RT-03-ADJ）

下表为待验收预期。时点均为北京时间，17:10 边界场景沿用 RT-03，当日正式日线自 17:10:00 可见，门槛前选中实时行。回落场景须选中较早交易日可见的正式日线。正式收盘键须按主契约 §1 以 `+08:00` 格式输出，并与同一行情的 `t` 相等；无更早建议时三者（键、`t`、行级 `data_as_of`）相同，有更早建议时行级 `data_as_of` 取较早者，该场景须单独验收。

| 入口 | 17:09:59 | 17:10:00 与 17:10:01 | 闭市与周末回落 | 盘中实时行 | 无合格行情 | 用例 |
|---|---|---|---|---|---|---|
| `GET /terminal` 的 `rows[].quote` | 无键 | 有键且等于 `quote.t` | 有键且等于回落行的 `quote.t`，新鲜度看行级 `data_status` | 无键 | `quote=null`，无键 | 17:10 边界沿用 RT-03 的 `test_rt03_terminal_1710`（工作树中未找到定义，未验证）。其他场景新增，待测试席 |
| `GET /today` 的 `focus.items[].quote` | 无键 | 有键且等于 `quote.t` | 有键且等于回落行的 `quote.t`，新鲜度看行级 `data_status` | 无键 | `quote=null`，无键 | 新增，待测试席 |
| `GET /quotes` 的 `items[]` | 无键 | 即使采用正式收盘且 `t` 为 15:00，仍无键 | 无键 | 无键 | 行情字段可为 `null`，项级无 `quote` 容器且无该键 | 新增，待测试席 |

### 2.2 `change_pct` 与价格小数位

- 类型仍为 `string(decimal)`。`quotes_read.py:read_quotes` 的实时分支使用 `change_pct_text`，日线分支先用 `daily_change_pct` 计算 `(close - pre_close) / pre_close * 100`，再调用相同的格式化函数。两函数见 `marketdata/change_pct.py`，有效百分数用 `ROUND_HALF_UP` 保留最多四位小数，短小数可保留原精度，例如 `"1.386"`。前收缺失或非正时日线涨跌幅为 `null`。
- ETF `price` 最多三位小数，沿 v0.2.8 与 `/quotes` 既有说明及 ETF `format(..., ".3f")`；股票不强制补齐两位尾零，沿现有 `format(..., "f")`。前端展示位数自定，字段类型不变。

### 2.3 `data_as_of` 是行情时点

- 遵循 A-12（§1.1、§5.1 `DataStatusBlock`），`data_as_of` 取实际参与内容的数据时点中最早的非空值，不能用生成、评估、当前、发布或心跳时刻替代。Evidence 示例已区分 `data_as_of=2026-11-02T15:00:00+08:00` 与 `fetched_at=2026-11-02T16:40:00+08:00`。
- 现行 HTTP `/quotes` 的实时与日线回落有效项均输出 `data_as_of = t`。实时的 `t` 取行情 `ts` 转北京后的时点，日线回落取交易日 15:00（北京时间）。`fetched_at` 是内部可见性证据，不在项级输出。出处为 `marketdata/quotes_read.py:read_quotes` 的两个分支与 `QuoteItem`。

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
