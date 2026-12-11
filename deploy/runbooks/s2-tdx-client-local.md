# 本机 S2 通达信客户端回执

适用 `aia-local`。数据来源是本机客户端已下载的 `gbbq`，证明强度为客户端旁证级。发起回执的 Windows 计划任务使用现有 WSL 席位，临时写入容器使用已在运行的 worker 镜像。源码、日历和原料均只读绑定，容器使用 `--network none --pull never`，原料及实际回执留在本机。

## 改动与回滚

| 项目 | 变更前 | 变更与回滚 |
| --- | --- | --- |
| 原 Compose | 按运行中 worker 标签固定，顺序为 main-live base、dev、现有成交额叠加 | 原三层后追加 `docker-compose.s2-tdx-client.yml`，只重建 worker。回滚时移除第四层，用原三层只重建 worker。 |
| 挂载 | `aia-local_aia_receipts:/run/aia/receipts:ro`；无 S2 原料挂载 | 既有卷只增 `s2-tdx-client/`。worker 增加 `aia-local_s2_tdx_client:/run/aia/s2-tdx-client:ro`；回滚随第四层撤掉该挂载和两项路径配置，保留两卷文件。 |
| 定时器 | 无 `AIA-S2-TDX-Client-Receipt` 注册 | 在 Windows 当前会话注册该任务。回滚先停用并注销同名任务；历史回执和归档仍保留。 |

先在 GitHub 保全受审版本。选择北京时间 15:00 后至下一开市前的维护窗口。ai.0 在现有授权的维护入口执行，ai.4 核验。记录原各容器 ID、启动时刻、镜像 ID 和健康读数，只输出这些元数据。核对项目、原叠加文件、相同镜像和本机运行树。维护入口需要能按原 Compose 正常加载凭据；禁止复制密钥、改权限或改用另一套凭据。

## 安装

1. 用 `docker inspect aia-local-worker-1` 的字段格式化输出取项目名、工作目录、原 env 文件及原叠加列表，记录 worker 旧镜像 ID 和只读卷。原 Compose 工具采用当前运行树的 `deploy/scripts/compose.sh`，以原标签顺序保留原有外部成交额层，S2 层放最后。保持原项目、镜像、配置和绑定；用 `config --services` 与 `config --hash worker` 核对解析，避免打印完整配置。
2. 以现役 worker 的本地镜像 ID 初始化。确认选中的已有回执卷、当前确无同名任务和目标原料卷，显式创建具名原料卷 `aia-local_s2_tdx_client`。用一次性 `--network none --pull never --user 0:0` 容器挂已有 `aia-local_aia_receipts`，仅在卷根新增 `s2-tdx-client`（root:root、0755）；无需运行其他服务。写入器使用 `volume-subpath=s2-tdx-client`，因此其计划任务只看到该子目录。它还拿到专用原料卷的写挂载。worker 仍从原回执卷只读，并独占 S2 原料的服务端只读挂载。采用固定的宿主安装路径，校验两个脚本及临时 compose 层与 PR 头一致。
3. 以原三层加 S2 层执行 `up -d --no-deps --pull never --no-build --force-recreate worker`。根据过滤后的容器元数据复核 worker 新 ID、同镜像、健康与两处只读挂载，其余容器 ID 与启动时刻逐一维持原样。重建或核验失败时停用新任务，按原三层回滚 worker，查健康后停报。
4. 用 [Windows 任务模板](../scripts/s2-tdx-client-task.xml) 生成本机 XML，再执行 `schtasks.exe /Create /TN AIA-S2-TDX-Client-Receipt /XML <绝对 Windows 路径>`。在 XML 解析器里填写现有交互登录用户 SID、Windows `wsl.exe` 绝对路径和参数 `-d <现役发行版> --exec /bin/bash <已安装脚本> <本机 gbbq 文件> <本机交易日历 JSON>`；参数用 Windows 命令行规则转义，保留原始 WSL 路径。起点用下一次时段的 ISO 时间 `YYYY-MM-DDT09:00:00Z`。登记时默认停用，绑定校验通过后用 `schtasks.exe /Change /TN AIA-S2-TDX-Client-Receipt /ENABLE` 启用。每天 09:00 UTC（17:00 北京）起、每分钟一次、15 分钟重复周期，避免随丹佛夏令时移动。使用 `IgnoreNew`，任务最迟 2 分钟终止，允许错过后尝试启动；写入器只在北京交易日 17:00–17:15 之间写入，当日截止后无需补派生。休市或日历无覆盖时停写，日历到期前按既有可信盘历更新。
5. 发布当天只跑合成验收。此前的手工回执留档，既有 S1 和用户派生保持原入口。生产写入由下一次符合窗口的计划任务开始。

## 回执和核验

写入器复用一个只读描述符核对帧长和身份。没有受保护的上一交易日比对依据、摘要未变、日期不符或比对失败时，正式当日回执缺席，S2 归 `zero_event_source_not_updated`。在最后一次探查里，可为日期正确但尚不能证明更新的文件保存私有观察元数据供下一交易日比对。观察文件名为 `observation-<交易日>.json`，应用只识别正式 `<交易日>.json`。

有效回执与 S2 方案 §3.5（#932）的字段一致。不可覆盖的原料归档为 `<交易日>.gbbq`；先发布原料，再原子发布同哈希、root:root 0444 的回执，有效期 17:15–17:30 北京。S2 通过配置读取两个固定目录，核对交易日、有效期、摘要、文件长度与声明帧数。回执口径是「客户端旁证级」，图表及日报可写「每天有来源（客户端）」。消费和派生开关由各自 S2 单据治理；安装该设施不会自动打开派生。

ai.4 独验原配置快照、单 worker 重建、新旧挂载的只读标志、任务调度和亚太时钟截止、进程出网隔离。合成验收覆盖无基线到次日更新、同哈希、过期或休市、错误帧头和重复运行；只看元数据和门控结果。
