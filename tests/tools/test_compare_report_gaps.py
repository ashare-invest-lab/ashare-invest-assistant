"""Synthetic acceptance cases for the offline daily-report comparison."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.tools.compare_report_gaps import InputError, compare_reports

SCRIPT = Path(__file__).with_name("compare_report_gaps.py")
BASE_CUTOFF = "2026-12-01T17:30:00+08:00"
LATER_CUTOFF = "2026-12-02T17:30:00+08:00"
AMOUNT = "stocks.C1.capital.f.amount"
LIMIT_UP = "stocks.C1.sentiment.f.is_limit_up_close"

TOP_KEYS = ["market", "pipeline.active_instances_missing", "account.pnl_day"]
CARD_FIELDS = [
    "",
    ".technical.f.close_qfq",
    ".technical.f.high_qfq",
    ".technical.f.low_qfq",
    ".technical.f.rsi14",
    ".capital.f.amount",
    ".capital.f.main_net_20d",
    ".fundamental.f.np_yoy_latest",
    ".fundamental.f.pe_ttm_pit",
    ".fundamental.f.roe_ttm_pit",
    ".fundamental.f.ocf_to_np_ttm_pit",
    ".fundamental.f.debt_ratio_pit",
    ".fundamental.f.pb_pit",
    ".sentiment.f.limit_up_count_20d",
    ".sentiment.f.is_limit_up_close",
    ".sentiment.f.is_limit_down_close",
    ".sector_market.f.sw_l1",
    ".sector_market.f.market_regime_idx",
    ".sector_market.f.market_regime",
    ".sector_market.f.ind_rs20",
    ".news.f.ann_risk_count_10d",
]


def report(keys=(), *, cards=("C1",), cutoff=BASE_CUTOFF, strategy_active=False):
    return {
        "schema_version": 1,
        "scope": "scope-1",
        "trade_date": cutoff[:10],
        "cutoff": cutoff,
        "strategy_active": strategy_active,
        "cards": list(cards),
        "gaps": [
            {"n": number, "key": key, "reason": "no_source", **basis_for(key)}
            for number, key in enumerate(keys, 1)
        ],
    }


def basis_for(key):
    if key.endswith(".f.amount") or key == "account.pnl_day":
        value_type, unit = "number", "cny"
    elif key.endswith((".is_limit_up_close", ".is_limit_down_close")):
        value_type, unit = "boolean", "bool"
    elif key.startswith(("market", "pipeline.")) or key.count(".") == 1:
        value_type, unit = "token", "label"
    else:
        value_type, unit = "number", "scalar"
    return {"basis": "basis-1", "value_type": value_type, "unit": unit}


def check(key=AMOUNT, **overrides):
    return {
        "key": key, **basis_for(key), "status": "qualified", "value": 0,
        "for_trade_date": "2026-12-02",
        "for_cutoff": LATER_CUTOFF, "available_at": "2026-12-02T17:10:00+08:00",
        "evidence": "evidence-1",
        **overrides,
    }


def full_report(cards, cutoff):
    keys = TOP_KEYS + [f"stocks.{card}{field}" for card in cards for field in CARD_FIELDS]
    return report(keys, cards=cards, cutoff=cutoff)


class CompareReportGapsTest(unittest.TestCase):
    def test_added_card_108_to_129_with_original_numbering(self):
        baseline = full_report(("C2", "C1", "C4", "C3", "C5"), BASE_CUTOFF)
        later = full_report(("C6", "C5", "C4", "C3", "C2", "C1"), LATER_CUTOFF)
        result = compare_reports(baseline, later)
        self.assertEqual(
            result["summary"],
            {
                "baseline_gaps": 108, "later_gaps": 129, "still_listed": 108,
                "reason_changed": 0, "on_removed_cards": 0, "no_longer_listed": 0,
                "comparable_no_longer_listed": 0, "verified_recovered": 0, "unverified": 0,
                "new_gaps": 21, "new_on_new_cards": 21, "new_in_existing_scope": 0,
            },
        )
        self.assertEqual(result["added_cards"], ["C6"])
        self.assertEqual([row["n"] for row in result["original_gaps"]], list(range(1, 109)))
        original_c1 = result["original_gaps"][24]
        self.assertEqual((original_c1["n"], original_c1["key"]), (25, "stocks.C1"))
        self.assertEqual(original_c1["later_n"], 109)

    def test_same_gap_count_reason_changes_without_recovery(self):
        baseline = report([AMOUNT])
        later = report([AMOUNT], cutoff=LATER_CUTOFF)
        later["gaps"][0]["reason"] = "unit_unverified"
        later["checks"] = [check()]
        result = compare_reports(baseline, later)
        self.assertEqual(result["summary"]["still_listed"], 1)
        self.assertEqual(result["summary"]["reason_changed"], 1)
        self.assertEqual(result["summary"]["verified_recovered"], 0)
        row = result["original_gaps"][0]
        self.assertEqual((row["reason"], row["later_reason"]), ("no_source", "unit_unverified"))

    def test_removed_and_new_cards_remain_distinct_from_same_scope_new_gap(self):
        baseline = report([AMOUNT, "stocks.C2", "account.C2.price"], cards=("C1", "C2"))
        later = report([AMOUNT, "stocks.C3", "market"], cards=("C1", "C3"), cutoff=LATER_CUTOFF)
        result = compare_reports(baseline, later)
        self.assertEqual(result["removed_cards"], ["C2"])
        self.assertEqual(result["summary"]["on_removed_cards"], 2)
        self.assertEqual(result["summary"]["new_on_new_cards"], 1)
        self.assertEqual(result["summary"]["new_in_existing_scope"], 1)
        self.assertEqual(result["summary"]["verified_recovered"], 0)

    def test_qualified_zero_and_false_recover_and_values_are_not_printed(self):
        baseline = report([AMOUNT, LIMIT_UP])
        later = report(cutoff=LATER_CUTOFF)
        later["checks"] = [
            check(available_at="2026-12-02T09:30:00Z"),
            check(LIMIT_UP, value=False, for_cutoff="2026-12-02T09:30:00Z"),
        ]
        result = compare_reports(baseline, later)
        self.assertEqual(result["summary"]["comparable_no_longer_listed"], 2)
        self.assertEqual(result["summary"]["verified_recovered"], 2)
        self.assertEqual(result["summary"]["unverified"], 0)
        for row in result["original_gaps"]:
            self.assertEqual(row["disposition"], "no_longer_listed")
            self.assertEqual(row["recovery"], "verified_recovered")
            self.assertEqual(row["evidence"], "evidence-1")
            self.assertNotIn("value", row)
        self.assertNotIn("scope-1", json.dumps(result))

    def test_missing_or_unqualified_evidence_stays_unverified(self):
        cases = [
            ({"status": "unknown", "value": None}, "unknown"),
            ({"status": "not_applicable"}, "not_applicable"),
            ({"status": "unqualified"}, "unqualified"),
            ({"value": None}, "reading_missing"),
            ({"available_at": None}, "availability_unknown"),
            ({"available_at": "2026-12-02T17:30:00.001+08:00"}, "after_cutoff"),
            ({"evidence": None}, "evidence_missing"),
        ]
        for overrides, why in cases:
            with self.subTest(why=why):
                later = report(cutoff=LATER_CUTOFF)
                later["checks"] = [check(**overrides)]
                result = compare_reports(report([AMOUNT]), later)
                self.assertEqual(result["summary"]["unverified"], 1)
                self.assertEqual(result["summary"]["verified_recovered"], 0)
                self.assertEqual(result["original_gaps"][0]["recovery_reason"], why)

    def test_wrong_field_basis_or_cutoff_cannot_count_as_recovery(self):
        cases = [
            (check("stocks.C1.technical.f.close_qfq", value=110), "check_missing"),
            (check(basis="basis-2"), "basis_unmatched"),
            (check(unit="cny_thousands"), "basis_unmatched"),
            (check(value_type="boolean", value=False), "basis_unmatched"),
            (check(for_trade_date="2026-12-01"), "trade_date_unmatched"),
            (check(for_cutoff=BASE_CUTOFF), "cutoff_unmatched"),
            (None, "check_missing"),
        ]
        for evidence, why in cases:
            with self.subTest(why=why):
                later = report(cutoff=LATER_CUTOFF)
                later["checks"] = [] if evidence is None else [evidence]
                result = compare_reports(report([AMOUNT]), later)
                self.assertEqual(result["summary"]["no_longer_listed"], 1)
                self.assertEqual(result["summary"]["comparable_no_longer_listed"], 0)
                self.assertEqual(result["summary"]["verified_recovered"], 0)
                self.assertEqual(result["original_gaps"][0]["comparability"], why)

    def test_wrong_amount_value_type_and_shared_wrong_unit_do_not_recover(self):
        baseline = report([AMOUNT])
        later = report(cutoff=LATER_CUTOFF)
        for wrong_value in (False, "value-1"):
            with self.subTest(wrong_value=wrong_value):
                later["checks"] = [check(value=wrong_value)]
                result = compare_reports(baseline, later)
                self.assertEqual(result["summary"]["verified_recovered"], 0)
                self.assertEqual(
                    result["original_gaps"][0]["recovery_reason"], "reading_type_mismatch"
                )
        baseline["gaps"][0]["unit"] = "cny_thousands"
        later["checks"] = [check(unit="cny_thousands")]
        result = compare_reports(baseline, later)
        self.assertEqual(result["summary"]["verified_recovered"], 0)
        self.assertEqual(
            result["original_gaps"][0]["comparability"], "field_type_or_unit_mismatch"
        )

    def test_redacted_account_reading_uses_anonymous_reference(self):
        later = report(cutoff=LATER_CUTOFF)
        later["checks"] = [check("account.pnl_day", value=None, value_ref="value-1")]
        result = compare_reports(report(["account.pnl_day"]), later)
        self.assertEqual(result["summary"]["verified_recovered"], 1)
        self.assertEqual(result["verification_scope"], "provided_anonymized_evidence")
        self.assertNotIn("value-1", json.dumps(result))
        later["checks"] = [check(value=None, value_ref="value-1")]
        with self.assertRaisesRegex(InputError, "only for a redacted account"):
            compare_reports(report([AMOUNT]), later)

    def test_strategy_activation_is_only_a_prerequisite_change(self):
        keys = ["pipeline.active_instances_missing", "stocks.C1"]
        later = report(cutoff=LATER_CUTOFF, strategy_active=True)
        later["checks"] = [check(key, value="value-1") for key in keys]
        result = compare_reports(report(keys, strategy_active=False), later)
        self.assertEqual(result["summary"]["verified_recovered"], 0)
        self.assertEqual(result["summary"]["unverified"], 2)
        self.assertTrue(all(
            row["comparability"] == "strategy_inactive_or_unknown"
            for row in result["original_gaps"]
        ))

    def test_market_split_keeps_parent_unverified_while_child_gap_exists(self):
        later = report(["market.breadth"], cutoff=LATER_CUTOFF)
        later["checks"] = [check("market", value="value-1")]
        result = compare_reports(report(["market"]), later)
        self.assertEqual(result["original_gaps"][0]["comparability"], "market_subgap_still_listed")
        self.assertEqual(result["summary"]["verified_recovered"], 0)
        self.assertEqual(result["summary"]["new_in_existing_scope"], 1)

    def test_different_scope_or_reversed_cutoffs_rejected(self):
        baseline = report()
        later = report(cutoff=LATER_CUTOFF)
        with self.assertRaisesRegex(InputError, "same anonymous scope"):
            compare_reports(baseline, {**later, "scope": "scope-2"})
        with self.assertRaisesRegex(InputError, "trade date precedes baseline"):
            compare_reports(later, baseline)
        with self.assertRaisesRegex(InputError, "precedes baseline"):
            compare_reports(later, {**baseline, "trade_date": later["trade_date"]})

    def test_duplicate_gap_card_field_check_and_nonconsecutive_ordinal_rejected(self):
        cases = [
            (report([AMOUNT, AMOUNT]), "duplicate gap key"),
            (report(cards=("C1", "C1")), "duplicate card"),
            ({**report(), "checks": [check(), check()]}, "duplicate field check"),
            ({**report(), "gaps": [{"n": 2, "key": AMOUNT, "reason": "none"}]}, "ordinal"),
        ]
        for invalid, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(InputError, message):
                compare_reports(invalid, report(cutoff=LATER_CUTOFF))

    def test_source_payload_unlisted_card_and_free_text_rejected_without_echo(self):
        cases = [
            ({**report(), "private_payload": "private sample"}, "unsupported fields"),
            (report([AMOUNT], cards=()), "card is absent"),
            (report(["stocks.code_from_source"]), "anonymous card"),
            ({**report(), "scope": "private sample"}, "anonymous identifier"),
        ]
        for bad, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(InputError, message) as exc:
                compare_reports(bad, report(cutoff=LATER_CUTOFF))
            self.assertNotIn("private sample", str(exc.exception))

    def test_invalid_value_rejected_instead_of_being_treated_as_present(self):
        for value in ("", "unknown", {}, float("nan"), float("inf")):
            with self.subTest(value=value):
                later = report(cutoff=LATER_CUTOFF)
                later["checks"] = [check(value=value)]
                with self.assertRaisesRegex(InputError, "finite number"):
                    compare_reports(report([AMOUNT]), later)

    def test_no_changes_to_input_documents(self):
        baseline = report([AMOUNT])
        later = report(cutoff=LATER_CUTOFF)
        later["checks"] = [check()]
        before = copy.deepcopy((baseline, later))
        compare_reports(baseline, later)
        self.assertEqual((baseline, later), before)

    def test_cli_runs_through_files_and_fails_without_partial_output(self):
        with tempfile.TemporaryDirectory() as directory:
            baseline_path = Path(directory) / "baseline.json"
            later_path = Path(directory) / "later.json"
            baseline_path.write_text(json.dumps(report([AMOUNT])), encoding="utf-8")
            later = report(cutoff=LATER_CUTOFF)
            later["checks"] = [check()]
            later_path.write_text(json.dumps(later), encoding="utf-8")
            command = [sys.executable, str(SCRIPT), str(baseline_path), str(later_path)]
            result = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)["summary"]["verified_recovered"], 1)
            for invalid, message in [
                ('{"private_payload": 1, "private_payload": 2}', "duplicate JSON property"),
                ('{"value": NaN}', "non-finite JSON constant"),
                ('{"value": ', "invalid UTF-8 JSON"),
            ]:
                with self.subTest(message=message):
                    later_path.write_text(invalid, encoding="utf-8")
                    rejected = subprocess.run(command, capture_output=True, text=True, check=False)
                    self.assertEqual(rejected.returncode, 2)
                    self.assertEqual(rejected.stdout, "")
                    self.assertIn(message, rejected.stderr)
                    self.assertNotIn("private_payload", rejected.stderr)


if __name__ == "__main__":
    unittest.main()
