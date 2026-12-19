#!/usr/bin/env python3
"""Executable JavaScript and CSS contracts for the NX302J Aurora overlay."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
JS_CONTRACT = HERE / "contract_navigation.js"
PROBE_PATH = HERE / "probe_navigation.py"


def load_probe():
    spec = importlib.util.spec_from_file_location("nx302j_aurora_probe", PROBE_PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {PROBE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AuroraContractTest(unittest.TestCase):
    def test_menu_javascript_runs_and_toggles_navigation(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        completed = subprocess.run(
            [node, str(JS_CONTRACT)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(
            completed.returncode,
            0,
            completed.stderr or completed.stdout,
        )
        result = json.loads(completed.stdout.strip())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["listenerCount"], 1)
        self.assertTrue(result["bubblePhase"])
        self.assertTrue(result["buttonToggle"])
        self.assertTrue(result["overlayClose"])

    def test_real_css_cascade_and_js_binding_in_chromium(self) -> None:
        try:
            probe = load_probe()
        except ModuleNotFoundError as error:
            self.skipTest(f"Playwright unavailable: {error}")

        chrome_candidates = [
            probe.DEFAULT_CHROME,
            shutil.which("chrome"),
            shutil.which("google-chrome"),
            shutil.which("chromium"),
            shutil.which("chromium-browser"),
        ]
        chrome = next(
            (Path(candidate) for candidate in chrome_candidates if candidate and Path(candidate).is_file()),
            None,
        )
        if chrome is None:
            self.skipTest("Chromium executable is unavailable")

        failures: list[str] = []
        with probe.sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=str(chrome),
                headless=True,
            )
            try:
                cases = (
                    (360, "long_toast"),
                    (390, "sms_notify"),
                    (412, "long_error"),
                )
                for width, scenario in cases:
                    label = f"contract/{width}/{scenario}"
                    touch = probe.probe_touch(
                        browser,
                        width,
                        scenario,
                        theme="light",
                        motion="no-preference",
                        patched=True,
                    )
                    click = probe.probe_playwright_click(
                        browser,
                        width,
                        scenario,
                        theme="light",
                        motion="no-preference",
                        patched=True,
                    )
                    probe.verify_patched(
                        failures,
                        label,
                        width,
                        scenario,
                        touch,
                        click,
                    )
                    before = touch["before"]
                    header = before["headerBox"]
                    wrapper = before["wrapperBox"]
                    if header and wrapper:
                        self.assertAlmostEqual(
                            wrapper["top"],
                            header["bottom"] + 16,
                            delta=0.5,
                            msg=f"{label}: toast wrapper must sit 16px below header",
                        )
                    else:
                        failures.append(f"{label}: missing header or toast wrapper geometry")
            finally:
                browser.close()

        self.assertEqual(failures, [])

    def test_router_spa_patch_transition_keeps_button_reachable(self) -> None:
        try:
            probe = load_probe()
        except ModuleNotFoundError as error:
            self.skipTest(f"Playwright unavailable: {error}")

        chrome_candidates = [
            probe.DEFAULT_CHROME,
            shutil.which("chrome"),
            shutil.which("google-chrome"),
            shutil.which("chromium"),
            shutil.which("chromium-browser"),
        ]
        chrome = next(
            (
                Path(candidate)
                for candidate in chrome_candidates
                if candidate and Path(candidate).is_file()
            ),
            None,
        )
        if chrome is None:
            self.skipTest("Chromium executable is unavailable")

        failures: list[str] = []
        with probe.sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=str(chrome),
                headless=True,
            )
            try:
                result = probe.probe_spa_navigation(browser, width=390)
                probe.verify_spa_navigation(failures, result)
            finally:
                browser.close()

        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
