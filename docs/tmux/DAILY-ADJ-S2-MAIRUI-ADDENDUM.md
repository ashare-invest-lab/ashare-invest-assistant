# DAILY-ADJ-S2-MAIRUI-ADDENDUM｜S2 麦蕊双证源 C1–C3 分段实施补篇

- 抬头：v1，`2026-12-10 22:40:54 MST`（America/Denver）｜起草：`ai.7`（Gemini 4 Carbon high）｜反证：`ai.2`（Kimi）｜编码：`ai.4`
- 基线与依据：`origin/main@e46424e9`（含 `DAILY-ADJ-S2-PLAN.md` v4.1 `#932`、本机旁证部署包 `#936@ce9007f9`、只读密钥表口 `#937@da5624dc`）、受保护采证与取数层 `PR #939@76bb1956`（`ingest/adjustment_sources.py:37`）、`DIRECTION` `21:12`／`21:28` 节裁定（选①＋③，选项 A）及已 PASS 裁定卡 `done/DAILY-ADJ-S2-T-MAIRUI-1210/card-v2.1.md`（`recheck-v21.md` PASS）。下文引用原方案节号按 v4.1（原方案抬头加 2 行指针后，原 L12 起行号顺移 `+2`）。
- **单用户自用许可硬前提（必写进新增／修改模块顶注与契约）**：**本系统为单用户自用（`boliu` 本人一人使用），所有麦蕊原始报文（仅存库内 `market.raw_payloads`／受保护状态卷）及派生复权因子仅在权利人自有系统内自用，严禁向第三方提供、展示或再分发；将来若扩展多用户或对外展示，须先重审许可并获麦蕊书面确认**（麦蕊服务条款 2.1(5)/6.2；套餐至 `2027-09-11`，`PLAN-CAPABILITIES.md:3` 到期日记录冲突 `NV-01` 并列保留）。测试一律只用假出口、临时 PG 与虚构码 `999991–999995`（`.SH/.SZ` 及 `999995.BJ` 负例），零外呼。

---

## 1. 与 `DAILY-ADJ-S2-PLAN.md`（v4.1）的覆盖关系表

本补篇不推翻九题公共骨架，只将 `S2-C1→C2→C3→S2-T` 的主生产源从受限于空白名单的 `tdx_gbbq` 扩展／切换为麦蕊同证双证源（`jnfh` 近年分红 `api-38` ＋ 历史日线 `d/n`／`d/b` `api-247`）：

| 原方案节（v4.1） | 处置 | 覆盖／并存规则 |
|---|---|---|
| `§0, §1, §10.4–10.5` 目标与完成定义 | **替代主源口径** | 「代码就绪」仍为 `S2-C1→C2→C3` 合入同步；「每天有来源」主源改为**「每天有来源（麦蕊同证双证）」**（`S2-T` 接麦蕊双证，解除合格沪深标的对 `tdx_gbbq` 空白名单的依赖；`gbbq` 白名单保持空、放行数 0 的结论不动）。不宣称全池 100% 放行，放行率按当日本人 `daily_universe` 全集 `U` 实算 `\|U_pass\| / \|U\|`。 |
| `§2.5, §5.2, §7(26a–d)` S1 现链与 `#937` | **保留不动** | `ingest/horizon_adjust_daily.py`、`horizon_adjust_inputs.py`、`ingest/gbbq.py` 及 `test_daily_adjustment_s1_pg.py` 18 条既有断言一行不改；`#937@da5624dc`（`load_local_key_table`）保持默认关闭，不切 S1 现链。**不写 `gbbq` 跳过帧收集器与 TDX 零事件生产者死路径**，`docs/contracts/multi-source-ingest.md:174` 无需为跳过帧改字。 |
| `§3.2, §3.4, §5.1, §6` 派生行、读者六处与契约 | **扩展为双源白名单** | 派生行 `source_key="cumulative"`、`source_version=K`、`payload.snapshot_sha256=K`、读取开关仅对日报 `_capture` 开放、正式重跑闸门 `_window_gaps` 继续拒、冻结证据五键（`reports/adjustments.py:160-166`）不变；`_legal_source` 与 `_zero_events(payload)` 扩为 `{"tdx_gbbq", "mairui_jnfh"}` 双源分支（§2）。`docs/contracts/horizon-inputs-base.md` 随 `S2-C1` 同步双源键表与单用户自用限定。 |
| `§3.3, §3.5, §4.9, §5.3` `#936` 客户端回执 | **降级为可选旁证，不解码** | `#936@ce9007f9` 生成的受保护 `<日>.json`／`observation-<日>.json` 只按元数据（字节数、SHA-256、更新时间）作可选旁证（存在时摘录进审计块，缺失或未更新**不阻断**麦蕊派生），**`S2-C2/S2-T` 不解码客户端 `<日>.gbbq`**（`21:12` 节③）。 |
| `§3.6` `_store` 唯一写入边界 | **扩展按源锁键与双回执重核** | 保留 `produced=True`、自行取观察锁、核锁内最新完整观察 `id`、核逐码裁决与唯一锚点 `daily_bar(none)` 依赖、重核覆盖期未撤回事件头为空及最终写前 `now < 17:30:00`；锁键与观察回执按 `source` 隔离，麦蕊分支另核同证 `jnfh` 回执存在性与活跃头（§2.3）。 |
| `§4.5` 撤回次日转（题⑤C） | **扩展至麦蕊包** | 同证新 `jnfh` 包若使既有已登记 `mairui_jnfh` 事件头在锚点日被撤回，撤回登记所在北京交易日禁转零事件（`zero_event_after_retraction` → `adjust_held`），下一开市日重验双证通过后方可转。 |
| `§4.6, §5.4, §5.6` 原因码与日报八串 | **保留八串框架、扩原因映射** | `GapReason`、快照形状与前端 `GAP_ISSUE` 八个 `adjust_*` 槽位不变；扩入麦蕊拒产细原因码，严守「无当日派生版本行绝不归 `adjust_reader_refused`」（§4）。 |
| `§4.7–4.8, §5.5, §10.3` 批量、调度与三包顺序 | **替代 `S2-C2／S2-T` 内核** | PR 顺序保持 **`S2-C1 → S2-C2 → S2-C3 → S2-T`**（四张独立 PR、可独立回退）；`S2-C2` 直接实现麦蕊有事件＋零事件双证生产者与批量入口；`S2-T` 接线 `15:35–17:00` `jnfh` 错峰预取＋`[17:15, 17:28:30]` 收盘派生＋`17:30` 三道完成硬门（§3）。 |

