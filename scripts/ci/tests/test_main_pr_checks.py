"""Exercise the exact final checks without rerunning the jobs they summarize."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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
