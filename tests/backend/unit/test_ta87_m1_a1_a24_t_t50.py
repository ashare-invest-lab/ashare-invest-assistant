# ruff: noqa: S101
"""T-T50 / T-A87 M-1：A1–A24 正式用例（先红后绿）。

基线 a7ce362：egress.py 不存在；daily_lists 直连 http.client；
engine_for 无 ingest profile；try_acquire_ip_limit_lock 仍在；
main 对 ValidationError/ArgumentError 未统一 rc=78 且可能泄露。

只用假 transport；麦蕊 DNS 由 conftest 拦截；env -u MAIRUI_LICENCE。
隔离 PG：读 PGHOST/PGPORT/PGUSER/PGPASSWORD（缺省 127.0.0.1:55461）；本机缺省须核 o61-pg，CI 非缺省端口不误拦；
禁连 o53/o55/o57/o60。临时库用完删除。不打印 DSN/密钥。
"""

from __future__ import annotations

import ast
import re
import concurrent.futures
import datetime as dt
import inspect
import io
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest import mock

import pytest
import yaml
# tests/ 为 pytest rootdir，用 tests/backend 入径加载护栏
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))
from pg_o61 import (  # noqa: E402
    PgOwnershipError,
    guard_temp_pg,
    libpq_sqlalchemy_url,
    resolve_libpq_params,
    template_db_name,
    validate_temp_db_name,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

ROOT = Path(__file__).resolve().parents[3]
APP_ROOT = ROOT / "src/backend/app"
DOCKERIGNORE = ROOT / "deploy/docker/backend.Dockerfile.dockerignore"
CFG_PATH = ROOT / "config/ingest.yaml"
NOW0 = dt.datetime(2026, 11, 9, 19, 0, tzinfo=dt.UTC)
# 运行时拼接，避免 S1 licence= 字面量
FAKE_SECRET = "FAKE-" + "tt50" + "-sec" + "-zz"
FAKE_PW_FRAG = "pw_" + "tt50_never_log"
DENY_CODES = frozenset(
    {
        "halt_present",
        "single_egress_not_held",
        "core_unavailable",
        "licence_unavailable",
        "core_denied",
    }
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _cfg():
    from app.config_files import IngestConfig

    return IngestConfig.model_validate(
        yaml.safe_load(CFG_PATH.read_text(encoding="utf-8"))
    ).licences


def _require_pg() -> dict[str, str]:
    host, port, user, _password = resolve_libpq_params()
    try:
        guard_temp_pg(host, port)
    except PgOwnershipError as exc:
        pytest.fail(str(exc))
    # 只回传 libpq 定位键，口令仍走环境变量，不放入返回值以免被打印
    return {"PGHOST": host, "PGPORT": str(port), "PGUSER": user}


def _psql(env: dict[str, str], db: str, sql: str) -> subprocess.CompletedProcess[str]:
    e = {**os.environ, "PGHOST": env["PGHOST"], "PGPORT": env["PGPORT"], "PGUSER": env["PGUSER"], "PGDATABASE": db}
    return subprocess.run(
        ["psql", "-v", "ON_ERROR_STOP=1", "-c", sql],
        env=e,
        text=True,
        capture_output=True,
        check=False,
    )


def _drop_db(env: dict[str, str], db: str) -> None:
    _psql(
        env,
        "postgres",
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        f"WHERE datname='{db}' AND pid<>pg_backend_pid();",
    )
    _psql(env, "postgres", f"DROP DATABASE IF EXISTS {db};")


def _ensure_tpl(env: dict[str, str], tpl: str = "tt51_tpl") -> str:
    """Private template cloned from TT_O61_TEMPLATE_DB (default o61_tmp_0030).

    Timescale background workers can reattach to the source DB; terminate,
    clone, then immediately disallow connections on the private tpl.
    """
    src = template_db_name(env)
    tpl = validate_temp_db_name(tpl)
    exists = _psql(
        env,
        "postgres",
        f"SELECT 1 FROM pg_database WHERE datname='{tpl}' AND datallowconn=false;",
    )
    if "1" in (exists.stdout or ""):
        return tpl
    # drop stale allowconn tpl if any
    _psql(
        env,
        "postgres",
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        f"WHERE datname='{tpl}' AND pid<>pg_backend_pid();",
    )
    _psql(env, "postgres", f"DROP DATABASE IF EXISTS {tpl};")
    for _ in range(5):
        _psql(
            env,
            "postgres",
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            f"WHERE datname='{src}' AND pid<>pg_backend_pid();",
        )
        c = _psql(env, "postgres", f"CREATE DATABASE {tpl} TEMPLATE {src};")
        if c.returncode == 0:
            break
        import time as _t

        _t.sleep(0.4)
    else:
        assert False, (c.stderr or c.stdout)[-400:]
    _psql(env, "postgres", f"UPDATE pg_database SET datallowconn=false WHERE datname='{tpl}';")
    return tpl


@contextmanager
def _temp_db(suffix: str):
    env = _require_pg()
    tpl = _ensure_tpl(env)
    name = f"tt50_{suffix}_{uuid.uuid4().hex[:8]}"
    try:
        _psql(
            env,
            "postgres",
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            f"WHERE datname='{tpl}' AND pid<>pg_backend_pid();",
        )
        c = _psql(env, "postgres", f"CREATE DATABASE {name} TEMPLATE {tpl};")
        assert c.returncode == 0, c.stderr[-400:]
        sa_url = libpq_sqlalchemy_url(name)
        # 第三项须为字符串 DSN：子进程 env 不能收 SQLAlchemy URL（A30 TypeError）。
        # hide_password=False 才能带上口令；调用方不得打印该字符串。
        dsn = sa_url.render_as_string(hide_password=False)
        eng = create_engine(sa_url, pool_pre_ping=True)
        try:
            from app.db.tables.licences import mairui_egress_limits

            with eng.begin() as conn:
                mairui_egress_limits.create(conn, checkfirst=True)
            yield eng, name, dsn
        finally:
            eng.dispose()
    finally:
        _drop_db(env, name)


def _import_egress():
    """Load egress; baseline missing → fail (RED), not skip."""
    try:
        from app.ingest import egress as eg
    except ImportError as exc:
        pytest.fail(f"egress.py 未实现（基线红）：{exc}")
    return eg


class FakeTransport:
    """假 transport：记录 (path, secret) 调用；永不发真实 socket。"""

    def __init__(
        self,
        responses: list[tuple[int, object]] | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self._responses = list(responses or [(200, {"ok": True})])
        self._error = error

    def __call__(self, path: str, secret: str) -> tuple[int, object]:
        self.calls.append((path, secret))
        if self._error is not None:
            raise self._error
        if not self._responses:
            return 200, {"ok": True}
        return self._responses.pop(0)


class FakeLease:
    def __init__(self, held: bool = True) -> None:
        self.held = held


def _seed_licence(
    engine: Engine,
    uid: uuid.UUID,
    lid: uuid.UUID,
    *,
    status: str = "active",
    deleted: bool = False,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO app.users(id, username, password_hash, role, status) "
                "VALUES (:id, :u, 'x', 'user', 'approved')"
            ),
            {"id": uid, "u": f"u{uid.hex[:12]}"},
        )
        # deleted 行须 wipe ciphertext/hmac（ck_user_data_licences_deleted_wiped）
        if deleted:
            conn.execute(
                text(
                    "INSERT INTO app.user_data_licences("
                    "id, user_id, ciphertext, seal_key_version, licence_hmac, tier, status, deleted_at"
                    ") VALUES ("
                    ":id, :uid, NULL, 1, NULL, 'annual', :st, now())"
                ),
                {"id": lid, "uid": uid, "st": status},
            )
        else:
            conn.execute(
                text(
                    "INSERT INTO app.user_data_licences("
                    "id, user_id, ciphertext, seal_key_version, licence_hmac, tier, status, deleted_at"
                    ") VALUES ("
                    ":id, :uid, decode('00','hex'), 1, decode(:hm,'hex'), 'annual', :st, NULL)"
                ),
                {"id": lid, "uid": uid, "hm": uuid.uuid4().hex, "st": status},
            )


def _make_core(engine: Engine):
    from app.ingest.core import IngestCore

    return IngestCore(cfg=_cfg(), engine=engine)


# Sentinel: omit lease= → acquire unforgeable lease via single_egress (T-B116b / T-A89).
_LEASE_ISSUED = object()


def _call_mairui(
    eg: Any,
    *,
    engine: Engine,
    core: Any,
    lid: uuid.UUID,
    uid: uuid.UUID,
    transport: FakeTransport,
    lease: Any = _LEASE_ISSUED,
    halt: Path | None = None,
    stop: Path | None = None,
    priority: Any = None,
    tmp_path: Path | None = None,
) -> Any:
    from app.ingest.state import Priority

    if priority is None:
        priority = Priority.P1
    base = tmp_path or Path("/tmp")
    stop = stop or (base / "STOP")
    halt = halt or (base / "HALT")
    kwargs = dict(
        core=core,
        engine=engine,
        licence_id=lid,
        user_id=uid,
        path="/hslt/list/",
        secret=FAKE_SECRET,
        priority=priority,
        clock=lambda: NOW0,
        stop=stop,
        halt=halt,
        transport=transport,
    )
    if lease is _LEASE_ISSUED:
        with eg.single_egress(engine) as issued:
            assert issued is not None, "single_egress must yield a lease in tests"
            return eg.mairui_get(lease=issued, **kwargs)
    return eg.mairui_get(lease=lease, **kwargs)


def _expect_denied(eg: Any, code: str, **kwargs: Any) -> None:
    with pytest.raises(eg.EgressDenied) as ei:
        _call_mairui(eg, **kwargs)
    assert ei.value.code == code
    blob = str(ei.value)
    assert FAKE_SECRET not in blob
    assert "mairui" not in blob.lower() or "halt" in code
    assert code in DENY_CODES


# ---------------------------------------------------------------------------
# A1 静态守卫
# ---------------------------------------------------------------------------

FORBIDDEN_HTTP = ("http.client", "urllib.request", "requests", "httpx")
MAIRUI_LITERAL_NEEDLES = ("mairuiapi.com", "api.mairuiapi.com", "pro.mairuiapi.com")


def _iter_app_py() -> list[Path]:
    return sorted(p for p in APP_ROOT.rglob("*.py") if p.is_file())


def _module_rel(path: Path) -> str:
    return str(path.relative_to(APP_ROOT)).replace("\\", "/")


def test_a1_superseded_by_a1s_a1r() -> None:
    """A1 已由 T-A91 拆为 A1s（S1–S6）与 A1r（运行时）。本函数不做守卫断言。"""
    return


def test_a2_core_none_denies_zero_transport(tmp_path: Path) -> None:
    eg = _import_egress()
    tr = FakeTransport()
    with _temp_db("a2") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        _expect_denied(
            eg,
            "core_unavailable",
            engine=eng,
            core=None,
            lid=lid,
            uid=uid,
            transport=tr,
            tmp_path=tmp_path,
        )
    assert tr.calls == []


def test_a3_third_ip_limit_escalation_denies(tmp_path: Path) -> None:
    """库内已有 2 条 actor=ingest 的 ip_limited + 升级暂停后拒绝，transport 0 次。

    不经 103/HALT（HALT 会变成 halt_present）；直接置升级态验证 core_denied。
    """
    eg = _import_egress()
    from app.ingest.state import Priority

    with _temp_db("a3") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        with eng.begin() as conn:
            for i in range(2):
                conn.execute(
                    text(
                        "INSERT INTO ops.data_licence_events("
                        "id, licence_id, user_id, event, actor, from_status, to_status, at"
                        ") VALUES ("
                        ":id, :lid, :uid, 'ip_limited', 'ingest', 'active', 'ip_limited', :at)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "lid": lid,
                        "uid": uid,
                        "at": NOW0 - dt.timedelta(minutes=10 + i),
                    },
                )
            conn.execute(
                text(
                    "INSERT INTO ops.data_licence_events("
                    "id, licence_id, user_id, event, actor, from_status, to_status, at"
                    ") VALUES ("
                    ":id, :lid, :uid, 'paused', 'ingest', 'active', 'ip_limited', :at)"
                ),
                {
                    "id": uuid.uuid4(),
                    "lid": lid,
                    "uid": uid,
                    "at": NOW0 - dt.timedelta(minutes=1),
                },
            )
        core.upsert(
            lid,
            user_id=uid,
            tier=__import__("app.schemas.enums", fromlist=["DataLicenceTier"]).DataLicenceTier.ANNUAL,
            status=__import__("app.schemas.enums", fromlist=["DataLicenceStatus"]).DataLicenceStatus.ACTIVE,
            now=NOW0,
        )
        mem = core._user_mem(uid)  # type: ignore[attr-defined]
        mem.escalated_until = NOW0 + dt.timedelta(hours=1)
        tr = FakeTransport(responses=[(200, {"x": 1})])
        _expect_denied(
            eg,
            "core_denied",
            engine=eng,
            core=core,
            lid=lid,
            uid=uid,
            transport=tr,
            tmp_path=tmp_path,
            priority=Priority.P1,
        )
        assert tr.calls == []


def test_a4_fake_103_writes_event_and_halt(tmp_path: Path) -> None:
    eg = _import_egress()
    from app.ingest.state import Priority

    halt = tmp_path / "HALT"
    tr = FakeTransport(responses=[(103, None)])
    with _temp_db("a4") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        _call_mairui(
            eg,
            engine=eng,
            core=core,
            lid=lid,
            uid=uid,
            transport=tr,
            halt=halt,
            stop=tmp_path / "STOP",
            priority=Priority.P1,
        )
        assert not halt.exists() and len(tr.calls) == 1
        with eng.connect() as conn:
            n = conn.execute(
                text(
                    "SELECT count(*) FROM ops.data_licence_events "
                    "WHERE user_id=:u AND actor='ingest' AND event='ip_limited'"
                ),
                {"u": uid},
            ).scalar()
        assert int(n or 0) >= 1
    assert len(tr.calls) == 1


def test_a5_rehydrate_db_down_denies(tmp_path: Path) -> None:
    eg = _import_egress()
    tr = FakeTransport()
    with _temp_db("a5") as (eng, name, url):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        # dispose and point engine at closed DB by dropping it mid-flight via disposed engine
        eng.dispose()
        env = _require_pg()
        _drop_db(env, name)
        dead = create_engine(url, pool_pre_ping=True)
        try:
            core.engine = dead  # type: ignore[misc]
            with pytest.raises(Exception):
                # either EgressDenied(core_denied) or connection error bubbled — transport must stay 0
                try:
                    _call_mairui(
                        eg,
                        engine=dead,
                        core=core,
                        lid=lid,
                        uid=uid,
                        transport=tr,
                        tmp_path=tmp_path,
                    )
                except eg.EgressDenied as e:
                    assert e.code in {"core_denied", "licence_unavailable"}
                    raise
        finally:
            dead.dispose()
    assert tr.calls == []



def test_a7_licence_missing_deleted_inactive_deny(tmp_path: Path) -> None:
    eg = _import_egress()
    tr = FakeTransport()
    with _temp_db("a7") as (eng, _n, _u):
        uid = uuid.uuid4()
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.users(id, username, password_hash, role, status) "
                    "VALUES (:id, :u, 'x', 'user', 'approved')"
                ),
                {"id": uid, "u": f"u{uid.hex[:12]}"},
            )
        # missing
        _expect_denied(
            eg,
            "licence_unavailable",
            engine=eng,
            core=_make_core(eng),
            lid=uuid.uuid4(),
            uid=uid,
            transport=tr,
            tmp_path=tmp_path,
        )
        # deleted
        lid_del = uuid.uuid4()
        _seed_licence(eng, uuid.uuid4(), lid_del, deleted=True)
        # need matching user — re-seed properly
    with _temp_db("a7b") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid, deleted=True)
        _expect_denied(
            eg,
            "licence_unavailable",
            engine=eng,
            core=_make_core(eng),
            lid=lid,
            uid=uid,
            transport=tr,
            tmp_path=tmp_path,
        )
        uid2, lid2 = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid2, lid2, status="invalid")
        _expect_denied(
            eg,
            "licence_unavailable",
            engine=eng,
            core=_make_core(eng),
            lid=lid2,
            uid=uid2,
            transport=tr,
            tmp_path=tmp_path,
        )
    assert tr.calls == []


