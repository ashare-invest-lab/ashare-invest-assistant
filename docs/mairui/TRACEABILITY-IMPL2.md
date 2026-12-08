# MR01-IMPL2 麦蕊首轮真调前的数据可追溯方案

基线为本工作树及本地 origin/main@dd41f481。IMPL1 指 be/M1208-MR01-IMPL1@22b02510（本地头，远端 PR #900 头 63cd815a；引用行号以 22b02510 为准）。总设计为未合入的 #898@35fd6516，仅作只读依据，见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:63–94。本单交付方案、DDL 草案和验收规格。PR-1、PR-2 均待实施，首轮真调另依既有授权与执行卡。

## 1. B1 数据提交、批次完成、发布

**现状代码证据**

- 消费者按次独立记录 wire/response/settled，在 settled 写请求日志完成时间。正式行用批末实收 last_received；消费者在数据事务内写 outbox.finished_at，出事务块才提交。见 src/backend/app/ingest/daily_bars_consumer.py:319–388、src/backend/app/ingest/daily_bars_consumer.py:1113–1152、src/backend/app/ingest/daily_bars.py:954–962。
- 替换审计路径在数据事务暂置未确认，数据提交、审计文件确认后另起事务恢复终态，恢复 SQL 沿用原完成时间。例行 SSE 在 process 返回后通知。见 src/backend/app/ingest/daily_reference_audit.py:162–215、src/backend/app/ingest/daily_bars_consumer.py:1924–1932。
- IMPL1 把 outbox 的 done/finished_at 当 published_at。B1 双连接反例中，同一 as_of 提交前缺参照，提交后回放变合格。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:64–75、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:133–142、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:18。

**方案**

1. 同事务完成、另发提交后凭证的改动较小，但留下业务完成时间早于提交的问题。选用**同事务写数据和待完成，提交后另用短事务置完成并写发布凭据**。凭据自己的发布时间也以其提交时点为准。
2. 数据事务保存正式行、版本、请求绑定材料和待完成意图。候选终态为 done 时，拟用旧消费者可识别的 failed 隔离态配固定待结算原因，暂不写 finished_at。若数据回滚，版本及待完成一起回滚。独立完成事务锁原 outbox，复核数据提交凭据、写入世代和已付页。替换路径须先等现有文件审计确认。由 DB clock_timestamp() 取 completed_at，原子落完成凭据、成员发布凭据及最终 outbox/run 状态。提交后再发 SSE。重复结算以同一意图幂等，重启只恢复本地结算。多页须按每一成员各自的数据事务核提交，未结算页无证。新旧进程的终结归属见第 4 节。
3. PostgreSQL 写事务无法用普通 SQL 直接取得自身提交时间戳。事务内的 now()、statement_timestamp() 及 clock_timestamp() 都在提交前采样。拟在提交后按顶层事务 ID 取 pg_xact_commit_timestamp，追加封存同一值。published_at 取**成员发布凭据所在事务的提交时间**，避免独立短事务自身的写入至提交窗口再次前视。track_commit_timestamp 是否开启、可追踪范围、启动前后时段及故障切换行为均**未验证**。封存前可按已核事务 ID 直读，封存后用同值；提交时点无法查证、时序倒置、XID 代际/集群身份不明或两值矛盾均缺证，不能用封存时钟补造。
4. 拟在主库使用快照栅栏覆盖提交记录已写而 MVCC 尚不可见的区间。跟踪写者在 DML 前取事务级共享 advisory lock，持有至提交；读者取得同连接的会话级独占锁后建立只读 REPEATABLE READ 快照，随后显式释放。锁冲突、超时、未来 as_of 或无法核定时间基准时记快照待核。读者在锁前已有快照则重开。读写锁覆盖、时间单调、连接归还和切换校验待隔离验证。
5. 可见性按 requested_at ≤ request_finished_at ≤ fetched_at ≤ data_committed_at < completed_at ≤ published_at ≤ as_of；请求发送、正式行批末实收在北京 [D 日 17:10, 次日 00:00)，发布允许跨午夜。as_of 位于完成和发布之间（含完成、早于发布）不合格，等于发布可见。单次实收不晚于单次结算，时序或身份冲突均缺证。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:69–74、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:9–12、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:40。
6. CLI 只认发布凭据，旧 outbox 时间仅供运维诊断。第 4 节巡检检查正式行、完成与提交时刻的倒序或缺项。既有收盘条件继续按 fetched_at 对目标日北京 15:00 和查询时点核验；日快照保留 FINAL_AFTER 17:10。见 docs/threat-model.md:39–43、src/backend/app/marketdata/quotes_read.py:49–79、src/backend/app/marketdata/daily_finality.py:12–29、src/backend/app/marketdata/daily_snapshot.py:286–306。

