# Architecture

RastroMED is a Python 3.13 standard-library package with one deterministic pipeline, a SQLite
persistence layer, and three interfaces (CLI, WSGI API/UI, reports) on top of the same service.

## Layers and dependencies

```
model  <-  synthetic
  ^          |
  |          v
features -> risk -> paths -> policy -> simulate
                              |          |
                              v          v
                         service (pure pipeline + events + graph)
                              |
             +----------------+----------------+
             v                v                v
           store            report          benchmark
             ^                ^
             |                |
           server           __main__ (CLI)
```

- `model`, `synthetic`, `features`, `risk`, `paths`, `policy`, `simulate`, `audit`, `service.analyze_scenario`
  are pure: no I/O, no clock, no randomness except the seeded hash-based RNG in `simulate`.
- `store` is the only module that touches SQLite. `server` is the only module that touches HTTP.
- `report` only formats a run dictionary. `benchmark` calls the same pure pipeline the service uses.
- `rastromed.benchmark` is also exposed as `benchmark.py` at the repository root, and the CLI wraps it.
- `harness` reuses the pure pipeline (`features`, `risk`, `paths`, `policy`, `simulate`): every policy gets the same prepared trace and runs through the same simulator on the seeded suite. `harness-ui/` is a React 19 + Astryx client built into `harness-dist/`; `server` serves it at `/harness/` and exposes `POST /api/harness/run`.

## Data model (`model.py`)

All records are frozen dataclasses that validate on construction. Money is integer cents; timestamps
are integer seconds since the Unix epoch.

| Type | Fields | Notes |
| --- | --- | --- |
| `Account` | `id`, `psp`, `age_days`, `balance_cents` | IDs match `^[a-z][a-z0-9-]{1,31}$`; balances non-negative |
| `Transaction` | `id`, `from_account`, `to_account`, `amount_cents`, `timestamp` | Self-transfers rejected; amount 1..10¹¹ cents |
| `GroundTruth` | `fraud_accounts`, `fraud_edges`, `contested_cents` | Labels; not present in `Observable` |
| `Scenario` | name, template, seed, accounts, transactions, root tx, victim, `truth` | Cross-references and truth invariants validated |
| `Observable` | same graph without `truth` | The only object the analysis layers accept |
| `Params` | 11 trace/policy knobs | Ranges validated; monitor score may not exceed notify score |

`Scenario.from_dict` accepts exactly the expected keys and types (bools are rejected as integers,
lists are size-capped, unknown keys fail). This is the validation boundary for anything read back
from SQLite. Canonical JSON (`sort_keys`, compact separators) is used for every checksum and stored
payload. `Scenario.sha256()` hashes the full scenario including ground truth; the stored run result
never contains ground truth.

## Generator (`synthetic.py`)

`generate(template, seed)` seeds `random.Random` from `sha256("rastromed:<template>:<seed>")`, so a
given pair always produces byte-identical output. Each scenario contains a victim, one root receiver
and a laundering network plus legitimate merchants (old accounts, at least three unrelated payers,
no outflows in the window). Template parameters:

| Template | Shape | Depth | Notes |
| --- | --- | --- | --- |
| `chain` | root → mule → mule … | 3–4 | each node forwards 78–92% |
| `fanout` | root → 5–7 mules, some forward once | 2 | large fan-out, `low_retention` |
| `pulverization` | root → 6–8 mules → 2–3 sub-mules | 2 | many small splits, ≥ R$ 100 each |
| `fast_cashout` | root → 2–3 mules → … | 3 | seconds between hops, 2–10% retained |
| `mixed` | random per-node mode | 2–3 | chains, fan-out, pulverization and merchant noise |

Delays are ≤ 1800 s (inside the default 3600 s window) and every fraud transaction is ≥ R$ 100.00
(the default `MinTransactionAmount`), so the trace can reach the whole fraud tree. Balances are
computed from opening balance plus inflows minus outflows; fraud accounts start at zero. Ground truth
is exactly the transactions whose receiver belongs to the fraud network; noise payments to merchants
are reachable candidates that must not be flagged. Hard caps: ≤ 55 fraud accounts, delay ranges and
account ages chosen to keep the graph bounded.

## Tracing (`features.trace_candidates`)

Input: `Observable` + `Params`. Output: an ordered list of `Candidate` records.

1. The queue starts with the root transaction as the inflow of the root receiver (hop 0, attributable
   amount = root amount, chain accounts = {victim, root receiver}).
2. Each account is expanded **once** (`expanded` set); the first path that reaches it wins. This makes
   the candidate graph a tree and keeps attribution deterministic. Depth stops at `max_hops`.
