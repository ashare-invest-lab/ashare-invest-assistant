# DAILY-ADJ-S2-PLAN｜零事件股票复权四项放行（S2）｜v1

- 抬头：2026-12-10 15:12 MST（America/Denver）｜作者：ai.1（Claude）｜状态：**方案待审；七题全部「待裁定」**
- 来源：派单 `pane/DAILY-ADJ-S2-ZEROEV-1210.md`（14:22 MST）＋ DIRECTION 13:45／13:58 节（orch/tmux-direction@510c659c）＋ 前置调研 `cli-queue/done/DAILY-ADJ-S2-PRE-RESEARCH-1210/` 的结果文件（下称「调研」，§ 号照该文件）＋ S1 方案 v3（`ds/DAILY-ADJ-S1-1210@3e38c7c9` 的 `docs/tmux/DAILY-ADJ-S1-PLAN.md`）＋ 旧方案 `ds/DAILY-NOSOURCE-1210@4e9362df` 的 9.3／9.4／10.2。
- 基线：`origin/main@e1aa783d`（派单指定，#929 合入后）。其后 main 只多 #930 的一个文档提交（`5ac84ce0`，只动 `tasks/extern-study-questions.md`），本文行号不受影响。行号相对 `src/backend/`；前端相对 `src/frontend/src/`；契约相对 `docs/contracts/`。
- 范围：S1（有事件股票）已合入；本文只写零事件股票的放行，即 S1 方案 §1 第 4 条「零事件股票仍按现状拒（缺口保留，等 S2）」。G3（`np_yoy_latest`）不在内。
- 本文只写方案：不改代码、不改运行树、不改库、不调麦蕊。测试点只用虚构码 999991–999995。
- **七题待裁定**：调研 §4.6 的七题在 §4 逐题给选项、推荐、依据，全部标「待裁定」。§5 起按推荐项落笔，凡随裁定变化的地方都标「取决于裁定几」，裁定不同时只改标注处。另有七题之外的一个待裁点（§4.8）。本文不替任何人定口径。
- 证据等级：「读码」＝读 `main@e1aa783d` 的代码，没有查库、没有跑测试；「探针」＝在只读快照上用合成数据跑纯函数（§2.6）；「实测」＝解码耗时（§4 题⑦）。真实 gbbq 文件上的行为一律未验证（§9）。

## 0. 一页结论（给裁定人）

| 项 | 内容 |
|---|---|
| 零事件序列是什么 | 一条普通的 `adjust_factor/derived` 版本行：因子逐交易日显式写 1（`compute_adjust_factors` 对空事件集的乘积），比事件序列多三个键 `zero_events`、`basis`、`zero_events_source`。不是补 1，也不是空因子列表。 |
| 现在挡在哪 | 派生：`horizon_adjust_daily.py:105-106` 提前返回。读者：六处「至少一条权息依赖」的假设（§2.3）。冻结：没有版本行就静默跳过（`adjustments.py:183-184`）。 |
| 改多少 | 读者六处（§5.1）＋生产两处（§5.2）＋入口（取决于裁定⑦）。无迁移、无新表、无新列。 |
| 必加的守卫 | 「覆盖范围内、截点可见的未撤回事件头必须为空」。这条检查现在对零事件行不可达（§2.4），S2 让它可达并用测试点 7 钉住。 |
| 七题推荐 | ①四种都放行（口径＝窗口内无生效事件）｜②序列键写 K，gbbq 快照哈希放 `zero_events_source`｜③payload 顶层 `basis`｜④每天一份｜⑤撤回所在交易日不转、下一交易日起转｜⑥报告侧只分「没有行情」与「因子未冻上」两类，细原因进日志｜⑦新增批量入口，并入日批另单。全部待裁定。 |
| 能否消除现象 | 代码上能。有一个硬前提：每个交易日 17:15–17:30（北京）有调度触发（§4 题⑦）。不触发，缺口照旧。 |
| S1 回归面 | S1 的 18 个用例里 2 个用例的期望就地改（§7 末），其余不变；`register_version()` 不放宽。 |

## 1. 目标与验收口径

日报复权四项（`f.close_qfq`／`f.high_qfq`／`f.low_qfq`／`f.rsi14`）对零事件股票每天有来源。S2 完成后：

1. 零事件股票当天新快照能冻上四项，因子全 1；
2. 第二天（新观察、仍无事件）新快照仍冻上，沿 S1 的跨日规则；
3. 下列情形仍留缺口且原因可查：包不完整、没有完整观察（取决于裁定⑧）、截点内出现事件头、事件头分叉、北交所、锚点日没有最终日线、日历不全、撤回当天（取决于裁定⑤）；
4. 未标记的空依赖照旧拒；`register_version()` 不放宽；
5. 有事件股票（S1 路径）行为不变；已冻的旧快照不受影响；不回填历史日报。

## 2. 现状与判据（main@e1aa783d）

### 2.1 链路：零事件股票现在停在哪里

| 步 | 位置 | 对零事件股票的结果 |
|---|---|---|
| ① 读包 | `ingest/gbbq.py::read_gbbq_file` `:50-72` | 与有无事件无关：`snapshot_changed`（`:57-60`）、`truncated_file`（`:61-62`、`:65-66`）、`unproved_frame_count`（`:67-68`）。`obtained_at` 取读文件的时刻（`:55`） |
| ② 解码 | `decode_gbbq` `:107-108` | `category != 1` 或 `market ∉ {0,1}` 的记录直接跳过，不留计数 |
| ③ 登记 | `ingest/horizon_adjust_inputs.py::register_rights` `:135-189` | 该码事件集为空（`:169`）；带完整替换证明时仍写一条「完整观察」回执（`:178-186`） |
| ④ 派生 | `ingest/horizon_adjust_daily.py::produce_owned_close` `:103-106` | `selected` 为空就 `return None`；CLI 打印 `adjustment_no_active_event`、退出码 0（`cli/daily_adjustment.py:49`） |
| ⑤ 冻结 | `reports/adjustments.py::freeze` `:183-184` | 没有 `adjust_factor` 行就 `continue`，不计数、不记日志 |
| ⑥ 出报告 | `reports/adjustments.py:197-199` → `features/pipeline.py:205-207` → `reports/dimensions.py:460` | 四项为空；缺口 `reason=no_source`、`message=六维事实缺口：missing_input_or_warmup`（`dimensions.py:79-82`），与「没有行情」同一句 |
| ⑦ 页面 | `features/daily/gapFields.ts:34`、`DailyDimensions.tsx:13-18`、`:89` | 「前复权收盘价：缺少输入数据或历史数据不足（无数据源）」 |

### 2.2 `selected` 为空的四种情形

`_window`（`horizon_adjust_daily.py:45-47`）取「除权日在 `[start, anchor]` 内的未撤回事件头」（未撤回的过滤在 `:103`）。为空有四种，S1 一律同等处理：

| 情形 | 含义 | 说明 |
|---|---|---|
| A 从来没有 | 本次观察里该码没有任何生效事件记录 | 新股上市后未分红送配是常见例子（baostock 文档举的例子，调研 §6.2） |
| B 只有被跳过的记录 | 该码的记录全被 `decode_gbbq` 跳过（`:107-108`） | 股本快照、扩缩股、权证等类别；在版本层与 A 没有区别 |
| C 事件都在窗口外 | 有事件头，但除权日不在 `[start, anchor]` | 早于 `start`，或晚于锚点日（已公告未除权） |
| D 最后一个事件被撤回 | 事件头都带 `retracted` | 何时转零事件见题⑤ |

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

但它排在 `:54-55` 之后：零事件行没有事件来源，`:54-55` 先返回 `False`，连事件头查询都不执行。调研说「没有任何地方查」，准确的说法是：**这条检查对零事件行不可达**。S2 要让零事件行走到这里，并且不给 `_retired_events()` 豁免——零事件行的证明是「没有任何事件」，没有被取代的旧事件可豁免。

