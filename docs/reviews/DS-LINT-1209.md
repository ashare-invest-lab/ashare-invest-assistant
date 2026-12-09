# DS-LINT-1209 静态检查清单

- 抬头：2026-12-09 13:24 MST（America/Denver；北京 2026-12-10 04:24 CST）｜执行人：ai.3（%4）｜单据：`pane/DS-LINT-1209.md`
- 固定基线：`origin/main`=`647f1922931b78d48b37b5d6a5dc6cb2c5cfba6b`（`git fetch` 后实测）；工作树 `/mnt/f/ashare-invest-assistant/.worktrees/DS-LINT-1209`，分支 `cli/DS-LINT-1209` 从 origin/main 起、工作树干净。
- 环境：Python 3.12.3；`uv sync --frozen` 于 `src/backend`（`UV_PROJECT_ENVIRONMENT=/tmp/dp-lint-venv`）；ruff **0.17.3**、mypy **2.4.1**。未改 lock 文件或依赖声明。

## 结论

**DONE；ruff 0 报错、mypy 0 错误。** 在本工作树按仓库配置跑 ruff（`src/backend`, `--no-cache`）与 mypy（`app`，strict 配置）均退出码 0，无任何规则/错误行；近两周（`--since=2026-11-25`）改过的文件 **1002** 个（其中 `src/backend/` **232** 个、`.py` 468 个），**0** 个文件有 ruff/mypy 报错。未改代码、未自动修复、未格式化。

## 方法与命令

- ruff：`cd src/backend && /tmp/dp-lint-venv/bin/ruff check --no-cache --output-format=json .` → 退出码 0，输出 `[]`；配置来自 `src/backend/pyproject.toml`（`extend-exclude` 含 `probes`、`migrations`）。
- mypy：`cd src/backend && /tmp/dp-lint-venv/bin/mypy --cache-dir /tmp/dp-lint-mypy-cache --no-error-summary --show-error-codes` → 退出码 0，无输出；配置 `files=["app"]`、`strict=true`。
- 近两周文件：`git log --since=2026-11-25 --name-only --pretty=format: origin/main | sed '/^$/d' | sort -u`，去重 **1002** 个；与 ruff/mypy 结果做文件交集。
- 缓存均在 `/tmp`（ruff `--no-cache`、mypy `--cache-dir /tmp/...`），未在工作树生成检查缓存；本报告是唯一仓库变更。

## 按文件汇总

| 文件 | ruff 规则计数 | mypy 错误计数 | 是否近两周改过 |
|---|---|---|---|
| （无报错文件） | — | — | — |

- 有 ruff/mypy 报错的文件：**0**；因此没有可列的文件级规则计数，也没有落在近两周集合上的报错文件。
- 总数：ruff **0**、mypy **0**、有错误文件 **0**、近两周且有错误文件 **0**。

## Top 规则

- ruff Top 规则：无（0 报错）。
- mypy 错误码 Top：无（0 错误）。

## 未验证

- 本单只跑 ruff 与 mypy；前端 eslint/tsc、CI 其他检查（secret-scan、vitest、schemathesis 等）不在本单工具范围，**未验证**。
- ruff 覆盖范围为 `src/backend` 按仓库配置（`probes`、`migrations` 被配置排除）；mypy 覆盖配置的 `app`；配置外文件未验证。
- 近两周文件集按 `origin/main` 固定 SHA 的 `git log --since=2026-11-25` 计算；后续 main 移动需重跑。

## 越界与脱敏自述

- 只读检查：未改实现代码、tests、运行树、容器、`.env`、密钥、HALT/STOP；未重启、未删数据、未推 main、未开 PR；未自动修复或格式化。仅新建本报告并推 `cli/DS-LINT-1209`。
- 未读取密钥、麦蕊数据、私有样本、股东代码、持仓、日志原文；未输出真实证券代码、持仓、价格、连接串、证书、口令、Cookie、令牌或环境值；报告只有文件路径、规则/错误计数与版本信息。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/方法/按文件汇总/Top/未验证/越界/门禁齐全；数字与实测一致（1002、232、468、0/0/0/0）；无真实证券代码、持仓、价格、连接串、证书。