3. Outgoing transactions are visited in `(timestamp, id)` order inside `[inflow.timestamp,
   inflow.timestamp + hop_window_seconds]`. Transactions to the victim or to an account already on
   the current chain (cycles) are skipped. `take = min(tx.amount, remaining)` consumes the
   attributable amount in time order; transactions below `min_transaction_amount` still consume but
   do not become candidates.
4. A candidate gets `hop = parent_hop + 1`, `delay_seconds = tx.timestamp − inflow.timestamp`,
   `attributable_cents = take`.
5. Caps: `max_out_per_account` per expanded account and `max_candidates` overall. Traversal is BFS.

## Features (`features.extract`)

For every reachable account (root receiver plus each candidate receiver):

| Feature | Definition |
| --- | --- |
| `in_degree` / `single_source` | distinct senders over **all** incoming transactions / `in_degree == 1` |
| `out_degree` | distinct receivers among outflows inside the hop window |
| `outflow_cents`, `outflow_count`, `max_outflow_cents` | all outgoing transactions inside the window (including ones the trace excluded) |
| `velocity_seconds` | first outflow timestamp minus the reachable inflow timestamp, or `null` |
| `pass_through_ratio` | `outflow_cents / total incoming cents` (all incoming transactions) |
| `retention_ratio` | `balance_cents / total incoming cents` |
| `fractionation` | mean outflow amount relative to inflow (used with `outflow_count`) |
| `hop`, `parent_account`, `incoming_delay_seconds`, `incoming_tx_id` | position of the first traced inflow |

For every candidate edge: `delay_seconds`, `attributable_cents`, and tree centrality
`leaf_count` / `leaf_share` = descendant leaf count / total candidate leaves (post-order over the
candidate tree). Centrality measures how much of the traced cash-out frontier hangs below an edge.

## Risk (`risk.py`)

Additive, capped, fully explained. Every emitted contribution is `{code, points, detail}`; the score
is the sum, so it can be recomputed from the output.

**Account behaviour (max 55):**

| Code | Points |
| --- | --- |
| `new_account` | age < 30 d → 10; < 90 d → 6 |
| `fast_outflow` | first outflow ≤ 30 min → 15; ≤ 2 h → 9; ≤ 6 h → 4 |
| `fan_out` | distinct receivers ≥ 5 → 10; ≥ 3 → 6; ≥ 2 → 3 |
| `pass_through` | ratio ≥ 0.85 → 10; ≥ 0.60 → 6; ≥ 0.35 → 3 |
| `fractionation` | ≥ 3 outflows with mean ≤ 30% of inflow → 5; ≤ 45% → 3 |
| `low_retention` | balance ≤ 10% of inflow → 5; ≤ 25% → 3 |

**Network position (max 35):**

| Code | Points |
| --- | --- |
| `single_source` | all inflows from one sender → 10 |
| `depth` | hop ≥ 1 → 10 |
| `fast_inflow` | incoming delay ≤ 15 min → 10; ≤ 1 h → 6; ≤ 4 h → 3 |
| `upstream_risk` | sender account score ≥ 50 → 5; ≥ 30 → 3 |

Accounts are processed in hop order, so `upstream_risk` reads the already-computed parent score.
Account score is capped at 90.

**Transaction risk (max 100):** the receiving account's score plus `path_centrality`
(leaf share ≥ 0.25 → 10; ≥ 0.10 → 5; ≥ 0.03 → 2), capped at 100. `p_accept = clamp(score / 100,
0.05, 0.95)`. The score is a heuristic probability belief for ranking, not a calibrated probability;
the simulator does not use it.

Why these terms: on this graph, mules are young single-source accounts that forward quickly and
retain little, while merchants are old multi-source accounts with no outflow in the window. Tests pin
the exact scores for a hand-built graph and check, across templates and seeds, that true fraud
accounts score ≥ 40 while legitimate receivers stay below 40.

## Paths (`paths.rank_paths`)

Every candidate transaction ends a path: the chain of its ancestors from the root receiver. Endpoints
at intermediate nodes are kept on purpose — funds can rest at a mule's account, and a low-value
outgoing edge (for example a merchant payment) must not hide the balance on its parent.

- Root block: `root_ni = min(contested, root receiver balance)`; `root_expected = round(p_root × root_ni)`.
- Edge block: `ni_e = min(attributable_e, balance(to_e))`; `expected_e = round(p_accept_e × ni_e)`.
- Path expected: `root_expected + Σ expected_e`; path score: maximum transaction score on the path.
- Sort key: expected descending, hops ascending, last timestamp ascending, edge IDs. Rank is 1-based.

All arithmetic is integer cents with `round()` at each edge, so the ranking is reproducible.

## Policy (`policy.plan`) — automatic, no human step

Case classification, evaluated in order:

