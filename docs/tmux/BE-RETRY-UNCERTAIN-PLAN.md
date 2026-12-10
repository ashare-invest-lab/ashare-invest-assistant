# BE-RETRY-UNCERTAIN-1209：结果不明／200 空按码日有界重试（方案）

- 抬头：2026-12-10 05:52 MST（America/Denver）｜执行人：ai.1（Claude）｜来源：tmux 派单 `BE-RETRY-UNCERTAIN-1209`。这是第 3 版：第 2 版按派单 `BE-RETRY-UNCERTAIN-PLAN-REV-1210` 和 ai.3 的反证（阻断项 B1–B4）修订，第 3 版按派单 `BE-RETRY-UNCERTAIN-PLAN-REV2-1210` 和组长的复审（阻断项 B5）修订。
- 状态：第 3 版于 2026-12-10 02:05 MST 裁定 PASS，**代码已按第 3 版实现**（同一分支，PR #921，draft），实现评审 PASS。2026-12-10 05:30 MST 裁定把登记位改为「父页 id＋代码」（派单 `BE-RETRY-UNCERTAIN-IMPL-FIX-1210`），第 3.2／3.3／3.4／3.6／3.7 节与第 4 节已按裁定同步改写；其余各节是评审通过的文字，没有改。实现与方案不一致或方案没写到的几处记在第 9 节。
- 基线：`origin/main@9fe4a09e`，行号相对 `src/backend/`。写方案只读了代码；另在本机库跑过只读计数和逐笔核对（`BEGIN READ ONLY`，只出布尔值、计数和时间）。没有写入，没有真调麦蕊。

## 结论

**存在文件 HALT／STOP 时，消费者 `reserve()` 会挡住重试，本模式不可用**（`app/ingest/daily_bars_consumer.py:504-507`、`:728-729`）。下面 5 个候选不是随时可发。

给 `daily-bars-multiday` 加一个显式模式 `--retry-failed-page`：**单股、单日、单笔**，一次命令只管一个码日。它只对已经终态的「网络结果不明」页或「200 空」页登记**一次发出过的重试**；旧页、旧保留、历史行一个字节都不改；登记关系和审计写在新表和新意图自己的账本里。不带这个开关时，排期与保护行为和现在完全一样。

第 2 版相对第 1 版改了五处：登记守卫改为「父页登记表＋唯一登记位」，是唯一的权威守卫（阻断项 B1）；A 类父页证明的 binding 和批次由父页行自身重建，已结算的例行批父页走现有的 `exempt_settled`（阻断项 B2）；定下重试意图的身份和再登记规则（阻断项 B3）；「5 个可重试」改为「最多 5 个候选」并附逐笔核对（阻断项 B4）；补上授权出处、驱动路径和 HALT 声明。

第 3 版改了三处：重试必须用自己的 tag，不得与父页的 tag 相同（阻断项 B5，选的是「禁止同 tag」，不改 `allowance()`）；3.5 写明 `allowance()` 在重试分支里的位置和 binding；两处注记——B1 类父页证明保留哪些流水检查，权威查询没有索引时怎么处理。

## 1. 为什么现在补不上（代码事实）

| 事实 | 位置 |
|---|---|
| 排期时，凡被「已尝试页」覆盖的码日一律跳过；整个清单都被挡住时报 `daily_bars_prior_reservation` | `app/ingest/daily_bars_multiday.py:276-283, 296-300` |
| 豁免只认已结算的父页（`reserved == settled`）；结果不明的页是 `reserved=1, settled=0`，永远豁免不了 | `app/marketdata/daily_bars_recovery.py:227-231` |
| 例行批里的 200 空只有「后来有同证盘后成交回执」才豁免 | `app/ingest/daily_bars_empty.py:19-67, 70-168` |
| 已尝试的 multiday 页再被取到，只判 `daily_bars_uncertain_attempt_no_retry` 并落 HALT，不会重发 | `app/ingest/daily_bars_consumer.py:497-501` |
| 新登记的 multiday 行不写 `reserved`，要到消费者 `reserve()` 才出现 | `app/marketdata/daily_bars_outbox.py:340-349` |
| 出箱幂等键含登记日 `d=` 和 `call_cap=<tag>`；键已存在时 `enqueue` 直接返回 0 | `app/marketdata/daily_bars_outbox.py:255-260, 295-318` |
| `allowance()` 按 tag 扫描：同一 tag 下每一行的额度上限与作用域必须和本次一致，否则 `daily_bars_budget_mismatch`；已保留且没干净完成的行，要过 `settled_gap()` 或 `_isolated_failure()`（用的是传进来的那份 binding），否则 `daily_bars_multiday_tag_stopped`。它只按 tag 记账，不跨意图 | `app/ingest/daily_bars_multiday.py:418-446`；调用处 `:522-524`（`check_page`）、`:265`（`schedule`） |
| 重复保留检查只看同一意图里的页位置 | `app/ingest/daily_bars_consumer.py:768-770` |
| `_isolated_failure()` 校验 `(user_id, source_licence_id, receipt_id, receipt_digest) == binding`，并用父页原来的 tag 和 max_calls 算 `_page_key()` | `app/ingest/daily_bars_multiday.py:373-374, 304-310, 413` |
| 先例：`--recheck-settled-503` 是单股单日单笔、只登记一次、发送前再验父页 | `app/ingest/daily_bars_multiday.py:174-196, 538-542`；`app/ingest/daily_bars_503.py:25-79` |