## 2. B2 请求绑定正式行版本

**现状代码证据**

- 正式表以 (code, trade_date, adj_type) 为键，有来源、许可和 fetched_at，无请求或修订号。outbox 在 app，日志在 ops，日志主键为 (id, requested_at)，并为 hypertable。见 src/backend/app/db/tables/market.py:366–390（尤其 :379–383）、src/backend/app/db/tables/daily_bars.py:21–50、src/backend/app/db/tables/ops.py:12–35。
- IMPL1 按时间、日志 ID 排序，先用 setdefault(code) 取一批，再用时序包络核行。A/B 批可挡住正确请求，也可给无写入归属的行误配。原始量回执仍按证券和发送时点归组。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:112–142、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:201–232、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:19。
- 替换审计生成 replacement_id、existing_source/incoming_source、逐字段差异。replace_result 随成功更新登记。旧新值相同时可能无差异记录。见 src/backend/app/marketdata/daily_bars.py:356–395、src/backend/app/marketdata/daily_bars.py:749–785。

**方案**

- 从实发请求向归一化和 upsert_daily_bars 传递请求 ID、发送时刻、outbox、页区间、同证引用、页实收、受控回执摘要和转换版本。普通表 daily_bar_request 仅登记可核已结算的真实请求，按 (request_id, requested_at) 指回日志复合主键；成员发布凭据 FK 绑定该不可变登记。源日志在时核同身份，因既有策略清理后须能用登记和受控回执复核。transport 键只核身份，pre_send、失败或无法定位的日志不作为凭据。发布只引用受控原始回执，库存不得反推原始 v。
- 仅以唯一写入口的实际成功 INSERT、业务 UPDATE 或撤回认领版本，分别归档新旧业务值或追加删除墓碑。经同键锁串行后分配修订号，同一事务只发布同键最终版本。无变化的重发保留原版和原请求；冲突、DO NOTHING、迟到旧响应不转移归属。迟到检查使用同键任务日期及受控请求世代；顺序或更正授权不清时待核。BJ 默认拦截，包含 tdx_local，等待 PR #182 契约合入。门槛为共同单日可信双源至少 20 个不同合法代码，剔除任一源停牌或零量，逐码用 Decimal 精确核原始麦蕊 v × 100 与 tdx 股量。确认只在当前进程或会话有效，失败清旧确认，回滚不恢复，SQL 确认不授权写正式表。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:58、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:110、docs/threat-model.md:23–33。
- 固定 as_of 后先选同键在该时点最新的已提交版本（含未发布版与墓碑），再查该版的发布凭据。B 数据提交但尚未发布时缺参照，不能套 A；B 提交前可以按旧 as_of 回放 A。无法定位当前版本则缺证。保留 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:71 的最早实发选择，限定在同版本、窗内、有直接证据的候选中。首版一行版本只绑定一个实际写入请求，身份相同的重复登记幂等，身份相斥留冲突。compare 只读取与所选请求、回执摘要、同证和行定位一致的 api-247 回执，核两侧原始手量 × 100 的 Decimal 精确相等，已为股的量不得再乘。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:69–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:107–113。
- 替换锚点由行锁下读取的旧来源、实际 RETURNING 的新来源和版本生成。_replacement_audit 逐字段记录沿用，同一 replacement_id 关联结构化锚点与文件，即使零差异也写锚点。发布凭据核其 source、replaced_source、键和版本，冲突拒绝凭据并巡检。迟到 A 即使原量恰好与 B 相同也不能认作 B。

## 3. B4 不可变上市状态与板块

**现状代码证据**

