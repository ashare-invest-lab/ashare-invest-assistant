"""把状态机、令牌桶与调度器组合成“下一次该发哪一个调用”。

外呼循环（后续任务）的用法::

    core.tick(now)                      # 到期/暂停期满
    d = core.next_call(now)             # None → 等待
    ...发出请求，得到 http_status/body...
    transitions = core.complete(d, classify(status, body), now)

T-A75：IP 限流升级计数按 ``user_id`` 共享，并可持久化到 ``ops.data_licence_events``。
"""

from __future__ import annotations

import datetime as dt
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.config import _DEV_ENVS
from app.config_files import IngestLicences
from app.ingest import ip_limit as ipl
from app.ingest.bucket import TokenBucket
from app.ingest.scheduler import Dispatch, Scheduler
from app.ingest.state import LicenceState, Priority, Transition
from app.ingest.upstream import Signal
from app.schemas.enums import DataLicenceStatus, DataLicenceTier


@dataclass(frozen=True)
class Call:
    endpoint: str
    params: tuple[tuple[str, str], ...] = ()
    verify: bool = False
    meta: Any = None
    shared_pacing: bool = False


@dataclass
class _Licence:
    state: LicenceState
    bucket: TokenBucket
    user_id: uuid.UUID



def engine_required_for_process(
    *,
    service_name: str | None = None,
    app_env: str | None = None,
) -> bool:
    """True when this process must not run IngestCore without a DB engine.

    Smaller L-1′ fix vs wiring-only: honor compose ``SERVICE_NAME=ingest`` and
    treat any non-dev ``APP_ENV`` (staging/production/…) as requiring a store.
    """
    raw_service = service_name if service_name is not None else os.environ.get("SERVICE_NAME", "")
    service = raw_service.strip()
    raw_env = app_env if app_env is not None else os.environ.get("APP_ENV", "local")
    env = raw_env.strip() or "local"
    if service == "ingest":
        return True
    return env not in _DEV_ENVS


