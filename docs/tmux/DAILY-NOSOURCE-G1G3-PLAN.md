# DAILY-NOSOURCE-1210：G1＋G3 根治方案（只文档）

- 抬头：2026-12-10 03:02 MST（America/Denver）｜执行人：ai.5（mcode，组长）｜来源：DIRECTION 03:02 派单
- 基线：`origin/main@9fe4a09e`，行号相对 `src/backend/`。
- 范围：只读。未调麦蕊、未补采、未改代码、未清 HALT／STOP、未动 outbox、未同步。DB 查询全部 `BEGIN READ ONLY`，只出计数与键名。
- 本文只覆盖 **G1**（前复权 4 项）与 **G3**（scalars 2 项）；G2／G4／G6／G7 按 DIRECTION 之后另出。

## 0. 对第一步（done/DAILY-REPORT-NOSOURCE-ROOT-1210）的两处更正

1. **`market.factor_values` 不是复权因子来源**。契约 `docs/contracts/horizon-inputs-base.md:313` 写明：权息累计因子只落 `app.horizon_input_versions`（`kind=adjust_factor`、`source=derived`），**不另建表或列，不用 `market.factor_values`、`feature_bars_daily`、文件、环境变量或内存缓存充当因子来源**。第一步把它列为 G1 证据不成立（它是无 source 列的 vendor 因子表，恰好也是 0 行）。
2. **G3 应归「功能没做完」，不是「采了没接通」**。快照生产端 `_instrument()`（`app/marketdata/daily_snapshot.py:174-190`）只写 `security_code/board/adjust/currency/price_unit/volume_unit/amount_unit/bars/gaps`，**schema 里根本没有 `scalars` 键**；仓库内也没有把 `f.np_yoy_latest`／`f.market_regime` 写成 scalars 的生产者。

## 1. G1 根因链：五段全断（v2 修订：原写三段，8.1 补到四段，9.1 补到五段）

复权因子在本仓是**派生**的，不是外部直接采的；现有实现是「存不复权 + 因子现算」。

| 段 | 位置 | 现状（只读证据） |
|---|---|---|
| ① 事件 | `market.ex_rights_events`（列：code, ex_date, cash_per_share, rights_price, bonus_ratio, rights_ratio, source, snapshot_sha256, registered_at, announced_on, source_licence_id, raw_payload_id） | **0 行**。来源二选一：`tdx_gbbq`（`app/ingest/gbbq.py`，需 `pytdx` 读 gbbq zip；worker 容器内 `pytdx` **未安装**）或 `mairui_jnfh`（`app/ingest/adjusted_jnfh_package.py`，端点 `/hscp/jnfh/{code}/`，**真调麦蕊**） |
| ② 派生 | `produce_adjust_factors()`（`app/features/horizon_adjust_factors.py:285`）→ `compute_adjust_factors()`（`app/ingest/gbbq.py:152`）→ 写 `app.horizon_input_versions` | `app.horizon_input_versions` **0 行**；`produce_adjust_factors` **只有测试调用**，生产代码无调用方 |
| ③ 快照证明 | `freeze()`（`app/reports/adjustments.py:152-171`，由 `app/marketdata/daily_snapshot.py:363-373` 调用）→ `frozen_factors()`（`adjustments.py:174-199`） | `freeze()` 先查 `horizon_input_versions` 里 `kind='adjust_factor'` 的 code 集合，为空则每个 instrument 都 `continue`（`:165-166`）→ owned 快照无 `report_adjustment` → `frozen_factors()` 在 `proof` 为空时直接 `return []`（`:177-179`） |

**v2 修订**：链路实为**五段**（编号以 8.1／9.1 为准）：① 事件落 `market.ex_rights_events` → ② 登记 `ex_rights`／`daily_bar` 版本行（**无生产入口**，见 9.2）→ ③ 派生因子 → ④ 快照证明 → ⑤ 读者跨日可见序列（**只认恰好一个**，见 9.1）。本表三行是 ①③④ 的旧编号。

