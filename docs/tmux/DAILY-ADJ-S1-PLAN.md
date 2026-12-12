# DAILY-ADJ-S1-PLAN｜有事件股票复权四项全链路（S1）｜v3

- 抬头：2026-12-10 09:25 MST（America/Denver）｜执行人：ai.5（mcode，组长）｜来源：DIRECTION 07:25 裁定（orch/tmux-direction@972e394b）＋ 08:38 裁定（orch/tmux-direction@4c4c84ed）＋ ai.4 复审 `done/DAILY-ADJ-S1-REVIEW-1210`（BLOCK，5 条最小修法）＋ ai.4 复审 `done/DAILY-ADJ-S1-REVIEW-V2-1210`（BLOCK，唯一阻断：跨日改期缺提交边界）
- 基线：`main@050ece4b`，行号相对 `src/backend/`。v1 的行号与判据已在运行树只读核过；v2 新增的判据来自 ai.4 在一次性 PostgreSQL 16.16 上的五组探针（退出 0，临时容器隔离、tmpfs、已清理，未写运行库／运行树／方案）；v3 新增的提交边界判据来自 ai.4 的两会话探针（九组断言，退出 0，同上隔离口径）。
- 范围：**只覆盖有权息事件的股票**。零事件放行＝S2（`DAILY-ADJ-S2-ZEROEV-1210`，S1 合入后再出方案）；G3（`np_yoy_latest`）另走。本轮不做。
- 旧方案 `docs/tmux/DAILY-NOSOURCE-G1G3-PLAN.md` 已被 S1／S2 取代（该分支已加取代说明）。
- 本文只写方案：不改代码、不调麦蕊、不补采、不动运行树／库／HALT／STOP。
- **v2 说明**：这是 S1 的第 1 次退回（08:38 裁定：第 3 次就收回重拆）。v2 按 ai.4 的 5 条最小修法改，改动清单见第 13 节。
- **v3 说明**：v2 复审（`done/DAILY-ADJ-S1-REVIEW-V2-1210`）为**第 2 次退回**，唯一阻断是跨日改期缺提交边界；v3 按其最小修法改，改动清单见第 14 节。**第 3 次退回即收回重拆。**

## 1. 目标与验收口径

日报复权四项每天都有来源。S1 完成后：

1. 有事件股票当天新快照能冻上四项；
2. **第二天（新 gbbq 快照、事件不变）新快照仍冻上**；
3. 事件内容被更正／除权日被更正／事件在后续快照消失，三种情形按第 5 节口径处理并有断言；
4. 零事件股票**仍按现状拒**（缺口保留，等 S2）。

## 2. 五段链路与本轮改动

| 段 | 现状（main@050ece4b） | S1 改什么 |
|---|---|---|
| ① 事件落库 | `market.ex_rights_events`（`app/db/tables/market.py:394-416`）：PK `(code, ex_date, snapshot_sha256)`；`source ∈ {tdx_gbbq, mairui_jnfh}`；只有 `mairui_jnfh` 才要求 `announced_on`＋`source_licence_id`＋`raw_payload_id`。现有写入入口只有 `app/ingest/adjusted_events.py:37 record_jnfh_events` | 新增 gbbq 写入入口，**记录数须精确校验**（第 3 节）。**无需新迁移** |
| ② 登记版本行 | `register_version()`（`app/features/horizon_adjust_factors.py:210-222`）在 `:215` 只收 `adjust_factor`／`derived`；`ex_rights`／`daily_bar` 版本行生产上无入口（测试直接插表） | 新写登记入口，**串行查头＋逻辑头唯一**（第 4 节） |
| ③ 派生 | `produce_adjust_factors()`（`:285-341`）只有测试调用 | 新写调度或 CLI 调用方，**须取权威盘历的完整会话**（第 6 节） |
| ④ 快照证明 | `freeze()`／`_capture()`（`app/reports/adjustments.py:152`、`:129-150`） | 判据不动；补 `freeze()` 捕获处（`:167-171`）的审计计数（第 6 节） |
| ⑤ 读者跨日 | `_eligible()`（`adjustments.py:79-125`；`:83-89` 要求与报告窗口相交的可见序列**恰好一个**，否则 `return None`） | 按 2305 规则改唯一候选判定（第 7 节）＋撤回行处理（第 5 节：**先查歧义再排除**） |

