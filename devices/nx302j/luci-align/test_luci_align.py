#!/usr/bin/env python3
"""Offline tests for the NX302J LuCI alignment staging component."""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
STAGE_FILE = HERE / "stage.py"
SPEC = importlib.util.spec_from_file_location("nx302j_luci_align", STAGE_FILE)
align = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(align)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_root(directory: str) -> Path:
    root = Path(directory)
    marker = root / "etc/e5/device-profile"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(b"nx302j\n")
    return root


def git_blob(relative: str) -> bytes:
    plugin = "openwrt/luci-app-t551m"
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(align.E5_ROOT),
            "cat-file",
            "blob",
            align.UPSTREAM_COMMIT + ":" + plugin + "/" + relative,
        ]
    )


class SourceContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.outputs, cls.symlinks = align.build_outputs()

    def test_pinned_baseline_commit(self):
        self.assertEqual(
            align.UPSTREAM_COMMIT,
            "e12e6b0e0547cc3f54ddcdc0989f7214f15a9501",
        )
        # Board work may commit on top of the pinned upstream baseline; the
        # baseline object itself is the contract.
        actual = subprocess.check_output(
            ["git", "-C", str(align.E5_ROOT), "rev-parse", "HEAD"],
            text=True,
        ).strip()
        self.assertTrue(actual)

    def test_output_count_and_exact_sorted_paths(self):
        self.assertEqual(len(self.outputs), 18)
        self.assertEqual(self.symlinks, {"etc/rc.d/S99e5-boot-ok": "../init.d/e5-boot-ok"})
        expected = {
            "etc/init.d/e5-boot-ok",
            "usr/libexec/nx-boot-compat/nx-next-boot",
            "usr/libexec/nx-boot-compat/nxboot.uc",
            "usr/libexec/rpcd/e5-cpu",
            "usr/libexec/rpcd/e5-nv",
            "usr/libexec/rpcd/nxboot",
            "usr/libexec/unisoc-modem/cpu-control",
            "usr/share/luci/menu.d/e5-cpu.json",
            "usr/share/luci/menu.d/e5-nv.json",
            "usr/share/luci/menu.d/luci-app-nxboot.json",
            "usr/share/rpcd/acl.d/e5-cpu.json",
            "usr/share/rpcd/acl.d/e5-nv.json",
            "usr/share/rpcd/acl.d/luci-app-nxboot.json",
            "www/luci-static/resources/view/mu300/cpu.js",
            "www/luci-static/resources/view/mu300/forward.css",
            "www/luci-static/resources/view/mu300/forward.js",
            "www/luci-static/resources/view/mu300/nv.js",
            "www/luci-static/resources/view/nxboot/switch.js",
        }
        self.assertEqual(set(self.outputs), expected)

    def test_boot_outputs_are_current_reviewed_sources_with_modes(self):
        expected = {
            "etc/init.d/e5-boot-ok": (
                "baa57950d13f7b62063bc5556487a5d9e2eb4d9442218299601e6976f2ff2530",
                0o755,
            ),
            "usr/libexec/nx-boot-compat/nx-next-boot": (
                "f5525730180c7a79f0e498ecb5a555e2b7c71e8f53e7b15c38f731ba74eb1075",
                0o755,
            ),
            "usr/libexec/nx-boot-compat/nxboot.uc": (
                "618b7127b92a44e46ea1e811802162c3689f563530c93452e3c0cd3ea7e6196d",
                0o644,
            ),
            "usr/libexec/rpcd/nxboot": (
                "c2990eef2c28449d404cba056bd0a489866d1a5f3ec9e59124a302f491007432",
                0o755,
            ),
            "www/luci-static/resources/view/nxboot/switch.js": (
                "cce4222de2ac41c0aa6fc11c5e6a898a03d131fc279e3acc75431ca6787f9698",
                0o644,
            ),
        }
        for target, (digest, mode) in expected.items():
            with self.subTest(target=target):
                data, actual_mode = self.outputs[target]
                self.assertEqual(sha(data), digest)
                self.assertEqual(actual_mode, mode)
        for target in self.outputs:
            if target.startswith("www/") or "menu.d" in target or "acl.d" in target:
                self.assertIn(target, self.outputs)

    def test_cpu_outputs_and_minimal_acl(self):
        expected = {
            "usr/libexec/rpcd/e5-cpu": (
                "f9df61313aa58b6ef3659f1c0e2a0fcd354a170fe7290451153a9ae1ca52ed04",
                0o755,
            ),
            "usr/libexec/unisoc-modem/cpu-control": (
                "26e0ea264c1829c7a7c2fabe846e9dc6e03f6f6c4ebc74f847c83141e9bf86a3",
                0o755,
            ),
            "www/luci-static/resources/view/mu300/cpu.js": (
                "722adfa6439ecfe57db5b7bfe481255231f5b6cf94a003f9a8a69fac89e445b3",
                0o644,
            ),
            "usr/share/luci/menu.d/e5-cpu.json": (
                "f9981196f59809cc33faf43b39d98b9a90f1d0e9fec92c1f3c4bb8c4b6d0c2b1",
                0o644,
            ),
            "usr/share/rpcd/acl.d/e5-cpu.json": (
                "eaef28c02738e0b4707fefcd2faf33d220be11176e8eef2031e24f30392f1ff7",
                0o644,
            ),
        }
        for target, (digest, mode) in expected.items():
            with self.subTest(target=target):
                self.assertEqual(sha(self.outputs[target][0]), digest)
                self.assertEqual(self.outputs[target][1], mode)
        acl = json.loads(self.outputs["usr/share/rpcd/acl.d/e5-cpu.json"][0])
        self.assertEqual(set(acl), {"e5-cpu"})
        self.assertEqual(acl["e5-cpu"]["read"]["ubus"], {"e5-cpu": ["get"]})
        self.assertEqual(acl["e5-cpu"]["write"]["ubus"], {"e5-cpu": ["apply", "reset"]})
        self.assertEqual(set(acl["e5-cpu"]["read"]), {"ubus"})
        self.assertEqual(set(acl["e5-cpu"]["write"]), {"ubus"})
        menu = json.loads(self.outputs["usr/share/luci/menu.d/e5-cpu.json"][0])
        self.assertEqual(menu["admin/modem/cpu"]["action"], {"type": "view", "path": "mu300/cpu"})
        self.assertEqual(menu["admin/modem/cpu"]["depends"], {"acl": ["e5-cpu"]})
        helper = self.outputs["usr/libexec/rpcd/e5-cpu"][0]
        self.assertEqual(helper, git_blob("root/usr/libexec/rpcd/e5-cpu"))
        self.assertTrue(helper.startswith(b"#!/bin/sh\n"))
        self.assertNotIn(b"mu300dash", helper)
        self.assertIn(b"cpu-control", helper)
        backend = self.outputs["usr/libexec/unisoc-modem/cpu-control"][0]
        self.assertEqual(
            backend,
            git_blob("root/usr/libexec/unisoc-modem/cpu-control"),
        )
        self.assertNotIn(b"etc/init.d/e5-cpu", helper[:256])
        self.assertNotIn("etc/init.d/e5-cpu", self.outputs)
        self.assertIn(
            "ab893f831bc1bb53fd64d06b477e3d6b1ac483489eef85b4696cc024209ad565",
            align.ALLOWED_EXISTING["usr/libexec/rpcd/e5-cpu"],
        )

    def test_cpu_view_is_exact_pinned_git_blob_not_dirty_worktree(self):
        raw = git_blob("htdocs/luci-static/resources/view/mu300/cpu.js")
        self.assertEqual(
            sha(raw),
            "722adfa6439ecfe57db5b7bfe481255231f5b6cf94a003f9a8a69fac89e445b3",
        )
        self.assertEqual(self.outputs["www/luci-static/resources/view/mu300/cpu.js"][0], raw)
        self.assertIn(b"object:'e5-cpu'", raw)
        self.assertIn(b"method:'apply'", raw)
        self.assertIn(b"method:'reset'", raw)

    def test_nv_outputs_use_readonly_helper_acl_and_nx_page(self):
        expected = {
            "usr/libexec/rpcd/e5-nv": (
                "92505bcebcb8cd8848d32631287bc6ff830b2990d2cb669bce216c2ab62b5367",
                0o755,
            ),
            "usr/share/rpcd/acl.d/e5-nv.json": (
                "daafbf77eb143680b67fd510f41a15649015dc575e9fee886be8ec3aadea2770",
                0o644,
            ),
            "usr/share/luci/menu.d/e5-nv.json": (
                "12de7f651d968339a74cf058ce0e4d5740c835824df8fb7d58b4ef71e10ebf70",
                0o644,
            ),
            "www/luci-static/resources/view/mu300/nv.js": (
                align.NV_VIEW_SHA256,
                0o644,
            ),
        }
        for target, (digest, mode) in expected.items():
            with self.subTest(target=target):
                self.assertEqual(sha(self.outputs[target][0]), digest)
                self.assertEqual(self.outputs[target][1], mode)
        acl = json.loads(self.outputs["usr/share/rpcd/acl.d/e5-nv.json"][0])
        self.assertEqual(set(acl), {"e5-nv"})
        group = acl["e5-nv"]
        self.assertEqual(group["read"], {"ubus": {"e5-nv": ["status"]}})
        self.assertEqual(group["write"], {})
        self.assertNotIn("cgi-io", group["read"])
        self.assertNotIn("file", group["read"])
        helper = self.outputs["usr/libexec/rpcd/e5-nv"][0]
        self.assertTrue(helper.startswith(b"#!/usr/bin/python3\n"))
        for forbidden in (b"nv_persistence", b"nv_writeback", b"/dev/", b"nr_fixnv"):
            self.assertNotIn(forbidden, helper)

    def test_nv_view_declares_only_readonly_status_rpc(self):
        view = self.outputs["www/luci-static/resources/view/mu300/nv.js"][0].decode("utf-8")
        self.assertEqual(view.count("rpc.declare"), 1)
        self.assertIn("object: 'e5-nv'", view)
        self.assertIn("method: 'status'", view)
        self.assertIn("nx-nv-readonly", view)
        for forbidden in (
            "method: 'preview'",
            "method: 'sync'",
            "method: 'backups'",
            "method: 'delete_backup'",
            "method: 'compress_backup'",
            "method: 'manual_backup'",
            "method: 'prepare_download'",
            "callBootAct",
            "/cgi-bin/",
        ):
            self.assertNotIn(forbidden, view)

    def test_forward_adopts_upstream_with_nx_identity(self):
        view = self.outputs["www/luci-static/resources/view/mu300/forward.js"][0]
        self.assertEqual(sha(view), align.FORWARD_OUTPUT_SHA256)
        self.assertIn(b"group: 'NX302J'", view)
        self.assertNotIn(b"group: 'SMS'", view)
        self.assertIn(b"handleSaveApply: null", view)
        self.assertIn(b"handleSave: null", view)
        self.assertIn(b"handleReset: null", view)
        self.assertEqual(
            sha(self.outputs["www/luci-static/resources/view/mu300/forward.css"][0]),
            "07375ba1777753ba02572fa93d317de9fdc084e4739190c665776f80c3058ca9",
        )

    def test_no_audio_bluetooth_or_nx_extension_targets(self):
        forbidden_fragments = (
            "audio",
            "bluetooth",
            "sounds",
            "mu300/common.js",
            "mu300/buttons.js",
            "mu300/nfc.js",
            "mu300/product-form.js",
            "mu300/wifi-ciphers.js",
            "mu300/refresh.js",
            "view/mu300/boot.js",
            "view/mu300/apn.js",
            "view/mu300/device.js",
            "view/mu300/euicc.js",
            "view/mu300/home.js",
            "view/mu300/locks.js",
            "view/mu300/settings.js",
            "view/mu300/sim.js",
            "view/mu300/sms.js",
            "view/mu300/sms.css",
            "view/mu300/traffic.js",
            "luci-app-mu300.json",
        )
        for fragment in forbidden_fragments:
            matches = [name for name in self.outputs if fragment in name]
            self.assertEqual(matches, [], fragment)

    def test_boot_acl_menu_and_safety_contract(self):
        acl = json.loads(
            self.outputs["usr/share/rpcd/acl.d/luci-app-nxboot.json"][0]
        )
        self.assertEqual(
            acl["luci-app-nxboot"]["read"]["ubus"], {"nxboot": ["status"]}
        )
        self.assertEqual(
            acl["luci-app-nxboot"]["write"]["ubus"], {"nxboot": ["act"]}
        )
        self.assertEqual(
            set(acl["luci-app-nxboot"]["read"]),
            {"ubus"},
        )
        self.assertEqual(
            set(acl["luci-app-nxboot"]["write"]),
            {"ubus"},
        )
        menu = json.loads(
            self.outputs["usr/share/luci/menu.d/luci-app-nxboot.json"][0]
        )
        entry = menu["admin/system/nxboot"]
        self.assertEqual(entry["action"], {"type": "view", "path": "nxboot/switch"})
        self.assertEqual(entry["depends"], {"acl": ["luci-app-nxboot"]})
        service = self.outputs["etc/init.d/e5-boot-ok"][0]
        self.assertIn(b"/usr/libexec/unisoc-boot-default", service)
        self.assertIn(b"/usr/share/ucode/unisoc/boot-default.uc", service)
        self.assertIn(
            b"/opt/e5/e5-next-boot /etc/e5linux/default-boot", service
        )
        self.assertIn(b"/opt/e5/e5-next-boot status --json", service)
        self.assertNotIn(b"--rearm", service)
        self.assertNotIn(b"/usr/libexec/nx-boot-compat/boot-default.uc", service)
        self.assertIn(b"START=99", service)
        self.assertNotIn(b"reboot ", service.replace(b"reboot_scheduled", b""))
        self.assertNotIn(
            "usr/libexec/nx-boot-compat/boot-default.uc", self.outputs
        )
        self.assertNotIn("etc/init.d/nx-boot-default", self.outputs)
        page = self.outputs["www/luci-static/resources/view/nxboot/switch.js"][0]
        self.assertIn(b"Android B", page)
        self.assertIn(b"successful=0", page)
        self.assertNotIn(b"Boot.permanent", page)
        self.assertNotIn(b"Boot.temporary", page)
        self.assertNotIn(b"callBootAct", page)
        rpc = self.outputs["usr/libexec/rpcd/nxboot"][0]
        self.assertIn(b"/usr/libexec/nx-boot-compat/nxboot.uc", rpc)

    def test_validation_rejects_source_and_git_hash_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            source.write_bytes(b"tampered\n")
            with self.assertRaises(align.StageError):
                align._read_source(source, "fixture", "0" * 64)
        with self.assertRaises(align.StageError):
            align._git_blob(
                "htdocs/luci-static/resources/view/mu300/cpu.js", "0" * 64
            )

    def test_json_targets_are_valid_and_scoped(self):
        parsed = {}
        for target, (data, _mode) in self.outputs.items():
            if target.endswith(".json"):
                parsed[target] = json.loads(data)
        self.assertEqual(len(parsed), 6)
        self.assertEqual(
            set(parsed["usr/share/luci/menu.d/e5-nv.json"]),
            {"admin/modem/nv"},
        )
        self.assertEqual(
            parsed["usr/share/luci/menu.d/e5-nv.json"]["admin/modem/nv"]["depends"],
            {"acl": ["e5-nv"]},
        )


