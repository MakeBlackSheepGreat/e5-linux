"""Offline checks for NX302J clean-root, kernel and release registration."""

from __future__ import annotations

import json
import importlib.util
import os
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
        for key in ("kernel", "stock_boot", "misc_head", "platform_config",
                    "vendor_kernel", "device_files"):
            self.assertIn(key, entry)
        self.assertIn("{workspace}", entry["kernel"])
        self.assertIn("{workspace}", entry["vendor_kernel"])
        self.assertIn("{workspace}", entry["device_files"])

    def test_build_profile_requires_overlay_and_stages_lts_and_ufi_runtime(self):
        source = (TOP / "openwrt/build-profile-tf.py").read_text(encoding="utf-8")
        self.assertIn("--device-files", source)
        self.assertIn("stage_device_files", source)
        self.assertIn("stage_lts_runtime", source)
        self.assertIn("stage_ufi_runtime", source)
        self.assertIn("nx_ufi_runtime", source)
        self.assertNotIn("stage_ufi_plugin", source)
        self.assertNotIn("ufi_tools_openwrt_plugin", source)
        self.assertIn("--fonts", source)
        self.assertIn("NotoSansCJK-Regular.ttc", source)
        self.assertIn("NotoSansCJK-Bold.ttc", source)
        self.assertIn("NX302J_GPU_LTS_LAUNCHER_V1", source)
        self.assertIn("system libgallium is required", source)
        self.assertIn("ucode-mod-socket", source)
        self.assertIn("alsa-utils", source)
        self.assertIn("pulseaudio-daemon-avahi", source)
        self.assertLess(
            source.index("upstream/stage-root-modules.py"),
            source.index("stage_lts_runtime"),
        )
        self.assertLess(
            source.index("stage_lts_runtime"),
            source.index("stage_ufi_runtime"),
        )

    def test_host_apk_update_does_not_receive_add_only_flag(self):
        builder = runpy.run_path(str(TOP / "openwrt/build-profile-tf.py"))
        update = builder["host_apk_command"]("/bin/apk", "/root", "update")
        self.assertNotIn("--no-scripts", update)
        add = builder["host_apk_command"]("/bin/apk", "/root", "add", "pkg")
        self.assertIn("--no-scripts", add)
        self.assertEqual(add[-2:], ["add", "pkg"])

    def test_clean_prepare_root_installs_nx302j_gpu_launcher(self):
        source = (TOP / "devices/m8/prepare-root.py").read_text(
            encoding="utf-8",
        )
        self.assertIn("stage_prepared_root", source)
        stage_source = (HERE / "stage.py").read_text(encoding="utf-8")
        self.assertIn("def stage_prepared_root(root):", stage_source)
        self.assertIn("return stage(root, panfrost=True)", stage_source)
        self.assertIn("sound-lts.py", stage_source)
        self.assertIn("stage_sound", stage_source)
        self.assertIn("post_prepare(root)", source)
        self.assertLess(
            source.index("installer/stage-ota.py"),
            source.index("post_prepare(root)"),
        )
        self.assertIn("def post_prepare(root):", stage_source)
        self.assertIn("return stage_release_align(root)", stage_source)
        prepare = runpy.run_path(str(TOP / "devices/m8/prepare-root.py"))
        self.assertEqual(prepare["profile_hostname"]("nx302j"), "Xiaoniu")

    def test_nx302j_partition_update_accepts_existing_mu300root_name(self):
        stage = (TOP / "openwrt/device-stage-part-update.sh").read_text(encoding="utf-8")
        self.assertIn('PARTNAME=mu300root', stage)
        self.assertIn('[ "$source_profile" = nx302j ]', stage)
        offline = (TOP / "boot/part-update.sh").read_text(encoding="utf-8")
        self.assertIn('PARTNAME=mu300root', offline)
        self.assertIn('[ "$PROFILE" = nx302j ]', offline)

    def test_device_overlay_stages_required_files_and_rejects_unsafe_links(self):
        stage = runpy.run_path(str(HERE / "stage.py"))
        with tempfile.TemporaryDirectory(prefix="nx302j-device-") as temporary:
            base = Path(temporary)
            root = base / "root"
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text("nx302j\n")
            source = base / "device"
            for relative in stage["DEVICE_OVERLAY_REQUIRED"]:
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"verified-device-file")
            if os.name != "nt":
                linker = source / "opt/e5/android/system/bin/linker64"
                linker.parent.mkdir(parents=True, exist_ok=True)
                linker.symlink_to("/apex/com.android.runtime/bin/linker64")
            report = stage["stage_device_files"](root, source)
            self.assertGreaterEqual(report["files"], len(stage["DEVICE_OVERLAY_REQUIRED"]))
            for relative in stage["DEVICE_OVERLAY_REQUIRED"]:
                self.assertTrue((root / relative).is_file())
            if os.name != "nt":
                unsafe = source / "opt/e5/android/system/bin/escape"
                unsafe.symlink_to("/etc/passwd")
                with self.assertRaisesRegex(ValueError, "Unsafe absolute symlink"):
                    stage["stage_device_files"](root, source)

    def test_runtime_module_autoload_excludes_bt_wlan_and_preserves_order(self):
        stage = runpy.run_path(str(HERE / "stage.py"))
        ordered = [
            line.strip()
            for line in (HERE / "module-order.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        with tempfile.TemporaryDirectory(prefix="nx302j-modautoload-") as temporary:
            base = Path(temporary)
            root = base / "root"
            candidate = base / "candidate"
            modules = candidate / "modules"
            modules.mkdir(parents=True)
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text("nx302j\n")
            for name in ordered:
                (modules / name).write_bytes(b"module")
            report = stage["stage_runtime_modules"](root, candidate)
            expected = [
                name[:-3] for name in ordered
                if name not in stage["RUNTIME_MODULE_EXCLUDED"]
            ]
            self.assertEqual(report["modules"], expected)
            lines = (root / stage["RUNTIME_MODULE_FILE"]).read_text(
                encoding="utf-8").splitlines()
            self.assertEqual(lines[1:], expected)
            for excluded in ("wcn_bsp", "sprdbt_tty", "sprd_wlan_combo"):
                self.assertNotIn(excluded, lines)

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
        self.assertNotIn("nx302j", module.PROFILES)
        with tempfile.TemporaryDirectory(prefix="nx302j-nv-readonly-") as temporary:
            root = Path(temporary)
            marker = root / "etc/e5/device-profile"
            marker.parent.mkdir(parents=True)
            marker.write_text("nx302j\n")
            (root / "usr/libexec/nx302j").mkdir(parents=True)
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
