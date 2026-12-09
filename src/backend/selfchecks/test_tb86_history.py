# ruff: noqa: S101, ANN401
# The Windows module skip must precede POSIX-only imports.
"""Synthetic transport/credentials/ledger only. No live evidence acceptance claim."""

import sys

import pytest

if sys.platform == "win32":
    pytest.skip("T-B86 history requires POSIX flock and file permissions", allow_module_level=True)

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import socket
import stat
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from probes import tb86_history as probe
from probes.tb86_offline import HaltError, business_limit, reservation, validate_response


@pytest.fixture
def context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    def deny(*_args: object, **_kwargs: object) -> None:
        pytest.fail("live network forbidden")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    counter = tmp_path / "synthetic.count"
    counter.write_text(
        json.dumps({"schema": "T-B86/v1", "total": 0, "records": [], "halted": False})
    )
    counter.chmod(0o600)
    root = tmp_path / "results"
    (root / "official").mkdir(parents=True)
    (root / "official/manifest.json").write_text("[]")
    return {
        "counter": counter,
        "marker": "synthetic_" + uuid.uuid4().hex,
        "stop": tmp_path / "STOP",
        "secret_path": tmp_path / "synthetic.tmp",
        "root": root,
    }


class FakeConnection:
    status = 200
    body = b'[{"t":"synthetic","sf":0}]'
    calls = 0
    failure = False

    def request(self, _method: str, path: str, **_kwargs: object) -> None:
        type(self).calls += 1
        if self.failure:
            raise RuntimeError(path)  # deliberately includes synthetic URL credential

    def getresponse(self) -> Any:
        return self

    def read(self, _max_bytes: int) -> bytes:
        return self.body

    def close(self) -> None:
        pass


PLAN = (
    (
        "cash_daily",
        "history_actions",
        "daily",
        "/hsstock/history/999991.SH/d/n/",
        "?st=20260624&et=20260629",
    ),
    ("cash_jnfh", "history_actions", "jnfh", "/hscp/jnfh/999991/", ""),
    (
        "bonus_daily",
        "history_actions",
        "daily",
        "/hsstock/history/999992.SZ/d/n/",
        "?st=20260515&et=20260520",
    ),
    ("bonus_jnfh", "history_actions", "jnfh", "/hscp/jnfh/999992/", ""),
    (
        "suspended_daily",
        "history_suspension",
        "daily",
        "/hsstock/history/999993.SZ/d/n/",
        "?st=20251107&et=20251112",
    ),
    (
        "control_daily",
        "history_suspension",
        "daily",
        "/hsstock/history/999991.SH/d/n/",
        "?st=20251107&et=20251112",
    ),
)


