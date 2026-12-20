"""Domain model, validation and shared helpers for RastroMED.

Everything in this module is deterministic and performs no I/O. Monetary values
are integer cents; timestamps are integer seconds since the Unix epoch.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

TEMPLATES = ("chain", "fanout", "pulverization", "fast_cashout", "mixed")
MAX_ACCOUNTS = 2000
MAX_TRANSACTIONS = 20000
MAX_AMOUNT_CENTS = 100_000_000_000
MAX_TIMESTAMP = 4_000_000_000
MAX_SEED = 2**31 - 1

_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PSP_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,15}$")


def require_int(value: Any, name: str, low: int, high: int) -> int:
    """Return ``value`` as int when it is a true integer inside [low, high]."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer" % name)
    if value < low or value > high:
        raise ValueError("%s out of range" % name)
    return value


def require_str(value: Any, name: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise ValueError("invalid %s" % name)
    return value


def canonical_json(obj: Any) -> str:
    """Deterministic JSON used for hashing and storage."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def money(cents: int) -> str:
    """Format integer cents as Brazilian currency, e.g. R$ 1,234.56."""
    cents = int(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return "%sR$ %s.%02d" % (sign, format(cents // 100, ","), cents % 100)


def pct(fraction: float) -> str:
    return "%.1f%%" % (float(fraction) * 100.0)


@dataclass(frozen=True, slots=True)
class Account:
    id: str
    psp: str
    age_days: int
    balance_cents: int

    def __post_init__(self) -> None:
        require_str(self.id, "account id", _ID_RE)
        require_str(self.psp, "psp", _PSP_RE)
        require_int(self.age_days, "age_days", 0, 200_000)
        require_int(self.balance_cents, "balance_cents", 0, MAX_AMOUNT_CENTS)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "psp": self.psp, "age_days": self.age_days,
                "balance_cents": self.balance_cents}


@dataclass(frozen=True, slots=True)
class Transaction:
    id: str
    from_account: str
    to_account: str
    amount_cents: int
    timestamp: int

    def __post_init__(self) -> None:
        require_str(self.id, "transaction id", _ID_RE)
        require_str(self.from_account, "from_account", _ID_RE)
        require_str(self.to_account, "to_account", _ID_RE)
        if self.from_account == self.to_account:
            raise ValueError("self transfer not allowed")
        require_int(self.amount_cents, "amount_cents", 1, MAX_AMOUNT_CENTS)
        require_int(self.timestamp, "timestamp", 0, MAX_TIMESTAMP)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "from_account": self.from_account,
                "to_account": self.to_account, "amount_cents": self.amount_cents,
                "timestamp": self.timestamp}


@dataclass(frozen=True, slots=True)
class GroundTruth:
    """Labels used only by the simulator's world model and by evaluation."""

    fraud_accounts: tuple[str, ...]
    fraud_edges: tuple[str, ...]
    contested_cents: int

    def __post_init__(self) -> None:
        if not isinstance(self.fraud_accounts, tuple):
            raise ValueError("fraud_accounts must be a tuple")
        if not isinstance(self.fraud_edges, tuple):
            raise ValueError("fraud_edges must be a tuple")
        if len(set(self.fraud_accounts)) != len(self.fraud_accounts):
            raise ValueError("duplicate fraud account")
        if len(set(self.fraud_edges)) != len(self.fraud_edges):
            raise ValueError("duplicate fraud edge")
        for account_id in self.fraud_accounts:
            require_str(account_id, "fraud account id", _ID_RE)
        for tx_id in self.fraud_edges:
            require_str(tx_id, "fraud edge id", _ID_RE)
        require_int(self.contested_cents, "contested_cents", 1, MAX_AMOUNT_CENTS)

    def has_account(self, account_id: str) -> bool:
        return account_id in self.fraud_accounts

    def to_dict(self) -> dict[str, Any]:
        return {"fraud_accounts": list(self.fraud_accounts),
                "fraud_edges": list(self.fraud_edges),
                "contested_cents": self.contested_cents}

    @classmethod
    def from_dict(cls, data: Any) -> "GroundTruth":
        if not isinstance(data, dict) or set(data) != {
                "fraud_accounts", "fraud_edges", "contested_cents"}:
            raise ValueError("invalid ground_truth object")
        accounts = data["fraud_accounts"]
        edges = data["fraud_edges"]
        if not isinstance(accounts, list) or not isinstance(edges, list):
            raise ValueError("invalid ground_truth lists")
        if len(accounts) > MAX_ACCOUNTS or len(edges) > MAX_TRANSACTIONS:
            raise ValueError("ground_truth too large")
        return cls(tuple(accounts), tuple(edges), data["contested_cents"])


@dataclass(frozen=True, slots=True)
class Observable:
    """The part of a scenario a real participant could see from DICT records."""

    name: str
    template: str
    seed: int
    accounts: tuple[Account, ...]
    transactions: tuple[Transaction, ...]
    root_tx_id: str
    victim_id: str

    def account_map(self) -> dict[str, Account]:
        return {a.id: a for a in self.accounts}

    def tx_map(self) -> dict[str, Transaction]:
        return {t.id: t for t in self.transactions}

    def balance_of(self, account_id: str) -> int:
        for account in self.accounts:
            if account.id == account_id:
                return account.balance_cents
        raise KeyError(account_id)


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    template: str
    seed: int
    accounts: tuple[Account, ...]
    transactions: tuple[Transaction, ...]
    root_tx_id: str
    victim_id: str
    truth: GroundTruth

    def __post_init__(self) -> None:
        require_str(self.name, "scenario name", _NAME_RE)
        if self.template not in TEMPLATES:
            raise ValueError("unknown template")
        require_int(self.seed, "seed", 0, MAX_SEED)
        if not isinstance(self.accounts, tuple) or not isinstance(self.transactions, tuple):
            raise ValueError("accounts and transactions must be tuples")
        if len(self.accounts) < 2 or len(self.accounts) > MAX_ACCOUNTS:
            raise ValueError("invalid account count")
        if len(self.transactions) < 1 or len(self.transactions) > MAX_TRANSACTIONS:
            raise ValueError("invalid transaction count")
        accounts: dict[str, Account] = {}
        for account in self.accounts:
            if not isinstance(account, Account):
                raise ValueError("invalid account")
            if account.id in accounts:
                raise ValueError("duplicate account id")
            accounts[account.id] = account
        txs: dict[str, Transaction] = {}
        for tx in self.transactions:
            if not isinstance(tx, Transaction):
                raise ValueError("invalid transaction")
            if tx.id in txs:
                raise ValueError("duplicate transaction id")
            if tx.from_account not in accounts or tx.to_account not in accounts:
                raise ValueError("transaction references unknown account")
            txs[tx.id] = tx
        if self.victim_id not in accounts:
            raise ValueError("unknown victim")
        if self.root_tx_id not in txs:
            raise ValueError("unknown root transaction")
        root = txs[self.root_tx_id]
        if root.from_account != self.victim_id:
            raise ValueError("root transaction must leave the victim account")
        if not isinstance(self.truth, GroundTruth):
            raise ValueError("invalid ground_truth")
        if self.truth.contested_cents != root.amount_cents:
            raise ValueError("contested amount must equal root transaction amount")
        for account_id in self.truth.fraud_accounts:
            if account_id not in accounts:
                raise ValueError("ground_truth references unknown account")
        if self.victim_id in self.truth.fraud_accounts:
            raise ValueError("victim cannot be a fraud account")
        if root.to_account not in self.truth.fraud_accounts:
            raise ValueError("root receiver must be a fraud account")
        for tx_id in self.truth.fraud_edges:
            if tx_id not in txs:
                raise ValueError("ground_truth references unknown transaction")
        if self.root_tx_id not in self.truth.fraud_edges:
            raise ValueError("ground_truth must include the root transaction")

    def observable(self) -> Observable:
        return Observable(
            name=self.name, template=self.template, seed=self.seed,
            accounts=self.accounts, transactions=self.transactions,
            root_tx_id=self.root_tx_id, victim_id=self.victim_id)

    def account_map(self) -> dict[str, Account]:
        return {a.id: a for a in self.accounts}

    def tx_map(self) -> dict[str, Transaction]:
        return {t.id: t for t in self.transactions}

    def balance_of(self, account_id: str) -> int:
        return self.account_map()[account_id].balance_cents

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "template": self.template,
            "seed": self.seed,
            "root_tx_id": self.root_tx_id,
            "victim_id": self.victim_id,
            "accounts": [a.to_dict() for a in self.accounts],
            "transactions": [t.to_dict() for t in self.transactions],
            "ground_truth": self.truth.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Scenario":
        required = {"name", "template", "seed", "root_tx_id", "victim_id",
                    "accounts", "transactions", "ground_truth"}
        if not isinstance(data, dict) or set(data) != required:
            raise ValueError("invalid scenario object")
        raw_accounts = data["accounts"]
        raw_txs = data["transactions"]
        if not isinstance(raw_accounts, list) or len(raw_accounts) > MAX_ACCOUNTS:
            raise ValueError("invalid accounts list")
        if not isinstance(raw_txs, list) or len(raw_txs) > MAX_TRANSACTIONS:
            raise ValueError("invalid transactions list")
        accounts = []
        for item in raw_accounts:
            if not isinstance(item, dict) or set(item) != {
                    "id", "psp", "age_days", "balance_cents"}:
                raise ValueError("invalid account object")
            accounts.append(Account(item["id"], item["psp"], item["age_days"],
                                    item["balance_cents"]))
        transactions = []
        for item in raw_txs:
            if not isinstance(item, dict) or set(item) != {
                    "id", "from_account", "to_account", "amount_cents", "timestamp"}:
                raise ValueError("invalid transaction object")
            transactions.append(Transaction(
                item["id"], item["from_account"], item["to_account"],
                item["amount_cents"], item["timestamp"]))
        return cls(
            name=data["name"], template=data["template"], seed=data["seed"],
            accounts=tuple(accounts), transactions=tuple(transactions),
            root_tx_id=data["root_tx_id"], victim_id=data["victim_id"],
            truth=GroundTruth.from_dict(data["ground_truth"]))

    def sha256(self) -> str:
        return sha256_hex(canonical_json(self.to_dict()))


@dataclass(frozen=True, slots=True)
class Params:
    """Trace and policy parameters (the public MED 2.0-style knobs plus policy)."""

    min_transaction_amount: int = 10_000
    max_transactions: int = 12
    hop_window_seconds: int = 3600
    max_hops: int = 5
    top_k_paths: int = 6
    tx_notify_min_score: int = 40
    tx_monitor_min_score: int = 25
    path_notify_min_cents: int = 5_000
    case_notify_min_expected_cents: int = 5_000
    max_candidates: int = 200
    max_out_per_account: int = 25

    def __post_init__(self) -> None:
        require_int(self.min_transaction_amount, "min_transaction_amount", 1, 10**10)
        require_int(self.max_transactions, "max_transactions", 1, 100)
        require_int(self.hop_window_seconds, "hop_window_seconds", 60, 7 * 86_400)
        require_int(self.max_hops, "max_hops", 1, 12)
        require_int(self.top_k_paths, "top_k_paths", 1, 50)
        require_int(self.tx_notify_min_score, "tx_notify_min_score", 0, 100)
        require_int(self.tx_monitor_min_score, "tx_monitor_min_score", 0, 100)
        if self.tx_monitor_min_score > self.tx_notify_min_score:
            raise ValueError("tx_monitor_min_score cannot exceed tx_notify_min_score")
        require_int(self.path_notify_min_cents, "path_notify_min_cents", 0, 10**11)
        require_int(self.case_notify_min_expected_cents,
                    "case_notify_min_expected_cents", 0, 10**11)
        require_int(self.max_candidates, "max_candidates", 1, 2000)
        require_int(self.max_out_per_account, "max_out_per_account", 1, 200)

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_transaction_amount": self.min_transaction_amount,
            "max_transactions": self.max_transactions,
            "hop_window_seconds": self.hop_window_seconds,
            "max_hops": self.max_hops,
            "top_k_paths": self.top_k_paths,
            "tx_notify_min_score": self.tx_notify_min_score,
            "tx_monitor_min_score": self.tx_monitor_min_score,
            "path_notify_min_cents": self.path_notify_min_cents,
            "case_notify_min_expected_cents": self.case_notify_min_expected_cents,
            "max_candidates": self.max_candidates,
            "max_out_per_account": self.max_out_per_account,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "Params":
        if not isinstance(data, dict) or set(data) != set(cls.__dataclass_fields__):
            raise ValueError("invalid params object")
        return cls(**data)
