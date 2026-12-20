"""Transparent additive risk scoring.

Two layers, each capped, so the final 0-100 score is explainable:

* account risk (max 90): own behaviour (max 55) plus network position (max 35);
* transaction risk (max 100): receiver account risk plus path centrality (max 10).

Every contribution is emitted with a code, points and a short explanation, so a
decision can be read back without re-running the model. The score is not a
probability by itself; the policy maps it linearly into a bounded belief
(``p_accept``) when ranking expected recovery.
"""

from __future__ import annotations

from typing import Any

from .features import AccountFeature, FeatureSet

# Account behaviour weights (sum 55).
W_NEW_ACCOUNT = 10
W_FAST_OUTFLOW = 15
W_FAN_OUT = 10
W_PASS_THROUGH = 10
W_FRACTIONATION = 5
W_LOW_RETENTION = 5
# Network position weights (sum 35).
W_SINGLE_SOURCE = 10
W_DEPTH = 10
W_FAST_INFLOW = 10
W_UPSTREAM_RISK = 5
# Transaction layer (max 10).
W_PATH_CENTRALITY = 10

MAX_ACCOUNT_SCORE = 90
MAX_TX_SCORE = 100
P_ACCEPT_MIN = 0.05
P_ACCEPT_MAX = 0.95


def _contribution(code: str, points: int, detail: str) -> dict[str, Any]:
    return {"code": code, "points": int(points), "detail": detail}


def _own_contributions(f: AccountFeature) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if f.age_days < 30:
        out.append(_contribution("new_account", W_NEW_ACCOUNT,
                                 "account opened %d days ago (<30)" % f.age_days))
    elif f.age_days < 90:
        out.append(_contribution("new_account", 6,
                                 "account opened %d days ago (<90)" % f.age_days))
    if f.velocity_seconds is not None:
        if f.velocity_seconds <= 1800:
            out.append(_contribution("fast_outflow", W_FAST_OUTFLOW,
                                     "first outflow %ds after inflow (<=30min)" % f.velocity_seconds))
        elif f.velocity_seconds <= 7200:
            out.append(_contribution("fast_outflow", 9,
                                     "first outflow %ds after inflow (<=2h)" % f.velocity_seconds))
        elif f.velocity_seconds <= 21600:
            out.append(_contribution("fast_outflow", 4,
                                     "first outflow %ds after inflow (<=6h)" % f.velocity_seconds))
    if f.out_degree >= 5:
        out.append(_contribution("fan_out", W_FAN_OUT,
                                 "sends to %d distinct accounts in window" % f.out_degree))
    elif f.out_degree >= 3:
        out.append(_contribution("fan_out", 6,
                                 "sends to %d distinct accounts in window" % f.out_degree))
    elif f.out_degree >= 2:
        out.append(_contribution("fan_out", 3,
                                 "sends to %d distinct accounts in window" % f.out_degree))
    if f.pass_through_ratio >= 0.85:
        out.append(_contribution("pass_through", W_PASS_THROUGH,
                                 "%.0f%% of inflow forwarded in window" % (f.pass_through_ratio * 100)))
    elif f.pass_through_ratio >= 0.60:
        out.append(_contribution("pass_through", 6,
                                 "%.0f%% of inflow forwarded in window" % (f.pass_through_ratio * 100)))
    elif f.pass_through_ratio >= 0.35:
        out.append(_contribution("pass_through", 3,
                                 "%.0f%% of inflow forwarded in window" % (f.pass_through_ratio * 100)))
    if f.outflow_count >= 3 and f.inflow_cents > 0:
        share = f.mean_outflow_cents / f.inflow_cents
        if share <= 0.30:
            out.append(_contribution("fractionation", W_FRACTIONATION,
                                     "%d outflows averaging %.0f%% of inflow" % (f.outflow_count, share * 100)))
        elif share <= 0.45:
            out.append(_contribution("fractionation", 3,
                                     "%d outflows averaging %.0f%% of inflow" % (f.outflow_count, share * 100)))
    if f.retention_ratio <= 0.10:
        out.append(_contribution("low_retention", W_LOW_RETENTION,
                                 "only %.0f%% of inflow still on balance" % (f.retention_ratio * 100)))
    elif f.retention_ratio <= 0.25:
        out.append(_contribution("low_retention", 3,
                                 "only %.0f%% of inflow still on balance" % (f.retention_ratio * 100)))
    return out


