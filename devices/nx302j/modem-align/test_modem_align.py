#!/usr/bin/env python3
"""Offline tests for the NX302J ModemManager/Unisoc alignment candidate."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

import modem_align as ma


HERE = Path(__file__).resolve().parent
PROBE = HERE / "probe-readonly.sh"
HELPER = (
    HERE.parents[2]
    / "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/t551m-at"
)
AT_SERVICE = HERE.parents[2] / "devices/t551m/at-service"
NETWORK_BATCH = HERE / "assets/activation-network.batch"
MODEM_BATCH = HERE / "assets/activation-unisoc-modem.batch"


def archive_bytes(path: Path) -> dict[str, tuple[tarfile.TarInfo, bytes | None]]:
    result = {}
    with tarfile.open(path, "r:*") as archive:
        for member in archive:
            if member.isdir():
                continue
            handle = archive.extractfile(member) if member.isfile() else None
            result[member.name] = (member, handle.read() if handle else None)
    return result


def shell_binary() -> str | None:
    found = shutil.which("sh")
    if found:
        return found
    windows = Path(r"C:\Program Files\Git\bin\sh.exe")
    if windows.is_file():
        return str(windows)
    return None


VENDOR_INPUTS_PRESENT = ma.MODEM_TAR.is_file() and ma.KERNEL_CANDIDATE.is_dir()
VENDOR_INPUTS_REASON = (
    "ModemManager 1.24.0 vendor archive and candidate11 kernel output are "
    "local artifacts and are not part of the repository"
)


@unittest.skipUnless(VENDOR_INPUTS_PRESENT, VENDOR_INPUTS_REASON)
class SourceAndSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = ma._load_snapshot()
        cls.source = ma.inspect_source_archive()

    def test_modemmanager_archive_is_aarch64_musl_with_builtin_unisoc_plugin(self):
        self.assertEqual(self.source["schema"], ma.SCHEMA_SOURCE)
        self.assertEqual(len(self.source["unisoc_markers"]), 2)
        self.assertEqual(len(self.source["rule_markers"]), 3)
        self.assertIn("modemmanager-unisoc-renew", self.source["netifd_markers"])
        manager = self.source["elf"]["usr/sbin/ModemManager"]
        mmcli = self.source["elf"]["usr/bin/mmcli"]
        library = self.source["elf"]["usr/lib/libmm-glib.so.0.11.0"]
        self.assertEqual(manager["machine"], 183)
        self.assertEqual(mmcli["machine"], 183)
        self.assertEqual(library["machine"], 183)
        self.assertEqual(manager["interpreter"], "/lib/ld-musl-aarch64.so.1")
        self.assertEqual(mmcli["interpreter"], "/lib/ld-musl-aarch64.so.1")
        self.assertIn("libmm-glib.so.0", manager["needed"])
        self.assertEqual(library["soname"], "libmm-glib.so.0")
        providers = self.source["entries"]["lib/udev/rules.d/77-mm-unisoc-sipc.rules"][1]
        self.assertIn(b"sprd-spipe", providers)
        self.assertIn(b"sipa_eth0", providers)

    def test_snapshot_records_current_ipv4_and_single_legacy_owner(self):
        self.assertEqual(self.snapshot["device"]["profile"], "nx302j")
        self.assertEqual(self.snapshot["device"]["kernel_release"], ma.RELEASE)
        owners = self.snapshot["owners"]
        self.assertEqual(owners["at_channels"], list(range(8)))
        self.assertFalse(owners["sipc_wwan_loaded"])
        self.assertTrue(owners["spipe_loaded"])
        self.assertTrue(owners["sipa_eth_loaded"])
        network = self.snapshot["network"]
        self.assertTrue(network["proto"])
        self.assertEqual(network["device"], "sipa_eth0")
        self.assertTrue(network["up"])
        self.assertEqual(network["ipv4"], ["10.201.33.91/8"])
        self.assertEqual(network["default_route_device"], "sipa_eth0")

    def test_snapshot_contains_no_pin_sms_or_credential_fields(self):
        forbidden = {"pin", "pincode", "sms", "body", "imsi", "iccid", "password"}

        def walk(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    self.assertNotIn(key.lower(), forbidden)
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)

        walk(self.snapshot)
        safety = self.snapshot["safety"]
        self.assertTrue(all(value is False for value in safety.values()))

    def test_runtime_dependency_gap_is_explicit(self):
        packages = self.snapshot["packages"]["installed"]
        for name in ma.REQUIRED_RUNTIME_PACKAGES:
            self.assertIn(name, packages)
        self.assertNotIn("dbus-utils", packages)
        self.assertNotIn("lua-cjson", packages)
        self.assertNotIn("modemmanager", packages)
        self.assertNotIn("modemmanager-rpcd", packages)
        libs = self.snapshot["shared_libraries"]
        self.assertTrue(libs["ld_musl_aarch64"])
        self.assertTrue(libs["libglib_2_0_so_0"])
        self.assertTrue(libs["libgio_2_0_so_0"])
        self.assertTrue(libs["libgcc_s_so_1"])
        self.assertFalse(libs["libmm_glib_so_0"])

    def test_current_nx_helpers_differ_from_upstream_e5_contract(self):
        nx = self.snapshot["helpers"]["nx"]
        self.assertEqual(nx["apn"]["type"], "ucode")
        self.assertEqual(nx["roaming"]["type"], "ucode")
        self.assertEqual(
            self.snapshot["helpers"]["observed_commands"]["roaming_policy"],
            {"ok": 0, "error": "roaming_invalid"},
        )
        upstream_apn = (ma.E5_ROOT / ma.UPSTREAM_PHASE_B["usr/libexec/unisoc-modem/apn"][0]).read_text(
            encoding="utf-8"
        )
        upstream_roaming = (
            ma.E5_ROOT
            / ma.UPSTREAM_PHASE_B["usr/libexec/unisoc-modem/roaming"][0]
        ).read_text(encoding="utf-8")
        self.assertTrue(upstream_apn.startswith("#!/usr/bin/python3"))
        self.assertTrue(upstream_roaming.startswith("#!/usr/bin/python3"))
        self.assertNotEqual(
            ma.sha256_bytes(upstream_apn.encode("utf-8")), nx["apn"]["sha256"]
        )
        self.assertNotEqual(
            ma.sha256_bytes(upstream_roaming.encode("utf-8")),
            nx["roaming"]["sha256"],
        )


@unittest.skipUnless(VENDOR_INPUTS_PRESENT, VENDOR_INPUTS_REASON)
class CandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_root = HERE / ".test-tmp"
        cls.temp_root.mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(prefix="candidate-", dir=cls.temp_root)
        cls.candidate = Path(cls.temp.name)
        cls.manifest = ma.build_candidate(cls.candidate)
        cls.entries = archive_bytes(cls.candidate / "payload.tar")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()
        try:
            cls.temp_root.rmdir()
        except OSError:
            pass

    def test_built_candidate_verifies_and_matches_manifest(self):
        report = ma.verify_candidate(self.candidate)
        self.assertEqual(report["status"], "verified")
        self.assertFalse(report["hardware_verified"])
        self.assertEqual(
            report["invariants"]["rc_links"], []
        )
        self.assertFalse(report["invariants"]["live_network_config_modified"])
        self.assertFalse(report["invariants"]["live_owner_switched"])
        self.assertFalse(report["invariants"]["device_written"])

    def test_candidate_contains_core_library_and_no_enabled_services(self):
        manager = self.entries["phase-a-core/usr/sbin/ModemManager"][1]
        mmcli = self.entries["phase-a-core/usr/bin/mmcli"][1]
        self.assertGreater(len(manager), 1_000_000)
        self.assertGreater(len(mmcli), 100_000)
        self.assertIn("phase-a-core/usr/lib/libmm-glib.so.0.11.0", self.entries)
        link, target = self.entries["phase-a-core/usr/lib/libmm-glib.so.0"]
        self.assertTrue(link.issym())
        self.assertEqual(link.linkname, "libmm-glib.so.0.11.0")
        self.assertIsNone(target)
        names = set(self.entries)
        self.assertFalse(any("/etc/rc.d/" in name for name in names))
        self.assertFalse(any("/etc/config/network" in name for name in names))
        self.assertNotIn("phase-a-core/usr/libexec/unisoc-modem/apn", names)
        self.assertIn("phase-b-cutover/usr/libexec/unisoc-modem/apn", names)

    def test_candidate_uses_upstream_e5_helpers_and_allowlist_rule(self):
        rule = self.entries["phase-a-core/lib/udev/rules.d/78-mm-e5-sipc.rules"][1]
        self.assertIn(b"ID_MM_DEVICE_IGNORE", rule)
        self.assertIn(b"ID_MM_DEVICE_PROCESS", rule)
        loader = self.entries["phase-b-cutover/etc/init.d/e5-sipc-wwan"][1]
        self.assertIn(b"sipc_wwan.ko", loader)
        self.assertIn(b"tx_gap_ms=50", loader)
        for name in ("apn", "apn-worker", "apn.uc", "roaming", "radio-allowed"):
            archive_path = "phase-b-cutover/usr/libexec/unisoc-modem/" + name
            source = ma.E5_ROOT / (
                "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/" + name
            )
            expected = source.read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(self.entries[archive_path][1], expected)
        apn_helper = self.entries["phase-b-cutover/usr/libexec/unisoc-modem/apn"][1]
        self.assertIn(b"apn-worker", apn_helper)
        self.assertIn(b"resolve", apn_helper)

    def test_deferred_components_are_not_shipped(self):
        joined = json.dumps(self.manifest["deferred"], ensure_ascii=False)
        self.assertIn("dbus-utils", joined)
        self.assertIn("lua-cjson", joined)
        self.assertIn("e5-background", joined)
        self.assertIn("e5-modemd", joined)
        names = set(self.entries)
        self.assertNotIn("phase-a-core/usr/libexec/e5-network-recovery", names)
        self.assertNotIn("phase-a-core/usr/libexec/rpcd/modemmanager", names)
        self.assertNotIn("phase-a-core/etc/init.d/e5-mm-state", names)
        self.assertFalse(any("e5-modemd" in name for name in names))

    def test_kernel_requirements_match_current_device(self):
        kernel = self.manifest["kernel"]
        self.assertEqual(kernel["release"], ma.RELEASE)
        self.assertTrue(kernel["matches_snapshot"])
        snapshot = ma._load_snapshot()
        self.assertEqual(kernel["modules_sha256"], {
            name: snapshot["modules"]["files"][name]
            for name in ma.REQUIRED_MODULE_FILES
        })
        self.assertTrue(all(value in ("y", "m") for value in kernel["config"].values()))

    def test_ipv4_activation_projection_is_non_live_and_conservative(self):
        content = self.entries["projections/activation-network.batch"][1].decode()
        self.assertIn("set network.wan.proto='modemmanager'", content)
        self.assertIn("set network.wan.device='unisoc-sipc'", content)
        self.assertIn("set network.wan.apn_auto='1'", content)
        self.assertIn("set network.wan.iptype='ipv4v6'", content)
        self.assertIn("set network.wan.metric='10'", content)
        self.assertIn("set network.wan.init_epsbearer='keep'", content)
        self.assertIn("set network.wan.sourcefilter='0'", content)
        self.assertIn("delete network.wan6", content)
        modem = self.entries["projections/activation-unisoc-modem.batch"][1].decode()
        self.assertIn("set unisoc_modem.main.at_backend='custom'", modem)
        self.assertIn("set unisoc_modem.main.at_port='/dev/stty_nr2'", modem)
        self.assertIn(
            "/usr/libexec/unisoc-modem/t551m-at", modem
        )
        self.assertIn("set unisoc_modem.main.replay_timeout='90'", modem)

    def test_activation_report_blocks_live_cutover_and_keeps_ipv4(self):
        report = ma._activation_report(self.manifest, ma._load_snapshot())
        self.assertEqual(
            report["status"], "offline-candidate-stageable-activation-blocked"
        )
        self.assertTrue(report["offline_candidate_stageable"])
        self.assertFalse(report["activation_ready"])
        self.assertFalse(report["live_write_performed"])
        self.assertFalse(report["live_owner_switch_allowed"])
        self.assertTrue(report["requires_reboot_based_boot_trial"])
        self.assertTrue(report["keep_android_b"])
        self.assertTrue(report["current_network_healthy"])
        blockers = "\n".join(report["blockers"])
        self.assertIn("legacy-at-owner-active", blockers)
        self.assertIn("legacy-wan-proto", blockers)
        self.assertIn("helper-cutover-required", blockers)
        self.assertIn("deferred-dbus-utils", blockers)
        self.assertIn("deferred-lua-cjson", blockers)
        self.assertIn("hardware-load-of-sipc_wwan-unverified", blockers)

    def test_tampered_candidate_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="tamper-", dir=self.temp_root) as name:
            copy = Path(name) / "candidate"
            shutil.copytree(self.candidate, copy)
            with (copy / "payload.tar").open("ab") as stream:
                stream.write(b"tamper")
            with self.assertRaisesRegex(ma.ModemAlignError, "payload hash"):
                ma.verify_candidate(copy)

    def test_cli_build_verify_and_inspect_are_offline(self):
        with tempfile.TemporaryDirectory(prefix="cli-", dir=self.temp_root) as name:
            output = Path(name) / "candidate"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = ma.main(["build", "--output", str(output)])
            self.assertEqual(code, 0)
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["status"], "built")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = ma.main(["verify", "--candidate", str(output)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(stdout.getvalue())["status"], "verified")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = ma.main(["inspect", "--candidate", str(output)])
            self.assertEqual(code, 0)
            inspected = json.loads(stdout.getvalue())
            self.assertFalse(inspected["activation_ready"])
            self.assertFalse(inspected["live_write_performed"])


class RuntimeAssetTests(unittest.TestCase):
    def test_native_at_service_uses_disjoint_t551m_channels(self):
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn('/opt/e5/e5-at -t "$1" "$2"', text)
        self.assertIn("nr2 by default, nr6/nr7", text)
        self.assertNotIn("nx-mm-at", text)
        self.assertNotIn("/opt/mu300", text)
        self.assertNotIn("mu300-at", text)
        self.assertNotIn("unisoc-cpd", text)
        service = AT_SERVICE.read_text(encoding="utf-8")
        self.assertIn("MM owns nr1", service)
        self.assertIn("for channel in 2 6 7", service)

    def test_probe_is_read_only_and_has_no_at_or_control_operations(self):
        text = PROBE.read_text(encoding="utf-8").lower()
        for forbidden in (
            "insmod",
            "rmmod",
            "modprobe",
            "ifup",
            "ifdown",
            "reboot",
            "poweroff",
            "uci set",
            "uci delete",
            "uci commit",
            "/usr/libexec/unisoc-modem/at",
            "/dev/stty_nr1",
        ):
            self.assertNotIn(forbidden, text)
        self.assertNotIn("mmcli -", text)
        self.assertNotRegex(text, r">\s*(?:/(?!dev/null)|[a-z0-9_.-]+)")
        self.assertIn("hardware_verified=0", text)
        self.assertIn("activation_blocked", text)
        self.assertIn("current_network_healthy", text)
        self.assertIn("at_owner_pids", text)
        self.assertNotIn("mu300_atd_pid", text)

    def test_shell_assets_parse_when_posix_shell_is_available(self):
        shell = shell_binary()
        if shell is None:
            self.skipTest("no POSIX shell available")
        for path in (PROBE, HELPER):
            with self.subTest(path=path.name):
                result = subprocess.run(
                    [shell, "-n", path.name],
                    capture_output=True,
                    text=True,
                    cwd=path.parent,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_probe_runs_against_an_empty_offline_root_without_writes(self):
        shell = shell_binary()
        if shell is None:
            self.skipTest("no POSIX shell available")
        with tempfile.TemporaryDirectory(prefix="probe-", dir=HERE) as name:
            root = Path(name)
            before = sorted((path.relative_to(root).as_posix(), path.stat().st_mtime_ns)
                            for path in root.rglob("*"))
            env = dict(os.environ, NX_MODEM_ALIGN_ROOT=root.as_posix())
            result = subprocess.run(
                [shell, PROBE.name],
                capture_output=True,
                text=True,
                env=env,
                cwd=HERE,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("schema=nx302j-modem-align-probe/v1", result.stdout)
            self.assertIn("probe_result=ok", result.stdout)
            self.assertIn("activation_blocked=0", result.stdout)
            after = sorted((path.relative_to(root).as_posix(), path.stat().st_mtime_ns)
                           for path in root.rglob("*"))
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
