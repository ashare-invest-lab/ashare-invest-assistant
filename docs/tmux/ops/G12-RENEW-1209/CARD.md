# G12-RENEW-1209｜F4 个人收盘分时、F7 六指数 回执续签安装卡（运维）

> **状态：未执行、待编排者批。** 执行人：本机 tmux（编排者批准后）。
> **截止：北京 12-15 17:10 前装好并核验**（＝MST 12-15 02:10；F7 指数轮北京 17:10 起，benchmark_close.py:53；F4 窗口北京 17:50–17:58）。
> 为什么要做：不让自选分时（F4）和六指数（F7）在 12-15 后断掉（两份现役 expires_at 都是 2026-12-15T17:58:00+08:00，到期后静默跳过）。
> 裁定出处：tasks/ROOT-r2-RULING-1209.md:22「F4 个人收盘分时、F7 六指数续签：expires_at 对齐套餐到 2027-09-11（与 F1/F5/F9 同口径，套餐内不花钱），cap 不变（6/日、恰 7）。运维出安装卡……编排者批，本机由 tmux 执行；须在北京 12-15 17:10 前装好并核验。」
> 已对照错题本：docker exec/run 缺 -i 两条（本卡所有经 stdin 送脚本的 docker run 都带 -i，并做了有/无 -i 对照）；#3（数字注出处）；#14（裁定注出处）。

## 1 对象与位置
| | F4 个人收盘分时 | F7 六指数 |
|---|---|---|
| 卷 | `aia-local_aia_receipts`（容器内 `/run/aia/receipts`；只读挂 worker、ingest：compose/docker-compose.yml:215,256,562-563） | 同卷 |
| 文件 | `personal-minute-close.json`（personal_minute_close.py:39 固定名） | `index-benchmark-close-<licence>.json`（benchmark_close.py:52,239 扫 `index-benchmark-close-*.json`；:58 要求文件名＝licence） |
| 出处（文件存在） | collect3.out.txt:32；data-chain-probe.out.txt P:26 | collect3.out.txt:26；P:20 |
| kind / endpoint | personal.close.minute / mairui.hsstock.today.1m（collect3:111,113） | index.benchmark.close / 目录＋6 指数历史共 7 条（collect3:49,51） |
| 现 expires_at | 2026-12-15T17:58:00+08:00（collect3:112） | 2026-12-15T17:58:00+08:00（collect3:50） |
| 目标 expires_at | **2027-09-11T00:00:00+08:00** | **2027-09-11T00:00:00+08:00** |
| cap（不改） | 6（collect3:115） | 恰 7（collect3:53；代码要求 cap==DAILY_CAP=7，benchmark_close.py:50,58） |
| not_before（不改） | 2026-12-04T17:50:00+08:00（collect3:116） | 2026-12-05T00:00:00+08:00（collect3:54） |

- 目标值的时刻取 `T00:00:00+08:00`：同口径的 F1/F5/F9 都是这个写法（collect3:94、:62、:124）。
- 签名/摘要：回执文件内**没有**签名字段（字段集合恰为 9 个，rate_grant.py:56-70）；`Grant.digest` 是读取时对整文件现算的 sha256（rate_grant.py:85-90），不需要重签。两条采集链都不拿 digest 做绑定（origin/main@e2fc16e4 中 benchmark_close.py、personal_minute_close.py 无 `receipt_digest`/`grant.digest` 引用）。所以改 expires_at 后 digest 变化不影响读取。

