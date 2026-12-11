# DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3｜S2 麦蕊双证源分段实施补篇（下篇：C3 分类＋测试矩阵＋待真调常数）｜v3.2

- 抬头：v3.2｜主笔：`ai.4`（在 ai.7 的 v2 上修订）｜待非作者复审：`ai.0`（实证）、`ai.2`（Kimi）
- v3.2（2026-12-11，`ai.1` 按 `ai.2` 对 C3 初版 `4982f732` 的必改 1）：§1.2 顺位 7 补入 C2 产出的 10 个证明类拒因；其余条款未改。
- 配套上篇与基线：见 [`DAILY-ADJ-S2-MAIRUI-ADDENDUM.md`](./DAILY-ADJ-S2-MAIRUI-ADDENDUM.md)，基线 `origin/main@42622b5f`＋`#939@18718422`。沿用上篇的单用户许可、假桩和虚构码限制。

---

## 1. `S2-C3` 增量契约：历史分类证照锚定、0–8 唯一冲突顺位与拒产／拒冻分流

### 1.1 不改快照形状下的历史分类证照与截点唯一锚定（闭合跨日换证回读漂移）

1. **快照的实际选证与候选集**：`prepare_owned_snapshot` 用一次 `active_licence_id(conn,owner,now)` 的结果构建快照和调用 `freeze`（现役 `daily_snapshot.py:302,365–373`），保存该实际 UUID 或显式 null。`eval_cutoff=report_bar_cutoff(day,now)` 与这次 freeze 相同。以一次查询计算本次代码池内该证照的合格派生头 ID（上篇 §3.3，含可供 freeze 的历史覆盖行），把该集合传给 `freeze/_eligible`；冻结及同快照回读均以该集合为上限。C3 的同日派生存在性仅看集合中已选择的行是否为同 owner、code、证照、锚点日，不重查其后才出现的候选。
2. **元数据落库**：新 owned 快照将 `{schema:"s2.mairui.report.v1",trade_date,licence_id,eval_cutoff,eligible_version_ids,batch_receipt_id}` 写入已有不可变列 `data_snapshots.known_events`，随快照行原子落库。候选 ID 为升序去重的 UUID 串；null 证照时候选集为空。`batch_receipt_id` 为同次构建按本节第 4 项选中的唯一终态（无则 null），与候选集合用同一次查询确定；回读仅检索该 ID。使用既有 `manifest_hash(items)` 计算 hash，不改 items 六键、五键冻证及 `data_snapshots.licence_id=NULL`。新版快照 ID 的 UUID5 种子在原种子后追加 `horizon_hash_v1(known_events)`，相同内容与上下文重跑仍同 ID，变更证照或候选不复用旧上下文。读回核 owner、日、items hash 与上下文对应 ID。离线快照、旧 ID 和其他用途沿既有入口。
3. **旧快照回退与现役证照**：有已冻五键的旧快照，仅从匹配快照 owner、码、锚点、版本 hash 的旧冻证行恢复历史证照。无可信记录时，用同次旧快照 `omitted` 等可证根因；证照相关回执不采信，证照未知时其余归 `adjust_not_run`。旧快照不猜测曾经处于 active 的证照；无法回读原冻证仍按既有冻证否决路径。无任何快照时用当前 `active_licence_id` 及 `report_bar_cutoff(day,now)` 做当次判断。`frozen_factors` 一律用现役证照，撤证/换证立即否决旧冻证。历史分类元数据只用于缺口，不能赋予读取旧证数据权限。下文 `eval_licence` 指新快照元数据中的 `licence_id`、旧快照按本项恢复的证照，或无快照时当前 `active_licence_id`。
4. **合法终态及证照匹配**（§1.1 第 2 项取值时使用）：
   - 筛 `kind="daily_batch"/step="daily_adjustment.batch"/run_date=day`、同 owner、终态 `ok/partial/failed`、`finished_at IS NOT NULL AND finished_at <= eval_cutoff`，按 `finished_at DESC,started_at DESC,id DESC` 取唯一一条。`running`、截点后完成或构建时未可见的回执不会进入已建快照。
   - 进程级全局失败按批消费；证照相关批级阻断以及逐码原因只接本次选中证照 UUID 等于回执所记 licence_id 的记录，不使用早一轮替代。否则进入下一判别项，最终兜底为 `adjust_not_run`。

### 1.2 0–8 唯一冲突顺位与八缺口串映射表（从上到下取首项命中）

