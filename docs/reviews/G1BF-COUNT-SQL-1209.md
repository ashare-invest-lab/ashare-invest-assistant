# G1BF-COUNT-SQL-1209：§5.3 四计数 SQL（只读、只出计数）

- 抬头：2026-12-09 15:42 MST（America/Denver；北京 2026-12-10 06:42 CST）｜执行人：ai.3（%4）｜单据：`pane/G1BF-COUNT-SQL-1209.md`
- 分支：`tmux/G1BF-COUNT-SQL-1209`，从 `origin/main`=`b44ee8c4103cf4a951aae2f3ff1e48f9faab494a` 起（`git fetch origin main` 实测）。
- SQL：`docs/tmux/ops/G1BF-1209/g1bf-fourcount.sql`。说明：`g1bf-precheck.sql`／`g1bf-readback.sql` 实际位于宿主 `/mnt/f/workspace/team/cli-queue/tmp-tb01/g1bf/sql/`（不在 origin/main）；本 SQL 按 CARD 建议的仓库路径落盘，便于 §5.3 直接填该路径。未改 CARD.md。

## 结论

**DONE。** 四计数复算：**12-08＝4、12-09＝2**，与 `g1bf-precheck.sql` P1 的 `n_no_row`（4／2）一致；两日 `n_listed` 均 5581。全部只读，输出仅日期｜类别｜条数。

## 口径与优先级

- 范围：与 P1 完全相同的 `pool`（stock、listed、exchange=右二码、上市日/退市日过滤、listing_status 历史）与「无 `adj_type='none'` 行」判定；只统计缺 none 行的 (日期, 码)。
- 互斥分类（合计＝缺数总数）：
  1. **停牌（无行）**：无任何出站请求，且 `quotes_snapshot` 当日 `is_suspended=true`；
  2. **发了无行**：有出站请求，任一 `status='done' AND http_status=200` 且 `mairui_code <> 'uncertain_network_result'`；
  3. **结果不明**：有出站请求但不满足 2（含 `uncertain_network_result`、非 200、状态非 done）；
  4. **未发**：无任何出站请求且非停牌。
- 多条流水：2 优先于 3；停牌仅用于「无请求」场景，不掩盖已发流水的真实结果。
- 出站关联：`left(dedup_key,10)='transport:'`、第 3 段＝码、第 4 段＝请求起始日；按码＋日期聚合。
- 每段各自 `BEGIN READ ONLY; … ROLLBACK;`；`SET statement_timeout='120s'`；`\pset pager off`；共 S1–S5（停牌、发了无行、结果不明、未发、合计）。

## 复算输出（本机只读执行，仅计数）

命令：`docker exec -i aia-local-postgres-1 sh -c 'psql -tA -U "" -d ""' < docs/tmux/ops/G1BF-1209/g1bf-fourcount.sql`
（`SET`／`BEGIN`／`ROLLBACK` 为 psql 事务标签，数据行如下）

```
2026-12-08|停牌（无行）|0
2026-12-09|停牌（无行）|0
2026-12-08|发了无行|2
2026-12-09|发了无行|1
2026-12-08|结果不明|1
2026-12-09|结果不明|1
2026-12-08|未发|1
2026-12-09|未发|0
2026-12-08|合计|4
2026-12-09|合计|2
```

分布与已知实测一致：12-08＝麦蕊返回空 2（发了无行）＋结果不明 1＋北交所 1（未发）；12-09＝麦蕊返回空 1＋结果不明 1。

## 与 P1 `n_no_row` 对账

按 `g1bf-precheck.sql` P1 原查询只读复跑（仅计数）：

```
P1|2026-12-08|5581|5573|0|4|4|0|4
P1|2026-12-09|5581|5576|0|3|2|0|2
```

列序：`n_listed, n_final_mairui, n_early_mairui, n_suspended_row, n_no_row, n_replaceable_local_only, n_missing_multiday`。两日 `n_no_row`＝4／2，`n_missing_multiday`＝4／2（无 `tdx_local` 可替换行），与四计数合计 4／2 完全对上；`n_listed` 均 5581。

## 未验证与边界

- **停牌**：`quotes_snapshot` 为实时快照；两日对缺数码未取到 `is_suspended=true` 的当日行，停牌计数保持 0（未编造）。若要覆盖历史停牌，需另接真实停牌来源。P1 的 `n_suspended_row`（4／3）是 `daily_bars` 已有行的停牌标记，与缺数码的静态停牌判定不是同一口径。
- 分类明细依赖 `ops.ingest_request_log` 的 `status`／`http_status`／`mairui_code`；本次只输出聚合计数，未输出任何证券代码，也未逐只复核。`uncertain_network_result` 归「结果不明」的假设由总数 4／2 与已知分布交叉验证，但未逐行取样。
- 只读：五段均 `BEGIN READ ONLY`，未写库、未改 CARD.md、未碰共享树/其他 worktree/正在跑的补跑产物。读取发生在补跑进行中，结果以只读快照为准。
- 输出不含 owner、licence、DSN、证券代码、价格、持仓、user_id、licence_id。

## 门禁自检

- SQL 与报告 UTF-8 无 BOM；复算输出仅日期/类别/条数；P1 对账 4／2 实测；未验证项已列；无敏感明文。
