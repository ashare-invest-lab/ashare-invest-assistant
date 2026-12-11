"""Offline proof of fixture diff attribution and discipline receipts."""

from __future__ import annotations

import pytest

from scripts.ci.check_test_fictional_codes import (
    Scan,
    precheck,
    scan_github,
    scan_patch,
)
from scripts.ci.check_test_fictional_codes import test_path as is_test_path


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
        'port = ("123" + ("456"))',
        'stamp = f"{261_211}"',
        'mode = ("100"',
        '        "755")',
        'note = "partial slice: " + "123" + "456"',
        'first = "123"',
        '"456"',
        'note = label("123") + "456"',
        'note = f"literal braces: {{123_456}}"',
    ]), report)
    assert report.violations == [
        "src/backend/tests/sample.py:21 测试证券代码超出虚构范围，缺逐行例外或理由"
    ]
    frontend = Scan()
    scan_patch("src/frontend/sample.test.ts", patch([
        'const note = `event #${123_456}`;',
        'const code = `event \\${123_456}`;',
        'const port = `${123_456}`;',
        'const fixture = ("999") + ("991");',
    ]), frontend)
    assert frontend.violations == [] and not frontend.real_code


def test_fictional_and_legacy_unmodified_context_are_allowed():
    report = Scan()
    legacy = disallowed()
    scan_patch("tests/sample.py", f"@@ -1,1 +1,2 @@\n old = '{legacy}'\n+symbol = '999991.SH'", report)
    assert report.violations == [] and not report.real_code
    synthetic = str(999_996)
    first, last = synthetic[:3], synthetic[3:]
    for diff in (
        f'@@ -1,2 +1,3 @@\n sample = ("{first}"\n+          "{last}"\n )',
        f'@@ -1,2 +1,2 @@\n sample = "{first}\\\n-          {last}"\n+{last}"',
        f'@@ -1,2 +1,2 @@\n ticker = f"""\n-{{999_991}}"""\n+{{{synthetic}}}"""',
    ):
        report = Scan()
        scan_patch("tests/sample.py", diff, report)
        assert report.real_code and len(report.violations) == 1
        assert report.violations[0].startswith("tests/sample.py:2 ")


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
    result = precheck(body, negative_count=1, real_code=False)
    assert result["author_seat"] == "ai.4"
    assert len(result["violations"]) == 2
    assert any("PRECHECK 2" in reason for reason in result["violations"])
    assert any("PRECHECK 5" in reason for reason in result["violations"])


@pytest.mark.parametrize(("path", "template"), [
    ("tests/sample.json", '{"dm": "{code}"}'),
    ("tests/sample.py", 'STOCK_CODE = "{code}"'),
    ("src/frontend/demo.test.ts", "const securityCode = '{code}'"),
    ("tests/sample.py", 'arbitrary = "{code}"'),
    ("tests/sample.py", "code = {code}"),
    ("tests/sample.py", "code: int = {code}"),
    ("tests/sample.py", "INSTRUMENT_CODES: list[list[int]] = [[{code}]]"),
    ("tests/sample.py", 'assert row["security_code"] == {code}'),
    ("tests/sample.json", '{"security_code": {code}}'),
    ("src/frontend/demo.test.ts", "const securityCode = {code}"),
    ("tests/sample.py", 'codes = {"sample": "{code}"}'),
    ("tests/sample.py", 'codes = [["999991"], "{code}"]'),
    ("tests/sample.py", 'codes = [\n  [999991],\n  {"sample": [{code}]},\n]'),
    ("tests/sample.py", 'arbitrary = "{first}" "{last}"'),
    ("src/frontend/demo.test.ts", 'const sample = "{first}" + "{last}"'),
    ("tests/sample.py", 'arbitrary = ("{first}"\n             "{last}")'),
    ("tests/sample.py", 'arbitrary = ("{first}"  # share the literal\n             "{last}")'),
    ("tests/sample.py", 'arbitrary = "{first}" \\' + '\n             "{last}"'),
    ("tests/sample.py", 'arbitrary = "{first}" + \\' + '\n             "{last}"'),
    ("tests/sample.py", 'arbitrary = ("{first}") + (("{last}"))'),
    ("tests/sample.py", 'arbitrary = (("{first}") +\n             ("{last}"))'),
    ("tests/sample.py", 'arbitrary = "{first}' + '\\\n' + '{last}"'),
    ("src/frontend/demo.test.ts", 'const sample = ("{first}")\n + ("{last}");'),
    ("tests/sample.py", 'arbitrary = f"{{code}}"'),
    ("tests/sample.py", 'ticker = F"sh{({code}):06d}"'),
    ("src/frontend/demo.test.ts", 'const sample = `${{code}}`;'),
    ("src/frontend/demo.test.ts", 'const securityCode = `sh${({code})}`;'),
])
def test_reject_unlabelled_literals_and_contextual_integers(path, template):
    synthetic = str(999_996)
    snippet = template.replace("{code}", synthetic).replace("{first}", synthetic[:3])
    lines = snippet.replace("{last}", synthetic[3:]).splitlines()
    diff = patch(lines)
    report = Scan()
    scan_patch(path, diff, report)
    assert report.violations and (len(lines) > 1 or len(report.violations) == 1)
    assert report.real_code
    row = {"filename": path, "status": "added", "additions": len(lines), "deletions": 0, "patch": diff}
    assert scan_github([[row]], 1) == report