S1 的同构用例：`test_daily_adjustment_s1_pg.py:340-344`（给有事件的股票再登记一条窗口内事件头 → `freeze()` 为空）。

### 2.5 钉住现状的用例

- `tests/backend/unit/test_daily_adjustment_s1_pg.py:507`（`test_empty_complete_observation_survives_without_derivation`）：空的完整观察 → 返回 `None`、`heads == {}`、`freeze()` 为空。
- 同文件 `:246`（`test_correction_withdrawal_reappearance` 第一步）：空快照 → 返回 `None`。
- 同文件 `:258-262`：最后一个事件被撤回 → 返回 `None`，当天 `freeze()` 为空（随裁定⑤）。
- `tests/backend/unit/test_gdata_a1b_adjust_factors_pg.py:384`（`test_registration_rejections`）：空依赖、只带日线依赖都报错，且没有任何 `adjust_factor` 行。S2 不动这条，另加一例（§7 测试点 3）。

### 2.6 探针（纯函数、合成数据、只读快照）

| 探针 | 结果 |
|---|---|
| `compute_adjust_factors(events=[])` | 58 个开市日因子全为 `1`，`issues` 为空（`gbbq.py:272`、`:301`） |
| `compute_adjust_factors` 对 `.BJ` 码 | 全为 `None`，`issues` 为 `adjust_factor_missing`（`:255-256`） |
| `prepare` 收到覆盖全部会话的全 1 因子 | qfq 等于原价，`f.rsi14` 有值，缺口 0 条 |
| 因子从第 21 个会话才开始 | `f.rsi14` 为空；前 20 个会话各一条 `adjust_factor_missing` |
| `prepare` 收到空因子列表 | 四项全空，58 条缺口（空列表不被解释成 1，`pipeline.py:139`、`:205-207`） |

两点含义：零事件序列必须逐日显式写 1；窗口起点必须不晚于日报快照的第一个会话，否则 RSI 出不来（`pipeline.py:248` 要求窗口内收盘价全部非空）。

## 3. 放行口径与守卫（沿用已裁定的部分）

### 3.1 继承的裁定（不重设计）

| 出处 | 内容 | 落点 |
|---|---|---|
| 旧方案 9.3（05:50 裁定②＝A） | 没有权息事件时因子全 1 是乘积结果，不是「补 1」；gbbq 快照完整（记录数校验通过）才可派生；`basis` 标注 `zero_events`；不完整时仍保持缺口、报明确缺口码 | §3.2、§3.3、题③⑧ |
| 旧方案 10.2（06:50 裁定②） | `payload.zero_events = true`＋`zero_events_source = {source, snapshot_sha256, receipt_id, declared_records, records_verified}`；仅当显式标记、来源块齐全、`records_verified is True` 才对「无 `ex_rights` 依赖」放行；未标的空依赖照旧拒；必加两条测试（零事件股票冻上、未标的空依赖仍拒） | §3.2、§3.4、测试点 1、3 |
| 旧方案 10.3（裁定③，S1 已落地） | 回执是内容寻址 id：`persisted_receipt = horizon_hash_v1(evidence)`，五字段 evidence；不新建表 | 题② |
| S1 方案 v3 §4、§5 | 稳定键 K＝`horizon_hash_v1({"kind": "ex_rights_set", "source": "tdx_gbbq", "code": code})`（`horizon_adjust_inputs.py:50-51`）；事件版本行的 `source_key` 与 `payload.snapshot_sha256` 都写 K；撤回行永不作依赖；先查歧义再排除撤回 | 题②、§5 |
| S1 方案 v3 §6、§7 | `_capture()` 四项与 `frozen_factors()` 不改；只对新快照生效；已终结序列单列的跨日规则 | 题④、§8 |
| 契约 `multi-source-ingest.md:74` | 「最早交易日因子为 1（标准后复权连乘）」 | 空乘积为 1 的契约依据 |

### 3.2 零事件序列的 payload（按推荐项写出）

```text
{
  "transform_version": "owned-gbbq-cumulative-v1",
  "algo_audit": {"calendar_source": "trading_calendar", "price_basis": "own_unadjusted"},
  "integrity_audit": {"evidence": {S1 五字段}, "source_receipt": "horizon_hash_v1(evidence)"},
  "coverage_start": "<start>", "coverage_end": "<anchor>",
  "factors": [{"date": "<每个开市日>", "value": "1"}, ...],
  "trade_dates": [...], "snapshot_sha256": "K", "issues": [],
  "zero_events": true, "basis": "zero_events",
  "zero_events_source": {"source": "tdx_gbbq", "snapshot_sha256": "<gbbq 文件 SHA256>",
                         "receipt_id": "<等于 integrity_audit.source_receipt>",
                         "declared_records": "<整数>", "records_verified": true}
}
```

- `factors` 逐交易日显式写 `"1"`，不是空列表（契约 `horizon-inputs-base.md:224`：「允许 []，表示无因子，不得解释为 1」）。
- `transform_version` 沿用 S1 的 `owned-gbbq-cumulative-v1`（`horizon_adjust_daily.py:31`），因为是同一个 `compute_adjust_factors`。
- 行本身：`kind=adjust_factor`、`source=derived`、`scope=per_licence`（由日线依赖决定，`horizon_adjust_factors.py:208-209`、`:230`）、`source_key=K`（取决于题②）、`data_date=anchor`、`dependency_ids=[锚点日那条 daily_bar 版本行]`。
- `basis` 与 `zero_events` 的位置取决于题③。

### 3.3 生产侧放行条件（全部满足才派生）

1. 代码以 `.SH`／`.SZ` 结尾（`.BJ` 一律拒）；代码在本人当日宇宙内（`owned_scope_required`，`horizon_adjust_daily.py:34-38`）。
2. 包通过 S1 的整包判据（`read_gbbq_file`）与精确记录数（`source_evidence`，`horizon_adjust_inputs.py:38-47`）。
3. 本次是完整观察（`registered.complete_observation_id is not None`）——**取决于裁定⑧**。
4. 取得时间不晚于当前时刻、登记早于 17:30（北京），且不早于上一次观察与各事件头的证据（`registration_outside_cutoff`、`snapshot_out_of_order`，`horizon_adjust_inputs.py:149-168`）。
5. 该码所有事件头不分叉（`event_head_conflict`，`:72-76`）。
6. 窗口 `[start, anchor]` 内没有未撤回的事件头，即 S1 `_window` 的 `selected` 为空——**取决于裁定①**。
7. 本次登记没有在锚点日写下撤回头——**取决于裁定⑤**。
8. 日历覆盖窗口（`window_calendar_incomplete`）；锚点日有本人证照的最终麦蕊日线（`reference_bar_required`，`horizon_adjust_daily.py:62-74`、`horizon_adjust_inputs.py:198-202`）。
9. 两个事务之间没有别的登记插入（`complete_observation_changed_after_commit`、`event_set_changed_after_commit`，`horizon_adjust_daily.py:96-102`）。

任一不满足：不派生、不写版本行，返回明确原因码（§5.3）。

### 3.4 读者侧认定：真值表

读者与生产共用一个判据函数（暂名 `_zero_events(payload)`，返回来源块或 `None`，认定失败抛 `ValueError`），它是唯一的真相。认定看三个键：

| `zero_events` | `basis` | `zero_events_source` | 依赖里的 `ex_rights` 行 | 结论 |
|---|---|---|---|---|
| 不存在 | 不存在 | 不存在 | ≥1 | 事件序列，走既有判据（S1 已写入的行都是这样） |
| 不存在 | 不存在 | 不存在 | 0 | 拒（`snapshot_sha256`，与 main 相同） |
| `true` | `"zero_events"` | 合法（见下） | 0 | 零事件行，进入其余守卫 |
| `true` | `"zero_events"` | 合法 | ≥1 | 拒（自相矛盾） |
| `true` | `"zero_events"` | 不合法 | 任意 | 拒 |
| 其余任何组合（只带其中一两个键、`zero_events` 不是 `true`、`basis` 是别的值） | | | 任意 | 拒 |

