# 交前自查清单（实现人推 PR/新头前必跑，回执逐项写结果）
1. 新增/改名测试已登记 tests/ci-groups.yaml（tt93）；新迁移已登记 TT21 清单 —— 本地跑对应检查用例并贴结果
2. 真 PG 用例从环境变量读 DSN（CI 与 box 55432 都能跑），本地确认 PASSED 非 skip
3. 每处改动补齐反例：畸形值、缺失值、乱序/并发、空集合、时区（Z 与 +08:00）
   3a.（门禁，MISTAKES #11 三犯，12-08 18:25 起）每条负例/禁止类用例在回执里写一行「会让它失败的错误实现：…」；禁止调用类必须有 assert_not_called 或 call_count==0；负例须覆盖被测判定所看的每个输入特征（如建议标签、非空草稿同时出现）。缺这一行的回执，评审直接退回。
4. 字段与 docs/api-contract.md 逐项对照，无多出或缺少字段；行为变化单列待裁
5. 先跑 box-docker-start.sh，再按 C4 与 tb213 分段 pytest/vitest，0 skip/0 err；typecheck、lint 过
6. 前端：在 box 测试库（虚构 999991–999995）走一遍受影响页面
7. 只用普通 push，不 rebase、不强推
用法：/workspace/team/rules/precheck.sh <工作树路径> [base 引用，默认 origin/main]（第 1、2 项；只读，不改仓库）。
   第5项（GATE-11，机械卡口，12-08 起；收口 3a 的「禁止类必须有零调用断言」）：脚本在最后的 PRECHECK 汇总里自动跑 `scripts/ci/check_forbid_zero_call.py`（只扫 base...HEAD 里新增/改动的测试函数；名字含 forbid/not_call/禁止/no_http/zero_call/never_call/no_call 等的用例必须有 assert_not_called、call_count==0 等零调用断言）。违规逐行「文件:行号 用例名」，第5项 fail 即 PRECHECK 红；误报才允许在 def 行加 `# gate11: allow 理由=…`（理由为空也失败）。关键词与断言模式在 scripts/ci/forbid_zero_call.json。单跑：`python3 scripts/ci/check_forbid_zero_call.py --base origin/main`。CI 侧在 ci.yml 的 fixtures job 里同一卡口。

## 12-06 21:48 补充：脚本
- 统一用 `bash /workspace/team/rules/precheck.sh` 跑第 1、2 项，回执贴其输出摘要（说明见 reports/PRECHECK-SH.md）。
- 共享 aia 库已到迁移 0058；旧头工作树（0057 及以下）不得在共享库上跑，改用一次性库 55431，或先普通 merge main（禁止 rebase）。

## 12-06 22:00 补充（编排者裁定：共享库版本偏差）
- 现状：共享测试库 aia@55432 已到 0058，origin/main 仍是 0057；C4 夹具强制连 55432，旧头改用 55431 时初始化会失败。
- 临时办法（运维修好前）：没碰 0058 所涉表的 PR，第 2、5 项可以在 55432（0058）上跑，回执里注明「库 0058 偏差」；评审以 PR 的 CI 真 PG 结果为准（CI 按 PR 自己的迁移建库）。碰到 0058 相关表的 PR 不适用，等运维的办法。
- 长期办法：已落地：`bash /workspace/team/rules/box-pg-0057.sh` 在 55432 另备 `aia_0057`；旧头 precheck 自动改用 `aia-test-pg-0057.env`。用法见 reports/PRECHECK-SH.md「旧头工作树使用 0057 基线库」。C4 改端口建议须转测试。

## 12-07 补充
- 未合入 PR 的迁移不得跑在共享库（aia/aia_0057@55432），要用临时库。

