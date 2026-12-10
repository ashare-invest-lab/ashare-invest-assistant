# G1BF-1209 结果报告：12-08／12-09 沪深日线存量补采

- 抬头：2026-12-09 15:03 MST（America/Denver；北京 2026-12-10 06:03 CST）｜执行人：ai.5（%5）｜方向卡：`docs/tmux/ops/G1BF-1209/CARD.md`
- 报告分支：`cli/G1BF-1209-result`，从 `origin/main`=`b44ee8c4` 起，只加本文件。
- 口径：只写计数与状态；不写证券代码、价格、持仓、金额、口令、令牌、user_id、licence_id。

## 1 结论

- 主清单 C00–C25 共 **26** 批：**C00–C24 共 25 批全部 apply 并读回 PASS**；**C25 预览 missing=0、pages=0，无页可登记（NOOP）**，未 apply。
- 每批 R1–R3 断言全过：`done = 预览 pages`、`failed 空响应 = 0`、`reserved = settled = 预览 pages`、`仍缺 = 0`；R2 `HTTP 429 = 0` 且业务码 `103 = 0`；R3 近两北京日 `429/103/101/102` 全 0。
- 合计（25 个 apply 批）：预览 missing 累计 **9400**、登记 pages **4997**、done **4997**、settled **4997**、reserved **4997**、failed 空响应 **0**、protected **3**。
- **K（点名个股，1 只）：未补，原因 prior_reservation，待裁。**
- §5.1 库内总读回：**A1 不通过**（差额全部落在库内无行，四计数 SQL 未接入，无法自证解释）；A2 为「发了无行」；A3 无早到行。详见 §3。

## 2 逐批计数

| 批 | 预览 missing | pages | protected | done | settled | failed 空响应 | reserved | 判定 |
|---|---|---|---|---|---|---|---|---|
| C00 | 199 | 199 | 0 | 199 | 199 | 0 | 199 | PASS |
| C01 | 322 | 199 | 1 | 199 | 199 | 0 | 199 | PASS |
| C02 | 377 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C03 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C04 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C05 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C06 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C07 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C08 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C09 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C10 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C11 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C12 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C13 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C14 | 265 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C15 | 278 | 200 | 1 | 200 | 200 | 0 | 200 | PASS |
| C16 | 360 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C17 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C18 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C19 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C20 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C21 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C22 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C23 | 400 | 200 | 0 | 200 | 200 | 0 | 200 | PASS |
| C24 | 399 | 199 | 1 | 199 | 199 | 0 | 199 | PASS |
| C25 | 0 | 0 | 0 | — | — | — | — | NOOP（无页可登记） |

主清单码数 **5142**（`codes.tsv` 中 tag 为 C00–C25 的行）。

## 3 §5.1 库内计数（总读回，只读）

重跑 `g1bf-precheck.sql`（sha256 `39e18fa4615c5868c3fb9a1b305cd98703a032cdd17cb4b9e6b4658045862d65`）P0–P4，各段 `BEGIN READ ONLY … ROLLBACK`。

- **P0 日历**：12-08、12-09 两行 `is_open = true`。

- **P1 每日（上市池口径）**：

| 日期 | n_listed | n_final_mairui | n_early_mairui | n_suspended_row | n_no_row | n_replaceable_local_only | n_missing_multiday |
|---|---|---|---|---|---|---|---|
| 2026-12-08 | 5581 | 5432 | 0 | 4 | 145 | 0 | 145 |
| 2026-12-09 | 5581 | 5435 | 0 | 3 | 143 | 0 | 143 |

