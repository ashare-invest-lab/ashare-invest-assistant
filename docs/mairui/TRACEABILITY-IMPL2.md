# MR01-IMPL2 麦蕊首轮真调前的数据可追溯方案

本方案 r3 以 #903 头 fcda2d4d 为修改基线，现状代码以本地 origin/main@dd41f481 为依据。IMPL1 指 be/M1208-MR01-IMPL1@22b02510，远端 PR #900 头 63cd815a6c90 不含该提交。该提交截至本次返修未推送到远端，全文所有 @22b02510 行号统一标为「未验证」，待后端推送后由架构复核。总设计为未合入的 #898@35fd6516，仅作只读依据，见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:63–94。本单交付方案、DDL 草案和验收规格。PR-1、PR-2 均待实施，首轮真调另依既有授权与执行卡。

## 1. B1 数据提交、批次完成、发布

**现状代码证据**

- 消费者按次独立记录 wire/response/settled，在 settled 写请求日志完成时间。正式行用批末实收 last_received；消费者在数据事务内写 outbox.finished_at，出事务块才提交。见 src/backend/app/ingest/daily_bars_consumer.py:319–388、src/backend/app/ingest/daily_bars_consumer.py:1113–1152、src/backend/app/ingest/daily_bars.py:954–962。
- 替换审计路径在数据事务暂置未确认，数据提交、审计文件确认后另起事务恢复终态，恢复 SQL 沿用原完成时间。例行 SSE 在 process 返回后通知。见 src/backend/app/ingest/daily_reference_audit.py:162–215、src/backend/app/ingest/daily_bars_consumer.py:1924–1932。
- IMPL1 把 outbox 的 done/finished_at 当 published_at。B1 双连接反例中，同一 as_of 提交前缺参照，提交后回放变合格。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:64–75、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:133–142、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:18。

**方案**

1. 同事务完成、另发提交后凭证的改动较小，但留下业务完成时间早于提交的问题。选用**同事务写数据和待完成，提交后另用短事务置完成并写发布凭据**。凭据自己的发布时间也以其提交时点为准。
2. 数据事务保存正式行、版本、请求绑定材料和待完成意图。候选终态为 done 时，拟用旧消费者可识别的 failed 隔离态配固定待结算原因，暂不写 finished_at。若数据回滚，版本及待完成一起回滚。独立完成事务锁原 outbox，复核数据提交凭据、写入世代和已付页。替换路径须先等现有文件审计确认。由 DB clock_timestamp() 取 completed_at，原子落完成凭据、成员发布凭据及最终 outbox/run 状态。`completion_xid` 与 `publish_xid` 均等于写入时的当前事务 ID，由各自的 `BEFORE INSERT` 触发器校验。提交后再发 SSE。重复结算以同一意图幂等，重启只恢复本地结算。多页须按每一成员各自的数据事务核提交，未结算页无证。新旧进程的终结归属见第 4 节。
3. PostgreSQL 写事务无法用普通 SQL 直接取得自身提交时间戳。事务内的 now()、statement_timestamp() 及 clock_timestamp() 都在提交前采样。拟在提交后按顶层事务 ID 取 pg_xact_commit_timestamp，追加封存同一值。published_at 取**成员发布凭据所在事务的提交时间**，避免独立短事务自身的写入至提交窗口再次前视。track_commit_timestamp 是否开启、可追踪范围、启动前后时段及故障切换行为均**未验证**。封存前可按已核事务 ID 直读，封存后用同值；提交时点无法查证、时序倒置、XID 代际/集群身份不明或两值矛盾均缺证，不能用封存时钟补造。
4. 拟在主库使用快照栅栏覆盖提交记录已写而 MVCC 尚不可见的区间。跟踪写者在 DML 前取事务级共享 advisory lock，持有至提交；读者取得同连接的会话级独占锁后建立只读 REPEATABLE READ 快照，随后显式释放。锁冲突、超时、未来 as_of 或无法核定时间基准时记快照待核。读者在锁前已有快照则重开。读写锁覆盖、时间单调、连接归还和切换校验待隔离验证。
5. 可见性按 requested_at ≤ request_finished_at ≤ fetched_at ≤ data_committed_at < completed_at ≤ published_at ≤ as_of；请求发送、正式行批末实收在北京 [D 日 17:10, 次日 00:00)，发布允许跨午夜。as_of 位于完成和发布之间（含完成、早于发布）不合格，等于发布可见。单次实收不晚于单次结算，时序或身份冲突均缺证。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:69–74、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:9–12、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:40。
6. CLI 只认发布凭据，旧 outbox 时间仅供运维诊断。第 4 节巡检检查正式行、完成与提交时刻的倒序或缺项。既有收盘条件继续按 fetched_at 对目标日北京 15:00 和查询时点核验；日快照保留 FINAL_AFTER 17:10。见 docs/threat-model.md:39–43、src/backend/app/marketdata/quotes_read.py:49–79、src/backend/app/marketdata/daily_finality.py:12–29、src/backend/app/marketdata/daily_snapshot.py:286–306。

## 2. B2 请求绑定正式行版本

**现状代码证据**

- 正式表以 (code, trade_date, adj_type) 为键，有来源、许可和 fetched_at，无请求或修订号。outbox 在 app，日志在 ops，日志主键为 (id, requested_at)，并为 hypertable。见 src/backend/app/db/tables/market.py:366–390（尤其 :379–383）、src/backend/app/db/tables/daily_bars.py:21–50、src/backend/app/db/tables/ops.py:12–35。
- IMPL1 按时间、日志 ID 排序，先用 setdefault(code) 取一批，再用时序包络核行。A/B 批可挡住正确请求，也可给无写入归属的行误配。原始量回执仍按证券和发送时点归组。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:112–142、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:201–232、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:19。
- 替换审计生成 replacement_id、existing_source/incoming_source、逐字段差异。replace_result 随成功更新登记。逐字段无差异时，`_replacement_audit` 必定返回一条 `kind="replaced_tdx_local_same"`、`field="*"` 的占位记录。见 `dd41f481:src/backend/app/marketdata/daily_bars.py:356–408`，其中 `:400–408` 为占位返回，以及 src/backend/app/marketdata/daily_bars.py:749–785。

**方案**

- 从实发请求向归一化和 upsert_daily_bars 传递请求 ID、发送时刻、outbox、页区间、同证引用、页实收、受控回执摘要和转换版本。普通表 daily_bar_request 仅登记有成功结算事件且可核实发的请求，按 (request_id, requested_at) 指回日志复合主键，并绑定同一占项尝试的 SETTLED 事件。成员发布凭据以外键绑定该不可变登记。源日志在时核同身份，因既有策略清理后须能用登记和受控回执复核。transport 键只核身份，pre_send、失败或无法定位的日志不作为凭据。发布只引用受控原始回执，库存不得反推原始 v。
- 仅以唯一写入口的实际成功 INSERT、业务 UPDATE 或撤回认领版本，分别归档新旧业务值或追加删除墓碑。经同键锁串行后分配修订号，同一事务只发布同键最终版本。无变化的重发保留原版和原请求；冲突、DO NOTHING、迟到旧响应不转移归属。迟到检查使用同键任务日期及受控请求世代；顺序或更正授权不清时待核。BJ 默认拦截，包含 tdx_local，等待 PR #182 契约合入。门槛为共同单日可信双源至少 20 个不同合法代码，剔除任一源停牌或零量，逐码用 Decimal 精确核原始麦蕊 v × 100 与 tdx 股量。确认只在当前进程或会话有效，失败清旧确认，回滚不恢复，SQL 确认不授权写正式表。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:58、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:110、docs/threat-model.md:23–33。
- 固定 as_of 后按第 4 节查询选同键最新可见日线版本，再以 D 核业务区间，最后查该版的发布凭据。选择版本时包含未发布版与墓碑。选中关闭墓碑时该日无有效行。B 数据提交但尚未发布时缺参照，不能套 A。B 提交前可以按旧 as_of 回放 A。无法定位当前版本则缺证。保留 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:71 的最早实发选择，限定在同版本、窗内、有直接证据的候选中。首版一行版本只绑定一个实际写入请求，身份相同的重复登记幂等，身份相斥留冲突。compare 只读取与所选请求、回执摘要、同证和行定位一致的 api-247 回执，核两侧原始手量 × 100 的 Decimal 精确相等，已为股的量不得再乘。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:69–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:107–113。
- 替换锚点由行锁下读取的旧来源、实际 RETURNING 的新来源和版本生成。沿用 `_replacement_audit` 的逐字段审计。零差异时 JSONL 仍写一条 `replaced_tdx_local_same` 占位记录，结构化锚点与文件确认事件照写，三者使用同一 `replacement_id`。发布凭据核其 source、replaced_source、键、版本及同锚点的文件确认事件，冲突拒绝凭据并巡检。迟到 A 即使原量恰好与 B 相同也不能认作 B。

### 占位审计记录（占项／认领）

- 现状的 `reserve(mark=False)` 仅读查，`before_send=reserve` 才占业务页。`audit = dict(item["stats"])` 复制当前运行统计。`save_plan` 写 `plan/reserved/settled`。占项锁 outbox，首次设 `attempted_at`，需要时将 pending 改 running，并把页位置写 `stats.reserved`，有跳页时改 `stats.plan`。`release_unsent_reservation` 减 `reserved`、必要时清 `attempted_at`，回写 `stats=audit` 后提交。已占页可能从 `plan` 删除。这些字段可就地改，释放后无法仅从当前投影证明曾经占项。见 src/backend/app/ingest/daily_bars_consumer.py:543、src/backend/app/ingest/daily_bars_consumer.py:610–614、src/backend/app/ingest/daily_bars_consumer.py:697–705、src/backend/app/ingest/daily_bars_consumer.py:717–722、src/backend/app/ingest/daily_bars_consumer.py:762–811、src/backend/app/ingest/daily_bars_consumer.py:1099。
- 现状的共享出口账 `ops.mairui_egress_limits` 在租约内锁 `scope` 并补缺行，拿槽后设出口 `token`。`mark_wire` 才加 `http_attempts/quota_units`，写 `last_quota_units` 和出口 `wire_charged`。结算更新 `finished_at`，清 `token/wire_charged`。明确发送前被拒可冲回尝试和单位，崩溃未决可触发暂停。这是共享节奏的可变投影。`ops.ingest_request_log` 的 `pre_send` 拒绝标记或 `wire` 行都不是业务页曾占项、实发或可发布的充分证据。见 src/backend/app/ingest/egress.py:590–607、src/backend/app/ingest/egress_limiter.py:89–105、src/backend/app/ingest/egress_limiter.py:110–152、src/backend/app/ingest/egress_limiter.py:155–174、src/backend/app/ingest/egress.py:815–877、src/backend/app/ingest/daily_bars_consumer.py:319–388、docs/n0-evidence-source.md:48、docs/n0-evidence-source.md:99。
- 拟复用发送适配器在取槽前分配的 `attempt_id`，扩展传递到共享出口与消费者占项入口，串起出口令牌、outbox、运行号、同证引用、业务页及实际请求日志键。现有尝试标识生成见 src/backend/app/ingest/daily_bars.py:330–342。拿槽与 `SLOT_HELD`、业务认领与 `RESERVED`、扣账与 `CHARGED` 各在对应投影事务一并提交。业务认领按原门闩复核，锁内拒绝同一页已有活跃认领。`RESERVED` 保存占前后 `reserved`、`attempted_at` 和所占计划页及其原位置。共享账事件的 `scope_changes` 记录各 scope 的 token 状态、扣量和节奏字段前后值，`egress_slot_id` 对应出口账 token。一个尝试跨多 scope 只计一次。占项事务回滚或审计追加失败时停该次发送，已取得的出口槽按未发处理，原有门闩和限额保持不变。
- 发送边界前登记 `WIRE_ADMITTED` 和候选日志键，此标记仍可能遇到最后一道发送拒绝。只有与同一 `attempt_id`、`token`、页和复合请求键一致，且可核实发成功及结算的 `SETTLED` 才可进入 `daily_bar_request`，再由待完成成员和发布凭据引用它。尚无实发请求的占项可独立保存。明确未进入 transport 时在对应释放事务追加 `RELEASED_UNSENT`（业务页）及 `SLOT_RELEASED_UNSENT`（共享账），写原因、可核拒绝凭据、回减值及原占项键，沿用兼容投影的回减条件。遇崩溃、提交结果不明或发送不明追加 `UNRESOLVED`，保留业务占额和原范围。共享账清槽或暂停不能推定释放业务页。重启按同尝试键幂等对账，不自动重发。与 N0 的认领、临发和结算规则对齐，见 docs/n0-evidence-source.md:98–101。