## 3. ① 事件落库（gbbq）

- **读裸文件**：现 `read_gbbq_zip()`（`app/ingest/gbbq.py:108-125`）要求 zip 且先校验 `expected_sha256`，本机是裸文件 → 新增 `read_gbbq_file(path, keys)`：边读边算 SHA256（**不硬编码**），再交给 `decode_gbbq()`。
- **记录数校验必须精确**（v2 改）：对**同一字节串**算 SHA256、按声明帧数解码；**已知无尾部格式按 `len(content) == 4 + 29 × count` 校验**；若格式允许尾部，须先有**可核对的格式规则**才放行，否则按「完整性未知」处理。
  - 实测（ai.4 探针）：只做下界检查时，**声明 1 条带 2 条物理记录只读出 1 条、声明 0 条带 1 条时返回空**——下界检查不足以授权撤回。
  - **完整性未知时保留旧事件头，禁止按「事件消失」写撤回行**；来源还须能证明这是**完整替换快照**（不是部分文件）。
- **整包拒绝条件照抄、不放宽**：`truncated_file`、`invalid_keys`（keys 必须 1042 个）、`invalid_code`、`invalid_date`、`duplicate_event`（同码同除权日重复即整包拒）、`out_of_range`、`non_finite`；`category != 1` 或 `market ∉ {0,1}` 的记录按现实现跳过。
- **落表字段**：`code`、`ex_date`、四个数值（`Numeric(20,6)`）、`source='tdx_gbbq'`、`snapshot_sha256`＝当次文件 SHA256；`announced_on`／`source_licence_id`／`raw_payload_id` 留空。PK 含 `snapshot_sha256` → 同一快照重跑幂等，不同快照各占一行。
- **pytdx**（05:50 裁定④）：worker 装**固定版本**，须过 CI `pip-audit` 与 `licenses`；**不内置 1042 个 keys**（`load_pytdx_keys()` `:98-106`）；`licenses` 不过就报 DECIDE，不自行绕。
- **许可**（03:15／05:50 裁定）：原始文件不出本机、不入 Git；本机库里只存派生事件、快照哈希与取得时间。

## 4. ② 新登记入口（`ex_rights`／`daily_bar` 版本行）

表 `app.horizon_input_versions`（`app/db/tables/horizon.py:22-58`）列：`user_id, licence_id, kind, source, scope, code, data_date, source_key, source_version, version_hash, payload, first_seen_at, available_at, computed_at, dependency_ids, transform_version, supersedes_id`。约束：`scope ∈ {per_licence, public, synthetic}`、`(scope='per_licence') = (licence_id IS NOT NULL)`、`kind='calendar' OR code IS NOT NULL`、`version_hash` 64 位小写 hex、`available_at >= first_seen_at`、`available_at >= computed_at`、`kind NOT IN ('adjust_factor','feature') OR computed_at IS NOT NULL`；唯一索引 `(user_id, licence_id, kind, source, code, data_date, source_key, version_hash)`（nulls not distinct）。

- **`ex_rights` 行**：`user_id`＝owner 本人、`scope='public'`、`licence_id=NULL`、`source='tdx_gbbq'`、`data_date=ex_date`、`source_key`＝稳定键 K（第 5 节）、`source_version`＝当次 gbbq 文件 SHA256、`transform_version`＝解码器版本、`dependency_ids='{}'`、`computed_at=NULL`、`first_seen_at=available_at=登记时刻`。
  - 依据：`_dependencies()`（`:134-152`）要求 `user_id`／`_scope(licence_id)`／`code` 匹配、`payload.code == code`、`available_at` 非空；`_legal_source()`（`:127-132`，`:128` 的 `legal` 表）要求 `ex_rights` 的 source ∈ {fake, tdx_gbbq} 且 `(source=='fake') == (scope=='synthetic')` → gbbq 事件取 `public`；`_dependency_scope()`（`:206-208`）按「任一 dep 为 `per_licence`」返回 `per_licence`，与日线 dep 组合后派生行为 `per_licence`，与 `_eligible()`（`adjustments.py:100-101`）一致。
  - **`payload.code` 必须由新登记入口写明**：现有 `_dependencies():147-148` 对省略该键会回退到行条件，不能依赖这个回退。
  - `payload` 至少含：`code`、`ex_date`、`snapshot_sha256`（＝K）、`event_snapshot_sha256`、四个数值、`persisted_receipt`、`evidence`（第 8 节）。
