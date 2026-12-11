# DAILY-ADJ-S2-PLAN｜零事件股票复权四项放行（S2）｜v4.1

- 抬头：v4.1，2026-12-10 21:53 MST（America/Denver）｜作者：ai.1（Claude）｜v4.1 只改三处文字（测试点 19(e)(f)、§5.4 的 `zero_event_source_not_updated`、§10 第 5 条的降级演练：修改时间不是当日或晚于观察时刻的归 `_missing`，同摘要／无可信基线才归 `_not_updated`），其余与 v4 相同｜状态：**九题已裁定**（orch/tmux-direction@2c494aa5，16:30 节）：「①2 ②A ③A ④A ⑤C ⑥D ⑦D ⑧2 ⑨R1」；其后 16:38 节定了题①的守卫口径 C、16:42 节定了白名单只追 category 5（16:50 结单：不收，白名单保持为空）、16:45 节把题⑨的通道改为本机客户端旁证、定了不引入 pytdx，16:55 节定了密钥表的做法（默认不切换）；17:06 节定了每日回执的部署走既有受控维护入口，20:20 节定了定时改 WSL 用户级，21:12 节裁定了密钥表的去向。合入条件：Kimi 的反证与 ai.0 的评审都通过
- 来源：v1（同分支提交 `d48cb7a0`，其来源见本节末「v1 的来源」）＋非作者反证 `cli-queue/done/DAILY-ADJ-S2-ZEROEV-1210/redteam.md`（ai.2 Kimi；逐节成立 4／需改 8／不成立 0，阻断 7 条；v2 据此修订）＋ai.0 对 v2 的评审 `…/review-v2.md`（需改 4 项）＋Kimi 对 v2 的复核 `…/redteam-v2.md`（七条阻断 5 解决／2 部分）＋ai.0 的 B 类计数 `…/bclass-count.md` 与 Kimi 的白名单复核 `…/whitelist-review.md`＋DIRECTION 的 16:30、16:38、16:42、16:45、16:55 节＋派单 `pane/DAILY-ADJ-S2-V3-1210.md`（16:22 MST）与七张追加单及 16:31 MST 的一条追加消息（v3 据此修订）＋ai.0 对 v3 的评审 `…/review-v3.md`（需改 5 项）＋Kimi 对 v3 的反证 `…/redteam-v3.md`（必改 7 项，前 5 项与 ai.0 同题）＋DIRECTION 的 17:06、20:20 节＋部署包 `ds/DAILY-ADJ-S2-DEPLOY-1210@53c957a3`（PR #936）＋派单 `pane/DAILY-ADJ-S2-V4-1210.md`（20:52 MST）；v4 据此修订。
- 基线：`origin/main@d7d9a53e`。它与 v1 的基线 `e1aa783d`、v2 的 `5ac84ce0` 之间只多文档与 mergeq 脚本的提交，本文引用的代码、测试、契约、前端文件与之相同；与评审 v3 时的 `cd030cd8` 相比，`src`、`tests`、`docs/contracts` 没有差量（本单复核过）。行号相对 `src/backend/`；部署包的行号相对 `ds/DAILY-ADJ-S2-DEPLOY-1210@53c957a3` 的 `deploy/`；前端相对 `src/frontend/src/`；契约相对 `docs/contracts/`。
- 范围：S1（有事件股票）已合入；本文只写零事件股票的放行。G3（`np_yoy_latest`）不在内。
- 本文只写方案：不改代码、不改运行树、不改库、不调麦蕊。测试点只用虚构码 999991–999995。
- **九题已裁定**：调研 §4.6 的七题在 §4.1–§4.8，v2 新增 §4.9（来源证明由谁、经什么通道安装），v3 新增 §4.10（白名单）。选项串是「①2 ②A ③A ④A ⑤C ⑥D ⑦D ⑧2 ⑨R1」，与 v2 的推荐相同；每题写现状、选项、裁定与依据，题末的「若改裁，改哪里」留作对照。§5 起按裁定落笔，随裁定变化的位置标「按裁定几」。没有还开着的待裁点。
- 证据等级：「读码」＝读 `main@d7d9a53e` 的代码（与 `5ac84ce0` 相同），没有查生产库、没有跑既有测试；「探针」＝在只读快照上用合成数据跑纯函数（§2.6、§4.7）；「一次性库实测」＝在本机临时 PostgreSQL 上用 5 个虚构码跑 S1 的派生（§4.7）。真实 gbbq 文件上的行为一律未验证（§9）。
- **v1 的来源**（备查）：本文说的「调研」指前置调研 `cli-queue/done/DAILY-ADJ-S2-PRE-RESEARCH-1210/` 的结果文件（§ 号照该文件）；「S1 方案」指 `ds/DAILY-ADJ-S1-1210@3e38c7c9` 的 `docs/tmux/DAILY-ADJ-S1-PLAN.md`（v3）；「旧方案」指 `ds/DAILY-NOSOURCE-1210@4e9362df` 的 `docs/tmux/DAILY-NOSOURCE-G1G3-PLAN.md`，05:50、06:50 两个裁定出自它的派单。v1 的派单是 `pane/DAILY-ADJ-S2-ZEROEV-1210.md`（14:22 MST），依据 DIRECTION 13:45／13:58 节（orch/tmux-direction@510c659c）。
- **麦蕊双证源分段实施补篇（21:12／21:28 节裁定生效，v3.1 上下篇）**：S2-C1～C3 与 S2-T 主生产源已扩展为麦蕊 `jnfh`＋历史日线 `d/n`＋`d/b` 同证双证闭环（单用户 `boliu` 自用），全节覆盖关系与 `S2-C1／S2-C2` 契约见 [`docs/tmux/DAILY-ADJ-S2-MAIRUI-ADDENDUM.md`](./DAILY-ADJ-S2-MAIRUI-ADDENDUM.md)，`S2-C3` 日报分类、20 条测试矩阵与 `U1/U2/U16` 待真调常数见 [`docs/tmux/DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3.md`](./DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3.md)。
- **本文件保留效力**：多源公共骨架（`source_key="cumulative"`、`_store` 唯一写入汇点持锁核裁决、读取开关仅对日报 `_capture` 开放、五类八串缺口框架及 S1 既有 `tdx_gbbq` 回归面）继续有效；凡涉生产源、锁序与键约束、17:15 窗硬门、历史分类证照锚定及原 `§7–§9` 覆盖与撤销关系，一律按上述两份补篇执行。

## 0. 一页结论（给裁定人）

| 项 | 内容 |
|---|---|
| 零事件序列是什么 | 一条普通的 `adjust_factor/derived` 版本行：因子逐交易日显式写 1（`compute_adjust_factors` 对空事件集的乘积），比事件序列多三个键 `zero_events`、`basis`、`zero_events_source`，审计块里多一个来源证明块。不是补 1，也不是空因子列表。 |
| 现在挡在哪 | 派生：`horizon_adjust_daily.py:105-106` 提前返回。读者：六处「至少一条权息依赖」的假设（§2.3）。冻结：没有版本行就静默跳过（`adjustments.py:183-184`）。 |
| 改多少 | 读者六处（§5.1）＋写入路径守卫（§3.6）＋生产（零事件专用生产者、解码器回报被跳过的记录、来源证明读口，§5.2、§5.3）＋批量入口与调度（§5.5）＋报告分类（§5.6）。部署与定时不另设计，照 #936 的部署包（§5.5）。无迁移、无新表、无新列。 |
| 必加的守卫 | ①「覆盖范围内、截点可见的未撤回事件头必须为空」——这条检查现在对零事件行不可达（§2.4），S2 让它可达并用测试点 7 钉住。②零事件行与事件行的逻辑头相同（§2.7）。③零事件行只有专用生产者写得出，写入边界自己取观察锁，核锁内最新的完整观察、逐码裁决与唯一的锚点依赖（§3.6）。④来源证明必须是当日的、独立于调用方的（§3.5）。⑤跳过记录按 C 守卫逐条判断：类别不在白名单、无法归属、日期在窗口内或晚于窗口起点，命中任一即不放；无法归属的记录整包不放（§3.3、§4.1）。 |
| **能否消除现象** | **修正阻断后，且可信证明与调度同时到位才可。** 只合入代码（§10 的 S2-C1–C3）时，零事件股票仍然留缺口；日报会把它们归到「功能或调度未做」或「证明缺失」，不再显示成笼统的无数据源。要让缺口消失，还必须落地来源证明（S2-S，每日回执）和 17:30 前的每日触发（S2-T）。**白名单目前为空，所以按裁定①2 现在一只也放不了**（§4.10）：读者、守卫、生产者、报告分类照做，缺口与类别如实。回执生成器上线并验收之前，对外只报「代码就绪」；之后日报写的是「每天有来源（客户端）」，不是官方证明。 |
| 九题裁定 | ①放行 A、C，D 按题⑤，B 拒；跳过记录按 C 守卫逐条判断（16:38 节）｜②`payload.snapshot_sha256` 与 `source_version` 写 K，`source_key` 保持现行的 `"cumulative"`｜③payload 顶层 `basis`｜④每天一份｜⑤撤回所在交易日不转、下一交易日起转｜⑥报告层分四类（没有行情／证明缺失／读者拒冻／功能或调度未做），另设一类「按设计保留」｜⑦批量入口＋17:30 前的触发槽位＋失败降级＋验收，作为一个交付闭环｜⑧必须完整观察，且完整替换证明只认来源证明｜⑨R1：通道是本机通达信客户端的 gbbq 加 ai.0 每个交易日自动生成的回执（客户端旁证级），读口按受保护回执实现。出处：orch/tmux-direction@2c494aa5（16:30 节）及 16:38、16:42、16:45、16:55、17:06、20:20 节。 |
| S1 回归面 | 目标是 18 个既有用例的断言一行不改：不带来源证明时，空包的结果与今天相同（`None`）。既有函数与数据类只加带缺省值的新字段或新关键字。实现时以 `git diff` 为证（§7 末）。 |
| v4 相对 v3 | 并入 ai.0 评审的五项必改与 Kimi 反证的七项必改（前五项同题；对照表见 §11.5）：运维裁定（17:06、20:20 节，定时与部署照 #936 的部署包；21:12 节，密钥表的去向）、写入边界自己取锁并核最新完整观察、C 守卫与契约同口径、来源未更新的负结果接生成器、日报先认明确根因、三包先后 C1 → C2 → C3、测试点的内部矛盾与旧字段。九题裁定的选项与语义没有动。**现状**：白名单为空，裁定①2 的放行数为 0（ai.0 的重算）；S2 的主体不等白名单 |

**v2 查出的四件新事实**（v1 没有，直接影响做法）：

1. **触发不能放进日批的 `analyze()`。** `ANALYZE`、`REPORT` 排在 17:30 的钟点窗口（`workers/jobs.py:582-583`、`:606-609`），而 S1 从 17:30 起拒登记（`horizon_adjust_daily.py:85-86`）。派生必须在 17:30 前由独立槽位写完（§2.10）；裁定：S1 与 S2 共用这一个槽位，它属 S2-T 的硬门。
2. **pytdx 不在依赖清单里。** `src/backend/pyproject.toml:6-20` 与 `uv.lock` 里都没有它，缺了它密钥表读不出来。worker 镜像里装没装，没有核（§2.11）；裁定（16:45、16:55 节）：不引入 pytdx，本地密钥表先做成可配置的只读路径，默认不切换。
3. **仓内已有「不经调用方、应用进程自己造不出来」的证明读法**：受保护挂载上的 root 属主回执（`master/daily_delivery.py:59-106`、`ingest/rate_grant.py:32-103`）。来源证明照这个形状设计（§3.5）。
4. **契约对完整替换的既有定义是「包 sha256 与清单相符」**（`multi-source-ingest.md:176`），并写明下载时点「只能从 manifest 或文件时间旁证」（`:224`）。日批缺的正是每天有一份可信的清单（题⑨；16:45 节：由 ai.0 的工具每个交易日自动生成，客户端旁证级）。

## 1. 目标与验收口径

日报复权四项（`f.close_qfq`／`f.high_qfq`／`f.low_qfq`／`f.rsi14`）对零事件股票每天有来源。v2 把「做到」分成两级，名实相符。

**代码就绪**（§10 的 S2-C1–C3 合入并同步）：零事件行读者认得、专用生产者写得出、批量入口与报告分类可用。此时缺口照旧，只是日报说得出属于哪一类。只能报「代码就绪」，不能报「每天有来源（客户端）」。

**每天有来源（客户端）**（S2-T、S2-S 落地并验收通过；S2-S 是 ai.0 的每日回执生成器，不需要用户批外网）：代码就绪，并且每个验收日都有下面三样证据。前两样是派生的前置；第三样是结果，用于验收与归类，不是前置（v3 改正；ai.0 评审必改 4）。

| 证据 | 是什么 | 缺了会怎样 |
|---|---|---|
| 来源证明回执 | 当日的受保护回执：本机通达信客户端在锚点日更新过这份 gbbq（#936 的生成器写出，§3.5；客户端旁证级） | 不派生；日报归「证明缺失」；生成器留下当日观察而没有正式回执的，写「来源未更新」 |
| 可信完整替换证明 | 由来源证明授权写下、库内 `status="ok"` 的完整观察回执 | 不派生；同上 |
| 当日调度回执（终态） | 17:30 前写成终态的批量回执，库内，带逐码结果（§5.5）。派生时不看它——派生前只核本次已领取的任务、收盘终值和独立证据 | 验收不通过；日报归「功能或调度未做」 |

S2 完成后（「每天有来源（客户端）」这一级）：

1. 通过 C 守卫的零事件股票（情形 A、C）当天新快照能冻上四项，因子全 1；
2. 第二天（新观察、仍无事件）新快照仍冻上，沿 S1 的跨日规则；
3. 下列情形仍留缺口，并且日报说得出类别：没有行情；来源证明缺失、过期或与文件不符；没有完整观察；该码的跳过记录命中 C 守卫的任一条件（情形 B），或文件里有无法归属的跳过记录；截点内出现事件头；事件头分叉；北交所；锚点日没有最终日线；日历不全；撤回当天（裁定⑤）；当日没有触发，或没在 17:30 前跑完；
4. 未标记的空依赖照旧拒；带零事件标记的 payload 只有专用生产者写得进去（§3.6）；
5. 有事件股票（S1 路径）行为不变；已冻的旧快照不受影响；不回填历史日报。

## 2. 现状与判据（main@d7d9a53e）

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

| 情形 | 含义 | 处置（裁定①⑤与 C 守卫） |
|---|---|---|
| A 从来没有 | 本次观察里该码没有任何记录 | 放行。新股上市后未分红送配是常见例子（baostock 文档举的例子，调研 §6.2） |
| B 只有被跳过的记录 | 该码的记录全被 `decode_gbbq` 跳过（`ingest/gbbq.py:107-108`） | **留缺口。** 跳过的有股本快照、扩缩股、权证等类别，也有 `market` 不是 0／1 的记录（契约 `multi-source-ingest.md:174`：其他 market 含北交所）。跳过发生在代码与日期校验之前（`gbbq.py:109-130` 在其后），所以这些记录连代码都没有校验过。v1 说 B「在版本层与 A 没有区别」，作为现状陈述成立；但**「解码时被丢弃」不等于「不影响价格」**（题①） |
| C 事件都在窗口外 | 有事件头，但除权日不在 `[start, anchor]` | 放行。早于 `start`，或晚于锚点日（已公告未除权）。同时带有被跳过记录的，按 C 守卫逐条判断（16:38 节，§4.1）：三条都不命中才放行 |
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
- **所以**：零事件行若照 v1 用 K 作 `source_key`，同一个 `data_date` 下会与 `"cumulative"` 头并存，`_store` 的取代不发生，读者直接拒。v2：两类派生行的 `source_key` 都是 `"cumulative"`，`source_version` 与 `payload.snapshot_sha256` 都是 K（题②裁定 A）。

### 2.8 写入路径（阻断 3 的事实）

- 派生行只有两条路进表，都汇到 `_store`：`register_version()`（`horizon_adjust_factors.py:212-223`，`produced` 取缺省 `False`）与 `produce_adjust_factors()`（`:287-327`，`produced=True`）。只在 `register_version` 里拒收（v1 §5.1 的收窄），管不到第二条。
- `produce_adjust_factors` 可以被任何拿到连接的代码直接调用。没有权息依赖时它在 `_snapshot(rows)` 抛 `snapshot_sha256`（`horizon_adjust_factors.py:156-160`、`:297`），这是它今天写不出零事件行的唯一原因。v1 §5.2 要给它加一个「携带来源块的入参」，等于把 `records_verified` 交给调用方。
- `records_verified` 今天没有任何写入路径（库里还没有零事件行），所以现状没有误写；风险全在 S2 新开的口子上。
- 依赖方向（v2 写成「`features` 不能反向 import `ingest`」，不准确，v3 改正）：`features/horizon_adjust_factors.py` 今天已经 import 了纯解码与计算模块 `app.ingest.gbbq`（`:21`）；不能做的是从 factor 模块 import `horizon_adjust_inputs`——它反向依赖 factor 模块（`horizon_adjust_inputs.py:14`），会形成循环 import。所以放在 `_store` 里的守卫只用表对象，不调 `horizon_adjust_inputs` 里的函数；需要两边共用的东西（`BareGbbqSnapshot`、`source_evidence()`）留在 `ingest`，依赖它们的专用生产者也放在 `ingest`（§5.2）。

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
| 17:00–17:14 | 回执的定时（#936，宿主侧）：调度包装器每分钟至多调一次写入器；写入器 17:14 起可为「日期对但未更新」的文件留一份观察，17:15 起不再出正式回执；正式回执 17:15 生效、17:30 失效 | `s2-tdx-client-schedule.sh:20-23`、`s2-tdx-client-receipt.py:15-18`、`:88-89`、`:118-122`、`:135-149`（`ds/DAILY-ADJ-S2-DEPLOY-1210@53c957a3` 的 `deploy/scripts/`） |
| 17:10 | 日线终值门槛 `FINAL_AFTER` | `daily_finality.py:12` |
| 17:15–17:30 | 例行本人日线收盘批次受理 | `DAILY_BARS_FETCH_TIME = "17:15"`、`SLOT_WINDOW_S` 15 分钟（`workers/jobs.py:129`、`:115`、`:566-574`）；`benchmark_before_report`（`ingest/daily_bars_schedule.py:20-22`） |
| 17:30 | 分析截点 `ANALYZE_AS_OF`；S1 的登记与派生都要求 `now < cutoff` | `daily_snapshot.py:27`；`horizon_adjust_daily.py:85-86`、`:94-95`、`:125` |
| 17:30–17:45 | `ANALYZE`、`REPORT` 才被排进计划 | `workers/jobs.py:582-583`、`:606-609` |

- **「在 `analyze()` 里、建 owned 快照之前跑一遍」不成立**（v1 题⑦的选项 C）：`analyze()` 最早 17:30 才开始，那时 S1 已经拒登记。
- **冻结只认 17:30 前可见的行**：`freeze` 的探查带 `available_at <= cutoff`（`adjustments.py:176-179`），`cutoff = min(now, 17:30)`（`daily_snapshot.py:41-43`）；派生行的 `available_at` 取写入时刻（`horizon_adjust_factors.py:275`）。所以派生必须在 17:30 前写完，17:30 的分析才冻得上。
- **可用窗口＝收盘批次完成之后、17:30 之前**。余量多大没有实测（§9）。
- **日批读库内回执当就绪证据有先例**：`daily_bars_ready()` 读 `pipeline_runs` 里收盘批次的回执（`daily_snapshot.py:79-117`）。
- **`ANALYZE` 只有这一条入队路径**：钟点计划在 17:30 的窗口里排它（`workers/jobs.py:604-610`），`REPORT` 在它之后入队（`:772-774`）；所以日批不可能早于 17:30 开始。
- **两个定时不是一回事**（v4 新增；ai.0 必改 1）：宿主侧的回执定时在 worker 之外——WSL 内用户级（`ys0210`），17:00–17:14，产出证明（#936，§5.5）；S2-T 的触发槽位在 worker 的钟点计划里——17:15 的窗口，消费证明（`workers/jobs.py:566-574`）。

### 2.11 运行环境：pytdx 不在依赖清单里

