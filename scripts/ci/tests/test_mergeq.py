"""T-O115 merge queue rule mirrors and offline self-tests."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
MERGEQ = REPO / "deploy/mergeq/mergeq.sh"
MERGE_APPROVED = REPO / "deploy/mergeq/merge-approved.sh"
STALL = REPO / "deploy/mergeq/mergeq-stall.sh"
MAIN_SHA = "abcdef0123456789abcdef0123456789abcdef01"
HEAD_12, HEAD_13, HEAD_14 = "12" * 20, "13" * 20, "14" * 20
PR_HEADS = {"12": HEAD_12, "13": HEAD_13, "14": HEAD_14}


def require_tools() -> None:
    missing = [name for name in ("flock", "timeout", "jq") if shutil.which(name) is None]
    if missing:
        pytest.fail("CI 必需工具缺失: " + ", ".join(missing))


def make_gh(path: Path, mode: str = "empty") -> None:
    path.write_text(f'''#!/bin/bash
mode="${{FAKE_GH_MODE:-{mode}}}"
fail_on="${{FAKE_GH_FAIL_ON:-}}"
hang_on="${{FAKE_GH_HANG_ON:-}}"
empty_object='{{}}'
printf '%s\\n' "$*" >>"$MQ_RT/gh-calls"
if {{ [ "$mode" = fail ] || [ -n "$fail_on" ]; }} && {{ [ -z "$fail_on" ] || [[ "$*" == *"$fail_on"* ]]; }}; then echo boom >&2; exit 7; fi
if [ "$mode" = hang ] || {{ [ -n "$hang_on" ] && [[ "$*" == *"$hang_on"* ]]; }}; then sleep "${{FAKE_GH_SLEEP:-5}}"; exit 0; fi
case "$*" in
  "api repos/"*"/compare/"*)
    pair="${{2##*/}}"
    base="${{pair%%...*}}"
    result=$(jq -r --arg pair "$pair" '.[$pair] // "non-ancestor"' <<<"${{FAKE_COMPARE:-$empty_object}}")
    case "$result" in
      ancestor) merge_base="$base" ;;
      non-ancestor) merge_base="{MAIN_SHA}" ;;
      fail) echo boom >&2; exit 7 ;;
      timeout) sleep 2; exit 0 ;;
      missing-fields) printf '{{"base_commit":{{"sha":"%s"}}}}\\n' "$base"; exit 0 ;;
      wrong-base) printf '{{"base_commit":{{"sha":"{MAIN_SHA}"}}, "merge_base_commit":{{"sha":"%s"}}}}\\n' "$base"; exit 0 ;;
      *) exit 1 ;;
    esac
    printf '{{"base_commit":{{"sha":"%s"}},"merge_base_commit":{{"sha":"%s"}}}}\\n' "$base" "$merge_base"
    ;;
  "pr merge "*)
    if [[ " ${{FAKE_MERGE_FAIL_PRS:-}} " == *" $3 "* ]]; then echo boom >&2; exit 7; fi
    printf '{{}}\\n'
    ;;
  "api repos/"*"/actions/workflows/ci.yml/runs?"*) echo "${{FAKE_PR_CI_HISTORY:-$empty_object}}" ;;
  *"api repos/"*) printf 'abcdef0123456789abcdef0123456789abcdef01\\n' ;;
  "run list "*) printf 'abcdef0123456789abcdef0123456789abcdef01 completed %s\\n' "${{FAKE_MAIN_CI:-success}}" ;;
  "pr list "*) printf '[]\\n' ;;  # mergeq-stall.sh
  "api graphql "*)
    if [ "${{FAKE_STOP_AFTER_TWO_ROUNDS:-0}}" = 1 ] && [ "$(grep -c '^api graphql ' "$MQ_RT/gh-calls")" -eq 3 ]; then
      touch "$MQ_RT/mergeq.STOP"
      unset FAKE_PR_PAGES FAKE_PR_LIST
    fi
    if [ -v FAKE_PR_PAGES ]; then
      printf '%s\\n' "$FAKE_PR_PAGES"
      exit "${{FAKE_LIST_RC:-0}}"
    else
      jq -n --arg numbers "${{FAKE_PR_LIST:-}}" '
        [$numbers | split("\\n")[] | {{number:tonumber, isDraft:false}}] as $nodes
        | {{data:{{repository:{{pullRequests:{{nodes:$nodes, totalCount:($nodes | length),
            pageInfo:{{hasNextPage:false, endCursor:null}}}}}}}}}}'
    fi
    ;;
  "pr view 12 "*"mergeCommit"*|"pr view 13 "*"mergeCommit"*|"pr view 14 "*"mergeCommit"*) printf '{MAIN_SHA}\\n' ;;
  "pr view 12 "*|"pr view 13 "*|"pr view 14 "*)
    mergeable="${{FAKE_MERGEABLE:-MERGEABLE}}"
    if [ "$3" = 12 ]; then
      if [ -f "$MQ_RT/pr-view-12" ]; then
        case "${{FAKE_PR_VIEW_RETRY:-$mergeable}}" in
          fail) echo boom >&2; exit 7 ;;
          timeout) sleep 2; exit 0 ;;
          *) mergeable="${{FAKE_PR_VIEW_RETRY:-$mergeable}}" ;;
        esac
      else
        touch "$MQ_RT/pr-view-12"
      fi
    fi
    file="src/a.py"
    if [ "${{FAKE_FILES:-sensitive}}" = sensitive ]; then file="deploy/env/.env"; fi
    statusCheckRollup='[{{"name":"ci","conclusion":"SUCCESS"}}]'
    round=$(grep -c '^api graphql ' "$MQ_RT/gh-calls")
    jq -n --arg n "$3" --arg round "$round" --arg mergeable "$mergeable" --arg file "$file" \\
      --argjson checks "${{FAKE_STATUS_CHECK_ROLLUP:-$statusCheckRollup}}" \\
      --argjson heads '{json.dumps(PR_HEADS)}' --argjson views "${{FAKE_PR_VIEWS:-$empty_object}}" '
      {{baseRefName:"main", headRefName:("feature-" + $n), headRefOid:$heads[$n],
        isCrossRepository:false, isDraft:false, mergeable:$mergeable,
        statusCheckRollup:$checks, files:[{{path:$file}}]}}
      + ($views[$n] // {{}}) + ($views[$round + ":" + $n] // {{}})'
    ;;
  *) printf '{{}}\\n' ;;
esac
''', encoding="utf-8")
    path.chmod(0o755)


def run(cmd, env, timeout=30):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def run_merge_case(
    tmp_path: Path, fail_on: str = "", *, with_gate: bool = True,
    priority: str = "", compare=None, views=None, gate_heads=None, **overrides,
):
    app, bindir, rt = tmp_path / "app", tmp_path / "bin", tmp_path / "runtime"
    app.mkdir(); bindir.mkdir(); rt.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh")
    if with_gate:
        (app / "merge-approved.sh").write_text(f"""#!/bin/bash
if [ "$1" = "${{FAKE_GATE_REJECT_PR:-}}" ]; then exit 1; fi
jq -nr --arg n "$1" --argjson heads '{json.dumps(gate_heads or {})}' \
  --argjson defaults '{json.dumps(PR_HEADS)}' '$heads[$n] // $defaults[$n]'
""")
        (app / "merge-approved.sh").chmod(0o755)
    if priority:
        (rt / "mergeq.priority").write_text(priority)
    make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_PR_LIST": "12", "FAKE_FILES": "normal"}
    if fail_on:
        env["FAKE_GH_FAIL_ON"] = fail_on
    env["FAKE_COMPARE"] = json.dumps(compare or {})
    env["FAKE_PR_VIEWS"] = json.dumps(views or {})
    env["MQ_UNKNOWN_RETRY_SLEEP"] = "0"
    env.update(overrides)
    return run(["bash", str(app / "mergeq.sh")], env), rt


def pr_view_calls(calls: list[str]) -> list[str]:
    return [call for call in calls if call.startswith("pr view 12 ") and "mergeCommit" not in call]


@pytest.mark.parametrize(("override", "interval"), [(None, 60), ("7", 7)])
def test_queue_polls_at_configured_interval_and_rechecks_gates(
    tmp_path: Path, override: str | None, interval: int
) -> None:
    require_tools()
    runtime, bin_dir, app = (tmp_path / name for name in ("runtime", "bin", "app"))
    for folder in (runtime, bin_dir, app):
        folder.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh")
    make_gh(bin_dir / "gh-fixture")
    (runtime / "main-ci").write_text("failure")
    (runtime / "head").write_text(HEAD_12)
    (runtime / "approved").write_text(HEAD_12)
    (bin_dir / "gh").write_text(r"""#!/bin/bash
