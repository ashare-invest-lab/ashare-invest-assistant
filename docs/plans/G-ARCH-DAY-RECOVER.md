# G-ARCH-DAY-RECOVER｜按交易日恢复漏采例行收盘（方案稿）

> 状态：草稿，待编排者验收。基线 origin/main=d7e0c686、#552 候选 1416beb7（r11e=f3e2804d 仅改测试）。估算与现场证据覆盖率未验证。

## A. 源码对照

| 能力 | #552 候选 `daily-bars-recover` | 主线 `daily-bars-backfill` | 方案判断 |
|---|---|---|---|
| 日期与日历 | CLI `main` 固定 `DAY=2026-11-30`，验证目标日开市，恢复窗口为一个交易日。主线已有同名 CLI，但只提供固定日预演。 | `main` 支持 `--start/--end`，按日历跳过休市日，每个开市日投递一个单日任务。另支持 `--years` 和指定结束交易日，调用 `backfill_window_days`。 | **可复用**日历覆盖、单日分页与日期校验。**需参数化**恢复 CLI 和 worker 的固定日期。 |
| 用户认定与目标冻结 | `targets` 通过 `ITEMS` 联查 outbox 与运行表，用 `routine` 认定原例行行，排除恢复行，只在恰有一个当前 `approved` 的原属用户时返回。冻结的是预演时 `daily_universe` 的有序代码和当前本人 `licence_id`。`digest` 绑定目标日、TAG 和冻结集合，`scope_matches` 在执行阶段复核。 | `_universe_size` 汇总全部当前获批用户。`--codes` 可限制代码，`--universe listed-sh-sz` 可选择沪深上市范围。CLI 消息无需绑定一个用户，也没有冻结摘要。 | **可复用** `routine`、`digest` 和发送前复核。**需参数化**显式用户选择。**缺失**漏建时的历史范围认定。 |
| 意图类型与幂等键 | CLI `main` 投 `daily_bars_recover`，`daily_bars_recover_task` 经 `_enqueue` 创建独立恢复意图，底层为 `backfill`、窗口 `1`。键为 `U:D:1:backfill:0:recover=d1-1130:approved=<批准时刻>`。无时戳的遗留键只有 `:recover=`，候选对遗留行停发。 | CLI `main` 投 `daily_bars_fetch`，麦蕊路径由 `daily_bars_fetch_task` 调 `_enqueue`。基本键为 `U:D:窗口:backfill:批序`，显式代码追加 `:codes=<摘要>`，listed 范围追加 `:universe=<范围>:d=<投递日>`。 | **可复用**事务内建 outbox 与运行记录、锁和去重。**需参数化**恢复 TAG，并让同一批准的重复 CLI 调用使用同一批准时刻。 |
| 授权 | `APPROVAL_FIELDS` 为 `approved_scope`、`frozen_targets`、`approved_on`、`max_calls`。CLI 比对摘要并传递上述字段。`approved_at` 单独放在消息信封，由 `_push`、`worker_tick`、`_enqueue`、`wake_delayed`／`delay` 保留。`_authorized` 在消费端比对收据、本人许可与用户状态。当前 CLI 每次以本次执行时钟生成 `approved_at`，未核实独立的人工批准记录。 | `main --apply` 仅触发入队。下游 `valid_grant`、`_authorized` 仍验证本人采集收据和许可。CLI 没有本次目标摘要、批准编号或人工批准金额式的调用数约束。 | **可复用**收据与许可校验、消息字段白名单。**缺失**可独立核验、可重复使用的本次批准身份。 |
| 请求上限 | `main` 检查拟请求数、`--max-calls` 和单批额度。`cap_available` 按 TAG 累计已预留次数，`process` 在共享单出网租约内逐页复核，未知账本保守拦截。`prior_attempts` 排除确定已发及送达不明的页。 | `main` 报估算量，执行端用 `batch_budget`／`daily_bars_batch_budget`／`fetch_mairui_daily_bars` 执行普通回填批额度。主线源码值为回填 2,000、例行 500。 | **可复用**单批额度、单出网租约和逐页预留。**需参数化**按目标日归属的累计账本；普通回填**缺失**本次恢复批准额度。 |
| 停批与时段 | `window_issue` 在执行日为开市日时允许北京时间 `[15:00,17:00) ∪ [17:45,22:45)`。源码对已知休市执行日还有更宽分支，日历未知会拒绝。`_cutoff` 按意图创建日 22:45 截止；`process`、`_intent_halted`、`_recovery_tag_stopped` 检查 STOP、双作用域闩、未决尝试与同 TAG 停批。103、429、503、网络错误或 `EgressDenied` 进入停批路径，持续硬闩仍按信号分类。 | `_default_trade_date` 和 `main` 对当天日期使用 17:45 门槛，`--apply` 另查开市日 17:00–17:45 与 22:45 最晚启动守卫。`delayed_until` 还有普通历史任务的保护窗。 | **可复用**停批、逐页复核和保护窗续接。**需参数化**恢复执行窗口，并按任务单统一为上述两个时段。 |

