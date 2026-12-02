"""Extra evidence required when freezing the terminal's daily P&L in a report."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import Connection, text


def cash_endpoint(
    conn: Connection,
    owner: uuid.UUID,
    account: uuid.UUID,
    day: dt.date,
    generated: dt.datetime,
) -> tuple[dt.datetime | None, bool]:
    """Reject a current portfolio projection whose cash and positions have different clocks."""
    row = conn.execute(
        text("""
        WITH s AS (SELECT s.*, b.user_id, b.kind, b.committed_at, b.account_id AS batch_account,
             b.created_at AS imported, b.snapshot_as_of, b.file_findings
          FROM app.broker_position_snapshots s JOIN app.import_batches b ON b.id=s.import_batch_id
          WHERE s.account_id=:a AND b.status='committed' ORDER BY s.version_no DESC LIMIT 1),
        t AS (SELECT * FROM app.trades WHERE account_id=:a AND voided_at IS NULL
          ORDER BY trade_date DESC,traded_at DESC NULLS LAST,import_row_no DESC NULLS LAST,
                   created_at DESC LIMIT 1),
        basis AS (SELECT CASE WHEN s.cash_balance IS NOT NULL AND (t.id IS NULL OR
              (s.as_of AT TIME ZONE 'Asia/Shanghai')::date>=t.trade_date) THEN
            CASE WHEN s.user_id=:u AND s.batch_account=:a AND s.kind='positions'
              AND s.as_of<=s.created_at AND s.created_at<=:cut AND s.imported<=:cut
              AND s.as_of<=s.committed_at AND s.committed_at<=:cut
              AND (s.file_findings @> '[{"code":"IMPORT_SNAPSHOT_AS_OF_ASSUMED"}]') IS NOT TRUE
              AND (s.snapshot_as_of=s.as_of OR (s.snapshot_as_of IS NULL AND s.as_of<s.imported))
              THEN s.as_of END
          WHEN t.user_id=:u AND t.cash_balance_after IS NOT NULL AND t.created_at<=:cut
              AND t.traded_at<=:cut AND NOT EXISTS(SELECT 1 FROM app.trades x WHERE x.account_id=:a
                AND x.voided_at IS NULL AND x.trade_date=t.trade_date
                AND (x.traded_at IS NULL OR (x.id<>t.id AND x.traded_at=t.traded_at)))
              THEN t.traded_at END AS stamp,
            CASE WHEN s.cash_balance IS NOT NULL AND (t.id IS NULL OR
              (s.as_of AT TIME ZONE 'Asia/Shanghai')::date>=t.trade_date) THEN s.cash_balance
              ELSE t.cash_balance_after END AS cash
          FROM (VALUES (1)) seed LEFT JOIN s ON true LEFT JOIN t ON true),
        mixed AS (SELECT EXISTS(SELECT 1 FROM s JOIN app.broker_position_snapshots x
            ON x.account_id=:a JOIN app.import_batches b ON b.id=x.import_batch_id
            WHERE b.status='committed' AND x.as_of>s.as_of)
          OR EXISTS(SELECT 1 FROM s JOIN app.trades x ON x.account_id=:a AND x.voided_at IS NULL
            WHERE x.trade_date=(s.as_of AT TIME ZONE 'Asia/Shanghai')::date
              AND (x.traded_at IS NULL OR x.traded_at>=s.as_of))
          OR EXISTS(SELECT 1 FROM s LEFT JOIN t ON true WHERE s.cash_balance IS NOT NULL
            AND (t.trade_date<=(s.as_of AT TIME ZONE 'Asia/Shanghai')::date OR (t.id IS NULL AND
              EXISTS(SELECT 1 FROM app.opening_positions WHERE account_id=:a)))
            AND EXISTS(SELECT 1 FROM (SELECT security_code,quantity FROM app.holdings
                WHERE account_id=:a AND quantity>0) h FULL JOIN
              (SELECT security_code,quantity FROM app.broker_position_snapshot_items
                WHERE snapshot_id=s.id AND quantity IS DISTINCT FROM 0) i USING(security_code)
              WHERE h.quantity IS DISTINCT FROM i.quantity OR i.quantity IS NULL))
          OR EXISTS(SELECT 1 FROM t WHERE t.cash_balance_after IS NULL AND NOT EXISTS(
            SELECT 1 FROM s WHERE s.cash_balance IS NOT NULL AND
            (s.as_of AT TIME ZONE 'Asia/Shanghai')::date>=t.trade_date)) AS bad)
        SELECT (SELECT stamp FROM basis WHERE stamp<=:cut
          AND (stamp AT TIME ZONE 'Asia/Shanghai')::date<=:day AND NOT EXISTS(
          SELECT 1 FROM app.cash_movements c WHERE c.account_id=:a AND c.occurred_at>stamp
            AND c.occurred_at<=:cut AND (c.occurred_at AT TIME ZONE 'Asia/Shanghai')::date<=:day)
          AND NOT EXISTS(SELECT 1 FROM app.cash_movements c
            LEFT JOIN app.import_batches b ON b.id=c.import_batch_id AND b.user_id=:u
              AND b.account_id=:a AND b.kind='cash_movements' AND b.status='committed'
              AND b.reverted_at IS NULL AND b.created_at<=:cut AND b.committed_at<=:cut
            LEFT JOIN app.import_rows r ON r.batch_id=b.id AND r.dedup_key=c.dedup_key
              AND r.kind='cash_movement' AND r.status IN ('ok','warning')
            WHERE c.account_id=:a AND c.occurred_at=stamp
            HAVING count(*)>1 OR (count(*)=1 AND count(*) FILTER (WHERE
              r.normalized->>'kind'=c.kind AND r.normalized->>'occurred_on'=
                to_char(stamp AT TIME ZONE 'Asia/Shanghai','YYYY-MM-DD')
              AND r.normalized->>'occurred_time'=to_char(stamp AT TIME ZONE 'Asia/Shanghai',
                'HH24:MI:SS') AND CASE WHEN r.normalized->>'balance_after'
                ~ '^-?[0-9]{1,20}([.][0-9]{1,4})?$'
                THEN (r.normalized->>'balance_after')::numeric=cash AND
                  CASE WHEN r.normalized->>'amount' ~ '^[0-9]{1,16}([.][0-9]{1,4})?$'
                    THEN (r.normalized->>'amount')::numeric=c.amount END END)=0))
          AND NOT EXISTS(SELECT 1 FROM app.account_events e
           LEFT JOIN app.import_rows r ON r.committed_event_id=e.id AND r.batch_id=e.import_batch_id
            WHERE e.account_id=:a AND e.occurred_on<=:day AND (e.occurred_on>
              (stamp AT TIME ZONE 'Asia/Shanghai')::date OR (e.occurred_on=
              (stamp AT TIME ZONE 'Asia/Shanghai')::date AND (r.normalized->>'trade_time'
              ~ '^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$' AND r.normalized->>'trade_time'
              <=to_char(stamp AT TIME ZONE 'Asia/Shanghai','HH24:MI:SS')) IS NOT TRUE)))),
          bad FROM mixed
        """),
        {"a": account, "u": owner, "cut": generated, "day": day},
    ).one()
    return row[0], row[1]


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
