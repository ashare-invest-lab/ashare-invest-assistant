# 运维补采：脚本位置、版本摘要、只读核验与交割（安全模板）

> **本页范围（2026-12-03 订正版）**：本次入主线的是 #656@a00d7604 运维交接里的 7 份文件——[05-ops-handoff.md](../05-ops-handoff.md)、本页、[runbook.md](runbook.md)、[02-tag-aggregate.sql](02-tag-aggregate.sql)、[03-coverage-day.sql](03-coverage-day.sql)、[queries.md](queries.md)、[coverage.md](coverage.md)。**下文凡提到 `MANIFEST.md`、`ops-templates-t1183.md`、`scripts/`（含 `OPS-README.md`、`SHA256SUMS`）、`01-running-batches.sql`、`04-gaps-first-segment.sql`、`ro-psql.sh.example`、`batch-list.sql` 与 grok-1202 入口 `README.md` 之处，均指原稿 #656@a00d7604 内、本次尚未入主线的附件**（原稿仍是草稿、原文可读）。这些附件里的脚本含写库或发批能力，须单独评审后才考虑入库；本页不提供可运行的脚本，只提供口径与两份只读 SQL。详见 [§8](#8-原稿未接附件与本次可用入口)。

> 已入库：只读 SQL（01–04、batch-list.sql、ro-psql 示例）；**含写/发批能力的脚本（batch/rollq/s615/roll 等）已入库为留档，不得作为只读模板运行，只由运维席（唯一发送席）按 [05](../05-ops-handoff.md) 启动条件执行，`--apply` 前须核用户授权范围**。用户机运行原件仍在仓外（见 §1）。分类见入口 README「已入库脚本」。
> 路径写法：`<团队目录>` = 用户机上团队工作区根（WSL 下挂载的 F 盘 workspace/team）；`<运行目录>` = `<团队目录>/runtime/sync-G-OPS-MAIRUI-FULLMKT-1201`。

