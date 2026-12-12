# tmux 组权威错题本（docs/tmux/MISTAKES.md）

> **唯一追加入口**：本文件位于 `tmux/board` 分支 `docs/tmux/MISTAKES.md`（由 `cli-queue/done/MISTAKES-DIGEST-1210/digest.md` `#1`–`#79` 全量整理入库；自 `2026-12-12 10:35 MST` 起新错题只追加本文件，原 `digest.md` 冻结备查）。
> **格式口径**：每条编号递增，统一写明「现象｜后果｜规矩｜出处」；接单与返修前对照同域条目，同一条再犯 2 次须升级为脚本或 CI 门禁（`DISCIPLINE.md` 第 44 条）。

## 一、派单与回执（#1–#8）
1. Kimi 窗格 `send` 报 `rc=0`／`STUCK`，回车被路径补全吃掉、尾部插 `.agents/`，消息实际未提交｜派单延误（20:30 反证单实际 20:41 才开工）｜派 Kimi 文本禁写裸路径与句尾英文点；`send` 后必须 `read/capture` 复核输入框已空、消息已进会话，未提交就发 `Escape`＋`Enter` 再读回｜BOARD 12-10 13:49、14:13、20:41、20:51
2. `tmux-bridge` 报 `STUCK` 但消息多已进队列（`capture` 可见 `❯` 行）｜误重发、误判未交｜先 `capture-pane` 复核，不凭 `STUCK` 盲重发｜BOARD 12-10 15:17、15:30
3. 组员完工未发回执、未写 `BOARD/done`，甚至先删 worktree（`G12-ALERT-REVIEW-1209-DS`）｜组长只能扫窗格代收，交付无法核｜完工三件齐＝结果文件＋`BOARD`＋回执；worktree 留到合入/交付后｜BOARD 12-09 22:17
4. 编排者直报窗口 PID 失效，仍记「已直报」｜收尾报告空挂约 1 小时｜只有 `SETVALUE_APPLIED_EXACT`＋`SUBMITTED_INPUT_CLEARED`＋读回清空才算送达，窗口变了先核标题与 PID｜BOARD 12-10 11:33、11:34、12:05
5. 组长误记 `ai.1`「未用 `tmux-bridge` 直发」，实为已直发｜看板记录失真｜回执核送达要留消息 `id`＋时间；更正行写明推翻哪一行｜BOARD 12-09 22:17→12-10 00:25
6. 以「等…结束后再做」口头结束本轮而未挂定时器/未盯终态｜后台任务不主动推进下一棒致空转｜在途单必须挂响应式定时器或由专席盯到终态紧接下一棒｜DIRECTION 12-10 10:15
7. 派单长消息在窄窗格被折行/截断｜按窗格残缺文本施工会漏条件｜复杂卡片落盘为文件，首读核对 `sha256`/行数｜ai1 handoff 12-10
8. `BOARD` 只写本机 `cli-queue/BOARD.md`，未同步提交 `tmux-board` 工作树｜本机与 Git 看板分裂｜两份 `BOARD.md` 必须同轮同时追加并提交推送 `origin/tmux/board`｜BOARD 12-10 15:17

## 二、CI 与 PR 正文（#9–#16）
9. 开 PR 后连续改 PR 正文触发 `edited` 多轮，`cancel-in-progress` 互相取消｜假 `FAILURE`、白烧 runner｜PR 首行固定写「`CI 门禁：见 checks，合入前由组长核｜档位：高/低`」，推前一次定稿，开 PR 后正文冻结，补充一律写评论｜DIRECTION 12-10 14:40；BOARD 12-10 09:26–11:05
10. 首行或回执回填写旧头或前缀重复｜门禁结果对不上固定头｜只认最终 `headRefOid`＋该头最新一轮 run｜BOARD 12-10 10:21、10:34、11:32
11. `backend-shard` 偶发撞 runner 慢速或模板库瞬态锁｜误判代码红、重复改码｜由 `ai.3` 取日志确认为零断言失败瞬态后，等整轮 `completed` 执行 `gh run rerun <id> --failed`｜BOARD 12-10 10:14、10:21
12. 同时有 4 张 PR 在跑 CI，超出「同时跑 CI 的 PR 最多 3 个」｜互相挤占、排队超时｜推前必数在跑 PR CI 槽位，`<3` 才放行推送，其余本地完备候槽｜BOARD 12-10 10:21
13. 换基不自动起新 run 时误用旧 run `gh run rerun`｜`created_at` 早于事件，门禁仍拒｜快进推新 merge 头或 `close/reopen` 触发新轮｜BOARD 12-10 16:04
14. `docs-only` PR 若触及后端全量棘轮遇非确定性行即红｜堵在覆盖率棘轮｜先根治非确定性测试/清单，红轮分片产物不复用｜BOARD 12-10 16:29、16:44、20:20
15. `gh pr create` 遇瞬态 GraphQL 报错未读回校验｜以为已开 PR 实际无单｜开 PR 后必须 `gh pr view` 读回 `OPEN`、`headRefOid` 与 `createdAt==updatedAt`｜BOARD 12-10 10:18
16. 子 worktree 内裸跑部分 `gh` 子命令或传 `/tmp` 失效路径失败｜PR 操作报错｜显式带 `-R ashare-invest-lab/ashare-invest-assistant` 且末尾加 `< /dev/null`｜ai3 handoff 12-10

