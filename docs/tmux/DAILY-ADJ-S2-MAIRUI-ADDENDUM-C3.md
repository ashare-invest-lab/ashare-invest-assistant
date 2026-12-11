# DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3｜S2 麦蕊双证源分段实施补篇（下篇：C3 分类＋测试矩阵＋待真调常数）｜v2

- 抬头：v2，`2026-12-10 22:59:03 MST`（America/Denver）｜起草：`ai.7`（Gemini 4 Carbon high）｜反证：`ai.2`（Kimi）｜实证评审与编码：`ai.4`
- 配套上篇与基线：与上篇 [`DAILY-ADJ-S2-MAIRUI-ADDENDUM.md`](./DAILY-ADJ-S2-MAIRUI-ADDENDUM.md) 同属 `origin/main@42622b5f`＋`#939@76bb1956` 分段送审补篇（严守上篇抬头 `boliu` 单用户自用许可硬前提与测试仅用假桩＋虚构码 `999991–999995` 红线）。

---

## 1. `S2-C3` 增量契约：历史分类证照锚定、0–8 唯一冲突顺位与拒产／拒冻分流

### 1.1 不改快照形状下的历史分类证照与截点唯一锚定（闭合跨日换证回读漂移）

1. **快照顶层形状零改动**：严禁向 `data_snapshots.items` 增加顶层键（守住 `test_daily_snapshot_impl_b.py:58` `TOP_KEYS` 六键与既有快照哈希不变）。
2. **现役复核证照 vs 历史缺口分类证照双轨分离**：
   - **冻结材料复核（`reports/adjustments.py:194-218` `frozen_factors()`）**：继续使用现役 `live_licence = active_licence_id(conn, owner, now)`（`daily_snapshot.py:249-263`）。若用户已解绑或切换掉冻结时的旧证照，现役报告立即否决旧证冻结因子，防止展示已撤证数据。
   - **历史快照缺口分类（`adjustment_gap_class()`）**：以 `reports/dimensions.py:165-200` 选定的那一份 `day` 当日 owned 快照行 `selected_snapshot` 为唯一基准（当日不存在任何含该码的快照时，按同条件选 `trade_date == day`、`created_at <= now` 最新一份 owned 快照以读取其 `omitted`）：
     - 若存在 `selected_snapshot`：固定 **`snap_at = selected_snapshot.created_at`**（不可变列）、**`eval_cutoff = report_bar_cutoff(day, snap_at)`**，并从 `app.user_data_licence_status` 解析快照构建时刻的唯一归属证照 **`eval_licence = licence_at_snapshot(conn, owner, snap_at)`**——即筛选 `user_id == owner`、`provider == "mairui"`、`created_at <= snap_at` 且 `(deleted_at IS NULL OR deleted_at > snap_at)`，按 `ORDER BY created_at DESC, id DESC LIMIT 1`（由 `licences.py:103-107` `uq_user_data_licences_user_live` 保证软删旧证后才建新证，故对固定 `snap_at` 跨日恒定返回构建快照当时的证照！）。
     - 若当日无任何 owned 快照：退化为 `eval_cutoff = report_bar_cutoff(day, now)`、`eval_licence = active_licence_id(conn, owner, now)`。
3. **合法终态批量回执的唯一选定与证照匹配规则**：
   - 在 `pipeline_runs` 中筛选 `kind == "daily_batch"`、`step == "daily_adjustment.batch"`、`run_date == day`、`stats["user_id"].astext == str(owner)`、`status in ("ok", "partial", "failed")`、`finished_at IS NOT NULL` 且 `finished_at <= eval_cutoff`，严格按 **`ORDER BY finished_at DESC, started_at DESC, id DESC LIMIT 1`** 选出唯一一条回执（消除同微秒并列非确定性；停在 `running` 或 `finished_at > eval_cutoff` 的迟到回执一律忽略）。
   - **证照匹配**：进程级未进入证照阶段的全局失败（如 `daily_adjustment_batch_failed` 无 `licence_id`）按批消费；**凡与证照相关的批级阻断**（`licence_unavailable`、`mairui_rate_or_pause_denied`、`halt_present`，回执 `stats["licence_id"]` 必填）以及 **`stats["per_code"][code]` 逐码原因（带 `licence_id`）**，**仅当记录的 `licence_id == str(eval_licence)` 时才可消费**；不匹配时（如 `D1` 换证后新证未重跑）视同 `eval_licence` 当日无终态回执，直落顺位 8 `adjust_not_run`。

