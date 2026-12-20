"""Automatic policy tests: thresholds, budgets, reasons and no human review."""

import json
import unittest

from rastromed.model import Params, canonical_json
from rastromed.synthetic import generate
from tests.support import make_scenario, run_plan
from tests.test_features import build_graph

FORBIDDEN = ("approv", "review", "human", "consent", "manual", "awaiting")


def codes(reasons):
    return [r["code"] for r in reasons]


class PolicyTests(unittest.TestCase):
    def test_default_plan_on_hand_graph(self):
        result = run_plan(build_graph(), Params())
        plan = result["plan"]
        case = plan["case"]
        self.assertEqual(case["decision"], "auto_notify")
        self.assertEqual(case["qualified_candidates"], 2)   # tx-0002 and tx-0005
        self.assertEqual(case["expected_cents"], 8160)
        self.assertEqual(plan["selected_tx_ids"], ["tx-0002", "tx-0005"])
        self.assertEqual(plan["selected_paths"], [["tx-0002", "tx-0005"]])

        nis = plan["nis"]
        self.assertEqual([(n["order"], n["tx_id"], n["requested_cents"], n["is_root"]) for n in nis],
                         [(0, "tx-0001", 1000, True),
                          (1, "tx-0002", 5000, False),
                          (2, "tx-0005", 5000, False)])
        self.assertEqual(nis[0]["to_account"], "acc-0002")
        for n in nis:
            self.assertTrue(n["reasons"])

        tx_decisions = plan["tx_decisions"]
        self.assertEqual(tx_decisions["tx-0002"]["decision"], "notify")
        self.assertEqual(tx_decisions["tx-0005"]["decision"], "notify")
        self.assertEqual(tx_decisions["tx-0003"]["decision"], "skip")
        self.assertEqual(codes(tx_decisions["tx-0003"]["reasons"]), ["below_score_threshold"])

        by_rank = {p["rank"]: p for p in plan["paths"]}
        self.assertEqual(codes(by_rank[1]["reasons"]), ["weak_link"])       # tx-0003 path
        self.assertEqual(by_rank[2]["decision"], "notify")
        self.assertEqual(codes(by_rank[2]["reasons"]), ["path_selected", "nis_allocated"])
        self.assertEqual(by_rank[3]["decision"], "notify")                  # prefix subsumed
        self.assertEqual(codes(by_rank[3]["reasons"]), ["path_subsumed"])
        self.assertEqual(plan["paths_total"], 3)

    def test_ni_budget_limits_selection(self):
        result = run_plan(build_graph(), Params(max_transactions=1))
        plan = result["plan"]
        self.assertEqual(plan["nis"][0]["tx_id"], "tx-0001")
        self.assertEqual(len(plan["nis"]), 1)
        self.assertEqual(plan["selected_tx_ids"], [])
        self.assertEqual(plan["selected_paths"], [])
        self.assertIn("ni_budget_exhausted",
                      [c for p in plan["paths"] for c in codes(p["reasons"])])
        self.assertIn("no_eligible_path_root_only", codes(plan["case"]["reasons"]))

    def test_top_k_paths_limits_attempts(self):
        result = run_plan(build_graph(), Params(top_k_paths=1))
        plan = result["plan"]
        self.assertEqual(plan["selected_paths"], [["tx-0002", "tx-0005"]])
        last = plan["paths"][-1]
        self.assertEqual(codes(last["reasons"]), ["outside_top_k"])

    def test_expected_threshold_downgrades_to_monitor(self):
        params = Params(path_notify_min_cents=100000, case_notify_min_expected_cents=100000)
        plan = run_plan(build_graph(), params)["plan"]
        self.assertEqual(plan["case"]["decision"], "auto_monitor")
        self.assertEqual(plan["nis"], [])
        self.assertIn("expected_recovery_below_threshold", codes(plan["case"]["reasons"]))
        self.assertEqual({p["decision"] for p in plan["paths"]}, {"skip"})
        self.assertEqual({c for p in plan["paths"] for c in codes(p["reasons"])},
                         {"case_not_auto_notify"})

    def test_high_thresholds_dismiss(self):
        params = Params(tx_notify_min_score=90, tx_monitor_min_score=90)
        plan = run_plan(build_graph(), params)["plan"]
        self.assertEqual(plan["case"]["decision"], "auto_dismiss")
        self.assertIn("no_candidate_above_monitor_threshold", codes(plan["case"]["reasons"]))
        self.assertEqual(plan["nis"], [])

    def test_weak_signals_monitor(self):
        params = Params(tx_notify_min_score=90, tx_monitor_min_score=25)
        plan = run_plan(build_graph(), params)["plan"]
        self.assertEqual(plan["case"]["decision"], "auto_monitor")
        self.assertIn("no_qualified_candidates", codes(plan["case"]["reasons"]))

    def test_no_candidates_dismisses(self):
        scenario = make_scenario(
            [("acc-0001", 1000, 1_000_000), ("acc-0002", 20, 5000)],
            [("tx-0001", "acc-0001", "acc-0002", 100000, 1000)],
            fraud_accounts=("acc-0002",), fraud_edges=("tx-0001",))
        plan = run_plan(scenario, Params())["plan"]
        self.assertEqual(plan["case"]["decision"], "auto_dismiss")
        self.assertEqual(codes(plan["case"]["reasons"]), ["no_downstream_candidates"])
        self.assertEqual(plan["nis"], [])
        self.assertEqual(plan["tx_decisions"], {})

    def test_below_minimum_amount_dismisses(self):
        params = Params(min_transaction_amount=500000)
        plan = run_plan(build_graph(), params)["plan"]
        self.assertEqual(plan["case"]["decision"], "auto_dismiss")
        self.assertEqual(codes(plan["case"]["reasons"]), ["below_minimum_amount"])

    def test_generated_fanout_respects_budget_and_order(self):
        scenario = generate("mixed", 7)
        plan = run_plan(scenario, Params())["plan"]
        self.assertEqual(plan["case"]["decision"], "auto_notify")
        nis = plan["nis"]
        self.assertEqual(nis[0]["tx_id"], scenario.root_tx_id)
        self.assertTrue(nis[0]["is_root"])
        self.assertEqual([n["order"] for n in nis], list(range(len(nis))))
        self.assertLessEqual(len(nis) - 1, Params().max_transactions)
        self.assertLessEqual(len(plan["selected_paths"]), Params().top_k_paths)
        for n in nis[1:]:
            self.assertGreaterEqual(n["score"], Params().tx_notify_min_score)
            self.assertGreater(n["requested_cents"], 0)
        selected = [tx_id for tx_id in plan["selected_tx_ids"]]
        self.assertEqual(len(selected), len(set(selected)))
        self.assertEqual(set(selected), {n["tx_id"] for n in nis[1:]})

    def test_plan_is_deterministic_and_has_no_human_review_fields(self):
        scenario = generate("fanout", 11)
        first = run_plan(scenario, Params())["plan"]
        second = run_plan(scenario, Params())["plan"]
        self.assertEqual(canonical_json(first), canonical_json(second))
        blob = canonical_json(first).lower()
        for token in FORBIDDEN:
            self.assertNotIn(token, blob, token)
        self.assertNotIn("approve", json.dumps(first).lower())


if __name__ == "__main__":
    unittest.main()
