# RastroMED

![RastroMED: automated recovery pipeline from synthetic case to bounded trace, risk features, path priority, automatic policy and simulated NIs and refunds](docs/overview.svg)

### Automatic Pix MED 2.0-style recovery tracing on synthetic transaction graphs.

RastroMED models the public flow of Brazil's Pix **Mecanismo Especial de Devolução (MED 2.0)**:
a payer PSP instaurates a recovery over a root Pix transaction under fraud suspicion, the system
traces onward transactions **beyond the first receiving account**, ranks recovery **paths**, and
sends **Notificações de Infração (NIs)** to the transactions most likely to be on the cash-out path.
Receiving PSPs block balances and analyse the NIs; refunds are then processed **sequentially**, each
one limited to the funds actually blocked, with the outstanding amount updated after every request.

Every decision is an **automatic, deterministic, explainable policy outcome**. There is no approval
queue, no consent step and no human review anywhere in the flow.

Python 3.13 standard library only (`sqlite3`, `wsgiref`, `dataclasses`, …), no package install needed
to run the core, no Docker, no network, no LLM/API call, no real data. Everything is synthetic and
reproducible from a seed. The optional policy harness page (`/harness/`) ships prebuilt React 19 +
Astryx assets in `harness-dist/`; Node is only needed to rebuild `harness-ui/`.

[Português](README.pt-BR.md) · [Architecture](docs/ARCHITECTURE.md) · [Security boundary](docs/SECURITY.md) · [Domain notes](docs/MED2_0.md) · [Evaluation](evaluation/README.md) · [Harness](docs/HARNESS.md)

## What it does

| Capability | Implemented behavior |
| --- | --- |
| Scenarios | Five synthetic templates (`chain`, `fanout`, `pulverization`, `fast_cashout`, `mixed`), deterministic from `(template, seed)`, with ground truth kept outside the analysis view |
| Tracing | Breadth-first trace from the root transaction: `MinTransactionAmount`, `HopWindow`, `MaxHops`, a candidate cap and a per-account fan-out cap; each account is expanded once; attributed flow is consumed in time order; cycles and the victim are skipped |
| Features | Per account: velocity, fan-out, pass-through, fractionation, retention, in/out degree, single-source flag, depth, incoming delay, upstream risk. Per edge: delay, attributable flow, leaf-path centrality |
| Risk | Additive 0–100 score with every contribution listed (code, points, detail): account risk up to 90 (behaviour 55 + network 35), transaction risk up to 100 (account risk + path centrality 10) |
| Path prioritization | Every root-to-transaction chain is ranked by expected recoverable value (`p_root × Σ p_accept(score) × min(attributable flow, receiver balance)`), top-K paths and a hard cap on the number of NIs |
| Automatic policy | Case: `auto_notify`, `auto_monitor` or `auto_dismiss`. Path and transaction: `notify` or `skip`. Structured reason codes for every outcome; no human step exists in code, API, CLI or UI |
| NI simulation | Receiving-PSP acceptance is simulated per process with a per-`(seed, tx)` RNG (0.9 for true fraud accounts, 0.05 otherwise); accepted NIs block the requested amount and flag the receiver in DICT, refused NIs release nothing |
| Sequential refunds | First request always to the root receiver; later requests follow selected-path priority; only continuous chains of accepted NIs are refundable; each refund is capped by blocked funds and by the contested amount still outstanding |
| Persistence | SQLite: scenarios, immutable runs, decisions and an append-only hash-chained event log; SQLite triggers abort updates/deletes; DB 0600 inside a 0700 directory |
| Interfaces | CLI (`python3.13 -m rastromed …`), local WSGI API + explorer UI on `127.0.0.1:8767`, policy harness page at `/harness/`, JSON/Markdown report export |
| Evaluation | 16 seeded synthetic cases compared with a MED 1.0-style baseline (root receiver only), risk/saldo heuristics and a label-aware top-K greedy oracle; results in `evaluation/results.json` and `evaluation/harness.json` |
| Harness | `harness` CLI subcommand + `POST /api/harness/run` + `/harness/` page: pick policies, adjust RastroMED thresholds and compare on the same simulator (see [docs/HARNESS.md](docs/HARNESS.md)) |
| Tests | 122 `unittest` tests, run in a read-only, network-less `bwrap` sandbox with resource limits |

