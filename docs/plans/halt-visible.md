# T-M1207-HALT-VISIBLE · 麦蕊停采的首页提示、就绪观测与恢复条件

## 1. 目标与范围

普通登录用户打开 8080 首页就能知道哪些麦蕊采集已暂停。值守人员可以从就绪接口同时读到服务就绪状态和麦蕊停采信号。出口重新满足条件后，常驻采集进程可以在既有授权内继续例行工作，并把错过的沪深不复权日线交给同一套补缺调度。**HALT 永不自动清除。路由修好、计时届满、进程重启或横幅消失，都不能授权一次发送。**

这是基于 `origin/main@17df6009` 的文档草稿。第 2 节为已核实的基线与现场记录，第 3 至 9 节为拟议契约、实施条件和待验收项。横幅按实际影响域覆盖实时、分时及日线；补历史缺口首期限本人获批的沪深日线。实时与分时可在各自正常窗口、授权和门闩下继续采集；缺失的历史快照、分钟和全市场日线须分别核定可重建性、归属和范围。

生产操作的授权口径以团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 14 行、第 996-998 行为准。

| 可由编排者代批的事项 | 须用户本人批准的事项 |
| --- | --- |
| t1119/t1120 核定范围内的全市场麦蕊补全、真调麦蕊、#639 已批升级、按卡清闩和冻结、`--apply` 续批；国内服务器生产部署（先备份、可回滚，团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 247 行「11-16 05:44 MST 红线审批委托」）。由编排者登记范围、固定版本、唯一运维出口、限额、闩与回退条件，依既有授权执行，无须再次向本人索批。 | 删除用户数据、花钱、以用户名义对外发送、恢复外网出口、启用策略，以及超出本人已批范围或条件的扩权。 |

`docs/threat-model.md`「硬红线」是更保守的基线，二者不一致处以团队规则为准，威胁模型另单对齐。**HALT 永不自动清除。** 人工清除按上表批准，并按 §5 核验清闩凭据。

## 2. 现状

**现场与基线。** 只读诊断针对较早的运行树 `ed5c4060`。12 月 5 日起出口走 VPN，共享闩记录人工 `operator_hold`，日线域另有 `upstream_hard_stop`。12 月 7 日例行任务按时登记，出箱记录为 `halted/halt_present`，请求日志为 `dropped`，未实际发送。Windows 主机随后修好路由，预检通过时三份现行标记仍在，心跳报 `mairui_halt=all`，ready 仍报 `ingest=ok`。现场报告未用管理员会话实看页面。出处为 `/workspace/team/reports/T-M1207-8080-STALE.md`「根因（路由已修）」「为什么 8080 上看不到停采告警」。以下代码引用中 `app/` 相对 `src/backend/`，`前端/` 相对 `src/frontend/src/`。

### 停采如何形成与解除

| 证据 | 基线行为及出处 |
| --- | --- |
| 文件闩及作用域 | ingest 独占卷目录 `/run/aia/state/halt/`。共享 `mairui-daily.HALTED` 优先，覆盖麦蕊单出口；`mairui-daily-bars.HALTED` 为历史日线域；`mairui-daily-bars-routine.HALTED` 为例行日线和分时域，亦约束自动补缺、多日回补。另有独立人工 STOP，取自后端 `probes/results/STOP`。只有确切的现行文件名参与心跳判断。见 `app/ingest/daily_lists.py:HALT`、`app/ingest/daily_lists.py:STOP`、`app/ingest/daily_bars.py:HALT`、`app/ingest/daily_bars.py:ROUTINE_HALT`、`app/ingest/egress.py:mairui_get`、`app/ingest/daily_bars_gapfill.py:GapfillInputs.held`、`deploy/compose/docker-compose.yml:volumes.ingest_state`。 |
| 写闩 | 现场共享闩的 `operator_hold` 是操作方要求物理直连的人工停发。程序可因上游硬停或状态持久化失败留下闩。出口和日线的文件写入均独占创建并同步到盘，已有文件视为已设闩；日线消费者可在原事务回滚后独立留闩、终结出箱项。`upstream_hard_stop` 是硬停，即使起因是网络异常也须人工处理。见 `app/ingest/egress.py:_write_halt`、`app/ingest/egress.py:_halt_or_die`、`app/ingest/egress.py:HALT_HARD`、`app/ingest/daily_bars.py:persist_halt`、`app/ingest/daily_bars_consumer.py:process`。 |
| 数据库闩 | 日线关联 `app.daily_bars_outbox` 与 `app.pipeline_runs`。硬闩为 `status=halted`，或 `failed` 且运行账有 `recovery_hard_halt=true`、原因非 `daily_bars_halt_cleared`。已尝试且仍 pending/running 的不确定项按域阻塞；只有已证明结算的受支持续段才有特例。恢复、多日及自动项还核另一域。换卷或删文件不会改变库中证据。名单链另查运行记录中的 `upstream_halted`。见 `app/ingest/daily_bars_consumer.py:HALTED`、`app/ingest/daily_bars_consumer.py:UNCERTAIN`、`app/ingest/daily_bars_consumer.py:_held_plan`、`app/ingest/daily_bars_consumer.py:_intent_halted`、`app/master/daily_delivery.py:upstream_halted`。 |
| 人工清除与冻结 | 现行 runbook 记载，本人确认后，授权运维按实际范围核库侧停发、人工处理对应文件。见 `deploy/runbooks/ingest-halt.md`「换机 / 重建语义」「解除停机标志」。本计划的清闩批准口径见 §1。日线库闩另走维护 CLI，核批准号、域、目标 ID、STOP/分域文件、出口租约、预期冻结数。维护函数将目标置为 `failed/daily_bars_halt_cleared`，冻结事务时点之前、跨所有人的 pending、尚未尝试的旧 backfill 为 `failed/daily_bars_halt_clear_frozen`，记审计。CLI 复核目标及可见的待发、运行、待续批，条件不符回滚。幂等重试不重授权限。解冻指定旧批和重挂库闩是独立人工动作；文件流程与维护函数各自只覆盖相应范围。见 `app/cli/daily_bars_halt_clear.py:main`、`app/cli/daily_bars_halt_clear.py:_check_clear`、`src/backend/migrations/versions/0046_halt_clear_maint_entry.py:upgrade`（执行权授予 `aia_maint`，从 PUBLIC、API、ingest 收回）。 |

