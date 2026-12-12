"""Synthetic SQLAlchemy rows and PK projections for restriction lock discovery."""

from types import SimpleNamespace
from typing import Any

from app.db.tables.accounts import accounts
from app.db.tables.market import securities
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import (
    candidate_signal_events,
    candidate_signals,
    non_executable_reasons,
    plan_drafts,
    user_restrictions,
)
from app.db.tables.strategy import strategies, strategy_instances, strategy_versions
from app.db.tables.users import users
from sqlalchemy import Select, and_, null, or_, select, tuple_, union_all
from sqlalchemy.sql.dml import Insert, Update
from sqlalchemy.sql.elements import TextClause


class Row(SimpleNamespace):
    @property
    def _mapping(self):
        return vars(self)

    def __iter__(self):
        return iter(self._mapping.values())


class QueryResult:
    def __init__(self, rows=(), *, scalar=None):
        self.rows = list(rows)
        self.scalar = scalar

    def __iter__(self):
        return iter(self.rows)

    def all(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None

    def one(self):
        assert len(self.rows) == 1
        return self.rows[0]

    def one_or_none(self):
        assert len(self.rows) <= 1
        return self.first()

    def scalar_one(self):
        return self.scalar

    def scalar_one_or_none(self):
        return self.scalar

    def scalars(self):
        return self


def scope_keys(statement, *, owner, restrictions=(), signals=(), reasons=()):
    """Return the available PK tuples for a discovery or FOR UPDATE batch."""
    if not isinstance(statement, Select):
        return None
    tables = statement.get_final_froms()
    for table, rows in (
        (user_restrictions, restrictions),
        (candidate_signals, signals),
        (non_executable_reasons, reasons),
    ):
        if tables != [table]:
            continue
        pk = list(table.primary_key)
        if list(statement.selected_columns) != pk:
            continue
        params = statement.compile().params
        query = select(*pk).order_by(*pk)
        keys = sorted(tuple(row._mapping[col.key] for col in pk) for row in rows)
        if statement._for_update_arg is not None:
            batch = params["param_1"]
            assert statement.compare(
                query.where(tuple_(*pk).in_(batch)).with_for_update(of=table)
            )
            return [key for key in keys if key in batch]
        c = table.c
        if table is user_restrictions:
            predicate = c.removed_at.is_(None)
            if "id_1" in params:
                predicate = or_(c.id == params["id_1"], predicate)
            expected = query.where(c.user_id == owner, predicate)
            selected = [
                r
                for r in rows
                if r.user_id == owner
                and (r.removed_at is None or r.id == params.get("id_1"))
            ]
        elif table is candidate_signals:
            ids = params["id_1"]
            expected = query.where(c.user_id == owner, c.id.in_(ids))
            selected = [s for s in rows if s.user_id == owner and s.id in ids]
        else:
            ids, extras = params["signal_id_1"], params["id_1"]
            expected = query.where(
                c.user_id == owner,
                or_(c.id.in_(extras), and_(c.signal_id.in_(ids), c.status == "active")),
            )
            selected = [
                r
                for r in rows
                if r.user_id == owner
                and (r.id in extras or (r.signal_id in ids and r.status == "active"))
            ]
        assert statement.compare(expected)
        return sorted(tuple(row._mapping[col.key] for col in pk) for row in selected)
    return None


class EmptyDrafts:
    def scalars(self, statement):
        self.statements.append(statement)
        d = plan_drafts.c
        params = statement.compile().params
        assert statement.compare(
            select(d.id)
            .where(
                d.user_id == params["user_id_1"],
                d.status == "pending",
                d.signal_ids.op("&&")(params["signal_ids_1"]),
            )
            .order_by(d.id)
        )
        return []


def last_reason_query(owner, signal_id):
    r, e = non_executable_reasons.c, candidate_signal_events.c
    active = select(r.signal_id).where(
        r.user_id == owner, r.signal_id == signal_id, r.status == "active"
    )
    marked = select(e.id).where(
        e.signal_id == signal_id,
        e.from_state == "drafted",
        e.to_state == "blocked",
        e.detail["pending_draft_ids"].is_not(None),
    ).exists()
    checks = union_all(active, select(null().label("signal_id")).where(marked)).subquery()
    return select(checks.c.signal_id)


class RecheckConnection(EmptyDrafts):
    """Repeatable reads of the synthetic restrictions, signals and active reasons."""

    invalidated = False

    def __init__(self, owner, restrictions, signals, reasons):
        self.owner = owner
        self.rows = restrictions
        self.signals = signals
        self.reasons = reasons
        self.statements: list[Any] = []

    def execute(self, statement, parameters=None):
        self.statements.append(statement)
        if isinstance(statement, TextClause):
            if (
                statement.text
                == "SELECT pg_advisory_xact_lock(hashtextextended(:owner,74))"
            ):
                assert parameters == {"owner": str(self.owner)}
            else:
                assert statement.text in {
                    "SAVEPOINT scope_discovery",
                    "RELEASE SAVEPOINT scope_discovery",
                    "ROLLBACK TO SAVEPOINT scope_discovery",
                }
            return QueryResult([])
        if isinstance(statement, (Update, Insert)):
            if (
                isinstance(statement, Update)
                and statement.table is non_executable_reasons
            ):
                params = statement.compile().params
                for row in self.reasons:
                    if row.id == params["id_1"]:
                        row.status = params["status"]
            return QueryResult([])
        keys = scope_keys(
            statement,
            owner=self.owner,
            restrictions=self.rows,
            signals=self.signals,
            reasons=self.reasons,
        )
        if keys is not None:
            return QueryResult(keys)
        params = statement.compile().params
        (table,) = statement.get_final_froms()
        if table is user_restrictions:
            u = table.c
            identifier = params["id_1"]
            owned = [r for r in self.rows if r.user_id == self.owner]
            if statement.compare(
                select(table).where(u.user_id == self.owner, u.id == identifier)
            ):
                return QueryResult([r for r in owned if r.id == identifier])
            assert statement.compare(
                select(table).where(
                    u.user_id == self.owner,
                    u.id != identifier,
                    u.removed_at.is_(None),
                )
            )
            return QueryResult(
                [r for r in owned if r.id != identifier and r.removed_at is None]
            )
        if table is candidate_signals:
            s = table.c
            if statement._for_update_arg is not None:
                identifier = params["id_1"]
                assert statement.compare(
                    select(table)
                    .where(
                        s.id == identifier,
                        s.user_id == self.owner,
                    )
                    .with_for_update()
                )
                return QueryResult(
                    [
                        r
                        for r in self.signals
                        if r.user_id == self.owner and r.id == identifier
                    ]
                )
            upper, lower = params["created_at_1"], params["created_at_2"]
            query = select(table).where(
                s.user_id == self.owner, s.created_at < upper, s.created_at >= lower
            )
            until = params.get("created_at_3")
            if until is not None:
                query = query.where(s.created_at < until)
            field = "security_code" if "security_code_1" in params else "instance_id"
            target = params[field + "_1"]
            assert statement.compare(
                query.where(s[field] == target).order_by(s.id, s.created_at)
            )
            return QueryResult(
                [
                    r
                    for r in self.signals
                    if r.user_id == self.owner
                    and lower <= r.created_at < upper
                    and (until is None or r.created_at < until)
                    and str(r._mapping[field]) == str(target)
                ]
            )
        if table is non_executable_reasons:
            r = table.c
            ids, code = params["signal_id_1"], params["code_1"]
            assert statement.compare(
                select(table)
                .where(
                    r.user_id == self.owner,
                    r.code == code,
                    r.status == "active",
                    r.signal_id.in_(ids),
                )
                .order_by(r.id)
            )
            return QueryResult(
                [
                    r
                    for r in self.reasons
                    if r.user_id == self.owner
                    and r.status == "active"
                    and r.code == code
                    and r.signal_id in ids
                ]
            )
        if tuple(statement.selected_columns.keys()) == (
            "signal_id",
        ) and "UNION ALL" in str(statement):
            assert statement.compare(last_reason_query(self.owner, params["signal_id_1"]))
            return QueryResult(
                [
                    Row(signal_id=r.signal_id)
                    for r in self.reasons
                    if r.status == "active"
                    and r.signal_id == params["signal_id_1"]
                    and r.user_id == self.owner
                ]
            )
        raise AssertionError(f"unexpected synthetic SQL: {statement}")


class CandidateWriteConnection:
    """Serve repeatable admission discovery without consuming the scripted write responses."""

    invalidated = False

    def __init__(self, instance, version, content, restrictions, responses):
        self.instance = instance
        self.version = version
        self.shadow_version_pending = False
        self.keys = {
            users: [(instance.user_id,)],
            securities: [(content.security_code,)],
            strategy_instances: [(instance.id,)],
            accounts: [(instance.account_id,)],
            strategy_versions: [(version.id,)],
            strategies: [(version.strategy_id,)],
            data_snapshots: [(content.snapshot_id,)],
            user_restrictions: sorted((r.id,) for r in restrictions),
            candidate_signals: [],
            non_executable_reasons: [],
        }
        self.content = content
        self.responses = iter(responses)
        self.discovering = False

    def execute(self, statement, parameters=None):
        if isinstance(statement, TextClause):
            if (
                statement.text
                == "SELECT pg_advisory_xact_lock(hashtextextended(:owner,74))"
            ):
                assert parameters == {"owner": str(self.instance.user_id)}
            elif statement.text == "SAVEPOINT scope_discovery":
                self.discovering = True
            else:
                assert statement.text in {
                    "RELEASE SAVEPOINT scope_discovery",
                    "ROLLBACK TO SAVEPOINT scope_discovery",
                }
                self.discovering = False
            return QueryResult()
        if not self.discovering:
            if isinstance(statement, Insert):
                return QueryResult()
            # shadow_access repeats the binding lookup outside discovery. Its instance
            # query has no owner predicate, unlike the earlier owned() lookup.
            if self.shadow_version_pending:
                assert statement.compare(
                    select(strategy_versions).where(strategy_versions.c.id == self.version.id)
                )
                self.shadow_version_pending = False
                return QueryResult([self.version])
            if isinstance(statement, Select) and statement.compare(
                select(strategy_instances).where(strategy_instances.c.id == self.instance.id)
            ):
                self.shadow_version_pending = True
                return QueryResult([self.instance])
            response = next(self.responses, None)
            if response is not None:
                return response
            # add_reason probes its deterministic reason ID before inserting.
            r = non_executable_reasons.c
            assert statement.compare(
                select(r.id).where(r.id == statement.compile().params["id_1"])
            )
            return QueryResult()
        columns = list(statement.selected_columns)
        table = columns[0].table
        if table is strategy_instances and len(columns) > 1:
            return QueryResult([self.instance])
        assert columns == list(table.primary_key)
        keys = self.keys[table]
        if statement._for_update_arg is not None:
            assert statement.compile().params["param_1"] == keys
        return QueryResult(keys)

    def scalars(self, statement):
        # No opposite-action peers in either synthetic write fixture.
        s = candidate_signals.c
        assert statement.compare(
            select(s.id).where(
                s.user_id == self.instance.user_id,
                s.security_code == self.content.security_code,
                s.instance_id != self.instance.id,
                s.state.in_(["open", "blocked", "released", "drafted"]),
                s.proposed_action.in_(["reduce", "sell"]),
            )
        )
        return []

    def scalar(self, statement):
        assert statement.compare(
            select(users.c.status).where(users.c.id == self.instance.user_id)
        )
        return self.execute(statement).scalar_one()
