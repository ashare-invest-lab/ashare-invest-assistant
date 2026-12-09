"""GATE-11 的 CLI、AST 判定和 Git 差异测试。"""

import json
import re
from textwrap import dedent, indent

import check_forbid_zero_call as check
import pytest
from conftest import REPO, commit_all, git, write

FIXTURES = REPO / "scripts/ci/tests/fixtures/forbid_zero_call"
INVALID = "def test_forbid_existing():\n    assert None is None\n"
PR_FILE = "tests/test_example.py"
MAIN_FILE = "tests/test_other.py"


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


def _snapshot(repo, parents, changes):
    """用暂存区构造临时仓库的提交树，便于独立控制各父提交。"""
    git(repo, "read-tree", parents[0] if parents else "--empty")
    for path, source in changes.items():
        write(repo, path, source)
    git(repo, "add", "--", *changes)
    tree = git(repo, "write-tree").strip()
    return _commit_tree(repo, tree, *parents)


def _commit_tree(repo, tree, *parents):
    parent_args = [part for parent in parents for part in ("-p", parent)]
    return git(repo, "commit-tree", tree, *parent_args, "-m", "虚构提交").strip()


def _merge(repo, first, second):
    tree = git(repo, "merge-tree", "--write-tree", first, second).strip()
    return _commit_tree(repo, tree, first, second)


def _remote_ref(repo, name, sha):
    git(repo, "update-ref", f"refs/remotes/origin/{name}", sha)


@pytest.fixture
def target_history(diff_repo):
    repo, start = diff_repo
    base = _snapshot(
        repo, [start], {PR_FILE: INVALID + "    upstream.assert_not_called()\n"}
    )
    main = _snapshot(repo, [base], {MAIN_FILE: INVALID.replace("existing", "other")})
    branch = _snapshot(repo, [base], {PR_FILE: INVALID})
    _remote_ref(repo, "main", main)
    return repo, base, main, branch


def _target(repo, target="origin/main", *args):
    return check.main(["--repo", str(repo), "--target", target, *args])


def _assert_target_scan(
    repo, head, base, capsys, *, scanned, violations, target="origin/main"
):
    code = _target(repo, target, "--head", head)
    captured = capsys.readouterr()
    status = "fail" if violations else "pass"
    count = len(violations)
    summary = f"GATE-11｜{status}｜扫描文件 {scanned}、禁止类用例 {count}、违规 {count}、已豁免 0"
    assert code == int(bool(violations))
    assert captured.out.splitlines() == [*violations, summary]
    resolved_head = git(repo, "rev-parse", head).strip()
    assert captured.err == (
        f"GATE-11｜基准 target={target} merge-base={base[:8]} head={resolved_head[:8]}\n"
    )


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


def test_untouched_case_in_modified_file_is_reported(diff_repo, capsys):
    """会让它失败的错误实现：只检查与差异新增行相交的用例。"""
    repo, base = diff_repo
    write(repo, "tests/test_example.py", INVALID + "\nVALUE = True\n")
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert capsys.readouterr().out.splitlines() == [
        "tests/test_example.py:1 test_forbid_existing｜缺零调用断言",
        "GATE-11｜fail｜扫描文件 1、禁止类用例 1、违规 1、已豁免 0",
    ]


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


def test_target_selects_only_platform_merge_changes(target_history, capsys):
    """会让它失败的错误实现：用事件旧基准扫描，把目标分支新增的坏用例算进来。"""
    repo, base, main, _ = target_history
    branch = _snapshot(repo, [base], {"tests/test_clean.py": "VALUE = True\n"})
    head = _merge(repo, main, branch)
    git(repo, "update-ref", "HEAD", head)
    _assert_target_scan(repo, "HEAD", main, capsys, scanned=1, violations=[])


