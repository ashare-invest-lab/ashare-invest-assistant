# N0 同证同计费日权益证据来源方案

**结论。** P0-A 可以修正 N1 的分母与终值判断。仓内尚无一份证据能同时证明本人许可在本计费日享有沪深历史日线端点、可分配额度可信且已对清共享占用。分支的 `quota_evidence` 应继续缺证返回 `None`。确认有缺口、批准在指定范围内工作、供应商允许且有余额，是三个独立判断。

| 核对对象 | 版本与边界 |
| --- | --- |
| 主线 | `origin/main@5092b115`。下文 `app/` 和 `migrations/` 相对 `src/backend/`。已验证指源码、迁移或契约文字可复核。 |
| 被审分支 | `origin/cli/IMPL-P0-A@8b3c6d58`。下文“分支供证模块”指该头的 `app/ingest/daily_bars_gapfill_production.py`，主线没有这个生产接线。 |
| 修复依据 | 团队工作区 `reports/RESUME-1208-P0AC-REVIEW-arch.md`、`reports/P0A-REVIEW.report.md` 的阻断 4、5 和「N0 与授权版本」，接收单 `tasks/M1208-P0AC-FIX.md`。两项均为第 5 类口径失真。 |
| 方向裁定 | `origin/orch/tmux-direction@4f20e45c` 的 `docs/tmux/DIRECTION.md` 权益证据裁定（12-08 09:50 MST）要求缺证关闭。10:48 MST 的快照裁定另有来源和覆盖前置条件。 |
| 交付范围 | 本文只定契约及后端验收。依据 `docs/threat-model.md` 和 `docs/plans/auto-backfill.md`「授权与额度如何跨日生效」，生产首启仍取决于明确覆盖该操作的执行卡。 |

## 一、同证、同计费日与三个时点

| 用语 | 可落到的键或时钟 | 判定 |
| --- | --- | --- |
| 本人 | `app.users.id`、`app.user_data_licence_status.user_id`、`DailyGap.owner` | 从授权限定的本人出发，审核、未删除、许可有效性分别核验。 |
| 同证 | `app.user_data_licence_status.id`（底表 `app.user_data_licences.id`，UUID），对应 `DailyGap.licence`、`DailyBarsGrant.licence_id` | 同一许可行、同一用户、供应商为 mairui，与目标行及出箱的 `source_licence_id` 精确相等。 |
| 证书更换 | `app/licences/service.py:set_licence`、`ops.data_licence_events.event` | 同一现存证书可原地保留 ID；换证软删旧行并产生新 ID。删除重建也不能据用户相同接续权利。 |
| 指纹与摘要 | `app.user_data_licences.licence_hmac` 用于内部去重；`app.daily_bars_outbox.receipt_digest` 绑定授权文件 | N0 只取状态视图 ID。指纹、收据摘要和证书行 ID 各有用途，不能相互替代。 |
| 历史端点 | `app/ingest/daily_bars.py:history_path`，沪深不复权 `/hsstock/history/{code}/d/n/` | 权益覆盖这个操作及计量规则；分钟历史、快照、复权或其他证书的成功记录均不足。 |
| 目标交易日 | `market.daily_bars.trade_date`、`market.trading_calendar.date/is_open`、`DailyGap.day` | 确定证券资格和该行的 15:00、17:10。补历史时可早于本次登记或实发日。 |
| 查询时点 | 带时区的 `as_of`，参照 `daily_bars_gaps.scan(now)` 和 `daily_finality.final_at(day)` | 表示这一问能看见哪些资料。用查询时实际可见的原行或重收；回放不得借用后来事实。 |
| 本地计费日键 | `app/ingest/daily_bars_gapfill.py:budget/booked_today`；`app/ingest/daily_bars_plan.py:BEIJING` | 用本次检查时刻转 `Asia/Shanghai` 取日期，区间是北京当日 00:00（含）到次日 00:00（不含）。 |
| 上游计费边界 | `docs/plans/auto-backfill.md`「风险与未决」及 N0 验收；`licences/service.py:call_counts` 只实现本地午夜口径 | 供应商对该证该端点的实际重置时刻、时区及跨日扣费归属**未验证 U01**。核准规则与本地日键无法对应时停在缺证。 |

**跨日例。** 以下均为虚构时点，假设 12 月 3 日是获批目标开市日。12 月 7 日 15:59:59 UTC 是北京 7 日 23:59:59，8 日 00:00:00 北京已属下一本地计费日，两次检查指向的 `trade_date` 仍是 3 日。
`budget` 必须拒绝前一日的 `QuotaEvidence.day`；`booked_today` 的本地计数随日键变化。§9.3 规定跨北京零点待续批过期，不能承接为次日新发。
例中时刻仅测试归账边界，均不在个人补采启动窗。已进入发送边界而未结的原尝试保留原计费日和占额，次日查不到昨日出箱不能据此释放或重放。

## 二、仓内证据逐项核对

下表“能证明”以可信来源、正确归属和可见时点为前提。V 编号是文末统计单位，每行一个来源判断；“已验证”不代表已取得某张生产证书的权益。

