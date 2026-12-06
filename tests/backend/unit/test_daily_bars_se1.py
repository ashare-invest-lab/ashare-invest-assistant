"""Fictional responses and in-memory DB/Redis fakes. No service or network fixtures."""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import json
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, create_autospec

import pytest
from sqlalchemy import Connection, Engine
from sqlalchemy.sql import Select
from sqlalchemy.sql.dml import Insert, Update
from sqlalchemy.sql.elements import TextClause

from app.cli import daily_bars_se1 as se1
from app.cli.__main__ import COMMANDS
from app.config import Settings
from app.db.tables.licences import data_licence_events, user_data_licences
from app.ingest import daily_bars, egress, netguard
from app.ingest.state import Priority, next_quota_resume
from app.ingest.upstream import classify

NOW = dt.datetime(2026, 12, 1, 10, tzinfo=dt.UTC)
DAY = dt.date(2026, 12, 1)
CODE = "688000.SH"  # Fictional instrument in an accepted SH code range.
OWNER = uuid.UUID(int=1)
LICENCE = uuid.UUID(int=2)
FICTIONAL_VALUE = "fake fixture value / 不是真许可"
MAIRUI_GET = egress.mairui_get


@dataclass
class World:
    root: Path
    stops: se1.StopPaths
    engine: Mock
    conn: Mock
    wire: Mock
    write: Mock
    redis: Mock
    settings: Settings
    lease: Mock
    grant: Mock
    now: dt.datetime = NOW
    paused: dt.datetime | None = None
    licence_status: str = "active"
    prior_retry: dt.datetime | None = None
    escalated_at: dt.datetime | None = None
    halted: list[dict[str, object]] = field(default_factory=list)
    pending: list[dict[str, str]] = field(default_factory=lambda: [
        {"status": "pending", "batch_kind": "backfill", "id": str(i)} for i in range(9)
    ])
    writes: list[object] = field(default_factory=list)

    @property
    def out(self) -> Path:
        return self.root / "result"

    @property
    def ledger(self) -> Path:
        return self.root / "canonical" / se1.SENT

    @property
    def listed(self) -> Path:
        return self.root / "listed"

    def assert_no_halts(self) -> None:
        paths = (self.stops.routine, self.stops.shared, self.listed)
        assert not any(path.exists() for path in paths)
        assert not self.halted

    def cli(self, *args: str, out: Path | None = None) -> int:
        return se1.main(
            ["--code", CODE, "--trade-date", str(DAY),
             "--receipt-dir", str(out or self.out), *args],
            settings=self.settings, engine=self.engine, ledger=self.ledger, stops=self.stops,
            clock=lambda: self.now,
        )

    def scalar(self, stmt: Select) -> object:
        columns = list(stmt.selected_columns.keys())
        if columns == ["paused_until"]:
            return self.paused
        if columns == ["is_open"]:
            return True
        assert columns == ["max"]
        return self.prior_retry

    def execute(self, stmt: Select | Insert | Update | TextClause, *_args: object) -> Mock:
        if isinstance(stmt, (Insert, Update)):
            assert stmt.table in (user_data_licences, data_licence_events)
            self.writes.append(stmt.table)
            if isinstance(stmt, Update):
                params = stmt.compile().params
                if "greatest_1" in params:
                    self.paused = params["greatest_1"]
                if "status" in params:
                    self.licence_status = params["status"]
            return Mock(**{"scalar_one.return_value": LICENCE})
        if isinstance(stmt, TextClause):
            return Mock(**{
                "scalar_one_or_none.return_value": self.escalated_at,
                "scalars.return_value": [],
            })
        columns = list(stmt.selected_columns.keys())
        if "stats" in columns:
            return Mock(**{"mappings.return_value": self.halted})
        if columns == ["is_open"]:
            return Mock(**{"scalar_one_or_none.return_value": True})
        if columns == ["id"]:
            result = Mock()
            result.first.return_value = (LICENCE,)
            result.scalars.return_value.all.return_value = [OWNER]
            return result
        assert "status" in columns
        row = SimpleNamespace(
            status=self.licence_status, tier="free", held=None, paused_until=self.paused,
            expires_on=None,
            deleted_at=None, per_minute_limit_override=None,
        )
        return Mock(**{"first.return_value": row})


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    conn = create_autospec(Connection, instance=True)
    engine = create_autospec(Engine, instance=True)
    conn.engine = engine
    engine.connect.return_value = nullcontext(conn)
    engine.begin.return_value = nullcontext(conn)
    conn.begin.return_value = nullcontext()
    wire = Mock(return_value=(200, [{
        "t": str(DAY), "o": 10, "h": 12, "l": 9, "c": Decimal("10.123456789123456789"),
        "v": Decimal("3.12"), "a": 3000, "sf": 0, "code": CODE,
    }]))
    grant = Mock(return_value=daily_bars.DailyBarsGrant(
        OWNER, LICENCE, uuid.UUID(int=3), NOW - dt.timedelta(days=1),
        NOW + dt.timedelta(days=1), "fictional digest",
    ))
    redis = Mock(**{"exists.return_value": 0})
    lease = Mock(return_value=nullcontext(Mock(spec=egress.EgressLease)))
    world = World(
        tmp_path, se1.StopPaths(tmp_path / "STOP", tmp_path / "shared", tmp_path / "routine"),
        engine, conn, wire, Mock(), redis, Settings(_env_file=None, daily_bars_source="mairui"),
        lease, grant,
    )
    conn.execute.side_effect = world.execute
    conn.scalar.side_effect = world.scalar
    elapsed = 0.0

    def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(se1, "_attempted", False)
    monkeypatch.setattr(daily_bars, "HALT", world.listed)
    monkeypatch.setattr(se1.jobs, "_redis", Mock(return_value=redis))
    monkeypatch.setattr(se1, "upsert_daily_bars", world.write)
    monkeypatch.setattr(daily_bars, "read_daily_bars_grant", grant)
    monkeypatch.setattr(se1.daily_lists, "credential", Mock(return_value=FICTIONAL_VALUE))
    monkeypatch.setattr(egress, "single_egress", lease)
    monkeypatch.setattr(egress, "_lease_is_valid", Mock(return_value=True))
    monkeypatch.setattr(egress, "get_settings", lambda: SimpleNamespace(
        redis_url="redis://127.0.0.1", health_check_timeout_s=1, ingest_paused_key="test:paused",
    ))
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: redis)
    monkeypatch.setattr(egress.pacing, "pause", lambda _engine: None)
    monkeypatch.setattr(egress.pacing, "reserve", lambda *_args, **_kwargs: egress.pacing.Slot(
        uuid.uuid4(), NOW, (),
    ))
    monkeypatch.setattr(egress.pacing, "mark_wire", lambda *_args: None)
    monkeypatch.setattr(egress.pacing, "settle", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(egress, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep))
    monkeypatch.setattr(netguard, "egress_window", Mock(return_value=nullcontext()))
    real_get = partial(MAIRUI_GET, transport=wire)
    monkeypatch.setattr(egress, "mairui_get", Mock(side_effect=real_get))
    return world


