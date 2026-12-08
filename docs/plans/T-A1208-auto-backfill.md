# T-A1208-AUTO-BACKFILL · 收盘后自动对账、受限补采与临时工具退役

本文是 [T-A1207 分段设计](auto-backfill.md) 的实施拆分。基线为 `origin/main@07c44512`。除明确标为现状的路径外，以下表、开关、维护动作及用例均为**契约草案，待实现、待验收**。生产成功的判据是冻结范围经本人正式读口复查齐备，当日人工补齐次数为零。

## 一、现状与卡点

现场依据为任务输入 `TB-09-19-20-21-cards.md` 和 `temp-inventory.md`。现场时间按卡面时区解释，下文调度统一用北京时间。表内数字是当次回执，不是系统配置。

| 卡 | 现场事实 | 要替换的环节 |
| --- | --- | --- |
| TB-09 | r1 的零写探针与发送前共享记账冲突，换临时目录还会漏查共享闩。r2 找不到获准的维护挂载入口，r3 的 WSL 身份预检失败，r4 的容器权限与维护角色均不满足。r5 由维护席按卡清闩，读回冻结 2,380 个未尝试页，网络未决及原 503 页另留。 | 清闩继续由维护席负责。其后 ai.0 窗格以后台 docker exec 循环调用 `daily-bars-multiday`，首页探测、逐子批读终态再接下一批。清单给出的退出条件为累计登记等于 2,380 且无活动项。结果卡末次只证到 C04 累计登记、结算、新增各 1,001。正式进度要分别回答登记、实发、结算和仍缺多少。 |
| TB-19 | 12-07 上市池**分钟**任务有七个网络未确认、一个残缺结果，另一个 scope_changed 不在八码清单内。该日正式 history 窗已于北京次日 09:15 关闭。卡中逐码跨日对照还含前一日亦缺的个例。组长裁定不开新入口，八码留档。 | 保留原日、原范围与未决占用，能按数据集解释关窗原因。八码是核查范围，不能推成全市缺数或本次可重发次数。 |
| TB-20 | 12-01 五个旧页 failed、各预留一次、结算为零。multiday 保护旧预约，11-30 专用 recover 拒绝其他日期。显式代码的 `daily-bars-backfill` 新 tag `TB20-S1-RETRY-1208`、cap 5 只做过演练。 | 原卡要求临发重验、按卡 apply、再回读新旧账和正式值。产品化的是预览、仲裁、限额和回读，禁止把换 tag 变成自动重试。 |
| TB-21 | 独立 dry-run 仍估五次，但期间列举域 DB halt 一度为真。CLI apply 投 Redis，worker 才建 outbox/pipeline，消费者才可能实发。capped-list 不经过 multiday 的 prior reservation 判定。 | 将两入口相交页的保护放到共同登记与实发边界。队列成功、预览通过、HTTP 成功、正式可读分别计数。两卡均无生产 apply 结果。 |

前案 A1 为个人派发，A2 为管理只读投影，N0 供证、N1 判缺，B1 冻结上市池续批，B2 管计时恢复，P1 是生产恢复语义批准前置。基线已有 `app/ingest/daily_history_continuation.py:advance` 按已装订单接续历史，有当日例行及沪深收盘组；`app/workers/ingest.py:write_heartbeat` 的日线 tick 仍未装配完整 GapfillInputs。N1 的汇总、已有单次恢复测试和 §7.9 八键契约各有边界，均不足以证明无人值守链已接通。下文代码路径中 `app/` 相对 `src/backend/`。

工作区 reports 下的 `T-A1207-AUTO-BACKFILL.md`、`T-M1207-MR-AUTOBACKFILL-plan.md`、`T-M1207-MR-AUTOBACKFILL-WHY.md` 解释了原有分段及人工卡点；`T-G1207-AUTO-BACKFILL-REV.md` 的 r3 与 `T-A1207-AUTO-BACKFILL-REV3-codex.md` 确认了授权与额度须独立供证、迁移和授予生产角色分开、P1 前禁用 B2、A2 独立关闭及混版回退顺序。本方案保留这些验收边界，补上逐日结案、过窗申请和替代后的退役责任。

## 二、设计取舍表

### 复用／扩展

| 组件 | 复用什么 | 扩展什么（最小改动） | 为什么不新建 |
| --- | --- | --- | --- |
| `app/workers/jobs.py:slot_jobs`、`beat_slots`、`worker_tick` | 交易日例行、Redis 唤醒、原 worker 分派 | 例行完成提示唤醒复核；丢提示由同一 ingest 维护轮检查持久进度 | 不另起调度器、队列、cron 或 Windows 计划任务 |
| `app/cli/daily_bars_gaps.py:main`、`app/marketdata/daily_bars_gaps.py:scan` | N1 只读扫描与原 CLI 汇总 | 在同一判定器产出逐格及原因，冻结版本；原汇总继续可用 | 汇总计数不可反推代码清单 |
| `app/cli/daily_bars_backfill.py:main`、`app/cli/daily_bars_multiday.py:main` | 显式代码、窗口、call cap、dry-run，既有多日分页 | 提取可复用的计划输入及准入检查，系统在进程内调用，人工仍走原 CLI；两者均接页认领 | 避免在 worker 中启动 CLI 子进程或重写传输 |
| `app/ingest/daily_bars_gapfill.py:enqueue_gaps`、`app/marketdata/daily_bars_outbox.py:enqueue` | A 每码单日意图，同事务运行账与出箱 | 从已冻结格装配 scan/requested/paused/quota，绑定自动授权版本，增加跨入口认领 | 0035 已有持久意图与投递去重 |
| `app/ingest/daily_bars_consumer.py:tick`、`process`，`app/ingest/daily_history_continuation.py:advance` | 例行优先、逐页复核、出站审计、已结子批和父单推进 | B 复用父单规划/截止和游标，旧单按原到期处理，统一预约、核实未发和完成条件 | 保留唯一消费者、例行优先和重启语义 |
| `app/ingest/egress.py:single_egress`、`mairui_get`，`app/marketdata/daily_bars.py:upsert_daily_bars` | 独占出口、持久限速、正式写入口 | 将批准到期、停批和页认领检查传至最终 wire；`app/ingest/daily_bars.py:fetch_mairui_daily_bars` 接原生适配器，最终只经 upsert_daily_bars 写行情；出站审计另行持久化 | 现有 writer 处理来源、可见性与单位 |
| `app/licences/ingest_status.py:build`、`app/marketdata/close_recon_alert.py:close_recon_alerts` | 正式 GET、收盘对账和原管理页轮询 | 用 §7.9 A2 字段投影日报；保留原收盘告警 | 不开写 API，不加消息通道 |

### 冻结与完成口径

