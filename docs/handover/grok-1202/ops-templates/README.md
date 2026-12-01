# 运维补采：脚本位置、版本摘要、只读核验与交割（安全模板）

> 本目录只放**只读**模板与说明；真实执行脚本（选批、入队、守卫、告警）含本机路径与运行细节，留在原处，不入库。
> 路径写法：`<团队目录>` = 用户机上团队工作区根（WSL 下挂载的 F 盘 workspace/team）；`<运行目录>` = `<团队目录>/runtime/sync-G-OPS-MAIRUI-FULLMKT-1201`。

## 1. 脚本与状态位置
| 对象 | 本机位置（相对） | 说明 |
|---|---|---|
| 滚动执行器 v2 `rollq.sh` | 源：`<团队目录>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`；**实际运行副本**：WSL `/tmp/roll/`（由 `bgrollq.sh` 从 `/tmp/b1/` 复制） | `/tmp` 在 WSL 重启后会丢；恢复来源为 b1-exec 原稿 |
| 旧执行器 `roll.sh` | 同上 | 已被 rollq 替代，只留作历史 |
| 监控与守卫库 `mon.sh` | 同上 | 7 项告警、错峰守卫 |
| 公共环境 `common.sh` | 同上 | 定义只读 psql 包装、运行树路径、容器名（私有，不入库） |
| 选批 SQL `batch-list.sql` | 同上 | 去重：只选该日无麦蕊不复权行的在市股 |
| 告警自测 `tests/mon-selftest.sh` | 同上 | 伪造输入逐项触发，结果 30 PASS / 0 FAIL |
| 单进程锁 | `<运行目录>/roll.lock`（flock，fd 9） | 已有持锁进程时新进程退出（rc 20） |
| 滚动状态/告警 | `<运行目录>/roll-state.txt`、`ALERT.txt`、`roll-prev.txt` | prev = 上一批「TAG:日期」，续跑时据此先复核上一批 |
| 账本 | `<团队目录>/reports/G-OPS-MAIRUI-FULLMKT-1201-work/ledger.md`（执行器批末自动追加）+ Windows 侧镜像 ledger-auto.md | 与 Grok 云端工作区的同名账本**不是同一文件**，不自动同步；以用户机文件为准 |

## 2. 版本摘要（sha256）
以下为 **Grok 云端工作区副本**在 2026-12-02 05:10 北京的 sha256。用户机实际运行副本（`/tmp/roll/`）是否一致：**等运维席提供**本机实测值后核对；不一致以本机为准并登记。
| 文件 | sha256（云端副本） |
|---|---|
| rollq.sh | 4222a9c4361df8546078dc8069ac27231b44702441e92724cba47b64bbbb1d13 |
| roll.sh | a622f2c91e15199293018f7426f390d086f28cdc16036ff5edf2502b12e54ae1 |
| mon.sh | a425bbcab01f99042f051d158453b66c8150ffb8a70d2740783d1254578f2f5d |
| bgrollq.sh | 4f02639c3adcfcfc264699ae96522f93fd043b823e3e0864c41843b079a79b7e |
| common.sh | 98a011d9d78dc4cf5540d9f0263e909facc03bbf4a107cf7ee94519d89051a1d |
| batch-list.sql | 9b37ee43cb8d524efcc71d31440b2668b0a4f0b6f6ec1b210f431126c442efe4 |
| tests/mon-selftest.sh | b7a00969a4caeafe074c9bae8dddf881856e088e91223a06bf12b44868ac2ce0 |
本机核对命令（只读）：`sha256sum /tmp/roll/*.sh /tmp/roll/*.sql`。

## 3. 只读命令模板（本目录）
| 文件 | 用途 |
|---|---|
| [ro-psql.sh.example](ro-psql.sh.example) | 只读 psql 包装（会话级 read_only），容器名由环境变量给 |
| [01-running-batches.sql](01-running-batches.sql) | ① 核对批次：在途批、tag、预留/结算 |
| [02-tag-aggregate.sql](02-tag-aggregate.sql) | ② 按 tag 跨多次尝试聚合，含完成判定 |
| [03-coverage-day.sql](03-coverage-day.sql) | ③ 查覆盖：目标日沪/深/北 收盘/停牌/缺口 |
| [04-gaps-first-segment.sql](04-gaps-first-segment.sql) | 首段 13 个交易日各日沪深缺口 |
- 来源：SQL 主体取自 rollq.sh 的 `review()`、`all_gaps()`、`cov_day()` 与 mon.sh 的 `running_n()`/`reserved_now()`，改为 psql 变量（`:'tag'`、`:'day'`），只保留 select。
- 已有验证：①原 SQL 主体已由运维在真实库只读执行（t1175 报告：FM1127-B1 复核 settled 500 = reserved 500 = inserted 500）；②本模板 2026-12-02 05:12 北京在隔离临时 PostgreSQL 17 上用虚构代码 999991–999994、920991 建最小表跑通四个 SQL，聚合（两次尝试 285+215=500、okfail=1）与覆盖计数符合预期；在 read_only 会话下 INSERT 被拒绝。**未在用户本机真实库重跑本模板**。

## 4. 实发口径
- **实发以已结算账本为准**：批末按 tag 聚合的 `settled`。批中 `reserved` 只说明批在推进，**不作实发依据**；settled 与日线行只在批末一次落库，批中查 settled=0 属设计。
- 入库新增以 `inserted`（+`suspended`）与目标日行数核对。

## 5. 网络错误续批 vs 硬停
| | 网络错误（可续跑） | 硬停 |
|---|---|---|
| 触发 | 出口一次 network 错误（无 HTTP/业务码），或 daily_bars_resume_pending | 麦蕊 STOP / 103 / 429；HALT 闩；7 项告警任一；复核不过（settled≠reserved、missing>0、issues>0、其它日期行） |
| 系统行为 | 该行 outbox 置 failed/network，已结算部分保留；约 60 秒后系统新建续跑行（同 tag、剩余清单、同一出口） | 不发、不续 |
| 执行器行为 | `await_resume`：最多等 300 秒见续跑行，最多续 3 次；续完按 tag 聚合复核 | 写 ALERT/STOP 并退出，**不自动重跑** |
| 人工 | 不手工重试，不改上限 | 原运维只读核因后报编排者/总管理员，裁定后才可恢复 |

## 6. 唯一发送席交割步骤
1. 旧发送席：等当前批批末（不中途杀批）→ 停滚动进程（`kill` rollq 进程，锁随进程释放）→ 用 01 确认在途 = 0 → 用 02 复核最后一批 → 在账本写「停点｜最后批号｜目标日｜时间」。
2. 交接内容：停点、各日剩余缺口（04）、本机脚本 sha256、ALERT.txt 是否为空。
3. 新发送席：只读确认无其他滚动进程（锁未被持有）、在途 = 0；核脚本 sha256 与登记一致；总管理员书面指定其为唯一发送席后，以 `bgrollq.sh <首批TAG:日期>` 或 `bgrollq.sh`（自动轮转）启动。
4. 任何时刻只允许一个发送进程、一个出口。

## 7. 已知局限
- rollq.sh 的轮转窗口写死 11-13…12-01（`LOW`/`HIGH`）；12-02 及以后的交易日不在首段内，需改参数或另派。
- 22:45 后执行器写停点退出，次日需人工续派。
- 告警分支用桩验证，未在真实 ingest 上做故障注入。
