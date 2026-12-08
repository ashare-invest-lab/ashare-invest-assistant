# TB-14 无证分支日志刷屏降噪方案（只读）

- 执行：ai.3；时间：2026-12-07 21:36–21:41 MST；依据：TB-10 结论、当前源码、ingest 日志与配置；未改代码、未重启、未调麦蕊、未写库。

## 1. 定位与频率

- 日志点：`src/backend/app/marketdata/realtime_collect.py:589–593`
  ```python
  licence_id = active_licence_id(conn, owner, stamp)
  if licence_id is None:
      log.info("实时行情跳过：用户没有 active 证书")
      return 0
  ```
  该 `return 0` 发生在 `_owned_codes`、`_fetch_with_egress` 之前；无请求、无入队。
- 调用链：`app/workers/ingest.py:tick_realtime_quotes`（约 :148）按 `settings.business.realtime.intervals.quote_interval_s` 节流后调用 `realtime_quotes_task`；后者（`realtime_collect.py:659` 起）遍历所有 approved owner，每个无证 owner 每次 tick 都打同一行。
- 频率：`config/realtime.yaml` 的 `quote_interval_s=15`，`config/ingest.yaml` 的 `heartbeat.interval_s=15`；实际日志约每 15–16 秒一条，TB-10 的 348 条在 00:00–03:03Z 的盘中窗口内，当前复核已增至 447 条。午间休市后该分支不再执行（当前日志为 0 条新增），所以不是后台无限刷。
- 根因只是测试账号没有 active 证书；<USER> 有 active 证书；无证分支不消耗麦蕊请求或额度。

## 2. 方案 A（推荐）：状态变化日志 + 降级 debug

**做法（不改代码，仅方案）**
- 在 `realtime_collect.py` 维护进程内状态：按 owner 记录上一次是否“无 active 证书”。
- 首次进入无证状态：`log.info` 一条固定摘要（不打印 owner 名/ID；只写“有 N 个 approved owner 无 active 证书”或一个不含标识的计数），随后同状态每 tick 只 `log.debug`。
- 恢复 active 证书：`log.info` 一条“恢复 active 证书”固定摘要；进程重启允许再打一次首条。
- 可选：每 5 或 15 分钟输出一条聚合计数（不含标识），避免持续状态完全不可见。

**影响面**
- 只改日志辅助函数与状态容器；不改变 `licence_id is None` 的返回值、不改变外呼/入队、不影响 <USER> 的采集。
- 需要处理多 owner：状态应按 owner 区分；但日志内容不应泄露用户标识。
- 测试：现有日志断言可能命中一次；增加“同状态只首条 INFO、恢复时再一条”的单测即可。

**风险**
- 进程重启后首条会再出现一次；若 persistent 无证且无聚合，可能仍被忽略。
- 需要确保状态清理（owner 删除/证书恢复）不会导致重复 INFO 或内存泄漏；只保存小集合可接受。
- 日志摘要不含 ID，排障时无法直接知道是哪个账号；应同时在受控指标/内部诊断里保留计数，不要把用户名写进日志。

## 3. 方案 B（最小改动）：限频/降级为 debug

**做法**
- 保持现有 return，只把该行 `log.info` 改为 `log.debug`；或保留 INFO，但用进程内时间戳做每 owner 5/15 分钟一次限频。
- 可选再加一条每 5 分钟聚合 INFO，例如“无 active 证书 owner=1，本窗口跳过 N 次”，仍不含名称/ID。

**影响面**
- 代码变更最小，通常一行；不触碰采集路径、数据库、外呼、限额。
- INFO 日志从每 15 秒一条降为 0 或每 5/15 分钟一条；原始逐次证据不再保留。

**风险**
- 直接降为 debug 时，默认 INFO 日志下完全看不到该状态；如果测试账号长期无证，可能掩盖证书配置错误。
- 限频需要处理进程重启和时钟，仍可能重复首条；日志量下降但不会自动区分“无证”与“其他跳过”。
- 若保留 `log.info` 但仅降频，需确认不与其他日志限频实现冲突；不影响配额。

## 4. 对比与建议

| 维度 | A 状态变化 | B 限频/降级 |
|---|---|---|
| 日志量 | 每次状态变化一条，最低 | 0 或每 5/15 分钟一条 |
| 实现复杂度 | 中：状态容器/恢复/聚合 | 低：单行或时间戳 |
| 可观测性 | 有进入/恢复事件 | 默认 INFO 下可能消失 |
| 误报风险 | 低；需防状态泄漏 | 中；可能长期静默 |
| 配额/外呼影响 | 无 | 无 |
| 风险 | 重启重复首条、需测试状态清理 | 隐藏证书配置故障 |

**建议**：优先 A；若本迭代只想止血，用 B 的“首条 INFO + 后续 debug + 5 分钟聚合”折中。两套都不应改 `return 0`，也不应把无证账号的标识写入日志。另可单独立项决定是否停用/保留测试账号；本次不执行任何账号或代码变更。

## 5. 证据

```text
realtime_collect.py:589-593 无 active 证书 -> log.info -> return 0
ingest.tick_realtime_quotes  -> quote_interval_s=15（config/realtime.yaml:5）
heartbeat.interval_s=15      -> 每轮 maintenance tick（config/ingest.yaml:26）
日志频率实测约 15–16 秒/条；午间休市后无新增
TB-10 当前 447 条；全部无证分支，外呼前返回
```
- 未改代码、未执行方案；方案 A/B 均为待审建议。