1. 在一致性快照中读 `market.trading_calendar` 的完整自然日覆盖和开休状态。业务主源按 `docs/contracts/trading-calendar-exrights.md` §2 合并 HF 日历和审定 JSON，核版本摘要、重叠一致性；指数日集合仅核对。`config/trading_calendar.json` 是有覆盖边界的种子，`app/cli/calendar_seed.py:main`、`app/aggregates/calendar.py:seed_calendar` 不提供任意年份。0050 新增可空 source、first_seen_at、fetched_at；麦蕊年历从受控的 `/tcalendar/list/{year}/` 取，`app/ingest/trading_calendar.py:collect_year`、`write_year` 保存 raw_payloads、年份和摘要，值改变才重置首次可见时点。空年/未发布不能补写休市。日历行与冻结时可见的正式版本对不上（含旧空 provenance 无旁证），或期间缺任一自然日，记待核，禁止按工作日猜。
2. A 固定获准用户、当时有效的本人许可和当前持仓∪有效自选，与授权日期及目标日有效沪深股票相交；解释为“当前名单查历史”。若要求重建历史名单，必须有当时可见的成员与许可快照。B 另批后按每个目标日当时在册名单冻结，避免用今日在册倒推。父运行保存 as_of、规则版本、许可绑定、日历与名单版本、日期分片的去重成员及证据摘要，成员留本机受控库，重启沿用原分母。发前再查授权和当前适用范围，成员移出时记 scope_changed、保留冻结分母，不借旧自选继续发送。已知 day < list_date 或 day ≥ delist_date 排除并计原因，边界缺失且无独立有效历史证明时待核。拒绝非沪深股票、BJ、复权及跨许可借数。空池有可信来源可结“无适用项”，读取失败不能返回零。
3. 对开市日 × 冻结成员逐格用 `app/ingest/daily_bars_plan.py:ready_for_window` 与 N1 的 `app/marketdata/daily_bars_gaps.py:_assess` 复核，按源契约 §11.4 要求同证、未复权、有效价格及查询时点可见的正式原值或有效重收证据。用行自身交易日判收盘和终值，重收取证据时点，保留首次到达。已证同日停牌单列为免采；零量、空回包、无行、本地参考、早到、冲突、许可不明均不能推断停牌。只有证明确缺且原页可证未发的格可自动排队。单独记录已付空页和未决页，保留在分母。
4. 开市日例行槽启动后，由 `app/ingest/daily_bars_consumer.py:_publish_routine_close` 的提交后提示触发只读复核，以 `app/ingest/daily_bars_consumer.py:_routine_close_complete` 读回同人同日所有例行子批、完成尾批和收件时点；写入零行也要核账，不能依赖 SSE 必达。到复检槽或重启首次维护轮按 PG 补扫。例行仍在途先让行；无旧收据、未建例行时记录漏采，A1 仅凭**独立有效**自动授权和无旧单重叠证据才可推进。扫描、登记和实发各有时点，详见下表。

## 三、参数表

数值适用于标明的路径；现场批大小、一次执行卡的范围不继承为默认值。所有运行时间须带时区，归一到 Asia/Shanghai；窗口用左闭右开。

| 项 | 值与约束 | 出处或核验状态 |
| --- | --- | --- |
| 日历范围、分界 | 审定 JSON 覆盖 2026 年；合并口径以 2026-08-07 为界（含当日用 HF）。旧年实际可见覆盖须查证 | `config/trading_calendar.json`；日历权息契约 §2；迁移 0050 |
| 扫描范围、终值 | N1 默认 20 个开市日，受授权边界限制。北京 15:00 是收盘候选下界，17:10 为正式终值门槛，且收件或有效重收 ≤ as_of | `app/cli/daily_bars_gaps.py:main`；`app/marketdata/daily_finality.py:final_at`；日线来源契约 §11.4 |
| 唤醒、复核 | `DAILY_BARS_FETCH_TIME` 为 17:15；现有 17:40 首检、19:00 复检，漏检阈值分别为 17:45、19:05。完成提示可先扫，19:00 维护轮对未完成范围复核 | `app/workers/jobs.py:slot_jobs`；`app/marketdata/close_recon_alert.py:close_recon_alerts`；API §7.9 |
| 盘中与例行保护窗 | 开市日 [09:30,11:30)、[13:00,14:57)、[17:00,17:45) 让行；显式今天在 17:45 前拒绝，回填 apply 在最后一段拒绝。实时另受 P2 让行 | `app/ingest/daily_bars_schedule.py:delayed_until`；`app/cli/daily_bars_backfill.py:main`；`app/ingest/egress.py:_history_yield` |
| 自动日线有效窗 | 开市日 [19:00,22:45)，拟同时限登记与实发。22:45 现有最晚启动守卫与已运行旧批语义区别保留；自动项 wire_deadline 取窗尾、原订单截止、授权到期的最早者 | `app/ingest/daily_bars_gapfill.py:GapfillInputs.held`、`app/ingest/daily_bars_plan.py:backfill_start_blocked`、`app/ingest/daily_bars_consumer.py:_cutoff`；前案「缺口与排期」 |
| 上市池历史分钟 | 目标开市日距今天须大于 0 且小于 30 天，有连续日历、无中间开市日。今日开市取北京 09:15，休市只到次日 00:00 再评估；恰达截止即失效。TB-19 实例为次日开市 | `app/ingest/personal_minute_close.py:_history_deadline`、`app/ingest/personal_minute_close.py:_history_target`；TB-19 |
| 同证共享与历史首档 | 所有请求、重试合计滚动 60 秒 ≤5,000 次；应用的 provider 总闸同时生效，无初始突发。P2 历史首档 3,000/分钟已核实；完整历史分时指定前缀另限 60/分钟。依路径、优先级、档位和本人覆盖取最严，分别账记 HTTP 次数及计费单位。TB-19 的 pro/history 分钟路径不匹配 full 前缀 | TEAM-RULES §t1148；TB-19；`config/ingest.yaml` 的 licences；`app/ingest/egress.py:mairui_get`、`app/ingest/egress_limiter.py:_pacing_rates`、`reserve` |
| 较慢历史节拍 | 适用 C2 卡时两次至少间隔 2 秒、单连接，跨进程守住这一下限须另验，不能用共享上限倒算可用吞吐 | C2-successors (c)；`test_adapter_shared_interval_survives_restart` 核另一种共享节拍；适用卡现场跨重启效果**未验证** |
| 日额度、全期额 | 无通用固定余额。N0 按北京计费日、本人许可、历史端点、有效期和来源版本供 QuotaEvidence；daily_remaining 需非负整数，rate_only 要有无日限权证且 remaining 为空。两种均受批准的分配与总额约束；同证其他用途和账外消费须可核。现行 booked_today 只数本证在北京当日标记 auto_gapfill 的 outbox；budget 取现有批上限、档位/覆盖值和有证余额的最小值。新账纳入旧预约时按原意图/尝试关联一次，缺证停自动项 | `app/ingest/daily_bars_gapfill.py:budget`、`booked_today`；`app/ingest/rate_grant.py:read_rate_grant` 仅供相应用途；实际档位/覆盖值、权益、余额单位/时点、鲜度、批准分配和总额**未验证** |
| 批 cap 与顺序 | 例行硬顶 500，普通 backfill 硬顶 2,000，multiday 每 tag ≤500；B 取 ≤500 与实际批、日、全期、卡余量中的最小值。A 单码单日；显式单日正整数 cap，范围与 cap 绑定。TB-09 首页 1、子批 200、原冻结 2,380；TB-20 为 5，TB-19 计划 8（未批准发送）。均不提额 | `app/ingest/daily_bars.py:daily_bars_batch_budget`、`app/ingest/daily_bars_multiday.py:MultidayBatch.__post_init__` 的 MAX_CALLS_PER_TAG、`app/marketdata/daily_bars_outbox.py:parse_call_cap`；三张结果卡及收盘 runbook |
| 复查、规划耗时 | 旧历史接续保护项最多每 5 分钟复查一次；规划发起预算 5 秒，单条在途语句最多再占 5 秒。新范围分页跨度、扫描预算与每窗容量**未验证** | `app/ingest/daily_history_continuation.py:_bounded_plan`、`advance`；收盘 runbook「已授权历史缺口接续」 |
| 退避和停批 | 通用指数退避基数 1 秒、上限 60 秒；HTTP 103/429 或业务 103 停整批，暂停 120 秒，3,600 秒内 3 次升至 3,600 秒。HTTP/业务 101 停批，北京次日 00:01 后须新日供证；102 停许可。HTTP/业务 503 含已付缺数均立即停批。重试上限对已发页为零 | `config/ingest.yaml` 的 backoff、licences；`app/ingest/daily_lists.py:response_signal`、`app/ingest/state.py:next_quota_resume`；前案「缺口与排期」、日线来源契约「503 一并即停」 |
| 来源门闩 | BJ 默认拒绝。另案要求同一日两源原证据 ≥20 个不同合法代码，两源任一停牌、零量即排除，排除后仍足数。麦蕊原始手量 ×100 与 TDX 股量 Decimal 精确相等 | 威胁模型「写库门闩」、PR #182 的来源契约 §10 **契约待合入**；本案无 BJ 放行 |
| 上线、保留与验收参数 | 独立开关均默认关。试运行连续 N 个开市日及报告在线保留期 R **未验证**；提议日报至少留到退役观察和所有未决审计结束；建议 R 为 90 个自然日（设计提议，未验证），未批准 R 时持续保留，归档和删除分别授权。审批新窗起止、cap 和权益到期逐卡给定，**未验证**。边界测试取前后 1 秒，真 PG 必须 skip=0 | 前案开关与 P1；本任务验收约束及退役清单。测试码仅 999991–999995。PR 净增超过 800 行提醒加看，依据 AGENTS.md 的审查规则，规模栏为架构估量 |

