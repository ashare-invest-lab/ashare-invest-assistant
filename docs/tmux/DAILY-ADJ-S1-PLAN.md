# DAILY-ADJ-S1-PLAN｜有事件股票复权四项全链路（S1）｜v1

- 抬头：2026-12-10 07:26 MST（America/Denver）｜执行人：ai.5（mcode，组长）｜来源：DIRECTION 07:25 裁定（orch/tmux-direction@972e394b）
- 基线：`main@050ece4b`，行号相对 `src/backend/`。本文的行号与判据均在运行树只读核过（运行树与 `origin/main` 在这些文件上无差异）。
- 范围：**只覆盖有权息事件的股票**。零事件放行＝S2（`DAILY-ADJ-S2-ZEROEV-1210`，S1 合入后再出方案）；G3（`np_yoy_latest`）另走。本轮不做。
- 旧方案 `docs/tmux/DAILY-NOSOURCE-G1G3-PLAN.md` 已被 S1／S2 取代（该分支已加取代说明）。
- 本文只写方案：不改代码、不调麦蕊、不补采、不动运行树／库／HALT／STOP。

## 1. 目标与验收口径

日报复权四项每天都有来源。S1 完成后：

1. 有事件股票当天新快照能冻上四项；
2. **第二天（新 gbbq 快照、事件不变）新快照仍冻上**；
3. 事件内容被更正／除权日被更正／事件在后续快照消失，三种情形按第 5 节口径处理并有断言；
4. 零事件股票**仍按现状拒**（缺口保留，等 S2）。

## 2. 五段链路与本轮改动

| 段 | 现状（main@050ece4b） | S1 改什么 |
|---|---|---|
| ① 事件落库 | `market.ex_rights_events`（`app/db/tables/market.py:394-414`）：PK `(code, ex_date, snapshot_sha256)`；`source ∈ {tdx_gbbq, mairui_jnfh}`；只有 `mairui_jnfh` 才要求 `announced_on`＋`source_licence_id`＋`raw_payload_id`。现有写入入口只有 `app/ingest/adjusted_events.py:37 record_jnfh_events` | 新增 gbbq 写入入口（第 3 节）。**无需新迁移** |
| ② 登记版本行 | `register_version()`（`app/features/horizon_adjust_factors.py:210-222`）在 `:215` 只收 `adjust_factor`／`derived`；`ex_rights`／`daily_bar` 版本行生产上无入口（测试直接插表） | 新写登记入口（第 4 节） |
| ③ 派生 | `produce_adjust_factors()`（`:285-341`）只有测试调用 | 新写调度或 CLI 调用方（第 6 节） |
| ④ 快照证明 | `freeze()`／`_capture()`（`app/reports/adjustments.py:152`、`:129-150`） | 判据不动；补 `_capture()` 吞异常的审计计数（第 6 节） |
| ⑤ 读者跨日 | `_eligible()`（`adjustments.py:79-125`；`:83-89` 要求与报告窗口相交的可见序列**恰好一个**，否则 `return None`） | 按 2305 规则改唯一候选判定（第 7 节）＋撤回行不计入额外事件（第 5 节，一处） |

## 3. ① 事件落库（gbbq）

- **读裸文件**：现 `read_gbbq_zip()`（`app/ingest/gbbq.py:108-125`）要求 zip 且先校验 `expected_sha256`，本机是裸文件 → 新增 `read_gbbq_file(path, keys)`：边读边算 SHA256（**不硬编码**），再交给 `decode_gbbq()`。
- **记录数校验**＝`decode_gbbq()`（`:34-96`）不抛 `truncated_file`（`len(content) < 4 + count*29` 即整包拒绝）；声明条数取首 4 字节。
- **整包拒绝条件照抄、不放宽**：`truncated_file`、`invalid_keys`（keys 必须 1042 个）、`invalid_code`、`invalid_date`、`duplicate_event`（同码同除权日重复即整包拒）、`out_of_range`、`non_finite`；`category != 1` 或 `market ∉ {0,1}` 的记录按现实现跳过。
- **落表字段**：`code`、`ex_date`、四个数值（`Numeric(20,6)`）、`source='tdx_gbbq'`、`snapshot_sha256`＝当次文件 SHA256；`announced_on`／`source_licence_id`／`raw_payload_id` 留空。PK 含 `snapshot_sha256` → 同一快照重跑幂等，不同快照各占一行。
- **pytdx**（05:50 裁定④）：worker 装**固定版本**，须过 CI `pip-audit` 与 `licenses`；**不内置 1042 个 keys**（`load_pytdx_keys()` `:98-106`）；`licenses` 不过就报 DECIDE，不自行绕。
- **许可**（03:15／05:50 裁定）：原始文件不出本机、不入 Git；本机库里只存派生事件、快照哈希与取得时间。

