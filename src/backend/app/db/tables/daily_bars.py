"""Durable daily-bar intents and their halt, freeze and relatch audits."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, DateTime, Table, UniqueConstraint, text

from app.db.base import (
    APP,
    day,
    integer,
    metadata,
    one_of,
    pk_uuid,
    ts,
    txt,
    user_fk,
    uuid_array,
    uuid_col,
)

outbox = Table(
    "daily_bars_outbox",
    metadata,
    pk_uuid(),
    uuid_col("pipeline_run_id", nullable=False, fk="app.pipeline_runs.id"),
    txt("idempotency_key", nullable=False),
    txt("kind", nullable=False),
    day("trade_date", nullable=False),
    user_fk(),
    integer("window_trading_days"),
    txt("batch_kind", nullable=False),
    integer("batch_seq", nullable=False),
    uuid_col("source_licence_id", nullable=False),
    uuid_col("receipt_id", nullable=False),
    txt("receipt_digest", nullable=False),
    txt("status", nullable=False),
    ts("attempted_at"),
    ts("created_at", nullable=False, default_now=True),
    ts("finished_at"),
    txt("error_code"),
    UniqueConstraint("idempotency_key"),
    UniqueConstraint("pipeline_run_id"),
    one_of("kind", ["mairui_daily_bars"]),
    one_of("batch_kind", ["daily", "backfill"]),
    one_of("status", ["pending", "running", "done", "failed", "halted"]),
    CheckConstraint(
        "window_trading_days IS NULL OR window_trading_days > 0", name="window_positive"
    ),
    CheckConstraint("batch_seq >= 0", name="batch_seq_nonnegative"),
    schema=APP,
)

halt_clear_audit = Table(
    "daily_bars_halt_clear_audit",
    metadata,
    pk_uuid(),
    txt("actor", nullable=False),
    Column(
        "cleared_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("pg_catalog.clock_timestamp()"),
    ),
    uuid_col("outbox_id", nullable=False),
    txt("approval", nullable=False),
    txt("reason", nullable=False),
    txt("old_status", nullable=False),
    txt("old_error_code"),
    integer("frozen_count", nullable=False),
    uuid_array("frozen_ids", nullable=False),
    UniqueConstraint("approval", "outbox_id"),
    schema=APP,
)

halt_clear_freeze = Table(
    "daily_bars_halt_clear_freeze",
    metadata,
    pk_uuid(),
    txt("action", nullable=False),
    txt("actor", nullable=False),
    Column(
        "at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("pg_catalog.clock_timestamp()"),
    ),
    txt("approval", nullable=False),
    uuid_col("halt_outbox_id", nullable=False),
    uuid_col("outbox_id", nullable=False),
    txt("old_status", nullable=False),
    txt("old_error_code"),
    txt("reason", nullable=False),
    one_of("action", ["frozen", "unfrozen"]),
    UniqueConstraint("approval", "outbox_id", "action"),
    schema=APP,
)

halt_relatch_audit = Table(
    "daily_bars_halt_relatch_audit",
    metadata,
    pk_uuid(),
    txt("actor", nullable=False),
    Column(
        "relatched_at",
        DateTime(timezone=True),
        nullable=False,
        server_default=text("pg_catalog.clock_timestamp()"),
    ),
    uuid_col("outbox_id", nullable=False),
    txt("approval", nullable=False),
    txt("reason", nullable=False),
    txt("old_status", nullable=False),
    txt("old_error_code"),
    UniqueConstraint("approval", "outbox_id"),
    schema=APP,
)
