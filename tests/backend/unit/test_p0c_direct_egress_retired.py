"""P0-C retirement checks: default entries cannot read credentials or open network."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from collections import UserDict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest


def _must_not_run(*_args: object, **_kwargs: object) -> None:
    raise AssertionError(
        "retired entry reached a credential, filesystem, or network operation"
    )


def test_t003_real_mode_is_disabled_before_run_initialization(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = importlib.import_module("probes.run_all")
    monkeypatch.setattr(runner.c, "_new_run_dir", _must_not_run)
    monkeypatch.setattr(runner.c, "make_session", _must_not_run)

    assert runner.cli([]) == 2
    assert "真实探针已退役" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="真实探针已退役"):
        runner.c.init_run(dry_run=False)


def test_t003_transport_guards_reject_non_dry_run_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    common = importlib.import_module("probes.common")

    class ForbiddenSession:
        request = _must_not_run
        get = _must_not_run

    context = common.RunCtx(
        dry_run=False,
        base="http://127.0.0.1",
        pro_base="http://127.0.0.1",
        run_id="retired",
        run_dir=tmp_path,
        samples_dir=tmp_path,
        stop_file=tmp_path / "STOP",
        call_log=tmp_path / "calls.jsonl",
        min_interval=0,
        session=ForbiddenSession(),
    )
    monkeypatch.setattr(common, "_ctx", context)

    with pytest.raises(common.LimitHit, match="真实探针已退役"):
        common.call("retired", "/unused/{licence}")
    with pytest.raises(common.LimitHit, match="真实出口探针已退役"):
        common.check_egress_stable()
    assert list(tmp_path.iterdir()) == []


LOCAL = "http://127.0.0.1:1"
WINDOWS_TB86 = pytest.mark.skipif(
    sys.platform == "win32", reason="TB86 离线预检依赖 POSIX flock 和文件权限"
)


@pytest.mark.parametrize("target", ["base", "pro_base", "egress_url"])
@pytest.mark.parametrize(
    "bad", [None, "http://upstream.invalid", "http://upstream.invalid\\@localhost",
            "http://name@localhost", "http://2130706433", "http://0.0.0.0",
            "http://[::]", "http://[::ffff:127.0.0.1]", "http://localhost:65536"]
)
def test_invalid_target_clears_previous_context_before_setup(
    monkeypatch, tmp_path, target, bad
):
    from probes import common

    monkeypatch.setattr(common, "DRYRUN_ROOT", tmp_path)
    monkeypatch.setattr(common, "_ctx", None)
    transport = Mock(trust_env=False, proxies={})
    make = Mock(return_value=transport)
    monkeypatch.setattr(common, "make_session", make)
    urls = dict(base=LOCAL, pro_base=LOCAL, egress_url=LOCAL)
    common.init_run(dry_run=True, **urls)
    before = list(tmp_path.iterdir())
    urls[target] = bad
    with pytest.raises(SystemExit, match="回环"):
        common.init_run(dry_run=True, **urls)
    for action in (
        common.ctx,
        lambda: common.call("拒绝", "/test"),
        common.check_egress_stable,
    ):
        with pytest.raises(RuntimeError, match="init_run"):
            action()
    assert list(tmp_path.iterdir()) == before
    make.assert_called_once()
    assert transport.mock_calls == []


@pytest.mark.parametrize("name", ["HTTP_PROXY", "https_proxy", "ALL_PROXY"])
def test_unsafe_env_proxy_refused_before_setup(monkeypatch, tmp_path, name):
    from probes import common

    monkeypatch.setattr(os, "environ", {name: "http://proxy.invalid"})
    monkeypatch.setattr(common, "_ctx", None)
    monkeypatch.setattr(common, "make_session", _must_not_run)
    monkeypatch.setattr(common, "DRYRUN_ROOT", tmp_path)
    with pytest.raises(SystemExit, match="回环"):
        common.init_run(
            dry_run=True,
            base=LOCAL,
            pro_base=LOCAL,
            egress_url=LOCAL,
            no_env_proxy=False,
        )
    with pytest.raises(RuntimeError):
        common.ctx()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("operation", ["api", "pro", "echo"])
@pytest.mark.parametrize("change", ["target", "session_proxy", "trust_env", "redirect"])
def test_send_boundary(monkeypatch, tmp_path, operation, change):
    from probes import common

    session = Mock(trust_env=False, proxies={}, adapters={})
    session.request.return_value = SimpleNamespace(
        status_code=302,
        text="",
        headers={"Location": "http://upstream.invalid"},
        is_redirect=True,
    )
    monkeypatch.setattr(common, "_ctx", None)
    monkeypatch.setattr(common, "make_session", lambda _: session)
    monkeypatch.setattr(common, "DRYRUN_ROOT", tmp_path)
    ctx = common.init_run(dry_run=True, base=LOCAL, pro_base=LOCAL, egress_url=LOCAL)
    if change == "target":
        setattr(
            ctx,
            {"api": "base", "pro": "pro_base", "echo": "egress_url"}[operation],
            "http://upstream.invalid",
        )
    elif change == "session_proxy":
        session.proxies["http"] = "http://proxy.invalid"
    elif change == "trust_env":
        session.trust_env = True

    def send():
        if operation == "echo":
            return common.check_egress_stable(1)
        return common.call("synthetic", "/synthetic/{licence}", pro=operation == "pro")

    if change == "redirect":
        result = send()
        if operation == "echo":
            assert result == (False, [None])
        else:
            assert result.status == 302
        session.request.assert_called_once()
        assert session.request.call_args.kwargs["allow_redirects"] is False
    else:
        with pytest.raises(common.LimitHit):
            send()
        assert session.mock_calls == []
        assert not ctx.call_log.exists()


@pytest.mark.parametrize("base", ["http://localhost", "http://[::1]"])
def test_call_validates_composed_url_before_dispatch(monkeypatch, tmp_path, base):
    from probes import common

    session = Mock(trust_env=False, proxies={})
    monkeypatch.setattr(common, "_ctx", None)
    monkeypatch.setattr(common, "make_session", lambda _: session)
    monkeypatch.setattr(common, "DRYRUN_ROOT", tmp_path)
    ctx = common.init_run(dry_run=True, base=base, pro_base=base, egress_url=base)
    with pytest.raises(common.LimitHit, match="回环"):
        common.call("synthetic", "@upstream.invalid/{licence}")
    assert session.mock_calls == []
    assert not ctx.call_log.exists()


@pytest.mark.parametrize("raw,expected", [
    ("HTTP://LoCaLhOsT:123/", "http://127.0.0.1:123/"),
    ("http://[::1]:123/", "http://[::1]:123/"),
    ("HTTPS://LoCaLhOsT:123/", "https://127.0.0.1:123/"),
])
def test_factory_session_checks_prepared_requests_and_redirects(monkeypatch, raw, expected):
    import requests
    from probes import common

    sent = []

    def record(_adapter, request, **kwargs):
        sent.append(request.url)
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = 307
        response.headers["Location"] = "http://upstream.invalid/"
        response._content = b""
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", record)
    with common.make_session() as session:
        assert session.get(raw, allow_redirects=True).status_code == 307
        with pytest.raises(common.LimitHit):
            session.get("http://upstream.invalid")
        prepared = requests.Request("GET", expected).prepare()
        scheme = expected.split(":", 1)[0]
        proxies = {scheme: "http://proxy.invalid"}
        with pytest.raises(common.LimitHit):
            session.send(prepared, proxies=proxies)
        with pytest.raises(common.LimitHit):
            session.get_adapter(expected).send(prepared, proxies=proxies)
        prepared.url = f"{scheme}://upstream.invalid"
        with pytest.raises(common.LimitHit):
            session.send(prepared)
        with pytest.raises(common.LimitHit):
            session.get_adapter(expected).send(prepared)
        session.trust_env = True
        with pytest.raises(common.LimitHit):
            session.get(raw)
    assert sent == [expected]


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_more_specific_mount_requires_loopback_adapter(scheme):
    import requests
    from probes import common

    prefix = f"{scheme}://127.0.0.1/"
    prepared = requests.Request("GET", prefix).prepare()
    adapter = Mock()
    adapter.send.side_effect = _must_not_run
    with common.make_session() as session:
        session.mount(prefix, adapter)
        with pytest.raises(common.LimitHit, match="回环"):
            session.get_adapter(prefix)
        with pytest.raises(common.LimitHit, match="回环"):
            session.send(prepared)
    adapter.send.assert_not_called()


def test_dry_run_completes_with_real_licence_unreadable(monkeypatch, tmp_path):
    from probes import run_all as runner

    class SyntheticEnv(UserDict):
        def __getitem__(self, key):
            if key == "MAIRUI_LICENCE":
                pytest.fail("dry-run 尝试读取真实证书变量")
            return super().__getitem__(key)

    def measure(results):
        for code in ("999991", "999992", "999993"):
            response = runner.c.call(
                "offline", f"/hsstock/real/time/{code}/{{licence}}"
            )
            runner.c.save_sample(code, response)
            results.append(runner.c.summarize(response))

    monkeypatch.setattr(os, "environ", SyntheticEnv({"MAIRUI_LICENCE": None}))
    monkeypatch.setattr(runner.c, "DRYRUN_ROOT", tmp_path / "dryrun")
    stop = tmp_path / "STOP"
    stop.write_bytes(b"synthetic prior stop")
    monkeypatch.setattr(runner.c, "STOP_FILE", stop)
    monkeypatch.setattr(runner.c, "_ctx", None)
    monkeypatch.setattr(runner, "ORDER", ["p01_synthetic"])
    monkeypatch.setitem(sys.modules, "p01_synthetic", SimpleNamespace(main=measure))
    monkeypatch.setattr(importlib.import_module("p11_gaps"), "FORCE_SESSION", None)
    monkeypatch.setattr(runner, "SWITCH_DEFAULTS", {})
    assert runner.cli(["--dry-run", "--skip-switch-matrix", "--dry-interval", "0"]) == 0
    assert stop.read_bytes() == b"synthetic prior stop"
    (report,) = (tmp_path / "dryrun").glob("*/selftest.json")
    assert all(
        check["pass"]
        for check in json.loads(report.read_text(encoding="utf-8"))["checks"]
    )


@pytest.mark.parametrize("state", ["empty", "pending", "interrupted"])
def test_tb140_entries_refuse_without_io(monkeypatch, tmp_path, capsys, state):
    from probes import tb140_daily_bars as daily
    from probes import tb140_history_backfill as backfill
    from probes import tb140_history_supervisor as supervisor

    paths = dict(
        codes_file=tmp_path / "codes",
        licence_file=tmp_path / "marker",
        counter_path=tmp_path / "counter",
        stop_path=tmp_path / "STOP",
        run_dir=tmp_path / "run",
    )
    paths["codes_file"].write_text("" if state == "empty" else "999991")
    ledger = {"total": 1, "halted": state == "interrupted", "done_history": []}
    paths["counter_path"].write_text(json.dumps(ledger))
    paths["licence_file"].touch()
    if state == "interrupted":
        paths["stop_path"].touch()
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    sess = Mock(spec_set=["get", "post", "request", "send"])
    for name in ("get", "post", "request", "send"):
        getattr(sess, name).side_effect = _must_not_run
    env_reads = (
        "get", "__getitem__", "__contains__", "__iter__", "__len__", "__bool__",
        "keys", "items", "values", "copy",
    )
    environ = MagicMock(spec_set=list(env_reads))
    for name in env_reads:
        getattr(environ, name).side_effect = _must_not_run
    with monkeypatch.context() as guarded:
        for name in ("open", "read_text", "mkdir", "unlink", "exists", "stat"):
            guarded.setattr(Path, name, _must_not_run)
        guarded.setattr(os, "open", _must_not_run)
        guarded.setattr(os, "getenv", _must_not_run)
        guarded.setattr(os, "environ", environ)
        for module in (daily, backfill, supervisor):
            assert module.main([]) == 1
        for _ in range(2):
            for action in (
                daily.session,
                daily.write_secret,
                lambda: daily.call(sess, ledger, "", "history", "/"),
                backfill.open_connection,
                lambda: backfill.Backfill(**paths),
                lambda: object.__new__(backfill.Backfill).call_history(
                    ledger, "", "999991"
                ),
                lambda: backfill.run_batch(**paths, connection_factory=_must_not_run),
                lambda: supervisor.run_supervised(
                    **paths, db_connect=_must_not_run, connection_factory=_must_not_run
                ),
                lambda: supervisor.default_psycopg_connect(""),
            ):
                with pytest.raises(
                    backfill.Halt, match="^retired_use_formal_daily_bars$"
                ):
                    action()
    # 错误实现『先 sess.get 发一次再 raise Halt』会在 sess.get 桩处抛错或在 assert_not_called 失败
    sess.get.assert_not_called()
    sess.post.assert_not_called()
    sess.request.assert_not_called()
    sess.send.assert_not_called()
    assert environ.mock_calls == []
    assert capsys.readouterr().out.splitlines() == ["retired_use_formal_daily_bars"] * 3
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert ledger == json.loads(paths["counter_path"].read_text())


def test_tb81_default_entry_does_not_create_run_or_touch_credential(
    monkeypatch, tmp_path, capsys
):
    import requests
    from probes import tb81

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(requests, "Session", _must_not_run)
    with monkeypatch.context() as guarded:
        for name in ("open", "mkdir", "exists", "unlink", "lstat"):
            guarded.setattr(Path, name, _must_not_run)
        assert tb81.main() == 2
    assert json.loads(capsys.readouterr().out) == {
        "outcome": "retired_use_formal_ingest"
    }
    assert list(tmp_path.iterdir()) == []


def test_source_only_imports_without_test_tree_or_posix_locks(tmp_path):
    backend = Path(__file__).resolve().parents[3] / "src/backend"
    program = """