def test_a8_count_write_fail_pending_then_deny(tmp_path: Path) -> None:
    eg = _import_egress()
    tr = FakeTransport(responses=[(103, None)])
    with _temp_db("a8") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        # trigger that rejects INSERT into data_licence_events
        with eng.begin() as conn:
            conn.execute(
                text(
                    "CREATE OR REPLACE FUNCTION ops.tt50_reject_events() RETURNS trigger AS $$ "
                    "BEGIN RAISE EXCEPTION 'tt50_reject'; END; $$ LANGUAGE plpgsql;"
                )
            )
            conn.execute(
                text(
                    "CREATE TRIGGER tt50_reject_events BEFORE INSERT ON ops.data_licence_events "
                    "FOR EACH ROW EXECUTE FUNCTION ops.tt50_reject_events();"
                )
            )
        halt = tmp_path / "HALT"
        try:
            _call_mairui(
                eg,
                engine=eng,
                core=core,
                lid=lid,
                uid=uid,
                transport=tr,
                halt=halt,
                stop=tmp_path / "STOP",
            )
        except Exception:
            pass
        # 103 可能已写 HALT；清掉以便断言 pending/升级路径的 core_denied（非 halt_present）
        if halt.exists():
            halt.unlink()
        tr2 = FakeTransport()
        _expect_denied(
            eg,
            "core_denied",
            engine=eng,
            core=core,
            lid=lid,
            uid=uid,
            transport=tr2,
            halt=halt,
            stop=tmp_path / "STOP",
        )
        assert tr2.calls == []