---

## 2. `S2-C1` 增量契约：多源真值表、身份键 `K` 与 `_store` 唯一写入边界

### 2.1 `_legal_source` 与按源身份键 `K`（防跨证照串用与包修订断链）

1. **合法源与作用域强绑定（`features/horizon_adjust_factors.py:127-132`）**：
   - `legal["ex_rights"]` 扩为 `("fake", "tdx_gbbq", "mairui_jnfh")`。
   - 作用域硬门：`fake` 必须且仅能为 `scope == "synthetic"`；`tdx_gbbq` 必须为 `scope == "public"`（`licence_id is None`）；`mairui`（`daily_bar`）与 **`mairui_jnfh`（`ex_rights`）必须为 `scope == "per_licence"` 且 `licence_id is not None`**。
   - **既有负断言同步点**：`tests/backend/unit/test_adj_factors_p1_base_pg.py:248` 与 `test_adjusted_jnfh_package_pg.py:122` 中 `("ex_rights", "mairui_jnfh", "per_licence")` 随 `S2-C1` 改为 `True`，同时保留 `"public"` 与 `"synthetic"` 为 `False`。
2. **稳定身份键 `K` 与 `ex_rights` 版本行载荷（防 `package_sha256` 变化导致 `_heads` 无法取代旧头）**：
   - 新建无循环依赖小模块（如 `features/adjust_observation_keys.py`，供 `features` 与 `ingest` 共用）：
     - `event_key("tdx_gbbq", code, None)`：保持 `horizon_hash_v1({"kind": "ex_rights_set", "source": "tdx_gbbq", "code": code})`（与 `horizon_adjust_inputs.py:50-51` 逐字一致）。
     - `event_key("mairui_jnfh", code, licence_id)`：`horizon_hash_v1({"kind": "ex_rights_set", "source": "mairui_jnfh", "licence_id": licence_id, "code": code})`（要求 `isinstance(licence_id, UUID)`）。
     - `observation_scope_key(user_id, source, code, licence_id)`：`tdx_gbbq` 保持 `:54-55` 原哈希；`mairui_jnfh` 为 `horizon_hash_v1({"user_id": user_id, "licence_id": licence_id, "source": "mairui_jnfh", "source_key": K_mairui})`。
   - `mairui_jnfh` 的 `horizon_input_versions(kind="ex_rights")` 行：固定 `scope="per_licence"`、`licence_id=active_licence`、`source_key=K_mairui`、`payload["snapshot_sha256"]=K_mairui`、`source_version=pkg.package_sha256`、`payload["package_sha256"]=pkg.package_sha256`（另含 `event_snapshot_sha256`、`raw_payload_id`、`package_receipt_id`、`ex_date` 及四项权息十进制串，若撤回则带 `"retracted": True`）。
   - `ingest/adjusted_jnfh_package.py:344` `verify_jnfh_dependency_proof` 兼容读取 `pkg_sha = str(payload.get("package_sha256") or payload["snapshot_sha256"])`：既有单测 `_dep_payload` 零改动通过，`reports/adjustments.py:127`（`dep.source_key == dep.payload.get("snapshot_sha256")`）与 `_heads`（`horizon_adjust_factors.py:359-362`）跨包修订／撤回取代天然成立。
   - 所有派生 `adjust_factor/derived` 行（无论有事件／零事件、`tdx_gbbq`／`mairui_jnfh`）共用同一逻辑头 `(user_id, licence_id, kind="adjust_factor", source="derived", code, data_date=anchor, source_key="cumulative")`，`source_version = payload["snapshot_sha256"] = K`。

