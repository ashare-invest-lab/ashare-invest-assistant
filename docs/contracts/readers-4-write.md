# 本人资金流、财务、因子、公告与板块写入方案

> `team/reports/`、`team/tasks/` 指团队协作目录（仓库外），引用行号以 12-01 版本为准。

## 0. 范围与基线

本文提出存储、采集、读取接线和分阶段验收方案。迁移、写入函数、Reader 接线和运维采集另单实施。本轮只做静态核对，现场数据与生产接线均待后续验收。真实调用麦蕊、生产部署、删除用户数据、对外发送、解除 HALT、恢复出网和 `backfill --apply` 由用户本人批准。回执、日志和公开仓库只留允许公开的元数据或虚构夹具。依据 `docs/threat-model.md:35`、`docs/threat-model.md:45`、`docs/threat-model.md:52`。

采用 G-BE-READERS-4 的 HTTP 读取契约、本人日报共用批量读取约定与任务分工。见 `team/reports/G-BE-READERS-4-contract.md:14`、`team/reports/G-BE-READERS-4-contract-snapshot.md:5`、`team/tasks/G-BE-READERS-4.md:3`。

| 旧表 | 当前列与键 | 结构出处 |
| --- | --- | --- |
| `market.fund_flows` | `code, trade_date` 为主键，`payload` 可空，`fetched_at` 默认当前时刻；缺来源、许可和可见版本。 | `src/backend/app/db/tables/market.py:542`、`src/backend/migrations/versions/0001_baseline.py:558` |
| `market.financial_reports` | 主键 `id`，唯一键 `(code, report_type, period_end, payload_hash)`。已有 `payload, announce_date, available_from, first_seen_at, last_seen_at`；缺来源、许可和重述链。 | `src/backend/app/db/tables/market.py:523`、`src/backend/migrations/versions/0001_baseline.py:541` |
| `market.factor_values` | 主键 `(code, trade_date, factor_id)`。已有 `value, calc_version, fetched_at, available_from, first_seen_at`；缺来源、许可和因子集版本。 | `src/backend/app/db/tables/market.py:554`、`src/backend/migrations/versions/0001_baseline.py:518` |
| `market.announcements` | 主键 `id`，唯一键 `(code, published_at, title)`。已有 `source`（默认 `mairui`）、`first_seen_at` 和公告元数据；缺许可、发布时间精度及可见版本。 | `src/backend/app/db/tables/market.py:570`、`src/backend/migrations/versions/0001_baseline.py:486` |

上一轮只读报告记录该测试库四表各为 0 行，本轮未复测，也不据此推定其他环境为空。静态核对未见四表的正式写入方或任务注册；探针用于取证，`sample-data.sql` 里的因子行是隔离恢复演练库的虚构夹具。见 `team/reports/G-BE-READERS-4-contract.md:44`、`team/reports/G-BE-READERS-4-contract.md:48`、`team/reports/G-BE-READERS-4.md:5`、`team/reports/G-BE-READERS-4.md:11`、`src/backend/app/workers/jobs.py:408`、`src/backend/probes/_helpers.py:5`、`deploy/db/drill/sample-data.sql:41`。

四个个股 API 的默认工厂仍用占位 Reader。仅建立新表不会改变正常请求的空态。见 `src/backend/app/api/v1/security_fund_flows.py:112`、`src/backend/app/api/v1/security_financials.py:81`、`src/backend/app/api/v1/security_factors.py:82`、`src/backend/app/api/v1/security_announcements.py:132`。

#617 未合入本地基线。下文按本地 `origin/docs/g-arch-report-inputs` 的 `05d6e771` 引用。
任务中的「§2.3/F27」在该版对应 §2.2，§2.3 是 `f.sw_l1`。
日报公式、窗口和验收以该分支原节为准。见 daily-report-inputs.md §2.1–§2.4，#617 分支（`docs/contracts/daily-report-inputs.md:42`、`docs/contracts/daily-report-inputs.md:48`、`docs/contracts/daily-report-inputs.md:54`、`docs/contracts/daily-report-inputs.md:60`）。

## 1. 归属与版本表

### 1.1 迁移取舍

建议保留旧表，新增 `market.fund_flow_versions`、`market.financial_report_versions`、`market.factor_value_versions`、`market.announcement_versions`，由后续阶段分别建立。各表写入函数和 Reader 显式使用新表，旧行原地保留。没有逐行原始取数凭证时，不补证书、不复制到新表。旧公告的默认 `source` 也不足以证明归属。现有排除规则见 `src/backend/app/marketdata/datasets.py:1`、`src/backend/app/db/tables/market.py:581`。

原地加列并重建键可以沿用表名，但必须兼容其他环境的无归属行，替换旧唯一键，并验证资金流与因子所在超表的键、索引、锁和回退。新表可直接用严格约束并把旧表留作回退边界，代价是改表映射和读取接线。建议新表首期用普通表，按获准覆盖和实测容量决定分区。旧超表定义见 `src/backend/migrations/versions/0001_baseline.py:35`。

现状参照分两处。日线行的 `source/source_licence_id` 可空且未设外键，日线 outbox 另有非空证书、回执和幂等键。盘中 `intraday_universe` 则已使用证书 FK 和含证书维度的键。新表采用日线的当前许可过滤与盘中的 FK 模式。见 `src/backend/app/db/tables/market.py:362`、`src/backend/migrations/versions/0032_tb127_daily_bars_source_columns.py:7`、`src/backend/app/db/tables/daily_bars.py:9`、`docs/contracts/daily-bars-source.md:237`、`src/backend/app/db/tables/realtime.py:33`。

### 1.2 共用列与回执

以下为拟议约束。除明确可空外，表中列均为 `NOT NULL`。基础日期和时间一律分别用 `date` 与 `timestamptz`，交易日及日期参数按北京时间解释。

| 共用列 | 约束与用途 |
| --- | --- |
| `source text, source_licence_id uuid` | 首期 `CHECK (source = 'mairui')`。许可 FK 指向 `app.user_data_licences.id`，使用 `ON DELETE RESTRICT`，无默认许可或来源。另源先裁定授权及归属规则，再扩白名单。 |
| `fetched_at, first_seen_at, ingested_at` | 显式记录原始响应取得、该版本首次可信观测、耐久入库时刻；无可信前序观察时 `first_seen_at = fetched_at`。时间完整且 `first_seen_at <= fetched_at <= ingested_at`，重跑保留原值。 |
| `available_at` 或 `available_from` | 两者同为内部可见时刻，每表只用其一。下限为 `fetched_at`、`first_seen_at`、`ingested_at` 及各表业务门槛、依赖可见性的最晚者。共用 CHECK 至少锁定 `available_* >= ingested_at`。 |
| `batch_id uuid, receipt_id uuid` | FK 连到本方案的持久批次、采集回执。回执保留脱敏端点模板、授权范围、请求窗口、尝试与收件时点、结果、证据摘要、覆盖状态、规范化版本。行及回执以复合 FK 对齐 `(source, source_licence_id, batch_id, receipt_id)`。 |
| `payload_hash text, revision integer` | CHECK 为规范化的 SHA-256 十六进制摘要、`revision > 0`。摘要覆盖影响读结果的业务内容以及定稿、重述、时间精度和映射版本等证据语义，不含抓取时间、批次或回执 ID。原始响应摘要单存。 |
| `observation_key text` | 来源可追溯的稳定事件标识，缺供应商版本令牌时以持久回执及规范化记录身份构造；同一持久观察的重放保持该键。 |

批次按来源、证书和获准窗口登记，回执在发请求前记录尝试，响应后固化。
一个回执可对应多行，成功空窗也有回执。拟议批次唯一键为 `(source, source_licence_id, batch_id)`，回执另加 `receipt_id` 唯一；每个回执归同来源、同证书批次。
发前计划与发后响应经同一尝试标识关联。校验由服务端从授权计划和真实请求记录取许可，禁止用任务传参或读请求中的证书替代。

入库记录须证明已提交的版本与覆盖声明在同一可读发布点生效。
尚未可靠登记提交或发布时点的版本留在待核区。事务开始时间、业务日期和补录日期都不能充作提交证据。
隔离、来源指纹及迟到修订参考 `docs/contracts/intraday-ownership.md:7`、`docs/contracts/intraday-ownership.md:60`、`docs/contracts/intraday-ownership.md:86`。

每表业务键 `K` 均以 `(source, source_licence_id)` 起首。主键或唯一键含 `(K, revision)`，另设唯一 `(K, observation_key)` 的观察映射供重放去重。
写入用行或事务锁序列化同一业务键，版本和观察映射一起提交。映射 FK 指向同一 `K` 的版本，并保留本次独立回执。

- 同一观察重放返回既有版本。观察键相同但摘要不同则隔离并记冲突。
- 新观察和当前确认版本内容相同，只登记回执、观察映射及合格覆盖。历史首次可见时刻不移动。
- 只有来源顺序可证的内容变化才追加版本。内容恢复到较早版本的值时，有独立证据也追加。迟到重放旧观察不能成为最新状态。

覆盖按证书、数据集、标的或板块、窗口及粒度登记，标明成功边界、缺失范围、完整性证据和时点。部分成功只登记可证部分。回执与覆盖索引以 `(source, source_licence_id, dataset, subject, available_at DESC)` 起首。覆盖完整、明确无记录才证明零事件，空数组、一次请求成功或分页到末尾均不足以证明完整。参考 `team/reports/G-BE-READERS-4-contract-snapshot.md:10`。

### 1.3 资金流与财务

**资金流**（保留 `code, trade_date, payload, fetched_at` 的语义，来源见 §2.2）。

