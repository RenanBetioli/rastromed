# Evaluation

This is a **small synthetic sanity check**, not a representative benchmark. It exists to make the
tracing/prioritisation behaviour of the shipped code inspectable and to keep the claims in the
README honest. All numbers in this file come from `evaluation/results.json`, produced by
`benchmark.py` inside `tools/check.sh`.

## Dataset and ground truth

`cases.json` fixes **16 cases** across the five generator templates (3 each for `chain`, `fanout`,
`pulverization` and `fast_cashout`, 4 for `mixed`). Every case is regenerated from
`(template, seed)`; no scenario or label is hand-edited. Totals: 544 accounts, 528 transactions,
230 ground-truth fraud accounts, R$ 247,176.00 contested (sum of root amounts). Cases hash:
`f036243185becc71bdc65adcedb3abc1955ffdfa9b25f59178e18556c85e1df4`.

Ground truth comes from the generator: `fraud_accounts` is the root receiver plus every mule;
`fraud_edges` is exactly the transactions whose receiver is a fraud account; `contested_cents` is
the root amount. Legitimate payees (merchants) are old accounts with several unrelated payers and
no outflows in the window; they receive noise payments from the fraud network that the trace reaches
as candidates. That noise is the only source of potential false positives in the dataset.

## Strategies

- **`rastromed`** — the shipped pipeline with default `Params` (notify score 40, top-K paths 6,
  max 12 NIs) and `world_seed = scenario.seed`. The same world seed is used for all three strategies,
  so acceptance rolls per transaction are comparable across them.
- **`med1_baseline`** — a MED 1.0-style baseline: one NI on the root transaction, requested amount
  `min(contested, root receiver balance)`, refund only from the root receiver, no trace beyond the
  first hop.
- **`oracle_topk`** — label-aware greedy heuristic. It traces candidates with the same parameters,
  keeps only paths whose every edge is a ground-truth fraud edge with blockable balance, ranks those
  paths by total true blockable amount, and selects them with the same top-K / max-NI budget rules.
  NI amounts are the true blockable amounts. This is a heuristic upper reference, **not an optimum**,
  and it is the only strategy that reads ground truth for selection.

Simulation is shared: a notification on a true fraud account is accepted with probability 0.9, on
any other account with 0.05, from a per-`(seed, tx_id)` RNG; accepted NIs block the requested amount
and flag the receiver; refunds follow the root-first continuity rule and are capped by blocked funds
and by the contested amount left.

## Metrics

- **Recovery fraction** = `recovered_cents / contested_cents`. Reported as macro mean over cases and
  as pooled (total recovered / total contested).
- **Flagged precision** = true fraud accounts among accounts flagged in DICT (accepted NI) divided by
  all flagged accounts. An empty flagged set would count as 0.0; it does not occur here.
- **Flagged recall** = flagged true fraud accounts divided by all ground-truth fraud accounts.
- **NIs issued** = root NI plus candidate NIs sent by the strategy.
- **Runtime** = `time.perf_counter()` around each strategy's code, measured in the sandbox on the
  development machine. It is tiny and noisy and should not be read as a performance claim.

## Results (16 cases)

| Strategy | Mean recovery | Pooled recovery | Min / max recovery | Flagged precision | Flagged recall | Mean NIs | Mean runtime |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `rastromed` | 61.37% | 56.07% | 24.28% / 100% | 1.0000 | 0.7067 | 9.06 | 2.13 ms |
| `med1_baseline` | 9.65% | 10.31% | 2.46% / 18.66% | 1.0000 | 0.1075 | 1.00 | 0.05 ms |
| `oracle_topk` | 61.79% | 56.31% | 26.78% / 100% | 1.0000 | 0.7120 | 9.06 | 0.41 ms |

By template (mean recovery fraction / mean precision / mean recall):

| Template | Cases | RastroMED | MED 1.0 baseline | Oracle top-K |
| --- | ---: | --- | --- | --- |
| `chain` | 3 | 69.69% / 1.00 / 0.933 | 11.13% / 1.00 / 0.217 | 69.69% / 1.00 / 0.933 |
| `fanout` | 3 | 62.36% / 1.00 / 0.752 | 9.84% / 1.00 / 0.094 | 66.15% / 1.00 / 0.812 |
| `fast_cashout` | 3 | 85.82% / 1.00 / 0.917 | 6.47% / 1.00 / 0.143 | 86.47% / 1.00 / 0.917 |
| `mixed` | 4 | 54.08% / 1.00 / 0.634 | 10.23% / 1.00 / 0.066 | 54.08% / 1.00 / 0.634 |
| `pulverization` | 3 | 37.34% / 1.00 / 0.323 | 10.36% / 1.00 / 0.032 | 35.11% / 1.00 / 0.290 |

Per case (recovery fraction / NIs / flagged recall):

