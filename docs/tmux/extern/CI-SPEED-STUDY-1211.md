# CI-SPEED-STUDY-1211｜CI 提速分析

仓库 ashare-invest-lab/ashare-invest-assistant，只读基线 origin/main@c86645b2。计时使用 UTC，报告日期为 2026-12-11。研究代码、数据和报告均位于 out/。

## 一、结论摘要

- **最慢分片与整轮耗时是两个指标。** #943 合入后的 6 轮成功 main push，最慢分片都是 0 号，P90 **30.9 分钟**，当前样本达到 ≤32 分钟目标。同一时期 6 轮成功全量 PR 的最慢分片 P90 **29.5 分钟**。样本仍小，采用最近秩法时这两个 P90 都等于最大值。
- **main 的 43.0、50.8 分钟主要由工作流同组等待拉长。** 首个 job 分别在创建后 **14.7、19.3 分钟**才创建，随后等 runner 约 **3、2 秒**。20 轮 main 中还有 **4 轮取消且无 job**，与同组只保留一个 pending 的行为吻合，暴露了合入后全量兜底的缺口。
- **PR 最慢的一轮卡在 main 覆盖率基线。** 48810566252 整轮 **48.4 分钟**，其中等精确 main 制品 **24.7 分钟**。制品验明来源为 48810031821。近期主线的 0 号片 CD03 **418 条用例**累计用时 **24.5–28.0 分钟**，优先测逐用例建库与迁移。
- **先保住每次 main push 的全量执行，再缩短 CD03 的测试准备。** 成功全量 PR 的实测 P50/P90 为 **26.4/48.4 分钟**，保守 **24.1/32.4**，乐观 **21.7/23.6**。节省为未验证情景，包含两个必需检查的完成时间，真人评审及合入队列等待另计。

## 二、实测数据

### 采样与口径

