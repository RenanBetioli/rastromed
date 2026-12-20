"""Static UI checks: no external resources, no HTML injection sinks, no approval UI."""

import re
import unittest
from pathlib import Path

from rastromed import server

ROOT = Path(__file__).resolve().parent.parent


class UiStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (ROOT / "index.html").read_text(encoding="utf-8")
        cls.app = (ROOT / "app.js").read_text(encoding="utf-8")
        cls.css = (ROOT / "style.css").read_text(encoding="utf-8")

    def test_index_has_token_placeholder_and_local_assets_only(self):
        self.assertIn("__TOKEN__", self.index)
        self.assertIn('<meta name="rastromed-token"', self.index)
        self.assertIn('<script src="/app.js" defer></script>', self.index)
        self.assertIn('<link rel="stylesheet" href="/style.css">', self.index)
        self.assertNotIn("http://", self.index)
        self.assertNotIn("https://", self.index)
        self.assertNotIn("<style", self.index)
        self.assertNotIn("style=", self.index)
        self.assertNotIn("onclick", self.index)
        self.assertNotIn("onload", self.index)
        self.assertNotIn("<script>", self.index)
        self.assertNotRegex(self.index, r"<script(?![^>]*\bsrc=)[^>]*>")

    def test_app_js_avoids_html_sinks_and_approval_controls(self):
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write",
                          "eval(", "new Function", "javascript:", "localStorage",
                          "sessionStorage", "document.cookie"):
            self.assertNotIn(forbidden, self.app, forbidden)
        self.assertIn("textContent", self.app)
        self.assertIn("createElementNS", self.app)
        self.assertIn("'X-Rastromed-Token'", self.app)
        self.assertIn("/api/analyze", self.app)
        self.assertIn("SVG_NS", self.app)
        lowered = self.app.lower()
        for token in ("approve", "approval", "consent", "reviewer", "manual review"):
            self.assertNotIn(token, lowered, token)
        # The only absolute URL is the SVG namespace constant.
        urls = re.findall(r"https?://[^\s'\"]+", self.app)
        self.assertEqual(urls, ["http://www.w3.org/2000/svg"])

    def test_app_js_does_not_assign_inline_styles(self):
        self.assertNotIn(".style.", self.app)
        self.assertNotIn("setAttribute('style'", self.app)
        self.assertNotIn('setAttribute("style"', self.app)

    def test_css_has_no_external_resources(self):
        self.assertNotIn("@import", self.css)
        self.assertNotIn("url(", self.css)
        self.assertNotIn("http://", self.css)
        self.assertNotIn("https://", self.css)

    def test_csp_is_self_only(self):
        self.assertIn("default-src 'self'", server.CSP)
        self.assertIn("frame-ancestors 'none'", server.CSP)
        self.assertIn("base-uri 'none'", server.CSP)
        self.assertIn("form-action 'none'", server.CSP)
        self.assertNotIn("unsafe-inline", server.CSP)
        self.assertNotIn("unsafe-eval", server.CSP)
        self.assertNotIn("http", server.CSP)

    def test_static_assets_are_small(self):
        for name in ("index.html", "app.js", "style.css"):
            path = ROOT / name
            self.assertTrue(path.is_file(), name)
            self.assertLess(path.stat().st_size, 120_000, name)

    def test_ui_has_no_human_approval_step(self):
        lowered = self.index.lower()
        for token in ("approve", "approval", "consent", "sign-off", "awaiting review"):
            self.assertNotIn(token, lowered, token)
        self.assertIn("no human review", lowered)


if __name__ == "__main__":
    unittest.main()
