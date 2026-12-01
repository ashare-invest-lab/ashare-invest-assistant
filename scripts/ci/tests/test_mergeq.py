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


def require_tools() -> None:
    missing = [name for name in ("flock", "timeout", "jq") if shutil.which(name) is None]
    if missing:
        pytest.fail("CI 必需工具缺失: " + ", ".join(missing))


def make_gh(path: Path, mode: str = "empty") -> None:
    path.write_text(f'''#!/bin/bash
mode="${{FAKE_GH_MODE:-{mode}}}"
fail_on="${{FAKE_GH_FAIL_ON:-}}"
hang_on="${{FAKE_GH_HANG_ON:-}}"
printf '%s\\n' "$*" >>"$MQ_RT/gh-calls"
if {{ [ "$mode" = fail ] || [ -n "$fail_on" ]; }} && {{ [ -z "$fail_on" ] || [[ "$*" == *"$fail_on"* ]]; }}; then echo boom >&2; exit 7; fi
if [ "$mode" = hang ] || {{ [ -n "$hang_on" ] && [[ "$*" == *"$hang_on"* ]]; }}; then sleep "${{FAKE_GH_SLEEP:-5}}"; exit 0; fi
case "$*" in
  *"api repos/"*) printf 'abcdef0123456789abcdef0123456789abcdef01\\n' ;;
  "run list "*) printf 'abcdef0123456789abcdef0123456789abcdef01 completed %s\\n' "${{FAKE_MAIN_CI:-success}}" ;;
  "pr list "*)
    if [ "${{FAKE_STOP_AFTER_TWO_ROUNDS:-0}}" = 1 ] && [ "$(grep -c '^pr list ' "$MQ_RT/gh-calls")" -eq 3 ]; then
      touch "$MQ_RT/mergeq.STOP"
    else
      printf '%s\\n' "${{FAKE_PR_LIST:-[]}}"
    fi
    ;;
  "pr view 12 "*"mergeCommit"*|"pr view 13 "*"mergeCommit"*) printf 'abcdef0123456789abcdef0123456789abcdef01\\n' ;;
  "pr view 12 "*|"pr view 13 "*)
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
    printf '{{"baseRefName":"main","isDraft":false,"mergeable":"%s","statusCheckRollup":%s,"files":[{{"path":"%s"}}],"headRefName":"x"}}\\n' \\
      "$mergeable" "${{FAKE_STATUS_CHECK_ROLLUP:-$statusCheckRollup}}" "$file"
    ;;
  *) printf '{{}}\\n' ;;
esac
''', encoding="utf-8")
    path.chmod(0o755)


def run(cmd, env, timeout=30):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def run_merge_case(tmp_path: Path, fail_on: str = "", *, with_gate: bool = True, **overrides):
    app, bindir, rt = tmp_path / "app", tmp_path / "bin", tmp_path / "runtime"
    app.mkdir(); bindir.mkdir(); rt.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh")
    if with_gate:
        (app / "merge-approved.sh").write_text("#!/bin/bash\nexit 0\n")
        (app / "merge-approved.sh").chmod(0o755)
    make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_PR_LIST": "12", "FAKE_FILES": "normal"}
    if fail_on:
        env["FAKE_GH_FAIL_ON"] = fail_on
    env["MQ_UNKNOWN_RETRY_SLEEP"] = "0"
    env.update(overrides)
    return run(["bash", str(app / "mergeq.sh")], env), rt


def pr_view_calls(calls: list[str]) -> list[str]:
    return [call for call in calls if call.startswith("pr view 12 ") and "mergeCommit" not in call]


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
    require_tools(); bindir, rt = tmp_path / "bin", tmp_path / "runtime"; bindir.mkdir(); rt.mkdir(); make_gh(bindir / "gh")
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GH_REPO": "test/example", "MQ_RT": str(rt), "MQ_GH_TIMEOUT": "1", "MQ_SLEEP": "0", "MQ_ONCE": "1", "FAKE_GH_FAIL_ON": "pr list"}
    result = run(["bash", str(MERGEQ)], env)
    assert result.returncode == 0
    assert "GH-FAIL 列 PR rc=7" in (rt / "mergeq.log").read_text()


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


def test_merge_failure_does_not_carry_unapproved_next_pr(tmp_path: Path) -> None:
    # 第 6 项：#12 merge 非超时失败后继续下一张；下一张双签不全（门禁拒绝）不得被带合。
    require_tools()
    app, bindir, rt = tmp_path / "app", tmp_path / "bin", tmp_path / "runtime"
    app.mkdir(); bindir.mkdir(); rt.mkdir()
    shutil.copy2(MERGEQ, app / "mergeq.sh")
    (app / "merge-approved.sh").write_text(
        "#!/bin/bash\n"
        "if [ \"$1\" = 12 ]; then "
        "printf 'abcdef0123456789abcdef0123456789abcdef01\\n'; exit 0; fi\n"
        "printf '未批准：缺少晚于当前 head、绑定当前哈希的无条件白名单批准\\n' >&2\n"
        "exit 1\n"
    )
    (app / "merge-approved.sh").chmod(0o755)
    make_gh(bindir / "gh")
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "GH_REPO": "test/example",
        "MQ_RT": str(rt),
        "MQ_GH_TIMEOUT": "1",
        "MQ_SLEEP": "0",
        "MQ_ONCE": "1",
        "FAKE_PR_LIST": "12\n13",
        "FAKE_FILES": "normal",
        "FAKE_GH_FAIL_ON": "pr merge 12 ",
        "MQ_UNKNOWN_RETRY_SLEEP": "0",
    }
    result = run(["bash", str(app / "mergeq.sh")], env)
    log = (rt / "mergeq.log").read_text()
    calls = (rt / "gh-calls").read_text().splitlines()
    assert result.returncode == 0
    assert "GH-FAIL 合并 #12 rc=7" in log and "#12 merge 命令失败 rc=7" in log
    assert "本轮因 GH-FAIL 放弃（合并 #12）" not in (rt / "mergeq.heartbeat").read_text()
    assert "#13 合并门禁拒绝（批准），跳过" in log
    assert "MERGED #13" not in log and "MERGED #12" not in log
    assert [call.split()[2] for call in calls if call.startswith("pr merge ")] == ["12"]


def test_merge_timeout_aborts_before_next_pr(tmp_path: Path) -> None:
    require_tools()
    result, rt = run_merge_case(
        tmp_path, FAKE_GH_HANG_ON="pr merge 12 ", FAKE_GH_SLEEP="2", FAKE_PR_LIST="12\n13"
    )
    assert result.returncode == 0
    assert "GH-TIMEOUT 合并 #12 rc=124" in (rt / "mergeq.log").read_text()
    assert "本轮因 GH-TIMEOUT 放弃（合并 #12）" in (rt / "mergeq.heartbeat").read_text()
    assert "pr view 13 " not in (rt / "gh-calls").read_text()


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
