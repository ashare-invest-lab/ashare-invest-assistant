"""T-B213 realtime collection gates and response handling; synthetic and offline."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import socket
import ssl
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, delete, insert
from sqlalchemy.engine import make_url

from app.config import load_yaml_dir
from app.config_files import IngestLicences
from app.db.tables.licences import user_data_licences
from app.db.tables.users import users
from app.ingest.core import IngestCore
from app.ingest.runtime import get_ingest_core, set_ingest_core
from app.marketdata import realtime_collect
from app.workers import jobs

OWNER = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
LICENCE = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1")
NOW = dt.datetime(2030, 6, 11, 2, 0, tzinfo=dt.UTC)
SYNTHETIC_PLACEHOLDER = "synthetic-placeholder/v1"


@pytest.fixture(autouse=True)
def _live_mode_for_collection_tests(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("MAIRUI_MODE", "live")
    monkeypatch.setattr(realtime_collect, "HALT", tmp_path / "default-HALT")


class _Context:
    def __init__(self, value: object, on_exit: object | None = None) -> None:
        self.value = value
        self.on_exit = on_exit

    def __enter__(self) -> object:
        return self.value

    def __exit__(self, *_args: object) -> bool:
        if callable(self.on_exit):
            self.on_exit()
        return False


class _Engine:
    def __init__(self) -> None:
        self.connection = Mock()
        self.write_open = False
        self.begin_calls = 0

    def connect(self) -> _Context:
        return _Context(self.connection)

    def begin(self) -> _Context:
        self.begin_calls += 1
        self.write_open = True
        return _Context(self.connection, lambda: setattr(self, "write_open", False))


def test_default_switch_is_off_and_does_not_create_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(realtime_quotes_source="off")
    denied = Mock(side_effect=AssertionError("off switch must return before engine creation"))
    monkeypatch.setattr(jobs, "_engine", denied)
    assert realtime_collect.realtime_quotes_task(settings) == 0
    denied.assert_not_called()


def test_replay_mode_skips_engine_licence_and_egress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    engine = Mock(side_effect=AssertionError("replay mode must return before engine creation"))
    licence = Mock(side_effect=AssertionError("replay mode must not read a licence"))
    secret = Mock(side_effect=AssertionError("replay mode must not read credentials"))
    lease = Mock(side_effect=AssertionError("replay mode must not open egress"))
    client = Mock(side_effect=AssertionError("replay mode must not call mairui"))
    monkeypatch.setattr(jobs, "_engine", engine)
    monkeypatch.setattr(realtime_collect, "active_licence_id", licence)
    monkeypatch.setattr(realtime_collect, "credential", secret)
    monkeypatch.setattr(realtime_collect, "single_egress", lease)
    monkeypatch.setattr(realtime_collect, "mairui_get", client)

    assert realtime_collect.realtime_quotes_task(settings, now=NOW) == 0
    engine.assert_not_called()
    licence.assert_not_called()
    secret.assert_not_called()
    lease.assert_not_called()
    client.assert_not_called()


def test_task_rejects_missing_engine_without_worker_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    engine_factory = Mock(side_effect=AssertionError("worker engine must not be built"))
    monkeypatch.setattr(jobs, "_engine", engine_factory)

    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError, match="engine_unavailable"):
        realtime_collect.realtime_quotes_task(settings, owner=OWNER, now=NOW)
    engine_factory.assert_not_called()


def test_task_reuses_supplied_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    engine = _Engine()
    clock = SimpleNamespace(trade_date=NOW.date(), session=SimpleNamespace(value="morning"))
    monkeypatch.setattr(realtime_collect, "_approved_owners", lambda _conn: [OWNER])
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: ["600000.SH"])
    monkeypatch.setattr(
        realtime_collect,
        "_fetch_with_egress",
        lambda *_args, **_kwargs: (200, [{"code": "600000.SH", "dm": "600000", "ts": NOW}]),
    )
    monkeypatch.setattr(realtime_collect, "_write_rows", lambda *_args: 1)
    engine_factory = Mock(side_effect=AssertionError("supplied engine must be reused"))
    monkeypatch.setattr(jobs, "_engine", engine_factory)

    assert realtime_collect.realtime_quotes_task(settings, owner=OWNER, now=NOW, engine=engine) == 1
    engine_factory.assert_not_called()


@pytest.mark.parametrize("flag", ["stop", "halt"])
def test_stop_and_halt_gates_precede_credential_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str
) -> None:
    stop = tmp_path / "STOP"
    halt = tmp_path / "HALT"
    (stop if flag == "stop" else halt).write_text("", encoding="utf-8")
    secret_loader = Mock(side_effect=AssertionError("gate must precede credential load"))
    monkeypatch.setattr(realtime_collect, "get_ingest_core", Mock())

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="STOP_or_halt_present"
    ):
        realtime_collect._fetch_with_egress(
            Mock(),
            SimpleNamespace(),
            owner=OWNER,
            licence_id=LICENCE,
            now=NOW,
            path="/synthetic",
            upstream=None,
            secret_loader=secret_loader,
            stop=stop,
            halt=halt,
        )
    secret_loader.assert_not_called()


def test_missing_core_fails_closed_before_credential_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(realtime_collect, "get_ingest_core", lambda: None)
    secret_loader = Mock(side_effect=AssertionError("credential must not load without core"))
    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="ingest_core_unavailable"
    ):
        realtime_collect._fetch_with_egress(
            Mock(),
            SimpleNamespace(),
            owner=OWNER,
            licence_id=LICENCE,
            now=NOW,
            path="/synthetic",
            upstream=None,
            secret_loader=secret_loader,
            stop=tmp_path / "STOP",
            halt=tmp_path / "HALT",
        )
    secret_loader.assert_not_called()


def test_credential_load_waits_for_egress_lease(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []

    class _Lease:
        def __enter__(self) -> object:
            events.append("lease_enter")
            return object()

        def __exit__(self, *_args: object) -> bool:
            events.append("lease_exit")
            return False

    def load_secret(*_args: object) -> str:
        events.append("credential")
        return "synthetic-secret"

    monkeypatch.setattr(realtime_collect, "get_ingest_core", lambda: object())
    monkeypatch.setattr(realtime_collect, "single_egress", lambda _engine: _Lease())
    monkeypatch.setattr(
        realtime_collect,
        "mairui_get",
        lambda **_kwargs: events.append("request")
        or SimpleNamespace(status=204, body=[]),
    )
    status, body = realtime_collect._fetch_with_egress(
        Mock(),
        SimpleNamespace(),
        owner=OWNER,
        licence_id=LICENCE,
        now=NOW,
        path="/synthetic",
        upstream=None,
        secret_loader=load_secret,
        stop=tmp_path / "STOP",
        halt=tmp_path / "HALT",
    )

    assert (status, body) == (204, [])
    assert events == ["lease_enter", "credential", "request", "lease_exit"]


def test_missing_egress_lease_stops_before_credential_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _NoLease:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *_args: object) -> bool:
            return False

    secret_loader = Mock(side_effect=AssertionError("credential must wait for a lease"))
    monkeypatch.setattr(realtime_collect, "get_ingest_core", lambda: object())
    monkeypatch.setattr(realtime_collect, "single_egress", lambda _engine: _NoLease())

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="egress_lease_unavailable"
    ):
        realtime_collect._fetch_with_egress(
            Mock(),
            SimpleNamespace(),
            owner=OWNER,
            licence_id=LICENCE,
            now=NOW,
            path="/synthetic",
            upstream=None,
            secret_loader=secret_loader,
            stop=tmp_path / "STOP",
            halt=tmp_path / "HALT",
        )
    secret_loader.assert_not_called()


def test_config_switch_defaults_off() -> None:
    assert realtime_collect.Settings.model_fields["realtime_quotes_source"].default == "off"


@pytest.mark.parametrize("status", [101, 103, 429, 503, 500])
def test_upstream_status_stops_before_normalization(status: int) -> None:
    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError):
        realtime_collect._validate_response(status, [])


def test_json_error_stops_before_normalization() -> None:
    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError):
        realtime_collect._validate_response(200, {"error": "synthetic"})


@pytest.mark.parametrize(
    "value",
    [dt.datetime(2030, 6, 11, 10, 0), 1_813_000_000],
)
def test_timestamp_requires_explicit_timezone(value: object) -> None:
    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError, match="timestamp_invalid"):
        realtime_collect._quote_timestamp(value)


def test_credential_echo_is_rejected_before_normalization() -> None:
    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="credential_echo_rejected"
    ):
        realtime_collect._reject_credential_echo("synthetic-secret", {"data": "synthetic-secret"})


def test_content_fingerprint_ignores_fetch_time() -> None:
    row = {"price": "12.34", "payload": {"code": "600000.SH"}, "fetched_at": NOW}
    later = {**row, "fetched_at": NOW + dt.timedelta(seconds=30)}
    assert realtime_collect._fingerprint(row) == realtime_collect._fingerprint(later)


def test_normalization_preserves_snapshot_fields_and_timestamp() -> None:
    rows = realtime_collect._normalise_rows(
        ["600000.SH"],
        [
            {
                "dm": "600000",
                "ts": "2030-06-11T10:00:00+08:00",
                "price": "12.34",
                "pct_change": "1.2",
                "volume": "100",
                "amount": "1234",
            }
        ],
        NOW,
    )
    assert rows[0]["source"] == "mairui"
    assert rows[0]["ts"] == dt.datetime(2030, 6, 11, 2, tzinfo=dt.UTC)
    # #563 评审 B3：契约 U8 Q2 volume 暂不映射，保持 null
    assert rows[0]["volume"] is None
    assert rows[0]["is_suspended"] is None
    assert rows[0]["limit_up"] is None
    assert rows[0]["limit_down"] is None


def test_normalization_maps_unique_dm_code_from_ssjy_more_response() -> None:
    rows = realtime_collect._normalise_rows(
        ["600000.SH"],
        [{"dm": "600000", "ts": "2030-06-11T10:00:00+08:00"}],
        NOW,
    )
    assert rows[0]["code"] == "600000.SH"


@pytest.mark.parametrize(
    "row",
    [
        {"code": "600000.SH", "ts": "2030-06-11T10:00:00+08:00"},
        {"ts": "2030-06-11T10:00:00+08:00"},
        {"dm": "600001.SH", "ts": NOW},
    ],
)
def test_normalization_rejects_missing_or_out_of_range_code(
    row: dict[str, object],
) -> None:
    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError, match="code"):
        realtime_collect._normalise_rows(["600000.SH"], [row], NOW)


def test_normalization_rejects_ambiguous_dm_prefix() -> None:
    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="realtime_code_invalid"
    ):
        realtime_collect._normalise_rows(
            ["600000.SH", "600000.SZ"],
            [{"dm": "600000", "ts": NOW}],
            NOW,
        )


#563 裁定②：格式错误的记录单独丢弃，保留已回挂的行情并记录缺口。
def test_normalization_mixed_batch_keeps_valid_rows(caplog: pytest.LogCaptureFixture) -> None:
    rows = realtime_collect._normalise_rows(
        ["600000.SH", "000001.SZ"],
        [{"dm": "600000", "ts": NOW}, {"dm": "invalid", "ts": NOW}],
        NOW,
    )
    assert [row["code"] for row in rows] == ["600000.SH"]
    assert "dm_format=1" in caplog.text
    assert "coverage=1" in caplog.text
    assert "600000" not in caplog.text
    assert "000001" not in caplog.text


def test_nonmapped_response_keys_do_not_populate_snapshot_fields() -> None:
    rows = realtime_collect._normalise_rows(
        ["600000.SH"],
        [
            {
                "code": "600000.SH",
                "dm": "600000",
                "ts": NOW,
                "p": "99.99",
                "z": "99",
                "v": "999",
                "a": "9999",
                "e": "9999",
                "s": True,
                "u": True,
                "d": True,
            }
        ],
        NOW,
    )
    #563 裁定①：U8 登记的 p 填入最新价，未登记的原始键不填入快照。
    assert rows[0]["price"] == "99.99"
    assert rows[0]["pct_change"] is None
    assert rows[0]["volume"] is None
    assert rows[0]["amount"] is None
    assert rows[0]["is_suspended"] is None
    assert rows[0]["limit_up"] is None
    assert rows[0]["limit_down"] is None


def test_missing_quote_timestamp_stops_before_any_write(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    engine = _Engine()
    clock = SimpleNamespace(
        trade_date=NOW.astimezone(dt.timezone(dt.timedelta(hours=8))).date(),
        session=SimpleNamespace(value="morning"),
    )
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: ["600000.SH"])
    monkeypatch.setattr(
        realtime_collect,
        "_fetch_with_egress",
        lambda *_args, **_kwargs: (
            200,
            [{"code": "600000.SH", "dm": "600000", "price": "12.34"}],
        ),
    )
    writes: list[object] = []
    monkeypatch.setattr(realtime_collect, "_write_rows", lambda *_args: writes.append(True) or 1)

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="realtime_timestamp_missing"
    ):
        realtime_collect.collect_realtime_quotes(
            engine.connection,
            settings,
            owner=OWNER,
            now=NOW,
            engine=engine,
        )
    assert writes == []
    assert engine.begin_calls == 0


@pytest.mark.parametrize("flag", ["stop", "halt"])
def test_stop_and_halt_after_response_prevent_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str
) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    engine = _Engine()
    clock = SimpleNamespace(
        trade_date=NOW.astimezone(dt.timezone(dt.timedelta(hours=8))).date(),
        session=SimpleNamespace(value="morning"),
    )
    stop = tmp_path / "STOP"
    halt = tmp_path / "HALT"
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: ["600000.SH"])

    def fetch(*_args: object, **_kwargs: object) -> tuple[int, object]:
        (stop if flag == "stop" else halt).write_text("", encoding="utf-8")
        return 200, [{"code": "600000.SH", "dm": "600000", "ts": NOW}]

    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    writes: list[object] = []
    monkeypatch.setattr(realtime_collect, "_write_rows", lambda *_args: writes.append(True) or 1)

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="STOP_or_halt_present"
    ):
        realtime_collect.collect_realtime_quotes(
            engine.connection,
            settings,
            owner=OWNER,
            now=NOW,
            engine=engine,
            stop=stop,
            halt=halt,
        )
    assert writes == []
    assert engine.begin_calls == 0


#563 裁定②：少返回一只只计覆盖缺口，其余已回挂行情照常返回。
def test_normalization_partial_batch_keeps_matched_rows(caplog: pytest.LogCaptureFixture) -> None:
    rows = realtime_collect._normalise_rows(
        ["600000.SH", "000001.SZ"],
        [{"code": "600000.SH", "dm": "600000", "ts": NOW}],
        NOW,
    )
    assert [row["code"] for row in rows] == ["600000.SH"]
    assert "dm_format=0" in caplog.text
    assert "coverage=1" in caplog.text
    assert "600000" not in caplog.text
    assert "000001" not in caplog.text


def test_calendar_gate_returns_without_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = Mock()
    settings = SimpleNamespace(
        realtime_quotes_source="mairui", business=SimpleNamespace(market_rules=object())
    )
    monkeypatch.setattr(
        realtime_collect,
        "_open_clock",
        lambda *_args: None,
    )
    transport = Mock(side_effect=AssertionError("calendar gate must precede transport"))
    assert (
        realtime_collect.collect_realtime_quotes(
            conn,
            settings,
            owner=OWNER,
            now=NOW,
            upstream=transport,
            engine=Mock(),
        )
        == 0
    )
    transport.assert_not_called()


def test_owned_codes_include_etf_holdings_and_watchlist_but_exclude_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watchlist_result = SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: ["510050.SH", "000001.SH"])
    )
    securities_result = SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: ["159919.SZ", "510050.SH"])
    )
    conn = Mock()
    conn.execute.side_effect = [watchlist_result, securities_result]
    monkeypatch.setattr(realtime_collect, "select_account", lambda *_args: OWNER)
    monkeypatch.setattr(
        realtime_collect,
        "_account",
        lambda *_args: SimpleNamespace(positions={"159919.SZ": object(), "399001.SZ": object()}),
    )

    assert realtime_collect._owned_codes(conn, OWNER, NOW.date()) == ["159919.SZ", "510050.SH"]
    sql = str(
        conn.execute.call_args_list[1].args[0].compile(compile_kwargs={"literal_binds": True})
    )
    assert "'etf'" in sql and "'stock'" in sql
    assert "'index'" not in sql


def test_revision_allocation_uses_transaction_lock() -> None:
    row = {
        "code": "600000.SH",
        "ts": NOW,
        "source": "mairui",
        "source_licence_id": LICENCE,
    }
    conn = Mock()
    realtime_collect._lock_revision_keys(conn, [row])
    statement = str(conn.execute.call_args.args[0])
    assert "pg_advisory_xact_lock" in statement


def test_revision_fingerprint_reuse_and_content_change() -> None:
    base = {
        "code": "600000.SH",
        "ts": NOW,
        "source": "mairui",
        "source_licence_id": LICENCE,
        "price": "10.00",
        "pct_change": "1.00",
        "volume": "100",
        "amount": "1000",
        "payload": {"code": "600000.SH", "price": "10.00"},
        "is_suspended": None,
        "limit_up": None,
        "limit_down": None,
    }
    existing = [
        {
            "code": base["code"],
            "ts": base["ts"],
            "source_licence_id": base["source_licence_id"],
            "revision": 4,
            "content_fingerprint": realtime_collect._fingerprint(base),
        }
    ]
    changed = {**base, "price": "10.10", "payload": {"code": "600000.SH", "price": "10.10"}}
    conn = Mock()
    conn.execute.side_effect = [
        SimpleNamespace(mappings=lambda: existing),
        SimpleNamespace(rowcount=1),
        SimpleNamespace(rowcount=1),
    ]
    lock = Mock()
    original_lock = realtime_collect._lock_revision_keys
    realtime_collect._lock_revision_keys = lock
    try:
        assert realtime_collect._write_rows(conn, [base, changed], uuid.uuid4()) == 1
    finally:
        realtime_collect._lock_revision_keys = original_lock

    lock.assert_called_once()
    statement = next(
        call.args[0]
        for call in conn.execute.call_args_list
        if "quotes_snapshot" in str(call.args[0]) and hasattr(call.args[0], "_multi_values")
    )
    values = statement._multi_values[0]
    assert [value["revision"] for value in values] == [4, 5]
    assert values[0]["content_fingerprint"] == realtime_collect._fingerprint(base)
    assert values[1]["content_fingerprint"] == realtime_collect._fingerprint(changed)


def test_each_batch_refreshes_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    fake_engine = _Engine()
    open_clock = SimpleNamespace(
        trade_date=NOW.astimezone(dt.timezone(dt.timedelta(hours=8))).date(),
        session=SimpleNamespace(value="morning"),
    )
    stamps = [NOW, NOW + dt.timedelta(seconds=1), NOW + dt.timedelta(seconds=2)]
    seen: list[dt.datetime] = []
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: open_clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(
        realtime_collect,
        "_owned_codes",
        lambda *_args: [f"600{i:03d}.SH" for i in range(21)],
    )

    def fetch(*_args: object, **kwargs: object) -> tuple[int, object]:
        seen.append(kwargs["now"])  # type: ignore[arg-type]
        codes = str(kwargs["query"]).split("=")[-1].split(",")
        return 200, [{"code": code, "dm": code.split(".", 1)[0], "ts": NOW} for code in codes]

    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    monkeypatch.setattr(realtime_collect, "_write_rows", lambda *_args: 1)
    assert (
        realtime_collect.collect_realtime_quotes(
            fake_engine.connection,
            settings,
            owner=OWNER,
            clock=iter(stamps).__next__,
            engine=fake_engine,
        )
        == 1
    )
    assert seen == stamps[1:]


@pytest.fixture
def live_collection(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> Iterator[tuple[Engine, list[str]]]:
    pg_url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not pg_url:
        pytest.skip("live collection requires AIA_TEST_DATABASE_URL for isolated PostgreSQL")

    from app.ingest import egress

    # This suite replaces provider DNS/TLS; the separate Redis gate is covered by its PG suite.
    monkeypatch.setattr(egress, "get_settings", lambda: SimpleNamespace(
        redis_url="redis://127.0.0.1", health_check_timeout_s=1, ingest_paused_key="test:paused",
    ))
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: Mock(exists=lambda _: False))
    cfg = IngestLicences.model_validate(load_yaml_dir(repo_root / "config")["ingest"]["licences"])
    alembic = Config(str(repo_root / "src" / "backend" / "alembic.ini"))
    alembic.cmd_opts = SimpleNamespace(x=[f"url={pg_url}"])
    command.upgrade(alembic, "head")

    codes = [f"990{i:03d}.SH" for i in range(21)]
    clock = SimpleNamespace(trade_date=NOW.date(), session=SimpleNamespace(value="morning"))
    monkeypatch.setattr(realtime_collect, "verification_is_offline", lambda: False)
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: codes)
    monkeypatch.setattr(realtime_collect, "_write_rows", lambda _conn, rows, _batch: len(rows))

    previous_core = get_ingest_core()
    engine = create_engine(make_url(pg_url).set(drivername="postgresql+psycopg"))
    try:
        # Seed only the synthetic identity and licence in the isolated test database.
        with engine.begin() as conn:
            conn.execute(delete(user_data_licences).where(user_data_licences.c.id == LICENCE))
            conn.execute(delete(users).where(users.c.id == OWNER))
            conn.execute(
                insert(users).values(
                    id=OWNER,
                    username="tb213_synthetic_user",
                    password_hash="synthetic-password-hash",
                    role="user",
                    status="approved",
                )
            )
            conn.execute(
                insert(user_data_licences).values(
                    id=LICENCE,
                    user_id=OWNER,
                    status="active",
                    ciphertext=b"\x00",
                    licence_hmac=uuid.uuid4().bytes,
                    seal_key_version=1,
                    tier="annual",
                )
            )
        try:
            set_ingest_core(IngestCore(cfg=cfg, engine=engine))
            yield engine, codes
        finally:
            set_ingest_core(previous_core)
            with engine.begin() as conn:
                conn.execute(delete(user_data_licences).where(user_data_licences.c.id == LICENCE))
                conn.execute(delete(users).where(users.c.id == OWNER))
    finally:
        engine.dispose()


def _quote_batch(codes: list[str]) -> list[dict[str, str]]:
    return [{"dm": code.split(".", 1)[0], "ts": NOW.isoformat()} for code in codes]


def test_live_get_target_separates_credential_and_batch_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live_collection: tuple[Engine, list[str]]
) -> None:
    engine, codes = live_collection
    batches = [codes[:20], codes[20:]]
    responses = []
    for batch in batches:
        response = Mock(status=200)
        response.read.return_value = json.dumps(_quote_batch(batch)).encode()
        responses.append(response)
    client = Mock()
    client.getresponse.side_effect = responses
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    monkeypatch.setattr(socket, "getaddrinfo", Mock(return_value=addresses))
    monkeypatch.setattr(socket, "socket", Mock())
    monkeypatch.setattr(ssl, "create_default_context", Mock())
    monkeypatch.setattr(http.client, "HTTPSConnection", Mock(return_value=client))
    with engine.connect() as conn:
        result = realtime_collect.collect_realtime_quotes(
            conn,
            Mock(realtime_quotes_source="mairui"),
            owner=OWNER,
            now=NOW,
            secret_loader=Mock(return_value=SYNTHETIC_PLACEHOLDER),
            engine=engine,
            stop=tmp_path / "STOP",
            halt=tmp_path / "HALT",
        )

    assert result == len(codes)
    assert client.request.call_count == 2
    credential_path = "/hsrl/ssjy_more/" + quote(SYNTHETIC_PLACEHOLDER, safe="")
    for request, batch in zip(client.request.call_args_list, batches, strict=True):
        method, target = request.args
        #563 裁定③：stock_codes 使用实测的六位无后缀代码。
        stock_codes = ",".join(code.split(".", 1)[0] for code in batch)
        assert method == "GET"
        assert target == credential_path + "?stock_codes=" + stock_codes
        query = parse_qs(urlsplit(target).query, strict_parsing=True)
        assert query == {"stock_codes": [stock_codes]}


@pytest.mark.parametrize("mock_transport", [False, True])
def test_live_two_argument_transport_receives_synthetic_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    live_collection: tuple[Engine, list[str]],
    mock_transport: bool,
) -> None:
    engine, codes = live_collection
    calls: list[tuple[str, str]] = []
    resolve = Mock(side_effect=AssertionError("injected transport must skip DNS"))
    monkeypatch.setattr(socket, "getaddrinfo", resolve)

    def send(path: str, credential: str) -> tuple[int, object]:
        calls.append((path, credential))
        stock_codes = parse_qs(urlsplit(path).query)["stock_codes"][0]
        return 200, _quote_batch(stock_codes.split(","))

    with engine.connect() as conn:
        result = realtime_collect.collect_realtime_quotes(
            conn,
            Mock(realtime_quotes_source="mairui"),
            owner=OWNER,
            now=NOW,
            transport=Mock(side_effect=send) if mock_transport else send,
            secret_loader=Mock(return_value=SYNTHETIC_PLACEHOLDER),
            engine=engine,
            stop=tmp_path / "STOP",
            halt=tmp_path / "HALT",
        )

    assert result == len(codes)
    #563 裁定③：注入传输也接收六位无后缀的 stock_codes。
    digits = [code.split(".", 1)[0] for code in codes]
    assert calls == [
        ("/hsrl/ssjy_more?stock_codes=" + ",".join(digits[:20]), SYNTHETIC_PLACEHOLDER),
        ("/hsrl/ssjy_more?stock_codes=" + digits[20], SYNTHETIC_PLACEHOLDER),
    ]
    resolve.assert_not_called()


def test_closed_session_stops_before_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    closed = SimpleNamespace(
        trade_date=NOW.date(),
        session=SimpleNamespace(value="closed"),
    )
    transport = Mock(side_effect=AssertionError("closed session must not fetch"))
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: closed)
    assert (
        realtime_collect.collect_realtime_quotes(
            Mock(), settings, owner=OWNER, now=NOW, upstream=transport, engine=Mock()
        )
        == 0
    )
    transport.assert_not_called()


def test_missing_active_licence_stops_before_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    open_clock = SimpleNamespace(
        trade_date=NOW.date(),
        session=SimpleNamespace(value="morning"),
    )
    transport = Mock(side_effect=AssertionError("missing licence must not fetch"))
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: open_clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: None)
    assert (
        realtime_collect.collect_realtime_quotes(
            Mock(), settings, owner=OWNER, now=NOW, upstream=transport, engine=Mock()
        )
        == 0
    )
    transport.assert_not_called()


def test_response_batch_has_single_batch_id_at_write_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    fake_engine = _Engine()
    clock = SimpleNamespace(
        trade_date=NOW.astimezone(dt.timezone(dt.timedelta(hours=8))).date(),
        session=SimpleNamespace(value="morning"),
    )
    engine_factory = Mock(side_effect=AssertionError("injected engine must be reused"))
    monkeypatch.setattr(jobs, "_engine", engine_factory)
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "_approved_owners", lambda _conn: [OWNER])
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: ["600000.SH"])
    monkeypatch.setattr(
        realtime_collect,
        "_fetch_with_egress",
        lambda *_args, **_kwargs: (200, [{"code": "600000.SH", "dm": "600000", "ts": NOW}]),
    )
    seen: list[uuid.UUID] = []
    monkeypatch.setattr(
        realtime_collect,
        "_write_rows",
        lambda _conn, rows, batch_id: seen.append(batch_id) or len(rows),
    )
    assert realtime_collect.realtime_quotes_task(settings, now=NOW, engine=fake_engine) == 1
    engine_factory.assert_not_called()
    assert len(seen) == 1
    assert isinstance(seen[0], uuid.UUID)


def test_first_owner_rate_limit_stops_before_second_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    fake_engine = _Engine()
    owner_two = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2")
    clock = SimpleNamespace(
        trade_date=NOW.astimezone(dt.timezone(dt.timedelta(hours=8))).date(),
        session=SimpleNamespace(value="morning"),
    )
    calls: list[uuid.UUID] = []
    monkeypatch.setattr(jobs, "_engine", lambda _settings: fake_engine)
    monkeypatch.setattr(realtime_collect, "_approved_owners", lambda _conn: [OWNER, owner_two])
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: ["600000.SH"])
    monkeypatch.setattr(realtime_collect, "HALT", tmp_path / "HALT")

    def fetch(*_args: object, **kwargs: object) -> tuple[int, object]:
        calls.append(kwargs["owner"])  # type: ignore[arg-type]
        return 429, []

    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError, match="http_429"):
        realtime_collect.realtime_quotes_task(settings, now=NOW, engine=fake_engine)
    assert calls == [OWNER]


def test_http_fetch_runs_before_write_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    fake_engine = _Engine()
    clock = SimpleNamespace(
        trade_date=NOW.astimezone(dt.timezone(dt.timedelta(hours=8))).date(),
        session=SimpleNamespace(value="morning"),
    )
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: ["600000.SH"])
    fetch_states: list[bool] = []

    def fetch(*_args: object, **_kwargs: object) -> tuple[int, object]:
        fetch_states.append(fake_engine.write_open)
        return 200, [{"code": "600000.SH", "dm": "600000", "ts": NOW}]

    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    monkeypatch.setattr(realtime_collect, "_write_rows", lambda *_args: 1)
    assert (
        realtime_collect.collect_realtime_quotes(
            fake_engine.connection,
            settings,
            owner=OWNER,
            now=NOW,
            engine=fake_engine,
        )
        == 1
    )
    assert fetch_states == [False]
    assert fake_engine.begin_calls == 1


def test_http_404_stops_round_without_write_retry_or_halt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    codes = [f"990{i:03d}.SH" for i in range(41)]
    engine = Mock()
    halt = tmp_path / "HALT"
    clock = SimpleNamespace(trade_date=NOW.date(), session=SimpleNamespace(value="morning"))
    monkeypatch.setattr(realtime_collect, "_open_clock", lambda *_args: clock)
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: codes)
    monkeypatch.setattr(realtime_collect, "get_ingest_core", lambda: object())
    monkeypatch.setattr(realtime_collect, "single_egress", lambda _engine: _Context(object()))
    first_batch = [{"dm": code.split(".", 1)[0], "ts": NOW} for code in codes[:20]]
    client = Mock(
        side_effect=[
            SimpleNamespace(status=200, body=first_batch),
            SimpleNamespace(status=404, body=None),
        ]
    )
    write = Mock()
    monkeypatch.setattr(realtime_collect, "mairui_get", client)
    monkeypatch.setattr(realtime_collect, "_write_rows", write)

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match=r"^realtime_http_404$"
    ):
        realtime_collect.collect_realtime_quotes(
            Mock(),
            Mock(realtime_quotes_source="mairui"),
            owner=OWNER,
            now=NOW,
            secret_loader=Mock(return_value="synthetic-licence"),
            engine=engine,
            stop=tmp_path / "STOP",
            halt=halt,
        )

    assert client.call_count == 2
    write.assert_not_called()
    engine.begin.assert_not_called()
    assert not halt.exists()


@pytest.mark.parametrize("status", [101, 103, 429, 503])
def test_only_unknown_503_persists_halt(tmp_path: Path, status: int) -> None:
    halt = tmp_path / "HALT"
    with pytest.raises(realtime_collect.RealtimeCollectionStoppedError):
        realtime_collect._validate_response(status, [], halt=halt)
    assert halt.is_file() == (status == 503)


def test_stop_gate_persists_halt_before_core_or_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = tmp_path / "STOP"
    halt = tmp_path / "HALT"
    stop.write_text("", encoding="utf-8")
    secret_loader = Mock(side_effect=AssertionError("STOP must precede credential load"))
    monkeypatch.setattr(realtime_collect, "get_ingest_core", Mock())

    with pytest.raises(
        realtime_collect.RealtimeCollectionStoppedError, match="STOP_or_halt_present"
    ):
        realtime_collect._fetch_with_egress(
            Mock(),
            SimpleNamespace(),
            owner=OWNER,
            licence_id=LICENCE,
            now=NOW,
            path="/synthetic",
            upstream=None,
            secret_loader=secret_loader,
            stop=stop,
            halt=halt,
        )
    assert halt.is_file()
    secret_loader.assert_not_called()


def test_write_rows_writes_only_owner_snapshot_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = {
        "code": "990000.SH",
        "ts": NOW,
        "source": "mairui",
        "source_licence_id": LICENCE,
        "price": "10.00",
        "pct_change": "1.00",
        "volume": "100",
        "amount": "1000",
        "payload": {"dm": "990000", "price": "10.00"},
        "fetched_at": NOW,
    }
    conn = Mock()
    monkeypatch.setattr(realtime_collect, "_lock_revision_keys", Mock())
    conn.execute.return_value.mappings.return_value = []
    conn.execute.return_value.rowcount = 1

    assert realtime_collect._write_rows(conn, [row], uuid.uuid4()) == 1
    statements = [call.args[0] for call in conn.execute.call_args_list]
    rendered = [str(statement) for statement in statements]
    assert all("realtime_quotes" not in statement for statement in rendered)
    assert all("market.quotes_snapshot" in statement for statement in rendered)
    assert conn.execute.call_count == 2
    assert statements[1].is_insert
    values = statements[1]._multi_values[0][0]
    assert values["code"] == "990000.SH"
    assert values["source"] == "mairui"
    assert values["source_licence_id"] == LICENCE


def test_replay_mode_with_injected_transport_runs_collection_seam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    engine = _Engine()
    collect = Mock(return_value=1)
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    monkeypatch.setattr(realtime_collect, "collect_realtime_quotes", collect)

    assert (
        realtime_collect.realtime_quotes_task(
            settings, owner=OWNER, engine=engine, transport=Mock()
        )
        == 1
    )
    collect.assert_called_once()


def test_replay_transport_runs_collection_without_socket_or_credential(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = SimpleNamespace(realtime_quotes_source="mairui")
    engine = _Engine()
    writes: list[list[dict[str, object]]] = []
    calls: list[tuple[str, str]] = []
    secret_loader = Mock(side_effect=AssertionError("replay must not load credentials"))
    core = Mock(side_effect=AssertionError("replay must not enter live egress"))
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    monkeypatch.setattr(realtime_collect, "verification_is_offline", lambda: True)
    monkeypatch.setattr(realtime_collect, "get_ingest_core", core)
    monkeypatch.setattr(
        realtime_collect,
        "_open_clock",
        lambda *_args: SimpleNamespace(
            trade_date=NOW.date(), session=SimpleNamespace(value="morning")
        ),
    )
    monkeypatch.setattr(realtime_collect, "active_licence_id", lambda *_args: LICENCE)
    monkeypatch.setattr(realtime_collect, "_owned_codes", lambda *_args: ["990000.SH"])
    monkeypatch.setattr(
        realtime_collect,
        "_write_rows",
        lambda _conn, rows, _batch_id: writes.append(rows) or len(rows),
    )
    monkeypatch.setattr(socket.socket, "connect", Mock(side_effect=AssertionError("socket")))

    def replay(path: str, secret: str) -> tuple[int, object]:
        calls.append((path, secret))
        return 200, [{"dm": "990000", "ts": "2030-06-11T10:00:00+08:00", "price": "12.34"}]

    result = realtime_collect.collect_realtime_quotes(
        engine.connection,
        settings,
        owner=OWNER,
        now=NOW,
        upstream=replay,
        secret_loader=secret_loader,
        engine=engine,
        stop=tmp_path / "STOP",
        halt=tmp_path / "HALT",
    )

    assert result == 1
    #563 裁定③：回放请求同样使用六位无后缀代码。
    assert calls == [("/hsrl/ssjy_more?stock_codes=990000", "")]
    assert len(writes) == 1
    assert writes[0][0]["code"] == "990000.SH"
    secret_loader.assert_not_called()
    core.assert_not_called()
