"""R4 接线验收：虚构证券、真实共享调度、假数据库边界与假 HTTP。"""

from __future__ import annotations

import datetime as dt
import socket
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import yaml

from app.config_files import IngestLicences
from app.ingest import daily_lists, egress, runtime
from app.ingest.core import IngestCore
from app.ingest.upstream import Signal
from app.schemas.enums import DataLicenceStatus, DataLicenceTier

CODE = "999991.SH"
LICENCE = uuid.UUID(int=1)
USER = uuid.UUID(int=2)
NOW = dt.datetime(2026, 12, 1, 9, tzinfo=dt.UTC)
FLOW = "fetch_fund_flow"
INCOME = "fetch_income_statement"
GATES = [
    (FLOW, "STOP"),
    (FLOW, "HALT"),
    (FLOW, "FUND_FLOW_HALT"),
    (INCOME, "STOP"),
    (INCOME, "HALT"),
    (INCOME, "FINANCIAL_INCOME_HALT"),
]


def test_production_entry_points() -> None:
    from app.ingest.readers_4_egress import fetch_fund_flow, fetch_income_statement

    assert fetch_fund_flow.__module__ == "app.ingest.readers_4_egress"
    assert fetch_income_statement.__module__ == "app.ingest.readers_4_egress"
    import app.ingest.readers_4_egress as readers
    assert not any(
        isinstance(value, ModuleType)
        and (value.__name__ == "probes" or value.__name__.startswith("probes."))
        for value in vars(readers).values()
    )


@dataclass
class OfflineEgress:
    readers: ModuleType
    engine: MagicMock
    core: IngestCore
    lease: Mock
    credential: Mock
    licence_row: Mock
    get: Mock
    transport: Mock
    persist_pause: Mock
    clock: Mock
    sleep: Mock

    def fetch(self, endpoint: str, **overrides: object) -> egress.EgressResult:
        kwargs = {
            "engine": self.engine,
            "code": CODE,
            "licence_id": LICENCE,
            "user_id": USER,
            "clock": self.clock,
            "transport": self.transport,
        }
        return getattr(self.readers, endpoint)(**(kwargs | overrides))

    def gate(self, name: str) -> Path:
        module = daily_lists if name in {"STOP", "HALT"} else self.readers
        return getattr(module, name)


@pytest.fixture
def offline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    repo_root: Path,
) -> OfflineEgress:
    from app.ingest import readers_4_egress

    deny_network = Mock(side_effect=AssertionError("unexpected network access"))
    monkeypatch.setattr(socket, "getaddrinfo", deny_network)
    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "daily.HALTED")
    monkeypatch.setattr(readers_4_egress, "FUND_FLOW_HALT", tmp_path / "fund-flow.HALTED")
    monkeypatch.setattr(
        readers_4_egress,
        "FINANCIAL_INCOME_HALT",
        tmp_path / "financial-income.HALTED",
    )

    config = yaml.safe_load((repo_root / "config/ingest.yaml").read_text(encoding="utf-8"))
    config["licences"]["tier_per_minute"]["trial"] = 6  # exactly one initial token
    engine = MagicMock()
    core = IngestCore(IngestLicences.model_validate(config["licences"]))
    monkeypatch.setattr(runtime, "_core", core)
    monkeypatch.setattr(core, "rehydrate_locked", Mock(return_value=False))
    held = egress.EgressLease(held=True)
    lease = Mock(return_value=nullcontext(held))
    monkeypatch.setattr(egress, "single_egress", lease)
    monkeypatch.setattr(egress, "_lease_is_valid", lambda candidate, deadline: candidate is held)
    credential = Mock(return_value="")
    monkeypatch.setattr(daily_lists, "credential", credential)
    licence_row = Mock(return_value=(DataLicenceTier.TRIAL, DataLicenceStatus.ACTIVE, None))
    monkeypatch.setattr(egress, "_row_active_licence", licence_row)
    persist_pause = Mock()
    monkeypatch.setattr(egress, "_persist_pause", persist_pause)

    monotonic = Mock(return_value=0.0)

    def advance(seconds: float) -> None:
        monotonic.return_value += seconds

    sleep = Mock(side_effect=advance)
    monkeypatch.setattr(egress, "time", SimpleNamespace(monotonic=monotonic, sleep=sleep))
    transport = Mock(return_value=(200, []))
    get = Mock(wraps=egress.mairui_get)
    monkeypatch.setattr(egress, "mairui_get", get)
    return OfflineEgress(
        readers_4_egress,
        engine,
        core,
        lease,
        credential,
        licence_row,
        get,
        transport,
        persist_pause,
        Mock(return_value=NOW),
        sleep,
    )


@pytest.mark.parametrize(
    ("endpoint", "dates", "path", "query"),
    [
        (FLOW, {}, "/hsstock/history/transaction/999991/", ""),
        (
            FLOW,
            {"st": "20261101", "et": "20261130"},
            "/hsstock/history/transaction/999991/",
            "?st=20261101&et=20261130",
        ),
        (INCOME, {}, "/hsstock/financial/income/999991.SH/", ""),
    ],
)
def test_request_once_through_shared_egress(
    offline: OfflineEgress,
    endpoint: str,
    dates: dict[str, str],
    path: str,
    query: str,
) -> None:
    result = offline.fetch(endpoint, **dates)

    assert (result.status, result.body, result.signal) == (200, [], Signal.OK)
    offline.lease.assert_called_once_with(offline.engine)
    offline.credential.assert_called_once_with(offline.engine, LICENCE)
    assert offline.get.call_count == 1
    assert offline.get.call_args.kwargs["path"] == path
    assert offline.get.call_args.kwargs["transport"] is offline.transport
    assert offline.licence_row.call_args.kwargs == {
        "licence_id": LICENCE,
        "user_id": USER,
        "now": NOW,
        "verify": False,
    }
    offline.transport.assert_called_once_with(path, "", *((query,) if query else ()))
    offline.engine.begin.assert_not_called()


