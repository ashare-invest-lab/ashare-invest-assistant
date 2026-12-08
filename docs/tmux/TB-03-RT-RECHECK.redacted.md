# TB-03 盘中实时复核（只读）

- 执行：ai.3；时间：2026-12-07 20:01–20:05 MST（北京 12-08 11:01–11:05）；对象：`aia-local` 运行栈、`market.quotes_snapshot`、`market.minute_bars`、`ops.ingest_request_log` 与 ingest/worker 日志。
- 全程只读：未调麦蕊、未写库、未重启/重建、未动 HALT/STOP、未读密钥；结果只记计数、时间和固定状态，不输出行情值/证书/用户标识。

## 结论

- **实时快照在流动。** `market.quotes_snapshot` 查询时已有 **1,771,351 行**，`max(ts)=2026-12-08 03:03:22Z`（北京 11:03:22）；`ops.ingest_request_log` 的 `dataset=quotes_snapshot` 最近请求在 `03:03:05Z` 为 `done/HTTP 200`，前几笔也均 200。最新 `<CODE>` 行 `ts=03:02:49Z`、`fetched_at=03:03:09Z`，价格/量额非空。
- **<CODE> 的 `t=null` 是用户权限/读取范围差异，不是全站停流。** 当前 2 个 approved users、只有 1 个 active 证书；用正式 `read_quotes` 对两个 owner 只读对照：有 active 证书的 owner `t_present=true`（`status=stale`），无 active 证书的 owner `t_present=false`（`status=unavailable`）。ingest 日志从 00:00Z 起有 **348 条**“用户没有 active 证书”，未出现 `EgressDenied` / `STOP_or_halt_present`。因此 TB-02c 的 `t=null` 与“该进程使用的用户没有 active 证书（或在其首个快照前读取）”一致；不能据此判全站行情停流。
- **分时 `minute_bars` 12-08 为 0 行，当前不是故障。** 个人/listed 分时的当日路径 `personal_minute_close` 在 `in_window` 中要求北京 **15:00 之后**才开始；当前 11:0x 不在采集窗口。`market.minute_bars` 最新仍为 12-07 07:00Z，`minute_1207` 由已完成的 R2 历史路径写入；12-07 历史补采窗口已过（北京 12-08 09:15），不应在当前时段期待新的 12-08 分时。
- **与日线 HALT 的关系：无直接关系，单列。** 当前活动 `/run/aia/state/halt/mairui-daily-bars.HALTED` 只由日线路径使用；实时 `realtime_collect` 检查的是 `daily_lists.HALT`（`mairui-daily.HALTED`，当前仅归档），分时 today 路径还检查日常/例行闩；当前没有对应活动文件，且日志无 `EgressDenied`/`STOP_or_halt_present`。日线 HALT 不应清来“救实时”，也不能解释 <CODE> 的 `t=null`。
- **旧验收口径需修正**：`market.realtime_quotes` 无写入方、`minute5_bars` 仅 TDX 导入，不能用它们的行数判断麦蕊实时链；实时链路验收对象应为 `quotes_snapshot` 的 `max(ts)`/新增行与 `quotes_snapshot` 请求日志。

## 证据片段

### 1. 实时快照
```text
select max(ts), count(*) from market.quotes_snapshot;
max_ts=2026-12-08 03:03:22+00  rows=1,771,351

select requested_at,status,http_status from ops.ingest_request_log
where dataset='quotes_snapshot' order by requested_at desc limit 3;
2026-12-08 03:03:05.028+00 | done | 200
2026-12-08 03:01:47.014+00 | done | 200
2026-12-08 03:00:30.216+00 | done | 200
```

### 2. <CODE> 用户对照（只读；用户标识不出）
```text
owner1 active_licence=yes t_present=true  status=stale
owner2 active_licence=no  t_present=false status=unavailable

<CODE> latest: ts=2026-12-08 03:02:49+00
  price=<VALUE> volume=<VALUE> amount=<VALUE> fetched_at=03:03:09.920Z
```

### 3. 分时与调度
```text
select max(ts),count(*) from market.minute_bars;       -- 2026-12-07 07:00:00+00 / 2,193,600
select count(*) from market.minute_bars where ts >= '2026-12-08 00:00:00+00'; -- 0
personal_minute_close.in_window: listed -> at.time() >= 15:00（北京时间）
```

### 4. HALT 与日志
```text
/run/aia/state/halt/mairui-daily-bars.HALTED  (18B, upstream_hard_stop)
/run/aia/state/halt/mairui-daily.HALTED       ABSENT（只有 arch 归档）
STOP_ABSENT
ingest 00:00Z 起: EgressDenied/STOP_or_halt_present/halt_present = 0
ingest 00:00Z 起: "用户没有 active 证书" = 348
```

## 根因归类