### 1.2 0–8 唯一冲突顺位与八缺口串映射表（从上到下取首项命中）

| 顺位 | 精确命中条件（显式消解 `.BJ` 缺行情、已冻后换证、先有派生行后有拒产回执等交叉冲突） | 日报输出（五类八串） |
|---:|---|---|
| **0** | 快照 `raw` 含 `report_adjustment` 且 `frozen_factors()` 返回非空因子（`f.close_qfq` 有值）→ **无复权缺口**（若仅 `f.rsi14` 因预热或平直序列为空，照旧返 `missing_input_or_warmup`）。若 `raw` 含 `report_adjustment` 但 `frozen_factors()` 返回空：查原冻结 `version_id` 行的 `licence_id`，若现役 `live_licence != version.licence_id`（解绑或已换证）返 **`adjust_licence_unbound`**；同证下复核否决返 **`adjust_reader_refused`** | 无缺口 ／ `adjust_licence_unbound` ／ `adjust_reader_refused` |
| **1a** | `selected_snapshot` 的 `omitted` 记 `owned_snapshot_licence_unbound`，或 `eval_licence is None` | `adjust_licence_unbound`（按设计保留） |
| **1b** | **`code.endswith(".BJ")`**（必留缺口①：**优先于缺日线／未跑**，即使同时在 `omitted` 缺行情也稳定归此项）；或无快照／不在快照 `instruments`∪`omitted` 且不在当日 `daily_universe` 内 | `adjust_held`（按设计保留） |
| **2** | `selected_snapshot` 的 `omitted` 记 `security_board_missing`（优先于无日线数据库兜底） | `adjust_board_missing`（没有行情） |
| **3** | `selected_snapshot` 的 `omitted` 记 `daily_bars_missing`／`not_final`／`after_asof`；或既不在 `instruments` 也不在 `omitted`（或无快照）且库内无 `eval_licence` 截至 `eval_cutoff` 的当日最终 `d/n`（缺口②） | `adjust_no_bars`（没有行情） |
| **4** | **库内已存在** `user_id==owner`、`licence_id==eval_licence`、`kind=="adjust_factor"`、`data_date==day`、`available_at <= eval_cutoff` 的派生版本行，而快照 `raw` 无 `report_adjustment`（**优先于同日稍晚重试留下的拒产回执**；无此类当日版本行绝不归本项） | **`adjust_reader_refused`（读者拒冻）** |
| **5** | 同 `eval_licence` 最新合法终态回执记 `zero_event_after_retraction`（撤回写入所在北京交易日禁转） | `adjust_held`（按设计保留） |
| **6** | 同 `eval_licence` 回执记 `reference_bar_required`、`mairui_hfq_bars_incomplete`、`mairui_hfq_licence_conflict`、`mairui_upstream_timeout_db` → **`adjust_no_bars`**（缺口②⑥）；记 `window_calendar_incomplete`、`reference_calendar_missing` → **`adjust_calendar_incomplete`** | `adjust_no_bars` ／ `adjust_calendar_incomplete`（没有行情） |
| **7** | 同 `eval_licence` 回执（含同证批级阻断）记 `mairui_jnfh_missing`、`mairui_jnfh_malformed`、`mairui_jnfh_unimplemented_in_window`、`mairui_jnfh_coverage_short`（缺口④）、`mairui_single_day_window_refused`、`mairui_reconcile_mismatch`（缺口③⑤）、`mairui_hfq_malformed`、`mairui_upstream_timeout_jnfh`、`mairui_egress_busy`、`mairui_rate_or_pause_denied`、`halt_present`（缺口⑥）、`event_head_conflict` | `adjust_proof_missing`（证明缺失） |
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
| `17` 批量入口逐码独立事务隔离 | **迁移至麦蕊批量** | `C2-T6`（第 2 只注入失败不影响第 1、3 只落库与回执统计）。 |
| `18` 八缺口串与平直序列 RSI | **保留并扩麦蕊根因** | `C3-T1`、`C3-T4`、`C3-T5`。 |
| `19, 20` TDX 客户端受保护文件回执输出链与伪自哈希 | **撤销（主链改麦蕊）** | TDX 客户端回执已降为可选旁证不解码；麦蕊回执验签与时效负例改由 `C1-T5`、`C2-T1/T5` 覆盖。 |
| `21(a–j)` `_store` 写守卫、并发观察锁、唯一锚点依赖；`21(k)` TDX 坏跳过帧 | **`21(a–j)` 升级保留／`21(k)` 迁麦蕊** | `C1-T5` 升级加入 `40P01` 反序负控与固定锁序正控；坏包／越下界不误撤回旧头迁入 `C2-T1/T4`。 |
| `24, 25` 端到端数学对照、调度与降级 | **保留并扩三探针** | `C3-T4`、`C2-T7..T9`（S2-T 实调度开关与降级延续原 `25`）。 |
| `26(a–d)` S1 无证空包与 18 用例零改动；`26(e–h)` 归类时点与换证 | **`26(a–d)` 原样保留／`26(e–h)` 升级** | `C1-T6` 钉死 S1 18 条零改动与 `26(a–d)`；`26(e–h)` 升级入 `C3-T2`、`C3-T3`（补换证后跨日回读同一 D1 快照）。 |