## 12-07 机械卡口（T-O1207-PRECHECK-CI）
- 统一入口 `bash /workspace/team/rules/precheck.sh [--plan] <工作树> [base]`；`--plan` 只出 CI 分片清单与替身扫描，不跑 pytest，末行「仅清单，非 PRECHECK 结论」。
- 第2项：从工作树 `.github/workflows/ci.yml` 的 backend-shard 读分片数，逐片调用 `scripts/ci/shard_backend_tests.py` 取并集并 `--check`；隔离文件进 55431，其余进 55432。pytest 参数与 CI 对齐（tests/pytest.ini、-p scripts.ci.pytest_safe_failures、MAIRUI_MODE=replay）。skip：PG 文件/55431 段的 skip 判失败；其余 skip 命中 `precheck/ci-only-skips.txt`（带出处）计「CI专属skip」，不判失败。
- 第3项：`gh api` 只读查同一 HEAD 的 ci.yml 最新运行；红→失败，未完成/未触发/取消/查询失败/工作树有未提交改动→待定。不自动触发 CI。
- 第4项：相对 merge-base 的产品 .py diff 触及的函数名与行读取符号，若在 tests/ 替身（mock/fake/stub/monkeypatch/patch/mocker）中被引用则列出。回执文件 `/workspace/team/runtime/precheck-ack/<HEAD全SHA>.txt`（或 `AIA_PRECHECK_MOCK_ACK`），每行 `ACK｜<符号>｜<测试文件>｜<理由>`；缺一对即第4项 fail。（12-07 21:12 MST 装入 P-STUB-MATCH r1）第4项按「模块路径＋签名」配对：「回执」档必须逐对回执，缺一对就 fail；「候选」档（同名异模块、signal_id、instance_id 等弱命中）只告警，不要求回执；替身目标解析不出时记「未解析」，不放行。
- 第2项须持重活槽：调用者已 flock 包住则直跑，否则脚本自取（等 3600 秒）。
- HEAVY-LOCK-2SLOT（12-08 运维实现，待编排者确认口径）：重活改为 2 槽。槽 0 = 旧 `/workspace/team/runtime/heavy.lock`，槽 1 = `/workspace/team/runtime/heavy.lock.1`。precheck.sh 先试槽 1 再试槽 0；本进程或祖先已持任一槽（含旧式外层 `flock heavy.lock …`）则不重取。取到槽后若 1 分钟负载 > 16（TEAM-RULES 十二节第 4 条）则放回再等。旧调用方继续 `flock … heavy.lock` 不改，仍只占槽 0，新旧合计最多 2 个。新包装入口 `rules/heavy-run.sh <命令>`：2 槽 + 负载门槛 + 单次占用超时（默认 10800 秒）+ 回执 `runtime/heavy-slots/receipts/`。回退：`cp -p rules/precheck.sh.bak-HEAVY-2SLOT rules/precheck.sh`。
- PGPORT-SHARD R2（12-08 运维）：槽号来自实际 flock。55431 的槽 0 用 `aia`，槽 N≥1 用同实例的 `aia_sN`。源模板存在且副本通过校验时，仅给 55431 的槽 N≥1 组设置 `TT_O61_TEMPLATE_DB=o61_tmp_0030_sN`、`TT51_TEMPLATE_DB=tt51_tpl_sN`、`TT44_GATE_TEMPLATE_DB=tt44_tmp_tpl_sN`，保留调用者的非空预设。
- 组内任一文件命中 `precheck/cross-slot-fixed.patterns` 的某一类别（tpl-tt51 / ta91-cid / roles），两槽都持该类别的 `runtime/pg-55431-fixed-<类别>.lock`（不同类别互不阻塞；55432 组命中同样持锁）。55432 继续持 `runtime/pg-55432.lock`，55431 槽 0 和回退组持 `runtime/pg-55431-aia.lock`。槽 N≥1 的 55431 组改用 Redis `127.0.0.1:56379/N`（`runtime/aia-test-redis-sN.env`，派生失败按回退处理）；55432 组与槽 0 仍用库号 0。每把组锁等待最多 1800 秒，超时记组 issue 并判第 2 项 fail。影响面清单：`reports/PGPORT-SHARD/r2-impact.md`。
- 槽 N≥1 先启动 55431 再 ensure。禁用分槽（`AIA_PRECHECK_SLOT_DB=0`）、建库或就绪校验失败时回退共享 `aia`，每个 55431 组记一条带原因的 issue，第 2 项 fail。建库器在完成恢复、库连接、模板及 env 校验后才报告就绪。已有 R1 槽库缺恢复完成标记时，由运维在对应重活槽空闲后执行 `bash rules/precheck/build-slot-db.sh rebuild 1`，脚本取得该槽并先核对所有候选库均无会话。
- 恢复 R1 脚本时，在 `/workspace/team` 执行以下命令。
  ```bash
  cp -p rules/precheck.sh.bak-PGPORT-R2 rules/precheck.sh
  cp -p rules/heavy-run.sh.bak-PGPORT-R2 rules/heavy-run.sh
  cp -p rules/test_heavy_run.sh.bak-PGPORT-R2 rules/test_heavy_run.sh
  cp -p rules/PRECHECK.md.bak-PGPORT-R2 rules/PRECHECK.md
  cp -p rules/precheck/slot-pg.sh.bak-PGPORT-R2 rules/precheck/slot-pg.sh
  cp -p rules/precheck/build-slot-db.sh.bak-PGPORT-R2 rules/precheck/build-slot-db.sh
  ```
