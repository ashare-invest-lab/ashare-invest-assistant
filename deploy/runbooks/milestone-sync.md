# 里程碑同步预案（T-O131）

**本脚本默认真跑：会建容器、执行 `uv sync`，不是 dry-run。**

本单只提供预案和隔离演练，不在用户电脑执行同步，不连接用户电脑，不调用麦蕊。当前核对的引用是工作树中的 Git 对象，旧环境为 `2dbfdee`（迁移头 0036），目标为核验时的 `origin/main=be77d6ac`（迁移头 0041）。

执行前用 `git rev-parse origin/main` 核对目标提交，并检查该提交的 `src/backend/migrations/versions/` 确认迁移头。若主线提交或迁移头已变化，先停止并更新本手册，再执行。

## 1. 迁移清单

复核命令如下，输出以 Git 为准。

```
git log --format=%h 2dbfdee..origin/main -- src/backend/migrations/versions/
```

该命令得到 `ddf79c54`、`77a84e3b`、`9585dd62`、`ce6d4b6a`、`61f03829`、`47959ceb`、`7d8e18a5`、`fc07f108`、`a0517ffe`。0037–0041 的最终文件和链路由下表按文件内 `revision`、`down_revision` 核对，0036 是旧环境已有头。

| 迁移文件 | revision / down_revision | 作用 | downgrade | TimescaleDB / 大表锁 |
| --- | --- | --- | --- | --- |
| `0036_tb143_ex_rights_minute_catalog.py` | 0036 / 0035 | 在 `market` 建权息事件表 `ex_rights_events` 和离线分钟文件目录 `minute_file_catalog`，含来源、路径、哈希和行数约束。 | 有。仅当两表为空才删表。 | 不涉及 TimescaleDB，普通表，没有显式大表锁。 |
| `0037_tb172b1_horizon_input_evidence.py` | 0037 / 0036 | 建 `app.horizon_input_versions`，加入版本、可见时间、依赖数组、哈希校验、索引及不可变触发器。 | 有。先对表取 `ACCESS EXCLUSIVE` 锁，非空即拒绝。 | 不涉及 TimescaleDB。明确有表级排他锁，耗时未验证。 |
| `0038_tb172b1b_horizon_completion_evidence.py` | 0038 / 0037 | 建 `app.horizon_completion_evidence`，加入完成证据、版本外键、哈希约束、验证触发器和不可变触发器。 | 有。先对表取 `ACCESS EXCLUSIVE` 锁，非空即拒绝。 | 不涉及 TimescaleDB。明确有表级排他锁，耗时未验证。 |
| `0039_intraday_ownership_i2.py` | 0039 / 0038 | 为 `quotes_snapshot`、`realtime_quotes`、`minute_bars`、`minute5_bars` 增加来源归属、行 UUID、revision、指纹和分钟终态字段，回填行身份并重建主键、检查约束和唯一索引。 | 有。压缩 chunk 存在或出现新归属数据、非零 revision、分钟终态时拒绝降级。 | 涉及 TimescaleDB 检查和三个 hypertable，修改主键、列和索引会产生锁，具体锁等待未验证。 |
| `0040_tb210_market_overview.py` | 0040 / 0039 | 为 `market.quotes_snapshot` 增加六个可空列 `volume`、`amount`、`is_suspended`、`limit_up`、`limit_down`、`batch_id`。 | 有。任一行的任一新增列非空即拒绝，否则逆序删除这六列。 | 不涉及 TimescaleDB。增删列的锁等待及降级前计数耗时未验证。 |
| `0041_tb244_same_template_cooldown.py` | 0041 / 0040 | 重建 `app.non_executable_reasons.code` 和 `app.strategy_instances.pause_reason_code` 的 CHECK 约束，允许 `SAME_TEMPLATE_COOLDOWN`。 | 有。任一列存在该原因码即拒绝，否则恢复两列的旧 CHECK 约束。 | 不涉及 TimescaleDB。重建约束的锁等待与耗时未验证。 |

0039 的升级前会检查压缩 chunk，但不会替运维解压，也不会改变压缩或保留策略。CI migrations job 只执行 Alembic 的 up/down/up，不先执行 `deploy/scripts/db-apply-timescale.sh`。

## 2. Compose 变更

核对命令如下。

```
git diff 2dbfdee origin/main -- deploy/compose/
```

