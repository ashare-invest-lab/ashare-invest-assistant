# 从日报归档比较缺项

本机模式要求已有经授权的 PostgreSQL 只读角色和本地 Unix socket。满足条件后，在受信环境里从仓库根目录使用后端 Python 运行。以下用虚构数据库名和日期演示。

```bash
python -m tests.tools.compare_report_archive \
  --socket-dir /var/run/postgresql --database archive_db --reader archive_reader \
  --baseline 2026-12-01@1 --later 2026-12-02@1 --scope-stdin
```

- 必须从本人或既有授权上下文，通过 `--scope-stdin` 按顺序传入用户 UUID 和账户 UUID，再结束输入。查询先按两者限制，缺少范围直接拒绝。优先指定 `日期@修订`。只给日期时，该日期在指定范围内必须只有一个修订。
- 工具依赖调用前已确认的本人授权。它不认证操作者，数据库只读角色不能替代账户授权。
- 读角色只需对相关列有 `SELECT` 权限。所需列是 `app.daily_reports` 的 `id,user_id,account_id,trade_date,revision,status,generated_at,body,gaps`，`app.daily_report_items` 的 `report_id,security_code,relation,facts`，以及 `app.accounts` 的 `id,user_id`。工具在一个只读事务中查询，并检查角色没有这些表的写权限。
- 归档须为完结的 `ready` 或 `partial` 修订，主缺项和卡片清单须完整一致。显式空数组可比对；缺失清单、归属或时点的旧归档、重复键及未支持的键直接拒绝。上期移除卡在新报保留的展示行不计作当前卡。
- 输出仅有聚合计数。日盈亏、成交额等归档读数缺逐字段的合格口径和时点证明；即使归档里有零值，本入口也保留未列项的 `unverified`，不产生 `verified_recovered`。有单独核实的读数时，按既有手册走匿名证据比对。[日报缺项离线比对](compare-report-gaps.md)
- 输入有歧义、归档不合规或本地只读查询失败时退出 2，错误只提示类别；成功时退出 0。

本入口验证使用隔离 PostgreSQL。按本仓库 Alembic 迁移到 head 后，可用 `DESK_REPORT_ARCHIVE_FIXTURE=1 python -m unittest -v tests.tools.test_compare_report_archive` 复跑。夹具只通过 `/desk-report-archive-fixture` socket 访问显式标记的专用虚构库。
