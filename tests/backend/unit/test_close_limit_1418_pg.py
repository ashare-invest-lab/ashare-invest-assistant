"""Fictional close-limit evidence through the normal market API."""

import datetime as dt
import json
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
from app.aggregates.models import MarketClock
from app.cli.market_rule_seed import SOURCE, _rules
from app.db.tables.market import (
    daily_bars,
    ex_rights_events,
    master_snapshots,
    raw_payloads,
    securities,
    security_listing_status_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.db.tables.strategy import market_rule_versions
from app.ingest.adjusted_events import record_jnfh_events
from app.schemas.enums import MarketSession
from sqlalchemy import Connection, insert
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    pg_engine,  # noqa: F401
    read_three_entries,
    seed_owner,
)

DAY = dt.date(2026, 7, 3)
AS_OF = dt.datetime(2026, 12, 3, 10, tzinfo=dt.UTC)
FINAL = dt.datetime.combine(DAY, dt.time(10), dt.UTC)
STAMP = FINAL - dt.timedelta(minutes=10)

POSITIVES = [
    ("999991.SH", "main", "st", 10.5),  # old ST segment: 5%
    ("999992.SZ", "chinext", None, 8),  # 20% down
    ("999993.SH", "star", None, 12),  # 20% up
    ("999994.SZ", "main", None, 10),  # verified ordinary close
]


def seed_rule(conn: Connection, root: Path, source: str, now: dt.datetime) -> None:
    raw = (root / "config/market_rules.yaml").read_bytes()
    for day, encoded in _rules(raw).items():
        conn.execute(insert(market_rule_versions).values(
            effective_from=day, rules=json.loads(encoded), source_note=source, created_at=now,
        ))


def seed_calendar(conn: Connection) -> None:
    for offset in range(5):
        conn.execute(insert(trading_calendar).values(
            date=DAY - dt.timedelta(days=offset), is_open=True, source="reference",
            first_seen_at=STAMP, fetched_at=STAMP,
        ))


def stock(
    conn: Connection, licence: UUID, code: str, board: str, flag: str | None,
    price: float | None, case: str = "",
) -> None:
    exchange = code.rsplit(".", 1)[-1]
    source = "sse_list" if exchange == "SH" else "szse_list"
    listed = DAY - dt.timedelta(days=1 if case == "ipo" else 90)
    period = DAY if case == "relisting" else listed
    snapshot = conn.execute(insert(master_snapshots).values(
        source=source, url="https://example.invalid/listing", fetched_at=STAMP,
        trade_date=DAY, sha256=f"{int(code[:6]):064x}", parse_status="ok",
    ).returning(master_snapshots.c.id)).scalar_one()
    conn.execute(insert(securities).values(
        code=code, type="stock", name=f"虚构 {code}", exchange=exchange, board=board,
        listing_status="listed", list_date=listed, list_date_basis="listing",
        master_source="exchange", master_as_of=STAMP, risk_flag=flag,
        field_sources={"list_date": "exchange"},
    ))
    conn.execute(insert(security_listing_status_history).values(
        code=code, listing_status="listed", valid_from=period, recorded_at=STAMP,
        snapshot_id=snapshot, reason="exchange_list",
    ))
    if case != "risk_unknown":
        conn.execute(insert(security_risk_flag_history).values(
            code=code, risk_flag=flag, valid_from=period, recorded_at=STAMP, snapshot_id=snapshot,
        ))
    conn.execute(insert(daily_bars).values(
        code=code, trade_date=DAY - dt.timedelta(days=case == "wrong_day"), adj_type="none",
        source="fake" if case == "wrong_source" else "mairui",
        source_licence_id=None if case == "wrong_source" else licence, fetched_at=FINAL,
        close=price, pre_close=10 if price is not None else None, amount=0 if price is None else 1000,
        volume=0 if price is None else 100, is_suspended=case == "suspended",
    ))


