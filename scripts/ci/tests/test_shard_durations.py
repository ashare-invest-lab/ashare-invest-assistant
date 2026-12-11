from __future__ import annotations

import io
import json
import re
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
import shard_backend_tests
import shard_durations as durations

ALPHA = "tests/backend/unit/test_alpha.py"
BETA = "tests/backend/api_app/test_beta.py"
GAMMA = "src/backend/tests/test_gamma.py"
FILES = [ALPHA, BETA, GAMMA]
NAMES = {ALPHA: {"test_a1", "test_shared"}, BETA: {"test_b1", "test_shared"}, GAMMA: {"test_c1"}}
SOURCES = {
    ALPHA: "def test_a1():\n    pass\n\n\ndef test_shared():\n    pass\n",
    BETA: "def test_b1():\n    pass\n\n\ndef test_shared():\n    pass\n",
    GAMMA: "async def test_c1():\n    pass\n",
}
# 六片各有一个只在自己那片出现的小文件，好让每一片都不空。
FILLERS = [f"tests/backend/unit/test_s{shard}.py" for shard in range(6)]
FILLER_SOURCES = {name: f"def test_s{shard}():\n    pass\n" for shard, name in enumerate(FILLERS)}
REPO_FILES = FILES + FILLERS
REPO_SOURCES = {**SOURCES, **FILLER_SOURCES}
# 一个合成的假凭证：只是占位，单测里不拿它换任何东西。
BEARER = "synthetic-test-only"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """单测一律不联网：谁碰网络谁失败。"""
    def blocked(*args, **kwargs):
        raise AssertionError("单元测试碰了网络")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", blocked)
    monkeypatch.setattr(urllib.request, "urlopen", blocked)


def junit(*cases: tuple[str, str, float]) -> bytes:
    body = "".join(f'<testcase classname="{c}" name="{n}" time="{t}"/>' for c, n, t in cases)
    head = f'<testsuites><testsuite name="pytest tests" tests="{len(cases)}">'
    return (head + body + "</testsuite></testsuites>").encode()


def run_dir(base: Path, run_id: str, shards: list[list[tuple[str, str, float]]]) -> Path:
    target = base / run_id
    target.mkdir(parents=True)
    for shard, cases in enumerate(shards):
        (target / durations.junit_name(shard)).write_bytes(junit(*cases))
    (target / "run.json").write_text(json.dumps({
        "id": run_id, "head_sha": "ab12cd34" * 5, "created_at": "2026-12-10T20:00:00Z",
        "event": "push", "head_branch": "main"}), encoding="utf-8")
    return target


def write_repo(root: Path) -> Path:
    (root / "scripts/ci").mkdir(parents=True)
    (root / "scripts/ci/backend-test-durations.json").write_text('{"seconds": {}}',
                                                                encoding="utf-8")
    (root / "tests").mkdir()
    entries = "".join(f'  - {json.dumps({"file": name, "group": "parallel"})}\n'
                      for name in REPO_FILES)
    (root / "tests/ci-groups.yaml").write_text("version: 1\ntests:\n" + entries, encoding="utf-8")
    for name, source in REPO_SOURCES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(source, encoding="utf-8")
    return root


