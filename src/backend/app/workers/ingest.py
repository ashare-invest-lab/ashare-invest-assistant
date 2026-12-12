"""行情采集 ingest 入口：``python -m app.workers.ingest``。

按契约 §7.10 和 ``ingest.yaml`` 的 ``heartbeat.interval_s``（默认 15 秒）写 Redis 心跳：
``SET <heartbeat.key> <json> EX <heartbeat.ttl_s>``，JSON 为
``{"ts", "instance_id", "leader", "version", "budget_used_last_minute", "queue_depth"}``。
可选的 ``mairui_halt`` 只报告当前停发范围（§7.9），不改变心跳健康判定。
键名可由环境变量 ``INGEST_HEARTBEAT_KEY`` 覆盖（与 /health/ready 读取同一个设置）。

T-A07（plan §2.1B 第 7 点、契约 v0.2.6）：生产与预发**不再使用**全站 ``MAIRUI_LICENCE``，
每位用户的证书以 HPKE 密文存库。``ingest`` 发现环境变量 ``MAIRUI_LICENCE`` 非空即**拒绝启动**
（退出码 78 = EX_CONFIG），且不输出它的值、长度或任何片段。只有本机实测脚本（``probes/``，
不属于本服务）可以在用户本人电脑的 shell 中临时设置它。

T-B114：启动时正式接线 ``set_ingest_core(IngestCore(..., engine=...))``，限流升级计数落库；
``DATABASE_URL`` / engine 不可用则拒绝启动（与 L-1′ 一致）。
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import socket
import sys
import time
from collections.abc import Mapping
from contextlib import suppress

import redis
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.config import Settings
from app.ingest import netguard as _netguard
from app.version import APP_VERSION
from app.workers.runner import run

INSTANCE_ID = f"{socket.gethostname()}:{os.getpid()}"
_last_realtime_quotes_tick: float | None = None
HISTORY_START_SLACK_S = 11


def _denied_tick_reason(exc: Exception) -> str:
    from app.ingest.egress import EGRESS_DENIED_CODES, EgressDenied

    if not isinstance(exc, EgressDenied):
        return ""
    code = str.__str__(exc.code)
    if code in EGRESS_DENIED_CODES:
        return f" reason={code}"
    return ""


_REALTIME_STOP_REASONS = frozenset(
    {
        "realtime_json_invalid",
        "realtime_timestamp_missing",
        "realtime_timestamp_invalid",
        "realtime_code_invalid",
        "realtime_upstream_error",
        "credential_echo_rejected",
        "STOP_or_halt_present",
        "ingest_core_unavailable",
        "egress_lease_unavailable",
        "realtime_session_closed",
        "realtime_licence_unavailable",
        "engine_unavailable",
    }
)

#: 已废弃的全站证书变量（T-A07）；只判断是否非空，从不读取或输出它的值
LEGACY_LICENCE_ENV = "MAIRUI_LICENCE"
#: sysexits.h EX_CONFIG
EXIT_LEGACY_LICENCE = 78
LEGACY_LICENCE_MESSAGE = (
    "ingest 拒绝启动：环境变量 MAIRUI_LICENCE 非空。T-A07 起每位用户的麦蕊证书加密存库"
    "（plan §2.1B），生产与预发不再使用全站证书；请从 compose / env 文件中删除该变量"
)


#: T-B49（T-O11 裁定）：ingest 不得持有 APP_MASTER_KEY；发现即拒绝启动（同样退出码 78）
MASTER_KEY_ENV = "APP_MASTER_KEY"
MASTER_KEY_MESSAGE = (
    "ingest 拒绝启动：发现 APP_MASTER_KEY。主密钥只给 api / worker，ingest 不得派生任何 HMAC / "
    "签名密钥；请从 ingest 的 environment / secrets 中删除它"
)

#: T-B114：无 DATABASE_URL / engine 不可用时拒绝启动（退出码 78，与 L-1′ 一致）
NO_DATABASE_URL_MESSAGE = (
    "ingest 拒绝启动：DATABASE_URL 未设置。T-B114 起 IngestCore 必须持有真实 engine"
    "（限流升级计数落库，与 L-1′ 一致）；请在 compose / env 中为 ingest 配置 DATABASE_URL"
)
ENGINE_UNAVAILABLE_MESSAGE = (
    "ingest 拒绝启动：无法从 DATABASE_URL 取得可用 engine（连接探测失败）。"
    "T-B114 / L-1′：无 engine 不得启动 ingest"
)


def master_key_present(environ: Mapping[str, str] | None = None) -> bool:
    """环境里是否有非空 ``APP_MASTER_KEY``。只返回布尔值。"""
    env = os.environ if environ is None else environ
    return bool(env.get(MASTER_KEY_ENV, "").strip())


def legacy_licence_present(environ: Mapping[str, str] | None = None) -> bool:
    """``MAIRUI_LICENCE`` 是否非空（去首尾空白后）。只返回布尔值。"""
    env = os.environ if environ is None else environ
    return bool(env.get(LEGACY_LICENCE_ENV, "").strip())


def _mairui_halt_scope() -> str | None:
    """Mirror the shared egress gate first. Never open the markers or infer a cause."""
    from app.ingest import daily_bars, daily_lists

    if daily_lists.HALT.exists():
        return "all"
    history = daily_bars.HALT.exists()
    routine = daily_bars.ROUTINE_HALT.exists()
    if history and routine:
        return "history_and_routine"
    if history:
        return "history"
    return "routine" if routine else None


def heartbeat_payload(now: float | None = None) -> str:
    # Observation is best effort and must never interrupt heartbeat or collection.
    halt: dict[str, str] = {}
    with suppress(Exception):
        if scope := _mairui_halt_scope():
            halt["mairui_halt"] = scope
    return json.dumps(
        {
            "ts": int(time.time() if now is None else now),
            "instance_id": INSTANCE_ID,
            "leader": True,
            "version": APP_VERSION,
            "budget_used_last_minute": 0,
            "queue_depth": {"p0": 0, "p1": 0, "p2": 0},
            **halt,
        },
        separators=(",", ":"),
    )


def tick_realtime_quotes(
    settings: Settings,
    *,
    engine: Engine | None = None,
    now_monotonic: float | None = None,
) -> None:
    """按配置间隔在 ingest 进程内触发实时行情采集，失败时保留心跳。"""
    global _last_realtime_quotes_tick

    if getattr(settings, "realtime_quotes_source", "off") != "mairui":
        _last_realtime_quotes_tick = None
        return

    now = time.monotonic() if now_monotonic is None else now_monotonic
    interval = settings.business.realtime.intervals.quote_interval_s
    if (
        _last_realtime_quotes_tick is not None
        and now - _last_realtime_quotes_tick < interval
    ):
        return

    _last_realtime_quotes_tick = now
    stopped_error: type[Exception] | None = None
    denied_codes: frozenset[str] | None = None
    try:
        from app.ingest.egress import EGRESS_DENIED_CODES
        from app.marketdata.realtime_collect import (
            RealtimeCollectionStoppedError,
            realtime_quotes_task,
        )

        stopped_error = RealtimeCollectionStoppedError
        denied_codes = EGRESS_DENIED_CODES
        if engine is None:
            realtime_quotes_task(settings)
        else:
            realtime_quotes_task(settings, engine=engine)
    except Exception as exc:  # noqa: BLE001 - realtime collection must not stop heartbeat
        if stopped_error is not None and isinstance(exc, stopped_error):
            reason = "unknown"
            if exc.args and isinstance(exc.args[0], str):
                candidate = str.__str__(exc.args[0])
                if (
                    candidate in _REALTIME_STOP_REASONS
                    or re.fullmatch(r"realtime_http_[0-9]{3}", candidate)
                    or (
                        denied_codes is not None
                        and candidate.startswith("egress_")
                        and candidate.removeprefix("egress_") in denied_codes
                    )
                ):
                    reason = candidate
            logging.warning("realtime quotes tick failed: %s reason=%s", type(exc).__name__, reason)
        else:
            logging.warning("realtime quotes tick failed: %s", type(exc).__name__)


def bootstrap_ingest_core(settings: Settings) -> Engine:
    """Construct ``IngestCore`` with a real engine and register it for the process.

    T-B114 / L-1′: refuse (raise ``RuntimeError``) when ``DATABASE_URL`` is missing
    or the engine cannot answer ``SELECT 1``. Call once from ingest ``main`` before
    the heartbeat loop. Returns the shared engine (do not dispose while the core
    is wired).
    """
    from app.db.engine import engine_for
    from app.ingest.core import IngestCore
    from app.ingest.runtime import set_ingest_core

    if settings.database_url is None:
        raise RuntimeError(NO_DATABASE_URL_MESSAGE)

    engine = engine_for(settings.database_url.get_secret_value(), profile="ingest")
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        raise RuntimeError(f"{ENGINE_UNAVAILABLE_MESSAGE}: {type(exc).__name__}") from exc

    _probe_halt_directory()

    core = IngestCore(cfg=settings.business.ingest.licences, engine=engine)
    set_ingest_core(core)
    return engine


def _history_can_start(settings: Settings, engine: Engine, *, idle_only: bool = False) -> bool:
    """Leave the next live slot room; a request already on the wire is not cancelled."""
    if getattr(settings, "realtime_quotes_source", "off") != "mairui":
        return True
    last = _last_realtime_quotes_tick
    interval = settings.business.realtime.intervals.quote_interval_s
    if not idle_only and (
        last is None or last + interval - time.monotonic() >= min(HISTORY_START_SLACK_S, interval)
    ):
        return True

    from app.aggregates.calendar import next_market_session_check
    from app.marketdata.realtime_collect import OPEN_SESSIONS, _open_clock

    now = dt.datetime.fromtimestamp(time.time(), dt.UTC)
    with engine.connect() as conn:
        clock = _open_clock(conn, settings, now)
    if clock is None or clock.session.value in OPEN_SESSIONS | {"closing_auction"}:
        return False
    if idle_only:
        boundary = next_market_session_check(now, clock, settings.business.market_rules)
        return (boundary - now).total_seconds() >= HISTORY_START_SLACK_S
    return True


def write_heartbeat(settings: Settings, *, maintenance: bool = True) -> None:
    if not settings.redis_url:
        raise RuntimeError("REDIS_URL 未设置")
    hb = settings.business.ingest.heartbeat
    timeout = settings.health_check_timeout_s
    client = redis.Redis.from_url(
        settings.redis_url, socket_connect_timeout=timeout, socket_timeout=timeout
    )
    try:
        if maintenance:
            client.set(settings.ingest_heartbeat_key, heartbeat_payload(), ex=hb.ttl_s)
            # G12-ALERT-1209：开启时在主心跳写入成功后、暂停和采集分支前发布一次回执投影。
            # 暂停和 HALT 时仍观察；发布失败只记固定事件，不改变下面的控制流。
            if getattr(settings, "ingest_receipt_alerts_enabled", False):
                from app.ingest.receipt_metadata import publish

                publish(client, settings)
        from app.db.engine import engine_for
        from app.ingest.daily_bars import MairuiDailyBarsSource
        from app.ingest.daily_bars_consumer import tick as tick_bars
        from app.ingest.daily_bars_consumer import wake_delayed
        from app.ingest.daily_bars_gapfill import production_gapfill_inputs
        from app.ingest.daily_lists import daily_bars_seam, tick
        from app.ingest.runtime import get_ingest_core, tick_ingest_core
        from app.ingest.verify_licence import tick as tick_verify

        # No live I/O is possible without the operator receipt; absent receipt
        # does not load the HPKE vault. Existing heartbeat remains available.
        def heartbeat_wait(seconds: float) -> None:
            import time

            remaining = seconds
            while remaining > 0:
                client.set(settings.ingest_heartbeat_key, heartbeat_payload(), ex=hb.ttl_s)
                duration = min(1, remaining)
                time.sleep(duration)
                remaining -= duration

        # Prefer the process-lifetime engine from bootstrap (T-B114). Do not dispose
        # a shared engine_for handle — that would break IngestCore mid-flight.
        core = get_ingest_core()
        shared_engine = core.engine if core is not None else None

        gapfill = production_gapfill_inputs(settings, client)

        def run_daily_bars(engine: Engine) -> None:
            if getattr(settings, "daily_bars_source", "off") == "mairui":
                daily_bars_seam(
                    tick_bars,
                    engine,
                    sender=MairuiDailyBarsSource(),
                    sse_client=client,
                    paused_check=lambda: bool(client.exists(settings.ingest_paused_key)),
                    yield_history=True,
                    allow_history=_history_can_start(settings, engine),
                    gapfill=gapfill,
                    schedule_gapfill=maintenance,
                )
                if maintenance:
                    from app.workers.daily import reconcile_post_close_bar_recovery

                    try:
                        reconcile_post_close_bar_recovery(
                            settings, engine, client, now=dt.datetime.now(dt.UTC),
                        )
                    except Exception as exc:  # noqa: BLE001 - replay on the next heartbeat.
                        logging.warning("daily report recovery failed: %s", type(exc).__name__)
                    wake_delayed(engine, client)
                    from app.ingest import (
                        daily_bars,
                        daily_history_continuation,
                        daily_lists,
                        daily_market_close,
                    )

                    try:
                        daily_market_close.advance(
                            engine, now=dt.datetime.now(dt.UTC), stop=daily_lists.STOP,
                            halt=daily_bars.HALT,
                            paused=lambda: bool(client.exists(settings.ingest_paused_key)),
                        )
                    except Exception as exc:  # noqa: BLE001 - personal maintenance stays independent.
                        logging.warning("listed daily-bar planning failed: %s", type(exc).__name__)
                    try:
                        daily_history_continuation.advance(
                            engine, clock=lambda: dt.datetime.now(dt.UTC), stop=daily_lists.STOP,
                            halt=daily_bars.HALT,
                            paused=lambda: bool(client.exists(settings.ingest_paused_key)),
                            idle=lambda: _history_can_start(settings, engine, idle_only=True),
                        )
                    except Exception as exc:  # noqa: BLE001 - planning must not stop other ingest tasks.
                        logging.warning(
                            "historical daily-bar planning failed: %s", type(exc).__name__
                        )

        if not client.exists(settings.ingest_paused_key):
            if shared_engine is not None:
                tick_realtime_quotes(settings, engine=shared_engine)
                if maintenance:
                    tick(shared_engine, client, pause=heartbeat_wait)
                    try:
                        tick_verify(shared_engine, client)
                    except Exception:  # noqa: BLE001 - keep heartbeat running
                        logging.warning("verify_licence tick failed")
                    if core is not None:
                        from app.ingest.personal_minute_close import tick as tick_minutes

                        try:
                            tick_minutes(shared_engine, core, clock=lambda: dt.datetime.now(dt.UTC))
                        except Exception as exc:  # noqa: BLE001 - keep other routine work alive
                            logging.warning(
                                "personal close minute tick failed: %s%s",
                                type(exc).__name__, _denied_tick_reason(exc),
                            )
                run_daily_bars(shared_engine)
                if maintenance and core is not None:
                    from app.ingest import bj_market_close

                    try:
                        bj_market_close.advance(
                            shared_engine, settings, core, clock=lambda: dt.datetime.now(dt.UTC),
                        )
                    except Exception as exc:  # noqa: BLE001 - preserve independent close tasks.
                        logging.warning("BJ listed price tick failed: %s", type(exc).__name__)
                    from app.ingest.announcement_raw import tick as tick_announcements

                    try:
                        tick_announcements(
                            shared_engine, core, clock=lambda: dt.datetime.now(dt.UTC)
                        )
                    except Exception as exc:  # noqa: BLE001 - isolate announcement receipts
                        logging.warning("announcement tick failed: %s", type(exc).__name__)
                    from app.ingest.sw_l1 import tick as tick_industry

                    try:
                        tick_industry(shared_engine, core, clock=lambda: dt.datetime.now(dt.UTC))
                    except Exception as exc:  # noqa: BLE001 - independent weekly membership
                        logging.warning("SW membership tick failed: %s", type(exc).__name__)
                    from app.ingest.sector_close import tick as tick_sectors

                    try:
                        tick_sectors(shared_engine, core, clock=lambda: dt.datetime.now(dt.UTC))
                    except Exception as exc:  # noqa: BLE001 - keep other routine work alive
                        logging.warning("sector close tick failed: %s", type(exc).__name__)
                    from app.ingest.benchmark_close import tick as tick_benchmark

                    try:
                        tick_benchmark(shared_engine, core, clock=lambda: dt.datetime.now(dt.UTC))
                    except Exception as exc:  # noqa: BLE001 - preserve worker heartbeat
                        logging.warning("benchmark close tick failed: %s", type(exc).__name__)
                    if getattr(settings, "vendor_adjustment_enabled", False):
                        from app.ingest.horizon_vendor_schedule import tick as tick_adjustment

                        try:
                            tick_adjustment(shared_engine, core, settings, pause=heartbeat_wait)
                        except Exception as exc:  # noqa: BLE001 - isolate close tasks.
                            logging.warning("vendor adjustment tick failed: %s", type(exc).__name__)
                if core is not None:
                    from app.ingest.personal_minute_close import tick as tick_minutes

                    try:
                        tick_minutes(
                            shared_engine, core, clock=lambda: dt.datetime.now(dt.UTC), listed=True,
                            idle=lambda: _history_can_start(settings, shared_engine),
                            daily_enabled=getattr(settings, "daily_bars_source", "off") == "mairui",
                            redis_client=client,
                        )
                    except Exception as exc:  # noqa: BLE001 - unrelated maintenance must continue.
                        logging.warning(
                            "listed close minute tick failed: %s%s",
                            type(exc).__name__, _denied_tick_reason(exc),
                        )
            elif settings.database_url is not None:
                engine = engine_for(settings.database_url.get_secret_value(), profile="ingest")
                try:
                    tick_realtime_quotes(settings, engine=engine)
                    if maintenance:
                        tick(engine, client, pause=heartbeat_wait)
                        try:
                            tick_verify(engine, client)
                        except Exception:  # noqa: BLE001 - keep heartbeat running
                            logging.warning("verify_licence tick failed")
                    run_daily_bars(engine)
                finally:
                    engine.dispose()
        # T-B113 / T-A84: every heartbeat round ticks IngestCore (pending IP-limit flush).
        if maintenance:
            tick_ingest_core()
    finally:
        client.close()


def _probe_halt_directory() -> None:
    """T-A91 M-c: halt dir must be writable; never touch existing HALT files."""
    from app.ingest.daily_lists import HALT

    directory = HALT.parent
    probe = directory / f".probe-{os.getpid()}"
    fd = None
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, b"probe")
        os.fsync(fd)
    except Exception as exc:
        raise RuntimeError("ingest 拒绝启动：停机标志目录不可写") from exc
    finally:
        if fd is not None:
            os.close(fd)
        with suppress(FileNotFoundError):
            os.unlink(probe)


def main() -> int:
    _netguard.install()
    if legacy_licence_present():
        # 在读取配置、建立任何连接之前退出；消息不含变量值
        print(LEGACY_LICENCE_MESSAGE, file=sys.stderr)
        return EXIT_LEGACY_LICENCE
    if master_key_present():
        print(MASTER_KEY_MESSAGE, file=sys.stderr)
        return EXIT_LEGACY_LICENCE

    # T-A87 L-2: any Settings/bootstrap failure → exit 78; fixed text + type name only
    # (never str(exc) — ValidationError may embed input_value / secrets).
    try:
        from app.config import get_settings

        settings = get_settings()
        bootstrap_ingest_core(settings)
    except Exception as exc:  # noqa: BLE001
        # M-c: halt-dir refusal uses a fixed sentence (no path/secret). Other
        # bootstrap failures stay type-name only (L-2).
        if isinstance(exc, RuntimeError) and "停机标志目录不可写" in str(exc):
            print(str(exc), file=sys.stderr)
        else:
            print(f"ingest 拒绝启动：{type(exc).__name__}", file=sys.stderr)
        return EXIT_LEGACY_LICENCE

    interval = settings.business.ingest.heartbeat.interval_s
    if settings.daily_bars_source != "mairui":
        return run("ingest", tick=write_heartbeat, interval_s=interval)

    from app.ingest.daily_reference_audit import prepare_audit_directory

    if not prepare_audit_directory():
        logging.getLogger(__name__).warning("daily_bars_reconcile_unavailable")

    last_maintenance = float("-inf")

    def tick_with_yield(current: Settings) -> None:
        nonlocal last_maintenance
        now = time.monotonic()
        due = now - last_maintenance >= interval
        if due:
            last_maintenance = now
        write_heartbeat(current, maintenance=due)

    return run(
        "ingest", tick=tick_with_yield, interval_s=1, fixed_cadence=True,
        alive_interval_s=interval,
    )


if __name__ == "__main__":
    sys.exit(main())