def test_dry_run(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert COMMANDS["daily-bars-se1"] is se1.main
    assert world.cli() == 0
    assert "window=2026-12-01..2026-12-01 estimated_calls=1" in capsys.readouterr().out
    world.wire.assert_not_called()
    world.lease.assert_not_called()
    se1.daily_lists.credential.assert_not_called()
    world.write.assert_not_called()
    assert not world.writes
    assert not world.ledger.exists()
    assert not world.out.exists()


def test_keeps_receipt_and_refuses_second_attempt(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _, body = world.wire.return_value
    body[0].update({
        "echo": f"url/{FICTIONAL_VALUE}?id={LICENCE}",
        "AUTHORIZATION": "fixture only",
        "secret": "fixture only",
        "nested": {"licence_id": str(LICENCE)},
    })
    receipt = world.out / se1.RESPONSE
    parse = daily_bars.parse_history

    def parse_saved(code: str, start: dt.date, end: dt.date, saved: object) -> object:
        assert world.ledger.exists()
        assert (world.out / se1.SENT).exists()
        assert saved == json.loads(receipt.read_text(), parse_float=Decimal)
        assert saved != body
        return parse(code, start, end, saved)

    monkeypatch.setattr(daily_bars, "parse_history", parse_saved)
    assert world.cli("--apply") == 0
    marker = world.out / se1.SENT
    assert marker.stat().st_mode & 0o777 == 0o600
    assert receipt.stat().st_mode & 0o777 == 0o600
    payload = receipt.read_text()
    for sensitive in (FICTIONAL_VALUE, str(LICENCE), "authorization", "secret", "licence_id"):
        assert sensitive not in payload.lower()
    world.wire.assert_called_once_with(
        f"/hsstock/history/{CODE}/d/n/", FICTIONAL_VALUE, "?st=20261201&et=20261201",
        decimal=True,
    )
    kwargs = egress.mairui_get.call_args.kwargs
    assert kwargs["stop"] == world.stops.stop
    assert kwargs["halt"] == world.stops.shared
    assert kwargs["priority"] == Priority.P1
    written = world.write.call_args
    assert written.kwargs == {"source": "mairui", "licence_id": LICENCE, "fetched_at": NOW}
    assert written.args[1].bars[0].volume == Decimal(312)
    assert written.args[1].bars[0].close == Decimal("10.123456789123456789")
    assert world.cli("--apply") == 1
    assert "already_attempted" in capsys.readouterr().out
    # Emulate a fresh CLI process, including a different response directory.
    monkeypatch.setattr(se1, "_attempted", False)
    assert world.cli("--apply", out=world.root / "other") == 1
    assert world.wire.call_count == 1


@pytest.mark.parametrize(
    ("gate", "reason"),
    [
        ("stop", "stop_present"), ("shared", "shared_halt_present"),
        ("routine", "routine_halt_present"), ("routine_db", "routine_db_halt_present"),
        ("paused", "licence_cooldown"), ("prior_retry", "licence_cooldown"),
        ("escalated_at", "licence_cooldown"), ("redis", "ingest_paused"),
        ("lease", "single_egress_not_held"), ("grant", "data_licence_unavailable"),
        ("early", "trade_date_not_final"),
    ],
)
def test_sends_zero_when_blocked(
    world: World, gate: str, reason: str, capsys: pytest.CaptureFixture[str],
) -> None:
    if gate == "routine_db":
        world.halted.append({
            "batch_kind": "daily", "window_trading_days": None, "trade_date": DAY,
            "created_at": NOW, "stats": {}, "user_id": OWNER, "batch_seq": 0,
            "idempotency_key": f"{OWNER}:{DAY}:None:daily:0",
        })
    elif gate in {"paused", "prior_retry", "escalated_at"}:
        setattr(world, gate, NOW + dt.timedelta(minutes=1))
    elif gate == "redis":
        world.redis.exists.return_value = 1
    elif gate == "lease":
        world.lease.return_value = nullcontext(None)
    elif gate == "grant":
        world.grant.return_value = None
    elif gate == "early":
        world.now = NOW - dt.timedelta(hours=4)
    else:
        getattr(world.stops, gate).touch()
    assert world.cli("--apply") == 1
    assert reason in capsys.readouterr().out
    world.wire.assert_not_called()
    world.write.assert_not_called()
    assert not world.writes
    assert not world.ledger.exists()


def test_listed_halts_and_nine_pending_are_untouched(world: World) -> None:
    listed = world.listed
    listed.write_text("halt fixture")
    listed_row = {"batch_kind": "backfill", "status": "halted", "trade_date": DAY, "stats": {}}
    world.halted.append(listed_row)
    pending = [row.copy() for row in world.pending]
    assert world.cli("--apply") == 0
    assert world.wire.call_count == 1
    assert listed.read_text() == "halt fixture"
    assert world.halted == [listed_row]
    assert world.pending == pending
    assert not world.writes


@pytest.mark.parametrize(
    ("status", "body", "signal"),
    [
        (200, {"error": "101: 当日额度已用完"}, "quota"),
        (200, {"error_code": 102}, "invalid"),
        (200, {"error_code": 103}, "ip_limited"),
        (429, "103: throttled", "ip_limited"),
        (503, {"error": "请求过于频繁"}, "rate_limited"),
        (503, "fictional service unavailable", "server_error"),
        (502, {"error": "fictional gateway failure"}, "server_error"),
        (403, {"error": "fixture denial"}, "not_entitled"),
    ],
)
def test_upstream_response_is_saved_then_settled(
    world: World, status: int, body: object, signal: str, capsys: pytest.CaptureFixture[str],
) -> None:
    world.wire.return_value = status, body
    assert world.cli("--apply") == 1
    assert json.loads((world.out / se1.RESPONSE).read_text()) == body
    world.assert_no_halts()
    assert f"stage=upstream_response reason=daily_bars_{signal}" in capsys.readouterr().out
    if signal in {"ip_limited", "invalid"}:
        assert data_licence_events in world.writes
    if signal == "invalid":
        assert world.licence_status == "invalid"
        assert world.paused is None
    elif signal == "not_entitled":
        assert not world.writes
        assert world.paused is None
        assert world.licence_status == "active"
    else:
        assert user_data_licences in world.writes
        assert world.paused is not None
        assert world.paused > NOW
        if signal == "quota":
            cfg = world.settings.business.ingest.licences
            assert world.paused == next_quota_resume(NOW, cfg.quota_resume_at)
    assert world.cli("--apply") == 1
    assert "already_attempted" in capsys.readouterr().out
    world.wire.assert_called_once()
    world.write.assert_not_called()


@pytest.mark.parametrize(
    ("body", "diagnostic"),
    [
        ({"unexpected": "mapping"}, "stage=response_format reason=daily_bars_payload_invalid"),
        ([{"t": str(DAY), "sf": 0}], "stage=parse_history reason=daily_bars_payload_invalid"),
        ([{"t": "2026-11-30"}], "stage=parse_history reason=target_date_missing"),
        ([{"t": str(DAY), "sf": 9}], "stage=parse_history reason=daily_bars_sf_unknown"),
    ],
)
def test_single_ticket_response_failure_keeps_receipt(
    world: World, body: object, diagnostic: str, capsys: pytest.CaptureFixture[str],
) -> None:
    world.wire.return_value = 200, body
    assert world.cli("--apply") == 1
    assert diagnostic in capsys.readouterr().out
    assert json.loads((world.out / se1.RESPONSE).read_text()) == body
    world.assert_no_halts()
    assert not world.writes
    assert world.cli("--apply") == 1
    assert world.wire.call_count == 1
    world.write.assert_not_called()


def test_receipt_survives_upsert_failure(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.write.side_effect = RuntimeError("fictional storage failure")
    assert world.cli("--apply") == 1
    assert "stage=upsert_daily_bars reason=daily_bars_write_failed" in capsys.readouterr().out
    saved = json.loads((world.out / se1.RESPONSE).read_text(), parse_float=Decimal)
    replayed = daily_bars.parse_history(CODE, DAY, DAY, saved)
    assert replayed.bars == world.write.call_args.args[1].bars
    world.assert_no_halts()
    assert not world.writes
    assert world.cli("--apply") == 1
    assert world.wire.call_count == 1
    world.write.assert_called_once()


@pytest.mark.parametrize("limited", [False, True])
def test_receipt_failure_keeps_ledger_and_settles_response(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *,
    limited: bool,
) -> None:
    if limited:
        world.wire.return_value = 429, "103: throttled"
    write_once = se1._write_once

    def fail_receipt(path: Path, payload: bytes) -> None:
        if path.name == se1.RESPONSE:
            if limited:
                # Unexpected observer exceptions must also leave settlement intact.
                raise RuntimeError("fictional observer failure")
            raise OSError("fictional filesystem failure")
        write_once(path, payload)

    monkeypatch.setattr(se1, "_write_once", fail_receipt)
    assert world.cli("--apply") == 1
    output = capsys.readouterr().out
    assert "stage=receipt_write reason=response_receipt_failed" in output
    if limited:
        assert "stage=upstream_response reason=daily_bars_ip_limited" in output
        assert world.paused is not None
        assert world.paused > NOW
        assert data_licence_events in world.writes
    else:
        assert not world.writes
    assert world.ledger.is_file()
    assert not (world.out / se1.RESPONSE).exists()
    world.assert_no_halts()
    assert world.cli("--apply") == 1
    world.wire.assert_called_once()
    world.write.assert_not_called()


def test_metadata_write_failure_retains_body(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    write_once = se1._write_once

    def fail_metadata(path: Path, payload: bytes) -> None:
        if path.name == se1.RESPONSE_META:
            raise OSError("fictional filesystem failure")
        write_once(path, payload)

    monkeypatch.setattr(se1, "_write_once", fail_metadata)
    assert world.cli("--apply") == 1
    output = capsys.readouterr().out
    assert "stage=receipt_write reason=response_receipt_failed sent=1" in output
    assert f"fetched_at={NOW.isoformat()}" in output
    saved = json.loads((world.out / se1.RESPONSE).read_text(), parse_float=Decimal)
    assert daily_bars.parse_history(CODE, DAY, DAY, saved).bars[0].volume == Decimal(312)
    world.assert_no_halts()
    assert world.cli("--apply") == 1
    world.wire.assert_called_once()
    world.write.assert_not_called()


@pytest.mark.parametrize(("mode", "reason"), [
    ("changed", "response_receipt_changed"), ("unreadable", "response_receipt_unreadable"),
])
def test_receipt_read_failure_does_not_retry(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    mode: str, reason: str,
) -> None:
    load = se1.Receipt.load

    def fail_read(receipt: se1.Receipt) -> object:
        if mode == "unreadable":
            raise OSError("fictional filesystem failure")
        receipt.path.write_text("[]")
        return load(receipt)

    monkeypatch.setattr(se1.Receipt, "load", fail_read)
    assert world.cli("--apply") == 1
    assert f"stage=receipt_read reason={reason} sent=1" in capsys.readouterr().out
    assert (world.out / se1.RESPONSE_META).is_file()
    world.assert_no_halts()
    assert world.cli("--apply") == 1
    assert "already_attempted" in capsys.readouterr().out
    world.wire.assert_called_once()
    world.write.assert_not_called()


def test_receipt_survives_failed_cooldown_persistence(
    world: World, capsys: pytest.CaptureFixture[str],
) -> None:
    world.wire.return_value = 429, "103: throttled"

    def fail_pause(stmt: Select | Insert | Update | TextClause, *args: object) -> Mock:
        if isinstance(stmt, Update) and stmt.table is user_data_licences:
            raise RuntimeError("fictional storage failure")
        return world.execute(stmt, *args)

    world.conn.execute.side_effect = fail_pause
    assert world.cli("--apply") == 1
    assert json.loads((world.out / se1.RESPONSE).read_text()) == "103: throttled"
    assert "stage=upstream_settlement reason=backoff_persist_failed sent=1" in capsys.readouterr().out
    world.assert_no_halts()
    assert world.cli("--apply") == 1
    assert "already_attempted" in capsys.readouterr().out
    world.wire.assert_called_once()
    world.write.assert_not_called()


def test_receipt_survives_failed_invalid_status_persistence(
    world: World, capsys: pytest.CaptureFixture[str],
) -> None:
    world.wire.return_value = 102, {"authorization": FICTIONAL_VALUE, "error": "102: invalid"}

    def fail_invalid(stmt: Select | Insert | Update | TextClause, *args: object) -> Mock:
        if isinstance(stmt, Update) and stmt.table is user_data_licences:
            raise RuntimeError("fictional storage failure")
        return world.execute(stmt, *args)

    world.conn.execute.side_effect = fail_invalid
    assert world.cli("--apply") == 1
    assert "stage=upstream_settlement reason=core_denied sent=1" in capsys.readouterr().out
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == {"error": "102: invalid"}
    assert world.licence_status == "active"
    assert world.stops.shared.read_bytes() == b"licence_status_persist_failed"
    assert not world.stops.routine.exists()
    assert not world.listed.exists()
    assert world.cli("--apply") == 1
    assert "shared_halt_present" in capsys.readouterr().out
    world.wire.assert_called_once()
    world.write.assert_not_called()


@pytest.fixture
def https_reply(world: World, monkeypatch: pytest.MonkeyPatch) -> Mock:
    # Exercise the production decode branch with an entirely synthetic wire.
    monkeypatch.setattr(egress, "mairui_get", MAIRUI_GET)
    address = ("192.0.2.1", 443)
    fake_socket = SimpleNamespace(
        AF_INET=2, SOCK_STREAM=1, socket=Mock(),
        getaddrinfo=Mock(return_value=[(2, 1, 0, "", address)]),
    )
    fake_http = Mock()
    fake_http.getresponse.return_value.status = 200
    monkeypatch.setattr(egress, "socket", fake_socket)
    monkeypatch.setattr(egress, "ssl", SimpleNamespace(create_default_context=Mock()))
    monkeypatch.setattr(netguard, "register_resolved_ip", Mock())
    monkeypatch.setattr(egress.http.client, "HTTPSConnection", Mock(return_value=fake_http))
    return fake_http


def test_wire_observer_retains_malformed_json(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str],
) -> None:
    payload = "malformed fixture " + FICTIONAL_VALUE
    https_reply.getresponse.return_value.read.return_value = payload.encode()

    assert world.cli("--apply") == 1
    assert "stage=response_format reason=daily_bars_payload_invalid" in capsys.readouterr().out
    assert json.loads((world.out / se1.RESPONSE).read_text()) == "malformed fixture [REDACTED]"
    world.assert_no_halts()
    assert world.ledger.is_file()
    assert world.cli("--apply") == 1
    https_reply.request.assert_called_once()
    world.write.assert_not_called()


@pytest.mark.parametrize(("body", "signal"), [
    ("503: 请求过于频繁", "rate_limited"), ("fictional outage", "server_error"),
    ("Redis history miss", "data_missing"),
])
def test_wire_text_503_retains_classification(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str], body: str, signal: str,
) -> None:
    response = https_reply.getresponse.return_value
    response.status = 503
    response.read.return_value = body.encode()

    assert world.cli("--apply") == 1
    output = capsys.readouterr().out
    assert f"stage=upstream_response reason=daily_bars_{signal} http=503 sent=1" in output
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == body
    assert (world.paused is not None and world.paused > NOW) == (signal != "data_missing")
    assert world.cli("--apply") == 1
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


@pytest.mark.parametrize("code", [101, 102, 103])
@pytest.mark.parametrize("shape", ["integer", "decimal", "field", "message"])
def test_http_200_wire_business_code(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str],
    code: int, shape: str,
) -> None:
    payload = {
        "integer": str(code), "decimal": f"{code}.00",
        "field": json.dumps({"code": code}), "message": f"错误码:{code}",
    }[shape]
    https_reply.getresponse.return_value.read.return_value = payload.encode()

    assert world.cli("--apply") == 1
    output = capsys.readouterr().out
    signal = {101: "quota", 102: "invalid", 103: "ip_limited"}[code]
    assert f"stage=upstream_response reason=daily_bars_{signal}" in output
    assert "stage=response_format" not in output
    if code == 102:
        assert world.licence_status == "invalid"
        assert data_licence_events in world.writes
        assert world.paused is None
    elif code == 101:
        cfg = world.settings.business.ingest.licences
        assert world.paused == next_quota_resume(NOW, cfg.quota_resume_at)
    else:
        assert world.paused is not None
        assert world.paused > NOW
        assert data_licence_events in world.writes
    if shape in {"integer", "decimal"}:
        assert classify(200, json.loads(payload, parse_float=Decimal)) == signal
    world.assert_no_halts()
    assert (world.out / se1.RESPONSE).is_file()
    assert world.ledger.is_file()
    assert world.cli("--apply") == 1
    https_reply.request.assert_called_once()
    world.write.assert_not_called()


@pytest.mark.parametrize(("depth", "leaf"), [(2000, "0"), (10000, "103")])
def test_http_200_undecodable_nesting_stays_in_response_format(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str], depth: int, leaf: str,
) -> None:
    payload = "[" * depth + leaf + "]" * depth
    https_reply.getresponse.return_value.read.return_value = payload.encode()

    assert world.cli("--apply") == 1
    output = capsys.readouterr().out
    receipt = world.out / se1.RESPONSE
    assert "stage=response_format" in output
    assert receipt.is_file()
    assert "stage=receipt_write" not in output
    assert "se1_failed_no_retry" not in output
    assert "sent=1" in output
    content = receipt.read_bytes()
    recovered = json.loads(content)
    if isinstance(recovered, str):
        assert recovered == payload
    else:
        assert content == payload.encode() + b"\n"
    meta = json.loads((world.out / se1.RESPONSE_META).read_bytes())
    assert meta["sha256"] == hashlib.sha256(content).hexdigest()
    assert meta["fetched_at"] == NOW.isoformat()
    assert world.ledger.is_file()
    assert world.cli("--apply") == 1
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    assert not world.writes
    world.write.assert_not_called()