下游表现：`prepare()`（`app/features/pipeline.py:153-219`）按 `row[field] * a / base` 现算 qfq，`factors` 为空时 `a`／`base` 均为 `None`，逐日追加 `adjust_factor_missing`，四个 qfq 序列全 `None` → `app/reports/dimensions.py:460` 记 `missing_input_or_warmup`。

**关键设计点**：`frozen_factors()` 只否决、不回填（`adjustments.py:183-185` 注释：*Only veto frozen factors here. Never fill from newly arrived versions.*）。因此**修复只对新生成的快照生效，历史日报不会被回填**。

## 2. G1 开源做法取舍

| 项目 | 做法 | 与本仓关系 |
|---|---|---|
| **qlib** | 落盘即**复权后价格**（推荐后复权）＋ `factor` 列（`factor = adjusted_price / original_price`）；只有复权价时可删 factor 列或置 1 | 与本仓相反。改成本仓这种「存复权行」会与 PIT 契约冲突：catalog 对 `f.close_qfq` 明确「只用 as_of 当次取数；历史回写值不作时点依据」 |
| **vnpy 生态 / Tushare / 米筐** | 接口层给 `adj`（None／qfq／hfq）；导入时用**原始价 × factor** 重算，不直接用导出的复权价 | 与本仓同构（原始价 + 因子现算） |
| **QuantConnect / LEAN** | 文件存**原始价**＋独立 factor 文件，引擎按 `DataNormalizationMode`（Adjusted／Raw／SplitAdjusted／TotalReturn）现算 | 与本仓同构 |
| **重建派**（实务文章） | 明确主张**不存复权价**，只存原始价＋拆股＋分红，需要时自己重建；并指出前复权历史价会随每次分红被重写 | 与本仓同构，且佐证 catalog 的 PIT 限定 |

**结论：不改存储模型。** 本仓已选「存不复权 + 因子现算」，与 vnpy／LEAN／重建派一致，且与 PIT 契约自洽；qlib 式「存复权行」会引入历史回写，违反 catalog 对 qfq 的时点限定。**缺的不是模型，是五段没人跑**（① 事件落表 → ② 登记版本行 → ③ 派生 → ④ 快照证明 → ⑤ 读者跨日可见序列，见 8.1／9.1）。

## 3. G1 最小修法（选项与边界）

五段必须按顺序接通，缺一段都无效：事件落 `ex_rights_events` → **登记 `ex_rights`／`daily_bar` 版本行（新写入口，见 9.2）** → 派生写 `horizon_input_versions` → `freeze()` 捕获成 `report_adjustment` → **读者跨日只认恰好一个可见序列（见 9.1）** → 新快照生效。

| 选项 | 事件来源 | 前置条件 | 代价 |
|---|---|---|---|
| **A** | `tdx_gbbq` | 装 `pytdx`（固定版本，过 CI `pip-audit`／`licenses`）；取得 gbbq 文件（本机是裸文件、非 zip） | 不耗麦蕊额度；许可已按 05:50 裁定③定案（只供用户本人研究、不出本机、不入 Git） |
| **B** | `mairui_jnfh`（`/hscp/jnfh/{code}/`） | **真调麦蕊，须人类用户本人批准**；按码逐只请求 | 日报范围 7 只很小；全市场约 5000+ 次请求，额度与限频须先核 |
| **C** | A＋B 互校 | 同 A、B | 最稳，但要先定「谁是权威、冲突怎么拒」 |

各选项共同需要的**新代码面**（本方案不写；共 6 条）：
1. 一个把事件写进 `market.ex_rights_events` 的入口（tdx 或 jnfh 现成解析器已有：`gbbq.py`／`adjusted_jnfh_package.py`＋`adjusted_events.record_jnfh_events`）。
2. 一个调用 `produce_adjust_factors` 的调度或 CLI（当前**完全没有**）。
3. 确认 `freeze()`→`frozen_factors()` 的证明字段能对上（version_id／version_hash／snapshot_sha256／dependency_ids 四项全等才放行）。
4. 复权口径与 PIT：因子必须带 `available_at`／`first_seen_at`，且 `known_factors` 只取 `available_at <= as_of` 的（`pipeline.py:153-157` 已有此约束）。
5. 一个登记 `ex_rights`／`daily_bar` 版本行的入口（现无生产入口，见 9.2）。
6. 读者侧的跨日可见序列规则（2305 规则，见 9.1）与零事件放行（见 9.3）。

