"""Simulation of the receiving-PSP analysis and sequential refund stage.

The simulated world is deliberately simple and deterministic: an infraction
notification on an account that truly belongs to the fraud network is accepted
with probability 0.9, otherwise with probability 0.05. A per-(seed, tx) RNG
makes the outcome independent of processing order.

Refund semantics follow the public MED 2.0 description: the first refund
request always targets the root transaction receiver; later requests follow
the priority order chosen at the blocking stage; only transactions on a
continuous chain of accepted NIs can be refunded; each refund is limited to
the funds actually blocked and to the contested amount still outstanding.
"""

from __future__ import annotations

import hashlib
import random
from typing import Any, Optional

from .model import Scenario

ACCEPT_FRAUD = 0.9
ACCEPT_LEGIT = 0.05


def _rng(world_seed: int, *parts: str) -> random.Random:
    key = "%d:%s" % (int(world_seed), ":".join(parts))
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _empty_result(contested_cents: int, world_seed: int, status: str) -> dict[str, Any]:
    return {
        "status": status,
        "acceptances": [],
        "refund_order": [],
        "refunds": [],
        "flagged_accounts": [],
        "recovered_cents": 0,
        "contested_cents": contested_cents,
        "recovery_fraction": 0.0,
        "world_model": {"accept_fraud": ACCEPT_FRAUD, "accept_legit": ACCEPT_LEGIT,
                        "seed": int(world_seed)},
    }


def run_simulation(scenario: Scenario, plan: dict[str, Any],
                   parent_map: dict[str, Optional[str]],
                   world_seed: Optional[int] = None) -> dict[str, Any]:
    """Run acceptance, marking and sequential refunds for a policy plan."""
    seed = scenario.seed if world_seed is None else int(world_seed)
    contested = scenario.truth.contested_cents
    if plan["case"]["decision"] != "auto_notify":
        return _empty_result(contested, seed, "no_ni_issued")
    nis = plan["nis"]
    if not nis:
        return _empty_result(contested, seed, "no_ni_issued")

    acceptances: list[dict[str, Any]] = []
    accepted: dict[str, bool] = {}
    blocked: dict[str, int] = {}
    for ni in nis:
        tx_id = ni["tx_id"]
        to_account = ni["to_account"]
        is_fraud = scenario.truth.has_account(to_account)
        probability = ACCEPT_FRAUD if is_fraud else ACCEPT_LEGIT
        roll = _rng(seed, "accept", tx_id).random()
        is_accepted = roll < probability
        accepted[tx_id] = is_accepted
        blocked[tx_id] = ni["requested_cents"] if is_accepted else 0
        acceptances.append({
            "order": ni["order"], "tx_id": tx_id, "to_account": to_account,
            "psp": ni["psp"], "requested_cents": ni["requested_cents"],
            "score": ni["score"], "is_root": ni["is_root"],
            "accepted": is_accepted, "blocked_cents": blocked[tx_id],
        })

    flagged = sorted({a["to_account"] for a in acceptances if a["accepted"]})

    memo: dict[str, bool] = {}

    def connected(tx_id: str) -> bool:
        if tx_id in memo:
            return memo[tx_id]
        if not accepted.get(tx_id, False):
            memo[tx_id] = False
            return False
        parent = parent_map.get(tx_id)
        if parent is None:
            memo[tx_id] = True
        else:
            memo[tx_id] = connected(parent)
        return memo[tx_id]

    refund_order: list[str] = [nis[0]["tx_id"]]
    for path_edges in plan.get("selected_paths", []):
        for edge in path_edges:
            if edge not in refund_order:
                refund_order.append(edge)

    by_tx = {ni["tx_id"]: ni for ni in nis}
    refunds: list[dict[str, Any]] = []
    recovered = 0
    for tx_id in refund_order:
        if not accepted.get(tx_id, False):
            continue
        ni = by_tx[tx_id]
        original_blocked = blocked[tx_id]
        entry = {
            "tx_id": tx_id, "to_account": ni["to_account"],
            "psp": ni["psp"], "accepted": True, "connected": connected(tx_id),
            "blocked_cents": original_blocked, "refunded_cents": 0,
            "remaining_blocked_cents": original_blocked,
            "contested_remaining_cents": contested - recovered, "reason": "",
        }
        if not entry["connected"]:
            entry["reason"] = "disconnected_branch"
        elif original_blocked <= 0:
            entry["reason"] = "no_blocked_funds"
        elif recovered >= contested:
            entry["reason"] = "contested_amount_exhausted"
        else:
            amount = min(blocked[tx_id], contested - recovered)
            blocked[tx_id] -= amount
            recovered += amount
            entry["refunded_cents"] = amount
            entry["remaining_blocked_cents"] = blocked[tx_id]
            entry["contested_remaining_cents"] = contested - recovered
            entry["reason"] = "partial_fill" if blocked[tx_id] > 0 else "refunded"
        refunds.append(entry)

    return {
        "status": "executed",
        "acceptances": acceptances,
        "refund_order": refund_order,
        "refunds": refunds,
        "flagged_accounts": flagged,
        "recovered_cents": recovered,
        "contested_cents": contested,
        "recovery_fraction": round(recovered / contested, 6) if contested else 0.0,
        "world_model": {"accept_fraud": ACCEPT_FRAUD, "accept_legit": ACCEPT_LEGIT,
                        "seed": seed},
    }
