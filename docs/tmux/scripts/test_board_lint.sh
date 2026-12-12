#!/usr/bin/env bash
# board_lint 通过/拒绝用例：stdin、--git-diff（含 ++ 坏内容）、hook 行为。
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LINT="$DIR/board_lint"
pass=0
fail=0

ok() {
  local name="$1" line="$2"
  if printf '%s\n' "$line" | python3 "$LINT" --quiet >/dev/null 2>&1; then
    pass=$((pass + 1))
  else
    echo "FAIL(pass case): $name" >&2
    fail=$((fail + 1))
  fi
}

bad() {
  local name="$1" line="$2"
  if printf '%s\n' "$line" | python3 "$LINT" --quiet >/dev/null 2>&1; then
    echo "FAIL(reject case unexpectedly passed): $name" >&2
    fail=$((fail + 1))
  else
    pass=$((pass + 1))
  fi
}

ok "标准 DONE 行" '- 2026-12-12 11:30 MST｜BOARD-LINT-AI6｜DONE｜工具已就绪｜docs/tmux/scripts/board_lint'
ok "WIP 行含空格结论" '- 2026-12-12 11:30 MST｜CI-WATCH-984｜WIP｜ci 49009962673 在跑｜done/IDLE-FILL-1212/x.md'
ok "PASS 行" '- 2026-12-12 11:30 MST｜T1｜PASS｜通过｜docs/a.md'
bad "新增空白行" ''
bad "缺 '- ' 前缀" '2026-12-12 11:30 MST｜T2｜DONE｜无前缀｜docs/a.md'
bad "四列" '- 2026-12-12 11:30 MST｜T3｜DONE｜少一列'
bad "六列" '- 2026-12-12 11:30 MST｜T4｜DONE｜多一列｜docs/a.md｜多余'
bad "非五状态" '- 2026-12-12 11:30 MST｜T5｜KEEP-FOLD｜坏状态｜docs/a.md'
bad "小写状态" '- 2026-12-12 11:30 MST｜T6｜done｜坏状态｜docs/a.md'
bad "假日期" '- 2026-02-30 11:30 MST｜T7｜DONE｜假日期｜docs/a.md'
bad "假分钟" '- 2026-12-12 24:00 MST｜T8｜DONE｜假时间｜docs/a.md'
bad "缺 MST" '- 2026-12-12 11:30｜T9｜DONE｜缺时区｜docs/a.md'
bad "单号为空" '- 2026-12-12 11:30 MST｜｜DONE｜空单号｜docs/a.md'
bad "结论为空" '- 2026-12-12 11:30 MST｜T10｜DONE｜｜docs/a.md'
bad "路径为空" '- 2026-12-12 11:30 MST｜T11｜DONE｜结论｜'
bad "路径尾空格" '- 2026-12-12 11:30 MST｜T12｜DONE｜结论｜docs/a.md '

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
(
  cd "$tmp"
  git init -q
  git config user.email test@example.com
  git config user.name test
  mkdir -p docs/tmux
  printf '%s\n' '- 2026-12-11 10:00 MST｜OLD｜DONE｜旧行｜docs/old.md' > docs/tmux/BOARD.md
  git add . && git commit -qm base
  printf '%s\n' '- 2026-12-12 11:30 MST｜NEW｜DONE｜新行｜docs/new.md' >> docs/tmux/BOARD.md
  git add . && git commit -qm add-ok
  if python3 "$LINT" --git-diff "$(git rev-parse HEAD~1)" "$(git rev-parse HEAD)" --quiet; then
    true
  else
    echo "FAIL(git-diff pass case)" >&2
    exit 1
  fi
  printf '%s\n' '- 2026-12-12 11:31 MST｜BAD｜KEEP-FOLD｜坏行｜docs/bad.md' >> docs/tmux/BOARD.md
  git add . && git commit -qm add-bad
  if python3 "$LINT" --git-diff "$(git rev-parse HEAD~1)" "$(git rev-parse HEAD)" --quiet >/dev/null 2>&1; then
    echo "FAIL(git-diff reject status case unexpectedly passed)" >&2
    exit 1
  fi
  # 坏内容以 ++ 开头：diff 行为 +++...，不得被当成文件头略过
  printf '%s\n' '++bad content' >> docs/tmux/BOARD.md
  git add . && git commit -qm add-plusplus
  if python3 "$LINT" --git-diff "$(git rev-parse HEAD~1)" "$(git rev-parse HEAD)" --quiet >/dev/null 2>&1; then
    echo "FAIL(git-diff ++ content was skipped)" >&2
    exit 1
  fi
  # 上游对象不存在：--git-diff 必须报错非零
  if python3 "$LINT" --git-diff 0123456789abcdef0123456789abcdef01234567 "$(git rev-parse HEAD)" --quiet >/dev/null 2>&1; then
    echo "FAIL(missing upstream object unexpectedly passed)" >&2
    exit 1
  fi
)
pass=$((pass + 4))

# hook 行为：在临时仓内复制 scripts 目录后模拟 stdin
(
  cd "$tmp"
  mkdir -p docs/tmux/scripts
  cp -r "$DIR/." docs/tmux/scripts/
  B="$(git rev-parse HEAD~3)"
  OKC="$(git rev-parse HEAD~2)"
  BADC="$(git rev-parse HEAD~1)"
  printf 'refs/heads/tmux/board %s refs/heads/tmux/board %s\n' "$OKC" "$B" | bash docs/tmux/scripts/hooks/pre-push
  if printf 'refs/heads/tmux/board %s refs/heads/tmux/board %s\n' "$BADC" "$B" | bash docs/tmux/scripts/hooks/pre-push >/dev/null 2>&1; then
    echo "FAIL(hook invalid range unexpectedly passed)" >&2
    exit 1
  fi
  if printf 'refs/heads/other %s refs/heads/other %s\n' "$BADC" "$B" | bash docs/tmux/scripts/hooks/pre-push >/dev/null 2>&1; then
    :
  else
    echo "FAIL(hook blocked non-target ref)" >&2
    exit 1
  fi
  if printf 'refs/heads/tmux/board %s refs/heads/tmux/board %s\n' "$OKC" 0123456789abcdef0123456789abcdef01234567 | bash docs/tmux/scripts/hooks/pre-push >/dev/null 2>&1; then
    echo "FAIL(hook missing upstream unexpectedly passed)" >&2
    exit 1
  fi
)
pass=$((pass + 4))

if bash -n "$DIR/hooks/pre-push"; then
  pass=$((pass + 1))
else
  echo "FAIL(pre-push syntax)" >&2
  fail=$((fail + 1))
fi

if [ "$fail" -ne 0 ]; then
  echo "board_lint tests: FAIL（$fail 项失败，$pass 项通过）" >&2
  exit 1
fi
echo "board_lint tests: PASS（$pass 项：stdin/拒绝/git-diff/hook 行为/语法）"