- set_period 同日就地更新值，跨日关闭旧区间。名单合并更新当前类型、市场和板块，名单缺席与摘牌更新状态及历史。旧排斥约束只表达当前一起生效的日期区间。见 src/backend/app/master/sync.py:307–335、src/backend/app/master/sync.py:477–504、src/backend/app/master/sync.py:569–586、src/backend/app/master/sync.py:639–679、src/backend/app/db/tables/market.py:101–108、src/backend/app/db/tables/market.py:252–269。
- IMPL1 回放取当前板块；同日状态改写、回填关闭旧区间或跨板更正可改变回放。麦蕊名单快照也写期间及主表。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:78–108、src/backend/app/master/mairui_snapshot.py:224–265、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:21、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:41。

**方案**

- 按码追加时间线修订，含可消歧身份、证券类型、市场、板块、上市状态、上市/退市日期、有效期 [valid_from, valid_to)、来源快照及 old_values/new_values/reason/recorded_at。每版的有效区间校验不重叠。旧版整行冻结。需关闭期间时在新版本写缩短的 valid_to，旧有效期仍可重放。提交凭据负责 as_of 可见性，recorded_at 留入账采样。
- 在修订表用 BEFORE UPDATE OR DELETE 触发器拒改；业务角色收窄 UPDATE/DELETE/TRUNCATE，经受控入口追加。旧主表和状态历史保留兼容投影。启用跟踪后，旧投影业务列变动同事务追加待核修订。已验的 PR-2 写方按同键、原值及版本证据在该事务尾追加经核修订。仅有旧写方的待核版本时，严格读口不沿用更旧的已核版。
- 按 as_of 选最新已提交修订，再在其时间线内按 D 选有效期，区间左闭右开，以同版类型、市场、板块和状态消歧及分层。证实已退市可排除，整理期/名单缺席保留所属层并单列。层归属已证而上市状态未知，仍占该层分母，不计合格参照。板块、身份或全量名册覆盖无证时单列未知范围，整日预检证据不足，防止静默缩分母。非股票参加有证消歧。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:67–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:98–107、docs/n0-evidence-source.md:146–170、/workspace/team/reports/M1208-MR01-codex-logs/l4-review-r3.md:41。
- 初次启用在栅栏下登记全量基线、覆盖日期与来源证明。仅可从可信的当时名单和板块证据导入历史有效区间，并以实际导入提交时点起可见。覆盖缺口或跟踪中断使受影响范围待核。迟到旧名单按来源与日期守卫拦截；获批回填照实际提交追加，旧 as_of 仍读原期间和原板块。

## 4. 迁移、混版与回退

**现状代码证据**

- 本地 origin/main@dd41f481 中最新修订为 0058，前驱 0057。0035 在降级前先计数，已有测试核空降级及非空拒绝。outbox 有既定状态，消费和续接按状态及固定原因筛选。见 src/backend/migrations/versions/0058_m1206_cd02_stop_loss_cooling.py:6–7、src/backend/migrations/versions/0035_c2_daily_bars_outbox.py:61–67、tests/backend/unit/test_daily_bars_outbox_c2.py:327–360、src/backend/app/db/tables/daily_bars.py:36–45、src/backend/app/ingest/daily_bars_consumer.py:419–427、src/backend/app/ingest/daily_bars_consumer.py:1223–1235。
- IMPL1 CLI 已用只读一致快照，外层未分类异常转固定内部错误。请求日志保留期为表注释的运维策略，实际未验证。见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:55–61、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:441–455、src/backend/app/db/tables/ops.py:12–41。

**方案**