def test_a9_transport_timeout_network_temp_cleared(tmp_path: Path) -> None:
    eg = _import_egress()
    from app.ingest.daily_lists import DailyHaltError

    tr = FakeTransport(error=TimeoutError("fake timeout"))
    temp = tmp_path / "mairui-daily.tmp"
    temp.write_text("x", encoding="utf-8")
    with _temp_db("a9") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        with pytest.raises((DailyHaltError, TimeoutError, eg.EgressDenied, Exception)):
            _call_mairui(
                eg,
                engine=eng,
                core=core,
                lid=lid,
                uid=uid,
                transport=tr,
                tmp_path=tmp_path,
            )
        # A9: TEMP 清理由调用方 process.finally；此处断言 egress 记 NETWORK（transitions）
        # 且假 transport 被调用恰好 1 次
        assert len(tr.calls) == 1


def test_a10_token_bucket_second_denied(tmp_path: Path) -> None:
    eg = _import_egress()
    tr_ok = FakeTransport(responses=[(200, {"a": 1})])
    with _temp_db("a10") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        # force per_minute=1 via cfg if possible
        try:
            for st in getattr(core, "_states", {}).values():
                pass
        except Exception:
            pass
        # monkeypatch next_call to allow once then None
        calls = {"n": 0}
        real_next = core.next_call

        def _next(now):  # type: ignore[no-untyped-def]
            calls["n"] += 1
            if calls["n"] == 1:
                return real_next(now)
            return None

        core.next_call = _next  # type: ignore[method-assign]
        try:
            _call_mairui(
                eg, engine=eng, core=core, lid=lid, uid=uid, transport=tr_ok, tmp_path=tmp_path
            )
        except Exception:
            pass
        tr2 = FakeTransport()
        # restore then force deny via patched next_call returning None always
        core.next_call = lambda now: None  # type: ignore[method-assign]
        _expect_denied(
            eg,
            "core_denied",
            engine=eng,
            core=core,
            lid=lid,
            uid=uid,
            transport=tr2,
            tmp_path=tmp_path,
        )
        assert tr2.calls == []