## The flow

![Example synthetic recovery graph: victim pays R$ 1.000, the root receiver fans out to mules, and the prioritized path M1 to M2 to M5 receives Notificações de Infração while other branches are skipped](docs/flow.svg)

1. **Instauration.** A synthetic victim pays the root receiver. The root transaction is the contested amount.
2. **Trace.** From the root receiver, every outgoing transaction inside the hop window, above the minimum amount and within the depth limit becomes a candidate. Outgoing payments to unrelated older merchants are traced too, so false positives are possible and tested.
3. **Risk and priority.** Each reachable account and each candidate transaction receives an additive score with visible contributions. Every candidate ends a root-to-transaction path; paths are ranked by expected recoverable value using risk-adjusted acceptance and the receiver's available balance.
4. **Automatic policy.** The case is classified by thresholds. If it is `auto_notify`, the root transaction always gets NI #0 and eligible paths are selected in rank order until the top-K cap or the NI budget is reached. Paths with a low-score or zero-balance edge are skipped; so are transactions below the score floor.
5. **Blocking and analysis.** The simulator decides acceptance per NI deterministically from `(world_seed, tx_id)`; accepted NIs flag the receiver in DICT even when they will never be refunded.
6. **Sequential refunds.** Root receiver first, then the selected paths in priority order, ancestors before descendants. Refunds are limited to blocked funds and to the remaining contested amount.
7. **Closure.** Every step is written to an append-only event chain and the run is stored immutably.

## Automatic decisions (no human review)

| Level | Decision | When | Effect |
| --- | --- | --- | --- |
| Case | `auto_notify` | At least one candidate reaches the notify score with balance to block and expected recovery reaches the case threshold | Issue root NI and prioritize paths |
| Case | `auto_monitor` | Candidates exist but none qualifies, or expected recovery is below threshold | No NIs, no refunds; reasons recorded |
| Case | `auto_dismiss` | Contested amount below `MinTransactionAmount`, no downstream candidates, or every candidate below the monitor score | No NIs, no refunds; reasons recorded |
| Path | `notify` | All edges qualified, expected value above path threshold, budget available (or path is a subsumed prefix) | Its new transactions enter the NI plan |
| Path | `skip` | Weak link, expected below threshold, NI budget exhausted, or outside top-K | Reason code recorded |
| Tx | `notify` / `skip` | Selected by a prioritized path / below threshold, no balance, budget exhausted or no selected path | NI issued or not |

Default thresholds: notify score 40, monitor score 25, path expected R$ 50.00, case expected R$ 50.00,
`max_transactions` 12, `top_k_paths` 6, `MinTransactionAmount` R$ 100.00, `HopWindow` 3600 s,
`MaxHops` 5. These are policy inputs, not learned parameters. There is no endpoint, table column or
button for approval, rejection or consent — the policy module is the only decision maker.

## Architecture

| Module | Responsibility |
| --- | --- |
| `rastromed/model.py` | Frozen dataclasses, strict validation, `Observable`/`Scenario` split, canonical JSON, hashing |
| `rastromed/synthetic.py` | Deterministic generator with ground truth (fraud chains, fan-out, pulverization, fast cash-out, legitimate merchants) |
| `rastromed/features.py` | Bounded tracing and account/edge feature extraction |
| `rastromed/risk.py` | Additive, explainable account and transaction scores |
| `rastromed/paths.py` | Path enumeration and expected-value ranking |
| `rastromed/policy.py` | Case/path/transaction classification, thresholds, budget selection, reasons |
| `rastromed/simulate.py` | Acceptance, DICT marking, continuity rule, sequential refunds |
| `rastromed/audit.py` | Hash-chained event helpers |
| `rastromed/store.py` | SQLite schema, immutability triggers, parameterized queries |
| `rastromed/service.py` | Pipeline orchestration, result assembly, persistence |
| `rastromed/report.py` | JSON and Markdown export |
| `rastromed/server.py` | Loopback WSGI app: static UI, token-protected JSON POST API |
| `rastromed/benchmark.py` | Baseline, oracle and metrics |
| `rastromed/harness.py` | Policy comparison harness (allow-listed policies, report, validation) |
| `rastromed/__main__.py` | CLI (`generate`, `analyze`, `show`, `report`, `benchmark`, `harness`, `serve`) |
| `harness-ui/` + `harness-dist/` | Prebuilt React 19 + Astryx harness page served at `/harness/` |