def zip_of(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


# ---------------------------------------------------------------- 解析与归属

def test_parse_junit_reads_classname_name_and_seconds():
    cases = durations.parse_junit(junit(("backend.unit.test_alpha", "test_a1", 1.25),
                                        ("", "test_b1[x]", 0)))
    assert cases == [("backend.unit.test_alpha", "test_a1", 1.25), ("", "test_b1[x]", 0.0)]


@pytest.mark.parametrize("data", [
    b"<testsuites><testsuite>",
    b'<t><testcase name="a" time="x"/></t>',
    b'<t><testcase name="a" time="-1"/></t>',
    b'<t><testcase name="a" time="nan"/></t>',
])
def test_parse_junit_rejects_broken_input(data):
    with pytest.raises(durations.TableError):
        durations.parse_junit(data)


def test_attribute_resolves_a_module_alias_to_exactly_one_file():
    per_file, left = durations.attribute(FILES, NAMES,
                                         [("backend.unit.test_alpha", "test_a1", 2.0)])
    assert per_file == {ALPHA: 2.0} and left == []


def test_attribute_uses_the_unique_function_name_for_a_bare_alias():
    per_file, left = durations.attribute(FILES, NAMES, [("", "test_c1", 3.5)])
    assert per_file == {GAMMA: 3.5} and left == []


def test_attribute_reports_what_it_cannot_assign_with_its_candidates():
    cases = [("", "test_unknown", 0.5), ("tests.test_alpha", "test_x", 0.25)]
    per_file, left = durations.attribute(FILES, NAMES, cases)
    assert per_file == {}
    assert [(item[1], item[2], item[3]) for item in left] == [
        ("test_unknown", 0.5, ()), ("test_x", 0.25, ())]


def test_attribute_keeps_a_shared_function_name_unassigned():
    per_file, left = durations.attribute(FILES, NAMES, [("", "test_shared", 1.0)])
    assert per_file == {} and left[0][3] == (ALPHA, BETA) and left[0][2] == 1.0


def test_attribute_narrows_a_shared_name_to_the_file_already_in_the_shard():
    cases = [("backend.unit.test_alpha", "test_a1", 1.0), ("", "test_shared", 4.0)]
    per_file, left = durations.attribute(FILES, NAMES, cases)
    assert per_file == {ALPHA: 5.0} and left == []


# ---------------------------------------------------------------- 选轮、中位数、拼表

def api_run(number: int, **fields) -> dict:
    run = {"id": number, "event": "push", "head_branch": "main", "status": "completed",
           "conclusion": "success", "created_at": f"2026-12-10T{number:02d}:00:00Z"}
    run.update(fields)
    return run


def test_select_runs_keeps_only_successful_main_pushes_newest_first():
    runs = [
        api_run(1),
        api_run(4),
        api_run(2, event="pull_request", head_branch="x"),
        api_run(3, conclusion="failure"),
        api_run(5, conclusion=None, status="in_progress"),
    ]
    assert [run["id"] for run in durations.select_runs(runs, count=5)] == [4, 1]
    assert [run["id"] for run in durations.select_runs(runs, count=1)] == [4]


def test_medians_takes_the_middle_value_and_ignores_runs_without_the_file():
    per_run = [
        {ALPHA: 1.0, BETA: 10.0}, {ALPHA: 3.0, BETA: 1.0}, {ALPHA: 2.0, BETA: 7.0},
        {ALPHA: 5.0}, {ALPHA: 4.0},
    ]
    assert durations.medians(per_run) == {ALPHA: 3.0, BETA: 7.0}


def test_build_table_keeps_the_two_keys_and_names_the_runs():
    table = durations.build_table([{ALPHA: 1.0}] * 3, [{"id": 30}, {"id": 10}, {"id": 20}],
                                  [("", "test_x", 2.0, ())], 6)
    assert set(table) == {"seconds", "source"}
    assert table["seconds"] == {ALPHA: 1.0}
    assert "3 successful main push runs" in table["source"]
    assert "(runs 10, 20, 30)" in table["source"]
    assert "all 6 backend-shard jobs successful" in table["source"]
    assert "1 testcases (2 s) could not be attributed and are excluded" in table["source"]
    assert "keep the default 15 s" in table["source"]


def test_render_is_byte_identical_for_the_same_input():
    table = durations.build_table([{ALPHA: 1.0, BETA: 2.0}], [{"id": 7}], [], 6)
    again = durations.build_table([{BETA: 2.0, ALPHA: 1.0}], [{"id": 7}], [], 6)
    assert durations.render(table) == durations.render(again)
    assert durations.render(table).endswith(b"}\n")
    assert json.loads(durations.render(table))["seconds"][BETA] == 2.0


def test_collect_test_names_finds_sync_and_async_tests(tmp_path):
    for name, source in SOURCES.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(source, encoding="utf-8")
    assert durations.collect_test_names(tmp_path, FILES) == NAMES


# ---------------------------------------------------------------- 归档与接口那几层的纯逻辑

def test_check_page_raises_when_the_answer_spans_more_than_one_page():
    durations.check_page({"total_count": 2}, [{"id": 1}, {"id": 2}])
    with pytest.raises(durations.TableError):
        durations.check_page({"total_count": 101}, [{"id": 1}])


def test_extract_junit_picks_the_named_member_even_next_to_the_selfcheck():
    page = junit(("backend.unit.test_alpha", "test_a1", 1.0))
    archive = zip_of({"backend-pytest-shard0.xml": page, "selfcheck-a1s-a32.xml": b"<testsuites/>"})
    assert durations.extract_junit(archive, 0, "1") == page


@pytest.mark.parametrize("members", [
    {},
    {"cov/backend-pytest-shard3.xml": b"<t/>", "backend-pytest-shard3.xml": b"<t/>"},
])
def test_extract_junit_refuses_an_ambiguous_archive(members):
    with pytest.raises(durations.TableError):
        durations.extract_junit(zip_of(members), 3, "9")


def test_extract_junit_refuses_a_file_that_is_not_a_zip():
    with pytest.raises(durations.TableError):
        durations.extract_junit(b"not a zip", 0, "9")


def test_load_run_names_the_missing_shard(tmp_path):
    run_dir(tmp_path, "11", [[("", "test_a1", 1.0)], [("", "test_b1", 1.0)]])
    with pytest.raises(durations.TableError, match="运行 11：缺片 2"):
        durations.load_run(tmp_path / "11", 3)


def test_redirect_to_another_host_drops_the_authorization_header():
    request = urllib.request.Request("https://api.example.invalid/a", headers={
        "Authorization": "Bearer " + BEARER})
    handler = durations._DropTokenOnRedirect()
    moved = handler.redirect_request(request, None, 302, "Found", {},
                                     "https://blob.example.invalid/x?sig=1")
    assert moved is not None and not moved.has_header("Authorization")
    same_host = handler.redirect_request(request, None, 302, "Found", {},
                                         "https://api.example.invalid/b")
    assert same_host is not None and same_host.has_header("Authorization")


class FakeResponse:
    def __init__(self, data: bytes):
        self.data = data

    def read(self, limit: int = -1) -> bytes:
        return self.data[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """替身接口：记下每个请求，按给定的结果回应或抛错。不碰网络。"""

    def __init__(self, outcome):
        self.outcome = outcome
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return FakeResponse(self.outcome)


@pytest.fixture
def fake_opener(monkeypatch):
    def install(outcome) -> FakeOpener:
        opener = FakeOpener(outcome)
        monkeypatch.setattr(durations.urllib.request, "build_opener", lambda *handlers: opener)
        return opener

    return install


def test_api_reader_sends_the_token_in_the_header_and_parses_json(fake_opener):
    opener = fake_opener(b'{"total_count": 0}')
    get = durations.api_reader(BEARER, "https://api.example.invalid", "owner/name")
    assert get("/actions/runs/1/artifacts?per_page=100") == {"total_count": 0}
    request = opener.requests[0]
    assert request.full_url == (
        "https://api.example.invalid/repos/owner/name/actions/runs/1/artifacts?per_page=100")
    assert request.get_header("Authorization") == "Bearer " + BEARER


@pytest.mark.parametrize("outcome, reason", [
    (urllib.error.HTTPError("https://api.example.invalid/x", 403, "Forbidden", None, None),
     "返回 403"),
    (urllib.error.URLError(BEARER), "没取到"),
    (b"<html>oops</html>", "不是 JSON"),
    (b" " * (durations.JSON_LIMIT + 1), "超过大小上限"),
])
def test_api_failures_become_an_error_that_names_the_call_and_not_the_token(fake_opener, outcome,
                                                                            reason):
    fake_opener(outcome)
    token = "synthetic-" + "t" * 36
    get = durations.api_reader(token, "https://api.example.invalid", "owner/name")
    with pytest.raises(durations.TableError, match=re.escape(reason)) as caught:
        get("/actions/runs/1/jobs?per_page=100")
    assert token not in str(caught.value)
    assert "/actions/runs/1/jobs" in str(caught.value)


def test_api_reader_only_calls_the_actions_api():
    get = durations.api_reader(BEARER, "https://api.example.invalid", "owner/name")
    with pytest.raises(durations.TableError):
        get("/user")
    with pytest.raises(durations.TableError):
        durations.api_reader(BEARER, "https://api.example.invalid", "no slash")


def test_api_reader_requires_https():
    with pytest.raises(durations.TableError, match="https"):
        durations.api_reader(BEARER, "http://api.example.invalid", "owner/name")


# ---------------------------------------------------------------- fetch 的编排（假的接口，不联网）

def fake_api(run_id: str, *, shard_conclusions: list[str], artifact_flags: list[dict]) -> object:
    jobs = [{"name": f"backend-shard ({shard})", "conclusion": conclusion}
            for shard, conclusion in enumerate(shard_conclusions)]
    artifacts = [{"id": 100 + shard, "name": f"backend-shard-{shard}", **flag}
                 for shard, flag in enumerate(artifact_flags)]

    def get(path: str, *, binary: bool = False):
        if path.startswith(f"/actions/runs/{run_id}/jobs"):
            return {"total_count": len(jobs), "jobs": jobs}
        if path.startswith(f"/actions/runs/{run_id}/artifacts"):
            return {"total_count": len(artifacts), "artifacts": artifacts}
        shard = int(path.split("/artifacts/")[1].split("/")[0]) - 100
        return zip_of({f"backend-pytest-shard{shard}.xml": junit(("", "test_a1", 1.0))})

    return get


def test_collect_run_writes_every_shard_and_the_run_file(tmp_path):
    get = fake_api("5", shard_conclusions=["success", "success"], artifact_flags=[{}, {}])
    line = durations.collect_run(get, {"id": 5, "head_sha": "ab" * 20}, tmp_path, 2)
    assert line.startswith("运行 5 ")
    saved = json.loads((tmp_path / "5" / "run.json").read_text(encoding="utf-8"))
    assert saved["artifact_ids"] == {"0": 100, "1": 101} and saved["id"] == "5"
    assert (tmp_path / "5" / "backend-pytest-shard1.xml").is_file()


@pytest.mark.parametrize("conclusions, flags, reason", [
    (["success", "failure"], [{}, {}], "backend-shard (1) 没有成功"),
    (["success", "success"], [{}, {"expired": True}], "已过期"),
    (["success", "success"], [{}], "有 0 份"),
])
def test_collect_run_reports_the_run_and_the_reason(tmp_path, conclusions, flags, reason):
    get = fake_api("8", shard_conclusions=conclusions, artifact_flags=flags)
    with pytest.raises(durations.TableError, match=re.escape(reason)) as caught:
        durations.collect_run(get, {"id": 8}, tmp_path, 2)
    assert "运行 8" in str(caught.value)
    assert not (tmp_path / "8").exists()


def fake_listing(*run_ids: str) -> object:
    """两片的假接口：运行列表给这几轮；run id 以 0 结尾的两片都成功，以 1 结尾的片 1 没成功。"""
    def get(path: str, *, binary: bool = False):
        if path.startswith("/actions/workflows/"):
            runs = [api_run(int(run_id), head_sha="ab" * 20) for run_id in run_ids]
            return {"total_count": len(run_ids), "workflow_runs": runs}
        if path.endswith("/zip"):
            shard = int(path.split("/artifacts/")[1].split("/")[0]) - 100
            return zip_of({f"backend-pytest-shard{shard}.xml": junit(("", "test_a1", 1.0))})
        run_id = path.split("/runs/")[1].split("/")[0]
        whole = run_id.endswith("0")
        if "/jobs?" in path:
            return {"total_count": 2, "jobs": [
                {"name": "backend-shard (0)", "conclusion": "success"},
                {"name": "backend-shard (1)", "conclusion": "success" if whole else "failure"}]}
        if "/artifacts?" in path:
            return {"total_count": 2, "artifacts": [
                {"id": 100, "name": "backend-shard-0"}, {"id": 101, "name": "backend-shard-1"}]}
        raise AssertionError(f"假的接口不认识这个地址：{path}")

    return get


def fetch_into(tmp_path: Path, monkeypatch, capsys, get: object, *, count: int,
               run_ids: tuple[str, ...] = ()) -> tuple[int, str, str]:
    monkeypatch.setenv("GH_TOKEN", BEARER)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    code = durations.fetch(tmp_path / "out", count=count, shards=2, branch="main",
                           repo="owner/name", reader=lambda token, api, repo: get, run_ids=run_ids)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_fetch_fails_at_a_run_that_is_not_whole_instead_of_skipping_it(tmp_path, monkeypatch,
                                                                      capsys):
    # 最新的 21 六片不齐；后面的 20、10 本来凑得够数，也不许拿它们凑。
    code, out, err = fetch_into(tmp_path, monkeypatch, capsys,
                                fake_listing("21", "20", "10"), count=2)
    assert code == 1 and out == ""
    assert "运行 21：backend-shard (1) 没有成功" in err and "跳过" not in err
    assert not (tmp_path / "out").exists()


def test_fetch_stops_at_the_first_broken_run_and_asks_for_nothing_after_it(tmp_path, monkeypatch,
                                                                          capsys):
    # 列表按创建时间新的在前：20 齐全、11 缺片、10 齐全。取到 11 就停，10 不再碰。
    listing = fake_listing("20", "11", "10")
    asked: list[str] = []

    def get(path: str, *, binary: bool = False):
        asked.append(path)
        return listing(path, binary=binary)

    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, get, count=2)
    assert code == 1 and [line.split(" ")[1] for line in out.splitlines()] == ["20"]
    assert "运行 11：backend-shard (1) 没有成功" in err
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == ["20"]
    assert not any("/runs/10/" in path for path in asked)


def test_fetch_fails_when_one_run_hits_an_api_error_even_if_later_runs_fill_the_count(
        tmp_path, monkeypatch, capsys):
    # 评审探针：最新一轮的 jobs 接口 503，后面五轮都齐全——凑够了数也还是失败。
    listing = fake_listing("61", "60", "50", "40", "30", "20")

    def get(path: str, *, binary: bool = False):
        if path.startswith("/actions/runs/61/"):
            raise durations.TableError(f"接口 {path.split('?')[0]} 返回 503")
        return listing(path, binary=binary)

    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, get, count=5)
    assert code == 1 and out == ""
    assert "/actions/runs/61/jobs" in err and "503" in err
    assert BEARER not in err
    assert not (tmp_path / "out").exists()