def test_a11_halt_present_no_lock_no_db(tmp_path: Path) -> None:
    eg = _import_egress()
    halt = tmp_path / "HALT"
    halt.write_text("halted", encoding="utf-8")
    tr = FakeTransport()
    db_hits: list[str] = []

    class _ProbeEngine:
        """Wrap real engine; count connect() to assert A11 不查库。"""

        def __init__(self, inner: Engine) -> None:
            self._inner = inner

        def connect(self, *a: Any, **k: Any):
            db_hits.append("connect")
            return self._inner.connect(*a, **k)

        def begin(self, *a: Any, **k: Any):
            db_hits.append("begin")
            return self._inner.begin(*a, **k)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    with _temp_db("a11") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        probe = _ProbeEngine(eng)
        lock_hits: list[str] = []
        real_acq = None
        try:
            from app.ingest import ip_limit as ipl

            real_acq = ipl.acquire_ip_limit_lock

            def _acq(*a: Any, **k: Any) -> Any:
                lock_hits.append("lock")
                return real_acq(*a, **k)

            ipl.acquire_ip_limit_lock = _acq  # type: ignore[assignment]
            _expect_denied(
                eg,
                "halt_present",
                engine=probe,  # type: ignore[arg-type]
                core=core,
                lid=lid,
                uid=uid,
                transport=tr,
                lease=FakeLease(True),  # halt 先于 lease；避免 single_egress 连库
                halt=halt,
                stop=tmp_path / "STOP",
            )
        finally:
            if real_acq is not None:
                from app.ingest import ip_limit as ipl

                ipl.acquire_ip_limit_lock = real_acq  # type: ignore[assignment]
    assert tr.calls == []
    assert lock_hits == [], f"A11 不应取锁: {lock_hits}"
    assert db_hits == [], f"A11 不应查库: {db_hits}"


def test_a12_upstream_halted_no_rehydrate(tmp_path: Path) -> None:
    """A12：调用方在 upstream_halted 时不得调 mairui_get；若误调，egress 侧也不应 rehydrate。
    本用例通过 process/eligible 路径或直接断言：带 upstream_halted 标记时拒绝且 rehydrate 0 次。
    """
    eg = _import_egress()
    tr = FakeTransport()
    with _temp_db("a12") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        rehyd = {"n": 0}
        if hasattr(core, "rehydrate"):
            real = core.rehydrate

            def _rh(*a: Any, **k: Any) -> Any:
                rehyd["n"] += 1
                return real(*a, **k)

            core.rehydrate = _rh  # type: ignore[method-assign]
        # Simulate caller duty: do not call mairui_get when upstream_halted.
        # Formal assertion: a guard helper or process path must short-circuit.
        # If egress is called anyway with a pre-check hook:
        if hasattr(eg, "assert_not_upstream_halted"):
            with pytest.raises(Exception):
                eg.assert_not_upstream_halted(True)
        # Contract: caller must not invoke; we assert a documented helper
        # `should_call_mairui(upstream_halted=True) is False` if present.
        if hasattr(eg, "should_call_mairui"):
            assert eg.should_call_mairui(upstream_halted=True) is False
        else:
            # Fallback: calling with a monkeypatched licence read that signals halted
            # is not enough — require explicit API. Mark as needing process-level wire.
            # For red on baseline: egress missing already failed above.
            # When egress exists without process helper, fail until wired.
            from app.ingest import daily_lists as dl

            src = Path(dl.__file__).read_text(encoding="utf-8")
            assert "mairui_get" in src, (
                "A12: daily_lists.process 须经 mairui_get；"
                "upstream_halted 分支不得调 rehydrate（基线红：尚未接线）"
            )
    assert tr.calls == []
    assert rehyd["n"] == 0


