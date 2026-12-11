#!/usr/bin/env python3
"""Check introduced security codes in test and fixture diffs.

Local mode compares the current PR head to its unique merge base. Merge queue
mode consumes the paginated GitHub PR-files response on stdin and emits JSON.
Both paths use the same code, exception and negative-test rules.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath

FICTIONAL = {str(n) for n in range(999991, 999996)}
MARKET_CODE = re.compile(r"(?<![A-Za-z0-9_#])(?:([0-9]{6})\.(?:sh|sz|bj)|(?:sh|sz|bj)([0-9]{6}))(?![A-Za-z0-9_])", re.I)
TOKEN = re.compile(
    r"""(?P<comment>\#[^\n]*|//[^\n]*|/\*[\s\S]*?\*/)"""
    r"""|(?P<string>'''(?:\\.|(?!''')[\s\S])*'''|\"\"\"(?:\\.|(?!\"\"\")[\s\S])*\"\"\""""
    r"""|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`)"""
    r"""|(?P<name>[A-Za-z_$][\w$]*)|(?P<number>[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9]+)?)"""
    r"""|(?P<punct>===|==|=>|[^\s])"""
)
CODE_FIELDS = {"code", "sec", "stock", "ticker", "symbol", "dm", "instrument"}
TIME_FIELDS = {"date", "datetime", "time", "stamp", "timestamp", "hhmmss", "yymmdd"}
DELIMITERS = {"(": ")", "[": "]", "{": "}"}
HEX_ESCAPE = re.compile(r"\\(?:\\|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2}))")
ALLOW = re.compile(
    r"(?:#|//)\s*real-code-allow:\s*(\S+)\s+理由\s*=\s*(\S(?:.*\S)?)\s*$",
    re.I,
)
PLACEHOLDER = re.compile(r"\b(?:TODO|TBD)\b|待补", re.I)
NEGATIVE_TITLE = re.compile(
    r"negative|reject|refus|forbid|denied|invalid|missing|fail|never|no_call|"
    r"not_call|zero_call|blocks?|拒绝|拦截|禁止|失败",
    re.I,
)
NEGATIVE_ASSERTION = re.compile(
    r"\bpytest\s*\.\s*raises\s*\(|\b(?:assertRaises(?:Regex)?|assert_not_called)\s*\(|"
    r"\bcall_count\s*(?:==|<=|is)\s*0\b|\b0\s*(?:==|>=|is)\s*[\w.]+\s*\.\s*call_count\b|"
    r"\bassert\s+not\s+[\w.]+\s*\.\s*called\b|"
    r"\.\s*called\s*(?:is|==)\s*False\b|"
    r"\bassert\s+not\s+(?:[\w.]+\.)?(?:calls|call_args_list)\b|"
    r"\b(?:calls|call_args_list)\s*==\s*\[\s*\]|"
    r"\blen\s*\(\s*[\w.]*\b(?:calls|call_args_list)\s*\)\s*==\s*0\b|"
    r"\.\s*(?:toThrow\w*\s*\(|rejects\b|not\s*\.\s*toHaveBeenCalled\s*\(|"
    r"toHaveBeenCalledTimes\s*\(\s*0\s*\))"
)
PY_FUNCTION = re.compile(r"(?m)^([ \t]*)(?:async\s+)?def\s+(\w+)\s*\(")
PY_CLASS = re.compile(r"(?m)^([ \t]*)class\s+(\w+)\b")
FRONTEND = {".ts", ".tsx", ".js", ".jsx", ".mts", ".mjs", ".cts", ".cjs", ".vue"}
HUNK = re.compile(r"^@@ -[0-9]+(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(.*)$")


@dataclass
class Scan:
    violations: list[str] = field(default_factory=list)
    real_code: bool = False
    negative_count: int = 0


@dataclass(frozen=True)
class TestCase:
    start: int
    end: int
    identity: str
    negative_title: bool


