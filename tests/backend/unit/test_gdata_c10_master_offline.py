"""C10 offline acceptance with fictional exchange files and a disposable test database."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import io
import json
import os
import socket
import zipfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from xml.sax.saxutils import escape

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import Engine, create_engine, func, insert, select, text
from sqlalchemy.engine import make_url

from app.cli import master_bootstrap
from app.config_files import SecuritiesMaster
from app.db.tables import market
from app.master import offline, sync
from app.master.sources import (
    SOURCES,
    ListRow,
    Part,
    parse_sse_list,
    parse_szse_list,
    unpack_parts,
)

DAY = dt.date(2024, 1, 8)
LISTED = dt.date(2020, 1, 2)
NOW = dt.datetime(2024, 1, 8, 12, tzinfo=dt.UTC)
CFG = SecuritiesMaster(
    fetch_times=("18:00", "07:30"),
    reject_drop_pct=50,
    reject_key_missing_pct=0,
    missing_after_snapshots=2,
    vendor_stale_alert_days=3,
    field_mismatch_alert_rows=10,
    crosscheck_weekday=5,
)


def sse_json(*rows: tuple[str, str, str]) -> bytes:
    return json.dumps(
        {
            "result": [
                {
                    "STOCK_TYPE": kind,
                    "A_STOCK_CODE": code,
                    "SEC_NAME_CN": name,
                    "LIST_DATE": "20200102",
                }
                for kind, code, name in rows
            ],
        }
    ).encode()


def xlsx(*rows: tuple[str, ...]) -> bytes:
    worksheet = ['<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    worksheet.append("<sheetData>")
    for row in rows:
        cells = (f'<c t="inlineStr"><is><t>{escape(value)}</t></is></c>' for value in row)
        worksheet.append(f"<row>{''.join(cells)}</row>")
    worksheet.append("</sheetData></worksheet>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", "".join(worksheet))
    return buffer.getvalue()


def write_file(root: Path, source: str, name: str, data: bytes) -> Path:
    folder = root / source
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return path


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(*args: object, **kwargs: object) -> None:
        pytest.fail("offline master import attempted network I/O")

    monkeypatch.setattr(master_bootstrap, "http_fetcher", reject)
    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket, "create_connection", reject)


@pytest.fixture
def files(tmp_path: Path) -> Path:
    root = tmp_path / "inputs"
    write_file(
        root,
        "sse_list",
        "STOCK_TYPE=1.json",
        sse_json(("1", "606981", "虚构沪主"), ("2", "900981", "虚构沪B")),
    )
    write_file(
        root,
        "sse_list",
        "STOCK_TYPE=8.json",
        sse_json(("8", "688996", "虚构科创"), ("8", "689991", "虚构沪凭证")),
    )
    write_file(
        root,
        "szse_list",
        "1110-TABKEY=tab1.xlsx",
        xlsx(
            ("板块", "A股代码", "A股简称", "A股上市日期"),
            ("主板", "004981", "虚构 深主", "2020-01-02"),
            ("创业板", "302981", "虚构创业", "2020/1/2"),
        ),
    )
    return root


def test_public_file_formats(files: Path) -> None:
    fetch = offline.dir_fetcher(files)
    sh = fetch("sse_list")
    assert [part.url for part in sh] == [
        "offline:sse_list/STOCK_TYPE%3D1.json",
        "offline:sse_list/STOCK_TYPE%3D8.json",
    ]
    sz = fetch("szse_list")
    assert sz[0].url.endswith("?CATALOGID=1110&TABKEY=tab1")
    rows = parse_sse_list(sh) + parse_szse_list(sz)
    assert ListRow("606981", "虚构沪主", LISTED, "SH", "main", "stock") == rows[0]
    assert [(r.code, r.name, r.list_date, r.board, r.type) for r in rows] == [
        ("606981", "虚构沪主", LISTED, "main", "stock"),
        ("688996", "虚构科创", LISTED, "star", "stock"),
        ("689991", "虚构沪凭证", LISTED, "star", "cdr"),
        ("004981", "虚构深主", LISTED, "main", "stock"),
        ("302981", "虚构创业", LISTED, "chinext", "stock"),
    ]


@pytest.mark.parametrize(
    "name",
    [
        "9999-tab1.xlsx",
        "21110-tab1.xlsx",
        "1110-tab10.xlsx",
        "1110-xtab1.xlsx",
        "1110-tab1-tab3.xlsx",
    ],
)
def test_szse_filename_requires_1110_and_independent_tab1(files: Path, name: str) -> None:
    workbook = files / "szse_list" / "1110-TABKEY=tab1.xlsx"
    workbook.rename(workbook.with_name(name))
    with pytest.raises(offline.UnverifiedOfflineSourceError):
        offline.dir_fetcher(files)("szse_list")


@pytest.mark.parametrize("have_row", [False, True])
def test_tab3_is_never_fetched(files: Path, have_row: bool) -> None:
    rows = [("板块", "CDR代码", "CDR简称", "上市日期")]
    if have_row:
        rows.append(("创业板", "302982", "虚构深凭证", "2020-01-02"))
    write_file(files, "szse_list", "1110-tab3.xlsx", xlsx(*rows))
    fetch = offline.dir_fetcher(files)
    assert len(fetch("szse_list")) == 1
    (files / "szse_list" / "1110-TABKEY=tab1.xlsx").unlink()
    with pytest.raises(offline.UnverifiedOfflineSourceError):
        fetch("szse_list")


def test_beijing_missing_or_partial_is_fail_closed(files: Path) -> None:
    fetch = offline.dir_fetcher(files)
    with pytest.raises(offline.UnverifiedOfflineSourceError):
        fetch("bse_list")
    write_file(files, "bse_list", "one.json", b'{"content":[]}')
    with pytest.raises(offline.UnverifiedOfflineSourceError):
        fetch("bse_list")


def test_apply_run_offline_rejects_unverified_part_before_any_snapshot(
    files: Path, tmp_path: Path, isolated_engine: Engine
) -> None:
    workbook = offline.dir_fetcher(files)("szse_list")[0]
    unverified = Part("offline:szse_list/1110-tab3.xlsx?CATALOGID=1110&TABKEY=tab3", workbook.body)
    with isolated_engine.begin() as conn:
        run = sync.apply_run(
            conn,
            [sync.Fetched("szse_list", [workbook, unverified])],
            CFG,
            trigger="manual",
            trade_date=DAY,
            now=NOW,
            raw_root=tmp_path,
            offline=True,
        )
        assert run.status == "failed"
        assert run.snaps["szse_list"].reason == "offline_source_not_verified"
        assert conn.scalar(select(func.count()).select_from(market.master_snapshots)) == 0
        assert conn.scalar(select(func.count()).select_from(market.securities)) == 0


@pytest.fixture
def isolated_engine(pg_url: str) -> Iterator[Engine]:
    """All writes in this module are fictional fixtures inside a disposable PG database."""
    base = make_url(pg_url)
    hosted_ci = os.environ.get("GITHUB_ACTIONS") == "true" and base.port == 5432
    if base.host != "127.0.0.1" or (base.port != 55432 and not hosted_ci):
        pytest.fail("C10 requires the local isolated pytest PG service")
    name = "gdata_c10_" + uuid4().hex
    admin_url = base.set(drivername="postgresql").render_as_string(hide_password=False)
    engine = create_engine(base.set(drivername="postgresql+psycopg", database=name))
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION btree_gist"))
                conn.execute(text("CREATE SCHEMA market"))
                for table in (
                    market.securities,
                    market.master_snapshots,
                    market.master_runs,
                    market.security_name_history,
                    market.security_risk_flag_history,
                    market.security_listing_status_history,
                ):
                    table.create(conn)
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def settings_at(root: Path) -> SimpleNamespace:
    return SimpleNamespace(
        master_snapshot_path=root,
        app_env="test",
        database_url=SimpleNamespace(get_secret_value=lambda: "synthetic-test-db"),
        business=SimpleNamespace(
            securities=SimpleNamespace(master=CFG, search=SimpleNamespace(initials_max_variants=16))
        ),
    )


def test_cli_writes_verified_rows_preserves_conflicts_and_does_not_delete(
    files: Path,
    tmp_path: Path,
    isolated_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    table = market.securities
    seed = [
        ("606981.SH", "SH", "stock", "虚构旧名"),
        ("688996.SH", "SH", "etf", "虚构同键原行"),
        ("004981.SZ", "SH", "stock", "虚构后缀原行"),
        ("606982.SH", "SH", "stock", "虚构缺席原行"),
        ("929981.BJ", "BJ", "stock", "虚构北交原行"),
        ("606983.SH", "SH", "stock", "虚构重键原行"),
    ]
    with isolated_engine.begin() as conn:
        conn.execute(
            insert(table),
            [
                {
                    "code": code,
                    "exchange": ex,
                    "type": kind,
                    "name": name,
                    "listing_status": "listed",
                }
                for code, ex, kind, name in seed
            ],
        )
        before = {r.code: r for r in conn.execute(select(table))}
    write_file(
        files,
        "sse_list",
        "extra.json",
        sse_json(
            ("1", "606983", "虚构重键一"),
            ("1", "606983", "虚构重键二"),
            ("1", "004984", "虚构错市场"),
            ("1", "606985.SZ", "虚构错后缀"),
        ),
    )
    write_file(
        files,
        "sse_list",
        "suffix.json",
        b'{"result":[{"STOCK_TYPE":"1","A_STOCK_CODE":"606986.HK",'
        b'"COMPANY_CODE":"606986","LIST_DATE":"invalid"}]}',
    )
    write_file(
        files,
        "szse_list",
        "1110-tab1-extra.xlsx",
        xlsx(("板块", "A股代码", "A股简称", "A股上市日期"), ("主板", "004985.SH", "", "invalid")),
    )
    write_file(files, "index", "cons.xls", b"fictional constituent file")
    write_file(files, "index", "closeweight.xls", b"fictional weights file")
    root = tmp_path / "raw"
    monkeypatch.setattr(master_bootstrap, "get_settings", lambda: settings_at(root))
    monkeypatch.setattr(master_bootstrap, "engine_for", lambda _: isolated_engine)
    assert master_bootstrap.main(["--from-dir", str(files)]) == 0
    output = capsys.readouterr().out
    assert "bse_list\tfetch_failed\tUnverifiedOfflineSourceError" in output
    assert "status=partial" in output
    assert "unverified_codes=004981.SZ,004984.SH,004985.SH,606985.SZ,606986.HK" in output
    assert "key_conflicts=606983.SH,688996.SH" in output
    with isolated_engine.connect() as conn:
        after = {r.code: r for r in conn.execute(select(table))}
        assert set(after) == set(before) | {"689991.SH", "302981.SZ"}
        assert (after["606981.SH"].name, after["606981.SH"].list_date) == (
            "虚构沪主",
            LISTED,
        )
        for row in ("688996.SH", "004981.SZ", "606982.SH", "929981.BJ", "606983.SH"):
            assert after[row] == before[row]
        assert all(row.type != "index" for row in after.values())
        snap = conn.execute(
            select(market.master_snapshots).where(market.master_snapshots.c.source == "szse_list")
        ).one()
        assert snap.url.endswith("?CATALOGID=1110&TABKEY=tab1")
        assert unpack_parts((root / snap.raw_path).read_bytes()) == offline.dir_fetcher(files)(
            "szse_list"
        )
        assert set(sync.sources_to_retry(conn, snap.trade_date)) == set(sync.DAILY_SOURCES)


def test_offline_run_does_not_supply_absence_evidence_or_daily_drop_baseline(
    files: Path,
    tmp_path: Path,
    isolated_engine: Engine,
) -> None:
    table = market.securities
    later = NOW + dt.timedelta(days=2)
    cfg = CFG.model_copy(update={"reject_drop_pct": 0})
    one_sh = sync.Fetched(
        "sse_list",
        [Part(SOURCES["sse_list"].url, sse_json(("1", "606981", "虚构沪主")))],
    )
    with isolated_engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(
                insert(table).values(
                    code="606982.SH",
                    name="虚构缺席",
                    type="stock",
                    exchange="SH",
                    listing_status="listed",
                    last_seen_on=DAY - dt.timedelta(days=1),
                )
            )
            first = master_bootstrap.run(
                conn, settings_at(tmp_path / "raw"), now=NOW, from_dir=files
            )
            assert first.stats["missing_pending"] == first.stats["missing_set"] == 0
            online = sync.apply_run(
                conn,
                [one_sh],
                cfg,
                trigger="manual",
                trade_date=later.date(),
                now=later,
                raw_root=tmp_path / "raw",
            )
            assert online.status == "ok"
            assert online.stats["missing_set"] == 0
            assert (
                conn.scalar(select(table.c.listing_status).where(table.c.code == "606982.SH"))
                == "listed"
            )
            assert (
                conn.scalar(select(func.count()).select_from(table).where(table.c.type == "index"))
                == 0
            )
        finally:
            transaction.rollback()


def test_offline_refresh_preserves_prior_online_absence_window(
    files: Path, tmp_path: Path, isolated_engine: Engine
) -> None:
    table = market.securities
    earlier = NOW - dt.timedelta(days=3)
    later = NOW + dt.timedelta(days=1)
    last_seen = earlier.date() - dt.timedelta(days=1)
    root = tmp_path / "raw"
    one_sh = sync.Fetched(
        "sse_list", [Part(SOURCES["sse_list"].url, sse_json(("1", "606984", "虚构在列")))]
    )
    with isolated_engine.begin() as conn:
        conn.execute(
            insert(table).values(
                code="606981.SH",
                name="虚构旧名",
                type="stock",
                exchange="SH",
                listing_status="listed",
                last_seen_on=last_seen,
            )
        )
        first = sync.apply_run(
            conn,
            [one_sh],
            CFG,
            trigger="manual",
            trade_date=earlier.date(),
            now=earlier,
            raw_root=root,
        )
        assert first.stats["missing_pending"] == 1
        result = master_bootstrap.run(conn, settings_at(root), now=NOW, from_dir=files)
        assert result.stats["missing_pending"] == result.stats["missing_set"] == 0
        row = conn.execute(select(table).where(table.c.code == "606981.SH")).one()
        assert (row.name, row.last_seen_on) == ("虚构沪主", last_seen)
        second = sync.apply_run(
            conn,
            [one_sh],
            CFG,
            trigger="manual",
            trade_date=later.date(),
            now=later,
            raw_root=root,
        )
        assert second.stats["missing_set"] == 1
        row = conn.execute(select(table).where(table.c.code == "606981.SH")).one()
        assert (row.listing_status, row.missing_since) == ("missing_from_list", later.date())
        master_bootstrap.run(
            conn, settings_at(root), now=later + dt.timedelta(days=1), from_dir=files
        )
        row = conn.execute(select(table).where(table.c.code == "606981.SH")).one()
        assert (row.listing_status, row.missing_since, row.last_seen_on) == (
            "missing_from_list",
            later.date(),
            last_seen,
        )
