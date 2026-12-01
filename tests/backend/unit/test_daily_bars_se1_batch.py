"""Fictional targets, fake wire/DB/Redis, and tmp_path receipts and attempt ledger."""

# ruff: noqa: S101

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from textwrap import dedent

import pytest
from sqlalchemy import Select

from app.cli import daily_bars_se1 as se1
from app.cli.__main__ import COMMANDS
from app.db.tables.market import daily_bars as bars_table
from app.ingest import egress, netguard
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata import daily_bars_recovery as recovery
from tests.backend.unit.test_daily_bars_se1 import (
    LICENCE,
    NOW,
    OWNER,
    World,
    world,  # noqa: F401 - shared fake service fixture
)

DAY = recovery.DAY
TAG = "se1b-1130"
COMMAND = "daily-bars-se1-batch"
CODES = [f"99999{i}.SH" for i in range(6)]
A, B, C, OTHER = CODES[:4]
FIXTURE_DETAIL = "error detail must stay out of CLI output"


@dataclass
class Batch:
    fake: World
    codes: list[str] = field(default_factory=lambda: [A, B, C])
    licence: str | None = str(LICENCE)
    owners: int = 1
    bars: dict[tuple[str, dt.date, str], dt.datetime] = field(default_factory=dict)

    def scalar(self, stmt: Select) -> object:
        if stmt.get_final_froms() != [bars_table]:
            return self.fake.scalar(stmt)
        params = stmt.compile().params
        return next((
            code for code in params["code_1"]
            if (code, params["trade_date_1"], params["adj_type_1"]) in self.bars
        ), None)

    @property
    def root(self) -> Path:
        return self.fake.ledger.parent

    @property
    def ledger(self) -> Path:
        return self.root / "se1b" / str(DAY)

    @property
    def frozen(self) -> Path:
        return self.ledger / "frozen.json"

    def targets(self) -> dict[str, recovery.OwnerTarget]:
        if not self.owners:
            return {}
        return {str(OWNER): {"codes": self.codes, "licence_id": self.licence}}

    def digest(self, tag: str = TAG) -> str:
        return recovery.digest(DAY, tag, self.targets())

    def invoke(
        self, *args: str, out: Path | None = None, explicit: bool = True,
        inject_ledger: bool = True,
    ) -> int:
        assert COMMAND in COMMANDS
        from app.cli import daily_bars_se1_batch as cli

        assert COMMANDS[COMMAND] is cli.main
        output = ["--receipt-dir", str(out or self.fake.out)] if explicit else []
        return cli.main(
            ["--trade-date", str(DAY), *output, *args],
            settings=self.fake.settings, engine=self.fake.engine,
            ledger_root=self.root if inject_ledger else None,
            stops=self.fake.stops, clock=lambda: self.fake.now,
        )

    def apply(
        self, digest: str | None = None, cap: int = 5, *, out: Path | None = None,
    ) -> int:
        return self.invoke(
            "--apply", "--approved-scope", digest or self.digest(), "--max-calls", str(cap),
            out=out,
        )

    def prior(self, meta: object) -> dict[Path, tuple[bytes, int]]:
        self.root.mkdir()
        marker = self.root / se1.SENT
        response = self.root / se1.RESPONSE
        marker.write_bytes(b"fictional reservation\n")
        response.write_bytes(b"[]\n")
        paths = [marker, response]
        if meta is not None:
            path = self.root / se1.RESPONSE_META
            path.write_text(meta if isinstance(meta, str) else json.dumps(meta), encoding="utf-8")
            paths.append(path)
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}

    def marker(self, code: str) -> Path:
        return self.ledger / f"{code}.sent"

    def sent_codes(self) -> list[str]:
        return [call.args[0].split("/")[3] for call in self.fake.wire.call_args_list]


@pytest.fixture
def batch(world: World, monkeypatch: pytest.MonkeyPatch) -> Batch:  # noqa: F811
    batch = Batch(world)
    world.conn.scalar.side_effect = batch.scalar
    monkeypatch.setattr(recovery, "targets", lambda _conn, _day, _now: batch.targets())
    monkeypatch.setattr(recovery, "prior_attempts", lambda _conn, _owner, _day: set())
    world.wire.return_value[1][0].pop("code")
    world.wire.return_value[1][0]["t"] = str(DAY)
    return batch