## 四、契约：表结构、状态机、CLI/API、告警键

### 状态存储与 DDL 草案

沿用 0035 的 `app.daily_bars_outbox`（意图、收据绑定、attempted_at、状态）和 `app.pipeline_runs`（父运行、子批、报告、审计事件），沿用原请求流水与 0049 的出口节奏账。以下是拟议的 PG 约束骨架。**新增三张表**分别承担维护授权、同证同日预算锁、跨入口唯一页认领；仅靠可更新的运行 stats 无法隔离授权写权限，也无法对相交范围施加跨事务唯一约束。日常任务、关窗申请、日报、退役记录均不另建表。

```sql
CREATE TABLE app.backfill_grant (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL, licence_id uuid NOT NULL,
    dataset text NOT NULL CHECK (dataset IN ('daily_bars','minute_bars')),
    purpose text NOT NULL CHECK (purpose IN ('personal','listed','closed_window')),
    version integer NOT NULL CHECK (version > 0),
    approval_ref text NOT NULL CHECK (btrim(approval_ref) <> ''),
    scope_digest text NOT NULL CHECK (btrim(scope_digest) <> ''),
    scope jsonb NOT NULL CHECK (jsonb_typeof(scope) = 'object'),
    valid_from timestamptz NOT NULL, valid_until timestamptz NOT NULL,
    batch_cap bigint NOT NULL CHECK (batch_cap > 0),
    day_cap bigint NOT NULL CHECK (day_cap > 0),
    total_cap bigint NOT NULL CHECK (total_cap > 0),
    revoked_at timestamptz,
    CHECK (valid_until > valid_from AND batch_cap <= day_cap AND day_cap <= total_cap),
    UNIQUE (approval_ref, version), UNIQUE (id, licence_id, dataset)
);
CREATE INDEX backfill_grant_active ON app.backfill_grant
    (owner_id, licence_id, valid_until) WHERE revoked_at IS NULL;

CREATE TABLE app.backfill_quota_day (
    licence_id uuid NOT NULL, billing_day date NOT NULL,
    proof_kind text NOT NULL CHECK (proof_kind IN ('daily_remaining','rate_only')),
    proof_ref text NOT NULL CHECK (btrim(proof_ref) <> ''),
    as_of timestamptz NOT NULL, valid_until timestamptz NOT NULL,
    remaining_at_as_of bigint, local_debits bigint NOT NULL CHECK (local_debits >= 0),
    CHECK (valid_until > as_of),
    CHECK ((proof_kind = 'rate_only' AND remaining_at_as_of IS NULL) OR
           (proof_kind = 'daily_remaining' AND remaining_at_as_of IS NOT NULL
            AND remaining_at_as_of >= 0)),
    PRIMARY KEY (licence_id, billing_day)
);

CREATE TABLE app.backfill_page_claim (
    licence_id uuid NOT NULL, dataset text NOT NULL,
    trade_date date NOT NULL, ts_code text NOT NULL
        CHECK (ts_code ~ '^[0-9]{6}[.](SH|SZ)$'),
    owner_id uuid NOT NULL, grant_id uuid, billing_day date,
    run_id uuid NOT NULL REFERENCES app.pipeline_runs(id),
    outbox_id uuid REFERENCES app.daily_bars_outbox(id),
    state text NOT NULL CHECK (state IN ('held','unsent','wire','settled','uncertain')),
    attempt_ref uuid, updated_at timestamptz NOT NULL,
    CHECK (dataset IN ('daily_bars','minute_bars')),
    CHECK (state NOT IN ('wire','settled') OR attempt_ref IS NOT NULL),
    PRIMARY KEY (licence_id, dataset, trade_date, ts_code),
    FOREIGN KEY (grant_id, licence_id, dataset)
        REFERENCES app.backfill_grant(id, licence_id, dataset)
);
CREATE INDEX backfill_page_by_run ON app.backfill_page_claim (run_id, state);
CREATE INDEX backfill_page_by_attempt ON app.backfill_page_claim (attempt_ref);
CREATE INDEX backfill_page_by_day ON app.backfill_page_claim (licence_id, billing_day);

CREATE UNIQUE INDEX backfill_trigger_once ON app.pipeline_runs
    (run_date, (stats->>'trigger_ref'))
    WHERE step = 'backfill.reconcile';
CREATE UNIQUE INDEX backfill_parent_run ON app.pipeline_runs
    (run_date, (stats->>'pool_version'), ((stats->>'attempt')::integer))
    WHERE step = 'backfill.reconcile';
```

- 授权作用域含本人、端点、数据集、目标日/滚动规则、市场、池、费用与恢复边界；版本内容不可改，撤销仅可一次，并在同一事务存维护身份、批准引用、前后版本、动作、时刻及摘要。外键在实现迁移中连接原用户及许可并校验二者归属。新版本或换证不重置同一批准范围的累计支出。旧手工单仍经 `app/ingest/daily_bars.py:read_daily_bars_grant` 和 `app/ingest/daily_bars_consumer.py:_authorized` 核原文件、本人、时效及 ID/digest，认领可无 grant_id；自动页必须绑定有效版本、原许可、计费日和持久预留凭据。用受控函数、最小角色和约束强制这些条件。
- 日额表保存一个共享计费桶的可复建快照。供证事务按账本水位记已含占用、其他用途、端点权利、计量单位、权证版本与校验结果于受限运行账。local_debits 为该水位后净占用（含未决），刷新须持同一行锁，把新证明已含项逐一勾销，保留变更前后的证据。若各端点权益不可换算到同一桶则拒派，待 N0 核明。全期支出按批准引用锁序查已绑定、去重的预约与流水；日/全期/批、HTTP 数/额度单位各自校验。原运行账的预约明细以 reservation_ref 唯一，记 scope、grant、计费日、页集摘要、单位、意图/尝试引用、占用/已含/结算状态和水位；同事务写明细和日额行，重启可按同引用复算。不同交易日格共用一次 HTTP 页时锁全部格，按同一 attempt_ref **只扣一笔**。日界前登记、日界后首次实发须原子重核两日及当前权证；可证未发才迁移占用，旧日已发/未知永不随换日释放。
- 父运行沿用 kind=daily_batch，step=backfill.reconcile，run_date 表示北京调度日 calendar_date。stats 须有非空 pool_version、正整数 attempt、授权/日历版本、冻结时间、数据集、父批号、状态、目标集分片引用和游标。补充条件 CHECK（仅该 step，要求上述键存在、类型正确、非空非负，SQL NULL/JSON null 均拒绝），唯一索引才有意义。pool_version 为本人、许可、日期区间、数据集、池类型及排序后冻结成员/来源版本的摘要。trigger_ref 由调度日、主体、授权范围、池类别、数据集和本轮复核序号确定，须存在且非空；先锁该逻辑触发，再取被冻结的 pool_version。同一槽的迟到提示、重启或名单变动均复用原行，不重新冻结，不增加 attempt。独立复查创建后继运行，记录 predecessor，原报告封存。B 将成员分片放在同表的冻结步骤中，唯一 (parent_id, target_day, shard) 并核分片数及摘要；PG 事务提交后才能派首批。运行键定位一次对账，页键跨运行生效。
- 关窗申请用单独 step=backfill.closed_request 的私有运行行。申请摘要唯一（申请引用、版本）；同一引用异内容拒绝。涉及批准的状态转移、授权、撤销和拒绝由限定的维护函数写入，同事务另存只追加的审计事件（父引用、审批角色、依据引用、范围摘要、前后态、时刻、核准限额）；一次兑换对应唯一申请，重复同一决策返回原回执。采集/API 不能创建或修改该类申请、授权和审计事件。实施须以 PG 权限/触发器防已有角色的表级写权绕过，函数固定 search_path，撤 PUBLIC。一般 pipeline 写入不能签批。API 只看脱敏投影。
- 页态 held 是受保护的范围；仅有明确无 wire 证据可转 unsent，再经全门重新认领；发送边界持久绑定 attempt 后转 wire，成功核实到 settled，无法证明结果到 uncertain。uncertain 可随原尝试新增的权威回执结算，不能转回 unsent；settled 不回退。预留后崩溃，无法证明未发送时转为 uncertain。状态更新用预期旧态和原版本比较，迟到、倒序回执只补同一次证据；所有转换和占用量另留运行审计。已付空页同属 settled，覆盖仍缺。

