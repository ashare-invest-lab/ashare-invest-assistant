"""G12-ALERT-1209：回执元数据投影——受限读取、各域行与状态、维护轮发布。

覆盖契约 §4 的 T03、T03b、T04 的投影部分、T05 的发布部分、T08、T10。只用虚构回执和 pytest
临时目录，不碰 ``/run/aia``。回执卷须为 root 属主，用例用 :func:`forge_root` 让临时目录下的 inode
在 ``os.stat`` / ``os.fstat`` 里显示为 root，权限保持真实值。管理端路由见
``tests/backend/api_app/test_ingest_receipt_alerts.py``。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import stat
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import redis

from app.db import engine as db_engine
from app.ingest import (
    benchmark_close,
    bj_market_close,
    daily_bars,
    daily_bars_consumer,
    daily_history_continuation,
    daily_lists,
    daily_market_close,
    egress,
    personal_minute_close,
    rate_grant,
    runtime,
    sector_close,
    vault,
    verify_licence,
)
from app.ingest import receipt_metadata as rm
from app.ingest.personal_minute_close import ENDPOINT, LISTED_REQUESTER, REQUESTER
from app.master import daily_delivery
from app.marketdata import daily_bars as market_daily_bars
from app.workers import ingest, worker

pytestmark = pytest.mark.unit

NOW = dt.datetime(2026, 12, 12, 10, tzinfo=dt.UTC)
#: 虚构标识，沿用契约文档的示例格式。
USER = "00000000-0000-4000-8000-000000000001"
LICENCE_A = "00000000-0000-4000-8000-0000000000a1"
LICENCE_B = "00000000-0000-4000-8000-0000000000a2"
LICENCE_C = "00000000-0000-4000-8000-0000000000a3"
LICENCE_D = "00000000-0000-4000-8000-0000000000a4"
RECEIPT_ID = "00000000-0000-4000-8000-0000000000b1"
BEGAN = "2026-11-01T00:00:00+00:00"
FAR = "2027-06-01T00:00:00+00:00"
KEY = rm.PROJECTION_KEY
HEARTBEAT = "ingest:heartbeat"
BUDGET_SUFFIX = "。证券主数据名单采集仍受预算闩限制"
SENTINEL = "synthetic-exception-sentinel"

D = rm.DOMAIN_BY_NAME
F1, F2, F4, F5, F7, F9 = (item.domain for item in rm.DOMAINS)
OTHERS = (F1, F2, F5, F7, F9)
LABELS = {item.domain: item.label for item in rm.DOMAINS}


# ---------------------------------------------------------------- 回执与替身


class Forge:
    """让 ``root`` 下各 inode 显示为 root 属主；``exempt`` 里的路径保留真实属主。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
        self.root = root
        self.exempt: set[Path] = set()
        real_stat, real_fstat = os.stat, os.fstat
        busy = False

        def owned() -> set[tuple[int, int]]:
            nonlocal busy
            if busy:
                return set()
            busy = True
            try:
                found: set[tuple[int, int]] = set()
                pending = [root]
                while pending:
                    base = pending.pop()
                    if base in self.exempt:
                        continue
                    try:
                        info = os.lstat(base)
                    except OSError:
                        continue
                    found.add((info.st_dev, info.st_ino))
                    if stat.S_ISDIR(info.st_mode):
                        with os.scandir(base) as entries:
                            pending += [Path(entry.path) for entry in entries]
                return found
            finally:
                busy = False

        def forged(info: os.stat_result) -> os.stat_result:
            if (info.st_dev, info.st_ino) in owned():
                values = list(info)
                values[4] = 0
                return os.stat_result(tuple(values))
            return info

        monkeypatch.setattr(os, "stat", lambda *a, **k: forged(real_stat(*a, **k)))
        monkeypatch.setattr(os, "fstat", lambda fd: forged(real_fstat(fd)))


def forge_root(monkeypatch: pytest.MonkeyPatch, root: Path) -> Forge:
    return Forge(monkeypatch, root)


def authorization(kind: str, **changes: Any) -> dict[str, Any]:
    receipt = {
        "kind": kind,
        "user_id": USER,
        "licence_id": LICENCE_A,
        "receipt_id": RECEIPT_ID,
        "not_before": BEGAN,
        "expires_at": FAR,
    }
    return {**receipt, **changes}


def grant(kind: str, endpoint: str, *, licence: str = LICENCE_A, cap: int = 500, **changes: Any) -> dict[str, Any]:
    receipt = {
        "kind": kind,
        "endpoint": endpoint,
        "user_id": USER,
        "licence_id": licence,
        "not_before": BEGAN,
        "expires_at": FAR,
        "quota_basis": "rate_only",
        "quota_reference": "synthetic-quota-reference",
        "max_calls_per_licence_day": cap,
    }
    return {**receipt, **changes}


def valid(domain: str, **changes: Any) -> dict[str, Any]:
    """该域一份合格的虚构回执：额度取域表允许的值，F4、F5 取 500。"""
    item = D[domain]
    if item.endpoint is None:
        return authorization(item.kind, **changes)
    cap = next((n for n in (item.exact_cap, item.max_cap) if n is not None), 500)
    return {**grant(item.kind, item.endpoint, cap=cap), **changes}


def f7_name(licence: str = LICENCE_A) -> str:
    return f"{benchmark_close.PREFIX}{licence}.json"


def path_of(domain: str, name: str | None = None) -> Path:
    return rm.ROOT / (D[domain].name if name is None else name)