| 来源 | 文件／表.列／函数 | 能证明什么 | 不能证明什么 | 状态 |
| --- | --- | --- | --- | --- |
| V01 许可状态 | `app/db/tables/licences.py`、迁移 `0007_t_b45_data_licences`；`app.user_data_licence_status.id,user_id,provider,status,expires_on,paused_until`；`daily_snapshot.active_licence_id` | 当前本人绑定、暂停或到期约束；另查用户 hold | 当日历史端点权利、余额或完整历史绑定区间 | 已验证 |
| V02 换证审计 | `app/licences/service.py:set_licence/record_event`；`ops.data_licence_events.licence_id,user_id,event,at,from_status,to_status`；迁移 0007、0010、0012 | 有关联记录时可定位设证、换证、状态变化；hold 与冷却另有记录 | 全部历史时刻均有连续授权、同人异证可互证、剩余额度 | 已验证 |
| V03 档位与本地管理值 | 状态视图 `tier,has_quant_pro,per_minute_limit_override`；`app/licences/service.py:per_minute_limit/daily_limit` | 本地限速设置；管理口仅对特定过期档位有配置日限，其余可空 | 有效证书的供应商日额；空值也不能解释为无限 | 已验证 |
| V04 站内订阅权益 | `app/entitlements.py:entitlement_value`；`app.entitlement_overrides.value`、`app.plan_entitlements.value` | 用户在应用订阅或覆盖规则下的功能权利 | 按麦蕊许可、端点、计费日授权 | 已验证 |
| V05 旧日线收据 | `app/ingest/daily_bars.py:read_daily_bars_grant/_parse_daily_bars_grant`；`DailyBarsGrant.user_id,licence_id,receipt_id,start,end,digest` | 专用 kind、本人与许可、授权时间区间和原收据身份；文件有所有者与权限检查 | 历史端点商业权益、共享占用或自动补采首启委托 | 已验证 |
| V06 用途专属回执 | `app/ingest/rate_grant.py:read_rate_grant` 验 `kind,endpoint,quota_basis,quota_reference,max_calls_per_licence_day`；`personal_minute_close.py:_grant/_spent` | 指定用途在有效期内的 rate_only 依据、调用 cap 和对应消费 | 将分钟回执复用于日线；由分钟速率推出无日额 | 已验证 |
| V07 历史接续单 | `app/ingest/daily_history_continuation.py:_read_order/advance`；`HistoryOrder.owner,receipt,start,end,codes,batch_calls,max_calls` | 该订单的范围、原收据和单批／累计授权 | 新许可的权益、其他任务的占用及自动首启 | 已验证 |
| V08 出箱与运行账 | 迁移 `0035_c2_daily_bars_outbox`；`app.daily_bars_outbox.pipeline_run_id,user_id,source_licence_id,receipt_id,receipt_digest,status,attempted_at,finished_at` 接 `app.pipeline_runs.stats` | 在原意图内对齐 plan 页、reserved、settled、终态；可追旧单 | 一行出箱等于一次实发；一批 finished_at 等于逐码重收时刻 | 已验证 |
| V09 自动登记数 | `app/ingest/daily_bars_gapfill.py:booked_today` 按出箱 `created_at,source_licence_id` 与 `stats.auto_gapfill` 计行 | 北京当日同证自动出箱登记数量，包括尚未实发项 | 例行、手工、其他数据集、账外消费、完整预约或供应商余额 | 已验证 |
| V10 调用日志 | `ops.ingest_request_log.licence_id,requested_at,endpoint_key,requester,status,http_status,finished_at`；迁移 0001、0007；`licences/service.py:call_counts` | 已留痕请求的用途、时点与状态；管理计数取北京午夜以来 done/failed | 未记录用量、未决预约、每请求计费权重；失败状态本身不能定扣费 | 已验证 |
| V11 共享出口账 | 迁移 `0049_mairui_egress_limits`；`ops.mairui_egress_limits.scope,http_attempts,quota_units,last_quota_units,token,wire_charged,finished_at,paused_until`；`egress_limiter.reserve/mark_wire/settle` | 按共享域／许可等计节奏，wire 前记尝试和单位；可证发送前被拒可冲回 | 累计数没有逐页计费日及权益版本；不同 scope 会重计同次尝试，不能相加为余额 | 已验证 |
| V12 冻结范围与 SE1 | `app/marketdata/daily_bars_recovery.py:prior_attempts`、`app/ingest/daily_bars_gapfill.py:OriginalRequests`、`app/cli/daily_bars_se1.py:_reserve/Receipt.save` | 原分配、独立预约标记、对应页的脱敏元数据能帮助排重 | 默认目录为空不能证明无分配；只凭 code、trade_date 不能证明本人、许可或未发 | 已验证 |
| V13 行情与回包 | `market.daily_bars.source,source_licence_id,fetched_at`；`app/ingest/daily_bars_empty.py:confirmed_empty` 核原例行结算与后来同证观察 | 库存归属或特定例行空回包的逐格对照 | 供应商今日仍允许访问、剩余额度；单次收盘观察也不能交付正式日线 | 已验证 |
| V14 批限制 | `app/ingest/daily_bars.py:daily_bars_batch_budget`、`app/marketdata/daily_bars_outbox.py:batch_budget`；日线来源 §9.3、C2 后继契约 (c) | 服务端批型和硬上限；跨日批次须复核 | “每日不封顶”的批次续接策略不证明该证商业规则为 rate_only | 已验证 |
| V15 N0 消费形状 | `app/ingest/daily_bars_gapfill.py:QuotaEvidence/budget`，分支供证模块 `quota_evidence` | 消费者检查 day、licence、reference、daily_history_allowed、rule 和 remaining；分支供证返回 None | 非空引用不是来源验证；结构没有完整授权版本、余额截至时点和共享预约覆盖水位 | 已验证 |
| V16 编排与审计材料 | 指定编排分支的 `docs/tmux/DIRECTION.md`、`docs/handover/MAIRUI-USAGE-AUDIT-1208.md` 三至五节；同目录其余关键词命中文件 | 日线历史与全市场盘后观察的用途、旧脚本和出口账覆盖风险；编排要求 N0 等待可信来源 | 审计文档、其他交接中的“同证”或“权益”字样不能为某证某日签发供应商证明 | 已验证 |
| 供应商核定的本地依据 | `docs/plans/auto-backfill.md` 要求留来源引用；目标落点见第三节 | 若能绑定本人许可、端点、计费规则与生效时间，可作为权利根证据 | 当前没有可验证的生产引用、具体费率或取证接口 | 未验证 U02 |
| 当前余额或期初额度与全量流水 | 同一方案 N0 条款及 `egress_limiter.mark_wire` | 若能核到快照水位、已含占用与其后变动，可证明可分配量 | 当前不能证明账外使用已覆盖、余额尚新鲜 | 未验证 U03、U04 |

`docs/plan.md` §2.1A、§2.1B 规定每人自用证书、唯一 ingest 出口。`docs/contracts/multi-source-ingest.md` §3.1 保留不同来源和单位。两项要求都限制如何取数，均不给本证签发 N0。
编排分支 `docs/handover/team/reports/T-B03e.md` 的同证判断涉及换证冷却；`T-B05-recheck.md` 涉及因子包权益。这些材料没有目标历史端点与计费日的权利记录。
权利的正向来源应是已获准保存在本地、经维护核定的供应商规则及必要的余额／使用证明。文件格式、供应商查询方式和收费均未取得出处（U02）；禁止用试请求、成功状态或猜定的价格补证。

## 三、最小新增记录与读取契约（待实现）

