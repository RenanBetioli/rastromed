"""Persistence, immutability and audit-chain tests for rastromed.store."""

import json
import os
import sqlite3
import stat
import tempfile
import unittest

from rastromed import audit, store
from rastromed.model import Params
from rastromed.synthetic import generate


def sample_result():
    return {
        "case": {"decision": "auto_notify"},
        "decisions": [
            {"subject_type": "case", "subject_id": "case",
             "decision": "auto_notify", "score": 1000,
             "reasons": [{"code": "qualified_candidates", "detail": "2 candidates"}]},
            {"subject_type": "tx", "subject_id": "tx-0002",
             "decision": "notify", "score": 72,
             "reasons": [{"code": "selected_by_path_policy", "detail": "on path"}]},
        ],
        "summary": {"recovered_cents": 100},
    }


def sample_events():
    return audit.build_chain([
        ("case_classified", "Case classified auto_notify.", {"decision": "auto_notify"}),
        ("recovery_closed", "Recovery closed: R$ 1.00.", {"recovered_cents": 100}),
    ])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "db", "rastromed.sqlite3")
        self.conn = store.open_database(self.path)
        self.scenario = generate("chain", 11)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_open_database_restricts_permissions(self):
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        self.assertEqual(mode, 0o600)
        dir_mode = stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode)
        self.assertEqual(dir_mode, 0o700)

    def test_scenario_roundtrip_and_idempotent_save(self):
        sid = store.save_scenario(self.conn, self.scenario)
        again = store.save_scenario(self.conn, self.scenario)
        self.assertEqual(sid, again)
        loaded = store.get_scenario(self.conn, sid)
        self.assertEqual(loaded.sha256(), self.scenario.sha256())
        self.assertEqual(loaded.truth, self.scenario.truth)

    def test_scenario_name_conflict_with_other_payload_rejected(self):
        sid = store.save_scenario(self.conn, self.scenario)
        other = generate("chain", 12)
        conflicting = other.__class__(
            name=self.scenario.name, template=other.template, seed=other.seed,
            accounts=other.accounts, transactions=other.transactions,
            root_tx_id=other.root_tx_id, victim_id=other.victim_id, truth=other.truth)
        with self.assertRaises(ValueError):
            store.save_scenario(self.conn, conflicting)
        self.assertEqual(store.get_scenario(self.conn, sid).sha256(),
                         self.scenario.sha256())

    def test_list_scenarios_summary(self):
        sid = store.save_scenario(self.conn, self.scenario)
        rows = store.list_scenarios(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], sid)
        self.assertEqual(rows[0]["name"], "chain-11")
        self.assertEqual(rows[0]["template"], "chain")
        self.assertEqual(rows[0]["seed"], 11)
        self.assertEqual(rows[0]["accounts"], len(self.scenario.accounts))
        self.assertEqual(rows[0]["transactions"], len(self.scenario.transactions))
        self.assertEqual(rows[0]["root_amount_cents"],
                         self.scenario.truth.contested_cents)

    def test_create_and_get_run(self):
        sid = store.save_scenario(self.conn, self.scenario)
        result = sample_result()
        events = sample_events()
        rid = store.create_run(self.conn, sid, Params(), result, events)
        full = store.get_run(self.conn, rid)
        self.assertEqual(full["id"], rid)
        self.assertEqual(full["scenario_id"], sid)
        self.assertEqual(full["result"], result)
        self.assertEqual(full["params"], Params().to_dict())
        self.assertEqual(full["events"], events)
        self.assertTrue(full["events_verified"])
        self.assertEqual(full["result_sha256"], audit.sha256_hex(audit.canonical_json(result)))

    def test_create_run_requires_existing_scenario(self):
        with self.assertRaises(KeyError):
            store.create_run(self.conn, 999, Params(), sample_result(), sample_events())

    def test_create_run_rejects_broken_event_chain_atomically(self):
        sid = store.save_scenario(self.conn, self.scenario)
        events = sample_events()
        events[1]["data"]["recovered_cents"] = 999999
        with self.assertRaises(ValueError):
            store.create_run(self.conn, sid, Params(), sample_result(), events)
        self.assertEqual(store.list_runs(self.conn), [])

    def test_runs_decisions_and_events_are_immutable(self):
        sid = store.save_scenario(self.conn, self.scenario)
        rid = store.create_run(self.conn, sid, Params(), sample_result(), sample_events())
        statements = [
            "UPDATE runs SET result = '{}' WHERE id = ?",
            "DELETE FROM runs WHERE id = ?",
            "UPDATE events SET message = 'x' WHERE run_id = ?",
            "DELETE FROM events WHERE run_id = ?",
            "UPDATE decisions SET decision = 'x' WHERE run_id = ?",
            "DELETE FROM decisions WHERE run_id = ?",
        ]
        for sql in statements:
            with self.assertRaises(sqlite3.DatabaseError, msg=sql):
                self.conn.execute(sql, (rid,))
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE scenarios SET payload = '{}' WHERE id = ?", (sid,))
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM scenarios WHERE id = ?", (sid,))
        self.conn.rollback()

    def test_decisions_persisted_from_result(self):
        sid = store.save_scenario(self.conn, self.scenario)
        rid = store.create_run(self.conn, sid, Params(), sample_result(), sample_events())
        rows = self.conn.execute(
            "SELECT subject_type, subject_id, decision, score, reasons FROM decisions "
            "WHERE run_id = ? ORDER BY id", (rid,)).fetchall()
        self.assertEqual([r[0] for r in rows], ["case", "tx"])
        self.assertEqual(rows[1][2], "notify")
        self.assertEqual(json.loads(rows[0][4])[0]["code"], "qualified_candidates")

    def test_tampered_event_detected_by_chain_verification(self):
        events = sample_events()
        self.assertTrue(audit.verify_chain(events))
        events[0]["message"] = "tampered"
        self.assertFalse(audit.verify_chain(events))

    def test_hostile_stored_payload_rejected_on_read(self):
        self.conn.execute(
            "INSERT INTO scenarios (name, template, seed, sha256, accounts_count, "
            "transactions_count, root_amount_cents, payload) VALUES (?, ?, ?, ?, 0, 0, 0, ?)",
            ("evil", "chain", 1, "x" * 64, '{"name":"evil"}'))
        self.conn.commit()
        evil_id = self.conn.execute(
            "SELECT id FROM scenarios WHERE name = 'evil'").fetchone()[0]
        with self.assertRaises(ValueError):
            store.get_scenario(self.conn, evil_id)

    def test_get_run_missing_raises_key_error(self):
        with self.assertRaises(KeyError):
            store.get_run(self.conn, 12345)

    def test_list_runs_filters_and_orders(self):
        sid = store.save_scenario(self.conn, self.scenario)
        first = store.create_run(self.conn, sid, Params(), sample_result(), sample_events())
        second = store.create_run(self.conn, sid, Params(), sample_result(), sample_events())
        rows = store.list_runs(self.conn, sid)
        self.assertEqual([r["id"] for r in rows], [second, first])
        self.assertEqual(rows[0]["scenario_name"], "chain-11")
        self.assertEqual(rows[0]["case_decision"], "auto_notify")
        self.assertEqual(rows[0]["recovered_cents"], 100)
        self.assertEqual(store.list_runs(self.conn, 999), [])

    def test_sql_injection_style_names_are_stored_verbatim(self):
        # The model rejects hostile names before storage; direct SQL stays parameterized.
        self.conn.execute(
            "INSERT INTO scenarios (name, template, seed, sha256, accounts_count, "
            "transactions_count, root_amount_cents, payload) VALUES (?, ?, ?, ?, 0, 0, 0, ?)",
            ("'; DROP TABLE runs; --", "chain", 1, "y" * 64, "{}"))
        self.conn.commit()
        names = [r["name"] for r in store.list_scenarios(self.conn)]
        self.assertIn("'; DROP TABLE runs; --", names)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