def test_target_selects_topic_changes_after_reverse_merge(target_history, capsys):
    """会让它失败的错误实现：以 HEAD 第一父为基准，漏报主题分支且误报主线。"""
    repo, _, main, branch = target_history
    head = _merge(repo, branch, main)
    git(repo, "update-ref", "HEAD", head)
    _assert_target_scan(
        repo,
        "HEAD",
        main,
        capsys,
        scanned=1,
        violations=[f"{PR_FILE}:1 test_forbid_existing｜缺零调用断言"],
    )
    assert _diff(repo, "HEAD^1") == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{MAIN_FILE}:1 test_forbid_other｜缺零调用断言",
        "GATE-11｜fail｜扫描文件 1、禁止类用例 1、违规 1、已豁免 0",
    ]


def test_target_selects_topic_changes_after_two_merges(target_history, capsys):
    """会让它失败的错误实现：把已经含目标历史的主题合并提交当成本次扫描基准。"""
    repo, _, main, branch = target_history
    head = _merge(repo, main, _merge(repo, branch, main))
    _assert_target_scan(
        repo,
        head,
        main,
        capsys,
        scanned=1,
        violations=[f"{PR_FILE}:1 test_forbid_existing｜缺零调用断言"],
    )


def test_target_scans_deletion_on_single_parent_history(target_history, capsys):
    """会让它失败的错误实现：只比较头提交的第一父，漏掉同一 PR 中更早的断言删除。"""
    repo, base, _, branch = target_history
    head = _snapshot(repo, [branch], {"note.txt": "虚构改动\n"})
    _assert_target_scan(
        repo,
        head,
        base,
        capsys,
        scanned=1,
        violations=[f"{PR_FILE}:1 test_forbid_existing｜缺零调用断言"],
    )


def test_target_can_be_second_parent_of_octopus(target_history, capsys):
    """会让它失败的错误实现：把任意多父提交的第一父当作基准。"""
    repo, base, main, _ = target_history
    path = "tests/test_clean.py"
    third = _snapshot(repo, [base], {path: "VALUE = True\n"})
    head = _snapshot(
        repo,
        [base, main, third],
        {MAIN_FILE: INVALID.replace("existing", "other"), path: "VALUE = True\n"},
    )
    _assert_target_scan(repo, head, main, capsys, scanned=1, violations=[])


def test_target_uses_named_lower_layer_of_stack(target_history, capsys):
    """会让它失败的错误实现：始终以 origin/main 为目标，多扫堆叠 PR 上一层。"""
    repo, base, main, _ = target_history
    _remote_ref(repo, "stack-a", main)
    _remote_ref(repo, "main", base)
    head = _snapshot(repo, [main], {PR_FILE: INVALID})
    own = f"{PR_FILE}:1 test_forbid_existing｜缺零调用断言"
    _assert_target_scan(
        repo,
        head,
        main,
        capsys,
        target="origin/stack-a",
        scanned=1,
        violations=[own],
    )
    _assert_target_scan(
        repo,
        head,
        base,
        capsys,
        scanned=2,
        violations=[own, f"{MAIN_FILE}:1 test_forbid_other｜缺零调用断言"],
    )


def test_target_advancing_without_topic_keeps_baseline(target_history, capsys):
    """会让它失败的错误实现：直接用目标树和 PR 树做两点比较。"""
    repo, _, main, branch = target_history
    head = _merge(repo, branch, main)
    own = f"{PR_FILE}:1 test_forbid_existing｜缺零调用断言"
    _assert_target_scan(repo, head, main, capsys, scanned=1, violations=[own])
    # 目标独立删除了同一断言，直接比较树会错误地少扫 PR 文件。
    advanced = _snapshot(repo, [main], {PR_FILE: INVALID})
    _remote_ref(repo, "main", advanced)
    _assert_target_scan(repo, head, main, capsys, scanned=1, violations=[own])


