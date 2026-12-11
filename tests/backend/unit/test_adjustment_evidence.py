"""The standalone sampler uses real parsing and file guards with a fake egress."""

import datetime as dt
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.cli import adjustment_evidence as cli
from app.ingest import adjustment_sources as sources
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.state import Priority
from app.ingest.upstream import Signal

CODES = {"dividend": "999991.SH", "zero_dividend": "999992.SZ", "history": "999993.SH"}
RAW = b'[{"c":"17.9123","v":56.200,"t":"20261209","dm":"999993","--echo--":"dummy body"}]'
OWNER = uuid4()
LICENCE = uuid4()
FAKE_VAULT_VALUE = "fixture-only-value"
NOW = dt.datetime(2026, 12, 10, 9, 0, tzinfo=dt.UTC)


class Probe:
    def __init__(self, tmp_path: Path, mp: pytest.MonkeyPatch) -> None:
        self.receipts = tmp_path / "receipts"
        self.receipts.mkdir(mode=0o700)
        self.manifest = self.receipts / "sample.json"
        self.capture = tmp_path / "capture"
        self.capture.mkdir(mode=0o700)
        self.requests: list[tuple[str, str]] = []
        self.gateway_calls = 0
        self.guards = 0
        self.pause = False
        self.before_wire: Callable[[], None] = lambda: None
        self.response: Callable[[str], tuple[int, bytes]] = self.reply
        self.now = NOW
        self.bound = LICENCE
        self.owners = [OWNER]
        self.universe = set(CODES.values())
        self.uncertain = False
        self.credential_error = False
        self.lease = object()
        mp.setattr(cli, "RECEIPT_DIR", self.receipts)
        mp.setattr(cli, "CAPTURE_DIR", self.capture)
        mp.setattr(
            cli,
            "Settings",
            lambda **_: SimpleNamespace(
                database_url=SimpleNamespace(get_secret_value=lambda: "fakedb"),
                business=SimpleNamespace(ingest=SimpleNamespace(licences=object())),
                daily_bars_source="mairui",
            ),
        )
        mp.setattr(
            cli, "engine_for", lambda *_, **__: SimpleNamespace(connect=lambda: nullcontext())
        )
        mp.setattr(cli, "IngestCore", lambda **_: object())
        mp.setattr(cli.ingest, "legacy_licence_present", lambda: False)
        mp.setattr(cli.ingest, "master_key_present", lambda: False)
        mp.setattr(cli, "_approved_owners", lambda _: self.owners)
        mp.setattr(cli, "daily_universe", lambda *args: self.universe)
        mp.setattr(sources, "active_licence_id", lambda *args, **kwargs: self.bound)
        mp.setattr(sources.egress_limiter, "pause", lambda _: None)
        mp.setattr(egress, "_check_operator_pause", lambda: None)
        mp.setattr(sources, "_halted", lambda *_, **__: self.uncertain)
        mp.setattr(daily_lists, "credential", self.credential)
        mp.setattr(daily_lists, "STOP", tmp_path / "STOP")
        mp.setattr(daily_lists, "HALT", tmp_path / "shared.HALTED")
        mp.setattr(daily_bars, "HALT", tmp_path / "listed.HALTED")
        mp.setattr(daily_bars, "ROUTINE_HALT", tmp_path / "routine.HALTED")
        mp.setattr(egress, "single_egress", lambda _: nullcontext(self.lease))
        mp.setattr(egress, "install_guard", self.install_guard)
        mp.setattr(egress, "mairui_get", self.get)
        mp.setattr(cli, "_now", lambda: self.now)
        self.write()

    def credential(self, *args: object) -> str:
        if self.credential_error:
            raise RuntimeError("private vault diagnostic")
        return FAKE_VAULT_VALUE

    def install_guard(self) -> None:
        self.guards += 1

    def write(self, **changes: object) -> None:
        self.manifest.unlink(missing_ok=True)
        self.manifest.write_text(
            json.dumps(
                {
                    "kind": "s2_mairui_evidence_1210",
                    "owner": str(OWNER),
                    "licence": str(LICENCE),
                    "not_before": (NOW - dt.timedelta(minutes=1)).isoformat(),
                    "expires_at": (NOW + dt.timedelta(minutes=1)).isoformat(),
                    "samples": CODES,
                }
                | changes
            )
        )
        self.manifest.chmod(0o400)

    def run(self, cap: int = 3) -> int:
        return cli.main(["--samples", str(self.manifest), "--max-calls", str(cap)])

    @staticmethod
    def reply(path: str) -> tuple[int, bytes]:
        if "history" in path:
            return 200, RAW
        if "999992" in path:
            return 200, b"[]"
        return 200, b'[{"sdate":"2026-12-08","cdate":"--","give":null,"send":"1.230"}]'

    def get(
        self,
        *,
        path: str,
        query: str,
        priority: Priority,
        secret: str,
        decimal: bool,
        wire_deadline: dt.datetime,
        preflight: Callable[[], None],
        wire_allowed: Callable[[], bool],
        on_raw_response: Callable[[bytes], None],
        **options: object,
    ) -> egress.EgressResult:
        self.gateway_calls += 1
        assert priority is Priority.P2
        assert secret == FAKE_VAULT_VALUE
        assert decimal
        assert options["persist_network_backoff"] is True
        assert options["stop"] == daily_lists.STOP
        assert options["halt"] == daily_bars.HALT
        assert options["lease"] is self.lease
        assert options["licence_id"] == LICENCE
        assert options["user_id"] == OWNER
        assert wire_deadline > self.now
        preflight()
        if self.pause:
            raise egress.EgressDenied("shared_pause")
        self.before_wire()
        assert wire_allowed()
        self.requests.append((path, query))
        status, raw = self.response(path)
        on_raw_response(raw)
        return egress.EgressResult(status, json.loads(raw, parse_float=Decimal), Signal.OK, [])


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Probe:
    return Probe(tmp_path, monkeypatch)


