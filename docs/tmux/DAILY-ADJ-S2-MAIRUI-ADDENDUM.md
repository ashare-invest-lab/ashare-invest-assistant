# DAILY-ADJ-S2-MAIRUI-ADDENDUM｜S2 麦蕊双证源分段实施补篇（上篇：覆盖关系＋C1＋C2）｜v2

- 抬头：v2，`2026-12-10 22:59:03 MST`（America/Denver）｜起草：`ai.7`（Gemini 4 Carbon high）｜反证：`ai.2`（Kimi）｜实证评审与编码：`ai.4`
- 基线与配套下篇：`origin/main@42622b5f`（含 `DAILY-ADJ-S2-PLAN.md` v4.1 `#932`、`#936@ce9007f9`、`#937@da5624dc`、`#938@42622b5f`）、取数层 `PR #939@76bb1956`（`ingest/adjustment_sources.py:37`）、`DIRECTION` `21:12`／`21:28` 节（选①＋③，选项 A）、`card-v2.1.md` 及两席评审（`redteam.md` 必改 3＋`review-ai4.md` 隔离 PG 需改 8）。`S2-C3` 日报分类、20 条测试矩阵、原 `§7` 迁移表与 `U1/U2/U16` 待真调三常数位见配套下篇 [`DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3.md`](./DAILY-ADJ-S2-MAIRUI-ADDENDUM-C3.md)。下文引原方案节号按 v4.1（抬头插入 2 行指针后，原 L12 起顺移 `+2`）。
- **单用户自用许可硬前提（必写进新增／修改模块顶注与契约）**：**本系统为单用户自用（`boliu` 本人一人使用），所有麦蕊原始报文（仅存库内 `market.raw_payloads`／受保护状态卷）及派生复权因子仅在权利人自有系统内自用，严禁向第三方提供、展示或再分发；将来若扩展多用户或对外展示，须先重审许可并获麦蕊书面确认**（麦蕊服务条款 2.1(5)/6.2；套餐至 `2027-09-11`，`PLAN-CAPABILITIES.md:3` 到期日记录冲突 `NV-01` 并列保留）。测试一律只用假出口、临时 PG 与虚构码 `999991–999995`（`.SH/.SZ` 及 `999995.BJ` 负例），零外呼。

---

## 1. 与 `DAILY-ADJ-S2-PLAN.md`（v4.1）的全节覆盖关系表

