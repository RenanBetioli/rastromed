"""Tests for the policy comparison harness."""

import contextlib
import io
import json
import os
import tempfile
import unittest

from rastromed import harness
from rastromed.__main__ import main
from rastromed.model import Params
from rastromed.synthetic import generate

CASES = [
    {"name": "chain-11", "template": "chain", "seed": 11},
    {"name": "fast_cashout-7", "template": "fast_cashout", "seed": 7},
    {"name": "pulverization-11", "template": "pulverization", "seed": 11},
]


def _without_runtime(report):
    copy = json.loads(json.dumps(report))
    for row in copy["leaderboard"]:
        row.pop("mean_runtime_ms", None)
    for row in copy["meta"]["policies"]:
        row.pop("mean_runtime_ms", None)
    for case in copy["cases"]:
        for metrics in case["policies"].values():
            metrics.pop("runtime_ms", None)
    return copy


class HarnessPolicyTests(unittest.TestCase):
    def test_list_policies_metadata(self):
        listing = harness.list_policies()
        self.assertEqual([item["policy"] for item in listing], list(harness.POLICY_ORDER))
        by_name = {item["policy"]: item for item in listing}
        self.assertTrue(by_name["rastromed"]["deployable"])
        self.assertFalse(by_name["oracle_topk"]["deployable"])
        self.assertEqual(by_name["first_receiver"]["kind"], "baseline")
        for item in listing:
            self.assertTrue(item["label"])
            self.assertTrue(item["description"])

    def test_validate_policies_rejects_bad_input(self):
        for bad in ([], "rastromed", ["nope"], ["rastromed", "rastromed"],
                    ["rastromed"] * 2 + ["greedy"], [1]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                harness.validate_policies(bad)

    def test_validate_param_overrides(self):
        self.assertEqual(harness.validate_param_overrides({"max_transactions": 5}),
                         {"max_transactions": 5})
        for bad in ({"max_transactions": 0}, {"max_transactions": 101},
                    {"max_transactions": True}, {"max_transactions": 5.0},
                    {"unknown": 1}, {"tx_notify_min_score": 10}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                harness.params_from_overrides(bad)
        params = harness.params_from_overrides(
            {"tx_notify_min_score": 10, "tx_monitor_min_score": 10})
        self.assertEqual(params.tx_monitor_min_score, 10)
        self.assertEqual(params.tx_notify_min_score, 10)

    def test_first_receiver_plan_is_root_only(self):
        scenario = generate("chain", 11)
        prepared = harness._prepare(scenario, Params())
        plan = harness._plan_first_receiver(scenario, prepared, Params())
        self.assertEqual(len(plan["nis"]), 1)
        self.assertTrue(plan["nis"][0]["is_root"])
        self.assertEqual(plan["selected_paths"], [])

    def test_heuristics_respect_ni_budget(self):
        scenario = generate("mixed", 7)
        params = Params(max_transactions=3)
        prepared = harness._prepare(scenario, params)
        for name in ("rastromed", "risk_only", "greedy", "oracle_topk"):
            plan = harness.PLANNERS[name](scenario, prepared, params)
            # max_transactions caps NIs beyond the always-issued root NI.
            self.assertLessEqual(len(plan["nis"]), 4, name)
            self.assertTrue(plan["nis"][0]["is_root"], name)

    def test_oracle_uses_only_true_fraud_edges(self):
        scenario = generate("chain", 42)
        prepared = harness._prepare(scenario, Params())
        plan = harness._plan_oracle(scenario, prepared, Params())
        fraud_edges = set(scenario.truth.fraud_edges)
        for ni in plan["nis"][1:]:
            self.assertIn(ni["tx_id"], fraud_edges)
            self.assertEqual(ni["score"], 100)
            self.assertEqual(ni["p_accept"], 1.0)


class HarnessReportTests(unittest.TestCase):
    def test_report_shape_and_determinism(self):
        report = harness.run_harness(cases=CASES)
        self.assertEqual(report["meta"]["harness"], "rastromed-harness")
        self.assertEqual(report["meta"]["harness_version"], harness.HARNESS_VERSION)
        self.assertEqual(report["meta"]["bench"], "custom")
        self.assertTrue(report["meta"]["synthetic"])
        self.assertIn("synthetic", report["meta"]["disclaimer"].lower())
        self.assertEqual(report["suite"]["cases"], 3)
        self.assertEqual(report["suite"]["contested_cents"],
                         sum(case["contested_cents"] for case in report["cases"]))
        self.assertEqual(report["totals"], {k: report["suite"][k] for k in report["totals"]})
        self.assertEqual([row["policy"] for row in report["leaderboard"]],
                         ["rastromed", "risk_only", "greedy", "first_receiver"])
        self.assertEqual([row["rank"] for row in report["leaderboard"]], [1, 2, 3, 4])
        self.assertEqual(set(report["by_template"]), {"chain", "fast_cashout", "pulverization"})
        for case in report["cases"]:
            self.assertEqual(set(case["policies"]), set(harness.DEFAULT_POLICIES))
            for metrics in case["policies"].values():
                self.assertGreaterEqual(metrics["recovery_fraction"], 0.0)
                self.assertLessEqual(metrics["recovery_fraction"], 1.0)
                self.assertGreaterEqual(metrics["flagged_precision"], 0.0)
        again = harness.run_harness(cases=CASES)
        self.assertEqual(_without_runtime(report), _without_runtime(again))

    def test_rastromed_beats_baseline_and_oracle_is_marked(self):
        report = harness.run_harness(cases=CASES)
        rows = {row["policy"]: row for row in report["leaderboard"]}
        self.assertGreater(rows["rastromed"]["mean_recovery_fraction"],
                           rows["first_receiver"]["mean_recovery_fraction"])
        oracle = harness.run_harness(policies=["oracle_topk"], cases=CASES)
        row = oracle["leaderboard"][0]
        self.assertFalse(row["deployable"])
        self.assertEqual(row["kind"], "oracle")
        self.assertEqual(oracle["meta"]["policies"][0]["policy"], "oracle_topk")

    def test_param_override_limits_notifications(self):
        report = harness.run_harness(
            policies=["rastromed", "risk_only", "greedy", "first_receiver"],
            cases=CASES[:1], params=harness.params_from_overrides({"max_transactions": 1}))
        for row in report["leaderboard"]:
            expected = 1.0 if row["policy"] == "first_receiver" else 2.0
            self.assertEqual(row["mean_ni_issued"], expected, row["policy"])
        self.assertEqual(report["meta"]["params"]["max_transactions"], 1)

    def test_cases_sha_changes_with_suite(self):
        first = harness.run_harness(cases=CASES)["meta"]["cases_sha256"]
        second = harness.run_harness(cases=CASES[:2])["meta"]["cases_sha256"]
        self.assertNotEqual(first, second)

    def test_rejects_empty_or_oversized_cases(self):
        with self.assertRaises(ValueError):
            harness.run_harness(cases=[])
        with self.assertRaises(ValueError):
            harness.run_harness(cases=CASES * 100)

    def test_write_report_and_summary(self):
        report = harness.run_harness(policies=["rastromed", "first_receiver"], cases=CASES[:1])
        summary = harness.format_summary(report)
        self.assertIn("RastroMED", summary)
        self.assertIn("synthetic", summary)
        with tempfile.TemporaryDirectory() as tmp:
            path = harness.write_report(report, os.path.join(tmp, "nested", "report.json"))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), report)