import sys
sys.path.insert(0, sys.argv[1])
sys.modules['p0c_history'] = None
sys.modules['fcntl'] = None
before = sys.path.copy()
from probes import tb140_history_selfcheck, tb86_history
assert sys.path == before
assert tb140_history_selfcheck.main() == 0
assert tb86_history.main(['--execute-authorized-history']) == 2
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", program, str(backend)],
        cwd=tmp_path, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert not list(tmp_path.iterdir())


def test_history_fixtures_refuse_ordinary_marker_path_and_require_fake_io(tmp_path):
    from tests.backend.unit.p0c_history import backfill, daily, supervisor

    marker = tmp_path / "ordinary"
    marker.touch()
    for operation in (backfill.read_licence_file, backfill.delete_licence_file):
        with pytest.raises(backfill.Halt, match="synthetic_marker_required"):
            operation(marker)
    paths = dict(codes_file=tmp_path / "codes", licence_file=marker,
                 counter_path=tmp_path / "ledger", stop_path=tmp_path / "STOP",
                 run_dir=tmp_path / "run")
    with pytest.raises(TypeError, match="connection_factory"):
        backfill.run_batch(**paths)
    with pytest.raises(TypeError, match="db_connect"):
        supervisor.run_supervised(**paths, connection_factory=_must_not_run)
    conn = Mock(spec_set=["request"])
    conn.request.side_effect = _must_not_run
    wire = Mock(spec_set=["get"])
    wire.get.side_effect = _must_not_run
    for operation in (
        lambda: backfill.run_batch(**paths, connection_factory=_must_not_run),
        lambda: supervisor.run_supervised(**paths, db_connect=_must_not_run,
                                          connection_factory=_must_not_run),
        lambda: backfill.request_once(conn, "/"),
        lambda: daily.run_history(wire=wire, read_placeholder=_must_not_run,
                                  root=tmp_path, ledger=paths["counter_path"],
                                  codes_file=paths["codes_file"], st=None, et=None),
    ):
        with pytest.raises(RuntimeError, match="当前测试的临时目录"):
            operation()
    conn.request.assert_not_called()
    wire.get.assert_not_called()
    assert list(tmp_path.iterdir()) == [marker]