**不做**：不改 `prepare()` 的现算逻辑、不改 `frozen_factors()` 的「只否决不回填」、不引入 `market.factor_values` 当因子源、不回填历史日报。

## 4. G3 根因与最小修法

- 根因：owned 快照 schema（`owned-daily-v1`）无 `scalars` 键，生产端 `_instrument()` 未实现；仓库内无 scalars 生产者。消费端 `scalar()`（`app/reports/dimensions.py:327-338`）查 registry 有 entry、但 `data["scalars"]` 无候选行 → `source_unavailable`。
- 最小修法（同样只文档）：在 `_instrument()` 增 `scalars`，并新增生产者把 `f.np_yoy_latest`（catalog verified_doc，来源 `/hsstock/financial/income/{code}`）与 `f.market_regime`（catalog declared，依赖 F24 `f.market_breadth` 历史回算）写成带 `feature_key/unit/available_at/basis` 的行。
- **注意 `f.market_regime` 的 catalog 状态是 declared 且 importable_if 未满足**（「沪深300代码写法与复权口径有据；F24 历史回算完成并单独核验」），所以它比 `np_yoy_latest` 多一层前置；两条不宜同一批做。
- **v2 修订：`f.np_yoy_latest` 自己也有前置**。它在来源矩阵里是 `verified_doc_conditional`，可导入条件是「V5f 确认保留历史版本，或架构师接受更正覆盖并在 basis 里标注」，与 `f.market_regime` 属同一类门槛；`scalar()` 还要求 basis 里有 `financial_pit()` 的七项：`period`、`plrq`、`versions`、`pit_basis`、`calc_version`、`first_seen_at`、`available_from`，缺一项就报 `financial_pit_receipt_unavailable`（`versions` 与 `pit_basis` 正是 V5f 要回答的）；`reported_profits()` 的注释写明「同比这项保留自己的缺口」。所以 G3 的前置写成：**先对 V5f 作裁定**，再实现。
- 与 G1 的关系：G3 走 `scalar()` 分支、G1 走 `frame` 分支，互不依赖，可并行；但两者都要**新快照**才生效。

## 5. 反证三问

1. **现象真会消失吗？** 会，但只对新快照，且必须五段全通：接通 ①–④ 后 `factors` 非空 → `prepare()` 算出 qfq → 4 项缺口消失；**第五段不通则第二天起又回「无来源」**（见 9.1）；G3 补 `scalars` 后 2 项消失。历史日报因「只否决不回填」不会变，需重新生成。
2. **有没有更简单做法？** 表面上「直接采前复权日线（`/hsstock/history/{code}/d/f`）写 `daily_bars`」最省事，但它与 PIT 契约冲突（历史回写）且要真调麦蕊、需重写 `prepare()` 口径；**不推荐**。另一条「改 `frozen_factors()` 让它回填」会破坏「不用后来版本改写旧判断」的原则，**不推荐**。
3. **会不会弄坏别的？** 风险点三处：(a) `prepare()` 在 `inactive`（delisted／missing_from_list）时仍返回 `None`，接通后这些股票仍缺，属预期；(b) `load_inputs` 对 `closes` 全相等会把 `f.rsi14` 置 `None`（`app/reports/dimensions.py:242-243`），因子接通后该规则照旧生效；(c) `freeze()` 的 `_capture` 异常只吞 `KeyError/ValueError/TypeError/ArithmeticError`，格式错的事件会静默跳过——需要审计计数，否则「事件采了但没冻上」会重演。另有三处（v2 补）：(d) 只冻「全部日线来自麦蕊且属于当前证照」的股票——`daily_snapshot.py` 调 `freeze()` 前先按此筛过，日线含别的来源的股票接通后也拿不到证明；(e) 登记须赶在当天 17:30（北京）之前——快照证明用的截止时间是 `report_bar_cutoff()`，晚于它的版本当天不可见；(f) gbbq 事件的 `persisted_receipt` 填什么未定——读者要求每条依赖都带非空持久化回执，契约把来源标成「A0 草案，未验证」，麦蕊事件用已验证包裹的回执 id，gbbq 事件要先定。

