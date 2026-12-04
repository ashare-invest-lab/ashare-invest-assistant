# 运行手册：续批、硬停、唯一发送席交割

## 实发口径（强制）

> **订正（2026-12-03，1750 维护单，以当前主线代码为准）**：`settled` 是**已结算的页数**，不是供应商实收数。`reserved − settled` 是未决预留（发前预留后中断、传输错误或事务未结算），是否实收**未知**，缺证据记未知并保留原请求记录，不并入实发、不据此重发。`settled` 随每页即时写库，并非只在批末。目标日实际新增**以去重库行为准**，分有价、核实停牌、需另查三类；`inserted` 已含停牌行；页与行是两种单位，数值相等只是碰巧，`inserted + suspended == settled` 不作任何判断（含下方「复核失败」一条里的这一项）。完整对照与两个合成验收例见 [README.md §4.1](README.md)。以下三条是 2026-12-02 的历史版。

- **实发 = 同一 tag 各行 `stats.settled` 之和**（已结算账本），入库看 `inserted` 之和。
- **不要用 reserved−1，也不要用在途的 reserved 当实发。** 在途批可见 reserved 递增而 settled=0、inserted=0，属批末落库；预留后、HTTP 前因闩/STOP 释放才会 reserved−1，那是未发出，不是实发。
- 网络续跑会给同一 tag 再写一行：要按 tag 汇总（见 queries.md 第 2 类）。例：FM1126-B1 两行 285+215=500。

## 网络错误：续批 vs 硬停

### 可续（系统自动，同一 tag、同一出口）

- 错误码为 `network` 或 `daily_bars_resume_pending`，且不是 103/429/STOP。
- 错误率未超过 5%，无截断（单日应回行数与入库一致，missing=0）。
- 系统约 60 秒后新建续跑行；`rollq.sh` 的 `await_resume` 最多等 300 秒、最多续 3 次，再按 tag 汇总复核。
- 执行器不要手工重发同一 tag，不要在续跑空窗把 failed 当成终态硬停（此事已在 t1175 接续修过）。

### 硬停（立即停，不重试、不入新批）

- 上游 103 / 429 / STOP（TEAM-RULES：立即停止，不重试）。
- 错误率 >5%，或截断。
- 复核失败：最后一行非 done、前序失败不是可续码、issues≠0、settled≠reserved、inserted+suspended≠settled、missing≠0、写入了其它交易日。
- 监控告警 11–17（见下），写 `ALERT.txt` 后进程退出。
- 文件闩被重挂、库内 halted≠0、现场 STOP 文件存在。
- 时间守卫：22:45 后或将跨北京日，不再启新批（exit 4），次日由编排者续派；禁区则等待，不硬退出。

出处：t1138 / t1139 / 任务单停止条件；FM1126-B1 网络续跑实况见 health 报告 §t1175 接续⑤。

## 守卫时段（t1172）

禁区（北京）：09:25–11:35、12:55–15:05、17:00–17:50（含起不含止）。启动时刻 + 近 3 批最大耗时 + 10 分不得与禁区相交。22:45 后不启；不跨北京日。遇禁区按不超过 5 分钟一段等到禁区止点（其间做空档心跳检查）。

单批耗时近 3 批最大约 32 分（无数据时脚本默认 32，**默认值来自脚本，现网实测约 31–32 分**）。以此计，最晚启动约为 08:43、12:13、16:18、22:45。`mon-selftest.sh` 已用伪造时钟验证边界。

## 监控 7 项（mon.sh）

| 码 | 条件 | 验证 |
|---|---|---|
| 11 | 批在途时 ingest 进程退出 | 伪造输入已验证 |
| 12 | reserved 超 180 秒不涨 | 伪造输入已验证 |
| 13 | 批在途进入禁区 | 伪造输入已验证 |
| 14 | 批末 2 分钟无心跳 | 伪造输入已验证 |
| 15 | 空档无心跳 | 伪造输入已验证 |
| 16 | 工作日 17:50 后无例行日线批 | 伪造输入已验证 |
| 17 | 入队后 150 秒无在途批 | 伪造输入已验证 |

真实故障注入未做，标「逻辑已验证，实战未验证」。

## 唯一发送席交割

发送席 = 用户机 WSL 上唯一的 `rollq` 进程（持 `roll.lock`），经 ingest 的 `single_egress` 出网。交割时**不要重启 ingest**（会打断在途批），不要开第二出口。下列命令只在正式交割时执行；本单未执行停批。

### 1. 停止（先等在途结束）

```bash
# 只读：在途批数，必须等到 0
echo "select count(*) from app.daily_bars_outbox o where o.kind='mairui_daily_bars' and o.status in ('pending','running');" | RO

# 只读：谁持有滚动锁（不要杀 ingest 容器）
lsof "${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/roll.lock"
```

在途为 0 后，只向 **rollq 持锁进程** 发 `TERM`，确认进程退出、`lsof` 不再列出该锁。不要 `docker restart`，不要 `kill` ingest。

### 2. 核在途为零

再跑上面的 count，必须为 0。并核：halted=0、无新的 ALERT.txt、`roll-prev.txt` 与最后一批 tag 一致、账本最后一行已写「批末」或明确停点。

### 3. 移交锁与状态

交给接手方（只读核对其 sha256 与内容，不要改运行中的原件）：

- `${SYNC_RUNTIME}/sync-G-OPS-MAIRUI-FULLMKT-1201/` 下：`roll.lock`（应已空闲）、`roll-prev.txt`、`roll-state.txt`、`roll.log`、`list-info.txt`
- 自动账本：`${TEAM_REPORTS}/G-OPS-MAIRUI-FULLMKT-1201-work/ledger.md` 及 `${OBS}/ledger-auto.md`
- `stack-busy-G-OPS-MAIRUI-FULLMKT-1201.txt`：整单未结束不要删
- 脚本持久副本：`${TEAM_REPORTS}/G-OPS-MAIRUI-FULLMKT-1201-work/b1-exec/`（t1183 写入；`ops-templates-t1183.md` 是原稿附件，本次未入主线）

顾问锁 `ingest:single-egress` 仍由 ingest 持有，不必「移交」；接手方不新开采集进程即可。

### 4. 接手方重启

1. 按 t1183 核 `b1-exec` 与将要启动的 `/tmp/b1` sha256 一致。若 `/tmp` 已丢失，从 用户机持久目录恢复（命令见 t1183 文档）。
2. 用 `bgrollq.sh` 启动（不要用 `bgroll.sh`，它会覆盖 `roll-prev.txt`）。已有 flock 持有者则退出，避免双席。
3. 核：`lsof` 新进程持锁、在途仍为 0 或仅有刚入队的一条、入口日志出现 `ROLLQ start prev=…`。
4. 守卫时段内不启新批；11-13 之前只登记不发；北交所排除。

## 未验证

- 5000 次/60 秒上限是否已装入运行中的 TokenBucket（t1148 已裁定；现网实测仍约 16 次/分）。
- 例行/实时路径是否也持 `single_egress`；两发起方争用证据。
- 多日请求截断（目前只发单日）。
- 告警 11–17 的真实故障注入。
- 北交所回补路由（仍无，不发）。
