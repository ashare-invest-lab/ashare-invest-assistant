"""T-B213b realtime-first quote reads use synthetic rows only."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.dialects import postgresql

from app.auth import deps
from app.config import BusinessConfig, Settings, load_yaml_dir
from app.marketdata import daily_snapshot, quotes_read

from tests.backend.unit.test_quotes_empty_s3 import CODE as HTTP_CODE
from tests.backend.unit.test_quotes_empty_s3 import world  # noqa: F401 - ASGI fake DB fixture

OWNER = uuid.UUID(int=2131)
BATCH = uuid.UUID(int=2132)
CODE = "999213.SH"
NOW = dt.datetime(2026, 11, 21, 7, 0, tzinfo=dt.UTC)
THRESHOLD = 7


def settings_for_test(source: str = "fake", app_env: str = "test") -> Settings:
    config_dir = Path(__file__).resolve().parents[3] / "config"
    business = BusinessConfig.model_validate(load_yaml_dir(config_dir))
    realtime = business.realtime
    realtime = realtime.model_copy(update={
        "intervals": realtime.intervals.model_copy(update={"stale_threshold_s": THRESHOLD}),
    })
    return Settings.model_construct(
        app_env=app_env, realtime_quotes_source=source,
        business=business.model_copy(update={"realtime": realtime}),
    )


def _identity() -> SimpleNamespace:
    return SimpleNamespace(code=CODE, name="合成行情", type="stock")


def _realtime(stamp: dt.datetime, **values: object) -> SimpleNamespace:
    return SimpleNamespace(**{
        "code": CODE, "ts": stamp, "fetched_at": stamp + dt.timedelta(seconds=1),
        "batch_id": BATCH, "revision": 0,
        "price": Decimal("10.125"), "pct_change": Decimal("1.25"),
        "volume": Decimal(100), "amount": Decimal("1012.5"),
        **values,
    })


def _daily(
    trade_date: dt.date = dt.date(2026, 11, 20),
    fetched_at: dt.datetime = dt.datetime(2026, 11, 20, 9, 0, tzinfo=dt.UTC),
) -> SimpleNamespace:
    return SimpleNamespace(
        code=CODE, close=Decimal("9.875"), pre_close=Decimal(10),
        trade_date=trade_date, fetched_at=fetched_at,
        volume=Decimal(90), amount=Decimal("888.75"),
    )


def _read(
    monkeypatch: pytest.MonkeyPatch, rows: list[SimpleNamespace], *,
    settings: Settings | None,
    licence: uuid.UUID | None = OWNER,
    now: dt.datetime = NOW,
    open_today: bool | None = None,
) -> tuple[quotes_read.QuoteItem, Mock, Mock]:
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return now.astimezone(tz)

    def selected(rows: list[SimpleNamespace], marker: str) -> dict[str, SimpleNamespace]:
        return {row.code: row for row in rows if hasattr(row, marker)}

    monkeypatch.setattr(
        quotes_read, "dt",
        SimpleNamespace(datetime=Clock, time=dt.time, timedelta=dt.timedelta, UTC=dt.UTC),
    )
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_: licence)
    daily = Mock(return_value=selected(rows, "trade_date"))
    realtime = Mock(return_value=selected(rows, "ts"))
    monkeypatch.setattr(quotes_read, "_daily_closes", daily)
    monkeypatch.setattr(quotes_read, "_realtime_snapshots", realtime)
    conn = MagicMock()
    conn.execute.return_value.all.return_value = [_identity()]
    conn.execute.return_value.scalar_one_or_none.return_value = open_today
    return quotes_read.read_quotes(conn, OWNER, (CODE,), settings).items[0], realtime, daily


def test_fresh_and_stale_realtime_use_snapshot_ts_and_configured_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = settings_for_test()
    boundary = NOW - dt.timedelta(seconds=THRESHOLD)
    fresh, _, _ = _read(
        monkeypatch,
        [_realtime(boundary, fetched_at=NOW, pct_change=Decimal("1.23445"))],
        settings=settings,
    )
    assert fresh.data_status == "fresh"
    assert fresh.price == "10.125"
    assert fresh.change_pct == "1.2345"
    assert fresh.data_as_of == fresh.t == boundary.astimezone(quotes_read.BEIJING).isoformat()
    assert fresh.gaps == []

    stale, _, _ = _read(
        monkeypatch,
        [_realtime(boundary - dt.timedelta(seconds=1), fetched_at=NOW)],
        settings=settings,
    )
    assert stale.data_status == "stale"
    assert stale.price == "10.125"


def test_missing_realtime_falls_back_to_existing_daily_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item, _, _ = _read(monkeypatch, [_daily()], settings=settings_for_test())
    assert item.data_status == "stale"
    assert item.price == "9.875"
    assert item.t == "2026-11-20T15:00:00+08:00"
    assert item.data_as_of == "2026-11-20T17:00:00+08:00"
    assert item.gaps == []


@pytest.mark.parametrize("days_ago", [0, 1])
def test_realtime_at_or_before_today_daily_close_uses_the_close(
    monkeypatch: pytest.MonkeyPatch, days_ago: int,
) -> None:
    item, _, _ = _read(
        monkeypatch,
        [_realtime(NOW - dt.timedelta(days=days_ago)), _daily(NOW.date(), NOW)],
        settings=settings_for_test(),
    )
    assert item.price == "9.875"
    assert item.t == "2026-11-21T15:00:00+08:00"


def test_today_realtime_overrides_yesterday_daily_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamp = NOW - dt.timedelta(seconds=2)
    item, _, _ = _read(
        monkeypatch, [_realtime(stamp), _daily()], settings=settings_for_test(),
    )
    assert item.price == "10.125"
    assert item.t == stamp.astimezone(quotes_read.BEIJING).isoformat()


def test_stale_realtime_remains_selected_when_daily_is_older(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item, _, _ = _read(
        monkeypatch, [_realtime(NOW - dt.timedelta(seconds=THRESHOLD + 1)), _daily()],
        settings=settings_for_test(),
    )
    assert item.data_status == "stale"
    assert item.price == "10.125"


def test_unusable_licence_never_returns_realtime_or_daily_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item, realtime, daily = _read(
        monkeypatch, [_realtime(NOW), _daily()], settings=settings_for_test(), licence=None,
    )
    assert item.data_status == "unavailable"
    assert all(
        getattr(item, field) is None
        for field in ("price", "change_pct", "volume", "amount", "t", "data_as_of")
    )
    assert item.gaps[0].reason == "data_licence_unavailable"
    realtime.assert_not_called()
    daily.assert_not_called()


@pytest.mark.parametrize("mode", ["omitted", "off", "fake_outside_test", "mairui_replay"])
def test_realtime_off_keeps_daily_read_and_skips_snapshot_query(
    monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    if mode == "mairui_replay":
        monkeypatch.setenv("MAIRUI_MODE", "replay")
    options = {
        "omitted": None,
        "off": settings_for_test("off"),
        "fake_outside_test": settings_for_test(app_env="local"),
        "mairui_replay": settings_for_test("mairui"),
    }
    item, realtime, daily = _read(
        monkeypatch, [_realtime(NOW), _daily()], settings=options[mode],
    )
    assert item.price == "9.875"
    assert item.data_status == "stale"
    realtime.assert_not_called()
    daily.assert_called_once()


def test_quote_route_uses_explicit_test_settings_for_snapshot_read(world: SimpleNamespace) -> None:
    settings = settings_for_test()
    world.client.app.dependency_overrides[deps.get_settings] = lambda: settings

    response = world.client.get("/api/v1/quotes", params={"codes": HTTP_CODE})

    assert response.status_code == 200
    assert sum("market.quotes_snapshot" in statement for statement in world.state.reads) == 1
    assert all(statement.lstrip().upper().startswith("SELECT ") for statement in world.state.reads)


def test_null_realtime_fields_are_preserved_and_no_basis_field_is_invented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(quotes_read, "verification_is_offline", lambda: False)
    item, _, _ = _read(
        monkeypatch, [
            _realtime(NOW, price=None, pct_change=None, volume=None, amount=None),
            _daily(),
        ],
        settings=settings_for_test("mairui"),
    )
    assert item.price is None
    assert item.change_pct is None
    assert item.volume is None
    assert item.amount is None
    assert item.data_as_of == item.t == "2026-11-21T15:00:00+08:00"
    assert "basis" not in item.model_dump()
    assert "source" not in item.model_dump()


def test_other_licence_row_is_not_used_by_owner_scope() -> None:
    conn = Mock()
    conn.execute.return_value.all.return_value = []
    assert quotes_read._daily_closes(conn, (CODE,), OWNER, NOW) == {}
    assert quotes_read._realtime_snapshots(conn, (CODE,), OWNER, NOW) == {}
    daily, realtime = [
        call.args[0].compile(dialect=postgresql.dialect())
        for call in conn.execute.call_args_list
    ]
    assert daily.params["source_licence_id_1"] == realtime.params["source_licence_id_1"] == OWNER
    assert realtime.params["source_1"] == "mairui"
    assert realtime.params["ts_1"] == realtime.params["fetched_at_1"] == NOW
    assert "market.quotes_snapshot.batch_id IS NOT NULL" in str(realtime)
    assert str(daily).startswith("SELECT ")
    assert str(realtime).startswith("SELECT ")


def test_snapshot_read_keeps_latest_visible_batch_and_only_its_revisions() -> None:
    conn = Mock()
    previous = _realtime(NOW - dt.timedelta(minutes=2), batch_id=uuid.UUID(int=2133))
    winner = _realtime(NOW - dt.timedelta(seconds=2), revision=2)
    earlier_revision = _realtime(NOW - dt.timedelta(seconds=3), revision=1)
    future = _realtime(NOW + dt.timedelta(seconds=1), batch_id=uuid.UUID(int=2134))
    no_batch = _realtime(NOW - dt.timedelta(seconds=2), batch_id=None, revision=3)
    conn.execute.return_value.all.return_value = [
        previous, earlier_revision, winner, future, no_batch,
    ]

    assert quotes_read._realtime_snapshots(conn, (CODE,), OWNER, NOW) == {CODE: winner}