- **PR-1 结构**。只交表、列、约束、索引和触发器/函数，附 upgrade、downgrade 和独立迁移验收。修订号写「下一可用号，未验证，以合入时 main 为准」。初始无启用标记，原读写行为照旧，新增账表为空。修订号落版本账，正式行情表列结构保持兼容。旧导入会保存正式行全行 JSON 摘要并与后续查询匹配，兼容验收须跨升级继续核同一份摘要。见 scripts/offline/register_tdx_day.py:104–142。
- **PR-2 行为**。接原入口，写凭据、结算恢复、封存及最小权限，precheck 和 compare 只认证据。追溯开关默认关。合法请求遇开关关闭、能力欠缺、缺表/列、空证据或快照待核时退出 11「证据不足」；守卫拒绝仍为 20，其余内部错误仍为 30。新代码应在同快照内通过 to_regclass 和目录探测能力；只有明确的预期缺对象分支可收敛为证据不足。写方遇缺 schema 走原业务写入，严格 CLI 禁止回退 IMPL1 的时间与当前主数据推定。fetch-once 继续守卫拒绝。
- **混版**。旧代码写新 schema 时沿兼容路径运行。跟踪启用后，旧日线写入只能形成无发布凭据的版本，旧主数据写入只能形成待核版本。旧代码会发或续同一 outbox 时禁止开启新结算，先升级同一队列的所有终结者；待结算标记需验证旧进程不认领。回退时先关开关，确认在途已落定或仍安全隔离，再退应用。跟踪保护继续登记回退期间的未取证变更，保留历史。
- **回退先例逐字引用。**「在行为单未启用、无依赖读写且无授权或撤销记录时可单独 `downgrade`；已有记录时按行为单回退并保留表及历史。」见 docs/plans/auto-backfill.md:100。「独立发布阶段可执行 `downgrade` 撤除本单对象。已有占项时按预约对账单回退，保留账表。」见 docs/plans/auto-backfill.md:103。
- **本单守卫**。有证据、修订、提交时刻、待完成或启用记录即拒绝降级，只回退行为，保留表、追加保护及历史。仅当 PR-2 从未启用、无依赖读写且各新表无记录时，才可单独降级。迁移先按统一顺序锁定旧入口表和新账表，再查所有计数，非零 raise。同事务撤除触发器、函数和新增结构，禁止 CASCADE。HALT 按原授权人工处理。见 docs/n0-evidence-source.md:110–116、docs/threat-model.md:45–55。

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
    old_values jsonb,
    new_values jsonb,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (code, trade_date, adj_type, row_revision),
    CHECK ((old_values IS NULL) = (operation = 'INSERT')),
    CHECK ((new_values IS NULL) = (operation = 'DELETE'))
);
CREATE INDEX daily_bar_version_lookup
    ON market.daily_bar_row_version (code, trade_date, adj_type, row_revision DESC);

CREATE TABLE market.daily_bar_request (
    request_id uuid NOT NULL,
    requested_at timestamptz NOT NULL,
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
    write_xid xid8 NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    verified boolean NOT NULL,
    old_values jsonb,
    new_values jsonb NOT NULL CHECK (jsonb_typeof(new_values) = 'object'),
    reason text NOT NULL CHECK (reason <> '')
);
CREATE INDEX security_master_revision_lookup
    ON market.security_master_revision (code, revision DESC);

CREATE FUNCTION market.trace_reject_rewrite() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'traceability: immutable record';
END;
$$;
CREATE TRIGGER trace_master_immutable
BEFORE UPDATE OR DELETE ON market.security_master_revision
FOR EACH ROW EXECUTE FUNCTION market.trace_reject_rewrite();

CREATE FUNCTION market.trace_check_writer_binding() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM market.daily_bar_row_version v
        WHERE v.row_revision = NEW.row_revision AND v.code = NEW.code
          AND v.write_xid = pg_current_xact_id() AND v.new_values IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'traceability: binding must accompany the data write';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_writer_binding
BEFORE INSERT ON market.daily_bar_pending_member
FOR EACH ROW EXECUTE FUNCTION market.trace_check_writer_binding();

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
    IF v.new_values IS NULL
       OR NEW.source IS DISTINCT FROM (v.new_values->>'source')
       OR NEW.replaced_source IS DISTINCT FROM actual_replaced
       OR r.source_licence_id::text IS DISTINCT FROM (v.new_values->>'source_licence_id')
       OR NEW.trade_date NOT BETWEEN r.page_from AND r.page_until THEN
        RAISE EXCEPTION 'traceability: inconsistent publication identity';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER trace_publish_sources
