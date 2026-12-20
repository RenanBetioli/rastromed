"""Harness: compare recovery policies on deterministic synthetic cases.

A policy turns the observable trace (no ground truth) into a recovery plan
(NIs, selected paths). The harness runs the same simulator for every policy,
so differences come from the policy alone. Built-in policies are allowlisted
and parameterised; this module never imports or executes user code.

Policies:
  rastromed      the shipped automatic policy (risk + path priority + thresholds)
  first_receiver MED 1.0-style baseline: NI on the root transaction only
  risk_only      heuristic: notify the highest-scoring candidates (no path logic)
  greedy         heuristic: notify the candidates with the largest blockable balance
  oracle_topk    upper bound that sees ground-truth labels; NOT deployable

The suite is synthetic (fixed seeds). Results describe the generator, not real
Pix data, and acceptance behaviour is simulated.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Optional

from . import features as features_mod, paths as paths_mod, policy, \
    risk as risk_mod, simulate as simulate_mod
from . import benchmark as benchmark_mod
from .model import TEMPLATES, Params, Scenario, canonical_json, require_int
from .synthetic import generate

HARNESS_VERSION = "0.2.0"
BENCH_VERSION = "bench-v1"
CASE_LIMIT = 200
POLICY_ORDER = ("rastromed", "first_receiver", "risk_only", "greedy", "oracle_topk")
DEFAULT_POLICIES = ("rastromed", "first_receiver", "risk_only", "greedy")

POLICY_META: dict[str, dict[str, Any]] = {
    "rastromed": {
        "label": "RastroMED",
        "kind": "policy",
        "deployable": True,
        "description": "Política automática do RastroMED: rastreio limitado, risco explicável, "
                       "priorização de caminhos e limiares explícitos. Sem revisão humana.",
    },
    "first_receiver": {
        "label": "MED 1.0 (só o primeiro recebedor)",
        "kind": "baseline",
        "deployable": True,
        "description": "Baseline: emite NI apenas sobre a transação raiz e ignora o que saiu dela.",
    },
    "risk_only": {
        "label": "Só risco (top-N por score)",
        "kind": "heuristic",
        "deployable": True,
        "description": "Heurística: notifica os candidatos com maior score de risco, até o "
                       "limite de NIs, sem exigir caminho contínuo.",
    },
    "greedy": {
        "label": "Guloso por saldo",
        "kind": "heuristic",
        "deployable": True,
        "description": "Heurística: notifica os candidatos com maior valor bloqueável "
                       "(min(apropriado, saldo)), ignorando continuidade e risco.",
    },
    "oracle_topk": {
        "label": "Oráculo (vê os rótulos)",
        "kind": "oracle",
        "deployable": False,
        "description": "Referência com rótulos: conhece quais contas são fraudulentas e prioriza "
                       "arestas verdadeiras com saldo, sob o mesmo orçamento de NIs/top-k e as "
                       "mesmas regras de devolução. Não é um teto estrito nem uma política implantável.",
    },
}

EDITABLE_PARAMS = {
    "tx_notify_min_score": (0, 100),
    "tx_monitor_min_score": (0, 100),
    "path_notify_min_cents": (0, 10**11),
    "case_notify_min_expected_cents": (0, 10**11),
    "max_transactions": (1, 100),
    "top_k_paths": (1, 50),
    "max_hops": (1, 12),
    "min_transaction_amount": (1, 10**10),
}

DISCLAIMER = ("Synthetic generator with fixed seeds; results describe this harness and do "
              "not generalize to real payment data. Acceptance behaviour is simulated.")


def validate_policies(policies: Any) -> list[str]:
    if not isinstance(policies, (list, tuple)) or not policies:
        raise ValueError("policies must be a non-empty list")
    if len(policies) > len(POLICY_ORDER):
        raise ValueError("too many policies")
    seen: list[str] = []
    for name in policies:
        if not isinstance(name, str) or name not in POLICY_META:
            raise ValueError("unknown policy")
        if name in seen:
            raise ValueError("duplicate policy")
        seen.append(name)
    return seen


def validate_param_overrides(overrides: Any) -> dict[str, int]:
    if not isinstance(overrides, dict):
        raise ValueError("params must be an object")
    clean: dict[str, int] = {}
    for key, value in overrides.items():
        if key not in EDITABLE_PARAMS:
            raise ValueError("unknown parameter: %s" % key)
        low, high = EDITABLE_PARAMS[key]
        clean[key] = require_int(value, key, low, high)
    if ("tx_notify_min_score" in clean and "tx_monitor_min_score" not in clean
            and clean["tx_notify_min_score"] < Params().tx_monitor_min_score):
        raise ValueError("tx_monitor_min_score cannot exceed tx_notify_min_score")
    if ("tx_monitor_min_score" in clean and "tx_notify_min_score" not in clean
            and clean["tx_monitor_min_score"] > Params().tx_notify_min_score):
        raise ValueError("tx_monitor_min_score cannot exceed tx_notify_min_score")
    return clean


def params_from_overrides(overrides: Optional[dict[str, Any]] = None) -> Params:
    clean = validate_param_overrides({} if overrides is None else overrides)
    base = Params().to_dict()
    base.update(clean)
    return Params(**base)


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


def _prepare(scenario: Scenario, params: Params) -> dict[str, Any]:
    observable = scenario.observable()
    candidates = features_mod.trace_candidates(observable, params)
    fset = features_mod.extract(observable, candidates, params.hop_window_seconds)
    risk_result = risk_mod.score_accounts(fset)
    ranked = paths_mod.rank_paths(fset, risk_result, observable,
                                  scenario.truth.contested_cents)
    return {"observable": observable, "candidates": candidates, "features": fset,
            "risk": risk_result, "ranked": ranked,
            "parent_map": {c.tx_id: c.parent_tx_id for c in candidates}}


def _facts(prepared: dict[str, Any]) -> dict[str, dict[str, Any]]:
    observable = prepared["observable"]
    facts: dict[str, dict[str, Any]] = {}
    for candidate in prepared["candidates"]:
        risk = prepared["risk"]["tx"][candidate.tx_id]
        ni_cents = min(candidate.attributable_cents,
                       observable.balance_of(candidate.to_account))
        facts[candidate.tx_id] = {
            "score": risk["score"], "p_accept": risk["p_accept"],
            "ni_cents": ni_cents, "expected_cents": round(risk["p_accept"] * ni_cents),
        }
    return facts


def _base_plan(prepared: dict[str, Any]) -> dict[str, Any]:
    root = prepared["ranked"]["root"]
    return {
        "case": {"decision": "auto_notify", "reasons": []},
        "nis": [{
            "order": 0, "tx_id": root["tx_id"], "to_account": root["to_account"],
            "psp": root["psp"], "requested_cents": root["ni_cents"],
            "score": root["score"], "p_accept": root["p_accept"], "is_root": True,
            "decision": "notify", "reasons": [],
        }],
        "selected_paths": [],
    }


def _append_plan(plan: dict[str, Any], prepared: dict[str, Any],
                 chosen: list[tuple[Any, dict[str, Any], str]]) -> None:
    """chosen: list of (candidate, fact, path_label) in priority order."""
    observable = prepared["observable"]
    account_map = observable.account_map()
    for candidate, fact, _label in chosen:
        plan["nis"].append({
            "order": len(plan["nis"]), "tx_id": candidate.tx_id,
            "to_account": candidate.to_account,
            "psp": account_map[candidate.to_account].psp,
            "requested_cents": fact["ni_cents"], "score": fact["score"],
            "p_accept": fact["p_accept"], "is_root": False, "decision": "notify",
            "reasons": [],
        })
        plan["selected_paths"].append([candidate.tx_id])


def _plan_rastromed(scenario: Scenario, prepared: dict[str, Any],
                    params: Params) -> dict[str, Any]:
    return policy.plan(prepared["features"], prepared["risk"], prepared["ranked"],
                       prepared["observable"], params, scenario.truth.contested_cents)


def _plan_first_receiver(scenario: Scenario, prepared: dict[str, Any],
                         params: Params) -> dict[str, Any]:
    del scenario, params
    return _base_plan(prepared)


def _plan_risk_only(scenario: Scenario, prepared: dict[str, Any],
                    params: Params) -> dict[str, Any]:
    del scenario
    facts = _facts(prepared)
    qualified = [c for c in prepared["candidates"]
                 if facts[c.tx_id]["score"] >= params.tx_notify_min_score
                 and facts[c.tx_id]["ni_cents"] > 0]
    qualified.sort(key=lambda c: (-facts[c.tx_id]["score"],
                                  -facts[c.tx_id]["expected_cents"], c.tx_id))
    chosen = [(c, facts[c.tx_id], "score") for c in qualified[:params.max_transactions]]
    plan = _base_plan(prepared)
    _append_plan(plan, prepared, chosen)
    return plan


def _plan_greedy(scenario: Scenario, prepared: dict[str, Any],
                 params: Params) -> dict[str, Any]:
    del scenario
    facts = _facts(prepared)
    blockable = [c for c in prepared["candidates"] if facts[c.tx_id]["ni_cents"] > 0]
    blockable.sort(key=lambda c: (-facts[c.tx_id]["ni_cents"], -facts[c.tx_id]["score"], c.tx_id))
    chosen = [(c, facts[c.tx_id], "balance") for c in blockable[:params.max_transactions]]
    plan = _base_plan(prepared)
    _append_plan(plan, prepared, chosen)
    return plan


def _plan_oracle(scenario: Scenario, prepared: dict[str, Any],
                 params: Params) -> dict[str, Any]:
    """Top-K oracle: same budget rules, but only true fraud edges."""
    facts = _facts(prepared)
    fraud_edges = set(scenario.truth.fraud_edges)
    parent_map = prepared["parent_map"]
    by_id = {c.tx_id: c for c in prepared["candidates"]}
    paths: list[tuple[list[str], int]] = []
    for candidate in prepared["candidates"]:
        chain: list[str] = []
        cursor = candidate.tx_id
        while cursor != scenario.root_tx_id:
            chain.append(cursor)
            cursor = parent_map[cursor]
        chain.reverse()
        if all(edge in fraud_edges and facts[edge]["ni_cents"] > 0 for edge in chain):
            paths.append((chain, sum(facts[edge]["ni_cents"] for edge in chain)))
    paths.sort(key=lambda item: (-item[1], len(item[0]), item[0]))

    plan = _base_plan(prepared)
    selected: set[str] = set()
    attempted = 0
    for chain, _ in paths:
        if attempted >= params.top_k_paths:
            break
        new_edges = [edge for edge in chain if edge not in selected]
        if not new_edges:
            continue
        attempted += 1
        if len(plan["nis"]) - 1 + len(new_edges) > params.max_transactions:
            continue
        for edge in new_edges:
            selected.add(edge)
            candidate = by_id[edge]
            fact = facts[edge]
            fact_public = {"score": 100, "p_accept": 1.0,
                           "ni_cents": fact["ni_cents"], "expected_cents": fact["ni_cents"]}
            _append_plan(plan, prepared, [(candidate, fact_public, "oracle")])
        plan["selected_paths"][-len(new_edges):] = [list(chain)]
    return plan


PLANNERS = {
    "rastromed": _plan_rastromed,
    "first_receiver": _plan_first_receiver,
    "risk_only": _plan_risk_only,
    "greedy": _plan_greedy,
    "oracle_topk": _plan_oracle,
}


def _run_policy(scenario: Scenario, prepared: dict[str, Any], name: str,
                params: Params) -> dict[str, Any]:
    started = time.perf_counter()
    plan = PLANNERS[name](scenario, prepared, params)
    sim = simulate_mod.run_simulation(scenario, plan, prepared["parent_map"], scenario.seed)
    runtime_ms = (time.perf_counter() - started) * 1000.0
    return _metrics(scenario, sim, len(plan["nis"]), runtime_ms)


def _aggregate(case_rows: list[dict[str, Any]], policy_name: str) -> dict[str, Any]:
    rows = [case["policies"][policy_name] for case in case_rows]
    count = len(rows)
    recovered = sum(row["recovered_cents"] for row in rows)
    contested = sum(case["contested_cents"] for case in case_rows)
    fractions = [row["recovery_fraction"] for row in rows]
    return {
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


def run_harness(policies: Optional[list[str]] = None,
                cases: Optional[list[dict[str, Any]]] = None,
                params: Optional[Params] = None,
                suite_name: Optional[str] = None) -> dict[str, Any]:
    params = params or Params()
    if not isinstance(params, Params):
        raise ValueError("params object expected")
    names = validate_policies(list(policies) if policies is not None else list(DEFAULT_POLICIES))
    if cases is None:
        cases = benchmark_mod.load_cases()
        suite_name = suite_name or BENCH_VERSION
    if not isinstance(cases, list) or not cases or len(cases) > CASE_LIMIT:
        raise ValueError("invalid cases list")
    suite_name = suite_name or "custom"
    if not isinstance(suite_name, str) or not 1 <= len(suite_name) <= 64:
        raise ValueError("invalid suite name")

    case_rows: list[dict[str, Any]] = []
    totals = {"accounts": 0, "transactions": 0, "fraud_accounts": 0,
              "fraud_edges": 0, "contested_cents": 0}
    for case in cases:
        scenario = generate(case["template"], case["seed"])
        prepared = _prepare(scenario, params)
        row = {
            "name": case["name"], "template": case["template"], "seed": case["seed"],
            "scenario_sha256": scenario.sha256(),
            "contested_cents": scenario.truth.contested_cents,
            "fraud_accounts": len(scenario.truth.fraud_accounts),
            "policies": {name: _run_policy(scenario, prepared, name, params) for name in names},
        }
        totals["accounts"] += len(scenario.accounts)
        totals["transactions"] += len(scenario.transactions)
        totals["fraud_accounts"] += len(scenario.truth.fraud_accounts)
        totals["fraud_edges"] += len(scenario.truth.fraud_edges)
        totals["contested_cents"] += scenario.truth.contested_cents
        case_rows.append(row)

    aggregates = {name: _aggregate(case_rows, name) for name in names}
    leaderboard = []
    for rank, name in enumerate(sorted(
            names, key=lambda n: (-aggregates[n]["mean_recovery_fraction"], names.index(n))), start=1):
        leaderboard.append({
            "rank": rank, "policy": name, **POLICY_META[name], **aggregates[name],
        })

    by_template: dict[str, Any] = {}
    for template in TEMPLATES:
        subset = [case for case in case_rows if case["template"] == template]
        if not subset:
            continue
        entry: dict[str, Any] = {"cases": len(subset)}
        for name in names:
            rows = [case["policies"][name] for case in subset]
            entry[name] = {
                "mean_recovery_fraction": round(
                    sum(r["recovery_fraction"] for r in rows) / len(rows), 6),
                "mean_flagged_precision": round(
                    sum(r["flagged_precision"] for r in rows) / len(rows), 6),
                "mean_flagged_recall": round(
                    sum(r["flagged_recall"] for r in rows) / len(rows), 6),
            }
        by_template[template] = entry

    cases_blob = canonical_json([
        {"name": c["name"], "template": c["template"], "seed": c["seed"]} for c in cases])
    cases_sha = hashlib.sha256(cases_blob.encode("utf-8")).hexdigest()
    return {
        "meta": {
            "harness": "rastromed-harness",
            "harness_version": HARNESS_VERSION,
            "bench": suite_name,
            "synthetic": True,
            "disclaimer": DISCLAIMER,
            "cases_sha256": cases_sha,
            "params": params.to_dict(),
            "policies": [
                {"policy": name, **POLICY_META[name], **aggregates[name]} for name in names
            ],
            "leaderboard_order": [row["policy"] for row in leaderboard],
            "metrics": {
                "recovery_fraction": "recovered_cents / contested_cents (root amount)",
                "flagged_precision": "true fraud accounts among DICT-flagged accounts",
                "flagged_recall": "flagged fraud accounts / all ground-truth fraud accounts",
            },
        },
        "suite": {"name": suite_name, "cases": len(cases), **totals},
        "totals": totals,
        "leaderboard": leaderboard,
        "by_template": by_template,
        "cases": case_rows,
    }


def list_policies() -> list[dict[str, Any]]:
    return [{"policy": name, **POLICY_META[name]} for name in POLICY_ORDER]


def format_summary(report: dict[str, Any]) -> str:
    names = [item["policy"] for item in report["leaderboard"]]
    width = max(14, max((len(item["label"]) for item in report["leaderboard"]), default=14))
    lines = ["%-*s %9s %9s %8s %8s %7s %9s" % (
        width, "policy", "recovery", "pooled", "precis.", "recall", "NIs", "runtime")]
    for item in report["leaderboard"]:
        lines.append("%-*s %8.2f%% %8.2f%% %8.4f %8.4f %7.2f %7.2fms" % (
            width, item["label"], item["mean_recovery_fraction"] * 100,
            item["pooled_recovery_fraction"] * 100, item["mean_flagged_precision"],
            item["mean_flagged_recall"], item["mean_ni_issued"], item["mean_runtime_ms"]))
    del names
    lines.append("suite %s · %d cases · synthetic · not a real-world estimate" % (
        report["suite"]["name"], report["suite"]["cases"]))
    return "\n".join(lines)


def write_report(report: dict[str, Any], output: str | Path) -> Path:
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return path