差异只新增 `intraday-health` 服务。它使用固定 digest 的 `redis:7.4.12-alpine3.21`，加入 `monitor` profile，默认不启动，依赖 Redis 健康状态，使用只读根文件系统和 `/tmp` tmpfs。新增两个只读 bind mount，分别挂载 `deploy/scripts/intraday-health.sh` 和 `config/realtime.yaml`，没有新增命名卷，也没有删除或重命名现有卷。新增环境变量见下一节。

## 3. 环境变量

对比主线 `deploy/env/.env.example` 与 `deploy/compose/docker-compose.yml`、`docker-compose.dev.yml` 的 `${VAR:-默认}` 后，下表列出示例中未列出的相关变量。前两项在旧环境已有，其余为主线新增的盘中健康检查变量。

| 变量 | Compose 默认值 | 用途 |
| --- | --- | --- |
| `AIA_FRONTEND_IMAGE` | `aia-frontend:local` | nginx 前端镜像。 |
| `MASTER_SNAPSHOT_PATH` | `/var/lib/aia-dev/master` | worker 主数据快照目录。 |
| `INTRADAY_ENABLED` | `false` | 盘中健康检查开关，默认关闭。 |
| `INTRADAY_HEARTBEAT_KEY` | `${INGEST_HEARTBEAT_KEY:-ingest:heartbeat}` | Redis 心跳键，未覆盖时取 `INGEST_HEARTBEAT_KEY`，后者也未设置时取 `ingest:heartbeat`。 |
| `INTRADAY_QUEUE_KEY` | 空值 | 盘中队列键，默认不启用。 |
| `INTRADAY_QUOTES_TS_KEY` | 空值 | 用于读取行情时间戳的 Redis 键。 |
| `INTRADAY_TRADING_DAY_KEY` | 空值 | 用于读取交易日标记的 Redis 键，空值沿用周一至周五口径。 |
| `REALTIME_QUOTES_SOURCE` | `off` | 实时行情来源开关。 |
| `INTRADAY_STALE_AFTER_S` | `120` | 心跳过期秒数。 |
| `INTRADAY_QUEUE_ZERO_ALERT_S` | `900` | 队列无进展告警秒数。 |
| `INTRADAY_QUOTES_FUTURE_TOLERANCE_S` | `5` | 允许行情时间戳超前检查时点的秒数，默认值未验证。 |
| `INTRADAY_HEALTH_LOG` | `/tmp/intraday-health.log` | 检查日志路径。 |
| `INTRADAY_HEALTH_STATE` | `/tmp/intraday-health.state` | 检查状态路径。 |

会触发真实外部调用的开关必须保持安全默认值。现有 Compose 默认 `MAIRUI_MODE=replay`，开发叠加层也强制 replay。后端 `DAILY_BARS_SOURCE` 默认 `off`，本次重建前应显式核对为 `off`。`INTRADAY_ENABLED` 保持 `false`。SMTP 主机、用户、口令和发件人默认空值。若发现 `MAIRUI_MODE=live`、`DAILY_BARS_SOURCE=mairui` 或盘中开关被打开，停止本次同步并由用户本人另行批准。

主线已包含 `REALTIME_QUOTES_SOURCE`，默认 `off`。本次同步保持 `off`。启用实时外呼须另行审批；真实调用麦蕊由编排者审后代批（口径见 `docs/threat-model.md`「硬红线」两列表，2026-12-10 21:28 MST 节）。

## 4. 执行步骤

以下命令由编排者和 DS 在用户电脑、用户本人批准的维护窗口执行。本单不执行。

