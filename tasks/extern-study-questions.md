# ROOT-1209 外部调研 5 问（按原题顺序补答）

- 2026-12-10 MST｜ai.3（DeepSeek）｜EXTERN-STUDY-FILL-1210
- 原题：`origin/orch/tmux-direction@7ed39160655eaff9ad74a3ea859f9caf1f528fad`，`docs/tmux/extern/extern-study-questions.md:63-69`（5 题原文顺序）。
- 作答基线：`origin/main@5ac84ce0c84f26549c67e63c3edcad84d9f2b03b`（#930 合入后的 main）。本文所有本地行号均指该固定 SHA；外部项目均给固定提交或固定文档 URL，并注明访问日期。
- 对照输入：`/mnt/f/workspace/team/cli-queue/done/EXTERN-STUDY-ROOT1209/gap.md`（已答 0／部分答 4／偏题 1；Q3、Q4 顺序交换；原 Q5 无答案）。
- 与 #930 的关系：#930 已核过的 Qlib、vn.py 出处保留不改；本文只补缺、按原题顺序重排，并对两处证据问题作勘误：①Qlib Data Layer 的 `latest` 文档改为固定代码行；②Backtrader 的 `backtrader/resampler.py` 路径不存在，实际文件是 `backtrader/resamplerfilter.py`，且周 K 不使用 `rightedge` 生成周末时间戳。勘误均在下文标明。

## 读法

每题按「原题 → 外部做法（固定出处）→ 本地现状（固定 SHA＋行号）→ 取舍 → 未验证」写。`可能已计费` 指请求已经离开本进程、上游可能已经记账；官方未说明失败调用是否计次时一律按「可能」处理。`硬停` 指写入 HALT、当日不再自动重取；`停当日` 指本轮不再发、次日或暂停窗口后再按既有队列判断；`有限重试` 必须经 0059 的「父页＋代码」登记位，且有次数上限。

**gap.md 逐项对照**

| gap.md 缺口 | 本文落点 |
|---|---|
| Q1 本地「整组停」调用链／设计 vs 附带行为 | §1.2 |
| Q1 计费／硬停矩阵（每类：计费、重取、硬停、账本） | §1.3、§1.4 |
| Q1 对照 `realtime_close.py` 已回答失败 vs 无应答规则 | §1.2 |
| Q2 谁定时生产因子 | §2.1、§2.2 |
| Q2 缺失替代与披露字段／页面／策略拒绝 | §2.3、§2.4 |
| Q2 `latest` 文档换固定代码 | §2.1 |
| Q3 `draft→simulating→published` 精确映射 | §3.2 |
| Q3 模拟由谁、经什么确认启动 | §3.2、§3.3 |
| Q3 PaperAccount 等价物与本地载体 | §3.4 |
| Q4 固定 Backtrader 源码与可复算例 | §4.1、§4.3 |
| Q4 节假日／停牌边界用例 | §4.2 |
| Q4 右边界表述修正 | §4.1、§4.2 |
| Q4 先日复权再聚合的反例 | §4.3 |
| Q5 外部 stale／close 机制 | §5.1 |
| Q5 本项目期限、责任人、关闭／reopen／豁免 | §5.2、§5.3 |
| Q5 与 P1「开 PR 即 ready」联动、指标 | §5.2 |

---

## Q1 单页／单标的失败时，成熟采集器怎么只重取失败项并多轮收敛？我们为什么是整组停？哪些失败必须整日硬停（不确定是否已计费）？

### 1.1 外部做法：Qlib 的有界失败集合重取

固定出处：[`scripts/data_collector/base.py@8a165037`](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/scripts/data_collector/base.py)。

- `BaseCollector.__init__` 的 `max_collector_count=2` 是默认轮次上限（`:39`）；`check_data_length` 用于判断单标的数据长度是否足够（`:41,63`）。
- `_collector()` 对传入列表并发执行 `_simple_collector`，只把返回值不等于 `NORMAL_FLAG` 的 symbol 收进 `error_symbol`；长度不足的 symbol 进 `mini_symbol_map`（`:186-198`）。
- `collector_data()` 按 `range(max_collector_count)` 循环，每轮只把上一轮的 `error_symbol` 作为下一轮输入；正常标的不再重取；轮次用尽后只 warning，不抛停整批（`:200-216`）。

**结论**：成熟做法把「失败／不足」当成一个有界重取集合：只重失败项、轮次固定、正常项不重发、单点失败不阻断其余。它没有回答「上游是否计费」，计费判断必须另找供应商文档。

### 1.2 本地现状：为什么现在会整组停

