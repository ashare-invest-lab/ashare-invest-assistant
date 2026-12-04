# MANIFEST（HANDOVER-OPS-1202）

哈希均为本机 `sha256sum` 实测。时间：北京 2026-12-02 05:06–05:12（Asia/Shanghai）。未改原件。

## 版本

| 项 | 值 | 出处 |
|---|---|---|
| 仓库 HEAD（短） | `f26db718` | 本机 live worktree `git rev-parse --short=8 HEAD` |
| 仓库 HEAD（完整） | `f26db7183e178ae6b1353ad0c2f88fd2de8c1c06` | s615 脚本当时目标；与短哈希一致，未再单独 `rev-parse` 全量打印时已用短哈希核过 |
| 本机 ingest.py sha256 | `12a4482c116df5803e3fd175abbf6b009a72b3ba58b70cf983632f866b5ded7f` | 本机 live 树 `sha256sum`，sha8=`12a4482c` |
| ingest.py 本地备份 | `${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/ingest.py.local-12a4482c` | 部署时备份，本单只 ls 见文件名 |
| 同步前镜像回退点 | 镜像 tag `aia-local-bak-pre-G-OPS-MAIRUI-FULLMKT-1201`；树回退点曾为 `394f8cda` | `reports/G-OPS-SYNC-615.md` |
| 环境变量对应 | `SYNC_TARGET`=上表 HEAD 完整值；`SYNC_DIRTY_SHA`=ingest.py sha256；`SYNC_BASE` 视下一次同步回退点而定（当前树已在 TARGET） | |

HEAD 完整值以 short=8 已核 `f26db718` 为准；完整 40 位来自已完成的 SYNC-615 脚本记录，若接手方要再核，只读 `git rev-parse HEAD`（不要写入本交接目录以外的文件）。

## 脚本位置与恢复来源

相对位置以团队目录或环境变量表示，不含个人用户路径。