**落点。** 以下为拟议逻辑表和列，均标为**待实现**，不表示主线已有迁移、接口或作业。建议在受控运维域新增一张权益版本表；自动委托及逐尝试预约依赖自动补采方案的相应记账能力。可以复用已有业务键，但须能持久还原三者的关联。
`QuotaEvidence` 仅作为旧消费者的投影。维护写者核定出处后登记；调度只读权利，出口只写预约与结算；管理 API 仅读脱敏投影。读者不得签发、续期或改写权利。

| 拟表／列（待实现） | 语义与必验条件 |
| --- | --- |
| 拟 `ops.daily_history_entitlement_versions` 的 `version_id,user_id,licence_id,endpoint` | 不可变版本，以本人、许可行 ID 与确切历史端点限定权利；版本不得跨人或跨许可复用。 |
| `billing_day,billing_start,billing_end` | 保存日键和有时区的半开实时时段，两端及所属时区规则有出处；读者核对北京日键和当前时刻同时匹配。无法对齐即未知。 |
| `rule,daily_history_allowed,unit,reference` | rule 沿用 daily_remaining／rate_only。记供应商计量单位、端点明确获准与可回查的非敏感规则引用；无日额也必须有明确书面依据。 |
| `balance_at,balance_units,usage_watermark` | 有日额时保存已核期初或某时点余额、计量单位和已含消费／预约的边界；能逐笔证明哪些已经扣过。无日额时不造余额。 |
| `observed_at,valid_from,valid_until,recorded_at` | 记录获证、有效区间及入账时点；要求来源在检查时已可见，且当前时刻在有效区间。过期、未来或无获批鲜度规则无效。 |
| `evidence_ref,evidence_digest,supersedes` | 引用已核定本地材料及其摘要，变更另记版本并关联前版；留维护审计，撤销另存事件与生效时刻，须能按时点还原。 |
| 拟授权记录与意图关联 | 受控授权版本保存执行卡引用、身份、许可、端点、名单规则、获批日期／滚动规则、窗口、日／全期及批限、起止与撤销。自动意图固化授权版本及摘要、权益版本与日键；旧出箱只有 receipt_id/digest。 |
| 拟预约记录与原尝试关联 | 以业务格、原页和稳定尝试标识关联 owner、许可、权益版本、日键、单位数、意图 ID、预约／wire／结算时点和结果；对同一尝试唯一。可证未发、已发、发送不明分别保留。 |

物理表名、拟议列名、维护入口及授权分工均是本节设计，部署状态未验证（U05）。版本行和预约账只保存非敏感身份及引用，不保存凭据或原始响应。

**写者与鲜度。** 运维按既有执行卡经受控维护入口写依据，自动读者只在核定来源仍覆盖当日时生成或取用该日证明。若跨日只剩上一日版本，停止。稳定授权可以跨日，每日余额仍须当日独立验证。
对 `valid_until` 取供应商有效期、核定鲜度截止和计费区间终点的最早值；自动委托另核到期和撤销。具体 TTL、刷新周期、维护入口名与生产角色授权均**未验证 U04、U05**。
同一许可、端点、计费时刻必须能唯一选出当前版本；证据来源修订、撤权或读到两个相斥版本时，使旧意图停在待核。不得通过自动改写其原版本恢复发送。

### 受控读者怎样给出一个可用版本

1. 从自动意图的委托版本定位执行卡，核准 owner、许可 ID、操作、当前日键和授权期；首次登记在同一事务固化这些键。
2. 按这些键选出一条生效权益版本，核维护审计、引用、摘要和材料适用范围。摘要只校验材料一致性，任意文件的摘要不能证实来源可信。
3. 将来源已观察的时间、覆盖区间与本轮时钟对齐；权限、余额和水位来自不同版本且无已核对应关系时，不拼成一份证明。
4. 读者向 `quota_evidence` 提供 V15 的字段，另向自动意图绑定版本和余额覆盖信息。任一步无法证实即无证明；旧接口仅返回 remaining 时不能丢掉这些绑定信息。
5. 授权版本可以覆盖多个北京日，权益版本只对其已核计费区间生效。旧版本留在旧意图上供稽核，改证／改端点必须重新核定。

### 有日额与仅限速两条路径

| 核算步骤 | 读者应取得的证据与动作（待实现） |
| --- | --- |
| 统一单位 | `daily_bars_gapfill.budget` 接入实际权利计量单位，区分 HTTP 尝试、供应商单位及用户批准调用数。没有权重出处不折算。 |
| 有日上限 | 从可审计的期初额度或余额快照出发，只扣该水位尚未包含的已耗量、未决及在途预约；纳入例行、手工、SE1、其他数据集和同证账外消费。 |
| 无日上限 | 只有当前证、当前端点、当前计费日的明确规则才可给 rate_only，remaining 为空；仍核用户批准的日／全期限、批 cap、共享节奏及未决占用。 |
| 归并预约 | 以稳定尝试标识对账。已进入期初／余额的占用、`booked_today` 已含的自动页和出口的多 scope 记录只计一次。不能把登记数直接从净余额再扣一次。 |
| 认领 | 发现候选后释放扫描快照；在共享出口租约内用事务复核单格、授权与权益版本，比较权益可分配量、用户剩余与批余额，原子建立预约及意图关联。 |
| 临发 | 等槽后、进入 transport 前复读同一授权和权益版本、受控时钟、绑定、暂停与余量；本人未换证且预约仍归本尝试才可实发。任何版本变化停该页。 |
| 结算 | 已发计一次，发送不明保留占额及原范围；只有可证从未进入发送才能释放。重启、换批、跨日、换证均不重置未决账。 |
| 只读结果 | 余额不足以覆盖一个完整请求且来源可信才可按配额不足处理；读失败或扣账差异报 quota_unverified。批 cap 或速率触顶各按本来的限制处理。 |

`app/ingest/egress.py:single_egress/mairui_get` 及 `egress_limiter.reserve/mark_wire/settle` 是现有串行出口和节奏账，不能提供上述逐尝试全用途商业对账。
若其他使用者可绕过该预约账消耗同证余额，且权威证据不能覆盖检查到实发的窗口，则无法证明可分配量（U03）。单次读取“新鲜余额”不足以抵销并发占用。
自动委托须由登记层至 `daily_bars_consumer.process` 的 wire 校验显式贯穿。人工任务继续核原收据；对自动意图，`grant_reader` 缺失不能回落到 `read_daily_bars_grant`。