## 6. 未验证（v2：本节第 1–5 条已由第 8 节 8.2–8.6 核实，第 1 条的许可已由 05:50 裁定③定案；第 6、7 条仍未验证）

1. ~~`tdx_gbbq` 的 gbbq 来源、许可与时效~~——来源与形态已在 8.2 核实，许可由 05:50 裁定③定案（见 9.6）。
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

### 8.1 链路实际是五段（v2 修订：原写四段，漏读者跨日规则，见 9.1）

`register_version()`（`app/features/horizon_adjust_factors.py:210`）**只有定义、没有生产调用方**，与 `produce_adjust_factors()` 一样只有测试调用。而 `produce_adjust_factors()` 的入参要求 `ex_rights_version_ids` 与 `daily_bar_version_ids`，即**事件与日线都必须先在 `app.horizon_input_versions` 登记成版本行**。所以缺的是五段（第五段见本节末与 9.1）：

① 事件落 `market.ex_rights_events` → ② 登记版本行（`kind=ex_rights`／`daily_bar`）→ ③ 派生因子（`produce_adjust_factors`）→ ④ 快照证明（`freeze()`／`_capture()`）。

⑤ **读者跨日可见序列**：`_eligible()` 要求恰好一个可见因子序列，而每天派生的新版本窗口末日不同、不构成取代，第二天起新快照一个都冻不上（详见 9.1）。

### 8.2 未验证 1：gbbq 来源、形态与时效（已核实）

- 本机文件：`/mnt/d/西部证券/T0002/hq_cache/gbbq`（5,674,695 字节，mtime 2026-12-09 21:17）＋ `gbbq.map`（96,105 字节）。安装根目录与 `vipdoc` 同级处**没有** gbbq。
- **是裸文件不是 zip**：现有 `read_gbbq_zip()`（`app/ingest/gbbq.py:108-125`）要求 zip 且先校验整包 SHA256，**不能直接用**；需新增读裸文件的入口，或把裸文件打包成 zip。
- `decode_gbbq(content, keys)`（`gbbq.py:34-59`）需要 **1042 个 keys**，来自 `load_pytdx_keys()` → `GbbqReader.hexdump_keys`（`gbbq.py:98-104`），而 **worker 容器内 pytdx 未安装**。解码是 XOR＋查表的混淆格式，不能自行解析。
- 文件随通达信客户端更新 → `expected_sha256` **不能硬编码**；应记录当次实际 SHA256（`ex_rights_events.snapshot_sha256` 列已有）。
- **使用许可**：该文件由西部证券版通达信客户端下载；`docs/contracts/daily-bars-tdx.md`、`trading-calendar-exrights.md` 本轮未读。许可口径已由 05:50 裁定③定案（见 9.6）。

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
2. pytdx（05:50 裁定④＝A）：装进 worker 容器，**固定版本**，须过 CI `pip-audit` 与 `licenses`；**不把 1042 个 keys 内置成常量**。`licenses` 不过就报 DECIDE，不自行绕。
3. 事件登记成 `kind=ex_rights, source=tdx_gbbq` 版本行（`source_key` = payload.snapshot_sha256，`data_date` = ex_date，带 `persisted_receipt`）；日线登记成 `kind=daily_bar, source=mairui, source_key="none"` 版本行。
4. **新写一个登记 `ex_rights` 与 `daily_bar` 版本行的入口**（`register_version()` 只收 `adjust_factor`／`derived`，登记不了这两类，见 9.2），字段照测试里的造法：`scope`、`kind`、`source`、`source_key`、`source_version`、`transform_version`、`data_date`、`payload`（带 `code`、事件四项、`ex_date`、`snapshot_sha256`、`persisted_receipt`）、`dependency_ids`、`computed_at`、`first_seen_at`、`available_at`、`version_hash`；另加一个调用 `produce_adjust_factors()` 的调度或 CLI。
5. 许可与时效（05:50 裁定③）：文件每日更新，**须记录当次 SHA256 与取数时刻**；使用许可按 03:15 裁定（c47fcd69）与 05:50 裁定执行——只供用户本人研究、不出本机、不入 Git，**不再列为待确认项**。

