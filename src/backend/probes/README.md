# 离线探针

探针目录用于模拟、回放和离线分析。旧联网入口会提示「探针已离线」并以非零状态退出。供应商和公网出口的真实诊断由运维经后端共享出口执行，使用已有的许可、预算、限频、暂停和优先级规则。

## 本机模拟

在仓库根目录运行以下命令。

```bash
python src/backend/probes/run_all.py --dry-run
PYTHONPATH=src/backend python src/backend/probes/tb140_history_selfcheck.py
```

`run_all.py` 启动回环模拟 API、回显和代理，使用虚构证书。每次输出到独立的 `results/dryrun/run-*` 目录。可在 `--dry-run` 后按编号或名称选择探针，例如 `p11 --p11-only gap6-nulls`。端点和重定向目标都检查回环地址，模拟代理也必须在回环地址上。公共 `--check-egress` 入口已停用，模拟器仍会检查它自己的本机回显。

`tb140_history_selfcheck.py` 用假连接核对响应解析、断点、计数与拒绝重发。旧历史补采、监督器、日线探针和 T-B81 的程序化回归只接显式注入的模拟连接。旧 T-B86 历史授权参数也会退出，可用 `--preflight-only` 单独检查指定本地台账的权限和状态。

## 回放与分析

```bash
python src/backend/probes/p11_replay.py --tag local-replay /path/to/sanitized-local-run
python src/backend/probes/p13_analyze.py /path/to/sanitized-local-run
```

P11 回放读取既有脱敏结果中的第 6、7 项，重新执行本地分析逻辑。P13 分析读取本地样例并重算财务时点检查。回放结果另存，旧结果保留。历史样例和运行结果继续留在本机。

## 停采信号

宿主的 `src/backend/probes/results/STOP` 仍是停采标记。服务以只读方式挂载其父目录，标记的创建或移除可在容器运行期间被发现。模拟使用各自运行目录的 STOP。服务的开发热重载只挂载 `app/`，迁移服务另挂迁移与 Alembic 配置。

`app/cli/tb143_day_load.py` 是宿主运维入口：它读取 `probes/tb143_load_day.sql`，不在服务容器内运行。