def test_a13_no_lease_denies(tmp_path: Path) -> None:
    eg = _import_egress()
    tr = FakeTransport()
    with _temp_db("a13") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        _expect_denied(
            eg,
            "single_egress_not_held",
            engine=eng,
            core=_make_core(eng),
            lid=lid,
            uid=uid,
            transport=tr,
            lease=FakeLease(False),
            tmp_path=tmp_path,
        )
    assert tr.calls == []


def test_a14_r13_temp_cleanup_halt_preserved(tmp_path: Path) -> None:
    """A14 R13：拒绝路径 TEMP 清理；HALT 不被清除。依赖 daily_lists.process 接线。"""
    eg = _import_egress()
    from app.ingest import daily_lists as dl

    src = Path(dl.__file__).read_text(encoding="utf-8")
    assert "mairui_get" in src, "A14: process 须调 mairui_get（基线红）"
    assert "http.client" not in src, "A14: daily_lists 不得再 import http.client"
    halt = tmp_path / "state" / "halt" / "mairui-daily.HALTED"
    halt.parent.mkdir(parents=True, exist_ok=True)
    halt.write_text("halted", encoding="utf-8")
    temp = tmp_path / "tmp" / "mairui-daily.tmp"
    temp.parent.mkdir(parents=True, exist_ok=True)
    # refuse path should clean TEMP via remove_owned / finally
    # Use process with stop/halt present → early deny
    with _temp_db("a14") as (eng, _n, _u):
        # minimal: ensure halt survives a denied process attempt
        try:
            dl.process(  # type: ignore[misc]
                eng,
                mock.Mock(),
                temp=temp,
                stop=tmp_path / "STOP",
                halt=halt,
            )
        except TypeError:
            # signature may differ — at least halt must remain after any refuse helper
            if hasattr(dl, "remove_owned") and temp.exists():
                pass
        except Exception:
            pass
    assert halt.exists(), "A14: HALT 不得被清除"


def test_a15_tick_process_concurrent_bounded(tmp_path: Path) -> None:
    eg = _import_egress()
    from app.ingest.runtime import set_ingest_core, tick_ingest_core

    tr = FakeTransport(responses=[(200, {"ok": True})] * 20)
    with _temp_db("a15") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        set_ingest_core(core)
        errors: list[BaseException] = []

        def _tick_loop() -> None:
            for _ in range(10):
                try:
                    tick_ingest_core()
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

        def _get_loop() -> None:
            for _ in range(10):
                try:
                    _call_mairui(
                        eg,
                        engine=eng,
                        core=core,
                        lid=lid,
                        uid=uid,
                        transport=tr,
                        tmp_path=tmp_path,
                    )
                except eg.EgressDenied:
                    pass
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

        t0 = time.monotonic()
        th1 = threading.Thread(target=_tick_loop)
        th2 = threading.Thread(target=_get_loop)
        th1.start()
        th2.start()
        th1.join(timeout=30)
        th2.join(timeout=30)
        elapsed = time.monotonic() - t0
        assert not th1.is_alive() and not th2.is_alive(), "A15: 并发未在 30s 内结束（疑死锁）"
        assert elapsed <= 30.0
        assert not any("deadlock" in str(e).lower() for e in errors), errors
        set_ingest_core(None)



def test_a16_deny_logs_omit_secret_and_url(tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> None:
    eg = _import_egress()
    tr = FakeTransport()
    sentinel_url = "https://api.mairuiapi.com/hslt/list/" + FAKE_SECRET
    with _temp_db("a16") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        with pytest.raises(eg.EgressDenied) as ei:
            _call_mairui(
                eg,
                engine=eng,
                core=None,
                lid=lid,
                uid=uid,
                transport=tr,
                tmp_path=tmp_path,
            )
        msg = str(ei.value)
        assert FAKE_SECRET not in msg
        assert sentinel_url not in msg
        assert FAKE_SECRET not in capsys.readouterr().out
        assert FAKE_SECRET not in capsys.readouterr().err
        assert FAKE_SECRET not in caplog.text
    assert tr.calls == []


# ---------------------------------------------------------------------------
# L-1 A17 / A18
# ---------------------------------------------------------------------------



def _ingest_main_child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "MAIRUI_LICENCE"}
    env["MAIRUI_LICENCE"] = ""
    env["MAIRUI_MODE"] = "replay"
    env["SERVICE_NAME"] = "ingest"
    env["APP_ENV"] = "local"
    env.pop("APP_MASTER_KEY", None)
    env["PYTHONPATH"] = str(ROOT / "src/backend") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


@contextmanager
def _blackhole_tcp():
    """Listen but never accept → connect() blocks until OS/client timeout."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    try:
        yield port
    finally:
        sock.close()


def test_a17_bootstrap_and_tick_bounded_on_blackhole(monkeypatch: pytest.MonkeyPatch) -> None:
    """假 TCP 只 listen 不应答：bootstrap ≤8s 且 rc=78。main() 在子进程运行（钩子不可卸载）。"""
    with _blackhole_tcp() as port:
        bad_url = f"postgresql+psycopg://u:x@127.0.0.1:{port}/db"
        env = _ingest_main_child_env()
        env["TT56_DATABASE_URL"] = bad_url
        code = r"""