Details, invariants and the weight tables are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quickstart

Verified with `/usr/bin/python3.13` on Linux. Run from the project directory:

```sh
python3.13 -m rastromed serve          # UI + API at http://127.0.0.1:8767
```

```sh
python3.13 -m rastromed generate --template mixed --seed 7
python3.13 -m rastromed analyze --template mixed --seed 7
python3.13 -m rastromed analyze --template fanout --seed 11 --json
python3.13 -m rastromed show --run 1
python3.13 -m rastromed report --run 1 --format md
python3.13 -m rastromed report --run 1 --format json --out /tmp/run-1.json
python3.13 -m rastromed benchmark --output evaluation/results.json
python3.13 -m rastromed harness run
python3.13 -m rastromed harness run --policies rastromed,first_receiver,risk_only,greedy,oracle_topk
```

The database defaults to `.local/rastromed.sqlite3` (0600 inside a 0700 directory); override with
`--db path` or `RASTROMED_DB`. The server generates a fresh random token per process and injects it
into the page; API calls need `X-Rastromed-Token`, the exact `Origin` and the exact `Host`.

The UI at `/` lets you pick a template and seed, run the analysis, inspect the case decision and
its reasons, the metric cards, an expandable risk table, the path ranking, the NI and refund
tables, a client-side SVG graph, and the event timeline. Past runs can be reloaded.

The policy harness lives at `http://127.0.0.1:8767/harness/` (source in `harness-ui/`, built into
`harness-dist/`): pick policies, move RastroMED thresholds, run the comparison and inspect the
ranking, per-template bars and per-case detail. See [docs/HARNESS.md](docs/HARNESS.md).

## Benchmark results

Real output of `benchmark.py` on 16 synthetic cases (5 templates, fixed seeds, 544 accounts, 528
transactions, 230 ground-truth fraud accounts, R$ 247,176.00 contested in total):

| Strategy | Mean recovery | Pooled recovery | Flagged precision | Flagged recall | Mean NIs | Mean runtime |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `rastromed` | 61.37% | 56.07% | 1.0000 | 0.7067 | 9.06 | 2.13 ms |
| `med1_baseline` (root receiver only) | 9.65% | 10.31% | 1.0000 | 0.1075 | 1.00 | 0.05 ms |
| `oracle_topk` (greedy, true labels) | 61.79% | 56.31% | 1.0000 | 0.7120 | 9.06 | 0.41 ms |

`recovery_fraction` is recovered cents divided by the root amount; precision/recall refer to
accounts flagged in DICT versus ground-truth fraud accounts. Per-case numbers, hashes and the full
method are in [evaluation/README.md](evaluation/README.md) and `evaluation/results.json`.

Read this honestly: the generator deliberately makes mules young, single-source and fast while
merchants are old and multi-source, so precision saturates at 1.0 and the policy lands within one
point of a label-aware oracle. That is a property of this synthetic world, not evidence of
real-world accuracy. The oracle is a greedy heuristic with the same budget rules, not an optimum;
`rastromed` is slightly above it on `pulverization` because the two strategies select different
path sets under the same budget and simulated acceptance is random.

## Policy harness

`harness.py` compares recovery policies on the same 16-case synthetic suite, passing the same
pre-computed trace, risk table and path ranking to every policy and simulating with the same rules.
Run on 2026-12-20 (`evaluation/harness.json`):