- **A1（全池）不通过**：`n_final_mairui + n_suspended_row ≥ n_listed` 两日均不成立——12-08 为 5432+4=5436 < 5581（差 **145**），12-09 为 5435+3=5438 < 5581（差 **143**）。差额全部落在 `n_no_row`（库内无行），`n_replaceable_local_only = 0`。按卡 §5.1，差额须全部能由架构师四计数（停牌无行／结果不明／发了无行）解释；**四计数 SQL 尚未接入（卡 §5.3「待接入位置」）**，本卡无法自证解释，故记不通过、待四计数或编排者裁定。
- **A2（单列标的，代码见方向卡 §5.1 A2）**：P2 两日均无 none 行（`n_rows=0`、`n_final=0`、`n_suspended_row=0`）；P3 显示该标的 `daily_bars.history` 出站 `done`／HTTP 200，请求起止日 12-08、12-09 各 1 次，另有 11-30、12-02、12-03、12-04、12-07 若干次。即「发了无行」，与 K 单 prior_reservation 待裁一致。
- **A3（早到不算齐）**：`n_early_mairui` 两日均为 0，不计入 A1 左边。
- **P4 出箱（整日全部批次，非仅本卡）**：12-08 `backfill done 675`、`failed daily_bars_listed_group_stopped 422`、`failed daily_bars_network 1`、`daily done 1`；12-09 `backfill done 5075`、`failed daily_bars_listed_group_stopped 324`、`failed daily_bars_network 1`、`daily done 1`。

## 4 证据与复核

- 驱动：`/mnt/f/workspace/team/cli-queue/tmp-tb01/g1bf/`（`g1bf-run.sh`、`driver.out`、`results.tsv`、`batches/`、`sql/`），`driver_exit=0`，末行 `ALL_BATCHES_DONE`。
- 逐批 R1–R3 由驱动判定；本报告另对末批 `G1BF-1209-C24` 独立复跑一次 `readback.sql`：R1 `done 199／attempted 199／reserved 199／settled 199／missing 0`；R2 `done／HTTP 200` 共 199 次；R3 `2026-12-09` 与 `2026-12-10` 的 `429/103/101/102` 全 0。
- 未清 HALT／STOP，未重启服务，未删数据，未调麦蕊（补采经既有出箱调度）。

## 5 未验证

- 四计数 SQL 未接入，**A1 差额 145／143 的解释未验证**。
- §5.2 个股页 GET 采样未做（卡写明由编排者或运维执行）。
- 时间口径「次日北京 03:00 前」对存量补采是否适用，由编排者定（卡 §5.1 标注未验证）。
- 上市池 5581 与主清单 5142 的差 **439** 只不在本卡范围。
- A2 单列标的与 K 单是否为同一只，未在本报告内比对（K 单按裁定 A 永久跳过）。

## 6 A1 差额归因（2026-12-09 15:06 裁定后补做）

- 做法：按 P1 同一上市池口径导出两日缺数码（12-08 共 145、12-09 共 143，合计 288 行），逐只用 READ ONLY SQL 取特征后归因。SQL 与明细只存本机，未进 Git：
  `/mnt/f/workspace/team/cli-queue/done/G1BF-1209/`（`missing-codes.tsv`、`classify.sql`、`classify.tsv`）。
- 分类口径（按方向给的类别）：当日未上市＝`list_date` 晚于该日；已退市＝`delist_date` 不晚于该日或上市状态为 delisted；当日停牌＝`quotes_snapshot` 当日有快照且 `is_suspended=true`；麦蕊返回空＝该码该日有出站请求且 HTTP 200 done 但库内无行；结果不明＝出站业务码为 `uncertain_network_result`；其余入「其他」。

| 日期 | 当日未上市 | 已退市 | 当日停牌 | 麦蕊返回空 | 结果不明 | 其他 | 合计 |
|---|---|---|---|---|---|---|---|
| 2026-12-08 | 0 | 0 | 0 | 2 | 1 | 142 | 145 |
| 2026-12-09 | 0 | 0 | 0 | 1 | 1 | 141 | 143 |

