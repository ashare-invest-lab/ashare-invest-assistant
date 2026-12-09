"""GATE-11 的 CLI、AST 判定和 Git 差异测试。"""

import json
from textwrap import dedent, indent

import check_forbid_zero_call as check
import pytest
from conftest import REPO, commit_all, git, write

FIXTURES = REPO / "scripts/ci/tests/fixtures/forbid_zero_call"
INVALID = "def test_forbid_existing():\n    assert None is None\n"


@pytest.fixture
def config():
    return json.loads(check.DEFAULT_CONFIG.read_text(encoding="utf-8"))


@pytest.fixture
def diff_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main", "--template=")
    git(repo, "config", "core.hooksPath", str(repo / ".git/no-hooks"))
    git(repo, "config", "commit.gpgsign", "false")
    write(repo, "tests/test_example.py", INVALID)
    return repo, commit_all(repo, "虚构基准")


def _diff(repo, base, *args):
    return check.main(["--repo", str(repo), "--base", base, *args])


def _scan_case(body, config):
    source = "def test_forbid_example():\n" + indent(dedent(body).lstrip("\n"), "    ")
    return check.scan_source(source, "test_example.py", config)


def test_positive_fixtures_pass(capsys):
    files = sorted(path.name for path in FIXTURES.glob("pos_*.py"))
    assert len(files) == 3
    assert check.main(["--repo", str(FIXTURES), "--files", *files]) == 0
    captured = capsys.readouterr()
    assert captured.out == "GATE-11｜pass｜扫描文件 3、禁止类用例 3、违规 0、已豁免 1\n"
    assert captured.err == "GATE-11｜已豁免 1\n"


@pytest.mark.parametrize(
    ("filename", "case", "reason"),
    [
        ("neg_1_no_zero_assert.py", "test_forbid_without_assertion", "缺零调用断言"),
        (
            "neg_2_waiver_empty_reason.py",
            "test_no_http_with_empty_reason",
            "豁免理由为空",
        ),
        (
            "neg_3_wrong_direction.py",
            "test_never_call_with_wrong_assertions",
            "缺零调用断言",
        ),
    ],
)
def test_invalid_fixtures_report_exact_location(filename, case, reason, capsys):
    """会让它失败的错误实现：接受任意断言、空理由豁免或正向调用断言。"""
    assert check.main(["--repo", str(REPO), "--files", str(FIXTURES / filename)]) == 1
    captured = capsys.readouterr()
    relative = (FIXTURES / filename).relative_to(REPO).as_posix()
    assert captured.out.splitlines() == [
        f"{relative}:1 {case}｜{reason}",
        "GATE-11｜fail｜扫描文件 1、禁止类用例 1、违规 1、已豁免 0",
    ]


def test_untouched_case_is_ignored(diff_repo, capsys):
    """会让它失败的错误实现：检查改动文件中的全部用例。"""
    repo, base = diff_repo
    write(repo, "tests/test_example.py", INVALID + "\nVALUE = True\n")
    commit_all(repo)
    assert _diff(repo, base) == 0
    assert capsys.readouterr().out == (
        "GATE-11｜pass｜扫描文件 1、禁止类用例 0、违规 0、已豁免 0\n"
    )


def test_changed_case_is_reported(diff_repo, capsys):
    """会让它失败的错误实现：只检查新增 def，漏掉只改函数体的存量用例。"""
    repo, base = diff_repo
    write(
        repo, "tests/test_example.py", INVALID.replace("None is None", "False is False")
    )
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert (
        "tests/test_example.py:1 test_forbid_existing｜缺零调用断言"
        in capsys.readouterr().out
    )


def test_new_case_is_reported(diff_repo, capsys):
    """会让它失败的错误实现：漏读新增文件、将方括号当通配符或跳过标成二进制的源码。"""
    repo, base = diff_repo
    path = "tests/新增[专用]_test.py"
    write(repo, ".gitattributes", "*_test.py -diff\n")
    write(repo, path, "\n" + INVALID.replace("existing", "new"))
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert f"{path}:2 test_forbid_new｜缺零调用断言" in capsys.readouterr().out