| 原方案节（v4.1） | 处置 | 覆盖／并存／撤销规则 |
|---|---|---|
| `§0, §1, §10.4–10.5` 目标与完成定义 | **替代主源口径** | 「代码就绪」仍为 `S2-C1→C2→C3` 合入同步；「每天有来源」主源改为**「每天有来源（麦蕊同证双证）」**（`S2-T` 接麦蕊 `jnfh`＋`d/n`＋`d/b`，解除合格沪深标的对 `tdx_gbbq` 空白名单的依赖；`gbbq` 白名单保持空、放行数 0 的结论不动）。不宣称全池 100% 放行，放行率按当日本人 `daily_universe` 全集 `U` 实算 `\|U_pass\| / \|U\|`。 |
| `§2.5, §5.2, §7(26a–d)` S1 现链与 `#937` | **保留不动** | `ingest/horizon_adjust_daily.py`、`horizon_adjust_inputs.py`、`ingest/gbbq.py` 及 `test_daily_adjustment_s1_pg.py` 18 条既有断言一行不改；`#937@da5624dc`（`load_local_key_table`）保持默认关闭，不切 S1 现链。**不写 `gbbq` 跳过帧收集器与 TDX 零事件生产者死路径**，`docs/contracts/multi-source-ingest.md:174` 无需为跳过帧改字。 |
| `§3.2, §3.4, §5.1, §6` 派生行、读者六处与契约 | **扩展为双源白名单** | 派生行 `source_key="cumulative"`、`source_version=K`、`payload.snapshot_sha256=K`、读取开关仅对日报 `_capture` 开放、正式重跑闸门 `_window_gaps` 继续拒、冻结证据五键（`reports/adjustments.py:160-166`）不变；`_legal_source`、`_dependencies` 与 `_zero_events(payload)` 扩为 `{"tdx_gbbq", "mairui_jnfh"}` 双源分支（§2）。`docs/contracts/horizon-inputs-base.md` 随 `S2-C1` 同步双源键表与单用户自用限定。 |
| `§3.3, §3.5, §4.9, §5.3` `#936` 客户端回执 | **降级为可选旁证，不解码** | `#936@ce9007f9` 生成的受保护 `<日>.json`／`observation-<日>.json` 只按元数据（字节数、SHA-256、更新时间）作可选旁证（存在时摘录进审计块，缺失或未更新**不阻断**麦蕊派生），**`S2-C2/S2-T` 不解码客户端 `<日>.gbbq`**（`21:12` 节③）。 |
| `§3.6, §3.7` `_store` 写边界与守卫清单 | **扩展固定锁序与双回执重核** | 固定全局锁序「先按源观察锁、再派生逻辑头锁、双锁到手后采时」（消除 `40P01`）；TDX 分支保留原 `§3.6` 全套比对，麦蕊分支锁内复验 `jnfh` 正文验签无窗内事件与 `d/b` 配对摘要（§2.3）。原 `§3.7` 中 TDX 帧数／客户端回执／C 守卫跳过帧仅约束 `tdx_gbbq` 兼容分支，麦蕊主链改由双回执验签＋双序列边对账守卫替代。 |
| `§4.5` 撤回次日转（题⑤C） | **扩展至麦蕊包** | 仅对完整合法新包在已核覆盖下界内执行遗漏撤回；按**撤回版本行写入的北京交易日**（非历史 `ex_date`）判 `zero_event_after_retraction` 禁转零事件，下一开市日重验双证通过后可转（§3.2）。 |
| `§4.6, §5.4, §5.6` 原因码与日报八串 | **保留八串框架、扩历史证照锚定** | 不改 `data_snapshots.items` 顶层 6 键与 `GapReason`；按快照不可变 `created_at` 锚定历史分类证照与截点，钉死 0–8 唯一冲突顺位与严分拒产／拒冻（见下篇 `ADDENDUM-C3.md §1`）。 |
| `§4.7–4.8, §5.5, §10.3` 批量、调度与分包 | **替代 `S2-C2／S2-T` 内核** | PR 顺序保持 **`S2-C1 → S2-C2 → S2-C3 → S2-T`**（四张独立 PR、可独立回退）；`S2-C2` 直接实现麦蕊有事件＋零事件双证生产者与批量入口；`S2-T` 接线 `15:35–17:00` `jnfh` 错峰预取＋`[17:15, 17:28:30]` 收盘派生＋`17:30` 完成硬门（§3.3）。 |
| `§7` 测试矩阵（整节 26 点） | **S1 保留、S2 按映射表替代** | S1 18 条断言与 `26(a–d)` 无证分界原样保留；其余 S2 测试由下篇 `ADDENDUM-C3.md §2.2`（20 条 `C1-T1..C3-T5`）替代，原 26 点逐项保留／替代／撤销对照见下篇 `§2.1`；TDX 自动生产与跳过帧专属测试不进新生产链。 |
| `§8` 非目标与边界 | **撤销 1 条旧禁令，其余保留** | **显式撤销原 `§8`（v4.1 L831）「不把 `mairui_jnfh` 事件放进 horizon 版本层」旧句**——改按本篇 `§2.1` 纳入 `horizon_input_versions(kind="ex_rights", scope="per_licence")`。原 `§8` 其余边界（不改读者键与五键证明、不放行正式重跑闸门、北交所不补 1、不改 S1 人工单码入口、不引入 `pytdx`、日志不出代码与私密字段）继续有效；「不调麦蕊」仅指方案编写与离线测试，3 次受控样本采证按 `21:28` 节独立代批卡（`#939`）执行。 |
| `§9` 未验证项 | **历史／旁证降级，主链归口下篇** | 原 `§9` 中 TDX 客户端更新时点、部署包定时、本地密钥表与跳过类别价格影响等项降级为历史兼容／可选旁证背景，**不再充当麦蕊主链开闸条件**；麦蕊主链待真调边界统一归口下篇 `ADDENDUM-C3.md §3`（`U1/U2/U16` 三常数位）。 |

---

## 2. `S2-C1` 增量契约：多源真值表、共用依赖验证与固定锁序写边界

### 2.1 `_legal_source`、共用 `_dependencies` 包证校验与按源稳定键 `K`

1. **`_legal_source(row)` 作用域与 `licence_id` 规则（`features/horizon_adjust_factors.py:127-132`）**：
   - `legal = {"daily_bar": ("fake", "mairui"), "ex_rights": ("fake", "tdx_gbbq", "mairui_jnfh")}`。
   - 作用域强绑定：`fake` 必为 `scope == "synthetic"`；`tdx_gbbq` 必为 `scope == "public"`（若对象含 `licence_id` 属性须为 `None`）；`mairui` 与 **`mairui_jnfh` 必为 `scope == "per_licence"`**。对轻量测试替身（如 `test_adj_factors_p1_base_pg.py:241` `_Row`、`test_adjusted_jnfh_package_pg.py:122` `SimpleNamespace`）用 `lic = getattr(row, "licence_id", _MISSING)`：当属性存在时，`per_licence` 行必须满足 `isinstance(lic, UUID)`（`None` 判 `False`）；属性未提供时仅核三元组。同步更新上述两处旧 `False` 断言为 `True`，并补齐带 `UUID` 正例、`licence_id=None`／`"public"`／`"synthetic"` 负例。