1. 进入 `main-live` 工作树，先核对当前维护窗口。`/workspace/team/runtime` 取自 `restart-guard.sh` 默认值，`stack-busy-*.txt` 的文件名约定未验证。检查 `/workspace/team/runtime/stack-busy-*.txt`、`/workspace/team/runtime/` 下任意 `*.lock`（含 `mairui-backfill.lock`）以及 `/run/aia/state/halt/`。任一 busy 标记或任一 `*.lock` 存在就停止。HALT 目录和其中的文件只读检查，不移动、不删除、不解除。

   同步前先跑下面这段只读机械检查。它先验证探查目录存在且可读可遍历，再列出全部 `stack-busy-*.txt` 与全部 `*.lock`（含 `mairui-backfill.lock` 和任意其他 `*.lock`）、只读列出 `/run/aia/state/halt/`、读标记内容并列进程；不启动容器、不改任何文件。本机运行目录是 `/mnt/f/workspace/team/runtime`，其余机器按 `AIA_RUNTIME_LOCK_DIR` 或 `restart-guard.sh` 默认值取值。检查在子 shell 里执行：探查目录不存在、不可读或不可遍历，HALT 路径不是目录或不可读，标记不可读，或 `ps` 失败，都会打印诊断并以非 0 退出码停手，不会与「目录里没有标记和锁」混为同一种结果。枚举口径与 `restart-guard.sh` 第 70–71 行一致（`shopt -s nullglob dotglob` 加数组），隐藏的 `.foo.lock` 与悬空符号链接同样会被列出。

   ```bash
   runtime="${AIA_RUNTIME_LOCK_DIR:-/workspace/team/runtime}"   # 本机：/mnt/f/workspace/team/runtime
   halt=/run/aia/state/halt
   (
     # 1) 探查目录必须存在且可读可遍历；任一不满足即打印诊断并返回非 0。
     if [ ! -d "$runtime" ]; then
       printf '预检失败：运行目录不存在：%s\n' "$runtime" >&2
       exit 3
     fi
     if [ ! -r "$runtime" ] || [ ! -x "$runtime" ]; then
       printf '预检失败：运行目录不可读或不可遍历：%s\n' "$runtime" >&2
       exit 3
     fi

     # 2) 枚举口径与 restart-guard.sh 一致：dotglob + nullglob 加数组，隐藏文件与悬空符号链接都算。
     shopt -s dotglob nullglob
     markers=("$runtime"/stack-busy-*.txt)
     locks=("$runtime"/*.lock)
     shopt -u dotglob nullglob

     # 3) 列出全部 stack-busy-*.txt 并读出内容；标记不可读即停手。
     if [ "${#markers[@]}" -eq 0 ]; then
       printf '无 stack-busy 标记：%s\n' "$runtime"
     else
       for marker in "${markers[@]}"; do
         [ -e "$marker" ] || [ -L "$marker" ] || continue
         printf '%s\n' "== $marker"
         if [ ! -r "$marker" ]; then
           printf '预检失败：标记不可读：%s\n' "$marker" >&2
           exit 3
         fi
         ls -l -- "$marker"
         cat -- "$marker"
       done
     fi

     # 4) 列出全部 *.lock（mairui-backfill.lock、隐藏的 .*.lock 与悬空符号链接都算），不只回补锁。
     if [ "${#locks[@]}" -eq 0 ]; then
       printf '无 *.lock：%s\n' "$runtime"
     else
       for lock in "${locks[@]}"; do
         [ -e "$lock" ] || [ -L "$lock" ] || continue
         printf '%s\n' "== $lock"
         ls -l -- "$lock"
       done
     fi

     # 5) HALT 只读：存在就只列目录；不存在也显式打一行，不静默吞错。
     if [ -e "$halt" ] && [ ! -d "$halt" ]; then
       printf '预检失败：HALT 路径存在但不是目录：%s\n' "$halt" >&2
       exit 3
     fi
     if [ -d "$halt" ]; then
       if [ ! -r "$halt" ] || [ ! -x "$halt" ]; then
         printf '预检失败：HALT 目录不可读或不可遍历：%s\n' "$halt" >&2
         exit 3
       fi
       printf '%s\n' "== $halt（只读列出）"
       ls -l -- "$halt"/
     else
       printf 'HALT 目录不存在：%s\n' "$halt"
     fi

     # 6) 进程列表，用来核对标记和锁对应的任务进程。
     printf '%s\n' '== 进程列表'
     ps -eo pid,lstart,args
   )
   rc=$?
   printf '预检退出码：%s（0 ＝ 目录可读、枚举完成；非 0 ＝ 停手，不得进入第 2 步）\n' "$rc"
   (exit "$rc")
   ```

   按输出逐条判定，不得跳过：

   - 预检退出码非 0（运行目录不存在、不可读或不可遍历；HALT 路径不是目录或不可读；标记不可读；`ps` 失败）：停手，不得继续第 2 步，也不得当作「没有标记和锁」。先修正路径或权限，仍失败就报 `DECIDE`。
   - 预检退出码为 0，没有任何 `stack-busy-*` 标记，也没有任何 `*.lock`（含 `mairui-backfill.lock`）：继续第 2 步。
   - 发现任一 `stack-busy-*` 标记：先读标记里的操作者、开始时间、目标提交和预计结束时间，再用上面的 `ps` 输出查对应任务进程。查得到进程就停手，等对方释放后再开始。查不到对应进程也一律停手，报 `DECIDE` 由编排者裁定是否原样 `mv` 到 `runtime/stale/`（不删、不改内容，移动前后的 `ls` 与时间记入结果文件）；执行者不得自行判定过期，严禁删除或改写他人标记。
   - 存在任一 `*.lock`（含 `mairui-backfill.lock`、隐藏的 `.*.lock` 与悬空符号链接）：停止。`restart-guard.sh` 只检查 `*.lock`，不检查 `stack-busy-*`，所以上面的标记检查不能省略，也不能用 `restart-guard.sh` 代替。
   - `/run/aia/state/halt/` 只读查看，不移动、不删除、不解除。预检会显式打印该目录是否存在，不静默跳过。