def test_http_200_daily_bar_values_are_not_business_codes(
    world: World, https_reply: Mock,
) -> None:
    row = {"t": str(DAY), "o": 102, "h": 103, "l": 101, "c": 102, "v": 103, "a": 101, "sf": 0}
    https_reply.getresponse.return_value.read.return_value = json.dumps([row]).encode()

    assert world.cli("--apply") == 0
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == [row]
    world.write.assert_called_once()
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    assert not world.writes


def test_deep_decoded_response_receipt_is_redacted(
    world: World, capsys: pytest.CaptureFixture[str],
) -> None:
    body: object = {"authorization": "fixture only", "echo": FICTIONAL_VALUE}
    for _ in range(2000):
        body = [body]
    world.wire.return_value = 200, body

    assert world.cli("--apply") == 1
    output = capsys.readouterr().out
    assert "stage=response_format" in output
    assert "stage=receipt_write" not in output
    content = (world.out / se1.RESPONSE).read_text()
    assert content == "[" * 2000 + '{"echo":"[REDACTED]"}' + "]" * 2000 + "\n"
    world.wire.assert_called_once()
    world.assert_no_halts()
    assert not world.writes
    world.write.assert_not_called()


@pytest.mark.parametrize(("member", "encoding"), [
    ('"authorization"', "utf-8"), ('"secret"', "utf-8"), ('"licence"', "utf-8"),
    ('"refreshToken"', "utf-8"), ('"x-api-key"', "utf-8"),
    (r'"\u0061uthorization"', "utf-8"), ('"authorization"', "utf-16"),
])
def test_undecodable_depth_preserves_sensitive_field_redaction(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str], member: str, encoding: str,
) -> None:
    payload = "[" * 10000 + "{" + member + ': "fictional sensitive value"}' + "]" * 10000
    https_reply.getresponse.return_value.read.return_value = payload.encode(encoding)

    assert world.cli("--apply") == 1
    assert "stage=response_format" in capsys.readouterr().out
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == "[REDACTED]"
    assert (world.out / se1.RESPONSE_META).is_file()
    assert world.cli("--apply") == 1
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    assert not world.writes
    world.write.assert_not_called()


