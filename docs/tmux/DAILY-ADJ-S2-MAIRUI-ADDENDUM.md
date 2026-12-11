# DAILY-ADJ-S2-MAIRUI-ADDENDUM｜S2 麦蕊双证源分段实施补篇（上篇：覆盖关系＋C1＋C2）｜v3.1

- 抬头：v3.1｜主笔：`ai.4`（在 ai.7 的 v2 上修订）｜待非作者复审：`ai.0`（实证）、`ai.2`（Kimi）
- 基线与配套下篇：`origin/main@42622b5f`（含 `DAILY-ADJ-S2-PLAN.md` v4.1 `#932`、`#936@ce9007f9`、`#937@da5624dc`、`#938@42622b5f`）、取数层 `#939@18718422`（`ingest/adjustment_sources.py:37`）、`DIRECTION` 21:12／21:28 节（选①＋③，选项 A）、`card-v2.1.md`、两席 v2 复核。C3、原 §7 迁移、20 条测试与 U1/U2/U16 见 [`DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3.md`](./DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3.md)。本文引用原方案 v4.1，抬头插入 2 行后，原 L12 起顺移 `+2`。
- **单用户自用许可硬前提（必写进新增／修改模块顶注与契约）**：**本系统为单用户自用（`boliu` 本人一人使用），所有麦蕊原始报文（仅存库内 `market.raw_payloads`／受保护状态卷）及派生复权因子仅在权利人自有系统内自用，严禁向第三方提供、展示或再分发；将来若扩展多用户或对外展示，须先重审许可并获麦蕊书面确认**（麦蕊服务条款 2.1(5)/6.2；套餐至 `2027-09-11`，`PLAN-CAPABILITIES.md:3` 到期日记录冲突 `NV-01` 并列保留）。测试一律只用假出口、临时 PG 与虚构码 `999991–999995`（`.SH/.SZ` 及 `999995.BJ` 负例），零外呼。

---

## 1. 与 `DAILY-ADJ-S2-PLAN.md`（v4.1）的全节覆盖关系表

| 原方案节（v4.1） | 处置 | 覆盖／并存／撤销规则 |
|---|---|---|
| `§0, §1, §10.4–10.5` 目标与完成定义 | **替代主源口径** | 「代码就绪」仍为 `S2-C1→C2→C3` 合入同步；「每天有来源」主源改为**「每天有来源（麦蕊同证双证）」**（`S2-T` 接麦蕊 `jnfh`＋`d/n`＋`d/b`，解除合格沪深标的对 `tdx_gbbq` 空白名单的依赖；`gbbq` 白名单保持空、放行数 0 的结论不动）。不宣称全池 100% 放行，放行率按当日本人 `daily_universe` 全集 `U` 实算 `\|U_pass\| / \|U\|`。 |
| `§2.5, §5.2, §7(26a–d)` S1 现链与 `#937` | **保留不动** | `ingest/horizon_adjust_daily.py`、`horizon_adjust_inputs.py`、`ingest/gbbq.py` 及 `test_daily_adjustment_s1_pg.py` 18 条既有断言一行不改；`#937@da5624dc`（`load_local_key_table`）保持默认关闭，不切 S1 现链。**不写 `gbbq` 跳过帧收集器与 TDX 零事件生产者死路径**，`docs/contracts/multi-source-ingest.md:174` 无需为跳过帧改字。 |
| `§3.2, §3.4, §5.1, §6` 派生行、读者六处与契约 | **扩展为双源白名单** | 派生行 `source_key="cumulative"`、`source_version=K`、`payload.snapshot_sha256=K`、读取开关仅对日报 `_capture` 开放、正式重跑闸门 `_window_gaps` 继续拒、冻结证据五键（`reports/adjustments.py:160-166`）不变；`_legal_source`、`_dependencies` 与 `_zero_events(payload)` 扩为 `{"tdx_gbbq", "mairui_jnfh"}` 双源分支（§2）。`docs/contracts/horizon-inputs-base.md` 随 `S2-C1` 同步双源键表与单用户自用限定。 |
| `§3.3, §3.5, §4.9, §5.3` `#936` 客户端回执 | **降级为可选旁证，不解码** | `#936@ce9007f9` 生成的受保护 `<日>.json`／`observation-<日>.json` 只按元数据（字节数、SHA-256、更新时间）作可选旁证（存在时摘录进审计块，缺失或未更新**不阻断**麦蕊派生），**`S2-C2/S2-T` 不解码客户端 `<日>.gbbq`**（`21:12` 节③）。 |
| `§3.6, §3.7` `_store` 写边界与守卫清单 | **固定锁序、双回执与发布资格** | 观察锁→累计头锁→采时，TDX 原 §3.6 全套比对保留。麦蕊锁内重建两路回执、全验证窗口（含普通窗首边）并重跑零事件对账（§2.3）；收盘派生须取得截点前的提交后可见凭据（§3.3）。旧帧数、客户端回执、跳过帧守卫仅约束 TDX 兼容分支，麦蕊主链使用双证契约。 |
| `§4.5` 撤回次日转（题⑤C） | **扩展至麦蕊包** | 仅对完整合法新包在已核覆盖下界内执行遗漏撤回；按**撤回版本行写入的北京交易日**（非历史 `ex_date`）判 `zero_event_after_retraction` 禁转零事件，下一开市日重验双证通过后可转（§3.2）。 |
| `§4.6, §5.4, §5.6` 原因码与日报八串 | **保留八串与历史归类** | `data_snapshots.items` 六键及既有摘要保持。用构建快照时实际选证和该次候选范围判断历史缺口，冻证继续核现役证照。见下篇 §1。 |
| `§4.7–4.8, §5.5, §10.3` 批量、调度与分包 | **替代 `S2-C2／S2-T` 内核** | PR 顺序保持 **`S2-C1 → S2-C2 → S2-C3 → S2-T`**（四张独立 PR、可独立回退）；`S2-C2` 直接实现麦蕊有事件＋零事件双证生产者与批量入口；`S2-T` 接线 `15:35–17:00` `jnfh` 错峰预取＋`[17:21:00, 17:28:30)` 收盘取数＋派生及提交的 `17:30` 完成硬门（§3.3）。 |
| `§7` 测试矩阵（整节 26 点） | **S1 保留、S2 按映射表替代** | S1 18 条断言与 `26(a–d)` 无证分界原样保留；其余 S2 测试由下篇 `ADDENDUM-C3.md §2.2`（20 条 `C1-T1..C3-T5`）替代，原 26 点逐项保留／替代／撤销对照见下篇 `§2.1`；TDX 自动生产与跳过帧专属测试不进新生产链。 |
| `§8` 非目标与边界 | **撤销 1 条旧禁令，其余保留** | **显式撤销原 `§8`（v4.1 L831）「不把 `mairui_jnfh` 事件放进 horizon 版本层」旧句**——改按本篇 `§2.1` 纳入 `horizon_input_versions(kind="ex_rights", scope="per_licence")`。原 `§8` 的 `produce_adjust_factors()` 原样保留给 S1；新增麦蕊专用逐边派生入口，复用 `_store`（§3.2）。其余边界（不改读者键与五键证明、不放行正式重跑闸门、北交所不补 1、不改 S1 人工单码入口、不引入 `pytdx`、日志不出代码与私密字段）继续有效；「不调麦蕊」仅指方案编写与离线测试，3 次受控样本采证按 `21:28` 节独立代批卡（`#939`）执行。 |
| `§9` 未验证项 | **历史／旁证降级，主链归口下篇** | 原 `§9` 中 TDX 客户端更新时点、部署包定时、本地密钥表与跳过类别价格影响等项降级为历史兼容／可选旁证背景，**不再充当麦蕊主链开闸条件**；麦蕊主链待真调边界统一归口下篇 `ADDENDUM-C3.md §3`（`U1/U2/U16` 三常数位）。 |

