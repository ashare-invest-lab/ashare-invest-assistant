# G1 存量补采执行卡：12-08、12-09 沪深日线（后端出卡，T-82）

- 依据：`tasks/ROOT-r2-RULING-1209.md` 第 5 条、末节 ④（存量补采卡后端出，编排者批真调，本机经 cli-queue 交 ai.0 执行）；`reports/ROOT-1209/ROOT.md` P1/P2（:13-14）、r2.1 R1.1（:280）、r2.2① G1 新验收 7 与双层口径（:333、:346）、r2.3 G1（:383-388）；`reports/ROOT-1209/data-chain.md`:15,88。
- 代码基线：origin/main **e2fc16e4**（只读工作树 /workspace/wt-be-root1209）。行号相对 `src/backend/`，除非另注。
- 本卡只是卡：**后端没有执行任何真调、没有连生产库、没有改代码**。SQL 只在 box 临时库 `aia_root1209_be`（alembic 0058）上 EXPLAIN 并实跑。
- 已对照错题本：#1（同口径说法全文核对）、#3（无出处标「未验证」）、#5（出卡人不自验，读回由编排者/运维判）、#10（验收写成可执行断言）、只读 SQL 交付前须实跑（各段 EXPLAIN＋虚构夹具逻辑自测，见 §8）。

## 审批栏

| 项 | 状态 |
|---|---|
| 真调 | **编排者逐次批（未批）**：每个 tag（探针 1 个、688981 1 个、主清单每批 1 个）apply 前各批一次 |
| 执行人 | **ai.0 本机**（经 cli-queue） |
| 读回判定 | 编排者或运维（实现人不自验） |
| 四计数 SQL | 架构师（批 0 只读取证），本卡只引用位置（§5.3） |

## 1. 目标与范围

- 目标：把 2026-12-08、2026-12-09 两个交易日的沪深（SH/SZ）日线补到「上市池 − 停牌」。
  - 上市池＝multiday 缺格口径的当日上市沪深股票（`app/ingest/daily_bars_multiday.py:119-155`：type=stock、交易所＝代码后缀、上市/退市日、上市状态历史）。
  - 停牌＝库内当日 `adj_type='none'` 行 `is_suspended IS TRUE`（`app/marketdata/close_recon.py:39-40` 同口径）。**无行的停牌股事前识别不了**，补到后若上游返回停牌会落成停牌行（`app/ingest/daily_bars.py:188` 由 `sf` 判定）；这部分计入架构师四计数的「停牌」。
- 现状（本机已跑输出）：12-08 mairui 日线 438 行、12-09 1038 行（`reports/ROOT-1209/data-chain-sql.out.txt:6-8`）；常态约 5578（`reports/ROOT-1209/ROOT.md:13`）。
- **688981.SH 单列**：mairui 日线最新只到 12-07，12-08、12-09 都缺；12-09 有 1 次 ingest 请求 done（`data-chain.md:15,88`；out:205-206,221）。done 记录属于哪天、哪个接口未拆（ROOT.md:281），所以 688981 可能被 multiday 的「已尝试保护」挡住，要单独预览、单独审批。
- 不含：北交所、分钟线、行业资金流、复权；不含 DU-1a/1b/1c 代码改动；不含 partial 计划 reopen（归运维，裁定末节 3）。

## 2. 前置只读核查（只出计数）

SQL：`reports/G1-BACKFILL-1209/g1bf-precheck.sql`（5 段，每段各自 `BEGIN READ ONLY … ROLLBACK`，一段出错不连累后面）。不输出 owner、许可、回执、DSN。

| 段 | 内容 | 用途 |
|---|---|---|
| P0 | 12-08、12-09 日历 is_open | 两行且都 true 才继续；否则停，报编排者 |
| P1 | 每日：上市池 n_listed、终值 mairui 行 n_final_mairui、早到 mairui 行 n_early_mairui、停牌行 n_suspended_row、无行 n_no_row、仅可替换 tdx_local 行 n_replaceable_local_only、multiday 口径缺码 n_missing_multiday | 定补采规模与预计请求数（§3.4） |
| P2 | 688981.SH 两日各来源的行数、终值数、停牌行数 | 688981 单列基线 |
| P3 | 688981.SH 出站流水按 endpoint_key、状态、HTTP、麦蕊业务码、请求起止日（dedup_key 第 4/5 段）分组 | 判 688981 是「未发」还是「发了无行」（ROOT.md:281 的拆日期取证） |
| P4 | 两日出箱按 batch_kind、状态、错误码、是否已尝试、是否 multiday 分组 | 看旧停组页、已尝试页规模；预判 protected |