2. **稳定身份键 `K` 与有事件 `ex_rights` 版本行载荷（防包修订断链）**：
   - 共用小模块（如 `features/adjust_observation_keys.py`，零 `features → ingest` 反向依赖）提供：
     - `event_key("tdx_gbbq", code, None)`：保持 `horizon_hash_v1({"kind": "ex_rights_set", "source": "tdx_gbbq", "code": code})`（与 `horizon_adjust_inputs.py:50-51` 逐字一致）。
     - `event_key("mairui_jnfh", code, licence_id)`：`horizon_hash_v1({"kind": "ex_rights_set", "source": "mairui_jnfh", "licence_id": licence_id, "code": code})`（强制 `isinstance(licence_id, UUID)`）。
     - `observation_scope_key(user_id, source, code, licence_id)`：`tdx_gbbq` 保持 `:54-55` 原式；`mairui_jnfh` 为 `horizon_hash_v1({"user_id": user_id, "licence_id": licence_id, "source": "mairui_jnfh", "source_key": K_mairui})`。
   - `mairui_jnfh` 的 `horizon_input_versions(kind="ex_rights")` 行：固定 `scope="per_licence"`、`licence_id=active_licence`、`data_date=ev.ex_date`、`source_key=K_mairui`、`source_version=pkg.package_sha256`；`payload` 必含 `code`、`ex_date`、`announced_on`、`cash_per_share`、`bonus_ratio`、`rights_price`、`rights_ratio`、`snapshot_sha256: K_mairui`、`package_sha256: pkg.package_sha256`、`event_snapshot_sha256: ev.event_digest`、**`raw_payload_id: str(ev.raw_payload_id)`（首次观测到该规范事件的原始回执 `origin_id`，`adjusted_jnfh_package.py:248-254,308`）**、**`package_receipt_id: str(latest_receipt_id)`（当次完整包最新回执 ID，同包重传时 `origin_fetched <= pkg_fetched`）**、以及非空 **`persisted_receipt: horizon_hash_v1(evidence)`**（满足 `reports/adjustments.py:121-125` 强制检查；撤回行另带 `"retracted": True`）。
   - `ingest/adjusted_jnfh_package.py:344` `verify_jnfh_dependency_proof` 兼容取 `pkg_sha = str(payload.get("package_sha256") or payload["snapshot_sha256"])`（既有 `_dep_payload` 单测零改动通过）。
3. **包证校验下沉共用 `_dependencies()` 边界（`features/horizon_adjust_factors.py:134-153`）**：
   - **严禁只在日报 `_eligible` 验包证**（否则会漏掉 `register_version → _dependencies → _store`、`produce_adjust_factors` 及通用 `_event_visibility`）。在 `_dependencies()` 遍历 `rows` 时，凡 `r.kind == "ex_rights" and r.source == "mairui_jnfh"`，强制要求 `licence_id is not None and r.licence_id == licence_id` 且调用同证包证校验器（与 `verify_jnfh_dependency_proof(conn, user_id=user_id, licence_id=licence_id, code=code, payload=r.payload, available_at=r.available_at)` 同逻辑，可置于共用验证层避免循环导入）返回 `True`，否则抛 `ValueError("unverified_jnfh_dependency")`。日报 `_eligible`（`reports/adjustments.py:117`）调 `_dependencies` 自动继承该校验。
   - 所有派生 `adjust_factor/derived` 行（有事件／零事件、双源）共用唯一逻辑头 `(user_id, licence_id, kind="adjust_factor", source="derived", code, data_date=anchor, source_key="cumulative")`，`source_version = payload["snapshot_sha256"] = K`。

### 2.2 读者多源真值表 `_zero_events(payload)` 与读者六处

