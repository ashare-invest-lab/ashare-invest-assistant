# ROOT-1209 「每天能用」问题→根因总表（架构师·组长，定案稿）
> **最新结论见文末「r2」（2026-12-09，r2.0 一页结论）；r1 正文与 §3.1、§4.x 保留不改。**
- **问题 18 条 / 根因组 9 组（G0–G8）/ 最该先修：G1 收盘采集无自愈（DU-1a/1b/1c 已在做，先合）＋G0 草稿 PR 积压清账，紧接 G2 复权因子无生产方。**
- 核心结论（回答用户「数据不具备还是功能不完善」）：**主要是功能没做完，不是数据源不具备。** 麦蕊源能供日线、分红、资金流、利润表（已有 CLI 能拉），断点在「采集不会自愈、生产方没接、启用路径锁死、读侧契约没实现」；另有一类是做好的修复停在草稿 PR 没合。
- 代码基线 origin/main@e2fc16e4（工作树 /workspace/team/runtime/root1209/wt，10:01 MST 已删）。行号无前缀者：后端相对 `src/backend/app/`，前端相对 `src/frontend/src/`。


## 1. 问题→根因总表
归类口径（任务单）：没采＝数据没采；没接＝数据有但没接通；没做完＝功能没做完；没开＝该开的没开；显示错＝页面显示错。

| # | 问题（用户可见症状） | 证据 | 直接原因 | 根因 | 归类 | 组 |
|---|---|---|---|---|---|---|
| P1 | 数据不能自动补全：沪深日线 12-08 只 438 行、12-09 只 1038 行（常态约 5578） | `UI-PATROL-TRIAGE-1209/sql/out.txt:383-395`；`DAILY-USABLE-1209-sql/out.txt:6-13,25-32`（1 页真失败＋324/422 页连坐） | 一页 `uncertain_network_result`（ingest/egress.py:356-359）后，同组未发页全被标 `daily_bars_listed_group_stopped`（ingest/daily_market_close.py:329-354,450-451） | 收盘采集只有「整组停」一种失败处理，没有「只隔离可证未发页＋对账补采」；方案 #907、#895 停在文档 | 没做完 | G1 |
| P2 | 12-09 收盘复检仍缺 1 只（688981.SH 缺当日日线），无自动补 | `UI-PATROL-TRIAGE-1209.md` R3 P6（alerts `daily_bars.close_recon`）；`DAILY-USABLE-1209-sql/out.txt:91` | 复检只告警不补采 | 同 P1：无对账驱动补采（自选补采 PR #738/#740 草稿未合） | 没做完 | G1 |
| P3 | 市场页行业资金流停在 12-04 | `UI-PATROL-TRIAGE-1209/sql/out.txt:107-120`；ingest/sector_close.py:225-243,363-383；cli/sector_close.py:36-37 | 判 `wrong_trade_time` 后自动轮询跳过已失败格，回放入口只有 CLI | 同 P1：失败后无自动重取 | 没做完 | G1 |
| P4 | 个股页日K 前复权恒空，页面回落成不复权并显示「前复权数据不可用，已回落」 | marketdata/owned_daily_read.py:50-54；api/marketQueries.ts:266-279（前端）；`UI-VIEW-1209.md` §一 | qfq 读口返回占位空 | 复权因子无生产方：`produce_adjust_factors`（features/horizon_adjust_factors.py:285）与 `record_jnfh_events`（ingest/adjusted_events.py:37-85）全仓零调用（本人 rg），除权事件表 0 行（`DAILY-USABLE-1209-sql/out-r9.txt`，见 DU §0.4–0.5） | 没接（生产方没接线） | G2 |
| P5 | 日报／今日关注 技术面 24 项缺失 | `DAILY-USABLE-1209.md` §0.4（R4 五只 factors_n=0）；reports/adjustments.py:154-170（无 adjust_factor 版本就不冻结）、:174-182 | `report_adjustment` 未冻结，`close_qfq` 序列空 | 同 P4 | 没接 | G2 |
| P6 | 信号卡空，建议/候选/计划/提醒/复盘全空 | `UI-PATROL-TRIAGE-1209/sql/out.txt:193-223`（3 卡 draft、0 实例）；workers/daily.py:68-73（零 active 实例不产信号）；workers/signal_rt.py:17-25（生产直接返回） | 没有任何 active 实例 | 策略生命周期对页面锁死：strategy/reviews.py:476-484 恒拒 simulating→published；普通用户只能对 published/observing 建实例（strategy/instances/creation.py:182-188）；管理员 simulating 分支无页面入口（pages/strategies/StrategiesPage.tsx:19-20,49-51），且 api/v1/instances.py:305-314 只用 AuthDep（auth/deps.py:148-165 无人类会话＋密码复核） | 没做完＋没开 | G6 |
| P7 | 即使建了实例，盘后策略也拿不到因子/标量 | workers/daily.py:302-312（取 `instrument.factors/scalars`，缺省空）；marketdata/daily_snapshot.py:174-190（本人行情结构不提供这两项） | 求值输入为空 | 求值输入没接线（与 G2 因子同源，另缺 scalars 上游，上游是否已有＝未验证） | 没接 | G6 |
| P8 | hold_risk_monitor（H-01）建不出实例 | docs/strategies/cards/hold_risk_monitor.md:51-57（system_only）；creation.py:181-185（`STRATEGY_SYSTEM_ONLY`）；strategy/instances/service.py:134-147（系统挂载入口运行调用方未定位） | 普通创建拒绝 system_only | 系统组件挂载路径未接运行（可能无调用方，未验证） | 没做完 | G6 |
| P9 | 策略库几乎为空：24 项只入库 3 项且全是草稿 | `ROOT-1209/strategy-codex.md` §1–§2（A1/B6/C7/D6/E1）；`DU-1209/approved-reviews-ro.out.txt:2-5` | 21 项未入库，3 项从未 draft→simulating | 卡供给与启用两头卡住：可导入的正式卡只有首批 3 张；其余缺数据前提（C）或引擎能力（D）；S-02 在 PR #911 | 没开＋没做完 | G7 |
| P10 | 新卡跑起来也只覆盖自选＋持仓 | docs/strategies/cards/st_pullback_ma.md:98,166、sw_ma_trend_pullback.md:201、hold_risk_monitor.md:147（`screen: null`）；signals/screen.py:19-45；strategy/universe_norm.py:59-62 | 池范围归一为持仓∪自选 | 卡未声明 screen，引擎无全市场筛选入口 | 没做完 | G7 |
| P11 | 日报／今日关注 情绪 18 项缺失 | `DAILY-USABLE-1209.md` §0.5；aggregates/market_limits.py:29-30,214-217,324-328 | 12-09 时限价规则 0 行；读侧比例表只有 main/star/chinext、无 bse；delisting 落「缺依据」 | 规则数据未登记（已于 12-09 07:14 MST 登记 3 段，`DU-1209/DU-2a/seed-apply.out.txt`）＋读侧比例表缺北交所 | 没开＋没做完 | G4 |
| P12 | 日报 成交额 6、sector_market 18 缺失 | reports/dimensions.py:447-469（`unit_verified_at`）、:323-326（sw_l1、ind_rs20 固定 unverified） | 单位与生产者未核验，闸门不放行 | 核验登记没做（数据有，闸门没开） | 没开 | G4 |
| P13 | 日报/今日关注在本人快照缺失时整批 missing_input_or_warmup | reports/dimensions.py:201-228；`DAILY-USABLE-1209.md` §0.3 | 无本人快照→序列空 | 上游日线不全（G1）导致快照缺格；本身设计正确 | 没采（下游） | G1 |
| P14 | 日报基本面 36 项、个股页财务暂无 | cli/__main__.py:33-34（利润表 CLI 注册）；workers/ 与 jobs 无引用（Codex K9）；`UI-PATROL-TRIAGE-1209/sql/out.txt:403`（财务版本空） | 利润表从未自动采 | 采集器只做到手工 CLI，未挂排程（授权复核 PR #832 草稿未合） | 没开 | G5 |
| P15 | 日报 capital.main_net_20d 6 项、个股页资金流暂无 | api/v1/security_fund_flows.py:101-119（固定 Placeholder 读取器）；reports/fund_flow_observation.py:125-151（日报已有读口）；`DAILY-USABLE-1209.md` §0.7（回执 12-05 起过期） | 读口是占位，采集手工，回执过期 | 同 P14：采集未排程＋个股读口没接到已入库原件 | 没开＋没接 | G5 |
| P16 | 个股页周K 恒空 | marketdata/owned_daily_read.py:50-54；bars_read.py:149-162；docs/api-contract.md:955-956（契约要求按自然周聚合、先复权后聚合） | 非 d/1m 一律返回占位空 | 读侧契约未实现 | 没做完 | G3 |
| P17 | 个股页公告、因子「暂无/无来源」 | api/v1/security_announcements.py:121-136；api/v1/security_factors.py:67-86 | 默认绑定占位读取器 | 没有采集器也没有读取器（新功能，本轮不做） | 没做完（未立项） | G3 |
| P18 | 「分钟线看不到」；688981 显示异常 | pages/stock/StockPage.tsx:91（默认 `initial="d"`，早期默认分时：`UI-VIEW-1209.md` §一引 b79ce80）；features/terminal/ChartPanel.tsx:101-126、styles.css:94-95,242（分时 170px 排在日K下、overflow hidden） | 分时要手点；终端栏高不足时分时被裁 | 前端默认周期回归＋终端布局固定高度；688981 另叠加 P2（缺当日日线）、P4（回落不复权）、P16（周K空），具体是哪种＝未验证（无页面截图） | 显示错 | G8 |

### 用户 t2187 八条 → 根因组
| 用户原话 | 对应问题 | 根因组 |
|---|---|---|
| 数据不能自动补全 | P1、P2、P3 | G1（＋G0） |
| 信号卡空 | P6、P7、P8 | G6（数据侧依赖 G1、G2） |
| 盘后日报没内容 | P5、P11–P15、P6 | G2、G4、G5、G6、G1 |
| 今日关注缺失提示 | P5、P11–P13 | G2、G4、G1 |
| 策略库空 | P9、P10 | G7（启用依赖 G6） |
| 各页面缺失提示 | P4、P14–P17 | G2、G3、G5 |
| 分钟线看不到 | P18 | G8 |
| 688981 显示异常 | P18、P2、P4、P16 | G8、G1、G2、G3（具体症状未验证） |

