"""Storage checks for M5/M6 against an isolated migrated PostgreSQL."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from app.db.tables.market import (
    raw_payloads,
    securities,
    security_status_daily,
    trading_calendar,
)
from app.ingest.security_status import StatusRequest
from app.ingest.security_status_store import (
    record_derived_limit_comparison,
    record_status,
)
from sqlalchemy import Engine, select, update

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg as isolated_pg  # noqa: PLC0414

CODE = "999991.SH"
CURRENT = dt.date(2026, 11, 30)
PAST = dt.date(2016, 1, 4)
CLOSED = PAST + dt.timedelta(days=1)
SEEN = dt.datetime(2026, 11, 30, 3, tzinfo=dt.UTC)


def seed(eng: Engine, code: str = CODE) -> None:
    with eng.begin() as conn:
        conn.execute(
            securities.insert().values(
                code=code,
                exchange=code.split(".")[1],
                type="stock",
                name="合成证券",
                listing_status="listed",
                list_date=dt.date(2009, 1, 1),
            )
        )
        conn.execute(
            trading_calendar.insert(),
            [
                {"date": day, "is_open": day != CLOSED}
                for day in (CURRENT, PAST, CLOSED)
            ],
        )


@pytest.mark.parametrize("code", ["999991.SH", "999991.BJ"])
@pytest.mark.parametrize("different", [False, True])
def test_vendor_limit_family_takeover_retains_first_observation(
    isolated_pg: Engine, code: str, different: bool,
):
    seed(isolated_pg, code)
    current = StatusRequest(code, "mairui")
    history = StatusRequest(code, "mairui_stopprice")
    past = {"t": PAST.isoformat(), "h": "11.00", "l": "9.00"}
    m6_today = {"t": CURRENT.isoformat(), "h": "12.00", "l": "10.00"}
    m5_today = {
        "od": "20100105",
        "up": "12.10" if different else m6_today["h"],
        "dp": "9.90" if different else m6_today["l"],
        "is": 1,
        "payload_note": "unrecognized field",
    }
    later = SEEN + dt.timedelta(minutes=1)
    stmt = select(security_status_daily).order_by(security_status_daily.c.trade_date)
    with isolated_pg.begin() as conn:
        def record(request, payload, at):
            return record_status(
                conn, request, payload, first_seen_at=at, credential="fictional-only",
            )

        assert record(history, [past, m6_today, past | {"t": CLOSED.isoformat()}], SEEN) == 2
        older, today = conn.execute(stmt).all()
        assert older.source is today.source is None
        assert (older.limit_up, older.limit_down, older.limit_source) == (
            Decimal("11.00"), Decimal("9.00"), "vendor_stopprice",
        )
        assert (today.limit_up, today.limit_down, today.limit_source) == (
            Decimal("12.00"), Decimal("10.00"), "vendor_stopprice",
        )
        assert record(history, [past], later) == 0
        assert record(current, m5_today, later) == 1
        assert record(history, [m6_today], later + dt.timedelta(seconds=1)) == 0
        assert record(current, m5_today, later + dt.timedelta(seconds=2)) == 0

        gap_rows = conn.scalars(select(raw_payloads.c.body).where(
            raw_payloads.c.status == "limit_conflict",
        )).all()
        if different:
            assert gap_rows == [{
                "trade_date": CURRENT.isoformat(), "existing_source": "vendor_stopprice",
                "incoming_source": "vendor_instrument",
                "existing": ["12.00", "10.00"], "incoming": ["12.10", "9.90"],
            }]
        else:
            assert gap_rows == []

        older, today = conn.execute(stmt).all()
        assert today.source == "mairui_instrument"
        assert today.list_date == dt.date(2010, 1, 5)
        assert today.suspend_days is today.float_shares is today.total_shares is None
        assert (today.limit_up, today.limit_down, today.limit_source) == (
            Decimal(m5_today["up"]), Decimal(m5_today["dp"]), "vendor_instrument",
        )
        assert older.first_seen_at == older.limit_first_seen_at == today.limit_first_seen_at == SEEN
        assert older.list_date is older.suspend_days is older.float_shares is older.total_shares is None
        assert conn.scalar(select(securities.c.list_date)) == dt.date(2009, 1, 1)
        m5_raw = conn.scalars(select(raw_payloads.c.body).where(
            raw_payloads.c.endpoint == "/hsstock/instrument/{code}",
        )).all()
        assert len(m5_raw) == 2
        assert all(body == {k: m5_today[k] for k in ("od", "up", "dp", "is")} for body in m5_raw)
        assert len(conn.scalars(select(raw_payloads.c.body).where(
            raw_payloads.c.endpoint == "/hsstock/stopprice/history/{code}",
        )).all()) == 3
        assert record(history, [past | {"h": "11.50"}], later) == 0
        assert conn.execute(stmt).first().limit_up == Decimal("11.00")
        assert len(conn.scalars(select(raw_payloads.c.id).where(
            raw_payloads.c.status == "limit_conflict",
        )).all()) == int(different) + 1


def test_unverified_no_limit_leaves_source_empty_and_schema_is_closed(isolated_pg: Engine):
    from sqlalchemy.exc import IntegrityError

    seed(isolated_pg)
    with isolated_pg.begin() as conn:
        assert record_status(
            conn, StatusRequest(CODE, "mairui_stopprice"),
            [{"t": PAST.isoformat(), "h": 0, "l": None}],
            first_seen_at=SEEN, credential="fixture-only",
        ) == 0
        assert record_status(
            conn, StatusRequest(CODE, "mairui"), {"od": "20100105", "up": None, "dp": 0},
            first_seen_at=SEEN, credential="fixture-only",
        ) == 1
        current = conn.execute(select(security_status_daily)).one()
        assert current.limit_up is current.limit_down is current.limit_source is None
        assert current.limit_first_seen_at is None
        for invalid in [
            {"limit_source": "unverified", "limit_first_seen_at": SEEN},
            {"limit_up": Decimal("1.00")},
            {"source": "vendor_stopprice"},
        ]:
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(security_status_daily.insert().values(
                    code=CODE, trade_date=PAST, first_seen_at=SEEN, **invalid,
                ))


def test_credential_echo_in_contract_field_is_rejected(isolated_pg: Engine):
    seed(isolated_pg)
    with isolated_pg.begin() as conn:
        with pytest.raises(ValueError, match="unusable security status receipt"):
            record_status(
                conn,
                StatusRequest(CODE, "mairui"),
                {"up": "12.00", "dp": "11.00", "is": "92099179"},
                first_seen_at=SEEN,
                credential="92099179",
            )
        assert conn.scalar(select(raw_payloads.c.id)) is None
        assert conn.scalar(select(security_status_daily.c.code)) is None


@pytest.mark.parametrize("gate", [None, "budget", "priority", "halt", "bse"])
def test_shared_egress_gate_and_single_request(isolated_pg, repo_root, tmp_path, gate):
    import uuid
    from unittest.mock import Mock

    import yaml
    from app.config_files import IngestConfig
    from app.db.tables.licences import user_data_licences
    from app.db.tables.users import users
    from app.ingest import egress
    from app.ingest.core import Call, IngestCore
    from app.ingest.daily_lists import DailyHaltError
    from app.ingest.security_status_collect import StatusEgress, collect_status
    from app.ingest.state import Priority

    seed(isolated_pg)
    owner, licence = uuid.uuid4(), uuid.uuid4()
    with isolated_pg.begin() as conn:
        conn.execute(
            users.insert().values(
                id=owner,
                username="synthetic_owner",
                password_hash="unused",
                role="user",
                status="approved",
            )
        )
        conn.execute(
            user_data_licences.insert().values(
                id=licence,
                user_id=owner,
                tier="free",
                status="active",
                ciphertext=b"",
                seal_key_version=1,
                licence_hmac=licence.bytes,
            )
        )
    config = yaml.safe_load(
        (repo_root / "config/ingest.yaml").read_text(encoding="utf-8")
    )
    core = IngestCore(IngestConfig.model_validate(config).licences, engine=isolated_pg)
    halt = tmp_path / "HALTED"
    if gate == "halt":
        halt.write_text("fixture", encoding="utf-8")
    if gate == "priority":
        from app.schemas.enums import DataLicenceStatus, DataLicenceTier

        core.upsert(
            licence,
            user_id=owner,
            tier=DataLicenceTier.FREE,
            status=DataLicenceStatus.ACTIVE,
            expires_on=None,
            now=SEEN,
        )
        core.submit(licence, Priority.P1, Call(endpoint="synthetic-routine"))
    request = StatusRequest("999991.BJ" if gate == "bse" else CODE, "mairui")
    budget = Mock(
        side_effect=egress.EgressDenied("core_denied") if gate == "budget" else None
    )
    loader = Mock(return_value="fictional-wire-value")
    wire = Mock(return_value=(200, {"od": "20100105", "up": "10.00", "dp": "8.00"}))
    with egress.single_egress(isolated_pg) as lease:
        assert lease is not None
        live = StatusEgress(
            isolated_pg,
            core,
            lease,
            owner,
            licence,
            lambda: SEEN,
            tmp_path / "STOP",
            halt,
        )
        if gate is None:
            written = collect_status(
                request,
                live,
                shared_budget_check=budget,
                credential_loader=loader,
                transport=wire,
            )
            assert written == 1
            wire.assert_called_once_with(
                request.path, loader.return_value, "", decimal=True
            )
            assert budget.call_count >= 2
        else:
            failure = DailyHaltError if gate == "bse" else egress.EgressDenied
            with pytest.raises(failure):
                collect_status(
                    request,
                    live,
                    shared_budget_check=budget,
                    credential_loader=loader,
                    transport=wire,
                )
            wire.assert_not_called()
            loader.assert_not_called()


@pytest.mark.parametrize("code", ["999991.SH", "999991.BJ"])
def test_pit_limits_and_suspended_sessions(isolated_pg: Engine, repo_root, code: str):
    import uuid

    import yaml
    from app.config_files import MarketRulesConfig
    from app.db.tables.market import daily_bars
    from app.marketdata.security_status import pc_limits, read_limit_sessions

    seed(isolated_pg, code)
    rules = MarketRulesConfig.model_validate(yaml.safe_load(
        (repo_root / "config/market_rules.yaml").read_text(encoding="utf-8"),
    ))
    pct = rules.segment_for(CURRENT).price_limit_pct
    ratio = (pct.bse if code.endswith(".BJ") else pct.main_board) / 100
    limit_up = Decimal("13.00" if code.endswith(".BJ") else "11.00")
    limit_down = Decimal("7.00" if code.endswith(".BJ") else "9.00")
    licence = uuid.uuid4()
    with isolated_pg.begin() as conn:
        # A historical row is visible on its actual receipt day.
        assert (
            record_status(
                conn,
                StatusRequest(code, "mairui_stopprice"),
                [
                    {"t": PAST.isoformat(), "h": "15.30", "l": "13.00"},
                ],
                first_seen_at=SEEN + dt.timedelta(hours=7),
                credential="fictional-only",
            )
            == 1
        )
        assert (
            record_status(
                conn,
                StatusRequest(code, "mairui"),
                {"up": str(limit_up + Decimal("0.01")), "dp": str(limit_down), "is": 1},
                first_seen_at=SEEN + dt.timedelta(hours=7),
                credential="fictional-only",
            )
            == 1
        )
        conn.execute(
            daily_bars.insert(),
            [
                {
                    "code": code,
                    "trade_date": PAST,
                    "source": "mairui",
                    "source_licence_id": licence,
                    "fetched_at": dt.datetime.combine(PAST, dt.time(10), dt.UTC),
                    "is_suspended": True,
                    "open": None,
                    "high": None,
                    "low": None,
                    "close": None,
                    "pre_close": None,
                    "volume": None,
                    "amount": None,
                },
                {
                    "code": code,
                    "trade_date": CURRENT,
                    "source": "mairui",
                    "source_licence_id": licence,
                    "fetched_at": SEEN + dt.timedelta(hours=7),
                    "is_suspended": False,
                    "open": Decimal("10.00"),
                    "high": limit_up,
                    "low": Decimal("10.00"),
                    "close": limit_up,
                    "pre_close": Decimal("10.00"),
                    "volume": 100,
                    "amount": 1500,
                },
            ],
        )
        cutoff = SEEN + dt.timedelta(hours=7)
        ratios = {CURRENT: ratio}
        earlier = read_limit_sessions(
            conn, code, [PAST, CURRENT], licence_id=licence, as_of=SEEN, daily_ratios=ratios,
        )
        assert all(row.is_limit_up_close is None for row in earlier)
        old, current = read_limit_sessions(
            conn,
            code,
            [PAST, CURRENT],
            licence_id=licence,
            as_of=cutoff,
            daily_ratios=ratios,
        )
        assert (old.valid_k, old.is_limit_up_close, old.is_limit_down_close) == (
            False,
            None,
            None,
        )
        assert (
            current.valid_k,
            current.is_limit_up_close,
            current.is_limit_down_close,
        ) == (
            True,
            True,
            False,
        )
        assert sum(row.valid_k is True for row in (old, current)) == 1
        assert pc_limits(Decimal("10.00"), ratio) == (limit_up, limit_down)
        assert pc_limits(None, ratio, cross_check=Decimal("10.00")) == (None, None)
        assert pc_limits(Decimal("10.00"), ratio, cross_check=Decimal("10.01")) == (None, None)
        assert pc_limits(Decimal("10.00"), None) == (None, None)
        (conflict,) = read_limit_sessions(
            conn, code, [CURRENT], licence_id=licence, as_of=cutoff, daily_ratios=ratios,
            reference_checks={CURRENT: Decimal("10.01")},
        )
        assert conflict.valid_k and conflict.is_limit_up_close is None
        record_derived_limit_comparison(
            conn, code=code, day=CURRENT, observed_at=cutoff,
            derived=(limit_up + Decimal("0.01"), limit_down),
        )
        assert conn.scalar(select(raw_payloads.c.id).where(
            raw_payloads.c.status == "limit_conflict",
        )) is None
        record_derived_limit_comparison(
            conn, code=code, day=CURRENT, observed_at=cutoff, derived=(limit_up, limit_down),
        )
        gap = conn.scalar(select(raw_payloads.c.body).where(raw_payloads.c.status == "limit_conflict"))
        assert gap["incoming_source"] == "derived_pc" and gap["incoming"] == [
            str(limit_up), str(limit_down),
        ]
        assert conn.scalar(select(security_status_daily.c.limit_up).where(
            security_status_daily.c.trade_date == CURRENT,
        )) == limit_up + Decimal("0.01")
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == code, daily_bars.c.trade_date == CURRENT,
        ).values(pre_close=None))
        (missing_pc,) = read_limit_sessions(
            conn, code, [CURRENT], licence_id=licence, as_of=cutoff, daily_ratios=ratios,
        )
        assert missing_pc.valid_k
        assert missing_pc.is_limit_up_close is missing_pc.is_limit_down_close is None


@pytest.mark.parametrize("older_than_seen_span", [False, True])
def test_exchange_delist_day_closes_observed_listing_span(
    isolated_pg: Engine, older_than_seen_span: bool,
):
    import json

    from app.config_files import SecuritiesMaster
    from app.db.tables.market import security_listing_status_history
    from app.marketdata.daily_bars import listed_sh_sz_codes
    from app.master import sync
    from app.master.sources import Part

    code = "999995.SH"
    config = SecuritiesMaster(
        fetch_times=("18:00", "07:30"),
        reject_drop_pct=50,
        reject_key_missing_pct=0,
        missing_after_snapshots=2,
        vendor_stale_alert_days=3,
        field_mismatch_alert_rows=10,
        crosscheck_weekday=5,
    )
    known_listed = CURRENT - dt.timedelta(days=5)
    effective_delist = (known_listed if older_than_seen_span else CURRENT) - dt.timedelta(days=2)
    with isolated_pg.begin() as conn:
        sync.apply_run(
            conn,
            [
                sync.Fetched(
                    "sse_list",
                    [
                        Part(
                            "https://example.invalid/fixture",
                            json.dumps(
                                {
                                    "result": [
                                        {
                                            "STOCK_TYPE": "1",
                                            "A_STOCK_CODE": code[:6],
                                            "SEC_NAME_CN": "合成证券",
                                            "LIST_DATE": "20090101",
                                        }
                                    ],
                                }
                            ).encode(),
                        )
                    ],
                )
            ],
            config,
            trigger="bootstrap",
            trade_date=known_listed,
            now=SEEN,
            raw_root=None,
        )
        sync.apply_run(
            conn,
            [
                sync.Fetched(
                    "sse_delist",
                    [
                        Part(
                            "https://example.invalid/fixture",
                            json.dumps(
                                {
                                    "result": [
                                        {
                                            "A_STOCK_CODE": code[:6],
                                            "COMPANY_ABBR": "合成证券",
                                            "DELIST_DATE": effective_delist.isoformat(),
                                        }
                                    ],
                                }
                            ).encode(),
                        )
                    ],
                )
            ],
            config,
            trigger="manual",
            trade_date=CURRENT,
            now=SEEN,
            raw_root=None,
        )
        history = security_listing_status_history.c
        listed, delisted = conn.execute(
            select(history.listing_status, history.valid_from, history.valid_until)
            .where(history.code == code)
            .order_by(history.valid_from)
        ).all()
        boundary = CURRENT if older_than_seen_span else effective_delist
        assert listed == ("listed", known_listed, boundary)
        assert delisted == ("delisted", boundary, None)
        assert conn.scalar(select(securities.c.delist_date).where(
            securities.c.code == code,
        )) == effective_delist
        if not older_than_seen_span:
            assert code in listed_sh_sz_codes(conn, effective_delist - dt.timedelta(days=1))
        assert code not in listed_sh_sz_codes(conn, boundary)
