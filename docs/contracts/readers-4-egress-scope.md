# READERS-4 资金流与利润表出口范围契约

G-ARCH-R4-SCOPE，架构师裁定。源码基线为 `origin/main@7e9f8860`。本文约束 G-BE-R4-EGRESS 的后续接入，验收条目待执行。#622 的写入方案未合入。

## 1. listed HALT 的范围

listed HALT 是日线**非例行数据域**的两道闩。

- 文件闩为 `/run/aia/state/halt/mairui-daily-bars.HALTED`。`halt_file` 在非例行路径返回该闩，例行路径使用例行闩。出处 `src/backend/app/ingest/daily_bars.py:57 HALT @7e9f8860`、`src/backend/app/ingest/daily_bars_consumer.py:70-71 halt_file @7e9f8860`。
- DB 闩为 `_halted(conn, is_routine=False)`。查询限 `outbox.c.kind == fetcher.KIND`，`KIND = "mairui_daily_bars"`，并按例行／非例行分域。`HALTED` 包括 `halted` 和符合恢复硬停条件的 `failed` 行，默认也检查已尝试未决行。出处 `src/backend/app/ingest/daily_bars.py:60 KIND @7e9f8860`、`src/backend/app/ingest/daily_bars_consumer.py:74-82 UNCERTAIN、HALTED @7e9f8860`、`src/backend/app/ingest/daily_bars_consumer.py:85-91 _halted @7e9f8860`。
- 两道闩的分域依据见 团队报告 `/workspace/team/reports/G-ARCH-1130-HALT-SCOPE.md` §1「各道闩的生效粒度」表（仓库外；其源码行号基线为 `3a096821`，本文已按 `@7e9f8860` 重核）。

## 2. 两条数据链的出口约束

| 数据集与脱敏端点模板 | 主线既有表／拟议版本表 | listed 文件闩 | listed DB 闩 |
| --- | --- | --- | --- |
| 资金流 `/hsstock/history/transaction/...` | `market.fund_flows`／`market.fund_flow_versions` | **不拦** | **不拦** |
| 利润表 `/hsstock/financial/income/...` | `market.financial_reports`／`market.financial_report_versions` | **不拦** | **不拦** |

既有表出处 `src/backend/app/db/tables/market.py:523 financial_reports @7e9f8860`、`src/backend/app/db/tables/market.py:542 fund_flows @7e9f8860`。拟议版本表出处 `docs/contracts/readers-4-write.md §1.6 #622 定案（P1 *_versions 表与迁移） @51bc962c（#622 未合入）`。

### 2.1 裁定依据与主线现状

1. 日线 DB 闩按 `kind=mairui_daily_bars` 过滤，构造上不覆盖其他数据集。出处同 §1 的 `KIND` 与 `_halted`。
2. 共享出口 `mairui_get` 按调用方传入的 `stop`、`halt` 两个路径检查文件；派发后复查，发送前再查。文件闩是否生效取决于传参，检查不依据端点或数据集。出处 `src/backend/app/ingest/egress.py:556-575 mairui_get @7e9f8860`、`src/backend/app/ingest/egress.py:595-601 mairui_get.check_gates @7e9f8860`、`src/backend/app/ingest/egress.py:648-651 mairui_get 派发后复查 @7e9f8860`、`src/backend/app/ingest/egress.py:653-661 mairui_get.final_check @7e9f8860`。
3. D3 要求每条新链各设域闩，同时遵守共享 STOP、共享 `mairui-daily.HALTED` 与共享暂停，不得换入口、账本或数据集名绕过既有停机。清任何闩须用户本人确认。出处 `docs/contracts/readers-4-write.md §5 D3 @51bc962c（#622 未合入）`、`docs/contracts/readers-4-write.md §2.1 日线 HALT 边界 @51bc962c（#622 未合入）`。
4. 名单和日线各有链路边界。C2 的 DB halted 人工恢复以「不碰名单链路的 HALT」为禁区，名单批次契约开头也明确「日线链路与本文无关」。出处 `docs/contracts/C2-successors.md:75-79 (b) DB halted 人工恢复／禁区 @7e9f8860`、`docs/contracts/daily-lists-batch.md:5 开头适用范围 @7e9f8860`。

主线静态核对在 `src/backend/app/` 未找到两端点调用、生产采集写入函数或域闩。现有资金流 API 是读取入口。应用外有探针，例如 `p03_moneyflow.main`、`p05_fundamental.main`，它们经 `_helpers.probe` 调用 `probes/common.py`，由探针自行检查 STOP。
出处 `src/backend/app/api/v1/security_fund_flows.py:120-129 fund_flows @7e9f8860`、`src/backend/probes/p03_moneyflow.py:6-11 main @7e9f8860`、`src/backend/probes/p05_fundamental.py:6-10 main @7e9f8860`、`src/backend/probes/_helpers.py:5-6 probe @7e9f8860`、`src/backend/probes/common.py:34 STOP_FILE @7e9f8860`、`src/backend/probes/common.py:155 init_run @7e9f8860`、`src/backend/probes/common.py:289-293 call @7e9f8860`。
两项「不拦」约束将来的生产入口。现行共享出口文件闩的生效机制只有 `mairui_get` 的调用方传参。

