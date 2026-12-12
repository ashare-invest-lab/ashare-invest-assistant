"""Synthetic owner-scoped transaction receipts on disposable PostgreSQL."""

import base64
import datetime as dt
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.api.v1.security_fund_flows import (
    FlowsQuery,
    FlowsResponse,
    OwnedFundFlowsReader,
)
from app.db.tables.market import daily_bars, raw_payloads, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import daily_reports
from app.db.tables.research import watchlist_items
from app.ingest import fund_flow_raw as raw
from app.marketdata.daily_finality import BEIJING
from app.marketdata.owned_fund_flows import Flow
from app.reports import fund_flow_observation, service
from app.reports.fund_flow_observation import report_flow
from app.reports.models import ArchivedReport
from sqlalchemy import delete, insert, select, update

from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    pg_engine as pg_engine,  # noqa: PLC0414 - pytest fixture
)
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    seed_owner,
    seed_security,
)

CODE = "999991.SH"
DAYS = [dt.date(2025, 9, 1) + dt.timedelta(days=i) for i in range(22)]
DAY, NEXT = DAYS[-2:]


def at(day, h=17, m=30):
    return dt.datetime.combine(day, dt.time(h, m), BEIJING)


def row(day, value=4):
    return {
        "t": str(day),
        "dm": CODE,
        "zmbtdcje": value,
        "zmstdcje": 1,
        "zmbddcje": 2,
        "zmsddcje": 1,
        "zmbzdcje": 2,
        "zmszdcje": 3,
        "zmbxdcje": 1,
        "zmsxdcje": 1,
        "main_20d_net": 999,
    }


def receipt(conn, pair, days, when, *, rows=None, corrupt=False, finish=None):
    owner, licence = pair
    identity = raw._identity(owner, licence, CODE, days[0], days[-1])
    key = raw._key(identity)
    request = uuid4()
    start = when - dt.timedelta(seconds=1)
    conn.execute(
        insert(ingest_request_log).values(
            id=request,
            requested_at=start,
            finished_at=finish or when,
            requester=raw.KIND,
            licence_id=licence,
            priority="P2",
            dataset=raw.DATASET,
            endpoint_key=raw.KEY,
            symbols_count=1,
            dedup_key=key,
            status="done",
            http_status=200,
        )
    )
    body = json.dumps(rows if rows is not None else [row(d) for d in days]).encode()
    conn.execute(
        insert(raw_payloads).values(
            id=uuid4(),
            endpoint=raw.ENDPOINT,
            params_hash=key,
            request_id=request,
            status="ok",
            fetched_at=when,
            pinned=True,
            body_hash="0" * 64 if corrupt else hashlib.sha256(body).hexdigest(),
            body={
                "request": identity,
                "requested_at": start.isoformat(),
                "content_base64": base64.b64encode(body).decode(),
            },
        )
    )


@pytest.fixture
def pool(pg_engine):
    with pg_engine.begin() as conn:
        pair = seed_owner(conn)
        seed_security(conn, CODE, "stock")
        conn.execute(update(securities).values(master_as_of=at(DAY)))
        conn.execute(
            insert(trading_calendar), [{"date": d, "is_open": True} for d in DAYS]
        )
        conn.execute(
            insert(daily_bars),
            [
                {
                    "trade_date": d,
                    "code": CODE,
                    "adj_type": "none",
                    "source": "mairui",
                    "source_licence_id": pair[1],
                    "fetched_at": at(d, 17, 10),
                    "volume": 1,
                    "amount": 128,
                    "is_suspended": False,
                    "open": 1,
                    "high": 1,
                    "low": 1,
                    "close": 1,
                }
                for d in DAYS
            ],
        )
    return pair


def read(engine, owner, start=DAY, end=DAY):
    content = OwnedFundFlowsReader(engine).read(
        owner, CODE, FlowsQuery(None, start, end)
    )
    return FlowsResponse.model_validate(content)


