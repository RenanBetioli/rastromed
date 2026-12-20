"""Transparent additive scoring tests."""

import json
import unittest

from rastromed import features, risk
from rastromed.model import Params, TEMPLATES
from rastromed.synthetic import generate
from tests.test_features import build_graph


class RiskScoreTests(unittest.TestCase):
    def setUp(self):
        self.observable = build_graph().observable()
        candidates = features.trace_candidates(self.observable, Params())
        self.fset = features.extract(self.observable, candidates, 3600)
        self.result = risk.score_accounts(self.fset)
        self.by_id = self.result["by_id"]

    def test_documented_scores_on_hand_graph(self):
        # acc-0002: new 10 + fast 15 + fan_out 6 + pass_through 10 + fractionation 5
        #           + low_retention 5 = 51 (its in-degree is 2 because of the cycle).
        # acc-0003: 78 (own 43 + network 35); acc-0004: 55; acc-0005 (merchant): 25.
        self.assertEqual(self.by_id["acc-0002"]["score"], 51)
        self.assertEqual(self.by_id["acc-0003"]["score"], 78)
        self.assertEqual(self.by_id["acc-0004"]["score"], 55)
        self.assertEqual(self.by_id["acc-0005"]["score"], 25)
        tx = self.result["tx"]
        self.assertEqual(tx["tx-0002"]["score"], 88)   # acc-0003 78 + centrality 10
        self.assertEqual(tx["tx-0003"]["score"], 35)   # acc-0005 25 + centrality 10
        self.assertEqual(tx["tx-0005"]["score"], 65)   # acc-0004 55 + centrality 10

    def test_contributions_sum_to_score(self):
        for row in self.result["accounts"]:
            self.assertEqual(sum(c["points"] for c in row["contributions"]), row["score"])
            self.assertLessEqual(row["score"], risk.MAX_ACCOUNT_SCORE)
            for item in row["contributions"]:
                self.assertEqual(set(item), {"code", "points", "detail"})
                self.assertIsInstance(item["detail"], str)
                self.assertTrue(item["detail"])
        for tx_id, item in self.result["tx"].items():
            self.assertEqual(sum(c["points"] for c in item["contributions"]), item["score"])
            self.assertLessEqual(item["score"], 100)

    def test_p_accept_is_bounded_linear_belief(self):
        self.assertEqual(risk.p_from_score(0), 0.05)
        self.assertEqual(risk.p_from_score(100), 0.95)
        self.assertEqual(risk.p_from_score(50), 0.5)
        for tx_id, item in self.result["tx"].items():
            self.assertAlmostEqual(item["p_accept"], risk.p_from_score(item["score"]), places=4)

    def test_generated_cases_separate_mules_from_merchants(self):
        for template in TEMPLATES:
            for seed in (3, 7, 11):
                scenario = generate(template, seed)
                observable = scenario.observable()
                params = Params()
                candidates = features.trace_candidates(observable, params)
                fset = features.extract(observable, candidates, params.hop_window_seconds)
                result = risk.score_accounts(fset)
                fraud = set(scenario.truth.fraud_accounts)
                for account_id, row in result["by_id"].items():
                    if account_id in fraud:
                        self.assertGreaterEqual(row["score"], 40, (template, seed, account_id))
                    else:
                        self.assertLess(row["score"], 40, (template, seed, account_id))
                for item in result["tx"].values():
                    self.assertGreaterEqual(item["score"], 0)
                    self.assertLessEqual(item["score"], 100)
                    self.assertTrue(item["contributions"])


if __name__ == "__main__":
    unittest.main()