---

## 2. `S2-C1` 增量契约：多源真值表、共用依赖验证与固定锁序写边界

### 2.1 `_legal_source`、共用 `_dependencies` 包证校验与按源稳定键 `K`

1. **`_legal_source(row)` 作用域与证照**（`features/horizon_adjust_factors.py:127-132`）：`daily_bar` 接 `fake/mairui`，`ex_rights` 接 `fake/tdx_gbbq/mairui_jnfh`。`fake` 限 `synthetic`、TDX 限 `public`，两者证照为空；`mairui` 和 `mairui_jnfh` 限 `per_licence` 且证照须为 UUID。同步更新原两处禁麦蕊的轻量夹具，明确提供 `licence_id`，校验缺失、空证及错作用域。
2. **稳定身份键 `K` 与有事件 `ex_rights` 版本行载荷（防包修订断链）**：
   - 共用小模块（如 `features/adjust_observation_keys.py`，零 `features → ingest` 反向依赖）提供：
     - `event_key("tdx_gbbq", code, None)`：保持 `horizon_hash_v1({"kind": "ex_rights_set", "source": "tdx_gbbq", "code": code})`（与 `horizon_adjust_inputs.py:50-51` 逐字一致）。
     - `event_key("mairui_jnfh", code, licence_id)`：`horizon_hash_v1({"kind": "ex_rights_set", "source": "mairui_jnfh", "licence_id": licence_id, "code": code})`（强制 `isinstance(licence_id, UUID)`）。
     - `observation_scope_key(user_id, source, code, licence_id)`：`tdx_gbbq` 保持 `:54-55` 原式；`mairui_jnfh` 为 `horizon_hash_v1({"user_id": user_id, "licence_id": licence_id, "source": "mairui_jnfh", "source_key": K_mairui})`。
   - 麦蕊权息行固定 `scope="per_licence"`、`licence_id=active_licence`、`data_date=ev.ex_date`、`source_key=K_mairui`、`source_version=pkg.package_sha256`。行载荷含 `code/ex_date/announced_on`、四项权息、`snapshot_sha256=K_mairui`、`package_sha256`、`event_snapshot_sha256=ev.event_digest`、`raw_payload_id=ev.raw_payload_id`（事件首次规范登记的原始回执）、`package_receipt_id=latest_receipt_id`（本次完整包原始回执）及 `persisted_receipt=horizon_hash_v1(evidence)`。回执 ID 用 UUID 串；撤回行另带 `retracted=True`。同包重传分别保留现有包起源与本次最新回执字段，事件首次原件不重挂。
   - `ingest/adjusted_jnfh_package.py:344` `verify_jnfh_dependency_proof` 兼容取 `pkg_sha = str(payload.get("package_sha256") or payload["snapshot_sha256"])`（既有 `_dep_payload` 单测零改动通过）。
