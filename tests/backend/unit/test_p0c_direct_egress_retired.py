"""P0-C retirement checks: default entries cannot read credentials or open network."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest


def _must_not_run(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("retired entry reached a credential, filesystem, or network operation")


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


def test_tb140_default_entries_fail_before_credentials_or_ledgers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    daily = importlib.import_module("probes.tb140_daily_bars")
    backfill = importlib.import_module("probes.tb140_history_backfill")
    supervisor = importlib.import_module("probes.tb140_history_supervisor")
    monkeypatch.setattr(daily, "DATA", tmp_path / "data")
    monkeypatch.setattr(daily, "write_secret", _must_not_run)
    monkeypatch.setattr(daily, "load_counter", _must_not_run)
    monkeypatch.setattr(backfill, "read_licence_file", _must_not_run)
    monkeypatch.setattr(supervisor, "read_named_dsn", _must_not_run)

    assert daily.main(["latest20"]) == 1
    assert backfill.main([]) == 1
    assert supervisor.main([]) == 1
    with pytest.raises(daily.Halt, match="retired_use_formal_daily_bars"):
        daily.session()
    with pytest.raises(backfill.Halt, match="retired_use_formal_daily_bars"):
        backfill.open_connection()
    assert list(tmp_path.iterdir()) == []


def test_tb81_default_entry_does_not_create_run_or_touch_credential(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = importlib.import_module("probes.tb81")
    monkeypatch.setattr(probe, "HERE", tmp_path)
    monkeypatch.setattr(probe, "SECRET", tmp_path / "credential")

    assert probe.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result == {"outcome": "retired_use_formal_ingest"}
    assert list(tmp_path.iterdir()) == []


def test_tb86_default_entry_and_execute_are_retired_before_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    probe = importlib.import_module("probes.tb86_history")

    class ForbiddenEnvironment(dict):
        def get(self, _key: str, _default: object = None) -> object:
            if _key == "MAIRUI_LICENCE":
                raise AssertionError("retired T-B86 read a credential")
            return super().get(_key, _default)

    monkeypatch.setattr(probe.os, "environ", ForbiddenEnvironment())
    original_execute = probe.execute
    monkeypatch.setattr(probe, "execute", _must_not_run)
    counter = tmp_path / "counter"
    secret = tmp_path / "credential"
    args = ["--counter", str(counter), "--secret-path", str(secret)]

    assert probe.main(["--execute-authorized-history", *args]) == 2
    assert json.loads(capsys.readouterr().out)["outcome"] == "retired_use_formal_ingest"
    monkeypatch.setattr(probe, "execute", original_execute)
    result = original_execute(counter=counter, stop=tmp_path / "STOP", secret_path=secret, root=tmp_path)
    assert result["outcome"] == "retired_use_formal_ingest"
    with pytest.raises(probe.HaltError, match="retired_use_formal_ingest"):
        probe.SingleConnection()
    assert list(tmp_path.iterdir()) == []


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
    counter.write_text(json.dumps({"schema": "T-B86/v1", "total": 0, "records": [], "halted": False}))
    counter.chmod(0o600)
    secret = tmp_path / "credential"
    monkeypatch.setattr(probe.os, "environ", ForbiddenEnvironment())
    monkeypatch.setattr(probe, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(probe, "execute", _must_not_run)

    assert probe.main([
        "--preflight-only", "--counter", str(counter), "--secret-path", str(secret)
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["outcome"] == "offline_controls_ready"
    assert result["credential_read"] is False
    assert not secret.exists()
