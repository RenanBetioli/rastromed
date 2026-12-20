"""Path enumeration, expected value and ranking tests."""

import unittest

from rastromed import features, paths, risk
from rastromed.model import Params, money
from tests.test_features import build_graph


class PathTests(unittest.TestCase):
    def setUp(self):
        self.observable = build_graph().observable()
        params = Params()
        candidates = features.trace_candidates(self.observable, params)
        self.fset = features.extract(self.observable, candidates, 3600)
        self.risk = risk.score_accounts(self.fset)
        self.ranked = paths.rank_paths(self.fset, self.risk, self.observable, 100000)

    def test_root_block_is_capped_by_balance_and_contested(self):
        root = self.ranked["root"]
        self.assertEqual((root["tx_id"], root["to_account"]), ("tx-0001", "acc-0002"))
        self.assertEqual(root["score"], 51)
        self.assertEqual(root["p_accept"], 0.51)
        self.assertEqual(root["ni_cents"], 1000)      # balance < contested
        self.assertEqual(root["expected_cents"], 510)

    def test_every_candidate_ends_a_path(self):
        self.assertEqual([p["edge_ids"] for p in self.ranked["paths"]], [
            ["tx-0003"],
            ["tx-0002", "tx-0005"],
            ["tx-0002"],
        ])
        self.assertEqual([p["rank"] for p in self.ranked["paths"]], [1, 2, 3])
        self.assertEqual(self.ranked["paths"][0]["account_chain"],
                         ["acc-0002", "acc-0005"])
        self.assertEqual(self.ranked["paths"][1]["account_chain"],
                         ["acc-0002", "acc-0003", "acc-0004"])

    def test_expected_value_formula(self):
        by_edges = {tuple(p["edge_ids"]): p for p in self.ranked["paths"]}
        path_3 = by_edges[("tx-0003",)]
        tx3 = path_3["txs"][0]
        self.assertEqual((tx3["tx_id"], tx3["score"], tx3["ni_cents"], tx3["p_accept"]),
                         ("tx-0003", 35, 30000, 0.35))
        self.assertEqual(tx3["expected_cents"], 10500)
        self.assertEqual(path_3["expected_cents"], 510 + 10500)
        self.assertEqual(path_3["hops"], 1)

        path_25 = by_edges[("tx-0002", "tx-0005")]
        expected = 510 + 4400 + 3250
        self.assertEqual(path_25["expected_cents"], expected)
        self.assertEqual(path_25["score"], 88)
        self.assertEqual(path_25["hops"], 2)

    def test_path_ni_is_capped_by_attributable_and_balance(self):
        by_edges = {tuple(p["edge_ids"]): p for p in self.ranked["paths"]}
        tx2 = by_edges[("tx-0002",)]["txs"][0]
        # 60000 attributable, 5000 balance at acc-0003
        self.assertEqual((tx2["attributable_cents"], tx2["balance_cents"], tx2["ni_cents"]),
                         (60000, 5000, 5000))
        tx5 = by_edges[("tx-0002", "tx-0005")]["txs"][1]
        self.assertEqual((tx5["attributable_cents"], tx5["balance_cents"], tx5["ni_cents"]),
                         (50000, 5000, 5000))

    def test_ranking_tie_breakers(self):
        path_list = self.ranked["paths"]
        values = [(-p["expected_cents"], p["hops"], p["last_timestamp"], p["edge_ids"])
                  for p in path_list]
        self.assertEqual(values, sorted(values))

    def test_no_candidates_produces_no_paths(self):
        observable = build_graph().observable()
        empty_fset = features.extract(observable, [], 3600)
        empty_risk = risk.score_accounts(empty_fset)
        ranked = paths.rank_paths(empty_fset, empty_risk, observable, 100000)
        self.assertEqual(ranked["paths"], [])
        self.assertEqual(ranked["root"]["ni_cents"], 1000)
        # Only the root receiver is analyzed when the trace finds nothing.
        self.assertEqual([a["account_id"] for a in empty_risk["accounts"]], ["acc-0002"])
        self.assertEqual(empty_risk["tx"], {})

    def test_money_formatting_example(self):
        self.assertEqual(money(11010), "R$ 110.10")


if __name__ == "__main__":
    unittest.main()