### 2.2 必拦项与入口接线

| 两条链均须检查 | 在场或生效时的行为 | 出处 |
| --- | --- | --- |
| 共享 STOP `probes/results/STOP` | 拒发。向 `mairui_get` 传 `stop=daily_lists.STOP` | `src/backend/app/ingest/daily_lists.py:45 STOP @7e9f8860` |
| 共享出口闩 `/run/aia/state/halt/mairui-daily.HALTED` | 拒发。向 `mairui_get` 传 `halt=daily_lists.HALT` | `src/backend/app/ingest/daily_lists.py:46 HALT @7e9f8860` |
| 证书级共享暂停 `user_data_licences.paused_until` | `paused_until` 未到即拒发。两条链都经共享准入 | `src/backend/app/ingest/egress.py:535-553 _persist_pause @7e9f8860`、`src/backend/app/ingest/egress.py:469-509 _admit @7e9f8860`、`src/backend/app/ingest/egress.py:418-448 _row_active_licence @7e9f8860`、`src/backend/app/ingest/daily_bars_consumer.py:109-114 _pause @7e9f8860` |
| 各自新设的域闩 | 本链在场即拒发，在 `preflight` 与 `before_send` 检查；另一链仍遵守它自己的闩和共享门控 | `docs/contracts/readers-4-write.md §2.1 日线 HALT 边界 @51bc962c（#622 未合入）` |

`_admit` 在同一事务内先由 `_row_active_licence` 读取证书状态视图并拒绝未到期的暂停，随后调用 `core.upsert` 和 `core.rehydrate_locked` 完成共享准入的状态更新与用户限流恢复；日线侧另由 `_pause` 读取暂停。出处见上表。

资金流与利润表入口不得把 `mairui-daily-bars.HALTED` 传作 `halt`，也不得查 `_halted(conn, False)`。两条链各用独立 `kind`，不得将本链做成日线端点或复用 `mairui_daily_bars`；把日线业务改名接入属于绕闩，仍应由 listed HALT 拦截。

域闩示例为 `/run/aia/state/halt/mairui-fund-flows.HALTED` 和 `/run/aia/state/halt/mairui-financial-income.HALTED`，均为拟议，**未验证（名称由 G-BE-R4-EGRESS 定）**。域闩不得与任何既有闩同名，不得放到共享闩所在目录之外绕检。

遇到业务码 103、HTTP 429 或频率型 503，按共享出口分类并经 `_persist_pause` 写持久暂停，整批停止并记下未发余项，不重试。持久化失败也停批。本链域闩何时写由后端定，**未验证**。任何路径都不得写入或清除 listed HALT，不得删除或改写任何既有 HALT 文件或 `halted` 行。
出处 `docs/contracts/readers-4-write.md §2.1 共享暂停 @51bc962c（#622 未合入）`、`src/backend/app/ingest/daily_lists.py:350-381 response_signal @7e9f8860`、`src/backend/app/ingest/egress.py:707-709 mairui_get 响应分类 @7e9f8860`、`src/backend/app/ingest/egress.py:737-742 mairui_get 响应结算 @7e9f8860`。

## 3. 发送前授权与发送后回执

### 3.1 发送前范围授权（pre-send scope authorization）

人类批准的发前书面范围，决定请求能否发出。人类批准后、首发前由运维安装，安装后只读。授权独立于 HALT，任一适用闩在场仍须拒发，授权不得清闩或改闩。

| 字段 | 约束 |
| --- | --- |
| `authorization_id`、`kind` | 授权标识与数据集独立的 `kind`；禁止复用 `mairui_daily_bars` |
| `user_id`、`licence_id`、`dataset` | 与实际请求的用户、本人许可与数据集相符 |
| `endpoint_template`、`subjects` | 端点模板脱敏且不含证书，标的属于获准集合；报告仅用代号 |
| `request_window`、`max_calls` | 资金流为 `st`／`et`，利润表为报告期窗口；实际请求不得越界、超次数 |
| `not_before`、`expires_at` | 授权有效时间窗口 |
| `approval_ref`、`digest` | 人类批准卡片号，授权内容摘要采用 SHA-256 |