3. **包证校验下沉共用 `_dependencies()` 边界（`features/horizon_adjust_factors.py:134-153`）**：
   - **严禁只在日报 `_eligible` 验包证**（否则会漏掉 `register_version → _dependencies → _store`、`produce_adjust_factors` 及通用 `_event_visibility`）。在 `_dependencies()` 遍历 `rows` 时，凡 `r.kind == "ex_rights" and r.source == "mairui_jnfh"`，强制要求 `licence_id is not None and r.licence_id == licence_id` 且调用同证包证校验器（与 `verify_jnfh_dependency_proof(conn, user_id=user_id, licence_id=licence_id, code=code, payload=r.payload, available_at=r.available_at)` 同逻辑，可置于共用验证层避免循环导入）返回 `True`，否则抛 `ValueError("unverified_jnfh_dependency")`。日报 `_eligible`（`reports/adjustments.py:117`）调 `_dependencies` 自动继承该校验。
   - 所有派生 `adjust_factor/derived` 行（有事件／零事件、双源）共用唯一逻辑头 `(user_id, licence_id, kind="adjust_factor", source="derived", code, data_date=anchor, source_key="cumulative")`，`source_version = payload["snapshot_sha256"] = K`。

### 2.2 读者多源真值表 `_zero_events(payload)` 与读者六处

- **触发分流规则（防有事件行误入零事件真值表）**：有事件麦蕊派生行**不得携带**顶层 `zero_events`、`basis`、`zero_events_source` 任一键，也不写 `integrity_audit.source_attestation`（其审计放 `integrity_audit.evidence` 与 `source_receipt`，同 S1 `horizon_adjust_daily.py:123`）。仅当 `payload` 出现顶层三键之一或 `integrity_audit` 含 `source_attestation` 时，必须通过 `_zero_events(payload)` 且 `ex_rights` 依赖数 `== 0`；四键全缺且 `ex_rights` 依赖 `>= 1` 走事件序列；其余任何残缺或带 `ex_rights` 依赖组合一律抛 `ValueError` 拒绝。
- `_zero_events(payload)` 纯行内双源校验（读者不查 `pipeline_runs`、不读磁盘回执）：
  1. **`"tdx_gbbq"` 分支**：原方案 `§3.4`（v4.1 L249–260）五键与生成／消费窗校验逐字保留。
  2. **`"mairui_jnfh"` 分支**：
     - `zero_events_source` 固定 6 键：`source="mairui_jnfh"`、`package_sha256`、`jnfh_raw_payload_id`、`hfq_span_sha256`、`reconciled_days`、`records_verified=True`。两个摘要为小写 hex64，ID 为 UUID 串，`reconciled_days` 为严格正整数且等于输出 `trade_dates` 长度（不计额外首边）。中间四键与 `integrity_audit.evidence` 逐项相等；后者另含首末日期及非空、排序去重的 `db_raw_payload_ids` 和每笔 `{id,st,et}` 元数据（§2.3）。
     - `integrity_audit.source_attestation` 必含 `basis == "licensed_vendor_dual_proof"`、`trade_date == coverage_end`、`licence_id`（合法 UUID 串，`_check_materials`／`_eligible`／`_store` 均核其等于 `str(row.licence_id)`）、`jnfh_fetched_at`（带时区且落在 `[anchor 03:30+08:00, anchor 17:30+08:00)`）、`bars_final_fetched_at`（带时区且落在 `[anchor 17:10+08:00, anchor 17:30+08:00)`）、`attestation_sha256`（64 位小写 hex）；可选键仅允许 `client_corroboration`（非空字典）。
     - 因子自洽：`factors` 非空、每项 `value == "1"`、日期集合等于 `trade_dates`、`issues == []`、依赖恰为 1 条锚点日 `daily_bar(none)`。
- **读者六处与 `_materials_current`（原方案 `§5.1` 增量）**：
  - `reports/adjustments.py:_materials_current`（`:51-83`）：零事件行从 `zero_events_source["source"]` 取 `source`；查 `[coverage_start, min(coverage_end, anchor)]` 内截至 `cutoff` 可见的同源 `ex_rights` 头（`mairui_jnfh` 限定 `scope=="per_licence"` 且 `licence_id==row.licence_id`）须无分叉且未撤回头为空（零事件行无 `_retired_events` 豁免）；并将锚点日 `min(af._day(p["coverage_end"]), anchor)` 并入 `:76` `preceding` 参考日线核验集，拦截无 `supersedes_id` 的独立 `daily_bar(none)` 分叉头。
  - 读取开关缺省关闭：仅 `reports/adjustments.py:_capture`（`:153`）显式开启；通用 `read_adjustment_factors` 与 `_window_gaps`（`:544`）继续视零事件行为缺口。

