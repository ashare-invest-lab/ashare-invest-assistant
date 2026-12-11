# ROOT-1209 外部调研 5 问（按原题顺序补答）

- 2026-12-10 MST｜ai.3（DeepSeek）｜EXTERN-STUDY-FILL-1210
- 2026-12-11 06:23 MST｜ai.7（Gemini）｜EXTERN-STUDY-LAST5-1211（在 `origin/main@df40400a` 基线上对 §1.6、§2.5、§3.6、§4.5、§5.4 及末节「未找到与未验证汇总」完成实证补课回填；正文原 `5ac84ce0` 行号锚点保留不变，新增实证均显式标明 `@df40400a` 或固定外部提交）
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

### 1.6 未验证项实证补课回填（2026-12-11 `EXTERN-STUDY-LAST5-1211`）

- **【契约已闭合／实现在途】本项目 G1 有界重试轮次、分窗与单页隔离（`R1` 工程契约 v2 已定稿，`PR #947` 实现与门禁验收在途，尚未合入 `main@df40400a`）**：
  1. **硬顶轮次与双账本锁死（`R1` 契约 v2 设计）**：核定 `MAX_CODE_DAY_CALLS = 3`（含 `17:15` 例行首采在内，每码每日全路径最多 `3` 次请求、即最多 `2` 次自动复采），要求同时校验 `app.daily_bars_outbox` 覆盖意图数与 `ops.ingest_request_log` 同码日非 `dropped` 流水数 `< 3`，从机制上封堵第 `4` 次调用。
  2. **四时段分窗与优先级（`R1` 契约 v2 设计）**：`17:15` 例行首采（`P1`）→ **`17:19:00–17:20:30` 个人池 B1 专属复采槽**（`P1`，`wire_deadline = 17:20:30` 过点只停新发、不断在途，约定通过 `routine_close_pending` 纳入 `b1_retry` 与 `single_egress` 租约实获双条件同在途 `S2-C2` `17:21–17:28:30` 窗串行交接）→ `17:45` `listed_close`（`P2`）→ `19:00–22:45` 自动 `gapfill`（`P2`，晚补落库后经持久 PG `tb76.intent.*` 对账链触发日报追加新 `revision`）。
  3. **B1 防停牌空耗条件与 3 个指定样本码日晚间补采实证**：契约解除旧 `_later_close` 要求快照晚于 `17:15` 的时序死锁，改用当日 `15:00+` 同证 `quotes_snapshot` 正成交量价（`price>0, volume>0, amount>0`）排除真停牌股（真停牌自动复采 `0` 次）。`2026-12-11` 晚间对 `12-10`/`12-11` 已识别的 `3` 个指定 B1 空返样本码日执行 `#921` 单次受控补采（`DAILY-MISS-R1-0-BACKFILL-1211`），**3 次调用均获 `HTTP 200`、各新增入库 `1` 行、追调 `0` 次**——该结果仅实证这 `3` 个样本码日的早段空返并非永久无源且晚间已出数，不外推为普遍晚间恢复率，亦不代表所有 `17:15` 空返均属同一上游成因。
  4. **单页网络未决隔离 vs 软/硬类整组停（`R1` 契约 v2 设计，在途 `PR #947` 验收中）**：针对 `12-10` 单页网络未决连坐停 `404` 页、`12-11` 连坐停 `334` 页的实库现场，契约规定 `17:45` `listed_close` 对经 `exact_unknown_wire` 验真的单页 A 类 `daily_bars_network` 改为页级隔离（`isolated_network`），保留原 `failed` 记录不自动重发而允许同组其余未发页继续推进；`429/103/101/503/HALT` 等全局限流或硬停信号仍严格维持整组即停。
- **【外部商业非公开条款→已固化防御边界】麦蕊失败计费细则**：麦蕊官方公开页未承诺 `429/103/503/101` 或无应答失败免计次（属供应商内部商业计费规则）；本项目不依赖口头假设，已固化 **A 类 `uncertain_network_result` 自动重发恒为 `0` 次、仅走 `#921` `--retry-failed-page` 逐码人工审批防重扣** 的永久安全边界。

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