- 终值口径：`market.daily_bars` **没有 is_final 列**（`app/db/tables/market.py:366-392`），ROOT.md:333 的 `… AND is_final` 不能直接跑。本卡「终值」＝none 行且 `fetched_at ≥ 当日北京 17:10`（`app/marketdata/daily_finality.py:12,26-30`），与 DU-1b 编排者裁定的 17:10 兼容读侧一致（`reports/DU-1209/DU-1b-impl.md`:18）。
- 缺码口径＝multiday 自己的缺格判定：无 none 行，或只有可替换的 tdx_local 行（`app/ingest/daily_bars_multiday.py:126-129`；`app/marketdata/local_daily_reference.py:8-27`）。

名单导出（只读，生成 `--codes-file`）：`reports/G1-BACKFILL-1209/g1bf-codes.sql`。输出两列 `code, batch`：主清单按代码排序每 200 只一批 `C00, C01…`（先例 TB-09 S2 每批 200，`reports/RESUME-1208-STRAT-mairui-fullmarket-daily.md:39`）；688981.SH 单独标 `KCB-688981`，不进主清单。用 `psql -At -F $'\t'` 输出后按 batch 列切文件，每行一个代码（multiday 按行读，不去注释：`app/cli/daily_bars_multiday.py:47-51`）。

## 3. 执行步骤（只用现有 CLI）

### 3.1 命令与出处

入口：`python -m app.cli daily-bars-multiday`（`app/cli/__main__.py:35`）。在现役 ingest 运行环境中执行；进入方式由 ai.0 按既有维护入口，本卡不指定。

| 参数 | 必填 | 出处 | 本卡取值 |
|---|---|---|---|
| `--owner <uuid>` | 是 | `app/cli/daily_bars_multiday.py:21` | 既有日线回执绑定的 owner；由 ai.0 从既有获准维护记录取，不写进卡、不进日志 |
| `--start` / `--end` | 是 | :22-23 | `2026-12-08` / `2026-12-09` |
| `--codes-file <path>` | 是 | :24 | §2 名单导出切出的批次文件 |
| `--tag <tag>` | 是 | :25；格式 `app/ingest/daily_bars_multiday.py:56` | 每批一个新 tag：`G1BF-1209-P00`（探针）、`G1BF-1209-K`（688981）、`G1BF-1209-C00…`（主清单） |
| `--max-calls <n>` | 是 | :26；每 tag 上限 500 `app/ingest/daily_bars_multiday.py:43,58` | 探针 1；688981 ≤2；主清单每批 ≤200 |
| `--page-days <k>` | 否，默认 8 | :27-33；`app/ingest/daily_bars_multiday.py:40-42` | **1**（上游单次行数上限未验证，CLI 自打印 `provider_page_limit=未验证`，:80） |
| `--apply` | 否 | :34 | 只在编排者批准该 tag 后加 |
| `--recheck-settled-empty` / `--recheck-settled-503` | 否 | :36-39 | **不用** |

预览（不带 `--apply`）不登记出箱（登记只在 `apply and pages <= available`，`app/ingest/daily_bars_multiday.py:288-289`）。注意 CLI 用的是读写事务 `begin()`（`app/cli/daily_bars_multiday.py:56`），不是只读事务；预览路径有没有别的写入，未验证。

预览/apply 输出一行（:76-81）：`missing= estimated_pages= max_calls= remaining_calls= enqueued= protected= uncertain_days= page_days= provider_page_limit=未验证`，有额度/保护问题时再打一行 `limit_issue`（:82-84）。

### 3.2 步骤