- **触发分流规则（防有事件行误入零事件真值表）**：有事件麦蕊派生行**不得携带**顶层 `zero_events`、`basis`、`zero_events_source` 任一键，也不写 `integrity_audit.source_attestation`（其审计放 `integrity_audit.evidence` 与 `source_receipt`，同 S1 `horizon_adjust_daily.py:123`）。仅当 `payload` 出现顶层三键之一或 `integrity_audit` 含 `source_attestation` 时，必须通过 `_zero_events(payload)` 且 `ex_rights` 依赖数 `== 0`；四键全缺且 `ex_rights` 依赖 `>= 1` 走事件序列；其余任何残缺或带 `ex_rights` 依赖组合一律抛 `ValueError` 拒绝。
- `_zero_events(payload)` 纯行内双源校验（读者不查 `pipeline_runs`、不读磁盘回执）：
  1. **`"tdx_gbbq"` 分支**：原方案 `§3.4`（v4.1 L249–260）五键与生成／消费窗校验逐字保留。
  2. **`"mairui_jnfh"` 分支**：
     - `zero_events_source` 必含且仅含 6 键：`source == "mairui_jnfh"`、`package_sha256`（64 位小写 hex）、`jnfh_raw_payload_id`（合法 UUID 串）、`hfq_span_sha256`（64 位小写 hex）、`reconciled_days`（整数且 `== len(payload["trade_dates"]) >= 1`）、`records_verified is True`；其中 **`package_sha256`、`jnfh_raw_payload_id`、`hfq_span_sha256`、`reconciled_days` 四项**必须与 `integrity_audit.evidence` 同名字段逐字相等，且 `evidence` 另含 `db_raw_payload_ids`（非空或空数组，元素均为合法 UUID 串并升序去重）、`coverage_start == payload["coverage_start"]`、`coverage_end == payload["coverage_end"]`。
     - `integrity_audit.source_attestation` 必含 `basis == "licensed_vendor_dual_proof"`、`trade_date == coverage_end`、`licence_id`（合法 UUID 串，`_check_materials`／`_eligible`／`_store` 均核其等于 `str(row.licence_id)`）、`jnfh_fetched_at`（带时区且落在 `[anchor 03:30+08:00, anchor 17:30+08:00)`）、`bars_final_fetched_at`（带时区且落在 `[anchor 17:10+08:00, anchor 17:30+08:00)`）、`attestation_sha256`（64 位小写 hex）；可选键仅允许 `client_corroboration`（非空字典）。
     - 因子自洽：`factors` 非空、每项 `value == "1"`、日期集合等于 `trade_dates`、`issues == []`、依赖恰为 1 条锚点日 `daily_bar(none)`。
- **读者六处与 `_materials_current`（原方案 `§5.1` 增量）**：
  - `reports/adjustments.py:_materials_current`（`:51-83`）：零事件行从 `zero_events_source["source"]` 取 `source`；查 `[coverage_start, min(coverage_end, anchor)]` 内截至 `cutoff` 可见的同源 `ex_rights` 头（`mairui_jnfh` 限定 `scope=="per_licence"` 且 `licence_id==row.licence_id`）须无分叉且未撤回头为空（零事件行无 `_retired_events` 豁免）；并将锚点日 `min(af._day(p["coverage_end"]), anchor)` 并入 `:76` `preceding` 参考日线核验集，拦截无 `supersedes_id` 的独立 `daily_bar(none)` 分叉头。
  - 读取开关缺省关闭：仅 `reports/adjustments.py:_capture`（`:153`）显式开启；通用 `read_adjustment_factors` 与 `_window_gaps`（`:544`）继续视零事件行为缺口。

### 2.3 `_store` 唯一写入汇点：固定全局锁序、锁后采时与双回执真材料重核

1. **全局唯一锁序（根除 `40P01` 反序死锁）**：
   - S1 与专用生产者均先持按源观察锁再进 `_store`。因此 `_store`（`horizon_adjust_factors.py:226`）必须在 `:238-239` 获取派生逻辑头锁 `pg_advisory_xact_lock(hashtextextended(horizon_hash_v1(logical), 0))` **之前**，先识别本次写入关联的权息源 `obs_source`（零事件取 `zero_events_source["source"]`；有事件 `produced=True` 若含单源 `ex_rights` 依赖则取该 `source`），对非 `fake` 源以同一算法、同 seed `0` **先取 `① 按源观察锁 pg_advisory_xact_lock(hashtextextended(observation_scope_key, 0))`，再取 `② 派生逻辑头锁`**（生产者已持 `①` 时同事务重入零开销；外部直调 `_store(produced=True)` 亦严格走 `① → ②`）。
   - **双锁到手后采时与有事件／零事件统一 `17:30` 门禁**：`computed_at = _persisted_at(conn)` 必须在 `①`、`②` 两把锁全部获取**之后**读取；凡 `produced=True` 且非 `synthetic` 作用域（**同时覆盖有事件与零事件两条生产路径**），强制在双锁后、`INSERT` 写出后双重核验 `computed_at < datetime.combine(data_date, time(17, 30), BEIJING)`（越界抛 `derivation_outside_cutoff` 回滚）。
