# DIR-EMPTY-RETRY｜empty_response 一次有界延迟重试

- 执行：ai.3；分支 `cli/EMPTY-RETRY`；基点 `origin/main` `07c44512`；只改 `daily_bars.py`、`daily_bars_consumer.py` 和对应单测，未改运行树/8080。
- 依据：DIR-DAILY-MISSING-DIAG 已确认 empty_response 不是全局参数/窗口问题；本单只增加一次有界 retry，不伪造价格/停牌。

## 1. 实现要点

- 常量：`EMPTY_RESPONSE_RETRY_LIMIT = 1`、`EMPTY_RESPONSE_RETRY_DELAY_S = 600`、`EMPTY_RESPONSE_RETRY_TOTAL_WAIT_S = 600`（每批总等待上限）。
- 触发条件：HTTP 200 且返回 `DailyBarsResult` 的 `bars` 为空；尚未用过该 code 的重试次数；**当前调用数仍小于批次 cap**；且 `STOP/HALT` 均不存在。只重试同一 code/同一页，不扩大计划。
- 等待方式：不再一次性 `sleep(600)`；按 1 秒片段等待，每片前检查 `STOP/HALT`，可被打断；本批所有 retry 共用 600 秒总等待上限。它仍在既有 `single_egress` 租约内（这是本次选择的可打断+总上限替代方案），复审若要求完全非阻塞，需另案改 durable delayed intent。
- 预算：`calls += 1` 在首次请求返回后、决定重试前执行；重试也计入同一个 `calls`/`cap`，`calls < cap` 才允许。cap 不提高、不新建 tag/额度；预算耗尽直接保留原始 `empty_response`。
- 门禁：重试发送前通过 `preflight` 调 `reserve(mark=False)` 重跑门禁（批次 cutoff、DB HALT、授权、call cap、gapfill/multiday/pause/history window），不是只查文件；`reserve(mark=False)` 在 `if not mark` 处提前返回，**不直接复核 `egress.lease_is_valid`**。租约失效由传输层 `check_gates`/`EgressDenied` 兜底。消费者仅跳过重复 reservation，保留原 attempt/pipeline/收据。
- 审计：第二次真实 send 不重复增加 `settled`，改为写入 `empty_retry_calls`，且一次成功原始页仍 `reserved=settled=1`；多出的真实请求在 pipeline stats 可见。首次空成功/仍空均保持该计数，不伪零、不伪造停牌。
- 语义：首次空→重试成功只写实际成功 bars；重试仍空则仍由 `target_results` 记录 `missing_reason=empty_response`；不修改空响应正文。

## 2. 测试

使用现有 `test_daily_bars_gapfill.py` 的虚构 `999991.SH`–`999995.SH` 与合成 transport，全覆盖零 socket：

```bash
AIA_TEST_DATABASE_URL=<临时回环 PG> AIA_TEST_REDIS_URL=<临时回环 Redis> \
  PYTHONPATH=src/backend pytest -q -c tests/pytest.ini \
  tests/backend/unit/test_daily_bars_gapfill.py -k 'empty_response or no_target_rows'
# 4 passed, 47 deselected
```

覆盖：
- 首次 empty_response 后重试成功：2 次合成 send、1 行入库、无 target_results 空项，`empty_retry_calls=1` 且 `reserved=settled=1`；
- 重试仍空：保留唯一 `empty_response` target result、无日线行、无 0 填充，`empty_retry_calls=1`；
- cap=1 时预算耗尽：只发送 1 次，不再重试，仍保留 `empty_response`；
- 原有 no-target-row 场景改用日常单页 batch，更新为一次 bounded retry 语义。
- Ruff 对两个生产文件通过；`git diff --check` 通过。

## 3. 未验证/风险

- 600 秒总等待仍发生在 `single_egress` 租约内，会占用当前 daily worker/出口；虽可被 STOP/HALT 打断且有总上限，但若要求完全非阻塞，应另案改 durable delayed intent。
- retry 复用同一页面的 attempt/pipeline，只跳过重复 reservation；额外真实请求通过 `empty_retry_calls` 审计，尚需复审确认 request-log 呈现是否需要进一步独立行。
- **已知残留：** 重试 preflight 不直接重跑 `egress.lease_is_valid`（`reserve(mark=False)` 提前返回）；租约有效性仅靠传输层 `check_gates`/`EgressDenied` 兜底。
- 未在 8080 部署、未调麦蕊、未写生产库；临时 PG/Redis 仅用于单测，已清理。
- 未跑完整仓库测试；本文件只报告定向用例。