源码入口为 `app/cli/daily_bars_recover.py`、`app/cli/daily_bars_backfill.py`、`app/marketdata/daily_bars_recovery.py`、`app/marketdata/daily_bars_outbox.py`、`app/ingest/daily_bars_consumer.py` 和 `app/workers/jobs.py`。 [11-30 架构记录] · [11-30 调度台账]

## B. 任务单第 8 条｜漏建时如何核实历史范围

先检查 `D/U` 是否存在正常例行意图，以及是否留有完整目标清单。**原单可证明归属，`plan` 可证明其中页的计划或尝试，完整原范围需要独立证据。** 当天漏建时，建议以北京时间 `D 17:15` 作为名义取证时点，并展示原例行投递窗 `[17:15,17:30)`。如果默认账户、持仓或自选在该窗口内变化，而实际求值时刻无证据，受影响部分列「待核」。这个时点是方案约定，现场历史数据完整性未验证。

| 主线证据 | 表与字段 | 按日回溯能力 |
|---|---|---|
| 原例行意图与页账本 | `app.daily_bars_outbox` 的 `trade_date`、`user_id`、`batch_kind`、`window_trading_days`、`created_at`、`attempted_at`、`source_licence_id`、`pipeline_run_id`；`app.pipeline_runs` 的 `run_date`、`step`、`started_at`、`finished_at`、`status` 与 `stats.user_id/codes/codes_filter/plan/remaining/reserved/settled` | 能核实归属和留存的页。`stats.codes` 是计数，`remaining` 是尾部，`plan` 可跳过已就绪项。无完整清单时原范围「待核」。漏建时，按同用户同日及明确覆盖该日的历史页查重。 |
| 默认账户 | `app.accounts` 的 `id`、`user_id`、`created_at`、`archived_at`；`select_account` 按 `created_at,id` 选最早未归档账户 | 对留存记录可按取证时点重算。历史账户边界缺失或互相冲突时列「待核」。 |
| 券商持仓快照与导入批次 | `app.broker_position_snapshots` 的 `account_id`、`import_batch_id`、`as_of`、`created_at`、`version_no`；明细表 `app.broker_position_snapshot_items` 的 `snapshot_id`、`security_code`、`quantity`；`app.import_batches` 的 `user_id`、`account_id`、`kind`、`snapshot_as_of`、`committed_at`、`reverted_at`、`coverage_from/to/source` | 有条件。核对快照实际时点、提交时点、当时是否已回滚及完整性。`_commit_snapshot` 可使用推导时点，导入预览可能因 `IMPORT_SNAPSHOT_AS_OF_ASSUMED` 采用上传时刻。旧快照缺少后续完整流水、事后补传或只剩推定时点时列「待核」。 |
| 交易流水与持仓投影 | `app.trades` 的 `trade_date`、`traded_at`、`created_at`、`voided_at`、`replaces_trade_id`、`import_batch_id`；`app.opening_positions.as_of_date`；`app.account_events.occurred_on/import_batch_id`；`app.holdings.quantity/rebuilt_at/rebuild_batch_id` | 成交可区分业务日与当时可见性。期初持仓表无创建时间，账户事件表仅有业务日，`importing.pipeline.revert` 会物理删除该批账户事件。`_account` 有账本时读当前 `holdings`，无账本时取当前有效最新版快照。只有可证明完整的起点及可见流水才用 `replay`；当前投影、后补或回滚缺证均列「待核」。 |
| 自选与证券资格 | `app.watchlist_items.user_id/security_code/added_at/removed_at`；`market.security_listing_status_history.code/listing_status/valid_from/valid_until/recorded_at/snapshot_id`；`market.securities.type/list_date/delist_date` | 自选可按 `added_at ≤ T < removed_at` 回溯留存记录，删后重加有新行。证券资格核对当日有效区间和当时可见的主数据证据，缺失时列「待核」。`daily_universe` 当前直接读现行自选和上市状态。 |
| 建议、日报与产品快照 | `app.suggestions.user_id/security_code/created_at/valid_until/holding_context/snapshot_id`、`app.suggestion_user_actions.at`；`app.daily_reports.user_id/account_id/trade_date/generated_at/revision` 与 `app.daily_report_items.security_code/relation`；`app.data_snapshots.user_id/purpose/created_at/hash` | 可按日旁证。`owned_suggestions` 读取当前 `active` 状态，建议独有代码单列。日报由 `reports.service.build` 在其生成时点取数据，可交叉核对账户和关系，其完整性及与实际例行求值时点的等价性须验证。 |
| 许可、批准与审计 | `app.user_data_licence_status.id/user_id/status/status_changed_at/created_at/deleted_at/expires_on/paused_until`；`ops.data_licence_events.licence_id/user_id/event/from_status/to_status/at`；`app.account_reviews.user_id/action/admin_id/created_at`；`app.audit_logs.actor_id/action/target_type/target_id/detail/at`；`ops.ingest_request_log.licence_id/requested_at/dedup_key/status` | 可查留存的许可、账号审批和操作时点。`import.confirmed`、`import.reverted`、`trade.created`、`trade.corrected`、`trade.voided` 可旁证。请求日志有 30 天保留策略，单靠日志缺失无法证明零尝试。**`approved_on` 是恢复消息及 `stats.recovery` 的北京时间批准日，许可证表没有该列。** 现成的独立单日恢复批准记录未验证。 |