「合法」的来源块：

- 五个键齐：`source == "tdx_gbbq"`、`snapshot_sha256` 是 64 位小写 hex、`receipt_id` 非空字符串、`declared_records` 是非负整数、`records_verified is True`；
- 与本行自带的 `integrity_audit` 对得上：`receipt_id` 等于 `integrity_audit.source_receipt`，`snapshot_sha256` 等于 `integrity_audit.evidence.gbbq_snapshot_sha256`，`declared_records` 等于 `integrity_audit.evidence.declared_records`（S1 给每条派生行都存了当次 evidence，`horizon_adjust_daily.py:117-123`）；
- 自洽：`factors` 非空且每一项 `value == "1"`；依赖里没有 `ex_rights` 行、至少一条 `daily_bar` 行。

零事件行通过认定后，其余判据一字不改（S1 方案 §7 第 3 条）：恰好一个相交候选、`branches == 1`、`data_date <= days[-1]`、`_intact`、`validate_payload`、日历完整、依赖逐条校验、依赖被取代即拒、`_materials_current`。其中 `_materials_current` 对零事件行就是那条必加的守卫：**覆盖范围内、截点可见的未撤回事件头必须为空，范围内事件头不得分叉。**

### 3.5 守卫清单

| 风险 | 守卫 | 现状与 S2 |
|---|---|---|
| 截断或低报条数的包被读成「无事件」 | 精确记录数＋整包拒绝 | S1 已有（`gbbq.py:61-68`、`horizon_adjust_inputs.py:39-40`）。S2：`records_verified` 只在 `source_evidence()` 通过后写 `true` |
| 部分文件冒充整包 | 完整观察（`--complete-sha256`） | S1 只用于撤回（`horizon_adjust_inputs.py:144-145`、`:178-186`）。S2：零事件只从完整观察派生（题⑧） |
| 来源不覆盖该股票 | 北交所拒绝；事件定义 | 北交所：CLI 正则（`cli/daily_adjustment.py:30-32`）＋ S2 在 `produce_owned_close` 里再拒一次。被跳过的记录类别按契约的事件定义处理（题①） |
| 上午零事件、下午登记进事件 | 读者：§2.4 那条检查；生产：两事务之间头集合不变 | 读者侧 S2 使之可达（§5.1 第 6 处）；生产侧 S1 已有（`horizon_adjust_daily.py:100-102`） |
| 旧包盖新包 | 观察时间单调 | S1 已有（`horizon_adjust_inputs.py:152-168`）；零事件的登记走同一把锁、同一条规则 |
| 最后一个事件被撤回 | 时机 | 题⑤ |
| 事件在窗口之外（含已公告未除权） | 定义与检查范围一致 | 题①；读者的检查范围到 `min(coverage_end, anchor)`（`adjustments.py:60`） |
| 停牌、缺 K 线 | 锚点日参考收盘 | `reference_bar_required`；当日没有行情的股票不进 `instruments`（`daily_snapshot.py:311-313`） |
| 晚于截点才登记 | 截点 | `registration_outside_cutoff`（`horizon_adjust_daily.py:86`）；派生事务开头复查时刻（`:94-95`，越界报 `derivation_outside_scope`）、结尾报 `derivation_outside_cutoff`（`:125`）；读者 `available_at <= cutoff` |
| 事件头分叉 | `branches == 1` | S1 已有（`horizon_adjust_inputs.py:75`；读者 `adjustments.py:63-64`） |
| 昨天的零事件序列与今天的并存 | 已终结序列单列；同日重观察取代 | `_ended`（`adjustments.py:86-92`）；`_store`（`horizon_adjust_factors.py:254-261`，取决于题②） |
| 「无事件」被当成默认值到处补 1 | 显式标记＋来源块＋真值表 | §3.4；`register_version()` 拒收带标记的 payload（§5.1） |
| 冻不上时无声 | 计数与原因码 | 题⑥ |

### 3.6 没有采用的更简单做法

1. **「读者发现没有事件头就直接当 1，不建版本行」**。冻结证明的形状是 `{snapshot_sha256, version_id, version_hash, dependency_ids, factors}`（`adjustments.py:160-166`），`frozen_factors()` 每次读报告都按 `version_id` 复核同一个头（`:211-216`）；没有版本行就没有可复核的证明。这也正是契约禁止的「把空事件集合自动解释为因子 1」（`horizon-inputs-base.md:135`、`:361`）。
2. **「零事件序列跨日复用一份」**。读者三处判据要求序列覆盖到报告锚点日（题④）。
3. **「只删掉 `:105-106` 的提前返回」**。后面六处照拒（§2.3）；而且 `_window` 的空返回（`:46-47`）排在日历计算（`:56-58`）之前，零事件行会绕过 `window_calendar_incomplete`。

## 4. 七个待裁问题（每题：现状、选项、推荐、依据）

### 4.1 题① 零事件的定义：放行哪几种

**现状**：`_window` 把 §2.2 的四种情形同等处理；`compute_adjust_factors` 在四种下乘积都是 1（`gbbq.py:272`、`:301`，探针 §2.6）；`prepare` 的 qfq 是窗口相对的 `raw(d)×A(d)/A(T)`（`pipeline.py:212-221`）。

**选项**

- **选项 1：四种都放行。** 定义写成「截至本次观察，序列覆盖范围 `[coverage_start, coverage_end]` 内没有生效权息事件」。判据只有一条：`_window` 的 `selected` 为空，不改它的选择语义。
- **选项 2：放行 A、C、D，B 不放行。** B 保持缺口。要改解码器：`decode_gbbq` 现在跳过时不留痕（`:107-108`），得让它回报「该码有原始记录但全被跳过」。
- **选项 3：只放行 A（含 B），C、D 不放行。** 最窄；事件在窗口外的股票继续留缺口。

**推荐：选项 1。待裁定。**

**依据**

1. 因子结果与证明强度在四种下完全相同：乘积里只有除权日不晚于当日的事件（`gbbq.py:262`、`:276`），窗口外的事件不进乘积；读者守卫的检查范围也是 `[coverage_start, min(coverage_end, anchor)]`（`adjustments.py:60`），与乘积的范围一致。
2. C 若不放行，缺口多少取决于调用方给的 `start`：窗口越短 C 越多，口径不稳定，而且放掉的是算得对的结果。
3. 已公告未除权的事件不阻断放行：它对锚点日及之前的乘积没有作用；除权日到了再按事件序列派生，同日取代见题②。
4. B 与 A 在版本层分不开不是偶然：契约把事件定义为 category 1 且 market 为 0／1，其余「跳过」（`multi-source-ingest.md:71`、`:174`）；外部实现同样「复权只用 category=1」（injoyai/tdx 的算法说明，提交 `2a900068`：category 2/3/5/7/8/9/10 是股本快照，11/12 是扩缩股，13/14 是权证）。有事件的股票（S1）本来就不把这些类别当事件，只拦 B 并不自洽。
5. **残留风险（选项 1、2 都有）**：扩缩股（category 11/12）理论上造成价格断续，契约与 S1 都没有把它当事件。这是契约层面的事件定义问题，本文不扩，记入 §9。

**选别的改哪里**：选项 2 → §5.2 多一处解码器改动与一个原因码，测试点 4 的 (b) 改为断言不派生；选项 3 → `_window` 之后另查全历史事件头，测试点 4 的 (c)(d) 改为断言不派生。

### 4.2 题② 序列行 `payload.snapshot_sha256` 填什么，与 K 的区别