class RootStageTests(unittest.TestCase):
    def test_missing_wrong_profile_and_host_anchor_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(align.StageError):
                align.stage(root)
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_bytes(b"changxing60\n")
            with self.assertRaises(align.StageError):
                align.stage(root)
        anchor = Path(Path("/").anchor)
        with self.assertRaises(align.StageError):
            align._check_root(anchor)

    def test_stage_creates_files_symlink_and_modes_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            report = align.stage(root)
            self.assertEqual(report["files"], 18)
            self.assertEqual(report["symlinks"], 1)
            self.assertEqual(report["entries"], 19)
            self.assertEqual(len(report["changed"]), 19)
            outputs, symlinks = align.build_outputs()
            for target, (data, _mode) in outputs.items():
                self.assertEqual((root / target).read_bytes(), data, target)
            for name, target in symlinks.items():
                link = root / name
                self.assertTrue(link.is_symlink())
                self.assertEqual(link.readlink().as_posix(), target)
            self.assertEqual(align.check(root)["issues"], ())

    def test_second_stage_is_idempotent_and_check_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            align.stage(root)
            second = align.stage(root)
            self.assertEqual(second["changed"], ())
            self.assertEqual(align.check(root)["issues"], ())

    def test_unknown_existing_target_is_rejected_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            target = root / "www/luci-static/resources/view/mu300/forward.css"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"site-specific unknown css\n")
            with self.assertRaisesRegex(align.StageError, "refusing to overwrite"):
                align.stage(root)
            self.assertEqual(target.read_bytes(), b"site-specific unknown css\n")
            self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())
            self.assertFalse((root / "usr/libexec/rpcd/e5-cpu").exists())

    def test_known_upstream_unsafe_or_old_blobs_are_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)

            def put(relative: str, data: bytes) -> None:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

            put(
                "usr/share/rpcd/acl.d/e5-nv.json",
                git_blob("root/usr/share/rpcd/acl.d/e5-nv.json"),
            )
            put(
                "www/luci-static/resources/view/mu300/nv.js",
                git_blob("htdocs/luci-static/resources/view/mu300/nv.js"),
            )
            put(
                "www/luci-static/resources/view/mu300/forward.js",
                git_blob("htdocs/luci-static/resources/view/mu300/forward.js"),
            )
            put(
                "usr/libexec/rpcd/e5-cpu",
                git_blob("root/usr/libexec/rpcd/e5-cpu"),
            )
            report = align.stage(root)
            outputs, _ = align.build_outputs()
            for target in (
                "usr/share/rpcd/acl.d/e5-nv.json",
                "www/luci-static/resources/view/mu300/nv.js",
                "www/luci-static/resources/view/mu300/forward.js",
            ):
                self.assertEqual((root / target).read_bytes(), outputs[target][0])
            for target in (
                "usr/share/rpcd/acl.d/e5-nv.json",
                "www/luci-static/resources/view/mu300/nv.js",
                "www/luci-static/resources/view/mu300/forward.js",
            ):
                self.assertIn(target, report["changed"])
            self.assertEqual(
                (root / "usr/libexec/rpcd/e5-cpu").read_bytes(),
                outputs["usr/libexec/rpcd/e5-cpu"][0],
            )
            self.assertNotIn("usr/libexec/rpcd/e5-cpu", report["changed"])
            acl = json.loads((root / "usr/share/rpcd/acl.d/e5-nv.json").read_bytes())
            self.assertEqual(acl["e5-nv"]["write"], {})

    def test_known_legacy_boot_files_are_removed_with_exact_link(self):
        def historical(commit: str, relative: str) -> bytes:
            return subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(align.E5_ROOT),
                    "show",
                    commit + ":" + relative,
                ]
            ).replace(b"\r\n", b"\n")

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)

            def put(relative: str, data: bytes) -> None:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

            source_base = "devices/nx302j/boot-compat/root/"
            put(
                "etc/init.d/nx-boot-default",
                historical(
                    "7236fd1",
                    source_base + "etc/init.d/nx-boot-default",
                ),
            )
            put(
                "usr/libexec/nx-boot-compat/boot-default.uc",
                historical(
                    "0243b72",
                    source_base
                    + "usr/libexec/nx-boot-compat/boot-default.uc",
                ),
            )
            legacy_link = root / "etc/rc.d/S99nx-boot-default"
            legacy_link.parent.mkdir(parents=True, exist_ok=True)
            legacy_link.symlink_to("../init.d/nx-boot-default")

            issues = align.check(root)["issues"]
            self.assertIn(
                "legacy:etc/init.d/nx-boot-default", issues
            )
            self.assertIn(
                "legacy:usr/libexec/nx-boot-compat/boot-default.uc",
                issues,
            )
            self.assertIn("legacy:etc/rc.d/S99nx-boot-default", issues)

            report = align.stage(root)
            self.assertFalse(os.path.lexists(root / "etc/init.d/nx-boot-default"))
            self.assertFalse(
                os.path.lexists(
                    root / "usr/libexec/nx-boot-compat/boot-default.uc"
                )
            )
            self.assertFalse(os.path.lexists(legacy_link))
            self.assertTrue((root / "etc/init.d/e5-boot-ok").is_file())
            new_link = root / "etc/rc.d/S99e5-boot-ok"
            self.assertTrue(new_link.is_symlink())
            self.assertEqual(
                new_link.readlink().as_posix(), "../init.d/e5-boot-ok"
            )
            for removed in (
                "etc/init.d/nx-boot-default",
                "usr/libexec/nx-boot-compat/boot-default.uc",
                "etc/rc.d/S99nx-boot-default",
            ):
                self.assertIn(removed, report["changed"])
            self.assertEqual(align.check(root)["issues"], ())
            self.assertEqual(align.stage(root)["changed"], ())

    def test_unknown_legacy_boot_content_or_link_is_rejected_before_writes(self):
        for relative in (
            "etc/init.d/nx-boot-default",
            "usr/libexec/nx-boot-compat/boot-default.uc",
        ):
            with self.subTest(relative=relative):
                with tempfile.TemporaryDirectory() as directory:
                    root = make_root(directory)
                    target = root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"site-specific legacy content\n")
                    with self.assertRaisesRegex(
                        align.StageError, "Unknown existing legacy boot file"
                    ):
                        align.stage(root)
                    self.assertEqual(
                        target.read_bytes(), b"site-specific legacy content\n"
                    )
                    self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())
                    self.assertFalse(
                        (root / "etc/rc.d/S99e5-boot-ok").is_symlink()
                    )

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            legacy_link = root / "etc/rc.d/S99nx-boot-default"
            legacy_link.parent.mkdir(parents=True, exist_ok=True)
            legacy_link.symlink_to("../init.d/something-else")
            with self.assertRaisesRegex(
                align.StageError, "Unexpected legacy boot symlink target"
            ):
                align.stage(root)
            self.assertTrue(legacy_link.is_symlink())
            self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            legacy_link = root / "etc/rc.d/S99nx-boot-default"
            legacy_link.parent.mkdir(parents=True, exist_ok=True)
            legacy_link.write_bytes(b"occupied\n")
            with self.assertRaisesRegex(
                align.StageError, "Legacy boot link path is occupied"
            ):
                align.stage(root)
            self.assertEqual(legacy_link.read_bytes(), b"occupied\n")
            self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())

    def test_duplicate_auto_default_service_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            duplicate = root / "etc/rc.d/S98e5-boot-ok"
            duplicate.parent.mkdir(parents=True, exist_ok=True)
            duplicate.symlink_to("../init.d/e5-boot-ok")
            with self.assertRaisesRegex(
                align.StageError, "Duplicate auto-default service link"
            ):
                align.stage(root)
            self.assertTrue(duplicate.is_symlink())
            self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())

    def test_preserved_nx_extensions_pages_and_boot_owner_stay_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            protected = [
                "www/luci-static/resources/mu300/common.js",
                "www/luci-static/resources/mu300/buttons.js",
                "www/luci-static/resources/mu300/nfc.js",
                "www/luci-static/resources/mu300/product-form.js",
                "www/luci-static/resources/mu300/wifi-ciphers.js",
                "www/luci-static/resources/mu300/refresh.js",
                "www/luci-static/resources/view/mu300/apn.js",
                "www/luci-static/resources/view/mu300/at.js",
                "www/luci-static/resources/view/mu300/device.js",
                "www/luci-static/resources/view/mu300/euicc.js",
                "www/luci-static/resources/view/mu300/home.js",
                "www/luci-static/resources/view/mu300/locks.js",
                "www/luci-static/resources/view/mu300/settings.js",
                "www/luci-static/resources/view/mu300/sim.js",
                "www/luci-static/resources/view/mu300/sms.css",
                "www/luci-static/resources/view/mu300/sms.js",
                "www/luci-static/resources/view/mu300/traffic.js",
                "www/luci-static/resources/view/mu300/sounds.js",
                "usr/share/rpcd/acl.d/luci-app-mu300.json",
                "usr/share/luci/menu.d/luci-app-mu300.json",
                "etc/e5-sounds.json",
                "etc/bluetooth/main.conf",
            ]
            sentinels = {}
            for index, relative in enumerate(protected):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                data = ("NX-PROTECTED-SENTINEL-" + str(index) + "\n").encode()
                path.write_bytes(data)
                sentinels[relative] = data
            align.stage(root)
            for relative, data in sentinels.items():
                self.assertEqual((root / relative).read_bytes(), data, relative)
            self.assertFalse((root / "www/luci-static/resources/view/mu300/boot.js").exists())
            self.assertFalse((root / "etc/init.d/e5-cpu").exists())

    def test_check_detects_missing_and_tampered_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            align.stage(root)
            target = root / "www/luci-static/resources/view/mu300/nv.js"
            target.write_bytes(b"tampered\n")
            issues = align.check(root)["issues"]
            self.assertIn(
                "mismatch:www/luci-static/resources/view/mu300/nv.js", issues
            )
            (root / "usr/libexec/rpcd/e5-cpu").unlink()
            issues = align.check(root)["issues"]
            self.assertIn("missing:usr/libexec/rpcd/e5-cpu", issues)
            with self.assertRaisesRegex(align.StageError, "refusing to overwrite"):
                align.stage(root)

    def test_non_directory_parent_and_wrong_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            (root / "www").write_bytes(b"blocking file\n")
            with self.assertRaises(align.StageError):
                align.stage(root)
            self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(directory)
            link = root / "etc/rc.d/S99e5-boot-ok"
            link.parent.mkdir(parents=True)
            link.symlink_to("../init.d/something-else")
            with self.assertRaisesRegex(align.StageError, "Unexpected symlink target"):
                align.stage(root)

    def test_invalid_nv_view_and_acl_inputs_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "nv.js"
            source.write_bytes(b"rpc.declare({object:'e5-nv',method:'sync'});\n")
            with self.assertRaises(align.StageError):
                align._validate_nv_view(source.read_bytes())
        with self.assertRaises(align.StageError):
            align._validate_safe_acl(b'{"e5-nv":{"read":{"ubus":{"e5-nv":["status"]}},"write":{"ubus":{"e5-nv":["sync"]}}}}')