| 顺位 | 精确命中条件（显式消解 `.BJ` 缺行情、已冻后换证、先有派生行后有拒产回执等交叉冲突） | 日报输出（五类八串） |
|---:|---|---|
| **0** | 快照 `raw` 含 `report_adjustment` 且 `frozen_factors()` 返回非空因子（`f.close_qfq` 有值）→ **无复权缺口**（若仅 `f.rsi14` 因预热或平直序列为空，照旧返 `missing_input_or_warmup`）。若存在与冻证 ID、hash、快照 owner、码及锚点吻合的原行，但 `frozen_factors()` 返回空：现役证照不同归 **`adjust_licence_unbound`**，同证且原行为合格候选归 **`adjust_reader_refused`**。无可核原行则续判 | 无缺口 ／ `adjust_licence_unbound` ／ `adjust_reader_refused` |
| **1a** | 同次快照的 `omitted` 为 `owned_snapshot_licence_unbound`，或有可信构建上下文且 `licence_id=null`（无快照时为当前无活跃证照）。旧快照缺上下文是未知，走 §1.1 第 3 项。 | `adjust_licence_unbound`（按设计保留） |
| **1b** | **`code.endswith(".BJ")`**（必留缺口①：**优先于缺日线／未跑**，即使同时在 `omitted` 缺行情也稳定归此项）；或无快照／不在快照 `instruments`∪`omitted` 且不在当日 `daily_universe` 内 | `adjust_held`（按设计保留） |
| **2** | `selected_snapshot` 的 `omitted` 记 `security_board_missing`（优先于无日线数据库兜底） | `adjust_board_missing`（没有行情） |
| **3** | `selected_snapshot` 的 `omitted` 记 `daily_bars_missing`／`not_final`／`after_asof`；或既不在 `instruments` 也不在 `omitted`（或无快照）且库内无 `eval_licence` 截至 `eval_cutoff` 的当日最终 `d/n`（缺口②） | `adjust_no_bars`（没有行情） |
| **4** | 同次候选集含同 owner、同证、同码、`kind="adjust_factor"`、`data_date=day` 的合格行，快照却无 `report_adjustment`。优先于同日稍晚重试拒产；物理提交迟到、无发布证据或后续快照才见到的版本不参与。无快照时才走上篇共用资格查询。 | **`adjust_reader_refused`（读者拒冻）** |
| **5** | 同 `eval_licence` 最新合法终态回执记 `zero_event_after_retraction`（撤回写入所在北京交易日禁转） | `adjust_held`（按设计保留） |
| **6** | 同 `eval_licence` 回执记 `reference_bar_required`、`mairui_hfq_bars_incomplete`、`mairui_hfq_licence_conflict`、`mairui_upstream_timeout_db` → **`adjust_no_bars`**（缺口②⑥）；记 `window_calendar_incomplete`、`reference_calendar_missing` → **`adjust_calendar_incomplete`** | `adjust_no_bars` ／ `adjust_calendar_incomplete`（没有行情） |
| **7** | 同 `eval_licence` 回执（含同证批级阻断）记 `mairui_jnfh_missing`、`mairui_jnfh_malformed`、`mairui_jnfh_unimplemented_in_window`、`mairui_jnfh_coverage_short`（缺口④）、`mairui_single_day_window_refused`、`mairui_reconcile_mismatch`（缺口③⑤）、`mairui_hfq_malformed`、`mairui_upstream_timeout_jnfh`、`mairui_egress_busy`、`mairui_rate_or_pause_denied`、`halt_present`（缺口⑥）、`event_head_conflict`；以及 C2 产出的其余证明类拒因 `reference_head_conflict`、`snapshot_out_of_order`、`zero_event_observation_receipt_mismatch`、`zero_event_db_receipt_mismatch`、`zero_event_ruling_missing`、`zero_event_ruling_stale`、`zero_event_ruling_mismatch`、`unverified_jnfh_dependency`，和按 `event_head_conflict`／`mairui_egress_busy` 同类口径归此的 `zero_event_active_head`、`mairui_hfq_material_busy`（均不得兜底为 `adjust_not_run`） | `adjust_proof_missing`（证明缺失） |
| **8** | 其余：开关关闭、无匹配 `eval_licence` 且 `<= eval_cutoff` 的终态回执、回执记 `derivation_outside_cutoff`、`cap_overflow_deferred` 或全局 `daily_adjustment_batch_failed` | `adjust_not_run`（功能或调度未做） |

---

## 2. 原方案 `§7` 迁移对照与 `S2-C1 → C2 → C3` 20 条编码测试清单

### 2.1 原 `DAILY-ADJ-S2-PLAN.md §7`（1–26）迁移映射表

