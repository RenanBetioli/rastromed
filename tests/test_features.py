"""Tracing and feature extraction tests on a hand-made graph."""

import unittest

from rastromed import features
from rastromed.model import Params
from tests.support import make_scenario


def build_graph():
    accounts = [
        ("acc-0001", "PSP-A", 1000, 10_000_000),   # victim
        ("acc-0002", "PSP-B", 20, 1000),           # first receiver
        ("acc-0003", "PSP-C", 20, 5000),           # mule 1
        ("acc-0004", "PSP-D", 20, 5000),           # mule 2
        ("acc-0005", "PSP-E", 1000, 32000),        # legit merchant
        ("acc-0006", "PSP-F", 1000, 0),            # outside window target
    ]
    transactions = [
        ("tx-0001", "acc-0001", "acc-0002", 100000, 1000),   # root
        ("tx-0002", "acc-0002", "acc-0003", 60000, 1200),    # candidate hop 1
        ("tx-0003", "acc-0002", "acc-0005", 30000, 1300),    # candidate hop 1
        ("tx-0004", "acc-0002", "acc-0004", 5000, 1400),     # below MinTransactionAmount
        ("tx-0005", "acc-0003", "acc-0004", 50000, 1500),    # candidate hop 2
        ("tx-0006", "acc-0003", "acc-0002", 10000, 1600),    # cycle back to root receiver
        ("tx-0007", "acc-0003", "acc-0006", 40000, 100000),  # outside HopWindow
        ("tx-0008", "acc-0004", "acc-0005", 2000, 1700),     # below MinTransactionAmount
    ]
    fraud_accounts = ("acc-0002", "acc-0003", "acc-0004")
    fraud_edges = ("tx-0001", "tx-0002", "tx-0004", "tx-0005", "tx-0006")
    return make_scenario(accounts, transactions, fraud_accounts=fraud_accounts,
                         fraud_edges=fraud_edges)


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self.scenario = build_graph()
        self.observable = self.scenario.observable()

    def test_trace_skips_small_cycle_and_late_transactions(self):
        candidates = features.trace_candidates(self.observable, Params())
        self.assertEqual([c.tx_id for c in candidates],
                         ["tx-0002", "tx-0003", "tx-0005"])
        by_id = {c.tx_id: c for c in candidates}
        first = by_id["tx-0002"]
        self.assertEqual((first.parent_tx_id, first.from_account, first.to_account),
                         ("tx-0001", "acc-0002", "acc-0003"))
        self.assertEqual((first.hop, first.delay_seconds, first.attributable_cents),
                         (1, 200, 60000))
        second = by_id["tx-0005"]
        self.assertEqual((second.parent_tx_id, second.hop, second.delay_seconds,
                          second.attributable_cents), ("tx-0002", 2, 300, 50000))

    def test_attribution_is_consumed_in_time_order(self):
        # acc-0002 spent 5000 below the minimum before the 30000 transfer; the
        # 60000 transfer already consumed 60000 of the 100000 root amount.
        candidates = features.trace_candidates(self.observable, Params())
        by_id = {c.tx_id: c for c in candidates}
        self.assertEqual(by_id["tx-0003"].attributable_cents, 30000)

    def test_min_amount_filter(self):
        params = Params(min_transaction_amount=40000)
        candidates = features.trace_candidates(self.observable, params)
        self.assertEqual([c.tx_id for c in candidates], ["tx-0002", "tx-0005"])

    def test_max_hops_filter(self):
        candidates = features.trace_candidates(self.observable, Params(max_hops=1))
        self.assertEqual([c.tx_id for c in candidates], ["tx-0002", "tx-0003"])

    def test_hop_window_filter(self):
        candidates = features.trace_candidates(self.observable, Params(hop_window_seconds=100))
        self.assertEqual(candidates, [])

    def test_candidate_cap(self):
        candidates = features.trace_candidates(self.observable, Params(max_candidates=1))
        self.assertEqual([c.tx_id for c in candidates], ["tx-0002"])

    def test_out_per_account_cap(self):
        params = Params(max_out_per_account=1)
        candidates = features.trace_candidates(self.observable, params)
        self.assertEqual(candidates[0].tx_id, "tx-0002")
        self.assertEqual([c.tx_id for c in candidates if c.hop == 1], ["tx-0002"])

    def test_account_features_from_window(self):
        candidates = features.trace_candidates(self.observable, Params())
        fset = features.extract(self.observable, candidates, 3600)
        by_id = {a.account_id: a for a in fset.accounts}
        self.assertEqual(set(by_id), {"acc-0002", "acc-0003", "acc-0004", "acc-0005"})

        root = by_id["acc-0002"]
        self.assertEqual(root.hop, 0)
        self.assertIsNone(root.parent_account)
        # The cycle back from acc-0003 adds a second sender to the root receiver.
        self.assertEqual(root.in_degree, 2)
        self.assertFalse(root.single_source)
        self.assertEqual((root.out_degree, root.outflow_cents, root.outflow_count),
                         (3, 95000, 3))
        self.assertEqual(root.velocity_seconds, 200)
        self.assertEqual(root.pass_through_ratio, 0.8636)
        self.assertEqual(root.retention_ratio, 0.0091)

        merchant = by_id["acc-0005"]
        self.assertEqual(merchant.hop, 1)
        self.assertEqual(merchant.in_degree, 2)
        self.assertFalse(merchant.single_source)
        self.assertEqual(merchant.outflow_count, 0)
        self.assertIsNone(merchant.velocity_seconds)
        self.assertEqual(merchant.retention_ratio, 1.0)

        mule = by_id["acc-0003"]
        self.assertEqual((mule.hop, mule.in_degree, mule.out_degree, mule.velocity_seconds),
                         (1, 1, 2, 300))
        self.assertEqual(mule.incoming_delay_seconds, 200)
        self.assertEqual(mule.parent_account, "acc-0002")
        # Both outgoing transactions in the window count as behaviour, including
        # the one the trace excluded as a cycle.
        self.assertEqual((mule.outflow_cents, mule.outflow_count), (60000, 2))
        self.assertEqual(mule.pass_through_ratio, 1.0)

    def test_tree_centrality_features(self):
        candidates = features.trace_candidates(self.observable, Params())
        fset = features.extract(self.observable, candidates, 3600)
        cf = {c.tx_id: c for c in fset.candidate_features}
        self.assertEqual(fset.total_leaves, 2)
        self.assertEqual((cf["tx-0002"].leaf_count, cf["tx-0002"].leaf_share), (1, 0.5))
        self.assertEqual((cf["tx-0003"].leaf_count, cf["tx-0003"].leaf_share), (1, 0.5))
        self.assertEqual((cf["tx-0005"].leaf_count, cf["tx-0005"].leaf_share), (1, 0.5))
        self.assertEqual(fset.children["tx-0002"], ("tx-0005",))
        self.assertEqual(fset.children["tx-0003"], ())


if __name__ == "__main__":
    unittest.main()
