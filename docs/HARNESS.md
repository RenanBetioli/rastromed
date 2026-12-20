# RastroMED Harness

The harness turns RastroMED's fixed benchmark into a repeatable policy comparison. Every policy
sees the **same pre-computed observable trace** (tracing, features, account risk, ranked paths) and
is evaluated by the **same simulator**, so differences between rows come from the recovery policy
alone. No ground truth is passed to deployable policies; the oracle is the only exception and is
labelled as such.

All data is synthetic and regenerated deterministically from `(template, seed)`. Results describe
this generator, not real Pix traffic.

## Policies

| Policy | Kind | Deployable | How it decides |
| --- | --- | --- | --- |
| `rastromed` | policy | yes | Shipped automatic policy: thresholds, account/transaction risk, expected-value path ranking. |
| `first_receiver` | baseline | yes | MED 1.0-style: one NI on the root transaction; ignores everything that left it. |
| `risk_only` | heuristic | yes | Notifies the highest-scoring candidate transactions up to the NI budget, regardless of path continuity. |
| `greedy` | heuristic | yes | Notifies the candidates with the largest blockable balance (`min(attributable, balance)`), ignoring risk. |
| `oracle_topk` | oracle | **no** | Sees the true fraud edges and prioritises true paths with balance, under the same NI/top-k budget and refund rules. A label-aware reference, **not a strict upper bound** (it can score below RastroMED on templates where its path choices differ, e.g. `pulverization`). |

Budget rule (same as the shipped policy): the root NI is always issued; `max_transactions` caps
**additional** NIs beyond the root; `top_k_paths` caps path attempts. `risk_only`, `greedy` and
`oracle_topk` follow the same rule so the comparison is budget-neutral.

Editable thresholds apply only to `rastromed`: `tx_notify_min_score`, `tx_monitor_min_score`,
`path_notify_min_cents`, `case_notify_min_expected_cents`, `max_transactions`, `top_k_paths`,
`max_hops`, `min_transaction_amount` (validated integers in range).

## CLI

```sh
python3.13 -m rastromed harness list
python3.13 -m rastromed harness run
python3.13 -m rastromed harness run --policies rastromed,first_receiver,risk_only,greedy,oracle_topk
python3.13 -m rastromed harness run --policies rastromed,first_receiver \
  --max-transactions 6 --tx-notify-min-score 55 --output evaluation/harness.json
python3.13 -m rastromed harness run --cases my-suite.json --suite my-suite-2026 --json
```

`harness run` writes a JSON report (default `evaluation/harness.json`) with `meta`, `suite`,
`totals`, `leaderboard`, `by_template` and per-case metrics. `--json` prints the report to stdout.

**Public bench vs holdout.** `bench-v1` is the 16-case public suite in `evaluation/cases.json`.
If you want a holdout to measure tuning bias, keep its case file **outside the repository** and
pass it with `--cases /path/to/holdout.json`; the report labels the suite as given by `--suite`.
Do not commit a holdout you intend to keep unseen.

## HTTP API

`POST /api/harness/run` uses the same boundary as the rest of the API: exact `Host`, exact
`Origin`, `X-Rastromed-Token` (injected per process into the pages) and `application/json`.

```json
{"policies": ["rastromed", "first_receiver", "greedy"],
 "params": {"max_transactions": 8, "tx_notify_min_score": 45}}
```

Both keys are optional except `policies` (1–5 allow-listed names, no duplicates). `params` is a
flat object of validated integers, unknown keys rejected. The response is `{"report": {...}}` with
the same schema as the CLI report; invalid input returns `400`, a bad boundary returns `403`.

## Web UI

```sh
python3.13 -m rastromed serve     # open http://127.0.0.1:8767/harness/
```

`/harness/` is a static SPA built with React 19 + Astryx (`harness-ui/`), served from the committed
`harness-dist/` by the Python server. It is a separate page from the explorer at `/`.

What you can do:

- pick which of the five policies compete (the oracle is marked *não implantável*);
- adjust RastroMED thresholds with sliders and re-run (`POST /api/harness/run`);
- read the ranking (mean and pooled recovery, flagged precision/recall, NIs per case, runtime);
- compare per-template recovery bars;
- inspect the 16 cases and a focused case with recovered value, accepted/issued NIs and runtime.

The UI is Portuguese-first (the project's audience). Colours come from a local Astryx theme
(`harness-ui/src/themes/rastromed/`), which extends `stone` with the RastroMED orange accent and
the accent fill on progress bars. No inline script or inline style is used; the harness page keeps
`default-src 'self'` and a token-injected `<meta name="rastromed-token">`.

Rebuild after changing `harness-ui/` (Node is only needed to rebuild; the Python runtime does not
use Node):

```sh
cd harness-ui
npm ci
npm run typecheck
npm run build          # writes ../harness-dist
npx astryx doctor --built ../harness-dist
```

## Report and determinism

- `meta.cases_sha256` hashes the ordered `(name, template, seed)` list; each case carries its
  `scenario_sha256`; seeds are fixed. Two runs on the same inputs produce the same metrics.
- `runtime_ms` is wall-clock around policy planning + simulation and varies between runs; it is the
  only intentionally non-deterministic field.
- `oracle_topk` rows have `deployable: false` and `kind: "oracle"`; the UI excludes them from the
  "best deployable policy" tile.
- `meta.disclaimer` is stored in the report so exported JSON also carries the synthetic caveat.

## Tests

`tests/test_harness.py` covers policy metadata, allow-list and parameter validation, plan budgets,
oracle label use, report shape, determinism (ignoring runtime), aggregation, CLI and report
writing. `tests/test_server.py` covers `POST /api/harness/run`, bad bodies, authentication/host
checks, `/harness/` asset serving, token injection, CSP, redirect and path-traversal rejection.
`harness-dist/` must exist for the static tests (otherwise they skip).

## Limits

- Synthetic generator, simulated acceptance (0.9 fraud / 0.05 legit), centralised root, one
  expansion per account, single balance snapshot: no claim about real-world recovery rates.
- The harness compares heuristics on this generator; it is not a benchmark of vendors or a
  compliance tool.
- Local single-user server without TLS; do not expose it to a network.
- `oracle_topk` is budget-constrained and greedy; it is a reference, not an optimum.
