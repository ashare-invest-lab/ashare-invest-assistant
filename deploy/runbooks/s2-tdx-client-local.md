# 本机 S2 通达信客户端回执

适用 `aia-local`。数据来源是本机客户端已下载的 `gbbq`，证明强度为客户端旁证级。回执由 WSL 内的普通用户 `ys0210` 调度，临时写入容器使用已在运行的 worker 镜像。源码、日历和原料均只读绑定，容器使用 `--network none --pull never`，原料及实际回执留在本机。

## 改动与回滚

| 项目 | 变更前 | 变更与回滚 |
| --- | --- | --- |
| 原 Compose | 按运行中 worker 标签固定，顺序为 main-live base、dev、现有成交额叠加 | 原三层后追加 `docker-compose.s2-tdx-client.yml`，只重建 worker。回滚时移除第四层，用原三层只重建 worker。 |
| 挂载 | `aia-local_aia_receipts:/run/aia/receipts:ro`；无 S2 原料挂载 | 既有卷只增 `s2-tdx-client/`。worker 增加 `aia-local_s2_tdx_client:/run/aia/s2-tdx-client:ro`；回滚随第四层撤掉该挂载和两项路径配置，保留两卷文件。 |
| 定时器 | 回执任务未启用 | 用 WSL 用户级定时，初始为禁用。回滚移除启用文件及本任务的 crontab 项，历史回执和归档仍保留。 |

先在 GitHub 保全改动清单、执行步骤和回滚步骤。门禁通过且 ai.4 核验后，ai.0 在北京时间 15:00 后至下一开市前执行。沿用受控维护入口，只临时放行原 `aia-local`、固定的原三层和 S2 层、一次仅限 worker 的重建。使用后立即撤回该放行项，恢复原入口范围。核对项目、原叠加文件、镜像和运行树，只记录容器 ID、启动时刻、镜像 ID 和健康读数。沿用现役凭据和现有权限。

## 安装

1. 用 `docker inspect aia-local-worker-1` 的字段格式化输出取项目名、工作目录、原 env 文件及原叠加列表，记录 worker 旧镜像 ID 和只读卷。核对原三层与已审的维护入口一致，并用 `config --services` 与 `config --hash worker` 核对解析，只记录服务名和摘要。
2. 以现役 worker 的本地镜像 ID 初始化。核对已有回执卷、S2 专用子目录和 `aia-local_s2_tdx_client` 原料卷。回滚已保留的卷和目录经名称、权限核对后可复用。只创建缺失的原料卷或子目录。用一次性 `--network none --pull never --user 0:0` 容器挂已有 `aia-local_aia_receipts`，仅在卷根初始化 `s2-tdx-client`（root:root、0755）。写入器以 `volume-subpath=s2-tdx-client` 访问该子目录，并取得专用原料卷的写挂载。worker 保留原回执卷只读挂载，并独占 S2 原料的服务端只读挂载。采用固定的宿主安装路径，校验写入器、调度包装器及临时 Compose 层与 PR 头一致。
3. 按「一次性 worker 维护」执行并撤回放行。根据过滤后的容器元数据复核 worker 新 ID、同镜像、健康与两处只读挂载，其余容器 ID 与启动时刻逐一维持原样。
4. 安装调度脚本到与回执写入脚本相同的固定目录。按下节先保持禁用。已有手工回执留档，既有 S1 和用户派生保持原入口。验收使用合成输入，生产写入从下一次符合窗口的定时调用开始。

## 一次性 worker 维护（17:06 MST 裁定）

由原有凭据维护身份执行。固定工作树是 `/mnt/f/ashare-invest-assistant/.worktrees/main-live`，外部成交额层为现役 worker 标签中编排者保全的 `release-after-bj/amount-evidence-env.compose.yml` 绝对路径。入口只接受项目和卷前缀 `aia-local`、dev 配置、本地原后端镜像。正向依次使用 base、dev、原外部成交额、S2 四层，回滚使用前三层。两方向都固定转发一次 `up -d --no-deps --pull never --no-build --force-recreate worker`。

1. 审核通过后，由原维护身份准备 `/var/lib/aia-maintenance` 和其下 `s2-worker-1210`，均为 root 所有的 0700 真实目录；并在子目录保存 root 所有的 0400 `forward.ready`，内容为审核快照里的原 worker 镜像 ID（单行 `sha256:…`，LF 结尾）。先从卡中核对被审核的八容器元数据。使用运行树内已核定的入口，或在该运行树目录用绝对路径调用经核定的工具，再附 `--stack-cwd`。
2. 正式摘要首行为 `forward-v1|<建立摘要的 Unix 秒>|s2-worker|aia-local|<原后端镜像 ID>`。后接已审核的八行 `服务|完整容器 ID|完整镜像 ID|StartedAt`，顺序为 api、worker、beat、signal-rt、ingest、postgres、redis、nginx。用 LF 分隔并保留末尾 LF，再做 SHA-256。沿用既有 30 秒核验窗口。参数固定为 `--existing-only --forward-existing <秒> <摘要> s2-worker-recreate-1210`。入口在转发前原子建立 `forward.used`，正向放行即刻消耗。进程失败或超时也不得重发。
3. 正向通过时，由原维护身份立即在同一目录建立 root 所有的 0700 `closed` 目录，并保留 `forward.used`。核对这两项再报告撤回。关闭后受控入口的 mutating 命令恢复为原 nginx 重建及后端 restart。
4. 正向失败时先停用定时入口。若正向卡已消耗，保全报错现场并按原始七个其他容器的 ID、镜像、启动时刻复核，记下此刻 worker 身份。由原维护身份新增与正向同格式、同原镜像 ID 的 `restore.ready`。以 `restore-v1` 生成新的摘要，worker 已无容器时该行固定为 `worker|missing|-|-`，并使用 `--existing-only --restore-existing <秒> <摘要> s2-worker-recreate-1210`。只回滚 worker，核对原三层、同镜像、只读回执卷及健康，保留数据卷。回滚也仅一次。若正向尚未消耗、任何原对象核验失败或回滚失败，停下并报 BLOCKED。收尾建立 `closed`，保留两方向标记和回执。