## 2. 候选（最多 5 个）与逐笔核对

12-08 仍缺 4 个码日，12-09 仍缺 2 个（multiday 口径）。按类别：

| 类别 | 数量 | 说明 |
|---|---|---|
| A　结果不明的 multiday 页 | 2 | 12-08 一个，12-09 一个，属于更早的 tag |
| B1　例行批判为 200 空 | 3 | 12-08 两个，12-09 一个；都没有后证 |
| B2　写成 200 空的 multiday 页 | 0 | 当前库里没有这个形状 |
| 从未请求 | 1 | 12-08 的一个，没有任何出箱行点名它；不属于重试，另单处理 |

逐笔核对（2026-12-10 01:11 MST，只读 SQL，只出布尔值和计数）：

| 编号 | 类别 | 交易日 | 父页形状 | 该页的出站流水：条数／合格条数 | 另有已尝试页覆盖同一天 | 现在仍缺 | 许可与最近一条成功页相同 | 父页完成（北京时间） |
|---|---|---|---|---|---|---|---|---|
| A-1 | A | 12-08 | 通过 | 1／1 | 0 | 是 | 是 | 12-08 18:10:48 |
| A-2 | A | 12-09 | 通过 | 1／1 | 0 | 是 | 是 | 12-09 18:33:49 |
| B1-1 | B1 | 12-08 | 通过 | 1／1 | 0 | 是 | 是 | 12-08 17:15:28 |
| B1-2 | B1 | 12-08 | 通过 | 1／1 | 0 | 是 | 是 | 12-08 17:15:28 |
| B1-3 | B1 | 12-09 | 通过 | 1／1 | 0 | 是 | 是 | 12-09 17:15:30 |

这张表只核对了能用 SQL 表达的条件。下面这些没有核对，**逐笔以实现后的 `retry_parent()` 为准**：流水行 id 与幂等键的派生关系、`_page_key()` 是否吻合、例行批父页的 `routine()` 判定、响应识别时刻是否落在尝试窗口内、60 秒间隔、当时有没有 HALT／STOP、当前回执是否有效。所以这 5 个是**候选上界**，不是「已验证可重试」。

## 3. 方案

### 3.1 父页证明 `retry_parent()`

三类父页都要同时满足：

- 一次只处理一个码日：清单恰一个代码、`--start == --end`、`--page-days 1`、`--max-calls 1`，否则 `daily_bars_multiday_retry_single_call_only`。
- 父页与本次同一 owner、同一许可。同一许可只比 `source_licence_id` 与本次的 `grant.licence_id`，**回执可以不同**。父页已终态（`finished_at` 非空且不晚于现在），且自己不是重试页（账本里没有 `retry`）。
- 该码日除了这一个父页，没有别的已尝试页覆盖。判定方式同 `prior_attempts()`：按计划页覆盖，或同一交易日的无账本旧清单；有就照旧被保护，报 `daily_bars_multiday_retry_other_attempt_covers`。