def test_normal_case_needs_no_assertion(diff_repo, capsys):
    """会让它失败的错误实现：只按测试函数名前缀筛选。"""
    repo, base = diff_repo
    write(repo, "tests/test_new.py", INVALID.replace("forbid_existing", "ordinary"))
    commit_all(repo)
    assert _diff(repo, base) == 0
    assert "扫描文件 1、禁止类用例 0" in capsys.readouterr().out


def test_paths_are_filtered(diff_repo, capsys):
    """会让它失败的错误实现：扫描所有 Python 文件或漏掉 fixtures 路径排除。"""
    repo, base = diff_repo
    write(repo, "tests/example.py", INVALID)
    write(repo, "tests/fixtures/test_example.py", INVALID)
    write(repo, "fixtures/test_example.py", INVALID)
    commit_all(repo)
    assert _diff(repo, base) == 0
    assert "扫描文件 0、禁止类用例 0" in capsys.readouterr().out


def test_missing_base_is_an_error(diff_repo, capsys):
    """会让它失败的错误实现：把 Git 引用错误当作空差异。"""
    repo, _ = diff_repo
    assert _diff(repo, "不存在的基准") == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "解析 --base 引用" in captured.err


def test_deleted_file_is_ignored(diff_repo, capsys):
    """会让它失败的错误实现：尝试从 head 读取已删除文件。"""
    repo, base = diff_repo
    (repo / "tests/test_example.py").unlink()
    commit_all(repo)
    assert _diff(repo, base) == 0
    assert "扫描文件 0、禁止类用例 0" in capsys.readouterr().out


def test_custom_keywords_replace_defaults(diff_repo, config, capsys):
    """会让它失败的错误实现：把自定义关键词追加到默认关键词，或只用默认值。"""
    repo, base = diff_repo
    path = "tests/test_new.py"
    write(repo, path, INVALID + "\n" + INVALID.replace("forbid_existing", "xYZ_bLoCk"))
    commit_all(repo)
    config["keywords"] = ["xyz_block"]
    custom = write(repo, "custom.json", json.dumps(config))
    assert _diff(repo, base, "--config", str(custom)) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{path}:4 test_xYZ_bLoCk｜缺零调用断言",
        "GATE-11｜fail｜扫描文件 1、禁止类用例 1、违规 1、已豁免 0",
    ]


def test_mixed_case_name_is_detected(diff_repo, capsys):
    """会让它失败的错误实现：关键词或函数前缀使用区分大小写的匹配。"""
    repo, base = diff_repo
    write(
        repo,
        "tests/test_new.py",
        INVALID.replace("test_forbid_existing", "Test_FORBID_x"),
    )
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert "tests/test_new.py:1 Test_FORBID_x｜缺零调用断言" in capsys.readouterr().out


def test_comments_and_strings_do_not_count(diff_repo, capsys):
    """会让它失败的错误实现：靠搜索源码文字识别断言或豁免。"""
    repo, base = diff_repo
    write(
        repo,
        "tests/test_new.py",
        "def test_forbid_comment():  # mock.assert_not_called()\n"
        '    """mock.assert_not_called()\n'
        "    # gate11: allow 理由=字符串中的伪造豁免\n"
        '    """\n'
        '    assert not "assert_not_called"\n',
    )
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert (
        "tests/test_new.py:1 test_forbid_comment｜缺零调用断言"
        in capsys.readouterr().out
    )


def test_helpers_are_recognized(diff_repo, capsys):
    """会让它失败的错误实现：只识别 Mock 方法或漏掉辅助函数属性名。"""
    repo, base = diff_repo
    write(
        repo,
        "tests/test_new.py",
        "def test_forbid_helper(mock):\n    _assert_no_http(mock)\n\n"
        "def test_forbid_attribute(mock):\n    checks.assert_zero_requests(mock)\n",
    )
    commit_all(repo)
    assert _diff(repo, base) == 0
    assert "扫描文件 1、禁止类用例 2" in capsys.readouterr().out