**现状**：S1 的事件序列行 `source_key` 与 `payload.snapshot_sha256` 都写 K（`produce_adjust_factors` 在 `:297` 取 `_snapshot(rows)`，`:323`、`:326-327` 带进 payload 与 `_store`）。派生行的逻辑头键含 `source_key`（`_store` `:231-233`），`_heads()` 按 `(licence_id, source_key, data_date)` 分区（`:359-362`），同一逻辑头上新内容取代旧内容（`:254-261`）；`_eligible()` 要求相交候选恰好一个（`adjustments.py:106-107`）。05:50 裁定②写的是「快照哈希取 gbbq 快照自身」，早于 06:50 裁定①引入 K；10.2 已把 gbbq 快照哈希放进 `zero_events_source`。

**选项**

- **选项 A：序列键写 K。** `payload.snapshot_sha256 = K`、`source_key = K`，与事件序列同一个逻辑头；gbbq 快照哈希只出现在 `zero_events_source.snapshot_sha256` 与 `integrity_audit.evidence`。
- **选项 B：序列键写 gbbq 快照哈希**（05:50 裁定②字面）。每份快照一个逻辑序列。
- **选项 C：另设零事件稳定键**（对 `{kind: "zero_events", source, code}` 取哈希），与事件序列并列。

**推荐：选项 A。待裁定。**（它改变了 05:50 裁定②那句话的落点，所以必须裁。）

**依据**

1. B、C 都会让两个头并存：同一天第二次观察换了文件（B），或者上午零事件、下午登记了事件并重派生（B、C）。同一个 `data_date` 下出现两个 `source_key` 不同的头 → `_store` 的取代不发生 → `_eligible()` 因「相交候选不是恰好一个」返回空 → 当天冻不上且无报错。S1 用例 `test_daily_adjustment_s1_pg.py:368-369` 钉着这件事（给当期序列克隆一个别的 `source_key` 的头 → `freeze()` 为空）。
2. A 下零事件序列与事件序列共用逻辑头：同日先后派生互相取代，始终只有一个头；跨日靠 `_ended`（`adjustments.py:86-92`）退出，与 S1 相同。
3. A 不改读者键：`_capture` 把这一行自己的键传给 `read_adjustment_factors`（`adjustments.py:155`），`_read` 按它过滤（`horizon_adjust_factors.py:444-445`），`frozen_factors` 比的是同一行（`adjustments.py:214`）。
4. `_retired_events()` 比较先后两行的键（`adjustments.py:40-42`）。A 下键相同、不产生豁免，未撤回的事件头照常使读者拒绝——零事件序列不能盖掉未撤回的事件，方向正确。

**两个键的含义（写进契约）**：`payload.snapshot_sha256` 是累计因子序列的身份键，事件序列与零事件序列都是 K，读者用它对齐同一序列；`zero_events_source.snapshot_sha256` 是这份零事件证明所依据的那一次 gbbq 观察。

**`receipt_id` 与 `declared_records`**（沿 S1，不新设）：`receipt_id` 即 `integrity_audit.source_receipt = horizon_hash_v1(evidence)`（内容寻址回执，裁定③；`horizon_adjust_inputs.py:126`、`horizon_adjust_daily.py:123`），`declared_records` 即 `evidence.declared_records`。读者只做行内一致性核对（§3.4），**不回查 `pipeline_runs`**：读报告路径每次都要复核证明（`frozen_factors`），不能依赖一张没有版本哈希、可能被清理的表；S1 的读者同样不查它。

**选别的改哪里**：B 或 C → §3.2 的键改写；题④的同日重观察与测试点 8 要重新设计（并存即缺口是必然结果，须写明接受）。

### 4.3 题③ `basis` 落在哪一块

**现状**：派生行 payload 现有键是 `transform_version`、`algo_audit`、`integrity_audit`、`coverage_start`、`coverage_end`、`factors`、`trade_dates`、`snapshot_sha256`、`issues`（`horizon_adjust_factors.py:320-325`），外加 `_store` 追加的 `persisted_receipt`（`:252`）。没有 `basis`。S1 调用时 `algo_audit` 里有 `price_basis`（`horizon_adjust_daily.py:122`）。`validate_payload` 不拒未知键（`:91-117`）。整份 payload 进 `persisted_receipt`（`:250-252`）与幂等比较（`:256`），放哪一块都防篡改。

**选项**

- **A：payload 顶层 `basis: "zero_events"`**，与 `zero_events: true` 并列；读者要求两者同时成立。
- **B：放进算法审计 `algo_audit.factor_basis: "zero_events"`**，与 `price_basis` 并列；payload 顶层不加键。
- **C：不另设字段。** `zero_events = true` 本身就是标注，读者只认一个标记。

**推荐：选项 A。待裁定。**

**依据**：两个裁定都写「`basis` 标注 `zero_events`」，A 是字面落法。它是读者判据的一部分，放在顶层一目了然、用例好断言；两个独立字段可能不一致，所以 §3.4 规定不一致即拒。B 语义上也说得通（因子的依据），但审计对象里「没有声明的 UUID 或时间戳字段」（`:44-46`），判据藏在审计块里不如顶层直观。C 最简单，但少一道自洽检查，且与裁定原文的对应要另写一句说明。有事件的序列行不带 `basis`（S1 已写入的行不动，幂等比较也就不变）。

**选别的改哪里**：只改 §3.2 的 payload 形状与 §3.4 真值表里 `basis` 一栏的取法，测试点 14 的错配用例随之调整。

### 4.4 题④ 一天一份零事件序列，还是沿用一份

**现状**：读者要求序列覆盖到报告锚点日：`row.data_date > days[-1]` 即拒（`adjustments.py:109`）；窗口内每个不早于 `coverage_start` 的交易日都要在 `trade_dates` 里（`:113-116`）；最后一个因子日必须等于锚点日（`:158`）；`frozen_factors` 同理（`:209`）。每次观察的 `obtained_at` 与文件哈希各不相同，`register_rights` 只在取得时间更晚时写新的完整观察回执（`horizon_adjust_inputs.py:178-186`）。

**选项**

- **A：每个交易日派生一份**，与事件序列同节奏。`data_date = coverage_end = 锚点日`，每份绑定当天的一次完整观察；跨日靠 `_ended` 退出，同日重观察靠 `_store` 取代。
- **B：沿用一份，跨日不重派。** 读者要改上面三处判据；并且「今天没有事件」只能靠今天（或更早）的观察证明，沿用旧观察等于用旧证据证明今天。
- **C：派生一份开放覆盖的长序列**（`coverage_end` 写到远期、`trade_dates` 含未来交易日）。因子只能到锚点日（`compute_adjust_factors` 只给窗口内日期，`gbbq.py:275-301`），`:158` 仍然拒；证据问题同 B。

**推荐：选项 A。待裁定。**

**依据**：B、C 都要改 S1 方案 §6「④ 判据不动」与 §7「其余判据一字不改」保下来的读者判据，并且都违反「证据要够新」（调研 §4.2 第 3 项）。A 的代价是每个交易日跑一遍，成本见题⑦。S1 方案 §7 已实测过「同窗口第二天基线不冻」并据此立了跨日规则，零事件序列直接沿用。

**选别的改哪里**：B 或 C 属于改读者键，按 S1 方案 §12 须先报 DECIDE，本文不展开设计。

### 4.5 题⑤ 撤回之后转零事件的时机

**现状**：撤回只在带完整替换证明时发生（`horizon_adjust_inputs.py:144-145`、`:170-174`）。S1 的口径是「最后有效事件被撤回 → 只留撤回或缺口，不重算冻结」（S1 方案 §9 第 6 条），用例 `:258-262` 钉着：撤回后派生返回 `None`，当天 `freeze()` 为空。已冻的旧快照不受后来的撤回影响：`frozen_factors` 按当天的截点复核，晚于截点的撤回行不可见（`adjustments.py:211-216`）。若题②选 A，同一天再派生的零事件序列会取代当天的事件序列（`_store` `:254-261`）。

