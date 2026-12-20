"""JSON and Markdown exports of an analysis run."""

from __future__ import annotations

import json
from typing import Any

from .model import money, pct

LIMITATIONS = (
    "This report was produced by RastroMED on a synthetic scenario. It is a "
    "portfolio prototype, not a production antifraud system: it does not "
    "connect to Pix, DICT, the Brazilian Central Bank or any PSP, the "
    "acceptance probabilities are simulated, and all decisions are automatic "
    "policy outcomes with no human review step."
)


def to_json(run: dict[str, Any]) -> str:
    return json.dumps(run, sort_keys=True, indent=2, ensure_ascii=False)


def _reason_codes(reasons: list[dict[str, Any]]) -> str:
    return "; ".join("%s: %s" % (r.get("code", ""), r.get("detail", "")) for r in reasons)


def to_markdown(run: dict[str, Any]) -> str:
    scenario = run["scenario"]
    case = run["case"]
    summary = run["summary"]
    sim = run["simulation"]
    lines: list[str] = []
    add = lines.append

    add("# RastroMED analysis report — run #%s" % run.get("id", "?"))
    add("")
    add("- Scenario: `%s` (template `%s`, seed %s, sha256 `%s`)" % (
        scenario["name"], scenario["template"], scenario["seed"],
        scenario["sha256"][:16]))
    add("- Policy mode: `%s` (no human approval step)" % run.get("policy_mode", ""))
    add("- Case decision: **%s**" % case["decision"])
    add("")
    add("## Summary")
    add("")
    add("| Metric | Value |")
    add("| --- | ---: |")
    add("| Contested amount | %s |" % money(summary["contested_cents"]))
    add("| Recovered amount | %s |" % money(summary["recovered_cents"]))
    add("| Recovery fraction | %s |" % pct(summary["recovery_fraction"]))
    add("| NIs issued / accepted | %d / %d |" % (
        summary["ni_count"], summary["ni_accepted_count"]))
    add("| Accounts flagged in DICT | %d |" % summary["flagged_count"])
    add("| Candidate transactions | %d |" % summary["tx_candidates"])
    add("| Traced paths | %d |" % summary.get("paths_total", summary["path_count"]))
    add("")
    add("Case reasoning:")
    add("")
    for reason in case["reasons"]:
        add("- `%s` — %s" % (reason["code"], reason["detail"]))
    add("")
    add("## Prioritized paths")
    add("")
    add("| Rank | Hops | Chain | Expected | Max score | Decision |")
    add("| ---: | ---: | --- | ---: | ---: | --- |")
    for path in run["paths"][:10]:
        add("| %d | %d | %s | %s | %d | %s |" % (
            path["rank"], path["hops"], " → ".join(path["account_chain"]),
            money(path["expected_cents"]), path["score"], path["decision"]))
    add("")
    add("## Infraction notifications")
    add("")
    if run["nis"]:
        accepted = {a["tx_id"]: a for a in sim["acceptances"]}
        add("| # | Tx | Receiver | PSP | Requested | Score | Accepted | Blocked |")
        add("| ---: | --- | --- | --- | ---: | ---: | --- | ---: |")
        for ni in run["nis"]:
            result = accepted.get(ni["tx_id"], {})
            add("| %d | %s | %s | %s | %s | %d | %s | %s |" % (
                ni["order"], ni["tx_id"], ni["to_account"], ni["psp"],
                money(ni["requested_cents"]), ni["score"],
                "yes" if result.get("accepted") else "no",
                money(result.get("blocked_cents", 0))))
    else:
        add("No NI was issued for this case.")
    add("")
    add("## Refund requests")
    add("")
    if sim["refunds"]:
        add("| Tx | Receiver | Blocked | Refunded | Contested left | Outcome |")
        add("| --- | --- | ---: | ---: | ---: | --- |")
        for refund in sim["refunds"]:
            add("| %s | %s | %s | %s | %s | %s |" % (
                refund["tx_id"], refund["to_account"], money(refund["blocked_cents"]),
                money(refund["refunded_cents"]), money(refund["contested_remaining_cents"]),
                refund["reason"]))
    else:
        add("No refund request was processed.")
    add("")
    add("Flagged accounts: %s" % (", ".join(sim["flagged_accounts"]) or "none"))
    add("")
    add("## Risk ranking (top 10)")
    add("")
    add("| Account | PSP | Hop | Score | Balance | Main contributions |")
    add("| --- | --- | ---: | ---: | ---: | --- |")
    for account in run["accounts"][:10]:
        contrib = ", ".join("%s +%d" % (c["code"], c["points"])
                            for c in account["contributions"][:5])
        add("| %s | %s | %d | %d | %s | %s |" % (
            account["account_id"], account["psp"], account["hop"], account["score"],
            money(account["balance_cents"]), contrib))
    add("")
    add("## Timeline")
    add("")
    for event in run["events"]:
        add("%d. **%s** — %s" % (event["seq"], event["type"], event["message"]))
    add("")
    add("## Limits")
    add("")
    add(LIMITATIONS)
    add("")
    add("Policy thresholds: `%s`" % json.dumps(case["thresholds"], sort_keys=True))
    add("")
    return "\n".join(lines)
