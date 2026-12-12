"""Extra evidence required when freezing the terminal's daily P&L in a report."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import Connection, text


def inputs_visible(
    conn: Connection,
    owner: uuid.UUID,
    account: uuid.UUID,
    base: dt.date | None,
    day: dt.date,
    generated: dt.datetime,
    bar_cutoff: dt.datetime,
    cash_at: dt.datetime,
) -> bool:
    if base is None:
        return False
    # Terminal reads current projections. A historical report cannot reconstruct a
    # superseded snapshot or count a batch merely because its business date fits.
    return bool(
        conn.execute(
            text("""
        WITH relevant_cash AS (
          SELECT b.* FROM app.import_batches b WHERE b.account_id=:account
            AND b.kind='cash_movements' AND b.status='committed' AND b.reverted_at IS NULL
            AND b.coverage_from<=:day AND b.coverage_to>:base
        ), movements AS (
          SELECT c.*, b.user_id AS owner, b.account_id AS batch_account,b.kind AS batch_kind,
                 b.status AS batch_status,b.committed_at,b.reverted_at
          FROM app.cash_movements c LEFT JOIN app.import_batches b ON b.id=c.import_batch_id
          WHERE c.account_id=:account AND c.kind IN ('deposit','withdraw')
            AND (c.occurred_at AT TIME ZONE 'Asia/Shanghai')::date>:base
            AND (c.occurred_at AT TIME ZONE 'Asia/Shanghai')::date<=:day
        ), events AS (
          SELECT e.*, b.user_id AS owner, b.account_id AS batch_account,b.committed_at,
                 b.status AS batch_status, b.reverted_at
          FROM app.account_events e LEFT JOIN app.import_batches b ON b.id=e.import_batch_id
          WHERE e.account_id=:account AND e.occurred_on>:base AND e.occurred_on<=:day
        ), codes AS (
          SELECT i.security_code FROM app.broker_position_snapshot_items i
          JOIN app.broker_position_snapshots s ON s.id=i.snapshot_id
          JOIN app.import_batches b ON b.id=s.import_batch_id
          WHERE s.account_id=:account AND b.user_id=:owner AND b.account_id=:account
            AND b.status='committed' AND b.reverted_at IS NULL AND b.committed_at<=:generated
            AND i.quantity>0 AND (s.as_of AT TIME ZONE 'Asia/Shanghai')::date=:base
          UNION SELECT security_code FROM events WHERE kind IN ('transfer_in','transfer_out')
        )
        SELECT EXISTS(SELECT 1 FROM app.accounts WHERE id=:account AND user_id=:owner)
          AND EXISTS(SELECT 1 FROM app.user_data_licence_status v WHERE v.user_id=:owner
            AND v.status='active' AND v.deleted_at IS NULL AND v.created_at<=:bar_cutoff
            AND v.status_changed_at<=:bar_cutoff
            AND (v.paused_until IS NULL OR v.paused_until<=:bar_cutoff))
          AND (CAST(:cash_at AS timestamptz) AT TIME ZONE 'Asia/Shanghai')::date=:day
          AND NOT EXISTS(SELECT 1 FROM app.broker_position_snapshot_items i
            JOIN app.broker_position_snapshots s ON s.id=i.snapshot_id
            JOIN app.import_batches b ON b.id=s.import_batch_id WHERE s.account_id=:account
            AND b.status='committed' AND s.as_of=:cash_at AND i.quantity IS NULL)
          AND EXISTS(SELECT 1 FROM relevant_cash)
          AND NOT EXISTS(SELECT 1 FROM relevant_cash WHERE user_id IS DISTINCT FROM :owner
            OR committed_at IS NULL OR committed_at>:generated OR created_at>:generated OR
              coverage_source IS DISTINCT FROM 'declared')
          AND NOT EXISTS(SELECT 1 FROM movements WHERE owner IS DISTINCT FROM :owner
            OR batch_account IS DISTINCT FROM :account OR batch_kind IS DISTINCT FROM
              'cash_movements'
            OR batch_status IS DISTINCT FROM 'committed' OR reverted_at IS NOT NULL
            OR occurred_at>:cash_at OR occurred_at>:generated OR
              committed_at IS NULL OR committed_at>:generated)
          AND NOT EXISTS(SELECT 1 FROM movements WHERE dedup_key IS NOT NULL
            GROUP BY dedup_key HAVING count(DISTINCT(kind,amount))>1)
          AND NOT EXISTS(SELECT 1 FROM movements WHERE dedup_key IS NULL
            GROUP BY kind,amount,occurred_at HAVING count(*)>1)
          AND NOT EXISTS(SELECT 1 FROM events WHERE owner IS DISTINCT FROM :owner
            OR batch_account IS DISTINCT FROM :account OR batch_status IS DISTINCT FROM 'committed'
            OR reverted_at IS NOT NULL OR committed_at IS NULL OR committed_at>:generated)
          AND NOT EXISTS(SELECT 1 FROM events WHERE kind IN ('transfer_in','transfer_out')
            AND dedup_key IS NOT NULL GROUP BY dedup_key HAVING count(*)>1)
          AND NOT EXISTS(SELECT 1 FROM market.daily_bars d JOIN codes c ON d.code=c.security_code
            JOIN app.user_data_licence_status v ON v.id=d.source_licence_id AND v.user_id=:owner
            WHERE d.trade_date=:base AND d.source='mairui' AND d.adj_type='none'
              AND d.fetched_at>:bar_cutoff AND d.fetched_at<=:generated)
        """),
            {
                "owner": owner,
                "account": account,
                "base": base,
                "day": day,
                "generated": generated,
                "bar_cutoff": bar_cutoff,
                "cash_at": cash_at,
            },
        ).scalar_one()
    )