@dataclass
class IngestCore:
    cfg: IngestLicences
    licences: dict[uuid.UUID, _Licence] = field(default_factory=dict)
    user_ip: dict[uuid.UUID, ipl.UserIpLimitMemory] = field(default_factory=dict)
    engine: Engine | None = None
    scheduler: Scheduler[Call] = field(init=False)

    def __post_init__(self) -> None:
        # L-1′ (T-A84): require engine when running as ingest, or outside local/test.
        # compose sets SERVICE_NAME=ingest but leaves APP_ENV=local — production-only
        # check never fired. Dev whitelist matches config._DEV_ENVS.
        if self.engine is None and engine_required_for_process():
            raise RuntimeError(
                "IngestCore.engine is required when SERVICE_NAME=ingest "
                "or APP_ENV not in local/test (T-A84 L-1′ / T-B113)"
            )
        self.scheduler = Scheduler(
            global_max=self.cfg.global_max_concurrency,
            per_licence_max=self.cfg.per_licence_max_concurrency,
            quantum=self.cfg.drr_quantum,
        )

    def per_minute(self, tier: DataLicenceTier, override: int | None = None) -> int:
        return override if override is not None else int(getattr(self.cfg.tier_per_minute, tier))

    def _user_mem(self, user_id: uuid.UUID) -> ipl.UserIpLimitMemory:
        mem = self.user_ip.get(user_id)
        if mem is None:
            mem = ipl.UserIpLimitMemory()
            self.user_ip[user_id] = mem
        return mem

    def _try_flush_pending(self, user_id: uuid.UUID) -> None:
        """One-shot pending rewrite; bounded wait (lock_timeout 2s), not try-lock (L-6/L-7/L-10).

        Tick must not block forever on a held advisory lock or hung DB. On
        lock timeout / statement timeout / error: keep pending and stay fail-closed.
        """
        if self.engine is None:
            return
        mem = self._user_mem(user_id)
        if mem.pending_escalation is None:
            return
        try:
            with self.engine.connect() as conn, conn.begin():
                # L-10: bound lock wait (ms); keep blocking acquire for L-7 fairness.
                # On lock_timeout / statement_timeout → except → pending kept (fail-closed).
                conn.execute(text("SET LOCAL lock_timeout = '2000'"))
                conn.execute(text("SET LOCAL statement_timeout = '5000'"))
                ipl.acquire_ip_limit_lock(conn, user_id)
                ipl.flush_pending_escalation(conn, mem)
        except Exception:  # noqa: BLE001 — keep pending; still fail-closed
            return
        # L-6: transaction committed successfully.
        mem.pending_escalation = None

    def rehydrate_locked(self, conn: Connection, user_id: uuid.UUID, now: dt.datetime) -> bool:
        """Read events and SAVEPOINT-flush on an already-locked connection.

        Caller holds ``ingest:ip_limit:{user}``. Returns True iff a flush write
        was issued and its SAVEPOINT succeeded. Does not clear pending (L-6).
        """
        esc = self.cfg.ip_limited_escalate
        mem = self._user_mem(user_id)
        loaded = ipl.rehydrate(
            conn,
            user_id,
            window_s=esc.window_s,
            pause_s=esc.pause_s,
            now=now,
        )
        flush_ok = False
        if mem.pending_escalation is not None:
            try:
                with conn.begin_nested():
                    ipl.flush_pending_escalation(conn, mem)
                flush_ok = True
            except Exception:  # noqa: BLE001 — keep pending (L9 / A31)
                flush_ok = False
        ipl.merge_rehydrated(mem, loaded)
        return flush_ok

    def rehydrate(
        self, user_id: uuid.UUID, now: dt.datetime, *, deadline: float | None = None
    ) -> None:
        """Fill user IP-limit memory from the store; fail-closed → escalated.

        T-A89 B-1(a)/L-a and T-A91 M-b: one advisory lock, then read + optional
        SAVEPOINT flush in the same transaction. ``SET LOCAL`` timeouts are driven
        by a 2.8s deadline (not a fixed 5s statement_timeout). Admission in
        ``mairui_get`` uses this helper on its already-open connection instead of
        opening a second one. Tick still uses ``_try_flush_pending`` independently.
        """
        mem = self._user_mem(user_id)
        if self.engine is None:
            return
        flush_ok = False
        t0 = time.monotonic()
        cut = deadline if deadline is not None else t0 + 2.8
        try:
            with self.engine.connect() as conn, conn.begin():
                remain = cut - time.monotonic()
                if remain < 0.2:
                    raise TimeoutError("rehydrate_deadline")
                remain_ms = max(1, int(remain * 1000))
                lock_ms = min(1000, remain_ms)
                conn.execute(text(f"SET LOCAL lock_timeout = '{lock_ms}ms'"))
                conn.execute(text(f"SET LOCAL statement_timeout = '{remain_ms}ms'"))
                ipl.acquire_ip_limit_lock(conn, user_id)
                flush_ok = self.rehydrate_locked(conn, user_id, now)
        except Exception:  # noqa: BLE001 — fail-closed (lock timeout / store error)
            mem.hits.clear()
            mem.escalated_until = ipl.later(
                mem.escalated_until,
                ipl.fail_closed_until(now, self.cfg.ip_limited_escalate.pause_s),

            )
            return
        if flush_ok:
            mem.pending_escalation = None

    def upsert(
        self,
        licence_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        tier: DataLicenceTier,
        status: DataLicenceStatus,
        expires_on: dt.date | None = None,
        per_minute_override: int | None = None,
        now: dt.datetime | None = None,
        hydrate: bool = True,
    ) -> None:
        rate = self.per_minute(tier, per_minute_override)
        lic = self.licences.get(licence_id)
        if lic is None:
            self.licences[licence_id] = _Licence(
                LicenceState(self.cfg, tier, status=status, expires_on=expires_on),
                TokenBucket(rate),
                user_id,
            )
            # T-A88 L-a: callers that will rehydrate once (mairui_get) pass hydrate=False.
            if hydrate:
                if now is not None:
                    self.rehydrate(user_id, now)
                elif self.engine is not None:
                    self.rehydrate(user_id, dt.datetime.now(dt.UTC))
            return
        # T-A89 M-2: never downgrade INVALID / PAUSED_BY_ADMIN / EXPIRED back to active.
        _strict = (
            DataLicenceStatus.INVALID,
            DataLicenceStatus.PAUSED_BY_ADMIN,
            DataLicenceStatus.EXPIRED,
        )
        if lic.state.status in _strict and status == DataLicenceStatus.ACTIVE:
            status = lic.state.status
        elif status in _strict:
            pass  # escalate to terminal/pause from DB is fine
        elif lic.state.status in _strict:
            status = lic.state.status  # memory stricter
        lic.state.tier, lic.state.expires_on, lic.state.status = tier, expires_on, status
        lic.user_id = user_id
        lic.bucket.set_rate(rate)

    def remove(self, licence_id: uuid.UUID) -> list[Call]:
        self.licences.pop(licence_id, None)
        return self.scheduler.drop_licence(licence_id)

    def state(self, licence_id: uuid.UUID) -> LicenceState:
        return self.licences[licence_id].state

    def user_escalated_until(self, licence_id: uuid.UUID) -> dt.datetime | None:
        lic = self.licences[licence_id]
        return self._user_mem(lic.user_id).escalated_until

    def submit(self, licence_id: uuid.UUID, priority: Priority, call: Call) -> None:
        if licence_id not in self.licences:
            raise KeyError("unknown licence_id")
        self.scheduler.submit(licence_id, priority, call)

    def tick(self, now: dt.datetime) -> list[tuple[uuid.UUID, Transition]]:
        # L-8: each user with pending gets one flush attempt (no unbounded loop).
        if self.engine is not None:
            seen: set[uuid.UUID] = set()
            for lic in self.licences.values():
                if lic.user_id in seen:
                    continue
                seen.add(lic.user_id)
                if self._user_mem(lic.user_id).pending_escalation is not None:
                    self._try_flush_pending(lic.user_id)
        out: list[tuple[uuid.UUID, Transition]] = []
        for lid, lic in self.licences.items():
            until = self._user_mem(lic.user_id).escalated_until
            for t in lic.state.tick(now, user_escalated_until=until):
                out.append((lid, t))
        return out

    def next_call(self, now: dt.datetime) -> Dispatch[Call] | None:
        ts = now.timestamp()

        def eligible(lid: uuid.UUID, p: Priority) -> bool:
            lic = self.licences.get(lid)
            if lic is None:
                return False
            head = self.scheduler.peek(lid, p)
            verify = head is not None and head.verify
            until = self._user_mem(lic.user_id).escalated_until
            if not lic.state.allows(p, now, verify=verify, user_escalated_until=until):
                return False
            shared_pacing = head is not None and head.shared_pacing
            if not shared_pacing and not lic.bucket.available(ts):
                return False
            if not lic.state.take_daily(now):
                return False
            return shared_pacing or lic.bucket.try_take(ts)

        return self.scheduler.acquire(eligible)

    def user_reset(self, licence_id: uuid.UUID, now: dt.datetime) -> list[Transition]:
        lic = self.licences[licence_id]
        # Rehydrate so escalate deadline survives reset / PUT / test button.
        self.rehydrate(lic.user_id, now)
        return lic.state.user_reset()

    def apply_ip_limited(
        self,
        licence_id: uuid.UUID,
        now: dt.datetime,
        *,
        upstream_code: str = "103",
    ) -> list[Transition]:
        lic = self.licences[licence_id]
        st = lic.state
        esc = self.cfg.ip_limited_escalate
        mem = self._user_mem(lic.user_id)
        from_status = st.status.value
        try:
            if self.engine is None:
                escalated, until = ipl.apply_hit_memory(
                    mem,
                    now,
                    window_s=esc.window_s,
                    count=esc.count,
                    pause_s=esc.pause_s,
                    single_pause_s=self.cfg.ip_limited_pause_s,
                )
            else:
                with self.engine.begin() as conn:
                    escalated, until = ipl.record_hit(
                        conn,
                        mem,
                        user_id=lic.user_id,
                        licence_id=licence_id,
                        from_status=from_status,
                        upstream_code=upstream_code,
                        now=now,
                        window_s=esc.window_s,
                        count=esc.count,
                        pause_s=esc.pause_s,
                        single_pause_s=self.cfg.ip_limited_pause_s,
                    )
                # L-6: record_hit may have flushed pending inside the txn; clear after commit.
                mem.pending_escalation = None
        except Exception:  # noqa: BLE001 — fail-closed
            until = ipl.fail_closed_until(now, esc.pause_s)
            mem.escalated_until = ipl.later(mem.escalated_until, until)
            st.paused_until = ipl.later(st.paused_until, until)
            # L-2: queue pause mark for next successful store call (bounded: 1/call).
            ipl.queue_pending_escalation(
                mem,
                licence_id=licence_id,
                user_id=lic.user_id,
                from_status=from_status,
                upstream_code=upstream_code,
                at=now,
            )
            return st._move(
                DataLicenceStatus.IP_LIMITED,
                "ip_limited_escalated",
                notify_user=True,
                notify_admin=True,
                until=until,
            )
        st.paused_until = until
        if escalated:
            return st._move(
                DataLicenceStatus.IP_LIMITED,
                "ip_limited_escalated",
                notify_user=True,
                notify_admin=True,
                until=until,
            )
        return st._move(DataLicenceStatus.IP_LIMITED, "ip_limited", until=until)

    def complete(self, d: Dispatch[Call], signal: Signal, now: dt.datetime,
                 *, upstream_code: str = "103") -> list[Transition]:
        self.scheduler.release(d.licence_id)
        lic = self.licences.get(d.licence_id)
        if lic is None:
            return []
        if signal == Signal.IP_LIMITED:
            return self.apply_ip_limited(d.licence_id, now, upstream_code=upstream_code)
        return lic.state.on_result(signal, now, verify=d.item.verify)

    def allows(
        self,
        licence_id: uuid.UUID,
        priority: Priority,
        now: dt.datetime,
        *,
        verify: bool = False,
    ) -> bool:
        lic = self.licences[licence_id]
        until = self._user_mem(lic.user_id).escalated_until
        return lic.state.allows(priority, now, verify=verify, user_escalated_until=until)