def test_display_identity_finality_and_conflict(pg_engine, pool):
    # 会让它失败的错误实现：混用别人的原包、同日异值取末条、盘中错误计算占比。
    owner, _ = pool
    with pg_engine.begin() as conn:
        other = seed_owner(conn)
        receipt(conn, other, [DAY], at(DAY))
        receipt(conn, pool, [DAY], at(DAY), corrupt=True)
    assert not read(pg_engine, owner).items
    with pg_engine.begin() as conn:
        receipt(conn, pool, [DAY], at(DAY, 15, 39), rows=[row(DAY, 1)])
    view = read(pg_engine, owner)
    assert view.data_status == "partial" and not view.items[0].is_final
    assert view.items[0].main_net_pct is None
    with pg_engine.begin() as conn:
        receipt(conn, pool, [DAY], at(DAY, 15, 40))
        receipt(conn, pool, [DAY], at(DAY))
    (item,) = read(pg_engine, owner).items
    assert item.is_final and item.main_net == "4" and item.main_net_pct == "3.13"
    assert (item.super_large_net, item.large_net, item.medium_net, item.small_net) == (
        "3",
        "1",
        "-1",
        "0",
    )
    with pg_engine.begin() as conn:
        receipt(conn, pool, [DAY], at(NEXT), rows=[row(DAY, 5)])
    view = read(pg_engine, owner)
    assert not view.items and "冲突" in view.gaps[0].message


def test_display_halt_duplicates_and_unproved_denominator(pg_engine, pool):
    with pg_engine.begin() as conn:
        half = row(DAYS[1])
        del half["zmbzdcje"]
        receipt(
            conn,
            pool,
            DAYS[:5],
            at(DAY),
            rows=[
                row(DAYS[0]),
                row(DAYS[0]),
                half,
                row(DAYS[2]),
                row(DAYS[3]),
                row(DAYS[4], 200),
            ],
        )
        for d, values in [
            (DAYS[2], {"is_suspended": True, "volume": None}),
            (DAYS[3], {"fetched_at": at(DAYS[3], 17, 9)}),
        ]:
            conn.execute(
                update(daily_bars).where(daily_bars.c.trade_date == d).values(**values)
            )
    data = read(pg_engine, pool[0], DAYS[0], DAYS[5])
    assert data.data_status == "partial"
    assert [r.trade_date for r in data.items] == [str(DAYS[i]) for i in (1, 3, 4)]
    assert data.items[0].medium_net is None and data.items[1].amount is None
    assert all(item.main_net_pct is None for item in data.items)


@pytest.mark.parametrize("late", [False, True])
def test_maturity_and_receipt_cutoffs(pg_engine, pool, late):
    # 会让它失败的错误实现：把盘后展示当成复盘可用，或者在实际收到之前提前披露。
    with pg_engine.begin() as conn:
        receipt(conn, pool, DAYS[:20], at(DAYS[19]))
        when = at(NEXT, 10, 0) if late else at(DAY, 15, 45)
        receipt(conn, pool, [DAY], when, rows=[row(DAY, 8)])
        value, _, basis = report_flow(conn, pool[0], CODE, DAY, at(NEXT))
        assert (
            value == "80"
            and basis["start"] == str(DAYS[0])
            and basis["end"] == str(DAYS[19])
        )
        assert basis["traded_days_missing_flow"] == 0
        due = at(NEXT, 9, 30)
        assert (
            report_flow(conn, pool[0], CODE, NEXT, due - dt.timedelta(microseconds=1))[
                0
            ]
            == "80"
        )
        if late:
            assert report_flow(conn, pool[0], CODE, NEXT, due)[0] is None
        value, stamp, basis = report_flow(conn, pool[0], CODE, NEXT, max(due, when))
        assert value == "84" and stamp == max(due, when) and basis["end"] == str(DAY)
        receipt(conn, pool, [DAY], at(NEXT, 11, 0))
        assert (
            report_flow(conn, pool[0], CODE, NEXT, at(NEXT))[2]["issue"]
            == "fund_flow_conflict"
        )