**选项**

- **A：同一次调用内立即转。** 撤回提交后的那个派生事务里未撤回头为空，就派生零事件序列，撤回当天的报告即用全 1。
- **B：写撤回的这一轮不转，下一次观察才转。** `register_rights` 回报本轮写下的撤回头，非空则本轮返回原因码；之后任一次自己没有写撤回的完整观察（同日更晚一次重读，或次日）才派生。
- **C：撤回所在交易日不转，下一交易日起转。** 该码有撤回头的登记时刻（`available_at`）落在锚点日（北京）当天的，一律不派生零事件序列。

**推荐：选项 C。待裁定。**

**依据**

1. 撤回是「负事实」。错了的撤回在 A 下让当天报告把带事件的股票按全 1 冻进去，是错的数；在 C 下只是多一天缺口。S1 在同一处选的就是缺口。
2. B 的保护取决于运行节奏：日批每天只跑一次时 B 与 C 等价；只要有重试或人工重跑，B 就退化成 A（重读一次文件即可翻转当天报告）。C 的判据是纯日期比较，不依赖节奏。
3. C 保留 S1 用例 `:258-262` 的原断言，只新增「下一交易日起转」；A、B 要改它。
4. 改期（旧日撤回＋新日登记同事务）不受影响：新日在窗口内就仍有事件，走事件序列，不经过零事件。
5. 代价：正确撤回的股票技术维度多缺一天。撤回本来就少见。

**选别的改哪里**：只改 §5.2 的一个条件、原因码 `zero_event_after_retraction` 的有无、测试点 11 与 `:258-262` 的期望。

### 4.6 题⑥ 缺口码怎么与「没有行情」区分（报告与页面）

**现状**

- 没有行情的股票不进快照的 `instruments`，而在 `omitted` 里带明确原因码（`daily_snapshot.py:311-313` 的 `daily_bars_missing:<code>`，另见 `:307`、`:320`、`:329`、`:336`），并进日批的 issues（`workers/daily.py:179-181`）。
- 因子没冻上的股票在 `instruments` 里但没有 `report_adjustment`：`frozen_factors()` 返回空（`adjustments.py:197-199`），`prepare` 逐日记 `adjust_factor_missing:<date>`（`pipeline.py:205-207`）。这个精确码只进求值 gaps，不进报告。
- 报告缺口一律是 `no_source`＋`missing_input_or_warmup`（`dimensions.py:79-82`、`:460`），页面文案「无数据源」「缺少输入数据或历史数据不足」（`gapFields.ts:34`、`DailyDimensions.tsx:13-18`）。`load_inputs` 在快照里找不到该码的 instrument 时走同一个分支（`dimensions.py:201-206`、`:224-228`）。
- `freeze()` 只给异常计数（`adjustments.py:187-191`），「没有版本行」不计数（`:183-184`）；生产侧的 `ValueError` 原因被 CLI 收成一句 `adjustment_inputs_refused`（`cli/daily_adjustment.py:46-48`）。
- `GapReason` 是 8 值枚举（`schemas/enums.py:293-301`），前端有一一对应的标签表（`i18n/labels.ts:89-91`）。

**选项**

- **A：报告与页面不动**，只补后端可观测性。`freeze()` 对「没有版本行」「被读者否决」分别计数并各记一条日志；生产侧把拒绝原因逐码计数输出（沿 `snapshot_out_of_order` 现在的记法，`horizon_adjust_inputs.py:156-158`）。页面上仍是现在那一句。
- **B：快照里逐只记原因码**，报告与页面细分到原因。`freeze()` 给没冻上的 instrument 写一个拒绝码字段（与 `report_adjustment` 同处，进快照摘要）；报告 `collect` 据此给新的缺口串；前端加文案。
- **C：报告层只分两类。** `load_inputs` 用快照里已有的 `omitted` 判断：该码在 `omitted` 里 → 缺口串归「没有行情」一类；在 `instruments` 里但没有冻结证明 → 归「复权因子未就绪或未通过核验」；其余照旧。不改快照形状，不动 `GapReason`；前端 `GAP_ISSUE` 加两条文案（`gapFields.ts:32-42`）。细原因走 A 的日志。

**推荐：C；并且无论选哪个都做 A 里的计数与日志。待裁定。**

**依据**

1. 05:50 裁定②要求「不完整时仍保持缺口、报明确缺口码」。生产侧的码 S1 已有（`truncated_file`、`unproved_frame_count` 等），缺的是把它们原样输出，而不是收成一句。
2. 「没有行情」与「因子没冻上」在快照里本来就分着（`omitted` 对 `instruments`），C 只是把已有的区分带到报告。改动面是 `load_inputs`／`collect` 里技术维度那一支（`dimensions.py:454-467`），不碰 `scalar()`、`financial_pit()` 与基本面文案。缺口的 `key` 与 `reason` 都不变，今日页不受影响（它只显示 `user_input_missing` 的证券级缺口，`todayView.ts:167-168`）。
3. B 的「没有版本行」会给每只股票都写标记（合入后、日批跑起来之前所有股票都是这个状态），等于改了快照 instrument 的形状（`_instrument`，`daily_snapshot.py:174-191`）与契约 `daily-snapshot-from-bars.md`。而生产侧的原因（包不完整等）发生在建快照之前，B 也带不到报告里，除非另存回执。建议另立一单。
4. 契约 `horizon-inputs-base.md:320` 写了「不新增错误码」，那一句属于正式重跑闸门（该文件 §6）；S2 不动闸门（§8），新增的缺口串只在日报缺口里。

**选别的改哪里**：选 A → 去掉测试点 18；选 B → §6 契约同步多一行，§5 多一处 `freeze()` 写标记，测试点 18 改为断言原因码。

### 4.7 题⑦ 谁来触发、截点与全池每天一遍的成本

**现状（读码与实测）**

- 入口只有单码 CLI：`python -m app.cli.daily_adjustment --owner --code --start --snapshot [--complete-sha256] --apply`（`cli/daily_adjustment.py:16-50`），没有登记进 `COMMANDS`（`cli/__main__.py:28-48`），没有调度。
- **每次调用都整包解码一次**（`:34`）。实测（合成文件 195,000 条、5.66 MB、全零密钥表、本机）：一次 2.2–2.4 秒，三次分别 2.24／2.37／2.27 秒。
- **「全池」是本人宇宙**：合格持仓 ∪ 本人有效自选里的在市股票（`daily_bars.py:976-1011`）；不在宇宙里的码被 `owned_scope_required` 拒。N 是几十到几百，不是全市场。
- **窗口是 15 分钟**：锚点日的日线必须已是最终值且已入库（`fetched_at` 不早于 17:10，`daily_finality.py:12`、`horizon_adjust_inputs.py:198-202`）；登记与派生必须早于 17:30（`horizon_adjust_daily.py:85-86`、`:94-95`、`:125`；`ANALYZE_AS_OF`，`daily_snapshot.py:27`）。例行本人日线收盘批次在 17:15–17:30 才受理（`benchmark_before_report`，`ingest/daily_bars_schedule.py:20-22`；`ingest/benchmark_close.py:96-114`）。都是北京时间，换成丹佛时间是 02:15–02:30。
- 日报的 owned 快照在日线就绪后由日批立刻构建（`workers/daily.py:176-181`，另一路 `:114-117`），构建时才冻结（`daily_snapshot.py:362-373`）。
- 每码成本（按代码数出来的，未实测）：两个事务，约 25 条 SQL，一把按码咨询锁，`pipeline_runs` 里一条完整观察回执。每天每码一行，payload 随窗口变长（每个开市日一条因子）。
- `--complete-sha256` 是人工给的参数：「只收经核实的完整替换回执摘要」（`cli/daily_adjustment.py:22-24`）。
- 窗口起点 `--start` 也是人工给的。它必须不晚于日报快照的第一个会话，否则 RSI 出不来（探针 §2.6：`prepare` 要求窗口内收盘价全部非空，`pipeline.py:248`；快照会话从宇宙内最早一根日线起算，`daily_snapshot.py:353-356`）。

