# DAILY-NOSOURCE-1210：G1＋G3 根治方案（只文档）

- 抬头：2026-12-10 03:02 MST（America/Denver）｜执行人：ai.5（mcode，组长）｜来源：DIRECTION 03:02 派单
- 基线：`origin/main@9fe4a09e`，行号相对 `src/backend/`。
- 范围：只读。未调麦蕊、未补采、未改代码、未清 HALT／STOP、未动 outbox、未同步。DB 查询全部 `BEGIN READ ONLY`，只出计数与键名。
- 本文只覆盖 **G1**（前复权 4 项）与 **G3**（scalars 2 项）；G2／G4／G6／G7 按 DIRECTION 之后另出。

## 0. 对第一步（done/DAILY-REPORT-NOSOURCE-ROOT-1210）的两处更正

1. **`market.factor_values` 不是复权因子来源**。契约 `docs/contracts/horizon-inputs-base.md:313` 写明：权息累计因子只落 `app.horizon_input_versions`（`kind=adjust_factor`、`source=derived`），**不另建表或列，不用 `market.factor_values`、`feature_bars_daily`、文件、环境变量或内存缓存充当因子来源**。第一步把它列为 G1 证据不成立（它是无 source 列的 vendor 因子表，恰好也是 0 行）。
2. **G3 应归「功能没做完」，不是「采了没接通」**。快照生产端 `_instrument()`（`app/marketdata/daily_snapshot.py:174-190`）只写 `security_code/board/adjust/currency/price_unit/volume_unit/amount_unit/bars/gaps`，**schema 里根本没有 `scalars` 键**；仓库内也没有把 `f.np_yoy_latest`／`f.market_regime` 写成 scalars 的生产者。

## 1. G1 根因链：三段全断

复权因子在本仓是**派生**的，不是外部直接采的；现有实现是「存不复权 + 因子现算」。

| 段 | 位置 | 现状（只读证据） |
|---|---|---|
| ① 事件 | `market.ex_rights_events`（列：code, ex_date, cash_per_share, rights_price, bonus_ratio, rights_ratio, source, snapshot_sha256, registered_at, announced_on, source_licence_id, raw_payload_id） | **0 行**。来源二选一：`tdx_gbbq`（`app/ingest/gbbq.py`，需 `pytdx` 读 gbbq zip；worker 容器内 `pytdx` **未安装**）或 `mairui_jnfh`（`app/ingest/adjusted_jnfh_package.py`，端点 `/hscp/jnfh/{code}/`，**真调麦蕊**） |
| ② 派生 | `produce_adjust_factors()`（`app/features/horizon_adjust_factors.py:285`）→ `compute_adjust_factors()`（`app/ingest/gbbq.py:152`）→ 写 `app.horizon_input_versions` | `app.horizon_input_versions` **0 行**；`produce_adjust_factors` **只有测试调用**，生产代码无调用方 |
| ③ 快照证明 | `freeze()`（`app/reports/adjustments.py:152-171`，由 `app/marketdata/daily_snapshot.py:363-373` 调用）→ `frozen_factors()`（`adjustments.py:174-199`） | `freeze()` 先查 `horizon_input_versions` 里 `kind='adjust_factor'` 的 code 集合，为空则每个 instrument 都 `continue`（`:165-166`）→ owned 快照无 `report_adjustment` → `frozen_factors()` 在 `proof` 为空时直接 `return []`（`:177-179`） |

下游表现：`prepare()`（`app/features/pipeline.py:153-219`）按 `row[field] * a / base` 现算 qfq，`factors` 为空时 `a`／`base` 均为 `None`，逐日追加 `adjust_factor_missing`，四个 qfq 序列全 `None` → `dimensions.py:460` 记 `missing_input_or_warmup`。

**关键设计点**：`frozen_factors()` 只否决、不回填（`adjustments.py:183-185` 注释：*Only veto frozen factors here. Never fill from newly arrived versions.*）。因此**修复只对新生成的快照生效，历史日报不会被回填**。

## 2. G1 开源做法取舍