1. `contested < MinTransactionAmount` → `auto_dismiss` (`below_minimum_amount`).
2. No candidates → `auto_dismiss` (`no_downstream_candidates`).
3. No candidate with `score ≥ tx_notify_min_score` and `ni_cents > 0`: `auto_monitor` if the best
   candidate score reaches `tx_monitor_min_score`, else `auto_dismiss`.
4. `root_expected + Σ expected(qualified txs) < case_notify_min_expected_cents` → `auto_monitor`.
5. Otherwise `auto_notify`.

If the case is not `auto_notify`, every path and transaction is `skip` with
`case_not_auto_notify`, and no NI plan is produced.

If it is `auto_notify`:

- NI #0 is always the root transaction (`root_instauration`), amount `min(contested, root balance)`.
- Paths are scanned in rank order. A path with an edge that is unqualified (score below the floor or
  zero blockable balance) is skipped (`weak_link`). Paths whose expected value is below
  `path_notify_min_cents` are skipped (`expected_below_threshold`), unless all their edges are already
  selected — then they are `path_subsumed`.
- A path whose new edges fit in the remaining `max_transactions` budget is selected (`path_selected`,
  `nis_allocated`) and its new edges are appended in path order. Budget failures are skipped
  (`ni_budget_exhausted`). At most `top_k_paths` eligible paths are attempted; the rest are
  `outside_top_k`.
- Each selected edge gets one NI with `requested_cents = min(attributable, balance)` and a reason
  `path_priority`.
- A transaction decision is `notify` when it is on a selected path; otherwise `skip` with
  `no_available_balance`, `below_score_threshold`, `ni_budget_exhausted` or `no_eligible_path`.
- If no path qualifies, the case stays `auto_notify` with the root NI only and the reason
  `no_eligible_path_root_only`.
- Result paths are capped at 60 entries for reporting; `paths_total` keeps the real count.

There is no approval/consent state anywhere: `policy.plan` returns the NI plan directly and
`service.analyze_scenario` feeds it to the simulator. `policy_mode` in every result is
`automatic_deterministic`.

## Simulation (`simulate.run_simulation`)

World model: acceptance probability is 0.9 when the NI's receiver is in ground-truth
`fraud_accounts`, otherwise 0.05. A roll per transaction comes from
`sha256("<world_seed>:accept:<tx_id>")`, so outcomes are independent of NI ordering and reproducible.

1. For each NI in plan order: accepted → blocked = requested amount, receiver added to flagged set;
   refused → blocked = 0.
2. Refund order: the root transaction first, then each selected path in priority order, edges in
   chain order, duplicates removed.
3. For each accepted transaction in that order, `connected(tx)` is true when `tx` is accepted and its
   parent is connected; the root is connected when accepted. Refused or disconnected transactions
   produce no refund; a disconnected accepted transaction still counts as flagged.
4. Refund amount `= min(blocked remaining, contested − recovered)`; both are updated immediately, so
   each request sees the amounts left by the previous one.
5. Outcome reasons: `refunded`, `partial_fill`, `no_blocked_funds`, `disconnected_branch`,
   `contested_amount_exhausted`. The run closes with `recovery_fraction = recovered / contested`.

The root NI can request zero (the root receiver may have no balance); it still goes through
acceptance and still gates the continuity of every branch. Ground truth is used **only** here —
risk, paths and policy never see it.

## Service, events and graph (`service.py`, `audit.py`)

`analyze_scenario(scenario, params, world_seed)` runs the six stages and returns one dictionary:
scenario summary (+ sha256), params, `policy_mode`, `case`, `accounts` (sorted by score), `paths`,
`paths_total`, `nis`, `simulation`, `graph`, `summary`, `decisions` and `events`. It excludes
ground truth. Decisions are flat rows (`case`, `path-#`, `tx id`) with decision, score and reasons.

Events are built from the plan and simulation and chained: `hash = sha256(prev_hash +
canonical_json({seq, type, message, data}))`, with `prev_hash = 64 zeros` for seq 1. Types:
`case_classified`, `trace_completed`, `ni_issued`, `path_prioritized` (up to five selected paths),
`ni_accepted`, `account_flagged`, `ni_refused`, `refund_processed`, `refund_skipped`,
`recovery_closed`. The last event always includes the number of human steps (zero). `graph` holds
UI nodes (victim at hop −1, root receiver at 0, candidate receivers at their hop, with score, balance
and flagged flag) and edges (root plus candidates, with NI amount, notified/accepted state).

`run_analysis` splits events from the result, stores the run, and returns the merged dictionary with
`id`. `world_seed` defaults to the scenario seed. The same scenario, params and world seed always
yield identical bytes, including events and hashes.

## Persistence (`store.py`)