**选项**

- **A：沿用单码 CLI，外部循环。** 脚本对宇宙逐只调用。耗时约 2.3 秒 × N：50 只约 2 分钟，300 只约 12 分钟，占掉 15 分钟窗口的大半到全部。
- **B：新增批量入口。** 同一进程读包、解码一次，按 `daily_universe` 逐码各走 S1 的两个事务（同一把按码锁）；一码失败不回滚其他码，末尾按原因计数；`.BJ` 与宇宙外的码给明确码；缺 `--apply`、缺包、坏包在解码前拒绝。`--start` 缺省取本人宇宙里最早的最终麦蕊日线日，可用参数覆盖。触发仍是人工或外部定时。
- **C：并入日批。** `workers/daily.py` 在构建 owned 快照之前、日线就绪之后自动跑一遍（受开关控制，失败不阻断日报）。

**推荐：B 落在 S2 的实现里；C 另立一单，前置条件写清。待裁定。**

**依据**

1. A 在 N 超过几十只时赶不上 17:30，而且每只重复解码同一份文件。
2. B 的固定开销是一次解码（约 2.3 秒），其余与 N 成正比且是毫秒级；不改 S1 的事务结构与锁。
3. **只做 B，缺口不会自动消失**：窗口在丹佛时间凌晨 2:15–2:30，人工每个交易日触发不现实，必须有调度。能让它每天发生的是 C 或外部定时，所以「是否消除现象」取决于这一题的裁定，而不只取决于代码。
4. C 不建议与放行本体同一个 PR：它改 `daily_batch` 的流程与回执形状，并且有三个未落地的前置——① 完整替换证明的自动来源（现在是人工参数，见 §4.8）；② 触发时序：日线终值入库之后、owned 快照构建之前；③ 失败不阻断日报（日报照常出，缺口照旧）。S1 方案 §11 也把「最终调度与日报端到端」列为未验证。
5. `--start` 的缺省取法是为了 RSI：取宇宙内最早的最终麦蕊日线日，序列就能覆盖快照的全部会话；日历覆盖不到那么早时报 `window_calendar_incomplete`，由操作者显式给 `--start`。

**选别的改哪里**：选 A → 去掉测试点 17，另立「外部循环脚本」一单；选 C → §5.4 改写，§10 多一步与一个开关，测试点 17 加「日批失败不阻断日报」。

### 4.8 七题之外的一个待裁点：零事件派生是否必须带完整替换证明

**现状**：05:50 裁定②的字面是「gbbq 快照完整（记录数校验通过）才可派生」，10.2 的 `records_verified` 也定义为记录数校验。S1 只对**撤回**要求完整替换证明，登记事件不要求（`horizon_adjust_inputs.py:170-178`）；完整观察回执也只在带了证明时才写（`:178-186`）。调研 §4.2 把完整替换证明列为四类证据之一。

- **选项 1：只要求记录数校验**（裁定字面）。没有 `--complete-sha256` 也能派生零事件序列；`receipt_id` 只是内容哈希，库里没有对应的观察回执行。
- **选项 2：还要求完整观察**（与撤回同门槛）。`registered.complete_observation_id is not None` 才派生；`receipt_id` 对应库里一条 `status="ok"` 的观察回执。

**推荐：选项 2。待裁定。**

**依据**：零事件与撤回是同一类判断，都靠「记录不在包里」这个负事实。一个格式完好但只含部分股票的文件，记录数校验挡不住，却足以把有事件的股票读成零事件，冻进去的是错的数；S1 正是因此只让带证明的快照撤回。代价是日批必须拿得到 `--complete-sha256`，与题⑦的 C 绑在一起。

**选别的改哪里**：选 1 → §3.3 第 3 条删掉，测试点 5 改为断言「不带证明也派生、`records_verified` 为真」。

## 5. 读者与生产改动点

### 5.1 读者六处

§3.4 的判据函数是唯一的真相，六处都调它。

| # | 位置 | 改法 |
|---|---|---|
| 1 | `features/horizon_adjust_factors.py::_snapshot` `:156-160` | 没有 `ex_rights` 依赖时：payload 是合法零事件行 → 返回 `payload["snapshot_sha256"]`；否则照旧抛 `snapshot_sha256`。入参多带 payload |
| 2 | `_check_materials` `:181-183` | `:183` 把 payload 传给 `_snapshot`，相等检查原样成立；后面的参考收盘、日历检查与事件循环不动，零事件行返回空映射 |
| 3 | `_store` `:243` | `max(..., default=<trade_dates[-1]>)`；锚点日不晚于今天已由 `:242` 保证 |
| 4 | `_event_visibility` `:376-385` | 代码不改；第 1、2 处放行后它自然返回空映射而不是 `None` |
| 5 | `_read` `:460` | 零事件行按「事件集为空」进入取因子分支。**只对日报冻结路径开放**：`_read` 加一个缺省关闭的关键字，只有 `read_adjustment_factors`（`:406-411`，`_capture` 是它在 app 里的唯一调用方）打开；正式重跑闸门走的 `_window_gaps`（`:544`）不打开，零事件行在那里仍是缺口 |
| 6 | `reports/adjustments.py::_materials_current` `:51-56` | 零事件行的 `source` 取自 `zero_events_source["source"]`，跳过 `len(sources) != 1`；`:66-71` 对零事件行不给 `_retired_events()` 豁免 |

另加一处收窄：`register_version`（`horizon_adjust_factors.py:212-223`）对带 `zero_events`、`basis` 或 `zero_events_source` 的 payload 一律拒绝（新码 `zero_events_registrable_only_by_producer`）。零事件行只能由 `produce_adjust_factors` 在 §3.3 全部满足后写入。

**不改的**：读者键、取代语义、`_eligible()` 其余判据、`_capture()` 四项、`frozen_factors()`、`_retired_events()` 本身、`register_version()` 对既有输入的拒绝。

### 5.2 生产

| 位置 | 改法 |
|---|---|
| `ingest/horizon_adjust_daily.py::_window` `:41-59` | 把会话与日历的计算（`:56-58`）提到空返回之前，零事件时同样报 `window_calendar_incomplete` |
| `produce_owned_close` `:103-108` | `selected` 为空不再 `return None`，改走零事件分支：按 §3.3 逐条检查 → 取锚点日参考收盘（`_bars`，`:62-74`）→ `register_reference_close`（`:115-116`）→ 调 `produce_adjust_factors`，事件依赖为空、日线依赖只有锚点日那条 |
| `produce_owned_close` 开头 | 加一条：代码以 `.BJ` 结尾即拒（`adjustment_unsupported_identity`）。CLI 的正则（`cli/daily_adjustment.py:30-32`）只护住 CLI 这一个入口，批量入口和将来的日批都走 `produce_owned_close` |
| `features/horizon_adjust_factors.py::produce_adjust_factors` `:287-327` | 加一个可选入参携带来源块；`:297` 的键在事件依赖为空时取自它；payload（`:320-325`）多三个键（§3.2）；`_store` 调用（`:326-327`）不变 |
| `ingest/horizon_adjust_inputs.py::register_rights` `:187-189`、`RegisteredRights` `:26-30` | 回报本轮写下的撤回头（题⑤的 C 要用）。不改回执形状，不加表、不加列 |