DiffRow = tuple[int, str, bool]


def test_path(name: str) -> bool:
    path = PurePosixPath(name)
    parts = path.parts
    if not parts or path.is_absolute() or ".." in parts:
        return False
    return (
        parts[0] == "tests"
        or parts[:3] == ("scripts", "ci", "tests")
        or (parts[0] == "src" and ("tests" in parts[1:-1] or "selfchecks" in parts[1:-1]))
        or (parts[:2] == ("src", "frontend") and re.search(r"\.(test|spec)\.", path.name) is not None)
    )


def security_number(token: str) -> str | None:
    market = MARKET_CODE.fullmatch(token)
    if market:
        return market[1] or market[2]
    return token if re.fullmatch(r"[0-9]{6}", token) else None


def allowance(comment: str) -> re.Match[str] | None:
    marker = ALLOW.fullmatch(comment)
    return marker if marker and not PLACEHOLDER.search(marker[2]) else None


def literal(token: re.Match[str]) -> str:
    value = token[0]
    width = 3 if value[0] in ("'", '"') and value.startswith(value[0] * 3) else 1
    return value[width:-width]


def field_words(name: str) -> set[str]:
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", name)
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return {word.removesuffix("s") for word in re.findall(r"[a-z]+", name.lower())}


def non_security_number(code: str, fields: set[str]) -> bool:
    if fields & CODE_FIELDS:
        return False
    if "port" in fields:
        return True
    if code in {"100644", "100755"}:
        return True
    if fields & TIME_FIELDS:
        for form in ("%y%m%d", "%H%M%S"):
            try:
                parsed = datetime.strptime(code, form)
            except ValueError:
                continue
            if parsed.strftime(form) == code:
                return True
    return False


def token_pairs(tokens: list[re.Match[str]]) -> dict[int, int]:
    pairs = {}
    stack = []
    for i, token in enumerate(tokens):
        value = token[0]
        if value in DELIMITERS:
            stack.append((i, DELIMITERS[value]))
        elif stack and value == stack[-1][1]:
            start, _ = stack.pop()
            pairs[start] = i
    return pairs


def bound_fields(tokens: list[re.Match[str]], pairs: dict[int, int], text: str) -> Iterator[set[str]]:
    # An enclosing value keeps its field through nested collections and child keys.
    stack: list[tuple[str, set[str]]] = []
    pending: set[str] = set()
    closing = {end: start for start, end in pairs.items()}
    for i, token in enumerate(tokens):
        value = token[0]
        previous = tokens[i - 1] if i else None
        if (previous and "\n" in text[previous.end():token.start()] and not stack
                and previous[0] not in {"=", ":", "==", "==="}):
            pending = set()
        if value in {"=", ":", "==", "==="} and previous:
            key = previous
            if previous[0] == "]" and i - 1 in closing:
                opener = closing[i - 1]
                if value == "=" and opener >= 3 and tokens[opener - 2][0] == ":":
                    key = tokens[opener - 3]  # codes: list[int] = ...
                elif opener == i - 3:
                    key = tokens[i - 2]  # row["security_code"] == ...
            if key.lastgroup in ("name", "string"):
                fields = field_words(literal(key) if key.lastgroup == "string" else key[0])
                # Retain the field name across a typed assignment.
                if value != "=" or not pending & CODE_FIELDS or fields & CODE_FIELDS:
                    pending = fields
        inherited = stack[-1][1] if stack else set()
        yield inherited | pending
        if value in DELIMITERS:
            stack.append((DELIMITERS[value], inherited | pending))
            pending = set()
        elif stack and value == stack[-1][0]:
            stack.pop()
            pending = set()
        elif value in {",", ";"}:
            pending = set()