### 2.3 `_store` 唯一写入汇点：固定全局锁序、锁后采时与双回执真材料重核

1. **全局唯一锁序（根除 `40P01` 反序死锁）**：
   - S1 与专用生产者均先持按源观察锁再进 `_store`。因此 `_store`（`horizon_adjust_factors.py:226`）必须在 `:238-239` 获取派生逻辑头锁 `pg_advisory_xact_lock(hashtextextended(horizon_hash_v1(logical), 0))` **之前**，先识别本次写入关联的权息源 `obs_source`（零事件取 `zero_events_source["source"]`；有事件 `produced=True` 若含单源 `ex_rights` 依赖则取该 `source`），对非 `fake` 源以同一算法、同 seed `0` **先取 `① 按源观察锁 pg_advisory_xact_lock(hashtextextended(observation_scope_key, 0))`，再取 `② 派生逻辑头锁`**（生产者已持 `①` 时同事务重入零开销；外部直调 `_store(produced=True)` 亦严格走 `① → ②`）。
   - 双锁到手后采 `computed_at = _persisted_at(conn)`。以下截点与发布资格适用于新增的麦蕊有事件及零事件收盘生产，两种均须在双锁后和 INSERT 后用**新读取的**数据库时钟核严格早于 17:30，事务结束前再核一次。原 S1 生产入口和通用登记沿各自既有时点；C1 须同时提供 §3.3 的资格判定和拒用未发布麦蕊行的读侧守卫。
2. **零事件候选在双锁内的全套重核（无回退）**：
   - `produced is True`、`scope == "per_licence"`、`licence_id is not None`、`source_key == "cumulative"`、`source_version == payload["snapshot_sha256"] == K`、`_zero_events(payload)` 通过、唯一依赖行真字段匹配（`kind=="daily_bar"`, `source=="mairui"`, `scope=="per_licence"`, `licence_id==licence_id`, `data_date==coverage_end`, `payload.adj_type=="none"`, `payload.is_final is True`）。
   - **观察与裁决精确筛选及同刻冲突拒绝**：在 `pipeline_runs` 中按 `kind=="daily_batch"`, `step==OBSERVATION_STEP`, `status=="ok"`, `stats["scope_key"].astext==scope_key` 取 `ORDER BY started_at DESC, finished_at DESC, id DESC LIMIT 2`：若无行拒 `zero_event_ruling_missing`；若前两行 `started_at` 相等且 `stats["evidence"]` 不同拒 `snapshot_out_of_order`；按同 `scope_key`、`step=="daily_adjustment.zero_event_ruling"`、`status=="ok"`、`run_date==data_date` 取最新裁决，强制 `latest_obs.id == UUID(ruling.stats["complete_observation_id"])`（防并发新观察 → `zero_event_ruling_stale`），且 `latest_obs.stats["evidence"] == ruling.stats["evidence"] == payload["integrity_audit"]["evidence"]`、参考依赖 `id == rows[0].id`、`licence_id`／`K`／`attestation_sha256`／窗口与 `trade_dates` 摘要全部吻合（`_ruling_mismatch`／`_observation_receipt_mismatch`）。
   - TDX 分支保留原 §3.6 全部核验。麦蕊分支重读同证同码 `200:processed` 的 JNFH 回执，用 §3.1 规范 JSONB 验证正文摘要、重解包和窗口外／内事件，窗口内有实施事件、落窗未实施或日期无法判定即拒；真实获取时刻须等于审计时刻且在 §2.2 时窗内。写守卫终检同源窗口头无分叉、无未撤回头、当日无撤回登记。
   - **d/b 出处**：每次合规取数，在写 HFQ 同一事务向 `pipeline_runs` 追加 `daily_adjustment.db_receipt`（`kind=daily_batch/status=ok`，`stats` 固定 owner、licence、code、st、et、receipt_id、body_hash）；请求范围取闭区间，不从响应行反推。原始行 `endpoint="/hsstock/history/{code}/d/b/"`，`params_hash=horizon_hash_v1({"licence_id":licence,"code":code,"endpoint":endpoint,"st":st.isoformat(),"et":et.isoformat()})`，正文以 §3.1 入库规范形态验摘要，按 §3.1 核响应身份和范围。历史复用须能按已落库行的同证/同日/同价格及 `fetched_at` 找回原始回执和取数范围；缺任一证据视作缺行情证明，原始回执集合不得为空。仍被有效证明引用的合规原始回执走既有 pinned 留存。
   - **共享验证输入**：生产者和锁内守卫用同一对账函数，从权威盘历及上市日重建 §3.2 的 `check_days`，普通窗必须包括 `prev_0`。在同一查询读取所需的同证终值 d/n、d/b，按日期及复权类型固定次序用 `FOR SHARE NOWAIT` 保持到提交，争用导致本次拒产。每个验证日须有唯一指定的原始 d/b 回执；验其端点、证照/代码/区间哈希、正文哈希、获取时刻与该日 HFQ 行逐字段对应。锚点 d/n 的日期、价格、获取时刻须与唯一参考版本一致；两边均核非停牌、正价及终值。适用 §3.2 的每条边及累计容差，真实价格配对若无法对出零事件也拒绝。
   - **共享摘要**：`hfq_span_sha256=horizon_hash_v1({...})`，输入按此形状固定：`{"schema":"s2.mairui.hfq-span.v1","licence_id":licence,"code":code,"coverage_start":start,"coverage_end":anchor,"trade_dates":[...],"pairs":[...]}`。按 `check_days` 升序每项为 `[day,dn_close,dn_pre_close_or_null,dn_fetched_at,db_close,db_fetched_at,db_raw_payload_id,db_body_hash]`；日为 ISO，正价串为无指数、去尾零的十进制（仅去小数尾零），时刻为 UTC 微秒 ISO，ID 为 UUID 串。两路实际时点均不得晚于锁内采样，`bars_final_fetched_at` 为锚点配对两者较晚值。`attestation_sha256` 取 `horizon_hash_v1({"attestation":attestation_fields,"evidence":evidence})`，其中 attestation_fields 为 §2.2 必填字段扣除该摘要，可选本机旁证单独保留。证据、观察、裁决与运行时重算逐项比对。