def write(path: Path, content: dict[str, Any] | str, *, mode: int = 0o444) -> Path:
    path.unlink(missing_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def install(domain: str, *, name: str | None = None, **changes: Any) -> Path:
    """放一份该域的回执；F7 的文件名默认与回执里的许可绑定。"""
    receipt = valid(domain, **changes)
    if D[domain].enumerated and name is None:
        name = f7_name(receipt["licence_id"])
    return write(path_of(domain, name), receipt)


def install_all(*, skip: tuple[str, ...] = ()) -> None:
    """六个域各放一份合格回执（F7 一份）；``skip`` 里的域留空。"""
    for item in rm.DOMAINS:
        if item.domain not in skip:
            install(item.domain)


STEP = dt.timedelta(microseconds=1)


class Clock:
    """注入的测试钟：每读先推进一个步长再返回，严格递增（契约 §4）。

    ``now`` 是下一次读之前的位置，不推进时钟；``move`` 让紧接着的一次读正好返回给定时刻；
    ``jump`` 直接把钟拨到给定时刻。
    """

    def __init__(self, start: dt.datetime, step: dt.timedelta = STEP) -> None:
        self.step = step
        self.current = start - step
        self.reads: list[dt.datetime] = []

    def __call__(self) -> dt.datetime:
        self.current += self.step
        self.reads.append(self.current)
        return self.current

    @property
    def now(self) -> dt.datetime:
        return self.current

    def move(self, moment: dt.datetime) -> None:
        self.current = moment - self.step

    def jump(self, moment: dt.datetime) -> None:
        self.current = moment


class Store:
    """Redis 替身：``set`` 存值并记下 ``ex``，``get`` 按注入的时钟判 TTL；故障按键注入。"""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.values: dict[str, bytes] = {}
        self.expires: dict[str, dt.datetime] = {}
        self.sets: list[tuple[str, int | None]] = []
        self.attempts: list[str] = []
        self.fail_set: set[str] = set()
        self.uncertain_set: set[str] = set()
        self.fail_get: set[str] = set()
        self.ignore_ttl = False
        self.rds = Mock()
        self.rds.set.side_effect = self.set
        self.rds.get.side_effect = self.get
        self.rds.exists.return_value = 0

    def set(self, key: str, value: str | bytes, ex: int | None = None) -> None:
        self.attempts.append(key)
        if key in self.fail_set:
            raise redis.RedisError(SENTINEL)
        self.sets.append((key, ex))
        # 真实客户端 GET 回字节；这里同样以字节保存。
        self.values[key] = value.encode() if isinstance(value, str) else value
        self.expires[key] = (
            self.clock.now + dt.timedelta(seconds=ex) if ex else dt.datetime.max.replace(tzinfo=dt.UTC)
        )
        if key in self.uncertain_set:
            # SET 可能已生效但应答丢失。
            raise redis.RedisError(SENTINEL)

    def get(self, key: str) -> bytes | None:
        if key in self.fail_get:
            raise redis.RedisError(SENTINEL)
        if not self.ignore_ttl and self.expires.get(key, dt.datetime.max.replace(tzinfo=dt.UTC)) <= self.clock.now:
            return None
        return self.values.get(key)

    def published(self) -> list[dict[str, Any]]:
        calls = [call for call in self.sets if call[0] == KEY]
        assert len(calls) == 1, calls
        return json.loads(self.values[KEY])

    def projection_sets(self) -> list[tuple[str, int | None]]:
        return [call for call in self.sets if call[0] == KEY]

    def reset(self) -> None:
        """清掉调用记录与计数，保留已存的值和故障注入；``exists`` 仍回答「未暂停」。"""
        self.rds.reset_mock()
        self.rds.set.side_effect = self.set
        self.rds.get.side_effect = self.get
        self.rds.exists.return_value = 0
        self.sets.clear()
        self.attempts.clear()


def settings(*, enabled: bool = True, ttl_s: int = 600, **extra: Any) -> SimpleNamespace:
    base = SimpleNamespace(
        redis_url="redis://127.0.0.1:1/0",
        health_check_timeout_s=1.0,
        ingest_heartbeat_key=HEARTBEAT,
        ingest_paused_key="ingest:paused",
        database_url=None,
        ingest_receipt_alerts_enabled=enabled,
        business=SimpleNamespace(
            ingest=SimpleNamespace(heartbeat=SimpleNamespace(ttl_s=ttl_s, interval_s=15)),
            realtime=SimpleNamespace(intervals=SimpleNamespace(quote_interval_s=3)),
        ),
    )
    for key, value in extra.items():
        setattr(base, key, value)
    return base


@pytest.fixture
def receipts(tmp_path, monkeypatch) -> SimpleNamespace:
    """受信回执目录（显示为 root 属主、0755）；注入的测试钟从 NOW 起、每读推进 1 微秒；预算闩按「无」处理。"""
    root = tmp_path / "receipts"
    root.mkdir()
    root.chmod(0o755)
    clock = Clock(NOW)
    monkeypatch.setattr(rm, "ROOT", root)
    monkeypatch.setattr(rm, "now_utc", clock)
    monkeypatch.setattr(rm, "live_budget_issue", lambda: None)
    return SimpleNamespace(root=root, clock=clock, forge=forge_root(monkeypatch, root))


@pytest.fixture
def store(receipts: SimpleNamespace) -> Store:
    return Store(receipts.clock)


def alerts(store: Store, **flags: Any) -> list[dict[str, str]]:
    """读侧告警；回执时钟就是注入的那只测试钟，每读推进 1 微秒。"""
    return rm.receipt_alerts(store.rds, settings(**flags), clock=store.clock)


def rows_of(projection: list[dict[str, Any]], domain: str) -> list[dict[str, Any]]:
    return [row for row in projection if row["domain"] == domain]


def expect(row: dict[str, Any], state: str, **fields: Any) -> None:
    assert row["state"] == state
    if state != "ok":
        assert (row["not_before"], row["expires_at"], row["cap"]) == (None, None, None)
    for key, value in fields.items():
        assert row[key] == value


def alert(key: str, level: str, *domains: str, suffix: str = "") -> dict[str, str]:
    template = {
        "receipt.expiring": "{d}回执即将到期",
        "receipt.expired": "{d}回执已到期",
        "receipt.missing": "{d}缺少所需回执",
        "receipt.metadata_unavailable": "{d}回执元数据不可用",
    }[key]
    joined = "、".join(LABELS[name] for name in domains)
    return {"level": level, "key": key, "message": template.format(d=joined) + suffix}


def missing(*domains: str, suffix: str = "") -> dict[str, str]:
    return alert("receipt.missing", "warning", *domains, suffix=suffix)


def unavailable(*domains: str) -> dict[str, str]:
    return alert("receipt.metadata_unavailable", "warning", *domains)


UNAVAILABLE_PROJECTION = [dict(rm.PROJECTION_UNAVAILABLE)]


def observe_row(receipts: SimpleNamespace, domain: str, index: int = 0) -> dict[str, Any]:
    rows = [row for row in rm.observe() if row["domain"] == domain]
    assert len(rows) > index
    return rows[index]


# ---------------------------------------------------------------- 固定域表


def test_domain_table_takes_its_facts_from_the_collectors() -> None:
    assert [item.domain for item in rm.DOMAINS] == [F1, F2, F4, F5, F7, F9]
    assert [LABELS[name] for name in (F1, F2, F4, F5, F7, F9)] == [
        "日线", "证券主数据名单", "个人收盘分时", "名单当日分时", "六指数", "板块资金"
    ]
    root = benchmark_close.ROOT
    assert daily_bars.AUTHORIZATION.parent == root
    assert daily_delivery.AUTHORIZATION.parent == root
    assert personal_minute_close.RECEIPT.parent == root
    assert personal_minute_close.LISTED_RECEIPT.parent == root
    assert sector_close.RECEIPT.parent == root
    assert (D[F1].kind, D[F1].name) == (daily_bars.KIND, daily_bars.AUTHORIZATION.name)
    assert (D[F2].kind, D[F2].name) == (daily_delivery.KIND, daily_delivery.AUTHORIZATION.name)
    assert (D[F4].kind, D[F4].name, D[F4].endpoint) == (
        REQUESTER, personal_minute_close.RECEIPT.name, ENDPOINT
    )
    assert (D[F5].kind, D[F5].name, D[F5].endpoint) == (
        LISTED_REQUESTER, personal_minute_close.LISTED_RECEIPT.name, ENDPOINT
    )
    assert (D[F7].kind, D[F7].endpoint, D[F7].exact_cap, D[F7].enumerated) == (
        benchmark_close.KIND, benchmark_close.SCOPE, benchmark_close.DAILY_CAP, True
    )
    assert (D[F9].kind, D[F9].name, D[F9].endpoint, D[F9].max_cap) == (
        sector_close.REQUESTER, sector_close.RECEIPT.name, sector_close.SCOPE, len(sector_close.ENDPOINTS)
    )
    rate_fields = {
        "kind", "endpoint", "user_id", "licence_id", "not_before", "expires_at",
        "quota_basis", "quota_reference", "max_calls_per_licence_day",
    }
    assert D[F4].fields == D[F5].fields == D[F7].fields == D[F9].fields == rate_fields
    authorization_fields = {"kind", "user_id", "licence_id", "receipt_id", "not_before", "expires_at"}
    assert D[F1].fields == D[F2].fields == authorization_fields


# ---------------------------------------------------------------- 投影与发布（T05 发布部分）


def test_t05_publish_is_one_complete_set_with_ttl_and_one_observed_at(store: Store) -> None:
    install_all()
    install(F4, expires_at="2027-06-01T08:00:00+08:00")
    rm.publish(store.rds, settings(ttl_s=600))
    assert store.sets == [(KEY, 600)]
    rows = store.published()
    assert [row["domain"] for row in rows] == [F1, F2, F4, F5, F7, F9]
    for row in rows:
        assert tuple(row) == rm.ROW_FIELDS
        assert row["observed_at"] == "2026-12-12T10:00:00+00:00"
        assert row["kind"] == D[row["domain"]].kind
        expect(row, "ok", not_before="2026-11-01T00:00:00+00:00")
    assert [row["cap"] for row in rows] == [None, None, 500, 500, 7, len(sector_close.ENDPOINTS)]
    # 时间以 UTC ISO 8601 输出：+08:00 的回执换算成 UTC。
    assert rows[2]["expires_at"] == "2027-06-01T00:00:00+00:00"
    # 全批只有一个观测时刻，且只取了一次时钟。
    assert {row["observed_at"] for row in rows} == {"2026-12-12T10:00:00+00:00"}


def test_t05_clock_is_taken_once_after_the_rows_are_collected(receipts: SimpleNamespace, store: Store, monkeypatch) -> None:
    install_all()
    events: list[str] = []
    real_open, real_observe = rm.open_entry, rm.observe

    def open_entry(directory: int, name: str) -> int:
        events.append(f"open:{name}")
        return real_open(directory, name)

    def observe() -> list[dict[str, Any]]:
        rows = real_observe()
        events.append("rows")
        return rows

    def now_utc() -> dt.datetime:
        events.append("clock")
        return NOW

    monkeypatch.setattr(rm, "open_entry", open_entry)
    monkeypatch.setattr(rm, "observe", observe)
    monkeypatch.setattr(rm, "now_utc", now_utc)
    rm.publish(store.rds, settings())
    assert events[-2:] == ["rows", "clock"]
    assert events.count("clock") == 1 and events.index("rows") == len(events) - 2


def test_missing_receipts_are_missing_rows_with_nulls(store: Store) -> None:
    rm.publish(store.rds, settings())
    rows = store.published()
    assert [row["domain"] for row in rows] == [F1, F2, F4, F5, F7, F9]
    for row in rows:
        expect(row, "missing")
    assert alerts(store) == [missing(F1, F2, F4, F5, F7, F9)]


def test_ok_rows_do_not_depend_on_the_receipt_being_in_force(store: Store) -> None:
    install_all()
    install(F4, not_before="2027-01-01T00:00:00+00:00")  # 尚未生效
    install(F5, expires_at="2026-12-01T00:00:00+00:00")  # 已到期
    rm.publish(store.rds, settings())
    rows = store.published()
    expect(rows_of(rows, F4)[0], "ok")
    expect(rows_of(rows, F5)[0], "ok")
    # ok 允许尚未生效或已到期：到期边界参照读方，now >= expires_at 即到期。
    assert alerts(store) == [alert("receipt.expired", "critical", F5)]


# ---------------------------------------------------------------- T03、T03b：逐域 invalid


def _change(**fields: Any) -> Callable[[SimpleNamespace], None]:
    return lambda ctx: write(path_of(F4), valid(F4, **fields))


def _drop(field: str) -> Callable[[SimpleNamespace], None]:
    def arrange(ctx: SimpleNamespace) -> None:
        receipt = valid(F4)
        del receipt[field]
        write(path_of(F4), receipt)

    return arrange


def _add(**fields: Any) -> Callable[[SimpleNamespace], None]:
    return lambda ctx: write(path_of(F4), {**valid(F4), **fields})


def _link_to(ctx: SimpleNamespace, target: Path) -> None:
    """固定文件名换成符号链接，指向另一份内容合格的回执。"""
    path_of(F4).unlink()
    path_of(F4).symlink_to(target)


def _link_inside(ctx: SimpleNamespace) -> None:
    # 链接目标在受信目录里、也是 root 属主的 0444 合格回执：只有拒绝跟随链接才拦得住。
    _link_to(ctx, write(ctx.root / "personal-minute-close.copy", valid(F4)))


def _link_outside(ctx: SimpleNamespace) -> None:
    _link_to(ctx, write(ctx.root.parent / "elsewhere.json", valid(F4)))


FAULTS: list[tuple[str, Callable[[SimpleNamespace], None], int]] = [
    ("symlink-inside", _link_inside, 0),
    ("symlink-outside", _link_outside, 0),
    ("owner", lambda ctx: ctx.forge.exempt.add(path_of(F4)), 0),
    ("mode", lambda ctx: path_of(F4).chmod(0o644), 0),
    ("oversize", lambda ctx: write(path_of(F4), json.dumps(valid(F4)).ljust(rm.MAX_BYTES + 1)), 0),
    ("bad-json", lambda ctx: write(path_of(F4), "{"), 1),
    ("duplicate-key", lambda ctx: write(
        path_of(F4), '{"kind": "personal.close.minute", ' + json.dumps(valid(F4))[1:]
    ), 1),
    ("missing-field", _drop("endpoint"), 1),
    ("extra-field", _add(receipt_id=RECEIPT_ID), 1),
    ("wrong-kind", _change(kind=D[F5].kind), 1),
    ("wrong-endpoint", _change(endpoint="mairui.other.1m"), 1),
    ("wrong-quota-basis", _change(quota_basis="shared"), 1),
    ("quota-zero", _change(max_calls_per_licence_day=0), 1),
    ("quota-bool", _change(max_calls_per_licence_day=True), 1),
    ("quota-float", _change(max_calls_per_licence_day=1.5), 1),
    ("quota-text", _change(max_calls_per_licence_day="500"), 1),
    ("quota-negative", _change(max_calls_per_licence_day=-5), 1),
    ("naive-time", _change(not_before="2026-11-01T00:00:00", expires_at="2027-06-01T00:00:00"), 1),
    ("inverted-time", _change(not_before=FAR, expires_at=BEGAN), 1),
    ("equal-time", _change(not_before=FAR), 1),
    ("uuid-unparsable", _change(user_id="not-a-uuid"), 1),
    ("licence-unparsable", _change(licence_id="not-a-uuid"), 1),
    ("quota-reference-blank", _change(quota_reference="   "), 1),
    ("time-not-a-string", _change(expires_at=20270601), 1),
]


@pytest.mark.parametrize(("fault", "arrange", "reads"), FAULTS, ids=[case[0] for case in FAULTS])
def test_t03_unqualified_receipt_is_one_invalid_row(
    receipts: SimpleNamespace, store: Store, monkeypatch, fault, arrange, reads
) -> None:
    install(F4)
    arrange(receipts)
    content = Mock(wraps=rm.read_content)
    monkeypatch.setattr(rm, "read_content", content)
    rm.publish(store.rds, settings())
    rows = store.published()
    assert [(row["domain"], row["state"]) for row in rows] == [
        (F1, "missing"), (F2, "missing"), (F4, "invalid"), (F5, "missing"), (F7, "missing"), (F9, "missing"),
    ]
    expect(rows_of(rows, F4)[0], "invalid", kind=D[F4].kind)
    # 文件不安全（链接、属主、权限、超限）时不读内容。
    assert content.call_count == reads
    assert alerts(store) == [missing(*OTHERS), unavailable(F4)]


def test_t03_quota_rules_of_each_domain(store: Store) -> None:
    # F7 额度恰为 7；F9 额度不超过端点数；F4、F5 只须为正整数。
    write(path_of(F7, f7_name()), valid(F7, max_calls_per_licence_day=6))
    install(F9, max_calls_per_licence_day=len(sector_close.ENDPOINTS) + 1)
    rm.publish(store.rds, settings())
    rows = store.published()
    expect(rows_of(rows, F7)[0], "invalid")
    expect(rows_of(rows, F9)[0], "invalid")
    assert alerts(store) == [
        missing(F1, F2, F4, F5), unavailable(F7, F9),
    ]
    write(path_of(F7, f7_name()), valid(F7))
    install(F9, max_calls_per_licence_day=len(sector_close.ENDPOINTS))
    store.sets.clear()
    rm.publish(store.rds, settings())
    rows = store.published()
    expect(rows_of(rows, F7)[0], "ok", cap=7)
    expect(rows_of(rows, F9)[0], "ok", cap=len(sector_close.ENDPOINTS))


def test_t03_enumeration_failure_gives_f7_one_invalid_row(
    receipts: SimpleNamespace, store: Store, monkeypatch
) -> None:
    install_all()
    monkeypatch.setattr(rm, "list_candidates", Mock(side_effect=OSError(SENTINEL)))
    rm.publish(store.rds, settings())
    rows = store.published()
    assert len(rows) == 6
    expect(rows_of(rows, F7)[0], "invalid")
    assert alerts(store) == [unavailable(F7)]


def test_t03_candidate_vanished_before_open_is_invalid(
    receipts: SimpleNamespace, store: Store, monkeypatch
) -> None:
    install_all()
    real_open = rm.open_entry

    def vanish(directory: int, name: str) -> int:
        if name == f7_name():
            (rm.ROOT / name).unlink()
        return real_open(directory, name)

    monkeypatch.setattr(rm, "open_entry", vanish)
    rm.publish(store.rds, settings())
    expect(rows_of(store.published(), F7)[0], "invalid")
    assert alerts(store) == [unavailable(F7)]


def test_t03_dangling_link_is_invalid_not_missing(receipts: SimpleNamespace, store: Store) -> None:
    path_of(F4).symlink_to(receipts.root / "absent.json")
    rm.publish(store.rds, settings())
    expect(rows_of(store.published(), F4)[0], "invalid")
    assert alerts(store) == [missing(F1, F2, F5, F7, F9), unavailable(F4)]


def test_t03b_f7_name_binding_mismatch_is_invalid(receipts: SimpleNamespace, store: Store) -> None:
    # 公开字段都合格、到期尚远，只有文件名与内部许可绑定失配。
    write(path_of(F7, f7_name(LICENCE_B)), valid(F7, licence_id=LICENCE_A))
    rm.publish(store.rds, settings())
    rows = store.published()
    assert len(rows) == 6
    expect(rows_of(rows, F7)[0], "invalid")
    # 绑定值不进入投影。
    wire = store.values[KEY].decode()
    assert LICENCE_A not in wire and LICENCE_B not in wire and ".json" not in wire
    assert alerts(store) == [missing(F1, F2, F4, F5, F9), unavailable(F7)]


DIRECTORY_FAULTS = ["unreadable", "group-writable", "other-writable", "foreign-owner", "ancestor-link"]


@pytest.mark.parametrize("fault", DIRECTORY_FAULTS)
def test_t03_unsafe_directory_marks_every_domain_invalid(
    receipts: SimpleNamespace, store: Store, monkeypatch, fault
) -> None:
    install_all()
    root = receipts.root
    content = Mock(wraps=rm.read_content)
    monkeypatch.setattr(rm, "read_content", content)
    if fault == "unreadable":
        root.chmod(0o000)
    elif fault == "group-writable":
        root.chmod(0o775)
    elif fault == "other-writable":
        root.chmod(0o757)
    elif fault == "foreign-owner":
        receipts.forge.exempt.add(root)
    else:
        alias = root.with_name("alias")
        alias.symlink_to(root, target_is_directory=True)
        monkeypatch.setattr(rm, "ROOT", alias)
    try:
        rm.publish(store.rds, settings())
    finally:
        if fault == "unreadable":
            root.chmod(0o755)
    rows = store.published()
    assert [(row["domain"], row["state"]) for row in rows] == [(item.domain, "invalid") for item in rm.DOMAINS]
    for row in rows:
        expect(row, "invalid")
    content.assert_not_called()
    assert alerts(store) == [unavailable(F1, F2, F4, F5, F7, F9)]


# ---------------------------------------------------------------- T04 投影部分


def test_t04_projection_lists_each_f7_candidate_and_ignores_other_files(
    receipts: SimpleNamespace, store: Store, monkeypatch
) -> None:
    expired, soon = "2026-12-10T00:00:00+00:00", "2026-12-13T00:00:00+00:00"
    names = [f7_name(LICENCE_A), f7_name(LICENCE_B), f7_name(LICENCE_C), f7_name(LICENCE_D)]
    write(path_of(F7, names[0]), valid(F7, licence_id=LICENCE_A, expires_at=expired))
    write(path_of(F7, names[1]), valid(F7, licence_id=LICENCE_B, expires_at=soon))
    write(path_of(F7, names[2]), valid(F7, licence_id=LICENCE_C, expires_at=expired))
    write(path_of(F7, names[3]), "{")
    install(F4, expires_at=soon)
    install(F5)
    # F6 名单分钟历史与未登记的 F3、F10、F11：零读零报；F8 旧单指数、F12 备份、F13 批次清单永久忽略。
    # 除 F6 外的文件名是虚构的：未登记的文件无论叫什么都不读。
    ignored = {
        personal_minute_close.LISTED_HISTORY_RECEIPT.name: "SENTINEL-UNREGISTERED-F6",
        "financial-statement.json": "SENTINEL-UNREGISTERED-F3",
        "stock-fund-flow.json": "SENTINEL-UNREGISTERED-F10",
        "daily-history-continuation.json": "SENTINEL-UNREGISTERED-F11",
        "index-benchmark-close.json": "SENTINEL-LEGACY-F8",
        "mairui-daily.json.bak": "SENTINEL-LEGACY-F12",
        "batch-manifest.json": "SENTINEL-LEGACY-F13",
    }
    for name, sentinel in ignored.items():
        write(receipts.root / name, sentinel)
    opened: list[str] = []
    real_open = rm.open_entry

    def open_entry(directory: int, name: str) -> int:
        opened.append(name)
        return real_open(directory, name)

    monkeypatch.setattr(rm, "open_entry", open_entry)
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda path: sorted(real_listdir(path), reverse=True))
    rm.publish(store.rds, settings())
    rows = store.published()
    assert [row["domain"] for row in rows] == [F1, F2, F4, F5, F7, F7, F7, F7, F9]
    assert [(row["state"], row["expires_at"]) for row in rows_of(rows, F7)] == [
        ("ok", expired), ("ok", soon), ("ok", expired), ("invalid", None),
    ]
    expect(rows_of(rows, F5)[0], "ok")
    # 枚举顺序被打乱后行仍按文件名排序；白名单之外的文件从未被打开，哨兵不进入投影。
    assert sorted(opened) == sorted([D[F4].name, D[F5].name, *names])
    wire = store.values[KEY].decode()
    assert "SENTINEL" not in wire and ".json" not in wire
    assert alerts(store) == [
        alert("receipt.expiring", "warning", F4, F7),
        alert("receipt.expired", "critical", F7),
        missing(F1, F2, F9),
        unavailable(F7),
    ]