## 3. B4 不可变上市状态与板块

**现状代码证据**

- set_period 同日就地更新值，跨日关闭旧区间。名单合并更新当前类型、市场和板块，名单缺席与摘牌更新状态及历史。旧排斥约束只表达当前一起生效的日期区间。见 src/backend/app/master/sync.py:307–335、src/backend/app/master/sync.py:477–504、src/backend/app/master/sync.py:569–586、src/backend/app/master/sync.py:639–679、src/backend/app/db/tables/market.py:101–108、src/backend/app/db/tables/market.py:252–269。
- IMPL1 回放取当前板块；同日状态改写、回填关闭旧区间或跨板更正可改变回放。麦蕊名单快照也写期间及主表。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:78–108、src/backend/app/master/mairui_snapshot.py:224–265、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:21、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:41。

**方案**

- 主数据身份及上市状态写 `market.security_master_revision`，板块单独写 `market.security_board_revision`。两者在同码锁和同一数据事务内追加，带来源快照、主数据运行号、原值／新值、原因与核验状态。板块区间表达该代码实际归层，主数据区间表达身份、类型、市场及上市状态。读者在同一快照、同一 D 与 as_of 组合两者，缺板块或版本来源冲突时归属待核。
- 所有追加式修订表统一采用双时态。`valid_from`、`valid_to` 是北京时间交易日标签的业务区间 `[valid_from, valid_to)`，`NULL valid_to` 表示开放。`as_of` 是有时区的事务可见性时点，以核实的提交凭据为准，`recorded_at` 仅为入账采样。旧行整行冻结。关闭旧区间只能在同业务键、同段追加 `CLOSE`，以 `supersedes` 指向当前段头，保留 `valid_from` 并缩短 `valid_to`。`valid_to = valid_from` 仅用于关闭整段，选中后该段不再覆盖任何 D。更正内容追加同段 `FACT`，保留端点。边界调整先关闭旧段，再在同事务追加新段。日线按自然键只有一段，业务期为 `[trade_date, trade_date + 1)`，撤回以 `DELETE` 操作追加同键空区间墓碑并引用前驱，关掉该日的有效期。再建同日行时追加同键 `INSERT` 新版本。
- 三张修订表的受控 INSERT 以业务键串行，核 `supersedes` 是本段直接前驱，`CLOSE` 只缩短区间且保留被关闭事实。旧段头仍可按早期 as_of 回放。各表以 `supersedes UNIQUE` 防分叉，并以下列 DDL 约束确定有效区间与单根。
  - `market.daily_bar_row_version` 每个自然键只有一段。`CHECK (valid_from = trade_date)` 与 `CHECK (valid_to = CASE WHEN operation = 'DELETE' THEN valid_from ELSE valid_from + 1 END)` 固定日区间和撤回空区间。`(code, trade_date, adj_type) WHERE supersedes IS NULL` 的部分唯一索引保证单根。
  - `market.security_master_revision` 的端点 `CHECK` 限制区间，`(code, segment_id) WHERE supersedes IS NULL` 的部分唯一索引保证单根。`market.security_master_segment_head` 的延迟 `EXCLUDE` 约束在提交时保证同码各段的当前非空区间互不重叠。
  - `market.security_board_revision` 同样使用端点 `CHECK` 与 `(code, segment_id) WHERE supersedes IS NULL` 的部分唯一索引。`market.security_board_segment_head` 的延迟 `EXCLUDE` 约束在提交时保证同码各段的当前非空区间互不重叠。
- 两张当前段头投影由修订表事实重建，仅作约束载体。读者与巡检从修订表和提交凭据重放，不读投影。历史任一 as_of 时刻的段头状态由当时的提交检查保证。全量修订表保留冻结旧行，旧段头可能与关闭后的新行重叠，因此排除约束只装在投影上。
- 所有修订表的 `BEFORE UPDATE OR DELETE` 触发器一律拒改，业务角色禁用 `TRUNCATE`。旧主表和状态历史继续作为兼容投影。启用后，旧写方变更涉及的段同事务追加待核修订。已验 PR-2 写方在同事务尾追加 `ATTEST` 段头，保留被核版本的事实和端点，含其前驱及核验依据。遇最新待核段头，严格读口保留待核。
- 查询在快照内先按提交凭据裁定 as_of 可见性，再找各段最新已提交头，随后按 D 选有效区间。同业务有效期有多条候选时依提交时点、同键修订号选最新已提交版本。只有有证退市可从分母排除。整理期或名单缺席保留所属层并单列。层归属已证而上市状态未知，仍占该层分母。板块、身份或全量名册覆盖无证时单列未知范围，整日预检证据不足。非股票参加有证消歧。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:67–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:98–107、docs/n0-evidence-source.md:146–170、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:41。
- 初次启用在栅栏下登记全量基线、覆盖日期与来源证明。仅可从可信的当时名单和板块证据导入历史有效区间，并以实际导入提交时点起可见。覆盖缺口或跟踪中断使受影响范围待核。迟到旧名单按来源与日期守卫拦截；获批回填照实际提交追加，旧 as_of 仍读原期间和原板块。

## 4. 迁移、混版与回退

**现状代码证据**

- 本地 origin/main@dd41f481 中最新修订为 0058，前驱 0057。0035 在降级前先计数，已有测试核空降级及非空拒绝。outbox 有既定状态，消费和续接按状态及固定原因筛选。见 src/backend/migrations/versions/0058_m1206_cd02_stop_loss_cooling.py:6–7、src/backend/migrations/versions/0035_c2_daily_bars_outbox.py:61–67、tests/backend/unit/test_daily_bars_outbox_c2.py:327–360、src/backend/app/db/tables/daily_bars.py:36–45、src/backend/app/ingest/daily_bars_consumer.py:419–427、src/backend/app/ingest/daily_bars_consumer.py:1223–1235。
- IMPL1 CLI 已用只读一致快照，外层未分类异常转固定内部错误。请求日志保留期为表注释的运维策略，实际未验证。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:55–61、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:441–455、src/backend/app/db/tables/ops.py:12–41。

**方案**

- **PR-1 结构**。只交表、列、约束、索引和触发器/函数，附 upgrade、downgrade 和独立迁移验收。修订号写「下一可用号，未验证，以合入时 main 为准」。初始无启用标记，原读写行为照旧，新增账表为空。修订号落版本账，正式行情表列结构保持兼容。旧导入会保存正式行全行 JSON 摘要并与后续查询匹配，兼容验收须跨升级继续核同一份摘要。见 scripts/offline/register_tdx_day.py:104–142。
- **PR-2 行为**。接原入口，写凭据、结算恢复、封存及最小权限，precheck 和 compare 只认证据。追溯开关默认关。合法请求遇开关关闭、能力欠缺、缺表/列、空证据或快照待核时退出 11「证据不足」；守卫拒绝仍为 20，其余内部错误仍为 30。新代码应在同快照内通过 to_regclass 和目录探测能力；只有明确的预期缺对象分支可收敛为证据不足。写方遇缺 schema 走原业务写入，严格 CLI 禁止回退 IMPL1 的时间与当前主数据推定。fetch-once 继续守卫拒绝。
- **混版**。旧代码写新 schema 时沿兼容路径运行。跟踪启用后，旧日线写入只能形成无发布凭据的版本，旧主数据写入只能形成待核版本。旧代码会发或续同一 outbox 时禁止开启新结算，先升级同一队列的所有终结者。待结算标记需验证旧进程不认领。回退时先关开关，确认在途已落定或仍安全隔离，再退应用。跟踪保护继续登记回退期间的未取证变更，保留历史。回退后已登记的追溯队列项保持停发，未决占额原样保留，确认旧消费者也不会认领后才退应用。
- **回退先例逐字引用。**「在行为单未启用、无依赖读写且无授权或撤销记录时可单独 `downgrade`；已有记录时按行为单回退并保留表及历史。」见 docs/plans/auto-backfill.md:100。「独立发布阶段可执行 `downgrade` 撤除本单对象。已有占项时按预约对账单回退，保留账表。」见 docs/plans/auto-backfill.md:103。
- **本单降级守卫**。任一新增表有记录，含审计、修订、证据、占项、启用记录和两张当前段头投影，或任一新增列已有持久值，均拒绝降级。只回退行为，在线保留表、关联、追加保护、未决占额和历史。仅 PR-2 从未启用、无依赖读写且守卫清单全空时可单独降级。由迁移事务按统一顺序锁住所有受影响旧入口表、新账表和两张投影表，在锁内核无依赖与计数，成功才撤结构，禁用 `CASCADE`。HALT 按原授权人工处理。占项先例见 docs/n0-evidence-source.md:123、docs/n0-evidence-source.md:130–133。

### PostgreSQL DDL 草案

SQL 展示结构与关键保护，实际迁移须补齐受控事务入口、角色、索引及约束名。归档上库能力与具体角色未验证。版本的时间以核验的顶层事务为据，以下 xid8 在已绑定部署世代的账内使用，XID 换代与跨集群识别见第 6 节。

