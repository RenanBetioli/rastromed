"""SQLite persistence: scenarios, immutable analysis runs, decisions, audit log.

Connections are expected to be short-lived and single-threaded. Every SQL
statement uses bound parameters. Immutability is enforced twice: the API never
offers updates, and SQLite triggers abort any UPDATE/DELETE on stored rows.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any

from . import audit
from .model import Params, Scenario, canonical_json, require_int, sha256_hex

SCHEMA = """
CREATE TABLE IF NOT EXISTS scenarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    template TEXT NOT NULL,
    seed INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    accounts_count INTEGER NOT NULL,
    transactions_count INTEGER NOT NULL,
    root_amount_cents INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario_id INTEGER NOT NULL REFERENCES scenarios(id),
    params TEXT NOT NULL,
    result_sha256 TEXT NOT NULL,
    case_decision TEXT NOT NULL,
    recovered_cents INTEGER NOT NULL,
    flagged_count INTEGER NOT NULL,
    ni_count INTEGER NOT NULL,
    result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    subject_type TEXT NOT NULL CHECK (subject_type IN ('case', 'path', 'tx')),
    subject_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    score REAL,
    reasons TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    message TEXT NOT NULL,
    data TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS decisions_run ON decisions(run_id);
CREATE INDEX IF NOT EXISTS runs_scenario ON runs(scenario_id);
"""

_IMMUTABLE_TABLES = ("scenarios", "runs", "decisions", "events")

TRIGGERS = "".join(
    "CREATE TRIGGER IF NOT EXISTS {table}_no_update BEFORE UPDATE ON {table} "
    "BEGIN SELECT RAISE(ABORT, 'append-only table'); END;\n"
    "CREATE TRIGGER IF NOT EXISTS {table}_no_delete BEFORE DELETE ON {table} "
    "BEGIN SELECT RAISE(ABORT, 'append-only table'); END;\n".format(table=table)
    for table in _IMMUTABLE_TABLES
)


def open_database(path: str) -> sqlite3.Connection:
    """Open (creating if needed) a database file with 0700 dir and 0600 file."""
    path = os.path.abspath(path)
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    conn.execute("PRAGMA foreign_keys = ON")
    initialize(conn)
    return conn


def initialize(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA + TRIGGERS)
    conn.commit()


def save_scenario(conn: sqlite3.Connection, scenario: Scenario) -> int:
    if not isinstance(scenario, Scenario):
        raise ValueError("scenario object expected")
    digest = scenario.sha256()
    row = conn.execute(
        "SELECT id, sha256 FROM scenarios WHERE name = ?", (scenario.name,)).fetchone()
    if row is not None:
        if row["sha256"] == digest:
            return int(row["id"])
        raise ValueError("scenario name already exists with different content")
    cur = conn.execute(
        "INSERT INTO scenarios (name, template, seed, sha256, accounts_count, "
        "transactions_count, root_amount_cents, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (scenario.name, scenario.template, scenario.seed, digest,
         len(scenario.accounts), len(scenario.transactions),
         scenario.truth.contested_cents, canonical_json(scenario.to_dict())))
    conn.commit()
    return int(cur.lastrowid)


def get_scenario(conn: sqlite3.Connection, scenario_id: int) -> Scenario:
    scenario_id = require_int(scenario_id, "scenario_id", 1, 2**53)
    row = conn.execute(
        "SELECT sha256, payload FROM scenarios WHERE id = ?", (scenario_id,)).fetchone()
    if row is None:
        raise KeyError("scenario not found")
    try:
        data = json.loads(row["payload"])
    except (TypeError, ValueError) as exc:
        raise ValueError("stored scenario payload is not valid JSON") from exc
    scenario = Scenario.from_dict(data)
    if scenario.sha256() != row["sha256"]:
        raise ValueError("stored scenario checksum mismatch")
    return scenario


def list_scenarios(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    limit = require_int(limit, "limit", 1, 200)
    rows = conn.execute(
        "SELECT id, name, template, seed, sha256, accounts_count, transactions_count, "
        "root_amount_cents FROM scenarios ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{
        "id": row["id"], "name": row["name"], "template": row["template"],
        "seed": row["seed"], "sha256": row["sha256"],
        "accounts": row["accounts_count"],
        "transactions": row["transactions_count"],
        "root_amount_cents": row["root_amount_cents"],
    } for row in rows]


def _decision_rows(result: dict[str, Any]) -> list[tuple]:
    raw = result.get("decisions", [])
    if not isinstance(raw, list):
        raise ValueError("result decisions must be a list")
    if len(raw) > 5000:
        raise ValueError("too many decisions")
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("invalid decision row")
        subject_type = item.get("subject_type")
        subject_id = item.get("subject_id")
        decision = item.get("decision")
        reasons = item.get("reasons", [])
        score = item.get("score")
        if subject_type not in ("case", "path", "tx"):
            raise ValueError("invalid decision subject_type")
        if not isinstance(subject_id, str) or not 1 <= len(subject_id) <= 64:
            raise ValueError("invalid decision subject_id")
        if not isinstance(decision, str) or not 1 <= len(decision) <= 32:
            raise ValueError("invalid decision value")
        if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float))):
            raise ValueError("invalid decision score")
        if not isinstance(reasons, list) or len(reasons) > 100:
            raise ValueError("invalid decision reasons")
        rows.append((subject_type, subject_id, decision,
                     None if score is None else float(score), canonical_json(reasons)))
    return rows


def create_run(conn: sqlite3.Connection, scenario_id: int, params: Params,
               result: dict[str, Any], events: list[dict[str, Any]]) -> int:
    """Persist one immutable analysis run with its decisions and event chain."""
    scenario_id = require_int(scenario_id, "scenario_id", 1, 2**53)
    if not isinstance(params, Params):
        params = Params.from_dict(params)
    if not isinstance(result, dict):
        raise ValueError("result must be an object")
    if not isinstance(events, list) or not audit.verify_chain(events):
        raise ValueError("event chain is not valid")
    if conn.execute("SELECT 1 FROM scenarios WHERE id = ?", (scenario_id,)).fetchone() is None:
        raise KeyError("scenario not found")
    result_text = canonical_json(result)
    summary = result.get("summary", {})
    if not isinstance(summary, dict):
        raise ValueError("result summary must be an object")
    decision_rows = _decision_rows(result)
    try:
        with conn:
            cur = conn.execute(
                "INSERT INTO runs (scenario_id, params, result_sha256, case_decision, "
                "recovered_cents, flagged_count, ni_count, result) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (scenario_id, canonical_json(params.to_dict()), sha256_hex(result_text),
                 str(result.get("case", {}).get("decision", ""))[:32],
                 int(summary.get("recovered_cents", 0) or 0),
                 int(summary.get("flagged_count", 0) or 0),
                 int(summary.get("ni_count", 0) or 0), result_text))
            run_id = int(cur.lastrowid)
            conn.executemany(
                "INSERT INTO decisions (run_id, subject_type, subject_id, decision, score, reasons) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(run_id,) + row for row in decision_rows])
            conn.executemany(
                "INSERT INTO events (run_id, seq, type, message, data, prev_hash, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(run_id, e["seq"], e["type"], e["message"], canonical_json(e["data"]),
                  e["prev_hash"], e["hash"]) for e in events])
    except sqlite3.Error:
        raise
    return run_id


def get_run(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    run_id = require_int(run_id, "run_id", 1, 2**53)
    row = conn.execute(
        "SELECT id, scenario_id, params, result_sha256, result FROM runs WHERE id = ?",
        (run_id,)).fetchone()
    if row is None:
        raise KeyError("run not found")
    try:
        result = json.loads(row["result"])
        params = json.loads(row["params"])
    except (TypeError, ValueError) as exc:
        raise ValueError("stored run payload is not valid JSON") from exc
    decisions = []
    for item in conn.execute(
            "SELECT subject_type, subject_id, decision, score, reasons FROM decisions "
            "WHERE run_id = ? ORDER BY id", (run_id,)):
        try:
            reasons = json.loads(item["reasons"])
        except (TypeError, ValueError):
            reasons = []
        decisions.append({
            "subject_type": item["subject_type"], "subject_id": item["subject_id"],
            "decision": item["decision"], "score": item["score"], "reasons": reasons,
        })
    events = [{
        "seq": item["seq"], "type": item["type"], "message": item["message"],
        "data": json.loads(item["data"]), "prev_hash": item["prev_hash"],
        "hash": item["hash"],
    } for item in conn.execute(
        "SELECT seq, type, message, data, prev_hash, hash FROM events "
        "WHERE run_id = ? ORDER BY seq", (run_id,))]
    return {
        "id": row["id"],
        "scenario_id": row["scenario_id"],
        "params": params,
        "result": result,
        "result_sha256": row["result_sha256"],
        "result_verified": sha256_hex(canonical_json(result)) == row["result_sha256"],
        "decisions": decisions,
        "events": events,
        "events_verified": audit.verify_chain(events),
    }


def list_runs(conn: sqlite3.Connection, scenario_id: int | None = None,
              limit: int = 50) -> list[dict[str, Any]]:
    limit = require_int(limit, "limit", 1, 200)
    base = ("SELECT r.id, r.scenario_id, s.name AS scenario_name, r.case_decision, "
            "r.recovered_cents, r.flagged_count, r.ni_count, r.result_sha256 "
            "FROM runs r JOIN scenarios s ON s.id = r.scenario_id ")
    if scenario_id is None:
        rows = conn.execute(base + "ORDER BY r.id DESC LIMIT ?", (limit,)).fetchall()
    else:
        scenario_id = require_int(scenario_id, "scenario_id", 1, 2**53)
        rows = conn.execute(base + "WHERE r.scenario_id = ? ORDER BY r.id DESC LIMIT ?",
                            (scenario_id, limit)).fetchall()
    return [{
        "id": row["id"], "scenario_id": row["scenario_id"],
        "scenario_name": row["scenario_name"], "case_decision": row["case_decision"],
        "recovered_cents": row["recovered_cents"], "flagged_count": row["flagged_count"],
        "ni_count": row["ni_count"], "result_sha256": row["result_sha256"],
    } for row in rows]
