"""Analysis pipeline orchestration and run persistence.

``analyze_scenario`` is pure and deterministic: the same scenario and params
always produce the same result (including the simulated outcomes). Ground truth
is used only inside the simulator's world model; risk, paths and policy see the
observable scenario alone. ``run_analysis`` persists one immutable run.
"""

from __future__ import annotations

from typing import Any, Optional

from . import audit, features as features_mod, paths as paths_mod, policy, \
    risk as risk_mod, simulate as simulate_mod, store
from .model import Params, Scenario, money, pct


def _build_events(scenario: Scenario, params: Params, candidates: list,
                  plan: dict[str, Any], sim: dict[str, Any]) -> list[dict[str, Any]]:
    specs: list[tuple[str, str, dict[str, Any]]] = []
    case = plan["case"]
    max_hop = max((c.hop for c in candidates), default=0)
    specs.append((
        "case_classified",
        "Case classified %s: %d candidate transactions, %d NIs, expected recoverable %s." % (
            case["decision"], case["candidate_count"], len(plan["nis"]),
            money(case["expected_cents"])),
        {"decision": case["decision"], "candidates": case["candidate_count"],
         "nis": len(plan["nis"]), "expected_cents": case["expected_cents"],
         "qualified_candidates": case["qualified_candidates"]}))
    specs.append((
        "trace_completed",
        "Trace found %d candidate transactions up to hop %d (%d leaf paths)." % (
            len(candidates), max_hop, plan["paths_total"]),
        {"candidates": len(candidates), "max_hop": max_hop,
         "leaves": plan["paths_total"], "min_transaction_amount": params.min_transaction_amount,
         "hop_window_seconds": params.hop_window_seconds, "max_hops": params.max_hops}))

    for ni in plan["nis"]:
        if ni["is_root"]:
            text = "NI #%d (root) %s -> %s: request %s (score %d)." % (
                ni["order"], ni["tx_id"], ni["to_account"],
                money(ni["requested_cents"]), ni["score"])
        else:
            text = "NI #%d %s -> %s (%s): request %s (score %d)." % (
                ni["order"], ni["tx_id"], ni["to_account"], ni["psp"],
                money(ni["requested_cents"]), ni["score"])
        specs.append(("ni_issued", text, {
            "order": ni["order"], "tx_id": ni["tx_id"], "to_account": ni["to_account"],
            "requested_cents": ni["requested_cents"], "score": ni["score"],
            "is_root": ni["is_root"]}))

    selected_paths = [p for p in plan["paths"] if p["decision"] == "notify"][:5]
    for path in selected_paths:
        specs.append((
            "path_prioritized",
            "Path #%d selected: %s (expected %s)." % (
                path["rank"], " -> ".join(path["account_chain"]),
                money(path["expected_cents"])),
            {"rank": path["rank"], "edge_ids": path["edge_ids"],
             "account_chain": path["account_chain"],
             "expected_cents": path["expected_cents"]}))

    for acceptance in sim["acceptances"]:
        if acceptance["accepted"]:
            specs.append((
                "ni_accepted",
                "NI %s accepted by %s: %s blocked on %s." % (
                    acceptance["tx_id"], acceptance["psp"],
                    money(acceptance["blocked_cents"]), acceptance["to_account"]),
                {"tx_id": acceptance["tx_id"], "to_account": acceptance["to_account"],
                 "psp": acceptance["psp"], "blocked_cents": acceptance["blocked_cents"],
                 "requested_cents": acceptance["requested_cents"]}))
            specs.append((
                "account_flagged",
                "Account %s flagged as fraudster in DICT." % acceptance["to_account"],
                {"account_id": acceptance["to_account"]}))
        else:
            specs.append((
                "ni_refused",
                "NI %s refused by %s: %s released nothing." % (
                    acceptance["tx_id"], acceptance["psp"], acceptance["to_account"]),
                {"tx_id": acceptance["tx_id"], "to_account": acceptance["to_account"],
                 "psp": acceptance["psp"]}))

    for refund in sim["refunds"]:
        amount = refund["refunded_cents"]
        if amount > 0:
            specs.append((
                "refund_processed",
                "Refund %s from %s: %s; remaining contested %s." % (
                    refund["tx_id"], refund["to_account"], money(amount),
                    money(refund["contested_remaining_cents"])),
                {"tx_id": refund["tx_id"], "to_account": refund["to_account"],
                 "amount_cents": amount, "blocked_cents": refund["blocked_cents"],
                 "remaining_contested_cents": refund["contested_remaining_cents"],
                 "reason": refund["reason"]}))
        else:
            specs.append((
                "refund_skipped",
                "Refund for %s skipped: %s." % (refund["tx_id"], refund["reason"]),
                {"tx_id": refund["tx_id"], "to_account": refund["to_account"],
                 "reason": refund["reason"]}))

    if case["decision"] == "auto_notify":
        close_text = (
            "Recovery closed: %s of %s recovered (%s), %d accounts flagged, 0 human steps." % (
                money(sim["recovered_cents"]), money(sim["contested_cents"]),
                pct(sim["recovery_fraction"]), len(sim["flagged_accounts"])))
    else:
        close_text = (
            "Recovery closed without NIs: case %s, %s of %s recovered, 0 human steps." % (
                case["decision"], money(0), money(sim["contested_cents"])))
    specs.append((
        "recovery_closed", close_text,
        {"recovered_cents": sim["recovered_cents"],
         "contested_cents": sim["contested_cents"],
         "recovery_fraction": sim["recovery_fraction"],
         "flagged_accounts": sim["flagged_accounts"]}))
    return audit.build_chain(specs)