```sql
CREATE TABLE market.trace_epoch (
    singleton boolean PRIMARY KEY CHECK (singleton),
    baseline_days daterange NOT NULL CHECK (NOT isempty(baseline_days)),
    baseline_ref text NOT NULL CHECK (baseline_ref <> ''),
    write_xid xid8 NOT NULL
);
CREATE TABLE market.trace_commit_stamp (
    tx_id xid8 PRIMARY KEY,
    committed_at timestamptz NOT NULL
);

CREATE SEQUENCE market.daily_bar_revision_seq;
CREATE TABLE market.daily_bar_row_version (
    row_revision bigint PRIMARY KEY,
    code text NOT NULL,
    trade_date date NOT NULL,
    adj_type text NOT NULL,
    write_xid xid8 NOT NULL,
    operation text NOT NULL CHECK (operation IN ('INSERT', 'UPDATE', 'DELETE')),
    valid_from date NOT NULL CHECK (valid_from = trade_date),
    valid_to date NOT NULL,
    supersedes bigint UNIQUE,
    archived_baseline boolean NOT NULL DEFAULT false,
    old_values jsonb,
    new_values jsonb,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (code, trade_date, adj_type, row_revision),
    FOREIGN KEY (code, trade_date, adj_type, supersedes)
        REFERENCES market.daily_bar_row_version (code, trade_date, adj_type, row_revision),
    CHECK (supersedes IS NULL OR supersedes < row_revision),
    CHECK (operation = 'INSERT' OR supersedes IS NOT NULL),
    CHECK (NOT archived_baseline OR (operation = 'INSERT' AND supersedes IS NULL)),
    CHECK (valid_to = CASE WHEN operation = 'DELETE' THEN valid_from ELSE valid_from + 1 END),
    CHECK ((old_values IS NULL) = (operation = 'INSERT')),
    CHECK ((new_values IS NULL) = (operation = 'DELETE'))
);
CREATE INDEX daily_bar_version_lookup
    ON market.daily_bar_row_version (code, trade_date, adj_type, row_revision DESC);
CREATE UNIQUE INDEX daily_bar_version_one_root
    ON market.daily_bar_row_version (code, trade_date, adj_type) WHERE supersedes IS NULL;

CREATE TABLE market.daily_bar_outbox_event (
    event_id uuid PRIMARY KEY,
    outbox_id uuid,
    pipeline_run_id uuid NOT NULL,
    entrypoint text NOT NULL CHECK (entrypoint IN ('enqueue', 'process', 'recover')),
    phase text NOT NULL,
    old_state jsonb,
    new_state jsonb NOT NULL,
    reason text NOT NULL,
    write_xid xid8 NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE market.daily_bar_reservation_event (
    attempt_id uuid NOT NULL,
    event_kind text NOT NULL CHECK (event_kind IN (
        'SLOT_HELD', 'RESERVED', 'CHARGED', 'WIRE_ADMITTED', 'SETTLED',
        'RELEASED_UNSENT', 'SLOT_RELEASED_UNSENT', 'UNRESOLVED'
    )),
    outbox_id uuid NOT NULL,
    pipeline_run_id uuid NOT NULL,
    source_licence_id uuid NOT NULL,
    code text NOT NULL,
    page_from date NOT NULL,
    page_until date NOT NULL,
    egress_slot_id uuid NOT NULL,
    wire_charged boolean NOT NULL,
    scope_changes jsonb,
    plan_position integer,
    reserved_before integer,
    reserved_after integer,
    attempted_at_before timestamptz,
    attempted_at_after timestamptz,
    request_id uuid,
    requested_at timestamptz,
    outcome text NOT NULL,
    reason text NOT NULL,
    evidence_ref text,
    write_xid xid8 NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (attempt_id, event_kind),
    UNIQUE (attempt_id, event_kind, request_id, requested_at,
            outbox_id, code, source_licence_id, page_from, page_until),
    CHECK (page_from <= page_until),
    CHECK ((request_id IS NULL) = (requested_at IS NULL)),
    CHECK (event_kind NOT IN ('WIRE_ADMITTED', 'SETTLED') OR request_id IS NOT NULL),
    CHECK (event_kind <> 'RESERVED' OR (
        plan_position IS NOT NULL AND plan_position > 0 AND
        reserved_before IS NOT NULL AND reserved_after IS NOT NULL AND
        reserved_before >= 0 AND reserved_after > reserved_before AND attempted_at_after IS NOT NULL
    )),
    CHECK (event_kind NOT IN ('RELEASED_UNSENT', 'SLOT_RELEASED_UNSENT') OR evidence_ref IS NOT NULL)
);

CREATE TABLE market.daily_bar_request (
    request_id uuid NOT NULL,
    requested_at timestamptz NOT NULL,
    attempt_id uuid NOT NULL UNIQUE,
    settlement_kind text NOT NULL DEFAULT 'SETTLED' CHECK (settlement_kind = 'SETTLED'),
    outbox_id uuid NOT NULL,
    code text NOT NULL,
    source_licence_id uuid NOT NULL,
    page_from date NOT NULL,
    page_until date NOT NULL,
    received_at timestamptz NOT NULL,
    request_finished_at timestamptz NOT NULL,
    receipt_digest text NOT NULL CHECK (receipt_digest <> ''),
    conversion_version text NOT NULL CHECK (conversion_version <> ''),
    PRIMARY KEY (request_id, requested_at),
    UNIQUE (request_id, requested_at, outbox_id, code),
    FOREIGN KEY (attempt_id, settlement_kind, request_id, requested_at,
                 outbox_id, code, source_licence_id, page_from, page_until)
        REFERENCES market.daily_bar_reservation_event
                   (attempt_id, event_kind, request_id, requested_at,
                    outbox_id, code, source_licence_id, page_from, page_until),
    CHECK (page_from <= page_until),
    CHECK (requested_at <= received_at AND received_at <= request_finished_at)
);
CREATE TABLE market.daily_bar_done_pending (
    outbox_id uuid PRIMARY KEY,
    final_data_xid xid8 NOT NULL,
    UNIQUE (outbox_id, final_data_xid)
);
CREATE TABLE market.daily_bar_pending_member (
    outbox_id uuid NOT NULL,
    row_revision bigint NOT NULL REFERENCES market.daily_bar_row_version (row_revision),
    code text NOT NULL,
    request_id uuid NOT NULL,
    requested_at timestamptz NOT NULL,
    PRIMARY KEY (row_revision),
    UNIQUE (outbox_id, row_revision, code, request_id, requested_at),
    FOREIGN KEY (request_id, requested_at, outbox_id, code)
        REFERENCES market.daily_bar_request (request_id, requested_at, outbox_id, code)
);
CREATE TABLE market.daily_bar_completion (
    outbox_id uuid PRIMARY KEY,
    final_data_xid xid8 NOT NULL,
    data_committed_at timestamptz NOT NULL,
    completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    completion_xid xid8 NOT NULL,
    CHECK (completed_at > data_committed_at),
    FOREIGN KEY (outbox_id, final_data_xid)
        REFERENCES market.daily_bar_done_pending (outbox_id, final_data_xid)
);
CREATE TABLE market.daily_bar_replacement_anchor (
    row_revision bigint PRIMARY KEY REFERENCES market.daily_bar_row_version (row_revision),
    replacement_id uuid NOT NULL UNIQUE,
    source text NOT NULL CHECK (source = 'mairui'),
    replaced_source text NOT NULL CHECK (replaced_source = 'tdx_local'),
    UNIQUE (row_revision, replacement_id, source, replaced_source)
);
CREATE TABLE market.daily_bar_replacement_file_event (
    event_id uuid PRIMARY KEY,
    outbox_id uuid NOT NULL,
    replacement_id uuid NOT NULL,
    row_revision bigint REFERENCES market.daily_bar_row_version (row_revision),
    outcome text NOT NULL CHECK (outcome IN ('confirmed', 'failed', 'rolled_back', 'unresolved')),
    file_event_digest text,
    reason text NOT NULL,
    write_xid xid8 NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (outcome <> 'confirmed' OR (row_revision IS NOT NULL AND file_event_digest IS NOT NULL))
);
CREATE UNIQUE INDEX trace_replacement_confirmed_once
    ON market.daily_bar_replacement_file_event (replacement_id) WHERE outcome = 'confirmed';
CREATE TABLE market.daily_bar_publish_evidence (
    code text NOT NULL,
    trade_date date NOT NULL,
    adj_type text NOT NULL CHECK (adj_type = 'none'),
    row_revision bigint PRIMARY KEY,
    request_id uuid NOT NULL,
    requested_at timestamptz NOT NULL,
    outbox_id uuid NOT NULL REFERENCES market.daily_bar_completion (outbox_id),
    source text NOT NULL CHECK (source = 'mairui'),
    replaced_source text,
    replacement_id uuid,
    publish_xid xid8 NOT NULL,
    CHECK ((replaced_source IS NULL) = (replacement_id IS NULL)),
    FOREIGN KEY (code, trade_date, adj_type, row_revision)
        REFERENCES market.daily_bar_row_version (code, trade_date, adj_type, row_revision),
    FOREIGN KEY (request_id, requested_at, outbox_id, code)
        REFERENCES market.daily_bar_request (request_id, requested_at, outbox_id, code),
    FOREIGN KEY (outbox_id, row_revision, code, request_id, requested_at)
        REFERENCES market.daily_bar_pending_member
                   (outbox_id, row_revision, code, request_id, requested_at),
    FOREIGN KEY (row_revision, replacement_id, source, replaced_source)
        REFERENCES market.daily_bar_replacement_anchor
                   (row_revision, replacement_id, source, replaced_source)
);
CREATE TABLE market.security_master_revision (
    revision bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL,
    segment_id uuid NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    supersedes bigint UNIQUE,
    operation text NOT NULL CHECK (operation IN ('FACT', 'CLOSE', 'ATTEST')),
    write_xid xid8 NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    verified boolean NOT NULL,
    source_snapshot_id bigint,
    source_ref text,
    master_run_id bigint,
    old_values jsonb,
    new_values jsonb NOT NULL CHECK (jsonb_typeof(new_values) = 'object'),
    reason text NOT NULL CHECK (reason <> ''),
    UNIQUE (code, segment_id, revision),
    FOREIGN KEY (code, segment_id, supersedes)
        REFERENCES market.security_master_revision (code, segment_id, revision),
    CHECK (supersedes IS NULL OR supersedes < revision),
    CHECK (NOT verified OR source_ref IS NOT NULL),
    CHECK (operation <> 'CLOSE' OR (supersedes IS NOT NULL AND valid_to IS NOT NULL)),
    CHECK (operation <> 'ATTEST' OR (supersedes IS NOT NULL AND verified)),
    CHECK (valid_to IS NULL OR valid_to > valid_from OR
           (operation IN ('CLOSE', 'ATTEST') AND valid_to = valid_from))
);
CREATE INDEX security_master_revision_lookup
    ON market.security_master_revision (code, segment_id, revision DESC);
CREATE UNIQUE INDEX security_master_revision_one_root
    ON market.security_master_revision (code, segment_id) WHERE supersedes IS NULL;
CREATE TABLE market.security_board_revision (
    revision bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL,
    segment_id uuid NOT NULL,
    valid_from date NOT NULL,
    valid_to date,
    supersedes bigint UNIQUE,
    operation text NOT NULL CHECK (operation IN ('FACT', 'CLOSE', 'ATTEST')),
    write_xid xid8 NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    verified boolean NOT NULL,
    source_snapshot_id bigint,
    source_ref text,
    master_run_id bigint,
    old_values jsonb,
    new_values jsonb NOT NULL CHECK (jsonb_typeof(new_values) = 'object'),
    reason text NOT NULL CHECK (reason <> ''),
    UNIQUE (code, segment_id, revision),
    FOREIGN KEY (code, segment_id, supersedes)
        REFERENCES market.security_board_revision (code, segment_id, revision),
    CHECK (supersedes IS NULL OR supersedes < revision),
    CHECK (NOT verified OR source_ref IS NOT NULL),
    CHECK (operation <> 'CLOSE' OR (supersedes IS NOT NULL AND valid_to IS NOT NULL)),
    CHECK (operation <> 'ATTEST' OR (supersedes IS NOT NULL AND verified)),
    CHECK (valid_to IS NULL OR valid_to > valid_from OR
           (operation IN ('CLOSE', 'ATTEST') AND valid_to = valid_from))
);
CREATE INDEX security_board_revision_lookup
    ON market.security_board_revision (code, segment_id, revision DESC);
CREATE UNIQUE INDEX security_board_revision_one_root
    ON market.security_board_revision (code, segment_id) WHERE supersedes IS NULL;

-- 目标库是否允许创建扩展尚未验证，由 DBA 在隔离 PG 确认。
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE TABLE market.security_master_segment_head (
    code text NOT NULL,
    segment_id uuid NOT NULL,
    revision bigint NOT NULL,
    valid_range daterange NOT NULL,
    PRIMARY KEY (code, segment_id),
    FOREIGN KEY (code, segment_id, revision)
        REFERENCES market.security_master_revision (code, segment_id, revision),
    CONSTRAINT security_master_no_cross_segment_overlap
        EXCLUDE USING gist (code WITH =, valid_range WITH &&) DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE market.security_board_segment_head (
    code text NOT NULL,
    segment_id uuid NOT NULL,
    revision bigint NOT NULL,
    valid_range daterange NOT NULL,
    PRIMARY KEY (code, segment_id),
    FOREIGN KEY (code, segment_id, revision)
        REFERENCES market.security_board_revision (code, segment_id, revision),
    CONSTRAINT security_board_no_cross_segment_overlap
        EXCLUDE USING gist (code WITH =, valid_range WITH &&) DEFERRABLE INITIALLY DEFERRED
);
REVOKE ALL ON market.security_master_segment_head, market.security_board_segment_head FROM PUBLIC;

CREATE FUNCTION market.trace_reject_rewrite() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'traceability: immutable record';
END;
$$;
CREATE TRIGGER trace_master_immutable
BEFORE UPDATE OR DELETE ON market.security_master_revision
FOR EACH ROW EXECUTE FUNCTION market.trace_reject_rewrite();
CREATE TRIGGER trace_board_immutable
BEFORE UPDATE OR DELETE ON market.security_board_revision
FOR EACH ROW EXECUTE FUNCTION market.trace_reject_rewrite();
CREATE TRIGGER trace_daily_version_immutable
BEFORE UPDATE OR DELETE ON market.daily_bar_row_version
FOR EACH ROW EXECUTE FUNCTION market.trace_reject_rewrite();

-- 行级触发器不拦 TRUNCATE，三张修订表另装语句级 BEFORE TRUNCATE（参照 src/backend/migrations/versions/0046_halt_clear_maint_entry.py:175–178）。
CREATE TRIGGER trace_master_no_truncate
BEFORE TRUNCATE ON market.security_master_revision
FOR EACH STATEMENT EXECUTE FUNCTION market.trace_reject_rewrite();
CREATE TRIGGER trace_board_no_truncate
BEFORE TRUNCATE ON market.security_board_revision
FOR EACH STATEMENT EXECUTE FUNCTION market.trace_reject_rewrite();
CREATE TRIGGER trace_daily_version_no_truncate
BEFORE TRUNCATE ON market.daily_bar_row_version
FOR EACH STATEMENT EXECUTE FUNCTION market.trace_reject_rewrite();

CREATE FUNCTION market.trace_check_period_revision() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    prior record;
BEGIN
    -- 受控主数据入口持有两张修订表共用的同码事务锁。
    EXECUTE format(
        'SELECT revision, valid_from, valid_to, new_values FROM %I.%I
         WHERE code = $1 AND segment_id = $2 ORDER BY revision DESC LIMIT 1',
        TG_TABLE_SCHEMA, TG_TABLE_NAME
    ) INTO prior USING NEW.code, NEW.segment_id;
    IF NEW.supersedes IS DISTINCT FROM prior.revision THEN
        RAISE EXCEPTION 'traceability: expected current period head';
    END IF;
    IF NEW.operation = 'CLOSE' THEN
        IF prior.revision IS NULL OR NEW.valid_from IS DISTINCT FROM prior.valid_from
           OR NEW.valid_to >= COALESCE(prior.valid_to, 'infinity'::date)
           OR NEW.new_values IS DISTINCT FROM prior.new_values THEN
            RAISE EXCEPTION 'traceability: period closure must shorten the current interval';
        END IF;
    ELSIF prior.revision IS NOT NULL AND (
        NEW.valid_from IS DISTINCT FROM prior.valid_from
        OR NEW.valid_to IS DISTINCT FROM prior.valid_to
        OR (NEW.operation = 'ATTEST' AND NEW.new_values IS DISTINCT FROM prior.new_values)
    ) THEN
        RAISE EXCEPTION 'traceability: invalid period correction or attestation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_master_period_insert
BEFORE INSERT ON market.security_master_revision
FOR EACH ROW EXECUTE FUNCTION market.trace_check_period_revision();
CREATE TRIGGER trace_board_period_insert
BEFORE INSERT ON market.security_board_revision
FOR EACH ROW EXECUTE FUNCTION market.trace_check_period_revision();

CREATE FUNCTION market.trace_sync_segment_head() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target_table text;
BEGIN
    CASE TG_TABLE_NAME
        WHEN 'security_master_revision' THEN target_table := 'security_master_segment_head';
        WHEN 'security_board_revision' THEN target_table := 'security_board_segment_head';
        ELSE RAISE EXCEPTION 'traceability: unexpected revision table';
    END CASE;
    EXECUTE format(
        'INSERT INTO market.%I (code, segment_id, revision, valid_range)
         VALUES ($1, $2, $3, $4)
         ON CONFLICT (code, segment_id) DO UPDATE
         SET revision = EXCLUDED.revision, valid_range = EXCLUDED.valid_range',
        target_table
    ) USING NEW.code, NEW.segment_id, NEW.revision, daterange(NEW.valid_from, NEW.valid_to, '[)');
    RETURN NEW;
END;
$$;
REVOKE EXECUTE ON FUNCTION market.trace_sync_segment_head() FROM PUBLIC;
CREATE TRIGGER trace_master_sync_segment_head
AFTER INSERT ON market.security_master_revision
FOR EACH ROW EXECUTE FUNCTION market.trace_sync_segment_head();
CREATE TRIGGER trace_board_sync_segment_head
AFTER INSERT ON market.security_board_revision
FOR EACH ROW EXECUTE FUNCTION market.trace_sync_segment_head();

CREATE FUNCTION market.trace_check_daily_revision() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    prior market.daily_bar_row_version%ROWTYPE;
BEGIN
    -- 正式写入口和归档触发器持有同一日线自然键的事务锁。
    SELECT * INTO prior FROM market.daily_bar_row_version
    WHERE code = NEW.code AND trade_date = NEW.trade_date AND adj_type = NEW.adj_type
    ORDER BY row_revision DESC LIMIT 1;
    IF NEW.supersedes IS DISTINCT FROM prior.row_revision
       OR ((prior.new_values IS NULL) IS DISTINCT FROM (NEW.operation = 'INSERT'))
       OR NEW.old_values IS DISTINCT FROM prior.new_values THEN
        RAISE EXCEPTION 'traceability: invalid daily predecessor or operation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_daily_period_insert
BEFORE INSERT ON market.daily_bar_row_version
FOR EACH ROW EXECUTE FUNCTION market.trace_check_daily_revision();

CREATE FUNCTION market.trace_check_writer_binding() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM market.daily_bar_row_version v
        WHERE v.row_revision = NEW.row_revision AND v.code = NEW.code
          AND v.write_xid = pg_current_xact_id() AND v.new_values IS NOT NULL
          AND NOT v.archived_baseline
          AND v.trade_date >= v.valid_from AND v.trade_date < v.valid_to
    ) THEN
        RAISE EXCEPTION 'traceability: binding must accompany the data write';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_writer_binding
BEFORE INSERT ON market.daily_bar_pending_member
FOR EACH ROW EXECUTE FUNCTION market.trace_check_writer_binding();

CREATE FUNCTION market.trace_check_completion_xid() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.completion_xid IS DISTINCT FROM pg_current_xact_id() THEN
        RAISE EXCEPTION 'traceability: inconsistent completion identity';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_completion_xid
BEFORE INSERT ON market.daily_bar_completion
FOR EACH ROW EXECUTE FUNCTION market.trace_check_completion_xid();

CREATE FUNCTION market.trace_check_publish_sources() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v market.daily_bar_row_version%ROWTYPE;
    r market.daily_bar_request%ROWTYPE;
    actual_replaced text;
BEGIN
    SELECT * INTO STRICT v FROM market.daily_bar_row_version
    WHERE row_revision = NEW.row_revision;
    SELECT * INTO STRICT r FROM market.daily_bar_request
    WHERE request_id = NEW.request_id AND requested_at = NEW.requested_at;

    IF (v.old_values->>'source') IS DISTINCT FROM (v.new_values->>'source') THEN
        actual_replaced := v.old_values->>'source';
    END IF;
    IF v.new_values IS NULL OR v.archived_baseline
       OR NEW.source IS DISTINCT FROM (v.new_values->>'source')
       OR NEW.replaced_source IS DISTINCT FROM actual_replaced
       OR r.source_licence_id::text IS DISTINCT FROM (v.new_values->>'source_licence_id')
       OR NEW.trade_date NOT BETWEEN r.page_from AND r.page_until
       OR NEW.trade_date < v.valid_from OR NEW.trade_date >= v.valid_to
       OR NEW.publish_xid IS DISTINCT FROM pg_current_xact_id()
       OR NOT EXISTS (
           SELECT 1 FROM market.daily_bar_completion c
           WHERE c.outbox_id = NEW.outbox_id AND c.completion_xid = NEW.publish_xid
       )
       OR (actual_replaced IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM market.daily_bar_replacement_file_event f
           WHERE f.outbox_id = NEW.outbox_id AND f.row_revision = NEW.row_revision
             AND f.replacement_id = NEW.replacement_id AND f.outcome = 'confirmed'
       )) THEN
        RAISE EXCEPTION 'traceability: inconsistent publication identity';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_publish_sources
BEFORE INSERT ON market.daily_bar_publish_evidence
FOR EACH ROW EXECUTE FUNCTION market.trace_check_publish_sources();
```

