# A 股个人投资研究与决策助手

从本人持仓和自选出发，盘中看行情，盘后读日报、候选和建议的依据与风险，由本人确认计划并复盘。计划确认不会向券商下单。接手项目先读[当前交接入口](docs/handover/START-HERE.md)，其中列有主线版本、本机 8080 实读结果及仍缺的验收证据。

## 页面与接口入口

本地服务使用回环地址。登录已审核账号后，可按以下顺序使用。

| 用途 | 本机页面 |
| --- | --- |
| 准备本人数据 | [导入持仓并预览](http://127.0.0.1:8080/portfolio/import) · [数据证书设置](http://127.0.0.1:8080/settings/data-licence) |
| 看盘与核对报价日期 | [今日关注](http://127.0.0.1:8080/today) · [交易终端](http://127.0.0.1:8080/terminal) · [市场概览](http://127.0.0.1:8080/market/overview) |
| 查依据、形成计划 | [日报](http://127.0.0.1:8080/daily-reports) · [候选](http://127.0.0.1:8080/candidates) · [建议](http://127.0.0.1:8080/suggestions) · [计划草案](http://127.0.0.1:8080/plan-drafts) · [复盘](http://127.0.0.1:8080/reviews) |

API 前缀为 `/api/v1`。行情读取见 `GET /api/v1/quotes`，服务状态见[存活检查](http://127.0.0.1:8080/api/v1/health/live)与[就绪检查](http://127.0.0.1:8080/api/v1/health/ready)。[REST 契约](docs/api-contract.md) · [API 路由汇总](src/backend/app/api/v1/__init__.py) · [总体方案](docs/plan.md)

## 本地启动

需要 Docker Engine 与 Compose v2。Windows 请在 WSL 终端进入仓库根目录。默认开发配置使用麦蕊回放模式。[Windows 本地运行手册](docs/runbook/windows-local.md)

```bash
deploy/scripts/up.sh
deploy/scripts/compose.sh ps
```

日常停机使用 `deploy/scripts/compose.sh stop`。**`deploy/scripts/down.sh -v` 会删除数据卷，禁止用于日常停机。**

每位用户在「设置 → 数据证书」中录入本人证书，加密入库。封装密钥在仓库外管理，以 Docker secret 挂载，私钥仅供 ingest 使用。环境文件、证书、密钥、真实交割单及私有样本均不得入库。[证书封装密钥运维](deploy/runbooks/data-licence-seal-keys.md)