def test_early_bar_revision_is_visible_only_at_receipt(pg_engine, pool):
    # 会让它失败的错误实现：直读早到原行，或将晚到同证修订提前用于展示和日报。
    from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
    from app.marketdata.owned_fund_flows import load

    owner, licence = pool
    day = DAYS[19]
    confirmed = at(DAY, 10, 0)
    before = confirmed - dt.timedelta(microseconds=1)
    with pg_engine.begin() as conn:
        receipt(conn, pool, DAYS[:20], at(day))
        conn.execute(
            update(daily_bars)
            .where(daily_bars.c.trade_date == day)
            .values(fetched_at=at(day, 17, 9))
        )
        revised = DailyBar(CODE, day, "none", *(Decimal(1) for _ in range(6)), Decimal(200), False)
        result = upsert_daily_bars(
            conn, DailyBarsResult(bars=(revised,)), source="mairui",
            licence_id=licence, fetched_at=confirmed,
        )
        assert result.final_revised == 1
        assert day not in load(conn, owner, licence, CODE, [day], before)[1]
        assert day not in load(conn, owner, uuid4(), CODE, [day], confirmed)[1]
        for cutoff, count in ((before, 19), (confirmed, 20)):
            observed = fund_flow_observation.observe(conn, owner, CODE, day, cutoff)
            value, stamp, basis = report_flow(conn, owner, CODE, DAY, cutoff)
            assert observed.complete_valid_days == basis["complete_valid_days"] == count
            assert value == str(count * 4)
        assert stamp == confirmed
        assert load(conn, owner, licence, CODE, [day], confirmed)[1][day].amount == 200
    (item,) = read(pg_engine, owner, day, day).items
    assert item.amount == "200.0000" and item.main_net_pct == "2.00"


def test_zero_missing_and_minimum_coverage(pg_engine, pool):
    with pg_engine.begin() as conn:

        def read_value():
            return report_flow(conn, pool[0], CODE, DAY, at(DAY))

        receipt(conn, pool, DAYS[:15], at(DAYS[19]))
        assert read_value()[2]["traded_days_missing_flow"] == 5
        conn.execute(
            update(daily_bars)
            .where(daily_bars.c.trade_date >= DAYS[15])
            .values(
                is_suspended=True,
                volume=None,
            )
        )
        assert read_value()[0] == "60"
        conn.execute(
            update(daily_bars)
            .where(daily_bars.c.trade_date == DAYS[14])
            .values(volume=0)
        )
        assert read_value()[0] is None and read_value()[2]["complete_valid_days"] == 14
        conn.execute(delete(trading_calendar).where(trading_calendar.c.date == DAYS[4]))
        assert read_value()[2]["issue"] == "fund_flow_window_incomplete"
        assert report_flow(conn, uuid4(), CODE, DAY, at(DAY))[0] is None


def test_freeze_report_and_preserve_legacy_body(pg_engine, pool):
    from app.db.tables.market import feature_bars_daily
    from app.strategy.cards.preflight import feature_registry

    registry = feature_registry(
        (
            Path(__file__).resolve().parents[3] / "docs/strategies/feature_spec.md"
        ).read_text()
    )
    registered = registry["f.main_net_20d"]
    assert registered["status"] == "declared" and registered["unit"] == "pending"
    with pg_engine.begin() as conn:
        owner = pool[0]
        conn.execute(insert(watchlist_items).values(user_id=owner, security_code=CODE))

        def build():
            rid = service.build(conn, owner, DAY, at(DAY))
            return conn.execute(
                select(daily_reports).where(daily_reports.c.id == rid)
            ).one()

        previous = build()
        receipt(conn, pool, DAYS[:20], at(DAYS[19]))
        current = build()
        assert current.summary["fund_flow"][CODE]["complete_valid_days"] == 20
        assert previous.summary["input_hash"] != current.summary["input_hash"]
        assert build().id == current.id
        assert "fund_flow" not in current.body
        assert conn.scalar(select(feature_bars_daily.c.code)) is None
        ArchivedReport.model_validate_json(json.dumps(previous.body))
        (proof,) = [e for e in current.body["evidence"] if e["key"] == "f.main_net_20d"]
        assert proof["value"] == "80"
        assert any(
            "source_verification_pending" in g["message"] for g in current.body["gaps"]
        )