## 四、N1 候选分母按本人、名单时点和目标日冻结

A 段的“当前名单”取获批扫描快照时本人正持仓与有效自选的并集。每个获批目标日独立核市场资格、许可归属与日历。另留目标日历史成员证据，供复核当时是否已持有或已加入自选。
这两个集合必须分开：把目标日持有、冻结前已清仓且未自选的头寸并入当前范围会多算，用目标日持仓替代当前名单会漏掉后来买入者。依据为 `docs/api-contract.md` §7.9、`docs/plans/auto-backfill.md`「冻结分母」与阻断 4。

| 来源 | 现状（已验证） | 目标规则（待实现） |
| --- | --- | --- |
| V17 分支供证模块 `_open_days/_owners/scan_n1` | 倒取最近五个 is_open，仅查当前 approved、未删除且已创建的用户，用扫描时有效许可，再按日取 daily_universe。 | 显式接收获批本人、授权版本和日期集合。逐日解释纳入、排除或待核；空集合须有已核的空范围依据。 |
| V18 `app/marketdata/daily_bars.py:daily_universe/listed_sh_sz_codes` | 前者混用传入日期的账户查询、当前未移除自选和当前 listed。后者用状态历史区间但可回落当前状态，也容许未知上市日。 | 从未按当前上市状态裁剪的本人名单起步。对每个目标日分别审资格，禁止直接把任一函数的返回值当最终分母。 |
| V19 `app/marketdata/daily_bars_gaps.py:_owners/_membership/_eligible/_scan_day` | 区分 current、historical 与 market；核用户／许可时点、上市退市边界与市场；可见报告快照保存 instruments/omitted。历史许可与历史成员完整性已有未核说明。 | 复用逐项判据、保留不确定项。其 current 名单仍经 owner_target；复用时去掉提前的当前 listed 裁剪。 |
| V20 `app/ingest/daily_bars_plan.py:window_days`、`daily_bars_gaps.scan` | 前者验证区间所有自然日有日历行；后者汇总已知开市日和缺段，断段时不连缺口区间。 | 应先核获批区间首尾及中间自然日，再取明确获批且开市者；CLI 默认天数与扫描性能上限都不授予日期。 |
| V21 `app/api/v1/portfolio.py:_account`、`app/aggregates/service.py:select_account`、`app.watchlist_items.added_at,removed_at` | _account 含当下 holdings 分支；传入历史日期本身不能重建当日持仓。自选保留加入／移除时间。 | 为当前名单固定一个可见时点，为目标日历史名单另取当时证据；后补快照、后来买卖及自选变更不得回写历史。 |
| V22 `market.securities.type,exchange,list_date,delist_date,listing_status`；`market.security_listing_status_history.valid_from,valid_until,listing_status`，迁移 0019 | 历史在册区间左闭右开，目标日上市／退市列与现时状态可分开。 | 只接受获批目标日有据的沪深股票；代码市场后缀与主数据一致。缺上市／退市边界时查可定位的历史证据，相斥或仍不明标待核。 |

**冻结时点与成员证据。**

- 当前持仓从 `select_account` 选本人账户，按冻结时点 `as_of` 查可见持仓；当前自选用 `added_at <= as_of < removed_at`（右端空表示仍有效），持仓与自选重合只计一次。
- 对目标日历史成员，取授权／报告约定的目标日截点与 `as_of` 的较早者；`daily_bars_gaps._membership` 可读 `app.data_snapshots.user_id,purpose,created_at,items` 的本人同日报告及当时自选区间。全日曾自选与截点仍自选须分别判断。
- 持仓只取当时已可见、归属本人且日期吻合的快照或可重建的持仓变动。快照缺失、items 形状异常、仅有后来更新的 holdings 时，历史成员待核（U06），不能记作当日空仓。
- 按 A 段当前名单追补获批历史日，后来买入／新加自选可成为当前候选，只要目标日已上市且许可与日期获批；不能标成目标日当时已持有／已自选。若执行卡另限“目标日已持有／已自选”，再与该日有证成员相交，不能默许扩权。
- 日期逐格核 `users.created_at,reviewed_at,status,deleted_at`；状态视图核 `created_at,status_changed_at,deleted_at`，结合 V02、hold 和授权有效范围证实绑定时点。当前 active 不足以补证目标日身份；仅凭最近状态变化也不能断定更早从未有效。
- 对已知错属或确定在建户／获准之前且不在批准范围内的格，记范围排除。对历史审核时点为空、许可曾换且授权追溯范围不明、暂停轨迹不全的格保留待核（U06）。实发仍核当前有效证；旧证行可能占原业务格。

实际接线还要替换 `enqueue_gaps` 中第二次 `cell.code in daily_universe(conn, cell.owner, cell.day)` 的筛选，否则扫描修正的历史在册格仍会在登记层被当前 listed 拦截。消费者的 `needed` 也要读取同一份获批范围。
`daily_bars_gaps._scan_day` 对历史展示和回放分别计算 cutoff、replay_at。复用时把查询终值的 as_of 与历史名单截点明确传递；历史日的有效重收可能在下一交易日才到达。

### 候选生成规则（伪代码）

以下输入名仅表示数据含义。分支 `scan_n1(conn, now)` 尚未接收获批范围或输出完整状态。

```text
读取一份只读一致性快照，固定查询时点、授权版本、本人、名单时点和获批日期集合。
若授权范围缺失或无法展开获批滚动规则，记录受影响范围待核，停止该范围扫描。
检查获批日期范围首尾和内部每个自然日的日历行，包括休市日。
    明确休市则注明排除；缺行或矛盾则标断历受影响段待核，不跨断段连接日期。
取冻结时点本人的正持仓 ∪ 有效自选，留存名单依据并去重。
对每个明确获批开市日，对冻结名单中的每个代码：
    校验本人审核、日期授权、许可时点、证券类型和市场、上市与退市日期。
    日期满足 上市日 ≤ 目标日 < 退市日；无退市日需有目标日在册依据。
    若卡另限目标日成员，按当日截点核当时持仓 ∪ 自选，不引入历史独有代码。
    证实不合格则记排除；资格不明则留待核。其余冻结为本人、证、代码、目标日。
    调用同证正式日线逐格投影，分开计已齐、停牌、真缺、不可读、早到、待核。
返回分母、排除依据、各类计数、日历和证据覆盖情况；在出口租约外结束快照。
```