### 2.5 未验证项实证补课回填（2026-12-11 `EXTERN-STUDY-LAST5-1211`）

- **【已合入与在途分层核清】生产调度责任人、守护载体与 `17:30` 截点契约**：
  1. **双轨架构与当前落地状态**：本地 `S1`（`PR #929/#936`，已合入 `main`）由宿主机 WSL `ys0210` 用户级 `tmux -L aia-s2-tdx` 守护进程 `s2-tdx-client-schedule.sh --watch`（独占 `watcher.lock`，定时默认关闭）向只读卷投递旁证回执；主生产链 **`S2` 麦蕊同源双证复权**中，总方案 `#932`（v4.1）、补篇 `#942`（v3.1）与 **`S2-C1`（`PR #944`，零事件双证内核与发布资格闸门）已合入 `origin/main@df40400a`**，而 **`S2-C2`（`PR #946`，批量收盘生产者）与 `S2-C3`（日报八条合法原因串分类与前端展示修整）尚处于在途实现/返修阶段**。
  2. **精确生产时窗与跨日事件隔离契约（`#932/#942` + `R1` 串行裁定，`S2-C2 #946` 在途对齐中）**：`S2-C2` 收盘生产窗按串行契约定于开市日 **`17:21:00–17:28:30`**（`wire_deadline = 17:28:30`，预留 90 秒排空缓冲），严守 **`17:30` `decision_cutoff` 与 `eval_cutoff`**；提交前二次复核时钟，越过 `17:30` 的迟到提交无发布资格、不进入当日快照冻结候选；发生权息撤回的北京交易日当日禁止转为零事件（`zero_event_after_retraction`），次一开市日方可重新判定。
- **【C1 已合入／C3 返修在途】`S2` 零事件双证结构、覆盖边界与三样本真调实证**：
  1. **零事件双证版本字段与 `S2-C3` 分类返修实况**：已合入 `main` 的 `S2-C1`（`#944`）强制要求「同证 `jnfh` 分红送转包窗内零活跃事件」＋「同证 `d/b` 后复权日线与 `d/n` 未复权日线在校验窗内逐开市日 `100%` 配齐且首边及首末累计价格对账误差 `<= 0.01` 元」双证同时成立，才调用 `src/backend/app/features/horizon_adjust_factors.py:362-383`（`register_version` / `_store`）写出全 `"1"` 的 **`kind='adjust_factor', source='derived'`** 派生因子版本（麦蕊为上游证据来源与 `per_licence` 许可绑定口径，派生版本行自身 `source` 固定为 `'derived'`；且仅日报显式开启可读，默认 `read_adjustment_factors` 与 `formal_rerun_gate` 仍守原闸门）。在途 **`S2-C3`** 目标是将缺口映射到八条合法原因串（`adjust_held`、`adjust_no_bars`、`adjust_licence_unbound`、`adjust_board_missing`、`adjust_calendar_incomplete`、`adjust_reader_refused`、`adjust_proof_missing`、`adjust_not_run`）并在前端 `DailyDimensions.tsx` 去除 `adjust_*` 的「（无数据源）」后缀；**当前 `S2-C3` 正处于返修状态**——因其旧固定实现 `reports/adjustment_gaps.py:128-146` 对未显式枚举原因统一回退 `adjust_not_run`，现正返修将 `10` 个 C2 证明类拒因正确归入 `adjust_proof_missing` 并修正 `adjust_not_run`「当日没有跑」与「已跑但未过证」冲突的文案，尚未合入闭环。
  2. **三样本受控采证实测（`DAILY-ADJ-S2-T-MAIRUI-1210`）**：`SAMPLE_DIV`（`jnfh`）返回 `17` 行（跨 `2009–2026`）、`SAMPLE_EX`（`d/b`）单次返回 `1,926` 行（跨 `2019–2026`，排除 `200/500/1000` 行分页截断，开高低收及 `pc` 均为 `1–2` 位小数，支撑 `0.01` 元默认对账容差）、`SAMPLE_ZERO`（`jnfh`）返回 `3` 行（`2023–2026`，尚未观测到严格 `200 []` 空数组且尚无全量历史覆盖下界依据，故 `JNFH_VERIFIED_FLOOR_DATE` 保持 `None` fail-closed、`S2-T` 定时默认关闭）。
