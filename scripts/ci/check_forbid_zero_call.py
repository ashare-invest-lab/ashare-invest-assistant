#!/usr/bin/env python3
"""检查禁止类测试是否有零调用断言。

用法：python3 scripts/ci/check_forbid_zero_call.py [--base REF | --target REF] [--head REF]
      [--repo DIR] [--config FILE] [--files F ...] [--all-in-files]
默认对 origin/main...HEAD 中新增或修改的测试文件全文扫描，从 HEAD 读取源码。
--target 使用目标引用和受检提交的唯一共同祖先作为基准，引用无效、无共同祖先或有多个时退出 2。
只删除行或只改动用例之外的行，也会检查该文件中未改动的用例。
--all-in-files 为兼容旧命令保留，行为与默认相同。
--files 直接扫描指定文件，路径相对于 --repo（默认为当前目录），允许指定夹具。
--config 默认为脚本同目录的 forbid_zero_call.json。
别名、关键词子串和嵌套函数引起的误报可用行内豁免：# gate11: allow 理由=具体原因。
行尾注释可放在装饰器或签名所在行。独立注释须同缩进紧贴首个装饰器、def 或体首语句（类声明除外）。
豁免理由去掉首尾空白后必须非空，豁免仅用于所属函数。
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


@dataclass(frozen=True)
class _Waiver:
    line: int
    column: int
    standalone: bool
    reason: str


def _source_layout(
    source: str, waiver_marker: str
) -> tuple[list[_Waiver], dict[int, tuple[int, int]], dict[tuple[int, int], int]]:
    """记录豁免注释、装饰器起点和可以按首句位置查找的冒号。"""
    waivers = []
    decorator_starts = {}
    preceding_colons = {}
    decorator_start = None
    colon_line = None
    at_line_start = True
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, value, (line, column), _, physical_line = token
        if kind == tokenize.COMMENT:
            match = re.match(waiver_marker, value)
            if match:
                waivers.append(
                    _Waiver(
                        line,
                        column,
                        not physical_line[:column].strip(),
                        (match.group(1) or "").strip(),
                    )
                )
        elif kind == tokenize.NEWLINE:
            if decorator_start is not None:
                for decorator_line in range(decorator_start[0], line + 1):
                    decorator_starts[decorator_line] = decorator_start
                decorator_start = None
            at_line_start = True
        elif kind not in (tokenize.NL, tokenize.INDENT, tokenize.DEDENT):
            if colon_line is not None:
                # AST 的列偏移是 UTF-8 字节数，tokenize 的列偏移是字符数。
                byte_column = len(physical_line[:column].encode("utf-8"))
                preceding_colons[line, byte_column] = colon_line
            colon_line = line if kind == tokenize.OP and value == ":" else None
            if at_line_start and kind == tokenize.OP and value == "@":
                decorator_start = (line, column)
            at_line_start = False
    return waivers, decorator_starts, preceding_colons


def _indent_width(prefix: str) -> int:
    return len(prefix.rsplit("\f", 1)[-1].expandtabs(8))


def _waiver_reasons(
    source: str, functions: list[ast.FunctionDef | ast.AsyncFunctionDef], marker: str
) -> dict[int, list[str]]:
    waivers, decorator_starts, preceding_colons = _source_layout(source, marker)
    lines = source.split("\n")
    headers, entries, body_starts = {}, {}, {}
    # 按定义顺序填表，较内层函数的记录优先。
    for func in functions:
        entry = func.lineno
        if func.decorator_list:
            entry, _ = decorator_starts[func.decorator_list[0].lineno]

        first = func.body[0]
        body_line, body_column = first.lineno, first.col_offset
        if isinstance(first, (*FUNCTIONS, ast.ClassDef)) and first.decorator_list:
            body_line, body_column = decorator_starts[first.decorator_list[0].lineno]
        # 首句前最后一个有效 token 是签名冒号，参数和注解中的冒号不会截断头部。
        header_end = preceding_colons[body_line, body_column]
        indent = _indent_width(lines[func.lineno - 1][: func.col_offset])
        entries[entry, indent] = func.lineno
        entries[func.lineno, indent] = func.lineno
        for line in range(entry, header_end + 1):
            headers[line] = func.lineno

        # 类声明有自己的边界，其前置注释不豁免外层函数。
        if not isinstance(first, ast.ClassDef):
            body_indent = _indent_width(lines[body_line - 1][:body_column])
            for line in range(header_end + 1, body_line):
                body_starts[line, body_indent] = func.lineno

    reasons = {}
    for waiver in waivers:
        line = waiver.line
        if waiver.standalone:
            if line >= len(lines):
                continue
            next_line = lines[line].lstrip()
            if not next_line or next_line.startswith("#"):
                continue
            indent = _indent_width(lines[line - 1][: waiver.column])
            owner = entries.get((line + 1, indent))
            if owner is None:
                owner = body_starts.get((line, indent))
        else:
            owner = headers.get(line)
        if owner is not None:
            reasons.setdefault(owner, []).append(waiver.reason)
    return reasons


def scan_source(
    source: str | bytes,
    path: str | Path,
    cfg: dict,
) -> ScanResult:
    """扫描整个测试文件。"""
    result = ScanResult()
    display_path = str(path).replace("\r", r"\r").replace("\n", r"\n")
    try:
        if isinstance(source, bytes):
            encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
            source = source.decode(encoding)
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        tree = ast.parse(source, filename=str(path))
        functions = sorted(
            (node for node in ast.walk(tree) if isinstance(node, FUNCTIONS)),
            key=lambda node: node.lineno,
        )
        reasons_by_function = _waiver_reasons(source, functions, cfg["waiver_marker"])
    except (SyntaxError, UnicodeError, tokenize.TokenError) as error:
        line = getattr(error, "lineno", None) or 1
        result.violations.append(f"{display_path}:{line} <语法错误>")
        return result

    prefixes = tuple(prefix.lower() for prefix in cfg["name_prefixes"])
    keywords = [keyword.lower() for keyword in cfg["keywords"]]
    for func in functions:
        name = func.name.lower()
        if not name.startswith(prefixes) or not any(
            keyword in name for keyword in keywords
        ):
            continue
        result.cases += 1
        reasons = reasons_by_function.get(func.lineno, [])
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


def _git_commit(repo: Path, option: str, ref: str) -> str:
    return (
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
    )


def _git_sources(args: argparse.Namespace, cfg: dict):
    root = _git(args.repo, "定位仓库", "rev-parse", "--show-toplevel")
    repo = Path(os.fsdecode(root.removesuffix(b"\n")))
    if args.target is None:
        base = _git_commit(repo, "base", args.base)
        head = _git_commit(repo, "head", args.head)
    else:
        target = _git_commit(repo, "target", args.target)
        head = _git_commit(repo, "head", args.head)
        ancestors = (
            _git(
                repo,
                "确定目标与受检提交的共同祖先",
                "merge-base",
                "--all",
                target,
                head,
            )
            .decode("ascii")
            .split()
        )
        if not ancestors:
            raise ValueError("目标与受检提交没有共同祖先")
        if len(ancestors) > 1:
            raise ValueError("目标与受检提交有多个共同祖先")
        base = ancestors[0]
        print(
            f"GATE-11｜基准 target={args.target} merge-base={base[:8]} head={head[:8]}",
            file=sys.stderr,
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
        yield path, _git(repo, f"从 head 读取 {path}", "show", f"{head}:{path}")


def _worktree_sources(repo: Path, files: list[Path]):
    for file in files:
        path = repo / file
        relative = Path(os.path.relpath(path, repo)).as_posix()
        try:
            source = path.read_bytes()
        except OSError:
            raise ValueError(f"无法读取文件 {relative}") from None
        yield relative, source


class _Parser(argparse.ArgumentParser):
    def format_help(self) -> str:
        return __doc__ + "\n"

    def error(self, message: str) -> None:
        self.exit(2, "GATE-11｜命令行参数无效，请用 --help 查看用法\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(allow_abbrev=False)
    baseline = parser.add_mutually_exclusive_group()
    baseline.add_argument("--base", default="origin/main")
    baseline.add_argument("--target")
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
        for path, source in sources:
            result = scan_source(source, path, cfg)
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