def test_fetch_fails_loudly_when_too_few_runs_are_listed(tmp_path, monkeypatch, capsys):
    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, fake_listing("20", "10"), count=3)
    assert code == 1 and "运行 20 " in out and "运行 10 " in out
    assert "只取到 2 轮，要 3 轮" in err


def test_fetch_reports_an_api_failure_and_writes_nothing(tmp_path, monkeypatch, capsys):
    def broken(path: str, *, binary: bool = False):
        raise durations.TableError(f"接口 {path.split('?')[0]} 返回 403")

    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, broken, count=2)
    assert code == 1 and out == ""
    assert "返回 403" in err and BEARER not in err
    assert not (tmp_path / "out").exists()


def test_fetch_leaves_the_token_out_of_everything_it_writes(tmp_path, monkeypatch, capsys):
    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, fake_listing("20", "10"), count=2)
    assert code == 0
    files = [path for path in (tmp_path / "out").rglob("*") if path.is_file()]
    assert len(files) == 6  # 两轮，每轮两份 JUnit 加一份 run.json
    written = "".join(path.read_text(encoding="utf-8") for path in files)
    assert BEARER not in out + err + written


NAMED = ["90", "80", "70", "60", "50"]  # 五轮完整的；比它们新的 10 完整、11 不完整