| 原 `§7` 测试点 | 处置 | 对应新测试点与说明 |
|---|---|---|
| `1, 2, 3, 5, 12` 零事件行形状、真值表、跨日新观察、锚点缺日线 | **迁移扩双源** | `C1-T2`、`C2-T2`（锚点唯一依赖、逐日全 `"1"`、跨日新包新行保留）。 |
| `4(a–b)` 无事件与窗内有事件；`4(c), 23` TDX 白名单与跳过收集器 | **前半迁移／后半撤销** | `4(a–b)` 迁入 `C2-T1..T3`；`4(c)` 与 `23` 属 TDX 跳过帧死路径，**撤销不进新生产链**。 |
| `6, 7` 截点前后可见性、上午零事件下午新事件头拦截 | **保留并扩麦蕊** | `C1-T4`（截点内出现同源未撤回 `ex_rights` 头即拒冻；截点后晚到事件不影响已冻快照）。 |
| `8, 11, 22` 同逻辑头 `"cumulative"` 双向取代与撤回当日禁转／次日转 | **保留并扩麦蕊** | `C2-T4`（显式拆开「无撤回同日双向取代」与「按撤回写入北京交易日禁转、次日转」）。 |
| `9, 10, 14, 15` 事件头分叉、北交所拒、消费时窗、正式重跑闸门不变 | **保留并扩麦蕊** | `C1-T2..T4`、`C2-T1`、`C3-T1`（`formal_rerun_gate` 对双源零事件行仍返缺口）。 |
| `13` 派生拒后事务一观察与撤回仍持久可重读、两事务可见性 | **保留并扩麦蕊** | `C2-T4`、`C2-T9`（事务二拒产或越截点回滚后，事务一已提交的回执／观察／撤回仍在库可读）。 |
| `16` 审计日志只记计数，不出证券代码、用户／证照 ID 与 payload | **原样保留** | `C2-T6`、`C3-T1`（生产与 `freeze()` 日志静态／捕获断言零敏感标识）。 |
| `17` 批量入口逐码独立事务隔离 | **迁移至麦蕊批量** | `C2-T6`（第 2 只注入失败不影响第 1、3 只落库与回执统计；请求预算与标的 CAP 分开）。 |
| `18` 八缺口串与平直序列 RSI | **保留并扩麦蕊根因** | `C3-T1`、`C3-T4`、`C3-T5`。 |
| `19, 20` TDX 客户端受保护文件回执输出链与伪自哈希 | **撤销（主链改麦蕊）** | TDX 客户端回执已降为可选旁证不解码；麦蕊回执验签与时效负例改由 `C1-T5`、`C2-T1/T5` 覆盖。 |
| `21(a–j)` `_store` 写守卫、并发观察锁、唯一锚点依赖；`21(k)` TDX 坏跳过帧 | **`21(a–j)` 升级保留／`21(k)` 迁麦蕊** | `C1-T5` 升级加入 `40P01` 反序负控与固定锁序正控；坏包／越下界不误撤回旧头迁入 `C2-T1/T4`。 |
| `24, 25` 端到端数学对照、调度与降级 | **保留并扩三探针** | `C3-T4`、`C2-T7..T9`（S2-T 实调度开关与降级延续原 `25`）。 |
| `26(a–d)` S1 无证空包与 18 用例零改动；`26(e–h)` 归类时点与换证 | **`26(a–d)` 原样保留／`26(e–h)` 升级** | `C1-T6` 钉死 S1 18 条零改动与 `26(a–d)`；`26(e–h)` 升级入 `C3-T2`、`C3-T3`（补换证后跨日回读同一 D1 快照）。 |

### 2.2 `S2-C1 → S2-C2 → S2-C3` 20 条编码测试表（仅假桩＋虚构码 `999991–999995`）

