"""G-DOC-546-ALIGN：103/429 经 mairui_get 的暂停落库、共享暂停与写库失败 HALT。

只用虚构代码 999991–999994 与 AIA_TEST_DATABASE_URL 上的每例临时库。
未设置或非回环隔离库则失败（不 skip）。假 transport，不出网，不读真实 licence。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import uuid
from argparse import Namespace
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
import yaml
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[3]
CFG_PATH = ROOT / "config/ingest.yaml"
NOW0 = dt.datetime(2026, 11, 13, 2, 0, tzinfo=dt.UTC)
TRADE_DATE = dt.date(2026, 11, 13)
CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")
FAKE_SECRET = "FAKE-" + "gdoc546" + "-sec"
_LEASE_ISSUED = object()


def _cfg() -> Any:
    from app.config_files import IngestConfig

    return IngestConfig.model_validate(
        yaml.safe_load(CFG_PATH.read_text(encoding="utf-8"))
    ).licences


def _preset_url() -> Any:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置")
    url = make_url(preset)
    if url.host != "127.0.0.1" or url.username != "aia" or url.query:
        pytest.fail("G-DOC-546-ALIGN 需要隔离的回环 PostgreSQL 测试服务")
    return url


@contextmanager
def _temp_pg(prefix: str) -> Iterator[Engine]:
    url = _preset_url()
    name = prefix + "_" + uuid.uuid4().hex
    admin_url = url.set(drivername="postgresql").render_as_string(hide_password=False)
    test_url = url.set(drivername="postgresql+psycopg", database=name).update_query_dict(
        {"hostaddr": "127.0.0.1"}
    )
    engine = create_engine(test_url, poolclass=NullPool, pool_pre_ping=True)
    with psycopg.connect(admin_url, hostaddr="127.0.0.1", autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migration_url = test_url.render_as_string(hide_password=False)
            config = Config(cmd_opts=Namespace(x=[f"url={migration_url}"]))
            config.set_main_option(
                "script_location",
                str(ROOT / "src" / "backend" / "migrations"),
            )
            command.upgrade(config, "head")
            yield engine
        finally:
            engine.dispose()
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


class FakeTransport:
    """假 transport：记录调用，永不发真实 socket。"""

    def __init__(self, responses: list[tuple[int, object]] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self._responses = list(responses or [(200, {"ok": True})])

    def __call__(self, path: str, secret: str) -> tuple[int, object]:
        self.calls.append((path, secret))
        if not self._responses:
            return 200, {"ok": True}
        return self._responses.pop(0)


def _seed_licence(engine: Engine, uid: uuid.UUID, lid: uuid.UUID) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO app.users(id, username, password_hash, role, status) "
                "VALUES (:id, :u, 'x', 'user', 'approved')"
            ),
            {"id": uid, "u": f"u{uid.hex[:12]}"},
        )
        conn.execute(
            text(
                "INSERT INTO app.user_data_licences("
                "id, user_id, ciphertext, seal_key_version, licence_hmac, tier, status, deleted_at"
                ") VALUES ("
                ":id, :uid, decode('00','hex'), 1, decode(:hm,'hex'), 'annual', 'active', NULL)"
            ),
            {"id": lid, "uid": uid, "hm": uuid.uuid4().hex},
        )


def _seed_universe(engine: Engine, uid: uuid.UUID) -> None:
    from app.db.tables.market import securities, trading_calendar
    from app.db.tables.research import watchlist_items
    from sqlalchemy import insert

    with engine.begin() as conn:
        conn.execute(
            insert(trading_calendar).values(date=TRADE_DATE, is_open=True)
        )
        for code in CODES:
            conn.execute(
                insert(securities).values(
                    code=code,
                    type="stock",
                    name="虚构" + code[:6],
                    exchange="SH",
                    board="main",
                    listing_status="listed",
                )
            )
            conn.execute(
                insert(watchlist_items).values(
                    id=uuid.uuid4(),
                    user_id=uid,
                    security_code=code,
                    added_at=NOW0,
                )
            )


def _make_core(engine: Engine) -> Any:
    from app.ingest.core import IngestCore

    return IngestCore(cfg=_cfg(), engine=engine)


def _call_mairui(
    eg: Any,
    *,
    engine: Engine,
    core: Any,
    lid: uuid.UUID,
    uid: uuid.UUID,
    transport: FakeTransport,
    halt: Path,
    tmp_path: Path,
    stop: Path | None = None,
) -> Any:
    from app.ingest.state import Priority

    with eg.single_egress(engine) as issued:
        assert issued is not None, "single_egress must yield a lease in tests"
        return eg.mairui_get(
            lease=issued,
            core=core,
            engine=engine,
            licence_id=lid,
            user_id=uid,
            path="/hslt/list/",
            secret=FAKE_SECRET,
            priority=Priority.P1,
            clock=lambda: NOW0,
            stop=stop or (tmp_path / "STOP"),
            halt=halt,
            transport=transport,
        )


def _paused_until(engine: Engine, lid: uuid.UUID) -> dt.datetime | None:
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT paused_until FROM app.user_data_licences WHERE id = :i"),
            {"i": lid},
        ).scalar_one_or_none()


def _install_reject_paused_until(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE OR REPLACE FUNCTION app.gdoc546_reject_paused_until() "
                "RETURNS trigger AS $$ BEGIN "
                "IF NEW.paused_until IS DISTINCT FROM OLD.paused_until THEN "
                "RAISE EXCEPTION 'synthetic paused_until persist failure'; "
                "END IF; RETURN NEW; END; $$ LANGUAGE plpgsql;"
            )
        )
        conn.execute(
            text(
                "CREATE TRIGGER gdoc546_reject_paused_until "
                "BEFORE UPDATE ON app.user_data_licences "
                "FOR EACH ROW EXECUTE FUNCTION app.gdoc546_reject_paused_until();"
            )
        )


def _deny_non_loopback_tcp(monkeypatch: pytest.MonkeyPatch) -> None:
    real = socket.socket.connect

    def guarded(self: socket.socket, address: Any) -> None:
        if self.family in (socket.AF_UNIX, getattr(socket, "AF_UNIX", object())):
            return real(self, address)
        host = address[0] if isinstance(address, tuple) and address else address
        if host in ("127.0.0.1", "::1", "localhost"):
            return real(self, address)
        raise AssertionError(f"tests must not open non-loopback sockets: {host!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded)


def _bar(code: str, day: dt.date) -> Any:
    from app.marketdata.daily_bars import DailyBar

    px = Decimal("10.0000")
    return DailyBar(
        code=code,
        trade_date=day,
        adj_type="none",
        open=px,
        high=px,
        low=px,
        close=px,
        pre_close=px,
        volume=Decimal("10000"),
        amount=Decimal("100000.0000"),
        is_suspended=False,
    )


def _issues(engine: Engine) -> list[str]:
    from app.db.tables.realtime import pipeline_runs
    from sqlalchemy import select

    with engine.connect() as conn:
        row = conn.execute(
            select(pipeline_runs.c.stats).order_by(pipeline_runs.c.finished_at.desc())
        ).first()
    assert row is not None
    stats = row.stats if isinstance(row.stats, dict) else json.loads(row.stats)
    return list(stats.get("issues") or [])


def _fetch_via_mairui(
    *,
    engine: Engine,
    eg: Any,
    core: Any,
    uid: uuid.UUID,
    lid: uuid.UUID,
    tmp_path: Path,
    halt: Path,
    status: int,
    status_on_nth: int,
) -> tuple[int, list[tuple[str, dt.date, dt.date]]]:
    from app.ingest.daily_bars import DailyBarsGrant, fetch_mairui_daily_bars

    calls: list[tuple[str, dt.date, dt.date]] = []

    def transport(code: str, start: dt.date, end: dt.date) -> tuple[int, Any]:
        calls.append((code, start, end))
        if len(calls) == status_on_nth:
            tr = FakeTransport(responses=[(status, None)])
            _call_mairui(
                eg,
                engine=engine,
                core=core,
                lid=lid,
                uid=uid,
                transport=tr,
                halt=halt,
                tmp_path=tmp_path,
            )
            return status, None
        tr = FakeTransport(responses=[(200, {"ok": True})])
        _call_mairui(
            eg,
            engine=engine,
            core=core,
            lid=lid,
            uid=uid,
            transport=tr,
            halt=halt,
            tmp_path=tmp_path,
        )
        return 200, _bar(code, start)

    grant = DailyBarsGrant(
        uid,
        uuid.UUID(int=54601),
        lid,
        NOW0 - dt.timedelta(hours=1),
        NOW0 + dt.timedelta(hours=1),
        "0" * 64,
    )
    with engine.begin() as conn:
        written = fetch_mairui_daily_bars(
            conn,
            trade_date=TRADE_DATE,
            user_id=uid,
            transport=transport,
            stop_path=tmp_path / "STOP",
            halt_path=halt,
            grant_reader=lambda: grant,
            clock=lambda: NOW0,
        )
    return written, calls


def _assert_persist_and_shared_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    from app.ingest import egress as eg

    _deny_non_loopback_tcp(monkeypatch)
    halt = tmp_path / "HALT"
    tr = FakeTransport(responses=[(status, None)])
    with _temp_pg("gdoc546p") as engine:
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(engine, uid, lid)
        core = _make_core(engine)
        result = _call_mairui(
            eg,
            engine=engine,
            core=core,
            lid=lid,
            uid=uid,
            transport=tr,
            halt=halt,
            tmp_path=tmp_path,
        )
        assert result.signal == eg.Signal.IP_LIMITED
        assert not halt.exists(), f"{status} 常规路径不得写 HALT"
        paused = _paused_until(engine, lid)
        assert paused is not None, f"{status} 须把 paused_until 落库"
        floor = NOW0 + dt.timedelta(seconds=60)
        assert paused >= floor, f"{status} paused_until 须至少 recognized+60s，实为 {paused}"
        tr2 = FakeTransport(responses=[(200, {"ok": True})])
        with pytest.raises(eg.EgressDenied) as ei:
            _call_mairui(
                eg,
                engine=engine,
                core=core,
                lid=lid,
                uid=uid,
                transport=tr2,
                halt=halt,
                tmp_path=tmp_path,
            )
        assert ei.value.code == "core_denied"
        assert tr2.calls == [], "共享暂停后不得再发 transport"
        assert len(tr.calls) == 1
        assert not halt.exists(), "共享暂停路径不得写 HALT"


def _assert_persist_failure_writes_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    from app.ingest import egress as eg
    from app.ingest.daily_lists import DailyHaltError

    _deny_non_loopback_tcp(monkeypatch)
    halt = tmp_path / "HALT"
    tr = FakeTransport(responses=[(status, None)])
    with _temp_pg("gdoc546f") as engine:
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(engine, uid, lid)
        _install_reject_paused_until(engine)
        core = _make_core(engine)
        with pytest.raises(DailyHaltError) as ei:
            _call_mairui(
                eg,
                engine=engine,
                core=core,
                lid=lid,
                uid=uid,
                transport=tr,
                halt=halt,
                tmp_path=tmp_path,
            )
        assert ei.value.args[0] == "backoff_persist_failed"
        assert halt.is_file(), f"{status} 写库失败须写 HALT"
        assert halt.read_text(encoding="utf-8") == "licence_status_persist_failed"
        assert len(tr.calls) == 1


def _assert_fetch_records_ip_limited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    from app.ingest import egress as eg

    _deny_non_loopback_tcp(monkeypatch)
    monkeypatch.setenv("DAILY_BARS_BATCH_LIMIT", "8")
    halt = tmp_path / "HALT"
    with _temp_pg("gdoc546b") as engine:
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(engine, uid, lid)
        _seed_universe(engine, uid)
        core = _make_core(engine)
        written, calls = _fetch_via_mairui(
            engine=engine,
            eg=eg,
            core=core,
            uid=uid,
            lid=lid,
            tmp_path=tmp_path,
            halt=halt,
            status=status,
            status_on_nth=2,
        )
        assert written == 1
        assert len(calls) == 2, f"{status} 应在第二只代码后停轮"
        assert _issues(engine) == ["daily_bars_ip_limited"]
        assert not halt.exists(), f"{status} 常规路径不得写 HALT"
        paused = _paused_until(engine, lid)
        assert paused is not None
        assert paused >= NOW0 + dt.timedelta(seconds=60)


def test_mairui_get_103_persists_paused_until_at_least_60s_and_shares_pause_without_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_persist_and_shared_pause(tmp_path, monkeypatch, 103)


def test_mairui_get_429_persists_paused_until_at_least_60s_and_shares_pause_without_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_persist_and_shared_pause(tmp_path, monkeypatch, 429)


def test_mairui_get_103_persist_failure_writes_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_persist_failure_writes_halt(tmp_path, monkeypatch, 103)


def test_mairui_get_429_persist_failure_writes_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_persist_failure_writes_halt(tmp_path, monkeypatch, 429)


def test_fetch_via_mairui_get_103_records_daily_bars_ip_limited_without_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_fetch_records_ip_limited(tmp_path, monkeypatch, 103)


def test_fetch_via_mairui_get_429_records_daily_bars_ip_limited_without_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_fetch_records_ip_limited(tmp_path, monkeypatch, 429)