## 1. 脚本与状态位置（以运维席本机实测 MANIFEST 为准）
- 完整位置、sha256、账本、锁清单：原稿附件 `MANIFEST.md`（**本次未入主线**；运维席 2026-12-02 05:06–05:12 北京本机实测，编排者审核后留在 #656@a00d7604）。
- **恢复来源（t1183 已保全）**：运维 05:15–05:19 北京把 WSL `/tmp/b1`（未改写版）与 `/tmp/load.sh` 只拷不改写入用户机持久目录 `<团队目录>\reports\G-OPS-MAIRUI-FULLMKT-1201-work\b1-exec\`（WSL `<团队目录WSL>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`），共 14 文件；WSL `/tmp/b1` = 持久目录 = Windows `Get-FileHash` 三方 sha256 一致；零外呼演练：`bash -n` 13/13 通过，只读 `cov.sh 2026-11-13`、`days_desc`、`all_gaps` 通过；未跑 batch.sh、未持 roll.lock、未碰在途批。未复制 `s67-clear.sh`（含 outbox 标识，非滚动依赖）。全文、哈希表与恢复命令见原稿附件 `ops-templates-t1183.md`（**本次未入主线**）。
- **恢复路径**：WSL `/tmp` 丢失时，在**在途批=0 且 roll.lock 无持有者**时从用户机持久目录 `cp -a` 到 `/tmp/b1` 与 `/tmp/load.sh`，核 sha256 后用 `bgrollq.sh` 启动（不要用 `bgroll.sh`，会覆盖 roll-prev）。在跑副本 `/tmp/roll/` 的 rollq.sh、batch.sh 因路径改写哈希不同，**不要用它覆盖持久目录**；编排箱 `reports/…/b1-exec/` 是另一文件系统，**不能**当用户机恢复源。原稿 `scripts/` 目录是脱敏模板（**本次未入主线**），仅供阅读与重建参考。

**rollq.sh 原件与运行版对照（总管理员 t1186 实测）**：用户机 `<团队目录>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/rollq.sh` sha256 = `4222a9c4361df8546078dc8069ac27231b44702441e92724cba47b64bbbb1d13`；把文件中的 `/tmp/b1` 全部换成 `/tmp/roll` 后（即 `bgrollq.sh` 所做的改写，`sed 's#/tmp/b1#/tmp/roll#g'`），sha256 精确等于运行版 `/tmp/roll/rollq.sh` 的 `69aefbfe35f6fa6ee79e4ad99d5962ff61bb413b8704706d934c4419b3c55618`。还原办法：从 b1-exec 拷回 `/tmp/b1`（及 `/tmp/load.sh`），核 sha256 与表一致，由 `bgrollq.sh` 生成 `/tmp/roll` 改写副本；不要反向用 `/tmp/roll` 覆盖持久目录。

- 单进程锁：`${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/roll.lock`（flock，fd 9）；出口互斥另由 ingest 的 PostgreSQL 顾问锁 `ingest:single-egress` 保证（`src/backend/app/ingest/egress.py` 的 `single_egress`）。
- 账本：用户机 `${TEAM_REPORTS}/G-OPS-MAIRUI-FULLMKT-1201-work/ledger.md`（rollq 批末自动追加，**以此为准**）+ 镜像 `${OBS}/ledger-auto.md`；Grok 云端同名文件只是历史副本。
- 状态：`roll-state.txt`、`roll-prev.txt`、`ALERT.txt`（05:06 不存在＝无告警）在 `${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/`。

## 2. 脚本模板（scripts/，运维席脱敏版）
- 来源：运维席 HANDOVER-OPS-1202 模板（说明见原稿附件 `scripts/OPS-README.md`，**本次未入主线**），路径改为环境变量，麦蕊许可只由运行环境注入 `${MAIRUI_LICENCE}`，不含个人路径、许可明文、密钥。编排者审核：逐文件检索个人路径/许可/密钥/长 hex，0 命中；容器名 `aia-local-*` 为项目 compose 默认名。
- **注意**：`batch.sh`（`--apply` 入队）、`rollq.sh`/`roll.sh`（调 apply）、`s615.sh`（可重启服务）、`load.sh`（删除并重建部署目录）、`bgroll.sh`（覆盖 roll-prev）、`mon.sh`（写 ALERT）均含写或发批能力，原稿将其入库为留档（**本次未入主线**），**不得作为只读模板运行**；只由运维席按 05 启动条件执行，`--apply` 前须核用户授权范围。原稿标为只读可用的 01/04 SQL、ro-psql 示例、batch-list.sql 与 `cov.sh`/`q.sh`/`post.sh`/`sqlcheck.sh` 同样未随本次入主线。
- 原件 sha256（运维本机实测，原件 = 暂存 = /tmp/b1）：rollq.sh `4222a9c4…bd13`、roll.sh `a622f2c9…a1e2`、mon.sh `a425bbca…5f2d`、batch-list.sql `9b37ee43…efe4`、common.sh `98a011d9…1a1d`，全表见原稿附件 MANIFEST。模板与原件的差异只在路径/环境变量（common.sh、rollq.sh、bgroll*.sh、load.sh、s615.sh 哈希因此不同；mon.sh、roll.sh、cov.sh、q.sh、batch.sh、post.sh、batch-list.sql、tests/mon-selftest.sh 与原件相同）。
- 模板 sha256：原稿附件 `scripts/SHA256SUMS`（**本次未入主线**）。

## 运维席原文（05:20，编排者逐行审核、脱敏后入库）
| 文件 | 内容 |
|---|---|
| [runbook.md](runbook.md) | 实发口径、续批 vs 硬停、守卫时段、监控 11–17、唯一发送席交割四步、未验证项 |
| [queries.md](queries.md) | 三类只读命令（单批逐行、按 tag 聚合、首段各日覆盖）及 05:11 北京实测 |
| [coverage.md](coverage.md) | 首段 13 个交易日 vs 全历史；05:11:47–05:11:50 北京逐日沪深北实测 |
| 原稿附件 `ops-templates-t1183.md`（**本次未入主线**） | 用户机 b1-exec 保全、三方 sha256、恢复步骤、零外呼演练 |
| 原稿附件 `MANIFEST.md`（**本次未入主线**） | 位置、sha256、账本、锁清单（05:20 版） |

脱敏：用户机盘符路径统一改写为 `<团队目录>` / `<团队目录WSL>`；其余文字、数字照运维原文，未验证项照标。

## 3. 只读命令模板（本目录）
| 文件 | 用途 |
|---|---|
| 原稿附件 `ro-psql.sh.example`（**本次未入主线**） | 只读 psql 包装（会话级 read_only），容器名由环境变量给 |
| 原稿附件 `01-running-batches.sql`（**本次未入主线**） | ① 核对批次：在途批、tag、预留/结算 |
| [02-tag-aggregate.sql](02-tag-aggregate.sql) | ② 按 tag 跨多次尝试聚合，含完成判定 |
| [03-coverage-day.sql](03-coverage-day.sql) | ③ 查覆盖：目标日沪/深/北 收盘/停牌/缺口 |
| 原稿附件 `04-gaps-first-segment.sql`（**本次未入主线**） | 首段 13 个交易日各日沪深缺口 |
- 来源：SQL 主体取自 rollq.sh 的 `review()`、`all_gaps()`、`cov_day()` 与 mon.sh 的 `running_n()`/`reserved_now()`，改为 psql 变量（`:'tag'`、`:'day'`），只保留 select。
- 已有验证（2026-12-02 原稿记录，本次未重跑）：①原 SQL 主体曾由运维在真实库只读执行（t1175 报告：FM1127-B1 复核 settled 500 = reserved 500 = inserted 500）；②四个 SQL 模板 2026-12-02 05:12 北京曾在隔离临时 PostgreSQL 17 上用虚构代码 999991–999994、920991 建最小表跑通，聚合（两次尝试 285+215=500、okfail=1）与覆盖计数符合预期；在 read_only 会话下 INSERT 被拒绝。**未在用户本机真实库重跑本模板**。

## 4. 实发口径
- **实发以已结算账本为准**：批末按 tag 聚合的 `settled`。批中 `reserved` 只说明批在推进，**不作实发依据**；settled 与日线行只在批末一次落库，批中查 settled=0 属设计。
- 入库新增以 `inserted`（+`suspended`）与目标日行数核对。

### 4.1 订正（2026-12-03，1750 维护单，以当前主线代码为准）

上面两条是 2026-12-02 的历史版。逐条订正如下，数字与实测表照原文不改：

| 历史版说法 | 当前主线实际行为 | 对账口径 |
|---|---|---|
| 实发 = 批末聚合的 `settled` | `settled` 是**已结算的页数**：每页拿到带业务证据的响应时逐页加一；`reserved` 在每页发前加一 | 「实发」只能表述为「账本已结算 N 页」。`reserved − settled` 是**未决预留**（发前预留后中断、传输错误或事务未结算），对账单列，是否被供应商实收**未知**，缺证据记未知并保留原请求记录 |
| `settled` 只在批末一次落库 | `settled` 随每页即时写库；入库计数与日线行在批末事务落库 | 批中读到的 `settled` 是已结算页数的下界，不是最终值 |
| 入库新增 = `inserted`（+`suspended`） | `inserted` 是写入的新行数，**已含停牌行**；主线按许可的出箱路径仍写出 `suspended` 键，但恒为 0，不另计停牌 | 目标日新增**以去重库行为准**，按目标日、来源麦蕊、不复权去重后分三类：有价、核实停牌、需另查。本机历史读口的有价覆盖用 03-coverage-day.sql 另报 |
| `inserted + suspended == settled` | **页与行是两种单位**：`settled` 数的是已结算的页，`inserted` 数的是写入的行（已含停牌行），`suspended` 在这条路径上恒为 0。一页可回多行，多页也可只落一行，两者数值相等只是碰巧 | 这个等式**不作任何判断**。批是否完成看 `settled == reserved`、`missing = 0`、`issues = 0`、无其它日期行；入库多少看去重库行 |

**未结算预留不等于实发，也不等于未发**：没有证据时既不能记成已发，也不能据此重发；按原请求记录保留并等对账。

**两个合成验收例**（只用虚构代码 `999991.SH`/`999992.SH`，零真实外呼；2026-12-03 在一次性隔离库上按当前主线 `fc0ee54d` 实跑，结果照实记）：

1. **预留后无回执**：一页预留成功、传输在任何响应前中断。实得 `reserved = 1`、`settled = 0`、`inserted = 0`，出箱行 `halted`、错误码 `daily_bars_network`，库内无该日行。对账结论是「1 页未决、实收未知」，不记实发，也不重发。
2. **两条新增中含一条停牌**：两页都拿到成功响应，其中一只是核实停牌。实得 `reserved = settled = 2`、`inserted = 2`、`suspended = 0`、`missing = 0`，出箱行 `done`（**停牌行计入 inserted**，`suspended` 键在这条路径上恒为 0）；按去重库行读目标日为「有价 1、核实停牌 1、需另查 0」，有价覆盖是 1 而不是 2。本例 `inserted = settled = 2` 是「一页恰回一行」造成的**数值碰巧相等**，不能据此把等式当校验：换成一页回多行、或某页因重复被去重拦下，两个数就不再相等，而批照样可以已完成。

## 5. 网络错误续批 vs 硬停
| | 网络错误（可续跑） | 硬停 |
|---|---|---|
| 触发 | 出口一次 network 错误（无 HTTP/业务码），或 daily_bars_resume_pending | 麦蕊 STOP / 103 / 429；HALT 闩；7 项告警任一；复核不过（settled≠reserved、missing>0、issues>0、其它日期行） |
| 系统行为 | 该行 outbox 置 failed/network，已结算部分保留；约 60 秒后系统新建续跑行（同 tag、剩余清单、同一出口） | 不发、不续 |
| 执行器行为 | `await_resume`：最多等 300 秒见续跑行，最多续 3 次；续完按 tag 聚合复核 | 写 ALERT/STOP 并退出，**不自动重跑** |
| 人工 | 不手工重试，不改上限 | 原运维只读核因后报编排者/总管理员，裁定后才可恢复 |

## 6. 唯一发送席交割步骤
1. 旧发送席：等当前批批末（不中途杀批）→ 停滚动进程（`kill` rollq 进程，锁随进程释放）→ 用 01 确认在途 = 0 → 用 02 复核最后一批 → 在账本写「停点｜最后批号｜目标日｜时间」。
2. 交接内容：停点、各日剩余缺口（原稿附件 04，本次未入主线；也可用 `queries.md` 第 3 类）、本机脚本 sha256、ALERT.txt 是否为空。
3. 新发送席：只读确认无其他滚动进程（锁未被持有）、在途 = 0；核脚本 sha256 与登记一致；总管理员书面指定其为唯一发送席后，以 `bgrollq.sh <首批TAG:日期>` 或 `bgrollq.sh`（自动轮转）启动。
4. 任何时刻只允许一个发送进程、一个出口。

## 7. 已知局限
- rollq.sh 的轮转窗口写死 11-13…12-01（`LOW`/`HIGH`）；12-02 及以后的交易日不在首段内，需改参数或另派。
- 22:45 后执行器写停点退出，次日需人工续派。
- 告警分支用桩验证，未在真实 ingest 上做故障注入。

## 8. 原稿未接附件与本次可用入口
本页与原稿 #656@a00d7604 的差别只在「哪些文件已入主线」。2026-12-03 起主线里可直接读的入口：

| 本次可用（已入主线） | 用途 |
|---|---|
| [../05-ops-handoff.md](../05-ops-handoff.md) | 运维交班：唯一发送席、批次表、只读对账口径（§5 含订正）、错峰守卫、告警、让渡 |
| 本页 | 实发口径订正（§4.1）、续批与硬停、唯一发送席交割步骤 |
| [runbook.md](runbook.md) | 运维席原文：续批 vs 硬停、守卫时段、监控 11–17、未验证项 |
| [02-tag-aggregate.sql](02-tag-aggregate.sql) | 按 tag 跨多次尝试聚合账本（只读） |
| [03-coverage-day.sql](03-coverage-day.sql) | 目标日沪/深/北 有价/停牌/缺口（只读） |
| [queries.md](queries.md)、[coverage.md](coverage.md) | 运维席 2026-12-02 05:11 北京的只读实测记录（历史数据，照原文） |

原稿里**尚未入主线**的附件（仍在草稿 PR #656@a00d7604，原文可读）：`MANIFEST.md`、`ops-templates-t1183.md`、`scripts/` 全目录（`batch.sh`、`rollq.sh`、`roll.sh`、`mon.sh` 等含写库或发批能力的脚本及其自测、`OPS-README.md`、`SHA256SUMS`）、`01-running-batches.sql`、`04-gaps-first-segment.sql`、`ro-psql.sh.example`、`batch-list.sql`，以及 grok-1202 的入口 `README.md` 与 01–04、06、inventory 等分册。这些附件须单独评审后再定是否入库；**在本页读到它们的名字时，请到原稿查看，不要当作已入主线。**