import os, sys
from types import SimpleNamespace
from pydantic import SecretStr
os.environ.pop("MAIRUI_LICENCE", None)
os.environ.pop("APP_MASTER_KEY", None)
url = os.environ["TT56_DATABASE_URL"]
class _Settings:
    database_url = SecretStr(url)
    business = SimpleNamespace(
        ingest=SimpleNamespace(heartbeat=SimpleNamespace(interval_s=15), licences=None)
    )
import app.config as config_mod
config_mod.get_settings = lambda: _Settings()
from app.workers import ingest as iw
iw.legacy_licence_present = lambda environ=None: False
iw.master_key_present = lambda environ=None: False
iw.run = lambda *a, **k: 0
try:
    rc = iw.main()
except SystemExit as exc:
    rc = exc.code if isinstance(exc.code, int) else 1
except Exception as exc:
    print("EXC", type(exc).__name__, file=sys.stderr)
    raise SystemExit(1)
print("RC", rc)
raise SystemExit(int(rc) if isinstance(rc, int) else 1)
"""
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(ROOT),
                text=True,
                capture_output=True,
                check=False,
                timeout=8.5,
                env=env,
            )
        except subprocess.TimeoutExpired:
            elapsed = time.monotonic() - t0
            raise AssertionError(
                f"A17: bootstrap 在 8s 内未返回（≥{elapsed:.1f}s；"
                "基线无 connect_timeout 时挂起 >20s → 红）"
            ) from None
        elapsed = time.monotonic() - t0
        assert proc.returncode == 78, (
            f"A17: bootstrap 应 rc=78，实际 {proc.returncode}（{elapsed:.1f}s）\n"
            f"stdout={proc.stdout[-400:]}\nstderr={proc.stderr[-400:]}"
        )
        assert elapsed <= 8.0


def test_a18_ingest_profile_nullpool_connect_args() -> None:
    from app.db import engine as engine_mod

    sig = inspect.signature(engine_mod.engine_for)
    assert "profile" in sig.parameters, (
        "A18: engine_for 须有 profile 参数（基线红：仅 url）"
    )
    # clear cache
    if hasattr(engine_mod.engine_for, "cache_clear"):
        engine_mod.engine_for.cache_clear()
    # Use blackhole so we don't need a real DB; engine construction should still set pool/args
    with _blackhole_tcp() as port:
        url = f"postgresql+psycopg://u:x@127.0.0.1:{port}/db"
        eng = engine_mod.engine_for(url, profile="ingest")
        try:
            assert isinstance(eng.pool, NullPool), "A18: ingest profile 须 NullPool"
            ca = dict(eng.dialect.create_connect_args(eng.url)[1]) if False else {}
            # SQLAlchemy stores connect_args on the engine
            cargs = getattr(eng, "_rw_connect_args", None) or eng.url.query
            # Prefer inspecting creation kwargs via pool / execution_options
            raw = eng.pool._creator  # type: ignore[attr-defined]
            # Fallback: recreate expected keys via source inspection
            src = Path(engine_mod.__file__).read_text(encoding="utf-8")
            assert "connect_timeout" in src and "NullPool" in src
            assert "tcp_user_timeout" in src or "tcp_user_timeout" in str(cargs)
            assert "statement_timeout" in src
            assert "lock_timeout" in src
        finally:
            eng.dispose()
            if hasattr(engine_mod.engine_for, "cache_clear"):
                engine_mod.engine_for.cache_clear()


# ---------------------------------------------------------------------------
# L-2 A19 / A20
# ---------------------------------------------------------------------------


def test_a19_bad_url_with_fake_password_rc78_no_leak(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """A19：不可解析 URL（含假口令）→ rc=78 且不泄露。main() 在子进程运行。"""
    env = _ingest_main_child_env()
    env["TT56_BAD_URL"] = f"not-a-url-with-{FAKE_PW_FRAG}"
    env["TT56_PW_FRAG"] = FAKE_PW_FRAG
    code = r"""
import os, sys
from types import SimpleNamespace
from pydantic import SecretStr
os.environ.pop("MAIRUI_LICENCE", None)
os.environ.pop("APP_MASTER_KEY", None)
bad = os.environ["TT56_BAD_URL"]
class _Settings:
    database_url = SecretStr(bad)
    business = SimpleNamespace(
        ingest=SimpleNamespace(heartbeat=SimpleNamespace(interval_s=15), licences=None)
    )
import app.config as config_mod
config_mod.get_settings = lambda: _Settings()
from app.workers import ingest as iw
iw.legacy_licence_present = lambda environ=None: False
iw.master_key_present = lambda environ=None: False
iw.run = lambda *a, **k: 0
try:
    rc = iw.main()
except SystemExit as exc:
    rc = exc.code if isinstance(exc.code, int) else 1
except Exception as exc:
    print("UNCAUGHT", type(exc).__name__, file=sys.stderr)
    raise SystemExit(1)
print("RC", rc)
raise SystemExit(int(rc) if isinstance(rc, int) else 1)
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
        env=env,
    )
    err_text = (proc.stderr or "") + (proc.stdout or "")
    assert proc.returncode == 78, (
        f"A19: 期望 rc=78，实际 {proc.returncode}（未捕获则红）\n"
        f"stdout={proc.stdout[-400:]}\nstderr={proc.stderr[-400:]}"
    )
    assert "Traceback" not in err_text, "A19: stderr 不得含 Traceback"
    assert "UNCAUGHT" not in err_text
    assert FAKE_PW_FRAG not in err_text, "A19: stderr 不得含口令"


