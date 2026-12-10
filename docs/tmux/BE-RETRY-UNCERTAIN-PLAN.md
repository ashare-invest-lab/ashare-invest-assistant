# BE-RETRY-UNCERTAIN-1209：结果不明／200 空按码日有界重试（方案）

- 抬头：2026-12-09 22:36 MST（America/Denver）｜执行人：ai.1（Claude）｜来源：tmux 派单 `BE-RETRY-UNCERTAIN-1209`（BACKLOG 2026-12-09 21:50 MST 补单）。
- 状态：**方案，未写代码。** 待 ai.2 对抗反证（照这样修，缺口会不会真消失、会不会重复扣额度），通过后再实现。
- 基线：`origin/main@9fe4a09e`，行号相对 `src/backend/`。写方案只读了代码；另在本机 8080 库跑过只读计数（`BEGIN READ ONLY`，只出计数，22:22–22:35 MST）。没有写入，没有真调麦蕊。

## 结论

给 `daily-bars-multiday` 加一个显式模式 `--retry-failed-page`：**单股、单日、单笔**，一次命令只管一个码日。它只对已经终态的「网络结果不明」页或「200 空」页登记**一次**新意图；旧页、旧保留、历史行一个字节都不改；重试关系写在新意图自己的账本里。不带这个开关时，排期与保护行为和现在完全一样。

## 1. 为什么现在补不上（代码事实）

| 事实 | 位置 |
|---|---|
| 排期时，凡被「已尝试页」覆盖的码日一律跳过；整个清单都被挡住时报 `daily_bars_prior_reservation` | `app/ingest/daily_bars_multiday.py:276-283, 296-300` |
| 豁免只认已结算的父页（`reserved == settled`）；结果不明的页是 `reserved=1, settled=0`，永远豁免不了 | `app/marketdata/daily_bars_recovery.py:227-231` |
| 例行批里的 200 空只有「后来有同证盘后成交回执」才豁免 | `app/ingest/daily_bars_empty.py:19-67, 70-168` |
| 已尝试的 multiday 页再被取到，只判 `daily_bars_uncertain_attempt_no_retry` 并落 HALT，不会重发 | `app/ingest/daily_bars_consumer.py:497-501` |
| 先例：`--recheck-settled-503` 就是单股单日单笔、只登记一次、发送前再验父页 | `app/ingest/daily_bars_multiday.py:174-196, 538-542`、`app/ingest/daily_bars_503.py:15-80` |

## 2. 现在还缺哪些（本机只读计数，2026-12-09 22:22–22:25 MST）

| 交易日 | 仍缺（multiday 口径） | 结果不明的 multiday 页 | 例行批判为 `empty_response` | 没有任何已尝试页 |
|---|---|---|---|---|
| 12-08 | 4 | 1 | 2 | 1 |
| 12-09 | 2 | 1 | 1 | 0 |

- G1BF 自己的 4998 页全部 done（12-08 收尾 598 页、12-09 收尾 4400 页），没有失败页；上面两页「结果不明」属于更早的 tag。
- 三个 `empty_response` 码日都没有后证（同许可、当日收盘后、取回时间晚于那页完成的行情快照为 0）；这三只股票 12 月各有 5–6 根日线、0 根停牌。
- 12-08「从未请求」的那一个：当天没有任何出箱行点名它，12-08 起也没有它的出站流水。它不是重试问题（见第 5 节）。

## 3. 方案

### 3.1 什么样的页可以重试

两类父页都要同时满足：

- 一次只处理一个码日：清单恰一个代码、`--start == --end`、`--page-days 1`、`--max-calls 1`，否则 `daily_bars_multiday_retry_single_call_only`。
- 父页与本次同一 owner、同一许可，已终态（`finished_at` 非空且不晚于现在），且自己不是重试页（账本里没有 `retry`）——重试不能再被重试。
- 该码日除了这一个父页，没有别的已尝试页覆盖；有就照旧被保护，不登记。

| 类 | 父页形状 | 证明 |
|---|---|---|
| A 网络结果不明 | multiday 回补页：`failed`、父运行 `daily_bars_network`、`response.network_result=uncertain_network_result`、`reserved=1, settled=0`、`plan=[[code, D, D]]` | 复用 `_isolated_failure()`（`daily_bars_multiday.py:356-415`）：恰一条流水、`status=failed`、无 HTTP 码、`mairui_code=uncertain_network_result`、时间落在尝试窗口内、幂等键吻合 |
| B1 200 空·例行批 | 例行批 `done`：`reserved == len(plan) == settled`，`target_results` 恰含 `{code, D, empty_response}` | `confirmed_empty()` 去掉最后一项「后证」的那个检查（`daily_bars_empty.py:127-165`）：恰一条 `status=done, http_status=200`、无业务码的流水 |
| B2 200 空·multiday 页 | multiday 回补页：`failed`、`reserved=settled=1`、`response.classification=data_missing`、`http_status=200`、`plan=[[code, D, D]]` | 仿 `cleared_503_parent()` 新写一个：恰一条 `done / 200 / 无业务码` 的流水。本机现存数据里没有这一形状，列进来是为了把这一类补齐 |