| 类 | 父页形状 | 证明 |
|---|---|---|
| A　网络结果不明 | multiday 回补页：`failed`、父运行 `daily_bars_network`、`response.network_result=uncertain_network_result`、`reserved=1, settled=0`、`plan=[[code, D, D]]` | `_isolated_failure()`（`daily_bars_multiday.py:356-415`）。**binding 和批次由父页行自身重建**：binding 取父页行的 `(user_id, source_licence_id, receipt_id, receipt_digest)`，批次取父页行 `stats.call_cap` 的 tag 与 max_calls 构成的 `MultidayBatch`（`_page_key()` 用它，`:304-310`、`:413`）。不用本次重试 grant 的 binding。配合 3.2 的 tag 规则（重试的 tag 不得与父页的相同），父页行不会进入重试自己的 `allowance()` 扫描，所以 A-1、A-2 这两个更早 tag 的父页不会因为回执与现在的不同被误拒；两边 tag 若相同，见 3.2 |
| B1　200 空，例行批 | 例行批 `done`：`reserved == len(plan) == settled`，`target_results` 恰含 `{code, D, empty_response}` | `confirmed_empty()` 去掉最后一项「后证」的那个检查（`daily_bars_empty.py:82-164`）。**其余检查都保留**：恰一条流水，并且许可相同、`status=done`、`http_status=200`、`requester=ingest`、`priority=P1`、`symbols_count=1`、无业务码、流水 id 等于其幂等键的 uuid5、时间落在该批的尝试与完成之间（`:139-164`） |
| B2　200 空，multiday 页 | multiday 回补页：`failed`、`reserved=settled=1`、`response.classification=data_missing`、`http_status=200`、`plan=[[code, D, D]]` | 仿 `cleared_503_parent()` 新写一个：恰一条 `done / 200 / 无业务码` 的流水，其余字段检查同 A 类（请求人 `ingest`、优先级 P2、`symbols_count=1`、id 的 uuid5 派生、时间窗）。当前库里没有这个形状，列进来是为了把这一类补齐 |

**豁免走哪条路**（阻断项 B2）：A 类父页是 `reserved=1, settled=0`，由新增的 `exempt_uncertain` 豁免；B1 类父页已结算，由现有的 `exempt_settled` 豁免（`daily_bars_recovery.py:227-231`）。排期（`schedule()`）和发送前（`check_page()`）都**先取父页，再调 `protected()`，并把对应的豁免表传进去**。`check_page()` 现在是先 `protected()`（`:525-537`）后 503 分支（`:538-542`）；重试分支要排在 `protected()` 之前，否则 B1-1 到 B1-3 会先在 `daily_bars_unverified_attempt` 被误拒。

B 类不要求后证。理由：本模式一次只处理一个码日，每一笔都要单独批准（见 3.10），批准就是控制点；对真停牌的股票多发一次，代价是 1 次请求，结果仍是空或落成停牌行。有没有后证照常记进审计并打印在预览里（`retry_evidence=later_close|none`）。**如果裁定要求「有据才重试」，B1-1 到 B1-3 现在都不合格。**

### 3.2 登记守卫：父页登记表是唯一权威（阻断项 B1）

新表 `app.daily_bars_retry_registry`（需要一次迁移，只加表，不动旧表）：

| 列 | 约束 | 含义 |
|---|---|---|
| `parent_outbox_id` | 主键的一列，引用出箱 id | 父页是哪个出箱行 |
| `code` | 主键的另一列，非空 | 这个父页下被重试的代码。例行批一个出箱行覆盖当天全部代码，所以登记位是「每个父页的每个码日一行」（2026-12-10 05:30 MST 裁定） |
| `retry_outbox_id` | 唯一、非空，引用出箱 id | 当前那次重试意图 |
| `retry_class`、`parent_kind`、`evidence`、`tag`、`registered_at` | 非空 | 审计：类别、父页种类、有无后证、tag、时间 |
| `re_registrations` | 非空，默认 0 | 过期未发之后重新登记的次数 |

- **登记在一个事务里完成**：取父页 id 上的咨询锁 → 查这个父页的这个码日的全部重试意图 → 查登记表里这个码日的那一行 → `enqueue` → 写登记行。任何一步失败整体回滚，意图和登记行同生同灭。
- **唯一登记位**就是主键 `(parent_outbox_id, code)`。即使两个申请绕过了咨询锁，同一个码日也只有一个能插入，另一个报 `daily_bars_multiday_retry_already_registered`；同一父页下别的码日各有各的登记位，互不拒绝。
- **权威查询**（锁内）：这个父页的这个码日的所有重试意图里（出箱行，其运行的账本里 `retry.parent` 等于父页 id、`retry.code` 等于代码），只要有一行不是「终态过期未发」，就拒绝，报 `daily_bars_multiday_retry_already_registered`。别的码日的意图不进这次查询，也不占这个登记位。
- **咨询锁按父页**：锁比登记位粗，同一父页的几个码日串行登记，这是有意的；锁后按码日判定占位。
  - 终态过期未发：`status = failed`、`error_code = daily_bars_batch_expired`、`attempted_at` 为空、`reserved` 缺失或为 0、`finished_at` 非空（消费者取件时判过期，`daily_bars_consumer.py:510-511`）。
  - 其它一切 都算占着登记位：排队中、运行中、`halted`、没写 `finished_at`、曾保留额度、曾尝试（含发出后成功或失败）。**刚登记、还没被消费者保留的意图（`reserved` 尚未写入）也在内。**
  - 登记表与查询必须一致（都按「父页＋代码」看）：有登记行却找不到它指向的意图、登记行指向的意图属于别的码日或别的父页、有意图却没有登记行，都报 `daily_bars_multiday_retry_registry_mismatch`。登记行指向的意图不是终态过期未发，属于上面那条「占着登记位」，报 `…_already_registered`。
