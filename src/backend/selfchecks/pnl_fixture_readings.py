"""Internal controls for the single-symbol, two-day synthetic HTTP import rehearsal."""

from datetime import date, datetime
from decimal import Decimal
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import Connection, text


class Basis(NamedTuple):
    before: Decimal
    after: Decimal
    cash_flow: Decimal
    securities_flow: Decimal

    @property
    def pnl(self) -> Decimal:
        return self.after - self.before - self.cash_flow - self.securities_flow


def fixture_basis(
    db: Connection, owner: UUID, account: str, previous: date, day: date, cutoff: datetime
) -> Basis | None:
    """Reconstruct known fixture inputs using server commit times and the caller's account.

    This is a closed, generated two-day dataset. Absence of other events in a real account
    cannot supply the completeness assumption. This function is not a production calculator.
    """
    row = db.execute(
        text("""
        WITH batches AS (
          SELECT b.id,b.kind,b.snapshot_as_of,b.coverage_from,b.coverage_to,b.committed_at
          FROM app.import_batches b JOIN app.accounts a ON (a.id,a.user_id)=(b.account_id,b.user_id)
          WHERE b.user_id=:u AND b.account_id=:a AND b.status='committed'
            AND b.reverted_at IS NULL AND b.committed_at<=:cut
        ), snaps AS (
          SELECT DISTINCT ON (s.as_of::date) s.as_of::date d,s.id,s.as_of,s.cash_balance
          FROM app.broker_position_snapshots s JOIN batches b ON b.id=s.import_batch_id
          WHERE s.account_id=:a AND s.as_of=b.snapshot_as_of AND b.kind='positions'
            AND s.as_of::date IN (:prev,:day) AND s.as_of::time>=time '15:00'
            AND s.as_of<=s.created_at AND s.created_at<=b.committed_at
          ORDER BY s.as_of::date,s.version_no DESC
        ), prices AS (
          SELECT bar.code,bar.trade_date,bar.close FROM market.daily_bars bar
          JOIN app.user_data_licence_status v ON v.id=bar.source_licence_id AND v.user_id=:u
          WHERE v.status='active' AND v.updated_at<=:cut AND v.deleted_at IS NULL
            AND bar.source='mairui' AND NOT bar.is_suspended AND bar.adj_type='none'
            AND bar.fetched_at BETWEEN ((bar.trade_date+time '17:10') AT TIME ZONE 'Asia/Shanghai')
                                   AND :cut
            AND bar.close>0
        ), nav AS (
          SELECT s.d,s.as_of,s.cash_balance+it.quantity*p.close total FROM snaps s
          JOIN app.broker_position_snapshot_items it ON it.snapshot_id=s.id AND it.quantity>0
          JOIN prices p ON (p.trade_date,p.code)=(s.d,it.security_code)
        ), cash AS (
          SELECT m.kind,m.amount,m.occurred_at FROM app.cash_movements m
          JOIN batches b ON b.id=m.import_batch_id AND b.kind='cash_movements'
          WHERE m.account_id=:a AND m.occurred_at::date=:day
        ), events AS (
          SELECT e.kind,e.quantity,b.committed_at,p.close FROM app.account_events e
          JOIN batches b ON b.id=e.import_batch_id AND b.kind='trades'
          LEFT JOIN prices p ON p.trade_date=:prev AND p.code=e.security_code
          WHERE e.account_id=:a AND e.occurred_on=:day
        )
        SELECT l.total,r.total,
          coalesce((SELECT sum(CASE WHEN kind='deposit' THEN abs(amount) ELSE -abs(amount) END)
                    FROM cash),0),
          coalesce((SELECT sum(CASE kind WHEN 'transfer_in' THEN abs(quantity)*close
                                         WHEN 'transfer_out' THEN -abs(quantity)*close END)
                    FROM events),0)
        FROM nav l, nav r
        WHERE l.d=:prev AND r.d=:day
          AND EXISTS(SELECT FROM batches WHERE kind='cash_movements'
                     AND :day BETWEEN coverage_from AND coverage_to)
          AND NOT EXISTS(SELECT FROM cash WHERE kind NOT IN ('deposit','withdraw')
                           OR occurred_at>r.as_of OR occurred_at::time=time '00:00')
          AND NOT EXISTS(SELECT FROM events
                         WHERE kind NOT IN ('transfer_in','transfer_out','dividend')
                           OR committed_at>r.as_of
                           OR (kind<>'dividend' AND (quantity IS NULL OR close IS NULL)))
    """),
        {"u": owner, "a": account, "prev": previous, "day": day, "cut": cutoff},
    ).one_or_none()
    return None if row is None or None in row else Basis(*row)


def archive_reading(raw: str | None, has_gap: bool, basis: Basis | None) -> str:
    """Accept a truthful gap, or a fixture-qualified decimal that reconciles exactly."""
    if raw is None:
        if not has_gap:
            raise ValueError("missing account P&L without a gap")
        return "null (documented gap)"
    if has_gap or basis is None:
        raise ValueError("numeric account P&L lacks a consistent fixture basis")
    value = Decimal(raw)
    if not value.is_finite() or value != basis.pnl:
        raise ValueError("numeric account P&L does not reconcile")
    return f"{value:.2f} (fixture reconciled)"