### 父任务状态机（stats.phase）

| 从 → 到 | 唯一可迁移者与条件 | 持久结果 |
| --- | --- | --- |
| 无 → frozen | 驻留规划器锁定运行键，取得完整可解释的冻结证据；来源读取失败且本库可写时产出 partial 报告，本库不可写则下轮补记漏检 | 保存原始分母，空集合也要有来源 |
| frozen → active / waiting / complete / partial | 规划器验范围、有效授权、窗口和预算；全部已证可读或停牌才 complete；本轮不可判定结 partial | 仅 active 可登记，waiting 记录理由与可证截止 |
| active → waiting / halted / verifying / partial | 登记或消费者发现暂停/让行、硬停、子批已结、未决或日窗/预算耗尽 | 原子停后续页，保留在途结算；硬停时 frozen、waiting、verifying 同样可进 halted |
| waiting → active / partial | 同一维护轮锁父单；只允许未发项在**原有效窗内**全门通过。批次 103/429/101 须适用 B2/P1；A 此轮结 partial | 已过截止直接结报，下一合法日用新运行复核原剩余 |
| verifying → active / complete / partial | 规划器复核本批及正式读口，B 有未发余量、有预算且可发才推进下一子批 | 记录成功、已证停牌、排除、缺数、未决及截止，完成需未决为零 |
| complete、partial、halted | 均为本运行终态。维护员清闩只产生独立审计；后继须用原冻结集与新运行键重新认领 | 禁止将终态改回 pending。重启普通 active/waiting 从提交点继续 |

phase 是业务状态，映射原 pipeline 状态：非终态 running，complete 为 ok，partial 为 partial，halted 为 failed 并记固定原因。outbox 原有状态及 HALT 语义不变。拆批用先个人例行、再 A、再获准 B 的优先级，B 还给收盘组、实时及更高优先级让路。同级按证轮转，A 先当日、再最老未结；B 在核准冻结范围内逐目标日由近及远轮转，首版每页一码一日，同日沪深交错，稳定顺序和原游标入账。

### 只读接口、告警和日报

管理请求沿用 `GET /api/v1/admin/ingest/status`，无请求体，无动作参数。匿名和普通用户返回 404。由 `app/api/v1/admin.py:get_ingest_status` → `app/licences/ingest_status.py:build` 汇总，AdminIngestPage 按既有轮询读取。独立开关 daily_bars_gapfill_alerts_enabled 关闭时省略 A2 块及八键；开启后按 §7.9 白名单返回 daily_bars_gapfill.state（ok/pending），可核时给 as_of；B 具备独立证据后给 market.missing_stock_days、calls_today 或 wait_until。alerts[] 沿用 level/key/message；有可公开组才给 summary.groups，含 scope、reason，可选成对 trade_date_from/to、missing_stock_days、effective_until。固定文案、优先级和省略规则直接使用 §7.9：

| 键 | 级别 | 对应原因 |
| --- | --- | --- |
| `daily_bars.gapfill.missing` | warning | terminal_gap |
| `daily_bars.gapfill.quota_unverified` | warning | quota_unverified |
| `daily_bars.gapfill.quota_exhausted` | warning | quota_exhausted，仅可信日额耗尽 |
| `daily_bars.gapfill.batch_stopped` | warning | upstream_103、upstream_429、upstream_101；只留有合并证据时 upstream_ip_limited |
| `daily_bars.gapfill.halted` | critical | hard_halt |
| `daily_bars.gapfill.paused` | warning | operator_pause |
| `daily_bars.gapfill.send_uncertain` | critical | send_uncertain |
| `daily_bars.gapfill.pending` | warning | scan_failed、projection_read_failed、snapshot_unverified、coverage_unverified |

每键至多一条，按影响域、交易日段、原因归并，critical 在先。原 `mairui.halted` 取自 `app/licences/ingest_status.py:_halt_alerts`，只认可信主心跳、时间非未来、状态 ok、范围白名单；共享域优先，同级排在新键之前，可与补采硬停同时出现。原 `daily_bars.close_recon` 保留动态文案例外与同级顺序。PAUSE 时 GET 仍可读，独立投影失败维持原响应、报 pending；解除须新鲜证据。A2 不发站内通知。首页停采横幅与 ready 依 [halt-visible](halt-visible.md) 自身契约，均不能证明收盘补齐。所有对外发送见第十节。

每日每冻结池在父运行 stats.report 留本地权威日报，收窗、预算不足、机器重启补结上一日均落一份；按运行键幂等。保留 calendar_date、目标日起止、as_of、版本摘要、期初分母、已证排除及原因、已齐、停牌、早到/待核、计划页、登记页、已证实发、已结算、有价新增、空页、未决、未发、剩余股票日数、等待/停止原因、可证截止、核对时间和是否人工介入。分母核等式按互斥格态（正式可读、已证停牌、确认缺、待核）求和；排除项另表计数，页计数不可加到股票日。日报保留从封存日按 R 计，未获准缩短前继续保留，期间 GET 或 CLI 重读不能覆盖原报告；未决证据和授权/占用审计持续保留，回退不得清除。报告读口仅返回汇总，隐藏授权/许可/用户标识、代码明细、预算绝对值、路径、IP、原始回包和自由文本。运维拟复用 `daily-bars-gaps --report-day YYYY-MM-DD --format json`，只读已提交报告，按池类别/运行状态分页，日期无报告明确返回缺报告，禁止现场回填报告或发单。

## 五、幂等与竞争