- `K` 追加 `(code, trade_date)`。以 `(K, revision)` 为主键。把 `payload jsonb` 收紧为非空对象，保留原字段或回执中的原始证据引用；标准化分量单存，可空，记录字段映射和原始单位证明。
- 使用 `available_at`。新增 `is_final boolean`、`is_suspended boolean`（须附停牌证据回执）、`is_correction boolean`、可空 `finality_receipt_id uuid`。CHECK 要求定稿有回执，定稿更正为定稿版。该回执 FK 与行同证书，写入验证它对应同码同日同内容或明确修订。
- 标准化分量与盘后状态均纳入版本摘要。缺单位证明的原始金额可以留审计凭据，展示字段保持空值。
- 查询索引 `(source, source_licence_id, code, trade_date DESC, available_at DESC, revision DESC)`。读取同证同日的可见版本，明示待校准与定稿，存储不靠晚时钟升级旧行。

**财务**（已有字段见 `src/backend/app/db/tables/market.py:523`，身份与版本设计依据 `docs/contracts/finance-inputs.md:10`）。

- 保留 UUID `id`（改为唯一键，非主键）和 `code, report_type, period_end, payload, payload_hash, announce_date, available_from, first_seen_at`。新增共用证据列、`issuer_id, security_class`、`report_period`、`is_restated boolean`，以及可空 `supersedes_id uuid`。合格版本的 `announce_date, available_from` 改为非空；`last_seen_at` 由回执统计取得，版本表省略该列。
- `K` 追加 `(issuer_id, security_class, report_type, period_end)`，以 `(K, revision)` 为主键，`id` 另设唯一（§1.6）。新表不带旧的跨证书哈希唯一规则。
- 规范代码与发行人／股份类别的关系须有时点证据。设唯一 `(K, id)` 供复合自引用 FK `(K, supersedes_id)` 使用，写入验证链无环、顺序向前。
- 保留 `report_type` 的 `balance/income/cashflow/pershareindex` CHECK；`report_period` 限 `q1/h1/q3/fy`。CHECK 要求 `announce_date > period_end`、`payload` 为对象。重述须有前版与更正证据引用；缺少任一证据的记录进入待核区并登记受影响的报告期、表种与缺口。
- 加可空的 `currency, amount_unit, accounting_basis_id, consolidation_scope_basis, restatement_chain_id` 及可比桥接回执引用。只给单位、币种、会计口径和桥接可证的分量出值；按回执保留原字段、归一化版本及依赖。更新披露日或会计基础也要留版本。
- 待核更正以独立的同证书缺口项登记 `K`、首见时点及受影响字段。早于该项可见时点的读取保留旧版；此后按缺口处理受影响分量，直到有证版本可用。键不明的记录只登记可证范围内的覆盖缺口。
- 索引 `(source, source_licence_id, code, report_type, period_end DESC, available_from DESC, revision DESC)`。报告期用于归组排序。Reader 先筛可见版本，再按所需分量合成；可见更正的依赖缺失时，受影响字段为 `null` 或整期留缺，不能绕回旧值。见 `docs/contracts/finance-inputs.md:11`、`docs/contracts/finance-inputs.md:60`、`team/reports/G-BE-READERS-4-contract.md:72`。

### 1.4 因子与公告

**因子**（已有字段见 `src/backend/app/db/tables/market.py:554`）。

- 保留 `code, trade_date, factor_id, value, calc_version, fetched_at, first_seen_at, available_from`。使用共用证据列并新增 `factor_set_version text, category text`，单位、全市场排名及排名覆盖证据可空。新增因子集批次清单，登记合法因子 ID、分类、口径和完整性；可读的 `calc_version` 与 `factor_set_version` 必须可追溯。
- `K` 追加 `(code, trade_date, factor_set_version, factor_id)`，以 `(K, revision)` 为主键；`factor_id` 与分类通过 FK 匹配同证书、同版本的因子集字典。CHECK 约束非空版本字符串，数值有限、名次为正整数，空值附缺失原因。索引 `(source, source_licence_id, code, trade_date DESC, factor_set_version, available_from DESC, revision DESC)`。
- 按同一可见因子集批次取值，禁止跨版本拼集。供应商因子页只接受有证真实因子集。累计复权仍走其已定义的 `app.horizon_input_versions` 与 Reader，行业派生见 §3。见 `src/backend/app/api/v1/security_factors.py:31`、`docs/api-contract.md:1098`、`src/backend/app/db/tables/horizon.py:22`、`src/backend/app/features/horizon_adjust_factors.py:404`。

**公告**（已有字段见 `src/backend/app/db/tables/market.py:570`）。

- 保留 UUID 主键 `id` 作为版本行标识，使用共用证据列与 `available_at`，取消旧 `source` 默认值。新增 `announcement_key text, published_date date, published_precision text`、可空 `published_at timestamptz` 和修订／撤回标记。CHECK 限精度为 `date/time`，只有 `time` 行必须有真实 `published_at`，`date` 行为 NULL；业务日期取原始北京日期。
- `K` 追加 `(code, announcement_key)`，唯一 `(K, revision)`。公告键优先用受证上游标识，其次用已核规范链接；只有无链接且身份明确时用同源规范标题与披露日生成键，歧义留缺。版本筛选后用稳定公告键作 API 展示 ID，索引 `(source, source_licence_id, code, published_date DESC, announcement_key, available_at DESC)`。
- 旧 `summary` 不作为新表公开字段。保留标题、原始类别、级别、格式及允许的链接元数据。HTTP 时间戳投影须对纯日期使用确定的日期显示约定，保留日期精度证据；该投影时间仅用于展示与游标，不作披露时刻或日报证据。白名单和响应字段见 `src/backend/app/api/v1/security_announcements.py:41`、`src/backend/app/api/v1/security_announcements.py:139`、`docs/api-contract.md:1056`。

### 1.5 同一许可、同一时点的 Reader

HTTP 和快照共用基于 `Connection` 的只读批量查询。每次用认证用户及请求时刻解析当前 `active_licence_id`；历史 `as_of` 只收窄数据时点。该函数要求本人、未删除、active、无管理员 hold、已解除暂停且按北京时间未过期；日线已按 `source='mairui'`、当前证书 UUID 和 `fetched_at` 过滤。见 `src/backend/app/marketdata/daily_snapshot.py:242`、`src/backend/app/marketdata/owned_daily_read.py:42`、`docs/contracts/intraday-ownership.md:99`。

按证书、来源、业务窗及完整可见性条件筛选后，再选版、排序、分页及计算覆盖。无许可按 `data_licence_unavailable`，有许可但缺合格来源按 `no_source`，结构不适用时沿用适用性缺口。当前许可变更后，旧证书行、他人行和无归属行均拒读；隐藏证书 UUID、原始载荷与内部回执。Reader 不入队、不出网。见 `src/backend/app/marketdata/datasets.py:23`、`src/backend/app/marketdata/security_types.py:60`、`src/backend/app/marketdata/subresource_read.py:128`。

### 1.6 #622 定案（P1 `*_versions` 表与迁移）

**现状**（`gh pr view 622`，12-01 22:2x 北京）：PR #622 只含本文档（docs-only），作者为架构席账号，状态 OPEN，无评审请求、无评论，主 ci 在头上排队中。P1 的 `*_versions` 表与迁移**不在 #622 内**：#622 只给契约，迁移与写入函数归后端另开 PR（§4），目前尚无该 PR。

**架构裁定（本节即定案，后端可按此直接开迁移 PR，不必等 #622 合入）**