多用户时，`--user U` 明确选择一个用户。历史证据查询始终限定 `U`，账户、快照、日报和意图逐级验证归属。apply 再校验本次批准的 `U/D/许可 ID`、当前 `users.status='approved'`、`active_licence_id`、本人回执及其有效期。当天其他用户的证据即使更全，也不进入本次预演。批准记录或范围证据不足时，输出「待核」和原因；存在无法界定的持仓范围时挡住 apply，批准人若接受可证子集，须按「部分范围」单独批准，报告继续保留未核范围。

## C. 方案草稿｜逐条回应第 1–6 条

1. **单日、单用户、默认只读。** `daily-bars-recover --date D --user U` 保留 `--trade-date` 兼容别名。只接受日历明确开放、北京时间已收盘的一个交易日。预演使用只读一致性快照，输出范围、账本及收盘缺口，无相应队列或运行表写入。`--apply --approval-id A` 使用已由本人批准的记录，CLI 负责入队，实际采集仍由受控 consumer 完成。

2. **冻结范围与差异。** 有完整原日证据时展示「原范围／本次范围／新增／移除」。只有部分证据时展示「已证原项／本次可证项／待核项」，原集合或增减不可计算时直接标「未验证」。另列当前 `daily_universe` 相对可证历史范围的增减，供批准人识别事后变化。批准摘要绑定交易日、用户、本人许可 ID、排序去重的全量目标、取证时点及证据版本；缺口清单可随着有效收盘到达而缩小。账户、证据、冻结范围或许可发生实质变化时停发并请求重新批准。对已有业务行但本人不可读、停牌证据不足、BJ 默认拦截等情况，单列缺口与原因。

3. **授权、额度、停批及窗口。** 批准记录保存批准人、批准 ID、稳定 `approved_at`、北京 `approved_on`、目标日、用户、许可、范围摘要和调用上限。发布人身份由可信批准渠道校验，队列值仅用于关联和复核。执行统一采用北京时间 `[15:00,17:00) ∪ [17:45,22:45)`，校验执行日日历和批准有效期，并在消费及逐页发送前复核。17:00 保护窗能证明尚未发送的预留可释放，同一批准在 17:45 后只续未发尾部。上游停批须重新批准，累计仍按该目标日 TAG 扣已预留次数；缺账本即停。全局 STOP、双作用域 HALT 和未决尝试作用域沿用既有规则。当天 17:15 例行尚未到点时，CLOSE-RECON 标「待例行」，避免把正常等待误判成漏建。