报告须能用同一冻结名单重算：已核合格格按状态分桶，资格未知的候选单列；若连名单或日历都缺段，则给受影响范围，分母标未知，不假定缺段内有零格。
入队和 wire 前只定点重验该格；授权收窄或名单已移除使其失去资格，但仍在原批留下原因。日期集合、名单时点及摘要不因重启重新扩展。

## 五、“已齐”按正式沪深读口与同证终值逐格判断

| 出处 | 已验证的主线或分支行为 | 对判缺的约束 |
| --- | --- | --- |
| V23 `app/marketdata/owned_daily_read.py:OwnedDailyBarsReader.read`、API §7.3 | 沪深非停牌日线缺 open/high/low/close/volume/amount 任一列会给逐日 gap；原行受本人许可和查询时刻限制，is_final 单独计算。 | 沪深价格齐而量或额为空仍是正式读口缺口；pre_close 可空。给出可读性和自动派发资格两个结论。 |
| V24 `app/marketdata/daily_finality.py:final_at/final_daily_bar_clause`、`app/marketdata/daily_bars_recovery.py:bar_status` | 前者按目标日北京 17:10；后者从 15:00 起验同证与可见性，非停牌分支只核四价。 | 分支供证模块用 bar_status 加原行时间会跳过缺量／缺额行，且把 15:00 前行也归进早到。 |
| V25 `app/marketdata/daily_bars_recovery.py:_verified_suspension`、`daily_bars_gaps._assess` | 前者核前序同证有效成交、同日完成意图、预约结算页及冲突等；后者识别停牌与同证分钟正成交的矛盾，现计在分钟侧。 | 扫描须把矛盾保留为待核；已证停牌单列，无有效 K，不能计作已齐价格或真缺。 |
| V26 日线来源契约 §11.2–§11.5、`app/marketdata/daily_finality.py`、分支 `_daily_evidence` | 契约定义逐次实收的终值证据和共用读法；这两个代码头均无该股票终值共用投影。分支取同键所有来源行，随后只看原行。 | 按下表先判合格原行，须借重收才能结案的格留待核。表名见契约，建议函数名未落地（U07）。 |
| V27 `app/ingest/daily_market_close.py:coverage` 与 `daily_bars_gapfill.GapfillInputs.classify/outstanding` | 前者对沪深价格同时核六列与终值；后者按观察分类，并检查同键库存、已尝试和在途范围。 | 可复用列要求、审查占用；市场汇总、任意同键库存和 N1 的混合 missing 计数不能直接驱动派发。 |

### 时间与可读性判定表

同一格先限定 `code,trade_date,adj_type=none,source=mairui,source_licence_id`、本人有效绑定和可见性，再检查停牌／成交矛盾、正式字段及以下时间条件。下表“发送”均指自动补采。

| 可见证据 | 冻结格内的判定 | 后续动作 |
| --- | --- | --- |
| 查询早于目标日 15:00 | 尚未收盘 | 不结案，不发。 |
| 原行 fetched_at 早于目标日 15:00 | 盘中行，不具收盘候选资格 | 即使查询已过 17:10 也保留同键不可读；不归入 early_not_final。另有合格同证重收时按下节读取。 |
| 15:00 ≤ 原行 fetched_at < 17:10，且在查询时可见 | 满足其余收盘候选条件且无可见重收，记早到待验证 | 边界含 15:00；早到格单列，不自动重发。字段残缺或冲突也保留原因。 |
| 查询时刻 < 17:10 且查无行 | 终值时点未到 | 待核，不报终值真缺。 |
| 17:10 ≤ 原行 fetched_at ≤ as_of | 同证、非停牌、六列完整且无相斥证据，才为终值已齐 | 等于 17:10 或等于 as_of 可见；同格只计一次。 |
| 原行或重收 fetched_at > as_of | 该版本对本次查询不可见 | 按此前可见版本／缺口回答，不提前采用；历史查询结果不能直接登记，实际认领前重读当前锁内状态。 |
| 沪深量缺／额缺／任一价格缺；停牌标志未知 | 已有同键但正式行不可读；量或额缺失须在正式读口看到 gap | 保留具体缺项，不结案、不等同于可发送的“物理无行”。 |
| 同键只见他证、无归属或公用 TDX 行 | 本人正式覆盖未证，记录同键不可读／归属待核 | 不互证、不跨证取值；另核是否被原任务占用。 |
| 证明为停牌且无矛盾 | 单列已证停牌，交易日仍在原分母 | 保留停牌说明，不生成 K、不派发；单凭零量、空回包或当前停牌标签不足。 |
| 停牌证据不足或与可见同证成交冲突 | 停牌待核／证据冲突；分别留双方证据身份与时点 | 不提升为价格已齐、确认停牌或真缺，不用异证分钟数据补判。 |
| 查询已到 17:10，同证覆盖查询成功且能证实正式格无行 | 在已证资格内记真缺 | 仍须通过 N0、委托、原页占用、窗口及各闩，才能排期。扫描与读取均不触发外呼。 |
| 仅有市场观察或未来可识别的兜底来源 | 本人正式历史日线仍缺；若只能识别同键异常且不能安全替换，保留待核 | 编排分支 DIRECTION 10:48 要求已识别兜底行继续判正式缺口。配套来源、替换和逐格认领须先验收，禁止把快照当终值。 |

### §11.4 重收的优先级与冲突

1. 同证原行已是终值且查询时可见时用原行的值和实际 `fetched_at`。若此后出现异值，按 §11.3 留原终值与冲突供复核，不能自动覆盖或消除冲突标记。
2. 原行早到时，按日线来源 §11.2 所定 `market.daily_bar_final_evidence` 核业务键、相同 source 和许可，核 `base_fetched_at,content_fingerprint,relation,fetched_at` 与原行关系。还要满足该次逐页实收 ≥ 目标日 17:10 且 ≤ 查询时点。
3. `confirms` 为同值确认，`revises` 为有据修订；两者均读证据自身的完整值。有效的首份同证异值修订按契约生效，重复矛盾的证据另记冲突。同一归属下多份相斥且不能辨认首份的，不任取最近一份。
4. 两种关系均以 `final_fetched_at` 判终值可见，`first_seen_at` 保留原行时间。重收之前仍早到／不可读；之后按证据状态判断。不得回写原行时间，不得用 `app.pipeline_runs.finished_at` 推造单码实收时刻。
5. `upsert_daily_bars` 的唯一写入口、只追加重收证据和共用投影属于 §11 的依赖。缺读口、查证失败、重收错属或无原行对应关系，保持已知原行状态及待核原因。不同证书的相同数值也不能互证。
6. `daily_finality.final_daily_bar_clause` 目前只判原行下界；调用者另施 `as_of` 上界和正式字段判断。普通日线无 `recorded_at`、无可回放的通用修订序列，无法还原旧版时按 §11.4 回落或记缺，不把实际提交时间写成已知。

