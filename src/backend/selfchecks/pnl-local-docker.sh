#!/bin/bash
# Common transport for this fixture's launcher, cleanup, and optional Python diagnostics.
set -eu
deny() { printf '%s\n' 'Local WSL Docker socket required; refusing Docker call.' >&2; exit 2; }
[[ -z ${DOCKER_CONTEXT:-} ]] || deny
case "${DOCKER_HOST:-}" in ''|unix:///run/docker.sock|unix:///var/run/docker.sock) ;; *) deny;; esac
/usr/bin/grep -qi microsoft /proc/sys/kernel/osrelease || deny
[[ ! -L /run/docker.sock && -S /run/docker.sock && -x /usr/bin/docker ]] || deny
[[ "$(/usr/bin/readlink -f /var/run/docker.sock)" == /run/docker.sock ]] || deny
[[ "$(/usr/bin/stat -c '%u:%a' /run)" == 0:755 ]] || deny
case "$(/usr/bin/stat -c '%u:%a' /run/docker.sock)" in 0:660|0:600) ;; *) deny;; esac
[[ "${1:-}" != --check-local ]] || exit 0
cfg="${1:-}"; shift
[[ "$cfg" =~ ^/tmp/pnl-input-[a-zA-Z0-9]{8}/docker-client$ && -d "$cfg" && ! -L "$cfg" ]] || deny
# The launcher created this directory in its private mktemp root. No user Docker config,
# credential store, endpoint variables, or caller-selected CLI are inherited.
exec /usr/bin/env -i HOME="${cfg%/*}" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  /usr/bin/docker --config "$cfg" --host unix:///run/docker.sock "$@"