BEFORE INSERT ON market.daily_bar_publish_evidence
FOR EACH ROW EXECUTE FUNCTION market.trace_check_publish_sources();
```

- 新账表均装同款不可变触发器，业务角色禁 TRUNCATE。正式表 BEFORE 触发器在无启用标记时返回，启用后取栅栏并拒改自然键，AFTER 对实际成功的业务变更分配 row_revision，归档 OLD/NEW 或撤回墓碑。原写入口用 RETURNING 的自然键和当前顶层 XID 核回刚归档且业务值一致的修订，再写请求关联。正式表触发器只留痕，行情 DML 仍在原唯一入口。主数据触发器对两张旧投影的相关变化追加待核记录，在同码锁下生成版本。已验写方在同次事务补经核版本。启用交接须先排尽旧事务后设基线，防止预启用快照越过启动栅栏。核实清理、TRUNCATE、迁移和分区维护不会跳过已启用的留痕，证据覆盖断档即停严格判断。
- 完成凭证存终结事务的提交时间，成员的 data_committed_at 由其 write_xid 单独解析。成功页在数据事务内绑定唯一原请求，终结事务冻结该 outbox 的成员集合。冻结与新增成员均锁同一 outbox，冻结后拒绝追加。完成前逐一核原请求、归属及提交时点，完成后按 publish_xid 导出 published_at。归属缺证的成员保持无证，不能用同批另一请求补齐。最终 run/outbox 状态与已付页摘要的持久结构在实施时补齐。源 outbox/日志仍按各自生命周期保留，证据账保有可核身份。实际角色、账表保留及用户数据处置见第 6 节。
- 迁移计数守卫示例。实际先锁住受影响旧表和全部新表，涵盖已启用而未有凭据的状态，再使用同样条件检查全部新账表。

```sql
LOCK TABLE market.daily_bar_publish_evidence, market.security_master_revision
    IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF (SELECT count(*) FROM market.daily_bar_publish_evidence) <> 0
       OR (SELECT count(*) FROM market.security_master_revision) <> 0
       OR (SELECT count(*) FROM market.trace_epoch) <> 0 THEN
        RAISE EXCEPTION 'traceability: retained evidence, revision or activation history';
    END IF;