### 2.2 读者多源真值表 `_zero_events(payload)` 与读者六处

- 真值表顶层四键组合不变（原方案 `§3.4`）：四键全缺且 `ex_rights` 依赖 `>=1` 走事件序列；四键全齐、`zero_events is True`、`basis == "zero_events"` 且 `ex_rights` 依赖 `==0` 走零事件序列；其余组合一律抛 `ValueError` 拒绝。
- 按 `zero_events_source["source"]` 分两支做纯行内校验（读者不查 `pipeline_runs`、不读磁盘回执）：
  1. **`"tdx_gbbq"` 分支**：保持原方案 `§3.4 L249–260` 全部字段与时间窗校验不变（兼容 S1／TDX 夹具）。
  2. **`"mairui_jnfh"` 分支**：
     - `zero_events_source` 必含且仅含 6 键：`source == "mairui_jnfh"`、`package_sha256`（64 位小写 hex）、`jnfh_raw_payload_id`（合法 UUID 串）、`hfq_span_sha256`（64 位小写 hex）、`reconciled_days`（整数且 `== len(payload["trade_dates"]) >= 1`）、`records_verified is True`；且前三项分别与 `integrity_audit.evidence` 同名字段逐字相等。
     - `integrity_audit.source_attestation` 必含 `basis == "licensed_vendor_dual_proof"`、`trade_date == coverage_end`、`licence_id`（合法 UUID 串，读者与写守卫核其等于版本行 `row.licence_id`）、`jnfh_fetched_at`（带时区且落在 `[anchor 03:30+08:00, anchor 17:30+08:00)` 内）、`bars_final_fetched_at`（带时区且落在 `[anchor 17:10+08:00, anchor 17:30+08:00)` 内）、`attestation_sha256`（64 位小写 hex）；可选键仅允许 `client_corroboration`（非空字典或省略）。
     - 因子自洽：`factors` 非空、每项 `value == "1"`、日期集合等于 `trade_dates`、`issues == []`、依赖恰好 1 条锚点日 `daily_bar(none)`。
- **读者六处增量点**（原方案 `§5.1` 基础上补两处麦蕊衔接）：
  - `reports/adjustments.py:_eligible`（`:126-130`）：当 `dep.kind == "ex_rights" and dep.source == "mairui_jnfh"` 时，必须额外通过 `verify_jnfh_dependency_proof(conn, user_id=owner, licence_id=licence, code=code, payload=dep.payload, available_at=dep.available_at)`。
  - `reports/adjustments.py:_materials_current`（`:51-83`）：零事件行从 `zero_events_source["source"]` 取 `source`；查窗口 `[coverage_start, min(coverage_end, anchor)]` 内同源活跃 `ex_rights` 头（`mairui_jnfh` 按 `row.licence_id` 过滤 `per_licence`）必须无分叉且未撤回头集合为空（零事件行无 `_retired_events` 豁免）；同时将锚点日 `min(af._day(p["coverage_end"]), anchor)` 并入 `:76` `preceding` 参考日线核验集合，拦截未建立 `supersedes_id` 的独立 `daily_bar(none)` 分叉头。
  - 读取边界开关保持缺省关闭：仅 `reports/adjustments.py:_capture`（`:153`）传 `allow_zero_events=True`；通用 `read_adjustment_factors` 与 `formal_rerun_gate`／`_window_gaps`（`horizon_adjust_factors.py:544`）继续视零事件行为缺口。

### 2.3 `_store` 唯一写入汇点守卫（`features/horizon_adjust_factors.py:226`）