- 这条查询是**唯一**守卫。`allowance()` 和重复保留检查都不跨意图，第 1 版把它们当兜底是错的，已删。
- 发送前（`check_page()` 的重试分支）再核一次：本意图就是登记表当前指向的那一个，否则 `daily_bars_unverified_attempt`，不发。

**重试的 tag 规则（阻断项 B5，选①）**

- 重试必须使用自己的 tag，**不得与父页的 tag 相同**。A 类和 B2 类父页有 tag；B1 类例行批没有 tag，不存在冲突。
- 为什么：`allowance()` 按 tag 扫描（`:418-446`），对扫到的每一行先要求额度上限和作用域都与本次一致。两边 tag 相同时父页行会被扫进来，它的作用域没有 `retry-` 前缀，会报 `daily_bars_budget_mismatch`；即使这一关过了，下一关对「已保留但没干净完成」的行要过 `settled_gap()` 或 `_isolated_failure()`，而后者拿的是本次重试的 binding，回执不同就报 `daily_bars_multiday_tag_stopped`。也就是说，现有代码对同 tag 是拒绝的，只是标识含糊，看起来像额度问题。
- 怎么做：登记时（预览和 apply 都算）在 `retry_parent()` 取到父页之后、调用 `allowance()` 之前校验；相同就拒绝：`daily_bars_multiday_retry_tag_conflicts_parent`，0 登记。发送前的重试分支再核一次。
- 选①不选②：②要改 `allowance()` 的签名或扫描范围，动的是一个「不满足就拒绝」的既有函数；①只加一条判断，并且和 3.3 的「再登记须换 tag 或换日」一致。
- 附带结果：一个重试 tag 只服务一个码日。拿别的页用过的 tag 来登记，仍按现有规则被 `daily_bars_budget_mismatch` 拒绝。

**权威查询没有索引（注记）**：按 `stats->retry->parent` 与 `stats->retry->code` 找这个码日的重试意图，现在没有索引，会顺序扫描。处理选「以登记表为准＋一致性校验」：登记表是登记位的记录依据（主键自带索引，并发下也只放行一个）；对意图的扫描是同一事务里的一致性校验，结果与登记表不一致就拒绝。登记是人工逐笔的低频操作，顺序扫描可以接受；实现时用 EXPLAIN 记录一次耗时，超过 1 秒再加部分索引，不在本方案里预先加。

### 3.3 重试意图的身份与再登记规则（阻断项 B3）

- **身份**：一次重试意图就是一条出箱行。幂等键按现有规则生成（owner、交易日、窗口、代码、universe、登记日 `d=`、`md=` 作用域、额度上限、tag；`daily_bars_outbox.py:255-260`），账本里带 `retry.parent` 与 `retry.code`。一个父页的每个码日在同一时刻只有一个「当前意图」，就是登记表指向的那一个。
- **再登记**：只有当前意图是终态过期未发时才允许，并且**必须换一个 tag，或等到下一个北京日**（二者任一都会让幂等键不同）。做法是新建意图、把登记行改指向新意图、`re_registrations` 加 1；旧的那条过期行不动。不复用旧意图重新武装。
- 首次登记的 tag 也不得与父页的相同（3.2 的 tag 规则）。
- 三种再申请的期望：

| 情形 | 结果 |
|---|---|
| 同 tag、同北京日，上一笔已过期未发 | 幂等键已被过期行占着，`enqueue` 返回 0：报 `daily_bars_multiday_retry_intent_exists`，不新建行，登记表不变 |
| 换 tag（或到了下一个北京日），上一笔已过期未发 | 允许：新意图 1 条，登记行改指向它，`re_registrations = 1` |
| 上一笔已经发出，不论结果 | 永远拒绝：`daily_bars_multiday_retry_already_registered`，0 新建 |

### 3.4 次数与间隔

- **次数：每个父页的每个码日最多一次发出过的重试**（2026-12-10 05:30 MST 裁定），由 3.2 的查询和登记位保证；同一例行批下的多个码日各自计数、各自重试，各用各的 tag。重试页不能再当父页。过期未发的不算，因为它没扣额度。这个次数是本方案自定的，没有上游文档可引。
- **间隔下限：父页完成 60 秒之后。** 不到就拒绝（`daily_bars_multiday_retry_too_early`）。60 秒的出处是本系统现有的等待值：消费者收到响应后等 60 秒再续（`daily_bars_consumer.py:1004`），结果不明之后给许可的暂停也不短于 60 秒。上游一次在途请求多久落定，**未验证**。
- **间隔上限：不设。** 只有一次，何时发由批准的时点决定；意图只在登记当日有效（消费者要求同日，否则 `daily_bars_batch_expired`，`daily_bars_consumer.py:725-727`），盘中与北京 17:00–17:45 照旧延后。要上限请裁定一个值。

