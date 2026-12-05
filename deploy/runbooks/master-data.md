# 证券主数据：首次导入（master_bootstrap）

依据 plan §4.6.6、reports/T-A04.md §6。CLI `python -m app.cli.master_bootstrap` 由后端 T-B52 交付；
本 runbook 只管“部署时什么时候、怎样跑它”。

## 1. 原则

- **手动、显式**：首次导入要联网拉上交所、深交所、北交所的公开名单（含深交所改名表、北交所代码对照）。
  `up.sh`、默认 compose 栈、CI 都**不会**触发它。不要 `compose.sh --profile master-bootstrap run …`（会绕过 `--check`、flock、`--confirm-network-fetch` 和 CI 拒绝，T-A98 B2）；只走下面的
  `master-bootstrap.sh`。rc=0 时的离线词表只用第 2 节给出的 worker 命令，**不要用 maint-cli**（与 `wrapup-deploy.md`「主数据首次导入与词表」相同，不得分歧）。
- **不调用麦蕊**：首次导入只用交易所公开列表；麦蕊对账由 beat 日常任务经 `ingest` 做，不属于本步骤。
- **幂等**：库里已有 `status='ok'` 的 `market.master_runs` 记录就跳过；脚本用 flock 防同一项目并发。此时若要补写词表，须走第 2 节 rc=0 的离线 CLI，不要再 `--run`。
- **完成前不开放服务**（plan §4.6.6）：网关对外开放前必须看到“完成”。

## 日常官方名录投递

此入口使用 worker 已挂载的 `MASTER_SNAPSHOT_PATH`。采集席在 worker 外面核实交易所原件和实际
收件时间。经授权的运维将每个来源的一份已完成投递复制到同一卷的
`official-inbox/<交易日>/<来源>.json`。先写同目录临时名，再原子改名。只让可信运维投递，
不将该目录挂给 beat 或 API。beat 按交易日历与 `securities.master.fetch_times` 排队，worker
本地验收。当日槽按当日处理，次日槽只处理上一开市日尚未成功的来源。重试沿任务的交易日，
实际收件时间可以晚于交易日。现有盘后任务时点与旧日报冻结口径不变。

每一投递包含 `format: "aia-exchange-roster/1"`、`source`、ISO `trade_date`、带时区的
ISO `received_at`、`parts` 和 `proof`。两组材料各是若干 `{url, b64, sha256}` 对象，
正文用原始响应字节的 Base64，摘要用原始字节的 SHA-256。URL 作为固定的原件标识，worker
不会访问它。投递校验规则与 URL 构造见 `app.master.roster_delivery`。

| 来源 | 原件 `parts` | 佐证 `proof` |
| --- | --- | --- |
| `sse_list` | 上交所 `sse_list_url("1")`、`sse_list_url("8")` 的完整 A 股段 | `sse_list_url("2")` 的 B 股段与 `sse_stats_url(交易日)` 的原统计 |
| `szse_list` | 1110 目录 tab1 与 tab3 原 XLSX | `sz_stats_url(交易日)` 原 JSON，可含附属空页签 |
| `bse_list` | 按 `bse_page_url(页码)` 标记的全部原 JSONP 页 | `bj_stats_url(交易日)` 的原日报 JSONP |
| `sse_delist`、`szse_delist` | 对应正式终止上市名册，使用来源登记 URL | 空数组。只处理原件明示的生效事件 |

未到或拒收的来源保留上次成功结果。拒收原因和重复观察记在
`market.master_runs.stats.sources`，同一原件的 `master_snapshots.fetched_at` 保留首收。
新上市区间使用有正式上市依据的日期，北交所旧精选层挂牌日只作 `neeq_select` 证据。
当前没有已验证的北交所批量终止名册，缺行不能作为摘牌日期。保留原件及带日期的佐证供复核。
### 日常投递生产者

