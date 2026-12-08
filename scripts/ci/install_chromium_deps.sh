#!/usr/bin/env bash
# Ubuntu 24.04 hosted x64 runners can advertise the Azure mirror first even
# when its package downloads are too slow for the Chromium installation.
set -euo pipefail

mirrors=${APT_MIRRORS_FILE:-/etc/apt/apt-mirrors.txt}
apt_config=${APT_CONF_DIR:-/etc/apt/apt.conf.d}/99-ci-chromium-deps
azure=http://azure.archive.ubuntu.com/ubuntu/
archive=https://archive.ubuntu.com/ubuntu/

if [[ ${CHROMIUM_DEPS_RUN_PID:-} != "$$" ]]; then
  if [[ -f $mirrors ]]; then
    cat -- "$mirrors" || :
  fi

  if proof=$(timeout --kill-after=2s 8s pnpm exec playwright install-deps --dry-run chromium) &&
     [[ $proof == 'All system dependencies are installed.' ]]; then
    printf '%s\n' "$proof"
    exit 0
  fi

  # Adopt orphaned descendants of sudo even when they are in a new session.
  # The exec preserves our PID and resumes the install after the dry-run.
  if command -v fuser >/dev/null && command -v python3 >/dev/null; then
    exec python3 -c '
import ctypes
import os
import sys

PR_SET_CHILD_SUBREAPER = 36
if ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
    print("Could not adopt orphaned apt processes for retry cleanup", file=sys.stderr)
os.environ["CHROMIUM_DEPS_RUN_PID"] = str(os.getpid())
os.execv(sys.argv[1], sys.argv[1:])
' "$BASH" "$0" "$@"
  fi
fi

proc_dir=${PROC_DIR:-/proc}
read -r -a apt_lock_files <<< "${APT_LOCK_FILES-/var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock /var/cache/apt/archives/lock}"

mirror_tmp=$(mktemp -d)
restore_mirrors=false
cleanup() {
  local status=$?
  sudo rm -f -- "$apt_config" || status=1
  if [[ $restore_mirrors == true ]]; then
    sudo tee "$mirrors" < "$mirror_tmp/original" >/dev/null || status=1
  fi
  rm -rf -- "$mirror_tmp" || status=1
  exit "$status"
}
trap cleanup EXIT

sudo tee "$apt_config" >/dev/null <<'EOF'
Acquire::Retries "3";
Acquire::http::Timeout "20";
Acquire::https::Timeout "20";
Acquire::Languages "none";
DPkg::Lock::Timeout "60";
EOF

prioritize_archive() {
  local source
  if [[ $restore_mirrors == false ]]; then
    source=$mirror_tmp/original
    cp -- "$mirrors" "$source"
    restore_mirrors=true
  else
    source=$mirror_tmp/retry
    cp -- "$mirrors" "$source"
  fi
  awk -v target="$archive" -v priority_pattern="$1" \
    'BEGIN {FS=OFS="\t"} $1==target && $2 ~ priority_pattern {$2="priority:0"} {print}' \
    "$source" | sudo tee "$mirrors" >/dev/null
}

fast_download() {
  local result
  result=$(curl --silent --fail --range 0-524287 --max-filesize 524288 --max-time 2 \
    --output /dev/null --write-out '%{http_code} %{size_download}' "$1") &&
    [[ $result == '206 524288' ]]
}

apt_lock_holders() {
  local lock holders
  for lock in "${apt_lock_files[@]}"; do
    if [[ -e $lock ]] && holders=$(sudo fuser "$lock" 2>/dev/null); then
      printf '%s\n' "$holders"
    fi
  done
}

read_process_stat() {
  local line
  local -n fields=$2
  IFS= read -r line 2>/dev/null < "$proc_dir/$1/stat" || return 1
  # Strip the parenthesized command name before indexing the stat fields.
  read -r -a fields <<< "${line##*) }"
  [[ ${fields[0]:-Z} != Z && ${fields[0]:-X} != X &&
     ${fields[1]:-} =~ ^[0-9]+$ && ${fields[19]:-} =~ ^[0-9]+$ ]]
}

owned_process_start() {
  local pid=$1 start
  local -a stat
  read_process_stat "$pid" stat || return 1
  start=${stat[19]}
  while (( stat[1] > 1 )); do
    if [[ ${stat[1]} == "$$" ]]; then
      printf '%s\n' "$start"
      return 0
    fi
    read_process_stat "${stat[1]}" stat || break
  done
  return 1
}

