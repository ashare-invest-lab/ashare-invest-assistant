# 个股利润表原件

`python -m app.cli income-statement-raw` 在 ingest 服务身份下使用 0056 的共享麦蕊出口、现成的受控授权读取方式和发前账。每次命令最多发一个请求，且只在范围文件写明本人、许可、端点、证券和有效期时才发。请求沿 G-BE-R4-EGRESS 的原利润表请求：共享 STOP、共享出口闩和本链域闩，优先级 P1。没有定时任务调用它；安装授权和真实请求按 [threat-model](../threat-model.md)「硬红线」两列表审批；本域是否在 t1119/t1120 核定范围内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准。

桌面依据已有用户授权，将这个数据集的范围文件安装到原只读回执卷的 `/run/aia/receipts/mairui-financial-income.json`。沿用根属主、常规文件 0444 和受保护目录的规则。JSON 对象使用下列字段。

| 字段 | 内容 |
|---|---|
| `kind` | `mairui_financial_income`，对应 `/hsstock/financial/income/{code}/` |
| `user_id`、`licence_id` | 已授权持有人，及其当前可用的许可（暂停、到期或持有冻结期间不算） |
| `authorization_id` | 本次授权登记的 UUID，发前账按它计已用尝试 |
| `endpoint`、`code` | 请求模板，须与上表一致；唯一的一个沪深股票代码，含交易所后缀 |
| `not_before`、`expires_at` | 带时区的生效及到期时间，发送时须在有效期内：含生效时刻，不含到期时刻 |
| `max_calls` | 整数，本授权证明的余额。缺项、null、非整数或负数都按余额缺证拒发 |

余额只取授权文件与真实账本：`max_calls` 至少为 1，且发前账里没有本授权的尝试，才发这一次。同一授权只发一次，无论回包是什么；余额再大，每次命令也只取 1。命令参数只有 `--code`，它须等于授权里的证券。参数不能自授任何资格，未识别的参数整条拒发。没有授权文件时列出缺项，发送为 0。

在 ingest 容器内，以授权里的证券代码执行。

```bash
python -m app.cli income-statement-raw capture --code "$CODE"
```

命令输出来源、数据集、证券、批次与回执标识、发前登记与收件时间、新增／修订／未变条数和原字节的 SHA-256。没有披露任何一期时批次与回执标识为 `-`。

出站前在 `ops.ingest_request_log` 和 `market.raw_payloads` 登记本证尝试。成功回包的原字节在同一事务里交给 `record_income_receipt`，批次、回执与各期版本同证。回包不是完整成功时，尝试记为失败；已发而结果不明时，尝试保留为未决。两者都不会在同一授权下重发，需要对账。反射了证书的回包不留原件。域闩为 `/run/aia/state/halt/mairui-financial-income.HALTED`，在场或不可读即拒发；清闩按 [threat-model](../threat-model.md)「硬红线」HALT 段审批；本域是否在 t1119/t1120 核定范围或已有执行卡内未验证，未证实前按该表「超出本人已批范围或条件的扩权」须用户本人批准。读回走正式的证券财务 GET 和本人日报，不经过这条命令。

拒发时输出一个固定原因，不带证书、数据库或上游文本。

| 原因 | 含义 |
|---|---|
| `income_statement_scope_missing` | 没有可读的授权文件，随后列出缺项 |
| `income_statement_scope_invalid` | 授权的字段集合、类型、时区或证券代码不合规 |
| `income_statement_endpoint_mismatch` | 授权的端点不是利润表端点 |
| `income_statement_balance_unproven` | 余额缺证 |
| `income_statement_budget_exhausted` | 余额为 0，或本授权已经发过一次；随后给出已用次数与余额 |
| `income_statement_scope_not_yet_valid`、`income_statement_scope_expired` | 发送时刻不在有效期内；随后给出三个时刻 |
| `income_statement_security_mismatch`、`income_statement_security_unknown` | 证券与授权不符，或证券主档里没有这只股票 |
| `income_statement_owner_mismatch`、`income_statement_licence_mismatch` | 持有人未获批准，或不是其当前可用的许可 |
| `income_statement_halted` | 共享 STOP、共享出口闩或本链域闩在场或不可读 |
| `income_statement_argument_not_accepted`、`income_statement_code_invalid` | 未识别的参数，或不是沪深股票代码 |
| `income_statement_shared_egress_busy` | 另一个调用方持有共享出口 |
| `income_statement_reservation_unavailable` | 发线前发前账无法读取或登记 |
| `income_statement_not_sent` | 传输在发出前失败，账上没有留下尝试 |
| `income_statement_result_unknown` | 请求已发出，结果不明，尝试保留为未决 |
| `income_statement_response_unusable` | 回包不是完整成功 |
| `income_statement_receipt_refused` | 回包已收到，回执台账拒收；随后给出台账自己的原因 |
| `income_statement_credential_unavailable` | 许可证书无法读取 |
| `income_statement_capture_failed` | 其他无法具名的失败，细节不输出 |
| `ingest_environment_unavailable` | 命令自己建连接时，环境里带了旧证书变量或主密钥，或没有数据库地址 |

共享出口自己的拒发码（如 `halt_present`、`core_denied`、`shared_pause`）原样输出。