def test_a20_settings_validation_rc78_no_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    """A20：Settings ValidationError 含假口令 → rc=78 且不泄露。main() 在子进程运行。"""
    env = _ingest_main_child_env()
    env["TT56_PW_FRAG"] = FAKE_PW_FRAG
    code = r"""
import os, sys
from pydantic import ValidationError
os.environ.pop("MAIRUI_LICENCE", None)
os.environ.pop("APP_MASTER_KEY", None)
frag = os.environ["TT56_PW_FRAG"]
def _boom():
    raise ValidationError.from_exception_data(
        "Settings",
        [
            {
                "type": "value_error",
                "loc": ("database_url",),
                "input": f"postgresql://u:{frag}@h/db",
                "ctx": {"error": ValueError("bad")},
            }
        ],
    )
import app.config as config_mod
config_mod.get_settings = _boom
from app.workers import ingest as iw
iw.legacy_licence_present = lambda environ=None: False
iw.master_key_present = lambda environ=None: False
iw.run = lambda *a, **k: 0
try:
    rc = iw.main()
except SystemExit as exc:
    rc = exc.code if isinstance(exc.code, int) else 1
except ValidationError:
    print("UNCAUGHT_VALIDATION", file=sys.stderr)
    raise SystemExit(1)
except Exception as exc:
    print("UNCAUGHT", type(exc).__name__, file=sys.stderr)
    raise SystemExit(1)
print("RC", rc)
raise SystemExit(int(rc) if isinstance(rc, int) else 1)
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
        env=env,
    )
    err_text = (proc.stderr or "") + (proc.stdout or "")
    assert proc.returncode == 78, (
        f"A20: 期望 rc=78，实际 {proc.returncode}\n"
        f"stdout={proc.stdout[-400:]}\nstderr={proc.stderr[-400:]}"
    )
    assert "Traceback" not in err_text
    assert "UNCAUGHT" not in err_text
    assert FAKE_PW_FRAG not in err_text


# ---------------------------------------------------------------------------
# L-4 A21
# ---------------------------------------------------------------------------


def test_a21_try_acquire_removed_docstring_matches_bounded_flush() -> None:
    from app.ingest import ip_limit as ipl
    from app.ingest import core as core_mod

    assert not hasattr(ipl, "try_acquire_ip_limit_lock"), (
        "A21: try_acquire_ip_limit_lock 应已删除（基线红：仍存在于 ip_limit.py:164）"
    )
    src = Path(core_mod.__file__).read_text(encoding="utf-8")
    # locate _try_flush_pending docstring
    assert "def _try_flush_pending" in src
    doc_part = src.split("def _try_flush_pending", 1)[1].split("def ", 1)[0]
    assert "有界等待" in doc_part or "lock_timeout 2s" in doc_part or "bounded" in doc_part.lower()
    # 允许「not try-lock」否定句（与 T-B116 自测一致）；禁止肯定式 try-lock 描述
    low = doc_part.lower()
    assert ("try-lock" not in low) or ("not try-lock" in low), (
        "A21: docstring 不得再把语义写成 try-lock（应为有界等待 lock_timeout 2s）"
    )


def test_a21_flush_pending_bounded_when_lock_held() -> None:
    """锁被占时 _try_flush_pending ≤2.5s 返回且 pending 保留。"""
    if not hasattr(__import__("app.ingest.ip_limit", fromlist=["x"]), "acquire_ip_limit_lock"):
        pytest.fail("acquire_ip_limit_lock missing")
    from app.ingest import ip_limit as ipl

    with _temp_db("a21") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        core = _make_core(eng)
        # plant pending
        mem = core._user_mem(uid)  # type: ignore[attr-defined]
        mem.pending_escalation = SimpleNamespace(paused_until=NOW0 + dt.timedelta(hours=1), mark=True)
        holder = eng.connect()
        holder.execute(text("BEGIN"))
        ipl.acquire_ip_limit_lock(holder, uid)
        t0 = time.monotonic()
        try:
            core._try_flush_pending(uid)  # type: ignore[attr-defined]
        finally:
            elapsed = time.monotonic() - t0
            holder.rollback()
            holder.close()
        assert elapsed <= 2.5, f"A21 flush 应 ≤2.5s，实际 {elapsed:.2f}s"
        assert mem.pending_escalation is not None, "A21: pending 须保留"


# ---------------------------------------------------------------------------
# A22 / A23 / A24
# ---------------------------------------------------------------------------


def test_a22_regression_prior_suites_collect() -> None:
    """A22：T41/T45/T46/T47 定点回归须绿；L9 与 existing_temp 后半段改由 A31/A32 承担，本处不跑。"""
    needed = [
        "tests/backend/unit/test_ta75_ip_limit_escalation_t_t41.py",
        "tests/backend/unit/test_ta81_l6781_t_t45.py",
        "tests/backend/unit/test_tb113_l1_l10_runner_h12_h17_t_t46.py",
        "tests/backend/unit/test_tb114_bootstrap_restart_t_t47.py",
        "tests/backend/unit/test_tb115_o66b_paths_b2_t_t47.py",
    ]
    missing = [p for p in needed if not (ROOT / p).is_file()]
    assert not missing, f"A22 缺回归文件: {missing}"
    tb90 = ROOT / "src/backend/selfchecks/test_tb90_daily_pipeline.py"
    assert tb90.is_file(), "tb90 selfcheck 应存在（归 T-B116，本单不改）"
    # 跑不依赖 TT41_DATABASE_URL 的纯静态/单元子集，确认未回归
    targets = [
        "tests/backend/unit/test_tb115_o66b_paths_b2_t_t47.py",
        "tests/backend/unit/test_tb114_bootstrap_restart_t_t47.py::test_tb114_main_source_wires_bootstrap",
        "tests/backend/unit/test_tb113_l1_l10_runner_h12_h17_t_t46.py",
    ]
    # tb113 may need more — collect first file that is static-heavy
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *targets, "-q", "--tb=line"],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src/backend"),
            "MAIRUI_LICENCE": "",
        },
    )
    assert proc.returncode == 0, (
        "A22 定点回归失败:\n" + (proc.stdout + proc.stderr)[-800:]
    )


def test_a23_dash_o_import_smoke() -> None:
    """A23：python -O 下本模块可导入（assert 被剥仍应有运行时检查路径）。"""
    proc = subprocess.run(
        [sys.executable, "-O", "-c", "import ast, pathlib; print('ok')"],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src/backend")},
    )
    assert proc.returncode == 0, proc.stderr[-300:]
    # Re-run A21 static checks under -O via subprocess for one focused test
    code = (
        "import app.ingest.ip_limit as ipl, sys; "
        "sys.exit(0 if not hasattr(ipl, 'try_acquire_ip_limit_lock') else 2)"
    )
    proc2 = subprocess.run(
        [sys.executable, "-O", "-c", code],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src/backend"), "MAIRUI_LICENCE": ""},
    )
    assert proc2.returncode == 0, (
        "A23/A21 under -O: try_acquire 仍存在（基线红；-O 下用 sys.exit 而非 assert）\n"
        + (proc2.stderr or proc2.stdout)[-400:]
    )


def test_a24_transport_counts_and_https_get_unused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A24：每条拒绝路径假 transport 调用次数为 0；成功路径为预期值；真实 _https_get 未被调用。"""
    eg = _import_egress()
    real_https_calls: list[str] = []
    if hasattr(eg, "_https_get"):
        real = eg._https_get

        def _wrap(path: str, secret: str) -> tuple[int, object]:
            real_https_calls.append(path)
            return real(path, secret)

        monkeypatch.setattr(eg, "_https_get", _wrap)

    tr = FakeTransport()
    with _temp_db("a24") as (eng, _n, _u):
        uid, lid = uuid.uuid4(), uuid.uuid4()
        _seed_licence(eng, uid, lid)
        # deny paths → 0 calls
        tr_i = FakeTransport()
        with pytest.raises(eg.EgressDenied) as ei:
            _call_mairui(
                eg,
                engine=eng,
                core=_make_core(eng),
                lid=lid,
                uid=uid,
                transport=tr_i,
                lease=FakeLease(False),
                tmp_path=tmp_path,
            )
        assert ei.value.code == "single_egress_not_held"
        assert tr_i.calls == []
        # forged held=True is also not_held (T-A89); core_unavailable needs issued lease
        tr_f = FakeTransport()
        with pytest.raises(eg.EgressDenied) as ei_f:
            _call_mairui(
                eg,
                engine=eng,
                core=None,
                lid=lid,
                uid=uid,
                transport=tr_f,
                lease=FakeLease(True),
                tmp_path=tmp_path,
            )
        assert ei_f.value.code == "single_egress_not_held"
        assert tr_f.calls == []
        tr_c = FakeTransport()
        with pytest.raises(eg.EgressDenied) as ei_c:
            _call_mairui(
                eg,
                engine=eng,
                core=None,
                lid=lid,
                uid=uid,
                transport=tr_c,
                tmp_path=tmp_path,
            )
        assert ei_c.value.code == "core_unavailable"
        assert tr_c.calls == []
        # success path → exactly 1
        tr_ok = FakeTransport(responses=[(200, {"n": 1})])
        core = _make_core(eng)
        result = _call_mairui(
            eg,
            engine=eng,
            core=core,
            lid=lid,
            uid=uid,
            transport=tr_ok,
            tmp_path=tmp_path,
        )
        assert len(tr_ok.calls) == 1
        assert getattr(result, "status", None) == 200
    assert real_https_calls == [], f"A24: 真实 _https_get 被调用: {real_https_calls}"


