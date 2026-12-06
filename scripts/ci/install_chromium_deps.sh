#!/usr/bin/env bash
# Ubuntu 24.04 hosted x64 runners can advertise the Azure mirror first even
# when its package downloads are too slow for the Chromium installation.
set -euo pipefail

if proof=$(timeout --kill-after=2s 8s pnpm exec playwright install-deps --dry-run chromium) &&
   [[ $proof == 'All system dependencies are installed.' ]]; then
  printf '%s\n' "$proof"
  exit 0
fi

mirrors=/etc/apt/apt-mirrors.txt
azure=http://azure.archive.ubuntu.com/ubuntu/
archive=https://archive.ubuntu.com/ubuntu/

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
    original=$(mktemp)
    cp -- "$mirrors" "$original"
    restore_mirrors() { sudo tee "$mirrors" < "$original" >/dev/null && rm -f -- "$original"; }
    trap restore_mirrors EXIT
    # Change only the priority of the HTTPS Ubuntu archive already on this image.
    awk -v target="$archive" 'BEGIN {FS=OFS="\t"} $1==target && $2=="priority:2" {$2="priority:0"} {print}' \
      "$original" | sudo tee "$mirrors" >/dev/null
    echo "Using the runner's responsive Ubuntu archive for Chromium dependencies"
  fi
fi

timeout --kill-after=10s 180s pnpm exec playwright install-deps chromium