def _network_contributions(f: AccountFeature, parent_score: int | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if f.single_source:
        out.append(_contribution("single_source", W_SINGLE_SOURCE,
                                 "all inflows come from a single sender"))
    if f.hop >= 1:
        out.append(_contribution("depth", W_DEPTH,
                                 "%d transaction hop(s) away from the root" % f.hop))
    if f.hop >= 1:
        if f.incoming_delay_seconds <= 900:
            out.append(_contribution("fast_inflow", W_FAST_INFLOW,
                                     "received %ds after the parent outflow (<=15min)" % f.incoming_delay_seconds))
        elif f.incoming_delay_seconds <= 3600:
            out.append(_contribution("fast_inflow", 6,
                                     "received %ds after the parent outflow (<=1h)" % f.incoming_delay_seconds))
        elif f.incoming_delay_seconds <= 14400:
            out.append(_contribution("fast_inflow", 3,
                                     "received %ds after the parent outflow (<=4h)" % f.incoming_delay_seconds))
    if parent_score is not None:
        if parent_score >= 50:
            out.append(_contribution("upstream_risk", W_UPSTREAM_RISK,
                                     "sender account risk %d (>=50)" % parent_score))
        elif parent_score >= 30:
            out.append(_contribution("upstream_risk", 3,
                                     "sender account risk %d (>=30)" % parent_score))
    return out


def _centrality_points(leaf_share: float) -> int:
    if leaf_share >= 0.25:
        return W_PATH_CENTRALITY
    if leaf_share >= 0.10:
        return 5
    if leaf_share >= 0.03:
        return 2
    return 0


def p_from_score(score: int) -> float:
    return min(P_ACCEPT_MAX, max(P_ACCEPT_MIN, score / 100.0))


def score_accounts(features: FeatureSet) -> dict[str, Any]:
    """Score every reachable account and every candidate transaction."""
    scores: dict[str, int] = {}
    rows: list[dict[str, Any]] = []
    for account in features.accounts:
        parent_score = scores.get(account.parent_account) if account.parent_account else None
        contributions = _own_contributions(account) + _network_contributions(account, parent_score)
        score = min(MAX_ACCOUNT_SCORE, sum(item["points"] for item in contributions))
        scores[account.account_id] = score
        rows.append({
            "account_id": account.account_id,
            "psp": account.psp,
            "age_days": account.age_days,
            "hop": account.hop,
            "score": score,
            "contributions": contributions,
            "balance_cents": account.balance_cents,
            "inflow_cents": account.inflow_cents,
            "outflow_cents": account.outflow_cents,
            "outflow_count": account.outflow_count,
            "in_degree": account.in_degree,
            "out_degree": account.out_degree,
            "pass_through": account.pass_through_ratio,
            "retention": account.retention_ratio,
            "velocity_seconds": account.velocity_seconds,
            "single_source": account.single_source,
        })

    tx_risks: dict[str, dict[str, Any]] = {}
    for cf in features.candidate_features:
        account_score = scores[cf.to_account]
        centrality = _centrality_points(cf.leaf_share)
        score = min(MAX_TX_SCORE, account_score + centrality)
        contributions = [
            _contribution("account_risk", account_score,
                          "receiver %s account risk score" % cf.to_account),
        ]
        if centrality:
            contributions.append(_contribution(
                "path_centrality", centrality,
                "edge carries %d of %d traced leaf paths (%.1f%%)" % (
                    cf.leaf_count, features.total_leaves, cf.leaf_share * 100)))
        tx_risks[cf.tx_id] = {
            "score": score,
            "contributions": contributions,
            "p_accept": round(p_from_score(score), 4),
            "account_score": account_score,
        }
    return {"accounts": rows, "by_id": {row["account_id"]: row for row in rows},
            "tx": tx_risks}