例如同一格的完整同证原行 16:00 到达，重收 17:12 实收：在 17:11 查询仍为早到；在 17:12 查询，凭可验证的 confirms 或 revises 才读终值。若 17:12 的证据属于另一证，两次查询均不能借用它。
判重收和准许重发须分别留证。§11.4 能令原行读为终值，未获证的早到行却不能据此自动触发新的重收请求。

## 六、证据缺失与固定原因

| 触发状态 | 内部处理与可见结果 | 禁止推进的位置 |
| --- | --- | --- |
| 权益缺失、过期、余额失鲜、许可／端点／计费日／版本不合、共享账无法核对、权益读失败 | `quota_unverified`，保留已评估的缺口与待核范围 | `quota_evidence/budget` 无可用证明，不登记；已有意图在 wire 前停。 |
| 扫描异常、查询时钟无时区、结果形状错误、无法形成一致性快照 | `scan_failed`，保留扫描失败或受影响范围；已知的其他独立事实仍可展示 | `scan_n1` 不用空列表吞错；`enqueue_gaps` 不把全零 ScheduleResult 当作成功完成。 |
| 断历、目标日归属／在册不明、正式终值投影缺失、停牌冲突 | 内部“未知覆盖”记作 `unknown_coverage`（方案用语）；§7.9 对外固定键 `daily_bars.gapfill.pending`、原因 `coverage_unverified` | 保留待核格或范围，不登记、不实发，不新增对外枚举。 |
| 管理端已授权投影读失败或状态快照失鲜 | §7.9 的 `projection_read_failed`／`snapshot_unverified`，保留已知告警和可信时点 | `get_ingest_status` 只读脱敏结果；不能代替写侧授予权限。 |
| 在途或不能排除已发送，包括旧分配归属缺证 | 冻结该业务格及其占额；有发送不明证据记 `send_uncertain`，仅覆盖未知时仍作待核 | `requested_codes/outstanding/_resume` 不得按空集合放行。 |
| 可信当日权利和全量账共同证明可分配日额已尽，且尚有待处理项 | `quota_exhausted`；与余额未知、批 cap、限速、硬停分别计 | `enqueue_gaps/process` 不再认领当日额度。 |
| 已停采、人工暂停、执行卡撤销 | 沿原闩与授权理由留痕，§7.9 已核的 `hard_halt`／`operator_pause` 继续显示 | 登记、认领、等槽后临发均复核；HALT 永不自动清除。 |

观测数至少分开保留冻结分母是否完整、已确认真缺、已齐价格、已证停牌、早到、不可读／待核、已预约、已尝试和已补入。找不到分母时输出未知状态；部分已核时保留已核计数和未知范围。
`daily_bars_gaps.scan` 已分库存、终端可读、查询时点与 dry-run 请求计数，`daily_bars_gapfill.ScheduleResult` 只有 enqueued、early_not_final、quota_unknown。后者无法单独证明“零缺口”。
仅在获批分母完整、所有格都有终态、同证正式复扫通过且无待核／未决时，才能报告本范围补齐。A2 展示依 `docs/api-contract.md` §7.9 单独验收，不公开身份、代码明细、商业额度、原始引用或摘要。

## 七、逐入口验收（后端待执行）

下表对应正常调用路径，修复后的端到端行为未验证（U09）。每项均检查观察结果、出箱增量、尝试／预约及假 transport 次数，分别断言；零发送只证明该场景关闭，不能作为生产自动补齐通过的证据。

| 入口 | 应从该入口验证的结果 |
| --- | --- |
| `app/workers/ingest.py:main/write_heartbeat.run_daily_bars` | 关闭开关不加载可选供证模块；只有允许历史的维护轮才取快照，快速轮零扫描。注入扫描失败，原心跳和例行仍可运行。 |
| 分支供证模块 `build_gapfill_inputs/startup_self_check` | 仅显式开启且来源为 mairui 才装配；装配失败只停补采，不探测额度。 |
| 分支供证模块 `_open_days/_owners/scan_n1` | 显式注入本人、获批日期及名单时点，用多用户、多日期冻结分母；断历、审核时点缺失有待核输出，获批集合外零候选。 |
| 分支供证模块 `_daily_evidence/scan_n1` | 同一格核六列、15:00、17:10、查询时点、同证重收与停牌矛盾；证据读失败不能误作物理无行。 |
| 分支供证模块 `quota_evidence` 与 `daily_bars_gapfill.budget/booked_today` | 用可信替身覆盖两种规则、换证、跨日、版本变化、余额已含预约与账外用量未知。证据未接入时必须返回未知。 |
| 分支供证模块 `requested_codes/_se1_codes` 与 `GapfillInputs.outstanding` | 注入临时测试目录和原分配。区分本人原页、旧许可、SE1 错属、可证未发与不明；原意图只排除可证未发的自身占位。目录缺失不能证明无重叠，遗留范围及归属未验证（U08）。 |
| `app/ingest/daily_bars_gapfill.py:GapfillInputs.classify/needed/enqueue_gaps` | 同一冻结格分类一致，发现阶段不持出口锁；持锁后定点核验名单、委托版本、权益、重复占用、闩和当日额度。中途失败回滚认领，保留原证据。 |
| `app/marketdata/daily_bars_outbox.py:enqueue` | 同事务保存自动意图的范围、许可、两种版本、计费日与预约关联；并发同格只建一次。旧手工收据仍按原 ID 和摘要核验。 |
| `app/ingest/daily_bars_consumer.py:tick/next_daily_work` | 禁止历史时不扫描或抢自动页；维护轮先已授权例行。已登记自动项缺受控读者时停住，两轮相同缺口累计只认领一次。 |
| 同文件 `process/_authorized` | 领用与等槽后 wire 复查使用同一受控授权读者；期间换证、撤权、过期或权益版本不同，实发增量为零，已登记页保留原因。 |
| 同文件 `_resume/wake_delayed` | 自动项不降级为旧收据后继；当前意图可证未发且重新通过全部条件时在原格受控续跑，已发不明不重放，跨日不复活旧批。 |
| `app/ingest/egress.py:single_egress/mairui_get` 与 `egress_limiter.mark_wire/settle` | 同证并发不能双花；一份预约对应一次 wire 尝试，故障结算保留占额；只在证实未发送时退占。 |
| `app/ingest/daily_bars.py:fetch_mairui_daily_bars`、`app/marketdata/daily_bars.py:upsert_daily_bars` | §11 依赖落地后按页取实收时刻、同事务留证；同／异值重收前后原行 fetched_at 保持原值，行情只经唯一写入口。 |
| `app/cli/daily_bars_gaps.py:main` → `app/marketdata/daily_bars_gaps.py:scan` | 保留 N1 只读一致性快照及原 current/historical/market 三类汇总；对相同获批范围与时刻，逐格结果与生产扫描一致，零写零发。 |
| `app/cli/daily_bars_backfill.py:main`、`daily_bars_recover.py:main`、`daily_bars_se1.py:_run` | 仅用离线样本核干跑、原单范围及预约投影；这些入口的原收据、旧批 cap 或 SE1 回执均不能给自动项创建 N0。 |
| `app/api/v1/securities.py:security_bars` → `OwnedDailyBarsReader.read`，API §7.3 | 用本人身份读 d/none，逐日对比六列、is_final、gaps 与 N1；仅停牌／量额缺失时保留逐日说明，查缓存不入队。 |
| `app/api/v1/quotes.py:quotes`、`quotes_read._daily_closes`、`daily_snapshot.prepare_owned_snapshot` | 用同一查询／报告截止分别核原值、晚到值与回落；不得将盘中价、前日回落或不可见重收算成目标日已齐。 |
| `daily_bars_plan.ready_for_window`、`daily_bars_recovery.bar_status`、`close_recon._coverage` | 用同一组早到、重收、量额缺失、停牌冲突数据对照。冻结页复核与正式读口同口径；旧收盘汇总不作为 N1 扫描源。 |
| `app/api/v1/admin.py:get_ingest_status`、`app/licences/ingest_status.py:build`，API §7.9 | A2 独立单核固定原因与权限；读失败显示 pending，已核独立事实仍在。API 身份不读 ops.mairui_egress_limits，不从健康状态推断补齐。 |

