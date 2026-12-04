# 个股资金流区间原件

`python -m app.cli fund-flow-raw` 在 ingest 服务身份下使用 0056 的共享麦蕊出口和现有两张表。每个沪深股票及 20 个已确认交易日的区间最多发一个区间请求。历史请求使用 P2；相同持有人、许可、股票及区间的成功回包可重复读取。

桌面依据已有用户授权，将这个数据集的范围文件安装到原只读回执卷的 `/run/aia/receipts/mairui-stock-fund-flow.json`。沿用根属主、常规文件 0444 和受保护目录的规则。JSON 对象使用下列字段。

| 字段 | 内容 |
|---|---|
| `kind` | `mairui_stock_fund_flow`，对应 `/hsstock/history/transaction/{code}/` |
| `user_id`、`licence_id`、`receipt_id` | 已授权持有人、当前有效许可及本次范围登记的 UUID |
| `codes`、`max_calls` | 明确的沪深股票代码数组（含交易所后缀），本范围允许实发的总笔数 |
| `start`、`end` | ISO 日期，两端均为交易日，包含首尾共 20 个确认开市日 |
| `not_before`、`expires_at` | 带时区的开始及到期时间，发送时须在有效期内 |

在 ingest 容器内，以登记中的一个股票代码执行。导出的文件须使用新路径。命令输出来源、股票、窗口、发前登记与收件时间、原件 ID 和 SHA-256。

```bash
python -m app.cli fund-flow-raw capture --code "$CODE"
python -m app.cli fund-flow-raw read --code "$CODE" --output "$PRIVATE_NEW_FILE"
```

出站前登记 `ops.ingest_request_log` 和 `market.raw_payloads`。原响应字节按 Base64 保存在同次原件记录，校验哈希后按字节导出。已付空数组也保留原件，结果不明、异常或原件冲突的请求需要对账。读取要求当前持有人及许可仍匹配。此入口只收原件，供应商金额单位、完整交易日覆盖、定稿状态及 F21 计算由后续消费方核验。