0. **只读前置**：ai.0 跑 `g1bf-precheck.sql` 与 `g1bf-codes.sql`，把计数和批次文件交编排者。
1. **停止信号检查（每个 tag 预览前、apply 前各一次）**：只看文件在不在，不读内容：
   - STOP 文件 `src/backend/probes/results/STOP`（`app/ingest/daily_lists.py:45`）
   - 列举 HALT `/run/aia/state/halt/mairui-daily.HALTED`（`app/ingest/daily_lists.py:46`）
   - 日线 HALT `/run/aia/state/halt/mairui-daily-bars.HALTED`、例行 HALT `/run/aia/state/halt/mairui-daily-bars-routine.HALTED`（`app/ingest/daily_bars.py:62-63`）
   - 采集暂停键 `ingest:paused`（`config/ingest.yaml:23`）
   任一存在 → 不预览、不 apply，报编排者。**HALT 永不自动清**（ROOT.md:61）。
2. **时间窗检查（北京时间）**：
   - apply 在北京 22:45（含）以后被拒 `daily_bars_batch_expired`（`app/ingest/daily_bars_multiday.py:221-222`；`app/ingest/daily_bars_plan.py:22-29`）。
   - 已登记的 backfill 页在开市日北京 09:30–11:30、13:00–14:57、17:00–17:45 延后发送（`app/ingest/daily_bars_schedule.py:31-34`）。
   - 建议执行窗：北京 00:00–09:30 或 17:45–22:45（建议值，未验证最优）。
3. **探针 P00**（1 只 × 1 日）：从主清单 C00 取第 1 只，单日文件；`--start 2026-12-08 --end 2026-12-08 --page-days 1 --max-calls 1 --tag G1BF-1209-P00`。
   - 预览 → 预览须 `missing=1 estimated_pages=1 protected=0` 且无 limit_issue → **编排者批** → 同参数加 `--apply` → 等该页终态 → 跑读回（§5）。
   - 作用：确认 multiday 通道在 12-08 这天能落库，先花 1 次请求。
4. **688981.SH 单列 K**：文件只含 `688981.SH`；`--start 2026-12-08 --end 2026-12-09 --page-days 1 --max-calls 2 --tag G1BF-1209-K`。
   - 预览：若 `protected>0` 或出现 `daily_bars_prior_reservation` / `daily_bars_unverified_attempt`（`app/ingest/daily_bars_multiday.py:296-300`）→ **不 apply**，把预览输出和 P2/P3 计数报编排者裁定（这正是「发了无行 / 结果不明」要分的情形）。
   - 预览正常 → **编排者批** → apply → 读回。
5. **主清单分批 C00、C01…**：每批 ≤200 只；`--start 2026-12-08 --end 2026-12-09 --page-days 1 --max-calls 200 --tag G1BF-1209-Cxx`。
   - 每批：步骤 1、2 检查 → 预览 → 记录预览行 → **编排者批该 tag** → apply → 等本批出箱全部终态（读回 R1 无 pending/running）→ 读回 §5 → 再下一批。先例做法同 TB-09 S2（`reports/T-A1208-AUTO-BACKFILL-inputs/TB-09-19-20-21-cards.md:38-40`）。
   - 预览 `protected>0`：这些码本批不会登记；记下数量，不换 recheck 开关，交编排者。
6. 全部批次结束后做总结读回（§5.1、§5.2）。

### 3.3 登记后谁发送

multiday 只登记出箱（`batch_kind="backfill"`，`app/ingest/daily_bars_multiday.py:289-295`），由现役 ingest 消费者按 `created_at, batch_seq, id` 取件发送（`app/ingest/daily_bars_consumer.py:1801`）。multiday 页在 STOP/HALT/暂停、或当日有例行 daily 在途、或出口有更高优先级待处理时让行（`app/ingest/daily_bars_multiday.py:68-96`；consumer :512）。不另起发送进程，不改开关。

### 3.4 预计请求数与额度影响