## WSL 用户级定时

在 `ys0210` 的普通 WSL 会话选择宿主端入口。用户 systemd 总线不可用，采用 [用户 crontab 模板](../scripts/s2-tdx-client.crontab)。它的任务行初始被注释，状态目录里也没有 `enabled`。调度包装器按北京时间 17:00（含）至 17:15（不含）每分钟至多调用一次同一回执脚本。写入器另核交易日和截止时间。两个入口共用用户锁及当分钟标记，避免重叠调用。休市或日历无覆盖停写，主机错过时段后不补跑。

启用前将 `client`、`calendar` 设为本机的绝对 WSL 路径。以下命令仅在门禁与现场核验通过后执行。

```bash
state="$HOME/.local/state/aia-s2-tdx-client"
runner=/usr/local/lib/aia-s2-receipt-1210/s2-tdx-client-schedule.sh
client='/absolute/client/gbbq'
calendar='/absolute/trading_calendar.json'
install -d -m 0700 "$state"
test -f "$client" && test -f "$calendar" && touch "$state/enabled"
```

- 已有 cron 进程时，用 `crontab -e` 添加模板行、填实路径并只取消该行的注释。保留该用户的其他任务。
- cron 未运行时，保留该行的注释，由同一用户在稳定的 home 目录启动本任务的等待进程。以下 tmux 使用独立 socket，只托管这一项。WSL 停机后在下一交易时段前按同一命令复起。此入口无需启动系统 cron，亦不修改系统服务。

```bash
tmux -L aia-s2-tdx new-session -d -s s2-tdx-client -c "$HOME" \
  /bin/bash -c 'exec /bin/bash "$1" --watch "$2" "$3" "$4" >>"$2/receipt.log" 2>&1' \
  _ "$runner" "$state" "$client" "$calendar"
```

停用先执行 `if test -f "$state/enabled"; then mv -- "$state/enabled" "$state/disabled"; fi`，再在 `crontab -e` 中仅注释或删除带 `# aia-s2-tdx-client` 的任务行。等待已进入写入器的单次调用退出，用户等待进程将在下一分钟退出。回滚随后移除 S2 Compose 层并用原三层恢复 worker，保留回执卷、原料卷和历史数据。

## 回执和核验

写入器复用一个只读描述符核对帧长和身份。没有受保护的上一交易日比对依据、摘要未变、日期不符或比对失败时，正式当日回执缺席，S2 归 `zero_event_source_not_updated`。在最后一次探查里，可为日期正确但尚不能证明更新的文件保存私有观察元数据供下一交易日比对。观察文件名为 `observation-<交易日>.json`，应用只识别正式 `<交易日>.json`。

有效回执与 S2 方案 §3.5（#932）的字段一致。不可覆盖的原料归档为 `<交易日>.gbbq`；先发布原料，再原子发布同哈希、root:root 0444 的回执，有效期 17:15–17:30 北京。S2 通过配置读取两个固定目录，核对交易日、有效期、摘要、文件长度与声明帧数。回执口径是「客户端旁证级」，图表及日报可写「每天有来源（客户端）」。消费和派生开关由各自 S2 单据治理；安装该设施不会自动打开派生。

ai.4 独验原配置快照、单 worker 重建、新旧挂载的只读标志、任务调度和亚太时钟截止、进程出网隔离。合成验收覆盖无基线到次日更新、同哈希、过期或休市、错误帧头和重复运行；只看元数据和门控结果。

`receipt.log` 中由 `--once` 单轮执行产生的每一行（含写入器输出与打开 `publish.lock` 失败等调度器诊断）以及 `--watch` 轮询的失败提示行，均由调度包装器逐行冠以 ISO-8601 北京时间戳（如 `2026-12-11T17:00:01+08:00 s2_tdx_client: source_not_updated`）；写入器自身的输出行与退出码不变，参数用法错误行、以及 `--watch` 启动前打开 `watcher.lock` 失败的宿主 shell 错误行保持原样、不加时间戳。调度包装器更新后按同一固定路径重新安装并核对与 PR 头一致，历史行保持原样。