def introduced_codes(
    text: str, tokens: list[re.Match[str]], pairs: dict[int, int]
) -> Iterator[tuple[int, str]]:
    for market in MARKET_CODE.finditer(text):
        yield market.start(), market[1] or market[2]

    fields_by_token = list(bound_fields(tokens, pairs, text))
    for token, fields in zip(tokens, fields_by_token, strict=True):
        if token.lastgroup == "string":
            value = HEX_ESCAPE.sub(
                lambda m: chr(int(m[1] or m[2], 16)) if m[1] or m[2] else m[0], literal(token)
            )
            code = security_number(value)
            if code and (value != code or not non_security_number(code, fields)):
                yield token.start(), code
        elif token.lastgroup == "number" and fields & CODE_FIELDS:
            value = token[0].replace("_", "")
            if re.fullmatch(r"[0-9]{6}", value):
                yield token.start(), value

    i = 0
    while i < len(tokens):
        if tokens[i].lastgroup != "string":
            i += 1
            continue
        end = i + 1
        parts = [i]
        while end < len(tokens):
            if tokens[end][0] == "+" and end + 1 < len(tokens) and tokens[end + 1].lastgroup == "string":
                end += 1
            elif "\n" in text[tokens[parts[-1]].end():tokens[end].start()]:
                break
            if tokens[end].lastgroup != "string":
                break
            parts.append(end)
            end += 1
        if len(parts) > 1:
            code = security_number("".join(literal(tokens[index]) for index in parts))
            if code and not non_security_number(code, fields_by_token[i]):
                for index in parts:
                    yield tokens[index].start(), code
        i = end


def python_cases(
    source: str, header: str, file_line: int, identities: dict[str, str]
) -> Iterator[TestCase]:
    declarations = sorted([*PY_FUNCTION.finditer(source), *PY_CLASS.finditer(source)], key=lambda m: m.start())
    prefix = PY_FUNCTION.match(header.strip())
    if prefix and prefix[2].startswith("test_") and (not declarations or declarations[0].start()):
        name = prefix[2]
        end = next((m.start() for m in declarations if len(m[1]) <= len(prefix[1])), len(source))
        yield TestCase(0, end, identities.setdefault(name, name), bool(NEGATIVE_TITLE.search(name)))
    for index, decl in enumerate(declarations):
        indent, name = decl.groups()
        if not decl[0].lstrip().startswith(("def ", "async ")) or not name.startswith("test"):
            continue
        identity = f"{name}:{file_line + source.count(chr(10), 0, decl.start())}"
        identities[name] = identity
        end = next((m.start() for m in declarations[index + 1:] if len(m[1]) <= len(indent)), len(source))
        yield TestCase(decl.start(), end, identity, bool(NEGATIVE_TITLE.search(name)))


def frontend_cases(
    tokens: list[re.Match[str]], pairs: dict[int, int], source: str, file_line: int
) -> Iterator[TestCase]:
    for i, token in enumerate(tokens):
        if token[0] not in {"test", "it"} or (i and tokens[i - 1][0] == "."):
            continue
        j = i + 1
        fails = False
        while j + 1 < len(tokens) and tokens[j][0] == ".":
            modifier = tokens[j + 1][0]
            if modifier not in {"each", "fails", "failing", "only", "skip", "concurrent", "serial"}:
                break
            j += 2
            fails |= modifier in {"fails", "failing"}
            if modifier == "each" and j < len(tokens):
                if tokens[j][0] == "(":
                    j = pairs.get(j, len(tokens)) + 1
                elif tokens[j].lastgroup == "string" and tokens[j][0].startswith("`"):
                    j += 1
        if j + 1 >= len(tokens) or tokens[j][0] != "(":
            continue
        title = literal(tokens[j + 1]) if tokens[j + 1].lastgroup == "string" else ""
        last = pairs.get(j)
        end = tokens[last].end() if last is not None else len(source)
        line = file_line + source.count("\n", 0, token.start())
        column = token.start() - source.rfind("\n", 0, token.start())
        yield TestCase(token.start(), end, f"{line}:{column}", fails or bool(NEGATIVE_TITLE.search(title)))