def test_dry_run_only_estimates(batch: Batch, capsys: pytest.CaptureFixture[str]) -> None:
    assert batch.invoke() == 0
    output = capsys.readouterr().out
    for item in (
        "owners=1", "targets=3", f"digest={batch.digest()}", "estimated_calls=3", "sent=0",
    ):
        assert item in output
    assert not batch.root.exists()
    assert not batch.fake.out.exists()
    batch.fake.lease.assert_not_called()
    batch.fake.wire.assert_not_called()
    se1.daily_lists.credential.assert_not_called()


@pytest.mark.parametrize("dry_run", [True, False], ids=["dry-run", "apply"])
@pytest.mark.parametrize("hour", [16, 18], ids=["early", "final"])
def test_existing_target_row_refuses_before_freeze(
    batch: Batch, capsys: pytest.CaptureFixture[str], *, dry_run: bool, hour: int,
) -> None:
    batch.bars[B, DAY, "none"] = dt.datetime.combine(DAY, dt.time(hour), BEIJING)
    invoke = batch.invoke if dry_run else batch.apply
    assert invoke() == 1
    summary = "" if dry_run else "sent=0 codes=\n"
    assert capsys.readouterr().out == f"{summary}refused: target_row_exists\n"
    batch.fake.wire.assert_not_called()
    batch.fake.write.assert_not_called()
    assert not batch.root.exists()
    assert not batch.fake.out.exists()