- 追加式账表均装不可变触发器。三张修订表另装语句级 BEFORE TRUNCATE 触发器（见 DDL 草案），业务角色禁用 `TRUNCATE`。正式表 BEFORE 触发器在无启用标记时返回，启用后取栅栏并拒改自然键。AFTER 对实际成功的业务变更分配 `row_revision` 并追加 `OLD/NEW` 版本或空区间撤回墓碑。旧版保持原值。若首次跟踪的是既有正式行的变更或撤回，同事务先以 `OLD` 追加 `archived_baseline`，再追加实际变更并引用前驱。基线只供原值追溯，提交前 as_of 仍缺证且基线不能绑定请求或发布。原写入口用 `RETURNING` 的自然键、当前顶层 XID 及业务值绑定最终归档版。正式表触发器只留痕，行情 DML 仍在原唯一入口。主数据兼容投影的相关写入按第 3 节追加待核段头。启用交接先排尽旧事务再设基线。跟踪覆盖断档时停止严格判断。
- 修订 INSERT 的前驱检查在同键锁内执行：同段 `CLOSE` 的终点必须早于前驱终点（开放区间视为无穷），起点与事实值保持相同。`ATTEST` 仅在核验依据齐备后以原区间及原事实追加。日线 `DELETE` 的 `old_values` 必须等于前驱 `new_values`，`new_values=NULL`。首个段头无前驱。重新出现的日线必须指向同键撤回墓碑。禁止在已关闭区间上就地修订。
- 主数据及板块每次追加修订，其 `AFTER INSERT` 行触发器同事务更新对应的当前段头投影。`daterange(valid_from, valid_to, '[)')` 将 `NULL` 上界视为开放，整段关闭的相等端点生成空区间，空区间不与任何区间重叠。投影的 `EXCLUDE` 约束为 `DEFERRABLE INITIALLY DEFERRED`，边界调整在同事务先 `CLOSE` 旧段再追加新段，按提交结果检查同码重叠。提交时仍有重叠则以 SQLSTATE `23P01` 失败，psycopg 报 `ExclusionViolation`，由 SQLAlchemy 封装为 `IntegrityError`。业务角色对投影只授 `SELECT`，业务写入只由 `market.trace_sync_segment_head` 以限定权限的函数所有者身份执行。具体角色能力未验证，见第 6 节。
- 完成凭据的 `completion_xid` 与成员的 `publish_xid` 均等于各自写入时的当前事务 ID，由 `BEFORE INSERT` 触发器校验。发布触发器同时要求存在同一 outbox 的完成行，且其 `completion_xid = NEW.publish_xid`。数据提交时刻按各成员 `write_xid` 核验。替换确认须先写文件确认事件。冻结成员与新增成员均锁同一 outbox，终结事务完成后拒绝追加成员。保留原请求、发送占项和文件锚点供复核。登记入口另核同一尝试的 `RESERVED → CHARGED → WIRE_ADMITTED → SETTLED`、实发成功结果和无未发释放，核请求日志复合主键与同证、页、出口槽一致。事件追加入口在尝试锁下验证前驱、绑定及互斥终态。`UNRESOLVED` 可追加一次，日后取得独立可核结果才可记最终结算或释放，拒绝跨尝试拼接、无证释放及替换 `SETTLED` 结果。两类占额投影的释放各自与相应事件原子提交，中断后只补尚未提交的已证部分。源 outbox／日志沿原生命周期，事件账保存可核身份。
- `upgrade` 的对象清单以本节 DDL 为准，包含 `btree_gist`、两张当前段头投影 `market.security_master_segment_head`、`market.security_board_segment_head`、两条同步触发器及其函数、三条单根索引和完成 XID 触发器及其函数。所有 `CREATE TABLE` 对象共用下方守卫清单。锁与 `EXISTS` 均在 `downgrade` 的同一事务。锁前按部署流程停依赖，锁内再确认无依赖读写、未启用。`EXISTS` 判断记录数是否大于零。守卫放行后先撤投影再撤其所引用的修订表，保留 `btree_gist`，不执行 `DROP EXTENSION`。当前草案无旧表新增列，后续若新增，继续把这些表纳入锁序，按列有业务值检查，且覆盖回填的值。迁移版本追踪仍用既有 `alembic_version`，守卫保护本单新增结构和业务历史。

