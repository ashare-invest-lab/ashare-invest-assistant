# 麦蕊每日名单批次契约（§ADMIN-t777③，架构师 2026-12-01）

- 状态：契约定稿，待后端实现（G-DATA-AUTO-GAPFILL 节点 N10）。本文只定规则，不改代码。
- 依据：总管理员裁定 §ADMIN-t777③（tasks/G-DATA-AUTO-GAPFILL.md，2026-12-01 19:36 北京）；实际只允许 1–2 次 HTTP 时不拉任何来源（0 次 HTTP），保留旧版（编排者 2026-12-01 19:44 北京，tasks/G-DATA-AUTO-GAPFILL.md「19:44 编排者裁定」）。
- 取代：`docs/plan.md` T-A22 裁定与 `docs/contracts/daily-bars-source.md` 里「`daily_delivery.DAILY_HTTP_LIMIT=1`、`live_budget_issue()` 原样保留」的说法，仅限名单这一项（见 §6）。日线链路与本文无关，也不借用本文的额度。
- 引用写法：一律写「文件:函数」或「测试文件:测试名」，不写行号。参数没有出处的标「未验证」。

## 1. 范围

只管 18:00 麦蕊名单快照链（F14/F15 的来源，T-A22）：
`app/master/daily_delivery.py:request` → `app/master/daily_delivery.py:publish_pending` → `app/ingest/daily_lists.py:tick` / `app/ingest/daily_lists.py:process` → `app/master/daily_delivery.py:apply_batch` → `app/master/mairui_snapshot.py:apply_delivery`。

不在范围：
- 交易所官方同步 `app/master/sync.py:apply_run` / `merge_lists` / `merge_delists`（另一来源，规则不变）。
- 旧按证书对账 `app/master/vendor.py:request_batches`（plan §4.6.5A / T-B61，现未接真实采集）。将来接线时，它对三份名单的拉取必须计入本文的每日上限，不得另开额度。
- 已许可股票的日线查漏（G-DATA-AUTO-GAPFILL N1–N4），与本项分开推进。

## 2. 规则

1. **每个交易日最多一个完整名单批次。** 同一北京交易日只建一个批次。沿用 `app/master/daily_delivery.py:request` 现有做法：在 advisory lock 下按 `master_runs.stats.task + trade_date` 查到已有批次就复用其 batch_id，`attempt=1`，截止当日 23:59:59 北京时间。同日不再建第二个批次，也不按失败重试另开批次。
2. **最多 3 次实际 HTTP，每个来源最多 1 次。** 来源固定为 `hslt_list`（`/hslt/list/`）、`bj_list`（`/bj/list/all/`）、`kc_list`（`/kc/list/all/`），见 `app/master/daily_delivery.py:LISTS`、`app/ingest/daily_lists.py:PATHS`。同一批次内同一来源已有尝试记录（`stats.attempted`）就不再发；结果不明的尝试不重发，先对账（沿用 `app/ingest/daily_lists.py:process` 现有的「发前记 attempted」做法）。
3. **每次都计入共享证书的实际额度。** 三次请求都走共享出口 `app/ingest/egress.py:single_egress` → `app/ingest/egress.py:mairui_get`，从同一张证书的令牌桶扣额（`app/ingest/core.py:IngestCore.next_call`）；不得另设旁路或私有额度。响应分类与处置按 §ADMIN-t692（103/429/频率型 503 共享定时暂停，403 只限该接口，102 停用证书，101 按现有额度规则，普通 5xx/超时走共享熔断，不写例行永久 HALT）；对齐依赖 #590（G-DATA-1201-SE1）。
4. **实际限制更低时以更低为准。** 开批前先算本批可发次数 `cap = min(3, 证书档位允许, 上游当日允许, 剩余余额)`。任一项未知时按「已有、可证且生效的保守配置」取值，未知权益单列（§ADMIN-t777①）。
   - `cap ≥ 3`：按顺序发，每个来源 1 次。
   - `cap < 3`：本日拿不到完整批次。默认不发（0 次），批次记 `daily_list_budget_below_complete` 和 cap 值，保留上次的完整版本。已裁定：实际只允许 1–2 次 HTTP 时不拉任何来源（0 次 HTTP），保留旧版；依据编排者 2026-12-01 19:44 北京裁定（tasks/G-DATA-AUTO-GAPFILL.md「19:44 编排者裁定」）。
   - `DAILY_HTTP_LIMIT` 及 `live_budget_issue` 的名单链路调整由名单模块实现（N10），不属本文档 PR #603 要改的代码；实现要求见 §4 第 1 项。
