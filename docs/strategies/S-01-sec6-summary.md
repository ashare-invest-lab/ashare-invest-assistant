# S-01 §6 测试交接摘要

> 非正式、可行性干跑、不含有效性结论、策略未启用、lifecycle draft、不产生对外候选信号。
>
> **存在幸存者偏差。** 本文容量分母（5,251 → 可回放 5,175）取自当前 `vipdoc` 仍有日线的幸存股，不是历史股票池：2022-01 至 2026-11-10 终止上市的 192 只，11-10 的 `hsjday.zip` 全部保留，当前 `vipdoc` 仅剩 26 只。因此任何计数都不能当作历史回放或有效性的分母。

## 1. 来源与版本

- 原文为 `/workspace/team/reports/G-STRAT-REPLAY-scope.md` §6（2026-12-01 北京时间，含 t903/t905 追加）。
- S-01 v4 卡为 `docs/strategies/cards/st_pullback_ma.md`，blob `15fc9a02d3005ad6f48ba091da9df3dd5673f1ec`。夹具干跑基线为 `fa661a83`；本文提交基线为 `origin/main` `b34e0cfb`，卡 blob 未变，成员在 `b34e0cfb` 检出上复跑夹具输出哈希不变。
- 开市日使用 `config/trading_calendar.json@fa661a83`（blob `54aca07f`）。本机核对脚本内嵌 2026-08-03 至 12-01 的 `OPEN`。
- 本机核对脚本 `t903/t903_probe.py` 的 SHA-256 为 `670d58e2be4f0a868f8a2c3f9959c04682e0815a08f9ec7bb7f416ffd0eabaa4`。

## 2. 原料漏斗

日期均为 2026 年、北京时间。有效 K 要求该日有记录，`min(O,H,L,C) > 0`、`amount > 0`、`volume > 0`、`L ≤ min(O,C)`、`H ≥ max(O,C)`。正价正量仅作非停牌近似。

| 计数 | 判定式（逐步取上一行通过者） | 日期 | 数据版本 |
| ---: | --- | --- | --- |
| 5,251 | 枚举 `vipdoc` 的 sh/sz 两个 `lday` 目录，按 `.day` 后缀和文件名开头筛选。sh 前缀为 600/601/603/605/688/689，sz 为 000/001/002/003/300/301/302。统计文件数。 | 12-01 约 22:0x | 当前目录，通达信每日改写 |
| 5,208 | 窗口五个开市日每天都有有效 K。 | 11-23 至 11-27 | 同上 |
| 5,190 | 从 `OPEN[首窗日索引 − 24]` 至窗口末日，29 个开市日逐日都有有效 K。每个窗口日含当日严格连续 25 根。 | 10-20 至 11-27（含首尾） | 当前日线及内嵌开市日历 |
| 5,190 | 沪深类别 1 事件以代码、除权日为键，同键取最后读入的记录。对 `10-20 < ex_date ≤ 11-27` 的事件，要求除权日在 `OPEN` 中、前一开市日有收盘记录，且 `(前收 − 每股派息 + 配股价 × 配股比例) / (1 + 送转比例 + 配股比例) > 0`。共 280 条，全部可算。无区间事件的文件通过。 | (10-20, 11-27] | 当前 `hq_cache/gbbq`，12-01 15:54 版 |
| 5,175 | 有上市历史记录，取该代码最早 `valid_from`。早于 08-03 直接通过。否则该日须在 `OPEN` 中，且 `首窗日索引 − valid_from 索引 + 1 ≥ 60`（最晚 08-24）。脚本未查 `delisting_period` 或窗口时点上市状态。 | 以 11-23 为年龄截点 | T-R65 `listing_history.csv`，11-10 生成 |
| 4,987 | 代码在 `st_history.csv` 任一记录出现，且未命中 11-10 ST 集合。该集合要求 `is_st` 转小写为 `true` 或 `1`，且 `valid_from ≤ 11-10`，`valid_to` 为空或 `≥ 11-10`。减少的 188 只合计为命中 ST 或无记录，两者未分拆。 | 按 11-10 过滤。外推至 11-23 至 11-27 为**未验证**假设 | T-R65 `st_history.csv`，11-11 生成，覆盖至 11-10 |

宽松参照从窗口五日均有效的 5,208 份中另计。只数日期早于 11-23 的有效 K，无连续性或开市日历过滤，≥25 根为 5,205、≥65 根为 5,187，与编排者实测一致。

## 3. 分母与存活偏差