### 心跳、首页与健康检查

| 入口 | 读取的事实及出处 |
| --- | --- |
| ingest 心跳 | 只查文件是否存在，先共享再分域。可选字段 `mairui_halt` 只取 `all`、`history`、`routine`、`history_and_routine`；无文件或观察抛错时省略。它没有库闩、暂停原因或清闩审计的证明能力。默认每 15 秒写 `ingest:heartbeat`，TTL 600 秒，超 120 秒为旧心跳，以实际配置为准。见 `app/workers/ingest.py:_mairui_halt_scope`、`app/workers/ingest.py:heartbeat_payload`、`app/workers/ingest.py:write_heartbeat`、`config/ingest.yaml:heartbeat`。 |
| 管理页 | `/admin/ingest` 由管理守卫保护，前端以 `GET /api/v1/admin/ingest/status` 轮询。普通账号和匿名请求均为 404；返回含许可、预算、队列等管理信息。心跳状态须为 ok、`leader` 严格为 true、整数时间不在未来、范围在白名单内，才产生唯一一条 critical `mairui.halted` 与对应固定文案。全局 PAUSE 把心跳判为 paused，也就抑制该告警。见 `前端/app/AdminGate.tsx:AdminGate`、`前端/api/adminQueries.ts:useAdminIngestStatus`、`app/auth/deps.py:current_admin`、`app/api/v1/admin.py:get_ingest_status`、`app/licences/ingest_status.py:_heartbeat`、`app/licences/ingest_status.py:_halt_alerts`、`app/licences/ingest_status.py:_HALT_MESSAGES`、`docs/api-contract.md` §7.9。 |
| 8080 首页 | nginx 默认绑定本机 8080。`/` 在 AppShell 内跳转 `/today`。「今日关注」读 `GET /api/v1/today`；外壳读 `GET /api/v1/me`，LicenceBanner 只看 `data_licence_status`。not_set、invalid、expired、quota_exceeded、ip_limited、paused_by_admin 有提示，active 没有证书横幅。管理员菜单按角色展示，普通用户不会从这条链收到停采告警。见 `deploy/compose/docker-compose.yml:services.nginx.ports`、`前端/app/routes.tsx:routes`、`前端/components/AppShell.tsx:Shell`、`前端/components/LicenceBanner.tsx:LicenceBanner`、`前端/i18n/licenceLabels.ts:LICENCE_UNAVAILABLE`、`前端/api/queries.ts:useMe`、`前端/api/queries.ts:useToday`、`前端/pages/today/TodayPage.tsx:TodayPage`。 |
| 就绪与别名 | §7.10 的匿名 `GET /api/v1/health/ready` 和 `GET /api/v1/health` 共用实现。正文含 `status, db, redis, ingest, checked_at, version`；检查时间为北京时区、秒精度。并行查 DB 与 Redis；Redis 不可读时 ingest=unknown，否则依次判暂停键存在为 paused、心跳缺失/非法整数 ts/过旧为 stale，其余 ok。该判定只用 ts，不拒绝未来时间。依赖任一 error → 503/down（健康结构）；依赖均 ok → 200，ingest 非 ok 为 degraded，否则 ok。当前未返回麦蕊范围。见 `app/api/v1/health.py:ReadyResponse`、`app/api/v1/health.py:check_redis_and_ingest`、`app/api/v1/health.py:ingest_state`、`app/api/v1/health.py:overall_status`、`app/api/v1/health.py:_ready`、`app/api/v1/health.py:health_alias`、`docs/api-contract.md` §7.10。 |
| 谁用探针 | §7.10 把 ready 定位为就绪/监控，现场诊断直接读取它。Compose 的 API 探 `/api/v1/health/live`，nginx 探根路径 `/health/live`（反代 API live）；`/healthz` 由 nginx 自答。ingest、beat、worker 和 signal-rt 用各自进程的存活文件。部署等待常驻服务 healthy，收尾脚本探首页、登录和 live 并查容器状态。上述仓内路径均未将 ready 正文作为重启条件。见 `deploy/compose/docker-compose.yml:services.api.healthcheck`、`deploy/compose/docker-compose.yml:services.nginx.healthcheck`、`deploy/nginx/nginx.conf` 的 `location = /health/live` 与 `location = /healthz`、`app/api/v1/health.py:health_live`、`app/workers/healthcheck.py:main`、`deploy/scripts/wrapup/start-stack.sh:up_one`、`deploy/scripts/closeout.sh:check_http`、`deploy/scripts/closeout.sh:check_services`。 |

