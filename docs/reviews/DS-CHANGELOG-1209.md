# DS-CHANGELOG-1209 近期合入 main 的 PR 变更清单

- 抬头：2026-12-09 13:30 MST（America/Denver；北京 2026-12-10 04:30 CST）｜执行人：ai.3（%4）｜单据：`pane/DS-CHANGELOG-1209.md`
- 固定基线：`origin/main`=`647f1922931b78d48b37b5d6a5dc6cb2c5cfba6b`（`git fetch origin main` 后实测）；工作树 `/mnt/f/ashare-invest-assistant/.worktrees/DS-CHANGELOG-1209`，分支 `cli/DS-CHANGELOG-1209` 从该 SHA 起。
- 方法：`git log --first-parent --merges --grep="^Merge pull request #" --since=2026-12-01 --format=… origin/main` 取 PR merge commit；PR 号取标题；一句话取 merge commit body 首个非空行（即该 PR 标题，未自行改写）；涉及目录取该 merge 第一父 diff 的文件路径第一段去重（`git show --first-parent --name-only --format= <merge>`）；根目录文件记为 `（根）`。
- 范围：2026-12-01 00:00 起至上述固定基线；仅 `Merge pull request #NNN` 型 PR。非 merge/squash/rebase 合入没有该 PR 号入口，未列入（见未验证）。

## 汇总

- PR 总数：**221**；按日期：2026-12-01 11、2026-12-02 47、2026-12-03 33、2026-12-04 36、2026-12-05 25、2026-12-06 31、2026-12-07 22、2026-12-08 10、2026-12-09 6。
- 标题取自 merge commit body：221/221；缺失标未验证：0；无 diff/目录：0。
- 涉及的顶层目录（PR 计数）：`src` 160、`tests` 130、`docs` 60、`scripts` 19、`deploy` 16、`.github` 8、`.agents` 1、`config` 1。

## 按日期分段

### 2026-12-01（11 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #668 | 修复自动日线补拉在出站前暂停时的预留记账 | src, tests |
| #652 | I-B1-1: M1 trading-calendar ingest (not scheduled) | src, tests |
| #611 | 日线自动补拉：经现有出箱调度已核实的缺口 | src, tests |
| #653 | 共享麦蕊出站限额与补采预算 | config, deploy, src, tests |
| #675 | 整合实时行情停采告警与历史补采让行 | src, tests |
| #678 | 按旧任务的明确名单恢复新自选日线补采 | src, tests |
| #671 | fix(config): 为共享限速暂停补上 120 秒默认值 | src, tests |
| #674 | fix(ingest): preserve network halt evidence for resumed daily pages | src, tests |
| #665 | 日线历史补采逐页让行，保障实时与例行调度 | src, tests |
| #676 | 修复沪深日线新名单在旧批停采解除后被整批跳过 | src, tests |
| #672 | 修复市场快照停牌计数、覆盖率和旧收盘日报读取 | docs, src, tests |

