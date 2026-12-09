# ROOT-1209 「每天能用」问题→根因总表（架构师·组长，定案稿）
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

## 4. 未验证与待补证
- 后端 `data-chain.md`、前端 `page-map.md` 正式稿未交（交时本人只看到 data-chain 进度节、strategy-codex.md 草稿）；交齐后按其逐数据域结论复核 G1–G5 归类，有出入在本节追加。
- scalars 上游生产者：可能无，待后端在 data-chain 里给出处（G6④）。
- system_only 系统挂载入口的运行调用方：可能无（service.py:134-147）。
- 688981 页面具体异常：待 UI-WALK 在 8080 截图（编排者本机）。
- 12-08 的 HTTP 503 是否属全市场组：未验证（`DAILY-USABLE-1209.md` §0.1）。
- boliu 是唯一 admin：推断（R9 只出计数）。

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
