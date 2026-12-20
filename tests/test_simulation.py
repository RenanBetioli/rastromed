"""Simulation tests: acceptance, continuity gating and sequential refunds."""

import copy
import unittest

from rastromed import simulate
from tests.support import find_seed, make_plan, make_scenario, ni


def med_chain():
    accounts = [
        ("acc-0001", "PSP-A", 1000, 1_000_000),
        ("acc-0002", "PSP-B", 20, 0),
        ("acc-0003", "PSP-C", 20, 20000),
        ("acc-0004", "PSP-D", 20, 5000),
        ("acc-0005", "PSP-E", 20, 60000),
    ]
    transactions = [
        ("tx-0001", "acc-0001", "acc-0002", 100000, 1000),
        ("tx-0002", "acc-0002", "acc-0003", 100000, 1060),
        ("tx-0003", "acc-0003", "acc-0004", 80000, 1120),
        ("tx-0004", "acc-0004", "acc-0005", 75000, 1180),
    ]
    return make_scenario(accounts, transactions, name="med-1", seed=1)


def chain_plan():
    return make_plan(
        [ni(0, "tx-0001", "acc-0002", 0, is_root=True),
         ni(1, "tx-0002", "acc-0003", 20000),
         ni(2, "tx-0003", "acc-0004", 5000),
         ni(3, "tx-0004", "acc-0005", 60000)],
        selected_paths=[["tx-0002", "tx-0003", "tx-0004"]])


CHAIN_PARENTS = {"tx-0002": "tx-0001", "tx-0003": "tx-0002", "tx-0004": "tx-0003"}