## 4. ② 新登记入口（`ex_rights`／`daily_bar` 版本行）

表 `app.horizon_input_versions`（`app/db/tables/horizon.py:22-58`）列：`user_id, licence_id, kind, source, scope, code, data_date, source_key, source_version, version_hash, payload, first_seen_at, available_at, computed_at, dependency_ids, transform_version, supersedes_id`。约束：`scope ∈ {per_licence, public, synthetic}`、`(scope='per_licence') = (licence_id IS NOT NULL)`、`kind='calendar' OR code IS NOT NULL`、`version_hash` 64 位小写 hex、`available_at >= first_seen_at`、`available_at >= computed_at`、`kind NOT IN ('adjust_factor','feature') OR computed_at IS NOT NULL`；唯一索引 `(user_id, licence_id, kind, source, code, data_date, source_key, version_hash)`（nulls not distinct）。

- **`ex_rights` 行**：`user_id`＝owner 本人、`scope='public'`、`licence_id=NULL`、`source='tdx_gbbq'`、`data_date=ex_date`、`source_key`＝稳定键 K（第 5 节）、`source_version`＝当次 gbbq 文件 SHA256、`transform_version`＝解码器版本、`dependency_ids='{}'`、`computed_at=NULL`、`first_seen_at=available_at=登记时刻`。
  - 依据：`_dependencies()`（`:134-152`）要求 `user_id`／`_scope(licence_id)`／`code` 匹配、`payload.code == code`、`available_at` 非空；`_legal_source()`（`:127-132`，`:128` 的 `legal` 表）要求 `ex_rights` 的 source ∈ {fake, tdx_gbbq} 且 `(source=='fake') == (scope=='synthetic')` → gbbq 事件取 `public`；`_dependency_scope()`（`:206-208`）按「任一 dep 为 `per_licence`」返回 `per_licence`，与日线 dep 组合后派生行为 `per_licence`，与 `_eligible()`（`adjustments.py:100-101`）一致。
  - `payload` 至少含：`code`、`ex_date`、`snapshot_sha256`（＝K）、`event_snapshot_sha256`、四个数值、`persisted_receipt`、`evidence`（第 8 节）。
- **`daily_bar` 行**：`source='mairui'`、`scope='per_licence'`、`licence_id`＝当前证照、`source_key='none'`（`_eligible()` `adjustments.py:113-114` 硬要求）、`data_date=trade_date`；`payload` 至少含 `code`、`trade_date`、`close`、`adj_type='none'`、`is_final`、`persisted_receipt`（`_raw_closes()` `:161-171` 要求 `adj_type=='none'` 且有 `close`；`_eligible()` `:115-119` 要求与快照 bar 的 `close` 相等且 `is_final`）。字段照现有测试里的造法，实现前只读核一次。
- **`version_hash` 必须与 `_intact()` 同口径**：`adjustments.py:17-21` 按「整行去掉 `id`／`recorded_at`／`version_hash`／`branches` 后 `horizon_hash_v1()`」复算，事件行与日线行都是 dep，会被 `_eligible()`（`:105`）逐条 `_intact(dep)`；算错则一条都冻不上。写入用 `on_conflict_do_nothing`＋`returning`，与 `_store()`（`:269-283`）同形状。
- **不得放宽 `register_version()`**：`kind_source` 拒绝与既有 `test_registration_rejections` 保持不变。

## 5. 事件身份与撤回（沿用 v3 的 10.1，已过复审；补复审第 1 条）

