# SYNC-1212A｜DONE｜ai.0｜已切换并释放维护标记
- 只读核现役 main-live 与已锁定引用 rollback/pre-sync-1212a 均为 556c2d1ec6403e5dbc1b07d9d17bc2ff7b336e75。未修改现役树、镜像标签或容器配置，未重启或重建。
- 保护目录 ~/.local/state/aia-8080-backups/SYNC-1212A/。db-backup.sh --protect 直出 pg_dump -Fc，文件 aia-20261212T083018Z.dump，权限 0600，1316550916 字节，protection=true。未轮转。
- SHA-256 48702c29056973a3a15f6bc3b7464f22ac080b96a9d6e7fe24fe1569293ebcb9 与元数据及独立复算一致。容器同版 pg_restore -l 成功，目录输出 2530 行，未做恢复演练。留 backup.path、backup.sha256、backup.sha256sum、restore.lines。
- 预检前后 runtime/stack-busy-* 均 0。8/8 healthy，9/9 公共路由 HTTP 200，PG 只读事务核 Alembic 0060。未登录或取私有数据。
- aia-local-nginx-1 的配置标签 aia-frontend:aia-local 与当前容器镜像同 ID，另有 aia-frontend:sync-1211g-4241bbaf 指向该镜像。锁存 frontend.live.before 为 sha256:0be9bbd7b085c5d1795168625bf6003f560737868a18810454e558a31b370731。
## 切换前方案（历史）
1. 现役至 0d5cc03f 含 #969 的两处后端生产改动及一项测试。#971、#970 等以最终普通合入头为准，锁定同头双绿、无新增迁移、三方合并树和模块清单，复核备份、回退点及容器基线。未锁最终头前不预设候选。
2. 给上述旧 ID 加保护标签。用目标树 deploy/docker/frontend.Dockerfile 和 src/frontend 构建上下文，冻结 pnpm-lock.yaml 安装并执行 pnpm run build。独立候选标签，离线核对 dist、HTML、引用 JS 与 SHA-256，先完成定点回归。
3. 经切换指令复核无其他维护标记，登记本轮唯一标记、容器基线、外呼计数，普通 merge --no-ff。经 restart-guard 与 compose.sh --existing-only 的受控入口重启 api/worker/beat/signal-rt/ingest，再把候选标为 aia-frontend:aia-local，仅对 nginx 执行 up -d --no-deps --pull never --no-build --force-recreate。PG/Redis 保持原实例。
4. 验树、模块哈希、8/8 健康、9/9 公共路由、线上静态资源哈希、外呼增量 0，释放本轮标记后转非作者登录走查。失败按已触及范围恢复旧树和旧镜像，受控重启并复验。前端仅 restart 不会换入新静态资源。

## 执行完成｜2026-12-12 02:39:26–02:40:45 MST
- GH 前台核 ci 48956071236 与 secret-scan 48956071521 均为目标 push completed/success，脚本再验。旧头 556c2d1e 普通 merge --no-ff 25cb5e36fb59e14bada44e80a7201c91e4e776e7 → 7db5ca76e6c9d19fdd1051137d413d599fbdad07。合并树与目标 f36a7e492f8b85c0117eee88d5c1712a3d067e22 一致，12 文件，0 DDL，Alembic 0060。
- 再核保护备份 0600、摘要一致、pg_restore 目录 2530 行。旧镜像 aia-frontend:rollback-pre-25cb5e36；冻结锁构建 aia-frontend:sync-1212a-25cb5e36（sha256:c3007dbb0f84b667bd9e1710e214067db6f4658b09bb1e1506fa43c44aba7c42），离线前端 113/113。
- restart-guard + compose --existing-only 受控重启五后端，每实例 8 个模块摘要全匹配，nginx 单独重建，PG/Redis 实例和启动时点不变。8/8 healthy，9/9 HTTP 200，4 页 HTML 和 92 个 JS 在线 SHA-256 均与候选一致。切换窗口 ingest_request_log 增量 0，维护标记已解除。后续 1b 单独计数。
- 证据位于同名保护目录，回退入口 ~/.local/state/aia-8080-backups/SYNC-1212A/cutover.sh restore --apply。待非作者登录态走查。

## SYNC-1212A-CATCHUP-DADA4139｜DONE｜ai.0
- 2026-12-12 03:24:13 至 03:25:20 MST（丹佛）。push ci 48959940829 与 secret-scan 48959940913 同头 completed/success。原保护备份 0600，SHA-256 48702c29 前缀、全值重算一致，pg_restore --list 2530 行。保留 rollback/pre-sync-1212a=556c2d1e，新增 rollback/pre-sync-1212a-catchup=7db5ca76。
- main-live 独立 HEAD 普通 merge --no-ff，7db5ca76 + dada4139751facf1ab1e5dc98c43ee248ca00542 → f1f5891d47c498c0834f4b1a9102a575dce84ee4，树 a3ab50480952cbd8e64fc39c2a0e4d9ac27df4d7 与目标一致。仅 #973 五个后端模块、一份 Compose 默认值和一个测试文件。0 DDL，Alembic 0060。
- 唯一维护标记已释放。restart-guard 与 compose.sh --existing-only 仅重启 api/worker/beat/signal-rt/ingest，五模块 × 五实例 SHA-256 25/25 匹配。ingest 重启后 get_settings 实测 VENDOR_ADJUSTMENT_ENABLED=false。nginx、PG、Redis 实例与启动时间均未变。
- 8/8 healthy、9/9 公共 HTTP 200，4 页 HTML 和 92 个在线 JS 摘要与上轮逐项相同。窗口 ingest_request_log 新增 0，盘后策略求值新增 0。证据及本轮回退入口 ~/.local/state/aia-8080-backups/SYNC-1212A/catchup-dada4139/cutover.sh restore --apply。转非作者登录态只读走查。
