#!/usr/bin/env python3
"""刷新 backend-test-durations.json：取各片 JUnit，归到测试文件，算多轮逐文件中位数。

依据 CI-EFF-C3 的方案（PR #941 的 §3.1）与 DIRECTION 22:45 节的裁定。两个子命令：
  fetch  只读 GitHub API：选最近 N 轮全量成功、六片都成功的 main push 主 CI，把每轮的
         backend-pytest-shard<N>.xml 下载到 <out>/<run_id>/，并写下 run.json。
         加 --run-ids 就只取指定的几轮：复算一张已有的表时，按它 source 里的 run ID 取。
         令牌只从环境变量 GH_TOKEN 或 GITHUB_TOKEN 读，不打印、不落盘。
  build  不联网：读 <from>/<run_id>/ 里的 JUnit，归到测试文件，算逐文件中位数，写出
         scripts/ci/backend-test-durations.json（形状不变：seconds 与 source 两个键）。

解析、归属、选轮、中位数、拼表都是纯函数，离线可测；网络只在 fetch 里。只用标准库：
CI 的 selftest job 跑这些测试时只带 pyyaml 与 pytest。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path

from shard_backend_tests import DEFAULT_SECONDS, load_files

ROOT = Path(__file__).resolve().parents[2]
DURATIONS_PATH = ROOT / "scripts/ci/backend-test-durations.json"
MIN_RUNS = 5
DEFAULT_SHARDS = 6
ROUNDING = 3
WORKFLOW = "ci.yml"
BRANCH = "main"
API = "https://api.github.com"
JSON_LIMIT = 8 * 1024 * 1024
ZIP_LIMIT = 16 * 1024 * 1024
TIMEOUT_SECONDS = 60
LIST_LIMIT = 100  # 运行列表一页的上限；不翻页
TEST_DEFINITION = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)", re.M)
IDENTIFIER = re.compile(r"[0-9]+")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

Case = tuple[str, str, float]  # (classname, name, seconds)
Unattributed = tuple[str, str, float, tuple[str, ...]]  # (classname, name, seconds, candidates)


class TableError(ValueError):
    """输入不全或自相矛盾：带着是哪一轮、哪一片的说明退出。"""


def junit_name(shard: int) -> str:
    return f"backend-pytest-shard{shard}.xml"


def shard_job(shard: int) -> str:
    return f"backend-shard ({shard})"


def shard_artifact(shard: int) -> str:
    return f"backend-shard-{shard}"


# ---------------------------------------------------------------- 纯函数：解析与归属

def parse_junit(data: bytes | str) -> list[Case]:
    """读一份分片 JUnit，返回 (classname, name, 秒)。坏 XML、坏时长都报错。"""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise TableError(f"JUnit 无法解析：{error}") from None
    cases: list[Case] = []
    for element in root.iter("testcase"):
        try:
            seconds = float(element.get("time", "0") or 0)
        except ValueError:
            raise TableError(f"JUnit 用例时长不是数字：{element.get('name')!r}") from None
        if not 0 <= seconds < float("inf"):
            raise TableError(f"JUnit 用例时长为负或不是数：{element.get('name')!r}")
        cases.append((element.get("classname", ""), element.get("name", ""), seconds))
    return cases


def _by_suffix(files: Iterable[str]) -> dict[str, list[str]]:
    """模块别名 → 文件：backend.unit.test_x 对应 tests/backend/unit/test_x.py；
    test_x 对应任何目录下同名的。"""
    index: dict[str, list[str]] = {}
    for name in sorted(files):
        parts = name[:-3].split("/")
        for start in range(len(parts)):
            index.setdefault(".".join(parts[start:]), []).append(name)
    return index


def attribute(files: Iterable[str], test_names: dict[str, set[str]],
              cases: list[Case]) -> tuple[dict[str, float], list[Unattributed]]:
    """把一片的用例归到测试文件：先按模块别名，再按该片内唯一的测试函数名；归不了的单列，不猜。"""
    suffixes = _by_suffix(files)
    per_file: dict[str, float] = {}
    deferred: list[tuple[Case, list[str]]] = []
    for case in cases:
        classname, name, seconds = case
        candidates = suffixes.get(classname, []) if classname else []
        if len(candidates) == 1:
            per_file[candidates[0]] = per_file.get(candidates[0], 0.0) + seconds
            continue
        base = name.split("[")[0]
        if candidates:
            hits = [c for c in candidates if base in test_names.get(c, ())]
        else:
            hits = [f for f, names in test_names.items() if base in names]
        if len(hits) == 1:
            per_file[hits[0]] = per_file.get(hits[0], 0.0) + seconds
        else:
            deferred.append((case, hits))
    for _ in range(3):  # 一条延迟用例落定后，可能让另一条变得唯一
        pending: list[tuple[Case, list[str]]] = []
        for case, hits in deferred:
            inside = [c for c in hits if c in per_file]
            if len(inside) == 1:
                per_file[inside[0]] += case[2]
            else:
                pending.append((case, hits))
        deferred = pending
    return per_file, [(case[0], case[1], case[2], tuple(hits)) for case, hits in deferred]


def collect_test_names(root: Path, files: Iterable[str]) -> dict[str, set[str]]:
    """每个测试文件里的测试函数名，用来给没有模块别名的用例认主。"""
    names: dict[str, set[str]] = {}
    for name in sorted(files):
        try:
            source = (root / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        names[name] = set(TEST_DEFINITION.findall(source))
    return names


# ---------------------------------------------------------------- 纯函数：选轮、中位数、拼表

def select_runs(runs: list[dict], *, count: int, branch: str = BRANCH) -> list[dict]:
    """只留成功的 main push，新的在前，最多 count 轮。"""
    kept = [run for run in runs
            if run.get("event") == "push" and run.get("head_branch") == branch
            and run.get("status") == "completed" and run.get("conclusion") == "success"]
    kept.sort(key=lambda run: (run.get("created_at", ""), int(run.get("id", 0))), reverse=True)
    return kept[:count]


def medians(per_run: list[dict[str, float]]) -> dict[str, float]:
    """逐文件取各轮的中位数；一轮里没有这个文件就不计入，哪一轮都没有的文件不写。"""
    table: dict[str, float] = {}
    for name in sorted({name for run in per_run for name in run}):
        values = [run[name] for run in per_run if name in run]
        table[name] = round(statistics.median(values), ROUNDING)
    return table


def describe_source(runs: list[dict], shards: int, unattributed: list[Unattributed]) -> str:
    ids = ", ".join(str(run["id"]) for run in sorted(runs, key=lambda run: int(run["id"])))
    total = round(sum(item[2] for item in unattributed), ROUNDING)
    return (
        f"per-file median of pytest durations from {WORKFLOW} JUnit over {len(runs)} successful "
        f"{BRANCH} push runs with all {shards} backend-shard jobs successful (runs {ids}); "
        f"built by scripts/ci/shard_durations.py; JUnit times exclude job overhead; "
        f"{len(unattributed)} testcases ({total:g} s) could not be attributed and are excluded; "
        f"files without data keep the default {DEFAULT_SECONDS:g} s")


def build_table(per_run: list[dict[str, float]], runs: list[dict],
                unattributed: list[Unattributed], shards: int) -> dict:
    """拼出耗时表：键只有 seconds 与 source；同样的输入得到同样的字节。"""
    return {"seconds": medians(per_run), "source": describe_source(runs, shards, unattributed)}


def render(table: dict) -> bytes:
    return (json.dumps(table, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


# ---------------------------------------------------------------- build：读本地目录，不联网

def load_run(directory: Path, shards: int) -> tuple[dict, list[list[Case]]]:
    """读 <from>/<run_id>/：run.json 加恰好 shards 份不空的 JUnit，少一份都报错。"""
    meta_path = directory / "run.json"
    if not meta_path.is_file():
        raise TableError(f"{directory.name}：缺 run.json")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except ValueError:
        raise TableError(f"{directory.name}：run.json 不是 JSON") from None
    if not IDENTIFIER.fullmatch(str(meta.get("id", ""))) or str(meta["id"]) != directory.name:
        raise TableError(f"{directory.name}：run.json 的 id 与目录名不一致")
    cases: list[list[Case]] = []
    for shard in range(shards):
        path = directory / junit_name(shard)
        if not path.is_file():
            raise TableError(f"运行 {meta['id']}：缺片 {shard} 的 {junit_name(shard)}")
        parsed = parse_junit(path.read_bytes())
        if not parsed:
            raise TableError(f"运行 {meta['id']}：片 {shard} 的 JUnit 没有用例")
        cases.append(parsed)
    return meta, cases


def build(source: Path, *, shards: int, root: Path = ROOT) -> tuple[dict, list[str]]:
    """把 source 下的各轮合成一张表，并返回给人看的报告行。"""
    run_dirs = sorted((path for path in source.iterdir() if path.is_dir()),
                      key=lambda path: path.name)
    if len(run_dirs) < MIN_RUNS:
        raise TableError(f"只有 {len(run_dirs)} 轮，至少要 {MIN_RUNS} 轮（分片归档只保留 7 天）")
    files, _current = load_files(root)
    test_names = collect_test_names(root, files)
    per_run: list[dict[str, float]] = []
    metas: list[dict] = []
    unattributed: list[Unattributed] = []
    report: list[str] = []
    for directory in run_dirs:
        meta, shard_cases = load_run(directory, shards)
        merged: dict[str, float] = {}
        left_in_run = 0
        for cases in shard_cases:
            per_file, left = attribute(files, test_names, cases)
            unattributed.extend(left)
            left_in_run += len(left)
            for name, seconds in per_file.items():
                if name in merged:
                    raise TableError(f"运行 {meta['id']}：{name} 同时出现在两片里")
                merged[name] = seconds
        per_run.append(merged)
        metas.append(meta)
        report.append(
            f"运行 {meta['id']} {str(meta.get('head_sha', ''))[:8]} {meta.get('created_at', '')}："
            + " ".join(f"片{shard}={sum(case[2] for case in cases):.1f}s/{len(cases)}例"
                       for shard, cases in enumerate(shard_cases))
            + f"；归不了 {left_in_run} 条")
    table = build_table(per_run, metas, unattributed, shards)
    unknown = sorted(set(table["seconds"]) - files)
    if unknown:
        raise TableError(f"表里出现了规划器不认识的文件：{unknown[:3]}")
    report.insert(0, f"用了 {len(run_dirs)} 轮、{len(files)} 个测试文件："
                     f"{len(table['seconds'])} 个有权重，"
                     f"{len(files) - len(table['seconds'])} 个沿用默认 {DEFAULT_SECONDS:g} 秒。")
    if unattributed:
        unattributed_seconds = round(sum(item[2] for item in unattributed), 1)
        report.append(f"归不了的用例 {len(unattributed)} 条、共 {unattributed_seconds} 秒，"
                      "没有计入：")
        for classname, name, seconds, hits in unattributed[:5]:
            report.append(f"  {classname or '<空 classname>'} {name[:60]} {seconds}s "
                         f"候选 {list(hits)}")
        if len(unattributed) > 5:
            report.append(f"  ……另有 {len(unattributed) - 5} 条")
    return table, report


# ---------------------------------------------------------------- fetch：只读 GitHub API

class _DropTokenOnRedirect(urllib.request.HTTPRedirectHandler):
    """换主机时去掉 Authorization：归档的下载地址在对象存储上，令牌不该跟过去。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = super().redirect_request(req, fp, code, msg, headers, newurl)
        moved_host = (urllib.parse.urlsplit(newurl).netloc
                      != urllib.parse.urlsplit(req.full_url).netloc)
        if target is not None and moved_host:
            target.remove_header("Authorization")
        return target


