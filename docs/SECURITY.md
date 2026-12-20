# Security notes

RastroMED is a local, single-user, read-only-on-the-network portfolio prototype. This document
states what it protects, where the trust boundaries are, and what it explicitly does not protect.
It is not a production security certification.

## Trust boundaries

| Boundary | Untrusted side | Trusted side | Controls |
| --- | --- | --- | --- |
| Browser → local HTTP server | Any web page or process able to reach `127.0.0.1:8767`, and any HTML/JS loaded from a hostile origin | `rastromed.server.create_app` | Exact `Host` check on every request; exact `Origin` plus a per-process random token (`X-Rastromed-Token`, constant-time compare) on every POST; the root explorer serves three fixed files, and `/harness/` serves only files inside `harness-dist/`; JSON content type and a 16 KB body limit; generic error bodies |
| HTTP request → application logic | Request bodies, IDs, template names, seeds, formats | `dispatch` in `server.py` and the service layer | Body must be a JSON object with an allow-listed key set; IDs must be true integers in range; template must be one of five constants; seed 0..2³¹−1; format one of `md`/`markdown`/`json`; no request value is used as a path, URL, SQL fragment or format string with attacker-controlled placeholders |
| Persisted scenario → analyzer | Rows stored in SQLite (including any row inserted by another local process) | `store.get_scenario` → `Scenario.from_dict` | Payload is re-parsed as JSON and reconstructed through the validating dataclasses: key sets, types, regex identifiers, count limits, numeric ranges, cross-references and ground-truth invariants; checksum recomputed and compared |
| Ground truth → analysis | Label data (`GroundTruth`) | Features, risk, paths, policy | Analysis functions receive only `Observable` (no truth attribute); truth is used solely inside `simulate.run_simulation` for the acceptance probability, and results never include truth fields |
| CLI → local database | Local user input | `store`, service | argparse types; the same validation paths as the API; SQL uses bound parameters |
| Process → host | Code paths that might escape the sandbox or reach the network | OS / sandbox | No network client code, no subprocess, no `eval`/`exec`/`importlib`, no dynamic templates; verification runs under `bwrap` with read-only root and no network |

## Controls in place

**HTTP layer (`rastromed/server.py`)**

- Loopback only: `make_server("127.0.0.1", 8767, ...)`; the `Host` header must equal
  `127.0.0.1:8767`. A requirement for an exact `Origin` (`http://127.0.0.1:8767`) plus a random
  token makes cross-site POSTs from a browser fail even if a page guesses the port.
- The token is generated with `secrets.token_urlsafe(32)` per process and injected only into the
  served HTML; static JS/CSS responses never contain it. Comparison uses `secrets.compare_digest`.
- Request bodies: `Content-Length` required and positive; `> 16384` bytes → 413 before reading;
  content type must be `application/json`; the body is read with the declared length and must arrive
  completely; `json.loads` must produce a dict; non-objects, invalid JSON and non-UTF-8 → 400.
- The dispatch table has seven endpoints. Unknown paths and non-GET static requests → 404; all API
  actions are POST-only. There is no endpoint that accepts a filename, URL, SQL, template text or
  executable expression. Report filenames are built from an integer run id and a fixed extension.
- `POST /api/harness/run` accepts only `policies` (1–5 allow-listed names from five constants, no
  duplicates) and optional `params` (a flat object with the eight editable integer thresholds,
  each checked for true-integer type and range; unknown keys and `tx_monitor_min_score >
  tx_notify_min_score` rejected). No policy code, expression or file path is taken from the request;
  the harness imports the same in-process modules as the CLI and runs the 16 fixed seeded cases.
- `/harness` redirects (301) to `/harness/`. `/harness/` and `/harness/<asset>` resolve only inside
  `harness-dist/`: the relative path must match `^[A-Za-z0-9][A-Za-z0-9._/-]*$`, contain no `..`
  segment, resolve inside the directory, be a regular file and carry an allow-listed extension
  (`.js`, `.css`, `.html`, `.svg`, `.png`, `.jpg`, `.woff2`, `.woff`, `.ico`, `.json`). Anything else
  is 404 before any file read. The page HTML gets the per-process token injected into its
  `<meta name="rastromed-token">` exactly like the explorer; built asset files never contain it.
