#!/usr/bin/env bash
# Disposable, offline fixture. Never accepts a DSN, provider key or production path.
set -euo pipefail
worktree="$(cd "$(dirname "$0")/../../.." && pwd)"
guard="$worktree/src/backend/selfchecks/pnl-local-docker.sh"
/bin/bash "$guard" --check-local
venv="${PNL_TEST_VENV:-$worktree/src/backend/.venv}/bin"
[[ -x "$venv/python" && -x "$venv/alembic" ]] || { echo "Set PNL_TEST_VENV to the backend test environment." >&2; exit 2; }
root="$(mktemp -d /tmp/pnl-input-XXXXXXXX)"
mkdir -m 700 "$root/docker-client"
local_docker() { /bin/bash "$guard" "$root/docker-client" "$@"; }
pg="pnl-input-pg-${root##*-}"
rs="pnl-input-redis-${root##*-}"
pg_created=0; rs_created=0
cleanup() {
  if [[ "$rs_created" = 1 ]]; then local_docker rm -fv "$rs" >/dev/null; fi
  if [[ "$pg_created" = 1 ]]; then
    local_docker exec -u 0 "$pg" chmod 0777 /var/run/postgresql >/dev/null || true
    local_docker rm -fv "$pg" >/dev/null
  fi
  case "$root" in /tmp/pnl-input-*) rm -rf -- "$root";; *) exit 91;; esac
}
trap cleanup EXIT
mkdir "$root"/{pg,redis,uploads}
chmod 0777 "$root"/{pg,redis}
local_docker run --pull=never --network none -d --name "$pg" --tmpfs /var/lib/postgresql/data:rw,size=1g \
  --mount "type=bind,src=$root/pg,dst=/var/run/postgresql" -e POSTGRES_HOST_AUTH_METHOD=trust \
  timescale/timescaledb:2.31.0-pg16 -c listen_addresses='' >/dev/null
pg_created=1
local_docker run --pull=never --network none -d --name "$rs" --mount "type=bind,src=$root/redis,dst=/sock" \
  redis:7.4.12-alpine redis-server --port 0 --unixsocket /sock/redis.sock --unixsocketperm 777 >/dev/null
rs_created=1
for i in {1..80}; do
  if [[ -S "$root/pg/.s.PGSQL.5432" && -S "$root/redis/redis.sock" ]] && local_docker exec "$pg" psql -U postgres -qtAc 'SELECT 1' 2>/dev/null | grep -qx 1; then
    sleep 1
    if local_docker exec "$pg" psql -U postgres -qtAc 'SELECT 1' 2>/dev/null | grep -qx 1; then break; fi
  fi
  sleep 1
done
cd "$worktree/src/backend"
clean=(env -i "HOME=$root" "PATH=$venv:/usr/bin:/bin" "PYTHONPATH=$PWD" "PYTHONDONTWRITEBYTECODE=1" "LANG=C.UTF-8")
"${clean[@]}" "$venv/alembic" -x "url=postgresql+psycopg://postgres@/postgres?host=$root/pg" upgrade head >"$root/migration.log" 2>&1 || { tail -12 "$root/migration.log"; exit 1; }
local_docker exec "$pg" psql -U postgres -qtAc "SELECT version_num FROM alembic_version; SHOW server_version;"
"${clean[@]}" "$venv/python" selfchecks/pnl_input_rehearsal.py "$root" "$pg" "${1:-}"