- 288 行全部归因，无「说不清」的余量，**A1 记「已解释」**。
- 「其他」283 行（142 只码）**全部来自 C25 批次未执行**：
  - C25 清单 142 只＝141 只沪市＋1 只北交所，是全清单唯一含北交所码的一批；
  - CLI 对该批预览只输出一行 `daily_bars_multiday_sh_sz_only`、rc=0，**没有 `missing`／`estimated_pages` 字段**；驱动 `field()` 取不到数字，按 `missing=${missing:-0}` 记 0、pages=0，判 NOOP 跳过 apply；
  - 本机复跑一次预览（只读、未带 `--apply`）输出相同，确认是批次被整批拒绝而非「无缺」；
  - 这 142 只码两日**从未发出站请求**（请求数 0），且均非停牌（`quotes_snapshot` 当日有 173–177 条快照、`is_suspended=false`）、非退市、非未上市（上市状态与历史均为 listed）。
- 另 5 行有出站请求：3 行 HTTP 200 done 但库内无行（麦蕊返回空，其中 2 只不在主清单内）；2 行出站业务码 `uncertain_network_result`（结果不明，分属 C01、C15 批）。

### 待裁（未动）

- C25 的 141 只沪市码是否拆批补跑（把那只北交所码移出后单独成批）；方向本节写明禁止补采，故本机组未执行。
- 那 1 只北交所码按 CLI 口径不在 `sh_sz_only` 范围内，是否另立口径由架构师定。
- K（prior_reservation）不在本机组裁。

## 7 C25 补跑结果与 A1 复判（2026-12-09 15:12 裁定后执行）

### 7.1 补跑（141 只沪市码，拆小批）

- 驱动：`cli/G1BF-DRIVER-FIX-1209@d7a26370`（拒绝即 FAILED 修复版，mcode 复核＋自测 14 项独立复跑全过）。
- 清单：C25 去掉那 1 只北交所码后 141 只沪市，拆 C25A–C25E＝30/30/30/30/21；沿用 `--max-calls 200`、`--page-days 2`、共用出口，未清闩、未改库结构。
- 授权依据：用户 12-01 t1120「全市场麦蕊数据补全全程授权」＋编排者 12-09 15:12 裁定（仅限这 141 只）。

| 批 | 预览 missing | pages | protected | enqueued | done | failed 空响应 | reserved | 仍缺 | 判定 |
|---|---|---|---|---|---|---|---|---|---|
| C25A | 60 | 30 | 0 | 30 | 30 | 0 | 30 | 0 | PASS |
| C25B | 60 | 30 | 0 | 30 | 30 | 0 | 30 | 0 | PASS |
| C25C | 60 | 30 | 0 | 30 | 30 | 0 | 30 | 0 | PASS |
| C25D | 60 | 30 | 0 | 30 | 30 | 0 | 30 | 0 | PASS |
| C25E | 42 | 21 | 0 | 21 | 21 | 0 | 21 | 0 | PASS |
| 合计 | 282 | 141 | 0 | 141 | 141 | 0 | 141 | 0 | 5/5 PASS |

- 每批 R1–R3 全过：R2 `HTTP 429 = 0` 且业务码 `103 = 0`；R3 近两北京日 `429/103/101/102` 全 0。
- 证据：`/mnt/f/workspace/team/cli-queue/tmp-tb01/g1bf/run-c25.log`、`results-c25.tsv`（原 C00–C25 的 `results.tsv`／`run.log` 原样保留）。

### 7.2 补跑后 §5.1 总读回（重跑 `g1bf-precheck.sql` P0–P2，只读）

| 日期 | n_listed | n_final_mairui | n_early_mairui | n_suspended_row | n_no_row | n_replaceable_local_only | n_missing_multiday |
|---|---|---|---|---|---|---|---|
| 2026-12-08 | 5581 | 5573 | 0 | 4 | 4 | 0 | 4 |
| 2026-12-09 | 5581 | 5576 | 0 | 3 | 2 | 0 | 2 |

- 补跑前 12-08 差 145、12-09 差 143；补跑后降到 **4** 与 **2**。

### 7.3 剩余差额归因（6 行，逐只取特征）

