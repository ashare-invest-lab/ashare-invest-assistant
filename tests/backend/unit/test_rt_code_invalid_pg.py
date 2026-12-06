"""在隔离 PostgreSQL 中用虚构数据验证 Q2 HTTP 响应落库。"""

# ruff: noqa: S101

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import socket
import ssl
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, delete, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url

from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.licences import user_data_licences
from app.db.tables.market import quotes_snapshot, securities, trading_calendar
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest.core import IngestCore
from app.ingest.runtime import get_ingest_core, set_ingest_core
from app.marketdata import realtime_collect

CODES = ("000001.SZ", "600000.SH")
QUOTE_TS = dt.datetime(2030, 6, 11, 2, tzinfo=dt.UTC)
NOW = QUOTE_TS + dt.timedelta(minutes=1)


@pytest.fixture(scope="module")
def pg_engine(repo_root: Path) -> Iterator[Engine]:
    pg_url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not pg_url:
        pytest.fail("需要 AIA_TEST_DATABASE_URL 指向隔离 PostgreSQL", pytrace=False)

    alembic = Config(cmd_opts=SimpleNamespace(x=[f"url={pg_url}"]))
    alembic.set_main_option("script_location", str(repo_root / "src" / "backend" / "migrations"))
    command.upgrade(alembic, "head")
    engine = create_engine(make_url(pg_url).set(drivername="postgresql+psycopg"))
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def live_collection(
    pg_engine: Engine, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[uuid.UUID, uuid.UUID, Settings]]:
    business = BusinessConfig.model_validate(load_yaml_dir(repo_root / "config"))
    settings = Settings.model_construct(business=business, realtime_quotes_source="mairui")
    owner, licence = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setenv("MAIRUI_MODE", "live")
    previous_core = get_ingest_core()

    # 仅在隔离测试库构造虚构用户、证书元数据、证券、自选和交易日历。
    with pg_engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=owner,
                username=f"rt_q2_{owner.hex[:16]}",
                password_hash=owner.hex,
                role="user",
                status="approved",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=licence,
                user_id=owner,
                status="active",
                ciphertext=b"\x00",
                licence_hmac=uuid.uuid4().bytes,
                seal_key_version=1,
                tier="annual",
            )
        )
        inserted_codes = conn.scalars(
            pg_insert(securities)
            .values(
                [
                    {
                        "code": code,
                        "type": "stock",
                        "name": "虚构 Q2 测试证券",
                        "exchange": code.split(".", 1)[1],
                        "listing_status": "listed",
                    }
                    for code in CODES
                ]
            )
            .on_conflict_do_nothing(index_elements=[securities.c.code])
            .returning(securities.c.code)
        ).all()
        conn.execute(
            insert(watchlist_items),
            [{"user_id": owner, "security_code": code} for code in CODES],
        )
        inserted_dates = conn.scalars(
            pg_insert(trading_calendar)
            .values(date=NOW.date(), is_open=True)
            .on_conflict_do_nothing(index_elements=[trading_calendar.c.date])
            .returning(trading_calendar.c.date)
        ).all()

    try:
        set_ingest_core(IngestCore(cfg=business.ingest.licences, engine=pg_engine))
        yield owner, licence, settings
    finally:
        set_ingest_core(previous_core)
        with pg_engine.begin() as conn:
            conn.execute(
                delete(quotes_snapshot).where(quotes_snapshot.c.source_licence_id == licence)
            )
            conn.execute(delete(watchlist_items).where(watchlist_items.c.user_id == owner))
            conn.execute(delete(user_data_licences).where(user_data_licences.c.id == licence))
            conn.execute(delete(users).where(users.c.id == owner))
            if inserted_codes:
                conn.execute(delete(securities).where(securities.c.code.in_(inserted_codes)))
            if inserted_dates:
                conn.execute(
                    delete(trading_calendar).where(trading_calendar.c.date.in_(inserted_dates))
                )


@pytest.mark.parametrize(
    ("returned_codes", "dm_values"),
    [
        pytest.param(CODES, ("000001", "600000"), id="six-digit-dm"),
        pytest.param(CODES, ("000001.SZ", "600000.SH"), id="suffixed-dm"),
        pytest.param(("600000.SH",), ("600000",), id="partial-coverage"),
    ],
)
def test_q2_response_is_written_to_owned_quotes_snapshot(
    pg_engine: Engine,
    live_collection: tuple[uuid.UUID, uuid.UUID, Settings],
    returned_codes: tuple[str, ...],
    dm_values: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner, licence, settings = live_collection
    body = [
        {
            "dm": dm,
            "t": "2030-06-11 10:00:00",
            "p": "12.34",
            "pc": "1.20",
            "cje": "123400.00",
            "v": "100",
            "tv": "5",
        }
        for dm in dm_values
    ]
    response = Mock(status=200)
    response.read.return_value = json.dumps(body).encode()
    client = Mock()
    client.getresponse.return_value = response
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
    synthetic_placeholder = uuid.uuid4().hex
    with monkeypatch.context() as wire:
        wire.setattr(socket, "getaddrinfo", Mock(return_value=addresses))
        wire.setattr(socket, "socket", Mock())
        wire.setattr(ssl, "create_default_context", Mock())
        wire.setattr(http.client, "HTTPSConnection", Mock(return_value=client))
        with pg_engine.connect() as conn:
            written = realtime_collect.collect_realtime_quotes(
                conn,
                settings,
                owner=owner,
                now=NOW,
                secret_loader=Mock(return_value=synthetic_placeholder),
                engine=pg_engine,
                stop=tmp_path / "STOP",
                halt=tmp_path / "HALT",
            )

    client.request.assert_called_once()
    method, target = client.request.call_args.args
    assert method == "GET"
    assert parse_qs(urlsplit(target).query, strict_parsing=True) == {
        "stock_codes": ["000001,600000"]
    }
    assert written == len(returned_codes)
    with pg_engine.connect() as conn:
        rows = conn.execute(
            select(quotes_snapshot)
            .where(quotes_snapshot.c.source_licence_id == licence)
            .order_by(quotes_snapshot.c.code)
        ).all()

    assert tuple(row.code for row in rows) == returned_codes
    (batch_id,) = {row.batch_id for row in rows}
    assert isinstance(batch_id, uuid.UUID)
    for row in rows:
        assert row.ts == QUOTE_TS
        assert row.fetched_at == NOW
        assert row.source == "mairui"
        assert (row.price, row.pct_change, row.amount) == (
            Decimal("12.34"),
            Decimal("1.20"),
            Decimal("123400.00"),
        )
        assert (row.volume, row.is_suspended, row.limit_up, row.limit_down) == (None,) * 4

    coverage_logs = [message for message in caplog.messages if message.startswith("实时行情代码")]
    if len(returned_codes) < len(CODES):
        assert coverage_logs == [
            f"实时行情代码部分覆盖 batch_id={batch_id} requested=2 rows=1 matched=1 "
            "dm_missing=0 dm_format=0 unmatched=0 duplicate=0 coverage=1 "
            "form_digits=1 form_suffix=0 form_prefix=0 form_other=0"
        ]
    else:
        assert coverage_logs == []
    log_text = caplog.text.replace(f"batch_id={batch_id}", "")
    for code in CODES:
        assert code.split(".", 1)[0] not in log_text
    assert str(owner) not in caplog.text
    assert synthetic_placeholder not in caplog.text
    assert json.dumps(body) not in caplog.text