def test_undecodable_depth_redacts_escaped_credential_echo(
    world: World, https_reply: Mock,
) -> None:
    escaped = json.dumps(FICTIONAL_VALUE, ensure_ascii=True)
    payload = "[" * 10000 + '{"echo":' + escaped + "}" + "]" * 10000
    https_reply.getresponse.return_value.read.return_value = payload.encode()

    assert world.cli("--apply") == 1
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == "[REDACTED]"
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


@pytest.mark.parametrize("key", ["access_token", "x-api-key", "licence id"])
def test_fallback_text_redacts_sensitive_assignment(
    world: World, https_reply: Mock, key: str,
) -> None:
    response = https_reply.getresponse.return_value
    response.read.return_value = f"{key}: fictional response value".encode()

    assert world.cli("--apply") == 1
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == "[REDACTED]"
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


def test_malformed_text_with_unbalanced_quotes_redacts_sensitive_member(
    world: World, https_reply: Mock,
) -> None:
    response = https_reply.getresponse.return_value
    response.read.return_value = b'noise " {"authorization": "fictional response value"}'

    assert world.cli("--apply") == 1
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == "[REDACTED]"
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


@pytest.mark.parametrize(("status", "signal"), [
    (503, "server_error"), (502, "server_error"), (429, "ip_limited"), (103, "ip_limited"),
])
def test_undecodable_status_uses_shared_settlement(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str], status: int, signal: str,
) -> None:
    response = https_reply.getresponse.return_value
    response.status = status
    leaf = b'{"token":"fictional response value", "v":103}'
    response.read.return_value = b"[" * 10000 + leaf + b"]" * 10000

    assert world.cli("--apply") == 1
    output = capsys.readouterr().out
    assert f"stage=upstream_response reason=daily_bars_{signal} http={status} sent=1" in output
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == "[REDACTED]"
    assert (world.out / se1.RESPONSE_META).is_file()
    assert world.paused is not None and world.paused > NOW
    assert (data_licence_events in world.writes) == (signal == "ip_limited")
    assert world.cli("--apply") == 1
    assert "already_attempted" in capsys.readouterr().out
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


