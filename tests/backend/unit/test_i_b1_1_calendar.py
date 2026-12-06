"""I-B1-1 M1 calendar ingest: three acceptance checks on isolated PostgreSQL.

Fixtures are fictional calendar years (2091-2094); no stock codes are needed.
Mairui HTTP is replaced by the egress fake transport; no real request is made.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import uuid
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.db.tables.market import raw_payloads, trading_calendar
from app.ingest import egress
from app.ingest import trading_calendar as calendar_ingest
from app.ingest.upstream import Signal
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.unit

YEARS = (2091, 2092, 2093)
NEXT_YEAR = 2094
EMPTY_YEAR = 2095
LICENCE_ID = uuid.UUID("00000000-0000-4000-8000-000000000101")
USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000102")
BODIES = {
    2091: ["20910102", "20910103", "20910104"],
    2092: ["20920102", "20920229", "20921231"],
    2093: ["20930102", "20930103"],
}
NOW = dt.datetime(2026, 12, 1, 19, 0, tzinfo=dt.UTC)
NOW2 = dt.datetime(2026, 12, 2, 19, 0, tzinfo=dt.UTC)


@pytest.fixture
def engine():
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    url = make_url(dsn).set(drivername="postgresql+psycopg")
    eng = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 3})
    try:
        try:
            with eng.connect():
                pass
        except OperationalError:
            pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PostgreSQL", pytrace=False)
        yield eng
    finally:
        with eng.begin() as conn:
            conn.execute(
                delete(trading_calendar).where(
                    trading_calendar.c.date.between(
                        dt.date(2091, 1, 1), dt.date(EMPTY_YEAR, 12, 31)
                    )
                )
            )
            hashes = [
                hashlib.sha256(str(year).encode("ascii")).hexdigest()
                for year in (*YEARS, NEXT_YEAR, EMPTY_YEAR)
            ]
            conn.execute(
                delete(raw_payloads).where(raw_payloads.c.params_hash.in_(hashes))
            )
        eng.dispose()


def _fake_egress(monkeypatch: pytest.MonkeyPatch, bodies: dict[int, list[str]]):
    clock = [0.0]

    def monotonic() -> float:
        return clock[0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(egress.time, "monotonic", monotonic)
    monkeypatch.setattr(egress.time, "sleep", sleep)
    monkeypatch.setattr(egress, "_lease_is_valid", lambda *_: True)
    monkeypatch.setattr(egress, "_admit", lambda **_: (None, None, None))
    monkeypatch.setattr(egress, "_wait_for_slot", lambda *a, **k: object())
    monkeypatch.setattr(egress.pacing, "mark_wire", lambda *a, **k: None)
    monkeypatch.setattr(egress.pacing, "settle", lambda *a, **k: None)
    core = Mock()
    core.next_call.side_effect = lambda _: SimpleNamespace(
        licence_id=LICENCE_ID, item=core.submit.call_args.args[-1]
    )
    core.licences = {
        LICENCE_ID: SimpleNamespace(bucket=SimpleNamespace(per_minute=100))
    }
    core.cfg = SimpleNamespace(
        shared_per_minute=100,
        history_full_per_minute=60,
        history_per_minute=60,
        ip_limited_pause_s=120,
    )
    lease = SimpleNamespace(held=True)
    calls: list[str] = []

    def transport(path: str, _secret: str, _query: str = "", decimal: bool = False):
        calls.append(path)
        match = re.fullmatch(r"/tcalendar/list/([0-9]{4})/", path)
        assert match is not None, path
        year = int(match.group(1))
        if year not in bodies:
            return 404, {"error": "not found"}
        return 200, bodies[year]

    return core, lease, transport, calls


def _collect(engine, monkeypatch, bodies, years, *, now=NOW):
    core, lease, transport, calls = _fake_egress(monkeypatch, bodies)
    results = calendar_ingest.collect_years(
        engine,
        years,
        lease=lease,
        core=core,
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        secret="",
        clock=lambda: now,
        sender=transport,
        stop=Path("/nonexistent/STOP"),
        halt=Path("/nonexistent/HALT"),
    )
    return results, calls


def _count(conn, where) -> int:
    return int(
        conn.scalar(select(func.count()).select_from(trading_calendar).where(where))
        or 0
    )


def test_three_year_fixture_counts(engine, monkeypatch):
    results, calls = _collect(engine, monkeypatch, BODIES, YEARS)
    assert [r.status for r in results] == ["written", "written", "written"]
    assert calls == [f"/tcalendar/list/{year}/" for year in YEARS]
    with engine.connect() as conn:
        for year in YEARS:
            start, end = dt.date(year, 1, 1), dt.date(year, 12, 31)
            between = trading_calendar.c.date.between(start, end)
            assert _count(conn, between) == (end - start).days + 1
            assert _count(conn, between & trading_calendar.c.is_open.is_(True)) == len(
                BODIES[year]
            )
        sources = conn.scalars(
            select(trading_calendar.c.source)
            .where(
                trading_calendar.c.date.between(
                    dt.date(2091, 1, 1), dt.date(2093, 12, 31)
                )
            )
            .distinct()
        ).all()
        assert sources == ["mairui"]


def test_next_year_404_is_unpublished(engine, monkeypatch):
    results, calls = _collect(engine, monkeypatch, BODIES, (NEXT_YEAR,))
    assert calls == [f"/tcalendar/list/{NEXT_YEAR}/"]
    assert results[0].status == "unpublished"
    assert results[0].open_days == 0
    with engine.connect() as conn:
        assert (
            _count(
                conn,
                trading_calendar.c.date.between(
                    dt.date(NEXT_YEAR, 1, 1), dt.date(NEXT_YEAR, 12, 31)
                ),
            )
            == 0
        )
        raw = conn.scalars(
            select(raw_payloads.c.status).where(
                raw_payloads.c.params_hash
                == hashlib.sha256(str(NEXT_YEAR).encode("ascii")).hexdigest()
            )
        ).all()
        assert raw == ["404"]


def test_repeat_collection_keeps_first_seen_at(engine, monkeypatch):
    _collect(engine, monkeypatch, BODIES, (2093,))
    with engine.connect() as conn:
        before = {
            row.date: row.first_seen_at
            for row in conn.execute(
                select(
                    trading_calendar.c.date,
                    trading_calendar.c.first_seen_at,
                ).where(
                    trading_calendar.c.date.between(
                        dt.date(2093, 1, 1), dt.date(2093, 12, 31)
                    )
                )
            )
        }
    _collect(engine, monkeypatch, BODIES, (2093,))
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                trading_calendar.c.date,
                trading_calendar.c.first_seen_at,
                trading_calendar.c.is_open,
            )
            .where(
                trading_calendar.c.date.between(
                    dt.date(2093, 1, 1), dt.date(2093, 12, 31)
                )
            )
            .order_by(trading_calendar.c.date)
        ).all()
        assert len(rows) == 365
        assert {row.date: row.first_seen_at for row in rows} == before
        assert [row.date for row in rows if row.is_open] == [
            dt.date.fromisoformat(f"{value[:4]}-{value[4:6]}-{value[6:]}")
            for value in BODIES[2093]
        ]
        raw_count = conn.scalar(
            select(func.count())
            .select_from(raw_payloads)
            .where(raw_payloads.c.params_hash == hashlib.sha256(b"2093").hexdigest())
        )
        assert raw_count == 2


def test_revision_updates_first_seen_at_and_keeps_raw_versions(engine, monkeypatch):
    _collect(engine, monkeypatch, BODIES, (2093,), now=NOW)
    changed = {2093: ["20930102", "20930104"]}
    _collect(engine, monkeypatch, changed, (2093,), now=NOW2)
    with engine.connect() as conn:
        rows = {
            row.date: row
            for row in conn.execute(
                select(
                    trading_calendar.c.date,
                    trading_calendar.c.is_open,
                    trading_calendar.c.first_seen_at,
                ).where(
                    trading_calendar.c.date.between(
                        dt.date(2093, 1, 1), dt.date(2093, 12, 31)
                    )
                )
            )
        }
        assert rows[dt.date(2093, 1, 2)].first_seen_at == NOW
        assert rows[dt.date(2093, 1, 3)].is_open is False
        assert rows[dt.date(2093, 1, 3)].first_seen_at == NOW2
        assert rows[dt.date(2093, 1, 4)].is_open is True
        assert rows[dt.date(2093, 1, 4)].first_seen_at == NOW2
        raw_count = conn.scalar(
            select(func.count())
            .select_from(raw_payloads)
            .where(raw_payloads.c.params_hash == hashlib.sha256(b"2093").hexdigest())
        )
        assert raw_count == 2


def test_year_path_and_parser_reject_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        calendar_ingest.year_path(20951)
    with pytest.raises(ValueError):
        calendar_ingest.year_path("2026")  # type: ignore[arg-type]
    for bad in (
        {"data": ["20910102"]},
        {"error": "bad", "data": ["20910102"]},
        {"x": 1},
        "20910102",
        ["2091-01-02"],
        ["20910230"],
        ["20920102"],
    ):
        with pytest.raises(calendar_ingest.CalendarPayloadError):
            calendar_ingest.parse_open_days(bad, year=2091)


def test_collect_year_uses_direct_egress_when_sender_is_none(engine, monkeypatch):
    calls: list[dict[str, object]] = []

    def fake_get(**kwargs: object) -> egress.EgressResult:
        calls.append(kwargs)
        return egress.EgressResult(
            status=200, body=[], signal=Signal.OK, transitions=[]
        )

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    result = calendar_ingest.collect_year(
        engine,
        EMPTY_YEAR,
        lease=None,
        core=None,
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        secret="",
        clock=lambda: NOW,
        sender=None,
        stop=Path("/nonexistent/STOP"),
        halt=Path("/nonexistent/HALT"),
    )
    assert result.status == "unpublished"
    assert calls and calls[0]["path"] == f"/tcalendar/list/{EMPTY_YEAR}/"


def test_collect_year_raises_on_non_ok(engine, monkeypatch):
    def fake_get(**_kwargs: object) -> egress.EgressResult:
        return egress.EgressResult(
            status=500, body=None, signal=Signal.SERVER_ERROR, transitions=[]
        )

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    with pytest.raises(calendar_ingest.CalendarIngestError):
        calendar_ingest.collect_year(
            engine,
            NEXT_YEAR,
            lease=None,
            core=None,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            secret="",
            clock=lambda: NOW,
            sender=None,
            stop=Path("/nonexistent/STOP"),
            halt=Path("/nonexistent/HALT"),
        )


def test_collect_years_rejects_empty_list(engine) -> None:
    with pytest.raises(ValueError):
        calendar_ingest.collect_years(
            engine,
            [],
            lease=None,
            core=None,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            secret="",
        )


def test_rolling_years_uses_beijing_year() -> None:
    at = dt.datetime(2026, 12, 31, 20, 0, tzinfo=dt.UTC)
    assert calendar_ingest.rolling_years(at) == [2027, 2028]


def test_task_wrapper_uses_lease_and_secret(engine, monkeypatch):
    seen: dict[str, object] = {}

    monkeypatch.setattr(egress, "single_egress", lambda _engine: nullcontext(object()))
    monkeypatch.setattr(
        calendar_ingest,
        "collect_years",
        lambda *args, **kwargs: seen.update(kwargs) or [],
    )
    out = calendar_ingest.task(
        engine,
        [EMPTY_YEAR],
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        core=None,
        clock=lambda: NOW,
        sender=lambda *a, **k: (200, []),
        secret_loader=lambda _engine, _licence: "fixture",
    )
    assert out == []
    assert seen["sender"] is not None


def test_task_wrapper_rejects_missing_lease(engine, monkeypatch):
    monkeypatch.setattr(egress, "single_egress", lambda _engine: nullcontext(None))
    with pytest.raises(calendar_ingest.CalendarIngestError):
        calendar_ingest.task(
            engine,
            [EMPTY_YEAR],
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            core=None,
            clock=lambda: NOW,
            secret_loader=lambda _engine, _licence: "fixture",
        )


@pytest.mark.parametrize(
    "code",
    [
        "higher_priority_pending",
        "shared_pause",
        "shared_rate_limited",
        "shared_limiter_unavailable",
    ],
)
def test_p2_yield_is_deferred_without_side_effects(engine, monkeypatch, code):
    until = (
        NOW + dt.timedelta(minutes=5) if code != "shared_limiter_unavailable" else None
    )
    sent: list[object] = []
    calls: list[dict[str, object]] = []

    def deny(**kwargs: object) -> None:
        calls.append(kwargs)
        raise egress.EgressDenied(code, until=until)

    monkeypatch.setattr(egress, "mairui_get", deny)
    with engine.connect() as conn:
        before = conn.execute(
            select(func.count())
            .select_from(trading_calendar)
            .where(
                trading_calendar.c.date.between(
                    dt.date(2096, 1, 1), dt.date(2096, 12, 31)
                )
            )
        ).scalar_one()
        before_raw = conn.execute(
            select(func.count()).select_from(raw_payloads)
        ).scalar_one()
    result = calendar_ingest.collect_year(
        engine,
        2096,
        lease=None,
        core=None,
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        secret="",
        clock=lambda: NOW,
        sender=lambda *a, **k: sent.append((a, k)) or (200, []),
        stop=Path("/nonexistent/STOP"),
        halt=Path("/nonexistent/HALT"),
    )
    assert result.status == "deferred"
    assert result.retry_at == until
    assert calls and not sent
    with engine.connect() as conn:
        after = conn.execute(
            select(func.count())
            .select_from(trading_calendar)
            .where(
                trading_calendar.c.date.between(
                    dt.date(2096, 1, 1), dt.date(2096, 12, 31)
                )
            )
        ).scalar_one()
        after_raw = conn.execute(
            select(func.count()).select_from(raw_payloads)
        ).scalar_one()
    assert (after, after_raw) == (before, before_raw)


def test_200_business_error_object_is_rejected_without_calendar_change(
    engine, monkeypatch
):
    _collect(engine, monkeypatch, BODIES, (2091,))
    with engine.connect() as conn:
        before = {
            row.date: (row.is_open, row.first_seen_at)
            for row in conn.execute(
                select(
                    trading_calendar.c.date,
                    trading_calendar.c.is_open,
                    trading_calendar.c.first_seen_at,
                ).where(
                    trading_calendar.c.date.between(
                        dt.date(2091, 1, 1), dt.date(2091, 12, 31)
                    )
                )
            )
        }

    def fake_get(**_kwargs: object) -> egress.EgressResult:
        return egress.EgressResult(
            status=200,
            body={"error": "business failure", "data": ["20910102"]},
            signal=Signal.CLIENT_ERROR,
            transitions=[],
        )

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    with pytest.raises(calendar_ingest.CalendarIngestError):
        calendar_ingest.collect_year(
            engine,
            2091,
            lease=None,
            core=None,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            secret="",
            clock=lambda: NOW,
            sender=None,
            stop=Path("/nonexistent/STOP"),
            halt=Path("/nonexistent/HALT"),
        )
    with engine.connect() as conn:
        after = {
            row.date: (row.is_open, row.first_seen_at)
            for row in conn.execute(
                select(
                    trading_calendar.c.date,
                    trading_calendar.c.is_open,
                    trading_calendar.c.first_seen_at,
                ).where(
                    trading_calendar.c.date.between(
                        dt.date(2091, 1, 1), dt.date(2091, 12, 31)
                    )
                )
            )
        }
    assert after == before
    assert after[dt.date(2091, 1, 3)][0] is True


def test_plain_404_stores_only_safe_receipt(engine, monkeypatch):
    marker = "synthetic-credential-echo"

    def fake_get(**_kwargs: object) -> egress.EgressResult:
        return egress.EgressResult(
            status=404,
            body={"echo": marker, "error": marker},
            signal=Signal.CLIENT_ERROR,
            transitions=[],
        )

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    result = calendar_ingest.collect_year(
        engine,
        EMPTY_YEAR,
        lease=None,
        core=None,
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        secret="",
        clock=lambda: NOW,
        sender=None,
        stop=Path("/nonexistent/STOP"),
        halt=Path("/nonexistent/HALT"),
    )
    assert result.status == "unpublished"
    with engine.connect() as conn:
        body = conn.scalar(
            select(raw_payloads.c.body).where(
                raw_payloads.c.params_hash
                == hashlib.sha256(str(EMPTY_YEAR).encode("ascii")).hexdigest()
            )
        )
    assert body == {"status": 404, "unpublished": True}
    assert marker not in str(body)


@pytest.mark.parametrize("signal", [Signal.IP_LIMITED, Signal.INVALID, Signal.QUOTA])
def test_404_with_limiter_auth_or_quota_signal_is_not_unpublished(
    engine, monkeypatch, signal
):
    def fake_get(**_kwargs: object) -> egress.EgressResult:
        return egress.EgressResult(status=404, body=None, signal=signal, transitions=[])

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    with pytest.raises(calendar_ingest.CalendarIngestError):
        calendar_ingest.collect_year(
            engine,
            EMPTY_YEAR,
            lease=None,
            core=None,
            licence_id=LICENCE_ID,
            user_id=USER_ID,
            secret="",
            clock=lambda: NOW,
            sender=None,
            stop=Path("/nonexistent/STOP"),
            halt=Path("/nonexistent/HALT"),
        )
    with engine.connect() as conn:
        count = conn.scalar(
            select(func.count())
            .select_from(raw_payloads)
            .where(
                raw_payloads.c.params_hash
                == hashlib.sha256(str(EMPTY_YEAR).encode("ascii")).hexdigest()
            )
        )
    assert count == 0


def test_first_deferred_year_releases_lease_and_keeps_remaining(engine, monkeypatch):
    calls: list[int] = []
    until = NOW + dt.timedelta(minutes=5)

    def fake_collect(_engine, year, **_kwargs):
        calls.append(year)
        return calendar_ingest.YearResult(year, "deferred", 0, 0, retry_at=until)

    monkeypatch.setattr(calendar_ingest, "collect_year", fake_collect)
    out = calendar_ingest.task(
        engine,
        [2091, 2092, 2093],
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        core=None,
        clock=lambda: NOW,
        sender=lambda *a, **k: (200, []),
        secret_loader=lambda _engine, _licence: "fixture",
    )
    assert calls == [2091]
    assert len(out) == 1 and out[0].remaining_years == (2092, 2093)
    assert out[0].retry_at == until
    with egress.single_egress(engine) as lease:
        assert lease is not None


def test_task_completes_normal_three_years_and_releases_lease(engine, monkeypatch):
    calls: list[int] = []

    def fake_collect(_engine, year, **_kwargs):
        calls.append(year)
        return calendar_ingest.YearResult(year, "written", 1, 365)

    monkeypatch.setattr(calendar_ingest, "collect_year", fake_collect)
    out = calendar_ingest.task(
        engine,
        [2091, 2092, 2093],
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        core=None,
        clock=lambda: NOW,
        sender=lambda *a, **k: (200, []),
        secret_loader=lambda _engine, _licence: "fixture",
    )
    assert calls == [2091, 2092, 2093]
    assert [r.status for r in out] == ["written", "written", "written"]
    with egress.single_egress(engine) as lease:
        assert lease is not None