- **【待后续专项】`/bars?adjust=qfq` K 线接口接线与离线横评**：个股 K 线接口 `/api/v1/securities/{code}/bars?adjust=qfq` 现仍为占位回落 `none`（未接 `FactorBundle`），前端 `none` 回落仅作未复权展示且已隔离缓存；与 Qlib `ffill` 因子的全市场离线对账留作非阻塞交叉研究。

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

### 3.6 未验证项实证补课回填（2026-12-11 `EXTERN-STUDY-LAST5-1211`，基线 `@df40400a`）

- **【已闭合】管理端 `lifecycle` 前端入口实查**：前端**已实现完整管理端晋升与生命周期页面** `src/frontend/src/pages/admin/AdminStrategyGatesPage.tsx:8,48,94`，直接调用 `src/frontend/src/api/promotionQueries.ts:7-29` 的 `usePromotions`、`useApprovePromotion` 与 `useStrategyLifecycle`（管理员再认证密码经非受控输入 `takePassword()` 单次读取即清空，不进 React Query 缓存），并非只有后端 `include_in_schema=False` 隐藏 API。
- **【已闭合】vn.py `inited`/`trading` 与本仓三层库表精确字段映射（含 `simulating` 激活拒绝边界）**：

| vn.py CTA 阶段 | 本仓对应库表与权威字段（`src/backend/app/db/tables/strategy.py:318-525`） | 现役守卫与审计落点 |
|---|---|---|
| **阶段 1：`inited=True`**（静态契约/参数/特征依赖初始化就绪） | L1 `app.strategy_cards.completeness` ＋ L2 `app.strategy_versions.lifecycle`（`draft → simulating`［仅 `admin` 受控直建］或 `published / observing`［常规可激活运行］）＋ `app.strategy_promotion_reviews.decision='approved'` | `strategy/reviews.py:422-519` 核验 `content_sha256`、`G1–G7` 与 `password_login` 再认证，追加不可变 `app.strategy_lifecycle_events` |
| **阶段 2：`trading=True`**（实例挂载标的/账户并处于 `active` 投入求值） | L3 `app.strategy_instances.status='active'`（含 `confirmed_at`、`account_id`、`security_code`、`risk_settings_snapshot`）：常规 `proposed → active`（`confirm`）与 `paused → active`（`resume`）**仅适用于 `published / observing`**；`simulating` **仅能由 `admin` 经受控建例入口直接落为 `status='active'`**。暂停/停止对应 `'paused'`（`paused_by`、`pause_reason_code`）与 `'archived'` | `strategy/instances/state.py:13-15,40,145-151` 中 `RUNNABLE_LIFECYCLES` 仅含 `{published, observing}`，常规 `confirm/resume` 对 `simulating` 必抛 `409 STRATEGY_VERSION_NOT_RUNNABLE`；仅 `creation.py:184-189,277-297` 允许 `admin` 直建 `active` 实例，审计落 `app.strategy_instance_events`（`service.py:102-130`） |