# ---------------------------------------------------------------- 与现有读方一致


READER_CASES: list[dict[str, Any]] = [
    {},
    {"endpoint": "mairui.other.1m"},
    {"quota_basis": "shared"},
    {"quota_reference": ""},
    {"quota_reference": "   "},
    {"max_calls_per_licence_day": 0},
    {"max_calls_per_licence_day": True},
    {"max_calls_per_licence_day": "500"},
    {"not_before": "2026-11-01T00:00:00"},
    {"expires_at": BEGAN},
    {"user_id": "not-a-uuid"},
    {"licence_id": "not-a-uuid"},
]


@pytest.mark.parametrize("change", READER_CASES, ids=range(len(READER_CASES)))
def test_rate_receipt_verdict_agrees_with_read_rate_grant(receipts: SimpleNamespace, change) -> None:
    receipt = valid(F4, **change)
    path = write(path_of(F4), receipt)
    accepted = rate_grant.read_rate_grant(NOW, receipt=path, requester=REQUESTER, endpoint=ENDPOINT) is not None
    assert (observe_row(receipts, F4)["state"] == "ok") is accepted
    del receipt["endpoint"]
    write(path, receipt)
    assert rate_grant.read_rate_grant(NOW, receipt=path, requester=REQUESTER, endpoint=ENDPOINT) is None
    assert observe_row(receipts, F4)["state"] == "invalid"
    write(path, {**valid(F4), "receipt_id": RECEIPT_ID})
    assert rate_grant.read_rate_grant(NOW, receipt=path, requester=REQUESTER, endpoint=ENDPOINT) is None
    assert observe_row(receipts, F4)["state"] == "invalid"


