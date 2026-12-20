"""Tracing and feature extraction over the observable transaction graph.

The trace follows the public MED 2.0 idea: starting from the root transaction,
look at what each receiving account did next inside a time window, bounded by
depth, minimum amount and a maximum number of transactions. Each account is
expanded once (the first time the trace reaches it), which keeps the candidate
set a tree and makes fund attribution deterministic.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Optional

from .model import Observable, Params, Transaction


@dataclass(frozen=True, slots=True)
class Candidate:
    tx_id: str
    parent_tx_id: str
    from_account: str
    to_account: str
    amount_cents: int
    timestamp: int
    hop: int
    delay_seconds: int
    attributable_cents: int

    def to_dict(self) -> dict:
        return {
            "tx_id": self.tx_id, "parent_tx_id": self.parent_tx_id,
            "from_account": self.from_account, "to_account": self.to_account,
            "amount_cents": self.amount_cents, "timestamp": self.timestamp,
            "hop": self.hop, "delay_seconds": self.delay_seconds,
            "attributable_cents": self.attributable_cents,
        }


@dataclass(frozen=True, slots=True)
class CandidateFeature:
    tx_id: str
    parent_tx_id: str
    from_account: str
    to_account: str
    amount_cents: int
    timestamp: int
    hop: int
    delay_seconds: int
    attributable_cents: int
    leaf_count: int
    leaf_share: float

    def to_dict(self) -> dict:
        return {
            "tx_id": self.tx_id, "parent_tx_id": self.parent_tx_id,
            "from_account": self.from_account, "to_account": self.to_account,
            "amount_cents": self.amount_cents, "timestamp": self.timestamp,
            "hop": self.hop, "delay_seconds": self.delay_seconds,
            "attributable_cents": self.attributable_cents,
            "leaf_count": self.leaf_count, "leaf_share": self.leaf_share,
        }


@dataclass(frozen=True, slots=True)
class AccountFeature:
    account_id: str
    psp: str
    age_days: int
    balance_cents: int
    hop: int
    parent_account: Optional[str]
    incoming_tx_id: str
    incoming_delay_seconds: int
    in_degree: int
    out_degree: int
    inflow_cents: int
    outflow_cents: int
    outflow_count: int
    max_outflow_cents: int
    velocity_seconds: Optional[int]
    pass_through_ratio: float
    retention_ratio: float
    mean_outflow_cents: int
    single_source: bool


@dataclass(frozen=True, slots=True)
class FeatureSet:
    accounts: tuple[AccountFeature, ...]
    candidates: tuple[Candidate, ...]
    candidate_features: tuple[CandidateFeature, ...]
    children: dict[str, tuple[str, ...]]
    total_leaves: int

    def account_ids(self) -> list[str]:
        return [a.account_id for a in self.accounts]


def _outgoing_map(observable: Observable) -> dict[str, list[Transaction]]:
    outgoing: dict[str, list[Transaction]] = {}
    for tx in sorted(observable.transactions, key=lambda t: (t.timestamp, t.id)):
        outgoing.setdefault(tx.from_account, []).append(tx)
    return outgoing


def trace_candidates(observable: Observable, params: Params) -> list[Candidate]:
    """Breadth-first trace of transactions after the root transaction."""
    tx_map = observable.tx_map()
    root = tx_map[observable.root_tx_id]
    outgoing = _outgoing_map(observable)
    window = params.hop_window_seconds
    min_amount = params.min_transaction_amount
    max_candidates = params.max_candidates

    candidates: list[Candidate] = []
    expanded: set[str] = set()
    queue: deque[tuple[str, str, int, int, frozenset[str]]] = deque()
    queue.append((root.id, root.to_account, 0, root.amount_cents,
                  frozenset((root.from_account, root.to_account))))

    while queue and len(candidates) < max_candidates:
        inflow_tx_id, account_id, hop, attributable, chain_accounts = queue.popleft()
        if account_id in expanded:
            continue
        expanded.add(account_id)
        if hop >= params.max_hops:
            continue
        inflow = tx_map[inflow_tx_id]
        start = inflow.timestamp
        end = start + window
        remaining = attributable
        produced = 0
        for tx in outgoing.get(account_id, ()):
            if tx.timestamp < start:
                continue
            if tx.timestamp > end:
                break
            if tx.to_account == observable.victim_id or tx.to_account in chain_accounts:
                continue
            take = min(tx.amount_cents, remaining)
            if take <= 0:
                break
            remaining -= take
            if tx.amount_cents < min_amount:
                continue
            candidate = Candidate(
                tx_id=tx.id, parent_tx_id=inflow_tx_id, from_account=account_id,
                to_account=tx.to_account, amount_cents=tx.amount_cents,
                timestamp=tx.timestamp, hop=hop + 1,
                delay_seconds=tx.timestamp - start, attributable_cents=take)
            candidates.append(candidate)
            produced += 1
            queue.append((tx.id, tx.to_account, hop + 1, take,
                          chain_accounts | {tx.to_account}))
            if produced >= params.max_out_per_account or len(candidates) >= max_candidates:
                break
    return candidates


def _leaf_counts(candidates: list[Candidate]) -> tuple[dict[str, tuple[str, ...]], dict[str, int], int]:
    children: dict[str, list[str]] = {c.tx_id: [] for c in candidates}
    for candidate in candidates:
        if candidate.parent_tx_id in children:
            children[candidate.parent_tx_id].append(candidate.tx_id)
    frozen = {tx_id: tuple(kids) for tx_id, kids in children.items()}
    counts: dict[str, int] = {}
    for candidate in reversed(candidates):
        kids = frozen[candidate.tx_id]
        counts[candidate.tx_id] = 1 if not kids else sum(counts[k] for k in kids)
    total_leaves = sum(1 for kids in frozen.values() if not kids)
    return frozen, counts, total_leaves


def extract(observable: Observable, candidates: list[Candidate],
            window_seconds: int = 3600) -> FeatureSet:
    """Compute account-level and edge-level features for reachable accounts."""
    tx_map = observable.tx_map()
    root = tx_map[observable.root_tx_id]
    account_map = observable.account_map()
    hop_by_tx = {c.tx_id: c.hop for c in candidates}

    children, counts, total_leaves = _leaf_counts(candidates)
    candidate_features = []
    for candidate in candidates:
        share = (counts[candidate.tx_id] / total_leaves) if total_leaves else 0.0
        candidate_features.append(CandidateFeature(
            tx_id=candidate.tx_id, parent_tx_id=candidate.parent_tx_id,
            from_account=candidate.from_account, to_account=candidate.to_account,
            amount_cents=candidate.amount_cents, timestamp=candidate.timestamp,
            hop=candidate.hop, delay_seconds=candidate.delay_seconds,
            attributable_cents=candidate.attributable_cents,
            leaf_count=counts[candidate.tx_id], leaf_share=round(share, 6)))

    incoming_info: dict[str, tuple[int, str, Optional[str], int]] = {}
    incoming_info[root.to_account] = (root.timestamp, root.id, None, 0)
    for candidate in candidates:
        if candidate.to_account not in incoming_info:
            incoming_info[candidate.to_account] = (
                candidate.timestamp, candidate.tx_id, candidate.from_account,
                candidate.delay_seconds)

    outgoing_all: dict[str, list[Transaction]] = {}
    incoming_all: dict[str, list[Transaction]] = {}
    for tx in sorted(observable.transactions, key=lambda t: (t.timestamp, t.id)):
        outgoing_all.setdefault(tx.from_account, []).append(tx)
        incoming_all.setdefault(tx.to_account, []).append(tx)

    accounts: list[AccountFeature] = []
    for account_id, (incoming_ts, incoming_tx_id, parent, delay) in incoming_info.items():
        account = account_map[account_id]
        hop = hop_by_tx.get(incoming_tx_id, 0)
        incoming = incoming_all.get(account_id, [])
        inflow_cents = sum(tx.amount_cents for tx in incoming)
        in_degree = len({tx.from_account for tx in incoming})
        start = incoming_ts
        end = start + window_seconds
        outflows = [tx for tx in outgoing_all.get(account_id, [])
                    if start <= tx.timestamp <= end]
        outflow_cents = sum(tx.amount_cents for tx in outflows)
        outflow_count = len(outflows)
        max_outflow = max((tx.amount_cents for tx in outflows), default=0)
        first_outflow = outflows[0].timestamp if outflows else None
        velocity = (first_outflow - start) if first_outflow is not None else None
        out_degree = len({tx.to_account for tx in outflows})
        pass_through = (outflow_cents / inflow_cents) if inflow_cents else 0.0
        retention = (account.balance_cents / inflow_cents) if inflow_cents else 0.0
        mean_outflow = (outflow_cents // outflow_count) if outflow_count else 0
        accounts.append(AccountFeature(
            account_id=account_id, psp=account.psp, age_days=account.age_days,
            balance_cents=account.balance_cents, hop=hop, parent_account=parent,
            incoming_tx_id=incoming_tx_id, incoming_delay_seconds=delay,
            in_degree=in_degree, out_degree=out_degree, inflow_cents=inflow_cents,
            outflow_cents=outflow_cents, outflow_count=outflow_count,
            max_outflow_cents=max_outflow, velocity_seconds=velocity,
            pass_through_ratio=round(pass_through, 4),
            retention_ratio=round(retention, 4),
            mean_outflow_cents=mean_outflow, single_source=in_degree == 1))
    accounts.sort(key=lambda item: (item.hop, item.account_id))
    return FeatureSet(
        accounts=tuple(accounts), candidates=tuple(candidates),
        candidate_features=tuple(candidate_features), children=children,
        total_leaves=total_leaves)