| 情形 | 登记、消费与回读契约 |
| --- | --- |
| 重复唤醒、双调度器 | 同运行键 PG 事务锁 → 冻结一次；按固定序锁批准范围、同证计费桶和按代码/日排序的页键。重新读正式库存和冲突项后在同一事务写页认领、支出预约、原 outbox/pipeline 与父游标。事务失败整体回滚；Redis 丢唤醒重扫 PG；重复投递复用原认领。范围不明的旧批先锁 owner/日段并保守阻断相交范围。 |
| 去重层次 | outbox 的意图去重键实际列名是 **idempotency_key**，含 owner、日期、window、batch_kind、batch_seq 和适用的代码/auto/universe/call_cap 后缀（`app/marketdata/daily_bars_outbox.py:_enqueue`）。call_cap.tag 绑定一次批准的列表、额度和范围摘要，逐次用 `app/ingest/daily_bars_consumer.py:_call_cap_available` 核同 tag 已占，不允许同 tag 改 cap 或改范围。不同 tag 也须过同一业务格唯一键。 |
| 传输证据 | `app/ingest/daily_bars_consumer.py:_transport_evidence` 以 outbox ID、code/start/end、attempt 构成 ops.ingest_request_log.dedup_key，相应 UUID 定位同次生命周期；pre_send 有独立标记。queued、无 HTTP、dropped 的含义须与 reserve/mark_wire/settle、finished_at 合读。一次发送可关联多格；不能把多次观察或单条 dropped 当作可退还证明。 |
| 人工与自动同页 | 从旧日线例行、显式列表、multiday、SE1、11-30 恢复、旧许可、收盘组、历史订单与 rollq 导入冻结范围和已尝试账。旧格式不可解析就保护可能重叠的范围。两条新路径通过同一事务认领，一方获权另一方只引用已有结果；若旧服务仍能不经仲裁发单，先隔离旧写侧才启用。仅同证当日可读值能结案，不借新证绕旧预约。 |
| 重启和半途失败 | 父游标与子意图同事务提交；发送前在独占出口锁内重新读权证/页态/原意图/时限/预算。崩溃在 wire 前仅在双方持久证据可证未发时继续；wire 后无回执标 uncertain，原额保留，封住重叠页，原请求证据到达只结原账。历史账保留，登记额度与实发消费分开。 |
| 已付空页 | 记已结算、仍缺、继续占额，重复运行自动发送增量为零。基线 `daily-bars-multiday --recheck-settled-empty` 有独立同证例行 HTTP 200 空回执、较晚盘后成交证据及专属次数的受限路径；报价不能填日线。它与已结算 503 的专项复查均保留原授权边界，不从自动链调用。TB-20 的人工新卡不构成自动重放许可。 |

## 六、HALT/STOP 与失败隔离

对自动项在**正式登记前、领取时、等待槽位后紧邻 wire 前**复查同一组条件。`app/ingest/daily_lists.py:tick` 使用模块定义的 STOP（probes/results/STOP），共享文件为 mairui-daily.HALTED；列举/历史日线域为 mairui-daily-bars.HALTED，例行域为 mairui-daily-bars-routine.HALTED（`app/ingest/daily_bars_consumer.py:halt_file`、`app/workers/ingest.py:_mairui_halt_scope`）。检查两个 DB 域的 `_halted`、`_intent_halted`（halted、带 recovery_hard_halt 的失败及活动未决），并检查 Redis 运维 PAUSE、`_pause` 的许可/共享暂停、原收据/授权版本、物理出口与 `single_egress` 租约。任一为真、租约忙/失效、路由异常或无法读取，停止登记和发送。各边界要用实际时钟，不能记住预览时的 false；既有非自动业务按原门禁。出现硬停时批内尚未实发页也受闩，已发只据实结算。

**HALT 永不自动清除。** 文件消失、重建容器、暂停到期、回滚均不能解除 DB 闩。运维按批准卡与 `deploy/runbooks/ingest-halt.md` 核文件域、原出口和范围后，DB 只走 `app/cli/daily_bars_halt_clear.py:main` 的 aia_maint 维护入口；核批准号、目标、预期冻结数、事务后状态及维护审计，数量不符整笔回滚。0046 将受限函数与直接改表权限分离。授权维护入口不可用即保留闩，不改挂载、不代用 API/ingest。按卡另行冻结/解冻和重新登记只限证实未发的页，不清旧失败史。按卡清闩与恢复外网出口各按第十节审批。

103/429/101 的命中页永久退出本批；批内其余未发也立即停。在途回执、原暂停、实际协议层和业务码留账。多项计时限制取有证的最晚截止。B2 默认关，P1 审批及对应执行卡生效后，仅到期且全门通过、配额重核、证实未发的**剩余页**可续；截止未知、102、503、HALT、人工 PAUSE、网络未决均不得自动恢复。任一 503 先停整批再分类；超时/半包不得进入通用退避重试。可证未发的让行按 retry_at/下一合法窗口再查；退出当前窗或预算耗尽就落剩余，不预测何时清空。扫描或报告失败仅停相应自动工作，不挤占例行、实时和既有只读端。

## 七、窗口关闭路径

| 场景 | 准入与结案 |
| --- | --- |
| 日线错过本日自动窗、目标日仍属获准历史范围 | 记剩余并等下一个合法开市日，按原日历/池和有效授权复核；旧历史订单到期不能通过改文件或新 tag 延寿。需新窗口/超范围时走申请。 |
| 确需本人同证正式历史分钟或日线，旧窗已闭 | 拟扩展原维护 CLI，以 `daily-bars-backfill --closed-window request/approve/revoke --request-ref …` 表达独立动作，默认只演练，维护写入须显式确认。提交与核准分用独立角色，授权凭据核验失败直接拒绝；CLI 以打开本案模式的子解析器处理，原命令参数不变。申请提交原日期/数据集/端点、冻结清单摘要及私有清单引用、页级失败证据、原授权与占额、新窗起止和 cap、理由码、到期和回退。返回申请引用、摘要、状态、合格/受保护数、核准上限、起止或拒因；不输出私有清单。 |
| 只需本地历史参考且有可信 vipdoc | 用既有 daily-bars-import-tdx（`app/cli/tdx_import.py:daily_main`），只读挂载、只追加获准 A 股的缺行，保存来源、导入批、文件摘要、单位、冲突审计。日线 .day 为 tdx_local/none，许可、停牌、前收为空，股量不再乘百，不以无行推停牌。同键已有行保留；麦蕊后到按来源契约同事务核对、审计、经唯一 writer 才能升级。研究按来源显示；本人正式读口继续报缺。分钟 .lc1/.lc5 走独立分钟契约，不能拿 .day 推分钟或用本地分钟冒充本人许可分钟。 |
| 无合法证据/授权，或原发送不明 | 申请留档、返回受保护原因，保留原缺口及占额。TB-19 卡的八码本次仍留档；排除 scope_changed 后也不能把网络未决/部分回包转成“未发”。 |

申请状态为 requested → approved / rejected / revoked，approved → consumed / expired / revoked，requested 到期也可 expired；其余终态只读。维护角色登记申请，核验有权批准人的引用才可 approve，不能自行签发用户批准。按第十节处理新日期或新权限；原批准不足时申请不能兑换。对同一申请锁行，首次兑换原子绑定唯一子运行和预算，重复兑换只回原结果。批准只在独立默认关的 closed_window_enabled 开启、当前时钟在新窗内、可证明原页未发、通过通用闸后有效，撤销/停用立即拦新登记和未实发项。原收据、_history_target、原日历、原日志均保留。

对日线仍取原合法日内发送窗和新窗交集。分钟另设明确批准的 history 用途，在 `app/ingest/personal_minute_close.py:tick` 复用原分钟 history 传输、按原日完整时槽、同证可见完整结果与原 claim 仲裁；仅新类型评估其新窗，旧用途继续调用 `_history_target`。使用 `app/ingest/minute_bars_history.py:history_path` 的原目标日端点，不将批准日期代入原目标日。`app/cli/minute_bars_backfill.py:main` 的单码当日路径不能处理旧日。批准页在注册、认领与 wire 前重读审批，调用、限额、收件与正式分钟读口逐项勾稽。旧分钟证据超过留存且无法还原则拒绝；分钟不投日线 outbox，不调用日线 writer。TDX 和麦蕊共用日线唯一写入口与 BJ 闩，BJ 确认仅当前进程/会话，失败立即失效、回滚不恢复，SQL 确认无直接写行情权限；本案沪深范围始终排除 BJ。

## 八、PR 拆分清单

每张包含本能力所需迁移、约束实现与必要测试，独立验收、单独关停或回退。01、04 的交付能力就是持久约束与安全往返，不夹带角色扩权；07 的认领结构与仲裁代码同审。规模含测试，为净增行数量级。敏感路径指定复核、CI、mergeq 及固定版本授权照旧，超 800 行提醒加看并按过渡规则登记豁免，不拆散实现与断言。