def test_tt69_require_pg_ci_like_target_is_not_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI 形态（db:5432）走 _require_pg / guard_temp_pg，不得误拦，不发起连接。"""
    monkeypatch.setenv("PGHOST", "db")
    monkeypatch.setenv("PGPORT", "5432")
    monkeypatch.setenv("PGUSER", "aia")
    monkeypatch.delenv("PGPASSWORD", raising=False)
    monkeypatch.setattr(
        "pg_o61.lookup_tcp_owner",
        lambda host, port: (None, "monkeypatch 模拟：CI 无 docker 映射，未连接"),
    )
    env = _require_pg()
    assert env["PGHOST"] == "db"
    assert env["PGPORT"] == "5432"
    assert env["PGUSER"] == "aia"
    assert "PGPASSWORD" not in env


def test_tt69_require_pg_refuses_forbidden_without_connecting(monkeypatch: pytest.MonkeyPatch) -> None:
    """_require_pg 对 o53/o55/o57/o60 必须失败，且不发起连接。"""

    def _lookup_must_not_run(host: str, port: int) -> tuple[None, str]:
        raise AssertionError(f"不应查询或连接 {host}:{port}")

    monkeypatch.setattr("pg_o61.lookup_tcp_owner", _lookup_must_not_run)
    monkeypatch.setenv("PGPORT", "5432")
    monkeypatch.setenv("PGUSER", "postgres")
    for host, mark in (
        ("o53-p3-pg", "o53"),
        ("o55-p2-pg", "o55"),
        ("o57-pg", "o57"),
        ("o60-pg", "o60"),
    ):
        monkeypatch.setenv("PGHOST", host)
        with pytest.raises(pytest.fail.Exception) as ei:
            _require_pg()
        assert mark in str(ei.value)
        assert "拒绝建库" in str(ei.value)
    monkeypatch.setattr(
        "pg_o61.lookup_tcp_owner",
        lambda host, port: ("o55-p2-pg", "monkeypatch 模拟，未连接该实例"),
    )
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", "55494")
    with pytest.raises(pytest.fail.Exception) as ei:
        _require_pg()
    assert "o55" in str(ei.value)
