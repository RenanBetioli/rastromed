"""Benchmark: RastroMED vs. a MED 1.0-style baseline and a label oracle.

All scenarios are synthetic and deterministic. The oracle sees ground-truth
labels to pick candidate transactions; the shipped pipeline does not. Results
only show behaviour on this generator and do not generalize to real Pix data.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Optional

from . import features as features_mod, simulate as simulate_mod
from .model import TEMPLATES, Params, Scenario, canonical_json, sha256_hex
from .service import analyze_scenario
from .synthetic import generate

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CASES = ROOT / "evaluation" / "cases.json"
DEFAULT_OUTPUT = ROOT / "evaluation" / "results.json"

BUILTIN_CASES = [
    {"name": "chain-11", "template": "chain", "seed": 11},
    {"name": "fanout-7", "template": "fanout", "seed": 7},
    {"name": "pulverization-7", "template": "pulverization", "seed": 7},
    {"name": "fast_cashout-7", "template": "fast_cashout", "seed": 7},
    {"name": "mixed-7", "template": "mixed", "seed": 7},
]


def load_cases(path: Optional[os.PathLike | str] = None) -> list[dict[str, Any]]:
    if path is None:
        path = DEFAULT_CASES
    path = Path(path)
    if not path.exists():
        return [dict(case) for case in BUILTIN_CASES]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("cannot load cases file") from exc
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError("cases file must contain a cases list")
    cases = []
    seen = set()
    for item in data["cases"]:
        if not isinstance(item, dict) or set(item) != {"name", "template", "seed"}:
            raise ValueError("invalid case entry")
        name, template, seed = item["name"], item["template"], item["seed"]
        if not isinstance(name, str) or not 1 <= len(name) <= 64:
            raise ValueError("invalid case name")
        if template not in TEMPLATES:
            raise ValueError("unknown template in cases")
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**31 - 1:
            raise ValueError("invalid seed in cases")
        if name in seen:
            raise ValueError("duplicate case name")
        seen.add(name)
        cases.append({"name": name, "template": template, "seed": seed})
    if not cases:
        raise ValueError("cases list is empty")
    if len(cases) > 200:
        raise ValueError("too many cases")
    return cases


def _metrics(scenario: Scenario, sim: dict[str, Any], ni_count: int,
             runtime_ms: float) -> dict[str, Any]:
    truth = set(scenario.truth.fraud_accounts)
    flagged = set(sim["flagged_accounts"])
    true_positives = len(truth & flagged)
    precision = (true_positives / len(flagged)) if flagged else 0.0
    recall = (true_positives / len(truth)) if truth else 0.0
    contested = scenario.truth.contested_cents
    accepted = sum(1 for a in sim["acceptances"] if a["accepted"])
    return {
        "recovered_cents": sim["recovered_cents"],
        "recovery_fraction": round(sim["recovered_cents"] / contested, 6),
        "flagged_accounts": len(flagged),
        "true_positives": true_positives,
        "flagged_precision": round(precision, 6),
        "flagged_recall": round(recall, 6),
        "ni_issued": ni_count,
        "ni_accepted": accepted,
        "runtime_ms": round(runtime_ms, 3),
    }


def _root_plan(scenario: Scenario, params: Params) -> tuple[dict[str, Any], dict]:
    observable = scenario.observable()
    root_tx = observable.tx_map()[observable.root_tx_id]
    root_account = observable.account_map()[root_tx.to_account]
    ni = {
        "order": 0, "tx_id": root_tx.id, "to_account": root_tx.to_account,
        "psp": root_account.psp,
        "requested_cents": min(root_tx.amount_cents, root_account.balance_cents),
        "score": 100, "p_accept": 1.0, "is_root": True, "decision": "notify",
        "reasons": [],
    }
    return {"case": {"decision": "auto_notify"}, "nis": [ni], "selected_paths": []}, {}


def _baseline(scenario: Scenario, params: Params) -> tuple[dict[str, Any], dict[str, Any]]:
    started = time.perf_counter()
    plan, _ = _root_plan(scenario, params)
    sim = simulate_mod.run_simulation(scenario, plan, {}, scenario.seed)
    return plan, _metrics(scenario, sim, len(plan["nis"]),
                          (time.perf_counter() - started) * 1000.0)


def _oracle(scenario: Scenario, params: Params) -> tuple[dict[str, Any], dict[str, Any]]:
    """Top-K oracle: same budget rules as the policy, but only true fraud edges."""
    started = time.perf_counter()
    observable = scenario.observable()
    plan, _ = _root_plan(scenario, params)
    candidates = features_mod.trace_candidates(observable, params)
    fraud_edges = set(scenario.truth.fraud_edges)
    parent_map = {c.tx_id: c.parent_tx_id for c in candidates}
    by_id = {c.tx_id: c for c in candidates}

    def blockable(tx_id: str) -> int:
        candidate = by_id[tx_id]
        return min(candidate.attributable_cents,
                   observable.balance_of(candidate.to_account))

    paths: list[tuple[list[str], int]] = []
    for candidate in candidates:
        chain: list[str] = []
        cursor = candidate.tx_id
        while cursor != scenario.root_tx_id:
            chain.append(cursor)
            cursor = parent_map[cursor]
        chain.reverse()
        if all(edge in fraud_edges and blockable(edge) > 0 for edge in chain):
            paths.append((chain, sum(blockable(edge) for edge in chain)))
    paths.sort(key=lambda item: (-item[1], len(item[0]), item[0]))

    selected: set[str] = set()
    order: list[str] = []
    attempted = 0
    for chain, _ in paths:
        if attempted >= params.top_k_paths:
            break
        new_edges = [edge for edge in chain if edge not in selected]
        if not new_edges:
            continue
        attempted += 1
        if len(order) + len(new_edges) > params.max_transactions:
            continue
        for edge in new_edges:
            selected.add(edge)
            order.append(edge)
        plan["selected_paths"].append(chain)

    for tx_id in order:
        candidate = by_id[tx_id]
        plan["nis"].append({
            "order": len(plan["nis"]), "tx_id": tx_id,
            "to_account": candidate.to_account,
            "psp": observable.account_map()[candidate.to_account].psp,
            "requested_cents": blockable(tx_id), "score": 100,
            "p_accept": 1.0, "is_root": False, "decision": "notify", "reasons": [],
        })
    sim = simulate_mod.run_simulation(scenario, plan, parent_map, scenario.seed)
    return plan, _metrics(scenario, sim, len(plan["nis"]),
                          (time.perf_counter() - started) * 1000.0)


def run_benchmark(cases: Optional[list[dict[str, Any]]] = None,
                  params: Optional[Params] = None) -> dict[str, Any]:
    params = params or Params()
    cases = cases if cases is not None else load_cases()
    case_rows = []
    totals = {"accounts": 0, "transactions": 0, "fraud_accounts": 0,
              "fraud_edges": 0, "contested_cents": 0}
    for case in cases:
        scenario = generate(case["template"], case["seed"])
        started = time.perf_counter()
        result = analyze_scenario(scenario, params, world_seed=scenario.seed)
        rastromed_ms = (time.perf_counter() - started) * 1000.0
        rastromed_metrics = _metrics(scenario, result["simulation"],
                                     len(result["nis"]), rastromed_ms)
        _, baseline_metrics = _baseline(scenario, params)
        _, oracle_metrics = _oracle(scenario, params)
        totals["accounts"] += len(scenario.accounts)
        totals["transactions"] += len(scenario.transactions)
        totals["fraud_accounts"] += len(scenario.truth.fraud_accounts)
        totals["fraud_edges"] += len(scenario.truth.fraud_edges)
        totals["contested_cents"] += scenario.truth.contested_cents
        case_rows.append({
            "name": case["name"], "template": case["template"], "seed": case["seed"],
            "scenario_sha256": scenario.sha256(),
            "contested_cents": scenario.truth.contested_cents,
            "fraud_accounts": len(scenario.truth.fraud_accounts),
            "strategies": {
                "rastromed": rastromed_metrics,
                "med1_baseline": baseline_metrics,
                "oracle_topk": oracle_metrics,
            },
        })

    strategy_names = ("rastromed", "med1_baseline", "oracle_topk")
    aggregates: dict[str, Any] = {}
    for strategy in strategy_names:
        rows = [case["strategies"][strategy] for case in case_rows]
        count = len(rows)
        recovered = sum(row["recovered_cents"] for row in rows)
        contested = sum(case["contested_cents"] for case in case_rows)
        fractions = [row["recovery_fraction"] for row in rows]
        aggregates[strategy] = {
            "cases": count,
            "mean_recovery_fraction": round(sum(fractions) / count, 6),
            "pooled_recovery_fraction": round(recovered / contested, 6) if contested else 0.0,
            "min_recovery_fraction": round(min(fractions), 6),
            "max_recovery_fraction": round(max(fractions), 6),
            "mean_flagged_precision": round(sum(r["flagged_precision"] for r in rows) / count, 6),
            "mean_flagged_recall": round(sum(r["flagged_recall"] for r in rows) / count, 6),
            "mean_ni_issued": round(sum(r["ni_issued"] for r in rows) / count, 3),
            "mean_runtime_ms": round(sum(r["runtime_ms"] for r in rows) / count, 3),
        }

    by_template: dict[str, Any] = {}
    for template in TEMPLATES:
        subset = [case for case in case_rows if case["template"] == template]
        if not subset:
            continue
        entry: dict[str, Any] = {"cases": len(subset)}
        for strategy in strategy_names:
            rows = [case["strategies"][strategy] for case in subset]
            entry[strategy] = {
                "mean_recovery_fraction": round(
                    sum(r["recovery_fraction"] for r in rows) / len(rows), 6),
                "mean_flagged_precision": round(
                    sum(r["flagged_precision"] for r in rows) / len(rows), 6),
                "mean_flagged_recall": round(
                    sum(r["flagged_recall"] for r in rows) / len(rows), 6),
            }
        by_template[template] = entry

    cases_blob = canonical_json(cases)
    return {
        "meta": {
            "synthetic": True,
            "disclaimer": ("Synthetic generator with fixed seeds; results do not generalize "
                           "to real payment data. Acceptance behaviour is simulated."),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "cases_sha256": sha256_hex(cases_blob),
            "params": params.to_dict(),
            "metrics": {
                "recovery_fraction": "recovered_cents / contested_cents (root amount)",
                "flagged_precision": "true fraud accounts among DICT-flagged accounts",
                "flagged_recall": "flagged fraud accounts / all ground-truth fraud accounts",
            },
        },
        "totals": totals,
        "strategies": aggregates,
        "by_template": by_template,
        "cases": case_rows,
    }


def format_summary(results: dict[str, Any]) -> str:
    lines = ["%-14s %8s %8s %8s %8s %8s %9s" % (
        "strategy", "recovery", "pooled", "precis.", "recall", "NIs", "runtime")]
    for name in ("rastromed", "med1_baseline", "oracle_topk"):
        row = results["strategies"][name]
        lines.append("%-14s %7.2f%% %7.2f%% %8.4f %8.4f %8.2f %7.2fms" % (
            name, row["mean_recovery_fraction"] * 100,
            row["pooled_recovery_fraction"] * 100, row["mean_flagged_precision"],
            row["mean_flagged_recall"], row["mean_ni_issued"], row["mean_runtime_ms"]))
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="benchmark.py",
        description="Run the RastroMED synthetic benchmark.")
    parser.add_argument("--cases", default=str(DEFAULT_CASES),
                        help="cases JSON file (default: evaluation/cases.json)")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT),
                        help="results JSON path, or '-' for stdout")
    args = parser.parse_args(argv)
    try:
        cases = load_cases(args.cases)
        results = run_benchmark(cases)
    except ValueError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    payload = json.dumps(results, indent=2, sort_keys=True, ensure_ascii=False)
    if args.output == "-":
        print(payload)
    else:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload + "\n", encoding="utf-8")
        print(format_summary(results))
        print("wrote %s" % out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
