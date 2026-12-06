"""Exercise the registration transaction after client validation, without requiring PyArrow."""

import csv
import hashlib
from collections.abc import Iterator
from dataclasses import asdict, astuple, replace
from datetime import date
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateTable

from app.cli.tb143_register_minutes import HF_CATALOG, VerifiedBatch, main, register
from app.db.tables.market import minute_file_catalog
from app.ingest.minute_catalog import CatalogEntry
from app.marketdata.offline_minutes import MinuteReadError, file_stamp


@pytest.fixture
def catalog_url(pg_url: str) -> Iterator[str]:
    url = make_url(pg_url).set(drivername="postgresql")
    name = "tb143_catalog_" + uuid4().hex
    ident = sql.Identifier(name)
    with psycopg.connect(url.render_as_string(hide_password=False), autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        try:
            target = url.set(database=name).render_as_string(hide_password=False)
            with psycopg.connect(target) as setup:
                setup.execute("CREATE SCHEMA market")
                ddl = CreateTable(minute_file_catalog).compile(dialect=postgresql.dialect())
                setup.execute(str(ddl))
            yield target
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(ident))


def test_commit_replay_conflict_and_late_insert_rollback(
    catalog_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # File decoding is covered by the Arrow fixtures. Here the real registration
    # rechecks lightweight, stable file stamps and opens its own write transaction.
    day = date(2026, 8, 6)
    data = b"synthetic stamp fixture"
    digest = hashlib.sha256(data).hexdigest()

    def entry(symbol: str) -> CatalogEntry:
        relative = f"hf-1min/checked-v1/SH/{symbol}.{digest}.parquet"
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return CatalogEntry("hf_1min", symbol + ".SH", "1m", day, day, relative, digest,
                            1, "hf_1m", "hf-checked-v1:" + "b" * 64)

    def checked(*entries: CatalogEntry) -> VerifiedBatch:
        paths = [tmp_path / e.rel_path for e in entries]
        return VerifiedBatch(entries, {p: file_stamp(p) for p in paths})

    first = entry("689998")
    batch = checked(first)
    catalog = tmp_path / HF_CATALOG
    with catalog.open("w", encoding="utf8", newline="") as out:
        values = asdict(first)
        writer = csv.DictWriter(out, fieldnames=list(values))
        writer.writeheader()
        writer.writerow(values)
    argv = ["--source", first.source, "--catalog", HF_CATALOG, "--data-root", str(tmp_path),
            "--catalog-sha256", hashlib.sha256(catalog.read_bytes()).hexdigest()]

    # Replace only Parquet decoding. Read real pinned bytes and exercise the same
    # CLI, catalog/stamp checks, transaction, and independent database readback.
    def decode(raw: bytes, entry: CatalogEntry, day: date | None) -> dict[int, object]:
        assert raw == data
        assert entry == first
        assert day is None
        return {}

    monkeypatch.setattr("app.marketdata.offline_minutes._decode", decode)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main(argv) == 0
    assert capsys.readouterr().out.strip() == "PREVIEW candidates=1 database_checked=0"
    assert main([*argv, "--apply"]) == 1
    assert capsys.readouterr().err.strip() == "REFUSED RowReject"
    monkeypatch.setenv("DATABASE_URL", catalog_url)
    with psycopg.connect(catalog_url, autocommit=True) as reader:
        read = """SELECT source,code,kind,date_from,date_to,rel_path,sha256,row_count,
                         splice_segment,generator,registered_at FROM market.minute_file_catalog"""
        assert reader.execute(read).fetchall() == []
        assert main([*argv, "--apply"]) == 0
        assert capsys.readouterr().out.strip() == "COMMITTED candidates=1 inserted=1 skipped=0"
        saved = reader.execute(read).fetchall()
        assert len(saved) == 1
        assert saved[0][:-1] == astuple(first)
        assert saved[0][-1] is not None
        assert main([*argv, "--apply"]) == 0
        assert capsys.readouterr().out.strip() == "COMMITTED candidates=1 inserted=0 skipped=1"
        with pytest.raises(MinuteReadError, match="key_conflict"):
            register(checked(replace(first, row_count=2)), catalog_url)
        assert reader.execute(read).fetchall() == saved

        # Both candidates cross the overlap check. PG accepts the first INSERT
        # before this fixture constraint rejects the second.
        reader.execute("""ALTER TABLE market.minute_file_catalog ADD CHECK (code <> '689996.SH')""")
        second, third = entry("689997"), entry("689996")
        with pytest.raises(psycopg.errors.CheckViolation):
            register(checked(second, third), catalog_url)
        assert reader.execute(read).fetchall() == saved
        (tmp_path / first.rel_path).write_bytes(b"changed since verification")
        with pytest.raises(MinuteReadError, match="file_changed"):
            register(batch, catalog_url)
        assert reader.execute(read).fetchall() == saved