2. **零事件候选在双锁内的全套重核（无回退）**：
   - `produced is True`、`scope == "per_licence"`、`licence_id is not None`、`source_key == "cumulative"`、`source_version == payload["snapshot_sha256"] == K`、`_zero_events(payload)` 通过、唯一依赖行真字段匹配（`kind=="daily_bar"`, `source=="mairui"`, `scope=="per_licence"`, `licence_id==licence_id`, `data_date==coverage_end`, `payload.adj_type=="none"`, `payload.is_final is True`）。
   - **观察与裁决精确筛选及同刻冲突拒绝**：在 `pipeline_runs` 中按 `kind=="daily_batch"`, `step==OBSERVATION_STEP`, `status=="ok"`, `stats["scope_key"].astext==scope_key` 取 `ORDER BY started_at DESC, finished_at DESC, id DESC LIMIT 2`：若无行拒 `zero_event_ruling_missing`；若前两行 `started_at` 相等且 `stats["evidence"]` 不同拒 `snapshot_out_of_order`；按同 `scope_key`、`step=="daily_adjustment.zero_event_ruling"`、`status=="ok"`、`run_date==data_date` 取最新裁决，强制 `latest_obs.id == UUID(ruling.stats["complete_observation_id"])`（防并发新观察 → `zero_event_ruling_stale`），且 `latest_obs.stats["evidence"] == ruling.stats["evidence"] == payload["integrity_audit"]["evidence"]`、参考依赖 `id == rows[0].id`、`licence_id`／`K`／`attestation_sha256`／窗口与 `trade_dates` 摘要全部吻合（`_ruling_mismatch`／`_observation_receipt_mismatch`）。
   - **按源真实材料重核**：`tdx_gbbq` 分支保留原方案 `§3.6` 全部核对；`mairui_jnfh` 分支在锁内实读 `market.raw_payloads` 的 `jnfh_raw_payload_id`（同证同码、`status=="200:processed"`、`fetched_at <= computed_at`）并**当场调 `decode_verified_receipt` 复验正文签名**，确认解出 `dec_pkg_sha == package_sha256`、窗口 `[coverage_start, coverage_end]` 内无已实施事件且原始 JSON 无落窗未实施行；若 `db_raw_payload_ids` 非空则逐条核 `raw_payloads` 存在同证 `200:processed` `d/b` 回执且 `fetched_at <= computed_at`，并从 `market.daily_bars` 重算 `trade_dates` 上同证终值 `(none, hfq)` 配对摘要核等于 `hfq_span_sha256`；最后重查 `[coverage_start, coverage_end]` 内同源未撤回 `ex_rights` 头为空（`zero_event_active_head`）且当日无撤回写入（`zero_event_after_retraction`）。

---

## 3. `S2-C2`（及 `S2-T`）增量契约：麦蕊双证生产者、边对账与截点硬门

### 3.1 `#939` 生产回调、回执升级、换证占键与 `d/b` 准入判据

1. **`MairuiAdjustmentSource`（`ingest/adjustment_sources.py:37`）生产四回调与 `200:processed` 升级**：
   - `authorize`：核生产开关开启、当前 `< deadline`（预取窗 `17:00:00`，收盘窗 `17:28:30`）、`code in daily_universe(conn, owner, anchor)` 且本批已发起外呼数 `< cap`；`begin_attempt`：累加本批外呼尝试统计（不写采证 CLI 一次性锁文件）；`receive(raw_bytes)`：暂存原始响应体字节与 `fetched_at = clock()`（不拼入 URL／许可串）。
   - **`JNFH` 规范落库**：仅当 `EgressResult(status=200, signal=Signal.OK)` 时，按 `json.loads(raw_bytes, parse_float=Decimal)` 解析，以 `endpoint=JNFH`（`"/hscp/jnfh/{code}/"`）、`params_hash=jnfh_params_hash(licence, code)`（`adjusted_jnfh_package.py:55`）、规范文本 `body_text=encode_json(parsed_body)` 与 **`body_hash=sha256_hex(body_text)`**（与 `decode_verified_receipt:177-180` 严格互逆）调 `parse_jnfh_package` 校验并按**同一规范事件集**写入 `ex_rights_events` 成功后，才落 `raw_payloads(status="200:processed")`；解析或校验失败记 `"200:malformed"` 并返 `mairui_jnfh_malformed`。
