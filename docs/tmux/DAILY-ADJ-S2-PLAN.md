# DAILY-ADJ-S2-PLAN｜零事件股票复权四项放行（S2）｜v2

- 抬头：v2，2026-12-10 16:03 MST（America/Denver）｜作者：ai.1（Claude）｜状态：**方案待审；八题全部「待裁定」**（调研的七题＋v2 新增的题⑨）
- 来源：v1（同分支提交 `d48cb7a0`，其来源见本节末「v1 的来源」）＋非作者反证 `cli-queue/done/DAILY-ADJ-S2-ZEROEV-1210/redteam.md`（ai.2 Kimi；逐节成立 4／需改 8／不成立 0，阻断 7 条）＋修订派单 `pane/DAILY-ADJ-S2-REVISE-1210.md`（15:26 MST）。
- 基线：`origin/main@5ac84ce0`。它与 v1 的基线 `e1aa783d` 之间只多 #930 的一个文档提交，本文引用的代码、测试、契约、前端文件与之相同。行号相对 `src/backend/`；前端相对 `src/frontend/src/`；契约相对 `docs/contracts/`。
- 范围：S1（有事件股票）已合入；本文只写零事件股票的放行。G3（`np_yoy_latest`）不在内。
- 本文只写方案：不改代码、不改运行树、不改库、不调麦蕊。测试点只用虚构码 999991–999995。
- **八题待裁定**：调研 §4.6 的七题在 §4.1–§4.8，v2 新增 §4.9（来源证明由谁、经什么通道安装）。每题给选项、推荐、依据，全部标「待裁定」。§5 起按推荐项落笔，凡随裁定变化的地方都标「取决于裁定几」。本文不替任何人定口径。
- 证据等级：「读码」＝读 `main@5ac84ce0` 的代码，没有查生产库、没有跑既有测试；「探针」＝在只读快照上用合成数据跑纯函数（§2.6、§4.7）；「一次性库实测」＝在本机临时 PostgreSQL 上用 5 个虚构码跑 S1 的派生（§4.7）。真实 gbbq 文件上的行为一律未验证（§9）。
- **v1 的来源**（备查）：本文说的「调研」指前置调研 `cli-queue/done/DAILY-ADJ-S2-PRE-RESEARCH-1210/` 的结果文件（§ 号照该文件）；「S1 方案」指 `ds/DAILY-ADJ-S1-1210@3e38c7c9` 的 `docs/tmux/DAILY-ADJ-S1-PLAN.md`（v3）；「旧方案」指 `ds/DAILY-NOSOURCE-1210@4e9362df` 的 `docs/tmux/DAILY-NOSOURCE-G1G3-PLAN.md`，05:50、06:50 两个裁定出自它的派单。v1 的派单是 `pane/DAILY-ADJ-S2-ZEROEV-1210.md`（14:22 MST），依据 DIRECTION 13:45／13:58 节（orch/tmux-direction@510c659c）。

## 0. 一页结论（给裁定人）

| 项 | 内容 |
|---|---|
| 零事件序列是什么 | 一条普通的 `adjust_factor/derived` 版本行：因子逐交易日显式写 1（`compute_adjust_factors` 对空事件集的乘积），比事件序列多三个键 `zero_events`、`basis`、`zero_events_source`，审计块里多一个来源证明块。不是补 1，也不是空因子列表。 |
| 现在挡在哪 | 派生：`horizon_adjust_daily.py:105-106` 提前返回。读者：六处「至少一条权息依赖」的假设（§2.3）。冻结：没有版本行就静默跳过（`adjustments.py:183-184`）。 |
| 改多少 | 读者六处（§5.1）＋写入路径守卫（§3.6）＋生产（零事件专用生产者、解码器回报被跳过的记录、来源证明读口，§5.2、§5.3）＋批量入口与调度（§5.5）＋报告分类（§5.6）。无迁移、无新表、无新列。 |
| 必加的守卫 | ①「覆盖范围内、截点可见的未撤回事件头必须为空」——这条检查现在对零事件行不可达（§2.4），S2 让它可达并用测试点 7 钉住。②零事件行与事件行的逻辑头相同（§2.7）。③零事件行只有专用生产者写得出，写入路径核库内观察回执（§3.6）。④来源证明必须是当日的、独立于调用方的（§3.5）。⑤该码有被跳过的记录、或文件里有无法归属的跳过记录，一律不放（§2.2）。 |
| **能否消除现象** | **修正阻断后，且可信证明与调度同时到位才可。** 只合入代码（§10 的 S2-C1–C3）时，零事件股票仍然留缺口；日报会把它们归到「功能或调度未做」或「证明缺失」，不再显示成笼统的无数据源。要让缺口消失，还必须落地来源证明（S2-S）和 17:30 前的每日触发（S2-T）。 |
| 八题推荐 | ①A、C 放行，D 按题⑤，B 拒｜②`payload.snapshot_sha256` 与 `source_version` 写 K，`source_key` 保持现行的 `"cumulative"`｜③payload 顶层 `basis`｜④每天一份｜⑤撤回所在交易日不转、下一交易日起转｜⑥报告层分四类（没有行情／证明缺失／读者拒冻／功能或调度未做），另设一类「按设计保留」｜⑦批量入口＋17:30 前的触发槽位＋失败降级＋验收，作为一个交付闭环｜⑧必须完整观察，且完整替换证明只认来源证明｜⑨来源证明用受保护挂载上的当日回执，通道以运维侧取数代理为目标。全部待裁定。选项串示例：「①2 ②A ③A ④A ⑤C ⑥D ⑦D ⑧2 ⑨R1」。 |
| S1 回归面 | 目标是 18 个既有用例的断言一行不改：不带来源证明时，空包的结果与今天相同（`None`）。既有函数与数据类只加带缺省值的新字段或新关键字。实现时以 `git diff` 为证（§7 末）。 |

**v2 查出的四件新事实**（v1 没有，直接影响做法）：

1. **触发不能放进日批的 `analyze()`。** `ANALYZE`、`REPORT` 排在 17:30 的钟点窗口（`workers/jobs.py:582-583`、`:606-609`），而 S1 从 17:30 起拒登记（`horizon_adjust_daily.py:85-86`）。派生必须在 17:30 前由独立槽位写完（§2.10）。
2. **pytdx 不在依赖清单里。** `src/backend/pyproject.toml:6-20` 与 `uv.lock` 里都没有它，缺了它密钥表读不出来。worker 镜像里装没装，没有核（§2.11）。
3. **仓内已有「不经调用方、应用进程自己造不出来」的证明读法**：受保护挂载上的 root 属主回执（`master/daily_delivery.py:59-106`、`ingest/rate_grant.py:32-103`）。来源证明照这个形状设计（§3.5）。
4. **契约对完整替换的既有定义是「包 sha256 与清单相符」**（`multi-source-ingest.md:176`），并写明下载时点「只能从 manifest 或文件时间旁证」（`:224`）。日批缺的正是每天有一份可信的清单（题⑨）。

## 1. 目标与验收口径

日报复权四项（`f.close_qfq`／`f.high_qfq`／`f.low_qfq`／`f.rsi14`）对零事件股票每天有来源。v2 把「做到」分成两级，名实相符。

**代码就绪**（§10 的 S2-C1–C3 合入并同步）：零事件行读者认得、专用生产者写得出、批量入口与报告分类可用。此时缺口照旧，只是日报说得出属于哪一类。只能报「代码就绪」，不能报「每天有来源」。

**每天有来源**（S2-S、S2-T 落地并验收通过）：代码就绪，并且下面三道硬门在每个验收日都成立。

| 硬门 | 证据 | 缺了会怎样 |
|---|---|---|
| 来源发布证据 | 当日来源证明回执：这份 gbbq 文件在锚点日（北京）由受信通道交付（§3.5） | 不派生；日报归「证明缺失」 |
| 可信完整替换证明 | 由来源证明授权写下、库内 `status="ok"` 的完整观察回执 | 不派生；同上 |
| 当日调度回执 | 17:30 前跑完的批量回执，库内，带逐码结果（§5.5） | 不派生；日报归「功能或调度未做」 |

S2 完成后（「每天有来源」这一级）：

1. 零事件股票（情形 A、C）当天新快照能冻上四项，因子全 1；
2. 第二天（新观察、仍无事件）新快照仍冻上，沿 S1 的跨日规则；
3. 下列情形仍留缺口，并且日报说得出类别：没有行情；来源证明缺失、过期或与文件不符；没有完整观察；该码有被跳过的记录（情形 B）或文件里有无法归属的跳过记录；截点内出现事件头；事件头分叉；北交所；锚点日没有最终日线；日历不全；撤回当天（取决于裁定⑤）；当日没有触发，或没在 17:30 前跑完；
4. 未标记的空依赖照旧拒；带零事件标记的 payload 只有专用生产者写得进去（§3.6）；
5. 有事件股票（S1 路径）行为不变；已冻的旧快照不受影响；不回填历史日报。

## 2. 现状与判据（main@5ac84ce0）

### 2.1 链路：零事件股票现在停在哪里

| 步 | 位置 | 对零事件股票的结果 |
|---|---|---|
| ① 读包 | `ingest/gbbq.py::read_gbbq_file` `:50-72` | 与有无事件无关：`snapshot_changed`（`:57-60`）、`truncated_file`（`:61-62`、`:65-66`）、`unproved_frame_count`（`:67-68`）。`obtained_at` 取读文件的时刻（`:55`），不是文件的发布时刻 |
| ② 解码 | `ingest/gbbq.py::decode_gbbq` `:104-108` | `category != 1` 或 `market ∉ {0,1}` 的记录直接跳过，不留计数 |
| ③ 登记 | `ingest/horizon_adjust_inputs.py::register_rights` `:135-189` | 该码事件集为空（`:169`）；带完整替换证明时仍写一条「完整观察」回执（`:178-186`） |
| ④ 派生 | `ingest/horizon_adjust_daily.py::produce_owned_close` `:103-106` | `selected` 为空就 `return None`；CLI 打印 `adjustment_no_active_event`、退出码 0（`cli/daily_adjustment.py:49`） |
| ⑤ 冻结 | `reports/adjustments.py::freeze` `:183-184` | 没有 `adjust_factor` 行就 `continue`，不计数、不记日志 |
| ⑥ 出报告 | `reports/adjustments.py:197-199` → `features/pipeline.py:205-207` → `reports/dimensions.py:460` | 四项为空；缺口 `reason=no_source`、`message=六维事实缺口：missing_input_or_warmup`（`dimensions.py:79-82`），与「没有行情」同一句 |
| ⑦ 页面 | `features/daily/gapFields.ts:34`、`DailyDimensions.tsx:13-18`、`:89` | 「前复权收盘价：缺少输入数据或历史数据不足（无数据源）」 |

### 2.2 `selected` 为空的四种情形

`_window`（`horizon_adjust_daily.py:45-47`）取「除权日在 `[start, anchor]` 内的未撤回事件头」（未撤回的过滤在 `:103`）。为空有四种，S1 一律同等处理：

| 情形 | 含义 | v2 的处置建议（取决于裁定①⑤） |
|---|---|---|
| A 从来没有 | 本次观察里该码没有任何记录 | 放行。新股上市后未分红送配是常见例子（baostock 文档举的例子，调研 §6.2） |
| B 只有被跳过的记录 | 该码的记录全被 `decode_gbbq` 跳过（`ingest/gbbq.py:107-108`） | **留缺口。** 跳过的有股本快照、扩缩股、权证等类别，也有 `market` 不是 0／1 的记录（契约 `multi-source-ingest.md:174`：其他 market 含北交所）。跳过发生在代码与日期校验之前（`gbbq.py:109-130` 在其后），所以这些记录连代码都没有校验过。v1 说 B「在版本层与 A 没有区别」，作为现状陈述成立；但**「解码时被丢弃」不等于「不影响价格」**（题①） |
| C 事件都在窗口外 | 有事件头，但除权日不在 `[start, anchor]` | 放行。早于 `start`，或晚于锚点日（已公告未除权）。同时带有被跳过记录的，按 B 处理 |
| D 最后一个事件被撤回 | 事件头都带 `retracted` | 撤回所在交易日不放，下一交易日起放（题⑤） |

### 2.3 就算造出一条零事件派生行，现在有六处会拒

| # | 位置（`features/horizon_adjust_factors.py`，除第 6 处） | 判据 | 对零事件行 |
|---|---|---|---|
| 1 | `_snapshot` `:156-160` | 至少一条 `ex_rights` 依赖，否则 `ValueError("snapshot_sha256")` | 抛错 |
| 2 | `_check_materials` `:183` | `_snapshot(rows) == payload["snapshot_sha256"]` | 抛错 |
| 3 | `_store` `:243` | `max(_check_materials(rows, payload)) <= today` | 空映射的 `max()`，内置 `ValueError` |
| 4 | `_event_visibility` `:376-385` | 把第 2 处的错吞成 `None` | 这一行进不了 `_read` 的 `evidence`（`:447-450`） |
| 5 | `_read` `:460` | `min(events) <= evaluation_day` | 空映射的 `min()`，内置 `ValueError`；`freeze()` 在 `adjustments.py:187-189` 吞掉 |
| 6 | `reports/adjustments.py::_materials_current` `:51-56` | `len(events) != len(rights_deps) or len(sources) != 1` 即返回 `False` | 拒 |

两条照旧适用：`_dependencies` `:143` 依赖不能为空（`invalid_dependencies`）；`_check_materials` `:185` 至少一条参考收盘（`reference_bar_required`）。所以零事件序列至少带一条日线依赖，本文取锚点日那条。

### 2.4 「截点内无事件头」为什么说现在没有守卫

`_materials_current`（`adjustments.py:58-71`）本来就查：覆盖范围 `[coverage_start, min(coverage_end, anchor)]` 内、截点可见、与事件依赖同来源的事件头（`:58-62`），不得分叉（`:63-64`），其中未撤回且不是本行依赖的必须为空（`:66-71`；事件序列另有 `_retired_events()` 的过渡期豁免，`:25-44`）。这正是「截点内无事件头」。

但它排在 `adjustments.py:54-55` 之后：零事件行没有事件来源，`:54-55` 先返回 `False`，连事件头查询都不执行。调研说「没有任何地方查」，准确的说法是：**这条检查对零事件行不可达**。S2 要让零事件行走到这里，并且不给 `_retired_events()` 豁免——零事件行的证明是「没有任何事件」，没有被取代的旧事件可豁免。

S1 的同构用例：`test_daily_adjustment_s1_pg.py:340-344`（给有事件的股票再登记一条窗口内事件头 → `freeze()` 为空）。