本地入口在 [`src/backend/app/ingest/daily_bars.py:747-957`](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/5ac84ce0c84f26549c67e63c3edcad84d9f2b03b/src/backend/app/ingest/daily_bars.py#L747-L957)：

1. 外层按 `codes` 循环，内层按该标的的 `planned[code]` 页循环（`:747-769`）。
2. 每页 `send(code,start,end)` 后先用 `response_signal()` 归类；不是 `OK` 就抛 `ResponseStopError`（`:777-781`）。
3. `ResponseStopError.hard` 只把 `UNKNOWN_RESPONSE / INVALID / NOT_ENTITLED / CLIENT_ERROR / SERVER_ERROR` 列为硬类（`:270-286`）；`IP_LIMITED / RATE_LIMITED / QUOTA / DATA_MISSING / SUSPECTED_LIMIT` 不是硬类。
4. 硬类或 `WireNetworkError` 会把 `batch_halted=True`（`:823-834`）；内层 `break` 后，外层在 `:951-957` 看到 `response_stop` 就 `break` 整个代码循环；若 `batch_halted` 还会 `persist_halt()` 写 HALT，并把剩余代码标成 `daily_bars_upstream_halted`。
5. 软类（如 503 频率、429/103、101 额度）同样会因 `response_stop` 在 `:951-953` 跳出整个批次——**这不是单页隔离，而是当前「端点级单活＋避免继续烧配额」的设计**。软类不写 HALT，次日或暂停窗口后可按既有队列再试；硬类写 HALT，不自动续跑。
6. 已在 `:729-739` 检查 HALT/STOP；存在时直接 skip，不发请求。

同仓现行实时收盘规则可作对照：[`src/backend/app/marketdata/realtime_close.py:241-294`](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/5ac84ce0c84f26549c67e63c3edcad84d9f2b03b/src/backend/app/marketdata/realtime_close.py#L241-L294) 明确区分「上游已回答的失败当天对所有 owner 结束」与「无应答失败按当日上限计数」；同一端点一把 `pg_try_advisory_xact_lock`，一个查询一行判定 `unresolved / cooling / same_slot_consumed / close_consumed / answered_failed`。这条规则和日 K 的硬停口径应保持一致，不能在日 K 侧把「已回答失败」当成可无限重试。

**本地「整组停」的定性**：硬类是设计（不确定投递／不确定计费，必须停）；软类也停整批是更保守的现状（端点级单活），不是单页隔离。要改成 Qlib 式的「只重失败页」，必须先把「哪些失败确定不计费／可安全重取」写成矩阵，并接入 0059 登记位，不能直接照搬 Qlib 的 2 轮。

### 1.3 硬停矩阵（按当前代码与官方文档口径）

| 类别 | 可能已计费 | 允许重取 | 当日处理 | 账本如何登记 |
|---|---|---|---|---|
| 出网前被拒（preflight／租约／wire deadline） | 否，未发出 | 允许，按原队列下一轮再判断 | 不硬停 | 只有 pre-send 证据；不作为已发调用 |
| 已出网但无 HTTP 应答（连接重置／超时） | **可能**（请求可能已到上游） | 仅 0059 A 类：单日页、一次定向重取，须人工登记 | **硬停＋HALT**，不自动续跑 | `ingest_request_log.status=failed`＋`network_result=uncertain_network_result`；outbox failed/halted；`daily_bars_retry_registry`（`retry_class=uncertain_network_result`）；HALT 文件 |
| HTTP 200＋业务码 101（当日额度用完） | 可能（官方按请求次数限额） | 不重取，额度已尽 | 停当日，次日自动恢复；不写 HALT | `mairui_code=101`；`status=failed`；`_persist_pause(QUOTA)` |
| HTTP 429／103（同证书 60 秒多 IP） | 可能（官方未说失败不计次） | 不自动重取 | 停本轮，按 `ip_limited_pause_s` 暂停；不写 HALT | `http_status=429`／`mairui_code=103`；`_persist_pause(IP_LIMITED)` |
| HTTP 503 频率类 | 可能（官方未说失败不计次） | 不自动重取 | 停本轮，按 pause 后再由队列判断；不写 HALT | `http_status=503`；`classification=rate_limited`；`_persist_pause(RATE_LIMITED)` |
| HTTP 503 数据缺失类 | 可能（已回答 200/503 都可能计次） | 不自动重取 | 记缺口，停本轮；不写 HALT | `classification=data_missing`；`missing_reason=data_missing` |
| 其他 5xx | **可能**（服务端可能已处理） | 不允许自动重取 | **硬停＋HALT** | `classification=server_error`；HALT；outbox failed/halted |
| 4xx／102／403（证书无效／未开通／其他客户端错误） | **可能** | 不允许 | **硬停＋HALT**；102 同时把证书置 invalid | `http_status`／`mairui_code=102`；HALT；licence 状态事件 |
| HTTP 200 但内容坏／无法识别／字段缺失 | **可能**（已应答） | 不允许自动重取 | **硬停＋HALT** | `classification=unknown_response` 或 `client_error`；HALT；`pipeline_runs.stats.response` 留 http_status/classification |
| HTTP 200 结构有效且可结算的空 200（`settled_empty`） | 可能（按请求次数） | 仅 0059 B 类：`settled_empty`＋`later_close` 证据，一次定向重取 | 不硬停；记 missing，继续其他代码 | pipeline/outbox 记 `partial`/`failed`；`target_results` 记 missing_reason；`daily_bars_retry_registry`（`retry_class=settled_empty`、`evidence=later_close`） |
| 单标的不足／上市前日期 | 可能 | 不重取 | 记 missing／pre-listing，继续其他代码 | `issues=daily_bars_missing:<code>`；pre-listing 在 complete 证据下清除 |
| 重试登记已存在且未终止 | 不发送，故不计费 | 不允许 | 直接拒绝 | `daily_bars_multiday_retry_already_registered`／`retry_registry_mismatch`；0059 复合主键 |
| HALT／STOP 已存在 | 不发送，故不计费 | 不允许 | skip | 读 HALT/STOP；`daily_bars_upstream_halted` |

依据：`daily_bars.py:270-286,747-957`；`src/backend/app/db/tables/ops.py:12-36`；`src/backend/app/ingest/egress.py:913-926,941-978,1005-1015`；`src/backend/app/db/tables/daily_bars.py:120-149`；`src/backend/migrations/versions/0059_daily_bars_retry_registry.py:17-62`；`src/backend/app/ingest/daily_bars_multiday.py:569-628,631-712`。

**0059 的边界**：A 类（不确定网络结果）只允许「单日页、一次发出过的重试」；B 类（空 200）必须能证明 `later_close`，否则不重取；其他失败（限流、业务错、列表被停）不能当父页。`retry_parent()` 的 docstring 明确「A page that is itself a retry, and every other failure ... proves nothing」（`daily_bars_multiday.py:573-579`）。因此「重试登记已存在」不是可重试状态，而是拒绝发送的依据。

### 1.4 麦蕊官方计费／限频依据（固定 URL＋访问日期）

访问日期均为 **2026-12-10**（丹佛时间）：

- [麦蕊「异常说明」](https://www.mairui.club/faq)：503 表示请求过于频繁／单 IP 多线程／多 IP 同证书；101 表示当日请求超过版本限制、次日自动恢复；102 表示证书无效；429/103 表示同一证书 60 秒滑动窗口内超过 2 个来源 IP。
- [麦蕊「证书获取／配额对比」](https://www.mairui.club/getlicence)：免费版每日 500 次；黄金版每日 10000 次；包月/包年/钻石在期限内不限次数；超限规则为「超过每日请求次数将停止服务，次日自动恢复」或「超过总请求次数停止服务」。页面按「请求次数」表述，未区分成功/失败。
- [麦蕊「接入方法」](https://www.mairui.club/linkmeans)：所有接口 HTTP GET／SDK 鉴权与限流规则一致；没有失败调用豁免条款。
- [麦蕊 IP 限制说明](https://www.mairui.club/help#licence-ip)：证书额度制，不绑 IP／域名；同一证书 60 秒内最多 2 个来源 IP，超出 429（103）。

**结论（计费判断）**：官方公开页只定义了「请求次数／每日额度／超限停止」，**没有写明失败调用是否扣次或计费**。因此除「未发出」外，一律按「可能已计费」处理：无应答（不确定是否到达）、5xx／4xx／坏 200 都必须硬停；429/103、503、101 虽原因明确，也不在当日反复重取。Qlib 只能证明「外部采集器怎么重试」，不能证明麦蕊是否计费；这条不能拿 Qlib 顶替。

### 1.5 对本项目的取舍

1. 保留 Qlib 的「有界失败集合」思想，但只用于已证明可安全重取的类别：pre-send、`data_missing`、`settled_empty`（且须 0059 B 类证据）。其余不照搬。
2. 硬停矩阵先写进 ROOT-1209 方案，再改代码；不要在没有计费证据时把「整组停」改成「页级无限重试」。
3. 软类（429/103/503/101）维持「停本轮＋暂停＋次日/窗口后再判断」，不写 HALT；硬类维持 HALT＋不自动续跑。
4. 任何重取都必须走 0059 的父页＋代码登记位，禁止旁路；同一码日最多一次已发出的重试。
5. 实时收盘的「已回答失败当天结束」「无应答按当日上限」口径应与日 K 统一，避免两套账。

### 1.6 未验证

- 麦蕊对 429/103、503、101 及无应答是否实际扣次／计费：官方公开页未说明，需供应商书面确认或账单对账；本文按「可能」保守处理。
- 软类也停整批是否会在真实上游造成过多「无谓停」；需用审计日志统计每类失败后同批其他代码的可取性。
- 0059 B 类 `later_close` 证据在真实交易日历下的覆盖率；A 类一次重试的成功率。

---

## Q2 复权因子在别人那里是哪一层的固定产物、谁定时生产？Qlib 在归一化阶段 `factor=adjclose/close` 与价格同批落库，缺 adjclose 时置 1；我们定「缺因子不以 1 补齐」，那缺失时的替代与披露怎么做？

### 2.1 外部做法：Qlib 的因子是归一化阶段的同批产物，不是独立定时任务

固定出处：[`scripts/data_collector/yahoo/collector.py@8a165037`](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/scripts/data_collector/yahoo/collector.py)。

- `YahooNormalize1d.adjusted_price()`：有 `adjclose` 时 `df["factor"] = df["adjclose"] / df["close"]` 并 `ffill`；没有 `adjclose` 时 `df["factor"] = 1`；价格乘 factor、成交量除 factor（`:455-473`）。
- `_manual_adj_data()` 再按首日 close 归一（`:491-500` 起）。
- `Run` 类把 `download_data`、`normalize_data_1d_extend`、`DumpDataUpdate.dump()` 串在同一次命令里（`:978-1001`）；入口是 `fire.Fire(Run)`（`:1016-1017`）。
- 另一条入口 `scripts/get_data.py` 也是 `fire.Fire(GetData)`（`:4-8`），`GetData.download_data()` 的 docstring 直接给 `python get_data.py download_data ...` 的手工命令（`qlib/tests/data.py:72-107`）。

**结论**：Qlib 没有内置「每天定时生产因子」的调度器；因子是**归一化阶段的固定产物**，与价格同批生成、同批落库。谁触发由外部命令／CI／用户决定；命令失败就没有该批归一化产物，不存在框架内自动补产。`缺 adjclose 置 1` 是 Qlib 的源端降级，不是「没有权息事件」的证明。

### 2.2 本地现状：因子由谁、何时生产

本地生产入口是 [`src/backend/app/cli/daily_adjustment.py:16-50`](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/5ac84ce0c84f26549c67e63c3edcad84d9f2b03b/src/backend/app/cli/daily_adjustment.py#L16-L50)：

- 必填 `--owner`、`--code`、`--start`、`--snapshot`；`--apply` 不写就拒绝（`:25-29`）；只接受 `NNNNNN.SH/SZ`（`:30-32`）。
- 读 gbbq 快照后调用 `produce_owned_close()`，最后打印 `adjustment_factor_registered` 或 `adjustment_no_active_event`（`:33-49`）。

生产逻辑在 [`src/backend/app/ingest/horizon_adjust_daily.py:77-126`](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/5ac84ce0c84f26549c67e63c3edcad84d9f2b03b/src/backend/app/ingest/horizon_adjust_daily.py#L77-L126)：

- 登记权息观察、锁权息、读取最新 complete observation，再派生因子版本（`:82-124`）。
- 必须在当日 17:30 北京时间之前完成登记/派生，否则 `registration_outside_cutoff`／`derivation_outside_cutoff`（`:84-86,94-95,125`）。
- 没有 active 事件时直接 `return None`（`:103-106`）——**当前不会为零事件股票写因子版本**，qfq 读口因此没有可用因子；这正是 S2「零事件放行」要解决的缺口。
- 派生版本写入 `app.horizon_input_versions`，`kind=adjust_factor`、`source=derived`，带 `snapshot_sha256`、依赖版本和 `issues`（`src/backend/app/features/horizon_adjust_factors.py:287-327`）。

**谁定时生产**：当前没有定时器。主机文档明确「PID 1 是 tini 加 pod-daemon，没有 systemd，也没有 cron 或 rc.local」（`deploy/host/README.md:9`）；仓库里也没有调用 `daily_adjustment` 的 cron/systemd 单元。实际是操作者（或人工触发的 CLI）在收盘后跑；S1 方案必须指定责任人、触发时点和失败后的补产方式，不能把「会算」当成「会定时生产」。

### 2.3 缺失时的替代与披露（本地可执行口径）

本地已明确「缺因子不以 1 补齐」：`features/pipeline.py:137-167` 的 `factor()` 没有可用观测就返回 `None`；`:197-219` 对缺 bar／缺因子的日期把 qfq 四价写 `None`，并追加 `daily_bar_missing:<date>`／`adjust_factor_missing:<date>`。契约也写明「缺因子时 qfq 价格全为 null，不会默认按 1 处理」（`docs/contracts/daily-bars-source.md:9`）。

读口字段：

- `/securities/{code}/bars` 的响应模型含 `adjust_as_of`、`data_status`、`data_as_of`、`gaps`；空响应是 `data_status=unavailable`、`data_as_of=null`、`gaps=[{key:"bars",reason:"no_source"}]`（`src/backend/app/marketdata/bars_read.py:149-163`）。
- owned 日线读口只服务 `freq=d` 且 `adjust=none`；其他（含 qfq、周 K）直接返回占位内容（`src/backend/app/marketdata/owned_daily_read.py:50-55`）。读成功时 `data_as_of=min(returned_stamps)`，`data_status=partial`（有 gap）／`fresh`（最新）／`stale`（非最新）（`:154-163`）。
- 因子读口 `read_adjustment_factors()` 返回 `FactorBundle(factors, dependency_ids, snapshot_sha256, coverage, gaps, as_of)`；每个请求日要么给 `date/value/available_at/version_id`，要么进 `gaps`，不会补 1（`src/backend/app/features/horizon_adjust_factors.py:406-473`）。

前端回落条件很窄：只有「日 K、qfq、`items` 为空、`data_status=unavailable`、且存在 `gaps` key=`bars` reason=`no_source`」才回落 `none`；HTTP 错误、`pending`、正常空窗都不回落（`src/frontend/src/api/marketQueries.ts:266-279`）；测试 `src/frontend/src/pages/pool-s3-8-bars-fallback.test.tsx:27-44` 固定了「只消费 none 窗口、不拼接两个价格口径」。这正好避免把「未知」当「无事件」；但回落后的 none 只是展示口径，不能反过来给策略当 qfq 因子。

策略拒绝条件：

- `features.pipeline.prepare` 对缺因子日的 qfq 特征给 `null` 并记 `adjust_factor_missing:<date>`；`f.amount` 仍可给未复权金额（`features/pipeline.py:197-224`）。
- 依赖 qfq 的策略卡/预检把 `*_qfq` 映射到 `qfq` 读源（`src/backend/app/strategy/cards/preflight.py:70-77`）；G6 历史校验在非 qfq 时直接记 `adjustment_not_qfq` 并拒绝（`src/backend/app/strategy/g6_history.py:116-118`）；跟踪在缺 qfq 价/因子时记 `qfq_prices_or_factors`（`src/backend/app/tracking/engine.py:260-266`）。

按读口拆开（当前实现）：

**A. 日报求值链（`features.pipeline` / `FactorBundle`，实际已接线）**

| 情形 | 求值链结果 | 策略 |
|---|---|---|
| 确实没有权息事件（S2 前） | 无合格 `adjust_factor` 版本，`read_adjustment_factors` 返回空 `factors`＋`adjust_factor_missing:<date>`；`produce_owned_close` 不写版本 | 需要 qfq 的特征为 `null`，拒绝正式结论 |
| 事件快照缺失／未知（不是「确无权息」） | 同上，不补 1 | 同上；不得用 1 或 none 冒充 qfq |
| 有事件但除权日前参考价缺失 | `produce_owned_close` 拒绝（`reference_bar_required`／`adjust_factor_missing:<ex_date>`），版本不产生 | 同上 |
| 因子版本覆盖不足／某日无合格观测 | `FactorBundle.gaps` 逐日列出；该日 qfq 为 `null` | 受影响日拒绝 qfq 特征 |
| 因子完整 | `prepare` 用 `raw(d)×A(d)/A(T)` 算 qfq 四价；`available_at`／`snapshot_sha256` 可核 | 可用 qfq；仍受数据时点/缺口检查 |

**B. `/securities/{code}/bars` 的 qfq 读口（当前实现：占位，未接线）**

| 情形 | 当前响应 | 前端／策略 |
|---|---|---|
| 任何 qfq 请求（当前） | owned reader 只接 `freq=d` 且 `adjust=none`；qfq 与周 K 直接返回 `PlaceholderBarsReader` 内容：`data_status=unavailable`、`data_as_of=null`、`gaps=[{key:"bars",reason:"no_source"}]`（`bars_read.py:149-163`、`owned_daily_read.py:50-55`） | 只有该精确空响应且 reason=`no_source` 时才回落 none；回落只消费 none 窗口，不拼接两个口径 |
| 未来接线后（方案，不是现状） | 若 qfq 接线，才可能返回 qfq 四价并带 `adjust_as_of`／`data_as_of`；需另立实现与验收 | 同上；策略仍按日报求值链的 `adjust_factor_missing` 拒绝 |

**结论**：「因子完整→qfq 四价」只属于 A（日报求值链）；当前 `/bars` 不会因为因子完整而返回 qfq，仍是占位 `unavailable`＋`no_source`。两套缺口状态不能混用：A 是逐日 `adjust_factor_missing`，B 是整段 `no_source`。

**何时可用 none**：只在展示层「qfq 确认无来源」时回落 raw none，并保持 `adjust=none` 的独立缓存/游标；策略端不得把 none 当 qfq。**何时保持 qfq 缺口**：没有合格 `adjust_factor` 版本、覆盖不足、事件可见时点未知、参考价缺失，或无法区分「零事件」与「快照缺失」时，一律保持 `adjust_factor_missing`，不补 1、不静默降级。

### 2.4 对本项目的取舍

1. 因子仍是「派生阶段的固定产物」：`ex_rights` 版本＋none 日线参考价→`produce_adjust_factors`→只追加版本；不在读口临时算，不建 `adj_factors` 新表。
2. Qlib 的 `factor=adjclose/close` 可作交叉校验，不作为 PIT 主来源；其「缺 adjclose 置 1」不采纳。
3. 生产调度必须显式化：指定收盘后触发人/任务、17:30 前完成、失败补产和审计；当前「手工 CLI＋无 cron」要写进方案缺口，不能默认有定时器。
4. 读口继续用 `data_status`／`gaps`／`data_as_of`／`adjust_as_of` 披露；qfq→none 回落只在展示层，策略端以 `adjust_factor_missing` 拒绝。
5. 零事件放行（S2）要区分「确无权息」与「快照缺失/未知」：前者可在有 complete coverage 证据时返回空事件集合；后者必须保持缺口。S2 未落地前，两者都按缺口处理。

### 2.5 未验证

- 真实零事件股票在 S2 落地前的分布；S2 的 complete coverage 证据能否覆盖所有停牌/退市/北交所情形。
- 生产调度的实际责任人/时点（当前无定时器）；17:30 截点对补产和跨日事件的影响。
- qfq 读口在真实 owned 数据上的缺口率；前端 none 回落是否会让用户误读为「已复权」。
- Qlib 的 `ffill` 因子与本地累计因子在除权日附近的数值差异；只作交叉校验，未做全量对账。

---

## Q3 策略从回测到模拟的生命周期和人工确认点：vn.py CTA「初始化→启动」两步、PaperAccount 独立模拟；我们 draft→simulating→（缺口）→published 的设计，模拟阶段由谁、经什么确认启动？

### 3.1 外部做法（沿用 #930 已核出处，不改写）

- vn.py CTA：`init_engine()`／`init_strategy()` 先初始化、恢复变量、订阅行情并置 `inited=True`；`start_strategy()` 未 `inited` 拒绝、`trading` 拒绝重复启动，执行 `on_start` 后置 `trading=True`；`stop_strategy()` 撤活动委托并同步；`remove_strategy()` 在 `trading` 时拒绝。固定提交 [`vnpy_ctastrategy@7a8768de`](https://github.com/vnpy/vnpy_ctastrategy/blob/7a8768de9784dda35a7b261a7ade1dbfbff50919/vnpy_ctastrategy/engine.py#L679-L735)。结论：初始化/校验与启动/交易严格分开，每步有状态守卫。
- vn.py PaperAccount：本地仿真模块，实盘行情、本地撮合、虚拟资金、不接真实资金；固定提交 [`vnpy_paperaccount@1167dec5`](https://github.com/vnpy/vnpy_paperaccount/blob/1167dec502331c3f4385972631de2e89dac80f71/README.md)。结论：模拟账户与实盘通道隔离。

### 3.2 本地精确状态映射

**策略版本 lifecycle**（不是实例 status）在 [`src/backend/app/strategy/reviews.py:401-486`](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/5ac84ce0c84f26549c67e63c3edcad84d9f2b03b/src/backend/app/strategy/reviews.py#L401-L486)：

| 转换 | 当前是否允许 | 条件／缺口 |
|---|---|---|
| `draft → simulating` | 允许 | 必须带 `review_id`；该 review 必须 `approved`、`target_strategy_version_id` 匹配、所有 G1–G7 为 `pass/warn`、`G7=pass` 且 `compliance_lint.human_review.origin=password_login`；否则 `PROMOTION_GATES_NOT_MET`（`:422-475`） |
| `simulating → published` | **不允许** | 代码显式拒绝：当前 MVP 没有 plan §2.5.13 的 `verified_live + simulation` 证据链，不能把 G7 批准等同于可发布；返回 G2/G6 `skipped`（`:476-484`） |
| 其他 → `retired` | 允许 | `previous` 不是 `retired`、且 `to=retired`（`:420-421,485-486`） |

**实例 status** 在 [`src/backend/app/strategy/instances/state.py:40-73,129-151`](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/5ac84ce0c84f26549c67e63c3edcad84d9f2b03b/src/backend/app/strategy/instances/state.py#L40-L151)：合法 `proposed→active`（confirm）、`active→paused`（pause）、`paused→active`（resume）、`proposed/active/paused→archived`；`confirm/resume` 要求版本 lifecycle ∈ `{published, observing}`（`:40,145-151`），`simulating` 不在普通用户可运行集合内。

**管理员模拟入口**：`creation.create()` 对 `simulating` 版本只允许 admin 建实例（`:181-189`），实例直接写 `status=active`、`origin=user`、`confirmed_at=now`（`:277-297`）；运行时 `runnable()` 对 `simulating` 只放行 `role=admin`（`src/backend/app/strategy/runtime.py:6-8`）。所以当前「模拟阶段由谁启动」的答案是：**admin 本人**，通过管理员 lifecycle API 把版本推到 `simulating`，再用受控入口建实例；没有第二个「模拟启动」人工确认，也没有独立 paper 账户。

**是否可委托**：当前**无委托机制，默认不可委托**——lifecycle 端点要求请求者本人是持有有效 `password_login` 管理员会话的 admin；数据模型没有代理人/委托记录字段，也没有「另一管理员代为启动」的入口。建议若将来允许委托，须由 owner admin 显式授权并记录委托人、被委托人、版本 SHA、原因、有效期，且被委托人仍须是 admin；未落地前一律按「不可委托」处理。

### 3.3 确认链、绑定与审计

- 内容绑定：`content_sha256()` 对卡字段、字段认知、引用、`config`、`params_schema`、规则片段、特征集版本、`kind`、`code_entry` 做规范化 JSON 哈希（`reviews.py:35-52`）；lifecycle 检查 review 的 `target_strategy_version_id`、`require_approved()`、`require_current()` 与当前内容 SHA（`:434-451`）。因此批准绑定的是**具体内容**，不是策略名。
- 人工证明：lifecycle 端点要求 admin、cookie 会话、CSRF、请求内密码再认证；`human_admin()` 拒绝 `Authorization` 头并记录 `promotion.human_session_required`（`src/backend/app/api/v1/promotions.py:56-72`）；`lifecycle()` 用 `transaction(..., body.password, ...)` 包住状态变更（`:214-247`）。
- 审计：版本行更新 `lifecycle_changed_by/lifecycle_changed_at`，插入 `strategy_lifecycle_events`（from/to/reason/trigger=admin/actor/at），再写 `audit(action="strategy.lifecycle")`，含 `review_id`、`reason`、`source_ip_coarse`（`reviews.py:487-519`）。实例侧写 `strategy_instance_events`，含 `from_status/to_status/note/actor`（`src/backend/app/strategy/instances/service.py:102-130`）。
- 读回：实例详情返回 `status/origin/lifecycle/confirmed_at/...`（`src/backend/app/api/v1/instances.py:39-109`），可用于确认入口后的证据回读。

### 3.4 本项目是否已有 PaperAccount 等价物

没有。本地 `tracking` 是「建议结果跟踪」：按 qfq 价格算 T+1/5/20 收益、回撤、方向是否正确（`src/backend/app/tracking/engine.py:1-20,86-118`；`tracking/models.py:14-51`），不是下单/撮合。`cost_applied` 默认 `false`，没有模拟成交、费用、滑点、停牌撮合或模拟持仓表（`tracking/models.py:35-36`）。`plans/generation.py:178-235` 有佣金/滑点参数，但那是交易计划生成，不是 paper 账户成交。真实账户/成交/持仓表承载的是导入的真实数据，不能当模拟账户用。

**因此**：vn.py PaperAccount 只能证明「模拟应与实盘隔离」；本项目没有等价载体。若要「模拟阶段」可验收，需要单独定义模拟运行记录（策略版本、配置摘要、行情时点、信号、假设成交/费用/停牌处理、读回证据），不能拿 `tracking` 或真实账户顶替。

### 3.5 对本项目取舍

1. 保留 vn.py 的两阶段：先初始化/校验（配置、依赖、可见时点、许可/回执、G1–G7），再启动；未初始化不得启动。
2. 版本状态按现码：`draft → simulating` 需 G7＋密码再认证；`simulating → published` 在 G2/G6 证据链落地前保持拒绝，不能把「G7 过」当「可发布」。
3. 模拟启动明确为 admin 的受控动作：lifecycle API＋建实例；记录 actor、review_id、内容 SHA、时间、IP 粗粒度；普通用户只能运行 published/observing。
4. 新增模拟运行记录（若产品需要）应独立于 tracking 和真实账户；明确谁发起、谁批准、确认绑定的版本/配置摘要、日志与读回。委托机制当前未实现，按「不可委托」处理；若将来开放，先补 owner admin 授权记录与被委托人约束。
5. 实盘启用仍须用户本人批准；模拟启动规则不能替代实盘批准。

### 3.6 未验证

- 管理端 lifecycle 是否有前端入口；当前只核到 API（`promotions.py` 的 admin 路由，`include_in_schema=False`），未核 UI。
- G2/G6 证据链的实现进度；`simulating → published` 的最终门禁由哪张单落地。
- 模拟实例在 `simulating` 下是否真的产生信号、是否被既有初选/跟踪消费；需按实际代码复核。
- 模拟成交/费用/停牌/持仓载体的产品口径；本文只证明当前没有，不提出具体表结构。

---

## Q4 周K 由日K 聚合的边界与复权顺序（Backtrader `resampledata` 的 bar2edge/rightedge），节假日周、停牌日怎么处理？

### 4.1 固定源码与勘误

固定提交：[`mementum/backtrader@b853d7c90b6721476eb5a5ea3135224e33db1f14`](https://github.com/mementum/backtrader/tree/b853d7c90b6721476eb5a5ea3135224e33db1f14)。

**勘误**：该提交下不存在 `backtrader/resampler.py`；实际重采样实现在 [`backtrader/resamplerfilter.py`](https://github.com/mementum/backtrader/blob/b853d7c90b6721476eb5a5ea3135224e33db1f14/backtrader/resamplerfilter.py)。#930 的路径需按此更正。

关键行为：

- 默认参数：`bar2edge=True`、`adjbartime=True`、`rightedge=True`、`boundoff=0`（`resamplerfilter.py:96-109`）。
- `subweeks = timeframe < Weeks`；`doadjusttime = bar2edge and adjbartime and subweeks`（`:112-122`）。**周 K 的 `timeframe == Weeks`，`subweeks=False`，所以周 K 不做时间边界调整**。
- 周 K 滚动：无交易日历时按 ISO 周比较（`isocalendar()`），有日历时用 `data._calendar.last_weekday(...)`（`:217-227`）。
- OHLCV 聚合：`high=max`、`low=min`、`close=最后一条`、`volume+=`、`open=第一条`（`backtrader/dataseries.py:187-211`）。
- `_adjusttime()` 只在 `doadjusttime` 为真（`subweeks`，即 `timeframe < Weeks`）时调用；其内部实现的是分钟/秒/微秒/日分支；周 K 不调用它（`:362-432`，调用条件 `doadjusttime` 在 `:549-550`）。
- `last()` 只在内部 bar 已打开时输出；没有任何输入 bar 时不会凭空造一根（`:478-493`）。

**结论（纠正 #930 的表述）**：Backtrader 周 K 的 bar 时间取**最后一条输入日线的 datetime**（通常是该周最后一个交易日），不是「右边界（周末交易日）」；`rightedge` 只对 intraday/日级边界有意义，不能用来暗示虚构一个周末交易日。周 K 的边界由「新一周是否开始」判定，聚合的是实际送进来的日线；没有送进来的交易日不会被零填充。

### 4.2 边界用例

| 用例 | Backtrader 行为（按固定源码） | 本项目建议 |
|---|---|---|
| 普通完整周（周一至周五都交易） | 5 根日线合成 1 根周线；开=周一开、高=周内最高、低=周内最低、收=周五收、量求和（固定 `_Bar` 不含成交额字段）；时间=周五的 datetime | 同左；时间标签用最后交易日 15:00 北京时间；量额按本项目口径求和并在响应中标注（不是 Backtrader 的 rightedge） |
| 节日短周（如周一至周四交易、周五休市） | 4 根日线合成；最后一条是周四；不会补周五 | 同左；时间=周四；不生成周五空 bar |
| 整周无交易（如国庆整周） | 没有任何输入 bar，`last()` 不输出；没有「零 OHLC 周线」 | 读口返回无 item＋显式 gap（如 `no_session`），不返回 0/0/0/0 |
| 周内部分交易日停牌 | 只聚合实际送进来的日线；停牌日不参与 high/low/volume；若停牌日仍送 NaN 行，需在数据层先剔除 | 用 `is_suspended`／缺行剔除；开=首个可交易日开、收=最后可交易日收；不零填充 |
| 整周停牌 | 没有有效输入 bar，不输出 | 无 item＋gap `suspended`；不生成零量周线 |
| 跨除权日周 | Backtrader 只做 OHLCV 聚合，不懂复权；若输入是 raw，则周线会出现除权跳空 | **先日线复权，再聚合**；用 A(d)/A(T) 把每日四价换成同一 qfq 口径后再算周 OHLC |
| 跨年周 | 无日历时按 ISO 周；有日历时按交易日历最后交易日 | 用交易所日历，不用 ISO 周；跨年周按实际交易日归属 |

### 4.3 复权顺序的数学反例

设除权前一日收盘为 P；次日 1:2 送股，除权参考价为 P/2；再下一日仍为 P/2。

- **先聚合 raw 再复权**：周 raw close=P/2，相对上周 P 得到 -50% 的假跌幅；事后再乘一个因子也无法同时修正周内开高低收（因为周内价格已经是不同股本口径的混合）。
- **先日线复权再聚合**：以除权后为锚 A(T)=1，除权前 A(d)=0.5；复权后两日 close 都是 P/2，周收益 0%。开高低也按同一 A(d)/A(T) 换算后再取 max/min，跨除权周不会出现假跳空。

本地公式正是 `raw(d) × A(d) / A(T)`（`src/backend/app/features/pipeline.py:160-167,206-219`），因此周 K 必须复用同一公式逐日换算后再聚合；不能先聚合 raw 再乘一个周因子。成交量/成交额是否复权要单独定：价格复权、量额通常保持原始口径；本项目应在读口标明，避免把量额也按价格因子缩放。

### 4.4 本地现状与建议

本地 `/bars` 接受 `freq=w`（`src/backend/app/marketdata/bars_read.py:112-117`），但 owned 读口只实现 `freq=d` 与 `freq=1m`，其他频率直接返回占位内容（`src/backend/app/marketdata/owned_daily_read.py:50-55`）。也就是说**周 K 聚合尚未落地**，本文只给实现口径：

1. 从 `daily_bars` 取 `adj_type=none` 的最终日线，按交易日历分周；周界用交易所日历，不用自然周/ISO 周。
2. 先按 `A(d)/A(T)` 把每日四价换成 qfq，再取周开/高/低/收；量额按原始口径求和并在响应中标注。
3. 周时间标签取该周最后交易日 15:00 北京时间；不造周末时间戳。
4. 整周无交易/整周停牌返回无 item＋gap，不返回零 OHLC；部分停牌剔除停牌日，不零填充。
5. 缺因子日保持 qfq 缺口；不得用 none 或 1 补齐后聚合。

### 4.5 未验证

- 交易所日历对节假日前短周、调休周的实际周边界；需用真实日历跑边界用例。
- 停牌日在源数据中是否仍有行、`is_suspended` 与缺行的组合；需按实际采集结果核。
- 量额在 qfq 周 K 的展示口径（原始量额 vs 复权量额）；本文建议原始量额，未获产品确认。
- Backtrader 在有自定义交易日历时的 `last_weekday` 具体实现；本文只按固定源码的默认无日历路径与调用条件判断。

---

## Q5 修复停在草稿 PR 的管理办法：成熟开源项目怎么处理长期草稿（自动标陈旧、限期关闭或并入）？

### 5.1 外部做法

**自动化能力：actions/stale**（固定提交 [`6238f13463b150810b59a13e67ef5ebee7d09418`](https://github.com/actions/stale/tree/6238f13463b150810b59a13e67ef5ebee7d09418)）：

- README：默认在 60 天无活动后加 `Stale` 标签并评论；再 7 天无活动关闭；有更新/评论则移除标签并重新计时（`README.md:17-23`）。
- `action.yml`：`days-before-stale` 默认 60、`days-before-close` 默认 7（`:21-34`）；`remove-stale-when-updated` 默认 true（`:119-122`）；`exempt-draft-pr` 默认 **false**，即草稿 PR 默认也会被标陈旧（`:175-178`）；`delete-branch` 默认 false，关闭后不自动删分支（`:143-145`）。
- 该 action 有状态、受 `operations-per-run` 限制（默认 30）；它不是「项目政策」，只证明自动化能力。

**人工政策：Kubernetes**（固定提交 [`kubernetes/community@6b3f7ddfede879bf12abbf58bd4d1fdaf31e7bf6`](https://github.com/kubernetes/community/blob/6b3f7ddfede879bf12abbf58bd4d1fdaf31e7bf6/contributors/guide/pull-requests.md#L110-L118)）：

- 「Pull requests older than 90 days will be closed.」
- 例外：有活跃 review 评论，或正在等待其他依赖 PR。
- 理由：控制 in-flight 数量、避免旧 PR 难以 rebase、鼓励流动；关闭的 PR 容易重建，损失小（同段）。
- 这是人工贡献指南里的实际政策，不是 bot 配置；它证明成熟项目会用「固定期限＋例外」治理，而不是无限期挂着。

### 5.2 本项目建议口径（具体期限与责任人）

角色：作者（提交人）、评审（非作者）、组长（ai.5）。期限按「最后一次实质提交或作者实质评论」起算，**不按 draft↔ready 状态切换、bot 评论、标签变更重置**。

| 阶段 | 作者 | 评审 | 组长 | 到期动作 |
|---|---|---|---|---|
| draft | 有任何 review/CI 反馈后 3 个工作日内更新、说明或转 ready；不能继续就写 handoff 并标 `hold` | 不强制审；作者请求方向时 3 个工作日内给结论 | 每周一巡检 | D+14 无实质更新 → 标 `stale`；D+21 仍无 → 关闭或拆分并入 |
| ready | 同 draft 的 3 个工作日；CI 红/评审意见当轮处理 | 2 个工作日内给 approve/request changes；与 CI 并行 | 当轮核 CI＋评审，满足条件即合 | D+7 无实质更新 → `stale`；D+10 仍无 → 关闭或拆分 |
| 例外 | — | — | 可标 `hold`，写明 owner／原因／到期日 | 红线和待用户批准、外部依赖、活跃 review 可豁免；每次最多续 7 天，续期由组长批 |

**关闭规则**：

1. 关闭前先看分支是否含未合入提交、是否被其他 PR/issue 依赖、是否有 `hold`；作者确认没有未合入工作。含未合入工作的，优先拆出可合部分或转 draft＋`hold`，不直接关。
2. 关闭时保留分支，不自动删除；评论写明关闭原因、最后 SHA、恢复路径（reopen/新 PR）。
3. 关闭不保留原批准：批准绑定内容 SHA，关闭后原 review 失效；reopen 或新 PR 必须重新评审。若内容未变且 7 天内恢复，组长可复用原 review 结论，但仍要核对 SHA。
4. reopen 重新起算 14/21 或 7/10，不能把旧 PR 的年龄洗掉；必须在 PR 里链接旧 PR 说明「重开」，并记录旧关闭原因。
5. 不允许用「draft↔ready 切换」或「bot 评论/标签」重置年龄；只认作者的实质提交/评论。

**防误关**：`hold` 标签必须带 owner＋原因＋到期日；到期前组长复核一次；含红线待批的 PR 不自动关，只在 `hold` 到期后报 DECIDE。关闭前导出 patch／记录分支名，确保可恢复。

**与 P1「开 PR 即 ready」联动**：

- ready 是默认队列：开 PR 就 ready，CI 与评审并行，绿＋评审过当轮合；draft 只用于明确「还没准备好」的例外，不是停车场。
- 指标同时看 `draft_age` 与 `ready_age`：draft 转化不能洗年龄；统计 stale→close、reopen 率、review 等待时长、CI 等待时长。
- 每周 BOARD 记一行：本周 stale／closed／reopened 数量，以及是否有用状态切换逃避治理。

### 5.3 对本项目的取舍

1. 采用「14/21 draft、7/10 ready」而不是 GitHub 默认 60/7：本组 P1 要求当轮合，60 天太长；但 14 天给草稿留出跨单等待空间。
2. 自动化只做提醒/打标，关闭由组长执行；关闭前人工核未合入工作，避免误关。
3. 草稿 PR 也要有 owner 和下一动作；没有 owner 的 draft 在 D+14 直接进 stale。
4. 关闭保留分支、批准失效、reopen 重新计时；不允许用状态转换逃避账龄。
5. 这套是建议口径，需组长/编排者批准后写进 BOARD/规矩；未批准前不据此自动关任何人的 PR。

### 5.4 未验证

- 本组实际评审吞吐能否支撑「ready 2 个工作日」；若不能，需调整而不是让规则空转。
- GitHub 仓库是否启用 actions/stale、是否有权限加标签；本文只核 action 能力与 Kubernetes 政策。
- 「关闭后 7 天内可复用原 review」的合规性；若红线要求每次重审，则取消该放宽。
- 长期 draft 中「等待外部依赖」的判定标准；需组长按单裁。

---

## 未找到与未验证汇总

- **原题已找到**：`origin/orch/tmux-direction@7ed39160:63-69`，5 题原文齐全；#930 的「原题找不到」结论作废。本文按原题顺序重排。
- **勘误**：①Qlib Data Layer `latest` 文档改为固定代码行（`collector.py:455-473`）；②Backtrader 实际文件是 `resamplerfilter.py`，且周 K 不使用 `rightedge` 生成周末时间戳；③Q3/Q4 顺序已按原题恢复。
- **未找到**：麦蕊官方公开页没有「失败调用是否扣次/计费」的明确条款；按不确定处理。
- **未验证**：麦蕊失败计费；Qlib 轮次/间隔对本项目 G1 的可接受值；本地因子生产责任人/时点；S2 零事件证据；qfq 读口真实缺口率；vn.py 两阶段与本项目 status 的最终映射；模拟账户/成交/费用/停牌载体；Backtrader 自定义日历的周界；本组 PR 治理吞吐。
- 本文只做调研与口径建议，不改代码、不改运行树、不调麦蕊；取舍以 ROOT-1209 方案和组长/编排者裁定为准。