1. **实时行情**：链路正常流动；`t=null` 归因为读取用户无 active 证书（当前只有 1 个 active 证书、2 个 approved 用户），或读取早于该用户首个快照。不是 HALT、不是报价表停止写入。
2. **分时**：当前时段尚未到 15:00 的当日采集窗口；12-07 的历史补采窗口已关闭；不能以 12-08 上午 0 行认定分时链路故障。
3. **日线 HALT**：仅影响日线补采，与实时/分钟路径无直接关系；实时日志无 HALT/EgressDenied。
4. **观测口径**：`realtime_quotes` 无写入方、`minute5_bars` 只有 TDX 导入，旧验收SQL需改用 `quotes_snapshot`。

## 恢复建议（只建议，不执行）

- 实时：无需清 HALT、无需重启；用拥有 active 证书的用户重新执行读取，并在 30 秒 stale 阈值内看 `quotes_snapshot.max(ts)` 与 `/quotes` 的 `t`。若仍 `t=null`，先核该用户 `active_licence_id` 与读取时点，不要按全站故障处理。
- 分时：等北京 15:00 后按现有 listed 收据看当日路径；12-07 已过历史窗口，不做当日补采。不要用日线 HALT 文件替代分时收据检查。
- 可观测性：建议另单把 `EgressDenied.code` 写入分钟告警（#872 已修的两处日志），以便下次直接区分 `halt_present`/`core_denied`/限流；本单不改代码。
- 验收口径：继续用 `quotes_snapshot`（不是 `realtime_quotes`）和 `quotes_snapshot` 请求日志；`minute5_bars` 不作为麦蕊实时恢复项。

## 不确定项

- 未能直接取得 TB-02c 进程使用的 owner；上述 `t=null` 归因由“两用户 active 对照 + 348 条无 active 证书日志”推定，不是从该进程内部取值。
- 当前 `<CODE>` 的 active-owner 读取为 `stale`（快照约 1–2 分钟前），说明“在流动”不等于“每笔新”；未把它误报为 fresh。
- 未调用 `/api/v1/quotes` 的登录态（无授权会话），只读数据库与正式 `read_quotes`；未验证前端缓存/页面刷新。


## ai.2 独立复核｜2026-12-07 21:37:47–21:41:22 MST（北京 12-08 12:37–12:41，午休）

MEMBER_STARTED: TB-03-RT-RECHECK-1207 | 2026-12-07 21:37:47 MST | ai.2 | `git branch --show-current` → `team-b`。只读 SQL 均在应用现有引擎的 `BEGIN TRANSACTION READ ONLY` 中执行；未输出行情数值、用户标识或证书内容。

**结论：AI5 的核心归因仍成立，但状态已有推进：快照已恢复；12-07 历史分时已补入；当前午休和 listed 今日分时未开窗均属正常，不是“仍未恢复”的故障。**

### 1. 快照与正式 `/quotes`：有当日数据，恢复已实证

- `market.quotes_snapshot`：总计 **1,883,447** 行，北京 12-08 当日 **499,230** 行；`max(ts)=2026-12-08 11:29:54+08:00`，`max(fetched_at)=11:29:58.244104+08:00`。
- `ops.ingest_request_log` 当日 `quotes_snapshot` 共 **90 条，全部 done**；最近为 `11:29:43.989432+08:00 / done / HTTP 200 / market.intraday`，此前数次也均 200。北京 11:30 午休后请求数 **0**，与当前调度一致。
- 独立进程内正式 GET `/api/v1/quotes?codes=<CODE>`（active owner）实得 HTTP **200**；`t=data_as_of=2026-12-08T11:29:25+08:00`，`data_status=stale`，价格/量额字段类型均存在但未输出值。午休 `_reference_time=11:30`，计龄 35 秒，stale 判定一致；调用前后 `ingest_request_log/daily_bars_outbox/pipeline_runs` 差均 0。脱敏日志 `/tmp/ai2-tb03-quotes.log`。

### 2. 分时：12-07 已补，12-08 尚未到采集窗口

- `market.minute_bars` 总计 **2,193,600** 行，`max(ts)=2026-12-07 15:00+08:00`。北京 12-07 实有 **911,760 行 / 3,799 码**，时间 09:31–15:00；**3,799 码全部各 240 行**。
- 北京 12-08 当前 **0 行**是正常窗口状态：`personal_minute_close.in_window` 对 listed 仅在北京 **15:00 后**开启。当前正式 `_listed_grant` 有效，`listed_in_window=False`；history grant 已随 09:15 截止失效。需 15:00 后观察 `listed.close.minute` 新请求和当日行数，才能把“今日 listed 分时恢复”判为 PASS。
- 12-07 历史补采请求结果：done/complete **3,799**；另有 failed **9**，其中 `network_result_unconfirmed=7`、`partial_or_invalid=1`、`scope_changed=1`。这是已结束历史批次的独立余缺，不是当前盘中快照故障，也不能用今日 0 行解释。
- **个人范围仍有真实缺口**：`personal-minute-close.json` 的 `expires_at=2026-12-04T17:58:00+08:00`，当前 `_grant` 返回无效；17:50–17:58 个人分时不会采集，除非另获授权续签。本席未改收据。