---

## 3. `S2-C2`（及 `S2-T`）增量契约：麦蕊双证生产者、边对账与截点硬门

### 3.1 `#939` 生产回调、回执升级、换证占键与 `d/b` 准入判据

1. **取数计数与回调**（`MairuiAdjustmentSource`，`#939@18718422`）：标的上限 `cap` 与原始请求预算分开。每批每阶段（预取、收盘）请求预算 `request_cap=200`，测试可向下取值；重锚、分段均消耗新请求配额。一次请求对象持有自己的领取状态，租约失败可按 §3.3 重试，仍未领取。`authorize` 只复核开关、时窗、本人宇宙/证照、暂停等凭据条件，**不以全批已领数拒掉已领取请求**；`begin_attempt` 在获 lease 后、入统一出口前原子领取一次并记尝试，未领取且计数已满才拒（第 N 次可发、第 N+1 次拒）。`receive` 暂存原始字节并在实际收到时采 `clock()`，由 `EgressResult` 决定能否受理；构造函数的 `clock` 与阶段 `deadline` 同用带时区时钟。耗尽后只对仍需外呼的标的记未完成，按码记 `cap_overflow_deferred`，批次 partial。 采证 CLI 与预取默认 `Priority.P2`。收盘取数使用 `P1`，仅在当日日线就绪、例行与 B1 意图均已结束且实获出口租约后发送，发前再次复核。
   - **统一正文与收口**：只处理 HTTP 200 且 `Signal.OK`；严核 JSON（拒重复键、非有限数），用无浮点损失的 Decimal 解析。在同一事务先插入 `raw_payloads(status="200:pending")`（JNFH 用端点模板 `JNFH` 和 `jnfh_params_hash(licence,code)`），以 `RETURNING body::text` 从 **实际 JSONB** 回读，再用 Decimal 复解和 `encode_json` 生成正文摘要、规范包及事件集。写验均消费这份规范形态，涵盖指数值入库被改写（如 `1e2→100`）。保留真实接收时刻，回包不能出日志。
   - **即时外键次序**：取得 pending 原始行 UUID 后，才写绑定该行的规范权息（或经唯一 d/b 写口落行情），最后更新对应行 `body_hash` 与 `status="200:processed"`，一次提交；解析/校验失败只记非 processed 结果，写入阶段异常回滚，不留半套权息或可消费回执。供验证器查历史的已处理行读法兼容旧哈希；保留事件首次原件。
