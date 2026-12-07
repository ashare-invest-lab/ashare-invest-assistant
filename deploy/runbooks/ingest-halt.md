# ingest 停机标志（T-O66b）

## 路径（与 compose / 镜像约定一致；后端按此改常量）

| 用途 | 最终路径 | 载体 |
|------|----------|------|
| 状态根（ingest 独占） | `/run/aia/state/` | 具名卷 `<前缀>_ingest_state`，属主 10001、700 |
| 停机标志目录 | `/run/aia/state/halt/` | 同上（例：`…/halt/mairui-daily.HALTED`） |
| 授权收据目录 | `/run/aia/receipts/` | 具名卷 `<前缀>_aia_receipts`，root 属主；ingest/worker **:ro** |
| 解密临时文件 | `/run/aia/tmp/` | ingest **独占 tmpfs**（mode=0700,uid=10001,noexec,nosuid） |

装入收据的步骤见 `receipts.md`。**只删收据文件不能恢复出口**（权威来源是数据库 `upstream_halted` / 停机标志；人工解除停机标志按下文授权口径批准，见下文）。

旧路径对照（后端待改）：`/run/aia/mairui-daily.HALTED` → `/run/aia/state/halt/mairui-daily.HALTED`；`/run/aia/mairui-daily.tmp` → `/run/aia/tmp/mairui-daily.tmp`；`/run/aia/authorizations/mairui-daily.json` → `/run/aia/receipts/mairui-daily.json`。

## 换机 / 重建语义

- **权威来源是数据库**（如事件行上的 `upstream_halted` / `ops.data_licence_events` 中 ingest 写入的限流暂停）。卷里的停机标志只是本机缓存。
- 文件丢了（新卷、换机、误删）也照样停；不要靠「文件不在了」来判断可以恢复外呼。

## 收盘日线例行批次漏采

在 ingest 日志中查找 `daily_bars_routine_missed`。这条 WARNING 表示该例行批次已因窗口到期失败，提交时仍无请求尝试记录。日志含交易日和 outbox ID；可用下面的只读查询核对该批次（psql 变量 `outbox_id` 取日志所给的值）。

```sql
SELECT trade_date, batch_seq, status, error_code, attempted_at
FROM app.daily_bars_outbox
WHERE id = :'outbox_id'::uuid;
```

漏采对应 `failed`、`daily_bars_batch_expired`、`attempted_at IS NULL`。已有尝试记录的到期批次和正常完成的批次都不会触发此提醒。后续 tick 跳过已终结批次；重复查阅同一 ID 是同一次事件。

## 解除停机标志（人工清除，按授权口径批准）

生产操作的授权口径以团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 14 行、第 996-998 行为准。

| 可由编排者代批的事项 | 须用户本人批准的事项 |
| --- | --- |
| t1119/t1120 核定范围内的全市场麦蕊补全、真调麦蕊、#639 已批升级、按卡清闩和冻结、`--apply` 续批；国内服务器生产部署（先备份、可回滚，团队工作区 `/workspace/team/rules/TEAM-RULES.md` 第 247 行「11-16 05:44 MST 红线审批委托」）。由编排者登记范围、固定版本、唯一运维出口、限额、闩与回退条件，依既有授权执行，无须再次向本人索批。 | 删除用户数据、花钱、以用户名义对外发送、恢复外网出口、启用策略，以及超出本人已批范围或条件的扩权。 |

**HALT 永不自动清除。** 人工清除 HALT 按上表批准：已知 HALT 事件须由授权运维按既有 runbook 人工清除，清闩凭据只认维护审计＋用户本人批准记录；依 t1120 按卡清闩、冻结的，以该本人授权和对应执行卡为批准记录，无须再次向本人索批；超出执行卡的清闩须用户本人批准。

恢复外网出口须用户本人批准，t1679u、t1120 均未覆盖。

1. 先确认数据库侧限流/暂停条件已消除或用户明确要求恢复（人工核对，不自动）。
2. 按上文授权口径取得批准记录后，由授权运维人工删本机标志文件，例如：
   ```bash
   deploy/scripts/compose.sh exec -u 0 ingest rm -f /run/aia/state/halt/mairui-daily.HALTED
   ```
   （路径以实际文件名为准；不要在未取得批准记录时删除。）
3. 不要手工清理 `ops.data_licence_events`（见 `database.md` §6.1）。
4. 旧部署若仍有 `<前缀>_aia_run` 卷：T-O66b 已不再挂载；确认无需要后可人工删除该卷，不自动迁移内容。
