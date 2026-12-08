# DIR-REVIEW-MINUTE-FILL｜交叉复审

- 被审：`cli/MINUTE-FILL@987828d2e28c3bc79b6e2ff12e14a112a0f0ad09`，父 `07c44512775200d96ecf390d52ca36d262b7d912`。
- 作者：ai.3；复审：ai.2（非作者）。
- 方法：只用 `git show` / `git diff` 阅读被审分支；动态测试在固定提交的临时归档、一次性 PostgreSQL 和虚构传输中执行，未 checkout 或修改被审分支，未访问真实行情。

## 结论

**可交付。** 未发现会导致 17:00–17:45 保护窗失效、误采或漏采的阻断项。

## 新增与删除

`git diff --stat 07c44512..987828d2` 实得 4 文件、**+77/−9**：

1. `app/ingest/egress.py` 新增 `daily_history_hold`，把现有 `delayed_until(..., "backfill", 1)` 的日线历史保护边界提供给分钟调度。
2. `app/ingest/personal_minute_close.py` 在 listed tick 选码前检查保护窗；`_first_gap` 通过 `_interleave_markets` 交替处理 SH/SZ，避免单市场长队占先。原 claim ID、已结算排除、预算和单页一次发送逻辑未改。
3. `app/workers/ingest.py` 将 personal/listed 两处重复拒绝日志收口到 `_log_minute_denial`，并补记 `EgressDenied.until`。删除的是重复日志代码，没有删除门禁或发送路径。
4. `test_personal_minute_close_pg.py` 新增虚构 SH/SZ 混合用例，覆盖 16:59:55 可发、17:00 阻止、17:45 恢复及后续交错选码。

无迁移、无配置扩张、无新依赖。

## 阻断项核查

**无阻断项。**

### 1. 17:00–17:45 有入口与发前两道保护

- 新增 tick 入口检查在选码和预留之前返回，避免保护窗内无效工作。
- 既有 P2 出口仍在 `mairui_get` 的 `final_check → check_wire → check_shared_state → _history_yield` 中按实时钟复查；因此即使 tick 在 16:59 开始、到发前才跨入 17:00，也不会依赖入口的旧时间实发。
- 作者用例直接覆盖 17:00 拒绝与 17:45 恢复，边界方向正确。

独立跨窗探针将时钟从 **16:59:59** 推到 **17:00:01**，断言虚构传输列表为空；与保护窗整组一起实跑：

```text
7 passed, 39 warnings in 22.76s
```

39 条均为既有 SQLAlchemy `distinct` 弃用警告，无测试失败或跳过。

### 2. 交错不会丢码或绕过去重

`_interleave_markets` 分别保持 SH、SZ 原顺序，用 `zip_longest` 补齐不等长尾项；`_first_gap` 随后仍按原 `_claim_id` 过滤 used，并按原 `_complete_codes` 排除完整码。作者用例实跑首发后依次取得另一市场及后续成员，最后返回空，没有重复或漏码。

### 3. 已结算与错误停止语义未放宽

本提交没有修改 `_spent`、`reserve` 的 attempt/cap/完整性复核、网络未决处理或 HALT 语义；新增入口只在保护窗提前返回。动态用例使用虚构证券和假传输，真实 HTTP/麦蕊调用为 0。

## 复杂度是否必要

净增复杂度总体必要且较小：

- `daily_history_hold` 只暴露精确的日线历史窗，避免复用更宽的 `_history_yield` 把其他让行条件意外引入分钟入口。
- 交错函数约 6 行，较引入额外调度器或分页状态更简单，且保留全部既有幂等约束。
- 日志收口消除两处重复格式；虽非保护窗核心，但与当前大量 `higher_priority_pending` 日志问题直接相关，规模可控。

可更简单之处只有日志状态：若不要求本轮节流，可拆出另单；但不构成当前交付阻断，也不建议为压行数删掉保护窗或跨窗验证。

## 非阻断风险

`_last_minute_denial` 在成功后不 reset，同一 label/type/reason 的下一独立故障时期可能不再记录；`until` 变化又会形成新 key。它只影响日志可观测性，不改变门禁、调度或实发，故不归入本单“保护窗失效、误采或漏采”阻断。后续若需按故障时期告警，可在成功 tick 后 reset 或改用带时间窗的日志节流。

## 复现证据

```bash
git show cli/MINUTE-FILL --stat
git diff 07c44512..cli/MINUTE-FILL
# 固定提交临时归档 + 一次性合成 PostgreSQL：
PYTHONPATH=.:src/backend python -m pytest -c tests/pytest.ini \
  tests/backend/unit/test_personal_minute_close_pg.py \
  tests/backend/unit/test_ai2_minute_fill_window_cross.py -q
# 实得：7 passed；独立探针文件仅存在临时归档，不属于被审分支或本评审提交。
```