### 3.5 发送前再验一次（含 `allowance()` 的位置与 binding）

`check_page()` 现在的顺序是：键与作用域检查 → `allowance()` → 逐日 `protected()` → 503 分支（`daily_bars_multiday.py:516-542`）。重试分支插在 `allowance()` 之前，整体变成：

1. 现有的键与作用域检查（`:516-521`），不动。
2. **重试分支的核对**：按意图自己的账本重建批次（作用域前缀 `retry-`）；从账本里的 `retry.parent` 与 `retry.code` 重新取父页，重跑 3.1 的全部证明；登记表里这个码日的当前意图就是本意图；本意图的 tag 不等于父页的 tag。任何一步不过都不发：一般报 `daily_bars_unverified_attempt`，tag 相同报 `daily_bars_multiday_retry_tag_conflicts_parent`。
3. **`allowance(conn, batch, scope, binding)`**，位置不变（`:522-524`）。三个参数都是**本意图自己的**：tag 和作用域取本意图的账本，binding 取 `(owner, licence, item.receipt_id, item.receipt_digest)`（`:522`）。第 2 步已保证 tag 与父页不同，所以父页行不在这次扫描里，父页的回执与本次不同这件事到不了 `allowance()`；tag 下的行只有这个码日自己的重试意图。
4. `protected()`（`:525-537`）：A 类传 `exempt_uncertain`，B 类传 `exempt_settled`；结果里不能有这个代码（没有别的已尝试页覆盖）。
5. `guard_previous()` 放过父页（`daily_bars_multiday.py:546-566`；消费者 `:764-767`），其余检查照旧。

排期（`schedule()`）同理：重试模式下先做 `retry_parent()` 和 tag 校验，再走到现有的 `allowance()`（`:265`；binding 是本次 grant 的 `(owner, grant.licence_id, grant.receipt_id, grant.digest)`，`:264`）。

### 3.6 为什么不会重复扣额度

1. 旧页不会重发：已尝试的 multiday 页再被取到只判 `daily_bars_uncertain_attempt_no_retry` 并落 HALT（`daily_bars_consumer.py:497-501`）。
2. 默认路径没动：`prior_attempts()` 新增的参数默认不传，另外两个调用方（例行缺口自动补 `daily_bars_gapfill.py:232`、恢复批准 `daily_bars_consumer.py:575`）行为不变。
3. 一条意图最多发一次：单页意图、`max_calls=1`，tag 账本按 `reserved` 计数；同一意图里重复保留会被 `daily_bars_duplicate_reservation` 挡（只在这一条意图内有效）。
4. 跨意图靠登记位：一个父页的每个码日在同一时刻只有一条当前意图，一生最多一条发出过（3.2）。同一码日的两个申请（不同 tag 或不同日期），在第一笔发出之前和之后都被拒绝。
5. 旧页那一笔继续算数：父页的 `reserved=1` 留在它自己的 tag 账上，豁免只在读取时发生，不写回库里。
6. 最坏情况：结果不明那一笔其实已被上游计费，再加这一笔，同一码日最多 2 笔，审计里写明。
7. 103、429、503 不在此列：`daily_bars_ip_limited`（429／103）明确不合格；503 走已有的 `--recheck-settled-503`。
8. 并发：同一父页的申请被咨询锁串行（锁按父页）；锁被绕过时，同一个码日只有主键放行的一个。

### 3.7 审计记录

- 登记表的一行（3.2）记父页、当前意图、类别、有无后证、tag、登记时间和重新登记次数。
- 新意图的 `pipeline_runs.stats` 多一块 `retry`：`{parent, code, class, parent_kind, evidence, registered_at}`。只写在新行上。
- CLI 预览与登记都打印 `retry_class=… retry_evidence=…`。
- 回读 SQL 见文末：按类别列出登记行与当前意图的终态和账本，只出计数。

### 3.8 改动点

