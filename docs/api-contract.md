# A股个人投资研究与决策助手 · REST 接口契约（MVP v1）

- 作者：架构师；日期：2026-11-02；版本：**v0.2.11**；状态：**已评审修订（T-A01，2026-11-01；v0.2.1 同日小修；v0.2.2 为 T-A02 合入研究员 T006a；v0.2.3 为 T-A03 处理前端 T-F01 遗留 21 条并同步研究员 T006b；v0.2.4 为 T-A05 合入研究员 T-B15 合规文书与问卷、前端 T-F02 评审 D1–D7；v0.2.5 为 T-A06 按用户 2026-11-02 决定删除同意流程与风险测评；v0.2.6 为 T-A07 每用户自用麦蕊证书并入 T006e 裁定；v0.2.7 为 T-A08 补齐个股数据接口、策略实例列表与状态机、周 K 口径与 `/today` 三块；v0.2.8 为 T-A09 按证书拆分 `/admin/ingest/status`、ETF 纳入、注册蜜罐字段、管理员暂停期间的证书 PUT 规则、`/admin/*` 不进 openapi；v0.2.9 为 T-A10 处理前端 T-A09/T-F17/T-F18 遗留待定项与测试 T-T23 的三项裁定，同版并入 T-A11 研究候选接口与 T-F22 管理端证书遗留裁定；v0.2.11 为 T-B187 依 #273（T-A209-market-wiring §3.2）并入 `MarketBasis` 四处同形、`DailyReport.market` 状态块与旧档投影口径）；本契约是唯一事实来源**——plan.md、原型、后端 schema、测试夹具与本文不一致时，以本文为准并修改对方
- 配套：[`plan.md`](./plan.md)（架构方案）。本契约优先于代码：FastAPI 生成的 `openapi.json` 与本文不一致时**改代码**。例外：`/admin/*` 不进 `openapi.json`（v0.2.8，§1.3），其结构以本文为准、由契约测试验证。
- **示例值全部虚构**：代码用 `600000.SH / 000001.SZ`，ID 用 `00000000-0000-4000-8000-0000000000xx`，金额为随意整数；不含任何真实账户、股东代码、姓名、金额或委托/成交编号。证券简称一律用“示例银行”“演示电子”这类虚构名称。

---

## 0. 变更记录

### v0.2.11（2026-11-20，T-B187：市场快照契约）

- G12-ALERT-1209（2026-12-09，不升版本）。§7.9 登记回执到期告警：独立开关 `ingest_receipt_alerts_enabled`（环境变量 `INGEST_RECEIPT_ALERTS_ENABLED`，api 与 ingest 共用）默认关闭；开启时 ingest 维护轮把白名单回执的时间与额度投影到 Redis，`GET /admin/ingest/status` 增加 `receipt.expiring`、`receipt.expired`、`receipt.missing`、`receipt.metadata_unavailable` 四个固定文案告警键，`message` 的占位另加 `{数据域}`。回执到期与用户许可的 `licences[].days_left` 无关。出处：`docs/tmux/contracts/G12-ALERT-1209.md`。
- T-A1207-ADJ06-DOCS（2026-12-08，不升版本）。§7.3 补记实时 SSE 解除聚合行服务端 `stale` 的北京同日条件，§7.1 补记 `GET /me` 的纯空白 `id` 处置（零宽字符不在范围），两项均随 #883 合入 main 生效。§5.1 限定 `304` 保留原行截至的仲裁条件，并在 §7.3 登记待 HTTP-MALFORMED-FE（#876）合入后生效的两条并发例外及页面处置。
- T-M1207-DOC-ADJ06-CLIENT（2026-12-07，不升版本）。据已合入 main 的 #853（合并提交 `88cd038c`，签字头 `267eec31`）补记客户端消费口径，不改 wire。§5.1 补行截至，§7.1 补会话复核并更新本人确认规则的生效状态，§7.3 补服务端 `stale` 识别与跨交易日复用，§7.11.4 补续传号判定，§8 补行情帧归属。另并入 T-M1206-HTTP-MALFORMED-FE F 类裁定的 §7.3 `GET /quotes` 项级双时点与空态缺口补记（两时点「同一瞬时」经治理员评审核实成立）。本次并入 T-M1207-SSE-NULL-MERGE-MAIN 裁定的 §8 两处措辞：聚合行截至矛盾分支（A3）改为采纳新报价的行按本行重算、未采纳的行保留原截至；收盘证据（A5）改为同瞬时仅换时区写法且价幅额等值时按重发保留原 `t` 原串和证据（生产 `createStreamConsumer` 与有号直接投影），无号直接投影维持 F5 兼容清证。
- T-M1207-DOC-SCOPE-UNSTABLE（2026-12-07，不升版本）。现行契约中，证书设置关闭返回 `503 MAINTENANCE`，`details: null`。刷新缺少可用的新鲜行情返回 `503 FRESH_DATA_REQUIRED`。§4、§7 的事务范围耗尽分支待 #865 合入后生效（`bba6717f`，评审头 `600791f1`）：范围发现连续 3 次（含首轮）均因范围变化而失效时，整笔回滚，零业务写入，沿用 `503 MAINTENANCE`，以 `details.issue="scope_unstable"` 标识。
- T-M1207-DOC-A2-862（2026-12-07，不升版本）。§7.9 登记补采缺口只读告警：独立开关 `daily_bars_gapfill_alerts_enabled` 默认关闭；开启时 `GET /admin/ingest/status` 增加 `daily_bars_gapfill` 与八个固定文案告警键。§8 在 `quote` 字段与收包规则中写入收盘证据保留口径：同价、同一 `t` 原串且其余传入非空数值等值时，`change_pct` 或 `amount` 的显式 `null` 仅清对应字段并保留已有收盘证据及待终值缺口；`price` 为 `null`，或 `t` 原串改变、任一传入的非空价幅额数值变化时，清除原报价的 `closing_snapshot_at`、`formal_close_at` 及个股 `quotes.close_pending`。同条并记 §7.1，`GET /me` 的 HTTP 200 仅在正文带非空字符串 `id` 时可确认当前用户。空 `id`、缺 `id` 或正文为 `null`/空/非对象时拒绝确认且不映射为 `401`，未登录只由 `401 AUTH_REQUIRED` 判定。本轮标明 §7.9 待 T-M1207-MR-AB-A2 落地，终值可见性按 `daily-bars-source.md` §11.4 判定。§8 价幅额可空、收盘证据保留和空简称拒收待 SSE-NULL 合入。可信的帧级 `data_as_of` 与最早合格项时点矛盾时，仍更新报价并保留各行原有聚合截至。§7.1 的当前用户确认规则待 #853 合入后生效。（状态更新，T-A1207-STALE-REASON：#853 已于 `88cd038c` 合入，§7.1 当前用户确认规则已生效；SSE-NULL #870 截至本次仍未合入，显式 `null` 清空涨跌幅或成交额时保留收盘证据仍未生效（见 §8）；§7.9 仍待 T-M1207-MR-AB-A2。）
- T-M1206-DOC-841（2026-12-06，不升版本，编排者已批，来源 #841、T-M1206-REV-841）。市场概览的 `Breadth` 增加 `missing_change`。`MarketBasis.trading` 与 `intraday_observation.trading` 统计成交家数，含缺涨跌幅比较值的成交行。比例分母与复盘冻结使用方向样本 `up + flat + down`，即内部 `direction_count`。`market.breadth` 的适用文案合并为一条，同一响应的 gap 按 `(key, reason)` 去重。详细映射见 [T-A219](contracts/T-A219-market-overview.md)。r2 依据 #841@`f3465564` 与 T-M1206-REV-843（治理员退回，评论 7457853352），对齐 B1 涨跌幅来源、B2 成交与宽度界限、B3 收盘行准入、B5 顶层行情时点、B7 逐码指数缺口和 B8 全市场涨跌停，恢复 B9 前端契约断言使用的端点锚点和键清单。
- T-M1206-HTTP-MALFORMED-DOC（2026-12-07，不升版本）。对齐行情严格 ISO 接收格式、服务端零容差、客户端 SSE 接收钟加 5 分钟（取值依据与部署时钟差未验证）及日线整日完成所用的采集证据。r2 明确 H1 按写入计数豁免采集时点核验，快照 17:10 的入选下界仅适用于快照日当日行。
- T-M1206-RT-03-F1（2026-12-07，不升版本）。区分 15:00 市场时点与 17:10 正式日线资格，列明行情读口、独立选批与发布路径，并核对现行项级 `data_as_of=t` 和 `publish_quote` 返回值。§5.1、§7.3 登记既有 `closing_snapshot_at`，§8 补充 SSE 证据键省略规则。T-A232 §2.1 记录非有限日线 `close` 与前收的现行处理及 A4 差异。
- G-DOC-RECON-DIFF-TYPES（2026-12-01，不升版本）：在账户对账相关响应登记脱敏字段 `diff_types`（元素为 `kind`/`count`/`important`，kind 沿用既有 `reconciliation_item_kind`，important 沿用 T-A16）。按 §5.3，HTTP 投影中该键必须出现。旧存档缺该字段时 HTTP 投影为 `[]`，不得当成「当时无差异」。本字段属于账户对账（`/reconciliation` 与日报/`/today` 的 `reconciliation` 块），不属于 §7.9 `daily_bars.close_recon`。r2 明确 `GET /daily-reports` 的 `items[].reconciliation` 键必须存在，没有对账时为 `null`（§7.8）。
- G-DOC-1129a r3（2026-11-28）：明确 valid_rows_only 在覆盖区间内有未写入银证行时拒绝确认；覆盖与流水按批次独立记录，回滚只移除独占部分；覆盖区间单端拒绝。并裁定 transfer_in/out 与 cash_flow 共用该自然日窗口、按基准日不复权收盘计价；窗口内 bonus_share/rights 亦使 pnl_day 为 null。
- G-DOC-1129a r2（2026-11-28）：将 #510 的 cash_flow 与 security_transfer_value 取数窗口由 occurred 日等于 trade_date 改为基准日之后至 trade_date 的各自然日；窗口内每个自然日均须已覆盖，否则 pnl_day 为 null（user_input_missing）。
- G-DOC-1129a（2026-11-28）：新增 kind=cash_movements 资金流水导入、覆盖区间与去重口径；依赖 #510 的 pnl_day cash_flow 分项；标未验证项。
- T-M1207-HV-CONTRACT（2026-12-07，不升版本，依据已合入 main 的 #875 halt-visible.md 与 #873 auto-backfill.md「可观测性与人工闸门」）。§7.10 新增 §7.10.1（ready 与别名 `/health` 追加第七个必填只读观测字段 `mairui_halt`，六取值；ready 仍只回答服务就绪，`status`、`ingest` 与 HTTP 判定不变）、§7.10.2（普通登录用户只读 `GET /ingest/status`，成功体仅 `mairui_halt` 与 `alert`）与 §7.10.3（逐入口验收），均待实现；§7.9「采集停发告警补充」末句改为停采仅投影到专用字段。`docs/threat-model.md` 硬红线对齐由 #877 覆盖，本单不改。
- T-A217（2026-11-21）：§7.8 定稿 `/reviews` 列表、详情、创建、不可变版本、幂等、乐观并发、状态缺口与指标时点口径，正式替代 T-A209 §5 草案。第2次修订（T-R109/R346）：`ReviewSummary.current_version_no` 缺版本时可空；`calculation_as_of` 不对外、`Stat` 不带 `gaps`，指标缺口归顶层。第4次修订（T-A225）：§7.8 结果期 `pending`+`not_yet_published` 仅适用于口径定稿后，定稿前以 §7.8.4 `no_source` 为准。第3次修订（T-G16 #349 退回 4 条）：current_version_no 可空与 current_version=null 一致；定义 calculation_as_of 类型/存放位置及成交 available_at；§7.8.4 标未定稿、不以 T-R103 草案为据；已知值闭集与客户端未知兜底分开写明。第4次修订（T-G16 #349 退回 2 条）：成交可见时点并入导入批次 committed_at；DataStatusBlock 三字段平铺于 Summary/Detail/Version 顶层。第4次修订（T-G16 第3轮）：`traded_at=null` 按 `trade_date` 北京 15:00 回退；定稿前 `n=0`。`voided_at` 时点（应按 `voided_at <= calculation_as_of` 排除）列为已知缺口，后续单修。
- T-A219 第2次修订（T-G16 #359 退回 3 条）：登记 /market/overview 只读例外；batch_id 选批规则与单一交易日收盘口径；MarketBasis 五计数逐字段映射。

- §5.1 新增 `MarketBasis`，§5.3 和 §7.3 在四个公开市场块复用同一结构。日报市场增状态块并按归档内容作只读投影。
- `/meta/enums.version` 同步为 `v0.2.11`，沿用内容 ETag 和既有枚举、错误码。
- 同版补充（T-A232）：行情五项口径见 `docs/contracts/T-A232-quote-semantics.md`，不升契约版本。
- T-A219 补充 `GET /market/overview` 的字段来源、沪深京资格池、PIT 与盘中/收盘切换、宽度比例、成交额、错误空态和虚构夹具；F25/G-02 未批准参数继续 `enabled=false`，不升版本、不新增枚举或错误码。详细实现契约见 [`docs/contracts/T-A219-market-overview.md`](contracts/T-A219-market-overview.md)。
- T-A230（2026-11-21，不升版本）：实时类工程参数逐条登记见 [`docs/contracts/T-A230-realtime-params.md`](contracts/T-A230-realtime-params.md)。
- T-A231（2026-11-21，不升版本）：补充 `/securities/{code}` 首导未完成错误口径与 `/quotes` 闭市日收盘回落 freshness 口径。
- T-A239（2026-11-23，不升版本）：在主线已合入的 RS-02（PR #429）基础上，补充同模板冷却在交易日 15:00 前、15:00 起及非交易日的起算规则。
- T-A215（2026-11-21）：§7.5 将 `/restrictions` 的目标可见性、`until`、响应投影、删除重查与 PIT 口径定稿，幂等沿用 §1.3，不新增错误码或公共枚举。
- T-A215 第2轮（2026-11-21）：统一 §7.5 与 T-A209 的 PIT 口径；明确已删除限制重复 DELETE 的 `200`、原 `removed_at` 与无事件幂等语义；补充按 `target_type` 的删除重查关联、行锁、保留与释放规则；主线尚未实现 restrictions 路由的现状改为未验证。
- T-A241（2026-11-22，不升版本）：收口 RV-03 复盘与模拟跟踪边界、RV-04 RC6 启用时保留三个未接通 gap，已触发为 `triggered`、无触发且有缺口为 `unknown`，RV-05 区分 T+1 卖出执行下界、N 日收盘观察端点与 RC1 触发时点、RV-06 `voided_at` 截止与费用快照要求；不新增枚举、原因码或错误码。RV-03/04/05/06 以本条为准，重叠条款交叉引用 PR #419（T-A238）。
- T-A233（2026-11-21，不升版本）：登记实时行情 `realtime_quotes_source=fake` 只限 test、只开读路径、不采集，`quotes_snapshot.source` 固定 `mairui`。当前主线 `GET /quotes` 仍走日线缓存，`fake` 实时读路径待接入。
- T-A238（2026-11-22）：补齐 RT-03/RT-04、MK-01/MK-03/MK-04、RS-02/RS-03/RS-04、RV-03/RV-04/RV-06 的时点、来源、冷却、风控与复盘口径，并为每个受影响入口列验收。RS-02 新增公共原因码 `SAME_TEMPLATE_COOLDOWN`（公共枚举变更），以专用码表达同模板冷却窗口。RT-04 仅引用 PR #405 的待合入语义。以上为契约要求，逐入口实现和测试仍按验收清单核实，未宣称主线已实现。
- T-A245/G-DOC-1128c（2026-11-28）：为 `/terminal`、`/today` 增加生效行情阈值，明确账户与顶层状态上卷及日盈亏口径。§7.2 列出两聚合、SSE、`/quotes`、`/portfolio` 和复盘/评估入口的逐项验收，并补记 #442 的成交可见性规则。第2次修订（#510 退回 B1）：复盘不可见成交剔除移到 §7.8.4，补 pnl_day 公式与 `excluded_trade_ids`。第3次修订：本公式基准收盘与当日价时点以 15:00 / 北京日期为准，不设额外时点门槛；补当日价判定与有出处的缺口 reason。第3次修订补：净转入拆出现金与证券转托管分项，不以 transfer_in/out 的 amount 当银证现金流。第4次修订：cash_flow 取 cash_movements 当日 deposit−withdraw；无覆盖则 null（user_input_missing），有覆盖无流水记 0。第5次修订见 G-DOC-1129a r2（#516）。
- T-M1206-TZ-CONTRACT（2026-12-06，不升版本，来源 T-M1206-TZ-SCOPE，编排者已批）。对外 `string(datetime)` 分批统一为 `+08:00` 并保留小数秒是目标口径，各入口按 §1 所列任务落地后生效。现行部分入口仍输出 `Z` 或 `+00:00`，见各节标注。冻结原文与 hash 不回写。终端与今日的 ETag 过渡为目标口径（TZ-08 落地后生效），仅计入稳定哈希的字段因格式切换而改变时，旧 ETag 首次请求返回 `200`、新响应体与新 ETag。仅 `server_time` 或 `X-Terminal-Session-Checked-At` 的格式变化不单独触发换签。详见 §1、§7.2 与 §8。

- T-M1206-580 / PR #580（2026-12-06，不升版本）：§7.5 补充 DELETE 重查中其他冷静期须在重查时仍有效的规则，以及证据不足各分支的返回方式。
- T-M1206-RT-03-ADJ-02/03（2026-12-06，不升版本，编排者已批，来源 reports/T-M1206-RT-03-ADJ.md）：§5.1 TerminalRow.quote 登记可选键 formal_close_at；§8 增「行情类发帧口径」段，明确到达交易日北京时间 17:10 不触发自动 quote 终值帧、闭市无新采集批时不产生新 quote、data_status(daily_bars) 触发 REST 重读。详见 T-A232 §2.1、§2.5。

- T-M1206-CD-03（2026-12-07，不升版本，PR #865）：补充 RS-03 同批归档、冷静期截止、原草案恢复、候选到期投影与盘中事件冻结口径。沿用既有枚举、字段和错误码。实现最终头 #865@8c26fc4d，同头 CI run 47983104495 `success`。隔离真 PG 专项 CD-03 主文件 290 例、extra 14 例、CD-02 108 例通过，三项均 `skip=0`。

### v0.2.10（2026-11-19，A2b：明确停牌的 K 线缺口与日报说明）

- §3 的 `gap_reason` 在末尾新增 `suspended`；`/meta/enums.version` 由 `v0.2.9` 更新为 `v0.2.10`，同步前后端枚举、文案及既有内容 ETag。适用读入口和验收见 §7.3。

> T-A198（2026-11-15）：前端响应差异裁定见 §9.1；同步 §7.2、§7.3、§7.7、§7.7A、§7.7B、§7.9，保持公共枚举与契约版本不变。逐入口实现验收仍待完成。
>
> T-A24：Phase 2 后续接口缺口集中在 §7.11，全部标记 `status: draft`；不表示路由已实现，也不改变现有已生效接口或门禁。
>
> O-CI1-PROFILE-CONTRACT（2026-11-12）：§7.3 因子响应的 `factor_set_version` 增加限定的 `null`，空集无真实因子集不造版本，真实因子集保留真实版本；旧消费者的必为字符串假设需同步，详见该节及 `reviews/O-CI1-PROFILE-CONTRACT.md`。
>
> S1-3（2026-11-12）承接 A-12、T-A157、T-A158 与 Notification/ST205 的文档增量，保留上述真实版本/缺口原因与四 GET provider/cache 未接限制；各处标注目标规则与实现差距。可空类型的客户端兼容影响、源资产例外及受影响任务见 [汇总](reviews/S1-3-consolidation.md)。
> T-A207（2026-11-16）：§7.3 明确 TodayAlert 的 id 升序及未合入实现出处，新增所有 severity 渲染页面的未知档位兜底与服务端顺序保留规则。
>
> T-R87c（2026-11-16）：按 T-R87 G2-09 裁定澄清 §7.11.3 T-A33(1) 补算窗口，只有遇到第 6 个开市日才出窗，D+5 之后已覆盖的休市日仍在窗口内，日历缺日不推进、不冻结；只是文字澄清，不升版本，实现归后端 T-B171。
>
> T-A214（2026-11-21）：`TerminalRow` 为 `/terminal.rows[]` 与 `/today.focus.items[]` 增加必填可空的行级 `security_type`，复用既有枚举；取证券主数据 `info.type`，缺失为 `null`，保留 `holding.security_type`。


### v0.2.9（2026-11-02，T-A10：处理前端 T-A09、T-F17、T-F18 与 review-fixes 遗留的待定项（报告 `T-A10-pending.md` P01–P21，按建议裁定采纳），并入测试 T-T23 的三项裁定；同版并入 T-A11（研究候选接口，#19–#25，版本号不升）与管理端证书遗留裁定（T-F22 遗留 1–5，#26）；**含不兼容变更**：#6（候选信号事件改为分页包装）、#11（放弃草案的请求体）、#12（`/non-executable-reasons` 默认只返回 `active`）；其余为新增字段、可空性放宽或规则写明）
> 本版不新增产品功能：只同步已定的裁定、补齐字段语义与校验顺序。不写入任何证书值。
> T-A11 只把 plan 已有的“研究候选卡”（plan 2.4 能力 2、3.1、3.3）写成接口，不加 plan 之外的功能；需要产品决定的按最保守的默认值执行，登记为 plan 第 9 节问题 66–71；T-F22 遗留的通知为默认执行（问题 74）。逐项裁定见 `reports/T-A11.md`。

| # | 项 | 决定 | 后端改动 | 前端改动 |
|---|---|---|---|---|
| 1 | 可转债持仓展示（U3 / plan 第 9 节问题 63 已定，P01） | U3 改为已定：保留原代码，标注“可转债·无行情”；无行情的持仓行 `market_value`、`pnl`、`pnl_pct` 为 `null`（**不是 0**），`weight_pct` 按成本（`qty × cost_price`）估算，`total_assets` 与 `exposure` 也计入成本估算值，顶层 `data_status` 为 `partial`；不跑策略、不出信号、不进入风控止损计算（§7.2 `/portfolio`、§5.1 `TerminalRow`） | 持仓汇总按此实现（`security_types.py` 的“未定，不实现”作废） | mock 的 `pnl=0` 改为 `null`，显示“—”与“估算” |
| 2 | 持仓行类型与估值标志（P02） | `/portfolio` 的 `positions[]` 与 `TerminalRow.holding` 加 `security_type: security_type \| null`（`null` = 不在证券主数据中，本版主要是可转债）与 `estimated: boolean`（`true` = 无行情、`weight_pct` 按成本估算）；**不新增**可转债枚举值 | 新增字段 | 计算与展示逻辑改读这两个字段；代码前缀只用于“可转债”文案 |
| 3 | `TerminalRow.holding` 可空性（P01） | `pnl`、`pnl_pct` 改为 `string(decimal) \| null`（无行情时为 `null`） | 同步 | 类型改为可空 |
| 4 | ETF 成交量单位（P03） | 不改字段：本版 ETF 与股票一样按“手”显示（1 手 = 100 份）；`volume` 原始单位仍【待 T003/T-B05】（v0.2.3 补充 #8），定后只改说明 | 无 | 无 |
| 5 | 管理端证书列表与暂停/恢复（P04–P06） | 契约不改：v0.2.6 #3 与 §7.9 已要求“管理端证书列表（只有状态）”与 pause/resume（`reason` 必填）；列表不显示证书值或任何片段；有该页后 `licences_truncated` 的提示改为链接，`licence_id` 两页互跳仍为可选 | 无（已实现） | 补页面（d26e1d3 已提交） |
| 6 | 候选信号事件（**不兼容**，P07） | `GET /candidate-signals/{id}/events` 改为 §1.2 分页 `{items, next_cursor}`，排序 `at desc, id desc`；元素 `{id, from: candidate_signal_state \| null, to: candidate_signal_state, cause: candidate_signal_event_cause, at}`（创建时 `from` 为 `null`）；**不返回** `detail`；新增枚举 `candidate_signal_event_cause`（§3），取值与后端 `candidate_signal_events.cause` 的 CHECK 一致；确认草案（drafted→confirmed）与用户忽略都用 `user` | 接口与 `/meta/enums` 输出新枚举 | 解析 `{items}`；mock 删除 `plan_confirmed`，只用 6 个取值 |
| 7 | 列表冲突（P08） | 不加 `conflict_signal_ids`：方向冲突以 `STRATEGY_CONFLICT` 原因表示（服务端对全部信号计算），列表页用 `GET /non-executable-reasons?signal_ids=` 判断；`STRATEGY_CONFLICT` 的 `evidence` 中写明对方信号 id（§6.1） | 生成该原因时写 evidence | 改按原因码判断冲突 |
| 8 | 不可执行原因带证券（P09） | `NonExecutableReason`（列表与详情）加只读 `security_code`、`name`（服务端联查信号，与 `/today.released_reasons` 一致） | 新增字段 | 去掉按 `signal_id` 逐个取信号 |
| 9 | 名单类原因的解除（P10） | `BLOCKLISTED`、`USER_MUTED` 的 `machine_checkable=true`，只能通过删除 `/restrictions` 解除；对其调用 `POST /non-executable-reasons/{id}/release` → `409 REASON_NOT_MANUALLY_RELEASABLE` | `/release` 校验 | 不显示“手动解除”，引导到名单页（已如此） |
| 10 | 跟踪统计范围（P11，plan 第 9 节问题 14 已定） | `GET /strategies/{id}/versions/{vid}/tracking` 加 `?scope=mine\|site`，默认 `mine`；`site` 只含策略级聚合（不含任何用户或个股持仓信息），只对登录用户在策略页展示；样本不足沿用 `Stat` 标注；本版不加人数阈值 | T-B27 实现参数 | 信号详情页只看 `mine`；全站在策略页 |
| 11 | 放弃草案（**不兼容**，P15） | `POST /plan-drafts/{id}/discard` 请求体改为 `{}`，删除 `note`（`plan_drafts` 无处存放，隐私从严）；旧客户端发来的 `note` 被**忽略**，不报 400 | 忽略 `note` 键 | 去掉备注输入框与 mock 中的 note |
| 12 | `/non-executable-reasons` 的 `status`（**行为写明**，架构师裁定） | `?status=` 默认值写明为 `active`，可选 `active` `released` `all`（`all` = 不按状态过滤，含 `obsolete`）；带 `signal_ids=` 或 `suggestion_id=` 时同样默认 `active` | 默认值与 `all` | **需要展示已解除原因的地方要传 `status=all`**（如信号详情的“自动重评状态”、建议卡原因列表）；只看已解除的“今日已解除”继续用 `status=released&released_since=` |
| 13 | 多信号生成草案（P12） | `POST /plan-drafts` 的 `signal_ids` 必须全部属于本人、同一 `security_code`、同一 `proposed_action`（有 `t_leg` 时 `t_leg` 也相同），否则 `400 VALIDATION_ERROR{field:"signal_ids"}`；方向相反的信号带 `STRATEGY_CONFLICT`，按已有规则 `409 SIGNAL_NOT_EXECUTABLE{reason_ids}`；来自多个实例时 `instance_id` 为 `null`；不做跨策略合成结论（plan P4） | 校验 | mock 加同向校验 |
| 14 | 整手规则（P13） | `qty_range.lot` = 买入递增单位（主板、创业板、ETF 100；科创板 1），`qty_range.min` 不低于起买量（科创板 200）；确认时按草案 `market_rule_version_id` 校验：买入/加仓 `chosen_qty ≥ 起买量` 且符合递增单位；卖出/减仓 `chosen_qty ≤ sellable_qty`，不足一手的零股只能连同全部余量一次卖出【以交易所规则为准，研究员核对】；不满足 → `400 VALIDATION_ERROR{field:"chosen_qty", issue:"lot_rule", min_buy, step}`，**不能**用 `deviation_ack` 绕过 | 确认校验（读 `config/market_rules.yaml` `lot.*`） | 按 `details` 提示；以服务端为准 |
| 15 | 已写明、不改（P14、P16–P21） | P14 重新生成见 §7.7（不建关联；原信号已失效时按 `409 INVALID_STATE_TRANSITION`）；P16 策略名经来源信号取得；P17 `/plans/{id}` 待 `/plans` 完整结构（plan 第 9 节问题 59）；P18 按 `details.from` 区分文案；P19 只有 `pending` 能放弃（§6.0）；P20 `form_started_at` 可不传（v0.2.8 #11）；P21 非契约问题 | 无 | P18 按 `details.from` 出文案 |
| 16 | 关闭注册时的判定（T-T23 裁定 1） | `registration_mode=closed` 时，**不论请求体格式是否正确**（非法 JSON、缺字段、类型错误、未知字段都算），一律先返回 `503 REGISTRATION_CLOSED`，与“注册模式最先”的判定顺序一致；实现上不能让框架的请求体校验先于模式判断 | 模式判断前置于请求体解析 | 无 |
| 17 | 导入码同步（T-T23 裁定 2） | 确认：plan 3.5A-1 第 46 行 `IMPORT_LOT_SIZE_IRREGULAR` 已由 67d123a 与 §4.1 同步，逐行一致，不改 | 无 | 无 |
| 18 | 证书设置开关的判定顺序（T-T23 裁定 3） | 维持 67d123a：`DATA_LICENCE_SETTINGS_ENABLED=false` 时 `PUT`/`PATCH /me/data-licence` 与 `POST /me/data-licence/test` → `503 MAINTENANCE`，`GET`、`DELETE` 照常。写明顺序：`PUT`/`PATCH` 的请求体格式校验（`400 VALIDATION_ERROR`）**先于** 503；`/test` 无请求体，503 先于其他判断。与注册接口顺序不同的原因：注册是公开端点，关闭时整体不可用；证书设置是登录后的局部开关，用户已登录、请求体格式错误照常提示 | 已如此实现，补测试 | 无 |
| 19 | 研究候选接口（v0.2.9 内，T-A11；T-F23 缺口 1、2、13、16） | 新增 §7.7A：`GET/POST /candidates`、`GET /candidates/{id}`、`GET /candidates/{id}/versions`（§1.2 分页，`version_no desc`）、`GET /candidates/{id}/versions/{version_no}`、`POST /candidates/{id}/versions`（`base_version_no` 乐观锁）；做决定 = 新建带 `decision` 的版本，不单设端点；没有删除，PUT/PATCH/DELETE → `405`；列表 `?status=`（多值，默认不含 `dropped`）`&security_code=&origin=&suggestion_id=`，排序 `created_at desc, id desc`；全部标 ⚖（§1.3 列表加 `/candidates*`） | T-B10 实现 | T-F23 列表、详情、版本、决定 |
| 20 | 研究候选对象（v0.2.9 内，T-A11；缺口 3、6、8、9） | `ResearchCandidate`、`ResearchCandidateSummary`、`CandidateVersion`、`CandidateCondition(Input)`、`CandidateFact`、`FitAssessment`（§7.7A）；用户填 `thesis` 与 `conditions_to_hold`（固定 `hypothesis`，须有验证日期或验证方式）；系统在每次新建版本时生成 `reasons`、`counter_evidence`（与 `CandidateSignal.counter_evidence` 同构）、`fit_assessment`，写入快照后不刷新 | 生成逻辑与快照 | 类型与展示 |
| 21 | 状态机与决定（v0.2.9 内，T-A11；缺口 4、5、11） | §6.0 加一行：continue→`researching`、watch→`watching`、drop→`dropped`；`planned` 只由系统写入（本人创建 `candidate_id` 指向该候选的计划时；本版无入口）；`dropped`、`planned` 为终态，再建版本 → `409 INVALID_STATE_TRANSITION{allowed:[]}`；`decision_reason` 自由文本 1–200 字，`decision` 非 null 时必填；候选不能直接生成计划草案 | 同上 | 决定表单 |
| 22 | 来源、重复与证券范围（v0.2.9 内，T-A11；缺口 2、12、15） | `POST` 只收 `manual`、`from_stock`、`suggestion`；`strategy_screen` → `400 VALIDATION_ERROR{issue:"not_supported"}`（`/factor/screen` 本版不定义）；引用他人或不存在的建议 → 同一个 `400{field:"suggestion_id", issue:"not_found"}`；同一证券已有 `researching`/`watching` 候选 → `409 CONFLICT{field:"security_code", existing_id}`；ETF、指数 → `400{issue:"security_type_not_supported"}`；候选信号入口按 `from_stock` | 部分唯一索引 `(user_id, security_code) WHERE status IN ('researching','watching')` | 三种入口 |
| 23 | 隐私与删除（v0.2.9 内，T-A11；缺口 7、17） | 只返回本人数据，他人 id 一律 404；系统内容只用本人证书数据与证券公开主数据，不用他人证书补齐；版本快照写本人 `user_id`、`licence_id`；为候选生成的 claims 写本人 `user_id`（不用 `user_id=null`）；本版不开放 `/claims`；plan 7.3 删除清单补 `research_candidates`、`candidate_versions`、`claim_links`（后端 T-B16 已删） | 快照与 claims 写 `user_id` | 无 |
| 24 | 通知与 SSE（v0.2.9 内，T-A11；缺口 14） | 研究候选没有通知与 SSE 事件，`notification_target_type` 不变；前端写后自行刷新 | 无 | 写后刷新 |
| 25 | 错误码与未决（v0.2.9 内，T-A11；缺口 10） | 不新增错误码；§4 `CONFLICT` 说明补研究候选的 `existing_id`；默认执行的产品问题登记为 plan 第 9 节问题 66–71 | 同上 | 文案 |
| 26 | 管理端证书遗留（v0.2.9 内，T-F22 遗留 1–5） | ① resume 幂等：已设置证书但未被管理员暂停 → `204`，状态不变，不写审计、不写事件、不发通知（与重复暂停一致）；② `GET /admin/data-licences` 排序为用户 `created_at desc, id desc`，V1 无服务端筛选参数（`?status=`、`?q=` 留待后续版本，问题 72）；③ 暂停理由与操作人不加字段，管理员在 `GET /admin/audit-logs` 查看（该接口结构未定义，问题 73）；④ 冷却不加字段：`AdminDataLicence`（经 `DataLicenceStatus`）与 `IngestLicenceStatus` 都已有 `status` 与 `paused_until`，冷却状态从这两个字段看出；⑤ 暂停、恢复成功且状态确实变化时给该用户发 `notification_kind=data_licence` 通知，正文不含理由，幂等重复调用不发（默认执行，问题 74）。见 §7.9 | resume 不再写审计（改 be607b3）；发通知 | 无（可选：通知文案） |
| 27 | 交割单、持仓、周期评估与采集状态（v0.2.9 内，T-B46/T-B47 裁定） | ① §1.2 写明：游标不透明，schema 无法表达其有效性，伪造、过期或与筛选不一致一律 `400 INVALID_CURSOR`；② `security_code`（`/horizon-assessments` 查询参数、`/trades` 查询参数与 `TradeCreate`）加格式 pattern；`/horizon-assessments` 格式合法但推断不出市场或不在证券主数据中 → `404 NOT_FOUND`；`POST /trades` 推断不出市场仍为 `400 VALIDATION_ERROR`；③ `PATCH /me/data-licence`：`tier`、`has_quant_pro` 可省略（不改）但不可为 null，`expires_on` 可为 null（清除）；`PUT` 的 `licence` 在 OpenAPI 写明 16–64 位与字符集；④ 请求体中的 decimal 字段一律是带 pattern 的字符串（`TradeCreate.qty`、`price`、`fee_total`，`/me/profile.max_single_position_pct`），不接受 JSON 数字与空串；⑤ `POST /imports` 的 multipart 字段 `snapshot_as_of` 为空串时按 null 处理；`PUT /imports/{id}/options` 的 `encoding_override`、`parser_id` 改为内联取值；⑥ `/portfolio`：持仓行字段为 `security_type`（不是 `instrument_kind`），顶层没有 `estimated`；现价取最近一个交易日的日线收盘价，没有日线才用持仓快照参考价，两者都没有的行按成本估算（`estimated=true`）；只缺行业暴露时持仓本身的 `data_status` 不降级，缺口照常列在 `gaps`；⑦ `/trades`、`/imports` 的 `?account_id=` 不是本人账户 → `404 NOT_FOUND`（与 `/portfolio` 一致）；`POST /accounts` 的 `alias`、`broker_name` 为 1–32 字，`broker_name` 必填；⑧ `/horizon-assessments` 结果落库（`symbol_horizon_assessments`，plan 3.3 新增触发 `on_demand`），`snapshot_id` 必须是 `data_snapshots` 中真实存在的 id；⑨ `/admin/ingest/status`：`leader` 可为 null（没有未过期的租约），`freshness` 为固定数据集列表，新增 `alerts[]`（告警口径见 §7.9）。默认执行的产品问题登记为 plan 第 9 节问题 75–79 | 持仓字段改名、现价来源；horizon 落库；ingest 状态；OpenAPI 收紧 | 持仓用 `security_type`；采集状态页显示 `alerts` |
| 28 | 证书冷却记录保留期、注册请求体上限（v0.2.9 内，评审 be607b3/f72b8c7/8fd9502 裁定） | ① `DELETE /me/data-licence` 时保留的冷却记录（证书指纹与删除前的 `status`、`paused_until`）：`paused_until` 为 null（删除时没有处于冷却）的记录最多保留到删除后 24 小时；契约已规定更短期限的以更短者为准；周期任务物理删除过期记录，读取时过期记录一律视为不存在（plan 7.3）；② `POST /auth/register`：请求体超过全局上限时，由中间件先返回 `413 PAYLOAD_TOO_LARGE`。这是全局规则，即使 `registration_mode=closed` 也先于 `503 REGISTRATION_CLOSED`；#16 的“一律先返回 503”只适用于未超过请求体上限的请求。用户删除时的审计清洗、`aia_maint` 维护角色、`data_snapshots` 写入方验收只涉及后端与运维，见 plan 7.3 与 3.3，不改接口 | 冷却记录清理任务；注册接口先过请求体上限 | 无 |
| 29 | 风险标记含义与 ETF 回转（v0.2.9 内，T-O11 评审裁定） | ① §3 `security_risk_flag` 写明三个值的含义：`star_st` 才是“退市风险警示”（*ST），`delisting` 是退市整理标记；取值与优先级不变；② v0.2.8 #9：ETF 类别数据源接入前，所有 ETF 的 `sellable_qty` 一律按 T+1，删除“待研究员核对 T+0 ETF”；③ 研究候选 RC4 的行业与停牌数据来源见 plan 4.2（待核实项照标）。不改字段、不改枚举 | `content.py` 中 `delisting` 文案改为“退市整理”；ETF T+0 判定以 `t0_round_trip.data_source` 非空为前提 | 风险标记文案按 ①（`star_st` = 退市风险警示，`delisting` = 退市整理） |
| 30 | 前端待定裁定（v0.2.9 内，前端待定裁定；T-A10-frontend 待定 1–9、T-F23 待定 1–7、csrf-frontend 遗留、plan 第 9 节问题 59/72） | ① `/plans`、`/alerts` 完整结构与状态机见 §7.7B，新增枚举 `plan_status`、`plan_condition_type`（问题 59 已定）；② `/admin/data-licences` V1 不加服务端筛选，`?status=&q=` 仍被忽略（问题 72 已定）；③ 候选信号创建事件 `cause=executability_check`、→`drafted` 为 `user`；`STRATEGY_CONFLICT` 的 evidence 用保留键 `signal.conflict_signal_id`；无行业归属的持仓计入 `exposure.sector` 的“未分类”且不参与 RC4；`PlanDraft` 无 `instance_id`（删去该句）；`lot_rule` 的 `min_buy`、`step` 放进 `fields[]` 元素（修正 #14 写法）；`POST /plan-drafts` 的 `400` 先于 `409`；卖出零股规则写成公式；§7.7A 补 T-F23 待定 1–7；④ CSRF 登录前白名单只有 login、register，另加 `Origin` 校验（§1.3）；⑤ 413/404/405/401/403/503/400 判定顺序写入 §1.3；默认执行的产品取舍登记为 plan 第 9 节问题 80–86 | 实现 §7.7B、两个新枚举进 `/meta/enums`、白名单与 `Origin` 校验、判定顺序（请求体解析不得先于认证与 CSRF）、事件 cause、evidence 键、“未分类”桶、lot_rule 结构 | 计划与提醒页按 §7.7B；mock 同步（白名单、顺序、400 先于 409、lot_rule 结构）；403 CSRF_FAILED 提示刷新 |
| 31 | 持仓估算、采集告警与周期评估显示（v0.2.9 内，T-B46-47 前端待定；评审 5969886） | ① `/portfolio`：§7.2 U3 一句“其他行 `estimated=false`”与 T-B46 裁定 ② 矛盾，以裁定 ②（R6）为准：顶层没有 `estimated`，在主数据中但缺现价的行同样 `estimated=true`；任一估算行或除 `exposure.sector` 外的任一缺口使 `data_status=partial`；估算行的 `gaps` 键为 `positions.convertible_bond`/`positions.unknown_security`/`positions.price`（均 `no_source`）；不加估算原因字段（问题 87）；② `/admin/ingest/status` `alerts[]`：每个 key 最多一条、按证书聚合；固定 key/level/文案表；`daily_bars.close_recon` 为固定表的唯一收窄例外（只许交易日、检查时点与计数，不带代码与用户标识，出处 t463u，见 §7.9）；14 天内到期用 `licence.expiring`；`critical` 在前、同级按固定 key 顺序；级别显示“严重”/“警告”；6 个数据集的中文显示名；不新增心跳时间字段（问题 88）；③ `/horizon-assessments` 前端“数据不足”判定：该周期有 `data_missing` 封顶且没有 `gate` 封顶；整体为 `suitable=[]` 且至少一个周期“数据不足”，否则“—”（问题 89）。不改字段、不改枚举 | `/portfolio`：现价第 1 步读库内日线收盘价；`exposure.sector` 缺口不单独降 `partial`；`cash` 等按 R6 ③ 非空；`positions.price` 的 reason 改为 `no_source`。`/admin/ingest/status`：按固定表实现 `alerts[]`（含 `heartbeat`、`licence.expiring`、排序）与 6 行 `freshness` | mock 中无现金记录账户 `data_status` 改为 `partial`；`horizonDataMissing` 排除有 gate 封顶的周期；mock 告警 key 与文案改用固定表；freshness 显示中文名 |
| 32 | 契约测试例外、冷却边界、不在主数据中的持仓估值（v0.2.9 内，T-T25） | ① 证书冷却：确认 #12/#13 与 §7.1 PUT 行的 `202` 写法不变（冷却中重复 PUT 或删除后重提同一证书 → `202` 与当前状态，不投递验证）；§7.1 DELETE 行补到期边界：到期时刻 = `paused_until`（非 null）或删除时刻 + 24 小时（null），当前时间等于到期时刻即已过期，“未到期”指早于 `paused_until`；② §7.2 `/portfolio`：T-B46 裁定 ② 的现价来源只适用于在证券主数据中的行，`security_type=null` 的行即使快照中有参考价也按成本估算（`estimated=true`，`market_value`/`pnl`/`pnl_pct` 为 null），与 U3、问题 79 一致；③ §7.7 卖出零股规则标注 T-R10 已核对（plan 2.13）。不改字段、不改枚举、不改状态码；schemathesis 例外与登记表、删除 CLI 触发器自检、`symbol_horizon_assessments.trigger` 的 CHECK 只涉及测试员与后端，见 plan 8.0、7.3、3.3 | 冷却记录按半开区间判定到期并用数据库 UTC 时间；`/portfolio` 对 `security_type=null` 的行不读快照参考价；新增迁移把 `on_demand` 加入 trigger CHECK；删除 CLI 触发器白名单自检；schemathesis.toml 与例外登记表一致；R11 #9/#10 的 schema 收紧 | 无改动（`security_type=null` 行本来就显示“不在主数据·估算”、市值“—”） |
| 33 | 证券主数据同步、对账与搜索（v0.2.9 内，T-A04） | ① 主数据来源定为**交易所公开列表**（`master_source`、`ProviderRef.provider=exchange`；plan 4.6.1）；巨潮、AKShare 只用于补缺与交叉核对，不建档、不覆盖交易所值；麦蕊代码集（`/hslt/list` ∪ `/bj/list/all` ∪ `/kc/list/all`）只用于按证书对账，不新建、不删除、不改状态；`delisted` 只认交易所终止上市名单，不从简称推断；② `/securities/search` 写明：检索走词条表（plan 4.6.3）；曾用名的拼音首字母也可搜，归入 `former_name`，`matched_text` 为曾用名原文；`vendor_unknown`（麦蕊有、交易所没有）的代码进隔离区，搜不到（plan 第 9 节问题 91）；与 `/meta/enums` 的关系与错误码写明；`SecurityHit.quote_missing` 判定写明；③ §3 新增 2 个枚举 `security_reconciliation_kind`、`security_reconciliation_source`（§3 表 84 → 86 个）；④ §7.9 新增只读 `GET /admin/securities/reconciliation`；`/admin/ingest/status.alerts` 新增 5 个 `master.*` 键；⑤ `SecurityProfile`、`/securities/{code}` 的来源说明去掉【待 T-A04】；ETF 名单端点待 T-B51 补测，补测前 ETF 不建档 | 主数据表、同步、对账、词条与搜索（plan T-B51–T-B54）；`/meta/enums` 加 2 个键；管理端接口与告警键 | 管理端对账页与告警文案（T-F25）；搜索结果显示曾用名命中、`quote_missing`（T-F26） |
| 34 | 网关 414（v0.2.9 内，T-T 复测补 414） | §4 登记 `414 URI_TOO_LONG`（nginx 在路由之前返回，信封与 413 同形，`details.max_bytes`）；§1.3 判定顺序 ① 加入 414，排在 413 之前。名称与状态码与后端 6670b10 的 OpenAPI 声明一致 | `/meta/enums.error_codes` 加 `URI_TOO_LONG`（HTTP 414；后端仍不产生此码，只是登记）；OpenAPI 已在 6670b10 声明 | 414 按通用错误处理，显示 `message` |
| 35 | 放弃或失败批次的预览行（v0.2.9 内，T-live-83a031c §8 裁定） | 批次转为 `discarded` 或 `failed` 时，同一事务删除该批次的全部预览行与解析出的未提交行级数据；批次头（含 `stats`、`file_findings`）保留，用于审计与计数；原始文件按现有留存策略处理（plan 3.5 ①，不变）。`GET /imports/{batch_id}/rows` 对这两种状态返回 `200`、`items: []`、`next_cursor: null`（不新增 410）；`errors.csv` 只有表头；对 `discarded` 批次 resolve 提示 → `409 INVALID_STATE_TRANSITION`。已有残留由每小时清理任务删除（plan 3.5、T-B56） | 状态变更事务内删行；beat 每小时清理任务；`/rows`、`errors.csv`、resolve 的行为 | 放弃或失败批次不再请求逐行预览，按批次头 `stats` 显示计数 |
| 36 | 手动刷新建议的响应（v0.2.9 内，架构师裁定；review-05d8a16 m2） | `POST /suggestions/refresh` 同步处理：请求内只用缓存重算，不做外部拉取；`200 {suggestion: Suggestion \| null, changed: boolean, superseded_id: string \| null, data_as_of}`；错误码沿用 `409 SUGGESTION_REFRESH_TOO_FREQUENT{retry_after_s}`、`409 DATA_LICENCE_UNAVAILABLE`、`503 FRESH_DATA_REQUIRED{data_as_of}` | 按此返回响应体（同步完成后再响应） | 以响应体为准；刷新后再 GET 也允许，结果一致 |
| 37 | 拟定草案时 `blocked` 信号的错误码（v0.2.9 内，T-F23 前端待定 9） | 矛盾在 §7.7：#30 写“同向但因 `STRATEGY_CONFLICT` 处于 `blocked` 时**才是** `409 SIGNAL_NOT_EXECUTABLE`”，而同一格旧句“信号状态不是 `drafted`/`released` → `409 INVALID_STATE_TRANSITION`”把全部 `blocked`（含 `STRATEGY_CONFLICT`）都划给 409 INVALID_STATE_TRANSITION；前端 mock 取了“只有 `STRATEGY_CONFLICT` 例外”的折中。**以 #30 与“仍有生效原因 → `SIGNAL_NOT_EXECUTABLE`”为准并推广**：`blocked` 是“有生效原因”的状态，不论原因码，一律 `409 SIGNAL_NOT_EXECUTABLE{reason_ids}`，`STRATEGY_CONFLICT` 不是特例；`INVALID_STATE_TRANSITION` 只用于终态信号（`confirmed` `dismissed` `expired` `invalidated` `superseded`）。旧句写于 #30 之前（当时由系统拟定草案），#30 起 →`drafted` 由用户触发，所以 `open` 也可拟定草案。完整判定顺序见 §7.7 `POST /plan-drafts`。不改字段、不改枚举 | 按 §7.7 七步顺序实现；`reason_ids` 取请求中全部信号的 `active` 原因 | mock：去掉“只有 `STRATEGY_CONFLICT` 才 409 SIGNAL_NOT_EXECUTABLE”的分支，任一 `blocked` 或有生效原因 → `SIGNAL_NOT_EXECUTABLE`；`open` 可拟定草案；不存在或他人的信号 → `400`（不是 `404`）；review-b23401a 用例改回 `SIGNAL_NOT_EXECUTABLE` |
| 38 | 采集状态的心跳字段（v0.2.9 内，T-F24 缺失项 1） | `/admin/ingest/status` 顶层新增 `heartbeat: ingest_health`（复用 §3 已有枚举，**不新增枚举**，不为 null）：与 `/health/ready.ingest` 同一判定（§7.10：Redis 不可用 → `unknown`；`ingest:paused` 存在 → `paused`；心跳键缺失、无法解析或超过 120 秒 → `stale`；否则 `ok`）。`alerts` 中的 `heartbeat` 告警只由服务端生成（leader 不为 null 且本字段为 `stale`/`unknown`），前端不自行推算告警。#31 ⑤ 不变：不返回心跳时间、`ts` 或已过秒数 | 响应加 `heartbeat`，与 `/health/ready` 共用判定函数 | 显示“采集心跳：正常/超时/已暂停/无法判断”；字段缺失或取值不认识按 `unknown` 显示；mock 的 setter 改为写这个字段 |
| 39 | `master.*` 告警文案与生成方（v0.2.9 内，T-F24 缺失项 2；T-A04 #33 ⑥） | `message` 由**服务端**按固定表生成，前端原样显示，**不按 `key` 映射文案**，遇到不认识的 `key` 也照样显示 `message`；级别显示沿用“严重”/“警告”。5 个键的文案改为面向普通用户的说法（不带代码、数量、证书或用户名）：`master.snapshot_rejected`“证券名单更新失败，暂时沿用上一版”；`master.vendor_stale_listed`“行情源仍列着已退市的证券”；`master.vendor_unknown`“行情源出现交易所名单里没有的证券，暂不收录”；`master.quote_missing`“部分证券在行情源中暂时没有数据”；`master.field_mismatch`“部分证券的名称或上市信息与其他来源不一致，待核对”。排序：仍 `critical` 在前；同级时排在 #31 ② 全部键之后，5 个键之间按上面的顺序 | 按新文案实现（T-B53） | T-F25：只显示服务端 `message`；mock 用这 5 条文案并按此排序 |
| 40 | 证书 `days_left` 为 null（v0.2.9 内，T-F24 缺失项 3） | `IngestLicenceStatus.days_left`（及 `DataLicenceStatus.days_to_expiry`）为 null **只表示用户没有填写到期日**（`expires_on` 为 null），不表示“不会过期”，也不表示“已过期”；null 不触发 `licence.expiring` 或任何到期类告警（问题 94）；排序仍为 null 在后。前端显示：null →“未填写到期日”；负数 →“已过填写的到期日”（是否失效以 `status` 为准）；0 →“今天到期”；正数 →“还剩 N 天” | 无（null 时不出 `licence.expiring`，补测试） | 按左列显示；mock 保持 null 不告警 |
| 41 | 证券接口的搜索限流与缓存头（v0.2.9 内，架构师裁定 2026-11-01；reports/T-A04-ops.md；plan 1.3、第 9 节问题 52） | ① 搜索单独限流：`GET /securities/search` 与 `GET /securities?q=` 在网关另设限额，**每客户端（按客户端 IP，与全站限速同键）5 r/s、burst 20**，与全站限速同时生效；超限返回统一错误信封 `429 RATE_LIMITED`（`details.retry_after_s`）+ `Retry-After` 头，与 §1 限速一致，不新增错误码。② `/securities/*`（含 `search`、`?q=`、`{code}` 及全部子资源）的**所有响应**（含 `304` 与错误）带 `Cache-Control: private, no-store`，覆盖 §1 条件请求行的 `private, no-cache` 与 search 原写的 `private, max-age=60`；弱 ETag / `If-None-Match` → `304` 照常。③ 不提供证券与行情数据的批量导出端点（问题 52）；现有 `errors.csv` 只含本人导入的掩码行，不受影响 | 路由层统一设 `Cache-Control`；网关新增 search 限流 zone（运维） | 不缓存 `/securities/*` 响应（不写本地存储）；429 按 `retry_after_s` 退避，搜索框输入做防抖（建议 ≥ 250 ms） |
| 42 | 补写管理端用户 PATCH 的 409 场景（v0.2.9 内，T-B150 评审；版本号不升） | 补写 `PATCH /admin/users/{id}` 的允许状态迁移、非法迁移与管理员不得改自己的 `409 INVALID_STATE_TRANSITION`，以及 §4 `details` 和判定顺序；见 §7 端点表后的说明 | `patch_user` 的 409 应当给出 `{from, to, allowed}`（当前尚未携带，属于已知缺口） | 状态迁移与前端一致；mock 的 `details` 待补齐 |
| — | `/meta/enums.version` | `"v0.2.8"` → `"v0.2.9"`；`enums` 新增 4 个键：`candidate_signal_event_cause`（T-A10）与 `research_candidate_status`、`research_candidate_origin`、`candidate_decision`（T-A11）；#30 再加 `plan_status`、`plan_condition_type`，共新增 6 个 | 同步 | `CONTRACT_VERSION` |

### v0.2.8（2026-11-02，T-A09：`/admin/ingest/status` 按证书拆分、ETF 纳入（plan 第 9 节问题 53 已定）、注册蜜罐字段、管理员暂停期间的证书 PUT 规则、`/admin/*` 不进 openapi（架构师裁定）、首页为 `/today`；**含不兼容变更**：#1（管理端响应结构）、#12–#14（证书接口在暂停期与重复 PUT 时的行为）、#15（`openapi.json` 不再含 `/admin/*`）；#4 为默认搜索结果的行为变化，结构兼容）

| # | 项 | 决定 | 后端改动 | 前端改动 |
|---|---|---|---|---|
| 1 | `/admin/ingest/status` 证书状态（**不兼容**，仅管理端） | 删除全站 `licence: {expires_on, days_left}`，改为按证书的 `licences: IngestLicenceStatus[]` 与 `licences_truncated: boolean`（§5.1、§7.9）；字段与 v0.2.6 `/admin/data-licences`、每证书令牌桶与 p0/p1/p2 队列同名同义；**不含证书值或其任何片段** | 改响应；按证书汇总调用量、队列、熔断 | `/admin/ingest` 页改为按证书的表格 |
| 2 | `AdminDataLicence` | 加 `licence_id: uuid \| null`（未设置为 `null`），与 `IngestLicenceStatus.licence_id` 对应 | 新增字段 | 可选：两页互相跳转 |
| 3 | `security_type` 加 `etf` | ETF 纳入证券公开主数据、搜索、行情、持仓与导入；**策略不对 ETF 运行**；可转债本版不纳入（v0.2.7 未决 Q3） | 枚举；主数据导入交易所 ETF 名单【待 Q2 / T-A04 补测】 | 类型联合加 `etf`；类型徽标“ETF” |
| 4 | 证券搜索（行为变化） | `types=` 默认由 `stock,cdr` 改为 `stock,cdr,etf`；同层排序 `stock` > `cdr` > `etf` > `index`；默认仍不含指数 | 改默认值与排序 | 结果中显示 ETF 徽标；只要股票时传 `types=stock,cdr` |
| 5 | 证券资料 | ETF：`board`、`list_date_basis`、`risk_flag`、股本、`industry` 为 `null`，`concepts` 为 `[]`，不计入缺失、不出 gap（§5.1） | 同步 | 不显示这些栏位 |
| 6 | 个股数据 | ETF 的 financials、fund-flows、factors、announcements：`200`、空 `items`、`data_status:"unavailable"`、`gaps[].reason="not_applicable"`；指数保持 `no_source` 不变 | 同步 | 显示“ETF 不适用” |
| 7 | `gap_reason` 加 `not_applicable` | 该证券类型没有此类数据（本版只用于 ETF） | 枚举 | 文案 |
| 8 | 行情 | ETF 的 `/quotes`、`/bars`、`/terminal`、`/today` 行与股票同口径；价格保留 3 位小数【待 T003 补测：麦蕊 ETF 实时与日 K、复权口径】 | 采集范围含 ETF 持仓与自选 | 价格按 3 位小数显示 |
| 9 | 持仓与导入 | ETF 成交可导入、手工录入、重建持仓；整手 100 份；`sellable_qty` 按 T+1（v0.2.9 内，T-O11 评审裁定：ETF 类别数据源接入前所有 ETF 一律 T+1，plan 2.13）；可转债行仍按 `IMPORT_UNKNOWN_SECURITY` | 同步 | 无 |
| 10 | 策略实例 | ETF 不能建实例：`scope="security"` 且为 ETF → `422 INSTANCE_SCOPE_INVALID{scope, security_code, security_type:"etf", issue:"security_type_not_supported"}`（复用错误码，详情加三个键）；`account`/`watch_group` 范围运行时跳过 ETF；分类器 HG1 已对非股票判 0 分，规则不变，不产生 `proposed`；H-01 不挂到 ETF 持仓（§6.0A 第 8 条） | 校验与运行范围 | 个股页对 ETF 隐藏“建策略实例”，或按 422 提示 |
| 11 | 注册蜜罐（架构师裁定） | `POST /auth/register` 加可选字段 `website`（隐藏，须为空或不传）与 `form_started_at`（int，毫秒）；命中时返回与正常注册相同的状态码和响应体，不建用户，审计 `auth.register_honeypot`（不记表单内容），仍计入 IP 限速；两字段不触发 `extra=forbid` 的 400（§7.1） | 改注册体与判定 | 注册页加隐藏输入与表单渲染时间 |
| 12 | 暂停期 PUT（**行为定义**，架构师裁定） | 管理员暂停按用户记录；暂停期间 `PUT /me/data-licence` → `202`，`status` 仍为 `paused_by_admin`，不验证；DELETE 后再 PUT 也不解除；只有管理员 resume 解除（§7.1、§7.9） | 暂停记录与证书行分离 | 暂停状态下的提示文案 |
| 13 | 重复 PUT 同一证书（**行为定义**） | 不清除 `quota_exceeded`、`ip_limited` 和 `paused_until`；返回 `202` 与当前状态，到期前不验证。**补充（架构师裁定）**：删除后重新提交也不能跳过冷却——处于 `quota_exceeded`、`ip_limited`，或 `active` 但 `paused_until` 未到期时 DELETE，再于 `paused_until` 到期前 PUT **同一证书**，恢复删除前的 `status` 与 `paused_until`，返回 `202`，到期前不验证；是否同一证书由服务端按带密钥的证书指纹（HMAC）判定，不存明文；换成不同证书照常验证（§7.1） | 判定；删除后重新提交的冷却保持由 T-B04a-x 实现 | 无 |
| 14 | 暂停期测试与恢复 | 暂停期间 `POST /me/data-licence/test` → `409 DATA_LICENCE_UNAVAILABLE{status:"paused_by_admin"}`；resume 时证书已删除 → `not_set` | 同步 | 暂停时禁用“测试”按钮 |
| 15 | `/admin/*` 不进 openapi（**不兼容**，仅工具链） | `include_in_schema=False`；契约优先；管理端由契约测试验证（§1.3、§9） | 已如此实现，补契约测试 | 管理端类型按契约手写，不从 openapi 生成 |
| 16 | 首页 | 前端首页为 `/today`（今日关注），`/` 重定向到 `/today`；`/terminal` 为交易终端（plan 2.4） | 无 | 改根路由重定向 |
| 17 | v0.2.8 补充裁定（**架构师裁定**，版本号不变） | ① §4.1 `IMPORT_LOT_SIZE_IRREGULAR` 与 plan 3.5A-1 同步（ETF 按 100 份整数倍）；② `INSTANCE_SCOPE_INVALID` 加 `issue:"unknown_security"`：`scope="security"` 且代码不在证券主数据中 → `422 INSTANCE_SCOPE_INVALID{scope, security_code, issue:"unknown_security"}`（§4、§6.0A 第 8 条）；③ 证书设置开关 `DATA_LICENCE_SETTINGS_ENABLED=false`（生产默认）时 `PUT`/`PATCH /me/data-licence` 与 `POST /me/data-licence/test` → `503 MAINTENANCE`，`GET`、`DELETE` 照常（§7.1）；④ #13 补充：删除后重新提交同一证书不能跳过冷却；⑤ 管理员重复暂停幂等：已暂停时再次 pause（不论证书是否已删除）→ `204`，不返回 409（§7.9）；⑥ plan 7.3 补 T-B16 匿名化细则 | ② 校验；③ 已如此实现；④ T-B04a-x；⑤ 改 pause 判定；⑥ T-B16 | ③ 收到 503 `MAINTENANCE` 时显示“设置暂未开放”并禁用提交与测试；② 按 `issue` 提示“证券代码不存在” |
| — | `/meta/enums.version` | `"v0.2.7"` → `"v0.2.8"` | 同步 | `CONTRACT_VERSION` |

**v0.2.8 未决问题**（同步 plan 第 9 节问题 61–65；均有默认，未否决即按默认执行）

| # | plan 第 9 节 | 问题 | 默认（未否决即按此实现） | 需要谁定 |
|---|---|---|---|---|
| U1 | 61 | 跨境、债券、黄金、货币等 ETF 实行 T+0，`sellable_qty` 与 `T1_NOT_SELLABLE` 如何处理 | 一律按 T+1 计算（偏保守，只可能少算可卖数量） | 研究员核对品种清单 |
| U2 | 62 | ETF 名单来源；麦蕊 ETF 实时、日 K、复权是否可用 | 名单只用交易所公开基金列表；取不到行情时按 §1.1 降级 | T003 / T-A04 补测 |
| U3 | 63 | 交割单中的可转债按 `import_as_is` 导入后，持仓如何展示（无主数据、无行情） | ~~本版不变：按原代码显示，无行情~~ **【已定 2026-11-02，v0.2.9 #1–#3】**：标注“可转债·无行情”，`market_value`/`pnl`/`pnl_pct` 为 `null`，`weight_pct` 按成本估算并带 `estimated:true` | 编排者（已定） |
| U4 | 64 | 各档位麦蕊日额度（`IngestLicenceStatus.daily_limit`） | 只有钻石版过期后有值（`diamond_after_expiry_per_day`），其余为 `null` | T003 补测 |
| U5 | 65 | 指数的财务、资金流是否也改用 `not_applicable` | 不改，保持 `no_source`（避免对已上线行为做不兼容修改） | 架构师（下一轮） |

### v0.2.7（2026-11-02，T-A08：补齐策略列表 `risk_level`、策略实例列表与状态机、个股数据接口、周 K 口径、`/today` 的提醒、计划触发与数据缺口；证券公开主数据范围按用户 2026-11-02 决定（Q1）；**无不兼容变更**：只新增端点、字段和枚举值；`/securities?q=` 保留为别名）
> 本版不新增任何与荐股、评级、目标价相关的字段或文案；不写入任何证书值。标【待 T003 补测】【待补测】的数值或映射须等实测结果出来才能定稿。

| # | 项 | 决定 | 后端改动 | 前端改动 |
|---|---|---|---|---|
| 1 | `/strategies` 风险等级 | 列表元素和版本详情加 `risk_level: card_risk_level`（取当前版本关联 L1 卡片的值；未关联卡片时为 `normal`；派生版本继承母版本）；列表加筛选 `?risk_level=` | 查询时 join 卡片版本 | 列表徽标；启用开关旁的固定风险说明改为读列表字段（不再单独请求卡片） |
| 2 | 策略实例对象 | 定义 `StrategyInstance` 完整结构（§5.1）；`origin` 新增 `system`（H-01 一类系统挂载）；新增字段 `horizon`、`paused_by`、`pause_reason_code`、`paused_until`、`updated_at`、`archived_at` | `strategy_instances` 加列；`origin` 约束加 `system` | 用完整类型替换“最小字段” |
| 3 | 策略实例列表 | `GET /strategy-instances`：筛选（`status` 可多值，默认 `proposed,active,paused`）、§1.2 游标分页、`order: instance_sort` | 新增查询与索引 | 列表页筛选和排序 |
| 4 | 实例状态机 | §6.0A：明确 confirm/pause/resume/archive 的合法转换、请求体、幂等（目标态即当前态时返回 200 且不写事件）、`409 INVALID_STATE_TRANSITION{from,to,allowed}`；`origin=system` 的实例不能由用户归档；`/events` 元素结构 | 行锁 + 事件表 | 按 `allowed` 显示可用按钮；mock 改为幂等 |
| 5 | 证券搜索 | 新增 `GET /securities/search`：代码、简称、拼音首字母、曾用名、旧代码、模糊（pg_trgm）；分层排序；`/securities?q=` 保留为别名，结构不变 | `pg_trgm`、`name_initials`、历史表 | 搜索框改用新端点，展示 `match_kind` |
| 6 | 证券资料 | 新增 `GET /securities/{code}`（`SecurityProfile`）：证券公开主数据（全站一份，范围见 #19）+ 本人证书取到的行业、概念、股本 | 新增 | 字段改名（见 T-A08 报告分歧表） |
| 7 | 财务 | 新增 `GET /securities/{code}/financials` | 新增 | 增加 `report_period`、`announce_date` 展示 |
| 8 | 资金流 | 新增 `GET /securities/{code}/fund-flows` | 新增 | 分档净额允许为 null |
| 9 | 因子 | 新增 `GET /securities/{code}/factors`（只有全市场排名，**没有**行业内分位） | 新增 | 删除行业分位列 |
| 10 | 公告 | 新增 `GET /securities/{code}/announcements`：只给元数据和外链，不给正文和摘要 | 新增 + URL 白名单 | 外链只用 `url`，为 null 时不显示链接 |
| 11 | 板块资金 | 新增 `GET /market/sector-flows`：盘后数据，每日更新一次 | 新增 | `sector_id`→`sector_code`；停止 60 秒轮询 |
| 12 | 周 K 口径 | §6.2：`freq=w` 由日线按自然周聚合、`t` 为该周最后一个有成交的交易日、未收盘周 `is_final=false`、复权同日线；`Bar` 加 `is_final`，bars 响应加 `adjust_as_of` | 聚合实现 | `adjust_as_of` 变化时整段重载 |
| 13 | 共享对象 | 新增 `ProviderRef`、`SecurityHit`、`SecurityProfile`、`FinancialPeriod`、`FundFlowDay`、`FactorValue`、`Announcement`、`SectorFlow`、`StrategyInstance`、`TodayAlert`、`TodayPlanTrigger`、`TodayDataGap`、`RiskEvent` | 同步 | 同步类型 |
| 14 | 枚举 | 新增 `security_type` `board` `listing_status` `security_risk_flag` `security_match_kind` `report_period` `factor_category` `announcement_category` `sector_kind` `industry_taxonomy` `instance_origin` `instance_event_kind` `instance_sort` `sector_sort` `alert_origin` `alert_status` `plan_condition_kind` `data_gap_scope`（共 18 个）；`data_provider` 加 `exchange` | `/meta/enums` 同步 | 文案 |
| 15 | 读接口与证书 | 本版所有个股/板块**读**接口不返回 `409 DATA_LICENCE_UNAVAILABLE`，按 §1.1 只降级 `data_status` 并给 `data_licence_unavailable` gap；缓存未命中返回 `pending` 并按本人证书入队 | 按证书判定 | 横幅沿用 T-F22 |
| 16 | `/today` | 新增 `alerts`、`plan_triggers`、`data_gaps` 三块和顶层 `evidence[]`；`risk_flags` 元素加 `risk_event_id`；写明 8 个列表的“查看全部”去向 | T-B13 聚合 | T-F08 新增三块 |
| 17 | 列表补参（T-F17/T-F18） | `GET /candidate-signals` 元素即完整 `CandidateSignal`；`/non-executable-reasons` 加 `released_since`；`GET /plan-drafts` 加 `?status=&security_code=&signal_id=`，`PlanDraft` 加 `created_at`；`stale` 草案的重新生成就是用原 `signal_ids` 再 `POST /plan-drafts` | 同步 | 同步 |
| 18 | 风控事件 | `GET /risk-controls/events` 定义元素 `RiskEvent` 与参数 | 新增 | `/risk-controls` 页加“事件”页签 |
| 19 | 证券公开主数据范围（Q1，**用户已定 2026-11-02**；plan 2.1B 例外、第 9 节问题 51） | 只有交易所公开信息全站共享：**代码、简称、拼音、曾用名、交易所、板块、上市日、状态、风险警示**（`type`、`code_history`、`delist_date`、`list_date_basis` 分别是代码、上市日、状态的组成部分）。行业、概念、股本等仍按本人证书各取。公开信息的确切来源（交易所公开列表，或用管理员本人证书拉取）【待 Q2 / T-A04 补测】；**确认前不得用他人（含管理员）的证书为其他用户取数**，只用交易所公开列表。草案中的 `full_name` 不在上述范围内，**不收录** | 主数据表只存上述字段 | 不展示全称 |
| 20 | 通读修正（不改语义） | §1“证券简称”规则补 `security_code` 可为 null 时的例外；§3 `data_provider` 说明补 `ProviderRef.provider`；§4 `IMMUTABLE_RESOURCE` 补“已归档的策略实例”；§5.1 `Bar.t` 周线口径指向 §6.2；§6.0 实例行改为与 §6.0A 一致；§7.2 `/trades/{id}/void` 行多出一列（4 格放进 3 列表），合并为 3 列；§7.3 `/today` “到对应列表接口查看”改为指向去向表；§7.5 `/risk-controls/events`、实例 pause/resume/archive、`/events` 由“风控事件”“状态跃迁”“实例事件”改为完整定义；§9 v0.2.6 验收中的版本断言注明 v0.2.7 起的取值 | — | — |
| — | `/meta/enums.version` | `"v0.2.6"` → `"v0.2.7"` | 同步 | `CONTRACT_VERSION` |

**v0.2.7 未决问题**（同步 plan 第 9 节问题 51–60；Q2–Q10：编排者 2026-11-02 定为按默认执行，Q3 改定见该行；Q2、Q8、Q10 补测后复核）

| # | plan 第 9 节 | 问题 | 默认（未否决即按此实现） | 需要谁定 |
|---|---|---|---|---|
| Q1 | 51 | 证券公开主数据是否全站一份（plan 2.1B 原写“证券列表……也按证书各取一份”） | **已定（架构师 T-A08，2026-11-02）**：见上表 #19；来源【待 Q2 / T-A04 补测】，确认前不得用他人证书 | — |
| Q2 | 52 | 交易所公开证券列表能否展示、能否再分发（T007 §4）；连同 Q1 的来源（交易所公开列表或管理员本人证书） | 只展示 Q1 所列公开字段，加 `attribution` 注明来源；来源确认前只用交易所公开列表 | 用户（合规）；T-A04 补测 |
| Q3 | 53 | ETF、可转债是否纳入 `security_type` 和搜索 | **已定（编排者，2026-11-02）**：ETF 纳入 `security_type`、搜索与持仓（交割单可能含 ETF 成交），策略不对 ETF 运行；可转债本版不纳入。枚举与各接口的同步**已在 v0.2.8 完成**（T-A09，见 v0.2.8 #3–#10） | — |
| Q4 | 54 | 因子的行业内分位：麦蕊没有直接提供，自行计算需要定义行业口径和最小样本数 | 不提供，只给全市场排名 | 研究员 |
| Q5 | 55 | 实例归档时，其已开放的候选信号如何处理（继续有效直到过期，还是置为 `invalidated`） | 暂不变更状态，信号自然过期 | 架构师 + 研究员 |
| Q6 | 56 | 搜索默认是否包含指数 | 不包含，需要时传 `types=` | 前端 + 产品 |
| Q7 | 57 | 实例数量是否受权益上限约束（`ENTITLEMENT_LIMIT_REACHED`） | 本版不加；如需加，confirm/resume 时检查 | 架构师（2.9 权益） |
| Q8 | 58 | 复权 `f` 与 `fr` 的区别、前复权基准日如何取得 | 先按 `f` 实现，`adjust_as_of` 来源待补测 | T003 补测 |
| Q9 | 59 | `/alerts`、`/plans` 的完整结构仍未定义（T-F06/T-F07 卡在这里）；`/today` 的“查看全部”指向这两个页面 | `TodayAlert`、`TodayPlanTrigger` 先作为这两个接口元素的子集，结构定义时必须兼容 | 架构师（T-A09 未处理，顺延下一轮） |
| Q10 | 60 | 板块资金的 `industry` 用哪套行业分类；资金流分档阈值、因子单位等 | 标【待 T003 补测】 | T003 补测 |

### v0.2.6（2026-11-02，T-A07：每用户自用麦蕊证书（用户已定，plan 2.1B、第 9 节问题 49–50）；并入 T006e 架构裁定；**含不兼容变更**：`HorizonCap.kind` 删 `requires`、加 `gate`）
> 证书值**永不出现在任何响应、错误体、SSE、通知或日志中**（也没有末几位或指纹）。示例与测试夹具一律使用运行时生成的虚构值。

| # | 项 | 决定 | 后端改动 | 前端改动 |
|---|---|---|---|---|
| 1 | 每用户证书 | 每位用户只用自己的麦蕊证书取数；默认不跨用户共享（`data_sharing.mode=per_licence`；`shared_cache`【待麦蕊书面确认】，禁用）；**不回退**到他人或管理员证书 | `user_data_licences`（HPKE 密文，只有 `ingest` 能解密）、每证书令牌桶与队列、`source_licence_id` | — |
| 2 | 端点 | 新增 `GET/PUT/PATCH/DELETE /me/data-licence`、`POST /me/data-licence/test`（7.1） | 新增 | “设置 → 数据证书”页：密码型输入、提交后清空、永不回显 |
| 3 | 管理端 | 新增 `GET /admin/data-licences`、`POST /admin/data-licences/{user_id}/pause` · `/resume`（7.9）；`/admin/ingest/status` 的 `budget` 改为全进程合计 | 新增 | 管理端证书列表（只有状态） |
| 4 | 共享对象 | 新增 `DataLicenceStatus`、`AdminDataLicence`；`Me` 加 `data_licence_status` | 新增 | 状态徽标、横幅 |
| 5 | 枚举 | 新增 `data_licence_status`、`data_licence_tier`；`notification_kind` 加 `data_licence`；`gap_reason` 加 `data_licence_unavailable` | 同步 | 文案 |
| 6 | 错误码 | 新增 `409 DATA_LICENCE_IN_USE`、`409 DATA_LICENCE_NOT_SET`、`409 DATA_LICENCE_UNAVAILABLE` | 新增 | 提示 |
| 7 | SSE | 新增事件 `data_licence` | 新增 | 实时刷新状态 |
| 8 | 数据状态 | 本人证书不可用时，行情接口不报错，`data_status` 为 `stale`/`unavailable`、`gaps[].reason="data_licence_unavailable"`；需要触发拉取的写操作返回 `409 DATA_LICENCE_UNAVAILABLE` | 按证书判定 | 横幅“你的数据证书不可用” |
| 9 | T006e 裁定 1 | `hints[]` 与分数无关：周期已被 `IT0`（无底仓）判 0 分时，`experience=novice` 仍给出 `IT0C` 提示 | 分类器 | — |
| 10 | T006e 裁定 2 | `HorizonCap.kind` 改为 `"gate" \| "data_missing"`：HG1–HG6 → `gate`（`rule_id` 为 `HGn`，判 0 分的记 `cap: 0`）；`LG0`/`LG0B` 的 `else_cap` → `data_missing`（`rule_id` 为规则 ID，架构师归类）；`IT0` 的 `else_score: 0` 是分数，不进 `caps`；删 `requires` | 分类器输出 | 封顶说明按 `kind` 显示 |
| 11 | T006e 裁定 3 | 卡片 `fit`：画像不匹配**不降低** `confidence`（置信度只反映信号证据），只给 `warnings[]`/提示文字；相关画像字段未填写时不提示 | 建议生成 | — |
| 12 | T006e 裁定 4（编排者决定） | `risk_level: high` 的模板（如 S-03）手动启用**不需要逐项确认**，前端在启用开关旁固定展示风险说明（plan 2.5.0A ⑫）；`POST /strategy-instances` 本来没有确认字段，不变 | 无 | 启用开关旁固定文案，不弹窗 |
| — | `/meta/enums.version` | `"v0.2.5"` → `"v0.2.6"` | 同步 | `CONTRACT_VERSION` |

### v0.2.5（2026-11-02，T-A06；用户决定：仅朋友间私下使用、非商业；**不做风险测评、不做同意流程**；**含不兼容变更（删除端点、表与错误码）**）
> 本节列出的项一律**作废**，以本节为准；下文 v0.2.4 及更早的变更记录保留原文只作历史，凡与本节冲突的条目视为作废（条目首列已标 ~~作废~~ 的除外不再逐条修改）。plan 第 9 节问题 43–48。

**A. 作废清单**

| 类别 | 作废项（来源） | 替代 |
|---|---|---|
| 表 | `consents`（v0.2.3 #26、v0.2.4 #4）、`legal_documents` 与停用记录表 `legal_document_events`（v0.2.4 #3）、`questionnaires`、`risk_assessments`（v0.2.4 #6）；`user_profiles.assessment_id`、`user_profiles.questionnaire_version`（v0.2.4 #7）；`strategy_instances.fit_ack`（v0.2.3） | 无。已建的由新迁移删除（plan 3.3） |
| 端点 | `GET /meta/consent-docs`；`GET /legal/{doc_key}`、`/legal/{doc_key}/versions`、`/legal/{doc_key}/{version}`；`POST /me/consents`；`GET /me/risk-assessment/questionnaire`；`GET /me/risk-assessment`、`GET /me/risk-assessments`；`POST /me/risk-assessment`（v0.2.3 #26，v0.2.4 #3、#4、#6）；`DELETE /me`（plan 原 7.3，契约未定义，一并不做） | 无；账号删除由管理员手动处理 |
| 请求/响应字段 | `POST /auth/register` 的 `agreements`（v0.2.4 #2）；`Me.consents`、`Me.risk_assessment` 与 `RiskAssessmentSummary`（v0.2.4 #5、#6）；`/me/profile` 的 `assessment_id`（请求）、`questionnaire_version`（响应）与 `exceeds_assessment` 校验（v0.2.4 #7）；`POST /strategy-instances` 的 `fit_ack`（v0.2.3）；`POST /me/consents` 的 `content_sha256`/`action`/`ui_surface`/`presentation`；`doc_versions`、`needs_reconsent`、`current_version`、`"unversioned"` | 注册：提交即视为已知悉固定免责提示；旧客户端仍发 `agreements` 时**服务端忽略**（不报错、不记录）。画像字段全部选填 |
| 错误码 | `403 CONSENT_REQUIRED`（含 `details.required`，v0.2.4 #8）；`422 STRATEGY_FIT_ACK_REQUIRED`（含 `ack_allowed`、`blocking_rule_ids`，v0.2.4 #9）；`409 VERSION_CONFLICT` 中“问卷版本不是当前版本”的用法；`400 VALIDATION_ERROR` 的 `issue: "exceeds_assessment"`、`understanding_required` | 不适配只进 `warnings[]` / `hints[]` |
| 门槛 | §1.3 ⚖ 合规门槛（有效测评 + `signal_risk_disclosure` 同意）；`POST /imports`、`POST /trades` 的 `sensitive_financial_info` 门槛（v0.2.4 #13 后半） | ⚖ 只作为“建议类输出”标记：前端在其输出旁展示固定免责提示，服务端不拦截 |
| 枚举 | `consent_key`、`legal_doc_key`、`consent_presentation`、`assessment_status`（v0.2.4 新增）；`reason_code` 中的 `PROFILE_OR_CONSENT_MISSING`（23 → 22 个） | 无 |
| 配置键 | `config/auth.yaml` 的 `consents.doc_versions`（7c62f59，v0.2.4 已移出）；研究员 `risk_questionnaire.yaml`（全部键）；分类器中画像类规则的 `else_cap`（`SH0`、`SH0B`、`SH0C`、`IT0B`、`IT0C`） | 分类器 1.2.0 规则键 `mode: hint` |
| 工具 | 文书/问卷发布 CLI 与哈希/指纹/版本级别校验（v0.2.4 #15，versioning.md §3、§6） | 无 |
| 待确认问题 | plan 第 9 节问题 38–42；问题 37 方案 A（新手封顶） | 问题 43–48 |

**B. 新增或修改**

| # | 项 | 决定 | 后端改动 | 前端改动 |
|---|---|---|---|---|
| 1 | 固定免责提示 | 文案以 `docs/strategies/compliance/disclaimer.md`（1.0）为准：“本工具仅供个人研究参考，不构成投资建议。候选信号由规则自动生成，数据可能延迟或出错，盈亏自负。”；页面底部、候选信号卡、行动计划卡固定展示；不需要勾选、不记录 | 无 | `RiskDisclosure` 组件用该文案（逐字一致）；注册页展示同一文案 |
| 2 | 周期分类器 1.2.0（`version_no: 3`） | 画像类 `requires` 规则改为 `mode: hint`：画像未填写 → 不封顶、不提示；已填写且不满足 → 只进 `hints[]`，不改分数、不进 `caps[]`、不影响 `suitable`。`SH0C`/`IT0C` 只在自报 `experience=novice` 时提示 | 规则加载支持 `mode`；新版本行不可变；1.1.0 保留 | 显示 `hints[]` |
| 3 | `/horizon-assessments` | 响应加 `hints: HorizonHint[]`（永不为 null）；去掉“用户覆盖周期须带 `fit_ack`” | 同上 | 类型 |
| 4 | `POST /strategy-instances` | 删 `fit_ack`；I3 只校验模板 `horizons`（`STRATEGY_HORIZON_MISMATCH`）；周期不适合或画像低于卡片 `fit` 下限 → 正常 201，`warnings[]` 给出中文说明 | 删 fit_ack 校验 | 删确认对话框，改为显示 warnings |
| 5 | `Me` | `{id, username, display_name, role, status, entitlements}` | 删字段 | 类型；删 `/onboarding` 跳转（保留 `/account-status`） |
| 6 | `/me/profile` | 请求/响应不再有 `assessment_id`、`questionnaire_version`；`effort`、`risk_tolerance`、`experience` 用户自报、可为 null | 删校验与列 | 画像页改为普通选填表单 |
| 7 | 更换 LLM 供应商 | 只发站内通知（`notification_kind=system`），不要求重新同意 | 运维流程 | 无 |
| — | `/meta/enums.version` | `"v0.2.4"` → `"v0.2.5"`；删除 A 表所列枚举与原因码 | 同步 | `CONTRACT_VERSION` |

### v0.2.4（2026-11-01，T-A05；合入研究员 T-B15 的 `docs/strategies/compliance/`（问卷、文书版本规则）与前端评审 T-F02 §4 D1–D7；**含不兼容变更**：注册 `agreements` 的 `risk_disclosure` 改为 `signal_risk_disclosure`，`POST /me/consents` 必须带 `content_sha256`，`/meta/registration` 不再返回 `doc_versions`，`Me.risk_assessment` 结构改变，`POST /me/risk-assessment` 响应改为 `RiskAssessment` 且返回 201）
> 为什么单独升版本而不并入 v0.2.3：后端尚未同步 v0.2.3，但本次新增 3 张表、8 个端点并改了已发布字段的取值与必填项，不是“只加可选字段”，并入会让 v0.2.3 失去意义。
| # | 项 | 决定 | 后端改动 | 前端改动 |
|---|---|---|---|---|
| 1 | 同意项键名（RQ 待办 1、V 待办 1） | 新枚举 `consent_key` = `terms` `privacy` `signal_risk_disclosure` `sensitive_financial_info`；`legal_doc_key` = `consent_key` + `site_risk_notice`（只展示，不需同意）。免责声明并入 `terms`，不单列。`email_notification` 只在库里，不出现在契约 | 新迁移改 `consents.kind` CHECK 并改写旧值（plan 3.3） | 用 `consent_key` |
| 2 | 注册 `agreements`（D2） | 必须包含 `terms`、`privacy`、`signal_risk_disclosure`（原 `risk_disclosure` 作废，T-B03 现实现需改），可另含 `sensitive_financial_info`；其他值 → 400。`apply_note` ≤ 200（原 ≤ 500）；`display_name` 1–32；保留用户名 → 400 | 改校验 | 注册页勾选项 |
| 3 | 文书版本来源（V 待办 4） | 当前版本来自新表 `legal_documents`（只插入），取代 v0.2.3 #26 的 `config/auth.yaml consents.doc_versions`；无已发布版本时为 `"unversioned"`，只允许 `closed` 模式。新增 `GET /meta/consent-docs`、`GET /legal/{doc_key}`、`GET /legal/{doc_key}/versions`、`GET /legal/{doc_key}/{version}`（D4） | 建表 + 触发器 + 发布脚本 + 端点；删 auth.yaml 的 `consents` 段 | 同意弹窗从 `/meta/consent-docs` 取版本和链接 |
| 4 | `POST /me/consents`（V 待办 2） | 请求体加 `content_sha256`、`action`（`grant`/`withdraw`，默认 grant）、`ui_surface`、`presentation: consent_presentation`；`version`、`content_sha256` 与当前版本不符 → 400；服务端记录 channel、IP/UA 哈希、时间 | consents 扩列（plan 3.3） | 提交时带哈希 |
| 5 | `Me.consents`（V 待办 3） | 每个 `consent_key` 都有一项：`{version \| null, accepted_at \| null, current_version, needs_reconsent}`；`needs_reconsent` 按 versioning.md §2 判定（MAJOR 变化或已撤回；`"unversioned"` 视为 MAJOR 0） | 计算 | 据此弹出重新同意 |
| 6 | 风险测评端点（RQ 待办 2、3、6、7、8，D2、D4） | 新增 `GET /me/risk-assessment/questionnaire`（不含分值）、`GET /me/risk-assessment`（最近一次 + 状态）、`GET /me/risk-assessments`（历史）；`POST /me/risk-assessment` 请求体加 `questionnaire_version`（不符 → 409 `VERSION_CONFLICT`）、可选 `started_at`、`client_duration_s`；`choice` 暂为 string（以后有多选再改数组）；K4 答错 → 400 `details.reason="understanding_required"`；24 小时内超过 3 次 → 429；响应 `201 RiskAssessment`。`trade_count_12m` 由服务端从成交记录算，不由客户端提交 | 按 `risk_questionnaire.yaml` 实现计分；新表 `questionnaires`、`risk_assessments`（只插入） | `/onboarding` 测评页 |
| 7 | 画像与测评（RQ 待办 5） | 测评只给出建议值，用户确认后 `PUT /me/profile`（带 `assessment_id`）写入新画像版本；`risk_tolerance`、`experience`、`effort` 可为 null（未测评）；**【待用户确认】** 超过测评上限 → 400 `issue: exceeds_assessment`、`max_allowed`（plan 第 9 节问题 38）。无画像 → `GET` 404；`max_single_position_pct` 5–50、最多 2 位小数（D2） | 校验 | 画像页显示上限 |
| 8 | `CONSENT_REQUIRED.required`（RQ 待办 4） | 取值为 `consent_key` 或 `"risk_assessment"`（没有有效测评，含过期超过宽限期） | 门槛判定 | 按 `required` 跳转 `/onboarding` |
| 9 | `STRATEGY_FIT_ACK_REQUIRED.details` | 加 `ack_allowed: boolean`、`blocking_rule_ids: string[]`；**【待用户确认】**（问题 39）`no_loss_tolerance` 用户的 short/intraday_t、HG1–HG6 与 `data_missing` 封顶 `ack_allowed=false` | 判定 | 不可确认时不显示确认按钮 |
| 10 | `DimensionCell` 笔误（D1） | `exit_hits`、`exit_total` 与 `rules_*` 属于同一对象（v0.2.3 文字中多了一个 `}`），结构不变 | — | 按同一对象解析 |
| 11 | 导入提示的处理选项（D3） | §4.1 新增“处理选项”表，逐码给出 `resolution_choices`（第一个为默认）与覆盖类选项；resolve 只要求 `resolution_choices` 非空，不限 `needs_action`；覆盖类 `reason` 必填（≤ 200） | 按表生成 | 按表渲染 |
| 12 | 管理端用户与成交结构（D5） | 定义 `AdminUser`、`Trade`、`TradeCreate`、`ImportBatchSummary`；新增 `POST /trades/{id}/void`；PATCH `/admin/users/{id}` 在 `rejected`、`disabled`、`disabled→approved` 时 `reason` 必填 | 按结构返回 | 按结构渲染 |
| 13 | CSRF 与敏感信息门槛（D6） | CSRF 为双提交，以 Cookie 为准；`sensitive_financial_info` 门槛改为 `POST /imports`、`POST /trades`（`POST /accounts` 不再要求，修正 v0.2.3 #26） | 改门槛范围 | — |
| 14 | `/portfolio?account_id=`（D7） | `account_id` 可选，不传时合并全部账户 | 加参数 | 账户切换 |
| 15 | 文书与问卷发布（V 待办 4–6） | 发布脚本校验哈希、版本号递增、变更级别与清单一致、MAJOR 需 `review_ref`；接口不提供发布或修改文书的写接口 | CLI（T-B15） | — |
| — | `/meta/enums.version` | `"v0.2.3"` → `"v0.2.4"`；新增枚举 `consent_key`、`legal_doc_key`、`consent_presentation`、`assessment_status` | 改常量 | `CONTRACT_VERSION`、契约测试 |

### v0.2.3（2026-11-01，T-A03；处理前端 T-F01 §9 遗留 21 条，同步研究员 T006b 与用户拍板；**含一处不兼容类型变更**：`Evidence.provider` 改用 `data_provider`，删除 `local`）
| # | 项 | 决定 | 后端改动 | 前端改动 |
|---|---|---|---|---|
| 19 | `/horizon-assessments` 证据 | 响应加 `snapshot_id` 与 `evidence: Evidence[]`；`reasons[].evidence_ids` **只在本响应的 `evidence[]` 内解析**（同 `Suggestion` 的信封规则），不得借用建议卡的证据 | 加字段；契约测试检查可解析 | 改为从本响应解析，删除借用 `sg.evidence` 的逻辑 |
| 20 | 纯离场策略（exit-only）在矩阵中的口径 | 见 §5.2「纯离场策略」：只对**持有中**证券求值；`DimensionCell` 加 `exit_hits`/`exit_total`（只统计 role ∈ {weakening, exit}），`rules_passed/rules_total` 定义不变（仍为 0/0）；单元格 `view` 由离场规则派生；计入行级 `divergent`；从不给出 `entry_ok`/`buy`/`add` | 派生逻辑与校验 | 单元格显示“离场 x/y”，不再显示“—” |
| 21 | `classifier_version` 与 `inputs_missing` | `classifier_version` 为语义化版本字符串，匹配 `^(0\|[1-9][0-9]*)\.(0\|[1-9][0-9]*)\.(0\|[1-9][0-9]*)$`（如 `"1.1.0"`）；`inputs_missing` 为 **feature_catalog 键**（`f.*`）数组，去重、升序，**永不为 null**，无缺失时为 `[]`；新增 `caps[]` 给出“哪个周期因什么被封顶” | 加 `caps`；分类器 v1.1.0（问题 37 方案 A） | 按 `caps[]` 逐周期提示 |
| 1 | `Evidence.provider` | 统一为 `data_provider` 枚举（`mairui` `user_import` `user_input` `system`）；**删除 `local`** | 用枚举 | 已按 §3 实现；展示层对未知值兜底 |
| 2 | 日报路径 | API 只有 `/daily-reports`、`/daily-reports/{date}`；前端页面路由同名，`/reports`、`/reports/:date` 仅作重定向（plan 2.4 已改） | 无 | 无（已实现） |
| 3 | `DailyReport.stocks[]` | 加 `close`、`change_pct`、`data_status`、`max_risk_level`（均可为 null，`data_status` 除外） | 加字段 | 加列 |
| 4 | 现金字段 | **两个名字、两个含义，都保留**：`cash` = 由交割单与资金流水重建的**现金余额**（对应 plan 3.5A `cash_balance`），用于日报、草案上下文；`cash_available` = **可用资金**，取最近一次导入的券商资金快照的“可用”（`broker_position_snapshots.cash_available`），没有快照时等于 `cash`，只出现在 `/terminal.account` | 按定义计算 | 标签区分“现金余额”“可用资金” |
| 5 | `TerminalRow` 时效 | 加 `data_as_of: string(datetime) \| null`（该行行情与建议中较旧者的数据时点；完全无数据为 null） | 加字段 | `DataStatusTag` 改读此字段 |
| 6 | 图表标记 | V1 **不设专用端点**：日 K 标记取 `/candidate-signals?security_code=`（时点 = `data_as_of` 所在交易日），分时标记取 `/signals?security_code=&since=`；**必须带 `security_code`** | 两个接口支持该过滤 | 带 `security_code` 请求 |
| 7 | plan 前端版本 | 已按问题 34 定为 React 19 + antd 6；plan 中已无 React 18 / AntD 5 的残留（只剩问题 34 的历史说明） | 无 | 无 |
| 8 | `Bar.t` 与 `volume` 单位 | 维持【待 T003/T-B05】，不阻塞；口径定后只改说明不改字段 | T003 | 无 |
| 9 | `/market/overview` | 定义最小结构，见 §7.3 | 实现 | 可接入 |
| 10 | `CandidateSignal` | 给出正式结构与可空性，见 §7.6 | 按结构实现 | 对齐类型 |
| 11 | `divergent` 口径 | 行级：该维度单元格中**同时存在** `bullish` 与 `bearish`（`neutral`/`unknown` 不参与）；整体 `consensus.status`：0 个策略 `none`，1 个 `single`，≥ 2 个且 `(action, t_leg)` 全部相同 `unanimous`，否则 `divergent` | 实现 | 对齐 |
| 12 | `/today` mock | 契约无改动；前端补 mock | 无 | 补 mock |
| 13 | 通知路由 | `target.route` 由服务端生成，前端直接跳转；格式表见 §5.1 `Notification` | 实现 | 用 `route` |
| 14 | 标记已读 | `POST /notifications/{id}/read` 与 `POST /notifications/read-all` 均返回 **`204 No Content`**，幂等（已读再标不改 `read_at`）；客户端随后刷新 `unread-count` | 实现 | 无（mock 已是 204） |
| 15 | `RuleRef.dimension` | 所有 role（含 filter/veto/counter/invalidation）**必填、非空**；取规则规格中的 `dimension`（_template.md §2）；系统组件按 catalog 第 2 节归属（G-01 → `technical`，G-02 → `sector_market`，N-01 → `news`，H-01 → 规则自身声明） | 导入校验 | 无 |
| 16 | `/terminal.trade_date` | 加 `trade_date: string(date)`（行情所属交易日；非交易日为最近一个交易日） | 加字段 | 用它代替从行情时间截取 |
| 17 | 批量查不可执行原因 | `GET /non-executable-reasons` 加 `signal_ids=`（逗号分隔，≤ 100）与 `suggestion_id=` 过滤；带这两个参数时不分页 | 实现 | 按卡批量取，删除“取全部再过滤” |
| 18 | 建议卡“当前” | 不新增 `current`；`status=active` 即当前卡，同一用户同一证券**至多 1 张** `active` | 加唯一约束 | 无 |
| — | T006b 交易规则（plan 2.13、6.1） | 风险警示 50 万股/日买入上限只适用主板与创业板，不适用科创板；“只能限价申报”只适用沪市；沪 3.3.17、深 3.3.19 涨跌停价舍入已核实（含两条边界规则）；2023-04-10 之前不建模【已定】 | 改 `config/market_rules.yaml`（后端负责） | 草案/通知文案按交易所区分 |
| — | 问题 37【已定 A】 | novice（或画像未填）用户的 `short` 分数封顶 59，用户可用 `fit_ack` 覆盖；`intraday_t` 同样封顶 59（规则 IT0C，编排者默认，用户可否决） | `horizon_classifier.yaml` 发 1.1.0 | `caps[]` 展示 |
| 22 | 请求体过大（同日补充，回应 review-T-B02） | 应用层超限（导入文件超过 `imports.max_file_bytes` 等，键见 plan 6.1 `config/imports.yaml`；T-A05 统一键名）仍按 `422 IMPORT_FILE_ERRORS` + `IMPORT_*` 码返回、不创建批次；新增 `413 PAYLOAD_TOO_LARGE` 只用于**请求体超过网关/框架上限**（nginx `client_max_body_size`，须略大于应用上限），响应仍是 §4 错误信封（nginx 用 `error_page 413` 返回 JSON，`request_id` 照常） | 框架层兜底映射；运维配 nginx JSON 错误页 | 按通用错误处理，提示“文件过大” |
| 23 | `IT0C` 与原因码（同日补充，T-A05） | `SH0C`/`IT0C` 是周期分类器规则 ID，只出现在 `HorizonCap.rule_id`（`kind: "requires"`），**不是** `reason_code`，不进 `/meta/enums`；§6.1 原因码不变（仍 23 个） | 无（现实现即如此） | 按 `rule_id` 展示封顶说明，不查原因码文案 |
| 24 | 用户名长度（同日补充，T-A05） | `username` 由 3–32 改为 **4–32**，`^[a-z0-9_]{4,32}$`（输入转小写），保留名 → `400 VALIDATION_ERROR`；与 plan 3.3/3.6 一致 | 无（T-B03 已按 4–32） | 注册表单校验改 4 |
| 25 | 会话（同日补充，T-A05） | 空闲 7 天滑动 + 绝对 30 天；无“记住我”；登录与改密轮换 `sid` 和 CSRF 令牌（§1.3）；键见 plan 6.1 `config/auth.yaml` | 加绝对过期与改密轮换 | 改密 204 后从 `csrf_token` Cookie 重读令牌 |
| 26 | 同意书（同日补充，T-A05） | `POST /me/consents` 的 `key` 增加 `sensitive_financial_info`；`version` 必须等于服务端当前版本（`GET /meta/registration` 返回 `doc_versions`），否则 `400 VALIDATION_ERROR`；`POST /accounts`、`POST /imports` 及手工录入成交/持仓的写接口要求已同意 `sensitive_financial_info`（plan 7.3，个保法第 28 条单独同意），否则 `403 CONSENT_REQUIRED` | 校验版本、加 key 与门槛 | 导入前弹单独同意；提交 `doc_versions` 中的版本 （**v0.2.4 改**：版本来源改为 `legal_documents` 与 `/meta/consent-docs`，门槛范围改为 `POST /imports`、`POST /trades`）|
| 27 | 邀请码（同日补充，T-A05） | 注册体增加 `apply_note`（`invite` 模式必填）；邀请码错误/过期/已用/已吊销统一为 `400 VALIDATION_ERROR {fields:[{field:"invite_code", issue:"invalid"}]}`；新增 `/admin/invites`（§7.9）。邀请功能（T-B03c）完成前 `invite` 模式按 `closed` 处理，返回 `503 REGISTRATION_CLOSED` | T-B03c 实现 | 注册页加申请说明；管理端邀请码页 |
| — | `/meta/enums.version` | `"v0.2.2"` → `"v0.2.3"` | 改常量 | `CONTRACT_VERSION`、契约测试 |

### v0.2.2（2026-11-01，T-A02；合入研究员 T006a：周期分类器 v1、规则语义、交易规则核实；不改字段名，只放宽一处类型、补两处字段与说明）
| 项 | 决定 | 后端改动 |
|---|---|---|
| `RuleRef.passed` | 类型 `boolean` → **`boolean \| null`**。语义统一为“**该规则表达式求值为真**”：entry/filter/hold 为真 = 条件满足；veto/counter/invalidation/weakening/exit 为真 = **命中**。数据缺失无法求值 → `null`；未持有时 `ctx.*`/`plan.*` 规则不求值、**不出现在** `rule_refs`/`dimension_views[].rules` 中（plan 2.5.14 H⑮） | 求值器输出三值；Pydantic 类型改 `bool \| None`；前端渲染三态（满足/命中、不满足、无法判断） |
| `rule_ids_passed`（夹具 `expected.json`）与 P1b | `rule_ids_passed` = `passed == true` 的规则 ID（按 `rules[]` 顺序），`null` 不列入。`POST /plan-drafts` 的 `PLAN_REQUIRES_EXPLAINABLE_SIGNAL` 判定改为：信号中**没有任何 role ∈ {entry, exit, weakening} 且 passed = true 的 RuleRef** | 改判定条件；契约测试补“只有 veto 命中 / 只有 null”两例 |
| `DimensionCell.rules_passed/rules_total`、`key_evidence_ids` | 只统计 role ∈ {entry, filter, hold} 的规则（命中的 veto/counter 是反向信息，另见 `counter_evidence`、`gate_results`） | 改派生逻辑与一致性测试 |
| `/horizon-assessments` | `scores` **必含四个周期**，每个都是 int 0–100、**不为 null**（数据缺失按封顶处理，见 plan 6.1 `horizon_classifier.yaml` `data_missing_cap`）；`reasons[]` 元素为 `TextWithEvidence & {horizon: horizon, polarity: "for" \| "against"}`；新增 `inputs_missing: string[]`（缺失的 `f.*` 输入键，用来区分“真 0 分”与“缺数据被封顶”，回应 horizon_classifier.md §8 缺口 2；不再为此让 `scores` 允许 null）。重算触发新增 `position_open_close` | 改响应模型；分类器按规则 v1 输出 |
| 卡片 `refs[]` 与列表项 `ref` | 澄清：`/strategy-cards/{id}` 的 `refs[].ref` 是**出处编号**（如 `R12`），与卡片 `entry[]` 等列表项中引用规则的 `ref: <rule_id>` 不同义；两者都保留，不改名（plan 2.5.14 H⑬） | 导入器按位置区分；无接口字段变化 |
| `validation_summary.oos_result` | 确认 `string \| null`（plan 原写的结构化对象作废，以本契约为准） | 无 |
| G-01 与原因码 `LIMIT_LOCKED` 等 | 运行时 `gate_tradability` 中有对应原因码的检查项（停牌、一字涨停、ST/退市整理、新股）只写入 `gate_results` 并产出不可执行原因，**不把 `state` 改为 `vetoed`**；低价股仍为 veto（plan 2.5.11、2.5.14 H⑯） | 改闸门落点；T-T17 补“一字涨停 → `entry_ok` + `LIMIT_LOCKED`，打开后自动重评” |
| `/reconciliation` 成本口径 | 我方摊薄成本**计入分红**（现金红利冲减、股息红利税补缴计入，与通达信一致，plan 第 9 节问题 19 已定）；每次导入确认后与券商“成本价”对账 | 成本重建纳入 `account_events` 的红利与税费 |
| `/meta/enums.version` | `"v0.2.1"` → `"v0.2.2"` | 改常量 |

### v0.2.1（2026-11-01，T-A01 小修；不改任何字段名和枚举）
| 项 | 决定 | 后端改动 |
|---|---|---|
| `/admin/*` 访问控制自相矛盾（v0.2 的 §1.3、§9 写 403，§4、§7.9、变更记录写 404） | **统一为 404**（隐藏存在性）：凡不是“已登录且 `role=admin`”的请求（含未登录、普通用户、账号非 `approved`）访问任何 `/admin/*` 路径（含不存在的子路径、用错方法），一律 `404 NOT_FOUND`，响应体与普通不存在路径相同，不带 `Allow` 头。该判断先于 CSRF、同意、405、422 等其他校验。`403 FORBIDDEN` 保留在错误码表中，但 `/admin/*` 不再使用 | 管理端依赖从 403 改为 404；未登录访问 `/admin/*` 从 401 改为 404 |
| LLM 供应商 key 来源（配合 plan 2.7.1 DeepSeek 核实） | `/admin/llm/providers` 响应增加 `api_key_source: "env" \| "db"`；DeepSeek 的 key 只从环境变量 `DEEPSEEK_API_KEY` 读取（`api_key_source:"env"`），接口不可写入，PATCH 带 `api_key` → `422 VALIDATION_ERROR`；`api_key_set` 只表示进程内该值非空，任何接口都不返回 key 或其片段 | providers 序列化加字段 |
| `/meta/enums.version` | `"v0.2"` → `"v0.2.1"` | 改常量 |

### v0.2（2026-11-01，T-A01；处理前端原型评审 T-F00 §6 的 12 项与 T006 契约问题）
**改名 / 改口径**（客户端和后端须同步修改；原型 `src/types/contract.ts` 按此调整）
| 旧 | 新 | 说明 |
|---|---|---|
| 规则结果 `pass` | `passed` | 所有规则结果（`RuleRef`、`dimension_views[].rules[]`）统一 |
| `evidence_id`（单数） | `evidence_ids: string[]`；证据主键 `id` | 全文禁止出现 `evidence_id`；证据 `id` 在所属文档内唯一，全局用 `(snapshot_id, id)` 定位 |
| `invalidation: [{expr, evidence_id}]` | `TextWithEvidence{text, expr, evidence_ids}` | `reasons`、`counter_evidence`、`invalidation` 同构 |
| Suggestion 维度分 `score: 0.83` | `score: 0–100 整数`（未知为 `null`） | 对外所有 `score` 都是 0–100 整数；引擎内部 0–1 不外露；`confidence.value` 仍为 0–1 |
| `strategies[].stop_loss` / `take_profit`（平铺） | `strategies[].stops: Stops{stop_loss, take_profit, time_stop_days}` | 与 `CandidateSignal.stops`、`PlanDraft.stops` 统一 |
| `dimension_matrix[].cells[]{view}` | `DimensionCell{strategy_key, strategy_version_id, view, score, key_evidence_ids, rules_passed, rules_total}`，行上加 `divergent`（v0.2.3 起同一对象另有 `exit_hits, exit_total`，见 v0.2.3 #20） | §5.2 |
| `import_status`: `preview_ready` / `confirmed` | `previewed` / `committed`；新增 `discarded` | 6.0 状态机已更新 |
| 导入预览行 `status: ok\|error\|duplicate`、`error_code` | `status: import_row_status`、`findings: ImportFinding[]`、`dedup_status` | §4.1、§7.2 |
| `409 IMPORT_DUPLICATE_FILE` | 文件级 **warning** `IMPORT_DUPLICATE_FILE`（不再是 HTTP 错误） | 同一文件可重新预览，确认时按行去重 |
| `422 IMPORT_UNRECOGNIZED_FORMAT`、`422 IMPORT_ROW_COLUMN_MISMATCH` | `422 IMPORT_FILE_ERRORS{findings}`；`IMPORT_UNRECOGNIZED_FORMAT`、`IMPORT_ROW_COLUMN_MISMATCH` 改为提示码（名称不变） | 提示码全表见 §4.1 |
| `/imports/{id}` 的 `parser` | `parser_id`（`tdx_trades_v1` / `tdx_positions_v1`；旧名 `fmt_a_*` 作为别名接受） | plan 3.5A |
| `Stat`：n < 20 标 `small_sample` | n < 30 标 `small_sample`；n < 5 `value=null` | 展示阈值；降权门槛 n ≥ 20 不变 |
| SSE `signal{signal_event_id, security_code, kind, at}`（`kind` 未定义） | `SignalEvent`（§5.1），`kind: signal_kind`，加 `name`、`message` | 原型的 `quote_flip` → `rule_flip`，`text` → `message` |
| SSE `notification{id, kind, severity, title}` | 完整 `Notification`（§5.1） | 通知带 `created_at`、`read_at`、跳转目标 `target` |
| 原型中的 `/reports/daily/{date}` | 以 `/daily-reports/{date}` 为准 | 路径不变，补了结构 |
| `CandidateSignal.gate_results[].gate` | 说明：这是**运行时闸门名**（如 `gate_tradability`），不是 `gate` 枚举（G1–G7 晋级门禁） | 字段不改，只澄清 |

**新增**
- 枚举：`strategy_eval_state`、`executability_status`、`signal_kind`、`reconciliation_status`、`reconciliation_item_kind`、`card_risk_level`、`import_severity`、`import_scope`、`import_row_status`、`dedup_status`、`registration_mode`、`market_session`、`notification_target_type`、`bar_freq`、`bar_adjust`。
- 共享对象：`Stops`、`DimensionCell`、`StrategyConclusion`、`Suggestion`、`SuggestionSummary`、`Bar`、`WatchlistItem`、`Notification`、`SignalEvent`、`ImportFinding`、`DailyReport`、`TerminalRow`。
- 约定：凡含 `security_code` 的对象都同时带 `name`（证券简称）。
- 端点：`GET /terminal`（终端一屏聚合）、`GET /today` 的完整结构（两者都支持弱 ETag / 304）、`GET /meta/registration`、`PUT /imports/{id}/options`、`POST /imports/{id}/findings/{finding_id}/resolve`、`POST /imports/{id}/discard`、`GET /imports/{id}/errors.csv`、`PATCH /watchlist/{security_code}`；`/securities/{code}/bars` 补参数 `adjust`、`before`、`limit` 与响应结构；`/strategy-cards/{id}` 补 `ref`、`validation_summary`、`risk_level`；模板版本补 `internal_check`。
- 错误码：`422 IMPORT_FILE_ERRORS`、`422 IMPORT_NOTHING_TO_COMMIT`、`422 IMPORT_WARNINGS_UNACKNOWLEDGED`；§4.1 导入提示码全表（46 个）。
- 前端约束：终端实时表格只用 AG Grid **Community**（MIT），禁止依赖 `ag-grid-enterprise`（CI 检查，§9）。

**v0.2 补充（同日，处理后端骨架报告 T-B01 §4 的问题）**
| 项 | 决定 | 后端改动 |
|---|---|---|
| 大小写冲突 | §1 新增“大小写”规则：JSON 键与普通枚举值 `snake_case`；**码类取值**（`error.code`、`reason_code`、`IMPORT_*` 提示码、`gate` 的 `G1`–`G7`）用 `UPPER_SNAKE`/大写。`/meta/enums` 现状即符合 | 无 |
| `DATA_STALE` 同名 | 原因码保留 `DATA_STALE`；HTTP 错误码 `503 DATA_STALE` **改名为 `503 FRESH_DATA_REQUIRED`**。三类码（错误码、原因码、导入提示码）命名空间互不重名，CI 检查 | 改 `ErrorCode` |
| 405 | 新增 `405 METHOD_NOT_ALLOWED`（带 `Allow` 头，`details: {allowed: [...]}`）；例外：非管理员访问 `/admin/*` 时仍返回 `404 NOT_FOUND` | 改 405 映射（原为 404） |
| `/health` | 拆为 `GET /health/live`（存活，恒 200）与 `GET /health/ready`（就绪）；`GET /health` = `ready` 的别名。db 或 redis 失败 → **503** + `status: "down"`；只有 ingest 异常 → **200** + `status: "degraded"`。字段见 §7.10 | 加 live、503、`checked_at`、`version` |
| ingest 健康来源 | **确认** Redis 心跳 + 120 秒判 stale；键 `ingest:heartbeat`，值改为 JSON（含 `ts`），`ingest:paused` 存在即暂停。见 §7.10 | 心跳解析从“Unix 秒”改为 JSON 的 `ts` |
| `/meta/enums` 外层结构 | 采用后端实现并补 `version`、`import_codes`：见 §7.10 | 加两个键 |
| `PENDING_T_A01` 的 21 个枚举 | 逐项核对：`epistemic_type` `horizon` `dimension` `dimension_view` `rule_role` `action` `t_leg` `confidence_level` `consensus_status` `suggestion_origin` `suggestion_status` `risk_control` `risk_level` `lifecycle` `candidate_signal_state` `reason_code` `reason_status` `check_on` `release_kind` `plan_draft_status` `suggestion_user_action` 的**取值 v0.2 均不变**，可以解除 PENDING 标记。v0.2 真正改值的只有 `import_status` | 解除标记；按上表新增枚举 |
| §3 未收录的枚举 | 新增 `health_status`、`component_health`、`ingest_health`、`gap_reason`、`data_provider`、`source_kind`；`data_status` 与 `gate` 改为列出全部取值 | 加入 `CONTRACT_ENUMS` |

### v0.1（2026-11-01）
- 初稿。

---

## 1. 通用约定
| 项 | 约定 |
|---|---|
| 基础路径 | `/api/v1`；JSON，`Content-Type: application/json; charset=utf-8`（文件上传为 `multipart/form-data`；SSE 为 `text/event-stream`） |
| 命名与大小写 | **JSON 键**一律 `snake_case`。**枚举取值**分两类：① 普通枚举值小写 `snake_case`（如 `entry_ok`、`uptrend`），少数取值本身是固定记号的除外（`bar_freq` 的 `1m`/`d`/`w`）；② **码类取值**用大写 `UPPER_SNAKE`：`error.code`（§4）、`reason_code`（§6.1）、导入提示码 `IMPORT_*`（§4.1）、晋级门禁 `gate`（`G1`–`G7`），以及仅用于展示的风控编号 `RC1`–`RC6`。判断方法：取值是“码”（会出现在日志、文档、CI 检查里被检索）则大写，是“状态/类别”则小写。错误码、原因码、导入提示码三个命名空间**不得重名**（CI 检查，§9） |
| ID | UUID v4 字符串（`string(uuid)`） |
| 时间 | **目标口径（按下方各入口所列 TZ 单落地后生效）**。对外 `string(datetime)` 使用带偏移的 ISO 8601，统一为 `+08:00`。保留已有小数秒（最多 6 位），无小数部分无需补 `.000000`。目标输出禁止使用 `Z`、`+00:00` 或无偏移（naive）的时间。现行部分入口仍输出 `Z` 或 `+00:00`，见各节标注。日期 `string(date)` 仍为 `YYYY-MM-DD`（交易日按北京时间）。 **现行服务端行情接收**。SSE `quote` 字符串入项及日线例行发布所核验的采集时点按下方严格格式解析。 |
| 金额/价格/数量/比例 | **十进制字符串** `string(decimal)`，如 `"10.25"`、`"0.1530"`；不用 JSON number，避免浮点误差。百分比字段名以 `_pct` 结尾，值为百分数（`"3.20"` = 3.20%） |
| 分数/置信度数值 | `number`。**所有名为 `score` 的字段都是 0–100 整数**（四舍五入；观点未知时为 `null`）；引擎内部的 0–1 小数不对外。`confidence.value` 为 0–1、两位小数。这些是规则计算结果，不是金额 |
| 证券代码 | `string`：`{6位代码}.{SH\|SZ\|BJ}`；指数、ETF 同格式（如 `000300.SH`、`510300.SH`；ETF 为 v0.2.8） |
| 证券简称 | **凡含 `security_code` 的对象都同时带 `name: string`**（证券简称）。不可变对象（建议、日报、信号）里的 `name` 是生成当时的简称，可能与当前简称不同；代码查不到简称时为代码本身，不为 `null`。**例外（v0.2.7 写明）**：`security_code` 本身允许为 `null` 的对象（`StrategyInstance`、`TodayAlert`、`RiskEvent`、`/today.risk_flags` 元素等），`security_code` 为 `null` 时 `name` 也为 `null` |
| 条件请求 | 标注“ETag”的 `GET` 返回弱 ETag（`W/"…"`）；客户端带 `If-None-Match` 且内容未变 → `304`（无响应体）。头 `Cache-Control: private, no-cache`（例外：`/securities/*` 一律 `private, no-store`，v0.2.9 #41）。终端与今日的 ETag 过渡见下方及 §7.2。 |
| 可空 | 标记为 `T \| null` 的字段总是出现，值可为 `null`；未标记的字段必有值 |
| 版本 | 破坏性变更走 `/api/v2`；新增字段不算破坏性，客户端须忽略未知字段 |
| 请求追踪 | 响应头 `X-Request-Id`；客户端可传入同名头 |
| 幂等 | 创建类 `POST` 支持 `Idempotency-Key` 头（24 小时内同键同体返回首次结果，同键异体 → `409 IDEMPOTENCY_CONFLICT`） |

**时间格式的适用范围与迁移（来源 T-M1206-TZ-SCOPE）**

- 目标范围为契约声明的公开时点，包括 `Evidence.data_as_of`、`Evidence.fetched_at`、`valid_until`，以及各入口的 `created_at`、`updated_at`、`data_as_of`、`generated_at`、`checked_at`、`released_at`、`detected_at` 和 `server_time` 等。
  - 账户、交易、导入、管理和健康按目标口径（TZ-02 落地后生效），健康检查的现行字段见 §7.10。
  - 候选、原因、建议和研究按目标口径（TZ-03 落地后生效），共享出参类型亦归 TZ-03。
  - 计划、提醒和风控按目标口径（TZ-04 落地后生效）。
  - 策略、复盘和跟踪按目标口径（TZ-05 落地后生效）。
  - 日报及晚到观察按目标口径（TZ-06 落地后生效）。
  - 市场和证券读口按目标口径（TZ-07 落地后生效）。
  - 终端和今日按目标口径（TZ-08 落地后生效）。
  - 通知列表与 SSE 新帧按目标口径（TZ-09 落地后生效），逐事件见 §8。
- 服务端现行行情接收由 `marketdata/timestamps.py:parse_zoned_timestamp` 用 `re.ASCII` 和 `fullmatch` 校验整串。只收 ASCII 的 `YYYY-MM-DDTHH:MM[:SS[.1–6 位]]` 后接大写 `Z` 或 `±HH:MM`，偏移时为 00–23、分为 00–59。公历日期与钟面均须有效，换算后的 UTC 年须在 0001–9999。比较用 UTC 瞬时，SSE 字符串入项保留原串。该限制用于新发布的字符串入项和所核验的日线采集证据。历史重放按 §8 保留库存原值。
- 日期型 `Bar` 沿用原口径。`string(date)` 仍为 `YYYY-MM-DD`，交易日按北京时间。HTTP `Date` 头遵循 RFC 7231（通常为 GMT）。ingest 心跳 JSON 的 `ts` 为 Unix 秒整数（§7.10）。
- 冻结库存禁止回写，包括 `app.data_snapshots.items` 及其 `hash`、日报冻结 `body`、风险事件 `detail.payload`、计划和提醒已存证据、Redis SSE 库存事件。各入口按对应 TZ 单落地后，HTTP 读投影仅在响应副本中转换声明为公开 datetime 的字段，沿用原字段名并保留同一瞬时。库存原文、作为 hash 成分的原文、未声明时点的开放 JSON、`Evidence.value` 及已有逐字节保真承诺的对象保留原写法。SSE 历史重放保留 `data` 原值及其中的时间偏移字符串，重组帧的规则见 §8。
- 现行部分入口仍输出 `Z` 或 `+00:00`，见各节标注。客户端现行须兼容 `Z`、`+00:00` 和 `+08:00`，用 `Date.parse` 或等价方法将 `string(datetime)` 解析为瞬时，按瞬时排序、比较，并按北京时间确定所属日期。不得按字符串切日（例如截取前 10 字符）、排序或比较，也不得用原串作缓存键。前端落地单为 TZ-01。
- 终端与今日的 ETag 过渡为目标口径（TZ-08 落地后生效）。仅当计入稳定哈希的字段因格式切换而改变时，带旧 ETag 的首次请求须返回 `200`、新响应体和新 ETag。此后稳定内容未变且新 ETag 匹配时返回 `304`。仅 `server_time` 或 `X-Terminal-Session-Checked-At` 的格式改变时，旧标签仍可匹配并直接返回 `304`，见 §7.2。
- 瞬时等价验收（虚构日期）中，`2026-11-06T18:04:05.123456Z` 与 `2026-11-07T02:04:05.123456+08:00` 表示同一瞬时，UTC 日期与北京日期不同，小数秒的 6 位数字完全相同。

### 1.1 数据状态（凡含行情/因子/建议的响应都带）
```json
{"data_status": "fresh", "data_as_of": "2026-11-02T10:31:00+08:00", "gaps": [{"key": "news", "reason": "no_source", "message": "本产品不提供新闻资讯"}]}
```
- `data_status: "fresh" | "stale" | "pending" | "partial" | "unavailable"`：`stale`=超过刷新间隔 ×2 未更新（0A.3）；`pending`=已投递按需拉取任务；`partial`=部分维度缺数据；`unavailable`=上游不可用，或本人数据证书不可用且从未取到数据（v0.2.6）。本人证书不可用时行情接口不报错，只把 `data_status` 置为 `stale`/`unavailable` 并在 `gaps` 中给出 `data_licence_unavailable`；**不会用他人证书的数据补齐**。
- `gaps[]: {key: string, reason: "no_source"|"not_yet_published"|"upstream_error"|"quota_deferred"|"user_input_missing"|"data_licence_unavailable"|"not_applicable", message: string}`（`not_applicable`：该证券类型没有此类数据，如 ETF 的财务、资金流、因子、公告；v0.2.8）。
- **混合来源响应（v0.2.7）**：一个响应同时含“证券公开主数据”（全站一份，范围见 v0.2.7 #19：代码、简称、拼音、曾用名、交易所、板块、上市日、状态、风险警示）和“本人证书取到的麦蕊数据”时，`data_status` 只按证书部分判定。证书部分从未取到时为 `partial`（主数据仍返回），`gaps` 给出 `data_licence_unavailable` 或 `not_yet_published`，被影响的字段为 `null`；证书部分全部可用时按 0A.3 规则判定。**个股与板块类读接口**（§7.3 中 v0.2.7 新增的端点、`/securities/{code}/bars`、`/quotes`）**不返回** `409 DATA_LICENCE_UNAVAILABLE`；该错误码仍只用于需要触发拉取的写操作。
- **A-12 终裁：T-A53 时点口径的全站外延（收敛 T-A160/#72）**：T-A53「最早非空值、全空 null」适用于所有响应级 DataStatusBlock；键必须出现，值为 `string(datetime) | null`，包括快照对象中的该块。只计算实际参与返回内容的数据时点；有旧缓存就保留旧时点，不以当前时刻刷新，不因部分缺失清空仍可用的时点。SecurityProfile 的公开/本人证书时点取并集见 §5.1；Evidence.data_as_of 与 §8 SSE quote 不属于本块，按各自非空规则。此处为语义外延，不将 HTTP /quotes 逐项结构机械套到 SSE 顶层。
- **缓存未命中（v0.2.7）**：本人证书下没有缓存时返回 `200`，`data_status:"pending"`，按本人证书入队（P1）；当日该证书配额不足时 `gaps` 加 `{reason:"quota_deferred"}`，不报 429。
  - **T-A193 例外（`/quotes` 及复用它的 `/terminal`、`/today` 行情行）**：本人证书可用但无合格行情缓存（本人证书下的合格实时快照与正式日线均没有）时**不入队、不返回 `pending`**，三入口正常读取均为 HTTP `200`（条件请求命中仍按原规则返回 `304`）。`/quotes.items[]` 逐项 `data_status=unavailable`，仅这些行情项的 `price`/`change_pct`/`volume`/`amount`/`t`/`data_as_of` 六字段为 `null`，代码与简称照常返回（不因主数据存在改判 `partial`），缺口位于 `items[].gaps`。`/terminal.rows[]`、`/today.focus.items[]` 无行情时为 `quote=null`、行 `data_status=unavailable`；非空 `TerminalQuote` 必含 `price`、`change_pct`、`amount`、`t` 四个键，另可带 §5.1 登记的可选键（无则省略，不输出 `null`），`price`/`t` 非空，`change_pct`/`amount` 后端已可空（前端已同步落地：`src/frontend/src/api/types.ts` 两键可空、缺值显示「—」，e9e13017／#320 验收；见 §5.1 `TerminalRow`），没有 `volume` 或行情内 `data_as_of`。行 `data_as_of` 取实际参与的行情与建议时点中最早的非空值；仅有建议时保留其时点，不因行情缺失清空，完全无时点才为 `null`。T-A193 仅在「无合格行情」场景将两个聚合的顶层 `data_status` 判为 `partial`，其余按 §7.2 上卷规则（v0.2.9 #31/R6、U3）判定。`gaps` 位于聚合顶层，行上没有 `gaps`。当前 `terminal()` 仅将行情项的 `data_licence_unavailable` 缺口汇入顶层，`today()` 继承该结果并保留其他聚合缺口。
    **L-046 已随 #850（`63804ff7`）落地**。本人证书可用时，已确认停牌项 `items[].gaps` 的 reason 为 `suspended`，其余缺少合格缓存的空项为 `not_yet_published`（表示本人可返回的缓存尚未产生，不承诺到达时间）。 **G8-BE-A18 停牌项返回最近有效收盘（依据 `/workspace/team/reports/G8-BE-A18.md`，实现在 `be/G8-BE-A18@fe5b951d`；停牌有最近有效收盘时该项不再是空项）**：本人证书可用且已确认停牌时，若本人证书下存在停牌前最近一个有效收盘（`_daily_closes` 排除 `is_suspended=true` 的停牌日行，`src/backend/app/marketdata/quotes_read.py:59-78`），`/quotes.items[]` 该项返回：`price` 为该收盘（ETF 保留 3 位小数，`quotes_read.py:336-338`）；`t` 与 `data_as_of` 均为该前收交易日北京时间 15:00（`quotes_read.py:339-341`）；`data_status=stale`（`quotes_read.py:342`）；`items[].gaps` 仍仅保留 `{key:"quotes", reason:"suspended"}`（`quotes_read.py:332-334`）；`change_pct`、`volume`、`amount` 仍为 `null`（停牌分支不赋值，取 `QuoteItem` 默认 `None`，`quotes_read.py:33-35`）。停牌当日即使有新鲜实时快照，也返回前收（`quotes_read.py:331-342` 先于实时分支）。停牌但无有效收盘时维持旧行为：六字段为 `null`、`data_status=unavailable`、仅 suspended 缺口。本人证书不可用时不取前收，仍按 T-A173 六字段为 `null`、`data_licence_unavailable`（`quotes_read.py:280-282`）。复用 `read_quotes` 的 `/terminal.rows[]`、`/today.focus.items[]`：停牌有前收时行 `quote` 非空、`quote.t` 为前收日 15:00（`aggregates/service.py:185` 以 `price`/`t` 非空构造行情行），行上无 `gaps`，行级停牌标记仍以 `/quotes` 的 gap 为准。验收：`tests/backend/unit/test_g8_be_a18_suspended_prev_close.py:29-44`（有前收含新鲜快照）、`:47-55`（无前收）、`:114-127`（`/terminal`、`/today`）；改写的 `tests/backend/unit/test_rt03_adj01_quotes_pg.py:558-570`、`tests/backend/unit/test_tb213_realtime_read.py:526-541`。生产库是否有该股历史日线未验证。本人证书不可用（含未设置 `not_set`）时，即使有旧缓存也为 `data_licence_unavailable`（T-A173）。依据为 `src/backend/app/marketdata/quotes_read.py` 的 `read_quotes` 与 `tests/backend/unit/test_rt03_adj01_quotes_pg.py` 的 `test_rt03_quotes_empty_cache_uses_not_yet_published_gap`、`test_rt03_adj01_active_licence_keeps_suspended_gap`、`test_rt03_adj01_unusable_licence_precedes_old_cache`，以及 `tests/backend/unit/test_rt03_quote_pit.py` 中同名的 `test_rt03_quotes_empty_cache_uses_not_yet_published_gap`。聚合顶层当前未透传此行情缺口（只汇入 `data_licence_unavailable`，见 `aggregates/service.py`），不据此新增行字段或宣称聚合已返回该 reason。该范围的数据由每日批与回补覆盖（持仓与自选）。`pending` 只用于确有已投递按需任务的入口；本例外不改其他个股读接口。
    **T-B170 验收待新增、未验证（L-046）**：① 的 reason 断言已由 `test_rt03_quotes_empty_cache_uses_not_yet_published_gap` 覆盖，证书不可用旧缓存全空由 `test_rt03_adj01_unusable_licence_precedes_old_cache` 覆盖；下列原定测试名在 main 中均不存在，其余断言（②③与重复条件读取不投递）仍未验证。① `GET /quotes`：`test_quotes_active_cache_miss_unavailable_not_yet_published_no_enqueue` 断言 HTTP `200`、逐项 `unavailable`、上述六字段 `null`、代码简称保留、`items[].gaps[].reason=not_yet_published` 且不入队；`test_quotes_unusable_licence_overrides_old_cache_all_null` 断言证书不可用时旧缓存的上述六字段也全空且 reason 仍为 `data_licence_unavailable`；② `GET /terminal`：`test_terminal_quote_cache_miss_unavailable_without_enqueue`（scope 参数化 `all`/`watchlist`/`holdings`）；③ `GET /today`：`test_today_focus_quote_cache_miss_unavailable_without_enqueue`；②③断言 HTTP `200`、无行情的行 `quote=null`、行 `unavailable`、建议时点保留及全无时点为 `null`、聚合顶层 `partial` 和现有 `gaps` 位置与证书分支，不把六字段或 `gaps` 加到聚合行；共同 `test_quotes_repeated_conditional_reads_never_schedule` 断言三入口重复及条件读取均不投递按需任务。
  - **T-A194 例外（`/securities/{code}/bars`、`/securities/{code}`，与 T-A193 一致）**：两入口均**不入队、不返回 `pending`**。① bars `freq=d&adjust=none`：本人证书可用、该证券在本人证书下没有任何合格日线缓存时，目标为 `200`、`items=[]`、`next_before=null`、`data_status=unavailable`、`data_as_of=null`，`gaps` 给 `{key:"bars", reason:"not_yet_published"}`。**已知缺口（L-046）：目标 `not_yet_published` 未落地，由 T-B170（DS）承接，验收未验证**；`empty_bars()` 当前给 `no_source`，`OwnedDailyBarsReader.read()` 查询无行时原样返回；仅有停牌或字段不完整行时保留逐日缺口，尚未统一为上述目标空态。已有缓存但经 `from`/`to`/`before` 过滤后查询无行时，当前同样返回 `items=[]`、`next_before=null`、`unavailable`、`data_as_of=null`、`no_source`；该空窗口的现行分页行为不在本裁定改值范围内，与无任何合格缓存的区分及断言由 T-B170 覆盖。其他 `freq`/`adjust` 组合（含 `qfq`、`w`、`1m`）尚无读取实现，当前在证书判断前提前返回 `unavailable`、`no_source`，同样不入队；读取缺口由 **T-B170 范围内承接，目标未落地、未验证**。证书不可用时 `data_licence_unavailable` 优先限 `d/none` 与 `1m`（G-FE-MIN1-READ：`1m` 目标改为**先判证书**，不可用即 `data_licence_unavailable`，可用再按 §7.3「`freq=1m` 读取口径」读取；未实现、未验证），不扩大到 `qfq`、`w`。② `SecurityProfile`：按混合来源规则，证书部分从未取到时 `partial`、公开主数据照常返回、本人字段按形状返回（标量 `null`、`concepts=[]`），保留 §5.1 的 ETF/指数不适用字段规则；证书可用给 `not_yet_published`，不可用给 `data_licence_unavailable`；不入队。文首 v0.2.7 #15「缓存未命中返回 pending 并入队」对以上入口及 T-A193 入口不再适用；`pending` 只用于确有已投递按需任务的入口。受影响入口与验收（待新增、未验证；bars 由 T-B170 承接）：① `GET /securities/{code}/bars`：`test_bars_daily_none_cache_miss_unavailable_not_yet_published_no_enqueue`、`test_bars_unusable_licence_gap_precedes_cache_miss`（仅 `d/none`）、`test_bars_other_freq_adjust_never_enqueue`、`test_bars_1m_unusable_licence_precedes_no_source`；② `GET /securities/{code}`：`test_profile_active_licence_cache_miss_partial_not_yet_published_no_enqueue`、`test_profile_unusable_licence_partial_licence_gap`。
- **T-A219 例外（`/market/overview`）**：GET 只读缓存，不入队、不返回 `pending`。本人证书可用但无合格批次时返回 `200`、`data_status=unavailable`，行情与宽度字段为 `null`，`gaps` 含 `{key:"market", reason:"no_source"}`。证书不可用时 `data_licence_unavailable` 优先。**逐码指数缺口（G-ARCH-GAP-582 处 1，编排者 2026-12-01 裁定）**：没有顶层 `market/no_source` 时，名单内的指数卡片只要缺行，或卡片保留但 `price`/`change_pct`/`amount`/`t` 任一为 `null`，就**必须**写一条 `{key:"market.indices.<code>", reason:"no_source"}`。同一个码缺多个字段时合成一条，不按字段拆分；缺行与字段为空共用同一 key，message 保持稳定；不同码之间不串。已有顶层 `market/no_source` 时，逐码 `market.indices.<code>` 仍是推荐并列、不强制。`market.breadth`、`market.turnover_total`、`market.basis` 记 `no_source` 仍为推荐、不强制。`market.breadth` 若写出，文案合并与 `(key, reason)` 去重见 T-A219 §5.1（#841、T-M1206-REV-841）。#841 当前头的 `app/aggregates/market_overview.py:_overview` 在卡片缺行或 `price`、`t` 任一为空时写 `market.indices.<code>`，文案为「指数行情缺失。」。价格与时点齐全但 `change_pct` 或 `amount` 为空时，写同 key 的「指数…未验证。」文案，按缺失字段拼接「前收/涨跌幅」「成交额」，两项同时缺失时用 `、` 连接。同一码由 `if`/`elif` 只写其一，最终按 `(key, reason)` 去重。`tests/backend/unit/test_gbe_gap_582_market_overview_pg.py` 已有 `test_market_overview_index_null_fields_emit_one_gap_per_code`，实跑结果以 #841 同头 CI 为准。T-A219 §6、§8 以此例外为准。
- **证书范围（v0.2.7）**：除证券公开主数据外，所有字段都只来自本人证书取到的数据；**不会用他人证书的数据补齐**（与 v0.2.6 #1 一致）。公开主数据的确切来源（交易所公开列表，或用管理员本人证书拉取）【待 Q2 / T-A04 补测】；确认前只用交易所公开列表，不得用他人（含管理员）的证书为其他用户取数。
- **v0.2.x 补充（T-A173）**：`GET /quotes` 在本人证书不可用时，即使存在本人旧日线缓存，也返回 `200`、逐项 `data_status=unavailable`，`price`、`change_pct`、`volume`、`amount`、`t`、`data_as_of` 全部为 `null`，`gaps` 含 `data_licence_unavailable`，不返回 `409 DATA_LICENCE_UNAVAILABLE`；前端价量显示「—」，不显示旧价或 stale 收盘标签。此分支优先于缓存未命中的 `pending` 规则，不投递拉取、不借用他人证书；代码和简称仍返回，不据此将行情项改为混合来源的 `partial`。这是 v0.2.6 #8 与 §9 v0.2.7 验收第 9 条允许范围内的保守选择，避免把证书失效后的旧价当现价；未参与响应的旧缓存不贡献时点，与 A-12 一致。本人证书仍可用时的 stale 收盘回退不变；本裁定仅限 `/quotes`，其他个股/板块读入口不自动套用，差异与待补验收见 `T-A173.md` 的入口矩阵（本次不改，未验证）。
- **v0.2.x 补充（T-A173/T-A193，F3 裁定，304 与 SSE）**：个股页 `useQuote` 按 §1「条件请求」处理无响应体的 `304`，复用本次 `If-None-Match` 对应的 HTTP 实体。两类空态只以该项缓存实体的 `gaps` 是否含 `reason=data_licence_unavailable` 区分，禁止从 `unavailable`、`t=null` 或六字段为空推断证书状态。
  - **无证（A）**。同码最新适用 HTTP 项确立无证基线（`gaps` 含 `data_licence_unavailable`）时，价格、涨跌、成交量和成交额均显示「—」，隐藏 stale 收盘标签、行情时间和「行情截至」。SSE 到达后至 `304` 写回前，SSE 价与时点只在缓存内，页面各处（含徽标提示、读屏说明和缺口正文）均隐藏。命中 `304` 后按无证空态清空 SSE 价和时点，保留证书缺口。此基线下，`quote` 帧、心跳和 `data_licence` 事件均保持隐藏。唯一恢复信号是个股 `/quotes` 的新 `200` 且该项无 `data_licence_unavailable`，包括 `['me']` 失效后重取得到的同类响应。
  - **持证缺行情（B）**。同码最新适用 HTTP 项确立的 T-A193 空态基线要求 `price`、`change_pct`、`volume`、`amount`、`t` 和 `data_as_of` 六字段均为 `null`、`data_status=unavailable`，且存在 `key="quotes"`、reason 为 `not_yet_published`（#850 起现行）的缺口，前端 `isEmptyMarketQuote` 仍兼容旧值 `no_source`。在此基线下，同一有效请求命中 `304` 时，保留提交时同码的 SSE 合并缓存，包括价格、`t` 和 `data_as_of`。服务端 `quotes_read.read_quotes` 对已确认停牌项的 `quotes` 缺口返回 `suspended`。现行前端未将该停牌项纳入此基线，`304` 复用该停牌项时会用它覆盖 SSE 价格、`t` 和 `data_as_of`。停牌纳入同一空态基线的前端处理未落地、未验证。仅在同码最新适用 HTTP 项确立无证基线（`gaps` 含 `data_licence_unavailable`）或上述 T-A193 空态基线时，`data_status` 与 `gaps` 只由新 `200` 更新，`304`、SSE 帧与心跳均保留两者原值。持证有行情的心跳计龄回归（t-f45）保持不变。持证有价项（含 `quotes.close_pending` 等带价缺口、日线回退和 stale 收盘）沿用既有计龄规则。达到过期条件时，`withQuoteFreshness` 将 `fresh` 计龄为 `stale`，保留原 `t` 和 `data_as_of`。持证缺行情收到新 `200` 空项时，按服务端值清空上述六字段。SSE 合并后的「截至」取合并后的 `data_as_of`。有价时与 `data_status=unavailable` 徽标如何并呈，未验证，待走页确认。
  - **SSE 发布与续传**。证书条件只用于上述个股展示。发布与续传沿用 §8 的既有规则，失效前已发布的事件仍按原规则续传。个股消费端仅在同码最新适用 HTTP 项确立上述无证或 T-A193 空态基线时，才适用心跳保留 `data_status` 和 `gaps` 的规则。客户端收到新 `200` 无证空态时清空缓存中的六个行情字段。联调无证帧为合成构造，生产是否向无证账号发布 `quote` 未验证。

**304 用例（实现阶段验收，未验证）**

| 用例 | 操作与预期 |
|---|---|
| 304-1 | 同码最新适用 HTTP 项为无证 `200`（`gaps` 含 `data_licence_unavailable`）→ 同码 SSE 帧 → 心跳 → 带 `If-None-Match` 命中 `304`。帧到达后页面价、涨跌、量额始终为「—」，无 stale 收盘标签、行情时间或行情截至。此无证基线下，SSE 帧、心跳和 `304` 均保留 `data_status` 和 `gaps`。`304` 写回后缓存 `price`、`t`、`data_as_of` 均为 `null`。 |
| 304-2 | 同码最新适用 HTTP 项为持证缺行情的 T-A193 `200` 空态（六字段为 `null`、`data_status=unavailable`，存在 `key="quotes"`、reason 为 `not_yet_published` 的缺口，前端兼容旧值 `no_source`）→ 同码 SSE 帧 → 心跳 → 同一有效请求命中 `304`。此空态基线下，SSE 帧、心跳和 `304` 均保留 `data_status` 和 `gaps`。最终缓存保留 SSE 价格、`t` 和 `data_as_of`。已确认停牌的 `suspended` 项见上文（B），现行前端命中 `304` 并复用该空项时会覆盖 SSE 价格、`t` 和 `data_as_of`，停牌纳入同一基线的前端处理未落地、未验证。 |
| 304-3 | 分别验证无证 → 新 `200` 恢复持证有价，以及持证有价（含已合并 SSE）→ 新 `200` 无证空态。两次都按新 `200` 整项替换，分别恢复展示和清空六字段。另验持证缺行情的新 `200` 合法空项清空六字段。 |
| 304-4 | 分别在取消、切码（含切回同码）、换号和登出后交付旧 `304`。废弃请求不得写入新账号、新码或切回后的查询缓存，也不得在登出后恢复旧会话缓存。 |
| 304-5 | 首次无查询缓存（`undefined`）且有效 `304` 有可复用的 HTTP 实体时，以解析出的同码项填充，找不到同码项则填 `null`。已有整项 `null` 时保留该清空结果。 |

**入口与逐入口验收（待实现验证）**

| 入口 | 是否受影响 | 验收方式 |
|---|---|---|
| `GET /quotes`（个股 `useQuote`） | 是，个股缓存和展示按上文处理 | 经条件请求跑 304-1 至 304-5，检查最终缓存与新 `200` 的合法空态清空。 |
| `GET /terminal` | 不受影响，沿用各自口径（§7.3、§8） | 不改动，回归不变（未验证）。 |
| `GET /today` | 不受影响，沿用各自口径（§7.3、§8） | 不改动，回归不变（未验证）。 |
| `GET /securities/{code}` | 不受影响，沿用各自口径（T-A194、§7.3） | 不改动，回归不变（未验证）。 |
| `GET /securities/{code}/bars` | 不受影响，沿用各自口径（T-A194、§7.3） | 不改动，回归不变（未验证）。 |
| SSE `quote`（§8） | 仅影响个股消费结果 | 用直播和重放的合成行情帧验证 304-1、304-2。无证基线下展示持续隐藏。仅在同码最新适用 HTTP 项确立上述无证或 T-A193 空态基线时，适用心跳保留 `data_status` 和 `gaps` 的规则。持证有行情的心跳计龄回归（t-f45）保持不变。 |
| SSE `data_licence`（§8） | 仅影响个股恢复展示的判定 | 验证事件及 `['me']` 失效本身保持无证空态，取得符合条件的 `/quotes` 新 `200` 后才开放展示。 |
| 个股页 `StockHeader` | 是 | 走页验无证时 SSE 到达前、到达后至 `304` 前及 `304` 后的价、涨跌、量额、收盘标签和行情时间，再验新 `200` 的失效与恢复。 |
| 个股页 `DataStatusTag` | 是 | 无证时逐阶段检查徽标的悬浮、键盘和读屏说明均隐藏「行情截至」，保留证书原因。持证缺行情的有价与徽标并呈待走页，未验证。 |
| 个股页 `GapNote` | 是 | 无证时检查缺口正文保留证书原因和现有设置入口、隐藏行情截至。 |

### 1.2 分页（游标）
- 请求：`?limit=`（默认 50，最大 200）`&cursor=`（不透明字符串）。
- 响应：`{"items": [...], "next_cursor": "string | null"}`；`next_cursor=null` 表示最后一页。排序固定且稳定（默认 `created_at desc, id desc`），各接口另注明。
- 少量小集合接口（枚举、设置）直接返回数组或对象，不分页（注明"不分页"）。
- 游标不透明（v0.2.9 内，T-B46/T-B47 裁定）：服务端签名，客户端不得解析或拼接；OpenAPI 只声明 `string`（≤2048 字符），有效性无法用 schema 表达。伪造、篡改、过期，或与本次筛选、排序参数不一致的游标一律 `400 INVALID_CURSOR`。契约测试（schemathesis）对 `cursor` 参数的 `400 INVALID_CURSOR` 按预期处理。

### 1.3 认证与安全
- **会话 Cookie** `sid`：`HttpOnly; Secure; SameSite=Lax; Path=/`；服务端会话存 Redis，空闲 7 天滑动过期、自登录起 30 天绝对过期（均可配置，plan 6.1 `config/auth.yaml` `session.*`）；V1 不提供“记住我”。登录与修改密码时轮换会话（新 `sid` 与新 `csrf_token`，旧会话作废）；改角色、禁用、驳回、管理员重置密码时吊销该用户全部会话。
- **CSRF**：登录成功后响应体与 Cookie `csrf_token`（非 HttpOnly）给出令牌；所有 `POST/PUT/PATCH/DELETE` 必须带头 `X-CSRF-Token`，缺失或不符 → `403 CSRF_FAILED`。响应体 `csrf_token` 与 Cookie 值相同，以 Cookie 为准（双提交：服务端用常数时间比较请求头、Cookie 与会话内令牌，三者须一致）；响应体值只供读不到 Cookie 的客户端兜底（v0.2.4 #13）。
- **CSRF 登录前白名单（v0.2.9 #30，csrf-frontend 遗留裁定）**：只有 `POST /auth/login`、`POST /auth/register` 不校验 `X-CSRF-Token`（调用时既没有会话，也没有 `csrf_token` Cookie）；白名单以本条为准，以后新增的端点一律不在白名单内。其余所有 `POST/PUT/PATCH/DELETE`（含 `/auth/logout`、`/auth/password`、`POST /imports` 等 multipart 上传、`/admin/*`）都按上条校验；`GET`/`HEAD`/`OPTIONS` 不校验。白名单内两个端点带了 `X-CSRF-Token` 头或 `csrf_token` Cookie 时忽略，不报错；请求带 `Origin` 头且不是本站源（部署配置的站点地址）→ `403 CSRF_FAILED`（防登录 CSRF），不带 `Origin` 的非浏览器客户端照常处理（plan 第 9 节问题 84）。白名单外的写请求没有有效会话 → `401 AUTH_REQUIRED`，不是 `403 CSRF_FAILED`。前端收到 `403 CSRF_FAILED` 时提示刷新页面，不自动重试。
- **判定顺序（v0.2.9 #30）**：从先到后——① 网关与全局上限（都在路由之前）：请求行（URI，含查询串）超过网关上限 → `414 URI_TOO_LONG`（nginx 返回，最先判定，后端收不到该请求；v0.2.9 内，T-T 复测补 414）；请求体超过全局上限 → `413 PAYLOAD_TOO_LARGE`（中间件，路由之前）；② 路由：路径不存在 → `404 NOT_FOUND`，方法不允许 → `405`；③ 认证：`/admin/*` 不是已登录的 `role=admin` → `404`（含缺 CSRF 的请求）；其他 🔒 端点没有有效会话 → `401 AUTH_REQUIRED`，账号非 `approved` → `403 ACCOUNT_NOT_APPROVED`；④ 写请求的 CSRF 不通过 → `403 CSRF_FAILED`（白名单端点改为上条的 `Origin` 校验）；⑤ 功能开关：`POST /auth/register` 在 `closed`（及邀请功能未上线的 `invite`）时 → `503 REGISTRATION_CLOSED`，先于该端点的 `Origin` 校验与请求体解析（#16）；无请求体的 `POST /me/data-licence/test` 的 `503 MAINTENANCE` 在此判断；⑥ 请求体与参数格式 → `400 VALIDATION_ERROR`（含非法 JSON）；有请求体的 `PUT`/`PATCH /me/data-licence` 的 `503 MAINTENANCE` 在此之后（#18 不变）；⑦ 之后是各端点自身的判断（资源归属 `404` → 状态 `409` → 业务 `409`/`422`/`503` 等），以各端点说明为准。框架的请求体解析不得先于 ③④：未登录发非法 JSON → `401`，已登录缺 CSRF 发非法 JSON → `403 CSRF_FAILED`。`429 RATE_LIMITED` 的位置保持各端点原有规定；部署层返回的全局维护页不在本顺序内。
- **静态资源与允许方法（CI ST205 澄清，v0.2.9 内）**：请求的完整路径命中已注册的静态路径时，先选定该静态资源，再判断方法；同一静态路径分开注册的方法合并为该资源的允许集合，不能并入模板路径对该文字的正则匹配。例如 `/suggestions/refresh` 只有 `POST`：其他方法返回 `405 METHOD_NOT_ALLOWED`，`Allow` 与 `details.allowed` 均只列 `POST`，不得因 `/suggestions/{identifier}` 匹配到 `refresh` 而广告 `GET`。实际路由分派与允许方法计算必须一致；同一路径独立注册 `GET`/`PUT` 时两者仍须列全，`HEAD` 只在实际显式支持时列出。未命中静态路径时沿原模板路由及参数校验；合法 UUID 详情请求和非保留文字的参数错误语义不变。全局上限及 `/admin/*` 隐藏规则仍优先：非管理员一律 `404`、不带 `Allow`；本条不新增匿名访问、鉴权或 CSRF 例外。
- **权限**：未登录 → `401 AUTH_REQUIRED`；账号非 `approved` → `403 ACCOUNT_NOT_APPROVED`（以上两条均不适用于 `/admin/*`）；`/admin/*`：不是已登录的 `role=admin` 时（含未登录）一律 `404 NOT_FOUND`，与不存在的路径无法区分（不泄露管理端存在性；先于本节其他校验，v0.2.1）。用户只能访问自己的资源，访问他人资源一律 `404 NOT_FOUND`（不泄露存在性）。
- **合规门槛**：**无**（v0.2.5 作废原有的测评与同意门槛，`CONSENT_REQUIRED` 不再存在）。标 ⚖ 的建议类接口（`/today`、`/suggestions*`、`/daily-reports*`、`/signals*`、`/candidate-signals*`、`/plan-drafts*`、`/candidates*`（v0.2.9 T-A11）、`/stream` 中标 ⚖ 的事件）只表示“输出是规则信号”：前端须在其旁固定展示免责提示（`docs/strategies/compliance/disclaimer.md`：“本工具仅供个人研究参考，不构成投资建议。候选信号由规则自动生成，数据可能延迟或出错，盈亏自负。”），服务端不拦截。`POST /imports`、`POST /trades` 也不需要单独同意。
- **限速**：超限 `429 RATE_LIMITED`，头 `Retry-After`（秒）。
- **`/admin/*` 不进 openapi（v0.2.8，架构师裁定）**：所有 `/admin/*` 路由以 `include_in_schema=False` 注册，公开的 `openapi.json` 与 `/docs` 中没有它们（与上面的 404 规则一致，不向非管理员暴露管理端路径）。管理端的请求和响应结构**以本契约为准**（§5.1 `AdminDataLicence`、`IngestLicenceStatus` 等，§7.9），由契约测试逐接口校验（§9），不得依赖 `openapi.json` 生成管理端类型；前端管理页类型按本契约手写。“`openapi.json` 与本文不一致时改代码”只适用于非 `/admin/*` 路径。
- 敏感字段一律掩码输出（如 `shareholder_code_masked: "A00****000"` 为格式示意），任何接口都不返回原始股东代码、资金账号或原始上传文件内容。

---

## 2. 统一错误格式
```json
{"error": {"code": "VALIDATION_ERROR", "message": "参数校验失败", "details": {"fields": [{"field": "limit", "issue": "must be <= 200"}]}, "request_id": "req_9f8e7d"}}
```
| 字段 | 类型 | 说明 |
|---|---|---|
| `error.code` | string | 机器可读错误码（第 4 节），稳定 |
| `error.message` | string | 中文可读信息，可变，客户端不得据此判断逻辑 |
| `error.details` | object \| null | 结构化细节，按错误码约定 |
| `error.request_id` | string | 与响应头 `X-Request-Id` 一致 |

---

## 3. 枚举（`GET /meta/enums` 返回同一份，不分页）
| 枚举 | 取值 |
|---|---|
| `account_status` | `pending` `approved` `rejected` `disabled` |
| `role` | `user` `admin` |
| `epistemic_type` | `fact` `estimate` `hypothesis` `execution` |
| `horizon` | `intraday_t` `short` `swing` `long` |
| `dimension` | `technical` `capital` `fundamental` `sentiment` `sector_market` `news` |
| `dimension_view` | `bullish` `bearish` `neutral` `unknown` |
| `rule_role` | `entry` `hold` `weakening` `exit` `filter` `veto` `counter` `invalidation` |
| `action` | `buy` `add` `hold` `reduce` `sell` `wait` |
| `t_leg` | `sell_first` `buy_first` （仅 `intraday_t`） |
| `confidence_level` | `high` `medium` `low` |
| `consensus_status` | `unanimous` `divergent` `single` `none` |
| `strategy_eval_state` | `entry_ok` `not_triggered` `hold_ok` `weakening` `exit_signal` `vetoed` `insufficient_data`（单个模板对单只证券的评估结果；`not_triggered`=数据完整、无否决、核心入场条件未全部满足 → 映射为 `wait`，不生成候选信号） |
| `executability_status` | `executable` `blocked` `not_applicable`（至少一个候选信号无未解除原因 → `executable`；全部被阻断 → `blocked`；没有候选信号 → `not_applicable`） |
| `suggestion_origin` | `daily_batch` `intraday_event` `manual_refresh` |
| `suggestion_status` | `active` `superseded` `invalidated` `expired` |
| `risk_control` | `stop_take`(RC1) `position_cap`(RC2) `total_exposure`(RC3) `sector_concentration`(RC4) `loss_streak_drawdown`(RC5) `plan_violation`(RC6) |
| `risk_level` | `info` `warning` `critical`（只用于 `RiskFlag.level`） |
| `card_risk_level` | `normal` `high`（L1 卡片的策略风险等级，与 `risk_level` 无关；`high` 的卡片在晋级和展示时附加风险提示；手动启用**不需要确认**，前端在启用开关旁固定展示风险说明，v0.2.6 T006e） |
| `market_regime` | `uptrend` `range` `downtrend` |
| `signal_kind` | `rule_flip`（某条规则由不满足变满足或反之） `breakout`（突破区间上沿） `breakdown`（跌破区间下沿） `vwap_deviation`（偏离分时均价） `volume_spike`（放量） `limit_up_touch` `limit_down_touch` `limit_open`（涨跌停打开） `invalidation_near`（接近失效条件或止损位） `stop_hit`（触及止损/止盈价位，只提示） `suspended`（停牌/复牌） `data_stale`（行情变旧） |
| `market_session` | `non_trading_day` `pre_open` `call_auction` `morning` `lunch_break` `afternoon` `closing_auction` `closed`（北京时间；按交易日历与板块规则计算） |
| `bar_freq` | `1m` `d` `w` |
| `bar_adjust` | `none` `qfq` `hfq`（`1m` 只支持 `none`） |
| `registration_mode` | `closed`（V1 默认）`invite` `open`（保留，V1 不用） |
| `notification_target_type` | `suggestion` `candidate_signal` `plan_draft` `plan` `daily_report` `import_batch` `reconciliation` `strategy_version` `none` |
| `notification_kind` | `suggestion_change` `invalidation` `daily_report` `alert` `import` `system` `reason_released` `plan_draft_ready` `plan_triggered` `strategy_health` `data_licence` |
| `notification_ref_type` | `signal` `plan_condition`（`refs[].type`；`signal` 的 `id` = `signal_events.id`，`plan_condition` 的 `id` = `plan_conditions.id`，见 §7.8 通知合并） |
| `severity` | `info` `attention` `important` |
| `channel` | `in_app` `email` `wecom_app`（预留） |
| `data_status` | `fresh` `stale` `pending` `partial` `unavailable`（含义见 1.1） |
| `gap_reason` | `no_source` `not_yet_published` `upstream_error` `quota_deferred` `user_input_missing` `data_licence_unavailable` `not_applicable` `suspended`（`gaps[].reason`，§1.1；v0.2.6 加 `data_licence_unavailable`；v0.2.8 加 `not_applicable`；v0.2.10 加 `suspended`，只用于 §7.3 规定的确证停牌） |
| `data_provider` | `mairui` `user_import` `user_input` `system` `exchange`（`Evidence.provider` 与 `ProviderRef.provider`；`system` = 系统计算；v0.2.3 起 `Evidence.provider` 只用此枚举，没有 `local`；v0.2.7 加 `exchange` = 沪深北交易所公开证券列表（T007），只用于证券公开主数据，且只在 Q2 / T-A04 确认来源为交易所公开列表时使用；若确认改由管理员本人证书拉取，则这些字段的 `provider` 为 `mairui`） |
| `source_kind` | `market_data` `disclosure` `user_input` `system_calc`（证据来源类别，plan 3.1） |
| `trade_side` | `buy` `sell` |
| `import_status` | `uploaded` `parsing` `previewed` `committed` `failed` `discarded` `reverted`（v0.2：`preview_ready`→`previewed`，`confirmed`→`committed`） |
| `import_severity` | `error` `warning` |
| `import_scope` | `file` `row` `field` |
| `import_row_status` | `ok` `warning` `error` `skipped` |
| `dedup_status` | `new` `duplicate_in_db` `duplicate_in_file` `possible_duplicate_of_manual` |
| `reconciliation_status` | `matched` `diff` `not_imported` |
| `reconciliation_item_kind` | `quantity_mismatch` `missing_in_broker` `missing_in_ours` `cost_differs` `cash_gap` `cash_chain_break` |
| `card_completeness` | `draft` `documented` `runnable_candidate` `promoted` `retired` |
| `lifecycle` | `draft` `simulating` `published` `observing` `retired` |
| `instance_status` | `proposed` `active` `paused` `archived` |
| `candidate_signal_state` | `open` `drafted` `blocked` `released` `confirmed` `dismissed` `expired` `invalidated` `superseded` |
| `candidate_signal_event_cause` | `executability_check` `reason_released` `user` `expiry` `invalidation` `supersede`（v0.2.9；`/candidate-signals/{id}/events` 的 `cause`；确认草案与用户忽略都为 `user`；v0.2.9 #30：信号创建事件为 `executability_check`，→`drafted` 为 `user`） |
| `research_candidate_status` | `researching` `watching` `dropped` `planned`（v0.2.9 T-A11；研究候选状态，§6.0；`planned` 只由系统写入） |
| `research_candidate_origin` | `strategy_screen` `suggestion` `manual` `from_stock`（v0.2.9 T-A11；与库表 CHECK 一致；本版 `POST /candidates` 不接受 `strategy_screen`，§7.7A） |
| `candidate_decision` | `continue` `watch` `drop`（v0.2.9 T-A11；分别把研究候选状态置为 `researching`、`watching`、`dropped`） |
| `reason_code` | 见 6.1（23 个；v0.2.5 删 `PROFILE_OR_CONSENT_MISSING`，T-A238 新增 `SAME_TEMPLATE_COOLDOWN`） |
| `reason_status` | `active` `released` `obsolete` |
| `check_on` | `tick` `daily_close` `schedule` `holding_change` `cash_update` `import` `plan_change` `user_action` |
| `release_kind` | `expr` `time` `event` `user_action` |
| `plan_draft_status` | `pending` `confirmed` `discarded` `expired` `stale` |
| `plan_origin` | `manual` `plan_draft` |
| `restriction_kind` | `blocklist` `cooling_off` `mute` |
| `suggestion_user_action` | `viewed` `dismissed` `draft_requested` `draft_confirmed` `reason_manually_released` `acted_trade_linked`（没有 `converted_to_plan`） |
| `feature_status` | `declared` `verified_doc` `verified_live` `gap` `deprecated` |
| `gate` | `G1` `G2` `G3` `G4` `G5` `G6` `G7`（plan.md 2.5.13 的晋级门禁；**不同于** `CandidateSignal.gate_results[].gate` 中的运行时闸门名） |
| `llm_task` | `suggestion_rationale` `daily_report_stock` `daily_report_summary` `strategy_divergence` `announcement_title_digest` |
| `health_status` | `ok` `degraded` `down`（`/health/ready` 的 `status`） |
| `component_health` | `ok` `error`（`/health/ready` 的 `db`、`redis`） |
| `ingest_health` | `ok` `stale` `paused` `unknown`（`unknown` = Redis 不可用，无法判断） |
| `data_licence_status` | `not_set` `pending_verification` `active` `invalid` `expired` `quota_exceeded` `ip_limited` `paused_by_admin`（v0.2.6，plan 2.1B） |
| `data_licence_tier` | `free` `trial` `monthly` `annual` `diamond` `other`（v0.2.6；用户自报的麦蕊证书档位，决定默认每分钟上限） |
| `security_type` | `stock` `cdr` `etf` `index`（v0.2.7；v0.2.8 加 `etf`，见 v0.2.7 未决 Q3、plan 第 9 节问题 53；可转债本版不收录） |
| `board` | `main` `chinext` `star` `bse`（v0.2.7） |
| `listing_status` | `listed` `delisting_period` `delisted` `missing_from_list`（v0.2.7；`missing_from_list`=麦蕊或历史数据中有、但交易所当前列表中找不到，T007 §5；**停牌不是上市状态**，用 `SecurityProfile.suspended` 表示） |
| `security_risk_flag` | `st` `star_st` `delisting`（v0.2.7；同时命中时取最高一项：`delisting` > `star_st` > `st`。含义（v0.2.9 内，T-O11 评审裁定）：`st` = 其他风险警示（ST），`star_st` = 退市风险警示（*ST），`delisting` = 证券简称带“退”的退市整理标记；退市整理期这一上市状态另用 `listing_status=delisting_period` 表示） |
| `security_match_kind` | `code_exact` `name_exact` `initials_exact` `code_prefix` `name_prefix` `initials_prefix` `name_contains` `former_name` `former_code` `fuzzy`（v0.2.7；按此顺序即排序层级） |
| `security_reconciliation_kind` | `vendor_stale_listed` `vendor_unknown` `quote_missing` `quote_conflict` `field_mismatch`（v0.2.9 内，T-A04；证券主数据对账差异，含义见 plan 4.6.4；只出现在 `/admin/securities/reconciliation`） |
| `security_reconciliation_source` | `mairui_lists` `mairui_real_all` `cninfo` `akshare`（v0.2.9 内，T-A04；与交易所主数据比对的一方；`mairui_*` 按证书比对，plan 4.6.4） |
| `report_period` | `q1` `h1` `q3` `fy`（v0.2.7） |
| `factor_category` | 麦蕊因子的 11 个分类，键名按 T003 的分类表定稿（v0.2.7）【待 T003 补测：分类中文名与键名对照】 |
| `announcement_category` | `periodic_report` `other`（v0.2.7；麦蕊只区分定期报告，原始分类放在 `category_raw`） |
| `sector_kind` | `industry` `concept`（v0.2.7） |
| `industry_taxonomy` | `sw_l1` `sw_l2` `csrc`（v0.2.7；板块资金的 `industry` 对应哪套分类【待 T003 补测】） |
| `instance_origin` | `classifier` `user` `system`（v0.2.7） |
| `instance_event_kind` | `created` `confirmed` `paused` `resumed` `params_changed` `archived`（v0.2.7） |
| `instance_sort` | `created_at_desc`（默认） `updated_at_desc` `strategy_name_asc`（v0.2.7） |
| `sector_sort` | `main_net_desc`（默认） `main_net_asc` `change_pct_desc` `change_pct_asc`（v0.2.7） |
| `alert_origin` | `plan_condition` `holding_event` `user_custom`（v0.2.7；plan 3.3 `alert_rules.origin`） |
| `alert_status` | `new` `read` `checked` `acted` `dismissed`（v0.2.7；plan 3.3 `alerts.status`） |
| `plan_condition_kind` | `trigger` `invalidation`（v0.2.7；plan 3.3 `plan_conditions.kind`） |
| `plan_status` | `active` `triggered` `done` `cancelled`（v0.2.9 #30，plan 第 9 节问题 59、80；操作计划状态，§7.7B；`done`、`cancelled` 为终态，只由用户经 `/plans/{id}/close` 写入；系统只做 `active`→`triggered`，不自动关闭计划） |
| `plan_condition_type` | `price_above` `price_below` `pct_change` `indicator` `event` `date` `custom`（v0.2.9 #30；plan 3.3 `plan_conditions.type`；本版写入只接受 `price_above` `price_below` `pct_change` `date` `custom`，`indicator`、`event` → `400 VALIDATION_ERROR{issue:"not_supported"}`（plan 第 9 节问题 83）；`custom` 不自动判定） |
| `data_gap_scope` | `user` `account` `security` `market`（v0.2.7） |

---

## 4. 错误码表
| HTTP | code | 场景 | `details` |
|---|---|---|---|
| 400 | `VALIDATION_ERROR` | 参数/请求体校验失败 | `{fields:[{field, issue}]}` |
| 400 | `INVALID_CURSOR` | 游标无效或过期；v0.2.7 写明：游标与本次请求的筛选或排序参数不一致时也返回此码 | — |
| 401 | `AUTH_REQUIRED` | 未登录或会话过期 | — |
| 401 | `INVALID_CREDENTIALS` | 用户名或密码错误（不区分哪一项） | — |
| 403 | `ACCOUNT_NOT_APPROVED` | 账号待审核/已驳回/已禁用 | `{status}` |
| 403 | `ACCOUNT_LOCKED` | 连续失败临时锁定 | `{retry_after_s}` |
| 403 | `CSRF_FAILED` | CSRF 令牌缺失/不符 | — |
| 403 | `FORBIDDEN` | 角色不足（保留；`/admin/*` 不使用，一律 404，见 §1.3） | — |
| 403 | `ENTITLEMENT_LIMIT_REACHED` | 超出套餐权益上限（自选数、重点关注数、导入次数、LLM 解释次数等） | `{key, limit, current}` |
| 404 | `NOT_FOUND` | 资源不存在或不属于当前用户；v0.2.7 起，用北交所旧代码访问 `/securities/{code}*` 时也返回此码并带 `superseded_by`（新代码），其余情况无 `details` | `{superseded_by: string}`（只在北交所旧代码时） |
| 405 | `METHOD_NOT_ALLOWED` | 路径存在但方法不支持；响应头 `Allow`。非管理员（含未登录）访问 `/admin/*` 一律按 `404 NOT_FOUND` 返回，不带 `Allow` 头 | `{allowed: string[]}` |
| 413 | `PAYLOAD_TOO_LARGE` | 请求体超过网关/框架上限（v0.2.3 补充）；应用层文件超限仍用 `422 IMPORT_FILE_ERRORS`。v0.2.9 内写明（评审 f72b8c7 裁定）：这是全局规则，由中间件在路由之前判断，先于任何接口自身的判断（含注册关闭时的 `503 REGISTRATION_CLOSED`） | `{max_bytes}`（= plan 6.1 `imports.max_request_bytes`；nginx 返回时可省略） |
| 414 | `URI_TOO_LONG` | v0.2.9 内（T-T 复测补 414）：请求行（URI，含查询串）超过网关上限。**级别**：网关——由 nginx 在任何 location 与路由之前返回，后端收不到该请求，也从不产生此码；**范围**：全局，所有路径与方法（含 `/admin/*`、未登录请求；判定顺序见 §1.3 ①，先于 413）；`message` 固定为“请求地址过长”；信封与 413 同形（`error.code`、`message`、`details`、`request_id`），响应头带 `X-Request-Id`、`Cache-Control: no-store`；名称与状态码与后端 OpenAPI（6670b10）一致 | `{max_bytes}`（= nginx `large_client_header_buffers` 单个缓冲区大小，当前 8192） |
| 409 | `CONFLICT` | 唯一约束冲突（如用户名已存在；v0.2.9 T-A11：同一证券已有进行中的研究候选） | `{field}`；研究候选重复时另带 `existing_id: uuid`（本人已有的那条候选） |
| 409 | `IDEMPOTENCY_CONFLICT` | 同一幂等键、不同请求体 | — |
| 409 | `VERSION_CONFLICT` | 乐观锁版本号不符（`If-Match`/`base_version_no`） | `{current_version_no}`；测评时为 `{current_version: string}` |
| 409 | `IMMUTABLE_RESOURCE` | 试图修改不可变对象（建议、已发布策略版本、日报、成交原记录、已归档的策略实例（v0.2.7）） | — |
| 409 | `DATA_LICENCE_IN_USE` | 该证书已绑定到另一个账号（一张证书只能由一位用户使用；v0.2.6） | — |
| 409 | `DATA_LICENCE_NOT_SET` | 本人尚未设置数据证书（PATCH 或测试证书时） | — |
| 409 | `DATA_LICENCE_UNAVAILABLE` | 需要触发拉取的写操作（如手动刷新、按需拉取）而本人证书不可用；读接口不返回此错误，改用 `data_status` + `gaps` | `{status: data_licence_status}` |
| 422 | `IMPORT_FILE_ERRORS` | 文件级 error：上传阶段（空文件、过大、类型不符、行数超限，此时**不创建批次**），或确认时批次仍有文件级 error | `{findings: ImportFinding[]}`（code 见 §4.1） |
| 422 | `IMPORT_ROW_ERRORS` | `mode=all` 确认时仍有 error 行 | `{error_rows: int}` |
| 422 | `IMPORT_WARNINGS_UNACKNOWLEDGED` | 有未处理的 `needs_action` warning，且 `acknowledge_warnings≠true` | `{codes: string[], count: int}` |
| 422 | `IMPORT_NOTHING_TO_COMMIT` | 确认时没有可写入的行（只有表头、全部重复、全部错误等） | — |
| 422 | `STRATEGY_INVALID_CONFIG` | 策略配置校验失败（未知因子、表达式语法、参数越界） | `{errors:[{path, issue}]}` |
| 422 | `STRATEGY_EXPR_FORBIDDEN` | 规则表达式含非白名单字段或运算 | `{rule_id, token}` |
| 409 | `STRATEGY_VERSION_PUBLISHED` | 已发布版本不可修改 | `{version_no}` |
| 403 | `STRATEGY_NOT_OWNED` | 修改内置策略或他人策略（须先复制） | — |
| 422 | `STRATEGY_HORIZON_MISMATCH` | 给股票绑定的策略不支持所选周期 | `{strategy_key, horizons}` |
| 422 | `STRATEGY_SYSTEM_ONLY` | 该策略 `mount_policy=system_only`（如 H-01），只能由系统挂载，用户不能创建实例（plan 2.5.14 T-R15 裁定第 2 条） | `{strategy_key}` |
| 422 | `RISK_CONTROL_INVALID_PARAMS` | 风控阈值越界 | `{control, fields}` |
| 409 | `SUGGESTION_SUPERSEDED` | 对已被取代的建议执行动作 | `{current_id}` |
| 409 | `SUGGESTION_REFRESH_TOO_FREQUENT` | 手动刷新过于频繁（受权益 `realtime.min_notify_interval_s` 约束） | `{retry_after_s}` |
| 422 | `SUGGESTION_INSUFFICIENT_DATA` | 必备字段缺失，未生成建议（0A.2 缺一不可） | `{missing:[string]}` |
| 409 | `INVALID_STATE_TRANSITION` | 状态机不允许的跃迁（第 6.0 节）。`allowed` 是**用户从 `from` 出发、通过接口可以到达的目标状态**（不含系统专用转换），按该对象状态枚举的顺序排列；没有可达状态时为 `[]`（v0.2.7 写明）。候选按到期时点拒绝 dismiss 的规则见 §7.6 | `{from, to, allowed}` |
| 409 | `STRATEGY_VERSION_NOT_RUNNABLE` | 模板版本不是 `published`/`observing`（例如 simulating、retired） | `{lifecycle}` |
| 422 | `STRATEGY_PARAM_OUT_OF_RANGE` | 参数覆盖超出 param_schema 的 min/max/choices | `{param, min, max, choices}` |
| 422 | `INSTANCE_SCOPE_INVALID` | 实例作用范围不合法（例如 security 范围缺少代码，或代码不在账户/自选中；v0.2.8：证券为 ETF，策略不对 ETF 运行；v0.2.8 补充：代码不在证券主数据中） | `{scope}`；ETF 时为 `{scope, security_code, security_type: "etf", issue: "security_type_not_supported"}`（v0.2.8）；代码不在证券主数据中时为 `{scope, security_code, issue: "unknown_security"}`（v0.2.8 补充） |
| 422 | `PROMOTION_GATES_NOT_MET` | 晋级或上线时门禁未通过 | `{gates:[{gate, result}]}` |
| 422 | `PROMOTION_WARN_UNACKNOWLEDGED` | 批准时有 `warn` 门禁未列入 `ack_warn_gates`（T-A18） | `{gates: string[]}` |
| 409 | `PROMOTION_STALE` | 审核绑定的版本或内容哈希已变化（卡出新版本或内容改动），审核作废（T-A18） | `{current_version_id}` |
| 401 | `REAUTH_FAILED` | G7 决定或晋级时重新输入的密码不对（T-A20） | — |
| 403 | `HUMAN_SESSION_REQUIRED` | G7 决定或晋级未经浏览器交互登录会话（API token、服务账号、代理凭据，T-A18） | — |
| 422 | `CARD_IMPORT_INVALID` | 导入器校验研究员文档失败（plan.md 2.5.14，只在管理端/CI 出现） | `{file, block, errors:[{path, issue}]}` |
| 422 | `COMPLIANCE_LINT_FAILED` | 用户可见文案含禁用词 | `{terms}` |
| 500 | `SIGNAL_NOT_EXPLAINABLE` | 内部：信号缺少可解释字段，已拒绝写入（只出现在日志和管理端，不返回给普通用户） | `{missing}` |
| 422 | `PLAN_REQUIRES_EXPLAINABLE_SIGNAL` | 草案引用的信号没有通过的规则引用（只有模型输出） | `{signal_ids}` |
| 409 | `SIGNAL_NOT_EXECUTABLE` | 信号仍有生效的不可执行原因 | `{reason_ids}` |
| 409 | `PLAN_DRAFT_STALE` | 草案已过期，或依据的数据/持仓已变化 | `{status}` |
| 422 | `CHECKLIST_INCOMPLETE` | 判断清单必答项未答 | `{missing}` |
| 422 | `RISK_ACK_REQUIRED` | 未确认风险提示 | — |
| 422 | `DEVIATION_ACK_REQUIRED` | 数量或价格超出草案区间，且未确认偏离 | `{fields}` |
| 409 | `REASON_NOT_MANUALLY_RELEASABLE` | 该原因可由系统判断，不能手动解除 | `{code}` |
| 503 | `REGISTRATION_CLOSED` | 注册已关闭（`registration_mode=closed`，V1 默认） | — |
| 503 | `FRESH_DATA_REQUIRED` | （v0.1 名为 `DATA_STALE`）只用于**明确要求最新数据**的操作（例如手动刷新建议 `manual_refresh`），而行情已陈旧；读接口一律返回 200 加 `data_status`，不报此错。与原因码 `DATA_STALE` 的区别：原因码挂在候选信号上、表示“这个信号因数据陈旧暂不可执行”，随数据恢复自动解除；本错误码表示“这次请求没有执行” | `{data_as_of}` |
| 503 | `CALENDAR_NOT_COVERED` | 请求日期不在受审交易日历的覆盖范围内（T-A12），不按工作日猜测 | `{date, coverage_start, coverage_end}` |
| 503 | `INGEST_PAUSED` | 采集服务被管理员暂停或冷备切换中（只用于需要触发拉取的操作） | — |
| 503 | `LLM_UNAVAILABLE` | 所有 LLM 路由失败（只在显式请求 LLM 时返回；建议本身回落模板，不报错） | `{task}` |
| 429 | `LLM_BUDGET_EXCEEDED` | LLM 日预算用尽 | `{task, budget}` |
| 422 | `LLM_PROVIDER_TEST_FAILED` | 管理员测试连接失败 | `{provider_id, status, message}` |
| 502 | `UPSTREAM_ERROR` | 麦蕊返回错误（已映射，不含 licence） | `{provider:"mairui", upstream_code}` |
| 503 | `UPSTREAM_RATE_LIMITED` | `ingest` 令牌桶耗尽或上游限流，请求已排队（Web 进程不直连麦蕊） | `{retry_after_s}` |
| 503 | `UPSTREAM_UNAVAILABLE` | 上游不可用或证书过期，降级中 | — |
| 429 | `RATE_LIMITED` | 本站限速 | `{retry_after_s}` |
| 500 | `INTERNAL_ERROR` | 未预期错误 | — |
| 503 | `MAINTENANCE` | 维护模式；v0.2.8 补充：证书设置开关关闭（`DATA_LICENCE_SETTINGS_ENABLED=false`，生产默认）时 `PUT`/`PATCH /me/data-licence` 与 `POST /me/data-licence/test` 也返回此码（§7.1；`PUT`/`PATCH` 的请求体格式校验 `400` 先于此码，v0.2.9）。 | 证书设置关闭时信封含 `details: null`。其他路径可返回带 `issue` 的对象，现行示例见下段。待 #865 合入后生效：事务范围耗尽时为 `{"issue":"scope_unstable"}` |

主线 `MAINTENANCE` 信封中的 `details.issue` 取值包括 `market_rule_segment_missing`、`signal_snapshot_status_missing`、`legacy_signal_instance_missing`、`applicability_evaluator_pending`、`refresh_entitlement_not_defined`、`refresh_snapshot_id_mismatch` 和 `suggestion_view_not_available`。日报的 `reports.service.covered` 查不到请求日期的交易日历行时，返回 `503 MAINTENANCE`，`details.issue="CALENDAR_NOT_COVERED"`。本表的同名专码返回 `503 CALENDAR_NOT_COVERED`，其 `details` 为 `{date, coverage_start, coverage_end}`。

**事务范围耗尽（待 #865 合入后生效）**。§7 标明的 12 个 HTTP 入口在同一外层事务内进行范围发现，共享 3 次预算（含首轮）。每轮先发现已有行，再预锁并复核。仅范围变化触发重做。连续 3 轮均因范围变化而失效时，整笔事务回滚，零业务写入，返回 `503 MAINTENANCE`，`details` 为 `{"issue":"scope_unstable"}`。死锁（`40P01`）和锁超时（`55P03`）直接抛出原异常，不消耗范围重试预算，也不转为该 503。

### 4.1 导入提示码（`IMPORT_*`，出现在 `ImportFinding.code`，**不是** HTTP 错误码）
- 共 **46 个**：21 个 `error`（文件级 8、行/字段级 13）+ 25 个 `warning`（文件级 10、行/字段级 15）。`error` 阻止写入该文件或该行；`warning` 不阻止，`needs_action=true` 的需逐项处理或确认时统一接受默认处理。
- 对账差异**不是**提示码。完整带证券代码与金额的 `items` 仍只出现在 `GET /reconciliation`。`GET /reconciliation` 的顶层及 `GET /today`、`GET /daily-reports/{date}` 的 `reconciliation` 对象均按 §5.3 返回仅含 `kind`/`count`/`important` 的脱敏摘要 `diff_types`。`GET /daily-reports` 的 `items[].reconciliation` 非 `null` 时，该对象也按 §5.3 返回 `diff_types`。完整 `items` 不得出现在 `/today` 或日报。`IMPORT_CASH_CHAIN_BREAK`（单文件内逐行）与对账的 `cash_chain_break`（汇总结论）并存。
- 判定顺序、截断/“0 视为缺失”/撤单等规则见 plan.md 3.5A-1；本表与 plan.md 3.5A-1 的表由同一份数据生成，CI 比对两处逐行一致（§9）。消息模板中的 `{…}` 是 `params` 的键；股东代码、资金账号在 `params` 和 `message` 中一律先掩码。

| # | code | 级别 | 范围 | 消息模板 | 处理与是否可覆盖 | 测试夹具 / 提示 |
|---|---|---|---|---|---|---|
| 1 | `IMPORT_EMPTY_FILE` | error | file | 文件为空（0 字节或只有空白字符） | 不可覆盖；上传时即拒绝（`422 IMPORT_FILE_ERRORS`，不创建批次） | `empty.txt`；编码检测不得抛异常 |
| 2 | `IMPORT_FILE_TOO_LARGE` | error | file | 文件超过 {limit_mb} MB | 不可覆盖；上传时拒绝，不创建批次 | 生成器造 5 MB + 1 字节 |
| 3 | `IMPORT_UNSUPPORTED_FILE_TYPE` | error | file | 只支持 .txt / .csv 文本文件 | 不可覆盖；上传时拒绝（扩展名不符，或 NUL 字节占比 > 1% 视为二进制） | 生成器造含 NUL 的文件 |
| 4 | `IMPORT_TOO_MANY_ROWS` | error | file | 数据行超过 {limit} 行（默认 50,000） | 不可覆盖；请拆分文件 | 生成器 |
| 5 | `IMPORT_ENCODING_UNDETECTED` | error | file | 无法识别文件编码 | 可处理：用户在预览页手选编码后重新解析（`encoding_override`） | 生成器造随机字节文本 |
| 6 | `IMPORT_UNRECOGNIZED_FORMAT` | error | file | 无法识别文件格式，候选解析器：{candidates} | 可处理：用户手选解析器或手工列映射后重新解析 | 生成器造无表头文本 |
| 7 | `IMPORT_REQUIRED_COLUMN_MISSING` | error | file | 缺少必填列：{columns} | 可处理：只能把文件中**已存在**的列映射到缺失字段；**不得推算**（例如用金额 / 数量推价格） | `trades_missing_column.txt` |
| 8 | `IMPORT_ACCOUNT_MISMATCH` | error | file | 文件中的股东代码与所选账户已登记的不一致（按 HMAC 比较） | 可处理：改选账户，或确认“属于本账户的新股东代码”（写审计） | 生成器用两个不同的虚构股东代码 |
| 9 | `IMPORT_ROW_DECODE_ERROR` | error | row | 第 {row_no} 行无法按 {encoding} 解码 | 不可覆盖；**最先判定**。文件末尾不完整的多字节字符也归此码，不得因此整文件拒绝 | `trades_truncated_mid_char.txt` 行 5 |
| 10 | `IMPORT_ROW_TRUNCATED` | error | row | 第 {row_no} 行不完整（文件末行没有换行且列数不足） | 不可覆盖；**优先于** `ROW_COLUMN_MISMATCH`；残缺字段一律不入库 | `trades_truncated_last_line.txt` 行 7 |
| 11 | `IMPORT_ROW_COLUMN_MISMATCH` | error | row | 第 {row_no} 行的列数或列位置与表头不一致 | 不可覆盖（改文件或手动录入）；两种切分策略结果不一致也归此码 | `trades_column_mismatch.txt` 行 6、7 |
| 12 | `IMPORT_REQUIRED_FIELD_EMPTY` | error | field | 必填字段 {field} 为空 | 不可覆盖 | 生成器 |
| 13 | `IMPORT_INVALID_DATE` | error | field | 日期 {value} 无效 | 不可覆盖 | `trades_bad_formats.txt` 行 4 |
| 14 | `IMPORT_FUTURE_DATE` | error | field | 日期 {value} 晚于导入当天 | 不可覆盖 | 生成器 |
| 15 | `IMPORT_INVALID_TIME` | error | field | 时间 {value} 无效 | 不可覆盖；5 位左补零（`93005`→09:30:05）；**4 位及更短的非零值报错，不猜测**；`0` 或空视为缺失、不报错 | `trades_bad_formats.txt` 行 5、6 |
| 16 | `IMPORT_INVALID_NUMBER` | error | field | {field} 的值 {value} 不是有效数字 | 不可覆盖；先做全角转半角、去千分位 | 生成器 |
| 17 | `IMPORT_INVALID_SECURITY_CODE` | error | field | 证券代码 {value} 格式无效（应为 6 位数字） | 不可覆盖；格式有效但主数据中没有的见 `UNKNOWN_SECURITY` | 生成器 |
| 18 | `IMPORT_INVALID_QUANTITY` | error | field | 买卖类数量为 0（且不是撤单或废单） | 不可覆盖 | `trades_sign_and_value_errors.txt` 行 9 |
| 19 | `IMPORT_INVALID_PRICE` | error | field | 价格或成交金额 ≤ 0 | 不可覆盖 | `trades_sign_and_value_errors.txt` 行 7 |
| 20 | `IMPORT_SIDE_QTY_SIGN_MISMATCH` | error | row | 数量符号与买卖方向不一致 | 不可覆盖 | `trades_sign_and_value_errors.txt` 行 5、6 |
| 21 | `IMPORT_AMOUNT_MISMATCH` | error | row | 数量绝对值 × 价格 与成交金额相差 {diff} 元（容差 0.05 元） | 不可覆盖 | `trades_sign_and_value_errors.txt` 行 8 |
| 22 | `IMPORT_DUPLICATE_FILE` | warning | file | 同一文件已于 {imported_at} 导入（批次 {batch_id}） | 仅提示；仍可预览，重复行由去重挡住 | 同一账户重传 `trades_sample.txt` |
| 23 | `IMPORT_NO_DATA_ROWS` | warning | file | 只有表头，没有数据行 | 仅提示；批次照常创建，确认时返回 `422 IMPORT_NOTHING_TO_COMMIT` | `trades_header_only.txt` |
| 24 | `IMPORT_UNKNOWN_COLUMN` | warning | file | 已忽略未识别的列：{columns} | 仅提示；按表头名取列，不按固定列序 | `trades_extra_column.txt` |
| 25 | `IMPORT_FILE_POSSIBLY_TRUNCATED` | warning | file | 文件末尾不完整，可能没有导出完整 | 仅提示；与 `ROW_TRUNCATED` / 末行 `ROW_DECODE_ERROR` 同时出现 | `trades_truncated_last_line.txt`、`trades_truncated_mid_char.txt` |
| 26 | `IMPORT_ENCODING_LOW_CONFIDENCE` | warning | file | 编码判定为 {encoding}，置信度 {confidence} 较低 | 需确认：请核对预览中的中文；可改选编码 | 生成器 |
| 27 | `IMPORT_FORMAT_LOW_CONFIDENCE` | warning | file | 解析器 {parser} 的识别得分 {score} 低于 0.95 | 需确认：请核对列映射 | 生成器（缺少可选列） |
| 28 | `IMPORT_SNAPSHOT_AS_OF_ASSUMED` | warning | file | 快照没有日期，导出时间按 {as_of} 处理 | 需确认：确认或修改导出时间（问题 20） | `positions_sample.txt` |
| 29 | `IMPORT_SNAPSHOT_TOTALS_MISMATCH` | warning | file | 资金摘要与明细合计不一致（券商口径未知） | 仅展示，不判定、不阻止 | `positions_sample.txt` |
| 30 | `IMPORT_SNAPSHOT_SUPERSEDES` | warning | file | 该账户在 {as_of} 已有快照，确认后新版本覆盖旧版本（旧版本保留） | 仅提示 | 同一 as_of 重传 `positions_sample.txt` |
| 31 | `IMPORT_UNSUPPORTED_CURRENCY` | warning | file | 已忽略 {currency} 资金摘要行（只支持人民币） | 仅提示 | `positions_multi_currency.txt` |
| 32 | `IMPORT_NET_AMOUNT_MISMATCH` | warning | row | 发生金额与 ±成交金额 − 费用 相差 {diff} 元（容差 0.02 元） | 仅提示；照常导入，对账时参考 | `trades_sign_and_value_errors.txt` 行 10 |
| 33 | `IMPORT_UNKNOWN_SECURITY` | warning | row | 证券代码 {code} 不在证券主数据中（可能已退市或刚上市） | 需确认：确认后按原代码导入 | 生成器 |
| 34 | `IMPORT_MARKET_INFERRED_CONFLICT` | warning | row | 由代码段推断的市场与股东代码类型不一致 | 需确认；以证券主数据为准 | 生成器 |
| 35 | `IMPORT_NAME_MISMATCH` | warning | field | 证券名称 {name_raw} 与主数据 {name} 不同 | 仅提示；比较前去掉全部空白，名称内部有空格本身不报错 | `trades_column_mismatch.txt` 行 5 + 主数据夹具 |
| 36 | `IMPORT_UNKNOWN_BIZ_TYPE` | warning | row | 业务类型 {biz} 未识别，本行未导入 | 行状态 `skipped`；需确认（可改为手动录入），不猜测 | `trades_non_trade_events.txt` 行 7 |
| 37 | `IMPORT_ROW_CANCELLED` | warning | row | 撤单行，已忽略 | 行状态 `skipped`，无需处理；成交编号 `0` 不参与去重 | `trades_cancelled.txt` 行 5、6 |
| 38 | `IMPORT_ROW_REJECTED` | warning | row | 废单行，已忽略 | 行状态 `skipped`，无需处理 | `trades_cancelled.txt` 行 7 |
| 39 | `IMPORT_DUPLICATE_IN_DB` | warning | row | 与已导入的成交重复（批次 {batch_id}） | 默认 `skipped`；可覆盖：强制作为新成交，须填理由并写审计 | `trades_reimport_overlap.txt` 行 4–6 |
| 40 | `IMPORT_DUPLICATE_IN_FILE` | warning | row | 与本文件第 {other_row_no} 行重复 | 默认 `skipped`；可覆盖（同上）。去重规则 3（无编号）下完全相同的行**不报此码**，按 `#n` 保留为真实的多笔成交 | `trades_duplicates_in_file.txt` 行 7 |
| 41 | `IMPORT_POSSIBLE_DUPLICATE_OF_MANUAL` | warning | row | 可能与手动录入的成交 {trade_id} 是同一笔 | 需选择：跳过导入行（默认）/ 保留导入并作废手动记录 | 生成器 + 先手动录入同一笔 |
| 42 | `IMPORT_MISSING_OPENING_POSITION` | warning | row | 卖出数量超过重建后的持仓，可能缺期初持仓 | 仅提示；建议补录期初持仓 | 生成器 |
| 43 | `IMPORT_CASH_CHAIN_BREAK` | warning | row | 剩余金额链在本行断开，差额 {diff} 元 | 仅提示（日间可能有非成交资金流水） | `trades_duplicates_in_file.txt` 行 8；`trades_reimport_overlap.txt` |
| 44 | `IMPORT_NON_TRADING_DAY` | warning | row | 成交日期 {date} 不是交易日 | 仅提示 | 生成器 |
| 45 | `IMPORT_TIME_OUTSIDE_SESSION` | warning | row | 成交时间不在交易时段内 | 仅提示 | 生成器 |
| 46 | `IMPORT_LOT_SIZE_IRREGULAR` | warning | row | 买入数量不符合整手规则 | 仅提示（科创板 200 股起、按 1 股递增等规则按板块处理；ETF 按 100 份整数倍，v0.2.8） | 生成器 |

**处理选项（v0.2.4 #11，T-F02 D3）**：`ImportFinding.resolution_choices` 按下表生成，第一个为 `default_resolution`；表中没有的提示码 `resolution_choices = []`、`default_resolution = null`。覆盖类选项提交时 `reason` 必填（1–200 字），并写审计。

| 提示码 | `resolution_choices`（第一个为默认） | 覆盖类（须填理由） |
|---|---|---|
| 8 `IMPORT_ACCOUNT_MISMATCH` | `[confirm_new_holder_code]`（不选则须改选账户） | `confirm_new_holder_code` |
| 26/27/28 `IMPORT_ENCODING_LOW_CONFIDENCE` / `IMPORT_FORMAT_LOW_CONFIDENCE` / `IMPORT_SNAPSHOT_AS_OF_ASSUMED` | `[confirm]`（要改编码、解析器或快照时间，用 `PUT /imports/{batch_id}/options`） | — |
| 33 `IMPORT_UNKNOWN_SECURITY` | `[import_as_is, skip_row]` | — |
| 34 `IMPORT_MARKET_INFERRED_CONFLICT` | `[use_master_data]` | — |
| 36 `IMPORT_UNKNOWN_BIZ_TYPE` | `[keep_skipped, manual_entry]` | — |
| 39/40 `IMPORT_DUPLICATE_IN_DB` / `IMPORT_DUPLICATE_IN_FILE` | `[keep_skipped, force_import]`（`needs_action=false`，但可覆盖） | `force_import` |
| 41 `IMPORT_POSSIBLE_DUPLICATE_OF_MANUAL` | `[skip_import_row, keep_import_void_manual]` | `keep_import_void_manual` |


---
## 5. 共享对象（各接口复用）

### 5.1 通用对象
| 对象 | 结构 |
|---|---|
| `Evidence` | 主键 `id` 在所属文档（一条建议、一个候选信号、一份日报）内唯一，全局用 `(snapshot_id, id)` 定位；其他对象一律用 `evidence_ids: string[]` 引用，**不存在 `evidence_id` 字段**。结构 `{id: string, key: string(feature_key), value: string \| number \| boolean \| null, unit: string \| null, provider: data_provider, endpoint: string \| null, data_as_of: string(datetime), fetched_at: string(datetime), epistemic_type}` |
| `RuleRef` | `{rule_id: string, snippet_id: string(uuid) \| null, snippet_version: int \| null, role: rule_role, dimension: dimension, passed: boolean \| null, value: string \| null, threshold: string \| null, evidence_ids: string[]}`。`passed` = 规则表达式求值为真（veto/counter/invalidation/weakening/exit 为真即“命中”）；无法求值为 `null`；未持有时 `ctx.*`/`plan.*` 规则不出现（v0.2.2）。`dimension` 对所有 `role` 必填、非空，取规则规格中声明的维度（v0.2.3） |
| `ModelRef` | `{model_key: string, version: string, role: "auxiliary", output: object, evidence_ids: string[]}` — `role` 只允许为 `auxiliary` |
| `TextWithEvidence` | `{text: string, expr: string \| null, evidence_ids: string[]}`，用于 `counter_evidence[]`、`invalidation[]`、`reasons[]` |
| `Stat` | `{value: string(decimal) \| null, n: int, window: string, small_sample: boolean}`。n < 30 时 `small_sample=true`；n < 5 时 `value=null`（plan 2.12.3；这是展示阈值，与降权门槛 n ≥ 20 无关）。**所有胜率、收益、IC、CAR 都用这个结构** |
| `ReleaseCondition` | `{kind: "expr" \| "time" \| "event" \| "user_action", expr: string \| null, at: string(datetime) \| null, event: string \| null, action: string \| null, check_on: check_on[], human_text: string, machine_checkable: boolean}` |
| `RiskFlag` | `{control: risk_control, level: risk_level, message: string, gated_actions: action[], quantity_cap: string(decimal) \| null, evidence_ids: string[]}`；T-A15：`total_exposure`(RC3) 与 `sector_concentration`(RC4) 超出上限时 `gated_actions=["buy","add"]`，否则为 `[]`（只做提示），`sell`/`reduce`/`hold`/`wait` 永远不会被这两项门控（plan 2.5.6 T-A15） |
| `DataStatusBlock` | 1.1 节的 `{data_status, data_as_of: string(datetime) \| null, gaps[]}`。**A-12 终裁（收敛 T-A160/#72）**：取本响应实际使用数据时点中最早的非空值；全空为 `null`，不得取生成/评估/当前时刻替代。该语义全站适用于 DataStatusBlock，Evidence 及 §8 SSE `quote` 为独立结构，维持非空 |
| `MarketBasis` | `{snapshot_id: string(uuid) \| null, observed_date: string(date) \| null, mode: "intraday" \| "close" \| null, scope: string, eligible: int \| null, observed: int \| null, trading: int \| null, suspended: int \| null, missing: int \| null, source: string \| null, bj_priced?: int \| null, bj_complete?: int \| null}`（v0.2.11，T-B187）。`eligible` 为该观察日资格池，`trading` 为确认有成交的成员，`suspended` 为确认停牌的成员。市场概览的 `trading` 包含缺涨跌幅比较值的成交行，宽度比例分母取 `Breadth` 的方向样本数 `up + flat + down`。盘中及旧收盘快照的 `observed` 包含停牌，`missing=eligible−observed`。新生成的收盘快照单列停牌，`missing=eligible−observed−suspended`。旧档返回原计数。缺资格池证据时五个计数均为 `null`，不计算覆盖率。证实为零才用整数 `0`，无成交但停牌状态未知者不计入平盘。`scope` 固定为 `沪深股票口径`（F24），不是请求参数。`source` 保留真实来源标签，不扩充 `data_provider` 枚举。四处引用在没有市场快照证据时均返回 `basis=null`。 |
| `MarketIndexQuote` | `{security_code: string, name: string, price: string(decimal) \| null, change_pct: string(decimal) \| null, amount: string(decimal) \| null, t: string(datetime) \| null}`。指数卡清单由后端配置决定，配置不等于数据来源；代码和名称来自 `market.securities.code/name`，行情值按 `docs/contracts/T-A219-market-overview.md` 的盘中或收盘来源选择。 |
| `Breadth` | `{up: int \| null, down: int \| null, flat: int \| null, missing_change: int \| null, up_ratio: string(decimal) \| null, down_ratio: string(decimal) \| null, flat_ratio: string(decimal) \| null, limit_up: int \| null, limit_down: int \| null}`。三个 `*_ratio` 是 0–1 比例，分母 N 为同批次有完整比较值的方向样本数 `up + flat + down`。内部计数 `direction_count` 不进入 HTTP 响应。缺比较值的成交行不计入方向样本、平盘或 `basis.missing`。结构化计数在对应对象的 `missing_change`，满足条件时 `market.breadth` gap 文案也可带计数。真实 `GET /market/overview` 的 `breadth` 与 `intraday_observation.breadth` 才使用 `missing_change`，日报 `DailyReport.market.breadth` 沿用 `app.reports.models.Breadth` 的四键形状，不含该键。有 `breadth` 时必有该键，无缺比较值的成交行时为整数 `0`。`breadth=null` 时无该键。有 `breadth` 且 N 为零时，三项方向计数和三个比例均为 `null`。涨跌停字段只接受来源字段或有时点的交易规则计算。主 `breadth` 涨跌停缺证时字段为 `null`，并给 `market.breadth.limit_counts` gap。`intraday_observation.breadth` 涨跌停缺证时字段也为 `null`，当前不单独产生该 gap，该 gap 只按主 `breadth` 判定。全市场路径的涨跌停只在有方向的合格成交子集上计算，`_tally` 传入的 `verified_trades` 仅含成交且涨跌幅非空的行。来源为 #841、T-M1206-REV-841 与 T-M1206-REV-843（T-M1206-DOC-841，编排者已批）。 |
| `RegimePositionRange` | `{min_pct: string(decimal), max_pct: string(decimal)}`。区间只在 `regime` 已由获批准的 F25/G-02 产物给出时出现；未批准或输入不可见时二者均为 `null`，不沿用上一状态，也不把 RC3 默认值当作市场结论。 |
| `IntradayObservation` | `{scope: "沪深京股票口径", eligible: int, data_as_of: string(datetime), observed: int, trading: int, suspended: int \| null, breadth: Breadth \| null}`。`trading` 为全市场观察确认有成交的成员数，含缺涨跌幅比较值的成交行。来源和成交条件见 T-A219 §3.1A「当日全市场观察」。 |
| `MarketOverview` | `{basis: MarketBasis \| null, trade_date: string(date), session: market_session, indices: MarketIndexQuote[], breadth: Breadth \| null, intraday_observation?: IntradayObservation, regime: market_regime \| null, regime_position_range: RegimePositionRange \| null, turnover_total: string(decimal) \| null, DataStatusBlock}`。同日无可见全市场观察时省略 `intraday_observation`。字段来源、状态、错误和空态见 T-A219 契约。GET 只读缓存，不因缺缓存入队或外呼。 |
| `Stops` | `{stop_loss: string(decimal) \| null, take_profit: string(decimal) \| null, time_stop_days: int \| null}`。所有止损、止盈、时间止损一律嵌套在 `stops` 中（`CandidateSignal`、`StrategyConclusion`、`PlanDraft`），不平铺 |
| `ImportFinding` | `{id: string, code: string(IMPORT_*，§4.1), severity: import_severity, scope: import_scope, row_no: int \| null, field: string \| null, message: string, params: object, needs_action: boolean, resolution_choices: string[]（按 §4.1“处理选项”表，v0.2.4）, default_resolution: string \| null（= `resolution_choices[0]`，为空时 null）, resolution: {choice: string, reason: string \| null, by: string(uuid), at: string(datetime)} \| null}`。`row_no` 为文件物理行号（从 1 起），文件级为 `null`；`params`/`message` 中的股东代码、资金账号先掩码 |
| `Bar` | `{t: string(date) \| string(datetime), open, high, low, close: string(decimal), pre_close: string(decimal) \| null, volume: string(decimal) \| null, amount: string(decimal) \| null, avg_price: string(decimal) \| null}`（`volume`/`amount` 仅 `1m` 或北交所价格证据行（同许可单票、四价有据但量/额未核）可为 `null`；沪深日/周线不变；G-FE-MIN1-READ O-2）。`t`：日/周线为交易日（周线取该周最后一个**有成交**的交易日，口径见 §6.2，v0.2.7）；`1m` 为该分钟 bar 的**结束**时刻，北京时间带 `+08:00` 的 ISO 8601（例 `2041-05-07T09:31:00+08:00`，覆盖 `(t−60s, t]`；落库列 `market.minute_bars.ts` 注释同此）；边界成交的归属与上游原始标签【未验证】。`volume` 单位为**股**、`amount` 单位为**元**（上游若以“手”返回，由 ingest 换算）。`1m` 上游单位按 G-FE-MIN1-READ O-8：#581 首笔实取（1 只 1 次）即算 T-B195 U8 实测，原始数据先保全，以同日 1m 量合计对照日线量定单位；**单位证实前 volume 不换算入库或入 `null`（二选一由后端 PR 写明），不得猜测**；`1m` 的 `volume`/`amount` 为 `null` 时原样返回，不补零。`avg_price` 只在 `1m` 给出（分时均价 = 当日从首根起的累计成交额 / 累计成交量；当日此前任一根缺失或量额为 `null` 时，该根及其后均为 `null`），日/周线为 `null`。`1m` 的 bar 级 `pre_close` 恒为 `null`，分时基准用响应顶层 `pre_close`。v0.2.7 加 `is_final: boolean`：日 K 当日收盘并入库后为 `true`，盘中返回的当日 bar 为 `false`；周 K 见 §6.2；`1m`：展示类读取（本端点）每分钟取最高可见 revision，**含 `is_final=false` 行**，`is_final` 按库值原样透传；计算类读取只用 `is_final=true`（G-FE-MIN1-READ O-1，见 `contracts/intraday-ownership.md` §4）；麦蕊分钟线是否返回未完成的那一分钟【未验证】 |
| `WatchlistItem` | `{security_code, name, focus: boolean, group: string \| null, note: string \| null, added_at: string(datetime), refresh_tier: "tier1" \| "tier2" \| null}`。`refresh_tier` 由系统按重点关注与配额分配（只读；分层规则见 plan 0A.3，数值【待 T003】） |
| `SignalEvent` | `{signal_event_id: string, security_code, name, kind: signal_kind, at: string(datetime), message: string, strategy_key: string \| null, instance_id: string(uuid) \| null, instance_ids: string(uuid)[]（T-A34，§7.11.4）, rule_id: string \| null, price: string(decimal) \| null, candidate_signal_id: string(uuid) \| null}`。规则事件，**不含动作建议**；`message` 须通过禁用词校验 |
| `Notification` | `{id, kind: notification_kind, severity, title: string, body: string \| null, created_at: string(datetime), read_at: string(datetime) \| null, security_code: string \| null, name: string \| null, target: {type: notification_target_type, id: string \| null, route: string \| null}, merged_count: int, updated_at: string(datetime), refs: [{type: notification_ref_type, id: uuid, at: string(datetime), route: string \| null}], version: int}`。四个合并/版本字段同步 §7.11.4 的 T-A28/T-A31 既有定义：`merged_count`、`version` 均 ≥1，`refs` 按 `at desc` 最多20条；旧记录投影 `merged_count=1`、`refs=[]`、`updated_at=created_at`、`version=1`，不新增行为或放宽字段。`target.route` 是前端路由（如 `/suggestions/{id}`、`/daily-reports/2026-11-02`），`type=none` 时 `id` 与 `route` 为 `null`。`route` 由服务端生成，前端直接跳转（v0.2.3）：`suggestion` → `/suggestions/{id}`；`candidate_signal` → `/candidate-signals/{id}`；`plan_draft` → `/plan-drafts/{id}`；`plan` → `/plans/{id}`；`daily_report` → `/daily-reports/{date}`（`id` 为日期）；`import_batch` → `/portfolio/import?batch={id}`；`reconciliation` → `/portfolio?tab=reconciliation&account_id={id}`；`strategy_version` → `/strategies/{strategy_id}?version={id}`（`id` 为版本 id） |
| `TerminalRow` | `{security_code, name, security_type: security_type \| null, in_watchlist: boolean, focus: boolean, quote: {price: string(decimal), change_pct: string(decimal) \| null, amount: string(decimal) \| null, t: string(datetime), formal_close_at?: string(datetime), closing_snapshot_at?: string(datetime)} \| null, holding: {qty: string(decimal), sellable_qty: string(decimal), cost_price: string(decimal), weight_pct: string(decimal), pnl: string(decimal) \| null, pnl_pct: string(decimal) \| null, security_type: security_type \| null, estimated: boolean} \| null, suggestion: SuggestionSummary \| null, active_reason_count: int, max_risk_level: risk_level \| null, data_status: data_status, data_as_of: string(datetime) \| null}`。行级 `security_type` 为必填可空字段，取证券主数据（后端 `aggregates/service.py` 的 `info.type`），与是否持仓无关；主数据缺失时为 `null`。`holding.security_type` 保留并继续表示持仓行类型，兼容旧响应。前端价格位数优先使用行级 `security_type`，为 `null` 时回退 `holding?.security_type`，再回退默认位数；未知枚举按既有 `security_type` 白名单兜底。`cost_price` 为摊薄成本（plan 3.5A）；`holding` 的 `security_type`、`estimated` 与 `pnl`/`pnl_pct` 的可空性同 `/portfolio` 持仓行（v0.2.9 #1–#3）；`data_as_of` 取该行行情与建议时点中最早的非空值；仅有建议时保留其时点，完全无时点时为 `null`（v0.2.3）。**前端已落地（勘误 2026-11-21，S12-DOC-ALIGN）**：`src/frontend/src/api/types.ts` 的 `TerminalQuote` 已接受 `change_pct`/`amount` 为 `null`（e9e13017），`/terminal`、`/today` 两入口缺值显示「—」（WatchTable.tsx:64–67、TodayPage.tsx:55），断言随 #320 验收；T-B170 承接后端行情 gap 及 bars 缺口。`quote.formal_close_at`（T-M1206-RT-03-ADJ）为**可选键**，按省略规则处理。仅当该行采用可见的正式日线收盘时出现，要求该日线在其交易日北京时间 17:10 或之后采集，且 `fetched_at <= query_as_of`。值为该交易日北京时间 15:00，按 §1 时间规则输出带 `+08:00` 的 ISO 8601 字符串。该值恒等于同一 `quote.t`；行级 `data_as_of` 取行情与建议时点的较早值，无更早建议时三者相同。盘中价、午休或闭市保留的实时行、15:00–17:10 的盘后快照及 `quote=null` 均省略该键，字段出现时值为非空字符串。回落到较早交易日的正式收盘仍带该键，新鲜度看行级 `data_status`，可为 `stale`。`/today` 的 `focus.items[].quote` 同形同口径，`/quotes` 响应省略该键。前端以该键等于 `quote.t` 作为正式收盘证明。有更早建议时点时行级 `data_as_of` 早于该键，该场景的逐入口验收未验证。 `quote.closing_snapshot_at` 为**可选键**。仅当该行实际采用可见的盘后实时快照、有与快照匹配的本人同许可成功批量回执，且快照观察时点达到该日北京时间 15:00 时出现。值为实际观察时点，以带 `+08:00` 的 ISO 8601 字符串输出，可为 15:00 或更晚，例如 15:12。无证明时省略该键，不输出 `null`。前端按原串与同一行情的 `quote.t` 对照。只有本项价格可用、`t` 可解析且两串相同时，才据此认定本项为已核实的盘后快照。正式收盘证明由 `quote.formal_close_at` 单独提供，取正式日线交易日北京时间 15:00。两种证明均只适用于各自对应的行情，不得用盘后 gap、时段、整点、另一条行情或另一类证据代替。`/terminal` 的 `rows[].quote` 与 `/today` 的 `focus.items[].quote` 同形同口径，`quote=null` 时无证据键。条件满足时 `GET /quotes` 的 `items[]` 也会输出 `closing_snapshot_at`，出线规则见 §7.3。 |
| `SuggestionSummary` | `{id, created_at, status: suggestion_status, consensus: consensus_status, actions: [{strategy_key, strategy_name, action, t_leg: t_leg \| null}], executability_status: executability_status, divergent_dimensions: dimension[], top_score: int \| null}`。终端表格的动作徽标与分歧标记只读这里，不再逐只请求 `/suggestions/{id}`。T-A16：`actions[]` 元素加 `lifecycle: lifecycle`，为 `simulating` 时前端标“模拟中”；`top_score` = 各策略 `score` 的最大非 null 值，全为 null 时为 `null` |
| `HorizonHint` | `{horizon: horizon, rule_id: string, text: string}`（v0.2.5）。画像类 `requires` 规则（`mode: hint`）在画像**已填写且不满足**时给出的提示，如 `{horizon:"short", rule_id:"SH0C", text:"短线需要盯盘与止损纪律，您自报的经验为新手"}`；画像未填写不产生提示；不影响分数与 `suitable`。**提示与分数无关**：即使该周期已被 `IT0` 等判为 0 分，仍按画像给出提示（v0.2.6，T006e）。`rule_id` 不是 `reason_code` |
| `HorizonCap` | `{horizon: horizon, cap: int(0–100), kind: "gate" \| "data_missing", rule_id: string \| null, inputs_missing: string[]}`（v0.2.3；**v0.2.6 改 `kind` 取值，T006e**）。`gate`：hard gate 命中（`rule_id` 为 `HG1`–`HG6`，判 0 分的 HG1–HG3 记 `cap: 0`，`inputs_missing` 为 `[]`）；`data_missing`：数据缺失或不足导致封顶——必需特征缺失时 `rule_id=null`、`inputs_missing` 为该周期缺失的 `f.*` 键；`LG0`（财报不足 12 期）、`LG0B`（ROE 缺失）的 `else_cap` 也记为 `data_missing`，`rule_id` 为规则 ID。`requires` 取值 v0.2.6 删除：画像类规则只进 `hints[]`（v0.2.5）；`IT0`（无底仓）的 `else_score: 0` 是分数而非封顶，不进 `caps`，只在 `reasons[]` 中给出反向理由。`rule_id` 是 `horizon_classifier.yaml` 的规则 ID，**不是** `reason_code`，不进 `/meta/enums`（v0.2.3 #23）。同一周期多个封顶都列出，生效值取最小 |
| `DataLicenceStatus` | `{status: data_licence_status, tier: data_licence_tier \| null, has_quant_pro: boolean \| null, expires_on: string(date) \| null（用户填写）, days_to_expiry: int \| null, set_at: datetime \| null, last_verified_at: datetime \| null, last_error_code: "101" \| "102" \| "103" \| "429" \| "503" \| "network" \| "http_5xx" \| null, last_error_at: datetime \| null, paused_until: datetime \| null}`（v0.2.6）。**不含证书值或其任何片段**；未设置时 `status: "not_set"`、其余字段为 null |
| `AdminDataLicence` | `DataLicenceStatus` 全部字段 + `{licence_id: uuid \| null（v0.2.8；未设置为 null）, user_id: uuid, username, display_name, per_minute_limit: int, calls_last_minute: int, calls_today: int, queue_depth: {p0: int, p1: int, p2: int}}`（v0.2.6；同样不含证书值） |
| `IngestLicenceStatus` | v0.2.8，`/admin/ingest/status` 的 `licences[]` 元素，每张证书一行：`{licence_id: uuid, user_id: uuid, username, display_name, status: data_licence_status, tier: data_licence_tier \| null, has_quant_pro: boolean \| null, expires_on: string(date) \| null, days_left: int \| null, calls_today: int, daily_limit: int \| null, per_minute_limit: int, calls_last_minute: int, queue_depth: {p0: int, p1: int, p2: int}, paused_until: datetime \| null, last_error_code: 同 DataLicenceStatus, last_error_at: datetime \| null}`。与 `AdminDataLicence` 同名字段同义；`days_left` 即 `days_to_expiry`（北京时间 `expires_on` 减今天的天数，已过期为负，`expires_on` 为 null 时为 null；v0.2.9 #40：null 只表示用户没有填写到期日，不表示不会过期，不触发 `licence.expiring`，前端显示“未填写到期日”，`DataLicenceStatus.days_to_expiry` 同义）；`calls_today` 为北京时间当日 00:00 起该证书已发出的上游调用数；`daily_limit` 为该证书当日的上游日额度，目前只有钻石版过期后取 `ingest.yaml` 的 `diamond_after_expiry_per_day`，其余为 `null`（未知或不限，【待 T003 补测：各档位日额度】）；`per_minute_limit` 为该证书令牌桶的当前上限；`queue_depth` 为该证书 p0/p1/p2 队列积压；`paused_until` 是上游熔断或限流造成的暂停（管理员暂停看 `status`）。**不含证书值、密文、HMAC 或其任何片段，也不含证书长度** |

**`TerminalRow` 客户端行截至（#853）**。独立建议时点暂未知时，同码同卡沿用此前可信的行截至，详情确认后按本行实际参与数据重算，换卡或换日只用新实体可证的时点（缺证时可为 `null`），不以 `created_at`、邻项或墙钟补值，帧级 `data_as_of` 只作入站校验。无建议行应用新报价时取本项 `t`，同一聚合外壳的 `304` 复用，若缓存报价经仲裁胜出，且该行本次仲裁没有通过来源及日期筛选的 SSE 候选，新旧行均无建议，则保留原行截至（可为 `null`），详情未回或失败期间的 UI 暂态未验证（`src/frontend/src/api/aggregateQuoteSource.ts` 的 `projectedAsOf`、`src/frontend/src/api/queries.ts` 的 `shareQuoteSnapshot`、`src/frontend/src/app/streamEvents.ts` 的 `projectStreamEvent`、`src/backend/app/aggregates/service.py` 的 `terminal`）。

**`Evidence` 双时钟**（T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足）。风控 `observation` 生成日线价证据时，`data_as_of` 取交易日北京时间 15:00，`fetched_at` 取实际选中行的采集时刻（采用终值证据时取其实际采集时刻）；券商价的 `data_as_of` 取券商市场时点，`fetched_at` 取导入成功时刻。复合值的 `fetched_at` 取各必需输入可用时刻的最大值，禁止用 `as_of`、评估时刻或交易日 15:00 代填。

**v0.2.7 新增对象**（下列结构中未标 `| null` 的字段均不为 null；数组无元素时为 `[]`）

**`ProviderRef`**：`{provider: data_provider, endpoint: string | null, fetched_at: string(datetime) | null}`。只用于展示类接口的 `sources[]`，用来注明来源；建议、信号类论断仍用 `Evidence`。

**`SecurityHit`**：`{security_code, name, type: security_type, exchange: "SH"|"SZ"|"BJ", board: board | null（指数、ETF 为 null）, listing_status: listing_status | null, risk_flag: security_risk_flag | null, match_kind: security_match_kind, matched_text: string | null（命中的是曾用名、旧代码或拼音首字母时，给出命中的原文；其余为 null；v0.2.9 内 T-A04：曾用名的拼音首字母命中时 `match_kind=former_name`，`matched_text` 为该曾用名原文）, quote_missing: boolean | null（该代码在公开主数据中有、在本人证书的麦蕊代码集中没有时为 true；尚未比对时为 null。v0.2.9 内 T-A04 写明：以本人当前证书最近一次成功对账为准（plan 4.6.4，麦蕊代码集 = `/hslt/list` ∪ `/bj/list/all` ∪ `/kc/list/all`）——该证券有未关闭的 `quote_missing` 差异 → `true`；已对账且没有 → `false`；本人未设置证书、证书不可用或该证书尚未完成过对账 → `null`；指数、ETF 不参与此比对，恒为 `null`）}`。

**`SecurityProfile`**：
```text
{security_code, name, type: security_type, exchange, board: board | null,
 list_date: string(date) | null, list_date_basis: "listing" | "neeq_select" | null,
 delist_date: string(date) | null, listing_status: listing_status, risk_flag: security_risk_flag | null,
 former_names: [{name, until: string(date) | null}], code_history: [{security_code, until: string(date) | null}],
 master_as_of: string(date), attribution: string,
 industry: {taxonomy: industry_taxonomy, code: string, name: string} | null,
 concepts: [{code: string, name: string}],
 total_shares: string(decimal) | null, float_shares: string(decimal) | null,   // 单位：股
 suspended: boolean | null,
 sources: ProviderRef[], data_status, data_as_of, gaps}
```
- **`data_as_of: string(datetime) | null`（A-12 终裁，2026-11-11；目标契约，当前 main 的 profile 仍固定返回 null，实现另派）**：取实际参与本响应的公开主数据时点与本人证书各字段时点之并集中的最早非空值；仅整个并集为空时为 `null`。公开部分仍有可信时点时，不能仅因本人证书部分为空而返回 `null`；`master_as_of: string(date)` 仍必填。公开侧使用该快照日对应的原始带时区时间戳（现存 `securities.master_as_of`），证书侧使用各参与字段有据可查的数据时点（仅有采集时点时用对应 `fetched_at`）；只有 date 而缺原始时间戳时不拼造零点/当前时刻，保留日期并通过 gaps 披露时点缺口。`data_status` 继续只按证书部分判定，证书部分从未取得仍为 `partial`，两字段独立表达状态与时点。
- 第一行到 `attribution` 是**证券公开主数据**（全站一份，范围见 v0.2.7 #19：代码、简称、拼音、曾用名、交易所、板块、上市日、状态、风险警示；`type`、`code_history` 属“代码”，`list_date_basis` 属“上市日”，`delist_date` 属“状态”；拼音只用于搜索，不在本对象中返回）。来源（v0.2.9 内，T-A04 定）：交易所公开列表（`provider=exchange`，plan 4.6.1）；巨潮只在交易所列表缺字段时补缺、不覆盖交易所值，AKShare 只作交叉核对；不得用任何人的证书；能否展示与再分发仍待 plan 第 9 节问题 52（合规）。`list_date_basis="neeq_select"` 表示北交所平移股取的是精选层挂牌日；`attribution` 是固定的来源说明文字（如“证券列表来自上交所、深交所、北交所公开信息”），前端原样展示。**不提供公司全称**（不在公开主数据范围内）。
- `industry` 之后的字段来自本人证书（`provider=mairui`）；从未取到时为 `null` 或 `[]`，规则见 §1.1 混合来源响应。
- 指数：`board`、`list_date_basis`、股本、`industry` 为 `null`，`concepts` 为 `[]`。
- ETF（v0.2.8）：`board`、`list_date_basis`、`risk_flag`、股本（`total_shares`、`float_shares`）、`industry` 为 `null`，`concepts` 为 `[]`；这些字段对 ETF 不适用，不计入 `data_status` 的缺失判断，也不出 gap；`suspended` 照常来自本人证书。ETF 名单属于证券公开主数据，只用交易所公开的基金列表（v0.2.9 内，T-A04：具体端点由 plan T-B51 补测；补测完成前 ETF 不建档，按 ETF 代码或简称搜不到）。可转债不收录。

**`FinancialPeriod`**：
```text
{period_end: string(date), report_period: report_period, announce_date: string(date) | null,
 available_from: string(date) | null, is_restated: boolean,
 revenue, revenue_yoy_pct, net_profit, net_profit_yoy_pct, deducted_net_profit,
 eps, bvps, roe_pct, gross_margin_pct, debt_ratio_pct, operating_cash_flow}
```
从 `revenue` 起全部为 `string(decimal) | null`。金额单位元，`eps`/`bvps` 单位元/股，`*_pct` 为百分数（`12.3` 表示 12.3%）。利润表和现金流量表科目按报告期**累计**口径（Q3 = 1–9 月），不做单季拆分。`available_from` 为公告日的下一个交易日（时点视图用），未知时为 `null`。

**`FundFlowDay`**：`{trade_date, amount: string(decimal) | null（当日成交额）, main_net, super_large_net, large_net, medium_net, small_net, main_net_pct, is_final: boolean}`。除 `trade_date`、`is_final` 外均为 `string(decimal) | null`，单位元（`main_net_pct` 为百分数）。口径：主力 = 特大单 + 大单；净额 = 主动买入额 − 主动卖出额；分档阈值以麦蕊为准【待 T003 补测：分档阈值与 `main_net_pct` 的分母】。

**`FactorValue`**：`{factor_id: string（麦蕊原始因子 id）, feature_key: string | null（已登记进 feature_catalog 的为其键，否则为 null）, name: string, category: factor_category, value: string(decimal) | null, unit: string | null【待 T003 补测】, market_rank: int | null, market_rank_pct: string(decimal) | null【待 T003 补测：排名方向与样本数 N】}`。

**`Announcement`**：`{id, published_at: string(datetime), title: string, category: announcement_category, category_raw: string | null, level_raw: string | null, url: string | null, url_host: string | null, file_format: "pdf" | "html" | "other" | null, first_seen_at: string(datetime)}`。`url` 只有在 `https` 且主机在白名单（交易所、巨潮等，配置 `announcements.url_host_allowlist`，plan 6.1）内时才给出，否则为 `null`；`url_host` 始终是原始链接的主机名（无链接时为 `null`）。**不提供正文、摘要或任何由系统改写的内容。**

**`SectorFlow`**：`{sector_code: string, name: string, change_pct, main_net, amount: string(decimal) | null, up_count: int | null, down_count: int | null, leader: {security_code, name, change_pct} | null}`。`change_pct`、`main_net` 为 `string(decimal) | null`；金额单位元。`leader` 是当日该板块涨幅最大的成分股（客观行情事实，不构成任何建议）。

**`StrategyInstance`**：
```text
{id, strategy_id, strategy_key, strategy_name, strategy_version_id, version_no: int, lifecycle: lifecycle,
 derived_strategy_version_id: uuid | null, risk_level: card_risk_level,
 status: instance_status, origin: instance_origin,
 scope: "account" | "security" | "watch_group", account_id: uuid | null,
 security_code: string | null, name: string | null,
 horizon: horizon, param_overrides: object | null, budget_amount: string(decimal) | null, auto_downweight: boolean,
 paused_by: "user" | "system" | null, pause_reason_code: reason_code | null, paused_until: string(datetime) | null,
 created_at, confirmed_at: string(datetime) | null, updated_at, archived_at: string(datetime) | null}
```
- `name` 是证券简称；`security_code` 为 `null` 时 `name` 也为 `null`（§1 “证券简称”规则的例外）。
- `strategy_version_id`、`version_no`、`lifecycle`、`risk_level` 指实例实际运行的版本：有派生版本时就是派生版本。
- `status != "paused"` 时，`paused_by`、`pause_reason_code`、`paused_until` 都为 `null`。用户暂停时 `pause_reason_code=null`、`paused_until=null`；系统因连续亏损暂停时 `pause_reason_code="LOSS_STREAK_PAUSE"`，`paused_until` 为自动恢复的时间。

**`TodayAlert`、`TodayPlanTrigger`、`TodayDataGap`**：见 §7.3 `/today` 补充；**`RiskEvent`**：见 §7.5 `/risk-controls/events`。

**可解释性强制规则（P1）**：在任何返回 `CandidateSignal`、`Suggestion` 中策略结论的响应里，`rule_refs`、`evidence`、`counter_evidence`、`invalidation` 都是**非空数组**；`model_refs[*].role == "auxiliary"`。服务端写入时校验，不满足的不写入（内部记 `SIGNAL_NOT_EXPLAINABLE`）；契约测试检查所有示例和响应（T-T17）。

### 5.2 建议（`Suggestion`，plan.md 2.5.5 的 JSON 视图，内容不可变）
| 字段 | 类型 | 说明 |
|---|---|---|
| `id`, `security_code`, `name`, `created_at` | | |
| `status` | `suggestion_status` | 唯一可变字段（另有 `superseded_by_id`）；被取代、失效、过期时由系统更新 |
| `origin` | `suggestion_origin` | |
| `snapshot_id`, `feature_set_version` | string | 证据快照与特征集版本 |
| `candidate_signal_ids` | uuid[] | 本次生成的候选信号（hold/wait 不生成） |
| `executability` | `{status: executability_status, reason_ids: uuid[], executable_signal_ids: uuid[], blocked_signal_ids: uuid[]}` | 取值规则见 §3 |
| `plan_draft_ids` | uuid[] | |
| `horizon_assessment` | `{suitable: horizon[], user_overridden: boolean}` | |
| `consensus` | `{status: consensus_status, actions: {[action]: int}}` | 各动作的策略数 |
| `strategies` | `StrategyConclusion[]` | 见下表 |
| `dimension_matrix` | `[{dimension, divergent: boolean, cells: DimensionCell[]}]` | 由服务端从 `strategies[].dimension_views` 派生；契约测试检查一致 |
| `divergence` | `[{dimensions: dimension[], summary: string, resolving_info: [{description: string, subscribable: boolean}]}]` | |
| `risk_flags` | `RiskFlag[]` | |
| `evidence` | `Evidence[]` | 本建议引用的全部证据 |
| `explanation` | `{source: "template" \| "llm", text: string, llm_call_id: string \| null}` | LLM 只改写证据，见 plan 0B P1a |
| `supersedes_id`, `superseded_by_id` | uuid \| null | 取代链 |
| `engine_policy` | `{version_no: int, content_sha256: string} \| null` | T-A16：生成时所用的 engine_policy 版本；只有非引擎产物（如手工合成建议）为 `null` |
| `data_status`, `data_as_of`, `gaps` | DataStatusBlock | |

建议卡及其证据快照的库存原文与 hash 不回写。`suggestions/service.py` 的 `view()` 现行直接调用 `row.created_at.isoformat()`，UTC 会话下为 `+00:00`，其余冻结时点可保留存档偏移。HTTP 读投影的目标口径（TZ-03 落地后生效）按 §1 将声明的公开 datetime 转为同一瞬时的 `+08:00`。

`StrategyConclusion`（`strategies[]` 的元素）：`{strategy_version_id, strategy_key, strategy_name: string, version_no: int, instance_id: uuid \| null, horizon, lifecycle, state: strategy_eval_state, action, t_leg: t_leg \| null, candidate_signal_id: uuid \| null（hold/wait 时为 null）, score: int(0–100) \| null, confidence: {level: confidence_level, value: number(0–1), components: ConfidenceComponents（T-A16）}, rule_refs: RuleRef[], model_refs: ModelRef[], priority_weight: string(decimal), priority_downweighted: boolean, dimension_views: [{dimension, view: dimension_view, score: int(0–100) \| null, rules: RuleRef[]}], stops: Stops, reasons: TextWithEvidence[], counter_evidence: TextWithEvidence[], invalidation: TextWithEvidence[], valid_until: string(datetime) \| null}`

`DimensionCell`：`{strategy_key, strategy_version_id, view: dimension_view, score: int(0–100) \| null, key_evidence_ids: string[]（≤ 3，取该维度 role ∈ {entry, filter, hold} 且 passed = true 的规则引用的前 3 个证据）, rules_passed: int, rules_total: int, exit_hits: int, exit_total: int}`（`rules_passed/rules_total` 只统计 role ∈ {entry, filter, hold}，v0.2.2；`exit_*` v0.2.3；v0.2.4 修正括号笔误）（v0.2.3：`exit_total` = 该维度 role ∈ {weakening, exit} 且已求值（`passed` 非 null）的规则数，`exit_hits` = 其中 `passed = true` 的条数；没有这类规则时均为 0）。行级 `divergent=true` 当且仅当该维度单元格中**同时存在** `bullish` 与 `bearish`（`neutral`、`unknown` 不参与，v0.2.3）。

**纯离场策略（exit-only，如 H-01 持仓风险监控；v0.2.3）**：规则只含 role ∈ {weakening, exit}（可另有 counter/invalidation）。① 只对**持有中**的证券求值；未持有时不出现在 `strategies[]`、`dimension_matrix`、`consensus` 中。② `state` ∈ {`hold_ok`, `weakening`, `exit_signal`, `insufficient_data`}，`action` ∈ {`hold`, `reduce`, `sell`}，从不出现 `entry_ok`/`buy`/`add`。③ 单元格 `rules_passed/rules_total` 为 0/0、`score` 为 `null`，展示改用 `exit_hits/exit_total`（前端显示“离场 x/y”）；`view`：任一命中 → `bearish`，全部已求值且未命中 → `neutral`，全部无法求值 → `unknown`。④ 计入行级 `divergent` 与 `consensus`（与 catalog 第 4 节第 4 点“冲突时并列展示”一致）。⑤ 计划草案 P1b 由 weakening/exit 命中满足。

`consensus.status`（v0.2.3）：0 个策略 → `none`；1 个 → `single`；≥ 2 个且各策略 `(action, t_leg)` 全部相同 → `unanimous`；否则 `divergent`。

`ConfidenceComponents`（T-A16，公式见 plan 2.5.4 后的 T-A16 第 2 条）：`{data_completeness: number(0–1), dimension_agreement: number(0–1) \| null, condition_margin: number(0–1) \| null, margin_rules: [{rule_id: string, value: string(decimal), threshold: string(decimal), scale: string(decimal), scale_kind: "declared" \| "atr14" \| "abs_threshold", margin: number(0–1), weight: string(decimal)}]}`。`value` = 0.5×D + 0.3×A + 0.2×M，A 或 M 为 `null` 时按 0 计入、不重新归一化；两位小数；high ≥ 0.70、medium ≥ 0.40、其余 low。`margin_rules` 只列计入余量的规则，可为 `[]`。`CandidateSignal.confidence` 结构不变。

**T-M1206-CD-03 同批归档**：日批与盘中经 `workers/assembly.py:archive_conclusions` 先准备全批风险限制，再给本批非沿用候选补挂或刷新 `COOLING_OFF`（§7.5）。`suggestions/service.py:archive_locked` 以阻断后的候选和原因组装首版建议并计算指纹。当前建议仍为 `active` 且指纹相同的重复归档返回 `changed=false`，复用同一建议 ID 与 `seq_no`。新追加的风险投影行关联本次实际选中的建议 ID，包含复用已有建议的情形；解除投影的公开正文仍沿用原剧集关联（`risk/events.py:append_projections`）。

### 5.3 日报（`DailyReport`，不可变）

日报冻结 `body` 与相关快照的 hash 不回写。`daily_reports.py` 的 `listing()` 现行直接返回 `row.generated_at`，UTC 值经 JSON 序列化可为 `Z`。详情从冻结 `body` 生成读投影，时点可沿用存档偏移。日报主体及晚到观察的 HTTP 读投影按目标口径（TZ-06 落地后生效）依 §1 将声明的公开 datetime 转为同一瞬时的 `+08:00`。

`{date: string(date), generated_at, account_id: uuid \| null, market: {regime: market_regime \| null, regime_position_range: {min_pct: string(decimal), max_pct: string(decimal)} \| null, breadth: {up: int, down: int, limit_up: int, limit_down: int} \| null, summary: TextWithEvidence[], basis: MarketBasis \| null, DataStatusBlock}, account: {total_assets, cash, position_pct: string(decimal) | null, pnl_day: string(decimal) | null, position_vs_regime: "below" \| "within" \| "above" \| null} \| null, reconciliation: {status: reconciliation_status, as_of: string(datetime) \| null, diff_count: int, important_count: int, diff_types: [{kind: reconciliation_item_kind, count: int（>0）, important: boolean}]}, stocks: [{security_code, name, close: string(decimal) \| null, change_pct: string(decimal) \| null, data_status: data_status, max_risk_level: risk_level \| null, suggestion_id: uuid \| null, suggestion: SuggestionSummary \| null, change_from_previous: "new" \| "changed" \| "unchanged" \| "removed" \| null（T-A16）, change_fields: ("actions" \| "confidence_level" \| "executability" \| "max_risk_level")[]（T-A16）, highlights: TextWithEvidence[], invalidation: TextWithEvidence[], next_watch: TextWithEvidence[]}], pending: {plan_drafts: int, active_reasons: int}, explanation: {source: "template" \| "llm", text: string, llm_call_id: string \| null}, evidence: Evidence[], DataStatusBlock}`。
- **`diff_types`**（G-DOC-RECON-DIFF-TYPES）：按 T-A16 口径只汇总未被忽略（`resolution` 为空）的条目；只输出正计数，按 `kind` 名字升序；`important` 与该项 kind 的 T-A16 规则相同（`quantity_mismatch`、`missing_in_broker`、`missing_in_ours` 为 true，其余为 false）；各元素 `count` 合计等于同一对象的 `diff_count`。元素不得含证券代码、名称、账户、股东、金额、数量原值或原因文本。HTTP 投影中该键必须出现。旧存档缺此字段时投影为 `[]`；此空数组只表示字段缺失，不得解读为「当时无差异」；判断当时是否有差异仍看 `status`/`diff_count`；也不得用当前 live run 回填冻结块。无未决议项的合法汇总（如无 run、matched、或 diff 但已全部决议）也可以是 `[]`，须与 `status`/`diff_count` 一起读。首份 `ready`/`partial` 完成版冻结整块 `reconciliation`（含 `diff_types`）；同日后续 revision 原样复制，不按后来的对账 run 重算。本字段不属于 §7.9 `daily_bars.close_recon`（管理端采集告警，只许交易日、检查时点与计数）；不要把 `diff_types` 写进 `close_recon` 或 `/admin/ingest/status`。
- `regime_position_range` 是该 regime 下的**参考仓位区间**（模板参数，取自风控 RC3 的 `regime_ranges`（plan 2.5.6、6.1 `config/risk_controls.yaml`：上行 60–90%、震荡 40–60%、下行 0–30%，用户可调）），不是指令；`position_vs_regime` 由当前仓位与区间比较得出。
- 没有账户或未导入时 `account=null`、`reconciliation.status="not_imported"`。
- **v0.2.11**：`DailyReport.market` 增加可空 `basis` 和嵌套 DataStatusBlock。`data_as_of` 按 A-12 取实际参与市场输入的最早非空时点。旧存档只读投影，缺市场快照时 `basis=null`，保留旧时点与空值，禁止以生成或当前时刻补齐。日报 `breadth` 保留原有四键，概览 `breadth` 仍含 `flat`。晚到数据只在新 revision 生效。`MarketBasis` 计数单独披露，不进入下方 T-A16 非空对账。
- `stocks[].close`/`change_pct` 为日报所属交易日的收盘价与涨跌幅（停牌或缺数据为 `null`）；`max_risk_level` 取该证券建议卡 `risk_flags` 的最高级别，无则 `null`（v0.2.3）。
- `account.cash` 与全文其他 `cash`（如 `PlanDraft.user_context_snapshot.cash`）同义：由交割单与资金流水重建的现金余额；与 `/terminal` 的 `cash_available`（可用资金）不同（v0.2.3）。
- **T-A16 裁定（架构师 2026-11-07）**，详见 plan 2.5.4 后的 T-A16：
  - `reconciliation`：取该账户生成时刻之前最新一次对账；`diff_count` = 未被忽略（`resolution` 为空）的条目数；`important_count` = 其中 `kind` ∈ {`quantity_mismatch`, `missing_in_broker`, `missing_in_ours`} 的条数。非空对账不返回 503。
  - `change_from_previous`：基准是严格早于本日的最近开市日的最新完成版日报，同日新 revision 也和它比。比较 `actions`、`confidence_level`、`executability`、`max_risk_level` 四项，变化项列在 `change_fields`（`new`/`unchanged`/`removed` 时为 `[]`）。昨有今无追加 `removed` 行（建议相关字段为 null、文字为 `[]`，不计入列表 `stock_count`）。没有基准时全部为 `null`，不出 `removed` 行，`gaps` 记 `{key:"stocks.change_from_previous", reason:"no_source"}`。
  - 范围与内容：`account_id` 按 T-A12 默认账户；`stocks` = 该账户持仓 ∪ 本人自选（持仓按权重降序在前，其余按代码升序）；`evidence[].id` 改写为 `{security_code}:{原 id}` 并同步行内 `evidence_ids`；`highlights` = 各策略 `reasons` 去重前 3 条，`invalidation` = 各策略 `invalidation` 去重，`next_watch` 在 MVP 恒为 `[]`（T-B79）。

---

### 5.4 T-A11：Phase 2 离线最小闭环的默认口径（v0.2.9 内）

- 回放仅限隔离本地模拟环境：全合成输入、禁止外呼、按用户隔离快照与实例；无真实证书时快照 `licence_id=null`，不得伪造 active 证书或写入生产证书内共享信号状态。证据用既有 `provider=system`、`epistemic_type=hypothesis/estimate`，解释明确“模拟回放”；不新增 provider 枚举，不把虚构行情当 mairui 实测事实。生产证书不可用时仍按 §1.1 降级。仅管理员/自愿用户可使用 simulating 模板，永不生成计划草案。
- 以 §7.7 为准：无原因的候选先为 open，解除后为 released；均只有用户显式 `POST /plan-drafts` 才进入 drafted，不自动生草案。hold/wait 不生成候选。此条优先于旧 plan §2.5.4 的自动草案描述。
- 日报按 `(user_id, trade_date, revision)` 保存不可变版本；`GET /daily-reports/{date}` 取该日最新 ready/partial 完成版，列表每日期一条。构建中的新版不遮掉旧完成版；无完成版的日期详情返回 `404 NOT_FOUND`，由 `/today.daily_report` 表示 generating/not_yet。partial完成版在today映射 ready，缺口保留在日报/今日的相应结构，不能表示数据完整。
- **可空性补充**：`DailyReport.account.pnl_day` 与 `/terminal.account.pnl_day` 明确为 `string(decimal) | null`（缺上日估值/当日资金流等计算基准时）；两者 `position_pct` 明确为 `string(decimal) | null`（资产分母不可用或≤0时）。缺值在已有 gaps 或今日 data_gaps 中按适用原因列出，不填伪0；`regime` 无来源时为 null，不默认为 range。其余字段沿用原定义，不以 account=null 隐藏已存在账户。
- MVP聚合仍返回 §7.3 的全部必填字段；草案/提醒/计划未有记录时是空集合，unread_notifications 为实际通知表未读计数。尚未交付的全量 /plans、/notifications、/signals、/stream 留后续，不能用空壳200宣称对应业务已实现。

---

## 6. 状态机与原因码

### 6.0 状态机（非法跃迁 → `409 INVALID_STATE_TRANSITION`，`details: {from, to, allowed: []}`）
| 对象 | 状态 | 允许的跃迁（触发方） |
|---|---|---|
| 卡片 `card_completeness` | `draft` `documented` `runnable_candidate` `promoted` `retired` | 系统自动计算，客户端不可写 |
| 模板版本 `lifecycle` | `draft` `simulating` `published` `observing` `retired` | draft→simulating（管理员，G1–G7 通过）；simulating→published（管理员，满足 2.5.13 条件）；published⇄observing（健康度状态机，系统）；任意→retired（管理员） |
| 实例 `instance_status` | `proposed` `active` `paused` `archived` | proposed→active（用户确认）；active→paused（用户；或系统因 `LOSS_STREAK_PAUSE`）；paused→active（用户；或系统暂停到期后由系统恢复）；proposed/active/paused→archived（用户；`origin=system` 的实例只能由系统归档；分类结果变化后过时的 `proposed` 由系统归档）；archived 为终态。操作细则见 §6.0A（v0.2.7） |
| 候选信号 `candidate_signal_state` | `open` `drafted` `blocked` `released` `confirmed` `dismissed` `expired` `invalidated` `superseded` | open/released→drafted（用户拟定草案）或 blocked（系统）；drafted→blocked（系统）或 confirmed（确认草案）；blocked→drafted/released（最后一个生效原因解除，见下文）；非终止态→dismissed（用户）/expired/invalidated/superseded（系统）。v0.2.9 #30、#37：用户拟定时进入 `drafted`（`cause=user`）；`open`、`released`、`drafted` 都可调用 `POST /plan-drafts`，`blocked` 返回 `409 SIGNAL_NOT_EXECUTABLE`，终态返回 `409 INVALID_STATE_TRANSITION` |
| 原因 `reason_status` | `active` `released` `obsolete` | active→released（系统，或 `machine_checkable=false` 时由用户手动）；active→obsolete（所属信号终止） |
| 计划草案 `plan_draft_status` | `pending` `confirmed` `discarded` `expired` `stale` | pending→confirmed/discarded（用户）；pending→expired/stale（系统） |
| 研究候选 `research_candidate_status`（v0.2.9 T-A11） | `researching` `watching` `dropped` `planned` | 新建为 researching；researching⇄watching（用户，新版本 `decision=continue/watch`）；researching/watching→dropped（用户，`decision=drop`）；researching/watching→planned（系统：本人创建了 `candidate_id` 指向该候选的操作计划；本版没有入口，§7.7A）；`dropped`、`planned` 为终态，不再接受新版本（`allowed: []`）；不带 `decision` 或决定与当前状态相同的新版本不改变状态 |
| 导入批次 `import_status` | `uploaded` `parsing` `previewed` `committed` `failed` `discarded` `reverted` | uploaded→parsing（系统）；parsing→previewed/failed（系统）；previewed/failed→parsing（`PUT options`）；previewed→committed（确认）；previewed/failed→discarded（用户）；committed→reverted（用户） |
| 健康度 `health_state` | `published` `observing` | 见 2.8.2；`proposed_action: none \| review \| retire` 只用于提示 |

**候选解除阻断（T-M1206-CD-03）**：最后一个 `active` 原因解除且没有其他 `active` 原因时，仍有效的候选若仅有一条未消费的本轮合法 `drafted→blocked` 中断，且它记录的原草案中仍有属于本人、包含该候选、处于 `pending` 且未到期的草案，则恢复 `drafted`（`cause=reason_released`）。合法中断须在对象 `detail` 中带 `pending_draft_ids`。`open→blocked` 等其他方向不构成可恢复的中断。进入解除分支但不能恢复草案时走 `released`，存储终态无出边，恢复本身不写计划。实现见 #865@8c26fc4d 的 `signals/service.py:release_last_reason/transition`。

消费标记（事件 `detail.interruption_ids`）只在合法 `blocked` 出边上计入已消费集合，即 `from_state=blocked`、`to_state` 为 `drafted`、`released`、`dismissed`、`expired`、`invalidated` 或 `superseded`，且 `detail` 为对象。读端将标记解析为 UUID 后按 UUID 值配对，大小写在解析时归一，花括号、无连字符及 URN 形式也可解析，历史事件保持原值。载荷缺失、为 `null`、为 `[]`、非数组或含任一非法元素时，整组不消费。依据见 #865@8c26fc4d 的 `signals/service.py:BLOCK_EXITS/_unconsumed_interruptions/_draft_ids`。

非法方向的消费标记不计入已消费集合（如 `open→drafted`、`released→drafted`、`blocked→open/confirmed`、`from_state` 为 `NULL`，任意 UUID 拼写均如此）。没有可恢复的合法本轮中断、存在多条未消费中断或原草案已失效时，不恢复原草案。「无标记」指缺少可供恢复的中断或原草案标记，原草案标记也须为非空且每项均可解析为 UUID 的数组。同刻跨轮边界转 T-B1208-CD03-TIE，未定。

### 6.0A 策略实例操作（v0.2.7）
| 操作 | 请求体 | 合法转换 | 幂等（当前已是目标态） | 非法时 |
|---|---|---|---|---|
| `POST /strategy-instances/{id}/confirm` | 无 | proposed→active | active → `200`，不变 | paused/archived → `409 INVALID_STATE_TRANSITION` |
| `POST /strategy-instances/{id}/pause` | `{note: string(≤200) \| null}`（可省略请求体） | active→paused（`paused_by="user"`） | paused → `200`，不变（**系统暂停不会被改写成用户暂停**） | proposed/archived → 409 |
| `POST /strategy-instances/{id}/resume` | `{note: string(≤200) \| null}` | paused→active | active → `200`，不变 | proposed/archived → 409 |
| `POST /strategy-instances/{id}/archive` | `{note: string(≤200) \| null}` | proposed/active/paused→archived | archived → `200`，不变 | `origin=system` → 409（`allowed` 不含 `archived`） |

1. 成功时一律返回 `200 StrategyInstance`（完整对象）。幂等的空操作也返回 `200` 和当前对象，**不写事件**、不改 `updated_at`。
2. 发生状态转换时写一条 `/events`，`actor` 为 `user` 或 `system`。服务端对实例加行锁，并发请求串行执行；先完成的一方转换状态，后到的一方按幂等或非法规则处理。
3. `allowed` 示例：从 `proposed` 出发为 `["active","archived"]`；从 `active` 出发为 `["paused","archived"]`；从 `paused` 出发为 `["active","archived"]`；从 `archived` 出发为 `[]`；`origin=system` 的实例去掉 `archived`。
4. confirm 或 resume 时，如果实际运行的版本 `lifecycle` 不可运行（如 `retired`、`simulating`），返回 `409 STRATEGY_VERSION_NOT_RUNNABLE{lifecycle}`，状态不变。
5. resume 一个系统暂停（`pause_reason_code="LOSS_STREAK_PAUSE"`）的实例，视为“用户确认恢复”：清空暂停字段，并在事件 `detail` 中记 `{released_reason_code: "LOSS_STREAK_PAUSE"}`。用户暂停的实例不会被系统自动恢复。
6. 暂停期间该实例不生成新的候选信号；已存在的候选信号状态不变。归档时如何处理仍开放的候选信号，见 v0.2.7 未决 Q5。
7. 对 archived 实例 `PATCH` → `409 IMMUTABLE_RESOURCE`。
8. `POST /strategy-instances` 创建的实例 `origin="user"`、直接为 `active`（与 v0.2.6 一致）；`proposed` 只由周期分类器产生（`origin="classifier"`）；`origin="system"` 只由系统挂载（如 H-01）。v0.2.8：**ETF 不能创建实例**——`scope="security"` 且证券为 ETF → `422 INSTANCE_SCOPE_INVALID{scope, security_code, security_type:"etf", issue:"security_type_not_supported"}`；`scope="account"`/`"watch_group"` 的实例运行时跳过其中的 ETF（不报错，不产生候选信号和建议）；周期分类器对 ETF 各周期判 0 分（HG1，规则不变），不产生 `proposed` 实例；H-01 不挂到 ETF 持仓。v0.2.8 补充（架构师裁定）：`scope="security"` 且 `security_code` 不在证券主数据中 → `422 INSTANCE_SCOPE_INVALID{scope, security_code, issue:"unknown_security"}`（不带 `security_type`）。
9. **自愿模拟授权（T-B73 裁定，架构师 2026-11-07）**：本 MVP 不开放用户自愿参与模拟。
   - 实际运行版本为 `simulating` 时：普通用户创建或 confirm/resume → `409 STRATEGY_VERSION_NOT_RUNNABLE{lifecycle:"simulating"}`；管理员可以创建，实例只做模拟跟踪，不生成计划草案。
   - 系统挂载（`origin="system"`）对普通用户只挂 `published`/`observing` 版本。T-A14 修订：管理员账户可以挂 `simulating` 版本，实例只做模拟跟踪，建议带“模拟中”标记，不生成计划草案。
   - 以后开放自愿参与时，授权放在用户设置的 `simulation_opt_in`（布尔值，带 `opted_in_at`，用户本人开关，并写审计），列为 T-B79 后续项；本版不加字段，不加接口。
10. **`watch_group` 选择器（T-B73 裁定）**：
   - 选择器字段是 `watch_group_name: string | null`，对应 `watchlist_items.group_name`，按原样精确匹配。`scope="watch_group"` 时必填，其他 scope 必须为 `null`。
   - 成员在每次求值时动态解析为本人 `removed_at is null` 的条目，ETF 自动跳过。组为空时允许创建，只是不产生候选。
   - 本 MVP 不交付 watch_group 实例：`POST` 时 `scope="watch_group"` → `422 INSTANCE_SCOPE_INVALID{scope, issue:"scope_deferred"}`。实现、`StrategyInstance` 加 `watch_group_name`，以及迁移，都列入 T-B79。

### 6.1 不可执行原因码（`reason_code`，与 plan.md 2.5.9 一致；`GET /meta/enums` 下发，含默认解除条件）
| code | 默认 `release_condition.kind` | `check_on` | 可手动解除 |
|---|---|---|---|
| `DATA_STALE` | expr | tick | 否 |
| `KEY_DATA_MISSING` | expr | tick, daily_close | 否 |
| `LOW_CONFIDENCE` | expr | tick, daily_close | 否 |
| `NON_TRADING_TIME` | time | schedule | 否 |
| `SUSPENDED` | event | tick, daily_close | 否 |
| `LIMIT_LOCKED` | expr | tick | 否 |
| `ST_OR_DELISTING` | event | daily_close | 否 |
| `NEW_LISTING` | expr | daily_close | 否 |
| `INSUFFICIENT_CASH` | expr | cash_update, import | 否 |
| `T1_NOT_SELLABLE` | time / expr | schedule, holding_change | 否 |
| `NO_POSITION` | expr | holding_change, import | 否 |
| `POSITION_CAP_REACHED` | expr | tick, holding_change | 否 |
| `STRATEGY_BUDGET_EXHAUSTED` | expr | holding_change | 否 |
| `SECTOR_EXPOSURE_EXCEEDED` | expr | holding_change, tick | 否 |
| `REGIME_MISMATCH` | expr | daily_close | 否 |
| `SAME_DIRECTION_PLAN_EXISTS` | event | plan_change | 否 |
| `CONFLICTS_CONFIRMED_PLAN` | user_action | user_action | 是 |
| `BLOCKLISTED` | user_action | user_action | 是（通过 `/restrictions`；`machine_checkable=true`，对其调用 `/release` → `409 REASON_NOT_MANUALLY_RELEASABLE`，v0.2.9） |
| `COOLING_OFF` | time | schedule | 否（截止与解除见 §7.5、§7.11.2 RS-03） |
| `SAME_TEMPLATE_COOLDOWN` | time | schedule | 否 |
| `LOSS_STREAK_PAUSE` | user_action / time | user_action, schedule | 是 |
| `STRATEGY_CONFLICT` | user_action / expr | user_action, tick | 是（`evidence` 中写明对方候选信号的 id，v0.2.9；#30 写明：每个对方信号一条 `Evidence`，`key="signal.conflict_signal_id"`（保留键，不进 feature_catalog）、`value` 为对方信号的 uuid、`unit=null`、`provider="system"`、`endpoint=null`、`epistemic_type="fact"`，`data_as_of`、`fetched_at` 为检测时刻；不另设字段） |
| `USER_MUTED` | user_action / time | user_action, schedule | 是（通过 `/restrictions`；`machine_checkable=true`，对其调用 `/release` → `409 REASON_NOT_MANUALLY_RELEASABLE`，v0.2.9） |

**RS-02 同模板冷却（新增 `SAME_TEMPLATE_COOLDOWN`）**：候选写入场景使用专用码 `SAME_TEMPLATE_COOLDOWN` 表示“同用户、同证券、同策略版本（模板）已有前序候选”，不使用 `COOLING_OFF`。前序候选的 `content.created_at` 必须在候选写入时点已可见，窗口为 `[previous.content.created_at, expiry_at)`，`expiry_at` 为该时点起算第 `config/risk_controls.yaml` `executability.same_template_cooldown_days` 个交易日的 15:00（北京时间），现值为 3。按前序候选的 `created_at`（北京时间）确定起算日。若在交易日 15:00 前写入（含盘前 09:30 前、盘中和午休），当天计为第 1 个交易日。若在交易日 15:00 整点及之后写入（盘后），或在非交易日写入，则下一开市日计为第 1 个交易日。例如，2026-11-02 16:00 写入，11-03、11-04、11-05 分别为第 1、2、3 个交易日，`expiry_at` 为 2026-11-05 15:00。此口径出处为 `docs/plan.md` 第 9 节问题 30，已核实原文“同模板同证券冷却 3 个交易日”。交易日历缺失时不判定，写入 `gaps` 的 `no_source`，不得用自然日补齐。命中时写入 `NonExecutableReason`，其 `release_condition={kind:"time", at:expiry_at, event:null, action:null, check_on:["schedule"], human_text:"同模板同证券冷却至到期交易日15:00（北京时间）", machine_checkable:true}`。该原因自动解除，手动调用 release 返回 `409 REASON_NOT_MANUALLY_RELEASABLE`。计划场景仍沿用本表中 `SAME_DIRECTION_PLAN_EXISTS` 的 `plan_change` 检查时机。

RS-02 受影响入口与验收（按入口）：

- `signals.service.write_candidate`：以候选写入时可见的前序候选做同用户、同证券、同 `strategy_version_id` 匹配，按半开交易日窗口命中后写入 `SAME_TEMPLATE_COOLDOWN`。日历缺失只记 gap，不写阻断原因，不以 0 值代替。
- `GET /candidate-signals`、`GET /candidate-signals/{id}`：返回 `SAME_TEMPLATE_COOLDOWN` 的 `code`、`release_condition`、`machine_checkable`、`status`，窗口到期前保持 `active`，到期后自动变为 `released`。
- `GET /non-executable-reasons` 与 `POST /non-executable-reasons/{id}/release`：列表和详情保持 `SAME_TEMPLATE_COOLDOWN` 的同一原因投影。该自动原因的手动解除返回 `409 REASON_NOT_MANUALLY_RELEASABLE`，与 `COOLING_OFF` 一致，不新增 HTTP 错误码。
- `signals.service.recheck_restriction`：删除 restriction 时不得释放 `SAME_TEMPLATE_COOLDOWN`。只重查对应的 `BLOCKLISTED`、`USER_MUTED`、`COOLING_OFF` 原因，`SAME_TEMPLATE_COOLDOWN` 不在 restriction 重查集合内，继续按时间检查。
- 前端/测试须同步新码。只读 `git grep` 发现原因码全集硬编码于 `src/frontend/prototype/src/labels.ts`、`src/frontend/prototype/src/types/contract.ts`、`src/frontend/src/api/enums.ts`、`src/frontend/src/i18n/labels.ts`；`tests/` 未发现原因码全集列表。

### 6.2 周 K 口径（`freq=w`，v0.2.7）
1. **聚合方式**：由日 K 按自然周（周一到周日，北京时间）聚合，复权方式与同一请求的日 K 完全相同（`qfq` 与 `hfq` 都先对日线复权再聚合；`adjust` 默认 `qfq`）。不直接使用麦蕊的周线。
2. **`t`**：该周最后一个**有成交**的交易日（停牌日不算）。当周还没有结束时，`t` 为截至目前最新的有成交交易日。
3. **字段**：`open` 为该周第一个有成交日的开盘价；`close` 为 `t` 当日的收盘价；`high`/`low` 为周内最高和最低；`volume`、`amount` 为求和；`avg_price` 与日线相同为 `null`（§5.1 `Bar`）。
4. **`pre_close`**：上一根周 K 的 `close`；第一根取该周首个有成交日的日线 `pre_close`，没有则为 `null`。
5. **不完整周**（节假日、部分停牌）照常聚合，不补齐；整周停牌或休市的那一周**不出 bar**；麦蕊停牌占位行（`sf=1`）不参与聚合。
6. **`is_final`**：该周最后一个交易日已收盘、且当日日线已入库时为 `true`；否则为 `false`（包括盘中和收盘后日线尚未入库的时段）。
7. **复权映射**：`qfq` 对应麦蕊 `f`，`hfq` 对应 `b`，`none` 对应 `n`【待 T003 补测：`f` 与 `fr` 的差别、前复权基准日如何取得（填 `adjust_as_of`）】。
8. `limit`、`before`、`next_before` 按周 K 根数计算，规则与日 K 相同。

---

## 7. 端点
约定：标 🔒 的需要登录且账号已批准；标 🛡 的需要 `role=admin`；标 ⚖ 的为建议类输出，前端须展示固定免责提示（1.3，v0.2.5 起无服务端门槛）；列表接口均按 1.2 分页，除非注明。请求体字段未注明可空的都必填。

### 7.1 认证与账号
| 方法 | 路径 | 说明 | 请求 → 响应 |
|---|---|---|---|
| GET | `/meta/registration` | 注册模式（不需登录），前端据此隐藏注册入口 | → `200 {mode: registration_mode}`（v0.2.5：不再有文书版本） |
| POST | `/auth/register` | 注册，状态为 `pending`。**V1 默认 `registration_mode=closed`**，一律返回 `503 REGISTRATION_CLOSED`；本人账号由 CLI 创建 | `{username: string(4–32，^[a-z0-9_]+$，服务端转小写；保留词 admin/root/system 等 → 400 VALIDATION_ERROR), password: string(10–128，须含字母与数字，不得等于用户名，不得在弱口令表中), display_name: string(1–32), invite_code: string \| null（V1 不用）, apply_note: string(≤200) \| null, website: string \| null（v0.2.8 蜜罐，可选）, form_started_at: int \| null（v0.2.8，可选）}`；提交注册即视为已知悉固定免责提示（注册页展示），不记录同意；旧客户端发来的 `agreements` 字段被忽略（v0.2.5） → `201 {id, username, status:"pending"}`；`invite` 模式下 `invite_code`、`apply_note` 必填，邀请码无效（不存在/过期/已用/已吊销/绑定的用户名不符）一律 `400 VALIDATION_ERROR {fields:[{field:"invite_code", issue:"invalid"}]}`；可能返回 `409 CONFLICT`、`503 REGISTRATION_CLOSED`（含邀请功能未上线时的 `invite` 模式）、`429 RATE_LIMITED`。**蜜罐与最短填写时间（v0.2.8，架构师裁定）**：`website` 是前端隐藏的输入框（不可见、`tabindex=-1`、`autocomplete=off`），正常提交为空串或不传；`form_started_at` 是注册表单首次渲染时的毫秒时间戳（Unix epoch ms），前端应按服务端时钟校正（用 `GET /meta/registration` 响应头 `Date` 与本地时钟的差值），不传则不做此项检查。两字段是注册体的正式字段，**不触发** `extra=forbid` 的 `400 VALIDATION_ERROR`（其他未知字段仍 400）；`website` 不校验内容与长度；`form_started_at` 不是整数 → `400 VALIDATION_ERROR`。**命中条件**：`website` 去首尾空白后非空；或 `form_started_at` 存在且“服务端当前毫秒时间 − `form_started_at` < 3000”（含未来时间）。**判定顺序**：请求体超过全局上限 → `413 PAYLOAD_TOO_LARGE`（中间件，全局规则，v0.2.9 内评审裁定，先于注册模式）→ 注册模式（`closed` → 503；v0.2.9 写明：`closed` 时**不论请求体格式是否正确**——非法 JSON、缺字段、类型错误、未知字段——一律先返回 `503 REGISTRATION_CLOSED`，请求体解析与校验不得先于模式判断；只有请求体超过全局上限的 `413` 在它之前）→ IP 限速（命中的请求同样计数）→ 字段与邀请码校验（400）→ 用户名冲突（409）→ 待审核数上限（全站 `pending` 账户数 ≥ `pending_cap`，默认 200 → `503 REGISTRATION_CLOSED`，与关闭注册同码同体）→ 蜜罐。**命中时**返回与正常注册相同的状态码和响应体（`201 {id: 随机 uuid, username: 归一化后的用户名, status:"pending"}`），但不创建用户、不消耗邀请码、不进入待审核列表；写审计 `auth.register_honeypot`（`actor_id=null`，`detail` 只含 `{trigger: "website"\|"too_fast"\|"both"}`，**不记录用户名、口令、申请说明等任何表单内容**，`ip_hash` 照常）。3000 毫秒是固定规则，不进配置 |
| POST | `/auth/login` | 登录 | `{username, password}` → `200 {user: Me, csrf_token}` + Set-Cookie；可能返回 `401 INVALID_CREDENTIALS`、`403 ACCOUNT_NOT_APPROVED{status, reason?}`、`403 ACCOUNT_LOCKED{retry_after_s}` |
| POST | `/auth/logout` 🔒 | 注销 | → `204` |
| POST | `/auth/password` 🔒 | 修改密码，同时注销其他会话并轮换当前会话 | `{old_password, new_password}` → `204` + Set-Cookie（新 `sid`、新 `csrf_token`；前端从 Cookie 重读 CSRF 令牌）；旧密码错误 → `400 VALIDATION_ERROR`（`fields:[{field:"old_password", issue:"incorrect"}]`），计入 T-B03a 限速。**新密码规则（BACKLOG B5，架构师裁定，出处 `auth/passwords.py:PasswordPolicy.issues`、`api/v1/auth.py:change_password`）**：`new_password` 复用注册密码四条规则（10–128 字符，默认值取自 `config/auth.yaml`；含 ASCII 字母与数字；不得等于用户名（双方去首尾空白、转小写后比较）；不得在弱口令表中（按小写匹配）），另须与旧密码不同（按原字符串精确比较：区分大小写、不去空白）。密码校验的 `400 VALIDATION_ERROR` 沿用 §1 既有信封（`fields[]`，可多条），按三层时序：①请求模型层先行——两字段空串、超长（>1024 字符）、缺字段、类型错误、未知字段按 §1 通用字段校验返回（如 `String should have at least 1 character`、`String should have at most 1024 characters`），不进入下层；②旧密码先验——不匹配返回 `{field:"old_password", issue:"incorrect"}`，新密码规则不运行；③旧密码正确后，新密码业务校验失败返回 `{field:"new_password", issue}`，issue 仅取 `"must be at least 10 characters"`、`"must be at most 128 characters"`、`"must contain both letters and digits"`、`"must not equal username"`、`"too common"`、`"must differ from old_password"`。前端表单可本地预校验长度与字母数字，弱口令、同用户名以服务端为准，按 `fields[]` 显示在对应字段 |
| GET | `/me` 🔒 | 当前用户 | → `Me {id, username, display_name, role, status, entitlements: {key: value}, data_licence_status: data_licence_status}`（v0.2.5 删 `consents`、`risk_assessment`；v0.2.6 加 `data_licence_status`） |
| GET/PUT | `/me/profile` 🔒 | 投资画像（版本化，PUT 生成新版本；全部由用户自报） | `{horizon_pref: horizon[], effort: "low"\|"medium"\|"high" \| null, risk_tolerance: int(1–5) \| null, experience: "novice"\|"intermediate"\|"advanced" \| null, max_single_position_pct: string(decimal，5–50，最多 2 位小数；pattern `^(?:(?:[5-9]\|[1-4]\d)(?:\.\d{1,2})?\|50(?:\.0{1,2})?)$`，只接受字符串，v0.2.9 内 T-B47 裁定)}` → `{version_no, ...}`；无画像时 GET → `404 NOT_FOUND`（分类器按未填写处理）。三个自报字段为 null 表示未填写：分类器不封顶、不提示（plan 2.5.3、2.5.14）。v0.2.5 删 `assessment_id`、`questionnaire_version` 与 `exceeds_assessment` 校验 |
| GET | `/me/data-licence` 🔒 | 本人数据证书状态（v0.2.6，plan 2.1B） | → `200 DataLicenceStatus`；**永不返回证书值**；证书设置开关关闭时照常可用（v0.2.8 补充） |
| PUT | `/me/data-licence` 🔒 | 设置或替换本人麦蕊证书：服务端用 `ingest` 公钥加密后存库，并投递一次验证 | `{licence: string（去首尾空白后 16–64 位，`^[A-Za-z0-9-]+$`，【待核实 T-B05】；v0.2.9 内 T-B47 裁定：OpenAPI 写明 `minLength: 16`、`maxLength: 64`、pattern `^[A-Za-z0-9-]{16,64}$`，首尾空白由服务端去除后再校验）, tier: data_licence_tier, has_quant_pro: boolean, expires_on: string(date) \| null}` → `202 DataLicenceStatus`（`status: "pending_verification"`）；同一证书已绑定其他账号 → `409 DATA_LICENCE_IN_USE`；格式不符 → `400 VALIDATION_ERROR`（`field: "licence"`，消息不含输入值）；10 次/小时 → `429 RATE_LIMITED`。**管理员暂停期间（v0.2.8，架构师裁定）**：暂停**按用户记录**，不随证书行的替换或删除而消失。暂停期间 PUT（新证书或同一证书）照常校验（400/409/429 同上），通过后保存密文和元数据，返回 `202 DataLicenceStatus`，其中 `status` 仍为 `"paused_by_admin"`；**不投递验证**，`ingest` 不使用该证书；DELETE 后再 PUT 同样不解除暂停。只有管理员 resume 能解除（§7.9）。**重复 PUT 同一证书**（与当前证书相同，按服务端 HMAC 判定）：`paused_until` 未到期时保留；状态为 `quota_exceeded` 或 `ip_limited` 时保持该状态；这两种情况返回 `202` 与当前状态，不投递验证，只更新 `tier`、`has_quant_pro`、`expires_on`。其余情况照常转为 `pending_verification` 并验证。**删除后重新提交（v0.2.8 补充，架构师裁定）**：状态为 `quota_exceeded`、`ip_limited`，或 `active` 但 `paused_until` 未到期时 DELETE，之后在 `paused_until` 到期前重新 PUT **同一证书**（服务端用带密钥的证书指纹（HMAC）判定，不存明文，指纹不出现在任何响应中）→ 恢复删除前的 `status` 与 `paused_until`，返回 `202 DataLicenceStatus`，到期前不投递验证；换成不同证书照常转为 `pending_verification` 并验证；`paused_until` 到期后再 PUT 按新提交处理。**证书设置开关（v0.2.8 补充）**：`DATA_LICENCE_SETTINGS_ENABLED=false`（生产默认）时 → `503 MAINTENANCE`（在请求体格式校验之后、限速与其他判断之前：请求体格式错误先返回 `400 VALIDATION_ERROR`），前端显示“设置暂未开放”。与注册接口顺序不同的原因（v0.2.9 写明）：注册是公开端点，关闭时整体不可用，所以模式判断最先；证书设置是登录后的局部开关，格式错误照常提示 |
| PATCH | `/me/data-licence` 🔒 | 只改元数据（不改证书） | `{tier?: data_licence_tier, has_quant_pro?: boolean, expires_on?: string(date) \| null}` → `200 DataLicenceStatus`；省略的字段不变；`tier`、`has_quant_pro` 不可为 null（传 null → `400 VALIDATION_ERROR`，OpenAPI 不标 nullable），`expires_on: null` 表示清除到期日（v0.2.9 内 T-B47 裁定）；未设置 → `409 DATA_LICENCE_NOT_SET`；证书设置开关关闭时 → `503 MAINTENANCE`（v0.2.8 补充，同 PUT：请求体格式校验 `400` 先于 503，之后才是 `409 DATA_LICENCE_NOT_SET` 等判断，v0.2.9 写明） |
| DELETE | `/me/data-licence` 🔒 | 删除本人证书（密文清除，`ingest` 15 秒内停止使用；该证书名下的行情数据按保留策略清理） | → `204`；未设置也 `204`（幂等）；管理员暂停期间 DELETE 照常清除密文，之后 `GET` 仍返回 `status:"paused_by_admin"`（证书相关字段为 null），暂停记录保留（v0.2.8）；证书设置开关关闭时照常可用（用户随时能删除自己的证书）；删除时如处于冷却（见 PUT 行），服务端保留该证书的指纹与删除前的 `status`、`paused_until`，到 `paused_until` 为止，只用于判定同一证书重新提交，不保留明文和密文（v0.2.8 补充）。**冷却记录保留期（v0.2.9 内，评审 be607b3/f72b8c7/8fd9502 裁定）**：`paused_until` 为 null（删除时没有处于冷却，如 `ip_limited` 未定恢复时间）的记录最多保留到删除后 24 小时，有 `paused_until` 的保留到 `paused_until`，两者以先到者为准；契约其他地方规定更短期限的以更短者为准。周期任务物理删除过期记录；读取时过期记录一律视为不存在（未清理也不得用于恢复状态）。**到期边界（v0.2.9 内，T-T25 裁定）**：到期时刻 = `paused_until`（非 null 时）或删除时刻 + 24 小时（`paused_until` 为 null 时），上文“两者以先到者为准”即按此取值；记录仅在当前时间早于到期时刻时有效，等于到期时刻即已过期；PUT 行的“`paused_until` 未到期”同样指当前时间早于 `paused_until`，恰好等于时按到期后的新提交处理；时间用数据库服务器 UTC 时间比较（plan 7.3） |
| POST | `/me/data-licence/test` 🔒 | 让 `ingest` 用本人证书调用一次轻量接口 | → `202 {verification_id: uuid}`，结果经 SSE `data_licence` 与 `GET /me/data-licence` 获取；未设置 → `409 DATA_LICENCE_NOT_SET`；5 次/小时 → `429 RATE_LIMITED`；采集暂停 → `503 INGEST_PAUSED`；管理员暂停期间 → `409 DATA_LICENCE_UNAVAILABLE{status:"paused_by_admin"}`（v0.2.8）；证书设置开关关闭时 → `503 MAINTENANCE`，先于上述各项判断（v0.2.8 补充；本接口无请求体，所以 503 最先，v0.2.9 写明） |
| GET/PATCH | `/admin/users` 🛡 · `/admin/users/{id}` 🛡 | 审核和停用账号 | GET 列表分页（§1.2）`?status=&q=`，元素 `AdminUser {id, username, display_name, status: account_status, role, apply_note: string \| null, created_at, register_ip_region: string \| null（粗粒度）, same_ip_registrations: int, same_ip_flag: boolean（超过 plan 6.1 `admin.same_ip_highlight_threshold`，只作提示）, review_reason: string \| null, reviewed_at: string(datetime) \| null, last_login_at: string(datetime) \| null}`；PATCH `{status: "approved"\|"rejected"\|"disabled", reason: string(≤200) \| null}`：`rejected`、`disabled`，以及从 `disabled` 恢复为 `approved` 时 `reason` 必填，否则 `400 VALIDATION_ERROR`（v0.2.4 #12） |

当前用户确认规则已随 #853 合入生效。`GET /me` 返回 HTTP 200 时，只有正文带非空字符串 `id` 才能确认当前用户。`id` 为空串、缺 `id`、或响应体为 `null`/空/非对象时，拒绝确认（查询为失败，不把该正文写成成功 `Me`），不视为未登录，也不映射为 `401`。未登录只由服务端 `401 AUTH_REQUIRED` 判定。仅缺 `role` 且 `id` 为合法非空字符串时可以确认成功，但不授予管理权限。客户端确认当前用户时不强制 `id` 为 UUID 格式（`src/frontend/src/api/queries.ts` 的 `readVerifiedMe`、`src/backend/app/api/v1/me.py` 的 `me` 和 `build_me`）。

`GET /me` 返回 `200` 时，正文 `id` 去除首尾空白后为空（含纯空格、制表符、全角空格 `U+3000`、不换行空格 `U+00A0`），按损坏 `200` 处理：查询按普通错误失败（非 `ApiError`），不确认当前用户，不跳登录。零宽字符（如 `U+200B`）不在本条范围。本条随 #883 合入 main 生效（`src/frontend/src/api/queries.ts` 的 `readVerifiedMe`、`src/frontend/src/api/errorPolicy.ts` 的 `globalErrorAction`、`src/frontend/src/api/T-M1207-ADJ06-me-blank.test.tsx` 的 M1）。

**客户端会话复核（#853）**。登录 `200` 或登出 `204` 成功结算时清会话与 ETag 缓存，重叠的会话变更和无法从已读登录正文取得可信初值的情况也走此流程，以当前同源 Cookie 发起绕过缓存的 `GET /me` 确认主体，`401` 表示无认证主体，登录正文仅作暂态初值。损坏成功正文的完整处置超出契约、未验证且非交付条件，跨标签 Cookie 应用时序未验证（`src/frontend/src/api/accountQueries.ts` 的 `settleAuth`、`src/frontend/src/api/client.ts` 的 `request`、`src/frontend/src/app/queryClient.ts` 的 `clearSessionQueries` 和 `listenForSessionChanges`、`src/backend/app/api/v1/auth.py` 的 `login` 和 `logout`）。

#### 管理端用户 PATCH 的状态迁移与判定顺序（v0.2.9 #42，T-B150 评审）

- **允许的迁移**：`pending` → `approved` / `rejected`；`approved` → `disabled`；`rejected` → `approved`；`disabled` → `approved`。与前端 ACTIONS、后端 `_USER_TRANSITIONS` 及 `test_transitions_return_list_projection_and_append_history` 一致。
- **非法迁移**：请求体校验通过后，不在上述集合中的迁移（含保持原状态）→ `409 INVALID_STATE_TRANSITION`，见 `test_invalid_transition`。按 §4，`details` **应当给出** `{from, to, allowed}`：`from` 为当前状态，`to` 为请求目标，`allowed` 为从 `from` 出发、本接口允许到达的目标，按 §3 `account_status` 枚举顺序排列。因此 `pending` 对应 `["approved", "rejected"]`，`approved` 对应 `["disabled"]`，`rejected`、`disabled` 对应 `["approved"]`。请求目标为 `pending` 或其他不在请求体枚举中的值时，先返回 `400 VALIDATION_ERROR`。
- **管理员不得改自己**：管理员对自身账号的 PATCH，即使迁移原本合法，也返回 `409 INVALID_STATE_TRANSITION`；`details` 同样应当给出 `{from, to, allowed}`，其中 `allowed` 为 `[]`（本接口不能修改自己）。在 `patch_user` 读取目标账号存储之前判定；认证所需的用户读取不受此限制。见 `test_admin_cannot_patch_self_before_storage`、`test_real_admin_cannot_patch_self`。
- **判定顺序**：沿用 §1.3 的全局与路由规则；`current_admin` 先将未登录、非 `approved` 或非 admin 请求判为 `404 NOT_FOUND`，缺 CSRF 也不例外（`test_hidden_before_validation_or_csrf`）；确认管理员后，CSRF 先于请求体校验，缺失或不符 → `403 CSRF_FAILED`（`test_confirmed_admin_csrf_precedes_payload_validation`）。请求体校验通过后，非法 UUID → `404 NOT_FOUND`；随后先判定不得改自己，再读目标账号，不存在或已注销 → `404 NOT_FOUND`；之后判定非法迁移，最后检查该迁移是否缺少必填理由。见 `test_admin_invalid_uuid_is_not_found`、`test_missing_deleted_and_invalid_target`、`test_invalid_transition`。
- **已知实现缺口**：目前 `patch_user` 的上述两个 409 分支只抛出错误码，未携带 `details`；本条规定应当返回的结构，不表示实现已经补齐。

### 7.2 账户、成交与导入（只返回掩码字段）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/accounts` 🔒 | 券商账户（GET 列表元素与 POST 响应同为 `BrokerAccount`）：`{id, broker_name: string \| null, alias, shareholder_code_masked, fund_account_masked, created_at}`；POST 只接受 `alias` 和 `broker_name`：`{broker_name: string(1–32), alias: string(1–32) \| null}`（v0.2.9 内 T-B46 裁定：去首尾空白后计长度）。T-A198：响应 `broker_name` 必填可空，历史未存券商名时为 null；POST 请求仍必填非空字符串，不放宽请求校验；逐入口验收见 §9.1 |
| POST | `/imports` 🔒 | `multipart/form-data`：`file`、`account_id`、`kind: "trades"\|"positions"\|"cash_movements"`、`snapshot_as_of: string(datetime) \| null`（持仓快照时间，可后补；multipart 中缺省或空串都按 null，v0.2.9 内 T-B46 裁定）。仅 `kind=cash_movements` 可传 `coverage_from`、`coverage_to`（各为 `string(date) \| null`，缺省或空串按 `null`；只给有值的一端返回 `400 VALIDATION_ERROR`，`field` 指向缺失端；区间校验见下文资金流水导入）。文件类型按扩展名与内容判定（`.csv`/`.txt`/`.xls`/`.xlsx`），schema 无法表达，类型不符 → `422 IMPORT_FILE_ERRORS`（`IMPORT_UNSUPPORTED_FILE_TYPE`）。原始文件存放在仓库外、加密并做访问控制的存储中（plan.md 3.5A）→ `201 {batch_id, status: "uploaded", file_findings: ImportFinding[]}`，随后后台解析。上传阶段的文件级 error（空文件、过大、类型不符、行数超限）→ `422 IMPORT_FILE_ERRORS{findings}`，**不创建批次**。同一文件再次上传**不报错**，在 `file_findings` 中给出 warning `IMPORT_DUPLICATE_FILE{batch_id}`。v0.2.8：交割单与持仓文件中的 ETF 按证券主数据识别，照常导入并重建持仓；可转债不在主数据中，仍按 `IMPORT_UNKNOWN_SECURITY` 处理（`import_as_is` / `skip_row`） |
| GET | `/imports` 🔒 | 批次列表（分页，`?account_id=&status=`；`account_id` 不是本人账户 → `404 NOT_FOUND`，v0.2.9 内 T-B46 裁定）：元素 `ImportBatchSummary {batch_id, account_id, kind, status: import_status, parser_id: string \| null, stats, created_at, committed_at: string(datetime) \| null, reverted_at: string(datetime) \| null, coverage: {from, to, source} \| null}`（v0.2.4 #12）；资金流水批次的 `coverage` 返回区间，其他 kind 为 `null` |
| GET | `/imports/{batch_id}` 🔒 | `{batch_id, account_id, kind, status: import_status, parser_id: string \| null, parser_version: string \| null, detected_encoding: string \| null, encoding_override: string \| null, encoding_confidence: number \| null, format_score: number \| null, detected_columns: string[], mapping: {[column]: field} \| null, snapshot_as_of: string(datetime) \| null, file_findings: ImportFinding[], stats: {rows, ok, warning, error, skipped, new, duplicate_in_db, duplicate_in_file, possible_duplicate_of_manual, needs_action_open: int}, created_at, committed_at: string \| null, reverted_at: string \| null, coverage: {from, to, source} \| null}`。`parser_id` 取 `tdx_trades_v1` / `tdx_positions_v1`（旧名 `fmt_a_*` 作为别名接受），资金流水解析器为 `tdx_cash_movements_v1` / `cash_movements_csv_v1`。资金流水批次的 `coverage` 返回区间，其他 kind 为 `null`。轮询间隔 ≥ 1 秒，或等 SSE `notification(kind=import)` |
| GET | `/imports/{batch_id}/rows` 🔒 | 预览行（分页，`?status=&code=&dedup_status=`）：`{row_no, status: import_row_status, kind: "trade" \| "event" \| "ignored" \| "cash_movement", dedup_status: dedup_status \| null, findings: ImportFinding[], raw_masked: string, normalized: {trade_date, trade_time: string \| null, security_code, name, side: trade_side \| null, qty, price, amount, fee_total: string \| null, net_amount: string \| null, biz_type_raw: string} \| 资金流水结构（见下文） \| null}`。`raw_masked` 是掩码后的原始行；**不返回原始股东代码或资金账号**。资金流水行的 `raw_masked` 不含任何账号。**v0.2.9 内，T-live-83a031c §8 裁定**：批次为 `discarded` 或 `failed` 时预览行已删除，返回 `200`、`items: []`、`next_cursor: null`（不返回 410）；批次状态与计数以 `GET /imports/{batch_id}` 的 `status`、`stats` 为准（批次头保留） |
| PUT | `/imports/{batch_id}/options` 🔒 | 改编码、解析器、列映射或快照时间并重新解析：`{encoding_override: "utf-8"\|"utf-8-sig"\|"gbk"\|"gb18030" \| null, parser_id: "tdx_trades_v1"\|"tdx_positions_v1"\|"fmt_a_trades_v1"\|"fmt_a_positions_v1"\|"tdx_cash_movements_v1"\|"cash_movements_csv_v1" \| null, mapping: object \| null, snapshot_as_of: string(datetime) \| null}`（v0.2.9 内 T-B46 裁定：两个字段为内联取值，不进 §3；`utf8`、`gb2312`、`cp936` 等别名不再接受；`fmt_a_*` 是旧名别名；解析器与批次 `kind` 不符 → `400 VALIDATION_ERROR`（`field: "parser_id"`）） → `202 {status: "parsing"}`；资金流水批次还可改 `coverage_from`、`coverage_to`（各为 `string(date) \| null`），改后重新解析；只给有值的一端或清空已有区间的一端返回 `400 VALIDATION_ERROR`，`field` 指向缺失端；只允许 `previewed`/`failed`，否则 `409 INVALID_STATE_TRANSITION` |
| POST | `/imports/{batch_id}/findings/{finding_id}/resolve` 🔒 | 处理一条提示：`{choice: string, reason: string \| null}` → `200 ImportFinding`；`choice` 须在该提示的 `resolution_choices` 中（非空即可处理，不限 `needs_action`，§4.1“处理选项”）；覆盖类选项 `reason` 必填（≤200），否则 `400 VALIDATION_ERROR`；写审计（v0.2.4 #11） |
| POST | `/imports/{batch_id}/confirm` 🔒 | 两步提交的第二步，支持 `Idempotency-Key`：`{mode: "all" \| "valid_rows_only", acknowledge_warnings: boolean}` → `200 {status: "committed", written: {trades: int, events: int, snapshot_positions: int, cash_movements: int}, reconciliation: {status: reconciliation_status, diff_count: int} \| null}`。可能返回 `422 IMPORT_FILE_ERRORS`、`422 IMPORT_ROW_ERRORS`（`mode=all` 且有 error 行，或资金流水部分确认触发下文拒绝条件）、`422 IMPORT_WARNINGS_UNACKNOWLEDGED`、`422 IMPORT_NOTHING_TO_COMMIT`、`409 INVALID_STATE_TRANSITION`。成交与持仓批次的 `valid_rows_only` 只写 `ok`/`warning` 且 `dedup_status=new` 的行。资金流水批次两种模式均只写可映射为 `deposit`/`withdraw` 的 `ok`/`warning` 行，含跨批同键副本；`valid_rows_only` 遇覆盖区间内应写而未写的银证行须拒绝，确认不改区间（见下文）。资金流水批次的 `reconciliation=null`；推断区间须在请求体带 `acknowledge_coverage: true`，否则 `400 VALIDATION_ERROR`（`field: "acknowledge_coverage"`）。仅表头且有声明区间时允许确认，`written.cash_movements=0`。 |
| POST | `/imports/{batch_id}/discard` 🔒 | 放弃未提交的批次 → `{status: "discarded"}`（只允许 `previewed`/`failed`）。**v0.2.9 内，T-live-83a031c §8 裁定**：同一事务删除该批次的全部预览行与解析出的未提交行级数据；批次头（`stats`、`file_findings` 等）保留；原始文件按现有留存策略处理（plan 3.5 ①）；之后对该批次 resolve 提示 → `409 INVALID_STATE_TRANSITION` |
| POST | `/imports/{batch_id}/revert` 🔒 | 回滚已提交批次 → `{status: "reverted"}`；资金流水批次按 `import_batch_id` 删除或作废本批流水，覆盖并集只移除本批独占的日期 |
| GET | `/imports/{batch_id}/errors.csv` 🔒 | `text/csv; charset=utf-8`（带 BOM）：列 `row_no, code, severity, field, message, raw_masked`；只含**掩码后**的原始行；`discarded`/`failed` 批次只有表头（v0.2.9 内，T-live-83a031c §8 裁定） |
| GET/POST | `/trades` 🔒 · `/trades/{id}` 🔒 | 成交列表和手工录入；原记录不可修改，更正时写更正记录。GET `?account_id=&security_code=&from=&to=&include_voided=`（`include_voided` 为布尔，缺省 `false`＝只返回未作废记录，`true` 时一并返回已作废记录并以 `voided`/`void_reason`/`voided_at` 标明；T-F58 裁定，出处 `src/backend/app/api/v1/trades.py:list_trades` 参数默认值）（分页；`account_id` 不是本人账户 → `404 NOT_FOUND`，v0.2.9 内 T-B46 裁定），元素 `Trade {id, account_id, trade_date, trade_time: string \| null, security_code, name, side: trade_side, qty: string(decimal), price: string(decimal), amount: string(decimal), fee_total: string(decimal) \| null, net_amount: string(decimal) \| null, source: "import"\|"manual", batch_id: uuid \| null, voided: boolean, void_reason: string \| null, voided_at: string(datetime) \| null, corrects_trade_id: uuid \| null, created_at}`。POST `TradeCreate {account_id, trade_date, trade_time: string \| null, security_code, side, qty: string(decimal，pattern `^(?!0+(?:\.0+)?$)\d{1,16}(?:\.\d{1,4})?$`), price: string(decimal，pattern `^(?!0+(?:\.0+)?$)\d{1,16}(?:\.\d{1,8})?$`), fee_total: string(decimal，pattern `^\d{1,16}(?:\.\d{1,4})?$`) \| null, corrects_trade_id: uuid \| null, reason: string \| null（corrects_trade_id 非空时必填）}` → `201 Trade`，支持 `Idempotency-Key`；带 `corrects_trade_id` 时在同一事务中作废原记录并写入新记录（v0.2.4 #12；v0.2.5 删除同意要求）。v0.2.9 内 T-B46/T-B47 裁定：decimal 字段只接受字符串（JSON 数字与空串 → `400 VALIDATION_ERROR`）；`security_code`（查询参数与请求体）pattern `^(?:(?:SH\|SZ\|BJ\|sh\|sz\|bj)[0-9]{6}\|[0-9]{6}(?:\.(?:SH\|SZ\|BJ\|sh\|sz\|bj))?)$`，服务端去空白、转大写后规范为 `600001.SH` 形式；格式合法但推断不出市场 → `400 VALIDATION_ERROR`（`field: "security_code"`） |
| POST | `/trades/{id}/void` 🔒 | 作废一条成交（v0.2.4 #12）：`{reason: string(1–200)}` → `200 Trade`；已作废 → `409 INVALID_STATE_TRANSITION`；导入批次回滚造成的作废，`void_reason` 为 `"batch_reverted:{batch_id}"`；写审计 |
| GET | `/snapshots` 🔒 | 持仓快照 |
| GET | `/reconciliation?account_id=` 🔒 | 对账结果：`{status: reconciliation_status, as_of: string(datetime) \| null, items: [{kind: reconciliation_item_kind, security_code: string \| null, name: string \| null, ours: string(decimal) \| null, broker: string(decimal) \| null, diff: string(decimal) \| null, important: boolean, note: string}], diff_types: [{kind: reconciliation_item_kind, count: int（>0）, important: boolean}]}`。`diff_types` 同 §5.3。成本按**摊薄成本**比较（我方重建值计入分红：现金红利冲减、股息红利税补缴计入，与通达信一致，v0.2.2），容差 `max(0.01 元, 0.1%)`（plan 3.5A）；每次导入确认后重算。T-A16：`important` 只由 `kind` 决定，`quantity_mismatch`、`missing_in_broker`、`missing_in_ours` 为 `true`，其余为 `false` |
| GET | `/portfolio?account_id=` 🔒 | 持仓汇总（`account_id` 可选，不传时合并全部账户；v0.2.4 #14）：`{cash, total_assets, positions: [{security_code, name, security_type: security_type \| null, qty, sellable_qty, cost_price: string(decimal), cost_known: boolean, market_value: string(decimal) \| null, pnl: string(decimal) \| null, pnl_pct: string(decimal) \| null, weight_pct, estimated: boolean}], exposure: {sector: [{name, pct}]}, DataStatusBlock}`。v0.2.8：持仓可含 ETF，`sellable_qty` 一律按 T+1 计算【待研究员核对：T+0 的 ETF 品种，v0.2.8 未决 U1】。**无行情的持仓行（v0.2.9，U3 已定）**：`security_type` 为 `null` 表示不在证券主数据中（本版主要是按 `import_as_is` 导入的可转债）；这类行 `estimated=true`，`market_value`、`pnl`、`pnl_pct` 为 `null`（不是 0），`weight_pct` 按成本 `qty × cost_price` 估算，`total_assets` 与 `exposure` 同样计入成本估算值，顶层 `data_status` 为 `partial`；不跑策略、不出信号、不进入风控止损计算。有现价（来源见下文 ②）的行 `estimated=false`；在证券主数据中但缺现价的行同样 `estimated=true`（v0.2.9 #31：本句原写“其他行 `estimated=false`”，与 T-B46 裁定 ② 矛盾，以裁定 ② 为准）。**v0.2.9 内 T-B46 裁定**：① 字段名以本行为准（`security_type`，不是 `instrument_kind`；顶层没有 `estimated`）；② 现价来源依次为（只适用于 `security_type` 非 null、即在证券主数据中的行；v0.2.9 内 T-T25 裁定：`security_type=null` 的行即使最近一次持仓快照中有参考价也**不**采用，一律按成本估算，`estimated=true`、`market_value`/`pnl`/`pnl_pct` 为 null，因为无法对照主数据核实其价格口径与单位，如可转债每张面值 100 元）：本人当前有效许可下，已到终值时点、查询时已经可见的不复权日线收盘价（只读，不拉取）→ 最近一次持仓快照中的参考价 → 都没有时该行按成本估算，`estimated=true`，`market_value`、`pnl`、`pnl_pct` 为 null（与可转债行相同，问题 79）；③ `qty`、`sellable_qty`、`cost_price` 保持原格式。现金取截至查询时刻可核实的最近余额。任一所选账户缺余额，`cash`、`total_assets` 和各行 `weight_pct` 为 null，`gaps.cash` 说明原因。数量无法核对或无价且无成本时仍保留已知现金，总资产与占比为空。已核实为零的余额和资产显示 "0.00"，总资产不大于零不计算占比。合并账户沿用相同门槛，先按各户数量和本户参考价或成本估值，再合并同代码。本人合格市场收盘价可跨本人账户使用。同行只要有一户须估算即标 estimated，行市值及盈亏为空，但若各户均能计价，权重与总资产仍计入各自的估值；④ 行业数据未接入时 `exposure.sector=[]`、`gaps` 含 `{key:"exposure.sector", reason:"no_source"}`，这一项不单独把 `data_status` 降为 `partial`。**v0.2.9 #30**：行业数据已接入时，没有行业归属的持仓行（可转债等 `security_type=null` 的行，以及主数据中没有行业的证券）按成本估算值合并为一项 `{name:"未分类", pct}` 计入 `exposure.sector`，使各项合计等于全部持仓；`未分类` 不是行业，不参与 RC4 行业集中度判断（plan 第 9 节问题 85）。**v0.2.9 #31（T-B46-47 前端待定）**：① 顶层**没有** `estimated`，是否估算只看持仓行上的 `estimated`；② 任一行 `estimated=true`（不论 `security_type` 是否为 `null`）时顶层 `data_status` 为 `partial`；除 `exposure.sector` 外的任一缺口（含 `cash`）同样使其为 `partial`；没有这些缺口时按现价时点取 `fresh`/`stale`；③ 估算行在 `gaps` 中按原因各列一项（同一原因只列一项）：不在主数据中且代码属可转债段 `{key:"positions.convertible_bond", reason:"no_source"}`；其他不在主数据中的 `{key:"positions.unknown_security", reason:"no_source"}`；在主数据中但既无日线收盘价也无快照参考价 `{key:"positions.price", reason:"no_source"}`；④ 估算行不加原因字段：前端对 `security_type=null` 的行标“不在主数据·估算”，其余估算行只标“估算”，原因在页面说明中按 `gaps`/`security_type` 分开写（plan 第 9 节问题 87）。持仓行任一账户缺乏成本依据时，`cost_known=false`，`pnl`、`pnl_pct` 为空，缺口为 `positions.cost`。按 R6 ③ 保留非空 `cost_price="0.0000"` 作为占位，不能展示为成本或参与估值。有依据的现金和市值保留。确认成本为零时保留零价与 `cost_known=true`，盈亏率为空。旧响应缺少此标志时，零价不能证明真实零成本。 |

#### 资金流水导入（kind=cash_movements，G-DOC-1129a）

**后端待实现、未验证。** 通达信版西部证券现有成交、持仓样本无银证转账或资金变动行，持仓只有时点余额，本导入使用单独导出的文件。

- **解析器和列。** `tdx_cash_movements_v1` 用于通达信版西部证券资金流水或银证转账导出（格式、菜单名和实际编码【未验证】），`cash_movements_csv_v1` 为本节定义的标准 CSV（首行列名）。必需列为发生日期（`YYYYMMDD` 或 `YYYY-MM-DD`）、业务名称、发生金额，可选列为发生时间、资金余额、流水号、币种。编码沿用既有 GB18030/UTF-8-sig 识别。缺必需列报 `IMPORT_REQUIRED_COLUMN_MISSING`，仅支持人民币，其他币种行忽略并报 `IMPORT_UNSUPPORTED_CURRENCY`，无效金额或日期分别报 `IMPORT_INVALID_NUMBER` 或 `IMPORT_INVALID_DATE`。
- **业务映射。** 「银行转证券」「银证转入」→ `deposit`，「证券转银行」「银证转出」→ `withdraw`。以上映射全部【未验证】，实际写法待用户导出核对，未见写法不猜。其余业务名称（红利、利息、费用、转托管等）标 `skipped`，报 `IMPORT_UNKNOWN_BIZ_TYPE`，不写 `cash_movements`（本导入不写 `dividend`、`fee`、`adjust`）。带证券代码或数量的「转托管转入/转出」属证券转托管，由交割单的 `account_events.kind=transfer_in/transfer_out` 承载，本导入跳过且不计现金。金额取绝对值，方向仅由业务名称决定。资金余额仅供展示，不参与现金流计算或反推流水。
- **覆盖声明。** 覆盖区间只由 `POST /imports` 或 `PUT /imports/{id}/options` 的 `coverage_from`、`coverage_to` 声明或推断，确认不自动收缩或改写。两端均为北京时间自然日，含端点。同为合法日期且 `from ≤ to` 时为 `coverage_source="declared"`，允许同日；同为 `null` 时取文件内最早和最晚发生日期，`coverage_source="inferred"`；既无数据行又无声明区间时，确认返回 `422 IMPORT_NOTHING_TO_COMMIT`。只传一端或清空已有区间的一端（一个 `null`、一个有值）返回 `400 VALIDATION_ERROR`，不推断另一端。只给 from 时 `field: "coverage_to"`；只给 to 时 `field: "coverage_from"`；清空一端时 `field` 指向清空端。`from > to` 仍返回 `400 VALIDATION_ERROR`。声明区间外的行标 `error` 并报 `IMPORT_INVALID_DATE`，区间终点晚于北京时间导入当天报 `IMPORT_FUTURE_DATE`。列表与详情返回 `coverage: {from, to, source}`，其他 kind 为 `null`。
- **自然日覆盖与回滚。** 每个 `committed` 且 `reverted_at` 为空的资金流水批次独立保留自己的区间。某账户自然日已覆盖，当且仅当至少有一个此类批次的区间包含该日，空档日未覆盖。回滚按 `import_batch_id` 删除或作废本批流水，覆盖并集只移除本批独占的日期；仍被其他有效批次覆盖的日期继续覆盖。先写批次回滚后，后写有效批次的副本仍在，重叠日的同键流水仍按原值计入现金流。放弃批次不写入覆盖。系统无法证明用户导出的区间与声明一致；该文件通常无账户标识【未验证】，`IMPORT_ACCOUNT_MISMATCH` 不适用，预览须展示所选账户名。
- **现金流对接。** `cash_movements` 只供本节「pnl_day 公式」的 `cash_flow` 分项。取窗口内未回滚的已提交批次流水，先按 `dedup_key` 去重，再按公式求和得 `cash_flow`。窗口内每个自然日均须已覆盖，任一日未覆盖时 `pnl_day=null`，`reason=user_input_missing`。窗口全覆盖且无 `deposit`/`withdraw` 时 `cash_flow=0`。`GET /portfolio` 的 `cash` 仍来自成交剩余金额链/快照。
- **去重。** 有流水号时 `dedup_key` 取 `H(account_id | occurred_on | kind | serial_no)`，无流水号时取 `H(account_id | occurred_at | kind | amount | balance_after)`，同文件内完全相同的无流水号键追加序号 `#n`。流水按批次独立保存，唯一约束为 `UNIQUE(account_id, import_batch_id, dedup_key)`。跨批次命中同键标 `duplicate_in_db` 并报 warning `IMPORT_DUPLICATE_IN_DB`，确认时默认以原键写入本批副本，无需 `force_import`。同一账户重传同一文件报 `IMPORT_DUPLICATE_FILE`。无手工录入入口，不判定 `possible_duplicate_of_manual`。
- **预览与确认。** 资金流水行 `kind=cash_movement`，`normalized` 为 `{occurred_on, occurred_time: string|null, kind: "deposit"|"withdraw", amount, balance_after: string|null, biz_type_raw}`，金额沿用十进制字符串。`raw_masked` 不含任何账号。`mode=all` 与 `mode=valid_rows_only` 均只写可映射为 `deposit`/`withdraw` 的 `ok` 或 `warning` 行（含跨批同键副本），`skipped` 和 `error` 行均不写。
  - `mode=all` 有任一 `error` 行即返回 `422 IMPORT_ROW_ERRORS`，不提交、不写覆盖。
  - `mode=valid_rows_only` 遇覆盖区间内应映射为 `deposit`/`withdraw` 却不会写入的行（如金额或日期报错的银证行），返回 `422 IMPORT_ROW_ERRORS`，批次保持 `previewed`，不写流水、覆盖不生效。`IMPORT_UNKNOWN_BIZ_TYPE` 行及会写入本批副本的 `duplicate_in_db` 行不触发该条件。沿用确认错误信封，`error.details.error_rows` 带出这些行的 `row_no`，`error.details.findings` 带出对应的既有 `ImportFinding`（含 `row_no` 及 `IMPORT_INVALID_NUMBER`、`IMPORT_INVALID_DATE` 等既有码）。
  - 若只确认其余有效行，先用 `PUT /imports/{id}/options` 将声明区间收缩到不含这些未写入银证行的日期。越出新区间的行报 `IMPORT_INVALID_DATE`，不再阻断 `valid_rows_only`。被排除且无其他有效批次覆盖的日期仍未覆盖，窗口含这些日期时 `pnl_day=null`，`reason=user_input_missing`，不得按 0 计。
  - 推断区间确认须带 `acknowledge_coverage: true`，否则 `400 VALIDATION_ERROR`（`field: "acknowledge_coverage"`）。仅表头且声明有效区间时保留 warning `IMPORT_NO_DATA_ROWS`，允许确认，`written.cash_movements=0` 且覆盖生效。确认响应含 `written.cash_movements: int`，`reconciliation=null`。

**受影响入口与逐项验收（均为后端待实现、未验证，使用虚构夹具）**

| 入口 | 验收预期 |
|---|---|
| `POST /imports` | 按下方端点夹具验收单端拒绝、同日合法和两端 `null` 推断；缺省或空串按 `null`，`from > to` 返回 `400 VALIDATION_ERROR`。同一账户重传同一文件提示 `IMPORT_DUPLICATE_FILE`。解析时缺列、非人民币、无效金额或日期、越出声明区间、未来区间终点分别复用上述提示。 |
| `GET /imports` | 列表元素回显 `kind`，资金流水批次返回 `coverage` 的 `from`、`to` 及 `source`（`declared` / `inferred`），其他 kind 的 `coverage=null`。 |
| `GET /imports/{id}` | 详情回显 `kind`、所选 `parser_id`，并验证与列表一致的 `coverage` 及 `source`。 |
| `GET /imports/{id}/rows` | 资金流水行 `kind=cash_movement`、`normalized` 符合上述结构，`raw_masked` 无账号，预览页展示所选账户名。 |
| `PUT /imports/{id}/options` | 按端点夹具验收单端与清空一端拒绝、同日合法和两端 `null` 推断；按部分确认夹具收缩区间并重新解析。改解析器也重新解析，解析器与批次 kind 不符时返回 `400 VALIDATION_ERROR`。 |
| `POST /imports/{id}/confirm` | 按部分确认夹具验收原区间两种模式拒绝、收缩区间后 `valid_rows_only` 写入 1 行；按重叠回滚夹具验收跨批同键 warning 写入本批副本。推断覆盖须带 `acknowledge_coverage: true`，缺省或 `false` 返回 `400 VALIDATION_ERROR`（`field: "acknowledge_coverage"`）。仅表头加声明区间保留 warning，`written.cash_movements=0` 且覆盖生效，`reconciliation=null`。无数据行无声明返回 `422 IMPORT_NOTHING_TO_COMMIT`。重复确认幂等。 |
| `POST /imports/{id}/revert` | 按重叠回滚夹具依次回滚 A、B。各次只删除或作废本批流水，只移除本批独占的覆盖日期。 |
| `POST /imports/{id}/discard` | 放弃批次不写流水或覆盖。 |
| `GET /terminal` | 沿用默认底仓，按部分确认夹具断言未覆盖日使窗口盈亏为 `null` 并报 `user_input_missing`；按重叠回滚夹具断言覆盖变化和窗口 `cash_flow` 去重结果。另跑「`pnl_day` 共用验收夹具」的周末和节假日用例。 |
| `GET /today` | 沿用默认底仓，分别断言部分确认夹具的窗口盈亏 `null` 与 `user_input_missing`，以及重叠回滚夹具的覆盖变化和窗口 `cash_flow` 去重结果。另跑「`pnl_day` 共用验收夹具」的周末和节假日用例。 |
| `GET /portfolio` | 用同一账户的成交剩余金额链或快照对照导入前后，`cash` 不变。 |

- **虚构行夹具。** `2026-03-02` 银行转证券 100 → `deposit`，`2026-03-03` 证券转银行 100 → `withdraw`。红利入账 → `skipped` + `IMPORT_UNKNOWN_BIZ_TYPE`。带证券代码 `600000` 和数量 100 的转托管转入 → `skipped` + `IMPORT_UNKNOWN_BIZ_TYPE`，不写 `cash_movements`。
- **虚构端点夹具。** POST、PUT 各测只传 `coverage_from=2026-03-02` 或只传 `coverage_to=2026-03-04`，均返回 `400 VALIDATION_ERROR`，`field` 分别为 `coverage_to`、`coverage_from`。PUT 将已有区间的任一端清空时同样返回 `400 VALIDATION_ERROR`，`field` 指向清空端。两端同传 `2026-03-02` 为合法单日区间，两端同传 `null` 按文件日期推断。
- **虚构部分确认夹具。** 文件与原声明区间均为 `[2026-03-02, 2026-03-04]`。03-02 银行转证券 100 和 03-04 证券转银行 100 均为有效行；03-03 银行转证券的金额非法，标 `error`。直接 `valid_rows_only` 返回 `422 IMPORT_ROW_ERRORS`，带出 03-03 的 `row_no` 和 `findings`（`IMPORT_INVALID_NUMBER`），保持 `previewed`、无入库且覆盖不生效。原文件在 `mode=all` 下也返回 `422 IMPORT_ROW_ERRORS`。先 PUT 覆盖区间为 `[2026-03-02, 2026-03-02]`，03-03、03-04 越界报 `IMPORT_INVALID_DATE`；再 `valid_rows_only` 返回 `200`、`written.cash_movements=1`，仅 03-02 已覆盖。窗口含 03-03 或 03-04 时 `pnl_day=null`、`reason=user_input_missing`，不得记 0。
- **虚构重叠回滚夹具。** 批次 A 覆盖 `[2026-03-02, 2026-03-06]` 并写入 03-03 的 `deposit` 200。批次 B 覆盖 `[2026-03-03, 2026-03-06]`，同一条 03-03 流水预览为 `duplicate_in_db` 和 warning `IMPORT_DUPLICATE_IN_DB`，确认写入本批副本。两批均有效时，覆盖完整且含 03-03 的窗口 `cash_flow=200`。回滚 A 后，03-02 未覆盖，03-03 至 03-06 仍被 B 覆盖，覆盖完整且含 03-03 的窗口 `cash_flow` 仍为 200。再回滚 B 后，03-03 至 03-06 也失去覆盖。窗口含失去覆盖的日期时 `pnl_day=null`、`reason=user_input_missing`。
- **虚构空档夹具。** 用 `[2026-03-06, 2026-03-07]` 与 `[2026-03-09, 2026-03-10]` 验证空档 `2026-03-08` 未覆盖。虚构日历将 `2026-03-06` 与 `2026-03-10` 设为相邻交易日，`2026-03-09` 设为节假日，验证窗口须覆盖 `2026-03-07` 至 `2026-03-10` 每一天。

**T-A12 裁定（架构师 2026-11-07，T-B77 MVP 最小方案）**：
1. **多账户时默认用哪个账户**：`/terminal` 和 `/today` 用同一规则。
   - 传了 `account_id` 时：本人账户直接用；他人账户或不存在的账户返回 `404`。
   - 没传时：取本人未归档账户中 `created_at` 最早的一个，相同时按 `id` 升序，结果在响应的 `account_id` 字段里回显。
   - 没有账户时返回 `200`：`account_id=null`，持仓相关列表为空，不返回 `503`。
   - 本 MVP 不加“默认账户”字段，也不做跨账户合并；用户可设的默认账户，以及多账户合并，都列入 T-B79。
2. **受审交易日历**：唯一读取来源是表 `market.trading_calendar`，导入流水线已经在用这张表，求交易日和 `market_session` 的时钟也读它。
   - 数据靠种子文件写入：后端新增 `config/trading_calendar.json`，格式沿用 `financial_basis.TradingCalendar`，即 `{coverage_start, coverage_end, open_days[], source}`。
   - 种子文件登记进 `REFERENCE_FILES`，并提供一个幂等的种子命令，把覆盖范围内每一天按 `is_open` 写入表。
   - 内容由研究员按交易所官方发布的年度休市安排整理，写明来源公告的 URL 和发布日期，并逐日核对；A 股周末调休日不开市。只覆盖已经公布的年份，不外推。
   - 本 MVP 不调麦蕊 `/tcalendar`。以后接入时用来对账，结果不一致只告警，不覆盖种子数据。
   - 日期不在覆盖范围内时返回 `503 CALENDAR_NOT_COVERED{date, coverage_start, coverage_end}`，继续不猜工作日。

**T-A198 补齐**：§7.3 `/terminal` 与 `/today` 顶层 `account_id` 均为必填 `string(uuid) \| null`，回显 T-A12 选中的账户，无账户时为 null；与嵌套 `account` 对象是否有持仓数据独立。两个端点分别验收，见 §9.1。

**T-A16 裁定（架构师 2026-11-07，T-B77 收口）**：
1. `/today.focus`：从本人全部行中取，不受 `/terminal` 300 行截断影响；范围是持仓 ∪ 重点关注，持仓按 `weight_pct` 降序在前，重点关注按加入时间；最多 50 条，超出 `more=true`。
2. `/terminal`、`/today` 不再用 `503` 表示“未接线”：没有记录就是空集合；有建议、草案、原因、风控事件、提醒、计划时按本节既有定义聚合；非空对账按 §5.3 T-A16 计数。保留的 503 只有上一条的 `CALENDAR_NOT_COVERED`。
3. `reconciliation.diff_count`、`important_count`、`diff_types` 与 §5.3 同一口径。

#### 聚合状态受影响入口与逐项验收（G-DOC-1128c，L-042/043）

**聚合时间与会话响应头（来源 T-M1206-TZ-SCOPE）**

- 现行 `terminal()`、`today()` 使用 UTC aware 的 `now` 作为 `server_time`，经 `model_dump(mode="json")` 序列化为 `Z`。`GET /terminal` 的 `200` 和 `304` 均带 `X-Terminal-Session-Checked-At`，直接取上述 JSON 字符串，现行为 `Z`。同一响应的 `X-Terminal-Session-Until` 取下一次北京会话检查边界，经 `isoformat()` 后现行已是 `+08:00`。`GET /today` 调用 `response()` 时未传 `terminal_session_until`，现行两种状态均不带这两个头。
- 现行 `api/v1/aggregates.py` 的 `response()` 将 `server_time` 排除在稳定哈希之外。检查头也不计入哈希。其余序列化正文内容计入哈希，终端还将会话截止时点以 `terminal_session_until` 计入。
- **目标口径（TZ-08 落地后生效）**。两路的 `server_time` 和终端的 `X-Terminal-Session-Checked-At` 按 §1 输出 `+08:00`，保留已有小数秒。嵌套的公开时点也按 §1 投影。终端 `rows[].data_as_of`、今日 `focus.items[].data_as_of` 等计入稳定哈希的值随迁移改变时，两路各按 §1 验收旧 ETag 首次返回 `200` 并换签、新 ETag 匹配且稳定内容未变时返回 `304`。仅时钟或检查头的格式变化不单独触发换签，旧标签仍可匹配并直接返回 `304`。

**C5 上卷规则**（`/terminal`、`/today` 共用聚合逻辑，沿用 v0.2.9 #31/R6 与 U3）

1. **账户块**按选中账户全量持仓计算，`scope` 只筛展示行。有可计算账户时，估算行、实质账户缺口或应算 `pnl_day` 缺当日价、上日基准或必要资金流，均判 `partial`。输入齐全则按时效判 `stale` 或 `fresh`。应有账户但整块无可用输入时判 `unavailable`。账户缺口按原因去重并汇入顶层 `gaps`。确无账户、资产为零使仓位比例不适用、仅缺行业暴露，均不单独降级。
2. **顶层**先按可转债 U3 与 T-A193 的「无合格行情」例外判 `partial`。其余根据账户块和实际返回行按顺序判定。应有输入全不可用为 `unavailable`，仍有可用输入但有必需缺口（含应算而缺的 `pnl_day`、估算行或非行业缺口）为 `partial`，完整但有过期输入为 `stale`，完整及时或业务上确为空列表为 `fresh`。未启用的可选市场指标可留说明性缺口，不单独降级。两入口均不得固定返回 `partial`。
3. **日盈亏**按下文「pnl_day 公式」计算。缺输入时返回 `null` 并记 `account.pnl_day` 缺口，输入补齐后移除该缺口。

**终端账户资金时点**。按券商快照有效时点和未作废成交时点选最新凭据，录入顺序仅用于同一快照时点的修订。最新成交缺末余额、时序不明或后有未核对资金流水时，现金相关的总资产、仓位和日盈亏为 null，响应列明缺因。独立可核的数量、行情和可用资金分别保留。券商可用金额和现金余额分开读取；已有独立可用字段但已过时则仅该字段留空。账户没有独立可用记录时允许按可核的快照余额或成交末余额参考展示。可用额的来源由 `cash_available_basis` 表示，取 `broker_available`、`snapshot_balance`、`trade_balance` 或 `null`。

**pnl_day 公式（G-DATA-C 待裁④）**

- **定义**。`pnl_day = total_assets_now − total_assets_base − net_external_flow`，其中 `net_external_flow = cash_flow + security_transfer_value`。按账户计算，单位元，返回两位小数字符串（同 §7.2 `/portfolio` 金额口径）。公式在现有契约、plan 和代码中均无现成表述，由本条首次定义【未验证】，须由后端夹具证实（输入依据为 §5.4「缺上日估值/当日资金流等计算基准」和 §7.11.1「缺上一交易日持仓快照或任一持仓缺昨收时为 null」）。
- **`total_assets_now`** 与 `/portfolio.total_assets` 同口径，为现金 + Σ 持仓市值。「当日价」指用于计算 `total_assets_now` 且价格时点的北京日期等于本次响应 `trade_date` 的价格。行情用 `TerminalQuote.t` 或 `/quotes` 的 `t`（§1.1、§5.1、§7.3）。若用持仓快照参考价，取该快照 `as_of`。若用日线收盘价，取该行 `trade_date`，收盘时点为当日北京时间 15:00。任一持仓缺当日价（含仅有昨收、更早收盘或成本估算），`pnl_day` 为 `null` 并记 `account.pnl_day`（C5）。当日价（含新鲜实时价或当日收盘）和其余输入齐全时，按该价计算，盘中同样适用。`/terminal`、`/today` 只读缓存、不入队（T-A193）。`/portfolio` 按 #31/R6 取价，较早收盘仍可用于持仓估值。
- **`total_assets_base`** 的基准日为 `trade_date` 的严格上一交易日（`market.trading_calendar`，日历口径见 `portfolio.latest_close_at`、严格前一交易日见 `portfolio.previous_open_day`）。基准值为基准日末现金 + Σ(基准日末持仓数量 × 基准日不复权收盘)。取本人账户基准日（北京日期）有效 `broker_position_snapshots` 中 `as_of` 最晚且能覆盖基准日最后成交的快照，同一时点取 `version_no` 最大的一版，以 `cash_balance` 和该快照持仓明细的 `quantity` 为准（`importing.pipeline.live_snapshots`、`portfolio._account`）。收盘只取 `market.daily_bars` 中本人证书可见、`adj_type=none` 的该基准日终值（证书隔离见 §1.1。取数沿用 `portfolio.latest_daily_close`，日期严格早于 `trade_date` 且限定基准日，此变体为新函数，后端待实现）。`fetched_at` 须 ≥ 该行交易日北京时间 17:10（终值，判定见 `app.marketdata.daily_finality`，与 `daily_snapshot.FINAL_AFTER` 同一常量；该模块待 BE-FIN-0 实现，实现前以 `daily_snapshot.FINAL_AFTER` 为准）且 ≤ 查询时点；15:00–17:10 间采得的非终值行不得充当基准日收盘，缺终值时按缺口处理（`pnl_day=null`），不回落到更早交易日（G-ARCH-1710-READERS 裁定）。旧盘中行同样不得充当收盘（[威胁模型](threat-model.md)对 `marketdata.quotes_read._daily_closes` 的时点比较）。无快照、快照缺现金、任一持仓缺数量或缺基准日收盘时，`pnl_day` **整体为 `null`** 并记 `account.pnl_day`（§7.11.1「任一持仓缺昨收」）。现有 `domain.portfolio.replay` 重放持仓，是否有可同时还原基准日末现金与持仓的台账回放函数【未验证】，本轮不启用回放。

  `account.pnl_day` 缺口的 `reason` 仅规定以下情形。证书不可用导致无法取当日价或基准日收盘，填 `data_licence_unavailable`（§1.1、T-A193、T-A173）。未录入基准日快照或现金，填 `user_input_missing`（§7.3 `/today` 的 `data_gaps`「未录入现金、未导入交割单」）。证书可用但缺当日价或基准日收盘，填 `no_source`（`aggregates/pnl_day.py` 的 `_gap` 默认值；不随 `/quotes` 项级缺口改为 `not_yet_published`）。
- **盘中成交**已反映在 `total_assets_now` 的现金和持仓中，基准只含基准日末状态。买卖本身不单独加减；卖出价与现价或昨收的差，以及已扣入现金的当日手续费、印花税，均计入账户盈亏。现金与持仓必须取同一最新成交时点，现金缺失时为 `null`（来源 `importing.pipeline.last_cash_balance`、`holdings`，时点一致性待后端夹具验证）。
- **取数窗口**为基准日之后至 `trade_date`（含）的各自然日，即北京日期区间 `(基准日, trade_date]`，含周末和节假日。
- **`net_external_flow`** 为本人选中账户取数窗口内的净转入【未验证】。`dividend`、`interest`、`fee`、`ipo_allot`、`other` 仍计入账户损益，不纳入净转入。`bonus_share` 和 `rights` 不纳入净转入，任一事件的 `occurred_on` 落在取数窗口内（含非交易日）时，持仓数量与基准日不复权收盘不可比，`pnl_day` 整体为 `null` 并记 `account.pnl_day`。除权除息日因不复权昨收可能偏差【已知局限，未验证】。
  - **`security_transfer_value`**【未验证】。与 `cash_flow` 同一窗口，按 `account_events.occurred_on` 取 `transfer_in`、`transfer_out`，废止 `occurred_on == trade_date` 的旧条件。窗口内的转托管（含周末和节假日）计入本次 `trade_date`，不得顺延或丢弃。窗口外（基准日当天及更早、或晚于 `trade_date`）的转托管不计入本次。忽略 `amount`，即使为 0。主线 `importing.preview.EVENT_WORDS` 将转托管转入、转出分别映射到这两个 kind，`domain.portfolio.QTY_IN_EVENTS`、`QTY_OUT_EVENTS` 据此增减股数。逐笔以数量 × 该证券按 `total_assets_base` 同一口径取得的基准日不复权收盘计价并求和。不得改用事件日或 `trade_date` 收盘，非交易日无收盘，周末和节假日转托管也按基准日不复权收盘计价。沿用上文本人证书隔离，要求 `fetched_at` ≥ 该行交易日北京时间 17:10（终值，同 `total_assets_base`）且 ≤ 查询时点。缺数量或缺合格基准收盘时，`pnl_day` 整体为 `null` 并记 `account.pnl_day`。缺收盘沿用 `no_source`，证书不可用导致无法取收盘时用 `data_licence_unavailable`。计价所用数量取绝对值且正负只由 `kind` 决定（转入为正、转出为负），窗口内转托管记录缺 `security_code` 或数量时则将 `pnl_day` 整体置为 `null`，并记 `account.pnl_day` 的 `reason=user_input_missing`（§C5r）。
  - **`cash_flow`** 含银证现金，取本人选中账户的 `cash_movements`（plan §3.3 / §C5r，字段为 `account_id`、`kind`、`amount`、`occurred_at`、`note`）。取 `occurred_at` 的北京日期落在取数窗口内且 `kind` 为 `deposit` 或 `withdraw` 的记录，`cash_flow = Σ deposit.amount − Σ withdraw.amount`。`dividend`、`fee`、`adjust` 不纳入本分项，也不取 `account_events.transfer_in/out` 的 `amount`。
  - **现金流水覆盖**要求取数窗口内每个自然日均已覆盖，按本节「资金流水导入」判定，取该账户已 `committed` 且未回滚的 `cash_movements` 批次覆盖区间的并集。已覆盖的日期允许无流水行，无行本身不能判定为无覆盖。窗口全覆盖且窗口内无 `deposit` 或 `withdraw` 时，`cash_flow=0`。窗口内任一日未覆盖时，`pnl_day` 整体为 `null`，`account.pnl_day` 的 `reason=user_input_missing`（沿用「未录入现金」，与 §C5r 一致）。
- **返回口径**。零盈亏返回 `"0.00"`。非交易日取最近交易日为 `trade_date`，并计算该日相对其上一交易日的盈亏（`aggregates.calendar`、本条公式）。`scope` 只筛展示行，账户级结果一致（C5）。

**逐入口验收**

1. **`GET /terminal`（后端待实现、未验证）**。覆盖 `scope=all`、`watchlist`、`holdings` 和 `account_id`。
   - 断言响应顶层 `stale_threshold_s` 为必填非 `null` 的整数秒（≥1），等于 settings 生效值，配置为 `null` 时等于 `2 × quote_interval_s`。
   - 用虚构夹具分别断言账户、返回行、顶层状态和顶层 `gaps`。数据齐全为 `fresh`，仅过期为 `stale`，缺上日基准为 `partial` 且有 `account.pnl_day` 缺口，仅缺行业不降级，可转债无行情按 U3 为 `partial`，证书不可用时汇入 `data_licence_unavailable`，确无账户且业务上无行时顶层为 `fresh`、`account=null`、`rows=[]`。应有输入全不可用且无例外时为 `unavailable`。
   - 断言 `watchlist` 视图中账户仍按选中账户的全量持仓计算，输入补齐后移除 `account.pnl_day` 缺口。逐项跑下列 `pnl_day` 共用夹具（后端待实现、未验证）。
2. **`GET /today`（后端待实现、未验证）**。同样断言顶层 `stale_threshold_s` 等于 settings 生效值（配置为 `null` 时等于 `2 × quote_interval_s`），并断言同一聚合逻辑按账户块与实际返回的 `focus.items[]` 上卷顶层状态。
   - 逐项跑下列 `pnl_day` 共用夹具（后端待实现、未验证），与 `GET /terminal` 分别断言。
3. **SSE `heartbeat` / `quote`（后端待实现、未验证）**。断言 `heartbeat` 载荷仍为 `{at}`，`quote` 载荷仍符合 §8 的既有结构，两者均无 `stale_threshold_s`。
4. **`GET /quotes`（后端待实现、未验证）**。断言响应中不出现 `stale_threshold_s`。
5. **`GET /portfolio`（后端待实现、未验证）**。按 #31/R6 断言取价顺序仍为合格日线收盘价、持仓快照参考价、成本估算，并回归既有状态降级顺序。
6. 复盘/评估口径不在本节维护，见 §7.8.4「不可见成交剔除与 `excluded_trade_ids`」。

**`pnl_day` 共用验收夹具（后端待实现、未验证，均为虚构）**。`GET /terminal`、`GET /today` 分别断言。默认基准日末现金 1000 元、持仓 100 股、收盘 10 元，基准总资产 2000 元。各例独立，缺口断言均针对顶层 `gaps` 中的 `account.pnl_day`。默认取数窗口内每个自然日均已覆盖且窗口内无 `deposit`/`withdraw`。首组用例的基准日与 `trade_date` 在日历上相邻，取数窗口仅含 `trade_date` 当天。

- 基准收盘 `fetched_at` 恰为基准日 `17:10:00 +08:00`，查询时可见且其余输入齐 → 可算。仅有 `17:09:59 +08:00` 或更早（含 15:00–17:10 间的非终值行）的基准日行，或唯一基准日收盘行的 `fetched_at` 晚于查询时点 → `null`，缺口为 `no_source`，不回落到更早交易日。
- 当日价缺失，仅有价格时点北京日期早于 `trade_date` 的昨收 → `null`，缺口为 `no_source`，账户 `partial`，两入口只读缓存、不入队。已有当日价、其余输入齐全，且价格按 `stale_threshold_s` 或等价时效判定已过期 → `pnl_day` 可算，账户 `stale`。
- 窗口全覆盖且窗口内无 `deposit` 或 `withdraw` 行，仅价格变动，底仓同默认，价格 11 元且时点北京日期等于 `trade_date`（分别覆盖新鲜实时价和当日收盘），其余输入齐 → `cash_flow=0`，`pnl_day="100.00"`。盘中以 10 元买 40 股，现金 600 元，当日价 11 元 → `"140.00"`。盘中以 12 元卖 40 股，含手续费和印花税共 6 元，现金 1474 元，当日价 11 元 → `"134.00"`。
- 当日价 11 元、现金仍为 1000 元。`amount=0` 的 `transfer_in` 转入 40 股，现持 140 股 → `security_transfer_value = 40 × 10 = 400`，`pnl_day="140.00"`。`amount=0` 的 `transfer_out` 转出 40 股，现持 60 股 → `security_transfer_value = −400`，`pnl_day="60.00"`。
- 转托管转入或转出时，证书可用但该证券缺基准日收盘（仅有 `fetched_at` 早于该日北京时间 17:10 的非终值行，或无该日行）→ 整体 `null`，缺口为 `no_source`。
- 窗口未覆盖，即使其余价格及基准齐全 → `pnl_day=null`，缺口为 `user_input_missing`。
- 窗口全覆盖，底仓同默认、当日价 11 元。分别取窗口内 `deposit` 200 元（现金 1200 元）或 `withdraw` 200 元（现金 800 元），两例均为 `pnl_day="100.00"`。
- 证书不可用导致无法取当日价或基准日收盘 → `null`，缺口为 `data_licence_unavailable`。缺基准日快照或现金 → `null`，缺口为 `user_input_missing`。两只持仓中一只缺基准日收盘，即使更早有收盘价 → 整体 `null`，缺口为 `no_source`。取数窗口内分别有 `bonus_share` 或 `rights` → `pnl_day=null` 并记 `account.pnl_day` 缺口。
- 现金、持仓和价格均不变 → `"0.00"`。周六查询，若周五和周四均开市、周四为基准、周五价 11 元 → `trade_date` 为周五，窗口仅含周五，`pnl_day="100.00"`。

**周末和节假日用例**沿用默认底仓。虚构日历中，基准日 `2026-03-06` 与 `trade_date=2026-03-10` 为相邻交易日，`2026-03-07`、`2026-03-08` 为周末，`2026-03-09` 为节假日。取数窗口为 `2026-03-07` 至 `2026-03-10`。

- 窗口全覆盖，`2026-03-07` 有 `deposit` 200 元，现金现为 1200 元，当日价 11 元，无买卖或转托管 → `cash_flow=200`，`pnl_day="100.00"`。
- 窗口全覆盖，`2026-03-08` 有 `amount=0` 的 `transfer_in` 转入 `600000` 40 股，现持 140 股、现金 1000 元，当日收盘价 11 元，窗口内无银证流水 → `security_transfer_value=40 × 10 = 400`，`pnl_day="140.00"`。若按 `occurred_on == trade_date` 漏扣转托管，按现持 140 股计算会得到 `"540.00"`。若按当日收盘 11 元给同一笔转托管计价，会扣 440 元并得到 `"100.00"`，夹具须排除 `"100.00"` 和 `"160.00"`。
- 分别在基准日 `2026-03-06` 或窗口后 `2026-03-11` 放一笔 `transfer_in`。沿用默认底仓，现持 100 股、现金 1000 元，当日价 11 元且无其他流水 → 本次 `security_transfer_value=0`，`pnl_day="100.00"`。
- 窗口内节假日 `2026-03-09` 有 `bonus_share`，其余输入齐全 → 即使 `occurred_on` 与 `trade_date` 不同，`pnl_day=null` 并记 `account.pnl_day` 缺口。
- 仅 `2026-03-10` 已覆盖，`2026-03-07` 至 `2026-03-09` 未覆盖，即使窗口内无流水且价格与基准齐全 → `pnl_day=null`，缺口为 `user_input_missing`。
- 窗口全覆盖且无流水，当日价 11 元 → `cash_flow=0`，`pnl_day="100.00"`。

### 7.3 自选、行情与证券
| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST/PATCH/DELETE | `/watchlist` 🔒 · `/watchlist/{security_code}` 🔒 | GET（不分页）→ `{items: WatchlistItem[], caps: {watchlist: int, focus: int}}`；POST `{security_code, group: string \| null, note: string \| null}` → `201 WatchlistItem`；PATCH `{group?, note?}`。超出上限返回 `403 ENTITLEMENT_LIMIT_REACHED{key:"watchlist.per_user_cap"}`（上限数值 **待 T003 验证**） |
| PUT | `/watchlist/{security_code}/focus` 🔒 | 设为重点关注 `{focus: boolean}` |
| GET | `/securities/search` 🔒 | v0.2.7。`?q=`（必填，归一化后长度 1–20）`&types=`（逗号分隔 `security_type`，默认 `stock,cdr,etf`；v0.2.8 加 `etf`）`&include_delisted=false&limit=`（默认 20，最大 50），**不分页** → `{items: SecurityHit[], master_as_of: string(date)}`。**归一化**：NFKC、去空白、字母转大写；`600000.SH`、`SH600000`、`sh600000`、`600000` 都按代码处理。**匹配范围**：6 位代码、简称、拼音首字母（例如 `PFYH`）、曾用名、北交所旧代码（经 `security_code_history` 解析到新代码，`match_kind=former_code`）、模糊匹配（`pg_trgm` 相似度 ≥ `search.similarity_threshold`，默认 0.3；查询中至少有 2 个汉字才启用）。**排序**：先按 `security_match_kind` 层级（`code_exact` > `name_exact` > `initials_exact` > `code_prefix` > `name_prefix` > `initials_prefix` > `name_contains` > `former_name` = `former_code` > `fuzzy`）；同层依次比较：`listing_status`（`listed` 优先，其次 `delisting_period`，其余靠后）→ `type`（`stock` > `cdr` > `etf` > `index`；v0.2.8）→ 命中位置（越靠前越优先）→ 简称长度（短的优先）→ trgm 相似度（降序）→ `security_code`（升序）。同一证券只出现一次，取最高层的命中。**拼音首字母**：用 pypinyin 生成，多音字的组合最多 16 个（`search.initials_max_variants`）；另外生成去掉 `ST`/`*ST` 前缀的版本；巨潮提供的拼音只用于交叉校验。`include_delisted=false` 时排除 `delisted`，`missing_from_list` 仍返回。默认不含指数（v0.2.7 未决 Q6）；默认含 ETF（v0.2.8），只要股票时传 `types=stock,cdr`；可转债不收录，搜不到。**v0.2.9 内，T-A04 补充**：① 检索走 `market.security_search_terms`（plan 4.6.3），词条分 5 类：当前简称、当前简称的拼音首字母、曾用名、曾用名的拼音首字母、北交所旧代码；6 位代码直接按 `securities.code` 匹配；曾用名首字母命中归入 `former_name`（与曾用名同层），`matched_text` 为曾用名原文；首字母词条只含大写字母与数字（`*` 等符号去掉），简称中原有的字母、数字原样保留；② 只返回主数据中的证券：麦蕊有、交易所没有的代码（`vendor_unknown`）进隔离区，搜不到（plan 第 9 节问题 91）；`missing_from_list` 照常返回；③ `master_as_of` = 三家交易所列表最近一次成功合并的快照日期中最早的一个（某所整份拒收时沿用前一日，日期不前进）；④ `type`、`listing_status`、`risk_flag`、`match_kind` 的取值以 `/meta/enums` 的 `security_type`、`listing_status`、`security_risk_flag`、`security_match_kind` 为准（§3），本接口不另设取值；前端显示名由前端维护；⑤ 最多返回 `limit` 条（默认 20，最大 50，plan 6.1 `search.limit_default`/`limit_max`）；⑥ 错误码：`400 VALIDATION_ERROR`（`fields[].field` 为 `q`、`types`、`limit`、`include_delisted`；`types` 含未知值也属此类）、`401 AUTH_REQUIRED`、`403 ACCOUNT_NOT_APPROVED`、`429 RATE_LIMITED`（全站限速，及本接口单独限额，#41）；查询串过长由网关返回 `414 URI_TOO_LONG`；本接口不返回 `503`（部署时先完成首次主数据导入，plan 4.6.6）；首导未完成（任一交易所从未有成功合并快照）→ `500 INTERNAL_ERROR{issue:"security_master_bootstrap_required"}`，某所曾成功而当日整份拒收 → 按上文 ③ 沿用旧日、`200` 正常返回（v0.2.9 内，T-B94 裁定，docs/reviews/T-B94-master-as-of-ruling.md）。缓存：`Cache-Control: private, no-store`（v0.2.9 #41，原为 `private, max-age=60`）；网关对本接口单独限流（每客户端 5 r/s、burst 20，超限 `429 RATE_LIMITED`，#41）。q 为空或归一化后超长、`limit` 越界 → `400 VALIDATION_ERROR`。只查证券公开主数据，不触发麦蕊拉取，也不受证书影响（`quote_missing` 除外） |
| GET | `/securities?q=` 🔒 | 证券搜索（不分页，最多 20 条）：`[{security_code, name}]`。**v0.2.7 起为 `/securities/search` 的别名**，`types` 和 `limit` 取默认值，返回结构保持不变；新代码请改用 `/securities/search` |
| GET | `/securities/{code}` 🔒 | v0.2.7。`SecurityProfile`（§5.1），弱 ETag。不存在 → `404 NOT_FOUND`；北交所旧代码 → `404 NOT_FOUND{superseded_by}`。公开主数据每日 18:00 更新、次日 07:30 补拉（北京时间，周一至周五；T007 §6；v0.2.9 内 T-A04：来源为交易所公开列表，plan 4.6.5）；行业、概念、股本按本人证书每日盘后更新；`suspended` 每个交易日 09:15 前按本人证书刷新【待 T003 补测：停牌标记的来源端点】。首导未完成时与 `/securities/search` ⑥ 及 T-B94 同口径：`500 INTERNAL_ERROR{issue:"security_master_bootstrap_required"}`，不返回 `503`，不伪造 `master_as_of`。本接口触发见 `master.profile.profile`：`listing_status` 为空，或行上 `master_as_of` 为空且三所成功快照日（`master.search._MASTER_DATE`）不足 3 个。前端 `errorPolicy.isBootstrapRequired` 命中后，`components/common` 提示「证券主数据尚未完成首次导入，暂时查不到证券资料；请联系管理员完成主数据导入后再试」。属部署前置违规，测试不要求复现未部署态（`docs/reviews/T-B94-master-as-of-ruling.md`） |
| GET | `/securities/{code}/financials` 🔒 | v0.2.7。`?report_period=`（可多值，默认全部）`&limit=`（默认 8，最大 40）`&as_of=`（日期，可选：只返回 `available_from ≤ as_of` 的报告期，时点视图）→ `{security_code, name, items: FinancialPeriod[]（period_end 降序）, sources: ProviderRef[], data_status, data_as_of, gaps}`，**不分页**。同一报告期有更正时只返回最新一版，`is_restated=true`。指数或无财务数据的证券：`200`，`items: []`，`data_status:"unavailable"`，`gaps:[{key:"financials", reason:"no_source"}]`。ETF（v0.2.8）：同样 `200`、`items: []`、`data_status:"unavailable"`，但 `gaps:[{key:"financials", reason:"not_applicable"}]`；指数保持 `no_source`。更新：每日盘后按本人证书增量拉取【待 T003 补测：财报端点与 `announce_date` 字段是否可得】 |
| GET | `/securities/{code}/fund-flows` 🔒 | v0.2.7。`?days=`（默认 60，最大 250）或 `?from=&to=`（日期，区间不超过 250 个交易日；两种方式同时给出 → `400 VALIDATION_ERROR`）→ `{security_code, name, items: FundFlowDay[]（trade_date 升序）, sources, data_status, data_as_of, gaps}`，不分页。停牌日不出行。当日数据在盘后更新（15:40 后）【待 T003 补测：更新时刻】，入库前不出当日行；更新后还会再次校准的日期 `is_final=false`。**PIT 可用时点（T-R106 裁定，2026-11-21）**：回测、复盘、信号生成使用 d 日资金流时，最早可用时点取「d 的下一交易日 09:30（Asia/Shanghai）」与该行实际 `fetched_at` 中较晚者，不得在 d 日盘中或收盘时使用；15:40 仅为展示入库暂定时点（未验证），首次可见与修订关系确认前不改此口径。指数 → `200` 空 `items` + `no_source` gap；ETF（v0.2.8）→ `200`、空 `items`、`data_status:"unavailable"`、`gaps:[{key:"fund_flows", reason:"not_applicable"}]` |
| GET | `/securities/{code}/factors` 🔒 | v0.2.7。`?trade_date=`（可选，默认最新）`&category=`（可多值）→ `{security_code, name, trade_date: string(date) \| null, factor_set_version: string \| null, counts: {total: int, by_category: object<factor_category, int>}, items: FactorValue[], sources, data_status, data_as_of, gaps}`，不分页。**T-A158 空态口径（与 O-CI1-PROFILE-CONTRACT 合并）**：请求带合法 `trade_date` 时原样返回；未指定且无可用批次时为 `null`，不造「最新日」。无真实可核实因子集时版本为 `null`，已知真实因子集即使筛选后空集仍保留真实版本，详见下方因子集版本规则。空态 `counts={total:0,by_category:{}}`；ETF 用 `not_applicable`、无来源用 `no_source`、本人证书不可用用 `data_licence_unavailable`，不互相覆盖。未知 `category` → `400 VALIDATION_ERROR`（`FactorCategory` 待 T003，当前空枚举维持）；合成版本/分类只供 fixture，不进生产响应。因子数量为 85 个（77 个日频 + 8 个日内）【待 T003 补测：最终数量与单位】。北向资金类因子取不到时 `value` 为 `null`，并带 `gaps[{key:"factor.<id>", reason:"no_source"}]`。**不提供行业内分位**（v0.2.7 未决 Q4）。每日盘后按本人证书更新。ETF（v0.2.8）→ `200`，`items: []`，`counts.total: 0`，`data_status:"unavailable"`，`gaps:[{key:"factors", reason:"not_applicable"}]` |
| GET | `/securities/{code}/announcements` 🔒 | v0.2.7。§1.2 游标分页（默认 `published_at desc, id desc`）；`?from=&to=&category=` → `Paged<Announcement> & {disclaimer: string, sources, data_status, data_as_of, gaps}`。`disclaimer` 为固定文案：“公告内容以交易所及上市公司披露原文为准，本系统仅提供标题与原文链接。” 每日盘后按本人证书更新，盘中不刷新【待 T003 补测】。ETF（v0.2.8）：本版不收录基金公告 → `items: []`，`data_status:"unavailable"`，`gaps:[{key:"announcements", reason:"not_applicable"}]` |
| GET | `/market/sector-flows` 🔒 | v0.2.7。`?kind=industry\|concept`（必填）`&sort=`（`sector_sort`，默认 `main_net_desc`）`&limit=`（默认 20，最大 100），不分页 → `{kind, taxonomy: industry_taxonomy \| null（concept 时为 null）, trade_date, items: SectorFlow[], sources, data_status, data_as_of, gaps}`。**盘后数据**：每个交易日 15:40 后按本人证书更新一次，盘中返回上一交易日的数据；不提供盘中实时数据，前端不必轮询（响应带弱 ETag）。**`data_as_of` 可空（A-12）**：本人证书从未取到资金流时 `data_status=unavailable`、`data_as_of=null` |
| GET | `/quotes?codes=600000.SH,000001.SZ` 🔒 | 只读缓存，**从不触发上游调用**（含异步入队；T-A193 例外见 §1.1「缓存未命中」；L-046 已随 #850 落地：本人证书可用时，已确认停牌为 `suspended`，其余缺合格缓存为 `not_yet_published`；证书不可用（含 `not_set`）为 `data_licence_unavailable`（`read_quotes`，`test_rt03_quotes_empty_cache_uses_not_yet_published_gap`）；`/terminal`、`/today` 两入口断言仍未验证）：`{items: [{security_code, name, price, change_pct, volume, amount, t, closing_snapshot_at?: string(datetime), DataStatusBlock}]}`；`codes` 最多 200 个；ETF 与股票同口径（v0.2.8；价格保留 3 位小数）【待 T003 补测：麦蕊 ETF 实时行情是否可用】。`data_status` 时段口径由 `marketdata.quotes_read._reference_time` 判定（北京时间；#390）：`[09:30,11:30)`、`[13:00,15:00)` 为盘中，超过 `stale_threshold_s` 才 `stale`；午休参照当日 11:30；收盘后（含 15:00 整点）参照当日 15:00；盘前与闭市日参照上一开市日 15:00 收盘。依据 §1.1（`stale`=超过刷新间隔×2 未更新；非交易时段无应发布的盘中刷新）、§7.9 `GET /admin/ingest/status` 的 freshness（`quotes` 盘中超过 `stale_threshold_s` 才 `stale`；非交易时段按上一交易时段收盘判断）及 plan 0A.3（午间休市与收盘后不刷新，15:00 后取收盘快照定版）。交易日历缺失、`is_open` 非布尔或找不到上一开市日时，参考时刻为空，收盘回落不判 `fresh`，实时项按 `now` 计龄（保守处理）。开盘集合竞价 09:15–09:25 按盘前、收盘集合竞价（至 15:00）算盘中，此不对称未验证 |
| GET | `/securities/{code}/bars` 🔒 | 参数 `freq: bar_freq`（必填）、`adjust: bar_adjust`（日/周默认 `qfq`，`1m` 只能 `none`）、`from`/`to`（`string(date)`）或 `before` + `limit`（向前翻页，`limit` 默认 500、最大 2,000）。响应 `{security_code, name, freq, adjust, pre_close: string(decimal) \| null（1m 时为所请求首个交易日的前收，作分时基准）, items: Bar[]（按 t 升序）, next_before: string \| null, DataStatusBlock}`。缓存里没有时**不入队、不返回 `pending`**，按 §1.1「缓存未命中」T-A194 例外处理（原「pending 并加入回补队列」作废）。v0.2.7：增加 `freq=w` 的口径（§6.2）；`Bar` 加 `is_final`；响应顶层加 `adjust_as_of: string(date) \| null`（前复权的基准日；`adjust=none` 时为 `null`），客户端发现 `adjust_as_of` 变化时，必须丢弃已缓存的同证券、同复权方式的 bar 并重新加载。ETF（v0.2.8）照常提供，价格保留 3 位小数；ETF 的复权口径【待 T003 补测】。`freq=1m` 的默认窗口、分页、前收、新鲜度与空态见下文「`freq=1m` 读取口径（G-FE-MIN1-READ）」 |
| GET | `/market/local-daily-reference` 🔒 | 本机公共日线参考，必填单只沪深京股票 `code` 和交易日 `day=YYYY-MM-DD`，返回 `{code,trade_date,reference}`。沪深仍只取无许可归属的 `tdx_local/none` 行；北交所取当前登录用户正式 `active_licence_id` 下的 `mairui/none` 价格证据行，量/额可为 `null`。四价为精确十进制字符串，`first_registered_at` 为本行首次登记时点。许可不可用、异许可/异归属或正式来源不匹配时 `reference=null`；只供事后回顾，不参与本人估值。 |
| GET | `/market/overview` 🔒 | 市场概览只读缓存，响应的基础结构为 `{basis: MarketBasis \| null, trade_date: string(date), session: market_session, indices: MarketIndexQuote[], breadth: Breadth \| null, regime: market_regime \| null, regime_position_range: RegimePositionRange \| null, turnover_total: string(decimal) \| null, DataStatusBlock}`（完整形状见 §5.1 `MarketOverview`）。**v0.2.11**：响应增 `basis: MarketBasis \| null`。#841 起 `breadth` 增 `missing_change`（§5.1 `Breadth`），响应可另含 `intraday_observation`（可选键，形状见 §5.1 `IntradayObservation`，同日无可见全市场观察时省略，不在上列花括号内）。`indices` 清单由后端配置，不在契约中写死。顶层 `data_as_of` 取主行情行与指数行的最早非空行情时点，二者均无时为 `null`。`intraday_observation.data_as_of` 为独立字段，不并入顶层。该口径与全站 A-12「实际参与响应的最早时点」存在差异，待对齐，修法未验证。GET 不入队、不外呼。指数卡、宽度、涨跌停、成交额、PIT、状态、空态和错误码见 T-A219。`market.breadth/no_source` 将适用文案用 `；` 合并为一条，同一响应的 gap 按 `(key, reason)` 去重并保留首条。宽度缺口触发条件和文案见 [T-A219 §5.1](contracts/T-A219-market-overview.md)。 |
| GET | `/terminal` 🔒 ⚖ | **终端一屏聚合**（ETag）：`?scope=all\|watchlist\|holdings`（默认 `all`）`&account_id=`（默认用户的默认账户）。→ `{account_id: string(uuid) \| null, server_time, trade_date: string(date), session: market_session, account: {account_id, total_assets, cash_available, position_pct, pnl_day, regime: market_regime \| null, regime_position_range: {min_pct, max_pct} \| null, data_status} \| null, DataStatusBlock, stale_threshold_s: int, rows: TerminalRow[], truncated: boolean, unread_notifications: int}`。不分页，`rows` 最多 300 行（持仓在前按 `weight_pct` 降序，其次重点关注、其余自选按加入时间），超出时 `truncated=true`。`trade_date` 为行情所属交易日（非交易日为最近一个交易日）；`account.cash_available` = 可用资金：最近一次券商资金快照的“可用”，没有快照时等于重建的现金余额 `cash`（v0.2.3 定义）。服务端**固定次数查询**完成（无 N+1，T-B44 测试查询数）；只读缓存，不触发上游。客户端以 SSE `quote`/`suggestion`/`candidate_signal` 增量更新；SSE 断开时才轮询，间隔 ≥ 15 秒并带 `If-None-Match`。ETF 行（v0.2.8）照常显示行情，不显示策略建议和候选信号。**v0.2.11**：`account` 保留原字段，非空时增 `basis: MarketBasis \| null` 用于市场来源说明；既有市场缺口仅在对应输入已补齐时移除，其余缺口保留。`stale_threshold_s` 为必填非 `null` 的整数秒（≥1），取服务端本次判 `stale` 所用的生效阈值，配置项 `stale_threshold_s` 为 `null` 时取 `2 × quote_interval_s`。前端按该值计龄，旧后端响应缺字段时按 `stale` 显示，不回退常数。状态上卷见 §7.2 |
| GET | `/today` 🔒 ⚖ | 首页聚合（ETag；前端首页为 `/today`，`/` 重定向到 `/today`，v0.2.8）：`{account_id: string(uuid) \| null, server_time, trade_date, session: market_session, DataStatusBlock, stale_threshold_s: int, market: {regime, regime_position_range, data_status}, focus: {items: TerminalRow[], more: boolean}, pending_plan_drafts: {items: [{id, security_code, name, action, valid_until, status: plan_draft_status}], more}, released_reasons: {items: [{reason_id, signal_id, code: reason_code, security_code, name, released_at}], more}, risk_flags: {items: [RiskFlag & {security_code: string \| null, name: string \| null, risk_event_id: uuid \| null（v0.2.7）}], more}, invalidations_today: {items: [{suggestion_id, security_code, name, strategy_key, text, at}], more}, daily_report: {date, status: "ready" \| "generating" \| "not_yet"}, reconciliation: {status: reconciliation_status, as_of, diff_count, important_count, diff_types: [{kind: reconciliation_item_kind, count: int（>0）, important: boolean}]}, unread_notifications: int}`；v0.2.7 新增 `alerts`、`plan_triggers`、`data_gaps`、`evidence` 四个顶层字段，见下方 `/today` 补充。每个列表最多 50 条，`more=true` 时的去向见下方“查看全部”去向表（v0.2.7）。`reconciliation.diff_types` 按 §5.3；`/today` 使用当前 `app.aggregates.reconciliation.read` 的 live 结果，随新 run 变化，不是日报冻结块。`GET /terminal` 响应形状不变、不含 `diff_types`。**v0.2.11**：`market` 保留原字段，增 `basis: MarketBasis \| null` 用于市场来源说明；既有市场缺口仅在对应输入已补齐时移除，其余缺口保留。`stale_threshold_s` 为顶层必填非 `null` 的整数秒（≥1），生效值和前端计龄规则同 `/terminal`。两入口复用同一聚合逻辑，状态上卷见 §7.2 |

- **聚合行的服务端 `stale`（#853 客户端消费）**。只有原 `200` 的报价与 `server_time` 同属 `trade_date` 的北京时间 [09:30, 15:00)，`session` 为 `morning`、`lunch_break` 或 `afternoon`，未见行情 gap、许可 gap 或收盘证据（盘后快照或正式收盘），且按同一原 `200` 的 `server_time - quote.t > stale_threshold_s` 证实超龄时，采纳的新报价才可解除服务端 `stale`，其余保留该状态。REST 合并检查 SSE 候选项的北京日，实时 SSE 解除旧外壳的服务端 `stale` 还要求已采纳新项的 `t` 按北京时间与该外壳 `trade_date` 同日；异日保留服务端状态，报价与行截至仍按 §5.1、§8 投影，聚合仅上卷许可类行情 gap，全窗口精确识别未验证，待服务端提供原因（`src/frontend/src/api/aggregateQuoteSource.ts` 的 `replacementStatus`、`src/frontend/src/api/queries.ts` 的 `shareQuoteSnapshot`、`src/frontend/src/app/streamEvents.ts` 的 `updateQuoteRows`、`src/backend/app/aggregates/service.py` 的 `terminal` 和 `today`、`src/backend/app/marketdata/quotes_read.py` 的 `read_quotes`）。
- **聚合交易日与跨日复用（#853 客户端消费）**。两页 `trade_date` 读服务端交易日历，非交易日取最近开市日，客户端跨日复用 SSE 候选只限同一会话代际、同一已确认本人、同一查询（含 `scope`）、相同的 `account_id`，且项级 `t` 的北京日期等于新 REST 的 `trade_date`。两边 `account_id` 均为 `null` 时还须分别有已确认本人来源，只限该查询内符合仲裁条件的成员，`null == null` 本身不足以证明归属，空账户归属的独立证明方式未验证（`src/frontend/src/api/queries.ts` 的 `readQuoteSnapshot` 和 `shareQuoteSnapshot`、`src/frontend/src/api/aggregateQuoteSource.ts` 的 `rememberAggregateQuote` 和 `snapshotCandidates`、`src/backend/app/aggregates/calendar.py` 的 `market_clock`、`src/backend/app/aggregates/service.py` 的 `select_account`）。

- **客户端条件实体的并发例外（HTTP-MALFORMED-FE，编排者裁定）**。适用范围为同一 URL 上两条合法校验 `GET` 并发。本条为目标口径，待 HTTP-MALFORMED-FE（远端 #876）合入后生效。截至 main `0ae4ecdd`，校验 `GET` 的入站校验与所有权逻辑未合入，客户端仍按 #853 口径：后完成者写入条件实体，`304` 交付发起时捕获的实体。
  - **最后发起者独占 `ETag`**。同一 URL 上，只有最后发起的校验 `GET` 能登记或清除条件实体（`ETag`），较早发起的校验 `GET` 即使合法完成，也不改写条件实体。
  - **`304` 只认当前实体**。校验 `GET` 收到 `304` 时，只有发起时捕获的条件实体仍是当前缓存实体才复用。实体已被替换时，报 `NOT_MODIFIED`，不交付旧实体。
  - **页面处置**。上述 `NOT_MODIFIED` 不得在页面上显示成报错，也不得清掉正在展示的值。页面修正（本地提交 `6bf48a8d`）截至 main `0ae4ecdd` 未合入，本项未生效。

**`GET /quotes` 项级双时点与空态缺口（T-M1206-HTTP-MALFORMED-FE F 类裁定补记）**。`GET /quotes` 的 `items[]` 必须显式提供 `t` 与 `data_as_of`。有返回行情观测时，两字段均为有效的 `string(datetime)`，表示同一瞬时（实时项取实际返回的快照时点，正式日线回退项取该交易日北京时间 15:00，比较时按 §1 解析后的瞬时）。无合格行情时，`price`、`change_pct`、`volume`、`amount`、`t`、`data_as_of` 六个键的值均为 JSON `null`，`data_status="unavailable"`，`items[].gaps` 至少含一条 `key="quotes"` 的适用缺口。本人证书不可用（含未设置 `not_set`）时，即使有旧缓存，`quotes` 缺口的 reason 也为 `data_licence_unavailable`（§1.1 T-A173）。本人证书可用时，已确认停牌项使用 `suspended`，其余缺少合格缓存的空项使用 `not_yet_published`。仅一个时点为 `null` 的项不符合该端点的返回契约。接收端对两非空异时点项是否拒收，契约未定、未验证。

`GET /quotes` 的 `items[].closing_snapshot_at` 与 §5.1 的盘后快照证明采用同一快照与回执条件，证据不足时省略，不输出 `null`。后端可在价格为空的实时项中输出该键。前端仅在本项价格可用且 `t` 可解析时，按原串与同一项 `t` 对照认定。项可有盘后 gap 而无该键。`items[]` 始终省略 `formal_close_at`，即使实际采用合格正式日线且 `t` 为其交易日北京时间 15:00。聚合入口的正式收盘证明见 §5.1。

- **T-A233（实时行情 `fake`，不升版本）**：`Settings.realtime_quotes_source`（环境变量 `REALTIME_QUOTES_SOURCE`，取值 `off` / `fake` / `mairui`，默认 `off`）的 `fake` 只限 `APP_ENV=test`，不触发 `collect_realtime_quotes` / `realtime_quotes_task` 采集，采集写入常量 `SOURCE` 与读路径过滤都将 `quotes_snapshot.source` 固定为 `mairui`。现行 `read_quotes` 自 #812 起先读本人证书下 `source="mairui"` 的 `quotes_snapshot` 实时快照（`_realtime_snapshots`），无合格快照再回落正式日线；读路径不读取 `realtime_quotes_source`，该开关只门控 `collect_realtime_quotes` / `realtime_quotes_task` 采集。main 中已无 `_realtime_latest`。`fake` 对读路径是否另有效果，未验证。

- `GET /terminal` 的 `account.post_close_snapshot_holdings` 为非负整数，统计本人选定账户的全部已核持仓中，实际按盘后行情快照估值的证券数。仅列入自选的证券不计。范围切换或列表截断不影响计数。正式日线取代快照后相应持仓退出计数。现金未知时持仓仍可计数，总资产继续为 null；持仓数量未核实或响应缺少此字段时，计数未知。日报及今日关注的账户金额随所展示的日报归档冻结。
- **T-A169 裁定（顶层 `data_as_of`，A-12 落地到 `/terminal`、`/today`；目标口径）**：两个端点顶层 DataStatusBlock 的 `data_as_of` 按 A-12 取**本次实际返回行**中非 null `data_as_of` 的最早值（统一按瞬时比较），全部为 null 或无行时为 `null`；不取 `server_time`、生成时刻或 `account` 计算时刻。「实际返回行」指：`/terminal` 为截断/`scope` 过滤后的 `rows[]`（被 300 行截断丢弃的行不计）；`/today` 为 `focus.items[]`。`account`、`market` 块本身没有 `data_as_of` 字段，不参与；本裁定不改字段、不改 `data_status` 判定、不改 ETag 规则（值变化自然改变 ETag）。受影响入口与验收（L-046；已由 #284@66760086 落地，勘误 2026-11-21）：① `GET /terminal`：`test_terminal_top_data_as_of_min_of_returned_rows`、`test_terminal_top_data_as_of_null_when_rows_all_null`、`test_terminal_top_data_as_of_ignores_truncated_rows`；② `GET /today`：`test_today_top_data_as_of_min_of_focus_items`、`test_today_top_data_as_of_null_when_no_focus`。验收须覆盖 `/terminal` 的 `scope` 过滤及 300 行截断、`/today` 的 `focus.items[]`、两端点全空/空列表、跨时区偏移的瞬时比较，以及顶层时点变化时 ETag 改变、内容未变且 `If-None-Match` 匹配时返回 304。落地状态（勘误 2026-11-21，S12-DOC-ALIGN）：`app.aggregates.service.terminal()`/`today()` 已按实际返回行取最早非空瞬时值（aggregates/service.py:300/:429），上述五个具名测试见 `tests/backend/unit/test_ta169_top_data_as_of.py`（#284@66760086 合入，验证以该 PR 实测为准）。

#### `freq=1m` 读取口径（G-FE-MIN1-READ，编排者 2026-12-01 裁定 O-1～O-8）

依据 `reports/G-FE-MIN1-READ.md`。终端分时只用本端点，`/terminal` 与 SSE 不承载分钟线。示例日期与数值均为虚构。

- **默认窗口**：不带 `from`/`to`/`before` 时只返回**一个目标交易日**，不跨日取最近 N 根。目标交易日 D 取 `market.trading_calendar.is_open` 中满足「D 09:30（北京）≤ 请求时刻」的最近开市日：当日开市且已过 09:30 时为当日；当日未到 09:30 或非开市日时为上一开市日，即开盘前返回上一交易日（O-7）。`from`/`to` 按交易日取，两端含。
- **截断与分页**：超过 `limit` 时保留**最新**的 `limit` 根，`next_before` 为本页最早的 `t`；`before` 为排他上界（`t < before`，必须带时区，现行 `BarsQuery.parse` 已校验），按 `t` 降序取 `limit` 根后升序返回。更早已无可见行时 `next_before=null`。
- **合法 `t`**：09:31…11:30、13:01…15:00，每日 240 根（与 #581 `parse_today` 的时段校验、前端 `IntradayChart` 一致）。午休不出 bar、不合成；开盘集合竞价不单独出 bar（不出现 09:25/09:30）；收盘集合竞价期间的 14:58–15:00 照常返回。竞价成交并入哪一根、麦蕊首根实际时刻【未验证】。读到网格外的行时跳过、记日志，不重映射、不加 gap。
- **读取规则**：见 `contracts/intraday-ownership.md` §4（本人 active 证书精确匹配、`fetched_at ≤ as_of` 且 `ts ≤ as_of`、同归属键取最高可见 revision、NULL 不补零、`tdx_local` 等不可见）；本端点属 §4 的**展示类读取**，含 `is_final=false` 行（O-1）。读 Row 一律用 `row._mapping[...]`，不得用 `row.t`、`getattr(row, 列名)` 或 Row 内置属性（`Row.t` 与 `Bar.t` 同名）。不入队、不出网、不返回 `pending`（T-A194）。
- **顶层 `pre_close`**：本次返回首个交易日的上一开市日日线 `close`（`daily_bars` `d/none`、本人证书、`fetched_at ≤ as_of`，并满足 `app.marketdata.daily_finality.final_daily_bar_clause` 的 17:10 终值）。取不到时为 `null`，加 gap `{key:"bars.<code>.1m.pre_close", reason:"no_source"}`；**不退回** `quotes_snapshot` 昨收（O-6）。分钟线本身不套用 17:10。
- **`data_as_of`** = 返回 items 中最大的 `t`（市场时刻，非 `fetched_at`）；无 items 时为 `null`。响应不带 `stale_threshold_s`。
- **分钟量与开盘竞价**：本人同证券同日的 240 根完整网格有量额时，以同证书、截至请求时已取得的 17:10 后原始日线终值交叉核量额。先核已单列的开盘竞价是否可归入首根，不能调和时保留分钟价格与已知原始成交额，正成交量、累计均价为空并提示单位待核。已确认量额均零的普通分钟仍返回零；首根若另有归属未明的竞价，其量额及此后累计均价待核。缺任一量额不能证明零股。
- **新鲜度**（O-4）：盘中（`market_clock()` 为 `morning`/`afternoon`/`closing_auction`）最新 `t` 落后请求时刻超过 **180 秒**为 `stale`（同 `/admin/ingest/status` 的 `minute_bars` 初值；目前无对应配置项，常量或配置由后端定）；午休、闭市后与历史日**不判 stale**。
- **空态与降级**：E1–E8 的空态与降级响应为 HTTP `200`；参数错误为 `400 VALIDATION_ERROR`；`{code}` 不在证券主数据或为北交所旧代码为 `404 NOT_FOUND`（旧代码带 `details.superseded_by`，其余无 `details`，先于 E1，无 `BarsResponse` 体）；未登录或会话失效为 `401 AUTH_REQUIRED`。按下表自上而下先命中先返回；gap `key` 前缀统一为 `bars.<code>.1m`；状态优先级 `unavailable` > `partial` > `stale` > `fresh`。不新增 `gap_reason`，原因写进 `message`（O-5）。**任何情形都不补零、不插值、不用日线拼接、不合成 bar。**

| # | 情形 | `items` | `data_status` | `gaps` |
|---|---|---|---|---|
| 404 | `{code}` 不在证券主数据，或为北交所旧代码（`security_code_history.old_code`） | 无 `BarsResponse` 体 | — | HTTP `404 NOT_FOUND`（旧代码带 `details.superseded_by`，其余无 `details`）。先于 E1。与 §4 错误码表、§7.3 `/securities/*` 通规则及 `PlaceholderBarsReader.read` 一致，日线与 `1m` 同一路径。 |
| E1 | 本人无可用证书 | `[]` | `unavailable` | `{key:"bars.<code>.1m", reason:"data_licence_unavailable"}`（先于 E2–E6 判定，见 §1.1 T-A194） |
| E2 | 显式请求非交易日 | `[]` | `unavailable` | `reason:"no_source"`，message 如「非交易日，无分钟线」 |
| E3 | 显式请求当日且请求时刻早于 09:31 | `[]` | `unavailable` | `reason:"not_yet_published"`，message 如「今日尚未开盘」 |
| E4 | 整日停牌（同证券同日、本人证书下 `daily_bars.is_suspended=true` 可见） | `[]` | `unavailable` | `{key:"bars.<code>.1m.<date>", reason:"suspended"}`；无停牌证据时不得从“没数据”推断停牌，按 E5 |
| E5 | 无任何可见行（未采集、采集停止/HALT/出网被拒/抓取失败均同） | `[]` | `unavailable` | `reason:"no_source"`；读取方不臆断 `upstream_error`（O-3，写入方运行记录另开后续单） |
| E6 | 部分缺失：应有网格分钟有缺。范围为 09:31 至最新返回的 `t`（跳过午休）；闭市后与历史日再加最新 `t` 至 15:00 的尾部。盘中尾部滞后不算缺口，归 E7 | 只返回存在的行 | `partial` | 连续缺口合并为一条，如 `{key:"bars.<code>.1m.2041-05-07T09:41/09:45", reason:"no_source", message:"缺 5 分钟"}`，最多 20 条，超出合并为一条 `bars.<code>.1m.<date>.overflow`；盘中临停同样按此表达，不写 `suspended` |
| E7 | 有行但盘中最新 `t` 落后请求时刻超过 180 秒（采集停止/失败时落在此格） | 照常 | `stale` | 无；同时有 E6 内部缺口时按优先级取 `partial`，gaps 照列 |
| E8 | 其他 | 照常 | `fresh` | `[]` |


#### T-A232 行情口径

五项裁定统一见 [`docs/contracts/T-A232-quote-semantics.md`](contracts/T-A232-quote-semantics.md)。本补充不改 `/quotes` 行或 §8 `quote` 字段清单；行尾时段表以 PR #387 为准。

**因子集版本（v0.2.9 内，O-CI1-PROFILE-CONTRACT，2026-11-12 Chief 裁定）**：`factor_set_version` 必须出现，类型为 `string | null`。没有适用于该证券的真实因子集，或没有可用且版本可核实的真实因子集时，空响应为 `items=[]`、`counts={total:0, by_category:{}}`、`data_status="unavailable"`，并按实际原因给出 `factors` gap，此时版本为 `null`；本版 ETF 固定为上述空响应、`reason="not_applicable"`、版本必为 `null`。无来源用 `no_source`，本人证书不可用用 `data_licence_unavailable`，不得用 `not_applicable` 掩盖其他原因。完全无数据时 `data_as_of=null`，不得补造采集或计算时点。

有适用且可核实的真实因子集时，返回与该响应因子集绑定的真实非空版本字符串；即使分类/日期筛选使 `items=[]`，也不能仅因空结果把已知真实版本抹成 `null`。非空因子结果不得无版本；版本绑定缺失是需修复的数据完整性缺口，不能以 `null` 搭配正常数据状态冒充有效结果，也不得静默丢弃已有数据或吞掉 SQL/权限异常以满足空集例外。禁止空串、`"null"`、应用版本、示例版本或臆造版本作为替代；本条不创建版本注册来源，不改变 `calc_version`、`feature_set_version` 或其他字段的取值协议。身份、本人证书隔离、查询参数校验、错误码、弱 ETag 与缓存头沿用原规则；GET 不因补版本新增写入、抓取任务或审计事件。**兼容影响**：原来将该字段断言为必为字符串的客户端/schema/mock/测试须同步接受此限定的 `null`；前端不展示空版本，真实版本正常展示。

**当前实现范围注（O-CI1-PROFILE，候选 `442554fd`）**：本轮 financials、fund-flows、factors、announcements 四个 GET 只接鉴权、查询校验与适用性/缺口的 empty/unavailable 视图；正常证券的 owner-scoped provider/cache 尚未接入，不代表正常数据查询已完成。没有归属证明的全局行情表不得作为替代来源；`200` 空集必须保留实际 `no_source`/`data_licence_unavailable` 或 ETF `not_applicable`，不得显示正常数据状态或伪造取数、版本与时点。本注记录本轮限制，不取消上表对正常数据集的目标契约；后续接 provider/cache 仍须绑定本人证书、真实因子集版本并验证正常数据分支。

`/securities/*` 全部响应（含 `304`、错误）带 `Cache-Control: private, no-store`（v0.2.9 #41）。所有 v0.2.7 新增的个股读接口：`{code}` 不存在 → `404 NOT_FOUND`；用北交所旧代码 → `404{superseded_by}`；参数越界 → `400 VALIDATION_ERROR`；限流 → `429 RATE_LIMITED{retry_after_s}`。**不返回** `409 DATA_LICENCE_UNAVAILABLE`（§1.1）。弱 ETag 与 §1 相同。

#### `/today` 补充（v0.2.7，在原响应结构上新增字段）
新增顶层字段（都必须出现）：
```text
alerts: {items: TodayAlert[], more: boolean},
plan_triggers: {items: TodayPlanTrigger[], more: boolean},
data_gaps: {items: TodayDataGap[], more: boolean},
evidence: Evidence[]
```
`risk_flags.items[]` 加 `risk_event_id: uuid | null`。

**`TodayAlert`**（plan 能力 4“提醒”；来源：`alerts` 表）
`{id: uuid, rule_id: uuid, origin: alert_origin, severity: severity, status: alert_status, security_code: string | null, name: string | null, title: string, triggered_at: string(datetime), data_as_of: string(datetime) | null, affected_plans: [{plan_id: uuid, plan_version_no: int, condition_id: uuid | null}], evidence_ids: string[]}`
- 范围：`status ∈ {new, read}` 的提醒（未处理的一直显示，不限日期）；**不含** `origin=plan_condition` 的提醒，这类放进 `plan_triggers`，避免重复。
- `title`：“发生了什么”的事实陈述（例如“示例银行发布业绩预告”），经过禁用词校验，不包含动作建议。`security_code` 为 `null` 时 `name` 也为 `null`（账户级提醒）。
- `evidence_ids` 非空，每个 id 都能在同一响应的 `evidence[]` 中找到（提醒的“事实 + 来源”）。
- 排序：`severity`（important > attention > info）→ `triggered_at` 降序 → `id` 升序（按 uuid 值升序；与 #256@5086bc3 `aggregates/products.py:今日提醒查询 order_by`（未合入）一致）。最多 50 条，`more=true` 时到 `/alerts?status=new,read` 查看。
- 未知档位兜底：后端只输出 `important`、`attention`、`info` 三档（模型层拒绝契约外值）；前端消费 `severity` 时只按三档自有键取映射（不得取到原型链属性，例如 `__proto__`、`constructor`、`toString`），其他任何值（含空串、带空格、未来新档）显示固定文案「未知」与默认（中性）颜色，条目照常显示、不崩溃；只用 `severity` 取颜色而不显示其文案的位置（如通知面板的类型标签）用中性色即可。本列表不在客户端重排，保留服务端顺序；其他列表沿用各自既有排序，但未知档位不得改变排序或筛选结果。该兜底适用于所有渲染 `severity` 的页面。

**`TodayPlanTrigger`**（plan “计划触发”；来源：`plan_conditions` 的满足记录，即 SSE `plan_triggered` 与 `origin=plan_condition` 的提醒）
`{plan_id: uuid, plan_version_no: int, security_code: string, name: string, condition_id: uuid, condition_kind: plan_condition_kind, condition_text: string, triggered_at: string(datetime), alert_id: uuid | null, evidence_ids: string[]}`
- 范围：当前 `trade_date` 内首次满足的条件，加上计划状态仍为 `triggered`、用户还没有处理的条件。
- `condition_text` 取自 `plan_conditions.description`（用户自己写的计划条件），服务端只拼接“计划条件已满足”这类事实提示，**不下单，也不生成新的动作建议**。
- `evidence_ids` 非空，指向判定满足时所用的价格或事件数据。
- 排序：`condition_kind`（`invalidation` 优先）→ `triggered_at` 降序 → `plan_id`。最多 50 条，`more=true` 时到 `/plans?status=triggered` 查看。

**`TodayDataGap`**（plan 2.3“数据完整性面板”；来源：本人证书状态、导入与对账状态、本人证书下持仓或关注证券的数据集新鲜度）
`{key: string, reason: gap_reason, scope: data_gap_scope, dataset: string | null, message: string, security_count: int, securities: [{security_code, name}], since: string(datetime) | null, route: string | null}`
- `gap_reason` 即 §1.1 `gaps[].reason` 的取值集合。
- 粒度：同一 `(reason, dataset)` 合并为一条；`securities` 最多 10 个（按持仓权重降序），全部数量见 `security_count`；`scope` 为 `user`/`account`/`market` 时 `securities` 为 `[]`、`security_count` 为 0。
- 收录哪些：`data_licence_unavailable`、`user_input_missing`（如未录入现金、未导入交割单）、`upstream_error`、`quota_deferred`；只收录**会影响用户当日结论**、并且可以处理或等待恢复的缺口。产品层面的固定缺口（`no_source`，例如北向资金不可得）和按时会发布的数据（`not_yet_published`）不收录。
- `message` 说明影响了什么（例如“未录入现金余额，无法计算总仓位比例”）；`route` 是处理入口（如 `/settings/data-licence`、`/portfolio/import`），没有时为 `null`。
- 排序：`reason`（`data_licence_unavailable` > `user_input_missing` > `upstream_error` > `quota_deferred`）→ 受影响持仓的权重合计降序 → `key`。最多 50 条（合并后实际很少超过）；`more` 恒为 `false`，没有单独的列表页。

**“查看全部”去向（`more=true` 时，v0.2.7 写明）**

| 列表 | 前端路由 | 接口 |
|---|---|---|
| `focus` | `/terminal` | `GET /terminal` |
| `pending_plan_drafts` | `/plan-drafts?status=pending,stale` | `GET /plan-drafts?status=pending,stale` |
| `released_reasons` | `/candidate-signals?tab=released` | `GET /non-executable-reasons?status=released&released_since={trade_date}T00:00:00+08:00` |
| `risk_flags` | `/risk-controls?tab=events` | `GET /risk-controls/events?status=active` |
| `invalidations_today` | `/suggestions?status=invalidated` | `GET /suggestions?status=invalidated` |
| `alerts` | `/alerts` | `GET /alerts?status=new,read` |
| `plan_triggers` | `/plans?status=triggered` | `GET /plans?status=triggered` |
| `data_gaps` | 无（`more` 恒为 false） | — |

**v0.2.10 A2b 停牌缺口**

- `GET /securities/{code}/bars?freq=d&adjust=none` 仅对同证券、同交易日、属于本人当前可用证书且在读取截止前可见的麦蕊日线记录，以 `is_suspended=true` 作为停牌证据。虚构缺口示例 `{"key":"bars.2026-11-18","reason":"suspended","message":"当日停牌"}`。停牌日无有效 K，也无插值或补值。同页可用历史 K 及分页规则照常返回，仅停牌且无有效 K 时 `items=[]`。
- 无行、非停牌行缺必需字段或来源不可证仍沿用 `no_source`；零成交或平价不作为停牌依据。证书不可用仍用 `data_licence_unavailable`，未知原因仍走既有 `no_source` 兜底。其他频率、复权和报价沿用各自现有规则。
- 新构建日报以本人在当日报告知识截止内可见的同日合格停牌证据展示说明。日报缺数故障计数及今日页从日报派生的对应计数排除 `suspended`，保留真正缺数与停牌说明。已存档的日报不回写。日报证据口径见 [日 K 快照契约 §3](contracts/daily-snapshot-from-bars.md#3-异常行为一行一种)。
- 离线验收覆盖停牌单日、混合历史 K、缺行与缺量额、零成交或平价、异证书与晚到记录、未知原因兼容，以及日报混合缺口计数。旧 `/meta/enums` ETag 请求返回 200 和新版本内容，当前 ETag 返回 304。

**交叉引用（T-M1207-HV-CONTRACT）**：普通登录用户只读的麦蕊停采状态 `GET /ingest/status` 🔒（待实现）登记在 §7.10.2，本端点不在本节端点表中定义。

### 7.4 策略：L1 卡片、特征白名单、L2 模板与生命周期
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/strategy-cards` 🔒 | `?completeness=&horizon=&category=`；元素 `{id, key, name, category, horizons, completeness, current_version_no, source_kind, performance: {win_rate_5d: Stat, avg_excess_5d: Stat} \| null}` |
| GET | `/strategy-cards/{id}` 🔒 | 卡片当前版本：2.5.14 B 节的全部字段，加 `field_epistemic`、`narrative`、`gates_missing: string[]`（例如 `["G1:stop_loss_to_quantify"]`）、`refs: [{ref: string, title: string, url: string \| null}]`（研究员文档的出处编号，如 `R12`；**不是**列表项中引用规则的 `ref: <rule_id>`）、`validation_summary: {type: string, window: string \| null, benchmark: string \| null, cost_model: string \| null, oos_result: string \| null, trade_log_ref: string \| null} \| null`（研究员文档中的**外部**验证信息，产品不做回测）、`risk_level: card_risk_level` |
| GET | `/strategy-cards/{id}/versions` 🔒 · `/strategy-cards/{id}/versions/{no}` 🔒 | 版本历史，内容不可变 |
| POST | `/strategy-cards` 🔒 | 用户私有卡片（字段同 2.5.14 B 节）→ `201`；可能返回 `422 STRATEGY_INVALID_CONFIG` |
| POST | `/strategy-cards/{id}/versions` 🔒 | 新版本（`base_version_no` 乐观锁）；可能返回 `409 VERSION_CONFLICT` |
| POST | `/strategy-cards/{id}/promotion-requests` 🔒 | 申请晋级，后台跑 G1–G6 → `202 {review_id}`。**T-A18**：请求体 `{version_id, rerun?: boolean=false}`；审核绑定 `(card_id, version_id, content_sha256)`（取该版本当前内容哈希）。同一绑定已有 `pending` 且非 stale 的审核时返回 `202` 与该 `review_id`（幂等，不重跑）；**T-A157（rerun 目标契约，后端实现另派；本次文档汇总不代表已支持）**：`rerun=true` 时不论既有审核为 pending 还是终态，均新建一轮审核（新 review_id 正常排队执行，旧 pending 保留并存，历史可查）——用于数据证据变化（如 F21 补齐）后的显式重查；不设目录变更自动失效/自动重跑，已完成审核不被目录变化自动复活；版本不是 `draft` → `409 INVALID_STATE_TRANSITION`，rerun 不豁免 stale 检查。G2 执行时在 gate detail 记 `feature_status_snapshot`（feature_key→status 执行时快照）供复现；重跑新建轮时审计 `promotion.rerun{previous_review_id, trigger:"manual_rerun", feature_status_changed}` |
| GET | `/promotion-requests/{review_id}` 🔒 | `{review_id, card_id, version_id, version_no, content_sha256, stale: boolean, submitted_by, submitted_at, reviewer_id: string \| null, decided_at: string(datetime) \| null, decision: "pending"\|"approved"\|"rejected"\|"changes_requested", gate_results: [{gate: "G1".."G7", result: "pass"\|"fail"\|"warn"\|"skipped", detail}], fixture_runs: [{fixture_id, passed, diff}], g6_report: {trigger_rate: Stat, coverage: Stat, max_jaccard: string(decimal) \| null, max_jaccard_null_reason: "no_history" \| "no_comparable_set" \| null, quota_delta_per_min: int | null}}`。**T-A21**：卡片有尚未落地的 `feature_requests` 时 `quota_delta_per_min` 为 `null`（不填 0），G6 `detail` 写明“含待落地特征，配额增量未知”，只让 G6 至多 `warn`；前端显示“—”。**T-A157 目标契约**：G2 的 `detail.feature_status_snapshot` 记录执行时各 `feature_key→status`，只用于复现，不改变 `content_sha256`/stale 判定；后端实现另派。**T-A17**：`max_jaccard` 无值时为 `null`，不填 0；`max_jaccard_null_reason` 在有值时为 `null`、无值时必填：`no_history` 为本卡近 120 日历史不足或未体检，`no_comparable_set` 为没有可比较的其他模板命中集合（无其他模板，或对方/本方命中集合为空）。无值只让 G6 的 `result` 至多为 `warn`、`detail` 写明原因码，**不单独导致 `fail`**，也不算 `pass` 重合度检查 |
| GET | `/admin/promotions` 🛡 | **T-A18**：§1.2 分页，排序 `submitted_at desc, review_id desc`。`?decision=`（逗号分隔多值）`&card_id=&version_id=&stale=true\|false`（默认 `false`）。非法筛选值 → `400 VALIDATION_ERROR`。stale 定义：审核绑定的 `version_id` 已不是该卡最新版本，或该版本当前 `content_sha256` 与绑定值不同；**T-A20**：T-A18 之前没有绑定的历史审核一律 stale，`version_id`、`content_sha256` 可为 null，不按现内容补算哈希，正常返回 `200`（不返回 503）；元素加 `stale_reason: "new_version"\|"content_changed"\|"legacy_unbound" \| null`（非 stale 为 null）；历史审核只读展示，要晋级须重新申请；stale 审核保留原 `decision` 只读展示，不可再决定或用于晋级。元素 `PromotionSummary {review_id, card_id, card_key, version_id, version_no, content_sha256, lifecycle（版本当前生命周期）, stale: boolean, decision, gates: [{gate: "G1".."G6", result: "pass"\|"fail"\|"warn"\|"skipped"}]（G1–G6 各一条，按序；未跑完的为 `skipped`）, g7: "pending"\|"approved"\|"rejected"\|"changes_requested", submitted_by, submitted_at, reviewer_id: string \| null, decided_at: string(datetime) \| null}`；详情仍走 `GET /promotion-requests/{review_id}` |
| POST | `/admin/promotions/{review_id}/decision` 🛡 | 审核决定 `{decision: "approved"\|"rejected"\|"changes_requested", comment: string(1–500), ack_warn_gates: ("G1".."G6")[], password: string}` → `200 PromotionSummary`。G7 文案需通过禁用词校验，否则返回 `422 COMPLIANCE_LINT_FAILED{terms}`。**T-A18**：① `approved` 要求 G1–G6 无 `fail`（否则 `422 PROMOTION_GATES_NOT_MET{gates}`），且每个 `warn` 门禁都列在 `ack_warn_gates` 中（否则 `422 PROMOTION_WARN_UNACKNOWLEDGED{gates}`）；`rejected`/`changes_requested` 不校验门禁。② stale 审核不能做任何决定 → `409 PROMOTION_STALE{current_version_id}`；已决定的审核再次决定 → `409 INVALID_STATE_TRANSITION`。③ **G7 须经管理员可信交互会话批准（T-A18/T-A20；代批程序见 T-A109）**：只接受浏览器交互登录会话（cookie 会话 + CSRF），API token、服务账号、脚本或代理凭据一律 `403 HUMAN_SESSION_REQUIRED`；**T-A20 可信交互会话**：服务端会话须带 `origin: "password_login"`（只由 `POST /auth/login`、`POST /auth/password` 写入；任何令牌签发或其他途径建立的会话没有此值），没有则 `403 HUMAN_SESSION_REQUIRED`；且每次请求须**重新输入本人密码**（`password`），服务端按会话用户核对，错误 → `401 REAUTH_FAILED`，计入登录失败锁定（同 `ACCOUNT_LOCKED`）；密码只用于本次核对，不落库、不进日志或审计。不设最近登录时间窗口。前端密码框 `autocomplete="new-password"`（T-A21：Chromium 常不理会 off），不放进可被浏览器记住的表单，不预填；脚本与未获授权的代理不得代填密码或用非交互方式提交；按 T-A109，编排者可在用户本人授权覆盖的卡片上、于本款所述可信交互会话中代批，批注与审计须引用该授权（用户原话、日期、覆盖的策略卡），且缺证据项为 0、G1–G6 结论齐备；用户私有模板仍由该用户本人确认（细则见 `docs/reviews/T-A109-g7-delegation.md`）；`reviewer_id` 取自会话用户，请求体传入一律忽略；MVP 单管理员时允许本人既提交又审核。④ 每次决定写审计日志（review_id、reviewer_id、decision、ack_warn_gates、comment、时间、来源 IP 粗粒度） |
| GET | `/feature-catalog` 🔒 | 只读，不分页：`[{feature_key, description, dimension, frequency, adjust, unit, warmup_bars, available_at, status: "declared"\|"verified_doc"\|"verified_live"\|"gap"\|"deprecated", epistemic_type}]`；T-A13：`description`、`dimension`、`warmup_bars`、`available_at`、`epistemic_type` 都可以为 `null`（研究员未提供时） |
| GET | `/strategies` 🔒 | L2 模板：`?horizon=&lifecycle=&security_code=`（反查适用的模板）`&risk_level=`（v0.2.7），§1.2 分页；元素 `{id, key, name（即其他对象中的 strategy_name）, horizons, risk_level: card_risk_level, current_version: {id, version_no, lifecycle}, health: {state, weight: string(decimal), n: int} | null（T-A13：无健康记录时为 null）}`。`risk_level` 取当前版本关联的 L1 卡片版本的值；未关联卡片时为 `normal`；派生版本继承母版本的值（v0.2.7） |
| GET | `/strategies/{id}/versions/{vid}` 🔒 | 不可变配置（2.5.14 C 节），加 `lifecycle`、`card_version_id`、`risk_level: card_risk_level`（v0.2.7，取该版本自身关联的卡片版本；未关联为 `normal`）、`param_hash`、`parent_version_id`、`internal_check: {done: boolean, method_types: ("factor_ic" \| "event_study" \| "param_robustness")[], checked_on: string(date) \| null}`（方案 A：用户只看到是否做过内部检验、方法类型和日期，**不含任何数值或通过与否**） |
| POST | `/strategies/{id}/versions/{vid}/derive` 🔒 | 改参派生私有版本 `{param_overrides: object}` → `201 {version_id}`；可能返回 `422 STRATEGY_PARAM_OUT_OF_RANGE{param, min, max}` |
| GET | `/strategies/{id}/versions/{vid}/tracking` 🔒 | `?scope=mine\|site`（默认 `mine`，v0.2.9）。`site` 为全站匿名汇总：只含策略级聚合数字，不含任何用户或个股持仓信息，只对登录用户在策略页展示（plan 第 9 节问题 14）。跟踪统计：`{scope: "mine"\|"site", by_horizon: [{horizon_days: 1\|5\|20, win_rate: Stat, avg_return_pct: Stat, avg_excess_pct: Stat, profit_loss_ratio: Stat, max_loss_streak: int}]}` |
| GET | `/strategies/{id}/versions/{vid}/lifecycle-events` 🔒 | 生命周期历史 |
| POST | `/admin/strategies/{id}/versions/{vid}/lifecycle` 🛡 | `{to: lifecycle, reason: string, review_id: string \| null, password: string \| null}` → `200 {from, to}`；可能返回 `409 INVALID_STATE_TRANSITION` 或 `422 PROMOTION_GATES_NOT_MET{gates}`。**T-A18**：审核与晋级保持两步。`draft→simulating` 必须带 `review_id`，该审核须 `approved`、非 stale，且绑定的 `version_id`、`content_sha256` 与本版本当前值一致；缺失或未批准 → `422 PROMOTION_GATES_NOT_MET`，stale 或哈希不一致 → `409 PROMOTION_STALE{current_version_id}`。鉴权同 decision（浏览器交互会话，否则 `403 HUMAN_SESSION_REQUIRED`；所有 lifecycle 转换都须带 `password` 重新验证（T-A21 收紧，原 T-A20 只要求 `draft→simulating`）；`password` 缺失或为 null → `400 VALIDATION_ERROR`，**不计入**登录失败锁定，只有密码错误才 `401 REAUTH_FAILED` 并计数），写审计日志。`simulating→published` 另按 plan 2.5.13 条件，本条不变 |
| GET | `/horizon-assessments?security_code=` 🔒 | 周期分类结果（版本化）：`{suitable: horizon[], scores: {intraday_t: int, short: int, swing: int, long: int}（四个都有，0–100，不为 null）, reasons: [TextWithEvidence & {horizon: horizon, polarity: "for" \| "against"}]（每个周期 2–4 条，`reasons_per_horizon`）, inputs_missing: string[], caps: HorizonCap[], hints: HorizonHint[], classifier_version: string, snapshot_id: string, evidence: Evidence[]}`（v0.2.2；v0.2.3 加 `caps`、`snapshot_id`、`evidence`；规则见 plan 6.1 `horizon_classifier.yaml`）。`reasons[].evidence_ids` 只在本响应的 `evidence[]` 中解析。`classifier_version` 匹配 `^(0\|[1-9][0-9]*)\.(0\|[1-9][0-9]*)\.(0\|[1-9][0-9]*)$`（如 `"1.2.0"`）。`inputs_missing`：所有周期合计缺失的 feature_catalog 键（`f.*`），去重、升序，永不为 `null`，无缺失为 `[]`；画像未填（`profile.*`）不进此数组，也不封顶、不提示；画像已填写且不满足画像类规则时只进 `hints[]`（v0.2.5，永不为 null）。用户可自由为任何周期创建实例，不需要确认（plan 2.5.3）。**v0.2.9 内 T-B47 裁定**：`security_code` pattern `^(?:(?:SH\|SZ\|BJ\|sh\|sz\|bj)[0-9]{6}\|[0-9]{6}(?:\.(?:SH\|SZ\|BJ\|sh\|sz\|bj))?)$`（不符 → `400 VALIDATION_ERROR`）；格式合法但推断不出市场或不在证券主数据中 → `404 NOT_FOUND`。结果**落库**：读本人、该证券、当前 `classifier_version` 的最新一条 `symbol_horizon_assessments`（plan 3.3），若没有，或其输入快照的 `data_as_of` 早于库中该证券最新一根日线的日期，则同步计算一次并写入（`trigger=on_demand`）后返回；`snapshot_id` 是这条记录对应的 `data_snapshots.id`（`purpose='horizon'`，带本人 `user_id`，用到证书数据时带 `licence_id`），在库中可查到。同一输入重复请求返回同一条记录。**v0.2.9 #31（T-B46-47 前端待定，前端显示口径）**：某周期不在 `suitable` 中、`caps` 中有该周期 `kind="data_missing"` 的封顶、且**没有**该周期 `kind="gate"` 的封顶时，该周期显示“数据不足”（gate 优先：硬门槛已排除的周期不显示“数据不足”）；`suitable=[]` 且至少一个周期显示“数据不足”时整体显示“数据不足”，否则整体显示“—”；界面不出现“都不适合”。判定只用本响应的 `suitable` 与 `caps`，不用分数与阈值（plan 第 9 节问题 89） |

**T-A13 裁定（架构师 2026-11-07，T-B71 MVP 最小方案）**：
1. **`/strategies` 的 `health`** 类型改为 `{state, weight, n} | null`。版本还没有健康记录时（例如 draft，或刚进入 simulating）返回 `null`，不返回 `503`，也不造一个默认的 `published` 状态。前端显示“暂无健康度”。`/strategies/{id}` 等其他带 health 的地方同样处理。
2. **feature 元数据放在哪**：放在 `feature_catalog` 表，增加三个可空列：`dimension`（2.5 节的六维枚举）、`warmup_bars int`、`epistemic_type`（§3 枚举）。
   - `available_at` 直接序列化表里已有的 `pit_rule`，不另加列。
   - `description` 复用已有列。
   - 迁移由后端做，只加列，不回填猜测值。
3. **缺省规则**：
   - 研究员没有提供的字段，API 一律返回 `null`；`description` 缺失时返回 `null`，不拿 `feature_key` 代替。
   - 不按工作日、数据源或频率去推断类型和预热长度，`503` 取消。
   - 缺元数据不影响 G2 判定：G2 只看 `status` 和白名单。
4. **内容来源**：研究员新增 `docs/strategies/feature_catalog_meta.yaml`，由 cards-import 写入上面这几列。MVP 只需覆盖 H-01、W-01，以及系统组件 G-01、G-02、N-01 用到的全部 `f.*`。每个键一条：
   - `feature_key`
   - `description`：中文一句话
   - `dimension`：technical/capital/fundamental/sentiment/sector_market/news 之一
   - `warmup_bars`：需要的历史根数，没有回看就填 0
   - `available_at`：可得时点，例如“T 日 15:05 收盘定版后”或“公告日 plrq 次日”，与 feature_spec 的 PIT 口径一致
   - `epistemic_type`：fact/estimate/hypothesis/execution 之一
   - `spec_ref`：feature_spec 中的条目号，例如 F49


### 7.5 L3 实例、限制与风控
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/strategy-instances` 🔒 | v0.2.7。`?status=`（可多值，默认 `proposed,active,paused`；要包含已归档需显式传 `archived`）`&strategy_id=&strategy_version_id=&horizon=&scope=&account_id=&security_code=&origin=&risk_level=&order=`（`instance_sort`，默认 `created_at_desc`；同值时按 `id` 同向排序），§1.2 游标分页 → `Paged<StrategyInstance>`。游标与本次的筛选或排序不一致 → `400 INVALID_CURSOR` |
| POST | `/strategy-instances` 🔒 | POST `{strategy_version_id, scope: "account"\|"security"\|"watch_group", account_id, security_code: string \| null, horizon, param_overrides: object \| null, budget_amount: string(decimal) \| null}` → `201 {id, status:"active", derived_strategy_version_id: uuid \| null, warnings: string[]}`。按 I1–I7 校验，可能返回 `STRATEGY_VERSION_NOT_RUNNABLE`、`STRATEGY_HORIZON_MISMATCH`、`STRATEGY_PARAM_OUT_OF_RANGE`、`ENTITLEMENT_LIMIT_REACHED`、`INSTANCE_SCOPE_INVALID`。周期分类判定不适合或画像低于卡片 `fit` 下限时正常 201，`warnings[]` 给出中文说明（v0.2.5：`fit_ack` 作废）；画像相关字段未填写时不给画像提示；画像不匹配不降低后续建议的 `confidence`（v0.2.6，T006e）；`risk_level: high` 的模板也无需确认字段。创建的实例 `origin="user"`（v0.2.7）。v0.2.8：`scope="security"` 且证券为 ETF → `422 INSTANCE_SCOPE_INVALID{scope, security_code, security_type:"etf", issue:"security_type_not_supported"}`；代码不在证券主数据中 → `422 INSTANCE_SCOPE_INVALID{scope, security_code, issue:"unknown_security"}`（v0.2.8 补充；§6.0A 第 8 条） |
| GET/PATCH | `/strategy-instances/{id}` 🔒 | GET → `StrategyInstance`（§5.1，v0.2.7）；他人或不存在的 → `404 NOT_FOUND`。PATCH `{param_overrides?, budget_amount?}`；改参会生成新的派生版本；archived 实例 → `409 IMMUTABLE_RESOURCE`（v0.2.7） |
| POST | `/strategy-instances/{id}/confirm` · `/pause` · `/resume` · `/archive` 🔒 | 见 §6.0A（v0.2.7）：→ `200 StrategyInstance`；目标态即当前态时返回 200（幂等）；非法 → `409 INVALID_STATE_TRANSITION{from, to, allowed}`；版本不可运行 → `409 STRATEGY_VERSION_NOT_RUNNABLE{lifecycle}` |
| GET | `/strategy-instances/{id}/events` 🔒 | §1.2 分页，`at desc, id desc` → 元素 `{id, kind: instance_event_kind, from_status: instance_status \| null, to_status: instance_status \| null, actor: "user" \| "system", reason_code: reason_code \| null, note: string \| null, detail: object \| null, at: string(datetime)}`（v0.2.7）。`created` 的 `from_status` 为 `null`；`params_changed` 两个状态都为 `null`，`detail` 中给出 `{derived_strategy_version_id}` |
| GET | `/restrictions` 🔒 | 查询 `kind?`、`target_type?`、`limit`、`cursor`，默认只返回本人 `removed_at=null` 的记录，按 `created_at desc, id desc` 使用 §1.2 游标分页。响应为 `{items: Restriction[], next_cursor, gaps: Gap[]}`，其中 `gaps` 在响应顶层，过期记录仍在 `items` 中。 |
| POST | `/restrictions` 🔒 | 请求体 `{kind: "blocklist"\|"cooling_off"\|"mute", target_type: "security"\|"strategy"\|"instance", target_id: string, until: string(datetime) \| null, reason: string \| null}`，不接受 `user_id`。`201` 返回 `{id, kind, target_type, target_id, name: string \| null, until, reason, created_at, removed_at: string(datetime) \| null, status: "active"\|"expired"\|"removed", gaps: Gap[]}`，`gaps` 位于响应顶层。创建类 POST 按 §1.3 接受 `Idempotency-Key`，幂等按本人隔离，scope=`restrictions:create`。 |
| DELETE | `/restrictions/{id}` 🔒 | 本人记录首次删除与重复删除在成功分支均返回 `200`。响应为 `{id, kind, target_type, target_id, name: string \| null, until, reason, created_at, removed_at: string(datetime), status:"removed", recheck:{released_reason_ids: uuid[], remaining_reason_ids: uuid[]}, gaps: Gap[]}`；重复 DELETE 使用首次删除的原 `removed_at`，不新增删除或原因状态事件，`recheck` 两数组均为空。首次删除在同一事务内完成关联原因重查，语义见本节下文。待 #865 合入后生效：首次删除在写入前、重复删除在回放原结果前都须通过范围复核，范围发现预算耗尽时返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`。 |
| GET/PUT | `/risk-controls` 🔒 | `[{control: risk_control, enabled: boolean, params: object, source: "system"\|"user"}]`；可能返回 `422 RISK_CONTROL_INVALID_PARAMS` |
| DELETE | `/risk-controls/{control}` 🔒 | **新增（v0.2.9 内，T-A52）**。清除**本人**该 control 的用户覆盖，恢复继承（`scope='user'` 行置 `override_active=false`；不是删除配置本身，六项控制恒存在）；返回 `200 list[RiskSetting]`（六项，与 PUT 同形）。幂等：无本人覆盖时重复清除 → 200、状态不变、不追加历史/审计。未知 `control` → `404 NOT_FOUND`；以任何变体形状（`?scope=`、body 目标等）试图触达 system 行 → `404`（本接口只寻址本人 user 行，不提供 403 探测面）。语义、存储、审计、负例与 T63 验收见 §7.11.2 T-A52 裁定 |
| GET | `/risk-controls/events` 🔒 | 风控事件（v0.2.7 定义）。`?status=active\|cleared&control=&security_code=&since=`，§1.2 分页（`triggered_at desc, id desc`）→ 元素 `RiskEvent = RiskFlag & {id: uuid, security_code: string \| null, name: string \| null, status: "active" \| "cleared", triggered_at: string(datetime), cleared_at: string(datetime) \| null, suggestion_id: uuid \| null, evidence: Evidence[]}`。`/today.risk_flags` 中的每一条都对应一条 `status=active` 的风控事件（由 `risk_event_id` 关联） |

`Restriction` 的字段投影与校验如下。

本节的 `Gap` 沿用 §1.1 的 `{key: string, reason: gap_reason, message: string}`，只出现在响应顶层的 `gaps`。

- `name` 是目标显示名。证券取证券主数据简称，策略取本人可见策略名称，实例取该实例当前生效版本（`derived_strategy_version_id` 非空时取它，否则 `strategy_version_id`）所属策略的名称，与 `StrategyInstance.strategy_name` 同值；实例本身没有独立显示名，`StrategyInstance.name` 为证券简称，不用于此处。缺少名称来源时保留 `target_id`、返回 `name:null`，并在响应顶层 `gaps` 给出 `reason="no_source"`，不伪造名称。依据：`docs/contracts/T-A209-market-wiring.md §4` 的目标名称缺口约定。未验证具体 gap 的 `key` 与文案。
- `status` 是派生字段，不落库。`removed_at` 非空时为 `removed`。否则 `until` 非空且 `until <=` 服务端当前时刻时为 `expired`，其余为 `active`。删除优先于到期。GET 默认排除 `removed`，因此列表只会出现 `active` 或 `expired`。依据：T-A209 §4 草案的派生状态约定，现已在本节定稿。
- `target_type="security"` 要求 `target_id` 是证券主数据中的代码。未知证券、不存在的策略或不可见策略、不存在或不属于本人的实例，统一返回 `404 NOT_FOUND`，不暴露是否存在。`strategy` 的可见性与 `GET /strategies` 相同：`strategies.owner_user_id` 为空（内置/公共）或等于本人（判定函数 `app.api.v1.strategy_cards.visible`），`instance` 按 `user_id` 归属判断。证券的公开主数据不要求本人行情证书。`target_type` 或 `kind` 取值非法返回 `400 VALIDATION_ERROR`。依据：§4 `NOT_FOUND` 的隐私规则、T-A209 §4 的“目标不可见/不存在同 404”约定。未知证券的专门验收未验证。
- `kind="cooling_off"` 必须提供带时区的 `until`，且严格晚于服务端当前时刻。缺失或 `until <= now` 均返回 `400 VALIDATION_ERROR`，`details.fields` 至少包含 `{field:"until", issue:"required_for_kind"}` 或 `{field:"until", issue:"must_be_future"}`。`blocklist` 与 `mute` 的 `until` 可为 `null`，非空值不因已过期而拒绝，过期状态由上述 `status` 规则派生。依据：T-A209 §4 “冷静期须未来”的草案约定与 R330 架构师裁定。错误 `issue` 文案未有既有实现依据，标记为未验证。
- 限制对候选的历史命中判定只按 PIT 规则。候选 `content.created_at` 必须落在 `[restriction.created_at, restriction.removed_at)`，其中 `removed_at=null` 视为无上界；同时要求 `until=null` 或 `content.created_at < until`。服务端当前时刻用于实时 `status` 展示和创建时 `cooling_off.until` 的未来校验，不能用当前时刻或当前删除状态改写历史候选。依据：R330 架构师审定行、T-A209 §4 的“没有前视、历史使用原创建/删除时间”。主线 `write_candidate` 已按此口径筛选限制（`created_at <= content.created_at`，`removed_at` 为空或 `> content.created_at`，`until` 为空或 `content.created_at < until`，并按 security / instance / strategy 目标匹配），候选入库的 `created_at` 取 `content.created_at`。
- **RS-03 同批归档**：手工 POST 和 RC1 自动产生的冷静期写入同一限制表。归档先收齐本批限制，按同一用户、目标匹配、候选创建时命中且锁后复核仍有效取交集，再为本批非沿用且仍有效的非终态候选挂 `COOLING_OFF` 或刷新已有原因，然后计算首版建议指纹（§5.2）。截止取全部有效限制中最晚的 `until`，任一无限期即为 `null`，并同步 `release_condition.at` 和 `next_check_at`（`signals/service.py:attach_cooling_to_candidates/_refresh_cooling_deadline`）。
- 客户端遇到响应中的未知 `kind` 或 `status` 必须保留原值并显示“未知”，不得让列表解析失败。请求中的未知 `kind` 仍按 `400 VALIDATION_ERROR` 处理。依据：T-F68 的 `labelOf` 兜底约定和 R330“前端未知枚举兜底”要求。现有前端验收未覆盖服务端未来枚举。
- `POST` 的幂等键按 `(auth.user_id, "restrictions:create")` 隔离（Redis 键 `idem:{user_id}:restrictions:create:{sha256(key)}`）。24 小时内同键同体返回首次 `201`（包括同一 `gaps`），同键异体或首个请求仍在处理中返回 `409 IDEMPOTENCY_CONFLICT`，失败不缓存，不得因重试生成第二条限制；未带 `Idempotency-Key` 时不做幂等。依据：§1.3 通用幂等规则与 R330 架构师审定行。后端已接入（`restrictions.py:create_restriction` → `app.common.idempotency.run`，G-ARCH-575-576 追加 4）。
- DELETE 的 `recheck` 不是占位结构。首次删除与重查必须在同一事务中执行，并先用 `SELECT candidate_signals ... FOR UPDATE` 锁定本人且命中该限制目标的候选，再用 `SELECT non_executable_reasons ... FOR UPDATE` 按 `non_executable_reasons.signal_id` 关联这些候选并锁定待判断原因。依据 `src/backend/app/db/tables/signals.py` 的现有列，`target_type="security"` 时候选条件为 `candidate_signals.security_code = target_id`；`target_type="strategy"` 时通过 `candidate_signals.strategy_version_id = strategy_versions.id` 且 `strategy_versions.strategy_id = target_id`；`target_type="instance"` 时为 `candidate_signals.instance_id = target_id`。三类均再限制同一用户的 `non_executable_reasons.code` 为被删 `kind` 对应的 `BLOCKLISTED`、`USER_MUTED` 或 `COOLING_OFF`，并按该候选的 PIT 时间判定命中。当前 schema 未有 `restriction_id`，不得凭空添加关联列；现有实现未新增该列，按原因码与候选目标关联，并在 `non_executable_reasons.release_evidence.restriction_id` 留证。
- 主线 `api/v1/restrictions.py:delete_restriction` 先取本人事务级 advisory 锁，再对 `user_restrictions` 行 `FOR UPDATE`。重复删除回放原 `removed_at`，`recheck` 两数组为空且不重查。首次删除在同一事务内调用 `signals/service.py:recheck_restriction`，传入 `at=removed_at`，先锁候选再锁原因，候选 PIT 时点取 `candidate_signals.created_at`（入库自 `content.created_at`）。隔离 PG 用例见 `test_tt127_restrictions_e2e.py:test_concurrent_delete_rechecks_and_empty_state_are_http_visible`。
- `recheck_restriction` 按原因码判断其他限制是否仍阻断候选。
  - `BLOCKLISTED`、`USER_MUTED` 走 `covered_by_other_restriction`。在同一用户其他未删除（`removed_at=null`）、同类且目标匹配的限制中，按候选 PIT 判断 `created_at <= content.created_at` 且 `until` 为空或 `content.created_at < until`。命中时原因保持 `active`，列入 `remaining_reason_ids`。`until` 无须晚于本次重查时刻。
  - `COOLING_OFF`（`kind=cooling_off`）走 `active_cooling` → `cooling_matches`。同一用户的其他冷静期须在候选创建时命中，且在本次 DELETE 重查时刻 `at` 仍有效，即 `removed_at` 为空或 `> at`，且 `until` 为空或 `> at`。候选仍在 `active_cooling` 的结果中时，调用 `_refresh_cooling_deadline`，以 `_last_until` 汇总仍有效冷静期的最晚 `until`（任一 `until` 为空则汇总为空），在 `release_condition.at` 变化时一并更新该字段和 `next_check_at`。原因保持 `active`，列入 `remaining_reason_ids`。删除较长或无限期限制可缩短截止。若其他冷静期仅在候选创建时命中、重查时均已到期或已删除，则解除该原因。截止等于检查时刻视为已到期，调度重查也按此边界解除（`_release_due_reason`）。另一条冷静期仅在 PIT 命中、重查时已到期而由 DELETE 实际解除原因的专项测试覆盖未验证。
  - 实际解除时将 `non_executable_reasons.status` 改为 `released`，写 `released_at` 和 `released_by="system"`，并将原因 ID 列入 `released_reason_ids`。每次实际解除只插入 schema 已有字段 `reason_id/from_status/to_status/evaluated_value/at` 的 `reason_status_events`。拉黑原因的释放与保留见替身连接用例 `test_tb200_restrictions.py:test_delete_rechecks_only_associated_reason_and_releases_signal`、`test_delete_keeps_reason_when_another_valid_restriction_remains`，真实 PG 下未验证。依据为 §9 v0.2.9 验收 5、R330 架构师审定行与 T-A209 §4。
- `recheck_restriction` 按以下分支返回重查结果，重查 gap 均放在响应顶层 `gaps`，`reason="no_source"`。
  - `target_type="strategy"` 且 `target_id` 无法解析为 UUID，或 `target_type` 未知时，提前返回，两数组均为空，重查只产生一条 `key="restriction:{限制id}"` 的 gap。`message` 分别为「关联策略标识无效，无法重查」和「限制目标类型未知，无法重查」。未知目标类型见隔离 PG 用例 `test_tt127_restrictions_e2e.py:test_delete_recheck_gap_is_not_reported_as_release` 和替身连接用例 `test_tb239b_restriction_recheck.py:test_recheck_unknown_target_type_returns_gap_without_query`。无效策略 UUID 的专项测试覆盖未验证。
  - `target_type="strategy"` 且 `candidate.strategy_version_id` 不在已加载的 `strategies_by_version` 时，原因状态保持 `active`，该原因 ID 不列入两数组，只追加 `key="reason:{原因id}"`、`message` 为「关联策略版本缺失，无法重查」的 gap。专项测试覆盖未验证。
  - `candidate_by_id.get(reason.signal_id) is None` 时，原因状态保持 `active`，该原因 ID 列入 `remaining_reason_ids`，同时追加 `key="reason:{原因id}"`、`message` 为「关联候选信号缺失，无法重查」的 gap。正常路径通过 `reasons.c.signal_id.in_(candidate_ids)` 按已锁定候选的 ID 查询原因，该防御分支能否由正常 DELETE 触发未验证。
  - 无命中候选或无待判断原因时，两数组均为空，且无重查 gap。无命中候选见 `test_tb202_restrictions_pit.py:test_no_matching_candidate_leaves_other_reasons_untouched`，无待判断原因的独立响应断言未验证。

### 7.6 候选信号、不可执行原因（没有"转计划"接口）

候选信号和不可执行原因的冻结证据原文与相关快照 hash 不回写。`candidate_signals.py` 的 `signal_out()`、`reason_out()` 现行直接取行值，`created_at`、`valid_until`、`detected_at`、`released_at` 等 UTC 值经 JSON 序列化可为 `Z`。HTTP 读投影的目标口径（TZ-03 落地后生效）按 §1 将声明的公开 datetime 转为同一瞬时的 `+08:00`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/candidate-signals` 🔒 ⚖ | `?state=&security_code=&instance_id=&horizon=`，排序为 `created_at desc`。列表元素即完整的 `CandidateSignal`（与详情相同，P1 校验同样适用），§1.2 分页；“自动重评状态”由该信号 `reason_ids` 对应的 `/non-executable-reasons` 的 `status`、`released_at`、`released_by` 表示，候选仍有生效原因时保持阻断，末因解除可恢复 `drafted` 或转 `released`（§6.0）。`state` 使用下文有效态筛选后再分页 |
| GET | `/candidate-signals/{id}` 🔒 ⚖ | `CandidateSignal`（结构见下方定义与示例）。`gate_results[].gate` 是**运行时闸门名**（如 `gate_tradability`、`gate_data_fresh`），与晋级门禁枚举 `gate`（G1–G7）无关。有效态与列表同口径 |
| GET | `/candidate-signals/{id}/events` 🔒 ⚖ | 状态历史（v0.2.9 改为分页包装）：§1.2 分页 `{items, next_cursor}`，排序 `at desc, id desc`，元素 `{id, from: candidate_signal_state \| null, to: candidate_signal_state, cause: candidate_signal_event_cause, at: string(datetime)}`；信号创建时 `from` 为 `null`、`cause` 为 `executability_check`（创建时即完成首次可执行性检查，`to` 为 `open` 或 `blocked`，v0.2.9 #30）；拟定草案（→`drafted`，#30 补）、确认草案与用户忽略的 `cause` 为 `user`；末因解除恢复草案的 `cause` 为 `reason_released`。只读已写历史，GET 到期投影不追加 expiry 事件；**不返回** `detail`（含恢复配对记录） |
| POST | `/candidate-signals/{id}/dismiss` 🔒 | `{note: string \| null}` → `200 {state:"dismissed"}`。已存 `dismissed` 的重试返回原成功（即使截止已过），不追加事件；其他存储终态按原态返回 `409 INVALID_STATE_TRANSITION`；他人或不存在 → `404`。取得本人候选写锁后，以数据库检查时刻 `checked_at = max(database_now, state_changed_at)` 判定。非终态且 `valid_until` 非空并满足 `valid_until ≤ checked_at` 时返回 `409 INVALID_STATE_TRANSITION{from:"expired",to:"dismissed",allowed:[]}`，不先落库 `expired`，不写状态事件或消费标记；`valid_until > checked_at` 或为 `null` 时，以同一检查时刻执行迁移。#865@8c26fc4d 源码与同头用例已核。 |
| GET | `/non-executable-reasons` 🔒 | `?status=&signal_id=&code=`；`status` 可选 `active` `released` `all`，**默认 `active`**（`all` = 不按状态过滤，含 `obsolete`；带 `signal_ids=` 或 `suggestion_id=` 时同样默认 `active`；需要展示已解除原因时传 `status=all`，v0.2.9）；元素 `NonExecutableReason`（结构同详情）；v0.2.7 加 `released_since=`（datetime，只返回 `released_at ≥ released_since` 的原因，排序 `released_at desc, id desc`）；v0.2.3 加 `signal_ids=`（逗号分隔，≤ 100，超出 `400 VALIDATION_ERROR`）与 `suggestion_id=`（该建议卡 `candidate_signal_ids` 的全部原因）；带这两个参数之一时**不分页**，返回 `{items: [...]}`。待 #865 合入后生效：范围发现预算耗尽时返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`。 |
| GET | `/non-executable-reasons/{id}` 🔒 | `NonExecutableReason {id, signal_id, security_code, name（v0.2.9，服务端按信号联查，只读）, code: reason_code, description, evidence: Evidence[], release_condition: ReleaseCondition, status, detected_at, released_at: string \| null, release_evidence: object \| null, released_by: "system" \| "user"}`。待 #865 合入后生效：范围发现预算耗尽时返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`。 |
| POST | `/non-executable-reasons/{id}/release` 🔒 | **手动解除**，只允许 `machine_checkable=false` 的原因：`{confirm: true, note: string \| null}`；可机器判断的原因返回 `409 REASON_NOT_MANUALLY_RELEASABLE`；`BLOCKLISTED`、`USER_MUTED` 属于此类，只能通过删除 `/restrictions` 解除（v0.2.9）；`COOLING_OFF` 同样禁止手动解除，按时间或删除限制重查（§7.5）。待 #865 合入后生效：范围发现预算耗尽时返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`。 |

`GET /candidate-signals` 与 `GET /candidate-signals/{id}` 在同一事务内先为当前用户执行到期／冷静期结算（`schedule`），再投影；该结算顺序已生效（#842），入口触发惰性重查。待 #865 合入后生效：若结算耗尽范围发现预算，则在投影前返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}` 并整笔回滚，无部分写入。

**候选有效态（列表与详情）**：`candidate_signals.py:_signal_query` 以查询语句的 `statement_timestamp()` 为截止比较时刻。保留存储终态；其余候选若 `valid_until` 非空且不晚于该时刻，投影为已有枚举 `expired`；其余再应用旧版冷静期补偿投影（`legacy_cooling` 命中时为 `blocked`），最后取存储态。列表在分页前用同一有效态筛选和返回。到期投影只影响读取结果，无新增字段或到期事件。

**关联入口的时间口径（#865@90791172 源码核对）**：

| 入口 | 当前时间口径 |
|---|---|
| 候选列表与详情（`list_signals/get_signal`） | 已核，两者共用 `_signal_query` 的语句时钟。冷静期重查与旧版补偿投影经 `_read_cooling` 使用数据库实时时钟。 |
| 草案生成/确认（`plans/drafts.py:generate/confirm → candidates`） | 先校验归属、同证券/动作/`t_leg` 及运行版本，再重查预算和到期原因。逐候选使用 Python UTC 当前时点，单行先比截止再判存储终态。确认先处理幂等记录与草案到期，候选截止错误可沿用 `to:"drafted"`。与 GET 的时间及终态优先级未统一，统一口径未验证。 |
| 手工解除（`candidate_signals.py:release_reason`） | 按存储终态拦截，手工解除取 Python UTC 时点。GET 已投影为 `expired` 的候选仍可能解除手工原因；有效态与 GET 统一未验证。 |
| 调度、DELETE、预算与计划关闭（`release_due_schedule_reasons/recheck_restriction/refresh_reasons/release_closed_plan_reasons`） | 冷静期调度在锁后取数据库时钟（如有调用时点则取两者较晚值）；DELETE 传 `removed_at` 给重查，预算沿用调用时点，close 另用 Python UTC 时点检查候选截止。释放原因和恢复候选分别判断。 |
| 反向冲突（`signals/service.py:write_candidate`） | 对向查询筛存储活态，没有 `valid_until` 谓词，GET 已投影到期的旧候选仍可能参与冲突。历史候选 PIT 与实时交互的统一口径未验证。 |
| 原因列表、详情及按 `signal_ids/suggestion_id` 批量读（`list_reasons/get_reason`） | 已核，共用 `_read_cooling` 惰性重查和原因投影；批量按本人关联读取、默认 `active`、不分页，`status=all` 可读历史原因。此处筛原因状态，候选到期不等同于原因解除。 |
| 候选事件与 SSE（`signal_events`、`intraday/engine.py:handoff`） | 已核，HTTP 事件只读已写历史；盘中候选 SSE 带发布时读取的存储态（§7.11.4），当前有效态取候选 HTTP 列表/详情。 |
| 聚合（`aggregates/products.py:reasons/blocks`） | 原因及草案关联读不计算候选当前有效态；统一口径未验证。 |

`CandidateSignal` 结构（v0.2.3 正式定义）：`{id: uuid, instance_id: uuid, strategy_version_id: uuid, strategy_key: string, strategy_name: string, lifecycle: lifecycle, security_code, name, horizon: horizon, state: candidate_signal_state, proposed_action: action, t_leg: t_leg \| null, score: int(0–100) \| null, confidence: {level: confidence_level, value: number(0–1)}, stops: Stops, rule_refs: RuleRef[]（非空）, evidence: Evidence[]（非空）, counter_evidence: TextWithEvidence[]（非空）, invalidation: TextWithEvidence[]（非空）, model_refs: ModelRef[], risk_flags: RiskFlag[], gate_results: [{gate: string, passed: boolean}], reason_ids: uuid[], plan_draft_ids: uuid[], valid_until: string(datetime) \| null, snapshot_id: string, feature_set_version: string, created_at: string(datetime), data_status, data_as_of, gaps}`。`data_status`、`data_as_of`、`gaps` 构成 DataStatusBlock，沿用 §1.1、§5.1 定义（`data_as_of` 键必须出现，值允许 `null`）；其余字段除标 `\| null` 外均不为 null；数组无元素时为 `[]`。纯离场策略（§5.2）的 `proposed_action` 只能是 `reduce`/`sell`。

`CandidateSignal` 示例（数值全部虚构）：
```json
{"id": "00000000-0000-4000-8000-000000000031", "instance_id": "00000000-0000-4000-8000-000000000021",
 "strategy_version_id": "00000000-0000-4000-8000-000000000011", "strategy_key": "demo_trend", "strategy_name": "示例趋势策略", "lifecycle": "published",
 "security_code": "600000.SH", "name": "示例银行", "horizon": "swing", "state": "blocked", "proposed_action": "buy", "t_leg": null,
 "score": 70, "confidence": {"level": "medium", "value": 0.55},
 "stops": {"stop_loss": "9.00", "take_profit": null, "time_stop_days": 10},
 "rule_refs": [{"rule_id": "R1", "snippet_id": null, "snippet_version": null, "role": "entry", "dimension": "technical", "passed": true, "value": "10.10", "threshold": "9.90", "evidence_ids": ["E1"]}],
 "evidence": [{"id": "E1", "key": "close", "value": "10.10", "unit": "CNY", "provider": "mairui", "endpoint": "/hsstock/history", "data_as_of": "2026-11-02T15:00:00+08:00", "fetched_at": "2026-11-02T16:40:00+08:00", "epistemic_type": "fact"}],
 "counter_evidence": [{"text": "量比偏低（示例）", "expr": "volume_ratio < 0.5", "evidence_ids": ["E1"]}],
 "invalidation": [{"text": "连续 2 日收于均线下方（示例）", "expr": "close < ma(close, ma_fast) for 2 days", "evidence_ids": ["E1"]}],
 "model_refs": [], "risk_flags": [], "gate_results": [{"gate": "gate_tradability", "passed": true}],
 "reason_ids": ["00000000-0000-4000-8000-000000000041"], "plan_draft_ids": [],
 "valid_until": "2026-11-09T15:00:00+08:00", "snapshot_id": "00000000-0000-4000-8000-000000000051",
 "feature_set_version": "fs_1", "created_at": "2026-11-02T16:45:00+08:00",
 "data_status": "fresh", "data_as_of": "2026-11-02T15:00:00+08:00", "gaps": []}
```

### 7.7 计划草案与计划（确认草案是生成计划的唯一入口）

计划草案、计划和提醒的已存证据原文与相关快照 hash 不回写。`plans/drafts.py` 现行将草案的 `created_at` 和 `expires_at`（对外为 `valid_until`）交给 JSON 序列化。`plans/service.py` 同样直接返回计划的 `created_at` 和提醒的 `triggered_at` 等行值，UTC 值可序列化为 `Z`。HTTP 读投影的目标口径（TZ-04 落地后生效）按 §1 将声明的公开 datetime 转为同一瞬时的 `+08:00`。

**T-A198：PlanDraft 字段口径**（沿用 §7.11.4 T-A40）：`max_loss_amount`、`max_loss_pct` 都必填可空；无止损且 RC1 关闭时两值为 null 并警示，总资产未知时 `max_loss_pct=null` 并保留 gap；RC1 关闭但有有效止损时继续计算。`user_context_snapshot.sector_pct` 必填可空，行业数据未接入或无法计算时为 null，零占比必须返回 `"0"`。新增快照的缺失原因放在 `user_context_snapshot.gaps`（非 null 的数组，可为 `[]`；旧快照可缺键，不能以 null 代替数组）；`reason` 为原因字符串，允许已有 `rc1_disabled`、`no_source`，不新增公共 `gap_reason` 枚举。`qty_range.lot` 沿用 §1 数量字符串规则。**当前未落地/未验证**：后端 `QuantityRange.lot` 仍为 int，类型与生成/读取投影修正归 DS-B-1115b；上述可空字段、gaps 与生成链的逐入口核验也归 DS-B-1115b，当前未验证。前端 PlanDraft 的 `max_loss_amount/max_loss_pct/sector_pct` 可空类型已由 #215（T-F48）合入；空值展示、mock 与逐入口断言的本轮验收仍未验证，后续核验归 T-F48（正式任务出处见 §9.1）。上述规则覆盖创建、列表、详情和放弃响应，逐入口验收见 §9.1。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/plan-drafts` 🔒 ⚖ | 生成草案 `{signal_ids: uuid[](≥1)}` → `201 PlanDraft`。**多个信号（v0.2.9）**：必须全部属于本人、同一 `security_code`、同一 `proposed_action`（有 `t_leg` 时 `t_leg` 也相同），否则 `400 VALIDATION_ERROR{field:"signal_ids"}`；方向相反的信号带 `STRATEGY_CONFLICT`，按下文返回 `409 SIGNAL_NOT_EXECUTABLE`；（原“来自多个实例时 `instance_id` 为 `null`”一句 v0.2.9 #30 作废：`PlanDraft` 没有 `instance_id` 字段，策略与实例经 `signal_ids` 对应的信号取得，不新增字段）；**判定顺序（#30）**：`signal_ids` 的格式与归属、同一证券、同一动作方向的校验（`400`）先于全部 `409`/`422`——进入方向校验时，请求中的信号方向不同返回 `400`；请求中的信号方向相同、但其中有信号因 `STRATEGY_CONFLICT`（对方信号不在本次请求中）处于 `blocked` 时是 `409 SIGNAL_NOT_EXECUTABLE`（#37：其他原因造成的 `blocked` 同样是 `SIGNAL_NOT_EXECUTABLE`，`STRATEGY_CONFLICT` 不是特例）；不做跨策略合成结论（plan P4）。**完整判定顺序（v0.2.9 #37，取代原“信号状态不是 `drafted`/`released` → `INVALID_STATE_TRANSITION`”一句）**：每一步对请求中的全部信号检查完，再进入下一步，返回第一个不通过的步骤；第⑤步在每条候选内先查截止再查存储终态：① 请求体格式（`signal_ids` 为非空 uuid 数组）→ `400 VALIDATION_ERROR{field:"signal_ids"}`；待 #865 合入后生效：①通过后进行范围复核，预算耗尽时在②–⑦之前返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`；② 任一信号不存在或不属于本人 → `400 VALIDATION_ERROR{fields:[{field:"signal_ids", issue:"not_found"}]}`（不返回 `404`，不区分两种情况）；③ 同一证券、同一 `proposed_action`、同一 `t_leg` → 否则 `400 VALIDATION_ERROR{field:"signal_ids"}`；④ 任一实例的运行版本或候选版本不可运行（含 `simulating`）→ `409 STRATEGY_VERSION_NOT_RUNNABLE`；⑤ 重查预算与到期原因后，按候选 ID 顺序逐行先查截止再查存储终态（`confirmed` `dismissed` `expired` `invalidated` `superseded`）→ `409 INVALID_STATE_TRANSITION{from, to:"drafted", allowed:[]}`，到期时 `from="expired"`；⑥ 任一信号为 `blocked`，或仍有 `active` 原因（含 `COOLING_OFF`，不论原因码；请求内先 `refresh_reasons`、`release_due_schedule_reasons` 释放到期预算/冷静期原因，再按刷新后的原因判定）→ `409 SIGNAL_NOT_EXECUTABLE{reason_ids}`，`reason_ids` 为请求中全部信号的 `active` 原因 id（去重，按 id 升序）；前述均未阻断时，旧冷静期补偿命中也返回该错误，携带命中的原因 ID；⑦ 没有 role ∈ {entry, exit, weakening} 且 passed = true 的规则引用（例如只有 model_refs）→ `422 PLAN_REQUIRES_EXPLAINABLE_SIGNAL`。可以拟定草案的信号状态为 `open`、`released`、`drafted`（`drafted` 即“重新生成”） |
| GET | `/plan-drafts` 🔒 · `/plan-drafts/{id}` 🔒 | `PlanDraft {id, status: plan_draft_status, signal_ids, security_code, name, action, qty_range: {min: string(decimal), max: string(decimal), lot: string(decimal)}, price_range: {low, high}, stops: Stops, max_loss_amount: string(decimal) \| null, max_loss_pct: string(decimal) \| null, fee_estimate: {amount, epistemic_type}, user_context_snapshot: {holding_qty, sellable_qty, cash, sector_pct: string(decimal) \| null, gaps?: [{key: string, reason: string}]}, risk_flags: RiskFlag[], judgment_checklist: [{id, question, required: boolean}], valid_until, market_rule_version_id, created_at: string(datetime)（v0.2.7）}`，其中金额非空值均为 `string(decimal)`，不得用 JSON number；最大亏损与行业占比的可空规则见本节 T-A198 补充。`qty_range`（v0.2.9 写明）：`lot` 为必填非空 `string(decimal)`，表示正整数股数的买入递增单位（主板、创业板、ETF `"100"`；科创板 `"1"`，不是 JSON number），`min` 不低于起买量（科创板 200），取值来自草案的 `market_rule_version_id`（plan 2.5.8）。列表 `?status=`（可多值，默认全部）`&security_code=&signal_id=`，§1.2 分页（`created_at desc, id desc`）。`stale` 或 `expired` 的草案不能修改；“重新生成”就是用原草案的 `signal_ids` 再调 `POST /plan-drafts`，生成一份新草案，原草案保持不变，两者之间不建关联（v0.2.7） |
| POST | `/plan-drafts/{id}/confirm` 🔒 ⚖ | `{checklist_answers: [{id, answer: "yes"\|"no"\|"unsure", note?}], risk_ack: true, chosen_qty: string(decimal), chosen_price: string(decimal), deviation_ack: boolean}` → `201 {plan_id, plan_version_no: 1}`。可能返回：必答项缺失 → `422 CHECKLIST_INCOMPLETE{missing}`；`risk_ack` 不为 true → `422 RISK_ACK_REQUIRED`；数量或价格超出区间且未确认偏离 → `422 DEVIATION_ACK_REQUIRED{fields}`；草案状态为 stale/expired → `409 PLAN_DRAFT_STALE`。**整手校验（v0.2.9）**：按草案的 `market_rule_version_id`，买入/加仓要求 `chosen_qty ≥ 起买量` 且符合递增单位；卖出/减仓要求 `chosen_qty ≤ sellable_qty`，不足一手的零股只能连同全部余量一次卖出【以交易所规则为准】；不满足 → `400 VALIDATION_ERROR{fields:[{field:"chosen_qty", issue:"lot_rule", min_buy, step}]}`（v0.2.9 #30：`min_buy`、`step` 放在 `fields[]` 元素中，与 §4 通用结构一致，`details` 顶层不重复；卖出方向的 `min_buy` 表示最小卖出申报量。卖出合法当且仅当 `chosen_qty = sellable_qty`，或 `chosen_qty ≤ sellable_qty`、`chosen_qty ≥ min_buy` 且 `chosen_qty − min_buy` 是 `step` 的整数倍；主板、创业板、ETF 为 `min_buy=100, step=100`，科创板为 `min_buy=200, step=1`，即科创板可卖余量不足 200 股时只能一次全部卖出【以交易所规则为准；T-R10 已核对，与规则一致（v0.2.9 内，T-T25），plan 2.13 交易单位行、第 9 节问题 86】），`deviation_ack` 不能绕过。待 #865 合入后生效：请求体格式校验通过后，范围发现先读取本人草案（不存在或不属于本人可在此返回 `404 NOT_FOUND`），范围发现预算耗尽时返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`，复核通过后才再次取出本人草案并处理重复确认、清单和偏离等校验。 |
| POST | `/plan-drafts/{id}/discard` 🔒 | `{}` → `200 PlanDraft`（`status="discarded"`，T-A198 明确完整响应）（v0.2.9 删除 `note`：草案正文不可变、无处存放，隐私从严；旧客户端发来的 `note` 被忽略，不报 400） |
| GET | `/plans` 🔒 · `/plans/{id}` 🔒 | 操作计划（结构见 §7.7B，v0.2.9 #30 定稿）：列表 `?status=`（可多值，取 `plan_status`；**默认 `active,triggered`**；`all` = 不按状态过滤）`&security_code=&origin=&account_id=`，§1.2 分页，排序 `created_at desc, id desc`，元素 `PlanSummary`；详情 `Plan`；他人的或不存在 → `404` |
| POST | `/plans` 🔒 | 用户**手工**创建（`origin` 由服务端写为 `"manual"`），不能引用候选信号；请求体与校验见 §7.7B → `201 Plan`；支持 `Idempotency-Key`。待 #865 合入后生效：请求体校验通过并进入创建事务后进行范围复核，预算耗尽时在证券、账户等业务校验之前返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`。 |
| GET | `/plans/{id}/versions` 🔒 · `/plans/{id}/versions/{version_no}` 🔒 | 版本历史（§1.2 分页，排序 `version_no desc`，元素 `PlanVersion`）与单个版本，只读（v0.2.9 #30） |
| POST | `/plans/{id}/versions` 🔒 | 修改计划，生成新版本（`base_version_no` 乐观锁，`change_reason` 必填）→ `201 Plan`；支持 `Idempotency-Key`；见 §7.7B。待 #865 合入后生效：范围发现预算耗尽时的 503 判定顺序见 §7.7B。 |
| POST | `/plans/{id}/close` 🔒 | `{status: "done"\|"cancelled", note: string(≤200) \| null}` → `200 Plan`（#30）；会触发 `SAME_DIRECTION_PLAN_EXISTS` 的解除检查（§7.7B）；已是终态 → `409 INVALID_STATE_TRANSITION{from, to, allowed:[]}`。待 #865 合入后生效：范围发现中先查询本人计划（不存在或不属于本人可在此返回 `404 NOT_FOUND`），范围发现预算耗尽时返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`，终态 `409` 在复核通过后判定。 |
| PUT/PATCH/DELETE | `/plans/{id}`、`/plans/{id}/versions/{version_no}` | 不提供 → `405`，带 `Allow` 头（计划与版本不可删除、不可原地修改，#30） |

**T-M1206-CD-03 草案恢复**：确认沿用 `plans/drafts.py:candidates` 的候选检查顺序，冷静期仍阻断时返回 `409 SIGNAL_NOT_EXECUTABLE{reason_ids}`。同一草案的确认重试先查原确认记录，同载荷返回同一个计划，异载荷返回 `409 IDEMPOTENCY_CONFLICT`。未确认的草案先判自身状态与截止，过期按 `PLAN_DRAFT_STALE` 处理，再检查关联候选（§7.6）。末因解除按 §6.0 恢复原绑定后，可用原草案 ID 确认，恢复事务本身生成零计划。

### 7.7A 研究候选（v0.2.9 内，T-A11；plan 2.4 能力 2“研究候选卡”、3.1、3.3）
约定：只返回本人的候选（他人的或不存在的 id 一律 `404 NOT_FOUND`）；头表只有 `status` 与当前版本会变，版本（`CandidateVersion`）不可变，修改即新建版本；**没有删除接口**（放弃用 `decision=drop`，物理删除只随账号数据删除，plan 7.3），也没有 `PUT`/`PATCH`/`DELETE`（→ `405 METHOD_NOT_ALLOWED`）；本版不开放独立的 `/claims` 接口；研究候选没有通知与 SSE 事件（前端在本人写操作后自行刷新）；所有端点标 ⚖（输出含系统规则结果，§1.3）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/candidates` 🔒 ⚖ | `?status=`（可多值，逗号分隔；默认 `researching,watching,planned`，即不含 `dropped`；`status=all` 不按状态过滤）`&security_code=&origin=&suggestion_id=`；§1.2 分页，排序 `created_at desc, id desc`；元素 `ResearchCandidateSummary`；枚举值非法 → `400 VALIDATION_ERROR` |
| POST | `/candidates` 🔒 ⚖ | 新建候选并生成第 1 版（支持 `Idempotency-Key`）：`{origin: "manual" \| "from_stock" \| "suggestion", security_code: string \| null, suggestion_id: uuid \| null, thesis: string \| null, conditions_to_hold: CandidateConditionInput[]}`（可为 `[]`）→ `201 ResearchCandidate`，`status="researching"`，第 1 版 `decision=null`。校验见下 |
| GET | `/candidates/{id}` 🔒 ⚖ | `ResearchCandidate`（含完整的当前版本） |
| GET | `/candidates/{id}/versions` 🔒 ⚖ | 版本历史：§1.2 分页，排序 `version_no desc`，元素为完整的 `CandidateVersion` |
| GET | `/candidates/{id}/versions/{version_no}` 🔒 ⚖ | 单个版本，内容是该版本创建时的快照（回看不读最新数据）；`version_no` 不存在 → `404 NOT_FOUND` |
| POST | `/candidates/{id}/versions` 🔒 ⚖ | 新建版本（修改研究内容、做决定，或二者同时）：`{base_version_no: int, thesis: string \| null, conditions_to_hold: CandidateConditionInput[], decision: candidate_decision \| null, decision_reason: string \| null}` → `201 ResearchCandidate`。整体替换：未改的内容也要带上；支持 `Idempotency-Key` |

**`POST /candidates` 的校验（按顺序）**：
1. 请求体 → `400 VALIDATION_ERROR{fields:[{field, issue}]}`：`origin="strategy_screen"` → `issue:"not_supported"`（`/factor/screen` 本版未定义，plan 第 9 节问题 69）；`manual`、`from_stock` 时 `security_code` 必填、`suggestion_id` 必须为 `null`；`suggestion` 时 `suggestion_id` 必填，`security_code` 可为 `null`（取建议的证券），非 `null` 时须与建议一致，否则 `issue:"mismatch"`；`thesis` 去首尾空白后 1–2000 字（空串按 `null`）；`conditions_to_hold` 至多 10 条，每条规则见 `CandidateConditionInput`。
2. 证券：代码不在证券主数据中 → `400{field:"security_code", issue:"unknown_security"}`；`security_type` 为 `etf` 或 `index` → `400{field:"security_code", issue:"security_type_not_supported"}`（plan 第 9 节问题 70）。
3. 来源建议不存在或不属于本人 → `400{field:"suggestion_id", issue:"not_found"}`（两种情况响应相同，不泄露他人数据）；任何状态的本人建议都可引用。
4. 重复：本人同一证券已有 `researching` 或 `watching` 的候选 → `409 CONFLICT{field:"security_code", existing_id}`（库中部分唯一索引保证并发时只有一个成功；`dropped`、`planned` 的不算；plan 第 9 节问题 66）。

**`POST /candidates/{id}/versions` 的校验（按顺序）**：① 请求体 → `400`：`decision` 非 `null` 时 `decision_reason` 必填（去首尾空白后 1–200 字，自由文本，plan 第 9 节问题 68），`decision` 为 `null` 时 `decision_reason` 必须为 `null`（否则 `issue:"not_allowed"`）；② 候选不属于本人 → `404`；③ 状态为 `dropped` 或 `planned` → `409 INVALID_STATE_TRANSITION{from, to, allowed: []}`（`to` 为 `decision` 对应的状态，`decision=null` 时等于 `from`）；④ `base_version_no` 不是当前版本号 → `409 VERSION_CONFLICT{current_version_no}`。决定与当前状态相同（如 `watching` 时 `decision=watch`）→ `201`，只新增版本、状态不变。

**结构**：
- `CandidateConditionInput`：`{text: string（1–200 字）, verify_by: string(date) \| null, verify_method: string（1–200 字） \| null, confidence: confidence_level \| null}`；`verify_by` 与 `verify_method` 至少填一个（plan 3.1：假设须有验证方式或验证日期），否则 `400{field:"conditions_to_hold[i]", issue:"verification_required"}`。
- `CandidateCondition` = `CandidateConditionInput & {epistemic_type: "hypothesis"}`（固定为 `hypothesis`，用户不能选）。
- `CandidateFact` = `TextWithEvidence & {epistemic_type: "fact" \| "estimate", source_kind: source_kind}`。
- `FitAssessment`：`{profile_filled: boolean, holdings_available: boolean, hints: HorizonHint[], warnings: TextWithEvidence[]}`。只读**本人**画像、本人持仓与本人风控设置：`hints` 与 `/horizon-assessments` 同规则（画像已填写且不满足才出）；`warnings` 是本人已持有该证券或同行业证券时，对照本人风控上限（RC2 `position_cap`、RC4 `sector_concentration`）的提示。画像未填写 → `profile_filled=false`、`hints=[]`；未导入持仓 → `holdings_available=false`，不出持仓类提示。只作提示，不阻止任何操作、不影响状态。
- `CandidateVersion`：`{id: uuid, candidate_id: uuid, version_no: int（从 1 起）, security_code, name（生成时的简称）, thesis: string \| null（用户填写）, reasons: CandidateFact[]（系统生成：满足了哪些规则）, conditions_to_hold: CandidateCondition[]（用户填写）, counter_evidence: CandidateFact[]（系统生成：不满足的规则与风险因子）, fit_assessment: FitAssessment, decision: candidate_decision \| null, decision_reason: string \| null, snapshot_id: string \| null, evidence: Evidence[], data_status, data_as_of, gaps（DataStatusBlock）, created_at}`。`reasons`、`counter_evidence` 的 `evidence_ids` 都能在本版本的 `evidence[]` 中找到。T-A198：`snapshot_id` 必填可空；历史版本未存快照时为 null，不造 ID；非空值仍为字符串，版本内容按原存档投影，不读取最新数据补齐。覆盖嵌套当前版本及版本历史的五个入口，见 §9.1。
- `ResearchCandidate`：`{id: uuid, security_code, name（当前简称）, security_type: security_type, origin: research_candidate_origin, strategy_run_id: uuid \| null（本版恒为 null）, suggestion_id: uuid \| null, status: research_candidate_status, plan_ids: uuid[]（本人 `candidate_id` 指向本候选的操作计划；本版恒为 []）, version_count: int, current_version: CandidateVersion, created_at}`。
- `ResearchCandidateSummary`：`{id, security_code, name, origin: research_candidate_origin, status: research_candidate_status, suggestion_id: uuid \| null, current_version_no: int, decision: candidate_decision \| null（当前版本的决定）, last_version_at: string(datetime)（当前版本的创建时间；头表没有 updated_at）, created_at}`。

**系统生成的内容**（`reasons`、`counter_evidence`、`fit_assessment`）：
- 每次新建版本时由服务端按当时数据生成一次，写入该版本的快照（`data_snapshots.purpose='candidate'`，带本人 `user_id` 和所用证书的 `licence_id`），之后不刷新；要看最新情况就新建版本。
- `origin=suggestion`：`reasons` 取来源建议各策略结论（`strategies[]`）的 `reasons`，`counter_evidence` 取各策略结论的 `counter_evidence` 与建议的 `risk_flags`，原文与证据照抄（与 `CandidateSignal.counter_evidence` 同构）。`manual`、`from_stock`：`reasons=[]`，`counter_evidence` 只列证券风险因子（`risk_flag`、停牌、退市整理）。两者都可以为 `[]`，为空时前端显示固定文字“系统未列出反证，不代表没有风险”。
- 只用本人证书取得的数据和证券公开主数据；本人证书不可用时按 §1.1 降级（`data_status`），**不用他人证书的数据补齐**。
- 这些内容若以 `claims` + `claim_links`（`target_type=candidate_version`，`role` 为 `reason`/`counter`/`risk`）存储，`claims.user_id` 一律为本人（不用 `user_id=null` 的“系统 claim”），是否系统生成看 `source_kind`；随账号数据删除（plan 3.3、7.3）。

**关联**：入口——建议详情 → `origin=suggestion`；个股页 → `from_stock`；候选信号详情 → `from_stock`（不记录来源信号，plan 第 9 节问题 69）；研究候选页手工新建 → `manual`；本版没有策略筛选入口。反查——建议详情用 `GET /candidates?suggestion_id=`，个股页与候选信号详情用 `?security_code=`；`Suggestion`、`CandidateSignal` 不加字段。计划——研究候选**不能**直接生成计划草案（`POST /plan-drafts` 仍只收 `signal_ids`）；`planned` 由系统在本人创建 `candidate_id` 指向该候选的操作计划时写入，`/plans` 结构未定（plan 第 9 节问题 59），本版实际不会出现 `planned`，前端仍要能显示。

**v0.2.9 #30 补充（T-F23 待定 1–7 裁定）**：① `origin=suggestion`：建议不存在或不属于本人 → `400 VALIDATION_ERROR{fields:[{field:"suggestion_id", issue:"not_found"}]}`；建议本人可见但 `security_code` 不同 → `{field:"security_code", issue:"mismatch"}`；② 从建议复制的 `reasons`、`counter_evidence` 每条 `epistemic_type="fact"`、`source_kind="system_calc"`，按 `(text, expr)` 去重，保留首次出现的位置，`evidence_ids` 取并集；③ `fit_assessment.hints` 由服务端生成（规则同 `/horizon-assessments`），mock 可简化但不得由前端拼接；④ 本版状态仍不会出现 `planned`，`plan_ids=[]`（§7.7B 不改变此条）；⑤ `POST /candidates/{id}/versions` 同样支持 `Idempotency-Key`，语义与创建相同（24 小时内同键同体返回首次结果，同键异体 → `409 IDEMPOTENCY_CONFLICT`）；⑥ 本人证书不可用（含被管理员暂停、冷却）时照常按缓存生成，`data_status="stale"`，`gaps` 含 `{key:"data_licence", reason:"data_licence_unavailable"}`，不报错；⑦ 入口反查（建议详情、个股页）用默认状态（不含 `dropped`），放弃后同一证券可以再次加入。

### 7.7B 操作计划与提醒的结构（v0.2.9 内，#30 前端待定裁定；plan 第 9 节问题 59、80–83）

**计划状态机**（`plan_status`）：`POST /plans` 与确认草案生成的计划为 `active`；当前版本的任一条件（`trigger` 或 `invalidation`）被判定满足 → `triggered`（系统写入，同时生成 `origin=plan_condition` 的提醒，并发 SSE `plan_triggered`）；`triggered` 时新建版本 → 回到 `active`（新版本的条件重新布防）；`active`/`triggered` 经 `close` → `done` 或 `cancelled`（终态）。系统**不会**自动关闭计划，失效条件满足也只置 `triggered`，由用户决定（问题 80）。终态计划不能再建版本或关闭。

**关闭后的解除检查**：`plans/service.py:release_closed_plan_reasons` 在本人同证券仍有同向 `active` 或 `triggered` 计划时保留 `SAME_DIRECTION_PLAN_EXISTS`。买入/加仓为一组，卖出/减仓为一组。匹配 `plan.closed` 且没有同向未关闭计划时才解除该原因；候选仍在有效期内才执行末因恢复检查（§6.0）。

- **`PlanSummary`**：`{id: uuid, security_code, name, account_id: uuid | null, origin: plan_origin, status: plan_status, action: action, current_version_no: int, plan_draft_id: uuid | null（`origin=plan_draft` 时为来源草案）, candidate_id: uuid | null（本版恒为 null，§7.7A）, triggered_at: string(datetime) | null（最近一次进入 `triggered` 的时刻；回到 `active` 后为 null）, created_at, updated_at}`
- **`Plan`** = `PlanSummary` + `{current_version: PlanVersion, version_count: int, pending_triggers: [{condition_id: uuid, condition_kind: plan_condition_kind, condition_text: string, triggered_at, alert_id: uuid | null, evidence_ids: string[]}], evidence: Evidence[]}`；`pending_triggers` 为当前版本中已满足、尚未因新建版本或关闭而清空的条件（与 `/today` 的 `TodayPlanTrigger` 同源，字段同名同义），`evidence_ids` 指向本对象的 `evidence`。
- **`PlanVersion`**（不可变）：`{plan_id, version_no: int, action: action, qty: string(decimal) | null, price: string(decimal) | null, size_pct_of_assets: string(decimal) | null, max_loss_amount: string(decimal) | null, stops: Stops | null, rationale: string, risks: string | null, review_date: string(date) | null, conditions: PlanCondition[], change_reason: string | null（第 1 版为 null）, checklist_answers: [{id, question, answer, note}]（确认草案时的回答；手工计划为 []）, snapshot_id: string | null, created_at}`
- **`PlanCondition`**：`{id: uuid, kind: plan_condition_kind, type: plan_condition_type, params: object, description: string(1–200), epistemic_type: "hypothesis"}`；`params`：`price_above`/`price_below` → `{price: string(decimal)}`；`pct_change` → `{pct: string(decimal)（带符号，相对前收盘）}`；`date` → `{on: string(date)}`；`custom` → `{}`（只作文字记录，不自动判定）。`description` 是 `TodayPlanTrigger.condition_text` 的来源。
- **条件判定口径（T-A29，P2N-07）**：
  1. 价格一律用不复权最新价，须在 `stale_threshold_s` 内；缺价、过期、停牌 → 本次不判，记 unknown + gap，不触发。
  2. `price_above`：`last ≥ price` 触发；`price_below`：`last ≤ price` 触发（**等于阈值算触发**）。
  3. `pct_change`：`chg = (last / prev_close − 1) × 100`，Decimal 计算，ROUND_HALF_UP 保留 4 位后再比较；`pct > 0` 时 `chg ≥ pct` 触发，`pct < 0` 时 `chg ≤ pct` 触发（等号算触发）；`prev_close` 取行情自带的昨收（不复权），缺失 → unknown + gap `prev_close`。`pct = 0` 方向不明 → 写入时 `400 invalid`。
  4. 每个条件在同一计划版本内**只触发一次**（边沿触发），之后不再判；新版本重新布防。价格类条件**不补判**：worker 停机或缺价期间错过的穿越不回看历史价，恢复后只按当时价格判定。
  5. `date`：`on` 须 ≥ 写入当日（北京时间），否则 `400 invalid`；`on` 为交易日则当日 09:00（北京时间）触发，非交易日顺延到其后第一个交易日 09:00；交易日历缺失 → unknown + gap，不触发。**错过要补**：worker 恢复后发现已过触发时刻且未触发，立即补触发一次，`triggered_at` 记实际时刻，提醒 evidence 记 `scheduled_for`（原定时刻），不重复补发。
- **`POST /plans` 请求体**：`{security_code, account_id: uuid | null, action: action, qty?, price?, size_pct_of_assets?, max_loss_amount?, stops?, rationale: string(1–2000), risks: string(≤2000) | null, review_date: string(date) | null, conditions: [{kind, type, params, description}]（0–20 条）, candidate_id?: null}`。校验（均为 `400 VALIDATION_ERROR` 的 `fields[]`）：证券不存在 → `unknown_security`，指数 → `not_allowed`；`type` 为 `indicator`/`event` → `not_supported`；`params` 与 `type` 不符 → `invalid`；`candidate_id` 非 null → `not_supported`（本版研究候选不转计划）。同一用户同一证券已有 `active`/`triggered` 且 `action` 相同的计划 → `409 CONFLICT{field:"security_code", existing_id}`（问题 81）。
- **`POST /plans/{id}/versions` 请求体**：`{base_version_no: int, change_reason: string(1–200), …}`，其余字段同 `POST /plans`，整体替换（省略视为 null 或 []）；`security_code`、`account_id`、`origin` 不可改（带不同值 → `400 not_allowed`）。改版请求依次判定：请求体校验 `400` →（待 #865 合入后生效）范围发现预算耗尽 `503 MAINTENANCE{issue:"scope_unstable"}` → 计划不存在或不属于本人 `404` → 不可改字段有变 `400 not_allowed` → 证券、账户、条件日期等业务校验 `400` → 终态 `409 INVALID_STATE_TRANSITION{from, to: from, allowed:[]}` → `base_version_no` 不是当前版本 `409 VERSION_CONFLICT{current_version_no}`。
- **T-A198 严重度裁定**：`TodayAlert.severity` 与 `Alert.severity` 必填非空，类型为 string，仅取 §3 的 `info`、`attention`、`important`。公共枚举不加入 `warning`。**当前未落地/未验证**：后端 `plans.models.Alert` 仍含 `warning`，类型、`plans.service.alert_body`、生产/投影链及 `plans.api` 筛选统一改为 `attention`，由 DS-B-1115b 承接；前端现有枚举的类型、展示、mock 与逐入口断言由 T-F48 核验，当前未验证。Today 告警链另由 T-B178（后端）实现，当前未实现/未验证，前提见 §9.1（正式任务出处同节）。`/admin/ingest/status.alerts[].level` 和 `import_severity` 属于独立枚举，保持原值。受影响端点与逐入口验收见 §9.1。
- **`Alert`** = `TodayAlert` 的全部字段 + `{checklist: string[], snapshot_id: string | null, handled_at: string(datetime) | null（最近一次状态变更时刻）, evidence: Evidence[]}`；`evidence_ids` 指向本元素的 `evidence`。与 `/today` 不同，`/alerts` 包含 `origin=plan_condition` 的提醒（`plan_id` 非 null）。
- **`GET /alerts`**：`?status=`（可多值，取 `alert_status`；**默认 `new,read`**；`all` = 不按状态过滤）`&origin=&severity=&security_code=&plan_id=`；§1.2 分页，排序 `triggered_at desc, id desc`。`GET /alerts/{id}` → `Alert`；读取详情**不会**自动改状态。
- **`PATCH /alerts/{id}`** `{status: "read"|"checked"|"acted"|"dismissed"}` → `200 Alert`。允许的转换：`new` → `read`/`checked`/`acted`/`dismissed`；`read` → `checked`/`acted`/`dismissed`；`checked` → `acted`/`dismissed`；`acted`、`dismissed` 为终态（问题 82）。目标与当前状态相同 → `200`，不变（幂等）；其余（含回到 `new`）→ `409 INVALID_STATE_TRANSITION{from, to, allowed}`。把提醒标为 `acted` 不会生成交易或改计划。

### 7.8 建议卡、日报、提醒、复盘、通知

本节不可变对象的库存原文与快照 hash 不回写，复盘版本读取只验冻结值，不按读取时点重算，证据与数据时点取对应版本的冻结快照。下列 HTTP 读投影按各自任务落地进度，将 §1 声明的公开 datetime 转为同一瞬时的 `+08:00`。

- 建议和盘中信号的 HTTP 读投影按目标口径（TZ-03 落地后生效）转换 §1 所述公开 datetime。建议现状见 §5.2。`intraday/events.py` 的 `project()` 现行对信号的 `at` 直接调用 `isoformat()`。HTTP 响应模型对 UTC 时点可再编码为 `Z`。
- 日批与盘中建议归档按 §5.2 执行。`POST /suggestions/refresh` 的 `api/v1/suggestions.py:refresh` 使用本人已冻结输入调用 `suggestions/service.py:archive`，该路径不重新准备本批 RC1 限制。归档对新结论用 `content.created_at` 校验结论截止；沿用结论保留原输入，执行状态由 `carried_candidate` 按锁后检查时刻投影。建议列表、详情和取代链读取已存版本及冻结关联。
- 日报按目标口径（TZ-06 落地后生效），现状见 §5.3。提醒按目标口径（TZ-04 落地后生效），现状见 §7.7。
- 复盘、策略与跟踪按目标口径（TZ-05 落地后生效）。复盘外层和版本的 `created_at` 及 `timeline[].at` 现行经 `reviews/service.py` 的 `_bj_iso()` 输出 `+08:00`，版本 `data_as_of` 与证据时点仍可沿用冻结快照中的 UTC 偏移。策略实例的 `instance_out()` 直接取 `created_at` 等行值，UTC 值经 JSON 序列化可为 `Z`。
- 通知列表按目标口径（TZ-09 落地后生效）转换声明的公开 datetime。`notify/service.py` 的 `project()` 现行对 `created_at`、`updated_at`、非空 `read_at` 和 `refs[].at` 直接调用 `isoformat()`，UTC 行值可在投影中为 `+00:00`，经 HTTP 响应模型再编码时可为 `Z`。SSE 通知见 §8。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/suggestions` 🔒 ⚖ · `/suggestions/{id}` 🔒 ⚖ | 列表 `?security_code=&status=`（`status=active` 即当前卡，同一用户同一证券至多 1 张；没有 `current`，v0.2.3）元素为 `SuggestionSummary` 加 `security_code`、`name`；详情为 `Suggestion`（§5.2，内容不可变）；`/suggestions/{id}/chain` 返回取代链 |
| POST | `/suggestions/{id}/actions` 🔒 | `{kind: "viewed"\|"dismissed"\|"acted_trade_linked", trade_id: uuid \| null, note}`。**没有 `converted_to_plan`**；`draft_requested`、`draft_confirmed`、`reason_manually_released` 由服务端在相应接口里自动写入 |
| POST | `/suggestions/refresh` 🔒 ⚖ | `{security_code}`，只读缓存重算；可能返回 `409 SUGGESTION_REFRESH_TOO_FREQUENT`。**v0.2.9 内，架构师裁定（review-05d8a16 m2）**：**同步处理**，在请求内只用缓存重算，不做外部拉取，完成后再响应 → `200 {suggestion: Suggestion \| null, changed: boolean, superseded_id: string \| null, data_as_of: string(datetime)}`：新建 → `changed=true`、`superseded_id=null`；取代旧建议 → `changed=true`、`superseded_id` 为被取代那条的 id；无变化 → `changed=false`，`suggestion` 为当前有效的那条，只有当前没有任何建议时才为 `null`。错误码沿用：`409 SUGGESTION_REFRESH_TOO_FREQUENT{retry_after_s}`、`409 DATA_LICENCE_UNAVAILABLE{status}`、`503 FRESH_DATA_REQUIRED{data_as_of}`。前端以响应体为准；刷新后再 `GET /suggestions` 也允许，结果一致。缺少快照或快照行情未通过新鲜度检查时，返回 `503 FRESH_DATA_REQUIRED{data_as_of}`，缺少快照时 `data_as_of` 为 `null`。命中刷新限频返回 `409 SUGGESTION_REFRESH_TOO_FREQUENT{retry_after_s}`。待 #865 合入后生效：对已找到的快照，先完成范围复核，再检查行情新鲜度，均通过后才尝试扣限频，每次请求至多计一次；范围发现预算耗尽时返回 §4 的 `503 MAINTENANCE{issue:"scope_unstable"}`，**不扣限频**。 |
| GET | `/suggestions/{id}/tracking` 🔒 | `{t1: Stat, t5: Stat, t20: Stat}`，并附各期的价格依据 |
| GET | `/daily-reports` 🔒 ⚖ · `/daily-reports/{date}` 🔒 ⚖ | 盘后日报（不可变）。列表元素为 `{date, generated_at, regime, reconciliation_status, stock_count, reconciliation: object \| null}`，按 `date` 倒序（最新在前）。每个元素都必须有 `reconciliation` 键，值见下表。详情 `DailyReport.reconciliation` 为 §5.3 定义的对象。 |
| GET | `/signals` 🔒 ⚖ | 盘中事件流 `?security_code=&kind=&since=`：元素 `SignalEvent`（规则事件，不含动作建议），本人实例与候选引用按 §7.11.4 的首次投影冻结。图表标记不设专用端点（v0.2.3）：分时标记用本接口、日 K 标记用 `/candidate-signals`，两者都**须带 `security_code`** |
| GET/POST/PATCH/DELETE | `/alert-rules` 🔒 | 提醒规则（结构另定，不在 v0.2.9 #30 范围；前端本版不做规则页） |
| GET | `/alerts` 🔒 · `/alerts/{id}` 🔒 | 提醒触发记录（含 `origin=plan_condition`），结构、筛选与排序见 §7.7B（v0.2.9 #30） |
| PATCH | `/alerts/{id}` 🔒 | `{status}` 改处理状态，状态机见 §7.7B → `200 Alert`；`POST /alerts`、`PUT`/`DELETE /alerts/{id}` → `405`（提醒由系统生成，不可删除，#30） |
| GET/POST | `/reviews` 🔒 · `/reviews/{id}` 🔒 · `/reviews/{id}/versions` 🔒 · `/reviews/{id}/versions/{n}` 🔒 | 复盘；完整字段和判定见下文 |
| GET | `/notifications` 🔒 · `/notifications/unread-count` 🔒 · POST `/notifications/{id}/read` 🔒 · POST `/notifications/read-all` 🔒 | 通知中心：列表 `?unread=&kind=` 元素为 `Notification`；`unread-count` → `{count: int}`；`read` 与 `read-all` 均返回 `204 No Content`，幂等（已读再标不改 `read_at`，v0.2.3） |
| GET/PUT | `/notification-preferences` 🔒 · `/channels` 🔒 | 渠道与免打扰设置 |

`GET /daily-reports` 列表字段

| 字段 | 类型 | 出现要求 | 投影规则 |
|---|---|---|---|
| `items[].reconciliation` | `object \| null` | 必现 | 存档 body 缺 `reconciliation` 键或其值为 JSON `null` 时，投影为 `null`。存档有对账对象时，使用与同日 `GET /daily-reports/{date}` 相同的存档投影，形状与缺省语义同 §5.3。`status=not_imported` 仍为带 `status` 的对象。对象中的 `diff_types` 键必须出现。旧档缺 `diff_types` 时投影为 `[]`，不得当成当时无差异。 |

#### 7.8.1 复盘对象、类型与状态

复盘接口只返回当前登录用户自己的记录、计划版本和成交。资源不存在、版本不存在或属于他人时统一返回 `404 NOT_FOUND`。除另有说明，所有金额、价格、数量和比例均为十进制字符串，本节指标的百分数单位约定为 `"3.20"` 表示 3.20%，日期按北京时间。

| 对象或字段 | 类型、可空性与单位 |
|---|---|
| `DataStatusBlock` | `{data_status: data_status, data_as_of: string(datetime) \| null, gaps: Gap[]}`；时间为实际使用来源的知识时点，无来源为 `null` |
| `ReviewSummary.data_status`, `data_as_of`, `gaps`；`ReviewDetail.data_status`, `data_as_of`, `gaps`；`ReviewVersion.data_status`, `data_as_of`, `gaps` | `ReviewSummary`、`ReviewDetail`、`ReviewVersion` 三者顶层都平铺 `DataStatusBlock` 的三个字段，均必填，`gaps` 无缺口为 `[]`。`ReviewVersion` 的三字段冻结于该版本快照；`ReviewDetail` 与 `ReviewSummary` 取当前版本的值；无当前版本（历史缺版本）时为 `data_status=unavailable`、`data_as_of=null`，且 `gaps` 含 `{key:"outcome_metrics", reason:"no_source"}` |
| `Gap` | `{key: string, reason: gap_reason, message: string}`；无单位；`reason` 只能使用 §3 既有枚举 |
| `ReviewSummary.id` | `string(uuid)`，必填 |
| `ReviewSummary.plan_id` | `string(uuid) \| null`，无单位 |
| `ReviewSummary.security_code` | `string \| null`，证券代码；与 §1 证券代码格式一致 |
| `ReviewSummary.name` | `string \| null`，证券简称；`security_code` 为 `null` 时为 `null`，有代码但主数据缺失时可回退为代码 |
| `ReviewSummary.period_start`, `period_end` | `string(date)`，必填；复盘期间闭区间，`period_end` 不早于 `period_start` |
| `ReviewSummary.current_version_no` | `int \| null`，≥1，无单位；仅历史缺版本（`current_version=null`）时为 `null` |
| `ReviewSummary.created_at` | `string(datetime)`，必填 |
| `ReviewDetail.current_version` | `ReviewVersion \| null`；新建记录必有，旧数据缺版本时为 `null` |
| `ReviewDetail.timeline` | `ReviewTimelineItem[]`，按 `at` 升序；无事件为 `[]` |
| `ReviewDetail.evidence` | `Evidence[]`，证据 ID 只在本详情内解析；无证据为 `[]` |
| `ReviewVersion.id` | `string(uuid)`，必填 |
| `ReviewVersion.version_no` | `int`，≥1，无单位；同一复盘从 1 连续递增 |
| `ReviewVersion.plan_version_ids`, `trade_ids` | `string(uuid)[]`，必填；分别为本人计划版本，以及版本保存时点（`calculation_as_of`）尚未作废的本人成交 ID 快照；之后作废不改写已冻结版本的 `trade_ids`，GET 旧版本仍按快照显示这些引用，空集为 `[]` |
| `ReviewVersion.snapshot_id` | `string(uuid) \| null`；新版本应有不可变快照，历史缺快照时保留 `null` |
| `ReviewVersion.lessons` | `string \| null`，用户笔记，无单位 |
| `ReviewVersion.tags` | `string[]`，用户标签，无单位；无标签为 `[]` |
| `ReviewVersion.attribution` | `ReviewAttribution`，见下表 |
| `ReviewVersion.outcome_metrics` | `ReviewOutcomeMetrics`，四项 `Stat` 均为百分数 |
| `ReviewVersion.created_at` | `string(datetime)`，必填 |
| `ReviewTimelineItem` | `{kind: "review_version" \| "plan_version" \| "trade", at: string(datetime), resource_id: string(uuid) \| null, version_no: int \| null, evidence_ids: string[]}`；`kind` 服务端取值闭集（复盘版本保存、关联计划版本、关联成交），新增取值须先改本契约；客户端兜底见下文「线上取值与兜底」 |
| `ReviewJudgement` | `{condition_text: string, fulfilled: boolean \| null, note: string \| null}`；`fulfilled=null` 表示未知，不得解释成否定 |
| `ReviewAttribution` | `{judgement: ReviewJudgement[], execution: TextWithEvidence[], market: TextWithEvidence[]}`；三类均可为空数组 |
| `ReviewOutcomeMetrics` | `{holding_return: Stat, benchmark_return: Stat, excess_return: Stat, max_drawdown: Stat}`；值为百分数，未知为 `null` |
| `Stat.value` | `string(decimal) \| null`，百分数；未知不得写 `"0"` |
| `Stat.n` | `int`，≥0；真实有效样本数，无单位 |
| `Stat.window` | `string`，`YYYY-MM-DD/YYYY-MM-DD` 复盘窗口 |
| `Stat.small_sample` | `boolean`；`n<30` 为 `true`，`n≥30` 为 `false` |

`data_status` 沿用 §3 的 `fresh`、`stale`、`pending`、`partial`、`unavailable`，不新增复盘专用状态；`gap_reason` 完整取值为 `no_source`、`not_yet_published`、`upstream_error`、`quota_deferred`、`user_input_missing`、`data_licence_unavailable`、`not_applicable`、`suspended`。**口径定稿后**，结果期尚未结束时，指标均为 `null`，状态为 `pending`，并带 `gap_reason=not_yet_published`；**定稿前以 §7.8.4 为准（T-A225 裁定，优先于本句）**：不论结果期是否结束，四项指标只记 `outcome_metrics.<指标名>`/`no_source`，不叠加 `not_yet_published`，`data_status` 不因结果期取 `pending`，按 §3 由缺口判定。缺用户标注或实际成交时使用 `user_input_missing`，缺价格、基准或尚未定稿的计算公式时使用 `no_source`；确证停牌使用既有 `suspended`。**线上取值与兜底**：`data_status`、`gaps[].reason`、`ReviewTimelineItem.kind` 在线上都是字符串；服务端只发出上述已知值（§3 枚举或本节闭集），新增取值须先改契约。客户端类型按「已知值 ∪ string」前向兼容，收到未知值原样保留并显示“未知”，不得当作 `fresh`、无缺口或数值零。

#### 7.8.2 列表、详情与创建

- `GET /reviews?security_code=&plan_id=&limit=&cursor=` 返回 `{items: ReviewSummary[], next_cursor: string \| null}`。`security_code` 为可选字符串筛选，接受 §1 规范代码并将合法六位简写规范化为带市场后缀的代码；`plan_id` 为可选 UUID 筛选，`limit` 和 `cursor` 遵守 §1.2，服务端固定按 `created_at desc, id desc` 排序，游标不透明且绑定筛选条件。
- `GET /reviews/{id}` 返回 `ReviewDetail`。详情、时间线和证据均按本人隔离，不能通过 ID 探测他人记录。
- `POST /reviews` 请求体为 `{plan_id: string(uuid) \| null, security_code: string \| null, period_start: string(date), period_end: string(date), plan_version_ids: string(uuid)[], trade_ids: string(uuid)[], lessons: string \| null, tags: string[], judgement: ReviewJudgement[]}`。`plan_id` 与 `security_code` 至少提供一个，所有关联计划版本和成交必须属于本人且与计划、证券一致，`judgement` 只保存用户对计划条件的标注，不接受客户端提交的计算指标。
- **请求体长度上限（RV-02）**：`POST /reviews` 与 `POST /reviews/{id}/versions` 共用同一套上限（后者请求体为创建体全部字段加 `base_version_no`，见 `ReviewCreate` / `ReviewVersionCreate`）。字符串上限按 Unicode 码点计（Pydantic `Field(max_length)` 取 Python `len()`，不是字节或 UTF-16 码元）；列表上限按元素条数计。超出任一上限，或 `judgement[].condition_text` 不足 1 个码点，返回 `400 VALIDATION_ERROR`，响应体形状见 §4：`{error:{code:"VALIDATION_ERROR", message, details:{fields:[{field, issue}]}, request_id}}`。`field` 由校验错误位置去掉 `body` 前缀后以点号连接；精确 `issue` 文案及 HTTP 实测字段路径未验证（`app.common.errors` 的 `_issue` 对超长没有专用映射，回退为框架 `msg`）。（1）`judgement` ≤100 条，每条 `condition_text` 为 1–500 码点，`note` 可空、有值时 ≤1000 码点（`src/backend/app/api/v1/reviews.py` `Judgement` 与 `ReviewCreate.judgement`）。（2）`lessons` 可空、有值时 ≤5000 码点（`ReviewCreate.lessons`）。（3）`tags` ≤50 条（`ReviewCreate.tags`），单项字符串长度未另设上限。（4）`plan_version_ids` 与 `trade_ids` 各 ≤100 条（`ReviewCreate.plan_version_ids`、`trade_ids`）。
- 创建支持 §1.3 的 `Idempotency-Key`。键的作用域为“本人 + reviews”操作，24 小时内同键同体重放首次 `201`，同键异体返回 `409 IDEMPOTENCY_CONFLICT`，不得跨用户复用。成功返回 `201 ReviewDetail`，其中 `current_version_no=1` 且 `current_version` 为第 1 版。

#### 7.8.3 版本读取、创建与并发

- `GET /reviews/{id}/versions?limit=&cursor=` 返回 `{items: ReviewVersion[], next_cursor: string \| null}`，遵守 §1.2，固定按 `version_no desc` 排序。`GET /reviews/{id}/versions/{n}` 返回单个 `ReviewVersion`。
- `POST /reviews/{id}/versions` 请求体为创建体的全部字段加 `base_version_no: int`，长度上限同 §7.8.2。这是整体替换式新版本，数组空集可明确清空，不省略字段继承旧值。成功返回 `201 ReviewDetail`，其 `current_version` 为新版本，旧版本仍可读且不可变。该接口同样支持按本人 + reviews 作用域的 `Idempotency-Key`。
- `base_version_no` 必须等于当前版本号。锁定复盘后发现不相等，事务不写入新版本，返回 `409 VERSION_CONFLICT`，`details` 为 `{current_version_no: int}`。`PATCH`、`DELETE` 复盘或版本均未开放，返回既有 `405 METHOD_NOT_ALLOWED`。

#### 7.8.4 指标、证据与时点

**口径状态：未定稿。** 四项结果指标的详细定义待「实际成交复盘口径卡」批准并入库后另行修订本节；[T-R103 卡](./strategies/T-R103/review_tracking_metrics.md)（lifecycle: draft，且以模拟跟踪为主）只作参考，不是本节依据。定稿前后端对四项指标一律返回 `value=null`、`n=0`（口径未定稿不计任何样本，不按候选口径预计数），`small_sample=true`（按 n<30 规则），并在对应的 `ReviewSummary.gaps`、`ReviewDetail.gaps` 或 `ReviewVersion.gaps` 中记 `outcome_metrics.<指标名>`/`no_source`；以下为定稿后必须遵守的约束。`holding_return` 使用同一复权口径的入场与退出端点，`benchmark_return` 使用同一时点和窗口的基准端点，`excess_return = holding_return - benchmark_return`，`max_drawdown` 按窗口内逐日路径峰值计算，不对各笔回撤简单平均。费用、现金流、分红、未平仓或行业基准任一输入不可追溯时，保留可计算字段，其余 `value=null` 并记录缺口，不用模拟跟踪结果替代实际成交。

`calculation_as_of`：`string(datetime)`，服务端内部字段，取版本保存时的服务器时刻，冻结在该版本 `data_snapshots.items.calculation_as_of`，对外不返回。成交的 `available_at = max(traded_at, trades.created_at, import_batches.committed_at)`，后者仅当 `trades.import_batch_id` 非空时参与。`traded_at` 为 null 时按该成交 `trade_date` 北京时间 15:00 取值参与比较（同 `src/backend/app/feedback/plans.py:execution`），执行时点同此回退。导入批次不属本人/本账户、不存在或 `committed_at` 为空时，该成交不可见，并在对应对象平铺 `gaps` 记 `{key:"trades.import_commit_unproven", reason:"no_source"}`；口径与 `src/backend/app/feedback/plan_source.py` 中计划成交投影（`max(created_at, committed_at)`，未证提交即跳过）一致。保存时已作废（`voided_at <= calculation_as_of`）或非 execution 成交不纳入。每个指标只纳入 `available_at <= calculation_as_of` 且已到达窗口端点的数据，`as_of` 截断后不因当前时钟已收盘而放行旧盘中或未来修订数据。`n` 只计入有效、已结束且必需端点齐全的观测；`n<5` 时 `value=null`，`5≤n<30` 时保留十进制值并 `small_sample=true`，`n≥30` 时 `small_sample=false`。未知、缺失和不可成交不转成 0，不伪造样本数。版本快照冻结当时的计划、成交、证据和指标，后续数据只能生成新版本。对外只给 `data_as_of`。`Stat` 沿用 §5 共享结构，**不带 `gaps`**；指标缺口一律写入 `ReviewSummary.gaps`、`ReviewDetail.gaps` 或 `ReviewVersion.gaps`，`key` 写 `outcome_metrics.<指标名>`，`reason` 只用 §3 `gap_reason`（T-R109 裁定）。

错误码只复用 §4 既有表：参数或关联不一致为 `400 VALIDATION_ERROR`，不存在或非本人资源为 `404 NOT_FOUND`，未开放方法为 `405 METHOD_NOT_ALLOWED`，幂等键冲突为 `409 IDEMPOTENCY_CONFLICT`，乐观并发冲突为 `409 VERSION_CONFLICT`。本节不新增错误码。

**不可见成交剔除与 `excluded_trade_ids`（G-DOC-1128d，对应后端 #442）**

- **时机**。只在版本**保存/计算**（`POST /reviews`、`POST /reviews/{id}/versions`，即 `reviews.service` 绑定 `trade_ids` 时）按冻结的 `calculation_as_of` 筛选。先按原规则校验归属、证券和计划一致性，再剔除不可见成交，剔除本身不报错。四个复盘 GET 只投影冻结快照，不按当前时钟重算可见性。
- **不可见原因**。① 非 `execution`（`not_execution`，优先）；② `available_at > calculation_as_of` 或导入批次提交未证实、`available_at` 无法确定（`not_yet_available`）；③ `voided_at` 非空且 `voided_at <= calculation_as_of`（`voided_by_cutoff`）。`voided_at` 为空或晚于截止时仍通过作废判定（同 RV-06）。每个剔除 ID 只记一个原因，按序号取优先项。#442 是否以同形诊断记录 ③【未验证，后端待对齐】。
- **公开字段**。`ReviewVersion.excluded_trade_ids: string(uuid)[]` 必填，与 `trade_ids` 同级，保持输入顺序、去重，与 `trade_ids` 互不相交，无剔除时为 `[]`。字段冻结于版本快照。`GET /reviews/{id}` 的 `current_version` 与 `GET /reviews/{id}/versions[/{n}]` 同形返回，`ReviewSummary` 无此字段。
- **内部原因**。版本快照保存 `items.excluded_trades = [{trade_id, reason}]`，与 `calculation_as_of` 一样仅内部可见。`excluded_trade_ids` 为其中 `trade_id` 的顺序列。公开契约沿用既有枚举和错误码。#442 的 `be/T-B246` 本地分支将对象清单命名为 `items.excluded_trade_ids`，须按此对齐【后端待实现】。

**不可见成交逐项验收（后端待实现、未验证，均为虚构夹具）**

1. `POST /reviews`。非 `execution`、晚到、保存时已作废各一例，另含可见成交。断言 `trade_ids` 只含可见 ID，`excluded_trade_ids` 按输入顺序去重列出剔除 ID，原因写入内部快照且按优先级取一项，剔除不报错；全可见时 `excluded_trade_ids=[]`。
2. `POST /reviews/{id}/versions`。同第 1 项，且旧版本 `trade_ids`、`excluded_trade_ids` 保持原样。
3. `GET /reviews`、`GET /reviews/{id}`、`GET /reviews/{id}/versions[/{n}]`。只验冻结值，覆盖保存后才作废及保存后补齐或晚到。断言旧版本两个字段保持原样，不按读取时点重算，且 `ReviewSummary` 无 `excluded_trade_ids`。
4. `tracking.engine`、`risk.rc1`。断言各自按 RV-05 时点规则计算，不消费 `excluded_trade_ids`。是否另有按 `trade_ids` 计算的评估入口【未验证】。

##### 受影响入口与逐项验收（L-042/043）

**状态：后端待实现、未验证。**

① `POST /reviews`：导入成交在 `committed_at` 晚于版本保存时刻时不进入 trade 证据和 `data_as_of`，`gaps` 无该项；批次未提交时出现 `trades.import_commit_unproven`。
② `POST /reviews/{id}/versions`：同 ①，且旧版本快照不变。
③ `GET /reviews`、`GET /reviews/{id}`、`GET /reviews/{id}/versions[/{n}]`：只读冻结快照，平铺三字段存在且与快照一致，不按当前时钟重算可见性。
④ 手工录入成交（`import_batch_id` 为空）：`available_at=max(traded_at, created_at)`，行为不变。

**RV-03 边界**：`ReviewOutcomeMetrics`（`holding_return`、`benchmark_return`、`excess_return`、`max_drawdown`）只代表本人实际成交。定稿前四项固定为 `value=null`、`n=0`、`small_sample=true`，对应的 `outcome_metrics.<指标名>/no_source` 在版本对象的 `gaps` 中验收。`TrackingResult` 只代表模拟跟踪，界面标注“模拟，不代表实际收益”。两者数据集与状态机独立，不得互填，`TrackingResult` 的样本数不得计入 `n`。

模拟跟踪聚合的 `profit_loss_ratio` 见 §7.11.3 T-A27②，使用毛 `return_pct`。

RV-03 验收（按入口）：

- `GET /reviews`：对每条 `ReviewSummary` 只验顶层 `data_status` 与 `gaps`。有当前版本时以该版本的平铺字段为准。历史缺版本时为 `data_status=unavailable`、`data_as_of=null`，`gaps` 只验一条汇总缺口 `{key:"outcome_metrics", reason:"no_source"}`，不要求四项分指标 gap。
- `GET /reviews/{id}` 的 `current_version` 与 `GET /reviews/{id}/versions[/{n}]` 的版本对象：按冻结快照核对四项 `outcome_metrics`。定稿前每项均为 `value=null`、`n=0`、`small_sample=true`，仅在这些版本对象的平铺 `gaps` 中验收各项 `outcome_metrics.<指标名>/no_source`，不读取模拟结果。
- `GET /suggestions/{id}/tracking`：`results[]` 只投影 `TrackingResult` 并展示模拟免责。
- `tracking.engine/service`：断言模拟与实际成交使用独立输入、样本数不互填，缺证据不转零。
- 复盘前端：实际成交与模拟跟踪分开呈现。

**RV-06 作废与费用快照**：版本保存时只纳入 `available_at <= calculation_as_of` 且在该时点尚未作废的 execution 成交，即 `voided_at` 为 null 或 `voided_at > calculation_as_of`；`voided_at <= calculation_as_of` 的成交排除。已冻结的旧版本不因之后的作废而改变，作废后的再计算只能写新版本。费用、费率快照（`fee_total`、`net_amount` 及适用费率）必须随版本证据保存；其持久化字段与形状【未验证，需后端】。缺证据时依赖费用的指标为 null 并记既有 `no_source`，不得从模拟跟踪或当前费率反推实际费用。

本条明确上文的作废判定以 `calculation_as_of` 为截止。版本 `trade_ids` 冻结保存时可见且尚未作废的关联 execution 成交 ID，事后作废时旧版本仍按原快照显示。

RV-06 验收（按入口）：

- `POST /reviews`、`POST /reviews/{id}/versions`：核对截止时点前后作废成交的纳入规则，且旧版本不变。
- 成交在版本保存后作废：`GET /reviews/{id}/versions/{n}`（及对应旧版本详情）的 `trade_ids` 仍包含该成交 ID，页面/投影按快照显示该引用；新版本按 `voided_at <= calculation_as_of` 排除该成交。
- 缺费用/费率快照时，依赖费用的指标为 `null` 并记既有 `no_source`。
- `GET /reviews`、`GET /reviews/{id}`、`GET /reviews/{id}/versions`、`GET /reviews/{id}/versions/{n}`：只读冻结快照。
- `reviews.service` 与 `feedback.plan_source`：可见性与作废判定一致。导入批次 `committed_at` 参与 `available_at`，作废时点与费用证据可追溯。

### 7.9 管理端（🛡；非管理员（含未登录）访问任何 `/admin/*` 一律返回 404，不暴露其存在，见 §1.3）
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/ingest/status` 🛡 | 只读：`{heartbeat: ingest_health（v0.2.9 #38，不为 null；判定同 §7.10 ingest 心跳与 `/health/ready.ingest`）, leader: {instance_id, egress_ip_masked: string \| null（如 "203.0.113.x"）, lease_expires_at} \| null（v0.2.9 内 T-B47 裁定：没有未过期的租约时为 null，不返回各字段为 null 的对象）, budget: {per_minute_limit: int, used_last_minute: int}（v0.2.6：全进程合计；按证书的明细见 `/admin/data-licences`）, queues: [{priority: "p0_intraday"\|"p1_daily"\|"p2_backfill", depth: int, oldest_age_s: int}], errors_24h: [{upstream_code: string, count: int}], ip_limit_alerts_24h: int, freshness: [{dataset, data_as_of, data_status}], licences: IngestLicenceStatus[], licences_truncated: boolean, alerts: [{level: "warning"\|"critical", key: string, message: string}]}`。**v0.2.9 内 T-B47 裁定**：① `budget.per_minute_limit` 是全部状态为 `active` 的证书每分钟上限之和（不受 `licences[]` 500 行截断影响），`used_last_minute` 是最近 60 秒 `ops.ingest_request_log` 中全部证书的请求数；`ip_limit_alerts_24h` 是最近 24 小时 `ip_limited` 事件数；`queues[].oldest_age_s` 按队列中最早一条计算，不限回看时间，空队列为 0；② `freshness` 固定为 6 行，顺序为 `quotes`、`minute_bars`、`daily_bars`、`financials`、`announcements`、`security_master`，每行取全部证书中最新的 `data_as_of`；`data_status` 只取 `fresh`/`stale`/`pending`/`unavailable`：从未取到为 `unavailable`；本时段应有数据但还没到发布时间为 `pending`；超过下列阈值为 `stale`：`quotes` 盘中超过 `stale_threshold_s`（plan 0A.7，默认 30 秒）、`minute_bars` 盘中超过 180 秒、`daily_bars` 交易日 17:00 后仍不是当日、`announcements` 交易日 20:00 后仍不是当日、`security_master` 超过 1 个交易日、`financials` 超过 120 天（初值，问题 78）；非交易时段按上一交易时段收盘判断；③ `alerts`（永不为 null，无告警为 `[]`）按固定口径生成，`key` 取 `leader`、`heartbeat`、`queue.<priority>`、`budget`、`ip_limit`、`errors.<upstream_code>`、`freshness.<dataset>`、`licence.<status>`、`licence.expiring`（v0.2.9 #31）；口径：没有 leader 或心跳 stale → `critical`；盘中 `p0_intraday` 最早任务超过 60 秒 → `warning`、超过 300 秒 → `critical`；`p1_daily` 超过 3600 秒 → `warning`；`used_last_minute ≥ 90%` 上限 → `warning`；`ip_limit_alerts_24h ≥ 1` → `critical`；单个上游错误码 24 小时 ≥ 20 次 → `warning`；`quotes` 盘中 `stale`/`unavailable` → `critical`，其他数据集 `stale` → `warning`；有 `invalid`/`ip_limited` 证书 → `critical`，有 `expired`/`quota_exceeded` 证书或 `days_left ≤ 14` → `warning`（阈值为初值，plan 6.1，问题 78）。`message` 为固定中文文案，不含证书值、IP 全文或管理员理由。**v0.2.9 #31（T-B46-47 前端待定）**：① **每个 `key` 最多一条**，按证书聚合，不按证书拆分；同一 `key` 同时满足两级时只出 `critical`；② `key`、`level` 与 `message` 固定如下（`message` 不带数值、阈值、证书数量或用户名，只允许 `{upstream_code}`、`{dataset_name}` 与 `{数据域}`（⑩，仅取固定中文标签）三个占位）：`leader` critical“没有采集主实例（无未过期的租约）”；`heartbeat` critical“采集主实例心跳超时”（leader 不为 null 且 §8 ingest 心跳判定为 `stale` 或 `unknown` 时；leader 为 null 时只出 `leader`）；`queue.p0_intraday` warning/critical“盘中队列（P0）等待过久”；`queue.p1_daily` warning“日频队列（P1）等待过久”；`budget` warning“近 1 分钟调用量接近上限”；`ip_limit` critical“24 小时内出现 IP 受限”；`errors.<upstream_code>` warning“上游错误码 {upstream_code} 24 小时内次数过多”；`freshness.quotes` critical“实时行情过期或不可用”；`freshness.<dataset>`（其余 5 个）warning“{dataset_name}已过期”；`licence.invalid` critical“有证书无效”；`licence.ip_limited` critical“有证书 IP 受限”；`licence.expired` warning“有证书已过期”；`licence.quota_exceeded` warning“有证书今日额度已用完”；`licence.expiring` warning“有证书即将到期”（状态不是 `expired` 且 `0 ≤ days_left ≤ licence_days_left_warning` 的证书，不再用 `licence.<status>`）；`daily_bars.close_recon` warning（**本键为 #31 ② 的唯一例外**，出处：总管理员 t463u「打开页面就能看到交易日、检查时点和缺数」，编排者 2026-12-01 裁定 B，D1-1130-REC 07:52）：message 只允许六类动态值——交易日 `{day}`、检查时点 `{slot}`（`17:40`/`19:00`）及固定标签 `{label}`（收盘对账/收盘复检）、缺数类计数（`{missing}` 缺、`{first_missing}` 17:40 缺、`{filled}` 复检时已补齐、`{late}` 复检后已取得正式收盘价）、用户数 `{users}`（本批对账涉及的用户人数）、单列数 `{excluded}`（停牌 + BJ 门闩 + 证书不可用用户 + 日历未知用户的合计）；复检未完成人数 `{incomplete}`（仅 19:00，按用户去重：①首检有缺数、19:00 行证书不可用或日历未知的用户；②同日 17:40 有缺口但没有 19:00 行的用户（复检查询出错或被跳过），这类用户同时计入 `{users}`，其 17:40 缺数计入 `{first_missing}`；出处：编排者 2026-12-01 #562 r3/r4 裁定，属本例外，实现 `close_recon_alerts`，用例 `test_recheck_skipped_after_first_gap_is_not_filled`、`test_partial_recheck_failure_counts_missing_user_as_incomplete`）；**不得带股票代码、用户名或用户 id（含前缀片段）、证书值或片段、阈值**。文案模板（`close_recon_alerts`）：对账异常为“{day} {slot} {label}（{users} 人）：”后接其一——“缺 {missing}”（17:40）、“仍缺 {missing}；17:40 缺 {first_missing}，已补齐 {filled}”（19:00，若有后补，改为“复检时缺 {missing}，其中 {late} 项复检后已取得正式收盘价；17:40 缺 {first_missing}，复检时已补齐 {filled}”。只计已完成复检原缺项中，用户仍获准、复检时已绑定的同一许可现仍有效、同日麦蕊不复权日线明确未停牌且四价有效、收件晚于该用户复检完成且不晚于查询时点的用户与证券组合，去重计数，不改复检记录。两种文案在 `{incomplete}` 非零时再接“；复检未完成 {incomplete} 人”）、“复检未完成 {incomplete} 人（17:40 缺 {first_missing}，已补齐 {filled}）”（19:00，无剩余缺数但 `{incomplete}` 非零）、“已补齐（17:40 缺 {first_missing}）”、“无缺口”；`{excluded}` 非零时追加“，单列 {excluded} 项”。漏检为“{today} {missed} {label}漏检：后台未按时运行”（交易日 17:45 后缺 17:40 批次或 19:05 后缺 19:00 批次）。只取 `finished_at ≤ 查询时点` 的运行；每次最多一条；最近运行无缺口、补齐差异和单列项时消失。排序：同为 `warning` 时排在 `master.*` 之前（实现 `ingest_status.build`）；③ `dataset_name`（前端显示名也用这一组，不是接口字段）：`quotes` 实时行情、`minute_bars` 分钟线、`daily_bars` 日线、`financials` 财务数据、`announcements` 公告、`security_master` 证券主数据；④ 排序由服务端决定：`critical` 在前、`warning` 在后；同级按上面 ② 的 `key` 顺序，`errors.*` 按 `upstream_code` 升序，`freshness.*` 按 `freshness` 的固定顺序；前端保持服务端顺序，级别显示为“严重”/“警告”；⑤ 响应不新增心跳时间字段（plan 第 9 节问题 88；#38 新增的 `heartbeat` 是状态，不是时间，仍不返回 `ts` 或已过秒数）；⑥ **v0.2.9 内，T-A04**：另加 5 个证券主数据键，排在 ② 所列全部键之后（仍是 `critical` 在前）：`master.snapshot_rejected` critical“证券名单更新失败，暂时沿用上一版”（#39 改文案，下同）（任一交易所列表 18:00 与次日 07:30 两次都被整份拒收），只有一次被拒收时为 warning、文案相同；`master.vendor_stale_listed` warning“行情源仍列着已退市的证券”（任一差异连续超过 5 个工作日）；`master.vendor_unknown` warning“行情源出现交易所名单里没有的证券，暂不收录”；`master.quote_missing` warning“部分证券在行情源中暂时没有数据”；`master.field_mismatch` warning“部分证券的名称或上市信息与其他来源不一致，待核对”（未关闭差异 ≥ 10 条）；阈值见 plan 6.1 `master.*`（初值）；按证书聚合，每个键最多一条；`message` 不带代码、数量或用户名；明细看 `/admin/securities/reconciliation`；`quote_conflict` 不出告警。**v0.2.9 #38–#40**：⑦ `heartbeat` 字段见上，`heartbeat` 告警只由服务端生成，前端不按该字段自行出告警；⑧ 全部 `alerts[].message`（含 `master.*`）都由服务端按固定表生成，前端原样显示、不按 `key` 映射，不认识的 `key` 也照样显示；同级排序：#31 ② 的键（含 `daily_bars.close_recon`）在前，其后是 ⑩ 的回执键，再是 `master.*`，5 个 `master.*` 键之间按 ⑥ 所列顺序；⑨ `licences[].days_left` 为 null（未填写到期日）时不出 `licence.expiring`，也不出其他到期类告警（plan 第 9 节问题 94）；此条只限用户许可告警，不适用于 `receipt.*`。⑩ **G12-ALERT-1209 回执到期告警**：独立开关 `ingest_receipt_alerts_enabled`（环境变量 `INGEST_RECEIPT_ALERTS_ENABLED`，api 与 ingest 共用）默认关闭。关闭时 ingest 不读回执、不写投影，api 不读投影，`alerts` 与开启前完全相同；回退先关 api 读侧，再关 ingest 写侧，旧投影键自然过期。开启时 ingest 在维护轮主心跳写入成功后把白名单回执的时间与额度投影到 Redis（键 `ingest:receipt_metadata:v1`，TTL 同 ingest 心跳），api 每次请求读一次投影并另取一次时点；投影缺键、超过 TTL、结构不合格或读取失败时只出一条整体不可用。`alerts` 新增四个键，每个键最多一条；`message` 的 `{数据域}` 只取固定中文标签「日线」「证券主数据名单」「个人收盘分时」「名单当日分时」「六指数」「板块资金」，多个按此顺序以「、」连接：`receipt.expiring` warning“{数据域}回执即将到期”（回执有效且 `0 < expires_at − now ≤ 72 小时`）；`receipt.expired` critical“{数据域}回执已到期”（`now ≥ expires_at`）；`receipt.missing` warning“{数据域}缺少所需回执”；`receipt.metadata_unavailable` warning“{数据域}回执元数据不可用”，投影整体不可用时为“回执元数据投影不可用”。涉及「证券主数据名单」的逐域文案在预算闩未解除时追加“。证券主数据名单采集仍受预算闩限制”；预算闩单独存在时不产生回执告警。同级排序：在 `daily_bars.close_recon` 之后、`master.*` 之前，四个回执键之间按上列顺序，仍是 `critical` 在前。回执告警不受 `heartbeat` 状态抑制，续签或补齐后随下一份投影消失；与用户许可的 `licences[].days_left` 无关，也不返回回执里的任何标识、路径或原文。**v0.2.8 不兼容变更**：删除原全站 `licence: {expires_on, days_left}`（它来自已停用的全站证书），改为按证书的 `licences[]`（§5.1 `IngestLicenceStatus`，与 `/admin/data-licences` 同名字段同义）：每张已设置的证书一行，`not_set` 的用户不列出；不分页，最多 500 行，超出时 `licences_truncated=true`，完整列表看 `/admin/data-licences`；排序：`status` 依次为 `invalid`、`ip_limited`、`quota_exceeded`、`expired`、`paused_by_admin`、`pending_verification`、`active`，同状态按 `days_left` 升序（null 在后），再按 `username`。顶层 `budget`、`queues`、`errors_24h` 仍是全部证书的合计。**不返回任何证书值、密文、HMAC 或其片段**；`per_minute_limit` 等数值 **待 T003 验证** |
| GET | `/admin/securities/reconciliation` 🛡 | v0.2.9 内，T-A04。证券主数据对账差异，只读。T-A198：`SecurityReconciliationDiff.id` 必填非空 string，作为不透明 ID；本对象是 §1 UUID 格式的例外，数据库整数主键原样转十进制字符串，不改库内主键或排序，不返回 JSON number；**当前未落地/未验证**：后端仍输出整数 id，类型与序列化修正及入口断言由 DS-B-1115b 承接；前端 string 类型、展示、mock 与入口断言由 T-F48 核验，当前未验证（正式任务出处见 §9.1）。逐入口验收见 §9.1。§1.2 分页，排序 `last_seen_on desc, id desc`。`?status=open\|resolved\|all`（默认 `open`）`&kind=`（`security_reconciliation_kind`，逗号分隔多值）`&source=`（`security_reconciliation_source`）→ `{items: [{id: string, kind: security_reconciliation_kind, source: security_reconciliation_source, security_code, name: string \| null（主数据简称；`vendor_unknown` 为 null）, source_name: string \| null（对方给出的简称）, field: "name"\|"list_date"\|"delist_date"\|"exchange"\|"board" \| null（只有 `field_mismatch` 有）, master_value: string \| null, source_value: string \| null, licence_owner: {user_id, username} \| null（只有 `mairui_*` 有）, first_seen_on: string(date), last_seen_on: string(date), seen_days: int（出现过的工作日数）, status: "open"\|"resolved", resolved_on: string(date) \| null}], next_cursor}`。非法筛选值 → `400 VALIDATION_ERROR`。不返回证书值、行情数值或原始快照内容；`quote_conflict` 只给代码与天数，不给冲突的价格 |
| POST | `/admin/ingest/pause` · `/admin/ingest/resume` 🛡 | 暂停或恢复外呼（迁移和冷备切换时使用，写审计） |
| GET | `/admin/data-licences` 🛡 | 全部用户的数据证书状态（v0.2.6，分页）→ `AdminDataLicence[]`；**不返回证书值或任何片段**。**排序与筛选（v0.2.9，T-F22 遗留 2）**：按用户 `created_at desc, id desc`；V1 没有服务端筛选参数，未定义的查询参数忽略，前端只在已加载的行上筛选（`?status=`、`?q=` 留待后续版本，plan 第 9 节问题 72）。**冷却（T-F22 遗留 4）**：不另设字段，冷却状态从 `status`（`quota_exceeded`/`ip_limited`）与 `paused_until` 看出；这两个字段 `AdminDataLicence`（经 `DataLicenceStatus`）与 `IngestLicenceStatus` 都已包含 |
| POST | `/admin/data-licences/{user_id}/pause` · `/admin/data-licences/{user_id}/resume` 🛡 | `{reason: string(1–200)}` → `204`；暂停后状态为 `paused_by_admin`，恢复后为 `pending_verification` 并重新验证；写审计；未设置 → `409 DATA_LICENCE_NOT_SET`。v0.2.8：暂停**按用户记录**，暂停期间用户 PUT 或 DELETE 证书都不解除（§7.1）；resume 时证书已在暂停期间被删除 → `204`，状态为 `not_set`。**重复暂停幂等（v0.2.8 补充，架构师裁定）**：用户已处于管理员暂停时再次 pause，不论证书是否已删除，都返回 `204`，暂停记录与状态不变，不返回 409；未暂停且未设置证书时 pause 仍为 `409 DATA_LICENCE_NOT_SET`。**resume 幂等（v0.2.9，T-F22 遗留 1）**：已设置证书但未被管理员暂停时 resume → `204`，状态不变，不写审计、不写证书事件、不发通知（与重复暂停一致，重复暂停同样不写审计）；未暂停且未设置证书时 resume 仍为 `409 DATA_LICENCE_NOT_SET`。**理由与操作人（T-F22 遗留 3）**：本版不在任何接口返回暂停理由、操作人；管理员在 `GET /admin/audit-logs` 查看（审计 `action` 为 `data_licence.paused`/`data_licence.resumed`，`actor_id` 为操作人，`detail.reason` 为理由）；该接口的查询参数与元素结构尚未定义（plan 第 9 节问题 73）。**通知（T-F22 遗留 5，默认执行，plan 第 9 节问题 74）**：pause 或 resume 成功且该用户证书状态确实变化时（含暂停期间证书已删除、resume 后为 `not_set`），给该用户发一条站内通知：`kind="data_licence"`，`target.type="none"`，`severity` 暂停为 `attention`、恢复为 `info`，标题固定为“数据证书已被管理员暂停”或“数据证书已被管理员恢复”，正文为固定说明，**不含管理员填写的理由和管理员身份**；幂等的重复调用不发 |
| GET/POST | `/admin/invites` 🛡 | 邀请码（v0.2.3 #27，T-B03c）：POST `{ttl_h: int \| null（默认 168，≤ 720）, bound_username: string \| null, note: string(≤200) \| null}` → `201 {id, code, expires_at, bound_username, note}`，**`code` 明文只在此响应出现一次**；GET 列表（分页）`{id, status: "active"\|"used"\|"expired"\|"revoked", created_by, created_at, expires_at, used_at, used_by, bound_username, note}`，不含明文或摘要；均写审计 |
| DELETE | `/admin/invites/{id}` 🛡 | 吊销邀请码 → `204`；已用或已吊销 → `409 INVALID_STATE_TRANSITION`；只改状态，不物理删除 |
| GET/PUT | `/admin/realtime-settings` 🛡 | 刷新间隔、分层上限（默认值 **待 T003 验证**） |
| GET/POST/PATCH | `/admin/llm/providers` · `/admin/llm/models` · `/admin/llm/routes` · `/admin/llm/prompts` 🛡；POST `/admin/llm/test`；GET `/admin/llm/usage` | API key 只写不读：响应只返回 `api_key_source: "env"\|"db"` 与 `api_key_set: bool`，不返回 key 或任何片段；`env` 来源（DeepSeek：`DEEPSEEK_API_KEY`，plan 2.7.1）不可经接口写入，PATCH 带 `api_key` → `422 VALIDATION_ERROR` |
| GET/POST/PATCH | `/admin/plans` · `/admin/subscriptions` 🛡 | 套餐与权益（不接支付） |
| GET/POST | `/admin/evaluation/runs` 🛡 · GET `/admin/evaluation/runs/{id}` 🛡 | 第三阶段启用（plan 第 9 节问题 26 已定），启用前返回 `404`。用户侧只通过模板版本的 `internal_check` 看到元信息（方案 A）。POST `{kind: "factor_ic"\|"event_study"\|"param_robustness"\|"daily_revalidation", target: {strategy_version_id? , feature_key?}, data_range: {from, to}, params: object}` → `202 {run_id}`；结果中 `metrics` 的每一项都是 `Stat` |
| GET | `/admin/audit-logs` 🛡 | 审计 |

**§7.9 采集停发告警补充**：`/admin/ingest/status` 仅在心跳为 `ok`、时间不在未来且主实例明确报告停发范围时，新增一条 `mairui.halted`（`critical`，排在同级 `master.*` 之前）。共享停发优先，固定文案为“麦蕊全部采集已暂停（含实时行情、分时、历史日线和例行日线）”。否则按范围显示“麦蕊历史日线采集已暂停”“麦蕊例行日线和分时采集已暂停，日线补缺和多日回补也受影响”或“麦蕊历史日线、例行日线和分时采集已暂停”。解除后的下一次心跳、旧心跳或范围无法确认时不出此告警。该告警不判断原因，不改变 `heartbeat` 及 `/health/ready` 的 `status`、`ingest` 与 HTTP 判定，拟按 §7.10.1 将停采范围投影到 ready 及别名的专用观测字段 `mairui_halt`，§7.10.2 普通读口复用同一判读。

**§7.9 补采缺口只读告警**

本节**尚未落地，待 T-M1207-MR-AB-A2**。现行 `GET /admin/ingest/status` 服务端尚无独立开关 `daily_bars_gapfill_alerts_enabled` 与下表八键投影。独立开关默认关闭（`false`），开启路径与投影待 A2 实施后生效。`GET /admin/ingest/status` 沿用 §1.3 的管理员访问规则。补采告警由服务端生成，管理页沿用现有轮询并按响应顺序原样显示 `message`。关闭时省略顶层 `daily_bars_gapfill` 及下表的新增告警和汇总，已有响应字段及告警继续按各自口径输出。A2 实施后，开启时返回 `daily_bars_gapfill`，仅在有触发条件时追加相应告警。整个响应无告警时沿用 `alerts: []`。

#### 告警键

每条新增告警保留必填的 `{level, key, message}`，可附 `summary`。下表的 `message` 为固定中文全文，日期、时点、数量、截止和上游分类均进入脱敏汇总。

| `alerts[].key` | `level` | 触发及可选汇总中的固定 `reason` | 固定 `message` |
|---|---|---|---|
| `daily_bars.gapfill.missing` | `warning` | 已到目标交易日的日线终值门槛且确认有缺口（`terminal_gap`） | 日线终值后仍有补采缺口。 |
| `daily_bars.gapfill.quota_unverified` | `warning` | A1 已评估的待补采范围缺有效额度证明，或证明过期、归属不符、占额无法对清（`quota_unverified`）。N0 读口尚无时，A1 停自动项并报本键 | 日线补采额度缺少有效证明，自动补采已停止。 |
| `daily_bars.gapfill.quota_exhausted` | `warning` | 可信额度证明与共享账本确认当前有效计费日内该补采范围的可分配日额度已尽，且仍有待处理项（`quota_exhausted`）。单批达 cap、瞬时限速及余额读取失败各自沿用其原有口径 | 日线补采可用额度已耗尽。 |
| `daily_bars.gapfill.batch_stopped` | `warning` | 已核实批次因 HTTP 103/429、业务 103 或 HTTP/业务 101 停发。来源已区分时分别用 `upstream_103`、`upstream_429`、`upstream_101`。已证实属于 103/429 停批且来源仅保留合并分类时用 `upstream_ip_limited` | 日线补采批次因上游限制已停止。 |
| `daily_bars.gapfill.halted` | `critical` | 已核实影响补采的硬停，例如 HALT、人工 STOP、数据库硬闩或明确按硬停处理的上游结果（`hard_halt`） | 日线补采已触发硬停。 |
| `daily_bars.gapfill.paused` | `warning` | 已核实影响补采的运维 PAUSE，包括 Redis 暂停标志（`operator_pause`） | 日线补采已暂停。 |
| `daily_bars.gapfill.send_uncertain` | `critical` | 原任务范围、预约、实发或回执证据不全，无法排除相关页已经发出或无法核清发送结果（`send_uncertain`） | 日线补采发送证据不明，相关页需核对。 |
| `daily_bars.gapfill.pending` | `warning` | N1 日线扫描失败（`scan_failed`）、已授权数据源读取失败（`projection_read_failed`）、状态失鲜或快照无法验证（`snapshot_unverified`），或日历、终值、停牌与归属证据不足以判缺（`coverage_unverified`） | 日线补采状态待核。 |

判缺限获批范围内的沪深不复权日线。A 段采用当前用户名单、本人有效许可和本次授权日期的交集，按查询时点可见的 N1 日线证据判定。该交易日北京时间 15:00 是收盘候选边界，17:10（`FINAL_AFTER`）是日线终值门槛。收盘候选以该行 `fetched_at` 核验。终值可见性按 [日线来源契约](contracts/daily-bars-source.md) §11.4 判定。原行属本人、已达终值门槛且 `fetched_at` 不晚于查询时点时，使用原行。否则，若有归属本人且 `fetched_at` 不晚于查询时点的有效重收证据，使用证据值，以证据时刻作为 `final_fetched_at` 和终值可见门槛。两者皆无则判为非终值。原行 `fetched_at` 不得被证据时刻写回。已齐、已证停牌、早到待验证及同键不可读均从已确认缺口中排除；不能确认覆盖度的部分标待核。N1 混合缺数汇总须先按上述口径核对。

停批、额度及闩各按独立证据判断。只凭影响域或计时暂停不能判定硬停。能确认停批但截止缺证时，保留停批告警，省略截止并同时标待核；存在硬停或不明已发的证据时给出相应 `critical`。103/429 立即停批，触发请求不重试。103/429/101 计时暂停的截止仅在可证时展示。到期后只许 B2 在复核通过时续跑可证未发出的页。截止展示、届满和告警消失均不构成放行。

#### 可选脱敏字段

新增字段一律用省略表达无可用值，不返回 `null`。开启时 `daily_bars_gapfill` 为对象，`state` 必填。其余字段可省略，有证据表明计数确为零时才返回 `0`。完整对象与子字段的条件见下表。时间采用 §1 的目标格式，即带 `+08:00` 的 ISO 8601 瞬时，保留已有小数秒；日期用北京时间的 `YYYY-MM-DD`。

| 字段 | 类型 | 语义 |
|---|---|---|
| `daily_bars_gapfill.state` | 枚举 `"ok"`、`"pending"` | `ok` 表示本次适用的投影可核，仍可有告警；任何适用部分读失败、失鲜或待核时为 `pending`。已知的额度缺证、发送不明也标 `pending`，分别保留其固定告警。B 段信号尚未接入时省略预留字段。 |
| `daily_bars_gapfill.as_of` | `string(datetime)` | 本次投影所用的查询可见性时点。有独立可核结果才提供。 |
| `alerts[].summary` | 对象 | 仅用于本补充告警。有可公开的归并组时随告警附带。 |
| `alerts[].summary.groups` | 非空对象数组 | `summary` 出现时必填，元素按下述规则归并排序。 |
| `groups[].scope` | 枚举 | 组内必填。`current_list` 当前用户名单，`listed_sh_sz` 沪深全市场（B 段具备后），`all` 麦蕊共享停发或影响麦蕊全采集的运维暂停，`history` 历史日线，`routine` 例行日线与分时，`history_and_routine` 历史日线、例行日线与分时，`unknown` 影响域待核。 |
| `groups[].reason` | 告警表列出的固定枚举 | 组内必填，须与本条 `key` 对应。 |
| `groups[].trade_date_from`、`groups[].trade_date_to` | `string(date)` | 已核实的目标交易日起止，双端含，成对出现且起日不晚于止日；单日两端相同。全局闩或日期未知时省略。 |
| `groups[].missing_stock_days` | 非负整数 | 仅用于 `terminal_gap`。A 段按内部用户、证券、交易日去重，B 段按沪深在册证券、交易日去重。各范围独立统计。 |
| `groups[].effective_until` | `string(datetime)` | 已核实适用于该组的计时停批或闩的有效截止。无限期、未核实或控制状态不一致时省略。 |
| `daily_bars_gapfill.market` | 对象 | B 段后验预留。具备独立可核的沪深全市场统计或等待证据时出现，且至少含以下一个子字段。 |
| `daily_bars_gapfill.market.missing_stock_days` | 非负整数 | B 段后验。同次投影的冻结沪深范围内剩余已确认缺口，按证券、交易日去重。 |
| `daily_bars_gapfill.market.calls_today` | 非负整数 | B 段后验。按北京计费日累计本计费日已证实实际发出的 B 段请求，按实发尝试去重。未知占额留在运行账内。计数通过脱敏检查才回传。 |
| `daily_bars_gapfill.market.wait_until` | `string(datetime)` | B 段后验。当前有效等待的已核实截止；多项可计时限制共同作用时取已核实的有效最晚截止。无可证有效截止时省略。 |

新增投影只输出白名单字段。证书原文、密文、HMAC 或片段、完整 IP、股东代码、私有样本、证券明细、用户或许可标识、管理员自由文本理由、闩文件路径及原始诊断均不返回。额度仅以缺证、耗尽等相对状态表达；B 段累计仅用脱敏计数，能反推出商业敏感绝对额度时省略。新增时间字段属于补采摘要，沿用 §7.9 #31 ⑤ 的既有心跳状态口径。

#### 归并、排序与解除

以影响域、目标交易日段、固定原因归并。同域同原因的重叠或相邻开市日段可合并；日历未核实或中间有缺段时保留分段。按独立证据去重重算。仅在可证所有归并成员受同一组计时限制且均有确定截止时，汇总用最晚有效截止。每个 `key` 最多一条，同键取最高级别（`critical` 优先），各已核归并组可随该条告警返回。组按 `scope`、起日、止日、`reason` 升序，无日期排在有日期之后。

整体先 `critical` 后 `warning`。同级保持既有非 `master.*` 键的相对次序，将本补充的键按告警表顺序排在既有非 `master.*` 键之后、`master.*` 之前。`leader`、`heartbeat` 告警沿用各自既有口径。`mairui.halted` 继续按「§7.9 采集停发告警补充」及四条范围文案，仅在当前主实例的心跳为 `ok`、心跳时点不在未来且有明确停发范围时发布；共享停发优先。同级 `mairui.halted` 排在新增键及 `master.*` 之前，可以与 `daily_bars.gapfill.halted` 并存。`daily_bars.close_recon` 在 `warning` 中排在新增键及 `master.*` 之前，并沿用自己的动态文案例外。

经可核证据确认范围已齐时移除对应缺口组；经确认停发或待核原因解除时移除对应原因组。键下已无有效触发时移除该键。停批的计时条件经新鲜证据确认已结束且无同因停批时可撤对应提示；历史账及发送限制照各自契约处理。状态失鲜或读取失败时报待核，省略失去依据的组与字段，保留独立证据仍支持的告警。

#### 只读、权限与回退

读路径只使用 API 已获授权的运行账、Redis、N1 日线只读投影与收盘对账信号。`aia_api` 禁止直读 `ops.mairui_egress_limits` 或借用写侧身份绕过授权。provider 闩及文件闩由 ingest 心跳仅投影影响域和可证的有效期限，复用现有主实例标志、时间戳和心跳阈值判鲜；未来、过期或不能确认来源的快照按待核。无现成鲜度口径的输入参数为未验证，默认不据此确定当前状态。无期限的人工硬闩可以由新鲜快照证明当前生效，截止字段省略。运行账可提供独立可见的硬停和发送证据。

PAUSE 时本 GET 和新增投影保持可读。Redis 暂停标志与心跳快照鲜度各自核验；顶层 `heartbeat=paused` 保持既有含义。独立的新增投影读取失败时，保留既有 HTTP 成功响应及原页面，返回 `state=pending` 和相应固定告警，继续交付独立可核结果。新增读取的失败日志仅记告警表中 `daily_bars.gapfill.pending` 的固定原因码。A2 不外发、不发站内通知，不入队、不发补采请求、不操作闩。关闭开关即可撤下新增投影及告警。

B 段具备信号后，在同一管理页只读显示沪深缺口、北京计费日累计和等待截止，预留字段由 B 段独立验收。本支不假设 rollq 与 B1 双发；rollq 保持暂停。

本补充建议沿用契约 v0.2.11。默认关闭时响应与原契约兼容；开启时只增加既有 `key: string` 接受的键及可选属性，保留原有必填字段、级别和客户端处理方式。

### 7.10 元数据与健康
| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/meta/enums` | 不需要登录、不分页；`Cache-Control: public, max-age=300` + 强 ETag，支持 `If-None-Match` → 304。结构见下 |
| GET | `/health/live` | 存活检查：进程能处理请求即 **200** `{status: "ok"}`，不访问任何依赖。用于容器健康检查（依赖故障时不应重启 api） |
| GET | `/health/ready` | 就绪检查：`{status: health_status, db: component_health, redis: component_health, ingest: ingest_health, checked_at, version}`。db、redis 都为 `ok` → **200**（ingest 非 `ok` 时 `status: "degraded"`，因为读接口仍可用缓存并通过 `data_status` 告知陈旧）；db 或 redis 为 `error` → **503**，`status: "down"`。用于 nginx/监控。不需要登录、不含错误细节（异常只进日志）；每个依赖检查超时 1 秒，并行执行 |
| GET | `/health` | `/health/ready` 的别名（兼容） |

- `/health*` 的响应体**不用** §2 错误外壳（503 时也返回上面的健康结构）。
- `/health/ready` 与其别名 `/health` 的 `checked_at` 为 `string(datetime)`，现行已是 `+08:00`，秒精度。`health.py` 的 `_ready()` 在生成检查时点时选择秒精度，输出无需补小数秒。此字段随 TZ-02 做回归。
- **ingest 心跳**（ingest 写、api 读）：leader 每 15 秒 `SET ingest:heartbeat <json> EX 600`，JSON 为 `{"ts": int(Unix 秒), "instance_id": string, "leader": true, "version": string, "budget_used_last_minute": int, "queue_depth": {"p0": int, "p1": int, "p2": int}}`；api 只依赖 `ts`，其余字段供 `/admin/ingest/status` 展示。判定顺序：Redis 不可用 → `unknown`；`ingest:paused` 存在（值为 JSON `{"by", "at", "reason"}`，管理员暂停时写入）→ `paused`；心跳缺失、无法解析或 `now - ts > 120` → `stale`；否则 `ok`。键名与阈值可配置（plan 6.1 `config/ingest.yaml`，环境变量 `INGEST_HEARTBEAT_KEY`、`INGEST_PAUSED_KEY`、`INGEST_STALE_AFTER_S`）。
- **`/meta/enums` 结构**（取值全部来自后端的集中定义，路由里不写死）：
```json
{"version": "v0.2.11",
 "enums": {"horizon": ["intraday_t", "short", "swing", "long"], "...": []},
 "reason_codes": [{"code": "T1_NOT_SELLABLE", "release_kinds": ["time"], "check_on": ["daily_close"], "manually_releasable": false, "note": "…"}],
 "error_codes": [{"code": "NOT_FOUND", "http_status": 404, "scope": "http"}],
 "import_codes": [{"code": "IMPORT_DUPLICATE_FILE", "severity": "warning", "scope": "file", "needs_action": "…"}],
 "risk_control_labels": {"stop_take": "RC1", "position_cap": "RC2", "total_exposure": "RC3", "sector_concentration": "RC4", "loss_streak_drawdown": "RC5", "plan_violation": "RC6"}}
```
  - `enums` 的键集合 == 第 3 节表名（不含 `reason_code`，它在 `reason_codes` 里展开）；取值为字符串数组（中文标签由前端维护，不在此下发）。
  - `error_codes[].scope`：`http`（§4 的 HTTP 错误码）或 `internal`（只在服务端内部用，如 `SIGNAL_NOT_EXPLAINABLE`）。§4.1 的 `IMPORT_*` 提示码只出现在 `import_codes`，**不**出现在 `error_codes`（v0.2 起 `IMPORT_ROW_COLUMN_MISMATCH` 等是提示码）。
  - `version` 为契约版本；ETag 由内容哈希得出。

#### 7.10.1 ready 的采集停采观测（待实现）

**提案契约，待实现。** 依据 #875（halt-visible.md §3，已合入 main `4c31e677`）和 #873（auto-backfill.md「可观测性与人工闸门」，已合入 main `e040a50a`）。本节 `app/` 相对 `src/backend/`，`前端/` 相对 `src/frontend/src/`。实现与测试归 [halt-visible.md §6 拆单](plans/halt-visible.md#6-拆单)的「就绪字段与契约」「普通状态读口」「首页横幅」和「监控与值守说明」。

`/health/ready` 与 `/health` 仍只回答**服务就绪**。现行 `app/api/v1/health.py:ReadyResponse` 为 `extra="forbid"`，包含 `status`、`db`、`redis`、`ingest`、`checked_at`、`version` 六个必填字段。提案追加第七个必填只读字段 `mairui_halt: string`，沿用六个既有字段的判定及 HTTP 200/503 规则。现行代码无此响应字段，七字段模型与两个路由的投影**未验证**。两个路由继续走同一序列化路径，字段与取值逐一相同（同一输入与固定时钟）。HTTP 503 正文仍为健康结构，须含 `mairui_halt`，不用 §2 错误外壳。现行路径见 `app/api/v1/health.py:health_ready`、`app/api/v1/health.py:health_alias`、`app/api/v1/health.py:_ready`。

**可信主心跳**（§7.9、ready/别名及普通读口共用）。Redis 可读，心跳状态为 `ok`（管理读口的 `heartbeat`、ready 的 `ingest`），原始心跳可解析为 JSON 对象且 `leader` 严格为 `true`，`ts` 不在未来。`ingest=ok` 要求未 PAUSE、心跳存在、`ts` 为整数（排除布尔值），且 `now - ts` 不超过当前配置的鲜度阈值（`app/api/v1/health.py:ingest_state`、`app/api/v1/health.py:parse_heartbeat_ts`）。`ingest_state` 允许未来 `ts`，限制未来时点和检查 `leader` 属于停采投影条件，现行管理告警已按这两项判断（`app/licences/ingest_status.py:_heartbeat`、`app/licences/ingest_status.py:_halt_alerts`）。

| `mairui_halt` 固定值 | 含义与出处 |
|---|---|
| `all` | 可信主心跳报告共享停采，原样返回。共享范围优先。 |
| `history` | 可信主心跳报告历史日线停采，原样返回。 |
| `routine` | 可信主心跳报告例行日线与分时停采，原样返回。 |
| `history_and_routine` | 可信主心跳报告历史日线、例行日线与分时停采，原样返回。 |
| `unreported` | 可信主心跳省略该键，仅表示「本次未报告文件停采」，涵盖无文件停采、旧采集端和文件观察失败。DB 库闩仍可能生效，心跳无法证明库闩状态。禁止凭此认定恢复或无停采。 |
| `unknown` | 无法判断。Redis 读取失败，心跳缺失、失鲜、无法解析或 `ts` 非法，`ts` 在未来、`leader` 非 `true`，`mairui_halt` 键存在但值非字符串或不在上述四个范围内，或全局 PAUSE（配置的暂停键存在，默认键名为 `ingest:paused`，见 §7.10。Redis 检查成功时 `ingest=paused`），均返回此值。 |

前四值来自 `app/workers/ingest.py:_mairui_halt_scope`、`app/workers/ingest.py:heartbeat_payload`。`unreported` 与 `unknown` 来自 #875（halt-visible.md §3，已合入 main `4c31e677`），仅用于对外停采投影，禁止写回心跳。库闩证据边界见同计划 §2、§9。§3 `ingest_health` 不增值，`/meta/enums` 的键集合与版本沿用现行契约（`app/schemas/enums.py:IngestHealth`、`app/api/v1/meta.py:build_enums`）。本期不增加枚举条目，实现单如需下发须另行裁定，**未验证**。

**状态矩阵。** `HTTP`、`status`、`ingest` 按现行 `app/api/v1/health.py:overall_status`、`app/api/v1/health.py:_ready`、`app/api/v1/health.py:ingest_state`、`app/api/v1/health.py:check_redis_and_ingest`。`mairui_halt` 按本节提案。

| 场景 | HTTP | `status` | `ingest` | `mairui_halt` |
|---|---|---|---|---|
| 依赖均好，可信主心跳报告 `all` | 200 | `ok` | `ok` | `all` |
| 依赖均好，可信主心跳报告 `history` | 200 | `ok` | `ok` | `history` |
| 依赖均好，可信主心跳报告 `routine` | 200 | `ok` | `ok` | `routine` |
| 依赖均好，可信主心跳报告 `history_and_routine` | 200 | `ok` | `ok` | `history_and_routine` |
| 依赖均好，可信主心跳省略键（含旧端） | 200 | `ok` | `ok` | `unreported` |
| 依赖均好，未 PAUSE，心跳过期、缺失或现行解析判为非法 | 200 | `degraded` | `stale` | `unknown` |
| 依赖均好，全局 PAUSE | 200 | `degraded` | `paused` | `unknown` |
| 依赖均好，`ingest_state` 判 `ok`，但 `ts` 在未来、`leader` 非 `true` 或范围值非法 | 200 | `ok` | `ok` | `unknown` |
| 仅 DB 检查失败，Redis 可读 | 503 | `down` | 仍按 Redis 判定为 `ok`、`stale` 或 `paused` | 仍按同一 Redis 心跳和暂停状态判定，可取四个范围、`unreported` 或 `unknown` |
| Redis 检查失败，包括读取心跳或暂停状态失败 | 503 | `down` | `unknown` | `unknown` |

现行 `app/api/v1/health.py:_ready` 并行等待 DB 与 Redis 的检查。`app/api/v1/health.py:check_db` 将 DB 检查失败归为 `error`，该结果不短路 `app/api/v1/health.py:check_redis_and_ingest`。仅 DB 失败时仍读取 Redis 已由源码核实，503 的停采字段值归实现单验证。

**公开白名单。** 匿名 ready 和别名在既有健康结构上只追加 `mairui_halt` 的六个固定值之一。普通读口成功体只允许下节列出的字段和固定文案，须递归校验白名单。两处停采投影禁止返回内部 HALT 文件名、路径或内容、STOP 标记、密钥、证书、账户信息、配额、主机、IP、时间戳、运维理由、原始心跳、闩来源、清闩凭据、授权口径及其他诊断。匿名 ready 禁止返回 `alert` 对象或文案，既有 `checked_at` 仍为服务检查时点。授权口径只引用 [halt-visible.md §1](plans/halt-visible.md#1-目标与范围)的两列表。**HALT 永不自动清除。路由修好、计时届满、进程重启或横幅消失，都不能授权一次发送。**

**探针与兼容。** API `/health/live`、nginx `/health/live`、`/healthz`、Compose healthcheck、部署等待与收尾脚本均不读 ready 正文，停采不触发重启（#875，halt-visible.md §2「谁用探针」，已合入 main `4c31e677`，API 存活路由见 `app/api/v1/health.py:health_live`）。仓外监控和旧客户端是否按六字段严格校验 ready **未验证**。混合版本下客户端收到缺 `mairui_halt` 的旧正文或旧 mock 时，按 `unknown` 处理（#875，halt-visible.md §7，已合入 main `4c31e677`）。实现单须同步两个路由的 OpenAPI 200/503 模型、`前端/api/types.ts:HealthReady`、`前端/mocks/fixtures.ts:HEALTH_READY` 与 `前端/mocks/handlers.ts:routeHandlers`，更新 `tests/backend/api_app/test_health.py:READY_KEYS` 的精确字段断言及取值检查，并保留 `tests/backend/contract/test_contract_live.py:HEALTH_503_PATHS` 的 503 健康模型校验。同步与运行验收**未验证**。

#### 7.10.2 普通用户采集停采状态（待实现）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/ingest/status` 🔒 | 普通用户只读采集停采状态。提案契约，待实现，现行代码无此路由。路由、响应与失败路径**未验证**。出处为 #875（halt-visible.md §3，已合入 main `4c31e677`）。 |

**鉴权。** 沿用 §1.3、§4 与 `app/auth/deps.py:current_auth`。有效会话且账号为 `approved` 时，普通用户和管理员均可调用（200）。匿名、会话失效或会话对应用户不存在／已注销返回 `401 AUTH_REQUIRED`，有效会话对应账号非 `approved` 返回 `403 ACCOUNT_NOT_APPROVED`（`details` 按 §4）。GET 不触发 CSRF 校验（`app/auth/deps.py:UNSAFE_METHODS`）。本路由适用普通用户鉴权，`app/auth/deps.py:current_admin` 的 `404 NOT_FOUND` 隐藏规则适用于 `/admin/*`。

**成功响应。** 仅含以下两个必填键，响应头为 `Cache-Control: no-store`（#875，halt-visible.md §3，已合入 main `4c31e677`）。

| 字段 | 类型与取值 |
|---|---|
| `mairui_halt` | `string`，六个固定值及可信主心跳判读见 §7.10.1。 |
| `alert` | `{key: "mairui.halted", level: "critical", message: string}` 或 `null`。四个已报告范围各返回一条固定告警，`unreported` 和 `unknown` 返回 `null`。对象的键、级别及文案沿用 `app/licences/ingest_status.py:_halt_alerts`、`app/licences/ingest_status.py:_HALT_MESSAGES`。 |

| `mairui_halt` | 固定 `alert.message`（与 §7.9 完全相同，出处 `app/licences/ingest_status.py:_HALT_MESSAGES`） |
|---|---|
| `all` | 麦蕊全部采集已暂停（含实时行情、分时、历史日线和例行日线） |
| `history` | 麦蕊历史日线采集已暂停 |
| `routine` | 麦蕊例行日线和分时采集已暂停，日线补缺和多日回补也受影响 |
| `history_and_routine` | 麦蕊历史日线、例行日线和分时采集已暂停 |

鉴权成功后，仅观测读取失败（如 Redis 心跳不可读）返回 200、`mairui_halt: "unknown"`、`alert: null`。鉴权依赖自身故障仍走原鉴权失败路径，禁止降级成 200（#875，halt-visible.md §3，已合入 main `4c31e677`）。并发或重复 GET 均零入队、零外呼、零业务写库，观测部分只读 Redis 心跳与暂停键；每次成功取到会话都续期空闲 TTL，上限为绝对期限的剩余时间。会话吊销沿用现行鉴权（`app/auth/deps.py:current_auth`、`app/auth/sessions.py:SessionStore.get`）。

**首页消费。** 8080 `/` 跳转 `/today` 与直接访问 `/today` 均由 AppShell 在登录后读取本端点。停采提示以可访问的状态提示原样显示服务端文案，与 `GET /me` 的 `data_licence_status` 驱动的证书横幅并列，两者可同时展示。`/me`、`/today` 的响应和首页既有数据日期沿用现行口径。`unreported` 撤去停采提示。`unknown`、接口缺失或读取失败时固定显示「采集状态暂无法确认」（#875，halt-visible.md §3、§7，已合入 main `4c31e677`，前端文案由前端单落地，**未验证**）。两种观测值均不得显示「已恢复」。页面在前台刷新，切回窗口立即重取，切换账号或退出丢弃旧结果。页面不得访问 `/admin/*`，不得提供清闩、恢复或重试采集按钮。现行路由、外壳与证书横幅见 `前端/app/routes.tsx:routes`、`前端/components/AppShell.tsx:Shell`、`前端/api/queries.ts:useMe`、`前端/components/LicenceBanner.tsx:LicenceBanner`。现行前端无此停采提示，待实现。轮询频率、两入口接入及混合版本回退行为**未验证**。

**与管理端联动。** `GET /admin/ingest/status` 与普通读口共用 §7.10.1 的可信主心跳判读及四条固定文案。管理端保留现行鉴权、`heartbeat` 与 §7.9 的 `mairui.halted` 规则，管理响应不增 `mairui_halt`（`app/auth/deps.py:current_admin`、`app/api/v1/admin.py:get_ingest_status`、`app/licences/ingest_status.py:_halt_alerts`）。§7.9「补采缺口只读告警」（#873 auto-backfill.md「可观测性与人工闸门」，已合入 main `e040a50a`）的 A2 八个告警键、`daily_bars_gapfill` 与其和 `mairui.halted` 的并存规则均归 §7.9 管理读口。本节不增第九键，A2 开关开启或关闭均不影响普通读口（#875，halt-visible.md §8，已合入 main `4c31e677`）。A2 与新增读口的联动**未验证**。

#### 7.10.3 逐入口验收（L-042/043）

以下为实现单待验项目，依据 #875（halt-visible.md §3、§6–§8，已合入 main `4c31e677`），运行结果均**未验证**。读侧回退先撤对应监控、横幅与轮询，再撤对应读口扩展，按同计划 §7 复验匿名 ready、别名、普通首页和管理员 GET。

| 受影响入口 | 验收要点 |
|---|---|
| `/health/ready` | 匿名用虚构心跳和固定时钟覆盖鲜度恰达阈值和刚超过阈值，按 §7.10.1 矩阵逐项比对 HTTP、`status`、`ingest` 与 `mairui_halt`。200/503 均通过七字段健康模型校验，正文无告警或原始诊断。 |
| `/health` | 固定时钟分别请求别名和 ready，核对正常、单域停采、PAUSE 和依赖失败时的响应码及逐字段一致性，`checked_at` 为 `+08:00` 秒精度。 |
| `GET /ingest/status`（新） | 普通 approved 用户和管理员均 200，匿名及失效会话 401，账号非 approved 403。四域各一条定文案，其余 `alert=null`。核对 `no-store`、递归白名单、观测失败的 200/unknown 与原鉴权失败路径，并发与重复 GET 无入队、外呼或业务写库增量。 |
| 8080 `/` → `/today`、直接 `/today` | 普通用户持 active 证书时逐域可见，和证书告警并存时均可读。切回窗口重取，换账号或退出丢弃旧结果。`unreported` 撤提示，`unknown`、接口缺失或读取失败均显示「采集状态暂无法确认」，两者均无恢复文案。核对首页原数据日期、无管理 GET 与恢复按钮。 |
| `GET /admin/ingest/status`、`/admin/ingest` 页面 | 匿名或普通用户 GET 为 404，页面显示 404。管理员逐域得到与普通读口同文案的一条 `critical`，排在同级 `master.*` 前。PAUSE、心跳过期、非法范围或解除后下一可信心跳未报告范围时均无此键。`heartbeat` 及 A2 联动按 §7.9 和同计划 §8 回归。 |
| API `/health/live`、nginx `/health/live` | API live 恒 200 且不查依赖。nginx live 转发该结果，上游停止时转发失败。仅设 HALT 时 API 和 nginx 原探针仍通过。 |
| `/healthz`、部署等待与收尾 | 网关存活时 `/healthz` 自答 200。仅设 HALT 时 Compose 探针、部署 healthy 等待及 live 冒烟照常通过，无停采导致的重启。监控按 ready 正文区分停采、状态无法确认与依赖故障。 |

---

### 7.11 Phase 2 后续最小补充（T-A24；status: draft）

本节是待派单的设计契约，**status: draft** 是文档状态，不是响应字段或新增生命周期枚举。仅新增一个读端点，其余补足既有接口的字段/行为。实施任务须同步 OpenAPI、客户端类型和对应定点测试后再认定交付；没有实现时不得以空壳 200 冒称可用。既有 §1.3 鉴权/CSRF、§5.4 模拟隔离和 G1–G7 均不变；本节不授权任何外部调用。

#### 7.11.1 六维日报（status: draft；P2N-01/04/05）

在 §5.3 `DailyReport.stocks[]` 增加：

| 字段 | 类型 | 说明 |
|---|---|---|
| `analysis_snapshot_id` | `string(uuid) \| null` | 该股六维事实的不可变快照；无快照或旧版日报为 null |
| `dimensions` | `DailyDimensionAnalysis[] \| null` | 新生成的非 removed 行恰好六项，按 §3 dimension 顺序；旧版日报、removed 行为 null，不伪装成已完成六维分析 |

**日报顶层时点与账户金额（T-A29，P2N-05d）**：
- 顶层 `data_as_of` = 本份日报实际用到的各部分（`market`、`account` 计价、各 `stocks[]` 与其 `dimensions[]`）中**非 null `data_as_of` 的最早值**（取最旧，保守）；全部为 null 时为 null，`data_status=unavailable`。不取生成时刻 `generated_at` 代替。
- `account` 为 null：未指定账户且用户没有任何账户/持仓/现金记录，或账户数据整体无法计算（此时 `gaps` 含 `{key:"account", reason}`）。
- `account` 非 null 时：`total_assets`、`cash` **不为 null**，口径与 §7.2 `/portfolio` 相同（无现金记录 `cash="0.00"` + gap `cash`；无现价按成本估算并使 `data_status=partial`）；`position_pct` 仅在 `total_assets=0` 时为 null；`pnl_day` 在缺上一交易日持仓快照或任一持仓缺昨收时为 null 并记 gap `account.pnl_day`，不填 0。
- 旧版日报读取投影不回写；旧记录缺顶层 `data_as_of` 时投影为 null。

`DailyDimensionAnalysis`：`{dimension: dimension, facts: TextWithEvidence[], feature_refs: [{feature_key: string, status: "declared"|"verified_doc"|"verified_live"|"gap"|"deprecated"|null, evidence_ids: string[]}], data_status, data_as_of: string(datetime)|null, gaps}`；`data_status`/`gaps` 用 §1.1。

- `facts` 只描述快照中已知的事实，引用本份日报顶层 `evidence`；同股证据沿用 §5.3 的代码前缀，不能悬空。未知指标的 `Evidence.value=null`，并记对应 gap；完全无来源时 `facts=[]`、`data_status=unavailable`、`data_as_of=null`，不补 0、不判 neutral。`feature_refs.status=null` 表示未登记，不能视为 verified_doc。
- 六维是**事实覆盖**，不是六个新交易策略：技术/资金/基本面/情绪/板块与大盘/消息各列已知事实或缺口；不为凑满维度发明阈值、分数、看多看空结论。规则观点继续读 §5.2 的 `dimension_matrix`，只含实际启用策略；不把无规则的事实行塞入矩阵或置信度公式。
- 字段等级与取数完整性独立：有 declared 数据不代表通过 G2；verified_doc 最多支持 simulating。F23 标题展示不等于风险识别验收，公告仍仅标题与原文链接（§5.1），不新增正文/摘要资讯能力。
- `analysis_snapshot_id` 对应生成时刻的本人数据。历史日报只在读取投影中补 null，不更新旧正文；新输入产生新 revision。一个维度失败不阻断其他维度或整份日报，顶层汇总对应 gaps。

#### 7.11.2 风控设置与可判定性（status: draft；P2N-02/08）

沿用 §7.5 `GET/PUT /risk-controls`（不分页）。GET 返回六项有效设置；PUT 请求项 `{control, enabled: boolean, params: object}`，只覆盖所提交的 control，未提交项保持原值；返回完整六项有效设置（含只读 `source`）。同一 control 重复、未知键或参数类型错误 → `400 VALIDATION_ERROR`；合法类型但超出配置 min/max、区间 min > max → `422 RISK_CONTROL_INVALID_PARAMS`。整次更新原子提交，不部分写入；默认值以 plan §6.1 配置为准，允许范围见下表（T-A25）。

| control | params 的键（类型） |
|---|---|
| `stop_take` | `long_horizon_default_stop_pct: string(decimal)`、`clamp_to_price_limit: boolean` |
| `position_cap` | `single_position_max_pct: string(decimal)` |
| `total_exposure` | `regime_ranges: {uptrend: [string(decimal), string(decimal)], range: 同上, downtrend: 同上}`、`regime_confirm_days: int` |
| `sector_concentration` | `sw_l1_max_pct: string(decimal)`、`concept_max_pct: string(decimal)` |
| `loss_streak_drawdown` | `closed_loss_streak: int`、`drawdown_from_peak_pct: string(decimal)`、`strategy_sim_fail_streak: int`、`pause_on_trigger: boolean`、`pause_days: int` |
| `plan_violation` | `checks: string[]`（只取 plan §6.1 已列的五种检查，不接受自定义表达式） |

**参数范围（T-A25 裁定，status: draft；前端表单与后端校验共用）**：闭区间；百分比为 string(decimal)，最多 2 位小数；int 必须为整数；boolean 无范围。超出 → `422 RISK_CONTROL_INVALID_PARAMS`（`fields[]` 指明键）。

| control | 键 | 默认 | min | max | 说明 |
|---|---|---|---|---|---|
| `stop_take`(RC1) | `long_horizon_default_stop_pct` | -20 | -50 | -5 | 必须为负；关闭 RC1 用 `enabled=false`，不用 0 |
| `stop_take`(RC1) | `clamp_to_price_limit` | true | — | — | boolean |
| `position_cap`(RC2) | `single_position_max_pct` | 20 | 5 | 50 | 沿用 plan §6.1 ◇ 5–50 |
| `total_exposure`(RC3) | `regime_ranges.uptrend` | [60, 90] | 0 | 100 | 每个区间 `0 ≤ 下限 ≤ 上限 ≤ 100`；下限 > 上限 → 422；三档之间不强制单调 |
| `total_exposure`(RC3) | `regime_ranges.range` | [40, 60] | 0 | 100 | 同上 |
| `total_exposure`(RC3) | `regime_ranges.downtrend` | [0, 30] | 0 | 100 | 同上 |
| `total_exposure`(RC3) | `regime_confirm_days` | 2 | 1 | 5 | 交易日；须与 F25 计算一致，改动只影响提示口径 |
| `sector_concentration`(RC4) | `sw_l1_max_pct` | 40 | 10 | 100 | 100 等于不预警，但仍为 enabled |
| `sector_concentration`(RC4) | `concept_max_pct` | 50 | 10 | 100 | 概念数据未接入时该项 unknown + gap |
| `loss_streak_drawdown`(RC5) | `closed_loss_streak` | 3 | 2 | 10 | 已平仓笔数 |
| `loss_streak_drawdown`(RC5) | `drawdown_from_peak_pct` | 10 | 3 | 50 | 正数，表示自高点回撤幅度 |
| `loss_streak_drawdown`(RC5) | `strategy_sim_fail_streak` | 5 | 3 | 20 | 模拟跟踪次数 |
| `loss_streak_drawdown`(RC5) | `pause_on_trigger` | true | — | — | boolean |
| `loss_streak_drawdown`(RC5) | `pause_days` | 5 | 1 | 20 | 交易日；仅 `pause_on_trigger=true` 时生效 |

- 范围放在后端常量/配置校验中（与 `config/risk_controls.yaml` 默认值同源），不放进用户可改项；系统默认值本身必须落在范围内（启动校验）。
- 前端输入控件按本表设 min/max/step（百分比 step 1，可输 2 位小数）；“恢复默认”取各项的 `default`（见下）。

**T-A26 裁定（status: draft；P2N-02 缺口）**：

1. **GET/PUT 响应的 `default`**：每个 control 元素为 `{control, enabled, params, source, default: object}`。`default` 与 `params` 同形（同键、同值类型），值取系统默认（plan §6.1 / `config/risk_controls.yaml`），用户覆盖不改变它；只读，PUT 提交时带 `default` → `400 VALIDATION_ERROR`（未知键）。`enabled` 的系统默认六项均为 `true`，不单独返回。
2. **RC1 价格触发（MVP）**：价格一律用**不复权**实际成交价，与 `stops` 同口径；不用 qfq（F16–F18）比较。
   - 盘中：只用新鲜的最新价（未超 `realtime.yaml` 的 `stale_threshold_s`）；`last ≤ stop_loss` 触发止损，`last ≥ take_profit` 触发止盈；最新价缺失或过期 → 该项 `unknown` + gap，不判定。
   - 收盘后（日线入库后）补判：当日 `low ≤ stop_loss` 记止损触发，`high ≥ take_profit` 记止盈触发；同一日两者都满足按**止损**记（保守）。事件时点 = 盘中为该价格时间戳，收盘补判为当日 15:00（北京时间）。
   - 持有期间发生除权除息后，原 `stops` 不自动换算，该项 `unknown` + gap（`stops_ex_rights`），直到重新生成 `stops`。
   - 触发只产生风控事件与提醒，不改动作、不下单、不阻止 sell/reduce。
3. **时间止损 `time_stop_days`**：按**交易日**（交易所日历，个股停牌日照常计数）。起点 = 第 0 天：持仓取当前这段持仓的首笔买入成交日（清仓后重开重新起算），尚无成交的建议/计划取其生成日（as_of 所在交易日）。第 N 个交易日**收盘后**仍持有即触发（边界当天算，计入第 N 天），事件时点为该日 15:00（北京时间）。起点或成交缺失 → `unknown` + gap，不推断。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/risk-controls/evaluation` 🔒 | **新增**。`?security_code=` 必填，`&account_id=` 可选（默认账户同 T-A12）。只读本人已有缓存/持仓/设置，不拉取、不写事件或建议 → `200 RiskEvaluation`。参数错误 400，证券不存在或账户不存在/他人账户 404。 |

`RiskEvaluation`：`{account_id: uuid|null, security_code, name, snapshot_id: uuid|null, evaluated_at: string(datetime), controls: [{control: risk_control, enabled: boolean, state: "ok"|"triggered"|"unknown"|"disabled", flags: RiskFlag[], gaps}], evidence: Evidence[], DataStatusBlock}`。

- controls 恰好六项，按 RC1–RC6 排列；就所选证券评估单股项并附适用的账户/策略项。`flags[].evidence_ids` 指向本响应 evidence；snapshot_id 是读取依据的快照，完全无数据为 null。
- enabled=false → disabled，可保留 RC1 关闭警示但不施加该项门控；已知触发 → triggered（仍可带部分输入 gap）；所需输入齐全且未触发才 ok；否则 unknown + gap，flags 可为 []。未接通 RC5/RC6 时是 unknown，不冒充 ok 或 disabled。
- RC3 沿用 F25，不用卡片的 F50 代替；F25 null → “大盘环境未知”、partial、无 RC3 门控。RC2/RC4 缺分母/归属时额度未知（quantity_cap=null），不是无限额度或零额度；不得因此消除其他可执行性原因。未分类不触发 RC4。RC1–RC4 阈值、取整及 buy/add 门控仍按 plan §2.5.6/T-A15/T-R21，绝不改动作或阻止 sell/reduce。
- 当前评价不能回写历史建议；建议仍读取生成时的风控标记与 gap。实际风控事件由业务作业幂等写入，复用 §7.5 的 RiskEvent，不增加第二套事件状态机。
- **T-A33（R4）**：`RiskEvaluation` 的 `DataStatusBlock.data_as_of` 取参与判定各输入时点中**最早**的非空值，全空为 null（同 T-A29 日报口径，不取最新、不取 evaluated_at）。

**风控估值截点及后续事项**（T-A1207-RISK-LOOKAHEAD-A；待实现，单 B 合入前现行代码未满足）

| 事项 | 目标口径 |
| --- | --- |
| 评估截点 | 即时风控、建议风险项（含候选信号归档）、计划草稿和日报估值的同一请求或作业只冻结一次带时区的 `evaluated_at`，全程沿用为 `as_of`。其中本人日线收盘按 [T-A232 §2.1](contracts/T-A232-quote-semantics.md#21-市场收盘与日线终值) 先筛后选，市场证据须证明实际使用的版本在截点可用，缺少必要输入按既有 `unknown` 与 gap 规则处理。 |
| 许可（编排者 12-07 19:13 裁定） | 即时风控按评估时点本人当前有效的许可判断；历史回放暂不要求证明当时持有许可，仍按本人现行有效许可筛选，结果须注明「许可按现行」。 |
| 单 G（编排者 12-07 19:13 裁定） | 交易日 17:30 日终作业迟跑时，成员集合与日报估值均以该交易日北京时间 17:30 冻结。待实施，B–E 合入后派单。就绪批次是否一并冻结，编排者 19:13 裁定未提及，未验证。 |
| 单 F（编排者 12-07 19:13 裁定） | 待办，B 合入后对存量建议和草稿只读盘点，分别统计存在晚到、未定稿或异许可候选行的产物数，确实选中此类行的产物数，以及反事实重评会改变门禁的产物数。三个计数齐备后由编排者决定标注还是重算，改动存量产物前须报编排者。 |

**RV-04 RC6 未接通检查**：`feedback.plans._assess` 对不在 `SUPPORTED={"opposite_side","qty_over_plan"}` 的检查产出 gap key 前缀 `plan_check_not_connected:`。当前稳定的三个 key 为 `plan_check_not_connected:held_after_invalidation`、`plan_check_not_connected:buy_without_stop`、`plan_check_not_connected:buy_during_wait`（见 `src/backend/app/feedback/plans.py` 的 `_assess`）。RC6 启用时，已知触发优先于缺口，`RiskEvaluation.controls[RC6].state` 为 `triggered`，保留触发 flag 与所有已有 gap，包括上述三项。无已知触发且有缺口时为 `unknown`。两种情形均不得写成 `ok` 或 `disabled`。RC6 触发仅产生提示性 `WARNING`，`gated_actions=[]`，不阻断候选、不改变候选动作（见 `plans.py` 的 `_assess`）。状态优先级见 `src/backend/app/risk/evaluation.py`，主线自检 `src/backend/selfchecks/test_p2n08_plans.py::test_existing_evaluation_adapter_bindings_disabled_and_partial_not_ok` 断言 `triggered` 与三个 gap 共存且 `gated_actions=[]`。只复用既有 gap_reason（如 `no_source`）与错误码，不新增枚举或 HTTP 错误码。

RV-04 验收（按入口）：

- `GET /risk-controls/evaluation`：启用 RC6 并包含上述三个未接通检查时，无触发则断言 `unknown` 与三个 gap key；另有触发则断言 `triggered`、对应 flag 与同样的三个 gap key。
- 候选原因投影、`GET /candidate-signals`、`GET /non-executable-reasons`：两种情形均核对保留三个 gap，`triggered` 时另核对保留触发 flag。`unknown` 不得投影为可执行或已通过。
- `POST /non-executable-reasons/{id}/release`：沿既有 `machine_checkable` 规则处理。

**RS-03 止损后冷静期（T-A26 RC1 事件链；T-M1206-CD-02 / CD-03）**：默认配置沿用 `config/risk_controls.yaml`。仅开启 `cooling_off_after_stop.enabled` 时，RC1 止损剧集可创建自动限制；仅止盈或仅时间止损不创建。冷静期阻断不改变候选动作。CD-02 的固定头依据保留如下，CD-03 验收见 §9。

- 已生效（#842@0e7360f0）｜开关与传参。`risk.worker.task` 和 `assembly.archive_conclusions` 都从有效配置传 `cooling_off_days`。开关关闭时传 `None`，照常记录 RC1 事件，无新增自动限制，手工限制沿原逻辑生效。文件默认 `enabled=false`、`days=3`。现有个人风控覆盖仅适用 RC1–RC6，是否开放 RS-03 本人覆盖未验证。
- 已生效（#842@0e7360f0）｜裁定③。取同剧集 active 止损投影中最早的有效 `rc1.event_at:stop_loss`，按北京时间换日，止损日之后第 N 个开市日 15:00 到期，止损当日一律不计。N 取配置 `days`，N 的研究出处与取值依据未验证，由策略研究员确认。
- 已生效（#842@0e7360f0）｜证据与评估时点。归档取批内最晚的候选创建时点，worker 取本次检查时钟。止损证据须由该项风控 flag 引用、带时区，且不晚于来源投影及本次评估时点。止损时点缺失、畸形或无时区且无其他有效证据时保留事件，记 `no_source`。新剧集的 `triggered_at` 候选时点晚于评估时会触发 `risk_event_time_invalid`。补查跳过缺 `evaluated_at` 的来源投影，畸形值可使 SQL 时间戳转换失败。`record` 直接读取、解析并比较最新历史投影的 `evaluated_at`，缺值或坏值可报错，早于最新已存评估的调用被跳过。
- 已生效（#842@0e7360f0）｜日历与补算。从止损日逐自然日核对日历行至到期日，缺起点、缺中段（含休市日）或开市日不足均记 `no_source`，不建限制。配置只接受正整数天数，直接向记录入口传非正数亦记 `no_source`。后续评估可重试未占位剧集，其他历史剧集按 `max(days, 0) × 3 + 14` 个自然日回看，参数依据未验证，当前止损剧集不受此窗口限制。到期不晚于本次评估时刻和数据库实时时钟两者中的较晚者时不补建，无缺口告警。
- 已生效（#842@0e7360f0）｜缺口由 `logger.warning` 记 `no_source`、公开剧集 ID 和缺因。worker 只返回处理计数。缺口无持久化记录，长期审计是否满足要求未验证。
- 已生效（#842@0e7360f0）｜来源与幂等。0058 新增可空 `source_risk_event_id`，引用公开 RiskEvent 剧集 ID，部分唯一索引为 `(user_id, source_risk_event_id) WHERE source_risk_event_id IS NOT NULL`。软删行仍占位，同剧集不重建，新剧集可建，手工限制该列为空。软删占位的独立业务定稿未验证。
- 已生效（#842@0e7360f0）｜解除条件。`COOLING_OFF` 的 `release_condition` 为 `kind="time"`、`at` 为汇总截止的 ISO 时点或 `null`、`check_on=["schedule"]`、`machine_checkable=true`，`expr`、`event`、`action` 均为 `null`。`human_text` 当前为「冷静期结束」，专用文案定稿未验证。
- 已生效（#842@0e7360f0）｜裁定②的既有路径。候选写入按创建时命中的手工和自动冷静期取最晚 `until`，任一无限期则为 `null`。到期或删除重查再取创建时命中且重查时仍有效的集合，由 `_refresh_cooling_deadline` 同步更新已有 active 原因的 `release_condition.at` 和 `next_check_at`。较长限制被删除后允许提前截止。`risk.events/worker` 负责建限制，截止刷新由候选原因重查路径执行。
- #865@90791172 源码已核｜裁定②的归档路径。全批限制就绪后按 §7.5 聚合，为本批命中的候选挂原因或刷新已有 active 原因截止，首版建议使用阻断后的投影（`workers/assembly.py:archive_conclusions`）。截止等于检查时刻视为到期，机器原因不得手动解除。
- #865@90791172 源码已核｜裁定①。末因解除与原草案恢复见 §6.0、§7.7（`signals/service.py:release_last_reason/transition`）。
- #865@8c26fc4d 源码与同头用例已核｜裁定④涉及的事务首锁统一入口须在首笔业务写前完成键发现，按统一顺序预锁（同表按主键升序），锁后复核范围变化时由外层持锁入口在保存点回滚后重做。实现见 `signals/locks.py:verified/discover_before_write`，保存点回退见 `test_scope_rollback_releases_rows_before_advisories`，逐入口首锁与并发证据见 §9。
- 看门狗超时、预锁批量取值及吞吐影响未验证，由实现方在验收回执登记。
- 已生效（#842@0e7360f0）｜裁定⑤。到期检查维持 API 与草案惰性触发，独立 Celery 到期 worker 不在 CD-03 范围。

**CD-03 状态**：实现最终头 #865@8c26fc4d，同头 CI run 47983104495 `success`，隔离真 PG 专项结果见 §9。CD-02 交接的五个专项节点已在同头通过，见 §9 归档验收，含同刻两种阻断、先处理候选和 `released`/`drafted` 重新阻断。

**RS-04 RC5/RC6 现值**：`loss_streak_drawdown`（RC5）和 `plan_violation`（RC6）在 `GET/PUT /risk-controls` 与 `RiskEvaluation` 中均保持 `enabled=true`。RC5 的 `pause_on_trigger=true` 也保持现值。RC5/RC6 阈值沿 `config/risk_controls.yaml` 现值【未验证】，不得因止损后冷静期或同模板冷却仍未接入而改成默认关闭。仅止损后冷静期与同模板冷却两项未实现能力可以写默认关闭。参数类型或范围错误继续返回 `422 RISK_CONTROL_INVALID_PARAMS`。

RS-04 验收（按入口）：

- `GET/PUT /risk-controls`：断言 RC5、RC6 的 enabled 与 RC5 `pause_on_trigger` 保持 true，阈值不被客户端默认覆盖。
- `RiskEvaluation`：断言 RC5/RC6 未接通时为 `unknown`+gap，不冒充 `disabled`，现值开启仍参与评估。
- 候选门控：RC5 触发按现值生成已有原因与门控（含 `pause_on_trigger=true` 的暂停）；RC6 触发只断言保留触发 flag 与 `WARNING`，`gated_actions=[]`，不阻断候选（见 RV-04）；参数错误只走 `RISK_CONTROL_INVALID_PARAMS`。

**T-A52 裁定（status: 生效（T-A69，隔离 PG 复验 T-O54 与 tb95 22/22 T-T36b 通过后）；「清除覆盖」接口，v0.2.9 内；docs/reviews/T-A52-risk-control-reset-ruling.md）**：

1. **语义**：`DELETE /risk-controls/{control}` 删除**操作者本人**该 control 的 `scope='user'` 覆盖、恢复继承（文件默认 → system 行 → 本人 user 行链回退），不是删除配置本身。**权限边界（用户裁定）**：只能删除本人 user 行；system 行与文件默认一律不可经本接口删除或改动；普通用户对 system 行无任何写/删路径（变体形状一律 `404 NOT_FOUND`，隐藏存在性，不提供 403 探测面）；不设管理员跨用户重置；system 行管理入口属独立管理员功能，不在本契约范围。
2. **响应与幂等**：`200 list[RiskSetting]`（六项，与 GET/PUT 同形，删除即刷新）。无本人覆盖时重复清除 → 200、状态不变、无新增副作用（幂等终点「本人无覆盖」），不追加历史与审计。
3. **鉴权/CSRF/顺序**：沿 §1.3——未登录 401、非 approved 403 ACCOUNT_NOT_APPROVED、缺/错 CSRF 403 CSRF_FAILED、未知 control 404；判定顺序按 §1.3 v0.2.9 #30，解析不先于认证与 CSRF。
4. **存储（迁移 0028）**：`risk_control_settings` 加 `override_active boolean NOT NULL DEFAULT true`；清除置 false，user 行读取（effective_config/entries）一律加 `override_active=true` 过滤；历史与 FK 不动，`risk_control_settings_history` 追加一行 `enabled=null, params=null` 表「清除」；PUT 再覆盖时置回 true。不物理删行（append-only 与 FK 完整）。
5. **审计**：`risk_control.reset`，`actor_id=操作者本人`、`target_type=risk_control_setting`、`target_id=被清 user 行 id`（幂等重放 target_id=null 且不写审计）、`detail={control, history_id, had_override}`；actor 与行属主必须一致（「只有本人动本人」核对口径）。
6. **position_cap 终点**：清除后若 profile `max_single_position_pct` 非 null 则生效、`source=user`，否则文件默认、`source=system`——「回到继承」而非「回到文件默认」，前端按返回值展示。
7. **并发**：与 PUT 共用既有 advisory lock（同 owner 串行）；只删指定 control，不批量。
8. **T63 验收**：PUT 改值 → DELETE → GET 回继承值且 `source` 相应变化；幂等重放零副作用；清除后求值链路立即用继承值，无需重启；每两次真实清除间幂等重放不产生新 history/审计。负例集（401/403 CSRF/404 未知 control/404 变体/幂等 200/并发串行等）见裁定文档 §D9，随 T-B95 定点用例。
9. **回滚指引（T-A72 修订，取代 T-A69 版「保持 0028」；依据 docs/reviews/T-A70-tb99e-0029-review.md 与 0029 源码）**：
   - **代码下限**：不得回退到 T-B98b 之前（team-b 原提交 f20fd83，主线拣入后为 2442b9d）。更早的代码不认 `override_active`，会把已清除的覆盖重新当作有效；旧代码 PUT 也不会把它置回 true，新代码会静默忽略用户的新值。此外，部署到用户库的代码**必须包含 0029 迁移文件**（`src/backend/migrations/versions/0029_tb99e_gate_bindings.py`，blob 05774fe，T-B109 只入链此一个文件，不带门控应用代码），否则启动检查因库版本不在代码迁移链内而拒启。M6 部署后（T-A77），还必须包含 0030（`0030_ta73_purge_gate_facts.py`，`down_revision=0029`）。
   - **库版本**：M6 合入前库保持 0029；M6 部署时升到 0030（T-A77）。迁移链为 …→0028→0029→0030 线性单 head。0030 只新建两个 `ops` 函数，不改表、不动数据；降回 0029 只删这两个函数，但不得降到 0029 以下（见下条）。
   - **0029 不可降级（作废 T-A67 §10 第 4c 步「降到 0028」）**：0029 downgrade 在 `ingest_private.mairui_gate_scopes` 或 `mairui_gate_bindings` 任一非空时直接抛出 `mairui_gate_facts_require_authorized_archive` 并拒绝（0029:85-92）；scope 行没有删除路径（aia_ingest 对 scopes 只有 SELECT/INSERT/UPDATE，0029:78）。用户库已有绑定（T-O45），所以 0029 按单向迁移处理。不得为了能降级而删除或改写绑定行、scope 行；错误信息中的「authorized archive」目前不存在，另立 0030 待办（docs/reviews/T-A72-0030-backlog.md）。0028 层的规则不变：有 `override_active=false` 行时 0028 downgrade 拒绝，不得为降级删除或改写 false 行（历史不可变，改写等于捏造用户没设过的值）。
   - **部署顺序**：先停全部 api/worker/ingest 进程，再迁移，再启动新代码；不得让未重启的旧进程连新库。任何操作前先执行 `deploy/scripts/db-backup.sh` 并做恢复演练；不 `alembic stamp`，绝不 `down -v`。修正只能写在 0030（以 0029 为 `down_revision`），不得改动 0029 文件本身。
   - **用户电脑上未跟踪的 0029 文件**（已核对 blob 与入库版一致，05774fe）：经用户批准后由运维执行：① 停 api/worker/ingest（`docker compose stop`）；② db-backup.sh 备份并对 dump 做恢复演练，记录 sha256；③ 把未跟踪副本移到仓库外的备份目录（部署验证通过后再删）；④ 清掉 `__pycache__` 中 0029 的 pyc；⑤ ff 更新到含 M6 的提交，确认 `git status` 干净、0029 blob 仍为 05774fe；⑥ 用 up.sh 启动（T-A77 修订，取代原「不执行 upgrade」）：compose 按 migrate（0029→0030）→ timescale-apply → db-roles（单事务）→ 应用服务的顺序启动，前一步失败则应用服务不启动；⑦ 启动后立即在 db-roles 容器里跑 verify-roles，并核对 `alembic current` 与 `alembic heads` 均为 0030。verify-roles 非 0 时立即停全部应用服务、保留备份、报架构师。迁移前不得对 0029 库跑新版 verify-roles（缺 gate 函数必判 FAIL，不是故障）。若比对或库内对象（schema/触发器/函数定义）与入库版不一致，则冻结不更新，按 T-A70 评审第 6 节由架构师写收敛的 0030。
   - **grants 口径（以 T-O57 为准）**：`deploy/db/roles/grants.sql` 的通配授权排除 `ingest_private`，只给 aia_ingest 最小权限（与 0029 一致）；**aia_api、aia_maint 不得获授 `ingest_private` 的任何权限**，verify-roles 对二者做 permission denied 反例。RLS（0029:30-35）只是第二道屏障，不能替代授权排除。0030 的 `ops.gate_user_refs`、`ops.purge_user_gate_facts` 只授 aia_maint EXECUTE，aia_api、aia_ingest、PUBLIC 一律不授（T-O60/T-O61）。

#### 7.11.3 模拟跟踪结果（status: draft；P2N-03/05/08）

细化 §7.8 `GET /suggestions/{id}/tracking`：他人/不存在的建议返回 404；本人的建议返回 `200 {t1: Stat, t5: Stat, t20: Stat, results: TrackingResult[], DataStatusBlock}`。无结果 results=[] 并列 gap；GET 不触发行情拉取或补算。

`TrackingResult`：`{strategy_version_id: uuid, instance_id: uuid|null, action: action, horizon_days: 1|5|20, state: "pending"|"complete"|"untradable"|"excluded"|"unavailable", entry_at: datetime|null, entry_price: string(decimal)|null, exit_at: datetime|null, exit_price: string(decimal)|null, benchmark_code: string, benchmark_entry_price: string(decimal)|null, benchmark_exit_price: string(decimal)|null, return_pct: string(decimal)|null, benchmark_return_pct: string(decimal)|null, excess_pct: string(decimal)|null, max_drawdown_pct: string(decimal)|null, max_runup_pct: string(decimal)|null, direction_correct: boolean|null, invalidation_triggered_at: datetime|null, exclusion_reason: string|null, price_basis: "qfq", cost_applied: boolean, evidence: Evidence[], evidence_ids: string[], gaps}`。

**RV-05 时点边界**：T+1 可卖日下界只约束真实或模拟卖出执行时点与持仓 `sellable_qty`，不得用于信号触发、观察起点、命中判定或 RC1 事件时点。按 `docs/plan.md` §2.8 与 `src/backend/app/tracking/engine.py`，`TrackingResult.exit_at` 是建议生成后第 N 个交易日收盘的观察端点，不受可卖日约束。盘后生成的买入建议在下一交易日开盘模拟买入，T+1 区间收益观察至买入当日收盘，早于按买入日起算的可卖日。RC1 触发沿 §7.11.2 T-A26 第 2 点（不复权、盘中新鲜最新价、收盘后当日 low/high 补判、同日两者都满足按止损、事件时点为价格时间戳或当日 15:00 北京时间），买入当日的触发不得因 T+1 延后或漏记。独立 `sellable_at` 字段主线未有，本契约不新增字段，标“需后端，未验证”。

RV-05 验收（按入口）：

- `risk.rc1`：核对买入当日盘中或收盘补判的触发事件时点。
- tracking engine：断言观察端点 `exit_at` 仍为建议生成后第 N 个交易日收盘，盘后买入建议的 T+1 观察止于模拟买入当日收盘，并保留 `t1.*` 证据与 gap。
- 真实或模拟卖出执行：断言执行时点不早于按买入日起算的可卖日。

本节遵守 §7.8.4「RV-03 边界」；`TrackingResult` 只用于模拟跟踪并保留“模拟，不代表实际收益”免责。模拟跟踪聚合的 `profit_loss_ratio` 沿 T-A27② 取毛 `return_pct`，`cost_applied=false` 时不得称净收益。净费用口径（佣金、印花税、过户费）不在本契约，仍为研究候选口径，以 PR #408 `docs/strategies/T-R116/review-metrics.md` 为准且标未验证。

- 每策略版本/建议/跟踪期唯一；停牌、一字板、forced_hold、wait 的排除与方向定义按 plan §2.8，不把 sell/reduce 的标的区间收益强行取反；缺基准只把相关结果置 null + gap。pending 表示尚未到期；unavailable 表示到期但缺计算所需数据；untradable/excluded 必有 exclusion_reason，不进入有效样本 n。价格依据列入本条 result 的 evidence，evidence_ids 必须能解析；可成交性使用不复权实际价格，收益及 entry/exit_price 使用同一 as-of 的 qfq 序列，原价与复权价分开留证。分钟线若无可核实的复权衔接依据，该项 unavailable + gap，不混用 raw/qfq 或生成时参考价与模拟入场价。
- `results` 是**单条观测**，其十进制结果是 §5.1“统计收益使用 Stat”的明确草案例外，不是胜率/业绩聚合；界面必须写“模拟，不代表实际收益”。旧 t1/t5/t20 保留 Stat 约束，不能把 n 虚增到 5 来显示单样本；新前端读 results。策略聚合继续只用 Stat，n<5 为 null、n<30 标 small_sample。
- §7.4 版本跟踪统计 `by_horizon[]` 追加 `pending_count: int`、`untradable_count: int`、`excluded_count: int`，均非负；有效 n 仍见各 Stat，不以总记录数替代。scope=site 只能返回策略级匿名聚合，results 只走本人建议端点，不随 site 暴露。

**T-A27 裁定（status: draft；P2N-03 缺口）**：百分数沿 §3（12 = 12%），存 4 位小数、ROUND_HALF_UP，展示 2 位。

1. **单条观测的 `max_drawdown_pct` / `max_runup_pct`**：路径 = 入场价 + 持有期内各交易日 qfq **收盘价**（最后一点为 exit_price；T+1 只有入场与退出两点），按证券本身价格计算，不随 action 取反，不用盘中高低价。
   - `max_drawdown_pct` = min_t(P_t / max_{s≤t} P_s − 1) × 100，≤ 0（峰谷回撤，起始峰为入场价）。
   - `max_runup_pct` = max(0, max_t P_t / entry_price − 1) × 100，≥ 0（相对入场的最大有利幅度）。
   - 路径中任一交易日缺 qfq 收盘（停牌日沿用无行，不补价）只跳过该日；入场或退出价缺失 → 两项 null + gap。
2. **聚合 `profit_loss_ratio`**：仅取有效样本中 action ∈ {buy, add, hold} 的 `return_pct`（毛收益）；盈利 = return_pct > 0，亏损 < 0，等于 0 不计。比值 = 盈利样本平均 return_pct ÷ |亏损样本平均 return_pct|。n = 盈利 + 亏损样本数，沿 Stat 规则（n<5 null，n<30 small_sample）；无亏损样本 → null + gap（`no_losing_samples`），有亏损无盈利 → 0。sell/reduce/wait 不进入盈亏比（仍按 plan §2.8 进入 win_rate/方向统计）。
3. **同一策略版本多个实例**：观测唯一键为 (suggestion_id, strategy_version_id, horizon_days)，一条建议同版本只算一个样本，不按实例重复计数。`instance_id` 取产生该建议的实例；若同版本多个实例同时对应该建议，取 `created_at` 最早者（并列取 id 最小），其余实例不另建观测，在 evidence 中列出其 id。版本统计 `by_horizon` 按此去重；本版不提供实例级统计。

**T-A33 裁定（status: draft；P2N-R08 歧义 084–092 + T-A32 R5）**：交易日一律按交易日历、北京时间；日历缺失时不推进计数、不解除暂停，记 gap。

1. **跟踪结果冻结（R5）**：complete/untradable/excluded 一经写入即冻结；`unavailable` 由盘后作业在到期后 5 个交易日的补算窗口内每日重算（只有遇到第 6 个开市日才出窗，D+5 之后已覆盖的休市日仍在窗口内；日历缺日时不推进、不冻结），数据补齐即改写为相应状态（版本统计同步重算），出窗时仍缺则冻结为 unavailable；首次晚于窗口只算一次后冻结。
2. **模拟失败（084）**：失败 ⇔ `state=complete` 且 `direction_correct=false`；`true` 为成功并清零计数。范围：**本人**建议 × 策略版本；跟踪期按**策略自身周期**取（T-A36，用户已定选项 B）：`intraday_t`→1、`short`→5、`swing`→20、`long`→20（T-A37 修正：取不短于典型持有期的最长可用跟踪期，跟踪期只有 1/5/20；RC5 此项只是早期预警，终评见 plan §2.5.7/§2.8.2），周期取该观测所属建议中该版本结论的 `horizon`，缺失时取策略版本声明的周期；仍不清楚 → 该观测跳过（不计失败、不清零）并记 gap `sim_fail_horizon_unknown`，不默认 5 日。TB-A48 裁定：多周期版本（`horizons` 长度 > 1，如 H-01 v1/v2）无唯一声明周期，该级回退终局不可解析——结论缺 horizon 的观测保持跳过 + gap，不得回填挂载周期 swing、不得取数组首元素；`simulated_failures(version_horizon=…)` 生产者对多周期版本必须传 `None`。H-01 系统实例挂载周期 = `swing`（新挂载传 `horizon="swing"`，已存实例不回溯）。详见 `docs/reviews/TB-A48-horizon-ruling.md`。映射配置键 `rc5_loss_streak_drawdown.sim_fail_horizon_by_horizon`（取代 `sim_fail_horizon_days`）；观测按 T-A27 第 3 点去重。序列按 `exit_at` 升序（并列按 suggestion_id），pending/unavailable/untradable/excluded 跳过，既不计失败也不清零。连续失败数 = 序列尾部连续失败条数。
3. **已平仓一笔（085）**：账户 × 证券的一个持仓段：持仓数从 0 变正起，到回到 0 的那笔成交止（部分减仓不结束）。盈亏 = 段内卖出金额 − 买入金额 − 全部费用税（含费用）；< 0 为亏损，> 0 为盈利并清零，= 0（平本）跳过、不清零。按结束成交 `executed_at` 升序，并列按成交 id。段起点早于导入数据（无开仓成交）→ 该段不计入并记 gap。
4. **暂停期（086/091）**：第 0 天 = 触发时刻所在交易日（非交易日或 15:00 后触发 → 下一交易日）；暂停覆盖第 1..N 个交易日，`paused_until` = 第 N 个交易日 15:00；系统在 `paused_until` 及之后的首次作业恢复（幂等，晚跑不补偿）。触发为**边沿**：亏损笔数/失败数增至 ≥ 阈值的那次、回撤从阈值下方越过阈值的那次；暂停中再次边沿触发 → `paused_until` 取 max(现值, 新计算值)，不叠加。期满时条件仍满足但无新边沿 → 不重新暂停，只保留 RC5 `triggered` 标记。
5. **系统期满恢复（092）**：期满恢复与用户 resume 做同一检查（§6.0A 第 4 点）；版本不可运行 → 不改为 active，实例保持 paused、`pause_reason_code` 不变、`paused_until` 置 null（不再自动恢复），写 `actor=system` 事件 `detail={expiry_blocked: "STRATEGY_VERSION_NOT_RUNNABLE", lifecycle}` 并发站内通知；用户可归档。不得借期满恢复退役策略。
6. **RC6 数量超计划（088）**：按同一计划版本**累计**：该版本有效期内同账户、同证券、与计划同方向成交数量之和（被冲正/撤销的成交剔除，冲正后重算），累计 **>** 计划数量才触发（等于不触发）；每计划版本只触发一次。
7. **RC6 计划边界（089）**：计划版本有效期为半开区间 `[生效时刻, 被替代/关闭时刻)`，与成交 `executed_at` 比较；同刻成交归新版本，关闭同刻已无效。仅有日期的成交以当日 15:00 比较，当日版本有变更 → 该成交 RC6 unknown + gap、不出 flag。同证券多个有效计划：先取与成交同方向的计划判数量；无同方向计划时才判 `opposite_side`；仍多条按生效时刻最新、并列 id 最小取一条。
8. **健康度缺日（090）**：某交易日缺 `strategy_health_daily` 时，`weight<0.8 连续 5 日` 与 `weight≥0.9 连续 10 日` 两个计数都清零（不跃迁，保守），记 gap；不跳过、不暂停计数。
9. **内部复验恢复（087）**：内部评估在第三阶段启用（问题 26）；未启用时该条件不参与，`observing→published` 只看权重条件。启用后：恢复 ⇔ 稳健度 ≥ 基线 × `health.internal_recover_ratio`（默认 0.8，可配置）且与权重条件同时连续 10 个交易日成立；0.8 高于降级线 0.7 形成迟滞。

#### 7.11.4 站内提醒与解释（status: draft；P2N-05/06/07/09）

- `/signals`、`/notifications`、`/alerts` 列表沿用 §1.2 游标；signals 排序 `at desc, signal_event_id desc`，通知 `created_at desc, id desc`；其他筛选/结构沿用 §7.7B/7.8。所有读取和 SSE 只允许本人证书或本人用户层事件，事件重放不重复生成建议、提醒或通知。
- 细化现有 `GET/PUT /notification-preferences`（不分页）：本轮补 `intraday_cadence: "realtime"|"1min"|"3min"|"5min"`，默认 1min；PUT `{intraday_cadence}` 仅更新此键，返回生效值；非法值 400 VALIDATION_ERROR。只影响推送合并节奏，不降低采集/求值频率。免打扰/外部 channels 不在本切片改契约或开放发送。
- SSE 仍用 §8 既有事件；在保留窗口内按 Last-Event-ID 续传；重连后客户端同时重读本人列表/聚合，补偿超过十分钟的缺口并按事件 id 去重，不把保留窗口当完整历史。断线退回既定十五秒轮询，不新增 WebSocket 或第二套动作事件。
- §5.2 Suggestion 与 §5.3 DailyReport 的既有 `explanation` 追加 `paragraphs: TextWithEvidence[]`、`prompt_version: string|null`、`validation_status: "passed"|"fallback"`；旧存档读投影可缺这些新增键，前端退回既有 text。新记录 paragraphs 中的引用只指本对象 evidence；text 为各段 text 按顺序换行拼接。LLM 成功时 source=llm、validation_status=passed；模板兜底为 source=template、validation_status=fallback（未调用时 llm_call_id=null），模板不标 AI 生成。
- **T-A36 裁定（P2N-05i 待定 ①–③，与 P2N-09 对齐）**：
  1. **逐股/分歧绑定**：`DailyReport.stocks[]` 每项追加 `explanation: Explanation | null`（llm_task `daily_report_stock`），`Suggestion.divergence[]` 每项追加 `explanation: Explanation | null`（llm_task `strategy_divergence`）；结构同上（含 paragraphs/prompt_version/validation_status/fallback_reason）。引用只指本项对象：逐股只引该证券代码前缀的日报证据，分歧只引本建议证据且限于该项 `dimensions` 相关证据。为 null 或键缺失 → 该位置**不显示解释**，前端不再复用或筛选顶层整体解释，不按证据推断归属。
  2. **回退原因**：`explanation` 追加 `fallback_reason: explanation_fallback_reason | null`，枚举（进 `/meta/enums`）= `not_enabled`（未启用/未配置路由，未调用）| `budget_exceeded` | `timeout` | `provider_error` | `validation_failed`（守卫拒绝）。`validation_status=passed` 时必为 null，`fallback` 时必非空；`not_enabled`/`budget_exceeded` 时 `llm_call_id=null`，其余有调用记录则非空。旧存档缺键 → 前端只显示“模板兜底”，不猜原因。
  3. **调用记录深链**：`llm_call_id` 只对管理员有意义；`GET /admin/llm/usage` 🛡 追加 `?call_id=` 过滤，返回该条记录（不含原始 prompt 中的个人信息、不含 key）。前端：仅管理员且已有 `/admin/llm/usage` 页时显示链接 `/admin/llm/usage?call_id={id}`，否则管理员只读显示 id；非管理员不显示 `llm_call_id`。
  4. **数字约定（P2N-R09-065）**：解释中的数字 N 写成 d 位小数时，须等于证据值按 ROUND_HALF_UP 取 d 位的结果，单位一致；百分数/价格 d ≥ min(证据小数位, 2)，计数类须与证据精确相等；只允许 万/亿 的精确换算（÷10⁴/÷10⁸ 后按同一规则）。“约/近/超过”等字样**不放宽容差**。配置键 `explain_guard.min_decimals`（默认 2）。不满足 → `validation_failed`。
  5. **动作转述（066）**：**无白名单**。LLM 文本中出现任何动作词（含对规则动作的事实性转述，如“规则给出买入”）一律拒绝回落模板；动作只由界面从 `action` 等规则字段展示。
  6. **否定/引用中的禁用词（067）**：**无例外**。LLM 文本出现禁用词即拒绝，不论否定式、引号或免责语境；固定免责由系统在 LLM 文本之外追加（不经 LLM、不计入守卫），LLM 不得自写免责声明。
- 解释在不可变正文提交**之前**生成/回退；提交后不异步改正文，必要时生成新建议/日报 revision。任何缺引用、新数字、越权信息、动作词或承诺违规均回退模板；超时/预算/模型故障不影响规则结论。action/score/confidence 与解释路径无关。不得发送密钥、账户/成交标识、个人信息或原始交割单；本切片只用公开/纯合成结构化证据联调，真实私有输入另核隐私门槛。
- **证书外键（T-A28）**：本切片所有 `source_licence_id` 均 FK → `app.user_data_licences.id`（plan §0A.3 第 5 条旧称 `ops.data_licences` 已更正）；不新建证书表，不按其他标识猜映射。
- **通知合并与推送节奏（T-A28，最简方案）**：
  1. **事件不合并**：每条 `signal_events`/建议变化照常逐条持久化，`/signals` 能查到全部；合并只作用于站内 `notifications` 记录与推送。
  2. **合并窗口**：只合并 `security_code` 非空的盘中通知；键 `dedup_key = "{security_code}|{notification_kind}|{bucket}"`，`bucket` = 北京时间按 10 分钟取整的窗口起点（`[hh:m0, hh:m0+10min)`，左闭右开，固定对齐，不随首条滑动）；`(user_id, dedup_key)` 唯一，写入用 upsert，并发安全。日报、导入、系统等无证券通知不合并。
  3. **持久化**：首条事件建通知（`created_at`=首条时间）；窗口内后续事件 upsert 同一行：`merged_count += 1`、`updated_at`=最新事件时间、`title/body/severity` 取最新（severity 取窗口内最高）、`target` 指最新对象；每个被合并的引用写子表 `notification_refs(notification_id, ref_type, ref_id, at)`，唯一 `(notification_id, ref_type, ref_id)` 保证重放幂等。`Notification` 追加 `merged_count: int`（≥1）、`updated_at: datetime`、`refs: [{type, id, at}]`（按 `at desc` 最多 20 条，全部见子表与 `/signals`）；旧记录投影 `merged_count=1`、`refs=[]`、`updated_at=created_at`。
  4. **已读**：一行一个未读单位，`unread-count` = 本人 `read_at IS NULL` 行数；标已读即整行（含全部 refs）已读。已读后同一窗口又来新事件：同行 `read_at` 置回 `null`（重新未读）并更新计数，不新建行；下一窗口另建新行。
  5. **推送节奏**（`intraday_cadence`，只作用于 SSE `notification` 事件；`signal`、`quote` 等不受影响）：`realtime` 每次 upsert 立即推；`1min/3min/5min` 按北京时间整 N 分钟对齐分桶，桶结束时对桶内变化过的每个通知 id 只推一次最新完整 `Notification`。`severity=important` 一律立即推。待推缓冲只在内存/Redis，丢失不补推——通知行是唯一事实来源。
  6. **断线补读**：SSE 事件进 §8 的 600 秒续传缓冲；重连带 `Last-Event-ID` 补发窗口内事件；超窗或无 ID 时客户端重读 `/notifications?unread=true` 与 `unread-count`。客户端按通知 `id` 去重，取 `updated_at` 较新者覆盖，不重复计未读。
- **提醒流细则（T-A31，补 T-A28；P2N-05f/06）**：
  1. **重连与超时**：服务端每次建流先发 `retry: 3000`。客户端断线后按 3s 起、每次失败翻倍、上限 60s 退避，每次 ±20% 抖动；连接保持 ≥ 60s 后退避归零。45s（3 个心跳周期）没收到任何字节视为断线，主动关闭重连。连续 3 次建流失败即开始 §8 的 15s 轮询（T-A32：一次尝试只要在连上后不满 60s 就结束，都算一次失败，含非 200、网络错误、HTTP 200 后 EOF、45s 读超时；保持 ≥ 60s 后失败计数与退避一起归零），同时继续按上限退避尝试 SSE，连上后停止轮询。
  2. **去重容量与持久化**：客户端在内存里保留最近 1024 个事件 id（先进先出）和每个通知 id 的最新 `version`；**不跨刷新持久化**（不写 localStorage/IndexedDB）。页面加载或首次建流不带 `Last-Event-ID`，一律重读未读列表与 `unread-count`。
  3. **`refs[].type`**：新增枚举 `notification_ref_type` = `signal`（`id` = `signal_events.id`）、`plan_condition`（`id` = `plan_conditions.id`），进 `/meta/enums`；`id` 一律小写带连字符的 uuid 字符串；新类型须先改契约。每个 ref 加 `route: string | null`，由服务端生成：`plan_condition` → `/plans/{plan_id}`；`signal` → `null`（V1 无单事件页）。`route=null` 一律**不跳转**，该 ref 只展示类型与 `at`；不要求前端按 `at` 定位，通知详情保留既有的 `/signals` 总入口即可（T-A32 更正）。前端不得自拼路由。
  4. **版本冲突**：`Notification` 追加 `version: int`（≥1），通知行每次变化（合并、改正文、标已读、全部已读、重新未读）都在同一事务内 `+1`。客户端只保留 `version` 大者；`version` 相同视为同一内容，直接丢弃后到者，不比较 `updated_at` 或正文。旧记录投影 `version=1`。
  5. **超窗/未知 `Last-Event-ID`**：事件 id 为每用户单调递增的十进制字符串。带了 `Last-Event-ID` 但它不是十进制、大于当前序号、或早于 600s 保留窗时，服务端在流开头先发控制事件 `event: reset`，`data: {reason: "expired" | "unknown", latest_event_id: string | null}`，随后照常推实时事件；客户端收到后清空事件 id 缓存并全量重读。不带 `Last-Event-ID` 不发 `reset`。HTTP 状态仍为 200。
     **客户端消费口径（#853）**。沿用服务端对规范正十进制的词法检查（仅 ASCII 数字、大于零、无前导零、实现上限 20 位，该上限的独立正式文本未验证），续传号是否不大于服务端最新号且仍在 600 秒窗内由服务端判定，客户端仍可处理小于本地游标的合格新见事件。缺号业务帧仍可在通过既有校验后投影，但不推进游标，也不可作为同码同瞬时的行情更正，畸形号被拒收且不推进游标，`heartbeat` 和 `reset` 可无号（`src/frontend/src/api/streamTypes.ts` 的 `isResumeId`、`src/frontend/src/lib/eventStream.ts` 的 `startEventStream`、`src/frontend/src/app/streamEvents.ts` 的 `createStreamConsumer` 和 `projectStreamEvent`、`src/backend/app/notify/transport.py` 的 `reset_reason`、`src/backend/app/api/v1/notifications.py` 的 `stream`）。
- 计划/草案/提醒状态机已在 §7.7/7.7B，P2N-07 直接实现，**不新增候选直接转计划入口**；simulating 禁生草案，G7 按 T-A109 条款审核（可在授权范围内由编排者代批）。

**T-A34 裁定（status: draft；P2N-06 多实例）**：一条 `signal_events` 行按（策略版本 × params_hash × 证券 × 快照）共享，可扇出到同一用户的多个实例；以下口径按“本人投影”写入时**冻结**，读取时不重算。

1. **匹配实例集合**：本人的活跃实例中同时满足 P2N-06 现有绑定检查的实例（运行版本 = 事件版本、scope/证券匹配、账户匹配且未归档、版本可运行、params_hash 一致），排序 `created_at asc, id asc`（同 T-A27 第 3 点）。
2. **`SignalEvent.instance_id`**：取集合中**已由该事件生成候选**（`intraday_candidate_refs` 有行）的第一个；都未生成候选（如 stale/resume 类事件）时取集合第一个；集合为空才为 null。`candidate_signal_id` 取所选实例由该事件生成的候选，没有则 null。不得随实例后续暂停/归档改写。
3. **新增字段** `SignalEvent.instance_ids: string(uuid)[]`：集合全部实例，同序，最多 20 个，空集合为 `[]`（加性字段，旧客户端可忽略）。
4. **建议归档**：同一用户同一事件只归档**一条**建议：先收集全部匹配实例的结论再一次调用归档；未受事件影响的实例结论沿用该证券最新建议中的原结论（不重算、不丢弃）。通知 `target` 指这条建议。
5. **通知与 refs**：一个事件对同一用户只 append **一次**通知（不按实例重复）；ref 按事件计：`{type: "signal", id: signal_events.id}`，与实例数无关。`merged_count` 只在子表**新插入**一行 ref 时 +1，重复 ref（含多实例扇出、重放）不增 `merged_count` 也不增 `version`。同一事件的多个候选不另写 ref，从 `/signals` 的 `instance_ids`/`candidate_signal_id` 取得。
6. **严重度**：invalidation → important，其余 → attention，按事件定，不因实例数提高。


**T-M1206-CD-03 盘中交接**（`intraday/engine.py:handoff`、`intraday/events.py:project`）：

- 首次成功交接按 `(event_id, user_id)` 冻结本人投影，重复交接复用首次投影，不扩展实例或候选引用。零匹配成功时记录 `instance_ids=[]`、`instance_id=null`、`candidate_signal_id=null`，不归档建议、不发通知。有实例但无新结论仍保留匹配的实例引用。归档有结论时按 §5.2 在首版指纹前收齐冷静期限制，通知随已提交结果发布。
- 旧快照的 `input:null` 等无有效沿用结论时，零匹配仍须写入空投影，`task` 即时交接和 `recover` 重放一致；有匹配但无结论的实例引用保持可见。#865@8c26fc4d 同头用例 `test_intraday_zero_match_projects_with_null_legacy_snapshot_input`、`test_intraday_zero_match_projects_legacy_items`、`test_intraday_match_without_conclusion_keeps_instance` 已核。
- 锁后复核时冻结「仍为 active 且实际已锁定」的实例集合，`matching` 只遍历该集合；复核之后才 resume 的实例留给后续新事件，同事件重放仍使用首次投影。#865@8c26fc4d 同头用例 `test_intraday_freezes_rechecked_instances` 已核。
- SSE `candidate_signal.state` 取 `handoff` 发布时读取的候选存储态，历史帧保留发布值；候选 HTTP 列表/详情按 §7.6 给出当前有效态及到期投影（§8）。

**T-A40 裁定（计划草案数量与实例预算）**：

1. Phase 2 不新增“单笔最大亏损上限”配置；模板 risk_suggestions 仅展示，不作约束。该项未配置时跳过，不报 gap、不拒绝，也不以现金/资产比例自造上限；数量仍取其余现金含费用缓冲、单只上限、实例预算、ST 限额等约束的最小值。草案仍输出 `max_loss_amount = qty_range.max × (price_range.high − stop_loss) + 买卖费用估算`，`max_loss_pct = max_loss_amount / 总资产 × 100`（百分数）。总资产未知时 pct=null 加 gap；没有 stop_loss 且 RC1 关闭时两值均 null 并警示。RC1 关闭但已有有效止损时保留计算值，仅警示不主动监测。
2. budget_amount=null 时预算不约束、不报 gap、不触发 STRATEGY_BUDGET_EXHAUSTED。非空时，已用额度为本人 active/triggered、buy/add 计划最新版本金额之和：优先 qty×price，缺其一用 size_amount，均缺则 unknown。归属按 plan_versions v1 冻结 candidate_signal_ids→候选 instance_id；多实例计划全额计入每个来源实例，不按持仓/成交反推。结果标 estimate，用户上下文冻结 budget_used、budget_amount、参与 plan_ids；多来源草案取各实例剩余最小值。任一参与金额 unknown 时拒绝 buy/add 并给 gap，不影响 sell/reduce；剩余≤0 触发 STRATEGY_BUDGET_EXHAUSTED，不生成买入/加仓草案。确认须重验预算，偏离确认不能绕过。

**T-A43 裁定（P2N-06 五表角色最小权限与旧事件迁移）**：S/I/U/D 分别为 SELECT/INSERT/UPDATE/DELETE，表均在 app schema；业务 worker 使用 aia_api，采集使用 aia_ingest，注销使用 aia_maint。

| 表 | aia_ingest | aia_api（含 worker） | aia_maint |
|---|---|---|---|
| notification_refs | 无 SIUD | S、I；无 U/D | S(notification_id)、D；无 I/U |
| intraday_candidate_refs | 无 SIUD | S、I；无 U/D | S(instance_id)、D；无 I/U |
| signal_states | 无 SIUD | S、I、U(last_tick_id,rule_states,state,changed_at)；无 D | S(source_licence_id,id)、D；无 I/U |
| intraday_universe | 无 SIUD | I、U(computed_at)，S(trade_date,source_licence_id,security_code,computed_at) 仅 UPSERT 所需列；无 D | S(source_licence_id)、D；无 I/U |
| signal_events | 无 SIUD | S、I；无 U/D | S(id,user_id,source_licence_id)、D；无 I/U，仍受归属保护 |

这是对 T-A38 Part 0 的正式收口；signal_states 维护 SELECT 增加 id，用于删除链依赖，T-A43 逐列差异条件由本裁定解除。未列操作/列不授予，不以表级 SELECT 替代维护谓词列；撤清遗留表级/列级权限及 PUBLIC/继承影响，禁止借此授 DDL/TRUNCATE/REFERENCES/TRIGGER。关联子查询仍依赖既定最小授权。共享事件删除按 source_licence_id→user_data_licences.user_id 判本人，user scope 同时核对 user_id，一致才允许经既有维护注销保护删除；不得撤触发器或改用属主绕过。

旧事件迁移遵守四条：
1. 仅凭可证明的历史证据（原始快照、明确外键、已核导入映射）回填；不猜归属、不清表。证据不足继续拒迁，由运维先受控隔离 legacy 存档，不擅自改方案。
2. instance_id/instance_ids 按 T-A34 排序后冻结；缺历史绑定为 unknown，不把 null/[] 当“已证实为空”，不进入新投影，不重跑规则补历史候选。
3. 通知 refs 只按显式历史关系建立；不补通知、不重置已读、不虚增 merged_count/version。
4. 降级必须完全可逆；0025 不得固定抛错冒充回滚，0026 降级前保留完整 refs，再升恢复；旧键冲突条件拒绝并保持事务/事实，不静默合并或丢数据。0027 维护窗口升降级复验仍为发布门槛。

#### 7.11.5 ingest 麦蕊统一出口（内部接口，status: draft；T-A87 / M-1，T-A89 修订 M-2，T-A91 修订 M-a/M-b/M-c 与两层守卫，T-A92 补运行时层缺口与验收口径；风控，须异源复核 R12/R14–R19）

不是 HTTP 接口，是 ingest 进程内的 Python 契约，实现见 plan.md「T-A87 M-1 IngestCore 外呼接线」。T-A89 修订第④条（证书状态以库为准、lease 不可伪造）并补 B-1(a)/B-2 契约要求。T-A91 修订：①拆成静态层（有限清单 S1–S6）与运行时层（`sys.addaudithook`，方案 A）两层并写明各自不负责的写法；②lease 改为 HMAC＋线程绑定＋`pg_locks` 核验（M-a）；④补准入 3s 时限与超时对齐（M-b）、状态写库失败同时写 HALT 与退出码 74（M-c）。

1. **唯一出口（含 B-2；T-A91 改为两层防护，见 ①a–①c）**：`src/backend/app` 下，只有 `app/ingest/egress.py` 可以打开连到麦蕊的连接。新增任何麦蕊外呼（包括将来的 `verify_licence`）都必须调用 `mairui_get`。不得有绕过出口的公开函数（例如已删除的 `daily_lists.wire`）；`process` 默认使用 egress 提供的 transport，不另暴露旁路入口。**T-A91 原则：静态层只守一份有限、明确列出的模式清单，不再逐轮追加绕过写法；动态写法一律由运行时层兜底（R16/R19）。** 清单外的写法不在静态层报红，不算静态层缺陷，但必须被①b 拦下。
   - **①a 静态层（A1s，AST 全量解析；只管下列 S1–S6，清单的增删须架构师改本条）**：
     - **S1 probes 冻结清单**：`src/backend/probes/` 下的 `.py` 文件以 41e517a 的 24 个文件为冻结清单（由守卫内常量逐一列出），清单外出现任何 `.py`（含子目录）即红。其中只有 `probes/common.py`、`probes/tb81.py`、`probes/tb86_history.py` 3 个文件允许同时含麦蕊域名与 HTTP 客户端导入；其余 21 个出现两者同现即红。（订正：T-A89 文案「恰好 3 个白名单文件、新增即红」指能外呼的 3 个文件；若按「3 个之外任何 .py 即红」，现存 21 个探针会全部误红，故改为冻结清单。）`app/` 不得导入 `probes`；dockerignore 白名单不含 probes。
     - **S2 egress 私有名**：egress 外（`app/`、`probes/`、`selfchecks/` 中的非测试代码）以任何静态形式——绝对导入、相对导入（`from .egress import …`）、别名（`import app.ingest.egress as E` 后 `E.X`）、`from … import *`、任意表达式上的 `.attr`——引用 `_https_get`、`HOST`、`_ISSUED_LEASES`、`_LEASE_LOCK_CONN`、`_lease_key`/签发闭包，或 egress 中任何下划线开头的名字，即红。测试文件（`tests/**`、`selfchecks/test_*`）可 monkeypatch `transport`，但不得读写上述私有名（A28 的反例夹具除外，须带 `# A28-negative` 标记且只在子进程中运行）。
     - **S2b netguard 窗口 API（T-A92）**：egress 外（同上范围）以任何静态形式引用 `app.ingest.netguard` 的 `egress_window`、`_egress_window`、`register_resolved_ip` 或 netguard 中任何下划线名即红；`app/workers/ingest.py` 只许 `install`，egress 只许上述窗口 API 与 `EgressBlocked`。测试文件只能在子进程中使用（A1r 正向）。
     - **S3 网络库导入**：`app/` 内除 `app/ingest/egress.py` 外，静态导入（`import x` / `from x import y` / 相对导入解析后）下列模块即红：`http.client`（含 `from http import client`）、`urllib.request`（含 `from urllib import request`）、`urllib3`、`requests`、`httpx`、`aiohttp`、`socket`、`ssl`。**登记例外（穷举）**：`app/master/sources.py` 只许 `urllib.request`/`urllib.error`/`urllib.parse`（交易所，worker 侧）；`app/workers/ingest.py` 只许 `import socket` 且只用 `socket.gethostname`（AST 断言除 `.gethostname` 外无其他 `socket.` 属性）；`app/ingest/netguard.py`（①b 新建）只许 `socket`、`ipaddress`。数据库/Redis 客户端库（psycopg、redis）不在本清单内。
     - **S4 麦蕊域名字面量**：`app/` 内除 egress（及 netguard 的域名常量）外，任何字符串常量（含 f-string 片段、bytes）匹配 `mairuiapi`（大小写不敏感）即红；`app/master/sources.py` 同样不得出现。
     - **S5 transport 注入**：`app/` 内（egress 之外）向 `mairui_get` 注入 transport（`transport=` 关键字，或经 `**kwargs` 字典的 `"transport"` 键）即红。**登记例外（唯一）**：`app/ingest/daily_lists.py` 的 `process(upstream=…)` 测试缝（41e517a `:273-289`，`get_kwargs["transport"] = upstream`）；同时 `app/` 内任何调用 `process(...)` 时传 `upstream` 即红（只有 `tests/**`、`selfchecks/test_*` 可传）。生产只用默认 `_https_get`。
     - **S6 动态导入登记**：`app/` 内出现 `__import__`、`importlib`（任意子模块）、内置 `exec`/`eval`/`compile`（AST 中的 Name 调用；`re.compile` 等属性调用不算）即红（41e517a 上 app/ 无此类用法）；`probes/`、`selfchecks/` 中现有的合法用法须显式登记在守卫常量中（文件:行，按 41e517a）：`probes/p10_stability.py:4`（`os`）、`probes/p11_replay.py:49`（`requests`，用于**屏蔽**网络）、`probes/run_all.py:25/59`（按模块名加载 p01–p13）、`probes/run_all.py:240`（`re`）；selfchecks 的 `importlib.util` 加载（tb49/tb49b/tb49c/tb81_safety）与 `__import__` 字面量（tb71/tb72 的 DSL 拒绝样例、t_tb116 两处）为测试代码，登记但不报红。登记外新增即红。S6 只是**登记**，不判断动态目标——那属①b。
   - **①b 运行时层（A1r；ingest 进程内，T-A91 选定方案 A 为主）**：新建 `app/ingest/netguard.py`，在 `app/workers/ingest.py` 的 `main()` **第一行**（`legacy_licence_present()` 之前、导入 `app.config`/sqlalchemy 连接之前）调用 `netguard.install()`，用 `sys.addaudithook` 安装一次（重复调用为 no-op；钩子不可卸载）。钩子的状态（域名集合、放行窗口、已批准 IP）只保存在 `install()` 的闭包里，不设模块级可写全局。判定规则：
     - `socket.getaddrinfo` / `socket.gethostbyname(_ex)`：主机名（去尾点、小写、IDNA 解码后）等于 `mairuiapi.com` 或以 `.mairuiapi.com` 结尾 → 仅当**当前线程**处于 egress 放行窗口时允许，否则拒绝。
     - `socket.connect` / `socket.connect_ex`（`socket.create_connection`、http.client、urllib3、requests、httpx 都经过它）：`AF_UNIX`、回环、RFC1918/ULA 私网地址（compose 内 postgres/redis）直接允许；**公网地址一律默认拒绝**，除非当前线程处于放行窗口且该 IP 是本窗口内由 egress 解析麦蕊域名得到、并已登记进窗口的地址。这样 IP 字面量直连、拆串域名解析后直连都被拒。
     - **（T-A92 补）** 同一规则适用于 `socket.sendto` / `socket.sendmsg` 中带目的地址的调用（UDP、TCP Fast Open 不经 connect）。`connect`/`sendto` 的地址若不是 IP 字面量（主机名，由 C 层自行解析、**不**触发 `socket.getaddrinfo` 审计事件）→ 一律拒绝（窗口内亦然；egress 只按 IP 建连，redis/http.client 经 `create_connection` 先解析再按 IP 连接，不受影响）。T-A92 实测 ab7ec5b：`s.connect(("<解析到公网的任意主机名>", 443))` 越过钩子直达内核 connect。
     - `subprocess.Popen`、`os.system`、`os.exec`、`os.posix_spawn`、`os.spawn`、`os.fork`（及 `os.forkpty`）：ingest 进程安装钩子后一律拒绝（ingest 无合法子进程需求，41e517a 上 `app/ingest`、`app/workers/ingest.py` 无 subprocess 调用）。
     - `ctypes.dlopen`：安装后默认拒绝（psycopg 为 `[binary]` C 扩展，不经 ctypes）；如后端实测有合法加载，须在 netguard 中按库名穷举登记并经 R19 复核。
     - **（T-A92 补）** `install()` 在 `sys.addaudithook` 之前先 `import ctypes`（让 `pythonapi` 的 `dlopen(None)` 在钩子前完成）；安装后 `ctypes.dlopen` **含 `None`** 一律拒绝（`CDLL(None)` 可取到已加载 libc 的 `connect`）；`ctypes.dlsym` 只放行 `Py`/`_Py` 前缀符号（挡 `pythonapi.connect` 一类）。T-A92 实测 ab7ec5b：`ctypes.CDLL(None).connect` 可取得。
     - **放行窗口**：只有 egress 能开，形式为 `with _egress_window(lease):`，只包住第⑦步 transport 调用；窗口绑定 `threading.get_ident()` 与 lease 的签发线程，进入时再核一次 lease（②），退出（含异常）即关闭并清空已批准 IP。`_https_get` 在窗口内先自行 `getaddrinfo(HOST)` 并把结果登记进窗口，再按 IP 建连（SNI/Host 仍用域名）。
     - **（T-A92 补）窗口不得默认放行**：`egress_window(lease, validate)` 的 `validate` 为必填，缺失或返回假即 `EgressBlocked`，不设 `lambda: True` 一类默认值；`register_resolved_ip` 只在本线程已开窗口时生效。T-A92 实测 ab7ec5b：`egress_window(None)` 无核验即开窗，再登记任意公网 IP 即可连接。
     - **拒绝**：钩子抛 `EgressBlocked(RuntimeError)`（新异常类，定义在 netguard，不属于 §7.11.5③ 的 `EgressDenied` code 集合）。同时写一行审计日志（logger `app.ingest.netguard`，WARNING，字段只有：事件名、目标类别 `mairui_dns`/`public_ip`/`hostname`/`subprocess`/`ctypes`/`lease`（T-A93：`hostname` 为非 IP 字面量的 connect/sendto/sendmsg，`lease` 为开窗核验不过；类别集合封闭，新增须改本条）、线程是否持窗口；**不写** URL、路径、证书、完整 IP 或调用栈原文），并计数到心跳的 `netguard_blocks`（可选，键名由后端定）。拒绝不写 HALT（不是上游限流），但调用方按 transport 失败处理（`core.complete(NETWORK)`，本批失败）。
     - **测试方式**：钩子不可卸载，所以 A1r 每个用例在**子进程**（`python -c`，或 `-X importtime` 无关）里先 `netguard.install()` 再执行绕过写法；整套在 `unshare -n` 无网命名空间 + conftest 屏蔽 DNS 下运行。被拦 ⇒ 子进程看到 `EgressBlocked`；被放行 ⇒ 看到 `gaierror`/`OSError`（无网），以此区分，**全程不可能真实连到麦蕊**。性能：钩子对每个审计事件都会调用，本机实测空钩子约 0.16µs/事件，判定只对上述事件做字符串/IP 比较，可忽略。
     - **（T-A92 澄清）测试安全网不得遮蔽钩子**：子进程中的防误连措施**不得**在 Python 层替换 `socket.getaddrinfo`、`socket.socket.connect` 等函数（替换后 C 层审计事件不再触发，测到的是测试自己的拦截）；改为在 `netguard.install()` **之后**再 `sys.addaudithook` 追加测试钩子（审计钩子按注册顺序执行，产品钩子先判，放行后才轮到测试钩子抛 OSError），或用 `unshare -n` / `--network none`。正向窗口用例必须经 `_https_get` 的解析登记或显式 `register_resolved_ip` 后再连，并传入 `validate`。
   - **①c 静态层与运行时层都不负责（明确排除；A1r 只覆盖其中可由钩子拦截的部分）**：
     - 静态层**不负责**：`importlib.import_module`/`__import__`/`getattr`/`vars()`/`globals()` 取名、`exec`/`eval` 构造代码（app/ 内只由 S6 登记报红，目标不判断）、拼接或拆开的域名字符串、`sys.modules` 反射、pickle/codecs 等间接执行、C 扩展、`ctypes`、子进程（`subprocess` 起 curl/wget/python）、socket 直连 IP 字面量、第三方库内部发起的连接。这些由①b 在运行时拦截，A1r 逐项给出反例。
     - 运行时层**也拦不住**（残余，归 R19，由评审与威胁模型说明兜底）：C 扩展或已加载的共享库直接调用 libc `connect`/`getaddrinfo`（不触发 Python 审计事件）；安装钩子之前已经建立的连接或已加载的扩展（故必须在 `main()` 第一行安装）；钩子闭包被同进程代码通过 `gc`/`__closure__` 篡改；ingest 之外的进程（worker、api、用户电脑上的 probes）。容器间纵深防御见①b 之外的方案 B（运维，plan §T-A87 第 6 节）。
2. **lease（不可伪造；T-A91 修订 M-a）**：`single_egress(engine) -> ContextManager[EgressLease | None]`。它用一条独立会话执行 `pg_try_advisory_lock(hashtext('ingest:single-egress'))`，拿不到就 yield None（调用方返回 `busy`）。退出时解锁。
   - `EgressLease` **只能**由 `single_egress` 签发。**核验不得只看「在不在注册表里」或对象身份**（T-A90 M-a：往 `_ISSUED_LEASES`/`_LEASE_LOCK_CONN` 塞假项即可放行）。T-A91 要求：
     - 签发方持有进程内随机密钥（`secrets.token_bytes(32)`，进程启动时生成，只保存在签发/核验函数共享的闭包里，不落盘、不出现在模块级名字、不进日志）。lease 携带 `nonce`、`thread_id`（签发线程 `threading.get_ident()`）、`lock_pid`（锁会话的 `pg_backend_pid()`）和 `mac = HMAC-SHA256(key, nonce‖thread_id‖lock_pid)`。
     - `mairui_get` 核验全部满足才放行：① mac 用 `hmac.compare_digest` 校验通过；② 当前线程 == `thread_id`（**lease 绑定线程**，跨线程复用即拒）；③ 签发方内部记录中该 nonce 仍未释放；④ 在锁会话上查询 `pg_locks`（`locktype='advisory' AND pid=pg_backend_pid() AND granted`，objid 对应 `hashtext('ingest:single-egress')`），确认锁仍由本会话持有；该查询受④的同一 3s 预算约束，超时按不通过处理。任一不通过 → `single_egress_not_held`（沿用既有 5 个 code，不新增）。
     - **（T-A92 补）** ④ 的 `pg_locks` 查询在锁会话上以短事务执行：先 `SET LOCAL statement_timeout = 剩余预算`，查完立即提交/回滚，锁会话在 transport 期间不得处于 idle in transaction（§4「不在任何事务内发 HTTP」）。
     - **（T-A93 澄清）预算边界**：④ 的 3s 上限截止于准入决定（⑤ `next_call` 返回）。⑦ 进入窗口时的 lease 再核**不**沿用准入 deadline，用独立的 0.5s 预算（`SET LOCAL statement_timeout = 500ms`，超时或查询失败按不通过处理）；否则准入合法地在 2.6–2.8s 完成时，再核因剩余预算 <0.2s 必然失败，合法调用被误拒（T-A93 在 9435ad0 实测）。
     - 公开字段可以保留 `held: bool`，但**不得**仅凭 `held` 放行。
   - **威胁模型边界（不承诺达不到的保证）**：本条防的是仓库内代码（包括误写、偷懒的旁路）自造、复制、跨线程复用或往注册表塞项来绕过 single-egress。**同进程任意代码执行**（读取闭包密钥、`gc` 遍历对象、ctypes 改内存、替换 egress 函数）属于威胁模型之外，HMAC 只抬高门槛，不构成对它的保证；这一类由①b 运行时层（网络/子进程拦截）与代码评审兜底（R18/R19）。
3. **出口函数**：`mairui_get(*, lease: EgressLease, core: IngestCore | None, engine: Engine, licence_id: UUID, user_id: UUID, path: str, secret: str, priority: Priority, clock: Callable[[], datetime], stop: Path, halt: Path, transport: Callable[[str, str], tuple[int, object]] = _https_get) -> EgressResult`。
   - `EgressResult(status: int, body: object, signal: Signal, transitions: list[Transition])`
   - 拒绝时抛 `EgressDenied(code)`。`code` 只能取以下固定值：`halt_present`、`single_egress_not_held`、`core_unavailable`、`licence_unavailable`、`core_denied`，并且不含 URL、证书或上游原文。INVALID / 102 后的拒绝用 `licence_unavailable`（证书已不可用，与「非 active」同码，不新增 code）。
   - transport 失败抛 `DailyHaltError("transport_or_response_failed_no_retry")`，抛出前已经 `core.complete(NETWORK)`。
4. **调用顺序（不得调换；T-A89 修订，T-A91 补 M-b/M-c）**：① STOP/HALT 存在则 `halt_present`；② 核验 lease（见上）不通过则 `single_egress_not_held`；③ core 为 None 则 `core_unavailable`；④ **证书准入（以库为准，B-1(a)）**：
   - **准入时限（M-b，T-A91）**：从进入 `mairui_get` 到给出拒绝或放行（即第⑦步 transport 之前），**墙钟上限 ≤3s，有没有 pending 都一样**。实现要求：
     - 准入只用**一条连接、一个事务、一轮取锁**：`with engine.connect() as conn, conn.begin():` 内依次 `SET LOCAL` 超时 → `acquire_ip_limit_lock`（阻塞式加 `lock_timeout`，保留 L-7 公平性）→ 读 `user_data_licence_status`（并入同一事务，不再另开连接）→ `ipl.rehydrate` 读事件 →（有 pending 时）`with conn.begin_nested():` 在 **SAVEPOINT** 内 `flush_pending_escalation` → 外层提交。SAVEPOINT 失败只回滚到保存点：pending 保留、本次按已升级拒绝 `core_denied`；**只有外层事务提交成功后才清 pending**（L-6/L9 语义不变）。禁止在准入路径上再调用独立的 `_try_flush_pending`（那会形成第二轮取锁，T-A90 实测 3.71s）；`tick` 路径仍可用独立 `_try_flush_pending`。
     - **超时对齐**：准入以 `deadline = t0 + 2.8s`（留 0.2s 余量）驱动。ingest profile 的 `connect_timeout` 由 3 改为 **2**（libpq 最小有效值 2s）；建连后计算剩余 `r = deadline − now`，`r < 0.2s` 直接拒绝 `core_denied`、不发语句；否则 `SET LOCAL lock_timeout = min(1000ms, r)`、`SET LOCAL statement_timeout = r`（向下取整到 ms）。引擎级 `options` 里的 `statement_timeout=5000`、`lock_timeout=2000` 只作 tick/批处理的兜底，**准入路径必须用 `SET LOCAL` 覆盖**（T-A90 低级问题：rehydrate 的 `statement_timeout` 仍是 5s，会把上限撑到 5s 以上）。② 里的 `pg_locks` 核验也计入同一 deadline。最坏情况：建连 2s + 锁/语句 ≤0.8s ≈ 2.8s，加调度抖动仍 ≤3s。
     - 任一超时或库错误 → 记为已升级（fail-closed），拒绝 `core_denied`，transport 0 次。
     - **无法保证上限的残余（归 R15）**：库进程被冻结但内核照常 ACK（`statement_timeout` 在服务端执行，`tcp_user_timeout`/keepalive 都不触发），语句中途挂起时客户端会一直阻塞；DNS 解析 PG 主机名卡住（解析阶段可能不受 libpq `connect_timeout` 约束）；Python 进程自身被 GC/调度长时间暂停。这些情况下上限不成立，但**准入未完成就不会放行**，不出现多发外呼，只表现为本批卡住；由 tick 心跳超时与健康检查告警。
   - 读库中的 `user_data_licence_status`。**证书状态以库为准**：只有库里为 active、未删除、且不在暂停期，才允许进入后续外呼。
   - 终态 / 暂停态集合：`INVALID`、`PAUSED_BY_ADMIN`、`EXPIRED`（以及契约既有的 `invalid` / `ip_limited` 等非 active 取值）。`core.upsert` 与 `core.rehydrate` **不得**把这些状态降回 active；若内存状态与库不一致，取更严的一方（任一为终态/暂停 → 按不可用处理）。
   - 上游返回 **102**，或本地判定进入 `INVALID` / `PAUSED_BY_ADMIN` / `EXPIRED`：状态变化必须**先写库，再处理后续调用**；写库成功后本调用照常 `core.complete`，以后每次拒绝 `licence_unavailable`。
   - **状态写库失败（M-c，T-A91）**：102 或终态的状态写库失败时，必须**同时写 HALT 标志**（`/run/aia/state/halt/` 下的停机标志，内容固定为 `licence_status_persist_failed`，O_EXCL、0600、fsync；已存在视为成功），内存标记 INVALID，并拒绝本调用 `core_denied`，transport 不再增加。
     - 同进程的下一次调用与重启后，HALT 都仍在（ingest 独占具名卷 `ingest_state`），第①步即 `halt_present`（T-A92 澄清：A26 的后续期望值即 `halt_present`，不是 `licence_unavailable`/`core_denied`），所以库里仍是 active 也不会再放行（T-A90 实测 41e517a 重启后第 2 次 transport 的缺口由此关闭）。
     - **HALT 也写失败**：写一行固定文案（`ingest 致命：证书状态与停机标志均无法持久化`，不含路径、证书、异常原文）到 stderr，随即 `os._exit(74)`（sysexits `EX_IOERR`）。不用 `sys.exit`/异常，因为 transport 外层有 `except BaseException`（L-c），异常可能被吞。退出码约定核对（41e517a）：`78`（EX_CONFIG）已用于启动拒绝（`MAIRUI_LICENCE`/`APP_MASTER_KEY`/Settings/engine 不可用，`workers/ingest.py:40`），`74` 未被占用，专用于「运行中安全状态无法持久化」，与启动拒绝区分。
     - 配套启动检查：`bootstrap_ingest_core` 在 engine 探测之后，对停机标志目录做一次可写探测（O_EXCL 创建 `.probe-<pid>` 再删除，不触碰任何 HALT 文件），不可写 → 退出码 78 拒绝启动。因此「HALT 不可写」的容器在 `restart: unless-stopped` 下只会反复 78，不会外呼。
     - 残余（R18）：库写入失败与 HALT 写入失败同时发生、且重启时两者都已恢复，库仍为 active、HALT 不存在 → 重启后最多再发 1 次外呼（上游会再回 102，此时按正常路径落库）。
     - 解除：沿用 `deploy/runbooks/ingest-halt.md`「解除停机标志（必须由用户本人确认）」——先人工核对库内证书状态（并按需由管理员或用户本人重新添加/启用证书），按 [threat-model](threat-model.md)「硬红线」两列表及其 HALT 段审批后再删 HALT；egress、core、重启都不自动清除。
   - 证书一旦变为 `INVALID`，或本会话已收到 102 并完成落库：以后每一次 `mairui_get` 都必须拒绝 `licence_unavailable`，transport 0 次。**解除**：必须由管理员或用户本人重新添加 / 启用证书；不得因重启、user_reset、换同值证书、或内存 rehydrate 自动恢复。
   - 库行不存在、已删除或非 active → `licence_unavailable`。
   ⑤ `core.submit` 加 `core.next_call`，返回 None 或不是本次 Call 时 `core_denied`，并丢弃本次排队项；⑥ 再判一次 STOP/HALT；⑦ 在 `_egress_window(lease)` 内调 transport（超时 20s，不重试、不跟随跳转；窗口只包这一步，①b）；⑧ 若为 102 → 先按上款落库为 `INVALID` 再拒绝后续（写库失败按 M-c：同时写 HALT，HALT 也失败则退出码 74）；若为限流（`limited()` 或 classify 结果为 IP_LIMITED），先写 HALT 文件；⑨ `core.complete(d, signal, now)`，IP_LIMITED 时写 `ops.data_licence_events`。
5. **调用方义务**：调用时不得有未提交的事务；在 `upstream_halted` 检查（`eligible`）之后调用；限流时由调用方把 `upstream_halted` 写入 master_runs；TEMP 的创建和清理（R13）仍由调用方在 lease 内完成；不得自行构造 `EgressLease`，不得在 egress 外持有或转发 `_https_get` / `HOST`；不得把 lease 交给其他线程使用（T-A91）；生产代码不得向 `mairui_get` 传 `transport=`（S5）。
6. **优先级**：HALT 文件和库内 `upstream_halted` 高于 IngestCore 的任何状态。egress 和 core 都不清除这两者，user_reset、换证书、重启也不行。库内证书终态（`INVALID` 等）同样不被 upsert/rehydrate/重启自动清除。M-c 写入的 HALT（`licence_status_persist_failed`）与限流 HALT 同级，同样只能按 runbook 由 [threat-model](threat-model.md)「硬红线」两列表及其 HALT 段审批后解除。netguard 拒绝（①b）不写 HALT、不改证书状态，只让本次外呼失败。
7. **ingest 启动（L-1/L-2）**：`engine_for(url, profile="ingest")` 使用 NullPool，并设 `connect_timeout=2`（T-A91 由 3 改 2，配合④的 3s 准入上限；libpq 最小有效值 2）、keepalives、`tcp_user_timeout=5000`、`statement_timeout=5000`、`lock_timeout=2000`（后两者是 tick/批处理兜底，准入路径按④用 `SET LOCAL` 覆盖）。`main()` 第一行先 `netguard.install()`（①b）。拿不到 DATABASE_URL、URL 格式错、Settings 校验失败、连接探测失败、停机标志目录不可写（④ M-c）都以退出码 78 拒绝启动，stderr 只有固定文案加异常类型名，不出现 traceback 和口令。

## 8. SSE `GET /stream` 🔒
实时类工程参数的取值、理由、可调范围与修改责任见 [`docs/contracts/T-A230-realtime-params.md`](contracts/T-A230-realtime-params.md)，本节既有端点与事件定义不变。
- `text/event-stream`；每 15 秒发一次 `heartbeat`；支持 `Last-Event-ID` 续传，服务端保留最近 10 分钟的事件；断线时客户端退回到轮询 `/notifications/unread-count`，终端与首页改为每 ≥ 15 秒带 `If-None-Match` 轮询 `/terminal`、`/today`。
- 可续传事件包含 `id: <单调递增字符串>`、`event: <type>` 和 `data: <JSON>`。
- **直播帧的目标口径（TZ-09 落地后生效）**。已定位发布者的新事件帧按 §1 将声明的公开 datetime 输出为同一瞬时的 `+08:00`，保留已有小数秒。各事件现状见下表。`plan_triggered` 另涉 TZ-04 的发布者 `plans/worker.py`。
- **历史重放帧**。携带 `Last-Event-ID` 续传时，从最近 10 分钟的保留窗口补发事件。`notify/transport.py` 在 Redis 按事件 ID 存储 `{event, data}`，`replay()` 读取后用 `json.loads()` 解码。`notifications.py` 的 `sse_message()` 保留事件 ID、事件类型与 `data` 字段原值，重新组装 `id/event/data` 行。续传不回写 Redis，`data` 内的 `Z`、`+00:00` 等偏移字符串在保留期内保持原写法。完整 SSE 线帧任意库存逐字节保真不承诺。若裁定要求，另单处理（待实现）。客户端须按 §1 将直播和重放中的公开时点解析为瞬时。

| event | data | 说明 |
|---|---|---|
| `heartbeat` | `{at}` | `at` 现行经 `_bj_iso()` 输出 `+08:00`，保留已有小数秒。心跳无事件 ID。 |
| `quote` | `{items: [{security_code, name, price, change_pct, amount, t}], data_as_of: string(datetime)}` | 只推送用户自选或持仓的证券，来自缓存。**A-12 终裁规定**：无 quote 变化不发布新的 quote 事件。现行按整组已纳入的 `items` 在 transport 去重（键 600 秒过期），同帧可含未变的旧项。`marketdata/realtime_publish.py:_quote_time` 对字符串入项按 §1 严格解析并保留原串，对原生 aware datetime 转北京时间后调用 `isoformat()`（现行行情日期使用 `T`、秒、可选最多 6 位微秒及 `+08:00`），极值转换溢出时丢该项。`build_quote_data` 逐项丢弃无可信时点或晚于发布截止的项，`t` 等于截止时可纳入。无合格项返回 `None`。帧级 `data_as_of` 非空，按 UTC 瞬时从已纳入项（含旧 stale 项）取最早的 `t` 字符串，同瞬时取输入第一项。`publish_quote` 仅在 transport 写出新帧时返回 `True`，去重返回空串、发布失败或无合格项时返回 `False`。通用 transport 不代做 quote 校验。历史重放绕过新发布器，保留库存 `data` 原值及原时点字符串。尚未统一的公开时点归 TZ-09 目标口径。 |
| `signal` | `SignalEvent`（§5.1，`kind: signal_kind`） | 盘中规则事件。`at` 现行经 `intraday/events.py` 的 `project()` 直接调用 `isoformat()`，UTC 会话下为 `+00:00`。 |
| `candidate_signal` | `{id, security_code, name, state, proposed_action, strategy_key, strategy_name}` | ⚖ 候选信号新建或状态变化。盘中发布的 `state` 为候选存储态，当前 HTTP 有效态见 §7.6。无 datetime 字段。 |
| `reason_released` | `{reason_id, signal_id, code, released_at}` | ⚖ 原因已解除，系统正在重新检查。主线独立发布者未验证。 |
| `plan_draft_ready` | `{plan_draft_id, signal_ids, security_code, name, valid_until}` | ⚖ 生成了新的草案，等待确认。主线独立发布者未验证。 |
| `plan_triggered` | `{plan_id, condition, at}` | 提示"您的计划条件已满足"，**不下单**。`at` 现行由 `plans/worker.py` 取 `row.triggered_at.isoformat()`，UTC 会话下为 `+00:00`。 |
| `suggestion` | `{id, security_code, name, supersedes_id, summary: SuggestionSummary}` | ⚖ 终端用 `summary` 直接更新行。`summary.created_at` 沿用 §5.2 建议投影的时点字符串，UTC 会话下为 `+00:00`。 |
| `notification` | `Notification`（§5.1） | `created_at`、`updated_at`、非空 `read_at` 与 `refs[].at` 现行使用 `notify/service.py` 的 `project()` 直接生成的 ISO 字符串，UTC 行值为 `+00:00`。 |
| `report` | `{date}` | 日报已生成。主线独立发布者未验证。 |
| `data_status` | `{dataset, data_status, data_as_of}` | 数据变旧或恢复（例如采集暂停）。实时行情 `stale` 见 `marketdata/realtime_publish.py:publish_committed_batch`。日线例行收盘发布见 `ingest/daily_bars_consumer.py:_publish_routine_close`。当前有写入批的 `stats.fetched_at` 须为按 §1 严格解析的字符串，不晚于发布钟（含等号），可转北京且归于该交易日，钟面严格晚于 15:00，否则零发布、零认领。上述分支的 `data_as_of` 由对应行情观测或日线采集时点转北京后调用 `isoformat()`（`+08:00`）。整日 `fresh` 由 `_routine_close_complete` 核验参与批的采集证据可严格解析且不晚于发布钟，未来或无效的必需证据使合格当前批至多发 `partial`、不占当日 `fresh` 键。H1 现行例外（待加固）按计数免核 `fetched_at`，条件是 `inserted` 为整数 0 且 `replaced` 缺省或为整数 0。该豁免先于批次状态检查，覆盖零写入的 `ok` 批和通过后续检查的限额续批 `partial` 批。后者的 `issues` 集合须恰为 `{"daily_bars_quota_deferred"}`，且须通过 `plan` 形状和尾部续批核验。采集路径仅在有写入且取得最后响应时点时记录该字段。H2 批次去重时，仅在本次 `SET NX` 成功认领且 `publish(..., daily-close:<id>)` 返回空串时释放。未取得认领则保留已有键，写出新 `fresh` 帧则保留每日键，TTL 24 小时。HTTP 正式日线要求 `fetched_at` 不早于行自身交易日北京时间 17:10，且不晚于查询 `as_of`。本人日线快照仅对快照日当日行要求 `fetched_at` 落在快照日北京时间 [17:10, 17:30]。历史行的入选时点上界是快照日 `as_of`（17:30），`is_final` 仍按行自身交易日北京时间 17:10 判定，见 [日线快照契约 §10 J14](contracts/daily-snapshot-from-bars.md)。17:10 前人工构造的批仍可能发状态帧（基线 ADJ-04，#850 暂缓）。详见 `contracts/daily-bars-source.md` §8.4。 |
| `reset` | `{reason: "expired" \| "unknown", latest_event_id: string \| null}` | 续传点超窗或无法识别，客户端须全量重读（T-A31，§7.11.4） |
| `data_licence` | `{status: data_licence_status, verification_id: uuid \| null, last_error_code: string \| null, at: datetime}` | 本人证书状态变化或验证完成（v0.2.6；不含证书值）。主线独立发布者未验证。 |

**行情类发帧口径（T-M1206-RT-03-ADJ，R1/R2）** ① `data_status`：例行日线收盘批有写入并提交后，可发布 `dataset=daily_bars`、`data_status=fresh` 或 `partial`，`data_as_of` 为对应批次的采集时点。终端与今日页收到后重读各自的 REST 聚合。该帧供刷新，正式收盘行情以 REST 的 17:10 终值门槛及查询时点可见性为准。发帧要求采集时点严格晚于交易日北京时间 15:00，但可早于 17:10，收到帧后重读仍可能取到盘中值。正常调度下早帧能否抵达待 ADJ-04 核实，兜底暂缓，两者均未验证。② `quote`：实时采集批实际写入并提交后，发布方才尝试写入新事件（A-12 终裁，见上表 `quote` 行）。午休、闭市、周末及节假日无周期性或补发的新 `quote`。交易日北京时间 15:05（含）至 17:00（不含）的收盘观察批允许发布，也可发 `dataset=quotes`、`data_status=stale` 的状态通知，该通知独立去重，不以 `publish_quote` 的返回值为门。合法历史事件沿原规则续传，续传点超出 10 分钟窗口或未知时，客户端收到 `reset` 后经 REST 全量重读。③ 到达交易日北京时间 17:10 本身不触发自动 `quote` 终值帧（SSE 不负责 17:10 终值帧，终值以 REST 为准）；仓库内未找到专为该时点发布行情终值帧的定时任务（调度全量未验证）。

`quote` 帧项内省略 `closing_snapshot_at` 与 `formal_close_at`。帧的 `t` 只描述该项行情时点，客户端不得根据帧时点、同码同一时点或既有证明为一条变化后的行情补签。需要证明时读取对应 REST 响应。此条登记既有出线范围，SSE 线协议保持原样。

**行情帧归属（#853 客户端消费）**。`quote` 帧及项均无 `account_id` 或 `trade_date`，候选项按已确认本人、会话代际及聚合查询上下文归属，跨日复用按 §7.3 核对账户、查询成员和项级 `t` 的北京日期（`src/frontend/src/app/streamEvents.ts` 的 `createStreamConsumer`、`src/frontend/src/api/aggregateQuoteSource.ts` 的 `snapshotCandidates`、`src/backend/app/marketdata/realtime_publish.py` 的 `build_quote_data`）。

**`quote` 字段与收包规则**。本节的 `price` 为 JSON `null` 的接纳、空 `name` 拒收，以及显式 `null` 清空涨跌幅或成交额时按下述条件保留收盘证据的规则**待 SSE-NULL（#870，T-M1207-SSE-NULL-APPLY，现头 `a9997b2e`，未合入）合入后生效**。现行 `main` 客户端（`streamEvents.ts` 的 `quotePatch`）已接纳 `change_pct`、`amount` 的显式 `null`，仍拒收 `price` 为 `null` 的项，且不拒收空 `name`。个股缓存采纳的报价若以显式 `null` 将 `change_pct` 或 `amount` 从有值改为空，现行 `main` 会清除原报价的收盘证据和个股 `quotes.close_pending`。生产消费者及有号直接投影的等值重发保留收盘证据已随 #853 生效（`streamEvents.ts` 的 `clearEvidence`）。本节独立定义 SSE `quote`。HTTP 快照的可空口径见 §9.1，HTTP 可空性不外推到 SSE，SSE 字段可空性也不改变 HTTP 返回形状。`items[]` 的六个键与帧级 `data_as_of` 均须出现。

| 字段 | 类型 | JSON `null` 的处理及其他收包规则 |
| --- | --- | --- |
| `items[].security_code` | 非空 `string`，证券代码见 §1 | 拒收该项。 |
| `items[].name` | 非空 `string`，证券简称见 §1 | 为 `null` 或去首尾空白后为空串时，拒收该项。 |
| `items[].price` | `string(decimal) \| null` | 该时点价格缺失，清空缓存旧价。 |
| `items[].change_pct` | `string(decimal) \| null` | 该时点涨跌幅缺失，清空缓存旧幅。 |
| `items[].amount` | `string(decimal) \| null`，单位元 | 该时点成交额缺失，清空缓存旧额。 |
| `items[].t` | 非空 `string(datetime)` | 拒收该项。 |
| `data_as_of` | 非空 `string(datetime)`，取帧内已纳入项中最早瞬时对应的 `t` 原串 | 缺失或未通过接收钟可信校验时不处理该帧。可信的帧级 `data_as_of` 与最早合格项的瞬时不一致时，继续处理合格项。采纳新报价的行按 §5.1，取本行实际采纳的行情 `t` 与同码建议可证时点中最早的非空值，独立计算行截至。未采纳新报价的行保留原截至。 |

- 发布投影由 `realtime_publish.py:build_quote_data` 检查项级时点及发布截止。价幅额部分或全部为 `null` 的项在时点合格时仍可纳入。`price`、`amount` 由 `_number_text` 投影，`change_pct` 由 `change_pct_text` 投影，`volume` 不在本帧中。
- 价幅额的非空值使用 §1 的十进制字符串。空值仅用显式 JSON `null`。任一项级必填键缺失、为空串、类型不符，或价幅额字符串不符合十进制格式、项级 `t` 无效时，拒收该项，同帧其他合格项继续处理。缺键没有“沿用旧值”的语义。帧级 `data_as_of` 缺失、格式无效或时点不可信时不处理该帧。可信的帧级 `data_as_of` 与最早合格项的瞬时不一致时，按上表 `data_as_of` 行处理。
- 项级 `t` 早于已有同码报价时拒绝该项的缓存更新。合格项写入时，显式 `null` 覆盖对应字段的旧值，缓存写为 `null`、展示为缺失，同项其他有效字段及 `t` 照常更新。价幅额全部为 `null` 时仍保留项级 `t`。不得将空值转换为零或空串，也不得将旧值与新时点拼接。
- 生产消费者 `createStreamConsumer` 及有号直接投影 `applyStreamEvent`（均见 `src/frontend/src/app/streamEvents.ts`）收到与缓存同码、`t` 同一瞬时、价幅额数值等值且仅时区写法不同的合格报价时，按重发处理，保留缓存中的原 `t` 字符串、原报价组及其匹配的收盘证据和个股 `quotes.close_pending`。合格项的 `price` 为 `null`，或与旧报价相比 `t` 瞬时改变、任一传入的非空价幅额数值发生变化时，清除原报价的 `closing_snapshot_at`、`formal_close_at` 及个股 `quotes.close_pending`，其余缺口保序保留。无号直接投影 `applyStreamEvent` 沿用 `main` 的 F5 兼容规则，`t` 原串不同即清除上述证据和个股 `quotes.close_pending`。该例外是否长期保留，待前端及测试确认（未验证）。旧报价存在、价格非空且数值等值、`t` 原串相同、其余传入的非空数值也等值时，`change_pct` 或 `amount` 的显式 `null` 仅清对应字段，并保留已有的收盘证据及待终值缺口。价格缺失时不展示收盘价、待日线终值提示或依赖现价的衍生值。SSE `quote` 本身不提供收盘证据。

研究候选（v0.2.9 T-A11，§7.7A）没有 SSE 事件。

### 行情时点的发布与接收截止

- 服务端发布和读口采用零容差，含截止等号。日线当前批 A1 要求 `fetched_at ≤ 发布钟`（`daily_bars_consumer.py:_publish_routine_close`），SSE 新发布的项级 `t` 不晚于发布钟（`realtime_publish.py:build_quote_data`），已提交实时批的 SQL 取行同时要求 `ts <= at` 和 `fetched_at <= at`（同文件 `publish_committed_batch`）。HTTP 实时读口 `quotes_read.py:_realtime_snapshots` 要求 `ts`、`fetched_at` 均不晚于查询 `as_of`。HTTP 正式日线读口 `quotes_read.py:_daily_closes` 要求 `fetched_at` 不晚于查询 `as_of`，并用 `daily_finality.py:final_daily_bar_clause` 要求其不早于行自身交易日北京时间 17:10。
- 客户端 SSE 按接收钟加 5 分钟校验时点，含等号。出处为 `src/frontend/src/app/streamEventTime.ts:isTrustedEventTime`（`maxFutureMs = 5 * 60 * 1000`）与 `streamEvents.ts:applyStreamEvent`（默认接收钟为 `Date.now()`），随 #835 合入。5 分钟的取值依据及部署时钟差均未验证。前端正则的小数位数不限，7 位小数可通过，与服务端字符串入项的 1–6 位上限不对称，收紧待前端另单。HTTP 前端目前尚无等价入站校验。

---

## 9. 契约测试要点（T-T17 等）
- 所有非 `/admin/*` 的响应示例都能用 OpenAPI schema 校验通过（`/admin/*` 不在 `openapi.json` 中，按本契约 §5.1、§7.9 的结构逐接口断言，v0.2.8）；所有统计字段都带 `n`，缺少即失败。
- 候选信号和建议的响应中，P1 要求的四个数组都非空，`model_refs[*].role == "auxiliary"`。
- 不存在任何 `POST /candidate-signals/{id}/convert` 一类的接口；只有 `/plan-drafts/{id}/confirm` 能创建 `origin=plan_draft` 的计划。
- 未登录、普通用户、非 `approved` 账号访问任何 `/admin/*`（含 `/admin/evaluation/*`、不存在的子路径、用错方法、缺 CSRF）一律 404，响应体与不存在的普通路径逐字节相同（`request_id` 除外），不带 `Allow` 头；全文不得再出现“`/admin/*` 返回 403”。
- 任何响应、日志和错误信息中都不出现 licence、原始股东代码或资金账号（用虚构 fixture 做扫描）。
- 行情类接口在采集服务暂停时返回 `data_status:"stale"`，而不是 5xx，也不会触发上游调用。
- **命名（v0.2）**：OpenAPI schema 与所有示例中不得出现字段名 `evidence_id`、`pass`（规则结果）、平铺的 `stop_loss`/`take_profit`（必须在 `stops` 内）；所有 `score` 字段为 0–100 整数或 `null`；凡含 `security_code` 的对象都有 `name`。
- `Suggestion.dimension_matrix` 与 `strategies[].dimension_views` 一致（单元格的 `score`、`view`、`key_evidence_ids` 可由后者推出）；`executability.status` 与候选信号的原因状态一致。
- **导入提示码**：§4.1 与 plan.md 3.5A-1 的表逐行一致；共 46 个、21 error / 25 warning；夹具 `expected.json`（测试维护，唯一期望来源）中出现的 code 都在 §4.1 内。
- `/terminal`、`/today`：查询次数与行数无关（无 N+1）；`rows ≤ 300`、各列表 ≤ 50；带 `If-None-Match` 且未变时返回 304。
- **前端依赖**：`package.json` 与 lockfile 中不得出现 `ag-grid-enterprise` 或 `@ag-grid-enterprise/*`（终端表格只用 AG Grid Community，MIT）；CI 失败即阻断合并。
- 密钥与敏感信息扫描规则见 plan.md 7.4A（S1–S9）。
- 命名空间：`error_codes`、`reason_codes`、`import_codes` 三者没有重名；码类取值全部匹配 `^[A-Z][A-Z0-9_]*$`，其他枚举取值匹配 `^[a-z0-9][a-z0-9_]*$`。
- `/meta/enums`：`enums` 的键集合与第 3 节表名一致，每个取值与本文逐项一致（从 markdown 解析做快照对比）。
- 健康检查：停 db 或 redis → `/health/ready` 返回 503、`status: "down"`；只停 ingest 心跳 → 200、`degraded`、`ingest: "stale"`；写入 `ingest:paused` → `paused` 优先；`/health/live` 在依赖全停时仍 200。
- 405：`DELETE /api/v1/health` → `405 METHOD_NOT_ALLOWED` + `Allow` 头；非管理员（含未登录）对 `/admin/*` 用错方法 → 404，无 `Allow` 头。
- **v0.2.3**：
  - `/horizon-assessments`：每条 `reasons[].evidence_ids` 都能在同一响应的 `evidence[]` 中找到；`classifier_version` 匹配语义化版本正则；`inputs_missing` 非 null、去重、升序、每项以 `f.` 开头；每个分数 ≤ 对应周期 `caps[].cap` 的最小值；~~novice 夹具 `caps` 含 `kind: "requires"` 的 SH0C/IT0C~~（v0.2.5/v0.2.6 作废：画像类规则只进 `hints[]`，`kind` 只有 `gate`、`data_missing`，见 v0.2.6 验收）；`SH0C`/`IT0C` 不出现在 `/meta/enums.reason_codes`（#23）。
  - 认证（#24–#27）：用户名 3 位 → 400；~~consents 两项~~（v0.2.5 作废）；改密后旧 `sid` 401、响应带新 `sid`；超过绝对过期的会话 401；邀请码各类无效情形返回完全相同的响应体。
  - 纯离场策略：未持有的证券不出现 H-01 类结论；持有时其 `state`/`action` 只在 §5.2 允许的集合内；其单元格 `rules_total == 0`、`score == null`、`exit_hits ≤ exit_total`。
  - `consensus.status` 与行级 `divergent` 按 §5.2 的定义可由 `strategies[]` 重算得出。
  - OpenAPI schema 与所有响应示例中不得出现 provider 值 `local`；`Evidence.provider` ∈ `data_provider`；`cash_available` 只出现在 `/terminal.account`。
  - 所有 `RuleRef.dimension` 非空。
  - `POST /notifications/{id}/read`、`/notifications/read-all` 返回 204 且无响应体。
- **v0.2.6**：
  - 任何响应（含 `/me/data-licence`、`/admin/data-licences`、错误体、SSE、通知）、日志与 `ops.ingest_request_log` 中都找不到测试证书字符串及其任意 ≥ 4 位的子串（测试证书为运行时生成的虚构值）；`DataLicenceStatus` 无 `licence`、`masked`、`last4` 类键。
  - `api` 进程环境中没有 `DATA_LICENCE_SEAL_PRIVATE_KEYS`；仅凭 `api` 的配置无法解密库中密文；`api` 数据库角色 SELECT `ciphertext` 被拒。
  - 两个用户 PUT 同一证书 → 第二个 `409 DATA_LICENCE_IN_USE`；第一个 DELETE 后第二个可设置。PUT 含 `/`、`?`、空白的值 → 400，消息不含输入值。
  - 回放模式：上游 102 → `invalid`，之后该证书外呼次数为 0，其他证书不受影响；101 → `quota_exceeded`，`paused_until` 为次日 00:01（北京时间）；103 → `ip_limited`，暂停 120 秒，1 小时内第 3 次 → 暂停 1 小时并产生 `data_licence` 通知。
  - **草案（T-A75，风控，需另一个模型复核）**：上条“1 小时内第 3 次”按**用户**累计，不按证书行 id；DELETE 后再 PUT（同一或不同证书）、点“测试”、`ingest` 重启都不清零；计数与升级暂停以 `ops.data_licence_events` 中 `actor=ingest` 的 `ip_limited` 事件及升级标记（`event=paused`、`actor=ingest`、`to_status=ip_limited`）为准，按数据库 UTC 时间计算；升级暂停期内该用户任何证书都不外呼、不验证（#13“换成不同证书照常验证”顺延到暂停结束）；记录写不进库时按已升级处理。方案见 `docs/reviews/T-A75-ratelimit-escalation-fix.md`
  - 用户 B 证书 `invalid` 时：B 的行情接口 `data_status ∈ {stale, unavailable}` 且 `gaps` 含 `data_licence_unavailable`；`manual_refresh` → `409 DATA_LICENCE_UNAVAILABLE`；`ingest` 没有用 A 或管理员的证书为 B 发出任何请求。
  - `per_licence` 模式下，A 读到的所有行情行的 `source_licence_id` 都是 A 的证书。
  - 公平：A 积压 10,000 个 P1、B 有 1 个 P0 → B 的 P0 在下一个调度轮发出；A、B 各有 P1 时交替发出；每证书每分钟调用数不超过其上限。
  - 分类器：无底仓时 `intraday_t` 分数为 0 且 `caps` 中没有 `IT0`；同时 `experience=novice` → `hints` 仍含 `IT0C`；`caps[].kind` 只出现 `gate`、`data_missing`；ST 股 → `caps` 含 `{kind: "gate", rule_id: "HG4", cap: 59}`；财报不足 12 期 → 含 `{kind: "data_missing", rule_id: "LG0", cap: 59}`。
  - 画像不匹配时建议卡的 `confidence` 与画像匹配时相同；画像相关字段未填写时 `warnings` 中没有画像提示。
  - 创建 `risk_level: high` 模板的实例不需要任何确认字段 → 201。
  - `/meta/enums.version == "v0.2.6"`（v0.2.7 起为 `"v0.2.7"`，v0.2.8 起为 `"v0.2.8"`，见 v0.2.8 验收 1），含 `data_licence_status`、`data_licence_tier`；`error_codes` 含三个 `DATA_LICENCE_*`。
- **v0.2.5**：
  - `/meta/consent-docs`、`/legal/terms`、`POST /me/consents`、`/me/risk-assessment*` → 404；`/meta/enums` 不含 `consent_key`、`legal_doc_key`、`consent_presentation`、`assessment_status`，`reason_codes` 为 22 个且不含 `PROFILE_OR_CONSENT_MISSING`，`error_codes` 不含 `CONSENT_REQUIRED`、`STRATEGY_FIT_ACK_REQUIRED`。
  - 注册带或不带 `agreements` 都 201，库中不产生同意记录；`Me` 无 `consents`、`risk_assessment` 键。
  - 无画像、或画像不满足任何条件时，⚖ 接口、`POST /imports`、`POST /trades` 均不返回 403。
  - 分类器 1.2.0：画像全空时 `short`/`intraday_t` 分数与“画像全满足”时相比只差加分项（不出现 59 封顶）、`hints=[]`；`experience=novice` 时 `hints` 含 `SH0C`、`IT0C`，`caps` 不含二者，`suitable` 与 novice 前相同（其他条件不变）；`risk_tolerance=2` → `hints` 含 `SH0`；`effort=low` → 含 `SH0B`、`IT0B`。~~`IT0`（无底仓）仍为 `caps` 中 `kind=requires`~~（v0.2.6 作废：`IT0` 判 0 分不进 `caps`，见 v0.2.6）。
  - `POST /strategy-instances` 对不适合的周期 → 201 且 `warnings` 非空；请求带 `fit_ack` 被忽略。
- **v0.2.4**：
  - `apply_note` 201 字 → 400。（`agreements` 相关用例 v0.2.5 作废）
  - CSRF：头与 Cookie 一致但与会话内令牌不符 → 403 `CSRF_FAILED`。
  - §4.1“处理选项”表中每个码的 `resolution_choices` 与实际返回一致；`force_import` 不带理由 → 400；`POST /trades/{id}/void` 两次 → 第二次 409。

- **v0.2.7 验收**（T-A08）：
  1. `/meta/enums.version == "v0.2.7"`（v0.2.8 起为 `"v0.2.8"`）；`enums` 的键集合等于 §3 表名集合（包括新增的 18 个枚举与 `data_provider.exchange`）。
  2. `/strategies` 每个元素都有 `risk_level ∈ card_risk_level`；`?risk_level=high` 只返回 high；未关联卡片的模板为 `normal`；派生版本与母版本一致。
  3. `GET /strategy-instances`：默认不含 `archived`；`?status=archived` 只返回 archived；各 `order` 下翻页不重复、不遗漏（插入并发数据后再翻页）；改变筛选后沿用旧游标 → `400 INVALID_CURSOR`。
  4. 状态机：对 4 种状态 × 4 种操作的 16 种组合，结果全部符合 §6.0A（200 转换 / 200 幂等 / 409 + `allowed` 正确）；幂等的空操作不写事件、不改 `updated_at`；`origin=system` 的实例 archive → 409 且 `allowed` 不含 `archived`；对同一实例并发 10 次 pause，只产生 1 条 `paused` 事件。
  5. 系统暂停 → 用户 resume：`paused_by`、`pause_reason_code`、`paused_until` 全部清空，事件 `actor="user"`，`detail.released_reason_code="LOSS_STREAK_PAUSE"`；用户暂停的实例到期后不会被系统恢复。
  6. 搜索：夹具中 `600000`、`600000.SH`、`SH600000`、`示例银行`、`SLYH`（拼音首字母）、曾用名、北交所旧代码各自命中，`match_kind` 正确；排序符合层级与平手规则（固定夹具做快照测试）；`limit=51` → 400；默认不含 `delisted` 和 `index`。
  7. **pg_trgm 中文可用**：迁移中执行 `CREATE EXTENSION IF NOT EXISTS pg_trgm`；部署检查 `SELECT show_trgm('示例银行')` 返回非空数组。数据库为 C locale 而返回空数组时，模糊匹配回退为 `ILIKE '%q%'`，并在启动日志告警。
  8. `/securities?q=` 别名返回 `[{security_code, name}]`、最多 20 条，前 20 条与 `/securities/search` 的结果一致。
  9. 个股读接口：本人证书不可用时返回 `200`，`data_status ∈ {stale, unavailable, partial}`，带 `data_licence_unavailable` gap，**从不返回** 409；用户 A 的证书取到的数据不会出现在用户 B 的响应里（两个用户、两张证书的夹具，证书值运行时生成）；在 Q2 / T-A04 确认前，公开主数据的任何字段都不来自他人（含管理员）证书。
  10. `SecurityProfile`：证书不可用时公开主数据字段（v0.2.7 #19 所列）仍然齐全，`data_status="partial"`；响应中没有 `full_name`；北交所旧代码 → `404` 且 `details.superseded_by` 为新代码。
  11. 财务：`limit=41` → 400；`as_of` 早于某期的 `available_from` 时不返回该期；指数返回空 `items` + `no_source`。
  12. 公告：任何 `url` 都是 https 且主机在白名单内；响应中没有正文或摘要字段；`disclaimer` 与固定文案逐字一致。
  13. 周 K：用固定日线夹具（含节假日周、整周停牌周、`sf=1` 占位行、盘中当日 bar）验证 `t`、OHLC、`pre_close`、`is_final`、整周停牌不出 bar；`qfq` 周 K 的 `close` 等于同一请求下 `qfq` 日 K 在 `t` 日的 `close`。
  14. `/today`：新增的 4 个顶层字段都存在；`alerts` 不含 `origin=plan_condition`；`alerts` 和 `plan_triggers` 的每个 `evidence_ids` 都能在 `evidence[]` 中找到；三块的排序符合 §7.3 补充；`data_gaps.more` 恒为 false；每条 `risk_flags` 的 `risk_event_id` 都能在 `/risk-controls/events?status=active` 中找到。
  15. 禁用词：`alerts[].title`、`plan_triggers[].condition_text` 的服务端拼接部分、`data_gaps[].message`、`SectorFlow`、`Announcement.disclaimer` 都通过合规禁用词校验。
- **v0.2.8 验收**（T-A09）：
  1. `/meta/enums.version == "v0.2.8"`（v0.2.9 起为 `"v0.2.9"`，见 v0.2.9 验收 1）；`security_type` 含 `etf`，`gap_reason` 含 `not_applicable`；前端 `CONTRACT_VERSION` 同步。
  2. `/admin/ingest/status`：没有 `licence` 键，有 `licences` 与 `licences_truncated`；设置两张测试证书（A `active`、B `quota_exceeded`）时各一行，键集合等于 `IngestLicenceStatus`，B 排在 A 前；`not_set` 用户不出现；`queue_depth`、`calls_today` 与 `/admin/data-licences` 同一证书的值一致。
  3. 证书不泄露：`/admin/ingest/status`、`/admin/data-licences` 的响应全文不含任一测试证书值的长度 ≥ 4 的子串，也不含密文或 HMAC（测试证书值只在测试进程内随机生成，不写入仓库）。
  4. `/admin/data-licences` 元素含 `licence_id`，与 `/admin/ingest/status` 中同一证书的 `licence_id` 相等；未设置证书的用户为 `null`。
  5. `openapi.json` 的 `paths` 中没有任何 `/admin` 前缀的路径；§7.9 的每个管理端接口都有按本契约结构断言的契约测试。
  6. ETF 搜索：不传 `types` 时按 ETF 代码或简称能搜到，`type="etf"`、`board=null`；`types=stock,cdr` 时搜不到；同层排序 `stock` > `cdr` > `etf` > `index`；可转债代码搜不到。
  7. ETF 资料与数据：`/securities/{etf}` 的 `board`、`risk_flag`、股本、`industry` 为 `null`，`concepts=[]`，且不因此出现 gap；financials、fund-flows、factors、announcements 均为 `200`、空 `items`、`data_status="unavailable"`、`gaps[0].reason="not_applicable"`；指数的 financials 仍为 `no_source`。
  8. ETF 行情与持仓：`/quotes`、`/bars`、`/terminal` 对 ETF 与股票同口径，价格为 3 位小数字符串；含 ETF 成交的交割单可导入并重建出 ETF 持仓；可转债行给出 `IMPORT_UNKNOWN_SECURITY`。
  9. ETF 策略：`POST /strategy-instances` 以 `scope="security"` + ETF → `422 INSTANCE_SCOPE_INVALID`，`details` 含 `security_type="etf"`、`issue="security_type_not_supported"`；`scope="account"` 的实例在账户含 ETF 持仓时正常 `201`，运行后不对 ETF 产生候选信号或建议；分类器对 ETF 四个周期都是 0 分且不产生 `proposed` 实例；H-01 不挂到 ETF 持仓。`scope="security"` + 不在证券主数据中的代码 → `422 INSTANCE_SCOPE_INVALID`，`details` 为 `{scope, security_code, issue:"unknown_security"}`（v0.2.8 补充）。
  10. 注册蜜罐（在 `registration_mode=open` 的测试环境中）：`website` 非空 → `201`，响应键集合与正常注册相同，`users` 无新增、邀请码未消耗，审计有一条 `auth.register_honeypot` 且 `detail` 中没有用户名、口令、申请说明；`form_started_at` 为 1 秒前或未来时间 → 同样命中；5 秒前或不传 → 正常创建；带这两个字段不报 400，带其他未知字段仍报 400；命中的请求计入 IP 限速（同一 IP 第 6 次 → `429`）；`closed` 模式下命中也返回 `503 REGISTRATION_CLOSED`。
  11. 暂停期 PUT：管理员 pause 后，用户 PUT 新证书 → `202` 且 `status="paused_by_admin"`，没有验证任务入队，`ingest` 不用该证书发出任何请求；DELETE 后 GET 仍为 `paused_by_admin`，再 PUT 仍为 `paused_by_admin`；`POST /me/data-licence/test` → `409 DATA_LICENCE_UNAVAILABLE{status:"paused_by_admin"}`；管理员 resume 后为 `pending_verification` 并投递验证；暂停期间删除证书后 resume → `not_set`。重复暂停（v0.2.8 补充）：已暂停时再次 pause → `204`；暂停后用户删除证书，再次 pause → `204`（不是 409），GET 仍为 `paused_by_admin`；未暂停且未设置证书时 pause → `409 DATA_LICENCE_NOT_SET`。
  12. 重复 PUT 同一证书：`quota_exceeded`、`ip_limited` 状态下 → `202`，状态与 `paused_until` 不变，没有验证任务入队；`active` 但熔断中（`paused_until` 未到）→ `paused_until` 保留；`invalid` 状态下 → `pending_verification` 并验证。删除后重新提交（v0.2.8 补充，T-B04a-x）：`quota_exceeded`、`ip_limited`、`active` 且 `paused_until` 未到期三种情况下，DELETE 后在 `paused_until` 到期前 PUT 同一证书 → `202`，`status` 与 `paused_until` 恢复为删除前的值，没有验证任务入队；PUT 不同证书 → `pending_verification` 并验证；`paused_until` 到期后 PUT 同一证书 → `pending_verification` 并验证；库中和响应中都没有证书明文，响应中也没有指纹。
  13. 前端路由：访问 `/` 重定向到 `/today`。
  14. 证书设置开关（v0.2.8 补充）：`DATA_LICENCE_SETTINGS_ENABLED=false` 时，`PUT`、`PATCH /me/data-licence` 和 `POST /me/data-licence/test` → `503 MAINTENANCE`，库中没有写入、没有验证任务入队；`GET` → `200`，`DELETE` → `204`；`APP_ENV=production` 且未设置该变量时同样为关闭；前端收到该 503 时显示“设置暂未开放”。
- **v0.2.9 验收**（T-A10）：
  1. `/meta/enums.version == "v0.2.9"`；`enums` 的键集合等于 §3 表名集合（比 v0.2.8 多 4 个：T-A11 的 3 个见下方“v0.2.9 验收（T-A11）”第 1 条；`candidate_signal_event_cause` 取值与顺序为 `executability_check` `reason_released` `user` `expiry` `invalidation` `supersede`）；前端 `CONTRACT_VERSION` 同步。
  2. 可转债持仓：导入含可转债行的交割单（`import_as_is`）后，`/portfolio` 中该行 `security_type=null`、`estimated=true`、`market_value`/`pnl`/`pnl_pct` 为 `null`、`weight_pct` 等于成本估算值，顶层 `data_status="partial"`；有现价的股票与 ETF 行 `estimated=false` 且 `security_type` 非空（在主数据中但缺现价的行 `estimated=true`、`data_status="partial"`，v0.2.9 #31）；`/terminal` 同一持仓的 `holding` 字段一致；该行不产生候选信号、建议与风控止损事件。
  3. 候选信号事件：`/candidate-signals/{id}/events` 返回 `{items, next_cursor}`，按 `at desc, id desc`，翻页不重不漏；每个 `cause` 都在 `candidate_signal_event_cause` 内；确认草案后最新一条为 `{from:"drafted", to:"confirmed", cause:"user"}`；元素没有 `detail` 键。
  4. `NonExecutableReason` 列表与详情都有 `security_code`、`name`，与所属信号一致；不带 `status` 时只返回 `active`；`status=released` 只返回已解除；`status=all` 含 `active`、`released`、`obsolete`；带 `signal_ids=` 不带 `status` 时同样只返回 `active`。
  5. `BLOCKLISTED`、`USER_MUTED` 原因调用 `/release` → `409 REASON_NOT_MANUALLY_RELEASABLE`，原因保持 `active`；删除对应 `/restrictions` 后由系统重新检查并解除（`released_by="system"`）。`STRATEGY_CONFLICT` 的 `evidence` 中含对方信号 id。
  6. 跟踪统计：不传 `scope` 时为 `mine`；`scope=site` 的响应不含任何用户 id、用户名或个股持仓字段；`scope=other` → `400 VALIDATION_ERROR`。
  7. 多信号草案：同一证券、同一动作的两个信号 → `201`，`signal_ids` 两个都在；跨证券或动作不同 → `400 VALIDATION_ERROR{field:"signal_ids"}`；方向相反且带 `STRATEGY_CONFLICT` → `409 SIGNAL_NOT_EXECUTABLE`。
  8. 整手：科创板买入草案 `qty_range.min ≥ 200`、`lot=1`；科创板 `chosen_qty=150`（低于起买量）或主板 `chosen_qty=150`（不是 100 的整数倍）→ `400 VALIDATION_ERROR{field:"chosen_qty", issue:"lot_rule"}`，即使带 `deviation_ack=true`；主板 `chosen_qty=300` 在区间外且 `deviation_ack=true` → `201`；卖出全部可卖数量（含零股）→ `201`。
  9. 放弃草案：`POST /plan-drafts/{id}/discard` 请求体 `{}` → `200`、`status="discarded"`；请求体 `{"note": "示例"}` 同样成功，库中、审计和响应中都没有该备注；非 `pending` 草案 → `409 INVALID_STATE_TRANSITION`。
  10. 关闭注册（T-T23）：`registration_mode=closed` 时，正常请求体、非法 JSON、缺 `username`、`password` 为数字、带未知字段、命中蜜罐的请求体，一律 `503 REGISTRATION_CLOSED`，响应体相同，都不返回 400；`users` 无新增，不写蜜罐审计。
  11. 证书设置开关（T-T23）：`DATA_LICENCE_SETTINGS_ENABLED=false` 时，`PUT /me/data-licence` 格式错误（如 `licence` 含空白）→ `400 VALIDATION_ERROR`，格式正确 → `503 MAINTENANCE`；`PATCH` 带错误类型的 `tier` → `400`，格式正确 → `503`（未设置证书时也是 503，不是 409）；`POST /me/data-licence/test` → `503`；`GET` → `200`，`DELETE` → `204`。
- **v0.2.9 验收**（T-A11 研究候选，§7.7A）：
  1. 枚举：`/meta/enums` 含 `research_candidate_status`（`researching` `watching` `dropped` `planned`）、`research_candidate_origin`（`strategy_screen` `suggestion` `manual` `from_stock`）、`candidate_decision`（`continue` `watch` `drop`），取值与顺序同 §3，且与库表 CHECK 一致。
  2. 只看本人：用户 A 的候选，用户 B 调 `GET /candidates/{id}`、`/versions`、`/versions/1`、`POST /candidates/{id}/versions` 都是 `404`；B 的 `GET /candidates`（含 `status=all`）不含 A 的候选；B 用 A 的建议 id 查 `?suggestion_id=` 得空列表；B 以 `origin=suggestion` 引用 A 的建议 → `400{field:"suggestion_id", issue:"not_found"}`，响应与引用不存在的 id 完全相同。
  3. 新建：`manual` → `201`，`status="researching"`，`current_version.version_no=1`、`decision=null`，`conditions_to_hold` 每条 `epistemic_type="hypothesis"`；同一 `Idempotency-Key` 同体重放返回同一候选、不新增行；`origin=strategy_screen` → `400{issue:"not_supported"}`；ETF、指数 → `400{issue:"security_type_not_supported"}`；未知代码 → `400{issue:"unknown_security"}`；条件既无 `verify_by` 也无 `verify_method` → `400{issue:"verification_required"}`；`origin=suggestion` 带不一致的 `security_code` → `400{issue:"mismatch"}`。
  4. 重复：同一用户同一证券已有 `researching` 或 `watching` 的候选 → `409 CONFLICT{field:"security_code", existing_id}`，`existing_id` 为该候选；并发两个 `POST` 只有一个 `201`；该候选 `drop` 后再建 → `201`；不同用户的同一证券互不影响。
  5. 版本与决定：正确的 `base_version_no` + `decision=watch` + 理由 → `201`，`status="watching"`、`version_no` 加 1，旧版本内容逐字不变；过期的 `base_version_no` → `409 VERSION_CONFLICT{current_version_no}`；`decision` 非 null 而无理由、或 `decision=null` 带理由 → `400`；不带 `decision` 的新版本状态不变；`drop` 后再建版本 → `409 INVALID_STATE_TRANSITION`，`from="dropped"`、`allowed=[]`。
  6. 不可变：对 `/candidates/{id}`、`/candidates/{id}/versions/{n}` 调 `PUT`、`PATCH`、`DELETE` → `405` 且带 `Allow` 头；直接在库中 `UPDATE`/`DELETE` `candidate_versions` 被触发器拒绝。
  7. 回看：建第 1 版后改变数据（如证券 `risk_flag`、本人持仓变化），`GET /versions/1` 的 `reasons`、`counter_evidence`、`fit_assessment`、`evidence` 与创建时逐字相同；新建第 2 版才反映新数据。
  8. 系统内容：`origin=suggestion` 的 `reasons`、`counter_evidence` 每条都能在来源建议的 `strategies[].reasons`、`strategies[].counter_evidence` 或 `risk_flags` 中找到同文，`evidence_ids` 都能在本版本 `evidence[]` 中解析；`manual` 的 `reasons=[]`；画像未填写 → `profile_filled=false`、`hints=[]`；未导入持仓 → `holdings_available=false`，`warnings` 中没有持仓类提示。
  9. 隐私与删除：候选版本对应的 `data_snapshots` 行 `user_id` 为本人；关联的 `claims` 行 `user_id` 为本人（不为 null）；本人证书不可用时 `data_status` 降级，内容中没有任何来自他人证书的数据；对该用户运行账号数据删除后，`research_candidates`、`candidate_versions`、对应的 `claim_links` 与 `claims` 都为 0 行。
  10. 列表：不带 `status` 时不含 `dropped`；`status=dropped` 只含 `dropped`；`status=all` 全部；非法值 → `400`；§1.2 分页按 `created_at desc, id desc` 翻页不重不漏；`origin=`、`security_code=`、`suggestion_id=` 过滤生效。
  11. 无通知、无草案：新建候选、新建版本、`drop` 都不产生 `notifications` 行，也没有 SSE 事件；研究候选的状态在本版不会变为 `planned`，`plan_ids=[]`、`strategy_run_id=null`。
- **v0.2.9 验收**（T-F22 管理端证书遗留，§7.9）：
  1. resume 幂等：用户已设置证书且未被管理员暂停（如 `active`）时 resume → `204`，`status`、`paused_until` 不变，`audit_logs`、证书事件表、`notifications` 都没有新增行；未暂停且未设置证书时 resume → `409 DATA_LICENCE_NOT_SET`。
  2. 列表排序：多个用户 `created_at` 不同时按 `created_at desc`，相同时按 `id desc`；带 `?status=paused_by_admin&q=示例` 的结果与不带参数时相同。
  3. 理由不外露：以虚构理由“示例理由”pause 后，`/admin/data-licences`、`/admin/ingest/status`、`/me/data-licence`、该用户的通知与 SSE 的响应全文都不含该理由与管理员用户名；`audit_logs` 中有一条 `action="data_licence.paused"`、`detail.reason` 为该理由的记录。
  4. 冷却：回放上游 101 后，同一证书在 `/admin/data-licences` 与 `/admin/ingest/status` 中都是 `status="quota_exceeded"`，`paused_until` 非 null 且两处相等。
  5. 通知：`active` 时 pause → 该用户新增 1 条通知，`kind="data_licence"`、标题“数据证书已被管理员暂停”、`target.type="none"`，正文不含理由；再次 pause → 不新增；resume → 新增 1 条“数据证书已被管理员恢复”；再次 resume → 不新增；暂停期间删除证书后 resume → 状态为 `not_set`，新增 1 条恢复通知；其他用户没有任何新增通知。
- **v0.2.9 验收**（#30 前端待定裁定，§1.3、§7.6、§7.7、§7.7B）：
  1. CSRF 白名单：`POST /auth/login`、`/auth/register` 不带 `X-CSRF-Token` 照常处理；带外站 `Origin` 的 login → `403 CSRF_FAILED`，不带 `Origin` → 照常；已登录但不带头的 `/auth/logout`、`/auth/password`、`POST /imports`（multipart）→ `403 CSRF_FAILED`；无会话的其他写请求 → `401 AUTH_REQUIRED`。
  2. 判定顺序：未登录发超过上限的请求体 → `413`；未登录发非法 JSON → `401`（不是 `400`）；已登录、缺 CSRF、发非法 JSON → `403 CSRF_FAILED`；非管理员不带 CSRF 写 `/admin/*` → `404`；`closed` 时带外站 `Origin` 的注册 → `503 REGISTRATION_CLOSED`。
  3. 候选信号事件：新信号的第一条事件 `from=null`、`cause="executability_check"`；拟定草案后有一条 `to="drafted"`、`cause="user"`。
  4. `STRATEGY_CONFLICT`：两个对方信号时 `evidence` 恰有两条 `key="signal.conflict_signal_id"`，`value` 分别为两个对方信号的 id。
  5. `POST /plan-drafts`：方向不同的两个信号 → `400`（不是 `409`）；同向但其中一个带 `STRATEGY_CONFLICT` → `409 SIGNAL_NOT_EXECUTABLE`；确认时数量不合手数 → `400`，`details.fields[0]` 含 `issue="lot_rule"`、`min_buy`、`step`；科创板可卖 350 股时卖 150 → `400`，卖 250 或 350 → 通过。
  6. `/plans`：默认列表不含 `done`、`cancelled`；`candidate_id` 非 null → `400`；同证券同动作重复创建 → `409 CONFLICT{existing_id}`；`triggered` 时新建版本 → `active`；关闭后再关闭或建版本 → `409 INVALID_STATE_TRANSITION`，`allowed=[]`；`PUT`/`PATCH`/`DELETE` → `405`。
  7. `/alerts`：默认只含 `new`、`read`；`dismissed` → `read` → `409`，`allowed=[]`；同状态 PATCH → `200` 不变；`origin=plan_condition` 的提醒出现在 `/alerts`，不出现在 `/today` 的 `alerts`；`POST /alerts` → `405`。
  8. `/meta/enums` 含 `plan_status`、`plan_condition_type`，值与 §3 一致；持仓含可转债且行业数据已接入时 `exposure.sector` 有 `name="未分类"` 一项，RC4 不因其触发。
- **v0.2.9 验收**（T-A04 证券主数据与搜索；T-T 复测补 414；#35 预览行；#36 刷新响应）：
  1. 枚举与错误码：`/meta/enums` 的 `enums` 比上一节多 `security_reconciliation_kind`、`security_reconciliation_source`（§3 共 86 个），取值与 §3 一致；`error_codes` 含 `URI_TOO_LONG`，HTTP 414。
  2. 414：经 nginx 发请求行超过 8192 字节的 GET（未登录、已登录、`/admin/*`、不存在的路径各一次）→ 都是 `414`，`error.code="URI_TOO_LONG"`、`message="请求地址过长"`、`details.max_bytes=8192`，`error.request_id` 与 `X-Request-Id` 相等，`Cache-Control: no-store`。
  3. 曾用名首字母：虚构夹具证券“示例银行”的曾用名“示例发展”，搜 `SLFZ` → 命中，`match_kind="former_name"`、`matched_text="示例发展"`；搜“示例发展”同层同结果。
  4. 多音字与去 ST：简称含多音字时，每种读音组合的首字母都命中 `initials_exact`（组合不超过 16 个时）；超过 16 个时默认读音那一组一定保留；`*ST示例` 用 `SL`、`STSL` 都能命中。
  5. 隔离：对账夹具中的 `vendor_unknown` 代码搜不到，`/securities/{code}` → `404`；`/admin/securities/reconciliation?kind=vendor_unknown` 能看到该行。
  6. 退市判定：交易所当前列表中消失、但不在终止上市名单中的代码 → `missing_from_list`，不是 `delisted`；简称带“退”且仍在当前列表中 → `delisting_period`；只有进入终止上市名单后才是 `delisted`。
  7. `quote_missing`：本人证书对账缺失的代码为 `true`，其余为 `false`；未设置证书的用户全部为 `null`；ETF、指数恒为 `null`。
  8. 管理端：`/admin/securities/reconciliation` 非管理员 → `404`；响应全文不含测试证书值长度 ≥ 4 的子串；`master.*` 告警每个键最多一条。
  9. 预览行（#35）：`previewed` 批次 discard 后 `import_rows` 中该批次为 0 行，批次头仍在且 `stats` 不变；`GET /rows` → `200`、`items=[]`；`errors.csv` 只有表头；对该批次 resolve → `409 INVALID_STATE_TRANSITION`；人为留下残留行后，每小时清理任务运行一次即清空。
  10. 刷新（#36）：首次刷新 → `200`、`changed=true`、`superseded_id=null`；结论变化后刷新 → `superseded_id` 为旧 id；无变化 → `changed=false` 且 `suggestion.id` 等于当前有效的那条；刷新后立即 `GET /suggestions?security_code=&status=active&limit=1` 与响应体的 `suggestion` 相同；刷新期间 `ingest` 没有收到拉取请求。
- **v0.2.9 验收**（#37–#40，T-F23 待定 9、T-F24 缺失项 1–3）：
  1. `POST /plan-drafts`（#37）：因 `T1_NOT_SELLABLE` 等任一原因处于 `blocked` 的信号 → `409 SIGNAL_NOT_EXECUTABLE`，`reason_ids` 含该原因；`STRATEGY_CONFLICT` 同样；`dismissed`/`expired` 信号 → `409 INVALID_STATE_TRANSITION`，`allowed=[]`；`open` 信号 → `201`，信号变为 `drafted`；他人或不存在的信号 id → `400`，`issue="not_found"`（不是 `404`）；同时有 `simulating` 模板信号和 `blocked` 信号 → `409 STRATEGY_VERSION_NOT_RUNNABLE`。
  2. 心跳字段（#38）：停 ingest 心跳 → `/admin/ingest/status.heartbeat="stale"` 且与 `/health/ready.ingest` 相同，leader 不为 null 时 `alerts` 有一条 `heartbeat`；写入 `ingest:paused` → `heartbeat="paused"`，不出 `heartbeat` 告警；响应中没有心跳时间字段。
  3. `master.*` 文案（#39）：5 个键的 `message` 与 §7.9 ⑥ 逐字一致，不含代码、数字或用户名；同时有 `licence.expired` 与 `master.vendor_unknown` 时，前者排在前面。
  4. `days_left` 为 null（#40）：未填写到期日的证书 `days_left=null`，`alerts` 中没有 `licence.expiring`；在 `licences[]` 中排在同状态有 `days_left` 的行之后。
- **T-A16 验收（T-B78）**：
  1. 每个 `StrategyConclusion.confidence` 可由 `components` 按 §5.2 公式重算出 `value` 与 `level`；`margin_rules[].rule_id` 都在该结论的 `rule_refs` 中。
  2. 引擎产出的建议 `engine_policy` 非空，`version_no`、`content_sha256` 与库中 `engine_policies` 一致。
  3. 日报与 `/today` 的 `important_count` 等于 `/reconciliation` 中未忽略且 `important=true` 的条数；有差异时不返回 503。
  4. 跨日 `change_from_previous`：`new`、`changed`（含 `change_fields`）、`unchanged`、`removed` 与无基准时的 `null` + gap 各至少一例。
  5. `simulating` 策略的建议在 `SuggestionSummary.actions[].lifecycle` 中可见。

#### G-DOC-RECON-DIFF-TYPES 受影响入口与逐入口验收

| 入口 | 契约与验收 |
|---|---|
| `GET /reconciliation` | 顶层 `diff_types`；`items` 仍含代码与金额。验收：`test_all_kinds_and_redacted_reconciliation_api`（`tests/backend/unit/test_gbe_recon_diff.py`）；另见 `test_no_visible_run`、`test_snapshot_without_ledger_stays_not_imported`、`test_matched_with_complete_or_incomplete_evidence`。相对当前 main【未验证】。 |
| `GET /today` | `reconciliation.diff_types` 为 live。验收：`test_rebuild_uses_first_completed_reconciliation`（`tests/backend/unit/test_gbe_recon_diff_pg.py`）核对 today 随新 run 变化、与详情冻结块分离。实现与测试目前只在本地 `be/G-BE-RECON-DIFF@ad106f5e`，相对当前 main【未验证】。 |
| `GET /daily-reports/{date}` | 存档投影；旧档缺字段 → `[]`，且 `status=diff`、`diff_count>0` 时该 `[]` 不得当成当时无差异。验收：`test_legacy_archive_defaults_without_live_read_or_write`、`test_rebuild_preserves_legacy_reconciliation`、`test_rebuild_uses_first_completed_reconciliation`。相对当前 main【未验证】。 |
| `GET /daily-reports` | 保留 `reconciliation_status`。逐项断言 `"reconciliation" in item`。存档 body 缺该键或其值为 JSON `null` 时，断言 `item["reconciliation"] is None`。存档有对账对象时，断言该值与同日详情的 `reconciliation` 相等，且 `"diff_types" in item["reconciliation"]`。覆盖 `status=not_imported` 的对象和旧档缺 `diff_types` 时投影为 `[]` 的情形。相对当前 main【未验证】。 |
| `GET /terminal` | 不返回 `diff_types`（实现未改）；主线是否已无该字段【未验证】（本工作树契约原亦未列）。 |

前端是否消费 `diff_types` 或列表新字段【未验证】；现网旧档抽样【未验证】。

#### T-M1206-CD-03 逐入口验收（RS-03）

**实现最终头 #865@8c26fc4d，同头 CI run 47983104495 `success`**。同头 JUnit 记录的隔离真 PG 专项通过数为 CD-03 主文件 290、extra 14、CD-02 108，三项均为 0 skip/xfail/error。下表为验收断言，使用同一组隔离 PG 虚构夹具核对各入口。签字使用含本契约的最终 SHA，专项须实际执行，所有预期参数均通过，0 skip/xfail/error。隔离 PG 不可用时记未执行；`40P01` 或锁超时计失败。

| 入口 | 同头验收断言 |
|---|---|
| 限制 POST/DELETE、限制列表，`risk.events:record/prepare`、`risk.worker:task` | 开关、本人范围、缺日历/证据、剧集去重和来源，有限/无限期与删除缩短、等号解除、重复 DELETE 及机器原因拒绝手动解除。 |
| 候选列表、详情及 dismiss，原因列表、详情、批量与手工解除 | 同一虚构候选覆盖截止等号、两种时区写法、锁等待跨截止、存储终态、他人/缺失、筛选早于分页、重复 dismiss、原因 ID 及历史。关联入口用 §7.6 时间矩阵逐项对拍。 |
| 草案生成、确认及丢弃，计划关闭、预算刷新和调度解除 | 多信号错误顺序、准确的原因 ID、原有效草案恢复、同载荷确认重放、恢复零计划、其他 active 原因和原草案失效时不恢复；同向计划仍开时不解除。 |
| 日批、盘中、`POST /suggestions/refresh`、直接归档，建议列表/详情/版本链 | 核对同批首版阻断、同指纹复用 ID/序号、风险关联、回滚及历史沿用；核对手工刷新使用冻结输入。重跑 CD-02 的 `test_archive_candidate_cooling[same-time]`、`[already-blocked]`、`test_archive_candidate_before_last_control[same-time]`、`test_archive_candidate_with_released_reason[released]`、`[drafted]`。 |
| 盘中 `task/recover`、`GET /signals`、候选事件及 SSE | 独立读连接核对零匹配空引用、存在匹配但无结论、锁后实例集合及并发恢复、历史重放边界、公共事件无内部 detail、SSE 存储态与 HTTP 当前投影。 |
| 归档、限制、候选/原因重查、草案及计划并发写入 | 统一锁序及死锁回归已在同头隔离真 PG 用例覆盖的入口核对。`test_release_first_locks_by_entry`、`test_draft_first_locks_by_entry`、`test_plan_worker_close_revise_first_locks` 核对首写前的锁键、锁强度与顺序，覆盖原因重查、草案快照账户及计划关闭、worker、修订。锁后范围变化与保存点重做见 `test_handoff_scope_expands_before_first_dml`、`test_scope_rollback_releases_rows_before_advisories`。并发用例 `test_archive_vs_schedule_inverse_candidate_order`、`test_restriction_record_delete_and_archive_serialize`、`test_draft_confirm_vs_cooling_release_serializes`、`test_plan_worker_serializes_first_locks` 以独立会话核对阻塞和事务完成后的结果，无 `40P01` 或锁超时。 |

未验证项（责任与取证口径）

- 未验证｜N 的研究出处和取值依据归策略研究员，当前取配置。
- 未验证｜看门狗超时、预锁批量取值及吞吐实测归后端。
- 未验证｜关联入口的到期口径见 §7.6，统一时钟的范围及逐入口对齐证据由架构与后端核定。
- 未验证｜前端另开单处理 `mocks/signalHandlers.ts` 仍按存储态 `cs.state` 判断、把已 `dismissed` 的重放挡成 409 的差距，并核对 `mocks/planHandlers.ts`、候选/草案页面与查询的消费行为。责任归前端。

### 9.1 T-A198 前端响应差异裁定与逐入口验收（L-042/043）

本裁定覆盖差异清单处理列含「待架构师」的全部记录：`TerminalQuote.amount/change_pct` 合为一项，共十项；相邻 `TodayResponse.account_id` 同步覆盖。非枚举字段不新增取值集合；所有 `T | null` 均为必填可空，不改成可省略。`TerminalRow` 在 §5.1 已按 T-F42c 可空，本次核对未发现其他 TerminalQuote 非空定义，维持原裁定；`price` 为非空 decimal 字符串、`t` 为非空 datetime 字符串，二者缺失时整个 quote 为 null。§8 SSE `quote` 为独立结构，不从 HTTP 外推可空性。

落实责任（L-046）：后端类型、生成/读取投影链与后端入口断言归正式后继单 DS-B-1115b（`tasks/DS-B-1115b.md`）；前端类型、展示、mock 与前端入口断言归 T-F48（`tasks/T-F48.md`）。下表分列已合实现与逐入口未验证范围；#215（T-F48）已落实下列前端可空类型及 `/today` 账户键类型/mock，逐入口验收仍须分别核证。

| 条目 | 唯一裁定与正文位置 | 实现责任与出处（章节、函数/测试名） |
|---|---|---|
| Q 成交额/涨跌幅 | §5.1：`amount/change_pct` 必填 `string(decimal) \| null`；金额单位元，涨跌幅为百分数；无枚举 | 后端已允许空，当前逐入口未验证，类型与读取投影核验归 DS-B-1115b（`aggregates.service.terminal`、`marketdata.quotes_read.read_quotes`）；前端 `TerminalQuote.amount/change_pct` 可空类型已由 #215（T-F48）合入，T-F47 原类型缺口已被承接；展示、排序、mock 与两入口断言的本轮验收仍未验证，后续核验归 T-F48 |
| M 最大亏损金额 | §7.7 同步 §7.11.4：必填 `string(decimal) \| null`，无止损且 RC1 关闭时为 null；无枚举 | 前端可空类型已由 #215（T-F48）合入；空态展示、mock 与逐入口断言的本轮验收仍未验证，后续核验归 T-F48；后端类型、`plans.generation.generate` 的可空计算、警示及逐入口断言核验归 DS-B-1115b，当前未验证 |
| P 最大亏损比例 | §7.7 同步 §7.11.4：必填 `string(decimal) \| null`；同 M，另总资产未知时为 null 并记 gap；无枚举 | 前端可空类型已由 #215（T-F48）合入；空态展示、mock 与逐入口断言的本轮验收仍未验证，后续核验归 T-F48；后端类型、`plans.generation.generate` 的计算、资产未知 gap 及逐入口断言核验归 DS-B-1115b，当前未验证 |
| S 行业占比 | §7.7：`sector_pct` 必填 `string(decimal) \| null`；行业数据未接入/不能计算时 null，真实零值为 `"0"`；无枚举 | 前端可空类型已由 #215（T-F48）合入；空态展示、mock 与逐入口断言的本轮验收仍未验证，后续核验归 T-F48；后端类型、`plans.generation.generate` 的缺失值、真实零值、快照 gaps 及逐入口断言核验归 DS-B-1115b，当前未验证 |
| B 券商名 | §7.2：响应 `broker_name` 必填 `string \| null`，无枚举；POST 请求仍为非空 string(1–32) | 当前前端同步与逐入口验收未验证；T-F48 负责类型、账户选择器空值展示、mock 与入口断言；DS-B-1115b 负责后端 `Account`、`account_out` 历史 null 类型/投影与 `create_account` 请求校验的入口断言核验，当前未验证 |
| C 候选快照 | §7.7A：版本 `snapshot_id` 必填 `string \| null`，历史无快照时 null，无枚举 | 当前前端同步与逐入口验收未验证；T-F48 负责类型、版本页空值展示、mock 与五入口断言；DS-B-1115b 负责后端类型、`candidates._version_out`、`_versions_out` 及新建版本冻结快照生成链的入口核验，当前未验证 |
| A 聚合账户 | §7.3：两响应顶层 `account_id` 必填 `string(uuid) \| null`；选中账户回显，无账户 null；无枚举 | `TodayResponse.account_id: Uuid \| null` 及 `/today` mock 的账户键已由 #215（T-F48）合入（`reports/T-F42c/today-mock-account_id.patch` 仅留作历史补丁出处）；两入口账户三态、展示与 mock 的本轮逐入口验收仍未验证，后续核验归 T-F48；后端保持 T-A12，类型、`aggregates.service.select_account`、`terminal`、`today` 及入口断言核验归 DS-B-1115b，当前未验证 |
| L 递增股数 | §1/§7.7：`qty_range.lot` 必填非空 `string(decimal)`，数值为正整数股数，非 number；无枚举，规则示例为 `"100"`、`"1"` | 后端字符串类型/生成链当前未落地、逐入口未验证；DS-B-1115b 修 `plans.models.QuantityRange`、`plans.generation.generate`、`plans.drafts.output` 并补入口断言，库内股数规则不变；T-F48 负责前端字符串类型、展示、计算转换、mock 与入口断言，当前未验证 |
| E 提醒严重度 | §3/§7.3/§7.7B：必填非空 string，唯一枚举 `info/attention/important`，不加 warning | 后端 attention 类型/生产链当前未落地、逐入口未验证；DS-B-1115b 修 `plans.models.Alert`、`plans.service.alert_body`、生产/投影链与 `plans.api` 筛选，补旧 warning → attention 的入口断言；T-F48 核验前端类型、展示、mock 与入口断言，当前未验证；Today 告警链由 T-B178（后端）承接，当前未实现/未验证 |
| I 对账差异 ID | §1/§7.9：必填非空 string，不要求 UUID 格式；整数主键转字符串，不是 number；无枚举 | 后端字符串 id 类型/序列化当前未落地、入口未验证；DS-B-1115b 修 `admin.get_master_reconciliation` 输出并补入口断言，库内整数排序/游标不变；T-F48 核验前端 string 类型、展示、mock 与入口断言，当前未验证 |

**`/today` 严重度验收的实现前提**：当前 `app.aggregates.models.EmptyBlock` 将 `items` 限为空元组、`more` 限为 false，`Today.alerts` 为该空集合类型；`app.aggregates.service.today` 构造 `empty` 并固定返回 `alerts=empty`。因此 Today 告警链**当前未实现/未验证**，由 T-B178（后端，`tasks/T-B178.md`）承接模型、告警来源及聚合输出；仅修 `plans.models.Alert` 无法验出 Today 的三种严重度。实现后须经 `GET /today` 注入至少三条非空合成告警（每种严重度至少一条），断言 `alerts.items` 数量与预置数量一致、ID 集合与预置 ID 精确相等，再断言实际响应 JSON 的每项 severity 为非空字符串，取值集合精确为 `info`、`attention`、`important` 且不含 `warning`；空集合不得算通过。DS-B-1115b 的严重度修复与 T-B178 的链路实现分别验收，T-F48 承接对应前端类型、展示、mock 与入口断言。

下表逐行对应一个 HTTP 入口，基础路径均为 `/api/v1`。验收采用同一组虚构夹具：有/无昨收及成交额、真实零值、无止损且 RC1 关闭/已有有效止损、已知/未知资产、未知行业、旧/新券商账户、旧空快照/新快照版本、无账户/显式账户/默认账户、三种合法严重度与旧 warning、整数主键含大于 JS 安全整数的 ID。不得以模型单测、一个端点或旧自检的结果替代其他入口；每个测试须调用相应路由并断言实际 JSON 类型与必填键，前端消费者另验收空值呈现。**以下测试名均为建议，待实现、未验证；本次文档静态验收不等于这些入口已通过。**

| 受影响端点 | 覆盖条目与逐入口断言 | 建议测试名（全部待实现） |
|---|---|---|
| `GET /terminal` | Q/A：保留有效 price/t，缺 amount/change_pct 仍有 quote，两键显式 null；零值仍为字符串零；账户三态回显；WatchTable/ChartPanel 显示「—」，不拼百分号、不按零排序 | `test_ta198_terminal_quote_account` |
| `GET /today` | Q/A/E：独立核对 focus 行行情两空值、字符串零与账户三态；TodayPage 空值显示「—」；先满足上文 T-B178 实现前提，用非空合成 alerts 断言预置数量与 ID 集合，实际 JSON 的 severity 为非空字符串，枚举集合精确为 info/attention/important、无 warning；空集合不得算通过 | `test_ta198_today_quote_account_severity` |
| `POST /plan-drafts` | M/P/S/L：无止损且 RC1 关闭两亏损键显式 null 并警示；仅资产未知时 pct=null、有 gap；已有止损仍计算；行业未知 null、零值保留；lot 为正整数股数字符串，min/max 仍为字符串；新快照 gaps 为数组 | `test_ta198_draft_create_fields` |
| `GET /plan-drafts` | M/P/S/L：列表每项独立断言创建场景的类型和空值；旧快照可缺 gaps；前端列表显示「—」 | `test_ta198_draft_list_fields` |
| `GET /plan-drafts/{id}` | M/P/S/L：详情独立断言创建场景的类型和空值；旧快照可缺 gaps；详情显示「—」并展示已有原因 | `test_ta198_draft_detail_fields` |
| `POST /plan-drafts/{id}/discard` | M/P/S/L：返回完整 PlanDraft、status=discarded，空字段与字符串 lot 不变；重复放弃同样返回；不重算存档 | `test_ta198_draft_discard_fields` |
| `POST /plan-drafts/{id}/confirm` | L：消费字符串 lot 后仍按股校验；分别覆盖科创板起买量/步长、主板递增单位和卖出零股；deviation_ack 不绕过；成功仍返回原 plan_id/plan_version_no | `test_ta198_draft_confirm_string_lot` |
| `GET /accounts` | B：旧账户 broker_name 键存在且为 null；新账户为字符串；两处账户选择器显示「—」 | `test_ta198_accounts_list_broker_name` |
| `POST /accounts` | B：合法请求响应 broker_name 为非空字符串；缺键/null/空串仍拒绝，不因 GET 可空而放宽输入 | `test_ta198_accounts_create_broker_name` |
| `POST /candidates` | C：嵌套 current_version.snapshot_id 为必填字符串或 null，新生成有快照时为真实字符串 ID | `test_ta198_candidate_create_snapshot` |
| `GET /candidates/{id}` | C：旧当前版本 snapshot_id 键存在且为 null；新版本返回原字符串，版本页显示「—」 | `test_ta198_candidate_detail_snapshot` |
| `GET /candidates/{id}/versions` | C：历史列表逐项验证 null/字符串，未用最新快照补历史 | `test_ta198_candidate_versions_snapshot` |
| `GET /candidates/{id}/versions/{version_no}` | C：独立版本读取保留原 null/字符串，不用空字符串或当前快照替代 | `test_ta198_candidate_version_detail_snapshot` |
| `POST /candidates/{id}/versions` | C：返回 current_version.snapshot_id 必填且类型正确，有快照则字符串，历史旧版本不变 | `test_ta198_candidate_version_create_snapshot` |
| `GET /alerts` | E：逐项非空合法严重度，旧 warning 按 attention 输出；三种合法值均可筛选，warning 筛选拒绝 | `test_ta198_alert_list_severity` |
| `GET /alerts/{id}` | E：独立核对详情三种合法值及旧 warning → attention | `test_ta198_alert_detail_severity` |
| `PATCH /alerts/{id}` | E：状态更新与幂等响应都保持合法非空严重度，旧 warning → attention | `test_ta198_alert_patch_severity` |
| `GET /meta/enums` | E：公共 severity 精确为 info、attention、important（原顺序），不含 warning；独立管理/导入枚举保持原值 | `test_ta198_meta_severity_unchanged` |
| `GET /admin/securities/reconciliation` | I：小/大整数 ID 原样输出字符串且不丢精度，跨页顺序/游标仍按库内整数；非管理员仍为 404 | `test_ta198_reconciliation_string_id` |

入口边界：`GET /candidates` 返回 Summary，不含版本 snapshot_id；`/today.pending_plan_drafts` 只含摘要，不含 M/P/S/L；`/plans` 返回计划而非 `plans.models.Alert`，没有本次严重度字段改动。§7.9 leader/heartbeat 已有明确契约，清单中仅标「交架构师确认」或「待补」的相邻记录不扩入本次裁定。