### 2026-12-02（47 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #715 | 主线合入前核实当前提交的两条工作流和实际必做检查 | deploy, scripts |
| #707 | 日线补采维护按当前状态核实清闩和重挂结果，拒绝过时批准 | src, tests |
| #695 | 日报逐股卡区分报价、六维缺项和已归档建议 | src |
| #680 | 修正今日关注分时均价，按本人可见分钟和五个完整交易日算量比 | src, tests |
| #731 | 在市场上涨占比旁显示实际参与计算的家数 | src |
| #688 | 逐项核对两份日报的缺项变化与恢复证据 | docs, tests |
| #692 | 验证账户资料如何进入终端盈亏与日报 | docs, src |
| #714 | 把通达信沪深日线校验成可查的本机历史价格包 | scripts |
| #699 | 终端按同一读取时点核算现金、仓位和当日盈亏 | docs, src, tests |
| #729 | 终端同价更新时同步现价、状态与图表报价 | src |
| #691 | 补齐本人日报可证实的收盘及成交额 | src, tests |
| #698 | fix(frontend): advance quote cache date on first tick | src |
| #694 | 日线例行和通用消费按目标日保留缺因 | src, tests |
| #677 | feat(ingest): record per-attempt transport evidence | src, tests |
| #722 | 在本机历史行情中查询沪深京未复权价格，按日核对北交所名单 | scripts, src |
| #712 | S2-1：新增麦蕊后复权日线唯一写口与异许可保护 | src, tests |
| #702 | 限定现有服务的本机发布和回退，阻止查询时修改配置 | deploy, scripts |
| #726 | 在本机历史分钟查看器中补充已核五分钟原价参考 | scripts |
| #684 | 接通全市场盘中与盘后自动报价，修正批量写入在通用计划下失败 | src, tests |
| #697 | 盘后日报按同一业务时点核算现金、持仓和日盈亏 | src, tests |
| #687 | M2/M7 S1：复权来源证据迁移 | src, tests |
| #725 | 限定浏览器安装等待时间并在失败时停止当前分片 | .github |
| #720 | 复盘只计入截止时可见且账户归本人的成交 | src, tests |
| #723 | 缺少逐日限价依据时，日报保留涨跌停判断和次数为未知 | src, tests |
| #708 | 日报按已核对的成交末余额估值并识别真实清仓 | src |
| #679 | 沪深日线按股合并连续缺日，隔离旧请求并在短页后停止同批 | src, tests |
| #728 | 在盘后日报中对照本机收盘参考价 | src |
| #710 | 沪深日线补采可按股合并十个交易日并保留缺页停采 | src, tests |
| #709 | 阻止数据库降级时删除已有的竞价记录 | src, tests |
| #681 | 今日关注区分量比缺行、已到待定稿和数据无效 | src |
| #724 | 按生效日校验并显式登记不可倒签的项目规则版本 | src, tests |
| #713 | 测试：终端现金时钟夹具改用批准合成代码 | tests |
| #701 | 记录开盘竞价证据并修正今日关注提示 | src, tests |
| #718 | 复盘可选择本人成交，切换登录身份时隔离旧笔记和交易引用 | src |
| #703 | 日报详情沿用已归档的估值缺因，避免重复计数 | src, tests |
| #696 | 盘后日报核实上一交易日日末基准并说明市场数据缺项 | src, tests |
| #693 | 在日报金额旁区分单位待核、缺数据和证据归属待核 | src |
| #690 | 按本人账户只读比对两份日报归档 | docs, tests |
| #711 | 并存冷静期全部解除后才放行计划，并同步候选和旧草案的显示 | src, tests |
| #705 | 拦截隔日补跑，防止把次日自选和持仓写进前日的分析与日报 | src, tests |
| #721 | 日报展示本人当日沪深盘后报价覆盖，保留未核实的收盘指标 | src, tests |
| #700 | 持仓页按本人账户分别估值并一致读取现金 | docs, src, tests |
| #716 | 在市场概览中单独查看通达信本机历史价格 | src |
| #719 | 交易终端显示已核实的盘后报价并自动重读 | src, tests |
| #683 | 修正正式行情收盘优先级与盘后快照标记 | src, tests |
| #717 | 按证券与日期读取已核分钟文件并提供个人离线分时图 | scripts, src, tests |
| #685 | 市场概览分开展示沪深覆盖与沪深京观察 | docs, src, tests |

### 2026-12-03（33 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #752 | 接入已核验的通达信沪深单日行情并保留来源 | docs, scripts, src, tests |
| #736 | 盘后按本人范围补当日分时，让日线例行先完成 | deploy, src, tests |
| #749 | 指数证据写入与 0055 迁移（I-B1-4/M4 分段一） | src, tests |
| #739 | 今日关注按页面时点显示盘后报价来源 | src, tests |
| #751 | 本机历史行情按已核公告解释缺价与复牌 | src |
| #735 | 日报只采用生成截点前已完成的本人分析 | src, tests |
| #765 | 修正合并队列对普通 CI 子步骤延迟的误拒 | deploy, scripts |
| #764 | 按历史指纹修正日报缺口标识与公开文档的扫描误报 | （根） |
| #762 | 为主线 PR 增加独立的 CI 和范围扫描回执 | .github, scripts |
| #733 | 终端及日报显示账户估值来源 | docs, src, tests |
| #742 | 日报保存并显示沪深盘后观察样本的涨平跌家数 | src, tests |
| #746 | 登记已经校验的本机历史分钟文件，支持重复导入和整批回滚 | docs, src, tests |
| #741 | 固定终端同价行情测试的选择完成时点 | src |
| #757 | 接通行业与概念板块盘后当日资金回执 | docs, src, tests |
| #763 | 升级前端工具链 minimatch，修复两条中危告警 | src |
| #734 | 交易终端读取本人已入库的 1 分钟行情 | docs, src, tests |
| #744 | 修正交易终端对单只证券无候选信号的说明 | src |
| #754 | 市场页可直接查询本机已登记的沪深日线 | docs, src, tests |
| #755 | fix(migrations): 补齐 0055 原包关联回退保护（require_safe_downgrade） | src, tests |
| #750 | CI：按实测吞吐选择 Chromium 依赖下载镜像 | .github, scripts |
| #748 | 板块资金分段二：只读 GET 接线与市场页展示（I-B2-5/M12） | src, tests |
| #759 | 接入可证的收盘涨跌停计数 | src, tests |
| #766 | 为麦蕊接入方案补上公开审计来源与两条历史更正 | docs |
| #767 | docs: 订正日线补采交接计数 | docs |
| #753 | 指数采集接续与市场页读卡（I-B1-4/M4 分段二） | src, tests |
| #745 | 板块资金分段一：0054 版本表、非空回退护栏与正式写入（I-B2-5/M12） | src, tests |
| #743 | 市场概览显示本机日线包所选日的分市场有价数 | src |
| #737 | 市场概览在无指数时铺开三项统计，有指数时保留图表 | src |
| #732 | 稳定终端现价测试中的 304 请求等待 | src |
| #758 | 分日登记沪深通达信历史参考并保留范围外许可行情 | scripts, tests |
| #747 | 修复通达信参考日线占位导致本人正式收盘漏补 | docs, src, tests |
| #756 | 文档：市场概览六组来源与盘后日报验收 | docs |
| #760 | 接通每日收盘沪深全市场日线分批采集 | docs, src, tests |

