"""Guard the default refusal and the mock HTTP boundary without opening sockets."""

from pathlib import Path

import pytest
import requests
import yaml

from probes import common


def test_probe_defaults_refuse_before_writing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(common, "DRYRUN_ROOT", tmp_path)
    for call in (common.make_session, common.init_run, common.check_egress_stable):
        with pytest.raises(common.ProbeOffline, match="探针已离线"):
            call()
    with pytest.raises(common.ProbeOffline, match="探针已离线"):
        common.init_run(
            dry_run=True,
            base="https://probe.invalid",
            pro_base="http://127.0.0.1",
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["remote", "proxy", "redirect"])
def test_only_loopback_mock_can_reach_transport(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    sends: list[str] = []

    def adapter_send(
        _adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **_kwargs: object
    ) -> requests.Response:
        assert request.url == "http://127.0.0.1/mock"
        sends.append(request.url)
        response = requests.Response()
        response.status_code = 302
        response.headers["Location"] = "https://probe.invalid/redirected"
        response.url = request.url
        response.request = request
        response._content = b""
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", adapter_send)
    with common.make_session(local_mock=True) as session, pytest.raises(
        common.ProbeOffline, match="探针已离线"
    ):
        if mode == "remote":
            session.get("https://probe.invalid/mock")
        elif mode == "proxy":
            session.get("http://127.0.0.1/mock", proxies={"http": "http://probe.invalid"})
        else:
            session.get("http://127.0.0.1/mock")
    assert len(sends) == int(mode == "redirect")


def test_compose_exposes_stop_without_probe_source(repo_root: Path) -> None:
    folder = repo_root / "deploy/compose"
    compose = yaml.safe_load((folder / "docker-compose.yml").read_text(encoding="utf-8"))
    dev = yaml.safe_load((folder / "docker-compose.dev.yml").read_text(encoding="utf-8"))
    stop = "../../src/backend/probes/results:/app/src/backend/probes/results:ro"
    app = "../../src/backend/app:/app/src/backend/app:ro"
    migrations = "../../src/backend/migrations:/app/src/backend/migrations:ro"
    alembic = "../../src/backend/alembic.ini:/app/src/backend/alembic.ini:ro"
    for name in ("api", "worker", "ingest", "beat", "signal-rt"):
        assert stop in compose["services"][name]["volumes"]
        assert app in dev["services"][name]["volumes"]
        assert migrations in dev["services"][name]["volumes"]
        assert alembic in dev["services"][name]["volumes"]
    assert "../../src/backend:/app/src/backend:ro" not in str(dev)
    migrate = dev["services"]["migrate"]["volumes"]
    assert migrations in migrate
    assert alembic in migrate
