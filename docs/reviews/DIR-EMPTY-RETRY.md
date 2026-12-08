# DIR-EMPTY-RETRY｜empty_response 一次有界延迟重试

- 执行：ai.3；分支 `cli/EMPTY-RETRY`；基点 `origin/main` `07c44512`；只改 `daily_bars.py`、`daily_bars_consumer.py` 和对应单测，未改运行树/8080。
- 依据：DIR-DAILY-MISSING-DIAG 已确认 empty_response 不是全局参数/窗口问题；本单只增加一次有界 retry，不伪造价格/停牌。

## 1. 实现要点

- 常量：`EMPTY_RESPONSE_RETRY_LIMIT = 1`、`EMPTY_RESPONSE_RETRY_DELAY_S = 600`（每次延迟最多 600 秒，最多一次，均写在代码中）。
- 触发条件：HTTP 200 且返回 `DailyBarsResult` 的 `bars` 为空；尚未用过该 code 的重试次数；**当前调用数仍小于批次 cap**；且 `STOP/HALT` 均不存在。只重试同一 code/同一页，不扩大计划。
- 预算：重试计入同一个 `calls`/`cap`；`calls < cap` 才允许，cap 不提高、不新建 tag/额度。预算耗尽直接保留原始 `empty_response`。
- 门禁：重试前的 sleep 后重查 `STOP/HALT`；发送仍经同一个 `MairuiDailyBarsSource`/共享 egress、lease、许可证和响应结算。消费者在 retry 上下文只跳过重复 reservation，不改变正在使用的 attempt/pipeline；没有新 outbox 或新 cap。
- 语义：首次空→重试成功只写实际成功 bars；重试仍空则仍由 `target_results` 记录 `missing_reason=empty_response`；不写 0、不伪造停牌、不修改空响应正文。

## 2. 测试

使用现有 `test_daily_bars_gapfill.py` 的虚构 `999991.SH`–`999995.SH` 与合成 transport，全覆盖零 socket：

```bash
AIA_TEST_DATABASE_URL=<临时回环 PG> AIA_TEST_REDIS_URL=<临时回环 Redis> \
  PYTHONPATH=src/backend pytest -q -c tests/pytest.ini \
  tests/backend/unit/test_daily_bars_gapfill.py -k 'empty_response or no_target_rows'
# 4 passed, 47 deselected
```

覆盖：
- 首次 empty_response 后重试成功：2 次合成 send、1 行入库、无 target_results 空项；
- 重试仍空：保留唯一 `empty_response` target result、无日线行、无 0 填充；
- cap=1 时预算耗尽：只发送 1 次，不再重试，仍保留 `empty_response`；
- 原有 no-target-row 场景更新为一次 bounded retry 语义。
- Ruff 对两个生产文件通过；`git diff --check` 通过。

## 3. 未验证/风险

- 600 秒延迟采用进程内 `time.sleep`，会占用当前 daily worker 的执行时间；本单未改任务排程/调度器，是否符合长期吞吐需复审裁定。若要求非阻塞调度，应改为 durable delayed intent，需另案。
- retry 复用同一页面 reservation，只跳过重复 reservation，不新增独立 request-log/额度；真实上游重复调用的证据语义需复审。
- 未在 8080 部署、未调麦蕊、未写生产库；临时 PG/Redis 仅用于单测，已清理。
- 未跑完整仓库测试；本文件只报告定向用例。