4. **两天隔离示例。** 以下日期、用户和代码均为合成夹具，两天的恢复可在同一个假执行日 18:00 发起。页账本按 `U/D/代码及页日期` 判断，运行和批准按各自的目标日与 TAG 归属。

   | 合成目标日 | 批准与结果 |
   |---|---|
   | `2026-12-02`，`d1-20261202` | `U` 的批准 `A`，已发一页 `X`。重复执行 `A`、重复投递和延迟唤醒使用原 `approved_at`，命中同一意图，额外请求 0。若另有一页送达不明，新批准也只覆盖可证未发的尾部。 |
   | `2026-12-03`，`d1-20261203` | 同一 `U` 同样需要 `X`，批准 `B` 有独立摘要和额度。提交 `A` 会因目标日及 TAG 不符被拒。前日 `X` 的单日页无需计入本日去重。只有页账本明确覆盖本日的多日页才纳入查重；全局停采规则仍适用。 |

5. **识别 11-30 旧任务。** `tag_for(D)` 对 `2026-11-30` 返回 `d1-1130`，其余返回 `d1-YYYYMMDD`。联查 `outbox.trade_date`、`user_id`、`idempotency_key` 及 `pipeline_runs.stats.recovery.tag`，匹配 11-30 的旧键和带 `:approved=` 的候选键。该日沿用同一 TAG 和累计账本，保留候选旧摘要口径的识别能力。旧消息缺可信时戳或残留 `retry_at` 时停发，独立新批准仍查历史账本。原过期例行行和冻结日报保持原状。 [11-30 原范围记录]

6. **与 CLOSE-RECON 衔接。** 按报告建议在 17:40 首检、19:00 复检，使用 `U/D/检查时点` 标识结果，输出例行意图状态、应覆盖数、有效收盘、缺口原因、证据状态和预演引用。首检可发起人工审批，17:45 起进入后段执行窗口。主线 #556 已合入，`daily_bars_consumer.tick` 只对已建、未尝试且过期的例行意图发日志，保留为兜底。`daily_bars.close_recon` 仍是方案中的步骤，本地两条基线均未找到实现。候选 `bar_status` 与主线 `_daily_closes` 接受 `15:00 ≤ fetched_at ≤ 查询时点`，CLOSE-RECON 草稿采用严格 `>15:00`。首版建议同时输出「对账缺口」和「预演拟请求」，对 15:00 整点行明确报口径差异，日快照继续使用 `FINAL_AFTER=17:10` 和既有可见上界。回填时间使用实际采集时刻，复检按新查询时点更新缺口。生产采集、部署、解除停采、恢复出网和对外发送各走既有本人授权。新增行情写入只经 `upsert_daily_bars`，BJ 默认拦截，PR #182 §10 契约待合入。 [CLOSE-RECON 草稿] · [威胁模型]

## D. 任务单第 7 条｜拆分与验收

净增量含测试，为草案估算，未验证。每张 PR 限 800 行。执行相关 PR 以 #552 的独立评审和交付完成为前提。