def check_page(body: dict, items: list) -> None:
    """接口一页最多 100 条；多于一页就报错，不悄悄只读第一页。"""
    if int(body.get("total_count", len(items))) > len(items):
        raise TableError(f"结果超过一页（{body.get('total_count')} 条），这个工具不翻页")


def extract_junit(data: bytes, shard: int, run_id: str) -> bytes:
    """从分片归档里取出那一页 JUnit；成员不唯一或过大都报错。"""
    expected = junit_name(shard)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [info for info in archive.infolist()
                       if info.filename.replace("\\", "/").split("/")[-1] == expected]
            if len(members) != 1:
                raise TableError(f"运行 {run_id}：归档 {shard_artifact(shard)} 里 "
                                 f"{expected} 有 {len(members)} 份")
            if members[0].file_size > JSON_LIMIT:
                raise TableError(f"运行 {run_id}：{expected} 超过大小上限")
            return archive.read(members[0])
    except zipfile.BadZipFile:
        raise TableError(f"运行 {run_id}：归档 {shard_artifact(shard)} 不是 zip") from None


def api_reader(token: str, api: str, repo: str):
    if not api.startswith("https://"):
        raise TableError("接口地址必须是 https")
    if not REPOSITORY.fullmatch(repo):
        raise TableError(f"仓库名无效：{repo!r}")
    opener = urllib.request.build_opener(_DropTokenOnRedirect())
    headers = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}

    def get(path: str, *, binary: bool = False):
        if not path.startswith("/actions/"):
            raise TableError(f"只读 Actions 接口，拒绝 {path}")
        label = path.split("?")[0]
        limit = ZIP_LIMIT if binary else JSON_LIMIT
        request = urllib.request.Request(api + "/repos/" + repo + path, headers=headers)
        try:
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                data = response.read(limit + 1)
        except urllib.error.HTTPError as error:
            raise TableError(f"接口 {label} 返回 {error.code}") from None
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise TableError(f"接口 {label} 没取到：{type(error).__name__}") from None
        if len(data) > limit:
            raise TableError(f"接口 {label} 的响应超过大小上限")
        if binary:
            return data
        try:
            return json.loads(data)
        except ValueError:
            raise TableError(f"接口 {label} 返回的不是 JSON") from None

    return get


