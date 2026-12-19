#!/usr/bin/env python3
"""Static and parser tests for the read-only Aurora HTTP contract probe."""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import unittest


HERE = Path(__file__).resolve().parent
PROBE_PATH = HERE / "probe_http_contract.py"
SPEC = importlib.util.spec_from_file_location("nx302j_aurora_http_probe", PROBE_PATH)
probe = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(probe)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class AuroraHttpContractTests(unittest.TestCase):
    def test_expected_resource_hashes_match_local_overlay_and_fixtures(self) -> None:
        local = {
            "/luci-static/resources/menu-aurora.js": (
                probe.FIXTURES / "menu-aurora.js"
            ),
            "/luci-static/resources/router-aurora.js": (
                probe.FIXTURES / "router-aurora.js"
            ),
            "/luci-static/aurora/main.css": probe.FIXTURES / "main.css",
            "/luci-static/aurora/patches/admin.css": probe.PATCH,
        }
        for expected in probe.EXPECTED_RESOURCES:
            with self.subTest(path=expected["path"]):
                path = local[expected["path"]]
                self.assertEqual(path.stat().st_size, expected["bytes"])
                self.assertEqual(sha256(path), expected["sha256"])

    def test_logged_in_resource_graph_matches_pinned_templates(self) -> None:
        header = (probe.FIXTURES / "header.ut").read_text(encoding="utf-8")
        footer = (probe.FIXTURES / "footer.ut").read_text(encoding="utf-8")
        menu = (probe.FIXTURES / "menu-aurora.js").read_text(encoding="utf-8")
        router = (probe.FIXTURES / "router-aurora.js").read_text(encoding="utf-8")
        self.assertIn('id="navigation-toggle"', header)
        self.assertIn('id="mobile-menu-overlay"', header)
        self.assertIn('id="cmdk-trigger"', header)
        self.assertIn('href="{{ media }}/main.css?v=1.4.0"', header)
        self.assertIn(
            'href="{{ media }}/patches/{{ patch }}.css?v=1.4.0"',
            header,
        )
        self.assertIn("L.require('menu-aurora')", footer)
        self.assertIn("if (window.navigation) L.require('router-aurora')", footer)
        self.assertIn("initNavigationControls(){", menu)
        self.assertIn('document.querySelector("#navigation-toggle")', menu)
        self.assertIn('document.querySelector("#mobile-menu-overlay")', menu)
        self.assertIn('t.addEventListener("click"', menu)
        self.assertIn('PATCH_ATTR="data-luci-patch"', router)
        self.assertIn("applyPatches", router)
        self.assertIn(
            "/luci-static/resources/menu-aurora.js",
            probe.LOGIN_STATE_CONTRACT["always_loaded"],
        )
        self.assertIn(
            "/luci-static/aurora/patches/admin.css",
            probe.LOGIN_STATE_CONTRACT["always_loaded"],
        )
        self.assertIn(
            "/luci-static/resources/router-aurora.js",
            probe.LOGIN_STATE_CONTRACT["conditional"][0]["path"],
        )

    def test_classify_response_requires_status_mime_size_and_hash(self) -> None:
        expected = probe.EXPECTED_RESOURCES[0]
        data = (probe.FIXTURES / "menu-aurora.js").read_bytes()
        good = probe.classify_response(
            expected, 200, "text/javascript; charset=utf-8", data
        )
        self.assertTrue(good["ok"])
        self.assertFalse(
            probe.classify_response(expected, 404, "text/html", b"not found")[
                "ok"
            ]
        )
        self.assertFalse(
            probe.classify_response(expected, 200, "text/plain", data)["ok"]
        )
        self.assertFalse(
            probe.classify_response(expected, 200, "text/javascript", data + b"\n")[
                "ok"
            ]
        )


if __name__ == "__main__":
    unittest.main()
