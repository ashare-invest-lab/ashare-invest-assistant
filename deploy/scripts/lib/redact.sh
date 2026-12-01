#!/usr/bin/env bash
# 日志脱敏过滤器（可单独执行，也可被 source 后调用 aia_redact）。
# 覆盖：用户名字面量（AIA_TERM_USERNAME / AIA_REDACT_LITERALS / --literal，均无默认真值）、
# token、证券代码、证书 UUID。实现见同目录 redact.py。
_AIA_REDACT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AIA_REDACT_PY="${_AIA_REDACT_DIR}/redact.py"
unset _AIA_REDACT_DIR

aia_redact() {
  # usage: aia_redact [--literal NAME]...   (reads stdin)
  python3 "$AIA_REDACT_PY" "$@"
}

# 被 source 时只导出函数；直接执行则作为过滤器。
if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  return 0
fi

exec python3 "$AIA_REDACT_PY" "$@"