2. 写入维护标记并保留内容，例如 `/workspace/team/runtime/stack-busy-T-O131.txt`。记录操作者、开始时间、目标提交和预计结束时间。
3. 记录旧状态。至少保存 `git -C main-live rev-parse HEAD`、postgres 容器的镜像名和 digest、`SELECT version_num FROM public.alembic_version` 的结果。不要把口令写入记录。
4. 在源库暂停业务写入期间执行逻辑备份，并记录源库 `app.accounts`、`app.holdings`、`app.trades` 各表的 `COUNT(*)`。先取得 postgres 容器标识，再按备份脚本实际参数运行，示例为：
   ```bash
   PG_CONTAINER="$(deploy/scripts/compose.sh ps -q postgres)"
   deploy/scripts/db-backup.sh --db aia --out-dir /srv/aia-backups \
     --container "$PG_CONTAINER" --protect
   ```
   `/srv/aia-backups` 是示例路径，实际备份目录未验证。`db-backup.sh` 生成 `pg_dump -Fc`、同名 meta 文件并校验 TimescaleDB 版本。不要加 `--rotate`，不要删除旧备份。
5. 升级前校验备份可恢复，通过后才执行升级。先用 `pg_restore --list` 校验 dump，再恢复到本步骤创建的临时库。核对 `alembic_version=0036`，并逐表确认 `app.accounts`、`app.holdings`、`app.trades` 的行数与上一步记录的源库行数一致。校验通过后删除临时库，失败立即停止升级。
6. 在 `main-live` 工作树中执行 `git checkout --detach be77d6ac`。禁止执行 worktree prune。记录 checkout 后的提交。
7. 按现有 `deploy/scripts/up.sh` 和 `deploy/scripts/compose.sh` 的方式重建。默认开发模式只用于回放验收，示例为：
   ```bash
   AIA_PROFILE=dev deploy/scripts/up.sh --build
   ```
   该流程按依赖顺序启动 postgres/redis，运行 migrate 服务的 `alembic upgrade head`，再运行 `timescale-apply` 和常驻服务。不要执行 `docker compose down -v`，不要改卷名，不要改 HALT。
8. 完成冒烟清单中的验收。确认数据库为 0041、ingest 为 replay，四项冒烟和两个健康端点均达到预期。任一项失败都保留日志和旧备份，停止后续操作。
9. 全部验收通过后，确认无并发任务，再删除本次写入的 `stack-busy-T-O131.txt`。只删除本脚本或本步骤创建的标记。

## 5. 回滚

### A：代码回滚并降级

仅当演练已证明 0037–0041 均可降级且所有降级保护均未触发时选择。先停写并记录原因。确认 0037、0038 的证据表为空，0039 未触发上表所列的压缩 chunk、归属数据、revision 或分钟终态保护，0040 的六个新增列在所有行中均为 NULL，0041 的两处原因码列均无 `SAME_TEMPLATE_COOLDOWN`。**必须在仍是目标提交（含 0037–0041 迁移文件）的代码上先降级**，旧提交 `2dbfdee` 不认识 0037–0041，不能用它降级：

```bash
deploy/scripts/compose.sh run --rm migrate alembic downgrade 0036
```