### 2.5 钉住现状的用例

- `tests/backend/unit/test_daily_adjustment_s1_pg.py:507`（`test_empty_complete_observation_survives_without_derivation`）：空的完整观察 → 返回 `None`、`heads == {}`、`freeze()` 为空。
- 同文件 `:246`（`test_correction_withdrawal_reappearance` 第一步）：空快照 → 返回 `None`。
- 同文件 `:258-262`：最后一个事件被撤回 → 返回 `None`，当天 `freeze()` 为空（随裁定⑤）。
- `tests/backend/unit/test_gdata_a1b_adjust_factors_pg.py:384`（`test_registration_rejections`）：空依赖、只带日线依赖都报错，且没有任何 `adjust_factor` 行。S2 不动这条，另加一例（§7 测试点 3）。

**v2 不改前三处的断言。** S1 的 `produce` 辅助函数只带 `--complete-sha256` 那种自哈希证明（`test_daily_adjustment_s1_pg.py:102-108`），没有来源证明；按 §3.3，零事件分支照样不派生，结果仍是 `None`。（v1 曾计划就地改该文件 `:246` 与 `:507-515` 两处的期望。）

### 2.6 探针（纯函数、合成数据、只读快照）

| 探针 | 结果 |
|---|---|
| `compute_adjust_factors(events=[])` | 58 个开市日因子全为 `1`，`issues` 为空（`gbbq.py:272`、`:301`） |
| `compute_adjust_factors` 对 `.BJ` 码 | 全为 `None`，`issues` 为 `adjust_factor_missing`（`:255-256`） |
| `prepare` 收到覆盖全部会话的全 1 因子 | qfq 等于原价，`f.rsi14` 有值，缺口 0 条 |
| 因子从第 21 个会话才开始 | `f.rsi14` 为空；前 20 个会话各一条 `adjust_factor_missing` |
| `prepare` 收到空因子列表 | 四项全空，58 条缺口（空列表不被解释成 1，`features/pipeline.py:139`、`:205-207`） |

两点含义：零事件序列必须逐日显式写 1；窗口起点必须不晚于日报快照的第一个会话，否则 RSI 出不来（`features/pipeline.py:248` 要求窗口内收盘价全部非空）。v2 新增的实测（解码耗时、跳过记录的归属、每码成本、payload 大小）见 §4.7。

### 2.7 逻辑头：`source_key` 现在是什么（阻断 1 的事实）

- 事件序列行由 `produce_adjust_factors` 写，调用是 `_store(conn, user_id, licence_id, code, trade_dates[-1], "cumulative", sha, transform_version, payload, rows, None, produced=True)`（`horizon_adjust_factors.py:326-327`）。第六个实参 `source_key` 是字面量 `"cumulative"`；第七个 `source_version` 才是 `sha`。`sha = _snapshot(rows)`（`:297`），取自权息行的 `payload["snapshot_sha256"]`，也就是 K（`horizon_adjust_inputs.py:50-51`、`:125`）。
- **`source_key` 是 K 的是权息行**（`kind=ex_rights`，`horizon_adjust_inputs.py:130-131`；读者据此核对，`adjustments.py:126-130`），不是派生行。v1 §3.2、§4.2 写「事件序列行的 `source_key` 也是 K」，把两者混了，是事实错误。
- `_store` 的逻辑头是 `{user_id, licence_id, kind, source, code, data_date, source_key}`（`horizon_adjust_factors.py:231-233`）；`_heads()` 按 `(licence_id, source_key, data_date)` 分区（`:359-362`）；`VERSION_KEY` 也含 `source_key`（`:27-28`）。
- 取代只发生在同一个逻辑头内：`_store` 取 `_heads()`，多于一个即拒（`horizon_adjust_factors.py:247-248`），已有头的内容不同就取代（`:254-261`）。读者 `_eligible()` 要求相交候选恰好一个（`adjustments.py:100-107`）。
- **所以**：零事件行若照 v1 用 K 作 `source_key`，同一个 `data_date` 下会与 `"cumulative"` 头并存，`_store` 的取代不发生，读者直接拒。v2：两类派生行的 `source_key` 都是 `"cumulative"`，`source_version` 与 `payload.snapshot_sha256` 都是 K（取决于题②）。

### 2.8 写入路径（阻断 3 的事实）

- 派生行只有两条路进表，都汇到 `_store`：`register_version()`（`horizon_adjust_factors.py:212-223`，`produced` 取缺省 `False`）与 `produce_adjust_factors()`（`:287-327`，`produced=True`）。只在 `register_version` 里拒收（v1 §5.1 的收窄），管不到第二条。
- `produce_adjust_factors` 可以被任何拿到连接的代码直接调用。没有权息依赖时它在 `_snapshot(rows)` 抛 `snapshot_sha256`（`horizon_adjust_factors.py:156-160`、`:297`），这是它今天写不出零事件行的唯一原因。v1 §5.2 要给它加一个「携带来源块的入参」，等于把 `records_verified` 交给调用方。
- `records_verified` 今天没有任何写入路径（库里还没有零事件行），所以现状没有误写；风险全在 S2 新开的口子上。
- 分层约束：`features/horizon_adjust_factors.py` 被 `reports/adjustments.py` 引用，属于 API 链，不能反向 import `ingest`。守卫要放进 `_store`，就只用得表对象（`app.db.tables.realtime.pipeline_runs`），不能调 `ingest` 里的函数。

### 2.9 「完整」与「够新」现在各靠什么（阻断 3、4 的事实）

- **完整替换**：`register_rights` 只查入参等于文件自身的哈希（`horizon_adjust_inputs.py:144-145`）。CLI 参数说明写「经核实」（`cli/daily_adjustment.py:22-24`），代码不核实来源。
- **记录数**：`source_evidence()` 查声明条数与文件长度（`horizon_adjust_inputs.py:38-47`）。它证明文件内部自洽，证明不了内容齐全——截断后改写条数的包过得了这一关。
- **取得时刻**：`obtained_at = datetime.now(UTC)`（`gbbq.py:55`），是读文件的时刻。同一份旧文件再读一次就得到新的时刻；S1 的单调规则（`horizon_adjust_inputs.py:152-168`）比的是它。`read_gbbq_file` 其实读了文件的 mtime，但只用来防读的过程中被改（`gbbq.py:53-59`），读完即弃。
- **仓里没有任何取 gbbq 的网络代码**：`read_gbbq_file` 只有单码 CLI 调（`cli/daily_adjustment.py:34`），`read_gbbq_zip` 只有导出工具调（`cli/tb143_export.py:93`）。文件由通达信客户端或人工放进本机。
- **契约的口径**：`multi-source-ingest.md:176`「截断、包 sha256 与清单不符：整包拒绝」；`:224`「DS `prepare_tdx.prepare` 不记 Last-Modified，下载时点只能从 manifest 或文件时间旁证」。
- **仓内已有的可信读法**：`read_grant`（`master/daily_delivery.py:59-106`）与 `read_rate_grant`（`ingest/rate_grant.py:32-103`）读受保护挂载上的回执，六条缺一即读作「没有」：目录是 root 属主且同组／他人不可写；文件是 root 属主、权限恰为 0444 的普通文件；用 `O_NOFOLLOW` 打开；不超过 8192 字节；字段集合必须完全相等；带生效时间窗。模块头注明这种回执「NOT an API field, environment toggle, test assertion or proxy's claimed approval」（`master/daily_delivery.py:1-6`）。测试里伪造属主与权限的写法有先例（`tests/backend/unit/test_daily_bars_grant_and_trade_date_t_t73b.py:236-276`，不碰 `/run/aia`）。

### 2.10 日报时序：触发点在 17:30 之前（题⑦的事实）

| 时刻（北京） | 事 | 依据 |
|---|---|---|
| 17:10 | 日线终值门槛 `FINAL_AFTER` | `daily_finality.py:12` |
| 17:15–17:30 | 例行本人日线收盘批次受理 | `DAILY_BARS_FETCH_TIME = "17:15"`、`SLOT_WINDOW_S` 15 分钟（`workers/jobs.py:129`、`:115`、`:566-574`）；`benchmark_before_report`（`ingest/daily_bars_schedule.py:20-22`） |
| 17:30 | 分析截点 `ANALYZE_AS_OF`；S1 的登记与派生都要求 `now < cutoff` | `daily_snapshot.py:27`；`horizon_adjust_daily.py:85-86`、`:94-95`、`:125` |
| 17:30–17:45 | `ANALYZE`、`REPORT` 才被排进计划 | `workers/jobs.py:582-583`、`:606-609` |

- **「在 `analyze()` 里、建 owned 快照之前跑一遍」不成立**（v1 题⑦的选项 C）：`analyze()` 最早 17:30 才开始，那时 S1 已经拒登记。
- **冻结只认 17:30 前可见的行**：`freeze` 的探查带 `available_at <= cutoff`（`adjustments.py:176-179`），`cutoff = min(now, 17:30)`（`daily_snapshot.py:41-43`）；派生行的 `available_at` 取写入时刻（`horizon_adjust_factors.py:275`）。所以派生必须在 17:30 前写完，17:30 的分析才冻得上。
- **可用窗口＝收盘批次完成之后、17:30 之前**。余量多大没有实测（§9）。
- **日批读库内回执当就绪证据有先例**：`daily_bars_ready()` 读 `pipeline_runs` 里收盘批次的回执（`daily_snapshot.py:79-117`）。

### 2.11 运行环境：pytdx 不在依赖清单里

- `src/backend/pyproject.toml:6-20` 的 dependencies 没有它；`uv.lock`、`tests/requirements*.txt`、`THIRD_PARTY_NOTICES.md` 里也都搜不到（各 0 处）。`load_pytdx_keys()` 到运行时才 import，缺了就报 `pytdx_unavailable`（`gbbq.py:177-182`）。
- S1 的用例不碰它（全零密钥表，`test_daily_adjustment_s1_pg.py:63`；伪造的 dist-info，`:640-649`），所以 CI 不需要。日批在 worker 进程里跑，那里有没有装，没有核。
- S2-T 的前置：固定版本的 pytdx 进依赖清单与镜像，核布局哈希（`gbbq.py:139-154`）与许可。

## 3. 放行口径与守卫

### 3.1 继承的裁定（不重设计）

| 出处 | 内容 | 落点 |
|---|---|---|
| 旧方案 9.3（05:50 裁定②＝A） | 没有权息事件时因子全 1 是乘积结果，不是「补 1」；gbbq 快照完整（记录数校验通过）才可派生；`basis` 标注 `zero_events`；不完整时仍保持缺口、报明确缺口码 | §3.2、§3.3、题③⑧ |
| 旧方案 10.2（06:50 裁定②） | `payload.zero_events = true`＋`zero_events_source = {source, snapshot_sha256, receipt_id, declared_records, records_verified}`；仅当显式标记、来源块齐全、`records_verified is True` 才对「无 `ex_rights` 依赖」放行；未标的空依赖照旧拒；必加两条测试（零事件股票冻上、未标的空依赖仍拒） | §3.2、§3.4、测试点 1、3 |
| 旧方案 10.3（裁定③，S1 已落地） | 回执是内容寻址 id：`persisted_receipt = horizon_hash_v1(evidence)`，五字段 evidence；不新建表 | 题② |
| S1 方案 v3 §4、§5 | 稳定键 K＝`horizon_hash_v1({"kind": "ex_rights_set", "source": "tdx_gbbq", "code": code})`（`horizon_adjust_inputs.py:50-51`）；权息行的 `source_key` 是 K，派生的事件序列行 `source_key` 是 `"cumulative"`、`source_version` 与 `payload.snapshot_sha256` 是 K（§2.7）；撤回行永不作依赖；先查歧义再排除撤回 | 题②、§5 |
| S1 方案 v3 §6、§7 | `_capture()` 四项与 `frozen_factors()` 不改；只对新快照生效；已终结序列单列的跨日规则 | 题④、§8 |
| 契约 `multi-source-ingest.md:74` | 「最早交易日因子为 1（标准后复权连乘）」 | 空乘积为 1 的契约依据。该句自带「未验证」标注，S2 不改变它的验证状态（§6） |

### 3.2 零事件序列的 payload（按推荐项写出）

```text
{
  "transform_version": "owned-gbbq-cumulative-v1",
  "algo_audit": {"calendar_source": "trading_calendar", "price_basis": "own_unadjusted"},
  "integrity_audit": {
    "evidence": {S1 五字段},
    "source_receipt": "horizon_hash_v1(evidence)",
    "source_attestation": {"channel": "<通道标识>", "acquired_at": "<受信通道交付这份文件的时刻>",
                           "published_at": "<发布时刻，或 null>", "trade_date": "<锚点日>",
                           "attestation_sha256": "<来源证明回执字节的 SHA256>"}
  },
  "coverage_start": "<start>", "coverage_end": "<anchor>",
  "factors": [{"date": "<每个开市日>", "value": "1"}, ...],
  "trade_dates": [...], "snapshot_sha256": "K", "issues": [],
  "zero_events": true, "basis": "zero_events",
  "zero_events_source": {"source": "tdx_gbbq", "snapshot_sha256": "<gbbq 文件 SHA256>",
                         "receipt_id": "<等于 integrity_audit.source_receipt>",
                         "declared_records": "<整数>", "records_verified": true}
}
```

- **行本身**：`source_key="cumulative"`、`source_version=K`、`payload.snapshot_sha256=K`，与事件序列行逐项相同（`horizon_adjust_factors.py:326-327`）。真实 gbbq 文件哈希在派生行里只出现在两处：`zero_events_source.snapshot_sha256` 与 `integrity_audit.evidence.gbbq_snapshot_sha256`（两处相等）。取决于题②。
- `factors` 逐交易日显式写 `"1"`，不是空列表（契约 `horizon-inputs-base.md:224`：「允许 []，表示无因子，不得解释为 1」）。
- `transform_version` 沿用 S1 的 `owned-gbbq-cumulative-v1`（`horizon_adjust_daily.py:31`），因为是同一个 `compute_adjust_factors`。
- 行的其余字段：`kind=adjust_factor`、`source=derived`、`scope=per_licence`（由日线依赖决定，`horizon_adjust_factors.py:208-209`、`:230`）、`data_date=anchor`、`dependency_ids=[锚点日那条 daily_bar 版本行]`。
- `basis` 与 `zero_events` 的位置取决于题③。
- `source_attestation` 放在 `integrity_audit` 里的理由：`_canonical` 对审计对象不按字段名解释 UUID 与时间（`horizon_adjust_factors.py:44-46`），时间串保持原样，回执稳定；`validate_payload` 只要求审计块是非空对象（`:97-98`）。它的字段取决于题⑨。
- **`records_verified` 的范围**（写进契约）：表示「声明帧数与文件长度吻合，且由生产者从快照重算」，不表示逐条语义验证。事件语义只验证到 category 1（`gbbq.py:109-135`），被跳过的记录不在它的范围内——所以另有 B 类检查（§3.3）。字段名沿用 06:50 裁定②，不改名。