## 八、阻断 4、5 的测试用例清单（待验收）

只用 `tests/backend/unit/test_daily_bars_gapfill.py` 已有的 **999991–999995** 虚构代码；沪深后缀和前缀识别按场景仅在隔离夹具内指定，生产代码校验保持生效。用户与许可使用临时生成的内部 ID，不造证书串。
每组都固定带时区时钟、原授权与名单时点。N1 正负对照只改表中一个条件；实发正例用显式有效的虚构权益及假 transport。SE1 所有读均显式指向隔离临时目录。

### 阻断 4：分母及归属

| 用例 | 固定输入与变化 | 应得到的分母／处理 |
| --- | --- | --- |
| A01 目标日未上市 | 999991 当前自选，目标日早于 list_date；再移至上市日 | 前者排除，上市日其余条件齐则纳入。 |
| A02 已退市边界 | 999992 当前仍自选，有证历史在册，比较退市前一天与退市日 | 前者可入、后者排除；今天已退市不能抹去曾经在册。 |
| A03 在册未知／错市场 | 999992 缺上市日且无可证历史；再给市场后缀与主数据矛盾或非股票 | 日期未知保留待核；确定市场或类型不在范围则排除，均不派单。 |
| A04 持仓买卖前后 | 999993 目标日后买入且冻结时持有；另例目标日持有但冻结前清仓且不在自选 | 普通当前名单前者可入、后者排除；历史成员记录相反。移动冻结时点能重建当时范围。 |
| A05 自选新增／移除 | 999994 在目标日后、冻结前加入；另例 added_at 等于冻结点或 removed_at 等于冻结点 | 普通 A 段可含新增者，同日历史名单不提前出现；左闭右开。仅当卡另限目标日名单时排除后来新增者。 |
| A06 重复与时点证据 | 999994 同时持有、自选；仅有事后导入的快照可说明历史持仓 | 本人同证同日同码只计一次；若历史成员是条件，事后资料不能补证当时资格。 |
| A07 本人审核／许可错属 | 授权本人甲，目标日前尚未审核、审核时点缺证、或证明确属乙，分别测试 | 确定越界排除，缺证留待核；乙不进入甲的范围，结果不因用户总数改变。 |
| A08 换证与旧范围 | 甲的旧证在目标日可证，扫描时已换证；另有同码旧页在途 | 不沿用旧证权利、余额或终值，待核新证是否获批追溯；旧页仍挡重复认领。 |
| A09 显式日期 | 给不连续的获批日期（含五日窗口以外），中间另有完整开市日 | 只扫描获批开市日；窗口外已批日不漏，夹在中间的未批日不派。 |
| A10 断历与休市 | 依次移除区间首日、末日、中间自然日（含原休市日），并以明确休市作对照 | 缺行的受影响段待核；已证休市明确排除；不连段、不以更早开市日补足。 |
| A11 空名单与读取失败 | 完整审核的本人名单确空；对照同一查询抛错或日期未获证 | 前者可报告已证空范围，后者保留 scan_failed／未知覆盖，两者零出箱但展示不同。 |

### 阻断 5：正式终值、重收与停牌