B 类不要求有后证。理由：本模式一次只处理一个码日，每一笔都由编排者逐个批准，批准就是控制点；对真停牌的股票多发一次，代价是 1 次请求、结果仍是空或落成停牌行。有没有后证照常记进审计，并打印在预览里（`retry_evidence=later_close|none`），供批准的人参考。**如果裁定要求「有据才重试」，第 2 节的三个 `empty_response` 码日现在都不合格，缺口不会消失。**

### 3.2 次数与间隔

- **次数：每个父页最多登记一次已发送的重试。** 登记前在父页 id 的咨询锁内先查「这个父页有没有已被尝试或已保留额度的重试意图」，有就拒绝（`daily_bars_multiday_retry_already_registered`）。没发出去就过期的重试意图不算数，因为没扣额度，可以再登记。加上「重试页不能再当父页」，每个码日总共最多多发 1 次。这个次数是本方案自定的，没有上游文档可引。
- **间隔下限：父页完成 60 秒之后。** 不到就拒绝（`daily_bars_multiday_retry_too_early`）。60 秒的出处是本系统现有的等待值：消费者收到响应后等 60 秒再续（`daily_bars_consumer.py:1004`），结果不明之后给许可的暂停也不短于 60 秒。上游一次在途请求多久落定，**未验证**。
- **间隔上限：不设。** 只有一次，何时发由批准的时点决定；意图只在登记当日有效（消费者要求同日，否则 `daily_bars_batch_expired`，`daily_bars_consumer.py:725-727`），盘中与北京 17:00–17:45 照旧延后。要上限请裁定一个值。
- **发送前再验一次。** `check_page()` 在保留额度之前把 3.1 和 3.2 的条件原样再查一遍（同 503 模式，`daily_bars_multiday.py:538-542`）。

### 3.3 为什么不会重复扣额度

1. 旧页不会重发：已尝试的 multiday 页再被取到只判 `daily_bars_uncertain_attempt_no_retry` 并落 HALT（`daily_bars_consumer.py:497-501`）。
2. 默认路径没动：`prior_attempts()` 新增的参数默认不传，另外两个调用方（例行缺口自动补 `daily_bars_gapfill.py:232`、恢复批准 `daily_bars_consumer.py:575`）行为不变，结果不明的页对它们仍然是被保护的。
3. 新意图最多发一次：单页意图、`max_calls=1`，tag 账本按 `reserved` 计数（`allowance()`，`daily_bars_multiday.py:418-446`），同一页重复保留会被 `daily_bars_duplicate_reservation` 挡（`daily_bars_consumer.py:768-770`）。
4. 旧页那一笔继续算数：父页的 `reserved=1` 留在它自己的 tag 账上。豁免只发生在读取时，不写回库里。
5. 最坏情况：结果不明那一笔其实已被上游计费，再加这一笔，同一码日最多 2 笔，审计里写明。这是本方案接受的代价。
6. 103、429、503 不在此列：`daily_bars_ip_limited`（429／103）明确不合格；503 走已有的 `--recheck-settled-503`。
7. 并发：同一父页的两个重试申请（不同 tag、同时提交）在父页 id 的咨询锁内「先查后插」，只有一个能成功。

### 3.4 审计记录

- 新意图的 `pipeline_runs.stats` 多一块 `retry`：`{parent: <父页出箱 id>, class: uncertain_network_result|settled_empty, parent_kind: multiday_page|routine_batch, evidence: later_close|none, registered_at: <时间>}`。只写在新行上。
- CLI 预览与登记都打印 `retry_class=… retry_evidence=…`。
- 回读 SQL 见文末：按类列出「父页 → 重试页」的终态和账本，只出计数。

### 3.5 改动点

| 文件 | 改动 |
|---|---|
| `app/ingest/daily_bars_multiday.py` | `MultidayBatch.retry_failed_page` 及校验；`_scope` 加前缀 `retry-`；`retry_parent()`（3.1 的两类证明）；`schedule()` 取父页锁、查次数、传豁免、登记时带审计；`protected()` 透传；`check_page()` 认前缀、发送前重验并返回父页 id（`guard_previous()` 据此放过父页，`:546-566`） |
| `app/marketdata/daily_bars_recovery.py` | `prior_attempts()` 加关键字参数 `exempt_uncertain`（默认 `None`）：被点名的那一页若是单日且 `reserved=1, settled=0`，不计入排除 |
| `app/ingest/daily_bars_empty.py` | 把 `confirmed_empty()` 拆成「父页证明」和「后证」两步，原调用方的行为不变 |
| `app/marketdata/daily_bars_outbox.py` | scope 正则加 `retry-` 前缀（`:205-211`）；`enqueue` 加 `retry=`，只允许 `retry-` 前缀、单码、单日 |
| `app/cli/daily_bars_multiday.py` | `--retry-failed-page`（与另两个模式互斥）；输出加 `retry_class`、`retry_evidence` |
| `tests/backend/unit/test_daily_bars_multiday.py`、`test_daily_bars_settled_empty_pg.py` | 第 4 节 |