### 3.3 生产侧放行条件（全部满足才派生）

**整包级**（任一不满足，这一批全池不派生，逐码原因码相同）：

- P1 包通过 S1 的整包判据（`read_gbbq_file`）与精确记录数（`source_evidence`，`horizon_adjust_inputs.py:38-47`）。
- P2 来源证明读得到、自洽、与手里的快照对得上（§3.5）。取决于裁定⑨。
- P3 文件里没有无法归属的跳过记录（§5.2 的解码器改动）。取决于裁定①。

**逐码级**：

1. 代码以 `.SH`／`.SZ` 结尾（`.BJ` 一律拒）；代码在本人当日宇宙内（`owned_scope_required`，`horizon_adjust_daily.py:34-38`）。
2. 本次是完整观察，且回执由来源证明授权：`registered.complete_observation_id is not None`；生产者在派生事务里持锁重读库内回执（`latest_complete_observation`，`horizon_adjust_inputs.py:63-69`），要求 `status="ok"`、`stats.evidence` 等于自己重算的 `source_evidence(snapshot)`、`started_at` 等于 `snapshot.obtained_at`、`stats` 里记着本次来源证明的摘要——**取决于裁定⑧**。
3. 时间：`acquired_at <= obtained_at <= now < 17:30`（北京），且不早于上一次观察与各事件头的证据（`registration_outside_cutoff`、`snapshot_out_of_order`，`horizon_adjust_inputs.py:149-168`）。
4. 该码所有事件头不分叉（`event_head_conflict`，`horizon_adjust_inputs.py:72-76`）。
5. 该码的六位数字不出现在任何被跳过的记录里——出现即是情形 B，拒——**取决于裁定①**。
6. 窗口 `[start, anchor]` 内没有未撤回的事件头，即 S1 `_window` 的 `selected` 为空（情形 A 或 C）——**取决于裁定①**。先查第 5 条，再查这一条。
7. 锚点日当天没有为该码写下撤回头——**取决于裁定⑤**。
8. 日历覆盖窗口（`window_calendar_incomplete`）；锚点日有本人证照的最终麦蕊日线（`reference_bar_required`，`horizon_adjust_daily.py:62-74`、`horizon_adjust_inputs.py:198-202`）。
9. 两个事务之间没有别的登记插入（`complete_observation_changed_after_commit`、`event_set_changed_after_commit`，`horizon_adjust_daily.py:96-102`）。

任一不满足：不派生、不写版本行，返回明确原因码（§5.4）。

### 3.4 读者侧认定：真值表

读者与生产共用一个判据函数（暂名 `_zero_events(payload)`，返回来源块或 `None`，认定失败抛 `ValueError`），它是唯一的真相。认定看四个键：

| `zero_events` | `basis` | `zero_events_source` | `integrity_audit.source_attestation` | 依赖里的 `ex_rights` 行 | 结论 |
|---|---|---|---|---|---|
| 不存在 | 不存在 | 不存在 | 不存在 | ≥1 | 事件序列，走既有判据（S1 已写入的行都是这样） |
| 不存在 | 不存在 | 不存在 | 不存在 | 0 | 拒（`snapshot_sha256`，与 main 相同） |
| `true` | `"zero_events"` | 合法 | 合法 | 0 | 零事件行，进入其余守卫 |
| `true` | `"zero_events"` | 合法 | 合法 | ≥1 | 拒（自相矛盾） |
| 其余任何组合（只带其中几个键、`zero_events` 不是 `true`、`basis` 是别的值、两个块不合法） | | | | 任意 | 拒 |

「合法」的来源块（五个键，沿 06:50 裁定②）：

- `source == "tdx_gbbq"`、`snapshot_sha256` 是 64 位小写 hex、`receipt_id` 非空字符串、`declared_records` 是非负整数、`records_verified is True`；
- 与本行自带的 `integrity_audit` 对得上：`receipt_id` 等于 `integrity_audit.source_receipt`，`snapshot_sha256` 等于 `integrity_audit.evidence.gbbq_snapshot_sha256`，`declared_records` 等于 `integrity_audit.evidence.declared_records`（S1 给每条派生行都存了当次 evidence，`horizon_adjust_daily.py:117-123`）。

「合法」的来源证明块（五个键）：

- `channel` 在允许清单里；
- `trade_date == coverage_end`；
- `acquired_at` 是带时区的时刻，北京日期等于 `coverage_end`，时刻早于当天 17:30，且不晚于 `evidence.obtained_at`；
- `published_at` 是 `null`，或不晚于 `acquired_at` 的时刻；
- `attestation_sha256` 是 64 位小写 hex。

自洽：`factors` 非空且每一项 `value == "1"`、日期集合等于 `trade_dates`；依赖里没有 `ex_rights` 行、至少一条 `daily_bar` 行。

读者只做行内一致性核对，**不回查 `pipeline_runs`，也不读来源证明回执**。理由同 v1：读报告路径每次都要复核证明（`frozen_factors`），不能依赖一张没有版本哈希、可能被清理的表；S1 的读者同样不查它。证明本身的真假由写入路径负责（§3.6）。

零事件行通过认定后，其余判据一字不改（S1 方案 §7 第 3 条）：恰好一个相交候选、`branches == 1`、`data_date <= days[-1]`、`_intact`、`validate_payload`、日历完整、依赖逐条校验、依赖被取代即拒、`_materials_current`。其中 `_materials_current` 对零事件行就是那条必加的守卫：**覆盖范围内、截点可见的未撤回事件头必须为空，范围内事件头不得分叉。**

### 3.5 来源证明（v2 新增；阻断 3、4）

**是什么**：一份由受保护挂载交付的当日回执，说明「这份字节（哈希、字节数、声明条数）在锚点日由某条受信通道交付，交付方声明它是当日的完整替换」。派生调用方给不出它，应用进程也造不出它。

**回执的形状**（JSON，不超过 8192 字节，字段集合必须完全等于这些）：

```text
{"kind": "tdx_gbbq.source_attestation", "source": "tdx_gbbq",
 "trade_date": "<锚点日>", "sha256": "<这份 gbbq 文件的 SHA256>",
 "bytes": "<整数>", "declared_records": "<整数>",
 "channel": "<通道标识>",
 "acquired_at": "<受信通道交付这份文件的时刻>",
 "published_at": "<发布时刻，或 null>", "publication_basis": "vendor_header | package_entry | none",
 "not_before": "<生效起点>", "expires_at": "<生效终点>"}
```

路径取自配置（受保护挂载下的目录），文件名带锚点日。取决于裁定⑨。

**读法**照 `read_grant`（`master/daily_delivery.py:59-106`，§2.9 的六条）：任何一条不满足、读不出来、JSON 坏了、字段多一个少一个，一律读作「没有」。测试里按 `test_daily_bars_grant_and_trade_date_t_t73b.py:236-276` 的写法伪造属主与权限。

**核对**（读到了才算有，生产者在写之前做）：

- `sha256`、`bytes`、`declared_records` 等于手里快照的三项；
- `trade_date` 等于锚点日；
- `acquired_at <= now < 17:30`，且 `acquired_at` 的北京日期等于锚点日；
- `published_at` 不晚于 `acquired_at`。

任一不符，按原因码拒（§5.4）。**读取时刻 `obtained_at` 不再是零事件的时效依据**：同一份旧文件换个读取时刻重读，得到的是新的 `obtained_at`，但它的哈希在锚点日没有来源证明。

**它证明什么、不证明什么**：证明这份字节在锚点日经某条受信通道交付，且交付方声明它是当日的完整替换；不证明通达信内部没有错漏。所以它是「完整替换」与「够新」两个负事实的必要条件，不是充分条件；其余靠读者侧「截点内无事件头」等守卫。

### 3.6 写入路径的守卫（v2 新增；阻断 3）

1. **零事件行只有专用生产者写得出**（暂名 `produce_zero_event_factors()`）。它的入参只有快照、来源证明值对象、窗口、锚点日那条日线的版本行 id；**没有来源块，没有 `records_verified`**。来源块由它从 `source_evidence(snapshot)` 重算。
2. **`produce_adjust_factors()` 不改。** 没有权息依赖时它照旧在 `_snapshot(rows)` 抛 `snapshot_sha256`（`horizon_adjust_factors.py:156-160`、`:297`），写不出零事件行。v1 的「可选入参携带来源块」作废。
3. **`_store()` 是两条写入路径的汇点**（§2.8），守卫放这里。payload 带 `zero_events`、`basis`、`zero_events_source` 任一键时，下面缺一即拒（`zero_events_registrable_only_by_producer`）：
   - `produced=True`——`register_version()` 走不进来；
   - `_zero_events(payload)` 认定合法；
   - 依赖行里没有 `ex_rights` 行、至少一条 `daily_bar` 行；
   - 库里有对应的完整观察回执（`pipeline_runs` 里 `kind="daily_batch"`、步骤同 S1 的观察步骤、`status="ok"`、`scope_key` 同 S1 的算法，`horizon_adjust_inputs.py:63-69`、`:178-186`），且 `stats.evidence` 等于 `payload.integrity_audit.evidence`、`stats.persisted_receipt` 等于 `zero_events_source.receipt_id`、`stats` 里记的来源证明摘要等于 `payload.integrity_audit.source_attestation.attestation_sha256`。

   守卫只查表对象，不 import `ingest`（§2.8 的分层约束）；观察步骤名与 `scope_key` 的算法（`horizon_adjust_inputs.py:22`、`:54-55`）搬到一个两边都能引用的小模块，免得抄两份。
4. **边界**：这些守卫挡的是「绕开专用入口、拿错参数、自己拼 payload」这类误用；挡不住有库写权限的进程自己造回执行，那属于威胁模型（`docs/threat-model.md`）的范围。读者不因此信任任何一行：读者照旧只认行内一致性与其余判据。

### 3.7 守卫清单

| 风险 | 守卫 | 现状与 S2 |
|---|---|---|
| 截断或低报条数的包被读成「无事件」 | 精确记录数＋整包拒绝 | S1 已有（`gbbq.py:61-68`、`horizon_adjust_inputs.py:39-40`）。S2：`records_verified` 只由专用生产者在重算后写 `true` |
| 部分文件冒充整包 | 来源证明（§3.5）＋完整观察 | S1 只用于撤回（`horizon_adjust_inputs.py:144-145`、`:170-174`），且只查入参等于自哈希。S2：零事件只从「由来源证明授权的完整观察」派生（题⑧）；写入路径再核一次库内回执（§3.6） |
| 今天读到的是旧文件 | 来源证明的 `trade_date`、`acquired_at` | S1 只比读取时刻（§2.9）。S2：取得时刻必须落在锚点日；读取时刻不再是零事件的时效依据 |
| 来源不覆盖该股票 | 北交所拒绝；事件定义；B 类检查 | 北交所：CLI 正则（`cli/daily_adjustment.py:30-32`）＋ `produce_owned_close` 里再拒一次。被跳过的记录不算「无事件」：该码有被跳过记录即拒（题①） |
| 上午零事件、下午登记进事件 | 读者：§2.4 那条检查；生产：两事务之间头集合不变 | 读者侧 S2 使之可达（§5.1 第 6 处）；生产侧 S1 已有（`horizon_adjust_daily.py:100-102`） |
| 旧包盖新包 | 观察时间单调 | S1 已有（`horizon_adjust_inputs.py:152-168`）；零事件的登记走同一把锁、同一条规则 |
| 两个头并存 | 同一个逻辑头 | 两类派生行的 `source_key` 都是 `"cumulative"`（§2.7）；补双向同日取代用例（测试点 8、22） |
| 调用方自己拼零事件 payload | 写入路径守卫 | §3.6 |
| 最后一个事件被撤回 | 时机 | 题⑤ |
| 事件在窗口之外（含已公告未除权） | 定义与检查范围一致 | 题①；读者的检查范围到 `min(coverage_end, anchor)`（`adjustments.py:60`） |
| 停牌、缺 K 线 | 锚点日参考收盘 | `reference_bar_required`；当日没有行情的股票不进 `instruments`（`daily_snapshot.py:311-313`） |
| 晚于截点才登记 | 截点 | `registration_outside_cutoff`（`horizon_adjust_daily.py:86`）；派生事务开头复查时刻（`:94-95`，越界报 `derivation_outside_scope`）、结尾报 `derivation_outside_cutoff`（`:125`）；读者 `available_at <= cutoff` |
| 事件头分叉 | `branches == 1` | S1 已有（`horizon_adjust_inputs.py:75`；读者 `adjustments.py:63-64`） |
| 昨天的零事件序列与今天的并存 | 已终结序列单列；同日重观察取代 | `_ended`（`adjustments.py:86-92`）；`_store`（`horizon_adjust_factors.py:254-261`） |
| 「无事件」被当成默认值到处补 1 | 显式标记＋来源块＋真值表 | §3.4；写入路径守卫（§3.6） |
| 触发没跑，或没在 17:30 前跑完 | 报告分类 | 题⑥⑦：「功能或调度未做」 |
| 冻不上时无声 | 计数与原因码 | 题⑥ |

### 3.8 没有采用的更简单做法

1. **「读者发现没有事件头就直接当 1，不建版本行」**。冻结证明的形状是 `{snapshot_sha256, version_id, version_hash, dependency_ids, factors}`（`adjustments.py:160-166`），`frozen_factors()` 每次读报告都按 `version_id` 复核同一个头（`:211-216`）；没有版本行就没有可复核的证明。这也正是契约禁止的「把空事件集合自动解释为因子 1」（`horizon-inputs-base.md:135`、`:361`）。
2. **「零事件序列跨日复用一份」**。读者三处判据要求序列覆盖到报告锚点日（题④）。
3. **「只删掉 `horizon_adjust_daily.py:105-106` 的提前返回」**。后面六处照拒（§2.3）；而且 `_window`（`horizon_adjust_daily.py:41-59`）的空返回（`:46-47`）排在日历计算（`:56-58`）之前，零事件行会绕过 `window_calendar_incomplete`。
4. **「给 `produce_adjust_factors` 加一个来源块入参」**（v1 的做法）。调用方可以带一个预先写好 `records_verified: true` 的块进来，v1 在 `register_version` 里的拒收管不到这条路径（§2.8）。
5. **「把触发放进 `analyze()`」**（v1 题⑦的选项 C）。时序不成立（§2.10）。
6. **「用文件 mtime 当新鲜度证据」**。复制一份旧文件，mtime 就是现在；`read_gbbq_file` 读到了也只用于防并发修改（§2.9）。
7. **「零事件行用单独的 `source_key`」**。两个头并存，当天冻不上且无报错（§2.7）。