### 2.2 `S2-C1 → S2-C2 → S2-C3` 20 条编码测试表（仅假桩＋虚构码 `999991–999995`）

| 包 | 测试点 | 必测断言（新增测试文件均须登记 `tests/ci-groups.yaml`） |
|---|---|---|
| **`S2-C1`** | `C1-T1` 双源合法性与共用 `_dependencies` | 更新 `test_adj_factors_p1_base_pg.py:248` 与 `test_adjusted_jnfh_package_pg.py:122`；测轻量替身、带 `UUID` `per_licence` 正例及 `licence_id=None`／`public`／`synthetic` 负例；断言 `register_version`、`produce_adjust_factors`、`_event_visibility`、`_eligible` 经共用 `_dependencies` 均拒伪造／跨证 `mairui_jnfh` 依赖。 |
| **`S2-C1`** | `C1-T2` `_zero_events` 双源真值表与分流 | 有事件麦蕊行不误入零事件真值表；覆盖 `tdx_gbbq` 与 `mairui_jnfh` 零事件正例，以及四键不等、`db_raw_payload_ids` 非法、`licence_id` 失配、时间越窗、非全 `"1"`、带 `ex_rights` 依赖自相矛盾等全负例。 |
| **`S2-C1`** | `C1-T3` 读取边界与正式重跑闸门 | 缺省 `read_adjustment_factors` 与 `formal_rerun_gate`／`_window_gaps` 对双源零事件行仍返缺口；仅日报 `_capture` 显式开启可读，冻结五键不变。 |
| **`S2-C1`** | `C1-T4` 读者材料与截点前后复核 | 覆盖期内截点前出现同源未撤回 `ex_rights` 头、头分叉、锚点 `daily_bar(none)` 被取代或无链分叉、包证失配均拒冻（无 `_retired_events` 豁免）；截点后晚到事件不翻已冻结果。 |
| **`S2-C1`** | `C1-T5` 固定锁序（防 `40P01`）与真材料重核 | 两会话反序取锁对照复现 `40P01`，真实 `_store` 走「先观察锁→再累计头锁」两会话并发有序完成零死锁；锁等待越过 `17:30:00` 因锁后采时触发 `derivation_outside_cutoff`；覆盖同刻异 `evidence` 观察冲突、`complete_observation_id` 变旧 `_ruling_stale`、多带依赖 `_ruling_mismatch`、观察 `evidence` 或 `hfq_span_sha256` 失配、同证同码 `jnfh` 正文实含窗内事件被锁内解码拒写。 |
| **`S2-C1`** | `C1-T6` S1 零回归与无证分界 | `test_daily_adjustment_s1_pg.py` 18 条既有断言一行不改，且原 `26(a–c)` 无证调用行为不变。 |
| **`S2-C2`** | `C2-T1` 规范事件集与坏包验签 | `200:processed` `[]` 通过；**同日同经济条件异附加字段双行经规范集只写 1 条且 `latest_verified_jnfh_package` 通过**，同日异经济条件／空串／非数组／负分红／身份不符判 `mairui_jnfh_malformed`（落非 `200:processed`）；窗内含 `line != "实施"` 判 `mairui_jnfh_unimplemented_in_window` 且坏包不撤回旧头。 |
| **`S2-C2`** | `C2-T2` 零事件左沿、`list_date` 与累计容差 | ① **真实上市首日**（`cal_days[0]==securities.list_date`）单日无边放行；② **普通老股单日窗**判 `mairui_single_day_window_refused` 拒；③ **多日窗首日缺 `prev_0` 配对**或开市日停牌判 `mairui_hfq_bars_incomplete` 拒；④ 单边 `>0.01` 或**多条 `<=0.01` 亚阈值边同向累积致首末公式超 `0.01 元`** 判 `mairui_reconcile_mismatch` 拒；全过写全 `"1"` 行。 |
| **`S2-C2`** | `C2-T3` 有事件不动点左扩与低价容差 | `ex_date==start` 前扩遇 `prev_0` 亦有历史事件时循环重筛并入 `selected` 再前扩，验证对账事件、`ex_rights` 依赖与 `coverage_start` 完全一致；`< span_start` 更早分红放行；测低价小额分红 `0.01 元` 正反例与多亚阈值边累积拒绝。 |
| **`S2-C2`** | `C2-T4` 双向取代、撤回边界与事务一持久 | 拆测：① 无撤回时同锚点零事件↔有事件双向取代后 `_heads` 唯一；② 按撤回写入北京交易日判 `zero_event_after_retraction` 禁转、次一开市日可转；③ 覆盖下界外／下界 `None`／旧乱序包不撤回历史头；④ 事务二拒产后事务一已交撤回与观察仍可重读。 |
| **`S2-C2`** | `C2-T5` `#939` 回调、换证占键与同证重锚 | 核生产回调与 `body_hash==sha256(encode_json)` 升级；同日已预取 `jnfh` 零重复外呼；**旧证 `hfq` 占键返 `(None,None)` 时立判 `mairui_hfq_licence_conflict` 且 0 次整窗重拉**；同证 `prev_open_day` `hfq` 变动且 `fetched_at` 递增时整窗重拉自愈；响应内重复日冲突判 `mairui_hfq_malformed`；`#936` 旁证缺失不阻断。 |
| **`S2-C2`** | `C2-T6` 逐码隔离、日志脱敏与注入 `cap=4` 溢出 | 逐码独立事务（第 2 只失败不伤第 1、3 只）；**仅用 `999991.SH–999995.SH` 五个虚构码注入 `cap=4`** 断言持仓优先→自选升序、第 5 只记 `cap_overflow_deferred`、终态 `partial`、分母按 `5` 计不算全量完成；另纯函数核默认 `DAILY_ADJUST_MAIRUI_CAP == 200`；日志零证券码／用户证照 ID。 |
| **`S2-C2`** | `C2-T7` 探针 (a) 三类发前出网拒绝 | 分别测：`(a1)` `single_egress_not_held` `<17:28:30` 有界重试与超截点记 `derivation_outside_cutoff`／耗尽记 `mairui_egress_busy`；`(a2)` `shared_rate_limited`／`shared_pause` 不重试、无退槽、记 `mairui_rate_or_pause_denied`；`(a3)` 已预扣 `slot` 后等至 `>=17:28:30` 触发 `at_wire()` `wire_authorization_denied` 并退槽，0 次 socket 发送。 |
| **`S2-C2`** | `C2-T8` 探针 (b) 在途 HTTP 超时 | `17:28:29` 上链后假上游触发 `20s` 超时抛 `WireNetworkError` → 跨 `17:28:30` 0 重试、`<17:30` 释放租约，按完成时刻记 `mairui_upstream_timeout_db/jnfh` 或 `derivation_outside_cutoff`，0 新增版本行。 |
| **`S2-C2`** | `C2-T9` 探针 (c) 慢结算、写后越界与并发快照 | **同时测有事件与零事件**：① `pacing.settle`／`core.complete` 延迟至 `17:30:01`；② 双锁等待越过 `17:30:00`；③ `INSERT` 后、`COMMIT` 前末次复核越过 `17:30:00` → 均回滚事务二（保留事务一观察）、记 `derivation_outside_cutoff`；④ 并发 `17:30` 快照 `freeze()` 读测试，验证已冻快照永不被晚提交版本补填且不阻塞 `ANALYZE/REPORT`。 |
| **`S2-C3`** | `C3-T1` 0–8 顺位、拒产／拒冻与冲突消解 | 冻结有效无缺口；无同证当日派生行绝不返 `adjust_reader_refused`；**`999995.BJ` 同时缺日线仍返 `adjust_held`**；**先有当日派生行未冻上、后有同日拒产回执仍优先返 `adjust_reader_refused`**；顺位 0–8 全覆盖。 |
| **`S2-C3`** | `C3-T2` `omitted` 优先级与证照解绑 | 未绑证且无终态回执必返 `adjust_licence_unbound`；`security_board_missing` 必返 `adjust_board_missing`；已冻快照在现役解绑／换证后 `frozen_factors` 否决并归 `adjust_licence_unbound`。 |
| **`S2-C3`** | `C3-T3` 换证隔离、跨日回读与并列消歧 | ① 同日 `D1` 换证后旧证回执不被新证快照消费；② **`D1` 用 A 证未冻上并命中 A 证回执，`D2` 换 B 证后回读同一 `D1` 快照，依靠 `licence_at_snapshot(snap_at)` 分类与 `D1` 完全一致**；③ `finished_at` 并列按 `started_at DESC, id DESC` 唯一选定；迟到或 `running` 回执不改类别。 |
| **`S2-C3`** | `C3-T4` 端到端数学与平直序列 RSI | `999991.SH–999993.SZ` 经真实麦蕊生产者写出，零事件 `close_qfq == raw`、有事件 `close_qfq == raw(d)*A(d)/A(T)`；波动序列 `rsi14` 有值，平直序列 `rsi14` 维持 `missing_input_or_warmup`。 |
| **`S2-C3`** | `C3-T5` 前端文案、去后缀与 G3 回归 | `gapFields.ts` 八条文案（单用户持证双证口径）、`DailyDimensions.tsx` `adjust_*` 不加「（无数据源）」后缀、`data_snapshots.items` 六键不变、G3 基本面日报回归全绿。 |