| 包 | 测试点 | 必测断言（新增测试文件均须登记 `tests/ci-groups.yaml`） |
|---|---|---|
| **`S2-C1`** | `C1-T1` 双源合法性与共用依赖验证 | 更新两处旧负断言和轻量夹具，测有效 UUID、缺失／空证、错作用域；通用登记、生产、读者、日报均经 `_dependencies` 拒伪造或跨证包证。 |
| **`S2-C1`** | `C1-T2` 双源真值表与分流 | 有事件麦蕊不走零事件；双源零事件正例；任一四键不等、空／非法 d/b 集合、错证、越窗、非全 1 或带权息依赖均拒。 |
| **`S2-C1`** | `C1-T3` 读取边界与正式重跑闸门 | 缺省 `read_adjustment_factors` 与 `formal_rerun_gate`／`_window_gaps` 对双源零事件行仍返缺口；仅日报 `_capture` 显式开启可读，冻结五键不变。 |
| **`S2-C1`** | `C1-T4` 读者材料与截点复核 | 截点前同源活跃权息、分叉、参考日线取代或包证失配即拒冻；截点后材料不补冻。用 A 已发布→B 未发布→C 已发布的同键三版链，首次冻结与同快照 C3 只取 C；仅 A/B 时只取 A。同键互不为祖先的合格双头继续拒冻，跨键或断链拒绝。凭据缺失、错绑定与迟到规则保持。 |
| **`S2-C1`** | `C1-T5` 锁序与回执重核 | 保留双会话反序 `40P01` 对照、固定顺序及锁后越窗的正负例；观察变化、错裁决、额外依赖、异常 JNFH 坏包和同证同码包正文有窗内事件均拒。新增四类 d/b/双证负例：异码或异区间回执、回执正文被改、漏普通窗首边、真实配对但边计算不支持零事件。补全窗与首边证据后通过。 |
| **`S2-C1`** | `C1-T6` S1 零回归与无证分界 | `test_daily_adjustment_s1_pg.py` 18 条既有断言一行不改，且原 `26(a–c)` 无证调用行为不变。 |
| **`S2-C2`** | `C2-T1` 规范集与原子回执 | 保留 `200:processed []`、等价事件写验一条、冲突分红和坏包负例。实库验证先写权息触发 `23503` 的负控、pending→权息→processed 正控及注入写后异常无半套事实；`1e2→100` 的 JSONB 摘要、包与事件均可由锁内回读复算。 |
| **`S2-C2`** | `C2-T2` 左沿、上市日和累计容差 | 真上市首日方可单日无边放行；普通老股单日窗拒，普通多日首日缺 `prev_0`、停牌及缺配对拒。逐边超差及多条亚阈值边同向累积超差均拒，合规写全 1。 |
| **`S2-C2`** | `C2-T3` 有事件左扩与同边累计 | 左扩遇相邻旧事件反复重筛，确保依赖和输出窗合一，扩展后覆盖不足或坏行拒；低价小额正反例。合成同边前收 10 元、两笔各 1 元，两笔分别落在周末两日，周五/周一生价 10／8。对账与实际派生共用倍率 1.25，重读持久化两日因子为 1／1.25，日报周五前复权价为 8.00。旧算子 1.23456790／8.10 作对照。 |
| **`S2-C2`** | `C2-T4` 双向取代与撤回 | 无撤回时同日双向取代只留一头；按北京登记日禁转、次交易日可转；下界未知的空／非空包、下界外、乱序或异摘要均不撤回；非空样本即使含更早事件仍不能扩大完整区间。事务二拒产不撤销事务一的观察／撤回。 |
| **`S2-C2`** | `C2-T5` 取数、身份和占键 | 预取后不重复取 JNFH；回读规范体摘要命中。异码或响应身份冲突拒，合法同证整窗通过；无响应身份、异码或冲突全部拒。旧证 HFQ 占键 0 次重拉，同证新取重锚至多 1 次整窗恢复。重复日冲突拒，缓存复用无原件链拒，#936 旁证缺失不阻断。 |
| **`S2-C2`** | `C2-T6` 逐码隔离、日志脱敏与注入 `cap=4` 溢出 | 逐码独立事务（第 2 只失败不伤第 1、3 只）；**仅用 `999991.SH–999995.SH` 五个虚构码注入 `cap=4`** 断言持仓优先→自选升序、第 5 只记 `cap_overflow_deferred`、终态 `partial`、分母按 `5` 计不算全量完成；另纯函数核默认 `DAILY_ADJUST_MAIRUI_CAP == 200`；日志零证券码／用户证照 ID。 |
| **`S2-C2`** | `C2-T7` 发前门与领取预算 | 假网关用 `request_cap=N`（含 N=1）验证最后一次多轮复核仍发，第 N+1 次在入网关前拒；晚暂停/撤证仍能拦已领。分测无租约认忙碌、前置暂停／限流、预扣后暂停／过点：核次数、退槽差别及 0 次新增 socket。 |
| **`S2-C2`** | `C2-T8` 在途 HTTP 超时 | 收盘阶段截止前上链，假上游 20s 超时／断流，不跨阶段重试；按结算早晚分端点 timeout 或截止。释放租约且无派生版本。 |
| **`S2-C2`** | `C2-T9` 事务回滚与首次迟到 freeze | 两分支均测慢结算、锁等待、INSERT 后和提交前过点回滚，裁定卡 §5 探针 (c) 的两子例断言事务二物理零新增。另用两会话让提交前检查通过、COMMIT 越点，**直到晚提交后才首次 freeze**；该物理行无发布资格，不进入 C3 派生存在性；已有合格头时仍取旧头。截点前提交并读见的正例可冻；凭据写入失败、晚取样、错身份拒，晚到凭据不补填同一旧快照。继续验证并发日报不等派生锁。 |
| **`S2-C3`** | `C3-T1` 0–8 顺位、拒产／拒冻与冲突消解 | 冻结有效无缺口；无同证当日派生行绝不返 `adjust_reader_refused`；**`999995.BJ` 同时缺日线仍返 `adjust_held`**；**先有当日派生行未冻上、后有同日拒产回执仍优先返 `adjust_reader_refused`**；顺位 0–8 全覆盖。 |
| **`S2-C3`** | `C3-T2` omitted、当前撤证与旧快照 | 缺行情或无终态时，明确冻结构建证照为 null 的仍判未绑证。保留 board 缺口与现役换证否决冻证。旧上下文不存在，分别核有效冻证回退及无可信证照时不消费回执。 |
| **`S2-C3`** | `C3-T3` 实际选证与跨日稳定 | 同一 D1 选 A，D2 换 B 后回读原无冻证 D1，历史批回执仍按 A；D1 暂停后恢复且当日无行情，保存 null 并仍归未绑证；构建选证与落库之间换证仍保留实际选择。候选、批次 ID 与快照绑定；并列按时刻与 UUID 消歧，running／迟到终态不改原快照。同 body 不同上下文 ID 不相撞，同上下文重建幂等。 |
| **`S2-C3`** | `C3-T4` 端到端数学与平直序列 RSI | `999991.SH–999993.SZ` 经真实麦蕊生产者写出，零事件 `close_qfq == raw`、有事件 `close_qfq == raw(d)*A(d)/A(T)`。用 C2-T3 同边两事件经真实生产入口落库并经 owned 快照首次冻结，断言 1／1.25 两日持久化因子、日报两日收盘均为 8.00；同一 S1 夹具继续沿旧算子。波动序列 `rsi14` 有值，平直序列 `rsi14` 维持 `missing_input_or_warmup`。 |
| **`S2-C3`** | `C3-T5` 前端文案、去后缀与 G3 回归 | `gapFields.ts` 八条文案（单用户持证双证口径）、`DailyDimensions.tsx` `adjust_*` 不加「（无数据源）」后缀、`data_snapshots.items` 六键不变、G3 基本面日报回归全绿。 |

