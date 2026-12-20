# MED 2.0 in plain terms

> RastroMED is an independent portfolio project inspired by public materials from the Banco Central
> do Brasil (BCB) about the Pix “MED 2.0”. It is not affiliated with, endorsed by or connected to the
> BCB, any PSP or any payment scheme. The text below is written for this project; no document text
> was copied. Where this project simplifies the real mechanism, it says so.

## What the MED is for

The Pix's special refund mechanism (Mecanismo Especial de Devolução, MED) is a set of operating rules
that lets money from a fraudulent or operationally failed Pix be returned to the payer. The payer's
PSP (the "payer participant") starts the process; the receiver's PSP blocks funds and answers; the
DICT — the directory that holds Pix account and transaction records — carries the messages and
records markings. The goal is a fast, standardised route to return money, and to raise the cost of
fraud for the people who cash it out.

## Why the first version recovered little

Under the original MED flow, the process stops at the **first receiving account**. The payer PSP
sends an Infraction Notification (NI) about the root transaction; the receiver's PSP blocks whatever
balance it finds, accepts or refuses the NI, and — if it accepts — the payer has up to 72 hours to
request a refund, which the receiver's PSP processes according to the funds actually available. The
receiver is then marked as a fraudster in DICT.

Fraudsters know this. Money is moved on within minutes: from the first account to several others,
those to more accounts, small amounts at a time, or straight out through cash-out schemes. By the
time the first account is blocked it is often empty. Public BCB presentations report that only a
small single-digit share of contested value was recovered in 2025 — the exact figure belongs to the
BCB's own material, not to this repository. The diagnosis is structural: blocking one hop cannot
reach money that has already moved two or three hops away.

## What MED 2.0 changes

The core idea of MED 2.0 is to let the recovery **follow the money beyond the first receiver**.

1. **Instauration.** The payer PSP opens a *Recuperação de Valores* about a root transaction under
   fraud suspicion. Instauration plays the role that opening an NI played before; it is the entry
   point for the whole process, not just for the first account.
2. **Trace.** Based on the instauration and on trace parameters, the DICT follows the transactions
   that came after the root one, building a view of where the value went. In the public description
   the trace uses a limited set of parameters: a minimum transaction amount, a maximum number of
   transactions, a time window between the moment an account receives and the moment it sends, and a
   maximum graph depth.
3. **Priority.** A prioritisation algorithm chooses which transactions should receive NIs. Not every
   traced transaction is notified: the goal is to hit the paths most likely to be carrying the money
   toward cash-out, within the configured limits, so that the receiving PSPs' blocking effort is
   spent where it can actually return funds.
4. **NIs and blocking.** The chosen transactions receive Infraction Notifications, limited to the
   amount that can be requested at each node. The receiving PSPs block balance and analyse each NI.
5. **Analysis window.** Receiving PSPs accept or refuse each NI within their analysis period. Every
   accepted NI produces a fraud marking for the receiving user in DICT — **even when that account
   will never be refunded**. The marking is intelligence about the network; the refund is a separate
   matter.
6. **Continuity.** Only branches that form a continuous chain of accepted NIs from the root can be
   refunded. If a link in the chain was refused, accounts beyond it may still be flagged, but they
   do not take part in the refund stage.
7. **Sequential refunds.** The payer starts the refund stage. The first request always goes to the
   receiver of the root transaction; later requests follow the priority order chosen at the blocking
   stage. Requests are processed one by one, each limited to the funds actually blocked at that
   node, with the outstanding contested amount updated after every request. The process closes with
   a notice to the payer participant.

Two operating styles exist in the public description: an automated one, in which trace, priority and
NI sending happen as a single step from the instauration, and an interactive one, in which the payer
PSP drives trace and priority in separate steps and may use its own algorithm. This project models
the automated style only.

## How RastroMED maps to this

| Public MED 2.0 idea | RastroMED |
| --- | --- |
| Instauration over a root transaction | `Scenario.root_tx_id`; root NI is always NI #0 in `policy.plan` |
| Trace with MinTransactionAmount, MaxTransactions, HopWindow, MaxHops | `features.trace_candidates` with `min_transaction_amount`, `max_candidates`/`max_transactions`, `hop_window_seconds`, `max_hops` |
| Priority algorithm chooses transactions | `paths.rank_paths` + `policy.plan`: paths ranked by risk-adjusted expected recovery, top-K, NI budget |
| NIs limited to the amount requestable at each node | `ni_cents = min(attributable flow, receiver balance)` per transaction |
| PSP blocks balance and accepts/refuses | `simulate.run_simulation` with deterministic acceptance |
| Accepted NIs mark the receiver, even if not refundable | `flagged_accounts` includes disconnected accepted branches |
| Continuous chain rule | `connected(tx)` walks accepted ancestors up to the root |
| First refund to the root receiver, then priority order | `refund_order` starts with the root transaction and then follows selected paths |
| Sequential, capped, amounts updated | `recovered` and `blocked` are decremented per request; `contested_remaining_cents` updates each time |
| Automated flow | The only flow implemented (`policy_mode: automatic_deterministic`) |

## Where this project simplifies the domain

- **One root, one trace.** A scenario has exactly one root transaction and one victim. The trace
  expands each account once and does not follow cycles, so the candidate set is a tree. Multiple
  roots, multiple suspicious inflows or re-tracing are not modelled.
- **Static balances.** The balance an account has at analysis time is a single snapshot. Real
  blocking depends on the moment the NI arrives; here every request simply sees that snapshot.
- **Greedy attribution.** When an account sends to several destinations, attributed value is
  consumed in time order. This is a modelling choice, not a rule of the real mechanism.
- **Simulated PSPs.** Acceptance is a fixed probability per true account type with a seeded RNG.
  There is no PSP analysis, no counter-evidence, no appeals, no SLA and no real timing: the 72-hour
  refund request and the 7-day analysis window are described here as context but not enforced.
- **No DICT, no SPI, no real messages.** Nothing talks to a payment scheme; there are no real
  accounts, no real transactions and no personal data.
- **Only fraud cases and the automated flow.** Operational failure cases, “MED do MED” (refund
  cancellation), user-initiated refunds, the interactive flow and PSP-specific rules are out of
  scope.
- **Algorithm is illustrative.** The public material does not disclose a production priority
  algorithm. RastroMED's weighted score and expected-value ranking are its own design, documented in
  `docs/ARCHITECTURE.md`; they are not a reproduction of the BCB's or any PSP's implementation.

## Where the “no human review” requirement fits

In the real scheme, PSPs perform their own analysis before accepting a notification — that analysis
is an institutional process, not part of the payer's algorithm. RastroMED's requirement is different
in scope: **inside this system** there is no approval step, no consent queue, no human reviewer and no
“pending” state. The policy classifies and selects automatically, the simulator resolves acceptance,
and the refund stage runs to closure. That is defensible for a synthetic prototype because every
decision is deterministic and carries its reasons; it would need a legal and governance discussion
before touching real money.

## Sources and independence

Background used here: public BCB materials (2025) about the MED 2.0 design and its operational
flow. Read them at the BCB's own channels; they are the authority on the mechanism. RastroMED is a
study project and should not be cited as a description of the regulation.