5. **三份没齐就保留上次的完整版本。** 判齐：三份都返回成功且是合法列表（沿用 `app/master/daily_delivery.py:apply_batch` 的 `daily_dataset_incomplete` 判定，以及 `app/master/mairui_snapshot.py:apply_delivery` 的取数时点、三份标识和拒收阈值校验）。不齐时：
   - 不更新 `market.securities` 的 `listing_status` / `risk_flag`，不开新历史区间，**不写 `delisted`，不写 `missing_from_list`，不做任何批量退市**（现状已如此，由 `selfchecks/test_tb85b_mairui_snapshot.py:test_missing_membership_does_not_delist_and_delisted_never_revived` 锁住，保持不变）。
   - 批次与父运行记录写明：本交易日、缺了哪些来源（`missing_sources`，取 `LISTS` 中未成功的项）、所沿用的完整版本的交易日。
   - 读取方不得把旧版本当成当日最新：`app/master/mairui_snapshot.py:latest_visible_flags`、`app/master/mairui_snapshot.py:read_flags` 及其调用方（`app/strategy/horizon/inputs.py:collect`）返回的版本日期必须是实际完整版本的交易日；缺的日子按现有口径记为未知（null + gap），不得用旧版本冒充。
6. **单项参数来源。**
   | 参数 | 取值 | 出处 |
   | --- | --- | --- |
   | 每日批次数 | ≤1 | §ADMIN-t777③；`daily_delivery.py:request` |
   | 每日 HTTP 上限 | ≤3，且 ≤ cap | §ADMIN-t777③ |
   | 每来源每日次数 | ≤1 | §ADMIN-t777③ |
   | 来源之间的间隔 | 60 秒 | `app/ingest/daily_lists.py:process`（代码注释「At most one request/minute」）；麦蕊是否要求此间隔**未验证** |
   | 开批时刻 | 北京 18:00 后、交易日 | `daily_delivery.py:request`；`mairui_snapshot.py:apply_delivery` |
   | 各来源单独的频率、日额度 | — | **未验证**（运维 N0 补） |
   | 每次名单请求在麦蕊端扣几次额度 | 按 1 次计 | **未验证** |
   | `bj_list` 上游更新时刻 | — | **未验证** |
   | 证书档位每分钟上限 | `config/ingest.yaml` 的 `licences.tier_per_minute` 默认值 | 配置默认值，实际档位**未验证** |

## 3. 与其他链路的关系

- `app/marketdata/daily_bars.py:daily_universe`（本人持仓 ∪ 自选）不读名单批次，不受本文影响。
- `app/marketdata/daily_bars.py:listed_sh_sz_codes`、`app/ingest/daily_bars.py:listed_sh_sz_history_codes` 与 #546 的 `app/ingest/daily_bars_consumer.py:enqueue_listed_gaps` 读主数据派生的上市状态；名单不齐时状态不变，所以这些读取口径保持原样。

## 4. 受影响入口与逐入口验收

所有验收用隔离真实 PG（fixture 读 `AIA_TEST_DATABASE_URL`，JUnit 0 skip），传输一律用假 transport 计数，**真外呼 0 次**；不起临时库，不碰共享测试库端口。