## 三、工作目录与 worktree（#17–#20）
17. 会话 `cwd` 放在 `/tmp` 或一次性 worktree，目录被删后全部工具报 `ENOENT`｜`ai.5` 12-10 17:06–20:20 停摆｜所有席位启动 CLI 前必先 `cd / && cd -P /mnt/f/ashare-invest-assistant` 固定在主仓｜BOARD 12-10 17:57、20:20
18. 清理临时目录前未确认有无窗格/容器在用｜删掉他人会话或运行证据｜清理前先核在用窗格、进程与归属前缀，只清本人临时资源｜DIRECTION 12-10 20:20
19. 回执/结果未落盘或未合入就删 worktree｜证据与提交丢失｜仅在交付三件齐且分支确认 `MERGED` 后才移除对应 worktree，不删本地历史分支｜BOARD 12-09 22:17
20. 命令以 `cd /tmp` 结尾把持久 shell 带离主仓｜后续相对路径全错｜临时目录操作一律放子 shell `(cd /tmp/... && ...)`｜ai1 handoff 12-10

## 四、评审与核验（#21–#26）
21. 实现人自验（`#920`、`G2` 早期作者兼复审）｜结论失信被打回｜严格执行非作者评审/核验，实现人不签自己的单｜BOARD 12-09 21:53、12-10 09:23
22. 方案复审只看条文自洽，未拿限制条件与候选逐条对撞｜漏「同批多码只能重试其一」返工一轮｜方案反证必须用边界/多码/并发具体输入走通状态机｜BOARD 12-10 05:26、05:30
23. 误拿主仓 `team-b` 旧分支文件代替 `origin/main` 下判断｜前提错误导致指令撤回｜一切源码核对、门禁脚本与行号引用只读 `origin/main`（或目标 PR 头）最新 blob｜BOARD 12-10 08:12、08:59
24. 证据未取全就匆忙拍板导致 2 分钟内改裁｜指令反复｜先让只读席取齐日志/计数/行号硬证再裁定；改裁须写明推翻依据｜BOARD 12-10 16:59、17:01
25. 评审内容 `PASS` 时 CI 尚未终态就被误当成立即可合｜门禁拒合｜严格区分「代码评审 PASS」与「同头双流全绿＋异席签注可合入」｜BOARD 12-10 17:04、17:42
26. 返修单点问题时顺手改动已核过的无关基线｜引入次生回归｜返修前精确列影响面，同口径漏点一并修，已核通过且无关的模块零触碰｜BOARD 12-10 10:29

## 五、环境、权限与终端交互（#27–#36）
27. 未带免确认参数启动受限会话导致 `tmux-bridge send` 被沙箱拦截｜回执发不出只能代收｜重启一律按 `ROLES.md` 带免确认参数，首单前核写权限与 `tmux-bridge` 可直发｜BOARD 12-09 21:46、12-10 08:12
28. CLI 二进制升级覆盖期间启动报 `Text file busy (os error 26)`｜启动失败｜升级安装彻底返回后再拉起会话｜BOARD 12-10 08:12
29. 非特权进程直读 `/root` `0700` 目录报权限错｜切换受阻｜运行树受控入口只由 `ai.0` 按既定受控脚本执行，禁读密钥明文｜BOARD 12-09 22:01
30. Windows `schtasks /Create` 撞 `0x80070005` 拒绝访问｜定时部署阻塞｜不走未授权 Windows 计划任务特权改动，走容器内既有调度或 WSL 用户态受控机制｜BOARD 12-10 17:50、20:20
31. WSL 默认未启系统 `cron` 与 `systemd --user` 总线｜`@reboot` 不自启｜守护核验看实际存活进程与心跳文件，不盲信 crontab 静态条目｜BOARD 12-10 10:21
32. 派重单前未看窗格上下文/额度余量致中途断流｜重做耗时｜派单前扫一眼底栏上下文百分比与额度看守状态｜BOARD 12-09 21:53、12-10 01:37
33. `opencode`（`ai.6`）按 `Esc` 退不出会话｜旧会话残留｜`opencode` 退出统一用 `Ctrl-C`；`Kimi/mcode` 退出统一用 `/exit`｜BOARD 12-10 14:53、15:13
34. 对 `/mnt/f/workspace/team` 全树无差别 `grep`｜跨 DrvFS 超时且可能扫到敏感样本目录｜只检索明确白名单子目录 `cli-queue/done/`、`cli-queue/handoff/` 与 Git 仓受控路径｜ai5 handoff 12-10
35. 向裸 bash shell 用 `tmux-bridge send` 发送命令带入桥前缀致 `command not found`｜启动命令失败｜裸 shell 起 CLI 一律用 `tmux send-keys -t <pane> '...' Enter`，进了 Agent 会话才用 `tmux-bridge send`｜BOARD 12-10 14:23
36. Kimi 闲置弹出四选一框时误选 `Continue as-is`｜每轮重发全量历史迅速撑爆上下文｜选默认 `Compact and continue` 或在 `>50%` 时写交接干净重开｜BOARD 12-10 16:23

