# DIR-INDEX-COVERAGE-IMPL｜六指数每日覆盖实施

- 作者：ai.2；基点：`cli/INDEX-COVERAGE@cdf2f6f6c63d96b17c2ea1e06d1e41d80fdad2e1`。
- 边界：仅本分支实现与合成测试；未合入、未开 PR、未部署、未改运行树或 `/run/aia/receipts`，未调麦蕊、未写正式库。

## 调用量与范围

每日完整新取为：

```text
1 × /hsindex/list/ + 6 × /hsindex/history/{code}/d/ = 7 calls
```

六个代码为 `000001.SH`、`399001.SZ`、`399006.SZ`、`000300.SH`、`000905.SH`、`000688.SH`。复用合格目录时最多只需 6 次历史请求；六码同证当日正式版本齐全时为 0 次。`index.benchmark.close` 的 `max_calls_per_licence_day` 从 2 改为 7，其他任务 cap 不变。

## 实现

- `benchmark_close.CODES` 固定六码，`SCOPE` 由目录路径和六条历史路径生成，`DAILY_CAP=7`；`_grant` 只接受 cap 7 的匹配授权。
- 调度向 `IndexCollector` 传六码，并以六码当日版本齐全作为完成条件，不再只看沪深 300。
- 目录仍按 endpoint 每日至多一次；历史请求沿用原 `params_hash` 按许可、周期、代码路径和查询窗防重，避免通用的 `index_bars.history` 日志键把六个不同代码误判为重复。
- `deploy/runbooks/index-benchmark-close-seven.json.template` 给出 cap 7 和全部七条端点的授权模板，仅为模板，不是现役收据。runbook 已同步六码与调用量口径。

## 测试

- 新增正式调度路径合成用例：1 次目录＋6 次历史，顺序及路径精确匹配；六个版本均落隔离库；同日重跑零新增请求；模板 endpoint/cap 与代码常量一致。
- 既有单码场景显式使用单码夹具，继续覆盖授权撤回、未决不重发、优先任务、报告时点和共享出口。
- 一次性 TimescaleDB/PG16 中运行 `tests/backend/unit/test_benchmark_close.py`：**25 passed、0 failed、0 skipped**，日志 `/tmp/ai2-index-coverage-full.log`。
- 新增用例单独首跑：**1 passed**，日志 `/tmp/ai2-index-coverage-six.log`。
- 产品文件 ruff 通过；`git diff --check` 通过。全部传输为虚构适配器，真实麦蕊调用 0 次。