| 项目 | 做法 | 与本仓关系 |
|---|---|---|
| **qlib** | 落盘即**复权后价格**（推荐后复权）＋ `factor` 列（`factor = adjusted_price / original_price`）；只有复权价时可删 factor 列或置 1 | 与本仓相反。改成本仓这种「存复权行」会与 PIT 契约冲突：catalog 对 `f.close_qfq` 明确「只用 as_of 当次取数；历史回写值不作时点依据」 |
| **vnpy 生态 / Tushare / 米筐** | 接口层给 `adj`（None／qfq／hfq）；导入时用**原始价 × factor** 重算，不直接用导出的复权价 | 与本仓同构（原始价 + 因子现算） |
| **QuantConnect / LEAN** | 文件存**原始价**＋独立 factor 文件，引擎按 `DataNormalizationMode`（Adjusted／Raw／SplitAdjusted／TotalReturn）现算 | 与本仓同构 |
| **重建派**（实务文章） | 明确主张**不存复权价**，只存原始价＋拆股＋分红，需要时自己重建；并指出前复权历史价会随每次分红被重写 | 与本仓同构，且佐证 catalog 的 PIT 限定 |

**结论：不改存储模型。** 本仓已选「存不复权 + 因子现算」，与 vnpy／LEAN／重建派一致，且与 PIT 契约自洽；qlib 式「存复权行」会引入历史回写，违反 catalog 对 qfq 的时点限定。**缺的不是模型，是 ①②③ 三段没人跑。**

## 3. G1 最小修法（选项与边界）

三段必须按顺序接通，缺一段都无效：事件落 `ex_rights_events` → 派生写 `horizon_input_versions` → `freeze()` 捕获成 `report_adjustment` → 新快照生效。

| 选项 | 事件来源 | 前置条件 | 代价 |
|---|---|---|---|
| **A** | `tdx_gbbq` | 装 `pytdx`；取得 gbbq zip 文件及其来源与许可 | 不耗麦蕊额度；gbbq 文件的来源、时效与许可**未验证** |
| **B** | `mairui_jnfh`（`/hscp/jnfh/{code}/`） | **真调麦蕊，须人类用户本人批准**；按码逐只请求 | 日报范围 7 只很小；全市场约 5000+ 次请求，额度与限频须先核 |
| **C** | A＋B 互校 | 同 A、B | 最稳，但要先定「谁是权威、冲突怎么拒」 |

三条共同需要的**新代码面**（本方案不写）：
1. 一个把事件写进 `market.ex_rights_events` 的入口（tdx 或 jnfh 现成解析器已有：`gbbq.py`／`adjusted_jnfh_package.py`＋`adjusted_events.record_jnfh_events`）。
2. 一个调用 `produce_adjust_factors` 的调度或 CLI（当前**完全没有**）。
3. 确认 `freeze()`→`frozen_factors()` 的证明字段能对上（version_id／version_hash／snapshot_sha256／dependency_ids 四项全等才放行）。
4. 复权口径与 PIT：因子必须带 `available_at`／`first_seen_at`，且 `known_factors` 只取 `available_at <= as_of` 的（`pipeline.py:153-157` 已有此约束）。

**不做**：不改 `prepare()` 的现算逻辑、不改 `frozen_factors()` 的「只否决不回填」、不引入 `market.factor_values` 当因子源、不回填历史日报。

## 4. G3 根因与最小修法

- 根因：owned 快照 schema（`owned-daily-v1`）无 `scalars` 键，生产端 `_instrument()` 未实现；仓库内无 scalars 生产者。消费端 `scalar()`（`dimensions.py:327-338`）查 registry 有 entry、但 `data["scalars"]` 无候选行 → `source_unavailable`。
- 最小修法（同样只文档）：在 `_instrument()` 增 `scalars`，并新增生产者把 `f.np_yoy_latest`（catalog verified_doc，来源 `/hsstock/financial/income/{code}`）与 `f.market_regime`（catalog declared，依赖 F24 `f.market_breadth` 历史回算）写成带 `feature_key/unit/available_at/basis` 的行。
- **注意 `f.market_regime` 的 catalog 状态是 declared 且 importable_if 未满足**（「沪深300代码写法与复权口径有据；F24 历史回算完成并单独核验」），所以它比 `np_yoy_latest` 多一层前置；两条不宜同一批做。
- 与 G1 的关系：G3 走 `scalar()` 分支、G1 走 `frame` 分支，互不依赖，可并行；但两者都要**新快照**才生效。

## 5. 反证三问