| 用例 | 固定输入与变化 | 正式读口和 N1 的共同预期 |
| --- | --- | --- |
| B01 六列完整 | 999991 本人同证非停牌原行恰在 17:10，OHLC、量、额完整 | as_of 等于实收时已齐，只计一格，无派单。 |
| B02 缺量、缺额、缺价 | 对 999991 依次仅将 volume、amount、close 置空；另以 pre_close 为空作对照 | 前三者逐日 gap、同键不可读，不能当已齐或自动补发；仅缺前收不挡六列完整行。 |
| B03 收盘候选下界 | 999992 分别在 14:59:59、15:00:00 到达；晚间查询 | 前者盘中不可读，后者为早到候选；当前时钟变晚不使两者成为终值。 |
| B04 终值下界 | 999992 分别在 17:09:59、17:10:00、17:10:01 到达，as_of 固定 17:10:00 | 依次早到、合格可见、尚不可见；as_of 推进一秒后末行才可见。 |
| B05 查询早于终值且无行 | 同一空格分别在 14:59、16:00 及 17:10 查询 | 前两次待核，最后仅在范围与覆盖均已核、无任何合格行时为真缺。 |
| B06 同值确认 | 999993 早到行与同证 confirms，查询在重收前、恰好重收时、其后 | 仅后两者终值可见；原行时间与 first_seen_at 不变，final_fetched_at 取重收。 |
| B07 异值修订与后续冲突 | 999993 首份合法 revises，随后异指纹；另测原行已是终值后又收到异值 | 首份修订可见后读修订值；后续冲突留人工，已是终值的原行不被覆写。 |
| B08 重收错属／投影缺失 | 同码同日重收来自乙或甲的旧证，或供证读者抛错 | 不互证；原行早到仍非终值，保留待核原因；不得以批结束时刻补时间。 |
| B09 已证停牌 | 999994 同证停牌，给齐前序成交和该页结算证据；对照缺前序或仅有零量 | 第一格记已证停牌、无 K、不发；对照待核，不由零量推停牌。 |
| B10 停牌与成交相冲 | 在 B09 上加入同证同日且截至查询可见的正成交分钟，或停牌行自身正量 | 冲突单列、零派发；异证正成交不能为本证提供正反证明。 |
| B11 来源与重复 | 999995 仅有 TDX、公用观察、他证正式行，分别跑；另测两条无法归属的结果 | 均不能计为本人终值。异常形状或同键占用有明确原因；未来受控兜底来源按第五节对待。 |
| B12 同一查询复核 | 对 999991–999995 在相同截止执行 N1、d/none 及收盘读口 | 对齐逐格终值可见性与可用值，区分读口允许展示的非终值；扫描两轮不产生重复预约。 |

### N0 与发送联动

| 用例 | 固定输入与变化 | 可验收的结果 |
| --- | --- | --- |
| C01 跨北京午夜 | 固定历史交易日；在本地 23:59:59 与次日 00:00:00 分别校验证明，另测上游区间不匹配 | 旧日证明次日失效，新日缺证关闭；原未决预约持续挂原尝试，不以窗口外时刻模拟成功实发。 |
| C02 权利两种分支 | 同证同端点的当日 daily_remaining、已证 rate_only；对照仅有 tier 或分钟回执 | 有效样本受日／全期／批额度及速率共同约束；仅有档位或异端点零登记零发送。 |
| C03 缺证关闭 | N0 返回 None、失鲜、版本相斥、证书或端点不合、读异常、账外消费不明逐项注入 | 各项保留 quota_unverified 和原缺口；已在队列则临发为零；有据余额为零且有缺口另报 quota_exhausted。 |
| C04 同版本临发复查 | 有效证明先登记，等槽时授权撤销、权益更新或换日；同时放一份有效旧日线收据 | 原自动项停止、原占额据实处理，不降级走收据；无自动委托不因旧收据存在而被接受。 |
| C05 共享占额 | 同证自动、例行、人工及其他用途竞争最后一份可用单位；令净余额已含部分旧预约 | 至多一个新认领成功，各预约只扣一次；不同用途不靠多 scope 累加，账不闭合即停。 |
| C06 重启与冻结 | 当前项可证未发、自身已发不明、另有未入队旧分配、SE1 路径错属分别重入 | 只允许有据未发且再过全闸的原格续跑；无法排重零重发。临时目录缺失同样测待核。 |
| C07 正常维护轮与对照 | 冻结分母后注入有且仅有一个获批真缺，使用有效假 N0；另轮使扫描整体失败 | 前者两轮累计一次假发送、正式读口复扫已齐；后者零写零发并报 scan_failed，不能以零派发报补齐。 |

## 阻断 4 修法

让分支 `scan_n1/_open_days/_owners` 显式消费本人获批日期与冻结名单，逐日核沪深在册、成员时点、许可归属及连续日历，把无法证明的范围保留为待核。

## 阻断 5 修法

让分支 `_daily_evidence/scan_n1` 与正式读口共用沪深六列和 §11.4 同证终值判定，分别核 15:00、17:10 与 as_of，并保留重收修订、停牌冲突及不可读状态。

## 出处统计

**已验证 27 项，未验证 9 项。** 计数按独立来源判断：第二节 V01–V16、第四节 V17–V22、第五节 V23–V27。下列 U 项为全部未验证事项；第三节新增记录及第七、八节验收条目均属设计，不计作已实现或已通过。

| 编号 | 未验证事项 | 补证位置或依据 |
| --- | --- | --- |
| U01 | 供应商实际计费时区、切日时刻、未决请求跨日归账规则与北京日键的一致性 | `budget/booked_today` 与 §9.3 仅证明本地规则；需当期供应商规则依据。 |
| U02 | 该证该历史端点的商业权利、是否无日额、计量权重／价格及获准的本地取证来源；未核任何新取证接口 | V05、V06、V15 只覆盖授权或消费形状，需可定位的核定来源。 |
| U03 | 实际余额、已含占用水位、所有同证用途与账外消费能否完整对账 | V08–V12；须能逐尝试同单位核对，处理并发与未决。 |
| U04 | 权益及余额证明的有效期限、鲜度阈值和刷新规则 | `docs/plans/auto-backfill.md` 的 N0 项；须有经核定的时效依据。 |
| U05 | 本机有效首启执行卡、明确授权的本人／名单时点／日期范围、维护写者与受控版本读者的生产授权 | 旧 `DailyBarsGrant` 和分支接线均无此证明；最近五开市日无获批依据。 |
| U06 | 任一实际目标日的历史成员、用户审核、许可绑定与 hold 的完整时间线，以及缺边界时的在册状态 | V01、V02、V18–V22；缺口不能按现时行外推。 |
| U07 | §11.2–§11.4 股票重收写者、共用投影、逐页实收时点及历史冲突在实际环境的可读性 | 依赖待实现；V26 已核源码缺项，正式读写联动仍待验收。 |
| U08 | 遗留原单及 SE1 真实归属、未入队冻结页、发送不明的可重建性 | V08、V12、`requested_codes`；没有完整原范围前不得认领。 |
| U09 | 正常维护轮、真实数据库／并发／重启、Windows 部署和正式读口端到端修复效果 | `tasks/M1208-P0AC-FIX.md` 留待后端在修复版本验收；本方案仅静态核对。 |
