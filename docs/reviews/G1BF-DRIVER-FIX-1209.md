# G1BF-DRIVER-FIX-1209 修驱动「CLI 整批拒绝被误判 NOOP」＋拆小批支持

- 抬头：2026-12-09 15:19 MST（America/Denver；北京 2026-12-10 06:19 CST）｜执行人：ai.3（%4）｜单据：`pane/G1BF-DRIVER-FIX-1209.md`
- 基线：`origin/main`=`b44ee8c4103cf4a951aae2f3ff1e48f9faab494a`（`git fetch origin main` 实测）；分支 `cli/G1BF-DRIVER-FIX-1209` 从该 SHA 起。
- 范围：驱动 `deploy/scripts/g1bf-driver.sh`、自测 `deploy/scripts/g1bf-driver-selftest.sh`；未跑补采、未连库/容器、未调 CLI；本机 `tmp-tb01/g1bf/` 运行产物未入库。

## 结论

**DONE。** 预览/apply 解析已改为「必须同时有正常 plan 字段集」：缺 `missing=`/`estimated_pages=`/`enqueued=` 或出现 `daily_bars_multiday_*` 拒绝标识即 FAILED（非零退出）；NOOP 只在成功解析且 `estimated_pages=0` 时出现。拆小批支持 `--batch-size`（默认 30），.BJ 码在切分前排除，tag 全大写（如 `G1BF-1209-C25A`）；小批落点已按 FIX2 改为 `$D/batches/`；FIX3 更正：容器 `/tmp/g1bf` 非 bind mount，须由 push_codes 显式送入。自测 17 项全过（0 失败，FIX3 后）。

## 根因与修复

- C25 含 1 只 .BJ → CLI `src/backend/app/ingest/daily_bars_multiday.py:231-232` 整批抛 `daily_bars_multiday_sh_sz_only`；旧驱动 `field()` 取不到 `missing=`/`estimated_pages=` 就默认 0 → 误判 `NOOP pages=0`。已改为正常字段集判定，解析失败/拒绝一律 FAILED。
- tag 校验在 `src/backend/app/ingest/daily_bars_multiday.py:56`，正则 `[A-Z0-9][A-Z0-9_-]{0,31}`；小写会被拒。驱动新增 tag 校验，所有小批 tag 强制大写（C25A–C25E）。
- 其他同类拒绝标识（`tag_invalid`/`cap_invalid`/`history_page_size_unverified`/`empty_list`/`list_unreadable`）不再白名单：任何非正常 plan 输出都判 FAILED 并写「CLI 整批拒绝：<标识>」或「输出不可解析」。
- 同类「静默当成功」路径一并修：apply 输出必须解析到 `enqueued=`（不再默认 0）；读回必须实际存在 R1/R2/R3 段（缺段 STOP）；码清单不可读/空（list_unreadable/empty_list）在切分阶段 FAILED；`OWNER` 读不到时显式 `G1BF_OWNER_UNREADABLE` FAILED。
- 原有门禁保留：停止信号、北京 22:45 截止、apply 后 90 分钟未终态、R1–R3（failed_non-data_missing、R2 429/103、R3 两日异常、uncertain_network_result、reserved==预览pages）、空响应 data_missing 计数；未修改其语义。
- 拆小批：`--batch-size N`（默认 30，执行时传 30）；每批沿用 `--max-calls 200`、`--page-days 2`、同一 owner/出口；tag 沿用 `G1BF-1209-<批>` 并带大写小批序号；.BJ 排除。C25 的 141 只沪市按 30/30/30/30/21 切成 C25A–C25E。小批清单落点固定为 `$D/batches/<批><序号>.txt`：源是 `$D/<批>.txt` 或 `$D/batches/<批>.txt`；FIX3 更正：容器 `/tmp/g1bf` 不是 bind mount（inode 不同），`cli()` 前由 `push_codes` 用 docker cp 显式送入并回读行数/首行，失败即 FAILED。

## 自测（实际跑过）

命令：`bash deploy/scripts/g1bf-driver-selftest.sh` → **15 passed, 0 failed**，退出 0。覆盖：
① 单行 `sh_sz_only`、rc=0 → FAILED 且非零；② 正常预览字段集 → APPLY 且 missing/pages 解析正确；③ `estimated_pages=0` → NOOP；④ 空响应/不可解析/超时 → FAILED；⑤ 141 沪市＋1 BJ、N=30 → 5 批 30/30/30/30/21、无 BJ、tag C25A–E；⑥ 大写 tag 合法、小写被拒；⑦ 5 个其他拒绝标识均 FAILED；⑧ apply 缺 `enqueued=` → FAILED；⑨ 切分落点断言：每个文件在 `$D/batches/`、行数 30/30/30/30/21、与分批一致。自测全部用桩输出/虚构码（999991–999995）与临时目录，不连库/容器/CLI。

## 未验证与边界

- 未执行真实 CLI 预览/apply/readback，未跑补采；实际 C25a–e 的 CLI 响应与读回由组长/编排者执行时验证。
- 未验证生产库/容器/出口；自测不触碰运行树、8080、容器、.env、密钥或 HALT。
- 驱动沿用本机 `tmp-tb01/g1bf/` 的批次文件与容器内 `/tmp/g1bf/` 码文件约定；实际路径由执行参数 `--work-dir` 核定。

## 越界与脱敏自述

- 只读/代码单范围内：只新增驱动与自测、报告，提交到 `cli/G1BF-DRIVER-FIX-1209`；未改既有代码/测试/回执、未跑补采、未连库/容器、未读 .env、未 docker inspect。
- 脚本与报告不含证券代码、价格、持仓、密钥、令牌、口令、user_id/licence_id 或连接串明文；owner 仍从回执文件读取，不硬编码。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/修复/自测/未验证/越界/门禁齐全；自测 14/0 实际输出；无敏感明文。

## FIX2 补丁（2026-12-09 15:23 MST）

- 问题：FIX1 的 `split_batch()` 把切分文件写到 `$D/<file>`；FIX2 曾把落点改到 `$D/batches/` 并误判其为容器 `/tmp/g1bf` 的 bind mount（实际 inode 不同，mtime 一致是 docker cp 保留所致），新切文件在容器侧仍不可见，下一跑会 `daily_bars_multiday_list_unreadable`。
- 修复：`split_batch()` 改为 `mkdir -p "$D/batches"` 并把所有小批文件写到 `$D/batches/<file>`；FIX3 起 `push_codes` 用 docker cp 显式送入容器并回读行数/首行，失败即 FAILED；脚本头与注释改为「须显式送入」，不再提容器可见/bind mount。
- 自测：FIX2 新增 ⑨ 宿主落点断言；FIX3 新增 ⑩（非 bind mount 缺清单 FAILED、显式送入行数一致），合计 **17 passed / 0 failed**。
- 边界：未运行真实补跑、未触碰正在跑的 `/tmp/g1bf-st/` 旧副本或其文件；FIX2/FIX3 均在同一分支追加提交（未 force）。FIX3 另修正自测在 source 后被重置 `D`、曾写真实 `$D/batches` 的问题；运行中的 `/tmp/g1bf-st` 不受影响。