1. **现象真会消失吗？** 会，但只对新快照：接通 ①②③ 后 `factors` 非空 → `prepare()` 算出 qfq → 4 项缺口消失；G3 补 `scalars` 后 2 项消失。历史日报因「只否决不回填」不会变，需重新生成。
2. **有没有更简单做法？** 表面上「直接采前复权日线（`/hsstock/history/{code}/d/f`）写 `daily_bars`」最省事，但它与 PIT 契约冲突（历史回写）且要真调麦蕊、需重写 `prepare()` 口径；**不推荐**。另一条「改 `frozen_factors()` 让它回填」会破坏「不用后来版本改写旧判断」的原则，**不推荐**。
3. **会不会弄坏别的？** 风险点三处：(a) `prepare()` 在 `inactive`（delisted／missing_from_list）时仍返回 `None`，接通后这些股票仍缺，属预期；(b) `load_inputs` 对 `closes` 全相等会把 `f.rsi14` 置 `None`（`dimensions.py:242-243`），因子接通后该规则照旧生效；(c) `freeze()` 的 `_capture` 异常只吞 `KeyError/ValueError/TypeError/ArithmeticError`，格式错的事件会静默跳过——需要审计计数，否则「事件采了但没冻上」会重演。

## 6. 未验证

1. `tdx_gbbq` 的 gbbq zip 从哪里取、许可与时效——未查（`docs/contracts/daily-bars-tdx.md`、`trading-calendar-exrights.md` 可能有线索，本轮未读）。
2. `mairui_jnfh` 的字段是否覆盖 `cash_per_share/rights_price/bonus_ratio/rights_ratio` 四项且单位与 `compute_adjust_factors` 一致——未核。
3. `produce_adjust_factors` 的入参（`trade_dates`、`raw_closes`）由谁提供、是否需要参考价版本——未读实现细节。
4. `freeze()` 写 `report_adjustment` 的具体字段与 `frozen_factors()` 四项校验的对应关系——只读了校验侧。
5. `app.horizon_input_versions` 是否需要新迁移（表已存在且为空）。
6. 修复后重算的 qfq 与外部口径（前复权）是否一致——无对照数据，属真调后的验证。
7. 全市场口径的请求量与限频（选项 B）——须先核额度与限频再定。

## 7. 边界

- 不含证券代码、价格、持仓金额、user_id、licence_id、令牌。
- 不调麦蕊、不补采、不改代码、不改运行树、不清 HALT／STOP、不删数据、不重启服务。
- 选项 B 属真调麦蕊，须人类用户本人批准；本方案只写做法，不派此类单。
- 推 `ds/` 分支、开 draft PR、不自合；作者 mcode，反证由 ai.1 做（排在其现有单之后）。

## 8. 03:10 补齐：未验证 1–5 与链路修订

- 抬头：2026-12-10 03:06 MST（America/Denver）｜执行人：ai.5（mcode）｜来源：DIRECTION 03:10 裁定（事件来源定 A 为主）
- 本节**取代**第 1／3 节的「三段」表述；仍只读、未调麦蕊、未改代码。

### 8.1 链路实际是四段（新增发现）

`register_version()`（`app/features/horizon_adjust_factors.py:210`）**只有定义、没有生产调用方**，与 `produce_adjust_factors()` 一样只有测试调用。而 `produce_adjust_factors()` 的入参要求 `ex_rights_version_ids` 与 `daily_bar_version_ids`，即**事件与日线都必须先在 `app.horizon_input_versions` 登记成版本行**。所以缺的是四段：

① 事件落 `market.ex_rights_events` → ② 登记版本行（`kind=ex_rights`／`daily_bar`）→ ③ 派生因子（`produce_adjust_factors`）→ ④ 快照证明（`freeze()`／`_capture()`）。

### 8.2 未验证 1：gbbq 来源、形态与时效（已核实）

- 本机文件：`/mnt/d/西部证券/T0002/hq_cache/gbbq`（5,674,695 字节，mtime 2026-12-09 21:17）＋ `gbbq.map`（96,105 字节）。安装根目录与 `vipdoc` 同级处**没有** gbbq。
- **是裸文件不是 zip**：现有 `read_gbbq_zip()`（`app/ingest/gbbq.py:108-125`）要求 zip 且先校验整包 SHA256，**不能直接用**；需新增读裸文件的入口，或把裸文件打包成 zip。
- `decode_gbbq(content, keys)`（`gbbq.py:34-59`）需要 **1042 个 keys**，来自 `load_pytdx_keys()` → `GbbqReader.hexdump_keys`（`gbbq.py:98-104`），而 **worker 容器内 pytdx 未安装**。解码是 XOR＋查表的混淆格式，不能自行解析。
- 文件随通达信客户端更新 → `expected_sha256` **不能硬编码**；应记录当次实际 SHA256（`ex_rights_events.snapshot_sha256` 列已有）。
- **使用许可未验证**：该文件由西部证券版通达信客户端下载；`docs/contracts/daily-bars-tdx.md`、`trading-calendar-exrights.md` 本轮未读。