- Responses carry `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, a restrictive CSP (below),
  `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin`.
  Error bodies are generic (`invalid host`, `invalid origin or token`, `invalid request`,
  `not found`, `request body too large`, `storage error`) and do not echo exceptions.
- Hostile inputs tested in `tests/test_server.py`: wrong host and port, missing or wrong origin,
  missing/empty/wrong token, missing/wrong content type, missing/negative/large content length,
  incomplete bodies, oversized bodies, non-object JSON, malformed JSON, unknown templates, bools and
  strings where integers are expected, negative and out-of-range IDs and seeds, extra keys, unknown
  formats, unknown endpoints, traversal-style paths (`/../server.py`, `/rastromed/server.py`,
  `/api/../rastromed/store.py`), and unknown run/scenario IDs (generic 404).

**UI (`index.html`, `app.js`, `style.css`)**

- CSP: `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self';
  frame-ancestors 'none'; base-uri 'none'; form-action 'none'`. The harness page uses the same policy
  with `img-src 'self' data:` and `font-src 'self' data:` for bundled icons/fonts; it still forbids
  inline script and inline style and has no `unsafe-eval`. No `unsafe-inline`, no `unsafe-eval`.
- No inline scripts, inline event handlers, inline `style` attributes or `<style>` blocks. All event
  listeners are attached in `app.js`.
- All dynamic text — scenario names, account IDs, PSP names, reason codes, messages, amounts — is
  rendered with `textContent`/`createTextNode`. Nodes are created with `document.createElement` or
  `document.createElementNS` for the SVG; there is no `innerHTML`, `outerHTML`,
  `insertAdjacentHTML`, `document.write`, `eval`, `Function` constructor or `javascript:` URL.
- The SVG graph is generated from the run JSON in the browser; no HTML from the server or from
  stored data is interpreted as markup.
- Only local assets: no fonts, CDNs, analytics, images or network calls other than same-origin
  `/api/*` POSTs. The only absolute URL in the JS is the SVG namespace constant.
- No approval or rejection control exists in the UI. `tests/test_ui_static.py` enforces the absence
  of HTML sinks, external URLs, inline styles and approval controls.
- Browser storage and cookies are not used.

**Storage (`rastromed/store.py`)**

- SQLite file created with mode 0600 inside a directory created/chmodded 0700; the server sets
  `umask(077)` at startup. Default location is `.local/rastromed.sqlite3` (git-ignored).
- Every SQL statement is a constant with bound parameters. There is no string interpolation of
  request or stored values into SQL; no dynamic table or column names.
- Immutability: triggers on `scenarios`, `runs`, `decisions` and `events` abort any UPDATE or
  DELETE. The API offers no mutation of stored rows. Runs are append-only inserts in one transaction
  together with decisions and events; a broken event chain aborts the whole insert.
- Integrity: scenario checksum equals `sha256(canonical JSON)`; `get_scenario` re-validates and
  re-hashes. Run result checksum is recomputed on read (`result_verified`). Events are hash-chained
  and verified on insert and on read (`events_verified`). Events record a closing line with zero
  human steps.
- Decision rows are validated before insert: subject type in `{case, path, tx}`, ID length 1..64,
  decision length 1..32, bounded reason list, numeric or null score.
- Fault isolation: a storage error becomes a generic 500; validation errors are 400; missing rows
  are 404.

**Code and data handling**

- No dynamic code execution, no `pickle`, no `yaml`, no `subprocess`, no `os.system`, no
  `eval`/`exec`, no `importlib` from data, no template strings built from input.
- No outbound network code exists in the package. The only socket user is `wsgiref` binding to
  loopback.
- No real data: generator is fully synthetic; `Random` is seeded from hashes; the simulated
  acceptance uses a hash-based per-transaction RNG.
- Identifiers (`account_id`, `tx_id`, scenario `name`, `psp`) are regex-validated before entering
  the model. Strings that reach the UI are data, never markup or code.
- Test and benchmark execution is confined with `bwrap --unshare-all` (no network namespace, root
  remounted read-only, project read-only, 64 MB tmpfs for `.local`), clean environment, `prlimit`
  limits and a probe that checks all of those before the run (`tools/check.sh`,
  `tools/sandbox_probe.py`).

## What this design does not protect against

- **A local attacker with the same OS account.** They can read the SQLite file and the process
  memory, and can call loopback endpoints with the token if they can read the served page. The
  server is single-user by design; there is no login, no role model, no encryption at rest.
- **Exposure beyond loopback.** Binding to `127.0.0.1` and the exact `Host` header are the main
  network protections. Putting this behind a proxy, binding `0.0.0.0`, or exposing the port would
  break the threat model (no TLS, no rate limiting beyond a single-threaded server, no CSRF token
  rotation).
- **Side channels and resource exhaustion.** Bodies are capped, but a local process can still spam
  requests and fill `.local` with runs (disk quota is the only bound besides the per-run limits).
  Scenario sizes are bounded (2000 accounts / 20000 transactions when loaded from disk; the generator
  produces far fewer), and analysis is linear-ish in candidates, but there is no per-request timeout
  inside the server.
- **Supply chain.** There are no third-party packages; Python and SQLite are trusted. The sandbox
  is the boundary for untrusted code, not for a hostile CPython build.
- **Data protection.** Everything is synthetic. There is no personal data, no LGPD/GDPR processing,
  no real bank secrecy concerns. Do not put real transaction data into this prototype.
- **Model risk.** Scores, thresholds and acceptance probabilities are heuristics tuned to the
  generator. A false positive or false negative here has no real-world consequence, but it would in a
  real deployment. There is no model governance, drift monitoring, explainability review board or
  appeal process.
- **Audit tamper evidence is local-only.** Hash chaining detects edits made without recomputing the
  chain; a local attacker who can write the database file can rewrite the whole chain. There is no
  external witness, signing key or remote log.

## Production considerations (out of scope here)

A real implementation would need: participation agreements and regulated reporting with the Pix
rules and the Central Bank; authenticated, mutually verified PSP-to-PSP and DICT APIs; secure key
management and message signing; access control, segregation of duties and audit retention; personal
data protection and legal basis; calibrated risk models with monitoring, fairness and false-positive
handling; SLA-bound asynchronous processing matching the real 72-hour refund and 7-day analysis
windows; rate limiting, timeouts and sandboxed execution; and a human-oversight policy for whatever
regulation requires — this prototype deliberately models none of that.

## Reporting

This is a portfolio project with no production deployment. If you find a flaw in the sandboxed
demo, open an issue describing the input and the observed behavior; do not include real data.