def test_extracts_sanitized_counts_and_stores_raw_only_privately(
    probe: Probe,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["--samples", str(probe.manifest)]) == 0
    output = capsys.readouterr().out
    assert all(
        text not in output
        for text in (
            *CODES.values(),
            "999993",
            "17.9123",
            "56.200",
            "1.230",
            "--echo--",
            "dummy body",
            "fixture-only-value",
            str(LICENCE),
            str(probe.capture),
        )
    )
    dividend, empty, history = map(json.loads, output.splitlines())
    assert (dividend["row_count"], dividend["null_spellings"], dividend["decimal_places"]) == (
        1,
        {"double_dash": 1, "null": 1},
        {"send": {"3": 1}},
    )
    assert empty["row_count"] == 0
    assert empty["result"] == "sampled"
    assert empty["date_span"] is None
    assert history == {
        "sample": "history",
        "http_status": 200,
        "raw_preserved": True,
        "result": "sampled",
        "fields": ["c", "dm", "t", "v"],
        "unlisted_field_count": 1,
        "row_count": 1,
        "date_span": ["2026-12-09", "2026-12-09"],
        "null_spellings": {},
        "decimal_places": {"c": {"4": 1}, "v": {"3": 1}},
        "attempts": 3,
    }
    assert probe.requests == [
        ("/hscp/jnfh/999991/", ""),
        ("/hscp/jnfh/999992/", ""),
        ("/hsstock/history/999993.SH/d/b/", "?st=20190101&et=20261210"),
    ]
    assert (probe.capture / "history.body").read_bytes() == RAW
    assert {p.name: p.stat().st_mode & 0o777 for p in probe.capture.iterdir()} == {
        "dividend.body": 0o600,
        "zero_dividend.body": 0o600,
        "history.body": 0o600,
        "attempted": 0o600,
    }
    assert probe.run() == 1
    assert "refused=already_attempted" in capsys.readouterr().out
    assert len(probe.requests) == 3


@pytest.mark.parametrize("cap", [-1, 0, 2, 4])
def test_extra_calls_refused_before_install_or_egress(
    probe: Probe,
    capsys: pytest.CaptureFixture[str],
    cap: int,
) -> None:
    assert probe.run(cap) == 1
    assert capsys.readouterr().out.strip() == "refused=call_cap_exceeded"
    assert probe.guards == probe.gateway_calls == 0
    assert not list(probe.capture.iterdir())