2. **`daily_bars` 换证占键与 `d/b` 行准入（闭合 `market.py:383` 主键约束）**：
   - `market.daily_bars` 主键仅为 `(code, trade_date, adj_type)`；`upsert_mairui_hfq_bar`（`marketdata/daily_bars.py:437, 546-560`）遇异证已有 `none` 或 `hfq` 行恒返 `(None, None)` 且保留旧证行。
   - **禁止换证无效重拉**：拉取前或 `upsert_mairui_hfq_bar` 返 `(None, None)` 时核库内同名主键行——凡存在 `source != "mairui"` 或 `source_licence_id != active_licence` 占住窗口所需日期的 `hfq`（或 `none`），**立即返回稳定原因码 `mairui_hfq_licence_conflict`（日报归 `adjust_no_bars`），严禁触发整窗 `d/b` 重复外呼重拉**（历史 `hfq` 换证迁移不在 `S2-C1～C3` 范围，另单裁定）。
   - **同证重锚自愈**：仅当库内已有 `hfq` 确属同一 `licence_id`，且日常增量请求 `st=prev_open_day, et=anchor` 返回的 `prev_open_day` `hfq` 收盘与库内同证旧值不等、新 `fetched_at > 旧 fetched_at`（满足 `:584-585` 更新条件）时，才执行至多 1 次同证整窗 `[span_start, anchor]` 重拉。
   - **d/b 清洗与配对准入**：每行须有 `code/dm/symbol/secu_code/security` 任一非空身份字段，再用现有 `history_identity_matches(code,row)` 核所有出现的标识（无身份、异码或冲突均拒，路径及落库标签不替代这一关），再核请求内日期、完整正有限 OHLC 及状态。重复日同规范内容去重，冲突整码判 `mairui_hfq_malformed`。对账只认同证同码、非停牌及 `17:10 <= fetched_at <= seen`（下限按该行情日）的 d/n、d/b 正价成对行。开市日停牌或缺配对报 `mairui_hfq_bars_incomplete`；锚点缺最终 d/n 报 `reference_bar_required`。

### 3.2 规范事件集、可撤回边界、对账左沿与首末累计容差公式

1. **写验共用唯一规范事件集（消除 `parsed=1, persisted=2, verified=None`）**：
   - `parse_jnfh_package`（`adjusted_jnfh_package.py:138-151`）对同 `ex_date` 同经济条件（`sdate, give, change, send`）但附加字段不同的行只保留最小 `event_digest` 的 1 条（异经济条件抛 `conflicting dividend event` → `mairui_jnfh_malformed`）。写入 `market.ex_rights_events` 时**必须只写 `parse_jnfh_package` 产出的规范事件元组 `canonical_events`**（收口 `record_jnfh_events` 或新增规范写口），保证 `parsed == persisted == verified`。
2. **观察单调与可撤回日期边界（对齐 S1 `register_rights:148-186`）**：
   - 事务一持 `① 按源观察锁` 核 `_persisted_at(conn) < cutoff`：若当次同证 `200:processed` `jnfh` 回执 `fetched_at` 不在 `[anchor 03:30+08:00, cutoff)` 判 `mairui_jnfh_missing`；若早于库内 `latest_complete_observation.started_at`，或同刻异 `package_sha256`／异 `evidence`，判 `snapshot_out_of_order` 拒写。
   - **遗漏撤回硬门**：只在包验签、规范化、覆盖和未实施异常检查均通过后，按已验证的完整覆盖区间 `[floor_date,anchor]` 重核未实施和无法定位的行后，才撤回该区间内从当次规范集中消失的活跃头。`floor_date` 未知时，空包和非空包均禁止遗漏撤回；包内偶见早期事件只可登记该事件，不能把完整覆盖下界推前。追加撤回行与 `complete_observation` 同在事务一，派生失败仍保留事务一事实。只在区间确认后允许自动化消费省略。
   - **撤回当日禁转基准**：若同证同码存在 `retracted is True` 且 **`available_at.astimezone(BEIJING).date() == anchor`**（按撤回登记交易日，非事件 `ex_date`）的版本行，即使该撤回行已被取代，当日零事件分支必返 `zero_event_after_retraction`。
3. **两条对账路径的左沿、`list_date` 单日窗与不动点前扩**：
   - 先核原始 JNFH 数组中无落入 `[start, anchor]` 的未实施／缺除权日行（`line != "实施"` 或 `cdate in ("--","",None)` 且 `cdate`／`sdate` 落入 `[start, anchor]` → `mairui_jnfh_unimplemented_in_window`），且若 `JNFH_VERIFIED_FLOOR_DATE` 已设而 `start < JNFH_VERIFIED_FLOOR_DATE` 判 `mairui_jnfh_coverage_short`（未设且 `S2-T` 自动批未开闸前，单测可显式注入 `floor_date`）。
   - 初步筛选 `init_selected = [ev for ev in canonical_events if start <= ev.ex_date <= anchor]`：
     - **`init_selected` 为空（零事件路径：`VerifiedEmptyJnfhPackage`＋`reconcile_zero_event_span`）**：
       - 取 `[start, anchor]` 权威盘历完整无洞开市日 `cal_days`（`cal_days[-1] == anchor`，缺洞或空报 `window_calendar_incomplete`），并查 `market.securities.c.list_date`（`market.py:75`）。
       - **上市首日判定**：**仅当 `list_date is not None and cal_days[0] == list_date`** 时无需前序参考日——若 `len(cal_days) == 1`（上市首日单日窗）且 `canonical_events == ()`、当日同证终值 `(none, hfq)` 配齐即放行；若 `len(cal_days) >= 2` 则取 `check_days = cal_days`。
       - **非上市首日硬门**：若 `len(cal_days) == 1`（普通老股单日窗，`list_date is None or cal_days[0] != list_date`），**直接判 `mairui_single_day_window_refused` fail-closed 拒产**；若 `len(cal_days) >= 2`，**强制取盘历中 `< cal_days[0]` 的最近开市日 `prev_0`**（无 `prev_0` 报 `reference_calendar_missing`），令 `check_days = (prev_0, *cal_days)`，**必须配齐 `prev_0` 同证终值 `(none, hfq)` 把 `prev_0 → cal_days[0]` 纳入首边核验**（缺 `prev_0` 配对报 `mairui_hfq_bars_incomplete`，严禁跳过首边！），输出版本行覆盖仍为 `[cal_days[0], anchor]`。
     - **`init_selected` 非空（有事件路径：不动点左扩重筛＋扩 `reconcile_bars`）**：
       - 执行与 S1 `_window`（`horizon_adjust_daily.py:44-55`）同构的不动点循环：`span_start = start`，循环重筛 `selected = [ev for ev in canonical_events if span_start <= ev.ex_date <= anchor]`，取 `prev_0 = max_open_day(< min(ev.ex_date for ev in selected))`（无则 `reference_calendar_missing`），若 `prev_0 < span_start` 则令 `span_start = prev_0` 继续重筛（把前扩带入的左邻事件一并纳入 `selected` 并再前扩 1 日），直至 `span_start < min(ev.ex_date for ev in selected)`（确保首参考日 `span_start` 自身无事件）。
       - 对账序列、`selected`、权息依赖与输出覆盖用同一个不动点窗口。确定 `span_start` 后，对扩展窗口重跑 §3.2 首段盘历、已验证的覆盖下界与未实施坏行守卫；下界不足或日期无法判定时拒绝。早于最终验证窗的事件不进依赖。