def test_authorization_verdict_agrees_with_its_readers(receipts: SimpleNamespace) -> None:
    for change in ({}, {"not_before": "2026-11-01T00:00:00"}, {"expires_at": BEGAN}, {"user_id": "not-a-uuid"}, {"licence_id": "x"}):
        receipt = valid(F1, **change)
        path = write(path_of(F1), receipt)
        theirs = daily_bars._parse_daily_bars_grant(
            path.read_bytes(), now=NOW, user_id=uuid.UUID(USER)
        ) is not None
        assert (observe_row(receipts, F1)["state"] == "ok") is theirs, change
        receipt = valid(F2, **change)
        path = write(path_of(F2), receipt)
        assert (observe_row(receipts, F2)["state"] == "ok") is (daily_delivery.read_grant(path) is not None), change


def test_f7_verdict_agrees_with_the_collector(receipts: SimpleNamespace) -> None:
    for name, change in (
        (f7_name(LICENCE_A), {}),
        (f7_name(LICENCE_B), {}),  # 文件名与内部许可失配
        (f7_name(LICENCE_A), {"max_calls_per_licence_day": 6}),
        (f7_name(LICENCE_A), {"endpoint": "mairui.other.1m"}),
    ):
        for stale in receipts.root.glob(f"{benchmark_close.PREFIX}*.json"):  # 上一例的候选先清掉
            stale.unlink()
        path = write(path_of(F7, name), valid(F7, **change))
        theirs = benchmark_close._grant(path, NOW) is not None
        assert (observe_row(receipts, F7)["state"] == "ok") is theirs, (name, change)