1. **表名与范围**：P1 只建 `market.fund_flow_versions`、`market.financial_report_versions` 及共用 batch／receipt／coverage 账本；P2 再建因子、公告版本表。旧表不改、不迁数据（§1.1）。
2. **主键**：`(source, source_licence_id, <业务键>, revision)`。资金流业务键 `(code, trade_date)`；财务业务键 `(issuer_id, security_class, report_type, period_end)`，另保留 UUID `id` 唯一以供 `supersedes_id` 引用（§1.3）。`revision` 为 `integer > 0`，同业务键内从 1 连续递增。
3. **追加不覆盖**：版本行只 INSERT；业务列、时间列、`payload_hash` 不得 UPDATE，不得 DELETE（回退靠停写与切读，§4）。同内容重放复用既有版本，只登记回执与观察映射（§1.2）。数据库层用触发器或权限拒绝对版本行的 UPDATE／DELETE，具体手段后端定。
4. **时间列**：`fetched_at`、`first_seen_at`、`ingested_at`、`available_at`（财务为 `available_from`）均 `timestamptz NOT NULL`，无数据库默认值（不用 `DEFAULT now()` 冒充证据）；CHECK `first_seen_at <= fetched_at <= ingested_at <= available_*`（§1.2）。资金流另有 `is_final`、`is_suspended`、`is_correction boolean NOT NULL`。
5. **归属**：`source text NOT NULL CHECK (source='mairui')`、`source_licence_id uuid NOT NULL REFERENCES app.user_data_licences(id) ON DELETE RESTRICT`，无默认值。
6. **读索引**：按 §1.3 所列，前缀 `(source, source_licence_id, code, …, available_* DESC, revision DESC)`。
7. **幂等键**：两张观察映射表 `market.fund_flow_version_observations`、`market.financial_report_version_observations` 设唯一 `(K, observation_key)`（K 含 `source, source_licence_id`），请求幂等经回执外键关联到回执的唯一约束（不另设 `request_key` 列）：回执表按 `(source, source_licence_id, dataset, endpoint_template, subject, window_start, window_end)` 唯一（§1.2、§2.3）。
8. **迁移回退**：P1 迁移只新建表、不改旧表；`downgrade` 先查全部新表（两张版本表、两张观察映射表、批次表、回执表），任一表有数据即拒绝执行并报错，全空才 DROP。新表一旦有行，回退一律走「停写＋切回原读取路径」（§4），删表即删用户数据，须用户本人批准。
9. **账本**（账本定案，编排者 12-01 22:42）：批次表 `market.reader_ingest_batches`、回执表 `market.reader_ingest_receipts`。两张 `*_versions` 表的 `batch_id`、`receipt_id`、`finality_receipt_id` 以带 `(source, source_licence_id)` 的复合外键引用这两张表（同证书）；观察映射表的 `batch_id`、`receipt_id` 同样外键引用。回执表保留 `committed_at timestamptz NULL`，读方只认所属回执 `committed_at IS NOT NULL` 的版本；回执已提交后不得改写。
10. **源发布时刻**（账本定案，编排者 12-01 22:42）：两张 `*_versions` 表加 `source_published_at timestamptz NULL`，为空即「未验证」（D8），不另设标志列；CHECK `source_published_at IS NULL OR available_* >= source_published_at`。
11. **迁移号**（账本定案，编排者 12-01 22:42）：第 1–10 条全部并入迁移 0044（PR #630），写入 PR 必须排在 0044 合入之后。
12. **账户清除与只追加（待人类定）**：只追加触发器、证书外键 RESTRICT 与账户清除流程（删除用户数据）冲突。删除用户数据属红线，须编排者与用户本人定案；**写入启用前必须定案**，定案前不得开启任何写入。
13. **清除兼容约束**（账本定案补充，编排者 12-01 22:55；依据团队评审 G-REVIEW-630-ARCH「PURGE-COMPAT」节）：账本内部外键（`batch_id`、`receipt_id`、`finality_receipt_id` 及观察映射表到版本表、回执表的外键）一律 `DEFERRABLE INITIALLY DEFERRED`；证书外键（→ `app.user_data_licences`）保持 `RESTRICT`，不延迟。六张新表（两张版本表、两张观察映射表、批次表、回执表）纳入现行清除机制：只追加触发器走 `app.reject_mutation` 并按 `app.purge_permits`（行属主为 purging 用户）放行，清除 CLI 的触发器允许清单（`TRIGGER_ALLOWLIST`）与 0044 同版更新；**不得**使用会话变量、`session_replication_role` 或专用角色旁路。物理删除还是标注归属失效仍按第 12 条待人类定。补齐（编排者 12-01 23:06；依据 G-REVIEW-630-ARCH「PURGE-COMPAT r2」）：**C1′** 六张表上的全部触发器改绑：UPDATE／DELETE 行级触发器及回执表的 UPDATE 门（可保留 `WHEN (OLD.committed_at IS NOT NULL)`）一律指向 `app.reject_mutation`，TRUNCATE 语句级触发器指向 `app.reject_truncate`（名 `trg_no_truncate`）；不得保留任何指向旧 `reject_*version_mutation` 函数的触发器，删旧函数前先改绑。**C2** `app.purge_row_owner` 照 0027 的链式写法扩展六张表，按 `OLD.source_licence_id` 查 `app.user_data_licences.user_id` 得属主，自行归一化表名，并保留 `aia_maint` 的 EXECUTE；否则返回 NULL，清除被 23001 拒绝。**C4** `TRIGGER_ALLOWLIST` 的六表三元组与 C1′ 实际挂的触发器名逐字一致，与 0044 同版（用例 `test_trigger_allowlist_matches_reader_table_triggers` 锁定）。**验收**（`src/backend/tests/test_readers_4_purge_compat_pg.py`，真实 PG，夹具读 `AIA_TEST_DATABASE_URL`，JUnit 0 skip）：空表清除 `test_purge_execute_passes_with_empty_reader_tables`；目标有数据清除 `test_purge_deletes_target_rows_in_all_six_reader_tables`；旁观用户保留 `test_purge_keeps_bystander_reader_rows_and_rejects_their_delete`；失败回滚 `test_purge_failure_mid_transaction_rolls_back_reader_rows_and_status`。#630 原有 55000／「append-only」断言改为 23001 与 `app.reject_mutation` 报错文案。

**对 `*_versions` 的契约要求（后端迁移 PR 的验收点）**：上列 1–11 与第 13 条全部落在迁移 0044 里（第 12 条待人类定）；同版测试另含「任一新表非空时 downgrade 拒绝」；同版带测试覆盖：UPDATE／DELETE 被拒、重放不增版本、内容变化 `revision+1`、缺任一时间列或证书 FK 插入失败、换证后旧证书行不可读；读方 `VersionSource` 适配层按 §2.5 X1–X4 对齐。

**建议定案时间**：契约侧不卡——本节即架构裁定，#622 待主 ci 全绿后由测试复审，**架构评审于 12-02 北京 10:00 前给出**（以 #622 当时头为准）。实际卡点在**后端尚未开迁移 PR**：后端可即刻按本节开工，无需等 #622 合入；迁移 PR 由架构师按上列验收点评审。

### 1.7 #622 P1 核对（核对意见，非签字）

核对对象：PR #622 @933eb7df（`gh pr diff 622` 只含 `docs/contracts/readers-4-write.md`）。**#622 内没有 `*_versions` 迁移或 SQLAlchemy 表定义**，下列「实际列名」均为本文 §1.2／§1.3／§1.6 写定的契约列名；迁移本身待后端 PR 落地后按同一清单复核。未起 DB。

| 核对项 | 结论 | 依据 |
| --- | --- | --- |
| 主键含证书 | 符合：`(source, source_licence_id, <业务键>, revision)` | §1.2「`K` 以 `(source, source_licence_id)` 起首」、§1.6 第 2 条 |
| 追加不覆盖 | 符合：只 INSERT，禁 UPDATE／DELETE，数据库层拒绝 | §1.6 第 3 条、§2.4 ④ |
| `available_at` 与 `fetched_at` | 符合：均 `timestamptz NOT NULL` 无默认，`first_seen_at <= fetched_at <= ingested_at <= available_*` | §1.2、§1.6 第 4 条 |
| 幂等键 | 初稿只在 §1.2／§2.3 文字描述，§1.6 未列表名与唯一键 → 本提交补 §1.6 第 7 条 | §1.2、§2.3、§1.6 第 7 条 |
| 迁移可回退 | 初稿只写「停写切读」，未规定 `downgrade` → 本提交补 §1.6 第 8 条 | §4、§1.6 第 8 条 |

**阻断点**（均为契约文字层面，本提交已修正）

1. 财务主键前后不一：§1.3 写「保留 UUID 主键 `id`、唯一 `(K, revision)`」，§1.6 写主键 `(K, revision)`。已统一为主键 `(K, revision)`、`id` 唯一。
2. 幂等键未落到表结构（同上第 4 行）。已补。
3. 迁移回退未定义，`downgrade` 若直接 DROP 非空表即删除用户数据。已补「仅空表可 DROP，否则拒绝」。

**建议**（不阻断）

- §1.3 资金流列表补 `is_suspended`（已随本提交补上，与 §1.6、§4.4 一致）。
- UPDATE／DELETE 拒绝建议用 `BEFORE UPDATE OR DELETE` 触发器加写入角色只授 INSERT，二选一由后端定。
- 首期普通表；资金流行数随覆盖增长后再评估分区（§1.1）。
- 后端迁移 PR 同版附 §1.6 验收测试，读方 `VersionSource` 适配按 §2.5 X1–X4 一并改。

**定案时间**：契约层阻断已在本头修正；#622 待主 ci 全绿、测试复审后，**架构评审于 12-02 北京 10:00 前给出**。真正卡点是后端 P1 迁移 PR 尚未开（卡在后端），可即刻按 §1.6 开工，无需等 #622 合入。

## 2. 写入链与补采

### 2.1 申请、扣额和停采

拟议流程：按数据集、本人许可、端点和窗口登记授权 → 本地盘点缺口并生成请求计划 → 共享出网准入及扣额 → 固化回执 → 规范化和版本写入 → 发布可读覆盖。请求前核实许可和授权，提交前再核实归属及许可状态，拒绝撤销、换证或超范围写入。采集器与数据库角色按数据集收口，重放与正常采集共用写入函数。读取端的空态不会触发采集。许可与共享出口依据 `docs/threat-model.md:35`、`src/backend/app/ingest/egress.py:216`、`src/backend/app/ingest/egress.py:556`。

后端按表提供明确的写入入口，建议命名 `upsert_fund_flows`、`upsert_financial_reports`、`upsert_factor_values`、`upsert_announcements`。
各入口校验回执与标的范围，按业务键返回新增、复用或隔离结果。调度、CLI 和重放调用同一入口，保留同样的归属、时间与版本约束。

各通道本次许可、实际额度和排程频率 **未验证（U2）**。运维先核本人授权的端点、档位和计费权重，读取共享余额与例行／实时预留，再按最小必要窗口估请求数和成本。批准后的预算取授权上限、端点限制、证书余量及共享剩余额度中的最严者，逐次扣额，小批串行，让路例行和实时。额度未知或拟超支时不发。名单批次额度仅属名单，T003 档位记载只作核对依据。见 `docs/contracts/daily-lists-batch.md:5`、`docs/contracts/daily-lists-batch.md:20`、`src/backend/app/ingest/core.py:268`、`docs/mairui-fit-matrix.md:72`；见 daily-report-inputs.md §E③、U02，#617 分支（`docs/contracts/daily-report-inputs.md:214`、`docs/contracts/daily-report-inputs.md:223`、`docs/contracts/daily-report-inputs.md:234`）。