def test_target_row_is_rechecked_at_second_wire_gate(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    @contextmanager
    def window(*_args: object) -> Iterator[None]:
        if batch.fake.wire.call_count == 1:
            batch.bars[C, DAY, "none"] = NOW
        yield

    monkeypatch.setattr(netguard, "egress_window", window)
    assert batch.apply() == 1
    assert capsys.readouterr().out == f"sent=1 codes={A}\nrefused: target_row_exists\n"
    assert batch.sent_codes() == [A]
    assert not batch.marker(B).exists()
    assert not (batch.fake.out / B / se1.RESPONSE).exists()
    assert batch.fake.write.call_count == 1


@pytest.mark.parametrize("response_time", [dt.time(17, 9, 59), dt.time(17, 10)])
def test_batch_receipt_finality(
    batch: Batch, response_time: dt.time, capsys: pytest.CaptureFixture[str],
) -> None:
    batch.codes = [A]
    received_at = dt.datetime.combine(DAY, response_time, BEIJING)

    def reply(*_args: object, **_kwargs: object) -> object:
        batch.fake.now = received_at
        return batch.fake.wire.return_value

    batch.fake.wire.side_effect = reply
    status = batch.apply()
    output = capsys.readouterr().out
    assert batch.sent_codes() == [A]
    if response_time < dt.time(17, 10):
        assert (status, output) == (
            1, f"sent=1 codes={A}\nrefused: stage=finality reason=response_before_final\n",
        )
        batch.fake.write.assert_not_called()
    else:
        assert (status, output) == (0, f"sent=1 codes={A}\n")
        batch.fake.write.assert_called_once()
        assert batch.fake.write.call_args.kwargs["fetched_at"] == received_at


def test_sends_sorted_targets_and_persists_frozen_approval(
    batch: Batch, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recovery, "prior_attempts", lambda _conn, _owner, _day: {OTHER})
    batch.codes.reverse()
    digest = batch.digest()
    assert batch.apply(cap=3) == 0
    assert batch.sent_codes() == [A, B, C]
    assert len(list(batch.ledger.glob("*.sent"))) == 3
    assert json.loads(batch.frozen.read_text()) == {
        "tag": TAG, "trade_date": str(DAY), "owner": str(OWNER), "licence_id": str(LICENCE),
        "codes": [A, B, C], "digest": digest, "approved_on": "2026-12-01", "max_calls": 3,
    }
    for code in (A, B, C):
        assert batch.marker(code).exists()
        out = batch.fake.out / code
        assert (out / se1.RESPONSE).exists()
        assert json.loads((out / se1.RESPONSE_META).read_text())["code"] == code
    assert batch.fake.write.call_count == 3
    assert capsys.readouterr().out == f"sent=3 codes={A},{B},{C}\n"
    batch.fake.lease.assert_called_once()
    assert all(call.kwargs["persist_network_backoff"] for call in egress.mairui_get.call_args_list)


@pytest.mark.parametrize("change", ["codes", "digest", "licence", "owners", "beijing_day"])
def test_frozen_scope_cannot_change(
    batch: Batch, change: str, capsys: pytest.CaptureFixture[str],
) -> None:
    batch.fake.now = NOW.replace(hour=12)  # Before midnight in Beijing and in UTC.
    batch.fake.grant.return_value = replace(
        batch.fake.grant.return_value, end=NOW + dt.timedelta(days=2),
    )
    assert batch.apply() == 0
    original = batch.frozen.read_bytes()
    digest = batch.digest()
    if change == "codes":
        batch.codes = [A, OTHER]
        digest = batch.digest()
    elif change == "digest":
        digest = "0" * 64
    elif change == "licence":
        batch.licence = str(uuid.UUID(int=42))
        digest = batch.digest()
    elif change == "owners":
        batch.owners = 0
        digest = batch.digest()
    else:
        batch.fake.now += dt.timedelta(hours=5)  # Same UTC day, next Beijing day.
    assert batch.apply(digest) == 1
    assert "scope_changed" in capsys.readouterr().out
    assert batch.frozen.read_bytes() == original
    assert batch.sent_codes() == [A, B, C]


@pytest.mark.parametrize(("codes", "cap", "used"), [
    (CODES, 5, []),
    ([A], 6, []),
    ([A], 0, []),
    ([A, B, C], 2, []),
    ([A, B, C], 5, CODES[3:]),
])
def test_hard_cap(
    batch: Batch, codes: list[str], cap: int, used: list[str], capsys: pytest.CaptureFixture[str],
) -> None:
    batch.codes = codes
    for code in used:
        batch.ledger.mkdir(parents=True, exist_ok=True)
        batch.marker(code).touch()
    assert batch.apply(cap=cap) == 1
    assert "cap_exceeded" in capsys.readouterr().out
    assert not batch.frozen.exists()
    batch.fake.wire.assert_not_called()


def test_second_attempt_is_refused_in_process_and_with_new_output(
    batch: Batch, capsys: pytest.CaptureFixture[str],
) -> None:
    assert batch.apply() == 0
    assert batch.apply() == 1
    assert batch.apply(out=batch.fake.root / "other") == 1
    assert capsys.readouterr().out.count("already_attempted") == 2
    assert batch.sent_codes() == [A, B, C]


def test_fresh_process_refuses_new_output(batch: Batch) -> None:
    assert batch.apply() == 0
    program = dedent("""
        import sys
        from contextlib import nullcontext
        from pathlib import Path
        from unittest.mock import Mock, patch

        from app.cli import daily_bars_se1_batch as cli
        from app.cli.daily_bars_se1 import StopPaths
        from app.config import Settings
        from tests.backend.unit.test_daily_bars_se1_batch import CODES, DAY, LICENCE, NOW, OWNER

        root, out, digest = sys.argv[1:]
        parent = Path(root).parent
        stops = StopPaths(parent / "STOP", parent / "shared", parent / "routine")
        engine = Mock()
        engine.connect.return_value = nullcontext()
        targets = {str(OWNER): {"codes": CODES[:3], "licence_id": str(LICENCE)}}
        with (
            patch.object(cli.recovery, "targets", return_value=targets),
            patch.object(cli.daily_bars, "read_daily_bars_grant", return_value=None),
            patch.object(cli.egress, "single_egress", return_value=nullcontext(object())),
            patch.object(cli.egress, "mairui_get") as send,
        ):
            status = cli.main(
                ["--trade-date", str(DAY), "--receipt-dir", out, "--apply",
                 "--approved-scope", digest, "--max-calls", "5"],
                engine=engine, settings=Settings(_env_file=None, daily_bars_source="mairui"),
                clock=lambda: NOW, stops=stops, ledger_root=Path(root),
            )
            send.assert_not_called()
        raise SystemExit(status)
    """)
    out = batch.fake.root / "new-process"
    result = subprocess.run(  # noqa: S603 - run a fixed local fake-only program
        [sys.executable, "-c", program, str(batch.root), str(out), batch.digest()],
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 1
    assert "refused: already_attempted" in result.stdout
    assert not out.exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_environment_and_explicit_receipt_dirs_cannot_replace_ledger(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], legacy: bool,
) -> None:
    if legacy:
        batch.prior(None)
    else:
        batch.ledger.mkdir(parents=True)
        batch.marker(B).touch()  # An unknown attempt with neither freeze nor receipt.
    env_out = batch.fake.root / "env-out"
    explicit_out = batch.fake.root / "explicit-out"
    env_out.mkdir()
    explicit_out.mkdir()
    monkeypatch.setattr(se1, "DEFAULT_RECEIPT_DIR", batch.root)
    monkeypatch.setenv("DAILY_BARS_SE1_RECEIPT_DIR", str(env_out))
    flags = ("--apply", "--approved-scope", batch.digest(), "--max-calls", "5")
    assert batch.invoke(*flags, explicit=False, inject_ledger=False) == 1
    assert batch.invoke(*flags, out=explicit_out, inject_ledger=False) == 1
    reason = "prior_ledger_unknown" if legacy else "already_attempted"
    assert capsys.readouterr().out.count(reason) == 2
    assert list(env_out.iterdir()) == list(explicit_out.iterdir()) == []
    batch.fake.wire.assert_not_called()


@pytest.mark.parametrize(("meta", "reason"), [
    ({"code": A, "trade_date": str(DAY)}, "already_attempted"),
    (None, "prior_ledger_unknown"),
    ("invalid json", "prior_ledger_unknown"),
    ([], "prior_ledger_unknown"),
    ({"trade_date": str(DAY)}, "prior_ledger_unknown"),
    ({"code": "../bad", "trade_date": str(DAY)}, "prior_ledger_unknown"),
    ({"code": A, "trade_date": "20261130"}, "prior_ledger_unknown"),
    (f'{{"code":"{A}","code":"{OTHER}","trade_date":"{DAY}"}}', "prior_ledger_unknown"),
    ({"code": A, "trade_date": "2026-12-01"}, None),
    ({"code": OTHER, "trade_date": str(DAY)}, None),
])
def test_legacy_ledger_is_read_only_and_blocks_matching_or_unknown_attempts(
    batch: Batch, capsys: pytest.CaptureFixture[str], meta: object, reason: str | None,
) -> None:
    before = batch.prior(meta)
    if reason:
        assert batch.apply() == 1
        assert reason in capsys.readouterr().out
        batch.fake.wire.assert_not_called()
        assert not batch.frozen.exists()
    else:
        assert batch.apply() == 0
        assert batch.sent_codes() == [A, B, C]
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before} == before
    assert (batch.root / se1.RESPONSE_META).exists() == (meta is not None)