@pytest.mark.parametrize(("path", "escape"), [
    ("tests/sample.json", "\\u{:04x}"), ("tests/sample.py", "\\{:03o}"),
])
def test_reject_escaped_six_digit_literal(path, escape):
    synthetic = "".join(escape.format(ord(digit)) for digit in str(999_996))
    report = Scan()
    diff = patch([f'{{"data": "{synthetic}"}}'])
    scan_patch(path, diff, report)
    assert len(report.violations) == 1
    row = {"filename": path, "status": "added", "additions": 1, "deletions": 0, "patch": diff}
    assert scan_github([[row]], 1) == report
    if path.endswith(".py"):
        first, last = synthetic[:12], synthetic[12:]
        scan_patch(path, patch([f'ticker = ("{first}") + ("{last}")']), report)
        assert len(report.violations) == 2


@pytest.mark.parametrize(("path", "lines"), [
    ("tests/sample.py", ["def test_contract():", "    with pytest.raises(ValueError):", "        parse()"]),
    ("tests/sample.py", ["def test_contract(self):", "    self.assertRaises(ValueError, parse)"]),
    ("tests/sample.py", ["def test_contract(self):", "    self.assertRaisesRegex(ValueError, pattern, parse)"]),
    ("tests/sample.py", ["def test_contract():", "    wire.assert_not_called()", "    assert wire.call_count == 0"]),
    ("tests/sample.py", ["def test_contract():", "    assert len(wire.call_args_list) == 0"]),
    ("src/frontend/demo.test.ts", ["test('renders validation', () => { expect(() => parse()).toThrow(); });"]),
    ("src/frontend/demo.test.ts", ["it('renders validation', async () => { await expect(parse()).rejects.toEqual(err); });"]),
    ("src/frontend/demo.test.ts", ["it('renders validation', () => { expect(wire).not.toHaveBeenCalled(); });"]),
    ("src/frontend/demo.test.ts", ["it('renders validation', () => { expect(wire).toHaveBeenCalledTimes(0); });"]),
    ("src/frontend/demo.test.ts", ["it.each(['x'])('rejects invalid input', handler);"]),
    ("src/frontend/demo.test.tsx", ["test.each(", "  [['x'], ['y']],", ")('拒绝输入', handler);"]),
    ("src/frontend/demo.test.ts", ["test.each`value | result`('rejects bad input', handler);"]),
])
def test_recognize_one_case_across_negative_assertions_and_parameterized_titles(path, lines):
    report = Scan()
    scan_patch(path, patch(lines), report)
    assert report.negative_count == 1


def test_count_two_distinct_cases_but_ignore_negative_words_in_unrelated_context():
    report = Scan()
    scan_patch("src/frontend/example.test.ts", """@@ -1,2 +1,4 @@
 it('rejects invalid input', handler)
 // expect(parse).not.toHaveBeenCalled()
+test('validation', () => { expect(parse).toThrow() })
+it('another validation', () => { expect(wire).toHaveBeenCalledTimes(0) })
""", report)
    assert report.negative_count == 2


def test_recognize_one_python_case_when_assertions_span_two_hunks():
    report = Scan()
    scan_patch("tests/sample.py", """@@ -2,0 +3,2 @@
+def test_contract():
+    wire.assert_not_called()
@@ -18,0 +21,1 @@ def test_contract():
+    assert other.call_count == 0
""", report)
    assert report.negative_count == 1


def test_precheck_requires_a_distinct_explanation_for_each_negative_case():
    body = """作者席位：ai.4
服务主线目标：每天能用的 8080
## PRECHECK
1. 已登记
2. 离线运行
3. 负例覆盖已复核
3a. {}
4. 无 API 改动
5. 本地门禁通过
6. 无前端改动
7. 普通推送
"""
    first = "会让它失败的错误实现：放过迟到签注"
    second = "会让它失败的错误实现：重复使用撤销签注"
    for receipt in (first, f"{first}\n{first}", "无新增负例：仅改展示"):
        result = precheck(body.format(receipt), negative_count=2, real_code=False)
        assert any("识别 2 条" in reason for reason in result["violations"])
    result = precheck(body.format(f"{first}\n{second}"), negative_count=2, real_code=False)
    assert result["violations"] == []