- **共享暂停（t692／#590）**。103／HTTP 429 或频率型 503 当批即停，记未发送余项及暂停原因，通过共享链路持久化暂停，其他使用同一许可的采集遵守该暂停。本方案的例行采集不因这些响应写永久 HALT。403 仅限该接口，102 停用证书，101 按额度规则，普通 5xx／超时走共享熔断；暂停无法持久化时拒绝续采。依据 `docs/contracts/daily-lists-batch.md:22`。主线已见响应分类与持久化实现，不能据此认定新任务已经接入。见 `src/backend/app/ingest/upstream.py:35`、`src/backend/app/ingest/upstream.py:81`、`src/backend/app/ingest/egress.py:535`、`src/backend/app/ingest/egress.py:737`。
- **日线 HALT 边界**。`mairui-daily-bars.HALTED` 是日线路径默认标志，例行日线有自己的标志；共享 `mairui_get` 检查调用方传入的 STOP/HALT，日线契约另规定其批次停机及人工恢复。名单契约明确与日线链路分开。架构师 G-ARCH-1130-HALT-SCOPE 已裁定：`mairui-daily-bars.HALTED` 与 `mairui-daily-bars-routine.HALTED` 是**日线数据域**闩，按例行／非例行域生效，不按端点或账本名区分；`mairui-daily.HALTED` 与 `probes/results/STOP` 是共享出口闩，`mairui_get` 只看调用方传入的 stop/halt 路径（`src/backend/app/ingest/daily_lists.py:45`、`src/backend/app/ingest/daily_lists.py:46`、`src/backend/app/ingest/daily_bars.py:57`、`src/backend/app/ingest/daily_bars.py:58`、`src/backend/app/ingest/egress.py:595`）。D3（已裁，编排者 12-01 22:32）：每条新数据链（四表、板块）各设自己的域闩，同时遵守共享 STOP（`probes/results/STOP`）、共享 `mairui-daily.HALTED` 与共享暂停（#590）；不得以换入口、换账本名或换数据集名绕过任何既有停机；清除任何闩仍须人类本人确认。上线前用假传输确认范围，禁止自动清除任何 HALT。见 `src/backend/app/ingest/daily_bars.py:57`、`src/backend/app/ingest/daily_bars.py:434`、`src/backend/app/ingest/daily_bars.py:534`、`src/backend/app/ingest/egress.py:595`、`docs/contracts/daily-bars-source.md:656`、`docs/contracts/daily-lists-batch.md:5`、`docs/contracts/C2-successors.md:53`。

### 2.2 逐表来源和预算口径

端点只列脱敏模板。仓库历史观察只证明当时样本，当前本人授权和生产可用性仍由运维核验。

| 写入 | 候选来源与证据 | 本批预算如何定 |
| --- | --- | --- |
| 资金流 | `/hsstock/history/transaction/{code}` 支持成对 `st/et`，另有 `/hsstock/history/transaction/{yyyymmdd}/{code}` 单日候选。区间上限 365 自然日是文档记载，单日与区间有历史字段对照。见 `src/backend/probes/p03_moneyflow.py:6`、`docs/handover/team/reports/T003-mairui-capability.md:59`、`docs/handover/team/reports/T-B81.md:7`。 | **未验证（U2/U4）**。按缺口代码乘实际分段窗口计请求；核端点权重、历史深度和上游定稿后才确定例行与补采分别的排程。 |
| 财务 | `/hsstock/financial/{income\|balance\|cashflow\|pershareindex}/{code.市场}`；`capital` 有探针出处，但独立落本人股本凭据，沿用财报类型约束。T003 历史样本确认三表有 `plrq`，同报告期多行的更正标记缺证。见 `src/backend/probes/p05_fundamental.py:6`、`docs/handover/team/reports/T003-mairui-capability.md:73`、`docs/handover/team/reports/T003-mairui-capability.md:214`、`src/backend/app/db/tables/market.py:536`。 | **未验证（U2/U5）**。按代码、所需表种及分段窗口计请求；只对授权表种增量取数，重述的重叠复查窗按历史证据定。 |
| 因子 | `/factor/list`、`/factor/all/{code}`、`/factor/history/{factor_id}/{code}`，批量候选 `/factor/batch`。历史文档分别记 all/history 计 5、batch 计 10，未证明本次权益或历史 PIT。见 `src/backend/probes/p06_factors.py:19`、`src/backend/probes/p06_factors.py:30`、`docs/handover/team/reports/T003-mairui-capability.md:82`、`docs/handover/team/reports/T003-mairui-capability.md:217`。 | **未验证（U2/U6）**。按目录、代码、缺失键及窗口分批，按确认的每次计费权重扣共享余额；批量路径接同一准入后才启用。 |
| 公告 | `/hsstock/announcement/{code}`，`t/zt/nr` 有据；上游盘后更新为文档口径，历史样本的 `t` 为日精度。见 `src/backend/probes/p08_news.py:6`、`docs/handover/team/reports/T003-mairui-capability.md:108`、`docs/handover/team/reports/T003-mairui-capability.md:216`。 | **未验证（U2/U7）**。按授权代码和能证实的可拉取窗口估算，核分页／截断、覆盖与刷新后设置排程和最大批量。 |

### 2.3 逐表 upsert、时点和重跑

#### 资金流

写入校验代码、交易日与回执一致，保留原始四字段和单位证据。
API 金额用元，比例为百分数，单位核准后用 `Decimal` 转换一次。分档、分母或源单位缺证的字段留空。见 `docs/api-contract.md:710`、`team/reports/G-BE-READERS-4-contract.md:53`。

| 同码同日的观察 | 拟议处理 |
| --- | --- |
| `fetched_at` 早于交易日北京时间 15:00 | 只能作为盘中证据保留，等到收盘也不能用于盘后展示。 |
| 盘后有证但尚未定稿 | 同内容复用。内容变化追加 `is_final=false` 的待校准版本。 |
| 首次取得正式定稿证据 | 追加 `is_final=true` 版本，即使内容数值相同。 |
| 定稿后再次观察 | 同定稿语义且同内容复用。有证更正追加定稿更正版。无证回撤或变化进入待核区。 |

展示和计算使用各自时点门槛，盘后取得仍需核定稿证据。见 `docs/threat-model.md:41`、`docs/api-contract.md:1054`、`team/reports/G-BE-READERS-4-contract.md:71`。
适配矩阵表述「四字段已实测并定稿」，T-B81 回执仍将定稿时间列为未闭合。本方案仅采用其单日和历史字段对照，逐日定稿凭据列入 U4。见 `docs/mairui-fit-matrix.md:32`、`docs/handover/team/reports/T-B81.md:7`、`docs/handover/team/reports/T-B81.md:8`。
F21 见 daily-report-inputs.md §2.1、U06，#617 分支（`docs/contracts/daily-report-inputs.md:42`、`docs/contracts/daily-report-inputs.md:238`，规格 `docs/strategies/feature_spec.md:291`）。

#### 财务

按受审交易日历计算披露次交易日北京时间 09:30 下限，再结合实际首见、取得、入库与依赖时点设置 `available_from`。
归一化保留披露日、累计期间、币种、单位和原字段依据。API 的 `available_from` 仍是日期展示，历史 `as_of` 以北京日末和请求时刻的较早者为截点。见 `docs/contracts/finance-inputs.md:6`、`docs/contracts/finance-inputs.md:10`、`docs/api-contract.md:708`、`docs/api-contract.md:1053`、`team/reports/G-BE-READERS-4-contract.md:69`、`src/backend/app/reports/dimensions.py:175`。

- 同内容且同披露、会计基础及重述语义的观察复用。
- 可信的修订或披露日期变更追加版本，保留旧版与关联证据。上游同一期多行或差值不能单独证明更正。见 `docs/mairui-fit-matrix.md:31`、`docs/handover/team/reports/T003-mairui-capability.md:214`。
- 缺交易日历、公告日、版本顺序或可比链即登记缺口。累计期间和可比口径按证据选用，页签不拿 TTM 指标代报告期值。见 `docs/contracts/finance-inputs.md:11`、`docs/contracts/finance-inputs.md:60`、`docs/contracts/finance-inputs.md:142`。

#### 因子、公告与补采

**因子。** 同集、同日、同因子内容相同复用，值、单位或计算口径有证变化时追加版本，因子定义或分类变化另发因子集版本。历史端点响应以实际取得、入库和可用时刻入账，不能按 `trade_date` 反推历史当时已知。可用且同日同集的合法全市场排名才出值。见 `docs/api-contract.md:1055`、`docs/handover/team/reports/T003-mairui-capability.md:217`、`team/reports/G-BE-READERS-4-contract-snapshot.md:17`。

**公告。** 同一公告键、同内容复用；有证更正、撤回或时间精度修订追加版本。原始披露日期、真实发布时间、首见和入库独立保留。按自然日展示与全窗风险计算使用各自的边界，F23 的覆盖取得不能依赖 API 分页截断。见 `src/backend/app/api/v1/security_announcements.py:161`、`team/reports/G-BE-READERS-4-contract-snapshot.md:18`。F23 见 daily-report-inputs.md §2.4、U08，#617 分支（`docs/contracts/daily-report-inputs.md:60`、`docs/contracts/daily-report-inputs.md:240`；规格 `docs/strategies/feature_spec.md:305`）。

**重跑与补采。** 按证书、端点、规范化标的和窗口持久化请求幂等键。