def test_protection_and_fields(pg_engine, pool, monkeypatch):
    grant = raw.Scope(*pool, uuid4(), DAY, DAY, at(DAY, 9), at(NEXT), (CODE,), 1)
    monkeypatch.setattr(raw, "scope", lambda: grant)
    call = Mock(side_effect=AssertionError("unexpected wire"))
    monkeypatch.setattr(raw.egress, "mairui_get", call)
    for stamp in (at(DAY, 17, 10), at(DAY, 17, 45) - dt.timedelta(microseconds=1)):
        with pytest.raises(raw.FundFlowError, match="protected"):
            raw.fetch_fund_flow(pg_engine, None, CODE, lambda stamp=stamp: stamp)
    raw._check_wire(pg_engine, at(DAY, 17, 45))

    def pause():
        raise raw.egress.EgressDenied("shared_pause")

    monkeypatch.setattr(raw.egress, "check_operator_pause", pause)
    with pytest.raises(raw.egress.EgressDenied):
        raw.fetch_fund_flow(pg_engine, None, CODE, lambda: at(DAY))
    call.assert_not_called()
    assert raw._window((DAY,), DAY, DAY)
    for n in (250, 251):
        days = tuple(DAY + dt.timedelta(days=i) for i in range(n))
        assert raw._window(days, days[0], days[-1]) is (n == 250)
    for field in ("zmbzdcje", "zmszdcje", "zmbxdcje", "zmsxdcje"):
        for invalid in ("NaN", "Infinity", "invalid"):
            assert not raw._matches([row(DAY) | {field: invalid}], CODE, (DAY,))


def test_late_transport_and_calendar_hole(pg_engine, pool):
    # 会让它失败的错误实现：只核原包采集时刻，忽略请求结束时刻或闭市日历洞。
    with pg_engine.begin() as conn:
        receipt(conn, pool, DAYS[:19], at(DAYS[18]))
        receipt(conn, pool, [DAYS[19]], at(DAYS[19]), finish=at(DAY, 17, 31))
        assert report_flow(conn, pool[0], CODE, DAY, at(DAY, 18))[2]["missing"] == [
            str(DAYS[19])
        ]
        conn.execute(delete(trading_calendar).where(trading_calendar.c.date == DAYS[4]))
        assert (
            report_flow(conn, pool[0], CODE, NEXT, at(NEXT))[2]["issue"]
            == "fund_flow_calendar_gap"
        )
    assert not read(pg_engine, uuid4()).items
    with pg_engine.begin() as conn:
        conn.execute(update(securities).values(type="index"))
    assert not read(pg_engine, pool[0]).items


def test_ready_rechecks_pause_and_window(pg_engine, pool, monkeypatch):
    # 会让它失败的错误实现：只在等待共享出口前检查时钟或暂停。
    grant = raw.Scope(*pool, uuid4(), DAY, DAY, at(DAY, 9), at(NEXT), (CODE,), 1)
    monkeypatch.setattr(raw, "scope", lambda: grant)
    call = Mock(side_effect=AssertionError("unexpected wire"))
    monkeypatch.setattr(raw.egress, "mairui_get", call)
    check = Mock(side_effect=[None, raw.egress.EgressDenied("shared_pause")])
    monkeypatch.setattr(raw.egress, "check_operator_pause", check)
    with pytest.raises(raw.egress.EgressDenied):
        raw.fetch_fund_flow(pg_engine, None, CODE, lambda: at(DAY, 16))
    assert check.call_count == 2
    monkeypatch.setattr(raw.egress, "check_operator_pause", lambda: None)
    stamps = iter([at(DAY, 16)] * 3 + [at(DAY, 17, 10)])
    with pytest.raises(raw.FundFlowError, match="protected"):
        raw.fetch_fund_flow(pg_engine, None, CODE, lambda: next(stamps))
    call.assert_not_called()
    with pg_engine.connect() as conn:
        assert conn.scalar(select(ingest_request_log.c.id)) is None