- **稳定键** `K = horizon_hash_v1({"kind": "ex_rights_set", "source": "tdx_gbbq", "code": code})`：64 位小写 hex，与内容无关、跨快照不变、同一码的全部事件共用。
- 事件版本行 `source_key` 与 `payload.snapshot_sha256` **统一写 K**：`_snapshot()`（`:154-159`）要求同一派生行的全部 `ex_rights` dep 共享同一个 64 位 hex 且等于派生行自己的 `payload.snapshot_sha256`（`_check_materials()` `:179-181`）；`_eligible()`（`adjustments.py:108-112`）要求 `source_key == payload.snapshot_sha256` 且 `payload.ex_date == str(data_date)`。
- **逐事件内容摘要** `payload.event_snapshot_sha256 = horizon_hash_v1({code, ex_date, cash_per_share, rights_price, bonus_ratio, rights_ratio})`。
- gbbq 文件哈希**不进** `source_key`／`payload.snapshot_sha256`；它落在 `market.ex_rights_events.snapshot_sha256`、事件行 `source_version` 与 `payload.evidence`（第 8 节）。
- **幂等**：内容不变 → 不重复登记，按 `(code, data_date, source_key=K, event_snapshot_sha256)` 查已有头，命中即复用。
- **更正（内容变、`ex_date` 不变）**：新行同 `source_key`、同 `data_date`、`supersedes_id`＝旧行 → `_heads()`（`:354-362`）的 `revised` 排除旧行；旧因子行因 `_eligible()`（`adjustments.py:120-124`「有行取代本行任一依赖即拒」）对新快照失效；已冻快照不受影响（`frozen_factors()` 只否决不回填）。
- **除权日被更正**：对旧 `ex_date` 写一条**撤回行**（同 `source_key`、同 `data_date`＝旧 ex_date、`supersedes_id`＝旧行、`payload.retracted=true`、保留旧 `event_snapshot_sha256` 与四个数值供审计、`persisted_receipt` 用本次 evidence），再按新 `ex_date` 登记新事件行。
- **事件在后续快照消失**：同法写撤回行。
- **读者最小改动（新增一处）**：`_materials_current()`（`adjustments.py:45-77`）取到 `rights` 后**跳过 `payload.get("retracted") is True` 的事件头**，不计入 `extra`（`:60-62`）。理由：撤回行与旧行同 `(licence_id, source_key, data_date)`，旧行被 `revised` 排除后撤回行成为该三元组的唯一头，不跳过就会被当作「未被本行依赖的额外事件」而永久拒。**不改读者键、不改取代语义。**
- **`_retired_events()`（`:23-43`）不改**：稳定键下 `prior.payload["snapshot_sha256"] != row.payload["snapshot_sha256"]` 恒假 → 恒返回空 → 「窗口内出现未被本行依赖的事件头即拒」是硬约束，调用方必须传全部事件头（第 6 节）。这是刻意保留的严格性，不弱化守卫。

## 6. ③ 派生与 ④ 快照证明

- **调用方**（新增调度或 CLI）必须准备：`trade_dates` 升序去重且覆盖窗口；`ex_rights_version_ids`＝该码在窗口内、截点前可见的**全部事件头**（撤回行永不作 dep）；`daily_bar_version_ids`＝每个事件前一交易日的参考收盘行，加上使 `_require_complete_calendar()`（`:173-177`）成立的窗口内日线行。
- `produce_adjust_factors()`（`:285-341`）自己取 `sha = _snapshot(rows)`（＝K），并把它写进每条 `AdjustmentEvent.snapshot_sha256` 与派生行 `payload.snapshot_sha256`；`compute_adjust_factors()`（`app/ingest/gbbq.py:152-…`）按 `event["snapshot_sha256"] == snapshot_sha256` 选事件 → **调用方不需要、也不得另传 gbbq 文件哈希**。
- 派生行 `source_key='cumulative'`、`data_date=trade_dates[-1]`（`_store()` `:224-283`）→ 每天窗口末日不同、互不取代，第五段问题由第 7 节解决。
- **`integrity_audit` 必须记当次** gbbq 快照 SHA256、回执 id、取得时间、声明记录数、解码器版本（复审第 3 条）；`validate_payload()`（`:91-118`）要求 `algo_audit`／`integrity_audit` 为非空 dict。
- **④ 判据不动**：`_capture()`（`adjustments.py:129-150`）四项（`snapshot_sha256`／`version_id`／`version_hash`／`dependency_ids`）与 `frozen_factors()`（`:174`）不改；**补审计计数**：`_capture()` 吞 `KeyError/ValueError/TypeError/ArithmeticError` 时记一条计数，避免「事件采了但没冻上」静默重演。
- 只对新快照生效，历史日报不回填；登记须早于 `report_bar_cutoff()`（北京 17:30），晚于它的版本当天不可见；`daily_snapshot.py` 调 `freeze()` 前已筛「全部日线来自麦蕊且属当前证照」。

## 7. ⑤ 2305 跨日规则（照规则重写，不复用候选提交）

- **现状**：`_eligible()`（`:83-89`）取 `scope=='per_licence'` 且与窗口相交的可见序列，不是恰好一个就 `return None`；每天派生行的 `data_date`（窗口末日）不同 → 第二天起两个可见序列 → 新快照一个都冻不上**且无报错**。
- **口径**：
  1. 可见序列分两类：**已终结**＝`payload.coverage_end` 是合法日期串且**严格早于**报告锚点 `days[-1]`，**且** `row.available_at < cutoff`（严格早于报告截点可见）；其余与窗口相交的（`af._overlaps()` `:397-402`，覆盖未知一律算相交）为**相交候选**。
  2. 已终结序列单列，不参与「恰好一个」判定；相交候选必须恰好一个，否则 `return None`（保留歧义即拒）。
  3. 其余判据一字不动：`branches == 1`、`data_date <= days[-1]`、`_intact()`、`validate_payload()`、`trade_dates` 完整、dep 逐条校验、依赖被取代即拒、`_materials_current()`。