def _build_graph(scenario: Scenario, observable, candidates, risk_result,
                 plan, sim) -> dict[str, Any]:
    account_map = observable.account_map()
    root_tx = observable.tx_map()[observable.root_tx_id]
    root_row = risk_result["by_id"][root_tx.to_account]
    ni_map = {ni["tx_id"]: ni for ni in plan["nis"]}
    accepted_map = {a["tx_id"]: a["accepted"] for a in sim["acceptances"]}
    flagged = set(sim["flagged_accounts"])

    nodes = [{
        "id": scenario.victim_id, "role": "victim", "hop": -1,
        "psp": account_map[scenario.victim_id].psp, "score": None,
        "balance_cents": account_map[scenario.victim_id].balance_cents,
        "flagged": False,
    }, {
        "id": root_tx.to_account, "role": "receiver", "hop": 0,
        "psp": root_row["psp"], "score": root_row["score"],
        "balance_cents": root_row["balance_cents"],
        "flagged": root_tx.to_account in flagged,
    }]
    seen = {scenario.victim_id, root_tx.to_account}
    for candidate in candidates:
        if candidate.to_account in seen:
            continue
        seen.add(candidate.to_account)
        row = risk_result["by_id"][candidate.to_account]
        nodes.append({
            "id": candidate.to_account, "role": "account", "hop": candidate.hop,
            "psp": row["psp"], "score": row["score"],
            "balance_cents": row["balance_cents"],
            "flagged": candidate.to_account in flagged,
        })

    edges = [{
        "tx_id": root_tx.id, "from": root_tx.from_account, "to": root_tx.to_account,
        "amount_cents": root_tx.amount_cents, "is_root": True, "candidate": False,
        "hop": 0, "score": root_row["score"],
        "ni_cents": ni_map[root_tx.id]["requested_cents"] if root_tx.id in ni_map else 0,
        "notified": root_tx.id in ni_map,
        "accepted": accepted_map.get(root_tx.id),
        "decision": "notify" if root_tx.id in ni_map else "skip",
    }]
    for candidate in candidates:
        risk = risk_result["tx"][candidate.tx_id]
        ni = ni_map.get(candidate.tx_id)
        edges.append({
            "tx_id": candidate.tx_id, "from": candidate.from_account,
            "to": candidate.to_account, "amount_cents": candidate.amount_cents,
            "is_root": False, "candidate": True, "hop": candidate.hop,
            "score": risk["score"], "ni_cents": ni["requested_cents"] if ni else 0,
            "notified": ni is not None, "accepted": accepted_map.get(candidate.tx_id),
            "decision": "notify" if ni else "skip",
        })
    return {"nodes": nodes, "edges": edges}