| Policy | Kind | Mean recovery | Pooled recovery | Flagged precision | Flagged recall | Mean NIs |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `rastromed` | policy | 61.37% | 56.07% | 1.0000 | 0.7067 | 9.06 |
| `risk_only` | heuristic | 60.14% | 54.10% | 1.0000 | 0.7517 | 9.94 |
| `greedy` | heuristic | 52.14% | 42.48% | 0.9911 | 0.7267 | 11.00 |
| `first_receiver` | baseline | 9.65% | 10.31% | 1.0000 | 0.1075 | 1.00 |
| `oracle_topk` | oracle (not deployable) | 61.79% | 56.31% | 1.0000 | 0.7120 | 9.06 |

The root NI is always issued and `max_transactions` caps additional NIs beyond the root for every
policy, so the comparison is budget-neutral. `oracle_topk` sees the true labels but still follows
the same budget and refund rules: it is a label-aware reference, **not a strict upper bound** (it
scores below RastroMED on `pulverization`). Try it with:

```sh
python3.13 -m rastromed harness run --policies rastromed,first_receiver,risk_only,greedy,oracle_topk
python3.13 -m rastromed harness run --cases /path/to/holdout.json --suite my-holdout
```

Keep any holdout case file outside the repository. Full policy definitions, HTTP API
(`POST /api/harness/run`), UI controls, determinism notes and limits are in
[docs/HARNESS.md](docs/HARNESS.md).

## Tests and sandbox

```sh
sh tools/check.sh tools/sandbox_probe.py                                   # preflight
sh tools/check.sh -m unittest discover -s tests -t .                       # 122 tests
sh tools/check.sh benchmark.py --output - > evaluation/results.json        # benchmark
```

`tools/check.sh` wraps Python in `bwrap --unshare-all` with the project read-only, a 64 MB tmpfs for
`.local`, no host home, clean environment, resource limits (`prlimit`) and loopback-only networking.
The probe asserts read-only mounts, hidden host home, clean env, rlimits, no network and tmpfs quota
before any test runs. The test suite covers model validation, the generator, tracing, features, risk,
paths, policy, simulation, persistence triggers, service, reports, CLI, the policy harness,
WSGI boundaries (including `/api/harness/run` and `/harness/` asset serving with traversal
rejection) and UI static checks. A test-first cycle is documented in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#a-test-first-cycle).

## Security

Local-only, single-user threat model: exact `Host`/`Origin`/per-process token on every POST, small
body limit, strict JSON object input with allow-listed keys, no dynamic code, no filesystem or
network access driven by requests, parameterized SQL, 0600 SQLite with immutability triggers,
hash-chained events, CSP `default-src 'self'` with no inline script or style, and UI rendering via
`textContent`/`createElementNS` only. The harness endpoint only accepts allow-listed policy names
and bounded integer overrides; `/harness/` serves static files from `harness-dist/` only, rejecting
`..` segments and unknown extensions. Full trust boundaries, hostile-input table and limitations:
[docs/SECURITY.md](docs/SECURITY.md).

## Limits and honest notes

- **Not a real antifraud system.** It does not talk to Pix, DICT, the Brazilian Central Bank or any
  PSP, uses no real data and does not implement regulation, PSP contracts, real 72-hour refund or
  7-day analysis windows, or the DICT marking API.
- **Synthetic only.** Decisions are automatic on generated data; scores and thresholds were tuned
  to this generator. Precision/recall/runtime numbers do not generalize.
- **Simplified MED 2.0.** One root transaction; each account expanded once; cycles not followed;
  balances are a single snapshot; attribution is greedy in time order; only the automated flow is
  modelled (no interactive re-trace, no operational-failure cases, no “MED do MED”).
- **Simulated acceptance.** 0.9/0.05 probabilities are a stand-in for PSP analysis, not a calibrated
  risk model; no real-time constraints are measured.
- **Local single-user server.** `wsgiref` single-threaded, loopback only, token per process; not
  hardened or intended for exposure.
- Deliberately skipped: real integrations, authentication/multi-user, Docker, background jobs,
  trainable models, any human approval workflow. The Python runtime uses the standard library only;
  the optional `/harness/` page ships prebuilt React 19 + Astryx assets (fonts and CSS bundled in
  `harness-dist/`), and Node is only needed to rebuild `harness-ui/`.

## License

MIT — see [LICENSE](LICENSE).