```sql
LOCK TABLE market.daily_bars, app.daily_bars_outbox, app.pipeline_runs,
    ops.ingest_request_log, ops.mairui_egress_limits,
    market.securities, market.security_listing_status_history, market.security_risk_flag_history,
    market.master_snapshots, market.master_runs,
    market.trace_epoch, market.trace_commit_stamp,
    market.daily_bar_row_version, market.daily_bar_outbox_event,
    market.daily_bar_reservation_event, market.daily_bar_request,
    market.daily_bar_done_pending, market.daily_bar_pending_member,
    market.daily_bar_completion, market.daily_bar_replacement_anchor,
    market.daily_bar_replacement_file_event, market.daily_bar_publish_evidence,
    market.security_master_revision, market.security_board_revision,
    market.security_master_segment_head, market.security_board_segment_head
    IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM market.trace_epoch)
       OR EXISTS (SELECT 1 FROM market.trace_commit_stamp)
       OR EXISTS (SELECT 1 FROM market.daily_bar_row_version)
       OR EXISTS (SELECT 1 FROM market.daily_bar_outbox_event)
       OR EXISTS (SELECT 1 FROM market.daily_bar_reservation_event)
       OR EXISTS (SELECT 1 FROM market.daily_bar_request)
       OR EXISTS (SELECT 1 FROM market.daily_bar_done_pending)
       OR EXISTS (SELECT 1 FROM market.daily_bar_pending_member)
       OR EXISTS (SELECT 1 FROM market.daily_bar_completion)
       OR EXISTS (SELECT 1 FROM market.daily_bar_replacement_anchor)
       OR EXISTS (SELECT 1 FROM market.daily_bar_replacement_file_event)
       OR EXISTS (SELECT 1 FROM market.daily_bar_publish_evidence)
       OR EXISTS (SELECT 1 FROM market.security_master_revision)
       OR EXISTS (SELECT 1 FROM market.security_board_revision)
       OR EXISTS (SELECT 1 FROM market.security_master_segment_head)
       OR EXISTS (SELECT 1 FROM market.security_board_segment_head) THEN
        RAISE EXCEPTION 'traceability: retained records';
    END IF;
END;
$$;
```

### 按 as_of 与 D 选修订（只读）

`trace_visible_commit` 是拟实现的已核提交时点解析器，按第 1 节读取封存值或同部署世代的已核直读值。查询在栅栏快照内执行。查询前核范围内基线和当前物理快照可见修订的提交凭据，任一相关修订时点不可证时，受影响键待核，禁止静默退回旧版。`D` 是 `date`，`as_of` 是 `timestamptz`。下例中 `kind/code/key_part/segment` 唯一标记业务段。先取段头再过滤 D，避免新关闭段被排除后又选回原开放行。发布凭据另按相同提交可见性规则核验。

```sql
WITH versions(kind, code, key_part, segment, revision, valid_from, valid_to,
              write_xid, verified, payload) AS (
    SELECT 'daily', code, adj_type, trade_date::text, row_revision, valid_from, valid_to,
           write_xid, true, new_values
    FROM market.daily_bar_row_version WHERE trade_date = CAST(:d AS date)
    UNION ALL
    SELECT 'master', code, '', segment_id::text, revision, valid_from, valid_to,
           write_xid, verified, new_values FROM market.security_master_revision
    UNION ALL
    SELECT 'board', code, '', segment_id::text, revision, valid_from, valid_to,
           write_xid, verified, new_values FROM market.security_board_revision
), stamped AS (
    SELECT v.*, market.trace_visible_commit(write_xid) AS committed_at FROM versions v
), visible AS (
    SELECT * FROM stamped WHERE committed_at <= CAST(:as_of AS timestamptz)
), segment_heads AS (
    SELECT DISTINCT ON (kind, code, key_part, segment) * FROM visible
    ORDER BY kind, code, key_part, segment, committed_at DESC, revision DESC
), effective AS (
    SELECT * FROM segment_heads
    WHERE valid_from <= CAST(:d AS date)
      AND (valid_to IS NULL OR CAST(:d AS date) < valid_to)
), selected AS (
    SELECT DISTINCT ON (kind, code, key_part) * FROM effective
    ORDER BY kind, code, key_part, committed_at DESC, revision DESC
)
SELECT * FROM selected;
```

同段同事务按修订号决胜。严格读者额外检查段头的核验状态。对于 `verified=false` 的主数据或板块段头，若 D 在其现区间或该段最近已核前驱的区间内，将该代码标为待核，包括待核关闭把 D 移出有效期的情况。无已核前驱且无法证实名册覆盖时，整段范围待核。若 `effective` 中同业务键有多条跨段候选，保留最新版本用于诊断，该键标为覆盖冲突并告警。成员需在 D 有效且已提交，再凭 `row_revision` 查 `daily_bar_publish_evidence`，核对 `publish_xid` 提交时点以及前述请求、完成和文件审计证据。

### 巡检 SQL 草案（只读）

按日汇总。未封存列作待核，由隔离验收覆盖同值直读。补查待完成超期、正式行与归档头不符、原请求误配及文件审计锚点不符。既有 outbox 时刻早于对应正式行入库或提交凭据即报，旧数据缺提交证据时只报未证。

```sql
SELECT v.trade_date,
       count(*) FILTER (WHERE d.committed_at IS NULL OR pub.committed_at IS NULL
                              OR p.row_revision IS NULL) AS evidence_pending,
       count(*) FILTER (
           WHERE c.completed_at <= d.committed_at
              OR o.finished_at <= d.committed_at
              OR c.completed_at > pub.committed_at
              OR (c.outbox_id IS NOT NULL
                  AND end_tx.committed_at IS DISTINCT FROM c.data_committed_at)
              OR (v.new_values->>'fetched_at')::timestamptz > d.committed_at
              OR (c.outbox_id IS NOT NULL AND o.id IS NOT NULL
                  AND o.finished_at IS DISTINCT FROM c.completed_at)
       ) AS time_conflict,
       count(*) FILTER (
           WHERE p.row_revision IS NOT NULL AND
             (p.source IS DISTINCT FROM (v.new_values->>'source')
              OR p.replaced_source IS DISTINCT FROM
                 CASE WHEN (v.old_values->>'source') IS DISTINCT FROM
                           (v.new_values->>'source')
                      THEN v.old_values->>'source' END
              OR p.replacement_id IS DISTINCT FROM a.replacement_id)
       ) AS source_conflict
FROM market.daily_bar_pending_member m
JOIN market.daily_bar_row_version v USING (row_revision)
LEFT JOIN market.daily_bar_publish_evidence p
       ON p.outbox_id = m.outbox_id AND p.row_revision = m.row_revision
LEFT JOIN market.daily_bar_completion c ON c.outbox_id = m.outbox_id
LEFT JOIN market.daily_bar_replacement_anchor a ON a.row_revision = v.row_revision
LEFT JOIN market.trace_commit_stamp d ON d.tx_id = v.write_xid
LEFT JOIN market.trace_commit_stamp end_tx ON end_tx.tx_id = c.final_data_xid
LEFT JOIN market.trace_commit_stamp pub ON pub.tx_id = p.publish_xid
LEFT JOIN app.daily_bars_outbox o ON o.id = m.outbox_id
GROUP BY v.trade_date;
```

## 5. 入口及行为验收

**现状代码证据**

- 日线来源调用、写入及异常支路见 src/backend/app/ingest/daily_bars.py:535、src/backend/app/ingest/daily_bars.py:954–962、src/backend/app/marketdata/daily_bars.py:443–515、src/backend/app/marketdata/daily_bars.py:627–680、src/backend/app/marketdata/daily_bars.py:722–785。派单及消费者见 src/backend/app/marketdata/daily_bars_outbox.py:159、src/backend/app/ingest/daily_bars_consumer.py:1113–1152。
- N1 scan_n1 位于本地分支 origin/cli/IMPL-P0-A@8b3c6d58 的 src/backend/app/ingest/daily_bars_gapfill_production.py:70–160。主线现有公开扫描见 src/backend/app/marketdata/daily_bars_gaps.py:354、src/backend/app/marketdata/daily_bars_gaps.py:441；需求及终值边界见 docs/n0-evidence-source.md:146–170、docs/n0-evidence-source.md:204–240、docs/plans/auto-backfill.md:105。
- IMPL1 precheck、compare 与汇总退出判断见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:283–346、be/M1208-MR01-IMPL1@22b02510:src/backend/app/marketdata/close_comparison.py:100–122、be/M1208-MR01-IMPL1@22b02510:src/backend/app/marketdata/close_comparison.py:197–216、be/M1208-MR01-IMPL1@22b02510:src/backend/app/marketdata/close_comparison.py:306–371。产品口径见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:89–94、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:107–113。

### 写入点与审计清单（拟实施）

下表列出正常入口的既有投影及拟追加审计。投影可以按原业务更新。新增账只追加，受控写者取顶层事务 ID 和数据库入账时间，记录可核 ID、受控摘要和原因码。文件由原有交接写者按原权限受控保存。