| 编号 | 内容 | 负责角色 | 依赖 | 估计规模 | 独立验收要点 | 回退方式 | 删除项 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 01 | 授权版本表及不可变范围约束 | 后端、测试 | 无 | +200 | PG 迁移往返、非空拒降 | 空表降级，有史保表 | 无 |
| 02 | 授权登记/撤销、自动项识别、角色隔离 | 后端、运维 | 01 | +400 | 旧消费者隔离、跨日有效、撤销即停 | 禁读新授权，保留审计 | 自动项每日手装临时收据 |
| 03 | N0 权益读者、计费单位与计费日 | 后端、测试 | 02 | +300 | 当日、本人、端点、账外使用均可证 | 断供后只停自动项 | 从速率推日余额的人工估算 |
| 04 | 日额度表及一致性约束 | 后端、测试 | 无 | +200 | 真 PG 重复日键与往返 | 无占用才可降级 | 无 |
| 05 | 预约和全用途共享账对账、最小权限 | 后端、测试 | 03、04 | +500 | 两会话抢最后一份，崩溃与跨日不退款 | 关闭自动预约、收回新增权限 | 手算每日剩余额 |
| 06 | N1 逐格证据、冻结成员、运行唯一索引、日报读口 | 后端、架构、测试 | 无 | +500 | 正式日历、同证 as_of、日报分母可复算 | 撤新只读参数，保留冻结记录 | 用计数倒推目标清单 |
| 07 | 相交页表、原子仲裁与旧账隔离 | 后端、测试 | 01、05、06 | +600 | 旧 CLI 和自动同页只认领一份；原库存/账完善时可读 | 停自动认领并隔离新类型，保留页账 | 靠换 tag 跳过已尝试保护 |
| 08 | A1 接入驻留轮与原日线发前门闩 | 后端、运维、测试 | 02、05、06、07 | +600 | 生产入口至正式读口、双实例、跨线零实发 | 关 A1，识别并冻结未发项，核在途再退代码 | 人工取个人缺口、逐页登记 |
| 09 | A2 管理只读投影、可信心跳与八键 | 后端、测试 | 06、§7.9 | +400 | 关闭省略、失鲜待核、PAUSE 仍可查 | 只关观察开关 | 人工拼接运行账看告警 |
| 10 | AdminIngestPage 接 A2 | 前端、测试 | 09 | +200 | 保持后台排序，显示脱敏范围，禁写、旧响应兼容 | 回退展示组件 | 手工刷新多个来源监视进度 |
| 11 | B1 上市池冻结、串行分批、原单交接 | 后端、运维、测试 | 07、08 | +600 | 跨子批同格不双发，重启能复算实际缺数 | 关 B1，用识别 B 的版本拦未发，保留父子账 | 窗格子批循环及 TB-20 人工三步作业（执行退役见 16） |
| 12 | B2 计时恢复，仅余下可证未发页 | 后端、测试、运维 | 11；生产另须 P1 卡 | +350 | 到期不解硬闩，不续命中页 | 只关 B2，B1 原结算继续 | 人工睡眠后无条件开下一批 |
| 13 | 关窗申请、维护授权与单次兑换，先接日线 | 后端、架构、运维 | 02、07、08 | +500 | 无卡、异范围、过期、已发或不明均拒绝 | 关独立开关，封住已兑换未发页 | 临时申请 root 脚本代替有界登记 |
| 14 | 经批准的关窗分钟适配、TDX 参考分流 | 后端、测试 | 13 | +400 | 旧分钟窗原样拒绝，新用途仅精确未发页；参考源不填正式缺数 | 撤分钟适配，未识别类型拒发，日线不受影响 | 人工拼装分钟旧窗重试清单 |
| 15 | 仓内一次性生产入口退役，保留读取旧账 | 后端、运维、测试 | 08、11，完成对应观察 | 净减数百行 | 禁入口、同一证据经保留的历史读者可核，必要静态回归同时更新 | 可恢复只读兼容层；旧生产入口保持禁用 | 下节仓内 TB140 可执行补采、11-30 专用生产登记 |
| 16 | Windows/WSL 无人值守验收、唯一执行席切换、仓外清退 | 运维、测试、架构 | A 验 08–10，B 再验 11；启用恢复/闭窗另验 12–14 | +200（仓外工具不计入） | 先禁旧执行路径，观察 N 天，核每日正式覆盖和退役清单 | 停新派发，保留账，必要时按卡用通用原生 CLI；禁恢复临时循环 | 下节仓外临时进程、工具和人工流程 |

### 替换并删除的临时做法

退役条件 **G**：先按功能域停旧入口/进程、固定交接时点，核租约、在途和未决账，再在唯一出口启新功能。观察期仅保留离线副本供核查。新功能在有预置授权且有适用缺口的正常运行期连续 **N 个交易日零人工补齐**，逐日有冻结分母、cap、正式收盘读口和重跑零重复证据；至少覆盖相应的分批、停门、重启及回读场景。空池、未运行、缺报告或不可判定不计成功日，缺数不能删出分母。N **未验证**，由首启/退役卡预先固定。硬停按卡人工维护，不能为凑 N 解闩。G 未达到只保留已禁用副本，不恢复两条并行路径。仓外动作由运维在相应实现 PR 合入后按 16 执行，先核 PID/启动时间/命令归属、防 PID 复用，停进程或移出可执行路径；达到 G 且有第十节批准后才删工具。保存批准卡、结果卡、日志和冻结证据，不随工具删除。

| 清单中的文件或进程 | 替换能力 | 停用／删除责任 | 删除前逐项验收（均含 G） |
| --- | --- | --- | --- |
| ai.0 tmux 的 WSL PID 35590，内嵌 docker exec 循环、TB09-R5-S2-PROBE 与 C 系列 | 11 父游标与串行子批 | 16 核实原 PID 后停；脚本未落盘 | G + 同范围只一父单，最后用覆盖与未决验收，不能只数 2,380；旧 tag 仅归档 |
| tb09-pre.sh | 正式维护预检 | 16 移出再删 | G + 正式维护席能核角色及范围 |
| tb09-clear.sh | 0046 维护清闩和冻结 | 16 移出再删 | G + 目标与冻结审计可对应；保留 done/TB-09-ROOT-CLEAR-1208.log |
| tmp-e4/clear-halt.sh | 同一正式维护入口 | 16 移出再删 | G + 无服务角色可代清闩 |
| _rs-monitor-00-1207.sh | 09、10 与日报 | 16 停轮询并删脚本 | G + 终态、未决、在途可见；.out 按日志保留 |
| decide-TB-09-R5-RESUME-S2-1208.md 约定的 root-req-TB09-<序号>.sh（如已生成） | 11/13 的受控登记 | 16 清点后禁用并删已生成脚本 | G + 审批与动作绑定，决策卡保留，未生成记“不存在” |
| TB-20 显式列表 dry-run→apply→回读人工例程（无脚本） | 07、11 逐页核账与正式读口 | 16 解除值班步骤 | G + 同类合规未发格自动处置，旧五笔不改；卡留档 |
| done/G-DATA-1128/tools/listed_watch.sh、live_state_watch.sh | 09、10、日报 | 16 分别停用再删 | G + 上市池和实时门状态均可读 |
| 同目录 d2_listed_entry_check.sh | 07/11 登记与 wire 双重检查 | 16 移出再删 | G + 预检后门变化确实拦发 |
| done/decide-d1-1205-0357-AUTO-CONTINUE/ai1/run_rounds.sh、run_all.sh | 11/12 驻留续批 | 16 分别停用再删 | G + 断电恢复和到期停发，不重放 |
| 同目录 run_export.sh | 06 每日汇总回读 | 16 移出再删 | G + 新报告可复核历史汇总，导出证据保留 |
| done/G-DATA-AUTO-GAPFILL-DAILY/n1-*/daily_bars_recovery.py | 07 旧单识别及正式入口 | 16 核各匹配项，停用再删 | G + 逐版本旧范围仍可判读，未决始终保护 |
| done/decide-d1-1203-1702-TDX-FORMAL-GAP/ai5/beat.py、probe.py | 原 beat、N1 与原生 TDX 读口 | 16 分别禁用再删 | G + 无交互登录能复扫，TDX 参考不计同证终值 |