def test_duplicate_json_keys_are_rejected_even_though_the_reader_tolerates_them(receipts: SimpleNamespace) -> None:
    body = json.dumps(valid(F4))
    path = write(path_of(F4), '{"quota_reference": "first", ' + body[1:])
    assert rate_grant.read_rate_grant(NOW, receipt=path, requester=REQUESTER, endpoint=ENDPOINT) is not None
    assert observe_row(receipts, F4)["state"] == "invalid"


def test_projection_with_duplicate_keys_is_whole_unavailable(store: Store) -> None:
    # 契约 §8.1 补验收 ②：投影 JSON 含重复键时，回执侧恰一条整体不可用。
    install_all()
    rm.publish(store.rds, settings())
    body = store.values[KEY].decode()
    store.values[KEY] = ('{"observed_at": "2026-12-12T10:00:00+00:00", ' + body[2:]).encode()
    assert alerts(store) == UNAVAILABLE_PROJECTION


# ---------------------------------------------------------------- 告警聚合


def test_budget_suffix_only_on_alerts_naming_the_security_master_list(store: Store, monkeypatch) -> None:
    monkeypatch.setattr(rm, "live_budget_issue", lambda: "daily_http_budget_unresolved")
    install(F2, expires_at="2026-12-13T00:00:00+00:00")
    rm.publish(store.rds, settings())
    # 涉及证券主数据名单的逐域文案追加预算闩一句；同一响应里其它键不追加。
    assert alerts(store) == [
        alert("receipt.expiring", "warning", F2, suffix=BUDGET_SUFFIX),
        missing(F1, F4, F5, F7, F9),
    ]
    install(F2)
    install_all()
    rm.publish(store.rds, settings())
    # 预算闩单独存在时不产生回执告警。
    assert alerts(store) == []