def test_target_already_contains_topic_has_empty_diff(target_history, capsys):
    """目标已包含受检头，预期基准等于受检头，扫描 0 文件并退出 0。"""
    repo, _, main, branch = target_history
    head = _merge(repo, branch, main)
    advanced = _snapshot(
        repo, [head], {PR_FILE: INVALID + "    upstream.assert_not_called()\n"}
    )
    _remote_ref(repo, "main", advanced)
    _assert_target_scan(repo, head, head, capsys, scanned=0, violations=[])


def _assert_target_error(repo, capsys, message, *args):
    assert _target(repo, "origin/main", *args) == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert message in captured.err


def test_target_with_shallow_history_fails(target_history, tmp_path, capsys):
    """会让它失败的错误实现：引用虽存在，仍把浅克隆中不可达的共同祖先视为空差异。"""
    repo, _, main, branch = target_history
    git(repo, "update-ref", "refs/heads/main", main)
    git(repo, "update-ref", "refs/heads/topic", branch)
    shallow = tmp_path / "shallow"
    git(
        tmp_path,
        "clone",
        "--no-checkout",
        "--depth",
        "1",
        "--branch",
        "topic",
        repo.as_uri(),
        str(shallow),
    )
    git(shallow, "fetch", "--depth", "1", "origin", "refs/heads/main")
    _remote_ref(shallow, "main", git(shallow, "rev-parse", "FETCH_HEAD").strip())
    assert git(shallow, "rev-parse", "--is-shallow-repository").strip() == "true"
    assert git(shallow, "rev-parse", "--verify", "origin/main^{commit}").strip() == main
    _assert_target_error(shallow, capsys, "共同祖先")


def test_target_with_multiple_best_ancestors_fails(target_history, capsys):
    """会让它失败的错误实现：省略 --all 或任选一个最佳共同祖先继续扫描。"""
    repo, _, main, branch = target_history
    # 两边各自合并对方合并前的提交，保留两个互不可达的最佳共同祖先。
    target = _merge(repo, main, branch)
    head = _merge(repo, branch, main)
    assert set(git(repo, "merge-base", "--all", target, head).split()) == {main, branch}
    _remote_ref(repo, "main", target)
    _assert_target_error(repo, capsys, "多个共同祖先", "--head", head)


def test_missing_target_is_an_error(diff_repo, capsys):
    """会让它失败的错误实现：目标引用不存在时回退到其他基准或空差异。"""
    repo, _ = diff_repo
    _assert_target_error(repo, capsys, "解析 --target 引用 origin/main")


def test_unrelated_target_is_an_error(diff_repo, capsys):
    """会让它失败的错误实现：把没有共同历史的目标当成扫描 0 文件。"""
    repo, _ = diff_repo
    orphan = _snapshot(repo, [], {"other.txt": "虚构独立历史\n"})
    _remote_ref(repo, "main", orphan)
    _assert_target_error(repo, capsys, "共同祖先")


def test_target_and_base_are_mutually_exclusive(target_history, capsys):
    """会让它失败的错误实现：同时指定两种比较基准时静默选用其中一种。"""
    repo, base, _, _ = target_history
    _assert_target_error(repo, capsys, "命令行参数无效", "--base", base)


def test_workflow_uses_pull_request_target_ref():
    """会让它失败的错误实现：工作流重新按父提交顺序或事件旧 SHA 选择基准。"""
    workflow = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    step = re.search(
        r"^      - name: check_forbid_zero_call\.py[^\n]*\n((?:^        .*\n)+)",
        workflow,
        re.MULTILINE,
    )
    assert step is not None
    body = step.group(1)
    assert '--target "origin/${BASE_REF}" --head HEAD' in body
    assert "BASE_REF: ${{ github.base_ref }}" in body
    assert "github.event_name == 'pull_request'" in body
    for old in ("HEAD^1", "HEAD^2", "BASE_SHA"):
        assert old not in body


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


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [
        ("", "    upstream.assert_not_called()\n"),
        ("# gate11: allow 理由=虚构用例已人工复核\n", ""),
    ],
    ids=["删除断言", "删除独立豁免"],
)
def test_deleting_only_guard_line_is_reported(diff_repo, prefix, suffix, capsys):
    """会让它失败的错误实现：纯删除没有新增行就跳过用例。"""
    repo, _ = diff_repo
    path = "tests/test_example.py"
    write(repo, path, prefix + INVALID + suffix)
    base = commit_all(repo)
    write(repo, path, INVALID)
    commit_all(repo)
    assert _diff(repo, base) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{path}:1 test_forbid_existing｜缺零调用断言",
        "GATE-11｜fail｜扫描文件 1、禁止类用例 1、违规 1、已豁免 0",
    ]