## 4. 八个待裁问题（每题：现状、选项、推荐、依据）

### 4.1 题① 零事件的定义：放行哪几种

**现状**：`_window` 把 §2.2 的四种情形同等处理；`compute_adjust_factors` 在四种下乘积都是 1（`gbbq.py:272`、`:301`，探针 §2.6）；`prepare` 的 qfq 是窗口相对的 `raw(d)×A(d)/A(T)`（`features/pipeline.py:212-221`）。解码器跳过记录时不留痕（`:107-108`），所以今天的生产者分不出 A 与 B。

**选项**

- **选项 1：四种都放行。**（v1 的推荐）定义写成「截至本次观察，序列覆盖范围 `[coverage_start, coverage_end]` 内没有生效权息事件」。判据只有一条：`_window` 的 `selected` 为空。
- **选项 2：放行 A、C；B 不放行；D 按题⑤。** B 保持缺口。要改解码器，让它回报被跳过的记录（§5.2）。
- **选项 3：只放行 A（含 B），C、D 不放行。** 最窄；事件在窗口外的股票继续留缺口。

**推荐：选项 2。待裁定。**

**依据**

1. **B 不等于「无生效事件」。** 被跳过的记录里有扩缩股（category 11/12，按外部实现的算法说明：injoyai/tdx 的算法说明，提交 `2a900068`；category 2/3/5/7/8/9/10 是股本快照，13/14 是权证），它会改变股本并造成价格断续，而契约与 S1 都没有把它当事件；还有 `market` 不是 0／1 的记录（`multi-source-ingest.md:174`）。解码器在跳过之前没有校验过这些记录的代码和日期（`gbbq.py:107-108` 在 `:109-130` 之前）。所以「该码只有被跳过的记录」既可能是无关类别，也可能是一条没被识别的事件。负事实宁缺。
2. A 与 C 的证明强度相同：乘积里只有除权日不晚于当日的事件（`gbbq.py:262`、`:276`），窗口外的事件不进乘积；读者守卫的检查范围也是 `[coverage_start, min(coverage_end, anchor)]`（`adjustments.py:60`），与乘积的范围一致。
3. C 若不放行，缺口多少取决于调用方给的 `start`：窗口越短 C 越多，口径不稳定，而且放掉的是算得对的结果。已公告未除权的事件不阻断放行：它对锚点日及之前的乘积没有作用；除权日到了再按事件序列派生，同日取代见题②。
4. **B 的占比未知，可能不小。** 如果真实文件里多数零事件股票都带其它类别的记录，按选项 2 放行面会偏小，选项 1 的收益反而大。所以裁定前应先做一次只出计数的真实文件核对（§9 第 1 项）：多少码毫无记录、多少码只有非 category 1 记录（按类别分）、多少码有 category 1 事件。本文不假设结果。
5. **要支持 B 须另立一单**：逐类解析、校验、计数，并用外部前复权序列对照证明不影响价格；扩缩股与未知类别不得放行。在那之前 B 一律留缺口，原因码 `zero_event_skipped_records`。
6. 同时带窗口外事件与被跳过记录的（C 与 B 重叠），按 B 处理：先查 B，再判 C（§3.3 第 5、6 条）。

**选别的改哪里**：选项 1 → 去掉 §5.2 的解码器改动与 §3.3 的 B 检查，测试点 4(b)、23 改为断言派生；选项 3 → `_window` 之后另查全历史事件头，测试点 4(c) 改为断言不派生。

### 4.2 题② 序列行用什么键，与 K 的区别

**现状**：事件序列行的 `source_key` 是字面量 `"cumulative"`，`source_version` 与 `payload.snapshot_sha256` 是 K（§2.7）。`source_key` 是 K 的是权息行（`horizon_adjust_inputs.py:130-131`）。派生行的逻辑头含 `source_key`（`horizon_adjust_factors.py:231-233`），`_heads()` 按 `(licence_id, source_key, data_date)` 分区（`:359-362`），同一逻辑头上新内容取代旧内容（`:247-261`）；`_eligible()` 要求相交候选恰好一个（`adjustments.py:100-107`）。05:50 裁定②写的是「快照哈希取 gbbq 快照自身」，早于 06:50 裁定①引入 K；10.2 已把 gbbq 快照哈希放进 `zero_events_source`。

**选项**

- **A：与事件序列行同一个逻辑头。** `source_key="cumulative"`、`source_version=K`、`payload.snapshot_sha256=K`；gbbq 快照哈希只出现在 `zero_events_source.snapshot_sha256` 与 `integrity_audit.evidence`。
- **B：每个快照一个序列。** `source_key`、`payload.snapshot_sha256` 写 gbbq 快照哈希（05:50 裁定②字面）。
- **C：另设零事件稳定键**（对 `{kind: "zero_events", source, code}` 取哈希）作 `source_key`，与事件序列并列。

**推荐：选项 A。待裁定。**（v1 的选项 A 把 `source_key` 也写成 K，是错的；这一版改正。它仍然改变 05:50 裁定②那句话的落点，所以必须裁。）

**依据**

1. B、C 都会让两个头并存：同一天第二次观察换了文件（B），或者上午零事件、下午登记了事件并重派生（B、C）。同一个 `data_date` 下出现两个 `source_key` 不同的头 → `_store` 的取代不发生 → `_eligible()` 因「相交候选不是恰好一个」返回空 → 当天冻不上且无报错。S1 用例 `test_daily_adjustment_s1_pg.py:368-369` 钉着这件事（给当期序列克隆一个别的 `source_key` 的头 → `freeze()` 为空）。
2. A 下零事件序列与事件序列共用逻辑头：同日先后派生互相取代（零事件→事件、事件→零事件都成立，测试点 8、22），始终只有一个头；跨日靠 `_ended`（`adjustments.py:86-92`）退出，与 S1 相同。
3. A 不改读者键：`_capture` 把这一行自己的键传给 `read_adjustment_factors`（`adjustments.py:155`），`_read` 按它过滤（`horizon_adjust_factors.py:444-445`），`frozen_factors` 比的是同一行（`adjustments.py:214`）。
4. `_retired_events()` 比较先后两行的键（`adjustments.py:40-42`）。A 下键相同、不产生豁免，未撤回的事件头照常使读者拒绝——零事件序列不能盖掉未撤回的事件，方向正确。
5. **冻结证明的可复核性不受影响**：`frozen_factors()` 比的是同一行的 `version_id`、`version_hash`、`snapshot_sha256`、`dependency_ids`（`adjustments.py:211-216`）；整份 payload 进 `persisted_receipt`（`horizon_adjust_factors.py:250-252`）与幂等比较（`:256`），gbbq 文件哈希放在 payload 的哪里都防篡改。

**两个键的含义（写进契约）**：`payload.snapshot_sha256` 是累计因子序列的身份键，事件序列与零事件序列都是 K，读者用它对齐同一序列；`zero_events_source.snapshot_sha256` 是这份零事件证明所依据的那一次 gbbq 观察。

**`receipt_id` 与 `declared_records`**（沿 S1，不新设）：`receipt_id` 即 `integrity_audit.source_receipt = horizon_hash_v1(evidence)`（内容寻址回执，裁定③；`horizon_adjust_inputs.py:126`、`horizon_adjust_daily.py:123`），`declared_records` 即 `evidence.declared_records`。读者只做行内一致性核对（§3.4），不回查 `pipeline_runs`。

**选别的改哪里**：B 或 C → §3.2 的键改写；「并存即缺口」成为必然结果，须写明接受，测试点 8、22 改为断言 `freeze()` 为空。

### 4.3 题③ `basis` 落在哪一块

**现状**：派生行 payload 现有键是 `transform_version`、`algo_audit`、`integrity_audit`、`coverage_start`、`coverage_end`、`factors`、`trade_dates`、`snapshot_sha256`、`issues`（`horizon_adjust_factors.py:320-325`），外加 `_store` 追加的 `persisted_receipt`（`:252`）。没有 `basis`。S1 调用时 `algo_audit` 里有 `price_basis`（`horizon_adjust_daily.py:122`）。`validate_payload` 不拒未知键（`horizon_adjust_factors.py:91-117`）。整份 payload 进 `persisted_receipt`（`:250-252`）与幂等比较（`:256`），放哪一块都防篡改。

**选项**

- **A：payload 顶层 `basis: "zero_events"`**，与 `zero_events: true` 并列；读者要求两者同时成立。
- **B：放进算法审计 `algo_audit.factor_basis: "zero_events"`**，与 `price_basis` 并列；payload 顶层不加键。
- **C：不另设字段。** `zero_events = true` 本身就是标注，读者只认一个标记。

**推荐：选项 A。待裁定。**

**依据**：两个裁定都写「`basis` 标注 `zero_events`」，A 是字面落法。它是读者判据的一部分，放在顶层一目了然、用例好断言；两个独立字段可能不一致，所以 §3.4 规定不一致即拒。B 语义上也说得通（因子的依据），但审计对象里「没有声明的 UUID 或时间戳字段」（`horizon_adjust_factors.py:44-46`），判据藏在审计块里不如顶层直观。C 最简单，但少一道自洽检查，且与裁定原文的对应要另写一句说明。有事件的序列行不带 `basis`（S1 已写入的行不动，幂等比较也就不变）。

**选别的改哪里**：只改 §3.2 的 payload 形状与 §3.4 真值表里 `basis` 一栏的取法，测试点 14 的错配用例随之调整。

### 4.4 题④ 一天一份零事件序列，还是沿用一份

**现状**：读者要求序列覆盖到报告锚点日：`row.data_date > days[-1]` 即拒（`adjustments.py:109`）；窗口内每个不早于 `coverage_start` 的交易日都要在 `trade_dates` 里（`:113-116`）；最后一个因子日必须等于锚点日（`:158`）；`frozen_factors` 同理（`:209`）。每次观察的 `obtained_at` 与文件哈希各不相同，`register_rights` 只在取得时间更晚时写新的完整观察回执（`horizon_adjust_inputs.py:178-186`）。

**选项**

- **A：每个交易日派生一份**，与事件序列同节奏。`data_date = coverage_end = 锚点日`，每份绑定当天的一次完整观察；跨日靠 `_ended` 退出，同日重观察靠 `_store` 取代。
- **B：沿用一份，跨日不重派。** 读者要改上面三处判据；并且「今天没有事件」只能靠今天（或更早）的观察证明，沿用旧观察等于用旧证据证明今天。
- **C：派生一份开放覆盖的长序列**（`coverage_end` 写到远期、`trade_dates` 含未来交易日）。因子只能到锚点日（`compute_adjust_factors` 只给窗口内日期，`gbbq.py:275-301`），`adjustments.py:158` 仍然拒；证据问题同 B。

**推荐：选项 A。待裁定。**

**依据**：B、C 都要改 S1 方案 §6「④ 判据不动」与 §7「其余判据一字不改」保下来的读者判据，并且都违反「证据要够新」（调研 §4.2 第 3 项）。A 的代价是每个交易日跑一遍，成本见题⑦。S1 方案 §7 已实测过「同窗口第二天基线不冻」并据此立了跨日规则，零事件序列直接沿用。

**选别的改哪里**：B 或 C 属于改读者键，按 S1 方案 §12 须先报 DECIDE，本文不展开设计。

### 4.5 题⑤ 撤回之后转零事件的时机

**现状**：撤回只在带完整替换证明时发生（`horizon_adjust_inputs.py:144-145`、`:170-174`）。S1 的口径是「最后有效事件被撤回 → 只留撤回或缺口，不重算冻结」（S1 方案 §9 第 6 条），用例 `test_daily_adjustment_s1_pg.py:258-262` 钉着：撤回后派生返回 `None`，当天 `freeze()` 为空。已冻的旧快照不受后来的撤回影响：`frozen_factors` 按当天的截点复核，晚于截点的撤回行不可见（`adjustments.py:211-216`）。同一个逻辑头上，同一天再派生的零事件序列会取代当天的事件序列（§2.7）。

**选项**

- **A：同一次调用内立即转。** 撤回提交后的那个派生事务里未撤回头为空，就派生零事件序列，撤回当天的报告即用全 1。
- **B：写撤回的这一轮不转，下一次观察才转。** `register_rights` 回报本轮写下的撤回头，非空则本轮返回原因码；之后任一次自己没有写撤回的完整观察（同日更晚一次重读，或次日）才派生。
- **C：撤回所在交易日不转，下一交易日起转。** 该码有撤回头的登记时刻（`available_at`）落在锚点日（北京）当天的，一律不派生零事件序列。

**推荐：选项 C。待裁定。**

**依据**

1. 撤回是「负事实」。错了的撤回在 A 下让当天报告把带事件的股票按全 1 冻进去，是错的数；在 C 下只是多一天缺口。S1 在同一处选的就是缺口。
2. B 的保护取决于运行节奏：日批每天只跑一次时 B 与 C 等价；只要有重试或人工重跑，B 就退化成 A（重读一次文件即可翻转当天报告）。C 的判据是纯日期比较，不依赖节奏。
3. C 保留 S1 用例 `test_daily_adjustment_s1_pg.py:258-262` 的原断言，只新增「下一交易日起转」；A、B 要改它。
4. 改期（旧日撤回＋新日登记同事务）不受影响：新日在窗口内就仍有事件，走事件序列，不经过零事件。
5. 代价：正确撤回的股票技术维度多缺一天。撤回本来就少见。
6. **与测试点的关系**：v1 测试点 8 写「事件被撤回后派生出零事件序列」，在 C 下同一天不会发生——撤回当天不转。v2 把这一步改成跨日（测试点 11），测试点 8 只留同日双向取代。

**选别的改哪里**：只改 §3.3 第 7 条、原因码 `zero_event_after_retraction` 的有无、测试点 11 与 `test_daily_adjustment_s1_pg.py:258-262` 的期望。

### 4.6 题⑥ 缺口怎么分类（报告与页面）

**现状**

