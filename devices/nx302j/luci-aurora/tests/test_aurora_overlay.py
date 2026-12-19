#!/usr/bin/env python3
"""Offline provenance and footer dependency tests for the NX302J Aurora overlay."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
OVERLAY_ROOT = HERE.parent / "root"
FIXTURES = HERE / "fixtures/aurora-v1.4.0"
PROVENANCE = json.loads((FIXTURES / "PROVENANCE.json").read_text(encoding="utf-8"))
RESOURCE_BASE = "/luci-static/resources"
RUNTIME_MODULES = ("menu-aurora.js", "router-aurora.js")
PAYLOAD2 = HERE.parents[4] / "backup/aurora-payload2.tar.gz"

spec = importlib.util.spec_from_file_location(
    "nx302j_aurora_overlay_stage", HERE.parent / "stage.py"
)
stage = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(stage)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def put(root: Path, relative: str, fixture: str) -> Path:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((FIXTURES / fixture).read_bytes())
    return target


class AuroraOverlayProvenance(unittest.TestCase):
    def test_fixtures_match_pinned_release_package(self) -> None:
        self.assertEqual(PROVENANCE["release_tag"], "v1.4.0")
        self.assertEqual(PROVENANCE["luci_resource_base"], RESOURCE_BASE)
        self.assertEqual(
            PROVENANCE["matching_release_apk"]["sha256"],
            stage.AURORA_RELEASE["apk_sha256"],
        )
        self.assertEqual(
            PROVENANCE["matching_release_apk"]["name"],
            stage.AURORA_RELEASE["apk"],
        )
        for fixture_name, metadata in PROVENANCE["files"].items():
            with self.subTest(fixture=fixture_name):
                path = FIXTURES / fixture_name
                self.assertEqual(path.stat().st_size, metadata["bytes"])
                self.assertEqual(sha256(path), metadata["sha256"])
                self.assertEqual(
                    stage.UPSTREAM_FILES[metadata["package_path"]],
                    metadata["sha256"],
                )

    def test_runtime_module_targets_match_official_package_paths(self) -> None:
        self.assertEqual(
            set(PROVENANCE["files"]),
            {
                "header.ut",
                "footer.ut",
                "main.css",
                "menu-aurora.js",
                "router-aurora.js",
            },
        )
        for name in RUNTIME_MODULES:
            with self.subTest(module=name):
                metadata = PROVENANCE["files"][name]
                self.assertEqual(
                    metadata["package_path"],
                    f"www{RESOURCE_BASE}/{name}",
                )
                target = OVERLAY_ROOT / metadata["package_path"]
                self.assertTrue(target.is_file())
                self.assertEqual(target.read_bytes(), (FIXTURES / name).read_bytes())
                self.assertEqual(sha256(target), metadata["sha256"])
                data, mode = stage.files()[metadata["package_path"]]
                self.assertEqual(mode, 0o644)
                self.assertEqual(data, (FIXTURES / name).read_bytes())

    def test_footer_requirements_resolve_to_overlay_modules(self) -> None:
        footer = (FIXTURES / "footer.ut").read_text(encoding="utf-8")
        expected_script = (
            "<script>L.require('menu-aurora').then(() => { "
            "if (window.navigation) L.require('router-aurora'); })</script>"
        )
        self.assertIn(expected_script, footer)
        modules = re.findall(r"L\.require\('([^']+)'\)", footer)
        self.assertEqual(modules, ["menu-aurora", "router-aurora"])
        for module in modules:
            url = f"{RESOURCE_BASE}/{module.replace('.', '/')}.js"
            target = OVERLAY_ROOT / "www" / url.lstrip("/")
            with self.subTest(module=module, url=url):
                self.assertTrue(target.is_file(), target)
                self.assertEqual(
                    target.read_bytes(),
                    (FIXTURES / f"{module}.js").read_bytes(),
                )
                self.assertEqual(
                    stage.UPSTREAM_FILES[f"www{url}"],
                    PROVENANCE["files"][f"{module}.js"]["sha256"],
                )

    def test_header_controls_and_runtime_module_contracts(self) -> None:
        header = (FIXTURES / "header.ut").read_text(encoding="utf-8")
        for marker in (
            'id="navigation-toggle"',
            'id="cmdk-trigger"',
            'id="mobile-menu-overlay"',
            "menu-aurora.js",
        ):
            self.assertIn(marker, header)

        menu = (OVERLAY_ROOT / "www/luci-static/resources/menu-aurora.js").read_text(
            encoding="utf-8"
        )
        for marker in (
            "initNavigationControls(){",
            'document.querySelector("#navigation-toggle")',
            'document.querySelector("#mobile-menu-overlay")',
            't.addEventListener("click"',
            "mobile-menu-open",
            "initPalette(e,t){",
            'document.querySelector("#cmdk-trigger")',
            'a.addEventListener("click"',
        ):
            self.assertIn(marker, menu)

        router = (
            OVERLAY_ROOT / "www/luci-static/resources/router-aurora.js"
        ).read_text(encoding="utf-8")
        for marker in (
            'PATCH_ATTR="data-luci-patch"',
            "RT.require(`menu-${t}`)",
            "function applyPatches",
            "supported=()=>",
            "NavigateEvent",
            "baseclass.extend",
        ):
            self.assertIn(marker, router)

    def test_historical_payload2_omitted_runtime_modules(self) -> None:
        if not PAYLOAD2.is_file():
            self.skipTest(f"historical NX302J payload2 is not present: {PAYLOAD2}")
        self.assertEqual(
            sha256(PAYLOAD2),
            "1a0363224f31966bd46f3121e913abe665a35955a31170db5b79806bde7a1bb0",
        )
        with tarfile.open(PAYLOAD2, "r:gz") as archive:
            names = set(archive.getnames())
            self.assertEqual(len(names), 53)
            for module in RUNTIME_MODULES:
                relative = f"www/luci-static/resources/{module}"
                self.assertNotIn(relative, names)
                self.assertFalse(
                    any(name.endswith(f"/{module}") for name in names),
                    module,
                )

            package_list = archive.extractfile(
                "lib/apk/packages/luci-theme-aurora.list"
            ).read().decode("utf-8")
            for module in RUNTIME_MODULES:
                self.assertIn(f"/www/luci-static/resources/{module}", package_list)

            footer = archive.extractfile(
                "usr/share/ucode/luci/template/themes/aurora/footer.ut"
            ).read().decode("utf-8")
            self.assertIn("L.require('menu-aurora')", footer)
            self.assertIn("L.require('router-aurora')", footer)

            header = archive.extractfile(
                "usr/share/ucode/luci/template/themes/aurora/header.ut"
            ).read().decode("utf-8")
            self.assertIn('id="navigation-toggle"', header)

    def test_stage_supplies_missing_modules_to_deployed_like_root(self) -> None:
        with tempfile.TemporaryDirectory(dir=HERE) as temporary:
            root = Path(temporary) / "root"
            root.mkdir()
            put(root, "www/luci-static/aurora/main.css", "main.css")
            put(
                root,
                "usr/share/ucode/luci/template/themes/aurora/header.ut",
                "header.ut",
            )
            put(
                root,
                "usr/share/ucode/luci/template/themes/aurora/footer.ut",
                "footer.ut",
            )

            checked = stage.stage_root(root, check=True)
            self.assertTrue(checked["changed"])
            self.assertEqual(
                checked["missing_overlay_supplied"],
                [
                    "www/luci-static/resources/menu-aurora.js",
                    "www/luci-static/resources/router-aurora.js",
                ],
            )
            for relative in stage.OVERLAY_FILES:
                self.assertFalse((root / relative).exists(), relative)

            first = stage.stage_root(root)
            self.assertTrue(first["changed"])
            for relative, result in first["targets"].items():
                self.assertTrue(result["changed"], relative)
                target = root / relative
                self.assertEqual(
                    target.read_bytes(),
                    stage.files()[relative][0],
                    relative,
                )
                if os.name != "nt":
                    self.assertEqual(
                        stat.S_IMODE(target.stat().st_mode),
                        0o644,
                        relative,
                    )

            second = stage.stage_root(root)
            self.assertFalse(second["changed"])
            self.assertEqual(second["missing_overlay_supplied"], [])
            for relative, result in second["targets"].items():
                self.assertFalse(result["changed"], relative)

            router = root / "www/luci-static/resources/router-aurora.js"
            router.write_bytes(router.read_bytes() + b"\n")
            snapshot = router.read_bytes()
            with self.assertRaisesRegex(ValueError, "Aurora baseline mismatch"):
                stage.stage_root(root)
            self.assertEqual(router.read_bytes(), snapshot)

    def test_overlay_javascript_passes_node_syntax_check(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        for name in RUNTIME_MODULES:
            path = OVERLAY_ROOT / "www/luci-static/resources" / name
            with self.subTest(module=name):
                result = subprocess.run(
                    [node, "--check", str(path)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    result.stderr or result.stdout,
                )


if __name__ == "__main__":
    unittest.main()