### 3. 空表口径与门禁

- `market.realtime_quotes=0`、`market.minute5_bars=0` 仍属预期：前者没有现行写入方，后者只存 TDX `.lc5` 历史；二者均不能作为麦蕊实时恢复判据。
- 近 90 分钟 ingest 日志：`STOP_or_halt_present=0`、`EgressDenied=0`、`shared_rate_limited=0`；持续输出 `实时行情跳过：交易时段为 lunch_break`，是明确休市正常证据。
- `STOP`、`mairui-daily.HALTED`、`mairui-daily-bars-routine.HALTED` 均 ABSENT。唯一活动 `mairui-daily-bars.HALTED` 属日线历史路径，不阻塞实时或 listed today 分时，不应清除来“恢复”本链。
- 8 个 `aia-local` 服务均 healthy。

**分类汇总：已恢复＝当日 quotes_snapshot 与持证 `/quotes`；正常暂无新数＝午休快照、15:00 前 listed 今日分时；仍缺＝个人分时有效收据、12-07 历史批次 9 次失败。下一有效判定点为北京 13:00 后快照续流、15:00 后 listed 分时。** 全程未调麦蕊、未写库、未改运行树、未重启或清闩。

---

## 编排者 11:20 直派复核｜2026-12-08 11:44 MST（北京 2026-12-09 02:44；12-08 交易日已收盘）

- 执行：ai.3（%4）｜DONE｜只读。依据 `origin/orch/tmux-direction@cfdcc86f`「编排者裁定（12-08 11:20 MST）」第 6 条：ai.3 复核盘中分时、快照、实时数据还没恢复的问题；服务主线「实时行情可用」。
- 运行树：`aia-local` 8 个容器均 healthy；ingest 已于北京 12-08 20:51（MST 05:51）重启到 `main-live@06f86531`（提交标题 "merge: sync main 1208A"；容器内 `personal_minute_close.py` 的 md5 与 06f86531 一致）。旧 TB-03/TB-22 在同步前的树；本节是同步后复核。ingest 重启前的旧日志不再保留，18:05 以后的让行细节取不到，改用请求日志的持久证据。
- 方法：只读 SQL（READ ONLY）、`docker ps/logs`、只读收据字段（只取 cap/expiry，不打印 licence/user 值）、8080 匿名探活。未调麦蕊、未写库、未改运行树/HALT、未读证书密钥口令、未登录。

### 结论（先看）

1. **快照/全市场实时：已恢复，12-08 全天连续。** `market.quotes_snapshot` 北京 12-08 共 **969,890 行 / 5,581 码**；全市场批 **173 个**（09:31:54–15:06:17 北京），`max(ts)=15:05:06`，收盘批 `fetched_at=15:06:17`。`ops.ingest_request_log` 当日 `mairui.ssjy_all` 盘中 **173 done + 收盘 1 done、0 failed**。交易时段内仅 2 个 >120s 的自然间隔：09:46→09:48（121s）和 14:56→15:06（收盘槽切换 588s）；午休 11:29→13:00 属正常。全表 **2,354,107 行**。
2. **个人实时：后端轮次在跑，不是停流。** 12-08 个人报价写入批 **848 个**（同一 active licence；每批 ≤6 码，约 17s 一轮）；`market.realtime_quotes` 仍 0 行属无写入方的预期空态。当前 **2 个 approved users、1 个 active licence**；无 active 证书的是测试账号，交易时段会继续出现「用户没有 active 证书」跳过日志（TB-10 已定性，不是全站故障）。匿名 8080：`/terminal=200`、`/health=200`、`/api/v1/quotes=401 AUTH_REQUIRED`；本人登录态与页面未测（无授权会话）。
3. **listed 分时：仍未恢复。** 北京 12-08 `market.minute_bars` 只有 **1,190 码 / 285,590 行，全部 SZ**（1,190/2,902＝41.0%；目标 5,217，总覆盖率 **22.8%**）；其中 1,185 码各 240 行、5 码各 238 行（缺 14:59、15:00）。SH 0 码（2,315 个未采）。最后写入 **18:05:26**，最后请求 18:05:34 为 `queued`；15:00/16:00/17:00/18:00 四个小时分别发 **509/529/111/42** 次，17:00 后急剧变慢、18:05 后至当日窗口结束（listed 窗口为 `time>=15:00`，跨零点即换日）**0 新请求**。listed 收据 `max_calls_per_licence_day=5,222` 未用完，没有 103/429；与当日/历史高优先级任务让行一致（TB-22 在 17:10 前已计 144 次 `higher_priority_pending`），不是上游停机。
4. **12-07 listed 历史分时也仍未补齐。** 12-07 共 **3,799/5,223 码（72.7%）**：SZ 2,897/2,905（99.7%），SH 902/2,318（38.9%）；**1,415 个 SH 码未尝试 + 9 笔失败**（7 网络未确认、1 HTTP 200 载荷不全、1 截止 scope_changed；见 TB-17）。历史窗口已于北京 12-08 09:15 关闭，最后成功写入 09:14:52，当前无续采入口。
5. **个人分时：仍未恢复，卡在收据。** `personal-minute-close.json` 的 `expires_at=2026-12-04 17:58`（文件 mtime 北京 12-03 23:10），`max_calls_per_licence_day=6`；12-08 个人 `today.1m` 请求 **0**。12-09 17:50–17:58 窗口仍会空采集，除非续签新收据。
6. **当前时点（北京 02:44，pre_open）：没有新快照/分时是正常休市，不是故障。** 8 容器 healthy；`STOP`、`mairui-daily.HALTED`、`mairui-daily-bars.HALTED`、`mairui-daily-bars-routine.HALTED` 全部 ABSENT（旧 TB-03 看到的日线 HALT 已被清掉，属日线路径维护，不是实时恢复的原因，也不应借此判断实时链）；`ingest:paused` 空、heartbeat TTL 593、队列深度 0；重启后日志 0 条 `ERROR/Traceback/EgressDenied/STOP_or_halt_present`，持续 `pre_open/closed` 跳过为正常。