| 文件 | 改动 |
|---|---|
| `src/backend/migrations/versions/<新>` | 新表 `app.daily_bars_retry_registry` 及其约束；授权与清理规则跟随出箱表的现有做法 |
| `app/ingest/daily_bars_multiday.py` | `MultidayBatch.retry_failed_page` 及校验；`_scope` 加前缀 `retry-`；`retry_parent()`（3.1）；登记流程与 tag 校验（3.2）；`protected()` 增加豁免表参数；`check_page()` 的重试分支（3.5） |
| `app/marketdata/daily_bars_recovery.py` | `prior_attempts()` 加关键字参数 `exempt_uncertain`（默认 `None`）：被点名的那一页若是单日且 `reserved=1, settled=0`，不计入排除 |
| `app/ingest/daily_bars_empty.py` | 把 `confirmed_empty()` 拆成「父页证明」和「后证」两步，原调用方的行为不变 |
| `app/marketdata/daily_bars_outbox.py` | 作用域正则加 `retry-` 前缀（`:205-211`）；`enqueue` 加 `retry=`，只允许 `retry-` 前缀、单码、单日 |
| `app/cli/daily_bars_multiday.py` | `--retry-failed-page`（与另两个模式互斥）；输出加 `retry_class`、`retry_evidence`；tag 与父页相同时报 `…_retry_tag_conflicts_parent` |
| `tests/backend/unit/test_daily_bars_multiday.py`、`test_daily_bars_settled_empty_pg.py` | 第 4 节 |

### 3.9 不合格时怎么表现

一律抛 `DailyBarsPlanError`，CLI 只打一行标识、退出 1：`daily_bars_multiday_retry_too_early`、`…_already_registered`、`…_intent_exists`、`…_registry_mismatch`、`…_tag_conflicts_parent`、`…_is_retry`、`…_parent_unverified`（证明不过或根本没有这样的父页）、`…_other_attempt_covers`、`…_single_call_only`。**不**返回「0 页」的正常输出，否则执行驱动（`g1bf-driver.sh` 的 `decide_preview`）会把 0 页读成 NOOP。

### 3.10 授权出处与驱动路径

- **`--apply` 是真调麦蕊。** 登记之后，消费者会对 `daily_bars.history` 发出一次真实请求。授权出处按仓库 `docs/threat-model.md`「硬红线」的两列表（`:45-53`）二选一：
  1. **既有授权范围。** t1119／t1120 核定范围内的全市场麦蕊补全、真调麦蕊、`--apply` 续批可由编排者代批，条件是编排者登记范围、固定版本、唯一运维出口、限额、闩与回退条件。重试走的是同一个端点、同一张证书，**是否落在 t1119／t1120 的核定范围内，要由编排者书面确认并登记之后才算数**；确认之前按没有授权处理。
  2. **用户本人批准。** 不在核定范围内，或要超出已批的范围与条件，须人类用户本人对这一笔（tag 加码日）批准。
  两样都没有时，`--apply` 不得执行。预览和测试不受影响，测试全部用假出口。
- **驱动保持手动。** 本方案不改 `g1bf-driver.sh`：重试由人逐步执行「预览 → 书面批准 → apply」。驱动的 `decide_preview` 把 0 页读成 NOOP，它按 tag 整批 apply 的方式也不对应「一个 tag 一个码日」。以后要让驱动自动跑，需要另立改动，写清退出码和审批路径。

## 4. 验收（测试设计；只用虚构码 `999991`–`999995`，假出口，不真调）

- **A　A 类走通。** 造一页结果不明（同 `test_exact_network_unknown_leaves_other_pages_consumable`），记下父页整行。然后：
  1. 默认模式再排同一码日：0 页，报 `daily_bars_prior_reservation`。
  2. 不到 60 秒：`…_retry_too_early`，0 登记。
  3. 60 秒后预览 `missing=1 estimated_pages=1 retry_class=uncertain_network_result`；apply 后意图 1 条、登记行 1 条，`stats.retry.parent` 等于父页 id、`stats.retry.code` 等于代码。
  4. **换一张回执再登记**（当前重试 grant 的回执与父页不同）：仍通过，因为 binding 取自父页行。
  5. 消费者发送：恰 1 条新流水，旧流水仍是原来那 1 条；日线落库；码日不再缺。
  6. 父页整行与重试前逐字节相同。
  7. 发送之后再申请（同 tag、换 tag、隔日）：都是 `…_retry_already_registered`，0 新建。
  8. 重试页自己也结果不明：以它为父页，报 `…_retry_is_retry`。
- **B　B 类走通。** 例行批父页：登记后 `check_page()` 通过并发送一次（走 `exempt_settled`），审计里 `evidence=none`。B2 形状用夹具造一页，同此。同一例行批下的两个码日：各自登记（登记行 2 条，各带自己的代码与意图），各自发送一次，同码日再申请（同 tag、换 tag、隔日）仍报 `…_already_registered`；一个码日的登记位坏了不影响另一个码日；两个码日同时登记都成功；登记位与意图的不一致仍按码日判定。
- **C　登记守卫。**
  1. 第一笔登记之后、任何发送之前，用另一个 tag（再用另一个北京日）申请：`…_retry_already_registered`，意图仍 1 条，登记行不变。
  2. 第一笔已发出但缺口仍在（又返回空，或又结果不明）：第二笔仍被拒。
  3. 两个连接同时用不同 tag 登记：恰好 1 条意图、1 行登记，另一个得到 `…_retry_already_registered`。
  4. 登记表与意图不一致（登记行指向别处，或指向一条未终结的意图）：拒绝，不发。
