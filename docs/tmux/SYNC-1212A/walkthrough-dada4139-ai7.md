# SYNC-1212A（`main@dada4139`）非作者 `boliu` 登录态只读走查报告｜ai.7

- **时间与身份**：2026-12-12 03:29–03:31 MST（丹佛）｜走查席位：`ai.7`（`#969/#971/#968` 作者 `ai.1`、`#973` 与同步执行人 `ai.0`，本席为非作者独立走查）｜**结论：PASS（全部上线项与默认关门验证通过，0 外呼增量）**。
- **树同源、容器、公共路由与 `#973` 默认关门**：
  1. `.worktrees/main-live` `HEAD=f1f5891d47c498c0834f4b1a9102a575dce84ee4` 工作树干净，`HEAD^{tree}` 与 `dada4139751facf1ab1e5dc98c43ee248ca00542^{tree}` 逐位同为 `a3ab50480952cbd8e64fc39c2a0e4d9ac27df4d7`（`TREE_MATCH=True`）。
  2. `aia-local-{api,beat,ingest,nginx,postgres,redis,signal-rt,worker}-1` **`8/8 healthy`**；`/healthz`、`/api/v1/health`、`/api/v1/health/ready`、`/`、`/today`、`/suggestions`、`/market`、`/market/overview`、`/daily-reports/2026-12-11` **`9/9 HTTP 200`**。
  3. `aia-local-ingest-1` 容器内 `get_settings().vendor_adjustment_enabled == False`（`#973` GAP1-1d 默认关闭 fail-closed 实证生效）。
- **受控子进程 `walk-prep-ai7.md` v3 `boliu` 登录态只读实跑（内存 CookieJar、凭据读后即 `del`，全文 0 口令/cookie/金额/股数/真码/UUID）**：
  - `WEEKLY_QFQ_969`：`pos_nonempty=True`，`{'w': (200, 0, 1), 'd': (200, 0, 1)}`（周 K 与日 K `qfq` 均 `HTTP 200`；`11-13` 早到日线待在途 N11 上线）。
  - `G8_971_AND_968`：`[200, 200]`、`idx_total=6`、`idx_d_nonempty=6`（六大指数 `freq=d&adjust=none` 6/6 非空）、`hs300_items=61`（`hs300_ge45=True`）、`fe_d_none=True`（在线构建资源实证含指数首屏 `initial:d, adjust:none`）、`stale_pit_removed=True`（在线构建资源已移除残留 `'财报估值PIT'` 文案）。
  - `P0_G13_970`（`#970` 上线前基线如实记录，不计阻断）：`[200, 200, 200]`、`present=False`、`equal=False`、`cash_as_of_eq=False`、`cash_as_of_1209=False`（候在途 `#970@36518df9` 合入同步后复验）。
  - `EGRESS_READ_ONLY`：`ops.ingest_request_log` 走查前 `31235` → 走查后 `31235`，**`delta=0`**（走查全程零外呼）。
