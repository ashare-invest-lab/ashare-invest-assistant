# DIR-REVIEW-TB-23｜独立交叉复审

- 复审人：ai.3（非作者）；被审：`cli/tb-23` @ `f51a0fb453e1244b554d3451d53a1d2f58524b2d`；基点 `origin/main` `07c44512`。
- 时间：2026-12-08 03:24–03:32 MST；全程只读被审分支（`git show`/`git diff`），未 checkout/改被审分支，未登录、未调麦蕊、未写库、未补采、未清 HALT、未改运行树。
- 复审对象只含 `docs/reviews/TB-23-POSTBEAT.md`：**新增 45 行、删除 0**，无代码、配置、迁移或密钥变更。

## 结论

**有阻断项需作者修（单处状态口径）。** TB-23 的核心结论成立：正式日线/指数“当日为空”是 TB-22 查早；行业/概念板块资金流当日为 0 是真缺；6 只自选中 2 只日线是完成批次后的真缺，不是尚未轮到。**但报告把该批次写成 `status=done`，与对应 `pipeline_runs` 的 `status=partial` 不一致；必须标明这是 outbox 行状态还是改正。**

## 1. 核心结论的独立复核

### 1.1 两个自选缺项：真缺，不是查早（成立）
使用 active licence owner、当前北京时间日线和正式函数只读复核：

```text
current_history_codes count = 6
ready_for_window: ready=4, not_ready=2
对应 daily_bars fetch run: c253d55d-cf0e-410c-a20d-66377b8315ee
run status = partial, issues = 2 × daily_bars_missing
reserved=6, settled=6, inserted=4, unchanged=0, conflicts=0
target_results: 2 × missing_reason=empty_response
```

- 6 页均已尝试并结算；2 个缺项在当前 active licence 当日无日线、`ready=false`，并且批次已显式标 `daily_bars_missing`。报告“不是尚未轮到或验收过早”的结论有账务和目标结果支撑。
- 我没有读取上游返回正文，也没有把 empty_response 擅自解释成停牌；底层原因仍需另外诊断。
- 本次复核为报告固定快照之后约 20 分钟，日线总数已从快照的 66 行增长到 206 行；这反而支持“查早”判断，但不改变 2 个缺项仍不可读。

### 1.2 板块资金流：真缺（成立）
```text
market.sector_fund_flows:
  industry max(trade_date)=2026-12-04, 12-08 rows=0, total=496
  concept  max(trade_date)=2026-12-04, 12-08 rows=0, total=562
```
- 与报告数字一致；当前仍无 12-08 当日行业/概念行，真缺成立。未读取上游或补采。

### 1.3 日线/指数“查早”（成立）
- 独立只读当前值：`daily_bars` 的 12-08 日线已从报告快照的 66 行增长到 **206 行**；`index_daily_bar_versions` 当前 `trade_date=2026-12-08` 为 **1 行**、全表 2 行。
- 数据在报告时点后继续写入，支持“TB-22 的零行是时序性查早”，不支持据此要求后端修复日线/指数。报告也明确保留“完整覆盖未证明”，口径正确。

## 2. 阻断项（作者需修）

- 报告写：
  > 对应日线批次创建于北京 17:15:14，完成于 17:15:28，`status=done`、`error_code=null`。
- 只读实读对应 `app.pipeline_runs`（`c253d55d-…`）为 **`status=partial`**，`issues` 包含 2 条 `daily_bars_missing`；`reserved=6 / settled=6 / inserted=4`。`app.daily_bars_outbox` 的该行确为 `status=done`、`error_code=null`。
- 问题不是结论方向，而是证据口径：若写的是 outbox 行，必须明确“outbox row done（pipeline partial）”；若写的是整个 fetch 批次，`done` 是错的，应改为 `partial`。否则读者会把“2 只真缺”与“批次 done”同时接受，形成自相矛盾。
- 请作者只改这一处口径并重新推头；无需改代码或其他数字。

## 3. 变更、删除与复杂度

- 新增：`docs/reviews/TB-23-POSTBEAT.md`，45 行；删除：0；无其他路径。
- 纯文档、无代码/迁移/配置/密钥；复杂度低且必要（记录供数时序判断和两个真缺的账务证据）。没有可删的重复实现。
- 报告对本人自选代码、用户/许可标识作了匿名化；未发现真实自选代码、持仓或价格泄漏。

## 4. 可复现证据

```text
git -C <repo> show --stat f51a0fb4
# docs/reviews/TB-23-POSTBEAT.md | 45 ++++++++++

READ ONLY:
- current_history_codes=6; ready_for_window ready=4 not_ready=2
- pipeline run c253d55d-…: partial; 2×daily_bars_missing; reserved=6/settled=6/inserted=4
- outbox row: done/error_code=null
- sector_fund_flows: industry 12-04=496, 12-08=0; concept 12-04=562, 12-08=0
- daily_bars 12-08=206 (report snapshot was 66; later growth)
- index_daily_bar_versions 12-08=1, total=2
```
以上查询只使用 READ ONLY 事务和聚合；没有输出证券代码、用户标识、持仓或价格。

## 5. 一行结论

**有阻断项需作者修：TB-23 的核心判断可交付，但须把 `status=done` 明确为 outbox 行并补注 pipeline `partial`，或改正为 `partial`。**