- **`daily_bar` 行**：`source='mairui'`、`scope='per_licence'`、`licence_id`＝当前证照、`source_key='none'`（`_eligible()` `adjustments.py:113-114` 硬要求）、`data_date=trade_date`；`payload` 至少含 `code`、`trade_date`、`close`、`adj_type='none'`、`is_final`、`persisted_receipt`（`_raw_closes()` `:161-171` 要求 `adj_type=='none'` 且有 `close`；`_eligible()` `:115-119` 要求与快照 bar 的 `close` 相等且 `is_final`）。字段照现有测试里的造法，实现前只读核一次。
- **登记串行化与逻辑头唯一**（v2 改）：按**本人、来源、K 与除权日**串行化查头及追加；**先检查逻辑头唯一（`branches == 1`），有歧义即拒绝**；再复用「当前唯一活跃且内容相同」的头。**同内容重新出现要接续撤回头**（该码日此前被撤回时，重新出现接续撤回头链，不另起并列头）。**串行范围以一次完整替换为单位**（v3 改）：对同一所有者、来源和 K，完整替换的**查头、旧日撤回与新日登记必须在同一事务内串行完成**；关联登记失败时**整体回滚**；派生只读取**这次已完整提交**的活跃集合。
- **撤回行永不作 dep**：登记派生与读取依赖都要拒绝撤回行（实测误传撤回行会派生并冻结）。
- **`version_hash` 必须与 `_intact()` 同口径**：`adjustments.py:17-21` 按「整行去掉 `id`／`recorded_at`／`version_hash`／`branches` 后 `horizon_hash_v1()`」复算，事件行与日线行都是 dep，会被 `_eligible()`（`:105`）逐条 `_intact(dep)`；算错则一条都冻不上。写入用 `on_conflict_do_nothing`＋`returning`，与 `_store()`（`:269-283`）同形状。
- **不得放宽 `register_version()`**：`kind_source` 拒绝与既有 `test_registration_rejections` 保持不变。

## 5. 事件身份与撤回（沿用 v3 的 10.1，已过复审；v2 按 ai.4 第 1–3 条改）

- **稳定键** `K = horizon_hash_v1({"kind": "ex_rights_set", "source": "tdx_gbbq", "code": code})`：64 位小写 hex，与内容无关、跨快照不变、同一码的全部事件共用。
- 事件版本行 `source_key` 与 `payload.snapshot_sha256` **统一写 K**：`_snapshot()`（`:154-159`）要求同一派生行的全部 `ex_rights` dep 共享同一个 64 位 hex 且等于派生行自己的 `payload.snapshot_sha256`（`_check_materials()` `:179-181`）；`_eligible()`（`adjustments.py:108-112`）要求 `source_key == payload.snapshot_sha256` 且 `payload.ex_date == str(data_date)`。
- **逐事件内容摘要** `payload.event_snapshot_sha256 = horizon_hash_v1({code, ex_date, cash_per_share, rights_price, bonus_ratio, rights_ratio})`。
- gbbq 文件哈希**不进** `source_key`／`payload.snapshot_sha256`；它落在 `market.ex_rights_events.snapshot_sha256`、事件行 `source_version` 与 `payload.evidence`（第 8 节）。
- **幂等**：内容不变 → 不重复登记，按第 4 节的串行化口径复用「当前唯一活跃且内容相同」的头。
- **更正（内容变、`ex_date` 不变）**：新行同 `source_key`、同 `data_date`、`supersedes_id`＝旧行 → `_heads()`（`:354-362`）的 `revised` 排除旧行；旧因子行因 `_eligible()`（`adjustments.py:120-124`「有行取代本行任一依赖即拒」）对新快照失效；已冻快照不受影响（`frozen_factors()` 只否决不回填）。
- **除权日被更正**：对旧 `ex_date` 写一条**撤回行**（同 `source_key`、同 `data_date`＝旧 ex_date、`supersedes_id`＝旧行、`payload.retracted=true`、保留旧 `event_snapshot_sha256` 与四个数值供审计、`persisted_receipt` 用本次 evidence），再按新 `ex_date` 登记新事件行。**旧日撤回与新日登记须与查头在同一事务内提交**（v3 改）：分开提交会让读者在中间态冻上因子错误的四项证明——ai.4 两会话探针实测，先提交旧日撤回时另一开市日事件仍有效，当天中间截点 v2 守卫全部通过并冻上错误证明；同事务对照则提交前只见旧完整集合、提交后只见新完整集合。**在没有可信逐事件改期证据时，改期一律按同一份完整替换快照的旧日缺席与新日出现处理。**
- **事件在后续快照消失**：同法写撤回行。**前提**：来源能证明是完整替换快照且第 3 节的精确记录数校验通过；**完整性未知时保留旧头、不写撤回**。同一份替换快照里既有旧日消失又有新日出现时，两者与查头同事务提交（同上）。
- **读者最小改动（两处，顺序不可颠倒）**：
  1. `_materials_current()`（`adjustments.py:45-77`）取到 `rights` 后，**先对截点内事件头检查 `branches == 1`，有歧义即拒绝**；
  2. 再从活跃集合**排除 `payload.get("retracted") is True` 的头**，不计入 `extra`（`:60-62`）。
  - 实测（ai.4 探针）：一个正常更正与一个撤回同属原事件的两个分支时 `branches == 2`，**只跳过撤回会使因子被错误冻结**；真实版本唯一索引含版本哈希，两个不同内容仍能并存。
  - **不改读者键、不改取代语义。**