- 没有行情的股票不进快照的 `instruments`，而在 `omitted` 里带明确原因码（`daily_snapshot.py:311-313` 的 `daily_bars_missing:<code>`，另见 `:307`、`:320`、`:329`、`:336`），并进日批的 issues（`workers/daily.py:179-181`）。
- 因子没冻上的股票在 `instruments` 里但没有 `report_adjustment`：`frozen_factors()` 返回空（`adjustments.py:197-199`），`prepare` 逐日记 `adjust_factor_missing:<date>`（`features/pipeline.py:205-207`）。这个精确码只进求值 gaps，不进报告。
- 报告缺口一律是 `no_source`＋`missing_input_or_warmup`（`dimensions.py:79-82`、`:460`），页面文案「无数据源」「缺少输入数据或历史数据不足」（`gapFields.ts:34`、`DailyDimensions.tsx:13-18`）。`load_inputs` 在快照里找不到该码的 instrument 时走同一个分支（`dimensions.py:201-206`、`:224-228`）。
- `freeze()` 只给异常计数（`adjustments.py:187-191`），「没有版本行」不计数（`:183-184`）；生产侧的 `ValueError` 原因被 CLI 收成一句 `adjustment_inputs_refused`（`cli/daily_adjustment.py:46-48`）。
- `Gap` 只有 `key`、`reason`、`message` 三个字段，模型禁止多余字段（`signals/models.py:72-75`、`:27-28`）。
- 日报 partial 的逐项分类（`cli-queue/done/DAILY-REPORT-NOSOURCE-ROOT-1210/`）把这四项归为「数据没采」；那份分类按根因分成「数据没采／采了没接通／功能没做完／按设计门禁」，没有一项笼统算「不做」。

**选项**

- **A：报告与页面不动**，只补后端可观测性。`freeze()` 对「没有版本行」「被读者否决」分别计数并各记一条日志；生产侧把拒绝原因逐码计数输出（沿 `snapshot_out_of_order` 现在的记法，`horizon_adjust_inputs.py:156-158`）。页面上仍是现在那一句。
- **B：快照里逐只记原因码**，报告与页面细分到原因。`freeze()` 给没冻上的 instrument 写一个拒绝码字段（与 `report_adjustment` 同处，进快照摘要）；报告 `collect` 据此给新的缺口串；前端加文案。
- **C：报告层只分两类。** 「没有行情」与「复权因子未就绪或未通过核验」（v1 的推荐）。
- **D：报告层按成因分类。** 至少四类——没有行情／证明缺失／读者拒冻／功能或调度未做——另设一类「按设计保留」。判别只读快照已有的 `omitted`、库里当日有没有派生行、当日批量回执的逐码结果；不改快照形状，不动 `GapReason`；前端 `GAP_ISSUE` 加五条文案。

**推荐：D；并且无论选哪个都做 A 里的计数与日志。待裁定。**

| 类 | 缺口串（`message` 冒号后） | 判别（从上到下，取第一个命中） | 页面文案 |
|---|---|---|---|
| 没有行情 | `adjust_no_bars` | 该码在快照 `omitted` 里（`daily_bars_missing`、`daily_bars_not_final`、`daily_bars_after_asof`、`owned_snapshot_licence_unbound`、`security_board_missing`，`daily_snapshot.py:307-336`），或不在 `instruments` 里 | 没有行情：当日没有可用的最终日线 |
| 读者拒冻 | `adjust_reader_refused` | 库里有该码当日的派生行（`data_date` 等于锚点日、截点前可见），快照里却没有冻结证明 | 读者拒冻：复权证明未通过核验 |
| 证明缺失 | `adjust_proof_missing` | 当日批量回执里该码的原因属于证明类：来源证明缺失、过期或与文件不符；没有完整观察；该码有被跳过的记录；坏包 | 证明缺失：无事件的证明不具备 |
| 按设计保留 | `adjust_held` | 当日批量回执里该码的原因属于设计类：北交所、撤回当天、不在本人宇宙、缺参考收盘或日历 | 按设计保留缺口 |
| 功能或调度未做 | `adjust_not_run` | 其余：当日没有批量回执，或回执显示批处理整体失败、没轮到该码、超过了 17:30 | 功能或调度未做：当日没有跑复权放行 |

**依据**

1. 05:50 裁定②要求「不完整时仍保持缺口、报明确缺口码」。生产侧的码 S1 已有（`truncated_file`、`unproved_frame_count` 等），缺的是把它们带到能看见的地方，而不是收成一句。
2. **C 的两类不够。** 「复权因子未就绪或未通过核验」把「功能没做完」「证明缺失」「读者拒冻」混成一句，与 ROOT-1210 逐项分类的口径不一致。D 把三者分开。合入代码之后、触发上线之前的那段时间，四项显示的是「功能或调度未做」，如实。
3. **D 不改快照形状。** 逐码判别只读三样：快照的 `omitted`（`load_inputs` 的循环里已在手边，`dimensions.py:175`）；`horizon_input_versions` 一次带索引的存在性查询（同 `freeze()` 的探查，`adjustments.py:176-179`，加 `data_date` 等于锚点日）；`pipeline_runs` 一次回执查询（同 `daily_bars_ready()` 的读法，`daily_snapshot.py:79-117`）。只在这四项为空时才查。
4. `reason` 仍是 `no_source`（枚举不动），分类靠 `message` 里的缺口串。页面上的「（无数据源）」后缀对这五类去掉，所以页面上不再出现笼统的「无数据源」。
5. 细原因（具体原因码）不进缺口：`Gap` 只有三个字段且禁止多余字段（见本节现状）。细原因在批量回执的逐码结果里；按原因的计数进日批输出的 issues（§5.5）。
6. B 的「没有版本行」会给每只股票都写标记（合入后、日批跑起来之前所有股票都是这个状态），等于改了快照 instrument 的形状（`_instrument`，`daily_snapshot.py:174-191`）与契约 `daily-snapshot-from-bars.md`。而生产侧的原因发生在建快照之前，B 也带不到报告里，除非另存回执。
7. 契约 `horizon-inputs-base.md:320` 写了「不新增错误码」，那一句属于正式重跑闸门（该文件 §6）；S2 不动闸门（§8），新增的缺口串只在日报缺口里。

**选别的改哪里**：选 A → 去掉测试点 18；选 B → §6 契约同步多一行，§5 多一处 `freeze()` 写标记，测试点 18 改为断言原因码；选 C → §5.6 并回两类，测试点 18 改回两类。D 里把第五类并入第二类也可以，但北交所会显示成「证明缺失」。

### 4.7 题⑦ 谁来触发、截点与全池每天一遍的成本

**现状（读码、探针与一次性库实测）**

- 入口只有单码 CLI：`python -m app.cli.daily_adjustment --owner --code --start --snapshot [--complete-sha256] --apply`（`cli/daily_adjustment.py:16-50`），没有登记进 `COMMANDS`（`cli/__main__.py:28-48`），没有调度。**仓内没有任何调度调用 S1 的入口**：`produce_owned_close` 只有这个 CLI 调。也就是说，有事件股票的四项今天同样不会每天自动有来源。
- **每次调用都整包解码一次**（`cli/daily_adjustment.py:34`）。五批合成文件实测（全零密钥表、本机）：5 万条中位 0.58 秒（0.56–0.59）、19.5 万条 2.32 秒（2.27–2.34）、40 万条 4.79 秒（4.70–4.91），每种大小各解码 5 次；约合每条 12 微秒，随条数线性。真实文件的条数没有核。
- **回报被跳过记录的代价**（原型）：20 万条的混合文件（一半是事件、一半是被跳过的记录），每多收集 10 万条被跳过记录约 48 毫秒。跳过记录的代码在解密后读得出来。
- **每码成本**（一次性库实测：本机 Docker 里的临时 PostgreSQL、5 个虚构码、30 个会话的窗口、5 批）：S1 事件路径每码中位 26 毫秒（10 次，23–44 毫秒），每次 26–29 条 SQL；空包路径（只登记、不派生）每码中位 14 毫秒（15 次，13–81 毫秒），每次 16 条 SQL；5 只码一批 0.09–0.16 秒。零事件路径尚未实现，按「登记＋一次 `_store`」估计与事件路径同量级。
- 按此估算：300 只约 8 秒（派生）加一次解码 2.3 秒；50 只约 1.3 秒加 2.3 秒。
- **「全池」是本人宇宙**：合格持仓 ∪ 本人有效自选里的在市股票（`marketdata/daily_bars.py:976-1011`）；不在宇宙里的码被 `owned_scope_required` 拒。N 是几十到几百，不是全市场。
- **窗口在 17:30 之前**（§2.10）：可用的时间是「收盘批次完成之后、17:30 之前」。例行本人日线收盘批次在 17:15 起才受理（`benchmark_before_report`，`ingest/daily_bars_schedule.py:20-22`；`ingest/benchmark_close.py:96-114`）。换成丹佛时间是凌晨 2:15–2:30，人工每个交易日触发不现实。
- 日报的 owned 快照由日批构建（`workers/daily.py:176-181`，另一路 `:114-117`），构建时才冻结（`daily_snapshot.py:362-373`）；日批排在 17:30 之后（§2.10）。
- `--complete-sha256` 是人工给的参数：「只收经核实的完整替换回执摘要」（`cli/daily_adjustment.py:22-24`）。零事件不再收它（§3.5）。
- 窗口起点 `--start` 也是人工给的。它必须不晚于日报快照的第一个会话，否则 RSI 出不来（探针 §2.6：`prepare` 要求窗口内收盘价全部非空，`features/pipeline.py:248`；快照会话从宇宙内最早一根日线起算，`daily_snapshot.py:353-356`）。
- **pytdx 不在依赖清单里**，worker 进程里装没装没有核（§2.11）。
- **存储**：每天每码一行，payload 文本实测约 1.26 KB 加每个交易日 47 字节（60 日 4.1 KB、250 日 13.0 KB、500 日 24.8 KB、1250 日 60.0 KB、2500 日 118.8 KB）。年增量（文本上限）≈ N × 250 ×（1.26 KB ＋ 47 B × W），W 是窗口里的交易日数：N=300 时 W=250 约 0.98 GB／年，W=1250 约 4.5 GB／年。W 随本人最早一根日线到锚点日的年数增长；jsonb 与压缩后的实际占用未测。事件序列行（S1）是同一形状，增长相同。

**选项**

- **A：沿用单码 CLI，外部循环。** 脚本对宇宙逐只调用。耗时约 2.3 秒 × N：50 只约 2 分钟，300 只约 12 分钟，占掉窗口的大半到全部。
- **B：只做批量入口，触发另单。** 同一进程读包、解码一次，逐码各走两个事务。代码合入后缺口不会自动消失；「每天有来源」须另立一单。
- **C：并入日批，在 `analyze()` 建快照之前跑一遍。**（v1 的推荐之一）**时序不成立**：`analyze()` 排在 17:30 之后，S1 从 17:30 起拒登记（§2.10）。
- **D：批量入口＋17:30 前的触发槽位＋失败降级＋验收，作为一个交付闭环。** 拆成三个工作包 S2-C、S2-S、S2-T（§10），分 PR、同一件事；闭环完成前只报「代码就绪」。

**推荐：D。待裁定。**

**依据**

1. A 在 N 超过几十只时赶不上收盘批次之后剩下的时间，而且每只重复解码同一份文件。
2. B、D 的批量入口固定开销是一次解码，其余与 N 成正比，是秒级（上面的实测）。
3. **只做 B，或者只合入代码，缺口不会自动消失。** 能让它每天发生的是调度；调度又只在来源证明到位时才有东西可派生。所以「是否消除现象」取决于这一题与题⑨的裁定，而不只取决于代码。
4. **触发必须是 17:30 前的独立槽位**（§5.5）：`analyze()` 太晚，冻结只认 17:30 前可见的行（§2.10）。
5. **这个槽位同时服务 S1。** 有事件股票的四项要每天有来源，靠的也是它；它不是零事件专用的开销。
6. **降级**：任何一步失败，日报照出，缺口保留并归入对应类别（§5.5）。
7. **验收**：三道硬门加连续若干个交易日（§10）；做不到就只报「代码就绪」。
8. `--start` 的缺省取法是为了 RSI：取宇宙内最早的最终麦蕊日线日，序列就能覆盖快照的全部会话；日历覆盖不到那么早时报 `window_calendar_incomplete`，由操作者显式给 `--start`。

**选别的改哪里**：选 A → 去掉测试点 17，另立「外部循环脚本」一单；选 B → §0 的「能否消除现象」写成「代码就绪；每天有来源需另单 X」（X＝S2-S＋S2-T），§10 去掉 S2-S、S2-T，测试点 25 删除；C 不作为选项。

### 4.8 题⑧ 零事件派生是否必须带完整替换证明

**现状**：05:50 裁定②的字面是「gbbq 快照完整（记录数校验通过）才可派生」，10.2 的 `records_verified` 也定义为记录数校验。S1 只对**撤回**要求完整替换证明，登记事件不要求（`horizon_adjust_inputs.py:170-178`）；完整观察回执也只在带了证明时才写（`:178-186`）。证明本身只是入参等于文件自哈希（§2.9）。调研 §4.2 把完整替换证明列为四类证据之一。

- **选项 1：只要求记录数校验**（裁定字面）。没有来源证明也能派生零事件序列；`receipt_id` 只是内容哈希，库里没有对应的观察回执行。
- **选项 2：还要求完整观察**（与撤回同门槛）。`registered.complete_observation_id is not None` 才派生；`receipt_id` 对应库里一条 `status="ok"` 的观察回执。

**推荐：选项 2。待裁定。** 另有一条不是选项、是阻断 3 的处置：无论选 1 还是 2，「完整观察」必须由来源证明授权，不能由调用方传入的自哈希授权（§3.3 第 2 条、§3.5、§3.6）。它写进方案正文，不随本题的裁定变化。

**依据**：零事件与撤回是同一类判断，都靠「记录不在包里」这个负事实。一个格式完好但只含部分股票的文件，记录数校验挡不住，却足以把有事件的股票读成零事件，冻进去的是错的数；S1 正是因此只让带证明的快照撤回。读者只核对行内一致性（§3.4），所以「库内确有可信观察」必须由写入路径核实（§3.6 第 3 条）。

与题⑦的关系是双向的：没有可信证明，人工和日批都不能放；没有调度，合格的证明也不会每天被消费。代价是日批必须每天拿得到来源证明，与题⑨绑在一起。

**选别的改哪里**：选 1 → 与反证阻断 3 相悖（没有完整替换证明，部分文件足以把有事件的股票读成零事件），须由裁定人明示接受；§3.3 第 2 条删去，测试点 5 改为断言「不带证明也派生、`records_verified` 为真」。

### 4.9 题⑨（v2 新增）来源证明由谁、经什么通道安装