### 2026-12-04（36 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #785 | 按最近交易日标记晚到正式收盘价的时效 | src, tests |
| #800 | 正式历史分钟在网络异常后保留单股占用并继续补采 | deploy, src, tests |
| #777 | feat(migrations): 0056 财报版本与取数回执三表（0300 首步） | src, tests |
| #776 | 今日关注在收盘后显示有完整分钟观测的参考量比 | docs, src, tests |
| #783 | 主线修复：固定收盘规划的日历边界与异常恢复测试 | tests |
| #798 | 按股票合并北交所历史缺日并写入正式四价 | src, tests |
| #768 | feat(ingest): 北交所只采证入口最小接入当前主线 | src, tests |
| #771 | fix(terminal): 常开终端按交易日历刷新交易时段 | src, tests |
| #803 | feat(master): 按交易日投递三所官方名录原件 | deploy, scripts, src, tests |
| #790 | 允许一次复查已结算为 HTTP 503 的正式日线 | src, tests |
| #789 | 在旧日报显示定稿后核实的当日市场观察 | src, tests |
| #794 | 在本人日报逐日查看个股资金流原件与缺口 | src, tests |
| #773 | 收盘后通过共享出口逐日更新本人可读的沪深300 | deploy, src, tests |
| #786 | 盘后按历史授权续补沪深上一交易日的分钟缺口 | deploy, src, tests |
| #791 | 采集：按个股和日期区间留存历史资金流原件 | docs, src, tests |
| #797 | 避免短时暂停挡住后续全市场行情采集 | src, tests |
| #780 | 盘后日报可查看定稿后到达的正式收盘价 | src, tests |
| #793 | 在归档日报补充本人许可下可核实的成交额与收件时间 | src, tests |
| #804 | fix(master): 同交易日重试缺失的官方名录 | deploy, src, tests |
| #772 | 市场概览切回前台时刷新交易时段 | src |
| #781 | 全市场收盘日线跨日接续已登记且尚未发送的证券 | src, tests |
| #774 | 按真实观察时点展示盘后板块资金并恢复已收回执 | docs, src, tests |
| #796 | 修复主线门禁：验证北交所停牌回包的正式读数 | tests |
| #784 | 本机历史行情显示已核对的停牌与退市程序公告 | src |
| #778 | 本机历史行情支持三个交易日的交易所公告 | src |
| #801 | fix(master): 从公开原件刷新三市每日证券名录 | deploy, src, tests |
| #775 | 沪深上市股票在收盘后逐只补齐当天分钟行情 | deploy, src, tests |
| #799 | 盘后日线例行自动采集北交所已上市证券四价 | src, tests |
| #788 | feat(bj): 北交所已结算采证四价进入正式读口 | docs, src, tests |
| #792 | 市场概览提示盘中全市场报价停更 | src, tests |
| #795 | 按已上市名单接续北交所单日正式四价 | src, tests |
| #770 | 盘中全量报价读体中断后恢复后续独立行情时段 | src, tests |
| #802 | 区分市场页的正式日线与全市场批量报价 | src |
| #782 | 缩短盘后全市场分钟首次入库时间 | src, tests |
| #769 | 修正合并队列对旧取消轮主门禁的误判 | deploy, scripts |
| #779 | 用后续成交证据定向补齐已结算为空的正式日线 | .agents, src, tests |