def test_decorator_changes_select_async_method(diff_repo, capsys):
    """会让它失败的错误实现：重新按新增行筛选用例且不计装饰器行。"""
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


@pytest.mark.parametrize(
    ("source", "location", "reason"),
    [
        (
            (
                "def test_forbid_with_alias(): {marker}\n"
                "    anc = upstream.assert_not_called\n"
                "    anc()\n"
            ),
            "1 test_forbid_with_alias",
            "别名实际调用了零调用断言",
        ),
        (
            (
                "@decorator {marker}\n"
                "def test_forbidden_symbol_list_contains_code():\n"
                "    assert '示例' in forbidden_symbols\n"
            ),
            "2 test_forbidden_symbol_list_contains_code",
            "只验证禁用符号集合",
        ),
        (
            (
                "def test_smoke():\n"
                "    {marker}\n"
                "    def test_forbid_helper():\n"
                "        return True\n"
                "    assert test_forbid_helper()\n"
            ),
            "3 test_forbid_helper",
            "嵌套函数仅供普通用例调用",
        ),
    ],
    ids=["别名", "子串", "嵌套"],
)
@pytest.mark.parametrize(
    ("marker", "violation"),
    [
        ("", "缺零调用断言"),
        ("# gate11: allow 理由={reason}", None),
        ("# gate11: allow 理由=   ", "豁免理由为空"),
    ],
    ids=["无豁免", "理由有效", "理由为空"],
)
def test_spurious_match_requires_explicit_reason(
    source, location, reason, marker, violation, config
):
    """会让它失败的错误实现：默认放行误报、漏认目标函数的豁免或接受空理由。"""
    result = check.scan_source(
        source.format(marker=marker.format(reason=reason)), "test_example.py", config
    )
    assert result.cases == 1
    assert result.waived == int(violation is None)
    assert result.violations == (
        [f"test_example.py:{location}｜{violation}"] if violation else []
    )


def test_previous_inline_waiver_is_local(config):
    """会让它失败的错误实现：把前一个用例行尾的豁免也算给紧随其后的用例。"""
    source = (
        "def test_forbid_first(): pass  # gate11: allow 理由=仅豁免首个用例\n" + INVALID
    )
    result = check.scan_source(source, "test_example.py", config)
    assert result.cases == 2
    assert result.waived == 1
    assert result.violations == ["test_example.py:2 test_forbid_existing｜缺零调用断言"]


def test_nested_leading_waiver_is_local(config):
    """会让它失败的错误实现：把嵌套函数的前置豁免也算给外层用例。"""
    source = (
        "def test_forbid_outer():\n"
        "    # gate11: allow 理由=只豁免嵌套函数\n"
        "    def test_forbid_inner():\n"
        "        pass\n"
    )
    result = check.scan_source(source, "test_example.py", config)
    assert result.cases == 2
    assert result.waived == 1
    assert result.violations == ["test_example.py:1 test_forbid_outer｜缺零调用断言"]


def test_late_waiver_has_no_effect(config):
    """会让它失败的错误实现：接受函数体第一条语句之后的豁免注释。"""
    result = _scan_case("pass\n# gate11: allow 理由=过晚的豁免\n", config)
    assert result.violations == ["test_example.py:1 test_forbid_example｜缺零调用断言"]