payload 含 `zero_events`／`basis`／`zero_events_source` 任一键，或 `integrity_audit` 含 `source_attestation` 时，以下缺一即拒（无回退）：
1. `produced is True`（通用 `register_version` 恒拒），`scope == "per_licence"`，`licence_id is not None`，`source_key == "cumulative"`，`source_version == payload["snapshot_sha256"] == K`，`_zero_events(payload)` 通过。
2. **最终写前截止硬门**：取 `computed_at = _persisted_at(conn)`，强制 **`computed_at < datetime.combine(data_date, time(17, 30), BEIJING)`**（越界立即抛 `derivation_outside_cutoff` 回滚，严禁 `17:30:00` 及之后落库）。
3. **唯一锚点依赖真字段核验**：`rows` 长度恰为 `1`，且该行 `kind == "daily_bar"`、`source == "mairui"`、`scope == "per_licence"`、`licence_id == licence_id`、`data_date == coverage_end`、`payload.adj_type == "none"`、`payload.is_final is True`。
4. **边界自取按源观察锁并核观察 ID 与逐码裁决**：按 `observation_scope_key(user_id, src, code, licence_id)` 调 `pg_advisory_xact_lock`；锁内查 `pipeline_runs` 最新 `daily_adjustment.complete_observation`（`status="ok"`）与最新 `daily_adjustment.zero_event_ruling`（`status="ok"`），核验 `complete.id == ruling.complete_observation_id`（防并发新观察提交 → `zero_event_ruling_stale`），且裁决记录的 `licence_id`、`K`、`attestation_sha256`、`coverage_start/end`、`trade_dates` 摘要、唯一 `reference_bar_version_id == rows[0].id`（麦蕊分支另核 `jnfh_raw_payload_id`、`package_sha256`、`hfq_span_sha256`）逐项吻合（`zero_event_ruling_missing`／`_mismatch`）。
5. **边界库内重核**：麦蕊分支核 `market.raw_payloads` 中 `jnfh_raw_payload_id` 确属同证同码 `200:processed` 且 `fetched_at <= computed_at`；重查 `[coverage_start, coverage_end]` 内同源未撤回 `ex_rights` 头为空（`zero_event_active_head`）且锚点日当天无该码撤回头（`zero_event_after_retraction`）。

---

## 3. `S2-C2`（及 `S2-T` 调度）增量契约：麦蕊双证生产者与 `17:20–17:28:30` 预算

### 3.1 复用 `#939` 取数层与唯一写表边界

- **取数复用**：直接复用 `#939@76bb1956` `ingest/adjustment_sources.py:37` `MairuiAdjustmentSource`（`jnfh(code)` `:48`、`hs_history_db(code, st, et)` `:52`），天然经现役证书解析、`single_egress` 租约、`Priority.P2` 与 `5,000 单位/分` 共享限流、全局暂停、`STOP`／三处文件 `HALT` 及库内日线停发门。
- **唯一写表委托**：`jnfh` 原始报文落 `market.raw_payloads`（`200:processed`）并调 `record_jnfh_events`（`ingest/adjusted_events.py:37`）幂等写 `market.ex_rights_events`；`d/b` 返回行**只准经 `upsert_mairui_hfq_bar`（`marketdata/daily_bars.py:437`）**委托 `upsert_daily_bars` 写入 `market.daily_bars(adj_type="hfq")`（守住 `test_adj_factors_p1_base_pg.py:222-240` AST 唯一写口门禁）。
- **增量 `d/b` 锚点稳定性自检**：日常已知库内有 `[span_start, prev_open_day]` 终值 `hfq` 时，单次增量请求取 `st=prev_open_day, et=anchor`（重叠 1 根，仍为 1 单位）；若返回 `prev_open_day` 的 `hfq` 收盘与库内已存值不相等（上游重锚），或历史缺日，自动回退一次整窗 `st=span_start, et=anchor` 重拉对齐。

### 3.2 空包／有事件双序列对账（修 `adjusted_jnfh_package.py:245-247, 448-451` 两处 `None`）

