"""Deterministic, explainable automatic policy. No human step exists.

Case level: ``auto_notify`` (send NIs), ``auto_monitor`` (watch, send nothing)
or ``auto_dismiss``. Path level: ``notify`` or ``skip``. Transaction level:
``notify`` or ``skip``. Every outcome carries structured reasons, and the only
budget constraints are the configured maximum number of NIs and the top-K path
cap. The root transaction always receives an NI when the case is auto_notify,
mirroring the instauration step.
"""

from __future__ import annotations

from typing import Any

from .features import FeatureSet
from .model import Observable, Params, money

MAX_REPORTED_PATHS = 60


def _r(code: str, detail: str) -> dict[str, str]:
    return {"code": code, "detail": detail}


def _tx_facts(features: FeatureSet, risk_result: dict[str, Any],
              observable: Observable) -> dict[str, dict[str, Any]]:
    facts: dict[str, dict[str, Any]] = {}
    for candidate in features.candidates:
        risk = risk_result["tx"][candidate.tx_id]
        ni_cents = min(candidate.attributable_cents,
                       observable.balance_of(candidate.to_account))
        facts[candidate.tx_id] = {
            "score": risk["score"], "p_accept": risk["p_accept"],
            "ni_cents": ni_cents,
            "expected_cents": round(risk["p_accept"] * ni_cents),
        }
    return facts