### 非 HALT 暂停与漏采后的调度

- **人工暂停。** Redis 的 `ingest:paused` 按键的存在性挡采，读取心跳仍可用。证书另有 `paused_by_admin` 和管理员暂停记录，恢复有独立管理入口。仓内未找到名为 PAUSED 的宿主值守标记；若宿主另有此类标记，其生产者、生命周期及是否支持计时**未验证**，不据此建立自动解停规则。见 `app/api/v1/health.py:ingest_state`、`app/workers/ingest.py:write_heartbeat`、`app/ingest/egress.py:_check_operator_pause`、`app/licences/service.py:is_held`、`app/api/v1/data_licence.py:resume_licence`。
- **有截止的等待。** 证书状态机处理 IP 限制、配额、退避和用户升级期限；日线还读 `retry_at`。共享出口在 PostgreSQL 的 provider 行读 `paused_until`，预约残留也会触发保护期。到期只使重新检查成为可能。见 `app/ingest/state.py:LicenceState.tick`、`app/ingest/state.py:LicenceState.allows`、`app/ingest/egress.py:_persist_pause`、`app/ingest/daily_bars_consumer.py:_pause`、`app/ingest/egress_limiter.py:pause`、`app/ingest/egress_limiter.py:reserve`、`app/ingest/egress_limiter.py:settle`。
- **路由保护。** 现场报告「路由与 APPLY」记载既有 Windows 只读预检 `MAIRUI-DIRECT-1205.ps1 -Mode Preview`，报告 `physical_route`、`docker_vpn_block`、`current_interface`，由主机路由选择交叉核对。进程内另有套接字保护、单出口租约和发送前复查。基线没有核实到将 Windows 预检结果持续送入 ingest 的生产读口；代码回调 `preflight` 在日线消费者中复查预约条件，本身无法证明主机物理路由。见 `app/ingest/netguard.py:_bind`、`app/ingest/egress.py:mairui_get`、`app/ingest/daily_bars_consumer.py:process`。
- **谁会补。** 北京开市日 17:15 由 beat 排例行、worker 分派、日线任务登记持久出箱。消费者只选 pending/running；专用接续只选已结算流程支持的标记，例如 done/failed 且 `daily_bars_resume_pending`。已有收盘组、历史接续订单和上市池补批均受原任务范围约束。个人补缺有扫描、分类及入队代码，生产心跳调用日线 tick 时未装配 `gapfill`。**清闩后，12 月 7 日那条 halted 例行项不会自动重放；维护清除后的 failed 项也不会变成 pending。** 后续新交易日可走正常例行，旧日要另按缺口取得新工作。见 `app/workers/jobs.py:slot_jobs`、`app/workers/jobs.py:DAILY_BARS_FETCH_TIME`、`app/workers/jobs.py:beat_slots`、`app/workers/jobs.py:worker_tick`、`app/marketdata/daily_bars.py:daily_bars_fetch_task`、`app/marketdata/daily_bars_outbox.py:enqueue`、`app/workers/ingest.py:write_heartbeat`、`app/ingest/daily_bars_consumer.py:next_daily_work`、`app/ingest/daily_bars_consumer.py:_resume`、`app/ingest/daily_bars_consumer.py:tick`、`app/ingest/daily_market_close.py:advance`、`app/ingest/daily_history_continuation.py:advance`、`app/ingest/daily_bars_gapfill.py:enqueue_gaps`。

## 3. 接口契约

**拟议选择。** ready 只加观测字段；保留现有心跳枚举、总体状态和 HTTP 判定。普通用户使用独立的只读接口；不放宽管理员接口权限。所有读口共用服务端对同一份 Redis 心跳的判读，API 无需挂载停采卷、查出口限速表或持有维护权限。下述新字段和取值均为提案。普通用户读口定为 `GET /api/v1/ingest/status`（待实现）。