### 2026-12-05（25 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #821 | 盘后日报逐项标明六维缺口对应的指标和原因 | src |
| #827 | 修正采集管理页在收盘价补齐后仍提示缺失的问题 | docs, src, tests |
| #807 | 确认限流到期后继续同批独立证券的日线请求 | src, tests |
| #824 | feat(ingest): 一次性本人单证券利润表命令 income-statement-raw（0300 接线） | docs, src, tests |
| #823 | 盘后日报按维度汇总缺口，并列出受影响的股票数及归档原因 | src |
| #730 | 复权原料按同一权息包校验，逐交易日核对价格比例 | src, tests |
| #822 | 测试：在分钟线临时库关闭遥测，避免收尾时后台任务占用连接 | tests |
| #805 | fix(ingest): 核验沪深300目录目标并隔离无关坏项 | src, tests |
| #820 | feat(financials): 本人利润表读取链：同许可采入、两期 GET 与日报归母净利润原值（0300） | src, tests |
| #817 | 本机历史行情：双击离线页可读沪深 300 指数包 | src |
| #818 | fix(ingest): 批量查询日线历史续批的缺口 | src, tests |
| #816 | 在本机历史行情查看沪深 300 点位 | scripts, src |
| #809 | fix(ingest): 在日报截止前采集沪深300收盘 | src, tests |
| #810 | fix(reports): 按日报截止时点读取沪深300趋势 F50 | src, tests |
| #704 | 在新日报中读取有时点和版本依据的复权价格与 RSI14 | src, tests |
| #814 | 交易终端按分显示账户当日盈亏 | src |
| #826 | 盘后日报按上一开市日的交易所名单核实普通证券涨跌停条件 | src, tests |
| #811 | 日报：按本人逐日证据冻结收盘涨跌停与二十日计数 | src, tests |
| #815 | 日报：分别说明收盘限价证据的缺口 | src, tests |
| #806 | 有界多日日线按单股区间隔离可核证的网络不确定页 | src, tests |
| #825 | 采集监控显示麦蕊已暂停的实时、分时和日线范围 | docs, src, tests |
| #813 | 修复网络退避到期后的日报市场回执定稿 | src, tests |
| #819 | 休市时从市场概览直达对应交易日的盘后市场 | src |
| #812 | 市场：区分已登记日线的沪深与北交来源 | src |
| #808 | feat(ingest): 授权历史日线缺口由常驻任务自动登记 | docs, src, tests |