@pytest.mark.parametrize("payload", [b'[{"v":103,', b'[{"o": NaN, "v": 103}]'])
def test_wire_invalid_json_is_a_single_ticket_format_failure(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str], payload: bytes,
) -> None:
    https_reply.getresponse.return_value.read.return_value = payload

    assert world.cli("--apply") == 1
    assert "stage=response_format reason=daily_bars_payload_invalid" in capsys.readouterr().out
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == payload.decode()
    assert world.cli("--apply") == 1
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    assert not world.writes
    world.write.assert_not_called()


def test_short_content_length_is_a_transport_failure(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str],
) -> None:
    status, body = world.wire.return_value
    payload = json.dumps(body, default=str).encode()
    header = f"HTTP/1.1 {status} OK\r\nContent-Length: {len(payload) + 1}\r\n\r\n".encode()
    response = http.client.HTTPResponse(Mock(makefile=Mock(return_value=BytesIO(header + payload))))
    response.begin()
    https_reply.getresponse.return_value = response

    assert world.cli("--apply") == 1
    assert "stage=transport reason=daily_bars_network" in capsys.readouterr().out
    assert not (world.out / se1.RESPONSE).exists()
    assert world.paused is not None and world.paused > NOW
    assert world.cli("--apply") == 1
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


@pytest.mark.parametrize(("status", "diagnostic"), [
    (200, "stage=response_format reason=response_too_large"),
    (503, "stage=upstream_response reason=daily_bars_server_error"),
    (429, "stage=upstream_response reason=daily_bars_ip_limited"),
])
def test_oversized_response_preserves_read_limit_and_known_status(
    world: World, https_reply: Mock, capsys: pytest.CaptureFixture[str], status: int,
    diagnostic: str,
) -> None:
    response = https_reply.getresponse.return_value
    response.status = status
    response.read.side_effect = lambda limit: b" " * limit

    assert world.cli("--apply") == 1
    assert diagnostic in capsys.readouterr().out
    response.read.assert_called_once_with(16 * 1024 * 1024 + 1)
    assert not (world.out / se1.RESPONSE).exists()
    assert (world.paused is not None and world.paused > NOW) == (status != 200)
    assert world.cli("--apply") == 1
    assert "already_attempted" in capsys.readouterr().out
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