- 先回放已有合格回执，再续做已知未发或明确失败并获准的缺口。结果不明先对账，禁止自动重发。发前尝试记录参考 `docs/contracts/daily-lists-batch.md:20`、`docs/contracts/daily-lists-batch.md:58`。
- 换证、扩窗及重新获准均须新批次和独立回执。并发提交同一观察须得到同一结果，成功提交后丢失任务应答时可从持久记录确认。
- 保留旧行及原始可见时点。成功子范围可按覆盖声明继续读取；失败、迟到或不完整回执不能扩充早期覆盖。

补采的 `available_at`（财报与因子用 `available_from`）不得早于 `fetched_at`。
补采行不能进入早于其 `fetched_at` 或有效可见时刻的快照，只服务其后符合截点的新日报。
已冻结日报、快照清单及哈希不回写、不重算。派生输入记录依赖版本、单位、可见及实际计算时刻。
见 `src/backend/app/marketdata/daily_snapshot.py:356`；见 daily-report-inputs.md §5、§5.4 Q-S8，#617 分支（`docs/contracts/daily-report-inputs.md:121`、`docs/contracts/daily-report-inputs.md:206`）。

涉及日线收盘的依赖按该行交易日北京时间 15:00 检查 `fetched_at`，同时满足查询时点及日快照 `FINAL_AFTER` 17:10。见 `docs/threat-model.md:41`、`src/backend/app/marketdata/quotes_read.py:58`、`src/backend/app/marketdata/daily_finality.py:11`。

### 2.4 逐步证据表

对照 `team/reports/G-BE-READERS-4-contract.md:71`（资金流可见证据）与 `team/reports/G-BE-READERS-4-contract.md:72`（财务可见证据）。四表写入链共六步；「账本」指 §1.2 拟议的批次表、回执表和覆盖登记（下称 batch / receipt / coverage），列名为本方案拟议名。实现侧（PR #625 @ea8289e3、PR #626 @9523486b）目前只有读方，写入链六步中前五步**尚无实现**，读方经 `VersionSource` 适配层取版本，默认返回空（`src/backend/app/marketdata/owned_readers.py:272`–`:286` @9523486b）。

| 步骤 | 取得时间证据（列／账本） | 授权归属证据（列／在哪核当前 active 证书） | 修订证据（版本号／是否变更／旧版在哪） | 缺该证据时读方处理 |
| --- | --- | --- | --- | --- |
| ① 取数 | receipt：`requested_at`、`received_at`（发前登记尝试、收件固化）；版本行 `fetched_at` = 该回执 `received_at` | receipt、batch：`source`、`source_licence_id`；发请求前由采集器按授权计划核 `app.user_data_licences` 当前 active（同 `active_licence_id`），不取任务传参 | receipt 存原始响应摘要（`raw_hash`）；本步不产生版本 | 无回执或回执未固化 → 该行不可读（拒读，计缺口 `no_source`） |
| ② 解析／换算 | 版本行 `fetched_at` 沿用①；`first_seen_at`（无前序可信观察时 = `fetched_at`） | 版本行继承回执的 `source`、`source_licence_id`（复合 FK 对齐 receipt） | 规范化版本号 `normalization_version`、原始单位证据引用；入库**只换算一次**为元／股 | 单位未证 → 规范化列为 `NULL`，读方该字段返回 `null` 并计「单位待核」缺口；不在读方换算 |
| ③ upsert | `ingested_at`（耐久入库时刻）；`available_at`／`available_from` = max(可证源发布时刻, `fetched_at`, `first_seen_at`, `ingested_at`, 表业务门槛) | 提交前再核一次证书仍为 active 且未撤销；`(source, source_licence_id)` 为业务键首列 | `revision`、`payload_hash`、`observation_key`；同内容复用、不增版本 | 缺 `ingested_at` 或可见时点 → 拒读该版本（`team/reports/G-BE-READERS-4-contract.md:71`：缺证即排除） |
| ④ 修订版本 | 新版本独立 `fetched_at`／`available_at`；旧版时间不移动 | 修订须同证书；换证即新批次 | `revision+1`，资金流 `is_final`／`is_correction`／`finality_receipt_id`，财务 `is_restated`／`supersedes_id`，公告修订／撤回标记；旧版原行保留在同一版本表 | 新版 `available_at > 截止` → 读方用截止前最新旧版；同键同排序键两版冲突 → 该日／该期计冲突缺口，不回退旧值 |
| ⑤ 停采／暂停 | receipt：结果码、`paused_at`、未发余项；共享暂停记录（t692／#590 共享链路） | 暂停按证书生效；102 停用证书 → 后续读按无 active 证书处理 | 不产生版本；部分成功只登记可证子范围的 coverage | 覆盖未登记的日／期 → `null` + 缺口，不当 0；读方不触发重采 |
| ⑥ 读方可见 | 读方只认版本行 `available_at <= 截止` 且 `fetched_at <= 截止`；资金流另要求 `fetched_at >= 交易日北京 15:00` | 读方每次按认证用户与请求时刻解析当前 active 证书（`ReadScope.for_owner`，`src/backend/app/marketdata/owned_readers.py:36` @9523486b），存储层按 `source_licence_id` 精确过滤 | 取截止前最新可见版本（§4.4 PIT） | 无 active 证书 → `data_licence_unavailable`；有证无合格行 → `no_source`；他人／旧证书／无归属行 → 拒读 |

### 2.5 契约与实现差异（PR #625 / #626）

| # | 契约（本文） | 实现（文件:行 @9523486b，除注明外） | 处理归属 |
| --- | --- | --- | --- |
| X1 | 列名 `source text`、`source_licence_id uuid` | 版本对象用 `provider: DataProvider`、`licence_id`（`owned_readers.py:229`、`owned_readers.py:234`） | 归后端：`VersionSource` 适配层把存储列映射为对象字段即可，契约列名不改 |
| X2 | 版本号 `revision int`；PIT 按 `available_at DESC, revision DESC` 取最新 | 只有 `version_id: str`；资金流按 `(trade_date, first_seen_at)`、财务按 `(announce_date, first_seen_at)` 排序取最新（`owned_readers.py:555`、`owned_readers.py:714`） | 归后端：排序键改为 `(available_at, revision)`，并保留同键并列即冲突缺口的做法 |
| X3 | 入库只换算一次，读方不换算 | 读方接受 `wan_yuan` 并 ×10⁴ 转元（`owned_readers.py:401`–`:409`） | 归后端：换算移到写入链②，读方只收 `yuan`，其它单位一律「单位待核」 |
| X4 | 财务版本带 `fetched_at`、`ingested_at`、`supersedes_id`、`revision` | `FinancialVersion` 无 `fetched_at`／`ingested_at`／`supersedes_id`（`owned_readers.py:248`–`:252`），可见时点取 `max(次开市日 09:30, first_seen_at, available_at)`（`owned_readers.py:665`） | 归后端：补字段并把 `fetched_at` 纳入 max；契约不改 |
| X5 | 资金流可见门槛（§4.4 初稿写「不早于 15:40 候选时点」） | 读方门槛 `fetched_at >= 交易日 15:00`（`owned_readers.py:552`）；15:40 在团队契约中为暂定、未验证（`team/reports/G-BE-READERS-4-contract.md:71`） | 归契约：§4.4 已改为 15:00 硬门槛，15:40 仅作暂定更新时间（未验证） |
| X6 | 停牌日计入窗口长度、不算有效 K，未要求停牌证据行 | 资金流版本有 `is_suspended`，须独立停牌证据（`owned_readers.py:244`、`owned_readers.py:568`） | 归契约：§1.3／§4.4 补 `is_suspended boolean`（须有停牌证据回执），无证据的无行日按缺资金流处理 |
| X7 | X7 已由 #622@933eb7df 撤回。 | — | — |
| X8 | 因子、公告读方按 §1.4 版本表 | `read_factors`／`read_announcements` 恒返回 `_unavailable`（`owned_readers.py:905`–`:924`） | 归后端：P2 接入，当前 fail-closed 与契约一致 |
| X9 | 写入链①–⑤证据（batch／receipt／coverage、`ingested_at`） | 两 PR 均未实现写入链与账本 | 归后端：P1 另单实施；读方在此之前保持空来源 |

## 3. 行业与概念

旧证券主数据的 `industry_codes` 已由迁移删除；本地结构核对未见专门的行业、概念归属与行情表。市场页行业、概念共用只返回空态的 `GET /api/v1/market/sector-flows`。见 `src/backend/migrations/versions/0009_t_b02y_contract_v027.py:18`、`src/backend/migrations/versions/0009_t_b02y_contract_v027.py:192`、`team/reports/G-BE-READERS-4.md:20`、`team/reports/G-BE-READERS-4.md:21`、`src/backend/app/api/v1/sector_flows.py:79`。

### 3.1 拟议表与键

| 表 | 业务列及约束 | 带证书维度的键和读索引 |
| --- | --- | --- |
| `market.industry_memberships` | `code, taxonomy, industry_code, valid_from, valid_to, tree_version`；分类校验已裁定字典，板块及父链匹配同证书树版本。 | `K` 加 `(code, taxonomy, valid_from)`；唯一 `(K, revision)`；索引前缀为来源、证书、代码、分类，随后 `valid_from DESC, available_at DESC`。 |
| `market.concept_memberships` | `code, concept_namespace, concept_code, valid_from, valid_to, tree_version`；允许多概念并存，代码须匹配同证书板块字典。 | `K` 加 `(code, concept_namespace, concept_code, valid_from)`；唯一 `(K, revision)`；按证书、代码／概念和有效期索引，供个股反查和板块成分读取。 |
| `market.industry_index_bars` | `taxonomy, industry_code, index_id, trade_date, is_final`、指数身份映射版本、可空的 OHLC、前收、量额、单位和字段证据。收盘须证实指数身份、单位与定稿；现货板块资金口径另见下节。 | `K` 加 `(index_id, trade_date)`；唯一 `(K, revision)`；按证书、指数、交易日和 `available_at DESC` 索引。 |
| `market.concept_daily_bars` | `concept_namespace, concept_code, trade_date, is_final`、同版身份引用及有证的行情字段。无上游板块价格时价格字段留空。 | `K` 加 `(concept_namespace, concept_code, trade_date)`；唯一 `(K, revision)`；按证书、概念、交易日和 `available_at DESC` 索引。 |

