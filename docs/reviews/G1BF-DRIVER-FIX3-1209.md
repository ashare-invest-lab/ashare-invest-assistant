# G1BF-DRIVER-FIX3-1209：更正落点结论（/tmp/g1bf 非 bind mount）＋显式送入容器

- 抬头：2026-12-09 16:41 MST（America/Denver；北京 2026-12-10 07:41 CST）｜执行人：ai.3（%4）｜单据：`pane/G1BF-DRIVER-FIX3-1209.md`
- 分支：`cli/G1BF-DRIVER-FIX-1209`（同分支追加提交，未 force）；前序 FIX2=`4ded5a09`，基线 `origin/main`=`b44ee8c4`；本单提交 SHA 见回执。
- 文件：`deploy/scripts/g1bf-driver.sh`、`deploy/scripts/g1bf-driver-selftest.sh`、`docs/reviews/G1BF-DRIVER-FIX-1209.md`、本报告。未带运行产物、真实码清单或密钥。

## 结论

**DONE。** FIX2「宿主 `$D/batches/` 是容器 `/tmp/g1bf` 同目录」的结论有误：两者 inode 不同，不是 bind mount；先前 mtime 一致只是 `docker cp` 保留 mtime 所致。驱动现于预览前用 `push_codes()` 显式 `docker cp` 送入容器，并回读行数与首行，失败即 FAILED；自测 **17 passed / 0 failed**。

## 修复内容

- 新增 `CONTAINER`（默认 `aia-local-ingest-1`，可由 `G1BF_CONTAINER` 覆盖）；`cli()`、`stops_clear()` 的 ingest 调用同步使用它。
- 新增 `push_codes()`：源 `$D/batches/<file>`，先 `docker exec ... mkdir -p /tmp/g1bf`，再 `docker cp` 到 `$CONTAINER:/tmp/g1bf/<file>`；随后 `wc -l` 比对行数、`head -1` 比对首行，任一不符返回非零。
- `process_chunk()` 在停止/截止门禁之后、首次预览之前调用 `push_codes`；失败走 `fail_batch`（记 BOARD、exit 8），不会进入 NOOP。
- 脚本头与注释改为「容器 `/tmp/g1bf` 不是 bind mount，须显式送入」；原报告 FIX2 节里「同目录/容器可见/可直接读」的表述已改写。FIX2 提交信息中的 `container-visible` 留在历史里无法改写（禁 force），以代码/报告更正为准。
- 原报告 `docs/reviews/G1BF-DRIVER-FIX-1209.md` 的结论、落点与 FIX2 问题/修复文字同步更正，自测数改为 17。

## 自测（实际跑过）

命令：`bash deploy/scripts/g1bf-driver-selftest.sh` → **17 passed, 0 failed**，退出 0。原 15 项继续全过；新增：
- ⑩a：非 bind mount 前提，`push_codes("absent.txt")` 失败；CLI `daily_bars_multiday_list_unreadable` 仍判 FAILED（未 NOOP）。
- ⑩b：用 `$TMP/bin/docker` 假脚本模拟容器（把 `/tmp/g1bf` 映射到临时目录），`push_codes` 后容器内行数=源行数（30）、首行一致。
自测用假 docker 脚本和 `tmp_path`，不连真实容器/库/CLI；同时修了旧自测在 `source` 后被驱动重置 `D`、会写真实工作目录的问题（现在 `source` 后重新指向 `$TMP`，并显式 `set +e`）。

## 边界与他项

- 未运行真实采集、未连 8080、未改库、未清 HALT；未碰运行中的补跑产物 `/tmp/g1bf-st/`。
- 前序 FIX1/FIX2 自测因上述 `D` 重置 bug，曾把虚构夹具写进宿主 `/mnt/f/workspace/team/cli-queue/tmp-tb01/g1bf/batches/`；运行中的补跑走 `/tmp/g1bf-st`，未受影响。下次复用前请用真实 `C25sh` 重新切分/覆盖宿主 `batches`；FIX3 自测已不再写该目录。
- 真实 `docker cp` 到 `aia-local-ingest-1`、容器内权限、实际 RETRY3/CLI 行为未在本单执行，留给下一次真实运行验证。

## 门禁

- 驱动/自测 `bash -n` 通过；自测 17/0 实测；报告 UTF-8 无 BOM；未含真实代码、密钥、私有标识或连接串明文。