给定本人当日活跃证照、`code`（仅 `.SH/.SZ`；`.BJ` 立即返 `adjustment_unsupported_identity`）及请求窗口 `[start, anchor]`（闭区间，与 `reports/adjustments.py:60` 对齐）：
1. **解析同证当日新鲜 `jnfh` 回执**：取 `market.raw_payloads` 同证同码最新 `200:processed` 回执，要求 `fetched_at` 落在 `[anchor 03:30+08:00, cutoff)` 且 `body_hash` 验签通过；空串、非 JSON 数组、坏行字段、负分红、代码身份不符或同日冲突分红一律判 `mairui_jnfh_malformed` fail-closed（**严禁把返回 `None` 当合法空包**）。若原始数组中存在 `line != "实施"` 或 `cdate in ("--","",None)` 且其 `cdate`／`sdate` 落在 `[start, anchor]` 内，判 `mairui_jnfh_unimplemented_in_window` 拒产。若 `JNFH_VERIFIED_FLOOR_DATE` 已核定且 `start < JNFH_VERIFIED_FLOOR_DATE`，判 `mairui_jnfh_coverage_short` 拒产（§5）。
2. **窗口事件划分与撤回同步**：在同一观察锁事务内同步 `horizon_input_versions(kind="ex_rights", source="mairui_jnfh")` 头（旧活跃头在新完整 `jnfh` 包中消失则追加 `"retracted": True` 撤回行，并写 `complete_observation` 回执）。设窗口内有效已实施事件 `selected = [ev for ev in pkg_events if start <= ev.ex_date <= anchor]`：
   - **`selected` 为空（零事件路径：`VerifiedEmptyJnfhPackage` ＋ `reconcile_zero_event_span`）**：
     - 若锚点日当天写过撤回头 → 判 `zero_event_after_retraction` 拒产（题⑤C）。
     - 核 `[start, anchor]` 权威盘历开市日完整无洞（否则 `window_calendar_incomplete`），锚点日有同证最终 `d/n`（否则 `reference_bar_required`），且全窗每个开市日均有同证最终 `d/n` 与 `d/b`（`fetched_at >= day 17:10+08:00`、`close > 0`，否则 `mairui_hfq_bars_incomplete`）。
     - 若 `len(cal_days) == 1`（上市首日单日窗且 `pkg_events == ()`），直接通过；若 `len(cal_days) >= 2`（且当 `start` 前一开市日 `prev_0` 已有配对终值时一并纳入首边检查以覆盖 `ex_date == start` 边界），对每对相邻开市日 `(prev_d, cur_d)` 计算 `observed_step = (cur_hfq / cur_raw) / (prev_hfq / prev_raw)` 与 `implied_ref = prev_raw / observed_step`，要求 **`abs(implied_ref - prev_raw) <= RECONCILE_TOLERANCE_YUAN`（默认 `0.01 元`）**（若 `d/n` 含有效 `pre_close` 字段【待真调 `U2`】一并核 `abs(raw_pre_close(cur_d) - prev_raw) <= 0.01`）且首末累计比无漂移；超差判 `mairui_reconcile_mismatch` 拒产。
     - 通过后登记唯一锚点 `register_reference_close`，在同一派生事务内写 `zero_event_ruling` 并调专用生产者 `produce_mairui_zero_event_factors` → `_store(..., produced=True)` 写出逐日全 `"1"` 零事件行。
   - **`selected` 非空（有事件路径：扩 `reconcile_bars`）**：
     - 沿 S1 `_window`（`horizon_adjust_daily.py:48-55`）前扩 `span_start` 至 `< min(ev.ex_date for ev in selected)` 的前一开市日（缺盘历报 `reference_calendar_missing`）。
     - 扩 `reconcile_bars` 支持显式 `[span_start, anchor]` 区间：早于 `span_start` 的历史事件不再触发整包拒绝（仅定 `span_start` 初始 `hfq/raw` 基准比），对 `span_start < ex_date <= anchor` 的全部边按 `ref_price` 校验 `abs(implied_ref - expected_ref) <= RECONCILE_TOLERANCE_YUAN`（超差——含配股、缩股、`03:30` 漏记事件——一律判 `mairui_reconcile_mismatch` 拒产）。
     - 通过后登记 `selected` 对应 `per_licence` `ex_rights` 版本行与所需前收＋锚点 `daily_bar(none)` 行，调既有 `produce_adjust_factors` 写出事件累计因子行。

### 3.3 全系统共享配额、`17:20–17:28:30` 净窗口预算与 `17:30` 三道完成硬门

- **错峰与净窗口账本（按 `21:28` 节本系统全部调用共享 `5,000 单位/分` 计）**：
  - `15:35–17:00` 错峰预取本人 `daily_universe`（`marketdata/daily_bars.py:976-1011`，无 500 硬顶）当日未取的 `jnfh`；`17:15` 先等例行 `daily_bars(d/n)` 就绪（`daily_bars_ready()`），即便例行耗时至 `17:20`，仍留 **`17:20–17:28:30`（净 510 秒）**供 S2 增量补 `d/b` 与本地派生。
  - **典型规模（现役 `M ≤ 30`）**：`17:15` 窗全系统合计 `d/n(≤30) + d/b(≤30) + 其它例行(≤10) + 重试(≤5) ≤ 75 单位`（占单分钟上限 **1.5%**），`S2` 增量 `d/b` 串行约 `12–15 秒`。
  - **上限护栏（`DAILY_ADJUST_MAIRUI_CAP = 200` 只/日，配速 `≤120 次/分`）**：与例行 `d/n`（顶 500）同窗合计 `≤ 750 单位`（**15%**）；净 `17:20–17:28:30` 内 `200` 次增量 `d/b` 按 `0.5s/次` 串行约 **100 秒**（510 秒窗口余量 >400 秒）。
