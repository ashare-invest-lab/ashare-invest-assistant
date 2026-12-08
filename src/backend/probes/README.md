# 麦蕊能力探针（仅离线 dry-run）

本目录保留历史能力验证算法与本地伪造服务，不再提供真实厂商调用入口。
生产日线、快照、历史回填与诊断必须使用正式 `app.ingest` fetcher、outbox/consumer
和 `single_egress`；不得在本目录另建证书、网卡、计数器或 STOP 账本。

## 唯一运行方式

```bash
python3 run_all.py --dry-run
python3 run_all.py --dry-run p01 p02
```

`--dry-run` 只连接 `127.0.0.1`、`localhost` 或 `::1` 上的伪造服务，使用虚构证书，
两个 API 基址和回显地址均由本地服务提供；会话关闭系统代理继承和重定向跟随。
显式使用代理时只接受回环代理。脱敏和输出检查仅匹配合成标记。
不读取真实证书，不改变真实 `results/STOP`，输出写入 `results/dryrun/`。
不带 `--dry-run` 时入口返回 2；`common.init_run`、`common.call` 和公网出口检查
另有独立 fail-closed 防线，不能通过更换 base URL 恢复真实模式。

## 文件职责

- `run_all.py`：离线测试编排、开关矩阵与断言。
- `common.py`：回环会话、串行调用、脱敏、调用日志和结果写入。
- `dryrun_mock.py`：本地伪造厂商、代理与出口服务，拦截非回环网络。
- `p01_*.py` 至 `p13_*.py`：在伪造输入上复验历史能力结论与纯函数。
- `p11_replay.py`、`p13_analyze.py`：已有脱敏样例的离线重放与分析。
- `scan_licence.py`：发送测试结果前做证书泄漏扫描，只输出命中状态。

## 已退役入口

- T003 真实模式及公网出口自检：由正式 ingest 出口和运行日志替代。
- `tb140_daily_bars.py`、`tb140_history_backfill.py`、`tb140_history_supervisor.py`
  的 CLI、回填函数与连接工厂：由正式 `daily-bars-backfill` / multiday / outbox 替代。
- `tb81.py` 的采集入口已退役，可用 `tb81_evidence.py` 分析已有脱敏工件。
- `tb86_history.py` 的真实证书、临时文件与默认连接入口：由正式 ingest 单出口替代；
  `--preflight-only` 仅保留权限、锁和账本状态检查，不读证书、不发请求。

TB140 历史工件继续由 `tb140_history_load.py` 处理。假传输算法在测试层运行。
上述退役入口在读取证书、
创建运行目录或账本之前失败。没有环境变量、命令行参数或真实 base URL 可以重新启用。

历史结果和脱敏样例只作审计证据，不代表当前允许调用的入口。团队工作区与本机
既有文件不在代码分支内删除；运行树替换由后续经批准的部署窗口处理。
