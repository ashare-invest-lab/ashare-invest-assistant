"""Synthetic archive rows on a disposable PostgreSQL migrated with the real schema."""

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, time, timedelta
from uuid import uuid4

from tests.tools.compare_report_archive import (
    TRADE_ZONE,
    ArchiveError,
    Selection,
    compare_archive,
)
from tests.tools.test_compare_report_gaps import CARD_FIELDS, TOP_KEYS

SOCKET = "/desk-report-archive-fixture"
DB = "archive_fixture"
SEEDER = "archive_fixture"
READER = "archive_reader"
MARKER = "disposable report archive fixtures only"
CODES = tuple(f"99000{index}.SH" for index in range(1, 7))


def gap(key, reason="no_source", message="synthetic gap"):
    return {"key": key, "reason": reason, "message": message}


class CompareArchivePG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("DESK_REPORT_ARCHIVE_FIXTURE") != "1":
            raise unittest.SkipTest("requires the dedicated disposable archive fixture database")
        import psycopg
        from psycopg.types.json import Jsonb

        cls.connect = staticmethod(psycopg.connect)
        cls.jsonb = staticmethod(Jsonb)
        with cls.connection(SEEDER) as seed:
            stamp = seed.execute("""
                SELECT shobj_description(oid, 'pg_database'), inet_server_addr() IS NULL,
                       current_user, current_setting('listen_addresses')
                FROM pg_database WHERE datname = current_database()
                """).fetchone()
            if stamp != (MARKER, True, SEEDER, ""):
                raise RuntimeError("dedicated archive fixture database identity check failed")
            cls.day = seed.execute(
                "SELECT greatest(DATE '2040-01-01', coalesce(max(trade_date) + 10, DATE '2040-01-01'))"
                " FROM app.daily_reports"
            ).fetchone()[0]
            reader_exists = seed.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = 'archive_reader'"
            ).fetchone()
            if not reader_exists:
                seed.execute("CREATE ROLE archive_reader LOGIN")
            seed.execute("GRANT USAGE ON SCHEMA app TO archive_reader")
            seed.execute("""
                GRANT SELECT (id,user_id,account_id,trade_date,revision,status,generated_at,body,gaps)
                ON app.daily_reports TO archive_reader
                """)
            seed.execute("""
                GRANT SELECT (security_code,relation,facts,report_id)
                ON app.daily_report_items TO archive_reader
                """)
            seed.execute("GRANT SELECT (id,user_id) ON app.accounts TO archive_reader")

    @classmethod
    def connection(cls, user=READER):
        return cls.connect(host=SOCKET, user=user, dbname=DB, connect_timeout=4)

    def setUp(self):
        self.user, self.account = self.scope()
        type(self).day += timedelta(days=10)
        self.old_day = self.day
        self.new_day = self.day + timedelta(days=1)

    def scope(self, user=None):
        with self.connection(SEEDER) as seed:
            if user is None:
                user = uuid4()
                seed.execute("""
                    INSERT INTO app.users(id,username,password_hash,role,status)
                    VALUES (%s,%s,'synthetic disabled fixture','user','approved')
                    """, (user, "fixture_" + user.hex[:18]))
            account = seed.execute("""
                INSERT INTO app.accounts (user_id,name) VALUES (%s,'synthetic account')
                RETURNING id
                """, (user,)).fetchone()[0]
        return user, account

    def archive(
        self, day, cards=(), gaps=(), *, revision=1, scope=None, body_overrides=None,
        item_rows=None, clock=None, status="partial",
    ):
        user, account = scope if scope is not None else (self.user, self.account)
        at = datetime.combine(day, clock or time(17, 30), TRADE_ZONE)
        stocks = [
            {"security_code": entry, "change_from_previous": None}
            if isinstance(entry, str) else {
                "security_code": entry[0], "change_from_previous": entry[1],
            }
            for entry in cards
        ]
        body = {
            "date": day.isoformat(), "account_id": str(account) if account else None,
            "generated_at": at.isoformat(), "gaps": list(gaps), "stocks": stocks,
            **(body_overrides or {}),
        }
        with self.connection(SEEDER) as seed:
            report_id = seed.execute("""
                INSERT INTO app.daily_reports
                    (user_id,account_id,trade_date,revision,generated_at,body,gaps)
                VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id
                """, (user, account, day, revision, at, self.jsonb(body),
                      self.jsonb(list(gaps)))).fetchone()[0]
            for stock in stocks if item_rows is None else item_rows:
                seed.execute("""
                    INSERT INTO app.daily_report_items (report_id,security_code,relation,facts)
                    VALUES (%s,%s,'watchlist',%s)
                    """, (report_id, stock["security_code"], self.jsonb(stock)))
            seed.execute(
                "UPDATE app.daily_reports SET status = %s WHERE id = %s", (status, report_id),
            )

    def compare(self, *, old=1, new=1, old_day=None, new_day=None, **scope):
        scope.setdefault("owner", self.user)
        scope.setdefault("account", self.account)
        with self.connection() as connection:
            return compare_archive(
                connection, Selection(old_day or self.old_day, old),
                Selection(new_day or self.new_day, new), **scope,
            )

    def test_108_to_129_uses_actual_raw_archive_keys_and_keeps_originals(self):
        for day, codes in [(self.old_day, CODES[:5]), (self.new_day, CODES[::-1])]:
            gaps = [gap(key) for key in TOP_KEYS]
            gaps += [gap(f"stocks.{code}{field}") for code in codes for field in CARD_FIELDS]
            self.archive(day, codes, gaps)
        result = self.compare()
        for key, expected in {
            "baseline_cards": 5, "later_cards": 6, "baseline_gaps": 108,
            "later_gaps": 129, "still_listed": 108, "added_cards": 1, "new_gaps": 21,
            "new_on_new_cards": 21, "verified_recovered": 0,
        }.items():
            self.assertEqual(result[key], expected, key)
        self.assertTrue(all(type(value) is int for value in result.values()))

    def test_same_count_replacement_and_removed_stock_tombstone(self):
        first, second = CODES[:2]
        self.archive(self.old_day, [first], [gap(f"stocks.{first}")])
        self.archive(self.new_day, [second, (first, "removed")], [gap(f"stocks.{second}")])
        result = self.compare()
        self.assertEqual(result["baseline_cards"], result["later_cards"])
        self.assertEqual(result["on_removed_cards"], 1)
        self.assertEqual(result["new_on_new_cards"], 1)
        self.assertEqual(result["verified_recovered"], 0)

    def test_date_only_and_explicit_revision_ambiguities(self):
        another_owner = self.scope()
        self.archive(self.old_day)
        self.archive(self.old_day, revision=2)
        self.archive(self.old_day, scope=another_owner)
        self.archive(self.new_day)
        with self.assertRaisesRegex(ArchiveError, "one matching"):
            self.compare(old=None)
        self.assertEqual(self.compare(old=2, new=None)["verified_recovered"], 0)
        self.assertEqual(self.compare(old=1)["baseline_gaps"], 0)

    def test_scope_required_and_incorrect_scope_rejected_even_with_unique_dates(self):
        self.archive(self.old_day)
        self.archive(self.new_day)
        with self.assertRaisesRegex(ArchiveError, "explicit owner and account"):
            compare_archive(None, Selection(self.old_day, 1), Selection(self.new_day, 1))
        with self.assertRaisesRegex(ArchiveError, "explicit owner and account"):
            self.compare(account=None)
        other_user, other_account = self.scope()
        for owner, account in [(other_user, self.account), (self.user, other_account)]:
            with self.subTest(owner_matches=owner == self.user):
                with self.assertRaisesRegex(ArchiveError, "one matching") as error:
                    self.compare(owner=owner, account=account)
                self.assertNotIn(str(owner), str(error.exception))
                self.assertNotIn(str(account), str(error.exception))

    def test_different_accounts_for_one_person_and_cross_person_are_rejected(self):
        self.archive(self.old_day)
        self.archive(self.new_day, scope=self.scope(user=self.user))
        self.archive(self.new_day + timedelta(days=1), scope=self.scope())
        for day in (self.new_day, self.new_day + timedelta(days=1)):
            with self.subTest(day=day), self.assertRaisesRegex(ArchiveError, "one matching"):
                self.compare(new_day=day)

    def test_database_account_ownership_and_body_scope_must_both_agree(self):
        other_user, other_account = self.scope()
        mismatches = [((self.user, other_account), {}),
                      ((other_user, other_account), {"account_id": str(self.account)})]
        for index, (scope, body) in enumerate(mismatches):
            old, new = self.old_day + timedelta(days=index * 2), self.new_day + timedelta(days=index * 2)
            self.archive(old, scope=scope, body_overrides=body)
            self.archive(new, scope=scope, body_overrides=body)
            with self.subTest(index=index), self.assertRaisesRegex(ArchiveError, "account scope"):
                self.compare(old_day=old, new_day=new, owner=scope[0], account=scope[1])
        self.archive(self.new_day + timedelta(days=3), scope=(self.user, None))
        with self.assertRaisesRegex(ArchiveError, "one matching"):
            self.compare(new_day=self.new_day + timedelta(days=3))

    def test_explicit_empty_is_valid_but_missing_legacy_inventory_is_rejected(self):
        self.archive(self.old_day)
        self.archive(self.new_day)
        self.assertEqual(self.compare()["baseline_cards"], 0)
        self.assertEqual(self.compare()["baseline_gaps"], 0)
        invalid = [
            ({"stocks": None}, [], "complete card and gap"),
            ({"gaps": None}, [], "complete card and gap"),
            ({}, [CODES[0]], "do not cover"),
            ({"date": "2040-12-31"}, [], "trade date"),
            ({"generated_at": None}, [], "cutoff"),
        ]
        for index, (body, cards, error) in enumerate(invalid, 2):
            self.archive(self.new_day, cards, revision=index, body_overrides=body, item_rows=[])
            with self.subTest(index=index), self.assertRaisesRegex(ArchiveError, error):
                self.compare(new=index)

    def test_legacy_items_without_optional_change_marker_can_still_compare(self):
        code = CODES[0]
        self.archive(
            self.old_day, [code], [gap(f"stocks.{code}")],
            item_rows=[{"security_code": code}],
        )
        self.archive(self.new_day, [code], [gap(f"stocks.{code}")])
        self.assertEqual(self.compare()["still_listed"], 1)

    def test_old_late_and_report_day_zero_amounts_are_all_unverified(self):
        code = CODES[0]
        key = f"stocks.{code}.capital.f.amount"
        self.archive(self.old_day, [code], [gap(key), gap("account.pnl_day")])
        for index, (day, clock) in enumerate(
            [(self.old_day, time(17, 10)), (self.new_day, time(17, 40)),
             (self.new_day, time(17, 10))], 1,
        ):
            stamp = datetime.combine(day, clock, TRADE_ZONE).isoformat()
            self.archive(
                self.new_day, [code], revision=index,
                body_overrides={
                    "account": {"pnl_day": "0.00", "data_as_of": stamp},
                    "evidence": [{
                        "id": f"{code}:dimension:f.amount", "key": "f.amount",
                        "value": 0, "unit": "CNY", "provider": "system",
                        "endpoint": f"reports:cached-facts:{code}", "data_as_of": stamp,
                        "fetched_at": stamp, "epistemic_type": "estimate",
                    }],
                },
            )
            result = self.compare(new=index)
            self.assertEqual(result["no_longer_listed"], 2)
            self.assertEqual(result["unverified"], 2)
            self.assertEqual(result["verified_recovered"], 0)

    def test_dates_cutoffs_and_revisions_must_be_ordered(self):
        self.archive(self.old_day)
        self.archive(self.old_day, revision=2, clock=time(16))
        self.archive(self.new_day, status="failed")
        with self.assertRaisesRegex(ArchiveError, "distinct revisions"):
            self.compare(new_day=self.old_day)
        with self.assertRaisesRegex(ArchiveError, "cutoff"):
            self.compare(new=2, new_day=self.old_day)
        with self.assertRaisesRegex(ArchiveError, "completed report"):
            self.compare()

    def test_known_machine_reason_change_and_unsupported_gap_are_distinct(self):
        code = CODES[0]
        key = f"stocks.{code}.capital.f.amount"
        self.archive(self.old_day, [code], [gap(key, message="六维事实缺口：missing_input")])
        self.archive(self.new_day, [code], [gap(key, message="六维事实缺口：source_unavailable")])
        self.assertEqual(self.compare()["reason_changed"], 1)
        self.archive(self.new_day, [code], [gap("account.freeform_owner_field")], revision=2)
        with self.assertRaisesRegex(ArchiveError, "unsupported archive gap key"):
            self.compare(new=2)

    def test_cli_stdout_has_only_counts_and_failure_does_not_echo_identifiers(self):
        code = CODES[0]
        self.archive(self.old_day, [code], [gap(f"stocks.{code}")])
        self.archive(self.new_day, [code], [gap(f"stocks.{code}")])
        command = [
            sys.executable, "-m", "tests.tools.compare_report_archive",
            "--socket-dir", SOCKET, "--database", DB, "--reader", READER,
            "--baseline", self.old_day.isoformat() + "@1",
            "--later", self.new_day.isoformat() + "@1",
            "--scope-stdin",
        ]
        run = subprocess.run(
            command, input=f"{self.user}\n{self.account}\n",
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(run.stdout)["still_listed"], 1)
        self.assertEqual(run.stderr, "")
        failed = subprocess.run(command + ["--unknown", code], capture_output=True, text=True)
        invalid_scope = subprocess.run(command, input=code, capture_output=True, text=True)
        no_scope = subprocess.run(command[:-1], capture_output=True, text=True)
        wrong_scope = subprocess.run(
            command, input=f"{self.user}\n{uuid4()}\n", capture_output=True, text=True,
        )
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(invalid_scope.returncode, 2)
        self.assertEqual(no_scope.returncode, 2)
        self.assertEqual(wrong_scope.returncode, 2)
        self.assertIn("via --scope-stdin", no_scope.stderr)
        self.assertIn("one matching", wrong_scope.stderr)
        self.assertEqual(failed.stdout, "")
        for item in (str(self.user), str(self.account), code):
            self.assertNotIn(item, run.stdout)
            self.assertNotIn(item, failed.stderr)
            self.assertNotIn(item, invalid_scope.stderr)
            self.assertNotIn(item, wrong_scope.stderr)

    def test_writer_role_is_rejected(self):
        self.archive(self.old_day)
        self.archive(self.new_day)
        with self.connection(SEEDER) as connection:
            with self.assertRaisesRegex(ArchiveError, "without archive write grants"):
                compare_archive(
                    connection, Selection(self.old_day, 1), Selection(self.new_day, 1),
                    owner=self.user, account=self.account,
                )


if __name__ == "__main__":
    unittest.main()
