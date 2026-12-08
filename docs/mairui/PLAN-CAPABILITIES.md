# 麦蕊套餐能力全清单

M1208-MR-01 · 2026-12-08。用户给定套餐为**钻石版 + Quant Pro 增强包（含麦蕊因子包）**，有效期至 **2027-09-11**。1201 报告记载**钻石版至 2029-09-11、Quant Pro 至 2027-09-11**。两种记录并列，**未验证 NV-01**。逐项可用性以下列公开权益和用户给定组合有效为前提。出处为任务单 `/workspace/team/tasks/M1208-MR-01.md` 的 10:34 追加及 `/workspace/team/reports/MAIRUI-API-FULL-AUDIT-1201.md` §2。

| 权益 | 官网原文 |
|---|---|
| 钻石版 | 「每日请求：不限」「总请求量：不限」「使用期限：3年」「超过使用期限后限制每日请求20000次」。[证书获取·钻石版卡片及配额对比表](https://www.mairuiapi.com/getlicence) |
| 增强包 | 「核心交付物为 1 分钟 K 线（最新/历史 Pro 版）及全市场实时交易等专属接口；麦蕊因子包为随包赠品，不单独计费（与独立售卖的麦蕊因子包因子权益完全相同）。」完整历史分钟线另有逐码、按年可选的专属接口。[增强包权益](https://www.mairuiapi.com/packs) |
| 基础证到期 | 「基础证过期后，只要增强包仍有效，Pro / 因子类接口仍可调用。」[常见问题](https://www.mairuiapi.com/faq) |
| 同证多机 | 「同一证书在 60 秒滑动窗口内最多允许 2 个不同来源 IP 发起请求；超出将返回 429（错误码 103）。」项目仍使用唯一运维出口。[证书使用提示](https://www.mairuiapi.com/getlicence)；`docs/threat-model.md`「硬红线」。 |

## 当日正式日线的边界

**八页共 246 个接口，没有“指定交易日，一次返回全市场股票正式历史日线 OHLCV”的接口。** 沪深股票全市场实时报价只有券商源 api-245 和网络源 api-264，均取请求时的最新截面。指定交易日的股池只给符合条件的成员；同日全市场历史无法由今日快照重建。[沪深历史日线](https://www.mairuiapi.com/hsdata#api-247) · [券商全市场](https://www.mairuiapi.com/hsdata#api-245) · [网络全市场](https://www.mairuiapi.com/hsdata#api-264) · [按日涨停池](https://www.mairuiapi.com/hsdata#api-14)

| 复核页面 | 可以取得的跨码数据及历史边界 |
|---|---|
| 沪深 A 股 | 历史交易须股票代码、周期和除权方式。api-350、353 虽有日期仍需代码；api-248 是 GET 多码报价。 [历史资金流单日](https://www.mairuiapi.com/hsdata#api-353) · [多股报价](https://www.mairuiapi.com/hsdata#api-248) |
| 沪深指数 | 指数名单整表；历史线按指数。 [指数历史](https://www.mairuiapi.com/hszsdata#api-254) |
| 沪深数据中心 | 排行、资金流与财务专题返回截面；财报年季指报告期。 [业绩报表](https://www.mairuiapi.com/hanalyse#api-105) |
| 京市 A 股 | 名单整表，日线按京市代码查。 [京市历史](https://www.mairuiapi.com/bjdata#api-297) |
| 科创行情 | 仅名单、单股实时报价与五档。 [科创实时](https://www.mairuiapi.com/kcdata#api-286) |
| 基金行情档案 | 基金列表可一次取；基金 K 线按基金。 [基金历史 K 线](https://www.mairuiapi.com/jjhqdata#api-179) |
| 基金数据中心 | 各类基金排名、分红、规模和机构统计。 [基金重仓股](https://www.mairuiapi.com/jjdata#api-222) |
| 量化因子 | `/factor/batch` 用 POST 按指定日或最新日取 ≤50 股 × ≤20 因子，每请求计 10 次。响应为因子值；筛选是另一个分页 POST。 [批量因子](https://www.mairuiapi.com/factordata#api-330) · [筛选](https://www.mairuiapi.com/factordata#api-335) |

## 如何读表

- 公开原文为 `/workspace/team/runtime/mr01-docs/` 下 2026-12-08 10:35–10:45 MST 的八份 HTML。策略研究员交付的 `/workspace/team/reports/M1208-MR-01-STRAT-endpoint-granularity.md` §汇总、重点核实及全表用于交叉核对，特别复核带日期的 8 个路径和仅在参数页列 st/et 的 api-292 至 295。按接口块标题、API 地址显示文字、说明、参数、更新和频率复核，与同目录 `apis.json` 按页面及编号对齐。路径省略主机和「您的licence」段，方言参数保留原意。每行链接同时是该行粒度、更新、限额与档位的出处。
- **已接**为固定版本 `origin/main@5092b115` 的应用有该业务的真实请求路径，含限范围手工 CLI。**部分**为存在消费/实现、但生产下载或完整交付受限。**仅探针**只在探针采样，**未接**连该类调用也未找到。二者均无生产调用。表内 `app/`、`probes/` 相对 `src/backend/`。按固定版本检查应用路由、正式出口及动态路径，对照同目录 `code-usage.txt`、`AUDIT-1208.md` §二的 U-01 至 U-121；仅有限流规则、读模型或说明文字不计已接。状态描述代码能力；当日实发量见 NV-12。
- 优先级和日调用列为本单设计判断。P0 为每日行情完整性所需，P1 为有具体消费方、值得接入或保留，P2 为有条件的复盘补充，默认 0 次，不接为本版无消费需求。依据为任务单主线及 1201 报告 §3–4，按当前版本重判。M 为同一许可在批准范围内的目标证券数，F 为请求的不同因子数；“各”按该行端点计。正常交易日估算不含失败重试，额度单位与 HTTP 分列。
- ¹ 常规档原文「1分钟300次 | 包月版、体验版1分钟1千次| 包年版1分钟3千次 | 钻石版1分钟6千次」。页面有不同频率的按行列出。「全市场一次」限相应品类、专题或报告期的全截面；「列表一次」的节点、年度、分页等限制在括号中。日期列的“无”指不能指定日期；相对窗口与指定交易日分列。[常规档示例](https://www.mairuiapi.com/hsdata#api-1)

**接口主机按地址登记。** 常规地址使用 `api.mairuiapi.com`。完整历史分钟线 api-347（沪深股票）、api-348（沪深指数）、api-349（京市股票）使用 `pro.mairuiapi.com`。官网说明请求常规域名同路径时「网关将 302 跳转至 Pro 域名」。出口直接使用登记主机，跨主机 302 不自动跟随。api-291 的 API 地址为企业专属子域名，页面另列 `v6.mairuiapi.com`；该企业接口不在本证套餐内。[api-347](https://www.mairuiapi.com/hsdata#api-347) · [api-348](https://www.mairuiapi.com/hszsdata#api-348) · [api-349](https://www.mairuiapi.com/bjdata#api-349) · [api-291](https://www.mairuiapi.com/hsdata#api-291)

## 汇总

接口粒度有官网锚点出处 **246/246**。按 API 编号去重，P0 12 项、P1 28 项，合计 40 项；其中仅探针或未接的 23 项建议新增生产接入。

| 页面 | 总数 | 已接 | 部分 | 仅探针 | 未接 | P0 | P1 | 建议接入 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| hsdata | 70 | 8 | 2 | 42 | 18 | 5 | 18 | 13 |
| hszsdata | 16 | 2 | 0 | 3 | 11 | 2 | 1 | 1 |
| hanalyse | 77 | 2 | 0 | 13 | 62 | 2 | 5 | 5 |
| bjdata | 28 | 0 | 2 | 0 | 26 | 2 | 0 | 0 |
| kcdata | 3 | 0 | 1 | 0 | 2 | 1 | 0 | 0 |
| jjhqdata | 17 | 0 | 0 | 0 | 17 | 0 | 1 | 1 |
| jjdata | 15 | 0 | 0 | 0 | 15 | 0 | 0 | 0 |
| factordata | 20 | 0 | 0 | 20 | 0 | 0 | 3 | 3 |
| 合计 | 246 | 12 | 5 | 78 | 151 | 12 | 28 | 23 |

建议接入的 23 项中仅探针 20、未接 3；另有部分接入 5 项需完善，共 28 项尚未完整接入。

公开权益覆盖 242 项，企业专属 1 项，本证内测准入待核 3 项。两份文档共用以下编号，**共 14 项，其中 NV-11 已裁定（2026-12-08，编排者），尚有 13 项未验证**；每个编号按问题计一次。

| 编号 | 未验证事项 | 核查依据与关闭条件 |
|---|---|---|
| NV-01 | 本证到期、各端点可达性、三项内测准入及首次收盘资格 | 核对开头所列两种到期记录和许可授权；初次收盘槽按近 30 日同证成功回执核验。内测见 [api-314](https://www.mairuiapi.com/hanalyse#api-314)。 |
| NV-02 | 两个全市场报价共用频率 | 端点写每分钟 1 次，增强包写约 3 次；核清前共享 60 秒间隔。首轮卡内 api-245 ≤1 次，已发（含 HTTP 失败、超时）或未决即封槽；仅确证零 HTTP 的本地拒绝可在 17:15–17:30 原窗重新争槽。见设计 §2–3。[券商源](https://www.mairuiapi.com/hsdata#api-245) · [网络源](https://www.mairuiapi.com/hsdata#api-264) · [增强包](https://www.mairuiapi.com/packs) |
| NV-03 | 本证实际限额 | 1201 §5 将专属服务器不限频归于钻石；官网列在企业档。常规钻石每分钟 6 千、可转债 3 千；取端点、许可、卡与总账最低值。[权益](https://www.mairuiapi.com/getlicence) · [常规](https://www.mairuiapi.com/hsdata#api-1) · [内测](https://www.mairuiapi.com/hanalyse#api-314) |
| NV-04 | 可用因子字段和元数据计费权重 | 因子页列 85 个、上线 82 个、20 个接口；增强包列 77/19，旧日志列 68/19，FAQ 的空值口径也不同。按版本核字典；两个元数据端点仓内先各预留 1 次（`app/ingest/egress_limiter.py:52`）。[元数据](https://www.mairuiapi.com/factordata#api-317) · [增强包](https://www.mairuiapi.com/packs) · [FAQ](https://www.mairuiapi.com/faq) · [更新日志](https://www.mairuiapi.com/updatelog) |
| NV-05 | 因子历史深度 | 增强包称自上市日起，仓内旧实测起点较晚。核可见起点，保留断档。[增强包](https://www.mairuiapi.com/packs)；`docs/mairui-fit-matrix.md:33`。 |
| NV-06 | 区间资金流刷新频率 | 端点与 1201 §5 的 30/15 分钟说法有出入，确认前按较慢值预算。[api-273](https://www.mairuiapi.com/hsdata#api-273) |
| NV-07 | 目标日 A 股覆盖、代码唯一性及跨品种范围 | 主数据逐层核对；科创分层，北交所、ETF、B 股另计。[全市场](https://www.mairuiapi.com/hsdata#api-245) · [多股](https://www.mairuiapi.com/hsdata#api-248) |
| NV-08 | 快照终值、单位、金额百元取整及实际字段 | 官网未注单位；api-245 返回示例使用 api-264 的 fm/hs/lb/lt/sz 等字段，与自身字段表不符。核同日原始回执与正式日线，见设计 §2–3。[api-245](https://www.mairuiapi.com/hsdata#api-245) · [api-264](https://www.mairuiapi.com/hsdata#api-264) |
| NV-09 | 停牌及零量行的可判性 | 编排者裁定首轮仅描述停牌、待核、零量，留上市分母，不阻断字段一致率，不作通过门槛。以同日可见 api-247 的 sf=1 且无正成交冲突判全天停牌；待核未解不得晋级。已有 api-249 的 is 仅作旁证，不另调。首轮不调 api-71；首轮比对之后再议是否升 P0 及验证调用，需另批。见设计 §3。[历史日线](https://www.mairuiapi.com/hsdata#api-247) |
| NV-10 | 历史区间边界、截断、当日分钟清键、Pro 的 pc/sf 语义及盘后时段 | 科创板、创业板盘后固定价格交易 15:05–15:30 的交易所规则原文未取得，阻塞阶段 2 切换，不阻塞首轮。影子期逐码核 v、cje。另对回执逐日、逐格核对 st=et、et 包含性、页长与字段。策略粒度表「重点核实」。[日线](https://www.mairuiapi.com/hsdata#api-247) · [当日分钟](https://www.mairuiapi.com/hsdata#api-367) · [Pro 分钟](https://www.mairuiapi.com/hsdata#api-337) |
| NV-11 | 金额精度 | **已裁定（2026-12-08，编排者）：** 成交额取快照 cje，精度百元（`amount_precision=hundred_yuan`），不为补精度再逐只取数；以后哪条策略确实需要精确成交额再议。契约、迁移与读口验收另行执行。见设计 §2、§4。 |
| NV-12 | 异常补采 X 的上限校准 | X_max=300，未验证（架构设定）。校准前仅作占位上界，不作通过门槛。影子期每日记录待核＋时点不合格＋新股首日＋复牌按码去重只数，并用 SELECT 统计同证当日库内 is_suspended 和零量行数。取前 10 个交易日去重只数的 P95 和最大值，按 max(P95 × 1.5, 观测最大值) 向上取整到 50 的倍数，经编排者裁定写入执行卡。改前出处见 ai.3《MR-CALL-COUNT-1208》§二、四、五、八及设计 §5。 |
| NV-13 | 仓外入口退役、个人报价交集与时效 | 运维核实旧调度已停；按同证、同字段、时效统计可复用池。早取观察回执不得用于收盘比对。见盘点 §三、§五和设计 §4–5。 |
| NV-14 | 京市完整量价准入 | 按威胁模型及 PR #182 待合入契约独立验收，见设计 §3。 |

## 沪深 A 股（hsdata，70 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 股票列表 | [股票列表（api-1）](https://www.mairuiapi.com/hsdata#api-1) | `/hslt/list` | 列表一次 | 无 | 每日06:20 | 常规档¹ | 标准 | 可用 | 部分 · 三名单交付需三发，现授权一发，调度零发。app/ingest/daily_lists.py:296、app/master/daily_delivery.py:38 | 主数据界定日线分母并消除裸码歧义，须解开三份名单的预算矛盾。 | P0 | 现槽 0；获批后各 0–1 |
| 股票列表 | [新股日历（api-2）](https://www.mairuiapi.com/hsdata#api-2) | `/hslt/new` | 列表一次 | 无 | 每日06:20 | 常规档¹ | 标准 | 可用 | 未接 | 新股日历可筛新上市标的；上市日已有主数据时价值有限。 | P2 | 0 |
| 股票列表 | [概念指数列表（券商数据）（api-288）](https://www.mairuiapi.com/hsdata#api-288) | `/hslt/sectorslist` | 列表一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p07_sector_index.py:10 | 指数/概念归属可解释组合暴露；先统一成分与板块版本。 | P2 | 0 |
| 股票列表 | [一级市场板块列表（券商数据）（api-289）](https://www.mairuiapi.com/hsdata#api-289) | `/hslt/primarylist` | 列表一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p07_sector_index.py:11 | 行业归属是市场概览和持仓集中度的分组依据，目录按变更刷新。 | P1 | 各 0–1 |
| 股票列表 | [板块明细列表（券商数据）（api-290）](https://www.mairuiapi.com/hsdata#api-290) | `/hslt/sectors/一级市场板块名称` | 每个一级市场板块一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 未接 | 按一级市场板块获取成分可倒排到个股，避免逐股重建行业归属。 | P1 | 普通日 0；变更 1 个板块为 1，K 个为 K |
| 股票列表 | [交易日历（api-342）](https://www.mairuiapi.com/hsdata#api-342) | `/tcalendar/list/年份` | 列表一次（每年） | 年份 | 每交易日全量覆盖更新（历史年至节假日数据覆盖年） | 1分钟300次 ｜ 包月版、体验版1分钟1千次 ｜ 包年版1分钟3千次 ｜ 钻石版1分钟6千次 | 标准 | 可用 | 已接 · 许可验证实际请求；日历入库库函数另计。app/ingest/verify_licence.py:188、app/ingest/trading_calendar.py:311 | 交易日决定调度和缺口分母，同一年份只取一次。 | P0 | 日历 0–2；许可验证另计 |
| 指数、行业、概念 | [指数、行业、概念树（api-4）](https://www.mairuiapi.com/hsdata#api-4) | `/hszg/list` | 列表一次 | 无 | 每周六03:05 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p07_sector_index.py:7 | 行业归属是市场概览和持仓集中度的分组依据，目录按变更刷新。 | P1 | 各 0–1 |
| 指数、行业、概念 | [根据指数、行业、概念找相关股票（api-5）](https://www.mairuiapi.com/hsdata#api-5) | `/hszg/gg/指数、行业、概念代码` | 列表一次（每节点） | 无 | 每周六11:00 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p07_sector_index.py:9 | 按节点获取成分可倒排到个股，避免逐股重建行业归属。 | P1 | 各 0；刷新日每变更节点 1 |
| 指数、行业、概念 | [根据股票找相关指数、行业、概念（api-6）](https://www.mairuiapi.com/hsdata#api-6) | `/hszg/zg/股票代码` | 按只 | 无 | 每周六11:00 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p07_sector_index.py:8 | 行业归属有用；批取节点成分后可本地倒排，省去逐只查。 | P2 | 0 |
| 涨跌股池 | [涨停股池（api-14）](https://www.mairuiapi.com/hsdata#api-14) | `/hslt/ztgc/日期` | 指定股池一次 | 指定交易日 | 交易时间段每10分钟 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:13 | 官网「可获取30天左右的数据」；P1 按交易日留档复盘，不日采且逾窗未补即永久丢失该日股池。 | P1 | 各 1 |
| 涨跌股池 | [跌停股池（api-15）](https://www.mairuiapi.com/hsdata#api-15) | `/hslt/dtgc/日期` | 指定股池一次 | 指定交易日 | 交易时间段每10分钟 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:13 | 官网「可获取30天左右的数据」；P1 按交易日留档复盘，不日采且逾窗未补即永久丢失该日股池。 | P1 | 各 1 |
| 涨跌股池 | [强势股池（api-16）](https://www.mairuiapi.com/hsdata#api-16) | `/hslt/qsgc/日期` | 指定股池一次 | 指定交易日 | 交易时间段每10分钟 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:13 | 官网「可获取30天左右的数据」，不日采且逾窗未补即永久丢失；本期 P1 优先留存涨停、跌停、炸板池。 | P2 | 0 |
| 涨跌股池 | [次新股池（api-17）](https://www.mairuiapi.com/hsdata#api-17) | `/hslt/cxgc/日期` | 指定股池一次 | 指定交易日 | 交易时间段每10分钟 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:13 | 官网「可获取30天左右的数据」，不日采且逾窗未补即永久丢失；本期 P1 优先留存涨停、跌停、炸板池。 | P2 | 0 |
| 涨跌股池 | [炸板股池（api-18）](https://www.mairuiapi.com/hsdata#api-18) | `/hslt/zbgc/日期` | 指定股池一次 | 指定交易日 | 交易时间段每10分钟 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:13 | 官网「可获取30天左右的数据」；P1 按交易日留档复盘，不日采且逾窗未补即永久丢失该日股池。 | P1 | 各 1 |
| 上市公司详情 | [公司简介（api-33）](https://www.mairuiapi.com/hsdata#api-33) | `/hscp/gsjj/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 个股资料或分类可补持仓背景，先复用主数据、成分和专题汇总。 | P2 | 0 |
| 上市公司详情 | [所属指数（api-34）](https://www.mairuiapi.com/hsdata#api-34) | `/hscp/sszs/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 指数/概念归属可解释组合暴露；先统一成分与板块版本。 | P2 | 0 |
| 上市公司详情 | [历届高管成员（api-35）](https://www.mairuiapi.com/hsdata#api-35) | `/hscp/ljgg/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 高管及董监事名单不参与每日行情、复盘或持仓建议。 | 不接 | 0 |
| 上市公司详情 | [历届董事会成员（api-36）](https://www.mairuiapi.com/hsdata#api-36) | `/hscp/ljds/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 高管及董监事名单不参与每日行情、复盘或持仓建议。 | 不接 | 0 |
| 上市公司详情 | [历届监事会成员（api-37）](https://www.mairuiapi.com/hsdata#api-37) | `/hscp/ljjj/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 高管及董监事名单不参与每日行情、复盘或持仓建议。 | 不接 | 0 |
| 上市公司详情 | [近年分红（api-38）](https://www.mairuiapi.com/hsdata#api-38) | `/hscp/jnfh/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 部分 · 仅消费同证分红原始回执。app/ingest/adjusted_jnfh_package.py:188 | 实施分红用于复权核验及持仓复盘，先重放同证事件。 | P1 | 0；获批补包每缺码 1 |
| 上市公司详情 | [近年增发（api-39）](https://www.mairuiapi.com/hsdata#api-39) | `/hscp/jnzf/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 能提示稀释或解禁风险；解禁先取全市场日期窗口表。 | P2 | 0 |
| 上市公司详情 | [解禁限售（api-40）](https://www.mairuiapi.com/hsdata#api-40) | `/hscp/jjxs/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p08_news.py:10 | 能提示稀释或解禁风险；解禁先取全市场日期窗口表。 | P2 | 0 |
| 上市公司详情 | [近一年各季度利润（api-41）](https://www.mairuiapi.com/hsdata#api-41) | `/hscp/jdlr/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 能解释盈利或披露变化；复盘采用可追溯的原表、报告期和公告时间。 | P2 | 0 |
| 上市公司详情 | [近一年各季度现金流（api-42）](https://www.mairuiapi.com/hsdata#api-42) | `/hscp/jdxj/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 能解释盈利或披露变化；复盘采用可追溯的原表、报告期和公告时间。 | P2 | 0 |
| 上市公司详情 | [近年业绩预告（api-43）](https://www.mairuiapi.com/hsdata#api-43) | `/hscp/yjyg/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:12 | 能解释盈利或披露变化；复盘采用可追溯的原表、报告期和公告时间。 | P2 | 0 |
| 上市公司详情 | [财务指标（api-44）](https://www.mairuiapi.com/hsdata#api-44) | `/hscp/cwzb/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:12 | 能解释盈利或披露变化；复盘采用可追溯的原表、报告期和公告时间。 | P2 | 0 |
| 上市公司详情 | [十大股东（api-45）](https://www.mairuiapi.com/hsdata#api-45) | `/hscp/sdgd/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:12 | 可补持仓集中度背景，更新频率低于日线，按披露事件立项。 | P2 | 0 |
| 上市公司详情 | [十大流通股东（api-46）](https://www.mairuiapi.com/hsdata#api-46) | `/hscp/ltgd/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 可补持仓集中度背景，更新频率低于日线，按披露事件立项。 | P2 | 0 |
| 上市公司详情 | [股东变化趋势（api-47）](https://www.mairuiapi.com/hsdata#api-47) | `/hscp/gdbh/股票代码` | 按只 | 无 | 每日03:30 | 常规档¹ | 标准 | 可用 | 未接 | 可补持仓集中度背景，更新频率低于日线，按披露事件立项。 | P2 | 0 |
| 上市公司详情 | [基金持股（api-48）](https://www.mairuiapi.com/hsdata#api-48) | `/hscp/jjcg/股票代码` | 按只 | 无 | 每周六18:00 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:12 | 可补持仓集中度背景，更新频率低于日线，按披露事件立项。 | P2 | 0 |
| 实时交易 | [实时交易数据（网络数据源）（api-54）](https://www.mairuiapi.com/hsdata#api-54) | `/hsrl/ssjy/股票代码` | 按只 | 无 | 交易时间段每1分钟 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p01_realtime.py:19 | 备选行情源，待证明确有覆盖或时效缺口再启用。 | P2 | 0 |
| 实时交易 | [当天逐笔交易（api-56）](https://www.mairuiapi.com/hsdata#api-56) | `/hsrl/zbjy/股票代码` | 按只 | 无 | 交易时段约60分钟更新1次（盘后定稿） | 常规档¹ | 标准 | 可用 | 未接 | 逐笔成交超出当日日线和分钟复盘所需粒度。 | 不接 | 0 |
| 实时交易 | [实时交易数据（券商数据源）（api-243）](https://www.mairuiapi.com/hsdata#api-243) | `/hsstock/real/time/股票代码` | 按只 | 无 | 实时 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p01_realtime.py:10 | 备选行情源，待证明确有覆盖或时效缺口再启用。 | P2 | 0 |
| 实时交易 | [买卖五档盘口（api-244）](https://www.mairuiapi.com/hsdata#api-244) | `/hsstock/real/five/股票代码` | 按只 | 无 | 实时 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p01_realtime.py:15 | 盘口可补个股观察，日线和市场概览无需五档。 | P2 | 0 |
| 实时交易 | [实时交易数据（全部 ｜ 券商数据源）（api-245）](https://www.mairuiapi.com/hsdata#api-245) | `/hsrl/ssjy/all` | 全市场一次（实时） | 无 | 实时 | 1分钟1次 | 包年/钻石或 Quant Pro | 可用 | 已接 · 写报价观察。app/marketdata/realtime_close.py:263 | 阶段 1 投影兜底；阶段 2 验收后仅合格行晋级正式。 | P0 | 盘中约 ≤240，收盘批 0–1（首轮 ≤1 次，不含另批影子期） |
| 实时交易 | [实时交易数据（多股）（api-248）](https://www.mairuiapi.com/hsdata#api-248) | `/hsrl/ssjy_more?stock_codes=股票代码1,股票代码2……股票代码20` | GET 批量 ≤20 股 | 无 | 实时 | 常规档¹ | 标准 | 可用 | 已接 · 个人实时报价。app/marketdata/realtime_collect.py:533 | 个人池需要高于分钟级的新鲜度，20 股共用一次。 | P0 | ≤960×⌈M/20⌉ |
| 实时交易 | [实时交易数据（全部 ｜ 网络数据源）（api-264）](https://www.mairuiapi.com/hsdata#api-264) | `/hsrl/real/all` | 全市场一次（实时） | 无 | 交易时间段每1分钟 | 1分钟1次 | 包年/钻石或 Quant Pro | 可用 | 仅探针 · probes/p01_realtime.py:28 | 备选行情源，待证明确有覆盖或时效缺口再启用。 | P2 | 0 |
| 实时交易 | [资金流向数据（api-273）](https://www.mairuiapi.com/hsdata#api-273) | `/hsstock/history/transaction/{stock_code}?st={起日}&et={止日}` | 按只+区间 | st/et 区间 | 交易时段约每30分钟更新 1 次 | 常规档¹ | 标准 | 可用 | 已接 · 受控区间采证。app/ingest/fund_flow_raw.py:362 | 持仓资金流趋势需同股多日明细，可一次覆盖二十个开市日。 | P1 | 每获批缺包 1 |
| 实时交易 | [历史逐笔交易（api-350）](https://www.mairuiapi.com/hsdata#api-350) | `/hsrl/zbjy/交易日期/股票代码` | 按只（另指定单日） | 指定交易日 | 按交易日盘后归档（自2026-08-13起累积） | 常规档¹ | 标准 | 可用 | 未接 | 逐笔成交超出当日日线和分钟复盘所需粒度。 | 不接 | 0 |
| 实时交易 | [历史资金流向数据（api-353）](https://www.mairuiapi.com/hsdata#api-353) | `/hsstock/history/transaction/{yyyyMMdd}/{stock_code}` | 按只（另指定单日） | 指定交易日 | 盘后按日增量更新（仅单日） | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p03_moneyflow.py:10 | 单日资金明细可查错；已有 api-273 按同股多日覆盖常规需求。 | P2 | 0 |
| 行情数据 | [最新分时交易（api-246）](https://www.mairuiapi.com/hsdata#api-246) | `/hsstock/latest/股票代码.市场/分时级别/除权方式?lt=最新条数` | 按只 | 无 | 实时 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:18 | 最新一段 K 线可作核验，历史区间已覆盖日常补缺。 | P2 | 0 |
| 行情数据 | [历史分时交易（api-247）](https://www.mairuiapi.com/hsdata#api-247) | `/hsstock/history/股票代码.市场/分时级别/除权方式?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:30开始更新，预计17:10完成 | 常规档¹ | 标准 | 可用 | 已接 · 沪深未复权日线。app/ingest/daily_bars.py:120、347 | 正式未复权历史和纠错仍依赖单码区间。 | P0 | 四层切齐后哨兵 20 + 异常 X，超限整层回退；未切层逐只，历史每缺页 1 |
| 行情数据 | [历史涨跌停价格（api-250）](https://www.mairuiapi.com/hsdata#api-250) | `/hsstock/stopprice/history/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:53 | 限价校验影响持仓建议可交易性，缺失时按标的补历史。 | P1 | 0–M |
| 行情数据 | [行情指标（api-263）](https://www.mairuiapi.com/hsdata#api-263) | `/hsstock/indicators/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日下午16:30开始更新，预计20:00完成更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:51 | 可补个股换手和行情指标；仅为指标另扫全市场成本高。 | P2 | 0 |
| 行情数据 | [企业版历史数据【1m级别】（api-291）](https://www.mairuiapi.com/hsdata#api-291) | `/hsstock/vip/股票代码.市场/分时级别/除权方式?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 实时更新 | 常规档¹ | 企业专属 | 不可用 | 未接 | 接口限企业版，现有授权按公开档位排除。 | 不接 | 0 |
| 基础信息 | [股票基础信息（api-249）](https://www.mairuiapi.com/hsdata#api-249) | `/hsstock/instrument/股票代码` | 按只 | 无 | 每日1点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:55 | is ≥1 为停牌天数，−1 为复牌；首轮只用已有旁证（NV-09）。 | P1 | 首轮 0；其他用途按需 0–M |
| 财务报表 | [资产负债表（api-255）](https://www.mairuiapi.com/hsdata#api-255) | `/hsstock/financial/balance/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:8 | 资产负债、现金流与股本用于持仓风险，按披露增量取得原表。 | P1 | 各 0–M |
| 财务报表 | [利润表（api-256）](https://www.mairuiapi.com/hsdata#api-256) | `/hsstock/financial/income/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 已接 · 受控原表采证。app/ingest/income_statement_raw.py:348 | 利润表按披露时点支撑持仓盈利分析，复用已采回执。 | P1 | 每获批缺包 1 |
| 财务报表 | [现金流量表（api-257）](https://www.mairuiapi.com/hsdata#api-257) | `/hsstock/financial/cashflow/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:8 | 资产负债、现金流与股本用于持仓风险，按披露增量取得原表。 | P1 | 各 0–M |
| 财务报表 | [财务主要指标（api-258）](https://www.mairuiapi.com/hsdata#api-258) | `/hsstock/financial/pershareindex/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:8 | 可补财务比率，优先按披露时点从已有原表计算。 | P2 | 0 |
| 财务报表 | [公司股本表（api-259）](https://www.mairuiapi.com/hsdata#api-259) | `/hsstock/financial/capital/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:8 | 资产负债、现金流与股本用于持仓风险，按披露增量取得原表。 | P1 | 各 0–M |
| 财务报表 | [公司十大股东（api-260）](https://www.mairuiapi.com/hsdata#api-260) | `/hsstock/financial/topholder/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:8 | 可补持仓集中度背景，更新频率低于日线，按披露事件立项。 | P2 | 0 |
| 财务报表 | [公司十大流通股东（api-261）](https://www.mairuiapi.com/hsdata#api-261) | `/hsstock/financial/flowholder/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:8 | 可补持仓集中度背景，更新频率低于日线，按披露事件立项。 | P2 | 0 |
| 财务报表 | [公司股东数（api-262）](https://www.mairuiapi.com/hsdata#api-262) | `/hsstock/financial/hm/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:8 | 可补持仓集中度背景，更新频率低于日线，按披露事件立项。 | P2 | 0 |
| 技术指标 | [历史分时MACD（api-265）](https://www.mairuiapi.com/hsdata#api-265) | `/hsstock/history/macd/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:49 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时MA（api-266）](https://www.mairuiapi.com/hsdata#api-266) | `/hsstock/history/ma/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:49 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时BOLL（api-267）](https://www.mairuiapi.com/hsdata#api-267) | `/hsstock/history/boll/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:49 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时KDJ（api-268）](https://www.mairuiapi.com/hsdata#api-268) | `/hsstock/history/kdj/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p02_kline.py:49 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 特色行情 | [涨跌停表现（api-292）](https://www.mairuiapi.com/hsdata#api-292) | `/hsstock/lup/limit/{stock_code}?st={起日}&et={止日}&lt={条数}` | 按只+区间 | st/et 区间 | 交易日盘后更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:17 | 可扩充情绪复盘，优先保留成交和涨跌停池。 | P2 | 0 |
| 特色行情 | [集合竞价表现（api-293）](https://www.mairuiapi.com/hsdata#api-293) | `/hsstock/lup/auction/{stock_code}?st={起日}&et={止日}&lt={条数}` | 按只+区间 | st/et 区间 | 交易日盘后更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:18 | 可扩充情绪复盘，优先保留成交和涨跌停池。 | P2 | 0 |
| 特色行情 | [问董秘数据（api-294）](https://www.mairuiapi.com/hsdata#api-294) | `/hsstock/interactiveqa/{stock_code}?st={起日}&et={止日}&lt={条数}` | 按只+区间 | st/et 区间 | 交易日盘后更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p08_news.py:8 | 互动回复可补持仓事件提醒，风险公告先于问答接入。 | P2 | 0 |
| 特色行情 | [交易所公告数据（api-295）](https://www.mairuiapi.com/hsdata#api-295) | `/hsstock/announcement/{stock_code}?st={起日}&et={止日}&lt={条数}` | 按只+区间 | st/et 区间 | 交易日盘后更新 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p08_news.py:7 | 持仓风险公告有披露时点，按关注范围补新增公告。 | P1 | M |
| Pro专属数据 | [最新分时交易（Pro版）（api-336）](https://www.mairuiapi.com/hsdata#api-336) | `/hsstock/pro/latest/股票代码.市场/1/除权方式?lt=最新条数` | 按只 | 无 | 1 分钟级数据由 Redis 集群提供；盘中增量更新，需已开通「Quant Pro 增强包」 | 需付费 licence + Quant Pro 增强包有效；基础证过期时只要 Pro 未到期仍可调用本接口。限流同证书档位 | Quant Pro 专属 | 可用 | 仅探针 · probes/p02_kline.py:33 | 可补个人盘中一分钟增量；闭市复盘优先每码一次取全天。 | P2 | 0 |
| Pro专属数据 | [历史分时交易（Pro版）（api-337）](https://www.mairuiapi.com/hsdata#api-337) | `/hsstock/pro/history/股票代码.市场/1/除权方式?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 1 分钟级数据由 Redis 集群提供；盘中增量更新，需已开通「Quant Pro 增强包」 | 需付费 licence + Quant Pro 增强包有效；基础证过期时只要 Pro 未到期仍可调用本接口。限流同证书档位 | Quant Pro 专属 | 可用 | 已接 · 历史一分钟。app/ingest/minute_bars_history.py:638 | 分钟复盘须有各分钟 OHLCV，按获批缺页或当日缺码取。 | P1 | 每缺页或缺码 1 |
| Pro专属数据 | [完整历史分时交易（Pro版）（api-347）](https://www.mairuiapi.com/hsdata#api-347) | `/hsstock/history/full/{stock_code}/{period}/{dividend}?year={可选年份}` | 按只（全年或全历史） | 可选 year | 历史完整年份数据按年片提供；本年度数据每月更新 1 次。若需本年度最新分钟线，建议改用常规历史/最新分时接口 | 1分钟60次；仅量化Pro增强包可用 | Quant Pro 专属 | 可用 | 仅探针 · probes/p02_kline.py:43 | 深历史分钟按标的取全年或全历史，日常收盘无需重取。 | P2 | 0 |
| Pro专属数据 | [历史分时MACD（Pro版·1分钟）（api-355）](https://www.mairuiapi.com/hsdata#api-355) | `/hsstock/pro/history/macd/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 仅探针 · probes/p02_kline.py:46 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时MA（Pro版·1分钟）（api-356）](https://www.mairuiapi.com/hsdata#api-356) | `/hsstock/pro/history/ma/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时BOLL（Pro版·1分钟）（api-357）](https://www.mairuiapi.com/hsdata#api-357) | `/hsstock/pro/history/boll/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时KDJ（Pro版·1分钟）（api-358）](https://www.mairuiapi.com/hsdata#api-358) | `/hsstock/pro/history/kdj/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 历史分时交易 | [当日分钟K线增量（api-367）](https://www.mairuiapi.com/hsdata#api-367) | `/hsstock/today/{股票代码}/{分时级别}?lt=最新条数` | 按只 | 无 | 仅返回当日分钟线增量；盘中随分钟滚动覆盖更新，收盘后合并入历史并清理当日键。盘前/非交易日无数据时返回空数组 []。 | 常规档¹ | 标准；1 分钟需 Quant Pro | 可用 | 已接 · 当日分钟。app/ingest/minute_bars_today.py:352 | 分钟复盘须有各分钟 OHLCV，按获批缺页或当日缺码取。 | P1 | 每缺页或缺码 1 |

## 沪深指数（hszsdata，16 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 指数列表 | [沪深主要指数列表接口（api-251）](https://www.mairuiapi.com/hszsdata#api-251) | `/hsindex/list` | 列表一次 | 无 | 每日0点 | 常规档¹ | 标准 | 可用 | 已接 · 基准目录与日线。app/ingest/index_bars.py:43、493 | 基准指数收盘供市场概览及复盘，优先重放目录。 | P0 | 各 0–1（单基准） |
| 实时交易 | [实时交易数据（api-252）](https://www.mairuiapi.com/hszsdata#api-252) | `/hsindex/real/time/指数代码` | 按只 | 无 | 实时 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p07_sector_index.py:15 | 主要指数实时报价补足股票快照的指数缺口。 | P1 | 每个指数每分钟 1；单指数约 240 |
| 行情数据 | [最新分时交易（api-253）](https://www.mairuiapi.com/hszsdata#api-253) | `/hsindex/latest/指数代码.市场/分时级别` | 按只 | 无 | 实时 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p07_sector_index.py:16 | 最新一段 K 线可作核验，历史区间已覆盖日常补缺。 | P2 | 0 |
| 行情数据 | [历史分时交易（api-254）](https://www.mairuiapi.com/hszsdata#api-254) | `/hsindex/history/指数代码.市场/分时级别?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 日线以上数据每日下午15:30开始更新，预计17:10完成更新 | 常规档¹ | 标准 | 可用 | 已接 · 基准目录与日线。app/ingest/index_bars.py:43、493 | 基准指数收盘供市场概览及复盘，优先重放目录。 | P0 | 各 0–1（单基准） |
| 技术指标 | [历史分时MACD（api-269）](https://www.mairuiapi.com/hszsdata#api-269) | `/hsindex/history/macd/指数代码/分时级别?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时MA（api-270）](https://www.mairuiapi.com/hszsdata#api-270) | `/hsindex/history/ma/指数代码/分时级别?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时BOLL（api-271）](https://www.mairuiapi.com/hszsdata#api-271) | `/hsindex/history/boll/指数代码/分时级别?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时KDJ（api-272）](https://www.mairuiapi.com/hszsdata#api-272) | `/hsindex/history/kdj/指数代码/分时级别?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [最新分时交易（Pro版）（api-338）](https://www.mairuiapi.com/hszsdata#api-338) | `/hsindex/pro/latest/指数代码.市场/1?lt=最新条数` | 按只 | 无 | 1 分钟级数据由 Redis 集群提供；盘中增量更新，需已开通「Quant Pro 增强包」 | 需付费 licence + Quant Pro 增强包有效；基础证过期时只要 Pro 未到期仍可调用本接口。限流同证书档位 | Quant Pro 专属 | 可用 | 仅探针 · probes/p07_sector_index.py:18 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |
| Pro专属数据 | [历史分时交易（Pro版）（api-339）](https://www.mairuiapi.com/hszsdata#api-339) | `/hsindex/pro/history/指数代码.市场/1?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 1 分钟级数据由 Redis 集群提供；盘中增量更新，需已开通「Quant Pro 增强包」 | 需付费 licence + Quant Pro 增强包有效；基础证过期时只要 Pro 未到期仍可调用本接口。限流同证书档位 | Quant Pro 专属 | 可用 | 未接 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |
| Pro专属数据 | [完整历史分时交易（Pro版）（api-348）](https://www.mairuiapi.com/hszsdata#api-348) | `/hsindex/history/full/{stock_code}/{period}?year={可选年份}` | 按只（全年或全历史） | 可选 year | 历史完整年份数据按年片提供；本年度数据每月更新 1 次。若需本年度最新分钟线，建议改用常规历史/最新分时接口 | 1分钟60次；仅量化Pro增强包可用 | Quant Pro 专属 | 可用 | 未接 | 深历史分钟按标的取全年或全历史，日常收盘无需重取。 | P2 | 0 |
| Pro专属数据 | [历史分时MACD（Pro版·1分钟）（api-359）](https://www.mairuiapi.com/hszsdata#api-359) | `/hsindex/pro/history/macd/指数代码/1?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时MA（Pro版·1分钟）（api-360）](https://www.mairuiapi.com/hszsdata#api-360) | `/hsindex/pro/history/ma/指数代码/1?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时BOLL（Pro版·1分钟）（api-361）](https://www.mairuiapi.com/hszsdata#api-361) | `/hsindex/pro/history/boll/指数代码/1?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时KDJ（Pro版·1分钟）（api-362）](https://www.mairuiapi.com/hszsdata#api-362) | `/hsindex/pro/history/kdj/指数代码/1?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 历史分时交易 | [当日分钟K线增量（api-368）](https://www.mairuiapi.com/hszsdata#api-368) | `/hsindex/today/{指数代码}/{分时级别}?lt=最新条数` | 按只 | 无 | 仅返回当日分钟线增量；盘中随分钟滚动覆盖更新，收盘后合并入历史并清理当日键。盘前/非交易日无数据时返回空数组 []。 | 常规档¹ | 标准；1 分钟需 Quant Pro | 可用 | 未接 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |

## 沪深数据中心（hanalyse，77 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 投资参考 | [今日交易提示（api-71）](https://www.mairuiapi.com/hanalyse#api-71) | `/hitc/jrts` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p08_news.py:9 | tp（停牌）、cqcx（恢复交易日）按「(股票代码)股票名称：说明」列示。首轮仅作停牌描述性统计，不调本接口；首轮比对之后再议是否升 P0 及验证调用，需另批（NV-09）。 | P1 | 首轮 0 |
| 投资参考 | [融资融券交易总量（api-72）](https://www.mairuiapi.com/hanalyse#api-72) | `/hitc/rzrqzl` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 融资余额变化可解释市场杠杆，数据滞后一交易日，适合复盘。 | P2 | 0 |
| 投资参考 | [融资融券交易明细（api-73）](https://www.mairuiapi.com/hanalyse#api-73) | `/hitc/rzrqmx` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 融资余额变化可解释市场杠杆，数据滞后一交易日，适合复盘。 | P2 | 0 |
| 投资参考 | [大宗交易（api-74）](https://www.mairuiapi.com/hanalyse#api-74) | `/hitc/dzjy` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 大宗成交可提示大额换手，适合事后复盘。 | P2 | 0 |
| 投资参考 | [解禁限售（api-75）](https://www.mairuiapi.com/hanalyse#api-75) | `/hitc/jjxs` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p08_news.py:11 | 一张专题表覆盖当日复盘事件，可按持仓本地匹配。 | P1 | 1（当日专题全表） |
| 投资参考 | [打新收益（api-76）](https://www.mairuiapi.com/hanalyse#api-76) | `/hitc/dxsy` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 打新收益对每日持仓风险解释有限，暂缓。 | P2 | 0 |
| 投资参考 | [历史累计分红（api-77）](https://www.mairuiapi.com/hanalyse#api-77) | `/hitc/lsfh` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 有累计分红概览，计算复权仍需逐项实施事件。 | P2 | 0 |
| 龙虎榜 | [每日详情（api-78）](https://www.mairuiapi.com/hanalyse#api-78) | `/hilh/mrxq` | 全市场一次（该专题范围） | 无 | 每日20:00 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:9 | 一张专题表覆盖当日复盘事件，可按持仓本地匹配。 | P1 | 1（当日专题全表） |
| 龙虎榜 | [个股上榜统计（api-79）](https://www.mairuiapi.com/hanalyse#api-79) | `/hilh/ggsb/近几日` | 列表一次（每窗口） | 相对窗口 5/10/30/60 日 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:10 | 可补龙虎榜席位与近几日统计，日常复盘先取每日详情。 | P2 | 0 |
| 龙虎榜 | [营业部上榜统计（api-80）](https://www.mairuiapi.com/hanalyse#api-80) | `/hilh/yybsb/近几日` | 列表一次（每窗口） | 相对窗口 5/10/30/60 日 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 可补龙虎榜席位与近几日统计，日常复盘先取每日详情。 | P2 | 0 |
| 龙虎榜 | [机构席位追踪（api-81）](https://www.mairuiapi.com/hanalyse#api-81) | `/hilh/jgxw/近几日` | 列表一次（每窗口） | 相对窗口 5/10/30/60 日 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p04_lhb_pool_auction.py:11 | 可补龙虎榜席位与近几日统计，日常复盘先取每日详情。 | P2 | 0 |
| 龙虎榜 | [机构席位成交明细（api-82）](https://www.mairuiapi.com/hanalyse#api-82) | `/hilh/xwmx` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 可补龙虎榜席位与近几日统计，日常复盘先取每日详情。 | P2 | 0 |
| 市场表现 | [阶段最高最低（api-83）](https://www.mairuiapi.com/hanalyse#api-83) | `/himk/jdzgzd` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [盘中创新高个股（api-84）](https://www.mairuiapi.com/hanalyse#api-84) | `/himk/pzxg` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [盘中创新低个股（api-85）](https://www.mairuiapi.com/hanalyse#api-85) | `/himk/pzxd` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [成交骤增个股（api-86）](https://www.mairuiapi.com/hanalyse#api-86) | `/himk/cjzz` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [成交骤减个股（api-87）](https://www.mairuiapi.com/hanalyse#api-87) | `/himk/cjzj` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [连续放量个股（api-88）](https://www.mairuiapi.com/hanalyse#api-88) | `/himk/lxfl` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [连续缩量个股（api-89）](https://www.mairuiapi.com/hanalyse#api-89) | `/himk/lxsl` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [连续上涨个股（api-90）](https://www.mairuiapi.com/hanalyse#api-90) | `/himk/lxsz` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [连续下跌个股（api-91）](https://www.mairuiapi.com/hanalyse#api-91) | `/himk/lxxd` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [周涨跌排名（api-92）](https://www.mairuiapi.com/hanalyse#api-92) | `/himk/zzd` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [月涨跌排名（api-93）](https://www.mairuiapi.com/hanalyse#api-93) | `/himk/yzd` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可解释价格或成交异常；完整行情到库后可按相同窗口本地复算。 | P2 | 0 |
| 市场表现 | [流通市值排行（api-96）](https://www.mairuiapi.com/hanalyse#api-96) | `/himk/ltszph` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 估值或市值排名可作截面参照，多个指标合并时优先批因子。 | P2 | 0 |
| 市场表现 | [市盈率排行（api-97）](https://www.mairuiapi.com/hanalyse#api-97) | `/himk/syl` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 估值或市值排名可作截面参照，多个指标合并时优先批因子。 | P2 | 0 |
| 市场表现 | [市净率排行（api-98）](https://www.mairuiapi.com/hanalyse#api-98) | `/himk/sjl` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 估值或市值排名可作截面参照，多个指标合并时优先批因子。 | P2 | 0 |
| 市场表现 | [ROE排行（api-99）](https://www.mairuiapi.com/hanalyse#api-99) | `/himk/roe` | 全市场一次（该专题范围） | 无 | 每日16:30 | 常规档¹ | 标准 | 可用 | 未接 | 估值或市值排名可作截面参照，多个指标合并时优先批因子。 | P2 | 0 |
| 财务分析 | [盈利能力（api-100）](https://www.mairuiapi.com/hanalyse#api-100) | `/hicw/yl/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 适合市场财务横截面；个股持仓分析仍需原表披露时点。 | P2 | 0 |
| 财务分析 | [运营能力（api-101）](https://www.mairuiapi.com/hanalyse#api-101) | `/hicw/yy/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 适合市场财务横截面；个股持仓分析仍需原表披露时点。 | P2 | 0 |
| 财务分析 | [成长能力（api-102）](https://www.mairuiapi.com/hanalyse#api-102) | `/hicw/cz/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 适合市场财务横截面；个股持仓分析仍需原表披露时点。 | P2 | 0 |
| 财务分析 | [偿债能力（api-103）](https://www.mairuiapi.com/hanalyse#api-103) | `/hicw/cznl/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 适合市场财务横截面；个股持仓分析仍需原表披露时点。 | P2 | 0 |
| 财务分析 | [现金流量（api-104）](https://www.mairuiapi.com/hanalyse#api-104) | `/hicw/xj/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 适合市场财务横截面；个股持仓分析仍需原表披露时点。 | P2 | 0 |
| 财务分析 | [业绩报表（api-105）](https://www.mairuiapi.com/hanalyse#api-105) | `/hicw/yjbb/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:13 | 适合市场财务横截面；个股持仓分析仍需原表披露时点。 | P2 | 0 |
| 财务分析 | [业绩预告（api-106）](https://www.mairuiapi.com/hanalyse#api-106) | `/hicw/yjyg/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:14 | 一张专题表覆盖当日复盘事件，可按持仓本地匹配。 | P1 | 各 1（年季表按一个活跃报告期） |
| 财务分析 | [业绩快报（api-107）](https://www.mairuiapi.com/hanalyse#api-107) | `/hicw/yjkb/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 一张专题表覆盖当日复盘事件，可按持仓本地匹配。 | P1 | 各 1（年季表按一个活跃报告期） |
| 财务分析 | [利润细分（api-108）](https://www.mairuiapi.com/hanalyse#api-108) | `/hicw/lr` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 适合市场财务横截面；个股持仓分析仍需原表披露时点。 | P2 | 0 |
| 机构持股 | [机构持股汇总（api-109）](https://www.mairuiapi.com/hanalyse#api-109) | `/hijg/jgcghz/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每周六14:00 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:15 | 季报持股可补机构暴露，按季获取才有增量价值。 | P2 | 0 |
| 机构持股 | [基金重仓（api-110）](https://www.mairuiapi.com/hanalyse#api-110) | `/hijg/jj/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每周六14:00 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p05_fundamental.py:16 | 季报持股可补机构暴露，按季获取才有增量价值。 | P2 | 0 |
| 机构持股 | [社保重仓（api-111）](https://www.mairuiapi.com/hanalyse#api-111) | `/hijg/sb/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每周六14:00 | 常规档¹ | 标准 | 可用 | 未接 | 季报持股可补机构暴露，按季获取才有增量价值。 | P2 | 0 |
| 机构持股 | [QFII重仓股（api-112）](https://www.mairuiapi.com/hanalyse#api-112) | `/hijg/qf/年度/季度` | 全市场一次（每年季） | 年、季（报告期） | 每周六14:00 | 常规档¹ | 标准 | 可用 | 未接 | 季报持股可补机构暴露，按季获取才有增量价值。 | P2 | 0 |
| 板块资金流向 | [证监会行业（api-113）](https://www.mairuiapi.com/hanalyse#api-113) | `/hibk/zjhhy` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 已接 · 行业、概念各自取截面。app/ingest/sector_close.py:296、app/marketdata/sector_fund_flows.py:34 | 复盘需要行业与概念两种净流向，各取完整截面。 | P0 | 各 0–1 |
| 板块资金流向 | [概念板块（api-114）](https://www.mairuiapi.com/hanalyse#api-114) | `/hibk/gnbk` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 已接 · 行业、概念各自取截面。app/ingest/sector_close.py:296、app/marketdata/sector_fund_flows.py:34 | 复盘需要行业与概念两种净流向，各取完整截面。 | P0 | 各 0–1 |
| 个股资金流向 | [净流入额排名（api-115）](https://www.mairuiapi.com/hanalyse#api-115) | `/higg/jlr` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 净流入截面可做市场排行，历史连续性与个股原始资金流另核。 | P2 | 0 |
| 个股资金流向 | [净流入率排名（api-116）](https://www.mairuiapi.com/hanalyse#api-116) | `/higg/jlrl` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 净流入截面可做市场排行，历史连续性与个股原始资金流另核。 | P2 | 0 |
| 个股资金流向 | [主力净流入额排名（api-117）](https://www.mairuiapi.com/hanalyse#api-117) | `/higg/zljlr` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p03_moneyflow.py:12 | 净流入截面可做市场排行，历史连续性与个股原始资金流另核。 | P2 | 0 |
| 个股资金流向 | [主力净流入率排名（api-118）](https://www.mairuiapi.com/hanalyse#api-118) | `/higg/zljlrl` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 净流入截面可做市场排行，历史连续性与个股原始资金流另核。 | P2 | 0 |
| 个股资金流向 | [散户净流入额排名（api-119）](https://www.mairuiapi.com/hanalyse#api-119) | `/higg/shzlr` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 净流入截面可做市场排行，历史连续性与个股原始资金流另核。 | P2 | 0 |
| 个股资金流向 | [散户净流入率排名（api-120）](https://www.mairuiapi.com/hanalyse#api-120) | `/higg/shjlrl` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 净流入截面可做市场排行，历史连续性与个股原始资金流另核。 | P2 | 0 |
| 资金路线图 | [证监会行业资金路线图（api-121）](https://www.mairuiapi.com/hanalyse#api-121) | `/hizj/zjh` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 阶段资金统计可补趋势复盘；与已收行业、概念及个股原包先核重复。 | P2 | 0 |
| 资金路线图 | [概念板块资金路线图（api-122）](https://www.mairuiapi.com/hanalyse#api-122) | `/hizj/bk` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p03_moneyflow.py:15 | 阶段资金统计可补趋势复盘；与已收行业、概念及个股原包先核重复。 | P2 | 0 |
| 资金路线图 | [个股阶段统计总览（api-123）](https://www.mairuiapi.com/hanalyse#api-123) | `/hizj/ggzl` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 未接 | 阶段资金统计可补趋势复盘；与已收行业、概念及个股原包先核重复。 | P2 | 0 |
| 资金路线图 | [个股阶段统计（api-124）](https://www.mairuiapi.com/hanalyse#api-124) | `/hizj/ggjd/近几日` | 列表一次（每阶段参数） | 相对窗口 3/5/10/20 日 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p03_moneyflow.py:14 | 阶段资金统计可补趋势复盘；与已收行业、概念及个股原包先核重复。 | P2 | 0 |
| 资金路线图 | [主力连续净流入/流出（api-125）](https://www.mairuiapi.com/hanalyse#api-125) | `/hizj/lxlr` | 全市场一次（该专题范围） | 无 | 每日15:40 | 常规档¹ | 标准 | 可用 | 仅探针 · probes/p03_moneyflow.py:13 | 阶段资金统计可补趋势复盘；与已收行业、概念及个股原包先核重复。 | P2 | 0 |
| 南向、北向资金 | [最新资金流向概览（api-126）](https://www.mairuiapi.com/hanalyse#api-126) | `/ht/nbzj/lxgl` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [北向资金历史走势（api-127）](https://www.mairuiapi.com/hanalyse#api-127) | `/ht/nbzj/bxls/{jd}` | 列表一次（每阶段参数） | 相对窗口 1/6/12 月或全部 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [南向资金历史走势（api-128）](https://www.mairuiapi.com/hanalyse#api-128) | `/ht/nbzj/nxls/{jd}` | 列表一次（每阶段参数） | 相对窗口 1/6/12 月或全部 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [北向资金历史总览（api-129）](https://www.mairuiapi.com/hanalyse#api-129) | `/ht/nbzj/bxzl` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [南向资金历史总览（api-130）](https://www.mairuiapi.com/hanalyse#api-130) | `/ht/nbzj/nxzl` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [沪股通成分股行情（api-131）](https://www.mairuiapi.com/hanalyse#api-131) | `/ht/nbzj/hgtc` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [深股通成分股行情（api-132）](https://www.mairuiapi.com/hanalyse#api-132) | `/ht/nbzj/sgtc` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [港股通（沪）成分股行情（api-133）](https://www.mairuiapi.com/hanalyse#api-133) | `/ht/nbzj/ggth` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [港股通（深）成分股行情（api-134）](https://www.mairuiapi.com/hanalyse#api-134) | `/ht/nbzj/ggts` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [AH股比价（api-135）](https://www.mairuiapi.com/hanalyse#api-135) | `/ht/nbzj/ah` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [沪股通十大成交股（api-136）](https://www.mairuiapi.com/hanalyse#api-136) | `/ht/nbzj/hgts` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [深股通十大成交股（api-137）](https://www.mairuiapi.com/hanalyse#api-137) | `/ht/nbzj/sgts` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [港股通（沪）十大成交股（api-138）](https://www.mairuiapi.com/hanalyse#api-138) | `/ht/nbzj/hcjd` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [港股通（深）十大成交股（api-139）](https://www.mairuiapi.com/hanalyse#api-139) | `/ht/nbzj/scjd` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 限互联互通成分、比价或成交排行，无法完整代表 A 股市场。 | P2 | 0 |
| 南向、北向资金 | [北向个股周期排名（api-141）](https://www.mairuiapi.com/hanalyse#api-141) | `/ht/nbzj/bxpm/{zq}` | 最近季末披露截面一次 | 无指定日（保留 zq 路径） | 每季度（季末披露后更新；非每日更新） | 常规档¹ | 标准 | 可用 | 未接 | 北向个股持股已降为季末快照，不能用于每日持仓变动建议。 | P2 | 0 |
| 南向、北向资金 | [沪股通个股周期排名（api-142）](https://www.mairuiapi.com/hanalyse#api-142) | `/ht/nbzj/hgpm/{zq}` | 最近季末披露截面一次 | 无指定日（保留 zq 路径） | 每季度（季末披露后更新；非每日更新） | 常规档¹ | 标准 | 可用 | 未接 | 北向个股持股已降为季末快照，不能用于每日持仓变动建议。 | P2 | 0 |
| 南向、北向资金 | [深股通个股周期排名（api-143）](https://www.mairuiapi.com/hanalyse#api-143) | `/ht/nbzj/sgpm/{zq}` | 最近季末披露截面一次 | 无指定日（保留 zq 路径） | 每季度（季末披露后更新；非每日更新） | 常规档¹ | 标准 | 可用 | 未接 | 北向个股持股已降为季末快照，不能用于每日持仓变动建议。 | P2 | 0 |
| 南向、北向资金 | [沪股通历史数据（api-144）](https://www.mairuiapi.com/hanalyse#api-144) | `/ht/nbzj/hgls` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [深股通历史数据（api-145）](https://www.mairuiapi.com/hanalyse#api-145) | `/ht/nbzj/shls` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [港股通（沪）历史数据（api-146）](https://www.mairuiapi.com/hanalyse#api-146) | `/ht/nbzj/ghls` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 南向、北向资金 | [港股通（深）历史数据（api-147）](https://www.mairuiapi.com/hanalyse#api-147) | `/ht/nbzj/gsls` | 全市场一次（该专题范围） | 无 | 每日20:10 | 常规档¹ | 标准 | 可用 | 未接 | 可作互联互通资金背景，通道总量无法说明个股日线或日频持仓。 | P2 | 0 |
| 可转债(内测) | [可转债一览（api-314）](https://www.mairuiapi.com/hanalyse#api-314) | `/kzz/list` | 列表一次 | 无 | 每个交易日盘后（采集任务调度） | 1分钟300次 ｜ 包月版、包年版1分钟1千次｜ 钻石版1分钟3千次 ｜ 白金版1分钟6千次 | 内测 | 未验证 NV-01 | 未接 | 可转债处于内测，当前 A 股日线和持仓建议用不到该品类。 | 不接 | 0 |
| 可转债(内测) | [可转债比价表（api-315）](https://www.mairuiapi.com/hanalyse#api-315) | `/kzz/comparison` | 全市场一次（该专题范围） | 无 | 每个交易日盘后（采集任务调度） | 1分钟300次 ｜ 包月版、包年版1分钟1千次｜ 钻石版1分钟3千次 ｜ 白金版1分钟6千次 | 内测 | 未验证 NV-01 | 未接 | 可转债处于内测，当前 A 股日线和持仓建议用不到该品类。 | 不接 | 0 |
| 可转债(内测) | [可转债实时行情（api-316）](https://www.mairuiapi.com/hanalyse#api-316) | `/kzz/spot` | 全市场一次（该专题范围） | 无 | 每个交易日盘后（采集任务调度） | 1分钟300次 ｜ 包月版、包年版1分钟1千次｜ 钻石版1分钟3千次 ｜ 白金版1分钟6千次 | 内测 | 未验证 NV-01 | 未接 | 可转债处于内测，当前 A 股日线和持仓建议用不到该品类。 | 不接 | 0 |

## 京市 A 股（bjdata，28 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 股票列表 | [京市股票列表（api-274）](https://www.mairuiapi.com/bjdata#api-274) | `/bj/list/all` | 列表一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 部分 · 三名单交付需三发，现授权一发，调度零发。app/ingest/daily_lists.py:296、app/master/daily_delivery.py:38 | 主数据界定日线分母并消除裸码歧义，须解开三份名单的预算矛盾。 | P0 | 现槽 0；获批后各 0–1 |
| 股票列表 | [京市指数列表（api-277）](https://www.mairuiapi.com/bjdata#api-277) | `/bj/list/index` | 列表一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 未接 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |
| 实时交易 | [股票实时数据（api-275）](https://www.mairuiapi.com/bjdata#api-275) | `/bj/stock/real/time/股票代码` | 按只 | 无 | 盘中实时 | 常规档¹ | 标准 | 可用 | 未接 | 备选行情源，待证明确有覆盖或时效缺口再启用。 | P2 | 0 |
| 实时交易 | [买卖五档盘口（api-276）](https://www.mairuiapi.com/bjdata#api-276) | `/bj/stock/real/five/股票代码` | 按只 | 无 | 盘中实时 | 常规档¹ | 标准 | 可用 | 未接 | 盘口可补个股观察，日线和市场概览无需五档。 | P2 | 0 |
| 实时交易 | [指数实时数据（api-278）](https://www.mairuiapi.com/bjdata#api-278) | `/bj/index/real/time/指数代码` | 按只 | 无 | 盘中实时 | 常规档¹ | 标准 | 可用 | 未接 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |
| 实时交易 | [当天逐笔交易（api-351）](https://www.mairuiapi.com/bjdata#api-351) | `/bj/stock/real/zbjy/股票代码` | 按只 | 无 | 交易时段约60分钟更新1次（盘后定稿） | 常规档¹ | 标准 | 可用 | 未接 | 逐笔成交超出当日日线和分钟复盘所需粒度。 | 不接 | 0 |
| 实时交易 | [历史逐笔交易（api-352）](https://www.mairuiapi.com/bjdata#api-352) | `/bj/stock/real/zbjy/交易日期/股票代码` | 按只（另指定单日） | 指定交易日 | 按交易日盘后归档（自2026-08-13起累积） | 常规档¹ | 标准 | 可用 | 未接 | 逐笔成交超出当日日线和分钟复盘所需粒度。 | 不接 | 0 |
| 行情数据 | [京市历史分时交易（api-297）](https://www.mairuiapi.com/bjdata#api-297) | `/bj/history/股票代码.市场/分时级别/除权方式?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:30开始更新，预计17:10完成 | 常规档¹ | 标准 | 可用 | 部分 · 京市采证及价格专项，完整量价受闩。app/ingest/daily_bars.py:106、app/cli/daily_bars_bj.py:332 | 京市独立来源，价格专项和量额放行证据分别核算。 | P0 | 每获批京市缺页 1 |
| 财务报表 | [资产负债表（api-298）](https://www.mairuiapi.com/bjdata#api-298) | `/bj/financial/balance/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| 财务报表 | [利润表（api-299）](https://www.mairuiapi.com/bjdata#api-299) | `/bj/financial/income/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| 财务报表 | [现金流量表（api-300）](https://www.mairuiapi.com/bjdata#api-300) | `/bj/financial/cashflow/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| 财务报表 | [财务主要指标（api-301）](https://www.mairuiapi.com/bjdata#api-301) | `/bj/financial/pershareindex/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| 财务报表 | [公司股本表（api-302）](https://www.mairuiapi.com/bjdata#api-302) | `/bj/financial/capital/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| 财务报表 | [公司十大股东（api-303）](https://www.mairuiapi.com/bjdata#api-303) | `/bj/financial/topholder/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| 财务报表 | [公司十大流通股东（api-304）](https://www.mairuiapi.com/bjdata#api-304) | `/bj/financial/flowholder/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| 财务报表 | [公司股东数（api-305）](https://www.mairuiapi.com/bjdata#api-305) | `/bj/financial/hm/股票代码?st=开始时间&et=结束时间` | 按只+区间 | st/et 区间 | 每日0点 | 常规档¹ | 标准 | 可用 | 未接 | 京市个股报表可支持专项分析，先完成资产归属和时点财务接入。 | P2 | 0 |
| Pro专属数据 | [最新分时交易（Pro版）（api-340）](https://www.mairuiapi.com/bjdata#api-340) | `/bj/pro/latest/股票代码.市场/1/除权方式?lt=最新条数` | 按只 | 无 | 1 分钟级数据由 Redis 集群提供；盘中增量更新，需已开通「Quant Pro 增强包」 | 需付费 licence + Quant Pro 增强包有效；基础证过期时只要 Pro 未到期仍可调用本接口。限流同证书档位 | Quant Pro 专属 | 可用 | 未接 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |
| Pro专属数据 | [历史分时交易（Pro版）（api-341）](https://www.mairuiapi.com/bjdata#api-341) | `/bj/pro/history/股票代码.市场/1/除权方式?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 1 分钟级数据由 Redis 集群提供；盘中增量更新，需已开通「Quant Pro 增强包」 | 需付费 licence + Quant Pro 增强包有效；基础证过期时只要 Pro 未到期仍可调用本接口。限流同证书档位 | Quant Pro 专属 | 可用 | 未接 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |
| Pro专属数据 | [完整历史分时交易（Pro版）（api-349）](https://www.mairuiapi.com/bjdata#api-349) | `/bj/history/full/{stock_code}/{period}/{dividend}?year={可选年份}` | 按只（全年或全历史） | 可选 year | 历史完整年份数据按年片提供；本年度数据每月更新 1 次。若需本年度最新分钟线，建议改用常规历史/最新分时接口 | 1分钟60次；仅量化Pro增强包可用 | Quant Pro 专属 | 可用 | 未接 | 深历史分钟按标的取全年或全历史，日常收盘无需重取。 | P2 | 0 |
| Pro专属数据 | [历史分时MACD（Pro版·1分钟）（api-363）](https://www.mairuiapi.com/bjdata#api-363) | `/bj/pro/history/macd/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时MA（Pro版·1分钟）（api-364）](https://www.mairuiapi.com/bjdata#api-364) | `/bj/pro/history/ma/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时BOLL（Pro版·1分钟）（api-365）](https://www.mairuiapi.com/bjdata#api-365) | `/bj/pro/history/boll/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| Pro专属数据 | [历史分时KDJ（Pro版·1分钟）（api-366）](https://www.mairuiapi.com/bjdata#api-366) | `/bj/pro/history/kdj/股票代码/1/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 基于 1 分钟历史分时实时计算；盘中可结合 Redis :today 合并。须已开通且未过期的「量化Pro增强包」。 | 需付费 licence + 量化Pro增强包有效；基础证过期时只要 Pro 未到期仍可调用。限流同证书档位。普通路径 /history/{指标}/…/1/ 已关闭。 | Quant Pro 专属 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时MACD（api-343）](https://www.mairuiapi.com/bjdata#api-343) | `/bj/history/macd/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时MA（api-344）](https://www.mairuiapi.com/bjdata#api-344) | `/bj/history/ma/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时BOLL（api-345）](https://www.mairuiapi.com/bjdata#api-345) | `/bj/history/boll/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 技术指标 | [历史分时KDJ（api-346）](https://www.mairuiapi.com/bjdata#api-346) | `/bj/history/kdj/股票代码/分时级别/除权类型?st=开始时间&et=结束时间&lt=最新条数` | 按只+区间 | st/et 区间 | 分钟级别数据盘中更新，分时越小越优先更新，如5分钟级别会每5分钟更新，15分钟级别会每15分钟更新，以此类推，日线及以上级别每日15:35更新 | 常规档¹ | 标准 | 可用 | 未接 | 对应周期行情已齐时可本地计算技术指标。 | P2 | 0 |
| 历史分时交易 | [当日分钟K线增量（api-369）](https://www.mairuiapi.com/bjdata#api-369) | `/bj/today/{股票代码}/{分时级别}?lt=最新条数` | 按只 | 无 | 仅返回当日分钟线增量盘中随分钟滚动覆盖更新，收盘后合并入历史并清理当日键。盘前/非交易日无数据时返回空数组 []。 | 常规档¹ | 标准；1 分钟需 Quant Pro | 可用 | 未接 | 京市或指数专项分钟与行情扩展，按覆盖缺口另立范围。 | P2 | 0 |

## 科创行情（kcdata，3 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 股票列表 | [科创股票列表（api-285）](https://www.mairuiapi.com/kcdata#api-285) | `/kc/list/all` | 列表一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 部分 · 三名单交付需三发，现授权一发，调度零发。app/ingest/daily_lists.py:296、app/master/daily_delivery.py:38 | 主数据界定日线分母并消除裸码歧义，须解开三份名单的预算矛盾。 | P0 | 现槽 0；获批后各 0–1 |
| 实时交易 | [股票实时数据（api-286）](https://www.mairuiapi.com/kcdata#api-286) | `/kc/real/time/股票代码` | 按只 | 无 | 盘中实时 | 常规档¹ | 标准 | 可用 | 未接 | 备选行情源，待证明确有覆盖或时效缺口再启用。 | P2 | 0 |
| 实时交易 | [买卖五档盘口（api-287）](https://www.mairuiapi.com/kcdata#api-287) | `/kc/real/five/股票代码` | 按只 | 无 | 盘中实时 | 常规档¹ | 标准 | 可用 | 未接 | 盘口可补个股观察，日线和市场概览无需五档。 | P2 | 0 |

## 基金行情档案（jjhqdata，17 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 基金列表 | [所有基金列表（api-163）](https://www.mairuiapi.com/jjhqdata#api-163) | `/jj/all` | 列表一次 | 无 | 每日21:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金列表 | [沪深基金列表（券商数据）（api-282）](https://www.mairuiapi.com/jjhqdata#api-282) | `/fd/list/all` | 列表一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 未接 | ETF 名单或 K 线可补行情缺口，先核覆盖与品类。 | P2 | 0 |
| 基金列表 | [ETF基金列表（券商数据）（api-284）](https://www.mairuiapi.com/jjhqdata#api-284) | `/fd/list/etf` | 列表一次 | 无 | 每日16:20 | 常规档¹ | 标准 | 可用 | 未接 | 维持 P1 未接。api-245 的《股票列表》不覆盖 ETF；ETF／基金使用基金页接口，日线沿用现有路径，不纳入本次改造。 | P1 | 0–1 |
| 基金估值 | [估值基金列表（api-164）](https://www.mairuiapi.com/jjhqdata#api-164) | `/jj/gzlb` | 列表一次 | 无 | 每日16:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金估值 | [盘中最新估值（api-165）](https://www.mairuiapi.com/jjhqdata#api-165) | `/jj/pzzzgz/基金代码` | 按只 | 无 | 交易时间段每10分钟 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金行情 | [封闭式基金列表（api-172）](https://www.mairuiapi.com/jjhqdata#api-172) | `/jj/fbs` | 列表一次 | 无 | 每日16:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金行情 | [ETF基金列表（api-174）](https://www.mairuiapi.com/jjhqdata#api-174) | `/jj/etf` | 列表一次 | 无 | 每日16:00 | 常规档¹ | 标准 | 可用 | 未接 | ETF 名单或 K 线可补行情缺口，先核覆盖与品类。 | P2 | 0 |
| 基金行情 | [LOF基金列表（api-176）](https://www.mairuiapi.com/jjhqdata#api-176) | `/jj/lof` | 列表一次 | 无 | 每日16:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金K线 | [最新K线（api-178）](https://www.mairuiapi.com/jjhqdata#api-178) | `/jj/zxkx/基金代码/分时级别` | 按只 | 无 | 每日16:30 | 常规档¹ | 标准 | 可用 | 未接 | ETF 名单或 K 线可补行情缺口，先核覆盖与品类。 | P2 | 0 |
| 基金K线 | [历史K线（api-179）](https://www.mairuiapi.com/jjhqdata#api-179) | `/jj/lskx/基金代码/分时级别` | 按只 | 无 | 每日16:30 | 常规档¹ | 标准 | 可用 | 未接 | ETF 名单或 K 线可补行情缺口，先核覆盖与品类。 | P2 | 0 |
| 基金MA | [最新MA（api-180）](https://www.mairuiapi.com/jjhqdata#api-180) | `/jj/zxma/基金代码/分时级别` | 按只 | 无 | 每日16:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金MA | [历史MA（api-181）](https://www.mairuiapi.com/jjhqdata#api-181) | `/jj/lsma/基金代码/分时级别` | 按只 | 无 | 每日16:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基本资料 | [基金概况（api-182）](https://www.mairuiapi.com/jjhqdata#api-182) | `/jj/jjgk/基金代码` | 按只 | 无 | 每周六13:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 净值回报 | [历史净值（api-188）](https://www.mairuiapi.com/jjhqdata#api-188) | `/jj/lsjz/基金代码` | 按只 | 无 | 每周六13:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 投资组合 | [股票持仓（api-192）](https://www.mairuiapi.com/jjhqdata#api-192) | `/jj/gpcc/基金代码` | 按只 | 无 | 每周六13:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 投资组合 | [债券持仓（api-193）](https://www.mairuiapi.com/jjhqdata#api-193) | `/jj/zqcc/基金代码` | 按只 | 无 | 每周六13:00 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 实时交易 | [实时数据（券商数据）（api-283）](https://www.mairuiapi.com/jjhqdata#api-283) | `/fd/real/time/基金代码` | 按只 | 无 | 盘中实时 | 常规档¹ | 标准 | 可用 | 未接 | 备选行情源，待证明确有覆盖或时效缺口再启用。 | P2 | 0 |

## 基金数据中心（jjdata，15 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 基金净值排名 | [开放式基金净值排名（股、混合、债、QDII类）（api-203）](https://www.mairuiapi.com/jjdata#api-203) | `/js/pm/kfjzg/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金净值排名 | [开放式基金净值排名（货币类）（api-204）](https://www.mairuiapi.com/jjdata#api-204) | `/js/pm/kfjzq/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金净值排名 | [封闭式基金净值排名（api-205）](https://www.mairuiapi.com/jjdata#api-205) | `/js/pm/fbjz/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金业绩排行 | [开放式基金业绩排行（股、混合、债、QDII类）（api-207）](https://www.mairuiapi.com/jjdata#api-207) | `/js/pm/kfpm/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金业绩排行 | [封闭式基金业绩排行（api-208）](https://www.mairuiapi.com/jjdata#api-208) | `/js/pm/fbpm/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金业绩排行 | [分级子基金业绩排行（api-209）](https://www.mairuiapi.com/jjdata#api-209) | `/js/pm/fzyj/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金分红 | [开放式基金基金分红（api-210）](https://www.mairuiapi.com/jjdata#api-210) | `/js/jf/kffh/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金分红 | [封闭式基金基金分红（api-211）](https://www.mairuiapi.com/jjdata#api-211) | `/js/jf/fbfh/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金分红 | [分级子基金基金分红（api-212）](https://www.mairuiapi.com/jjdata#api-212) | `/js/jf/fzfh/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金规模 | [开放式基金基金规模（api-213）](https://www.mairuiapi.com/jjdata#api-213) | `/js/gm/kfgm/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金规模 | [封闭式基金基金规模（api-214）](https://www.mairuiapi.com/jjdata#api-214) | `/js/gm/fbgm/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金规模 | [分级子基金基金规模（api-215）](https://www.mairuiapi.com/jjdata#api-215) | `/js/gm/fzgm/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金其他 | [基金重仓股（api-222）](https://www.mairuiapi.com/jjdata#api-222) | `/js/other/jjzc/{年份}_{季度}` | 列表一次（每年季） | 年、季（报告期） | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金其他 | [基金重仓股变动（api-223）](https://www.mairuiapi.com/jjdata#api-223) | `/js/other/zcbd/{年份}_{季度}` | 列表一次（每年季） | 年、季（报告期） | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |
| 基金其他 | [代销机构（api-224）](https://www.mairuiapi.com/jjdata#api-224) | `/js/other/dxjg/{类别}` | 列表一次（每类别） | 无 | 每日21:30 | 常规档¹ | 标准 | 可用 | 未接 | 基金研究、净值与分类榜单超出当前 A 股每日主线。 | 不接 | 0 |

## 量化因子（factordata，20 项）

| 分类 | 接口名与官网原文 | 路径 | 请求粒度 | 日期参数 | 更新时间 | 频率或额度 | 要求档位 | 本套餐 | 当前接入与代码 | 主线价值与取舍 | 优先级 | 建议 HTTP 次/交易日 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 元数据 | [因子列表（api-317）](https://www.mairuiapi.com/factordata#api-317) | `/factor/list` | 列表一次 | 无 | 因子元数据变更时更新（非行情日更） | 同证书档位（体验版/包月/包年/钻石等分钟限额）；官网计费次数未验证 NV-04；本仓预留 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:20 | 按版本缓存因子字典，持仓分析才能解释字段和缺值。 | P1 | 各 0，刷新日各 1 |
| 元数据 | [因子分类树（api-318）](https://www.mairuiapi.com/factordata#api-318) | `/factor/categories` | 列表一次 | 无 | 元数据变更时更新 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；官网计费次数未验证 NV-04；本仓预留 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:21 | 按版本缓存因子字典，持仓分析才能解释字段和缺值。 | P1 | 各 0，刷新日各 1 |
| 主题因子 | [估值因子（api-319）](https://www.mairuiapi.com/factordata#api-319) | `/factor/valuation/{code}` | 按只 | 无 | 每个交易日 16:30 后；财务随财报更新 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [质量因子（api-320）](https://www.mairuiapi.com/factordata#api-320) | `/factor/quality/{code}` | 按只 | 无 | 财报披露后更新；每个交易日校验最新报告期 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [成长因子（api-321）](https://www.mairuiapi.com/factordata#api-321) | `/factor/growth/{code}` | 按只 | 无 | 财报披露后更新 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [动量因子（api-322）](https://www.mairuiapi.com/factordata#api-322) | `/factor/momentum/{code}` | 按只 | 无 | 每个交易日 16:30 后 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [资金面因子（api-323）](https://www.mairuiapi.com/factordata#api-323) | `/factor/capital/{code}` | 按只 | 无 | 每个交易日 16:30 后（北向依赖原料到位时间） | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [技术信号因子（api-324）](https://www.mairuiapi.com/factordata#api-324) | `/factor/signal/{code}` | 按只 | 无 | 每个交易日 16:30 后 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [风险因子（api-325）](https://www.mairuiapi.com/factordata#api-325) | `/factor/risk/{code}` | 按只 | 无 | 每个交易日 16:30 后 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [分红因子（api-326）](https://www.mairuiapi.com/factordata#api-326) | `/factor/dividend/{code}` | 按只 | 无 | 分红方案落地后更新；股息率随股价日更 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [规模流动性因子（api-327）](https://www.mairuiapi.com/factordata#api-327) | `/factor/scale/{code}` | 按只 | 无 | 每个交易日 16:30 后 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [情绪事件因子（api-328）](https://www.mairuiapi.com/factordata#api-328) | `/factor/sentiment/{code}` | 按只 | 无 | 涨跌停每日批算；关注度/事件依原料更新频率 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [单股全因子（api-329）](https://www.mairuiapi.com/factordata#api-329) | `/factor/all/{code}` | 按只 | 无 | 同各主题日终批算 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 5 次日限 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:30 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 主题因子 | [日内因子（api-354）](https://www.mairuiapi.com/factordata#api-354) | `/factor/intraday/{code}` | 按只 | 无 | 每个交易日日终批算（分钟 K 线就绪后；默认 5 分钟周期） | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 1 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:25 | 因子研究可用；日常横截面优先批查，历史、排名及筛选按需评估。 | P2 | 0 |
| 聚合与批量 | [批量因子查询POST（api-330）](https://www.mairuiapi.com/factordata#api-330) | `/factor/batch` | POST 批量 ≤50 股 × ≤20 因子 | 可选 trade_date | 读取指定 trade_date 或最新截面 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 10 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:35 | 若持仓建议需同日因子，用截面批查替代逐股逐因子。 | P1 | ⌈M/50⌉×⌈F/20⌉；20 股一组因子为 1 |
| 排名与历史 | [因子排名（api-331）](https://www.mairuiapi.com/factordata#api-331) | `/factor/rank/{factor_id}` | 每因子每页（默认 50，最多 200） | 无 | 每个交易日日终预计算 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 3 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:33 | 可显示单因子排行；同日因子已批量落库时先本地排序。 | P2 | 0 |
| 排名与历史 | [因子 Top N（api-332）](https://www.mairuiapi.com/factordata#api-332) | `/factor/top/{factor_id}/{n}` | 每因子前 N（建议 ≤200） | 无 | 同排名预计算 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 3 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:34 | 可显示单因子排行；同日因子已批量落库时先本地排序。 | P2 | 0 |
| 排名与历史 | [因子历史序列（api-333）](https://www.mairuiapi.com/factordata#api-333) | `/factor/history/{factor_id}/{code}?st={起日}&et={止日}&limit={点数}` | 按只+区间（每因子，≤365 点） | st/et 区间 | 历史表随日终追加 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 5 次；单次最多 365 点（可配置） | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:31 | 历史因子序列可用于事后解释，不能以最新截面替代历史时点。 | P2 | 0 |
| 排名与历史 | [因子分位数（api-334）](https://www.mairuiapi.com/factordata#api-334) | `/factor/percentile/{factor_id}/{code}` | 按只 | 无 | 基于历史序列现算或预计算 | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 3 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:32 | 历史分位可补风险解释，先确认窗口与可见历史完整性。 | P2 | 0 |
| 多因子筛选 | [多因子筛选POST（api-335）](https://www.mairuiapi.com/factordata#api-335) | `/factor/screen` | 列表一次（POST 条件筛选，每页 ≤200） | 可选 trade_date | 基于最新截面（或指定 trade_date） | 同证书档位（体验版/包月/包年/钻石等分钟限额）；计 10 次 | 因子包 | 可用 | 仅探针 · probes/p06_factors.py:38 | 可做多条件选股；持仓建议需固定目标的数值，优先用批量因子接口。 | P2 | 0 |

按 API 编号逐条核对策略表的粒度、日期参数与接入状态，共记录 33 条差异（含标签需澄清的条目），逐项结论见工作区 `reports/M1208-MR-01/strat-diff.md`。