export FAKE_MAIN_CI=$(cat "$MQ_RT/main-ci")
export FAKE_PR_VIEWS=$(jq -n --arg head "$(cat "$MQ_RT/head")" '{"12": {"headRefOid": $head}}')
exec "$(dirname "$0")/gh-fixture" "$@"
""")
    (bin_dir / "sleep").write_text(f"""#!/bin/bash
printf 'sleep %s\\n' "$1" >>"$MQ_RT/gh-calls"
case $(grep -c '^sleep ' "$MQ_RT/gh-calls") in
  1) echo success >"$MQ_RT/main-ci"; echo {HEAD_13} >"$MQ_RT/head" ;;
  2) echo {HEAD_13} >"$MQ_RT/approved" ;;
  3) touch "$MQ_RT/mergeq.STOP" ;;
esac
""")
    for command in ("gh", "sleep"):
        (bin_dir / command).chmod(0o755)
    (app / "merge-approved.sh").write_text(r"""#!/bin/bash
head=$(cat "$MQ_RT/head")
printf 'approval %s %s\n' "$1" "$head" >>"$MQ_RT/gh-calls"
[ "$head" = "$(cat "$MQ_RT/approved")" ] || exit 1
printf '%s\n' "$head"
""")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GH_REPO": "test/example",
           "MQ_RT": str(runtime), "MQ_ONCE": "0", "FAKE_PR_LIST": "12", "FAKE_FILES": "normal"}
    if override is None:
        env.pop("MQ_SLEEP", None)
    else:
        env["MQ_SLEEP"] = override

    result = run(["bash", str(app / "mergeq.sh")], env, timeout=10)
    assert result.returncode == 0, result
    calls = (runtime / "gh-calls").read_text().splitlines()
    main_reads = [index for index, call in enumerate(calls) if "/commits/main" in call]
    sleeps = [index for index, call in enumerate(calls) if call.startswith("sleep ")]
    assert len(main_reads) == len(sleeps) == 3
    assert main_reads[0] < sleeps[0] < main_reads[1] < sleeps[1] < main_reads[2] < sleeps[2]
    assert [calls[index] for index in sleeps] == [f"sleep {interval}"] * 3
    assert len(pr_view_calls(calls)) == 3
    assert not any(call.startswith(("approval ", "pr merge ")) for call in calls[:sleeps[0]])
    gate = f"approval 12 {HEAD_13}"
    assert [call for call in calls[sleeps[0]:sleeps[1]] if call.startswith(("approval ", "pr merge "))] == [gate]
    assert [call for call in calls[sleeps[1]:] if call.startswith(("approval ", "pr merge "))] == [
        gate, f"pr merge 12 -R test/example --merge --match-head-commit {HEAD_13}",
    ]


def test_timeout_and_heartbeat_and_flock(tmp_path: Path) -> None:
    require_tools()
    bindir, rt = tmp_path / "bin", tmp_path / "runtime"
    bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_GH_MODE": "hang", "FAKE_GH_SLEEP": "5"}
    first = subprocess.Popen(["bash", str(MERGEQ)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(0.2)
    second = run(["bash", str(MERGEQ)], env, 30)
    first.communicate(timeout=30)
    assert second.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "已有实例，退出" in log and "GH-TIMEOUT" in log
    assert "阶段=sleep" in (rt / "mergeq.heartbeat").read_text()


def test_stall_process_info(tmp_path: Path) -> None:
    require_tools()
    bindir, rt = tmp_path / "bin", tmp_path / "runtime"; bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "1", "MQ_ONCE": "1", "FAKE_GH_MODE": "hang", "FAKE_GH_SLEEP": "20"}
    stuck = subprocess.Popen(["bash", str(MERGEQ)], env=env)
    time.sleep(0.3)
    old = int(time.time()) - 660
    (rt / "mergeq.heartbeat").write_text(f"old pid={stuck.pid} 阶段=检查 PR #9 说明=测试 开始于={old}\n")
    os.utime(rt / "mergeq.heartbeat", (time.time() - 660, time.time() - 660))
    stall_env = {**env, "FAKE_GH_MODE": "empty"}
    result = run(["bash", str(STALL)], stall_env)
    stuck.kill(); stuck.wait(timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "MERGEQ-HEARTBEAT" in result.stdout and "MERGEQ-CHILD" in result.stdout


def test_flock_second_instance(tmp_path: Path) -> None:
    require_tools()
    bindir, rt = tmp_path / "bin", tmp_path / "runtime"; bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_GH_MODE": "hang", "FAKE_GH_SLEEP": "5"}
    first = subprocess.Popen(["bash", str(MERGEQ)], env=env)
    time.sleep(0.2)
    second = run(["bash", str(MERGEQ)], env)
    first.kill(); first.wait(timeout=30)
    assert second.returncode == 0
    assert "已有实例，退出" in (rt / "mergeq.log").read_text()


def test_sensitive_path(tmp_path: Path) -> None:
    require_tools(); app, bindir, rt = tmp_path / "app", tmp_path / "bin", tmp_path / "runtime"; app.mkdir(); bindir.mkdir(); rt.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh"); (app / "merge-approved.sh").write_text("#!/bin/bash\nexit 1\n"); (app / "merge-approved.sh").chmod(0o755); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_PR_LIST": "12", "FAKE_FILES": "sensitive"}
    result = run(["bash", str(app / "mergeq.sh")], env); assert result.returncode == 0
    assert "#12 敏感路径，跳过待人工" in (rt / "mergeq.log").read_text()


def test_non_sensitive_gate_reject(tmp_path: Path) -> None:
    require_tools(); app, bindir, rt = tmp_path / "app", tmp_path / "bin", tmp_path / "runtime"; app.mkdir(); bindir.mkdir(); rt.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh"); (app / "merge-approved.sh").write_text("#!/bin/bash\nexit 1\n"); (app / "merge-approved.sh").chmod(0o755); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_PR_LIST": "12", "FAKE_FILES": "normal"}
    result = run(["bash", str(app / "mergeq.sh")], env); assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "敏感路径" not in log and "#12 合并门禁拒绝（批准），跳过" in log and "GH-FAIL" not in log


def test_sensitive_regex_matches_rule(tmp_path: Path) -> None:
    line = next(line for line in MERGEQ.read_text().splitlines() if line.startswith("BAD="))
    assert "\\\\." not in line


def test_nonzero_main_failure_is_not_fake_wait(tmp_path: Path) -> None:
    require_tools(); bindir, rt = tmp_path / "bin", tmp_path / "runtime"; bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_GH_MODE": "fail"}
    result = run(["bash", str(MERGEQ)], env)
    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text(); heartbeat = (rt / "mergeq.heartbeat").read_text()
    assert "GH-FAIL 取 main rc=7" in log and "等 main CI" not in log
    assert "GH-FAIL" in heartbeat


def test_pr_list_failure_is_logged(tmp_path: Path) -> None:
    result, rt = run_merge_case(tmp_path, "api graphql")
    assert result.returncode == 0
    assert "GH-FAIL 列 PR rc=7" in (rt / "mergeq.log").read_text()


def pr_page(nodes, total, more=False):
    connection = {"nodes": nodes, "totalCount": total,
                  "pageInfo": {"hasNextPage": more, "endCursor": "cursor" if more else None}}
    return json.dumps({"data": {"repository": {"pullRequests": connection}}})


def test_pr_pages_skip_drafts_before_view_and_keep_priority(tmp_path: Path) -> None:
    first = [{"number": n, "isDraft": True} for n in range(100, 150)]
    last = [{"number": n, "isDraft": False} for n in (13, 14, 12)]
    pages = pr_page(first, 53, more=True) + "\n" + pr_page(last, 53)
    result, rt = run_merge_case(
        tmp_path, priority="100\n14\n", FAKE_PR_PAGES=pages, FAKE_GATE_REJECT_PR="12",
        views={"14": {"isDraft": True}},
    )
    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert "api graphql --paginate -f owner=test -f name=example" in calls
    assert 'pullRequests(states: OPEN, baseRefName: "main", first: 50, after: $endCursor)' in calls
    assert "pageInfo { hasNextPage endCursor } nodes { number isDraft }" in calls
    assert [c.split()[2] for c in calls.splitlines()
            if c.startswith("pr view ") and "mergeCommit" not in c] == ["14", "12", "13"]
    assert [c.split()[2] for c in calls.splitlines() if c.startswith("pr merge ")] == ["13"]
    log = (rt / "mergeq.log").read_text()
    assert "#14 跳过：draft" in log and "#12 合并门禁拒绝" in log


@pytest.mark.parametrize("pages", [pr_page([], 0), pr_page([{"number": 12, "isDraft": True}], 1)])
def test_no_ready_pr_is_not_a_list_failure(tmp_path: Path, pages: str) -> None:
    result, rt = run_merge_case(tmp_path, FAKE_PR_PAGES=pages)
    assert result.returncode == 0
    assert "pr view " not in (rt / "gh-calls").read_text()
    assert "本轮无可合" in (rt / "mergeq.log").read_text()


READY = [{"number": 12, "isDraft": False}]


@pytest.mark.parametrize(("pages", "rc"), [
    (pr_page(READY, 2, more=True), 7),
    (pr_page(READY, 2, more=True), 124),
    (pr_page(READY, 1), 7),
    (pr_page(READY, 1, more=True), 0),
    (pr_page(READY, 2), 0),
    (pr_page(READY, 3, more=True) + "\n" + pr_page([{"number": 13, "isDraft": False}], 2), 0),
    (pr_page(READY, 2, more=True) + "\n" + pr_page(READY, 2), 0),
    (pr_page([{"number": 12}], 1), 0),
    (pr_page([{"number": "12", "isDraft": False}], 1), 0),
    (json.dumps({**json.loads(pr_page(READY, 1)), "errors": [{"message": "partial"}]}), 0),
    (pr_page(READY, 1) + "\n{", 0),
    ("", 0),
])
def test_bad_pr_pages_abort_before_view(tmp_path: Path, pages: str, rc: int) -> None:
    result, rt = run_merge_case(tmp_path, FAKE_PR_PAGES=pages, FAKE_LIST_RC=str(rc))
    assert result.returncode == 0
    kind = "GH-TIMEOUT" if rc == 124 else "GH-FAIL"
    assert f"{kind} 列 PR rc={rc}" in (rt / "mergeq.log").read_text()
    assert f"{kind} 列 PR" in (rt / "mergeq.heartbeat").read_text()
    calls = (rt / "gh-calls").read_text()
    assert "pr view " not in calls and "pr merge " not in calls


def test_pr_view_failure_aborts_before_gate(tmp_path: Path) -> None:
    require_tools(); app, bindir, rt = tmp_path / "app", tmp_path / "bin", tmp_path / "runtime"; app.mkdir(); bindir.mkdir(); rt.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh")
    marker = rt / "gate-called"
    (app / "merge-approved.sh").write_text(f"#!/bin/bash\nprintf x > {marker}\nexit 0\n"); (app / "merge-approved.sh").chmod(0o755); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_PR_LIST": "12", "FAKE_FILES": "normal", "FAKE_GH_FAIL_ON": "pr view 12"}
    result = run(["bash", str(app / "mergeq.sh")], env)
    assert result.returncode == 0
    assert "GH-FAIL 检查 PR #12" in (rt / "mergeq.log").read_text() and not marker.exists()


def test_gate_exit_two_aborts_without_rejection(tmp_path: Path) -> None:
    require_tools(); app, bindir, rt = tmp_path / "app", tmp_path / "bin", tmp_path / "runtime"; app.mkdir(); bindir.mkdir(); rt.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh"); (app / "merge-approved.sh").write_text("#!/bin/bash\nexit 2\n"); (app / "merge-approved.sh").chmod(0o755); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_PR_LIST": "12", "FAKE_FILES": "normal"}
    result = run(["bash", str(app / "mergeq.sh")], env)
    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text(); assert "GH-FAIL" in log and "合并门禁拒绝" not in log


def test_merge_failure_continues_to_next_pr(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13")
    log = (rt / "mergeq.log").read_text(); heartbeat = (rt / "mergeq.heartbeat").read_text()
    assert result.returncode == 0
    assert "GH-FAIL 合并 #12 rc=7" in log and "#12 merge 命令失败 rc=7" in log
    assert "本轮因 GH-FAIL 放弃（合并 #12）" not in heartbeat
    assert "MERGED #12" not in log and "MERGED #13 -> abcdef0" in log
    calls = (rt / "gh-calls").read_text().splitlines()
    assert [call.split()[2] for call in calls if call.startswith("pr merge ")] == ["12", "13"]


def test_merge_failure_skips_stacked_pr_with_main_base(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13",
        compare={f"{HEAD_12}...{HEAD_13}": "ancestor"},
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "#13 跳过：依赖 #12 merge 失败" in log and "MERGED #13" not in log
    assert "检查未过 1 个" in log
    calls = (rt / "gh-calls").read_text()
    assert f"/compare/{HEAD_12}...{MAIN_SHA}" in calls and "pr merge 13 " not in calls
    assert "阶段=sleep 说明=本轮结束 merged=0" in (rt / "mergeq.heartbeat").read_text()


@pytest.mark.parametrize(
    ("listed", "cross_repository", "depends"),
    [(True, False, True), (True, True, False), (True, None, False), (False, False, False)],
)
def test_merge_failure_skips_pr_with_failed_head_as_base(
    tmp_path: Path, listed: bool, cross_repository: bool | None, depends: bool,
) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13" if listed else "12",
        views={"12": {"isCrossRepository": cross_repository}, "13": {"baseRefName": "feature-12"}},
    )

    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert 'pullRequests(states: OPEN, baseRefName: "main",' in calls
    assert "pr merge 13 " not in calls and "/compare/" not in calls
    assert ("pr view 13 " in calls) == listed
    reasons = [
        line.split("跳过：", 1)[1] for line in (rt / "mergeq.log").read_text().splitlines()
        if "#13 跳过：" in line
    ]
    expected = "base=feature-12/依赖 #12 merge 失败" if depends else "base=feature-12"
    assert reasons == ([expected] if listed else [])


@pytest.mark.parametrize("stacked_14", [False, True])
def test_merge_failure_skips_downstream_and_merges_independent_priority_pr(
    tmp_path: Path, stacked_14: bool,
) -> None:
    require_tools()
    compare = {f"{HEAD_12}...{HEAD_13}": "ancestor"}
    if stacked_14:
        compare[f"{HEAD_12}...{HEAD_14}"] = "ancestor"
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13\n14",
        priority="12\n14\n13\n" if stacked_14 else "12\n13\n14\n", compare=compare,
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "#13 跳过：依赖 #12 merge 失败" in log and "MERGED #13" not in log
    calls = (rt / "gh-calls").read_text().splitlines()
    merges = [call.split()[2] for call in calls if call.startswith("pr merge ")]
    heartbeat = (rt / "mergeq.heartbeat").read_text()
    if stacked_14:
        assert merges == ["12"] and "#14 跳过：依赖 #12 merge 失败" in log
        assert "阶段=sleep 说明=本轮结束 merged=0" in heartbeat
        assert sum(f"/compare/{HEAD_12}...{MAIN_SHA}" in call for call in calls) == 1
    else:
        assert merges == ["12", "14"] and "MERGED #14 -> abcdef0" in log
        assert "阶段=sleep 说明=本轮结束 merged=1" in heartbeat


def test_merge_failure_continues_to_unstacked_pr_touching_same_file(tmp_path: Path) -> None:
    require_tools()
    files = [{"path": "src/a.py"}]
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13",
        views={"12": {"files": files}, "13": {"files": files}},
        compare={f"{HEAD_12}...{HEAD_13}": "non-ancestor"},
    )

    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert calls.index("pr merge 12 ") < calls.index(f"/compare/{HEAD_12}...{HEAD_13}") < calls.index("pr merge 13 ")
    log = (rt / "mergeq.log").read_text()
    assert "MERGED #13 -> abcdef0" in log and "#13 跳过：" not in log


@pytest.mark.parametrize(
    ("compare_result", "fault"),
    [("fail", "GH-FAIL"), ("timeout", "GH-TIMEOUT"), ("missing-fields", None), ("wrong-base", None)],
)
def test_merge_failure_skips_candidate_when_compare_is_unavailable(
    tmp_path: Path, compare_result: str, fault: str | None,
) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13\n14",
        compare={f"{HEAD_12}...{HEAD_13}": compare_result},
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "#13 跳过：无法确认是否依赖 #12" in log and "MERGED #13" not in log
    if fault:
        assert f"{fault} 依赖比较 #12 -> #13" in log
    assert "MERGED #14 -> abcdef0" in log
    assert "pr merge 13 " not in (rt / "gh-calls").read_text()
    heartbeat = (rt / "mergeq.heartbeat").read_text()
    assert "本轮因 GH-FAIL 放弃" not in heartbeat
    assert "阶段=sleep 说明=本轮结束 merged=1" in heartbeat


@pytest.mark.parametrize("cached", [True, False])
def test_dependency_compare_uses_cache_after_budget_is_exhausted(tmp_path: Path, cached: bool) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13\n14",
        MQ_DEPENDENCY_COMPARE_BUDGET="1", FAKE_GATE_REJECT_PR="13",
        views={"14": {"headRefOid": HEAD_13}} if cached else {},
        gate_heads={"14": HEAD_13} if cached else {},
    )

    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert calls.count("/compare/") == 1 and f"/compare/{HEAD_12}...{HEAD_13}" in calls
    log = (rt / "mergeq.log").read_text()
    assert "#13 合并门禁拒绝（批准），跳过" in log
    assert ("pr merge 14 " in calls) == cached
    assert ("#14 跳过：无法确认是否依赖 #12" in log) == (not cached)
    assert f"阶段=sleep 说明=本轮结束 merged={int(cached)}" in (rt / "mergeq.heartbeat").read_text()


def test_dependency_compare_request_is_cut_off_by_round_budget(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13", MQ_GH_TIMEOUT="3",
        MQ_DEPENDENCY_COMPARE_BUDGET="1", compare={f"{HEAD_12}...{HEAD_13}": "timeout"},
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "GH-TIMEOUT 依赖比较 #12 -> #13 rc=137" in log
    assert "#13 跳过：无法确认是否依赖 #12" in log
    assert "pr merge 13 " not in (rt / "gh-calls").read_text()
    assert "阶段=sleep 说明=本轮结束 merged=0" in (rt / "mergeq.heartbeat").read_text()


@pytest.mark.parametrize("head", [None, HEAD_13[:7], HEAD_13 + "\n"])
def test_merge_failure_skips_candidate_without_full_head_sha(tmp_path: Path, head: str | None) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13\n14", views={"13": {"headRefOid": head}},
    )

    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert calls.count("/compare/") == 1 and f"/compare/{HEAD_12}...{HEAD_14}" in calls
    assert "pr merge 13 " not in calls
    log = (rt / "mergeq.log").read_text()
    assert "#13 跳过：无法确认是否依赖 #12" in log and "MERGED #14 -> abcdef0" in log


@pytest.mark.parametrize(("first_result", "failed_pr"), [("fail", 13), ("ancestor", 12)])
def test_merge_failure_prefers_first_confirmed_dependency(
    tmp_path: Path, first_result: str, failed_pr: int,
) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, FAKE_PR_LIST="12\n13\n14", FAKE_MERGE_FAIL_PRS="12 13",
        compare={f"{HEAD_12}...{HEAD_14}": first_result, f"{HEAD_13}...{HEAD_14}": "ancestor"},
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert f"#14 跳过：依赖 #{failed_pr} merge 失败" in log
    assert "#14 跳过：无法确认是否依赖" not in log
    calls = (rt / "gh-calls").read_text().splitlines()
    assert [call.split()[2] for call in calls if call.startswith("pr merge ")] == ["12", "13"]


@pytest.mark.parametrize(
    ("view", "gate_reject", "reason"),
    [
        ({"isDraft": True}, "", "#12 跳过：draft"),
        ({"statusCheckRollup": [{"name": "ci", "conclusion": "FAILURE"}]}, "", "#12 跳过：CI未全绿"),
        ({"files": [{"path": "deploy/env/.env"}]}, "", "#12 敏感路径，跳过待人工"),
        ({}, "12", "#12 合并门禁拒绝（批准），跳过"),
    ],
)
def test_dependency_check_requires_merge_command_failure(
    tmp_path: Path, view: dict, gate_reject: str, reason: str,
) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, FAKE_PR_LIST="12\n13", FAKE_GATE_REJECT_PR=gate_reject, views={"12": view},
        compare={f"{HEAD_12}...{HEAD_13}": "ancestor"},
    )

    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert "pr merge 12 " not in calls and "/compare/" not in calls
    log = (rt / "mergeq.log").read_text()
    assert reason in log and "MERGED #13 -> abcdef0" in log


@pytest.mark.parametrize("head_changes", [False, True])
def test_dependency_skip_reason_logged_only_when_it_changes(tmp_path: Path, head_changes: bool) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13", priority="12\n12\n13\n",
        MQ_ONCE="0", FAKE_STOP_AFTER_TWO_ROUNDS="1",
        compare={f"{HEAD_12}...{HEAD_13}": "ancestor"},
        views={"2:13": {"headRefOid": HEAD_14}} if head_changes else {},
        gate_heads={"13": HEAD_14} if head_changes else {},
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert log.count("GH-FAIL 合并 #12 rc=7") == log.count("#12 merge 命令失败 rc=7") == 2
    assert log.count("#13 跳过：依赖 #12 merge 失败") == 1
    assert ("MERGED #13" in log) == head_changes
    calls = (rt / "gh-calls").read_text().splitlines()
    assert len(pr_view_calls(calls)) == 2
    assert sum(call.startswith("pr merge 12 ") for call in calls) == 2
    assert sum(f"/compare/{HEAD_12}...{HEAD_13}" in call for call in calls) == (1 if head_changes else 2)


def test_merge_failure_uses_attempted_sha_for_dependency_check(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13\n14", gate_heads={"12": HEAD_14},
        views={"14": {"baseRefName": "feature-12"}},
        compare={f"{HEAD_14}...{HEAD_13}": "ancestor"},
    )

    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert f"pr merge 12 -R test/example --merge --match-head-commit {HEAD_14}" in calls
    assert f"/compare/{HEAD_14}...{HEAD_13}" in calls and f"/compare/{HEAD_12}..." not in calls
    assert "pr merge 13 " not in calls
    log = (rt / "mergeq.log").read_text()
    assert "#13 跳过：依赖 #12 merge 失败" in log
    assert "#14 跳过：base=feature-12\n" in log


def test_merge_failure_allows_candidate_if_failed_sha_is_already_on_main(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13",
        compare={f"{HEAD_12}...{HEAD_13}": "ancestor", f"{HEAD_12}...{MAIN_SHA}": "ancestor"},
    )

    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert calls.index(f"/compare/{HEAD_12}...{MAIN_SHA}") < calls.index("pr merge 13 ")
    assert "MERGED #13 -> abcdef0" in (rt / "mergeq.log").read_text()


def test_merge_failure_skips_candidate_if_head_changes_after_comparison(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, "pr merge 12 ", FAKE_PR_LIST="12\n13", gate_heads={"13": HEAD_14},
    )

    assert result.returncode == 0
    assert "#13 跳过：headRefOid 已变化，需重查依赖" in (rt / "mergeq.log").read_text()
    calls = (rt / "gh-calls").read_text()
    assert f"/compare/{HEAD_12}...{HEAD_13}" in calls and "pr merge 13 " not in calls
    assert "阶段=sleep 说明=本轮结束 merged=0" in (rt / "mergeq.heartbeat").read_text()


def test_merge_timeout_aborts_before_next_pr(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, FAKE_GH_HANG_ON="pr merge 12 ", FAKE_GH_SLEEP="2", FAKE_PR_LIST="12\n13"
    )
    assert result.returncode == 0
    assert "GH-TIMEOUT 合并 #12 rc=124" in (rt / "mergeq.log").read_text()
    assert "本轮因 GH-TIMEOUT 放弃（合并 #12）" in (rt / "mergeq.heartbeat").read_text()
    calls = (rt / "gh-calls").read_text()
    assert "pr view 13 " not in calls and "/compare/" not in calls


def test_merge_view_failure_aborts_with_gh_fail(tmp_path: Path) -> None:
    require_tools(); result, rt = run_merge_case(tmp_path, "mergeCommit")
    log = (rt / "mergeq.log").read_text(); heartbeat = (rt / "mergeq.heartbeat").read_text()
    assert result.returncode == 0 and "MERGED" not in log
    assert "GH-FAIL 合并后查询 #12 rc=7" in log
    assert "#12 合并命令 rc=0 但合并后查询失败 rc=7，需人工核对" in log
    assert "说明=本轮因 GH-FAIL 放弃（合并后查询 #12）" in heartbeat


def test_merge_comment_failure_aborts_with_gh_fail(tmp_path: Path) -> None:
    require_tools(); result, rt = run_merge_case(tmp_path, "pr comment")
    log = (rt / "mergeq.log").read_text(); heartbeat = (rt / "mergeq.heartbeat").read_text()
    assert result.returncode == 0 and "MERGED" not in log
    assert "GH-FAIL 合并后评论 #12 rc=7" in log
    assert "#12 已合入 abcdef0 但合并后评论失败 rc=7" in log
    assert "说明=本轮因 GH-FAIL 放弃（合并后评论 #12）" in heartbeat


def test_merge_success_is_logged_as_merged(tmp_path: Path) -> None:
    require_tools(); result, rt = run_merge_case(tmp_path)
    log = (rt / "mergeq.log").read_text()
    assert result.returncode == 0 and "MERGED #12 -> abcdef0" in log


@pytest.mark.parametrize("has_success", [True, False])
def test_cancelled_check_requires_success_with_same_name(tmp_path: Path, has_success: bool) -> None:
    require_tools()
    checks = [{"name": "ci", "conclusion": "CANCELLED"}]
    checks.append({"name": "ci" if has_success else "other", "conclusion": "SUCCESS"})
    result, rt = run_merge_case(tmp_path, FAKE_STATUS_CHECK_ROLLUP=json.dumps(checks))

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    if has_success:
        assert "MERGED #12 -> abcdef0" in log
    else:
        assert "#12 跳过：CI未全绿" in log and "MERGED" not in log
        assert "pr merge " not in (rt / "gh-calls").read_text()


@pytest.mark.parametrize("case", [
    "superseded", "current_failure", "failed_run", "wrong_head", "wrong_pr",
    "wrong_workflow", "wrong_url", "missing_url", "missing_time", "incomplete_index",
    "other_failure", "same_cancelled_run", "newest_cancelled", "gate_refuses",
])
def test_failed_ci_summary_from_cancelled_run(tmp_path: Path, case: str) -> None:
    require_tools()
    run_url = "https://github.com/test/example/actions/runs"
    old = {
        "__typename": "CheckRun", "workflowName": "ci", "name": "main-pr-ci-complete",
        "status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": f"{run_url}/11/job/101",
        "startedAt": "2026-01-01T01:00:00Z", "completedAt": "2026-01-01T01:01:00Z",
    }
    current = {
        **old, "conclusion": "SUCCESS", "detailsUrl": f"{run_url}/12/job/102",
        "startedAt": "2026-01-01T01:02:00Z", "completedAt": "2026-01-01T01:03:00Z",
    }
    cancelled_run = {
        "id": 11, "event": "pull_request", "status": "completed", "conclusion": "cancelled",
        "path": ".github/workflows/ci.yml", "head_sha": HEAD_12,
        "created_at": old["startedAt"], "run_attempt": 1, "updated_at": old["completedAt"],
        "repository": {"full_name": "test/example"}, "head_repository": {"full_name": "test/example"},
        "pull_requests": [{"number": 12, "head": {"sha": HEAD_12}, "base": {"ref": "main"}}],
    }
    checks = [old, current]
    latest_run = {**cancelled_run, "id": 12, "conclusion": "success",
                  "created_at": current["startedAt"], "updated_at": current["completedAt"]}
    index = {"total_count": 2, "workflow_runs": [latest_run, cancelled_run]}
    if case == "current_failure":
        current["startedAt"] = old["startedAt"]
    elif case == "failed_run":
        cancelled_run["conclusion"] = "failure"
    elif case == "wrong_head":
        cancelled_run["head_sha"] = HEAD_13
    elif case == "wrong_pr":
        cancelled_run["pull_requests"][0]["number"] = 13
    elif case == "wrong_workflow":
        cancelled_run["path"] = ".github/workflows/other.yml"
    elif case == "wrong_url":
        old["detailsUrl"] = "https://github.com/test/other/actions/runs/11/job/101"
    elif case == "missing_url":
        old.pop("detailsUrl")
    elif case == "missing_time":
        old.pop("completedAt")
    elif case == "incomplete_index":
        index["total_count"] += 1
    elif case == "other_failure":
        checks.append({**old, "name": "other"})
    elif case == "same_cancelled_run":
        current["detailsUrl"] = f"{run_url}/11/job/103"
    elif case == "newest_cancelled":
        latest_run["conclusion"] = "cancelled"

    result, rt = run_merge_case(
        tmp_path, FAKE_STATUS_CHECK_ROLLUP=json.dumps(checks), FAKE_PR_CI_HISTORY=json.dumps(index),
        FAKE_GATE_REJECT_PR="12" if case == "gate_refuses" else "",
    )
    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text()
    assert ("pr merge 12 " in calls) == (case == "superseded")
    if case == "gate_refuses":
        assert "合并门禁拒绝" in (rt / "mergeq.log").read_text()


def test_cancelled_unexpanded_matrix_check_is_ignored(tmp_path: Path) -> None:
    require_tools()
    checks = [
        {"name": "ci", "conclusion": "SUCCESS"},
        {"name": "like-backend-shard-${{ matrix.shard }}", "conclusion": "CANCELLED"},
    ]
    result, rt = run_merge_case(tmp_path, FAKE_STATUS_CHECK_ROLLUP=json.dumps(checks))

    assert result.returncode == 0
    assert "MERGED #12 -> abcdef0" in (rt / "mergeq.log").read_text()


@pytest.mark.parametrize("mergeable", ["BLOCKED", "BEHIND", "UNSTABLE", "CONFLICTING"])
def test_non_mergeable_pr_is_logged_and_skipped(tmp_path: Path, mergeable: str) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, FAKE_MERGEABLE=mergeable)

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert f"#12 跳过：mergeable={mergeable}" in log and "MERGED" not in log
    calls = (rt / "gh-calls").read_text().splitlines()
    assert len(pr_view_calls(calls)) == 1
    assert not any(call.startswith("pr merge ") for call in calls)


@pytest.mark.parametrize(
    ("mergeable", "retry", "reasons", "view_count"),
    [
        ("BLOCKED", "BLOCKED", ["BLOCKED"], 2),
        ("BLOCKED", "BEHIND", ["BLOCKED", "BEHIND"], 2),
        ("UNKNOWN", "UNKNOWN", ["UNKNOWN"], 4),
    ],
)
def test_skip_reason_logged_only_when_it_changes(
    tmp_path: Path, mergeable: str, retry: str, reasons: list[str], view_count: int
) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path,
        MQ_ONCE="0",
        FAKE_STOP_AFTER_TWO_ROUNDS="1",
        FAKE_MERGEABLE=mergeable,
        FAKE_PR_VIEW_RETRY=retry,
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert [line.split("跳过：", 1)[1] for line in log.splitlines() if "#12 跳过：" in line] == [
        f"mergeable={reason}" for reason in reasons
    ]
    assert "STOP" in log and "MERGED" not in log
    calls = (rt / "gh-calls").read_text().splitlines()
    assert len(pr_view_calls(calls)) == view_count
    assert not any(call.startswith("pr merge ") for call in calls)


def test_merge_approved_is_executable_and_documents_usage() -> None:
    assert MERGE_APPROVED.is_file() and os.access(MERGE_APPROVED, os.X_OK)
    script = MERGE_APPROVED.read_text(encoding="utf-8")
    assert "校验当前 head 的白名单批准" in script
    assert "用法：merge-approved.sh <PR号>" in script


def test_missing_merge_approved_aborts_without_rejection(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, with_gate=False)

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "GH-FAIL 合并门禁 #12 rc=127" in log and "合并门禁拒绝" not in log
    assert "本轮因 GH-FAIL 放弃（合并门禁 #12）" in (rt / "mergeq.heartbeat").read_text()
    assert "pr merge " not in (rt / "gh-calls").read_text()


def test_unknown_retried_as_mergeable_is_merged(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, FAKE_MERGEABLE="UNKNOWN", FAKE_PR_VIEW_RETRY="MERGEABLE")
    assert result.returncode == 0
    assert "MERGED #12 -> abcdef0" in (rt / "mergeq.log").read_text()
    views = pr_view_calls((rt / "gh-calls").read_text().splitlines())
    assert len(views) == 2
    assert views[0] == views[1]


def test_unknown_after_retry_is_logged_and_skipped(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, FAKE_MERGEABLE="UNKNOWN", FAKE_PR_VIEW_RETRY="UNKNOWN")
    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "#12 跳过：mergeable=UNKNOWN" in log and "MERGED" not in log
    assert "检查未过 1 个" in log
    calls = (rt / "gh-calls").read_text().splitlines()
    assert len(pr_view_calls(calls)) == 2
    assert not any(call.startswith("pr merge ") for call in calls)


def test_initially_mergeable_is_merged_without_retry(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, FAKE_MERGEABLE="MERGEABLE", FAKE_PR_VIEW_RETRY="fail")
    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "MERGED #12 -> abcdef0" in log and "重查" not in log
    assert len(pr_view_calls((rt / "gh-calls").read_text().splitlines())) == 1


def test_unknown_retried_as_conflicting_uses_refreshed_json(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, FAKE_MERGEABLE="UNKNOWN", FAKE_PR_VIEW_RETRY="CONFLICTING")
    assert result.returncode == 0
    calls = (rt / "gh-calls").read_text().splitlines()
    assert len(pr_view_calls(calls)) == 2
    assert not any(call.startswith("pr merge ") for call in calls)
    log = (rt / "mergeq.log").read_text()
    assert "检查未过 1 个" in log and "跳过：mergeable=UNKNOWN" not in log
    assert "#12 跳过：mergeable=CONFLICTING" in log


def test_unknown_non_main_fix_is_skipped_without_retry_when_main_ci_is_red(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, FAKE_MAIN_CI="failure", FAKE_MERGEABLE="UNKNOWN", FAKE_PR_VIEW_RETRY="fail"
    )

    assert result.returncode == 0
    log = (rt / "mergeq.log").read_text()
    assert "只放行修主线单" in log and "重查" not in log and "MERGED" not in log
    calls = (rt / "gh-calls").read_text().splitlines()
    assert len(pr_view_calls(calls)) == 1
    assert not any(call.startswith("pr merge ") for call in calls)


@pytest.mark.parametrize(("retry", "kind", "rc"), [("fail", "GH-FAIL", 7), ("timeout", "GH-TIMEOUT", 124)])
def test_unknown_retry_error_aborts_round(tmp_path: Path, retry: str, kind: str, rc: int) -> None:
    require_tools()
    result, rt = run_merge_case(tmp_path, FAKE_MERGEABLE="UNKNOWN", FAKE_PR_VIEW_RETRY=retry, FAKE_PR_LIST="12\n13")
    assert result.returncode == 0
    assert f"{kind} 重查 PR #12 rc={rc}" in (rt / "mergeq.log").read_text()
    assert f"说明=本轮因 {kind} 放弃（重查 PR #12）" in (rt / "mergeq.heartbeat").read_text()
    calls = (rt / "gh-calls").read_text().splitlines()
    assert len(pr_view_calls(calls)) == 2
    assert not any(call.startswith(("pr merge ", "pr view 13 ")) for call in calls)


def test_run_list_timeout_is_logged(tmp_path: Path) -> None:
    require_tools(); bindir, rt = tmp_path / "bin", tmp_path / "runtime"; bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_GH_HANG_ON": "run list", "FAKE_GH_SLEEP": "5"}
    result = run(["bash", str(MERGEQ)], env)
    assert result.returncode == 0 and "GH-TIMEOUT 取 run" in (rt / "mergeq.log").read_text()


def test_pr_view_timeout_is_logged(tmp_path: Path) -> None:
    require_tools(); bindir, rt = tmp_path / "bin", tmp_path / "runtime"; bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_PR_LIST": "12", "FAKE_FILES": "normal", "FAKE_GH_HANG_ON": "pr view 12", "FAKE_GH_SLEEP": "5"}
    result = run(["bash", str(MERGEQ)], env)
    assert result.returncode == 0 and "GH-TIMEOUT 检查 PR #12" in (rt / "mergeq.log").read_text()


def test_stall_failure_and_inode_warning(tmp_path: Path) -> None:
    require_tools(); bindir, rt = tmp_path / "bin", tmp_path / "runtime"; bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_GH_MODE": "fail"}
    first = run(["bash", str(MERGEQ)], env); assert first.returncode == 0
    result = run(["bash", str(STALL)], {**env, "MQ_INODE_WARN": "-1"})
    assert result.returncode == 0
    assert "MERGEQ-GH-FAIL" in result.stdout and "BOX-INODE-HIGH" in result.stdout


@pytest.mark.parametrize("case", [
    "valid", "old_cancelled", "later_retry", "empty", "push_only", "wrong_path",
    "short_index", "foreign_head", "foreign_repo", "different_pr", "unlinked",
    "different_base", "fork", "closed", "queued", "new_failure", "new_cancelled",
    "invalid_date", "before_green", "skipped_scan", "no_scan_job", "wrong_attempt",
    "empty_jobs", "stale", "conditional", "revoked", "changed_during_check", "skipped_step",
    "unrelated", "step_late", "reversed_clock", "docs", "future_sign", "moved",
    "old_scan", "scan_before_move", "move_unlinked", "old_still_running", "ambiguous_move",
    "ci_partial_steps", "ci_failed_job", "ci_unfinished_job", "ci_missing_core",
    "ci_wrong_head", "ci_wrong_attempt", "scan_partial_steps",
    "base_edit_same_head", "base_edit_round_trip_without_runs",
    "base_edit_back_missing_new_ci", "base_edit_back_missing_new_scan",
    "base_edit_fresh_pair", "base_edit_old_retry", "base_edit_same_second",
    "base_edit_automatic_latest", "base_edit_base_events_changed", "base_edit_base_events_unavailable",
    "base_edit_base_events_bad_timestamp", "base_edit_base_events_duplicate", "moved_without_base_events",
    "missing_sign", "self_sign", "old_head_sign", "no_sign_seat", "seat_mismatch",
    "suffix_sign", "suffix_spaced_sign", "prefix_note_next_line", "prefix_explained_sign",
    "quoted_prefixed_sign", "prefix_quote_marker", "prefix_not_signing", "prefix_failed",
    "suffix_self_sign",
    "no_author_seat", "no_precheck", "missing_3a", "wrong_3a", "fixture_code",
    "integer_fixture_code", "frontend_wrong_3a", "partial_3a", "complete_two_3a",
    "real_code_no_body_reason", "real_code_no_sign_ack", "real_code_negative_ack", "real_code_approved",
    "missing_step_1", "missing_step_2", "missing_step_3", "missing_step_4",
    "missing_step_5", "missing_step_6", "missing_step_7", "draft_diagnostics",
])
def test_merge_approval_requires_current_pr_workflows(tmp_path: Path, case: str) -> None:
    require_tools()
    repo = {"id": 1, "full_name": "test/example"}
    link = {"number": 12, "base": {"repo": repo, "ref": "main"},
            "head": {"sha": HEAD_12, "repo": repo}}

    def stamp(n):
        return f"2026-01-01T00:00:{n:02d}Z"

    def base_change(seq, second, event="base_ref_changed"):
        return {"id": seq, "event": event, "created_at": stamp(second)}

    base_events = [[]]
    away_change = base_change(401, 0)
    back_change = base_change(402, 2)

    def workflow(n, file):
        return {"id": n, "event": "pull_request", "path": ".github/workflows/" + file,
                "head_sha": HEAD_12, "run_attempt": 1, "created_at": stamp(1),
                "run_started_at": stamp(1), "updated_at": stamp(6), "status": "completed",
                "conclusion": "success", "repository": repo, "head_repository": repo,
                "pull_requests": [link]}

    author = {"login": "fictional-author"}
    comment = {"author": author, "createdAt": stamp(9), "body": f"ai.0｜可合入 @{HEAD_12[:8]}｜ai.0"}
    body = (
        "作者席位：ai.4\n服务主线目标：每天能用的 8080\n\n## PRECHECK\n"
        "1. 夹具已检查\n2. 无 PG 改动\n3. 实跑正反例\n"
        "3a. 会让它失败的错误实现：只看文本而忽略审批者席位。\n"
        "4. 无 API 改动\n5. 静态门禁通过\n6. 无前端改动\n7. 普通快进推送\n"
    )
    allowed_code = f"{999_991:06d}.SH"
    synthetic_out_of_range = 999_996
    unapproved_code = f"{synthetic_out_of_range:06d}.SZ"
    diff_line = f'symbol = "{allowed_code}"'
    if case in {"fixture_code", "real_code_no_body_reason", "real_code_no_sign_ack",
                "real_code_negative_ack", "real_code_approved", "draft_diagnostics"}:
        diff_line = f'symbol = "{unapproved_code}"'
    if case.startswith("real_code"):
        diff_line += f"  # real-code-allow: {unapproved_code} 理由=合成审计标识"
        if case != "real_code_no_body_reason":
            body = "真实代码理由：合成审计标识\n" + body
    if case == "real_code_negative_ack":
        comment["body"] += "｜未认可真实代码"
    if case == "real_code_approved":
        comment["body"] += "｜真实代码理由已核"
    if case in {"wrong_3a", "missing_3a", "draft_diagnostics"}:
        diff_line = "def test_reject_invalid_fixture(): " + diff_line
        body = "\n".join(line for line in body.splitlines() if not line.startswith("3a."))
        if case == "wrong_3a":
            body += "\n3a. 无新增负例：误报"
    if case.startswith("missing_step_"):
        step = case.rsplit("_", 1)[1]
        body = "\n".join(line for line in body.splitlines() if not line.startswith(step + "."))
    if case == "no_precheck":
        body = body.partition("## PRECHECK")[0]
    if case == "no_author_seat":
        body = body.removeprefix("作者席位：ai.4\n")
    if case == "self_sign":
        comment["body"] = f"ai.4｜可合入@{HEAD_12[:8]}｜ai.4"
    if case == "old_head_sign":
        comment["body"] = f"ai.0｜可合入@{HEAD_13[:8]}｜ai.0"
    if case == "no_sign_seat":
        comment["body"] = f"ai.0｜可合入@{HEAD_12[:8]}"
    if case == "seat_mismatch":
        comment["body"] = f"ai.1｜可合入@{HEAD_12[:8]}｜ai.0"
    if case in {"suffix_sign", "suffix_spaced_sign", "suffix_self_sign", "prefix_note_next_line",
                "prefix_explained_sign", "quoted_prefixed_sign", "prefix_quote_marker",
                "prefix_not_signing", "prefix_failed"}:
        comment["body"] = {
            "suffix_sign": f"可合入@{HEAD_12}｜ai.0",
            "suffix_spaced_sign": f"可合入 @{HEAD_12}｜ai.0\n影响范围为离线测试。",
            "suffix_self_sign": f"可合入@{HEAD_12}｜ai.4",
            "prefix_note_next_line": f"ai.0 ｜\t可合入@{HEAD_12}｜ai.0\n影响范围为离线测试。",
            "prefix_explained_sign": f"ai.0｜评审通过，可合入@{HEAD_12}｜ai.0",
            "quoted_prefixed_sign": f"ai.0｜复述旧回执「可合入@{HEAD_12}｜ai.0」",
            "prefix_quote_marker": f"ai.0｜上轮引用 > 可合入@{HEAD_12}｜ai.0",
            "prefix_not_signing": f"ai.0｜暂不签 可合入@{HEAD_12}｜ai.0",
            "prefix_failed": f"ai.0｜未通过，禁止发 可合入@{HEAD_12}｜ai.0",
        }[case]
    diff_path = "tests/example.py"
    lines = [diff_line]
    if case == "integer_fixture_code":
        diff_path = "tests/example.json"
        lines = [f'{{"security_code": {999_996}}}']
    if case == "frontend_wrong_3a":
        diff_path = "src/frontend/src/example.test.ts"
        lines = ["test('renders validation', () => { expect(parse).toThrow(); })"]
        body = body.replace(
            "会让它失败的错误实现：只看文本而忽略审批者席位。",
            "无新增负例：仅改展示。",
        )
    if case in {"partial_3a", "complete_two_3a"}:
        lines = [
            "def test_empty_input():",
            "    with pytest.raises(ValueError): parse([])",
            "def test_duplicate_input(self):",
            "    self.assertRaisesRegex(ValueError, 'duplicate', parse)",
        ]
        if case == "complete_two_3a":
            body = body.replace("\n4.", "\n   会让它失败的错误实现：重复键被解析器放行。\n4.")
    pr = {"number": 12, "headRefOid": HEAD_12, "baseRefOid": MAIN_SHA,
          "baseRefName": "main", "state": "OPEN", "body": body, "changedFiles": 1,
          "isDraft": case == "draft_diagnostics", "isCrossRepository": False,
          "comments": [] if case in {"missing_sign", "draft_diagnostics"} else [comment],
          "additions": len(lines), "deletions": 0, "labels": []}
    files = [[{"filename": diff_path, "status": "added", "additions": len(lines), "deletions": 0,
               "patch": f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(f"+{line}" for line in lines)}]]
    ci = workflow(101, "ci.yml")
    scan = workflow(102, "secret-scan.yml")
    runs = [ci, scan, {**scan, "id": 103, "event": "push", "conclusion": "failure"}]
    if case == "empty":
        runs.clear()
    if case == "push_only":
        scan["event"] = "push"
    if case == "wrong_path":
        ci["path"] = ".github/workflows/fake.yml"
    if case == "foreign_head":
        scan["head_sha"] = HEAD_13
    if case == "foreign_repo":
        ci["head_repository"] = {"id": 2, "full_name": "test/other"}
    if case == "different_pr":
        link["number"] = 13
    if case == "unlinked":
        ci["pull_requests"] = []
    if case in {"different_base", "base_edit_same_head"}:
        pr["baseRefName"] = "other"
    if case == "fork":
        pr["isCrossRepository"] = True
    if case == "closed":
        pr["state"] = "MERGED"
    if case == "invalid_date":
        scan["updated_at"] = None
    if case == "stale":
        ci["conclusion"] = "stale"
    if case == "before_green":
        comment["createdAt"] = stamp(5)
    if case == "conditional":
        comment["body"] += " 待核"
    if case == "revoked":
        pr["comments"].append({"author": author, "createdAt": stamp(10), "body": "撤销"})
    if case in {"old_cancelled", "later_retry", "queued", "new_failure", "new_cancelled"}:
        other = {**ci, "id": 104, "created_at": stamp(2), "run_started_at": stamp(2),
                 "updated_at": stamp(4), "conclusion": "cancelled"}
        runs.append(other)
        if case == "old_cancelled":
            ci.update(created_at=stamp(3), run_started_at=stamp(3))
        if case == "later_retry":
            ci.update(run_attempt=2, run_started_at=stamp(3))
        if case == "queued":
            other.update(status="queued", conclusion=None)
        if case == "new_failure":
            other["conclusion"] = "failure"

    if case in {"base_edit_back_missing_new_ci", "base_edit_back_missing_new_scan",
                "base_edit_fresh_pair", "base_edit_old_retry", "base_edit_same_second"}:
        # The latest retarget is on the second page and Actions saw no intermediate base.
        base_events = [[away_change], [back_change]]
        if case in {"base_edit_back_missing_new_scan", "base_edit_fresh_pair",
                    "base_edit_old_retry", "base_edit_same_second"}:
            ci.update(created_at=stamp(3), run_started_at=stamp(3))
        if case in {"base_edit_back_missing_new_ci", "base_edit_fresh_pair"}:
            scan.update(created_at=stamp(3), run_started_at=stamp(3))
        if case == "base_edit_old_retry":
            scan.update(run_attempt=2, run_started_at=stamp(3))
        if case == "base_edit_same_second":
            scan.update(created_at=stamp(2), run_started_at=stamp(3))
    if case == "base_edit_automatic_latest":
        base_events = [[away_change, base_change(402, 2, "automatic_base_change_succeeded")]]
    if case == "base_edit_base_events_changed":
        base_events = [[away_change]]
    if case == "base_edit_base_events_bad_timestamp":
        base_events = [[dict(back_change, created_at=None)]]
    if case == "base_edit_base_events_duplicate":
        base_events = [[away_change], [away_change]]

    def jobs(r, label):
        return {"total_count": 1, "jobs": [{
            "id": r["id"] + 200, "name": label, "run_id": r["id"], "head_sha": HEAD_12,
            "run_attempt": r["run_attempt"], "status": "completed",
            "conclusion": "success", "started_at": stamp(4), "completed_at": stamp(5),
            "steps": [],
        }]}

    range_jobs = jobs(scan, "gitleaks + secret_scan (S1–S9)")
    steps = ("确定扫描范围", "gitleaks（.gitleaks.toml）", "secret_scan.py（同一套 S1–S9，含告警级规则）")
    range_jobs["jobs"][0]["steps"] = [
        {"name": name, "status": "completed", "conclusion": "success",
         "started_at": stamp(4), "completed_at": stamp(5)} for name in steps
    ]
    if case == "skipped_step":
        range_jobs["jobs"][0]["steps"][1]["conclusion"] = "skipped"
    if case == "scan_partial_steps":
        range_jobs["jobs"][0]["steps"][1]["completed_at"] = None
    if case == "skipped_scan":
        range_jobs["jobs"][0]["conclusion"] = "skipped"
    if case == "no_scan_job":
        range_jobs["jobs"][0]["name"] = "secret-scan rules self-test"
    if case == "wrong_attempt":
        range_jobs["jobs"][0]["run_attempt"] = 2
    if case == "empty_jobs":
        range_jobs = {"total_count": 0, "jobs": []}

    required = ("classify docs-only PR", "backend (ruff, mypy, pytest+coverage)",
                "frontend (eslint, tsc, vitest, pnpm audit)",
                "contract (doc check, code namespaces, schemathesis)",
                "migrations (alembic up/down/up)")
    checks = [dict(jobs(ci, name)["jobs"][0], id=i + 1) for i, name in enumerate(required)]
    if case == "ci_partial_steps":
        checks[1]["steps"] = [
            {"name": "test", "status": "in_progress", "conclusion": None,
             "started_at": stamp(4), "completed_at": None},
            {"name": "cleanup", "status": "pending", "conclusion": None,
             "started_at": None, "completed_at": None},
        ]
    if case == "ci_failed_job":
        checks[1]["conclusion"] = "failure"
    if case == "ci_unfinished_job":
        checks[1].update(status="in_progress", conclusion=None)
    if case == "ci_missing_core":
        checks.pop()
    if case == "ci_wrong_head":
        checks[1]["head_sha"] = HEAD_13
    if case == "ci_wrong_attempt":
        checks[1]["run_attempt"] = 2
    if case == "unrelated":
        checks.append(dict(checks[0], name="unrelated", id=91))
        for job in checks[:-1]:
            job["conclusion"] = "skipped"
    if case == "docs":
        # CI 为免跑项报告同名 success，未执行的镜像项无步骤，时间可倒错。
        checks += [dict(j, id=j["id"]+10, conclusion="skipped", started_at=stamp(6))
                   for j in checks[1:]]
    if case == "step_late":
        range_jobs["jobs"][0]["steps"][0]["completed_at"] = stamp(10)
    if case == "reversed_clock":
        checks[0]["started_at"] = stamp(6)
    if case == "future_sign":
        comment["createdAt"] = "2099-01-01T00:00:00Z"
    if case in {"moved", "old_scan", "scan_before_move", "move_unlinked", "old_still_running",
                "ambiguous_move", "moved_without_base_events"}:
        if case != "moved_without_base_events":
            base_events = [[base_change(401, 1)]]
        old_link = dict(link, base={"repo": repo, "ref": "old-base"})
        other = dict(ci, id=105, pull_requests=[old_link], created_at=stamp(0),
                     run_started_at=stamp(0), updated_at=stamp(2))
        runs.append(other)
        for r in (ci, scan):
            r.update(created_at=stamp(2), run_started_at=stamp(3))
        if case == "old_scan":
            scan["pull_requests"] = [old_link]
        if case == "scan_before_move":
            scan["created_at"] = stamp(1)
        if case == "ambiguous_move":
            other.update(created_at=stamp(2), run_started_at=stamp(2))
        if case == "move_unlinked":
            other["pull_requests"] = []
        if case == "old_still_running":
            other.update(status="in_progress", conclusion=None)
    ci_jobs = {"total_count": len(checks), "jobs": checks}
    index = {"workflow_runs": runs, "total_count": len(runs) + (case == "short_index")}
    fixtures = {"pr": pr, "files": files, "index": index, "101": ci_jobs, "102": range_jobs, "base_events": base_events,
                "base_events-next": [[away_change, base_change(402, 0)]]}
    for name, data in fixtures.items():
        (tmp_path / name).write_text(json.dumps(data))
    gh = tmp_path / "gh"
    gh.write_text('''#!/bin/bash
cd "$FIXTURE" || exit 1
case "$*" in
  "pr view 12 -R test/example --json "*) cat pr ;;
  "api --paginate --slurp repos/test/example/pulls/12/files?per_page=100") cat files ;;
  "api --paginate --slurp repos/test/example/issues/12/events?per_page=100")
      if test -f checked-base_events && test "$CASE" = base_edit_base_events_changed; then
          cat base_events-next
      else
          touch checked-base_events
          cat base_events
          if test "$CASE" = base_edit_base_events_unavailable; then exit 1; fi
      fi ;;
  "api repos/test/example/actions/runs?head_sha=$HEAD&per_page=100")
      if test -f checked && test "$CASE" = changed_during_check; then exit 1; fi
      touch checked; cat index ;;
  "api repos/test/example/actions/runs/101/jobs?per_page=100") cat 101 ;;
  "api repos/test/example/actions/runs/102/jobs?per_page=100") cat 102 ;;
  *) exit 1 ;;
esac
''')
    gh.chmod(0o755)
    env = {**os.environ, "R": "test/example", "MERGEQ_APPROVERS": author["login"],
           "HEAD": HEAD_12, "CASE": case, "FIXTURE": str(tmp_path),
           "PATH": str(tmp_path) + ":" + os.environ["PATH"]}
    command = ["bash", str(MERGE_APPROVED), "12"]
    if case == "base_edit_round_trip_without_runs":
        before = run(command, env)
        assert before.returncode == 0 and before.stdout.strip() == HEAD_12, before.stderr
        (tmp_path / "pr").write_text(json.dumps({**pr, "baseRefName": "other"}))
        (tmp_path / "base_events").write_text(json.dumps([[away_change]]))
        away = run(command, env)
        assert away.returncode != 0 and not away.stdout
        (tmp_path / "pr").write_text(json.dumps(pr))
        (tmp_path / "base_events").write_text(json.dumps([[away_change, back_change]]))
    if case == "draft_diagnostics":
        result = run([*command[:-1], "--diagnose", command[-1]], env)
        assert result.returncode == 1 and not result.stdout
        assert all(text in result.stderr for text in ("PRECHECK 3a", "测试代码", "缺少绑定当前头的异席"))
        return
    result = run(command, env)
    if case in {"real_code_approved", "valid", "old_cancelled", "later_retry", "docs", "moved", "ci_partial_steps",
                "base_edit_fresh_pair", "suffix_sign", "suffix_spaced_sign", "prefix_note_next_line",
                "complete_two_3a"}:
        assert result.returncode == 0 and result.stdout.strip() == HEAD_12, result.stderr
    else:
        assert result.returncode != 0 and not result.stdout, result
        if case == "base_edit_base_events_changed":
            assert "换基事件变化" in result.stderr
        if case in {"missing_sign", "self_sign", "old_head_sign", "no_sign_seat", "seat_mismatch",
                    "suffix_self_sign", "prefix_explained_sign", "quoted_prefixed_sign", "prefix_quote_marker",
                    "prefix_not_signing", "prefix_failed"}:
            assert result.returncode == 1 and "须明确异席" in result.stderr
        if case in {"frontend_wrong_3a", "partial_3a"}:
            assert result.returncode == 1 and "PRECHECK 3a" in result.stderr
        if case == "integer_fixture_code":
            assert result.returncode == 1 and "测试证券代码超出虚构范围" in result.stderr
        if case in {"real_code_no_sign_ack", "real_code_negative_ack"}:
            assert result.returncode == 1 and "未确认真实代码理由" in result.stderr
        if case == "real_code_no_body_reason":
            assert result.returncode == 1 and "缺 PR 真实代码理由" in result.stderr
        if case.startswith("missing_step_"):
            assert result.returncode == 1 and "PRECHECK " + case[-1] in result.stderr