**`records_verified` 何时为真**：只在 `source_evidence()` 通过（`horizon_adjust_inputs.py:38-47`）且本次是完整观察（取决于裁定⑧）之后写入。读者见到 `true` 即信任，另做行内一致性核对（§3.4）。

### 5.3 原因码（名称可由实现人调整，语义不可）

| 码 | 出现在 | 含义 |
|---|---|---|
| `zero_event_requires_complete_observation` | 生产 | 本次没有完整观察（取决于裁定⑧） |
| `zero_event_after_retraction` | 生产 | 锚点日当天登记过撤回头（取决于裁定⑤） |
| `adjustment_unsupported_identity` | 生产／CLI | 北交所或身份不符（S1 已有，S2 多一处检查） |
| `zero_events_flag`、`zero_events_source`、`zero_events_inconsistent`、`zero_events_factor`、`zero_events_dependency` | 读者 | 认定失败的五类：标记不全、来源块不全或未验证、与审计对不上、因子非全 1、依赖自相矛盾 |
| `zero_events_registrable_only_by_producer` | `register_version` | 带 `zero_events` 标记的 payload 不能经它登记 |

沿用的 S1 原因码不重复列（`truncated_file`、`unproved_frame_count`、`snapshot_out_of_order`、`reference_bar_required`、`window_calendar_incomplete`、`owned_scope_required`、`registration_outside_cutoff` 等）。日志只记码与计数，不记 payload 内容（沿 `adjustments.py:187-191` 与 S1 用例 `:601-614` 的规矩）。

### 5.4 入口（取决于裁定⑦）

推荐项 B：新增 `python -m app.cli daily-adjustment --owner <uuid> --snapshot <path> [--complete-sha256 <hex>] [--start <date>] --apply`，登记进 `COMMANDS`。单码 CLI 保留不动。输出每个原因码的计数与派生、跳过的只数。

## 6. 契约同步（随 S2 实现 PR 一起提；每条取决于对应题的裁定）

| 文件:行 | 现在的话 | S2 改什么 |
|---|---|---|
| `docs/contracts/horizon-inputs-base.md:135`（§3.1 payload 表） | 「…纯合成明确 synthetic，不把空事件集合自动解释为因子 1」 | 加限定：零事件序列必须显式标 `zero_events`、`basis` 与 `zero_events_source`，读者只认显式标记，仍不自动解释（题②③） |
| 同文件 `:93`（§2 A1-3） | 「…缺因子不补 1，返回 `adjust_factor_missing:<date>`」 | 补一句：已证明覆盖范围内无生效事件的序列，因子 1 是乘积结果，按 §3.1 零事件序列登记，不属于补 1（题①） |
| 同文件 `:361`（§7.1 第 1 条） | 「不得无条件装载空因子列表」 | 补一句：零事件序列的 `factors` 逐交易日显式为 1，不是空列表；正式重跑闸门不在本次放行范围 |
| 同文件 `:165-284`（§3.4 键名表） | 没有三个新键 | 加 `zero_events`、`basis`、`zero_events_source` 三行，并写明两个 `snapshot_sha256` 的含义（题②） |
| 同文件 `:224`、`:320`、`:333` | 「允许 []，表示无因子，不得解释为 1」「不新增错误码」「空序列均无可用因子并保留缺口」 | **不改**。前两句正是 S2 逐日写 1、不动闸门的依据 |
| `docs/contracts/multi-source-ingest.md:74`、`:77` | 「最早交易日因子为 1」；北交所不补 1 | **不改**，是依据。北交所保持缺口 |
| `docs/contracts/trading-calendar-exrights.md:35`、`:47`、`:63`、`:70` | 缺因子不补 1；北交所保持缺口 | `:35`、`:70` 各加半句区分「缺因子」与「已证明无事件」；`:63` 北交所一句不动 |
| `docs/contracts/daily-snapshot-from-bars.md:72`、`:96` | owned 快照不写 factors；缺因子走 `adjust_factor_missing` | **不改**（求值路径不变）。题⑥选 B 才要改 instrument 字段说明 |

## 7. 测试点

虚构码 999991–999995；沿用 `tests/backend/unit/test_daily_adjustment_s1_pg.py` 的夹具与 `produce`／`freeze` 两个辅助函数。

1. **零事件正例。** 完整观察、包里没有该码 → 返回一个版本行：`payload.zero_events is True`、`basis == "zero_events"`、来源块五键齐且 `records_verified is True`；`factors` 条数等于 `trade_dates`、每项 `value == "1"`；`source_key == payload.snapshot_sha256 == K`（取决于题②）；`dependency_ids` 只有锚点日那条 `daily_bar`；`_intact` 成立；`scope == "per_licence"`。`freeze()` 得到四键加 `factors` 的证明，`version_id` 是这一行；`load_inputs` 的 `f.close_qfq`／`f.high_qfq`／`f.low_qfq` 等于原价。
2. **不是补 1。** `payload.factors` 非空且逐日为 1；把同一行克隆成 `factors == []` 后 `freeze()` 为空。`prepare` 对空因子列表全空的行为由既有 `test_missing_factor_stays_gap_not_one` 继续钉住。
3. **未标记的空依赖仍拒（负例）。** 既有 `test_registration_rejections` 不改不回退；另加一例：带 `zero_events` 标记走 `register_version` 被拒（`zero_events_registrable_only_by_producer`），仍无 `adjust_factor` 行。
4. **四种情形**（取决于题①）。(a) 包里没有该码 → 派生；(b) 只有 `category=2` 的记录（夹具的 `record(..., category=2)`）→ 按裁定；(c) 事件除权日早于 `start`，以及除权日晚于锚点日 → 按裁定；晚于锚点日的那条事件头不使读者拒绝；(d) 最后一个事件被撤回 → 与测试点 11 合并断言。
5. **完整性门槛（负例，取决于裁定⑧）。** `complete=False` 的空快照 → 不派生、无版本行、无完整观察回执、`freeze()` 为空、原因码 `zero_event_requires_complete_observation`。S1 的四种坏包（`:285-293`）照旧整包拒绝。
6. **北交所仍是缺口（负例）。** `999991.BJ` 走 CLI 与 `produce_owned_close` 都被拒，无任何行；`compute_adjust_factors` 的 `.BJ` 分支不变。
7. **截点内出现事件头（必加）。** (a) 零事件序列派生后，同日截点前用 `register_rights(complete_sha256=None)` 再登记一条窗口内事件 → `freeze()` 为空；(b) 该事件登记晚于 17:30 → 当天仍冻上，次日不冻；(c) 事件的除权日早于 `coverage_start` 或晚于锚点日 → 不影响；(d) 事件头分叉 → 不冻；(e) 只有撤回头 → 照常冻上。
8. **同日竞态与取代**（取决于题②）。上午零事件序列、下午事件登记并重派生 → 只有一个头，冻上的是事件序列，因子不全为 1；事件被撤回后派生出零事件序列 → 只有一个头。同一个观察时间重放 → 返回同一个版本行。
9. **观察时间单调。** 迟到旧包（取得更早、带事件）报 `snapshot_out_of_order`，零事件序列照常冻上。即 `:507` 用例就地改写后的后半段。
10. **跨日**（取决于题④）。D1 零事件序列冻上；D2 新观察派生出 D2 序列 → D2 冻上，D1 仍用 D1 的证明；D2 没有派生 → D2 为空，D1 不受影响。
11. **撤回后转零事件的时机**（取决于题⑤）。按裁定断言撤回当轮与当天的返回值与 `freeze()`；下一交易日（或下一次观察）派生出零事件序列并冻上。
12. **参考收盘与日历守卫照旧（负例）。** 锚点日无最终麦蕊行 → `reference_bar_required`；日历缺一天 → `window_calendar_incomplete`（零事件时现在也会算到）；登记晚于 17:30 → `registration_outside_cutoff`；不在本人宇宙或无活跃证照 → `owned_scope_required`。
13. **回滚（事务）。** 在零事件分支里注入异常 → 没有 `adjust_factor`、没有新 `daily_bar` 行，完整观察回执保留；去掉注入重跑成功。两会话负例：提交前另一会话 `freeze()` 为空，提交后才有证明。
14. **读者真值表（负例）。** 对 §3.4「拒」的每一行造一条克隆行：`zero_events: false`、缺 `basis`、`basis` 是别的值、三个键只带一两个、来源块缺键、`records_verified: false`、`receipt_id` 与审计不符、带事件依赖、没有日线依赖、`factors` 含非 1 的值 → `freeze()` 为空；对已冻的证明做同样的改动，`frozen_factors()` 返回空。
15. **正式重跑闸门不变。** `formal_rerun_gate` 对零事件行仍记 `adjust_factor_missing`，`ok` 为假。
16. **审计**（题⑥）。`freeze()` 的两条日志各带计数，且不含 payload 细节（沿 `:601-614`）；生产侧每个拒绝原因各输出一次计数。
17. **批量入口**（取决于题⑦）。`read_gbbq_file` 只被调用一次（打桩计数）；逐码独立事务：第二只注入失败后第一只的行仍在、第三只照常；末尾计数对得上；`.BJ` 与宇宙外的码有明确码；缺 `--apply`、缺包、坏包在解码前拒绝（沿 `:139-152`）。
18. **缺口文案**（取决于题⑥）。在 `omitted` 里的码 → 「没有行情」一类的缺口串；有序列但没冻上 → 「复权因子未就绪或未通过核验」；冻结成功的没有缺口。前端对应用例各一条。