### 8.8 仍未验证

1. ~~gbbq 文件的使用许可~~——已由 05:50 裁定③定案（见 9.6），不再是未验证项。
2. `gbbq.map` 的用途（是否提供 keys 或代码映射）——未读。
3. `compute_adjust_factors()` 的具体算法与前复权锚点口径——未读。
4. `transform_version`／`algo_audit`／`integrity_audit` 的取值来源——未读。
5. `_materials_current()` 的判定细节——未读。
6. 修复后 qfq 与外部前复权口径是否一致——无对照数据。

## 9. 按 ai.1 反证修订并按 05:50 裁定定稿（v2）

- 抬头：2026-12-10 05:49 MST（America/Denver）｜执行人：ai.5（mcode，组长）｜来源：done/DAILY-NOSOURCE-REVIEW-1210（ai.1，04:52 MST，BLOCK）＋ DIRECTION 05:50 裁定（orch/tmux-direction@629306c3）
- 本节按反证「最小修法清单」5 条逐条落实，并按 05:50 裁定把四项定案；第 1／3／4／5／8.1／8.2／8.7／8.8 节已同步改写。
- 反证对 8.2–8.6 的逐条核对结论为**属实**；方向（不改存储模型、A 为主）不变。

### 9.1 第五段：读者跨日只认「恰好一个可见序列」（裁定①＝A，落 2305 规则）

- 现状：`_eligible()`（`app/reports/adjustments.py:96-126`）取所有可见因子版本里覆盖窗口的那些，**不是恰好一个就返回空**，`_capture()` 随之不写证明；`_store()` 只在「同一许可、同一 `source_key`、同一 `data_date`」上做取代，每天派生的新版本窗口末日不同、不构成取代 → 第二天起可见序列两个 → 新快照一个都冻不上，四项回到「无来源」**且无报错**。main 守卫用例 `test_owned_report_freezes_only_compatible_factors` 的 28 日分支钉着这件事。
- 时序：第一天派生后可见序列 1 个 → 当天新快照冻上；第二天派生后 2 个 → 一个都冻不上；第一天的旧快照按 17:30 截止看仍只见到 1 个 → 不受影响。
- **裁定①＝A**：落 2305 规则——每天的报告取包含它的那个序列，已结束的序列放到一边。
- 本机候选核查（只读，结论：**规则可并入方案，代码不能直接用**）：
  - 分支 `ds/g-adj-anchor-2305` 头 `a62b93c7`（2026-12-06 00:06 MST，父 `165485a6`），**未推送、远端无同名分支、无 PR**；首头 `85c6e12c` 留在 `ds/g-adj-anchor-2305-first-head`。该提交只动 `app/reports/adjustments.py`（+84／−7）、新增 `tests/backend/unit/test_report_anchor_heads_pg.py`（522 行）与 `tests/ci-groups.yaml` 一行。
  - 规则内容：可见的本人系列里，凡可证早于 T 结束的一律单列，供 `_materials_current` 核对旧包事件，**不看是否与窗口相交**；其余相交的才参与唯一候选。
  - **判据依赖（v2 补，来源 ai.1 复审）**：规则里「同一天的序列说的是同一事件」靠事件版本行里的 `event_snapshot_sha256`，这是麦蕊包裹路径才写的逐事件摘要，gbbq 解码出的事件没有它；换成 gbbq 事件后这条判据没有东西可读——这正是复审阻断 1 的来源，口径已单列请裁定（DECIDE ①）。
  - **固定头有实红**：邻域定点 444 过／15 跳过／**1 失败**——`tests/backend/unit/test_gdata_a1b_adjust_factors_pg.py:156` 的 `assert owned.build_owned_snapshot(conn, OWNER, T, now=stamp)[0] == empty_id` 失败，即「T 截点才登记的短系列被当作早已结束」，原有「歧义即拒」失守。
  - 修法只存在于**未提交 WIP**（worktree `.worktrees/ds/g-adj-anchor-2305`，`adjustments.py` 与该回归文件共 +25／−9）：已终结系列的证明加一条「须严格早于报告截点可见」（`available_at < cutoff`），并加两例回归（截点才首次出现的旧系列仍拒；截点前一刻已可见则按旧系列退出）。WIP 上实跑：本单回归 8 过、既有文件 67 过、ruff 过。
  - **WIP 上未跑**：mypy、测试清单与 A1S 静态守卫、ai.5 三件、邻域全集、覆盖、扫描、变异。固定头的扫描已过（区间 3 个文件版本阻断 0 警告 0；树 2680 个版本阻断 0 警告 35；gitleaks 无发现；证券码仅 999991／999992.SH）。
  - 停工原因：12-06 00:38 收到停点令（ORCH-HANDOVER-1206-1526）停在安全点，随后的单次推送与开稿未执行。