- **D　再登记。** 按 3.3 的表逐一断言三种情形；另加一条：第一笔在发出前被 HALT 挡成 `halted`，算占着登记位，再申请被拒。
- **E　证明被破坏。** 两条流水、`transport_evidence_write_failed`、许可不同、父页未终态、同一天另有已尝试页：对应 `…_parent_unverified` 或 `…_other_attempt_covers`，0 登记。
- **F　登记后、发送前父页被改。** 消费者判 `daily_bars_unverified_attempt`，0 条流水（同 `test_recheck_after_enqueue_before_wire`）。
- **G　其余不变。** `test_exact_network_unknown_leaves_other_pages_consumable`、`test_short_page_never_refunds_or_replays_missing_day`、`test_daily_bars_settled_empty_pg.py` 原样通过；`prior_attempts()` 不传新参数时，结果不明页仍然被排除。
- **H　429、103、503 的页**：不合格。
- **K　tag 规则（阻断项 B5）。**
  1. 用父页的 tag 做首次登记（预览和 apply 各试一次）：`…_retry_tag_conflicts_parent`，意图 0 条、登记行 0 行。
  2. 换一个没用过的 tag：通过；`check_page()` 里 `allowance()` 扫到的只有本意图这一行。
  3. 父页的回执与本次不同、tag 也不同（A-1、A-2 的形状）：登记和发送都通过。
  4. 拿存量补采用过的批 tag 来登记：按现有规则 `daily_bars_budget_mismatch`，0 登记。
  5. 对权威查询跑一次 EXPLAIN，把耗时记进结果文件（3.2 的注记）。
- **I　HALT／STOP。** 放一个 HALT 文件：消费者不发送，0 条流水，意图按现有行为被置为 `halted`；之后的申请被拒。
- **J** 回读 SQL 在测试库上对 A、B 的夹具各跑一遍，计数与上面的断言一致。

## 5. 已披露风险：接受与否

| 风险 | 处理 |
|---|---|
| 重复扣额度：A 类旧请求上游是否已计费未验证 | 接受为已披露的代价（同一码日最多 2 笔）。如果「不重复扣额度」是硬条件，需要上游结算或计费的正面证据；拿到之前本模式不启动 |
| 60 秒下限只是启发值 | 接受；每笔单独批准，上限是当日截止 |
| B 类无后证，可能真停牌 | 接受；每笔多 1 次请求 |
| B2 形状当前没有数据 | 证明和测试照写，但在真实数据上未验证 |
| 1 个从未请求 | 不在本模式；另开一张单查它为什么不在名单里 |
| 重试的 tag 不能复用，每个码日要一个新的 tag | 接受；tag 本来就是逐笔批准的单位 |

## 6. 照这样修完仍不会消失的缺口

- 12-08「从未请求」的那个码日：不带开关排一次就行，不需要重试；但要先弄清它为什么不在存量补采的名单里。
- 重试后上游仍返回空：缺口保留，四计数里从「发了无行」变成「发了无行（已重试一次）」，不再自动重试，交编排者。
- 重试后仍然结果不明：同上，按「结果不明一律走人工」处理。
- 有 HALT／STOP 的那段时间：本模式不可用（见结论）。

## 7. 未验证

1. 上游一次在途请求多久落定，60 秒够不够。
2. 结果不明的那一笔上游是否已经计费。
3. 200 空重试的成功率，只有真调之后才知道。
4. B2 的确切错误码：当前库里没有这个形状，实现时用测试钉住。
5. 12-08「从未请求」那一个的来历。
6. 第 2 节 5 个候选里 SQL 核不到的那几项（见表下说明）。
7. 新表的迁移对现有备份、恢复演练和清理脚本的影响，实现时逐个核对。
8. 重试是否落在 t1119／t1120 的核定范围内（3.10）。
9. 权威查询在生产规模账本上的耗时（3.2 的注记）。

## 8. 边界

- 不清已有保留、不改历史行：只插入新的出箱行、新的 `pipeline_runs` 行和登记行，状态更新只发生在新行上。不动 `.worktrees/main-live`，不连主库写（本方案只读过本机库的计数），不删数据，不清 HALT／STOP，不重启服务。
- 实现和测试不真调麦蕊；`--apply` 的执行以 3.10 的授权为前提。
- 不读密钥／私有样本／股东代码；本文、测试与报告不含真实证券代码、价格、持仓、金额、口令、令牌、user_id、licence_id。
- 推 `ds/` 分支、开 draft PR、不自合。

