#!/usr/bin/env bash
# Offline checks for deploy/scripts/s2-tdx-client-schedule.sh. Synthetic state dirs, a fake
# receipt wrapper and a fake clock only; never invokes Docker, cron or the network.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
deploy="$here/../../../deploy/scripts"
schedule="$deploy/s2-tdx-client-schedule.sh"
writer="$deploy/s2-tdx-client-receipt.py"
wrapper="$deploy/s2-tdx-client-receipt.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
passed=0
stamp_re='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+08:00 (.*)$'

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
ok() { passed=$((passed + 1)); printf 'ok - %s\n' "$*"; }

# One isolated install: the real schedule script next to a fake receipt wrapper.
new_install() {
  local dir="$tmp/install-$1"
  mkdir -p "$dir"
  cp "$schedule" "$dir/s2-tdx-client-schedule.sh"
  cat > "$dir/s2-tdx-client-receipt.sh" <<'FAKE'
printf '%s\n' "$*" >> "$FAKE_ARGS"
if [[ -n "${FAKE_STDOUT:-}" ]]; then printf '%s\n' "$FAKE_STDOUT"; fi
if [[ -n "${FAKE_STDERR:-}" ]]; then printf '%s\n' "$FAKE_STDERR" >&2; fi
if [[ -n "${FAKE_DISABLE_STATE:-}" ]]; then rm -f -- "$FAKE_DISABLE_STATE/enabled"; fi
exit "${FAKE_RC:-0}"
FAKE
  printf '%s\n' "$dir"
}

# A BASH_ENV file that pins the Beijing minute and the seconds the watch loop reads.
fake_clock() {
  local file="$tmp/clock-$1.sh"
  cat > "$file" <<CLOCK
date() {
  case "\${1:-}" in
    '+%Y%m%d%H%M') printf '%s\n' '$2' ;;
    '+%S') printf '59\n' ;;
    *) command date "\$@" ;;
  esac
}
CLOCK
  printf '%s\n' "$file"
}

# A BASH_ENV file whose Beijing minute read fails with a diagnostic on stderr.
failing_clock() {
  local file="$tmp/clock-fail-$1.sh"
  cat > "$file" <<'CLOCK'
date() {
  case "${1:-}" in
    '+%Y%m%d%H%M') printf '%s\n' 's2_tdx_client: clock read failed' >&2; return 1 ;;
    '+%S') printf '59\n' ;;
    *) command date "$@" ;;
  esac
}
CLOCK
  printf '%s\n' "$file"
}

new_state() {
  local dir="$tmp/state-$1"
  mkdir -p "$dir"
  : > "$dir/enabled"
  printf '%s\n' "$dir"
}

run_schedule() {  # run_schedule <install> <clock> <args...>
  local dir="$1" clock="$2"
  shift 2
  rc=0
  output="$(BASH_ENV="$clock" bash "$dir/s2-tdx-client-schedule.sh" "$@" 2>&1)" || rc=$?
}