### 2026-12-06（31 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #842 | feat(risk): M1206-CD-02 止损事件生成本人冷静期（RS-03，默认关闭，基 #580） | docs, src, tests |
| #848 | ci(backend-shard): 补 Redis 与 AIA_TEST_REDIS_URL（T-M1206-RT-03-CI） | .github |
| #855 | test: T-TST-FIXTURE-1206 夹具 DROP 重试、C4 端口、缺 DSN 报错、be47 隔离 | src, tests |
| #836 | M1206-MO-01: 概览截至时间与实际采用的行一致 | src, tests |
| #857 | 测试：T-M1207-MAIN-RED 摘掉已 XPASS 的 daily_change_pct_rounds strict xfail | tests |
| #856 | docs(T-M1206-CD-02): RS-03 对齐 #842 实际行为，写入 CD-03 裁定①–⑤ | docs |
| #843 | docs: T-M1206-DOC-841 成交计数口径对齐 #841 | docs |
| #852 | test: 稳定 daily_market_close.status window_ended（466）覆盖率 | tests |
| #828 | 历史日线续批在实际发送前按原登记截止时间停发 | docs, src, tests |
| #841 | M1206-MO-03：概览缺涨跌幅行保留成交额并报 breadth 缺口（基 #839） | src, tests |
| #861 | 后端：T-M1206-HTTP-MALFORMED-BE 日线收盘发布拒绝未来/无偏移 fetched_at，行情时点严格解析 | src, tests |
| #859 | T-M1206-835-F4：清个股旧待终值缺口并严格校验 SSE 十进制项 | src |
| #867 | fix(backend): 复盘写入孤立代理项在幂等处理前返回 400 | src, tests |
| #860 | docs(T-A219): MO-03-HARDEN B4 明确 §5.3 金额零值保留 _text scale | docs |
| #583 | test(frontend): G-TEST-573-N3 quote 帧无快照/无效阈值与 Today 页无效阈值断言 | src |
| #839 | M1206-RT-01：统一 HTTP 与推送的涨跌幅表示 | src, tests |
| #866 | docs：对齐 #861 合入后的行情时点与日线完成证据（T-M1206-HTTP-MALFORMED-DOC） | docs |
| #835 | fix(frontend): 个股推送使用项级行情时点 (M1206-RT-02) | src |
| #840 | M1206-RV-01: 指标关闭时只冻结本人可见证据 | src, tests |
| #858 | T-M1206-838-F 复盘页 B3 双击防重/B4 版本倒序/lessons 码点/改底清空确认 | src |
| #838 | feat(frontend): 复盘页录入并修订判断标注 (M1206-RV-02) | src |
| #847 | fix(frontend): 修 TerminalPage/t-f45 并行间歇失败（T-M1206-FLAKY-F45） | src |
| #834 | 前端：板块切换只显示所选种类回执（M1206-MO-02） | src |
| #851 | ci(backend-shard): 关闭 TimescaleDB 遥测，避免 DROP DATABASE FORCE 间歇 ObjectInUse（T-OPS-CI-SHARD1-1206） | .github |
| #837 | feat(frontend): M1206-CD-01 限制页完整呈现同模板原因查询结果 | src |
| #854 | docs: T-M1206-835-F3 个股 304 与 SSE 契约裁定 | docs |
| #580 | docs(api-contract): §7.5 /restrictions 三处按实现收口 (G-ARCH-578-CONTRACT) | docs |
| #863 | fix(deps): 将 minimatch 从 11.0.8 钉到 11.0.10（T-M1207-FE-MINIMATCH） | src |
| #846 | 测试：T-M1206-RT-03 实时行情四入口×五时点 PIT 验收矩阵（draft，只测不修） | tests |
| #584 | test(backend): 补 DELETE 限制重查真实 PG 释放与 remaining 路径 (G-REVIEW-580) | tests |
| #844 | docs: T-M1206-TZ-CONTRACT 对外时间统一 +08:00 契约 | docs |

### 2026-12-07（22 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #891 | 测试(T-T1207-TB114-HOOK)：tb114 审计钩子不外溢，补同进程回归 | tests |
| #883 | 前端(T-M1207-ADJ06-CLIENT-IMPL)：实时 SSE 解除 stale 核北京日；readVerifiedMe 拒纯空白 ID（① 基线已满足） | src |
| #879 | docs(contract): ready 与普通首页的停采投影增量（T-M1207-HV-CONTRACT） | docs |
| #871 | docs: T-M1207-DOC-SCOPE-UNSTABLE 登记 503 MAINTENANCE issue=scope_unstable | docs |
| #872 | fix(ingest): 分钟告警只记录固定出口拒绝码 | src, tests |
| #878 | docs(contract): 同步 /quotes 持证缺缓存 reason 现行为等 main 滞后口径（T-A1207-STALE-REASON） | docs |
| #875 | docs(plans): 麦蕊停采可见与自动续采方案草稿（T-M1207-HALT-VISIBLE） | docs |
| #874 | docs(contract): T-M1207-DOC-ADJ06-CLIENT #853 契约 5 点客户端口径补记 + /quotes 双时点空态 | docs |
| #881 | docs: docs 旧审批口径对齐 threat-model「硬红线」两列表（T-A1207-REDLINE-SWEEP） | docs |
| #850 | 后端：T-M1206-RT-03-ADJ-01/04 行情读链时段计龄、日线涨跌幅舍入、空缓存 not_yet_published | src, tests |
| #888 | docs(contract): T-A1207-ADJ06-DOCS #883 契约同步 + HTTP-MALFORMED-FE 两条例外登记 | docs |
| #853 | RT-03-ADJ-06: 终端/今日 reset 与日线状态帧补读、断线条件轮询 | src |
| #885 | docs: 旧授权口径收尾对齐 threat-model「硬红线」两列表（T-A1207-REDLINE-SWEEP2） | docs |
| #845 | docs: T-M1206-RT-03-ADJ-02/03 TerminalRow.formal_close_at 与 SSE 终值/闭市发帧口径 | docs |
| #884 | docs(T-A1207-RISK-LOOKAHEAD-A): 风控前视修法契约落句 | docs |
| #869 | docs: T-M1207-DOC-A2-862 写入 §7.9 补采告警与 §8 收盘证据口径 | docs |
| #880 | docs: 旧硬红线口径对齐 threat-model 两列表（AGENTS.md、halt-visible、auto-backfill）T-A1207-REDLINE-ALIGN | docs, （根） |
| #873 | docs(plans): 本机按缺口自动补采方案（T-A1207-AUTO-BACKFILL） | docs |
| #868 | docs: T-M1206-RT-03-F1 契约更新（3 处 + closing_snapshot_at） | docs |
| #877 | docs(threat-model): 硬红线对齐团队授权两列口径（T-A1207-TM47） | docs |
| #889 | docs: 旧授权口径再收尾对齐 threat-model「硬红线」两列表（T-A1207-REDLINE-SWEEP3） | docs |
| #864 | fix(frontend): T-M1206-835-F5 个股 304 整组择侧与清证后收盘标签 | src |

