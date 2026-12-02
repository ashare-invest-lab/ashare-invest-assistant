#!/bin/bash
# Negative controls stop before socket inspection or any Docker CLI call.
set -euo pipefail
base="$(cd "$(dirname "$0")" && pwd)"
trace="$(mktemp -d)"
trap 'rm -f -- "$trace/docker" "$trace/called" "$trace/log"; rmdir "$trace"' EXIT
printf '#!/bin/sh\n: > "%s/called"\nexit 99\n' "$trace" >"$trace/docker"
chmod 700 "$trace/docker"
for var in DOCKER_CONTEXT=fixture-context DOCKER_HOST=tcp://fixture.invalid:2375 \
  DOCKER_HOST=ssh://fixture.invalid DOCKER_HOST=unix:///not-an-approved-socket; do
  for target in pnl-local-docker.sh pnl-input-rehearsal.sh; do
    rc=0
    /usr/bin/env -i HOME="$trace" PATH="$trace:/usr/bin:/bin" "$var" \
      /bin/bash -x "$base/$target" --check-local >"$trace/log" 2>&1 || rc=$?
    [[ "$rc" == 2 && ! -e "$trace/called" ]]
    grep -q 'refusing Docker call' "$trace/log"
    # The transport stopped before inspecting the kernel/socket or invoking fixed-path Docker;
    # the full launcher stopped before allocating the work directory and registering cleanup.
    if grep -Eq '^\+ (/usr/bin/grep|exec /usr/bin/env|root=|local_docker )' "$trace/log"; then
      exit 1
    fi
  done
done
printf 'PASS 4 untrusted endpoint/context settings x 2 entry points; no Docker calls\n'