**字段口径。** 拟新增响应字段 `mairui_halt`。可信主心跳报告的四个范围原样返回。可信主心跳省略该键时返回 `unreported`，含义仅为“本次未报告文件停采”，也涵盖旧采集端和文件观察失败。Redis 读取失败、心跳缺失/失鲜/未来、leader 非 true、范围类型或值非法、全局 PAUSE 时返回 `unknown`。使用当前配置的心跳鲜度，边界与 §7.9 相同。两个新增观测值只用于对外投影，不写回心跳。即使返回 `unreported`，DB 硬闩仍可生效。

| 受影响入口 | 拟议契约及该入口的验收 |
| --- | --- |
| `GET /api/v1/health/ready`（匿名，§7.10） | 在六个既有字段上增加上述必填字段。用同一虚构心跳依次测四个范围：依赖均好时仍为 200、status=ok、ingest=ok，新字段明确报范围。旧端省略键 → unreported；未来/非主/坏范围 → unknown；过期 → 200/degraded/stale，PAUSE → 200/degraded/paused。DB 单独失败 → 503/down，仍可带可信 Redis 范围；Redis 失败 → 503/down、ingest 与新字段均 unknown。503 正文也须通过健康模型校验。 |
| `GET /api/v1/health`（匿名别名，§7.10） | 与 ready 走同一序列化路径。以固定时钟分别请求两个真实路由，逐字段、逐状态码比对正常、单域 HALT、PAUSE 和依赖失败，核查 checked_at 的时区和精度。 |
| 新增 `GET /api/v1/ingest/status`（登录只读） | 用 `app/auth/deps.py:current_auth`。成功体仅含 `mairui_halt` 与 `alert`；四个有效范围返回固定 `{key: "mairui.halted", level: "critical", message: 对应范围文案}`，其余 `alert=null`。响应使用 `Cache-Control: no-store`。逐一验普通 approved 用户、管理员均 200，匿名/失效会话 401、有效会话但账号未获准 403；鉴权成功后仅观测读取失败可返回 200/unknown，鉴权依赖故障仍走原鉴权失败路径。递归校验字段白名单和原文案；禁止返回账户、证书、配额、主机、IP、文件路径或内容、时间戳、运维理由、原始心跳。并发和重复 GET 均零入队、零外呼。 |
| 8080 `/` → `/today` 与直接访问 `/today` | 登录后在 AppShell 读取普通接口，与证书横幅并列，以可访问的状态提示展示服务端文案；页面在前台时刷新，切回窗口立即重取。验普通用户、active 证书、共享闩和三个分域均可见；两个告警同时成立时都可读。下一可信心跳未报告时撤去停采提示；unknown 或读失败显示“采集状态暂无法确认”，不显示“已恢复”。切换账号或退出时丢弃旧结果；首页继续使用原数据日期。抓取请求确认没有访问管理 GET、没有恢复按钮。具体轮询频率**未验证**。 |
| `GET /api/v1/admin/ingest/status`、页面 `/admin/ingest`（§7.9 联动回归） | 使用同一范围判读，保留管理鉴权和 `heartbeat` 判定。分别验匿名与普通用户调用 GET 为 404、页面显示 404；管理员逐域收到与普通 GET 同文案的一条 critical，排序在同级 master 告警前；PAUSE、过期、非法值以及清除后下一可信心跳均无此键。A2 的独立投影另按 §8 验。 |
| `GET /api/v1/health/live`、nginx `/health/live`、`/healthz` 与部署等待 | 逐项回归：API live 恒 200 且不查依赖；nginx live 转发该结果，上游停止时转发失败；nginx 自答端点在网关存活时仍 200。仅置 HALT 时，两容器原有探针通过，部署的 healthy 等待和 live 冒烟通过，无停采导致的重启。观测故障按 ready 正文告警。 |

实现时同步修订 `docs/api-contract.md` §7.9「不改变 /health/ready」为“停采仅投影到专用字段”，并在 §7.10 记录两个就绪入口的 200/503 结构，在普通用户 API 章节登记新路由。同步检查 OpenAPI、前端类型和模拟响应。公开的 ready 仅追加固定范围或观测状态。即使匿名调用也不得携带普通读口的告警对象或额外诊断。已有精确字段断言 `tests/backend/api_app/test_health.py:READY_KEYS` 须增加指定字段并断言取值；保留 `tests/backend/contract/test_contract_live.py:HEALTH_503_PATHS` 的模型校验。对照 `前端/mocks/fixtures.ts:HEALTH_READY`、`前端/mocks/handlers.ts:routeHandlers` 与 `tests/backend/api_app/test_ingest_halt_alert.py:test_worker_halt_and_clear`。