def negative_cases(
    path: str, header: str, text: str, lexemes: list[re.Match[str]], tokens: list[re.Match[str]],
    pairs: dict[int, int], rows: list[DiffRow], starts: list[int], identities: dict[str, str],
) -> set[str]:
    suffix = PurePosixPath(path).suffix
    if suffix not in FRONTEND | {".py"}:
        return set()
    source_parts = []
    offset = 0
    for token in lexemes:
        if token.lastgroup in {"comment", "string"}:
            source_parts.extend((text[offset:token.start()], re.sub(r"[^\n]", " ", token[0])))
            offset = token.end()
    source_parts.append(text[offset:])
    source = "".join(source_parts)
    first_line = rows[0][0]
    cases = (
        list(python_cases(source, header, first_line, identities))
        if suffix == ".py"
        else list(frontend_cases(tokens, pairs, source, first_line))
    )
    additions = [pos for pos, (_, _, added) in zip(starts, rows, strict=True) if added]

    def changed(start: int, end: int) -> bool:
        first = starts[bisect.bisect_right(starts, start) - 1]
        index = bisect.bisect_left(additions, first)
        return index < len(additions) and additions[index] < end

    found = {case.identity for case in cases if case.negative_title and changed(case.start, case.end)}
    for match in NEGATIVE_ASSERTION.finditer(source):
        if changed(match.start(), match.end()):
            case = next((item for item in reversed(cases) if item.start <= match.start() < item.end), None)
            found.add(case.identity if case else f"hunk:{first_line}")
    return found


def scan_hunk(
    path: str, header: str, rows: list[DiffRow], report: Scan,
    negatives: set[str], identities: dict[str, str],
) -> None:
    if not any(added for _, _, added in rows):
        return
    text = "\n".join(line for _, line, _ in rows)
    starts = []
    offset = 0
    for _, line, _ in rows:
        starts.append(offset)
        offset += len(line) + 1
    lexemes = list(TOKEN.finditer(text))
    tokens = [token for token in lexemes if token.lastgroup != "comment"]
    pairs = token_pairs(tokens)
    negatives.update(negative_cases(path, header, text, lexemes, tokens, pairs, rows, starts, identities))

    def row_index(position: int) -> int:
        return bisect.bisect_right(starts, position) - 1

    comments = {row_index(token.start()): token[0] for token in lexemes if token.lastgroup == "comment"}
    codes = {(row_index(pos), code) for pos, code in introduced_codes(text, tokens, pairs)}
    for index, code in sorted(codes):
        line_no, _, added = rows[index]
        if not added or code in FICTIONAL:
            continue
        report.real_code = True
        marker = allowance(comments.get(index, ""))
        if marker is None or security_number(marker[1]) != code:
            report.violations.append(f"{path}:{line_no} 测试证券代码超出虚构范围，缺逐行例外或理由")
    for index, comment in comments.items():
        line_no, _, added = rows[index]
        if added and re.match(r"(?:#|//)\s*real-code-allow:", comment, re.I):
            report.real_code = True
            marker = allowance(comment)
            if marker is None or security_number(marker[1]) is None:
                report.violations.append(f"{path}:{line_no} 真实代码例外缺有效代码或理由")