- **`_retired_events()`（`:23-43`）保留原有逻辑，不得假定恒空**：稳定 K 的新链不会退休旧头，但过渡期既有不同键版本时该函数仍可能非空。「窗口内出现未被本行依赖的活跃事件头即拒」仍是硬约束，调用方必须传全部活跃事件头（第 6 节）。该硬约束限定在**稳定 K 的活跃头**；过渡期既有的不同键旧版本仍按 `_retired_events()` 的既有例外处理。

## 6. ③ 派生与 ④ 快照证明

- **调用方**（新增调度或 CLI）必须准备：`trade_dates` 升序去重且覆盖窗口；`ex_rights_version_ids`＝该码在窗口内、截点前可见的**全部活跃事件头**（撤回行永不作 dep）；`daily_bar_version_ids`＝每个事件前一交易日的参考收盘行，加上使 `_require_complete_calendar()`（`:173-177`）成立的窗口内日线行。
- **完整盘历**（v2 改）：调用方须从**权威盘历**取得覆盖窗口的**完整会话**，缺日历返回缺口（可复用 `app/marketdata/daily_snapshot.py:222-241` 的「缺日期即失败」语义）；**最早入选事件的前一开市日要同时进入计算会话和参考日线**，否则不出该累计序列。
  - 实测（ai.4 探针）：把同一开市日从日历与日线同时略去时 helper 仍接受；把事件放在计算窗口首日、只提供窗外前收时，真实派生无因子、无冻结证明。
- `produce_adjust_factors()`（`:285-341`）自己取 `sha = _snapshot(rows)`（＝K），并把它写进每条 `AdjustmentEvent.snapshot_sha256` 与派生行 `payload.snapshot_sha256`；`compute_adjust_factors()`（`app/ingest/gbbq.py:152-…`）按 `event["snapshot_sha256"] == snapshot_sha256` 选事件 → **调用方不需要、也不得另传 gbbq 文件哈希**。
- 派生行 `source_key='cumulative'`、`data_date=trade_dates[-1]`（`_store()` `:224-283`）→ 每天窗口末日不同、互不取代，第五段问题由第 7 节解决。
- **当次证据可复算**（v2 改）：派生行 `integrity_audit` 须**同存当次完整五字段 `evidence` 与其 `source_receipt`**，且能从持久行复算；**复用事件头时仍保留它最初的证据及回执，不得用旧事件证据补当次回执**（第二天换文件却复用事件头时，当次 `bytes` 等五字段必须齐）。时间写 **UTC ISO 微秒规范串**，避免 `obtained_at` 从任意字符串／datetime 经现有 canonical 处理得到不同摘要。在**登记端**验证五字段与摘要即可，**不另建表、不替换派生回执公式**（`_store()` 的 `with_receipt`）。
  - `validate_payload()`（`:91-118`）要求 `algo_audit`／`integrity_audit` 为非空 dict。