**现状**：仓里没有取 gbbq 的网络代码，文件由通达信客户端或人工放进本机（§2.9）。受保护挂载上的回执须由运维侧以 root 安装；应用进程装不了，也不该装（`master/daily_delivery.py:1-6`）。通达信权息数据有没有可编程取数的发布入口、是否带发布时间、是否每个交易日发布——**本文没有核，不假设它存在**。

**选项**

- **R1：运维侧取数代理。** 每个交易日在 17:30 前从通达信的发布通道取包，核对后把包与来源证明回执装到受保护挂载。证据最强：`channel` 与 `acquired_at` 来自真实取数，`published_at` 可取响应头或包内时间；可以全自动。前提是先核实发布通道；新增对外访问端点属 DECIDE（是否须用户本人批准，由编排者定）。
- **R2：操作者侧每天装回执，文件仍来自通达信客户端。** 不新增外部访问；回执由人工或主机上的计划任务以 root 安装。独立性够（派生调用方给不出），但每个交易日要有人；且客户端目录里的文件被旧文件覆盖时，回执只能转述文件时间，属于旁证（契约 `multi-source-ingest.md:224` 的说法）。
- **P：库内取数回执。** 应用里加一个取数步，取数时把响应的状态、长度、`Last-Modified`、取数时刻写进 `pipeline_runs`；派生前核库内取数回执（同 `daily_bars_ready()` 信收盘批次的回执，`daily_snapshot.py:79-117`）。可以全自动，不需要 root；独立性弱一档，因为回执是应用进程自己写的。同样要外部访问授权。
- **N：不建来源证明。** 零事件永远留缺口，日报归「证明缺失」；本方案只到代码就绪。

**推荐：读口按受保护回执实现（R1、R2 共用同一个读口）；通道以 R1 为目标，R2 只作验收演练；两者都没有批准时按 N 如实报「代码就绪」。待裁定。**

**依据**

1. 受保护回执是仓内已有的做法，语义正是「不是 API 字段、不是环境变量、不是测试断言」（§2.9）；派生进程造不出它，所以满足阻断 3 的「独立可信来源」。
2. R1 的通道事实未核，列为 S2-S 的第一件事（只读调研，可交 ai.2）。核实之前，S2 不能承诺「每天自动有来源」。
3. R2 能把闭环走通、把 B 类占比量出来，但靠人，不能作为长期状态；验收记录里要注明是人工日。
4. P 的改动面更大（新的出网端点、出网管控、配额、回执），而且「自己取、自己证」，除非 R1 的通道事实核实后发现受保护挂载方案不可行，否则不优先。

**选别的改哪里**：选 P → §3.5 的读口换成库内查询，§3.6 第 3 条多核一条取数回执，测试点 19、20 改写；选 N → §10 去掉 S2-S，§0 结论改为「只到代码就绪」。

## 5. 读者与生产改动点

### 5.1 读者六处

§3.4 的判据函数是唯一的真相，六处都调它。

| # | 位置 | 改法 |
|---|---|---|
| 1 | `features/horizon_adjust_factors.py::_snapshot` `:156-160` | 没有 `ex_rights` 依赖时：payload 经 `_zero_events()` 认定合法 → 返回 `payload["snapshot_sha256"]`；否则照旧抛 `snapshot_sha256`。入参多带 payload |
| 2 | `_check_materials` `:181-183` | `:183` 把 payload 传给 `_snapshot`，相等检查原样成立；后面的参考收盘、日历检查与事件循环不动，零事件行返回空映射 |
| 3 | `_store` `:243` | `max(..., default=<trade_dates[-1]>)`；锚点日不晚于今天已由 `:242` 保证 |
| 4 | `_event_visibility` `:376-385` | 代码不改；第 1、2 处放行后它自然返回空映射而不是 `None` |
| 5 | `_read` `:460` | 零事件行按「事件集为空」进入取因子分支。**只对日报冻结路径开放**：`_read` 加一个缺省关闭的关键字，只有 `read_adjustment_factors`（`:406-411`，`_capture` 是它在 app 里的唯一调用方）打开；正式重跑闸门走的 `_window_gaps`（`:544`）不打开，零事件行在那里仍是缺口 |
| 6 | `reports/adjustments.py::_materials_current` `:51-56` | 零事件行的 `source` 取自 `zero_events_source["source"]`，跳过 `len(sources) != 1`；`:66-71` 对零事件行不给 `_retired_events()` 豁免 |

另加 `_store()` 开头的写入守卫（§3.6）。`register_version()` 不另加判断：它经 `_store`、`produced=False`，带标记的 payload 自然被拒。

**不改的**：读者键、取代语义、`_eligible()` 其余判据、`_capture()` 四项、`frozen_factors()`、`_retired_events()` 本身、`register_version()` 对既有输入的拒绝；**`produce_adjust_factors()` 整个函数不改**。

### 5.2 生产

| 位置 | 改法 |
|---|---|
| `ingest/gbbq.py::decode_gbbq` `:104-108` | 跳过照旧，但把每条被跳过记录的 `(market, raw_code, category)` 交给一个可缺省的收集器；`decode_gbbq` 的签名与返回值不变（`read_gbbq_zip`、`cli/tb143_export.py:93` 不受影响）。归属规则：`raw_code` 去掉 NUL 后是 6 位 ASCII 数字 → 记到这 6 位数字名下，按类别计数（不看 `market`，宁可多归）；否则记为「无法归属」。取决于裁定① |
| `ingest/gbbq.py::BareGbbqSnapshot` `:41-47` | 加一个带缺省值的字段 `skipped`（按码、按类别的计数，与无法归属的计数）。缺省值表示「未知」，未知按「有」处理，不派生；S1 用例按位置构造的 5 个实参照旧可用（`test_daily_adjustment_s1_pg.py:64-65`）。`read_gbbq_file`（`gbbq.py:69-72`）总是填它 |
| `ingest/horizon_adjust_daily.py::_window` `:41-59` | 把会话与日历的计算（`:56-58`）提到空返回之前，零事件时同样报 `window_calendar_incomplete` |
| `ingest/horizon_adjust_daily.py::produce_owned_close` `:103-106` | `selected` 为空不再直接 `return None`，改走零事件分支：按 §3.3 逐条检查 → 取锚点日参考收盘（`_bars`，`:62-74`）→ `register_reference_close`（`:115-116`）→ 调专用生产者。不带来源证明时结果与今天相同（`None`）。原因码由并列的新入口带出（返回值多一个原因字段）；`produce_owned_close` 的签名与返回类型不变，内部调新入口 |
| `produce_owned_close` 开头（`horizon_adjust_daily.py:77-89`） | 加一条：代码以 `.BJ` 结尾即拒（`adjustment_unsupported_identity`）。CLI 的正则（`cli/daily_adjustment.py:30-32`）只护住 CLI 这一个入口，批量入口和触发槽位都走 `produce_owned_close` |
| `features/horizon_adjust_factors.py` 新函数 `produce_zero_event_factors()` | 入参：快照、来源证明值对象、窗口、锚点日那条日线的版本行 id。自己重算 `source_evidence`、自己拼 payload（§3.2），调 `_store(conn, …, trade_dates[-1], "cumulative", K, transform_version, payload, rows, None, produced=True)`——与 `:326-327` 同一组键 |
| `features/horizon_adjust_factors.py::_store`（`:226` 起） | 写入守卫（§3.6）。生产者与守卫之间对「库内观察回执」的核对做两次：专用生产者做一次（§3.3 第 2 条），`_store` 再做一次，后者才是对直接调用者的防线 |
| `ingest/horizon_adjust_inputs.py::register_rights` `:135-189`、`RegisteredRights` `:26-30` | ① 多一个可缺省的入参 `attestation`：带了它才把来源证明摘要记进完整观察回执的 `stats`；`complete_sha256` 入参与 S1 行为不变，只管撤回，不再能给零事件授权。② 回报本轮写下的撤回头（题⑤的 C 要用）。不加表、不加列；`stats` 只在带 `attestation` 时多一个键 |

**`records_verified` 何时为真**：只由专用生产者在 `source_evidence()` 通过（`horizon_adjust_inputs.py:38-47`）、来源证明核对通过、库内观察回执核对通过之后写 `true`。读者见到 `true` 即信任其「已重算」，另做行内一致性核对（§3.4）。

### 5.3 来源证明读口（v2 新增；取决于裁定⑨）

| 位置 | 改法 |
|---|---|
| `ingest/gbbq_source.py`（新模块，名字可由实现人调整） | `read_source_attestation(path, now) -> SourceAttestation | None`，读法照 `read_grant`（`master/daily_delivery.py:59-106`）。放在 `ingest` 下，不进 API 链 |
| `app/config.py` | 两个键：来源证明目录、gbbq 文件路径。形状沿 `daily_bars_source`（`:529`），缺省关闭 |

### 5.4 原因码（名称可由实现人调整，语义不可）

| 码 | 出现在 | 含义 |
|---|---|---|
| `zero_event_source_attestation_missing` | 生产／批量 | 读不到来源证明：没有、属主或权限不对、字段不全、已过期（§3.5）。取决于裁定⑨ |
| `zero_event_source_attestation_mismatch` | 生产／批量 | 来源证明与手里的快照对不上：哈希、字节数、声明条数、锚点日 |
| `zero_event_source_stale` | 生产／批量 | 来源证明的 `trade_date`、或取得时刻的北京日期，不是锚点日；或取得时刻不早于 17:30 |
| `zero_event_requires_complete_observation` | 生产 | 没有由来源证明授权的完整观察（取决于裁定⑧） |
| `zero_event_observation_receipt_mismatch` | 生产／`_store` | 库内观察回执与 payload 的证据或来源证明摘要不符 |
| `zero_event_skipped_records` | 生产 | 该码有被跳过的记录，即情形 B（取决于裁定①） |
| `zero_event_skipped_unattributable` | 批量 | 文件里有无法归属的跳过记录，全池不派生（取决于裁定①） |
| `zero_event_after_retraction` | 生产 | 锚点日当天登记过撤回头（取决于裁定⑤） |
| `adjustment_unsupported_identity` | 生产／CLI | 北交所或身份不符（S1 已有，S2 多一处检查） |
| `zero_events_flag`、`zero_events_source`、`zero_events_attestation`、`zero_events_inconsistent`、`zero_events_factor`、`zero_events_dependency` | 读者 | 认定失败的六类：标记不全、来源块不全或未验证、来源证明块不合法、与审计对不上、因子非全 1、依赖自相矛盾 |
| `zero_events_registrable_only_by_producer` | `_store` | 带零事件标记的 payload 过不了写入守卫 |
| `derivation_outside_cutoff` | 生产／调度 | S1 已有；在调度里表示 17:30 前没轮到这一码 |
| `daily_adjustment_batch_failed` | 调度 → 日批输出 | 批处理整体失败（§5.5） |

沿用的 S1 原因码不重复列（`truncated_file`、`unproved_frame_count`、`snapshot_out_of_order`、`reference_bar_required`、`window_calendar_incomplete`、`owned_scope_required`、`registration_outside_cutoff` 等）。日志只记码与计数，不记 payload 内容，也不出现代码与用户标识（沿 `adjustments.py:187-191` 与 S1 用例 `test_daily_adjustment_s1_pg.py:601-614`、`:500` 的规矩）。

### 5.5 入口、调度与降级（取决于裁定⑦）

**批量入口**：`python -m app.cli daily-adjustment --owner <uuid> [--start <date>] --apply`，登记进 `COMMANDS`（`cli/__main__.py:28-48`）。**不收 `--snapshot`，不收 `--complete-sha256`**：文件路径与来源证明目录取自配置。逐码各走两个事务，一码失败不影响其他码，末尾按原因计数，结果写进库内批量回执。单码 CLI 保留不动（S1 行为，只管事件与人工撤回；没有来源证明，它写不出零事件行）。

**批量回执**：`pipeline_runs` 一行——`kind="daily_batch"`、`step="daily_adjustment.batch"`、`run_date=锚点日`、`status` 取 `ok`／`partial`／`failed`（都是表上已有的取值，`db/tables/realtime.py:307-308`，不需要迁移），`stats` 里放用户标识、逐码结果（事件序列／零事件／原因码）、按原因的计数、来源证明摘要。日批读库内回执当证据有先例（`daily_snapshot.py:79-117`）。

**触发槽位**（S2-T）：

- worker 的钟点计划（`workers/jobs.py:557`）里加一个任务，排在 17:15 的窗口，与收盘批次同窗（`:129`、`:566-574`）。任务签名沿 `daily_bars_fetch_task`（`marketdata/daily_bars.py:1350-1357`）：用户参数为空时对全部用户。
- 任务按人执行：先等本人当日收盘批次就绪（`daily_bars_ready()`），就绪后跑批量入口；**17:30 减安全余量为截止**，没轮到的码记 `derivation_outside_cutoff`。等待不得长阻塞心跳（实现时核对 worker 的并发与超时设置，可用既有的延迟唤醒，`ingest/daily_bars_schedule.py:38-58`）。
- 受配置开关控制，缺省关闭。
- 为什么不能放进 `analyze()`：§2.10。

**降级**（任何一种都不阻断日报：日报照出，缺口保留，类别如实）：

| 情形 | 处置 | 日报类别 |
|---|---|---|
| 来源证明缺失、过期或与文件不符 | 整批不派生，回执记原因 | 证明缺失 |
| 坏包、读文件失败 | 同上 | 证明缺失 |
| 单码异常 | 记数，继续下一码 | 按该码的原因 |
| 17:30 前没跑完 | 余下的码记 `derivation_outside_cutoff` | 功能或调度未做 |
| 任务整体失败，或没被排进计划 | 没有回执，或回执为 `failed` | 功能或调度未做 |
| 开关关闭 | 不跑 | 功能或调度未做 |

按原因的计数进日批输出的 `issues`（沿 `workers/daily.py:128-130` 的记法），逐码原因在批量回执里（题⑥）。

**运行环境**（S2-T 的前置）：pytdx 进依赖清单与镜像（§2.11）。

### 5.6 报告分类（取决于裁定⑥）