@pytest.mark.parametrize(
    "arguments",
    [
        ["--max-calls", "fixture-only-value"],
        ["--max-calls"],
        ["--unknown=999994.SH"],
        ["999995.SZ"],
    ],
)
def test_cli_parse_failures_emit_only_fixed_diagnostic(
    probe: Probe, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--samples", str(probe.manifest), *arguments])
    assert exc.value.code == 2
    assert capsys.readouterr() == ("", "refused=cli_arguments_invalid\n")
    assert probe.guards == probe.gateway_calls == 0
    assert not list(probe.capture.iterdir())


def test_malformed_manifest_emits_only_fixed_diagnostic(
    probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    probe.manifest.chmod(0o600)
    probe.manifest.write_text('{"samples":{"dividend":"999994.SH" "fixture-only-value"}}')
    probe.manifest.chmod(0o400)

    assert cli.main(["--samples", str(probe.manifest)]) == 1
    assert capsys.readouterr() == ("refused=sample_file_invalid\n", "")
    assert probe.guards == probe.gateway_calls == 0
    assert not list(probe.capture.iterdir())


@pytest.mark.parametrize(
    ("samples", "reason"),
    [
        ({"dividend": "999991.SH", "history": "999991.SZ"}, "duplicate_sample"),
        ({"dividend": "999991.BJ"}, "sample_file_invalid"),
        ({"history": "999991.SH", "extra": "999992.SH"}, "sample_file_invalid"),
    ],
)
def test_scope_rejects_unapproved_shape(
    probe: Probe,
    capsys: pytest.CaptureFixture[str],
    samples: dict[str, str],
    reason: str,
) -> None:
    probe.write(samples=samples)
    assert probe.run() == 1
    assert capsys.readouterr().out.strip() == f"refused={reason}"
    assert probe.guards == probe.gateway_calls == 0


@pytest.mark.parametrize("attribute", ["STOP", "SHARED", "LISTED", "ROUTINE", "DATABASE"])
def test_existing_halt_stops_before_gateway(
    probe: Probe,
    capsys: pytest.CaptureFixture[str],
    attribute: str,
) -> None:
    paths = {
        "STOP": daily_lists.STOP,
        "SHARED": daily_lists.HALT,
        "LISTED": daily_bars.HALT,
        "ROUTINE": daily_bars.ROUTINE_HALT,
    }
    if attribute == "DATABASE":
        probe.uncertain = True
    else:
        paths[attribute].touch()
    assert probe.run() == 1
    assert "refused=halt_present" in capsys.readouterr().out
    assert probe.gateway_calls == 0
    assert not list(probe.capture.iterdir())


@pytest.mark.parametrize("missing", ["inactive", "vault", "lease", "scope", "owner", "expiry"])
def test_authority_refused_before_gateway(
    probe: Probe,
    capsys: pytest.CaptureFixture[str],
    missing: str,
) -> None:
    if missing == "inactive":
        probe.bound = None
    elif missing == "vault":
        probe.credential_error = True
    elif missing == "lease":
        probe.lease = None
    elif missing == "scope":
        probe.universe.remove(CODES["history"])
    elif missing == "owner":
        probe.owners.clear()
    else:
        probe.now += dt.timedelta(minutes=1)
    assert probe.run() == 1
    output = capsys.readouterr().out
    assert "refused=" in output
    assert "private vault diagnostic" not in output
    assert probe.gateway_calls == 0
    assert not list(probe.capture.iterdir())


@pytest.mark.parametrize("file", ["writable", "symlink", "duplicate_key", "output_permissions"])
def test_protected_files_required(probe: Probe, file: str) -> None:
    if file == "writable":
        probe.manifest.chmod(0o600)
    elif file == "symlink":
        real = probe.manifest.rename(probe.manifest.with_name("other.json"))
        probe.manifest.symlink_to(real)
    elif file == "duplicate_key":
        probe.manifest.chmod(0o600)
        probe.manifest.write_text('{"samples": {}, "samples": {}}')
        probe.manifest.chmod(0o400)
    else:
        probe.capture.chmod(0o755)
    assert probe.run() == 1
    assert probe.gateway_calls == 0


@pytest.mark.parametrize("change", ["pause", "halt", "removed", "revoked"])
def test_late_authority_failure_keeps_spent_marker_without_sending(
    probe: Probe,
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    if change == "pause":
        probe.pause = True
    elif change == "halt":
        probe.before_wire = daily_bars.ROUTINE_HALT.touch
    elif change == "removed":
        probe.before_wire = probe.manifest.unlink
    else:

        def revoke() -> None:
            probe.bound = None

        probe.before_wire = revoke
    assert probe.run() == 1
    assert probe.gateway_calls == 1
    assert not probe.requests
    assert (probe.capture / "attempted").exists()
    assert '"attempts": 1' in capsys.readouterr().out


def test_non_200_counted_once_and_preserved(
    probe: Probe,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def reply(path: str) -> tuple[int, bytes]:
        if "999991" in path:
            return 503, b'{"message":"fake vendor error 999991.SH"}'
        return Probe.reply(path)

    probe.response = reply
    assert probe.run() == 1
    output = capsys.readouterr().out
    assert "fake vendor error" not in output
    records = list(map(json.loads, output.splitlines()))
    assert [row["attempts"] for row in records] == [1, 2, 3]
    assert [row["http_status"] for row in records] == [503, 200, 200]
    assert (probe.capture / "dividend.body").is_file()
    assert len(probe.requests) == len(set(probe.requests)) == 3


def test_unreadable_response_cannot_repeat(
    probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    probe.response = lambda _: (200, b"synthetic malformed body")
    assert probe.run() == 1
    assert (probe.capture / "dividend.body").read_bytes() == b"synthetic malformed body"
    assert probe.run() == 1
    assert len(probe.requests) == 1
    assert "synthetic malformed body" not in capsys.readouterr().out


def test_scalar_200_is_not_a_zero_dividend(
    probe: Probe, capsys: pytest.CaptureFixture[str]
) -> None:
    probe.write(samples={"zero_dividend": "999992.SZ"})
    probe.response = lambda _: (200, b"null")
    assert probe.run(1) == 1
    assert json.loads(capsys.readouterr().out)["result"] == "invalid_payload"


def test_concurrent_capture_keeps_first_claim(
    probe: Probe,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @contextmanager
    def after_opening_state(_: object) -> Iterator[object]:
        (probe.capture / "attempted").touch(mode=0o600)
        yield probe.lease

    monkeypatch.setattr(egress, "single_egress", after_opening_state)
    assert probe.run() == 1
    assert probe.gateway_calls == 0