def _assert_marker_scan(source, config, *, cases, waived, violations):
    if isinstance(source, str) and source.startswith("\n"):
        source = dedent(source).lstrip("\n")
    result = check.scan_source(
        source, "test_example.py", {**config, "keywords": ["policy"]}
    )
    assert result.cases == cases
    assert result.waived == waived
    assert result.violations == [
        f"test_example.py:{violation}" for violation in violations
    ]


def test_marker_before_nested_decorator(config):
    """会让它失败的错误实现：先按名字筛函数，导致辅助函数的豁免回落到外层。"""
    _assert_marker_scan(
        """
        def test_policy_outer():
            # gate11: allow 理由=只给辅助函数
            @staticmethod
            def helper():
                pass
        """,
        config,
        cases=1,
        waived=0,
        violations=["1 test_policy_outer｜缺零调用断言"],
    )


@pytest.mark.parametrize(
    ("leading", "trailing"),
    [
        ("        # gate11: allow 理由=只给最内层\n", ""),
        ("", "  # gate11: allow 理由=内层头部"),
    ],
    ids=["前置", "行尾"],
)
def test_marker_belongs_to_deepest_async_definition(leading, trailing, config):
    """会让它失败的错误实现：漏扫异步定义或把内层头部行尾豁免算给外层。"""
    _assert_marker_scan(
        "def test_policy_outer():\n"
        "    def test_policy_middle():\n"
        f"{leading}"
        f"        @decorate{trailing}\n"
        "        async def test_policy_inner():\n"
        "            pass\n",
        config,
        cases=3,
        waived=1,
        violations=[
            "1 test_policy_outer｜缺零调用断言",
            "2 test_policy_middle｜缺零调用断言",
        ],
    )


@pytest.mark.parametrize(
    "class_prefix", ["", "    @decorate  # gate11: allow 理由=类装饰器\n"]
)
def test_class_marker_stays_separate_from_method_marker(class_prefix, config):
    """会让它失败的错误实现：把类声明前或类装饰器行尾的豁免给外层函数。"""
    _assert_marker_scan(
        "def test_policy_outer():\n"
        "    # gate11: allow 理由=类声明\n"
        f"{class_prefix}"
        "    class Sample:\n"
        "        # gate11: allow 理由=只给方法\n"
        "        @classmethod\n"
        "        def test_policy_method(cls):\n"
        "            pass\n",
        config,
        cases=2,
        waived=1,
        violations=["1 test_policy_outer｜缺零调用断言"],
    )


@pytest.mark.parametrize("gap", ["\n", "  \t\n"], ids=["空行", "空白行"])
def test_marker_requires_immediate_eligible_line(gap, config):
    """会让它失败的错误实现：跨过空行或任意注释寻找下一条语句。"""
    _assert_marker_scan(
        "# gate11: allow 理由=被空白行隔开\n"
        f"{gap}"
        "def test_policy_gap():\n"
        "    pass\n"
        "def test_policy_comment():\n"
        "    # gate11: allow 理由=被普通注释隔开\n"
        "    # 普通注释\n"
        "    pass\n"
        "# gate11: allow 理由=\n"
        "# gate11: allow 理由=紧贴定义\n"
        "def test_policy_adjacent():\n"
        "    pass\n"
        "def test_policy_suite():\n"
        "    # gate11: allow 理由=\n"
        "    # gate11: allow 理由=紧贴首句\n"
        "    pass\n",
        config,
        cases=4,
        waived=2,
        violations=[
            "3 test_policy_gap｜缺零调用断言",
            "5 test_policy_comment｜缺零调用断言",
        ],
    )


@pytest.mark.parametrize(
    "decorator",
    [
        "@(  # gate11: allow 理由=起始行尾\n    decorate\n)\n",
        "# gate11: allow 理由=紧贴装饰器\n@(\n    decorate\n)\n",
        "@(\n    decorate\n)  # gate11: allow 理由=闭合行尾\n",
        "@(\n    decorate  # gate11: allow 理由=续行行尾\n)\n",
    ],
    ids=["起始行", "前置行", "闭合行", "续行"],
)
def test_marker_tracks_parenthesized_decorator_lines(decorator, config):
    """会让它失败的错误实现：把 AST 装饰器表达式的行号当成 @ 的行号。"""
    _assert_marker_scan(
        decorator + "def test_policy_decorated():\n    pass\n",
        config,
        cases=1,
        waived=1,
        violations=[],
    )