| # | 入口 | 改什么 | 验收用例（新增或修改） |
| --- | --- | --- | --- |
| 1 | N10 名单模块实现：`app/master/daily_delivery.py:DAILY_HTTP_LIMIT` / `live_budget_issue`（不属本文档 PR #603 的代码修改） | 从「3 > 1 永久拦截」改为按 cap 判断；cap < 3 时返回 `daily_list_budget_below_complete` | N10 改 `selfchecks/test_tb90_http_budget.py:test_dispatch_one_is_not_http_one`、`selfchecks/test_tb130_http_budget.py:test_daily_http_limit_unchanged`、`tests/backend/unit/test_daily_bars_http_budget_t_t73.py:test_daily_http_limit_unchanged` 中对 `DAILY_HTTP_LIMIT=1` 的断言；新增：cap=3 放行，cap=1、cap=2 → 0 次 HTTP、记原因与 cap |
| 2 | `app/master/daily_delivery.py:request` | 不变（每日一批、复用 batch_id） | 新增：两个独立进程同时在 18:00 后调用 → 只有一个批次、一个 master_run |
| 3 | `app/master/daily_delivery.py:publish_pending` | 拦截条件随第 1 项改 | 重投同一批次不产生新 HTTP |
| 4 | `app/ingest/daily_lists.py:tick` / `process` | 每来源 ≤1 次；发前记 attempted；cap 内顺序发 | 新增：三份都成功 → 恰 3 次；第 2 份返回 103 → 共 2 次、第 3 份不发、批次 failed；重启后已尝试来源不重发（总 HTTP 仍 ≤3）；同日第二次触发 → 0 次。沿用 `selfchecks/test_tb90_daily_pipeline.py:test_failures_keep_old_history_and_never_repeat_uncertain_calls` |
| 5 | `app/ingest/egress.py:mairui_get`（只用，不改） | — | 新增：三次请求都从同一证书令牌桶扣额（对照 `selfchecks/test_tb116_egress_fail_closed.py:test_tb116_happy_and_fc8_token_bucket_and_fc10_network`） |
| 6 | `app/master/daily_delivery.py:apply_batch` | 不齐时记 `missing_sources` 与沿用版本日 | 新增：缺 `kc_list` → 主表不变、`missing_sources=["kc_list"]`、沿用版本日 = 上一个完整交易日 |
| 7 | `app/master/mairui_snapshot.py:apply_delivery` | 不变（不齐即拒收） | 沿用 `selfchecks/test_tb85b_mairui_snapshot.py:test_failed_day_null_alert_old_interval_survives`、`test_missing_membership_does_not_delist_and_delisted_never_revived`、`test_diff_idempotence_immutable_snapshot_and_no_backfill` |
| 8 | `app/master/mairui_snapshot.py:latest_visible_flags` / `read_flags` | 返回实际版本日期 | 新增：d 日不齐 → d+1 读到的版本日期是 d−1（上一个完整日），d 日标未知，不冒充最新 |
| 9 | `app/master/vendor.py:request_batches`（未接线） | 本次不改；接线时计入同一每日上限 | 新增静态断言：该入口当前 0 次 HTTP |

## 5. 回退

本项单独成一个 PR，可单独回退；回退后回到「`DAILY_HTTP_LIMIT=1` 永久拦截、0 次 HTTP」的现状。

## 6. 对旧文的修订

- `docs/plan.md` T-A22 裁定：加注「每日名单批次与 HTTP 上限见本文」。
- `docs/contracts/daily-bars-source.md`：其中「`DAILY_HTTP_LIMIT=1` 与 `live_budget_issue()` 原样保留」的说法只对日线各单成立；名单链路改按本文执行。各 `test_daily_http_limit_unchanged` 里对 `DAILY_HTTP_LIMIT` 的期望，在 N10 名单模块实现的同一提交里按本文 §4 第 1 项更新，对日线常量的其余断言不动；此实现不属本文档 PR #603 的代码修改。