| 角色 | 位置 | 说明 |
|---|---|---|
| **用户机持久恢复源**（t1183 写入） | `${TEAM_REPORTS}/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`（Windows：`<团队目录>\reports\G-OPS-MAIRUI-FULLMKT-1201-work\b1-exec\`） | 从当时 WSL `/tmp/b1`（及 `/tmp/load.sh`）只拷不改写入；与 `/tmp/b1`、Windows `Get-FileHash` 三方 sha256 一致。详见 [ops-templates-t1183.md](ops-templates-t1183.md) |
| 本机暂存 | `${OBS}/b1/`（`load.sh` 亦在 `${OBS}/load.sh`） | 与 `/tmp/b1` / 用户机 `b1-exec` sha256 一致 |
| 本机部署 | `/tmp/b1/`（由 `load.sh` 从 `${OBS}/b1` 去 CR 落入） | 运行时源；`/tmp` 丢失后从 用户机 `b1-exec` 恢复 |
| 本机在跑副本 | `/tmp/roll/`（`bgrollq.sh` 从 `/tmp/b1` 拷入，并把脚本内 `/tmp/b1` 改写为 `/tmp/roll`） | `rollq.sh`、`batch.sh` 因路径改写哈希不同；不要用它覆盖 用户机持久目录 |
| 编排箱工作区副本 | 编排箱 `reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/` | **另一文件系统**，不能当作用户机恢复源 |

不要对 `/tmp/roll` 跑 `load.sh`（会清 `B1_DIR`）。更新脚本：先写入 `${OBS}/b1` 与 `/tmp/b1`，再在**无在途批且滚动进程已停**后用 `bgrollq.sh` 换 `/tmp/roll`。

## 脚本 sha256（原件 = 暂存 = `/tmp/b1`）

| 文件 | sha256 |
|---|---|
| roll.sh | `a622f2c91e15199293018f7426f390d086f28cdc16036ff5edf2502b12e54ae1` |
| rollq.sh | `4222a9c4361df8546078dc8069ac27231b44702441e92724cba47b64bbbb1d13` |
| mon.sh | `a425bbcab01f99042f051d158453b66c8150ffb8a70d2740783d1254578f2f5d` |
| s615.sh | `a47a58f0540d089b0a3d181fd6e7f1ea809464d34a903e1f2e559128d19a2404` |
| cov.sh | `3861cdfa9902dc1ce4a4adf2ff1c5af2b355b1beb2a932e3cc642663fbd58c4f` |
| q.sh | `6f68ae7398d107ef795c4d10c5bf9012a68f293043e346418b7307cf2bb17170` |
| batch.sh | `02cfcb2fca2445f070a96ad40d590635a5d17c92a05713360ae0b76fde39f75c` |
| post.sh | `0bdc742b1b69746ab9d181ba740a2ac2f07bf0aff698b33e33c36adbf0e07fab` |
| common.sh（原件） | `98a011d9d78dc4cf5540d9f0263e909facc03bbf4a107cf7ee94519d89051a1d` |
| load.sh | `cd198b0d9146df6629bc54ca6c9c782ff1529e16bb60885a9edf24e3eabb2c1d` |
| bgroll.sh | `a500e3e8de925200e914383d172a187649a3512705daf1f63e0d85ab1182c3f6` |
| bgrollq.sh | `4f02639c3adcfcfc264699ae96522f93fd043b823e3e0864c41843b079a79b7e` |
| batch-list.sql | `9b37ee43cb8d524efcc71d31440b2668b0a4f0b6f6ec1b210f431126c442efe4` |
| sqlcheck.sh | `f0a8caeb8e2b85c4aedf0fd861bb575180f76e30fce3386178961bfb7ed11dd1` |

## 在跑副本 `/tmp/roll`（仅路径改写者不同）

| 文件 | sha256 | 与 `/tmp/b1` |
|---|---|---|
| rollq.sh | `69aefbfe35f6fa6ee79e4ad99d5962ff61bb413b8704706d934c4419b3c55618` | 不同（`/tmp/b1`→`/tmp/roll`） |
| batch.sh | `4a6cf6585a57df465d00f7d8f92d4fcfcc3422955c3ea3f865f87e7e27041156` | 不同（同上） |
| roll.sh / mon.sh / common.sh | 与上表 `/tmp/b1` 相同 | 相同 |

**rollq.sh 原件与运行版对照（总管理员 t1186 实测）**：用户机 `<团队目录>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/rollq.sh` sha256 = `4222a9c4361df8546078dc8069ac27231b44702441e92724cba47b64bbbb1d13`；把文件中的 `/tmp/b1` 全部换成 `/tmp/roll` 后（即 `bgrollq.sh` 所做的改写，`sed 's#/tmp/b1#/tmp/roll#g'`），sha256 精确等于运行版 `/tmp/roll/rollq.sh` 的 `69aefbfe35f6fa6ee79e4ad99d5962ff61bb413b8704706d934c4419b3c55618`。还原办法：从 b1-exec 拷回 `/tmp/b1`（及 `/tmp/load.sh`），核 sha256 与表一致，由 `bgrollq.sh` 生成 `/tmp/roll` 改写副本；不要反向用 `/tmp/roll` 覆盖持久目录。


## 账本与状态文件

| 项 | 位置 | 说明 |
|---|---|---|
| 自动批末账本（用户机，live） | `${TEAM_REPORTS}/G-OPS-MAIRUI-FULLMKT-1201-work/ledger.md` | rollq 追加「当前批／批末／STOP／停点」。2026-12-02 05:05 见 FM1126-B1 批末（实发 500、入库 500、含自动续跑 1 次）与 FM1130-B2 入队行。与工作区副本**不是同一文件**，需人工同步。 |
| 镜像 | `${OBS}/ledger-auto.md` | 与用户机自动账本同时写入；实测 size 与 live ledger 同为 871 字节 |
| 工作区历史副本 | `reports/G-OPS-MAIRUI-FULLMKT-1201-work/ledger.md` | 含早期表格式账本与 t117x 行；本单只在此文件追加交接行 |
| roll-state / roll-prev / roll.log | `${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/` | prev 在 05:05 为 `FM1130-B2:2026-11-30` |
| ALERT.txt | 同上目录 | 当时**不存在**（无告警） |
| 完成代码清单 | `ledger-done-<批标识>.txt`（每行一代码，不进仓库、不进本目录） | 账本头说明；本单未打开 |

## 锁

| 锁 | 位置 / 标识 | 实测（北京 05:06） | 说明 |
|---|---|---|---|
| 滚动进程文件锁 | `${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/roll.lock`（`flock`，rollq 以 fd 9 持有） | 文件存在、当时被一个 bash 进程以写方式持有 | 同一时刻只允许一个 rollq |
| 出口顾问锁 | PostgreSQL advisory lock，键 `ingest:single-egress` | 代码位置 `src/backend/app/ingest/egress.py` 函数 `single_egress`（约 216–237 行，本机 live 树核对） | 由 **ingest 进程**在出网时持有，不是 rollq 的锁。交割发送席时不要重启 ingest 打断在途批 |
| stack-busy | `${TEAM_RUNTIME}/stack-busy-G-OPS-MAIRUI-FULLMKT-1201.txt` | 存在。内容为单号 + 当时写入的树名 + `2026-12-02 02:40:27 CST`。写入时树为升级前的头，文件未随 SYNC-615 改写 | 整单未结束前不要删除。重启或重建本地栈前必查 |
| `mairui-backfill.lock` | `${TEAM_RUNTIME}/mairui-backfill.lock` | **不存在** | TEAM-RULES：重启栈前仍须先查 |
| 文件闩 | 容器 `/run/aia/state/halt/mairui-daily-bars.HALTED` | 此前已改名为 `.bak-FM1201-B1`（见任务过程）。本单未 ls 容器闩目录以免打扰 | 被重挂则 batch.sh 硬停 |

## 限速代码位置（本机 live 树只读核对，相对 `src/backend/app`）

- 跨进程互斥：`ingest/egress.py` `single_egress`，顾问锁 `ingest:single-egress`。
- 速率：`ingest/core.py` 每证书 `TokenBucket(rate)`，**进程内内存**，非跨进程共享。
- 初始满桶：`ingest/bucket.py` 中 `tokens` 初始为负，首次使用时置为 `capacity`（会有启动突发）。是否已改为 5000 的桶参数，现网实测速率仍约 16 次/分，**5000 是否已装进运行树：未验证**（t1148 裁定上限 5000，t1141 要求合入后再逐档放量）。
- 账本：`ingest/daily_bars_consumer.py` — `reserved` 在每次请求预留时写入（在途可读）；`settled` 在库内对在途批常为 0，与入库一并于批末可见。实发用已结算之和，不用 reserved−1。预留后、HTTP 前因闩/STOP 失败会 `release_unsent_reservation`（reserved−1），那是未发出的释放，不是实发口径。

## 池口径（任务单 / 覆盖查询一致）

沪 2317、深 2905、北 355（type=stock、目标日 as-of listed）。北交所无回补路由，rollq 不发。