def test_marker_in_decorator_stack_uses_defined_entry_points(config):
    """会让它失败的错误实现：把堆叠中间的装饰器当成独立注释的入口。"""
    _assert_marker_scan(
        """
        @first
        # gate11: allow 理由=紧贴第二个装饰器
        @second
        def test_policy_between():
            pass

        @first
        # gate11: allow 理由=紧贴已有装饰器的定义
        def test_policy_definition():
            pass
        """,
        config,
        cases=2,
        waived=1,
        violations=["4 test_policy_between｜缺零调用断言"],
    )


def test_marker_distinguishes_signature_continuation_and_comment_line(config):
    """会让它失败的错误实现：过早在注解或 lambda 冒号结束签名，或接受参数前独立注释。"""
    _assert_marker_scan(
        """
        async def test_policy_parameter(
            fn=lambda x: x,  # gate11: allow 理由=参数续行
        ):
            pass

        def test_policy_colon(
            value: str = "示例",
        ) -> lambda x: (
            x
        ):  # gate11: allow 理由=签名冒号
            pass

        def test_policy_standalone(
            # gate11: allow 理由=签名里的独立注释
            value: str = "示例",
        ):
            pass
        """,
        config,
        cases=3,
        waived=2,
        violations=["13 test_policy_standalone｜缺零调用断言"],
    )


def test_method_marker_is_local_to_its_method(config):
    """会让它失败的错误实现：把上一方法定义行的尾注释当成下一个方法的前置豁免。"""
    _assert_marker_scan(
        """
        class Sample:
            def test_policy_first(self): pass  # gate11: allow 理由=只给第一个方法
            def test_policy_next(self):
                pass
            # gate11: allow 理由=只给第三个方法
            def test_policy_last(self):
                pass
        """,
        config,
        cases=3,
        waived=2,
        violations=["3 test_policy_next｜缺零调用断言"],
    )


def test_marker_at_body_start_uses_actual_suite_indent(config):
    """会让它失败的错误实现：用注释本身决定体首缩进，或跳过作为首句的文档字符串。"""
    _assert_marker_scan(
        '''
        def test_policy_docstring():
            # gate11: allow 理由=紧贴文档字符串
            """第一条语句。"""
            pass
        def test_policy_indent():
                # gate11: allow 理由=多缩进了一层
            pass
        def test_policy_after_docstring():
            """第一条语句。"""
            # gate11: allow 理由=已经过了首句
            pass
        ''',
        config,
        cases=3,
        waived=1,
        violations=[
            "5 test_policy_indent｜缺零调用断言",
            "8 test_policy_after_docstring｜缺零调用断言",
        ],
    )


def test_marker_at_end_of_first_body_statement_has_no_owner(config):
    """会让它失败的错误实现：把跨行函数体的首句行尾或首句续行当作函数头。"""
    _assert_marker_scan(
        """
        def test_policy_simple():
            pass  # gate11: allow 理由=普通首句行尾
        def test_policy_compound():
            if flag:  # gate11: allow 理由=复合首句行尾
                pass
        def test_policy_continuation():
            value = (
                1  # gate11: allow 理由=首句表达式续行
            )
        """,
        config,
        cases=3,
        waived=0,
        violations=[
            "1 test_policy_simple｜缺零调用断言",
            "3 test_policy_compound｜缺零调用断言",
            "6 test_policy_continuation｜缺零调用断言",
        ],
    )