**仓内去留。** 在 scripts/、deploy/、src/backend/probes/ 以及注册 CLI 中按补采名称、调用方与写入方式核对。处置对象是可执行的生产旁路，历史证据须保持可查。

| 仓内对象 | 决定、替换者与验收 |
| --- | --- |
| `src/backend/probes/tb140_history_backfill.py:run_batch`、`src/backend/probes/tb140_history_supervisor.py:run_supervised`、`src/backend/probes/tb140_daily_bars.py:main` | 15 停用并删除独立生产采集/督跑命令，分别由 07 认领、11 驻留续批和原生列表 CLI 替代。G + 清点 import、selfcheck 与静态门禁，迁到正式入口或保留限隔离夹具的解析核查；新功能启用前先禁现场调用。 |
| `app/cli/daily_bars_recover.py:main`（11-30 专用）、`app/marketdata/daily_bars_recovery.py:prior_attempts` | 15 撤生产 CLI 登记及对应旧投递的启动能力，保留拒绝旧 Redis 重投与只读解释原 scope/receipt/attempt 的代码。G + 原单全部终结或受保护、无待办依赖，识别旧 tag 后零新增实发，绝不扩大固定日期。 |
| `src/backend/probes/tb140_history_load.py:apply_daily_bars`、tb140_history_selfcheck.py、tb143_load_day.sql、tb143_day_load_runner.ps1 | 加载/隔离核查与采集循环分开判定。基线 Python 加载走公共 writer，SQL 是临时 staging，PowerShell 旧入口已显式拒绝。保留兼容、拒绝和测试证据；15 核无生产采集调用。 |
| `scripts/offline/` 的 tdx 参考工具、`deploy/scripts/wrapup/halt-check.sh`、`deploy/runbooks/ingest-halt.md` | 保留离线比对与正式运维停采检查；不交给 beat。原生 multiday、显式列表、受限 SE1/历史接续保留获批用途及旧单解释，不能与自动单重复认领。rollq 在交接期间保持停发。 |
| 仓外 idle-watch.sh、watch-pr*.py、watch_gate.py、watch_sync.sh | 清单列为非补采监视，不纳入退役。Windows 文件是否仍存在只能由 16 在执行席复核。 |

### 新增／删除／净增复杂度

新增三张受限关系、原运行表的条件约束和唯一索引、冻结/对账步骤和可撤销的关窗用途。沿用前案四个开关 daily_bars_gapfill_enabled（A1）、daily_bars_gapfill_alerts_enabled（A2）、daily_bars_fullmarket_autobackfill_enabled（B1）、daily_bars_fullmarket_cooldown_resume_enabled（B2），另加一个独立 closed_window_enabled；授权版本另有到期/撤销。所有写侧默认关。沿用现有配置中的速率、时间窗、节拍，逐卡给批准费用边界/次数和新窗。新增的只读日报参数和维护子动作挂现有 CLI；HTTP 端点、告警键、队列、独立常驻进程和主机调度项净增均为零。

删除项由 15、16 数清实际退役数量（包括“未生成”“原已禁用”），分别记入退役回执。净增加持久约束和守门判断，是为了在进程退出后仍能证明谁可发、预算被谁占、哪一页可能已发；进程内计数和 tag 都无法给出这些答案。运维侧移除逐批发单、窗格监视、临时清闩和一次性生产入口；验收须看到旧入口均不可执行、其他正常角色仍可工作。

## 九、每张 PR 的验收卡

均为**用例草案**。下表文件未给目录时位于 `tests/backend/unit/`。每张的 PG 用例走该张的正常入口，接隔离真 PostgreSQL，只从环境变量 `AIA_TEST_DATABASE_URL` 取 DSN，缺失、非 PG 或连不上即失败，禁止回落 SQLite/生产库/读密码文件；**skip=0**。按 `tests/ci-groups.yaml` 将此类用例列入 serial_pg；前端另加组件测试，运维另附现场证据。虚构夹具代码仅用 **999991–999995** 加沪深后缀，虚构主体、授权、假时钟、本地假传输；隔离库的假数据不能作为生产授权或 BJ 确认。每张独立记录输入、门状态、前后数据库行数、实际发送增量及回退结果。