4. **逐日单边＋首末累计比双向容差公式（防多亚阈值边同向漂移）**：
   - 单边检查：对 `check_days` 每对相邻日 `(prev_d, cur_d)`，设 `observed_step = (hfq[cur_d]/raw[cur_d]) / (hfq[prev_d]/raw[prev_d])`，对落入 `(prev_d, cur_d]` 的 `selected` 事件按 `(ex_date,event_digest)` 依次调用 `ref_price`，由 `raw[prev_d]` 起算且每笔使用上笔参考价。末笔参考价是 `expected_ref`，`expected_step = raw[prev_d] / expected_ref`（无事件边为 `(1, raw[prev_d])`），要求 `abs(raw[prev_d]/observed_step - expected_ref) <= RECONCILE_TOLERANCE_YUAN`（默认 `0.01 元`；零事件边若 `d/n` 含有效正 `pre_close` 另核 `abs(pre_close[cur_d] - raw[prev_d]) <= RECONCILE_TOLERANCE_YUAN`）。
   - **首末累计**：`R_obs = (hfq[d_m]/raw[d_m]) / (hfq[d_0]/raw[d_0])`。`R_exp` 是上一步**各价格边**的 `expected_step` 的乘积；同一边多个事件依 `(ex_date,event_digest)` 顺序，用前一项得到的参考价接下一项，绝不对各事件重复使用该边初始前收。任一步参考价非正或步长无效即拒，零事件各边理论步长为 1。要求 `abs(raw[d_0]*(R_obs/R_exp)-raw[d_0]) <= tolerance` 且 `abs(raw[d_m]*(R_exp/R_obs)-raw[d_m]) <= tolerance`。单边或累计超差均报 `mairui_reconcile_mismatch`。
5. **将同一逐边结果写成累计因子**：麦蕊有事件生产者在 §2.3 锁序下核实同证包、权息与日线依赖，再调用与对账共用的逐边函数。整个序列对账通过后，**用本次返回的有序理论步长直接造行**：`A[check_days[0]]=1`，每条边 `A[cur_d]=A[prev_d]*expected_step`，逐交易日把 Decimal 以无指数十进制串写入 `payload.factors`。不传调用方构造的步长，不用实测价格比替代理论步长，不再调用 S1 的 `compute_adjust_factors` 重算。按 §2.1 写 K、窗口、版本证据与依赖，调用同一 `_store(..., produced=True)`，随后按 §3.3 发布。零事件沿专用全 1 路径。S1 的 `produce_adjust_factors`／`compute_adjust_factors` 保持原算子及语义，原 §8 的限制适用于该入口。

### 3.3 `17:21:00–17:28:30` 预算、三类出网拒绝映射与事务发布截点边界