- **方案口径**：第五段按 2305 规则实现，**照规则重写，不复用未验证的候选提交**；实现前置＝把 WIP 的 `available_at < cutoff` 条件并入，并补齐上面「WIP 上未跑」的全部验证。
- 必加测试点：**连续两天派生，第二天新快照仍冻上**（虚构码）。

### 9.2 第 ② 段：新写版本行登记入口

- `register_version()`（`app/features/horizon_adjust_factors.py:210`）只接受 `adjust_factor`／`derived`，**登记不了 `ex_rights` 与 `daily_bar` 版本行**（探针实跑报 `kind_source`；既有用例 `test_registration_rejections` 钉着）；测试里这两类版本行是直接插表造出来的，生产上没有任何函数能写它们。
- 修法：**新写一个登记 `ex_rights` 与 `daily_bar` 版本行的入口**，字段照测试里的造法：`scope`、`kind`、`source`、`source_key`、`source_version`、`transform_version`、`data_date`、`payload`（带 `code`、事件四项、`ex_date`、`snapshot_sha256`、`persisted_receipt`）、`dependency_ids`、`computed_at`、`first_seen_at`、`available_at`、`version_hash`。A 路线里 `register_version()` 用不上（`produce_adjust_factors()` 自己登记派生版本）。第 8.7 节第 4 步已改。

### 9.3 零事件股票（裁定②＝A）

- `compute_adjust_factors()` 对零事件给出全 1 的因子，卡住的是 `_snapshot()`：它要求至少一条 `ex_rights` 依赖，否则报 `snapshot_sha256`。
- **裁定②＝A**：没有权息事件时因子全 1 是**乘积结果，不是「补 1」**，与契约「缺因子不补 1」不冲突；允许零事件派生版本。
- 前提（裁定原文）：**gbbq 快照完整（记录数校验通过）才可派生**；快照哈希取 **gbbq 快照自身**；`basis` 标注 **`zero_events`**；**gbbq 不完整时仍保持缺口**。
- 落地要点：记录数校验＝gbbq 首 4 字节声明条数与按 29 字节一条的容量核对（8.2 已核）；不完整时不派生、不写版本行、报明确缺口码。

### 9.4 G3：`f.np_yoy_latest` 的前置

- 它在来源矩阵里是 `verified_doc_conditional`，可导入条件是「V5f 确认保留历史版本，或架构师接受更正覆盖并在 basis 里标注」，与 `f.market_regime` 属同一类门槛；`scalar()` 还要求 basis 里有 `financial_pit()` 的七项：`period`、`plrq`、`versions`、`pit_basis`、`calc_version`、`first_seen_at`、`available_from`，缺一项就报 `financial_pit_receipt_unavailable`（`versions` 与 `pit_basis` 正是 V5f 要回答的）；`reported_profits()` 的注释写明「同比这项保留自己的缺口」。
- 方案口径：G3 的前置写成**先对 V5f 作裁定**再实现，basis 七项写进实现要求。第 4 节已补。