2. **`daily_bars` 换证占键与 `d/b` 行准入（闭合 `market.py:383` 主键约束）**：
   - `market.daily_bars` 主键仅为 `(code, trade_date, adj_type)`；`upsert_mairui_hfq_bar`（`marketdata/daily_bars.py:437, 546-560`）遇异证已有 `none` 或 `hfq` 行恒返 `(None, None)` 且保留旧证行。
   - **禁止换证无效重拉**：拉取前或 `upsert_mairui_hfq_bar` 返 `(None, None)` 时核库内同名主键行——凡存在 `source != "mairui"` 或 `source_licence_id != active_licence` 占住窗口所需日期的 `hfq`（或 `none`），**立即返回稳定原因码 `mairui_hfq_licence_conflict`（日报归 `adjust_no_bars`），严禁触发整窗 `d/b` 重复外呼重拉**（历史 `hfq` 换证迁移不在 `S2-C1～C3` 范围，另单裁定）。
   - **同证重锚自愈**：仅当库内已有 `hfq` 确属同一 `licence_id`，且日常增量请求 `st=prev_open_day, et=anchor` 返回的 `prev_open_day` `hfq` 收盘与库内同证旧值不等、新 `fetched_at > 旧 fetched_at`（满足 `:584-585` 更新条件）时，才执行至多 1 次同证整窗 `[span_start, anchor]` 重拉。
   - **`d/b` 清洗与配对准入**：单次 `hs_history_db` 响应内逐行须 OHLC 齐全、正有限 `Decimal`（`close > 0`）、日期在 `[st, et]` 内；同响应出现重复 `trade_date` 且值不一致判 `mairui_hfq_malformed`（归 `adjust_proof_missing`）整码拒写。对账配对只认 `source=="mairui"`、`source_licence_id==licence`、`is_suspended is False`、`close > 0`、`final_daily_bar_clause(trade_date, fetched_at)`（`>= 17:10`）且 `fetched_at <= seen` 的 `(none, hfq)` 成对行；窗口内开市日停牌或无正价终值统一判 `mairui_hfq_bars_incomplete`（锚点日缺 `none` 判 `reference_bar_required`）。

### 3.2 规范事件集、可撤回边界、对账左沿与首末累计容差公式

1. **写验共用唯一规范事件集（消除 `parsed=1, persisted=2, verified=None`）**：
   - `parse_jnfh_package`（`adjusted_jnfh_package.py:138-151`）对同 `ex_date` 同经济条件（`sdate, give, change, send`）但附加字段不同的行只保留最小 `event_digest` 的 1 条（异经济条件抛 `conflicting dividend event` → `mairui_jnfh_malformed`）。写入 `market.ex_rights_events` 时**必须只写 `parse_jnfh_package` 产出的规范事件元组 `canonical_events`**（收口 `record_jnfh_events` 或新增规范写口），保证 `parsed == persisted == verified`。
2. **观察单调与可撤回日期边界（对齐 S1 `register_rights:148-186`）**：
   - 事务一持 `① 按源观察锁` 核 `_persisted_at(conn) < cutoff`：若当次同证 `200:processed` `jnfh` 回执 `fetched_at` 不在 `[anchor 03:30+08:00, cutoff)` 判 `mairui_jnfh_missing`；若早于库内 `latest_complete_observation.started_at`，或同刻异 `package_sha256`／异 `evidence`，判 `snapshot_out_of_order` 拒写。
   - **遗漏撤回硬门**：仅当完整包合法且已确定有效覆盖下界 `floor_date`（`JNFH_VERIFIED_FLOOR_DATE` 非空时取该值，包非空时取 `min(floor_date, min_pkg_ex_date)`；**`floor_date is None` 时空包严禁撤回任何历史头，覆盖下界之外或日期不明的头亦永不凭遗漏撤回**），对库内 `ex_date >= effective_floor` 且不在 `canonical_events` 中的旧未撤回 `mairui_jnfh` 版本头追加 `"retracted": True` 版本行，再写 `complete_observation` 并提交事务一（即便事务二随后拒产，事务一已提交的撤回与观察仍持久可重读）。
   - **撤回当日禁转基准**：凡该码存在 `retracted is True` 且 **`available_at.astimezone(BEIJING).date() == anchor`**（按撤回登记交易日，非事件 `ex_date`）的版本头，当日零事件分支必返 `zero_event_after_retraction`。
