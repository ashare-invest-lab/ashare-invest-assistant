#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 2 || "$1" != /* || "$2" != /* || ! -f "$1" || ! -f "$2" ]]; then
  echo 'usage: s2-tdx-client-receipt.sh /absolute/client/gbbq /absolute/trading_calendar.json' >&2
  exit 2
fi

scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
image="$(docker inspect aia-local-worker-1 --format '{{.Image}}')"
docker volume inspect aia-local_aia_receipts aia-local_s2_tdx_client >/dev/null

exec docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user 0:0 --entrypoint python \
  --mount "type=bind,src=$1,dst=/input/gbbq,readonly" \
  --mount "type=bind,src=$2,dst=/input/calendar.json,readonly" \
  --mount "type=bind,src=$scripts/s2-tdx-client-receipt.py,dst=/opt/s2-tdx-client-receipt.py,readonly" \
  --mount 'type=volume,src=aia-local_aia_receipts,dst=/publish/receipts,volume-subpath=s2-tdx-client' \
  --mount 'type=volume,src=aia-local_s2_tdx_client,dst=/publish/snapshots' \
  "$image" -B /opt/s2-tdx-client-receipt.py
