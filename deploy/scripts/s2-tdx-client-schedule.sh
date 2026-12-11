#!/usr/bin/env bash
set -euo pipefail
umask 077

# Prefix every line that reaches receipt.log with an ISO-8601 Beijing timestamp so the
# lines can be attributed to a minute: the receipt wrapper's output and the scheduler's
# own runtime diagnostics from reading the Beijing minute onward alike. The wrapper's
# own line and exit status stay unchanged; only this scheduling layer adds the prefix,
# and the usage error line stays unprefixed.
stamp() {
  while IFS= read -r line || [[ -n "$line" ]]; do
    printf '%s %s\n' "$(TZ=Asia/Shanghai date +%Y-%m-%dT%H:%M:%S%:z)" "$line"
  done
}

# Sourced by scripts/ci/tests/test_s2_tdx-client_schedule.sh to exercise stamp alone.
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  return 0
fi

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

# Everything from reading the Beijing minute onward runs here, so the scheduler's own
# runtime diagnostics (a clock read that fails, a publish.lock that cannot be opened, a
# last-minute that cannot be written) reach receipt.log through stamp with the same
# Beijing timestamp as the writer's lines.
tick() (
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
  /bin/bash "$scripts/s2-tdx-client-receipt.sh" "$source_file" "$calendar"
)

run_tick() (
  # pipefail keeps tick's exit status: 0/1/2 from the wrapper, 1 when the clock read,
  # the lock or the minute marker fails. 2>&1 stamps its stdout and stderr alike.
  tick 2>&1 | stamp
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
  run_tick || printf '%s\n' 's2_tdx_client: scheduled attempt failed' | stamp >&2
  seconds="$(date +%S)"
  sleep "$((60 - 10#$seconds))"
done