- 请求粒度：multiday 一项＝一只 × 一段连续缺日，按 `--page-days` 切页，每页 1 次 HTTP，路径 `/hsstock/history/{code}/d/n/?st=…&et=…`（`app/ingest/daily_bars.py:116-123,170-172`；`app/ingest/daily_bars_multiday.py:284-295`）。
- 本卡 `--page-days 1`：**预计请求数 ＝ P1 两日 `n_missing_multiday` 之和 − 被保护数**（被保护数以各批预览 `protected` 为准）。
- 参考上限（未扣停牌与保护）：按 out:6-8 的 438/1038 行与常态约 5578，缺额约 (5578−438)+(5578−1038) ≈ 9680 次；常态数是否含北交所未拆，**未验证**。以 P1 实数为准。
- 耗时：12-09 两组共 1000 页用 79 分钟 ≈ 12.7 页/分（ROOT.md:346 引 ROOT-REDTEAM-INDEP-1209.md:38，单日一例，未验证稳定）。按此速率 9680 页约 12.7 小时，**未验证**；且要扣掉 §3.2 步骤 2 的延后窗。
- 额度：每证书令牌桶默认 3000 次/分钟、共享滚动 60 秒 5000、历史首档 3000（`config/ingest.yaml:6,36-37`）；backfill 批上限常量 2000（`app/ingest/daily_bars.py:58`）。当前许可的当日实际剩余额度**未验证**，由编排者批每个 tag 时掌握。
- 每 tag 上限 500 次（`app/ingest/daily_bars_multiday.py:43`），本卡每批 ≤200，不触顶。

## 4. 停止条件

1. 麦蕊返回 **STOP、103 或 429**：立即停止，触发请求不重试（TEAM-RULES 二）。读回见 `g1bf-readback.sql` R2/R3（HTTP 429、业务码 103）。
2. 出现 STOP 文件或任一 HALT 文件、采集暂停键：停止后续登记；**不清闩**。
3. 任一页 `uncertain_network_result`（结果不明）或页终态 failed 且非「上游返回空」：**停止后续批次**，报编排者（结果不明一律走人工，TEAM-RULES 二）。同一 tag 内已登记未发页是否继续由消费者既有门禁决定，本卡不干预。
4. 预览出现 `daily_bars_multiday_tag_stopped`、`daily_bars_budget_mismatch`、`data_licence_unavailable`、`daily_bars_http_budget_unset`、`daily_bars_source_disabled`、`daily_bars_batch_expired`：不 apply，报编排者。
5. **重试次数：0**。本卡任何失败都不自动重试、不换 tag 重登同一码；续做须编排者对该 tag 重新批。
6. 北京时间到 22:45：不再 apply 新批次。

## 5. 读回验收

### 5.1 库内计数（只读）
重跑 `g1bf-precheck.sql` P1、P2。对 D∈{2026-12-08, 2026-12-09}，断言：

- **A1（全池）**：`n_final_mairui(D) + n_suspended_row(D) ≥ n_listed(D)`；不满足时差额须全部能由架构师四计数中的「停牌（无行）」＋「结果不明」＋「发了无行」解释，否则不通过。
- **A2（688981 单列）**：P2 中 688981.SH 在 D 有 none 行且（终值 ≥1 或停牌行 ≥1）；或 P3/预览证明它被保护、属四计数某一类并写明。
- **A3（早到不算齐）**：`n_early_mairui` 不计入 A1 左边（17:10 前到的行待核，DU-1b 裁定）。

对应 ROOT.md:346 新验收 7 双层口径：本卡是存量补数，只对「全池」层做事后读回；「自选∪持仓当日 18:00 前」层属队首（DU-1b 队首 PR），不在本卡验收。时间口径「次日北京 03:00 前」对存量补采是否适用由编排者定（未验证）。

### 5.2 本批读回与个股页 GET
- 每批：`reports/G1-BACKFILL-1209/g1bf-readback.sql`（`-v tag=<本批 tag>`）
  - R1 本批出箱按状态/错误码计数，及账本 reserved/settled/missing 合计。断言：无 pending/running；`sum_reserved = 本批预览 estimated_pages`（不等即报）；failed 逐项列错误码。
  - R2 本批关联出站流水按状态、HTTP、业务码计数。断言：**HTTP 429 ＝ 0 且业务码 103 ＝ 0**。
  - R3 近两北京日出站流水中 429/103/101/102 计数。断言：0。