均沿用 §1.2 的来源、许可、回执、哈希、修订与 `available_at`。
两类成分同时支持按证券和按板块读取。另以带许可的版本清单保存树节点与父链，成员引用同证书、同字典版本的节点；板块别名仅供显示。

- `valid_to` 可空，CHECK 为 `valid_to IS NULL OR valid_to > valid_from`，有效期采用左闭右开。
- 按业务有效期和知识时点同时查。同一可见视图同分类行业归属须唯一，同概念的有效区间不能冲突。
- 修订与退出追加版本或明确的终止记录，保留历史视图。仅在覆盖完整时才关闭缺席成员的区间。

没有上游生效日期证明时，当前成分只能从本地首次合格可见后的有效日期建立区间；历史空缺保持空。批次固定树、成分及覆盖标识，迟到部分回执不回填旧快照或产生虚假调出。现有来源只支持当前成分的依据见 `docs/mairui-fit-matrix.md:49`、`docs/mairui-fit-matrix.md:54`、`docs/mairui-fit-matrix.md:57`。

### 3.2 源能力和现有页面

- **归属与板块树**。候选 `/hszg/list`、`/hszg/zg/{code}`、`/hszg/gg/{板块代码}`，覆盖行业与概念；券商概念候选 `/hslt/sectors`。矩阵记录当前成分与周更，实际有效日、树身份、覆盖及采集频率 **未验证（U8）**。`/hscp/sszs` 是指数进出日期的待核线索，不能作为行业历史来源。见 `docs/handover/team/reports/T003-mairui-capability.md:102`、`docs/mairui-fit-matrix.md:49`、`docs/mairui-fit-matrix.md:54`、`docs/mairui-verified.md:4`、`docs/mairui-verified.md:69`。行业分类见 daily-report-inputs.md §2.3、U07，#617 分支（`docs/contracts/daily-report-inputs.md:54`、`docs/contracts/daily-report-inputs.md:239`）。
- **指数与概念日行情**。`/hsindex/list` 和 `/hsindex/history/{code}/{级别}` 是通用指数路径线索，矩阵明确记载麦蕊无申万行业指数行情接口。概念板块可信日 K 来源、指数身份、收盘时效、复权语义、量额单位和覆盖 **未验证（U9）**。无可用中证全指历史源时 F27 保持 `null`。不以名称匹配、证监会板块统计或临时合成指数替代申万序列。见 `docs/handover/team/reports/T003-mairui-capability.md:105`、`docs/mairui-fit-matrix.md:55`、`docs/strategies/feature_spec.md:346`；见 daily-report-inputs.md §2.2、§5.4 Q-S7、U04，#617 分支（`docs/contracts/daily-report-inputs.md:48`、`docs/contracts/daily-report-inputs.md:200`、`docs/contracts/daily-report-inputs.md:236`）。
- **市场板块资金页**。行业候选 `/hibk/zjhhy`、`/hizj/zjh`，概念候选 `/hibk/gnbk`、`/hizj/bk`。候选是盘后板块统计，实际 taxonomy、字段、金额单位及更新频率 **未验证（U10）**。见 `docs/mairui-fit-matrix.md:56`、`docs/handover/team/reports/T003-mairui-capability.md:104`。

建议单设 `market.sector_flow_versions`，按 `(source, source_licence_id, kind, taxonomy_or_namespace, sector_code, trade_date, revision)` 唯一。
按来源、证书、类别、交易日及可见时刻索引，经核验的字典对齐后供 `sector-flows` 使用。
金额与涨跌字段只在单位及口径可证时出值。盘中按 API 契约显示上一交易日的合格盘后版，标实际日期。见 `docs/api-contract.md:716`、`docs/api-contract.md:1057`。

板块请求同样按 §2.1 计额，按树、实际分段成分任务和行情端点分别估请求数，实际预算 **未验证（U2）**。本方案的指数专表用于本人板块输入，若后续需要写 `market.daily_bars`，仍只走 `upsert_daily_bars`。见 `docs/threat-model.md:23`、`docs/threat-model.md:45`、`docs/contracts/multi-source-ingest.md:164`。

## 4. 分阶段交付和验收

每阶段交付一个可独立验收与回退的纵切，相关迁移、写入、Reader 接线和必要测试同版审查。回退先停该阶段排程和写入，再切回该阶段原读取路径及明确缺口，保留已提交版本、回执、已冻结快照和日报；本方案无需删用户数据。后端做迁移、各表唯一写入函数、共用 Reader 与默认依赖接线；REPORT-WIRE 接本人快照和日报消费，按可见证据解除对应键的硬排除；运维准备授权、预算、盘点、执行和采集回执。见 `team/reports/G-BE-READERS-4-contract-snapshot.md:39`、`src/backend/app/reports/dimensions.py:215`，以及 daily-report-inputs.md §E③，#617 分支（`docs/contracts/daily-report-inputs.md:212`、`docs/contracts/daily-report-inputs.md:223`）。

| 交付阶段 | 后端 | 运维采集与独立回退 |
| --- | --- | --- |
| P1 资金流＋财务 | 共用批次、回执及覆盖基础，资金流／财务版本表及写入函数，两个默认 Reader 与快照供数接口。同版测试定稿、更正、并发重跑、补采 PIT 和证书隔离。 | §E③ 核定资金流及财报逐端点授权、单位、定稿和披露首见；按缺口补采并给提交回执。可关 P1 两条链，保留共用基础供后续阶段。 |
| P2 因子＋公告 | 因子集和公告版本表、写入函数、两 Reader；因子守卫改成核验证据，公告空页区分已覆盖和缺源；公告词表及 matcher 版本由日报接线验收。 | 因子先核合法版本、分类和 PIT 窗；公告按 §E③ 交完整窗口与首见凭证。可只关 P2，P1 使用自己的输入和开关。 |
| P3 行业／概念 | 归属、树、指数、概念日行情及板块盘后统计写入，接板块页和行业 Reader；F26 与 F27 各自按依赖验收，可先交有证的子范围。 | §E③ 核证树、成分、盘后统计；指数按 §E① 单独核证源。无合法指数源时停在缺口态。回退 P3 的独立供数，保留 P1/P2 及其快照证据。 |

### 4.1 正常入口逐项验收（待执行）

共同断言为默认工厂与真实路由接线，覆盖本人正例、他人及旧证书、无归属、许可状态变化、窗口边界、真实零与缺覆盖、版本迟到和时区等价。只读请求无调度、无外呼。实现阶段用隔离库虚构夹具与假传输核证，并另记录获批的实际页面与新数据时刻。合成替身与真实来源验收分别记录。见 `team/reports/G-BE-READERS-4-contract.md:132`、`team/tasks/G-BE-READERS-4.md:5`。

各阶段提交回执时，分别记录合成入口结果、获批采集结果和真实页面结果。
运维回执列授权窗口、计划和实际扣额、未发或失败原因、成功覆盖、合格提交时点。后端回执列默认入口、所用合格版本、页面日期与缺口。
线上前置未满足时阶段仍可交付缺口路径与合成结果，实际有数验收继续标待执行。

| 入口 | 后续验收断言及现有入口出处 |
| --- | --- |
| 个股资金流 `GET /api/v1/securities/{code}/fund-flows` | `days` 及 `from/to` 按受审开市日界定，停牌日无行；同日盘中旧记录拒收，后见定稿、修订和真零按证据显示。默认厂与页签见 `src/backend/app/api/v1/security_fund_flows.py:70`、`src/backend/app/api/v1/security_fund_flows.py:112`、`src/frontend/src/pages/stock/StockPage.tsx:102`、`src/frontend/src/api/marketQueries.ts:187`。 |
| 个股财务 `GET /api/v1/securities/{code}/financials` | 报告期筛选、限额和 `as_of` 走默认路径；披露下限、真实首见及后到重述分开断言；跨表依赖不凭报告期凑齐。见 `src/backend/app/api/v1/security_financials.py:56`、`src/backend/app/api/v1/security_financials.py:81`、`src/frontend/src/api/marketQueries.ts:179`。 |
| 个股因子 `GET /api/v1/securities/{code}/factors` | 真正可核因子集、分类、版本、计数与日期一致；来源缺失回空态，原合成因子不得暴露。验证现有空态专用守卫替换后的真实 HTTP 正例。见 `src/backend/app/api/v1/security_factors.py:82`、`src/backend/app/api/v1/security_factors.py:99`、`src/frontend/src/api/marketQueries.ts:195`。 |
| 个股公告 `GET /api/v1/securities/{code}/announcements` | 北京披露日边界、稳定排序与游标、白名单、日期精度、已覆盖空页与未知覆盖分别断言；F23 的输入读取不受页签分页影响。见 `src/backend/app/api/v1/security_announcements.py:139`、`src/backend/app/api/v1/security_announcements.py:189`、`src/backend/app/api/v1/security_announcements.py:204`、`src/backend/app/api/v1/security_announcements.py:215`、`src/frontend/src/api/marketQueries.ts:203`。 |
| 市场行业页 `GET /api/v1/market/sector-flows?kind=industry` | 切换到行业，核本人类别、真实 taxonomy、排序、交易日、缺口和字段来源；同名不同分类隔离。见 `src/frontend/src/app/routes.tsx:42`、`src/frontend/src/pages/market/MarketPage.tsx:127`、`src/frontend/src/api/marketQueries.ts:220`、`src/backend/app/api/v1/sector_flows.py:79`。 |
| 市场概念页 `GET /api/v1/market/sector-flows?kind=concept` | 切换到概念，taxonomy 为 null，概念代码与行情来源有证，部分覆盖能展示，缺源和无许可空态区分。见 `src/frontend/src/pages/market/MarketPage.tsx:161`、`src/backend/app/api/v1/sector_flows.py:43`、`docs/api-contract.md:1057`。 |