def test_fetch_takes_the_named_runs_even_when_newer_ones_exist(tmp_path, monkeypatch, capsys):
    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, fake_listing("10", "11", *NAMED),
                                count=5, run_ids=tuple(NAMED))
    assert code == 0 and err == ""
    assert [line.split(" ")[1] for line in out.splitlines()] == NAMED
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == sorted(NAMED)


def test_fetch_refuses_a_named_run_that_is_not_a_successful_main_push(tmp_path, monkeypatch,
                                                                      capsys):
    get = fake_listing("10", *NAMED)
    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, get, count=5,
                                run_ids=("99", *NAMED[:4]))
    assert code == 1 and out == ""
    assert "99" in err and "不在最近" in err
    assert not (tmp_path / "out").exists()


def test_fetch_still_refuses_a_named_run_that_is_not_whole(tmp_path, monkeypatch, capsys):
    named = ("11", *NAMED[:4])
    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, fake_listing(*named), count=5,
                                run_ids=named)
    assert code == 1 and out == ""
    assert "运行 11：backend-shard (1) 没有成功" in err
    assert not (tmp_path / "out").exists()


def test_fetch_does_not_fill_a_named_list_past_a_broken_run(tmp_path, monkeypatch, capsys):
    named = ("90", "11", "80", "70", "60")
    code, out, err = fetch_into(tmp_path, monkeypatch, capsys, fake_listing(*named), count=5,
                                run_ids=named)
    assert code == 1 and [line.split(" ")[1] for line in out.splitlines()] == ["90"]
    assert "运行 11：backend-shard (1) 没有成功" in err
    assert [path.name for path in (tmp_path / "out").iterdir()] == ["90"]


