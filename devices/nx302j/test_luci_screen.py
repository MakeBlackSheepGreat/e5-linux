#!/usr/bin/env python3
"""Offline tests for the NX302J LuCI screen-management extractor."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / "luci-screen.py"
CANONICAL_CONFIG = (
    b"config infoscreen 'main'\n"
    b"\toption ui_theme 'light'\n"
    b"\toption nav_slot1 '8'\n"
)
LEGACY_CONFIG = (
    b"config main 'main'\n"
    b"\toption touch '0'\n"
    b"\toption custom_keep '1'\n"
)
C13_HASHES = {
    "lib/upgrade/keep.d/t551m-screen":
        "e077961d5db30d57ebcafe62892a9de23228f1eeba2933641ec0d0de287c2fbb",
    "usr/libexec/rpcd/t551m-screen":
        "3b4bb2bbe8cb7d942e901588cf2e4985fca1863bdc228712d33883938620438a",
    "usr/share/luci/menu.d/luci-app-e5-infoscreen.json":
        "54d09f764907e0abcf52d5fbc99a5b7a11b69dc567b0c834113c2d9e697c99ad",
    "usr/share/luci/menu.d/luci-app-t551m-screen.json":
        "381d73a1e1ecd760e1fd71e163600ec7e12263ae758eaaf6233b7f12f38b7ff3",
    "usr/share/rpcd/acl.d/luci-app-e5-infoscreen.json":
        "7849fe129cfe799fd2b981178acb9efeff74fb958a19874586374b8924584423",
    "usr/share/rpcd/acl.d/luci-app-t551m-screen.json":
        "7c23cbe02ffb10314793b8ee5a56da7b56b6a94e27eb172397411ce355b11561",
    "www/luci-static/resources/view/e5-infoscreen/navigation.js":
        "a061eee236526b8fbce7963508ea097f17781fa8b0b9207baed6e3d37a19492d",
    "www/luci-static/resources/view/e5-infoscreen/settings.js":
        "fafa059cce423d654aeeacf1d8e373c0ad4728eab271ce983884432032ed98f0",
    "www/luci-static/resources/view/e5-infoscreen/wallpapers.js":
        "6a99c5fa9d98eff8570b9d6505137926c3247b412de1153ba05cadfb2eb65363",
}


def load_module():
    return runpy.run_path(str(MODULE_PATH))


def put(root: Path, name: str, data: bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def snapshot(root: Path):
    result = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", os.readlink(path))
        elif path.is_file():
            result[relative] = ("file", path.read_bytes())
    return result


class StageEmpty(unittest.TestCase):
    def test_stage_empty_reuses_the_shared_infoscreen_generator(self):
        module = load_module()
        real_run_path = runpy.run_path
        loaded = []

        def recording_run_path(path, *args, **kwargs):
            loaded.append(Path(path).resolve())
            return real_run_path(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary:
            with patch("runpy.run_path", side_effect=recording_run_path):
                module["stage_empty"](Path(temporary) / "stage")

        self.assertIn(module["COMMON_STAGE"].resolve(), loaded)

    def test_generates_exact_managed_tree_into_empty_directory(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "stage"
            outputs = module["stage_empty"](root)

            self.assertEqual(tuple(outputs), module["MANAGED_FILES"])
            self.assertEqual(set(outputs), set(C13_HASHES))
            self.assertFalse((root / module["CONFIG_PATH"]).exists())
            for name, data in outputs.items():
                self.assertEqual((root / name).read_bytes(), data, name)
                self.assertEqual(
                    hashlib.sha256(data).hexdigest(), C13_HASHES[name], name)
                self.assertNotIn(b"\r\n", data, name)

            settings = outputs[
                "www/luci-static/resources/view/e5-infoscreen/settings.js"
            ].decode()
            navigation = outputs[
                "www/luci-static/resources/view/e5-infoscreen/navigation.js"
            ].decode()
            wallpapers = outputs[
                "www/luci-static/resources/view/e5-infoscreen/wallpapers.js"
            ].decode()
            self.assertIn("var m = new form.Map('e5-infoscreen'", settings)
            self.assertIn("'ui_theme'", settings)
            self.assertIn("'navigation'", settings)
            self.assertIn("'wallpapers'", settings)
            self.assertIn("'nav_slot' + i", navigation)
            for method in (
                "wallpaper_get",
                "wallpaper_read",
                "wallpaper_upload",
                "wallpaper_finish",
                "wallpaper_reset",
            ):
                self.assertIn(method, wallpapers)

    def test_rejects_nonempty_destination_before_writing(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            put(root, "user.txt", b"keep\n")
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, "empty"):
                module["stage_empty"](root)
            self.assertEqual(snapshot(root), before)


class GeneratedArtifacts(unittest.TestCase):
    def test_e5_screen_menu_and_acl_match_c13(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            outputs = module["stage_empty"](Path(temporary) / "stage")

        menu = json.loads(outputs[
            "usr/share/luci/menu.d/luci-app-e5-infoscreen.json"
        ])
        self.assertEqual(menu, {
            "admin/services/e5-infoscreen": {
                "title": "信息屏",
                "order": 64,
                "action": {"type": "firstchild"},
                "depends": {"acl": ["luci-app-e5-infoscreen"]},
            },
            "admin/services/e5-infoscreen/settings": {
                "title": "信息屏设置",
                "order": 10,
                "action": {
                    "type": "view",
                    "path": "e5-infoscreen/settings",
                },
                "depends": {"acl": ["luci-app-e5-infoscreen"]},
            },
        })
        acl = json.loads(outputs[
            "usr/share/rpcd/acl.d/luci-app-e5-infoscreen.json"
        ])
        self.assertEqual(acl, {
            "luci-app-e5-infoscreen": {
                "description": "Information screen preferences",
                "read": {"uci": ["e5-infoscreen"]},
                "write": {"uci": ["e5-infoscreen"]},
            },
        })

    def test_menu_acl_and_keep_list_are_the_shared_minimum(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            outputs = module["stage_empty"](Path(temporary) / "stage")

        menu = json.loads(outputs[
            "usr/share/luci/menu.d/luci-app-t551m-screen.json"
        ])
        self.assertEqual(
            {entry["action"]["path"] for entry in menu.values()},
            {"e5-infoscreen/navigation", "e5-infoscreen/wallpapers"})

        acl = json.loads(outputs[
            "usr/share/rpcd/acl.d/luci-app-t551m-screen.json"
        ])
        self.assertEqual(
            acl,
            {
                "luci-app-t551m-screen": {
                    "description": "Screen wallpapers",
                    "read": {
                        "ubus": {
                            "t551m-screen": [
                                "wallpaper_get",
                                "wallpaper_read",
                            ]
                        }
                    },
                    "write": {
                        "ubus": {
                            "t551m-screen": [
                                "wallpaper_set",
                                "wallpaper_upload",
                                "wallpaper_finish",
                                "wallpaper_reset",
                            ]
                        }
                    },
                }
            },
        )
        self.assertEqual(
            outputs["lib/upgrade/keep.d/t551m-screen"],
            b"/etc/e5-infoscreen/wallpapers/\n/etc/config/e5-infoscreen\n",
        )

    def test_rpc_is_the_shared_executable(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "stage"
            outputs = module["stage_empty"](root)
            rpc = outputs["usr/libexec/rpcd/t551m-screen"].decode()
            self.assertIn("METHODS = {", rpc)
            for method in (
                "wallpaper_get",
                "wallpaper_read",
                "wallpaper_set",
                "wallpaper_upload",
                "wallpaper_finish",
                "wallpaper_reset",
            ):
                self.assertIn("'" + method + "'", rpc)
            if os.name != "nt":
                mode = stat.S_IMODE(
                    (root / "usr/libexec/rpcd/t551m-screen").stat().st_mode)
                self.assertEqual(mode, 0o755)


class Install(unittest.TestCase):
    def make_root(self, config: bytes = CANONICAL_CONFIG) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        put(root, "etc/e5/device-profile", b"nx302j\n")
        put(root, "usr/share/e5-infoscreen/www/index.html", b"existing ui\n")
        put(root, "etc/config/e5-infoscreen", config)
        return root

    def test_install_preserves_user_config_wallpapers_plugins_and_other_files(self):
        module = load_module()
        root = self.make_root()
        protected = {
            "etc/config/e5-infoscreen": CANONICAL_CONFIG,
            "etc/e5-infoscreen/wallpapers/desktop.png": b"user wallpaper\n",
            "etc/e5-infoscreen/plugins/own/main.js": b"user plugin\n",
            "usr/share/e5-infoscreen/www/index.html": b"existing ui\n",
            "etc/board.json": b'{"model":{"name":"NX302J"}}\n',
        }
        for name, data in protected.items():
            put(root, name, data)

        changed = module["install"](root)
        self.assertEqual(set(changed), set(module["MANAGED_FILES"]))
        for name, data in protected.items():
            self.assertEqual((root / name).read_bytes(), data, name)
        self.assertFalse((root / module["CONFIG_PATH"]).is_symlink())
        self.assertFalse(
            (root / "usr/share/e5-infoscreen/www/index.html").is_symlink())

    def test_install_is_idempotent(self):
        module = load_module()
        root = self.make_root()
        module["install"](root)
        first = snapshot(root)
        changed = module["install"](root)
        self.assertEqual(changed, ())
        self.assertEqual(snapshot(root), first)

    def test_install_writes_linux_line_endings(self):
        module = load_module()
        root = self.make_root()
        module["install"](root)
        for name, digest in C13_HASHES.items():
            data = (root / name).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest, name)
            self.assertNotIn(b"\r\n", data, name)

    def test_canonical_section_type_uses_canonical_forms(self):
        module = load_module()
        root = self.make_root()
        self.assertEqual(module["_section_type"](root / module["CONFIG_PATH"]),
                         "infoscreen")
        module["install"](root)
        for name in module["FORM_FILES"]:
            text = (root / name).read_text(encoding="utf-8")
            self.assertEqual(
                text.count(module["NAMED_SECTION_ANCHOR"]), 1, name)

    def test_crlf_user_config_is_preserved_byte_for_byte(self):
        module = load_module()
        config = CANONICAL_CONFIG.replace(b"\n", b"\r\n")
        root = self.make_root(config)
        module["install"](root)
        self.assertEqual((root / module["CONFIG_PATH"]).read_bytes(), config)

    def test_legacy_main_type_is_preserved_and_forms_follow_existing_type(self):
        module = load_module()
        root = self.make_root(LEGACY_CONFIG)
        self.assertEqual(module["_section_type"](root / module["CONFIG_PATH"]),
                         "main")
        module["install"](root)
        self.assertEqual(
            (root / module["CONFIG_PATH"]).read_bytes(), LEGACY_CONFIG)
        replacement = "m.section(form.NamedSection, 'main', 'main')"
        for name in module["FORM_FILES"]:
            text = (root / name).read_text(encoding="utf-8")
            self.assertEqual(text.count(replacement), 1, name)
            self.assertNotIn(module["NAMED_SECTION_ANCHOR"], text)

    def test_wrong_profile_is_rejected_before_any_write(self):
        module = load_module()
        root = self.make_root()
        put(root, "etc/e5/device-profile", b"changxing60\n")
        before = snapshot(root)
        with self.assertRaisesRegex(ValueError, "profile"):
            module["install"](root)
        self.assertEqual(snapshot(root), before)

    def test_unrelated_section_type_is_rejected_before_any_write(self):
        module = load_module()
        root = self.make_root(b"config other 'main'\n")
        before = snapshot(root)
        with self.assertRaisesRegex(ValueError, "section type"):
            module["install"](root)
        self.assertEqual(snapshot(root), before)

    def test_existing_infoscreen_and_config_are_required(self):
        module = load_module()
        for missing in (
            "usr/share/e5-infoscreen",
            "etc/config/e5-infoscreen",
        ):
            with self.subTest(missing=missing):
                root = self.make_root()
                path = root / missing
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                before = snapshot(root)
                with self.assertRaises(ValueError):
                    module["install"](root)
                self.assertEqual(snapshot(root), before)


if __name__ == "__main__":
    unittest.main()