## 六、2026-12-11 至 12-12 工程与调度新增错题（#37–#79）
37. 门禁正则为兼容前缀说明在 `ai.N｜` 与 `可合入` 之间放宽为非空白 `[^...]*?`（`#951@7847e57f`）｜`ai.0｜上轮引用 > 可合入...` 与 `ai.0｜暂不签 可合入...` 端到端误判 `rc=0` 放行合入｜安全门禁锚点间隙只准纯空白 `[ \t]*`（结构化锚定优于关键词黑名单），评审补充说明一律换行写在签注行外｜done/DISC-A5-MERGE-GATE-1211/xcheck-ai7.md
38. 静态字面量证券码扫描按单行文本拼接，漏跨行隐式拼接、反斜杠续行、透明括号 `"a"+("b")`、八进制转义与模板串直接插值（`#951@7847e57f`）｜拆成两段三位串的多行/括号静态拼接在 CI 与 `scan_github` 均 `0` 违规绕过｜词法层必须跨空白/换行/反斜杠续行及透明括号折叠相邻静态字符串字面量，并解码八进制转义与模板内嵌六位数｜done/DISC-A5-MERGE-GATE-1211/redteam-kimi.md、xcheck-ai7.md
39. 误把 `mcode`（`%4` `ai.3`）底栏 `Ctx XX%`（实为 `Context XX% left` **剩余**比例）当成已用比例触发 `>50%` 轮换｜半小时内重启 3 次打断会话连续性｜`mcode` 仅在底栏 `left < 50%`（即已用 `>50%`）或连续运行 `>4h` 或确发 `uv_cwd ENOENT` 时才重启，严禁在剩余 `>50%` 时轮换｜用户 12-11 10:36 MST 追问核实
40. `PR #958@f1f37cbb` 修改共享终端组件 `WatchTable.tsx` 后仅本地跑 113 条定点测试推 PR，远端全量 `vitest` 抓出 3 个既有终端测试文件 5 例回归｜PR 推后返修 1 次｜凡改动共享前端组件（`WatchTable`/`TerminalPage`/`DataGrid`/`ReportGapDetails`/公共查询 Hook）推 PR 前必须本地跑全量 `pnpm exec vitest run`（3065 例 <2m）｜PR #958 12-11 11:49 MST
41. `mcode`（`%4` `ai.3`）持久 `run_code` worker 在顶层 `cd` 进入临时 worktree 后直接执行 `git worktree remove`，导致会话级 `process.cwd` 指向已删目录触发 `uv_cwd ENOENT`｜会话工具全部报 `uv_cwd ENOENT` 被迫恢复重启｜在 `mcode` 中操作临时目录/worktree 必须用子 shell `(cd "$TMP_WT" && ...)`，且执行 `git worktree remove` / `rm -rf` 前必须先在顶层 `cd /mnt/f/ashare-invest-assistant` 并 `pwd` 校验｜`%4` 12-11 12:12 MST
42. `PR #961` 作者本地跑裸 `tsc --noEmit` 与 `pnpm run build` 全绿，但 CI `pnpm run typecheck` 在 `tsconfig.test.json` 报 `TS2322`｜solution 型 `tsconfig.json` 裸跑 `tsc --noEmit` 检 0 文件假绿、`build` 漏检测试配置，致线上返修 1 次｜前端改动推前及评审必跑 `pnpm run typecheck`（覆盖 `app ∧ node ∧ test` 全三段），严禁以裸 `tsc --noEmit` 代替｜`#961` 12-11 13:05 MST
43. `3B-B2` 本地头 `83b7762e` 推前 A 席（`ai.0`）隔离 PG 探针抓出两项阻断：① `daily_snapshot.py` 在标的日线缺失或晚于 `17:30` 时整股提前 `continue` 误吞不依赖价格的 `F45` 标量；② `dimensions.py` 对 `basis.versions` 仅判真值未验非空有效元素｜推前拦下（0 浪费远端 CI）｜多指标聚合快照禁止因单腿缺失而整股跳过无该腿依赖的指标；证据链列表字段（`versions` 与 `pit_basis`）须对称做非空列表及元素有效性校验｜`3B-B2` 12-11 13:13 MST
44. `3E-A2A` 本地头 `c27291b2` 推前 A 席（`ai.0`）探针抓出 `daily.py` 在 `owned` 快照路径仍读旧 `instrument.factors`，漏用 `reports.adjustments.frozen_factors()` 读取 S2-C3 冻结复权证据致 `18:00` 求值误报缺输入｜推前拦下（0 浪费远端 CI）｜消费冻结快照的新链路必须实跑 `prepare_owned_snapshot()` 端到端链路并通过 `reports.adjustments.frozen_factors()` 复核同证因子｜`3E-A2A` 12-11 13:29 MST
45. `S2-BARS-READ` 本地头 `c0ad1f5a` 推前 A 席（`ai.0`）探针抓出默认 28 位 `Decimal` 先乘后除跨页尾差，以及已过期旧证照未发布因子覆盖当前活跃证照真实拒绝码｜推前拦下（0 浪费远端 CI）｜高精度 `Decimal` 乘除换算须用有理数约分或足够宽 `localcontext` 消除中间舍入；换证回落诊断严禁覆盖当前证照自有有效拒绝结论｜`S2-BARS-READ` 12-11 13:38 MST
46. `S2-BARS-READ-FIX1` 本地头 `2feece7b` 用 `Decimal(scaled).scaleb(-places)` 输出有理数约分十进制，超 28 位有效数字时仍被默认 `Context.prec=28` 截断舍入｜推前 A 席（`ai.4`）探针拦下｜在 Python `decimal` 中构造任意位精确有限十进制禁止调 `.scaleb()` 等受 `Context.prec` 约束的算术方法，必须用上下文无关元组构造 `Decimal((sign, tuple(map(int, str(abs_int))), -places))`｜`S2-BARS-READ` 12-11 14:12 MST
47. `OPS-8080-DAILY-CHECK-PLAN` v4.3.1 修改 SQL 判据时未在现役 PG `READ ONLY` 实跑自检，误对表所有者 `aia` 断言无 `UPDATE/DELETE` 权限且未绑定触发器事件位掩码｜非作者实跑复验退回 1 次｜运维只读巡检 SQL 提交前必须在 `BEGIN TRANSACTION READ ONLY ... ROLLBACK` 实跑核对，按实际角色模型验最小权限并绑定触发器事件与拒绝函数｜`OPS-8080-V431` 12-11 15:35 MST
48. `OPS-8080-DAILY-CHECK-PLAN` v4.3.2 用位与子集 `(t.tgtype & 27) = 27` 匹配触发器事件，会放行额外夹带 `INSERT` 位的错误触发器｜假桩反证可混过｜PostgreSQL `pg_trigger.tgtype` 校验不可变触发器必须用精确相等 `t.tgtype = 27`（`ROW+BEFORE+DELETE+UPDATE`）与 `t.tgtype = 34`（`STATEMENT+BEFORE+TRUNCATE`），禁用位与子集判断｜`OPS-8080-V432` 12-11 15:39 MST
49. `GAP24-RECONCILE` 初稿引用旧行号、PR 归属错位且未区分「生产读口已接通」与「按设计边界诚实折叠披露」｜Kimi 交叉复核退回 1 次｜对账文档所有行号与 PR 归属必须对目标 commit 实跑 `git show`/`git log` 核实，严格区分接通项与合规折叠项｜`GAP24-XREVIEW-KIMI` 12-11 15:39 MST
50. `PR #967@064adadd` 扩展 `BarsResponse` 时改写了既有拒绝分支的 `ValueError` 短语，未 `rg` 全仓 `tests/` 对该短语的 `pytest.raises(match=...)` 断言｜远端 `shard (3)` 4 例正则匹配失败退回 1 次｜修改任何共享模型或校验器异常文案前，必须 `rg` 全仓 `tests/` 既有错误消息正则断言并纳入本地必跑集，非必要不改既有拒绝短语｜`PR #967` 12-11 15:44 MST
51. `PR #967` 初稿直接查 PG 专属 `information_schema.columns` 未兼容 SQLite 内存单测 `test_b04_bars.py`，且在 `shard (3)` 先红、`shard (1)` 未终态前抢推 `FIX1`｜多跑一轮 CI｜① 跨方言路径查元数据须先判 `conn.dialect.name == "postgresql"` 或用 `sa.inspect`；② 单分片途中红灯拟推修复前，必须等在途分片落定并横扫同模块全仓 `tests/` 本地跑通｜`PR #967` 12-11 15:49 MST
52. `PR #968@8ecf642d` 预检校验了非开市日，但送前 `authorised` 回调未重核当前上海日期 `== 启动锁定日`（跨午夜仍可发包），且 `dry-run` 未与 `apply` 共用子集/摘要校验函数｜A 席实跑探针退回 1 次｜同日/同时窗外呼批处理的送前回调必须重核时区感知业务日 `== 启动锁定日` 并补跨午夜负例；`dry-run` 与 `apply` 必须共用同一强校验函数｜`PR #968` 12-12 00:31 MST
53. `GAP1-1d` 本地头 `5f2355d8` 用 `stats.get("reserved") == stats.get("settled")` 判结算闭合，未排除两键同缺 `None == None` 恒真｜推前 A 席（`ai.4`）反证拦下｜状态机结算闭合谓词严禁直接比较两个可空 `.get()` 返回值；有发送痕迹时必须强核 `reserved/settled` 同为正整数且相等并绑定双终态｜`GAP1-1d` 12-12 00:57 MST
54. `3C3D-G1` 初版方案硬依赖未合入兄弟 PR 符号、无出处覆盖门槛未标「参数未验证」、拟向 `extra="forbid"` 的 `daily_reports.body` 塞扩展字段｜B 席（`ai.7`）评审退回 1 次｜并行小 PR 禁硬依赖未合入兄弟符号；无出处阈值必标「参数未验证」；归档扩展元数据一律进 `daily_reports.summary`＋`input_hash`｜`8080-3C3D-G1` 12-12 01:10 MST
55. `8080-SIG` 契约 v3.2 同时要求仓内预冻固定 `expected_config_hash` 又把运行时随机主键 `card_version_id` 编入哈希输入致跨库恒失配，且漏列 `intraday/engine.py`｜A 席（`ai.0`）最小探针拦下｜含运行时数据库主键的配置验真须由仓内规范模板代入经核实的 `card_version_id` 做三方摘要相等校验，禁预冻含随机主键的静态全量哈希｜`8080-SIG` 12-12 01:14 MST
56. `PR #968` `FIX1@1d6c4e50` 六分片全绿但后置 `backend` 覆盖率棘轮差 3 行失败｜返修补防御分支时未单跑 `--cov` 核新增行覆盖率｜向覆盖率棘轮保护模块新增分支后，推前必跑 `pytest --cov=<受改模块> --cov-report=term-missing` 确认新增可执行行覆盖率 `≥92%`（严禁降基线）｜`PR #968` 12-12 01:15 MST
57. `PR #970@4a36af27` 在 `/api/v1/terminal` 顶层增键未 `rg` 全仓精确 `.keys()` 契约单测，且对盘历空表抛错、把夹具默认墙钟 `created_at > as_of` 误当回滚清空持仓｜远端四分片红灯退回 1 次｜改核心共享读口顶层结构前必 `rg` 全仓 `.keys()` 断言并跑隔离 PG；盘历空表保守降级为 `stale`，PIT 拒证严禁误伤历史夹具默认墙钟 `created_at`｜`PR #970` 12-12 01:16 MST
58. `MKT-PHASEA` 本地头 `bfaf03ee` 改变逐指数缺口去重细则并在报告披露，但未同 PR 更新 `docs/api-contract.md` 对应行｜Kimi 对账推前拦下｜凡获批变更对外 API 字段或去重语义，必须同 PR 同步 `docs/api-contract.md` 并更新文件计数｜`8080-MKT-PHASEA` 12-12 01:29 MST
59. WSL 执行全局 `git worktree prune` 时，因跨 Windows/WSL 路径视角与早期未加 `locked` 标记致在途 `.git/worktrees/*` 注册项被误裁｜当场全量恢复并全加 `locked`｜共享主仓下所有长期与在途 `.worktrees/*` 一律 `git worktree lock`；合入后只对该单一目录 `unlock + remove`，**严禁多席并行期间跑全局 `git worktree prune`**｜`WORKTREE-LOCK` 12-12 01:41 MST
60. `8080-SIG` 早期本地实现直读生产镜像不带的仓根 `docs/strategies/cards/`、传错导入键致读空规则 `{}` 空跑｜A 席（`ai.0`）探针连拦两轮后按 `DISCIPLINE:43` 改派 `ai.4` 闭合｜后端运行时严禁依赖未打入 `backend.Dockerfile` 的仓根 `docs/`；盘后求值单测必须断言编译规则数 `>0` 且经真实 `prepare_owned_snapshot()` 产出候选信号｜`8080-SIG` 12-12 01:49 MST
61. `GAP1-1a` 本地头 `a398f293` 对齐了只读回执路径 `/run/aia/receipts/`，但漏核同模块写侧 `_halt_path` 仍走只读工作目录下的相对路径 `var/`（触发必抛 `EROFS`）｜推前 B 席（`ai.7`）结合 `docker inspect` 拦下｜改容器路径必须对照生产容器 `Mounts` 与只读 `WorkingDir` 对称核验读路径（`:ro`）与写路径（`/run/aia/state:rw`）｜`8080-GAP1-1A-PATH` 12-12 02:04 MST
62. `PR #970` `FIX1@2ca10898` 修好 39/40 处失败，唯漏 `test_tt22_baselines.py:159` 显式传 `?account_id=` 时响应顶层 `account_id` 未回填所选子账户｜单点补齐后全绿｜触及多账户聚合路由时必须在完整里程碑开启环境跑通 `test_tt22_baselines.py` 全函数（`0 skipped`），核显式 `?account_id=` 与响应顶层绑定｜`PR #970` 12-12 02:05 MST
63. `PR #972@611344d5` 改 `ingest/daily_bars.py` 后漏跑该文件 SHA-256 钉值单测 `test_r3a_risk_and_amount_pg.py` 与多日回滚边界 `test_daily_bars_multiday.py`｜远端 `shard (1)` 拦截｜凡改 `ingest/daily_bars*` 或 `marketdata/daily_bars.py`，推前必跑 `test_daily_bars_multiday.py` 与 `test_r3a_risk_and_amount_pg.py`｜`PR #972` 12-12 02:27 MST
64. `3C3D-G2` 初版契约未全文检索 `f.main_net_20d` 既有 `T-R106` 次日可用裁定导致采集禁窗与日报截点时序自锁，且改 `T-A219` 正文漏同步同文验收节｜Kimi 反证拦下｜特征立项前必 `rg` 全仓既有 `T-R*` 时点裁定并推演采集→截点可达性；改规范条款必通读同文验收节一并同步｜`8080-3C3D-G2` 12-12 02:13 MST
65. `8080-SIG` 本地头 `12aaa901` 在 `candidate_signals.py` 先按库内旧状态 `WHERE` 过滤分页、后在输出层把失权项改写为 `blocked` 致筛选与输出自相矛盾｜推前 A 席（`ai.0`）探针拦下｜运行时权限/开关动态覆盖状态必须前置到查询过滤、计数与游标分页同一判定层，禁先筛后改｜`8080-SIG` 12-12 02:37 MST
66. `N11b` 本地头 `a604b153` 在 `close_recon.py` 对早到无证停牌行未先判 `is_final` 致与 `recovery` 状态分裂，且漏跑仓根 `ruff check tests/`｜推前 A 席（`ai.4`）拦下｜终值判据在 `recovery` 与 `close_recon` 必须统一先判 `is_final`；本地 Ruff 必须同时扫 `src/backend` 与受改 `tests/`｜`8080-GAP1-N11B` 12-12 02:38 MST
67. `PR #970@aefff57a` 总覆盖率通过但 `importing` 单列子包覆盖率差 1 行未过棘轮｜远端汇总步拦截｜凡触及 `scripts/ci/coverage-baseline.json` 单列子包（`domain`/`importing`/`signals`），推前必单跑该子包 `--cov` 确保新增可执行行覆盖率不低于该子包棘轮线（建议 `100%`）｜`8080-P0-ACCOUNT` 12-12 02:59 MST
68. `3C3D-G2` 本地头 `71caf978` 外部 JSON 转 `Decimal` 仅核 `is_finite()` 未限指数上界致超大科学计数文本触发 `decimal.Overflow`｜推前 A 席（`ai.0`）拦下｜外部数值转 `Decimal` 必显式限制 `adjusted()` 量级与小数位（对齐库列 `numeric(20,4)`），且可选分档异常须与主力档隔离｜`8080-3C3D-G2` 12-12 03:15 MST
69. `3C3D-G1` 本地头 `259d6f01` 先逐日 `Decimal` 除法再求均值致 `0.40` 边界被舍入误判，且读口漏核 `(owner, cutoff)` 同证｜推前 A 席（`ai.0`）拦下｜比例均值跨阈值比较必用整数分子/分母交叉相乘有理数精确比较（仅展示层舍入）；公共读口必强核 `(owner, cutoff)` 同证｜`8080-3C3D-G1` 12-12 03:35 MST
70. `PR #976@5f9055ef` 在 `signals.service.write_candidate` 新增查询使固定响应队列假连接单测（`restriction_fakes.py`）错位，且 `signals` 子包少覆 2 行｜`ai.3` 推前实跑截获｜改核心服务函数除跑新PG用例外，必 `rg <func_name> tests/` 实跑全仓既有无库假连接 `unit/` 用例，并核单列子包新增行 `100%` 覆盖｜`8080-SIG` 12-12 03:48 MST
71. `3C3D-G3` 本地头 `6c4a1a19` 补采槽未以同日首采失败为前置，且网络回包时间畸形时遗留 `outbox queued` 未落终态｜推前 A 席（`ai.0`）拦下｜补采槽必以同日首采未达成为硬前置；已发网络包无论响应是否畸形必须推至确定性终态（`failed`/`rejected`），严禁遗留 `queued`｜`8080-3C3D-G3` 12-12 03:52 MST
72. `SYNC-1212B` 走查报告首行保留首次失败的 `BLOCK` 未随追加复核更新，而回执/直报写成 `PASS/DONE`，且仅凭旧归档解释日报缺 `cash_as_of`｜编排者 `04:30 MST` 纠偏｜① 任何回执与组长直报的结论词（`DONE`/`PASS`/`BLOCK`/`PARTIAL`）必须与落盘报告首行逐字一致，结论变化先改报告首行；②「新生成才生效」的改动必在隔离库端到端实跑新生成＋API 读回验证｜`SYNC-1212B` 12-12 04:30 MST
73. `PR #977@8d3b8082`（`3C3D-G1`）在无库假连接冒烟 `test_tt119_daily_usable_http.py` 撞 `SimpleNamespace` 缺 `.is_open` 属性抛 `500`｜`ai.7` 秒级抓出快进 `FIX1`｜与 `#70` 同类第 2 次：凡改 `market_overview`/`terminal`/`portfolio`/`daily_reports`/`signals` 等核心路由或聚合读口，推前固定必跑无库假连接 HTTP 冒烟 `pytest tests/backend/unit/test_tt119_daily_usable_http.py`（仅 2 秒）｜`PR #977` 12-12 04:44 MST
74. `PR #979@7bf7a447`（`N11b`）收紧 `effective_daily_bars` 来源过滤时漏兼容无许可合成夹具 `source IS NULL`，且误把沪深300指数源 `"mairui_index"` 当成个股源 `"mairui"`｜`ai.7` B 席抓出快进 `FIX1`｜收紧 `source/source_licence_id` 过滤必抽共用谓词对称兼容无证夹具 `source IS NULL`，且查 `market.daily_bars` 必须区分个股源 `"mairui"` 与指数源 `"mairui_index"`｜`PR #979` 12-12 05:32 MST
75. `IDXUNIT` 阶段 B 本地头 `50876279` 锁了指数专口却未锁 `market_overview.py` 盘中/缺行普通行情回退分支，致未放行指数仍从普通行赋非空 `amount`｜`ai.4`＋`ai.0` 双席推前反证拦下（0 浪费远端 CI）｜引入专口/白名单门禁时必须全文清查旧回退/缓存/盘中旁路（fallback path）是否仍给同一受保护字段赋值｜`8080-IDXUNIT-PHASEB` 12-12 05:51 MST
76. `04:33–06:53 MST` 组长持续推进多单但未当轮推送 `origin/tmux/board:docs/tmux/BOARD.md`，且等 `main` 重跑期间未在 `BOARD` 写明暂缓切 `8080` 理由与 ETA｜编排者 `06:55 BOARD-SYNC-1212` 纠偏｜每个阶段结果（PASS/FAIL、开 PR、合入、续派）当轮双写两份 `BOARD.md` 并 `git push origin tmux/board`；合入后当轮切 `8080`，确需暂缓必当轮在 `BOARD` 写明具体理由＋预计切换时间｜`BOARD-SYNC-1212` 12-12 06:57 MST
77. `FULLAUDIT` 第二阶段探针初稿路由缺 `/market` 前缀、表 schema 误写 `app.*`、首行缺 `8080@<SHA>`＋MST 时间，且 WSL 调 Windows `.exe` 未加 `< /dev/null` 易挂起｜切树前 `Kimi` 反证拦下修复｜走查脚本实跑前必核路由装饰器与 Alembic `schema=` 并对异常非零退出聚合；审计盘点首行必含 `8080@<SHA>`＋MST 时间并经异席会签；WSL 调 `gh.exe`/`powershell.exe` 末尾必加 `< /dev/null`｜`FULLAUDIT-VERIFY-1212` 12-12 06:46 MST
78. `SYNC-1212D/E` 走查与 `stage2-prep` 误查 `0001` 历史空表 `market.financial_reports`（0 生产写入方；`1a` 实写 `financial_report_versions` 与 `financial_capital_versions`），且 `psql` 缺 `-v ON_ERROR_STOP=1` 与非空整数硬校验致双空相减 `delta=0` 假绿｜切树前非作者 `ai.1` 离线反证拦下修复｜① 验收落库表名必从写入消费器 `INSERT` 目标反推，禁按 `0001_baseline` 猜表；② Shell 算 `$((after-before))` 前必加 `psql -v ON_ERROR_STOP=1` 并正则硬核 `^[0-9]+$`｜`8080-XCHECK-SYNC1212E-WALKPREP` 12-12 08:30 MST
79. `ai.6`（`%62` 唯一盯 CI 席）报完上一波双绿后，组长合入 `#977/#982` 产生新 `main` 头时仅更新了 `ai.7` 而漏当轮续派 `ai.6` 新盯守单，致 `ai.6` 空等超 30 分钟｜编排者 `09:38 IDLE-AI6` 提醒后当轮补派登板｜每次合入 PR 产生新 `main` 头或任何在途 PR 换头时，必须同一回合向 `ai.6(%62)` 续派带精确 `SHA + runId` 的盯守单并登板｜`IDLE-AI6` 12-12 09:38 MST
80. `1214-EVIDENCE-INDEX-AI6` 首版用 1c 早期 BLOCK 描述现状，漏查串行执行与异席复核的 PASS｜会误报常驻卡未就位、混淆装卡和后续实产验收｜同项按版本与时间核对执行及复核记录，区分早期阻断、已解事项、待验产出｜2026-12-12 10:45 MST，`done/8080-GAP1-1212/{result-nov13-and-1a1c-ai0,xcheck-nov13-1a1c-exec-kimi}.md`。
81. `S2-19BARS-XCHECK-AI2-1212` 反证预备稿把编排分支 `44d56990` 用作实现基准｜该树缺实际调度实现，替换审计也有差异，无法据此签注｜在报告中分开写裁定来源、实现 SHA 与运行版本，反证前先对齐目标实现；ai.2 已按 `ea9a9c2b` 重核｜2026-12-12 10:47 MST，`done/8080-GAP1-1212/xcheck-s2-19bars-ai2.md` v2。
82. `SYNC-1212E` 登录走查 FIX2 对 `/api/v1/signals` 漏传必填 `security_code`，实测 HTTP 400｜SIG 与后续 G1、G2、G4 未完成，不能据此判页面回归或整单通过｜对照目标树路由签名逐条查必填参数及范围，覆盖后续请求；仅补参数，保持全部断言，分记首跑和复跑证据｜`ea9a9c2b:src/backend/app/api/v1/signal_events.py:27` 与 `done/SYNC-1212E/walk-prep-kimi.md:42`。
83. S2 19 格首稿允许换标识重试，只在事后统计总量，漏掉全池拒绝可能不产生任务｜累计上限可能被突破，静默拒绝不能及时停发｜发前核同一预算、计入未知和在途、逐页结清且禁止重试；无任务时须判明前置条件、全池拒绝与当班处置｜`done/8080-GAP1-1212/{s2-19bars-readiness-ai0,xcheck-s2-19bars-ai2}.md`。
84. 深成指旧比对的相对差小于 10⁻⁹ 被解读为绝对差不足 1 元且出自舍入｜可能据弱证据放宽精度｜按公开值约 8623 亿元换算，现有界限只到约 862 元，绝对差和成因仍未知；报告须区分零命中、多解与不同口径，核查时间按实际记｜2026-12-12 10:59 MST，`done/8080-FULLAUDIT-1212/idxunit-sz2-ai3.md`。
85. S2 修订卡把替换终态简写成单个字段，且离线样例未覆盖本机历史记录缺页账的情形｜直接套用会误验审计结果，遇既往尝试范围不明也无法放行｜读写前先核目标集历史保护；验收对照 `ea9a9c2b:src/backend/app/marketdata/daily_bars.py`，每个替换 ID 须恰有一个 `kind=replace_result` 且 `value=committed` 终态｜`done/8080-GAP1-1212/{xcheck-s2-19bars-zero-ai2,s2-19bars-preflight-ai0}.md`。
86. `FOCUS-GAPS-AI3` 初稿以终端行的 focus 标记计数代替“今日关注”页面｜不能说明 /today 上哪些提示仍缺，容易误报整页为空｜先从导航映射到页面，再逐项查请求、组件和缺失键；已有本机只读接口与新增对外端点分别判断｜`ea9a9c2b:src/frontend/src/app/nav.ts:4,6`、`src/frontend/src/pages/today/TodayPage.tsx:28`。
87. S2 正式入口预检查询把匹配串内冒号当成参数，导致首槽前中断｜无预约、入队或实发｜以绑定值或明确后缀比较，并在占额前跑通无副作用的整套查询；若已占额或结果不明立即停，不得恢复为未用｜`done/8080-GAP1-1212/s2-19bars-b-exec-ai0.md`。
88. 收盘验收仅要求库内候选与页面建议二者之一有值，可能在用户看不到信号时通过｜原正负例全过仍漏 5 类错误，且进程默认代理会影响本机请求｜分别核目标日候选、建议列表和终端同一条目及其策略/日期，三处齐备才通过；固定回环并隔离代理与重定向，严禁向外发送登录数据｜`done/IDLE-FILL-1212/postclose-fix1-xreview-ai3.md`。
