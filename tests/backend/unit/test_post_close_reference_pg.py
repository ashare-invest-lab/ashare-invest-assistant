"""Check the public /today response using only fictional observations in disposable PostgreSQL."""

import datetime as dt
import uuid

from app.aggregates import models, service
from app.db.tables.accounts import accounts
from app.db.tables.market import minute_bars, trading_calendar
from app.db.tables.research import watchlist_items
from app.ingest.minute_bars_history import expected_slots
from app.schemas.enums import MarketSession
from sqlalchemy import insert, select, update

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401
from tests.backend.unit.test_personal_minute_close_pg import (
    DAY,
    LICENCE,
    NOW,
    PUBLIC,
    USER,
    seed,
)


def test_post_close_reference_uses_only_complete_owned_grids(request):
    engine = request.getfixturevalue("isolated_pg")
    seed(engine)
    previous = [dt.date(2026, 11, n) for n in (24, 25, 26, 27, 30)]
    days = [*previous, DAY]
    with engine.begin() as conn:
        conn.execute(
            insert(trading_calendar), [{"date": d, "is_open": True} for d in previous]
        )
        conn.execute(insert(watchlist_items).values(user_id=USER, security_code=PUBLIC))
        account = conn.scalar(select(accounts.c.id).where(accounts.c.user_id == USER))
        stamp = NOW.replace(hour=18, minute=0)
        rows = []
        for day in days:
            # Mix hands and shares across dates; each day's converted units agree.
            hands = day in previous[:2]
            shares = 200 if day == DAY else 100
            rows.extend(
                {
                    "code": PUBLIC,
                    "source": "mairui",
                    "source_licence_id": LICENCE,
                    "ts": t,
                    "fetched_at": stamp,
                    "is_final": False,
                    "revision": 0,
                    "open": 10,
                    "high": 10,
                    "low": 10,
                    "close": 10,
                    "volume": shares // 100 if hands else shares,
                    "amount": 10 * shares,
                }
                for t in expected_slots(day)
            )
        conn.execute(insert(minute_bars), rows)

        def read(at):
            result = service.today(
                conn,
                USER,
                account,
                models.MarketClock(trade_date=DAY, session=MarketSession.CLOSED),
                at,
                interval_s=60,
                stale_threshold_s=120,
            )
            view = next(
                r.t_view for r in result.focus.items if r.security_code == PUBLIC
            )
            return view.model_dump(mode="json")

        def ref(at):
            return read(at).get("post_close_reference")

        result = read(stamp)
        assert result["volume_ratio"] is None
        assert result.get("post_close_reference") == {
            "source": "mairui",
            "value": "2.00",
            "as_of": expected_slots(DAY)[-1].isoformat(),
        }
        assert any(g["key"] == "t_view.volume_ratio" for g in result["gaps"])
        assert "volume_ratio_threshold" not in result
        assert ref(stamp + dt.timedelta(hours=1)) == result["post_close_reference"]
        assert ref(stamp.replace(hour=14)) is None
        later = stamp + dt.timedelta(minutes=1)
        # Latest visible partial revision in an older session invalidates the six-day grid;
        # a future repair and another licence's complete observation cannot fill that slot.
        defective = dict(rows[0], revision=1, fetched_at=later, is_final=None)
        conn.execute(
            insert(minute_bars),
            [
                defective,
                dict(
                    defective,
                    is_final=True,
                    revision=2,
                    fetched_at=later + dt.timedelta(minutes=3),
                ),
                dict(defective, is_final=True, source_licence_id=uuid.UUID(int=881)),
            ],
        )
        assert ref(later) is None
        assert ref(stamp)["value"] == "2.00"
        assert ref(later + dt.timedelta(minutes=4))["value"] == "2.00"

        # A zero-turnover minute with a known closing price remains a usable grid slot.
        with conn.begin_nested() as snapshot:
            conn.execute(
                update(minute_bars)
                .where(
                    minute_bars.c.code == PUBLIC,
                    minute_bars.c.ts == rows[1]["ts"],
                    minute_bars.c.source_licence_id == LICENCE,
                )
                .values(volume=0, amount=0, low=None, high=None, open=None)
            )
            assert ref(stamp)["value"] == "2.00"
            snapshot.rollback()

        with conn.begin_nested() as snapshot:
            conn.execute(
                minute_bars.delete().where(
                    minute_bars.c.code == PUBLIC,
                    minute_bars.c.ts == rows[-1]["ts"],
                    minute_bars.c.source_licence_id == LICENCE,
                )
            )
            assert ref(stamp) is None
            snapshot.rollback()

        with conn.begin_nested() as snapshot:
            prior_grid = expected_slots(previous[-1])
            conn.execute(
                update(minute_bars)
                .where(
                    minute_bars.c.code == PUBLIC,
                    minute_bars.c.ts.between(prior_grid[0], prior_grid[-1]),
                    minute_bars.c.source_licence_id == LICENCE,
                )
                .values(volume=0, amount=0)
            )
            assert ref(stamp) is None
            snapshot.rollback()

        # Corrupt just one day's unit evidence. The earlier observation still reads identically.
        bad_at = later + dt.timedelta(minutes=5)
        conn.execute(
            insert(minute_bars).values(
                **dict(rows[-1], revision=1, fetched_at=bad_at, volume=2)
            )
        )
        assert ref(bad_at) is None
        conn.execute(
            update(minute_bars)
            .where(
                minute_bars.c.source_licence_id == LICENCE, minute_bars.c.revision == 0
            )
            .values(is_final=True)
        )
        final = read(stamp)
        assert final["volume_ratio"] == "2.00"
        assert "post_close_reference" not in final