def test_marker_on_inline_suite_stays_with_its_definition(config):
    """会让它失败的错误实现：排除单行函数体的行尾豁免，或把它借给下一函数。"""
    _assert_marker_scan(
        "def test_policy_inline(样例): pass; pass  # gate11: allow 理由=定义行\n"
        "def test_policy_next(): pass\n",
        config,
        cases=2,
        waived=1,
        violations=["2 test_policy_next｜缺零调用断言"],
    )


def test_two_definitions_on_one_line_are_syntax_error(config):
    """会让它失败的错误实现：用文本切分扫描语法错误的同行定义。"""
    _assert_marker_scan(
        "def test_policy_one(): pass; def test_policy_two(): pass  # gate11: allow 理由=同行\n",
        config,
        cases=0,
        waived=0,
        violations=["1 <语法错误>"],
    )


def test_eof_without_final_newline_preserves_marker_ownership(config):
    """会让它失败的错误实现：遗漏无换行的行尾标记，或把末行独立注释倒挂给函数。"""
    _assert_marker_scan(
        "def test_policy_terminal(): pass  # gate11: allow 理由=末行行尾".encode(),
        config,
        cases=1,
        waived=1,
        violations=[],
    )
    _assert_marker_scan(
        "def test_policy_orphan():\n    pass\n    # gate11: allow 理由=无后续行".encode(),
        config,
        cases=1,
        waived=0,
        violations=["1 test_policy_orphan｜缺零调用断言"],
    )


def test_marker_text_in_string_is_ignored(config):
    """会让它失败的错误实现：搜索源码文本，将字符串中的标记当成注释。"""
    _assert_marker_scan(
        '''
        @decorate("""
        # gate11: allow 理由=装饰器字符串
        """)
        def test_policy_literal(value="# gate11: allow 理由=参数字符串"):
            """
            # gate11: allow 理由=文档字符串
            """
            pass
        ''',
        config,
        cases=1,
        waived=0,
        violations=["4 test_policy_literal｜缺零调用断言"],
    )


@pytest.mark.parametrize("newline", ["\r\n", "\n"], ids=["CRLF", "LF"])
def test_marker_indent_on_tabbed_source(newline, config):
    """会让它失败的错误实现：按字符数或固定乘数计算缩进，或错误分割 CRLF 行。"""
    source = (
        "def test_policy_tab():\n"
        " \t# gate11: allow 理由=同缩进列宽\n"
        "\tpass\n"
        "def test_policy_space():\n"
        " # gate11: allow 理由=只有一个空格\n"
        "\tpass\n"
        "class Sample:\n"
        " \t# gate11: allow 理由=同缩进列宽\n"
        "\tdef test_policy_method(self):\n"
        "\t\tpass\n"
    )
    _assert_marker_scan(
        source.replace("\n", newline).encode(),
        config,
        cases=3,
        waived=2,
        violations=["4 test_policy_space｜缺零调用断言"],
    )


@pytest.mark.parametrize("reason", ["", "也是有效理由"], ids=["空理由", "有效理由"])
def test_empty_reason_is_reported_only_for_its_owner(reason, config):
    """会让它失败的错误实现：用同一函数的有效理由掩盖空理由，或给外层误报。"""
    violations = ["1 test_policy_outer｜缺零调用断言"]
    if not reason:
        violations.append("4 test_policy_inner｜豁免理由为空")
    _assert_marker_scan(
        "def test_policy_outer():\n"
        f"    # gate11: allow 理由={reason}\n"
        "    @decorate  # gate11: allow 理由=有效理由\n"
        "    def test_policy_inner():\n"
        "        pass\n",
        config,
        cases=2,
        waived=int(bool(reason)),
        violations=violations,
    )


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
def test_retire_without_keyword_is_not_flagged(name, expected, config):
    """编排者 22:43 裁定②：retire/no_egress 不在关键词表。会让它失败的错误实现：把 retire/no_egress 写进关键词表。"""
    result = check.scan_source(
        f"def {name}(m):\n    assert m is None\n", "test_x.py", config
    )
    assert result.cases == expected
    assert len(result.violations) == expected