### 9.5 第 5 节第 3 问补的三处未披露影响

1. 只冻「全部日线来自麦蕊且属于当前证照」的股票（`daily_snapshot.py` 调 `freeze()` 前先按此筛过）。
2. 登记须赶在当天 17:30（北京）之前（`report_bar_cutoff()`），晚于它的版本当天不可见。
3. gbbq 事件的 `persisted_receipt` 填什么未定：读者要求每条依赖带非空持久化回执，契约把来源标成「A0 草案，未验证」；麦蕊事件用已验证包裹的回执 id，gbbq 事件要先定。**已单列请编排者裁定（DECIDE ③，06:43 MST 直发）。**

### 9.6 许可与 pytdx（裁定③④）

- **③ gbbq 许可＝不找用户**：gbbq 是用户本人券商客户端下载到本机的数据，原始文件只供用户本人研究、不出本机、不入 Git，本机库里只存派生事件、快照哈希与取得时间；按 03:15 裁定（c47fcd69）执行。`AGENTS.md` 已按裁定补一句引用本条裁定（本分支同一提交；措辞已按复审建议改为「原始文件不出本机、不入 Git；本机库里只存派生事件、快照哈希与取得时间」）。
- **④ pytdx keys＝A**：worker 装 pytdx，**固定版本**，须过 CI `pip-audit` 与 `licenses`；**不把 keys 内置成常量**。`licenses` 不过就报 DECIDE，不自行绕。

### 9.7 非阻断事实修正

- 8.2 补：gbbq 首 4 字节 `5f fc 02 00`＝记录数 195,423；按 29 字节一条算文件长度够放 195,679 条，多于声明条数，解码器只读声明的条数。`gbbq.map` 开头是 ASCII 数字，像代码映射表，不像密钥表（未读内容）。
- 8.3 补：既有用例 `test_adjusted_jnfh_package_pg.py` 断言 `mairui_jnfh` 不合法，改 `_legal_source()` 那一行要连测试一起改。
- 8.5 补：`_eligible()` 的七项要求——恰好一个可见序列、`scope` 是 `per_licence`、`branches == 1`、哈希完整、窗口末日落在声明的交易日内、依赖的 `available_at` 不晚于版本、没有取代它的后继。
- 路径补全：`dimensions.py` 在 `app/reports/`，`pipeline.py` 在 `app/features/`。

### 9.8 测试点（虚构码 999991–999995）

1. 连续两天派生，第二天新快照仍冻上（9.1，必加）。
2. 同一天两批派生，读者仍只认一个可见序列（9.1）。
3. 截点才首次出现的旧系列仍拒；截点前一刻已可见则按旧系列退出（9.1 的 `available_at < cutoff`）。
4. `ex_rights`／`daily_bar` 版本行由新入口登记，`register_version()` 仍拒绝这两类 kind（9.2）。
5. 零事件股票：gbbq 快照完整 → 派生且 `basis` 标 `zero_events`、四项有值；gbbq 不完整 → 保持缺口并报明确缺口码（9.3）。
6. 登记晚于 `report_bar_cutoff()` 的版本当天不可见（9.5 第 2 条）。

### 9.9 仍未验证

1. 没有在真实 gbbq 文件上跑解码（需要 pytdx 的 keys，本机与容器都没有）；只核了文件长度与首 4 字节。
2. `gbbq.map` 只看了开头 4 个字节，没有读内容。
3. 第 2 节里 vnpy、LEAN、QuantConnect 的做法按既有了解判断，没有逐个查原文。
4. 2305 候选停在 12-06 停工记录，WIP 未提交、验证不全（见 9.1）；本轮未重跑。
5. 修复后 qfq 与外部前复权口径是否一致——无对照数据。
