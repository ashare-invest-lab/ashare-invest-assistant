"""Fictional R4 scope and shared-gate cases with an offline fake transport."""

from __future__ import annotations

import datetime as dt
import socket
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn
from unittest.mock import Mock

import pytest
import yaml
from sqlalchemy import Engine

from app.config_files import IngestConfig
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from tests.backend.unit.r4_egress_contract import Authorization, CallLedger, Readers, StopPaths

NOW = dt.datetime(2026, 12, 1, 10, tzinfo=dt.UTC)
OWNER, LICENCE, AUTHORIZATION, OTHER = (uuid.UUID(int=n) for n in (401, 402, 403, 404))
SUBJECTS = frozenset({"999991.SH", "999992.SH", "999993.SH", "999994.SH"})
FAKE_WIRE_VALUE = ""  # The injected transport accepts this empty placeholder.


@dataclass(frozen=True)
class Example:
    dataset: str
    template: str
    path: str
    code: str
    window: tuple[dt.date, dt.date] | None
    query: str

    def authorization(self, **changes: object) -> Authorization:
        return replace(Authorization(
            authorization_id=AUTHORIZATION,
            kind="r4_reader",
            licence_id=LICENCE,
            user_id=OWNER,
            dataset=self.dataset,
            endpoint_template=self.template,
            subjects=SUBJECTS,
            request_window=self.window,
            max_calls=2,
            not_before=NOW - dt.timedelta(hours=1),
            expires_at=NOW + dt.timedelta(hours=1),
        ), **changes)

    def read(
        self, readers: Readers, grant: Authorization | None, *, subject: str | None = None,
    ) -> egress.EgressResult:
        return getattr(readers, self.dataset)(
            grant, code=self.code if subject is None else subject, window=self.window,
            user_id=OWNER, licence_id=LICENCE,
        )


MONEY = Example(
    "moneyflow", "/hsstock/history/transaction/{code}/", "/hsstock/history/transaction/999991/",
    "999991.SH", (dt.date(2026, 11, 4), dt.date(2026, 12, 1)), "?st=20261104&et=20261201",
)
INCOME = Example(
    "income", "/hsstock/financial/income/{code}/", "/hsstock/financial/income/999992.SH/",
    "999992.SH", (dt.date(2026, 7, 1), dt.date(2026, 10, 31)), "?st=20260701&et=20261031",
)


@dataclass
class FakeEgress:
    readers: Readers
    wire: Mock
    shared_get: Mock
    receipt: Mock
    listed: Path

    def assert_one_send(self, example: Example, *, shared_calls: int = 1) -> None:
        self.wire.assert_called_once_with(
            example.path, FAKE_WIRE_VALUE, example.query, decimal=True,
        )
        assert self.shared_get.call_count == shared_calls
        kwargs = self.shared_get.call_args_list[0].kwargs
        assert kwargs["path"] == example.path
        assert kwargs["query"] == example.query
        assert kwargs["stop"] == self.readers.stops.stop
        assert kwargs["halt"] == self.readers.stops.shared
        assert kwargs["halt"] != self.listed
        self.receipt.assert_called_once_with(self.wire.return_value[1])

    def assert_no_send(self) -> None:
        self.wire.assert_not_called()
        self.receipt.assert_not_called()

    def assert_no_halts(self) -> None:
        stops = self.readers.stops
        paths = (stops.stop, stops.shared, stops.domain, self.listed)
        assert not any(path.exists() for path in paths)


def make_fake_egress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: Engine,
) -> FakeEgress:
    def forbidden(*_args: object, **_kwargs: object) -> NoReturn:
        pytest.fail("R4 must use fake transport without opening a socket or reading a credential")

    # PG uses libpq, not Python's socket functions.
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(daily_lists, "credential", forbidden)

    listed = tmp_path / "mairui-daily-bars.HALTED"
    stops = StopPaths(tmp_path / "STOP", tmp_path / "mairui-daily.HALTED", tmp_path / "domain-flag")
    monkeypatch.setattr(daily_bars, "HALT", listed)
    monkeypatch.setattr(daily_lists, "STOP", stops.stop)
    monkeypatch.setattr(daily_lists, "HALT", stops.shared)
    elapsed = 0.0

    def advance(seconds: float) -> None:
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(egress, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance))
    config_path = Path(__file__).resolve().parents[3] / "config" / "ingest.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cfg = IngestConfig.model_validate(config).licences
    wire = Mock(return_value=(200, []))
    receipt = Mock()
    shared_get = Mock(wraps=egress.mairui_get)
    monkeypatch.setattr(egress, "mairui_get", shared_get)
    return FakeEgress(
        Readers(engine, IngestCore(cfg, engine=engine), lambda: NOW, stops, CallLedger(),
                FAKE_WIRE_VALUE, wire, receipt),
        wire, shared_get, receipt, listed,
    )


@pytest.fixture
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeEgress:
    return make_fake_egress(tmp_path, monkeypatch, Mock(spec=Engine))


@pytest.mark.parametrize("example", [MONEY, INCOME], ids=["moneyflow", "income"])
@pytest.mark.parametrize(
    "reason", ["missing", "expired", "too_early", "wrong_kind", "wrong_licence", "wrong_user",
               "wrong_dataset", "wrong_endpoint", "outside_subjects", "outside_window",
               "max_calls"],
)
def test_scope_refusal_has_no_side_effects(
    offline: FakeEgress, example: Example, reason: str,
) -> None:
    assert example.window is not None
    start, end = example.window
    other = INCOME if example == MONEY else MONEY
    changes = {
        "expired": {"expires_at": NOW},
        "too_early": {"not_before": NOW + dt.timedelta(seconds=1)},
        "wrong_kind": {"kind": "mairui_daily_bars"},
        "wrong_licence": {"licence_id": OTHER},
        "wrong_user": {"user_id": OTHER},
        "wrong_dataset": {"dataset": other.dataset},
        "wrong_endpoint": {"endpoint_template": other.template},
        "outside_window": {"request_window": (start, end - dt.timedelta(days=1))},
        "max_calls": {"max_calls": 1},
    }
    grant = None if reason == "missing" else example.authorization(**changes.get(reason, {}))
    calls = offline.readers.ledger.calls
    if reason == "max_calls":
        calls[AUTHORIZATION] = 1
    before = calls.copy()
    subject = "999995.SH" if reason == "outside_subjects" else None
    with pytest.raises(egress.EgressDenied, match="licence_unavailable"):
        example.read(offline.readers, grant, subject=subject)
    offline.assert_no_send()
    offline.shared_get.assert_not_called()
    assert offline.readers.engine.mock_calls == []  # No lease, row access or pause write.
    assert calls == before
    offline.assert_no_halts()


@pytest.mark.parametrize("gate", ["stop", "shared", "domain"])
def test_stop_or_halt_blocks_both_endpoints(
    offline: FakeEgress, monkeypatch: pytest.MonkeyPatch, gate: str,
) -> None:
    lease = Mock(return_value=nullcontext(egress.EgressLease(held=True)))
    monkeypatch.setattr(egress, "single_egress", lease)
    flag = getattr(offline.readers.stops, gate)
    flag.write_bytes(b"fictional halt")
    for example in (MONEY, INCOME):
        with pytest.raises(egress.EgressDenied, match="halt_present"):
            example.read(offline.readers, example.authorization())
        offline.assert_no_send()
        assert offline.readers.ledger.calls == {}
    assert flag.read_bytes() == b"fictional halt"
    assert offline.readers.engine.mock_calls == []
    assert offline.shared_get.call_count == (0 if gate == "domain" else 2)
    assert not offline.listed.exists()