## 2 脚本（reports/ROOT-1209/g12-renew/）
- `renew-g12.sh`：包装。一次性 root 容器 `--network none --user 0 -w /app/src/backend -v <卷>:/r`，把 `renew_g12.py` 经 stdin 送入（**带 -i**）。先检查卷存在、镜像能以 python3 运行。
- `renew_g12.py`：核心。
  - **只改 expires_at**：字节级把旧值换成新值（两串等长 25 字节），不重新序列化 JSON，not_before 与其余字段原样保留。
  - 为什么不直接复用先例 `renew_receipt.py`：它会把 not_before 改成当前时刻并重新序列化（renew_receipt.py:74-75,100），违反本单「其他字段一律不改」。备份、临时文件、原子替换、脱敏的做法沿用它和 M1208 的 renew.sh。
  - 写前拒绝条件（任一命中即不写，rc 2/3）：字段集合不是 9 个；kind/endpoint 不符；cap 不等于 6（F4）/7（F7）；当前 expires_at 既不是旧值也不是目标值；旧值字符串在文件中出现次数不是 1；权限不是 root:root 0444 或目录可被他人写；F7 候选文件不是恰 1 个；F7 文件名与 licence 不一致。
  - 已是目标值：提示「无需续签」，不写（可重复执行）。
  - `--apply`：同卷备份（先写同目录临时文件再 rename 落位，不会留半截备份）为 `<文件>.bak-g12-<UTC时间戳>`（root 0444，核对与原文件一致）→ 同目录临时文件 `.<文件>.g12tmp-<UTC>`（fsync，root 0444）→ `os.replace` 原子替换 → 写后只读核验；不通过则自动从备份原子恢复（rc 9）。
  - 写后只读核验：expires_at＝目标；备份与新文件逐字段 diff 恰为 `['expires_at']`；除 expires_at 外逐字节一致；权限合规；无残留临时文件；用镜像内真实代码 `rate_grant.read_rate_grant(now)` 判定（F7 另核 cap==7、文件名＝licence）。镜像里导入不到该模块时打印「跳过」，以结构化核验为准。
  - `--verify`：只读，列当前值、本单备份与差异、残留临时文件、代码判定，给「核验结论：通过/不通过」。
  - `--rollback latest`：用本单最新 `.bak-g12-*` 备份原子覆盖回去，默认 dry-run，加 `--apply` 才写；只接受 `<本目标文件名>.bak-g12-<UTC时间戳>` 形式的备份，并核备份的 kind/cap/旧 expires_at；旧 `bak-sync1208b` 备份和另一份回执的备份都会被拒。
- 脱敏：user_id/licence_id/quota_reference 只显示前 8 位；F7 文件名中的 licence 显示为 `<licence>`；sha256 只显示前 8 位（沿用 collect2.sh B 段规则）。

## 3 本机执行步骤（编排者批准后，由 tmux 在用户电脑 WSL 执行）
先把 `reports/ROOT-1209/g12-renew/` 两个文件放到本机同一目录（例如 `/mnt/f/workspace/team/reports/ROOT-1209/g12-renew/`），核对 sha256 与本卡 §6 一致。
```bash
cd <本机 g12-renew 目录>
# 1) dry-run（只读）：两份各一次，看「计划变更」「逐字段差异=['expires_at']」「DRY-RUN：未写入」
bash renew-g12.sh --target f4
bash renew-g12.sh --target f7
# 2) 写入（编排者批准后）
bash renew-g12.sh --target f4 --apply
bash renew-g12.sh --target f7 --apply
# 3) 写后只读核验
bash renew-g12.sh --target f4 --verify
bash renew-g12.sh --target f7 --verify
```
验收断言（每份都要满足）：
1. `--apply` 输出「写后核验通过」，rc 0；
2. 写后 expires_at＝`2027-09-11T00:00:00+08:00`；
3. 「逐字段差异（备份 vs 新）=['expires_at']」，「除 expires_at 外逐字节一致=True」；
4. 权限合规=True（root:root 0444）；残留临时文件＝无；
5. 「代码判定 read_rate_grant…Grant cap=6」（F4）/「cap=7；文件名=licence：True」（F7）；若打印「跳过」，以 2–4 为准并在回执注明；
6. `--verify` 输出「核验结论：通过」。

## 4 回退（一条命令恢复备份）
```bash
bash renew-g12.sh --target f4 --rollback latest --apply
bash renew-g12.sh --target f7 --rollback latest --apply
```
- 先不带 `--apply` 跑一次看 dry-run。回退后文件与备份逐字节相同，expires_at 回到 2026-12-15T17:58:00+08:00。
- 卷里原有的旧备份（`personal-minute-close.json.bak-20261208-*`、`index-benchmark-close-<licence>.json.bak-sync1208b-*`）不会被 latest 选中（latest 只认 `.bak-g12-`）。
- 回退后若已过 12-15 17:58，两份回到「到期静默跳过」的现状，不会误发。

## 5 box 演练（虚构回执，root 属主 0444，目录 root 0755）
演练目录 `/workspace/ops-g12-renew/drill/`。容器演练用 box 上带 python3 的 `timescale/timescaledb:2.31.0-pg16`，bind mount 虚构目录代替卷，结构与 renew-g12.sh 相同；代码判定用 origin/main@e2fc16e4 的 rate_grant.py（只依赖标准库）。