- `src/backend/pyproject.toml:6-20` 的 dependencies 没有它；`uv.lock`、`tests/requirements*.txt`、`THIRD_PARTY_NOTICES.md` 里也都搜不到（各 0 处）。`load_pytdx_keys()` 到运行时才 import，缺了就报 `pytdx_unavailable`（`gbbq.py:177-182`）。
- S1 的用例不碰它（全零密钥表，`test_daily_adjustment_s1_pg.py:63`；伪造的 dist-info，`:640-649`），所以 CI 不需要。日批在 worker 进程里跑，那里有没有装，没有核。
- 裁定（16:45 节定方向，16:55 节定做法）：**不引入 pytdx**。A 与 C 并行、B 关闭。A：只写一个可配置的只读路径，加 fail closed 的错误码（`local_key_table_missing`／`unreadable`／`invalid_keys`／`unverified`），**默认不切换**，main 上 S1 现有链路保持原样；在真实表来源确认、样本输出逐条一致之前，不许改成「无表即拒」。C 已结单（Kimi 只读调研，`done/DAILY-ADJ-S2-ZEROEV-1210/keysrc.md`，2026-12-10 17:11 MST）：**来源不可核**——客户端安装目录里没有目标形状的独立文件，86 个 EXE／DLL 的节区与资源项里也没有；只出了位置、大小与整文件哈希，没有输出任何表内容。按 16:55 节③，来源与许可证都没有落地，已报 DECIDE。**21:12 节裁定：选 ①＋③，不选 ②（不找人类要表）。**① A 照常走 PR、非作者评审、组长合入，默认不切换，S1 现链不动。③ S2-T 改评估**不依赖密钥表的事件来源**——首选用户已购的麦蕊数据服务里的除权除息／复权因子数据，走既有麦蕊出口与限额，不新增出网端点；gbbq 客户端文件只作旁证（字节、哈希、更新时间），不解码。评估卡已由 ai.7 出（接口、字段、覆盖年限、更新时间、与本地日线的对齐、缺口处理），Kimi 已反证（必改 6 项，选 A 只能有条件成立，`done/DAILY-ADJ-S2-T-MAIRUI-1210/`），DECIDE 待裁；A 入选后 #932 须再出一稿（§11.5）。在那一裁之前本方案按现行裁定不动；密钥表本身不能写成生产可用。B（tdxdata 0.2.15）：不可固定版本引入——它的 NOTICE 承认移植 pytdx 的解码并使用其常量表，上游清白不成立。实现 ai.4，评审 ai.0。属 S2-T 的硬门，不在 S2-C1／C2／C3 内。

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
    "source_attestation": {"basis": "client_corroboration", "file_mtime": "<客户端写这份文件的时刻>",
                           "receipt_generated_at": "<回执生成的时刻>",  "trade_date": "<锚点日>",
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

- **行本身**：`source_key="cumulative"`、`source_version=K`、`payload.snapshot_sha256=K`，与事件序列行逐项相同（`horizon_adjust_factors.py:326-327`）。真实 gbbq 文件哈希在派生行里只出现在两处：`zero_events_source.snapshot_sha256` 与 `integrity_audit.evidence.gbbq_snapshot_sha256`（两处相等）。题②裁定 A。
- `factors` 逐交易日显式写 `"1"`，不是空列表（契约 `horizon-inputs-base.md:224`：「允许 []，表示无因子，不得解释为 1」）。
- `transform_version` 沿用 S1 的 `owned-gbbq-cumulative-v1`（`horizon_adjust_daily.py:31`），因为是同一个 `compute_adjust_factors`。
- 行的其余字段：`kind=adjust_factor`、`source=derived`、`scope=per_licence`（由日线依赖决定，`horizon_adjust_factors.py:208-209`、`:230`）、`data_date=anchor`、`dependency_ids=[锚点日那条 daily_bar 版本行]`。
- `basis` 与 `zero_events` 的位置随题③的裁定（A）。
- `source_attestation` 放在 `integrity_audit` 里的理由：`_canonical` 对审计对象不按字段名解释 UUID 与时间（`horizon_adjust_factors.py:44-46`），时间串保持原样，回执稳定；`validate_payload` 只要求审计块是非空对象（`:97-98`）。它的字段随裁定⑨（受保护回执，客户端旁证级）。
- **`records_verified` 的范围**（写进契约）：表示「声明帧数与文件长度吻合，且由生产者从快照重算」，不表示逐条语义验证。事件语义只验证到 category 1（`gbbq.py:109-135`），被跳过的记录不在它的范围内——所以另有 B 类检查（§3.3）。字段名沿用 06:50 裁定②，不改名。

### 3.3 生产侧放行条件（全部满足才派生）

**整包级**（任一不满足，这一批全池不派生，逐码原因码相同）：

- P1 包通过 S1 的整包判据（`read_gbbq_file`）与精确记录数（`source_evidence`，`horizon_adjust_inputs.py:38-47`）。
- P2 来源证明读得到、自洽、与手里的快照对得上，且文件是当日更新过的（§3.5）。按裁定⑨。
- P3 文件里没有无法归属的跳过记录——代码解析不出来的那些（§5.2 的解码器改动）；有就整包不派生零事件，fail closed。按裁定①。

**逐码级**（只对进入可信 S2 分支的调用生效，§5.2：没有可信来源证明的调用走 S1 原路径，不经过这里）：

1. 代码以 `.SH`／`.SZ` 结尾（`.BJ` 一律拒）；代码在本人当日宇宙内（`owned_scope_required`，`horizon_adjust_daily.py:34-38`）。
2. 本次是完整观察，且回执由来源证明授权：`registered.complete_observation_id is not None`；生产者在派生事务里持锁重读库内回执（`latest_complete_observation`，`horizon_adjust_inputs.py:63-69`），要求 `status="ok"`、`stats.evidence` 等于自己重算的 `source_evidence(snapshot)`、`started_at` 等于 `snapshot.obtained_at`、`stats` 里记着本次来源证明的摘要——按裁定⑧。
3. 时间：`file_mtime <= generated_at <= obtained_at <= now < 17:30`（北京），且 `now` 不早于回执的 `not_before`（17:15）——手里的快照是生成器归档的那份（§5.3），读它不会早于回执生成；且不早于上一次观察与各事件头的证据（`registration_outside_cutoff`、`snapshot_out_of_order`，`horizon_adjust_inputs.py:149-168`）。
4. 该码所有事件头不分叉（`event_head_conflict`，`horizon_adjust_inputs.py:72-76`）。
5. 跳过记录检查——**C 守卫**（16:38 节，题①）：对该码的每一条跳过记录判断三个条件——①类别不在白名单里（§4.10，默认为空）；②代码或日期无法解析，或 `market` 不是 0 或 1；③日期落在窗口内，或晚于窗口起点。任一条命中任一条件即拒，原因码 `zero_event_skipped_records`，并记下命中的是哪几个条件。三条都不命中的，才继续往下。代码解得出 6 位数字的记录就算归属到这一只码：它命中条件 2 时只拒这一只码；只有代码解不出的记录才按 P3 挡整包。
6. 窗口 `[start, anchor]` 内没有未撤回的事件头，即 S1 `_window` 的 `selected` 为空（情形 A 或 C）——按裁定①。先查第 5 条，再查这一条。
7. 锚点日当天没有为该码写下撤回头——按裁定⑤。
8. 日历覆盖窗口（`window_calendar_incomplete`）；锚点日有本人证照的最终麦蕊日线（`reference_bar_required`，`horizon_adjust_daily.py:62-74`、`horizon_adjust_inputs.py:198-202`）。
9. 两个事务之间没有别的登记插入（`complete_observation_changed_after_commit`、`event_set_changed_after_commit`，`horizon_adjust_daily.py:96-102`）。

**自动完整替换先验后用**（v4 新增；ai.0 必改 2）：来源证明授权的完整观察，会连带启用 S1 的「以遗漏作撤回证据」——`register_rights` 只在带证明时走这一支，而且是先写撤回、后写观察（`horizon_adjust_inputs.py:170-186`）。所以授权之前先做 P3 与该码的条件 2：可能藏着一条被跳过事件的，只有「代码解不出」与「日期解析不出或 `market` 不是 0／1」这两类记录。P3 不过，整包不授权；该码有命中条件 2 的跳过记录，该码不授权——不授权就没有完整观察，S1 的代码不会撤回任何头，当天也不派生零事件，原因码照 P3、第 5 条记。不能等到派生事务才拒，那时旧事件头已经被改掉。人工 S1 入口（`--complete-sha256`）不变（§5.2）。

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

- `basis == "client_corroboration"`（证明强度随 payload 进版本行；冻结证明现有五键不加字段，读报告时按 `version_id` 回查版本即可核对，`adjustments.py:160-166`、`:211-216`）；
- `trade_date == coverage_end`；
- `file_mtime` 是带时区的时刻，北京日期等于 `coverage_end`，且不晚于 `evidence.obtained_at`；
- `receipt_generated_at` 是带时区的时刻，落在 `coverage_end` 当天 `[17:00, 17:15)`（北京）内，且不早于 `file_mtime`——生成器只在 17:15 前出正式回执，这是**生成截止**；**消费截止**是另一回事（回执 17:15 生效、17:30 失效，见 §3.5）；
- `attestation_sha256` 是 64 位小写 hex。

自洽：`factors` 非空且每一项 `value == "1"`、日期集合等于 `trade_dates`；依赖里没有 `ex_rights` 行、恰好一条 `daily_bar` 行——锚点日那天那条（§3.6 第 4 条）。

读者只做行内一致性核对，**不回查 `pipeline_runs`，也不读来源证明回执**。理由同 v1：读报告路径每次都要复核证明（`frozen_factors`），不能依赖一张没有版本哈希、可能被清理的表；S1 的读者同样不查它。证明本身的真假由写入路径负责（§3.6）。

零事件行通过认定后，其余判据一字不改（S1 方案 §7 第 3 条）：恰好一个相交候选、`branches == 1`、`data_date <= days[-1]`、`_intact`、`validate_payload`、日历完整、依赖逐条校验、依赖被取代即拒、`_materials_current`。其中 `_materials_current` 对零事件行就是那条必加的守卫：**覆盖范围内、截点可见的未撤回事件头必须为空，范围内事件头不得分叉。**

### 3.5 来源证明（v2 新增；v3 按 16:30、16:45 节与两份评审改）

**是什么**：一份放在受保护挂载上的当日回执，说明「本机通达信客户端在锚点日更新过的那份 gbbq（修改时间、哈希、字节数、声明条数）」。派生调用方给不出它，应用进程也造不出它。

**裁定的做法**（16:45 节；选项仍是裁定⑨R1，通道改了）：

- 不申请外网。来源是用户本机通达信客户端每天自己更新的 gbbq，这条路已经存在，不新增任何出网。原来的取数代理归档，不再推进。
- 回执由 #936 的生成器（`deploy/scripts/s2-tdx-client-receipt.py`）在每个交易日生成：宿主侧的调度包装器在北京时间 17:00–17:14 每分钟至多调一次，写入器核对后在 17:15 前出正式回执——文件修改时间、哈希、字节数、声明条数，以及与上一交易日相比是否有变化。回执放受保护挂载，S2 的读口按「受保护回执」去读。
- 当日文件没更新，生成器判 `source_not_updated`，不出正式回执，只在最后一次探查（17:14 起）留一份当日观察 `observation-<日>.json`；S2 读到「有当日观察、没有正式回执」就留缺口，原因写「来源未更新」（`zero_event_source_not_updated`）。负结果一律照生成器的输出认，映射见下。
- 证明强度如实标「客户端旁证级」：日报可以报「每天有来源（客户端）」，不得写成官方证明。这个标注也写进 payload（`source_attestation.basis`），冻结证明按 `version_id` 回查版本时看得到（§3.4）。
- gbbq 不出本机、不进 Git。

**回执的形状**（JSON，不超过 8192 字节，十二个键与 #936 生成器写出的逐一相同，`s2-tdx-client-receipt.py:138-148`；字段集合必须完全等于这些，名称不改——改了就和部署包对不上）：

```text
{"kind": "tdx_gbbq.source_attestation", "source": "tdx_gbbq", "basis": "client_corroboration",
 "trade_date": "<锚点日>",
 "sha256": "<这份 gbbq 文件的 SHA256>", "bytes": "<整数>", "declared_records": "<整数>",
 "file_mtime": "<客户端写这份文件的时刻>",
 "changed_since_prior_trading_day": true,
 "generated_at": "<回执生成的时刻>",
 "not_before": "<生效起点>", "expires_at": "<生效终点>"}
```

**读口**：按「受保护回执」实现。读法照 `read_grant`（`master/daily_delivery.py:59-106`，§2.9 的六条）：任何一条不满足、读不出来、JSON 坏了、字段多一个少一个，一律读作「没有」。目录取自配置（受保护挂载下的两个目录，#936 的 compose 层给 worker 的只读挂载，§5.3），文件名带锚点日：正式回执 `<日>.json`、观察 `observation-<日>.json`、归档的原料 `<日>.gbbq`。测试里按 `test_daily_bars_grant_and_trade_date_t_t73b.py:236-276` 的写法伪造属主与权限。

**信任怎么取得**（v3 新增；ai.0 评审必改 1）：读口不接受调用方传入的路径或对象。`trusted_attestation(snapshot, now)` 按配置自己读、自己对手里的快照核对，返回核实过的值（原因「有」），或者「没有」加下面映射里的一个原因。授权完整观察的是 `ingest` 里的一个内部函数，它先调 `trusted_attestation()`，读到了才授权；`register_rights` 的签名与行为都不变（§5.2）。普通调用方没有办法用一个自己构造的对象宣称受信。

**核对**（读到了才算有，生产者在写之前做）：

- `sha256`、`bytes`、`declared_records` 等于手里快照的三项——手里的快照取自快照目录里当日的 `<日>.gbbq`（#936 归档的同一份字节，`s2-tdx-client-receipt.py:124-133`），不是客户端正在写的文件；
- `trade_date` 等于锚点日；
- `file_mtime` 的北京日期等于锚点日（当日更新过）且不晚于 `generated_at`，`changed_since_prior_trading_day` 为真——生成器只在「已更新」时才出正式回执（判据见下），所以这两项不符就说明回执与手里的快照不是一回事，按 `zero_event_source_attestation_mismatch` 拒；
- 时刻分两段。**生成**：`generated_at` 落在锚点日 `[17:00, 17:15)` 内（北京），且不早于 `file_mtime`；`not_before`、`expires_at` 恰为当日 17:15、17:30。**消费**：`not_before <= now < expires_at`。17:15 前读到的是尚未生效，17:30 起是过期，都读作「没有」，原因 `zero_event_source_stale`。

**负结果怎么认**（v4 新增；ai.0 必改 4、Kimi 必改 4）：不另造负证明。生成器判「没更新」时本来就不写正式回执（`s2-tdx-client-receipt.py:119-122`），S2 只看受保护目录里当日的两样文件，读口的结果按下表从上到下取第一个命中：

| 受保护目录里当日的文件 | 生成器一侧（`ds/DAILY-ADJ-S2-DEPLOY-1210@53c957a3`） | 读口的结果与原因码 |
|---|---|---|
| 正式回执 `<日>.json` 在，上面的核对全过 | `published`（`s2-tdx-client-receipt.py:138-149`） | **有**证明 |
| 正式回执在，核对不过 | 回执是真的，但装错、过期，或与手里的快照不是一回事 | 没有。三项不符、`file_mtime` 不是当日或 `changed_since_prior_trading_day` 不为真 → `zero_event_source_attestation_mismatch`；`trade_date` 不是锚点日、时刻不对（未生效、已过期、不在生成时段）→ `zero_event_source_stale` |
| 正式回执不在，当日观察 `observation-<日>.json` 在，且按下面的判据算「没更新」 | 生成器今天跑过，判 `source_not_updated`，17:14 起留下观察（`s2-tdx-client-receipt.py:118-122`） | 没有。`zero_event_source_not_updated`（「来源未更新」） |
| 其余：两样都不在；或有当日观察、内容与上一交易日不同却没有正式回执（17:15 前没发布完，`s2-tdx-client-receipt.py:135-137`） | 没跑；或在写观察之前就返回、失败——不在时段（`:88-89`、`:109-110`）、修改时间不是当日或是未来（`:111-113`）、日历无覆盖、源文件读不了、校验异常（`:161-162`） | 没有。`zero_event_source_attestation_missing` |

四种负结果都 fail closed：不授权完整观察、不派生；日报都归「证明缺失」，只有第三行带「来源未更新」（§4.6、§5.6）。**S2 分不出「没跑」和「跑了但在写观察之前失败」**，也不去分：调度包装器的日志与分钟标记在用户自己的状态目录里（`receipt.log`、`last-minute`，用户可写），只供运维排查，不进派生判据，也不进日报。要把这两种分开，得让生成器为这些出口也写受保护的当日状态——那是 #936 的改动，不在本方案内（§9 第 14 项）。

任一不符，按原因码拒（§5.4）。**读取时刻 `obtained_at` 不再是零事件的时效依据**：同一份旧文件换个读取时刻重读，得到的是新的 `obtained_at`，但它的修改时间不是当日，也没有当日的回执。

**什么算「当日更新」**（v4 定案；v3 留的「请组长与生成器对齐」已对齐）：就是生成器的判据（`s2-tdx-client-receipt.py:111-122`）——① 修改时间的北京日期是当日，且不晚于观察时刻；② 有上一交易日的可信观察作基线，它的修改时间也是那一天；③ 比上一交易日的观察修改时间更晚，并且 SHA-256 不同。三条都成立才出正式回执，`changed_since_prior_trading_day` 恒为真。**旧文件今天重读不算更新**，哪怕读取时刻是现在；没有基线也不算。这是旁证，不是官方证明：客户端可能晚更新、可能漏更新，所以强度标为「客户端旁证级」。

**它证明什么、不证明什么**：证明这份字节是客户端在锚点日写下的、与上一交易日不同的文件；不证明通达信当天把该发的都发全了，也不证明通达信内部没有错漏。所以它是「完整替换」与「够新」两个负事实的必要条件，不是充分条件；其余靠读者侧「截点内无事件头」等守卫。

### 3.6 写入路径的守卫（v2 新增；v3 补逐码裁决与读取边界）

1. **零事件行只有专用生产者写得出**（暂名 `produce_zero_event_factors()`，放在 `ingest`，§5.2）。它的入参只有快照、窗口、锚点日那条日线的版本行 id；**没有来源块，没有 `records_verified`，也没有来源证明对象**。来源块由它从 `source_evidence(snapshot)` 重算，来源证明由它自己调 `trusted_attestation()` 取得（§3.5）。
2. **`produce_adjust_factors()` 不改。** 没有权息依赖时它照旧在 `_snapshot(rows)` 抛 `snapshot_sha256`（`horizon_adjust_factors.py:156-160`、`:297`），写不出零事件行。v1 的「可选入参携带来源块」作废。
3. **逐码裁决先于写入**（v3 新增；ai.0 评审必改 1）。整包级的来源证明只证明「整包读过」，不证明「这一只码没有事件」。所以生产者在派生事务里、通过 §3.3 的逐码检查之后、调 `_store` 之前，先写下一条**逐码零事件裁决**（`pipeline_runs` 一行，步骤 `daily_adjustment.zero_event_ruling`，`status="ok"`），内容绑定这一次裁决用到的全部材料：用户与码（`scope_key` 同 S1 的算法）、本次 evidence、来源证明摘要、锚点日、`coverage_start`、交易日列表的摘要、锚点日那条日线的版本行 id、跳过记录检查的结果（§3.3 第 5 条）、本次登记写下的完整观察回执的 `id`（`RegisteredRights.complete_observation_id`，`horizon_adjust_inputs.py:30`、`:188-189`）。它与 `_store` 在同一个事务里：`_store` 拒了，裁决随之回滚。
4. **`_store()` 是两条写入路径的汇点**（§2.8），守卫放这里。payload 带 `zero_events`、`basis`、`zero_events_source` 任一键时，下面缺一即拒（`zero_events_registrable_only_by_producer`）：
   - `produced=True`——`register_version()` 走不进来，通用登记继续拒带零事件标记的 payload；
   - `_zero_events(payload)` 认定合法；
   - 依赖恰好一条：锚点日那条最终麦蕊日线的版本行（`trade_date` 等于 `coverage_end`、`licence_id` 等于本行的、`source="mairui"`、`adj_type="none"`、`is_final`，同 `register_reference_close` 写下的形状，`horizon_adjust_inputs.py:208-215`）；守卫读的是这一行的真实字段，不只比 id；没有 `ex_rights` 行，也没有别的依赖；
   - **边界自己取观察锁，再核锁内最新的完整观察**（v4 收紧；ai.0 必改 2）：守卫在调用它的那个事务里先取 owner／来源／K 的锁——与 `lock_rights` 同一把（`horizon_adjust_inputs.py:54-60`），同一事务里重复取不报错，专用生产者先前取过也不冲突。直接调 `_store(..., produced=True)` 的人没有取过这把锁；派生逻辑头的锁（`horizon_adjust_factors.py:231-239`）是另一个键，挡不住观察并发变化。取锁之后按 `latest_complete_observation` 的读法（`horizon_adjust_inputs.py:63-69`）取最新的完整观察（`zero_event_ruling_stale`／`zero_event_observation_receipt_mismatch`）：它的 `id` 就是裁决绑定的那一个——裁决之后又来了一次更新的观察，哪怕逐码裁决还没变，也拒；`status="ok"`；`stats.evidence` 等于 `payload.integrity_audit.evidence`、`stats.persisted_receipt` 等于 `zero_events_source.receipt_id`、`stats` 里的来源证明摘要与裁决一致；
   - **库里有最新的逐码裁决，且与本行逐项相符**（`zero_event_ruling_missing`／`_mismatch`）：`status="ok"`、用户与码同本行、`evidence` 等于 `payload.integrity_audit.evidence`、来源证明摘要等于 `payload.integrity_audit.source_attestation.attestation_sha256`、锚点日等于 `coverage_end` 与 `data_date`、`coverage_start` 相等、交易日摘要等于 `payload.trade_dates` 的摘要、裁决里的参考版本行 id 就是上面那一条依赖的 id（不是「在列表里」）；
   - **证照、K、截止重核**：裁决记下的证照等于本行的 `licence_id`（也就是那条日线依赖的证照），K（`source_version`）等于裁决记下的；回执的 `not_before <= now < expires_at`，且 `now` 不晚于锚点日 17:30（北京）；
   - **边界上重核空集合**（`zero_event_active_head`）：覆盖范围内没有未撤回的权息头（同 `_materials_current` 的那条查询，`adjustments.py:58-71`）——「同包有事件」的候选在这里被拒，不依赖裁决有没有写对；

   **这一组核对没有回退**：`produced` 只是一个普通布尔参数（`horizon_adjust_factors.py:226-229`），直接调用者也能传 `True`。所以无论分层怎么落，`_store` 或其更底层的唯一写入汇点都必须 fail closed 地核裁决与回执；做不到就停止写入，不能删这一项（Kimi 复核必改 1）。守卫只查表对象，不 import `horizon_adjust_inputs`（§2.8 的依赖方向）；观察步骤名、裁决步骤名与 `scope_key` 的算法（`horizon_adjust_inputs.py:22`、`:54-55`）搬到一个两边都能引用的小模块，免得抄两份；边界取锁用的也是这把锁的键，一并搬过去。
5. **读取边界**（v3 新增；ai.0 评审必改 1）：零事件行只由日报冻结路径消费。`_read` 与 `read_adjustment_factors` 都加一个缺省关闭的关键字，只有日报的 `_capture`（`adjustments.py:146-166`）在调 `read_adjustment_factors` 时明确打开；冻结证明的形状不变。通用读取入口不打开它，因为那条路直接走 `_visible`／`_read`，没有 `_eligible()` 与 `_materials_current` 的活跃事件核验（§5.1 第 5 处）。
6. **边界**：这些守卫挡的是「绕开专用入口、拿错参数、自己拼 payload」这类误用；挡不住有库写权限的进程自己造回执行，那属于威胁模型（`docs/threat-model.md`）的范围。读者不因此信任任何一行：读者照旧只认行内一致性与其余判据。

### 3.7 守卫清单

| 风险 | 守卫 | 现状与 S2 |
|---|---|---|
| 截断或低报条数的包被读成「无事件」 | 精确记录数＋整包拒绝 | S1 已有（`gbbq.py:61-68`、`horizon_adjust_inputs.py:39-40`）。S2：`records_verified` 只由专用生产者在重算后写 `true` |
| 部分文件冒充整包 | 来源证明（§3.5）＋完整观察 | S1 只用于撤回（`horizon_adjust_inputs.py:144-145`、`:170-174`），且只查入参等于自哈希。S2：零事件只从「由来源证明授权的完整观察」派生（题⑧）；写入路径再核一次库内回执（§3.6） |
| 今天读到的是旧文件 | 来源证明回执里的文件修改时刻、与上一交易日的比对 | S1 只比读取时刻（§2.9）。S2：文件必须是当日更新过的（客户端旁证级）；读取时刻不再是零事件的时效依据 |
| 来源不覆盖该股票 | 北交所拒绝；C 守卫 | 北交所：CLI 正则（`cli/daily_adjustment.py:30-32`），S2 分支与批量入口里再拒一次。被跳过的记录不算「无事件」：按 C 守卫逐条判断（§4.1） |
| 上午零事件、下午登记进事件 | 读者：§2.4 那条检查；生产：两事务之间头集合不变 | 读者侧 S2 使之可达（§5.1 第 6 处）；生产侧 S1 已有（`horizon_adjust_daily.py:100-102`） |
| 旧包盖新包 | 观察时间单调 | S1 已有（`horizon_adjust_inputs.py:152-168`）；零事件的登记走同一把锁、同一条规则 |
| 两个头并存 | 同一个逻辑头 | 两类派生行的 `source_key` 都是 `"cumulative"`（§2.7）；补双向同日取代用例（测试点 8、22） |
| 调用方自己拼零事件 payload | 写入路径守卫：边界取锁、核锁内最新完整观察、逐码裁决、边界重核 | §3.6；没有回退（§9 第 12 项） |
| 错的零事件候选占住累计头，读者随后拒绝，留下缺口 | 写入守卫核同一把锁内最新的逐码裁决，并在边界上重核空集合 | §3.6 第 3、4 条（v3 新增） |
| 被跳过的记录里藏着事件，遗漏被当成撤回证据 | 自动完整替换先验后用：P3 与条件 2 先过，才授权 | S1 的人工入口只查自哈希（§2.9），不变。S2：自动授权之前先验（§3.3），不授权就不撤回 |
| 通用读取入口把零事件行当因子读走 | 读取边界：开关缺省关闭，只有日报的 `_capture` 打开 | §3.6 第 5 条（v3 新增） |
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
3. **「只删掉 `horizon_adjust_daily.py:105-106` 的提前返回」**。后面六处照拒（§2.3）；而且无证调用必须保持这个原返回（§5.2），可信 S2 分支里要自己算会话与日历。
4. **「给 `produce_adjust_factors` 加一个来源块入参」**（v1 的做法）。调用方可以带一个预先写好 `records_verified: true` 的块进来，v1 在 `register_version` 里的拒收管不到这条路径（§2.8）。
5. **「把触发放进 `analyze()`」**（v1 题⑦的选项 C）。时序不成立（§2.10）。
6. **「用文件 mtime 当新鲜度证据」**。复制一份旧文件，mtime 就是现在；`read_gbbq_file` 读到了也只用于防并发修改（§2.9）。
7. **「零事件行用单独的 `source_key`」**。两个头并存，当天冻不上且无报错（§2.7）。
8. **「让通用读取入口 `read_adjustment_factors` 总是认零事件行」**。那条路直接走 `_visible`／`_read`，没有 `_eligible()` 与 `_materials_current` 的活跃事件核验，等于扩大 P4 的范围（§3.6 第 5 条）。

## 4. 九题（每题：现状、选项、裁定、依据）与白名单

### 4.1 题① 零事件的定义：放行哪几种

**裁定：选项 2**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。**守卫口径：C**——逐条判断跳过记录（orch/tmux-direction@c4fc73c1，16:38 节；16:42 节定了白名单只追 category 5，16:50 结单：category 5 的依据经 Kimi 复核不成立，白名单保持为空）。

**现状**：`_window` 把 §2.2 的四种情形同等处理；`compute_adjust_factors` 在四种下乘积都是 1（`gbbq.py:272`、`:301`，探针 §2.6）；`prepare` 的 qfq 是窗口相对的 `raw(d)×A(d)/A(T)`（`features/pipeline.py:212-221`）。解码器跳过记录时不留痕（`:107-108`），所以今天的生产者分不出 A、B、C。

**安全底线（不是选项）**：被跳过的记录不能一概当成「无事件」。它们里有扩缩股（category 11/12，按外部实现的算法说明：injoyai/tdx 的算法说明，提交 `2a900068`），它会改变股本并造成价格断续，而契约与 S1 都没有把它当事件；还有 `market` 不是 0／1 的记录（`multi-source-ingest.md:174`）。解码器在跳过之前没有校验过这些记录的代码和日期（`gbbq.py:107-108` 在 `:109-130` 之前）。「解码时被丢弃」不等于「不影响价格」。（v2 把「四种都放行」「只放行 A（含 B）」列为选项 1、3，ai.0 评审指出它们与测试点 4(b)「B 不随裁定」冲突，v3 去掉。）

**C 守卫**（v3 必须照此实现）：一只股票的**任一条**跳过记录命中下面任一条件，就把这只股票挡下（照旧留缺口，原因码 `zero_event_skipped_records`）；三条都不命中，才按选项 2 放行。

1. 类别不在「已证明不影响价格」的白名单里（白名单见 §4.10，**默认为空**）；
2. 代码或日期无法解析，或 `market` 不是 0 或 1——代码解得出 6 位数字时只拒这一只码，解不出才算无法归属；
3. 日期落在本序列的窗口内，或者晚于窗口起点。

条件 3 挡下的是正确行为：窗口里有记录，就不能当零事件处理，不放宽（16:42 节）。代码解析不出来的记录归属不到任何一只股票，按「无法归属」处理：整包不派生零事件（§3.3 的 P3，fail closed）。

**选项**（互斥；都在底线之内）

- **选项 1：只放行 A。** 该码在本次观察里没有任何记录才派生；C、D 与 B 一样留缺口。
- **选项 2：放行 A、C；B 不放；D 按题⑤。** ← 裁定。B 与 C 的划分由 C 守卫落地：一只股票的跳过记录三条都不命中，它就是 C（或 A），放行；命中任何一条，就留缺口。

**依据**

1. A 与 C 的证明强度相同：乘积只含除权日不晚于当日的事件（`gbbq.py:262`、`:276`）；早于 `start` 的事件是被 `_window` 的选择排除在依赖之外的（`horizon_adjust_daily.py:45`），不是被乘积函数排除——它们对同窗口相对的 qfq 只差一个常数倍率，可以相消（`features/pipeline.py:212-221`）。读者的检查范围是 `[coverage_start, min(coverage_end, anchor)]`（`adjustments.py:60`），与乘积的范围一致。（v2 用 `gbbq.py:262`、`:276` 直接支撑「窗口外事件不进乘积」，引句不足以支持；v3 改正。）
2. C 若不放行，缺口多少取决于调用方给的 `start`：窗口越短 C 越多，口径不稳定，而且放掉的是算得对的结果。已公告未除权的事件不阻断放行：它对锚点日及之前的乘积没有作用；除权日到了再按事件序列派生，同日取代见题②。

**现状**：白名单为空时条件 1 命中一切跳过记录，所以按 C 守卫、空白名单，选项 2 的放行数先按 0 如实报。ai.0 的重算在 `done/DAILY-ADJ-S2-ZEROEV-1210/bclass-count.md`，数字以那份文件为准，本文不抄录。**S2 的主体不等白名单**（16:42 节）：C1、C2、C3、S2-T 照裁定顺序做。白名单目前为空：唯一有非零收益的 category 5 经复核不收（§4.10）。

**若改裁，改哪里**：选 1 → §3.3 第 6 条另加「全历史无事件头」，测试点 4(c) 改为断言不派生。

### 4.2 题② 序列行用什么键，与 K 的区别

**现状**：事件序列行的 `source_key` 是字面量 `"cumulative"`，`source_version` 与 `payload.snapshot_sha256` 是 K（§2.7）。`source_key` 是 K 的是权息行（`horizon_adjust_inputs.py:130-131`）。派生行的逻辑头含 `source_key`（`horizon_adjust_factors.py:231-233`），`_heads()` 按 `(licence_id, source_key, data_date)` 分区（`:359-362`），同一逻辑头上新内容取代旧内容（`:247-261`）；`_eligible()` 要求相交候选恰好一个（`adjustments.py:100-107`）。05:50 裁定②写的是「快照哈希取 gbbq 快照自身」，早于 06:50 裁定①引入 K；10.2 已把 gbbq 快照哈希放进 `zero_events_source`。

**选项**

- **A：与事件序列行同一个逻辑头。** `source_key="cumulative"`、`source_version=K`、`payload.snapshot_sha256=K`；gbbq 快照哈希只出现在 `zero_events_source.snapshot_sha256` 与 `integrity_audit.evidence`。
- **B：每个快照一个序列。** `source_key`、`payload.snapshot_sha256` 写 gbbq 快照哈希（05:50 裁定②字面）。
- **C：另设零事件稳定键**（对 `{kind: "zero_events", source, code}` 取哈希）作 `source_key`，与事件序列并列。

**裁定：选项 A。**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。v1 的选项 A 把 `source_key` 也写成 K，是错的，v2 已改正。

**依据**

1. B、C 都会让两个头并存：同一天第二次观察换了文件（B），或者上午零事件、下午登记了事件并重派生（B、C）。同一个 `data_date` 下出现两个 `source_key` 不同的头 → `_store` 的取代不发生 → `_eligible()` 因「相交候选不是恰好一个」返回空 → 当天冻不上且无报错。S1 用例 `test_daily_adjustment_s1_pg.py:368-369` 钉着这件事（给当期序列克隆一个别的 `source_key` 的头 → `freeze()` 为空）。
2. A 下零事件序列与事件序列共用逻辑头：同日先后派生互相取代（零事件→事件、事件→零事件都成立，测试点 8、22），始终只有一个头；跨日靠 `_ended`（`adjustments.py:86-92`）退出，与 S1 相同。
3. A 不改读者键：`_capture` 把这一行自己的键传给 `read_adjustment_factors`（`adjustments.py:155`），`_read` 按它过滤（`horizon_adjust_factors.py:444-445`），`frozen_factors` 比的是同一行（`adjustments.py:214`）。
4. `_retired_events()` 比较先后两行的键（`adjustments.py:40-42`）。A 下键相同、不产生豁免，未撤回的事件头照常使读者拒绝——零事件序列不能盖掉未撤回的事件，方向正确。
5. **冻结证明的可复核性不受影响**：`frozen_factors()` 比的是同一行的 `version_id`、`version_hash`、`snapshot_sha256`、`dependency_ids`（`adjustments.py:211-216`）；整份 payload 进 `persisted_receipt`（`horizon_adjust_factors.py:250-252`）与幂等比较（`:256`），gbbq 文件哈希放在 payload 的哪里都防篡改。

**两个键的含义（写进契约）**：`payload.snapshot_sha256` 是累计因子序列的身份键，事件序列与零事件序列都是 K，读者用它对齐同一序列；`zero_events_source.snapshot_sha256` 是这份零事件证明所依据的那一次 gbbq 观察。

**`receipt_id` 与 `declared_records`**（沿 S1，不新设）：`receipt_id` 即 `integrity_audit.source_receipt = horizon_hash_v1(evidence)`（内容寻址回执，裁定③；`horizon_adjust_inputs.py:126`、`horizon_adjust_daily.py:123`），`declared_records` 即 `evidence.declared_records`。读者只做行内一致性核对（§3.4），不回查 `pipeline_runs`。

**若改裁，改哪里**：B 或 C → §3.2 的键改写；「并存即缺口」成为必然结果，须写明接受，测试点 8、22 改为断言 `freeze()` 为空。

### 4.3 题③ `basis` 落在哪一块

**现状**：派生行 payload 现有键是 `transform_version`、`algo_audit`、`integrity_audit`、`coverage_start`、`coverage_end`、`factors`、`trade_dates`、`snapshot_sha256`、`issues`（`horizon_adjust_factors.py:320-325`），外加 `_store` 追加的 `persisted_receipt`（`:252`）。没有 `basis`。S1 调用时 `algo_audit` 里有 `price_basis`（`horizon_adjust_daily.py:122`）。`validate_payload` 不拒未知键（`horizon_adjust_factors.py:91-117`）。整份 payload 进 `persisted_receipt`（`:250-252`）与幂等比较（`:256`），放哪一块都防篡改。

**选项**

- **A：payload 顶层 `basis: "zero_events"`**，与 `zero_events: true` 并列；读者要求两者同时成立。
- **B：放进算法审计 `algo_audit.factor_basis: "zero_events"`**，与 `price_basis` 并列；payload 顶层不加键。
- **C：不另设字段。** `zero_events = true` 本身就是标注，读者只认一个标记。

**裁定：选项 A。**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。

**依据**：两个裁定都写「`basis` 标注 `zero_events`」，A 是字面落法。它是读者判据的一部分，放在顶层一目了然、用例好断言；两个独立字段可能不一致，所以 §3.4 规定不一致即拒。B 语义上也说得通（因子的依据），但审计对象里「没有声明的 UUID 或时间戳字段」（`horizon_adjust_factors.py:44-46`），判据藏在审计块里不如顶层直观。C 最简单，但少一道自洽检查，且与裁定原文的对应要另写一句说明。有事件的序列行不带 `basis`（S1 已写入的行不动，幂等比较也就不变）。

**若改裁，改哪里**：只改 §3.2 的 payload 形状与 §3.4 真值表里 `basis` 一栏的取法，测试点 14 的错配用例随之调整。

### 4.4 题④ 一天一份零事件序列，还是沿用一份

**现状**：读者要求序列覆盖到报告锚点日：`row.data_date > days[-1]` 即拒（`adjustments.py:109`）；窗口内每个不早于 `coverage_start` 的交易日都要在 `trade_dates` 里（`:113-116`）；最后一个因子日必须等于锚点日（`:158`）；`frozen_factors` 同理（`:209`）。每次观察的 `obtained_at` 与文件哈希各不相同，`register_rights` 只在取得时间更晚时写新的完整观察回执（`horizon_adjust_inputs.py:178-186`）。

**选项**

- **A：每个交易日派生一份**，与事件序列同节奏。`data_date = coverage_end = 锚点日`，每份绑定当天的一次完整观察；跨日靠 `_ended` 退出，同日重观察靠 `_store` 取代。
- **B：沿用一份，跨日不重派。** 读者要改上面三处判据；并且「今天没有事件」只能靠今天（或更早）的观察证明，沿用旧观察等于用旧证据证明今天。
- **C：派生一份开放覆盖的长序列**（`coverage_end` 写到远期、`trade_dates` 含未来交易日）。因子只能到锚点日（`compute_adjust_factors` 只给窗口内日期，`gbbq.py:275-301`），`adjustments.py:158` 仍然拒；证据问题同 B。

**裁定：选项 A。**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。

**依据**：B、C 都要改 S1 方案 §6「④ 判据不动」与 §7「其余判据一字不改」保下来的读者判据，并且都违反「证据要够新」（调研 §4.2 第 3 项）。A 的代价是每个交易日跑一遍，成本见题⑦。S1 方案 §7 已实测过「同窗口第二天基线不冻」并据此立了跨日规则，零事件序列直接沿用。

**若改裁，改哪里**：B 或 C 属于改读者键，按 S1 方案 §12 须先报 DECIDE，本文不展开设计。

### 4.5 题⑤ 撤回之后转零事件的时机

**现状**：撤回只在带完整替换证明时发生（`horizon_adjust_inputs.py:144-145`、`:170-174`）。S1 的口径是「最后有效事件被撤回 → 只留撤回或缺口，不重算冻结」（S1 方案 §9 第 6 条），用例 `test_daily_adjustment_s1_pg.py:258-262` 钉着：撤回后派生返回 `None`，当天 `freeze()` 为空。已冻的旧快照不受后来的撤回影响：`frozen_factors` 按当天的截点复核，晚于截点的撤回行不可见（`adjustments.py:211-216`）。同一个逻辑头上，同一天再派生的零事件序列会取代当天的事件序列（§2.7）。

**选项**

- **A：同一次调用内立即转。** 撤回提交后的那个派生事务里未撤回头为空，就派生零事件序列，撤回当天的报告即用全 1。
- **B：写撤回的这一轮不转，下一次观察才转。** `register_rights` 回报本轮写下的撤回头，非空则本轮返回原因码；之后任一次自己没有写撤回的完整观察（同日更晚一次重读，或次日）才派生。
- **C：撤回所在交易日不转，下一交易日起转。** 该码有撤回头的登记时刻（`available_at`）落在锚点日（北京）当天的，一律不派生零事件序列。

**裁定：选项 C。**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。

**依据**

1. 撤回是「负事实」。错了的撤回在 A 下让当天报告把带事件的股票按全 1 冻进去，是错的数；在 C 下只是多一天缺口。S1 在同一处选的就是缺口。
2. B 的保护取决于运行节奏：日批每天只跑一次时 B 与 C 等价；只要有重试或人工重跑，B 就退化成 A（重读一次文件即可翻转当天报告）。C 的判据是纯日期比较，不依赖节奏。
3. C 保留 S1 用例 `test_daily_adjustment_s1_pg.py:258-262` 的原断言，只新增「下一交易日起转」；A、B 要改它。
4. 改期（旧日撤回＋新日登记同事务）不受影响：新日在窗口内就仍有事件，走事件序列，不经过零事件。
5. 代价：正确撤回的股票技术维度多缺一天。撤回本来就少见。
6. **与测试点的关系**：v1 测试点 8 写「事件被撤回后派生出零事件序列」，在 C 下同一天不会发生——撤回当天不转。v2 把这一步改成跨日（测试点 11），测试点 8 只留同日双向取代。

**若改裁，改哪里**：只改 §3.3 第 7 条、原因码 `zero_event_after_retraction` 的有无、测试点 11 与 `test_daily_adjustment_s1_pg.py:258-262` 的期望。不论怎么改，只动可信 S2 分支，不改无证 S1 入口的原断言（ai.0 评审）。

### 4.6 题⑥ 缺口怎么分类（报告与页面）

**现状**

- 没有行情的股票不进快照的 `instruments`，而在 `omitted` 里带明确原因码（`daily_snapshot.py:311-313` 的 `daily_bars_missing:<code>`，另见 `:307`、`:320`、`:329`、`:336`），并进日批的 issues（`workers/daily.py:179-181`）。
- 因子没冻上的股票在 `instruments` 里但没有 `report_adjustment`：`frozen_factors()` 返回空（`adjustments.py:197-199`），`prepare` 逐日记 `adjust_factor_missing:<date>`（`features/pipeline.py:205-207`）。这个精确码只进求值 gaps，不进报告。
- 报告缺口一律是 `no_source`＋`missing_input_or_warmup`（`dimensions.py:79-82`、`:460`），页面文案「无数据源」「缺少输入数据或历史数据不足」（`gapFields.ts:34`、`DailyDimensions.tsx:13-18`）。`load_inputs` 在快照里找不到该码的 instrument 时走同一个分支（`dimensions.py:201-206`、`:224-228`）。
- `freeze()` 只给异常计数（`adjustments.py:187-191`），「没有版本行」不计数（`:183-184`）；生产侧的 `ValueError` 原因被 CLI 收成一句 `adjustment_inputs_refused`（`cli/daily_adjustment.py:46-48`）。
- `Gap` 只有 `key`、`reason`、`message` 三个字段，模型禁止多余字段（`signals/models.py:72-75`、`:27-28`）。
- 日报 partial 的逐项分类（`cli-queue/done/DAILY-REPORT-NOSOURCE-ROOT-1210/`）把这四项归为「数据没采」；那份分类按根因分成「数据没采／采了没接通／功能没做完／按设计门禁」，没有一项笼统算「不做」。

**选项**

- **A（各项共同的基线，不与 B／C／D 并列）：报告与页面不动**，只补后端可观测性。`freeze()` 对「没有版本行」「被读者否决」分别计数并各记一条日志；生产侧把拒绝原因逐码计数输出（沿 `snapshot_out_of_order` 现在的记法，`horizon_adjust_inputs.py:156-158`）。页面上仍是现在那一句。
- **B：快照里逐只记原因码**，报告与页面细分到原因。`freeze()` 给没冻上的 instrument 写一个拒绝码字段（与 `report_adjustment` 同处，进快照摘要）；报告 `collect` 据此给新的缺口串；前端加文案。
- **C：报告层只分两类。**（v2 的推荐；ai.0 评审指出两类不够） 「没有行情」与「复权因子未就绪或未通过核验」（v1 的推荐）。
- **D：报告层按成因分类。** 至少四类——没有行情／证明缺失／读者拒冻／功能或调度未做——另设一类「按设计保留」。判别只读快照已有的 `omitted`、库里当日有没有派生行、当日批量回执的逐码结果；不改快照形状，不动 `GapReason`；前端 `GAP_ISSUE` 加八条文案（五个类别按根因分成八个缺口串）。

**裁定：D。**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。A 里的计数与日志是各项共同的基线，不与 D 互斥。

| 类 | 缺口串（`message` 冒号后） | 判别（从上到下，取第一个命中；明确的根因都在前，最后一行只接兜底） | 页面文案 |
|---|---|---|---|
| 没有行情（数据未齐） | `adjust_no_bars` | 该码在当日 owned 快照的 `omitted` 里，原因是 `daily_bars_missing`、`daily_bars_not_final`、`daily_bars_after_asof`（`daily_snapshot.py:311-336`）；或不在 `instruments` 里而当日确实没有最终日线；或批量回执里该码的原因是 `reference_bar_required` | 没有行情：当日没有可用的最终日线 |
| 没有行情（数据未齐） | `adjust_calendar_incomplete` | 批量回执里该码的原因是 `window_calendar_incomplete`、`reference_calendar_missing` | 日历未齐：窗口里的交易日历不完整 |
| 没有行情（数据未齐） | `adjust_board_missing` | `omitted` 里是 `security_board_missing`（`daily_snapshot.py:307`） | 板块映射缺失：证券主数据里没有这个代码的板块 |
| 按设计保留 | `adjust_licence_unbound` | `omitted` 里是 `owned_snapshot_licence_unbound`（`daily_snapshot.py:320`） | 证照未绑定：当日行情不属于当前证照 |
| 读者拒冻 | `adjust_reader_refused` | 库里有该码当日的派生行（`data_date` 等于锚点日、报告截止前可见），快照里却没有冻结证明 | 读者拒冻：复权证明未通过核验 |
| 证明缺失 | `adjust_proof_missing` | 当日批量回执里该码的原因属于证明类：来源证明缺失、过期或与文件不符；当日文件没更新（「来源未更新」）；没有完整观察；该码被跳过记录检查挡下（C 守卫，题①）；坏包；或回执的汇总段记着整包没过（v4：这一种与证照无关，只按用户对，§5.6） | 证明缺失：无事件的证明不具备 |
| 按设计保留 | `adjust_held` | 该码是北交所（`.BJ`）、无快照或不在快照 `instruments`∪`omitted` 且不在本人当日宇宙，或批量回执里该码的原因是撤回当天（题⑤） | 按设计保留缺口 |
| 功能或调度未做 | `adjust_not_run` | **兜底**：其余——当日没有终态的批量回执，或回执显示批处理整体失败、没轮到该码、超过了 17:30 或回执记 `owned_scope_required`（补篇顺位 8） | 功能或调度未做：当日未完成复权放行 |

**顺序与范围**（v4 改；ai.0 必改 5、Kimi 必改 5）：v3 把「其余：没有终态回执」排在证照未绑定之前，证照未绑定又当日无终态的股票会落进 `adjust_not_run`，与 §5.6 和测试点 18 冲突。v4 把明确的根因——快照 `omitted` 里的四样、读者拒冻、证明类、按设计保留——都排在兜底前面，兜底只接「查不出别的原因、又没有当日终态回执」。判别只认**本次报告选定的那一份** owned 快照：`trade_date` 等于报告日、`created_at` 最新（`dimensions.py:165-174` 的选法），记下它的 id 与摘要；`omitted` 取它的 `body`（`:175`）；比较的边界是报告截止 `report_bar_cutoff`（`daily_snapshot.py:41-43`）——快照、`omitted`、截止三者同一次、同一份，跨日回读结果不变。

**依据**

1. 05:50 裁定②要求「不完整时仍保持缺口、报明确缺口码」。生产侧的码 S1 已有（`truncated_file`、`unproved_frame_count` 等），缺的是把它们带到能看见的地方，而不是收成一句。
2. **C 的两类不够。** 「复权因子未就绪或未通过核验」把「功能没做完」「证明缺失」「读者拒冻」混成一句，与 ROOT-1210 逐项分类的口径不一致。D 把三者分开。合入代码之后、触发上线之前的那段时间，四项显示的是「功能或调度未做」，如实。
3. **D 不改快照形状。** 逐码判别只读三样：快照的 `omitted`（`load_inputs` 的循环里已在手边，`dimensions.py:175`）；`horizon_input_versions` 一次带索引的存在性查询（同 `freeze()` 的探查，`adjustments.py:176-179`，加 `data_date` 等于锚点日）；`pipeline_runs` 一次回执查询（同 `daily_bars_ready()` 的读法，`daily_snapshot.py:79-117`）。只在这四项为空时才查。
4. `reason` 仍是 `no_source`（枚举不动），分类靠 `message` 里的缺口串。页面上的「（无数据源）」后缀对这五类去掉，所以页面上不再出现笼统的「无数据源」。
5. 细原因（具体原因码）不进缺口：`Gap` 只有三个字段且禁止多余字段（见本节现状）。细原因在批量回执的逐码结果里；按原因的计数进日批输出的 issues（§5.5）。
6. B 的「没有版本行」会给每只股票都写标记（合入后、日批跑起来之前所有股票都是这个状态），等于改了快照 instrument 的形状（`_instrument`，`daily_snapshot.py:174-191`）与契约 `daily-snapshot-from-bars.md`。而生产侧的原因发生在建快照之前，B 也带不到报告里，除非另存回执。
7. 契约 `horizon-inputs-base.md:320` 写了「不新增错误码」，那一句属于正式重跑闸门（该文件 §6）；S2 不动闸门（§8），新增的缺口串只在日报缺口里。

**若改裁，改哪里**：选 A → 去掉测试点 18；选 B → §6 契约同步多一行，§5 多一处 `freeze()` 写标记，测试点 18 改为断言原因码；选 C → §5.6 并回两类，测试点 18 改回两类。D 里把第五类并入第二类也可以，但北交所会显示成「证明缺失」。

### 4.7 题⑦ 谁来触发、截点与全池每天一遍的成本

**现状（读码、探针与一次性库实测）**

- 入口只有单码 CLI：`python -m app.cli.daily_adjustment --owner --code --start --snapshot [--complete-sha256] --apply`（`cli/daily_adjustment.py:16-50`），没有登记进 `COMMANDS`（`cli/__main__.py:28-48`），没有调度。**仓内没有任何调度调用 S1 的入口**：`produce_owned_close` 只有这个 CLI 调。也就是说，有事件股票的四项今天同样不会每天自动有来源。裁定：S1 的单码 CLI 登记进 `COMMANDS`，并与 S2 共用触发槽位，属 S2-T 的硬门。
- **每次调用都整包解码一次**（`cli/daily_adjustment.py:34`）。五批合成文件实测（全零密钥表、本机）：5 万条中位 0.58 秒（0.56–0.59）、19.5 万条 2.32 秒（2.27–2.34）、40 万条 4.79 秒（4.70–4.91），每种大小各解码 5 次；约合每条 12 微秒，随条数线性。真实文件的条数没有核。
- **回报被跳过记录的代价**（原型）：20 万条的混合文件（一半是事件、一半是被跳过的记录），每多收集 10 万条被跳过记录约 48 毫秒。跳过记录的代码在解密后读得出来。
- **每码成本**（一次性库实测：本机 Docker 里的临时 PostgreSQL、5 个虚构码、30 个会话的窗口、5 批）：S1 事件路径每码中位 26 毫秒（10 次，23–44 毫秒），每次 26–29 条 SQL；空包路径（只登记、不派生）每码中位 14 毫秒（15 次，13–81 毫秒），每次 16 条 SQL；5 只码一批 0.09–0.16 秒。零事件路径尚未实现，按「登记＋一次 `_store`」估计与事件路径同量级。
- 按此估算：300 只约 8 秒（派生）加一次解码 2.3 秒；50 只约 1.3 秒加 2.3 秒。
- **「全池」是本人宇宙**：合格持仓 ∪ 本人有效自选里的在市股票（`marketdata/daily_bars.py:976-1011`）；不在宇宙里的码被 `owned_scope_required` 拒。N 是几十到几百，不是全市场。
- **窗口在 17:30 之前**（§2.10）：可用的时间是「收盘批次完成之后、17:30 之前」。例行本人日线收盘批次在 17:15 起才受理（`benchmark_before_report`，`ingest/daily_bars_schedule.py:20-22`；`ingest/benchmark_close.py:96-114`）。换成丹佛时间是凌晨 2:15–2:30，人工每个交易日触发不现实。
- 日报的 owned 快照由日批构建（`workers/daily.py:176-181`，另一路 `:114-117`），构建时才冻结（`daily_snapshot.py:362-373`）；日批排在 17:30 之后（§2.10）。
- `--complete-sha256` 是人工给的参数：「只收经核实的完整替换回执摘要」（`cli/daily_adjustment.py:22-24`）。零事件不再收它（§3.5）。
- 窗口起点 `--start` 也是人工给的。它必须不晚于日报快照的第一个会话，否则 RSI 出不来（探针 §2.6：`prepare` 要求窗口内收盘价全部非空，`features/pipeline.py:248`；快照会话从宇宙内最早一根日线起算，`daily_snapshot.py:353-356`）。
- **pytdx 不在依赖清单里**，worker 进程里装没装没有核（§2.11）。裁定（16:45、16:55 节）：不引入 pytdx；本地密钥表先做成可配置的只读路径，默认不切换；属 S2-T 的硬门。
- **存储**：每天每码一行，payload 文本实测约 1.26 KB 加每个交易日 47 字节（60 日 4.1 KB、250 日 13.0 KB、500 日 24.8 KB、1250 日 60.0 KB、2500 日 118.8 KB）。年增量（文本上限）≈ N × 250 ×（1.26 KB ＋ 47 B × W），W 是窗口里的交易日数：N=300 时 W=250 约 0.98 GB／年，W=1250 约 4.5 GB／年。W 随本人最早一根日线到锚点日的年数增长；jsonb 与压缩后的实际占用未测。事件序列行（S1）是同一形状，增长相同。

**选项**

- **A：沿用单码 CLI，外部循环。** 脚本对宇宙逐只调用。耗时约 2.3 秒 × N：50 只约 2 分钟，300 只约 12 分钟，占掉窗口的大半到全部。
- **B：只做批量入口，触发另单。** 同一进程读包、解码一次，逐码各走两个事务。代码合入后缺口不会自动消失；「每天有来源」须另立一单。
- **C（不成立，不在选项串里）：并入日批，在 `analyze()` 建快照之前跑一遍。**（v1 的推荐之一）**时序不成立**：`analyze()` 排在 17:30 之后，S1 从 17:30 起拒登记（§2.10）。
- **D：批量入口＋17:30 前的触发槽位＋失败降级＋验收，作为一个交付闭环。** 拆成三个工作包 S2-C、S2-S、S2-T（§10），分 PR、同一件事；闭环完成前只报「代码就绪」。

**裁定：D。**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。

**依据**

1. A 在 N 超过几十只时赶不上收盘批次之后剩下的时间，而且每只重复解码同一份文件。
2. B、D 的批量入口固定开销是一次解码，其余与 N 成正比，是秒级（上面的实测）。
3. **只做 B，或者只合入代码，缺口不会自动消失。** 能让它每天发生的是调度；调度又只在来源证明到位时才有东西可派生。所以「是否消除现象」取决于这一题与题⑨的裁定，而不只取决于代码。
4. **触发必须是 17:30 前的独立槽位**（§5.5）：`analyze()` 太晚，冻结只认 17:30 前可见的行（§2.10）。
5. **这个槽位同时服务 S1。** 有事件股票的四项要每天有来源，靠的也是它；它不是零事件专用的开销。
6. **降级**：任何一步失败，日报照出，缺口保留并归入对应类别（§5.5）。
7. **验收**：三样证据加连续若干个交易日（§10）；做不到就只报「代码就绪」。
8. `--start` 的缺省取法是为了 RSI：取宇宙内最早的最终麦蕊日线日，序列就能覆盖快照的全部会话；日历覆盖不到那么早时报 `window_calendar_incomplete`，由操作者显式给 `--start`。

**若改裁，改哪里**：选 A → 去掉测试点 17，另立「外部循环脚本」一单；选 B → §0 的「能否消除现象」写成「代码就绪；每天有来源需另单 X」（X＝S2-S＋S2-T），§10 去掉 S2-S、S2-T，测试点 25 删除；C 不作为选项。

### 4.8 题⑧ 零事件派生是否必须带完整替换证明

**裁定：选项 2**（orch/tmux-direction@2c494aa5，16:30 节；与 v2 的推荐相同）。

**安全底线（不是选项）**：零事件派生必须有可信来源证明。它是 §3.5、§3.6 的写入硬门，不在本题的可选集合里。（v2 的选项 1 写成「没有来源证明也能派生」，ai.0 评审指出它与写入硬门相悖，v3 改正。）

**现状**：05:50 裁定②的字面是「gbbq 快照完整（记录数校验通过）才可派生」，10.2 的 `records_verified` 也定义为记录数校验。S1 只对**撤回**要求完整替换证明，登记事件不要求（`horizon_adjust_inputs.py:170-178`）；完整观察回执也只在带了证明时才写（`:178-186`）。证明本身只是入参等于文件自哈希（§2.9）。调研 §4.2 把完整替换证明列为四类证据之一。

**选项**（只关乎要不要再留一条库内观察回执）

- **选项 1：只认来源证明，不留观察回执。** `receipt_id` 只是内容哈希，库里没有对应的观察回执行。
- **选项 2：还要求完整观察。** 由来源证明授权写下一条观察回执（与撤回同门槛）；派生前核对库内这条回执，写入路径再核一次（§3.6 第 4 条）。← 裁定

**依据**：零事件与撤回是同一类判断，都靠「记录不在包里」这个负事实。一个格式完好但只含部分股票的文件，记录数校验挡不住，却足以把有事件的股票读成零事件，冻进去的是错的数；S1 正是因此只让带证明的快照撤回。读者只核对行内一致性（§3.4），所以「库内确有可信观察」必须由写入路径核实。与题⑦、题⑨的关系是双向的：没有可信证明，人工和日批都不能放；没有调度，合格的证明也不会每天被消费。

**若改裁，改哪里**：选 1 属于降门，必须另裁，并同步改变守卫、验收与报告承诺；方案 §3.3 第 2 条、§3.6 第 4 条的观察回执核对去掉，测试点 5 改为断言「不留观察回执也派生」。

### 4.9 题⑨ 来源证明由谁、经什么通道安装（v2 新增；v3 按 16:45 节改）

**裁定**：选项仍是 **R1**（orch/tmux-direction@2c494aa5，16:30 节），**通道改为本机客户端旁证**（orch/tmux-direction@2c7419ed，16:45 节）：不申请外网，改用本机通达信客户端已经下好的 gbbq；回执由 ai.0 的工具每个交易日自动生成；证明强度如实标「客户端旁证级」。

**现状**：仓里没有取 gbbq 的网络代码，文件由通达信客户端或人工放进本机（§2.9）。受保护挂载上的回执须由运维侧以 root 安装；应用进程装不了，也不该装（`master/daily_delivery.py:1-6`）。通达信权息数据有没有可编程取数的发布入口、是否带发布时间、是否每个交易日发布——**本文没有核，不假设它存在**。

**裁定的做法**

1. **不申请外网。** 官方入口没有发布时间，也不承诺每天发，走明文 HTTP，协议还禁批量抓取；为它去请用户批外网不值得。来源是用户本机通达信客户端每天自己更新的 gbbq，这条路已经存在，不新增任何出网。原先的取数代理（R1 的旧含义）归档，不再推进；`done/DAILY-ADJ-S2-SRC-1210/channel.md` 的外网通道材料归档为「不申请」的依据，不再作为实现路径。
2. **回执由 #936 的生成器生成**：每个交易日由 WSL 内的用户级定时调同一脚本（17:06、20:20 节，照 #936@53c957a3 的实测，§5.5），在北京时间 17:00–17:14 之间运行、17:15 前出正式回执；内容是文件修改时间、哈希、字节数、声明条数，以及与上一交易日相比是否有变化；放在受保护挂载上。S2 的读口按「受保护回执」去读（§3.5）。
3. **没更新就留缺口**：生成器判 `source_not_updated`、不出正式回执，就不派生，原因写「来源未更新」（`zero_event_source_not_updated`）；负结果直接用生成器的输出认，不另造（§3.5 的映射）。
4. **强度如实标**：「客户端旁证级」。日报可以报「每天有来源（客户端）」，不得写成官方证明；这个标注也写进 payload（`source_attestation.basis`）。
5. **gbbq 不出本机、不进 Git**，规矩照旧。

**各个候选是什么关系**（ai.0 评审要求分清）

| 候选 | 是什么 | 状态 |
|---|---|---|
| 受保护回执读口 | 读回执、核对回执的那段代码（§3.5） | 做 |
| **客户端＋每日回执** | 本机通达信客户端更新 gbbq；#936 的生成器由 WSL 用户级定时每个交易日调一次，回执放受保护挂载 | **裁定的通道。** 不新增出网，不需要用户批外网 |
| 取数代理（R1 的旧含义） | 运维侧从通达信的发布通道取包并装回执 | **归档，不再推进**（16:45 节） |
| R2 | 操作者侧每天人工装回执 | 不做（16:30 节）；回执改为自动生成后也不需要人 |
| P 库内取数回执 | 应用里的取数步把响应的状态、长度、修改时间、取数时刻写进 `pipeline_runs` | 不采用。它证明不了独立性——回执是应用进程自己写的 |
| N 不建来源证明 | 零事件永远留缺口，方案只到代码就绪 | 不是一个启用的选项；它是回执生成器上线之前的实际状态，对外如实报「代码就绪」 |

**依据**：受保护回执是仓内已有的做法，语义正是「不是 API 字段、不是环境变量、不是测试断言」（§2.9）；派生进程造不出它，所以满足反证阻断 3 的「独立可信来源」。⑨有必要单列：文件的证明通道独立于算法与调度。Kimi 复核的结论是选项体系成立、取数代理只能作有条件推荐、不足以承诺每日自动化——16:45 节因此改走客户端。

**若改裁，改哪里**：重新启用取数代理 → §3.5 的回执形状加发布方的时间信号，§10 的 S2-S 改为取数代理并先请用户批外网；改 P → §3.5 的读口换成库内查询，§3.6 第 4 条多核一条取数回执，测试点 19、20 改写。

### 4.10 白名单：跳过类别的逐类依据（v3 新增；16:38、16:42 节，16:50 结单）

**是什么**：C 守卫条件 1 里的那张表——哪些跳过类别「已证明不改变股本和价格」。做成可配置项，**默认为空，目前也是空的**；每收一类都要有可核的出处，并经 Kimi 非作者复核。宁缺勿滥：没有依据的类别一律不收。

**通达信 gbbq 的类别表**（出处：pytdx 仓库的 issue「xdxr 权息资料字段含义+示例」，rainx/pytdx 第 37 号，2026-12-10 取；仓内解码器只把 category 1 当事件，`multi-source-ingest.md:71`）：

| category | 含义 | 怎么处置 |
|---:|---|---|
| **5** | **股本变化** | **已判不收**（见下）。它是唯一有非零收益的类别，所以核过；结论是白名单保持为空 |
| 1 | 除权除息 | 是事件，不在跳过记录里 |
| 2、3、8、9、10 | 送配股上市、非流通股上市、增发新股上市、转配股上市、可转债上市 | 不收：没有出依据；单独准入这一类，按 ai.0 的重算放行数为 0 |
| 4 | 未知股本变动 | 不收：含义未知 |
| 6、7 | 增发新股、股份回购 | 不收：没有出依据，反事实为 0 |
| 11、12 | 扩缩股、非流通股缩股 | 不收，也不得收：它改变股本并造成价格断续 |
| 13、14 | 送认购权证、送认沽权证 | 不收：没有出依据，反事实为 0 |
| 15 及表外 | 类别表里没有；ai.0 的计数显示这份包里有这类帧 | 不收：未知类别 |

**category 5 为什么不收**（Kimi 非作者复核，`done/DAILY-ADJ-S2-ZEROEV-1210/whitelist-review.md`，2026-12-10 16:50 MST）：

- 可核的公开材料把它定义为「股本变化」；四个数值字段是变动前后的流通盘与总股本（pytdx 的读取器把这几个浮点列命名为 `hongli_panqianliutong`、`peigujia_qianzongguben`、`songgu_qianzongguben`、`peigu_houzongguben`，该仓库 `pytdx/reader/gbbq_reader.py` 第 80–84 行；同一位置在除权除息记录里是红利、配股价、送股、配股）。
- 公开示例里有前后股本不相等的 category 5 记录——直接违反「不改变股本」的硬门。白名单按类别生效，必须覆盖该类别的全部记录，一条反例就足以否决整类。
- 个别记录前后相等，推不出整个类别不改变股本；「不造成价格跳空」也替代不了「不改变股本」这个硬条件。
- ai.0 的重算（`bclass-count.md`，具名 2026-12-10 16:38:53 MST；只数股票）显示它是唯一有非零收益的类别：**单类准入至多 5（长窗）／132（短窗）**，而且要求该股的全部跳过帧都只属这一类、没有任何一条命中条件 2 或 3；其余 14 类的单类准入放行都是 0；**只有多类同时有依据，才可能触及 96／714 的天花板**（只被条件 1 挡下、没有被条件 3 挡下的股票数）。这些是收益计数，不是安全证据。

**结单**（16:42 节「依据不成立：在 BOARD 记一行结单，不再报」）：白名单保持为空，不开准入 PR。以后要收任何一类，都走同一条路——先有可核的依据，再经非作者复核，再用一个小 PR 改配置。

**白名单怎么用**：生产者对每只股票的每一条跳过记录逐条判断 C 守卫的三个条件，条件 1 查这张配置表。表为空时条件 1 命中一切跳过记录，选项 2 的放行数为 0。配置随 PR 评审改动，不在运行时改。

## 5. 读者与生产改动点

### 5.1 读者六处

§3.4 的判据函数是唯一的真相，六处都调它。

| # | 位置 | 改法 |
|---|---|---|
| 1 | `features/horizon_adjust_factors.py::_snapshot` `:156-160` | 没有 `ex_rights` 依赖时：payload 经 `_zero_events()` 认定合法 → 返回 `payload["snapshot_sha256"]`；否则照旧抛 `snapshot_sha256`。入参多带 payload |
| 2 | `_check_materials` `:181-183` | `:183` 把 payload 传给 `_snapshot`，相等检查原样成立；后面的参考收盘、日历检查与事件循环不动，零事件行返回空映射 |
| 3 | `_store` `:243` | `max(..., default=<trade_dates[-1]>)`；锚点日不晚于今天已由 `:242` 保证 |
| 4 | `_event_visibility` `:376-385` | 代码不改；第 1、2 处放行后它自然返回空映射而不是 `None` |
| 5 | `_read` `:460` | 零事件行按「事件集为空」进入取因子分支。**只对日报冻结路径开放**（v3 收紧；ai.0 评审必改 1）：`_read` 与 `read_adjustment_factors`（`:406-411`）都加一个缺省关闭的关键字，只有日报的 `_capture`（`adjustments.py:146-166`）在调用时明确打开；通用读取入口不打开，正式重跑闸门走的 `_window_gaps`（`horizon_adjust_factors.py:544`）也不打开，零事件行在那两处仍是缺口。冻结证明的形状不变 |
| 6 | `reports/adjustments.py::_materials_current` `:51-56` | 零事件行的 `source` 取自 `zero_events_source["source"]`，跳过 `len(sources) != 1`；`:66-71` 对零事件行不给 `_retired_events()` 豁免 |

另加 `_store()` 开头的写入守卫（§3.6）。`register_version()` 不另加判断：它经 `_store`、`produced=False`，带标记的 payload 自然被拒。

**不改的**：读者键、取代语义、`_eligible()` 其余判据、`_capture()` 四项、`frozen_factors()`、`_retired_events()` 本身、`register_version()` 对既有输入的拒绝；**`produce_adjust_factors()` 整个函数不改**。

### 5.2 生产

| 位置 | 改法 |
|---|---|
| `ingest/gbbq.py::decode_gbbq` `:104-108` | 跳过照旧，但把每条被跳过记录的 `(market, raw_code, category)`、代码可解析与否、日期可解析与否与日期交给一个可缺省的收集器；`decode_gbbq` 的签名与返回值不变（`read_gbbq_zip`、`cli/tb143_export.py:93` 不受影响）。归属规则：`raw_code` 去掉 NUL 后是 6 位 ASCII 数字 → 记到这 6 位数字名下（不看 `market`，宁可多归）；否则记为「无法归属」。按裁定①（C 守卫） |
| `ingest/gbbq.py::BareGbbqSnapshot` `:41-47` | 加一个带缺省值的字段 `skipped`：**逐条明细**——每条被跳过记录的 6 位代码（解不出记为无法归属）、类别、`market`、日期（解不出则空）。**决策只用明细**：C 守卫的三个条件要类别、代码、`market` 和日期相对窗口的位置，按码的计数重建不出来；计数只进批量回执与日志，作可观测性。缺省值表示「未知」，未知按「有」处理，不派生（fail closed）；S1 用例按位置构造的 5 个实参照旧可用（`test_daily_adjustment_s1_pg.py:64-65`）。`read_gbbq_file`（`gbbq.py:69-72`）总是填它 |
| `ingest/horizon_adjust_daily.py::_window` `:41-59` | **不改。** 空返回照旧排在日历计算之前——无证调用必须保持 S1 的原行为（ai.0 评审必改 2）。S2 分支需要的会话与日历在该分支里自己算（下一行） |
| `ingest/horizon_adjust_daily.py::produce_owned_close` `:103-106` | `selected` 为空时分两路。**没有可信来源证明**：照 S1 原样 `return None`，不查日历、不加身份规则。**有可信来源证明**（`trusted_attestation()` 读到了，§3.5）：进入 S2 分支——`.BJ` 即拒；算会话与日历，缺覆盖报 `window_calendar_incomplete`；按 §3.3 逐条检查；取锚点日参考收盘（`_bars`，`:62-74`）→ `register_reference_close`（`:115-116`）→ 写逐码裁决 → 调专用生产者。原因码由并列的新入口带出（返回值多一个原因字段）；`produce_owned_close` 的签名与返回类型不变 |
| `produce_owned_close` 开头（`horizon_adjust_daily.py:77-89`） | **不加东西。** v2 要在函数开头加「`.BJ` 即拒」，会改掉现有入口的行为；v3 把这条放进 S2 分支与批量入口（都是新路径）。CLI 的正则（`cli/daily_adjustment.py:30-32`）继续只护 CLI 这一个入口 |
| `ingest/horizon_adjust_zero.py`（新模块，名字可由实现人调整）新函数 `produce_zero_event_factors()` | 放在 `ingest`，不放在 `features`（v2 放错了，两份评审都指出）：它要用 `BareGbbqSnapshot`、`source_evidence()`、来源证明读口，这些都在 `ingest`。入参：快照、窗口、锚点日那条日线的版本行 id。自己重算 `source_evidence`、自己调 `trusted_attestation()`、自己拼 payload（§3.2），先写逐码裁决，再调 `_store(conn, …, trade_dates[-1], "cumulative", K, transform_version, payload, rows, None, produced=True)`——与 `horizon_adjust_factors.py:326-327` 同一组键 |
| `features/horizon_adjust_factors.py::_store`（`:226` 起） | 写入守卫（§3.6）：取观察锁、核锁内最新的完整观察、核逐码裁决、边界重核空集合。**没有回退**：无论分层怎么落，`_store` 或其更底层的唯一写入汇点必须 fail closed 地核裁决与回执；做不到就停止写入，不能删这一项（Kimi 复核必改 1） |
| `ingest/horizon_adjust_inputs.py::register_rights` `:135-189`、`RegisteredRights` `:26-30` | ① `register_rights` 的签名与行为都不变（S1）。授权完整观察的是 `ingest` 里的一个内部函数：它先调 `trusted_attestation()`（§3.5），读到了才写下带来源证明摘要的完整观察回执；读不到就不授权。调用方传不进任何「受信」的对象。**先验后用**（§3.3）：授权之前先做 P3 与该码的条件 2，不过就不授权——没有完整观察，S1 的代码就不会以遗漏撤回（`horizon_adjust_inputs.py:170-174` 只在带证明时走）。人工 S1 入口不变。② 回报本轮写下的撤回头（题⑤的 C 要用）。不加表、不加列；`stats` 只在带来源证明时多一个键 |

**`records_verified` 何时为真**：只由专用生产者在 `source_evidence()` 通过（`horizon_adjust_inputs.py:38-47`）、来源证明核对通过、库内观察回执核对通过之后写 `true`。读者见到 `true` 即信任其「已重算」，另做行内一致性核对（§3.4）。

### 5.3 来源证明读口（v2 新增；裁定⑨）

| 位置 | 改法 |
|---|---|
| `ingest/gbbq_source.py`（新模块，名字可由实现人调整） | `trusted_attestation(snapshot, now) -> AttestationResult`：返回「证明或没有」加一个原因——有／`missing`／`not_updated`／`stale`／`mismatch`（§3.5 的映射）。按配置里的受保护目录自己读当日的正式回执、当日观察与上一交易日的观察（读法照 `master/daily_delivery.py:59-106`），自己对手里的快照核对；不接受调用方传入的路径或对象。放在 `ingest` 下，不进 API 链 |
| 同一模块 | 生产者解码的快照取自快照目录里当日的 `<日>.gbbq`（#936 归档的同一份字节，只读挂载）：普通文件、`O_NOFOLLOW` 打开，读出的哈希、字节数、声明条数就是与回执核对的三项（§3.5）。不读客户端正在写的文件——回执与被解码的字节因此是同一份 |
| `app/config.py` | 两个键：来源证明目录、gbbq 快照目录——就是 #936 的 compose 层给 worker 的两项只读挂载：`AIA_S2_TDX_CLIENT_RECEIPT_DIR`（`/run/aia/receipts/s2-tdx-client`）与 `AIA_S2_TDX_CLIENT_SNAPSHOT_DIR`（`/run/aia/s2-tdx-client`），`deploy/compose/docker-compose.s2-tdx-client.yml:11-18`（#936@53c957a3）。客户端的 gbbq 文件路径由调度入口持有，应用里不再配一份。形状沿 `daily_bars_source`（`:529`），缺省关闭 |

### 5.4 原因码（名称可由实现人调整，语义不可）

| 码 | 出现在 | 含义 |
|---|---|---|
| `zero_event_source_attestation_missing` | 生产／批量 | 当日没有可用的来源证明，且不是「来源未更新」：正式回执与当日观察都不在（没跑，或在写观察之前就失败）；回执文件的属主、权限、字段集合不对而读作没有；或内容已更新却没能在 17:15 前发布。映射与优先级见 §3.5。按裁定⑨ |
| `zero_event_source_attestation_mismatch` | 生产／批量 | 来源证明与手里的快照对不上：哈希、字节数、声明条数；或 `file_mtime` 不是当日、`changed_since_prior_trading_day` 不为真（§3.5） |
| `zero_event_source_stale` | 生产／批量 | 时刻不对：`trade_date` 不是锚点日；`generated_at` 不在当日 `[17:00, 17:15)` 内或早于 `file_mtime`；`not_before`、`expires_at` 不是当日 17:15、17:30；消费时刻不在 `[not_before, expires_at)` 内（未生效或已过期） |
| `zero_event_source_not_updated` | 生产／批量／日报 | 生成器今天跑过、判了 `source_not_updated`，并且留下了当日观察：没有正式回执，只有当日观察——源文件的修改时间是当日，但与上一交易日的观察 `sha256` 相同，或者没有上一交易日的可信观察基线（基线不存在，或它的 `file_mtime` 日期不是上一开市日）（`s2-tdx-client-receipt.py:116-122`）。修改时间不是当日、或晚于观察时刻的，生成器在写观察之前就返回，不留当日观察，不归这一码（归 `zero_event_source_attestation_missing`，`:111-113`）。日报写「来源未更新」（16:45 节） |
| `zero_event_requires_complete_observation` | 生产 | 没有由来源证明授权的完整观察（裁定⑧） |
| `zero_event_observation_receipt_mismatch` | 生产／`_store` | 库内观察回执与 payload 的证据或来源证明摘要不符 |
| `zero_event_ruling_missing`、`zero_event_ruling_stale`、`zero_event_ruling_mismatch` | `_store` | 库里没有这个码的逐码裁决；锁内最新的完整观察不是裁决绑定的那一条（之后又来了一次更新的观察；v4 改按完整观察的 `id` 比）；裁决与本行的锚点、窗口、交易日或参考依赖对不上——参考依赖必须是那唯一的一条锚点日日线（v3 新增，v4 收紧） |
| `zero_event_active_head` | `_store` | 边界重核发现覆盖范围内有未撤回的权息头（v3 新增） |
| `zero_event_skipped_records` | 生产 | 该码的跳过记录命中 C 守卫的任一条件（裁定①，16:38 节）；回执里记下命中的条件与类别；命中条件 2 的码当天也不授权完整观察、不以遗漏撤回（§3.3） |
| `zero_event_skipped_unattributable` | 批量 | 文件里有无法归属的跳过记录：整包不授权完整观察、不撤回、不派生零事件（裁定①；§3.3） |
| `zero_event_after_retraction` | 生产 | 锚点日当天登记过撤回头（裁定⑤） |
| `adjustment_unsupported_identity` | 生产／CLI | 北交所或身份不符（S1 已有，S2 多一处检查） |
| `zero_events_flag`、`zero_events_source`、`zero_events_attestation`、`zero_events_inconsistent`、`zero_events_factor`、`zero_events_dependency` | 读者 | 认定失败的六类：标记不全、来源块不全或未验证、来源证明块不合法、与审计对不上、因子非全 1、依赖自相矛盾 |
| `zero_events_registrable_only_by_producer` | `_store` | 带零事件标记的 payload 过不了写入守卫 |
| `derivation_outside_cutoff` | 生产／调度 | S1 已有；在调度里表示 17:30 前没轮到这一码 |
| `daily_adjustment_batch_failed` | 调度 → 日批输出 | 批处理整体失败（§5.5） |

沿用的 S1 原因码不重复列（`truncated_file`、`unproved_frame_count`、`snapshot_out_of_order`、`reference_bar_required`、`window_calendar_incomplete`、`owned_scope_required`、`registration_outside_cutoff` 等）。日志只记码与计数，不记 payload 内容，也不出现代码与用户标识（沿 `adjustments.py:187-191` 与 S1 用例 `test_daily_adjustment_s1_pg.py:601-614`、`:500` 的规矩）。

### 5.5 入口、调度与降级（裁定⑦）

**批量入口**：`python -m app.cli daily-adjustment --owner <uuid> [--start <date>] --apply`，登记进 `COMMANDS`（`cli/__main__.py:28-48`）。**不收 `--snapshot`，不收 `--complete-sha256`**：文件路径与来源证明目录取自配置。逐码各走两个事务，一码失败不影响其他码，末尾按原因计数，结果写进库内批量回执。单码 CLI 保留不动（S1 行为，只管事件与人工撤回；没有来源证明，它写不出零事件行）。

**批量回执的时序**（v3 新增；ai.0 评审必改 4）：

- 领取任务时先写一行 `running` 的回执（`kind="daily_batch"`、`step="daily_adjustment.batch"`、`run_date=锚点日`，`stats` 里放用户标识与本次领取的范围；逐码结果带上**该码所用的证照**——处理该码时本人的活跃证照，`horizon_adjust_daily.py:34-38`；逐码原因随证照变，归类要按它对，§5.6）；逐码处理完把同一行写成终态 `ok`／`partial`／`failed`，并补上逐码结果、按原因的计数、来源证明摘要。取值都是表上已有的（`db/tables/realtime.py:307-308`），不需要迁移。
- **派生时不看终态回执。** 每只码派生前只核三样：本次已领取的任务（这一行回执属于本次、状态是 `running`）、收盘终值（锚点日那条最终麦蕊日线，`reference_bar_required`）、独立证据（来源证明与由它授权的完整观察，§3.3）。终态回执是结果，不是前置——否则「回执写完才算派生过、派生完才写回执」成了循环。
- **终态回执用于验收与归类**（§5.6、§10）：验收看它是否在 17:30 前写成终态；日报归类只认「同用户、同锚点日、在报告截止前已是终态」里 `finished_at` 最晚的那一条，逐码原因还要同证照（§5.6）。回执停在 `running`（进程中断）算「没有终态」，不用于归类。

**触发槽位**（S2-T；裁定：S1 与 S2 共用这一个槽位）：

- worker 的钟点计划（`workers/jobs.py:557`）里加一个任务，排在 17:15 的窗口，与收盘批次同窗（`:129`、`:566-574`）。任务签名沿 `daily_bars_fetch_task`（`marketdata/daily_bars.py:1350-1357`）：用户参数为空时对全部用户。
- 任务按人执行：先等本人当日收盘批次就绪（`daily_bars_ready()`），就绪后调批量入口；**17:30 减安全余量为截止**，没轮到的码记 `derivation_outside_cutoff`。等待不得长阻塞心跳（实现时核对 worker 的并发与超时设置，可用既有的延迟唤醒，`ingest/daily_bars_schedule.py:38-58`）。
- 批量入口由触发槽位统一调用；S1（有事件股票）与 S2（零事件股票）的派生都从这里进。事件路径在槽位里是否也要求当日来源证明，另裁（§8）；没有另裁之前按 S1 原样，不要来源证明。受配置开关控制，缺省关闭。
- 为什么不能放进 `analyze()`：§2.10。

**S2-T 的范围与硬门**（不在 S2-C1／C2／C3 内；裁定见 16:30、16:45、16:55 节，两份评审都要求列为开闸条件）：

1. **不引入 pytdx：本地密钥表**（16:45 节定方向，16:55 节定做法）。A 与 C 并行、B 关闭。A：只写一个可配置的只读路径，加 fail closed 的错误码（`local_key_table_missing`／`unreadable`／`invalid_keys`／`unverified`），**默认不切换**，main 上 S1 现有链路保持原样；在真实表来源确认、样本输出逐条一致之前，不许改成「无表即拒」。C 已结单：来源不可核（Kimi，`keysrc.md`，2026-12-10 17:11 MST）；21:12 节裁定选 ①＋③——A 照常、默认不切换，S2-T 另评估不依赖密钥表的事件来源，首选麦蕊的除权除息数据（§2.11）。B（tdxdata 0.2.15）：不可固定版本引入——它的 NOTICE 承认移植 pytdx 的解码并使用其常量表，上游清白不成立。实现 ai.4，评审 ai.0（§2.11）。
2. **S1 的单码 CLI 以自己的命令名登记进 `COMMANDS`**（它今天没有登记，`cli/__main__.py:28-48`；名字由实现人定，例如 `daily-adjustment-code`），与批量的 `daily-adjustment`（上面）是两个入口；`python -m app.cli.daily_adjustment` 的原调用保留不动。单码与批量入口、共用的槽位、实际的调度回执都要验收。

**部署与定时的口径**（16:55、17:06、20:20 节；照 #936 的部署包，不另造）：
- **部署改动的批准**（16:55 节，编排者代批）：改动清单与回滚步骤——原 Compose、挂载、定时器各一行——先放进 Git（#936 的 `deploy/runbooks/s2-tdx-client-local.md:9-11`）；只重建 worker，其余服务不动；收盘后执行；不新增出网；今天的手工回执留档，不补派生。题⑨的受保护回执读口与「客户端旁证级」口径不变。
- **怎么重建 worker**（17:06 节选 A）：走既有的受控维护入口，临时只放行原 `aia-local`、固定的原三层加 S2 层、一次仅限 worker 的重建。放行范围在入口里写死（服务名、compose 文件、执行一次），不留通用参数；不给 ai.0 加 sudo，不改凭据目录权限。改动、执行步骤、回滚步骤先进 Git，另一席核验后再执行；执行完立即撤回放行项，恢复到只放行原 nginx／后端 restart，组长报一行（含撤回确认）。失败按回滚恢复原 worker、报 BLOCKED，不在宿主上临场改。
- **定时入口**（20:20 节）：不走 Windows 计划任务。由 WSL 内的用户级定时（`ys0210`）调同一回执脚本，默认禁用，门控核过、ai.4 独验后再启用；ai.0 实现，ai.4 独验。本机实测（#936@53c957a3，`done/DAILY-ADJ-S2-DEPLOY-1210/wsl-timer.md`）：用户 systemd 总线连不上，cron 也没有在跑——所以是**用户 crontab 模板、任务行默认注释**；cron 不运行时，由同一用户在独立的 `tmux -L aia-s2-tdx` 会话里跑包装器的 `--watch`，WSL 重启后按同一命令恢复。启用与停用靠状态目录里的 `enabled` 文件（`s2-tdx-client-local.md:24-46`）。不新增出网。
- **与 S2-T 的槽位分开**：上面是宿主侧的回执定时（17:00–17:14，产出证明）；S2-T 的触发槽位在 worker 的钟点计划里（17:15 的窗口，消费证明，见上）。两者各验各的。
- **8080 同步**：非确定性行的修法 #935 已合入（`main@cd030cd8`）；普通的 8080 同步等这个 main 头的 CI 绿（20:20 节）。

**降级**（任何一种都不阻断日报：日报照出，缺口保留，类别如实）：

| 情形 | 处置 | 日报类别 |
|---|---|---|
| 来源证明读不到（没跑、发布晚了、属主或权限不对）、未生效、过期或与文件不符（§3.5 的映射） | 整批不派生，回执记原因 | 证明缺失 |
| 当日文件没更新（生成器判 `source_not_updated`，§3.5） | 同上 | 证明缺失（文案带「来源未更新」） |
| 坏包、读文件失败 | 同上 | 证明缺失 |
| 单码异常 | 记数，继续下一码 | 按该码的原因 |
| 17:30 前没跑完 | 余下的码记 `derivation_outside_cutoff` | 没有别的明确根因时才是「功能或调度未做」 |
| 任务整体失败，或没被排进计划 | 没有回执，或回执为 `failed` | 没有别的明确根因时才是「功能或调度未做」 |
| 回执停在 `running`（进程中断，没有终态） | 不用于归类与验收 | 没有别的明确根因时才算「功能或调度未做」 |
| 开关关闭 | 不跑 | 没有别的明确根因时才是「功能或调度未做」 |

按原因的计数进日批输出的 `issues`（沿 `workers/daily.py:128-130` 的记法），逐码原因在批量回执里（题⑥）。

### 5.6 报告分类（裁定⑥）

| 位置 | 改法 |
|---|---|
| `reports/adjustments.py` 新函数 `adjustment_gap_class()` | 按 §4.6 的判别表返回缺口串；入参是连接、用户、证照、代码、锚点日、报告截止。两次查询：当日派生行的存在性、当日的批量回执 |
| `reports/dimensions.py::load_inputs` `:148-261` | 多记两样，**都取自同一次选定的 owned 快照**（v3 新增；ai.0 评审必改 4）：① 该码在 `omitted` 里的条目——循环里找到该码的 instrument 时（`:183`），就从**这一份**快照的 `body`（`:175`）里取 `omitted`，不取遍历中别的快照的；这一日没有任何快照含该码的 instrument 时，显式选出当日的 owned 快照（`trade_date` 等于该日、按 `created_at` 最新，与 `:165-174` 的选法一致）读它的 `omitted`；选不出就当作「不在宇宙里」。② 这四项在锚点日为空时调用上面的函数，结果放进返回值 |
| `reports/dimensions.py::collect` `:447-460` | 四项里值为空、且上面有结果 → `missing(key, <缺口串>)`。`f.close_qfq` 有值而 `f.rsi14` 为空（warmup 或平直序列，`:240-243`）照旧 `missing_input_or_warmup` |
| `reports/adjustments.py::freeze` `:181-191` | 「没有版本行」「没冻上」「异常」三个计数各记一条日志（基线，不随题⑥的选项变）；日志只记计数 |
| `features/daily/gapFields.ts:32-42` | `GAP_ISSUE` 加八条文案——五个类别按根因分成八个缺口串（§4.6 表） |
| `features/daily/DailyDimensions.tsx:13-18` | `gapText` 对 `adjust_` 开头的缺口串不加「（无数据源）」后缀 |
| `schemas/enums.py:293-301`、`signals/models.py:72-75` | **不改**（`GapReason` 与 `Gap` 的形状都不动） |

**归类的时点与范围**（v3 新增；ai.0 评审必改 4）：

- 批量回执分两段看。**汇总段**（整包没过：P1–P3、来源证明的四种负结果、坏包、批处理整体失败、开关关闭）与证照无关：只认同用户、`run_date` 等于报告日、在**报告截止**（`report_bar_cutoff`，`daily_snapshot.py:41-43`，即不晚于当日 17:30）之前已是终态的回执。**逐码段**里的原因按随证照处理：至少 `reference_bar_required` 取决于本人证照的最终麦蕊日线（`horizon_adjust_inputs.py:198-202`、`daily_snapshot.py:314-320`），没有逐条审定过哪些原因与证照无关——所以只认「该码所用的证照」等于本次报告证照（建 owned 快照时的活跃证照，`daily_snapshot.py:302`）的那些；对不上的，视同本证照当日没有这一码的终态回执。v3 写「用到的字段都不随证照变」不对，v4 改正。同一天几次尝试都在截止前成了终态，取 `finished_at` 最晚的那一条（`db/tables/realtime.py:304`），不是任意一条；迟到回执（截止后才写完）不参与归类——它不能给已经冻结的快照重新解释缺口。
- 「当日派生行」同样限定到同用户、同证照、`data_date` 等于报告日、在报告截止前可见。
- 这样一份快照日后回读，类别与冻结当天相同。「代码就绪」（S2-C 合入、S2-T 未上线）这段时间四项显示「功能或调度未做」；「每天有来源」要等 S2-T 与回执生成都上线后的验收（§10），两者不混。

**按根因归类**（v3 新增；Kimi 复核必改 3）：「按设计保留」只留明确的设计边界——北交所、撤回当天、宇宙外，另加证照未绑定；缺最终日线、日历不全、板块映射缺失都是数据没齐，归「没有行情（数据未齐）」，各给一个缺口串。五类的框架不变，变的是每一类里装什么。v4：明确的根因都排在 `adjust_not_run` 之前（§4.6 的顺序与范围）。

## 6. 契约同步（随 S2 实现 PR 一起提；各条按对应的裁定）

| 文件:行 | 现在的话 | S2 改什么 |
|---|---|---|
| `docs/contracts/horizon-inputs-base.md:135`（§3.1 payload 表） | 「…纯合成明确 synthetic，不把空事件集合自动解释为因子 1」 | 加限定：零事件序列必须显式标 `zero_events`、`basis` 与 `zero_events_source`，读者只认显式标记，仍不自动解释（题②③） |
| 同文件 `:93`（§2 A1-3） | 「…缺因子不补 1，返回 `adjust_factor_missing:<date>`」 | 把两种「缺」分开写：**未知缺因子**（事件集未知或不全）保持缺口、不补 1；**空乘积**（已证明覆盖范围内无生效事件）的因子 1 是乘积结果，按 §3.1 零事件序列登记，不属于补 1（题①） |
| 同文件 `:361`（§7.1 第 1 条） | 「不得无条件装载空因子列表」 | 补一句：零事件序列的 `factors` 逐交易日显式为 1，不是空列表；正式重跑闸门不在本次放行范围 |
| 同文件 `:165-284`（§3.4 键名表） | 没有三个新键 | 加 `zero_events`、`basis`、`zero_events_source` 三行与 `integrity_audit.source_attestation` 一行，并写明：派生行的 `source_key` 是 `"cumulative"`；`payload.snapshot_sha256` 是累计因子序列的身份键（事件序列与零事件序列都是 K）；`zero_events_source.snapshot_sha256` 是这份零事件证明所依据的那一次 gbbq 观察；`records_verified` 的范围（§3.2）（题②⑨） |
| 同文件 `:224`、`:320`、`:333` | 「允许 []，表示无因子，不得解释为 1」「不新增错误码」「空序列均无可用因子并保留缺口」 | **不改**。前两句正是 S2 逐日写 1、不动闸门的依据 |
| 同文件 `:225`（§3.4 键名表「权息快照哈希」） | 「…其哈希须与依赖的 ex_rights 版本 payload 中的 `snapshot_sha256` 一致」 | 加一句例外：零事件行没有 ex_rights 依赖，它的 `snapshot_sha256` 是稳定键 K（与事件序列行相同），一致性改由 `zero_events_source` 与来源证明块保证（ai.0 评审必改 1） |
| 同文件 `:316`、`:333`（§6 P4 读取及其用例表） | `read_adjustment_factors` 按 §4 取数；合法版本返回 P4 四项 | 加一句：零事件行只由日报冻结路径消费（`_capture` 明确打开开关）；通用 P4 读取与正式重跑闸门缺省不认零事件行，读到时返回缺口（ai.0 评审必改 1） |
| `docs/contracts/multi-source-ingest.md:74`、`:77` | 「最早交易日因子为 1（…「未验证」）」；北交所不补 1 | **不改**。空乘积为 1 是代数事实（探针 §2.6：事件集为空时乘积恒为 1），零事件行不依赖这句连乘公式已被验证；连乘的验证状态仍以这句自带的「未验证」标注为准。北交所保持缺口 |
| 同文件 `:174` | 「其他 market（含北交所）、category 不为 1：跳过」 | 加半句：被跳过的记录逐条回报（代码、类别、`market`、日期；代码解不出的记为无法归属）；零事件放行按 C 守卫对它们逐条判断——类别不在白名单、代码或日期解析不出或 `market` 不是 0／1、日期在窗口内或晚于窗口起点，命中任一即拒该码；只有代码解不出的记录才拒整包（题①，16:38 节） |
| 同文件 `:176` | 「截断、包 sha256 与清单不符：整包拒绝」 | 补一句：日批的「清单」是当日来源证明回执（§3.5）；调用方传入的文件自哈希不算清单（题⑧⑨）；自动路径先验过跳过记录，才以遗漏作撤回证据（§3.3） |
| `docs/contracts/trading-calendar-exrights.md:35`、`:47`、`:63`、`:70` | 缺因子不补 1；北交所保持缺口 | `:35`、`:70` 各加半句区分「缺因子」与「已证明无事件」；`:63` 北交所一句不动 |
| `docs/contracts/daily-snapshot-from-bars.md:72`、`:96` | owned 快照不写 factors；缺因子走 `adjust_factor_missing` | **不改**（求值路径不变；题⑥选 D 不写 instrument 字段）。日批输出多几条 `issues` 串，按该契约对 issues 的现有约定处理（实现时核对） |

## 7. 测试点

虚构码 999991–999995；沿用 `tests/backend/unit/test_daily_adjustment_s1_pg.py` 的夹具与 `produce`／`freeze` 两个辅助函数。零事件用例另加一个辅助函数：它多带一份伪造的来源证明回执（属主与权限的伪造写法沿 `tests/backend/unit/test_daily_bars_grant_and_trade_date_t_t73b.py:236-276`），并调并列的新入口。无证的用例不带它，走 S1 原入口。

1. **零事件正例。** 当日来源证明、由它授权的完整观察、包里没有该码 → 返回一个版本行：`payload.zero_events is True`、`basis == "zero_events"`、来源块五键齐且 `records_verified is True`；`integrity_audit.source_attestation` 五键齐；`factors` 条数等于 `trade_dates`、每项 `value == "1"`；**`source_key == "cumulative"`、`source_version == payload.snapshot_sha256 == K`**（裁定②）；真实文件哈希只出现在 `zero_events_source.snapshot_sha256` 与 `integrity_audit.evidence.gbbq_snapshot_sha256`，两处相等；`dependency_ids` 只有锚点日那条 `daily_bar`；`_intact` 成立；`scope == "per_licence"`。`freeze()` 得到四键加 `factors` 的证明，`version_id` 是这一行；`load_inputs` 的 `f.close_qfq`／`f.high_qfq`／`f.low_qfq` 等于原价。
2. **不是补 1。** `payload.factors` 非空且逐日为 1；把同一行克隆成 `factors == []` 后 `freeze()` 为空。`prepare` 对空因子列表全空的行为由既有 `test_missing_factor_stays_gap_not_one` 继续钉住。
3. **未标记的空依赖仍拒（负例）。** 既有 `test_registration_rejections` 不改不回退；另加一例：带 `zero_events` 标记走 `register_version` 被拒（`zero_events_registrable_only_by_producer`），仍无 `adjust_factor` 行。
4. **四种情形**（裁定①与 C 守卫）。(a) 包里没有该码 → 派生。(b) **断言不派生，不随配置**：只有 `category=2` 的记录（夹具的 `record(..., category=2)`）→ 原因码 `zero_event_skipped_records`，命中条件 1（白名单默认为空）；换成 category 11、12 与一个表外类别各一次 → 同样不派生。(c) 事件除权日早于 `start`，且该码另有跳过记录——记录日期早于 `start`、代码与日期可解析、`market` 是 0／1：白名单里有这个类别（测试里用只供测试的配置项）→ 派生；白名单里没有 → 不派生；记录日期落在窗口内或晚于 `start` → 不派生（条件 3；等于起点、窗口内、晚于锚点日各一例）；代码可归属而 `market` 不是 0／1 或日期解析不出 → 只拒这一只码（条件 2）；晚于锚点日的事件头本身不使读者拒绝。(d) 最后一个事件被撤回 → 与测试点 11 合并断言。
5. **完整性门槛（负例，裁定⑧）。** 没有由来源证明授权的完整观察 → 不派生、无版本行、`freeze()` 为空、原因码 `zero_event_requires_complete_observation`。S1 的四种坏包（`:285-293`）照旧整包拒绝。
6. **北交所仍是缺口（负例）。** 分三处，v4 拆清（Kimi 必改 7）：CLI 的身份校验拒 `.BJ`（`cli/daily_adjustment.py:30-32`）；没有可信来源证明时直接调 `produce_owned_close`，行为与 main 上相同——`selected` 为空返回 `None`（`horizon_adjust_daily.py:105-106`），不因为 S2 多出一条拒绝（测试点 26(c)）；**进入可信 S2 分支之后**（并列的新入口与批量入口）`.BJ` 才按新规则拒，原因码 `adjustment_unsupported_identity`。三处都无任何行；`compute_adjust_factors` 的 `.BJ` 分支不变。
7. **截点内出现事件头（必加）。** (a) 零事件序列派生后，同日截点前用 `register_rights(complete_sha256=None)` 再登记一条窗口内事件 → `freeze()` 为空；(b) 该事件登记晚于 17:30 → 当天仍冻上，次日不冻；(c) 事件的除权日早于 `coverage_start` 或晚于锚点日 → 不影响；(d) 事件头分叉 → 不冻；(e) 只有撤回头 → 照常冻上。
8. **同日双向取代**（裁定②；需要生产者，随 S2-C2 交付）。(a) 零事件→事件：上午零事件序列，下午截点前登记进一条窗口内事件并重派生 → 只有一个头，冻上的是事件序列，因子不全为 1。(b) 事件→零事件：同一天第二次派生把 `start` 挪到全部事件之后（情形 C）→ 只有一个头，冻上的是零事件序列，因子全为 1。(c) 两步里先后两行的 `source_key` 都是 `"cumulative"`，后一行的 `supersedes_id` 是前一行的 id。(d) 同一个观察时间重放 → 返回同一个版本行。撤回之后的转换不在这里，见测试点 11（v1 把它写在这里，与题⑤的推荐冲突）。
9. **观察时间单调。** 迟到旧包（取得更早、带事件）报 `snapshot_out_of_order`，零事件序列照常冻上。
10. **跨日**（裁定④）。D1 零事件序列冻上；D2 带当日来源证明的新观察派生出 D2 序列 → D2 冻上，D1 仍用 D1 的证明；D2 没有派生 → D2 为空，D1 不受影响。
11. **撤回后转零事件的时机**（裁定⑤）。按裁定 C：撤回当天 → 不派生，原因码 `zero_event_after_retraction`，`freeze()` 为空（S1 用例 `:258-262` 的原断言）；下一交易日带当日来源证明再跑 → 派生出零事件序列并冻上。
12. **参考收盘与日历守卫照旧（负例）。** 锚点日无最终麦蕊行 → `reference_bar_required`；日历缺一天 → `window_calendar_incomplete`（零事件时现在也会算到）；登记晚于 17:30 → `registration_outside_cutoff`；不在本人宇宙或无活跃证照 → `owned_scope_required`。
13. **回滚（事务）。** 在零事件分支里注入异常 → 没有 `adjust_factor`、没有新 `daily_bar` 行，完整观察回执保留；去掉注入重跑成功。两会话负例：提交前另一会话 `freeze()` 为空，提交后才有证明。
14. **读者真值表（负例）。** 对 §3.4「拒」的每一行造一条克隆行：`zero_events: false`、缺 `basis`、`basis` 是别的值、四个键只带其中几个、来源块缺键、`records_verified: false`、`receipt_id` 与审计不符、来源证明块不合法（`basis` 不是 `client_corroboration`、`trade_date` 不等于 `coverage_end`、`file_mtime` 的北京日期不是 `coverage_end` 或晚于 `evidence.obtained_at`、`receipt_generated_at` 不早于当日 17:15 或早于 `file_mtime`、`attestation_sha256` 不是 64 位小写 hex，各一次；v4 按 §3.4 的现行字段改，`acquired_at`／`published_at` 是 v2 的旧字段）、带事件依赖、没有日线依赖、`factors` 含非 1 的值 → `freeze()` 为空；对已冻的证明做同样的改动，`frozen_factors()` 返回空。
15. **正式重跑闸门不变。** `formal_rerun_gate` 对零事件行仍记 `adjust_factor_missing`，`ok` 为假。
16. **审计**（题⑥）。`freeze()` 的日志各带计数，且不含 payload 细节（沿 `:601-614`）；生产侧每个拒绝原因各输出一次计数，日志里不出现代码与用户标识（沿 `:500`）。
17. **批量入口**（裁定⑦；随 S2-C2 交付，§10）。`read_gbbq_file` 只被调用一次（打桩计数）；不收 `--snapshot`、不收 `--complete-sha256`，传了即拒；逐码独立事务：第二只注入失败后第一只的行仍在、第三只照常；末尾计数对得上，批量回执的 `status` 与 `stats` 与之一致；`.BJ` 与宇宙外的码有明确码；缺 `--apply`、缺包、坏包在解码前拒绝（沿 `:139-152`）。
18. **缺口文案**（裁定⑥；按根因）。§4.6 判别表里八个缺口串各至少一例，每类不止造一个最方便的例子：「没有行情（数据未齐）」的三个缺口串分别用缺当日最终日线、锚点日无本人证照的最终麦蕊日线（`reference_bar_required`）、日历缺一天、`security_board_missing` 来造；证照未绑定（`owned_snapshot_licence_unbound`）、北交所、撤回当天都归「按设计保留」；有当日派生行而没有冻结证明 → `adjust_reader_refused`；证明类原因 → `adjust_proof_missing`，含「来源未更新」；没有当日终态回执、又没有别的明确根因 → `adjust_not_run`；证照未绑定且当日无终态回执 → `adjust_licence_unbound`，不是 `adjust_not_run`（v4）。夹具来源：批量原因用真实批量入口跑出的回执；造不出的终态（迟到、停在 `running`）用直接插入的回执行，逐例注明（v4；Kimi 必改 6）。冻结成功的没有缺口；`f.close_qfq` 有值而 `f.rsi14` 为空 → 仍是 `missing_input_or_warmup`。前端对应用例各一条。
19. **来源时效（负例，v2 新增）。** (a) D1 用包 P1 派生过；D2 没有当日的来源证明（只留着 D1 那一份），不换文件再跑 → 不派生，没有新的版本行、没有新的完整观察回执，原因码 `zero_event_source_attestation_missing`，D2 的 `freeze()` 为空。(b) 把 P1 复制一份，使 mtime 与读取时刻都是现在，仍然没有当日的来源证明 → 同 (a)，仍不派生。(c) 当日的来源证明写的是另一个哈希 → `zero_event_source_attestation_mismatch`。(d) 装错了：当日的路径下放着一份 `trade_date` 是昨天的证明 → `zero_event_source_stale`。(e) **真实输出链**（v4 改；ai.0 必改 4；v4.1 拆清）：按 #936 自己的用例的写法（假时钟、合成源文件）直接调生成器的 `publish()`（`s2-tdx-client-receipt.py:85`），把它写在受保护目录里的文件交给读口。留得下当日观察的只有这三种——都在 17:14 之后跑、源文件的修改时间是当日：同摘要（`sha256` 与上一交易日的观察相同）、无基线（没有上一交易日的观察）、基线不可信（上一交易日观察的 `file_mtime` 日期不是上一开市日），各一次 → 没有正式 `<日>.json`，有当日观察（`:118-122`）→ `zero_event_source_not_updated`，日报归「证明缺失」，文案带「来源未更新」。(f) 对照「任务没跑」与「旧文件」：受保护目录里当日两样文件都没有 → `zero_event_source_attestation_missing`。前一种是任务没跑；后一种是源文件的修改时间不是当日、或晚于观察时刻，生成器在写观察之前就返回（`:111-113`）。日报同样归「证明缺失」，文案不带「来源未更新」。(g) 内容已更新、正式回执却没发布（假时钟跨过 17:15，`s2-tdx-client-receipt.py:135-137`）→ `zero_event_source_attestation_missing`。(h) 17:15 前读（未生效）与 17:30 后读（过期）各一次 → `zero_event_source_stale`。
20. **伪完整证明（负例，v2 新增）。** (a) 调用方传 `--complete-sha256`，值等于文件自哈希，但没有来源证明 → 不派生（S1 会为它写完整观察回执，零事件分支不认）。(b) 应用进程自己写的「来源证明」：属主不是 root、权限不是 0444、目录可写，各一次 → 读作没有 → 不派生。(c) 字段多一个、少一个、`kind` 不对、超过 8192 字节、时间窗已过，各一次 → 读作没有（v4：`not_before`、`expires_at` 不是当日 17:15、17:30 也算）。
21. **直接生产写入口（负例，v2 新增；v3 扩到五类拒绝）。** (a) `produce_adjust_factors` 的权息依赖为空 → 照旧抛 `snapshot_sha256`，没有任何行。(b) 直接调 `_store(..., produced=True)`，带形状合法的零事件 payload，但库里没有逐码裁决 → 拒（`zero_event_ruling_missing`），没有任何行。(c) 有裁决，但锁内最新的完整观察不是裁决绑定的那一条（之后又来了一次更新的完整观察，含另一会话并发提交的那种）→ 拒（`zero_event_ruling_stale`；v4 改按完整观察的 `id` 比）。(d) 同包有事件：覆盖范围内有一条未撤回的权息头 → 边界重核拒（`zero_event_active_head`）。(e) 非锚点依赖：依赖换成别的交易日的日线，或不是裁决里的参考版本行；窗口或交易日列表与裁决不符 → 拒（`zero_event_ruling_mismatch`）。(f) `register_version` 带标记 → 拒。(g) 用自己构造的对象调任何公开入口都拿不到「受信」（签名里没有这样的入参，静态断言）。(h) 直接走通用读取入口 `read_adjustment_factors`（缺省开关）读零事件行 → 得到缺口，不得到因子；只有 `_capture` 的调用得到因子。(i) 调用方不持观察锁、直接 `_store(..., produced=True)`，形状与裁决都合法 → 边界自己取锁、核对通过；在这个事务提交前，另一个会话对同一把锁 `pg_try_advisory_xact_lock` 得到假。(j) 依赖多带一条旧日线（正确锚点加额外依赖），或依赖不是锚点日同证照的最终麦蕊日线 → 拒（`zero_event_ruling_mismatch`）。(k) 坏跳过记录不撤回先前有效头（v4；ai.0 必改 2）：该码的一条事件因 `market` 字节损坏被跳过 → 自动路径下旧事件头仍是未撤回、没有新的完整观察、没有派生行，原因码 `zero_event_skipped_records`；包里有一条代码解不出的被跳过记录 → 整包不授权，所有旧事件头不动（`zero_event_skipped_unattributable`）。对照：人工 `--complete-sha256` 入口照旧，S1 用例断言不改。分层怎么调整，本条全部仍须通过。
22. **`source_key` 双向取代（v2 新增）。** 与测试点 8 同一轮：两个方向的取代之后，`_heads()` 都只返回一行、`_eligible()` 找得到、`freeze()` 的 `version_id` 是后一行；把零事件行克隆成别的 `source_key`（同一个 `data_date`）→ `freeze()` 为空（零事件版的 S1 用例）。
23. **跳过记录的归属与 C 守卫**（v2 新增；v3 改）。解码器逐条回报被跳过记录的代码（解不出记为无法归属）、类别、`market`、日期，category 2、5、11 各造一例；按码的计数只进批量回执（v4；ai.0 必改 3）；category 1 而 `market` 不是 0／1 的记录也计入该码，并命中条件 2；代码字节解不出 6 位数字的记为无法归属，此时整包不派生零事件（`zero_event_skipped_unattributable`）；条件 3 的三种情形（等于起点、窗口内、晚于锚点日）各一例命中，早于起点的不命中（白名单内合成类别且早于窗口的正例，测试里用只供测试的配置项）；未知类别、坏元数据（`market` 不是 0／1、日期解析不出）各一例命中；计数进批量回执，日志与回执的错误串里不出现代码。
24. **端到端数学对照（v2 新增）。** 虚构码、合成事件、逐日变化的收盘价：同一读者（`load_inputs`）下，零事件股票的 `f.close_qfq` 等于原价；有事件股票的 `f.close_qfq` 等于手算的 `raw(d)×A(d)/A(T)`。与外部真实序列的对照须另走授权（§9）。随 S2-C3 交付，依赖 S2-C2：读的是真实生产者写出的零事件行，不是直接插入的行（v4；Kimi 必改 6）。
25. **调度与降级**（v2 新增；S2-T）。开关关闭 → 没有回执，日报类别「功能或调度未做」；来源证明缺失或「来源未更新」→ 回执记原因，类别「证明缺失」；批处理中途失败 → 日报照常构建，缺口保留；截止时刻之后余下的码记 `derivation_outside_cutoff`。时序对照（v3 新增）：回执停在 `running`、没有终态 → 不用于归类，类别「功能或调度未做」；迟到回执（17:30 后才写完终态）→ 不参与当日归类；重试（同日两次尝试）→ 只认截止前已是终态的最新一次；「关闭开关」与「跑了但全被挡下」在日报上是两个类别。代码就绪（C 合入、T 未上线）与每天有来源（客户端）（T、S 上线并验收）用同一段数据各断言一次。
26. **无证与有证的分界、归类的时点**（v3 新增；ai.0 评审必改 2、4）。(a) 没有可信来源证明、包为空、日历缺一天 → 走 S1 原返回：返回 `None`，不抛 `window_calendar_incomplete`，没有任何行。(b) 有可信来源证明、日历缺一天 → 拒 `window_calendar_incomplete`。(c) 没有可信来源证明、`.BJ` 码直接调 `produce_owned_close` → 与 main 上相同的行为，不因为 S2 多出一条拒绝。(d) S1 的 18 个用例断言一行不改（§2.5）。(e) 一份已冻结的快照跨日回读，类别与冻结当天相同——截止后才写完的回执、旧一次尝试的回执都不改变它；被省略的码取的是同一份 owned 快照的 `omitted`。(f) 证照未绑定且当日无终态回执 → `adjust_licence_unbound`，不是 `adjust_not_run`。(g) 同 owner 换证：旧证照下跑出的批量回执里有该码的 `reference_bar_required`，新证照的报告不消费它，类别按新证照自己的根因。(h) 晚到重试：截止后才写完的终态不改变类别；截止前两次终态取 `finished_at` 最晚的一次。其中 (e)–(h) 随 S2-C3 交付、依赖 S2-C2（v4；Kimi 必改 6）；(f)–(h) 是 v4 新增（ai.0 必改 5）。

**RSI 的一处陷阱**：S1 夹具的收盘价是常数（`test_daily_adjustment_s1_pg.py:93-98`），全 1 因子下收盘序列平直，`dimensions.py:240-243` 按既有规则把 `f.rsi14` 置空。要断言 RSI 有值，另造逐日变化的收盘价，不改 S1 用例的夹具。

**既有用例的去留**：`git diff <base> -- <测试文件> | grep -E '^-def test_'` 必须为空；目标是 S1 的 18 个用例断言一行不改（§2.5），实现时以 `git diff` 为证。新用例写在文件末尾或新文件；新文件照 S1 的做法在 `tests/ci-groups.yaml` 登记。

## 8. 不做与边界

- 不放行未标记的空依赖；不改读者键与取代语义；`produce_adjust_factors()` 不改。
- 不改 `frozen_factors()` 的「只否决不回填」；不回填历史日报；只对新快照生效。
- 无证调用保持 S1 的原行为：空包、撤回、旧证明的截止，一项都不动（ai.0 评审必改 2）。
- 不放行正式重跑闸门里的零事件行（`formal_rerun_gate`、`_window_gaps`）；要放行另裁。
- 不把 `mairui_jnfh` 事件放进 horizon 版本层（沿 S1 方案 §10）。
- 与 G3 **无输入交集，但共享日报回归面**：不碰 `scalar()`、`financial_pit()`（`dimensions.py:264-301`、`:304-365`）与基本面文案；两者都要新快照才生效。它们共用 `load_inputs`、`collect` 与缺口模型，题⑥的改动落在同一个函数里，实施时要跑基本面日报的回归。
- 北交所保持 `adjust_factor_missing`，不补 1。
- 不为提高放行率放宽 C 守卫的三个条件；白名单只收有可核依据并经非作者复核的类别（§4.10），条件 3 挡下的不放宽（16:42 节）。
- 不改人工单码入口的完整替换证明（S1 已合入，只用例钉着）。它仍只查自哈希，记为已知问题：建议另裁「人工入口的撤回也改走来源证明」。
- 不另造来源证明的负证明：负结果只认 #936 生成器的 `source_not_updated` 与它留下的受保护观察（§3.5）；「没跑」与「写观察之前就失败」不细分，要分得改 #936 的生成器。
- **事件路径（S1）的时效不在本方案内改**：S1 的派生同样只比读取时刻。建议触发槽位里事件路径也要求当日来源证明（§4.7 依据 5 的同一个槽位）；是否这样定、人工入口要不要回溯，另裁；若裁定事件路径也用当日来源证明，§3.3 的先验后用同样适用。
- 不做快照内拒绝码（题⑥的 B）；不扩事件定义（扩缩股等类别）。
- 不申请外网、不引入 pytdx（16:45 节）；不承诺每日上线时间；不用 Windows 计划任务（20:20 节）；不给 ai.0 加 sudo、不改凭据目录权限（17:06 节）；本地密钥表默认不切换。8080 的同步等 `main@cd030cd8` 的 CI 绿（#935 已合入；20:20 节③）。
- 不调麦蕊、不改运行树、不清 HALT／STOP、不删数据、不重启服务；输出不含证券代码、价格、持仓金额、user_id、licence_id、令牌。

## 9. 未验证

1. **真实 gbbq 文件**：本文只在合成文件上跑过解码与纯函数。条数、类别分布与零事件划分已由 ai.0 在本机只出计数地核过并按 C 守卫重算过（`done/DAILY-ADJ-S2-ZEROEV-1210/bclass-count.md`）：那是历史包的投影，用的是公开主数据，不是现役用户的宇宙，也不能证明跳过类别对价格的影响。零事件股票在生产用户的宇宙里有多少，没有核。
2. **白名单**：保持为空。category 5 经 Kimi 复核不收（§4.10），其余类别没有出依据、也不追；所以选项 2 的放行数停在 0。
3. **客户端这条路**（裁定⑨的通道）：本机通达信客户端是不是每个交易日都在 17:15 前更新 gbbq、更新是否完整、ai.0 的回执生成器能不能稳定在 17:15 前把回执放到受保护挂载——都没有核。「没更新」的判据 v4 已照生成器的实现写定（§3.5），不再有待对齐项。包装器的 `--watch` 会话在 WSL 重启后要人工按同一命令恢复（runbook），这条运维路径没有实测。
4. **部署包还没有启用**：挂载与写入器的做法已由 #936 定下——既有回执卷加子目录、新建只读的原料卷、一次性无网络容器以 root 写出 0444 回执与归档（`deploy/runbooks/s2-tdx-client-local.md:15-20`）。但本版写成时 #936 还没有合入；worker 阶段在 17:50 MST 执行过一次、已按回滚恢复；定时入口没有启用。门控、ai.4 独验与一次 worker 重建都还没有做。
5. **17:15–17:30 窗口的实际余量**：日线终值几点入库、收盘批次几点完成、owned 快照几点构建、日批失败后会不会重建，都没有实测。派生本身的耗时见 §4.7，是秒级；瓶颈在收盘批次何时完成。
6. **每码成本**只在 5 个虚构码、30 个会话的窗口、本机临时库上测过（§4.7）；上百只、长窗口、生产主机的负载下未测。
7. **存储**只估了文本上限；jsonb 与压缩后的实际占用、W 在生产里的真实长度未测。批量回执与逐码裁决也进 `pipeline_runs` 的 JSONB：全池的回执查询与 JSONB 负载要量化（ai.0 评审）；实测必须加索引时另报 DECIDE。
8. **本地密钥表**（16:55 节）：Kimi 的只读调研已结单——**来源不可核**（`done/DAILY-ADJ-S2-ZEROEV-1210/keysrc.md`，2026-12-10 17:11 MST）；来源与许可证都没有落地，21:12 节裁定选 ①＋③：A 照常、默认不切换；另评估不依赖密钥表的事件来源（首选麦蕊，评估卡由 ai.7 出，Kimi 反证后报 DECIDE）。评估与那一裁落地之前，只读路径不改成「无表即拒」。
9. **报告分类**（题⑥的 D）会改动钉着 `missing_input_or_warmup` 文案的后端与前端用例，具体哪些没有逐个核。
10. **外部前复权的端到端对照**：本文只能用虚构码与合成事件做数学对照（测试点 24）；与外部真实序列的对照须另走授权，不在本方案内。
11. **跳过类别逐类的价格影响**：没有做。ai.0 的计数显示这份包里有一个类别表之外的类别（category 15）与两种非沪深市场，逐类出依据时要一并看。
12. **`_store` 在 `features` 层直接查 `pipeline_runs`** 是否与既有的分层静态门禁相容：没有核。依赖方向已核清（§2.8）。**不相容时的处置不是回退**：守卫必须落在唯一写入汇点上并 fail closed，做不到就停止写入、报 DECIDE（§3.6 第 4 条）；分层怎么调，测试点 21 都要全部通过。
13. **读者六处的改法**只在读码层面推演，没有在一次性库上实跑（本单只写方案）。
14. **负结果只认得出「来源未更新」**：「没跑」与「跑了但在写观察之前失败」S2 分不出，日报同归「证明缺失」、不细分（§3.5）。要让日报把这两种分开，得让 #936 的生成器为那几个出口也写受保护的当日状态。
15. **§3.6 的取锁与并发用例**（测试点 21(i)、(c) 的并发版）与**先验后用**（测试点 21(k)）只在读码层面推演：观察锁在同一事务里重复取不报错、另一会话此时 `pg_try_advisory_xact_lock` 得到假，都还没有在一次性库上实跑。

## 10. 交付范围、顺序与门禁

1. **九题已裁定**（orch/tmux-direction@2c494aa5，16:30 节）：「①2 ②A ③A ④A ⑤C ⑥D ⑦D ⑧2 ⑨R1」；其后 16:38 节定了题①的守卫口径 C、16:42 节定了白名单只追 category 5、16:45 节把题⑨的通道改为本机客户端旁证、定了不引入 pytdx，16:55 节定了密钥表的做法（默认不切换），17:06 节定了每日回执的部署走既有受控维护入口，20:20 节定了定时改 WSL 用户级（落地照 #936@53c957a3 的实测），21:12 节裁定了密钥表的去向（A 照常；S2-T 另评估不依赖密钥表的事件来源）。改裁回到编排者。
2. **合入 #932 的条件**（16:30、16:42 节）：Kimi 的反证与 ai.0 的评审都通过，组长就合入，接着做 S2-C1、C2、C3、S2-T。选项 2 的放行数先按 0 如实报，不因此阻断合入。
3. **交付顺序**（裁定）与工作包（实现人照 ROLES，ai.4 为主；评审交 ai.0）：

| 次序 | 包 | 内容 | 合入后的可见变化 |
|---|---|---|---|
| ① | **S2-C1 读者与写入守卫** | 读者六处、判据函数、`_store` 写入守卫（取观察锁、最新完整观察与逐码裁决的核对、边界重核）、读取边界；测试点 2、3、14、15、21 的拒绝用例、22 的读者一半 | 无：库里还没有零事件行 |
| ① | **S2-C2 零事件生产者** | 解码器回报被跳过的记录、C 守卫与白名单配置、来源证明读口、逐码裁决、专用生产者、原因码、批量入口与批量回执；测试点 1、4–13、19、20、21 的正例与 (i)–(k)、22 的双向取代、23、26(a)–(d)、17 的批量入口部分 | 无：不带来源证明时结果与今天相同 |
| ① | **S2-C3 报告分类与可观测性** | §5.6；测试点 16、18、24、26(e)–(h)（依赖 S2-C2 的生产者与批量回执） | 有：四项的缺口文案从「缺少输入数据」变成「功能或调度未做」 |
| ② | **S2-T 每日触发闭环** | 触发槽位（S1 与 S2 共用）、降级、开闸前的实测，以及两项硬门——本地密钥表的可配置只读路径（默认不切换；A 做，B 关闭，C 结单为来源不可核；21:12 节：另评估不依赖密钥表的事件来源，首选麦蕊）、S1 的单码 CLI 以独立命令名登记进 `COMMANDS`；测试点 25 | 有：有事件股票（S1）的四项开始每天有值；零事件股票在每日回执到位前显示「证明缺失」。**回执生成器上线并验收前，对外仍只报「代码就绪」** |
| ③ | **S2-S 每日回执** | #936 的部署包：生成器＋WSL 用户级定时（默认禁用），每个交易日在 17:15 前把来源证明回执放到受保护挂载（§3.5、§5.5、题⑨）。**不需要用户批外网** | 上线并通过验收之后，零事件股票的四项才有值；日报写「每天有来源（客户端）」，不写成官方证明 |

   三个代码包**分别开 PR**，可独立回退；**先后是 C1 → C2 → C3**（v4 改；Kimi 必改 6：三包有真实依赖，见下）。v1 的两包分法（S2-a、S2-b）并入上表。

**三包的先后与依赖**（v4 改；Kimi 必改 6。v3 写「三包之间没有先后、各自自洽」，不成立）：v2 把需要生产者的正例与双向取代分给了 C1，而生产者在 C2；v3 把它们挪到 C2 是对的，但没有据此写出先后。实际是这样的：

- C1 只放不需要生产者的用例：读者侧用例用**直接插入的行**（沿 S1 用例 `clone()` 的写法，`test_daily_adjustment_s1_pg.py:301-307`），写入守卫只测拒绝。C1 合入后，库里仍然写不出零事件行——因为生产者在 C2。
- **C2 依赖 C1**：需要生产者的正例、双向取代、逐码裁决、边界取锁与并发、先验后用、批量入口与回执，全在 C2，与代码同一个 PR；它们要经专用生产者写行、再由读者冻结，读者六处与 `_store` 守卫都在 C1——离开 C1 跑不起来，所以 C1 先合。
- **C3 依赖 C2**：测试点 24 要由零事件股票经真实生产者得到 `load_inputs` 的 qfq 对照；测试点 18、26(e)–(h) 的批量原因用真实批量入口跑出的回执，造不出的终态（迟到、停在 `running`）用直接插入的回执行，逐例注明。26(e) 从 C2 移到 C3——它验的是报告分类跨日稳定，分类实现在 C3；24 留在 C3，写明依赖 C2。
- S2-T 只留实际调度与降级的用例（测试点 25）。
- 三包分别开 PR、分别回退不变（16:30 节）。调换先后属于改裁定的交付顺序，单列「需编排者重看」（§11.5）。

4. **完成定义**：「代码就绪」＝ S2-C1–C3 合入、CI 全绿、同步 8080。「每天有来源（客户端）」＝ 代码就绪 ＋ S2-T、S2-S 落地 ＋ 第 5 条的验收通过；它不是官方证明。S2 这件事只在「每天有来源（客户端）」达成时报收尾；此前一律报「代码就绪」，**不承诺每日上线时间**。
5. **验收**（「每天有来源（客户端）」这一级；非作者只读验收，ROLES：ai.2）。连续 5 个交易日（天数由组长定），每个交易日、每个有活跃证照的用户：
   - 三样证据（§1）都可核：当日的来源证明回执是受保护挂载上的文件，不是库内行——库里核的是它的摘要，写在完整观察回执与逐码裁决的 `stats` 里；由它授权的完整观察回执、17:30 前写成终态的批量回执在库内；
   - 通过守卫的零事件股票在新快照上四项有值、因子全 1、`f.close_qfq` 等于原价（平直收盘序列的 RSI 另算，见 §7）——前提是白名单里已经有经复核的类别，否则这一天验收的是「缺口与类别如实」，不是「有值」；
   - 北交所仍是缺口；有事件股票的因子与前一交易日逐值相同（没有新事件时）；
   - 没有冻上的股票，四项的缺口都落在五类之一，没有笼统的 `missing_input_or_warmup`；
   - 降级演练各一次（可在非生产环境）：去掉来源证明 → 「证明缺失」；当日文件不更新 → 「来源未更新」——这一例要用「修改时间是当日、与上一交易日同摘要、17:14 之后跑」来造；文件停在旧日修改时间、当天没被碰过时，现行 #936 不写当日观察，同归「证明缺失」而不带「来源未更新」（要把它也细分成「来源未更新」，属 #936 的扩展项）；关掉触发 → 「功能或调度未做」；
   - 开闸前的一次性库实测：N 取到上百只、窗口取到生产的真实长度（测试码规则只允许 5 个虚构码，N 上百的实测要先裁定测试码规则）。

   生产联通、真实计数与客户端更新的稳定性可以各走独立的验收，不必等这一条。
6. ai.0 非作者评审实现时，先核五样：§3.4 真值表每一行都有对应用例；测试点 7 的五个子情形齐；测试点 19–23、26 的负例齐，其中 19(e)–(h) 走生成器的真实输出链；`git diff … | grep '^-def test_'` 为空，且 S1 的 18 个用例断言未改；无证调用与有证调用的分界（测试点 26）。
7. CI：主 CI 与范围安全检查全绿；组长按 DIRECTION 13:58 节合入。
8. 同步 8080（ai.0）：S2-C 无迁移、无补算；worker 的那次重建属于 #936 的部署（S2-S），走 17:06 节的受控维护入口，只重建 worker。
9. 任何一步与本文口径冲突，或实现时发现 §2.3 六处之外还有「至少一条权息依赖」的假设 → 报 DECIDE，不自行改。

**回滚**：没有迁移、没有新表新列。回退 S2-C 的代码后，已写入的零事件行留在表里无害——旧读者在 `_check_materials` 抛错，`freeze()` 计数后跳过，这些股票回到缺口。S2 存量期间冻进快照的零事件证明，回退后被旧读者否决（`frozen_factors()` 返回空），四项变回空值，不会出错的数。回退 S2-C3 后缺口文案回到 `missing_input_or_warmup`。关掉触发槽位的开关即停止派生，已派生的行留在库里，同样无害。不需要删数据。回退 #936 的部署包按它的 runbook：移走 `enabled`、注释 crontab 行或停掉 `--watch` 会话，再按原三层只重建 worker；历史回执与归档保留。

## 11. 反证处置与版本差异

§11.1、§11.2、§11.3 记的是 v2 怎么处置反证的；其中被 v3 改掉的写法（跳过记录的守卫、来源证明的形状、pytdx 的处置等）以 §11.4 为准，被 v4 改掉的以 §11.5 为准。§11.1 第 4 行的 `acquired_at`、`published_at` 是 v2 的字段名，不代表 v3 起的接口——现行十二键见 §3.5。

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
7. **v2 新查出的两处事实**（v3 补记；Kimi 指出这一节漏列）：pytdx 不在依赖清单（§2.11）；仓内没有调度调用 S1 的入口、触发槽位同时服务 S1（§2.10、题⑦）。

### 11.4 v2 → v3 差异

**按 DIRECTION 的五节裁定改的**（派单 `pane/DAILY-ADJ-S2-V3-1210.md` 与七张追加单及 16:31 MST 的一条追加消息）：

1. **九题已裁定**（16:30 节）：状态由「待裁定」改为「已裁定」，写上选项串；全文清掉「待裁定」，「取决于裁定几」改为「按裁定几」；各题的「选别的改哪里」改名「若改裁，改哪里」，留作对照。
2. **题①的守卫口径定为 C**（16:38 节）：逐条判断跳过记录，三个条件命中任一即挡；v2 的「该码有任何跳过记录即拒」作废。白名单做成可配置项、默认空、单列 §4.10；只追 category 5，其余 14 类不追（16:42 节）；category 5 的依据经 Kimi 复核不成立，判不收，白名单保持为空（16:50 结单）。S2 的主体不等白名单；选项 2 的放行数按 0 如实报，方案不抄录计数（§4.10 只写了 16:40 追加单点名要写的那一组敏感度数字）。
3. **题⑨的通道改为本机客户端旁证**（16:45 节）：不申请外网，取数代理归档；来源是本机通达信客户端每天更新的 gbbq；回执由 ai.0 的工具每交易日 17:15 前自动生成；没更新就留缺口、原因「来源未更新」；强度标「客户端旁证级」，日报只写「每天有来源（客户端）」。选项仍是裁定⑨R1。
4. **不引入 pytdx**（16:45 节定方向，16:55 节定做法）：本地密钥表只做成可配置的只读路径加 fail closed 的错误码，默认不切换，main 上 S1 现有链路保持原样；来源确认、样本输出逐条一致之前不许改成「无表即拒」。A 与 C 并行，B（tdxdata 0.2.15）不可引入。v2 的「固定版本写进依赖清单」作废。S1 的单码 CLI 登记进 `COMMANDS`、S1 与 S2 共用触发槽位不变，同为 S2-T 的硬门。
5. **交付顺序**（16:30 节）：S2-C1、S2-C2、S2-C3 分别开 PR → S2-T → S2-S（S2-S 不再等外网批准，16:45 节）。合入条件：Kimi 的反证与 ai.0 的评审都通过，组长就合；放行数为 0 不阻断。

**并入 ai.0 评审的四项必改**（`done/DAILY-ADJ-S2-ZEROEV-1210/review-v2.md`；组长指示一次改完）：

| # | 必改 | v3 怎么改的 | 落在哪 |
|---|---|---|---|
| 1 | 把逐码裁决绑定到写路径，零事件只在日报消费 | 新增「逐码裁决先于写入」：生产者在派生事务里、调 `_store` 之前写下绑定全部材料的裁决；`_store` 守卫在同一把锁内读最新裁决并逐项比对，再在边界上重核空集合。信任的取得收口：读口不接受调用方传入的路径或对象，`register_rights` 的签名不变。读取边界：`_read` 与 `read_adjustment_factors` 的开关都缺省关闭，只有日报的 `_capture` 打开。契约补 `horizon-inputs-base.md:225` 的零事件例外与 P4 的日报专用范围。补五类拒绝用例 | §3.5、§3.6、§5.1、§5.2、§5.3、§6、测试点 21 |
| 2 | 保住 S1 无证空包的原行为 | 严格日历与 `.BJ` 规则只放在进入可信 S2 分支之后；无证调用照 S1 原样返回 `None`，`_window` 与函数开头都不动。补「无可信证＋缺日历仍走 S1 原返回」与「有可信证＋缺日历才拒」的对照；18 个 S1 断言全保留 | §3.3、§5.2、§8、测试点 26 |
| 3 | 整理九题的可选集合与安全底线 | 题①去掉可放 B 的两个选项；题⑧把「可信来源不可省」列为底线，选项只关乎要不要留观察回执；题⑨分清读口、裁定的通道、归档的取数代理、不做的 R2、不等价的 P、不启用的 N；写明「当日更新」的证据标准。「八题」改为「九题」；题⑥的 A 改为共同基线；题⑦的 C 标明不成立 | §3.5、§4.1、§4.6、§4.7、§4.8、§4.9 |
| 4 | 明确批量回执的时序与日报归类的时点 | 派生只核本次已领取的任务、收盘终值、独立证据；终态回执用于验收与归类，不是派生的前置（§1 的循环已解）。归类限定同用户、同日、报告截止前已是终态；迟到与旧一次尝试的回执不参与。`omitted` 只取同一次选定的 owned 快照。补缺终态、迟到回执、重试、关闭开关的对照 | §1、§5.5、§5.6、测试点 18、25、26 |

**并入 Kimi 复核的四项必改**（`done/DAILY-ADJ-S2-ZEROEV-1210/redteam-v2.md`，七条阻断 5 解决／2 部分）：

| # | 必改 | v3 怎么改的 | 落在哪 |
|---|---|---|---|
| 1 | §9 的回退会拿掉 `_store` 的回执核验 | 回退删掉：无论分层怎么落，唯一写入汇点必须 fail closed 地核裁决与回执，做不到就停止写入、报 DECIDE；分层调整后测试点 21 全部仍须通过 | §3.6、§9 第 12 项 |
| 2 | 专用生产者放错了模块 | 生产者与来源证明读口移到 `ingest`；`features` 里的 `_store` 只查表对象，步骤名与 `scope_key` 的算法放到两边都能引的小模块 | §2.8、§3.6、§5.2、§5.3 |
| 3 | 日报根因映射不准 | 「按设计保留」只留北交所、撤回当天、宇宙外，另加证照未绑定；缺最终日线、日历不全、板块映射缺失归「没有行情（数据未齐）」，各给一个缺口串。五类框架不变 | §4.6、§5.6、测试点 18 |
| 4 | 三个代码包的测试与实现顺序不闭合 | C1 只放不需要生产者的用例；需要生产者的正例、双向取代、批量入口的测试随 C2；S2-T 只留调度与降级。三包各自自洽，先后不变 | §10 |

**两处事实改正**（ai.0 抽核第 10 处与范围判断）：题①依据里「窗口外事件不进乘积」的引句改正（排除早于 `start` 的是 `_window` 的选择，`horizon_adjust_daily.py:45`；`gbbq.py:262`、`:276` 只设上限）；§2.8 的「不能反向 import ingest」改为准确的依赖方向（`horizon_adjust_factors.py:21` 已 import 纯解码模块；不能做的是反向 import `horizon_adjust_inputs`，`horizon_adjust_inputs.py:14` 依赖 factor 模块）。

**v1 → v2 差异补记**（Kimi 指出 §11.3 漏列）：v2 另查出 pytdx 不在依赖清单（§2.11）、仓内没有调度调用 S1 的入口（§2.10、题⑦）。

**需编排者重看**：没有。四项必改、守卫 C、题⑨的通道改写、不引入 pytdx 与密钥表的做法都出自裁定，没有改动已裁定选项的口径；三包的自洽分配也没有调换裁定的先后。以下五处请知悉：

- 题①的非裁定选项被替换（旧选项 1、3 删除，只留「只放行 A」与裁定项 2）；裁定项 2 的口径未变。
- 题⑧的非裁定选项 1 改为「只认来源证明、不留观察回执」；裁定项 2 未变。
- 「当日文件没更新」在 §3.5 取了严的一头（修改时间不是当日，或内容与上一交易日相同都算没更新）。16:45 节的原话是「当日文件没更新或比对异常」；若只要修改时间是当日就算更新，改 §3.5 的核对与测试点 19(e)。
- 题⑨的选项名仍是 R1，含义按 16:45 节是「本机客户端＋ai.0 的每日回执」；表里把旧的取数代理单列为「归档」。
- 白名单为空，选项 2 的放行数为 0（ai.0 的重算；category 5 经复核不收）。方案按「主体不等白名单」写：读者、写入守卫、生产者、报告分类照做，零事件股票暂时都留缺口，日报说得出类别。

### 11.5 v3 → v4 差异

**并入的两份评审**（`done/DAILY-ADJ-S2-ZEROEV-1210/review-v3.md`，ai.0，需改 5 项；`…/redteam-v3.md`，Kimi，必改 7 项。前五项同题，按更严的一方改，合并成一行；派单 `pane/DAILY-ADJ-S2-V4-1210.md`，20:52 MST）：

| 必改（ai.0／Kimi） | v4 怎么改的 | 落在哪（节／测试点） |
|---|---|---|
| 1／1 并入 17:06、20:20 的运维裁定 | 部署改动与回滚先入 Git（16:55）；worker 重建走既有受控维护入口——范围写死、只做一次、不加 sudo、用完撤回、失败回滚（17:06）；定时不走 Windows 计划任务，由 WSL 用户级定时调同一脚本，默认禁用；本机实测后定为用户 crontab 模板默认注释、cron 不运行时在独立 tmux 会话跑 `--watch`（#936@53c957a3）；与 S2-T 的 17:15 槽位分开；8080 同步改等 `main@cd030cd8` 绿 | §2.10、§4.9、§5.5、§8、§9 第 3–4 项、§10 第 1、8 条 |
| 2／2 唯一写入边界锁住同一次观察、有效裁决与唯一锚点依赖 | `_store` 的守卫自己取 owner／来源／K 的观察锁；锁内取最新完整观察，按 `id` 等于裁决绑定的那一条比（之后有更新的观察即拒）；依赖收紧为恰好一条锚点日、同证照的最终麦蕊日线，裁决的参考版本行 id 必须就是它；重核证照、K、截止。自动完整替换先验后用：P3 与该码的条件 2 先过才授权，不授权就不以遗漏撤回；人工 S1 入口不变 | §3.3、§3.6 第 3–4 条、§3.7、§5.2、§5.4；测试点 21(c)、(i)–(k) |
| 3／3 C 守卫、解码输出与契约同口径 | `skipped` 定为逐条明细，决策只用明细，按码计数只作可观测性，未知 fail closed；契约句从「该码有被跳过的记录即拒」改成 C 守卫三条件；代码可归属而 `market`／日期不合法只拒该码，代码解不出才挡整包 | §3.3 的 P3 与第 5 条、§4.1、§5.2、§6（`multi-source-ingest.md:174`）；测试点 4、23 |
| 4／4 接上生成器的「来源未更新」，分清生成与消费时间窗 | 负结果只认受保护目录里当日的正式回执与观察，四行映射表写明优先级；`source_not_updated`＝没有正式回执、有当日观察、按生成器判据算没更新；其余归 `_missing`，`_mismatch`／`_stale` 各有定义；生成截止 17:15、消费窗 17:15–17:30；生产者解码的是归档的 `<日>.gbbq`；「三样证据各有库内记录」改正 | §2.10、§3.3 第 3 条、§3.4、§3.5、§4.9、§5.3、§5.4、§10 第 5 条；测试点 14、19(e)–(h)、20(c) |
| 5／5 日报先认明确根因，证照相关原因同证照 | `adjust_licence_unbound`、`adjust_held` 移到兜底之前，`adjust_not_run` 只接其余；固定本次报告选定的 owned 快照、它的 `omitted` 与报告截止；批量回执的逐码结果记该码所用的证照，逐码原因只认同证照的，汇总段（与证照无关）只按用户对；多次尝试取截止前 `finished_at` 最晚的终态 | §4.6、§5.5、§5.6；测试点 18、26(f)–(h) |
| —／6 三包有真实依赖，不能写「没有先后」 | 删「三包之间没有先后」；定为 C1 → C2 → C3；26(e) 移到 C3，24 留 C3 并声明依赖 C2，18 的各例写明夹具来源；三包仍分别开 PR、分别回退 | §10 第 3 条；测试点 18、24、26(e) |
| —／7 测试点内部矛盾与旧字段口径 | 测试点 6 拆成三处（CLI 拒、无证直接调用同 main、可信 S2 分支才拒）；测试点 14 按 §3.4 的现行字段重写；§11 的引言注明旧字段不代表现行接口 | §7 测试点 6、14；§11 引言 |

**顺手改的三处文字**（ai.0 的两条非阻塞项、Kimi 的边界核对）：S1 的单码 CLI 以独立命令名登记 `COMMANDS`，与批量的 `daily-adjustment` 分开，原模块调用保留（§5.5）；证明强度随 payload 进版本行，冻结证明现有五键不加字段（§3.4）；密钥表来源的调研结单为「来源不可核」，21:12 节据此裁定选 ①＋③（A 照常、默认不切换；S2-T 另评估不依赖密钥表的事件来源），§2.11、§5.5、§9 第 8 项、§10 据此改写。

**九题裁定的选项与语义没有动**：①2 ②A ③A ④A ⑤C ⑥D ⑦D ⑧2 ⑨R1；白名单默认空、category 5 不收、放行数按 0。16:38、16:42、16:45、16:55、17:06、20:20、21:12 节都没有重议。

**需编排者重看**：没有。以下四处请知悉：

- v3 留的「当日文件没更新取严的一头、请组长与生成器对齐」已对齐：就按生成器的判据（§3.5）。
- 新增的设计只有两处收紧：写入边界自己取锁（§3.6），自动完整替换先验后用（§3.3）。两处都只收紧、不放宽；后者若裁定事件路径也用当日来源证明，同样适用（§8）。
- 「没跑」与「跑了但在写观察之前失败」S2 不细分，日报同归「证明缺失」；要细分得改 #936 的生成器（§9 第 14 项）。
- 21:12 节的 ③ 还在走，事件来源没有改：评估卡（ai.7，`done/DAILY-ADJ-S2-T-MAIRUI-1210/card.md`）与 Kimi 的反证（同目录 `redteam.md`，必改 6 项，选 A 只能有条件成立）已出，DECIDE 待裁。Kimi 反证的第 1 项与本条一致：A 一旦入选，#932 要再出一稿——把来源抽象、麦蕊的 payload 与回执、空事件证明、C3 的原因码和测试写清，C2 直接实现麦蕊生产者，TDX 解码不进新的生产链；本方案里「解码 gbbq 取事件」的部分（§3.3 的 P1–P3 与 C 守卫的输入、§5.2 的解码器改动、题⑨里 gbbq 的角色）随之修订。在那之前本方案按九题裁定与 16:45 节不变。主线顺序照 21:12 节：#932 先出 v4。
