# SYNC-1212B｜ai.0｜DONE 已切换，待异席登录态走查
## 预备记录
2026-12-12 03:44 MST（丹佛）。仅完成预备，等待固定头两条 push 工作流成功及当轮切换令。未轮询 CI。
- 现役 main-live 独立 HEAD 与 rollback/pre-sync-1212b 均为 f1f5891d47c498c0834f4b1a9102a575dce84ee4。origin/main 固定 58762686d6ce50992c3fba18c989aacf6821bb05，含 #974、#970。差量 38 文件，10 个后端模块、9 个前端文件，0 迁移、0 部署脚本变化。三方合并预演树 66d58dd51df901b292804e6b161bb3d5ddffdd24 等于目标树。
- 证据目录 ~/.local/state/aia-8080-backups/SYNC-1212B/（0700）。db-backup.sh --protect 新建 aia-20261212T104224Z.dump，0600，pg_dump -Fc，1339046296 字节。独立 SHA-256 0c8af5f124b73b9e9947d6793938ae273abbaecbf9dd7d75f65f762d2fa583be 与元数据一致。pg_restore -l 成功，2541 行。未轮转、未实际还原。
- 现役 nginx 镜像、aia-frontend:aia-local 与保护标签 aia-frontend:rollback-pre-58762686 同为 sha256:c3007dbb0f84b667bd9e1710e214067db6f4658b09bb1e1506fa43c44aba7c42。未改现役标签。
- 仅从目标 git archive 构建 aia-frontend:sync-1212b-58762686，镜像 sha256:3b803ce3f2f2b13497b3096beeb35ac2adba56d3ba3b947f8e5bef33bc90bd47，revision 与目标一致。冻结 pnpm-lock.yaml，锁文件摘要未变。离线二次提取复核 dist 97 文件、HTML 15 个入口引用与 92 个 JS，定点 Vitest 4 文件 132 例全过。临时容器未启动，容器与 /tmp 副本已清理。
- --plan、--preflight 通过，现役五后端基线摘要匹配，八实例身份及启动时间未变，8/8 healthy、9/9 公共 HTTP 200、Alembic 0060，维护标记 0。未改运行树、未重启服务、未启用调度。
## 双绿且接到指令后执行
单条命令为 `~/.local/state/aia-8080-backups/SYNC-1212B/cutover.sh forward --apply`。脚本复核固定头双绿、唯一维护标记、备份与回退点，普通合并，经 restart-guard 和 compose.sh --existing-only 重启五后端、仅重建 nginx，保留 PG/Redis。核 50 项模块摘要、健康、路由、静态资源与外呼增量，成功释放标记。60 秒为目标，尚未实测本轮切换耗时。
失败自动尝试回退，人工回退入口为 `~/.local/state/aia-8080-backups/SYNC-1212B/cutover.sh restore --apply`。回退失败则保留维护标记待查。

## 切换完成｜2026-12-12 04:10:01–04:11:07 MST（丹佛）
- ci 48964436598 与 secret-scan 48964436594 同头 push 均 completed/success。复核 0600 备份、回退引用和 aia-frontend:rollback-pre-58762686 保护标签，维护标记 0→唯一→0。
- f1f5891d 普通合入 58762686d6ce50992c3fba18c989aacf6821bb05，现役 5a37c2b0ac73ffec0189d57f48b1e14981525e28，双亲已核，树 66d58dd51df901b292804e6b161bb3d5ddffdd24 与目标一致，工作树干净。
- restart-guard 与 compose.sh --existing-only 重启五后端，模块 SHA-256 50/50。PG、Redis 身份和启动时间未变，0060 无 DDL。仅重建 nginx，aia-local 指向候选镜像，四路 HTML 与 92/92 JS 均匹配。
- 8/8 healthy、9/9 公共 HTTP 200，ingest_request_log 与策略求值增量均 0。切换至验收 66 秒，超预估 6 秒。证据见受控目录 cutover.times、services.after、frontend.online、http.after、db.after。待 Kimi 只读登录走查。