参考日 K 授权文件 `/run/aia/receipts/mairui-daily-bars.json` 的 root 属主、`0444`、安全目录和严格字段集合校验。该文件虽位于 `receipts` 目录，语义为发前授权；新链的授权与响应回执须分别命名。新链采用文件或 DB 行**未验证**。
出处 `src/backend/app/ingest/daily_bars.py:56 AUTHORIZATION @7e9f8860`、`src/backend/app/ingest/daily_bars.py:304-323 _receipt_permission_ok @7e9f8860`、`src/backend/app/ingest/daily_bars.py:326-359 _parse_daily_bars_grant @7e9f8860`、`src/backend/app/ingest/daily_bars.py:362-382 read_daily_bars_grant @7e9f8860`。

授权缺失、尚未生效、过期、字段集合不符、用户或许可不符、请求超范围或超 `max_calls` 时，必须在 `_admit` 前默认拒发。结果为 0 次 HTTP，仅记本地拒绝原因，无尝试行、无响应回执、无 HALT 写入、无暂停写入。
`mairui_get` 的首次 `preflight` 在 `_admit` 前，可用于本链域闩及发前授权校验。出处 `src/backend/app/ingest/egress.py:603-615 mairui_get 首次 preflight 与准入 @7e9f8860`。

**首发前不得要求已有供应商响应回执。** 发前检查以该授权本身及其请求范围、次数上限为准，仍须通过适用闩与共享准入。运维纠正已撤销把发后回执列为发前硬缺的口径。
出处 团队报告 `/workspace/team/reports/G-OPS-READERS-4-SAMPLES.md` §实测预案修正节「发送前范围授权／发送后供应商响应回执」口径纠正（仓库外）。

### 3.2 发送后供应商响应回执（post-send vendor response receipt）

实际发出后，由供应商响应和本机留痕共同形成，记录发了什么、回了什么。有效固化回执与批次是写版本表的前提，版本行以 `batch_id`、`receipt_id` 关联并保持同证书。回执不清闩、不构成解闩依据。
出处 `docs/contracts/readers-4-write.md §1.2 共用列与回执 @51bc962c（#622 未合入）`。

| 字段 | 约束 |
| --- | --- |
| `receipt_id`、`authorization_id`、`attempt_id` | 回执标识、关联 §3.1 的授权、尝试标识 |
| `licence_id`、`dataset`、`endpoint_template`、`request_window` | 记录本次许可、数据集、脱敏模板与实际请求窗口 |
| `attempted_at`、`received_at` | 本机尝试时点与收到响应时点 |
| `http_status`、`business_code`、`signal` | HTTP 状态、供应商业务码与 `upstream` 分类 |
| `rows`、`coverage`、`raw_payload_hash` | 行数、可证覆盖与缺日／缺期、原始载荷摘要 |
| `outcome` | `ok`／`empty`／`limited`／`error`／`network`／`uncertain` |

1. 通过各闩后，在 `mairui_get` 的 `before_send` 中先复查本链域闩，再在请求发线前持久化尝试行。尝试行写入失败即拒发，0 次 HTTP。出处 `docs/contracts/readers-4-write.md §1.2 共用列与回执 @51bc962c（#622 未合入）`、`src/backend/app/ingest/egress.py:653-661 mairui_get.final_check @7e9f8860`、`src/backend/app/ingest/egress.py:284-287 _https_get 发线点 @7e9f8860`。
2. 收到响应后，经 `on_response` 或出口返回后固化回执。共享出口会隔离响应观察回调失败，调用方须确认固化结果再决定能否写版本。限流走共享暂停，严禁写 listed HALT。出处 `src/backend/app/ingest/egress.py:585-590 mairui_get.observe_response @7e9f8860`、`docs/contracts/readers-4-write.md §1.2 共用列与回执 @51bc962c（#622 未合入）`。
3. 已发但固化失败，记 `uncertain`，禁止重试该授权位，整批停止，响应不得写入版本表。成功空窗也固化回执；空响应只说明本次为空，只有独立的完整覆盖证据明确显示无记录时才可认定零事件。出处 `docs/contracts/readers-4-write.md §1.2 共用列与回执／覆盖 @51bc962c（#622 未合入）`。

## 4. 假传输验收（待执行）

用假 transport、假文件、虚构标的（如 `C1`）和测试替身模拟 DB 闩、证书暂停及回执写入；测试实现由后端定，无需启动真 DB。除用例明示的条件外，其余门控具备放行条件。每个用例以 transport 调用次数与副作用断言为准。格式为「用例名：预期」；用例名为建议名，后端可加模块前缀，但须一一对应。

