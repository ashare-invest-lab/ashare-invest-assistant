"""G12-ALERT-1209：``GET /admin/ingest/status`` 的回执告警。

覆盖契约 §4 的 T01、T02、T04、T05、T06、T07、T09 与 §8.1 补验收 ①：从 ingest 维护轮经 Redis
到管理端路由。只用虚构回执、替身 Redis 和进程内客户端，不碰 ``/run/aia``，也不需要真实 Redis。
投影本身（受限读取、F7 绑定、维护轮）见 ``tests/backend/unit/test_receipt_metadata.py``。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import redis

from app.auth import deps
from app.config import ConfigError
from app.ingest import benchmark_close, daily_bars, daily_lists, receipt_metadata as rm, runtime
from app.licences import ingest_status
from app.master import daily_delivery
from app.workers import ingest

from tests.backend.api_app.test_admin_users_patch_t_b150 import offline_client  # noqa: F401
from tests.backend.unit.test_receipt_metadata import (
    BUDGET_SUFFIX,
    F1,
    F2,
    F4,
    F5,
    F7,
    F9,
    HEARTBEAT,
    KEY,
    NOW,
    OTHERS,
    Store,
    STEP,
    Clock,
    alert,
    forge_root,
    install,
    install_all,
    missing,
    path_of,
    unavailable,
    valid,
    write,
)

pytestmark = pytest.mark.unit

SECOND = dt.timedelta(seconds=1)
DAY = dt.timedelta(days=1)
HALTED = "麦蕊全部采集已暂停（含实时行情、分时、历史日线和例行日线）"
LICENCES = (
    "00000000-0000-4000-8000-0000000000a1",
    "00000000-0000-4000-8000-0000000000a2",
    "00000000-0000-4000-8000-0000000000a3",
)
#: 既有告警的替身，取自 ``test_ingest_halt_alert.py`` 的排序夹具。
OTHER = [
    {"key": "master.snapshot_rejected", "level": "critical", "message": "名单"},
    {"key": "daily_bars.close_recon", "level": "warning", "message": "对账"},
    {"key": "master.quote_missing", "level": "warning", "message": "行情"},
]
WHOLE_UNAVAILABLE = [dict(rm.PROJECTION_UNAVAILABLE)]
EXPIRING_F4 = alert("receipt.expiring", "warning", F4)
MISSING_OTHERS = missing(*OTHERS)
#: 新增投影、告警和日志里不得出现的字段名。
FORBIDDEN_NAMES = ("licence_id", "user_id", "quota_reference", "sha256", "codes", "manual_attempts")
CONTENT_SENTINEL = "SENTINEL-CONTENT-5d1e"
NAME_SENTINEL = "SENTINEL-NAME-8b27"
EXCEPTION_SENTINEL = "SENTINEL-EXCEPTION-3f94"
SENTINELS = (CONTENT_SENTINEL, NAME_SENTINEL, EXCEPTION_SENTINEL)
VOLUME_PATHS = ("open_entry", "entry_missing", "list_candidates", "read_content")
UNUSABLE = [
    "missing-key", "empty-array", "bad-json", "missing-domain", "extra-field",
    "f7-missing-mixed", "observed-mismatch", "get-error",
]


def full(*receipt: dict[str, str], halted: bool = False) -> list[dict[str, str]]:
    """服务端的合并与稳定排序：停闩、收盘对账、回执键、master.*，再把 critical 放在前面。"""
    alerts = [{"level": "critical", "key": "mairui.halted", "message": HALTED}] if halted else []
    alerts += [OTHER[1], *receipt, OTHER[0], OTHER[2]]
    return sorted(alerts, key=lambda a: a["level"] != "critical")


def guard_volume(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    """把读、查、枚举回执路径换成会直接失败的替身。"""
    guards = {name: Mock(side_effect=AssertionError(f"API must not {name}")) for name in VOLUME_PATHS}
    for name, guard in guards.items():
        monkeypatch.setattr(rm, name, guard)
    return guards


@pytest.fixture
def monitor(request, make_settings, monkeypatch, tmp_path):
    """管理端路由 + 维护轮 + 替身 Redis + 受信回执目录；两端开关默认都开着。"""
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("INGEST_RECEIPT_ALERTS_ENABLED", raising=False)
    offline = request.getfixturevalue("offline_client")
    client = offline.client
    clock = Clock(NOW)
    store = Store(clock)

    def settings(**overrides: Any) -> Any:
        params = {"database_url": None, "ingest_receipt_alerts_enabled": True}
        return make_settings(**{**params, **overrides})

    current = [settings()]
    engine = SimpleNamespace(connect=lambda: nullcontext(Mock()))
    client.app.dependency_overrides.update(
        {
            deps.get_settings: lambda: current[0],
            deps.get_engine: lambda: engine,
            deps.get_redis: lambda: store.rds,
        }
    )
    monkeypatch.setattr(ingest_status, "now_utc", clock)
    monkeypatch.setattr(ingest_status.service, "ingest_licences", lambda *_: ([], False))
    for name, value in [
        ("_leader", None),
        ("_oldest_queued", {}),
        ("_errors_24h", []),
        ("_used_last_minute", 0),
        ("_ip_alerts_24h", 0),
        ("master_alerts", [OTHER[0], OTHER[2]]),
        ("close_recon_alerts", [OTHER[1]]),
    ]:
        monkeypatch.setattr(ingest_status, name, Mock(return_value=value))
    monkeypatch.setattr(ingest, "INSTANCE_ID", "synthetic")
    monkeypatch.setattr(ingest, "time", SimpleNamespace(time=lambda: (clock.now + clock.step).timestamp()))
    monkeypatch.setattr(redis.Redis, "from_url", Mock(return_value=store.rds))
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared")
    monkeypatch.setattr(daily_bars, "HALT", tmp_path / "history")
    monkeypatch.setattr(daily_bars, "ROUTINE_HALT", tmp_path / "routine")
    root = tmp_path / "receipts"
    root.mkdir()
    root.chmod(0o755)
    monkeypatch.setattr(rm, "ROOT", root)
    monkeypatch.setattr(rm, "now_utc", clock)
    monkeypatch.setattr(rm, "live_budget_issue", lambda: None)
    forge_root(monkeypatch, root)

    def read() -> Any:
        response = client.get("/api/v1/admin/ingest/status")
        assert response.status_code == 200, response.text
        return response

    def receipt_alerts() -> list[dict[str, str]]:
        return [a for a in read().json()["alerts"] if a["key"].startswith("receipt.")]

    def api(settings_object: Any) -> None:
        current[0] = settings_object

    def use_default() -> Any:
        """不带开关参数构造：也就是部署默认值。"""
        return make_settings(database_url=None)

    return SimpleNamespace(
        offline=offline, client=client, store=store, clock=clock, root=root, settings=settings,
        read=read, receipt_alerts=receipt_alerts, api=api, default=use_default,
        publish=lambda **overrides: ingest.write_heartbeat(settings(**overrides)),
        halt=tmp_path / "shared",
    )


def projection(monitor: SimpleNamespace) -> list[dict[str, Any]]:
    return json.loads(monitor.store.get(KEY))


# ---------------------------------------------------------------- 开关


def test_switch_defaults_off_and_follows_only_its_environment_variable(make_settings, monkeypatch) -> None:
    monkeypatch.delenv("INGEST_RECEIPT_ALERTS_ENABLED", raising=False)
    assert make_settings().ingest_receipt_alerts_enabled is False  # 默认关
    for raw, expected in (("1", True), ("true", True), ("on", True), ("0", False), ("false", False)):
        monkeypatch.setenv("INGEST_RECEIPT_ALERTS_ENABLED", raw)
        assert make_settings().ingest_receipt_alerts_enabled is expected, raw
    monkeypatch.delenv("INGEST_RECEIPT_ALERTS_ENABLED", raising=False)
    # 不是业务配置键：走业务覆盖的环境变量会被配置校验拒绝。
    monkeypatch.setenv("BUSINESS__INGEST__RECEIPT_ALERTS_ENABLED", "true")
    with pytest.raises(ConfigError, match="不允许的业务配置环境变量"):
        make_settings()


# ---------------------------------------------------------------- T01


#: 一次请求里读钟两次：既有告警读一次，回执告警在投影 GET 之后再读一次。
READING = NOW + 2 * STEP


def read_at_the_same_moment(monitor) -> Any:
    """每次请求都让回执侧读到同一个点：边界夹具按实际读钟点计算。"""
    monitor.clock.move(NOW + STEP)
    return monitor.read()


@pytest.mark.parametrize(
    ("remaining", "expected"),
    [
        (dt.timedelta(days=3, seconds=1), []),
        (dt.timedelta(days=3), [EXPIRING_F4]),
        (dt.timedelta(seconds=1), [EXPIRING_F4]),
        (dt.timedelta(0), [alert("receipt.expired", "critical", F4)]),
        (-SECOND, [alert("receipt.expired", "critical", F4)]),
    ],
    ids=["72h+1s", "72h", "1s", "0", "-1s"],
)
def test_t01_only_f4_has_a_time_alert(monitor, remaining, expected) -> None:
    install_all()
    install(F4, expires_at=(READING + remaining).isoformat())
    monitor.publish()
    body = read_at_the_same_moment(monitor).json()
    # 发布读一次、既有告警读一次、回执告警读一次：每读严格递增，回执侧按最后一次读到的点判断。
    assert monitor.clock.reads == [NOW, NOW + STEP, READING]
    assert dt.datetime.fromisoformat(projection(monitor)[2]["expires_at"]) - monitor.clock.reads[-1] == remaining
    assert body["heartbeat"] == "ok"
    assert body["alerts"] == full(*expected)


def test_t01_equivalent_timezones_give_the_same_alerts(monitor) -> None:
    east8 = dt.timezone(dt.timedelta(hours=8))
    for remaining in (dt.timedelta(days=3, seconds=1), dt.timedelta(days=3), dt.timedelta(0)):
        install_all()
        install(F4, expires_at=(READING + remaining).isoformat())
        monitor.publish()
        utc = read_at_the_same_moment(monitor).json()["alerts"]
        rows = projection(monitor)
        moment = dt.datetime.fromisoformat(rows[2]["expires_at"])
        assert moment - READING == remaining  # 发布时换算成 UTC，差值不变
        for text in (moment.astimezone(east8).isoformat(), moment.isoformat().replace("+00:00", "Z")):
            rows[2]["expires_at"] = text
            monitor.store.values[KEY] = json.dumps(rows).encode()
            assert read_at_the_same_moment(monitor).json()["alerts"] == utc, text


def test_t01_each_clock_is_taken_once_and_the_receipt_clock_comes_after_the_get(monitor, monkeypatch) -> None:
    monitor.halt.write_text("synthetic", encoding="utf-8")
    install_all()
    # 回执在两次读钟之间到期；心跳时间戳（整数秒）在两次读钟之间从「未来」变成已确认。
    install(F4, expires_at=(NOW + dt.timedelta(milliseconds=1500)).isoformat())
    monkeypatch.setattr(ingest, "time", SimpleNamespace(time=lambda: (NOW + SECOND).timestamp()))
    monitor.publish()
    events: list[str] = []
    tick = [NOW]

    def clock() -> dt.datetime:
        events.append("clock")
        tick[0] += 2 * SECOND
        return tick[0] - 2 * SECOND

    monkeypatch.setattr(ingest_status, "now_utc", clock)
    real_get = monitor.store.get

    def traced(key: str) -> bytes | None:
        events.append(f"get:{key}")
        return real_get(key)

    monitor.store.rds.get.side_effect = traced
    body = monitor.read().json()
    assert events.count("clock") == 2
    assert events[0] == "clock"  # 既有时钟在原位置（最前面）取一次
    assert events.index("clock", 1) > events.index(f"get:{KEY}")  # 回执时钟在投影 GET 之后取一次
    # 既有告警用第一个时点：心跳时间戳仍在未来，停发范围未确认，不出 mairui.halted。
    # 回执告警用第二个时点：F4 已到期。
    assert body["alerts"] == full(alert("receipt.expired", "critical", F4))


# ---------------------------------------------------------------- T02


@pytest.mark.parametrize("budget", ["daily_http_budget_unresolved", None], ids=["latch-on", "latch-off"])
def test_t02_recovery_after_supply_and_renewal(monitor, monkeypatch, budget) -> None:
    monkeypatch.setattr(rm, "live_budget_issue", lambda: budget)
    install_all(skip=(F2, F7))
    install(F4, expires_at=(NOW + DAY).isoformat())  # F4 临期；F2 缺件；F7 无候选
    monitor.publish()
    assert monitor.read().json()["alerts"] == full(EXPIRING_F4, missing(F2, F7, suffix=BUDGET_SUFFIX if budget else ""))
    install(F2)  # 补件
    install(F4)  # 续签
    monitor.publish()  # 重发
    assert monitor.read().json()["alerts"] == full(missing(F7))
    # 预算函数仍返回各自原值；真实的预算闩没有被解除。
    assert rm.live_budget_issue() == budget
    assert daily_delivery.live_budget_issue() == "daily_http_budget_unresolved"
    assert len(daily_delivery.LISTS) > daily_delivery.DAILY_HTTP_LIMIT


# ---------------------------------------------------------------- T04


def test_t04_complete_alert_order_with_f7_per_candidate(monitor) -> None:
    monitor.halt.write_text("synthetic", encoding="utf-8")  # 停闩：正常主心跳的 all 范围
    expired, soon = "2026-12-10T00:00:00+00:00", "2026-12-13T00:00:00+00:00"
    install_all(skip=(F4, F7))
    install(F4, expires_at=soon)
    for licence, expires in zip(LICENCES, (expired, soon, expired), strict=True):
        write(path_of(F7, f"{benchmark_close.PREFIX}{licence}.json"), valid(F7, licence_id=licence, expires_at=expires))
    write(path_of(F7, f"{benchmark_close.PREFIX}00000000-0000-4000-8000-0000000000a4.json"), "{")
    monitor.publish()
    body = monitor.read().json()
    assert (body["heartbeat"], body["licences"]) == ("ok", [])
    assert body["alerts"] == [
        {"level": "critical", "key": "mairui.halted", "message": HALTED},
        alert("receipt.expired", "critical", F7),
        OTHER[0],
        OTHER[1],
        alert("receipt.expiring", "warning", F4, F7),
        unavailable(F7),
        OTHER[2],
    ]
    rows = [row for row in projection(monitor) if row["domain"] == F7]
    assert [(row["state"], row["expires_at"]) for row in rows] == [
        ("ok", expired), ("ok", soon), ("ok", expired), ("invalid", None)
    ]


# ---------------------------------------------------------------- T05


@pytest.mark.parametrize("age", [-1, 0, 599], ids=["age<0", "age=0", "age=TTL-1s"])
def test_t05_fresh_projection_keeps_per_domain_alerts(monitor, age: int) -> None:
    install(F4, expires_at=(NOW + DAY).isoformat())
    monitor.publish()
    # 读侧的时点是第二次读钟：先退一步，让实际读到的点正好是观测时刻加 age。
    monitor.clock.move(NOW + dt.timedelta(seconds=age) - STEP)
    assert monitor.read().json()["alerts"] == full(EXPIRING_F4, MISSING_OTHERS)
    assert monitor.clock.reads[-1] == NOW + dt.timedelta(seconds=age)


@pytest.mark.parametrize("stored", ["missing-key", "old-value"])
def test_t05_at_ttl_the_whole_projection_is_unavailable(monitor, stored: str) -> None:
    install(F4, expires_at=(NOW + DAY).isoformat())
    monitor.publish()
    ttl = monitor.settings().business.ingest.heartbeat.ttl_s
    assert ttl == 600
    monitor.clock.move(NOW + dt.timedelta(seconds=ttl) - STEP)  # 回执侧读到 age = TTL
    if stored == "old-value":
        monitor.store.ignore_ttl = True  # 模拟 Redis 仍返回旧值
    else:
        monitor.store.values.pop(KEY)
        assert monitor.store.get(KEY) is None
    assert monitor.read().json()["alerts"] == full(*WHOLE_UNAVAILABLE)
    assert monitor.clock.reads[-1] == NOW + dt.timedelta(seconds=ttl)  # 边界：age 正好等于 TTL


# ---------------------------------------------------------------- T06


def break_projection(monitor: SimpleNamespace, fault: str) -> None:
    store = monitor.store
    if fault == "missing-key":
        store.values.pop(KEY)
    elif fault == "empty-array":
        store.values[KEY] = b"[]"
    elif fault == "bad-json":
        store.values[KEY] = b"{"
    else:
        rows = projection(monitor)
        if fault == "missing-domain":
            rows = [row for row in rows if row["domain"] != F9]
        elif fault == "extra-field":
            rows[0] = {**rows[0], "extra": 1}
        elif fault == "f7-missing-mixed":
            rows.append({**rows[4], "not_before": None, "expires_at": None, "cap": None, "state": "missing"})
        elif fault == "observed-mismatch":
            rows[1] = {**rows[1], "observed_at": "2026-12-12T10:00:01+00:00"}
        store.values[KEY] = json.dumps(rows).encode()
        if fault == "get-error":
            store.fail_get.add(KEY)


@pytest.mark.parametrize("fault", UNUSABLE)
def test_t06_unusable_projection_is_one_whole_unavailable_and_never_reads_the_volume(
    monitor, monkeypatch, fault
) -> None:
    install_all()
    install(F4, expires_at=(NOW + DAY).isoformat())
    monitor.publish()
    assert monitor.receipt_alerts() == [EXPIRING_F4]  # 先确认投影本来可用
    break_projection(monitor, fault)
    guards = guard_volume(monkeypatch)
    response = monitor.read()  # 每次 200
    assert response.json()["alerts"] == full(*WHOLE_UNAVAILABLE)
    for guard in guards.values():
        guard.assert_not_called()


# ---------------------------------------------------------------- T07


def test_t07_route_from_the_maintenance_round_shows_alerts_but_nothing_from_the_receipts(
    monitor, monkeypatch, caplog
) -> None:
    install_all()
    install(F4, quota_reference=CONTENT_SENTINEL)  # 成功文件里的哨兵
    write(path_of(F7, f"{benchmark_close.PREFIX}{NAME_SENTINEL}.json"), valid(F7))  # 候选名哨兵
    real_read = rm.read_content
    failing = [False]

    def read_content(fd: int) -> bytes:
        if failing[0] and NAME_SENTINEL in os.readlink(f"/proc/self/fd/{fd}"):
            raise RuntimeError(EXCEPTION_SENTINEL)  # 异常哨兵：出乎意料的错误
        return real_read(fd)

    monkeypatch.setattr(rm, "read_content", read_content)
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    monitor.publish()
    rows = projection(monitor)
    assert [row["domain"] for row in rows] == [F1, F2, F4, F5, F7, F7, F9]
    assert all(tuple(row) == rm.ROW_FIELDS for row in rows)  # Redis 行恰七字段
    wire = monitor.store.get(KEY).decode()
    # 管理员 200 与精确告警
    response = monitor.read()
    assert response.json()["alerts"] == full(unavailable(F7))
    # 普通用户、匿名：404
    session = monitor.offline.session
    monitor.offline.user.role = "user"
    assert monitor.client.get("/api/v1/admin/ingest/status").status_code == 404
    monitor.offline.user.role = "admin"
    monitor.offline.session = None
    assert monitor.client.get("/api/v1/admin/ingest/status").status_code == 404
    monitor.offline.session = session
    # 下一轮读回执时抛出带哨兵的异常：发布失败只记固定事件，旧投影保留，原流程继续。
    failing[0] = True
    runtime.tick_ingest_core.reset_mock()
    monitor.publish()
    runtime.tick_ingest_core.assert_called_once()
    assert projection(monitor) == rows
    assert monitor.read().json()["alerts"] == response.json()["alerts"]
    # 投影、告警、新增日志、完整响应：没有禁用字段名，也没有哨兵
    alerts_text = json.dumps(response.json()["alerts"], ensure_ascii=False)
    new_logs = [r for r in caplog.records if r.name.startswith("app.ingest.receipt_metadata")]
    assert [record.getMessage() for record in new_logs] == [rm.PUBLISH_FAILED]
    for item in (*FORBIDDEN_NAMES, *SENTINELS):
        assert item not in wire, item
        assert item not in alerts_text, item
        assert item not in caplog.text, item
    assert response.json()["licences"] == []  # 空许可夹具
    for item in (*FORBIDDEN_NAMES, *SENTINELS):
        assert item not in response.text, item
    # API 读、查、枚举回执路径零调用
    guards = guard_volume(monkeypatch)
    assert monitor.read().status_code == 200
    for guard in guards.values():
        guard.assert_not_called()


# ---------------------------------------------------------------- T09


def test_t09_switching_both_sides_off_restores_the_baseline_and_the_old_key_expires(monitor, monkeypatch) -> None:
    # 两端默认关：只有原告警。
    default = monitor.default()
    assert default.ingest_receipt_alerts_enabled is False
    monitor.api(default)
    ingest.write_heartbeat(default)
    baseline = monitor.read().json()
    assert baseline["alerts"] == OTHER
    # 两端开启：维护轮写入临期投影，API 报警。
    monitor.api(monitor.settings())
    install(F4, expires_at=(NOW + DAY).isoformat())
    monitor.publish()
    assert monitor.receipt_alerts() == [EXPIRING_F4, MISSING_OTHERS]
    # 切回两端默认关，保留旧键，重置调用计数。
    monitor.api(default)
    monitor.store.reset()
    observe = Mock(side_effect=AssertionError("receipts must not be read"))
    monkeypatch.setattr(rm, "observe", observe)
    ingest.write_heartbeat(default)
    assert [key for key, _ in monitor.store.sets] == [HEARTBEAT]  # 心跳继续刷新
    assert monitor.store.get(KEY) is not None  # 旧键保留
    assert monitor.read().json() == baseline  # 响应与基线完整相等
    monitor.store.rds.delete.assert_not_called()
    assert [call.args[0] for call in monitor.store.rds.get.call_args_list] == [HEARTBEAT]  # 投影零 GET
    observe.assert_not_called()
    # 推进到 TTL 之后一秒：旧键自然不可取（投影是第二次发布写的，观测时刻比 NOW 晚一个步长）。
    ttl = default.business.ingest.heartbeat.ttl_s
    monitor.clock.jump(NOW + dt.timedelta(seconds=ttl + 1))
    assert monitor.store.get(KEY) is None
    monitor.api(monitor.settings())
    assert monitor.receipt_alerts() == WHOLE_UNAVAILABLE


def test_t09_writer_off_while_the_reader_stays_on_reports_unavailable_after_ttl(monitor) -> None:
    install_all()
    install(F4, expires_at=(NOW + DAY).isoformat())
    monitor.publish()  # 两端开启
    assert monitor.receipt_alerts() == [EXPIRING_F4]
    # 只停写侧：api 仍开。TTL 之内旧投影照常，到点后报整体不可用。
    off = monitor.settings(ingest_receipt_alerts_enabled=False)
    ingest.write_heartbeat(off)
    assert [key for key, _ in monitor.store.sets].count(KEY) == 1
    assert monitor.receipt_alerts() == [EXPIRING_F4]
    # 让替身在 TTL 之后仍交出旧值：读侧必须自己按年龄拒用。
    monitor.store.ignore_ttl = True
    ttl = off.business.ingest.heartbeat.ttl_s
    monitor.clock.move(NOW + dt.timedelta(seconds=ttl) - STEP)  # 回执侧读到 age = TTL
    assert monitor.receipt_alerts() == WHOLE_UNAVAILABLE
    assert monitor.clock.reads[-1] == NOW + dt.timedelta(seconds=ttl)


# ---------------------------------------------------------------- §8.1 补验收 ①


@pytest.mark.parametrize("state", ["stale", "paused"])
def test_receipt_alerts_stay_when_the_heartbeat_is_stale_or_paused(monitor, state: str) -> None:
    install(F4, expires_at=(NOW + DAY).isoformat())
    monitor.publish()
    if state == "paused":
        monitor.store.rds.exists.return_value = 1
    else:
        monitor.store.values[HEARTBEAT] = b'{"ts": 1, "leader": true}'
    body = monitor.read().json()
    assert body["heartbeat"] == state
    assert body["alerts"] == full(EXPIRING_F4, MISSING_OTHERS)
