"""M2 factor registration through Horizon and M7 announcement visibility (synthetic PG)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from app.db.tables.horizon import horizon_input_versions
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    daily_bars,
    ex_rights_events,
    raw_payloads,
    trading_calendar,
)
from app.db.tables.users import users
from app.features.horizon_adjust_factors import read_adjustment_factors
from app.ingest.adjusted_history import _event_dependency, _sync_factors
from app.marketdata.adjusted_history import compare_event, qfq_close
from sqlalchemy import func, insert, select, update

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CODE = "999991.SH"
OWNER = UUID(int=9101)
LICENCE = UUID(int=9102)
D12, D15 = date(2026, 6, 12), date(2026, 6, 15)


def at(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 6, day, hour, 45, tzinfo=UTC)


def _base(engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=OWNER,
                username="fictional_horizon",
                role="user",
                status="approved",
                password_hash="x",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=LICENCE,
                user_id=OWNER,
                provider="mairui",
                ciphertext=b"x",
                seal_key_version=1,
                licence_hmac=b"y",
                tier="free",
                status="active",
            )
        )
        for day in (D12, D15):
            conn.execute(insert(trading_calendar).values(date=day, is_open=True))
            conn.execute(
                insert(daily_bars).values(
                    code=CODE,
                    trade_date=day,
                    adj_type="none",
                    close=6,
                    source="mairui",
                    source_licence_id=LICENCE,
                    fetched_at=at(day.day, 8),
                )
            )
            conn.execute(
                insert(daily_bars).values(
                    code=CODE,
                    trade_date=day,
                    adj_type="hfq",
                    close=12,
                    source="mairui",
                    source_licence_id=LICENCE,
                    fetched_at=at(day.day, 8),
                )
            )
        raw = conn.execute(
            insert(raw_payloads)
            .values(
                endpoint="/hscp/jnfh/{code}/",
                params_hash="a" * 64,
                body={"synthetic": True},
                body_hash="b" * 64,
            )
            .returning(raw_payloads.c.id)
        ).scalar_one()
        conn.execute(
            insert(ex_rights_events).values(
                code=CODE,
                ex_date=D15,
                source="mairui_jnfh",
                announced_on=date(2026, 6, 16),
                source_licence_id=LICENCE,
                raw_payload_id=raw,
                snapshot_sha256="c" * 64,
                registered_at=at(15, 10),
                cash_per_share=0,
                rights_price=0,
                bonus_ratio=1,
                rights_ratio=0,
            )
        )


def _factor_count(engine) -> int:
    with engine.connect() as conn:
        return int(
            conn.scalar(
                select(func.count())
                .select_from(horizon_input_versions)
                .where(horizon_input_versions.c.kind == "adjust_factor")
            )
            or 0
        )


def test_factor_revision_and_replay(isolated_pg) -> None:  # noqa: F811
    engine = isolated_pg
    _base(engine)
    with engine.begin() as conn:
        _sync_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=at(15, 10)
        )
    assert _factor_count(engine) == 1
    with engine.begin() as conn:
        _sync_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=at(15, 11)
        )
    assert _factor_count(engine) == 1
    with engine.connect() as conn:
        bundle = read_adjustment_factors(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            code=CODE,
            dates=[D15],
            as_of=at(16),
            snapshot_sha256="c" * 64,
        )
    assert bundle.gaps == []
    assert Decimal(bundle.factors[0]["value"]) == 2
    with engine.begin() as conn:
        conn.execute(
            update(daily_bars)
            .where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date == D15,
                daily_bars.c.adj_type == "hfq",
            )
            .values(close=15)
        )
        _sync_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=at(15, 12)
        )
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                horizon_input_versions.c.payload, horizon_input_versions.c.supersedes_id
            )
            .where(
                horizon_input_versions.c.kind == "adjust_factor",
                horizon_input_versions.c.data_date == D15,
            )
            .order_by(horizon_input_versions.c.first_seen_at)
        ).all()
        bundle = read_adjustment_factors(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            code=CODE,
            dates=[D15],
            as_of=at(16),
            snapshot_sha256="c" * 64,
        )
    assert len(rows) == 2 and rows[1][1] is not None
    assert Decimal(bundle.factors[0]["value"]) == Decimal("2.5")


def test_announcement_date_hides_factor(isolated_pg) -> None:  # noqa: F811
    engine = isolated_pg
    _base(engine)
    with engine.begin() as conn:
        _sync_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=at(15, 10)
        )
    with engine.connect() as conn:
        before = read_adjustment_factors(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            code=CODE,
            dates=[D15],
            as_of=at(15, 18),
            snapshot_sha256="c" * 64,
        )
        after = read_adjustment_factors(
            conn,
            user_id=OWNER,
            licence_id=LICENCE,
            code=CODE,
            dates=[D15],
            as_of=at(16),
            snapshot_sha256="c" * 64,
        )
    assert before.gaps == ["adjust_factor_missing:2026-06-15"]
    assert after.gaps == [] and after.factors


def test_qfq_price_not_double_deducted_and_uses_visible_raw(isolated_pg) -> None:  # noqa: F811
    engine = isolated_pg
    _base(engine)
    with engine.begin() as conn:
        conn.execute(
            update(daily_bars)
            .where(daily_bars.c.code == CODE, daily_bars.c.adj_type == "none")
            .values(close=10)
        )
        conn.execute(
            update(daily_bars)
            .where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date == D12,
                daily_bars.c.adj_type == "hfq",
            )
            .values(close=18)
        )
        conn.execute(
            update(daily_bars)
            .where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date == D15,
                daily_bars.c.adj_type == "hfq",
            )
            .values(close=20)
        )
        conn.execute(
            update(ex_rights_events)
            .where(ex_rights_events.c.code == CODE)
            .values(cash_per_share=1, bonus_ratio=0)
        )
        _sync_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=at(15, 9)
        )
    with engine.connect() as conn:
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(16)) == Decimal(9)
        comparison = compare_event(conn, CODE, LICENCE, D15, at(16))
        assert [(x.implied, x.reference, x.matches) for x in comparison] == [
            (Decimal(9), Decimal(9), True)
        ]
    with engine.begin() as conn:
        conn.execute(
            update(daily_bars)
            .where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date == D12,
                daily_bars.c.adj_type == "none",
            )
            .values(close=20)
        )
        _sync_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=at(16, 18)
        )
    with engine.connect() as conn:
        assert qfq_close(conn, CODE, LICENCE, D12, D15, at(16)) == Decimal(9)


def test_compare_event_requires_the_previous_open_day(isolated_pg) -> None:  # noqa: F811
    engine = isolated_pg
    _base(engine)
    with engine.begin() as conn:
        conn.execute(
            update(ex_rights_events)
            .where(ex_rights_events.c.code == CODE)
            .values(ex_date=D15)
        )
        conn.execute(
            insert(trading_calendar).values(date=date(2026, 6, 16), is_open=True)
        )
        _sync_factors(
            conn, user_id=OWNER, licence_id=LICENCE, code=CODE, seen=at(15, 9)
        )
    with engine.connect() as conn:
        assert compare_event(conn, CODE, LICENCE, date(2026, 6, 16), at(16)) == []


def test_event_dependency_rejects_invalid_ex_date() -> None:
    with pytest.raises(ValueError, match="event ex-date"):
        _event_dependency(
            None,  # type: ignore[arg-type]
            user_id=OWNER,
            licence_id=LICENCE,
            event={
                "code": CODE,
                "snapshot_sha256": "c" * 64,
                "announced_on": date(2026, 6, 16),
                "registered_at": at(15, 10),
                "ex_date": "not-a-date",
                "cash_per_share": 0,
                "rights_price": 0,
                "bonus_ratio": 0,
                "rights_ratio": 0,
            },
        )