| Table | Columns | Notes |
| --- | --- | --- |
| `scenarios` | id, name UNIQUE, template, seed, sha256, counts, root amount, payload | Full scenario with truth; re-saving identical name+sha returns the id, different content raises |
| `runs` | id, scenario_id, params, result_sha256, case_decision, recovered, flagged, ni_count, result | Result JSON without events |
| `decisions` | id, run_id, subject_type, subject_id, decision, score, reasons | Extracted from the stored result; queryable |
| `events` | run_id, seq, type, message, data, prev_hash, hash | Primary key (run_id, seq) |

- Every statement uses bound parameters; there is no string-built SQL.
- Eight triggers (`*_no_update`, `*_no_delete` for scenarios, runs, decisions, events) raise
  `ABORT` on any UPDATE/DELETE, so immutability survives direct SQL.
- `get_scenario` re-validates the stored payload through `Scenario.from_dict` and checks its
  checksum. `get_run` recomputes the result checksum and verifies the event chain, returning
  `result_verified` and `events_verified`.
- `create_run` verifies the event chain, validates decision rows, and writes the run, decisions and
  events in one transaction.
- Database file mode 0600, directory 0700, `PRAGMA foreign_keys = ON`. No WAL, no shared cache.

## Server and UI (`server.py`, `index.html`, `app.js`, `style.css`)

Loopback `127.0.0.1:8767`. GET serves only `/`, `/app.js` and `/style.css`; the HTML has
`__TOKEN__` replaced by a per-process random token (`meta[name=rastromed-token]`). Every API action
is a JSON POST requiring exact `Host`, exact `Origin` and the token header. Endpoints:
`/api/scenarios`, `/api/scenarios/list`, `/api/analyze` (by `scenario_id` or `template`+`seed`),
`/api/runs/list`, `/api/runs/get`, `/api/report`. Bodies are capped at 16 KB, must be a JSON object
with allow-listed keys, and use strict integer validation. Errors are generic JSON with no internal
detail. The UI builds all DOM through `textContent`/`createElement` and the graph through
`createElementNS`; there is no `innerHTML`, no inline script/style, no external asset. Node columns
are ordered by parent position to reduce edge crossings; edge labels exist only for notified edges.
The client-side `fetch` calls never expose the token anywhere except the request header.

## A test-first cycle

The persistence layer was implemented test-first. `rastromed/store.py` started as a stub whose
functions raised `NotImplementedError`; `tests/test_store.py` was written against the intended API
and run inside the sandbox:

```
$ sh tools/check.sh -m unittest tests.test_store -v
ERROR: test_scenario_roundtrip_and_idempotent_save ...
  File ".../rastromed/store.py", line 7, in open_database
    raise NotImplementedError
NotImplementedError
...
Ran 14 tests in 0.006s
FAILED (errors=14)
```

`store.py` was then implemented (schema, triggers, checksums, chain validation), and the same command
returned:

```
Ran 14 tests in 0.038s
OK
```

The rest of the suite was developed with the same red/green habit. The final run is 106 tests:

```
$ sh tools/check.sh -m unittest discover -s tests -t .
Ran 106 tests in 0.408s
OK
```

## Determinism and invariants

- No module in the pure path reads the clock, the environment or the filesystem.
- Generated scenarios, risk scores, paths, plans, events and simulations are functions of
  `(template, seed)` and `Params`; the simulator additionally depends on `world_seed`.
- All ordering is explicit (sorted with tie-breakers); dict iteration over sorted inputs only.
- Result percentages are rounded to six decimals; money is integer cents.
- Immutability: runs/scenarios/decisions/events cannot be updated or deleted through SQLite.

## What was deliberately skipped

- Real DICT/Pix/PSP integration, regulation handling, 72-hour and 7-day windows, DICT marking API,
  interactive re-trace, operational-failure MED, “MED do MED”.
- Multi-root scenarios, general graphs with multiple inflows per account, flow re-routing, cycles
  in trace (the trace is deliberately a tree).
- Calibrated acceptance models, learned weights, feature stores, retraining loops.
- Authentication, multi-user separation, TLS, deployment tooling, Docker.
- Any human approval/review workflow (explicitly out of scope).

## Extension points

- New generator templates: add a branch in `_node_plan` and register the name in `TEMPLATES`.
- New risk features: compute them in `features.extract`, score them in `risk._own_contributions` or
  `_network_contributions`, and keep the sum of caps ≤ 90/100; add anchor tests.
- New policy actions: extend `policy.plan` and the threshold table; keep reasons structured and
  never add a human gate through the API.
- New simulation worlds: swap `simulate.run_simulation` for a module with the same inputs and output
  shape; the benchmark calls the same function for its strategies.