@pytest.mark.parametrize("endpoint", [FLOW, INCOME])
def test_default_transport_is_owned_by_shared_egress(offline: OfflineEgress, endpoint: str) -> None:
    result = egress.EgressResult(200, [], Signal.OK, [])
    offline.get.return_value = result

    assert offline.fetch(endpoint, transport=None) is result
    assert offline.get.call_count == 1
    assert "transport" not in offline.get.call_args.kwargs
    offline.transport.assert_not_called()


@pytest.mark.parametrize("endpoint", [FLOW, INCOME])
@pytest.mark.parametrize("code", ["", "999991", "999991.sh", "999991.SH/extra"])
def test_invalid_codes_never_acquire_or_send(
    offline: OfflineEgress,
    endpoint: str,
    code: str,
) -> None:
    with pytest.raises(ValueError, match="expected a six-digit SH or SZ code"):
        offline.fetch(endpoint, code=code)

    offline.lease.assert_not_called()
    offline.get.assert_not_called()
    offline.transport.assert_not_called()


@pytest.mark.parametrize(
    "dates",
    [
        {"st": "20261101"},
        {"et": "20261130"},
        {"st": "2026-11-01", "et": "20261130"},
        {"st": "20261101", "et": "20261131"},
        {"st": "20261130", "et": "20261101"},
    ],
)
def test_invalid_date_ranges_never_acquire_or_send(
    offline: OfflineEgress,
    dates: dict[str, str],
) -> None:
    with pytest.raises(ValueError, match=r"^st (and et|must be on or before et)"):
        offline.fetch(FLOW, **dates)

    offline.lease.assert_not_called()
    offline.transport.assert_not_called()


@pytest.mark.parametrize(("endpoint", "name"), GATES)
@pytest.mark.parametrize("when", ["before_lease", "during_admission", "during_pacing"])
def test_stop_gates_refuse_without_sending(
    offline: OfflineEgress,
    endpoint: str,
    name: str,
    when: str,
) -> None:
    gate = offline.gate(name)
    if when == "before_lease":
        gate.touch()
    elif when == "during_admission":
        licence = offline.licence_row.return_value

        def halt_during_admission(*args: object, **kwargs: object) -> object:
            gate.touch()
            return licence

        offline.licence_row.side_effect = halt_during_admission
    else:
        advance = offline.sleep.side_effect

        def halt_during_pacing(seconds: float) -> None:
            gate.touch()
            advance(seconds)

        offline.sleep.side_effect = halt_during_pacing

    with pytest.raises(egress.EgressDenied, match=r"^halt_present$"):
        offline.fetch(endpoint)

    offline.transport.assert_not_called()
    assert gate.exists()
    if when == "before_lease":
        offline.lease.assert_not_called()
        offline.credential.assert_not_called()
    else:
        offline.get.assert_called_once()
        assert offline.sleep.call_count == (1 if when == "during_pacing" else 0)


def test_both_endpoints_spend_from_the_same_bucket(offline: OfflineEgress) -> None:
    assert offline.fetch(FLOW).signal is Signal.OK
    with pytest.raises(egress.EgressDenied, match=r"^core_denied$"):
        offline.fetch(INCOME, core=offline.core)
    assert offline.transport.call_count == 1

    offline.clock.return_value += dt.timedelta(seconds=10)
    assert offline.fetch(INCOME).signal is Signal.OK
    assert offline.transport.call_count == 2
    assert offline.get.call_count == 3
    assert all(call.kwargs["core"] is offline.core for call in offline.get.call_args_list)
    assert all(call.kwargs["licence_id"] == LICENCE for call in offline.get.call_args_list)


@pytest.mark.parametrize(("first", "second"), [(FLOW, INCOME), (INCOME, FLOW)])
@pytest.mark.parametrize(("status", "body"), [(103, None), (429, None), (200, {"code": 103})])
def test_limit_pauses_both_endpoints_without_retry(
    offline: OfflineEgress,
    first: str,
    second: str,
    status: int,
    body: object,
) -> None:
    offline.transport.return_value = (status, body)
    result = offline.fetch(first)
    assert (result.status, result.signal) == (status, Signal.IP_LIMITED)
    assert offline.transport.call_count == 1
    offline.persist_pause.assert_called_once_with(
        offline.engine,
        offline.core,
        LICENCE,
        USER,
        Signal.IP_LIMITED,
        NOW,
    )

    # A token is available again, while the licence pause still applies.
    offline.clock.return_value += dt.timedelta(seconds=10)
    assert offline.core.licences[LICENCE].bucket.available(offline.clock.return_value.timestamp())
    with pytest.raises(egress.EgressDenied, match=r"^core_denied$"):
        offline.fetch(second)
    assert offline.get.call_count == 2
    assert offline.transport.call_count == 1


def test_busy_lease_refuses_before_loading_credential(offline: OfflineEgress) -> None:
    offline.lease.return_value = nullcontext(None)

    with pytest.raises(egress.EgressDenied, match=r"^single_egress_not_held$"):
        offline.fetch(FLOW)

    offline.credential.assert_not_called()
    offline.get.assert_not_called()
    offline.transport.assert_not_called()


def test_shared_admission_refuses_unavailable_licence(offline: OfflineEgress) -> None:
    offline.licence_row.side_effect = egress.EgressDenied("licence_unavailable")

    with pytest.raises(egress.EgressDenied, match=r"^licence_unavailable$"):
        offline.fetch(INCOME)

    offline.get.assert_called_once()
    offline.transport.assert_not_called()
