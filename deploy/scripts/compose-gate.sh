#!/usr/bin/env bash
# Root-only, fail-closed wrapper for `docker compose up`.
#
#   bash deploy/scripts/compose-gate.sh up [compose args...]
#
# It checks only existence/type of the configured database-password files; it
# never opens, prints, copies or logs their contents. On a failed start or an
# unhealthy post-start state it attempts to restore the recorded pre-start
# container state. This wrapper is not a replacement for compose.sh's own
# project/env resolution.
{ set +x; } 2>/dev/null
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_BIN="${AIA_COMPOSE_BIN:-$HERE/compose.sh}"
DOCKER_BIN="${AIA_DOCKER_BIN:-docker}"
WAIT_SECONDS="${AIA_GUARD_WAIT_SECONDS:-300}"
POLL_SECONDS="${AIA_GUARD_POLL_SECONDS:-1}"
REQUIRED_PASSWORDS="${AIA_GUARD_REQUIRED_PASSWORDS:-db_password_aia_api db_password_aia_ingest db_password_aia_maint}"

say() { printf 'STEP %s %s\n' "$1" "$2"; }
fail() { say "${1:-guard}" FAIL; exit "${2:-1}"; }

if [ "${1-}" != up ]; then
  say usage FAIL
  printf 'usage: %s up [compose args...]\n' "$0" >&2
  exit 2
fi
shift

if [ "$(id -u 2>/dev/null || printf '%s' 1)" != 0 ]; then
  fail root
fi
say root OK

if [ -z "${AIA_SECRETS_DIR-}" ] || [ ! -d "$AIA_SECRETS_DIR" ]; then
  fail secrets_dir
fi
say secrets_dir OK

password_found=0
for path in "$AIA_SECRETS_DIR"/db_password_*; do
  [ -e "$path" ] || continue
  password_found=1
  if [ ! -f "$path" ] || [ -d "$path" ]; then
    fail password_type
  fi
done
if [ "$password_found" -ne 1 ]; then
  fail password_missing
fi
for name in $REQUIRED_PASSWORDS; do
  if [ ! -f "$AIA_SECRETS_DIR/$name" ] || [ -d "$AIA_SECRETS_DIR/$name" ]; then
    fail "password_$name"
  fi
done
say passwords OK

project="$("$COMPOSE_BIN" --get COMPOSE_PROJECT_NAME 2>/dev/null)" || fail project
if [ -z "$project" ]; then
  fail project
fi

prestate="$("$DOCKER_BIN" ps -a --no-trunc \
  --filter "label=com.docker.compose.project=$project" \
  --format '{{.Names}}|{{.State}}' 2>/dev/null)" || fail prestate
say prestate OK

# The recorded state is the rollback instruction; it contains no secret data.
rollback() {
  if [ -z "$prestate" ]; then
    "$COMPOSE_BIN" down >/dev/null 2>&1 || return 1
    return 0
  fi
  "$COMPOSE_BIN" stop >/dev/null 2>&1 || return 1
  while IFS='|' read -r name state; do
    [ -n "$name" ] || continue
    if [ "$state" = running ]; then
      "$DOCKER_BIN" start "$name" >/dev/null 2>&1 || return 1
    fi
  done <<< "$prestate"
  return 0
}

if ! "$COMPOSE_BIN" up -d "$@" >/dev/null 2>&1; then
  rollback || fail rollback
  fail compose_up
fi
say compose_up OK

deadline=$(( $(date +%s) + WAIT_SECONDS ))
row_pattern='^[^|]+\|[^|]+\|[^|]+$'
while :; do
  if ! poststate="$("$DOCKER_BIN" ps --no-trunc \
    --filter "label=com.docker.compose.project=$project" \
    --format '{{.Names}}|{{.State}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' 2>/dev/null)"; then
    rollback || fail rollback
    fail health_query
  fi
  healthy=1
  count=0
  post_running='|'
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    if [[ ! "$line" =~ $row_pattern ]]; then
      rollback || fail rollback
      fail health_query
    fi
    IFS='|' read -r name state health <<< "$line"
    count=$((count + 1))
    if [ "$state:$health" != running:healthy ]; then
      healthy=0
    fi
    if [ "$state" = running ]; then
      post_running+="$name|"
    fi
  done <<< "$poststate"
  while IFS='|' read -r name state _; do
    [ "$state" = running ] || continue
    case "$post_running" in
      *"|$name|"*) ;;
      *) healthy=0 ;;
    esac
  done <<< "$prestate"
  if [ "$count" -eq 0 ]; then
    healthy=0
  fi
  if [ "$healthy" -eq 1 ]; then
    say health OK
    exit 0
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    rollback || fail rollback
    fail health
  fi
  sleep "$POLL_SECONDS"
done