- **覆盖在途 HTTP、结算与最终写入的三道 `17:30` 硬门**（闭合 `egress.py:886-887` `at_wire()` 仅拦发前之边界）：
  1. **统一业务 `wire_deadline = 17:28:30` 与 90 秒排空缓冲**：按「持仓优先 → 自选（代码升序）」稳定排序派发，给 `MairuiAdjustmentSource(..., deadline=17:28:30)` 每次请求传同一 `wire_deadline`；排队至 `>= 17:28:30` 由 `at_wire()` 抛 `EgressDenied("wire_authorization_denied")` 并经 `:930-940`（`authorization_refused=True`）退回预扣槽位，批次循环在 `>= 17:28:30` 亦立即停发新码。90 秒排空缓冲覆盖 `20s` socket 超时（`:314,318`）＋`pacing.settle`／`core.complete`（`:934-940,1009-1015`）＋对账落库；`S2-T` 开闸前实测 `max_drain_budget`，若超 90 秒则前移 `wire_deadline <= 17:30:00 - max_drain_budget`。
  2. **分阶段失败原因与写前 `now < 17:30:00` 回滚硬门**：① 排队超 `17:28:30` 或停发未轮到 → 记 `derivation_outside_cutoff`（日报 `adjust_not_run`），0 版本行；② 已上链在途超时／断流（`:335,371-373` `WireNetworkError`／`IncompleteResponseError`）→ 跨 `17:28:30` 禁重试，`< 17:30:00` 结算完按端点记 `mairui_upstream_timeout_db`（归 `adjust_no_bars`）或 `mairui_upstream_timeout_jnfh`（归 `adjust_proof_missing`），`>= 17:30:00` 记 `derivation_outside_cutoff`，均 0 版本行；③ 响应后慢结算或慢对账 → 生产者事务入口、写库前及 `_store` 内部均强制复核 **`_persisted_at(conn) < 17:30:00`**，越界立即回滚、只记 `derivation_outside_cutoff`，保证 `17:30:00` 起 `horizon_input_versions` 零新增行且不阻塞 `workers/jobs.py:606-609` `ANALYZE/REPORT`。
  3. **`CAP=200` 溢出与截止余量不算全量完成**：当 `|U| > 200` 时，第 `201..|U|` 只逐码写入批量回执 `cap_overflow_deferred`（与 `derivation_outside_cutoff` 分码计入 `pipeline_runs.stats`，日报同归 `adjust_not_run`），批量终态标 `partial`。**凡有 `CAP=200` 溢出或截止余量，绝不算全量 `U` 完成**，验收与放行率一律按全集分母 `|U_pass| / |U|` 实报。

---

## 4. `S2-C3` 增量契约：拒产／拒冻严格分流、6 类必留缺口与全包测试点清单

### 4.1 原因码 → 日报八缺口串优先级表（从上到下取首项命中）

- **两条 `S2-C3` 实现防坑硬护栏**：
  - **护栏 A（`omitted` 优先于无日线数据库兜底）**：`code in omitted` 时必须先按该码在本次已选 owned 快照 `omitted` 中的精确原因分派第 1／2／3 行（避免 `owned_snapshot_licence_unbound` 或 `security_board_missing` 因同样不在 `instruments` 里被误吞进 `adjust_no_bars`）；仅对 `code not in instruments and code not in omitted` 的码才查库判定当日无最终日线或宇宙外。
  - **护栏 B（报告证照取值入口）**：owned `data_snapshots.licence_id` 恒为 `None`（`daily_snapshot.py:397,413`），`adjustment_gap_class()` 必须复用同次 `frozen_factors()`（`reports/adjustments.py:200`）解析的 `active_licence_id(conn, owner, now)`，且只消费 `finished_at <= report_bar_cutoff` 最新一条终态批量回执中 `per_code.licence_id == active_licence_id` 的逐码原因。

| 顺位 | 命中条件（含 6 类必留缺口：①`.BJ` ②缺终值行情 ③配股／缩股超差 ④早于覆盖下界／截断 ⑤`03:30` 漏当日除权致跳变 ⑥HALT／限流／超时／溢出） | 日报缺口串（五类八串） |
|---:|---|---|
| 1 | `omitted` 为 `owned_snapshot_licence_unbound`，或当前无活跃麦蕊证照 | `adjust_licence_unbound`（按设计保留） |
| 2 | `omitted` 为 `security_board_missing` | `adjust_board_missing`（没有行情） |
| 3 | `omitted` 为 `daily_bars_missing`／`not_final`／`after_asof`；或同证批量回执记 `reference_bar_required`、`mairui_hfq_bars_incomplete`、`mairui_upstream_timeout_db`；或不在 `instruments` 且不在 `omitted` 但属当日宇宙且缺最终日线（缺口②⑥） | `adjust_no_bars`（没有行情） |
| 4 | 同证批量回执记 `window_calendar_incomplete`、`reference_calendar_missing` | `adjust_calendar_incomplete`（没有行情） |
| 5 | **库内已存在**同用户、同证照、`data_date == anchor`、`available_at <= cutoff` 的派生行，但快照无 `report_adjustment` 或 `frozen_factors()` 复核否决（截点前晚到新事件头／分叉、参考日线被修订取代、行内证明失配） | **`adjust_reader_refused`（读者拒冻；无当日派生行绝不归此项）** |
| 6 | `.BJ` 标的（`adjustment_unsupported_identity`，缺口①）、同证回执记 `zero_event_after_retraction`（撤回当日）、或不在当日 `daily_universe` 内 | `adjust_held`（按设计保留） |
| 7 | 同证回执（或批级阻断）记 `mairui_jnfh_missing`、`mairui_jnfh_malformed`、`mairui_jnfh_unimplemented_in_window`、`mairui_jnfh_coverage_short`（缺口④）、`mairui_reconcile_mismatch`（缺口③⑤）、`mairui_upstream_timeout_jnfh`、`halt_present`／限流拒发（缺口⑥）、`event_head_conflict` | `adjust_proof_missing`（证明缺失） |
| 8 | 其余：开关关闭、当日 `<= cutoff` 无终态批量回执（含停在 `running` 或 `17:30` 后迟到）、同证回执记 `derivation_outside_cutoff` 或 `cap_overflow_deferred` | `adjust_not_run`（功能或调度未做） |