### 4.2 日报四键的验收引用

经本人快照和正常日报入口逐键取证，报告详情为 `GET /api/v1/daily-reports/{date}`，前端对应日报详情页。当前四键共同被硬排除，接线只解除证据和原节验收通过的键。见 `src/backend/app/api/v1/daily_reports.py:77`、`src/frontend/src/app/routes.tsx:36`、`src/backend/app/marketdata/daily_snapshot.py:167`、`src/backend/app/reports/dimensions.py:215`。

| 阶段 | 日报键 | 口径与验收 |
| --- | --- | --- |
| P1 | F21 `f.main_net_20d` | 见 daily-report-inputs.md §2.1、§E③、U06，#617 分支（`docs/contracts/daily-report-inputs.md:42`、`docs/contracts/daily-report-inputs.md:225`、`docs/contracts/daily-report-inputs.md:238`）。 |
| P2 | F23 `f.ann_risk_count_10d` | 见 daily-report-inputs.md §2.4、§E③、U08，#617 分支（`docs/contracts/daily-report-inputs.md:60`、`docs/contracts/daily-report-inputs.md:227`、`docs/contracts/daily-report-inputs.md:240`）。 |
| P3 | F26 `f.sw_l1` | 见 daily-report-inputs.md §2.3、§E③、U07，#617 分支（`docs/contracts/daily-report-inputs.md:54`、`docs/contracts/daily-report-inputs.md:224`、`docs/contracts/daily-report-inputs.md:239`）。 |
| P3 | F27 `f.ind_rs20` | 见 daily-report-inputs.md §2.2、§5.4 Q-S7、§E①／③、U04，#617 分支（`docs/contracts/daily-report-inputs.md:48`、`docs/contracts/daily-report-inputs.md:200`、`docs/contracts/daily-report-inputs.md:220`、`docs/contracts/daily-report-inputs.md:224`、`docs/contracts/daily-report-inputs.md:236`）。 |

### 4.3 dimensions:219 接入裁定（架构师）

现状：`scalar()` 对 `f.main_net_20d`、`f.ind_rs20`、`f.sw_l1`、`f.ann_risk_count_10d` 一律返回 `unit_identity_or_frozen_producer_unverified` 硬缺口；快照 `_instrument()` 只带 bars/gaps，读端从 `raw.factors`、`raw.scalars`、`raw.announcements` 取值。见 `src/backend/app/reports/dimensions.py:219`、`src/backend/app/reports/dimensions.py:120`、`src/backend/app/reports/dimensions.py:329`、`src/backend/app/marketdata/daily_snapshot.py:167`。

共同前提（每键都须满足，缺一保持硬缺口）：

1. **快照位置**：owned 快照已移出实例／lifecycle 循环，无策略用户也建（#617 §5.4 Q-S1，`src/backend/app/workers/daily.py:130`）；禁止以建实例或启用策略过验收。
2. **归属**：输入行来自 §1 版本表，`source='mairui'` 且 `source_licence_id` 为快照时点的当前 active 证书；旧无归属表、他人或旧证书行不进快照。`tdx_local` 不进快照、不进因子、不作预热（#617 §5.4 Q-S5）。
3. **PIT**：派生行 `available_at` = 所有依赖版本可见时点与实际计算时点的最大值，且 ≤ 快照截点；补采行按 §2.3 只服务其后新日报。
4. **空值**：有效样本不足、任一依赖缺失或单位未证 → `null` 并写缺口原因，不当 0；只有覆盖完整且无事件才可为 0（仅 F23）。
5. **逐键放开**：`dimensions.py:219` 的集合按键移除，每移除一键须带该键的同版测试与架构师签字；不得四键一次放开。

| 键 | ① 数据来源 → 快照挂载 | ② 放开前提（共同前提之外） | ③ 未满足时 |
| --- | --- | --- | --- |
| F21 `f.main_net_20d` | `market.fund_flow_versions`（§1.3）→ 派生任务（后端，建议 `app/features/fund_flows.py`）→ 快照 `scalars`，`basis` 带 20 个开市日所用版本 id、定稿回执与单位证据 | §E③ 已核原始单位与盘后定稿时刻（#617 §5.4 Q-S6，U4/U06）；每个参与日为定稿版；口径与有效 K 规则见 #617 §2.1；不得用 `market.factor_values` 的 `main_20d_net` 代入 | 硬缺口 |
| F27 `f.ind_rs20` | `market.industry_index_bars` + 中证全指日线 + 当日 F26 归属（§3）→ 派生任务（建议 `app/features/sector_strength.py`）→ `scalars` | 基准为中证全指，有可授权历史源（#617 §5.4 Q-S7，U9）；行业指数与基准各有 D 与 D−20 合格收盘；F26 已放开 | 硬缺口；无源期间恒 `null`，**不以沪深 300 替代** |
| F26 `f.sw_l1` | `market.industry_memberships`（§3.1，D 日可见、有效期覆盖 D）→ `scalars`（类目值；`feature_catalog` 单位登记方式 **未验证**） | 申万一级树身份与周版覆盖已核（U8/U07）；当前成分只能自首次合格可见日起生效，历史空缺保持空 | 硬缺口 |
| F23 `f.ann_risk_count_10d` | `market.announcement_versions`（§1.4）+ 覆盖登记 → 派生任务（建议 `app/features/announcement_risk.py`，T-R23 v2.1 冻结 matcher）→ `scalars`；同批公告条目另挂 `raw.announcements` 供 news 证据 | 10 开市日窗口覆盖完整、首见时点可证（U7/U08）；F23 v2.1 正式留出验收通过（#617 §2.4）；覆盖完整且无命中才为 0 | 硬缺口 |
| 复权因子 `raw.factors` | `app.horizon_input_versions`（`produce_adjust_factors` → `read_adjustment_factors` → `to_prepare_factors`）→ 快照 `factors`；`market.factor_value_versions` 的供应商因子**不**进 `raw.factors` | 权息来源与窗口无洞（#617 §E①）；仅绑定证书的麦蕊日线作参考收盘 | `raw.factors` 为空，qfq 相关键按现有缺口 |
| 公告 `raw.announcements` | `market.announcement_versions` → 快照 `announcements`（`published_at` 投影 + `first_seen_at` + 白名单链接） | 同 F23 覆盖登记；日期精度按 §1.4 投影，不作披露时刻证据 | 不挂，news 维度保持缺证据 |

依据：`src/backend/app/features/horizon_adjust_factors.py:285`、`src/backend/app/features/horizon_adjust_factors.py:404`、`src/backend/app/features/horizon_adjust_factors.py:474`；F21/F23/F26/F27 口径以 #617 原节为准，本节只定接入位置与放开条件。

### 4.4 最小读取契约

最小读取契约是 Reader（个股页签与日报快照共用）对四张版本表的最低读取要求，后端同轮确认。表结构与写入链见 `docs/contracts/readers-4-write.md` §1–§2（PR #622）。HTTP 字段形状以 `docs/api-contract.md:708`、`docs/api-contract.md:710`、`docs/api-contract.md:712`、`docs/api-contract.md:714` 为准，本节不改字段名。

**共用规则（四表都适用）**

- **许可归属**：每行带 `source text NOT NULL`、`source_licence_id uuid NOT NULL`（FK `app.user_data_licences.id`）。读方每次按认证用户和请求时刻解析当前 active 证书，只读 `source='mairui' AND source_licence_id = <当前 active 证书>` 的行；旧证书行、他人行、无归属旧表（`market.fund_flows` 等）一律不读，结果按 `data_licence_unavailable` / `no_source` 返回。口径同 `src/backend/app/marketdata/owned_daily_read.py:42`。证书 UUID 不出响应。
- **单位**：金额一律**元**（CNY，不用万元），数量一律**股**（不用手），比例为百分数。源单位未核实的字段标「未验证」，此时规范化列留 `NULL`、原值只留审计凭据；核实后在入库时**只换算一次**（`Decimal`），读方不再换算。
- **可见时点 `available_at`**（财务、因子沿用列名 `available_from`，语义相同）：取 `max(源发布时刻（有源且可证时）, fetched_at, 表的业务门槛)`。可见时点公式（已裁，编排者 12-01 22:32）；源发布时刻缺失或不可证时取 `max(fetched_at, 表的业务门槛)`，并在回执中标「未验证」；**不得**用交易日、报告期或公告日（日期）当作可见时点；任何情况下不早于 `fetched_at`。
- **修订**：一律追加版本行（`revision` 递增，`payload_hash` 区分内容），不覆盖、不删除旧版。
- **PIT 选版**：对每个业务键，读方取 `available_at <= 截止时点` 的最新版本（按 `available_at DESC, revision DESC`）。HTTP 截止＝请求时刻（财务 `as_of` 再收窄）；日报截止＝快照截止 T。补采行只进 `fetched_at` 之后的快照。
- **空值**：缺行、缺分量、单位未证 → `null`，不当 0。