@pytest.mark.parametrize("value", ["1,2,3,4", "1,1,2,3,4", "1,2,3,4,x"])
def test_fetch_refuses_a_bad_run_id_list(capsys, value):
    with pytest.raises(SystemExit) as stopped:
        durations.main(["fetch", "--out", "/never-written", "--repo", "owner/name",
                        "--run-ids", value])
    assert stopped.value.code == 2
    capsys.readouterr()


# ---------------------------------------------------------------- build：从本地目录到表

def five_runs(base: Path) -> Path:
    """五轮、每轮六片：大文件只在片 0，另有两个普通文件，六片各有一个垫底的小文件。"""
    for number in range(5):
        shards = [[("backend.unit.test_s" + str(shard), f"test_s{shard}", 0.5)]
                  for shard in range(6)]
        shards[0].append(("backend.unit.test_alpha", "test_a1", 100.0 + number))
        shards[1].append(("", "test_b1", 0.5))
        shards[5].append(("", "test_c1", 1.0))
        run_dir(base, str(1000 + number), shards)
    return base


EXPECTED = {ALPHA: 102.0, BETA: 0.5, GAMMA: 1.0, **{name: 0.5 for name in FILLERS}}


def test_build_writes_a_table_the_planner_accepts(tmp_path):
    root = write_repo(tmp_path / "repo")
    runs = five_runs(tmp_path / "runs")
    output = tmp_path / "out.json"
    code = durations.main(["build", "--from", str(runs), "--output", str(output),
                           "--root", str(root)])
    assert code == 0
    table = json.loads(output.read_text(encoding="utf-8"))
    assert set(table) == {"seconds", "source"}
    assert table["seconds"] == EXPECTED
    files, _current = shard_backend_tests.load_files(root)
    plan = shard_backend_tests.plan_shards(files, table["seconds"], 6)
    assert len(plan) == 6 and all(plan)
    assert sum(ALPHA in shard for shard in plan) == 1
    assert sorted(name for shard in plan for name in shard) == sorted(files)
    weights = [sum(table["seconds"][name] for name in shard) for shard in plan]
    assert weights.index(max(weights)) == next(i for i, shard in enumerate(plan) if ALPHA in shard)


