# t1183：用户机持久恢复源（用户机 `b1-exec`）

背景：用户机 `<团队目录>\reports\G-OPS-MAIRUI-FULLMKT-1201-work\` 原先只有 `ledger.md`，没有 `b1-exec`。交接文档不得把该目录写成「WSL /tmp 丢失后的恢复源」，除非文件确实在。本单只 `cp`、不移动、不改原件、不重启进程、零外呼。

时间：北京 2026-12-02 05:15–05:19（Asia/Shanghai）。

## 摘要

| 项 | 结论 |
|---|---|
| 源（正在用的部署目录） | WSL `/tmp/b1/`（`load.sh` 位于 `/tmp/load.sh`）。在跑进程读的是 `/tmp/roll/`（由 `bgrollq.sh` 从 `/tmp/b1` 拷入并把路径改写为 `/tmp/roll`）。持久目录采用 **`/tmp/b1` 未改写版本**，避免把 `/tmp/roll` 写进恢复源。 |
| 目的 | `<团队目录>\reports\G-OPS-MAIRUI-FULLMKT-1201-work\b1-exec\`（WSL：`<团队目录WSL>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`） |
| 动作 | 新建目录后逐文件 `copy2`。未动 `/tmp/b1`、`/tmp/roll`、未停 rollq。 |
| 密钥 | 所复制文件**无许可明文、无许可 URL**。`common.sh` 仅有仓库/文件 sha256 版本钉；`s615.sh` 的 licen/token 为抽核正则。凭据不在脚本内：数据库用户/库名取容器环境；麦蕊许可由运行环境注入。未复制 `s67-clear.sh`（含 outbox 标识，且不是滚动依赖）。 |
| 两端 sha256 | WSL `/tmp/b1` = WSL `<团队目录WSL>/…/b1-exec` = Windows `Get-FileHash`（大小写不同，值相同），见下表。 |
| 演练 | 独立 `/tmp/t1183-restore-*`：从用户机持久副本恢复，仅改临时副本路径与 LOGD；`bash -n` 13/13 通过；只读 `cov.sh 2026-11-13` 与 `days_desc`/`all_gaps` 通过；未跑 `batch.sh`、未持 `roll.lock`、未碰在途批。演练目录已删。 |

## 入口

| 入口 | 命令 | 何时用 |
|---|---|---|
| 日常滚动 | `bash ${B1_DIR:-/tmp/b1}/bgrollq.sh`（先有 `/tmp/b1` 脚本） | 在途=0 且无其它 flock 时启动唯一 rollq |
| 加载到 `/tmp/b1` | `bash /tmp/load.sh <脚本> …` 或恢复后从持久目录拷入 | **会删除并重建** `/tmp/b1`，不要对在跑目录使用 |
| 单批 | `bash batch.sh <TAG> <日> <N> dry\|apply` | 本演练未跑（dry 仍走 ingest CLI，可能碰出口） |
| 只读 | `cov.sh`、`post.sh`、`sqlcheck.sh`；`q.sh` 会打出运行 UUID，回报时不要原样粘贴 | 核对覆盖与账本 |

不要用 `bgroll.sh` 接手续跑（会覆盖 `roll-prev.txt`）。

## 复制清单与哈希（三方一致）

从 `/tmp/b1`（`load.sh` 从 `/tmp/load.sh`）复制到 用户机 `b1-exec`。Windows 侧 `Get-FileHash -Algorithm SHA256` 结果与下表相同（仅十六进制大写）。

| 文件 | sha256 |
|---|---|
| roll.sh | `a622f2c91e15199293018f7426f390d086f28cdc16036ff5edf2502b12e54ae1` |
| rollq.sh | `4222a9c4361df8546078dc8069ac27231b44702441e92724cba47b64bbbb1d13` |
| mon.sh | `a425bbcab01f99042f051d158453b66c8150ffb8a70d2740783d1254578f2f5d` |
| common.sh | `98a011d9d78dc4cf5540d9f0263e909facc03bbf4a107cf7ee94519d89051a1d` |
| batch.sh | `02cfcb2fca2445f070a96ad40d590635a5d17c92a05713360ae0b76fde39f75c` |
| batch-list.sql | `9b37ee43cb8d524efcc71d31440b2668b0a4f0b6f6ec1b210f431126c442efe4` |
| post.sh | `0bdc742b1b69746ab9d181ba740a2ac2f07bf0aff698b33e33c36adbf0e07fab` |
| q.sh | `6f68ae7398d107ef795c4d10c5bf9012a68f293043e346418b7307cf2bb17170` |
| cov.sh | `3861cdfa9902dc1ce4a4adf2ff1c5af2b355b1beb2a932e3cc642663fbd58c4f` |
| s615.sh | `a47a58f0540d089b0a3d181fd6e7f1ea809464d34a903e1f2e559128d19a2404` |
| bgrollq.sh | `4f02639c3adcfcfc264699ae96522f93fd043b823e3e0864c41843b079a79b7e` |
| bgroll.sh | `a500e3e8de925200e914383d172a187649a3512705daf1f63e0d85ab1182c3f6` |
| sqlcheck.sh | `f0a8caeb8e2b85c4aedf0fd861bb575180f76e30fce3386178961bfb7ed11dd1` |
| load.sh | `cd198b0d9146df6629bc54ca6c9c782ff1529e16bb60885a9edf24e3eabb2c1d` |

在跑副本 `/tmp/roll/rollq.sh`、`/tmp/roll/batch.sh` 因路径改写而哈希不同（见 MANIFEST），**不要用它们覆盖 用户机持久目录**。

## 备份与恢复步骤

路径对照：

- Windows：`<团队目录>\reports\G-OPS-MAIRUI-FULLMKT-1201-work\b1-exec\`
- WSL：`<团队目录WSL>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`
- 运行时部署：`/tmp/b1/`，启动器 `/tmp/load.sh`
- 在跑：`/tmp/roll/`

若 WSL `/tmp` 丢失（用户机持久目录仍在），在用户机 WSL root、**在途批=0 且无 rollq 持锁**时：

```bash
PERSIST=<团队目录WSL>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec
mkdir -p /tmp/b1
cp -a "$PERSIST"/. /tmp/b1/
cp -a "$PERSIST"/load.sh /tmp/load.sh
# 核 sha256 与本表一致后再启动
sha256sum /tmp/b1/roll.sh /tmp/b1/rollq.sh /tmp/b1/mon.sh /tmp/b1/batch.sh /tmp/load.sh
# 确认在途为 0、roll.lock 无持有者
bash /tmp/b1/bgrollq.sh    # 内部再拷到 /tmp/roll，不覆盖 roll-prev
```

不要对仍在使用的 `/tmp/roll` 跑 `load.sh`。编排箱里的 `reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/` 是另一文件系统，**不能**代替用户机 用户机持久目录。

## 零外呼演练输出

环境：从 用户机 `b1-exec` 拷到 `/tmp/t1183-restore-1nxbhckx`（仅改临时副本中的 `/tmp/b1` 路径，并把临时 `common.sh` 的 LOGD 指到该目录下 `log/`，避免 `mkdir` 写到 live runtime）。`/tmp/roll` 与 `/tmp/b1` 原件未改。演练后删除临时目录。当时 live `roll-prev` 仍为 `FM1130-B2:2026-11-30`，`roll.lock` 仍在。

`bash -n`（13 个 shell 脚本）：全部 OK，fail=0。

只读查询（`PGOPTIONS` 只读，`transaction_read_only=on`）：

```
2026-11-13|BJ|355|355|0|0
2026-11-13|SH|2317|2313|4|0
2026-11-13|SZ|2905|2901|4|0
```

`days_desc`：12-01、11-30、11-27…11-16、11-13（13 日）。

`all_gaps`（MMDD\|沪缺\|深缺）：与 coverage.md 当时口径一致（11-13 为 0/0；11-30 为 2317/2405；未含在途批入库）。

未执行：`batch.sh dry/apply`、`bgrollq.sh`、`rollq` 主循环、`s615.sh` 重启、`flock`。临时目录无 `roll.lock`。
