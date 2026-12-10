"""Every HTML route renders the shared shell."""

import re
import unittest
from pathlib import Path

import app as app_module

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"

ROUTES = [
    ("/", "runs", b"new-run-btn"),
    ("/traces", "traces", b"Which Workload Should You Replay?"),
    ("/traces/conversation", "traces", b"trace_page.js"),
    ("/traces/not-a-trace", "traces", b"trace_page.js"),
    ("/workflows", "workflows", b"start-run"),
    ("/compare", "compare", b"manifest-files"),
    ("/study", "study", b"study-tablist"),
    ("/run/demo", "runs", b"step-generate"),
    ("/runs/demo/view", "runs", b"delete-run"),
]

CURRENT_HREF = {
    "runs": "/",
    "traces": "/traces",
    "workflows": "/workflows",
    "compare": "/compare",
    "study": "/study",
}

MENU_HREFS = ("/traces", "/workflows", "/", "/compare", "/study")


class AppShellTests(unittest.TestCase):
    def test_every_route_renders_the_same_header(self):
        client = app_module.app.test_client()
        for path, active, marker in ROUTES:
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            html = response.get_data(as_text=True)
            self.assertIn(marker.decode(), html, path)
            self.assertIn('class="cds--header', html, path)
            self.assertIn('href="/css/tokens.css"', html, path)
            self.assertIn('href="/css/shell.css"', html, path)
            self.assertIn('src="/js/shell.js"', html, path)
            self.assertIn('id="main"', html, path)
            for href in MENU_HREFS:
                self.assertIn(f'href="{href}"', html, path)
            self.assertEqual(html.count('aria-current="page"'), 1, path)
            match = re.search(
                r'class="cds--header__menu-item cds--header__menu-item--current"[^>]*href="([^"]+)"',
                html,
            )
            self.assertIsNotNone(match, path)
            self.assertEqual(match.group(1), CURRENT_HREF[active], path)
            self.assertNotIn("workspace-nav", html, path)

    def test_header_markup_lives_only_in_the_base_template(self):
        templates = list((SITE / "templates").glob("*.html"))
        self.assertGreaterEqual(len(templates), 7)
        owners = [
            path.name
            for path in templates
            if 'class="cds--header' in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(owners, ["base.html"])
        for path in templates:
            if path.name == "base.html":
                continue
            text = path.read_text(encoding="utf-8")
            self.assertIn('{% extends "base.html" %}', text, path.name)
            self.assertNotIn("workspace-nav", text, path.name)

    def test_tokens_are_the_only_accent_source(self):
        tokens = (SITE / "css" / "tokens.css").read_text(encoding="utf-8")
        self.assertIn("--accent: #1f6fd1;", tokens)
        self.assertIn('--font-sans: "IBM Plex Sans"', tokens)
        banned = ("#ff832b", "#e06a3a", "#f1c21b", "#24a148", "#8a3ffc", "#0f62fe")
        for path in SITE.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {".css", ".html", ".js"}:
                continue
            text = path.read_text(encoding="utf-8").lower()
            for color in banned:
                self.assertNotIn(color, text, f"{color} in {path.relative_to(ROOT)}")


if __name__ == "__main__":
    unittest.main()
