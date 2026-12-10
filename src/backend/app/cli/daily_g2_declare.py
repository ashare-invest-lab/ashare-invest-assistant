"""Declare the five daily-report G2 catalog entries."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, create_engine, select
from sqlalchemy.exc import SQLAlchemyError

from app.db.tables.strategy import feature_catalog
from app.strategy.cards.feature_meta import (
    CATALOG_SPEC_FIELDS,
    FeatureMeta,
    import_metadata,
    load_metadata,
    lock_catalog_import,
)
from app.strategy.cards.preflight import feature_registry

G2_SPECS = {
    "f.debt_ratio_pit": ("F46", "ratio", "quarterly"),
    "f.ocf_to_np_ttm_pit": ("F45", "ratio", "quarterly"),
    "f.pb_pit": ("F47", "times", "daily"),
    "f.pe_ttm_pit": ("F42", "times", "daily"),
    "f.roe_ttm_pit": ("F44", "pct", "quarterly"),
}


def _read_registration(catalog_path: Path) -> tuple[list[FeatureMeta], dict[str, dict[str, Any]]]:
    catalog = catalog_path.read_text(encoding="utf-8")
    registry = feature_registry(catalog)
    missing_keys = G2_SPECS.keys() - registry.keys()
    if missing_keys:
        raise ValueError(f"daily_g2_missing_spec: {', '.join(sorted(missing_keys))}")

    definitions = {key: registry[key] for key in G2_SPECS}
    metadata = catalog_path.with_name("feature_catalog_g2_meta.yaml").read_text(encoding="utf-8")
    rows = load_metadata(metadata, catalog, definitions)
    if {row.feature_key for row in rows} != G2_SPECS.keys():
        raise ValueError("daily_g2_metadata_must_cover_exactly_five_keys")

    for row in rows:
        key = row.feature_key
        spec_ref, unit, frequency = G2_SPECS[key]
        definition = definitions[key]
        expected = {"unit": unit, "adjust": "none", "frequency": frequency, "status": "declared"}
        if row.spec_ref != spec_ref or row.dimension != "fundamental":
            raise ValueError(f"daily_g2_metadata_scope_mismatch: {key}")
        for field, value in expected.items():
            if definition.get(field) != value:
                raise ValueError(f"daily_g2_spec_mismatch: {key} ({field})")
        for field, field_type in (("source", dict), ("derivation", str), ("pit_rule", dict)):
            content = definition.get(field)
            if not isinstance(content, field_type) or not content:
                raise ValueError(f"daily_g2_invalid_spec_field: {key} ({field})")
    return rows, definitions


def _register(
    conn: Connection, rows: list[FeatureMeta], definitions: dict[str, dict[str, Any]]
) -> None:
    lock_catalog_import(conn)
    for row in rows:
        definition = definitions[row.feature_key]
        statement = (
            select(
                *(
                    feature_catalog.c[field].is_distinct_from(definition[field]).label(field)
                    for field in (*CATALOG_SPEC_FIELDS, "status")
                )
            )
            .where(feature_catalog.c.feature_key == row.feature_key)
            .with_for_update()
        )
        existing = conn.execute(statement).mappings().one_or_none()
        if existing is not None:
            conflicts = [field for field, differs in existing.items() if differs]
            if conflicts:
                raise ValueError(
                    f"daily_g2_catalog_conflict: {row.feature_key} ({', '.join(conflicts)})"
                )
    import_metadata(conn, rows, definitions)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog",
        type=Path,
        required=True,
        help="Path to feature_spec.md beside feature_catalog_g2_meta.yaml",
    )
    parser.add_argument("--apply", action="store_true", help="Apply using DATABASE_URL")
    args = parser.parse_args(argv)
    try:
        rows, definitions = _read_registration(args.catalog)
        if args.apply:
            dsn = os.environ.get("DATABASE_URL")
            if not dsn:
                parser.error("--apply requires DATABASE_URL environment")
            engine = create_engine(dsn)
            try:
                with engine.begin() as conn:
                    _register(conn, rows, definitions)
            finally:
                engine.dispose()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except SQLAlchemyError as exc:
        parser.exit(1, f"daily_g2_database_error: {type(exc).__name__}\n")

    action = "registered" if args.apply else "validated (dry-run)"
    print(f"daily G2: {action} {len(rows)} declared entries")
    return 0