def execute_synthetic(
    *, counter: Path, stop: Path, secret_path: Path, root: Path, marker: str,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "task": "T-B86",
        "outcome": "preflight",
        "new_reserved_calls": 0,
        "batch_total": None,
        "temporary_secret_created": False,
        "temporary_secret_deleted": None,
    }
    secret = ""
    created_inode = None
    connection = None
    run = None
    initial_ids: set[str] | None = None
    previous_umask = os.umask(0o077)
    try:
        if stop.exists():
            raise HaltError("STOP_present")
        state = probe.inspect_counter(counter)
        result["batch_total"] = state["total"]
        initial_ids = {row["id"] for row in state["records"]}
        if state["halted"]:
            raise HaltError("batch_halted")
        ids = {"b86-" + row[0].replace("_", "-") for row in PLAN}
        if any(row["id"] in ids for row in state["records"]):
            raise HaltError("history_already_started_no_automatic_resume")
        probe.validate_notices(root)
        secret = marker
        if not secret:
            raise HaltError("authorized_environment_missing")
        if len(secret) > 4096 or any(c.isspace() for c in secret):
            raise HaltError("authorized_environment_format_invalid")
        fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        created_inode = os.fstat(fd).st_ino
        result["temporary_secret_created"] = True
        with os.fdopen(fd, "w") as stream:
            stream.write(secret)
            stream.flush()
            os.fsync(stream.fileno())
        if stat.S_IMODE(secret_path.lstat().st_mode) != 0o600:
            raise HaltError("temporary_secret_permissions_invalid")
        run = root / ("history-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
        run.mkdir(parents=True, exist_ok=False)
        connection = FakeConnection()
        for identifier, segment, interface, path, query in PLAN:
            with reservation(
                counter,
                stop,
                segment,
                interface,
                "b86-" + identifier.replace("_", "-"),
                enabled_segments=frozenset({"history_actions", "history_suspension"}),
            ) as number:
                result["new_reserved_calls"] += 1
                result["batch_total"] = number
                if stop.exists():
                    result["outcome"] = "STOP_present"
                    raise HaltError("STOP_present")
                try:
                    connection.request(
                        "GET",
                        path + quote(secret, safe="") + query,
                        headers={"Connection": "keep-alive"},
                    )
                    response = connection.getresponse()
                    result["last_http_status"] = response.status
                    if response.status in {103, 429}:
                        result["outcome"] = "rate_limit_103_or_429"
                        raise HaltError("rate_limit_103_or_429")
                    raw = response.read(16 * 1024 * 1024 + 1)
                except HaltError:
                    raise
                except (Exception, KeyboardInterrupt):  # noqa: BLE001 - 断言中断也会清理合成标记
                    result["outcome"] = "transport_failure_no_retry"
                    raise HaltError("transport_failure_no_retry") from None
                needles = [
                    secret.encode(),
                    quote(secret, safe="").encode(),
                    json.dumps(secret)[1:-1].encode(),
                ]
                if any(needle.lower() in raw.lower() for needle in needles):
                    result["outcome"] = "credential_echo_not_saved"
                    raise HaltError("credential_echo_not_saved")
                if len(raw) > 16 * 1024 * 1024:
                    raise HaltError("response_too_large")
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                result["last_http_status"] = response.status
                if (
                    response.status in {103, 429}
                    or business_limit(body)
                    or business_limit(raw.decode("utf-8", errors="replace"))
                ):
                    result["outcome"] = "rate_limit_103_or_429"
                    raise HaltError("rate_limit_103_or_429")
                try:
                    validate_response(response.status, body)
                except HaltError:
                    result["outcome"] = "http_or_business_failure_no_retry"
                    raise
                with (run / (identifier + ".raw")).open("xb") as target:
                    target.write(raw)
                (run / (identifier + ".meta.json")).write_text(
                    json.dumps(
                        {
                            "id": identifier,
                            "http_status": response.status,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                            "bytes": len(raw),
                            "batch_reservation": number,
                        }
                    )
                )
        result["outcome"] = "completed_history_collection_only"
    except HaltError as exc:
        if result["outcome"] == "preflight":
            result["outcome"] = exc.args[0]
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - 断言中断也会清理合成标记
        if result["outcome"] == "preflight":
            result["outcome"] = "precondition_or_execution_failure_no_retry"
    finally:
        if connection is not None:
            with contextlib.suppress(BaseException):
                connection.close()
        if created_inode is not None:
            try:
                if secret_path.lstat().st_ino != created_inode:
                    raise HaltError("temporary_secret_replaced")
                secret_path.unlink()
                result["temporary_secret_deleted"] = not secret_path.exists()
            except (Exception, KeyboardInterrupt):  # noqa: BLE001 - 断言中断也会清理合成标记
                result["temporary_secret_deleted"] = False
        secret = ""
        os.umask(previous_umask)
        result["STOP_present"] = stop.exists()
        with contextlib.suppress(BaseException):
            final_state = probe.inspect_counter(counter)
            planned_ids = {"b86-" + row[0].replace("_", "-") for row in PLAN}
            result["batch_total"] = final_state["total"]
            result["new_reserved_calls"] = (
                sum(
                    row["id"] in planned_ids and row["id"] not in initial_ids
                    for row in final_state["records"]
                )
                if initial_ids is not None
                else 0
            )
        if run is not None:
            with contextlib.suppress(BaseException):
                (run / "summary.json").write_text(json.dumps(result))
    return result


def enable_synthetic(monkeypatch: pytest.MonkeyPatch) -> None:
    # 本组只验证合成回放的账本和中断处理。
    monkeypatch.setattr(probe, "validate_notices", lambda *_: None)
    monkeypatch.setattr(FakeConnection, "calls", 0)
    monkeypatch.setattr(FakeConnection, "status", 200)
    monkeypatch.setattr(FakeConnection, "body", b'[{"t":"synthetic","sf":0}]')
    monkeypatch.setattr(FakeConnection, "failure", False)


def test_real_incomplete_notices_prevent_credential_access(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Forbidden(dict):
        def get(self, key: str, default: object = None) -> object:
            if key == "MAIRUI_LICENCE":
                pytest.fail("credential must not be read")
            return super().get(key, default)

    monkeypatch.setattr(probe.os, "environ", Forbidden())
    # 公告与标记都缺失时必须先报告公告错误，提前使用标记会触发另一个结果。
    context["marker"] = ""
    result = execute_synthetic(**context)
    assert result["outcome"] == "official_notice_evidence_incomplete"
    assert result["new_reserved_calls"] == 0
    assert not context["secret_path"].exists()


def test_six_synthetic_calls_have_locked_ledger_and_cleanup(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_synthetic(monkeypatch)
    original = FakeConnection.request

    def request(self: Any, method: str, path: str, **kwargs: object) -> None:
        state = json.loads(context["counter"].read_text())
        with context["counter"].open("r") as other, pytest.raises(BlockingIOError):
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert state["total"] == FakeConnection.calls + 1  # persisted BEFORE dispatch
        assert context["secret_path"].stat().st_mode & 0o777 == 0o600
        return original(self, method, path, **kwargs)

    monkeypatch.setattr(FakeConnection, "request", request)
    result = execute_synthetic(**context)
    assert result["outcome"] == "completed_history_collection_only"
    assert result["new_reserved_calls"] == 6
    assert result["batch_total"] == 6
    assert FakeConnection.calls == 6
    assert result["temporary_secret_deleted"]
    assert not context["secret_path"].exists()
    assert not json.loads(context["counter"].read_text())["halted"]
    repeated = execute_synthetic(**context)
    assert repeated["outcome"] == "history_already_started_no_automatic_resume"
    assert repeated["new_reserved_calls"] == 0
    assert FakeConnection.calls == 6


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (429, b"{}"),
        (103, b"{}"),
        (200, b'{"code":103}'),
        (200, b'{"error_code":429}'),
        (302, b"{}"),
    ],
)
def test_failure_stops_all_later_interfaces_and_cleans(
    context: Any, monkeypatch: pytest.MonkeyPatch, status: int, body: bytes
) -> None:
    enable_synthetic(monkeypatch)
    monkeypatch.setattr(FakeConnection, "status", status)
    monkeypatch.setattr(FakeConnection, "body", body)
    result = execute_synthetic(**context)
    assert FakeConnection.calls == 1
    assert result["new_reserved_calls"] == 1
    assert result["temporary_secret_deleted"]
    assert json.loads(context["counter"].read_text())["halted"]
    assert list(context["root"].glob("history-*/*.raw")) == []


def test_transport_exception_never_renders_url(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_synthetic(monkeypatch)
    monkeypatch.setattr(FakeConnection, "failure", True)
    result = execute_synthetic(**context)
    assert result["outcome"] == "transport_failure_no_retry"
    assert result["temporary_secret_deleted"]
    assert context["marker"] not in json.dumps(result)
    assert context["marker"] not in context["counter"].read_text()


def test_response_credential_echo_not_saved(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    enable_synthetic(monkeypatch)
    monkeypatch.setattr(FakeConnection, "body", context["marker"].encode())
    result = execute_synthetic(**context)
    assert result["outcome"] == "credential_echo_not_saved"
    assert result["temporary_secret_deleted"]
    assert list(context["root"].glob("history-*/*.raw")) == []


def test_existing_temp_file_never_overwritten_or_deleted(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_synthetic(monkeypatch)
    context["secret_path"].write_bytes(b"synthetic-owner-file")
    result = execute_synthetic(**context)
    assert not result["temporary_secret_created"]
    assert context["secret_path"].read_bytes() == b"synthetic-owner-file"
    assert FakeConnection.calls == 0


def test_stop_no_credential_file_or_request(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    enable_synthetic(monkeypatch)
    context["stop"].touch()
    result = execute_synthetic(**context)
    assert result["outcome"] == "STOP_present"
    assert result["new_reserved_calls"] == 0
    assert not context["secret_path"].exists()
    assert context["stop"].exists()


def test_missing_synthetic_marker_no_fallback(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_synthetic(monkeypatch)
    context["marker"] = ""
    result = execute_synthetic(**context)
    assert result["outcome"] == "authorized_environment_missing"
    assert result["new_reserved_calls"] == 0
    assert not context["secret_path"].exists()


def test_preflight_only_does_not_read_credential_or_dispatch(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Forbidden(dict):
        def get(self, key: str, default: object = None) -> object:
            if key == "MAIRUI_LICENCE":
                pytest.fail("offline preflight must not read credentials")
            return super().get(key, default)

    monkeypatch.setattr(probe.os, "environ", Forbidden())
    monkeypatch.setattr(probe, "STOP", context["stop"])
    monkeypatch.setattr(probe, "execute", lambda **_: pytest.fail("offline preflight dispatched"))
    before = context["counter"].read_bytes()
    assert (
        probe.main(
            [
                "--preflight-only",
                "--counter",
                str(context["counter"]),
                "--secret-path",
                str(context["secret_path"]),
            ]
        )
        == 0
    )
    assert context["counter"].read_bytes() == before
    assert not context["secret_path"].exists()
    context["counter"].chmod(0o644)
    assert (
        probe.main(
            [
                "--preflight-only",
                "--counter",
                str(context["counter"]),
                "--secret-path",
                str(context["secret_path"]),
            ]
        )
        == 2
    )
    assert context["counter"].read_bytes() == before


def test_cli_refuses_even_with_old_flag_and_replaced_connection(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def execute(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return {"outcome": "completed_history_collection_only", "temporary_secret_deleted": True}

    monkeypatch.setattr(probe, "execute", execute)
    paths = ["--counter", str(context["counter"]), "--secret-path", str(context["secret_path"])]
    assert probe.main(paths) == 2
    assert calls == []
    monkeypatch.setattr(probe, "SingleConnection", FakeConnection)
    assert probe.main(["--execute-authorized-history", *paths]) == 2
    assert calls == []


def test_connection_never_reconnects() -> None:
    connection = object.__new__(probe.SingleConnection)
    with pytest.raises(probe.HaltError, match="retired_use_formal_ingest"):
        connection.connect()


def test_interrupt_also_cleans_and_consumes(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    enable_synthetic(monkeypatch)

    def interrupted(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(FakeConnection, "request", interrupted)
    result = execute_synthetic(**context)
    assert result["temporary_secret_deleted"]
    assert result["new_reserved_calls"] == 1
    assert json.loads(context["counter"].read_text())["halted"]


def test_http_limit_stops_before_response_body_read(
    context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_synthetic(monkeypatch)
    monkeypatch.setattr(FakeConnection, "status", 429)

    def unread(*_args: object) -> bytes:
        raise AssertionError("HTTP429 body must not delay the stop")

    monkeypatch.setattr(FakeConnection, "read", unread)
    result = execute_synthetic(**context)
    assert result["outcome"] == "rate_limit_103_or_429"
    assert result["temporary_secret_deleted"]
    assert FakeConnection.calls == 1