**RSI 的一处陷阱**：S1 夹具的收盘价是常数（`test_daily_adjustment_s1_pg.py:93-98`），全 1 因子下收盘序列平直，`dimensions.py:240-243` 按既有规则把 `f.rsi14` 置空。要断言 RSI 有值，另造逐日变化的收盘价，不改 S1 用例的夹具。

**既有用例的去留**：`git diff <base> -- <测试文件> | grep -E '^-def test_'` 必须为空。就地改期望的只有两处：`:246` 与 `:507-515`（空快照从「返回 `None`、不冻」改成「返回零事件版本行、冻上」）；`:258-262` 随题⑤。新用例写在文件末尾或新文件；新文件照 S1 的做法在 `tests/ci-groups.yaml` 登记。

## 8. 不做与边界

- 不放行未标记的空依赖；不放宽 `register_version()`；不改读者键与取代语义。
- 不改 `frozen_factors()` 的「只否决不回填」；不回填历史日报；只对新快照生效。
- 不放行正式重跑闸门里的零事件行（`formal_rerun_gate`、`_window_gaps`）；要放行另裁。
- 不把 `mairui_jnfh` 事件放进 horizon 版本层（沿 S1 方案 §10）。
- 与 G3 无交集：不碰 `scalar()`、`financial_pit()`（`dimensions.py:264-301`、`:304-365`）与基本面文案；两者都要新快照才生效。
- 北交所保持 `adjust_factor_missing`，不补 1。
- 不做日批自动触发（题⑦的 C 另单）；不做快照内拒绝码（题⑥的 B 另单）；不扩事件定义（扩缩股等类别）。
- 不调麦蕊、不改运行树、不清 HALT／STOP、不删数据、不重启服务；输出不含证券代码、价格、持仓金额、user_id、licence_id、令牌。

## 9. 未验证

1. 真实 gbbq 文件上的行为：本文只在合成文件上跑过解码与纯函数。真实文件的尾部格式、`category` 分布、零事件股票在生产库里有多少，都没有核（沿调研 §七）。
2. 「完整替换证明」在实践中是什么：S1 把它留成人工参数，谁产生、怎么核实没有落地。题⑧选严时，它是日批能否自动化的前提。
3. `obtained_at` 是读文件的时刻（`gbbq.py:55`），不是通达信的发布时刻。文件当天没更新时，「够新」只证明今天读过。这对事件路径与零事件路径同样成立；S1 没有记录文件的发布信号，本文不改五字段 evidence 的形状（S1 用例 `:213` 断言恰为五项），记为残留风险。
4. 17:15–17:30 窗口在本机的实际余量：日线终值几点入库、owned 快照几点构建、日批失败后会不会重建，都没有实测。
5. 每码「约 25 条 SQL」是按代码数出来的，没有实测；N 上百时的总耗时未测。
6. 存储增长：每天每码一行、payload 随窗口长度线性增长，没有按真实宇宙大小与窗口长度估算年增量。
7. 报告侧区分两类缺口（题⑥的 C）会改动若干钉着现有缺口文案的后端与前端用例，具体哪些没有逐个核。
8. pytdx 密钥表与解码器在 S1 合入后没有变化，本文沿用其行号。

## 10. 实施顺序与门禁

1. 裁定 §4 的七题与 §4.8（可只回选项串，例如「①1 ②A ③A ④A ⑤C ⑥C ⑦B ⑧2」）。
2. Kimi／ai.2 反证（ROLES 的分工）；方案按反证修订。
3. 拆单建议（由组长定）：**S2-a** 放行本体——读者六处、`register_version` 收窄、生产两处、原因码、测试点 1–15、契约同步；**S2-b** 批量入口与可观测性——入口、`freeze()` 计数、缺口文案、测试点 16–18。各自可独立回退。ai.4 实现。
4. ai.0 非作者评审，先核三样：§3.4 真值表每一行都有对应用例；测试点 7 的五个子情形齐；`git diff … | grep '^-def test_'` 为空。
5. CI：主 CI 与范围安全检查全绿；组长按 DIRECTION 13:58 节合入。
6. 同步 8080（ai.0）：无迁移、无补算。
7. 按题⑦的裁定落实触发（外部定时，或另单并入日批）；再由非作者做只读验收：新快照上零事件股票四项有值、北交所仍留缺口。
8. 任何一步与本文口径冲突，或实现时发现 §2.3 六处之外还有「至少一条权息依赖」的假设 → 报 DECIDE，不自行改。

**回滚**：没有迁移、没有新表新列。回退代码后，已写入的零事件行留在表里无害——旧读者在 `_check_materials` 抛错，`freeze()` 计数后跳过，这些股票回到缺口。S2 存量期间冻进快照的零事件证明，回退后被旧读者否决（`frozen_factors()` 返回空），四项变回空值，不会出错的数。不需要删数据。

## 11. 本版改了什么（v1，初版）

初版，没有前一版。相对调研改了或新增的：

1. 行号全部换成 `main@e1aa783d` 的（调研里 S1 的行号取自 a0a40afd；合入后本文引用的这些文件行号未变，`_materials_current` 的两处为 `:54-55`、`:56`）。
2. 「截点内无事件头」的说法校准：检查本身在 `_materials_current` 里已有，对零事件行不可达（§2.4）。
3. 题②指出选项 B、C 会让两个头并存，引 S1 用例 `:368-369` 为证；题⑤指出选项 B 会被重跑退化成 A。
4. 题⑥给出不改快照形状的做法（用 `omitted` 判「没有行情」）。
5. 题⑦补了读码与实测得到的事实：整包解码约 2.3 秒；宇宙是本人持仓加自选；窗口是 17:15–17:30（北京）；`--start` 与 RSI 的耦合（探针）。
6. 新增一个待裁点 §4.8（完整替换证明是否为硬前提）。
7. 新增三条只收紧、不放宽的项，评审可删：`register_version` 拒收带标记的 payload（§5.1）；零事件行不给 `_retired_events()` 豁免（§5.1 第 6 处）；读者要求因子全为 1 且与 `integrity_audit` 一致（§3.4）。
8. 明确正式重跑闸门不在放行范围（§5.1 第 5 处、§8）。