def test_tb86_default_entry_and_execute_are_retired_before_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = importlib.import_module("probes.tb86_history")

    class ForbiddenEnvironment(dict):
        licence_reads = 0

        def _guard_credential(self, key: object) -> None:
            if key == "MAIRUI_LICENCE":
                self.licence_reads += 1
                raise AssertionError("retired T-B86 read a credential")

        def get(self, key: str, default: object = None) -> object:
            self._guard_credential(key)
            return super().get(key, default)

        def __getitem__(self, key: str) -> object:
            self._guard_credential(key)
            return super().__getitem__(key)

        def __contains__(self, key: object) -> bool:
            self._guard_credential(key)
            return super().__contains__(key)

    environ = ForbiddenEnvironment()
    monkeypatch.setattr(probe.os, "environ", environ)
    original_execute = probe.execute
    execute_stub = Mock(side_effect=AssertionError("retired T-B86 called execute"))
    monkeypatch.setattr(probe, "execute", execute_stub)
    counter = tmp_path / "counter"
    secret = tmp_path / "credential"
    args = ["--counter", str(counter), "--secret-path", str(secret)]

    assert probe.main(["--execute-authorized-history", *args]) == 2
    # 防止该分支误调 execute，捕获异常后仍返回 2。
    execute_stub.assert_not_called()
    assert json.loads(capsys.readouterr().out)["outcome"] == "retired_use_formal_ingest"
    monkeypatch.setattr(probe, "execute", original_execute)
    conn_stub = Mock(side_effect=AssertionError("retired T-B86 called SingleConnection"))
    with monkeypatch.context() as wrapped:
        wrapped.setattr(probe, "SingleConnection", conn_stub)
        result = original_execute(
            counter=counter, stop=tmp_path / "STOP", secret_path=secret, root=tmp_path
        )
    assert result["outcome"] == "retired_use_formal_ingest"
    # 防止 execute 误调 SingleConnection 后吞掉异常。
    conn_stub.assert_not_called()
    with pytest.raises(probe.HaltError, match="retired_use_formal_ingest"):
        probe.SingleConnection()
    assert list(tmp_path.iterdir()) == []
    # 防止读取 MAIRUI_LICENCE 后吞掉异常。
    assert environ.licence_reads == 0


@WINDOWS_TB86
def test_tb86_preflight_remains_offline_and_never_reads_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = importlib.import_module("probes.tb86_history")

    class ForbiddenEnvironment(dict):
        def get(self, _key: str, _default: object = None) -> object:
            if _key == "MAIRUI_LICENCE":
                raise AssertionError("T-B86 preflight read a credential")
            return super().get(_key, _default)

    counter = tmp_path / "counter"
    counter.write_text(
        json.dumps({"schema": "T-B86/v1", "total": 0, "records": [], "halted": False})
    )
    counter.chmod(0o600)
    secret = tmp_path / "credential"
    monkeypatch.setattr(probe.os, "environ", ForbiddenEnvironment())
    monkeypatch.setattr(probe, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(probe, "execute", _must_not_run)

    assert (
        probe.main(
            [
                "--preflight-only",
                "--counter",
                str(counter),
                "--secret-path",
                str(secret),
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["outcome"] == "offline_controls_ready"
    assert result["credential_read"] is False
    assert not secret.exists()