def scan_patch(path: str, patch: str, report: Scan) -> tuple[int, int]:
    rows: list[DiffRow] = []
    added = removed = old_left = new_left = line_no = 0
    header = ""
    negatives: set[str] = set()
    identities: dict[str, str] = {}
    for line in patch.splitlines():
        if line.startswith("\\ No newline at end of file"):
            continue
        if old_left or new_left:
            if line.startswith("+"):
                rows.append((line_no, line[1:], True))
                added += 1
            elif line.startswith("-"):
                removed += 1
            elif line.startswith(" "):
                rows.append((line_no, line[1:], False))
            else:
                raise ValueError(f"{path} 的差异块不完整")
            if not line.startswith("+"):
                old_left -= 1
            if not line.startswith("-"):
                new_left -= 1
                line_no += 1
            if min(old_left, new_left) < 0:
                raise ValueError(f"{path} 的差异块计数无效")
            if old_left == new_left == 0:
                scan_hunk(path, header, rows, report, negatives, identities)
                rows = []
        elif match := HUNK.fullmatch(line):
            old_left = int(match[1] if match[1] is not None else 1)
            line_no = int(match[2])
            new_left = int(match[3] if match[3] is not None else 1)
            header = match[4]
        elif line.startswith("@@"):
            raise ValueError(f"{path} 的差异块标题无效")
    if old_left or new_left:
        raise ValueError(f"{path} 的差异块被截断")
    report.negative_count += len(negatives)
    return added, removed


def scan_github(pages: object, expected: int) -> Scan:
    if not isinstance(pages, list) or not pages or not all(isinstance(p, list) for p in pages):
        raise ValueError("PR 改动文件分页无效")
    files = [row for page in pages for row in page]
    if (
        len(files) != expected
        or not all(isinstance(r, dict) and isinstance(r.get("filename"), str) for r in files)
        or len({r["filename"] for r in files}) != expected
    ):
        raise ValueError("PR 改动文件清单不完整或重复")
    report = Scan()
    for row in files:
        path = row["filename"]
        if not test_path(path) or row.get("status") == "removed":
            continue
        if row.get("status") == "renamed" and not test_path(row.get("previous_filename", "")):
            raise ValueError(f"{path} 从测试范围外移入，缺完整可扫描内容")
        patch = row.get("patch")
        if not isinstance(patch, str):
            if row.get("status") in {"renamed", "changed"} and row.get("changes") == 0:
                continue
            raise ValueError(f"{path} 缺少可扫描的文本差异")
        if scan_patch(path, patch, report) != (row.get("additions"), row.get("deletions")):
            raise ValueError(f"{path} 的差异行数与 GitHub 不符")
    return report


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8")


def scan_local(target: str, head: str) -> Scan:
    target = git("rev-parse", "--verify", "--end-of-options", target + "^{commit}").strip()
    head = git("rev-parse", "--verify", "--end-of-options", head + "^{commit}").strip()
    bases = git("merge-base", "--all", target, head).splitlines()
    if len(bases) != 1:
        raise ValueError("base 与 head 须有唯一共同祖先")
    args = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", bases[0], head)
    paths = git(*args, "--name-only", "-z", "--diff-filter=AMT").split("\0")
    report = Scan()
    for path in filter(test_path, paths):
        patch = git(*args, "--unified=3", "--", path)
        if re.search(r"^(?:Binary files |GIT binary patch)", patch, re.M):
            raise ValueError(f"{path} 缺少可扫描的文本差异")
        scan_patch(path, patch, report)
    return report


def content_lines(body: str) -> list[str]:
    lines = []
    fence = ""
    body = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S)
    for line in body.splitlines():
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if match:
            delimiter = match[1]
            if not fence:
                fence = delimiter
            elif delimiter.startswith(fence):
                fence = ""
            continue
        if not fence and not line.lstrip().startswith(">"):
            lines.append(line)
    return lines