def plan(features: FeatureSet, risk_result: dict[str, Any],
         ranked: dict[str, Any], observable: Observable, params: Params,
         contested_cents: int) -> dict[str, Any]:
    root = ranked["root"]
    facts = _tx_facts(features, risk_result, observable)
    all_paths = ranked["paths"]
    candidates = features.candidates
    max_score = max((facts[c.tx_id]["score"] for c in candidates), default=0)

    qualified = {tx_id for tx_id, fact in facts.items()
                 if fact["score"] >= params.tx_notify_min_score and fact["ni_cents"] > 0}
    potential_expected = root["expected_cents"] + sum(
        facts[tx_id]["expected_cents"] for tx_id in qualified)
    thresholds = {
        "tx_notify_min_score": params.tx_notify_min_score,
        "tx_monitor_min_score": params.tx_monitor_min_score,
        "path_notify_min_cents": params.path_notify_min_cents,
        "case_notify_min_expected_cents": params.case_notify_min_expected_cents,
        "max_transactions": params.max_transactions,
        "top_k_paths": params.top_k_paths,
    }

    case_reasons: list[dict[str, str]] = []
    if contested_cents < params.min_transaction_amount:
        case_decision = "auto_dismiss"
        case_reasons.append(_r(
            "below_minimum_amount",
            "contested %s is below MinTransactionAmount %s" % (
                money(contested_cents), money(params.min_transaction_amount))))
    elif not candidates:
        case_decision = "auto_dismiss"
        case_reasons.append(_r(
            "no_downstream_candidates",
            "no outgoing transaction after the root passed min amount, window and hops"))
    elif not qualified:
        case_reasons.append(_r(
            "no_qualified_candidates",
            "best candidate score %d vs notify threshold %d" % (
                max_score, params.tx_notify_min_score)))
        if max_score < params.tx_monitor_min_score:
            case_decision = "auto_dismiss"
            case_reasons.append(_r(
                "no_candidate_above_monitor_threshold",
                "best candidate score %d is below the monitor threshold %d" % (
                    max_score, params.tx_monitor_min_score)))
        else:
            case_decision = "auto_monitor"
    elif potential_expected < params.case_notify_min_expected_cents:
        case_decision = "auto_monitor"
        case_reasons.append(_r(
            "expected_recovery_below_threshold",
            "expected recoverable %s is below %s" % (
                money(potential_expected), money(params.case_notify_min_expected_cents))))
    else:
        case_decision = "auto_notify"
        case_reasons.append(_r(
            "qualified_candidates",
            "%d of %d candidates scored >= %d with balance to block" % (
                len(qualified), len(candidates), params.tx_notify_min_score)))
        case_reasons.append(_r(
            "expected_recovery_above_threshold",
            "expected recoverable %s >= %s" % (
                money(potential_expected), money(params.case_notify_min_expected_cents))))

    # ---- path and transaction decisions ---------------------------------
    decided_paths: list[dict[str, Any]] = []
    tx_decisions: dict[str, dict[str, Any]] = {}
    ni_plan: list[dict[str, Any]] = []
    selected_order: list[str] = []
    selected_paths: list[dict[str, Any]] = []
    attempted = 0

    if case_decision != "auto_notify":
        for path in all_paths[:MAX_REPORTED_PATHS]:
            decided = dict(path)
            decided["decision"] = "skip"
            decided["reasons"] = [_r("case_not_auto_notify",
                                     "case classified %s; no NI is issued" % case_decision)]
            decided_paths.append(decided)
        for candidate in candidates:
            tx_decisions[candidate.tx_id] = {
                "decision": "skip", "selected": False,
                "reasons": [_r("case_auto_" + case_decision.split("_")[1],
                               "case classified %s; no NI is issued" % case_decision)],
            }
    else:
        selected_set: set[str] = set()
        for path in all_paths:
            if attempted >= params.top_k_paths or len(selected_paths) >= params.top_k_paths:
                break
            weak = [edge for edge in path["edge_ids"] if edge not in qualified]
            if weak:
                details = ", ".join(
                    "%s(score=%d,blockable=%s)" % (
                        edge, facts[edge]["score"], money(facts[edge]["ni_cents"]))
                    for edge in weak)
                path["decision"] = "skip"
                path["reasons"] = [_r("weak_link", "edge(s) below notify threshold or without balance: " + details)]
                decided_paths.append(path)
                continue
            if path["expected_cents"] < params.path_notify_min_cents:
                new_txs_now = [edge for edge in path["edge_ids"] if edge not in selected_set]
                if not new_txs_now:
                    # Prefix of an already selected path: same NIs, no extra budget.
                    path["decision"] = "notify"
                    path["reasons"] = [_r("path_subsumed",
                                          "all edges already selected through a higher-ranked path")]
                    decided_paths.append(path)
                    continue
                path["decision"] = "skip"
                path["reasons"] = [_r(
                    "expected_below_threshold",
                    "expected %s < %s" % (
                        money(path["expected_cents"]), money(params.path_notify_min_cents)))]
                decided_paths.append(path)
                continue
            new_txs = [edge for edge in path["edge_ids"] if edge not in selected_set]
            if not new_txs:
                # Prefix of an already selected path: same NIs, no extra budget.
                path["decision"] = "notify"
                path["reasons"] = [_r("path_subsumed",
                                      "all edges already selected through a higher-ranked path")]
                decided_paths.append(path)
                continue
            attempted += 1
            if len(selected_order) + len(new_txs) > params.max_transactions:
                path["decision"] = "skip"
                path["reasons"] = [_r(
                    "ni_budget_exhausted",
                    "path needs %d new NIs but only %d of %d remain" % (
                        len(new_txs), params.max_transactions - len(selected_order),
                        params.max_transactions))]
                decided_paths.append(path)
                continue
            for edge in new_txs:
                selected_set.add(edge)
                selected_order.append(edge)
            path["decision"] = "notify"
            path["reasons"] = [
                _r("path_selected",
                   "rank #%d expected %s >= %s; all %d edges qualified" % (
                       path["rank"], money(path["expected_cents"]),
                       money(params.path_notify_min_cents), path["hops"])),
                _r("nis_allocated", "%d new NI(s) in this path; %d of %d used" % (
                    len(new_txs), len(selected_order), params.max_transactions)),
            ]
            decided_paths.append(path)
            selected_paths.append(path)

        if len(decided_paths) < MAX_REPORTED_PATHS:
            decided_ids = {id(p) for p in decided_paths}
            for path in all_paths:
                if len(decided_paths) >= MAX_REPORTED_PATHS:
                    break
                if id(path) in decided_ids:
                    continue
                decided = dict(path)
                decided["decision"] = "skip"
                decided["reasons"] = [_r("outside_top_k",
                                         "not evaluated after %d eligible paths (top_k_paths)" % params.top_k_paths)]
                decided_paths.append(decided)

        ni_plan.append({
            "order": 0, "tx_id": root["tx_id"], "to_account": root["to_account"],
            "psp": root["psp"], "requested_cents": root["ni_cents"],
            "score": root["score"], "p_accept": root["p_accept"], "is_root": True,
            "decision": "notify",
            "reasons": [_r("root_instauration",
                           "NI on the root transaction, limited to %s" % money(root["ni_cents"]))],
        })
        for edge in selected_order:
            fact = facts[edge]
            ni_plan.append({
                "order": len(ni_plan), "tx_id": edge,
                "to_account": next(c.to_account for c in candidates if c.tx_id == edge),
                "psp": risk_result["by_id"][next(c.to_account for c in candidates if c.tx_id == edge)]["psp"],
                "requested_cents": fact["ni_cents"], "score": fact["score"],
                "p_accept": fact["p_accept"], "is_root": False, "decision": "notify",
                "reasons": [_r("path_priority",
                               "selected by prioritized path; NI limited to %s" % money(fact["ni_cents"]))],
            })
        if not selected_paths:
            case_reasons.append(_r(
                "no_eligible_path_root_only",
                "no candidate path passed path checks; only the root NI is issued"))

        for candidate in candidates:
            fact = facts[candidate.tx_id]
            if candidate.tx_id in selected_set:
                tx_decisions[candidate.tx_id] = {
                    "decision": "notify", "selected": True,
                    "reasons": [_r("selected_by_path_policy",
                                   "on a selected priority path; NI %s" % money(fact["ni_cents"]))],
                }
            elif fact["ni_cents"] <= 0:
                tx_decisions[candidate.tx_id] = {
                    "decision": "skip", "selected": False,
                    "reasons": [_r("no_available_balance", "no balance to block at %s" % candidate.to_account)],
                }
            elif fact["score"] < params.tx_notify_min_score:
                tx_decisions[candidate.tx_id] = {
                    "decision": "skip", "selected": False,
                    "reasons": [_r("below_score_threshold",
                                   "score %d < %d" % (fact["score"], params.tx_notify_min_score))],
                }
            elif len(selected_order) >= params.max_transactions:
                tx_decisions[candidate.tx_id] = {
                    "decision": "skip", "selected": False,
                    "reasons": [_r("ni_budget_exhausted",
                                   "max_transactions %d reached" % params.max_transactions)],
                }
            else:
                tx_decisions[candidate.tx_id] = {
                    "decision": "skip", "selected": False,
                    "reasons": [_r("no_eligible_path",
                                   "qualified (%d) but no selected path carries it" % fact["score"])],
                }

    case = {
        "decision": case_decision,
        "reasons": case_reasons,
        "expected_cents": potential_expected,
        "max_candidate_score": max_score,
        "qualified_candidates": len(qualified),
        "candidate_count": len(candidates),
        "selected_paths": len(selected_paths),
        "selected_transactions": len(selected_order),
        "root": root,
        "thresholds": thresholds,
    }
    return {
        "case": case,
        "paths": decided_paths[:MAX_REPORTED_PATHS],
        "paths_total": len(all_paths),
        "tx_decisions": tx_decisions,
        "nis": ni_plan,
        "selected_paths": [p["edge_ids"] for p in selected_paths],
        "selected_tx_ids": selected_order,
    }