- 容量分母是当前 `vipdoc` 幸存者目录的 5,251 份。T-R65 `termination_list.csv` 中 2022-01 至 2026-11-10 的 192 只终止上市证券，当前仅 26 只留有日线，11-10 `hsjday.zip` 则保留 192/192。11-10 之后的退市无名单覆盖，未验证。
- 截至 11-10 的类别 1 事件中，当前 gbbq 较 11-10 `gbbq.zip` 少 797 个代码、5,469 条事件，按脚本前缀口径其中 A 股 318 个代码（§6 引用 `t903_gbbq_diff.py`）。缺失代码均无当前日线，因此这批缺失不影响 N 内成员因子，但会给历史股票池回放带来存活偏差。同键事件数值变化为 0。
- N=5,175 只表示当前目录内过价量、预热、权息和上市年龄检查的原料容量。历史股票池须保留退市证券并配对相应版本的日线和权息。N 和外推 ST 后的 4,987 均不可作有效性分母。

## 4. 两次哈希的覆盖

**夹具干跑 stdout JSON**（`dryrun/run_s01_fixtures.py`）

- SHA-256 `c2dc4e0b79ed028efa82c44d2ce37985a4737aadccd7d021271219742039ae15`。顶层为 `card`、`configuration_sha256`、`fixtures`、`omitted_result_fields`（空列表）。`card` 含 `path`、`key`、`version_no`、`git_blob`。配置项记录 `docs/strategies/feature_spec.md` 与 `config/market_rules.yaml` 的 SHA-256。
- 每个夹具含 `expect` 和 `result`。后者是完整的 `FixtureRun`，字段为 `action`、`applicability`、`fixture_id`、`inputs_missing`、`lot_rule`、`mismatches`、`passed`、`reason_codes`、`reason_details`、`rule_ids_passed`、`rule_traces`、`state`。完整夹具输入序列由卡 blob 间接锁定，校验不符即中止。JSON 中的 `rule_traces.input_values` 记录部分输入。
- 覆盖规则层候选信号状态、动作与原因码。S01-FX5 的 `LIMIT_LOCKED`、S01-FX6 的 `SUSPENDED`、S01-FX7 的 `T1_NOT_SELLABLE` 由 `run_fixtures` 调用的 `calculate` 生成。
- 未覆盖真实行情、点时转换 `prepare`、执行层 `assess`、归档、成交价格或数量。印花税、佣金、过户费、滑点均未计算。

**本机原料核对 stdout JSON**（`t903/t903_probe.py`）

- SHA-256 `f4da35a8f0947ed8ed6d87078c3ba555f5696eb5e99e241624e4d693528a0603`。顶层为 `case1`、`case2`、`case3`、`delisting`、`funnel`、`gbbq_versions`、`index`、`inputs`、`note`、`strict_M`、`strict_fields`。
- 覆盖 `inputs` 的文件或清单哈希、所记录的 mtime、漏斗计数、gbbq 两版事件差异计数、退市日线存活计数、案例①的收盘和因子、案例②的指数点位和配置文件列表及 mtime、案例③的 `cw` 目录检查、严格字段说明。指数 61 根检查覆盖 08-21 至 11-27 每个开市日，接受股票有效 K 条件或有记录且 OHLC 均为正。
- 本机核对未做规则求值，未覆盖候选信号、阻断、成交及费用。输出包含 mtime 与当前目录内容，通达信每日更新后重跑哈希会变。复算先比对输入哈希，再核对 mtime 与目录状态。

两组各比较同脚本、同输入的两个进程，stdout 逐字节相等。这证明固定输入下的输出确定性。正确性与有效性仍未经本项验证。

## 5. 严格时点可验 M=0

- §6.0/§6.3/§6.4 的严格口径要求所有必需字段均有当时可见证据，缺一即不计入 M。核对脚本按缺失字段直接记 `strict_M=0`。原料盘点与虚构夹具求值可跑，真实原料点时转换和严格历史检验卡住，真实原料求值未跑。
- 日线缺逐根 `first_seen_at` 和 `is_final` 证据，`.day` 整文件改写，库表 `daily_bars` 只有 `fetched_at`。gbbq 缺逐事件 `available_at`，库表只有 `registered_at`。前复权须按求值日约束除权日与可见时点。
- `f.is_suspended` 缺 `sf`。限价派生缺原始 `pc` 和窗口内 ST 点时证据。ST、上市和退市状态缺窗口覆盖或交付时点。指数日线齐备，`f.market_regime_idx`（F50）仍缺运行时生产者。
- 正式复跑还卡在 owned 快照不带 `factors/scalars`，退出求值缺 `ctx.holding_days`、`ctx.max_r_reached`、`plan.entry_price_qfq` 生产者，成交和费用对比缺真实可卖量证据与已核验佣金费率。

## 6. 独立复算

