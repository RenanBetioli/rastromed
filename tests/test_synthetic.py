"""Deterministic generator and ground-truth consistency tests."""

import unittest

from rastromed.model import TEMPLATES, money
from rastromed.synthetic import MIN_TX, generate


class SyntheticTests(unittest.TestCase):
    def test_same_template_and_seed_are_byte_identical(self):
        for template in TEMPLATES:
            first = generate(template, 23)
            second = generate(template, 23)
            self.assertEqual(first.sha256(), second.sha256())
            self.assertEqual(first.to_dict(), second.to_dict())
        self.assertNotEqual(generate("chain", 23).sha256(), generate("chain", 24).sha256())
        self.assertNotEqual(generate("chain", 23).sha256(), generate("fanout", 23).sha256())

    def test_unknown_template_and_bad_seed_rejected(self):
        with self.assertRaises(ValueError):
            generate("unknown", 1)
        with self.assertRaises(ValueError):
            generate("chain", True)
        with self.assertRaises(ValueError):
            generate("chain", -1)

    def test_all_templates_produce_consistent_scenarios(self):
        for template in TEMPLATES:
            for seed in (0, 1, 7, 11, 42, 99, 2024):
                scenario = generate(template, seed)
                fraud = set(scenario.truth.fraud_accounts)
                edges = set(scenario.truth.fraud_edges)
                self.assertGreaterEqual(len(fraud), 2, (template, seed))
                self.assertEqual(scenario.name, "%s-%d" % (template, seed))
                root = scenario.tx_map()[scenario.root_tx_id]
                self.assertIn(root.to_account, fraud)
                self.assertIn(root.id, edges)
                self.assertLessEqual(len(scenario.accounts), 200)
                # Truth is exactly: transactions whose receiver is a fraud account.
                for tx in scenario.transactions:
                    expected = tx.to_account in fraud and (
                        tx.from_account == scenario.victim_id or tx.from_account in fraud)
                    self.assertEqual(tx.id in edges, expected, (template, seed, tx.id))
                # Every traced fraud edge is at or above MinTransactionAmount and solvency holds.
                for tx_id in edges:
                    tx = scenario.tx_map()[tx_id]
                    self.assertGreaterEqual(tx.amount_cents, MIN_TX)
                self.assertGreater(scenario.truth.contested_cents, 0)
                self.assertEqual(scenario.truth.contested_cents, root.amount_cents)

    def test_legit_merchants_look_different_from_fraud_accounts(self):
        scenario = generate("mixed", 7)
        fraud = set(scenario.truth.fraud_accounts)
        merchants = {tx.to_account for tx in scenario.transactions
                     if tx.from_account in fraud} - fraud
        self.assertTrue(merchants, "expected at least one legit payment from the fraud network")
        incoming = {}
        for tx in scenario.transactions:
            incoming.setdefault(tx.to_account, set()).add(tx.from_account)
        for merchant in merchants:
            account = scenario.account_map()[merchant]
            self.assertNotIn(merchant, fraud)
            self.assertGreaterEqual(account.age_days, 700)
            self.assertGreaterEqual(len(incoming[merchant]), 3)

    def test_fraud_accounts_are_young_and_legit_payers_old(self):
        scenario = generate("pulverization", 11)
        fraud = set(scenario.truth.fraud_accounts)
        for account in scenario.accounts:
            if account.id in fraud:
                self.assertLess(account.age_days, 30)
            elif account.id != scenario.victim_id and account.id not in (
                    scenario.tx_map()[scenario.root_tx_id].from_account,):
                self.assertGreaterEqual(account.age_days, 600)

    def test_balances_are_non_negative_and_solvent(self):
        for template in TEMPLATES:
            scenario = generate(template, 5)
            for account in scenario.accounts:
                self.assertGreaterEqual(account.balance_cents, 0)
            for tx in scenario.transactions:
                self.assertLessEqual(tx.amount_cents, 10**9, money(tx.amount_cents))

    def test_bounded_sizes(self):
        for template in TEMPLATES:
            for seed in range(15):
                scenario = generate(template, seed)
                self.assertLessEqual(len(scenario.transactions), 200)
                self.assertLessEqual(len(scenario.accounts), 200)
                # Every fraud subtree stays within the default trace depth.
                self.assertLessEqual(len(scenario.truth.fraud_accounts), 56)


if __name__ == "__main__":
    unittest.main()