def collect_run(get, run: dict, out: Path, shards: int) -> str:
    """取一轮的各片 JUnit 并落盘。任何一步不满足都报 TableError；不写半截目录。"""
    run_id = str(run["id"])
    jobs = get(f"/actions/runs/{run_id}/jobs?per_page=100&filter=latest")
    check_page(jobs, jobs.get("jobs", []))
    conclusions = {job.get("name"): job.get("conclusion") for job in jobs.get("jobs", [])}
    for shard in range(shards):
        if conclusions.get(shard_job(shard)) != "success":
            raise TableError(f"运行 {run_id}：{shard_job(shard)} 没有成功")
    artifacts = get(f"/actions/runs/{run_id}/artifacts?per_page=100")
    check_page(artifacts, artifacts.get("artifacts", []))
    pages: dict[int, bytes] = {}
    artifact_ids: dict[str, int] = {}
    for shard in range(shards):
        found = [item for item in artifacts.get("artifacts", [])
                 if item.get("name") == shard_artifact(shard)]
        if len(found) != 1:
            raise TableError(f"运行 {run_id}：归档 {shard_artifact(shard)} 有 {len(found)} 份")
        if found[0].get("expired"):
            raise TableError(f"运行 {run_id}：归档 {shard_artifact(shard)} 已过期（只保留 7 天）")
        archive = get(f"/actions/artifacts/{found[0]['id']}/zip", binary=True)
        pages[shard] = extract_junit(archive, shard, run_id)
        artifact_ids[str(shard)] = int(found[0]["id"])
    target = out / run_id
    target.mkdir(parents=True, exist_ok=True)
    for shard, page in pages.items():
        (target / junit_name(shard)).write_bytes(page)
    (target / "run.json").write_text(json.dumps({
        "id": run_id, "head_sha": run.get("head_sha"), "created_at": run.get("created_at"),
        "event": run.get("event"), "head_branch": run.get("head_branch"),
        "run_attempt": run.get("run_attempt"), "artifact_ids": artifact_ids,
    }, sort_keys=True) + "\n", encoding="utf-8")
    when = str(run.get("head_sha", ""))[:8]
    return f"运行 {run_id} {when} {run.get('created_at', '')}：{shards} 片齐全"