3. **两条对账路径的左沿、`list_date` 单日窗与不动点前扩**：
   - 先核原始 JNFH 数组中无落入 `[start, anchor]` 的未实施／缺除权日行（`line != "实施"` 或 `cdate in ("--","",None)` 且 `cdate`／`sdate` 落入 `[start, anchor]` → `mairui_jnfh_unimplemented_in_window`），且若 `JNFH_VERIFIED_FLOOR_DATE` 已设而 `start < JNFH_VERIFIED_FLOOR_DATE` 判 `mairui_jnfh_coverage_short`（未设且 `S2-T` 自动批未开闸前，单测可显式注入 `floor_date`）。
   - 初步筛选 `init_selected = [ev for ev in canonical_events if start <= ev.ex_date <= anchor]`：
     - **`init_selected` 为空（零事件路径：`VerifiedEmptyJnfhPackage`＋`reconcile_zero_event_span`）**：
       - 取 `[start, anchor]` 权威盘历完整无洞开市日 `cal_days`（`cal_days[-1] == anchor`，缺洞或空报 `window_calendar_incomplete`），并查 `market.securities.c.list_date`（`market.py:75`）。
       - **上市首日判定**：**仅当 `list_date is not None and cal_days[0] == list_date`** 时无需前序参考日——若 `len(cal_days) == 1`（上市首日单日窗）且 `canonical_events == ()`、当日同证终值 `(none, hfq)` 配齐即放行；若 `len(cal_days) >= 2` 则取 `check_days = cal_days`。
       - **非上市首日硬门**：若 `len(cal_days) == 1`（普通老股单日窗，`list_date is None or cal_days[0] != list_date`），**直接判 `mairui_single_day_window_refused` fail-closed 拒产**；若 `len(cal_days) >= 2`，**强制取盘历中 `< cal_days[0]` 的最近开市日 `prev_0`**（无 `prev_0` 报 `reference_calendar_missing`），令 `check_days = (prev_0, *cal_days)`，**必须配齐 `prev_0` 同证终值 `(none, hfq)` 把 `prev_0 → cal_days[0]` 纳入首边核验**（缺 `prev_0` 配对报 `mairui_hfq_bars_incomplete`，严禁跳过首边！），输出版本行覆盖仍为 `[cal_days[0], anchor]`。
     - **`init_selected` 非空（有事件路径：不动点左扩重筛＋扩 `reconcile_bars`）**：
       - 执行与 S1 `_window`（`horizon_adjust_daily.py:44-55`）同构的不动点循环：`span_start = start`，循环重筛 `selected = [ev for ev in canonical_events if span_start <= ev.ex_date <= anchor]`，取 `prev_0 = max_open_day(< min(ev.ex_date for ev in selected))`（无则 `reference_calendar_missing`），若 `prev_0 < span_start` 则令 `span_start = prev_0` 继续重筛（把前扩带入的左邻事件一并纳入 `selected` 并再前扩 1 日），直至 `span_start < min(ev.ex_date for ev in selected)`（确保首参考日 `span_start` 自身无事件）。
       - 对账序列 `check_days = cal_days(span_start..anchor)`、对账有效事件 `selected`、登记并传入 `produce_adjust_factors` 的 `ex_rights_version_ids`、以及产出版本行的 `[coverage_start=span_start, coverage_end=anchor]` **四者完全同一**；`< span_start` 的更早历史事件不进 `selected`，只定 `span_start` 初始 `hfq/raw` 基准比。
4. **逐日单边＋首末累计比双向容差公式（防多亚阈值边同向漂移）**：
   - 单边检查：对 `check_days` 每对相邻日 `(prev_d, cur_d)`，设 `observed_step = (hfq[cur_d]/raw[cur_d]) / (hfq[prev_d]/raw[prev_d])`，按落入 `(prev_d, cur_d]` 的 `selected` 事件以 `ref_price` 连乘得 `(expected_step, expected_ref)`（无事件边为 `(1, raw[prev_d])`），要求 `abs(raw[prev_d]/observed_step - expected_ref) <= RECONCILE_TOLERANCE_YUAN`（默认 `0.01 元`；零事件边若 `d/n` 含有效正 `pre_close` 另核 `abs(pre_close[cur_d] - raw[prev_d]) <= RECONCILE_TOLERANCE_YUAN`）。
   - **首末累计比检查**（`d_0 = check_days[0], d_m = check_days[-1]`）：设首末观测累计比 `R_obs = (hfq[d_m]/raw[d_m]) / (hfq[d_0]/raw[d_0])`，理论累计乘积 `R_exp = ∏_{e ∈ selected} (raw[prev(e)] / ref_price(raw[prev(e)], e))`（零事件 `R_exp = Decimal(1)`），强制同时满足 **`abs(raw[d_0] * (R_obs / R_exp) - raw[d_0]) <= RECONCILE_TOLERANCE_YUAN`** 与 **`abs(raw[d_m] * (R_exp / R_obs) - raw[d_m]) <= RECONCILE_TOLERANCE_YUAN`**；单边或首末任一超差均判 `mairui_reconcile_mismatch` 拒产。