- **截点**：读者基线是 `available_at <= cutoff`；若业务要求新登记严格早于截点，须在**调用侧**固定。第 7 节对旧系列终结仍用严格小于。
- **④ 判据不动**：`_capture()`（`adjustments.py:129-150`）四项（`snapshot_sha256`／`version_id`／`version_hash`／`dependency_ids`）与 `frozen_factors()`（`:174`）不改；**补审计计数**：`freeze()` 的捕获处（`:167-171`）吞 `KeyError/ValueError/TypeError/ArithmeticError` 时记一条计数，避免「事件采了但没冻上」静默重演。
- 只对新快照生效，历史日报不回填；登记须早于 `report_bar_cutoff()`（北京 17:30），晚于它的版本当天不可见；`daily_snapshot.py` 调 `freeze()` 前已筛「全部日线来自麦蕊且属当前证照」。

## 7. ⑤ 2305 跨日规则（照规则重写，不复用候选提交）

- **现状**：`_eligible()`（`:83-89`）取 `scope=='per_licence'` 且与窗口相交的可见序列，不是恰好一个就 `return None`；每天派生行的 `data_date`（窗口末日）不同 → 第二天起两个可见序列 → 新快照一个都冻不上**且无报错**。
- **口径**：
  1. 可见序列分两类：**已终结**＝`payload.coverage_end` 是合法日期串且**严格早于**报告锚点 `days[-1]`，**且** `row.available_at < cutoff`（严格早于报告截点可见）；其余与窗口相交的（`af._overlaps()` `:397-402`，覆盖未知一律算相交）为**相交候选**。
  2. 已终结序列单列，不参与「恰好一个」判定；相交候选必须恰好一个，否则 `return None`（保留歧义即拒）。
  3. 其余判据一字不动：`branches == 1`、`data_date <= days[-1]`、`_intact()`、`validate_payload()`、`trade_dates` 完整、dep 逐条校验、依赖被取代即拒、`_materials_current()`。
- 实测（ai.4 探针）：同窗口第二天基线不冻，按本节拆列后用当天系列冻结；旧系列恰在 cutoff 可见仍拒，过一秒后退出；两个相交当期系列仍拒；**缺失／非法覆盖日期、覆盖终点等于锚点均不终结**；当天版本在实际可见前不会冻。
- **不复用**候选提交 `ds/g-adj-anchor-2305@a62b93c7`（未推送、无 PR；固定头邻域定点 1 处实红；修法只在未提交 WIP；mypy／静态守卫／邻域全集／覆盖／扫描／变异未跑）。实现前置＝把 WIP 的 `available_at < cutoff` 条件并入，并补齐上述未跑验证。
- 已终结序列的「旧包事件核对」在 S1 不需要额外函数：事件行跨日共享且幂等（第 5 节），更正／消失由撤回行＋「依赖被取代即拒」覆盖。实现时若发现仍需按 `event_snapshot_sha256` 核对旧包事件，**报 DECIDE**，不自行加判据。

## 8. 回执：内容寻址 id（更正 06:50 裁定③）

- `persisted_receipt = horizon_hash_v1(evidence)`，`evidence = {gbbq_snapshot_sha256, bytes, obtained_at, declared_records, decoder_version}`；`evidence` 写进**事件版本行 `payload.evidence`**，回执 id 同时写 `payload.persisted_receipt`；五字段与摘要须在**登记端**可复算（第 6 节）。
- **不新建表**（07:25 裁定）：ai.1 已逐张核过 `market.master_snapshots`／`market.raw_payloads`／`market.reader_ingest_receipts`／`app.import_batches`＋`app.import_files`，均不适配。
- 读者只要求非空字符串：`_eligible()`（`adjustments.py:104-107`）对每条 dep 要求 `persisted_receipt` 是非空串；派生行自己的 `persisted_receipt` 由 `_store()` 按 `horizon_hash_v1({payload, dependency_ids, computed_at})` 生成——同一内容寻址约定，**不替换该公式**。
- 契约 A0 草案该项按 07:25 裁定定稿，**出处＝该裁定**。

