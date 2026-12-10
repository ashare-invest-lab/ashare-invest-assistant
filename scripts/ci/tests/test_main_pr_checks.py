"""Exercise the exact final checks without rerunning the jobs they summarize."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import commit_all, git, write

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github/workflows"


def jobs(file):
    return yaml.safe_load((WORKFLOWS / file).read_text(encoding="utf-8"))["jobs"]


CI = jobs("ci.yml")
SCAN = jobs("secret-scan.yml")


@pytest.mark.parametrize("workflow,gate,suffix", [
    (CI, "main-pr-ci", "ci-complete"),
    (SCAN, "main-pr-scan", "scan-range"),
])
def test_gate_identity_and_all_direct_dependencies(workflow, gate, suffix):
    job = workflow[gate]
    assert set(job["needs"]) == set(workflow) - {gate}
    assert job["if"] == "${{ always() && github.event_name == 'pull_request' && github.base_ref == 'main' }}"
    # Other PR bases and non-PR events must have distinct check names even when GitHub skips a job.
    expected = (
        "${{ format('{0}-pr-" + suffix + "', github.event_name == 'pull_request' && "
        "github.base_ref || format('event-{0}', github.event_name)) }}"
    )
    assert job["name"] == expected
    assert [key for key, value in workflow.items() if value.get("name") == expected] == [gate]


def run_gate(job, env):
    step, = job["steps"]
    shell = sys.executable if step["shell"] == "python" else "bash"
    return subprocess.run([shell, "-c", step["run"]], env={**os.environ, **env},
                          capture_output=True, text=True, check=False).returncode


@pytest.mark.parametrize("docs", [True, False])
def test_complete_route_and_inherited_failure(docs):
    gate = CI["main-pr-ci"]
    results = {}
    for name in gate["needs"]:
        condition = CI[name].get("if", "")
        if not condition:
            selected = True
        elif "needs.changes.outputs.docs_only == 'true'" in condition:
            selected = docs
        else:
            assert "needs.changes.outputs.docs_only != 'true'" in condition
            selected = not docs
        results[name] = {"result": "success" if selected else "skipped"}
    results["changes"]["outputs"] = {"docs_only": "true" if docs else "false"}

    def check(base="main"):
        return run_gate(gate, {"TARGET_REF": base, "NEEDS": json.dumps(results)})

    assert check() == 0
    assert check("Main") != 0
    required_job = "backend-docs" if docs else "backend-shard"
    for bad in ("skipped", "cancelled", "failure"):
        results[required_job]["result"] = bad
        assert check() != 0
    results[required_job]["result"] = "success"
    results["changes"]["outputs"].clear()
    assert check() != 0


@pytest.mark.parametrize("scan,tests,base,passes", [
    ("success", "success", "main", True),
    ("success", "success", "Main", False),
    ("failure", "success", "main", False),
    ("skipped", "success", "main", False),
    ("success", "cancelled", "main", False),
])
def test_requires_both_scan_jobs(scan, tests, base, passes):
    rc = run_gate(SCAN["main-pr-scan"], {"TARGET_REF": base, "SCAN": scan, "SELFTEST": tests})
    assert (rc == 0) is passes


def pull_request_actions(filename):
    workflow = yaml.load((WORKFLOWS / filename).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    return workflow["on"]["pull_request"]["types"]


@pytest.mark.parametrize("changes", [
    {"base": {"ref": {"from": "stack/base"}}},
    {"body": {"from": "old description"}},
], ids=["retarget", "body-edit"])
def test_pr_metadata_edit_does_not_trigger_either_workflow(changes):
    event = {"action": "edited", "changes": changes}
    for filename in ("ci.yml", "secret-scan.yml"):
        assert event["action"] not in pull_request_actions(filename)


def test_stacked_and_reopened_pr_scan_current_base(tmp_repo, tmp_path):
    trigger = pull_request_actions("secret-scan.yml")
    for job in ("scan", "selftest"):
        assert "if" not in SCAN[job]

    main = commit_all(tmp_repo, "main")
    write(tmp_repo, "parent.txt", "parent change")
    parent = commit_all(tmp_repo, "stack base")
    write(tmp_repo, "child.txt", "child change")
    head = commit_all(tmp_repo, "unchanged PR head")
    step = next(step for step in SCAN["scan"]["steps"] if step.get("id") == "range")
    assert step["env"]["PR_BASE"] == "${{ github.event.pull_request.base.sha }}"
    assert step["env"]["PR_HEAD"] == "${{ github.event.pull_request.head.sha }}"
    for index, (action, ref, base, commits) in enumerate([
        ("opened", "stack/base", parent, [head]),
        ("reopened", "main", main, [head, parent]),
        ("synchronize", "main", main, [head, parent]),
    ]):
        event = {"action": action, "pull_request": {"base": {"ref": ref, "sha": base},
                                                    "head": {"sha": head}}}
        assert event["action"] in trigger
        pr = event["pull_request"]
        output = tmp_path / f"range-{index}"
        env = {**os.environ, "EVENT": "pull_request", "PR_BASE": pr["base"]["sha"], "PR_HEAD": pr["head"]["sha"],
               "GITHUB_OUTPUT": str(output)}
        subprocess.run(["bash", "-c", step["run"]], cwd=tmp_repo, env=env, check=True)
        assert output.read_text().splitlines() == ["mode=range", f"range={base}..{head}"]
        assert git(tmp_repo, "rev-list", f"{base}..{head}").splitlines() == commits
        for scan in ("success", "failure"):
            rc = run_gate(SCAN["main-pr-scan"], {"TARGET_REF": ref, "SCAN": scan, "SELFTEST": "success"})
            assert (rc == 0) is (ref == "main" and scan == "success")
