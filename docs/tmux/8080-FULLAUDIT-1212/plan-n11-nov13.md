# GAP1｜11-13 早到日线终值补证方案｜ai.0｜待双评审及 DECIDE

[现役探针](nov13-earlybar-check-ai0.md) 命中本人池 7/7。11-13 非停牌早到行 5,571 条，普通同键重收只记 unchanged/conflict。跨该日的 S2 双证和日 K qfq 受阻，周 K 待 G3 接入。沿用 docs/contracts/daily-bars-source.md §11，两张独立 PR 共用一套证据和读口。

## N11a｜追加证据和公共读口
- 迁移只加 `market.daily_bar_final_evidence` 和索引。按日线主键、来源、证照唯一，记录全行情列、指纹、原行采集时刻、逐页实收时刻、落库时刻及可追溯批次/回执。禁止改原行 `fetched_at` 或倒填时间。
- `ingest/daily_bars.py` 与 `daily_bars_consumer.process` 在每页返回时传实收时间。仅经 `marketdata/daily_bars.py:upsert_daily_bars` 同事务处理同源同证早到行。实收达到交易日上海 17:10 后，同值追加 confirms，异值追加 revises。首证生效，并发重放同值幂等、异值记冲突。异证、未达门槛均不添证，已有正式终值沿原规则。
- `marketdata/daily_finality.py:final_owned_daily_bars` 按本人同证和 as_of 选可见原终值，否则取截至该时点已实收的有效首证及其整行值。保留 first_seen_at，透出 final_fetched_at 与 final_via。均无则报非终值。此步暂不切换读端。

## N11b｜切换同一判定
- 按 §11.5 切换就绪、缺口恢复、对账、报价与跟踪、终端/市场、风控和计划、候选归档、日报快照及收盘读口。保持各自可见截点、完整性及停牌限制，禁止读端单独放宽时间。
- S2 在 `horizon_vendor_inputs.require_unadjusted`、`horizon_adjust_evidence._locked_pairs`、`adjusted_jnfh_package.reconcile_bars` 和生产/发布复核中使用同一有效原始价、实收时刻和指纹。事件及零事件窗含前置参考日均逐日核，后复权证据仍须独立成立。
- `owned_daily_read` 的日 K 全跨页窗口、G3 周 K 聚合前日序列及 `reports/adjustments.py` 共用有效行，再核同一已发布因子版本。周频实现归 G3。历史截点看不到后来证据，旧冻结日报不回写。
- 隔离 PG、假出口、零跳过验门槛前后及等号、异证隔离、同值/修订、并发幂等、异值冲突、原表摘要稳定和迁移往返。对比补证前后双证生产、120 日/120 周与新日报。周频待 G3 联验，余缺单列。
- 回退先停核实卡并核在途，再撤 N11b、撤 N11a 代码。线上保留追加证据，删表降级须另获授权。两步均保留原日线。

## 11-13 单日受控核实卡
- **需编排者 DECIDE 代批**。§11.6–11.7 原五份最多 5 次，扩至本人池 7 只须明确批准新名单及总额，并按契约报总管理员审过。两 PR 合入、独验、同步且回执生效后才执行。
- 限本人同证沪深池与早到缺口交集，起止同为 2026-11-13，只取不复权日线。现有 outbox 单出口，逐只最多 1 次，实发总计≤7 次含重试，已证跳过，禁止自动补发或扩池。
- 预约及送前复核授权时窗、剩余额度、共享限速、优先队列、STOP/HALT/operator_pause。拒发核 0，已发不明占额停批。仅报预约、实发、未决、确认、修订、冲突和可见数。
- 非作者用 boliu 登录核 7/7 目标日终值可见，再验 1d 下一合格锚日发布、日周 qfq 和新日报。单日补证只消除此项阻断，其他缺日和版本不足继续报缺。