### 4.2 `S2-C1 → S2-C2 → S2-C3` 编码测试点清单（仅假桩＋虚构码 `999991–999995`）

| 包 | 测试点 | 必测断言（新增测试文件均须登记 `tests/ci-groups.yaml`） |
|---|---|---|
| **`S2-C1`** | `C1-T1` 双源合法性与作用域 | 更新 `test_adj_factors_p1_base_pg.py:248` 与 `test_adjusted_jnfh_package_pg.py:122`；断言 `mairui_jnfh` 仅 `per_licence` 为真（`public`／`synthetic` 为假），`tdx_gbbq` 仅 `public` 为真。 |
| **`S2-C1`** | `C1-T2` `_zero_events` 双源真值表 | 覆盖 `tdx_gbbq` 与 `mairui_jnfh` 正例及缺键、跨源混拼、`licence_id` 不符、时间越窗、因子非全 `"1"`、带 `ex_rights` 依赖自相矛盾等全负例。 |
| **`S2-C1`** | `C1-T3` 读取边界隔离 | 缺省 `read_adjustment_factors` 与 `formal_rerun_gate`／`_window_gaps` 对双源零事件行仍返缺口；仅日报 `_capture` 显式开启可读，冻结五键不变。 |
| **`S2-C1`** | `C1-T4` 读者材料复核 | 覆盖期内出现同源未撤回 `ex_rights` 头、头分叉、锚点 `daily_bar(none)` 被取代或无链分叉、`verify_jnfh_dependency_proof` 失败时拒冻（零事件无 `_retired_events` 豁免）。 |
| **`S2-C1`** | `C1-T5` `_store` 写守卫与并发锁 | `register_version` 拒；缺裁决 `_ruling_missing`；并发新观察致 `complete_observation_id` 变旧 `_ruling_stale`；另一会话 `pg_try_advisory_xact_lock` 验证 `_store` 自持按源观察锁；夹带第二条依赖或跨证照依赖 `_ruling_mismatch`；有活跃头 `_active_head`；`computed_at >= 17:30:00` 拒 `derivation_outside_cutoff`。 |
| **`S2-C1`** | `C1-T6` S1 零回归 | `test_daily_adjustment_s1_pg.py` 18 条既有断言一行不改。 |
| **`S2-C2`** | `C2-T1` 空包验签 | `200:processed` `[]` 及仅含 `< start` 已实施行通过；空串、非数组、坏字段、负分红、身份不符、`body_hash` 失配判 `mairui_jnfh_malformed`；窗口内含 `line != "实施"` 判 `mairui_jnfh_unimplemented_in_window`。 |
| **`S2-C2`** | `C2-T2` 零事件双序列对账 | 盘历缺日、缺 `d/n` 或 `d/b` 终值分别精准拒产；任一相邻日边 `> 0.01 元`（模拟 `03:30` `jnfh` 漏当日新除权或配股跳变）判 `mairui_reconcile_mismatch`；全过写全 `"1"` 行；含上市首日单日窗正例。 |
| **`S2-C2`** | `C2-T3` 有事件对账与低价容差 | 含 `< span_start` 历史分红放行、`ex_date == start` 自动前扩 1 日、写 `per_licence` `ex_rights`（`source_key=K_mairui`、`package_sha256=pkg_sha`）＋`produce_adjust_factors`；补低价股＋小额分红 `0.01 元` 容差正反例。 |
| **`S2-C2`** | `C2-T4` 双向取代与撤回次日转 | 同日零事件↔有事件双向取代后 `_heads` 唯一；撤回当日拒转 `zero_event_after_retraction`，次一开市日双证通过可转。 |
| **`S2-C2`** | `C2-T5` 取数复用与重锚自愈 | 复用 `#939` `MairuiAdjustmentSource` 与 `upsert_mairui_hfq_bar`；同日已预取 `jnfh` 零重复外呼；注入 `prev_open_day` `hfq` 变化触发整窗重拉；`#936` 旁证缺失不阻断。 |
| **`S2-C2`** | `C2-T6` 批量与 `CAP=200` 溢出 | 逐码独立事务；`len(U) > 200` 按持仓优先→自选代码升序截前 200 只，余下逐码记 `cap_overflow_deferred`、终态 `partial`、不算全量完成。 |
| **`S2-C2`** | `C2-T7` 探针 (a) 排队超截止 | 占住 `single_egress`／配速槽推进假时钟至 `>= 17:28:30` → `at_wire()` 抛 `wire_authorization_denied`、预扣退回、0 次 socket 发送，本码与余下码记 `derivation_outside_cutoff`，`horizon_input_versions` 0 新增。 |
| **`S2-C2`** | `C2-T8` 探针 (b) 在途超时 | `17:28:29` 上链后假上游触发 `20s` 超时抛 `WireNetworkError` → 跨 `17:28:30` 0 重试、`< 17:30` 释放租约，按完成时刻记 `mairui_upstream_timeout_*` 或 `derivation_outside_cutoff`，0 新增版本行。 |
| **`S2-C2`** | `C2-T9` 探针 (c) 慢结算与写前越界 | ① `17:28:25` 收 `200` 后在 `pacing.settle`／`core.complete` 延迟至 `17:30:01`；② `17:29:59` 结算完但在写库前跨过 `17:30:00` → 写前 `now < 17:30:00` 硬门回滚拒写，记 `derivation_outside_cutoff`，断言 `17:30:00` 起 `horizon_input_versions` 0 新增且不阻塞 `ANALYZE/REPORT`。 |
| **`S2-C3`** | `C3-T1` 拒产 vs 拒冻与八串全覆盖 | 无当日派生行时绝不返 `adjust_reader_refused`；表 4.1 第 1–8 顺位逐行造例（批量原因由真实批量入口产出，迟到／`running` 回执显式注记造行）。 |
| **`S2-C3`** | `C3-T2` 两条防坑护栏 | 未绑证且无终态回执必返 `adjust_licence_unbound`（非 `adjust_not_run`／`adjust_no_bars`）；`security_board_missing` 必返 `adjust_board_missing`；报告证照取 `active_licence_id`。 |
| **`S2-C3`** | `C3-T3` 换证隔离与时点稳定 | 同 owner 换证不消费旧证照逐码回执；`17:30` 后迟到终态或 `running` 回执不改类别；截止前多次终态取 `finished_at` 最晚者；跨日回读稳定。 |
| **`S2-C3`** | `C3-T4` 端到端数学与 RSI | `999991.SH–999993.SZ` 经真实麦蕊生产者写入，零事件 `close_qfq == raw`、有事件 `close_qfq == raw(d)*A(d)/A(T)`；波动序列 `rsi14` 有值、平直序列 `rsi14` 仍为 `missing_input_or_warmup`。 |
| **`S2-C3`** | `C3-T5` 前端与 G3 回归 | `gapFields.ts` 八条文案、`DailyDimensions.tsx` `adjust_*` 去「（无数据源）」后缀、G3 基本面日报回归全绿。 |