### 与旧结论的对照

| 项 | 旧 TB-03（北京 12-08 11:03） | 本次（北京 12-09 02:44） | 判定 |
|---|---|---|---|
| 全市场快照 | 当时在流动，1,771,351 行表总计 | 12-08 全天 173 个全市场批、5,581 码、0 失败 | **已恢复且完整** |
| listed 分时 | 12-08 0 行（15:00 前未开窗） | 12-08 1,190/5,217（22.8%），12-07 3,799/5,223（72.7%） | **仍未恢复（覆盖真缺）** |
| 个人分时 | 收据过期 | 收据仍过期，12-08 0 请求 | **仍缺，需续签** |
| 个人实时 `t=null` | 无证测试账号 | 2 approved/1 active，无证账号仍会跳过；活跃证后端轮次在跑 | **不是全站故障** |
| 日线 HALT | 活动 | 已 ABSENT | 与本链无关 |
| 8080 匿名 API | 业务 API 需登录 | `/quotes` 仍 401；页面/SSE 未测 | 未变 |

### 判定

- **实时快照后端已经可用**：12-08 全天连续、收盘批完整，当前休市无新数是正常。
- **「分时还没恢复」仍然成立**：12-07 缺 1,415 个 SH 码 + 9 次失败；12-08 只采到 1,190 个 SZ 码，SH 0，5 码各缺 2 根；18:05 后被高优先级任务让行后未再续采，当日窗口已过。
- **个人分时**：卡在 12-04 到期的收据，需用户/编排者续签；不是代码或上游故障。
- 因此对「实时行情可用」只能签：**后端全市场快照可用；listed/个人分时覆盖未完成；本人页面与 SSE 需登录、未测**。与 TB-22 的结论一致，未发现回归。

### 未验证

- 本次没有登录会话，本人 `/quotes`、`/stream`、页面与 SSE 未验证；只读匿名接口为 401。
- ingest 于 20:51 北京重启，17:00–20:51 的旧容器日志不在；18:05 之后 minute 让行的逐条原因只能由请求日志和 TB-22 的 144 次计数推定，未从旧日志逐行复核。
- 12-09 09:30 开盘后的新会话尚未发生；下一次有效判定点为北京 12-09 15:00 后的 listed today 与 17:50–17:58 的个人窗口。
- 12-08 的 5 个 238 行码与 12-07 的 9 笔失败明细沿用 TB-16/TB-17，未在本节重复取证券代码。

### 边界

- 只读：所有 SQL 在 `BEGIN TRANSACTION READ ONLY` 内，只查 `market.quotes_snapshot`、`market.minute_bars`、`market.realtime_quotes`、`market.minute5_bars`、`ops.ingest_request_log`、`app.users/user_data_licences` 与收据的 cap/expiry 字段；`docker logs/ps`、`redis-cli GET/TTL`、8080 匿名 `GET`。
- 未调麦蕊、未写运行库、未改运行树、未动 HALT/STOP、未重启或清闩、未读证书/密钥/口令、未输出用户标识或真实证券代码明细。