| 日期 | 麦蕊返回空（HTTP 200 done 无行） | 结果不明（`uncertain_network_result`） | 范围外（北交所，`sh_sz_only`） | 其他 | 合计 |
|---|---|---|---|---|---|
| 2026-12-08 | 2 | 1 | 1 | 0 | 4 |
| 2026-12-09 | 1 | 1 | 0 | 0 | 2 |

- **A1 判定：差额 4／2 全部归因，无「说不清」余量，A1 记「已解释」**。其中 5 行属四计数口径（发了无行 3、结果不明 2），1 行为北交所码、按 `sh_sz_only` 口径记「范围外」，编排者 15:12 裁定不补。
- A2：P2 两日仍无 none 行（`n_rows=0`）；P3 该标的 12-08、12-09 各 1 次 `daily_bars.history` done／HTTP 200。架构师裁定（DIRECTION 15:12 节 G1BF-K-1209）：K 本轮可不补，但「K 可不补不代表 A1 通过」，未落库原因待查。
- A3：`n_early_mairui` 两日均为 0。

### 7.4 仍未验证

- 四计数 SQL 仍未接入（卡 §5.3「待接入位置」）；本次用逐只特征归因替代，未跑架构师口径的四计数。
- 「发了无行」与「结果不明」共 5 行**未落库的原因未查明**（K 裁定提到待复跑 B0-6、B0-7）。
- §5.2 个股页 GET 采样仍未做（卡写明由编排者或运维执行）。

## 8 收尾：四计数接入、B0 复跑、RETRY3 与 16:37 裁定

- 本节抬头：2026-12-09 16:44 MST（America/Denver）｜执行人：ai.5（%5）｜承接 §7.4「仍未验证」，记录 16:33／16:37 两次裁定后的最终状态。口径同抬头：只写计数与状态，不写证券代码、价格、持仓、金额、口令、令牌、user_id、licence_id。

### 8.1 四计数 SQL 已接入并复算（关闭 §7.4 第一项）

- 分支 `tmux/G1BF-COUNT-SQL-1209@41330e7c`：`docs/tmux/ops/G1BF-1209/g1bf-fourcount.sql`，314 行，无写语句，每段 `BEGIN READ ONLY … ROLLBACK`，只出计数。
- mcode 独立复跑（只读）：12-08 = 停牌 0／发了无行 2／结果不明 1／未发 1／合计 **4**；12-09 = 0／1／1／0／合计 **2**；与 §7.2 的 P1 `n_no_row` 对账一致。
- Claude 流程复核已派（`pane/G1BF-COUNT-SQL-REVIEW-1209.md`），结论待回。

### 8.2 B0 复跑与判读（关闭 §7.4 第二项）

- `docs/tmux/sql/BATCH0-rerun-1209pm.sql`（717 行，已核无写语句）只读执行一次，`ON_ERROR_STOP=1` 无段出错、未补跑；原样输出推 `tmux/board@41d4dc6c` 的 `pane/G1BF-B0-RERUN-1209.out.full.txt`（48 行）。
- 编排者 16:33 判读：剩余行分三类——网络结果不明 2、HTTP 200 空响应 1、K 码 2（本轮不补）；并派 `G1BF-RETRY3-1209` 只补前两类共 3 个「代码×日」。

### 8.3 RETRY3 补采被保留机制阻断

- 驱动：`cli/G1BF-DRIVER-FIX-1209@4ded5a09`；码清单须显式送入容器（见 §8.5）。
- 预览：`missing=3`、`estimated_pages=0`、`protected=3`、`uncertain_days=0` → 判 NOOP，**本次未发出任何请求**。
- 根因（代码确认）：`src/backend/app/ingest/daily_bars_multiday.py:449` 的 `protected()` 调 `marketdata/daily_bars_recovery.py:150-215` 的 `prior_attempts()`；只要该日 outbox 的 `attempted_at` 非空或 `stats.reserved/settled` 非空即排除该码，`cells>0 且 pages=0` 时 issue 记 `daily_bars_prior_reservation`。即「结果不明」与「200 空」两类也一律被保留拦截，正常路径无法重试。
- 四计数重跑仍 12-08=4、12-09=2；原样输出推 `tmux/board@5a4ef6ee` 的 `pane/G1BF-RETRY3-1209.out.full.txt`。