### 3.6 不合格时怎么表现

一律抛 `DailyBarsPlanError`，CLI 只打一行标识、退出 1：`daily_bars_multiday_retry_too_early`、`…_already_registered`、`…_is_retry`、`…_parent_unverified`（证明不过或根本没有这样的父页）、`…_other_attempt_covers`、`…_single_call_only`。**不**返回「0 页」的正常输出，否则执行驱动（`g1bf-driver.sh` 的 `decide_preview`）会把 0 页读成 NOOP。

## 4. 验收（可执行断言；只用虚构码 `999991`–`999995`，假出口，不真调）

- **A 结果不明 → 重试成功。** 造一页结果不明（同 `test_exact_network_unknown_leaves_other_pages_consumable`），记下父页整行。然后：
  1. 默认模式再排同一码日：0 页，报 `daily_bars_prior_reservation`（保护没变）。
  2. 不到 60 秒：`…_retry_too_early`，0 登记。
  3. 60 秒后预览 `missing=1 estimated_pages=1 retry_class=uncertain_network_result`；apply 登记 1 条，`stats.retry.parent` 等于父页 id。
  4. 消费者发送：恰 1 条新流水，旧流水仍是原来那 1 条；日线落库；该码日不再缺。
  5. 父页整行与重试前逐字节相同。
  6. 再申请一次、换 tag 再申请、隔日再申请：都是 `…_retry_already_registered`，0 登记。
  7. 重试页自己也结果不明：以它为父页 → `…_retry_is_retry`。
- **B 200 空 → 重试。** 例行批父页同 A 的 2–6；没有后证也能登记，审计里 `evidence=none`。multiday 空页父页同此。
- **C 证明被破坏。** 两条流水、`transport_evidence_write_failed`、许可不同、父页未终态、同一天另有已尝试页：对应 `…_parent_unverified` 或 `…_other_attempt_covers`，0 登记。
- **D 登记后、发送前父页被改。** 消费者判 `daily_bars_unverified_attempt`，0 条流水（同 `test_recheck_after_enqueue_before_wire`）。
- **E 其余不变。** `test_exact_network_unknown_leaves_other_pages_consumable`、`test_short_page_never_refunds_or_replays_missing_day`、`test_daily_bars_settled_empty_pg.py` 原样通过；`prior_attempts()` 不传新参数时，结果不明页仍然被排除。
- **F 429、103、503 的页**：不合格。
- **G** 回读 SQL 在测试库上对 A、B 的夹具各跑一遍，计数与上面的断言一致。

## 5. 照这样修完仍然不会消失的缺口

- 12-08「从未请求」的那个码日：不带开关排一次就行，不需要重试；但要先弄清它为什么不在 G1BF 的名单里（是不是单列的那一只，未核实）。
- 重试后上游仍返回空：缺口保留，四计数里从「发了无行」变成「发了无行（已重试一次）」，不再自动重试，交编排者。
- 重试后仍然结果不明：同上，按「结果不明一律走人工」处理。

## 6. 未验证

1. 上游一次在途请求多久落定，60 秒够不够。
2. 结果不明的那一笔上游是否已经计费。
3. 200 空重试的成功率，只有真调之后才知道。
4. multiday 200 空页（B2）的确切错误码：本机现存数据里没有这一形状，实现时用测试钉住。
5. 12-08「从未请求」那一个的来历。

## 7. 边界

- 不清已有保留、不改历史行：只插入新的出箱行和新的 `pipeline_runs` 行，状态更新只发生在新行上。不动 `.worktrees/main-live`，不连主库写（本方案只读过本机 8080 库的计数），不删数据，不清 HALT／STOP，不重启服务，不真调麦蕊。
- 不读密钥／私有样本／股东代码；本文、测试与报告不含真实证券代码、价格、持仓、金额、口令、令牌、user_id、licence_id。
- 不参与 PR #920 的评审。实现后推 `ds/` 分支、开 draft PR、不自合。

## 附：回读 SQL（只读，只出计数）

```sql
BEGIN READ ONLY;
SELECT r.stats->'retry'->>'class' AS retry_class, o.status, coalesce(o.error_code, '-') AS err,
       sum(CASE WHEN jsonb_typeof(r.stats->'reserved') = 'number' THEN (r.stats->>'reserved')::int ELSE 0 END) AS sum_reserved,
       sum(CASE WHEN jsonb_typeof(r.stats->'settled') = 'number' THEN (r.stats->>'settled')::int ELSE 0 END) AS sum_settled,
       sum(CASE WHEN jsonb_typeof(r.stats->'missing') = 'number' THEN (r.stats->>'missing')::int ELSE 0 END) AS sum_missing,
       count(*) AS n_pages
FROM app.daily_bars_outbox o
JOIN app.pipeline_runs r ON r.id = o.pipeline_run_id
WHERE jsonb_typeof(r.stats->'retry') = 'object'
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
ROLLBACK;
```