1. `test_r4_fund_flows_ignores_listed_halt_file`：资金流遇 listed 文件闩：transport 调用 1 次，listed 文件保留原样。
2. `test_r4_income_ignores_listed_halt_file`：利润表遇 listed 文件闩：transport 调用 1 次，listed 文件保留原样。
3. `test_r4_fund_flows_ignores_listed_db_halted_row`：资金流遇 listed DB `halted` 行：transport 调用 1 次，该行保留原样。
4. `test_r4_income_ignores_listed_db_halted_row`：利润表遇 listed DB `halted` 行：transport 调用 1 次，该行保留原样。
5. `test_r4_shared_stop_blocks_both_chains`：共享 STOP 在场：两条链各 0 次 HTTP。
6. `test_r4_shared_daily_halt_blocks_both_chains`：共享 `mairui-daily.HALTED` 在场：两条链各 0 次 HTTP。
7. `test_r4_fund_flows_domain_halt_isolated`：资金流域闩在场：资金流 0 次，利润表仍发 1 次。
8. `test_r4_income_domain_halt_isolated`：利润表域闩在场：利润表 0 次，资金流仍发 1 次。
9. `test_r4_domain_halt_rechecked_before_wire`：本链域闩在初次预检后、发线前出现：本链 0 次，无尝试行、无响应回执。
10. `test_r4_licence_paused_until_blocks_both_chains`：同一证书 `paused_until` 未到：两条链各 0 次 HTTP。
11. `test_r4_egress_gate_args_locked`：出口传参与 DB 查闩锁定：静态或单元断言 `stop == daily_lists.STOP` 且 `halt == daily_lists.HALT`；传入 `mairui-daily-bars.HALTED` 或调用 `_halted(conn, False)` 时测试失败。
12. `test_r4_kind_reuse_of_daily_bars_rejected`：`kind` 复用或冒充日线路径：新链接入拒绝，0 次 HTTP；实际日线业务仍受 listed HALT 拦截。
13. `test_r4_authorization_missing_or_out_of_window_refused`：授权缺失或不在有效期：每个子例在 `_admit` 前拒发，0 次 HTTP，只有本地拒绝记录，无回执、HALT 或暂停写入。
14. `test_r4_authorization_identity_mismatch_refused`：授权字段集合、用户或许可不符：每个子例在 `_admit` 前拒发，0 次 HTTP，无回执、HALT 或暂停写入。
15. `test_r4_authorization_scope_or_max_calls_exceeded_refused`：授权超标的、数据集、端点、窗口或 `max_calls`：每个子例在 `_admit` 前拒发，0 次 HTTP，无回执、HALT 或暂停写入。
16. `test_r4_first_send_needs_no_prior_response_receipt`：首发无任何既有响应回执：有效授权且过闩即放行，先持久化尝试，transport 调用 1 次，随后固化响应回执。
17. `test_r4_attempt_persist_failure_sends_nothing`：尝试行写失败：0 次 HTTP，无已固化响应回执。
18. `test_r4_rate_limit_persists_shared_pause_not_listed_halt`：103、429、频率型 503：分别验证已发 1 次后持久化共享暂停，整批停止、余项不发、不重试，不写 listed HALT。
19. `test_r4_pause_persist_failure_still_stops_batch`：共享暂停持久化失败：当批仍停止、余项不发、不重试，不写 listed HALT。
20. `test_r4_receipt_finalize_failure_marks_uncertain_no_version`：已发后回执固化失败：记 `uncertain`，该授权位不重试，整批停止，0 条版本写入；观察回调失败也须覆盖。
21. `test_r4_empty_window_receipt_not_zero_event_proof`：成功空窗：固化 `empty` 回执并登记可证覆盖与缺口，仅凭空响应不得认定零事件。
22. `test_r4_version_write_requires_finalized_receipt`：版本回执归属：无已固化回执、无对应批次或证书不一致时，0 条版本写入。
23. `test_r4_no_path_mutates_existing_halts`：闩状态完整性：覆盖成功、拒发、限流及回执失败，所有路径都不删除、不改写任何既有 HALT 文件与 `halted` 行。

## 5. 未验证

- 两条链域闩的正式名称及写入时机由 G-BE-R4-EGRESS 定，未验证。
- 两条链发送前授权的载体（文件或 DB 行）未验证。
- 两条链 `max_calls` 数值和请求窗口上界未验证。出处 `docs/contracts/readers-4-write.md §6 U2 @51bc962c（#622 未合入）`。
- 两条链接入后的跨进程共享暂停表现未验证。出处 `docs/contracts/readers-4-write.md §6 U3 @51bc962c（#622 未合入）`。
- `ops.ingest_request_log` 能否承载响应回执未验证，现有字段不含 `authorization_id`、`coverage`。出处 `src/backend/app/db/tables/ops.py:12-35 ingest_request_log @7e9f8860`。

实际外呼、清闩与恢复出网须用户本人批准。出处 `docs/threat-model.md:45-48 硬红线 @7e9f8860`。