- 个股页 GET 样例（只读，编排者或运维执行）：
  `GET /api/v1/securities/{采样码}/bars?freq=d&adjust=none&from=2026-12-08&to=2026-12-09`
  （前缀 `app/config.py:478`；路由 `app/api/v1/securities.py:13,56`；参数 `app/marketdata/bars_read.py:109,124-125`）。
  断言：`items` 中 `t` 含 2026-12-08 与 2026-12-09 两根，且两根 `is_final=true`（响应字段 `app/marketdata/bars_read.py:31,40`）；停牌股允许无根但须在四计数「停牌」中。
  采样：688981.SH（单列必采）＋各批中至少 1 只；抽样规则按 ROOT.md:326（不写死单一代码）。

### 5.3 四计数（停牌／未发／结果不明／发了无行）
- 归架构师随批 0 写 BEGIN READ ONLY SQL，编排者本机跑（`tasks/ROOT-r2-RULING-1209.md` 末节 3）。**待接入位置**：本节，架构师 SQL 出来后把路径填在这里；本卡不另写四计数 SQL、不加接口字段。
- 本卡能提供的输入：P3（688981 出站流水按请求起止日拆）、P4（出箱已尝试/未尝试）、各批预览 `protected`/`uncertain_days`。

## 6. 回退

- 本卡所有动作只**追加**：登记出箱意图、上游返回后 upsert 日线行。**不删除任何数据**，本卡不含任何删除语句。
- 停止方式：不再 apply 下一批；已登记未发页由既有 STOP/HALT/暂停门禁挡住（consumer :490-512），是否需要人工处置未发页由编排者定。
- 已入库的补采行保留；若发现错行，另开单处理，不在本卡回退。

## 7. 未验证项

1. 上游单次响应行数上限（CLI 自标 `provider_page_limit=未验证`）；本卡取 `--page-days 1` 规避。
2. 当前许可当日剩余额度。
3. 发送速率 12.7 页/分只有单日一例。
4. 常态约 5578 是否含北交所。
5. 12-08、12-09 的停牌只数（库内停牌行数以 P1 为准；无行停牌未知）。
6. 688981.SH 的 done 请求属于哪天、哪个接口（P3 拆）。
7. multiday 预览用读写事务，预览路径有无写入。
8. 建议执行窗是否最优。
9. 「次日北京 03:00 前」是否适用于存量补采。
10. 容器/运行环境内 STOP 文件的实际路径（代码相对路径 `src/backend/probes/results/STOP`）。

## 8. SQL 自测记录（box 临时库 aia_root1209_be，alembic 0058）

- `g1bf-precheck.sql`：5 段 EXPLAIN 全过（`g1bf-explain.out.txt`），实跑 rc=0（空库 0 行，`g1bf-precheck.testdb.out.txt`）。
- `g1bf-codes.sql`：EXPLAIN 过（`g1bf-codes-explain.out.txt`），实跑 rc=0。
- `g1bf-readback.sql`：3 段 EXPLAIN 全过（`g1bf-readback-explain.out.txt`），实跑 rc=0。
- 虚构夹具逻辑自测（`g1bf-fixture.sql`，只用 999991–999995＋虚构 688981.SH，事务内插入、末尾 ROLLBACK，事后 securities 计数 0）：`g1bf-fixture.out.txt`。
  - 设计：999991 两日终值；999992 只 12-08 终值；999993 12-08 停牌行、12-09 早到；999994 两日无行；999995 12-09 可替换 tdx_local；688981 两日无行。
  - 结果：P1 12-08 listed 6 / 终值 2 / 停牌行 1 / 无行 3 / 缺码 3；12-09 listed 6 / 终值 1 / 早到 1 / 无行 3 / 可替换 1 / 缺码 4。名单：999992、999994、999995 → C00；688981.SH → KCB-688981。与设计一致。
  - 夹具第一次跑时，被引入文件里的 `ROLLBACK` 把外层夹具事务提前回滚，结果为空；改为保存点后重跑得到上列结果。

## 9. Codex
- 未用 Codex：本卡是执行卡与只读 SQL，内容要逐条对代码行号核出处，由后端直接写并在临时库实跑核对，交给 Codex 反而多一轮审核。
