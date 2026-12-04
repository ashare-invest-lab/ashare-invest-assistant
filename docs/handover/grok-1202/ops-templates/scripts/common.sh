# 公共：只在用户机 WSL root 下 source。
# 凭据不进本文件：数据库用户/库名取容器环境变量；麦蕊许可由运行环境注入 ${MAIRUI_LICENCE}，禁止明文。
# 必设环境变量见 README.md（AIA_ROOT / OBS / TEAM_RUNTIME / TEAM_REPORTS / SYNC_*）。
export TZ=Asia/Shanghai
: "${SYNC_LIVE:=${AIA_ROOT:?请设置 AIA_ROOT 或 SYNC_LIVE（本机 live worktree）}}"
: "${SYNC_RUNTIME:=${TEAM_RUNTIME:?请设置 TEAM_RUNTIME 或 SYNC_RUNTIME}}"
: "${OBS:?请设置 OBS（脚本暂存目录，不要写入个人用户路径）}"
export SYNC_LIVE SYNC_RUNTIME OBS
export TEAM_REPORTS="${TEAM_REPORTS:-}"
export SYNC_ORDER="${SYNC_ORDER:-G-OPS-MAIRUI-FULLMKT-1201}"
export SYNC_BASE="${SYNC_BASE:?请设置 SYNC_BASE（同步前回退点，见 MANIFEST）}"
export SYNC_TARGET="${SYNC_TARGET:?请设置 SYNC_TARGET（目标 HEAD，见 MANIFEST）}"
export SYNC_DIRTY="${SYNC_DIRTY:-src/backend/app/workers/ingest.py}"
export SYNC_DIRTY_SHA="${SYNC_DIRTY_SHA:?请设置 SYNC_DIRTY_SHA（本机 ingest.py sha256，见 MANIFEST）}"
LOGD=$SYNC_RUNTIME/sync-$SYNC_ORDER
mkdir -p $LOGD
setup_sg() { rm -rf /tmp/sg && mkdir -p /tmp/sg/lib && for f in sync-s1.sh sync-s2-restart.sh; do tr -d '\r' < $OBS/sg/$f > /tmp/sg/$f; done && tr -d '\r' < $OBS/sg/sync-guard.sh > /tmp/sg/lib/sync-guard.sh; }
RO() { docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on' aia-local-postgres-1 \
  sh -c 'psql -X -At -v ON_ERROR_STOP=1 -F "|" -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' sh "$@"; }
CS() { cd $SYNC_LIVE && AIA_PROFILE=dev bash deploy/scripts/compose.sh -f $SYNC_RUNTIME/d1-preflight/d1-override.yml "$@"; }