| 表 | ① 读方字段及类型 | ② 业务键（同证书内） | ③ 单位 | ④ 业务门槛与修订 |
| --- | --- | --- | --- | --- |
| 资金流 `market.fund_flow_versions` | `code text`、`trade_date date`、`amount numeric NULL`、`main_net / super_large_net / large_net / medium_net / small_net numeric NULL`、`main_net_pct numeric NULL`、`is_final boolean`、`is_suspended boolean`、`available_at timestamptz`、`revision int`；原始四字段 `zmbtdcje/zmbddcje/zmstdcje/zmsddcje` 作审计凭据 | `(code, trade_date)` | 金额元、`main_net_pct` 百分数（`docs/api-contract.md:710`）；麦蕊原始金额单位、分档阈值、占比分母 **未验证**（`docs/strategies/feature_spec.md:292`、U4）。`main_net` 及四个分档净额的源单位未验证；不得依据公开因子页 `main_20d_net` 的「元」推断原始四字段的单位（T-B81 实测两者不等价）；核实前规范化列为 NULL，原始四字段只留作审计凭据 | 门槛：`fetched_at >= 交易日北京 15:00`，15:00 前取得的只作盘中证据；15:40 为暂定更新时间（`docs/strategies/feature_spec.md:294`），**未验证**；停牌日以 `is_suspended=true` 版本并附停牌证据回执表示；定稿以独立回执追加 `is_final=true` 版，定稿后有证更正追加版本 |
| 财务 `market.financial_report_versions` | `code text`、`report_type text`（`balance/income/cashflow/pershareindex`）、`period_end date`、`report_period text`、`announce_date date`、`available_from timestamptz`、`is_restated boolean`、`supersedes_id uuid NULL`、规范化分量 `numeric NULL`、`currency text NULL`、`amount_unit text NULL`、`revision int` | `(issuer_id, security_class, report_type, period_end)` | 金额元、`eps/bvps` 元/股、`*_pct` 百分数，累计口径（`docs/api-contract.md:708`）；`net_profit` 取 `income.gsmgsyzzdjlr`（归母，累计口径），该字段源单位为元，样本级已实测（`docs/strategies/feature_spec.md:441`，600519／000001），入库不换算，并按 `docs/plan.md:1387` 做 `unit_mismatch` 守卫；`operating_cash_flow` = `coalesce(cashflow.jyhdcsdxjlxj, cashflow.jyhdcsdxjlje)`，按分量记 `basis.ocf_field`，现金流量表源单位 **未验证**（同表存在标「万元」的字段），核实前为 NULL；其余财务字段、其余端点及币种的源单位映射 **未验证**（U5） | 门槛：公告日下一开市日北京 09:30（`src/backend/app/reports/dimensions.py:175`）；重述／更正追加版本并以 `supersedes_id` 链接前版，不覆盖 |
| 因子 `market.factor_value_versions` | `code text`、`trade_date date`、`factor_set_version text`、`factor_id text`、`category text`、`value numeric NULL`、`unit text NULL`、`market_rank int NULL`、`market_rank_pct numeric NULL`、`calc_version text`、`available_from timestamptz`、`revision int` | `(code, trade_date, factor_set_version, factor_id)` | 每个因子的单位、排名方向与样本数 **未验证**（`docs/api-contract.md:712`、U6）；`factor_id` 原样存接口实返 ID，不做别名映射（例：实返 `ev_ebit`，文档名 `ev_ebitda`，见 T003 GAP7），文档与实返不一致的因子口径与单位记未验证；单位未证的因子 `value` 读方返回 `null`；金额类因子核实后按元、数量类按股入库 | 同集同日同因子取最新可见版；不跨 `factor_set_version` 拼集；历史端点回填按实际 `fetched_at` 入账，不按 `trade_date` 反推 |
| 公告 `market.announcement_versions` | `code text`、`announcement_key text`、`published_date date`、`published_precision text`（`date/time`）、`published_at timestamptz NULL`、`title text`、`category_raw text NULL`、`level_raw text NULL`、`url text NULL`、`first_seen_at timestamptz`、`available_at timestamptz`、`revision int`、撤回标记 | `(code, announcement_key)` | 无数值单位；日期按北京日期，`date` 精度的行 `published_at` 为 `NULL` | 门槛：`available_at >= first_seen_at`；纯日期公告不得以披露日 00:00 作可见时点；更正、撤回、时间精度修订追加版本 |

**20 日完备口径（F21 及任何 20 日资金流窗口）**

- 窗口＝截止 D（含）向前**连续 20 个开市日**，以受审 `market.trading_calendar` 为准；日历在窗口内缺覆盖 → 整体 `null`（不自行补日）。
- 停牌日：按可信日线判定为当日无成交的开市日，计入 20 日窗口长度，但**不算有效 K**，也不要求有资金流行。
- 有效 K：窗口内有成交的开市日。有效 K **< 15 → `null`**；任一有成交日缺资金流行或缺任一所需分量 → 整体 **`null`**（不当 0）。见 `docs/strategies/feature_spec.md:291`–`docs/strategies/feature_spec.md:296`。
- 每个参与日须为定稿版且 `available_at <= 截止`；单位与盘后定稿时刻核实前（#617 §5.4 Q-S6），F21 保持硬缺口。完整公式与验收以 daily-report-inputs.md §2.1（#617 分支）为准。

## 5. 裁定项（D1、D3、D8 已裁，编排者 12-01 22:32；其余待裁）

| 编号 | 问题 | 建议 |
| --- | --- | --- |
| D1 | 新表命名、与 #617 §E③ 旧表名和快照存证的关系 | **已裁（已裁，编排者 12-01 22:32）**：以 #622 新表名（`market.*_versions`）为准；#617 §E③ 的旧表名由架构师另在 #617 修订，实施时不做映射。日报仍只消费本人冻结快照，保留来源版本与回执指针。 |
| D2 | 可见时点凭证及授权撤销竞态 | 后端选择可核的提交／发布凭证，测试迟提交、并发重跑、撤销与队列重放。缺证版本不可读。保留合格旧回执用于重放。 |
| D3 | 新链与日线域 HALT 的关系 | **已裁（已裁，编排者 12-01 22:32）**：每条新数据链各设自己的域闩，同时遵守共享 STOP 和共享暂停（#590），不得换名绕过；清任何闩仍须人类确认。开启排程前用假传输锁定矩阵。 |
| D4 | 首轮授权、调用上界及回执留存 | 由运维按 §2.1 提逐端点加权预算、范围、刷新及私人证据留存方案，用户批准真实调用后才执行。 |
| D5 | 资金流定稿与财务重述判据 | 资金流要求逐日定稿证据和可复核单位，财务要求有披露、身份及重述链。业务或元数据冲突时保留缺口交源核验。 |
| D6 | 因子集、公告身份与 F23 正式发布 | 因子合法集、分类与单位由研究和架构登记；公告分页时点与日期投影由后端裁定，F23 按 #617 原节独立验收。 |
| D7 | 行业/概念身份、历史与指数源 | 策略研究和运维先核分类树、板块代码与授权指数身份。F27 沿用中证全指，缺源保留空值；板块资金接口仅按已证分类出值。 |
| D8 | 可见时点公式 | **已裁（已裁，编排者 12-01 22:32）**：`available_at = max(源发布时刻, fetched_at, 表业务门槛)`；源发布时刻缺失时取另两项较大值并标「未验证」（§4.4、§2.4 ③）。 |

## 6. 未验证清单

| 编号 | 未验证项 |
| --- | --- |
| U1 | 四表测试库零行报告未在本轮复测；各目标环境的旧行、依赖与容量及新表迁移锁影响，正式写入、正常页面及生产验收均 **未验证**。 |
| U2 | 本次本人端点许可、调用批准、档位、共享剩余额度、端点权重、请求上限、排程和恢复频率 **未验证**。见 daily-report-inputs.md U02，#617 分支（按 U 编号引用）。 |
| U3 | 闩作用域已由 D3 裁定；各新链接入共享 STOP／共享暂停后的跨进程表现 **未验证**，上线前用假传输确认。 |
| U4 | 资金流生产字段映射、原始金额单位、分档阈值、占比分母、历史深度、实际更新与定稿时刻、逐日定稿及更正凭据 **未验证**。见 daily-report-inputs.md U06，#617 分支（按 U 编号引用）。 |
| U5 | 财务报告及股本实际覆盖、刷新、披露首见、发行人／股份类别映射、历史重述和可比链、币种单位及完整字段映射（含经营现金流累计口径） **未验证**。见 daily-report-inputs.md U12，#617 分支（按 U 编号引用）。 |
| U6 | 供应商真实因子集、分类、单位／排名、刷新、历史深度和历史 PIT 以及版本修订令牌 **未验证**。 |
| U7 | 公告新鲜度、窗口完整性、分页／截断、可靠身份和日期精度端到端回执、F23 冻结规则正式留出验收 **未验证**。见 daily-report-inputs.md U08，#617 分支（按 U 编号引用）。 |
| U8 | 申万一级编码、父链、有效期、周版覆盖、概念命名空间与历史成分，含 `sszs` 的指数历史线索 **未验证**。见 daily-report-inputs.md U07，#617 分支（按 U 编号引用）。 |
| U9 | 申万指数、概念板块日 K 与中证全指的可授权来源、身份、时效、覆盖、量额单位及复权语义 **未验证**。见 daily-report-inputs.md U04，#617 分支（按 U 编号引用）。 |
| U10 | 板块盘后统计接口的实测字段、分类对齐、金额单位、覆盖和刷新频率 **未验证**。 |
| U11 | 新表提交／发布时点证据、撤销竞态及重放一致性、公告日期投影和翻页一致性 **未验证**。 |