def test_nested_function_is_checked_independently(diff_repo, capsys):
    """会让它失败的错误实现：遍历外层用例时借用嵌套函数的断言，或漏扫嵌套用例。"""
    repo, base = diff_repo
    write(
        repo,
        "tests/test_new.py",
        "def test_forbid_outer(mock):\n"
        "    def helper():\n"
        "        mock.assert_not_called()\n"
        "    async def test_forbid_inner():\n"
        "        pass\n",
    )
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert capsys.readouterr().out.splitlines() == [
        "tests/test_new.py:1 test_forbid_outer｜缺零调用断言",
        "tests/test_new.py:4 test_forbid_inner｜缺零调用断言",
        "GATE-11｜fail｜扫描文件 1、禁止类用例 2、违规 2、已豁免 0",
    ]


def test_selected_head_is_read_without_worktree(diff_repo, capsys):
    """会让它失败的错误实现：读取工作树或当前 HEAD，忽略指定的 head。"""
    repo, base = diff_repo
    path = "tests/test_new.py"
    write(repo, path, INVALID.replace("existing", "at_head"))
    selected_head = commit_all(repo)
    write(repo, path, "def test_forbid_at_head(mock):\n    mock.assert_not_called()\n")
    commit_all(repo)
    write(repo, path, "def test_forbid_at_head(mock):\n    assert not mock.called\n")
    assert _diff(repo, base, "--head", selected_head) == 1
    assert f"{path}:1 test_forbid_at_head｜缺零调用断言" in capsys.readouterr().out


def test_whole_changed_file_can_be_selected(diff_repo, capsys):
    """会让它失败的错误实现：收到 --all-in-files 后仍按新增行限制函数。"""
    repo, base = diff_repo
    write(repo, "tests/test_example.py", INVALID + "\nVALUE = True\n")
    commit_all(repo)
    assert _diff(repo, base, "--all-in-files") == 1
    assert (
        "tests/test_example.py:1 test_forbid_existing｜缺零调用断言"
        in capsys.readouterr().out
    )


def test_pure_deletion_does_not_select_case(diff_repo, capsys):
    """会让它失败的错误实现：将 +行号,0 的删除区间当成新增一行。"""
    repo, _ = diff_repo
    path = "tests/test_example.py"
    write(
        repo,
        path,
        "def test_forbid_existing():\n    value = 0\n    assert value == 1\n",
    )
    base = commit_all(repo)
    write(repo, path, "def test_forbid_existing():\n    assert value == 1\n")
    commit_all(repo)
    assert _diff(repo, base) == 0
    assert "扫描文件 1、禁止类用例 0" in capsys.readouterr().out


def test_decorator_changes_select_async_method(diff_repo, capsys):
    """会让它失败的错误实现：只从 def 开始计算函数范围，漏掉装饰器的起始括号。"""
    repo, _ = diff_repo
    path = "tests/test_example.py"
    source = (
        "class TestExample:\n"
        "    @(  # 旧注释\n"
        "        decorator\n"
        "    )\n"
        "    async def test_forbid_example(self):\n"
        "        pass\n"
    )
    write(repo, path, source)
    base = commit_all(repo)
    write(repo, path, source.replace("旧注释", "新注释"))
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert f"{path}:5 test_forbid_example｜缺零调用断言" in capsys.readouterr().out


@pytest.mark.parametrize(
    "assertion",
    [
        "awaitable.assert_not_awaited()",
        "factory().assert_called_never()",
        "assert m.call_count == 0",
        "assert 0 == m.call_count",
        "assert m.await_count <= 0",
        "assert m.call_count < 1",
        "assert m.call_count is 0",
        "assert not m.called",
        "assert m.awaited is False",
        "assert m.called == False",
        "assert len(requests) == 0",
        "assert not len(requests)",
        "assert m.await_args_list == []",
        "assert not hits",
        "assert m.method_calls == ()",
        "assert not (unrelated or m.called)",
        "assert not unrelated and not m.called",
        "self.assertEqual(m.call_count, 0)",
        "self.assertEquals(0, m.call_count)",
        "self.assertIs(m.called, False)",
        "self.assertFalse(m.called)",
        "self.assertEqual(len(requests), 0)",
        "self.assertTrue(not m.called)",
        "self.assertListEqual(list1=m.call_args_list, list2=[])",
        "if ready:\n    with context():\n        for m in mocks:\n            m.assert_not_called()",
    ],
)
def test_supported_assertion_forms(assertion, config):
    result = _scan_case(assertion, config)
    assert result.cases == 1
    assert result.violations == []


