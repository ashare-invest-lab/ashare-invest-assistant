#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 4 || ( "$1" != --once && "$1" != --watch ) || "$2" != /* || "$3" != /* || "$4" != /* ]]; then
  echo 'usage: s2-tdx-client-schedule.sh --once|--watch /absolute/state-dir /absolute/client/gbbq /absolute/trading_calendar.json' >&2
  exit 2
fi

mode=$1
state=$2
source_file=$3
calendar=$4
scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export PATH=/usr/local/bin:/usr/bin:/bin

run_tick() (
  [[ -f "$state/enabled" ]] || exit 0
  minute="$(TZ=Asia/Shanghai date +%Y%m%d%H%M)" || exit 1
  case "${minute:8:4}" in
    170[0-9]|171[0-4]) ;;
    *) exit 0 ;;
  esac

  exec 9>>"$state/publish.lock" || exit 1
  flock -n 9 || exit 0
  [[ -f "$state/enabled" ]] || exit 0
  if [[ -f "$state/last-minute" && "$(<"$state/last-minute")" == "$minute" ]]; then
    exit 0
  fi
  printf '%s\n' "$minute" > "$state/last-minute" || exit 1
  exec /bin/bash "$scripts/s2-tdx-client-receipt.sh" "$source_file" "$calendar"
)

if [[ "$mode" == --once ]]; then
  run_tick
  exit
fi

# Run just this job when the host's cron daemon is absent.
[[ -f "$state/enabled" ]] || exit 0
exec 8>>"$state/watcher.lock"
flock -n 8 || exit 0
while [[ -f "$state/enabled" ]]; do
  run_tick || echo 's2_tdx_client: scheduled attempt failed' >&2
  seconds="$(date +%S)"
  sleep "$((60 - 10#$seconds))"
done