| 写入点 | 表、文件及字段 | 写入时机与写者 |
| --- | --- | --- |
| 麦蕊日线采集 `fetch_mairui_daily_bars` → `upsert_daily_bars` | `ops.ingest_request_log` 的 `id/requested_at/dedup_key/licence_id/status/http_status/mairui_code/latency_ms/finished_at` 为既有生命周期投影。追加 `market.daily_bar_request` 的请求复合键、`attempt_id/outbox_id/code/source_licence_id/page_from/page_until/received_at/request_finished_at/receipt_digest/conversion_version`。`market.daily_bar_row_version` 的自然键、操作、修订链、有效期、`archived_baseline/old_values/new_values/write_xid/recorded_at`。`market.daily_bar_pending_member` 的 outbox、行版本和原请求键。 | transport 观察器按阶段写原日志。校验过的实发回执由采集写者在数据事务登记。正式表触发器随实际变更追加版本，`upsert_daily_bars` 按 `RETURNING` 写成员绑定。同值可留独立请求登记，沿用原行归属。数据回滚则同事务记录回滚，独立发送历史保留。 |
| outbox 入队 `enqueue/_enqueue` | `app.daily_bars_outbox` 的 `id/pipeline_run_id/idempotency_key/trade_date/batch_kind/batch_seq/source_licence_id/receipt_id/receipt_digest/status/created_at/finished_at/error_code`。`app.pipeline_runs` 的 `id/run_date/status/stats/error/started_at/finished_at`。追加 `market.daily_bar_outbox_event` 的 `event_id/outbox_id/pipeline_run_id/entrypoint=enqueue/phase/old_state/new_state/reason/write_xid/recorded_at`，状态含改变的范围和幂等键摘要。 | 入队写者随创建意图、拒绝后登记或缩窄既有范围的事务追加。只有运行记录时 `outbox_id` 为空。幂等重放无状态变化时增量为零。见 src/backend/app/marketdata/daily_bars_outbox.py:268–323、src/backend/app/marketdata/daily_bars_outbox.py:326–391。 |
| outbox 处理 `process` | 更新 outbox 的 `status/attempted_at/finished_at/error_code`、run 的 `status/stats/error/finished_at`，计划及占项字段见下一行。追加 `market.daily_bar_outbox_event`（`entrypoint=process`，阶段、前后状态、原因、时点、XID）、`market.daily_bar_done_pending`（`outbox_id/final_data_xid`）、`market.daily_bar_completion`（outbox、数据提交凭据、完成时刻、完成 XID）及 `market.daily_bar_publish_evidence`（行键、行版本、请求复合键、outbox、来源、替换锚点、发布 XID）。 | 消费者在各次状态变更的原事务写对应事件，覆盖开始、计划持久化、让出、阻断及最终状态。数据事务写待完成。终结写者在短事务写完成、成员发布及最终投影，同一事务关联事件。完成与发布 XID 各由触发器核对写入时的当前事务 ID。见 src/backend/app/ingest/daily_bars_consumer.py:287–315、src/backend/app/ingest/daily_bars_consumer.py:610–614、src/backend/app/ingest/daily_bars_consumer.py:1064–1067、src/backend/app/ingest/daily_bars_consumer.py:1113–1152。 |
| 占项／认领与未发释放 | 既有 `app.pipeline_runs.stats.plan/reserved/settled`、`app.daily_bars_outbox.attempted_at/status/error_code` 及 V11 `ops.mairui_egress_limits.scope/token/wire_charged/http_attempts/quota_units/last_quota_units/finished_at/paused_until`。追加 `market.daily_bar_reservation_event` 的 `attempt_id/event_kind/outbox_id/pipeline_run_id/source_licence_id/code/page_from/page_until/egress_slot_id/wire_charged/scope_changes/plan_position/reserved_before/reserved_after/attempted_at_before/attempted_at_after/request_id/requested_at/outcome/reason/evidence_ref/write_xid/recorded_at`。 | 出口写者在槽、扣账及共享结算事务追加对应事件，消费者在 `before_send` 和未发释放事务追加业务事件。外呼边界写 `WIRE_ADMITTED`，结算核实后写 `SETTLED`。明确未发或发送不明按第 2 节各自留痕。可变投影回减后仍可按 `attempt_id` 读原 `RESERVED` 与释放原因。 |
| outbox 恢复 `_resume`／本地终结恢复 | 写旧 outbox 的 `status/error_code/finished_at` 及 run 的 `status/error/stats/finished_at`（有变化时）。续单使用同一入队审计。追加 `market.daily_bar_outbox_event`（`entrypoint=recover`、前后状态、恢复原因，`new_state` 含原意图及续单标识或终结意图）。成功本地终结写同一套完成／发布凭据。 | 恢复写者在共享出口锁和原 outbox 行锁下提交。已结算意图幂等。原 `_resume` 对可证未尝试页另起合法续单，本地终结恢复只对账和补写结算。无状态变化零新增。不明占额按占项行留痕。`wake_delayed` 仅重建既有 Redis 延时唤醒，键由原意图参数定位，成员含日期、范围及许可归属标识，分值为唤醒时点，无 PG 审计新增。见 src/backend/app/ingest/daily_bars_consumer.py:1211–1237、src/backend/app/ingest/daily_bars_consumer.py:1264–1301、src/backend/app/ingest/daily_bars_consumer.py:1304–1381。 |
| `_replacement_audit`／审计文件交接 | 原 JSONL 的 `replacement_id/code/trade_date/adj_type/kind/field/existing_value/incoming_value/tolerance/existing_source/incoming_source/ts` 和 `replace_result`。追加 `market.daily_bar_replacement_anchor` 的 `row_revision/replacement_id/source/replaced_source`。追加 `market.daily_bar_replacement_file_event` 的 `event_id/outbox_id/replacement_id/row_revision/outcome/file_event_digest/reason/write_xid/recorded_at`。零差异时 JSONL 仍写一条 `kind="replaced_tdx_local_same"`、`field="*"` 的占位记录，结构化锚点与文件确认事件照写，三者使用同一 `replacement_id`。 | `upsert_daily_bars` 按原审计写入接口先追加逐字段差异或占位记录，实际替换同事务落锚点。交接写者在确认数据提交与对同文件追加成功结果、fsync 文件和目录后登记 `confirmed`。失败、回滚或提交不明另按可核结果追加事件。无已提交版本时 `row_revision` 留空。进程中断后恢复写者读原锚点及文件，核摘要后幂等封存，缺证保持隔离。见 `dd41f481:src/backend/app/marketdata/daily_bars.py:356–408`（`:400–408` 为占位返回）、src/backend/app/marketdata/daily_bars.py:749–785、src/backend/app/ingest/daily_reference_audit.py:94–131、src/backend/app/ingest/daily_reference_audit.py:152–215。 |
| 主数据 `merge_lists` | 更新 `market.securities` 的 `type/exchange/board/listing_status/list_date/delist_date/last_seen_on/missing_since/field_sources` 等受影响字段，状态期间走 `set_period`。追加 `market.security_master_revision` 的代码、段、区间、前驱、`old_values/new_values/reason/verified/source_snapshot_id/source_ref/master_run_id/write_xid/recorded_at`。`market.master_runs.stats/snapshot_ids/status` 保存汇总。 | 同步写者合并可用名单，兼容触发器随实际业务变动写待核段头，已验写者同事务补已核段头。相同的重复输入不添修订。见 src/backend/app/master/sync.py:417–429、src/backend/app/master/sync.py:477–504、src/backend/app/master/sync.py:569–586、src/backend/app/master/sync.py:903–909。 |
| 主数据 `merge_delists` | 写 `market.securities` 的 `listing_status/delist_date/field_sources` 等受影响字段，期间走 `set_period`。追加 `market.security_master_revision` 同前，原因区分摘牌和整理期。 | 同步写者接纳可核摘牌输入后同事务写，未采用的迟到来源不改变版本。见 src/backend/app/master/sync.py:591–606、src/backend/app/master/sync.py:639–679。 |
| 主数据 `set_period` | 既有 `market.security_listing_status_history` 或 `market.security_risk_flag_history` 的 `code/valid_from/valid_until/snapshot_id` 及 `listing_status/reason` 或 `risk_flag`。对追溯所涉状态变化追加 `market.security_master_revision`，字段同前。兼容投影变更归并到同一逻辑修订链。 | 同步期间写者变更投影时，跟踪写者同事务写对应段。跨日追加关闭及新区间，同日追加更正。见 src/backend/app/master/sync.py:297–335。 |
| 交易所及麦蕊名单快照 `take_snapshot/apply_delivery` | 写 `market.master_snapshots` 的 `id/source/trade_date/fetched_at/sha256/row_count/parse_status/reject_reason/raw_path`、`market.master_runs` 的 `id/trigger/started_at/finished_at/status/snapshot_ids/stats` 与受控原快照。接受后若变更上市状态，追加 `market.security_master_revision`，字段同前并关联快照和运行号。 | 快照与名单同步写者在读取并解析交付后登记接纳或拒绝。接受后的业务变动同事务走跟踪入口。拒绝仍留快照状态和运行账。见 src/backend/app/master/sync.py:208–269、src/backend/app/master/mairui_snapshot.py:173–224、src/backend/app/master/mairui_snapshot.py:224–307。 |
| 板块修订 | 既有 `market.securities.board`，追加 `market.security_board_revision` 的 `code/segment_id/revision/supersedes/operation/valid_from/valid_to/old_values/new_values/verified/source_snapshot_id/source_ref/master_run_id/reason/write_xid/recorded_at`。 | `merge_lists` 或受控板块更正触发跟踪写者，在同码锁下随主数据写入。已核发布需来源证明。兼容旧写方只产生待核段头。见 src/backend/app/master/sync.py:477–504。 |
| 主数据及板块修订的 `AFTER INSERT` | 更新 `market.security_master_segment_head`、`market.security_board_segment_head` 的 `code/segment_id/revision/valid_range`，仅供提交时的约束使用。 | `market.trace_sync_segment_head` 随每次修订追加在同事务同步对应的投影。 |
| 基线启用与提交时点封存 | 追加 `market.trace_epoch` 的 `singleton/baseline_days/baseline_ref/write_xid`，及 `market.trace_commit_stamp` 的 `tx_id/committed_at`。 | 受控启用者排尽旧事务并核名册基线后登记。后台封存写者在提交后核部署世代和原提交时钟，一笔事务只封一值。见第 1、3 节。 |
| `precheck` | 无审计记录写入。 | 只读 CLI 取栅栏快照，断言 `transaction_read_only=on`、`db_write_count=0`。 |
| `compare`（含 `fetch-once` 守卫分支） | 无审计记录写入。 | 离线 CLI 取栅栏快照，断言 `transaction_read_only=on`、`db_write_count=0`。守卫拒绝分支在无事务时断言 `db_write_count=0`、`send_count=0`。 |
| N1 `scan_n1` | 无审计记录写入。 | 扫描者取只读快照，断言 `transaction_read_only=on`、`db_write_count=0`。后续登记走独立 `enqueue`，临发走占项行。 |
| 迁移 `upgrade/downgrade` | 保持既有 `alembic_version.version_num`，实施发布记录记版本、执行角色、时点、检查结果。`PR-1` 新表含两张段头投影，升级后各表行数为零。占项等历史或段头投影非空时守卫拒绝降级。 | 迁移执行者持锁检查并在同一迁移事务变更版本。拒绝则事务回滚，失败结果记录在该次迁移执行记录。空库降级保留 `btree_gist`。行为回退保留既有表、审计历史及未决占额。 |

### 可执行验收断言

以下数据库用例均为**隔离 PG，本单不执行**。从正常入口到数据库提交、只读输出及出箱计数验最终行为；假 transport 仅替换最终外呼边界。证券夹具仅用 999991–999995（虚构代码，可带合适的市场后缀，按测试显式设层）。统计边界用合成聚合数，避免为凑分母增加证券夹具。依据 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:89–94、docs/plans/auto-backfill.md:94–96。

执行夹具在入口调用期间记录实际 SQL 写入尝试，涵盖所有连接和事务、DDL、`nextval` 及受控写函数。`db_write_count` 计发起的写入，包含失败、回滚、写后删除，确认捕获器能用隔离试写返回计数 1。读口对实际会话内执行 `SHOW transaction_read_only` 和 `SHOW transaction_isolation`，断言结果为 `on` 与 `repeatable read`。在同角色、同事务设置的独立负例执行 `INSERT`，断言 SQLSTATE `25006`。`send_count` 从假 transport 实际进入边界计数。各正例和负例独立重置计数，版本与审计行为从独立观察连接读已提交结果。