def test_alerts_keep_key_order_and_table_order_of_domains(store: Store) -> None:
    install(F1, expires_at="2026-12-12T10:00:00+00:00")  # 到期边界：now >= expires_at 即到期
    install(F4, expires_at="2026-12-13T10:00:00+00:00")
    install(F5, expires_at="2026-12-12T11:00:00+00:00")
    install(F9, expires_at="2026-12-10T00:00:00+00:00")
    write(path_of(F7, f7_name()), "{")
    rm.publish(store.rds, settings())
    assert alerts(store) == [
        alert("receipt.expiring", "warning", F4, F5),
        alert("receipt.expired", "critical", F1, F9),
        missing(F2),
        unavailable(F7),
    ]


# ---------------------------------------------------------------- 读侧对投影的逐行校验


BAD_ROWS = [
    "unknown-domain", "wrong-kind", "unknown-state", "missing-field", "extra-field",
    "observed-naive", "observed-not-a-time", "observed-not-a-string", "start-naive", "inverted",
    "cap-on-authorization", "cap-bool", "cap-zero", "f7-cap", "f9-over-limit",
    "value-on-missing", "not-an-object", "two-rows-for-a-fixed-domain", "two-missing-f7",
]


def _corrupt(rows: list[dict[str, Any]], case: str) -> None:
    def row(domain: str) -> dict[str, Any]:
        return next(item for item in rows if item["domain"] == domain)

    if case == "unknown-domain":
        row(F4)["domain"] = "other"
    elif case == "wrong-kind":
        row(F4)["kind"] = D[F1].kind
    elif case == "unknown-state":
        row(F4)["state"] = "pending"
    elif case == "missing-field":
        del row(F4)["cap"]
    elif case == "extra-field":
        row(F4)["extra"] = 1
    elif case == "observed-naive":
        row(F4)["observed_at"] = "2026-12-12T10:00:00"
    elif case == "observed-not-a-time":
        row(F4)["observed_at"] = "not-a-time"
    elif case == "observed-not-a-string":
        row(F4)["observed_at"] = 123
    elif case == "start-naive":
        row(F4)["not_before"] = "2026-11-01T00:00:00"
    elif case == "inverted":
        row(F4)["not_before"] = row(F4)["expires_at"]
    elif case == "cap-on-authorization":
        row(F1)["cap"] = 5
    elif case == "cap-bool":
        row(F4)["cap"] = True
    elif case == "cap-zero":
        row(F4)["cap"] = 0
    elif case == "f7-cap":
        row(F7)["cap"] = 6
    elif case == "f9-over-limit":
        row(F9)["cap"] = len(sector_close.ENDPOINTS) + 1
    elif case == "value-on-missing":
        row(F7)["expires_at"] = FAR
    elif case == "not-an-object":
        rows[0] = "not-an-object"
    elif case == "two-rows-for-a-fixed-domain":
        rows.append(dict(row(F4)))
    elif case == "two-missing-f7":
        rows.append(dict(row(F7)))
    else:
        raise AssertionError(case)


@pytest.mark.parametrize("case", BAD_ROWS)
def test_one_bad_row_makes_the_whole_projection_unavailable(store: Store, case: str) -> None:
    install_all(skip=(F7,))  # F7 是一行 missing，F9 的额度取上限
    rm.publish(store.rds, settings())
    rows = store.published()
    assert alerts(store) == [missing(F7)]  # 本来可用
    _corrupt(rows, case)
    store.values[KEY] = json.dumps(rows).encode()
    assert alerts(store) == UNAVAILABLE_PROJECTION


def test_relative_or_traversing_root_is_refused(receipts: SimpleNamespace, store: Store, monkeypatch) -> None:
    install_all()
    for bad in (Path("relative/receipts"), receipts.root / ".." / "receipts"):
        monkeypatch.setattr(rm, "ROOT", bad)
        rm.publish(store.rds, settings())
        rows = json.loads(store.values[KEY])
        assert [(row["domain"], row["state"]) for row in rows] == [
            (item.domain, "invalid") for item in rm.DOMAINS
        ], bad