| PR | 责任席与拟改文件 | 估算与隔离验收 |
|---|---|---|
| 1. 任意单日的只读预演 | 后端、测试。`app/cli/daily_bars_recover.py`、`app/cli/__main__.py`、`app/marketdata/daily_bars_recovery.py`、`tests/backend/unit/test_daily_bars_recover_plan.py`，附 `docs/plans/G-ARCH-DAY-RECOVER.md` | 约 250–400 行。测交易日、休市、日历缺失、未来日期、两用户、旧 TAG、收盘边界，断言 Redis、业务写入和 HTTP 都为零。可回退预演入口。 |
| 2. 漏建历史取证 | 后端、测试。新增 `app/marketdata/daily_bars_recovery_evidence.py` 和对应单测文件，接入只读预演 | 约 400–650 行。测快照晚提交、回滚删除事件、缺期初时戳、自选删后重加、历史主数据缺口、两用户数据隔离、仅建议存在、原 `plan` 非全集。可独立回退到漏建「待核」，缺取证能力时执行拒绝。 |
| 3. 人工批准与通用执行 | 后端、测试、运维。`app/cli/daily_bars_recover.py`、`app/marketdata/daily_bars{,_recovery,_outbox}.py`、`app/ingest/daily_bars_{consumer,schedule}.py`、`app/workers/jobs.py`；如批准记录需新表，加迁移和对应清理规则；更新 `test_daily_bars_recover_552*.py`、`deploy/runbooks/ingest-halt.md` | 约 600–790 行，超估即拆批准记录与执行。用假时钟、假许可、假 Redis、假 transport 测同批准并发、跨日、双闩、103/429/503、网络、`EgressDenied`、窗口内外、遗留行、逐页扣额、BJ 和唯一写入口。回退前冻结新入口并隔离相应队列、延迟消息和 outbox，包含 `RESUME_PENDING`，在隔离环境验证旧 worker 发送 0 次。 |
| 4. 对账引用与展示 | 后端、测试、运维。拟加 `app/marketdata/daily_bars_close_recon.py`，接入 `app/workers/jobs.py`、`app/licences/ingest_status.py` 和专项测试。前端席复用管理看板 `AdminIngestPage.tsx` 的 `alerts[]`，有展示缺口再单拆 | 约 200–350 行。测首检／复检去重、漏建和已建未采、同用户同日、15:00 整点差异、缺口收敛，以及恢复入队、行情写入、HTTP、HALT 变化全为零。停用对账即可独立回退，人工预演入口可继续使用。 |

## E. 裁定（编排者 2026-12-01 08:29）

1. **批准记录载体**：优先复用 #552 已有的批准载体（`APPROVAL_FIELDS` 与消息信封 `approved_at`）；仅当装不下必要字段（批准人、批准 ID、稳定 `approved_at`、`approved_on`、目标日、用户、许可、范围摘要、调用上限）时才新建表，新表及迁移单独成 PR（插在 §D 的 PR 2 与 PR 3 之间）。
2. **收盘有效口径**：本方案所有新代码一律用严格 `fetched_at > 15:00`。主线 `bar_status` 与 `_daily_closes` 本单不动；预演把 15:00 整点的行列为「口径差异」单独展示。统一主线口径另起小单。
3. **漏建取证名义时点**：`D 17:15` 标「约定，未验证」；测试用合成交易日核对该时点前后账户、持仓、自选变化落入「待核」。
4. **部分范围**：默认不允许，证据不全即挡 apply。批准人看过差异后可单独批准可证子集（独立批准 ID、独立摘要，报告保留未核范围）；此例外**待总管理员确认**，确认前 PR 3 只实现默认拒绝。

## F. 幂等补充（#552 合入后演练，2026-12-01）

#552 现状：CLI 每次以执行时钟生成 `approved_at` 并拼入幂等键，同参 apply 每次新建恢复意图；外发靠 TAG 累计账本不多发，但软停后同参重跑即可续发尾部，「重试」与「新批准」不可区分。本方案据此要求（PR 3 验收项）：
1. `approved_at`、批准 ID 只取自持久批准记录（§E-1 载体），同一批准任意次 apply、重投、次日重跑均命中同一意图，额外请求 0、额外意图 0。
2. 同 `U/D/TAG` 存在未终结恢复意图时，新 apply 原子拒绝（`refused: recovery_in_flight`，名称未验证）。
3. 上游软停后续发必须引用新的独立批准记录；旧批准一律 `refused`。
4. worker 对被跨日闸或批准不符挡下的消息返回 `blocked` 而非 `ok`。
5. **累计账本与历次批准透明**（编排者 2026-12-01 09:00）：预演输出与批准消息都列出该 `U/D/TAG` 的累计已预留调用数（含送达不明）、已结算数，以及历次批准（批准 ID、`approved_at`、批准人、`max_calls`、范围摘要、结局）。`max_calls` 语义为**该 TAG 的累计上限**（与 #552 `cap_available` 一致：可发 = 新上限 − 累计已预留）；新批准可以抬高上限，但须在批准消息中并列显示「原上限 → 新上限、累计已用、本次最多可发」，不得静默重置累计。
测试：同批准并发两次 apply、软停后同参重跑被拒、新批准仅发未预留尾部、次日同参重跑被拒、预演与批准消息含累计调用与历次批准、抬高上限后只多发差额。