def by_tx(result, section):
    return {item["tx_id"]: item for item in result[section]}


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.scenario = med_chain()
        self.plan = chain_plan()

    def test_sequential_refunds_follow_deck_example(self):
        seed = find_seed(lambda s: all(
            a["accepted"] for a in
            simulate.run_simulation(self.scenario, self.plan, CHAIN_PARENTS, s)["acceptances"]))
        result = simulate.run_simulation(self.scenario, self.plan, CHAIN_PARENTS, seed)

        self.assertEqual(result["status"], "executed")
        self.assertEqual(result["refund_order"],
                         ["tx-0001", "tx-0002", "tx-0003", "tx-0004"])
        refunds = by_tx(result, "refunds")
        # Root receiver had no balance: request sent, nothing refunded.
        self.assertEqual((refunds["tx-0001"]["refunded_cents"], refunds["tx-0001"]["reason"]),
                         (0, "no_blocked_funds"))
        self.assertEqual(refunds["tx-0002"]["refunded_cents"], 20000)
        self.assertEqual(refunds["tx-0002"]["contested_remaining_cents"], 80000)
        self.assertEqual(refunds["tx-0003"]["refunded_cents"], 5000)
        self.assertEqual(refunds["tx-0003"]["contested_remaining_cents"], 75000)
        # Only 75000 of the 100000 still outstanding, although 60000 was blocked.
        self.assertEqual(refunds["tx-0004"]["refunded_cents"], 60000)
        self.assertEqual(refunds["tx-0004"]["contested_remaining_cents"], 15000)
        self.assertEqual(refunds["tx-0004"]["reason"], "refunded")
        self.assertEqual(result["recovered_cents"], 85000)
        self.assertEqual(result["recovery_fraction"], 0.85)
        self.assertEqual(result["flagged_accounts"],
                         ["acc-0002", "acc-0003", "acc-0004", "acc-0005"])

    def test_refund_cap_never_exceeds_blocked_or_contested(self):
        seed = find_seed(lambda s: all(
            a["accepted"] for a in
            simulate.run_simulation(self.scenario, self.plan, CHAIN_PARENTS, s)["acceptances"]))
        result = simulate.run_simulation(self.scenario, self.plan, CHAIN_PARENTS, seed)
        total = 0
        for refund in result["refunds"]:
            self.assertLessEqual(refund["refunded_cents"], refund["blocked_cents"])
            total += refund["refunded_cents"]
            self.assertEqual(refund["contested_remaining_cents"], 100000 - total)
            self.assertGreaterEqual(refund["contested_remaining_cents"], 0)
        self.assertLessEqual(result["recovered_cents"], result["contested_cents"])

    def test_connected_branch_rule_and_marking_even_when_disconnected(self):
        accounts = [
            ("acc-0001", "PSP-A", 1000, 1_000_000),
            ("acc-0002", "PSP-B", 20, 0),
            ("acc-0003", "PSP-C", 20, 30000),
            ("acc-0004", "PSP-D", 20, 25000),
            ("acc-0005", "PSP-E", 20, 20000),
            ("acc-0006", "PSP-F", 20, 10000),
        ]
        transactions = [
            ("tx-0001", "acc-0001", "acc-0002", 100000, 1000),
            ("tx-0002", "acc-0002", "acc-0003", 100000, 1060),
            ("tx-0003", "acc-0002", "acc-0004", 50000, 1080),
            ("tx-0004", "acc-0003", "acc-0005", 80000, 1120),
            ("tx-0005", "acc-0004", "acc-0006", 40000, 1140),
        ]
        scenario = make_scenario(accounts, transactions, name="branch-1")
        plan = make_plan(
            [ni(0, "tx-0001", "acc-0002", 0, is_root=True),
             ni(1, "tx-0002", "acc-0003", 30000),
             ni(2, "tx-0004", "acc-0005", 20000),
             ni(3, "tx-0003", "acc-0004", 25000),
             ni(4, "tx-0005", "acc-0006", 10000)],
            selected_paths=[["tx-0002", "tx-0004"], ["tx-0003", "tx-0005"]])
        parents = {"tx-0002": "tx-0001", "tx-0004": "tx-0002",
                   "tx-0003": "tx-0001", "tx-0005": "tx-0003"}

        def predicate(seed):
            accepted = {a["tx_id"]: a["accepted"] for a in
                        simulate.run_simulation(scenario, plan, parents, seed)["acceptances"]}
            return (accepted["tx-0001"] and accepted["tx-0003"]
                    and accepted["tx-0004"] and not accepted["tx-0002"])

        seed = find_seed(predicate)
        result = simulate.run_simulation(scenario, plan, parents, seed)
        refunds = by_tx(result, "refunds")
        # acc-0005 had an accepted NI and is flagged, but its branch is broken at tx-0002.
        self.assertIn("acc-0005", result["flagged_accounts"])
        self.assertEqual(refunds["tx-0004"]["connected"], False)
        self.assertEqual(refunds["tx-0004"]["refunded_cents"], 0)
        self.assertEqual(refunds["tx-0004"]["reason"], "disconnected_branch")
        self.assertEqual(refunds["tx-0003"]["refunded_cents"], 25000)
        self.assertEqual(refunds["tx-0005"]["refunded_cents"], 10000)
        self.assertEqual(result["recovered_cents"], 35000)
        self.assertEqual(result["refund_order"],
                         ["tx-0001", "tx-0002", "tx-0004", "tx-0003", "tx-0005"])

    def test_refusal_releases_nothing_and_does_not_flag(self):
        seed = find_seed(lambda s: not simulate.run_simulation(
            self.scenario, self.plan, CHAIN_PARENTS, s)["acceptances"][1]["accepted"])
        result = simulate.run_simulation(self.scenario, self.plan, CHAIN_PARENTS, seed)
        acceptances = by_tx(result, "acceptances")
        self.assertFalse(acceptances["tx-0002"]["accepted"])
        self.assertEqual(acceptances["tx-0002"]["blocked_cents"], 0)
        self.assertNotIn("acc-0003", result["flagged_accounts"])
        refunds = by_tx(result, "refunds")
        self.assertNotIn("tx-0002", refunds)

    def test_contested_amount_cap_stops_later_refunds(self):
        accounts = [
            ("acc-0001", "PSP-A", 1000, 1_000_000),
            ("acc-0002", "PSP-B", 20, 100000),
            ("acc-0003", "PSP-C", 20, 50000),
        ]
        transactions = [
            ("tx-0001", "acc-0001", "acc-0002", 100000, 1000),
            ("tx-0002", "acc-0002", "acc-0003", 50000, 1060),
        ]
        scenario = make_scenario(accounts, transactions, name="cap-1")
        plan = make_plan(
            [ni(0, "tx-0001", "acc-0002", 100000, is_root=True),
             ni(1, "tx-0002", "acc-0003", 50000)],
            selected_paths=[["tx-0002"]])
        parents = {"tx-0002": "tx-0001"}
        seed = find_seed(lambda s: all(
            a["accepted"] for a in
            simulate.run_simulation(scenario, plan, parents, s)["acceptances"]))
        result = simulate.run_simulation(scenario, plan, parents, seed)
        refunds = by_tx(result, "refunds")
        self.assertEqual(refunds["tx-0001"]["refunded_cents"], 100000)
        self.assertEqual(refunds["tx-0001"]["contested_remaining_cents"], 0)
        self.assertEqual(refunds["tx-0002"]["refunded_cents"], 0)
        self.assertEqual(refunds["tx-0002"]["reason"], "contested_amount_exhausted")
        self.assertEqual(result["recovered_cents"], 100000)
        self.assertEqual(result["recovery_fraction"], 1.0)

    def test_non_notify_case_issues_nothing(self):
        plan = make_plan([], decision="auto_monitor")
        result = simulate.run_simulation(self.scenario, plan, {}, 3)
        self.assertEqual(result["status"], "no_ni_issued")
        self.assertEqual(result["recovered_cents"], 0)
        self.assertEqual(result["flagged_accounts"], [])
        self.assertEqual(result["refunds"], [])

    def test_simulation_is_deterministic_and_order_independent(self):
        first = simulate.run_simulation(self.scenario, self.plan, CHAIN_PARENTS, 42)
        second = simulate.run_simulation(self.scenario, self.plan, CHAIN_PARENTS, 42)
        self.assertEqual(first, second)
        self.assertEqual(first["world_model"],
                         {"accept_fraud": 0.9, "accept_legit": 0.05, "seed": 42})

        # Reordering the input NI list must not change each transaction's roll.
        shuffled = copy.deepcopy(self.plan)
        shuffled["nis"] = list(reversed(shuffled["nis"]))
        other = simulate.run_simulation(self.scenario, shuffled, CHAIN_PARENTS, 42)
        first_acc = {a["tx_id"]: a["accepted"] for a in first["acceptances"]}
        other_acc = {a["tx_id"]: a["accepted"] for a in other["acceptances"]}
        self.assertEqual(first_acc, other_acc)

    def test_refund_on_legit_account_is_possible_only_if_accepted(self):
        legit = make_scenario(
            [("acc-0001", "PSP-A", 1000, 1_000_000), ("acc-0002", "PSP-B", 20, 0),
             ("acc-0003", "PSP-C", 1000, 0)],
            [("tx-0001", "acc-0001", "acc-0002", 100000, 1000),
             ("tx-0002", "acc-0002", "acc-0003", 50000, 1060)],
            fraud_accounts=("acc-0002",), fraud_edges=("tx-0001",), name="legit-1")
        plan = make_plan(
            [ni(0, "tx-0001", "acc-0002", 0, is_root=True),
             ni(1, "tx-0002", "acc-0003", 50000, is_root=False)],
            selected_paths=[["tx-0002"]])
        parents = {"tx-0002": "tx-0001"}
        seeds = []
        for seed in range(200):
            result = simulate.run_simulation(legit, plan, parents, seed)
            acceptance = by_tx(result, "acceptances")["tx-0002"]
            if acceptance["accepted"]:
                seeds.append(seed)
        self.assertTrue(seeds, "expected at least one false acceptance in 200 seeds")
        # With probability 0.05 the legit account NI is accepted and then flagged.
        self.assertLess(len(seeds), 60)


if __name__ == "__main__":
    unittest.main()