以 gh run list --workflow ci --limit 20 固定混合样本，得到 14 轮 PR、6 轮 main。另各取最新 20 轮 pull_request 和 push --branch main，去重后共 40 轮。每轮用 gh run view ID --attempt 1 --json jobs,attempt,createdAt,startedAt,updatedAt,status,conclusion 取 job/step，再用 REST attempt jobs 的 GET 取 job 创建及 runner 元数据。两边 job ID 全部对齐。12 个 job 的开始或完成时间存在差异，job/step 统一用 REST。工作流统一用 view，列表与 view 的两个创建时间相差 1 秒，另有 6 个更新时间有差异。job 采集结束约为 16:15 UTC。 [GitHub workflow jobs REST](https://docs.github.com/en/rest/actions/workflow-jobs?apiVersion=2022-11-28)

- 整轮为 run createdAt 至 updatedAt，PR 的 CI 门禁为 run 创建至 main-pr-ci-complete 完成。另按相同 SHA 和触发时刻配对 secret-scan，以两轮较晚的 workflow 更新时间代理两个必需检查的完成。进行中的运行进入状态及并发统计。
- “到 job 启动”为 run 创建至 job 开始，含工作流排队和 DAG 依赖。另列 job 创建前等待、job 创建至开始的 runner 等待代理、job 开始至完成的执行时间。跳过、未分配 runner 的记录保留在原始表。执行分位数主体用 workflow 成功且六片全部成功的轮次。P50 取中位数，P90 用最近秩 ceil(0.9 × n)，逐轮取最慢片再算分位数。
- “pytest + 覆盖率”还含测试包安装、收集和制品生成。JUnit 的 testcase.time 默认包含 setup、call、teardown，72 个制品补足用例累计量。服务启动的 Initialize containers 汇总拉取及健康检查。浏览器准备 step 合计 pnpm 安装、系统依赖与浏览器下载。 [pytest JUnit 时间口径](https://docs.pytest.org/en/stable/how-to/output.html#creating-junitxml-format-files)

### 样本及整轮指标

整轮及最慢分片列为 **P50/P90/最大，分钟**。混合样本与分事件样本重叠。

| 样本 | 状态 | 整轮 | 逐轮最慢片执行 |
|---|---|---:|---:|
| 最新 20 混合 · PR | 1 进行中、2 取消、6 成功、5 失败 | 24.5/30.6/48.4 | 22.8/29.1/29.5 |
| 最新 20 混合 · main | 1 进行中、5 成功 | 31.8/50.8/50.8 | 30.3/30.9/30.9 |
| PR 最近 20 | 1 进行中、3 取消、10 成功、6 失败 | 25.0/40.8/48.4 | 23.1/31.1/39.5 |
| main 最近 20 | 1 进行中、14 成功、4 取消、1 失败 | 30.7/61.3/67.5 | 30.3/42.8/43.9 |
| PR 成功全量 | 9 成功 | 29.6/48.4/48.4 | 27.3/39.5/39.5 |
| main 成功全量 | 14 成功 | 37.4/61.3/67.5 | 30.4/42.8/43.9 |
| PR #943 时间点后成功全量 | 6 成功 | 26.4/48.4/48.4 | 23.0/29.5/29.5 |
| main #943 合入起成功全量 | 6 成功 | 31.5/50.8/50.8 | 30.0/30.9/30.9 |

全状态行含提前失败、取消及轻路由的已完成时长。#943 于 08:46:38 UTC 合入（d7a6a571）。JUnit 核实此后的 6 轮全量成功 PR 与 6 轮全量成功 main 均为 0 号片只跑 CD03。各 PR 的工作流版本可能不同。 [#943](https://github.com/ashare-invest-lab/ashare-invest-assistant/pull/943)

- **最新 20 混合**　48821145060、48820870549、48819763096、48810566252、48810031821、48805617037、48804135875、48802510402、48801020816、48797464603、48796647950、48792762417、48792614701、48785902501、48783752516、48778878324、48763635459、48763018786、48756070714、48750283048。
- **最近 20 轮 PR**　48820870549、48819763096、48810566252、48804135875、48801020816、48797464603、48796647950、48792762417、48792614701、48785902501、48778878324、48763635459、48756070714、48750283048、48743311756、48739932923、48737564056、48736979767、48734736319、48730437795。
- **最近 20 轮 main push**　48821145060、48810031821、48805617037、48802510402、48783752516、48763018786、48747899478、48740838225、48731167790、48728963146、48726881888、48723361211、48721226311、48720695605、48719994145、48714525733、48713825572、48705601964、48670780406、48657623819。

近 5 轮成功 main 按时间排序，对齐用户提供的 28、31、31、42、50 分钟。

| Run ID | 创建 UTC | 首个 job 创建前（分） | 首个 job 等 runner（秒） | 最慢片执行（分） | 整轮（分） |
|---|---|---:|---:|---:|---:|
| [48763018786](https://github.com/ashare-invest-lab/ashare-invest-assistant/actions/runs/48763018786) | 10:22:30 | 0.00 | 3 | 27.78 | 28.65 |
| [48783752516](https://github.com/ashare-invest-lab/ashare-invest-assistant/actions/runs/48783752516) | 12:35:15 | 0.02 | 3 | 30.27 | 31.13 |
| [48802510402](https://github.com/ashare-invest-lab/ashare-invest-assistant/actions/runs/48802510402) | 14:27:20 | 0.02 | 3 | 30.90 | 31.80 |
| [48805617037](https://github.com/ashare-invest-lab/ashare-invest-assistant/actions/runs/48805617037) | 14:44:26 | 14.70 | 3 | 27.38 | 42.95 |
| [48810031821](https://github.com/ashare-invest-lab/ashare-invest-assistant/actions/runs/48810031821) | 15:08:03 | 19.33 | 2 | 30.45 | 50.80 |

### 六片耗时

下表每个数格依次为 **P50/P90/最大，秒**。到启动含依赖，故 main 的 P90 可以在 runner 等待只有几秒时仍超过 19 分钟。两组均取各自最近 20 轮中的成功全量运行。

| 事件（每片 n） | 分片 | run 创建→启动 | job 创建→启动 | job 执行 | pytest step |
|---|---:|---:|---:|---:|---:|
| PR（9） | 0 | 27.0/49.0/49.0 | 5.0/20.0/20.0 | 1324.0/2371.0/2371.0 | 1203.0/2216.0/2216.0 |
| PR（9） | 1 | 25.0/49.0/49.0 | 4.0/27.0/27.0 | 1250.0/1715.0/1715.0 | 1138.0/1604.0/1604.0 |
| PR（9） | 2 | 22.0/96.0/96.0 | 3.0/87.0/87.0 | 1283.0/1776.0/1776.0 | 1175.0/1661.0/1661.0 |
| PR（9） | 3 | 20.0/80.0/80.0 | 3.0/71.0/71.0 | 948.0/1369.0/1369.0 | 838.0/1262.0/1262.0 |
| PR（9） | 4 | 22.0/52.0/52.0 | 3.0/43.0/43.0 | 925.0/1326.0/1326.0 | 813.0/1194.0/1194.0 |
| PR（9） | 5 | 22.0/68.0/68.0 | 3.0/59.0/59.0 | 880.0/1365.0/1365.0 | 745.0/1252.0/1252.0 |
| main（14） | 0 | 14.5/1176.0/1435.0 | 3.5/9.0/11.0 | 1306.0/1827.0/1854.0 | 1161.0/1681.0/1702.0 |
| main（14） | 1 | 15.5/1169.0/1464.0 | 3.0/10.0/35.0 | 988.0/1366.0/1423.0 | 871.0/1243.0/1309.0 |
| main（14） | 2 | 33.0/1170.0/1439.0 | 3.5/18.0/31.0 | 1512.5/2569.0/2636.0 | 1399.5/2463.0/2531.0 |
| main（14） | 3 | 28.0/1170.0/1468.0 | 3.5/32.0/39.0 | 1104.0/1686.0/1873.0 | 978.0/1567.0/1750.0 |
| main（14） | 4 | 38.5/1169.0/1498.0 | 3.0/45.0/69.0 | 898.5/1319.0/1367.0 | 792.5/1215.0/1247.0 |
| main（14） | 5 | 17.0/1170.0/1439.0 | 3.0/10.0/11.0 | 888.5/1106.0/1127.0 | 767.0/1009.0/1016.0 |

#943 后成功样本的分片关键 step，仍为 **P50/P90/最大，秒**，每片各 6 轮。Python 依赖合计 setup-uv 与 uv sync --frozen 的同轮秒数，pytest step 内的测试包安装暂不可拆。

| 事件 | 分片 | job 执行 | PG/Redis 启动 | Python 依赖 | PG 模板准备 | 浏览器合并步骤 | pytest step |
|---|---:|---:|---:|---:|---:|---:|---:|
| PR | 0 | 1275.5/1768.0/1768.0 | 28.5/32.0/32.0 | 3.0/4.0/4.0 | 3.5/6.0/6.0 | 37.0/70.0/70.0 | 1155.5/1625.0/1625.0 |
| PR | 1 | 1178.5/1397.0/1397.0 | 27.0/36.0/36.0 | 3.5/5.0/5.0 | 4.5/5.0/5.0 | 34.5/48.0/48.0 | 1072.5/1303.0/1303.0 |
| PR | 2 | 935.0/1406.0/1406.0 | 25.0/26.0/26.0 | 3.5/4.0/4.0 | 3.0/4.0/4.0 | 39.0/44.0/44.0 | 825.0/1291.0/1291.0 |
| PR | 3 | 955.0/1369.0/1369.0 | 28.5/33.0/33.0 | 4.0/5.0/5.0 | 3.0/4.0/4.0 | 31.5/42.0/42.0 | 839.5/1262.0/1262.0 |
| PR | 4 | 923.0/1326.0/1326.0 | 25.5/31.0/31.0 | 4.0/4.0/4.0 | 3.0/5.0/5.0 | 44.0/65.0/65.0 | 799.5/1194.0/1194.0 |
| PR | 5 | 897.0/1365.0/1365.0 | 29.0/34.0/34.0 | 3.0/5.0/5.0 | 4.0/6.0/6.0 | 38.0/95.0/95.0 | 766.5/1252.0/1252.0 |
| main | 0 | 1802.5/1854.0/1854.0 | 29.5/38.0/38.0 | 4.0/6.0/6.0 | 4.0/5.0/5.0 | 30.5/33.0/33.0 | 1665.0/1702.0/1702.0 |
| main | 1 | 1062.5/1423.0/1423.0 | 30.0/36.0/36.0 | 4.0/4.0/4.0 | 3.5/5.0/5.0 | 35.5/43.0/43.0 | 945.5/1309.0/1309.0 |
| main | 2 | 1297.0/1339.0/1339.0 | 25.5/35.0/35.0 | 3.5/5.0/5.0 | 4.0/5.0/5.0 | 31.5/43.0/43.0 | 1188.0/1238.0/1238.0 |
| main | 3 | 947.0/1400.0/1400.0 | 26.5/30.0/30.0 | 4.0/5.0/5.0 | 3.0/6.0/6.0 | 39.0/44.0/44.0 | 823.5/1291.0/1291.0 |
| main | 4 | 1112.5/1367.0/1367.0 | 28.5/35.0/35.0 | 4.0/5.0/5.0 | 4.0/6.0/6.0 | 34.5/98.0/98.0 | 972.5/1247.0/1247.0 |
| main | 5 | 876.5/899.0/899.0 | 26.0/32.0/32.0 | 4.0/5.0/5.0 | 3.0/4.0/4.0 | 42.0/45.0/45.0 | 759.5/777.0/777.0 |

近 20 轮成功全量样本的其余 job 执行时间，单位 **秒，P50/P90/最大**。每个具名 step 的逐轮值、轻路由、取消与失败均见 ci-steps.csv 和 ci-jobs.csv。ci-summary.json 含各组 job 及关键 step 分位数。

| Job | PR | main |
|---|---:|---:|
| 文档路径分类 | 10.0/14.0/14.0 | 3.5/5.0/6.0 |
| 后端汇总与覆盖率 | 25.0/1502.0/1502.0 | 25.5/32.0/33.0 |
| 后端 lint | 27.0/36.0/36.0 | 24.0/28.0/29.0 |
| 可信覆盖率就绪 | 13.0/16.0/16.0 | 9.5/15.0/16.0 |
| 前端 lint、类型、Vitest、审计 | 527.0/624.0/624.0 | 432.5/589.0/600.0 |
| 契约与 Schemathesis | 99.0/140.0/140.0 | 102.0/112.0/118.0 |
| 数据库迁移验收 | 61.0/71.0/71.0 | 60.0/72.0/76.0 |
| 后端镜像 | 41.0/46.0/46.0 | 37.0/44.0/46.0 |
| 前端镜像 | 51.0/55.0/55.0 | 48.0/57.0/63.0 |
| pip-audit | 19.0/27.0/27.0 | 20.0/28.0/78.0 |
| 许可证检查 | 11.0/18.0/18.0 | 13.5/17.0/20.0 |
| 夹具检查 | 15.0/18.0/18.0 | 13.0/18.0/19.0 |
| 网关冒烟 | 65.0/67.0/67.0 | 64.5/72.0/73.0 |
| 凭据边界静态检查 | 14.0/20.0/20.0 | 14.0/19.0/20.0 |
| 忽略规则检查 | 15.0/16.0/16.0 | 12.0/15.0/16.0 |
| PR CI 门禁汇总 | 3.0/5.0/5.0 | — |

### 最慢文件、队列与 runner

- 快照的 LPT 规划把 CD03 独立放在 0 号片，历史权重 **1624.5 秒**，其余五片各 **971.0 秒**。#943 之前的 8 轮成功 main 中，7 轮最慢是 2 号片，1 轮是 0 号。#943 起 6 轮成功 main 全是 0 号。相同分片布局的 6 轮成功 PR 中，0 号最晚 3 轮，1、4、5 号各 1 轮。
- 读取 12 轮 72 个分片的 JUnit，12 个 0 号制品各有 CD03 的 418 条用例。6 轮 main 的累计用例时间 **1471.2–1680.0 秒**，6 轮 PR 为 **986.0–1603.9 秒**。例 48810031821 的 0 号片执行 1827 秒，pytest 合并 step 1670 秒，JUnit 用例累计 1645.892 秒。PG/Redis 启动 38 秒，浏览器合并 step 31 秒，独立 A 系列自检 34 秒。
- CD03 引用 CD02 的函数级 engine/world fixture。使用该 fixture 的用例先新建独立 PG 库并执行 Alembic 到 head，随后释放连接并删除该库。418 是 JUnit 用例数，实际迁移次数及 setup/call/teardown 各耗时待测。现有 0030 模板供另一组固定版本用例使用，CD03 需要 head 模板。
- 48802510402 完成和 48805617037 首个 job 创建同为 **14:59:08**，后者完成和 48810031821 首个 job 创建同为 **15:27:23**。最后一轮的第一父提交就是前一轮提交。主线同时有 job 执行的运行峰值为 **1**，同期处于创建至完成区间的 main 峰值为 **3**。取消且零 job 的四轮为 48719994145、48720695605、48723361211、48728963146。时间及状态与同组 pending 被替换一致，逐轮平台取消原因未核实。 [GitHub 并发与 pending](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
- 40 轮窗口内执行中的 job 峰值为 **20 个**（14:59:19 UTC），同时有 job 执行的运行峰值为 **4**。758 个启动 job 均标为 GitHub Actions 的 ubuntu-24.04，观察到 758 个不同 runner ID。job 创建后等待 **3/15/125 秒（P50/P90/最大）**。公开仓库标准标签规格为 4 vCPU、16 GB。账户级实际配额和本项目之外的负载未核实。 [runner 规格](https://docs.github.com/en/actions/reference/runners/github-hosted-runners) · [Actions 配额](https://docs.github.com/en/actions/reference/limits)
- PR 48810566252 在 15:10:52 创建，首个 job 3 秒后开始，15:33:53 完成最后一片（5 号），15:34:16 至 15:58:55 冻结基线 **1479 秒**。覆盖率制品明确引用 main 48810031821，该轮在 15:58:51 完成。PR 15:59:16 完成 CI 门禁，配对扫描 15:13:34 已结束。近期 6 轮全量成功 PR 的扫描为 153–198 秒，均先于 CI。文档轻路由 48730437795 的 CI 为 32 秒，两项必需检查就绪则花了 176 秒。 [PR run 48810566252](https://github.com/ashare-invest-lab/ashare-invest-assistant/actions/runs/48810566252) · [main run 48810031821](https://github.com/ashare-invest-lab/ashare-invest-assistant/actions/runs/48810031821)

### 快照与门禁

- ci.yml 当前使用六个独立服务容器及 Unix 资源的 job，片内顺序执行。分片计划取登记与磁盘文件的并集，缺权重取 15 秒，CI 已用历史 JUnit 逐文件中位数。tests/pytest.ini 启用严格配置、严格 marker、importlib 导入及严格 xfail。tests/requirements.txt 固定 pytest，src/backend/pyproject.toml 的测试组与实际 workflow 均未启用 xdist。PR 已按 ref 取消旧轮，去掉 edited 触发，合入轮询已为 60 秒。
- 路径分类使用可信 base 版本，只给惰性 Markdown 轻路由，并保留固定汇总。后端汇总校验六片原始归档、合并 JUnit 和覆盖率，核对 A1s–A32、t_t41 及 serial_pg 跳过基线，并执行可信覆盖率棘轮。本地脚本具备既有首父回退逻辑；本次长尾有精确制品，方案不扩大回退。覆盖率来源查找绑定 ci.yml、main push 及提交身份。secret-scan.yml 有独立的 PR 提交范围扫和规则自测，另有每日全历史扫描。
- 实际 main ruleset API 列出两个必需检查 main-pr-ci-complete、main-pr-scan-range，允许的合并方式为 merge。GitHub 原生审批计数显示为 0。自建 mergeq 调门禁脚本审查可信名单和当前 head 的批准，再用普通 merge，并等待当前 main 成功后继续。非作者评审是用户给定的硬门禁，现有配置能否覆盖所有人工合并入口有待独立核实。所有方案按保留非作者评审、必需检查、普通 merge 及合入后全量这个约束评估。

## 三、外出学习

### 五个开源项目

| 项目 | 已打开的源码所示做法 | 可迁移的做法和来源 |
|---|---|---|
| Sentry | 后端 PR 按分支取消旧轮。仓库内 PR 用变更文件、历史覆盖率和重命名路径生成测试清单，主分支使用全量后端测试。全量 shard 使用实测 durations。独立数据库测试有固定 4 worker 的案例，workflow 注释记录其约 4 分钟降到 1.5 分钟。 | 用历史覆盖率做影子选测，缺制品时进入全量路径。收益只用本仓测量。 [Sentry backend.yml](https://github.com/getsentry/sentry/blob/master/.github/workflows/backend.yml) |
| Home Assistant | PR 按集成路径生成测试集合，核心路径、指定主线分支及人工强制进入全集。按 PR 编号或 ref 取消旧轮。全量准备缓存测试文件计数，脚本据此分桶。 | 只对明确边界的组件做快集，使用全量兜底及对比报告。分桶缓存服务于调度。 [Home Assistant CI 源码](https://raw.githubusercontent.com/home-assistant/core/dev/.github/workflows/ci.yaml) · [分桶脚本](https://github.com/home-assistant/core/blob/dev/script/split_tests.py) |
| Apache Airflow | 按包与路径选择检查。环境、依赖、API 契约、共用 pytest helper 或 diff 信息缺失触发全量。无 DB 测试走 xdist，DB 测试在每个类型内串行，不同类型用独立 compose 项目并行。主线 push、定时及手动有全量路径，也有文档 push、发布分支例外。 | 优先并行已声明无共享资源的测试，DB 敏感测试保留串行，影响面不明即全量。 [Airflow Selective CI Checks](https://github.com/apache/airflow/blob/main/dev/breeze/doc/ci/04_selective_checks.md) |
| Django | Tests workflow 按 ref 取消旧轮，PR 与 main push 均忽略 docs/**。该 workflow 含 SQLite 平台与解释器矩阵，setup-python 使用 pip 缓存。 | 缓存依赖下载可借鉴。整个 workflow 的 docs 跳过语义不适合本仓的固定必需检查与每次 main 全量。 [Django tests.yml](https://raw.githubusercontent.com/django/django/main/.github/workflows/tests.yml) |
| Pydantic | 通用测试矩阵覆盖多操作系统与解释器，多个 job 使用 setup-uv 下载缓存。动态安装上游开发版依赖的专用 job 禁用共享缓存。 | 按锁文件管理第三方依赖缓存，保留覆盖率合并与矩阵边界。 [Pydantic CI](https://raw.githubusercontent.com/pydantic/pydantic/main/.github/workflows/ci.yml) |

### 官方文档及工具

| 主题 | 已核实的行为及本仓适用点 |
|---|---|
| 并发取消 | 同组默认一条 running 和一条 pending，新 pending 替换旧 pending。可按 PR 标识取消旧轮。queue: max 允许更多 pending 并保持串行，文档规定不能与启用的 cancel-in-progress 同用。PR 已有取消，main 要保证每个提交实际启动全量。 [GitHub 并发](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency) · [工作流语法](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) |
| 路径过滤、testmon、picked | workflow 顶层路径过滤会影响必需检查的回报，内部分类更适合固定的汇总检查。testmon 根据收集到的 Python 覆盖关系选测，SQL、配置、录制输入和跨语言边界仍需明示规则。pytest-picked 选 Git 中被修改的测试文件，或用 first 模式先跑这些文件再跑其余。源码单独变更可能没有被修改的测试文件。 [GitHub 路径语法](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#onpull_requestpull_request_targetpathspaths-ignore) · [testmon 选择原理](https://www.testmon.org/blog/determining-affected-tests/) · [pytest-picked](https://github.com/anapaulagomes/pytest-picked) |
| PR 快集、主线与夜间全集 | Sentry、Home Assistant、Airflow 的选择手段与仓库边界配套。对本仓可先并行产生快反馈并和全量结果比对。夜间全量可覆盖额外组合，合入后的逐次全量仍独立触发。 [Sentry](https://github.com/getsentry/sentry/blob/master/.github/workflows/backend.yml) · [Home Assistant](https://contributors.home-assistant.io/core/development/checks/) · [Airflow](https://github.com/apache/airflow/blob/main/dev/breeze/doc/ci/04_selective_checks.md) |
| xdist | -n auto 默认由物理 CPU 数决定，loadscope 按模块或测试类整组调度，loadgroup 按共同标记调度。session fixture 通常每 worker 一次。在本仓先测 -n 2，再比 -n auto，核对 PostgreSQL、Redis、Unix socket、端口和覆盖率隔离。若 CD03 函数都归同一模块，loadscope 会保留这个瓶颈。 [pytest-xdist 调度](https://pytest-xdist.readthedocs.io/en/stable/distribution.html) · [session fixture](https://pytest-xdist.readthedocs.io/en/stable/how-to.html) |
| 依赖缓存 | setup-uv 可按 lock 文件缓存下载。setup-python 的 cache 支持 pip 等包管理器，actions/cache 可按 key 恢复指定内容。缓存速度取决于命中和恢复成本。当前 uv、pnpm 已配置，优先独立测安装和恢复，再决定是否调整。 [Astral uv 指南](https://docs.astral.sh/uv/guides/integration/github/) · [setup-python](https://github.com/actions/setup-python) · [actions/cache](https://github.com/actions/cache) · [GitHub 缓存范围](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching) |
| 服务容器与数据库模板 | Actions 支持同 job PG 服务容器及健康检查。PostgreSQL 支持 CREATE DATABASE … TEMPLATE，复制时必须处理模板活动连接。pytest-django 对 xdist 使用每进程独立库，也给出可覆盖的建库 fixture。本仓最直接的是每 job 迁移一次并保持每例独立 clone，worker 库是后续经隔离验证的选项。 [GitHub PostgreSQL 服务](https://docs.github.com/en/actions/tutorials/use-containerized-services/create-postgresql-service-containers) · [PostgreSQL CREATE DATABASE](https://www.postgresql.org/docs/16/sql-createdatabase.html) · [pytest-django DB 隔离](https://pytest-django.readthedocs.io/en/latest/database.html) |
| tmpfs 与 fsync | Docker tmpfs 为临时内存挂载，抢占内存。PostgreSQL 的 fsync=off 会降低崩溃持久性，只能在可重建的一次性数据库中试。保留迁移回滚、恢复、锁语义等验收的常规服务设置。对五个项目是否采用这一组合未核实。 [Docker tmpfs](https://docs.docker.com/engine/storage/tmpfs/) · [PostgreSQL WAL 配置](https://www.postgresql.org/docs/16/runtime-config-wal.html) |
| 合入队列批处理 | GitHub 原生 merge queue 验证含最新 base 的 merge_group，可设组规模和等待。Mergify 支持 batch_size、最大聚批等待以及失败拆批。两者优化合入吞吐，可能增加单 PR 等待。当前自建队列逐个普通 merge 且看当前 main 成功。 [GitHub merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue) · [Mergify batches](https://docs.mergify.com/merge-queue/batches/) |
| 分片自适应与测量 | pytest-split 由完整运行生成 durations，可选择连续区间或 least_duration。pytest 提供 durations 和 JUnit 时间。保留现有六片 LPT 和制品校验流程，缩短重文件后再刷新可信权重。 [pytest-split](https://jerry-git.github.io/pytest-split/) · [pytest 耗时分析](https://docs.pytest.org/en/stable/how-to/usage.html#profiling-test-execution-duration) |

## 四、方案排序

以下按已观察到的端到端长尾收益、可实施性与门禁风险排序。收益为重放或估算，全部标为**未验证**。多个方案同时上线时用较晚的 DAG 依赖计算，表中的分钟数不能直接累加。

| 排名 | 方案、预计收益 | 改动量、风险和验收 | 门禁影响 |
|---|---|---|---|
| 1 | **给每个 main push 独立的工作流并发组。** main 两个历史样本可少等 **14.7/19.3 分钟**。只替换同组等待的反事实中，PR 长尾 48.4→29.1 分钟，近端 P50 仍 26.4。另修复 pending 可被替换的兜底缺口。**未验证**。 | 小到中。一处并发组表达式及测试，main push 可按 run ID 区分，PR 现有分组和取消语义保留。覆盖率仍以原 before SHA 等待可信制品，保留 ci.yml、制品身份与既有失败处理。用三个间隔短于单轮时长的合入时间线验每个 SHA 六片、两项门禁、制品和前序依赖。观察 runner 等待 P90、覆盖率等待和积压。风险是更多同时运行，及前序失败导致后继等待或按既有策略失败。需要串行的情况下，应保留每条待执行记录。 | 两个必需检查及寻址保持，保留非作者评审、普通 merge。main 每次 push 全量，取消缺口为本项验收重点。 |
| 2 | **CD03/CD02 一次迁移的只读 head 模板，每个用例仍 clone 独立库。** CD03 的 JUnit 24.5–28.0 分钟，假设移除其中 20%–40%，单片约 **4.9–11.2 分钟**，受次慢分片限制。保守重放仅做 20% 时，近期 PR P50 约省 **2.4 分钟**。**未验证**。 | 中。先在 fixture 分别计迁移、clone、用例、清理时间，再复用 job 私有模板管理做 head 专用模板。保留测试本身的事务边界、迁移验收和每例隔离。验相同用例 ID/结果、跳过集合、覆盖率、并发锁用例及异常退出清理。模板须无活动连接，clone 仅用于一次性 CI 服务，回滚可切回现有 fixture。 | 必需检查、非作者评审、普通 merge 保持。main 全量测试和迁移验收保持。 |
| 3 | **在已确认的 parallel 组试 xdist。** 乐观重放只给非 CD03 片的 pytest step 假设 10% 改善，约相当于 1–2 分钟片内时间。预计 PR 端到端 **0–2 分钟**，视新慢片。**未验证**。 | 中。固定 2 worker 比较，按昂贵 fixture 选 loadscope 或按隔离资源选 loadgroup。未标组、serial_pg/port/shared 和不能证明隔离的用例分开串行，确保同次覆盖率与 JUnit 汇总完整。CD03 的锁竞争测试继续串行，后续独立服务必须证明隔离才试并行。 | 两个必需检查、非作者评审、普通 merge、main 全量保持，用例清单与跳过校验保持。 |
| 4 | **保持六片，优化准备与权重。** 验证只有真正需要 P2N10/A32 的片才准备相应浏览器依赖、镜像。浏览器复合 step P50 多在半分钟左右，缓存下载已否决且约 7 秒上限。预计 PR **0–0.8 分钟**。CD03 提速后重算 LPT 的额外收益暂按 **0–1 分钟**，当前单文件下限存在。**未验证**。 | 小到中。先按实际分片计划验证依赖完整，再拆计时，保留 A32 原例和所有自检。用已有可信成功 main JUnit 更新 weights，未归属文件告警。装依赖和服务启动在目前数据只值秒级到不到一分钟，优先级低于前两项。 | 两个必需检查、非作者评审、普通 merge、main 全量保持。 |
| 5 | **选测先做影子和失败早报。** 预计必需检查**省 0 分钟**。若测到低风险目录匹配率和缺漏率，可单独评估范围和收益。**未验证**。 | 中。用可信 base 上的分类器列候选，比较选中集合与全量失败集合。配置、迁移、根 conftest、锁文件、跨层调用、未知路径及 diff 缺失一律全量，失败不被快集掩盖。当前架构下全量覆盖率棘轮、serial_pg 基线和产物完整性都依赖该次六片结果。 | 影子阶段两个必需检查、非作者评审、普通 merge、main 全量保持。让快集替代必需检查会降低覆盖，当前方案无需这项变更。 |

**保留观察。** 可将本地 PG tmpfs/fsync A/B 放在 fixture 优化后，预计 PR **0–1 分钟，未验证**，需测真实 I/O、内存和测试语义。GitHub 原生 merge queue 的批量改善未测，当前样本对“PR CI 两项完成”预期 **0 分钟**。迁移到原生队列会改变合入路径，现阶段保留自建普通 merge、当前 main 绿灯和 60 秒轮询。

### 付费项（须用户批准）

| 项目 | 预计收益、改动量与风险 | 门禁影响 |
|---|---|---|
| 付费更大 runner | 只对 CPU 或 I/O 饱和的片做同 SHA A/B。当前 runner 等待 P90 为 15 秒，扩容无法消除 workflow 同组等待。PR 预计 **0–4 分钟，未验证**。改动量小，风险是费用与代码/夹具串行导致收益很低。 [GitHub Actions 计费](https://docs.github.com/en/billing/concepts/product-billing/github-actions?utm_source=openai) | 单纯换 runner 时维持两项必需检查、非作者评审、普通 merge、main 全量。 |
| Mergify 或其他付费队列服务 | PR 两项检查预计 **0 分钟**；合入吞吐收益 **未验证**。改动量大，第三方权限、凑批等待、失败拆批和合入语义都需测。 [Mergify batches](https://docs.mergify.com/merge-queue/batches/) | 仅在能证明逐 PR 非作者评审和必需检查、普通 merge 以及每次 main push 全量均满足时评估；本方案不启用。 |

### PR 端到端反事实重放

固定 #943 后成功全量样本，各 6 轮 PR 和 main。使用逐轮实际分片结束时间、其余并行 job、汇总尾部和 secret-scan 完成时间。长尾 PR 用制品中的精确 main run 建依赖，并保持约 26 秒的实测 main 完成至 PR 完成余量。保守情景仅缩短 CD03 的 JUnit 累计 20%，主线仍串行。乐观情景令不同 main push 可重叠、保留前序制品依赖，同时假设 CD03 快 40%、其他片的 pytest step 快 10%，且 runner 调度等待维持历史水平。CI 预测从事件到两个必需检查都完成，评审至合入及合入后再绿的端到端无数据。

| 情景 | PR P50 | PR P90 | main P90 | 48810566252 |
|---|---:|---:|---:|---:|
| 实测重放 | 26.4 分 | 48.4 分 | 50.8 分 | 48.4 分 |
| 仅释放 main 同组等待（未验证） | 26.4 分 | 30.6 分 | 31.8 分 | 29.1 分 |
| 保守（未验证） | 24.1 分 | 32.4 分 | 34.8 分 | 32.4 分 |
| 乐观（未验证） | 21.7 分 | 23.6 分 | 22.4 分 | 21.7 分 |

上线后用各 20 轮同路由成功样本重新计算 PR 与 main，另报失败、取消、进行中。分片目标仍为逐轮最长分片 P90 ≤32 分钟。建议同时验 PR P50 明显下降、长尾无回归、每个已合入 SHA 都能追到完整六片、缺失制品和未复核的 PR 均无法误通过。出现用例清单、跳过、覆盖率或锁语义变化时回退该变更并复测。

## 五、反证

1. **PR 平时真会明显变快吗？** 仅释放 main 同组等待，样本中位数仍是 26.4 分钟。仅优化 CD03，3/6 轮 PR 的最晚分片原本就在别处。结论是常态收益约 2.4–4.7 分钟（未验证），长尾有更大的改善空间。
2. **被排队拖慢的是哪一段？** 43/51 分钟的 main 主要浪费在首个 job 创建前，runner 只等几秒。48 分钟 PR 的 runner 启动快，覆盖率步骤卡上游制品。0 号片的 27–31 分钟本身则主要是测试执行。结论是加 runner 和调整轮询都瞄不准这段已经证实的长尾。
3. **有更简单的做法吗？** 先做 main 并发组与 CD03 计时，均可保持六片及现有门禁。若 CD03 的 clone 时间接近迁移时间，停止该优化，回到 call 阶段找慢点。分片权重重算无法突破现有单文件下限。结论是先改调度与 fixture，浏览器缓存、拆大文件和八片仍沿用既有否决。
4. **按改动选测会漏测或弄坏门禁吗？** 会。代码跨包调用、SQL、配置、动态发现、重命名和仓库新测试都可能逃过覆盖映射，单次覆盖率棘轮也不能直接用残缺覆盖率。结论是本轮仅影子选测；维持必需检查名称与真实结果、非作者评审、普通 merge 及逐次主线全量。
5. **每个 main run 单开会放大并发或合入风险吗？** 会增加同一组织的并发负荷，main 仍依赖前序覆盖率制品，批量失败可造成等待传递。当前样本的已有执行峰值是 20 个 job，无法推断组织余量。结论是通过连续三次 push 场景验证每个 SHA 的全量与制品链、调度等待和失败处理。mergeq 仍按当前 main 成功进入下一普通 merge。

## 六、未验证项

- 采集截止时 48821145060（快照 HEAD 对应 main）与 48820870549 仍在运行，未纳入成功分位数。样本是短窗口，#943 后每类只有 6 轮成功全量，P90 对单个异常敏感。组织 runner 并发配额、平台逐轮取消原因、其他工作流同期 runner 占用均待核实。
- CD03 中 setup、call、teardown 和 Alembic 的独立成本、模板克隆收益、xdist 的提速及 flake、实际 pnpm/Chromium/apt 各阶段、uv 命中率、tmpfs/fsync 效果、付费 runner 与队列的收益均待 A/B。Home Assistant 的缓存调用和测试计数缓存已核实，独立 restore-or-build-venv action 页面未打开，内部缓存策略未核实。
- 无真人评审时长和自建队列到 merge 的实测序列。非作者要求在所有人工入口的执行情况待核实。此次没有运行远端新 CI 或主线完整测试。快照缺少 docs/config/reports，未在本快照运行依赖这些目录的合约或端到端验收。
- 本次代码只在 out/。collect_ci.py 采集、analyze_ci.py 汇总、collect_ci_artifacts.py 读计时制品、ci_scenarios.py 重放。runs-latest.json、runs-main.json、runs-pr.json、ci-jobs-raw.json 是运行输入，ci-runs.csv、ci-jobs.csv、ci-steps.csv 是逐条统计。ci-summary.json、ci-artifact-stats.json、ci-scenarios.json 含分位数、归档汇总和可重放估算。runs-secret-scan-pr.json 保存扫描配对输入。
- 验收已运行 shard_backend_tests.py --shards 6 --check，以及 test_shard_backend_tests.py、test_shard_durations.py 共 59 个 pytest 自测，均通过。分析脚本从冻结输入重算 40 轮、1141 条 job、10490 条 step，基准重放逐轮与实测一致。所有 GitHub 请求均为只读。
