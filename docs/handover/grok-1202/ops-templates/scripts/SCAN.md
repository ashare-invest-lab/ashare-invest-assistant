# 模板脱敏扫描（编排者，2026-12-02 北京）

对象：docs/handover/grok-1202/ops-templates/scripts/ 全部文件。

```
secret_scan files: 扫描 16 个文件版本，阻断 0，警告 0
INF no leaks found
个人路径/许可明文/长 hex 检索（/mnt/、Users、Administrator、licen[cs]e\s*[:=]、[0-9a-f]{32,}）命中：0
```

说明：common.sh 注释中出现 ${MAIRUI_LICENCE} 变量名，不含值。

## 运维席自扫（原文，05:19）


命令（在 `templates/` 下）：

```bash
rg -n -i 'licen|token|secret|password|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32,}' .
```

本单扫描结果（无明文许可、无许可 URL、无 32 位以上实哈希、无 UUID 值）：

| 文件 | 命中 | 说明 |
|---|---|---|
| common.sh | `${MAIRUI_LICENCE}` | 环境变量占位，禁止写入明文 |
| s615.sh | 抽核用的 uuid/长 hex/licen/token 正则 | 用于检查 se1 输出，不是凭据 |
| tests/rollq-readonly-test.sh | 对临时 ledger 的敏感词计数 | 同上 |

已有 se1 抽核（不在本单重跑）：北京 2026-12-02 04:31，UUID/密钥/证书/用户标识 0，见 `reports/G-OPS-SYNC-615.md` 与 `reports/FM1127-B1-health-t1170.md`。
