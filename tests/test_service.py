"""End-to-end service tests: pipeline, determinism, events and persistence."""

import json
import os
import tempfile
import unittest

from rastromed import audit, service, store
from rastromed.model import Params, canonical_json
from rastromed.synthetic import generate

FORBIDDEN = ("approved_by", "approver", "reviewer", "human_review", "manual_review",
             "consent", "awaiting", "pending_approval", "approval", "approve",
             "human_approval", "needs_review", "manual_step")


def all_keys(obj):
    keys = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            keys.add(str(key).lower())
            keys |= all_keys(value)
    elif isinstance(obj, list):
        for item in obj:
            keys |= all_keys(item)
    return keys


class ServiceTests(unittest.TestCase):
    def test_analysis_is_deterministic_and_truth_free(self):
        scenario = generate("mixed", 7)
        first = service.analyze_scenario(scenario)
        second = service.analyze_scenario(scenario)
        self.assertEqual(canonical_json(first), canonical_json(second))
        blob = json.dumps(first).lower()
        for token in ("ground_truth", "fraud_accounts", "fraud_edges"):
            self.assertNotIn(token, blob)
        self.assertEqual(first["policy_mode"], "automatic_deterministic")
        keys = all_keys(first)
        for token in FORBIDDEN:
            self.assertFalse(any(token in key for key in keys), token)

    def test_summary_matches_sections(self):
        scenario = generate("fanout", 11)
        result = service.analyze_scenario(scenario)
        summary = result["summary"]
        sim = result["simulation"]
        case = result["case"]
        self.assertEqual(summary["case_decision"], case["decision"])
        self.assertEqual(summary["recovered_cents"], sim["recovered_cents"])
        self.assertEqual(summary["contested_cents"], scenario.truth.contested_cents)
        self.assertEqual(summary["flagged_count"], len(sim["flagged_accounts"]))
        self.assertEqual(summary["ni_count"], len(result["nis"]))
        self.assertEqual(summary["ni_accepted_count"],
                         sum(1 for a in sim["acceptances"] if a["accepted"]))
        self.assertLessEqual(summary["recovered_cents"], summary["contested_cents"])
        self.assertAlmostEqual(summary["recovery_fraction"],
                               round(sim["recovered_cents"] / sim["contested_cents"], 6))

        decisions = result["decisions"]
        case_rows = [d for d in decisions if d["subject_type"] == "case"]
        self.assertEqual(len(case_rows), 1)
        self.assertEqual(case_rows[0]["decision"], case["decision"])
        self.assertEqual(len([d for d in decisions if d["subject_type"] == "path"]),
                         len(result["paths"]))
        self.assertEqual(len([d for d in decisions if d["subject_type"] == "tx"]),
                         len(result["graph"]["edges"]) - 1)
        notify_txs = [d for d in decisions if d["subject_type"] == "tx"
                      and d["decision"] == "notify"]
        self.assertEqual(len(notify_txs), len(result["nis"]) - 1)

    def test_events_form_a_verified_chain(self):
        result = service.analyze_scenario(generate("mixed", 7))
        events = result["events"]
        self.assertTrue(audit.verify_chain(events))
        self.assertEqual(events[0]["type"], "case_classified")
        self.assertEqual(events[-1]["type"], "recovery_closed")
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        root_nis = [e for e in events if e["type"] == "ni_issued" and e["data"]["is_root"]]
        self.assertEqual(len(root_nis), 1)
        closed = events[-1]["data"]
        self.assertIn("0 human steps", events[-1]["message"])
        self.assertEqual(closed["recovered_cents"], result["summary"]["recovered_cents"])

    def test_world_seed_changes_only_simulation(self):
        scenario = generate("fast_cashout", 7)
        first = service.analyze_scenario(scenario, world_seed=1)
        second = service.analyze_scenario(scenario, world_seed=2)
        for key in ("case", "accounts", "paths", "nis", "decisions"):
            self.assertEqual(canonical_json(first[key]), canonical_json(second[key]), key)
        # Graph structure and NI decisions are identical; only simulated outcomes differ.
        for edge_a, edge_b in zip(first["graph"]["edges"], second["graph"]["edges"]):
            self.assertEqual({k: v for k, v in edge_a.items() if k != "accepted"},
                             {k: v for k, v in edge_b.items() if k != "accepted"})
        self.assertEqual(first["simulation"]["world_model"]["seed"], 1)
        self.assertEqual(second["simulation"]["world_model"]["seed"], 2)

    def test_monitor_case_issues_nothing(self):
        scenario = generate("mixed", 7)
        params = Params(path_notify_min_cents=10**9, case_notify_min_expected_cents=10**9)
        result = service.analyze_scenario(scenario, params)
        self.assertEqual(result["case"]["decision"], "auto_monitor")
        self.assertEqual(result["nis"], [])
        self.assertEqual(result["simulation"]["status"], "no_ni_issued")
        self.assertEqual(result["summary"]["recovered_cents"], 0)
        self.assertEqual(result["summary"]["ni_count"], 0)
        types = [e["type"] for e in result["events"]]
        self.assertEqual(types, ["case_classified", "trace_completed", "recovery_closed"])
        self.assertEqual(result["simulation"]["flagged_accounts"], [])

    def test_graph_matches_candidates_and_simulation(self):
        result = service.analyze_scenario(generate("chain", 11))
        graph = result["graph"]
        edge_by_id = {edge["tx_id"]: edge for edge in graph["edges"]}
        self.assertTrue(edge_by_id[result["scenario"]["root_tx_id"]]["is_root"])
        notified = {ni["tx_id"] for ni in result["nis"]}
        for edge in graph["edges"]:
            self.assertEqual(edge["notified"], edge["tx_id"] in notified)
            if edge["notified"]:
                self.assertIn(edge["accepted"], (True, False))
            else:
                self.assertIsNone(edge["accepted"])
        flagged = set(result["simulation"]["flagged_accounts"])
        for node in graph["nodes"]:
            self.assertEqual(node["flagged"], node["id"] in flagged)
        self.assertTrue(any(node["role"] == "victim" and node["hop"] == -1
                            for node in graph["nodes"]))


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = store.open_database(os.path.join(self.tmp.name, "db", "rm.sqlite3"))
        self.scenario = generate("mixed", 7)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_run_analysis_persists_immutable_run(self):
        run = service.run_analysis(self.db, self.scenario)
        self.assertIsInstance(run["id"], int)
        self.assertTrue(audit.verify_chain(run["events"]))

        loaded = service.get_run_full(self.db, run["id"])
        self.assertTrue(loaded["events_verified"])
        self.assertTrue(loaded["result_verified"])
        self.assertEqual(loaded["events"], run["events"])
        for key in ("case", "accounts", "paths", "nis", "simulation", "graph",
                    "summary", "decisions"):
            self.assertEqual(canonical_json(loaded[key]), canonical_json(run[key]), key)

        second = service.run_analysis(self.db, self.scenario)
        self.assertNotEqual(second["id"], run["id"])
        self.assertEqual(second["events"], run["events"])
        first_row = store.get_run(self.db, run["id"])
        second_row = store.get_run(self.db, second["id"])
        self.assertEqual(first_row["result_sha256"], second_row["result_sha256"])
        self.assertEqual(len(store.list_runs(self.db)), 2)
        json.dumps(loaded)

    def test_ensure_scenario_is_idempotent_and_scoped(self):
        first_id, first = service.ensure_scenario(self.db, "fanout", 7)
        second_id, second = service.ensure_scenario(self.db, "fanout", 7)
        self.assertEqual(first_id, second_id)
        self.assertEqual(first.sha256(), second.sha256())
        other_id, _ = service.ensure_scenario(self.db, "chain", 7)
        self.assertNotEqual(first_id, other_id)
        scenarios = store.list_scenarios(self.db)
        self.assertEqual(len(scenarios), 2)

    def test_stored_run_result_is_truth_free(self):
        run = service.run_analysis(self.db, self.scenario)
        record = store.get_run(self.db, run["id"])
        blob = canonical_json(record["result"]).lower()
        for token in ("ground_truth", "fraud_accounts", "fraud_edges"):
            self.assertNotIn(token, blob)
        self.assertEqual(record["result"]["decisions"], run["decisions"])
        self.assertNotIn("events", record["result"])


if __name__ == "__main__":
    unittest.main()