---

## 3. 待真调样本级边界：3 个集中常数位（不阻塞 `S2-C1` 先行开工）

`#939` 合入并同步后，`ai.0` 按 21:28 节批准的独立采证卡，从受保护入口对批准的三只样本各至多 1 次只读采证。只出字段名与计数，仅作样本已核，生产永久保留 fail-closed 守卫。结果只回填以下边界。

| 未证项 | 集中常数位（`ingest/adjusted_jnfh_package.py` 或同层配置） | 回填前安全默认值（`C1/C2` 直接按此编码） | `ai.0` 3 次采证后回填动作 |
|---|---|---|---|
| **`U1`** `d/b` 单次条数上限 | `MAIRUI_DB_PAGE_DAYS: int \| None = None` | `None`（单次请求 `[st, et]`，靠盘历逐日 100% 配齐检查 fail-closed 防截断，`db_raw_payload_ids` 已预留多段列表） | 若 `SAMPLE_EX` 实测有条数截断，填入分段天数按段拉齐，**不改 `C1/C3`** |
| **`U2`** `d/b` 精度／锚点与容差 | `RECONCILE_TOLERANCE_YUAN = Decimal("0.01")` | `0.01 元`（单边＋首末累计双向公式）＋同证增量重叠 `prev_open_day` 1 根自检重锚 | 按 `SAMPLE_EX` 小数位与 `pc` 字段实态确认或微调容差常数 |
| **`U16`** JNFH 覆盖下界与空包 | `JNFH_VERIFIED_FLOOR_DATE: date \| None = None` | 空包只认严格 JSON `[]`；下界为 None 时任何包都不能凭遗漏撤回，S2-T 定时默认关（选项 C 的代码就绪口径）。 | 以样本核 `200 []` 形态；仅在取得完整覆盖依据后设下界，样本中的最早事件日期不能替代覆盖依据。 |
