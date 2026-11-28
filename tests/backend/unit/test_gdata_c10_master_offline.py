"""G-DATA-C10：证券主数据离线导入，只用临时目录里的虚构文件，禁止联网。"""

from __future__ import annotations

import contextlib
import json
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.cli import master_bootstrap
from app.master import offline, sync
from app.master.sources import SOURCES, FetchError, ParseError


@pytest.fixture(autouse=True)
def deny_all_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(*args: object, **kwargs: object) -> None:
        pytest.fail("offline master import attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket, "create_connection", reject)


def sse_body(*rows: dict[str, str]) -> bytes:
    return json.dumps({"result": list(rows)}).encode()


FAKE_SSE = {
    "STOCK_TYPE": "1",
    "A_STOCK_CODE": "600999",
    "SEC_NAME_CN": "虚构甲",
    "LIST_DATE": "20200102",
}


def put(root: Path, source: str, name: str, body: bytes) -> Path:
    folder = root / source
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(body)
    return path


def test_reads_files_sorted_as_parts_and_parses_like_online(tmp_path: Path) -> None:
    put(tmp_path, "sse_list", "2-star.json", sse_body())
    put(tmp_path, "sse_list", "1-main.json", sse_body(FAKE_SSE))
    (tmp_path / "sse_list" / "nested").mkdir()
    (tmp_path / "sse_list" / "link.json").symlink_to(
        tmp_path / "sse_list" / "1-main.json"
    )

    parts = offline.dir_fetcher(tmp_path)("sse_list")

    assert [p.url for p in parts] == [
        "offline:sse_list/1-main.json",
        "offline:sse_list/2-star.json",
    ]
    rows = SOURCES["sse_list"].parse(parts)
    assert [(r.code, r.name, r.exchange, r.board, r.type) for r in rows] == [
        ("600999", "虚构甲", "SH", "main", "stock")
    ]


def test_malformed_file_is_rejected_whole(tmp_path: Path) -> None:
    put(tmp_path, "sse_list", "a.json", sse_body(FAKE_SSE))
    put(tmp_path, "sse_list", "b.xls", b"\xd0\xcf\x11\xe0 not json")
    with pytest.raises(ParseError):
        SOURCES["sse_list"].parse(offline.dir_fetcher(tmp_path)("sse_list"))


def test_missing_empty_unknown_and_oversize_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = offline.dir_fetcher(tmp_path)
    with pytest.raises(FetchError, match="离线目录缺失"):
        fetch("szse_list")
    (tmp_path / "szse_list").mkdir()
    with pytest.raises(FetchError, match="离线目录无文件"):
        fetch("szse_list")
    with pytest.raises(FetchError, match="未知来源"):
        fetch("../etc")
    put(tmp_path, "szse_list", "a.xlsx", b"x" * 11)
    monkeypatch.setattr(offline, "MAX_FILE_BYTES", 10)
    with pytest.raises(FetchError, match="离线文件过大"):
        fetch("szse_list")


def test_collect_records_missing_source_as_failure_not_crash(tmp_path: Path) -> None:
    put(tmp_path, "sse_list", "a.json", sse_body(FAKE_SSE))
    got = sync.collect(offline.dir_fetcher(tmp_path), ["sse_list", "szse_list"])
    assert [(f.source, f.parts is not None, f.error) for f in got] == [
        ("sse_list", True, None),
        ("szse_list", False, "FetchError"),
    ]


def test_cli_from_dir_uses_offline_fetcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(tmp_path, "sse_list", "a.json", sse_body(FAKE_SSE))
    seen: dict[str, object] = {}

    def fake_run(
        conn: object, settings: object, fetcher: object, **kw: object
    ) -> sync.RunResult:
        assert callable(fetcher)
        seen["urls"] = [p.url for p in fetcher("sse_list")]
        seen["sources"] = kw["sources"]
        return sync.RunResult(run_id=1, status="ok", snaps={}, stats={})

    engine = SimpleNamespace(
        begin=lambda: contextlib.nullcontext(object()), dispose=lambda: None
    )
    monkeypatch.setattr(master_bootstrap, "run", fake_run)
    monkeypatch.setattr(master_bootstrap, "engine_for", lambda url: engine)
    monkeypatch.setattr(
        master_bootstrap,
        "get_settings",
        lambda: SimpleNamespace(
            database_url=SimpleNamespace(get_secret_value=lambda: "fake")
        ),
    )

    assert (
        master_bootstrap.main(["--from-dir", str(tmp_path), "--sources", "sse_list"])
        == 0
    )
    assert seen == {"urls": ["offline:sse_list/a.json"], "sources": ["sse_list"]}


def test_cli_from_dir_must_exist(tmp_path: Path) -> None:
    assert master_bootstrap.main(["--from-dir", str(tmp_path / "nope")]) == 2
