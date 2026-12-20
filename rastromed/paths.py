"""Recovery-path enumeration and expected-value ranking.

A path is a chain of candidate transactions from the root receiver to a leaf.
Its expected recoverable value is the root block's expected value plus, for
each transaction on the path, the probability that the receiving PSP accepts
the infraction notification multiplied by the amount that can actually be
blocked (attributed flow capped by the account's available balance). The
probability comes from the risk score; balances come from the scenario.
"""

from __future__ import annotations

from typing import Any

from .features import FeatureSet
from .model import Observable
from .risk import p_from_score


def rank_paths(features: FeatureSet, risk_result: dict[str, Any],
               observable: Observable, contested_cents: int) -> dict[str, Any]:
    tx_map = observable.tx_map()
    root_tx = tx_map[observable.root_tx_id]
    root_account = root_tx.to_account
    root_row = risk_result["by_id"][root_account]
    root_score = root_row["score"]
    root_p = round(p_from_score(root_score), 4)
    root_ni = min(contested_cents, root_row["balance_cents"])
    root_expected = round(root_p * root_ni)
    root_info = {
        "tx_id": root_tx.id, "to_account": root_account,
        "psp": root_row["psp"], "score": root_score, "p_accept": root_p,
        "ni_cents": root_ni, "expected_cents": root_expected,
    }

    cf_by_tx = {cf.tx_id: cf for cf in features.candidate_features}
    parent_by_tx = {c.tx_id: c.parent_tx_id for c in features.candidates}
    # Every candidate transaction can end a recovery path: funds may rest at an
    # intermediate account, and a low-value outgoing edge (e.g. a merchant
    # payment) must not hide the balance sitting on its parent.
    paths: list[dict[str, Any]] = []
    for candidate in features.candidates:
        chain_ids: list[str] = []
        cursor: str = candidate.tx_id
        while cursor != root_tx.id:
            chain_ids.append(cursor)
            cursor = parent_by_tx[cursor]
        chain_ids.reverse()
        edge_ids = tuple(chain_ids)
        txs = []
        chain = []
        expected = root_expected
        max_score = 0
        last_ts = 0
        for edge_id in edge_ids:
            cf = cf_by_tx[edge_id]
            risk = risk_result["tx"][edge_id]
            ni_cents = min(cf.attributable_cents, observable.balance_of(cf.to_account))
            exp = round(risk["p_accept"] * ni_cents)
            expected += exp
            max_score = max(max_score, risk["score"])
            last_ts = max(last_ts, cf.timestamp)
            txs.append({
                "tx_id": edge_id, "from_account": cf.from_account,
                "to_account": cf.to_account, "psp": risk_result["by_id"][cf.to_account]["psp"],
                "score": risk["score"], "p_accept": risk["p_accept"],
                "ni_cents": ni_cents, "expected_cents": exp,
                "attributable_cents": cf.attributable_cents,
                "balance_cents": observable.balance_of(cf.to_account),
            })
            if not chain:
                chain.append(cf.from_account)
            chain.append(cf.to_account)
        paths.append({
            "edge_ids": list(edge_ids),
            "account_chain": chain,
            "hops": len(edge_ids),
            "expected_cents": expected,
            "score": max_score,
            "last_timestamp": last_ts,
            "txs": txs,
        })

    paths.sort(key=lambda p: (-p["expected_cents"], p["hops"],
                              p["last_timestamp"], p["edge_ids"]))
    for index, path in enumerate(paths, start=1):
        path["rank"] = index
    return {"root": root_info, "paths": paths, "total_leaves": features.total_leaves}