| 测试名／入口 | 可执行正例与负例（隔离 PG，本单不执行） |
| --- | --- |
| `test_upsert_audit_binding` | 999991 经 A/B 假回执走 `fetch_mairui_daily_bars`。实际写 B 后 `assert (R.request_id, R.attempt_id) == (B.request_id, B.attempt_id)`，`assert B.member.row_revision == B.version.row_revision`。B 提交前 `selected(D, as_of) == A.version`，B 提交后未发布 `eligible(D, as_of) == 0`，发布时等号可见。同值重发、旧 A 迟到、错许可、空响应及未命中 DML 逐项 `assert delta(versions, members, published) == (0, 0, 0)`，原归属恒等。首次更新未跟踪旧行时 `assert current.supersedes == baseline.row_revision and baseline.archived_baseline`，该基线的成员和发布数为零。数据事务回滚 `assert delta(requests, versions, members, pending) == (0, 0, 0, 0)`，已独立提交的预约与出口审计仍可查。盘中行跨收盘、次日补采分别断言首轮 `eligible == 0`。 |
| `test_enqueue_audit` | 调用 `enqueue`，`assert delta(outbox, runs, enqueue_events) == (1, 1, 1)`，`assert event.outbox_id == outbox.id and event.pipeline_run_id == run.id`，事件投影与同事务持久状态相等。幂等重放增量 `(0, 0, 0)`。缩窄成功 `assert delta(enqueue_events) == 1 and event.new_state == persisted_projection`。注入事务失败增量 `(0, 0, 0)`。 |
| `test_process_commit_visibility_audit` | 逐次暂停在数据提交前、数据提交后未终结、终结 SQL 已执行但未提交。独立观察与事后按各自固定时点重放均 `assert eligible(B) == 0`。同一终结事务内以 `SELECT pg_current_xact_id()` 取 `X`，提交后 `assert delta(completion, process_final_event, publish) == (1, 1, member_count)`，逐成员 `assert completion.completion_xid == publish.publish_xid == X`。若两项都误用数据事务的 XID，等式会在比对 `X` 时失败。旧 XID 的负例见下方。提交前 SSE 数为 0，提交后成功通知数为 1。终结回滚、审计文件未确认、提交时点缺证或倒序 `assert delta(completion, publish, success_sse) == (0, 0, 0)`。跨午夜 `assert eligible == 1` 须已满足同日发送窗。旧消费者看到隔离态 `assert delta(send_count) == 0`。 |
| `test_recover_audit_without_resend` | 终结前中断后并发恢复 `assert delta(recover_success_events, completion, send_count) == (1, 1, 0)`，其最终状态与原意图相等。重试三项增量为零。原 `_resume` 遇可证未尝试页，`assert delta(continuations, enqueue_events) == (1, 1)`。`wake_delayed` 重建唤醒，`assert wake_member == expected_intent and db_write_count == send_count == 0`。遇缺证或 HALT `assert delta(continuations, publications, send_count) == (0, 0, 0)`，HALT 前后状态相等。 |
| `test_claim_audit_and_release` | 999991 在租约内占项，`assert event.page == active_page and event.plan_position == original_position`，`assert event.reserved_after == run.stats['reserved'] and event.attempted_at_after == outbox.attempted_at`，槽事件 `egress_slot_id` 对应出口 `token`，扣账 `wire_charged is True`，每个 scope 的变化与投影一致，按 attempt 去重后计 1。实发成功后按 `(request_id, requested_at)` 由发布反查 `daily_bar_request.attempt_id`，断言与 `RESERVED/SETTLED` 全部同键同页同证。`preflight`、并发认领败方和占项写失败 `assert delta(RESERVED, send_count) == (0, 0)`，伪造跨尝试／错证绑定拒绝且发布增量为 0。 |
| `test_unsent_and_unresolved_audit` | 在业务占项后注入明确未发拒绝。另测 `CHARGED` 后发送门闩拒绝。`assert release.attempt_id == reserved.attempt_id and bool(release.evidence_ref)`，`assert persisted_reserve == original_reserve`，`assert delta(RELEASED_UNSENT, SLOT_RELEASED_UNSENT, send_count, publish) == (1, 1, 0, 0)`。首占释放时 `assert attempted_at is None`，有前序占项时原 `attempted_at` 保留。计费真未发分支核 `http_attempts/quota_units` 回到原值。未扣分支增量为零。重复释放增量全零。重启且发送不明时 `assert delta(UNRESOLVED, RELEASED_UNSENT, send_count) == (1, 0, 0)`、占额和范围保持，尝试伪造未发凭据应拒绝。 |
| `test_replacement_file_audit` | 999992 从 `tdx_local` 替换，`assert a.source == 'mairui' and a.replaced_source == 'tdx_local'`，`assert file_event.replacement_id == a.replacement_id == publish.replacement_id`，`assert file_event.file_event_digest == digest(committed_jsonl_result)`。零差异占位、增量和身份断言见下方。成功事件重放增量为零。错误锚点、伪来源或 fsync 失败 `assert delta(confirmed, publish) == (0, 0)` 且巡检异常计数大于零。明确回滚 `assert delta(rolled_back, anchor, publish) == (1, 0, 0)`。 |
| `test_master_list_and_delist_audit` | 999993 名单缺席及确认摘牌分别从 `merge_lists`、`merge_delists` 进入，`assert head.new_values['listing_status'] == expected_status`，`assert (head.source_snapshot_id, head.master_run_id, head.reason) == expected_origin`，并核 `old_values` 与同步前值一致。未采用的迟到旧名单、同值重放 `assert delta(verified_revision) == 0`。旧同步改投影时 `head.verified is False` 且同一旧 as_of 仍返回原分层及成员。 |
| `test_period_and_board_bitemporal` | 999993 同日更正、跨板、跨日回填和整段撤回分别走期间与板块入口。999991 从带闩的日线入口撤回与重建。三张修订表逐一核 `old_row == saved_old_row`，新关闭行 `supersedes == old_revision` 且 `valid_to < previous_end`（开放视为无穷），固定早期 as_of 的完整结果在更正前后相等。较晚 as_of 严格按 `valid_from <= D < valid_to`（开放无上界），在结束日选新段或缺证，整段撤回不会复活旧版。晚提交／同事务同有效期均取最后提交／最大同键号。坏前驱、跨键、非缩短、`UPDATE valid_to`／`DELETE`／`TRUNCATE` 逐项断言事务失败且旧行与关联相等。无提交凭据、最新待核关闭或来源冲突逐项断言 `classification == 'unverified'`，同一旧 as_of 的分层与成员保持。跨段约束和单根断言见下方。 |
| `test_master_snapshot_audit` | 999993 名单快照接纳与解析拒绝分别断言 `snapshot.sha256 == digest(fixture)`、`snapshot.id in run.snapshot_ids`、`snapshot.parse_status == expected_status`。接纳且有变化时 `revision.source_snapshot_id == snapshot.id`，拒绝时 `assert delta(verified_revision, board_revision) == (0, 0)`。无板块、有板块缺状态、非股票同裸码分别断言未知范围、保留层分母、可证消歧。 |
| `test_epoch_and_commit_stamp_audit` | 栅栏启用一次后 `assert delta(trace_epoch) == 1` 且覆盖和摘要等于输入。同 XID 封存两次 `assert delta(trace_commit_stamp) == 1 and sealed_at == independently_verified_commit_at`，封存前后同 as_of 读取结果相等。错世代、时钟不可证、封存冲突 `assert delta(successful_stamp) == 0 and strict_status == 'unverified'`。无基线或初次启用回滚无启用记录。 |
| `test_precheck_read_only` | 实际 CLI `assert read_only and repeatable_read and db_write_count == 0 and send_count == 0`，无审计记录写入。JSON、Markdown 与退出码对同一聚合一致，输出逐码记录数为零。旧 schema、跟踪关闭、不明名册、缺层或未知分层 `exit_code == 11`。四层及总数达登记门槛则为 0。用合成汇总分别断言 95% 临界值及 999/1,000 两侧结果。 |
| `test_compare_read_only` | offline `assert read_only and repeatable_read and db_write_count == 0 and send_count == 0`，无审计记录写入。固定 as_of 重放结果相等。缺必需参照、无合格批回执、旧／异证同码等量、错摘要、冲突回执及仅有 15:05 观察分别断言证据不足时 `exit_code == 11`，与有效差异并存仍返回 11。仅确认差异为 10，全层通过为 0。`fetch-once` `assert exit_code == 20 and db_write_count == 0 and send_count == 0`。 |
| `test_scan_n1_read_only` | 999994 经 N1 `scan_n1` `assert read_only and repeatable_read and db_write_count == 0 and send_count == 0 and enqueued == 0`，无审计记录写入。旧响应不选中，异证或缺追溯 `classification == 'unverified'`，断历时不存在跨缺口连段。同证晚日重收在其可见时点后可供 N1 使用。扫描后独立登记／临发：只有确认真缺才入队，定点复核已齐、缺证、闩停时 `assert delta(new_reservations, send_count) == (0, 0)`。见 docs/n0-evidence-source.md:169–190、docs/n0-evidence-source.md:218–240、docs/plans/auto-backfill.md:105。 |
| `test_other_writers_preserve_public_gate` | 许可绑定／改绑／回滚、TDX 导入／撤回、SE1、TB140/TB143 从各入口验，`assert target_dml_outside_upsert == 0`，改绑旧凭据不能提供新许可资格，撤回的空区间不复活早期版本，原正式表全行摘要保持兼容。用 999995 验指数或非股票消歧，指数和复权 `assert delta(unadjusted_sh_sz_publish) == 0`。京市缺确认、确认失效或虚构小样本 `assert delta(bj_target_rows) == 0`，真实 BJ 验收待 PR #182 契约合入。入口见本节现状、src/backend/app/cli/mairui_licence_bind.py:43、src/backend/app/cli/tdx_import.py:229、src/backend/app/cli/daily_bars_se1.py:293–299、src/backend/app/cli/tb143_day_load.py:108、src/backend/app/marketdata/bj_price_write.py:213–280、docs/threat-model.md:23–33。 |
| `test_migration_refuses_retained_audit` | 空库依次 `upgrade`、`downgrade`、`upgrade`，逐步断言 `alembic_version` 与对象、权限清单相等，既有 ORM、位置式写入、全行摘要路径正确。首升后 `assert all(count == 0 for count in new_table_counts)`。守卫清单每表分别留一条最小合法记录（需要外键时附依赖记录），再测新增列有值、已启用及仍有依赖，逐例 `assert downgrade_failed and version_after == version_before and rows_after == rows_before and relations_after == relations_before`。占项独立测账中已有 `RESERVED` 未结算、后来已释放、发送不明三态。关闭行为开关、处置在途后回退应用，分别断言原占项／释放历史与未决占额保持、**已有项** `send_count == 0`（含旧消费者恢复周期）、HALT 不变。见 docs/plans/auto-backfill.md:100、docs/plans/auto-backfill.md:103、docs/n0-evidence-source.md:123、docs/n0-evidence-source.md:130–133、tests/backend/unit/test_daily_bars_outbox_c2.py:327–360、scripts/offline/register_tdx_day.py:107–127。 |

#### `test_process_commit_visibility_audit` 的当前事务负例

- 隔离夹具先备齐其他发布外键、来源、数据版本和所需文件确认凭据，目标成员尚未发布。事务 T1 读取 `SELECT pg_current_xact_id()` 得 `X1`，写入 `completion_xid=X1` 的完成行并提交。另起顶层事务 T2，直接以隔离夹具向发布凭据表追加 `publish_xid=X1`，以便单独触发数据库校验。

  ```python
  with pytest.raises(DBAPIError) as e:
      insert_publish_evidence(publish_xid=X1)
  assert (e.value.orig.sqlstate, e.value.orig.diag.message_primary) == (
      "P0001", "traceability: inconsistent publication identity"
  )
  rollback()
  assert delta(publish) == 0
  ```

  若沿用 r2 只查存在同 XID 的完成行，或在后续事务从完成行抄旧 XID 并按该相等关系放行，`pytest.raises` 会失败，独立观察连接也会看到新增发布。若误用其他错误拒绝，SQLSTATE 与消息断言会失败。若先把发布写入独立事务再拒绝，回滚后的增量断言会失败。

- 复用 T1 凭据，另起事务读取自己的 XID 后写发布。

  ```python
  X2 = scalar("SELECT pg_current_xact_id()")
  with pytest.raises(DBAPIError, match="inconsistent publication identity"):
      insert_publish_evidence(publish_xid=X2)
  rollback()
  assert delta(publish) == 0
  ```

  若省去同 outbox 完成行的 XID 相等检查，INSERT 会通过，异常断言失败。若校验前独立提交发布记录，增量断言会失败。

- 使用另一条合法待完成记录，在当前事务伪填旧 `X1` 写完成凭据。

  ```python
  with pytest.raises(DBAPIError, match="inconsistent completion identity"):
      insert_completion(completion_xid=X1)
  rollback()
  assert delta(completion) == 0
  ```

  若漏装完成 XID 触发器，异常断言会失败。若先独立提交完成行再报错，增量断言会失败。

- 跨 outbox 负例。隔离夹具备齐 A 成员的其他发布凭据和 B 的完成行依赖，A 成员尚未发布。事务 T1 读取当前 `X1`，写入 outbox A 的 `completion_xid=X1` 完成行并提交。在 T2 开始前采集 A 的发布凭据 `publish_A` 的增量基线。另起事务 T2，写入另一个 outbox B 的完成行，再在同一事务用当前 `X2` 发布 A 的成员。

  ```python
  X2 = scalar("SELECT pg_current_xact_id()")
  insert_completion(outbox_id=B.id, completion_xid=X2)
  with pytest.raises(DBAPIError) as e:
      insert_publish_evidence(outbox_id=A.id, member=member_A, publish_xid=X2)
  assert (e.value.orig.sqlstate, e.value.orig.diag.message_primary) == (
      "P0001", "traceability: inconsistent publication identity"
  )
  rollback()
  assert delta(publish_A) == 0
  ```

  若发布触发器把完成行查找的 `WHERE c.outbox_id = NEW.outbox_id AND c.completion_xid = NEW.publish_xid` 写成 `WHERE c.completion_xid = NEW.publish_xid`，B 的完成行会以当前 `X2` 命中，A 成员的发布 INSERT 通过，`pytest.raises` 失败。

  - 一次性 PG 实跑（12-08 22:43 MST，PG 16.15 Timescale 2.31.0 镜像，本地一次性实例，已删；脚本与输出见 `reports/M1208-MR01-IMPL2.md` r4 节）。正确 DDL 下，T2 在同一事务用当前 `X2` 发布 A 的成员时被拒，`SQLSTATE=P0001`，message 为 `traceability: inconsistent publication identity`，回滚后 `delta(publish_A)=0`。错误实现漏掉发布触发器完成行查找的 `outbox_id` 过滤，同一用例 COMMIT 成功，`delta(publish_A)=1`，用例能区分两种实现。