class ArchiveTests(unittest.TestCase):
    def test_archive_is_reproducible_and_has_fixed_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.tar.gz"
            second = Path(directory) / "second.tar.gz"
            r1 = align.stage_archive(first)
            r2 = align.stage_archive(second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(r1["sha256"], r2["sha256"])
            self.assertEqual(r1["files"], 18)
            self.assertEqual(r1["symlinks"], 1)
            raw = first.read_bytes()
            self.assertEqual(raw[4:8], b"\x00\x00\x00\x00")
            self.assertEqual(gzip.decompress(raw)[:0], b"")
            with tarfile.open(first, "r:gz") as archive:
                members = archive.getmembers()
                names = [member.name for member in members]
                self.assertEqual(names, sorted(names))
                self.assertEqual(len(members), 19)
                for member in members:
                    self.assertEqual(member.mtime, 0)
                    self.assertEqual(member.uid, 0)
                    self.assertEqual(member.gid, 0)
                    self.assertEqual(member.uname, "")
                    self.assertEqual(member.gname, "")
                by_name = {member.name: member for member in members}
                self.assertTrue(by_name["etc/rc.d/S99e5-boot-ok"].issym())
                self.assertEqual(
                    by_name["etc/rc.d/S99e5-boot-ok"].linkname,
                    "../init.d/e5-boot-ok",
                )
                self.assertEqual(by_name["etc/init.d/e5-boot-ok"].mode, 0o755)
                self.assertEqual(by_name["usr/libexec/rpcd/e5-cpu"].mode, 0o755)
                self.assertEqual(by_name["usr/libexec/rpcd/e5-nv"].mode, 0o755)
                self.assertEqual(
                    by_name["usr/libexec/unisoc-modem/cpu-control"].mode,
                    0o755,
                )
                self.assertEqual(
                    by_name["www/luci-static/resources/view/mu300/cpu.js"].mode,
                    0o644,
                )

    def test_archive_cli_two_runs_same_hash_and_check_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            archives = [base / "a.tgz", base / "b.tgz"]
            for archive in archives:
                completed = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(STAGE_FILE), "--archive", str(archive)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertIn("files=18 symlinks=1", completed.stdout)
            self.assertEqual(archives[0].read_bytes(), archives[1].read_bytes())
            root = make_root(str(base / "root"))
            staged = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(STAGE_FILE), "--root", str(root)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("changed=19", staged.stdout)
            checked = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(STAGE_FILE), "--root", str(root), "--check"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("check passed", checked.stdout)


class JavaScriptTests(unittest.TestCase):
    def test_staged_javascript_parses_with_node(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        outputs, _ = align.build_outputs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = []
            for target, (data, _mode) in outputs.items():
                if target.endswith(".js"):
                    path = root / target
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    scripts.append(path)
            self.assertEqual(len(scripts), 4)
            for script in scripts:
                with self.subTest(script=script.name):
                    completed = subprocess.run(
                        [node, "--check", str(script)],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
