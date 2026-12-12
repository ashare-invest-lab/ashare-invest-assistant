from pathlib import Path

import yaml

ROOT = Path(__file__).parents[3]


def load(path):
    return yaml.safe_load((ROOT / path).read_text())


def test_secret_scan_concurrency_literals():
    secret = load(".github/workflows/secret-scan.yml")
    assert secret["concurrency"]["group"] == (
        "secret-scan-${{ github.event_name }}-"
        "${{ github.event_name == 'merge_group' && github.run_id || github.event_name == 'pull_request' && github.ref || github.run_id }}"
    )
    assert secret["concurrency"]["cancel-in-progress"] == (
        "${{ github.event_name == 'pull_request' }}"
    )


def test_ci_concurrency_does_not_cancel_merge_group_runs():
    concurrency = load(".github/workflows/ci.yml").get("concurrency")
    if not isinstance(concurrency, dict):
        return

    cancel_in_progress = concurrency.get("cancel-in-progress", False)
    assert cancel_in_progress is False or (
        isinstance(cancel_in_progress, str) and "pull_request" in cancel_in_progress
    )