def test_build_refuses_fewer_than_five_runs(tmp_path):
    runs = five_runs(tmp_path / "runs")
    for shard in range(6):
        (runs / "1000" / durations.junit_name(shard)).unlink()
    (runs / "1000" / "run.json").unlink()
    (runs / "1000").rmdir()
    with pytest.raises(durations.TableError, match="只有 4 轮"):
        durations.build(runs, shards=6, root=write_repo(tmp_path / "repo"))


def test_build_refuses_an_empty_shard(tmp_path):
    runs = five_runs(tmp_path / "runs")
    (runs / "1002" / durations.junit_name(3)).write_bytes(b"<testsuites/>")
    with pytest.raises(durations.TableError, match="运行 1002：片 3 的 JUnit 没有用例"):
        durations.build(runs, shards=6, root=write_repo(tmp_path / "repo"))


def test_build_refuses_a_file_that_is_in_two_shards_of_one_run(tmp_path):
    runs = five_runs(tmp_path / "runs")
    (runs / "1003" / durations.junit_name(2)).write_bytes(junit(("", "test_b1", 1.0)))
    with pytest.raises(durations.TableError, match="同时出现在两片里"):
        durations.build(runs, shards=6, root=write_repo(tmp_path / "repo"))


def test_build_reports_the_cases_it_left_out(tmp_path):
    runs = five_runs(tmp_path / "runs")
    (runs / "1004" / durations.junit_name(4)).write_bytes(junit(("", "test_mystery", 2.5)))
    table, report = durations.build(runs, shards=6, root=write_repo(tmp_path / "repo"))
    assert table["seconds"] == EXPECTED
    assert any("归不了 1 条" in line for line in report)
    assert any("test_mystery" in line for line in report)
    assert "1 testcases (2.5 s) could not be attributed" in table["source"]


def test_dry_run_prints_the_report_without_writing(tmp_path, capsys):
    runs = five_runs(tmp_path / "runs")
    write_repo(tmp_path / "repo")
    output = tmp_path / "out.json"
    code = durations.main(["build", "--from", str(runs), "--output", str(output),
                           "--root", str(tmp_path / "repo"), "--dry-run"])
    assert code == 0
    printed = capsys.readouterr().out
    expected = (f"用了 5 轮、{len(REPO_FILES)} 个测试文件：{len(EXPECTED)} 个有权重，"
                "0 个沿用默认 15 秒")
    assert expected in printed
    assert not output.exists()


def test_fetch_without_a_token_is_a_usage_error(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    code = durations.main(["fetch", "--out", str(tmp_path), "--repo", "owner/name"])
    assert code == 2
    assert "GH_TOKEN" in capsys.readouterr().err


def test_fetch_refuses_fewer_than_five_runs_by_default(capsys):
    with pytest.raises(SystemExit):
        durations.main(["fetch", "--out", "/never-written", "--repo", "owner/name", "--runs", "4"])
    capsys.readouterr()