@pytest.mark.parametrize(
    "assertion",
    [
        "m.assert_called()",
        "assert m.called",
        "assert m.call_count == 1",
        "assert m.call_count >= 0",
        "assert m.call_count == False",
        "assert m.called == 0",
        "assert not m.call_count == 0",
        "assert not not m.called",
        "assert len(unrelated) == 0",
        "assert not unrelated",
        "assert unrelated == []",
        "assert True, m.call_count == 0",
        "self.assertTrue(m.called)",
        "self.assertFalse(m.call_count == 0)",
        "self.assertEqual(1, 1, m.call_count == 0)",
    ],
)
def test_incorrect_assertion_forms(assertion, config):
    """会让它失败的错误实现：只看属性名、忽略方向、混用布尔与数字或误认消息参数。"""
    assert _scan_case(assertion, config).violations == [
        "test_example.py:1 test_forbid_example｜缺零调用断言"
    ]


@pytest.mark.parametrize(
    "source",
    [
        (
            "@(  # gate11: allow 理由=装饰器起始行\n    marker\n)\n"
            "def test_forbid_example():\n    pass\n"
        ),
        "def test_forbid_example(\n    argument,  # gate11: allow 理由=签名续行\n):\n    pass\n",
        "def test_forbid_example():\n    # gate11: allow 理由=函数体首句之前\n    pass\n",
    ],
)
def test_waiver_positions(source, config):
    result = check.scan_source(source, "test_example.py", config)
    assert result.cases == result.waived == 1
    assert result.violations == []


def test_late_waiver_has_no_effect(config):
    """会让它失败的错误实现：接受函数体第一条语句之后的豁免注释。"""
    result = _scan_case("pass\n# gate11: allow 理由=过晚的豁免\n", config)
    assert result.violations == ["test_example.py:1 test_forbid_example｜缺零调用断言"]


def test_syntax_error_fails_without_echoing_source(tmp_path, capsys):
    """会让它失败的错误实现：跳过语法错误或把语法错误所在的源码打印出来。"""
    write(tmp_path, "sample.py", "\ndef test_forbid_example(  # 虚构语法错误\n")
    assert check.main(["--repo", str(tmp_path), "--files", "sample.py"]) == 1
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [
        "sample.py:2 <语法错误>",
        "GATE-11｜fail｜扫描文件 1、禁止类用例 0、违规 1、已豁免 0",
    ]
    assert not captured.err


def test_missing_config_field_is_an_error(tmp_path, config, capsys):
    """会让它失败的错误实现：配置字段缺失时静默采用默认值。"""
    del config["keywords"]
    custom = write(tmp_path, "custom.json", json.dumps(config))
    assert check.main(["--config", str(custom), "--files", "unused.py"]) == 2
    assert "配置缺少字段 keywords" in capsys.readouterr().err


def test_missing_files_argument_is_an_error(capsys):
    """会让它失败的错误实现：把无文件参数的 --files 当成默认扫描或抛出 SystemExit。"""
    assert check.main(["--files"]) == 2
    assert "命令行参数无效" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("test_retirement_and_revival", 0),
        ("test_retire_old_entry", 0),
        ("test_no_egress_probe", 0),
        ("test_not_called_after_retire", 1),
    ],
)
def test_retire_without_keyword_is_not_a_forbid_case(name, expected, config):
    """编排者 22:43 裁定②：retire/no_egress 不在关键词表。会让它失败的错误实现：把 retire/no_egress 写进关键词表。"""
    result = check.scan_source(f"def {name}(m):\n    assert m is None\n", "test_x.py", config)
    assert result.cases == expected
    assert len(result.violations) == expected