assert_stamped_output() {  # assert_stamped_output <output> <payload>...
  local out="$1" line i=0
  shift
  local -a got=()
  while IFS= read -r line; do
    [[ "$line" =~ $stamp_re ]] || fail "第 $((i + 1)) 行缺少时间戳：$line"
    got+=("${BASH_REMATCH[1]}")
    i=$((i + 1))
  done <<< "$out"
  [[ $i == $# ]] || fail "行数 $i，预期 $#：$out"
  i=0
  for line in "$@"; do
    [[ "${got[$i]}" == "$line" ]] || fail "第 $((i + 1)) 行内容不符：${got[$i]}"
    i=$((i + 1))
  done
}

# 1. usage contract: exit 2 and the usage text unchanged, without a timestamp.
rc=0
output="$(bash "$schedule" 2>&1)" || rc=$?
[[ $rc == 2 ]] || fail "无参数退出码 $rc，预期 2"
[[ "$output" == 'usage: s2-tdx-client-schedule.sh --once|--watch /absolute/state-dir /absolute/client/gbbq /absolute/trading_calendar.json' ]] || fail "usage 文本变化：$output"
ok '无参数：退出 2 且 usage 文本原样'

# 2. a relative state path is rejected the same way.
rc=0
output="$(bash "$schedule" --once state /abs/gbbq /abs/cal.json 2>&1)" || rc=$?
[[ $rc == 2 && "$output" == usage:* ]] || fail "相对路径未被拒绝：rc=$rc $output"
ok '相对路径：退出 2'

# 3. stamp prefixes every line and keeps the payload byte for byte.
out="$(printf 's2_tdx_client: source_not_updated\n  indented \\ line\ntail without newline' | bash -c 'source "$1"; stamp' _ "$schedule")"
assert_stamped_output "$out" 's2_tdx_client: source_not_updated' '  indented \ line' 'tail without newline'
ok 'stamp：逐行加时间戳且内容不变（含缩进、反斜杠、无换行结尾）'

# 4. stamp reads the real Beijing clock.
stamp_text="${out%% *}"
stamp_epoch="$(date -d "$stamp_text" +%s)"
now_epoch="$(date +%s)"
(( now_epoch - stamp_epoch >= 0 && now_epoch - stamp_epoch < 120 )) || fail "时间戳不是当前北京时间：$stamp_text"
ok 'stamp：时间戳取当前北京时间（+08:00）'

# 5. in-window tick stamps the wrapper line, keeps exit 0 and the wrapper arguments.
install="$(new_install ok)"; clock="$(fake_clock ok 202612111700)"; state="$(new_state ok)"
export FAKE_ARGS="$tmp/args-ok" FAKE_STDOUT='s2_tdx_client: source_not_updated' FAKE_RC=0
unset FAKE_STDERR FAKE_DISABLE_STATE
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
[[ $rc == 0 ]] || fail "窗口内成功退出码 $rc：$output"
assert_stamped_output "$output" 's2_tdx_client: source_not_updated'
[[ "$(<"$state/last-minute")" == 202612111700 ]] || fail 'last-minute 未写入'
[[ "$(<"$FAKE_ARGS")" == '/abs/gbbq /abs/cal.json' ]] || fail "写入器参数不符：$(<"$FAKE_ARGS")"
ok '窗口内：写入器行带时间戳、退出 0、参数原样'

# 6. wrapper failure: its stderr line is stamped and its exit status is preserved.
install="$(new_install fail)"; clock="$(fake_clock fail 202612111701)"; state="$(new_state fail)"
export FAKE_ARGS="$tmp/args-fail" FAKE_STDOUT='' FAKE_STDERR='s2_tdx_client: source_not_updated (source or output validation failed)' FAKE_RC=1
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
[[ $rc == 1 ]] || fail "写入器退出 1 时调度退出码 $rc"
assert_stamped_output "$output" 's2_tdx_client: source_not_updated (source or output validation failed)'
ok '写入器失败：stderr 行带时间戳且退出码 1 透传'

# 7. a wrapper usage error (exit 2) is preserved.
install="$(new_install rc2)"; clock="$(fake_clock rc2 202612111702)"; state="$(new_state rc2)"
export FAKE_ARGS="$tmp/args-rc2" FAKE_STDOUT='' FAKE_STDERR='usage: s2-tdx-client-receipt.sh /absolute/client/gbbq /absolute/trading_calendar.json' FAKE_RC=2
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
[[ $rc == 2 ]] || fail "写入器退出 2 时调度退出码 $rc"
assert_stamped_output "$output" 'usage: s2-tdx-client-receipt.sh /absolute/client/gbbq /absolute/trading_calendar.json'
ok '写入器退出 2 透传'

# 8. outside the window nothing runs.
install="$(new_install out)"; clock="$(fake_clock out 202612111600)"; state="$(new_state out)"
export FAKE_ARGS="$tmp/args-out" FAKE_STDOUT='s2_tdx_client: outside_collection_window' FAKE_STDERR='' FAKE_RC=0
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
[[ $rc == 0 && -z "$output" ]] || fail "窗口外仍有输出或非零退出：rc=$rc output=$output"
[[ ! -e "$FAKE_ARGS" && ! -e "$state/last-minute" ]] || fail '窗口外仍调用了写入器或写了 last-minute'
ok '窗口外：不调用写入器、不写 last-minute、无输出'

# 9. the same minute is attempted once.
install="$(new_install dup)"; clock="$(fake_clock dup 202612111703)"; state="$(new_state dup)"
export FAKE_ARGS="$tmp/args-dup" FAKE_STDOUT='s2_tdx_client: source_not_updated' FAKE_STDERR='' FAKE_RC=0
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
[[ $rc == 0 && -z "$output" ]] || fail "同一分钟第二次仍有输出：$output"
[[ "$(wc -l < "$FAKE_ARGS")" == 1 ]] || fail "同一分钟调用了 $(wc -l < "$FAKE_ARGS") 次"
ok '同一分钟只调用一次'

# 10. watch mode stamps the wrapper line and the scheduled-attempt notice.
install="$(new_install watch)"; clock="$(fake_clock watch 202612111704)"; state="$(new_state watch)"
export FAKE_ARGS="$tmp/args-watch" FAKE_STDOUT='s2_tdx_client: source_not_updated' FAKE_STDERR='' FAKE_RC=1 FAKE_DISABLE_STATE="$state"
run_schedule "$install" "$clock" --watch "$state" /abs/gbbq /abs/cal.json
[[ $rc == 0 ]] || fail "watch 模式退出码 $rc：$output"
assert_stamped_output "$output" 's2_tdx_client: source_not_updated' 's2_tdx_client: scheduled attempt failed'
ok 'watch 模式：写入器行与失败提示都带时间戳'

# 11. the receipt writer and its wrapper keep their own contract.
grep -F 'print(f"s2_tdx_client: {result}")' "$writer" >/dev/null || fail '写入器输出行被改动'
grep -F 'exec docker run' "$wrapper" >/dev/null || fail '回执包装器被改动'
if grep -qE '\bstamp\b' "$writer" "$wrapper"; then fail '时间戳逻辑不应进入写入器'; fi
ok '写入器与回执包装器未改，输出行仍为纯原因码'

# 12. a publish.lock that cannot be opened (a directory here) fails with a stamped
#     scheduler diagnostic of its own; the writer is never called.
install="$(new_install lockdir)"; clock="$(fake_clock lockdir 202612111705)"; state="$(new_state lockdir)"
mkdir -p "$state/publish.lock"
export FAKE_ARGS="$tmp/args-lockdir" FAKE_STDOUT='s2_tdx_client: source_not_updated' FAKE_STDERR='' FAKE_RC=0
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
[[ $rc == 1 ]] || fail "publish.lock 打不开时退出码 $rc，预期 1：$output"
[[ -n "$output" ]] || fail 'publish.lock 打不开时没有任何诊断输出'
while IFS= read -r line; do
  [[ "$line" =~ $stamp_re ]] || fail "调度器诊断行缺少时间戳：$line"
done <<< "$output"
[[ "$output" == *publish.lock* ]] || fail "诊断未提到 publish.lock：$output"
[[ ! -e "$FAKE_ARGS" ]] || fail '锁打不开仍调用了写入器'
[[ ! -e "$state/last-minute" ]] || fail '锁打不开仍写了 last-minute'
ok 'publish.lock 打不开：调度器自身诊断带时间戳、退出码 1、不调用写入器'

# 13. a failing Beijing minute read fails with a stamped diagnostic before any lock,
#     minute marker or writer is touched.
install="$(new_install clockfail)"; clock="$(failing_clock clockfail)"; state="$(new_state clockfail)"
export FAKE_ARGS="$tmp/args-clockfail" FAKE_STDOUT='s2_tdx_client: source_not_updated' FAKE_STDERR='' FAKE_RC=0
run_schedule "$install" "$clock" --once "$state" /abs/gbbq /abs/cal.json
[[ $rc == 1 ]] || fail "分钟时钟读取失败时退出码 $rc，预期 1：$output"
[[ -n "$output" ]] || fail '分钟时钟读取失败时没有任何诊断输出'
while IFS= read -r line; do
  [[ "$line" =~ $stamp_re ]] || fail "时钟诊断行缺少时间戳：$line"
done <<< "$output"
[[ "$output" == *'s2_tdx_client: clock read failed'* ]] || fail "诊断内容不符：$output"
[[ ! -e "$FAKE_ARGS" ]] || fail '时钟读取失败仍调用了写入器'
[[ ! -e "$state/last-minute" ]] || fail '时钟读取失败仍写了 last-minute'
[[ ! -e "$state/publish.lock" ]] || fail '时钟读取失败仍打开了 publish.lock'
ok '分钟时钟读取失败：诊断带时间戳、退出码 1、不碰锁与写入器'

printf 's2 tdx client schedule selftest: %s passed\n' "$passed"