脚本均在仓库外的 `/workspace/team/reports/G-STRAT-REPLAY-scope-work/`。box 夹具使用 `/workspace/venvs/o55-p2` 的 Python 3.12（原跑为 3.12.16），脚本固定读取 `/workspace/wt-gstrat-replay-scope`，使用 `fa661a83` 或同 blob 卡的检出，复算时同时比对求值代码版本与输出中的配置哈希。以下输出写到临时目录。

```bash
tmp=$(mktemp -d)
runner=/workspace/team/reports/G-STRAT-REPLAY-scope-work/dryrun/run_s01_fixtures.py
env -i PATH=/usr/bin:/bin /workspace/venvs/o55-p2/bin/python -IB "$runner" > "$tmp/run1.json" &&
env -i PATH=/usr/bin:/bin /workspace/venvs/o55-p2/bin/python -IB "$runner" > "$tmp/run2.json" &&
cmp "$tmp/run1.json" "$tmp/run2.json" &&
sha256sum "$tmp/run1.json" "$tmp/run2.json"
```

本机核对使用用户 Windows 的 Python 3.13 和已装的 `pytdx`，在脚本所在目录用 `cmd.exe` 执行。脚本只读用户 Windows 的 D: 通达信目录和 F: 项目 data 目录，不联网、不连库。重定向写本地复算输出。

```bat
python -B -X utf8 t903_probe.py > out1.json
python -B -X utf8 t903_probe.py > out2.json
fc /b out1.json out2.json
certutil -hashfile out1.json SHA256
certutil -hashfile out2.json SHA256
python -B -X utf8 t903_gbbq_diff.py
```

`t903/t903_gbbq_diff.py` 的 SHA-256 为 `bff36a075a7ca535051ac7cd0d129093d3f8d92975f4dad6908fc5037772a887`，用于独立复核缺失事件和代码数。两组预期输出哈希见第 4 节。

| `out1.json` 的 `inputs` 项（指数键已脱敏） | SHA-256 或计数 | mtime（Unix 秒） |
| --- | --- | --- |
| `vipdoc_lday_A_manifest_sha256` | `8b7bbd2bc7cda24faed443fe8f343a8249a717e55314fea82cd0a7d068bbe20e` | — |
| `vipdoc_lday_A_files` | 5,251 | — |
| 指数 `<6d>.day` | `1d62f09dfdcec3cc195445b0f5f6f6867f94638ca99402d1c9402dd3e326d7bf` | `1796131994.0264726` |
| `hq_cache/gbbq` | `1a7e1fb6e42c6cdb92f1d67f96b99ce724c454cac702e5ed3c23ef522af83c7e` | `1796111651.6979225` |
| `tdx-pack/gbbq.zip` | `c1cbc818d748079aa79749393729dbcf378adf258a22734762d19b885ed0eeab` | `1794341699.8834474` |
| `tdx-pack/gbbq.zip` 的 `member_sha256` | `75196aca62f94f2773627fbc342276fd24761117630e6bc0489b2965b261c19c` | — |
| `retest-inputs/listing_history.csv` | `6ea03f731a0097400184ed1f826d4a769d7bb7c09e08cfa9154c2de067d2b383` | — |
| `retest-inputs/st_history.csv` | `9500e791e176d22086d086486d67bccbeebe6cbb9d61a94755dbc80c6a5c2154` | — |
| `retest-inputs/termination_list.csv` | `9f7818373f562cffb055293859afc0adce4ade3dbc3c92b0f254d3ca97cf856d` | — |

日线清单按 sh 后 sz、各目录内文件名排序，把每份文件的「文件名、制表符、文件 SHA-256、换行」按 UTF-8 拼接再哈希。`hsjday.zip` 整包哈希由 §6 引用外部 manifest，未写入这份 JSON。案例①另记录包内日线成员哈希。

## 7. 三个公开案例

- 平安银行 2016-06-16 除权。本机两版 gbbq 与公告参数独立复算一致，参考价 8.5725、比值约 1.2178（全精度见 `out1.json` 的 `case1`）。2016 早于 `market_rules` 最早的 2023-04-10 段，规则未建模，未比较候选信号、阻断、成交及费用。事件可见性仅按除权日近似。[2016 半年报第 49 页](https://static.cninfo.com.cn/finalpage/2016-08-12/1202557761.PDF#page=49)
- 沪深300 2021 换样。05-28 公告，06-11 收市后生效。本机只见点位，缺当时成分，卡历史成分字段。[上交所调样公告](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20210528_5476672.shtml)
- 康达尔 2018 中报于 2019-06-15 追溯更正。本机无更正前后财报版本，卡同报告期的 `payload_hash` 与 `available_from`。[原半年报](https://static.cninfo.com.cn/finalpage/2018-08-31/1205363826.PDF#page=1)、[2019 三季报第 3 页](https://static.cninfo.com.cn/finalpage/2019-10-31/1207047806.PDF#page=3)