- **【已闭合】已处于 `active` 的 `simulating` 实例在求值／初选／跟踪链的真实运行行为**：全仓核查全部 `6` 处 `runnable(version.lifecycle, role)` 调用点（`strategy/runtime.py:6-8`、`workers/daily.py:206`、`intraday/engine.py:326,506`、`signals/service.py:1259`、`suggestions/service.py:206,330`）确认——**该放行结论仅对已经处于 `status='active'` 的实例成立**（常规实例 `confirm/resume` 入口会拒绝 `simulating`，不能经 `proposed → active` 启动）：当此类已激活实例所属用户 `role == 'admin'` 时，会真实执行盘后 `daily_analysis`、盘中 `intraday` 求值、信号与建议生成及 `tracking` 统计；对非 `admin` 角色则全部拦截。现役 8080 实库当前 `strategy_cards=3`、`strategy_versions=3`（均 `draft`）、`strategy_instances=0`。
- **【待 `R3-4` 立项】`simulating → published` 证据链与独立模拟账本载体清单**：`reviews.py:476-484` 仍显式阻断 `simulating → published`（待 `G2` 特征实证与 `G6/verified_live + simulation` 证据链收口）；未来若立项独立 PaperAccount 载体，须新建与真实 `app.accounts`/`app.trades` 物理隔离的模拟运行账本（至少包含：虚拟本金与持仓表、按开市日涨跌停/停牌拒单的假设撮合规则、佣金/印花税/过户费/滑点费率快照、绑定 `strategy_version_id + config_hash + data_snapshot_id` 的只读审计回读）。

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

### 4.5 未验证项实证补课回填（2026-12-11 `EXTERN-STUDY-LAST5-1211`）