---

## 3. 待真调样本级边界：3 个集中常数位（不阻塞 `S2-C1` 先行开工）

`#939@76bb1956` 合入同步后，`ai.0` 按 `21:28` 节代批经 `cli/adjustment_evidence.py:75` 对 3 只内部样本各做至多 1 次只读采证（只出字段名与计数，仅作样本已核，生产永久保留全部运行时 fail-closed 守卫），只回填以下 3 个集中常数位：

| 未证项 | 集中常数位（`ingest/adjusted_jnfh_package.py` 或同层配置） | 回填前安全默认值（`C1/C2` 直接按此编码） | `ai.0` 3 次采证后回填动作 |
|---|---|---|---|
| **`U1`** `d/b` 单次条数上限 | `MAIRUI_DB_PAGE_DAYS: int \| None = None` | `None`（单次请求 `[st, et]`，靠盘历逐日 100% 配齐检查 fail-closed 防截断，`db_raw_payload_ids` 已预留多段列表） | 若 `SAMPLE_EX` 实测有条数截断，填入分段天数按段拉齐，**不改 `C1/C3`** |
| **`U2`** `d/b` 精度／锚点与容差 | `RECONCILE_TOLERANCE_YUAN = Decimal("0.01")` | `0.01 元`（单边＋首末累计双向公式）＋同证增量重叠 `prev_open_day` 1 根自检重锚 | 按 `SAMPLE_EX` 小数位与 `pc` 字段实态确认或微调容差常数 |
| **`U16`** `jnfh` 覆盖下界与空包 | `JNFH_VERIFIED_FLOOR_DATE: date \| None = None` | 空包只认严格 JSON `[]`；`None` 时空包禁遗漏撤回历史头且 `S2-T` 定时默认关（选项 C「代码就绪」兜底） | 按 `SAMPLE_DIV`／`SAMPLE_ZERO` 确认 `200 []` 并填入覆盖下界日期，作为 `S2-T` 开闸硬门 |
