#!/usr/bin/env bash
# Ubuntu 24.04 hosted x64 runners can advertise the Azure mirror first even
# when its package downloads are too slow for the Chromium installation.
set -euo pipefail

mirrors=${APT_MIRRORS_FILE:-/etc/apt/apt-mirrors.txt}
apt_config=${APT_CONF_DIR:-/etc/apt/apt.conf.d}/99-ci-chromium-deps
azure=http://azure.archive.ubuntu.com/ubuntu/
archive=https://archive.ubuntu.com/ubuntu/

if [[ -f $mirrors ]]; then
  cat -- "$mirrors" || :
fi

if proof=$(timeout --kill-after=2s 8s pnpm exec playwright install-deps --dry-run chromium) &&
   [[ $proof == 'All system dependencies are installed.' ]]; then
  printf '%s\n' "$proof"
  exit 0
fi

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
    sleep 2
  fi
done
exit 1