### 3.3 `17:20–17:28:30` 预算、三类出网拒绝映射与事务发布截点边界

- **配额与可注入 `CAP`**：全系统共享 `5,000 单位/分`；`15:35–17:00` 错峰预取 `jnfh`；`17:15` 等 `daily_bars_ready()` 后（净窗 `17:20–17:28:30` 510 秒）按「持仓优先 → 自选代码升序」跑增量 `d/b` 与本地派生。典型 `M<=30` 全系统同窗 `<=75 单位`（`1.5%`）；上限参数 `cap: int = DAILY_ADJUST_MAIRUI_CAP`（默认 `200`，支持配置／函数入参注入供 5 虚构码测试 `cap=4`），配速 `<=120 次/分`（同窗合计 `<=750 单位`，`15%`）。超出 `cap` 的第 `cap+1..len(U)` 只逐码记 `cap_overflow_deferred`、批量终态 `partial`，**与截止余量均不算全量完成**，验收按全集 `|U_pass|/|U|` 实报。
- **三类发前出网拒绝与在途超时的精确映射**（对齐 `egress.py:230-250, 602-625, 886-940`）：
  1. `single_egress_not_held`（`pg_try_advisory_lock` 非阻塞未获租约，不会排队到 `at_wire`）：仅在 `clock() < 17:28:30` 内允许最多 3 次 `0.5s` 短退避重试；重试跨 `>= 17:28:30` 记 `derivation_outside_cutoff`（停后续外呼），`< 17:28:30` 耗尽仍未获锁记 `mairui_egress_busy`（归 `adjust_no_bars`／`adjust_proof_missing`）。
  2. `shared_pause`／`shared_rate_limited`／`halt_present`：**不重试、未预扣槽位故无退槽动作**，记 `mairui_rate_or_pause_denied`／`halt_present`（归 `adjust_proof_missing`）并停本批后续外呼（库内双证已齐的码仍可纯本地派生）。
  3. `wire_authorization_denied`（已在 `pacing` 预扣 `slot` 并睡眠等待后醒来达 `clock() >= 17:28:30`）：`at_wire()` 拒发并由 `:930-940`（`authorization_refused=True`）**退回已预扣槽位**，立即停后续外呼，本码与余下需外呼码记 `derivation_outside_cutoff`。
  4. 已上链在途 `20s` socket 超时／断流（`:314,318,335,371-373` `WireNetworkError`／`IncompleteResponseError`）：跨 `17:28:30` 禁重试；结算完 `< 17:30:00` 记 `mairui_upstream_timeout_db` 或 `mairui_upstream_timeout_jnfh`，`>= 17:30:00` 记 `derivation_outside_cutoff`。
- **派生事务截点与跨点提交可见性边界（有事件与零事件统一执行）**：
  - 派生事务（事务二）开头执行 `SET LOCAL lock_timeout = '3s'; SET LOCAL statement_timeout = '5s'`，并在**双锁到手后、`_store` `INSERT` 后、`COMMIT` 退出前最后一句**（同 S1 `horizon_adjust_daily.py:125`）三次复核 `_persisted_at(conn) < 17:30:00`；越界回滚**仅撤销事务二内的 `zero_event_ruling` 与 `adjust_factor` 行**（事务一已提交的回执／观察／撤回保留），记 `derivation_outside_cutoff`。开闸前实测 `max_drain_budget` 校验 90 秒排空缓冲，超则前移 `wire_deadline <= 17:30:00 - max_drain_budget`。
  - **跨点 `COMMIT` 与日报隔离保证**：PG 下末次检查通过后至 `COMMIT` 完成存在毫秒级系统调用窗口（不作不切实际的物理内核零提交假设）；日报侧由两层机制确保**绝对零迟到混入且零阻塞**：① `17:30` `ANALYZE` 在快照构建事务中一次性执行 `freeze()`（`daily_snapshot.py:373`）把当时可见的 `version_id` 固化入 `data_snapshots.items`，`frozen_factors()`（`reports/adjustments.py:205`）只否决已冻版本、永不补填新提交版本；② S2-T 为独立逐码短事务、不持表级锁，不阻塞 `workers/jobs.py:606-609` `ANALYZE/REPORT`。