def test_closed_range_and_missing_primary_field(pg_engine, pool, monkeypatch):
    incomplete = row(DAY)
    del incomplete["zmsddcje"]
    assert not raw._matches([incomplete], CODE, (DAY,))
    with pg_engine.begin() as conn:
        conn.execute(
            update(trading_calendar)
            .where(trading_calendar.c.date == DAY)
            .values(is_open=False)
        )
    assert not read(pg_engine, pool[0]).items
    grant = raw.Scope(*pool, uuid4(), DAY, DAY, at(DAY, 9), at(NEXT), (CODE,), 1)
    monkeypatch.setattr(raw, "scope", lambda: grant)
    call = Mock(side_effect=AssertionError("unexpected wire"))
    monkeypatch.setattr(raw.egress, "mairui_get", call)
    with pytest.raises(raw.FundFlowError, match="window_invalid"):
        raw.fetch_fund_flow(pg_engine, None, CODE, lambda: at(DAY))
    call.assert_not_called()


def test_bounded_decimal_rejects_extreme_exponents_and_isolates_bands():
    # 会让它失败的错误实现：只判 is_finite() 放行 1e999999/-1e999999/1e-999999，
    # 或主力净额经过 nets 一起计算导致中/小单异常抛 decimal.Overflow。
    extremes = (
        "1e999999",
        "-1e999999",
        "1e1000000",
        "-1e1000000",
        "1e-999999",
        "-1e-999999",
        "0e999999",
        "0e-999999",
        "1e17",
        "-1e17",
        "1e-5",
        "-1e-5",
        "1.12345",
        "1e9999999999999999999",
        10**17,
        -(10**17),
        True,
        False,
        "",
        "9" * 41,
        "NaN",
        "Infinity",
        Decimal("1e1000000"),
        Decimal("-1e-999999"),
        Decimal("NaN"),
        {},
    )
    for bad in extremes:
        assert raw.parse_bounded_decimal(bad) is None
    for field in (*raw.PRIMARY_AMOUNT_KEYS, *raw.OPTIONAL_AMOUNT_KEYS):
        for bad in ("1e1000000", "-1e999999", "1e-999999", "-1e-999999", "1e17", "1e-5"):
            assert not raw._matches([row(DAY) | {field: bad}], CODE, (DAY,))
        assert raw._matches([row(DAY) | {field: None}], CODE, (DAY,))

    for ok, expected in (
        (0, "0"),
        ("0.0000", "0"),
        ("-1.25", "-1.25"),
        ("0.0001", "0.0001"),
        ("-0.0001", "-0.0001"),
        ("12345678901234567.0001", "12345678901234567.0001"),
    ):
        parsed = raw.parse_bounded_decimal(ok)
        assert parsed is not None
        text = raw.format_bounded(parsed)
        assert text == expected and "e" not in text.lower()
        assert raw._matches([row(DAY) | {"zmbtdcje": ok}], CODE, (DAY,))

    assert raw.safe_sub(Decimal(4), Decimal(1)) == Decimal(3)
    assert raw.safe_sub(Decimal("1e1000000"), Decimal(1)) is None
    assert raw.safe_add(Decimal("9e18"), Decimal("9e18")) is None
    assert raw.safe_main_net_pct(Decimal(4), Decimal(0)) is None
    assert raw.safe_main_net_pct(Decimal("1e18"), Decimal("0.0001")) is None

    # Direct Flow construction with extreme Decimal on optional band must not break main/display.
    opt_flow = Flow(
        at(DAY),
        True,
        (
            Decimal(4),
            Decimal(1),
            Decimal(2),
            Decimal(1),
            Decimal("1e1000000"),
            Decimal(3),
            Decimal(1),
            Decimal(1),
        ),
        "sha",
    )
    assert opt_flow.main == Decimal(4)
    assert opt_flow.nets["medium_net"] is None
    opt_disp = opt_flow.display(DAY, Decimal(128))
    assert opt_disp["main_net"] == "4" and opt_disp["medium_net"] is None
    assert opt_disp["main_net_pct"] is None

    # Direct Flow construction with extreme Decimal on primary band degrades main_net cleanly to None.
    pri_flow = Flow(
        at(DAY),
        True,
        (
            Decimal("1e1000000"),
            Decimal(1),
            Decimal(2),
            Decimal(1),
            Decimal(2),
            Decimal(3),
            Decimal(1),
            Decimal(1),
        ),
        "sha",
    )
    assert pri_flow.main is None and pri_flow.nets["super_large_net"] is None
    assert pri_flow.nets["large_net"] == Decimal(1)
    pri_disp = pri_flow.display(DAY, Decimal(128))
    assert pri_disp["main_net"] is None and pri_disp["large_net"] == "1"