- **【已闭合】Backtrader 自定义交易日历 `last_weekday` 固定源码行为**（[`mementum/backtrader@b853d7c9`](https://github.com/mementum/backtrader/blob/b853d7c90b6721476eb5a5ea3135224e33db1f14/backtrader/tradingcal.py#L78-L163)）：
  - `TradingCalendarBase.last_weekday(day)`（`tradingcal.py:78-85`）精确实现为 `return day.isocalendar()[1] != self._nextday(day)[1][1]`，其中 `TradingCalendar._nextday(day)`（`:149-163`）按日递增跳过 `self.p.offdays`（默认周六日 `ISOWEEKEND`）与 `self.p.holidays` 后返回下一有效交易日及其 `isocalendar()` `(year, week, weekday)`。
  - 与 `resamplerfilter.py:217-228, 512-559` 联读可见两路径的关键差异：无 `_calendar` 时要等**下一周首根日线到达**触发 `bar_yearweek > yearweek` 才封口上一周；挂载 `_calendar` 时因 `componly=True` 先执行 `self.bar.bupdate(data)` 并入当日日线，再由 `last_weekday` 在**本周最后一个实际开市日当拍立即封口输出周 K**（bar 时间仍为该最后开市日，无周末虚构时间戳）。
- **【已闭合】本仓真实交易日历短周／调休／跨年探针实测**（`config/trading_calendar.json` `2026` 全年 `242` 开市日 ＋ `market.trading_calendar` `2022-01-01..2026-12-31` 共 `1,826` 自然日／`1,211` 开市日）：
  1. **周末调休零开市**：`2022–2026` 全部 `1,211` 个开市日中 **`weekend_open = 0`**（A 股在法定节假日周末调休补班日一律休市，不存在周六/周日交易日）。
  2. **整周休市与节前/节后短周**：按 `2022–2026` 每年真实完整 ISO 周重算，五年整周零开市的真实 ISO 周共 **`6` 周**——**`2022-W05`、`2022-W40`、`2023-W04`、`2023-W40`、`2024-W07`、`2026-W08`**（注：`2025` 国庆对应的 `2025-W40` 含 `09-29`、`09-30` 共 `2` 个开市日，非整周零开市；`2022-01-01..01-02` 周末归属 `2021-W52`）。单看 `config/trading_calendar.json` `2026` 当年 `open_days`（不混入上一公历年落入同一 ISO 周的日期），全年 `53` 个 ISO 周中含 **1 个整周零开市周**（`2026-W08` 春节周 `02-16..02-22`）与 **9 个 `<5` 日短周**（其中 `5` 周非周五提前收官，如 `2026-W18` 劳动节前周四 `04-30` 收、`2026-W40` 国庆前周三 `09-30` 收、`2026-W53` 元旦前周四 `12-31` 收；`4` 周节后非周一开盘；`0` 个周内断续开市周）。
  3. **跨公历年周实例**：`2022–2026` 实测命中跨年开市周 **`2025-W01`（含 `2024-12-30`、`2024-12-31`、`2025-01-02`、`2025-01-03` 共 4 个开市日）**——分周键必须用 **ISO 周 `(isoyear, isoweek)` 过滤交易日历开市日**（合为 1 根时间标签为 `2025-01-03 15:00+08` 的完整周 K），严禁按公历 `(year, week)` 硬拆成两根残周。
- **【已闭合】本仓 `market.daily_bars` 停牌与缺行实库分布**（8080 `BEGIN READ ONLY` 实核）：
  - `source='mairui'` 共 `3,778,546` 行中，`is_suspended = TRUE` 有 **`5,114` 行**（全部 `volume = 0`，且 `is_suspended IS NULL` 为 **`0` 行**），即麦蕊对停牌日**会落入 `is_suspended=True, volume=0` 的占位行**（上市前或源端缺数则为无行）；
  - `source='tdx_local'` 共 `14,301,900` 行中，停牌日通常**无行**，且存量行全部 **`is_suspended IS NULL`**（另有 `2` 行 `volume = 0`）。
  - **工程硬约束**：未来实现周 K 聚合时，必须同时要求 `source='mairui'`（同活跃证）、**`is_suspended IS FALSE` 且 `volume > 0, close > 0`** 来剔除停牌日，绝不能仅靠「缺行」判断停牌。
- **【待产品确认】qfq 周 K 量额展示口径**：价格必按逐日 qfq 后聚合，成交量/成交额维持本文「原始量额求和（保证 `amount` 元单位物理可加）」建议，待周 K 读口立项时确认。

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

### 5.4 未验证项实证补课回填（2026-12-11 `EXTERN-STUDY-LAST5-1211`，基线 `@df40400a`）

- **【已闭合】本仓 GitHub Actions 工作流与标签权限实况**：实查 `.github/workflows/` 仅含 `ci.yml` 与 `secret-scan.yml`，**未配置 `actions/stale`**；且两个工作流顶层均为最小只读权限 **`permissions: contents: read`**（`ci.yml:16-17`、`secret-scan.yml:25-26`，无 `pull-requests: write`／`issues: write`），默认 `GITHUB_TOKEN` 无权自动打标签或关闭 PR。与 §5.3「不由 bot 自动关单、由组长依托 `BOARD.md` 巡检人工执行」完全一致。
- **【已闭合】「关闭后复用原 review」与现役 `deploy/mergeq/merge-approved.sh` 机械门禁校准（收紧 §5.2 第 3 条）**：实查团队合入门禁脚本 `deploy/mergeq/merge-approved.sh` 精确锚点：① PR 范围与当前 `headRefOid` 解析（`:24-36`）及换基事件读取（`:39-54`）；② 核验当前头 `ci.yml`／`secret-scan.yml` 工作流全绿并计算最早到达与两工作流最终更新的最大时间戳 `$arrival`（`:56-113`）；③ 校验白名单审批人在 **`time > $arrival`** 发出无条件且显式匹配 **`可合入 @<7-40位当前head_sha>`** 的评论，且其后无 `不可合入`/`退回`/`撤销`（`:157-187`）；④ 执行 `check_jobs` 与合入前二次状态复核（`:189-203`）。据此校准 §5.2 第 3 条：**凡换基、追加提交或开新分支重建 PR（`AGENTS.md` 禁 force push），`head_sha` 或换基/工作流时间戳必变，原批准机械失效、必须重新走非作者评审**；即便同 SHA `reopen`，组长亦须重新核验与当前 `main` 合并无语义冲突及同头 CI 全绿，不设免检通道。
- **【已闭合】本组合并吞吐可复算实证**：执行 `git log --merges --since='2026-12-09 00:00 -07:00' --until='2026-12-11 06:30 -07:00' origin/main` 实测，该 54.5 小时窗口内 `origin/main` 已完成 **`44` 个 PR 合并提交（merge commit）**，表明团队常态化评审与合入流转密度远高于 §5.2「Ready PR 2 个工作日」的期限下限（不在此由合并计数外推逐单评审耗时均值或单次 CI 墙钟分布）。
- **【保留组长裁定】长期 `draft`「等待外部依赖」豁免口径**：如前置 PR 串行依赖（例：`S2-C3` 等 `#946`、`#946` 等 `#947`）或待人类红线批准，由组长在 `BOARD.md` 显式登记前置单号、owner 与复核时点即可豁免陈旧关闭。

---

## 未找到与未验证汇总（2026-12-11 补课收口版）

- **原题已找到**：`origin/orch/tmux-direction@7ed39160:63-69`，5 题原文齐全；#930 的「原题找不到」结论作废。本文按原题顺序重排。
- **勘误**：①Qlib Data Layer `latest` 文档改为固定代码行（`collector.py:455-473`）；②Backtrader 实际文件是 `resamplerfilter.py`（及 `tradingcal.py`），且周 K 不使用 `rightedge` 生成周末时间戳；③Q3/Q4 顺序已按原题恢复。
- **外部商业非公开条款（已转化为保守工程边界）**：麦蕊官方公开页未公布失败请求（429/103/503/101 及网络无应答）是否扣次；本项目一律按「可能已计费」固化防御——A 类网络未决 `0` 自动重发（仅 `#921` 人工逐码审批），`R1` 工程契约 v2 将 B1 已结算空返连同首采硬锁为每码每日 `<= 3` 次（`PR #947` 实现在途）。
- **本轮已核清与实证项（`EXTERN-STUDY-LAST5-1211`）**：① G1 `R1` 契约 v2 四时窗／`MAX_CODE_DAY_CALLS=3`／单页 `isolated_network` 设计（`PR #947` 实现与门禁验收在途）及 `3` 个指定 B1 空返样本码日晚间受控补采各 `HTTP 200` 新增 `1` 行的样本实证；② 复权因子双轨状态分层（`S1` WSL 守护与 `S2-C1 #944` 零事件双证内核［产出 `kind='adjust_factor', source='derived'`］已合入 `main`；`S2-C2 #946` `17:21–17:28:30` 批量生产与 `S2-C3` 10 个 C2 证明类拒因归入 `adjust_proof_missing` 返修在途）及三样本采证实数（`17 / 1,926 / 3`）；③ 管理端 `AdminStrategyGatesPage.tsx` 前端入口、vn.py 两阶段映射及 `state.py:40,145-151` 常规 `confirm/resume` 拒绝 `simulating`（`runtime.py:6-8` `simulating + admin` 仅对已处于 `active` 的实例成立）；④ Backtrader `tradingcal.py:78-85` `last_weekday` 源码差异、本仓 `2022–2026` 共 `6` 个真实整周零开市 ISO 周／跨年周 `2025-W01`／周末零开市探针结论与 `market.daily_bars` 麦蕊 `is_suspended=True` vs `tdx_local` `NULL`/缺行分布；⑤ 本仓无 `actions/stale`（工作流只读权限）、`deploy/mergeq/merge-approved.sh`（`:24-36, :56-113, :157-203`）绑头 SHA 门禁及 54.5 小时 `origin/main` `44` 个 merge commit 可复算吞吐记录。
- **仅剩待未来立项／产品拍板项（非调研盲区）**：① `/api/v1/securities/{code}/bars?adjust=qfq` 与 `freq=w` 读口立项接线（及周 K 量额展示口径确认、与 Qlib `ffill` 离线横评）；② `S2-T` `JNFH_VERIFIED_FLOOR_DATE` 全量覆盖依据确认后开启定时；③ `R3-4` `simulating → published`（`G2/G6`）证据链与独立 PaperAccount 模拟账本表立项。
