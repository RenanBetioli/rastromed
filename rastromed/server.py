"""RastroMED local server: loopback only, single user, no outbound network.

GET serves the three static assets. Every API action is a JSON POST that must
pass an exact Host check, an exact Origin check and a per-process random token
sent in ``X-Rastromed-Token``. Request bodies are small (IDs, template, seed);
the server never reads files or opens connections based on request content.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from wsgiref.simple_server import make_server

from . import harness, report, service, store
from .model import MAX_SEED, TEMPLATES, require_int
from .synthetic import generate

HOST = "127.0.0.1:8767"
ROOT = Path(__file__).resolve().parent.parent
STATIC = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
HARNESS_DIST = ROOT / "harness-dist"
HARNESS_MIME = {
    ".js": "text/javascript", ".css": "text/css", ".html": "text/html",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
    ".woff2": "font/woff2", ".woff": "font/woff", ".ico": "image/x-icon",
    ".json": "application/json",
}
MAX_BODY = 16_384
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
HARNESS_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
               "font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
               "base-uri 'none'; form-action 'none'")
REPORT_FORMATS = {"md": "md", "markdown": "md", "json": "json"}
HARNESS_ASSET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


def _harness_file(path: str) -> Path | None:
    """Resolve /harness/<path> inside harness-dist only, or None."""
    if path in ("/harness", "/harness/"):
        rel = "index.html"
    elif path.startswith("/harness/"):
        rel = path[len("/harness/"):]
        if not HARNESS_ASSET_RE.fullmatch(rel) or ".." in rel.split("/"):
            return None
    else:
        return None
    base = HARNESS_DIST.resolve()
    candidate = (base / rel).resolve()
    if candidate != base and base not in candidate.parents:
        return None
    if not candidate.is_file() or candidate.suffix.lower() not in HARNESS_MIME:
        return None
    return candidate


class BodyTooLarge(Exception):
    pass


def _scenario_summary(scenario_id: int, scenario) -> dict:
    return {
        "id": scenario_id, "name": scenario.name, "template": scenario.template,
        "seed": scenario.seed, "accounts": len(scenario.accounts),
        "transactions": len(scenario.transactions),
        "root_amount_cents": scenario.truth.contested_cents,
    }


def create_app(db: sqlite3.Connection, token: str, host: str = HOST):
    origin = "http://" + host

    def respond(start_response, status, data, content_type="application/json; charset=utf-8",
                csp=CSP, extra_headers=()):
        body = data if isinstance(data, bytes) else json.dumps(
            data, ensure_ascii=False).encode("utf-8")
        headers = [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Content-Security-Policy", csp),
            ("X-Frame-Options", "DENY"),
            ("Referrer-Policy", "no-referrer"),
            ("Cross-Origin-Opener-Policy", "same-origin"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
        ]
        headers.extend(extra_headers)
        start_response(status, headers)
        return [body]

    def read_json(env, limit):
        try:
            length = int(env.get("CONTENT_LENGTH", ""))
        except (TypeError, ValueError):
            raise ValueError("content length required")
        if length <= 0:
            raise ValueError("empty body")
        if length > limit:
            raise BodyTooLarge()
        if env.get("CONTENT_TYPE", "").split(";")[0].strip() != "application/json":
            raise ValueError("application/json required")
        raw = env["wsgi.input"].read(length)
        if len(raw) != length:
            raise ValueError("incomplete body")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("object expected")
        return data

    def dispatch(path, data):
        keys = set(data)
        if path == "/api/scenarios/list":
            if keys:
                raise ValueError("unexpected fields")
            return {"scenarios": store.list_scenarios(db)}
        if path == "/api/scenarios":
            if keys != {"template", "seed"}:
                raise ValueError("template and seed required")
            template = data["template"]
            if template not in TEMPLATES:
                raise ValueError("unknown template")
            seed = require_int(data["seed"], "seed", 0, MAX_SEED)
            scenario = generate(template, seed)
            scenario_id = store.save_scenario(db, scenario)
            return {"scenario_id": scenario_id,
                    "scenario": _scenario_summary(scenario_id, scenario)}
        if path == "/api/analyze":
            if keys == {"scenario_id"}:
                scenario_id = require_int(data["scenario_id"], "scenario_id", 1, 2**53)
                scenario = store.get_scenario(db, scenario_id)
            elif keys == {"template", "seed"}:
                template = data["template"]
                if template not in TEMPLATES:
                    raise ValueError("unknown template")
                seed = require_int(data["seed"], "seed", 0, MAX_SEED)
                scenario_id, scenario = service.ensure_scenario(db, template, seed)
            else:
                raise ValueError("send scenario_id or template+seed")
            started = time.perf_counter()
            run = service.run_analysis(db, scenario)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return {"run_id": run["id"], "result": run, "elapsed_ms": elapsed_ms}
        if path == "/api/runs/list":
            if keys - {"scenario_id"}:
                raise ValueError("unexpected fields")
            scenario_id = data.get("scenario_id")
            if scenario_id is not None:
                scenario_id = require_int(scenario_id, "scenario_id", 1, 2**53)
            return {"runs": store.list_runs(db, scenario_id)}
        if path == "/api/runs/get":
            if keys != {"run_id"}:
                raise ValueError("run_id required")
            run_id = require_int(data["run_id"], "run_id", 1, 2**53)
            return {"run_id": run_id, "result": service.get_run_full(db, run_id)}
        if path == "/api/report":
            if keys != {"run_id", "format"}:
                raise ValueError("run_id and format required")
            run_id = require_int(data["run_id"], "run_id", 1, 2**53)
            fmt = data["format"]
            if not isinstance(fmt, str) or fmt not in REPORT_FORMATS:
                raise ValueError("unknown format")
            extension = REPORT_FORMATS[fmt]
            run = service.get_run_full(db, run_id)
            if extension == "json":
                content = report.to_json(run)
            else:
                content = report.to_markdown(run)
            return {"format": extension, "filename": "rastromed-run-%d.%s" % (run_id, extension),
                    "content": content}
        if path == "/api/harness/run":
            if keys - {"policies", "params"} or "policies" not in keys:
                raise ValueError("policies required; optional params")
            policies = harness.validate_policies(data["policies"])
            overrides = data.get("params", {})
            if not isinstance(overrides, dict):
                raise ValueError("params must be an object")
            params = harness.params_from_overrides(overrides)
            return {"report": harness.run_harness(policies=policies, params=params)}
        raise KeyError("unknown endpoint")

    def application(env, start_response):
        if env.get("HTTP_HOST") != host:
            return respond(start_response, "403 Forbidden", {"error": "invalid host"})
        path = env.get("PATH_INFO", "")
        method = env.get("REQUEST_METHOD", "")
        if method == "GET" and path == "/harness":
            return respond(start_response, "301 Moved Permanently", {"error": "use /harness/"},
                           extra_headers=[("Location", "/harness/")])
        if method == "GET" and (path == "/harness/" or path.startswith("/harness/")):
            asset = _harness_file(path)
            if asset is None:
                return respond(start_response, "404 Not Found", {"error": "not found"})
            body = asset.read_bytes()
            if asset.name == "index.html":
                body = body.replace(b"__TOKEN__", token.encode("ascii"))
            mime = HARNESS_MIME[asset.suffix.lower()]
            return respond(start_response, "200 OK", body, mime + "; charset=utf-8",
                           csp=HARNESS_CSP)
        if method == "GET" and path in STATIC:
            name, mime = STATIC[path]
            body = (ROOT / name).read_bytes()
            if path == "/":
                body = body.replace(b"__TOKEN__", token.encode("ascii"))
            return respond(start_response, "200 OK", body, mime + "; charset=utf-8")
        if method != "POST" or not path.startswith("/api/"):
            return respond(start_response, "404 Not Found", {"error": "not found"})
        if (env.get("HTTP_ORIGIN") != origin or
                not secrets.compare_digest(env.get("HTTP_X_RASTROMED_TOKEN", ""), token)):
            return respond(start_response, "403 Forbidden", {"error": "invalid origin or token"})
        try:
            data = read_json(env, MAX_BODY)
            return respond(start_response, "200 OK", dispatch(path, data))
        except BodyTooLarge:
            return respond(start_response, "413 Payload Too Large", {"error": "request body too large"})
        except PermissionError:
            return respond(start_response, "403 Forbidden", {"error": "forbidden"})
        except KeyError:
            return respond(start_response, "404 Not Found", {"error": "not found"})
        except (ValueError, TypeError, UnicodeError):
            return respond(start_response, "400 Bad Request", {"error": "invalid request"})
        except sqlite3.Error:
            return respond(start_response, "500 Internal Server Error", {"error": "storage error"})

    return application


def open_database(path=None) -> sqlite3.Connection:
    if path is None:
        path = os.environ.get("RASTROMED_DB") or str(ROOT / ".local" / "rastromed.sqlite3")
    return store.open_database(path)


def main() -> None:
    os.umask(0o077)
    token = secrets.token_urlsafe(32)
    db = open_database()
    application = create_app(db, token)
    print("RastroMED: http://%s  (Ctrl+C to stop)" % HOST, flush=True)
    with make_server("127.0.0.1", 8767, application) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.", flush=True)


if __name__ == "__main__":
    main()
