"""CLI tests: generate, analyze, show, report and benchmark."""

import contextlib
import io
import json
import os
import tempfile
import unittest

from rastromed.__main__ import main as cli_main


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "rm.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_main(["--db", self.db] + list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_generate_analyze_show_report_roundtrip(self):
        code, out, err = self.run_cli("generate", "--template", "chain", "--seed", "7", "--json")
        self.assertEqual(code, 0, err)
        generated = json.loads(out)
        self.assertEqual(generated["name"], "chain-7")
        self.assertEqual(generated["template"], "chain")
        self.assertEqual(len(generated["sha256"]), 64)

        code, out, err = self.run_cli("analyze", "--template", "chain", "--seed", "7", "--json")
        self.assertEqual(code, 0, err)
        analysis = json.loads(out)
        run_id = analysis["id"]
        self.assertEqual(analysis["scenario"]["name"], "chain-7")
        self.assertEqual(analysis["case"]["decision"], "auto_notify")
        self.assertIn("events", analysis)
        self.assertNotIn("ground_truth", out.lower())

        code, out, err = self.run_cli("analyze", "--scenario-id", "1", "--json")
        self.assertEqual(code, 0, err)
        second = json.loads(out)
        self.assertEqual(second["scenario"]["sha256"], analysis["scenario"]["sha256"])

        code, out, err = self.run_cli("show", "--run", str(run_id), "--json")
        self.assertEqual(code, 0, err)
        shown = json.loads(out)
        self.assertEqual(shown["summary"], analysis["summary"])
        self.assertEqual(shown["events"], analysis["events"])
        self.assertTrue(shown["events_verified"])

        code, out, err = self.run_cli("show", "--run", str(run_id))
        self.assertEqual(code, 0, err)
        self.assertIn("Case: auto_notify", out)
        self.assertIn("no human review step", out)

        code, out, err = self.run_cli("report", "--run", str(run_id), "--format", "md")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("# RastroMED analysis report"))

        target = os.path.join(self.tmp.name, "report.md")
        code, out, err = self.run_cli("report", "--run", str(run_id), "--format", "md",
                                      "--out", target)
        self.assertEqual(code, 0, err)
        self.assertIn("wrote", out)
        with open(target, encoding="utf-8") as stream:
            self.assertIn("## Summary", stream.read())

        code, out, err = self.run_cli("report", "--run", str(run_id), "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["id"], run_id)

        code, out, err = self.run_cli("analyze", "--template", "fanout", "--seed", "7")
        self.assertEqual(code, 0, err)
        self.assertIn("Recovered:", out)
        self.assertIn("Decisions are automatic", out)

    def test_error_paths(self):
        code, out, err = self.run_cli("show", "--run", "999")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        self.assertIn("run not found", err)
        code, out, err = self.run_cli("analyze", "--scenario-id", "999")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        code, out, err = self.run_cli("analyze", "--template", "chain", "--seed", "-3")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        code, out, err = self.run_cli("report", "--run", "999")
        self.assertEqual(code, 1)

    def test_benchmark_command_writes_or_prints_json(self):
        cases_path = os.path.join(self.tmp.name, "cases.json")
        with open(cases_path, "w", encoding="utf-8") as stream:
            json.dump({"cases": [
                {"name": "chain-11", "template": "chain", "seed": 11},
                {"name": "mixed-7", "template": "mixed", "seed": 7},
            ]}, stream)
        code, out, err = self.run_cli("benchmark", "--cases", cases_path, "--output", "-")
        self.assertEqual(code, 0, err)
        results = json.loads(out)
        self.assertEqual(set(results["strategies"]),
                         {"rastromed", "med1_baseline", "oracle_topk"})
        self.assertEqual(results["strategies"]["med1_baseline"]["cases"], 2)

        target = os.path.join(self.tmp.name, "results.json")
        code, out, err = self.run_cli("benchmark", "--cases", cases_path, "--output", target)
        self.assertEqual(code, 0, err)
        self.assertIn("wrote", out)
        self.assertIn("rastromed", out)
        with open(target, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["totals"]["accounts"], results["totals"]["accounts"])

        bad = os.path.join(self.tmp.name, "bad.json")
        with open(bad, "w", encoding="utf-8") as stream:
            stream.write("{not json")
        code, out, err = self.run_cli("benchmark", "--cases", bad, "--output", "-")
        self.assertEqual(code, 1)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
