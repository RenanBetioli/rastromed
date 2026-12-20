"""Validation and serialization tests for the domain model."""

import unittest

from rastromed.model import (
    Account, GroundTruth, MAX_ACCOUNTS, Params, Scenario, Transaction, money,
    pct,
)
from rastromed.synthetic import generate


class ModelTests(unittest.TestCase):
    def test_money_and_pct_formatting(self):
        self.assertEqual(money(123456), "R$ 1,234.56")
        self.assertEqual(money(5), "R$ 0.05")
        self.assertEqual(money(0), "R$ 0.00")
        self.assertEqual(money(-250), "-R$ 2.50")
        self.assertEqual(pct(0.852), "85.2%")

    def test_account_rejects_bad_values(self):
        for args in (
            ("Bad ID", "PSP-A", 10, 0),
            ("acc-0001", "psp lower", 10, 0),
            ("acc-0001", "PSP-A", -1, 0),
            ("acc-0001", "PSP-A", 10, -5),
            ("acc-0001", "PSP-A", 10, True),
            ("acc-0001", "PSP-A", "10", 0),
        ):
            with self.assertRaises(ValueError, msg=str(args)):
                Account(*args)

    def test_transaction_rejects_bad_values(self):
        with self.assertRaises(ValueError):
            Transaction("tx-0001", "acc-0001", "acc-0001", 100, 1)
        with self.assertRaises(ValueError):
            Transaction("tx-0001", "acc-0001", "acc-0002", 0, 1)
        with self.assertRaises(ValueError):
            Transaction("tx-0001", "acc-0001", "acc-0002", True, 1)
        with self.assertRaises(ValueError):
            Transaction("tx-0001", "acc-0001", "acc-0002", 10**13, 1)
        with self.assertRaises(ValueError):
            Transaction("tx-0001", "acc-0001", "acc-0002", 100, -1)
        with self.assertRaises(ValueError):
            Transaction("../tx", "acc-0001", "acc-0002", 100, 1)

    def test_ground_truth_rejects_duplicates(self):
        with self.assertRaises(ValueError):
            GroundTruth(("acc-0002", "acc-0002"), ("tx-0001",), 100)
        with self.assertRaises(ValueError):
            GroundTruth(("acc-0002",), ("tx-0001", "tx-0001"), 100)

    def test_generated_scenario_roundtrip_is_stable(self):
        scenario = generate("mixed", 7)
        data = scenario.to_dict()
        again = Scenario.from_dict(data)
        self.assertEqual(again.sha256(), scenario.sha256())
        self.assertEqual(again.to_dict(), data)
        self.assertEqual(scenario.observable().name, scenario.name)

    def test_observable_has_no_ground_truth(self):
        scenario = generate("fanout", 7)
        observable = scenario.observable()
        self.assertFalse(hasattr(observable, "truth"))
        self.assertEqual(set(observable.__slots__),
                         {"name", "template", "seed", "accounts", "transactions",
                          "root_tx_id", "victim_id"})

    def test_scenario_from_dict_rejects_hostile_input(self):
        base = generate("chain", 11).to_dict()
        hostile = []
        extra = dict(base)
        extra["extra"] = 1
        hostile.append(extra)
        missing = dict(base)
        del missing["ground_truth"]
        hostile.append(missing)
        bool_seed = dict(base)
        bool_seed["seed"] = True
        hostile.append(bool_seed)
        bad_accounts = dict(base)
        bad_accounts["accounts"] = "not-a-list"
        hostile.append(bad_accounts)
        oversized = dict(base)
        oversized["accounts"] = base["accounts"] * (MAX_ACCOUNTS + 2)
        hostile.append(oversized)
        bad_tx = dict(base)
        bad_tx["transactions"] = [dict(base["transactions"][0], amount_cents=-5)]
        hostile.append(bad_tx)
        for data in hostile:
            with self.assertRaises(ValueError):
                Scenario.from_dict(data)
        with self.assertRaises(ValueError):
            Scenario.from_dict([])

    def test_scenario_rejects_inconsistent_truth(self):
        base = generate("chain", 11).to_dict()
        wrong_amount = dict(base)
        wrong_amount["ground_truth"] = dict(base["ground_truth"], contested_cents=1234567)
        with self.assertRaises(ValueError):
            Scenario.from_dict(wrong_amount)
        unknown = dict(base)
        unknown["ground_truth"] = dict(base["ground_truth"],
                                       fraud_accounts=base["ground_truth"]["fraud_accounts"] + ["acc-9999"])
        with self.assertRaises(ValueError):
            Scenario.from_dict(unknown)
        victim_fraud = dict(base)
        victim_fraud["ground_truth"] = dict(
            base["ground_truth"],
            fraud_accounts=base["ground_truth"]["fraud_accounts"] + [base["victim_id"]])
        with self.assertRaises(ValueError):
            Scenario.from_dict(victim_fraud)

    def test_params_validation(self):
        self.assertEqual(Params.from_dict(Params().to_dict()), Params())
        with self.assertRaises(ValueError):
            Params(tx_monitor_min_score=90, tx_notify_min_score=40)
        with self.assertRaises(ValueError):
            Params(max_transactions=0)
        with self.assertRaises(ValueError):
            Params(max_transactions=True)
        with self.assertRaises(ValueError):
            Params.from_dict({"max_transactions": 5})
        with self.assertRaises(ValueError):
            Params.from_dict(dict(Params().to_dict(), extra=1))
        with self.assertRaises(ValueError):
            Params(max_hops=99)


if __name__ == "__main__":
    unittest.main()