---

## ai.2 独立复核与收敛方案（2026-12-08 11:40 MST 直派）

- 2026-12-08 11:42 MST | ai.2 | DONE | TB-14-NOCERT-LOG | 只读方案，未改代码。
- 固定依据：`origin/orch/tmux-direction@cfdcc86f` 的 `docs/tmux/DIRECTION.md` 末节，以及 11:40 MST 直派。
- 源码基点：`origin/main@5092b11572161d95bcd4f2eb8014aceb98d88cb9`；运行树为 `06f865319988d817a2fe11fe6994b981956893c8`，本单涉及的 `realtime_collect.py`、`workers/ingest.py`、`config/realtime.yaml` 与前者无差异。

### 1. 独立定位

- `src/backend/app/marketdata/realtime_collect.py:590-593` 仍是每个 owner 每轮 `active_licence_id(...) is None` 就打 INFO 并 `return 0`。
- 该返回位于 `_owned_codes` 和 `_fetch_with_egress` 之前，所以此分支不读取持仓/自选代码、不读取证书值、不创建出口租约、不发送 HTTP、不入队；降噪不得改变这些顺序和返回语义。
- `realtime_quotes_task`（同文件 :659 起）遍历全部 approved owner；`src/backend/app/workers/ingest.py:148-184` 按 `quote_interval_s` 节流调用。`config/realtime.yaml:5` 当前为 15 秒，因此一个持续无证的 owner 在盘中理论上每分钟可产生 4 条相同 INFO。
- 未找到可复用的日志限频/去重辅助器；不建议为本问题另建通用日志框架。
- 只读实测：`aia-local-ingest-1` 的 `StartedAt=2026-12-08T12:51:11.354610871Z`；对该容器现有全部日志按完整固定文本聚合，`matches=0`。这只能说明当前保留日志未复现，不能据此认定问题已消失；旧报告所记的盘中刷屏仍与当前代码路径一致。

### 2. 推荐：按 owner 状态去重 + 15 分钟持续摘要

后续实现时只在 `realtime_collect.py` 增加进程内、小规模的日志状态，不新增配置项：

1. 每个 owner 首次发现无 active 证书时打 1 条 INFO；之后相同状态不再逐轮 INFO，只在内存累计跳过轮数。
2. 同一无证状态持续达到 15 分钟时打 1 条聚合 INFO，包含累计跳过轮数；以 monotonic clock 判定，不用墙上时钟，也不靠 sleep。
3. 该 owner 恢复 active 证书时打 1 条恢复 INFO，并清除对应状态；再次无证视为新状态，可再打首条。
4. 自动全量轮每轮以当前 approved owner 集合清理已不属于集合的状态，防止长期运行时累积失效 UUID；显式单 owner 调用只更新该 owner，不清理其他状态。
5. 状态键可使用内存 UUID，但所有日志正文继续不含 owner 名、owner UUID、证书 ID 或证书值；恢复后及重启后的首条重复是可接受边界。

按一个持续无证 owner 估算，INFO 从约 4 条/分钟降为首次 1 条加每 15 分钟 1 条；既止住刷屏，又不会像单纯改 DEBUG 那样让长期配置错误完全不可见。进程重启会重新产生首条，这是有意保留的可观测性，不做持久化去重。

### 3. 不推荐的替代路线

- **仅把 INFO 改成 DEBUG**：改动最小，但默认 INFO 级别下长期无证完全静默，排障信号丢失。
- **按整条消息全局限频**：实现少，但多个 owner 会互相吞掉首次/恢复事件；无法证明被抑制的是同一状态。
- **在日志中附 owner 名称或 UUID 便于排障**：不建议扩大用户标识暴露；需要定位账号时应走受控诊断查询，而不是高频应用日志。

### 4. 后续实现的验收用例（本轮不执行）

- 同一虚构 owner 连续无证多轮：只首条 INFO，transport、凭据加载、出口租约均零调用，返回值仍为 0。
- fake monotonic clock 下 899 秒无续报、900 秒恰一条聚合，摘要中的累计轮数正确。
- 无证 → 有证 → 无证：各有一次状态变化 INFO，恢复后旧计数不泄漏到新状态。
- 两个虚构 owner 独立去重；从 approved 集合移除后状态被清理；日志不出现任一 UUID。
- 保留现有“无 active 证书不得 fetch”的测试，并运行 `test_tb213_realtime_collect.py` 与 `test_tb221_ingest_realtime.py`；不通过放宽日志断言取得绿灯。

### 5. 边界与未验证项

- 本轮只读 Git、配置和容器日志聚合并写本回执；未改产品代码、未改运行树、未重启、未写库、未调麦蕊、未清 HALT、未读取任何证书或密钥内容。
- 当前容器未复现刷屏，故没有新测得的盘中实际间隔；15 秒是现行配置和调用链推导值，旧实测频率沿用上方 ai.3 记录但不冒充本轮实测。
- 本回执只是待审方案，不代表方案已经实现或验收。


### 结论

推荐采用「按 owner 状态去重 + 每 15 分钟持续摘要 + 恢复时 INFO」，不单纯降为 DEBUG，也不在日志中增加用户或证书标识。
本轮只出方案，未实施、未改代码；启用前须经非作者交叉审，并由 ai.5 组长终审。
