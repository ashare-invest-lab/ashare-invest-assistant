"""S7-04: deterministic offline coverage for the named-session return path."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from app.aggregates.calendar import market_clock, next_market_session_check
from app.aggregates.models import MarketClock
from app.api.v1.aggregates import response
from app.config_files import MarketRulesConfig
from app.schemas.enums import MarketSession

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[3]


def test_market_clock_returns_morning_at_fixed_open_day_time() -> None:
    """A fixed 10:00 call must execute calendar.py:78 without a wall clock or DB."""
    rules = MarketRulesConfig.model_validate(
        yaml.safe_load((ROOT / "config/market_rules.yaml").read_text(encoding="utf-8"))
    )
    day = dt.date(2026, 11, 13)
    conn = MagicMock()
    conn.execute.side_effect = [
        SimpleNamespace(one=lambda: (day, day)),
        SimpleNamespace(first=lambda: SimpleNamespace(is_open=True)),
    ]

    result = market_clock(
        conn, dt.datetime.fromisoformat("2026-11-13T10:00:00+08:00"), rules
    )

    assert result.trade_date == day
    assert result.session is MarketSession.MORNING
    assert conn.execute.call_count == 2


@pytest.mark.parametrize(
    ("now", "session", "deadline"),
    [
        ("09:29:59", MarketSession.PRE_OPEN, "13T09:30:00"),
        ("09:30:00", MarketSession.MORNING, "13T11:30:00"),
        ("11:30:00", MarketSession.LUNCH_BREAK, "13T13:00:00"),
        ("13:00:00", MarketSession.AFTERNOON, "13T14:57:00"),
        ("14:57:00", MarketSession.CLOSING_AUCTION, "13T15:00:00"),
        ("15:00:00", MarketSession.CLOSED, "14T00:00:00"),
        ("10:00:00", MarketSession.NON_TRADING_DAY, "14T00:00:00"),
    ],
)
def test_terminal_session_deadline_follows_market_rules(
    now: str, session: MarketSession, deadline: str
) -> None:
    rules = MarketRulesConfig.model_validate(
        yaml.safe_load((ROOT / "config/market_rules.yaml").read_text(encoding="utf-8"))
    )
    clock = MarketClock(trade_date=dt.date(2026, 11, 12), session=session)
    instant = dt.datetime.fromisoformat(f"2026-11-13T{now}+08:00").astimezone(dt.UTC)
    result = next_market_session_check(instant, clock, rules)
    assert result.isoformat() == f"2026-11-{deadline}+08:00"


def test_terminal_etag_keeps_deadline_on_304_and_changes_at_calendar_rollover() -> None:
    class Snapshot(MarketClock):
        server_time: dt.datetime

    now = dt.datetime.fromisoformat("2026-11-14T10:00:00+08:00")
    clock = Snapshot(
        trade_date=dt.date(2026, 11, 13), session=MarketSession.NON_TRADING_DAY, server_time=now
    )
    deadline = dt.datetime.fromisoformat("2026-11-15T00:00:00+08:00")
    initial = response(clock, None, terminal_session_until=deadline)
    checked_at = now + dt.timedelta(minutes=1)
    updated = Snapshot(
        trade_date=clock.trade_date, session=clock.session, server_time=checked_at
    )
    conditional = response(updated, initial.headers["etag"], terminal_session_until=deadline)
    rollover = response(
        clock, initial.headers["etag"], terminal_session_until=deadline + dt.timedelta(days=1)
    )

    assert conditional.status_code == 304
    assert initial.headers["x-terminal-session-checked-at"] == now.isoformat()
    assert conditional.headers["x-terminal-session-checked-at"] == checked_at.isoformat()
    assert conditional.headers["x-terminal-session-until"] == deadline.isoformat()
    assert rollover.status_code == 200
    assert rollover.headers["etag"] != initial.headers["etag"]