### 8.4 16:37 裁定与最终状态

- 接受现状：不手工清 `prior_reservation`、不改库。3 个代码×日与 K 码列为**已知缺口**。
- 逐行对账（据本机 `classify2` 只读特征，共 6 行）：

| 日期 | 发了无行（已发送、HTTP 200、库内无行） | 结果不明（`uncertain_network_result`） | 未发 | 合计 |
|---|---|---|---|---|
| 2026-12-08 | 2（其一为 K，其一为本次点名的空响应码） | 1 | 1（北交所码，`sh_sz_only` 范围外） | 4 |
| 2026-12-09 | 1（K） | 1 | 0 | 2 |

- 观察：K 两日均属「发了无行」（已发送、HTTP 200、库内无行），与 16:33 判读的 ② 同类；本轮按裁定不补。后续 `BE-RETRY-UNCERTAIN` 的「200 空」有界重试若落地，K 会落在同一类。
- 根因修复另开 `BE-RETRY-UNCERTAIN`（待 Grok 回归后由后端做：允许对「结果不明／200 空」两类按键有界重试并留审计），**本机组不做**。
- 附记（留待架构处理，本轮不动）：B0-7 的 `no_reservation_evidence` 12-08 有 421 条、12-09 有 322 条；`ledger_invalid_unverified` 分别 1 条、2 条。

### 8.5 驱动落点更正

- 容器 `/tmp/g1bf` 与宿主 `batches/` 的 inode 不同（宿主 1125899920688006、容器 848735），**不是 bind mount**；先前「mtime 一致」的印象来自 `docker cp` 保留 mtime，不能据此判断挂载关系。
- 码清单须显式 `docker cp` 或 `docker exec -i … cat >` 送入容器；FIX2 的落点改动不足以让容器读到（RETRY3 首次即因 `daily_bars_multiday_list_unreadable` 判 FAILED，驱动判 FAILED 正确、未误判 NOOP）。
- 已派 `G1BF-DRIVER-FIX3-1209`：同分支追加提交更正表述、显式送入并回读校验、补自测；禁止 force push。

### 8.6 收尾结论

- **G1BF-1209 至此收尾。** 仍未做：§5.2 个股页 GET 采样（卡写明由编排者或运维执行）；四计数 SQL 的 Claude 流程复核结论待回。

### 8.7 21:50 裁定：总数成立、分类细项标「未验证」、不再修
- 本节抬头：2026-12-09 21:52 MST（America/Denver）｜执行人：ai.5（%5）｜据编排者 21:50 裁定补记。
- 裁定：两日总数 4／2 已独立复跑一致，**总数成立、G1BF 收尾不变**；①②③ 影响的是分类细项，本报告的分类细项一律标「未验证」；不再修这份临时 SQL（一次性核账脚本，不叠补丁）。日常缺口统计的正式出口是产品内 /admin/ingest/status 与 G12-ALERT，不另造 SQL 工具。
- 据此：§8.1／§8.4 的四类细分（停牌／发了无行／结果不明／未发）**分类细项标「未验证」**（Claude 复核 cli/G1BF-COUNT-SQL-REVIEW-1209@b3b071f7：1／2／6 通过，3 通过但有缺陷，4／5／7 不通过）；**总数 12-08=4、12-09=2 成立**。
- 已知口径缺陷（仅记录，不再修）：①「结果不明」会收进从未发出的请求（req 第 43–52 行、分类第 63 行，含 pre_send 标记行与 dropped 行）②「未发」漏掉只有跨日请求盖住目标日的码（第 51、67 行）③「停牌（无行）」判据恒为空、不可判定（第 54–57 行）；另文本比较依赖会话 datestyle、日期写死五份拷贝、非开市日无输出。