class HarnessCliTests(unittest.TestCase):
    def test_cli_list_and_run(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["harness", "list"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())[0]["policy"], "rastromed")

        with tempfile.TemporaryDirectory() as tmp:
            cases_path = os.path.join(tmp, "cases.json")
            with open(cases_path, "w", encoding="utf-8") as handle:
                json.dump({"version": 1, "cases": CASES[:1]}, handle)
            report_path = os.path.join(tmp, "report.json")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["harness", "run", "--policies", "rastromed,first_receiver",
                             "--cases", cases_path, "--output", report_path,
                             "--max-transactions", "4"])
            self.assertEqual(code, 0)
            with open(report_path, encoding="utf-8") as handle:
                stored = json.load(handle)
            self.assertEqual(stored["suite"]["cases"], 1)
            self.assertEqual(stored["meta"]["params"]["max_transactions"], 4)
            self.assertIn("wrote", out.getvalue())

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["harness", "run", "--policies", "rastromed",
                             "--cases", cases_path, "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())["suite"]["cases"], 1)

    def test_cli_rejects_unknown_policy_and_bad_params(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases_path = os.path.join(tmp, "cases.json")
            with open(cases_path, "w", encoding="utf-8") as handle:
                json.dump({"version": 1, "cases": CASES[:1]}, handle)
            for argv in (["harness", "run", "--policies", "nope", "--cases", cases_path],
                         ["harness", "run", "--policies", "rastromed", "--cases", cases_path,
                          "--max-transactions", "0"],
                         ["harness", "run", "--policies", "rastromed", "--cases", cases_path,
                          "--tx-notify-min-score", "10"]):
                with contextlib.redirect_stderr(io.StringIO()):
                    code = main(argv)
                self.assertEqual(code, 1, argv)


if __name__ == "__main__":
    unittest.main()
