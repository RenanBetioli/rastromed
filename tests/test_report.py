"""Report export tests."""

import json
import unittest

from rastromed import report, service
from rastromed.model import Params, money
from rastromed.synthetic import generate


class ReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.analysis = service.analyze_scenario(generate("mixed", 7))
        cls.analysis["id"] = 3
        cls.analysis["events_verified"] = True

    def test_markdown_sections_and_numbers(self):
        text = report.to_markdown(self.analysis)
        self.assertTrue(text.startswith("# RastroMED analysis report — run #3"))
        for heading in ("## Summary", "## Prioritized paths", "## Infraction notifications",
                        "## Refund requests", "## Risk ranking (top 10)", "## Timeline",
                        "## Limits"):
            self.assertIn(heading, text)
        self.assertIn("mixed-7", text)
        self.assertIn("auto_notify", text)
        self.assertIn(money(self.analysis["summary"]["recovered_cents"]), text)
        self.assertIn("no human review step", text)
        self.assertIn("synthetic", text.lower())
        self.assertIn("Policy mode: `automatic_deterministic`", text)
        # Every event message appears in the timeline.
        for event in self.analysis["events"]:
            self.assertIn(event["message"], text)

    def test_json_roundtrip(self):
        text = report.to_json(self.analysis)
        self.assertEqual(json.loads(text), json.loads(json.dumps(self.analysis)))
        self.assertIn('"summary"', text)

    def test_monitor_case_markdown_has_empty_sections(self):
        params = Params(path_notify_min_cents=10**9, case_notify_min_expected_cents=10**9)
        analysis = service.analyze_scenario(generate("chain", 11), params)
        analysis["id"] = 4
        text = report.to_markdown(analysis)
        self.assertIn("auto_monitor", text)
        self.assertIn("No NI was issued for this case.", text)
        self.assertIn("No refund request was processed.", text)


if __name__ == "__main__":
    unittest.main()
