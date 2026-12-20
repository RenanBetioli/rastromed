"""Deterministic synthetic scenario generator with ground truth.

Every scenario is a Pix-like transaction graph built around one root payment
from a victim to a first receiver, followed by laundering behaviour (chains,
fan-out, pulverisation, fast cash-out) mixed with legitimate payments to
merchants. The same (template, seed) always yields byte-identical output.
"""

from __future__ import annotations

import hashlib
import random

from .model import (
    Account, GroundTruth, MAX_SEED, Scenario, TEMPLATES, Transaction,
    require_int,
)

PSPS = tuple("PSP-%s" % chr(ord("A") + i) for i in range(8))
MIN_TX = 10_000  # R$ 100.00, the default MinTransactionAmount
ROOT_RANGES = {
    "chain": (300_000, 1_500_001),
    "fanout": (900_000, 2_500_001),
    "pulverization": (1_500_000, 4_000_001),
    "fast_cashout": (400_000, 2_000_001),
    "mixed": (600_000, 3_000_001),
}
MAX_DEPTH = {"chain": None, "fanout": 2, "pulverization": 2,
             "fast_cashout": 3, "mixed": None}
MAX_FRAUD_ACCOUNTS = 55


class _Builder:
    def __init__(self, rng: random.Random, template: str, seed: int) -> None:
        self.rng = rng
        self.template = template
        self.seed = seed
        self.base_ts = 1_735_689_600 + (seed % 500) * 86_400
        self.accounts: list[dict] = []
        self.txs: list[dict] = []
        self.opening: dict[str, int] = {}
        self.inflow: dict[str, int] = {}
        self.outflow: dict[str, int] = {}
        self.fraud: set[str] = set()
        self.fraud_edges: set[str] = set()
        if template == "chain":
            self.max_depth = rng.randint(3, 4)
        elif template == "mixed":
            self.max_depth = rng.randint(2, 3)
        else:
            self.max_depth = MAX_DEPTH[template]

    # -- primitives -------------------------------------------------------
    def add_account(self, age_days: int, opening: int = 0) -> str:
        account_id = "acc-%04d" % (len(self.accounts) + 1)
        self.accounts.append({
            "id": account_id,
            "psp": self.rng.choice(PSPS),
            "age_days": int(age_days),
            "opening": int(opening),
        })
        return account_id

    def add_tx(self, sender: str, receiver: str, amount: int, ts: int,
               fraud_edge: bool = False) -> str:
        amount = int(amount)
        if amount <= 0:
            raise ValueError("transaction amount must be positive")
        tx_id = "tx-%04d" % (len(self.txs) + 1)
        self.txs.append({
            "id": tx_id, "from": sender, "to": receiver,
            "amount": amount, "ts": int(ts),
        })
        self.inflow[receiver] = self.inflow.get(receiver, 0) + amount
        self.outflow[sender] = self.outflow.get(sender, 0) + amount
        if fraud_edge:
            self.fraud_edges.add(tx_id)
        return tx_id

    def add_merchant(self) -> str:
        """Legitimate merchant: old account with several unrelated payers."""
        merchant = self.add_account(self.rng.randint(700, 4000))
        for _ in range(self.rng.randint(2, 4)):
            payer = self.add_account(self.rng.randint(700, 4000), opening=20_000_000)
            amount = self.rng.randrange(20_000, 300_001, 100)
            self.add_tx(payer, merchant, amount,
                        self.base_ts - self.rng.randint(3_600, 86_400 * 30))
        return merchant

    # -- node planning ----------------------------------------------------
    def _node_plan(self, depth: int, inflow: int) -> dict:
        rng = self.rng
        template = self.template
        if len(self.fraud) >= MAX_FRAUD_ACCOUNTS:
            return {"children": [], "noise": 0, "noise_delay": 0, "delay": (0, 0)}

        if template == "chain":
            k = 1 if depth < self.max_depth else 0
            share = rng.uniform(0.78, 0.92)
            delay = (180, 1200)
            noise_p = 0.45
        elif template == "fanout":
            k = rng.randint(5, 7) if depth == 0 else (
                1 if depth < self.max_depth and rng.random() < 0.4 else 0)
            share = rng.uniform(0.82, 0.95)
            delay = (20, 240) if depth == 0 else (60, 600)
            noise_p = 0.5
        elif template == "pulverization":
            k = rng.randint(6, 8) if depth == 0 else (
                rng.randint(2, 3) if depth < self.max_depth else 0)
            share = rng.uniform(0.86, 0.96)
            delay = (10, 150)
            noise_p = 0.3
        elif template == "fast_cashout":
            if depth == 0:
                k = rng.randint(2, 3)
            elif depth < self.max_depth and rng.random() < 0.7:
                k = rng.randint(1, 2)
            else:
                k = 0
            share = rng.uniform(0.90, 0.985)
            delay = (2, 25) if depth == 0 else (3, 60)
            noise_p = 0.2
        else:  # mixed
            mode = rng.choice(("chain", "fanout", "pulv"))
            if depth >= self.max_depth:
                k = 0
            elif mode == "chain":
                k = 1
            elif mode == "fanout":
                k = rng.randint(2, 4) if depth <= 1 else 1
            else:
                k = rng.randint(3, 5) if depth <= 1 else 2
            share = rng.uniform(0.72, 0.95)
            delay = (5, 600)
            noise_p = 0.6

        children_total = int(inflow * share)
        max_children = children_total // MIN_TX
        k = min(k, max_children)
        children: list[int] = []
        if k > 0:
            weights = [rng.uniform(0.7, 1.3) for _ in range(k)]
            total_weight = sum(weights)
            for weight in weights:
                part = int(children_total * weight / total_weight / 100) * 100
                if part >= MIN_TX:
                    children.append(part)
        spent = sum(children)

        noise = 0
        noise_delay = 0
        if rng.random() < noise_p and inflow - spent >= 2 * MIN_TX:
            proposed = int(inflow * rng.uniform(0.04, 0.12) / 100) * 100
            noise = max(MIN_TX, min(proposed, inflow - spent))
            if noise < MIN_TX:
                noise = 0
            if noise:
                noise_delay = rng.randint(30, 1800)
        return {"children": children, "noise": noise,
                "noise_delay": noise_delay, "delay": delay}

    def _process(self, account: str, inflow: int, ts: int, depth: int) -> None:
        plan = self._node_plan(depth, inflow)
        if plan["noise"]:
            merchant = self.add_merchant()
            self.add_tx(account, merchant, plan["noise"], ts + plan["noise_delay"])
        for amount in plan["children"]:
            child = self.add_account(self.rng.randint(8, 27))
            self.fraud.add(child)
            delay = self.rng.randint(*plan["delay"])
            self.add_tx(account, child, amount, ts + delay, fraud_edge=True)
            self._process(child, amount, ts + delay, depth + 1)

    # -- scenario ---------------------------------------------------------
    def build(self) -> Scenario:
        rng = self.rng
        victim = self.add_account(rng.randint(600, 4000), opening=50_000_000)
        root_receiver = self.add_account(rng.randint(8, 27))
        self.fraud.add(root_receiver)
        low, high = ROOT_RANGES[self.template]
        amount = (rng.randrange(low, high) // 100) * 100
        root_ts = self.base_ts + rng.randint(0, 3600)
        self.add_tx(victim, root_receiver, amount, root_ts, fraud_edge=True)
        self._process(root_receiver, amount, root_ts, 0)

        accounts = []
        for entry in self.accounts:
            balance = (entry["opening"] + self.inflow.get(entry["id"], 0)
                       - self.outflow.get(entry["id"], 0))
            if balance < 0:
                raise AssertionError("negative synthetic balance")
            accounts.append(Account(entry["id"], entry["psp"], entry["age_days"], balance))
        transactions = [Transaction(t["id"], t["from"], t["to"], t["amount"], t["ts"])
                        for t in self.txs]
        fraud_accounts = tuple(a.id for a in accounts if a.id in self.fraud)
        fraud_edges = tuple(t.id for t in transactions if t.id in self.fraud_edges)
        truth = GroundTruth(fraud_accounts, fraud_edges, amount)
        return Scenario(
            name="%s-%d" % (self.template, self.seed),
            template=self.template, seed=self.seed,
            accounts=tuple(accounts), transactions=tuple(transactions),
            root_tx_id=transactions[0].id, victim_id=victim, truth=truth)


def generate(template: str = "mixed", seed: int = 7) -> Scenario:
    """Build a deterministic scenario for ``template`` and ``seed``."""
    if template not in TEMPLATES:
        raise ValueError("unknown template")
    require_int(seed, "seed", 0, MAX_SEED)
    digest = hashlib.sha256(("rastromed:%s:%d" % (template, seed)).encode()).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))
    return _Builder(rng, template, seed).build()