## 9. 实现记录（2026-12-10，按第 3 版实现后补；05:30 裁定后第 3.2／3.3／3.4／3.6／3.7 节与第 4 节已按裁定改写，其余机制不变）

| 处 | 方案怎么写 | 实际 | 处理 |
|---|---|---|---|
| B2 的形状（3.1、7.4） | `response.classification=data_missing`、`http_status=200` | 用例造出的真实账本没有 `response` 块：出箱 `failed / daily_bars_multiday_incomplete`，运行 `partial`，`reserved=settled=missing=1`，`target_results` 是 `empty_response` | 证明按真实形状写（`_settled_empty_page()`），用例 `test_retry_of_settled_empty_page_is_registered_once_and_sent_once` 钉住；真实数据上仍未见这个形状 |
| A 类的 60 秒（3.4） | 不到 60 秒报 `daily_bars_multiday_retry_too_early` | 结果不明之后许可本身被暂停，且不短于 60 秒；这期间排期先报既有的 `data_licence_unavailable` | 代码路径 A、B 两类相同；`…_retry_too_early` 只在没有暂停的 B 类上测到（B1、B2 各一条） |
| 码日已经不缺（3.9） | 只说不返回 0 页 | 需要一个标识 | 新增 `daily_bars_multiday_retry_not_missing`，预览和 apply 都抛 |
| 重试页自己结果不明（第 4 节 A8） | 以它为父页，报 `…_retry_is_retry` | 既有的「结果不明」判定（`_failed_wire_matches()`）只认不带前缀的作用域，带前缀的页会走另一条路：落 HALT、停在 `halted` | `_failed_wire_matches()` 放行 `retry-` 前缀，重试页与普通页同路（`failed / daily_bars_network`，不落 HALT）。`empty-`、`503-` 两种既有复查页的行为没有动 |
| 同 tag、同北京日的再申请（3.3） | `enqueue` 返回 0，报 `…_intent_exists` | 预览不经过 `enqueue` | 守卫之后显式判一次，预览与 apply 报同一个标识；`enqueue` 返回 0 时登记行找不到新意图，报 `…_registry_mismatch` |
| 证明不过的先后（3.1） | 没写 | 「已发出过一次」与「另有已尝试页覆盖」同时成立时，先报哪一个 | 先查登记位（`…_already_registered`），再查覆盖（`…_other_attempt_covers`） |
| 发送前的 tag 规则（3.5） | 再核一次，相同报 `…_retry_tag_conflicts_parent` | `check_page()` 里按此实现；经消费者发送时，同 tag 的意图会更早被该 tag 的额度预检拒绝（父页那一笔记在这个 tag 上），标识是 `daily_bars_call_cap_reached` | 两处都保留，都不发 |
| **B1 同一批次的多个码日（3.2）** | 第 3 版写的是「父页出箱行，一个父页一行」 | 例行批一个出箱行覆盖当天全部代码：第 2 节的 B1-1、B1-2 是同一行（完成时刻相同），按第 3 版只能重试其中一个 | 2026-12-10 05:30 MST 裁定改为**复合主键（父页 id＋代码）**，已实现（派单 `BE-RETRY-UNCERTAIN-IMPL-FIX-1210`）：同一例行批的多个码日各自登记、各自重试；同父页同码日重复登记仍报 `…_already_registered`；咨询锁保留父页粒度；迁移仍是 `0059`（未合入，直接改，没有加 `0060`）。用例见第 4 节 B |

另：登记表两个外键都是 `ON DELETE CASCADE`——删除用户的出箱行（`delete_user_data`）时登记随之删除，不会被登记行挡住（用例 `test_registration_does_not_block_deleting_the_owners_outbox_rows`）。权威查询没有索引（3.2 的注记），测试库上的耗时记在结果文件里，生产规模未测。

## 附：回读 SQL（只读，只出计数；表建成后在测试库上跑）

```sql
BEGIN READ ONLY;
SELECT g.retry_class, g.re_registrations, o.status, coalesce(o.error_code, '-') AS err,
       sum(CASE WHEN jsonb_typeof(r.stats->'reserved') = 'number' THEN (r.stats->>'reserved')::int ELSE 0 END) AS sum_reserved,
       sum(CASE WHEN jsonb_typeof(r.stats->'settled') = 'number' THEN (r.stats->>'settled')::int ELSE 0 END) AS sum_settled,
       count(*) AS n_intents
FROM app.daily_bars_retry_registry g
JOIN app.daily_bars_outbox o ON o.id = g.retry_outbox_id
JOIN app.pipeline_runs r ON r.id = o.pipeline_run_id
GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;
ROLLBACK;
```