由桌面批准并配置部署主机的受管时钟，按同一份 `config/securities.yaml` 的
`fetch_times` 调用下列命令。默认按 `Asia/Shanghai` 的 18:00 和 07:30 触发；改配置时
同时更新主机时钟。程序复用 beat 的 15 分钟窗口和交易日历，次日槽取上个开市日。
首次槽早于当天 18:00 时不会取件，以保持消费者的截点规则。

```bash
deploy/scripts/master-bootstrap.sh --deliver-rosters --confirm-network-fetch
```

命令复用现有 `master-bootstrap` profile、项目锁及 CI 拒绝规则，只运行一次，不走首次导入
的“已有记录则跳过”分支。容器只读交易日历，按已核公开端点取件。每个来源在其所有响应收齐
后记录真实时刻，与当日统计和页数一起校验，再写同目录临时件并原子改名。完整来源独立到件，
缺失或拒收留到下次；已存在的文件保留原字节和首收。若遗留投递校验未过，此命令报
`existing_unverified`，交桌面核原件。同一交易日人工投件与本命令须错开。

两个消费槽均保留首次已入库的结果。尚有来源未成功时，worker 沿原交易日只读余源，在约
10 和 20 分钟后各补读一次；三次用尽仍缺的留给后续补槽或指定原交易日重放。
部署主机已有定时设施的安装和启用由桌面负责，代码合入
不会启动新服务或自动登记主机时钟。命令返回 0 表示时段外无任务或目标日来源齐备，
1 表示有来源未到或校验失败；某一来源失败时已封包的其余来源仍可消费。

## 2. 步骤与两种走法

收口部署时的顺序见 `wrapup-deploy.md`（先备份、再启栈，再 `--check`）。日常按本手册则先把栈拉起来：

```bash
deploy/scripts/up.sh                                           # 正常部署（迁移到 T-B52 的版本）
deploy/scripts/master-bootstrap.sh --check; echo "rc=$?"
```

`--check` 不联网、不改库：查 `market.master_runs` 是否存在、是否已有成功记录，以及镜像里有没有 CLI 模块。按退出码分支（**其它 rc 一律停止**，不要改库、不要出网；与 `wrapup-deploy.md` 相同）：

- **rc=10**（还没有 `status='ok'` 的 `market.master_runs`）：确认本机可访问上交所、深交所、北交所官网后，一次导入并在合并来源后重建词表（后端 `app.cli master-bootstrap` 默认不写词表，须显式 `--rebuild-search-terms`）：

  ```bash
  deploy/scripts/master-bootstrap.sh --run --confirm-network-fetch --rebuild-search-terms
  ```

  不要 `compose.sh --profile master-bootstrap run …`（会绕过 `--check`、flock、`--confirm-network-fetch` 和 CI 拒绝，T-A98 B2）。跑完应看到已有 `status='ok'` 的主数据同步记录，再做下面的只读验证。网关对外开放前须看到该记录。

- **rc=0**（已有成功导入，从 `f82a83b` 升级时常见）。此时再跑 `--run --rebuild-search-terms` 会因脚本幂等在检查阶段跳过，到不了重建。改为在**不出网的 worker**（只挂 `aia_internal`，无 egress）上跑离线 CLI。模块是 `python -m app.cli.security_search_terms`（它不在 `python -m app.cli` 的子命令表里）。默认即 dry-run：校验配置后退出，不访问数据库、不写库；写入须加 `--apply`（依赖容器内已有 `DATABASE_URL`，worker 的 compose 环境已提供）。保留默认 entrypoint（不要加 `--entrypoint python`，以免绕过 `secret-env.sh`）。**不要用 maint-cli。** 先 dry-run，确认输出含 `dry-run` 且退出码 0，再 `--apply`：

  ```bash
  deploy/scripts/compose.sh run --rm --no-deps -T worker sh -c 'python -m app.cli.security_search_terms'
  deploy/scripts/compose.sh run --rm --no-deps -T worker sh -c 'python -m app.cli.security_search_terms --apply'
  ```

  `terms.rebuild` 只在调用方事务内写词表，幂等、不出网。升级本身不强制重建；本步骤用于补写默认首导未写的词表。