## 9. 测试点（虚构码 999991–999995）

1. 连续两天派生、事件不变 → 第二天新快照仍冻上、四项有值（第 7 节，必加）。
2. 截点才首次出现的旧系列仍拒；截点前一刻已可见则按旧系列退出（第 7 节，必加）。
3. 事件内容被更正 → 旧事件行不再作头、新行作事实、旧因子行对新快照失效、新因子行冻上（第 5 节）。
4. **分叉**：正常更正与撤回同属原事件的两个分支（`branches == 2`）→ **拒**（只跳过撤回会误冻，第 5 节）。
5. 除权日被更正 → 旧 ex_date 有撤回行、新 ex_date 有新行、撤回行不计入额外事件、新因子行冻上（第 5 节）。**并补两会话负例与失败回滚**（v3 改）：另一会话在提交前只见**旧的完整集合**，成功提交后只见**新的完整集合**；**第二日登记失败时整体回滚、旧集合仍可见**；**分开提交（先提交旧日撤回、后提交新日登记）的中间态不得被派生或冻结读到**。
6. **最后有效事件被撤回**或原本无事件 → S1 只留撤回或缺口，**不重算冻结**；误传撤回行作 dep 必须被拒（第 5 节）。
7. **同内容复现** → 接续撤回头，不另起并列头（第 4 节）。
8. 窗口内出现未被本行依赖的活跃事件头 → 拒（`_retired_events()` 的硬约束，第 5 节）。
9. 新入口能登记 `ex_rights`／`daily_bar` 版本行；`register_version()` 仍拒这两类 kind（既有 `test_registration_rejections` 不回退）；`payload.code` 由入口写明。
10. 事件行 `version_hash` 与 `_intact()` 同口径；`persisted_receipt`＝`horizon_hash_v1(evidence)` 且五项齐；派生行 `integrity_audit` 存当次 evidence＋`source_receipt` 且可复算；**换文件却复用事件头时当次证据仍齐**（第 6 节）。
11. gbbq 整包拒绝仍生效：截断 → `truncated_file`；同码同除权日重复 → `duplicate_event`；**低报计数（声明 1 条带 2 条物理记录）与零声明带记录 → 断言不撤回**；格式未知列待核（第 3 节）。
12. **完整盘历两条反例**：同一开市日从日历与日线同时略去 → 必须拒；事件放在计算窗口首日、只提供窗外前收 → 不出该累计序列（第 6 节）。
13. 覆盖日期非法、两个当期头 → 仍拒（第 7 节）。
14. 登记晚于 `report_bar_cutoff()` 的版本当天不可见。
15. `freeze()` 捕获处（`:167-171`）的审计计数（不静默）。

## 10. 不做／边界

- 不做零事件放行（S2）、不做 G3、不把 `mairui_jnfh` 放进 horizon 版本层（`_legal_source()` 那一行不改）、不改存储模型、不改 `prepare()` 现算、不改 `frozen_factors()` 的「只否决不回填」、不回填历史日报。
- 不调麦蕊、不补采、不改运行树、不清 HALT／STOP、不删数据、不重启服务；证据与文档不含证券代码、价格、持仓、金额、user_id、licence_id、令牌。
- 推 `ds/` 分支、开 draft PR、不自合；作者 mcode，**复审 ai.4**（v2 复审 BLOCK 后，由 ai.4 对 v3 复审）。

## 11. 未验证

1. 真实 gbbq 文件仍未解码（本机与容器都没有 pytdx keys）；**真实裸文件及其尾部格式未知**，`gbbq.map` 内容仍未读。
2. 2305 候选与 WIP 本轮未重跑；本文按规则重写。
3. 修复后 qfq 与外部前复权口径是否一致——无对照数据。
4. `daily_bar` 版本行的字段造法只按读者判据推出，实现前须只读核一次现有测试里的造法；与判据冲突即报 DECIDE。
5. 最终调度与日报端到端、真实解码依赖与供应许可、旧 2305 WIP 门禁均未验证（ai.4 探针只验证了冻结证明与旧截点读回）。

