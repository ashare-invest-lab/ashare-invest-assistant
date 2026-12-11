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
from dataclasses import dataclass, field
from pathlib import PurePosixPath

FICTIONAL = {str(n) for n in range(999991, 999996)}
MARKET_CODE = re.compile(r"(?<![A-Za-z0-9_#])(?:([0-9]{6})\.(?:sh|sz|bj)|(?:sh|sz|bj)([0-9]{6}))(?![A-Za-z0-9_])", re.I)
FIELD = (
    r"(?<!\w)[\"']?(?:security_code|sec_code|ts_code|ticker|tickers|symbols?|codes?)[\"']?"
    r"\s*(?::\s*(?:str|list\[str\]|string(?:\[\])?)\s*=|[:=])\s*"
)
FIELD_VALUE = re.compile(FIELD + r"""(?P<value>["'][0-9]{6}["']|[\[(][^\])]*(?:[\])]|\Z))""", re.I)
QUOTED = re.compile(r"""["'](?P<code>[0-9]{6})["']""")
ALLOW = re.compile(
    r"(?:#|//)\s*real-code-allow:\s*(\S+)\s+理由\s*=\s*(\S(?:.*\S)?)\s*$",
    re.I,
)
LINE_PART = re.compile(
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`|(?P<comment>(?:#|//).*)"""
)
PLACEHOLDER = re.compile(r"\b(?:TODO|TBD)\b|待补", re.I)
NEGATIVE = re.compile(
    r"pytest\.raises\s*\(|\bassertRaises\s*\(|\bassert_not_called\s*\(|"
    r"\bcall_count\s*==\s*0\b|"
    r"(?:\bdef\s+test_|\b(?:it|test)\s*\(\s*[\"'])(?:[^\n]*?)"
    r"(?:negative|reject|refus|forbid|denied|invalid|missing|fail|never|no_call|"
    r"not_call|zero_call|blocks?|拒绝|拦截|禁止|失败)",
    re.I,
)
HUNK = re.compile(r"^@@ -[0-9]+(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(.*)$")


@dataclass
class Scan:
    violations: list[str] = field(default_factory=list)
    real_code: bool = False
    negative: bool = False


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


def line_comment(line: str) -> str:
    return next((part["comment"] for part in LINE_PART.finditer(line) if part["comment"]), "")


def allowance(comment: str) -> re.Match[str] | None:
    marker = ALLOW.fullmatch(comment)
    return marker if marker and not PLACEHOLDER.search(marker[2]) else None


def scan_hunk(path: str, header: str, rows: list[tuple[int, str, bool]], report: Scan) -> None:
    if not any(added for _, _, added in rows):
        return
    if NEGATIVE.search(header) or any(NEGATIVE.search(line) for _, line, _ in rows):
        report.negative = True
    text = "\n".join(line for _, line, _ in rows)
    starts = []
    offset = 0
    for _, line, _ in rows:
        starts.append(offset)
        offset += len(line) + 1
    codes = [(m.start(), m[1] or m[2]) for m in MARKET_CODE.finditer(text)]
    codes.extend(
        (value.start("value") + m.start("code"), m["code"])
        for value in FIELD_VALUE.finditer(text) for m in QUOTED.finditer(value["value"])
    )
    for index, code in sorted({(bisect.bisect_right(starts, pos) - 1, code) for pos, code in codes}):
        line_no, line, added = rows[index]
        if not added or code in FICTIONAL:
            continue
        report.real_code = True
        marker = allowance(line_comment(line))
        if marker is None or security_number(marker[1]) != code:
            report.violations.append(f"{path}:{line_no} 测试证券代码超出虚构范围，缺逐行例外或理由")
    for line_no, line, added in rows:
        comment = line_comment(line) if added else ""
        if re.match(r"(?:#|//)\s*real-code-allow:", comment, re.I):
            report.real_code = True
            marker = allowance(comment)
            if marker is None or security_number(marker[1]) is None:
                report.violations.append(f"{path}:{line_no} 真实代码例外缺有效代码或理由")


def scan_patch(path: str, patch: str, report: Scan) -> tuple[int, int]:
    rows: list[tuple[int, str, bool]] = []
    added = removed = old_left = new_left = line_no = 0
    header = ""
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
                scan_hunk(path, header, rows, report)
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


def precheck(body: str, *, negative: bool, real_code: bool) -> dict:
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
            wrong = re.findall(r"会让它失败的错误实现\s*[:：]([^\n]+)", value)
            has_wrong = any(usable(part) for part in wrong)
            no_negative = re.search(r"(?:无新增负例|docs-only)\s*[:：]([^\n]+)", value, re.I)
            if not has_wrong and (negative or not no_negative or not usable(no_negative[1])):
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
            print(json.dumps(precheck(data["body"], negative=data["negative"], real_code=data["real_code"]), ensure_ascii=False))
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