END;
$$;
```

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

**方案及验收剧本**

以下数据库用例均为**隔离 PG，本单不执行**。从正常入口到数据库提交、只读输出及出箱计数验最终行为；假 transport 仅替换最终外呼边界。证券夹具仅用 999991–999995（虚构代码，可带合适的市场后缀，按测试显式设层）。统计边界用合成聚合数，避免为凑分母增加证券夹具。依据 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:89–94、docs/plans/auto-backfill.md:94–96。

| 入口 | 从正常入口核对的结果与负例 |
| --- | --- |
| 麦蕊日线采集 fetch_mairui_daily_bars → upsert_daily_bars | 假响应由实发身份经解析绑定实际写入版。以 999991 做 A/B：B 真正更新后 B 只绑定 B 请求，B 未发布前不得套 A；按 B 提交前的 as_of 回放 A。A 迟到后回放、同值重发、错证、预发送、未命中更新及写事务回滚均不得产生错误归属。用故障观察点核正式行版本、原请求、运输计数和 CLI 汇总。另测盘中行跨收盘仍无资格和次日补采不进首轮当日窗口。 |
| Outbox enqueue/process/恢复 | 双连接分别暂停在数据事务 COMMIT 前、数据已提交但未生成完成标记、以及完成标记已执行但凭据事务未提交。按同一 as_of 独立查询和事后重放均不得把新版本计为合格。以 as_of 等于凭据提交时点与紧邻其前作对照。覆盖审计确认失败、提交时钟缺失/倒序、跨午夜、完成事务回滚、重启、并发重复结算、旧消费者遇隔离态。断言失败无完成凭据、恢复成功仅生成一份、无重复发送或自动清闩，见证成功后通知。 |
| _replacement_audit 和文件交接 | 999992 从 tdx_local 替换，断言成功版出现 source=mairui/replaced_source=tdx_local，锚点与审计文件 replacement_id 同值，零差异也有锚点。伪造来源、错审计锚点、更新条件未命中、审计文件确认失败时无发布；巡检有对应异常。复用 src/backend/app/marketdata/daily_bars.py:356–395、src/backend/app/ingest/daily_reference_audit.py:162–215 的交接。 |
| 主数据 merge_lists、merge_delists、set_period 及麦蕊名单快照 | 999993 当日由 listed 更为 missing_from_list，另测跨板与更早交易日的回填关闭。固定同一 as_of 比较真实预检，两次分层、状态及成员一致；较晚 as_of 才反映变更。有效起点包含 D，终点为 D 即排除。对新版修订表以业务角色就地 UPDATE/DELETE/TRUNCATE 应拒绝且原值可回放；并测旧同步照常写兼容投影但当前归属待核。乱序旧名单、无板块、有板块但无状态和非股票同裸码分别验。 |
| mairui-close-compare precheck | 新 CLI 对旧 schema、跟踪关闭或不可证名册退出 11。少数逐码参照缺失从合格数剔除，层分母保持，只有四层达已登记门槛且总数达标才退出 0。测缺层、未知分层、窗两端、as_of 等于发布、已提交但未发布、B 批错配。以合成汇总测 95% 两侧和 999/1,000 的边界；阈值实际适用性未验证。到 JSON、Markdown、退出码及只读事务内试写结束，断言无逐码输出、零 HTTP。 |
| mairui-close-compare compare | offline 复用同份快照分母与版本取证。合格输入结果可重放；预检未过、无合格批回执、拟比对集合的必需参照或原始量证据缺失、全层无可比行返回 11，且优先于 10。仅确认存在差异才为 10，全层通过才为 0。测同码等量但旧/异证或不同摘要、冲突回执、15:05 观察批、读事务写入被拒，以及另一层同时字段不符。停牌/待核/零量保持描述口径；fetch-once 守卫 20，零 HTTP。 |
| N1 scan_n1 与 gapfill 登记、临发复核 | 在获批本人、日期和冻结名单内共用按时点的版本/状态读法及正式六列、同证、停牌冲突判断。N1 沿用自身盘中/早到/终值和同证重收规则，允许可见的后日合格重收；首轮 CLI 的同日发送窗只适用于比对。对 999994 从扫描到定点复核断言旧响应被弃、异证及缺追溯为待核而非真缺、断历不连段、确认真缺才进入原守卫、只读零派发。若版本账不具备，保留原只读报告，自动消费者缺输入即停。见 docs/n0-evidence-source.md:169–190、docs/n0-evidence-source.md:218–240、docs/plans/auto-backfill.md:105。 |
| 许可绑定/改绑/回滚、TDX 导入/撤回、SE1、TB140/TB143 | 验收带闩走公开 writer，旧代码可写但旧凭据不转移，撤回追加墓碑，许可改绑不能借原请求产生同证资格。检查旧全行哈希和对账、角色、直接 SQL 只能 staging 的约束。见 src/backend/app/marketdata/daily_bars.py:509–515、src/backend/app/marketdata/daily_bars.py:627–653、src/backend/app/marketdata/daily_bars.py:1424–1436、src/backend/app/cli/mairui_licence_bind.py:43、src/backend/app/cli/tdx_import.py:229、src/backend/app/cli/daily_bars_se1.py:293–299、src/backend/probes/tb140_history_load.py:290–295、src/backend/probes/tb140_history_load.py:557、src/backend/probes/tb140_history_supervisor.py:188、src/backend/app/cli/tb143_day_load.py:108、src/backend/probes/tb143_load_day.sql:1、scripts/offline/register_tdx_day.py:107–127。 |
| 指数、复权及京市专项 | 999995 做指数或非股票消歧。指数和复权写路径仍循原许可和来源，无沪深未复权参照凭据。京市缺旧确认、确认失效、隔离用虚构小样本时不得放行；此处只测阻断，真实 BJ 验收待契约合入。见 src/backend/app/ingest/index_bars.py:320、src/backend/app/marketdata/daily_bars.py:517–532、src/backend/app/marketdata/daily_bars.py:655–680、src/backend/app/marketdata/bj_price_write.py:213、src/backend/app/marketdata/bj_price_write.py:280、docs/threat-model.md:23–33。 |
| 迁移与旧 SQL | PR-1 空库升级→降级→再升级，核旧对象与数据；分别留一条发布、待完成、修订或启用记录后应拒绝降级，所有旧新对象及记录可读。按原 ORM/位置式写入/全行摘要三条路径测旧代码兼容，包括隔离演练与夹具 SQL。定位见 tests/backend/unit/test_daily_bars_outbox_c2.py:327–360、src/backend/probes/tb143_pg_selfcheck.sh:69–105、deploy/db/drill/sample-data.sql:30、scripts/offline/register_tdx_day.py:107–127。旧档夹具只作入口证据，新验收仅用前述虚构编号。 |

## 6. 未验证项与责任

**现状代码证据**

- 正式行情表缺时间版本，日志表仅写运维保留策略。现有预检参数来自未合入的总设计。见 src/backend/app/db/tables/market.py:366–390、src/backend/app/db/tables/ops.py:12–35、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:72–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:82–94。

**方案**

| 未验证项 | 核验方法及责任 |
| --- | --- |
| 下一可用号、实际部署 PG/Timescale 版本及正式 hypertable DDL 能力 | 后端在合入时静态核主线迁移头，随后于同版本隔离 PG 验单头、触发器、默认列、兼容 SQL、权限、升级和回退。运维从批准的环境清单提供版本。 |
| track_commit_timestamp、XID 代际与留存、主库墙钟单调、故障切换及快照栅栏 | DBA 在同版本隔离 PG 验开/关、回卷/冻结及可封存窗口、时钟偏移、复制切换、慢提交、交错读写和连接归还；给出部署世代绑定。架构审核逻辑时点和快照规则。缺可证结果时严格读口保持关闭。 |
| 旧正式行同日真的采齐、请求日志实际留存、旧 api-247 原始回执是否可审以及新格式、摘要和转换版本 | 运维按已获批的只读路径取脱敏样本，以真实生产覆盖核查代替推算；后端用受控回执重放验证请求和摘要绑定，架构核封套、保留期、角色、历史源下线语义。无证不补造历史发布。见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:70–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:110。 |
| 名册可验证的全量起点、适用日期、历史板块资料、混版跟踪完整性 | 主数据负责人以受控来源对照覆盖；后端以同日更正、异日回填、迟到、旧写方切回和无完整基线验证未知范围输出。 |
| 卡格式与默认覆盖率 0.95、总数 1,000 的实盘适用性，实际出口和卡授权是否就绪 | 总设计给的是预登记参数，见 #898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:73–74、#898@35fd6516:docs/mairui/COLLECTION-DESIGN.md:82–94。架构与编排者确认卡面、阈值、版本和授权，后端测统计边界，运维在另行批准前保持零外发。 |
| 结算负载、锁等待/批量封存参数、超期告警、归档容量与保留、用户数据处置和权限继承 | 未设生产取值。后端与 DBA 用隔离压测和角色测试核发布积压、锁顺序、降级争用及读查询计划；运维和编排者对照既有获批保留及数据处置流程，核退版演练。旧恢复/清理先确认不会重放或改变历史。 |
| N1 依赖分支实际合入版本、正式重收读口及证据来源 | 后端及 N1 负责人对照合入时入口和 docs/n0-evidence-source.md:233–240，隔离核同证重收、先前版本与缺证；编排者审核自动项的已有授权及 N0 缺证关闭。 |

## 7. 增删范围与复杂度

**现状代码证据**

- IMPL1 临时做法和三条已知限制见 be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:14–23、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:64–108、be/M1208-MR01-IMPL1@22b02510:src/backend/app/cli/mairui_close_compare.py:123–142；三项仍未修见 /workspace/team/reports/M1208-MR01-IMPL1.md:117–126。

**方案**

- 当前文档 PR 新增本方案，执行报告另置于团队报告目录。未来 PR-1 只加可独立验收的结构、不可变保护与回退守卫。PR-2 再接采集、结算、受控取证和读者，复用唯一写入口、fetch-once 的禁用守卫、既有按层纯判定及审计文件确认。按第 5 节通过后在 PR-2 删除 IMPL1 docstring 中 B1/B2/B4 三条已知限制，去掉 outbox 完成代理、按码先认领、按时间推定原始回执归属和当前板块/状态兜底，写明新入口实际读取的证据。
- 新增持久阶段用来区分数据已提交和完成事务已发布；一份稳定请求登记和行版本解决同码多批错配；主数据修订表保留跨时点分母。现有行情表、旧兼容投影及算法复用可控制迁移面。实现、针对性测试和独立复审同行为版本交付。两个 PR 以能独立验收和回退为划分依据。