| PR | 具名用例（草案） | 给定／动作／可核的结果 |
| --- | --- | --- |
| 01 | test_backfill_grant_schema_pg.py · test_grant_roundtrip_refuses_nonempty_downgrade | upgrade→downgrade→upgrade 后约束和索引重建；空批准、缺范围、反向时区区间、负 cap 拒绝；有版本/撤销记录则拒降并留史。 |
| 02 | test_backfill_grant_pg.py · test_revocation_between_enqueue_and_wire；test_old_receipt_never_authorizes_auto | 用维护、worker、ingest、API 四种角色验证写权；两天复用有效版本，撤销传播到已排未发页。无收据的旧单、无版本的自动单均零发送。相同批准重复登记无新增，过期或未知类型拒发。 |
| 03 | test_backfill_quota_evidence_pg.py · test_billing_midnight_and_bad_evidence | Z 和 +08:00 表示同一瞬间结果一致；北京午夜换日。错本人/端点、过期、负值、布尔余额、缺来源、账外消费未知，须返回未知；独立分支验证 rate_only 与 daily_remaining，例行不借本证明。 |
| 04 | test_backfill_quota_schema_pg.py · test_quota_day_constraints_and_roundtrip | 双连接重复日键仅一行。余额缺失、无效 kind、时点乱序拒写；空库迁移往返，已有账拒清除。 |
| 05 | test_backfill_shared_budget_pg.py · test_last_unit_competes_with_manual_use；test_proof_refresh_after_wire_crash | 手工/例行和自动并发争最后一单位；仅一笔预约成功。刷新含上次占用的余额、跨日重启、未决后重复运行，已含不双扣、未决不退款，实发流水可对。 |
| 06 | test_backfill_reconcile_pg.py · test_frozen_denominator_and_calendar_hole；test_final_evidence_at_as_of | 输入缺一天、种子来源不明、空池/失联、目标日未上市/已退市、停牌冲突、异证终值、17:10 前后 1 秒和重收晚于 as_of；冻结后改自选不改分母。重复 CLI 不写、日报不能把早到/未决算齐。 |
| 07 | test_backfill_page_claim_pg.py · test_manual_multiday_and_two_ticks_overlap；test_out_of_order_evidence_does_not_release_claim | 旧列表 worker、多日页及双调度器抢交叉格，只有一个认领；原事务回滚无孤出箱。SE1 缺元数据、原账缺页、换 tag/换证、乱序 dropped/响应均不能释放疑似已发格。结合 test_daily_bars_outbox_c2.py 的既有原子性回归。 |
| 08 | test_daily_bars_auto_backfill.py · test_beat_to_owned_close_without_agent；test_halt_after_wait_before_wire；test_granted_scan_without_routine | 生产 beat→worker→维护轮→正式读口，丢唤醒后重启；17:00、17:45、19:00、22:45 前后 1 秒及等号、同一瞬间 Z/+08:00。登记后引入 STOP、各域文件/DB 闩、PAUSE 或失租，确认后续登记及 wire 增量零且保留证据。空回包留缺，已齐次轮零 HTTP；并回归 test_daily_bars_backfill_latest_start_c2.py 的旧批行为。 |
| 09 | tests/backend/api_app/test_backfill_projection_pg.py · test_alert_matrix_read_only_even_when_paused | 以真 PG 运行账和隔离心跳逐键触发/撤去，八键及 mairui.halted 排序、旧心跳/未来/错主、API 越权 404、关开关字段消失、失鲜 pending；GET 前后 outbox 等数。保留 test_ingest_halt_alert.py 既有四域用例。 |
| 10 | src/frontend/src/test/AdminIngestPage.backfill.test.tsx · test_poll_keeps_server_order；tests/backend/api_app/test_backfill_ui_contract_pg.py · test_admin_poll_omits_private_scope | 用真 PG 服务端响应与旧版缺块响应驱动管理页，反序到达时旧结果不能盖新结果；模拟无告警、硬停、PAUSE、404。检查 DOM 及轮询仅含授权汇总、没有发单按钮。 |
| 11 | test_backfill_listed_parent_pg.py · test_batch_resume_reconciles_frozen_pool；test_paid_empty_keeps_gap | 沪深交错、有跨 A/B 重叠、历史接续、无终态子批时不登记下一批。上一批全部结清才续；cap 达到、余量不足、空页或 503 分别结案/停批。重启后核调用数不增、原冻结集合不缩；市场概览的同证覆盖与库存一致。 |
| 12 | test_backfill_cooldown_pg.py · test_p1_gate_only_resumes_proven_unsent | 参数化 HTTP 103/429/101、成功 HTTP 中业务 103/101、升级暂停、截止前后 1 秒；没有 P1 或证据不明时零发；到期仍有 HALT/PAUSE 不动。仅批准剩余未发页可发。102、所有 503、未决均不进入续跑。 |
| 13 | test_backfill_closed_request_pg.py · test_approval_consumed_once；test_revoked_card_cannot_cross_window | 未获批、空/重复列表、非正 cap、摘要不符、篡改日期/端点拒发。并发兑换一次，原卡/审计不可更新；起止各前后 1 秒、到期/撤销发生于等槽中，实发零。关开关保账，历史日线仍服从日线时窗。 |
| 14 | test_backfill_closed_minute_pg.py · test_original_deadline_and_new_scoped_grant；test_local_reference_never_settles_owned_gap | 次开市日 09:14:59/09:15:00/09:15:01、跨休市日、间断日历、缺历史占用，旧窗严格拒绝；仅新批准用途在独立新窗可发可证未发页。核正式分钟时槽、不完整保留缺口。TDX 参考行只追加，保留无许可/停牌未知，原证正式日线仍缺；已付页不重发。 |
| 15 | test_backfill_legacy_retirement_pg.py · test_retired_entry_cannot_send_old_queue_message；test_legacy_claim_still_protects_page | 由旧命令和延迟消息进入，拒新任务；旧账仍能识别，受保护页为零新增实发。复核所有脚本调用者、静态入口清单及保留的隔离自检，不以删断言验退役。 |
| 16 | test_backfill_cutover_pg.py · test_restart_resumes_native_parent_with_no_legacy_sender；test_daily_report_proves_retirement | 合成 PG 场景重放睡眠、断电/重启、双进程、硬停中断与次日核账；对照原 test_daily_bars_halt_clear_pg.py 的角色、冻结数和审计断言。生产另验 Windows/WSL 无交互登录、旧进程禁用、N 日零人工作业、无双发，保存脱敏每日回执。隔离通过不能代签现场。 |

A 的最终回读为 `app/api/v1/quotes.py:quotes` 中本人正式收盘价与可见时点，B 为 `app/aggregates/market_overview.py:build_market_overview` 的同证覆盖。正常剧本预置容量足够，冻结范围缺数与未决均归零且下一轮零新增发送；故障剧本逐项验停住、占额与报告真实，两种剧本分别签收。

## 十、需用户本人批准的事项

按 [威胁模型「硬红线」](../threat-model.md)、TEAM-RULES 的 t1119/t1120 与国内部署委托执行。两列各自编号，每项列明原因；下列仅划分权限，不签发操作卡。

| 编排者可代批（真调麦蕊、国内服务器部署） | 须用户本人批准（删数据、花钱、对外发送、启用策略、恢复外网出口） |
| --- | --- |
| D1　原卡内真调麦蕊及全市场补全。t1119/t1120 已授权，登记唯一运维出口、限额、版本、即停与回退。 | U1　删除用户数据。行情、历史账、回执、持仓和用户文件都涉及持久资产。 |
| D2　原范围内 call cap 和 apply 续批。只核定原卡未用额度与可证未发范围。 | U2　花钱或追加费用。新权益、取证服务或超出已批费用均改变支出。 |
| D3　t1120 按卡清闩和冻结。仅原批准记录、匹配目标与维护审计齐备时可由授权运维执行。 | U3　以用户名义对外发送。邮件、IM、短信、webhook 都涉及披露，本方案不设此类发送。 |
| D4　已批 #639 本机升级。限该卡版本、服务与迁移条件；同类后续升级按 t1113 原裁定流程。 | U4　启用策略。补齐数据不授权运行策略或交易。 |
| D5　国内服务器生产部署。依限定委托备份、可回滚、留记录并事后报告。 | U5　恢复外网出口。改变实际网络边界，原获准出口按卡续发不授予恢复权。 |
| D6　已授权任务内核定授权版本、首启/恢复执行卡。须有明确覆盖自动首启的批准及固定边界；B2 另须 P1 批准单，不能由旧收据推定首启权。 | U6　超出原卡或无法证明覆盖的扩权。含新的关窗日期/用途/范围、提额、超期、无依据的首启以及超卡清闩；即使不新增费用也须批准。 |
|  | U7　删除仓外 Windows cli-queue 临时工具。工具属团队、与用户数据区分，但位于用户主机，实际文件及归属待核，故在删除前登记本人批准。 |
|  | U8　新增只读挂载用户 vipdoc。A 股追加导入已有 t1110u 授权，宿主目录挂载是否覆盖仍待核（TDX 契约 §3.1/U-T0）。 |

## 十一、风险与未决

| 尚未验证的参数或前置 | 核验责任与缺证时的决定 |
| --- | --- |
| 现场许可档位与覆盖值、本人权益/端点权利、计费单位、日余额时点、账外消费、鲜度、批准的日分配/全期总额与期限 | 03/05 用可追溯的本地证明与同证共享账复算。无可信证明返回 quota_unverified；不探测额度。 |
| 新范围分页跨度、扫描预算、每页实际耗时与每窗可补页数、较严 2 秒节拍在现场跨重启效果 | 08/11 先真 PG，再按获批固定版本查持久节奏账；以最严限制运行。超窗记剩余。 |
| 新关窗起止、每卡 cap、权益有效期、旧分钟/SE1/rollq 范围及原始流水是否齐全 | 07/13/14 凭原账核。不可证未发则隔离，不补签旧收据。TB-19 当前没有新卡。 |
| N 个交易日的具体数值、日报在线保留期 R、未决审计保留和归档条件 | 16 在切换前固定 N、R 及观察范围。R 未核先持续保留；N 未定不删旧工具。 |
| 现场日历与上市/退市历史版本完整性、已有参考行可信度与 vipdoc 挂载批准 | 06/14 对正式来源和冻结快照；不明日期或格保留待核。TDX 不给本人正式覆盖销账。 |
| 首启授权、P1 卡、服务在线时段/无登录恢复、单一物理出口、Windows 文件存量/原 PID 是否仍属原进程、可用维护席 | 02/12/16 依卡核，未证实不启用相应写侧。宿主路径、账户和现场名单不进公开仓库。 |
| BJ 收口、真实双源可追溯证据 | PR #182 分支来源契约 §10 待合入。合成数据、SQL 会话确认和本文均不授权 BJ。本案只接沪深。 |

本次交付限设计；上述实施、真 PG、现场退役及生产无人值守均待各卡验收。