### 2026-12-08（10 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #898 | docs(mairui): M1208-MR-01 套餐能力全清单 + 麦蕊取数总设计 | docs, scripts, （根） |
| #897 | docs: N0 同证同计费日权益证据来源方案（M1208-N0-EVIDENCE） | docs |
| #905 | chore(tmux): tmux-send kimi 补全清除后提交修复入库（TB-34/36） | docs |
| #865 | T-M1206-CD-03: 同批冷静期归档、草案恢复与锁序（草稿） | docs, src, tests |
| #903 | docs(mairui): MR01-IMPL2 首轮真调前数据可追溯方案（B1/B2/B4） | docs |
| #904 | docs(895-SPLIT): 拆 #895 为 S1/S2/S3 三张方案单 | docs |
| #896 | ci(backend-shard): 修 P2N10 准备步骤 apt 镜像卡顿导致的间歇超时（M1208-CI-01） | .github, scripts |
| #899 | 测试(T-T1208-CD03-GAPS)：补 CD-03 非阻断缺口用例（024/084/019/030–034/011/037/095） | tests |
| #892 | ci(T-O1208-GITLEAKS-HIST): 新分支首推只扫相对默认分支新增的提交 | .github, scripts, （根） |
| #890 | docs(contract): M1206-CD-03 契约定稿（§6.0 消费配对、去待最终头核） | docs |

### 2026-12-09（6 个 PR）

| PR | 一句话做了什么 | 涉及目录 |
|---|---|---|
| #909 | GATE-11: 禁止类测试用例零调用断言机械卡口 | .github, scripts |
| #906 | fix(P0-C): M1208-P0C-FIX 修 6 项阻断（probes 回环出网、旧真调入口退役） | deploy, docs, src, tests |
| #901 | TB-25: compose 覆盖层 amount-evidence 入库（开关控制，d1 由基础文件复现） | deploy, scripts |
| #900 | feat(mairui): zero-HTTP close compare precheck CLI + actual replaced source audit (M1208-MR01-IMPL1) | src, tests |
| #870 | T-M1207-SSE-NULL-APPLY: SSE quote 合法 JSON null 局部应用并清空旧值 | src |
| #910 | IDX-MAIN-PR: 六指数每日收盘实现（cli/INDEX-COVERAGE@7821517f）普通 merge 入 main | deploy, docs, src, tests |

## 未验证

- 非 `Merge pull request #NNN` 合入（squash/rebase/直接 commit）没有 PR merge commit 标题入口，未列入本清单；未用外部 PR API 补全，故这些 PR 的号与标题**未验证**。
- 一句话取 merge commit body 首行；若 GitHub 合并时使用了自定义 body，首行可能不是 PR 标题，按「未编辑原文」保留。

## 越界与脱敏自述

- 只读：只读 Git 提交清单、merge body、diff 文件清单与统计；未改实现代码、tests、team-b 未提交改动、运行树、容器、.env、密钥、HALT/STOP；未重启、未删数据、未推 main、未开 PR。仅新建本报告并推 `cli/DS-CHANGELOG-1209`。
- 未读取密钥、麦蕊数据、私有样本、股东代码、持仓、日志原文；报告仅 PR 号、公开 PR 标题、日期与顶层目录；未输出真实证券代码、价格、连接串、证书、口令、Cookie、令牌或环境值。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/方法/汇总/日期分段/未验证/越界/门禁齐全；数字自洽（总数与日期分组合计一致）；无真实证券代码、持仓、价格、连接串、证书。