def test_directory_swapped_between_lookup_and_open_is_refused(
    receipts: SimpleNamespace, store: Store, monkeypatch
) -> None:
    install_all()
    content = Mock(wraps=rm.read_content)
    monkeypatch.setattr(rm, "read_content", content)
    forged = os.fstat

    def swapped(fd: int) -> os.stat_result:
        info = forged(fd)
        try:
            path = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            return info
        if path == str(receipts.root):
            values = list(info)
            values[1] += 1  # 打开后的目录已不是初查的那个
            return os.stat_result(tuple(values))
        return info

    monkeypatch.setattr(os, "fstat", swapped)
    rm.publish(store.rds, settings())
    rows = json.loads(store.values[KEY])
    assert [(row["domain"], row["state"]) for row in rows] == [
        (item.domain, "invalid") for item in rm.DOMAINS
    ]
    content.assert_not_called()


def test_lookup_error_on_a_fixed_file_is_one_invalid_row(
    receipts: SimpleNamespace, store: Store, monkeypatch
) -> None:
    install_all()
    real = rm.entry_missing

    def lookup(directory: int, name: str) -> bool:
        if name == D[F4].name:
            raise PermissionError(SENTINEL)
        return real(directory, name)

    monkeypatch.setattr(rm, "entry_missing", lookup)
    rm.publish(store.rds, settings())
    rows = store.published()
    expect(rows_of(rows, F4)[0], "invalid")
    assert alerts(store) == [unavailable(F4)]


def test_read_error_on_one_candidate_leaves_the_other_rows_alone(
    receipts: SimpleNamespace, store: Store, monkeypatch
) -> None:
    install_all()
    real_read = rm.read_content

    def read_content(fd: int) -> bytes:
        if path_of(F5).name in os.readlink(f"/proc/self/fd/{fd}"):
            raise OSError(SENTINEL)  # 读这一份时出错
        return real_read(fd)

    monkeypatch.setattr(rm, "read_content", read_content)
    rm.publish(store.rds, settings())
    rows = store.published()
    expect(rows_of(rows, F5)[0], "invalid")
    assert [row["state"] for row in rows if row["domain"] != F5] == ["ok"] * 5
    assert alerts(store) == [unavailable(F5)]


# ---------------------------------------------------------------- T08：维护轮


@pytest.fixture
def round_env(receipts: SimpleNamespace, store: Store, monkeypatch, tmp_path) -> Store:
    """维护轮的最小替身：没有采集核心，心跳和投影都写进 store。"""
    monkeypatch.setattr(ingest, "INSTANCE_ID", "synthetic")
    monkeypatch.setattr(redis.Redis, "from_url", Mock(return_value=store.rds))
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared")
    monkeypatch.setattr(daily_bars, "HALT", tmp_path / "history")
    monkeypatch.setattr(daily_bars, "ROUTINE_HALT", tmp_path / "routine")
    return store


@pytest.mark.parametrize("mode", ["normal", "paused", "halt"])
def test_t08_maintenance_round_writes_main_heartbeat_then_publishes_once(
    round_env: Store, tmp_path: Path, mode: str
) -> None:
    store = round_env
    if mode == "paused":
        store.rds.exists.return_value = 1
    if mode == "halt":
        (tmp_path / "shared").write_text("synthetic", encoding="utf-8")
    ingest.write_heartbeat(settings(), maintenance=True)
    keys = [key for key, _ in store.sets]
    assert keys.count(KEY) == 1
    assert keys.index(KEY) == 1  # 主心跳之后、任何采集调用之前
    assert keys.index(HEARTBEAT) == 0
    assert store.projection_sets() == [(KEY, 600)]
    assert store.expires[KEY] == NOW + dt.timedelta(seconds=600)
    runtime.tick_ingest_core.assert_called_once()


def test_t08_switch_on_leaves_the_control_flow_and_collection_sequence_unchanged(
    receipts: SimpleNamespace, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_all()
    calls: list[str] = []

    def recorder(name: str, effect: Callable[..., Any] | None = None) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            calls.append(name)
            return effect(*args, **kwargs) if effect else None

        return call

    monkeypatch.setattr(redis.Redis, "from_url", Mock(return_value=store.rds))
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: SimpleNamespace(engine=object()))
    monkeypatch.setattr(runtime, "tick_ingest_core", recorder("tick_ingest_core"))
    monkeypatch.setattr(ingest, "tick_realtime_quotes", recorder("realtime"))
    monkeypatch.setattr(
        daily_lists, "tick",
        lambda engine, client, pause: (calls.append("daily_lists.tick"), pause(1.5)),
    )
    monkeypatch.setattr(daily_lists, "daily_bars_seam", recorder("daily_bars_seam"))
    monkeypatch.setattr(verify_licence, "tick", recorder("verify_licence.tick"))
    monkeypatch.setattr(personal_minute_close, "tick", recorder("personal_minute_close.tick"))
    monkeypatch.setattr(daily_bars_consumer, "wake_delayed", recorder("wake_delayed"))
    monkeypatch.setattr(daily_market_close, "advance", recorder("market_close.advance"))
    monkeypatch.setattr(daily_history_continuation, "advance", recorder("history_continuation.advance"))
    monkeypatch.setattr(bj_market_close, "advance", recorder("bj_market_close.advance"))
    monkeypatch.setattr(sector_close, "tick", recorder("sector_close.tick"))
    monkeypatch.setattr(benchmark_close, "tick", recorder("benchmark_close.tick"))
    monkeypatch.setattr(time, "sleep", lambda seconds: None)  # 等待心跳里的 sleep 不真的等

    def run(enabled: bool) -> tuple[list[str], list[str]]:
        calls.clear()
        store.sets.clear()
        ingest.write_heartbeat(settings(enabled=enabled, daily_bars_source="mairui"), maintenance=True)
        return list(calls), [key for key, _ in store.sets]

    base_calls, base_keys = run(False)
    on_calls, on_keys = run(True)
    assert base_calls == on_calls == [
        "realtime", "daily_lists.tick", "verify_licence.tick", "personal_minute_close.tick",
        "daily_bars_seam", "wake_delayed", "market_close.advance", "history_continuation.advance",
        "bj_market_close.advance", "sector_close.tick", "benchmark_close.tick",
        "personal_minute_close.tick", "tick_ingest_core",
    ]
    assert base_keys == [HEARTBEAT, HEARTBEAT, HEARTBEAT]
    assert on_keys == [HEARTBEAT, KEY, HEARTBEAT, HEARTBEAT]