## 4. 状态机

以下为调度决定的逻辑状态，仅在同一授权、受影响域和任务范围内判定。多个原因可同时存在。每轮先拦硬闩、人工暂停与发送不明，再查路由与计时。解除一个原因后必须重读其余条件。

```mermaid
stateDiagram-v2
    state "复核全部发送条件" as Check
    state "正常例行或已批准的补缺" as Run
    state "硬停" as Halt
    state "人工暂停" as Hold
    state "路由或计时等待" as Wait
    state "证据待核" as Unknown
    [*] --> Check
    Check --> Halt : 文件或数据库硬闩、STOP
    Run --> Halt : 人工设闩或出口持久化硬停
    Halt --> Check : 人工批准并按域处理全部相关闩
    Check --> Hold : Redis 运维暂停、许可被人工停用
    Hold --> Check : 人工依原流程解除并核验
    Check --> Wait : 已证未发且仅有临时阻碍
    Wait --> Halt : 等待期间任一硬闩出现
    Wait --> Check : 本地预检恢复或可信截止已到
    Check --> Unknown : 归属、批准、路由或实发证据不全
    Unknown --> Check : 取得可信证据或人工对账
    Check --> Run : 相应发送条件满足（自动补缺见第五节）
    Run --> Check : 每次登记、领取、等槽后实发前及结算后
```

- **硬停及人工类。** `operator_hold` 和 `upstream_hard_stop` 都落入 Halt；DB 硬闩、STOP 同样优先。即使有计时截止，也只能停在硬停态。人工 PAUSED、`ingest:paused`、`paused_by_admin`、冻结旧批由各自权责方处理；冻结项从自动候选中排除。自动服务不得删标记、清库闩、解冻、解除人工暂停或改路由恢复出网。
- **可重新评估类。** 只有能证明尚未发送、且没有演化为硬停的临时路由拒绝、等槽或高优先级让行，才可在新鲜本地信号后复核。许可、provider 或批次的计时等待取所有有效截止的最晚者。HTTP/业务 101、103 或 HTTP 429 已经实发时，触发页保持终态。B2 须满足 §8 的批准与执行卡条件，且仅处理该批其他已证未发页。截止缺失、超时半包、实发结果不明或未知 PAUSED 均待核。分类以运行证据为准，不能把所有 network 错误统一作临时中断。
- **503 即停。** HTTP 或业务 503 均立即停发并停整批，触发页不重试，剩余页停止发送。按 §8 记录缺口与占额，交人工处理。

## 5. 自动续采/补缺口流程与安全条件

例行按原规则执行。N0、19:00 补缺窗口和本节的 Windows 预检信号只约束自动补缺。以下六项在自动补缺登记、领取和最终发送边界须**同时满足**，任一失败即停相应范围。等待只唤醒本地复核，禁止向麦蕊发探测请求判断线路、证书、额度或是否已恢复。