| 位置 | 改法 |
|---|---|
| `reports/adjustments.py` 新函数 `adjustment_gap_class()` | 按 §4.6 的判别表返回缺口串；入参是连接、用户、证照、代码、锚点日、截点。两次查询：当日派生行的存在性、当日批量回执 |
| `reports/dimensions.py::load_inputs` `:148-261` | 多记两样：该码在 `omitted` 里的条目（`body` 在 `:175` 处已在循环里）；这四项在锚点日为空时调用上面的函数，结果放进返回值 |
| `reports/dimensions.py::collect` `:447-460` | 四项里值为空、且上面有结果 → `missing(key, <缺口串>)`。`f.close_qfq` 有值而 `f.rsi14` 为空（warmup 或平直序列，`:240-243`）照旧 `missing_input_or_warmup` |
| `reports/adjustments.py::freeze` `:181-191` | 「没有版本行」「没冻上」「异常」三个计数各记一条日志（A 项，无论选哪个都做）；日志只记计数 |
| `features/daily/gapFields.ts:32-42` | `GAP_ISSUE` 加五条文案（§4.6 表的右列） |
| `features/daily/DailyDimensions.tsx:13-18` | `gapText` 对 `adjust_` 开头的缺口串不加「（无数据源）」后缀 |
| `schemas/enums.py:293-301`、`signals/models.py:72-75` | **不改**（`GapReason` 与 `Gap` 的形状都不动） |

## 6. 契约同步（随 S2 实现 PR 一起提；每条取决于对应题的裁定）

| 文件:行 | 现在的话 | S2 改什么 |
|---|---|---|
| `docs/contracts/horizon-inputs-base.md:135`（§3.1 payload 表） | 「…纯合成明确 synthetic，不把空事件集合自动解释为因子 1」 | 加限定：零事件序列必须显式标 `zero_events`、`basis` 与 `zero_events_source`，读者只认显式标记，仍不自动解释（题②③） |
| 同文件 `:93`（§2 A1-3） | 「…缺因子不补 1，返回 `adjust_factor_missing:<date>`」 | 把两种「缺」分开写：**未知缺因子**（事件集未知或不全）保持缺口、不补 1；**空乘积**（已证明覆盖范围内无生效事件）的因子 1 是乘积结果，按 §3.1 零事件序列登记，不属于补 1（题①） |
| 同文件 `:361`（§7.1 第 1 条） | 「不得无条件装载空因子列表」 | 补一句：零事件序列的 `factors` 逐交易日显式为 1，不是空列表；正式重跑闸门不在本次放行范围 |
| 同文件 `:165-284`（§3.4 键名表） | 没有三个新键 | 加 `zero_events`、`basis`、`zero_events_source` 三行与 `integrity_audit.source_attestation` 一行，并写明：派生行的 `source_key` 是 `"cumulative"`；`payload.snapshot_sha256` 是累计因子序列的身份键（事件序列与零事件序列都是 K）；`zero_events_source.snapshot_sha256` 是这份零事件证明所依据的那一次 gbbq 观察；`records_verified` 的范围（§3.2）（题②⑨） |
| 同文件 `:224`、`:320`、`:333` | 「允许 []，表示无因子，不得解释为 1」「不新增错误码」「空序列均无可用因子并保留缺口」 | **不改**。前两句正是 S2 逐日写 1、不动闸门的依据 |
| `docs/contracts/multi-source-ingest.md:74`、`:77` | 「最早交易日因子为 1（…「未验证」）」；北交所不补 1 | **不改**。空乘积为 1 是代数事实（探针 §2.6：事件集为空时乘积恒为 1），零事件行不依赖这句连乘公式已被验证；连乘的验证状态仍以这句自带的「未验证」标注为准。北交所保持缺口 |
| 同文件 `:174` | 「其他 market（含北交所）、category 不为 1：跳过」 | 加半句：被跳过的记录须按码、按类别回报；零事件放行遇到该码有被跳过的记录即拒（题①） |
| 同文件 `:176` | 「截断、包 sha256 与清单不符：整包拒绝」 | 补一句：日批的「清单」是当日来源证明回执（§3.5）；调用方传入的文件自哈希不算清单（题⑧⑨） |
| `docs/contracts/trading-calendar-exrights.md:35`、`:47`、`:63`、`:70` | 缺因子不补 1；北交所保持缺口 | `:35`、`:70` 各加半句区分「缺因子」与「已证明无事件」；`:63` 北交所一句不动 |
| `docs/contracts/daily-snapshot-from-bars.md:72`、`:96` | owned 快照不写 factors；缺因子走 `adjust_factor_missing` | **不改**（求值路径不变；题⑥选 D 不写 instrument 字段）。日批输出多几条 `issues` 串，按该契约对 issues 的现有约定处理（实现时核对） |

## 7. 测试点

虚构码 999991–999995；沿用 `tests/backend/unit/test_daily_adjustment_s1_pg.py` 的夹具与 `produce`／`freeze` 两个辅助函数。零事件用例另加一个辅助函数：它多带一份伪造的来源证明回执（属主与权限的伪造写法沿 `tests/backend/unit/test_daily_bars_grant_and_trade_date_t_t73b.py:236-276`），并调并列的新入口。

1. **零事件正例。** 当日来源证明、由它授权的完整观察、包里没有该码 → 返回一个版本行：`payload.zero_events is True`、`basis == "zero_events"`、来源块五键齐且 `records_verified is True`；`integrity_audit.source_attestation` 五键齐；`factors` 条数等于 `trade_dates`、每项 `value == "1"`；**`source_key == "cumulative"`、`source_version == payload.snapshot_sha256 == K`**（取决于题②）；真实文件哈希只出现在 `zero_events_source.snapshot_sha256` 与 `integrity_audit.evidence.gbbq_snapshot_sha256`，两处相等；`dependency_ids` 只有锚点日那条 `daily_bar`；`_intact` 成立；`scope == "per_licence"`。`freeze()` 得到四键加 `factors` 的证明，`version_id` 是这一行；`load_inputs` 的 `f.close_qfq`／`f.high_qfq`／`f.low_qfq` 等于原价。
2. **不是补 1。** `payload.factors` 非空且逐日为 1；把同一行克隆成 `factors == []` 后 `freeze()` 为空。`prepare` 对空因子列表全空的行为由既有 `test_missing_factor_stays_gap_not_one` 继续钉住。
3. **未标记的空依赖仍拒（负例）。** 既有 `test_registration_rejections` 不改不回退；另加一例：带 `zero_events` 标记走 `register_version` 被拒（`zero_events_registrable_only_by_producer`），仍无 `adjust_factor` 行。
4. **四种情形**（取决于题①）。(a) 包里没有该码 → 派生。(b) **断言不派生**，不随裁定：只有 `category=2` 的记录（夹具的 `record(..., category=2)`）→ 原因码 `zero_event_skipped_records`；换成 category 11、12 与一个未知类别各一次 → 同样不派生。(c) 事件除权日早于 `start`，以及除权日晚于锚点日 → 派生；晚于锚点日的那条事件头不使读者拒绝；带窗口外事件、同时带被跳过记录 → 不派生。(d) 最后一个事件被撤回 → 与测试点 11 合并断言。
5. **完整性门槛（负例，取决于裁定⑧）。** 没有由来源证明授权的完整观察 → 不派生、无版本行、`freeze()` 为空、原因码 `zero_event_requires_complete_observation`。S1 的四种坏包（`:285-293`）照旧整包拒绝。
6. **北交所仍是缺口（负例）。** `999991.BJ` 走 CLI 与 `produce_owned_close` 都被拒，无任何行；`compute_adjust_factors` 的 `.BJ` 分支不变。
7. **截点内出现事件头（必加）。** (a) 零事件序列派生后，同日截点前用 `register_rights(complete_sha256=None)` 再登记一条窗口内事件 → `freeze()` 为空；(b) 该事件登记晚于 17:30 → 当天仍冻上，次日不冻；(c) 事件的除权日早于 `coverage_start` 或晚于锚点日 → 不影响；(d) 事件头分叉 → 不冻；(e) 只有撤回头 → 照常冻上。
8. **同日双向取代**（取决于题②）。(a) 零事件→事件：上午零事件序列，下午截点前登记进一条窗口内事件并重派生 → 只有一个头，冻上的是事件序列，因子不全为 1。(b) 事件→零事件：同一天第二次派生把 `start` 挪到全部事件之后（情形 C）→ 只有一个头，冻上的是零事件序列，因子全为 1。(c) 两步里先后两行的 `source_key` 都是 `"cumulative"`，后一行的 `supersedes_id` 是前一行的 id。(d) 同一个观察时间重放 → 返回同一个版本行。撤回之后的转换不在这里，见测试点 11（v1 把它写在这里，与题⑤的推荐冲突）。
9. **观察时间单调。** 迟到旧包（取得更早、带事件）报 `snapshot_out_of_order`，零事件序列照常冻上。
10. **跨日**（取决于题④）。D1 零事件序列冻上；D2 带当日来源证明的新观察派生出 D2 序列 → D2 冻上，D1 仍用 D1 的证明；D2 没有派生 → D2 为空，D1 不受影响。
11. **撤回后转零事件的时机**（取决于题⑤）。按推荐 C：撤回当天 → 不派生，原因码 `zero_event_after_retraction`，`freeze()` 为空（S1 用例 `:258-262` 的原断言）；下一交易日带当日来源证明再跑 → 派生出零事件序列并冻上。
12. **参考收盘与日历守卫照旧（负例）。** 锚点日无最终麦蕊行 → `reference_bar_required`；日历缺一天 → `window_calendar_incomplete`（零事件时现在也会算到）；登记晚于 17:30 → `registration_outside_cutoff`；不在本人宇宙或无活跃证照 → `owned_scope_required`。
13. **回滚（事务）。** 在零事件分支里注入异常 → 没有 `adjust_factor`、没有新 `daily_bar` 行，完整观察回执保留；去掉注入重跑成功。两会话负例：提交前另一会话 `freeze()` 为空，提交后才有证明。
14. **读者真值表（负例）。** 对 §3.4「拒」的每一行造一条克隆行：`zero_events: false`、缺 `basis`、`basis` 是别的值、四个键只带其中几个、来源块缺键、`records_verified: false`、`receipt_id` 与审计不符、来源证明块不合法（通道不在清单、`trade_date` 不等于 `coverage_end`、`acquired_at` 不在锚点日或晚于 `obtained_at`、`published_at` 晚于 `acquired_at`，各一次）、带事件依赖、没有日线依赖、`factors` 含非 1 的值 → `freeze()` 为空；对已冻的证明做同样的改动，`frozen_factors()` 返回空。
15. **正式重跑闸门不变。** `formal_rerun_gate` 对零事件行仍记 `adjust_factor_missing`，`ok` 为假。
16. **审计**（题⑥）。`freeze()` 的日志各带计数，且不含 payload 细节（沿 `:601-614`）；生产侧每个拒绝原因各输出一次计数，日志里不出现代码与用户标识（沿 `:500`）。
17. **批量入口**（取决于题⑦）。`read_gbbq_file` 只被调用一次（打桩计数）；不收 `--snapshot`、不收 `--complete-sha256`，传了即拒；逐码独立事务：第二只注入失败后第一只的行仍在、第三只照常；末尾计数对得上，批量回执的 `status` 与 `stats` 与之一致；`.BJ` 与宇宙外的码有明确码；缺 `--apply`、缺包、坏包在解码前拒绝（沿 `:139-152`）。
18. **缺口文案**（取决于题⑥）。五类各一例：`omitted` 里的码 → `adjust_no_bars`；有当日派生行而没有冻结证明 → `adjust_reader_refused`；回执里的证明类原因 → `adjust_proof_missing`；设计类原因 → `adjust_held`；没有当日回执 → `adjust_not_run`。冻结成功的没有缺口；`f.close_qfq` 有值而 `f.rsi14` 为空 → 仍是 `missing_input_or_warmup`。前端对应用例各一条。
19. **来源时效（负例，v2 新增）。** (a) D1 用包 P1 派生过；D2 没有当日的来源证明（只留着 D1 那一份），不换文件再跑 → 不派生，没有新的版本行、没有新的完整观察回执，原因码 `zero_event_source_attestation_missing`，D2 的 `freeze()` 为空。(b) 把 P1 复制一份，使 mtime 与读取时刻都是现在，仍然没有当日的来源证明 → 同 (a)，仍不派生。(c) 当日的来源证明写的是另一个哈希 → `zero_event_source_attestation_mismatch`。(d) 装错了：当日的路径下放着一份 `trade_date` 是昨天的证明 → `zero_event_source_stale`。
20. **伪完整证明（负例，v2 新增）。** (a) 调用方传 `--complete-sha256`，值等于文件自哈希，但没有来源证明 → 不派生（S1 会为它写完整观察回执，零事件分支不认）。(b) 应用进程自己写的「来源证明」：属主不是 root、权限不是 0444、目录可写，各一次 → 读作没有 → 不派生。(c) 字段多一个、少一个、`kind` 不对、超过 8192 字节、时间窗已过，各一次 → 读作没有。
21. **直接生产写入口（负例，v2 新增）。** (a) `produce_adjust_factors` 的权息依赖为空 → 照旧抛 `snapshot_sha256`，没有任何行。(b) 直接调 `_store(..., produced=True)`，带形状合法的零事件 payload，但库里没有观察回执 → 拒，没有任何行。(c) 库里有回执，但 `stats.evidence` 与 payload 不符，或来源证明摘要不符 → 拒。(d) `register_version` 带标记 → 拒。(e) 专用生产者的签名里没有来源块入参：调用方传不进 `records_verified`（静态断言）。
22. **`source_key` 双向取代（v2 新增）。** 与测试点 8 同一轮：两个方向的取代之后，`_heads()` 都只返回一行、`_eligible()` 找得到、`freeze()` 的 `version_id` 是后一行；把零事件行克隆成别的 `source_key`（同一个 `data_date`）→ `freeze()` 为空（零事件版的 S1 用例）。
23. **跳过记录的归属与计数（v2 新增）。** 解码器对 category 2、5、11 的记录按码、按类别计数；category 1 而 `market` 不是 0／1 的记录也计入该码；代码字节解不出 6 位数字的记为无法归属，此时全池不派生（`zero_event_skipped_unattributable`）；计数进批量回执，日志与回执的错误串里不出现代码。
24. **端到端数学对照（v2 新增）。** 虚构码、合成事件、逐日变化的收盘价：同一读者（`load_inputs`）下，零事件股票的 `f.close_qfq` 等于原价；有事件股票的 `f.close_qfq` 等于手算的 `raw(d)×A(d)/A(T)`。与外部真实序列的对照须另走授权（§9）。
25. **调度与降级（v2 新增，S2-T）。** 开关关闭 → 没有回执，日报类别「功能或调度未做」；来源证明缺失 → 回执记原因，类别「证明缺失」；批处理中途失败 → 日报照常构建，缺口保留；截止时刻之后余下的码记 `derivation_outside_cutoff`。

**RSI 的一处陷阱**：S1 夹具的收盘价是常数（`test_daily_adjustment_s1_pg.py:93-98`），全 1 因子下收盘序列平直，`dimensions.py:240-243` 按既有规则把 `f.rsi14` 置空。要断言 RSI 有值，另造逐日变化的收盘价，不改 S1 用例的夹具。