def test_transport_failure_does_not_release_attempt(
    world: World, capsys: pytest.CaptureFixture[str],
) -> None:
    world.wire.side_effect = TimeoutError
    assert world.cli("--apply") == 1
    assert "stage=transport reason=daily_bars_network" in capsys.readouterr().out
    assert world.paused is not None
    assert world.paused > NOW
    world.assert_no_halts()
    assert world.ledger.is_file()
    assert not (world.out / se1.RESPONSE).exists()
    assert world.cli("--apply") == 1
    assert world.wire.call_count == 1
    world.write.assert_not_called()


def test_stop_during_pacing_blocks_wire(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    advance = egress.time.sleep

    def stop_during_sleep(seconds: float) -> None:
        world.stops.stop.touch()
        advance(seconds)

    monkeypatch.setattr(
        egress.pacing, "reserve",
        lambda *_args, **_kwargs: egress.pacing.Wait(NOW, NOW + dt.timedelta(milliseconds=12)),
    )
    monkeypatch.setattr(egress.time, "sleep", stop_during_sleep)
    assert world.cli("--apply") == 1
    world.wire.assert_not_called()
    assert not world.ledger.exists()


def test_stop_during_response_keeps_receipt_without_upsert(world: World) -> None:
    status_body = world.wire.return_value

    def stop_then_reply(*_args: object, **_kwargs: object) -> object:
        world.stops.stop.touch()
        return status_body

    world.wire.side_effect = stop_then_reply
    assert world.cli("--apply") == 1
    assert (world.out / se1.RESPONSE).is_file()
    assert world.cli("--apply") == 1
    assert world.wire.call_count == 1
    world.write.assert_not_called()


@pytest.mark.parametrize("args", [("--code", CODE), ("--max-calls", "2")])
def test_rejects_widening_request(world: World, args: tuple[str, str]) -> None:
    if args[0] == "--code":
        assert world.cli("--apply", *args) == 1
    else:
        with pytest.raises(SystemExit, match="2"):
            world.cli("--apply", *args)
    world.wire.assert_not_called()


@pytest.mark.parametrize("initial", ["f", r"\x66", r"\U00000066", r"\\u0066", r"\\\\u0066"])
def test_fallback_text_redacts_unquoted_escaped_credential_echo(
    world: World, https_reply: Mock, initial: str,
) -> None:
    escaped = json.dumps(FICTIONAL_VALUE, ensure_ascii=True)[1:-1]
    escaped = initial + escaped[1:]
    https_reply.getresponse.return_value.read.return_value = b"echo: " + escaped.encode()

    assert world.cli("--apply") == 1
    receipt = (world.out / se1.RESPONSE).read_bytes()
    assert json.loads(receipt) == "[REDACTED]"
    assert escaped.encode() not in receipt
    assert json.dumps(escaped)[1:-1].encode() not in receipt
    assert FICTIONAL_VALUE.encode() not in receipt
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


@pytest.mark.parametrize("key", [
    "certificate", "cert", "account", "password", "private_key", "private-key", "privatekey",
    "credential", "账号", "证书", "token", "licence",
])
@pytest.mark.parametrize("template", [
    pytest.param('noise "{key}":"fictional response value"', id="quoted"),
    pytest.param("{key}=fictional response value", id="unquoted-equals"),
    pytest.param("{key}: fictional response value", id="unquoted-colon"),
    pytest.param(r'\"{key}\":\"fictional response value\"', id="escaped-quotes"),
    pytest.param(r'\\\"{key}\\\":\\\"fictional response value\\\"', id="nested-escaped-quotes"),
    pytest.param(r"'\u{first:04x}{rest}': fictional response value", id="escaped-key"),
])
def test_fallback_text_redacts_sensitive_aliases(
    world: World, https_reply: Mock, key: str, template: str,
) -> None:
    response = https_reply.getresponse.return_value
    response.read.return_value = template.format(key=key, first=ord(key[0]), rest=key[1:]).encode()

    assert world.cli("--apply") == 1
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == "[REDACTED]"
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()


def test_fallback_text_preserves_nonsensitive_text(world: World, https_reply: Mock) -> None:
    payload = b"service unavailable, retry later"
    https_reply.getresponse.return_value.read.return_value = payload

    assert world.cli("--apply") == 1
    assert json.loads((world.out / se1.RESPONSE).read_bytes()) == payload.decode()
    https_reply.request.assert_called_once()
    world.assert_no_halts()
    world.write.assert_not_called()
