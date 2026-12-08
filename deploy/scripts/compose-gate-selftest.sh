#!/usr/bin/env bash
# Nine fail-closed cases for compose-gate.sh. Everything is a temp PATH stub:
# no real compose/docker/stack is contacted and no real secret directory is read.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/compose-gate.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
ROOT="$TMP/repo"
mkdir -p "$ROOT/deploy/scripts" "$TMP/bin-root" "$TMP/bin-nonroot" "$TMP/secrets"
cp "$SCRIPT" "$ROOT/deploy/scripts/compose-gate.sh"
chmod +x "$ROOT/deploy/scripts/compose-gate.sh"
LOG="$TMP/compose.log"
: > "$LOG"
for name in db_password_aia_api db_password_aia_ingest db_password_aia_maint; do
  printf 'sentinel-%s' "$name" > "$TMP/secrets/$name"
done

cat > "$TMP/bin-root/id" <<'SH'
#!/bin/sh
[ "${1-}" = "-u" ] && { echo 0; exit 0; }
exec /usr/bin/id "$@"
SH
cat > "$TMP/bin-nonroot/id" <<'SH'
#!/bin/sh
[ "${1-}" = "-u" ] && { echo 1000; exit 0; }
exec /usr/bin/id "$@"
SH
cat > "$TMP/fake-compose" <<'SH'
#!/bin/sh
printf 'compose:%s\n' "$*" >> "$FAKE_LOG"
case "$1" in
  --get) printf '%s\n' 'aia-test'; exit 0 ;;
  up|stop|down) exit 0 ;;
  *) exit 0 ;;
esac
SH
cat > "$TMP/fake-docker" <<'SH'
#!/bin/sh
printf 'docker:%s\n' "$*" >> "$FAKE_LOG"
case "$1" in
  ps)
    if [ "${2-}" = "-a" ]; then
      printf '%s\n' "${FAKE_PRE-}"
    else
      [ "${FAKE_PS_FAIL:-0}" -eq 1 ] && exit 1
      printf '%s\n' "${FAKE_POST-}"
    fi
    exit 0 ;;
  start) exit 0 ;;
esac
exit 0
SH
chmod +x "$TMP/bin-root/id" "$TMP/bin-nonroot/id" "$TMP/fake-compose" "$TMP/fake-docker"

run() {
  PATH="${RUN_ID_PATH:-$TMP/bin-root}:$PATH" \
  AIA_SECRETS_DIR="${RUN_SECRETS_DIR:-$TMP/secrets}" \
  AIA_COMPOSE_BIN="$TMP/fake-compose" \
  AIA_DOCKER_BIN="$TMP/fake-docker" \
  AIA_GUARD_WAIT_SECONDS=0 AIA_GUARD_POLL_SECONDS=0.05 \
  FAKE_LOG="$LOG" FAKE_PRE="${RUN_FAKE_PRE-}" FAKE_POST="${RUN_FAKE_POST-}" \
  FAKE_PS_FAIL="${RUN_FAKE_PS_FAIL:-0}" \
  bash "$ROOT/deploy/scripts/compose-gate.sh" "$@"
}
fail() { printf 'SELFTEST FAIL: %s\n' "$*" >&2; exit 1; }
ok() { printf 'SELFTEST OK: %s\n' "$*"; }
expect_fail() {
  local label="$1"; shift
  : > "$LOG"
  if run "$@" >"$TMP/out" 2>&1; then fail "$label unexpectedly passed"; fi
  ok "$label rejected"
}
expect_ok() {
  local label="$1"; shift
  : > "$LOG"
  run "$@" >"$TMP/out" 2>&1 || fail "$label unexpectedly failed"
  ok "$label passed"
}

# 1. non-root: reject before any compose/dockerd action.
RUN_ID_PATH="$TMP/bin-nonroot" expect_fail "non-root" up
[ ! -s "$LOG" ] || fail "non-root called compose/docker"
! grep -q 'sentinel-' "$TMP/out" || fail "secret content printed"