| # | 场景 | 结果 |
|---|---|---|
| D1 | dry-run f4 / f7 | 打印计划变更、逐字段差异=['expires_at']、DRY-RUN；卷内文件 mtime、sha 不变，无新增文件 |
| D2 | --apply f4 / f7 | 同卷生成 `.bak-g12-*`；写后核验通过；独立 `diff` 原文件与新文件只有 expires_at 一处不同 |
| D3 | --verify f4 / f7 | 已续签=True；备份与当前差异=['expires_at']；代码判定 Grant cap=6 / cap=7 文件名=licence True；核验结论通过 |
| D4 | 重复 --apply | 「已是目标 expires_at，无需续签」，不写 |
| D5 | --rollback latest dry-run / --apply | dry-run 不写；--apply 后与原始文件 `cmp` 逐字节一致（f4、f7） |
| D6 | 容器内 -i 全流程（apply→verify→rollback） | 同 D2/D3/D5 |
| D7 | 容器内**无 -i**，脚本经 stdin | **无任何输出，rc 0**（静默失败）；有 -i 正常输出 → 证明必须带 -i |
| D8 | 写后代码判定返回 None（用假 rate_grant 模拟） | 「写后核验不通过 → 已从备份原子恢复」，当前文件与原文件逐字节一致，rc 9 |
| N1/N2 | F4 cap=7 / F7 cap=6 | 拒绝，rc 2 |
| N3 | 旧值字符串出现 2 次 | 拒绝，rc 2 |
| N4 | 当前 expires_at 为其他值 | 拒绝，rc 2 |
| N5 | 文件 0644 | 拒绝，rc 2 |
| N6 | F7 有 2 个候选文件 | 中止，rc 3 |
| N7 | 多一个字段 | 拒绝，rc 2 |
| N8 | 用 F4 备份回退 F7 | 中止，rc 5 |

## 6 文件指纹（交付时，sha256 前 12 位）
- `renew-g12.sh` sha256 前12位 `daaf098b8fcf`
- `renew_g12.py` sha256 前12位 `66269fdd072c`

## 7 box 演练补充（Codex 评审后回归）
| # | 场景 | 结果 |
|---|---|---|
| N5b | 文件 gid≠0 | 拒绝，rc 2 |
| N8 | 用旧 `bak-sync1208b` 备份回退 F7 | 中止（只认本单 `.bak-g12-<UTC时间戳>`） |
| N10 | 文件不是 JSON | 「异常：BadReceipt…」，rc 1，未写 |
| N12 | 写后代码判定抛异常 | 「写后核验异常（RuntimeError）→ 已从备份原子恢复」，与原文件逐字节一致 |
| N13 | quota_reference 里含新 expires_at 字符串 | 按 `"expires_at"` 键定位，只换该值；写后核验通过 |
| V1 | --verify 时卷内有残留 `.g12tmp-` | 「核验结论：不通过」 |
| V2 | --verify 与 --rollback 同用 | argparse 拒绝，rc 2 |

## 8 未验证
- 本机镜像 `aia-backend:aia-local` 能否以 `--entrypoint python3` 运行、能否导入 `app.ingest.rate_grant`：box 无此镜像。脚本会先探测；导入不到时只跳过代码判定。
- 本机卷前缀是否仍为 `aia-local`（出处 M1208-RECEIPT-RENEW.md:22、collect3 容器名 aia-local-*）；可用 `PREFIX=` 覆盖。
- 现役两份回执的 quota_reference 是否含旧 expires_at 字符串：脚本要求旧值串在全文恰出现 1 次，否则拒绝，不会误改。
- 12-09 06:38 MST（collect3）之后两份回执是否被别人改过：以本机 dry-run 输出为准。
- 目标时刻 `00:00+08:00` 取自同口径 F1/F5/F9（collect3:94,62,124）；裁定原文只写「2027-09-11」。

## 9 Codex
- Codex：L2 gpt-6.2-sol/medium，只读评审 renew_g12.py、renew-g12.sh（runtime/codex/G12-RENEW-1209-1027.last.md）；只交脚本代码，未交回执内容。
- 采纳并修改：①备份改为先写临时文件再 rename，避免半截备份被 latest 选中；②写文件循环写满，替换前失败清掉临时文件；③写后核验整段包 try，任何异常都从备份恢复（N12 验证）；④权限核验加 gid=0；⑤回退只认本单 `.bak-g12-<UTC时间戳>` 备份，并核备份 kind/cap/旧 expires_at（N8 验证）；⑥敏感字段 ≤8 位时整体隐藏，F7 文件名 licence 段不限 UUID 格式一律遮蔽；⑦--verify 结论纳入备份合规与残留临时文件；⑧--verify 与 --rollback 互斥；⑨「除 expires_at 外逐字节一致」改为按 `"expires_at"` 键定位比较（N13 验证）；⑩中止/异常文案去掉不实的「未写任何东西」。
- 删减：Codex 未提出新增功能；本人曾加的「回退前另存当前文件」已删，保持最小。
