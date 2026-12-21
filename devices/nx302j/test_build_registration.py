"""Offline checks for NX302J clean-root, kernel and release registration."""

from __future__ import annotations

import json
import importlib.util
from pathlib import Path
import runpy
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
RELEASE = "6.18.54-nx302j-lts3"


def synthetic_module(release: str, depends: str = "") -> bytes:
    return (
        b"\x7fELF\x02\x01\x01" + b"\0" * 9
        + b"\0vermagic=" + release.encode("ascii") + b" SMP mod_unload aarch64"
        + b"\0depends=" + depends.encode("ascii") + b"\0"
    )


class BuildRegistration(unittest.TestCase):
    def test_nx302j_clean_boot_cmdline_and_expected_command(self):
        stage = runpy.run_path(str(HERE / "stage.py"))
        builder = runpy.run_path(str(TOP / "openwrt/build-profile-tf.py"))
        cmdline = stage["BOOT_CMDLINE"]
        tokens = cmdline.split()
        for token in (
            "earlycon=sprd_serial,0x20210000,115200n8",
            "console=ttyS1,115200n8",
            "loglevel=3",
            "log_buf_len=4M",
            "softlockup_panic=1",
            "hardlockup_panic=1",
            "printk.devkmsg=on",
            "rdinit=/init",
            "panic=5",
            "fw_devlink=permissive",
            "pd_ignore_unused",
            "regulator_ignore_unused",
            "clk_ignore_unused",
        ):
            self.assertIn(token, tokens)
        self.assertNotIn("e5.part_v=2", tokens)
        self.assertEqual(
            builder["profile_boot_cmdline"]("nx302j", stage), cmdline)
        expected = builder["expected_boot_cmdline"]("nx302j", stage)
        self.assertEqual(expected, cmdline + " e5.part_v=2")
        self.assertEqual(expected.split().count("e5.part_v=2"), 1)
        self.assertEqual(
            builder["expected_boot_cmdline"]("t512n"),
            "e5.lkpad=0000000000 e5.part_v=2",
        )
        self.assertEqual(
            builder["expected_boot_cmdline"]("lym10k"),
            "e5.lkpad=0000000000 e5.part_v=2",
        )
        self.assertEqual(
            builder["expected_boot_cmdline"]("m8"), "e5.part_v=2")

    def test_early_module_order_matches_board_list_and_rejects_drift(self):
        stage = runpy.run_path(str(HERE / "stage.py"))
        requested = (HERE / "module-order-lts.txt").read_text(encoding="utf-8").split()
        depends = {"sprd-drm.ko": "unisoc-iommu"}
        with tempfile.TemporaryDirectory(prefix="nx302j-order-") as temporary:
            kernel = Path(temporary)
            modules = kernel / "modules"
            modules.mkdir()
            for name in requested:
                (modules / name).write_bytes(synthetic_module(RELEASE, depends.get(name, "")))
            resolved = stage["early_module_order"](kernel, RELEASE)
            self.assertEqual(resolved[0], "sprd_vpu_pw_domain.ko")
            self.assertLess(resolved.index("sprd-drm.ko"), resolved.index("nx302j_ovt.ko"))
            self.assertEqual(set(resolved), set(requested))
            (kernel / "module-order.txt").write_text("\n".join(resolved) + "\n")
            self.assertEqual(stage["early_module_order"](kernel, RELEASE), resolved)
            (kernel / "module-order.txt").write_text("\n".join(reversed(resolved)) + "\n")
            with self.assertRaisesRegex(ValueError, "module-order"):
                stage["early_module_order"](kernel, RELEASE)
        with self.assertRaisesRegex(ValueError, "NX302J"):
            stage["early_module_order"](HERE, "6.18.54-changxing60-lts3")

    def test_build_layout_registers_nx302j_inputs(self):
        layout = json.loads((TOP / "tools/build-layout.json").read_text(encoding="utf-8"))
        entry = layout["profiles"]["nx302j"]
        for key in ("kernel", "stock_boot", "misc_head", "platform_config", "vendor_kernel"):
            self.assertIn(key, entry)
        self.assertIn("{workspace}", entry["kernel"])
        self.assertIn("{workspace}", entry["vendor_kernel"])

    def test_finalize_and_flash_share_nx302j_identity(self):
        finalize = runpy.run_path(str(TOP / "openwrt/bundle/finalize-package.py"))
        self.assertEqual(finalize["MODELS"]["nx302j"], "NX302J")
        self.assertIn("'nx302j':'Xiaoniu'", (TOP / "openwrt/bundle/finalize-package.py").read_text(encoding="utf-8"))

    def test_shared_nv_persistence_is_read_only_for_nx302j(self):
        source = TOP / "openwrt/luci-app-t551m/root/usr/lib/e5/nv_persistence.py"
        spec = importlib.util.spec_from_file_location("nx_nv_persistence", source)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        self.addCleanup(sys.modules.pop, spec.name, None)
        self.assertIn("nx302j", module.PROFILES)
        with tempfile.TemporaryDirectory(prefix="nx302j-nv-readonly-") as temporary:
            root = Path(temporary)
            marker = root / "etc/e5/device-profile"
            marker.parent.mkdir(parents=True)
            marker.write_text("nx302j\n")
            manager = module.Manager(root)
            for action in (
                lambda: manager.preview("from-original"),
                lambda: manager.sync({"direction": "to-original", "confirmation": "yes"}),
                lambda: manager.start({"operation": "sync"}, "sync"),
                lambda: manager.compress_backup({"confirmation": "yes", "id": "x"}),
                lambda: manager.delete_backup({"confirmation": "yes", "id": "x"}),
            ):
                with self.assertRaisesRegex(module.NVError, "nv_read_only"):
                    action()
            status = manager.status()
            self.assertTrue(status["read_only"])
            self.assertFalse(status["can_import"])
            self.assertFalse(status["can_export"])


if __name__ == "__main__":
    unittest.main()