# 2. secrets dir missing / not a directory.
RUN_SECRETS_DIR="$TMP/missing-dir" expect_fail "secrets-dir-missing" up
[ ! -s "$LOG" ] || fail "missing secrets dir called compose"
printf 'not-a-directory\n' > "$TMP/not-a-dir"
RUN_SECRETS_DIR="$TMP/not-a-dir" expect_fail "secrets-not-dir" up
[ ! -s "$LOG" ] || fail "non-dir secrets called compose"

# 3. one required password file missing.
rm -f "$TMP/secrets/db_password_aia_ingest"
RUN_SECRETS_DIR="$TMP/secrets" expect_fail "password-missing" up
[ ! -s "$LOG" ] || fail "missing password called compose"
printf 'sentinel' > "$TMP/secrets/db_password_aia_ingest"

# 4. a db_password_* path is a directory, not a regular file.
rm -f "$TMP/secrets/db_password_aia_api"
mkdir "$TMP/secrets/db_password_aia_api"
RUN_SECRETS_DIR="$TMP/secrets" expect_fail "password-directory" up
[ ! -s "$LOG" ] || fail "password directory called compose"
rmdir "$TMP/secrets/db_password_aia_api"
printf 'sentinel-api' > "$TMP/secrets/db_password_aia_api"

# 5. start succeeds but health is unhealthy -> rollback to empty pre-state.
RUN_FAKE_PRE='' RUN_FAKE_POST='api|running|unhealthy' RUN_SECRETS_DIR="$TMP/secrets" expect_fail "unhealthy-rollback" up
tr '\n' ' ' < "$LOG" | grep -q 'compose:up' || fail "unhealthy did not start"
tr '\n' ' ' < "$LOG" | grep -q 'compose:down' || fail "unhealthy did not rollback"

# 6. all normal -> up and health pass.
RUN_FAKE_PRE='' RUN_FAKE_POST='api|running|healthy' RUN_SECRETS_DIR="$TMP/secrets" expect_ok "healthy-pass" up
tr '\n' ' ' < "$LOG" | grep -q 'compose:up' || fail "healthy did not start"
! tr '\n' ' ' < "$LOG" | grep -q 'compose:down' || fail "healthy rolled back"

# 7. running without a healthcheck -> rollback to empty pre-state.
RUN_FAKE_PRE='' RUN_FAKE_POST='api|running|none' RUN_SECRETS_DIR="$TMP/secrets" expect_fail "no-healthcheck-rollback" up
tr '\n' ' ' < "$LOG" | grep -q 'compose:up' || fail "no healthcheck did not start"
tr '\n' ' ' < "$LOG" | grep -q 'compose:down' || fail "no healthcheck did not rollback"

# 8. a previously running container missing after up -> rollback non-empty state.
RUN_FAKE_PRE=$'api|running\nworker|running' RUN_FAKE_POST='api|running|healthy' RUN_SECRETS_DIR="$TMP/secrets" expect_fail "missing-running-container-rollback" up
tr '\n' ' ' < "$LOG" | grep -q 'compose:stop' || fail "missing container did not stop project"
tr '\n' ' ' < "$LOG" | grep -q 'docker:start api' || fail "missing container did not restart api"
tr '\n' ' ' < "$LOG" | grep -q 'docker:start worker' || fail "missing container did not restart worker"

# 9. post-start docker ps failure -> rollback instead of direct failure.
RUN_FAKE_PRE='' RUN_FAKE_PS_FAIL=1 RUN_SECRETS_DIR="$TMP/secrets" expect_fail "health-query-failure-rollback" up
tr '\n' ' ' < "$LOG" | grep -q 'compose:up' || fail "health query failure did not start"
tr '\n' ' ' < "$LOG" | grep -q 'compose:down' || fail "health query failure did not rollback"

# All assertions: guard never reads or prints the sentinel password values.
! grep -q 'sentinel-' "$TMP/out" || fail "secret content printed"
printf 'compose-gate-selftest: 9 classes passed\n'