1. **有效批准。** 自动派发默认关闭。t1119 核定范围内，首次启动真调麦蕊依 t1120 由编排者审后批准，并登记批准范围与执行条件。自动补采功能的首启另按 #873「授权与额度如何跨日生效」：已授权任务的生产执行卡须明确覆盖首次启用自动补采、固定已审版本和运行边界，由编排者审定、运维按卡启用；t1679u、t1120 均未单独授予该功能首启权。自动补采首启须同时具备 #873 生产执行卡与编排者审后批准，缺一不得首启。#873 的受控维护入口在原授权内登记授权版本；自动项登记时绑定该版本与本人许可，发前复核同一版本的用途、端点、证券与日期范围、费用、有效期和撤销状态。既有任务仍校验原收据及绑定。页面、预检和当日额度证明均不能签发授权。首启、部署、恢复外网出口和人工续批的批准类别见 §1 两列表及 §8。现行收据校验见 `app/ingest/daily_bars.py:read_daily_bars_grant`、`app/ingest/daily_bars_consumer.py:_authorized`。
2. **所有相关闩可核。** 读取 STOP、共享及分域文件、两域日线库闩与不确定项、Redis 人工暂停、证书人工停用和原计划冻结范围。已知 HALT 事件须由授权运维按既有 runbook 人工清除，清闩凭据只认维护审计＋用户本人批准记录（编排者裁定②，正式口径）。依 t1120 按卡清闩、冻结的，以该本人授权和对应执行卡为批准记录，无须再次向本人索批；超出执行卡的清闩须用户本人批准。按 §8 核对交接凭据，仍有一层闩或证据来源不明即零发；丢卷后尤其不能以文件缺席推断人工清闩。解冻原批须另核其原批准。已冻结范围须参加重叠核对，不能以新批号绕过。见 §2 清闩流程和 `app/ingest/daily_bars_gapfill.py:GapfillInputs.outstanding`。
3. **被动出口证据。** 只接受本机获准、只读的官方 Preview 信号：正确目标的 `physical_route=true`、`docker_vpn_block=true`，且实际选路接口与核准物理接口相符；不固定某个现场接口号。拟由运维提供受保护的本地读入，绑定目标、主机、采样时点与路由/防护变更，过期、失配、重启后旧样本或读失败均零发。§9 的预检信号经验证并获准上线前，自动补缺派发保持关闭。改路由须走获准的人工流程。恢复外网出口须用户本人批准。依据为现场报告「路由与 APPLY」及 `app/ingest/egress.py:mairui_get` 的发送前检查位置。
4. **许可、时机与额度。** 来源开关已启用，账号 approved、本人许可可用且端点获准；许可升级、退避、provider 暂停和批次截止均可核。交易日历覆盖完整、当前在该任务的合法窗口内，并有 N0 的当北京计费日同证权益证明、可对清的共享占额、全期余量和批上限。当前例行钟点见 §2。#873 的补缺登记与实发取开市日北京 [19:00, 22:45)，到达收窗或授权到期即停，P2 给实时和例行让行。依据为 `app/ingest/daily_bars_gapfill.py:GapfillInputs.held`、`app/ingest/daily_bars_plan.py:BACKFILL_LATEST_START`、`app/ingest/daily_bars_gapfill.py:budget`、`app/ingest/egress.py:_history_yield`。无 N0 供证时仅保留缺口。
5. **缺口和未发均可证明。** #873 的 N1 按获批范围逐本人、许可、证券、交易日重扫；核旧例行/手工/自动单的原范围、冻结、预约、实发和回执。现场的 dropped 是核对入口，不能以“表里缺行”或单条 dropped 证明整批从未发过。冻结、相交已占、已付空页和无法排除已发的页均不另发；可证未发且无人认领的真缺口才能生成新项。对照 `app/marketdata/daily_bars_gaps.py:scan`、`app/ingest/daily_bars_gapfill.py:GapfillInputs.classify`、`app/ingest/daily_bars_consumer.py:_transport_evidence`、`app/ingest/daily_bars_consumer.py:_unattempted`。
6. **认领、结算和落库可追溯。** 由同一个常驻调度按业务格幂等认领，单一出口持锁、原子占额，等槽后复查前五项；任何闩中途出现即停新发，已发项据实结算。跨重启沿用原账，不退还不确定占额。新日线只经 `app/marketdata/daily_bars.py:upsert_daily_bars` 写入；BJ 默认拦截；按 #873「风险与未决」所引 PR #182、`docs/contracts/daily-bars-source.md` §10，收口契约待合入（本单**未验证**）。见 `app/ingest/egress.py:single_egress`、`app/ingest/egress_limiter.py:mark_wire`、`app/ingest/egress_limiter.py:settle`、`docs/threat-model.md`「写库门闩」。

**事件收尾。** 相关 HALT 经人工清除并核验凭据，或非 HALT 中断结束后，下一维护轮先重扫授权内错过的交易日。正常例行按原钟点继续，旧缺口满足本节条件才交 A1 派新项。B1 只处理已批准范围，B2 计时续跑另按 §8 履行 P1 批准及执行卡条件。未到窗口或预算不足则保留剩余集合。结案以冻结分母逐格复核：本人同证正式日线按该行交易日、取得时点及查询 as_of 可见，盘中值不能充作收盘，终值遵守北京 17:10；有合规重收证据时依其可见时点。已证停牌单列，未决和未对账数应为零，重复维护轮新增发送为零。界面撤横幅、入队成功或 HTTP 200 均不足以结案。见 `app/marketdata/quotes_read.py:_daily_closes`、`app/marketdata/daily_finality.py:FINAL_AFTER`、`app/api/v1/quotes.py:quotes`、`docs/contracts/daily-bars-source.md` §11.4。

## 6. 拆单

每单随实现提交必要测试。下表是后续独立验收剧本，数据用隔离库、虚构账号/证券、受控时钟和假传输；本草稿的验收只检查文档。

