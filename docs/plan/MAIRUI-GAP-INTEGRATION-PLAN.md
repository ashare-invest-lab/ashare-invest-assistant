# 麦蕊缺口接口接入方案（A-MAIRUI-GAP-INTEGRATION-PLAN，首交 r1）

市场页和盘后日报按字段、时点与分母验收，见[市场概览六组数据与盘后日报](MARKET-OVERVIEW-SOURCES.md)。

- 角色：架构师；首交 2026-12-01 MST（= 12-02 北京）；单号 A-MAIRUI-GAP-INTEGRATION-PLAN；依据用户 t1151、t1152，总管理员 t1153。
- 本文只读公开文档和仓库代码：**零次访问 `api.mairuiapi.com` / `pro.mairuiapi.com`**，不带任何证书。文中参数都写了出处；没有出处的一律标「未验证」，由运维席用真实请求核实（第 7 节）。
- 代码基线：`origin/main@7cc2c1fb`（含 #639 合入 `394f8cda`）。全接口审计报告以 `394f8cda` 为基线，两者之间只多了 #608 合入，不涉及麦蕊端点。
- 输入：
  - 官网 8 份文档页的服务端渲染 HTML：`/workspace/mairui-audit/chk_{hsdata,hszsdata,hanalyse,bjdata,kcdata,jjhqdata,jjdata,factordata}.html`，下文写作 `chk_<页>#api-N`。
  - 解析结果：`/workspace/mairui-audit/apis.json`，共 246 个接口块。
  - [麦蕊全接口审计（公开脱敏归档）](https://github.com/ashare-invest-lab/ashare-invest-assistant/blob/a00d7604a0100293c06970139a8d5dd15de44127/docs/handover/grok-1202/mairui-api-audit-1201.md)。以下两条按 t1153 更正稿核对。
    - 2026-12-01 MST 核对限频时，钻石版的每日请求量和总请求量不限，各端点仍有各自的频率上限。标准档端点示例为每分钟 6,000 次。专属服务器不限频属于企业专属档。
    - 2026-12-01 MST 核对采集时，7 个接口有代码入口，5 个有自动调度。这 5 项中，日线有近期数据，三份名单的调度受预算限制，实时快照表为空。其余两个分钟入口均无自动调度，历史分钟无生产调用方，当日分钟仅可手动运行。
  - 日报 108 项：`/workspace/team/reports/G-DAILYREPORT-108-PLAN-ops-work/table108.md`。
  - 策略卡：`docs/strategies/cards/*.md`。

## 0. 结论

| 判定 | 个数 | 其中有代码入口 |
|---|---:|---|
| 必须接 | 26 | 7 个**有代码入口**（不等于已有正式调度、库内数据或页面读数）：`/hslt/list`、`/bj/list/all`、`/kc/list/all`、`/hsstock/history`（代码里只有不复权 n）、`/hsrl/ssjy_more`、`/hsstock/pro/history`、`/hsstock/today`。另有 1 个「部分」：`/tcalendar/list` 只用于证书校验，响应不入库。各入口是否有正式调度、库内行数和页面读数，证据随审计报告更正（任务单转述为「ai.3 0445 更正」，**该更正文本我在仓库和 reports 里未找到，出处未验证**），本方案不据此下「已在生产采集」的结论。 |
| 建议接 | 32 | 0 |
| 不需要 | 188 | — |
| 合计 | **246** | 8 份文档、56 个分类逐条判定，逐条表见附录 A |

**分批**按 t1153 的系统能力顺序排，和任务单原建议的第一批有调整，理由见 §3。

1. **B1 基础能力（先做）**：
   - 交易日历入库。
   - 复权和权息：后复权日线，加分红送转。
   - 北交所日线。
   - 指数基准：沪深300 及另外 7 只宽基。
   - 证券每日状态和历史涨跌停价。
   - 历史上市、退市名单：以交易所来源为主，麦蕊上市日做对账。

   B1 支撑市场页，也是可复现回测的地基。
2. **B2 已设计策略的实际依赖**：
   - 财务三表加股本。
   - 个股资金流。
   - 交易所公告。
   - 申万一级。
   - 板块资金流。
3. **B3**：因子截面（因子页），以及因子历史序列（建议接）。
4. **B4**：其余建议项，例如两融、龙虎榜、业绩预告和快报、北交所财报、全市场实时、ETF 列表、概念。

**限频口径（t1153 更正）**：钻石版是每日量和总量不限，**并不是不限频**。官网 getlicence 页写的「专属服务器不限频」属于企业档。所以每个端点都取「端点官网限频」和「团队共享限额」两者中较低的那个：

- **标准档**：官网钻石档是 6000 次/分（`chk_hsdata#api-1` 频率栏），团队共享是同证书滚动 60 秒 ≤5000（`/workspace/team/rules/TEAM-RULES.md` §t1148）。取 **5000**，这 5000 是全部请求合计，含实时、例行、重试和回补。
- **完整历史分钟**（`chk_hsdata#api-347/348/349`）：**60 次/分**。
- **全市场实时**（`chk_hsdata#api-245`）：**1 次/分**。packs 页写的是约 3 次/分，取较低的 1 次。
- **因子接口**（`chk_factordata#api-330`）：限频同证书档位，`/factor/batch` 一次**计 10 次**。

**额度口径（t1155 ④ 落实）**：

- 上限照 §t1148：同证书滚动 60 秒 ≤5000，是**上限**，不是目标。
- **补采 3000 次/分只是首档建议**，实时和例行优先；补采只用剩余额度，由编排者按实际观测上调或下调。
- **加权端点分两个数报**：
  - 「HTTP 次数」是真实请求个数。
  - 「额度单位」是官网写的计次权重，例如 `/factor/batch` 一次计 10（`chk_factordata#api-330`），`/factor/all`、`/factor/history` 的权重以官网因子页各接口「计 N 次」为准，历史文档记 5（`readers-4-write.md` §2.2，权重本身**未验证**）。
  - 扣额按额度单位，不按 HTTP 次数。
- **出口侧扣额**：`app/ingest/bucket.py` 的 `TokenBucket.try_take(now, n)` 支持一次取 n 个令牌。`Call` 对象能否携带权重、调度器是否按权重取，**我没有核实，未验证**，列入 I-B3-1 验收。
- **边界测试用假上游**，不压测供应商，见 §4 的 I-B3-1 与 §7 的 U14/U18。

## 1. 复核审计 P0/P1 口径，并对照同类产品逐类判定

### 1.1 审计口径复核

审计 §1.2 把 P0 定为「P0 特征或已上线页面的唯一源，且生产未采」，P1 定为「降级但不为空」。这个口径**保留**，但有两处修正：

- **修正 1**：审计按「特征需求」排序，t1153 要求按「系统能力」排序。为此把交易日历（审计 P1）、复权权息（审计没有单列）、证券状态和涨跌停历史（审计 P2）**升为必须并放进 B1**。理由：
  - 三张卡的价格规则统一用 qfq@as_of，依据是 `docs/strategies/cards/sw_ma_trend_pullback.md` 的「时点/单位/复权/预热」节：`x_qfq(d)=x(d)×A(d)/A(T)`。没有 A(d)，任何回测都不能复现。
  - 日报原编号 5–8、26–29、47–50、68–71、89–92 是 qfq 帧键，属于「输入或预热」。
- **修正 2**：审计把 `/hszg/list`（api-4）列为 P0，作为 F26 的来源。本方案改用 `/hslt/primarylist` 加 `/hslt/sectors`（`chk_hsdata#api-289/290`）作为申万一级的主源，api-4 降为建议。理由：
  - api-290 的说明直接以「1000SW1交通运输」这种申万一级名称返回成分股。
  - api-4 是全品类树（含基金、债券、美股等），要先筛叶子节点才能定位，开销和歧义都更大。

审计的 13 个 P0 中，其余 11 个本方案全部保持为必须：财务四表、资金流、公告、北交所日线、指数日线、两个板块资金流、因子批量和 primarylist。

### 1.2 同类 A 股个人投资研究/决策助手必备数据，逐类判定

| 数据类 | 同类产品为什么必备 | 本方案判定（接口） | 代码入口 |
|---|---|---|---|
| 全市场行情：日线、分钟、实时 | 市场页、个股页、所有策略的基础输入 | 必须：api-247 日线（补 b 后复权）、api-297 北交所日线、api-248 多股实时、api-337 Pro 历史 1 分钟、api-367 当日分钟。建议：api-245 全市场实时、api-347 完整历史分钟、api-339/368 指数分钟。不需要：技术指标类，由本地自算 | 247(n)/248/337/367 |
| 证券主数据：上市、退市、状态 | 当日证券池、上市年龄 `min_list_days`、停牌和 ST 过滤，是幸存者偏差控制的核心 | 必须：api-1/274/285 名单（有代码入口）、api-249 基础信息（上市日 od、停牌 is、当日涨跌停）。历史退市名单不由麦蕊提供，见 §5 | 名单有代码入口 |
| 交易日历 | 有效 K 计数、T+1、预热 | 必须：api-342 | 部分 |
| 复权和权息 | qfq@as_of 和可复现回测 | 必须：api-247/297 的除权方式 b（后复权）、api-38 近年分红。建议：api-39 近年增发 | 否 |
| 指数基准 | 大盘状态 `f.market_regime_idx`，三张卡都用，取沪深300；市场栏 | 必须：api-251、api-254。建议：api-277 京市指数列表 | 否 |
| 基本面：财务三表和股本 | PE/PB/ROE、净利同比、现金流质量，W-01 的 V2 否决条件 | 必须：api-255/256/257/259。建议：api-258 主要指标、api-262 股东数、北交所 api-298/299/300/302、全市场 api-105/106/107 业绩报表/预告/快报 | 否 |
| 资金流 | 主力净流入 20 日 F21（W-01） | 必须：api-273 区间版（st/et）、api-113/114 板块资金流 | 否 |
| 公告和事件 | 风险公告数 F23、N-01 组件 | 必须：api-295。建议：api-71 今日交易提示、api-75 解禁、api-74 大宗交易、api-78 龙虎榜 | 否 |
| 行业和板块 | 申万一级 F26、行业相对强弱 ind_rs20、集中度 W3 | 必须：api-289/290。建议：api-4/6/288 概念归属 | 否 |
| 涨跌停和情绪 | 涨跌停计数 F38 相关，日报 17–19 等 | 必须：api-250 历史涨跌停价（可再由日线本地派生计数）。建议：api-14/15/18 涨停、跌停、炸板股池（官网说明只能取约 30 天） | 否 |
| 两融 | 杠杆情绪，同类产品常见 | 建议：api-72/73 | 否 |
| 因子 | 因子页；F02/F08/F09/F10/F33 | 必须：api-317 因子列表、api-330 批量。建议：api-318 分类树、api-333 因子历史序列 | 否 |
| 北交所 | 持仓和自选可能含北交所；用户 t1119 要求全市场补采含北交所 | 必须：api-274 名单（有代码入口）、api-297 日线。建议：api-298/299/300/302 财报、api-341/369 分钟 | 名单 |
| 基金、可转债、港股通、逐笔、五档 | 本系统只做 A 股个股的日线级决策 | 不需要，逐条理由见附录 A | — |

## 2. 每个要接项的契约（必须项全列，建议项见 §2.3）

### 2.1 公共约定，适用于每一项

- **出口**：只能走 `src/backend/app/ingest/egress.py`。该文件头写明「Only this module may open a socket to Mairui」，即唯一出口。
- **限速和调度**：走 `app/ingest/core.py` 的 IngestCore、`bucket.py` 令牌桶、`scheduler.py` 优先级。不开第二出口。HALT 和 `upstream_halted` 一律不清（§t1139 条款延续）。
- **原始响应**：入 `raw_payloads`（库内），不进 Git。
- **测试**：只用虚构代码 999991–999995.SH；北交所和深圳另用**合法格式的虚构代码**做交易所对照（`999991.BJ`–`999995.BJ`、`999991.SZ`–`999995.SZ`，6 位数字加交易所后缀，格式出处 `app/master/terms.py:121` 的 `[0-9]{6}\.BJ`），**不用真实代码**，也**不再用 `.SH` 代码冒充北交所**；外呼用 egress 的假 `transport`（egress.py 文件头写有「Callers pass a fake transport in tests」）。不连真实 PG 之外的任何外部服务。真实 PG 测试读 `AIA_TEST_DATABASE_URL`，0 skip。
- **每一项都要写**：日报 108 原编号、历史起点和预热、PIT（首次可见和修订）、端点来源或本地计算、预算和较低限频、替代来源和仍未覆盖的部分（t1153）。
- **请求量口径**：
  - 沪深 5222 只，北交所 355 只。出处 `MAIRUI-OFFICIAL-LIMITS-1201.md:287`，该行自注为任务给定口径。
  - 「×1」表示单只股票一次请求、用 st/et 取多日。**单次返回行数上限未验证**（U1），超出上限就要按年切片，请求量会乘以切片数。
- **历史起点分三层，不要混用（t1155 ①）**：
  - **策略首段**：策略卡和验证窗口要求的最小历史，**不是全市场补采的终点**。
    - 最低要求 = 279 个交易日：卡的验证窗口 `lookback_trading_days: 120`，加 W-01 参数上界预热 139，再加远期评价 20 日。
    - 建议首段起点 **2019-01-02**：覆盖科创板开板（2019-07）后的完整板块结构。
    - 财报首段 **st=20170101**：TTM 和同比需要前推 5 个季度。
    - 2017、2019 只是首段起点，用来决定「第一轮先补多远」。
  - **授权最早可得日**：供应商端点实际能给的最早日期，**逐数据集另列，见 §2.1a**。全市场补采的目标是补到这一天；官网没写的标「未验证」，由运维席用只读小样探到（U1/U20）。
  - **滚动续补**：补到最早可得日之后，每个交易日增量，加每周兜底回看。见 §2.1a 末列。
- **日报 108 原编号的规律**：5 只股票各 21 条，第 k 只（k=0..4）的基号 b=4+21k。
  - 帧键：b+1..b+5。
  - 资金：b+6。
  - 基本面 6 键：b+7..b+12。
  - 涨跌停 3 键：b+13..b+15。
  - sw_l1：b+16。
  - 大盘 2 键：b+17、b+18。
  - ind_rs20：b+19。
  - ann_risk：b+20。

  另有顶层 #1 市场栏，#2 和 #3 与麦蕊无关。出处是 `table108.md` 第 1–24 行的逐行字段。

### 2.1a 各数据集：策略首段、授权最早可得日、滚动续补（t1155 ①）

| 数据集 | 策略首段 | 授权最早可得日（出处） | 滚动续补 |
|---|---|---|---|
| 交易日历 M1 | 2019 起 | 官网写「约自1990起」（`chk_hsdata#api-342`）；实际起点未验证（U11） | 每日刷新当年、次年；次年未公布 404 记「未公布」 |
| 日线 M2/M3（沪深北） | 2019-01-02 | 官网未写；各股上市日 `od` 可作上限（`chk_hsdata#api-249`）；实际最早日**未验证**（U1/U3） | 每个交易日增量一天；每周回看近 20 个交易日核对除权后的变化 |
| 指数日线 M4 | 2019-01-02 | 官网写「不设置开始时间和结束时间则为全部历史数据」（`chk_hszsdata#api-254`）；最早日未验证（U8） | 每日增量；每周回看近 20 日 |
| 涨跌停历史 M6 | 2019-01-02 | 官网同样写「不设置…则为全部历史数据」（`chk_hsdata#api-250`）；最早日未验证 | 每日由 M5 接替，每周回看 |
| 证券状态 M5 | 无历史 | **无历史端点**：只能从首次采集日起（`chk_hsdata#api-249` 是当日快照） | 每日全量 |
| 权息 M7 | 2019 起 | 「近年」多少年未验证（U16）；更早用通达信 gbbq（`app/ingest/gbbq.py`），其覆盖起点也未验证 | 每周全量；除权日前后每日核对 |
| 财务四表 M8 | st=20170101 | 官网写「不设置…则为全部数据」（`chk_hsdata#api-255`）；最早日未验证（U1） | 披露季每日按公告拉对应代码；每周近 18 个月兜底 |
| 资金流 M9 | 2019 起 | **未验证**（U5）；官网只写单次 st/et ≤365 自然日（`chk_hsdata#api-273`） | 日常取最近 1 个交易日；收盘后定稿回执再追加一版 |
| 公告 M10 | 2019 起 | **未验证**（U6） | 每日 st=T；每周回看近 30 日 |
| 板块成分 M11 | 无历史 | **成分只有当前值**（`chk_hsdata#api-290`、`docs/mairui-fit-matrix.md:49/54`，经 readers-4-write §3 引用） | 每周全量，变化当日开新段 |
| 板块资金流 M12 | 无历史 | 有无历史未验证（U9） | 每日 1 次 |
| 因子 M13 | 2019 起 | packs 写「逐股上市日起算（如 000001 自 1991 年）」，仓库实测到 2025-05-06，二者冲突，**未验证**（U10） | 每个交易日截面 |

**补采顺序**：先补策略首段，再向前补到授权最早可得日。每一轮都记「已补到哪一天」，这个游标就是下一轮的起点。

### 2.2 必须项契约表

列说明：「接口（出处）」一列括号里给出处页面和锚点；「现有表」指 `migrations/versions` 里已有的表。

| # | 接口（出处） | 系统功能/页面 | 108 原编号 | 表/字段契约（主键） | 采集方式 | 历史起点/预热 | PIT（首次可见/修订） | 预计请求量（一次回补 / 日常） | 较低限频 | 依赖 | 档 | 批 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| M1 | `/tcalendar/list/{年份}`（chk_hsdata#api-342） | 有效 K 计数、T+1、全部页面的交易日 | 间接影响全部帧键 | 现有表 `trading_calendar(date PK, is_open)`，扩 `source, first_seen_at, fetched_at` | 按年全量；官网说明「每交易日全量覆盖更新」 | 1990 起（官网写「约自1990起」，起点未验证 U11） | 未来年份节假日的公布日即首次可见；修订按 first_seen_at 记版本 | 37 次（1990–2026）/ 每日 2 次（当年、次年；次年可能 404） | 5000 共享 | 无 | P0 | B1 |
| M2 | `/hsstock/history/{code}/d/b`（chk_hsdata#api-247，除权方式 n/f/b/fr/br 出自该页说明） | qfq@as_of 的 A(d)；技术面帧键 | 5–8、26–29、47–50、68–71、89–92 | 现有表 `daily_bars(code, trade_date, adj_type) PK` 写入 adj_type=hfq；**不新建 `adj_factors`**：复权因子落现有只追加表 `app.horizon_input_versions`（`app/db/tables/horizon.py:22`，列含 `supersedes_id`、`version_hash`；读写经 `app/features/horizon_adjust_factors.py`），因子 = hfq_close/raw_close 由本地计算，与 READERS-4 §4.3「供应商因子不进 `raw.factors`」一致 | 全量一次，用 st/et；之后每日增量 | 策略首段 2019-01-02（非终点，向前补到授权最早可得日，§2.1a）；预热上限 139 根 | 后复权锚定在上市日，历史值随新除权「不变」，这是设计预期，**未验证**（U2）。**同一交易日内因子被修订时保留两版**：同一业务键下第二次取到的内容 `version_hash` 不同，就**追加**一行（`supersedes_id` 指向前一版），前一版不改、不删；两版各有自己的 `fetched_at` 和可见时点。读侧取「可见时点 ≤ 截点」里最新的一版，所以截点早于修订取到时刻的复跑看到第一版，晚于的看到第二版；内容相同的重放不增版本。M13 的供应商因子同理（`factor_value_versions` 的 `revision`） | 5222 / 5222 | 5000 共享 | M1，已有代码入口的 n 日线 | P0 | B1 |
| M3 | `/bj/history/{code}.BJ/d/{n,b}`（chk_bjdata#api-297） | 北交所日线：市场页、持仓页 | 无（日报 5 只均为沪深） | 同 M2，source=mairui；删除 `daily_bars.py:256` 对 .BJ 直接返回 (200, None) 的跳过 | 同 M2 | 同 M2 | 同 M2 | 710（n 和 b 各 355）/ 710 | 5000 共享 | M1 | P0 | B1 |
| M4 | `/hsindex/list`（chk_hszsdata#api-251）、`/hsindex/history/{code}/d`（chk_hszsdata#api-254） | 大盘状态 `f.market_regime_idx`（三张卡都用，取沪深300）；日报市场栏 | **1**；21、22、42、43、63、64、84、85、105、106 | `daily_bars` 用指数代码，adj_type=none，source=mairui_index；先采 8 只：000300.SH、000001.SH、399001.SZ、000905.SH、000852.SH、399006.SZ、000688.SH，北交所 899050 能否用 api-254 取未验证（U8） | 列表每日 1 次；日线全量一次，之后每日增量 | 策略首段 2019-01-02，再补到最早可得日（§2.1a）；大盘状态需 61 根基准加前态（出处 ADMIN-DATA-COVERAGE-20261201.md「多少数据才够」表 S-01 行） | 指数日线 T 日 15:30 之后可见（官网 api-254「日线以上数据每日下午15:3…」） | 9 / 9 | 5000 共享 | M1 | P0 | B1 |
| M5 | `/hsstock/instrument/{code}`（chk_hsdata#api-249，字段 od/is/up/dp/fv/tv 出自该页字段表） | G-01 停牌/上市年龄过滤；当日涨跌停价；流通股本 | 17–19 等涨跌停键的当日值 | 新表 `security_status_daily(code, trade_date) PK, list_date, suspend_days, limit_up, limit_down, float_shares, total_shares, source, first_seen_at` | 每日全量，官网「每日1点」更新 | 从首次采集日开始（无历史） | 采集时刻即首次可见；**过去的状态不能回补**，见 §5 | 0 / 5222 | 5000 共享 | 名单 | P0 | B1 |
| M6 | `/hsstock/stopprice/history/{code}`（chk_hsdata#api-250，字段 t/h/l） | 历史涨跌停价，用于回测「是否可成交」和涨跌停计数 | 17–19、38–40、59–61、80–82、101–103 | 写入 M5 表的 `limit_up/limit_down`，source=mairui_stopprice，不覆盖 M5 当日值，按 source 区分 | 全量一次（官网写「不设置开始时间和结束时间则为全部历史数据」） | 策略首段 2019 起，全量请求即取到最早可得日（§2.1a）；涨跌停计数 20 日窗口 | 是否随历史 ST 身份变化未验证（U13） | 5222 / 0（日常由 M5 接替） | 5000 共享 | M1 | P0 | B1 |
| M7 | `/hscp/jnfh/{code}`（chk_hsdata#api-38，字段 sdate 公告日 / cdate 除权除息日 / give / change / send） | 权息事件，用于和 M2 推出的 A(d) 交叉核对 | 同 M2 | 现有表 `ex_rights_events(code, ex_date, source) PK`，source=mairui_jnfh；新增 `announced_on`（=sdate） | 全量一次，之后每周 1 次 | 策略首段 2019 起；「近年」具体多少年未验证（U16）；更早的用通达信 gbbq（`app/ingest/gbbq.py`） | **首次可见 = sdate 公告日**；除权日 cdate 之前不得用于 A(d) | 5222 / 5222 每周 | 5000 共享 | 无 | P0 | B1 |
| M8 | `/hsstock/financial/{balance,income,cashflow,capital}/{code}`（chk_hsdata#api-255/256/257/259；字段 jzrq 截止日、plrq 披露日；股本表 bdrq 变动日、plrq 公告日） | 个股财务页；F22、F42–F48；W-01 的 V2 否决 | 11–16、32–37、53–58、74–79、95–100 | **不新建表、不扩旧表 `market.financial_reports`**，按 READERS-4 已定契约（`/workspace/team/reports/G-ARCH-READERS-4-WRITE.md` §1.1、§1.6、§4.4；PR #622 OPEN，头 3e9db4ce；迁移并入 0047/PR #630）写 `market.financial_report_versions`：键 `(source, source_licence_id, issuer_id, security_class, report_type, period_end, revision)`，只追加，`supersedes_id` 重述链，`available_from`、`fetched_at/first_seen_at/ingested_at` 全为 NOT NULL，经 `reader_ingest_batches/receipts` 回执入账，读侧 `OwnedFinancialsReader` 按当前 active 许可过滤。`report_type` 契约内是 balance/income/cashflow/pershareindex；**capital（股本，api-259）不在其中**，READERS-4 §2.2 写「独立落本人股本凭据」。本方案的缺口：capital 要进同表须由架构师在 #622 追加一行类型（依赖 D-M8-1，未决），否则 F47 pb_pit 无股本。旧表保留不迁（READERS-4 §1.1）。本方案原先「加唯一键 `(code, report_type, period_end, payload_hash)`」**作废** | 全量一次用 st/et；增量：每日对 M10 中当日出现定期报告公告的代码拉对应表，另每周做一次近 18 个月全量兜底 | 策略首段 st=20170101（TTM 加同比），之后补到最早可得日（§2.1a） | **available_from = max(公告日的下一开市日北京 09:30, fetched_at, first_seen_at, ingested_at)**，下限出处 `src/backend/app/reports/dimensions.py:175`、READERS-4 §1.6 第 4 条；缺 `announce_date` 的版本排除。重述追加新版本并以 `supersedes_id` 链接，不覆盖。麦蕊返回的是否「最新修订覆盖旧值」未验证（U4）。金额单位：net_profit（`income.gsmgsyzzdjlr`）源为元，样本已实测（READERS-4 §4.4 引 `feature_spec.md:441`）；现金流量表单位和其余字段映射**未验证**（READERS-4 U5），单位未证的列入库为 NULL | 20,888 / 每周 20,888，加披露季每日 ≤4×当日披露数 | 5000 共享 | M1、M10；READERS-4 的 0047 迁移合入；账户清除与只追加冲突（READERS-4 §1.6 第 12 条）由人类定案**之前不得开写** | P0 | B2 |
| M9 | `/hsstock/history/transaction/{code}?st&et`（chk_hsdata#api-273：「同时传 st 与 et…单次最多 365 个自然日」「仅一侧有参返回 422」） | 个股资金页；F21 `main_net_20d`（W-01） | 10、31、52、73、94 | 按 READERS-4 契约写 `market.fund_flow_versions`（业务键 `(code, trade_date)`，只追加，含 `is_final/is_suspended`、可见时点 `available_at`；旧表 `market.fund_flows` 保留不迁）。`main_net` 及分档净额的源单位**未验证**，核实前规范化列为 NULL，只留原始四字段作审计凭据（READERS-4 §4.4） | 回补按 365 天切片；日常不带 st/et，只返回最近 1 个交易日 | 策略首段 2019 起 → 8 片/只，之后补到最早可得日（§2.1a，未验证）；窗口 20 日、至少 15 根有效 K（ADMIN-DATA-COVERAGE W-01 行） | 盘中约每 30 分钟刷新，网站公告写 15 分钟，口径冲突未验证（U5）；**可见门槛采 READERS-4 的口径**：`fetched_at ≥ 交易日北京 15:00` 之前取得的只作盘中证据；定稿须独立回执追加 `is_final=true` 一版。15:40 为暂定更新时间，未验证；本方案原先写的「16:00 为终值」**作废** | 41,776 / 5222 | 5000 共享 | M1；0047 迁移合入；账户清除定案前不开写 | P0 | B2 |
| M10 | `/hsstock/announcement/{code}?st&et&lt`（chk_hsdata#api-295，参数 st/et/lt 出自该页参数表） | 公告页；F23 `ann_risk_count_10d`；N-01 | 24、45、66、87、108 | 按 READERS-4 §1.4/§4.4 的 `market.announcement_versions`（业务键 `(code, announcement_key)`，`published_precision` ∈ date/time，只追加；P2 阶段建，**表尚不存在**）。旧表 `announcements` 保留，不加唯一键 | 回补按年 st/et；日常 st=T | 策略首段 2019 起，之后补到最早可得日（§2.1a，U6 未验证）；窗口 10 个交易日 | 日期精度的公告不得以披露日 00:00 作可见时点；可见时点 `available_at ≥ first_seen_at`（READERS-4 §4.4）；本方案原先「没有时分时按 T 日收盘后可见」**作废**，改按此口径 | 5222×年片数（未验证）/ 5222 | 5000 共享 | 0047 迁移合入后的 P2 阶段迁移（READERS-4 §1.6 第 1 条）；账户清除定案前不开写 | P0 | B2 |
| M11 | `/hslt/primarylist`、`/hslt/sectors/{一级板块名}`（chk_hsdata#api-289/290） | F26 `sw_l1`；ind_rs20 用成分股日线本地计算；W3 集中度 | 20、41、62、83、104（sw_l1）；23、44、65、86、107（ind_rs20，本地计算） | 新表 `industry_membership(code, scheme, sector_name, valid_from) PK, valid_to, first_seen_at`；scheme='sw_l1_broker' | 每周全量（官网「每日16:20」更新，周频已够） | 从首次采集日开始；**历史成分无官方端点**，见 §5 | 成分变化在发现日开新段；历史段不回补 | 1+K / 1+K 每周（K≈31 是申万一级个数的常识值，未验证 U7） | 5000 共享 | 名单、M2（ind_rs20） | P0 | B2 |
| M12 | `/hibk/zjhhy`、`/hibk/gnbk`（chk_hanalyse#api-113/114） | `/market/sector-flows` 页（现在是空态，见 `sector_flows.py:43`） | 无 | 新表 `sector_fund_flows(trade_date, scheme, sector_code) PK, payload, first_seen_at` | 每日 1 次，15:40 之后（官网更新时间） | 从首次采集日开始；有无历史未验证（U9） | 采集日即可见 | 0 / 2 | 5000 共享 | 无 | P0 | B2 |
| M13 | `/factor/list`（chk_factordata#api-317）、`/factor/batch`（chk_factordata#api-330：codes ≤50、factor_ids ≤20、trade_date 可选） | 因子页；F02/F08/F09/F10/F33 | 无直接编号（因子页空态） | `feature_catalog` 加 vendor 因子目录；因子值按 READERS-4 §4.4 写 `market.factor_value_versions`（键 `(code, trade_date, factor_set_version, factor_id)`，只追加，P2 阶段建，**表尚不存在**）；`factor_id` 原样存接口实返，单位未证的值读方返回 null；旧表 `factor_values` 保留 | 每日截面：⌈5222/50⌉=105 次 × G 组，G=⌈82/20⌉=5 | 策略首段 2019 起；最早可得日 packs 写 1991，fit-matrix 实测到 2025-05-06，二者冲突，未验证（U10） | available_from = T 日 16:30 之后（官网主题因子「每个交易日 16:30 后」） | — / **525 次 HTTP = 5,250 额度单位**（105 批 × 5 组 × 每次计 10），单日超过 1 分钟额度，须分摊到 ≥2 分钟；加权取法见 §0 额度口径 | 5000 共享，每次计 10 | M1 | P1 | B3 |
| 有代码入口 7 | api-1/274/285 名单、247(n)、248、337、367 | — | — | 不变 | 不变 | — | — | 现有用量 | 5000 共享 | — | — | — |

**预算汇总（理论下限，按 5000 次/分；建议补采通道 3000 次/分）**：

| 批次 | 一次回补请求数 | 按 5000/分 | 按 3000/分 | 日常每日新增 |
|---|---:|---:|---:|---:|
| B1 | M1 37 + M2 5,222 + M3 710 + M4 9 + M6 5,222 + M7 5,222 = **16,422** | ≥3.3 分 | ≥5.5 分 | M1 2 + M2 5,222 + M3 710 + M4 9 + M5 5,222 ≈ **11,165**（另有 M7 每周 5,222） |
| B2 | M8 20,888 + M9 41,776 + M10 5,222×年片（策略首段 2019 起按年切 8 片则为 41,776）+ M11 32 ≈ **104,472** | ≥21 分 | ≥35 分 | M9 5,222 + M10 5,222 + M12 2 ≈ **10,446**（另有 M8 每周 20,888，M11 每周 32） |
| B3 | 因子历史按 trade_date 回补：每天 5,250 计次 × 交易日数，1 年约 1.31M 计次，按 5000/分约 4.4 小时 | — | — | 5,250 计次 |

以上请求数按**策略首段**起点估算，不含向前补到授权最早可得日的部分（§2.1a，起点未验证）。没有计网络时延、失败重试和单次行数上限导致的切片，实际吞吐由运维席观测。B3 一行分报两个数：HTTP 次数 = 105×5 = 525 次/日，额度单位 = 525×10 = 5,250/日。

### 2.3 建议项（32 个，逐条见附录 A）

建议项的契约都沿用 §2.1，放在 B4，档位 P2。下面是要点。

- **api-245 全市场实时**：1 次/分，取官网较低值，替代 ssjy_more 对全市场的轮询。
- **api-347 完整历史分钟**：60 次/分，走 pro 域名。
  - 用途：分钟线深度回补。
  - 量级：5222 只 × 年数，约 87 分钟/年。
- **api-72/73 两融、api-74 大宗、api-75 解禁、api-78 龙虎榜、api-71 今日交易提示**：都是全市场每日 1 次，入 `market_events`（现有表）。
- **api-105/106/107 业绩报表、预告、快报**：按年度和季度取全市场，用作 M8 之前的更早可见源。PIT 用公告日。
- **北交所财报 api-298/299/300/302**：和 M8 同一契约，355×4=1,420 次。
  - 文档示例代码写成「920547.SZ」，疑为笔误（未验证 U17）。
- **api-258、api-262**：财务主要指标和股东数，和 M8 同表，report_type 扩充。
- **api-4/6/288**：概念归属，入 `industry_membership`，scheme=concept。
- **api-14/15/18**：涨停、跌停、炸板池，官网说明「可获取30天左右」。只做滚动 30 天，不作回测源。
- **api-277、api-284**：京市指数列表、ETF 列表（券商数据），每日 1 次。
- **api-339/341/368/369**：指数和北交所的 Pro 分钟、当日分钟，沿用现有分钟入库路径。
- **api-318/333**：因子分类树、因子历史序列（单只 × 单因子，量大）。只在 B3 的 batch 不能按 trade_date 回溯时启用。
- **api-39**：近年增发，用作权息补充。

## 3. 分批顺序和理由

任务单原建议的第一批是：财务三表加股本、个股资金流、北交所日线、沪深300。本方案调整为：

- **B1 = 日历 + 复权权息 + 北交所日线 + 指数基准（含沪深300）+ 证券状态和涨跌停史**。
- 财务、资金、公告移到 **B2**。

理由有三条：

1. **t1153 定案**明确要求先做市场页和可复现回测的地基。
2. **依赖关系**：
   - 财报 PIT 的 available_from 要靠交易日历推「下一交易日」。
   - 资金流 20 日窗口要按有效 K 计数，而有效 K 需要日历和停牌状态。
   - 没有 B1，B2 采来的数据也不能按历史当日复跑。
3. **成本**：B1 的回补只有约 1.6 万次（≥3.3 分钟），能最快让市场栏（#1）和 15 条大盘键（21/22 等）从缺源变为可算。

B2 的实现单可以和 B1 **并行开发**，只是**采集上线**排在 B1 验收之后。

B2 的**写入**另有一道前置：READERS-4 的版本表迁移（0047/PR #630）合入，且账户清除与只追加的冲突由人类定案（`G-ARCH-READERS-4-WRITE.md` §1.6 第 11、12 条）。在此之前，B2 的实现单只能做到「假上游加假库」的开发和测试，不得开启真实写入。

## 4. 实现单（可派 tmux）

每张单的通用验收：
- 测试只用虚构代码：沪市 999991–999995.SH，深市 999991–999995.SZ，北交所 999991–999995.BJ（合法格式虚构，只作交易所对照）；外呼用假 transport。真实 PG 测试读 `AIA_TEST_DATABASE_URL`，0 skip。
- 新测试登记进 ci-groups。不用 `getattr(row, col)`。
- 不碰 HALT，不用 `--apply`。真实请求只由运维席发。

B1 各单：

B1 的三张迁移单（I-B1-1 交易日历、I-B1-2 复权与权息、I-B1-5 证券状态与主数据有效段）不预占编号，按合入顺序串行取号：每张在合入前只用普通 merge（`git merge origin/main`）把当时的 main 同步进本分支（禁止 rebase、禁止强推），再取当时 main 上 alembic 唯一 head 的下一号作为本单 revision，down_revision 指向该 head；禁止出现多个 head，也禁止使用 merge revision。以 #630 头 `aca999b7` 为基点示例：当时唯一 head 为 0046，本单取 revision=0047、down_revision=0046（文件 `src/backend/migrations/versions/0047_readers_4_p1_versions.py`，`revision = "0047"`，`down_revision = "0046"`）。此后若 B1 第一张合入时 main 的唯一 head 已是 0047，则取 0048←0047，依此类推。CI 已校验 `alembic heads` 只有 1 个，且 down_revision 必须是单值、链连续、无分叉：`tests/backend/unit/test_tb110_migration_heads_chain_t_t70b.py` 的 `test_migration_heads_single_and_chain_continuous`（登记于 `tests/ci-groups.yaml` 的 parallel 组）。

| 单号 | 目标 | 验收要点 |
|---|---|---|
| I-B1-1 交易日历入库（M1） | 迁移扩 `trading_calendar`；采集年份列表写入；`verify_licence.py` 不变 | 夹具给 3 个年份的虚构响应，库里 is_open 行数和响应一致；次年 404 时记为「未公布」而不是报错；重复采集按 first_seen_at 不重复 |
| I-B1-2 后复权和复权因子（M2+M7） | 日线增加 adj_type=hfq 路径；复权因子由本地计算后写现有只追加表 `app.horizon_input_versions`（经 `app/features/horizon_adjust_factors.py`），**不新建 `adj_factors`**；ex_rights_events 加 source=mairui_jnfh；对账脚本对比 A(d) 和权息推算 | 999991.SH 夹具在 2026-06-15 除权：①as_of=06-12 的 qfq 等于不复权值；②as_of=06-16 的 qfq 用 A(06-15)；③sdate 晚于 as_of 的分红不参与计算；④和 gbbq 对账差 ≤1 分时通过，超过时两份原值都留存；⑤**同日修订两版**：同一交易日内先后两次取到不同的因子，库内追加两行（`supersedes_id` 链接），两行都不被改写，截点在两次取得之间时复跑得到第一版，之后得到第二版，同内容重放不增版本 |
| I-B1-3 北交所日线（M3） | 去掉 `daily_bars.py:256` 的 .BJ 跳过，走 `/bj/history`；北交所计入全市场缺口补采；`.BJ` 与 `.SH/.SZ` 走同一个完整入口（名单 → 缺口计划 → 请求构造 → 解析 → 入库 → 读端 → 市场页统计） | 用**合法格式的虚构 `.BJ` 代码** `999991.BJ`–`999995.BJ`（格式 `[0-9]{6}\.BJ`），与 `999991.SH`、`999991.SZ` 对照，**同一套夹具**各走一遍完整入口：①路由对 `.BJ` 选 `/bj/history/…` 路径模板，对 `.SH/.SZ` 选 `/hsstock/history/…`；②假上游分别返回各自交易所的日线，入库后 `daily_bars` 里三个交易所各有行，`source` 和 `adj_type` 一致；③读端和市场页统计能读到 `.BJ` 行，且与 `.SH/.SZ` 同口径出现在 §6.1 的拆分表里；④北交所请求量计入共享桶，不另开出口；⑤`daily_bars.py:256` 原先对 `.BJ` 返回 (200, None) 的用例改为期望发出请求。**不再用 `999993.SH` 标 BJ**。注：`999991.BJ` 能否通过 `app/master/sync.py:332` 的北交所代码前缀规则（`92/8/4`）**未验证**（U23），不通过时夹具经登记入口写入，不走名单解析，但上列①–⑤不变 |
| I-B1-4 指数基准（M4） | 指数列表加 8 只日线入 `daily_bars`（source=mairui_index）；接通 `f.market_regime_idx` 和日报市场栏 | 虚构指数夹具 61 根以上时 regime 可算，不足时为合法空；日报 #1 和 21/22 类键从 source_unavailable 变为有值或明确 warmup 不足 |
| I-B1-5 证券状态和涨跌停史（M5+M6）以及 PIT 证券主数据 | 新建 `security_status_daily`；api-250 一次性回补；`securities` 增加历史有效段（借鉴 QC map file，见 §5）；上市和退市以交易所来源（`app/master/sources.py` 的 sse/szse delist、bse 分页）为主，麦蕊 od 只做对账 | 999992.SH 夹具：停牌日不计入有效 K；涨停收盘判定和 limit_up 一致；已退市夹具 999995.SH 在退市前的 as_of 仍在当日证券池 |

B2 各单：

| 单号 | 目标 | 验收要点 |
|---|---|---|
| I-B2-1 财务表（M8） | **先做对齐，后写代码**：逐项对照 READERS-4 已有的迁移（0047/PR #630 的 `financial_report_versions`、批次与回执表）、写入函数和读取契约（`G-BE-READERS-4-contract.md`、`G-ARCH-READERS-4-WRITE.md` §4.4），产出「已有/缺口」清单，**不重复建表**；缺口只限 capital 类型、采集调度和 F22、F42–F48 派生；接通个股财务读端（去掉 `security_financials.py` 显式空源） | 对齐清单随 PR 附上；PIT 例子见 §6.2；同一 period 出现两个版本时两行都留存，`supersedes_id` 指向前版；缺 `announce_date` 的版本被排除；0047 未合入或账户清除未定案时写入保持关闭 |
| I-B2-2 个股资金流（M9） | 回补按 365 天切片，日常取最近 1 日；写 `market.fund_flow_versions`；接通 F21 和资金读端 | 422（只传 st 或只传 et）不重试并报错；有效 K 不足 15 根时为合法空；15:00 前取得的只作盘中证据；源单位未证时规范化列为 NULL |
| I-B2-3 公告（M10） | 采集、去重，写 `market.announcement_versions`（P2 阶段表），接通 F23、N-01 和公告读端 | 同一 `announcement_key` 重复采集不新增版本；10 日窗口按交易日计；纯日期公告不按披露日 00:00 可见 |
| I-B2-4 申万一级（M11） | 新建 `industry_membership`；`sw_l1` 读端；ind_rs20 用成分股日线本地计算 | 板块名参数必须是一级名（api-290 原句）；用概念词时拒绝 |
| I-B2-5 板块资金流（M12） | 新建 `sector_fund_flows`；`/market/sector-flows` 读端接通 | 空态改为「采集日以来」，有覆盖边界提示 |

B3 和 B4：

| 单号 | 目标 | 验收要点 |
|---|---|---|
| I-B3-1 因子截面（M13） | 因子目录加 batch 截面；写 `market.factor_value_versions`；加权端点按额度单位扣额，分报 HTTP 次数和额度单位；分摊到 ≥2 分钟 | 50 只/组、20 因子/组的切分正确；**用假上游做边界测试**：①恰好 5000 单位的一分钟内第 5001 个单位被延后；②一次 `/factor/batch` 扣 10 个单位而不是 1 次；③重试也计入；④403（未开通）时停止该类并告警，不重试；⑤HTTP 次数和额度单位两个计数分开记录、分开断言；⑥`Call` 不能携带权重时，该单列为阻断项报给编排者（U22）。不压测供应商 |
| I-B4-* | 每个建议项一张单，按 §2.3 的契约 | 编排者按页面需求取舍 |

## 5. 同类借鉴：QuantConnect Security Master 与历史成分

本节区分两类内容：**「借鉴」**是 QC 的做法，**「A 股实证」**是本仓库和麦蕊文档里有证据的部分。

QC 出处有三处：

- US Equity Security Master：https://www.quantconnect.com/docs/v2/writing-algorithms/datasets/quantconnect/us-equity-security-master 。原文：数据集按日提供 map files 和 factor files，覆盖拆股、分红、退市、合并、代码变更。
- Corporate Actions：https://www.quantconnect.com/docs/v2/writing-algorithms/securities/asset-classes/us-equity/corporate-actions 。原文：拆股数据存于 factor files，退市时下发 Delisting 事件。
- Legacy Fundamental Universes：https://www.quantconnect.com/docs/v2/writing-algorithms/universes/equity/legacy-fundamental-universes 。原文：Security Master「free of survivorship bias」，传给选股函数的证券数取决于算法所处日期。

| QC 做法（借鉴） | 本方案落点 | A 股实证（有证据） | 仍未覆盖 |
|---|---|---|---|
| map file：永久标识加代码变更历史，最后日期视为退市 | `securities` 增加有效段（valid_from/valid_to），退市证券保留在当时的证券池 | 交易所退市名单来源已在 `app/master/sources.py`（`sse_delist_url`、`parse_szse_delist`）；麦蕊名单接口只返回当前证券（api-1 说明「获取基础的股票代码和名称」） | 代码变更（如吸收合并）的映射没有麦蕊端点；已退市代码能否查到日线和财报未验证（U3） |
| factor file：按日累计复权因子，回测只用当时已知因子 | 复权因子由后复权推出，写 `app.horizon_input_versions`，ex_rights 用公告日控制可见 | api-247 支持 n/f/b/fr/br；api-38 给出 sdate 公告日和 cdate 除权日 | 后复权历史值是否会被追溯修改未验证（U2） |
| 基本面按文件日（filing date）可见 | financial_reports.available_from = plrq 下一交易日 | api-255–259 返回 plrq 披露日 | 首次披露版本和修订版本的区分未验证（U4）；首次采集之前的修订历史无法重建 |
| 历史成分：按日期取成分，无幸存者偏差 | `industry_membership` 带有效段，指数成分同理 | 麦蕊 api-34 所属指数、api-5 和 api-290 只给**当前**成分 | **历史指数成分和历史行业归属：麦蕊没有端点**。替代来源（如中证指数和交易所的成分调整公告）的许可和可得性未验证，需另立单。在拿到之前，横截面回测按「采集日以来」标覆盖边界 |

## 6. 验收例子

### 6.1 本机页面对账（运维席在本机执行，真实数据，B1 上线后）

**选定样本**：最近一个已收盘交易日 T（例如 2026-12-01）的市场概览页，加沪深300。

**A. 按「目标日 × 交易所 × 唯一证券」分三类，互斥，合计 = 当日池**

| 类 | 定义（一个唯一证券代码只落一类） |
|---|---|
| 当日池 | T 日已上市、未退市的唯一证券代码，取自 `securities` 的有效段，不取「当前名单」；同一证券有多个代码时按有效段只计一次 |
| 有效收盘 | `daily_bars` 里有 T 日、不复权、`source=mairui` 的行，且收盘价有效（非空且 > 0） |
| 核实停牌 | 没有有效收盘，且有 T 日停牌证据（`security_status_daily` 的 `suspend_days ≥ 1` 带采集回执，或日线行带 `is_suspended`） |
| 缺口或未知 | 其余全部：没有日线、日线收盘无效、状态未知、状态只有名单没有证据 |

**B. 沪深与北交所拆报，不合并后再报**

| 目标日 T | 交易所 | 当日池 | 有效收盘 | 核实停牌 | 缺口或未知 | 实际可见收盘 | 覆盖率 |
|---|---|---:|---:|---:|---:|---:|---:|
| 运维填 | SH | | | | | | |
| 运维填 | SZ | | | | | | |
| 运维填 | BJ | | | | | | |
| 运维填 | 合计（仅作校验，不替代分行） | | | | | | |

- **断言**：每行 有效收盘 + 核实停牌 + 缺口或未知 = 当日池。合计行 = 三行相加。
- **实际可见收盘**是**页面经读取契约真的看得到的数**：当前 active 许可、可见时点 ≤ 现在。它可以小于「有效收盘」，例如证书不可用或可见时点未到。
- **覆盖率** = 有效收盘 ÷（当日池 − 核实停牌）。分母不含核实停牌。**它和「实际可见收盘」是两列，不互相折算**，缺口和未知也不从分母里扣。
- 参考量级：沪 2317、深 2905、北 355（`MAIRUI-OFFICIAL-LIMITS-1201.md:287`，任务给定口径，未验证）。

**C. 虚构夹具先验（测试席，B1 开发完成后跑，每个交易所 5 只，沪 `999991–999995.SH`、深 `999991–999995.SZ`、北 `999991–999995.BJ`）**

每个交易所的夹具一样：x1、x2 有收盘；x3 带停牌证据无日线；x4 无日线无状态；x5 有日线但收盘为空。BJ 另把 x2 的可见时点设在截点之后。

| 交易所 | 当日池 | 有效收盘 | 核实停牌 | 缺口或未知 | 实际可见收盘 | 覆盖率 |
|---|---:|---:|---:|---:|---:|---:|
| SH | 5 | 2 | 1 | 2 | 2 | 2 ÷ (5−1) = 50% |
| SZ | 5 | 2 | 1 | 2 | 2 | 50% |
| BJ | 5 | 2 | 1 | 2 | **1** | 50%（有效收盘不变，可见数更小） |

三个交易所走**同一个完整入口**，期望值由代码算出后与此表逐格比对；任一格不符即验收不通过。

**D. 三处读数必须一致（沪深300）**

- ① 页面上的沪深300 收盘值；
- ② `market.daily_bars` 中 code=000300.SH、trade_date=T、adj_type=none、source=mairui_index 那一行的 close；
- ③ `raw_payloads` 里对应那次响应的原值。

**E. 对账记录要写**：目标交易日；实际请求数（含失败分页）；新增唯一证券数；页面读数前后对比；B 表原样填满。格式沿用 ADMIN-DATA-COVERAGE-20261201.md「接手次序与验收」第 1 条。

### 6.2 按历史当日可知数据复跑（B2 上线后）

**先验后验**：先跑 A 的合成例（虚构数据），通过后再跑 B 的固定真实历史片段。

**A. 合成例（测试席，虚构数据）**

**夹具**：999992.SH 有三份财报版本。

- 2026Q1 利润表：plrq=2026-04-28，净利同比 +12%。
- 2026H1 利润表：plrq=2026-08-29（周六），首版净利同比 −3%。
- 2026-09-10 又出现 H1 的修订版：新版本，`supersedes_id` 指向首版，同比 −1%。

**复跑**：用 W-01 求值器跑三个 as_of，期望结果如下。

| as_of | 应使用的版本 | `f.np_yoy_latest` |
|---|---|---|
| 2026-08-28 | Q1 版本 | +12% |
| 2026-08-31（plrq 之后的下一交易日） | H1 首版 | −3% |
| 2026-09-11 | H1 修订版 | −1% |

**另外三条检查**：

- 同一 as_of 跑两次，输入快照的哈希和结论完全一致。
- 把修订版的 first_seen_at 改到 as_of 之后，2026-09-11 的结果回到 −3%。
- qfq 价格只用 as_of 时已公告的权息（和 I-B1-2 的夹具联动）。

**B. 固定真实历史片段（运维席只读取数，测试席复跑；原值只留库内，不进仓库）**

- **片段**：官网公司股本表的示例响应（`chk_hsdata#api-259`）给出 000001 的两行：
  - 变动日 20250331，公告日 20250331，已上市流通A股 19405571850；
  - 变动日 20250630，公告日 20250823（周六），已上市流通A股 19405600653。
  - 两行总股本同为 19405918198。
- **按当日可知的预期**（用示例值）：

| as_of | 应读到的版本 | 已上市流通A股 |
|---|---|---:|
| 2025-03-31（周一，公告当日 09:30 之前不可见） | 无 | 无（合法空） |
| 2025-04-01（周二 09:30 后） | 0331 版 | 19405571850 |
| 2025-08-22（周五） | 0331 版 | 19405571850 |
| 2025-08-25（周一 09:30 后，公告日 08-23 之后的第一个开市日） | 0630 版 | 19405600653 |

- **做法**：运维席在 B2 上线、写入启用后，对 000001.SZ 用 st/et 只读取一次股本表，核对库内两行的字段值是否与上表一致；测试席按上表四个 as_of 跑读端，再各跑两次比对输出哈希。
- **未验证**：
  - 官网示例响应与真实接口返回是否一致，**未验证**。
  - 这两行是首次披露版本，还是后来修订过的版本，**没有历史版本证据，未验证**（U4）。
  - 因此 as_of=2025-04-01 和 2025-08-22 的期望值只是「按示例首见」的预期；若真实接口给出的值不同，结论是「历史版本缺证」，不判通过也不判失败。
  - 本方案不对 000001 做任何其它真实数据声明。

## 7. 未验证项（23 项，真实请求只由运维席核实）

| # | 未验证项 | 涉及 | 核法（运维席，真实请求，按共享限额） |
|---|---|---|---|
| U1 | 各端点单次返回行数上限（日线全历史、财报、公告、涨跌停史） | M2–M10 | 选 1 只上市早的股票，st/et 取全历史，记录返回行数和是否截断 |
| U2 | 后复权历史值是否稳定；f、b 两种口径和权息自算是否一致 | M2、M7 | 同一代码隔一个除权日取两次 b，逐日比对 |
| U3 | 已退市代码能否查日线、财报、公告 | M2、M8、M10 | 取 1 个已退市代码，各请求 1 次 |
| U4 | plrq 是首次披露日还是最新修订日；修订是否覆盖旧值 | M8 | 取 1 只有更正公告的股票比对 |
| U5 | 资金流字段单位（元/万元）、「主力」定义、刷新间隔（30 还是 15 分钟）、最早起点 | M9 | 取 1 只股票全区间请求，对字段说明 |
| U6 | 公告历史起点、lt 上限、分类字段是否可用于风险分级 | M10 | 1 只股票按年请求 |
| U7 | primarylist 返回个数 K、名称格式、申万版本 | M11 | 请求 1 次 |
| U8 | api-254 是否接受北交所指数 899050；各指数历史起点 | M4 | 每只指数请求 1 次 |
| U9 | 板块资金流有没有历史 | M12 | 请求 1 次看返回日期 |
| U10 | 因子 trade_date 能回溯到哪天；每次计 10 是否计入 5000 | M13 | 取最早日期截面请求 1 次 |
| U11 | 交易日历最早年份和未来年份 404 行为 | M1 | 请求 1990 和次年 |
| U12 | api-249 的 is 字段语义；是否覆盖科创板和北交所 | M5 | 取 3 只股票 |
| U13 | 涨跌停史是否反映历史 ST 身份变化 | M6 | 取 1 只历史上被 ST 过的股票 |
| U14 | 钻石版端点 6000 次/分是否实际生效（本方案已取更低的 5000，只核上界） | 全部 | **不做供应商上限压测**；只用官方页面文字和既有被动回执（出口已记录的 HTTP 状态、`ip_limit` 升级记录）核对，不额外增加请求 |
| U15 | `bucket.py:25` 默认突发容量 = 10 秒的量，是否符合 §t1139「无初始突发」 | 出口 | 代码审阅，不需要真实请求，交后端或运维 |
| U16 | api-38「近年分红」覆盖多少年 | M7 | 取 1 只老股 |
| U17 | 北交所财报文档示例写「920547.SZ」，市场后缀是否为笔误 | B4 | 请求 1 次 |
| U18 | 全市场实时限频：1 次/分还是约 3 次/分 | B4 | 已按 1 次/分设计；同 U14，只用官方文字和既有被动回执核，**不压测** |
| U19 | ssjy_more 是否覆盖北交所和 ETF | 有代码入口 | 请求 1 次 |

| U20 | 各数据集的授权最早可得日（§2.1a 里标未验证的各行） | M2–M10、M13 | 运维席对每个数据集挑 1–2 只上市最早的股票，不带起止日期（官网写明「不设置则为全部」的端点）取一次，只记最早日期和行数 |
| U21 | READERS-4 的 `financial_report_versions` 能否容纳 capital 类型；#622 与 0047 的合入时点 | M8 | 架构师在 #622 增补，不需要真实请求 |
| U22 | `Call` 能否携带权重、调度器是否按权重扣额 | M13 | 代码审阅，交后端，不需要真实请求 |
| U23 | `999991.BJ`–`999995.BJ` 是否通过 `app/master/sync.py:332` 的北交所代码前缀规则（该处写 `92/8/4`）；不通过则夹具走登记入口而不走名单解析 | I-B1-3 | 后端写测试时核，不需要真实请求 |

## 8. 起草工具与审核

- Codex：起草情况见 §8.1（审核删减随附录一起写）。
- DeepSeek：未用。接口清单直接由 `apis.json` 加 Codex 脚本生成，计数有断言；时间也紧，没有再外送整理。
- 结论：由架构师本人逐条判定，没有外包。
- **r2（t1155）**：Codex 和 DeepSeek 均未使用。改动是对已有契约文档（READERS-4）的对齐和对任务单四点的逐条落实，全部由架构师直接撰写，出处逐条自核。
- **r3（t1162）**：Codex 和 DeepSeek 均未使用。迁移编号由 `gh pr view` 与 `git show` 当场核实，替换与编号规则由架构师直接撰写。

### 8.1 Codex 使用与审核删改

- **档位和次数**：L4，1 次（`cx.sh`，任务号 A-MAIRUI-GAP-APPX）。
- **用途**：只用来按架构师给定的判定名单，从 `apis.json` 生成附录 A 的 246 行表。
- **约束**：提示词禁止启动 DB、docker 或临时 PG，禁止碰 55432、读 .env、调麦蕊、联网、外发、提交。
- **起草范围**：正文 §0–§7 由架构师亲自起草，没有交给 Codex。
- **审核**：逐行看过 246 行，改了 12 行：
  - 依据改正 11 处：
    - api-38：原写「F10 连续分红年数」，改为权息对账。
    - api-5：原写「可从 api-6 反查」，这不成立：api-6 是逐股接口，反查要 5222 次。
    - api-249、api-250、api-254、api-297、api-342：依据补上方案编号（M1–M6）。
    - api-275、api-278、api-286：原写「日线策略不依赖单独的板块实时快照」，依据不足，改为依赖 U19/U8 的条件说明。
    - api-354：原写「由 api-330 覆盖」，没有出处，改为「未验证」。
  - 现状改正 1 处：api-247 原写「已接」，改为「已接（仅 n）」。
- **路径清理**：去掉了路径里的文档占位串「/证书您的licence」。
- **计数**：Codex 断言 26/32/188/246 通过，架构师复数一致。

## 附录 A：246 个接口逐条判定

表中判定只有三种：必须、建议、不需要。「出处」列指向已抓的官网 HTML，路径已省略 `https://api.mairuiapi.com` 和证书段。

| # | 文档(slug) | 分类 | api | 接口名 | 路径 | 判定 | 现状 | 依据（≤40 字） | 出处 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 沪深A股数据(hsdata) | 股票列表 | api-1 | 股票列表 | `/hslt/list` | 必须 | 有代码入口 | 建立沪深个股代码与名称主表 | /workspace/mairui-audit/chk_hsdata.html#api-1 |
| 2 | 沪深A股数据(hsdata) | 股票列表 | api-2 | 新股日历 | `/hslt/new` | 不需要 | 未接 | 新股或次新筛选可用主数据上市日期 | /workspace/mairui-audit/chk_hsdata.html#api-2 |
| 3 | 沪深A股数据(hsdata) | 股票列表 | api-288 | 概念指数列表（券商数据） | `/hslt/sectorslist` | 建议 | 仅探针 | 市场页建立概念指数目录 | /workspace/mairui-audit/chk_hsdata.html#api-288 |
| 4 | 沪深A股数据(hsdata) | 股票列表 | api-289 | 一级市场板块列表（券商数据） | `/hslt/primarylist` | 必须 | 仅探针 | 市场页建立一级板块目录，供个股行业归属匹配 | /workspace/mairui-audit/chk_hsdata.html#api-289 |
| 5 | 沪深A股数据(hsdata) | 股票列表 | api-290 | 板块明细列表（券商数据） | `/hslt/sectors/一级市场板块名称（例如：1000SW1交通运输）` | 必须 | 未接 | 按板块成分匹配 F26 个股一级行业归属 | /workspace/mairui-audit/chk_hsdata.html#api-290 |
| 6 | 沪深A股数据(hsdata) | 股票列表 | api-342 | 交易日历 | `/tcalendar/list/年份(如2026)` | 必须 | 部分 | 交易日历入库：有效 K 计数、T+1、PIT 下一交易日（M1） | /workspace/mairui-audit/chk_hsdata.html#api-342 |
| 7 | 沪深A股数据(hsdata) | 指数、行业、概念 | api-4 | 指数、行业、概念树 | `/hszg/list` | 建议 | 仅探针 | 市场页按行业与概念层级浏览板块 | /workspace/mairui-audit/chk_hsdata.html#api-4 |
| 8 | 沪深A股数据(hsdata) | 指数、行业、概念 | api-5 | 根据指数、行业、概念找相关股票 | `/hszg/gg/指数、行业、概念代码` | 不需要 | 仅探针 | 申万一级成分由 api-290 覆盖；概念成分按需再议 | /workspace/mairui-audit/chk_hsdata.html#api-5 |
| 9 | 沪深A股数据(hsdata) | 指数、行业、概念 | api-6 | 根据股票找相关指数、行业、概念 | `/hszg/zg/股票代码(如000001)` | 建议 | 仅探针 | 个股页展示所属指数、行业与概念 | /workspace/mairui-audit/chk_hsdata.html#api-6 |
| 10 | 沪深A股数据(hsdata) | 涨跌股池 | api-14 | 涨停股池 | `/hslt/ztgc/日期(如2020-01-15)` | 建议 | 仅探针 | 市场页统计涨停家数 | /workspace/mairui-audit/chk_hsdata.html#api-14 |
| 11 | 沪深A股数据(hsdata) | 涨跌股池 | api-15 | 跌停股池 | `/hslt/dtgc/日期(如2020-01-15)` | 建议 | 仅探针 | 市场页统计跌停家数 | /workspace/mairui-audit/chk_hsdata.html#api-15 |
| 12 | 沪深A股数据(hsdata) | 涨跌股池 | api-16 | 强势股池 | `/hslt/qsgc/日期(如2020-01-15)` | 不需要 | 仅探针 | 市场情绪页只统计涨停、跌停与炸板池 | /workspace/mairui-audit/chk_hsdata.html#api-16 |
| 13 | 沪深A股数据(hsdata) | 涨跌股池 | api-17 | 次新股池 | `/hslt/cxgc/日期(如2020-01-15)` | 不需要 | 仅探针 | 新股或次新筛选可用主数据上市日期 | /workspace/mairui-audit/chk_hsdata.html#api-17 |
| 14 | 沪深A股数据(hsdata) | 涨跌股池 | api-18 | 炸板股池 | `/hslt/zbgc/日期(如2020-01-15)` | 建议 | 仅探针 | 市场页统计炸板家数，辅助判断市场情绪 | /workspace/mairui-audit/chk_hsdata.html#api-18 |
| 15 | 沪深A股数据(hsdata) | 上市公司详情 | api-33 | 公司简介 | `/hscp/gsjj/股票代码(如000001)` | 不需要 | 未接 | 公司介绍、治理名单及互动问答均非策略输入 | /workspace/mairui-audit/chk_hsdata.html#api-33 |
| 16 | 沪深A股数据(hsdata) | 上市公司详情 | api-34 | 所属指数 | `/hscp/sszs/股票代码(如000001)` | 不需要 | 未接 | 个股所属指数可从 api-6 获取 | /workspace/mairui-audit/chk_hsdata.html#api-34 |
| 17 | 沪深A股数据(hsdata) | 上市公司详情 | api-35 | 历届高管成员 | `/hscp/ljgg/股票代码(如000001)` | 不需要 | 未接 | 公司介绍、治理名单及互动问答均非策略输入 | /workspace/mairui-audit/chk_hsdata.html#api-35 |
| 18 | 沪深A股数据(hsdata) | 上市公司详情 | api-36 | 历届董事会成员 | `/hscp/ljds/股票代码(如000001)` | 不需要 | 未接 | 公司介绍、治理名单及互动问答均非策略输入 | /workspace/mairui-audit/chk_hsdata.html#api-36 |
| 19 | 沪深A股数据(hsdata) | 上市公司详情 | api-37 | 历届监事会成员 | `/hscp/ljjj/股票代码(如000001)` | 不需要 | 未接 | 公司介绍、治理名单及互动问答均非策略输入 | /workspace/mairui-audit/chk_hsdata.html#api-37 |
| 20 | 沪深A股数据(hsdata) | 上市公司详情 | api-38 | 近年分红 | `/hscp/jnfh/股票代码(如000001)` | 必须 | 仅探针 | 权息事件：公告日 sdate 控制可见、除权日 cdate，对账 A(d)（M7） | /workspace/mairui-audit/chk_hsdata.html#api-38 |
| 21 | 沪深A股数据(hsdata) | 上市公司详情 | api-39 | 近年增发 | `/hscp/jnzf/股票代码(如000001)` | 建议 | 未接 | 个股财务页展示历次增发事件 | /workspace/mairui-audit/chk_hsdata.html#api-39 |
| 22 | 沪深A股数据(hsdata) | 上市公司详情 | api-40 | 解禁限售 | `/hscp/jjxs/股票代码(如000001)` | 不需要 | 仅探针 | 个股解禁已由全市场 api-75 覆盖 | /workspace/mairui-audit/chk_hsdata.html#api-40 |
| 23 | 沪深A股数据(hsdata) | 上市公司详情 | api-41 | 近一年各季度利润 | `/hscp/jdlr/股票代码(如000001)` | 不需要 | 未接 | 季度利润可取自 api-256 利润表 | /workspace/mairui-audit/chk_hsdata.html#api-41 |
| 24 | 沪深A股数据(hsdata) | 上市公司详情 | api-42 | 近一年各季度现金流 | `/hscp/jdxj/股票代码(如000001)` | 不需要 | 未接 | 季度现金流可取自 api-257 现金流量表 | /workspace/mairui-audit/chk_hsdata.html#api-42 |
| 25 | 沪深A股数据(hsdata) | 上市公司详情 | api-43 | 近年业绩预告 | `/hscp/yjyg/股票代码(如000001)` | 不需要 | 仅探针 | 个股业绩预告已由全市场 api-106 覆盖 | /workspace/mairui-audit/chk_hsdata.html#api-43 |
| 26 | 沪深A股数据(hsdata) | 上市公司详情 | api-44 | 财务指标 | `/hscp/cwzb/股票代码(如000001)` | 不需要 | 仅探针 | 主要财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_hsdata.html#api-44 |
| 27 | 沪深A股数据(hsdata) | 上市公司详情 | api-45 | 十大股东 | `/hscp/sdgd/股票代码(如000001)` | 不需要 | 未接 | 十大股东及流通股东名单不参与本版策略 | /workspace/mairui-audit/chk_hsdata.html#api-45 |
| 28 | 沪深A股数据(hsdata) | 上市公司详情 | api-46 | 十大流通股东 | `/hscp/ltgd/股票代码(如000001)` | 不需要 | 未接 | 十大股东及流通股东名单不参与本版策略 | /workspace/mairui-audit/chk_hsdata.html#api-46 |
| 29 | 沪深A股数据(hsdata) | 上市公司详情 | api-47 | 股东变化趋势 | `/hscp/gdbh/股票代码(如000001)` | 不需要 | 未接 | 股东户数趋势可由 api-262 的历史数据整理 | /workspace/mairui-audit/chk_hsdata.html#api-47 |
| 30 | 沪深A股数据(hsdata) | 上市公司详情 | api-48 | 基金持股 | `/hscp/jjcg/股票代码(如000001)` | 不需要 | 仅探针 | 机构与基金持股研究不参与本版策略 | /workspace/mairui-audit/chk_hsdata.html#api-48 |
| 31 | 沪深A股数据(hsdata) | 实时交易 | api-54 | 实时交易数据（网络数据源） | `/hsrl/ssjy/股票代码(如000001)` | 不需要 | 仅探针 | 持仓与自选股快照由批量 api-248 覆盖 | /workspace/mairui-audit/chk_hsdata.html#api-54 |
| 32 | 沪深A股数据(hsdata) | 实时交易 | api-56 | 当天逐笔交易 | `/hsrl/zbjy/股票代码(如000001)` | 不需要 | 未接 | 日线策略不使用逐笔或五档盘口，明细数据量大 | /workspace/mairui-audit/chk_hsdata.html#api-56 |
| 33 | 沪深A股数据(hsdata) | 实时交易 | api-243 | 实时交易数据（券商数据源） | `/hsstock/real/time/股票代码` | 不需要 | 仅探针 | 持仓与自选股快照由批量 api-248 覆盖 | /workspace/mairui-audit/chk_hsdata.html#api-243 |
| 34 | 沪深A股数据(hsdata) | 实时交易 | api-244 | 买卖五档盘口 | `/hsstock/real/five/股票代码` | 不需要 | 仅探针 | 日线策略不使用逐笔或五档盘口，明细数据量大 | /workspace/mairui-audit/chk_hsdata.html#api-244 |
| 35 | 沪深A股数据(hsdata) | 实时交易 | api-245 | 实时交易数据（全部 \| 券商数据源） | `/hsrl/ssjy/all` | 建议 | 仅探针 | 市场页用全市场快照统计盘中涨跌家数 | /workspace/mairui-audit/chk_hsdata.html#api-245 |
| 36 | 沪深A股数据(hsdata) | 实时交易 | api-248 | 实时交易数据（多股） | `/hsrl/ssjy_more?stock_codes=股票代码1,股票代码2……股票代码20` | 必须 | 有代码入口 | 为持仓和自选股批量获取盘中快照 | /workspace/mairui-audit/chk_hsdata.html#api-248 |
| 37 | 沪深A股数据(hsdata) | 实时交易 | api-264 | 实时交易数据（全部 \| 网络数据源） | `/hsrl/real/all` | 不需要 | 仅探针 | 全市场快照与券商源 api-245 用途重复 | /workspace/mairui-audit/chk_hsdata.html#api-264 |
| 38 | 沪深A股数据(hsdata) | 实时交易 | api-273 | 资金流向数据 | `/hsstock/history/transaction/{stock_code}` | 必须 | 仅探针 | 补齐日报 F21 main_net_20d 所需的主力净流入序列 | /workspace/mairui-audit/chk_hsdata.html#api-273 |
| 39 | 沪深A股数据(hsdata) | 实时交易 | api-350 | 历史逐笔交易 | `/hsrl/zbjy/交易日期(如20260813)/股票代码(如000001)` | 不需要 | 未接 | 日线策略不使用逐笔或五档盘口，明细数据量大 | /workspace/mairui-audit/chk_hsdata.html#api-350 |
| 40 | 沪深A股数据(hsdata) | 实时交易 | api-353 | 历史资金流向数据 | `/hsstock/history/transaction/{yyyyMMdd}/{stock_code}` | 不需要 | 仅探针 | 单日资金流已由 api-273 区间版覆盖 | /workspace/mairui-audit/chk_hsdata.html#api-353 |
| 41 | 沪深A股数据(hsdata) | 行情数据 | api-246 | 最新分时交易 | `/hsstock/latest/股票代码.市场（如000001.SZ）/分时级别(如d)/除权方式?lt=最新条数(如5)` | 不需要 | 仅探针 | 当日增量用 api-367，历史行情按区间获取 | /workspace/mairui-audit/chk_hsdata.html#api-246 |
| 42 | 沪深A股数据(hsdata) | 行情数据 | api-247 | 历史分时交易 | `/hsstock/history/股票代码.市场（如000001.SZ）/分时级别(如d)/除权方式?st=开始时间(如20240601)&et=结束时间(如20250430)&lt=最新条数(如100)` | 必须 | 有代码入口（仅 n；补 b 见 M2） | 沪深日线主源，供个股行情、日报和回测使用 | /workspace/mairui-audit/chk_hsdata.html#api-247 |
| 43 | 沪深A股数据(hsdata) | 行情数据 | api-250 | 历史涨跌停价格 | `/hsstock/stopprice/history/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 必须 | 仅探针 | 历史涨跌停价：回测可成交判定与日报涨跌停键（M6） | /workspace/mairui-audit/chk_hsdata.html#api-250 |
| 44 | 沪深A股数据(hsdata) | 行情数据 | api-263 | 行情指标 | `/hsstock/indicators/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 不需要 | 仅探针 | 换手率等选股输入可取自日线与批量因子 | /workspace/mairui-audit/chk_hsdata.html#api-263 |
| 45 | 沪深A股数据(hsdata) | 行情数据 | api-291 | 企业版历史数据【1m级别】 | `https://专属子域名.mairuiapi.com/hsstock/vip/股票代码.市场（如000001.SZ）/分时级别(如d)/除权方式?st=开始时间(如20240601)&et=结束时间(如20250430)&lt=最新条数(如100)` | 不需要 | 未接 | 企业版需专属子域名，本套餐未购 | /workspace/mairui-audit/chk_hsdata.html#api-291 |
| 46 | 沪深A股数据(hsdata) | 基础信息 | api-249 | 股票基础信息 | `/hsstock/instrument/股票代码（如000001.SZ）` | 必须 | 仅探针 | 上市日 od、停牌 is、当日涨跌停与股本，证券状态日表（M5） | /workspace/mairui-audit/chk_hsdata.html#api-249 |
| 47 | 沪深A股数据(hsdata) | 财务报表 | api-255 | 资产负债表 | `/hsstock/financial/balance/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 必须 | 仅探针 | 个股财务页展示资产负债，支持时点财务因子 | /workspace/mairui-audit/chk_hsdata.html#api-255 |
| 48 | 沪深A股数据(hsdata) | 财务报表 | api-256 | 利润表 | `/hsstock/financial/income/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 必须 | 仅探针 | 个股财务页展示利润，支持 F22 净利润同比 | /workspace/mairui-audit/chk_hsdata.html#api-256 |
| 49 | 沪深A股数据(hsdata) | 财务报表 | api-257 | 现金流量表 | `/hsstock/financial/cashflow/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 必须 | 仅探针 | 个股财务页展示现金流，支持 F45 经营现金流与净利比 | /workspace/mairui-audit/chk_hsdata.html#api-257 |
| 50 | 沪深A股数据(hsdata) | 财务报表 | api-258 | 财务主要指标 | `/hsstock/financial/pershareindex/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 建议 | 仅探针 | 个股财务页展示 ROE 等主要指标 | /workspace/mairui-audit/chk_hsdata.html#api-258 |
| 51 | 沪深A股数据(hsdata) | 财务报表 | api-259 | 公司股本表 | `/hsstock/financial/capital/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 必须 | 仅探针 | 按历史股本计算 F47 时点市净率 | /workspace/mairui-audit/chk_hsdata.html#api-259 |
| 52 | 沪深A股数据(hsdata) | 财务报表 | api-260 | 公司十大股东 | `/hsstock/financial/topholder/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 不需要 | 仅探针 | 十大股东及流通股东名单不参与本版策略 | /workspace/mairui-audit/chk_hsdata.html#api-260 |
| 53 | 沪深A股数据(hsdata) | 财务报表 | api-261 | 公司十大流通股东 | `/hsstock/financial/flowholder/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 不需要 | 仅探针 | 十大股东及流通股东名单不参与本版策略 | /workspace/mairui-audit/chk_hsdata.html#api-261 |
| 54 | 沪深A股数据(hsdata) | 财务报表 | api-262 | 公司股东数 | `/hsstock/financial/hm/股票代码（如000001.SZ）?st=开始时间&et=结束时间` | 建议 | 仅探针 | 个股页展示股东户数变化 | /workspace/mairui-audit/chk_hsdata.html#api-262 |
| 55 | 沪深A股数据(hsdata) | 技术指标 | api-265 | 历史分时MACD | `/hsstock/history/macd/股票代码(如000001.SZ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 仅探针 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-265 |
| 56 | 沪深A股数据(hsdata) | 技术指标 | api-266 | 历史分时MA | `/hsstock/history/ma/股票代码(如000001.SZ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 仅探针 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-266 |
| 57 | 沪深A股数据(hsdata) | 技术指标 | api-267 | 历史分时BOLL | `/hsstock/history/boll/股票代码(如000001.SZ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 仅探针 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-267 |
| 58 | 沪深A股数据(hsdata) | 技术指标 | api-268 | 历史分时KDJ | `/hsstock/history/kdj/股票代码(如000001.SZ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 仅探针 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-268 |
| 59 | 沪深A股数据(hsdata) | 特色行情 | api-292 | 涨跌停表现 | `/hsstock/lup/limit/{stock_code}` | 不需要 | 仅探针 | 涨跌停情绪用股池统计，无需逐股表现明细 | /workspace/mairui-audit/chk_hsdata.html#api-292 |
| 60 | 沪深A股数据(hsdata) | 特色行情 | api-293 | 集合竞价表现 | `/hsstock/lup/auction/{stock_code}` | 不需要 | 仅探针 | 盘后竞价统计不用于本版日线信号 | /workspace/mairui-audit/chk_hsdata.html#api-293 |
| 61 | 沪深A股数据(hsdata) | 特色行情 | api-294 | 问董秘数据 | `/hsstock/interactiveqa/{stock_code}` | 不需要 | 仅探针 | 公司介绍、治理名单及互动问答均非策略输入 | /workspace/mairui-audit/chk_hsdata.html#api-294 |
| 62 | 沪深A股数据(hsdata) | 特色行情 | api-295 | 交易所公告数据 | `/hsstock/announcement/{stock_code}` | 必须 | 仅探针 | 按公告日期统计 F23 近十日风险公告数 | /workspace/mairui-audit/chk_hsdata.html#api-295 |
| 63 | 沪深A股数据(hsdata) | Pro专属数据 | api-336 | 最新分时交易（Pro版） | `/hsstock/pro/latest/股票代码.市场（如000001.SZ）/1/除权方式(如n)?lt=最新条数(如5)` | 不需要 | 仅探针 | 当日增量用 api-367，历史行情按区间获取 | /workspace/mairui-audit/chk_hsdata.html#api-336 |
| 64 | 沪深A股数据(hsdata) | Pro专属数据 | api-337 | 历史分时交易（Pro版） | `/hsstock/pro/history/股票代码.市场（如000001.SZ）/1/除权方式(如n)?st=开始时间&et=结束时间&lt=最新条数` | 必须 | 有代码入口 | 持仓和自选股历史走势图需要一分钟线 | /workspace/mairui-audit/chk_hsdata.html#api-337 |
| 65 | 沪深A股数据(hsdata) | Pro专属数据 | api-347 | 完整历史分时交易（Pro版） | `https://pro.mairuiapi.com/hsstock/history/full/{stock_code}/{period}/{dividend}` | 建议 | 仅探针 | 回测按需补齐沪深个股长区间分钟行情 | /workspace/mairui-audit/chk_hsdata.html#api-347 |
| 66 | 沪深A股数据(hsdata) | Pro专属数据 | api-355 | 历史分时MACD（Pro版·1分钟） | `/hsstock/pro/history/macd/股票代码(如000001.SZ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 仅探针 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-355 |
| 67 | 沪深A股数据(hsdata) | Pro专属数据 | api-356 | 历史分时MA（Pro版·1分钟） | `/hsstock/pro/history/ma/股票代码(如000001.SZ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-356 |
| 68 | 沪深A股数据(hsdata) | Pro专属数据 | api-357 | 历史分时BOLL（Pro版·1分钟） | `/hsstock/pro/history/boll/股票代码(如000001.SZ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-357 |
| 69 | 沪深A股数据(hsdata) | Pro专属数据 | api-358 | 历史分时KDJ（Pro版·1分钟） | `/hsstock/pro/history/kdj/股票代码(如000001.SZ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hsdata.html#api-358 |
| 70 | 沪深A股数据(hsdata) | 历史分时交易 | api-367 | 当日分钟K线增量 | `/hsstock/today/{股票代码}/{分时级别}?lt=最新条数(可选)` | 必须 | 有代码入口 | 盘中增量更新持仓和自选股的当日分钟图 | /workspace/mairui-audit/chk_hsdata.html#api-367 |
| 71 | 沪深指数数据(hszsdata) | 指数列表 | api-251 | 沪深主要指数列表接口 | `/hsindex/list` | 必须 | 仅探针 | 市场页建立主要指数代码与名称清单 | /workspace/mairui-audit/chk_hszsdata.html#api-251 |
| 72 | 沪深指数数据(hszsdata) | 实时交易 | api-252 | 实时交易数据 | `/hsindex/real/time/指数代码(如：000001.SH)` | 不需要 | 仅探针 | 指数行情页按周期使用历史线和当日分钟增量 | /workspace/mairui-audit/chk_hszsdata.html#api-252 |
| 73 | 沪深指数数据(hszsdata) | 行情数据 | api-253 | 最新分时交易 | `/hsindex/latest/指数代码.市场（如000001.SH）/分时级别(如d)` | 不需要 | 仅探针 | 指数行情页按周期使用历史线和当日分钟增量 | /workspace/mairui-audit/chk_hszsdata.html#api-253 |
| 74 | 沪深指数数据(hszsdata) | 行情数据 | api-254 | 历史分时交易 | `/hsindex/history/指数代码.市场（如000001.SH）/分时级别(如d)?st=开始时间(如20240601)&et=结束时间(如20250430)` | 必须 | 仅探针 | 沪深300 等宽基日线：f.market_regime_idx 与市场栏（M4） | /workspace/mairui-audit/chk_hszsdata.html#api-254 |
| 75 | 沪深指数数据(hszsdata) | 技术指标 | api-269 | 历史分时MACD | `/hsindex/history/macd/指数代码(如000001.SH)/分时级别(如d)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-269 |
| 76 | 沪深指数数据(hszsdata) | 技术指标 | api-270 | 历史分时MA | `/hsindex/history/ma/指数代码(如000001.SH)/分时级别(如d)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-270 |
| 77 | 沪深指数数据(hszsdata) | 技术指标 | api-271 | 历史分时BOLL | `/hsindex/history/boll/指数代码(如000001.SH)/分时级别(如d)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-271 |
| 78 | 沪深指数数据(hszsdata) | 技术指标 | api-272 | 历史分时KDJ | `/hsindex/history/kdj/指数代码(如000001.SH)/分时级别(如d)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-272 |
| 79 | 沪深指数数据(hszsdata) | Pro专属数据 | api-338 | 最新分时交易（Pro版） | `/hsindex/pro/latest/指数代码.市场（如000001.SH）/1?lt=最新条数(如5)` | 不需要 | 仅探针 | 指数行情页按周期使用历史线和当日分钟增量 | /workspace/mairui-audit/chk_hszsdata.html#api-338 |
| 80 | 沪深指数数据(hszsdata) | Pro专属数据 | api-339 | 历史分时交易（Pro版） | `/hsindex/pro/history/指数代码.市场（如000001.SH）/1?st=开始时间&et=结束时间&lt=最新条数` | 建议 | 未接 | 用指数历史分钟线对照个股盘中走势 | /workspace/mairui-audit/chk_hszsdata.html#api-339 |
| 81 | 沪深指数数据(hszsdata) | Pro专属数据 | api-348 | 完整历史分时交易（Pro版） | `https://pro.mairuiapi.com/hsindex/history/full/{stock_code}/{period}` | 不需要 | 未接 | 按需取历史分钟线即可，无需全量分钟历史 | /workspace/mairui-audit/chk_hszsdata.html#api-348 |
| 82 | 沪深指数数据(hszsdata) | Pro专属数据 | api-359 | 历史分时MACD（Pro版·1分钟） | `/hsindex/pro/history/macd/指数代码(如000001.SH)/1?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-359 |
| 83 | 沪深指数数据(hszsdata) | Pro专属数据 | api-360 | 历史分时MA（Pro版·1分钟） | `/hsindex/pro/history/ma/指数代码(如000001.SH)/1?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-360 |
| 84 | 沪深指数数据(hszsdata) | Pro专属数据 | api-361 | 历史分时BOLL（Pro版·1分钟） | `/hsindex/pro/history/boll/指数代码(如000001.SH)/1?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-361 |
| 85 | 沪深指数数据(hszsdata) | Pro专属数据 | api-362 | 历史分时KDJ（Pro版·1分钟） | `/hsindex/pro/history/kdj/指数代码(如000001.SH)/1?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_hszsdata.html#api-362 |
| 86 | 沪深指数数据(hszsdata) | 历史分时交易 | api-368 | 当日分钟K线增量 | `/hsindex/today/{指数代码}/{分时级别}?lt=最新条数(可选)` | 建议 | 未接 | 市场页增量更新主要指数当日分钟图 | /workspace/mairui-audit/chk_hszsdata.html#api-368 |
| 87 | 沪深数据中心(hanalyse) | 投资参考 | api-71 | 今日交易提示 | `/hitc/jrts` | 建议 | 仅探针 | 日报提示当日停牌及股东大会等事项 | /workspace/mairui-audit/chk_hanalyse.html#api-71 |
| 88 | 沪深数据中心(hanalyse) | 投资参考 | api-72 | 融资融券交易总量 | `/hitc/rzrqzl` | 建议 | 未接 | 市场页观察全市场两融规模变化 | /workspace/mairui-audit/chk_hanalyse.html#api-72 |
| 89 | 沪深数据中心(hanalyse) | 投资参考 | api-73 | 融资融券交易明细 | `/hitc/rzrqmx` | 建议 | 未接 | 个股页跟踪融资融券余额变化 | /workspace/mairui-audit/chk_hanalyse.html#api-73 |
| 90 | 沪深数据中心(hanalyse) | 投资参考 | api-74 | 大宗交易 | `/hitc/dzjy` | 建议 | 未接 | 个股事件页展示大宗交易 | /workspace/mairui-audit/chk_hanalyse.html#api-74 |
| 91 | 沪深数据中心(hanalyse) | 投资参考 | api-75 | 解禁限售 | `/hitc/jjxs` | 建议 | 仅探针 | 日报按解禁日提示持仓与自选股的限售解禁 | /workspace/mairui-audit/chk_hanalyse.html#api-75 |
| 92 | 沪深数据中心(hanalyse) | 投资参考 | api-76 | 打新收益 | `/hitc/dxsy` | 不需要 | 未接 | 本版策略不评估新股申购收益 | /workspace/mairui-audit/chk_hanalyse.html#api-76 |
| 93 | 沪深数据中心(hanalyse) | 投资参考 | api-77 | 历史累计分红 | `/hitc/lsfh` | 不需要 | 未接 | 连续分红年数按 api-38 的逐年记录计算 | /workspace/mairui-audit/chk_hanalyse.html#api-77 |
| 94 | 沪深数据中心(hanalyse) | 龙虎榜 | api-78 | 每日详情 | `/hilh/mrxq` | 建议 | 仅探针 | 日报标记持仓与自选股的龙虎榜上榜事件 | /workspace/mairui-audit/chk_hanalyse.html#api-78 |
| 95 | 沪深数据中心(hanalyse) | 龙虎榜 | api-79 | 个股上榜统计 | `/hilh/ggsb/近几日(如5)` | 不需要 | 仅探针 | 上榜次数可按 api-78 每日详情汇总 | /workspace/mairui-audit/chk_hanalyse.html#api-79 |
| 96 | 沪深数据中心(hanalyse) | 龙虎榜 | api-80 | 营业部上榜统计 | `/hilh/yybsb/近几日(如5)` | 不需要 | 未接 | 日报只提示个股上榜，无需营业部与席位分析 | /workspace/mairui-audit/chk_hanalyse.html#api-80 |
| 97 | 沪深数据中心(hanalyse) | 龙虎榜 | api-81 | 机构席位追踪 | `/hilh/jgxw/近几日(如5)` | 不需要 | 仅探针 | 日报只提示个股上榜，无需营业部与席位分析 | /workspace/mairui-audit/chk_hanalyse.html#api-81 |
| 98 | 沪深数据中心(hanalyse) | 龙虎榜 | api-82 | 机构席位成交明细 | `/hilh/xwmx` | 不需要 | 未接 | 日报只提示个股上榜，无需营业部与席位分析 | /workspace/mairui-audit/chk_hanalyse.html#api-82 |
| 99 | 沪深数据中心(hanalyse) | 市场表现 | api-83 | 阶段最高最低 | `/himk/jdzgzd` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-83 |
| 100 | 沪深数据中心(hanalyse) | 市场表现 | api-84 | 盘中创新高个股 | `/himk/pzxg` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-84 |
| 101 | 沪深数据中心(hanalyse) | 市场表现 | api-85 | 盘中创新低个股 | `/himk/pzxd` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-85 |
| 102 | 沪深数据中心(hanalyse) | 市场表现 | api-86 | 成交骤增个股 | `/himk/cjzz` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-86 |
| 103 | 沪深数据中心(hanalyse) | 市场表现 | api-87 | 成交骤减个股 | `/himk/cjzj` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-87 |
| 104 | 沪深数据中心(hanalyse) | 市场表现 | api-88 | 连续放量个股 | `/himk/lxfl` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-88 |
| 105 | 沪深数据中心(hanalyse) | 市场表现 | api-89 | 连续缩量个股 | `/himk/lxsl` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-89 |
| 106 | 沪深数据中心(hanalyse) | 市场表现 | api-90 | 连续上涨个股 | `/himk/lxsz` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-90 |
| 107 | 沪深数据中心(hanalyse) | 市场表现 | api-91 | 连续下跌个股 | `/himk/lxxd` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-91 |
| 108 | 沪深数据中心(hanalyse) | 市场表现 | api-92 | 周涨跌排名 | `/himk/zzd` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-92 |
| 109 | 沪深数据中心(hanalyse) | 市场表现 | api-93 | 月涨跌排名 | `/himk/yzd` | 不需要 | 未接 | 盘后市场表现可用全市场日线在本地排名 | /workspace/mairui-audit/chk_hanalyse.html#api-93 |
| 110 | 沪深数据中心(hanalyse) | 市场表现 | api-96 | 流通市值排行 | `/himk/ltszph` | 不需要 | 未接 | 估值与财务排行可用日线、股本及同期财务因子计算 | /workspace/mairui-audit/chk_hanalyse.html#api-96 |
| 111 | 沪深数据中心(hanalyse) | 市场表现 | api-97 | 市盈率排行 | `/himk/syl` | 不需要 | 未接 | 估值与财务排行可用日线、股本及同期财务因子计算 | /workspace/mairui-audit/chk_hanalyse.html#api-97 |
| 112 | 沪深数据中心(hanalyse) | 市场表现 | api-98 | 市净率排行 | `/himk/sjl` | 不需要 | 未接 | 估值与财务排行可用日线、股本及同期财务因子计算 | /workspace/mairui-audit/chk_hanalyse.html#api-98 |
| 113 | 沪深数据中心(hanalyse) | 市场表现 | api-99 | ROE排行 | `/himk/roe` | 不需要 | 未接 | 估值与财务排行可用日线、股本及同期财务因子计算 | /workspace/mairui-audit/chk_hanalyse.html#api-99 |
| 114 | 沪深数据中心(hanalyse) | 财务分析 | api-100 | 盈利能力 | `/hicw/yl/年度(如2020)/季度(如1)` | 不需要 | 未接 | 策略所需财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_hanalyse.html#api-100 |
| 115 | 沪深数据中心(hanalyse) | 财务分析 | api-101 | 运营能力 | `/hicw/yy/年度(如2020)/季度(如1)` | 不需要 | 未接 | 策略所需财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_hanalyse.html#api-101 |
| 116 | 沪深数据中心(hanalyse) | 财务分析 | api-102 | 成长能力 | `/hicw/cz/年度(如2020)/季度(如1)` | 不需要 | 未接 | 策略所需财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_hanalyse.html#api-102 |
| 117 | 沪深数据中心(hanalyse) | 财务分析 | api-103 | 偿债能力 | `/hicw/cznl/年度(如2020)/季度(如1)` | 不需要 | 未接 | 策略所需财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_hanalyse.html#api-103 |
| 118 | 沪深数据中心(hanalyse) | 财务分析 | api-104 | 现金流量 | `/hicw/xj/年度(如2020)/季度(如1)` | 不需要 | 未接 | 策略所需财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_hanalyse.html#api-104 |
| 119 | 沪深数据中心(hanalyse) | 财务分析 | api-105 | 业绩报表 | `/hicw/yjbb/年度(如2020)/季度(如1)` | 建议 | 仅探针 | 个股财务页按报告期汇总业绩报表 | /workspace/mairui-audit/chk_hanalyse.html#api-105 |
| 120 | 沪深数据中心(hanalyse) | 财务分析 | api-106 | 业绩预告 | `/hicw/yjyg/年度(如2020)/季度(如1)` | 建议 | 仅探针 | 日报提示业绩预告事件 | /workspace/mairui-audit/chk_hanalyse.html#api-106 |
| 121 | 沪深数据中心(hanalyse) | 财务分析 | api-107 | 业绩快报 | `/hicw/yjkb/年度(如2020)/季度(如1)` | 建议 | 未接 | 日报提示业绩快报事件 | /workspace/mairui-audit/chk_hanalyse.html#api-107 |
| 122 | 沪深数据中心(hanalyse) | 财务分析 | api-108 | 利润细分 | `/hicw/lr` | 不需要 | 未接 | 策略所需财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_hanalyse.html#api-108 |
| 123 | 沪深数据中心(hanalyse) | 机构持股 | api-109 | 机构持股汇总 | `/hijg/jgcghz/年度(如2020)/季度(如1)` | 不需要 | 仅探针 | 机构与基金持股研究不参与本版策略 | /workspace/mairui-audit/chk_hanalyse.html#api-109 |
| 124 | 沪深数据中心(hanalyse) | 机构持股 | api-110 | 基金重仓 | `/hijg/jj/年度(如2020)/季度(如1)` | 不需要 | 仅探针 | 机构与基金持股研究不参与本版策略 | /workspace/mairui-audit/chk_hanalyse.html#api-110 |
| 125 | 沪深数据中心(hanalyse) | 机构持股 | api-111 | 社保重仓 | `/hijg/sb/年度(如2020)/季度(如1)` | 不需要 | 未接 | 机构与基金持股研究不参与本版策略 | /workspace/mairui-audit/chk_hanalyse.html#api-111 |
| 126 | 沪深数据中心(hanalyse) | 机构持股 | api-112 | QFII重仓股 | `/hijg/qf/年度(如2020)/季度(如1)` | 不需要 | 未接 | 机构与基金持股研究不参与本版策略 | /workspace/mairui-audit/chk_hanalyse.html#api-112 |
| 127 | 沪深数据中心(hanalyse) | 板块资金流向 | api-113 | 证监会行业 | `/hibk/zjhhy` | 必须 | 仅探针 | 市场页展示证监会行业资金流向 | /workspace/mairui-audit/chk_hanalyse.html#api-113 |
| 128 | 沪深数据中心(hanalyse) | 板块资金流向 | api-114 | 概念板块 | `/hibk/gnbk` | 必须 | 仅探针 | 市场页展示概念板块资金流向 | /workspace/mairui-audit/chk_hanalyse.html#api-114 |
| 129 | 沪深数据中心(hanalyse) | 个股资金流向 | api-115 | 净流入额排名 | `/higg/jlr` | 不需要 | 未接 | 个股资金流排名可按 api-273 同日数据计算 | /workspace/mairui-audit/chk_hanalyse.html#api-115 |
| 130 | 沪深数据中心(hanalyse) | 个股资金流向 | api-116 | 净流入率排名 | `/higg/jlrl` | 不需要 | 未接 | 个股资金流排名可按 api-273 同日数据计算 | /workspace/mairui-audit/chk_hanalyse.html#api-116 |
| 131 | 沪深数据中心(hanalyse) | 个股资金流向 | api-117 | 主力净流入额排名 | `/higg/zljlr` | 不需要 | 仅探针 | 个股资金流排名可按 api-273 同日数据计算 | /workspace/mairui-audit/chk_hanalyse.html#api-117 |
| 132 | 沪深数据中心(hanalyse) | 个股资金流向 | api-118 | 主力净流入率排名 | `/higg/zljlrl` | 不需要 | 未接 | 个股资金流排名可按 api-273 同日数据计算 | /workspace/mairui-audit/chk_hanalyse.html#api-118 |
| 133 | 沪深数据中心(hanalyse) | 个股资金流向 | api-119 | 散户净流入额排名 | `/higg/shzlr` | 不需要 | 未接 | 个股资金流排名可按 api-273 同日数据计算 | /workspace/mairui-audit/chk_hanalyse.html#api-119 |
| 134 | 沪深数据中心(hanalyse) | 个股资金流向 | api-120 | 散户净流入率排名 | `/higg/shjlrl` | 不需要 | 未接 | 个股资金流排名可按 api-273 同日数据计算 | /workspace/mairui-audit/chk_hanalyse.html#api-120 |
| 135 | 沪深数据中心(hanalyse) | 资金路线图 | api-121 | 证监会行业资金路线图 | `/hizj/zjh` | 不需要 | 未接 | 市场页使用行业与概念资金流，无需另取路线图 | /workspace/mairui-audit/chk_hanalyse.html#api-121 |
| 136 | 沪深数据中心(hanalyse) | 资金路线图 | api-122 | 概念板块资金路线图 | `/hizj/bk` | 不需要 | 仅探针 | 市场页使用行业与概念资金流，无需另取路线图 | /workspace/mairui-audit/chk_hanalyse.html#api-122 |
| 137 | 沪深数据中心(hanalyse) | 资金路线图 | api-123 | 个股阶段统计总览 | `/hizj/ggzl` | 不需要 | 未接 | 个股阶段资金流可按 api-273 日序列汇总 | /workspace/mairui-audit/chk_hanalyse.html#api-123 |
| 138 | 沪深数据中心(hanalyse) | 资金路线图 | api-124 | 个股阶段统计 | `/hizj/ggjd/近几日(如5)` | 不需要 | 仅探针 | 个股阶段资金流可按 api-273 日序列汇总 | /workspace/mairui-audit/chk_hanalyse.html#api-124 |
| 139 | 沪深数据中心(hanalyse) | 资金路线图 | api-125 | 主力连续净流入/流出 | `/hizj/lxlr` | 不需要 | 仅探针 | 个股阶段资金流可按 api-273 日序列汇总 | /workspace/mairui-audit/chk_hanalyse.html#api-125 |
| 140 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-126 | 最新资金流向概览 | `/ht/nbzj/lxgl` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-126 |
| 141 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-127 | 北向资金历史走势 | `/ht/nbzj/bxls/{jd}` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-127 |
| 142 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-128 | 南向资金历史走势 | `/ht/nbzj/nxls/{jd}` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-128 |
| 143 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-129 | 北向资金历史总览 | `/ht/nbzj/bxzl` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-129 |
| 144 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-130 | 南向资金历史总览 | `/ht/nbzj/nxzl` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-130 |
| 145 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-131 | 沪股通成分股行情 | `/ht/nbzj/hgtc` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-131 |
| 146 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-132 | 深股通成分股行情 | `/ht/nbzj/sgtc` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-132 |
| 147 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-133 | 港股通（沪）成分股行情 | `/ht/nbzj/ggth` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-133 |
| 148 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-134 | 港股通（深）成分股行情 | `/ht/nbzj/ggts` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-134 |
| 149 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-135 | AH股比价 | `/ht/nbzj/ah` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-135 |
| 150 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-136 | 沪股通十大成交股 | `/ht/nbzj/hgts` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-136 |
| 151 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-137 | 深股通十大成交股 | `/ht/nbzj/sgts` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-137 |
| 152 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-138 | 港股通（沪）十大成交股 | `/ht/nbzj/hcjd` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-138 |
| 153 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-139 | 港股通（深）十大成交股 | `/ht/nbzj/scjd` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-139 |
| 154 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-141 | 北向个股周期排名 | `/ht/nbzj/bxpm/{zq}` | 不需要 | 未接 | 官网注明 api-141～143 北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-141 |
| 155 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-142 | 沪股通个股周期排名 | `/ht/nbzj/hgpm/{zq}` | 不需要 | 未接 | 官网注明 api-141～143 北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-142 |
| 156 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-143 | 深股通个股周期排名 | `/ht/nbzj/sgpm/{zq}` | 不需要 | 未接 | 官网注明 api-141～143 北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-143 |
| 157 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-144 | 沪股通历史数据 | `/ht/nbzj/hgls` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-144 |
| 158 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-145 | 深股通历史数据 | `/ht/nbzj/shls` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-145 |
| 159 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-146 | 港股通（沪）历史数据 | `/ht/nbzj/ghls` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-146 |
| 160 | 沪深数据中心(hanalyse) | 南向、北向资金 | api-147 | 港股通（深）历史数据 | `/ht/nbzj/gsls` | 不需要 | 未接 | 本版不采互联互通专题，官网注明北向个股排名已停更 | /workspace/mairui-audit/chk_hanalyse.html#api-147 |
| 161 | 沪深数据中心(hanalyse) | 可转债(内测) | api-314 | 可转债一览 | `/kzz/list` | 不需要 | 未接 | 官网标为内测，本版不做可转债 | /workspace/mairui-audit/chk_hanalyse.html#api-314 |
| 162 | 沪深数据中心(hanalyse) | 可转债(内测) | api-315 | 可转债比价表 | `/kzz/comparison` | 不需要 | 未接 | 官网标为内测，本版不做可转债 | /workspace/mairui-audit/chk_hanalyse.html#api-315 |
| 163 | 沪深数据中心(hanalyse) | 可转债(内测) | api-316 | 可转债实时行情 | `/kzz/spot` | 不需要 | 未接 | 官网标为内测，本版不做可转债 | /workspace/mairui-audit/chk_hanalyse.html#api-316 |
| 164 | 京市A股数据(bjdata) | 股票列表 | api-274 | 京市股票列表 | `/bj/list/all` | 必须 | 有代码入口 | 将北交所股票纳入全市场代码表 | /workspace/mairui-audit/chk_bjdata.html#api-274 |
| 165 | 京市A股数据(bjdata) | 股票列表 | api-277 | 京市指数列表 | `/bj/list/index` | 建议 | 未接 | 市场页补充北证指数目录 | /workspace/mairui-audit/chk_bjdata.html#api-277 |
| 166 | 京市A股数据(bjdata) | 实时交易 | api-275 | 股票实时数据 | `/bj/stock/real/time/股票代码(如920000)` | 不需要 | 未接 | 先用已有代码入口的 api-248；若 U19 证实不覆盖北交所再启用 | /workspace/mairui-audit/chk_bjdata.html#api-275 |
| 167 | 京市A股数据(bjdata) | 实时交易 | api-276 | 买卖五档盘口 | `/bj/stock/real/five/股票代码(如920000)` | 不需要 | 未接 | 日线策略不使用逐笔或五档盘口，明细数据量大 | /workspace/mairui-audit/chk_bjdata.html#api-276 |
| 168 | 京市A股数据(bjdata) | 实时交易 | api-278 | 指数实时数据 | `/bj/index/real/time/指数代码(如899050)` | 不需要 | 未接 | 北证指数日线先核 api-254 是否可取（U8） | /workspace/mairui-audit/chk_bjdata.html#api-278 |
| 169 | 京市A股数据(bjdata) | 实时交易 | api-351 | 当天逐笔交易 | `/bj/stock/real/zbjy/股票代码(如920000)` | 不需要 | 未接 | 日线策略不使用逐笔或五档盘口，明细数据量大 | /workspace/mairui-audit/chk_bjdata.html#api-351 |
| 170 | 京市A股数据(bjdata) | 实时交易 | api-352 | 历史逐笔交易 | `/bj/stock/real/zbjy/交易日期(如20260813)/股票代码(如920000)` | 不需要 | 未接 | 日线策略不使用逐笔或五档盘口，明细数据量大 | /workspace/mairui-audit/chk_bjdata.html#api-352 |
| 171 | 京市A股数据(bjdata) | 行情数据 | api-297 | 京市历史分时交易 | `/bj/history/股票代码.市场（如920000.BJ）/分时级别(如d)/除权方式?st=开始时间(如20240601)&et=结束时间(如20250430)&lt=最新条数(如100)` | 必须 | 未接 | 北交所日线：去掉 daily_bars.py:256 跳过（M3） | /workspace/mairui-audit/chk_bjdata.html#api-297 |
| 172 | 京市A股数据(bjdata) | 财务报表 | api-298 | 资产负债表 | `/bj/financial/balance/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 建议 | 未接 | 北交所个股财务页补充时点资产负债 | /workspace/mairui-audit/chk_bjdata.html#api-298 |
| 173 | 京市A股数据(bjdata) | 财务报表 | api-299 | 利润表 | `/bj/financial/income/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 建议 | 未接 | 北交所个股财务页补充报告期利润 | /workspace/mairui-audit/chk_bjdata.html#api-299 |
| 174 | 京市A股数据(bjdata) | 财务报表 | api-300 | 现金流量表 | `/bj/financial/cashflow/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 建议 | 未接 | 北交所个股财务页补充经营现金流 | /workspace/mairui-audit/chk_bjdata.html#api-300 |
| 175 | 京市A股数据(bjdata) | 财务报表 | api-301 | 财务主要指标 | `/bj/financial/pershareindex/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 不需要 | 未接 | 主要财务指标可由同期三张财务报表计算 | /workspace/mairui-audit/chk_bjdata.html#api-301 |
| 176 | 京市A股数据(bjdata) | 财务报表 | api-302 | 公司股本表 | `/bj/financial/capital/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 建议 | 未接 | 北交所个股估值使用对应日期的股本 | /workspace/mairui-audit/chk_bjdata.html#api-302 |
| 177 | 京市A股数据(bjdata) | 财务报表 | api-303 | 公司十大股东 | `/bj/financial/topholder/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 不需要 | 未接 | 十大股东及流通股东名单不参与本版策略 | /workspace/mairui-audit/chk_bjdata.html#api-303 |
| 178 | 京市A股数据(bjdata) | 财务报表 | api-304 | 公司十大流通股东 | `/bj/financial/flowholder/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 不需要 | 未接 | 十大股东及流通股东名单不参与本版策略 | /workspace/mairui-audit/chk_bjdata.html#api-304 |
| 179 | 京市A股数据(bjdata) | 财务报表 | api-305 | 公司股东数 | `/bj/financial/hm/股票代码（如920547.SZ）?st=开始时间&et=结束时间` | 不需要 | 未接 | 北交所股东户数不参与本版选股或估值 | /workspace/mairui-audit/chk_bjdata.html#api-305 |
| 180 | 京市A股数据(bjdata) | Pro专属数据 | api-340 | 最新分时交易（Pro版） | `/bj/pro/latest/股票代码.市场（如920000.BJ）/1/除权方式(如n)?lt=最新条数(如5)` | 不需要 | 未接 | 北交所当日分钟图可用 api-369 增量更新 | /workspace/mairui-audit/chk_bjdata.html#api-340 |
| 181 | 京市A股数据(bjdata) | Pro专属数据 | api-341 | 历史分时交易（Pro版） | `/bj/pro/history/股票代码.市场（如920000.BJ）/1/除权方式(如n)?st=开始时间&et=结束时间&lt=最新条数` | 建议 | 未接 | 按需回看北交所持仓股历史分钟走势 | /workspace/mairui-audit/chk_bjdata.html#api-341 |
| 182 | 京市A股数据(bjdata) | Pro专属数据 | api-349 | 完整历史分时交易（Pro版） | `https://pro.mairuiapi.com/bj/history/full/{stock_code}/{period}/{dividend}` | 不需要 | 未接 | 按需取历史分钟线即可，无需全量分钟历史 | /workspace/mairui-audit/chk_bjdata.html#api-349 |
| 183 | 京市A股数据(bjdata) | Pro专属数据 | api-363 | 历史分时MACD（Pro版·1分钟） | `/bj/pro/history/macd/股票代码(如920000.BJ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-363 |
| 184 | 京市A股数据(bjdata) | Pro专属数据 | api-364 | 历史分时MA（Pro版·1分钟） | `/bj/pro/history/ma/股票代码(如920000.BJ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-364 |
| 185 | 京市A股数据(bjdata) | Pro专属数据 | api-365 | 历史分时BOLL（Pro版·1分钟） | `/bj/pro/history/boll/股票代码(如920000.BJ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-365 |
| 186 | 京市A股数据(bjdata) | Pro专属数据 | api-366 | 历史分时KDJ（Pro版·1分钟） | `/bj/pro/history/kdj/股票代码(如920000.BJ)/1/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-366 |
| 187 | 京市A股数据(bjdata) | 技术指标 | api-343 | 历史分时MACD | `/bj/history/macd/股票代码(如920000.BJ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-343 |
| 188 | 京市A股数据(bjdata) | 技术指标 | api-344 | 历史分时MA | `/bj/history/ma/股票代码(如920000.BJ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-344 |
| 189 | 京市A股数据(bjdata) | 技术指标 | api-345 | 历史分时BOLL | `/bj/history/boll/股票代码(如920000.BJ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-345 |
| 190 | 京市A股数据(bjdata) | 技术指标 | api-346 | 历史分时KDJ | `/bj/history/kdj/股票代码(如920000.BJ)/分时级别(如d)/除权类型(如n)?st=开始时间&et=结束时间&lt=最新条数` | 不需要 | 未接 | 技术指标可由对应周期的日线或分钟线在本地计算 | /workspace/mairui-audit/chk_bjdata.html#api-346 |
| 191 | 京市A股数据(bjdata) | 历史分时交易 | api-369 | 当日分钟K线增量 | `/bj/today/{股票代码}/{分时级别}?lt=最新条数(可选)` | 建议 | 未接 | 增量更新北交所持仓股的当日分钟图 | /workspace/mairui-audit/chk_bjdata.html#api-369 |
| 192 | 科创行情数据(kcdata) | 股票列表 | api-285 | 科创股票列表 | `/kc/list/all` | 必须 | 有代码入口 | 用科创板名单识别市场页与选股池中的科创股 | /workspace/mairui-audit/chk_kcdata.html#api-285 |
| 193 | 科创行情数据(kcdata) | 实时交易 | api-286 | 股票实时数据 | `/kc/real/time/股票代码(如688001)` | 不需要 | 未接 | 科创板代码走已有代码入口的 api-248，无需专用实时 | /workspace/mairui-audit/chk_kcdata.html#api-286 |
| 194 | 科创行情数据(kcdata) | 实时交易 | api-287 | 买卖五档盘口 | `/kc/real/five/股票代码(如688001)` | 不需要 | 未接 | 日线策略不使用逐笔或五档盘口，明细数据量大 | /workspace/mairui-audit/chk_kcdata.html#api-287 |
| 195 | 基金行情档案(jjhqdata) | 基金列表 | api-163 | 所有基金列表 | `/jj/all` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-163 |
| 196 | 基金行情档案(jjhqdata) | 基金列表 | api-282 | 沪深基金列表（券商数据） | `/fd/list/all` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-282 |
| 197 | 基金行情档案(jjhqdata) | 基金列表 | api-284 | ETF基金列表（券商数据） | `/fd/list/etf` | 建议 | 未接 | ETF 名单用于证券搜索和持仓名称展示 | /workspace/mairui-audit/chk_jjhqdata.html#api-284 |
| 198 | 基金行情档案(jjhqdata) | 基金估值 | api-164 | 估值基金列表 | `/jj/gzlb` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-164 |
| 199 | 基金行情档案(jjhqdata) | 基金估值 | api-165 | 盘中最新估值 | `/jj/pzzzgz/基金代码` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-165 |
| 200 | 基金行情档案(jjhqdata) | 基金行情 | api-172 | 封闭式基金列表 | `/jj/fbs` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-172 |
| 201 | 基金行情档案(jjhqdata) | 基金行情 | api-174 | ETF基金列表 | `/jj/etf` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-174 |
| 202 | 基金行情档案(jjhqdata) | 基金行情 | api-176 | LOF基金列表 | `/jj/lof` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-176 |
| 203 | 基金行情档案(jjhqdata) | 基金K线 | api-178 | 最新K线 | `/jj/zxkx/基金代码/分时级别` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-178 |
| 204 | 基金行情档案(jjhqdata) | 基金K线 | api-179 | 历史K线 | `/jj/lskx/基金代码/分时级别` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-179 |
| 205 | 基金行情档案(jjhqdata) | 基金MA | api-180 | 最新MA | `/jj/zxma/基金代码/分时级别` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-180 |
| 206 | 基金行情档案(jjhqdata) | 基金MA | api-181 | 历史MA | `/jj/lsma/基金代码/分时级别` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-181 |
| 207 | 基金行情档案(jjhqdata) | 基本资料 | api-182 | 基金概况 | `/jj/jjgk/基金代码(如000001)` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-182 |
| 208 | 基金行情档案(jjhqdata) | 净值回报 | api-188 | 历史净值 | `/jj/lsjz/基金代码(如000001)` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-188 |
| 209 | 基金行情档案(jjhqdata) | 投资组合 | api-192 | 股票持仓 | `/jj/gpcc/基金代码(如000001)` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-192 |
| 210 | 基金行情档案(jjhqdata) | 投资组合 | api-193 | 债券持仓 | `/jj/zqcc/基金代码(如000001)` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-193 |
| 211 | 基金行情档案(jjhqdata) | 实时交易 | api-283 | 实时数据（券商数据） | `/fd/real/time/基金代码(如159001)` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjhqdata.html#api-283 |
| 212 | 基金数据中心(jjdata) | 基金净值排名 | api-203 | 开放式基金净值排名（股、混合、债、QDII类） | `/js/pm/kfjzg/kfsjj_gpxjj_zsx` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-203 |
| 213 | 基金数据中心(jjdata) | 基金净值排名 | api-204 | 开放式基金净值排名（货币类） | `/js/pm/kfjzq/kfsjj_hbxjj_hba` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-204 |
| 214 | 基金数据中心(jjdata) | 基金净值排名 | api-205 | 封闭式基金净值排名 | `/js/pm/fbjz/kfsjj_fbqy_ctfj` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-205 |
| 215 | 基金数据中心(jjdata) | 基金业绩排行 | api-207 | 开放式基金业绩排行（股、混合、债、QDII类） | `/js/pm/kfpm/kfsjj_gpxjj_zsx` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-207 |
| 216 | 基金数据中心(jjdata) | 基金业绩排行 | api-208 | 封闭式基金业绩排行 | `/js/pm/fbpm/kfsjj_fbqy_ctfj` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-208 |
| 217 | 基金数据中心(jjdata) | 基金业绩排行 | api-209 | 分级子基金业绩排行 | `/js/pm/fzyj/kfsjj_fjgs_wjzqx` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-209 |
| 218 | 基金数据中心(jjdata) | 基金分红 | api-210 | 开放式基金基金分红 | `/js/jf/kffh/kfsjj_gpxjj_zsx` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-210 |
| 219 | 基金数据中心(jjdata) | 基金分红 | api-211 | 封闭式基金基金分红 | `/js/jf/fbfh/kfsjj_fbqy_ctfj` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-211 |
| 220 | 基金数据中心(jjdata) | 基金分红 | api-212 | 分级子基金基金分红 | `/js/jf/fzfh/kfsjj_fjgs_wjzqx` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-212 |
| 221 | 基金数据中心(jjdata) | 基金规模 | api-213 | 开放式基金基金规模 | `/js/gm/kfgm/kfsjj_gpxjj_zsx` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-213 |
| 222 | 基金数据中心(jjdata) | 基金规模 | api-214 | 封闭式基金基金规模 | `/js/gm/fbgm/kfsjj_fbqy_ctfj` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-214 |
| 223 | 基金数据中心(jjdata) | 基金规模 | api-215 | 分级子基金基金规模 | `/js/gm/fzgm/kfsjj_fjgs_wjzqx` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-215 |
| 224 | 基金数据中心(jjdata) | 基金其他 | api-222 | 基金重仓股 | `/js/other/jjzc/2026_2` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-222 |
| 225 | 基金数据中心(jjdata) | 基金其他 | api-223 | 基金重仓股变动 | `/js/other/zcbd/2026_2` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-223 |
| 226 | 基金数据中心(jjdata) | 基金其他 | api-224 | 代销机构 | `/js/other/dxjg/yh` | 不需要 | 未接 | 本系统只做A股个股，不做基金研究 | /workspace/mairui-audit/chk_jjdata.html#api-224 |
| 227 | 量化因子数据(factordata) | 元数据 | api-317 | 因子列表 | `/factor/list` | 必须 | 仅探针 | 因子页按因子代码匹配名称和定义 | /workspace/mairui-audit/chk_factordata.html#api-317 |
| 228 | 量化因子数据(factordata) | 元数据 | api-318 | 因子分类树 | `/factor/categories` | 建议 | 仅探针 | 因子页按分类展示因子词表 | /workspace/mairui-audit/chk_factordata.html#api-318 |
| 229 | 量化因子数据(factordata) | 主题因子 | api-319 | 估值因子 | `/factor/valuation/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-319 |
| 230 | 量化因子数据(factordata) | 主题因子 | api-320 | 质量因子 | `/factor/quality/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-320 |
| 231 | 量化因子数据(factordata) | 主题因子 | api-321 | 成长因子 | `/factor/growth/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-321 |
| 232 | 量化因子数据(factordata) | 主题因子 | api-322 | 动量因子 | `/factor/momentum/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-322 |
| 233 | 量化因子数据(factordata) | 主题因子 | api-323 | 资金面因子 | `/factor/capital/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-323 |
| 234 | 量化因子数据(factordata) | 主题因子 | api-324 | 技术信号因子 | `/factor/signal/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-324 |
| 235 | 量化因子数据(factordata) | 主题因子 | api-325 | 风险因子 | `/factor/risk/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-325 |
| 236 | 量化因子数据(factordata) | 主题因子 | api-326 | 分红因子 | `/factor/dividend/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-326 |
| 237 | 量化因子数据(factordata) | 主题因子 | api-327 | 规模流动性因子 | `/factor/scale/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-327 |
| 238 | 量化因子数据(factordata) | 主题因子 | api-328 | 情绪事件因子 | `/factor/sentiment/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-328 |
| 239 | 量化因子数据(factordata) | 主题因子 | api-329 | 单股全因子 | `/factor/all/{code}` | 不需要 | 仅探针 | 由 api-330 批量因子查询覆盖 | /workspace/mairui-audit/chk_factordata.html#api-329 |
| 240 | 量化因子数据(factordata) | 主题因子 | api-354 | 日内因子 | `/factor/intraday/{code}` | 不需要 | 未接 | 可由已有代码入口的分钟线本地计算；是否含于 api-330 未验证 | /workspace/mairui-audit/chk_factordata.html#api-354 |
| 241 | 量化因子数据(factordata) | 聚合与批量 | api-330 | 批量因子查询POST | `/factor/batch` | 必须 | 仅探针 | 盘后批量获取全市场因子截面，供日报和选股使用 | /workspace/mairui-audit/chk_factordata.html#api-330 |
| 242 | 量化因子数据(factordata) | 排名与历史 | api-331 | 因子排名 | `/factor/rank/{factor_id}` | 不需要 | 仅探针 | 排名、分位与筛选可在 api-330 因子截面上计算 | /workspace/mairui-audit/chk_factordata.html#api-331 |
| 243 | 量化因子数据(factordata) | 排名与历史 | api-332 | 因子 Top N | `/factor/top/{factor_id}/{n}` | 不需要 | 仅探针 | 排名、分位与筛选可在 api-330 因子截面上计算 | /workspace/mairui-audit/chk_factordata.html#api-332 |
| 244 | 量化因子数据(factordata) | 排名与历史 | api-333 | 因子历史序列 | `/factor/history/{factor_id}/{code}` | 建议 | 仅探针 | 用因子历史序列核对回测时点取值 | /workspace/mairui-audit/chk_factordata.html#api-333 |
| 245 | 量化因子数据(factordata) | 排名与历史 | api-334 | 因子分位数 | `/factor/percentile/{factor_id}/{code}` | 不需要 | 仅探针 | 排名、分位与筛选可在 api-330 因子截面上计算 | /workspace/mairui-audit/chk_factordata.html#api-334 |
| 246 | 量化因子数据(factordata) | 多因子筛选 | api-335 | 多因子筛选POST | `/factor/screen` | 不需要 | 仅探针 | 排名、分位与筛选可在 api-330 因子截面上计算 | /workspace/mairui-audit/chk_factordata.html#api-335 |

必须 26、建议 32、不需要 188、合计 246

## 修订记录 r2（t1155）

基线：r1 头 `e276aa14`。本节逐条列 t1155 四点在文中的落点。

| 要求 | 改动 | 位置 |
|---|---|---|
| ① 2017/2019 只是策略首段；各数据集另列授权最早可得日和滚动续补 | 「历史起点」拆成三层；新增 §2.1a 逐数据集三列表；M1–M13 的历史起点列改为「策略首段 + 补到最早可得日」；预算汇总注明按策略首段估算；新增 U20 | §2.1「历史起点分三层」、§2.1a、§2.2 各行、预算汇总、§7 U20 |
| ② §6.1 按目标日×交易所×唯一证券三类互斥合计=池；沪深北拆报；可见收盘与覆盖率分列；`.BJ` 虚构代码走完整入口；修 I-B1-3 | §6.1 重写：三类定义、分交易所表、合计断言、两列分列定义、虚构夹具期望表；I-B1-3 验收改为 `999991.BJ`–`999995.BJ` 与 `.SH/.SZ` 对照同一夹具走完整入口，不再用 `999993.SH` 标 BJ；测试代码口径同步；新增 U23 | §2.1「测试」、§4 通用验收、§4 I-B1-3、§6.1、§7 U23 |
| ③ 「七个已接」改「有代码入口」；§6.2 先合成后固定真实片段；M2 同日因子修订两版；M8 先对齐 READERS-4 | §0 与 §1.2 及附录现状列的「已接」改为「有代码入口」，并注明正式调度、库、页面证据随审计更正（该更正文本未找到，出处未验证）；§6.2 分 A 合成、B 固定真实片段，历史版本缺证标未验证；M2 复权因子改落 `app.horizon_input_versions`，写明同日修订追加两版、读侧按可见时点选；M8 改为写 READERS-4 的 `financial_report_versions`，不新建表，作废旧唯一键，capital 缺口列为 D-M8-1；M9、M10、M13 同步到 READERS-4 的资金流、公告、因子版本表（可见门槛改 15:00，作废 16:00 终值和「收盘后可见」两条）；I-B2-1 改为先出对齐清单；新增 U21 | §0、§1.2、§2.2 的 M2/M8/M9/M10/M13、§4 I-B1-2、I-B2-1、I-B2-2、I-B2-3、§5、§6.2、§7 U21、附录 A 现状列 |
| ④ 限额上限照 t1148（5000）；补采 3000 为首档建议，实时/例行优先；加权端点分报 HTTP 次数与额度单位，假上游边界测试；U14/U18 用官方及既有被动回执核，不压测 | §0 新增「额度口径」：5000 是上限、3000 是首档建议、补采只用剩余额度；加权端点分报；M13 与预算汇总 B3 行分报 525 次 HTTP / 5,250 额度单位；I-B3-1 验收改为假上游边界测试；U14、U18 改为不压测；新增 U22（`Call` 能否带权重） | §0 限频口径之后、§2.2 M13、预算汇总、§4 I-B3-1、§7 U14/U18/U22 |

**r2 另外发现、需要编排者知悉的两点**：

1. READERS-4 的 `fund_flow_versions` 与 `financial_report_versions` 迁移还没合入（#622 是 docs-only，OPEN；迁移在 #630，头 `aca999b7` 实际编号为 0047，down_revision=0046；原契约写「并入 0044」，以本核实为准），因子和公告版本表是 P2 才建。**B2 的写入因此排在 0047 合入之后**，且 READERS-4 §1.6 第 12 条「账户清除与只追加冲突」要人类定案后才能开写。B1 各表（日历、日线、权息、证券状态、指数）不在 READERS-4 范围内，不受此限。
2. READERS-4 把 capital（股本）单独处理，类型约束里没有它。M8 的 F47 需要总股本，缺口记为 D-M8-1，由架构师在 #622 追加，本方案不代定。

## 修订记录 r3（t1162）

基线：r2 头 `c54e74ca`。依据：`gh pr view 630 -R ashare-invest-lab/ashare-invest-assistant --json headRefOid,files` 得头 `aca999b779531b7df38be70d6b15f9b122d60248`；`git show aca999b7:src/backend/migrations/versions/0047_readers_4_p1_versions.py` 第 8–9 行：`revision = "0047"`，`down_revision = "0046"`。#630 标题仍写「迁移 0044」，以文件为准。

| 要求 | 改动 | 位置 |
|---|---|---|
| 把指 READERS-4 迁移的「0044」改为实际编号 | 全文检索到 10 处「0044」，全部是 READERS-4 迁移残留（M8/M9/M10 依赖列、B2 写入前置、I-B2-1、U21、r2 知悉第 1 条），无一处与 READERS-4 无关，全部改为 0047；知悉第 1 条补记核实出处与「原契约写 0044，以本核实为准」 | §2.2 M8/M9/M10、§3 后 B2 写入前置、§4 I-B2-1、§7 U21、修订记录 r2 知悉第 1 条 |
| 加 B1 三张迁移单的编号规则 | 在「B1 各单」表前写入编号规则（不预占、按合入顺序串行取号、禁止多 head 与 merge revision、CI 已有单头校验的位置、以 0047←0046 为基点示例） | §4「B1 各单」之前 |

## 修订记录 r4（t1164）
- §4「B1 各单」编号规则：「先 rebase 或合入当时的 main」改为「只用普通 merge 同步 main，禁止 rebase、禁止强推」，与项目纪律一致；其余不动。