- **其它 rc**（例如 2 用法错、3 未就绪、1 查询失败）：停止，不要继续 `--run` 或离线 `--apply`。

`--run` 不带 `--confirm-network-fetch` 一律拒绝；`CI` / `GITHUB_ACTIONS` 非空时拒绝。`--run` 用 opt-in profile 跑 compose 服务 `master-bootstrap`（由脚本执行 `compose.sh --profile master-bootstrap run --rm --no-deps -T`，需要时在服务名后附加 `--rebuild-search-terms`；不走 worker、不启动 ingest），结束后再查一次：必须出现 `status='ok'` 的记录才算成功；失败可直接重跑。不要绕过本脚本直接对该 profile `compose run`。

## 3. 退出码与处理

| rc | 含义 | 处理 |
|---|---|---|
| 0 | 已有成功导入（仅 `--check`） | 按第 2 节在不出网 worker 上跑离线 CLI（先 dry-run 再 `--apply`）；不要再 `--run` |
| 10 | 需要首次导入（仅 `--check`） | 按第 2 节执行 `--run --confirm-network-fetch --rebuild-search-terms` |
| 2 | 用法错 | **停止**，更正参数后再从 `--check` 开始。`master-bootstrap.sh` 的 `die` 默认退出 2：未给 `--check`/`--run`（且不是单独的 `--rebuild-search-terms` dry-run）、同时给 `--check` 与 `--run`、或未知参数（见 `test_master_bootstrap.py::test_usage_errors`） |
| 3 | 未就绪：表不存在（迁移没到 T-B52）或镜像里没有 CLI | **停止**，等 T-B52 交付并重建镜像 |
| 4 | 缺 `--confirm-network-fetch`，或在 CI 中 | **停止**；手动在部署主机上带确认执行，不要在 CI 里跑 |
| 5 | 另一个实例在运行 | **停止**，等它结束 |
| 1 | 查询或 CLI 失败 | **停止**；看输出，修正后再从 `--check` 开始（幂等） |

## 4. 只读验证词表

在已启动的 postgres 上跑（只读事务）。词表行数通常大于证券行数（一只证券多条 term）；对齐看去重 `code`：`terms_distinct_codes` 应等于 `securities_distinct_codes`，缺词查询应为空。抽查 `term_kind` 须属于 `name` / `name_initials` / `former_name` / `former_initials` / `former_code`（不是每种都必然出现）。`generator_version` 必须全部为 1。命令与 SQL 与 `wrapup-deploy.md` 相同：

```bash
deploy/scripts/compose.sh exec -T postgres \
  sh -c 'exec psql -X -q -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}"' <<'SQL'
BEGIN READ ONLY;

SELECT 'securities_rows' AS metric, count(*)::bigint AS n FROM market.securities
UNION ALL
SELECT 'securities_distinct_codes', count(DISTINCT code) FROM market.securities
UNION ALL
SELECT 'terms_rows', count(*) FROM market.security_search_terms
UNION ALL
SELECT 'terms_distinct_codes', count(DISTINCT code) FROM market.security_search_terms;

SELECT s.code
FROM market.securities s
LEFT JOIN market.security_search_terms t ON t.code = s.code
WHERE t.code IS NULL
ORDER BY 1
LIMIT 20;

SELECT term_kind, count(*) AS n
FROM market.security_search_terms
GROUP BY 1
ORDER BY 1;

SELECT generator_version, count(*) AS n
FROM market.security_search_terms
GROUP BY 1
ORDER BY 1;

ROLLBACK;
SQL
```

## 5. 数据与合规提示

- 原始名单文件落在 `data/master/`，保留 90 天；是否备份见 reports/T-A04-ops.md（建议不进异地备份）。
- 主数据能否展示、再分发（plan 问题 52）由用户确认许可条款；确认前只展示问题 51 字段并带 `attribution`。