| Case | Contested | Fraud accounts | RastroMED | MED 1.0 | Oracle |
| --- | ---: | ---: | --- | --- | --- |
| `chain-11` | R$ 10,491.00 | 5 | 40.1% / 5 NIs / 0.80 | 17.6% | 40.1% |
| `chain-7` | R$ 14,990.00 | 5 | 85.2% / 5 / 1.00 | 9.9% | 85.2% |
| `chain-42` | R$ 3,868.00 | 4 | 83.7% / 4 / 1.00 | 5.9% | 83.7% |
| `fanout-7` | R$ 24,684.00 | 11 | 96.6% / 11 / 1.00 | 15.9% | 96.6% |
| `fanout-11` | R$ 15,887.00 | 10 | 66.2% / 10 / 0.80 | 11.2% | 66.2% |
| `fanout-42` | R$ 19,405.00 | 11 | 24.3% / 9 / 0.46 | 2.5% | 35.6% |
| `pulverization-7` | R$ 24,885.00 | 31 | 32.8% / 12 / 0.32 | 9.2% | 26.8% |
| `pulverization-11` | R$ 34,007.00 | 31 | 38.2% / 10 / 0.29 | 12.9% | 34.8% |
| `pulverization-42` | R$ 26,504.00 | 31 | 41.1% / 11 / 0.36 | 9.0% | 43.7% |
| `fast_cashout-7` | R$ 16,371.00 | 16 | 63.4% / 13 / 0.75 | 8.7% | 65.4% |
| `fast_cashout-11` | R$ 6,109.00 | 6 | 94.0% / 6 / 1.00 | 3.7% | 94.0% |
| `fast_cashout-42` | R$ 9,553.00 | 5 | 100.0% / 5 / 1.00 | 7.0% | 100.0% |
| `mixed-7` | R$ 13,149.00 | 22 | 72.8% / 13 / 0.59 | 18.7% | 72.8% |
| `mixed-11` | R$ 14,062.00 | 12 | 32.1% / 10 / 0.67 | 6.0% | 32.1% |
| `mixed-42` | R$ 6,076.00 | 16 | 41.1% / 11 / 0.56 | 8.7% | 41.1% |
| `mixed-23` | R$ 7,135.00 | 14 | 70.4% / 10 / 0.71 | 7.6% | 70.4% |

Exact per-case JSON (recovered cents, flagged counts, runtime, scenario hashes) is in
`results.json`.

## What the numbers say — and what they do not

- **Following the money helps a lot in this world.** Mean recovery is 61.37% versus 9.65% for the
  one-hop baseline (+51.7 percentage points; about 6.4× the mean fraction). The gap comes from the
  baseline only seeing the root receiver's retained balance while RastroMED blocks balances across
  the traced tree.
- **The shipped policy is close to the label-aware greedy oracle**: −0.42 pp mean recovery, −0.5 pp
  mean recall, same mean NI count. On `pulverization`, RastroMED is slightly *above* the oracle
  (37.34% vs 35.11% mean), because the two strategies select different path sets under the same
  budget and simulated acceptance is random; the oracle is a greedy heuristic, not an optimum. On
  `fanout-42` the policy trails (24.3% vs 35.6%) because its score threshold and path budget select
  a different, smaller set.
- **Precision is saturated at 1.0 and therefore uninformative here.** The generator gives merchants
  old, multi-source accounts and the risk model keeps them below the notify floor in every case;
  the baseline only notifies the (fraudulent) root receiver, and the oracle uses labels. This says
  nothing about real-world precision, where legitimate receivers of fraud proceeds are far harder to
  distinguish.
- **Recall is capped by budget, not by detection.** `top_k_paths = 6` and `max_transactions = 12`
  limit how many transactions can be notified; a pulverization case has 27–31 fraud accounts, so
  full recall is structurally impossible. The recall ceiling of the label-aware oracle (0.712) shows
  the same constraint.
- **Recovery stays well below 100%** where cash-out is fast or heavily split: blocked funds are only
  what remains on balances, and a refusal (10% for fraud accounts) can disconnect an entire branch.
  The 100% cases had every notified account accept and enough balance to cover the root amount.
- **Runtime is not a claim.** Mean 2.1 ms per RastroMED analysis reflects small graphs, pure Python
  and a single machine in a sandbox. It only shows the pipeline is light enough for an interactive
  portfolio demo.

## Caveats

- Only 16 cases from one synthetic generator written by the same author as the algorithm, on seeds
  fixed in advance. There is no independent holdout, no real Pix data, no human baseline and no
  statistical significance testing.
- The generator deliberately separates classes (young, single-source, fast mules versus old,
  multi-source, inactive merchants), so detection looks easier than reality. The score thresholds
  and budget defaults were chosen while looking at generated scenarios — effectively tuned on this
  generator, though not per case.
- Precision, recall and recovery depend strongly on generator knobs: retention fractions, noise
  probability, acceptance probabilities (0.9 / 0.05), `max_transactions`, `top_k_paths`, score and
  expected-value thresholds. Changing any of them changes the table; none of that sensitivity is
  analysed here.
- The acceptance model is part of the simulated world, not a measured PSP behaviour. A different
  acceptance model (for example, one depending on evidence quality or on the NI amount) would change
  recovery numbers and possibly the ranking between strategies.
- “Oracle top-K” is a greedy label-aware heuristic with the same budget rules, not the optimal
  strategy; RastroMED matching or beating it on a template is not evidence of optimality.

## Reproduce

From the project directory, with `/usr/bin/python3.13`:

```sh
python3.13 benchmark.py                      # writes evaluation/results.json, prints a table
python3.13 benchmark.py --output -           # JSON to stdout
```

Inside the sandbox (how the committed results were produced):

```sh
sh tools/check.sh benchmark.py --output - > evaluation/results.json
```

Results are deterministic for a given case list and Python build except for the `runtime_ms`
fields, which are wall-clock measurements.
