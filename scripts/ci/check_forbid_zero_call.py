#!/usr/bin/env python3
"""检查禁止类测试是否有零调用断言。

用法：python3 scripts/ci/check_forbid_zero_call.py [--base REF] [--head REF]
      [--repo DIR] [--config FILE] [--files F ...] [--all-in-files]
默认检查 origin/main...HEAD 中与新增行相交的用例，从 HEAD 读取源码。
--all-in-files 扫描差异选中的文件内全部用例。
--files 直接扫描指定文件，路径相对于 --repo（默认为当前目录），允许指定夹具。
--config 默认为脚本同目录的 forbid_zero_call.json。
waiver_marker 是正则，第一捕获组为豁免理由。
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

DEFAULT_CONFIG = Path(__file__).with_name("forbid_zero_call.json")
LIST_FIELDS = (
    "keywords",
    "name_prefixes",
    "test_file_globs",
    "call_attrs",
    "count_attrs",
    "bool_attrs",
    "list_attrs",
)
REGEX_FIELDS = ("subject_regex", "helper_call_regex", "waiver_marker")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
UNITTEST_COMPARISONS = {
    "assertEqual": (ast.Eq, "first", "second"),
    "assertEquals": (ast.Eq, "first", "second"),
    "assertIs": (ast.Is, "expr1", "expr2"),
    "assertListEqual": (ast.Eq, "list1", "list2"),
}


@dataclass
class ScanResult:
    cases: int = 0
    waived: int = 0
    violations: list[str] = field(default_factory=list)


def _load_config(path: Path) -> dict:
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"配置 JSON 无效（第 {error.lineno} 行）") from None
    except (OSError, UnicodeError):
        raise ValueError(f"无法读取配置 {path}") from None
    if not isinstance(cfg, dict):
        raise TypeError("配置必须是 JSON 对象")
    missing = [name for name in (*LIST_FIELDS, *REGEX_FIELDS) if name not in cfg]
    if missing:
        raise ValueError(f"配置缺少字段 {', '.join(missing)}")
    for name in LIST_FIELDS:
        values = cfg[name]
        if not isinstance(values, list) or not all(
            isinstance(value, str) and value.strip() for value in values
        ):
            raise ValueError(f"配置字段 {name} 必须是由非空字符串组成的数组")
    for name in REGEX_FIELDS:
        pattern = cfg[name]
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"配置字段 {name} 必须是非空正则表达式")
        try:
            compiled = re.compile(pattern)
        except re.error:
            raise ValueError(f"配置字段 {name} 的正则表达式无效") from None
        if name == "waiver_marker" and compiled.groups < 1:
            raise ValueError("配置字段 waiver_marker 必须包含理由捕获组")
    return cfg


def _attribute(node: ast.AST, names: list[str]) -> bool:
    return isinstance(node, ast.Attribute) and node.attr in names


def _integer(node: ast.AST, value: int) -> bool:
    return (
        isinstance(node, ast.Constant)
        and type(node.value) is int
        and node.value == value
    )


def _len_subject(node: ast.AST) -> ast.expr | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "len"
        and len(node.args) == 1
        and not node.keywords
    ):
        return node.args[0]
    return None


def _is_subject(node: ast.expr, cfg: dict) -> bool:
    return _attribute(node, cfg["list_attrs"]) or (
        not isinstance(node, ast.Constant)
        and re.search(cfg["subject_regex"], ast.unparse(node)) is not None
    )


def _zero_comparison(left: ast.expr, op: ast.cmpop, right: ast.expr, cfg: dict) -> bool:
    if _attribute(left, cfg["count_attrs"]) and (
        (_integer(right, 0) and isinstance(op, (ast.Eq, ast.LtE, ast.Is)))
        or (_integer(right, 1) and isinstance(op, ast.Lt))
    ):
        return True
    if (
        isinstance(op, (ast.Eq, ast.Is))
        and _attribute(left, cfg["bool_attrs"])
        and isinstance(right, ast.Constant)
        and right.value is False
    ):
        return True
    if isinstance(op, ast.Eq):
        subject = _len_subject(left)
        if subject is not None and _integer(right, 0):
            return _is_subject(subject, cfg)
        if isinstance(right, (ast.List, ast.Tuple)) and not right.elts:
            return _is_subject(left, cfg)
    return False


def _compare(left: ast.expr, op: ast.cmpop, right: ast.expr, cfg: dict) -> bool:
    reverse = {ast.Eq: ast.Eq, ast.Is: ast.Is, ast.Gt: ast.Lt, ast.GtE: ast.LtE}
    reverse_op = reverse.get(type(op))
    return _zero_comparison(left, op, right, cfg) or (
        reverse_op is not None and _zero_comparison(right, reverse_op(), left, cfg)
    )


def _asserts_zero(node: ast.expr, cfg: dict, negated: bool = False) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return _asserts_zero(node.operand, cfg, not negated)
    if isinstance(node, ast.BoolOp):
        return any(_asserts_zero(value, cfg, negated) for value in node.values)
    if isinstance(node, ast.Compare):
        return not negated and any(
            _compare(left, op, right, cfg)
            for left, op, right in zip(
                [node.left, *node.comparators], node.ops, node.comparators
            )
        )
    if negated:
        subject = _len_subject(node)
        if subject is not None:
            return _is_subject(subject, cfg)
        return _attribute(node, cfg["bool_attrs"]) or _is_subject(node, cfg)
    return False


def _unittest_assertion(call: ast.Call, name: str, cfg: dict) -> bool:
    if name not in UNITTEST_COMPARISONS and name not in ("assertFalse", "assertTrue"):
        return False
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    if name in UNITTEST_COMPARISONS:
        op, first, second = UNITTEST_COMPARISONS[name]
        left = call.args[0] if call.args else keywords.get(first)
        right = call.args[1] if len(call.args) >= 2 else keywords.get(second)
        return (
            left is not None and right is not None and _compare(left, op(), right, cfg)
        )
    expr = call.args[0] if call.args else keywords.get("expr")
    return expr is not None and _asserts_zero(expr, cfg, negated=name == "assertFalse")


def _is_zero_call(call: ast.Call, cfg: dict) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute):
        if func.attr in cfg["call_attrs"] and not (call.args or call.keywords):
            return True
        if _unittest_assertion(call, func.attr, cfg):
            return True
        name = func.attr
    elif isinstance(func, ast.Name):
        name = func.id
    else:
        return False
    return re.search(cfg["helper_call_regex"], name) is not None


def _has_zero_assertion(body: list[ast.stmt], cfg: dict) -> bool:
    pending = list(body)
    while pending:
        node = pending.pop()
        if isinstance(node, (*FUNCTIONS, ast.Lambda)):
            continue
        if isinstance(node, ast.Assert) and _asserts_zero(node.test, cfg):
            return True
        if isinstance(node, ast.Call) and _is_zero_call(node, cfg):
            return True
        pending.extend(ast.iter_child_nodes(node))
    return False


def _source_comments(
    source: str, waiver_marker: str
) -> tuple[dict[int, str], dict[int, tuple[int, int]]]:
    """记录豁免注释和装饰器的完整行范围，包括外层括号。"""
    waivers = {}
    decorators = {}
    decorator_start = None
    at_line_start = True
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, value, (line, _), _, _ = token
        if kind == tokenize.COMMENT:
            match = re.match(waiver_marker, value)
            if match:
                waivers[line] = (match.group(1) or "").strip()
        elif kind == tokenize.NEWLINE:
            if decorator_start is not None:
                for decorator_line in range(decorator_start, line + 1):
                    decorators[decorator_line] = (decorator_start, line)
                decorator_start = None
            at_line_start = True
        elif kind not in (tokenize.NL, tokenize.INDENT, tokenize.DEDENT):
            if at_line_start and kind == tokenize.OP and value == "@":
                decorator_start = line
            at_line_start = False
    return waivers, decorators


def scan_source(
    source: str | bytes,
    path: str | Path,
    cfg: dict,
    changed_ranges: list[tuple[int, int]] | None = None,
) -> ScanResult:
    """扫描源码，changed_ranges 为首尾均包含的新行区间，None 表示全文件。"""
    result = ScanResult()
    display_path = str(path).replace("\r", r"\r").replace("\n", r"\n")
    try:
        if isinstance(source, bytes):
            encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
            source = source.decode(encoding)
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        tree = ast.parse(source, filename=str(path))
        waivers, decorators = _source_comments(source, cfg["waiver_marker"])
    except (SyntaxError, UnicodeError, tokenize.TokenError) as error:
        line = getattr(error, "lineno", None) or 1
        result.violations.append(f"{display_path}:{line} <语法错误>")
        return result

    prefixes = tuple(prefix.lower() for prefix in cfg["name_prefixes"])
    keywords = [keyword.lower() for keyword in cfg["keywords"]]
    functions = sorted(
        (node for node in ast.walk(tree) if isinstance(node, FUNCTIONS)),
        key=lambda node: node.lineno,
    )
    for func in functions:
        name = func.name.lower()
        if not name.startswith(prefixes) or not any(
            keyword in name for keyword in keywords
        ):
            continue
        decorator_ranges = [
            decorators[decorator.lineno] for decorator in func.decorator_list
        ]
        start = decorator_ranges[0][0] if decorator_ranges else func.lineno
        if changed_ranges is not None and not any(
            start <= last and first <= func.end_lineno for first, last in changed_ranges
        ):
            continue
        result.cases += 1
        first_statement = func.body[0]
        first_body_line = first_statement.lineno
        if (
            isinstance(first_statement, (*FUNCTIONS, ast.ClassDef))
            and first_statement.decorator_list
        ):
            first_body_line = decorators[first_statement.decorator_list[0].lineno][0]
        waiver_ranges = [
            *decorator_ranges,
            (func.lineno - 1, max(func.lineno, first_body_line - 1)),
        ]
        reasons = [
            reason
            for line, reason in waivers.items()
            if any(first <= line <= last for first, last in waiver_ranges)
        ]
        location = f"{display_path}:{func.lineno} {func.name}｜"
        if "" in reasons:
            result.violations.append(location + "豁免理由为空")
        elif reasons:
            result.waived += 1
        elif not _has_zero_assertion(func.body, cfg):
            result.violations.append(location + "缺零调用断言")
    return result


def _git(repo: Path, purpose: str, *args: str) -> bytes:
    try:
        completed = subprocess.run(
            ["git", "--no-pager", "--literal-pathspecs", "-C", str(repo), *args],
            capture_output=True,
            check=True,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        )
    except (OSError, subprocess.CalledProcessError):
        raise ValueError(f"Git 无法{purpose}") from None
    return completed.stdout


def _changed_ranges(diff: bytes) -> list[tuple[int, int]]:
    ranges = []
    for line in diff.split(b"\n"):
        match = HUNK.match(line)
        if match:
            start, count = (int(match[1]), int(match[2] or b"1"))
            if count:
                ranges.append((start, start + count - 1))
    return ranges


def _git_sources(args: argparse.Namespace, cfg: dict):
    root = _git(args.repo, "定位仓库", "rev-parse", "--show-toplevel")
    repo = Path(os.fsdecode(root.removesuffix(b"\n")))
    base, head = (
        _git(
            repo,
            f"解析 --{option} 引用 {ref}",
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{ref}^{{commit}}",
        )
        .strip()
        .decode("ascii")
        for option, ref in (("base", args.base), ("head", args.head))
    )
    diff = (
        "diff",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        f"{base}...{head}",
    )
    paths = _git(
        repo,
        "列出从 base 到 head 的差异",
        *diff,
        "--diff-filter=AM",
        "--name-only",
        "-z",
    )
    for raw in paths.split(b"\0"):
        path = os.fsdecode(raw)
        relative = PurePosixPath(path)
        if relative.suffix != ".py" or "fixtures" in relative.parts[:-1]:
            continue
        if not any(fnmatchcase(relative.name, glob) for glob in cfg["test_file_globs"]):
            continue
        ranges = None
        if not args.all_in_files:
            patch = _git(
                repo,
                f"读取 {path} 的差异",
                *diff,
                "-U0",
                "--inter-hunk-context=0",
                "--no-color",
                "--text",
                "--",
                path,
            )
            ranges = _changed_ranges(patch)
        yield path, _git(repo, f"从 head 读取 {path}", "show", f"{head}:{path}"), ranges


def _worktree_sources(repo: Path, files: list[Path]):
    for file in files:
        path = repo / file
        relative = Path(os.path.relpath(path, repo)).as_posix()
        try:
            source = path.read_bytes()
        except OSError:
            raise ValueError(f"无法读取文件 {relative}") from None
        yield relative, source, None


class _Parser(argparse.ArgumentParser):
    def format_help(self) -> str:
        return __doc__ + "\n"

    def error(self, message: str) -> None:
        self.exit(2, "GATE-11｜命令行参数无效，请用 --help 查看用法\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(allow_abbrev=False)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--files", nargs="+", type=Path)
    parser.add_argument("--all-in-files", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return error.code
    total = ScanResult()
    scanned = 0
    try:
        cfg = _load_config(args.config)
        sources = (
            _worktree_sources(args.repo, args.files)
            if args.files
            else _git_sources(args, cfg)
        )
        for path, source, ranges in sources:
            result = scan_source(source, path, cfg, ranges)
            scanned += 1
            total.cases += result.cases
            total.waived += result.waived
            total.violations.extend(result.violations)
    except (TypeError, ValueError) as error:
        print(f"GATE-11｜{error}", file=sys.stderr)
        return 2

    for violation in total.violations:
        print(violation)
    if total.waived:
        print(f"GATE-11｜已豁免 {total.waived}", file=sys.stderr)
    status = "fail" if total.violations else "pass"
    print(
        f"GATE-11｜{status}｜扫描文件 {scanned}、禁止类用例 {total.cases}、"
        f"违规 {len(total.violations)}、已豁免 {total.waived}"
    )
    return int(bool(total.violations))


if __name__ == "__main__":
    sys.exit(main())
