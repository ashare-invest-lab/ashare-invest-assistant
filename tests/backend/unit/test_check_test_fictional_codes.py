"""Offline proof of fixture diff attribution and discipline receipts."""

from __future__ import annotations

import pytest

from scripts.ci.check_test_fictional_codes import Scan, precheck, scan_github, scan_patch, test_path as is_test_path


def patch(lines, *, first=20):
    hunk = f"@@ -0,0 +{first},{len(lines)} @@\n"
    return hunk + "\n".join("+" + line for line in lines)


def disallowed(venue="SH"):
    return f"{999_996:06d}.{venue}"


@pytest.mark.parametrize("value", [
    f'{999_996:06d}.SH', f'{999_996:06d}.SZ', f'{999_996:06d}.BJ', f'sz{999_996:06d}',
])
def test_reject_market_form_in_added_fixture(value):
    report = Scan()
    scan_patch("tests/sample.json", patch([f'{{"ticker": "{value}"}}']), report)
    assert len(report.violations) == 1
    assert report.violations[0].startswith("tests/sample.json:20 ")
    assert report.real_code


def test_detect_contextual_strings_in_lists_but_ignore_dates_modes_ports_and_colors():
    report = Scan()
    scan_patch("src/backend/tests/sample.py", patch([
        "codes = [",
        f'  "{999_996:06d}",',
        "]",
        'port = "123456"',
        'mode = "100644"',
        'color = "#123456"',
        'stamp = "261211"',
        "counter = 345678",
    ]), report)
    assert len(report.violations) == 1 and ":21 " in report.violations[0]


def test_fictional_and_legacy_unmodified_context_are_allowed():
    report = Scan()
    legacy = disallowed()
    scan_patch("tests/sample.py", f"@@ -1,1 +1,2 @@\n old = '{legacy}'\n+symbol = '999991.SH'", report)
    assert report.violations == [] and not report.real_code


@pytest.mark.parametrize(("hint", "count"), [
    ("", 1),
    ("# real-code-allow: {ticker} 理由=", 2),
    ("# real-code-allow: 999991.SH 理由=another token", 1),
    ("# real-code-allow: {ticker} 理由=public reference", 0),
    ("// real-code-allow: {ticker} 理由=public reference", 0),
])
def test_exception_requires_matching_security_and_nonempty_reason(hint, count):
    report = Scan()
    ticker = disallowed()
    scan_patch("src/frontend/sample.test.ts", patch([f'ticker = "{ticker}" ' + hint.format(ticker=ticker)]), report)
    assert len(report.violations) == count and report.real_code


def test_github_patch_rejects_missing_pages_truncated_hunks_and_unreadable_test_content():
    row = {"filename": "tests/example.txt", "status": "added", "additions": 2, "deletions": 0}
    with pytest.raises(ValueError, match="清单"):
        scan_github([[row]], 2)
    with pytest.raises(ValueError, match="文本差异"):
        scan_github([[row]], 1)
    with pytest.raises(ValueError, match="截断"):
        scan_github([[dict(row, patch="@@ -0,0 +1,2 @@\n+symbol = '999991.SH'")]], 1)


@pytest.mark.parametrize("path", [
    "tests/backend/fixtures/table.csv", "src/backend/tests/test_demo.py",
    "src/frontend/src/demo.spec.tsx", "scripts/ci/tests/test_guard.py",
])
def test_scan_scope_recognizes_test_files_and_fixtures(path):
    assert is_test_path(path)


def test_exception_text_inside_a_string_does_not_authorize_a_test_code():
    report = Scan()
    ticker = disallowed()
    scan_patch("tests/example.py", patch([
        f'ticker = "{ticker}"; note = "# real-code-allow: {ticker} 理由=pretend annotation"',
    ]), report)
    assert len(report.violations) == 1 and report.real_code


def test_precheck_rejects_placeholder_and_quoted_receipts():
    body = """作者席位：ai.4
服务主线目标：每天能用的 8080
## PRECHECK
1. 夹具已确认
> 2. 实际 PG 未触及
3. 正反例
3a. 会让它失败的错误实现：忽略预检
4. 无接口改动
5. TODO
6. 无前端
7. 快进推送
"""
    result = precheck(body, negative=True, real_code=False)
    assert result["author_seat"] == "ai.4"
    assert len(result["violations"]) == 2
    assert any("PRECHECK 2" in reason for reason in result["violations"])
    assert any("PRECHECK 5" in reason for reason in result["violations"])