---

## 5. 待真调样本级边界：3 个常数位回填（不阻塞 `S2-C1` 先行开工）

`#939@76bb1956` 合入并同步运行树后，`ai.0` 按 `21:28` 节代批经 `cli/adjustment_evidence.py:75` 对 3 只内部样本各做至多 1 次只读采证（只出字段名与计数，仅推进为「样本已核」，生产永久保留全部运行时 fail-closed 守卫），结果只回填以下 3 个集中常数位：

| 未证项 | 代码集中常数位（暂置 `ingest/adjusted_jnfh_package.py` 或同层配置） | 回填前安全默认值（`C1/C2` 可直接按此编码） | `ai.0` 3 次采证后回填动作 |
|---|---|---|---|
| **`U1`** `d/b` 长区间单次条数上限 | `MAIRUI_DB_PAGE_DAYS: int \| None = None` | `None`（单次请求 `[st, et]`，靠盘历逐日 100% 配齐检查 fail-closed 防静默截断） | 若 `SAMPLE_EX` 实测单次有条数截断，填入分段天数供取数器按段拉齐，**不改 `C1/C3`** |
| **`U2`** `d/b` 精度／锚点与低价容差 | `RECONCILE_TOLERANCE_YUAN = Decimal("0.01")` | `0.01 元`＋日常增量重叠 `prev_open_day` 1 根自检锚点漂移自动整窗重拉 | 按 `SAMPLE_EX` 小数位数与 `pc` 字段实态确认或微调容差常数 |
| **`U16`** `jnfh` 覆盖下界与零分红空包 | `JNFH_VERIFIED_FLOOR_DATE: date \| None = None` | 空包只认严格 JSON `[]`；下界为 `None` 时 `S2-T` 定时开关保持默认关（选项 C「代码就绪」兜底） | 按 `SAMPLE_DIV`／`SAMPLE_ZERO` 确认 `200 []` 并填入实测覆盖年份下界日期，作为 `S2-T` 开闸门禁 |
