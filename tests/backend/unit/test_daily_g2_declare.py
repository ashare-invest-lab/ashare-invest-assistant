"""Synthetic catalog-registration checks in an isolated PostgreSQL schema."""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, delete, insert, select, update
from sqlalchemy.engine import Engine, Row, make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from app.cli.__main__ import main
from app.db.base import metadata
from app.db.tables.strategy import (
    feature_catalog,
    strategy_card_versions,
    strategy_cards,
)
from app.reports import dimensions

EXPECTED = {
    "f.debt_ratio_pit": "ratio",
    "f.ocf_to_np_ttm_pit": "ratio",
    "f.pb_pit": "times",
    "f.pe_ttm_pit": "times",
    "f.roe_ttm_pit": "pct",
}
COMMAND = "daily-g2-declare"


def test_dry_run_and_reject_catalog_unit_drift(
    repo_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = repo_root / "docs/strategies/feature_spec.md"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert main([COMMAND, "--catalog", str(source)]) == 0
    assert "validated (dry-run) 5 declared entries" in capsys.readouterr().out

    changed = tmp_path / source.name
    changed.write_text(
        source.read_text(encoding="utf-8").replace(
            "feature_key: f.pb_pit, unit: times",
            "feature_key: f.pb_pit, unit: ratio",
            1,
        ),
        encoding="utf-8",
    )
    display = "feature_catalog_g2_meta.yaml"
    (tmp_path / display).write_bytes(source.with_name(display).read_bytes())
    with pytest.raises(SystemExit, match="2"):
        main([COMMAND, "--catalog", str(changed), "--apply"])
    assert "daily_g2_spec_mismatch: f.pb_pit (unit)" in capsys.readouterr().err


@pytest.mark.integration
def test_apply_twice_preserves_existing_state_and_leaves_report_gaps(
    pg_url: str,
    repo_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dsn = make_url(pg_url).set(drivername="postgresql+psycopg")
    schema = "daily_g2_" + uuid.uuid4().hex
    engine = create_engine(dsn).execution_options(schema_translate_map={"app": schema})
    try:
        with engine.begin() as conn:
            conn.execute(CreateSchema(schema))
            metadata.create_all(
                conn,
                tables=[
                    metadata.tables["app.users"],
                    strategy_cards,
                    strategy_card_versions,
                    feature_catalog,
                ],
            )
            conn.execute(
                insert(feature_catalog),
                [
                    {"feature_key": key, "status": status, "unit": unit}
                    for key, status, unit in (
                        ("f.np_yoy_latest", "verified_doc", "pct"),
                        ("f.market_regime", "declared", "enum"),
                        ("f.main_net_20d", "declared", "pending"),
                        ("f.ind_rs20", "declared", "pct"),
                    )
                ],
            )
            card_id = conn.execute(
                insert(strategy_cards)
                .values(key="synthetic-card", title="Synthetic", source_kind="builtin")
                .returning(strategy_cards.c.id)
            ).scalar_one()
            card_version_id = conn.execute(
                insert(strategy_card_versions)
                .values(card_id=card_id, version_no=1, fields={"synthetic": True})
                .returning(strategy_card_versions.c.id)
            ).scalar_one()
            conn.execute(
                update(strategy_cards)
                .where(strategy_cards.c.id == card_id)
                .values(completeness="promoted", current_version_id=card_version_id)
            )

        def state() -> tuple[dict[str, dict[str, Any]], list[Row[Any]], list[Row[Any]]]:
            with engine.connect() as conn:
                return (
                    {
                        r["feature_key"]: dict(r)
                        for r in conn.execute(select(feature_catalog)).mappings()
                    },
                    conn.execute(select(strategy_cards)).all(),
                    conn.execute(select(strategy_card_versions)).all(),
                )

        def isolated_engine(_: str) -> Engine:
            return create_engine(dsn).execution_options(schema_translate_map={"app": schema})

        monkeypatch.setattr("app.cli.daily_g2_declare.create_engine", isolated_engine)
        monkeypatch.setenv("DATABASE_URL", "g2-test-database")
        argv = [
            COMMAND,
            "--catalog",
            str(repo_root / "docs/strategies/feature_spec.md"),
            "--apply",
        ]
        controls, cards, versions = state()
        assert "f.sw_l1" not in controls
        assert main(argv) == 0
        first = state()
        assert main(argv) == 0
        second = state()
        assert first == second  # Stable fields and timestamps across two committed transactions.
        entries = second[0]
        assert set(entries) == controls.keys() | EXPECTED.keys()
        assert ({k: entries[k] for k in controls}, *second[1:]) == (
            controls,
            cards,
            versions,
        )
        assert {k: entries[k]["unit"] for k in EXPECTED} == EXPECTED
        assert {(entries[k]["status"], entries[k]["adjust"]) for k in EXPECTED} == {
            ("declared", "none")
        }

        with engine.connect() as conn:
            day = dt.date(2026, 12, 10)
            content, evidence, _ = dimensions.collect(
                conn,
                {
                    "code": "999991.SH",
                    "day": day,
                    "cutoff": dt.datetime.combine(day, dt.time(17, 30), dimensions.BEIJING),
                    "registry": dimensions.catalog(conn),
                    "scalars": [],
                },
                "fundamental",
            )
        assert content["facts"] == []
        assert {e["key"] for e in evidence if e["value"] is None} >= EXPECTED.keys()
        gaps = {entry["key"] for entry in content["gaps"]}
        assert EXPECTED.keys() <= gaps

        with engine.begin() as conn:
            conn.execute(delete(feature_catalog).where(feature_catalog.c.feature_key == "f.pb_pit"))
            conn.execute(
                update(feature_catalog)
                .where(feature_catalog.c.feature_key == "f.roe_ttm_pit")
                .values(
                    status="verified_doc",
                    unit="ratio",
                    source={"provider": "synthetic"},
                )
            )
        before_conflict = state()
        with pytest.raises(SystemExit, match="2"):
            main(argv)
        output = capsys.readouterr()
        assert output.out.count("registered 5 declared entries") == 2
        assert "daily_g2_catalog_conflict: f.roe_ttm_pit (source, unit, status)" in output.err
        assert state() == before_conflict
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(schema, if_exists=True, cascade=True))
        engine.dispose()