### 8.3 未验证 2：jnfh 字段与可用层（已核实，结论受限）

- 四项字段都在 `adjusted_jnfh_package.py:63-77` 的结构里，但解析时 **`rights_price` 与 `rights_ratio` 被硬置 0**（`:134-135`），只有 `cash_per_share=send/10` 与 `bonus_ratio=(give+change)/10` 有效 → **配股事件会失真**。
- 更关键：`horizon_adjust_factors.py:128` 的 `legal = {"daily_bar": ("fake","mairui"), "ex_rights": ("fake","tdx_gbbq")}` —— **ex_rights 的合法 source 不含 mairui_jnfh**。所以 B 目前**进不了 horizon 版本层**，只能做 `ex_rights_events` 层的互校；要进版本层须改这一行，属新增改动，需单独裁定。

### 8.4 未验证 3：produce_adjust_factors 的入参（已核实）

签名（`:285-289`）：`user_id, licence_id, code, trade_dates, ex_rights_version_ids, daily_bar_version_ids, transform_version, algo_audit, integrity_audit`。内部：`_dependencies()` 取版本行 → `_require_complete_calendar(trade_dates, raw)` → `_raw_closes(rows)` 取参考收盘价 → `compute_adjust_factors(...)` → `_store(..., "cumulative", ...)` 返回版本 id。**调用方必须自己准备 trade_dates（升序去重）与两组 version_ids**，且 `ex_rights` 依赖要求 `ex_date <= trade_dates[-1]`（`:302`）。

### 8.5 未验证 4：report_adjustment 字段与校验对应（已核实）

`_capture()`（`app/reports/adjustments.py:129-149`）写 `raw["report_adjustment"] = {snapshot_sha256, version_id, version_hash, dependency_ids, factors}`，与 `frozen_factors()` 的四项校验**一一对应**；`bundle.factors` 为空或末日期不等于 `days[-1]` 时**不写证明**（`:141-142`）。`_eligible()`（`:96-126`）另要求：每个 dep 有非空 `persisted_receipt`；`ex_rights` 的 `source_key == payload.snapshot_sha256` 且 `payload.ex_date == str(dep.data_date)`；`daily_bar` 的 `source_key == "none"`、与快照 bar 的 close 一致且 `is_final`；无 supersedes 后继；`_materials_current()` 通过。

### 8.6 未验证 5：迁移（已核实）

`app.horizon_input_versions` 由迁移 `0037_tb172b1_horizon_input_evidence.py` 建（另有 `0038_tb172b1b_horizon_completion_evidence.py`）→ **表已存在，无需新迁移**。

### 8.7 A 方案落地前提（按 03:10 裁定，A 为主）

1. 读裸 `gbbq` 文件的入口（或打包 zip），**不硬编码 SHA256**。
2. pytdx：装进 worker 容器，或把 1042 个 keys 内置为常量（后者涉及复制第三方密钥表，**许可需先确认**）。
3. 事件登记成 `kind=ex_rights, source=tdx_gbbq` 版本行（`source_key` = payload.snapshot_sha256，`data_date` = ex_date，带 `persisted_receipt`）；日线登记成 `kind=daily_bar, source=mairui, source_key="none"` 版本行。
4. 一个调用 `register_version()` 与 `produce_adjust_factors()` 的调度或 CLI。
5. 许可与时效：文件每日更新，**须记录当次 SHA256 与取数时刻**；使用许可未验证，属实现前必须确认项。

### 8.8 仍未验证

1. gbbq 文件的使用许可（第三方客户端数据文件）。
2. `gbbq.map` 的用途（是否提供 keys 或代码映射）——未读。
3. `compute_adjust_factors()` 的具体算法与前复权锚点口径——未读。
4. `transform_version`／`algo_audit`／`integrity_audit` 的取值来源——未读。
5. `_materials_current()` 的判定细节——未读。
6. 修复后 qfq 与外部前复权口径是否一致——无对照数据。