def analyze_scenario(scenario: Scenario, params: Optional[Params] = None,
                     world_seed: Optional[int] = None) -> dict[str, Any]:
    """Run trace -> features -> risk -> paths -> policy -> simulation."""
    if not isinstance(scenario, Scenario):
        raise ValueError("scenario object expected")
    params = params or Params()
    if not isinstance(params, Params):
        raise ValueError("params object expected")
    observable = scenario.observable()
    contested = scenario.truth.contested_cents

    candidates = features_mod.trace_candidates(observable, params)
    fset = features_mod.extract(observable, candidates, params.hop_window_seconds)
    risk_result = risk_mod.score_accounts(fset)
    ranked = paths_mod.rank_paths(fset, risk_result, observable, contested)
    plan = policy.plan(fset, risk_result, ranked, observable, params, contested)
    parent_map = {c.tx_id: c.parent_tx_id for c in candidates}
    sim = simulate_mod.run_simulation(scenario, plan, parent_map, world_seed)

    decisions: list[dict[str, Any]] = [{
        "subject_type": "case", "subject_id": "case",
        "decision": plan["case"]["decision"], "score": plan["case"]["expected_cents"],
        "reasons": plan["case"]["reasons"],
    }]
    for path in plan["paths"]:
        decisions.append({
            "subject_type": "path", "subject_id": "path-%d" % path["rank"],
            "decision": path["decision"], "score": path["expected_cents"],
            "reasons": path["reasons"],
        })
    for tx_id, item in plan["tx_decisions"].items():
        decisions.append({
            "subject_type": "tx", "subject_id": tx_id, "decision": item["decision"],
            "score": risk_result["tx"][tx_id]["score"], "reasons": item["reasons"],
        })

    accounts = sorted(risk_result["accounts"],
                      key=lambda row: (-row["score"], row["account_id"]))
    events = _build_events(scenario, params, candidates, plan, sim)
    graph = _build_graph(scenario, observable, candidates, risk_result, plan, sim)
    summary = {
        "case_decision": plan["case"]["decision"],
        "recovered_cents": sim["recovered_cents"],
        "contested_cents": sim["contested_cents"],
        "recovery_fraction": sim["recovery_fraction"],
        "flagged_count": len(sim["flagged_accounts"]),
        "ni_count": len(plan["nis"]),
        "ni_accepted_count": sum(1 for a in sim["acceptances"] if a["accepted"]),
        "path_count": len(plan["paths"]),
        "paths_total": plan["paths_total"],
        "path_selected_count": plan["case"]["selected_paths"],
        "tx_candidates": len(candidates),
        "accounts_analyzed": len(risk_result["accounts"]),
    }
    return {
        "scenario": {
            "name": scenario.name, "template": scenario.template,
            "seed": scenario.seed, "sha256": scenario.sha256(),
            "root_tx_id": scenario.root_tx_id, "victim_id": scenario.victim_id,
            "root_amount_cents": contested,
            "accounts": len(scenario.accounts),
            "transactions": len(scenario.transactions),
        },
        "params": params.to_dict(),
        "policy_mode": "automatic_deterministic",
        "case": plan["case"],
        "accounts": accounts,
        "paths": plan["paths"],
        "paths_total": plan["paths_total"],
        "nis": plan["nis"],
        "simulation": sim,
        "graph": graph,
        "summary": summary,
        "decisions": decisions,
        "events": events,
    }


def run_analysis(conn, scenario: Scenario, params: Optional[Params] = None,
                 world_seed: Optional[int] = None) -> dict[str, Any]:
    """Analyze, persist the immutable run and return it with ``id`` and events."""
    params = params or Params()
    result = analyze_scenario(scenario, params, world_seed)
    events = result["events"]
    core = {key: value for key, value in result.items() if key != "events"}
    scenario_id = store.save_scenario(conn, scenario)
    run_id = store.create_run(conn, scenario_id, params, core, events)
    full = dict(core)
    full["id"] = run_id
    full["scenario_id"] = scenario_id
    full["events"] = events
    return full


def get_run_full(conn, run_id: int) -> dict[str, Any]:
    record = store.get_run(conn, run_id)
    full = dict(record["result"])
    full["id"] = record["id"]
    full["scenario_id"] = record["scenario_id"]
    full["events"] = record["events"]
    full["events_verified"] = record["events_verified"]
    full["result_verified"] = record["result_verified"]
    return full


def ensure_scenario(conn, template: str, seed: int) -> tuple[int, Scenario]:
    """Generate (deterministically) and persist a scenario, reusing identical rows."""
    from .synthetic import generate

    scenario = generate(template, seed)
    scenario_id = store.save_scenario(conn, scenario)
    return scenario_id, scenario
