# 本机 5 分钟原价参考

用于沪深 2026-08-07 至 2026-12-02 的通达信历史查看。原 1 分钟文件仍按量额规则隔离。
三档同源，仅比较原始四价。不能确认价格权威性、历史时点可得、量额或复权，也不能用于策略。
需在可信、独占的本地目录操作，并事先核实个人使用授权。

## 生成

独立审核各日的公开上市池与三档原件，保留以下 UTF-8 清单。

- `full-states.csv` 按 code、day、status 列出本次目标。仅接受
  `price_match_no_local_outliers` 和 `price_match_flow_outlier`，均不恢复量额。
- `full-receipts.csv` 按 kind、code、day_sha256、lc1_sha256、lc5_sha256
  列出全文件摘要，只有 kind 为 denied 的目标能使用。
- 原批次的 `rejected.csv` 与 `minute_file_catalog.csv` 分别证明量额隔离和原目录未登记。
- 本版本 `config/trading_calendar.json` 约束可用日期。

批准摘要按上述五份文件的顺序拼接五个 SHA256 原始 32 字节结果，再算 SHA256。
摘要只绑定字节，不能证明批准者身份。应从独立可信记录核准摘要，不从任意待加载文件自动取值。

在项目根目录用有 NumPy 的 Python 先预览，再核准输出的摘要。

```powershell
$args5 = @('--vipdoc', $vipdoc, '--root', $data, '--review', $review, '--proof', $approval)
python -B scripts/offline/tdx_price_reference.py @args5
python -B scripts/offline/tdx_price_reference.py @args5 --apply $snapshot
```

每个入选日重验原件 SHA256、完整 240/48 格、有效四价、成交存在及三档四价对应关系。
1 分钟仅允许规范完整日的 13:00 → 11:30 修复。只保存源自 5 分钟文件的 48 根四价。
输入变化、歧义、任何已选日无法复核都拒绝生成。不复制原包。
快照名称为摘要加 `.tdx5`，存放在核查目录。头部绑定批准、分钟目录、日历及生成脚本。
压缩体为逐股日定长记录，含 9 字节代码、4 字节日期及 48 组四价整数分，整数均为无符号小端。

## 查看

```powershell
python -E -P -X utf8 -B scripts/offline/minute_view.py --root $data --hf-sha $hf --tdx-sha $tdx `
  --five-file (Join-Path $review "$snapshot.tdx5") --five-sha $snapshot
```

单独复制查看器时，以下五个文件须保持相对目录结构和原始字节。
按可信记录校验这些文件后再启动。启动路径可以与脚本目录不同。

- `scripts/offline/minute_view.py`
- `scripts/offline/tdx_price_reference.py`
- `src/backend/app/marketdata/offline_minutes.py`
- `src/backend/app/ingest/minute_catalog.py`
- `config/trading_calendar.json`

仍需本地数据根目录、两份已核准的分钟目录、对应行情分片和五分钟快照。
Python 环境须提供 NumPy、PyArrow 和上海时区数据，显示图形窗口需要 Tk。
原目录、快照摘要或日期不符即停止。未配置快照时行为不变。
查无分钟记录时，仅快照包含的股票日可显示 5 分钟价格。不能覆盖原来源或补个别分钟。
脚本、日历或目录字节变化后，须重新核验并核准新快照。