- **配额与可注入 `CAP`**：全系统共享 `5,000 单位/分`；`15:35–17:00` 错峰预取 `jnfh`；等 `daily_bars_ready()` 且完成例行与 B1 排空握手后（净窗 `17:21:00–17:28:30` 450 秒）按「持仓优先 → 自选代码升序」跑增量 `d/b` 与本地派生。典型 `M<=30` 全系统同窗 `<=75 单位`（`1.5%`）；上限参数 `cap: int = DAILY_ADJUST_MAIRUI_CAP`（默认 `200`，支持配置／函数入参注入供 5 虚构码测试 `cap=4`），配速 `<=120 次/分`（同窗合计 `<=750 单位`，`15%`）。超出 `cap` 的第 `cap+1..len(U)` 只逐码记 `cap_overflow_deferred`、批量终态 `partial`，**与截止余量均不算全量完成**，验收按全集 `|U_pass|/|U|` 实报。
- **三类发前出网拒绝与在途超时的精确映射**（对齐 `egress.py:230-250, 602-625, 886-940`）：
  1. `single_egress_not_held` 在未获租约时立返，不取 slot、不记领取；收盘取数先查 `routine_close_pending()`，再实际争取 `single_egress` 租约。例行或 B1 未结束以及未获租约共用最多 3 次 0.5 秒短退避，仅在剩余窗口容许时等待。越过截止报 `derivation_outside_cutoff`，截止前耗尽报 `mairui_egress_busy → adjust_proof_missing`。已排队高优先级与其他调度拒绝直接记同一忙码，保留后续逐码机会。
  2. `shared_pause/shared_rate_limited/halt_present` 不重试，停止本批后续外呼并记录 `mairui_rate_or_pause_denied` 或 `halt_present`，日报归 `adjust_proof_missing`。区分未取 slot、已取未记 wire、已预扣但未发送；前者无退槽，后两者由现役出口 settle 释放或退款，调用方不重复结算。已齐材料按既有边界可纯本地派生。 证照的临时出网退避同样记 `mairui_rate_or_pause_denied`，保留有效证照下的本地派生。
  3. `wire_authorization_denied` 在入 wire 前按当前阶段截止复核。到时未发记 `derivation_outside_cutoff` 并停发；窗内复核暂停、撤证、HALT 与例行状态，无法归入具体状态的授权拒绝记 `mairui_egress_busy`。预扣未发由现役 `authorization_refused=True` 退款，0 次 HTTP 发送。真实在途超时与断流跨阶段截止禁重试，结算早于 17:30 记端点 timeout，逾时记截止。
- **派生、提交后可见凭据及读侧资格（C1 定查询与守卫，C2 接生产）**：
  - 麦蕊有／零事件事务二设置本地 `lock_timeout=3s/statement_timeout=5s`。双锁后、INSERT 后、事务退出前均用独立 `clock_timestamp()` 检查早于 17:30。越界回滚事务二的裁决、参考版本和派生行，事务一保持。开闸实测排空预算，可能提前 wire_deadline；定时器和日报独立调度。复核至提交存在跨点窗口。裁定卡 §5 探针 (c) 的慢结算、最终写前越界注入均先于末次时钟检查，仍须回滚并断言事务二物理零新增。若仅 COMMIT 在末次检查后跨点，物理行可能存在但发布资格严格为零，首次迟到冻结也必须排除。两种情形分别验收。
  - 事务二成功后，专用生产者用**独立已提交读事务**按 ID 读取并核对完整派生行，再以**下一条 SQL**采 DB `clock_timestamp()` 得 `seen_committed_at`。只有已读见同一用户/证照/码/锚点、同一 ID 和 hash，且 `available_at <= seen_committed_at < anchor 17:30+08:00`，才追加 `pipeline_runs` 发布凭据。凭据固定 `id=uuid5(version_id,"daily_adjustment.publication")`、`kind="daily_batch"/step="daily_adjustment.publication"/status="ok"/run_date=anchor`、`finished_at=seen_committed_at`，stats 绑定上述身份、ID、hash。只追加，重复同身份沿首条；缺失、失败、迟到、进程中断均不发布，可在截点前重新观察，过点禁止补签。凭据事务即使晚些可见，时间也证明**派生事务**已在截点前提交；凭据尚不可见的快照不补录。
  - 麦蕊派生行写固定 `integrity_audit.publication_policy="mairui_close_v1"`（C1 与源强绑定：有事件取依赖源，零事件取来源字段；缺标记的麦蕊候选拒绝，不能改走旧路径）。共用资格查询要求截至 `eval_cutoff` 可读、发布见证身份与版本精确匹配，且 `seen_committed_at <= eval_cutoff`、严格早于 17:30。以同一查询快照内、`available_at <= eval_cutoff` 的行作版本链节点，**发布资格只筛参与竞争的端点**，不删中间节点。
  - **合格头计算**：按完整逻辑键（owner、licence、kind、source、code、anchor、source_key，nullable 字段用等价比较）从每个合格端点沿 `supersedes_id` 向前追溯，包括无发布见证的节点。在同键且结构有效的链上，可达的其他合格祖先均被取代。无合格后继的端点才是头；未发布行只能连边，不遮住合格祖先、不参与头数。断链、循环、跨键或完整性失败按冲突拒冻；同键两个互不为祖先的合格头是真分叉，继续拒冻。无合格端点就没有合格头。例：A 已发布、B 未发布且取代 A，取 A；C 已发布且取代 B，沿 B 取代 A，只取 C。
  - 日报 `freeze/_eligible` 与 C3 的派生存在性共用上一步头集合（真分叉保留多头供拒冻）。在生成快照时固定头 ID；同快照回读以所存 ID 为上限，一次选定后才做材料复核，迟到候选与见证不改同快照。仅有 TDX 的序列保持既有可见性和取代语义。