@pytest.mark.parametrize(
    "extreme",
    ["1e1000000", "-1e999999", "1e-999999", "-1e-999999", None, "2"],
    ids=["pos-huge", "neg-huge", "pos-tiny", "neg-tiny", "null", "normal"],
)
def test_extreme_optional_band_isolated_in_tab_and_daily_report(pg_engine, pool, extreme):
    # 会让它失败的错误实现：中单越界科学计数拖垮个股 Tab 抛 Overflow 或令日报吞掉 summary['fund_flow']。
    from types import SimpleNamespace

    from app.auth import deps
    from app.config import Settings
    from app.main import create_app
    from fastapi.testclient import TestClient

    is_bad_text = isinstance(extreme, str) and extreme != "2"
    assert raw._matches([row(DAYS[19]) | {"zmbzdcje": extreme}], CODE, (DAYS[19],)) is (
        not is_bad_text
    )
    owner = pool[0]
    with pg_engine.begin() as conn:
        conn.execute(insert(watchlist_items).values(user_id=owner, security_code=CODE))
        rows = [row(d) for d in DAYS[:19]] + [row(DAYS[19]) | {"zmbzdcje": extreme}]
        receipt(conn, pool, DAYS[:20], at(DAYS[19]), rows=rows)

    app = create_app(Settings(app_env="test", database_url=None, redis_url=None, _env_file=None))
    app.dependency_overrides[deps.get_engine] = lambda: pg_engine
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
    with TestClient(app) as client:
        resp = client.get(
            f"/api/v1/securities/{CODE}/fund-flows",
            params={"from": str(DAYS[0]), "to": str(DAYS[19])},
        )
    assert resp.status_code == 200, resp.text
    view = FlowsResponse.model_validate(resp.json())
    assert len(view.items) == 20
    last = view.items[-1]
    assert last.main_net == "4" and last.super_large_net == "3" and last.large_net == "1"
    assert last.small_net == "0"
    if extreme == "2":
        assert last.medium_net == "-1" and last.main_net_pct == "3.13"
        assert view.data_status == "fresh"
    else:
        assert last.medium_net is None and last.main_net_pct is None

    with pg_engine.begin() as conn:
        rid = service.build(conn, owner, DAY, at(DAY))
        rep = conn.execute(select(daily_reports).where(daily_reports.c.id == rid)).one()
        assert CODE in rep.summary["fund_flow"]
        ff = rep.summary["fund_flow"][CODE]
        assert ff["complete_valid_days"] == 20 and ff["traded_days_missing_flow"] == 0
        assert ff["issue"] == "source_verification_pending"
        (proof,) = [e for e in rep.body["evidence"] if e["key"] == "f.main_net_20d"]
        assert proof["value"] == "80"
        assert service.build(conn, owner, DAY, at(DAY)) == rid
        ArchivedReport.model_validate(rep.body)