@pytest.mark.parametrize(
    ("case", "expected", "verified"),
    [
        ("complete", (2, 1), None),
        ("ipo", (2, 1), None),
        ("suspended", (2, 1), None),
        ("relisting", (None, None), 4),
        ("wrong_source", (None, None), 4),
        ("wrong_day", (None, None), 4),
        ("risk_unknown", (None, None), 4),
        ("out_of_band", (None, None), 4),
        ("false_rule_source", (None, None), None),
        ("later_rule", (None, None), None),
    ],
)
def test_close_limits_through_market_get(
    pg_engine,  # noqa: F811 - pytest injects the imported fixture.
    repo_root, monkeypatch, tmp_path, case, expected, verified,
):
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        seed_rule(
            conn, repo_root, "self-asserted" if case == "false_rule_source" else SOURCE,
            AS_OF + dt.timedelta(days=1) if case == "later_rule" else AS_OF,
        )
        seed_calendar(conn)
        for code, board, flag, price in POSITIVES:
            stock(conn, licence, code, board, flag, price)
        if case not in {"complete", "false_rule_source", "later_rule"}:
            price = None if case == "suspended" else (13 if case == "out_of_band" else 11)
            stock(conn, licence, "999995.SH", "main", "st", price, case)

    out = read_three_entries(
        pg_engine, owner, monkeypatch, tmp_path, now=AS_OF,
        clock=MarketClock(trade_date=DAY, session=MarketSession.CLOSED),
    )
    assert out.basis is not None and out.basis.observed_date == DAY
    assert out.breadth is not None
    assert (out.breadth.limit_up, out.breadth.limit_down) == expected
    gaps = [p.message for p in out.gaps if p.key == "market.breadth.limit_counts"]
    if verified is not None:
        assert len(gaps) == 1 and f"已核 {verified}/5 家，缺 1 家" in gaps[0]
    elif expected[0] is not None:
        assert not gaps


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("other_licence", (2, 1)),
        ("future_announcement", (2, 1)),
        ("future_registration", (2, 1)),
        ("different_day", (2, 1)),
        ("same_licence", (None, None)),
        ("public", (None, None)),
    ],
)
def test_close_limits_consider_only_visible_ex_rights(
    pg_engine,  # noqa: F811 - pytest injects the imported fixture.
    repo_root, monkeypatch, tmp_path, case, expected,
):
    before = AS_OF - dt.timedelta(seconds=1)
    code = POSITIVES[0][0]
    with pg_engine.begin() as conn:
        owner, licence = seed_owner(conn)
        _, other_licence = seed_owner(conn)
        seed_rule(conn, repo_root, SOURCE, before)
        seed_calendar(conn)
        for stock_code, board, flag, price in POSITIVES:
            stock(conn, licence, stock_code, board, flag, price)

        if case == "public":
            conn.execute(
                insert(ex_rights_events).values(
                    code=code, ex_date=DAY, source="tdx_gbbq", snapshot_sha256="7" * 64,
                    registered_at=before, cash_per_share=1, bonus_ratio=0, rights_price=0,
                    rights_ratio=0,
                )
            )
        else:
            ex_day = DAY + dt.timedelta(days=case == "different_day")
            announced = DAY - dt.timedelta(days=1)
            if case == "future_announcement":
                announced = AS_OF.date() + dt.timedelta(days=1)
            seen = AS_OF + dt.timedelta(seconds=1) if case == "future_registration" else before
            rows = [
                {
                    "code": code, "line": "实施", "sdate": announced.isoformat(),
                    "cdate": ex_day.isoformat(), "give": "0", "change": "0", "send": "1",
                }
            ]
            raw = conn.execute(
                insert(raw_payloads)
                .values(
                    endpoint="/hscp/jnfh/{code}/", params_hash=sha256(code.encode()).hexdigest(),
                    body=rows, body_hash=sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
                    fetched_at=seen, status="200",
                )
                .returning(raw_payloads.c.id)
            ).scalar_one()
            event_licence = other_licence if case == "other_licence" else licence
            assert record_jnfh_events(
                conn, rows, code=code, licence_id=event_licence, raw_payload_id=raw,
                registered_at=seen,
            ) == 1

    out = read_three_entries(
        pg_engine, owner, monkeypatch, tmp_path, now=AS_OF,
        clock=MarketClock(trade_date=DAY, session=MarketSession.CLOSED),
    )
    assert out.basis is not None and out.basis.observed_date == DAY
    assert out.basis.eligible == 4
    assert out.breadth is not None
    assert (out.breadth.limit_up, out.breadth.limit_down) == expected
    gaps = [gap.message for gap in out.gaps if gap.key == "market.breadth.limit_counts"]
    assert gaps == (["沪深收盘涨跌停已核 3/4 家，缺 1 家。"] if expected[0] is None else [])
