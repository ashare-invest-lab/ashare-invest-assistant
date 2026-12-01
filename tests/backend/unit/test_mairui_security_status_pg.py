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
from app.ingest.security_status_store import record_status
from sqlalchemy import Engine, select

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg as isolated_pg  # noqa: PLC0414

CODE = "999991.SH"
CURRENT = dt.date(2026, 11, 30)
PAST = dt.date(2016, 1, 4)
CLOSED = PAST + dt.timedelta(days=1)
SEEN = dt.datetime(2026, 11, 30, 3, tzinfo=dt.UTC)


def seed(eng: Engine) -> None:
    with eng.begin() as conn:
        conn.execute(
            securities.insert().values(
                code=CODE,
                exchange="SH",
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


def test_m6_does_not_replace_m5_and_never_invents_historical_status(
    isolated_pg: Engine,
):
    seed(isolated_pg)
    with isolated_pg.begin() as conn:
        current = StatusRequest(CODE, "mairui")
        history = StatusRequest(CODE, "mairui_stopprice")
        assert (
            record_status(
                conn,
                history,
                [{"t": CURRENT.isoformat(), "h": "8.00", "l": "7.00"}],
                first_seen_at=SEEN,
                credential="fictional-only",
            )
            == 0
        )
        assert (
            record_status(
                conn,
                current,
                {
                    "od": "20100105",
                    "up": "15.30",
                    "dp": "13.00",
                    "is": 1,
                    "payload_note": "fixture should not enter audit",
                },
                first_seen_at=SEEN,
                credential="fictional-only",
            )
            == 1
        )
        assert (
            record_status(
                conn,
                history,
                [
                    {"t": day.isoformat(), "h": "7.00", "l": "6.00"}
                    for day in (CURRENT, PAST, CLOSED)
                ],
                first_seen_at=SEEN,
                credential="fictional-only",
            )
            == 1
        )
        assert (
            record_status(
                conn,
                history,
                [{"t": PAST.isoformat(), "h": "7.50", "l": "6.00"}],
                first_seen_at=SEEN + dt.timedelta(minutes=1),
                credential="fictional-only",
            )
            == 0
        )
        older, today = conn.execute(
            select(security_status_daily).order_by(security_status_daily.c.trade_date)
        ).all()
        assert (today.trade_date, today.source, today.limit_up) == (
            CURRENT,
            "mairui",
            Decimal("15.30"),
        )
        assert today.suspend_days is None
        assert (
            older.trade_date,
            older.source,
            older.first_seen_at,
            older.limit_up,
        ) == (
            PAST,
            "mairui_stopprice",
            SEEN,
            Decimal("7.00"),
        )
        assert (
            older.list_date
            is older.suspend_days
            is older.float_shares
            is older.total_shares
            is None
        )
        stored_date = conn.scalar(select(securities.c.list_date))
        assert stored_date == dt.date(2009, 1, 1)
        raw = conn.scalar(
            select(raw_payloads.c.body).where(raw_payloads.c.id == today.raw_payload_id)
        )
        assert raw == {"od": "20100105", "up": "15.30", "dp": "13.00", "is": 1}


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


@pytest.mark.parametrize("gate", [None, "budget", "priority", "halt"])
def test_shared_egress_gate_and_single_request(isolated_pg, repo_root, tmp_path, gate):
    import uuid
    from unittest.mock import Mock

    import yaml
    from app.config_files import IngestConfig
    from app.db.tables.licences import user_data_licences
    from app.db.tables.users import users
    from app.ingest import egress
    from app.ingest.core import Call, IngestCore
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
    request = StatusRequest(CODE, "mairui")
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
            with pytest.raises(egress.EgressDenied):
                collect_status(
                    request,
                    live,
                    shared_budget_check=budget,
                    credential_loader=loader,
                    transport=wire,
                )
            wire.assert_not_called()
            loader.assert_not_called()


def test_pit_limits_and_suspended_sessions(isolated_pg: Engine):
    import uuid

    from app.db.tables.market import daily_bars
    from app.marketdata.security_status import read_limit_sessions

    seed(isolated_pg)
    licence = uuid.uuid4()
    with isolated_pg.begin() as conn:
        # A historical row is visible on its actual receipt day.
        assert (
            record_status(
                conn,
                StatusRequest(CODE, "mairui_stopprice"),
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
                StatusRequest(CODE, "mairui"),
                {"up": "15.30", "dp": "13.00"},
                first_seen_at=SEEN + dt.timedelta(hours=7),
                credential="fictional-only",
            )
            == 1
        )
        conn.execute(
            daily_bars.insert(),
            [
                {
                    "code": CODE,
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
                    "code": CODE,
                    "trade_date": CURRENT,
                    "source": "mairui",
                    "source_licence_id": licence,
                    "fetched_at": SEEN + dt.timedelta(hours=7),
                    "is_suspended": False,
                    "open": Decimal("14.00"),
                    "high": Decimal("15.30"),
                    "low": Decimal("14.00"),
                    "close": Decimal("15.30"),
                    "pre_close": Decimal("14.00"),
                    "volume": 100,
                    "amount": 1500,
                },
            ],
        )
        cutoff = SEEN + dt.timedelta(hours=7)
        earlier = read_limit_sessions(
            conn, CODE, [PAST, CURRENT], licence_id=licence, as_of=SEEN
        )
        assert all(row.is_limit_up_close is None for row in earlier)
        old, current = read_limit_sessions(
            conn,
            CODE,
            [PAST, CURRENT],
            licence_id=licence,
            as_of=cutoff,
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


def test_exchange_delist_day_closes_observed_listing_span(isolated_pg: Engine):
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
    effective_delist = CURRENT - dt.timedelta(days=2)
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
        assert listed == ("listed", known_listed, effective_delist)
        assert delisted == ("delisted", effective_delist, None)
        assert code in listed_sh_sz_codes(conn, effective_delist - dt.timedelta(days=1))
        assert code not in listed_sh_sz_codes(conn, effective_delist)
