# G12-ALERT-PRECHECK-1209：G12-ALERT `643eedf3` 推前机械预检

- 抬头：2026-12-09 16:28 MST（America/Denver；北京 2026-12-10 07:28 CST）｜执行人：ai.3（%4）｜单据：`pane/G12-ALERT-PRECHECK-1209.md`
- 对象：worktree `G12-ALERT-1209` 的 `tmux/G12-ALERT-1209`@`643eedf3bed395a055007ec3d77b1b8d913a06c4`（本地未推送），基线 `647f1922`；8 文件、+2295／-2。
- 契约：`origin/orch/tmux-direction`@`9815e4e4f5b88c92691e835885333b5cde938f5e`:docs/tmux/contracts/G12-ALERT-1209.md。
- 方法：只 `git show`／`git diff`／`git grep` 读；未跑 pytest、变异、PG、Redis、Docker，未读 .env／inspect，未改 Claude worktree 或 team-b。
- 分支：`cli/G12-ALERT-PRECHECK-1209`，从 `origin/main`=`224faf3faa05378dbdee6a423efa9f23df77a31d` 起；只加本报告。

## 结论

**9 项机械核对通过，0 项不通过。** 测试与变异未复跑（按单据），Claude 自报 122 例 0 skip、变异 68/69 未独立验证。

## 逐项核对

### 1 虚构数据 — 通过
- 新增测试未出现证券代码：`git grep -nE '99999[0-9]|[0-9]{6}\.(SH|SZ|BJ)' 643eedf3 -- tests/backend/api_app/test_ingest_receipt_alerts.py tests/backend/unit/test_receipt_metadata.py` 0 命中；测试夹具为虚构哨兵、额度与时间，未见真实价格、持仓、金额。证据：两测试文件全文件（`test_receipt_metadata.py:1-1190`、`test_ingest_receipt_alerts.py:1-529`）扫描为 0；未抄任何值。

### 2 调试残留 — 通过
- 新增行无 `print(`、`breakpoint()`、`pdb`、`TODO`/`FIXME`/`XXX`、`console.log`、大段注释代码或临时硬编码路径。
- 全文件扫描命中的 `src/backend/app/workers/ingest.py:441,444,458,460` 为基线已有的启动错误输出（`print(..., file=sys.stderr)`），不在本次 diff（该文件本次仅 +6 行，见 `workers/ingest.py:270-275`）；新增文件 0 命中。

### 3 密钥／令牌／口令／认证头／连接串／内网地址 — 通过（1 处测试替身已报备）
- 新增生产代码 `app/ingest/receipt_metadata.py` 0 命中；新增测试 1 处：`tests/backend/unit/test_receipt_metadata.py:281`，类别＝本地回环假 Redis 连接串（端口 1、无凭据、故障注入替身），非真实 DSN；未抄值。
- 其余命中均为基线既有文本，非本次新增：`docs/api-contract.md:291,313,450-452,597,614,976,978,1287,1640,2104,2110`（契约字段/示例）、`src/backend/app/config.py:91-93,129-143`（私网 CIDR 与敏感键名清单）、`src/backend/app/workers/ingest.py:87,448`（启动提示/注释）。无真实密钥、令牌、口令或连接串。

### 4 改动行数 — 通过
| 文件 | +n/-m |
|---|---|
| docs/api-contract.md | +2/-1 |
| src/backend/app/config.py | +4/-0 |
| src/backend/app/ingest/receipt_metadata.py | +551/-0 |
| src/backend/app/licences/ingest_status.py | +11/-1 |
| src/backend/app/workers/ingest.py | +6/-0 |
| tests/backend/api_app/test_ingest_receipt_alerts.py | +529/-0 |
| tests/backend/unit/test_receipt_metadata.py | +1190/-0 |
| tests/ci-groups.yaml | +2/-0 |
| **合计** | **8 文件 +2295/-2** |

与自报 8 文件、+2295／-2 完全一致（`git diff --numstat 647f1922 643eedf3`）。

### 5 tests/ci-groups.yaml 两条登记 — 通过
- 登记在 `tests/ci-groups.yaml:338-339`：`test_receipt_metadata.py`→`group: serial_port`，`test_ingest_receipt_alerts.py`→`group: parallel`；两者 `keywords` 均为非空字符串列表（各 4 项），`unverified: false`。
- 路径为规范 POSIX 相对路径，文件在 `643eedf3` 真实存在（`git ls-tree` 命中）；基线 `647f1922` 无同名登记（重复数为 0），两条互不重复。
- 该文件本次仅 `+2/-0`，追加在文件末尾，其他行未动（`git diff 647f1922 643eedf3 -- tests/ci-groups.yaml`）。

### 6 契约允许改动表 — 通过
- 8 个文件与契约「允许改动」表对应：`app/config.py`、`app/workers/ingest.py`、新建 `app/ingest/receipt_metadata.py`、`app/licences/ingest_status.py`、`docs/api-contract.md`、两个新建测试；`tests/ci-groups.yaml` 不在表内，但按 12-09 14:21 裁定放行“只追加两行”，实测确实只有 `+2/-0`，无其他改动。
- 证据：契约 `docs/tmux/contracts/G12-ALERT-1209.md:11-18`；`git diff --name-status` 与本报告第 4 项。

### 7 开关默认值 — 通过
- `src/backend/app/config.py:494`：`ingest_receipt_alerts_enabled: bool = False`，环境变量 `INGEST_RECEIPT_ALERTS_ENABLED`（:491-493 注释），默认关。
- 新增代码均以 `getattr(settings, "ingest_receipt_alerts_enabled", False)` 读取（`receipt_metadata.py:188`、`ingest_status.py:194`、`workers/ingest.py:272`），未把默认改成开；未发现从 yaml 取值的改动。测试内显式开启属夹具，不影响生产默认。

### 8 A1s 静态守卫（新增 receipt_metadata.py）— 通过
- 仅静态扫：`receipt_metadata.py:15-50` 导入 `datetime/json/logging/os/stat/uuid`、`pathlib`、`redis` 及 `app.*` 常量；无 `socket`、`ssl`、`requests/httpx/urllib/aiohttp/http` 客户端库、无 `mairuiapi` 字面量、无 `importlib/__import__/exec/eval` 动态导入。`redis` 为客户端的既有依赖，不属 A1s 禁止的 HTTP 客户端。
- `ingest_status.py:196` 的 `from app.ingest import receipt_metadata` 是函数内静态导入，非动态导入。

### 9 无调试/临时产物入库 — 通过
- `git diff --name-status 647f1922 643eedf3` 仅 8 个文件，无 `.log`、`.out`、`.bak`、缓存、`__pycache__` 或其他临时产物；新增测试用 `tmp_path` 与替身，不落日志文件。

## 未验证

- 未复跑 122 例测试与变异（单据明确不用重跑），Claude 自报的 122/0 与 68/69 未独立验证；T10 的真实隔离 Redis／CI service 未连接验证。
- A1s 为静态扫描，未执行既有守卫测试；契约中的行号引用未按 `origin/main` 逐条重定位。
- 未验证 API/ingest 运行时行为、真实告警排序与开关切换；本报告只覆盖推前机械项。

## 边界与门禁

- 全程只读：未跑测试/变异、未连 PG/Redis/Docker、未起服务、未读 .env、未 inspect、未改 Claude worktree 或共享树；本分支只新增本报告。
- 报告 UTF-8 无 BOM；证据只给 file:line 与类别；未出现证券代码、真实价格/持仓/金额、密钥、令牌、口令、私有标识或连接串明文。