def fetch(out: Path, *, count: int, shards: int, branch: str, repo: str | None,
          api: str = API, reader: Callable = api_reader,
          run_ids: Iterable[str] = ()) -> int:
    """取最近 count 轮完整的；哪一轮取不到或六片不齐，当场退出 1 并报是哪一轮，不跳过它凑数。

    方案 §3.1「失败要响」：接口失败、归档缺失、六片不齐都算这次取数失败，不悄悄少算一轮；
    取不够 count 轮也退出 1。
    给了 ``run_ids``（复算某张表时用）就只取这几轮，它们仍须在最近一页成功的 main push 里。
    ``reader`` 默认是真接口，离线单测用它换上假的。
    """
    wanted = [item.strip() for item in run_ids]
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("shard_durations: 缺令牌：在环境变量 GH_TOKEN 或 GITHUB_TOKEN 里给一个只读令牌",
              file=sys.stderr)
        return 2
    repo = repo or os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        print("shard_durations: 缺仓库名：用 --repo OWNER/NAME 或环境变量 GITHUB_REPOSITORY",
              file=sys.stderr)
        return 2
    get = reader(token, api, repo)
    try:
        # 运行列表只取最新的第一页（接口按创建时间倒序）：要的只是最近几轮，不翻页。
        query = f"branch={branch}&event=push&status=success&per_page=100"
        body = get(f"/actions/workflows/{WORKFLOW}/runs?{query}")
        listed = select_runs(body.get("workflow_runs", []), count=LIST_LIMIT, branch=branch)
        candidates = listed
        if wanted:
            by_id = {str(run["id"]): run for run in listed}
            missing = [run_id for run_id in wanted if run_id not in by_id]
            if missing:
                raise TableError(f"这几轮不在最近 {LIST_LIMIT} 轮成功的 {branch} push 里："
                                 f"{', '.join(missing)}")
            candidates = [by_id[run_id] for run_id in wanted]
            count = len(wanted)
    except TableError as error:
        print(f"shard_durations: {error}", file=sys.stderr)
        return 1
    done: list[str] = []
    for run in candidates:
        try:
            done.append(collect_run(get, run, out, shards))
        except TableError as error:
            for line in done:
                print(line)
            print(f"shard_durations: {error}", file=sys.stderr)
            print("shard_durations: 这一轮没取全，这次取数失败；不拿其余的轮凑数，修好后重取",
                  file=sys.stderr)
            return 1
        if len(done) >= count:
            break
    for line in done:
        print(line)
    if len(done) < count:
        print(f"shard_durations: 只取到 {len(done)} 轮，要 {count} 轮", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- 命令行

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    take = commands.add_parser("fetch", help="只读 GitHub API，把各轮的各片 JUnit 下载到一个目录")
    take.add_argument("--out", required=True, type=Path)
    take.add_argument("--runs", type=int, default=MIN_RUNS)
    take.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
    take.add_argument("--branch", default=BRANCH)
    take.add_argument("--repo")
    take.add_argument("--api", default=API)
    take.add_argument("--run-ids", default="",
                      help="只用这几轮（逗号分隔的 run ID），默认取最近的；复算某张表时用")
    make = commands.add_parser("build", help="不联网，把下载好的各轮合成耗时表")
    make.add_argument("--from", dest="source", required=True, type=Path)
    make.add_argument("--output", type=Path, default=DURATIONS_PATH)
    make.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
    make.add_argument("--root", type=Path, default=ROOT)
    make.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.shards < 1:
        parser.error("--shards 至少是 1")
    if args.command == "fetch":
        if args.runs < MIN_RUNS:
            parser.error(f"--runs 至少是 {MIN_RUNS}")
        named = [part.strip() for part in args.run_ids.split(",") if part.strip()]
        if named and (len(set(named)) != len(named)
                      or any(not IDENTIFIER.fullmatch(item) for item in named)):
            parser.error("--run-ids 要是互不重复的 run ID")
        if named and len(named) < MIN_RUNS:
            parser.error(f"--run-ids 至少给 {MIN_RUNS} 轮")
        return fetch(args.out, count=args.runs, shards=args.shards, branch=args.branch,
                     repo=args.repo, api=args.api, run_ids=named)
    try:
        table, report = build(args.source, shards=args.shards, root=args.root)
    except TableError as error:
        print(f"shard_durations: {error}", file=sys.stderr)
        return 1
    for line in report:
        print(line)
    data = render(table)
    if not args.dry_run:
        args.output.write_bytes(data)
        print(f"写入 {args.output}：{len(data)} 字节")
    return 0


if __name__ == "__main__":
    sys.exit(main())