#### `test_replacement_file_audit` 的零差异断言

用虚构 999992 经唯一写入口做同值替换，旧新值逐字段相同，`source` 从 `tdx_local` 换为 `mairui`。`jsonl_records(replacement_id)` 读取该 ID 下所有替换审计记录，保留以下五个字段，另行登记的 `replace_result` 不计入。按本次替换的自然键、版本和受控文件分别取得 `anchor`、原始 `jsonl` 记录与 `file_event`，再比较各自的 ID。

- `assert jsonl_records(replacement_id) == [{"kind": "replaced_tdx_local_same", "field": "*", "existing_value": None, "incoming_value": None, "tolerance": "0"}]`。删除 `return records or [...]` 的占位分支，或零差异只写锚点而跳过文件时，得到空列表，断言失败。
- `assert delta(replacement_anchor, replacement_file_event.filter_by(outcome='confirmed')) == (1, 1)`，其中 `replacement_file_event` 是事件查询。若零差异只写锚点而跳过文件及确认，得到 `(1, 0)`，断言失败。
- `assert anchor.replacement_id == jsonl.replacement_id == file_event.replacement_id`。若文件确认重新生成 ID，即使三处各写一条，身份断言仍会失败。

#### `test_period_and_board_bitemporal` 的约束断言

下列区间用例分别对主数据、板块的修订表及其投影运行，使用独立虚构夹具。设 `d1 < d2 < d3 < d4`。负例写入同码、不同 `segment_id` 的两个根 `FACT`，区间分别为 `[d1, d3)` 与 `[d2, d4)`。分别测试两行在同一事务追加，以及首段已提交后在新事务追加第二段。从被测事务开始前采增量基线，两个 INSERT 或第二个 INSERT 在 `commit()` 前执行完毕。

```python
with pytest.raises(IntegrityError) as e:
    commit()
assert e.value.orig.sqlstate == '23P01'
rollback()
assert delta(revision_rows, segment_head_rows) == (0, 0)
```

仅按 `(code, segment_id)` 找前驱而省略排除约束（r2 实现）会提交成功，`pytest.raises` 失败，重新观测也会发现两表有增量。若在提交时误报 `P0001`，SQLSTATE 断言失败。若将同一事务用例中的首段修订及投影提前提交，第二段回滚后仍多出首段，增量断言失败。若改为立即检查，第二段 INSERT 就会提前报错，无法进入提交断言。

- 边界调整正例以已提交的 `[d1, d3)` 为旧段。同一事务先 `CLOSE` 到 `d2`，再追加新区间 `[d2, d4)`。提交后 `assert head_ranges(code) == {old_segment: (d1, d2), new_segment: (d2, d4)}`。若把排除约束加在保留旧行的修订表上，合法提交会冲突，无法取得期望段头。`head_ranges` 只供测试核验已提交投影。
- 另在独立夹具按相反 SQL 顺序先插新区间、再追加 `CLOSE`，只用于检验延迟约束。提交后执行同一 `assert head_ranges(code) == {old_segment: (d1, d2), new_segment: (d2, d4)}`。若改为 `INITIALLY IMMEDIATE` 或不可延迟，首个 INSERT 因暂时重叠报错，合法最终状态无法提交。
- 整段关闭正例追加 `valid_to = valid_from = d1` 的 `CLOSE`，同码新段覆盖原 `[d1, d3)`。提交后 `assert (head_isempty(old_segment), head_range(new_segment)) == (True, (d1, d3))`。若把相等端点当成仍占一天，旧头的空区间断言失败，合法覆盖也可能在提交时被误拒。
- 同期异码正例以 999993、999994 追加上述两个重叠区间。提交后 `assert (head_range(first_segment), head_range(second_segment)) == ((d1, d3), (d2, d4))`。若排除键漏掉 `code`，合法提交会以 `23P01` 失败，无法取得这两个段头。
- 从 `pg_index` 与 `pg_attribute` 读取唯一性、键顺序及 `pg_get_expr` 规范化后的谓词。对日线以 `(code, trade_date, adj_type)`、对主数据及板块分别以 `(code, segment_id)` 为 `expected_columns`，逐表 `assert (True, expected_columns, "supersedes IS NULL") in index_specs(table)`，其中列名以字符串元组表示。若省掉单根索引、漏掉键列或取消谓词，目录断言失败。
- 开放上界重叠负例。对主数据、板块两张修订表分别运行，`table` 为当次修订表，事务开始前采集该表及其段头投影的增量基线。同码、不同 `segment_id` 的两个根 `FACT` 中，首段 `valid_from=d1` 且 `valid_to IS NULL`，投影区间为 `daterange(d1, NULL, '[)')`。第二段为 `[d3, d4)`，`d1 < d3 < d4`，与开放段重叠。同一事务内两个 INSERT 均须成功，提交时才报排除约束冲突（`ExclusionViolation`）。

  ```python
  insert_revision(table, code=code, segment_id=first_segment, operation="FACT",
                  valid_from=d1, valid_to=None)
  insert_revision(table, code=code, segment_id=second_segment, operation="FACT",
                  valid_from=d3, valid_to=d4)
  with pytest.raises(IntegrityError) as e:
      commit()
  assert e.value.orig.sqlstate == '23P01'
  rollback()
  assert delta(revision_rows, segment_head_rows) == (0, 0)
  ```

  若同步触发器 `market.trace_sync_segment_head` 把 `daterange(NEW.valid_from, NEW.valid_to, '[)')` 写成 `daterange(NEW.valid_from, COALESCE(NEW.valid_to, NEW.valid_from), '[)')`，开放段头会变成空区间，与后续段失去冲突，COMMIT 成功，`pytest.raises` 失败。

  - 一次性 PG 实跑（12-08 22:43 MST，PG 16.15 Timescale 2.31.0 镜像，本地一次性实例，已删；脚本与输出见 `reports/M1208-MR01-IMPL2.md` r4 节）。正确 DDL 下，主数据（约束 `security_master_no_cross_segment_overlap`）与板块（约束 `security_board_no_cross_segment_overlap`）均为两个 INSERT 成功，COMMIT 时 `SQLSTATE=23P01`，回滚后 `delta(revision,segment_head)=(0,0)`。错误实现让同步触发器用 `COALESCE(valid_to, valid_from)` 把开放上界写成空区间，两表均 COMMIT 成功，`delta(revision,segment_head)=(2,2)`，段头投影含 `'empty'`，用例能区分两种实现。

#### `test_migration_refuses_retained_audit` 的投影守卫断言

- 从升降级对象及守卫 SQL 取表名，`assert upgrade_tables == exists_tables and upgrade_tables <= locked_tables`。若漏把任一投影列入降级计数或锁清单，集合断言失败，所需外键夹具不会掩盖遗漏。
- 对两张投影逐一以业务角色核表权限，`assert set(effective_table_privileges(role, table)) == {'SELECT'}`。若保留了直接 `INSERT`、`UPDATE` 或 `TRUNCATE` 等授权，权限集合断言失败。
- 空库降级后 `assert extension_exists('btree_gist')`。若降级显式删除扩展，扩展存在性断言失败。

## 6. 未验证项与责任

**现状代码证据**

- 正式行情表缺时间版本，日志表仅写运维保留策略。现有预检参数来自未合入的总设计。见 src/backend/app/db/tables/market.py:366–390、src/backend/app/db/tables/ops.py:12–35、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:72–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:82–94。

**方案**

| 未验证项 | 核验方法及责任 |
| --- | --- |
| 下一可用号、实际部署 PG/Timescale 版本及正式 hypertable DDL 能力 | 后端在合入时静态核主线迁移头，随后于同版本隔离 PG 验单头、触发器、默认列、兼容 SQL、权限、升级和回退。运维从批准的环境清单提供版本。 |
| `btree_gist` 可用性、创建权限及延迟 `EXCLUDE` 的提交期开销 | DBA 在目标同版本隔离 PG 核扩展是否可安装、业务角色权限及触发器同步，运行边界调整、重叠回滚及批量追加夹具，测提交耗时和锁等待。 |
| IMPL1 `@22b02510` 引用行号 | 该提交未推送到远端，PR #900 头 `63cd815a6c90` 不含该提交。后端推送后由架构按固定提交逐条复核。 |
| track_commit_timestamp、XID 代际与留存、主库墙钟单调、故障切换及快照栅栏 | DBA 在同版本隔离 PG 验开/关、回卷/冻结及可封存窗口、时钟偏移、复制切换、慢提交、交错读写和连接归还；给出部署世代绑定。架构审核逻辑时点和快照规则。缺可证结果时严格读口保持关闭。 |
| 旧正式行同日真的采齐、请求日志实际留存、旧 api-247 原始回执是否可审以及新格式、摘要和转换版本 | 运维按已获批的只读路径取脱敏样本，以真实生产覆盖核查代替推算；后端用受控回执重放验证请求和摘要绑定，架构核封套、保留期、角色、历史源下线语义。无证不补造历史发布。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:70–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:110。 |
| 名册可验证的全量起点、适用日期、历史板块资料、混版跟踪完整性 | 主数据负责人以受控来源对照覆盖；后端以同日更正、异日回填、迟到、旧写方切回和无完整基线验证未知范围输出。 |
| 卡格式与默认覆盖率 0.95、总数 1,000 的实盘适用性，实际出口和卡授权是否就绪 | 总设计给的是预登记参数，见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:73–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:82–94。架构与编排者确认卡面、阈值、版本和授权，后端测统计边界，运维在另行批准前保持零外发。 |
| 结算负载、锁等待/批量封存参数、超期告警、归档容量与保留、用户数据处置和权限继承 | 未设生产取值。后端与 DBA 用隔离压测和角色测试核发布积压、锁顺序、降级争用及读查询计划；运维和编排者对照既有获批保留及数据处置流程，核退版演练。旧恢复/清理先确认不会重放或改变历史。 |
| 占项、出口槽、真实请求与文件交接的持久关联和恢复 | 后端在同版本隔离 PG 用本地假 transport 核事件顺序、允许的未发证明、并发、崩溃和回退。DBA 核锁顺序和角色授权。运维确认文件系统的 fsync 与保留策略。实际容量、停发可达性和证据留存未验证。 |
| N1 依赖分支实际合入版本、正式重收读口及证据来源 | 后端及 N1 负责人对照合入时入口和 docs/n0-evidence-source.md:233–240，隔离核同证重收、先前版本与缺证；编排者审核自动项的已有授权及 N0 缺证关闭。 |

## 7. 增删范围与复杂度

**现状代码证据**

- IMPL1 临时做法和三条已知限制见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:14–23、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:64–108、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:123–142；三项仍未修见 /workspace/team/reports/M1208-MR01-IMPL1.md:117–126。

**方案**

- 当前文档 PR 新增本方案，执行报告另置于团队报告目录。未来 PR-1 只加可独立验收的结构、不可变保护与回退守卫。PR-2 再接采集、结算、受控取证和读者，复用唯一写入口、fetch-once 的禁用守卫、既有按层纯判定及审计文件确认。按第 5 节通过后在 PR-2 删除 IMPL1 docstring 中 B1/B2/B4 三条已知限制，去掉 outbox 完成代理、按码先认领、按时间推定原始回执归属和当前板块/状态兜底，写明新入口实际读取的证据。
- 新增持久阶段用来区分数据已提交和完成事务已发布；一份稳定请求登记和行版本解决同码多批错配；主数据修订表保留跨时点分母。现有行情表、旧兼容投影及算法复用可控制迁移面。实现、针对性测试和独立复审同行为版本交付。两个 PR 以能独立验收和回退为划分依据。
