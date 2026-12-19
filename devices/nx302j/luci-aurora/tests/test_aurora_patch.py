#!/usr/bin/env python3
"""Offline contract tests for the NX302J Aurora 1.4.0 compatibility patch."""
from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import stat
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
PATCH_DIR = HERE.parent
STAGE_PATH = PATCH_DIR / "stage.py"
FIXTURES = HERE / "fixtures/aurora-v1.4.0"

spec = importlib.util.spec_from_file_location("nx302j_aurora_stage", STAGE_PATH)
stage = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(stage)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class AuroraPatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        copies = {
            "main.css": "www/luci-static/aurora/main.css",
            "menu-aurora.js": "www/luci-static/resources/menu-aurora.js",
            "router-aurora.js": "www/luci-static/resources/router-aurora.js",
            "header.ut": "usr/share/ucode/luci/template/themes/aurora/header.ut",
            "footer.ut": "usr/share/ucode/luci/template/themes/aurora/footer.ut",
        }
        for fixture, relative in copies.items():
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(FIXTURES / fixture, target)

    def test_fixture_hashes_match_pinned_aurora_1_4_0(self) -> None:
        expected = {
            "main.css": "e05e9834fd1c61e4760b02340c14555cb111a08b577722ffb3a6034cdeca6850",
            "menu-aurora.js": "dfaea56baf3161a801d640c44e38e3f250ab5c6b3f37c2f077cbb6249f54b1f4",
            "router-aurora.js": "d4500d31a150ea5a7eff9dd9e5a62262942a5debf4b82fbf62ff83ce4d0dd964",
            "header.ut": "05546e10118b6a0d99c2ee0fe307dc4df19b98b00a005644f98772c9ff98e863",
            "footer.ut": "05f4a1be8f5ac7ff6bfb63c353116c6296228bfc4bcfc47895c88e154250e6a4",
        }
        actual = {name: sha256(FIXTURES / name) for name in expected}
        self.assertEqual(actual, expected)
        self.assertEqual(set(stage.UPSTREAM_FILES.values()), set(expected.values()))
        self.assertEqual(
            stage.AURORA_RELEASE["apk_sha256"],
            "05f9015e0a4e2859f6a153f69e472f2984481490d4ce6db19b8a41bba7264f1e",
        )

    def test_overlay_owns_patch_and_runtime_modules(self) -> None:
        items = stage.files()
        self.assertEqual(
            set(items),
            {
                "www/luci-static/aurora/patches/admin.css",
                "www/luci-static/resources/menu-aurora.js",
                "www/luci-static/resources/router-aurora.js",
            },
        )
        data, mode = items["www/luci-static/aurora/patches/admin.css"]
        self.assertEqual(mode, 0o644)
        self.assertNotIn(b"\r", data)
        self.assertEqual(
            hashlib.sha256(data).hexdigest(),
            sha256(PATCH_DIR / "root/www/luci-static/aurora/patches/admin.css"),
        )
        for name in ("menu-aurora.js", "router-aurora.js"):
            data, mode = items[f"www/luci-static/resources/{name}"]
            self.assertEqual(mode, 0o644)
            self.assertEqual(data, (FIXTURES / name).read_bytes())

    def test_patch_is_narrow_and_beats_late_e5_rule(self) -> None:
        css = (
            PATCH_DIR
            / "root/www/luci-static/aurora/patches/admin.css"
        ).read_text(encoding="utf-8")
        without_comments = re.sub(r"/\*.*?\*/", "", css, flags=re.S).strip()
        self.assertEqual(
            without_comments,
            "body .mud-toasts {\n  top: calc(3.5rem + 1rem);\n}",
        )
        self.assertNotIn("!important", without_comments)
        self.assertNotIn("pointer-events", without_comments)
        self.assertNotIn("z-index", without_comments)
        self.assertNotIn("display", without_comments)
        self.assertNotIn("#navigation-toggle", without_comments)

    def test_upstream_loader_discovers_admin_prefix_patch(self) -> None:
        router = (FIXTURES / "router-aurora.js").read_text(encoding="utf-8")
        header = (FIXTURES / "header.ut").read_text(encoding="utf-8")
        self.assertIn("PATCH_ATTR", router)
        self.assertIn("data-luci-patch", router)
        self.assertIn("installedPatches", router)
        self.assertIn("applyPatches", router)
        self.assertIn("data-patches", header)
        self.assertIn("seg_prefixes", header)
        self.assertIn("lsdir(`/www${media}/patches`)", header)
        self.assertIn("substr(f, 0, -4)", header)
        self.assertIn("/patches/{{ patch }}.css", header)
        request_segments = ["admin", "home"]
        prefixes = []
        current = None
        for segment in request_segments:
            current = segment if current is None else f"{current}-{segment}"
            prefixes.append(current)
        self.assertIn("admin", prefixes)
        self.assertEqual(PATCH_DIR.name, "luci-aurora")
        self.assertEqual(
            Path("www/luci-static/aurora/patches/admin.css").stem,
            "admin",
        )

    def test_stage_check_then_copy_is_idempotent(self) -> None:
        target = (
            self.root
            / "www/luci-static/aurora/patches/admin.css"
        )
        modules = {
            relative for relative in stage.OVERLAY_FILES
            if relative != stage.PATCH_TARGET.as_posix()
        }
        checked = stage.stage_root(self.root, check=True)
        self.assertTrue(checked["check"])
        self.assertTrue(checked["changed"])
        self.assertFalse(target.exists())
        self.assertTrue(checked["targets"][stage.PATCH_TARGET.as_posix()]["changed"])
        for relative in modules:
            self.assertFalse(checked["targets"][relative]["changed"])
        self.assertEqual(
            set(checked["validated"]),
            set(stage.UPSTREAM_FILES),
        )

        first = stage.stage_root(self.root)
        self.assertFalse(first["check"])
        self.assertTrue(first["changed"])
        self.assertEqual(
            first["targets"][stage.PATCH_TARGET.as_posix()]["sha256"],
            sha256(stage.PATCH_SOURCE),
        )
        self.assertEqual(target.read_bytes(), stage.PATCH_SOURCE.read_bytes())
        for relative in modules:
            self.assertEqual(
                (self.root / relative).read_bytes(),
                (FIXTURES / Path(relative).name).read_bytes(),
            )
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

        second = stage.stage_root(self.root)
        self.assertFalse(second["changed"])
        for relative, result in second["targets"].items():
            self.assertFalse(result["changed"], relative)
            self.assertEqual(
                result["sha256"],
                first["targets"][relative]["sha256"],
            )
        leftovers = list(target.parent.glob("*.nx302j.tmp"))
        self.assertEqual(leftovers, [])

    def test_wrong_or_missing_baseline_is_rejected_without_writing(self) -> None:
        header = (
            self.root
            / "usr/share/ucode/luci/template/themes/aurora/header.ut"
        )
        header.write_bytes(header.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "Aurora baseline mismatch"):
            stage.stage_root(self.root)
        self.assertFalse(
            (
                self.root
                / "www/luci-static/aurora/patches/admin.css"
            ).exists()
        )

        header.unlink()
        with self.assertRaisesRegex(ValueError, "Missing Aurora input"):
            stage.stage_root(self.root)

    def test_stage_rejects_symlink_target(self) -> None:
        link = self.root / "www/luci-static/aurora/patches/admin.css"
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            link.symlink_to("outside.css")
        except OSError as error:
            self.skipTest(f"symlink creation unavailable: {error}")
        with self.assertRaisesRegex(ValueError, "Refusing symlink"):
            stage.stage_root(self.root)
        self.assertFalse((self.root / "outside.css").exists())

    def test_stage_has_no_process_or_reload_path(self) -> None:
        source = STAGE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("subprocess", source)
        self.assertNotIn("os.system", source)
        self.assertNotIn("/etc/init.d/", source)
        self.assertNotIn("os.popen", source)
        self.assertNotIn("pty.", source)


if __name__ == "__main__":
    unittest.main()
