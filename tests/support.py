"""Shared helpers for building small hand-made scenarios in tests."""

from rastromed.model import Account, GroundTruth, Scenario, Transaction

PSP = "PSP-A"


def make_scenario(accounts, transactions, root_tx_id="tx-0001", victim_id="acc-0001",
                  template="chain", name="custom-1", seed=1,
                  fraud_accounts=None, fraud_edges=None):
    """accounts: (id, age, balance) or (id, psp, age, balance)."""
    acc_objs = []
    for item in accounts:
        if len(item) == 3:
            account_id, age, balance = item
            psp = PSP
        else:
            account_id, psp, age, balance = item
        acc_objs.append(Account(account_id, psp, age, balance))
    tx_objs = [Transaction(*item) for item in transactions]
    root = next(t for t in tx_objs if t.id == root_tx_id)
    if fraud_edges is None:
        fraud_edges = tuple(t.id for t in tx_objs)
    if fraud_accounts is None:
        fraud_accounts = tuple(sorted({t.to_account for t in tx_objs if t.id in fraud_edges}))
    truth = GroundTruth(tuple(fraud_accounts), tuple(fraud_edges), root.amount_cents)
    return Scenario(name=name, template=template, seed=seed, accounts=tuple(acc_objs),
                    transactions=tuple(tx_objs), root_tx_id=root_tx_id,
                    victim_id=victim_id, truth=truth)


def make_plan(nis, selected_paths=None, decision="auto_notify"):
    return {
        "case": {"decision": decision, "reasons": [], "expected_cents": 0},
        "nis": nis,
        "selected_paths": selected_paths or [],
    }


def ni(order, tx_id, to_account, cents, is_root=False):
    return {
        "order": order, "tx_id": tx_id, "to_account": to_account, "psp": PSP,
        "requested_cents": cents, "score": 80, "p_accept": 0.8,
        "is_root": is_root, "decision": "notify", "reasons": [],
    }


def find_seed(predicate, limit=5000):
    for seed in range(limit):
        if predicate(seed):
            return seed
    raise AssertionError("no seed found")


def run_plan(scenario, params):
    """Run the analysis layers up to the policy and return intermediate results."""
    from rastromed import features, paths, policy, risk

    observable = scenario.observable()
    candidates = features.trace_candidates(observable, params)
    fset = features.extract(observable, candidates, params.hop_window_seconds)
    risk_result = risk.score_accounts(fset)
    ranked = paths.rank_paths(fset, risk_result, observable, scenario.truth.contested_cents)
    planned = policy.plan(fset, risk_result, ranked, observable, params,
                          scenario.truth.contested_cents)
    return {"features": fset, "risk": risk_result, "ranked": ranked, "plan": planned,
            "observable": observable}
