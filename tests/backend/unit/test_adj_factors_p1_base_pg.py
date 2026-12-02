"""S2-1 HFQ writer (upsert_mairui_hfq_bar) and Horizon mairui_jnfh disabled boundary on isolated PG."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars
from app.db.tables.users import users
from app.features import horizon_adjust_factors as af
from app.marketdata.daily_bars import DailyBar, upsert_mairui_hfq_bar
from sqlalchemy import insert, select

from tests.backend.unit.test_minute_bars_today import block_live_io
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CODE = "999991.SH"
BJ_CODE = "920991.BJ"
USER_A = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
USER_B = uuid.UUID("00000000-0000-4000-8000-0000000000b1")
LIC_A = uuid.UUID("00000000-0000-4000-8000-0000000000a2")
LIC_B = uuid.UUID("00000000-0000-4000-8000-0000000000b2")
D12 = dt.date(2026, 6, 12)
T10 = dt.datetime(2026, 6, 12, 10, 0, tzinfo=dt.UTC)
T11 = dt.datetime(2026, 6, 12, 11, 0, tzinfo=dt.UTC)
T12 = dt.datetime(2026, 6, 12, 12, 0, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def isolated_io(monkeypatch, tmp_path):
    block_live_io(monkeypatch, tmp_path)


def _bar(code: str, close: Decimal, day: dt.date = D12) -> DailyBar:
    return DailyBar(
        code=code, trade_date=day, adj_type="hfq",
        open=close, high=close, low=close, close=close, pre_close=close,
        volume=Decimal(100), amount=close * Decimal(100), is_suspended=False,
    )


def _seed_licences(conn) -> None:
    for uid, lid, name, hmac_val in (
        (USER_A, LIC_A, "adj_s2_p1_a", b"hmac-a"),
        (USER_B, LIC_B, "adj_s2_p1_b", b"hmac-b"),
    ):
        conn.execute(
            insert(users).values(
                id=uid, username=name, role="user", status="approved", password_hash="x",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=lid, user_id=uid, provider="mairui", ciphertext=b"x",
                seal_key_version=1, licence_hmac=hmac_val, tier="free", status="active",
            )
        )


def test_upsert_mairui_hfq_bar_same_licence_stale_future_and_cross_licence(
    isolated_pg,  # noqa: F811
):
    with isolated_pg.begin() as conn:
        _seed_licences(conn)
        conn.execute(
            insert(daily_bars).values(
                code=CODE, trade_date=D12, adj_type="none", close=Decimal(22),
                source="mairui", source_licence_id=LIC_A, fetched_at=T11,
            )
        )

        # 1. Naive timestamp refused; BJ code blocked by default latch.
        with pytest.raises(ValueError, match="timezone_required"):
            upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(44)), licence=LIC_A, seen=T11.replace(tzinfo=None))
        assert upsert_mairui_hfq_bar(conn, _bar(BJ_CODE, Decimal(44)), licence=LIC_A, seen=T11) == (None, None)

        # 2. Cross-licence write when none belongs to LIC_A is refused without writing hfq.
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(44)), licence=LIC_B, seen=T11) == (None, None)
        assert conn.scalar(select(daily_bars.c.close).where(daily_bars.c.adj_type == "hfq")) is None

        # 3. Same-licence write before none's fetched_at stores hfq but does not leak future raw close.
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(43)), licence=LIC_A, seen=T10) == (None, Decimal(43))

        # 4. Same-licence newer observation updates hfq and returns visible (raw, hfq) pair.
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(44)), licence=LIC_A, seen=T11) == (
            Decimal(22), Decimal(44),
        )

        # 5. Stale observation (seen < latest.fetched_at) refused; stored hfq close stays 44.
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(30)), licence=LIC_A, seen=T10) == (None, None)
        stored = conn.execute(
            select(daily_bars.c.close, daily_bars.c.source_licence_id, daily_bars.c.fetched_at)
            .where(daily_bars.c.code == CODE, daily_bars.c.trade_date == D12, daily_bars.c.adj_type == "hfq")
        ).one()
        assert stored == (Decimal(44), LIC_A, T11)
        assert conn.scalar(
            select(daily_bars.c.close)
            .where(daily_bars.c.code == CODE, daily_bars.c.trade_date == D12, daily_bars.c.adj_type == "none")
        ) == Decimal(22)

        # 6. Cross-licence hfq overwrite refused when no none bar exists on a different date.
        d15 = dt.date(2026, 6, 15)
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(44), d15), licence=LIC_A, seen=T11) == (
            None, Decimal(44),
        )
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(99), d15), licence=LIC_B, seen=T12) == (
            None, None,
        )
        assert conn.scalar(
            select(daily_bars.c.close)
            .where(daily_bars.c.code == CODE, daily_bars.c.trade_date == d15, daily_bars.c.adj_type == "hfq")
        ) == Decimal(44)

        # 7. Existing foreign hfq row MUST NOT be overwritten even when caller owns none bar on same day.
        d16 = dt.date(2026, 6, 16)
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(48), d16), licence=LIC_A, seen=T10) == (
            None, Decimal(48),
        )
        conn.execute(
            insert(daily_bars).values(
                code=CODE, trade_date=d16, adj_type="none", close=Decimal(13),
                source="mairui", source_licence_id=LIC_B, fetched_at=T11,
            )
        )
        before_hfq = dict(
            conn.execute(
                select(daily_bars).where(
                    daily_bars.c.code == CODE, daily_bars.c.trade_date == d16, daily_bars.c.adj_type == "hfq"
                )
            ).mappings().one()
        )
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(52), d16), licence=LIC_B, seen=T12) == (
            None, None,
        )
        after_hfq = dict(
            conn.execute(
                select(daily_bars).where(
                    daily_bars.c.code == CODE, daily_bars.c.trade_date == d16, daily_bars.c.adj_type == "hfq"
                )
            ).mappings().one()
        )
        assert after_hfq == before_hfq

        # 8. SQL ON CONFLICT WHERE guard itself blocks foreign overwrite even if pre-SELECT saw no row.
        class _RaceConn:
            def __init__(self, inner) -> None:
                self._inner, self._calls = inner, 0

            def execute(self, stmt, *args, **kwargs):
                self._calls += 1
                if self._calls == 2:
                    class _Empty:
                        def one_or_none(self):
                            return None

                    return _Empty()
                return self._inner.execute(stmt, *args, **kwargs)

        assert upsert_mairui_hfq_bar(
            _RaceConn(conn), _bar(CODE, Decimal(52), d16), licence=LIC_B, seen=T12  # type: ignore[arg-type]
        ) == (None, None)
        after_race = dict(
            conn.execute(
                select(daily_bars).where(
                    daily_bars.c.code == CODE, daily_bars.c.trade_date == d16, daily_bars.c.adj_type == "hfq"
                )
            ).mappings().one()
        )
        assert after_race == before_hfq


def test_horizon_keeps_mairui_jnfh_disabled_and_original_sources_intact() -> None:
    """1433 S2-1 boundary: without whole-package verifier, Horizon keeps mairui_jnfh disabled."""
    class _Row:
        def __init__(self, kind: str, source: str, scope: str) -> None:
            self.kind, self.source, self.scope = kind, source, scope

    assert af._legal_source(_Row("ex_rights", "tdx_gbbq", "public")) is True
    assert af._legal_source(_Row("ex_rights", "fake", "synthetic")) is True
    assert af._legal_source(_Row("ex_rights", "tdx_gbbq", "synthetic")) is False
    assert af._legal_source(_Row("ex_rights", "mairui_jnfh", "per_licence")) is False
    assert af._legal_source(_Row("ex_rights", "mairui_jnfh", "public")) is False
    assert not hasattr(af, "_register_version_at")