recover_apt_locks() {
  local holders pid comm start waited
  local -a pids stat signaled=()
  local -A pending=() names=() seen=()

  if ! command -v fuser >/dev/null; then
    echo 'Skipping apt lock cleanup because fuser is unavailable' >&2
    sleep 2
    return
  fi
  holders=$(apt_lock_holders)
  if [[ -z $holders ]]; then
    sleep 2
    return
  fi

  read -r -a pids <<< "${holders//$'\n'/ }"
  for pid in "${pids[@]}"; do
    [[ $pid =~ ^[1-9][0-9]*$ && -z ${seen[$pid]:-} ]] || continue
    seen[$pid]=1
    IFS= read -r comm 2>/dev/null < "$proc_dir/$pid/comm" || continue
    case $comm in
      apt-get|apt|dpkg|http|https|store|gpgv|methods|\
      cdrom|copy|file|mirror|mirror+copy|mirror+file|mirror+http|mirror+https|rred|sqv) ;;
      *) continue ;;
    esac
    if start=$(owned_process_start "$pid") && sudo kill -TERM "$pid" 2>/dev/null; then
      pending[$pid]=$start
      names[$pid]=$comm
      signaled+=("TERM $pid/$comm")
    fi
  done

  for ((waited = 0; waited < 5; waited++)); do
    for pid in "${!pending[@]}"; do
      if ! read_process_stat "$pid" stat || [[ ${stat[19]} != "${pending[$pid]}" ]]; then
        unset 'pending[$pid]'
      fi
    done
    (( ${#pending[@]} )) || break
    sleep 1
  done
  for pid in "${!pending[@]}"; do
    # Check the start time again in case the PID was reused during the grace period.
    if read_process_stat "$pid" stat && [[ ${stat[19]} == "${pending[$pid]}" ]] &&
       IFS= read -r comm 2>/dev/null < "$proc_dir/$pid/comm" && [[ $comm == "${names[$pid]}" ]] &&
       sudo kill -KILL "$pid" 2>/dev/null; then
      signaled+=("KILL $pid/$comm")
    fi
  done
  if (( ${#signaled[@]} )); then
    printf 'Cleaned up apt lock holders: %s\n' "${signaled[*]}" >&2
  fi

  for ((waited = 0; waited < 20; waited++)); do
    [[ -n $(apt_lock_holders) ]] || return 0
    sleep 1
  done
  if [[ -n $(apt_lock_holders) ]]; then
    echo 'Apt locks still held after 20 seconds, continuing with the retry' >&2
  fi
}

if [[ -f $mirrors && ! -L $mirrors ]] &&
   grep -Fxq "${azure}"$'\tpriority:1' "$mirrors" &&
   grep -Fxq "${archive}"$'\tpriority:2' "$mirrors"; then
  # Probe an actual distribution package from the runner's apt metadata.
  # A slow or inconclusive fallback keeps the image's original mirror order.
  if package=$(apt-cache show fonts-freefont-ttf | awk '/^Filename: / && !name {name=$2} END {print name}') &&
     [[ $package =~ ^pool/main/f/fonts-freefont/[a-zA-Z0-9.+~_-]+\.deb$ ]] &&
     ! fast_download "$azure$package" && fast_download "$archive$package"; then
    # Change only the priority of the HTTPS Ubuntu archive already on this image.
    prioritize_archive '^priority:2$'
    echo "Using the runner's responsive Ubuntu archive for Chromium dependencies"
  fi
fi

for attempt in 1 2 3; do
  if (( attempt > 1 )) && [[ -f $mirrors && ! -L $mirrors ]] &&
     awk -F '\t' -v target="$archive" '$1==target && $2 ~ /^priority:[0-9]+$/ {found=1} END {exit !found}' "$mirrors"; then
    prioritize_archive '^priority:[0-9]+$'
    printf 'Chromium dependencies retry %d/3: using %s with priority 0\n' "$attempt" "$archive"
  fi

  started=$SECONDS
  printf 'Installing Chromium system dependencies (attempt %d/3)\n' "$attempt"
  if timeout --kill-after=10s 75s pnpm exec playwright install-deps chromium; then
    printf 'Chromium dependencies attempt %d/3 succeeded in %ds\n' "$attempt" "$((SECONDS - started))"
    exit 0
  else
    status=$?
    printf 'Chromium dependencies attempt %d/3 failed after %ds (exit %d)\n' \
      "$attempt" "$((SECONDS - started))" "$status" >&2
  fi
  if (( attempt < 3 )); then
    recover_apt_locks
  fi
done
exit 1