def precheck(body: str, *, negative_count: int, real_code: bool) -> dict:
    if type(negative_count) is not int or negative_count < 0:
        raise ValueError("新增负例计数无效")
    lines = content_lines(body)
    text = "\n".join(lines)
    reasons = []
    real_code_reason = ""
    def usable(value: str) -> bool:
        return bool(value.strip() and not PLACEHOLDER.search(value))

    seats = re.findall(r"^\s*作者席位\s*[:：]\s*(ai\.[0-7])\s*$", text, re.M)
    if not seats and not re.search(r"^\s*作者席位\s*[:：]", text, re.M):
        first = next((line for line in lines if line.strip() and not line.startswith("CI 门禁")), "")
        seats = re.findall(r"^\s*(ai\.[0-7])\s*[｜|]", first)
    seat = seats[0] if len(seats) == 1 else None
    if seat is None:
        reasons.append("作者席位缺失或不唯一")
    target = re.findall(r"^\s*服务主线目标\s*[:：]([^\n]*)$", text, re.M)
    if len(target) != 1 or not usable(target[0]):
        reasons.append("缺少服务主线目标")
    if real_code:
        matches = re.findall(r"^\s*真实代码理由\s*[:：]([^\n]*)$", text, re.M)
        if len(matches) == 1 and usable(matches[0]):
            real_code_reason = matches[0].strip()
        else:
            reasons.append("测试代码有真实代码例外，缺 PR 真实代码理由")
    headings = [
        i for i, line in enumerate(lines)
        if re.fullmatch(r"\s*(?:#{1,6}\s+PRECHECK(?:\s*逐项回执)?|PRECHECK\s*逐项回执)\s*[:：]?\s*", line, re.I)
    ]
    receipts: dict[str, list[str]] = {}
    if len(headings) == 1:
        current = None
        for line in lines[headings[0] + 1:]:
            if re.match(r"^\s*#{1,6}\s", line):
                break
            item = re.match(r"^\s*(?:[-*]\s+)?(3a|[1-7])[.)、:：]\s*(.*)$", line, re.I)
            if item:
                current = item[1].lower()
                if current in receipts:
                    reasons.append(f"PRECHECK {current} 重复")
                receipts[current] = [item[2]]
            elif current:
                receipts[current].append(line.strip())
    else:
        reasons.append("缺唯一 PRECHECK 区块")
    for key in ("1", "2", "3", "3a", "4", "5", "6", "7"):
        value = "\n".join(receipts.get(key, [])).strip()
        if not usable(value):
            reasons.append(f"PRECHECK {key} 缺失、为空或仍有占位")
        elif key == "3a":
            wrong = re.findall(r"(?m)^.*?会让它失败的错误实现[ \t]*[:：][ \t]*([^\n]+)", value)
            explanations = {part.strip(" *\t") for part in wrong if usable(part.strip(" *\t"))}
            no_negative = re.search(
                r"(?im)^(?:[-*][ \t]+)?(?:\*\*)?(?:无新增负例|docs-only)[ \t]*[:：]([^\n]+)", value
            )
            if negative_count and (len(explanations) < negative_count or no_negative):
                reasons.append(f"PRECHECK 3a 识别 {negative_count} 条新增或改动负例，须逐条说明错误实现")
            elif not negative_count and not explanations and (not no_negative or not usable(no_negative[1])):
                reasons.append("PRECHECK 3a 缺“会让它失败的错误实现”或不适用理由")
    return {"author_seat": seat, "violations": reasons, "real_code_reason": real_code_reason}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="origin/main")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--github-files", type=int, metavar="COUNT")
    parser.add_argument("--precheck", action="store_true", help="检查 stdin 中的 PR 正文和扫描标志")
    args = parser.parse_args()
    try:
        if args.precheck:
            data = json.load(sys.stdin)
            result = precheck(data["body"], negative_count=data["negative_count"], real_code=data["real_code"])
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.github_files is not None:
            report = scan_github(json.load(sys.stdin), args.github_files)
            print(json.dumps(vars(report), ensure_ascii=False))
            return 0
        report = scan_local(args.target, args.head)
    except (TypeError, KeyError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"测试代码扫描失败：{exc}", file=sys.stderr)
        return 2
    for message in report.violations:
        print(message, file=sys.stderr)
    print("测试代码扫描：" + ("拒绝" if report.violations else "通过"))
    return int(bool(report.violations))


if __name__ == "__main__":
    sys.exit(main())