- **不复用**候选提交 `ds/g-adj-anchor-2305@a62b93c7`（未推送、无 PR；固定头邻域定点 1 处实红；修法只在未提交 WIP；mypy／静态守卫／邻域全集／覆盖／扫描／变异未跑）。实现前置＝把 WIP 的 `available_at < cutoff` 条件并入，并补齐上述未跑验证。
- 已终结序列的「旧包事件核对」在 S1 不需要额外函数：事件行跨日共享且幂等（第 5 节），更正／消失由撤回行＋「依赖被取代即拒」覆盖。实现时若发现仍需按 `event_snapshot_sha256` 核对旧包事件，**报 DECIDE**，不自行加判据。

## 8. 回执：内容寻址 id（更正 06:50 裁定③）

- `persisted_receipt = horizon_hash_v1(evidence)`，`evidence = {gbbq_snapshot_sha256, bytes, obtained_at, declared_records, decoder_version}`；`evidence` 写进**事件版本行 `payload.evidence`**，回执 id 同时写 `payload.persisted_receipt`。
- **不新建表**（07:25 裁定）：ai.1 已逐张核过 `market.master_snapshots`／`market.raw_payloads`／`market.reader_ingest_receipts`／`app.import_batches`＋`app.import_files`，均不适配。
- 读者只要求非空字符串：`_eligible()`（`adjustments.py:104-107`）对每条 dep 要求 `persisted_receipt` 是非空串；派生行自己的 `persisted_receipt` 由 `_store()` 按 `horizon_hash_v1({payload, dependency_ids, computed_at})` 生成——同一内容寻址约定。
- 契约 A0 草案该项按 07:25 裁定定稿，**出处＝本裁定**。

## 9. 测试点（虚构码 999991–999995）

1. 连续两天派生、事件不变 → 第二天新快照仍冻上、四项有值（第 7 节，必加）。
2. 截点才首次出现的旧系列仍拒；截点前一刻已可见则按旧系列退出（第 7 节，必加）。
3. 事件内容被更正 → 旧事件行不再作头、新行作事实、旧因子行对新快照失效、新因子行冻上（第 5 节）。
4. 除权日被更正 → 旧 ex_date 有撤回行、新 ex_date 有新行、撤回行不计入额外事件、新因子行冻上（第 5 节）。
5. 事件在后续快照消失 → 撤回行、旧行不作头、新因子行冻上（第 5 节）。
6. 窗口内出现未被本行依赖的事件头 → 拒（`_retired_events()` 恒空的硬约束，第 5 节）。
7. 新入口能登记 `ex_rights`／`daily_bar` 版本行；`register_version()` 仍拒这两类 kind（既有 `test_registration_rejections` 不回退）。
8. 事件行 `version_hash` 与 `_intact()` 同口径（否则一条都冻不上）；`persisted_receipt`＝`horizon_hash_v1(evidence)` 且 evidence 五项齐；派生行 `integrity_audit` 记当次快照哈希与回执 id。
9. gbbq 整包拒绝仍生效：截断 → `truncated_file`；同码同除权日重复 → `duplicate_event`；不派生、不写版本行、报明确缺口码。
10. 登记晚于 `report_bar_cutoff()` 的版本当天不可见。
11. `_capture()` 吞异常时记审计计数（不静默）。

## 10. 不做／边界

- 不做零事件放行（S2）、不做 G3、不把 `mairui_jnfh` 放进 horizon 版本层（`_legal_source()` 那一行不改）、不改存储模型、不改 `prepare()` 现算、不改 `frozen_factors()` 的「只否决不回填」、不回填历史日报。
- 不调麦蕊、不补采、不改运行树、不清 HALT／STOP、不删数据、不重启服务；证据与文档不含证券代码、价格、持仓、金额、user_id、licence_id、令牌。
- 推 `ds/` 分支、开 draft PR、不自合；作者 mcode，复审由 ai.1 做（按 07:25 裁定排在 `QUOTES-FAIL-RULE-IMPL-1210` 之后）。

## 11. 未验证

1. 真实 gbbq 文件仍未解码（本机与容器都没有 pytdx keys）；`gbbq.map` 内容仍未读。
2. 2305 候选与 WIP 本轮未重跑；本文按规则重写。
3. 修复后 qfq 与外部前复权口径是否一致——无对照数据。
4. `daily_bar` 版本行的字段造法只按读者判据推出，实现前须只读核一次现有测试里的造法；与判据冲突即报 DECIDE。

## 12. 实施顺序与门禁

1. ① 事件落库＋② 登记入口＋③ 调用方 → 2. ⑤ 2305 规则＋撤回行跳过 → 3. 测试点 1–11 → 4. 非作者评审 → 5. CI 全绿后回执编排者合入 → 6. 同步 8080 后 S2 再出方案。
- 任何一步与本文口径冲突（尤其读者键、取代语义、`_retired_events()` 严格性）→ **报 DECIDE，不自行改**。
