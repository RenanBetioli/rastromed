"""WSGI boundary tests for the local RastroMED server."""

import io
import json
import os
import re
import tempfile
import unittest

from rastromed import server, store

HOST = server.HOST
ORIGIN = "http://" + HOST


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = store.open_database(os.path.join(self.tmp.name, "db.sqlite3"))
        self.token = "test-token-12345"
        self.app = server.create_app(self.db, self.token)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def call(self, path="/api/scenarios/list", data=None, method="POST", raw=None,
             host=HOST, origin=ORIGIN, token="__default__", content_type="application/json",
             content_length="auto"):
        if token == "__default__":
            token = self.token
        if raw is not None:
            body = raw
        elif data is None:
            body = b"" if method == "GET" else b"{}"
        else:
            body = json.dumps(data).encode("utf-8")
        if content_length == "auto":
            content_length = str(len(body))
        env = {
            "REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": "",
            "SERVER_NAME": "127.0.0.1", "SERVER_PORT": "8767",
            "SERVER_PROTOCOL": "HTTP/1.1", "wsgi.version": (1, 0),
            "wsgi.url_scheme": "http", "wsgi.input": io.BytesIO(body),
            "wsgi.errors": io.StringIO(), "wsgi.multithread": False,
            "wsgi.multiprocess": False, "wsgi.run_once": False,
            "CONTENT_TYPE": content_type, "HTTP_HOST": host,
        }
        if content_length is not None:
            env["CONTENT_LENGTH"] = str(content_length)
        if origin is not None:
            env["HTTP_ORIGIN"] = origin
        if token is not None:
            env["HTTP_X_RASTROMED_TOKEN"] = token
        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = dict(headers)

        payload = b"".join(self.app(env, start_response))
        return captured["status"], captured["headers"], payload

    def post_json(self, path, data=None, **kwargs):
        status, headers, payload = self.call(path=path, data=data, **kwargs)
        return status, headers, json.loads(payload.decode("utf-8"))

    # -- static assets ----------------------------------------------------
    def test_static_get_injects_token_and_security_headers(self):
        for path, mime in (("/", "text/html"), ("/app.js", "text/javascript"),
                           ("/style.css", "text/css")):
            status, headers, payload = self.call(path=path, method="GET", origin=None, token=None)
            self.assertEqual(status, "200 OK", path)
            self.assertTrue(headers["Content-Type"].startswith(mime))
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["X-Frame-Options"], "DENY")
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
            self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
            self.assertNotIn("unsafe-eval", headers["Content-Security-Policy"])
            if path == "/":
                self.assertIn(self.token.encode(), payload)
                self.assertNotIn(b"__TOKEN__", payload)
            else:
                self.assertNotIn(self.token.encode(), payload)

    def test_html_template_has_no_token_leftover(self):
        status, _, payload = self.call(path="/", method="GET", origin=None, token=None)
        self.assertEqual(status, "200 OK")
        text = payload.decode("utf-8")
        self.assertIn('<meta name="rastromed-token"', text)
        self.assertNotIn("innerHTML", text)

    # -- access control ---------------------------------------------------
    def test_host_origin_and_token_are_enforced(self):
        status, _, _ = self.call(path="/", method="GET", host="evil.example:8767",
                                 origin=None, token=None)
        self.assertEqual(status, "403 Forbidden")
        cases = [
            dict(host="evil.example:8767"),
            dict(host="127.0.0.1:8766"),
            dict(origin="http://evil.example"),
            dict(origin=None),
            dict(origin="https://" + HOST),
            dict(token="wrong"),
            dict(token=None),
            dict(token=""),
        ]
        for kwargs in cases:
            status, headers, _ = self.call(**kwargs)
            self.assertEqual(status, "403 Forbidden", kwargs)
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        status, _, _ = self.call()
        self.assertEqual(status, "200 OK")

    # -- routing and methods ----------------------------------------------
    def test_unknown_routes_and_methods_return_404(self):
        for path, method in (("/index.html", "GET"), ("/api/analyze", "GET"),
                             ("/api/analyze", "PUT"), ("/nope", "POST"),
                             ("/rastromed/server.py", "GET"), ("/../server.py", "GET"),
                             ("/api/../rastromed/store.py", "GET")):
            status, _, _ = self.call(path=path, method=method, data=None,
                                     raw=None if method != "GET" else b"")
            self.assertEqual(status, "404 Not Found", (path, method))
        status, _, payload = self.post_json("/api/unknown", {})
        self.assertEqual(status, "404 Not Found")
        self.assertEqual(payload, {"error": "not found"})

    # -- request body limits ----------------------------------------------
    def test_request_body_validation(self):
        status, _, _ = self.call(raw=b"{}", content_type="text/plain")
        self.assertEqual(status, "400 Bad Request")
        status, _, _ = self.call(raw=b"{}", content_length=None)
        self.assertEqual(status, "400 Bad Request")
        status, _, _ = self.call(raw=b"{}", content_length="0")
        self.assertEqual(status, "400 Bad Request")
        status, _, _ = self.call(raw=b"{}", content_length="-1")
        self.assertEqual(status, "400 Bad Request")
        status, _, _ = self.call(raw=b"\xff\xfe")
        self.assertEqual(status, "400 Bad Request")
        status, _, _ = self.call(raw=b"[1,2,3]")
        self.assertEqual(status, "400 Bad Request")
        status, _, _ = self.call(raw=b"{not json")
        self.assertEqual(status, "400 Bad Request")
        status, _, _ = self.call(raw=b'{"template": "chain", "seed": 1}',
                                 content_length="34")
        self.assertEqual(status, "400 Bad Request")  # incomplete body
        big = b'{"x": "' + b"a" * (server.MAX_BODY + 10) + b'"}'
        status, headers, payload = self.call(raw=big)
        self.assertEqual(status, "413 Payload Too Large")
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(json.loads(payload), {"error": "request body too large"})

    # -- scenarios --------------------------------------------------------
    def test_create_and_list_scenarios(self):
        status, _, payload = self.post_json("/api/scenarios", {"template": "chain", "seed": 11})
        self.assertEqual(status, "200 OK")
        scenario_id = payload["scenario_id"]
        self.assertEqual(payload["scenario"]["name"], "chain-11")
        self.assertEqual(payload["scenario"]["seed"], 11)
        self.assertGreater(payload["scenario"]["accounts"], 2)

        status, _, payload = self.post_json("/api/scenarios", {"template": "chain", "seed": 11})
        self.assertEqual(payload["scenario_id"], scenario_id)

        status, _, payload = self.post_json("/api/scenarios/list", {})
        self.assertEqual(status, "200 OK")
        self.assertEqual(len(payload["scenarios"]), 1)
        self.assertEqual(payload["scenarios"][0]["id"], scenario_id)

        for bad in (
            {"template": "nope", "seed": 1},
            {"template": "chain", "seed": True},
            {"template": "chain", "seed": "7"},
            {"template": "chain", "seed": -1},
            {"template": "chain", "seed": 2**31},
            {"template": "chain"},
            {"template": "chain", "seed": 1, "extra": 1},
            {"seed": 1},
        ):
            status, _, payload = self.post_json("/api/scenarios", bad)
            self.assertEqual(status, "400 Bad Request", bad)
            self.assertEqual(payload, {"error": "invalid request"})
        status, _, _ = self.post_json("/api/scenarios/list", {"x": 1})
        self.assertEqual(status, "400 Bad Request")

    # -- analyze / runs / report -----------------------------------------
    def test_analyze_by_template_and_fetch_run(self):
        status, headers, payload = self.post_json(
            "/api/analyze", {"template": "chain", "seed": 11})
        self.assertEqual(status, "200 OK")
        self.assertEqual(headers["Cache-Control"], "no-store")
        run = payload["result"]
        self.assertEqual(payload["run_id"], run["id"])
        self.assertIsInstance(payload["elapsed_ms"], (int, float))
        self.assertGreaterEqual(payload["elapsed_ms"], 0)
        self.assertEqual(run["scenario"]["name"], "chain-11")
        self.assertIn(run["case"]["decision"], ("auto_notify", "auto_monitor", "auto_dismiss"))
        self.assertIn("events", run)
        self.assertIn("graph", run)
        self.assertNotIn("ground_truth", json.dumps(payload).lower())

        status, _, fetched = self.post_json("/api/runs/get", {"run_id": run["id"]})
        self.assertEqual(status, "200 OK")
        self.assertEqual(fetched["result"]["summary"], run["summary"])
        self.assertTrue(fetched["result"]["events_verified"])
        self.assertTrue(fetched["result"]["result_verified"])

        status, _, listed = self.post_json("/api/runs/list", {})
        self.assertEqual([r["id"] for r in listed["runs"]], [run["id"]])
        self.assertEqual(listed["runs"][0]["scenario_name"], "chain-11")

        status, _, again = self.post_json("/api/analyze", {"template": "chain", "seed": 11})
        self.assertNotEqual(again["run_id"], run["id"])
        status, _, listed = self.post_json("/api/runs/list", {})
        self.assertEqual(len(listed["runs"]), 2)

    def test_analyze_by_scenario_id_and_invalid_inputs(self):
        status, _, payload = self.post_json("/api/scenarios", {"template": "fanout", "seed": 7})
        scenario_id = payload["scenario_id"]
        status, _, analyzed = self.post_json("/api/analyze", {"scenario_id": scenario_id})
        self.assertEqual(status, "200 OK")
        self.assertEqual(analyzed["result"]["scenario"]["template"], "fanout")

        for bad in ({}, {"scenario_id": scenario_id, "template": "chain", "seed": 1},
                    {"scenario_id": True}, {"scenario_id": "1"}, {"scenario_id": 0},
                    {"scenario_id": 99999}, {"template": "mixed"},
                    {"template": "mixed", "seed": 1, "x": 1}):
            status, _, payload = self.post_json("/api/analyze", bad)
            self.assertIn(status, ("400 Bad Request", "404 Not Found"), bad)
            self.assertEqual(set(payload), {"error"})
        status, _, _ = self.post_json("/api/analyze", {"template": "chain", "seed": 2**40})
        self.assertEqual(status, "400 Bad Request")

    def test_runs_get_list_validation(self):
        for payload in ({}, {"run_id": 999}, {"run_id": True}, {"run_id": "1"},
                        {"run_id": 0}, {"run_id": 1, "extra": 1}):
            status, _, _ = self.post_json("/api/runs/get", payload)
            self.assertIn(status, ("400 Bad Request", "404 Not Found"), payload)
        for payload in ({"scenario_id": 0}, {"scenario_id": "x"}, {"x": 1}):
            status, _, _ = self.post_json("/api/runs/list", payload)
            self.assertEqual(status, "400 Bad Request", payload)

    def test_report_endpoint(self):
        _, _, analyzed = self.post_json("/api/analyze", {"template": "chain", "seed": 11})
        run_id = analyzed["run_id"]
        status, _, payload = self.post_json("/api/report", {"run_id": run_id, "format": "md"})
        self.assertEqual(status, "200 OK")
        self.assertEqual(payload["filename"], "rastromed-run-%d.md" % run_id)
        self.assertTrue(payload["content"].startswith("# RastroMED analysis report"))
        status, _, payload = self.post_json("/api/report", {"run_id": run_id, "format": "json"})
        self.assertEqual(status, "200 OK")
        self.assertEqual(payload["filename"], "rastromed-run-%d.json" % run_id)
        parsed = json.loads(payload["content"])
        self.assertEqual(parsed["id"], run_id)
        for bad in ({"run_id": run_id, "format": "pdf"}, {"run_id": run_id},
                    {"format": "md"}, {"run_id": run_id, "format": "md", "x": 1},
                    {"run_id": run_id, "format": ["md"]}):
            status, _, _ = self.post_json("/api/report", bad)
            self.assertEqual(status, "400 Bad Request", bad)
        status, _, _ = self.post_json("/api/report", {"run_id": 999, "format": "md"})
        self.assertEqual(status, "404 Not Found")



    # -- harness ----------------------------------------------------------
    def test_harness_run_endpoint(self):
        status, _, payload = self.post_json(
            "/api/harness/run",
            {"policies": ["rastromed", "first_receiver"], "params": {"max_transactions": 3}})
        self.assertEqual(status, "200 OK")
        report = payload["report"]
        self.assertEqual(report["meta"]["harness"], "rastromed-harness")
        self.assertEqual(report["meta"]["bench"], "bench-v1")
        self.assertEqual(report["suite"]["cases"], 16)
        self.assertEqual(report["meta"]["params"]["max_transactions"], 3)
        self.assertEqual([row["policy"] for row in report["meta"]["policies"]],
                         ["rastromed", "first_receiver"])
        self.assertIn("chain", report["by_template"])
        self.assertEqual(len(report["cases"]), 16)
        for bad in ({}, {"policies": []}, {"policies": ["nope"]},
                    {"policies": ["rastromed"], "x": 1},
                    {"policies": ["rastromed"], "params": {"max_transactions": 0}},
                    {"policies": ["rastromed"], "params": {"max_transactions": True}},
                    {"policies": ["rastromed"], "params": {"nope": 1}},
                    {"policies": ["rastromed"], "params": []}):
            status, _, _ = self.post_json("/api/harness/run", bad)
            self.assertEqual(status, "400 Bad Request", bad)
        status, _, _ = self.call(path="/api/harness/run", data={"policies": ["rastromed"]},
                                 method="GET", origin=None, token=None)
        self.assertEqual(status, "404 Not Found")

    def test_harness_static_assets_and_traversal(self):
        if not server.HARNESS_DIST.exists():
            self.skipTest("harness-dist is not built")
        status, headers, payload = self.call(path="/harness/", method="GET", origin=None, token=None)
        self.assertEqual(status, "200 OK")
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertIn(self.token.encode(), payload)
        self.assertNotIn(b"__TOKEN__", payload)
        for pattern, mime in ((rb'src="\./(assets/[^"]+\.js)"', "text/javascript"),
                              (rb'href="\./(assets/[^"]+\.css)"', "text/css")):
            match = re.search(pattern, payload)
            self.assertIsNotNone(match, pattern)
            asset = match.group(1).decode("ascii")
            status, headers, body = self.call(path="/harness/" + asset, method="GET",
                                              origin=None, token=None)
            self.assertEqual(status, "200 OK", asset)
            self.assertTrue(headers["Content-Type"].startswith(mime), asset)
            self.assertNotIn(self.token.encode(), body)
        status, headers, _ = self.call(path="/harness", method="GET", origin=None, token=None)
        self.assertEqual(status, "301 Moved Permanently")
        self.assertEqual(headers["Location"], "/harness/")
        for bad in ("/harness/../server.py", "/harness/%2e%2e/server.py",
                    "/harness/assets/../index.html", "/harness/nope.js",
                    "/harness/README.md", "/harness/assets/"):
            status, _, _ = self.call(path=bad, method="GET", origin=None, token=None)
            self.assertEqual(status, "404 Not Found", bad)
        status, _, _ = self.call(path="/harness/", method="GET", origin=None, token=None,
                                 host="evil.example")
        self.assertEqual(status, "403 Forbidden")


if __name__ == "__main__":
    unittest.main()