| 单项与归属 | 独立验收 | 单独回退 |
| --- | --- | --- |
| 就绪字段与契约（后端、测试） | 从心跳到 §3 的 ready 和别名逐入口跑矩阵；同时回归管理员 GET、API/nginx live、healthz、部署等待及 OpenAPI 严格字段。固定时钟覆盖鲜度边界和未来时点。 | 撤就绪字段及其模型、文档变更，保留既有管理判读。 |
| 普通状态读口（后端、测试） | 可独立于 ready 上线；复用 §7.9 的白名单判读。按 §3 验证鉴权、载荷、读取失败和并发 GET，核出箱、实发计数均无增量。 | 撤普通 GET 及其契约；页面遇缺接口按待核处理。 |
| 首页横幅（前端、测试） | 通过普通接口模拟响应可独验，再联调普通用户从 8080 的两个入口进入；测四域、证书并存、跨账号、旧响应失效、后台返回前台、撤闩后的刷新。 | 撤横幅与该轮询；普通接口可继续只读。 |
| 路由预检信号交付（运维、后端、测试） | Windows/WSL 按正常启动路径把现行 Preview 的只读证据交 ingest；用本地虚构样本模拟走 VPN、缺防护、过期、篡改、重启和切网。均不得触发探测性真调、清闩或改路由。可靠失效和权限须单独验成才供派发使用。 | 停信号交付，依赖它的自动工作因缺证停发。 |
| 恢复条件接入既有维护轮（后端、运维、测试） | 依赖上一单和 #873 的授权、占额、认领及 A1。模拟报告中三闩叠加和 dropped 例行，依次修路由、仅处理文件、人工清库闩并冻结旧单、核验交接凭据，每一步核库账和发送数。缺批准记录、卡不覆盖或审计不匹配均保持零发。全条件过后只补获批、已证未发的新项；再 tick 或重启不重复。另测仅非 HALT 路由中断恢复、PAUSE、计时未到、实发不明、等槽中重挂闩、两个实例竞争和证据失效；按 §5 用正式读口验补齐。B2 和 503 停批验收归 #873。 | 关本次恢复派发，保留能识别并拒发自动项的消费者至在途结算完成。 |
| 监控与值守说明（运维、测试） | 用模拟 ready 验停采、待核、依赖故障能区分；HALT 不触发容器重启或任何清闩动作。核对证书 active 时普通首页与管理员同域文案，退出和回退后读口行为符合 §3。 | 撤新增监控规则及说明，沿用原 live 探针和管理页。 |

## 7. 回退方案

读侧和写侧可分别回退。读侧先撤对应监控、横幅与轮询，再退普通读口或 ready 扩展；混合版本缺字段、缺接口按观测待核处理。用匿名 ready、别名、普通首页和管理员 GET 各复验一次。若只需停自动恢复，先关闭相应派发/恢复开关，在登记、领取和最终发送边界拦尚未实发的自动页；核对出箱、共享预约和实发增量，将在途结算和未决隔离后再退消费版本。保留 HALT、STOP、人工 PAUSE、冻结、审批与实发账、已落库数据；回退本身不执行清闩、解冻、重放或恢复出网。依据为 `app/cli/daily_bars_halt_clear.py:_check_clear`、`app/ingest/egress_limiter.py:settle` 及 PR #873「实现单与依赖顺序」。

## 8. 与 auto-backfill 的分界

对照版本为 PR #873、`origin/docs/auto-backfill-plan` 的 `3bd96356:docs/plans/auto-backfill.md` 全文（PR #873 已合入 main，合并提交 e040a50a）。两单共享心跳、出箱/运行账、许可、单出口、正式日线写入口。首页与 ready 可先交付；读状态不触发任何调度。

