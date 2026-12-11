"""S2-1 HFQ writer (upsert_mairui_hfq_bar) and the Horizon source boundary on isolated PG."""

import ast
import datetime as dt
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars
from app.db.tables.users import users
from app.features import horizon_adjust_factors as af
from app.marketdata import daily_bars as writer
from app.marketdata.daily_bars import (
    DailyBar,
    DailyBarsResult,
    SourceLicenceUpdate,
    upsert_daily_bars,
    upsert_mairui_hfq_bar,
)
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

        # 8. Same-timestamp retransmit is idempotent; same-timestamp different value conflicts (no overwrite).
        same_stats = upsert_daily_bars(
            conn, source="mairui", licence_id=LIC_A, fetched_at=T11, hfq_bar=_bar(CODE, Decimal(44))
        )
        assert same_stats.unchanged == 1 and same_stats.conflicts == 0
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(44)), licence=LIC_A, seen=T11) == (
            Decimal(22), Decimal(44),
        )
        conflict_stats = upsert_daily_bars(
            conn, source="mairui", licence_id=LIC_A, fetched_at=T11, hfq_bar=_bar(CODE, Decimal(50))
        )
        assert conflict_stats.conflicts == 1 and conflict_stats.issues == (f"daily_bar_conflict:{CODE}:{D12}",)
        assert upsert_mairui_hfq_bar(conn, _bar(CODE, Decimal(50)), licence=LIC_A, seen=T11) == (None, None)
        assert conn.scalar(
            select(daily_bars.c.close)
            .where(daily_bars.c.code == CODE, daily_bars.c.trade_date == D12, daily_bars.c.adj_type == "hfq")
        ) == Decimal(44)

        # 9. SQL ON CONFLICT WHERE guard blocks foreign/same-timestamp conflict and allows retransmit under race.
        class _RaceConn:
            def __init__(self, inner) -> None:
                self._inner, self._calls = inner, 0

            def execute(self, stmt, *args, **kwargs):
                self._calls += 1
                if self._calls == 2:
                    class _Empty:
                        def mappings(self):
                            return self

                        def one_or_none(self):
                            return None

                    return _Empty()
                return self._inner.execute(stmt, *args, **kwargs)

        assert upsert_mairui_hfq_bar(
            _RaceConn(conn), _bar(CODE, Decimal(52), d16), licence=LIC_B, seen=T12  # type: ignore[arg-type]
        ) == (None, None)
        assert upsert_mairui_hfq_bar(
            _RaceConn(conn), _bar(CODE, Decimal(44)), licence=LIC_A, seen=T11  # type: ignore[arg-type]
        ) == (Decimal(22), Decimal(44))
        assert upsert_mairui_hfq_bar(
            _RaceConn(conn), _bar(CODE, Decimal(55)), licence=LIC_A, seen=T11  # type: ignore[arg-type]
        ) == (None, None)
        after_race = dict(
            conn.execute(
                select(daily_bars).where(
                    daily_bars.c.code == CODE, daily_bars.c.trade_date == d16, daily_bars.c.adj_type == "hfq"
                )
            ).mappings().one()
        )
        assert after_race == before_hfq

        # 10. Exclusive parameter validation on upsert_daily_bars(..., hfq_bar=...).
        b1 = _bar(CODE, Decimal(44))
        for bad_kwargs, match in (
            ({"result": DailyBarsResult((b1,)), "source": "mairui", "licence_id": LIC_A, "fetched_at": T11, "hfq_bar": b1}, "exclusive"),
            ({"source": "fake", "licence_id": LIC_A, "fetched_at": T11, "hfq_bar": b1}, "exclusive"),
            ({"source": "mairui", "licence_id": LIC_A, "fetched_at": T11, "reconcile_sink": lambda _: None, "hfq_bar": b1}, "exclusive"),
            ({"source": "mairui", "licence_id": LIC_A, "fetched_at": T11, "source_licence_update": SourceLicenceUpdate((), None, False), "hfq_bar": b1}, "exclusive"),
            ({"source": "mairui", "licence_id": None, "fetched_at": T11, "hfq_bar": b1}, "licence_id"),
            ({"source": "mairui", "licence_id": LIC_A, "fetched_at": None, "hfq_bar": b1}, "timezone_required"),
        ):
            with pytest.raises(ValueError, match=match):
                upsert_daily_bars(conn, **bad_kwargs)


def test_sole_daily_bars_writer_boundary_and_horizon_disabled() -> None:
    """1614/1433: all daily_bars DML lives inside upsert_daily_bars; the Horizon sources stay as declared."""
    module = ast.parse(Path(writer.__file__).read_text(encoding="utf-8"))
    fns = {n.name: n for n in module.body if isinstance(n, ast.FunctionDef)}
    assert any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "upsert_daily_bars"
        for n in ast.walk(fns["upsert_mairui_hfq_bar"])
    )
    write_fns = {
        name
        for name, fn in fns.items()
        for n in ast.walk(fn)
        if isinstance(n, ast.Call)
        and ast.unparse(n.func) in {"pg_insert", "insert", "update", "delete"}
        and n.args
        and ast.unparse(n.args[0]) == "daily_bars"
    }
    assert write_fns == {"upsert_daily_bars"}

    class _Row:
        def __init__(self, kind: str, source: str, scope: str) -> None:
            self.kind, self.source, self.scope = kind, source, scope

    assert af._legal_source(_Row("ex_rights", "tdx_gbbq", "public")) is True
    assert af._legal_source(_Row("ex_rights", "fake", "synthetic")) is True
    assert af._legal_source(_Row("ex_rights", "tdx_gbbq", "synthetic")) is False
    # 2058 (S2-3): a per-licence Mairui JNFH event is a legal source; the registration gate
    # and every later use still require its package proof.
    assert af._legal_source(_Row("ex_rights", "mairui_jnfh", "per_licence")) is True
    assert af._legal_source(_Row("ex_rights", "mairui_jnfh", "public")) is False
    assert not hasattr(af, "_register_version_at")
