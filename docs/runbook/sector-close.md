# 行业与概念板块资金收件

上海开市日 15:40 为上游发布与读侧基准。已有 ingest 维护先处理个人例行任务，在 17:45 单出口保护窗结束后开始受控收件。每轮最多一次请求，每证每日最多两次。行业取证监会行业，概念板块单列。实际网关使用同一许可、共享单出口及限速器。[行业接口 113](https://www.mairuiapi.com/hanalyse#api-113) · [概念接口 114](https://www.mairuiapi.com/hanalyse#api-114)

沿用 Compose 的只读收据卷。运维如已核准这两个端点、用户和许可，并确认按频率计费及预算，可在该卷提供 `sector-close.json`。与个人分钟收据使用不同文件。父目录归 root 且组和其他人不可写，文件归 root、0444、普通文件。配置中不放证书正文。

| 字段 | 内容 |
|---|---|
| `kind`、`endpoint` | `sector.close`、`/hibk/zjhhy,/hibk/gnbk` |
| `user_id`、`licence_id` | 获准的同一用户及其有效许可 UUID |
| `not_before`、`expires_at` | 含时区的实际授权起止，截止不含 |
| `quota_basis`、`quota_reference` | `rate_only` 及已经核对的适用额度依据 |
| `max_calls_per_licence_day` | 1 或 2；每个上海交易日同许可行业和概念各至多一次 |

可在同配置的 ingest 容器内运行 `python -m app.cli.sector_close` 看预演。显式 `--run-one` 与常驻维护共用同一把锁、许可和已用次数；已核某类则先跳过。无收据、未开市、停采、撤权或额度不足均不会发出新请求。将一个端点的收件移到其他许可或另一类，不会通过核对。

完整响应使用无浮点舍入损失的解码值保存，数值小数可表示为字符串。业务行使用原收件时间。时间不符、空回包、资金指标全缺和非成功响应分别保留结果。已收件但投影事务中断，可以在授权有效且收件仍在库时用 `--replay-day YYYY-MM-DD` 只读原回执、补写业务投影。已确认在发包前拒绝的预留记为 `dropped`，解除暂停后可重新申领。发包结果未确定时保留原占额，重复命令或重启只读未决状态。

次一开市日在 8080 核验两类上游实收。用正式 GET `/api/v1/market/sector-flows?kind=industry` 或 `?kind=concept` 检查本人许可下的交易日、`data_as_of` 与 `received_at`，确认收到当天批次。`data_as_of` 是该页最早一行的供应商观察时点。来源 `fetched_at` 和行 `received_at` 保留本机实际取得的时间。上海 15:40 继续作为展示当天批次的基准，17:45 为受控采集起点。若实收早于上游刷新，凭实收证据调整起点或另行裁定有界复采。跨交易日、盘中或晚于实收的观察不进入当天投影。

对于旧版本已记为 `wrong_trade_time` 的 HTTP 200，可在原授权有效时执行 `python -m app.cli.sector_close --replay-day YYYY-MM-DD`。命令重验同证、同类、原请求与原文摘要。通过后保留原请求时间和完成时间，状态记为 `done / recorded_after_wrong_trade_time`；重复执行只读出已完成状态。