**既有用例的去留**：`git diff <base> -- <测试文件> | grep -E '^-def test_'` 必须为空；目标是 S1 的 18 个用例断言一行不改（§2.5），实现时以 `git diff` 为证。新用例写在文件末尾或新文件；新文件照 S1 的做法在 `tests/ci-groups.yaml` 登记。

## 8. 不做与边界

- 不放行未标记的空依赖；不改读者键与取代语义；`produce_adjust_factors()` 不改。
- 不改 `frozen_factors()` 的「只否决不回填」；不回填历史日报；只对新快照生效。
- 不放行正式重跑闸门里的零事件行（`formal_rerun_gate`、`_window_gaps`）；要放行另裁。
- 不把 `mairui_jnfh` 事件放进 horizon 版本层（沿 S1 方案 §10）。
- 与 G3 **无输入交集，但共享日报回归面**：不碰 `scalar()`、`financial_pit()`（`dimensions.py:264-301`、`:304-365`）与基本面文案；两者都要新快照才生效。它们共用 `load_inputs`、`collect` 与缺口模型，题⑥的改动落在同一个函数里，实施时要跑基本面日报的回归。
- 北交所保持 `adjust_factor_missing`，不补 1。
- 不做情形 B 的逐类支持（题①；另立一单，见 §4.1 第 5 条）。
- 不改人工单码入口的完整替换证明（S1 已合入，只用例钉着）。它仍只查自哈希，记为已知问题：建议另裁「人工入口的撤回也改走来源证明」。
- **事件路径（S1）的时效不在本方案内改**：S1 的派生同样只比读取时刻。建议触发槽位里事件路径也要求当日来源证明（§4.7 依据 5 的同一个槽位）；是否这样定、人工入口要不要回溯，另裁。
- 不做快照内拒绝码（题⑥的 B）；不扩事件定义（扩缩股等类别）。
- 不调麦蕊、不改运行树、不清 HALT／STOP、不删数据、不重启服务；输出不含证券代码、价格、持仓金额、user_id、licence_id、令牌。

## 9. 未验证

1. **真实 gbbq 文件**：本文只在合成文件上跑过解码与纯函数。真实文件的条数、尾部格式、`category` 分布，**有多少码毫无记录、多少码只有被跳过的记录、有多少无法归属的跳过记录**，零事件股票在生产库里有多少，都没有核。建议做一次只出计数的核对（哈希、字节数、声明条数、按类别的计数、错误码；不输出任何证券内容），它同时是题①裁定的输入。
2. **来源证明的通道**（题⑨ 的 R1）：通达信权息数据有没有可编程取数的发布入口、是否带发布时间、是否每个交易日发布——没有核，本文不假设。
3. **来源证明回执的安装**：受保护挂载在 8080 的部署里怎么挂、谁来装、宿主侧的计划任务能否以 root 写入——没有核。
4. **17:15–17:30 窗口的实际余量**：日线终值几点入库、收盘批次几点完成、owned 快照几点构建、日批失败后会不会重建，都没有实测。派生本身的耗时见 §4.7，是秒级；瓶颈在收盘批次何时完成。
5. **每码成本**只在 5 个虚构码、30 个会话的窗口、本机临时库上测过（§4.7）；上百只、长窗口、生产主机的负载下未测。
6. **存储**只估了文本上限；jsonb 与压缩后的实际占用、W 在生产里的真实长度未测。
7. **pytdx**：实际运行版本、布局哈希、许可、worker 镜像里装不装得上（§2.11）。
8. **报告分类**（题⑥的 D）会改动钉着 `missing_input_or_warmup` 文案的后端与前端用例，具体哪些没有逐个核。
9. **外部前复权的端到端对照**：本文只能用虚构码与合成事件做数学对照（测试点 24）；与外部真实序列的对照须另走授权，不在本方案内。
10. **情形 B 的逐类证据**（哪些类别不影响价格）：没有做。
11. **`_store` 在 `features` 层直接查 `pipeline_runs`** 是否与既有的分层静态门禁相容：没有核；不相容时把守卫上移一层（专用生产者所在的 `ingest` 模块），并在 `_store` 里保留除回执核对以外的三条。
12. **读者六处的改法**只在读码层面推演，没有在一次性库上实跑（本单只写方案）。

## 10. 交付范围、顺序与门禁

1. 裁定 §4 的八题（可只回选项串，例如「①2 ②A ③A ④A ⑤C ⑥D ⑦D ⑧2 ⑨R1」）。
2. 非作者复审这一版（ROLES：ai.2），先看 §3.5、§3.6、§4.9 这三处新增的设计，再看 §4.7 的时序。
3. **工作包**（由组长定人；实现 ai.4，评审 ai.0）：

| 包 | 内容 | 合入后的可见变化 |
|---|---|---|
| **S2-C1 读者与写入守卫** | 读者六处、判据函数、`_store` 写入守卫；测试点 1–3、14、15、21、22 | 无：库里还没有零事件行 |
| **S2-C2 零事件生产者** | 解码器回报被跳过的记录、来源证明读口、专用生产者、原因码、批量入口与批量回执；测试点 4–13、19–21、23 | 无：不带来源证明时结果与今天相同 |
| **S2-C3 报告分类与可观测性** | §5.6；测试点 16、18、24 | 有：四项的缺口文案从「缺少输入数据」变成「功能或调度未做」 |
| **S2-S 来源证明的来源**（另单） | 题⑨：通道核实、取数与回执安装 | 无（对用户） |
| **S2-T 每日触发闭环**（另单） | 触发槽位、降级、pytdx 进镜像、开闸前的实测；测试点 17、25 与下面的验收 | 有：零事件股票的四项开始有值 |

   三个代码包可独立回退，分 PR 提；S2-S、S2-T 各有自己的授权前置。v1 的两包分法（S2-a 放行本体、S2-b 批量入口与可观测性）并入上表。

4. **完成定义**：「代码就绪」＝ S2-C1–C3 合入、CI 全绿、同步 8080。「每天有来源」＝ 代码就绪 ＋ S2-S、S2-T 落地 ＋ 第 5 条的验收通过。S2 这件事只在「每天有来源」达成时报收尾；此前一律报「代码就绪」。
5. **验收**（「每天有来源」这一级；非作者只读验收，ROLES：ai.2）。连续 5 个交易日（天数由组长定），每个交易日、每个有活跃证照的用户：
   - 三道硬门各有库内证据（§1）：当日的来源证明回执、由它授权的完整观察回执、17:30 前完成的批量回执；
   - 通过守卫的零事件股票在新快照上四项有值、因子全 1、`f.close_qfq` 等于原价（平直收盘序列的 RSI 另算，见 §7）；
   - 北交所仍是缺口；有事件股票的因子与前一交易日逐值相同（没有新事件时）；
   - 没有冻上的股票，四项的缺口都落在五类之一，没有笼统的 `missing_input_or_warmup`；
   - 降级演练各一次（可在非生产环境）：去掉来源证明 → 「证明缺失」；关掉触发 → 「功能或调度未做」；不换文件到下一交易日 → 「证明缺失」；
   - 开闸前的一次性库实测：N 取到上百只、窗口取到生产的真实长度（测试码规则只允许 5 个虚构码，N 上百的实测要先裁定测试码规则）。
6. ai.0 非作者评审，先核四样：§3.4 真值表每一行都有对应用例；测试点 7 的五个子情形齐；测试点 19–23 五组负例齐；`git diff … | grep '^-def test_'` 为空，且 S1 的 18 个用例断言未改。
7. CI：主 CI 与范围安全检查全绿；组长按 DIRECTION 13:58 节合入。
8. 同步 8080（ai.0）：S2-C 无迁移、无补算；S2-T 另含 pytdx 进镜像的一次重建。
9. 任何一步与本文口径冲突，或实现时发现 §2.3 六处之外还有「至少一条权息依赖」的假设 → 报 DECIDE，不自行改。

**回滚**：没有迁移、没有新表新列。回退 S2-C 的代码后，已写入的零事件行留在表里无害——旧读者在 `_check_materials` 抛错，`freeze()` 计数后跳过，这些股票回到缺口。S2 存量期间冻进快照的零事件证明，回退后被旧读者否决（`frozen_factors()` 返回空），四项变回空值，不会出错的数。回退 S2-C3 后缺口文案回到 `missing_input_or_warmup`。关掉触发槽位的开关即停止派生，已派生的行留在库里，同样无害。不需要删数据。

## 11. 反证处置与版本差异

### 11.1 七条阻断

| # | 阻断（反证原文的要点） | 处置 | 落在哪 |
|---|---|---|---|
| 1 | 派生逻辑头：零事件与事件派生行都保留 `source_key="cumulative"`；`payload.snapshot_sha256=K`；真实哈希只放来源块与 integrity evidence；补双向同日取代回归 | **怎么改的**：核实了事实（派生行的 `source_key` 是字面量 `"cumulative"`，`source_version` 才是 K）；两类派生行用同一组键；真实文件哈希只在来源块与 evidence 两处；测试点 1 的断言改正，新增测试点 8、22 | §2.7、§3.2、题②、§7 |
| 2 | B 类不得直接放行：解码跳过不等于无价格影响；默认保留缺口；要支持须逐类解析、校验、计数并证明不影响价格，扩缩股与未知类别不得放行 | **怎么改的**：推荐从「四种都放行」改为「A、C 放行，D 按题⑤，B 拒」；解码器回报被跳过的记录，生产者据此拒 B 与无法归属的记录；B 的支持另立一单并写明前提。另提示 B 的占比未知，建议先做只出计数的真实文件核对 | §2.2、§3.3、题①、§5.2、测试点 4、23 |
| 3 | 可信生产与完整证明：`records_verified` 由生产者重算；实际 `_store` 写入路径要有同等守卫；完整替换不能靠调用方传入文件自哈希，须有独立可信来源并由生产者核库内观察回执 | **怎么改的**：撤回「给 `produce_adjust_factors` 加来源块入参」；零事件行只由专用生产者写，来源块由它重算；`_store` 加写入守卫并核库内观察回执；完整替换只认受保护挂载上的来源证明（仓内已有同形状的读法），自哈希不再能给零事件授权 | §2.8、§2.9、§3.5、§3.6、题⑧⑨、§5.2、测试点 20、21 |
| 4 | 来源时效：不得把本地读取时刻当发布时刻；补发布时间／新鲜度证据与旧文件重读负例，缺证不放行 | **怎么改的**：来源证明带 `trade_date`、`acquired_at`、`published_at`，取得时刻必须落在锚点日；读取时刻不再是零事件的时效依据；读不到证明就不派生；旧文件重读、复制后重读、证明装错各一例负例。并注明：事件路径（S1）有同样的暴露，另裁 | §3.5、§3.7、题⑨、§8、测试点 19 |
| 5 | 每日触发闭环：批量、调度、失败降级与验收必须形成交付闭环；仅合入代码只能称「代码就绪」 | **怎么改的**：§0 改成反证口径；交付范围定为三个代码包加两个后续单，写明完成定义与验收；查出 `analyze()` 排在 17:30 之后，触发改成 17:30 前的独立槽位；降级表；题⑦的推荐从「只做批量入口」改为闭环 | §0、§1、§2.10、题⑦、§5.5、§10、测试点 25 |
| 6 | 日报分类：至少四类，不能让「功能没做完」继续笼统显示 `no_source` | **怎么改的**：题⑥的推荐从两类改为四类加一类「按设计保留」；给出判别表与落点；不改快照形状、不动 `GapReason`；页面去掉「（无数据源）」后缀 | 题⑥、§5.6、测试点 18 |
| 7 | 测试自洽与负例：修测试点 8 与⑤C 的冲突；补 B、时效、伪完整证明、直接生产写入口、`source_key` 双向取代的负例 | **怎么改的**：测试点 8 去掉「撤回后同日转」，改到测试点 11；新增测试点 19–23；S1 用例从「就地改 2 个」改成「断言一行不改」 | §7 |

### 11.2 四条建议

| 建议 | 处置 |
|---|---|
| 逐文件耗时与全池 SQL 用最近 3–5 个合成批次实测；估算存储年增量 | **怎么改的**：解码 5 批 × 3 种大小；每码两事务在一次性库上实测（5 个虚构码 × 5 批，含 SQL 条数）；存储给出公式与两种规模的估算（§4.7）。**没有做的**：N 上百的全池实测——测试码规则只允许 5 个虚构码，要先裁定；列为 S2-T 开闸前的必测项（§10 第 5 条） |
| 契约把「空乘积」与「未知缺因子」分开，同时注明 multi-source 连乘的验证状态 | **怎么改的**：§6 的 `horizon-inputs-base.md:93` 一行；`multi-source-ingest.md:74` 不改，写明零事件行不依赖它的验证状态 |
| 「与 G3 无交集」改成「无输入交集，共享日报回归面」 | **怎么改的**：§8 |
| 批量入口失败计数进入日报可见原因，不只留在日志 | **怎么改的**：题⑥的 D 把逐码原因带进日报缺口（类别）；按原因的计数进日批输出的 issues，逐码原因在批量回执里（§5.5）。细原因码不进缺口（`Gap` 只有三个字段） |

### 11.3 v1 → v2 差异

1. **事实纠正两处**：派生行的 `source_key` 是 `"cumulative"` 而不是 K（§2.7）；B 类不等于无生效事件（§2.2）。
2. **新增的设计**：来源证明（§3.5）、写入路径守卫（§3.6）、B 类检查（§5.2 的解码器改动）、报告五类（题⑥的 D、§5.6）、17:30 前的触发槽位与降级（§5.5）、题⑨、工作包与完成定义（§10）。
3. **作废的 v1 做法**：`produce_adjust_factors` 加来源块入参；`register_version` 单独收窄（并入 `_store` 的守卫，覆盖两条路径）；题⑦的选项 C（并入 `analyze()`）；测试点 8 的「撤回后同日转」；「S1 的 2 个用例就地改期望」。
4. **不变的**：题③④⑤的选项与推荐；读者六处；正式重跑闸门不放行；契约同步的主干；不补 1、不回填、无迁移。
5. **实测新增**：解码 5 批、跳过记录的归属与代价、每码成本、payload 大小（§4.7）。
6. **v1 §11 的三条收紧项**：`register_version` 拒收带标记的 payload → 改为 `_store` 的守卫（更严，覆盖两条路径）；零事件行不给 `_retired_events()` 豁免 → 保留；读者要求因子全 1 且与 `integrity_audit` 一致 → 保留，并加来源证明块的一致性。评审仍可删后两条。