@pytest.mark.parametrize(
    "extreme",
    ["1e1000000", "-1e999999", "1e-999999", "-1e-999999", None],
    ids=["pos-huge", "neg-huge", "pos-tiny", "neg-tiny", "null"],
)
def test_extreme_primary_band_degrades_to_missing_preserving_report_summary(
    pg_engine, pool, extreme
):
    # 会让它失败的错误实现：主档越界在 report_flow 抛错并由 dimensions 兜底吞掉 summary['fund_flow']。
    from types import SimpleNamespace

    from app.auth import deps
    from app.config import Settings
    from app.main import create_app
    from fastapi.testclient import TestClient

    assert raw._matches([row(DAYS[19]) | {"zmbtdcje": extreme}], CODE, (DAYS[19],)) is (
        extreme is None
    )
    owner = pool[0]
    with pg_engine.begin() as conn:
        conn.execute(insert(watchlist_items).values(user_id=owner, security_code=CODE))
        rows = [row(d) for d in DAYS[:19]] + [row(DAYS[19]) | {"zmbtdcje": extreme}]
        receipt(conn, pool, DAYS[:20], at(DAYS[19]), rows=rows)

    app = create_app(Settings(app_env="test", database_url=None, redis_url=None, _env_file=None))
    app.dependency_overrides[deps.get_engine] = lambda: pg_engine
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
    with TestClient(app) as client:
        resp = client.get(
            f"/api/v1/securities/{CODE}/fund-flows",
            params={"from": str(DAYS[0]), "to": str(DAYS[19])},
        )
    assert resp.status_code == 200, resp.text
    view = FlowsResponse.model_validate(resp.json())
    assert view.data_status == "partial" and len(view.items) == 20
    last = view.items[-1]
    assert last.super_large_net is None and last.main_net is None
    assert last.large_net == "1" and last.medium_net == "-1" and last.small_net == "0"
    assert last.main_net_pct is None

    with pg_engine.begin() as conn:
        rid = service.build(conn, owner, DAY, at(DAY))
        rep = conn.execute(select(daily_reports).where(daily_reports.c.id == rid)).one()
        assert CODE in rep.summary["fund_flow"]
        ff = rep.summary["fund_flow"][CODE]
        assert ff["complete_valid_days"] == 19 and ff["traded_days_missing_flow"] == 1
        assert ff["missing"] == [str(DAYS[19])] and ff["issue"] == "traded_days_missing_flow"
        (proof,) = [e for e in rep.body["evidence"] if e["key"] == "f.main_net_20d"]
        assert proof["value"] is None
        cap = next(
            d for d in rep.body["stocks"][0]["dimensions"] if d["dimension"] == "capital"
        )
        assert not any(g["reason"] == "upstream_error" for g in cap["gaps"])
        assert service.build(conn, owner, DAY, at(DAY)) == rid
        ArchivedReport.model_validate(rep.body)


def test_report_flow_sum_overflow_degrades_without_dropping_summary(
    pg_engine, pool, monkeypatch
):
    # 会让它失败的错误实现：累计 20 日净额溢出时直接抛 ArithmeticError 而丢失覆盖证据。
    with pg_engine.begin() as conn:
        owner = pool[0]
        receipt(conn, pool, DAYS[:20], at(DAYS[19]))
        monkeypatch.setattr(fund_flow_observation, "safe_add", lambda _a, _b: None)
        value, stamp, basis = report_flow(conn, owner, CODE, DAY, at(DAY))
        assert value is None and stamp is None
        assert basis["traded_days_missing_flow"] == 20
        assert basis["issue"] == "traded_days_missing_flow"
