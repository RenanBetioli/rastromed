"""Benchmark structure, sanity bounds and determinism tests."""

import json
import os
import tempfile
import unittest

from rastromed import benchmark


def small_cases():
    return [
        {"name": "chain-11", "template": "chain", "seed": 11},
        {"name": "mixed-7", "template": "mixed", "seed": 7},
    ]


def strip_runtimes(results):
    copy = json.loads(json.dumps(results))
    for case in copy["cases"]:
        for strategy in case["strategies"].values():
            strategy.pop("runtime_ms", None)
    for strategy in copy["strategies"].values():
        strategy.pop("mean_runtime_ms", None)
    return copy


class BenchmarkTests(unittest.TestCase):
    def test_default_cases_file(self):
        cases = benchmark.load_cases()
        self.assertEqual(len(cases), 16)
        self.assertEqual(len({case["name"] for case in cases}), 16)
        self.assertEqual({case["template"] for case in cases},
                         {"chain", "fanout", "pulverization", "fast_cashout", "mixed"})
        for case in cases:
            self.assertEqual(case["name"], "%s-%d" % (case["template"], case["seed"]))

    def test_missing_cases_file_falls_back_to_builtin(self):
        cases = benchmark.load_cases("/nonexistent/path/cases.json")
        self.assertGreaterEqual(len(cases), 5)

    def test_invalid_cases_files_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, payload in (
                ("bad.json", "{not json"),
                ("list.json", "[]"),
                ("empty.json", '{"cases": []}'),
                ("template.json", '{"cases": [{"name": "x", "template": "nope", "seed": 1}]}'),
                ("dup.json", '{"cases": [{"name": "x", "template": "chain", "seed": 1},'
                              '{"name": "x", "template": "chain", "seed": 2}]}'),
                ("bool.json", '{"cases": [{"name": "x", "template": "chain", "seed": true}]}'),
                ("key.json", '{"cases": [{"name": "x", "template": "chain"}]}'),
            ):
                path = os.path.join(tmp, name)
                with open(path, "w", encoding="utf-8") as stream:
                    stream.write(payload)
                with self.assertRaises(ValueError, msg=name):
                    benchmark.load_cases(path)

    def test_run_benchmark_structure_and_bounds(self):
        results = benchmark.run_benchmark(small_cases())
        self.assertTrue(results["meta"]["synthetic"])
        self.assertEqual(results["totals"]["accounts"] > 0, True)
        self.assertEqual(results["meta"]["params"]["max_transactions"], 12)
        self.assertEqual(set(results["strategies"]),
                         {"rastromed", "med1_baseline", "oracle_topk"})
        self.assertEqual(len(results["cases"]), 2)
        for strategy in results["strategies"].values():
            self.assertEqual(strategy["cases"], 2)
            for key in ("mean_recovery_fraction", "pooled_recovery_fraction",
                        "mean_flagged_precision", "mean_flagged_recall"):
                self.assertGreaterEqual(strategy[key], 0.0)
                self.assertLessEqual(strategy[key], 1.0)
            self.assertGreaterEqual(strategy["mean_runtime_ms"], 0.0)
        for case in results["cases"]:
            contested = case["contested_cents"]
            for strategy in case["strategies"].values():
                self.assertLessEqual(strategy["recovered_cents"], contested)
                self.assertGreaterEqual(strategy["flagged_precision"], 0.0)
                self.assertLessEqual(strategy["flagged_recall"], 1.0)
            self.assertEqual(case["strategies"]["med1_baseline"]["ni_issued"], 1)
            self.assertLessEqual(case["strategies"]["oracle_topk"]["ni_issued"], 13)
            self.assertLessEqual(case["strategies"]["rastromed"]["ni_issued"], 13)
        self.assertEqual(results["strategies"]["med1_baseline"]["mean_ni_issued"], 1.0)
        self.assertGreaterEqual(results["strategies"]["oracle_topk"]["mean_recovery_fraction"],
                                results["strategies"]["med1_baseline"]["mean_recovery_fraction"])
        self.assertIn("mixed", results["by_template"])

    def test_benchmark_metrics_are_deterministic(self):
        first = strip_runtimes(benchmark.run_benchmark(small_cases()))
        second = strip_runtimes(benchmark.run_benchmark(small_cases()))
        self.assertEqual(first, second)

    def test_format_summary(self):
        results = benchmark.run_benchmark(small_cases())
        text = benchmark.format_summary(results)
        for name in ("rastromed", "med1_baseline", "oracle_topk"):
            self.assertIn(name, text)
        self.assertIn("recovery", text)


if __name__ == "__main__":
    unittest.main()