def test_t08_short_round_waiting_heartbeat_and_task_worker_never_publish(
    round_env: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = round_env
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    ingest.write_heartbeat(settings(), maintenance=False)
    assert store.attempts == []  # 短轮不写主心跳，也不发布
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: SimpleNamespace(engine=object()))
    monkeypatch.setattr(daily_lists, "tick", lambda engine, client, pause: pause(2))
    ingest.write_heartbeat(settings(), maintenance=True)
    keys = [key for key, _ in store.sets]
    assert keys.count(KEY) == 1 and keys == [HEARTBEAT, KEY, HEARTBEAT, HEARTBEAT]
    publish = Mock(wraps=rm.publish)
    monkeypatch.setattr(rm, "publish", publish)
    monkeypatch.setattr(worker, "worker_tick", Mock())
    store.sets.clear()
    worker._tick(settings())
    publish.assert_not_called()
    assert store.sets == []


def test_t08_failed_main_heartbeat_set_never_publishes(round_env: Store) -> None:
    store = round_env
    store.fail_set.add(HEARTBEAT)
    with pytest.raises(redis.RedisError, match=SENTINEL):
        ingest.write_heartbeat(settings(), maintenance=True)
    assert KEY not in store.attempts


@pytest.mark.parametrize("applied", [False, True], ids=["not-applied", "applied-but-unanswered"])
def test_t08_failed_projection_set_logs_one_fixed_event_and_the_round_continues(
    round_env: Store, caplog: pytest.LogCaptureFixture, applied: bool
) -> None:
    store = round_env
    install_all()
    store.set(KEY, b"old-projection", ex=600)
    store.sets.clear()
    store.attempts.clear()
    (store.uncertain_set if applied else store.fail_set).add(KEY)
    caplog.set_level(logging.WARNING, logger="app.ingest.receipt_metadata")
    ingest.write_heartbeat(settings(), maintenance=True)
    assert store.attempts.count(KEY) == 1  # 不补写
    store.rds.delete.assert_not_called()  # 不删键
    if applied:
        # SET 可能已生效但应答丢失：按 Redis 里实际存留的值判定，不回滚成旧值。
        assert json.loads(store.get(KEY)) and store.get(KEY) != b"old-projection"
    else:
        # 写入确定未生效：旧值保留到自然过期。
        assert store.get(KEY) == b"old-projection"
    assert [key for key, _ in store.sets].count(HEARTBEAT) == 1
    runtime.tick_ingest_core.assert_called_once()  # 原流程继续
    records = [r for r in caplog.records if r.name == "app.ingest.receipt_metadata"]
    assert [r.getMessage() for r in records] == [rm.PUBLISH_FAILED]
    assert SENTINEL not in caplog.text and "old-projection" not in caplog.text


def test_t08_publish_never_calls_outbound_commit_unseal_or_database(
    receipts: SimpleNamespace, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_all()
    guards = {
        "egress.mairui_get": Mock(side_effect=AssertionError("outbound")),
        "egress._https_get": Mock(side_effect=AssertionError("outbound")),
        "vault.LicenceVault.open": Mock(side_effect=AssertionError("unseal")),
        "market_daily_bars.upsert_daily_bars": Mock(side_effect=AssertionError("commit")),
        "db_engine.engine_for": Mock(side_effect=AssertionError("database")),
    }
    monkeypatch.setattr(egress, "mairui_get", guards["egress.mairui_get"])
    monkeypatch.setattr(egress, "_https_get", guards["egress._https_get"])
    monkeypatch.setattr(vault.LicenceVault, "open", guards["vault.LicenceVault.open"])
    monkeypatch.setattr(market_daily_bars, "upsert_daily_bars", guards["market_daily_bars.upsert_daily_bars"])
    monkeypatch.setattr(db_engine, "engine_for", guards["db_engine.engine_for"])
    rm.publish(store.rds, settings())
    assert store.projection_sets() == [(KEY, 600)]
    for guard in guards.values():
        guard.assert_not_called()


def test_unexpected_publish_failure_logs_only_the_fixed_event(
    store: Store, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(rm, "observe", Mock(side_effect=RuntimeError(SENTINEL)))
    caplog.set_level(logging.WARNING, logger="app.ingest.receipt_metadata")
    rm.publish(store.rds, settings())
    assert store.attempts == []
    records = [r for r in caplog.records if r.name == "app.ingest.receipt_metadata"]
    assert [r.getMessage() for r in records] == [rm.PUBLISH_FAILED]
    assert SENTINEL not in caplog.text


def test_switch_off_reads_no_receipt_and_touches_no_projection(
    receipts: SimpleNamespace, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_observe = rm.observe
    observe = Mock(side_effect=AssertionError("receipts must not be read"))
    monkeypatch.setattr(rm, "observe", observe)
    rm.publish(store.rds, settings(enabled=False))
    observe.assert_not_called()
    assert store.attempts == []
    # 开着时发布一份，再关掉读侧：不 GET 投影，也不出回执告警。
    install_all()
    monkeypatch.setattr(rm, "observe", real_observe)
    rm.publish(store.rds, settings())
    store.rds.reset_mock()
    assert rm.receipt_alerts(store.rds, settings(enabled=False), clock=store.clock) == []
    legacy = settings()  # 旧的替身设置没有这个字段：按关闭处理
    del legacy.ingest_receipt_alerts_enabled
    assert rm.receipt_alerts(store.rds, legacy, clock=store.clock) == []
    store.rds.get.assert_not_called()


# ---------------------------------------------------------------- T10：真实 Redis


def test_t10_real_redis_projection_expires_and_the_api_switches_to_unavailable(receipts: SimpleNamespace) -> None:
    url = os.environ.get("AIA_TEST_REDIS_URL")
    assert url, "AIA_TEST_REDIS_URL 未注入：T10 受阻，须由环境预置隔离 Redis（不得 skip）"
    client = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
    assert client.connection_pool.connection_kwargs["host"] in {"127.0.0.1", "localhost", "::1"}
    client.delete(KEY)
    try:
        install_all(skip=(F7,))  # 六指数没有候选：到期前能看到逐域告警
        ttl = 2
        rm.publish(client, settings(ttl_s=ttl))  # 真实发布入口
        pttl = client.pttl(KEY)
        # 契约的断言是 0 < PTTL <= TTL 秒数 × 1000（毫秒）。另加下界「至少还剩一半」：实跑变异发现，
        # 把秒数误传给 px 时键只活几毫秒，上界断言抓不到。
        assert ttl * 500 < pttl <= ttl * 1000
        reader = Clock(NOW)
        before = rm.receipt_alerts(client, settings(ttl_s=ttl), clock=reader)
        assert before == [missing(F7)]
        deadline = time.monotonic() + ttl + 2
        while client.get(KEY) is not None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert client.get(KEY) is None  # 键自然消失
        assert rm.receipt_alerts(client, settings(ttl_s=ttl), clock=reader) == UNAVAILABLE_PROJECTION
    finally:
        client.delete(KEY)
        client.close()