- 日志目录：`runtime/precheck` 不可写（Codex 沙箱只读挂载）时明确提示并回退 `${TMPDIR:-/tmp}/aia-precheck-<uid>`。
- 预检 venv：`/workspace/venvs/precheck-ci`（与 CI 同源：src/backend/uv.lock + tests/requirements.txt）；启动时校验固定版本，不一致退出 2。重建：`bash /workspace/team/rules/precheck/build-venv.sh <工作树>`。
- 已知缺口（12-07 全量）：CI 在 job 内自建 PG 并执行 prepare_tt50_template.sh 建模板库 o61_tmp_0030，且注入 PGHOST/PGPORT/TT41_DATABASE_URL 等；box 无此模板与变量，precheck 仍清除 PG* 变量 → 本地第2项对这批用例红而同头 CI 绿。待编排者裁定环境对齐方案。

| 退出码 | 含义 |
| --- | --- |
| 0 | 第1–5项全过且同头 CI 绿（--plan 成功也是 0） |
| 1 | 任一项失败，含同头 CI 红、替身未回执、第5项违规 |
| 2 | 用法/环境错误（参数、venv 依赖、日志目录含回退均不可写、CI 清单解析、取锁超时） |
| 3 | 待定：第1、2、4项全过，但同头 CI 未完成/未触发/取消/查询失败/有未提交改动 |

## 12-07 对齐说明（T-O1207-PRECHECK-CI，编排者裁定）
- **对齐前，新第 2 项的红如果源于 box 与 CI 的环境差异（缺模板库 o61_tmp_0030、缺 PGHOST/PGPORT/PGUSER/PGPASSWORD/TT41_DATABASE_URL/TB116D_DATABASE_URL 等 CI 注入变量、共享库与一次性库差异），不能作为合入依据**；评审以同头 CI 结果为准，并在回执注明「环境差异」。
- 对齐做法：在 55431 一次性实例建模板库 o61_tmp_0030（`rules/precheck/build-template.sh`）；CI 全部后端分片文件改在 55431 上跑；precheck 从 55431 测试 env 注入上述 CI 同类变量（口令只从 box 本机测试 env 读取，不打印，不入库）。

## 12-07 已知差异表（T-O1207-PRECHECK-CI §10，编排者裁定）
| 差异 | 涉及文件（对齐后全量红数） | 说明 | 状态 |
| --- | --- | --- | --- |
| 缺 pwsh/powershell | pn03_entry_wiring 2、pn06_entry_wiring 2 | box 无 pwsh；ps1 入口用例要求 pwsh | box 与 CI 的环境差异，已知；这轮不补 |
| 缺 CI 专用 unix-socket 隔离 PG | tt22_baselines 4、tt21_migrations 2、p2n10_loop 2、tb63_signals 1 | CI 由 scripts/ci/owned_unix_resources.py 建 /tmp/tb70-tb91-owned-socket、/tmp/tb58-pg3-socket 的 network=none 容器；box 未建 | box 与 CI 的环境差异，已知；这轮不补 |
| 测试守卫只认 55432 | rt03_quote_pit、gdata_c3_report_close_pg | 编排者裁定：check.py 例外清单 SHARED_55432_EXCEPTIONS 放回 55432 段，不伪装端口 | 已处理（§10） |
| 缺 timescale 镜像标签 2.31.0-pg16 | ta91_a28_a32 1 | 镜像本体在，标签缺失；已 docker tag 补标签 | 已处理（§10） |
| 55431 未施加分库角色授权 | data_licence_t_t22 1 | 已在 55431 按 ci.yml:667-681 施加 | 已处理（§10） |
| 测试自身 PGPORT 泄漏 | verify_licence_t_b141 34、ta93_b4 2 | test_ta91_a28_a32:809 直接写 os.environ["PGPORT"]="5432" 不还原，其后文件连 5432 失败（定向复跑复现） | 已知，另派测试修（本轮不改 tests） |
| 缺 redis 镜像标签 redis:7.4.12-alpine | ta91_a28_a32 1 | 测试用标签 + --pull never；本机只有 redis:7-alpine 与无标签摘要，未核对 CI 摘要 | 已知，待编排者裁定（未补） |
| 55431 aia 库残留夹具行 | ta75 等（app.users 11111111-… 及 6 行依赖：daily_reports 1、data_licence_events 4、user_data_licences 1）；pn03 的 699001.SH 已于 §11 删除 | 55431 一次性库残留合成夹具。users 一行因 data_licence_events 只追加触发器无法 DELETE，单事务已回滚。编排者 §12 裁定选 C：留下，记为已知差异；不关触发器，不重建 55431 | box 与 CI 的环境差异，已知；选 C 留下 |