确认 `alembic_version=0036` 后，再在 `main-live` checkout `2dbfdee` 并按旧版本重建。

实际编排中应复用 migrate 服务使用的 `DATABASE_URL` 和后端镜像。若任一 downgrade 保护触发，立即停止，改走 B。

### B：备份恢复

0037–0041 中任一迁移的降级保护触发、升级中断或无法证明代码回滚安全时选择 B。使用已生成的 dump 和同版本 TimescaleDB 容器，按脚本实际参数恢复到新库名：

```bash
deploy/scripts/db-restore.sh /srv/aia-backups/aia-<UTC时间>.dump \
  --db aia_o131_restore --container "$PG_CONTAINER"
```

`db-restore.sh` 会拒绝覆盖容器的主库名，并在新库创建 TimescaleDB、执行 `timescaledb_pre_restore()`、串行 `pg_restore`、`timescaledb_post_restore()` 和 `ANALYZE`。核对恢复库的 0036 版本与业务数据后，再 checkout `2dbfdee` 并按旧版本 `up.sh` 重建。主库切换或重命名必须遵循现场数据库切换流程，由用户本人批准，不能用删除主库或删卷代替恢复。

## 6. 冒烟清单

本地入口是 `http://127.0.0.1:8080`。API 前缀和前端路由按当前仓库核对如下，需使用已授权的本地登录会话。

| 功能 | 检查 |
| --- | --- |
| 实时行情 | `GET /terminal`，并观察其 `GET /api/v1/terminal` 返回。独立行情缓存接口为 `GET /api/v1/quotes`。后端路由已核到，真实数据可用性仍需现场验证。 |
| 市场概览 | `GET /market/overview`，并观察 `GET /api/v1/market/overview`。后端和前端路由已核到。 |
| 禁投冷静期 | `GET /restrictions`。仓库当前是占位路由，功能验收未验证。 |
| 复盘页 | `GET /reviews`。仓库当前是占位路由，功能验收未验证。 |

另外必须核对：

- `GET /healthz` 返回 nginx 自答健康结果。
- `GET /api/v1/health/live` 返回后端存活结果。
- 数据库 `SELECT version_num FROM public.alembic_version` 等于 `0041`。
- ingest 环境中的 `MAIRUI_MODE=replay`，并核对 `DAILY_BARS_SOURCE=off`、`INTRADAY_ENABLED=false`。
- 同步配置中的 `REALTIME_QUOTES_SOURCE=off`。
- 不因当前时间已收盘而把旧盘中行当收盘价。日快照继续遵守已有 `FINAL_AFTER=17:10` 门槛，迁移验收不替代数据口径验收。

## 7. 演练记录

由运维在 box 隔离环境运行 `deploy/scripts/milestone-sync-drill.sh` 后填写。脚本默认 `--from 2dbfdee --to origin/main`，日志写入 `${DRILL_OUT:-/workspace/team/runtime/T-O131}/drill-<时间>.log`。

下表是迁移头为 0039 时的历史隔离演练记录。虚构夹具由演练脚本创建，仅在演练隔离库中校验。

| 项目 | 耗时（秒） | 结果 | 备注 |
| --- | ---: | --- | --- |
| from 代码 upgrade head | 3 | 通过 | 空库+虚构数据 |
| 虚构数据写入与保留 | 0 | 通过 | 空库+虚构数据 |
| pg_dump -Fc | 0 | 通过 | 空库+虚构数据 |
| 备份可恢复性校验 | 0 | 通过 | `pg_restore --list`、演练隔离库恢复后核对 `alembic_version=0036` 和虚构夹具 |
| to 代码 upgrade head | 2 | 通过 | 空库+虚构数据 |
| 回滚 A：downgrade/upgrade | 1 | 通过 | 空库+虚构数据 |
| 回滚 B：新库 pg_restore | 2 | 通过 | 空库+虚构数据 |

2026-11-21 21:07 MST（box 历史演练）：从 `2dbfdee`（0036）升级到当时的主线（0039），全程约 12 秒（含容器启动），日志 `runtime/T-O131/drill-20261122T040717Z.log`。耗时基于空库+少量虚构数据，用户真实库（含 hypertable 数据）的 0039 回填与锁等待耗时未验证。

该演练针对旧目标 0039，对 0041 目标的演练未执行，未验证。