def test_output_cannot_alias_legacy_receipts(
    batch: Batch, capsys: pytest.CaptureFixture[str],
) -> None:
    before = batch.prior({"code": OTHER, "trade_date": str(DAY)})
    batch.fake.out.mkdir()
    (batch.fake.out / A).symlink_to(batch.root, target_is_directory=True)
    assert batch.apply() == 1
    assert "receipt_directory_unsafe" in capsys.readouterr().out
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before} == before
    batch.fake.wire.assert_not_called()


@pytest.mark.parametrize("legacy", [False, True])
def test_new_tag_and_matching_new_digest_cannot_replay_target(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], legacy: bool,
) -> None:
    assert COMMAND in COMMANDS
    from app.cli import daily_bars_se1_batch as cli

    if legacy:
        batch.prior({"code": B, "trade_date": str(DAY)})
    else:
        batch.ledger.mkdir(parents=True)
        batch.marker(B).touch()
    new_tag = "fictional-new-tag"
    monkeypatch.setattr(cli, "TAG", new_tag)
    assert batch.apply(batch.digest(new_tag)) == 1
    assert "already_attempted" in capsys.readouterr().out
    batch.fake.wire.assert_not_called()


@pytest.mark.parametrize("dry_run", [False, True], ids=["apply", "dry-run"])
@pytest.mark.parametrize(("gate", "reason"), [
    ("stop", "stop_present"),
    ("shared", "shared_halt_present"),
    ("routine", "routine_halt_present"),
    ("routine_db", "routine_db_halt_present"),
    ("listed", "listed_halt_present"),
    ("listed_db", "listed_db_halt_present"),
    ("redis", "ingest_paused"),
    ("paused", "licence_cooldown"),
    ("early", "trade_date_not_final"),
    ("window", "history_window_deferred"),
    ("closed", "trade_date_not_open"),
    ("grant", "data_licence_unavailable"),
    ("licence", "data_licence_unavailable"),
])
def test_preflight_refuses_before_any_send(
    batch: Batch, gate: str, reason: str, dry_run: bool, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = batch.fake
    if gate in {"routine_db", "listed_db"}:
        fake.halted.append({
            "batch_kind": "daily" if gate == "routine_db" else "backfill",
            "window_trading_days": None, "trade_date": DAY, "stats": {},
            "created_at": dt.datetime.combine(DAY, dt.time(17, 15), BEIJING),
            "user_id": OWNER, "batch_seq": 0, "idempotency_key": f"{OWNER}:{DAY}:None:daily:0",
        })
    elif gate == "listed":
        fake.listed.touch()
    elif gate == "redis":
        fake.redis.exists.return_value = 1
    elif gate == "paused":
        fake.paused = NOW + dt.timedelta(minutes=1)
    elif gate in {"early", "window"}:
        fake.now = (
            dt.datetime.combine(DAY, dt.time(9, 30), dt.UTC)
            if gate == "early" else NOW - dt.timedelta(minutes=30)
        )
        fake.grant.return_value = replace(
            fake.grant.return_value, start=fake.now - dt.timedelta(minutes=1),
        )
    elif gate == "closed":
        monkeypatch.setattr(se1, "covered", lambda *_: False)
    elif gate == "grant":
        fake.grant.return_value = None
    elif gate == "licence":
        batch.licence = str(uuid.UUID(int=42))
    else:
        getattr(fake.stops, gate).touch()
    invoke = batch.invoke if dry_run else batch.apply
    assert invoke() == 1
    summary = "" if dry_run else "sent=0 codes=\n"
    assert capsys.readouterr().out == f"{summary}refused: {reason}\n"
    fake.wire.assert_not_called()
    fake.write.assert_not_called()
    assert not batch.root.exists()
    assert not fake.out.exists()


@pytest.mark.parametrize(("gate", "reason"), [
    ("legacy", "prior_ledger_unknown"),
    ("marker", "already_attempted"),
    ("frozen", "scope_changed"),
    ("cap", "cap_exceeded"),
])
def test_dry_run_refuses_ledger_or_cap_without_writing(
    batch: Batch, gate: str, reason: str, capsys: pytest.CaptureFixture[str],
) -> None:
    if gate == "legacy":
        batch.prior(None)
    elif gate == "marker":
        batch.ledger.mkdir(parents=True)
        batch.marker(B).touch()
    elif gate == "frozen":
        batch.ledger.mkdir(parents=True)
        batch.frozen.write_text("{}", encoding="utf-8")
    else:
        batch.codes = CODES
    before = {path: path.stat().st_mtime_ns for path in batch.fake.root.rglob("*")}
    assert batch.invoke() == 1
    assert capsys.readouterr().out == f"refused: {reason}\n"
    assert {path: path.stat().st_mtime_ns for path in batch.fake.root.rglob("*")} == before
    batch.fake.lease.assert_not_called()
    batch.fake.wire.assert_not_called()


@pytest.mark.parametrize("dry_run", [False, True], ids=["apply", "dry-run"])
@pytest.mark.parametrize(("prior", "reason"), [
    (None, "prior_outbox_unknown"),
    ({B}, "already_attempted"),
])
def test_prior_outbox_attempt_refuses_before_freeze(
    batch: Batch, prior: set[str] | None, reason: str, dry_run: bool,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    def prior_attempts(conn: object, owner: uuid.UUID, day: dt.date) -> set[str] | None:
        assert (conn, owner, day) == (batch.fake.conn, OWNER, DAY)
        return prior

    monkeypatch.setattr(recovery, "prior_attempts", prior_attempts)
    invoke = batch.invoke if dry_run else batch.apply
    assert invoke() == 1
    summary = "" if dry_run else "sent=0 codes=\n"
    assert capsys.readouterr().out == f"{summary}refused: {reason}\n"
    assert not batch.root.exists()
    assert not batch.fake.out.exists()
    batch.fake.wire.assert_not_called()


@pytest.mark.parametrize(("prior", "reason"), [
    (None, "prior_outbox_unknown"),
    ({C}, "already_attempted"),
])
def test_prior_outbox_is_rechecked_at_second_wire_gate(
    batch: Batch, prior: set[str] | None, reason: str,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    @contextmanager
    def window(*_args: object) -> Iterator[None]:
        if batch.fake.wire.call_count == 1:
            monkeypatch.setattr(recovery, "prior_attempts", lambda _conn, _owner, _day: prior)
        yield

    monkeypatch.setattr(netguard, "egress_window", window)
    assert batch.apply() == 1
    assert capsys.readouterr().out == f"sent=1 codes={A}\nrefused: {reason}\n"
    assert batch.sent_codes() == [A]
    assert not batch.marker(B).exists()


@pytest.mark.parametrize(("flags", "reason"), [
    (["--apply"], "approval_required"),
    (["--apply", "--max-calls", "3"], "approval_required"),
    (["--apply", "--approved-scope", "unused"], "approval_required"),
    (["--apply", "--approved-scope", "wrong", "--max-calls", "3"], "scope_changed"),
    (["--trade-date", "2026-12-01"], "trade_date_not_supported"),
])
def test_requires_allowed_day_and_current_approval(
    batch: Batch, flags: list[str], reason: str, capsys: pytest.CaptureFixture[str],
) -> None:
    assert batch.invoke(*flags) == 1
    assert reason in capsys.readouterr().out
    batch.fake.wire.assert_not_called()


def test_listed_halt_at_second_wire_gate_stops_before_reservation(
    batch: Batch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    @contextmanager
    def window(*_args: object) -> Iterator[None]:
        if batch.fake.wire.call_count == 1:
            batch.fake.listed.touch()
        yield

    monkeypatch.setattr(netguard, "egress_window", window)
    assert batch.apply() == 1
    assert capsys.readouterr().out == f"sent=1 codes={A}\nrefused: listed_halt_present\n"
    assert batch.sent_codes() == [A]
    assert batch.marker(A).exists()
    assert not batch.marker(B).exists()
    assert batch.fake.write.call_count == 1


@pytest.mark.parametrize(("failure", "reason"), [
    ("upstream", "daily_bars_server_error"),
    ("receipt", "response_receipt_failed"),
    ("write", "daily_bars_write_failed"),
    ("transport", "daily_bars_network"),
])
def test_second_target_failure_never_sends_third(
    batch: Batch, failure: str, reason: str, capsys: pytest.CaptureFixture[str],
) -> None:
    fake = batch.fake
    ok = fake.wire.return_value

    def reply(*_args: object, **_kwargs: object) -> object:
        if fake.wire.call_count == 2:
            assert batch.marker(B).exists()
            if failure == "upstream":
                return 503, FIXTURE_DETAIL
            if failure == "receipt":
                (fake.out / B / se1.RESPONSE).touch()
            if failure == "transport":
                raise OSError(FIXTURE_DETAIL)
        return ok

    fake.wire.side_effect = reply
    if failure == "write":
        fake.write.side_effect = [None, RuntimeError(FIXTURE_DETAIL)]
    assert batch.apply() == 1
    output = capsys.readouterr().out
    summary, refusal = output.splitlines()
    unknown = f" unknown={B}" if failure == "transport" else ""
    assert summary == f"sent=2 codes={A},{B}{unknown}"
    assert refusal.startswith("refused: ")
    assert reason in refusal
    assert FIXTURE_DETAIL not in output
    assert batch.sent_codes() == [A, B]
    assert not batch.marker(C).exists()
    assert batch.apply(out=fake.root / "retry") == 1
    assert "already_attempted" in capsys.readouterr().out
    assert batch.sent_codes() == [A, B]