## 2. 根因组与根治方案（定案）
外部做法均读到文档或代码（提交哈希为 2026-12-09 取得的 HEAD）：
- [Qlib data_collector/base.py@8a165037](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/scripts/data_collector/base.py)：`collector_data` 按 `max_collector_count` 轮次只重取上一轮的 `error_symbol`，单标的失败不停整批；`check_data_length` 不足的视为未完成再取。
- [Qlib yahoo/collector.py@8a165037 L455-472](https://github.com/microsoft/qlib/blob/8a165037314818e6d6b93dc165841e5582063a74/scripts/data_collector/yahoo/collector.py#L455-L472)：复权因子是采集归一化阶段的固定产物 `factor=adjclose/close`，与价格同批落库；[Qlib 数据层文档](https://qlib.readthedocs.io/en/latest/component/data.html)：`$close/$factor` 还原原价。**差异：Qlib 缺 adjclose 时 factor 置 1，我们按 G-ARCH-extern-gap-r2.md:58 定「缺因子不以 1 补齐」，保持失败即空。**
- [Backtrader 重采样文档](https://www.backtrader.com/docu/data-resampling/data-resampling/)：周K由日K经 `resampledata(timeframe=Weeks)` 聚合，按时间边界对齐（`bar2edge`/`rightedge`）。
- [vnpy_ctastrategy engine.py@7a8768de L679-735](https://github.com/vnpy/vnpy_ctastrategy/blob/7a8768de9784dda35a7b261a7ade1dbfbff50919/vnpy_ctastrategy/engine.py#L679-L735)：策略分「初始化」「启动」两步，未初始化拒绝启动，由人在界面上逐步操作；[vnpy_paperaccount README@1167dec5](https://github.com/vnpy/vnpy_paperaccount/blob/1167dec502331c3f4385972631de2e89dac80f71/README.md)：模拟交易是独立模块，基于实盘行情本地撮合，不碰真钱。
- 内部既有学习：`G-ARCH-extern-gap-r2.md:46`（Dagster 按分区对账回填）、`:56-58`（qfq 不可用时的披露口径）。

### G0 修复停在草稿／文档，没合进 main（跨组流程根因）
- 证据：开放草稿 PR #686（北交所日线写入准入）、#738/#740（自选日线补采分段）、#830（同证权息接入日报复权因子）、#831（共享出口收后复权日线与分红原包）、#832（利润表/资金流发前复核授权），最后更新 12-03～12-06（`gh pr list` 12-09 读取）；#907、#895 方案只在文档（`DAILY-USABLE-1209.md` §1.1）。
- 定案：编排者开一次「草稿清账」：每个草稿 PR 判「并入某 DU 单（列名）／关闭（写替代单号）」二选一，不留第三态。#830/#831 并入 G2 由后端先评可复用度；#738/#740 并入 G1（DU-1b）；#832 并入 G5；#686 并入 G4。
- 根治点：流程层（编排者派单规则），不改代码。契约：不变。
- 验收：清账后开放草稿 PR 中与 G1–G8 相关的为 0，每个关闭 PR 评论里有替代单号。能抓住的错误：草稿被遗忘、同一修复在新单里重写一遍（重复劳动）。
- 依赖：无，先做。负责：编排者；架构师出逐 PR 判定表（Cx L1 ro）。红线：无。

### G1 收盘采集失败后不会自愈（日线、个人池漏格、行业资金流）
- 问题：P1、P2、P3、P13。
- 根治点：采集编排层（`ingest/daily_market_close.py` 组状态机、个人池对账、`ingest/sector_close.py` 维护轮），按 Qlib「只重取失败项、多轮」做法：①只隔离可证未发页，其余页照发（DU-1a，方案 #907@f1ee6850）；②收盘复检的缺格自动入补采队列，复用 gapfill/outbox/upsert（DU-1b，并入 #738/#740）；③`wrong_trade_time` 格在发布时刻后经既有 `replay_received` 有限次自动回放（DU-1c）。硬闩、HTTP 503、Q 类不确定页照停，HALT 永不自动清。
- 定案：按现有 DU-1a/1b/1c 实施，不调大任何上限（500 组大小不是根因）。
- 契约变化：外部 API 不变；内部状态新增「页隔离」与「补采」状态，受影响入口逐一验收：`daily_market_close` 计划器、outbox、`/admin/ingest/status` alerts（licences/ingest_status.py）、收盘复检 `daily_bars.close_recon`、`workers/daily.py` 就绪判定、`cli/daily-bars-gaps` 汇总口径（DU-1.md §5 已列）。
- 验收（每条写能抓住的错误实现）：
  1. 夹具一组 500 页、第 k 页注入发送期 OSError：其余 499 页照发、第 k 页隔离不重发 → 抓「仍整组停」和「把不确定页当未发重发（双计费）」。
  2. 注入 HTTP 503 → 整日硬停 → 抓「把所有失败都当可隔离」。
  3. HALT 存在时零发送且 HALT 不被清 → 抓「补采绕过 HALT」。
  4. 收盘复检缺 1 格 → 当晚维护轮补上且 `security_bars` 可读 → 抓「只告警不补」。
  5. `wrong_trade_time` 格在发布时刻前不回放、之后至多 N 次 → 抓「无限重试」「发布前就回放拿旧数」。
  6. 真实 PG 端到端 skip=0，禁调 spy 覆盖全部出口（MISTAKES 末条）。
  7. 上线后连续 2 个开市日北京 22:45 前沪深日线行数 ≥ 上市池−停牌，行业/概念当日有行，零人工补单。
- 依赖：无；1a 先合，1b 依赖 1a，1c 并行。负责：后端（实现）、运维（巡检）、测试；Cx L3（1a、1b）、L2（1c）。
- 硬红线：生产部署（编排者审后代批）；采集是例行真调，验收不新增额外真调；不删数据（临时目录 `state/bj-price-*` 等按 T-A1208 验收后清理，需编排者确认，非用户数据）。

### G2 复权因子没有生产方
- 问题：P4、P5、P7（因子部分）、P18（688981 回落）。
- 根治点：采集归一化层＋特征层：参照 Qlib「因子是采集固定产物」，在收盘维护轮日线落库后串上 ①除权事件写入（来源按编排者 12-09 06:48 裁定③：麦蕊 f，T003 补测→1–2 只真调比对，不过退本地 TDX gbbq）→ ②`produce_adjust_factors` → ③现有 `adjustments.freeze` 已能冻结（daily_snapshot.py:362-373）。qfq 读口（owned_daily_read.py:53）改为读已冻结因子换算，缺因子返回空并带缺口说明（不以 1 补齐）。
- 定案：生产方挂进现有维护轮，不另起调度；#830/#831 先由后端评复用度，能用就并入本单。
- 契约变化：是。受影响入口：`GET /securities/{code}/bars?freq=d&adjust=qfq`（docs/api-contract.md:956）、日报 technical 维度（reports/dimensions.py:194-228）、盘后策略输入 factors（workers/daily.py:309-312）、前端回落逻辑（api/marketQueries.ts:266-279，G3 完成后删回落）。
- 验收：
  1. 夹具含一次送股＋一次派息：qfq 收盘＝独立算法复算值（features/pipeline.py:137 口径）→ 抓「方向反了（后复权当前复权）」「派息漏算」。
  2. 除权事件缺失的标的：qfq 返回空＋缺口，不是原价 → 抓「缺因子按 1 补齐」。
  3. 事件 `ex_date` 晚于交易日不生效 → 抓「用未来事件（前视）」。
  4. 同一输入重跑两次版本行不增（幂等）→ 抓「重复写版本」。
  5. 真实 PG 端到端：维护轮跑完后 `report_adjustment` 已冻结、日报技术面缺口为 0。
- 依赖：G1（日线完整）先；与 G4、G5 并行。负责：后端；Cx L3。
- 硬红线：真调麦蕊（1–2 只比对，编排者逐次批）；生产部署。

### G3 读侧契约没实现（周K、个股资金流读口、公告/因子）
- 问题：P15（读口部分）、P16、P17。
- 根治点：读模型层（marketdata 读取器、api/v1 读取器绑定）。①周K：按契约由日K聚合，先复权后聚合（Backtrader resampledata 同理，按自然周边界）；②个股资金流：读取器从已入库同证原件投影（复用 reports/fund_flow_observation.py:125-151 的读法）替换 Placeholder；③公告、因子：保持「无来源」，本轮不立项（新功能）。
- 定案：①②做，③不做。
- 契约变化：不改契约，只实现既有契约（docs/api-contract.md:955-956）；受影响入口：`/bars?freq=w`（none/qfq 两种）、`/securities/{code}/fund-flows`、个股页周K与资金流区块。
- 验收：
  1. 跨周、含停牌日、含节假日周的夹具：周K 开＝周首个交易日开、收＝周末交易日收、高低为周内极值、量额求和 → 抓「按 7 天滑窗」「停牌日补零拉低 low」。
  2. qfq 周K＝先日K复权再聚合 → 抓「先聚合后复权」。
  3. 资金流读口只返回本人授权的同证原件，跨用户返回空 → 抓「读到他人数据」。
  4. 无原件时仍返回契约内的 unavailable 而不是 500 → 抓「异常穿透」。
- 依赖：qfq 周K依赖 G2；资金流有数依赖 G5。负责：后端；Cx L2。红线：无。

### G4 日报事实闸门：规则与核验没登记
- 问题：P11、P12。
- 根治点：规则数据层＋聚合读侧：①限价规则已登记 3 段（DU-2a，07:14 MST）；②`aggregates/market_limits.py:324-328` 比例表补北交所（读已登记规则里的 bse，而不是写死），`delisting` 首日规则按 market_rules 明确处理；③成交额单位按已有核验口径写 `unit_verified_at`；④sw_l1、ind_rs20 生产者核验登记（运维出核验记录）。
- 定案：比例表从已登记规则版本读取，不在代码里再写一份常数。
- 契约变化：否（日报字段不变，缺口减少）。受影响入口：日报 sentiment、capital.f.amount、sector_market 维度；今日关注提示。
- 验收：
  1. 北交所标的涨停价＝昨收×1.30 按规则舍入 → 抓「bse 仍落缺依据」「用 10% 主板比例」。
  2. 规则表某段生效日之前的交易日用旧段 → 抓「一律用最新段」。
  3. 未核验单位的成交额仍判缺口 → 抓「直接放行未核验」。
  4. 次一开市日日报情绪、成交额缺口为 0（对有 is_final 日线的自选股）。
- 依赖：无（可与 G2 并行）；#686 并入。负责：后端（②③）、运维（④核验记录）；Cx L2。红线：无（规则表只增不改）。

### G5 采集器只做到手工 CLI，未挂排程
- 问题：P14、P15（采集部分）。
- 根治点：排程层：把 `cli/income_statement_raw.py`、`cli/fund_flow_raw.py` 背后的采集函数挂进 ingest 维护轮，沿用回执与额度；个股资金流回执改常设 rate_grant 到 2027-09-11（DU-4b，`DAILY-USABLE-1209.md` §0.7）。并入 #832（发前复核本人授权）。
- 定案：挂进现有维护轮，频率：利润表按财报季周检，资金流每开市日收盘后一次。
- 契约变化：否。受影响入口：维护轮排程表、额度账、`/admin/ingest/status`。
- 验收：
  1. 许可无效用户零外呼（禁调 spy 全出口）→ 抓「对无许可用户也发」。
  2. 同日重复触发不二次发送（去重键）→ 抓「重复计费」。
  3. 回执过期时停发并告警，不静默 → 抓「过期仍发」或「静默失败」。
  4. 300502.SZ `/financials` ≥1 期、`/fund-flows` ≥20 日（上线后）。
- 依赖：G1 的维护轮改动先合，避免同文件冲突。负责：后端；Cx L2。红线：例行真调（已授权的采集口径内）；生产部署。

### G6 策略启用路径锁死、求值输入未接线
- 问题：P6、P7、P8。
- 根治点：策略生命周期层＋鉴权层＋求值输入层。参照 vn.py「初始化→启动两步、人工逐步操作、模拟独立于实盘」：①不放开 simulating→published（reviews.py:476-484 保持）；②新增管理员页面「启用模拟」入口，simulating 实例创建只经「人类会话＋密码复核」依赖（新依赖加在 auth/deps.py，instances.py 的旧管理员 simulating 分支迁入后删除，creation.py:182-184）；③system_only 组件（H-01）由系统挂载入口建实例（service.py:134-147 接运行调用方），不走用户创建；④求值输入：daily_snapshot 为 active 实例的标的补 factors（来自 G2）与 scalars（上游未验证，后端先核是否已有生产者，可能无）。
- 定案：按 DAILY-USABLE-1209 §5 解锁设计＋DU-3 实施；首张启用卡 S-01（`DU-1209/DU-3-enable-request.md` §3）。
- 契约变化：是。受影响入口：`POST /strategy-instances`（管理员 simulating 分支移除）、新「启用模拟」入口、`StrategiesPage` 启用按钮、`workers/daily.py` 17:30 批次、审计事件。
- 验收：
  1. 只有普通会话（无密码复核）调新入口 → 拒绝 → 抓「只验 AuthDep」。
  2. 旧 `POST /strategy-instances` 对 simulating 版本 → 拒绝 → 抓「旧旁路没删」。
  3. 非管理员调新入口 → 403 → 抓「权限放宽到普通用户」。
  4. 对 draft 版本 → 拒绝 → 抓「跳过 G1–G7」。
  5. simulating→published 仍抛 PROMOTION_GATES_NOT_MET → 抓「顺手放开晋级」。
  6. 启用后下一批次无 `pipeline.active_instances_missing`，候选信号可追溯到实例；停用后下一批次不产出 → 抓「停用不生效」。
  7. factors 为空时策略判缺输入而不是按 0 打分 → 抓「空输入当信号」。
- 依赖：数据侧 G1、G2 先通（否则启用后仍无内容）；实现可与 G1 并行。负责：后端（②③④）、前端（入口页）；Cx L3。
- 硬红线：**启用策略须用户本人批准**（draft→simulating、G7、建实例）；不碰真钱。

### G7 策略供给不足（卡未入库、池范围收窄）
- 问题：P9、P10。
- 根治点：卡内容层（策略研究员）＋筛选引擎层：①首批只推进 S-01，S-02 走 PR #911；②`screen: null` 的卡在卡内声明池范围，引擎全市场筛选入口（signals/screen.py:19-45）本轮不做，卡面「全市场」文案改为与运行一致的「持仓∪自选」；③C/D 类 13 项按依赖登记，不入库。
- 定案：本轮不扩全市场筛选；卡面文案对齐运行口径。
- 契约变化：否。受影响入口：cards_import 预检、策略库页面列表。
- 验收：
  1. 导入后库内卡版本与仓库卡文件摘要一致、重复导入幂等 → 抓「同号覆盖」。
  2. 卡面池范围与 universe_norm 归一结果一致 → 抓「文案说全市场、实际只跑自选」。
  3. G1–G6 全为 pass/warn 且 warn 逐项列出（DU-5 口径）。
- 依赖：G6 入口交付后才有意义。负责：策略研究员（卡）、后端（导入执行）；Cx L2。
- 硬红线：生产库导入＝生产写入（编排者审）；启用须用户本人批准。

### G8 前端显示：默认周期回归、终端布局裁切
- 问题：P18。
- 根治点：前端页面层：①个股页默认周期恢复「分时」（停牌时日K，回到 b79ce80 口径，StockPage.tsx:91），同步改固化「默认日K」的用例；②终端中栏改为分时与日K可切换或栏内可滚动，分时不被 overflow 裁掉（styles.css:94-95,242；ChartPanel.tsx:101-126）；③qfq 回落图例在 G2 交付后删除。
- 定案：①②做；688981 具体症状先用 UI-WALK 在 8080 取截图确认（编排者本机跑），再判是否另有问题。
- 契约变化：否。受影响入口：个股页、市场页（共用 PriceChartPanel）、终端页。
- 验收：
  1. 正常股打开个股页默认分时、停牌股默认日K → 抓「一律分时（停牌股空图）」。
  2. 1280×720 视口下终端分时可见高度 ≥ 设计值 → 抓「只在大屏可见」。
  3. 市场页默认仍分时 → 抓「改共用组件波及市场页」。
- 依赖：无，可随时并行。负责：前端；Cx L2。红线：无。

## 3. 报告间矛盾与裁定
| # | 矛盾 | 出处 A | 出处 B | 裁定 |
|---|---|---|---|---|
| C1 | 「report_adjustment 在 src 只有读方」 | `DAILY-USABLE-1209.md` §0.4 | reports/adjustments.py:143、daily_snapshot.py:373（freeze 会写） | 以代码为准：写方存在但被 adjust_factor 版本门住，因子生产函数零调用；根因「因子无生产方」成立，§0.4 措辞作废 |
| C2 | 限价规则版本 0 条 | `ROOT-1209/strategy-codex.md` §5 | `DU-1209/DU-2a/seed-apply.out.txt`（3 段，12-09 22:14 北京＝07:14 MST） | 策略稿取证在登记前；现已登记，情绪缺口剩余原因是读侧缺 bse（G4） |
| C3 | 北交所比例「缺失」 | 任务单（market_limits.py:326） | 规则表已有 bse 30（seed-apply.out.txt） | 两者都对：库里有、读侧比例表没读 → 读侧缺陷 |
| C4 | 全市场日线「失败 423/325 页」 | `DAILY-USABLE-1209.md` §1.1 | 同文 §0.1、`DAILY-USABLE-1209-sql/out.txt:6-13` | §0 为准：1 页真失败＋其余连坐 |
| C5 | 周K 是「后端缺陷」还是「设计缺口」 | `UI-VIEW-1209.md` §一 | `DAILY-USABLE-1209.md` §1.5 | 契约已写（api-contract.md:955-956）→ 归「功能没做完」，按 G3 实施 |
| C6 | 首启卡 H-01 还是 S-01 | DU-3 §3 条件分支（H-01 v2 候选） | `DU-3-enable-request.md` §3 | H-01 system_only 建不出用户实例（creation.py:181-185）→ S-01 |
| C7 | 终端分时「被裁是缺陷」 | `UI-VIEW-1209.md`（估算） | Codex K12「取决于面板高度」 | 有条件缺陷；估算未实测，标「未验证」，G8 验收 2 用固定视口兜住 |
| C8 | 8080 代码基线 | `UI-PATROL-TRIAGE-1209.md`（b0eff0d3 精确树未核） | `ROOT-1209/data-chain.md` 进度（后端与 main e2fc16e4 逐字相同） | 采用后端新证据，但本人未复核，标「未验证」；行号一律用 main |

### §3.1 与 ROOT-INDEP 对照（复核追加，09:50 MST）
说明：INDEP 的组号与本表不同号（INDEP G4＝本表 G6/G7，INDEP G5＝本表 G2/G3），下表按内容对应。原文 §3 C1–C8 不动。

| # | 对照点 | 证据 | 裁定 | 改分组/批次 |
|---|---|---|---|---|
| I1 | 分钟线：本表 P18 归 G8 前端显示；INDEP G6 归采集覆盖（P2 串行、cap、日线让行；12-08 仅深主板 1190 只） | out:168-171（12-04 5215→12-09 214）；out:183-185（12-09 listed done 200、partial_or_invalid 8、server_error 1）；out:211（688981 分钟线到 12-09）；ingest/personal_minute_close.py:311-360（listed P2、每轮 `_first_gap` 1 只、cap、`daily_due` 让行）、:263-276（同许可同 requester 当天有 queued 或非 partial_or_invalid/data_missing 的 failed → 视为额度用尽停发）；codes 按代码排序 :137；page-map.md:33-35（F1 默认日K、F2 裁切、F3 空态文案）；ROOT-INDEP-1209.md:72-76 | 两边各对一半，是两个问题：自选/持仓（688981）的分钟数据在，断在页面 → P18/G8 保留；名单覆盖 5215→214 是采集侧 → 新增 P19/G9（见 §4.3）。12-09 名单 1 次 server_error、12-08 1 次 queued 都能触发当日停发，缩水机制部分可解释，完整归因未验证。与 G1 共用维护轮调度，但停发机制各自独立，不合组 | 分组 +1（G9）；批次不变 |
| I2 | 收盘全市场快照 5581 只已入库未接成日线，可兜底（INDEP G2） | ROOT-INDEP-1209.md:46-49；db/tables/market.py:448-479（列：code、ts、price、pct_change、payload、volume、amount；无 OHLC 专列、无 is_final；注释「只保留当日 + 近 5 日」）；marketdata/realtime_close.py:1（「交易终值仍由日线确认」）、:24-26（market.close 收盘后五分钟一次）、:127-136（盘中 market.intraday 也写同表）、:222-231（batch_id＝请求日志 id，可按 requester 区分批次）；out:398-399（近 7 天 market.close 4 次、market.intraday 597 次）；marketdata/daily_finality.py:12（正式日线 17:10 门槛）；daily_bars 写入方仅 marketdata/daily_bars.py:574,723 | 不能直接作为 G1 正式日线兜底：同表混有盘中批，整表或取最新一行会混入盘中价；无 is_final；只留 5 日。可作「盘后成交旁证/对账证据」（现有 reports/market_close.py、ingest/daily_bars_empty.py 已按批次、时点这样用）。若以后要用，只许取 requester=market.close 批次且 15:00≤ts，并标来源、不冒充 is_final 正式日线——本轮不采用 | 不改分组；不改批次 |
| I3 | 市场环境未接线（INDEP G7 次要项）：对应本表 P7 scalars/factors，还是另一个问题 | ROOT-INDEP-1209.md:80；aggregates/market_overview.py:794,796,872,933（「F25/G-02 参数未批准，未生成市场环境结论」）；aggregates/service.py:549-550；page-map.md:15（B1）；docs/contracts/T-A219-market-overview.md:82,251（F25/G-02 参数未批准，regime 门控 enabled=false）；workers/daily.py:309-312（策略输入 factors/scalars） | 另一个问题。P7 是盘后策略求值的个股输入；大盘环境 regime 是市场级字段，契约明确因参数未批准而保持空，不是接线漏做。新增 P20，新组 G10「市场环境参数未批准（按契约保持空）」 | 分组 +1（G10）；批次不变（本轮不做） |
| I4 | DU-3 排序会撞 STRATEGY_VERSION_NOT_RUNNABLE（INDEP §四 DU-3） | strategy/instances/creation.py:182-188（system_only 先拒；published/observing 或管理员＋simulating 放行，否则 NOT_RUNNABLE）；strategy/reviews.py:422-475（draft→simulating 有审核门）；DU-3-enable-request.md:43-45（步骤 1 先 draft→simulating，步骤 2 新入口建实例）；code_entry 在 src 只被 reviews.py:46、promotions.py:257 用于内容摘要，运行时取 version.config.spec（workers/daily.py:291） | 不成立（按 DU-3 既有顺序）：先 draft→simulating，再由管理员经新入口建实例，lifecycle 检查通过；若跳过步骤 1 直接建实例才会撞。code_entry 为空不阻断模拟运行（运行走规则模板 config）。DU-3-enable-request 建议不改；只建议在其步骤表旁注明「步骤 1 未完成时步骤 2 会报 STRATEGY_VERSION_NOT_RUNNABLE」（由编排者决定是否加） | 不改分组；不改批次 |
| I5 | 本表 G0（草稿 PR 积压）INDEP 未列 | ROOT.md:51-56；ROOT-INDEP-1209.md:88,96（只提 #907 OPEN、#911 未实跑） | INDEP 漏了流程根因；G0 保留 | 不改 |
| I6 | 本表 G4（日报事实闸门：规则与核验）INDEP 未单列 | ROOT.md:100-110；ROOT-INDEP-1209.md:51-55（六维缺口并入其特征组）；data-chain.md:94；seed-apply.out.txt:20-28 | INDEP 漏了读侧闸门这一层；G4 保留，P11 措辞按 §4.2-① 更新 | 不改分组 |
| I7 | 本表 G5（采集器只做到手工 CLI）INDEP 未单列 | ROOT.md:112-122；data-chain.md:66-72（利润表、个股资金流只有手工 CLI，财务请求 0 条 out:279）；ROOT-INDEP-1209.md:70（只记四面板 0 条） | INDEP 记了症状未定位到「未挂排程」；G5 保留 | 不改 |

## 4. 未验证与待补证
- 后端 `data-chain.md`、前端 `page-map.md` 正式稿未交（交时本人只看到 data-chain 进度节、strategy-codex.md 草稿）；交齐后按其逐数据域结论复核 G1–G5 归类，有出入在本节追加。
- scalars 上游生产者：可能无，待后端在 data-chain 里给出处（G6④）。
- system_only 系统挂载入口的运行调用方：可能无（service.py:134-147）。
- 688981 页面具体异常：待 UI-WALK 在 8080 截图（编排者本机）。
- 12-08 的 HTTP 503 是否属全市场组：未验证（`DAILY-USABLE-1209.md` §0.1）。
- boliu 是唯一 admin：推断（R9 只出计数）。

### §4.1 终版复核：待补证项（复核追加）
| 待补证（原 §4 行） | 原结论 | 新证据 | 改后结论 | 影响修复顺序/定案 |
|---|---|---|---|---|
| :176 后端/前端终版未交 | 交齐后复核 | data-chain.md（终版，含 :93-99）、data-chain-sql.out.txt、page-map.md（终版） | 关闭，本节即复核结果 | 否 |
| :177 scalars 上游生产者 | 可能无，待后端给 | workers/daily.py:309-312 取 instrument.scalars 缺省 []；marketdata/daily_snapshot.py:174-190 `_instrument` 无 scalars 键；全仓 rg `"scalars"` 只命中 workers/daily.py、intraday/engine.py、reports/dimensions.py（均为读取） | 关闭：可能无（src 无写入方），G6④「后端先核」改为「需新建生产者」 | 否（G6 定案不变，工作量增加） |
| :178 system_only 挂载运行调用方 | 可能无 | strategy/instances/service.py:134-147 注释「No call sites until…」；全仓 rg `attach_system` 只有定义与 selfchecks/test_tb73_instances.py:21,72,192 | 关闭：可能无（只有测试调用） | 否 |
| :179 688981 页面具体异常 | 待 UI-WALK 截图 | ROOT-INDEP-1209.md:69（8080 只 GET：d&none 494 条止于 12-07；默认 qfq 0 条 unavailable；w 0 条 unavailable；1m 240 条 is_final 全 false）；out:205-206,211；page-map.md:58（页面实况未验证） | 部分关闭：接口层已证实＝缺 12-08/12-09 日线（P2）＋qfq 空回落（P4）＋周K空（P16）；浏览器渲染仍未验证 | 否 |
| :180 12-08 HTTP 503 是否属全市场组 | 未验证 | DAILY-USABLE-1209-sql/du-1209-ro.sql:16（R3 限定 dataset='daily_bars'）、out.txt:48（12-08 failed 503 1）；out:51-52（12-08 daily_batch 出箱 uncertain_network_result 1、daily_bars_network 1）；ROOT-INDEP-1209.md:43 | 仍未验证：503 属日线数据集，但请求与出箱页无关联键，不能判是否全市场组那 1 页 | 否（G1 硬停规则不变） |
| :181 boliu 唯一 admin | 推断 | ROOT-INDEP-1209.md:82（users 2、许可 1 条）只出计数 | 仍未验证 | 否 |

### §4.2 终版 data-chain 三处断点变化
| # | 问题/组 | 原结论 | 新证据 | 改后结论 | 影响修复顺序/定案 |
|---|---|---|---|---|---|
| ① | P11/G4 涨跌停 | 「12-09 时限价规则 0 行」＋已登记 3 段；读侧无 bse | data-chain.md:94；out:295（3 行）；DU-2a/seed-apply.out.txt:20-28（created_at 12-09 22:14:34+08，日报截止 17:30）；aggregates/market_limits.py:86-87（created_at > as_of → 「登记晚于日报截止」）、:29-30（EXCHANGE_BOARDS 只有 SH/SZ）、:326-328（比例表无 bse）；out:347,360,374（12-07～12-09 情绪各 18 缺） | P11 直接原因改为：「规则 3 段已于 12-09 22:14 北京登记，但晚于 12-09 17:30 日报截止，故 12-09 日报看不到；12-10 起登记时间条件满足，情绪缺口是否恢复未验证」＋读侧比例表与板别校验不含北交所（仍成立） | 否：G4 根治点②（比例表读已登记规则的 bse）不变；G4 验收加一条「12-10 日报情绪缺口」观察 |
| ② | 分钟线（新）名单覆盖缩水 | 本表无此条；P18 只写页面 | data-chain.md:16,95；out:168-171；out:183-196；ingest/personal_minute_close.py:311-360、:263-276；ROOT-INDEP-1209.md:75 | 新增 P19「名单分钟线覆盖 12-04 5215→12-09 214 只」，归新组 G9「名单分钟线采集：P2 逐只串行、cap、日线让行、当日失败/排队即停发」。缩水完整归因未验证 | 分组 +1；批次：G9 列批 3，排在 G1 之后（共用维护轮）；不改批 1 |
| ③ | P2 688981 请求 done 日线停 12-07 | 复检只告警不补采；G1 | data-chain.md:15,46,96；out:205-206,221；data-chain-sql.sql:58-61（S04d 只按 dedup_key 含 688981，未按 dataset/endpoint_key）；ingest/daily_bars_consumer.py:341-352（requester="ingest" 为日线传输记录）；分钟线 requester 为 personal/listed.close.minute（personal_minute_close.py:40-41） | 该 done 请求按 requester 看是日线传输记录（推断，S04d 未输出 dataset）；「请求 done 却无当日行」的原因仍未验证；data-chain「采集→入库之间」定位证据不足。P2 仍归 G1（DU-1b 对账补采） | 否 |

### §4.3 终版漏项与新增组
| 新增 | 内容 | 证据 | 归组 | 处置 |
|---|---|---|---|---|
| P19 | 名单分钟线覆盖缩水 | 见 §4.2-② | G9（新） | 批 3；根治方向：名单分钟线当日停发条件（server_error/queued 即停）改为有限次重试，或明确产品口径「分钟线只保自选/持仓」（本轮不定实现，先由后端核 cap 与让行次数） |
| P20 | 大盘环境/仓位参考区间恒「未知」（/today、/market、日报市场摘要、风控 RC5/RC6） | page-map.md:15；aggregates/market_overview.py:794；docs/contracts/T-A219-market-overview.md:251 | G10（新） | 本轮不做：契约规定参数未批准时保持空；批准 F25/G-02 参数属策略规格事项，不在修复批次内 |
| 漏项 | 个股所属行业/概念固定空 | data-chain.md:19；master/profile.py:93-94 | G3 | 并入 G3③（本轮不立项） |
| 漏项 | 日报「次日关注」恒无、本股解释无供给；今日失效/计划触发恒空 | page-map.md:18-19；reports/service.py:533；aggregates/products.py:233 | G6（输出装配） | 登记，不改 G6 定案 |
| 漏项 | 指数概览读侧许可为 None 提前 no_source | data-chain.md:17,88 | G3 | 现状未验证，不新增 |
| 漏项 | 回执到期无告警（个人分时、指数 12-15 到期；资金流 12-05 已过期） | data-chain.md:29 | G5（验收 3 已含） | 不新增组 |
| 漏项 | 前端失败/加载态被画成「暂无」「数据完整」（F3、F4、F5、F13 等） | page-map.md:35-45 | G8 | 登记为 G8 后续项，不改 G8 本轮①② |
| 管理端次要 | 采集新鲜度恒空（B6）、证书筛选（B9） | page-map.md:20,23 | G1 可观测性／G3 | 不入总表 |

### §4.4 逐条核对（P1–P18）
- 一致（证据、直接原因、根因、组号均成立）：P1、P3、P4、P5、P6、P7、P8、P9、P10、P12、P13、P14、P15、P16、P17，共 15 条。出处：data-chain.md:14,18,20-22,24；out:6-8,246-253,267,274,279,285-289,302-322。
- 有出入：P11（①登记时间措辞）、P2（③原因仍未验证，组不变）、P18（①分钟线拆出名单部分为 P19/G9，P18 自身保留 G8），共 3 条。
- 合计核对 18 条；另新增 P19、P20。
- 拆组/合组：P18 不拆走，名单分钟线另立 P19；无合组。

### §4.5 更新后的摘要与修复顺序（不覆盖开头三行）
- **问题 20 条（P1–P20）/ 根因组 11 组（G0–G10）/ 最该先修不变：G1 收盘采集无自愈（DU-1a/1b/1c）＋G0 草稿 PR 清账，紧接 G2 复权因子无生产方。**
- 核心结论不变：主要是功能没做完，不是数据源不具备。补充：名单分钟线覆盖缩水（G9）是采集侧新发现；大盘环境（G10）是参数未批准、按契约保持空。
- 修复顺序：批 1 G0＋G1（DU-1a→1b、1c）＋G8 并行 → 批 2 G2、G4、G5 → 批 3 G3、G6、**G9** → 批 4 G7 → 用户本人批准启用。G10 不排批次（待参数批准）。收盘快照不作 G1 兜底。

## 5. 建议修复批次
1. **批 1（现在）**：G0 草稿清账（编排者，L1 ro）；G1 DU-1a 合入 → DU-1b、DU-1c；G8 前端并行（不碰后端文件）。
2. **批 2（G1 合入后）**：G2 复权生产（L3，含 1–2 只真调比对，逐次批）、G4 规则读侧与核验（L2）、G5 采集挂排程（L2）三路并行，按文件分工避免冲突（G5 与 G1 都碰维护轮，G5 排在 G1 之后）。
3. **批 3**：G3 周K/资金流读口（qfq 周K 等 G2）；G6 启用入口实现（可在批 2 期间开发，合入排在 G2 后）。
4. **批 4**：G7 S-01 导入与 G1–G6 证据 → 编排者汇总 → **用户本人批准启用**（G6/G7 红线）。

## 6. Codex 与审核
- Codex：用于核 K1–K12 已知根因在 e2fc16e4 的出处与新发现（L3 ro，×1，`runtime/codex/ROOT1209-ARCH-0027.last.md`）。
- 审核删减：K2 Codex 判「部分」，本人读 adjustments.py:129-182 与全仓 rg 后改为「写方存在但被门住、生产方零调用」；删去「probes/tb143_load_meta.sql 写除权事件」作为运行写方的含义（手工探针，非排程）；K12「部分」保留为未验证（C7）；其余逐条对行号核过。
- 外部资料：WebFetch/curl 读公开仓库与文档，未发送任何私有内容。

## 进度
- 09:25 MST 开工：读任务单/TEAM-RULES/MISTAKES；GROK-STOP-90、WRAP-85 均无；工作树 /workspace/team/runtime/root1209/wt @ origin/main e2fc16e4。后端 data-chain.md 仅阶段0、前端 page-map.md 与策略 strategy.md 未交，先用已有 DU/UI-PATROL/UI-VIEW/STRAT 证据。
- 09:33 MST 起 Codex L3 ro（ROOT1209-ARCH）核 K1–K12 出处在 e2fc16e4 是否成立；同时读外部学习笔记与成熟项目。
- 09:40 MST 外部资料已读：Qlib base.py 多轮补采/collector.py factor=adjclose/close、Backtrader resampledata、vn.py CTA init/start 与 PaperAccount；锁定提交哈希。
- 09:45 MST Codex ROOT1209-ARCH 回：K1/K4–K11 成立，K2/K3/K12 部分；本人复核 K2：`adjustments.freeze` 会写 report_adjustment（adjustments.py:143、daily_snapshot.py:373），但其前提 adjust_factor 版本的生产函数 `produce_adjust_factors`（horizon_adjust_factors.py:285）全仓零调用、`record_jnfh_events` 零调用 → 根因成立、措辞更正。另查到 6 个相关草稿 PR 积压（#686/#738/#740/#830/#831/#832）。开始写总表。
- 09:58 MST 总表 18 条、9 组、矛盾 8 条、批次写完；下一步：追加外出学习问题、删工作树、收工。
- 10:01 MST 外出学习偏差 5 问追加到 tasks/extern-study-questions.md 末节；工作树已删；收工。
- 09:43 MST 复核开工：data-chain.md、page-map.md 已终版，另有 ROOT-INDEP-1209.md（mcode）；工作树 /workspace/team/runtime/root1209b/wt @ origin/main e2fc16e4。
- 09:50 MST 复核：Codex L3 ro（ROOT1209B-ARCH-0943）核 A–E；本人逐条对原码与 out 复核。追加 §3.1（与 ROOT-INDEP 对照 I1–I7）、§4.1–§4.5（终版复核）；diff 确认原正文 0 行删改。结论：P1–P18 中 3 条有出入（P2、P11、P18），新增 P19/G9、P20/G10；修复顺序不变。
- 09:50 MST 收工：删工作树 /workspace/team/runtime/root1209b/wt。

### §4.6 G0 清单按判定表更正（架构师追加，09:52 MST）
- 依据 `ROOT-1209/G0-draft-table.md`：#686 原写「并入 G4」有误，它是北交所日线写入，与读侧闸门无关，判关闭；G0 原漏列 #647（并入 DU-2b/G2，与 `adjustments.freeze` 二选一）和 #654（关闭，迁移号 0051 与 main 冲突）。G0 的 PR 清单以判定表为准，修复顺序不变。
- 09:53 MST r2 开工：读 REDTEAM.md；worktree /workspace/team/runtime/root1209c/wt @ origin/main e2fc16e4；已核：8080 前端差异（cde4dc74..e2fc16e4 前端非测试 16 文件全是 #870/SSE-null 报价合并与 Cached* 类型改名，不含 StockPage 默认周期、qfq 回落、终端布局）；因子白名单 features/horizon_adjust_factors.py:127-128、:147。编排者追加 ROOT-INDEP-2、ROOT-REDTEAM-INDEP 并入 r2（含 r2.5）。
09:55 MST r2 进度：起 Codex L3 ro ROOT1209C-ARCH 核 V1–V10；并入 ROOT-INDEP-2/REDTEAM-INDEP 与后端三条（开关全开、财务回执不存在、指数 1 条可用许可）；本人同步核 G1 状态机（daily_market_close.py:264-271、:343-350、:383-413；BACKFILL_LATEST_START=22:45 ingest/daily_bars_plan.py:22）

---
# r2（架构师追加，2026-12-09 MST；基线 origin/main@e2fc16e4；Cx L3 ro）
说明：r1 正文与 §3.1、§4.1–§4.6 一字不改（错题本 #10），本节只追加。r2 并入：REDTEAM.md、ROOT-INDEP-2-1209.md、ROOT-REDTEAM-INDEP-1209.md、后端 data-chain.md:135-140 三条、策略研究员 STRAT-REDTEAM-r2-delta.md 十条。出处写法：`文件:行` 后端相对 `src/backend/app/`，前端相对 `src/frontend/src/`。标「Codex」的行由 `runtime/codex/ROOT1209C-ARCH-0955.last.md` 核过，本人对其中 V1c、V2、V5、V7 抽核原码。标「未验证」的没有出处或没有运行态证据。

## r2.0 一页结论
- **根因组：G0 退出根因组（降为交付跟踪项，已执行动作不变）；新增 G11（读侧占位清单）、G12（授权/回执生命周期）；G10 吞并 X3 并拆 a/b/c 三层；其余 G1–G9 全部改写。现为 12 组（G1–G12）＋1 个流程项。**
- 核心结论不变：主要是功能没做完，不是数据源不具备；补充三点：①因子链比 r1 写的更断（缺依赖版本写方，不止白名单）；②收盘日线全池按现速要跑到次日约 01:20，22:45 验收不可达；③「该开的没开」不适用于日线/行情/麦蕊三个总闸（它们是开着的），r1 的「没开」标签改称「未登记/未启用/未挂排程」。
- 回答用户八条：用户八条里「信号卡空」「今日关注缺失提示」「盘后日报没内容」「各页面缺失提示」「分钟线看不到」按 r1 原方案修完都不会消失，原因见 r2.1 的 G6/X1/G9；r2 的改动就是补上这些。
- 同步 8080 前端（16 个文件）**不能直接消掉八条中任何一条**；但上线验收要在含修复的版本上做，所以建议随批 1 的 G8 一起发一次，不单独当批 0 前置（r2.2②，编排者定）。

## r2.1 REDTEAM 逐条表态
记号：采纳／部分采纳／驳回。「r1 为何漏」只对采纳项写。证据均在 e2fc16e4，除非标 out（`data-chain-sql.out.txt`）或 R-out（`REDTEAM-sql.out.txt`）。

| 编号 | REDTEAM 要点 | 表态 | 证据 | r1 结论怎么变 | r1 为何漏 |
|---|---|---|---|---|---|
| R0 | G0 推翻：验收与用户现象无关；完成口径应是部署后用户入口回读 | **采纳** | r1 G0 验收只写「开放草稿为 0」（ROOT.md:55）；#686、#654 已关闭（G0-draft-table.md:3,20） | G0 退出根因组，改称「交付跟踪项」；各组验收统一加「上线读回」层（r2.2①）。已执行动作（#686、#654 关闭，#738/#740/#830/#831/#832 并入，#647 并入 G2）不动 | 把「合入」当完成，没问「用户入口读回」 |
| R1.1 | P2 存量：DU-1b 只补当日，不补 12-08/09 | **采纳** | DU-1.md:29,42；out:206 | G1 加「存量补采执行卡」（既有 multiday 通道，真调编排者逐次批） | 只看了自愈机制，没看存量 |
| R1.2 | 12-09 个人请求 done 却无行，可能「发了无行」 | **部分采纳** | out:221 与 ROOT-INDEP-2:题4 互相矛盾：INDEP-2 说从未出箱（池第 4634 位，cursor 只到 500/1000，ROOT-INDEP-2-1209.md 题4），REDTEAM 看到同键 done。本人核：池交错 `zip_longest`（ingest/daily_market_close.py:39-43），沪侧 2318 只，688981 在沪侧末位 → 位置 2×2317=4634，与 INDEP-2 吻合（Codex V2e，沪侧精确计数未验证）；dedup_key 含 `code:day:day`（data-chain-sql.sql:58-61 只按 key 含码匹配），done 记录可能是较早日期的单码历史页 | 主因按「从未出箱」；「发了无行」不排除，验收拆四计数（停牌/未发/结果不明/发了无行）；加只读 SQL：按 `split_part(dedup_key,':',4)` 拆日期再看 done 是哪天（未验证，需编排者执行） | S04d 只按码匹配，r1 未区分日期 |
| R1.3 | HALT 冻结日（12-02/04/07）仍缺 | **部分采纳** | out:131,134,144,146 | HALT 永不自动清不变；HALT 清除后的补采走同一对账；这类日子在验收里单列计数，不算「自愈失败」 | r1 只讲了 503 与 Q 类 |
| R1.4a | P3 回放前提：原包 vendor 时间若早，回放仍判早 | **采纳（诊断）** | 本人核原码：`_project` 用库内 `stored.fetched_at` 与 `stored.body`（ingest/sector_close.py:139-170），判定 `close_observation(entry.vendor_updated_at, day, stored.fetched_at)` 要求**每一条**都满足当日、≥15:00、≤接收、≥发布点 15:40（marketdata/sector_fund_flows.py:152-158，ingest/sector_close.py:175-186）；回放是同一输入的纯函数，同代码下结果相同。只有「判定代码变过」或「当时日历/许可状态不对」才会翻转（12-04 的 recorded_after_wrong_trade_time 属此类，ingest/sector_close.py:191-200） | DU-1c 不再写成 P3 根治。取证先行：解析已存原包，出 `vendor_updated_at` 的最小/最大值与 fetched_at 对比（只读，未验证） | r1 信了 DU-1 的设想，没追到判定函数输入 |
| R1.4b | 改法：换「额度内再取一次」 | **驳回（改法）** | `tick` 在 `grant.cap > len(ENDPOINTS)` 时 inactive、两类各一次（ingest/sector_close.py:214,244,268，Codex 未单列，本人读）；再取要新授权，属真调红线 | 不直接定改法：取证若显示原包全部早于 15:00 → 要改成「晚窗再取」并升 cap，需编排者批；若原包时间合格而判定失败 → 才用回放 | — |
| R1.5 | P13 不并入 G1，单列 | **采纳** | reports/dimensions.py:201-228；规则登记 12-09 22:14 北京晚于 17:30（aggregates/market_limits.py:86-87） | P13 从 G1 验收移出，单列验收「晚到数据不改写已出日报」 | 把时点问题当采集问题 |
| R2.1 | G2 链断：白名单拒 mairui_jnfh；ROOT 把裁定③误写成事件来源 | **采纳，且更深** | features/horizon_adjust_factors.py:127-131（ex_rights 只许 fake/tdx_gbbq）；ingest/adjusted_events.py:66-78（写 mairui_jnfh、配股价与比例写 0）；Codex V1a/b；DU-2.md:28-34（f＝前复权行情）。本人另查：`horizon_input_versions` 全仓只有三处写入——`_store`（只写 adjust_factor/derived，horizon_adjust_factors.py:275）、`market_rule_seed`、`delete_user_data`；**ex_rights 与 daily_bar 依赖版本行没有生产写方**（Codex V1c「可能无」，本人 rg 证实）。 | G2 重写，见 r2.2③ | r1 只查了「谁调用 produce_adjust_factors」，没往上查它吃的输入由谁写 |
| R2.2 | 因子齐了 RSI 仍置空、复权价仍带单位未核验附注 | **采纳** | reports/dimensions.py:240-243,469（Codex V3b） | G2 验收 5「技术面缺口为 0」改为按字段分「缺因子／预热／单位核验」三类，单位核验归 G4 | r1 把 24 项缺失全归因子 |
| R2.3 | 北交所本地算法直接缺因子 | **采纳** | ingest/gbbq.py:166-170（Codex V1d）；麦蕊 f 是否覆盖北交所：未验证 | G2 验收加「.BJ 标的 qfq 返回空＋明确缺口，不得按 1 补」；北交所在 T003 补测里单列 | r1 没读 gbbq 的 BJ 分支 |
| R2.4 | 前视：除权事件晚到会改写历史 | **采纳** | features/horizon_adjust_factors.py:235-259 已有版本与可见时点 | G2 验收加反例「证据在日报截止后到达，旧日报仍缺」 | r1 验收 3 只测了 ex_date |
| R3.1 | 公告/因子不做 → 「暂无」必然保留 | **采纳** | api/v1/security_announcements.py:121-136；security_factors.py:67-86 | G3 验收改为「缺失提示区分『未立项』与『缺数据』」；公告/因子写成已知残留 | r1 把「不做」当结论，没问页面怎么提示 |
| R3.2 | qfq 周 K 依赖 G2 | **采纳**（r1 已写依赖） | — | none 口径周 K 不依赖 G2，先做（INDEP 同） | — |
| R3.3 | 漏契约里的 hfq | **采纳** | docs/api-contract.md:955-963；marketdata/bars_read.py:108-117,149-190：`w` 下 none/qfq/hfq 都返回空（Codex V7） | G3 加 hfq；契约「无成交周不出 bar」「未完周 is_final=false」入验收 | r1 只看了 none/qfq |
| R3.4 | P15 须拆：读口归 G3，采集归 G5 | **采纳** | ROOT.md:26 | P15 拆为 P15a（读口，G3）、P15b（采集，G5） | 偷懒合并 |
| R4.1 | f.main_net_20d、sw_l1、ind_rs20、ann_risk_count_10d 读侧无条件判缺 | **采纳** | reports/dimensions.py:323-326 与 131-145,304-338（Codex V3b：固定返回 `unit_identity_or_frozen_producer_unverified`） | 这四键不归 G4/G5「登记/挂排程」可修，归新 G11 | r1 默认读侧会读库 |
| R4.2 | sector_market 18 项里 6 项是 f.market_regime，不属 G4 | **采纳** | UI-PATROL-TRIAGE-1209/sql/out.txt:451；aggregates/market_overview.py:794,796 | 移入 G10 | 同上 |
| R4.3 | 规则 12-09 22:14 才登记，晚于 17:30 | **采纳**（r1 复核 §4.2-① 已写） | aggregates/market_limits.py:86-87 | G4 验收 4 的时点改为「规则登记后的次一开市日日报」 | — |
| R4.4 | 比例表本就读规则段，缺的只是 bse 映射 | **采纳（更正 r1）** | aggregates/market_limits.py:29-30（EXCHANGE_BOARDS 只有 SH/SZ）、:326-328（rates 无 bse）；Codex V3a | r1「比例表补北交所、不在代码写常数」措辞作废：改为「补 bse 板别映射与 BJ 板别名单来源」；停牌/零量先走 NO_TRADING | r1 没读 `rates` 的来源 |
| R5.1 | 利润表授权单次有效 | **采纳** | ingest/income_statement_raw.py:221-239；Codex V4a（同授权已有尝试，下次即 `income_statement_budget_exhausted`）。资金流不是单次：累计额度＋回执复用（V4c） | G5 分两路：利润表「每次排程前先有新授权」；资金流沿用累计额度 | r1 当两者同型 |
| R5.2 | 利润表读侧只投影净利润，基本面 36 项至多少 6 项 | **采纳** | marketdata/owned_financial_versions.py:253-270；reports/dimensions.py:48-55（六键）；master/profile.py:95（total_shares 固定 None） | G5 验收改：「基本面缺口按键分」，不承诺清零；股本/资产负债/现金流量表另登记数据缺口 | r1 验收看「财务 ≥1 期」 |
| R5.3 | main_net_20d 读侧无条件缺 | **采纳** | 同 R4.1 | 资金流采了日报仍不显示 → G5 验收加「读侧接线后日报 capital.f.main_net_20d 有值」，该项依赖 G11 | 同上 |
| R6.1 | 盘中消费者生产直接 return | **部分采纳** | workers/signal_rt.py:17-26（非 test 环境直接返回，注释写明部署暂停）；intraday/engine.py:274-289（Codex V5a） | 登记为已知残留：盘中候选信号本轮不做（有意暂停，不在用户八条内）；G6 只保证盘后 | 属实，但不是 r1 范围 |
| R6.2 | S-01 的 list_days 18:00 才可知，17:30 批次拿不到 | **采纳** | docs/strategies/cards/st_pullback_ma.md:78-83,145-148；workers/jobs.py:582-583,604-610；marketdata/daily_snapshot.py:174-190；Codex V5e（未持仓且两项皆缺 → F2 缺 → `insufficient_data/wait`） | G6 加前置：盘后策略输入时点补到 ≥18:00 之后（补跑一次或把策略批次后移，不动日报 17:30 截止）；否则启用后信号卡是「数据不足」而不是空 | r1 查了生命周期，没查输入时点 |
| R6.3 | 池只有持仓∪自选，真实无信号会常态化 | **采纳** | R-out:60-61、strategy-sql.out.txt:50,58-60（有效自选 6 项、1 用户、实例 0） | G6 验收 6 去掉「必有候选信号」，改为「每个池内标的当日有评估记录（含 wait/insufficient_data），记录可追溯到实例」 | r1 把空当成无评估 |
| R6.4 | H-01 系统挂载要求 published/observing，而 simulating→published 恒拒 | **采纳** | strategy/instances/service.py:134-147,174-203（`attach_system`，只有测试调用方）；strategy/reviews.py:476-484；creation.py:181-188（system_only 先拒）；Codex V5f | H-01 单列「系统组件挂载」，本轮不承诺产出；G6 验收改写 | r1 以为接调用方即可 |
| R6.5 | 更简：复用现有 simulating 分支，在原入口加人类会话＋密码复核 | **部分采纳** | creation.py:181-188、api/v1/instances.py:305-323（旧入口只要 AuthDep＋CSRF，无当次密码重验，auth/deps.py:148-165；Codex V5f） | 采纳「不新增入口再删旧分支」，改为「原入口加人类会话＋密码复核依赖」，非管理员 403 不变；威胁模型（docs/threat-model.md:45-55）由后端核对后定稿，未验证 | r1 偏向新入口 |
| R7.1 | 首卡指向 S-01 v1，其 G7 审核已作废，仓库现行 v4 | **采纳** | docs/strategies/cards/st_pullback_ma.md:1-6（v4）、history/v1–v3；DU-3-enable-request.md:17-25；Codex V6 | 见 r2.5 与 DU-3 前置条件（STRAT 第 1、2、6 条） | 沿用了 DU-3 的版本 |
| R7.2 | 策略库列表不按生命周期过滤 | **采纳** | api/v1/strategy_cards.py:189-214,233-244（传 lifecycle 才过滤，默认含 draft） | G7 验收拆「可见模板数」「可启用数」 | r1 没看列表语义 |
| R8.1 | 名单分钟线覆盖 12-04 5215→12-09 214 | **采纳** | out:168-171 | 分钟线主因拆到 G9（采集），G8 缩范围（r2.1 D1、r2.3） | r1 复核已列 P19，但把它放在 G8 之外而没定因 |
| R8.2 | 自选池分钟线有数据，对自选股属页面问题 | **采纳** | out:186,211 | G8 保留布局/默认周期 | — |
| R8.3 | is_final=false 只画虚线，不隐藏 | **采纳** | components/charts/intradaySeries.ts:57-62 | L5 判「登记，不排批」 | — |
| D1 | 分钟线归因：自选归页面、全市场归采集 | **采纳，并按 INDEP-2 定案** | ingest/personal_minute_close.py:230-276,311-360（listed 为 P2、一轮 `_first_gap` 一只、`_spent` 遇任一 queued 或非白名单 failed 即返回 cap、让行 `daily_due`）；INDEP-2 实测 listed 上限 5222 未触及，串行约 8.8 只/分，12-09 一条 503 后零请求（未独立复核，取自 INDEP-2） | G9 见 r2.3 | — |
| D2 | 快照可兜底，但做法要改 | **采纳（REDTEAM 做法）** | db/tables/market.py:448-479（无 OHLC 专列、无 is_final）；marketdata/realtime_close.py:1,24-26,222-231；R-out:45-46（12-08 为 5580 只，12-09 为 5581 只；STRAT 第 7、8 条同） | 不作 G1 兜底；L3/L4 登记为「候选行」选项，需先做 #898 的 api-245 vs 247 比对、停牌另判、独立 source、is_final=false（r2.3） | — |
| D3 | 市场环境归 G-02/F25，不是接线 | **采纳** | aggregates/market_overview.py:794,796,872,933；aggregates/service.py:549-551 | 并入 G10（r2.3） | r1 复核当「不排批次」 |
| X1 | 读侧占位/硬编码清单（漏组） | **采纳** | reports/dimensions.py:323-326；aggregates/service.py:527,549-551,561；reports/service.py:533（`next_watch: []`）；master/profile.py:93-96（industry=None、concepts=[]、total_shares=None、float_shares 固定 None；Codex V3c） | 新增 G11 | r1 只查了「采集有没有」，没查「读侧写死缺口」 |
| X2 | 授权/回执生命周期（漏组） | **采纳** | data-chain.md:36,64（资金流 12-05 已过期；个人分钟、指数 12-15 到期）；income_statement_raw.py:233-239；后端新增：财务回执文件不存在（probe:6-29） | 新增 G12；时间炸弹：12-15 起个人分钟线与指数会再断 | 同上 |
| X3 | 市场环境 G-02/F25；feature_bars_daily 无写入 | **部分采纳** | 见 D3；`feature_bars_daily` 无生产写入（strategy/horizon/inputs.py:10，只被 risk/evaluation.py:235 读）对八条的影响未验证 | 并入 G10，不另立组；feature_bars_daily 只登记 | — |
| P10 | H-01 只看持仓，r1 归「持仓∪自选」不准 | **部分采纳** | docs/strategies/cards/hold_risk_monitor.md:96；本人未逐行核 | G7 文案对齐改「按卡逐个写池范围」；细节未验证 | — |

**计数：REDTEAM 逐条 38 项：采纳 31、部分采纳 6（R1.2、R1.3、R6.1、R6.5、X3、P10）、驳回 1（R1.4b 改法；其诊断 R1.4a 已采纳）。**

## r2.2 三个必答
### ① 统一验收「部署到 8080 后用户入口回读」：裁定与改写
**裁定：部分采纳。**
- 采纳为「上线验收层」：每组在合入验收（夹具、真 PG skip=0）之外，必须有一条「上线后在用户入口读回」的可执行判据，并写明采样规则、期望值、不通过的含义。
- 不采纳为「合入门槛」：合入、部署、真调属不同红线和不同授权（部署 8080 与真调麦蕊须编排者批）。合入验收仍按 r1。我不碰 8080；读回由编排者或运维执行，只读 GET 或 `BEGIN READ ONLY` 的 SQL。
- 抽样规则（r2 统一）：自选∪持仓全部标的（现 6 只，R-out:61）＋至少 1 只科创板＋1 只北交所＋1 只停牌股＋10 只随机沪深股（数量为建议值，无出处，未验证）。不得把验收写死某个代码（INDEP 对 G5 的意见采纳，r1 验收 4 的 300502.SZ 作废）。
- 读回在「含本组修复的版本」上做：8080 当前是 b0eff0d3，b0eff0d3 本地无此对象，本人用其基点 cde4dc74 比对，**b0eff0d3 本身未验证**（r2.2②）。

各组「上线读回」改写（路径若无出处，写「未验证」，由实施卡补）：

| 组 | 读回入口 | 命令形状（只读） | 期望值 | 失败意味 |
|---|---|---|---|---|
| G1 | 个股页日 K；管理端采集状态；库内计数 | `GET /securities/{采样码}/bars?freq=d&adjust=none`；`GET /admin/ingest/status`（路径见 r1 G1 契约节）；SQL `SELECT count(*) FROM market.daily_bars WHERE trade_date=D AND is_final`（只读） | 连续 2 个开市日：**次日北京 03:00 前**沪深日线行数 ≥ 上市池−停牌（见下 G1 新验收 7）；采样码含科创板、含 D 日；`close_recon` 告警为 0 或有明确「停牌/HALT」说明 | 池尾仍漏（688981 类）；partial 日无人 reopen |
| G2 | 个股页日 K、周 K | `GET /securities/{采样码}/bars?freq=d&adjust=qfq` | 非 BJ 标的有序列、除权日前后连续；BJ 返回空＋缺口说明；前端不再显示「已回落」图例（回落删除条件：G2 读回通过后） | 因子链仍断；或过早删回落变空白图 |
| G3 | 个股页周 K、资金流区块 | `GET …/bars?freq=w&adjust={none,qfq,hfq}`；`GET /securities/{码}/fund-flows` | 周 K 非空且整周停牌不出根；资金流只返回本人授权原件，换账号读为空；无来源时区分「未立项／缺数据」 | 周 K 仍 `no_source` |
| G4 | 日报 gaps 列表（路径未验证）、今日关注 | 读最新一日日报，数 `sentiment`、`capital.f.amount` 键 | 对有 is_final 日线的自选/持仓：情绪与成交额缺口为 0（规则登记后的次一开市日） | bse 仍缺依据；单位核验未做 |
| G5 | 个股页财务/资金流 | `GET /securities/{码}/financials`、`/fund-flows` | 任一有授权标的：财务 ≥1 期、资金流 ≥20 日；回执到期前 N 日有告警（N 由实施卡定，未验证） | 排程没挂或回执缺 |
| G6 | 今日关注、盘后信号卡、策略页 | 读 `/today` 与信号列表（路径未验证）；SQL 数 `strategy_instances` active | 启用后下一批次：池内每只有评估记录（含 wait/insufficient_data）；停用后下一批次无产出 | 启用没生效 |
| G7 | 策略库页 | `GET` 策略库列表（api/v1/strategy_cards.py:189） | 「可见模板数」与「可启用数」分列；可启用卡为现行 v4 | 误启旧版本 |
| G8 | 个股页、终端页 | UI 走查（编排者本机，1280×720） | 正常股默认分时、停牌股默认日 K；终端分时可见；无数据时空态文案区分原因 | 布局/默认周期回退 |
| G9 | 个股页分时、终端 | 自选∪持仓 6 只当日分钟线 | 当日 100% 有 `is_final` 之前的行；一条 503 之后下一轮继续采集 | 单条失败即全天停仍在 |
| G10 | `/market/overview`、日报市场摘要 | `GET /api/v1/market/overview` | b 层：指数序列 ≥45 根，`f.market_regime_idx` 缺口消失；a 层仍按契约保持空直到 F25 参数批准 | 预热不足 |
| G11 | 各页面缺失提示 | 抓取页面占位/gap 文案 | 每个占位带「未立项」或「缺数据」两类之一；清单与 `rg` 结果一致 | 仍是通用「暂无」 |
| G12 | 管理端采集状态 | `GET /admin/ingest/status` | 每份回执有到期日与告警；到期前 N 日出告警；财务回执文件存在 | 到期无声失败 |

**G1 验收 7 改写（r2.5 也引用）**：r1 写「连续 2 个开市日北京 22:45 前沪深日线 ≥ 上市池−停牌」不可达。算术：`BACKFILL_LATEST_START=22:45`（ingest/daily_bars_plan.py:22），12-09 两组共 1000 页用 79 分钟（ROOT-REDTEAM-INDEP-1209.md:38，未独立复核），≈12.7 页/分；从 17:15 到 22:45 是 330 分钟 ≈ 4177–4191 页 < 池 5223（Codex V2d）。窗口外 `advance` 直接返回，次日 00:00 起旧 running 计划可继续（ingest/daily_market_close.py:269-309,329-361；Codex V2c），所以全池无硬停时约次日北京 01:20 完成（22:45→24:00 空等约 75 分钟，之后约 81 分钟；本人推算，速率只有单日一例，未验证稳定）。**新值：「次日北京 03:00 前」**；另加双层口径：①自选∪持仓当日 18:00 前日线齐（走队首，见 G1 第四处）；②全池次日 03:00 前。不推荐提并发：egress 是单出口（ingest/egress.py），并发属未评审改动。

### ② 8080 前端与 main 差 16 个非测试文件
- 基线：b0eff0d3 = cde4dc74＋7821517f（对象在本地缺失，**未验证**）；cde4dc74..e2fc16e4 前端非测试 16 文件，7821517f 不含前端；后端只差 `benchmark_close.py`。
- 16 个文件映射（全是 #870、T-M1207-SSE-NULL 的报价空值合并与新鲜度，加 `Cached*` 类型改名）：

| 文件（前端相对 src/frontend/src/） | 改动性质 | 对应用户八条 |
|---|---|---|
| api/aggregateQuoteSource.ts、api/streamTypes.ts、api/types.ts、api/queries.ts、api/marketQueries.ts、app/streamEvents.ts、lib/quoteIdentity.ts | SSE 报价 null 合并、类型改名、报价身份 | 无直接对应；与第 8 条「688981 显示异常」可能相关（报价 null 如何显示），**未验证** |
| features/terminal/{ChartPanel, SuggestionPanel, TerminalPage, WatchTable}.tsx、terminalQuoteDisplay.ts | 终端报价显示、新鲜度 | 第 7 条（分钟线）的页面不在其中：ChartPanel 的改动不动布局与空态 |
| pages/stock/StockPage.tsx | 仅 `fmtTime` 日期比较 | 无（默认周期、qfq 回落在别处：StockPage.tsx:91、api/marketQueries.ts:266-279 未改） |
| pages/today/{TodayPage, TodayStatus, todayView}.ts(x) | 今日页年龄/新鲜度文案 | 第 4 条「今日关注缺失提示」是后端占位（G11），本改动只动新鲜度，不消除 |

- **答：直接同步 8080 前端，八条症状一条都不会消失（0/8）。**两条最接近的（第 4、8 条）也只是旁支，未验证。
- **要不要提到批 0/1（仅建议，编排者排期）：**不作症状修复，也不是批 1 前置；但上线读回必须在含修复的版本上做，且验收样本里的前端版本应与 main 一致，否则读回结果不能代表 main。建议：**随批 1 的 G8 前端一起发一次**，避免两次重启。若编排者要先对齐版本，也可提前，代价只是多一次部署（部署须编排者批）。

### ③ G2 因子来源：白名单核实与新定案
**核实（Codex V1，本人抽核）：**
1. 白名单只收 `ex_rights∈{fake,tdx_gbbq}`、`daily_bar∈{fake,mairui}`（features/horizon_adjust_factors.py:127-131）；写方写 `mairui_jnfh`、配股价与比例为 0（ingest/adjusted_events.py:66-78）→ **直连必被 `dependency_source` 拒**。表 CHECK 已放行 `mairui_jnfh`（db/tables/market.py:394-415，迁移 0052），版本表 `source` 为文本，加白名单不需新迁移。
2. 更深一层：`produce_adjust_factors` 吃的是已落库的 `horizon_input_versions` 里 `kind=ex_rights`、`kind=daily_bar` 的行（features/horizon_adjust_factors.py:285-314；reports/adjustments.py:100-113 还要求回执与快照哈希），而这类依赖版本**没有生产写方**（本人 rg：该表仅三处写入）。所以 r1「事件写入→produce_adjust_factors」连两处都没接上。
3. 裁定③的 `f` 是麦蕊**前复权行情**，契约映射 qfq→f，基准日等仍待 T003 补测（DU-2.md:28-34；docs/api-contract.md:955-962；Codex V1g）。r1 把它写成了「事件来源」，**这是 r1 的错**。
4. 北交所：本地算法直接缺因子（ingest/gbbq.py:166-170）。纯送转与派息时配股字段置 0 公式仍对，**有配股的事件会算错**（features/pipeline.py:137-140,153-169；Codex V1e）。
5. #830 新增 `register_version_at`、把 `mairui_jnfh` 加进合法来源、`register_jnfh_supply` 内调 `produce_adjust_factors`；#831 新增 `adjusted_raw.py` 调 `record_jnfh_events`，只有 CLI，且改了共享出口 egress.py（G0-draft-table.md:12-13）。**也就是说：本地换算备选路线所缺的写方与白名单，草稿里已有雏形**；#830/#831 与 main 无冲突。

**G2 新定案（与编排者 06:48 裁定③并行，不推翻其步骤）：**
- **G2-0（先做，零真调）**：T003 补测（假 transport）核 f 的字段、单位、复权基准日、`fetched_at` 语义，并单列北交所；同时由后端把 #830/#831 评到「可转正评审」，不关闭。
- **G2-1（裁定③照走）**：1–2 只真调比对（编排者逐次批）。比对通过后，**f 的落点要先裁**：f 是随基准日整段重写的前复权价，而日报冻结链（`reports/adjustments.py`）只认「除权事件＋none 日线」的版本行，f 不能直接喂 `produce_adjust_factors`。我的建议是**f 作为验证基准与个股页 qfq 的读源，因子生产走本地换算路线（#830/#831 转正）**。理由是 PIT 可见时点与冻结证据只在事件链里有（features/horizon_adjust_factors.py:235-259）；「f 全史重写不适合做 PIT 版本」是我的判断，未验证。若编排者仍要 f 直接入因子链，须新增合法来源（如 `mairui_f`）、依赖写方、新的比值转换函数，**规模按 L4 计**，r1 的 L3 不够。
- **G2-2**：必须补的三件：①依赖版本写方（事件行→`ex_rights` 版本，日线行→`daily_bar` 版本，带同许可、快照哈希、回执、可见时点）；②白名单加 `mairui_jnfh` 且限 `per_licence`（public／跨许可／伪回执拒绝的测试；Codex V1f）；③配股事件显式标缺口，不得按 0 算。
- **G2-3**：挂进维护轮；验收见 r2.2① 与 r1 验收 1–4，验收 5 改三分类。
- **前端回落**：G2 读回通过前不得删 qfq→none 回落（INDEP 采纳）。
- **#830/#831 的回退位置**：裁定③失败（比对不过）时它们就是主路线；裁定③通过时它们仍是生产因子的候选来源。#647 按 G0 判定表与 `adjustments.freeze` 二选一，不变。

## r2.3 G0、G10、漏组与 INDEP-2 并入
### G0：是否仍作根因组
**否。**降为「交付跟踪项」（流程项 F0）：只管「合入≠完成，完成＝上线读回」。已执行动作不改（#686 关闭、#654 关闭、#738/#740→G1、#830/#831→G2、#832→G5、#647→G2）。INDEP 补的 #906/#908/#911 是评审中的正常 PR，不是积压草稿，不进清账表。

### G1（改 4 处，逐条）
- ① **计划 partial 后不续跑**：属实（`_eligible_plan` 只选 running，ingest/daily_market_close.py:269-280；组失败 → 父 partial，:343-350；Codex V2a）。DU-1a 把页级失败隔离后，Q 类/单页失败不再停整组；硬停（503、HALT、熔断）仍转 partial。**不改成自动续跑**（INDEP 改法 ② 采纳一半：DU-1a 实施报告（DU-1209/DU-1a-impl.md:32）A10 明确「未获批重开的 partial 不被选中」，这是有意的安全设计，保留）。补一条运维流程：**每个开市日 09:00 前对 partial 的日线计划跑既有 reopen CLI（须批），并在验收里计数**。
- ② **速度与窗口**：见 r2.2① 新验收 7（次日 03:00，自选∪持仓当日 18:00）。
- ③ **DU-1c 回放前提未证**：见 R1.4a。DU-1c 已实现并默认关（`SECTOR_AUTO_REPLAY_ENABLED=false`，DU-1c-impl.md:7，N=3 未验证）：允许合入，**不得写成 P3 根治**；P3 验收改为「12-10/12-11 的 `sector_fund_flows` 出新行」。
- ④ **缺口排池尾**：属实，688981 在池第 4634 位；cursor 12-08 为 500、12-09 为 1000（INDEP-2）；游标按实际切片前移、最多 500、每次 `advance` 只排一组（daily_market_close.py:329-361,380-420；ingest/daily_bars_multiday.py:43）。**改法**：自选∪持仓缺格走队首（DU-1b 范围）。INDEP 提的「`close_recon.missing` 直接回灌出箱」**不成立**：复检只写 `pipeline_runs.stats` 与告警（marketdata/close_recon.py:91-143），出箱入口是 `daily_bars_gapfill` 自己的 scan→classify→enqueue（Codex V2f）；所以走 gapfill，不新增回灌路径。
- **688981 游标**：并入 G1，不另立。dropped（L6）：12-08 60 条、12-09 2 条（ingest/daily_bars_consumer.py:343,365）原因未核，取证后判。
- **采纳后的 G1 验收变化**：验收 5 改写（见 R1.4a）；验收 7 改写；加「存量补采」「四计数」「partial 日次日 09:00 前已 reopen 或写明原因」。

### G4（改 2 处）与 G6（补 code_entry 为空）
- G4：①比例表措辞更正（R4.4）；②个股维度缺失按维度归因：技术面→G2，基本面→G5＋股本缺口，情绪/板块→读侧占位（G11）与规则登记时点，市场环境→G10。
- G6：INDEP 提「`code_entry` 为空」**不构成前置**：S-01 是 `rule_template`，盘后取 `version.config.get("spec", version.config)` 交给 `RuleEvaluator`，全仓 `code_entry` 只用于内容哈希、晋级复制（workers/daily.py:265-312；strategy/reviews.py:46；strategy/promotions.py:257；Codex V5d）。改成验收：「现行 v4 的 `config.spec` 非空且 `kind=rule_template`」。INDEP 另一点「simulating 实例即可产出」**成立**：两处初选只看 `status='active'`，再用 `runnable` 过滤，管理员持有的 simulating 版本可进入（workers/daily.py:60-73；strategy/runtime.py:6-9；Codex V5b/c），所以「simulating→published 恒拒」不阻断 S-01，只阻断 H-01。另加 G6 依赖：S-01 对未持仓标的需 `f.list_days`（≥18:00）与 `f.market_regime_idx`（G10b），否则信号卡变成 `insufficient_data/wait`（R6.2）。

### G8 与 G9 重判（P18、P19）
- G8 缩范围：默认周期、终端布局、无数据空态文案区分原因（INDEP-2 页面侧）、周 K 无回落提示；**不再承担「分钟线看不到」的主因**。
- **G8 归错，改判属实**：分钟线主因在采集（见 D1）：串行、日线让行、一条 503 令 `_spent` 返回 cap 使全天停（personal_minute_close.py:230-276）。cap 5222 不是瓶颈。
- **G9 定案**：①必做（批 2）：区分「额度用尽」与「可重试失败」，改为失败计数达阈值才停（阈值无出处，后端按供应商限频定，**未验证**；不得无限重试，防 103）。②口径：自选∪持仓 100% 覆盖是必须项（personal cap 6 已是这个设计，到期问题归 G12）；全市场分钟线是尽力而为，不进验收，产品取舍交编排者。③耦合：G1 把日线拖到次日约 01:20，G9 的 `daily_due` 让行会让全市场分钟线几乎没有窗口（推断，未验证）。
- P18＝自选股分钟线看不到→G8（页面）＋G12（到期）；P19＝全市场覆盖缩水→G9。

### G10（吞并 X3，三层）
- a 层：F25/G-02 参数未批准（aggregates/market_overview.py:794,796,872,933）。按契约保持空，策略研究员出参数卡，**启用须用户本人批**。
- b 层：日报侧 `reports/index_regime.py` 要 45 根预热，指数版本表只有 3 个交易日（INDEP；L7）。**这一层不需要参数批准，可立即补指数历史**（来源与许可：库里有 1 条可用许可，data-chain probe:35,40；指数代码分支存在，12-09 当时是否触发未验证；Codex V9）。**G10 因此入批 2（b 层）**，不再「不排批次」。
- c 层：`/today` 的 market 硬编码 UNAVAILABLE，plan_triggers 硬编码空（aggregates/service.py:527,549-551,561）→ 并 G11。
- §4.3 中「指数概览读侧许可为 None」一行作废，改「库内 1 条可用许可；12-09 当时原因未验证」。

### 新组 G11、G12
- **G11 读侧占位清单**（X1）：`rg` 出全部固定空/固定缺口点，逐条标「本轮接／未立项」；页面提示区分两类；纳入 G3 的公告/因子、profile 空字段、dimensions.py:323-326 四键、`/today` 硬编码、reports/service.py:533。契约：不改字段。验收见 r2.2①。负责：后端读侧＋前端文案；Cx L2。依赖：无。**批 2**。对八条影响：第 3、4、6 条（盘后日报没内容、今日关注缺失、各页面缺失提示）。
- **G12 授权/回执生命周期**（X2）：盘点所有回执到期日与额度；到期前告警；续签/补回执申请（回执属授权，续签须编排者审，用户钱款/对外属红线另议）；**财务回执文件不存在**（probe:6-29）要补。G5 定案变更：**补排程必须同时补回执**，并写进 G5 验收。对八条影响：第 7 条（自选分钟线，12-15 起再断）、第 3、6 条（财务/资金流）。**批 0（盘点＋告警）**。

### L1–L7
| 项 | 裁定 | 归属 |
|---|---|---|
| L1 分钟线覆盖 | 成立，主因采集 | G9 |
| L2 市场环境两层 | 成立 | G10 a/b/c |
| L3 快照兜底 | 方向成立、做法按 REDTEAM：候选行、独立 source、is_final=false、停牌另判、先做 #898 比对 | 登记为选项，不排批 |
| L4 快照断档（12-01、12-05、12-07 无批） | 原因未验证；仅在 L3 立项时处理 | 同上 |
| L5 分钟线 is_final 全 false | 页面只影响尾段虚线；写入方未验证 | 登记，不排批 |
| L6 发送前 dropped | 逐条原因待只读取证 | G1 验收计数 |
| L7 指数历史仅 3 天 | 成立 | G10b |

### 三条后端输入并入（每条写改哪组哪句）
1. **财务回执不存在**：G5「根治点」第一句改为「挂进维护轮**并补回执**」；G5 验收加「回执存在且有到期告警」；r1 P14「没开」改称「未挂排程＋回执缺」。
2. **指数许可 1 条可用**：本节 G10b 与 §4.3 指数行更正（上）；G3「指数概览读侧许可为 None」漏项行作废。
3. **三总闸已打开**（DAILY_BARS_SOURCE=mairui、REALTIME_QUOTES_SOURCE=mairui、MAIRUI_MODE=live；probe:2-4；默认 off/off/replay，deploy/compose/docker-compose.yml:235-238；config.py:523-527、ingest/mode.py:11-17；Codex V10「部分」，生产实际取值只来自探针）：r1 并未断言这三个关着，只有标签「没开」（ROOT.md:8，P6、P9、P11、P12、P14、P15）。更正：P6/P9「没开」改「未启用（须人批）」，P11/P12 改「未登记」，P14/P15 改「未挂排程」；不改组号。G1 的「没自愈」原因落在采集逻辑，不在开关。

### STRAT 十条并入
| STRAT | 改哪组哪句 |
|---|---|
| 1 库内三模板 draft；H-01 v2 system_only、S-01 v1/W-01 v2 user | G7「首批只推进 S-01」后加「库内 S-01 是 v1（draft），现行 v4；导入前版本对账」；G6 把 H-01 单列系统挂载；DU-3 前置条件 1：版本对账 |
| 2 两条 approved（H-01 v2、S-01 v1）均 G1–G5 pass、G6 warn、G7 pass | 见 r2.5-S1；DU-3 前置条件 2：v4 须重跑 G1–G7；warn 是否已确认、哈希匹配未验证 |
| 3 W-01 v2 pending，G2 fail | G7 供给：W-01 不入首批；F21 是否仍为原因未验证 |
| 4 限价规则实为 3 段 | 与 r1 G4 一致，无需改；`strategy.md:98` 的「0 条」已过时（STRAT 已确认），r1 已按 3 段写 |
| 5 实例 0；有账户用户 1；自选 6 | G6 验收 6 改写（R6.3） |
| 6 S5 事件与实例 0 → 只能说未见成功迁移 | DU-3 前置条件 3：v1 作废裁定是否撤销（未验证）须先查清 |
| 7–9 REDTEAM 内数据更正 | 已并 D2（5580／5581），无组变化 |
| 10 总判不变 | 无变化 |

**DU-3 前置条件（汇总）**：①现行 v4 导入且与仓库摘要一致；②v4 重跑 G1–G7，warn 逐项列出；③S-01 v1 作废裁定的效力确认；④盘后策略输入时点补到 ≥18:00（R6.2）；⑤G10b 指数预热；⑥启用动作由用户本人批。

## r2.4 更新后的摘要与批次
**摘要：问题 20 条（P1–P20，P15 拆 a/b）／根因组 12 组（G1–G12）＋流程项 F0；最该先修：G1（含存量补采与自选队首）＋G12（12-15 到期在即）；紧接 G2-0。**

| 组 | r1/复核 | r2 | 批次 |
|---|---|---|---|
| F0（原 G0） | 根因组 | 流程项 | 已执行 |
| G1 | 批 1 | 改写（4 处） | 批 1 |
| G2 | 批 2 | 重写（G2-0 先行） | G2-0 批 1，其余批 2 |
| G3 | 批 3 | 改（hfq、未立项提示） | 批 3（none 周 K 可提前） |
| G4 | 批 2 | 改 2 处 | 批 2 |
| G5 | 批 2 | 补回执、利润表分路 | 批 2（依赖 G12） |
| G6 | 批 3 | 补输入时点、依赖 G10b | 批 3 末 |
| G7 | 批 4 | 版本对账 | 批 4 |
| G8 | 批 1 | 缩范围 | 批 1（含前端同步） |
| G9 | 批 3 | 重定因，① 必做 | ① 批 2，② 批 3 |
| G10 | 不排批 | 三层，b 层入批 | b 批 2，a 待参数批准 |
| G11 | — | 新 | 批 2 |
| G12 | — | 新 | **批 0** |

**批 0**：G12 盘点告警与财务回执申请；只读取证（vendor_updated_at 分布、dropped 逐条原因、688981 dedup_key 拆日期）。批 1：G1、G2-0、G8＋前端同步一次部署。批 2：G2、G4、G5、G9①、G10b、G11。批 3：G3、G6、G9②。批 4：G7 → **用户本人批准启用**。
**变更计数：分组改 12 处（退 1：G0；新 2：G11、G12；内容改写 10：G1–G10）；批次改 6 处（新增批 0；G9 前移至批 2；G10b 入批 2；G11、G12 入批；G6 后移到 G10b 之后；G2-0 提前到批 1）。**

## r2.5 两份反证分歧裁定（REDTEAM＝R，ROOT-REDTEAM-INDEP＝I）
| 组 | R | I | 采纳 | 理由与证据 |
|---|---|---|---|---|
| G0 | 推翻 | 成立、补 3 个 PR | **R**；I 的 3 个 PR 不入清账 | R0；#906/#908/#911 是评审中的 PR（board）；I 未读验收口径 |
| G2 | 链断、需先定来源 | 成立、补前端回落契约 | **R 为主，并采纳 I 的回落契约** | 白名单与无依赖写方（r2.2③）；删回落须晚于 G2 读回 |
| G3 | 未立项提示、hfq | none 周 K 必做 | **两者并采** | bars_read.py:108-117,149-190 |
| G5 | 利润表单次授权、只投净利润 | 成立、验收不写死标的 | **R；并采纳 I 去标的** | income_statement_raw.py:221-239；owned_financial_versions.py:253-270 |
| G7 | v1 vs v4；列表含草稿 | 成立，残留 | **R；并采纳 I 残留表述** | Codex V6；策略库约 1 张可启用 |
| G6 | 盘中 return、18:00 输入、H-01 需 published | `code_entry` 为空为前置；simulating 实例可产信号 | **R 为主；I 的 code_entry 前置驳回，simulating 可产信号采纳** | workers/daily.py:265-312（Codex V5d/b） |
| G1 | P2 存量、HALT、回放前提 | partial 不续跑、速度、池尾；改法：close_recon 回灌、放宽 partial | **两者并采；I 的两项改法不采** | `close_recon` 无回灌路径（V2f）；partial 不自动续跑是 DU-1a A10 的设计（保留，改成运维 reopen） |
| G8 | 自选归页面，全市场归采集 | 主因采集 | **并采，以 INDEP-2 为准** | personal done 6（out:186）；覆盖缩水（out:168-171） |
| 快照 | 做法需改 | 方向成立 | **R 的做法** | 无 OHLC 专列、无 is_final、停牌未验证 |
| S1（approved 记录） | 沿用会启用错版本 | — | **R**；STRAT 第 2 条数据一并入 | 两条 approved 指向 S-01 v1 与 H-01 v2，S-01 v1 的 G7 审核已作废（DU-3-enable-request.md:17-25）；H-01 为 system_only 且需 published，不可经用户实例入口 |

## 进度（r2）
- 10:08 MST r2 写入 ROOT.md：r2.0–r2.5；Codex L3 ro（ROOT1209C-ARCH-0955）V1–V10：V1a/b/d/e/g、V2a/c/d、V3、V4、V5、V6、V7、V8 成立；V1c、V1f、V2b/e、V9、V10 为「部分／可能无」，本人抽核 V1c（rg `horizon_input_versions` 仅 3 处写入）、V2、V5 原码后采用，其余在正文标未验证。
- 10:06 MST r2 收工：删 worktree runtime/root1209c/wt。