| 工作 | 责任、依赖与契约 |
| --- | --- |
| HALT 可见与就绪 | 本单将现有 `mairui.halted` 的可信文件范围投影到普通首页和 ready，提出相应 §7.9/§7.10 增量。按 #873「可观测性与人工闸门」，ready 继续回答服务就绪，HTTP、status 与 ingest 照 §7.10 判定。补齐按 §5 用正式读口验收，补缺运行状态沿用管理员读口。 |
| 首启、部署与扩权 | 按 #873「授权与额度如何跨日生效」「可观测性与人工闸门」，自动补采首启须同时具备 #873 生产执行卡与编排者审后批准，缺一不得首启（见 §5）。国内服务器生产部署由编排者按 t1679u 审后代批、登记依据，先备份、可回滚，事后向用户报告。本机 #639 限定升级依原批准卡核固定版本、服务、迁移范围与回退。同类本机后续升级按 t1113 核已审固定版本、保留本机改动、明确交付范围与回退办法，由总管理员裁定、Grok 调度，完成后向用户报告。编排者在原卡内核定对象、日期、额度。扩市场（含无新增费用）、超获批期限或日期、超获批额度上限，均须用户本人批准。人工 `backfill --apply` 续批按 §1 走原授权内的独立 CLI，按 t1679u 代批真调须遵守即停条件、登记依据并事后向用户报告。 |
| 授权版本迁移与生效 | 按 #873「实现单与依赖顺序」，授权版本迁移独立先交付，仅建受保护的日线授权版本表、约束和索引并提供升降级。下一单「授权版本与开关」才交付受控登记和撤销入口、只读执行角色、默认关闭开关及消费者的授权来源识别。两单均待实现、待验收，归 #873。本单在获批的自动补缺路径上复用该授权版本。 |
| N0、N1 与 A1 | #873 的 N0 在授权版本交付后提供同证当日权益证明，独立的「角色授权与预约对账」单依赖 N0 和日额度迁移，负责共享占额与对账。N1 负责逐格判缺，A1 依赖 N0、预约对账、N1 和相交页认领接通常驻派发。本单把可信路由和人工清闩后的复核条件接入该路径，前述依赖未验成时只交付可见性。既有 rollq 保持暂停，不另起定时任务或第二个派发者。见 #873「授权与额度如何跨日生效」「缺口与排期」「实现单与依赖顺序」。 |
| 按卡清闩与凭据交接 | 按 #873「现状：例行采集会启动，缺口仍可能留下」「可观测性与人工闸门」，授权运维依 §5 核路由、影响域、文件闩与库闩及维护角色，凭对应批准人工清闩与冻结。运维向本单恢复流程交接批准记录及维护审计，核对原批准号、对应域与处理结果。涉及库闩时另核目标 ID、预期冻结数和实际冻结结果。原已授权出口按卡清闩后续发须复核其余闩与暂停。恢复外网出口须用户本人批准，t1679u、t1120 均未覆盖。解冻原批和解除人工停发分别核对各自的原批准。HALT 永不自动清除。 |
| A2 只读状态 | §7.9 约定八键：`daily_bars.gapfill.missing`、`daily_bars.gapfill.quota_unverified`、`daily_bars.gapfill.quota_exhausted`、`daily_bars.gapfill.batch_stopped`、`daily_bars.gapfill.halted`、`daily_bars.gapfill.paused`、`daily_bars.gapfill.send_uncertain`、`daily_bars.gapfill.pending`。按 #873「可观测性与人工闸门」，其脱敏汇总、排序、默认关闭的独立开关和管理页均归 A2（待实现）。`daily_bars.gapfill.halted` 可与既有 `mairui.halted` 并存，二者证据范围不同。普通读口与首页仅取既有 `mairui.halted`，不增第九键；A2 开启或关闭均不影响普通读口。A2 验收须覆盖关闭省略八键、开启时 PAUSE 下仍可读独立投影，以及既有告警规则。 |
| B1 与 B2 | 按 #873「停止、退避与有限续跑」「实现单与依赖顺序」，B1 负责获批沪深上市池冻结范围、分批父单及进度。B2 依赖 B1，采用独立默认关闭的恢复开关，须由编排者核准计时续跑语义。B2 生产开关在 P1 批准单前保持关闭，获批后按执行卡启用和续发。仅 HTTP 103/429、业务 103、HTTP/业务 101 已停批、最晚截止明确且届满、原账完整、新预算及 §5 全过时，才可另派原批可证未发的页。A 遇上述限制保持停批。触发页、STOP、硬停、冻结、人工 PAUSE、102、503 和发送结果不明均排除在 B2 自动续跑之外。本单复用 #873 的计时与授权。 |
| 503 即停 | 按 #873「停止、退避与有限续跑」及 t1679u，HTTP 或业务 503（含已付缺数）一律立即停发、停整批，触发页不重试，剩余页停止发送。先停，再按 `response_signal` 分类，记录缺口及已付占额，按适用执行卡人工核查处理。A1、B1 的停批验收归 #873，本单接入恢复时遵守同一停止规则。 |

## 9. 风险与未决

- **观测覆盖。** 心跳缺字段既可能是无文件，也可能是旧版或文件读取异常；仅有 DB 硬闩时首页可能无停采横幅。若要对普通用户承诺数据库硬停可见，需另定最小权限、作用域和可靠采样；A2 目前是管理员拟议读口。暂停键生效期间，普通界面按 §3 呈现待核。
- **恢复证据。** 路由切换与实发之间的防护有效性**未验证**。已知文件闩的人工清除凭据只认维护审计＋用户本人批准记录（t1119 范围内依 t1120 按卡清闩的，以该本人授权和对应执行卡为批准记录），交接按 §8「按卡清闩与凭据交接」。丢卷不视为清闩。上线前须证明进程重启或丢卷不会绕过人工清闩，不能证明时保持待核。宿主另设暂停标记、仓外监控对 ready 严格字段（`ReadyResponse` 为 `extra="forbid"`）的依赖也**未验证**。
- **派发容量与首启。** #873「风险与未决」所列授权期限、本人同证权益与当日额度、历史未决页能否对清、补齐所需窗口数及 Windows 无登录时的可用性均**未验证**。授权版本按 §8 的独立迁移及后续行为单交付。自动补采首启须同时具备明确覆盖该动作的 #873 生产执行卡与编排者审后批准，缺一不得首启；B2 生产开关在 P1 批准单前保持关闭，获批后按执行卡启用和续发。已过授权或剩余窗口不足时报告剩余缺口。分钟、实时的历史重建以及 BJ 均不计入首期日线补齐验收。
- **待编排者确认。** Windows 路由预检信号的持续交付与失效机制均**未验证**。样本鲜度上限**未验证**，由运维另行实测后补。确认前 §5 第 3 项不满足，自动补缺派发保持关闭。