## 12. 实施顺序与门禁

1. ① 事件落库＋② 登记入口＋③ 调用方 → 2. ⑤ 2305 规则＋撤回行处理（先查歧义再排除） → 3. 测试点 1–15 → 4. 非作者评审 → 5. CI 全绿后回执编排者合入 → 6. 同步 8080 后 S2 再出方案。
- 任何一步与本文口径冲突（尤其读者键、取代语义、`_retired_events()` 的严格性、撤回行永不作 dep）→ **报 DECIDE，不自行改**。

## 13. v2 改了什么（对照 ai.4 的 5 条最小修法）

| ai.4 最小修法 | v2 落在哪 |
|---|---|
| ① 记录数只做下界检查不足以授权撤回 | 第 3 节：改为精确校验（长度＝`4＋29×count` 或可核格式规则）；**完整性未知时保留旧头、禁止按消失写撤回**；来源须证明是完整替换快照。第 9 节第 11 项补低报计数与零声明带记录、断言不撤回；格式未知列待核 |
| ② 登记与撤回跳过须串行查头并要求逻辑头唯一 | 第 4 节：串行化查头＋`branches == 1`（有歧义即拒）＋复用唯一活跃且内容相同的头＋同内容复现接续撤回头＋撤回行永不作 dep。第 5 节：读者改动改为**两处且顺序不可颠倒**（先查歧义再排除撤回）。第 9 节第 4、6、7 项 |
| ③ 最后有效事件撤回不重算 | 第 1 节（目标）、第 5 节、第 9 节第 6 项与第 10 节（范围）：最后有效事件被撤回或原本无事件时，S1 只留撤回或缺口，不重算冻结；误传撤回行作 dep 必须被拒 |
| ④ 当次 evidence 可复算 | 第 6 节：派生 `integrity_audit` 同存当次完整五字段 `evidence` 与 `source_receipt` 且可从持久行复算；复用事件头保留最初证据与回执；时间写 UTC ISO 微秒规范串；登记端验证，不另建表、不替换派生回执公式。第 9 节第 10 项 |
| ⑤ 完整盘历 | 第 6 节：调用方须从权威盘历取覆盖窗口完整会话，缺日历返回缺口；最早入选事件的前一开市日须同时进入计算会话与参考日线。第 9 节第 12 项两条反例 |

另按 ai.4 的行号与门槛意见补：`payload.code` 由入口写明（第 4 节）、`freeze()` 捕获处计数（第 6 节）、覆盖日期非法与两个当期头仍拒（第 7 节与第 9 节第 13 项）、未验证项补真实裸文件尾部格式与端到端（第 11 节）。

## 14. v3 改了什么（对照 ai.4 的唯一阻断）

| ai.4 阻断／建议 | v3 落在哪 |
|---|---|
| **唯一阻断**：跨日改期缺提交边界——同一快照的旧日撤回与新日登记若分开提交，读者可冻上一个因子错误的中间态 | 第 4 节「登记串行化与逻辑头唯一」补**以一次完整替换为单位**：对同一所有者、来源和 K，查头、旧日撤回与新日登记**同一事务内串行完成**，关联登记失败**整体回滚**，派生只读**已完整提交**的活跃集合。第 5 节「除权日被更正」「事件在后续快照消失」两句补同事务要求与两会话实测依据，并写明**无可信逐事件改期证据时，改期按同一份完整替换快照的旧日缺席与新日出现处理**。第 9 节第 5 项补两会话负例与失败回滚断言 |
| 可选勘误：第 13 节的「第 5 节」补成准确引用 | 第 13 节 ③ 行改为「第 1 节（目标）、第 5 节、第 9 节第 6 项与第 10 节（范围）」 |
| 可选勘误：第 5 节硬约束限定为稳定 K 活跃头 | 第 5 节 `_retired_events()` 条补：该硬约束限定在**稳定 K 的活跃头**，过渡期既有的不同键旧版本仍按既有例外处理 |

其余（行级分叉、现有取代拒绝、稳定键、当前回执公式、精确记录数、最后事件不重算、当次 evidence 可复算、完整盘历）沿 v2 原文，未改。
