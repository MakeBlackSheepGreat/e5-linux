from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import boot_acceptance as ba  # noqa: E402


def status_linux() -> dict:
    return {
        "ok": 1,
        "helper_schema": "nx302j-boot-helper-v1",
        "profile": "nx302j",
        "capabilities": {
            "default_openwrt": True,
            "android_switch": True,
            "android_once_handoff": True,
            "android_once_automatic_return": False,
            "rearm": True,
            "auto_default": True,
            "reboot_scheduling": False,
            "linux_success_marking": False,
        },
        "default": "openwrt",
        "default_intent": "linux",
        "next_boot": "openwrt",
        "control_hex": ba.LINUX_TRIAL_HEX,
        "warning": "none",
        "linux_slot": "a",
        "android_slot": "b",
        "linux_successful": False,
        "android_b_preserved": True,
        "bounded_trial_required": True,
        "pending_android_once": False,
        "automatic_return": False,
        "return_contract": "not_applicable",
        "reboot_required": False,
        "reboot_scheduled": False,
    }


def status_android_once() -> dict:
    value = status_linux()
    value.update(
        {
            "next_boot": "android",
            "control_hex": ba.ANDROID_TEMPLATE_HEX,
            "pending_android_once": True,
            "return_contract": "android_handoff_required",
            "reboot_required": True,
        }
    )
    return value


def snapshot_openwrt(
    boot_id: str = "26b05348-7e51-49d7-9f9a-f196e75a1a30",
    *,
    android_once: bool = False,
) -> dict:
    status = status_android_once() if android_once else status_linux()
    deployed = {
        path: {"kind": kind, "value": expected}
        for path, (kind, expected) in ba.EXPECTED_DEPLOYED_FILES.items()
    }
    runtime = {
        "/run/stay": "FILE",
        "/run/.trial-guard": "DIR",
        "/run/.trial-guard/run": "FILE",
        "/run/.trial-guard/ready": "FILE",
        "/run/.trial-guard/health-ok": "MISSING",
        "/run/.trial-guard/boot-id": "MISSING",
        "/run/.trial-guard/cancelled": "MISSING",
        "/run/.trial-guard/deadline": "MISSING",
        "/run/.trial-guard/healthy": "MISSING",
        "/run/e5linux/android-once": "FILE" if android_once else "MISSING",
        "/etc/e5linux/android-once": "FILE" if android_once else "MISSING",
        "/run/openwrt-boot-manual": "FILE",
    }
    return {
        "reachable": True,
        "error": None,
        "uname": "Linux nx302j 6.18.54-nx302j-lts3 #1 SMP PREEMPT aarch64 GNU/Linux",
        "boot_id": boot_id,
        "uptime_seconds": 1234.5,
        "cmdline": (
            "earlycon=sprd_serial console=ttyS1,115200n8 rdinit=/init "
            "clk_ignore_unused pd_ignore_unused regulator_ignore_unused fw_devlink=permissive"
        ),
        "openwrt_release": "DISTRIB_ID='OpenWrt'\nDISTRIB_RELEASE='25.12.5'",
        "ubus_list": "nxboot",
        "ubus_nxboot": copy.deepcopy(status),
        "helper_status": copy.deepcopy(status),
        "intent": "linux",
        "slot_file": "a",
        "misc_dev": "/dev/sda3",
        "misc_link": "/dev/sda3",
        "boot_a_link": "/dev/sda39",
        "boot_b_link": "/dev/sda40",
        "control_page_sha256": "0" * 64,
        "control_hex": ba.ANDROID_TEMPLATE_HEX if android_once else ba.LINUX_TRIAL_HEX,
        "boot_a_prefix48_sha256": ba.EXPECTED_BOOT_A_PREFIX48_SHA256,
        "boot_b_prefix48_sha256": ba.EXPECTED_BOOT_B_PREFIX48_SHA256,
        "files": deployed,
        "runtime": runtime,
        "trial_guard_run": (
            "#!/bin/sh\necho $$ > .trial-guard/ready\n"
            ".trial-guard/busybox sleep 180\n"
            ".trial-guard/busybox sync\n"
            ".trial-guard/busybox reboot -f"
        ),
        "health_marker": "sed: /run/.trial-guard/health-ok: No such file or directory",
        "guard_boot_id": "sed: /run/.trial-guard/boot-id: No such file or directory",
        "once_marker": (
            "destination=android\npersistent_default=linux\nautomatic_return=false"
            if android_once
            else "MISSING"
        ),
        "persistent_once_marker": (
            "destination=android\npersistent_default=linux\n"
            "automatic_return=agent\nrequest_id=request-0001"
            if android_once
            else "MISSING"
        ),
        "guard_cancelled": "sed: /run/.trial-guard/cancelled: No such file or directory",
        "guard_healthy": "sed: /run/.trial-guard/healthy: No such file or directory",
        "guard_processes": [],
        "handoff_sync_processes": ["123 /bin/sh /usr/libexec/nx-boot-compat/nx-handoff-sync"],
        "ipv4": "inet 192.168.77.1/24 br-lan",
        "iw_dev": "Interface wlan0\n type AP",
        "udc_state": "configured",
        "console_tty": "ttyS1",
        "reboot_path": "/sbin/reboot",
    }


def inventory() -> dict:
    return {
        "Elevated": False,
        "BromDevices": [],
        "SpdProcesses": [],
        "SerialPorts": ["COM3", "COM9"],
        "SerialDevices": [
            {
                "Name": "蓝牙链接上的标准串行 (COM3)",
                "DeviceID": r"BTHENUM\LOCAL",
                "Status": "OK",
            },
            {
                "Name": "USB 串行设备 (COM9)",
                "DeviceID": r"USB\VID_0525&PID_A4A1&MI_02\INSTANCE",
                "Status": "OK",
            },
        ],
        "Network": [
            {
                "InterfaceAlias": "以太网 2",
                "IPAddress": "192.168.77.200",
                "AdapterStatus": "Up",
                "Description": "UsbNcm Host Device",
            },
            {
                "InterfaceAlias": "以太网",
                "IPAddress": "192.168.6.88",
                "AdapterStatus": "Up",
                "Description": "Realtek Gaming 2.5GbE Family Controller",
            },
            {
                "InterfaceAlias": "WLAN",
                "IPAddress": "192.168.77.227",
                "AdapterStatus": "Up",
                "Description": "Intel(R) Wi-Fi 6E AX211 160MHz",
            },
        ],
    }


class FakeInspectBackend:
    def __init__(self, snapshot: dict | None = None, *, wifi_ok: bool = True) -> None:
        self.snapshot = snapshot or snapshot_openwrt()
        self.wifi_ok = wifi_ok
        self.calls: list[str] = []

    def host_inventory(self) -> dict:
        self.calls.append("host_inventory")
        return inventory()

    def remote_full(self, *, timeout: float = 75) -> dict:
        self.calls.append("remote_full")
        return copy.deepcopy(self.snapshot)

    def remote_light(self, *, timeout: float = 15) -> dict:
        self.calls.append("remote_light")
        return copy.deepcopy(self.snapshot)

    def query_helper_status(self) -> dict:
        self.calls.append("query_helper_status")
        return {
            "returncode": 0,
            "payload": copy.deepcopy(self.snapshot.get("helper_status")),
            "stdout": json.dumps(self.snapshot.get("helper_status")),
            "stderr": "",
        }

    def probe_wifi(self, source_ip: str) -> dict:
        self.calls.append(f"probe_wifi:{source_ip}")
        return {
            "ok": self.wifi_ok,
            "source_ip": source_ip,
            "device_ip": "192.168.77.1",
            "boot_id": self.snapshot.get("boot_id") if self.wifi_ok else None,
            "returncode": 0 if self.wifi_ok else 255,
            "stdout": "",
            "stderr": "",
        }

    def send_reboot(self) -> dict:
        raise AssertionError("inspect must never reboot")

    def run_remote_helper(self, action: str) -> dict:
        raise AssertionError("inspect must never call a helper action")


class FakeArmBackend:
    def __init__(self, initial: dict, *, mutate: bool = True) -> None:
        self.initial = initial
        self.mutate = mutate
        self.phase = "before"
        self.helper_calls: list[str] = []
        self.reboot_calls = 0

    def remote_full(self, *, timeout: float = 75) -> dict:
        if self.phase == "after":
            return snapshot_openwrt(android_once=True)
        return copy.deepcopy(self.initial)

    def run_remote_helper(self, action: str) -> dict:
        self.helper_calls.append(action)
        if self.mutate:
            self.phase = "after"
        return {"returncode": 0, "stdout": "{\"ok\":1}", "stderr": ""}

    def send_reboot(self) -> dict:
        self.reboot_calls += 1
        return {"attempted": True, "returncode": 0, "stdout": "", "stderr": ""}

    def adb_list(self, *, timeout: float = 8) -> list:
        return []

    def adb_stop(self) -> None:
        pass


class FakeRebootBackend:
    def __init__(
        self,
        before: dict,
        *,
        mode: str = "pass",
        backup_wifi_ok: bool = True,
        backup_boot_id: str | None = None,
    ) -> None:
        self.before = copy.deepcopy(before)
        self.after = snapshot_openwrt("11111111-2222-3333-4444-555555555555")
        self.mode = mode
        self.backup_wifi_ok = backup_wifi_ok
        self.backup_boot_id = backup_boot_id or self.before["boot_id"]
        self.now = 0.0
        self.rebooted = False
        self.reboot_calls = 0
        self.helper_calls: list[str] = []
        self.probe_calls: list[str] = []
        self.remote_full_calls = 0
        self.remote_light_calls = 0
        self.wifi_snapshot_calls = 0
        self.adb_list_calls = 0
        self.adb_snapshot_calls = 0
        self.adb_stop_calls = 0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def host_inventory(self) -> dict:
        return inventory()

    def remote_full(self, *, timeout: float = 75) -> dict:
        self.remote_full_calls += 1
        if self.mode == "state_changes":
            if self.remote_full_calls == 1:
                return copy.deepcopy(self.before)
            changed = copy.deepcopy(self.before)
            changed["boot_id"] = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            return changed
        if not self.rebooted:
            return copy.deepcopy(self.before)
        if self.mode == "pass":
            return copy.deepcopy(self.after)
        if self.mode == "wifi_pass":
            return copy.deepcopy(self.before)
        if self.mode == "android_auto_return":
            if self.adb_stop_calls:
                return copy.deepcopy(self.after)
            return ba.unreachable_snapshot("primary down during Android")
        return ba.unreachable_snapshot("primary down")

    def remote_light(self, *, timeout: float = 15) -> dict:
        self.remote_light_calls += 1
        if not self.rebooted:
            return copy.deepcopy(self.before)
        if self.mode in ("pass", "unexpected_openwrt"):
            light = copy.deepcopy(self.after)
            return light
        if self.mode == "android_auto_return" and self.adb_stop_calls:
            return copy.deepcopy(self.after)
        return ba.unreachable_snapshot("primary down during reboot")

    def wifi_snapshot(self, source_ip: str, *, timeout: float = 60) -> dict:
        self.wifi_snapshot_calls += 1
        if self.mode == "wifi_pass" and self.rebooted:
            result = copy.deepcopy(self.after)
            result["observed_via"] = "wifi_backup"
            return result
        return ba.unreachable_snapshot("wifi backup down")

    def probe_wifi(self, source_ip: str) -> dict:
        self.probe_calls.append(source_ip)
        return {
            "ok": self.backup_wifi_ok,
            "source_ip": source_ip,
            "device_ip": "192.168.77.1",
            "boot_id": self.backup_boot_id if self.backup_wifi_ok else None,
            "returncode": 0 if self.backup_wifi_ok else 255,
            "stdout": "",
            "stderr": "",
        }

    def probe_serial(self, port: str) -> dict:
        self.probe_calls.append(port)
        return {"ok": True, "port": port, "boot_id": self.before["boot_id"], "error": None}

    def send_reboot(self) -> dict:
        self.reboot_calls += 1
        self.rebooted = True
        return {
            "attempted": True,
            "returncode": 255,
            "stdout": "",
            "stderr": "connection closed after reboot",
        }

    def run_remote_helper(self, action: str) -> dict:
        self.helper_calls.append(action)
        raise AssertionError("reboot command must not call arm helper")

    def adb_list(self, *, timeout: float = 8) -> list:
        self.adb_list_calls += 1
        if self.mode in ("android_pass", "android_auto_return") and self.rebooted:
            return [{"serial": "NXADB001", "state": "device", "detail": "NXADB001 device"}]
        return []

    def adb_snapshot(self, serial: str, *, timeout: float = 12) -> dict:
        self.adb_snapshot_calls += 1
        return {
            "serial": serial,
            "available": True,
            "slot_suffix": "_b",
            "model": "NX302J",
            "build": "MyOS13.0.21_NX302J_UNI",
            "boot_id": "99999999-8888-7777-6666-555555555555",
            "boot_completed": "1",
            "control_hex": ba.ANDROID_CONSUMED_HEX,
            "control_error": None,
            "return_agent": {
                "installed": True,
                "version": "1.0.0",
                "consumed_request_id": "request-0001",
                "last_result": "rearm_linux_a",
            },
        }

    def adb_stop(self) -> None:
        self.adb_stop_calls += 1


class ControlContractTests(unittest.TestCase):
    def test_decode_linux_trial(self) -> None:
        value = ba.decode_control(ba.LINUX_TRIAL_HEX)
        self.assertIsNotNone(value)
        assert value is not None
        self.assertTrue(value["crc_ok"])
        self.assertEqual(value["suffix"], "_a")
        self.assertFalse(value["a"]["successful"])
        self.assertEqual(value["a"]["tries"], 2)
        self.assertEqual(value["b"]["tries"], 1)
        self.assertGreater(value["a"]["priority"], value["b"]["priority"])

    def test_decode_android_template(self) -> None:
        value = ba.decode_control(ba.ANDROID_TEMPLATE_HEX)
        assert value is not None
        self.assertTrue(value["crc_ok"])
        self.assertEqual(value["suffix"], "_b")
        self.assertFalse(value["a"]["successful"])
        self.assertTrue(value["b"]["successful"])
        self.assertGreater(value["b"]["priority"], value["a"]["priority"])

    def test_tampered_crc_is_rejected_by_contract(self) -> None:
        value = ba.decode_control(ba.LINUX_TRIAL_HEX[:-8] + "00000000")
        assert value is not None
        self.assertFalse(value["crc_ok"])

    def test_remote_marker_parser_accepts_lowercase_names(self) -> None:
        parsed = ba.parse_remote_sections("\n@@boot_id@@\nabc\n@@uname@@\nLinux\n")
        self.assertEqual(parsed["boot_id"], "abc")
        self.assertEqual(parsed["uname"], "Linux")


class EvaluationTests(unittest.TestCase):
    def test_live_style_fixture_is_clean_default_openwrt_precheck(self) -> None:
        snap = snapshot_openwrt()
        evaluation = ba.evaluate_openwrt_ready(snap)
        self.assertTrue(evaluation["ok"], evaluation["reasons"])
        self.assertTrue(evaluation["ready_for_reboot"])
        self.assertTrue(evaluation["reviewed_files"]["ok"])

    def test_linux_success_claim_blocks(self) -> None:
        snap = snapshot_openwrt()
        snap["ubus_nxboot"]["linux_successful"] = True
        snap["helper_status"]["linux_successful"] = True
        evaluation = ba.evaluate_openwrt_ready(snap)
        self.assertFalse(evaluation["ok"])
        self.assertTrue(any("linux_successful" in x for x in evaluation["reasons"]))

    def test_independent_page_mismatch_blocks(self) -> None:
        snap = snapshot_openwrt()
        snap["control_hex"] = ba.ANDROID_TEMPLATE_HEX
        evaluation = ba.evaluate_openwrt_ready(snap)
        self.assertFalse(evaluation["ok"])
        self.assertTrue(any("independent misc read" in x for x in evaluation["reasons"]))
        self.assertTrue(any("Linux trial template" in x for x in evaluation["reasons"]))

    def test_boot_b_hash_change_blocks(self) -> None:
        snap = snapshot_openwrt()
        snap["boot_b_prefix48_sha256"] = "f" * 64
        evaluation = ba.evaluate_openwrt_ready(snap)
        self.assertFalse(evaluation["ok"])
        self.assertTrue(any("boot_b" in x for x in evaluation["reasons"]))

    def test_reviewed_file_hash_drift_blocks(self) -> None:
        snap = snapshot_openwrt()
        snap["files"][ba.HELPER_PATH]["value"] = "0" * 64
        evaluation = ba.evaluate_openwrt_ready(snap)
        self.assertFalse(evaluation["ok"])
        self.assertTrue(any("reviewed hashes" in x for x in evaluation["reasons"]))

    def test_trial_image_cmdline_blocks_default_arm(self) -> None:
        snap = snapshot_openwrt()
        snap["cmdline"] += " e5.openwrt=1"
        evaluation = ba.evaluate_openwrt_ready(snap)
        self.assertFalse(evaluation["ok"])
        self.assertTrue(any("trial image" in x for x in evaluation["reasons"]))

    def test_android_once_armed_fixture(self) -> None:
        snap = snapshot_openwrt(android_once=True)
        evaluation = ba.evaluate_android_once_armed(snap)
        self.assertTrue(evaluation["ok"], evaluation["reasons"])
        self.assertTrue(evaluation["armed"])
        self.assertFalse(evaluation["status"]["automatic_return"])
        self.assertEqual(
            evaluation["status"]["return_contract"], "android_handoff_required"
        )

    def test_android_once_requires_tmpfs_marker_and_linux_intent(self) -> None:
        snap = snapshot_openwrt(android_once=True)
        snap["runtime"]["/run/e5linux/android-once"] = "MISSING"
        snap["intent"] = "android"
        evaluation = ba.evaluate_android_once_armed(snap)
        self.assertFalse(evaluation["ok"])
        joined = " ".join(evaluation["reasons"])
        self.assertIn("marker", joined)
        self.assertIn("persistent intent", joined)

    def test_android_once_requires_persistent_return_request(self) -> None:
        snap = snapshot_openwrt(android_once=True)
        snap["persistent_once_marker"] = "MISSING"
        evaluation = ba.evaluate_android_once_armed(snap)
        self.assertFalse(evaluation["ok"])
        self.assertTrue(
            any("persistent android-once" in reason for reason in evaluation["reasons"])
        )

    def test_post_openwrt_requires_new_boot_id(self) -> None:
        old = "26b05348-7e51-49d7-9f9a-f196e75a1a30"
        new = "11111111-2222-3333-4444-555555555555"
        snap = snapshot_openwrt(new)
        self.assertTrue(ba.evaluate_openwrt_post(snap, old)["ok"])
        self.assertFalse(ba.evaluate_openwrt_post(snap, new)["ok"])

        snap["persistent_once_marker"] = (
            "destination=android\npersistent_default=linux\n"
            "automatic_return=agent\nrequest_id=request-0001"
        )
        evaluation = ba.evaluate_openwrt_post(snap, old)
        self.assertFalse(evaluation["ok"])
        self.assertFalse(evaluation["persistent_android_once_cleared"])

    def test_guard_assessment_does_not_mislabel_old_script(self) -> None:
        snap = snapshot_openwrt()
        guard = ba.assess_guard(snap)
        self.assertTrue(guard["run_present"])
        self.assertFalse(guard["run_has_health_gate"])
        self.assertFalse(guard["ready_for_automatic_health_gated_fallback"])

    def test_guard_assessment_requires_live_boot_scoped_health(self) -> None:
        snap = snapshot_openwrt()
        snap["runtime"]["/run/.trial-guard/health-ok"] = "FILE"
        snap["trial_guard_run"] = (
            ".trial-guard/busybox sleep 180\n"
            ".trial-guard/busybox sh -c 'cat .trial-guard/boot-id'\n"
            "if [ -f .trial-guard/health-ok ]; then "
            "grep NX302J_SCREEN_RECOVERY_HEALTH_OK_V1; else reboot -f; fi"
        )
        snap["health_marker"] = (
            f"NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot={snap['boot_id']}"
        )
        snap["guard_processes"] = ["123 .trial-guard/busybox sleep 180"]
        guard = ba.assess_guard(snap)
        self.assertTrue(guard["ready_for_automatic_health_gated_fallback"])

    def test_new_guard_requires_matching_boot_id_and_fallback_code(self) -> None:
        snap = snapshot_openwrt()
        snap["runtime"]["/run/.trial-guard/health-ok"] = "FILE"
        snap["runtime"]["/run/.trial-guard/boot-id"] = "FILE"
        snap["trial_guard_run"] = (
            "#!/bin/sh\n# NX302J_HEALTH_GUARD_V2\n"
            "# health-ok must equal NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot=<boot-id>\n"
            "# /run/stay alone is insufficient; boot-id must match the current kernel\n"
            "# timeout path verifies misc, writes Android B, then reboot -f\n"
        )
        snap["health_marker"] = (
            f"NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot={snap['boot_id']}"
        )
        snap["guard_boot_id"] = snap["boot_id"]
        snap["guard_processes"] = ["123 /bin/sh /usr/libexec/nx-boot-compat/nx-trial-guard"]
        guard = ba.assess_guard(snap)
        self.assertTrue(guard["new_guard"])
        self.assertTrue(guard["guard_boot_id_matches"])
        self.assertTrue(guard["ready_for_automatic_health_gated_fallback"])

        snap["guard_boot_id"] = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        guard = ba.assess_guard(snap)
        self.assertFalse(guard["guard_boot_id_matches"])
        self.assertFalse(guard["ready_for_automatic_health_gated_fallback"])


class InspectCommandTests(unittest.TestCase):
    def test_default_inspect_is_read_only_and_never_reboots(self) -> None:
        backend = FakeInspectBackend()
        output = io.StringIO()
        code = ba.main(["inspect", "--json"], backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report["dry_run"])
        self.assertFalse(report["state_changes_attempted"])
        self.assertEqual(
            report["verdict"], "DEFAULT_OPENWRT_PRECHECK_OK_NOT_YET_CROSS_REBOOT"
        )
        self.assertTrue(report["default_openwrt"]["ok"])
        self.assertFalse(report["android_once"]["armed"])
        self.assertTrue(report["backup_management"]["wifi"]["probe"]["ok"])
        self.assertTrue(report["backup_management"]["wifi"]["probe"]["matches_primary_boot"])
        self.assertNotIn("send_reboot", backend.calls)

    def test_no_arguments_defaults_to_inspect(self) -> None:
        backend = FakeInspectBackend()
        output = io.StringIO()
        code = ba.main(["--json"], backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["mode"], "inspect")
        self.assertFalse(report["state_changes_attempted"])

    def test_inspect_android_once_fixture_reports_armed_only(self) -> None:
        backend = FakeInspectBackend(snapshot_openwrt(android_once=True))
        output = io.StringIO()
        code = ba.main(["inspect", "--json"], backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["verdict"], "ANDROID_ONCE_ARMED_WAITING_FOR_REBOOT")
        self.assertTrue(report["android_once"]["armed"])

    def test_inspect_adb_only_branch_uses_read_only_probe_and_stops_server(self) -> None:
        backend = FakeInspectBackend(ba.unreachable_snapshot("primary down"))
        backend.adb_list = lambda timeout=8: [
            {"serial": "NXADB001", "state": "device", "detail": "NXADB001 device"}
        ]
        backend.adb_snapshot = lambda serial, timeout=12: {
            "serial": serial,
            "available": True,
            "slot_suffix": "_b",
            "model": "NX302J",
            "build": "MyOS13.0.21_NX302J_UNI",
            "boot_id": "99999999-8888-7777-6666-555555555555",
            "control_hex": ba.ANDROID_CONSUMED_HEX,
            "control_error": None,
        }
        backend.adb_stop = lambda: backend.calls.append("adb_stop")
        output = io.StringIO()
        code = ba.main(["inspect", "--json"], backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["verdict"], "ANDROID_B_OBSERVED_NO_AUTOMATIC_RETURN")
        self.assertIn("adb_stop", backend.calls)
        self.assertNotIn("send_reboot", backend.calls)

    def test_inspect_adb_branch_reports_installed_return_agent(self) -> None:
        backend = FakeInspectBackend(ba.unreachable_snapshot("primary down"))
        backend.adb_list = lambda timeout=8: [
            {"serial": "NXADB001", "state": "device", "detail": "NXADB001 device"}
        ]
        backend.adb_snapshot = lambda serial, timeout=12: {
            "serial": serial,
            "available": True,
            "slot_suffix": "_b",
            "model": "NX302J",
            "build": "MyOS13.0.21_NX302J_UNI",
            "boot_id": "99999999-8888-7777-6666-555555555555",
            "boot_completed": "1",
            "control_hex": ba.ANDROID_TEMPLATE_HEX,
            "control_error": None,
            "return_agent": {
                "installed": True,
                "version": "1.0.0",
                "consumed_request_id": None,
                "last_result": None,
            },
        }
        backend.adb_stop = lambda: backend.calls.append("adb_stop")
        output = io.StringIO()
        code = ba.main(["inspect", "--json"], backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["verdict"], "ANDROID_B_RETURN_AGENT_INSTALLED")
        self.assertTrue(report["android_postboot"]["return_agent"]["installed"])


class ArmSafetyTests(unittest.TestCase):
    def test_arm_defaults_to_dry_run_without_helper_call(self) -> None:
        backend = FakeArmBackend(snapshot_openwrt())
        output = io.StringIO()
        code = ba.main(["arm", "android-once", "--json"], backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["result"], "DRY_RUN_NO_HELPER_CALLED")
        self.assertEqual(backend.helper_calls, [])
        self.assertEqual(backend.reboot_calls, 0)

    def test_arm_execute_requires_exact_confirmation(self) -> None:
        for token in (None, "yes", ba.REBOOT_CONFIRMATION, ba.ARM_CONFIRMATION.lower()):
            backend = FakeArmBackend(snapshot_openwrt())
            output = io.StringIO()
            args = ["arm", "android-once", "--execute-arm", "--json"]
            if token is not None:
                args += ["--confirm-arm", token]
            code = ba.main(args, backend=backend, out=output)
            self.assertEqual(code, 2)
            report = json.loads(output.getvalue())
            self.assertEqual(report["result"], "REFUSED_SAFETY_GATE")
            self.assertEqual(backend.helper_calls, [])

    def test_arm_android_once_only_calls_fixed_helper_and_verifies(self) -> None:
        backend = FakeArmBackend(snapshot_openwrt())
        output = io.StringIO()
        code = ba.main(
            [
                "arm",
                "android-once",
                "--execute-arm",
                "--confirm-arm",
                ba.ARM_CONFIRMATION,
                "--json",
            ],
            backend=backend,
            out=output,
        )
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "VERIFIED")
        self.assertTrue(report["verification"]["armed"])
        self.assertEqual(backend.helper_calls, ["android-once"])
        self.assertEqual(backend.reboot_calls, 0)

    def test_arm_refuses_unreviewed_helper_before_call(self) -> None:
        snap = snapshot_openwrt()
        snap["files"][ba.HELPER_PATH]["value"] = "1" * 64
        backend = FakeArmBackend(snap)
        output = io.StringIO()
        code = ba.main(
            [
                "arm",
                "android-once",
                "--execute-arm",
                "--confirm-arm",
                ba.ARM_CONFIRMATION,
                "--json",
            ],
            backend=backend,
            out=output,
        )
        self.assertEqual(code, 2)
        self.assertEqual(backend.helper_calls, [])

    def test_arm_android_once_refuses_clean_state_requirement(self) -> None:
        snap = snapshot_openwrt()
        snap["control_hex"] = ba.LINUX_CONSUMED_HEX
        snap["ubus_nxboot"]["control_hex"] = ba.LINUX_CONSUMED_HEX
        snap["helper_status"]["control_hex"] = ba.LINUX_CONSUMED_HEX
        backend = FakeArmBackend(snap)
        output = io.StringIO()
        code = ba.main(
            [
                "arm",
                "android-once",
                "--execute-arm",
                "--confirm-arm",
                ba.ARM_CONFIRMATION,
                "--json",
            ],
            backend=backend,
            out=output,
        )
        self.assertEqual(code, 3)
        self.assertEqual(backend.helper_calls, [])


class RebootSafetyTests(unittest.TestCase):
    def _args(
        self,
        target: str = "default-openwrt",
        *,
        execute: bool = True,
        token: str | None = ba.REBOOT_CONFIRMATION,
        backup: str | None = "wifi",
        observe: int = 30,
    ) -> list[str]:
        args = ["reboot", target]
        if execute:
            args.append("--execute-reboot")
        if token is not None:
            args += ["--high-risk-confirm", token]
        if backup is not None:
            args += ["--backup-management", backup]
        args += ["--max-observe-seconds", str(observe), "--poll-interval", "5", "--json"]
        return args

    def test_reboot_defaults_to_dry_run_and_sends_nothing(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt())
        output = io.StringIO()
        code = ba.main(self._args(execute=False), backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["result"], "DRY_RUN_NO_COMMAND_SENT")
        self.assertEqual(backend.reboot_calls, 0)
        self.assertEqual(backend.probe_calls, [])

    def test_reboot_requires_exact_high_risk_token(self) -> None:
        for token in (None, "yes", ba.ARM_CONFIRMATION, ba.REBOOT_CONFIRMATION.lower()):
            backend = FakeRebootBackend(snapshot_openwrt())
            output = io.StringIO()
            code = ba.main(self._args(token=token), backend=backend, out=output)
            self.assertEqual(code, 2)
            report = json.loads(output.getvalue())
            self.assertEqual(report["result"], "REFUSED_SAFETY_GATE")
            self.assertEqual(backend.reboot_calls, 0)

    def test_reboot_requires_wifi_or_serial_backup_management(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt())
        output = io.StringIO()
        code = ba.main(self._args(backup=None), backend=backend, out=output)
        self.assertEqual(code, 2)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "REFUSED_SAFETY_GATE")
        self.assertEqual(backend.reboot_calls, 0)

    def test_reboot_refuses_failed_backup_probe(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt(), backup_wifi_ok=False)
        output = io.StringIO()
        code = ba.main(self._args(), backend=backend, out=output)
        self.assertEqual(code, 2)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "REFUSED_BACKUP_MANAGEMENT_NOT_PROVEN")
        self.assertEqual(backend.reboot_calls, 0)

    def test_reboot_refuses_backup_boot_id_mismatch(self) -> None:
        backend = FakeRebootBackend(
            snapshot_openwrt(),
            backup_boot_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        )
        output = io.StringIO()
        code = ba.main(self._args(), backend=backend, out=output)
        self.assertEqual(code, 2)
        report = json.loads(output.getvalue())
        self.assertFalse(report["backup_probe"]["matches_primary_boot"])
        self.assertEqual(backend.reboot_calls, 0)

    def test_reboot_refuses_bad_precondition(self) -> None:
        snap = snapshot_openwrt()
        snap["control_hex"] = ba.ANDROID_TEMPLATE_HEX
        backend = FakeRebootBackend(snap)
        output = io.StringIO()
        code = ba.main(self._args(), backend=backend, out=output)
        self.assertEqual(code, 3)
        self.assertEqual(backend.reboot_calls, 0)
        self.assertEqual(backend.probe_calls, [])

    def test_reboot_refuses_state_changed_during_preflight(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt(), mode="state_changes")
        output = io.StringIO()
        code = ba.main(self._args(), backend=backend, out=output)
        self.assertEqual(code, 3)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "REFUSED_STATE_CHANGED_DURING_PREFLIGHT")
        self.assertEqual(backend.reboot_calls, 0)

    def test_reboot_success_default_openwrt_is_single_shot_and_new_boot_id(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt())
        output = io.StringIO()
        code = ba.main(self._args(), backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "PASS_DEFAULT_OPENWRT_CROSS_REBOOT")
        self.assertTrue(report["observation"]["ok"])
        self.assertTrue(report["observation"]["final"]["boot_id_changed"])
        self.assertTrue(report["observation"]["final"]["control_rearmed_to_trial"])
        self.assertEqual(backend.reboot_calls, 1)
        self.assertEqual(backend.helper_calls, [])
        self.assertEqual(backend.probe_calls, ["192.168.77.227"])
        self.assertEqual(backend.adb_list_calls, 0)
        self.assertLessEqual(
            report["observation"]["elapsed_seconds"], report["max_observe_seconds"]
        )

    def test_reboot_can_finish_observation_over_wifi_backup(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt(), mode="wifi_pass")
        output = io.StringIO()
        code = ba.main(self._args(), backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(
            report["result"],
            "PASS_DEFAULT_OPENWRT_CROSS_REBOOT_VIA_WIFI_BACKUP",
        )
        self.assertEqual(report["observation"]["final"]["observed_via"], "wifi_backup")
        self.assertGreaterEqual(backend.wifi_snapshot_calls, 1)
        self.assertEqual(backend.reboot_calls, 1)

    def test_default_openwrt_observation_does_not_probe_adb_and_times_out(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt(), mode="android_pass")
        output = io.StringIO()
        code = ba.main(self._args(observe=8), backend=backend, out=output)
        self.assertEqual(code, 4)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "INCONCLUSIVE_OBSERVATION_TIMEOUT")
        self.assertEqual(backend.reboot_calls, 1)
        self.assertEqual(backend.adb_list_calls, 0)

    def test_observation_is_bounded_when_device_never_returns(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt(), mode="timeout")
        output = io.StringIO()
        code = ba.main(self._args(observe=12), backend=backend, out=output)
        self.assertEqual(code, 4)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "INCONCLUSIVE_OBSERVATION_TIMEOUT")
        self.assertEqual(backend.reboot_calls, 1)
        self.assertLessEqual(report["observation"]["elapsed_seconds"], 12.05)
        self.assertEqual(sum(backend.sleeps), 12.0)
        self.assertFalse(report["observation"]["ok"])

    def test_observe_seconds_hard_cap_rejected_before_backend_use(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt())
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as caught:
                ba.main(self._args(observe=301), backend=backend, out=io.StringIO())
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(backend.reboot_calls, 0)
        self.assertIn("between 1 and 300", stderr.getvalue())

    def test_android_once_auto_return_uses_adb_and_verifies_new_openwrt_boot(self) -> None:
        backend = FakeRebootBackend(
            snapshot_openwrt(android_once=True),
            mode="android_auto_return",
        )
        output = io.StringIO()
        code = ba.main(self._args("android-once"), backend=backend, out=output)
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "PASS_ANDROID_ONCE_AUTO_RETURN")
        self.assertTrue(report["observation"]["android_boot_completed_seen"])
        self.assertTrue(report["observation"]["final"]["android_post"]["android_slot_b"])
        self.assertTrue(report["observation"]["final"]["return_agent"]["installed"])
        self.assertTrue(
            report["observation"]["final"]["persistent_android_once_cleared"]
        )
        self.assertGreaterEqual(backend.adb_list_calls, 1)
        self.assertGreaterEqual(backend.adb_snapshot_calls, 1)
        self.assertEqual(backend.adb_stop_calls, 1)
        self.assertEqual(backend.reboot_calls, 1)
        self.assertEqual(backend.helper_calls, [])

    def test_android_once_without_auto_return_times_out_after_android_boot(self) -> None:
        backend = FakeRebootBackend(
            snapshot_openwrt(android_once=True),
            mode="android_pass",
        )
        output = io.StringIO()
        code = ba.main(
            self._args("android-once", observe=12, backup="serial"),
            backend=backend,
            out=output,
        )
        self.assertEqual(code, 4)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "ANDROID_B_OBSERVED_NO_AUTOMATIC_RETURN")
        self.assertTrue(report["observation"]["android_boot_completed_seen"])
        self.assertEqual(backend.adb_stop_calls, 1)

    def test_android_once_unexpected_openwrt_boot_is_failure_without_adb(self) -> None:
        backend = FakeRebootBackend(
            snapshot_openwrt(android_once=True),
            mode="unexpected_openwrt",
        )
        output = io.StringIO()
        code = ba.main(self._args("android-once"), backend=backend, out=output)
        self.assertEqual(code, 5)
        report = json.loads(output.getvalue())
        self.assertEqual(report["result"], "UNEXPECTED_OPENWRT_BOOT_AFTER_ANDROID_ONCE")
        self.assertEqual(backend.adb_list_calls, 0)
        self.assertEqual(backend.reboot_calls, 1)

    def test_serial_backup_probe_is_accepted_when_requested(self) -> None:
        backend = FakeRebootBackend(snapshot_openwrt(), mode="timeout")
        output = io.StringIO()
        code = ba.main(self._args(backup="serial", observe=6), backend=backend, out=output)
        self.assertEqual(code, 4)
        self.assertIn("COM9", backend.probe_calls)
        self.assertEqual(backend.reboot_calls, 1)


class AndroidPostTests(unittest.TestCase):
    def _adb(self, control_hex: str) -> dict:
        return {
            "serial": "NXADB001",
            "available": True,
            "slot_suffix": "_b",
            "model": "NX302J",
            "build": "MyOS13.0.21_NX302J_UNI",
            "boot_id": "99999999-8888-7777-6666-555555555555",
            "control_hex": control_hex,
            "control_error": None,
        }

    def test_android_b_template_and_consumed_are_accepted(self) -> None:
        for page in (ba.ANDROID_TEMPLATE_HEX, ba.ANDROID_CONSUMED_HEX, ba.ANDROID_LEGACY_HEX):
            result = ba.evaluate_android_post(self._adb(page))
            self.assertTrue(result["ok"], result["reasons"])

    def test_android_wrong_slot_or_linux_page_is_rejected(self) -> None:
        value = self._adb(ba.LINUX_TRIAL_HEX)
        value["slot_suffix"] = "_a"
        result = ba.evaluate_android_post(value)
        self.assertFalse(result["ok"])
        self.assertTrue(any("slot_suffix" in x for x in result["reasons"]))
        self.assertTrue(any("control block" in x for x in result["reasons"]))

    def test_android_without_readable_control_page_is_not_claimed_pass(self) -> None:
        value = self._adb(ba.ANDROID_CONSUMED_HEX)
        value["control_hex"] = None
        value["control_error"] = "permission denied"
        result = ba.evaluate_android_post(value)
        self.assertFalse(result["ok"])
        self.assertTrue(any("control block" in x for x in result["reasons"]))


class RescueAndHostTests(unittest.TestCase):
    def test_wifi_discovery_excludes_usb_ncm(self) -> None:
        candidates = ba.discover_wifi_source_ips(inventory())
        self.assertEqual([item["ip"] for item in candidates], ["192.168.77.227"])

    def test_usb_serial_discovery_excludes_bluetooth(self) -> None:
        self.assertEqual(ba.discover_usb_serial_ports(inventory()), ["COM9"])

    def test_rescue_static_bundle_and_restore_page_match_current_local_files(self) -> None:
        rescue = ba.evaluate_rescue(inventory())
        self.assertTrue(rescue["static_toolchain_ok"])
        self.assertTrue(rescue["local_backup_ok"])
        self.assertTrue(rescue["restore_page"]["valid"])
        self.assertEqual(rescue["restore_page"]["control_hex"], ba.ANDROID_TEMPLATE_HEX)
        self.assertTrue(rescue["ready_for_rescue_checkonly"])
        self.assertFalse(rescue["ready_for_rescue_write"])
        self.assertFalse(rescue["brom_handshake_tested"])
        self.assertEqual(rescue["host"]["brom_device_count"], 0)

    def test_rescue_write_readiness_requires_elevation_but_handshake_stays_unproven(self) -> None:
        inv = inventory()
        inv["Elevated"] = True
        rescue = ba.evaluate_rescue(inv)
        self.assertTrue(rescue["ready_for_rescue_write"])
        self.assertFalse(rescue["brom_handshake_tested"])


class StaticPolicyTests(unittest.TestCase):
    def test_no_direct_misc_writer_or_permanent_success_command_in_source(self) -> None:
        source = (HERE / "boot_acceptance.py").read_text(encoding="utf-8")
        forbidden = [
            "of=/dev/block/by-name/misc",
            "of=\"$misc\"",
            "linux-success",
            "mark_linux_success",
            "permanent-linux",
            "fastboot flash",
            "write_part",
        ]
        for token in forbidden:
            self.assertNotIn(token, source)
        # misc appears only in read-only dd pipelines in the remote script.
        self.assertNotIn("dd if=\"${misc}\" of=", source)

    def test_reboot_remote_command_exists_only_in_guarded_backend_method(self) -> None:
        source = (HERE / "boot_acceptance.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('self._run_ssh("sync; reboot", timeout=15)'), 1)
        # No arm/helper path invokes the reboot backend method.
        self.assertNotIn('run_remote_helper("reboot', source)


class DeployedHelperReadOnlyTests(unittest.TestCase):
    def test_installed_helper_status_is_read_only_for_absent_and_unknown_intent(self) -> None:
        helper = HERE.parent / "boot-compat" / "root" / "usr" / "libexec" / "nx-boot-compat" / "nx-next-boot"
        self.assertTrue(helper.is_file())
        import os
        import shutil
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory(prefix="nx-boot-acceptance-") as temp:
            root = Path(temp)
            misc = root / "misc-page.bin"
            original = HERE.parents[3] / "backup" / "nx-c13v3-session6-1217" / "misc.bin"
            original_bytes = original.read_bytes()
            page = bytearray(original_bytes)
            page[0x800:0x820] = bytes.fromhex(ba.LINUX_TRIAL_HEX)
            misc.write_bytes(page)
            (root / "tmp").mkdir()
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text(
                "nx302j\n", encoding="ascii")
            (root / "etc/e5/linux-slot").write_text(
                "a\n", encoding="ascii")
            intent = root / "default-boot"
            runtime = root / "runtime"
            lock = root / "lock"
            manual = root / "manual"
            once = runtime / "android-once"
            base_env = os.environ.copy()
            for key in list(base_env):
                if key.startswith("NX_BOOT_"):
                    base_env.pop(key)
            base_env.update(
                {
                    "NX_BOOT_MISC": str(misc),
                    "NX_BOOT_CONF": str(intent),
                    "NX_BOOT_RUNTIME_DIR": str(runtime),
                    "NX_BOOT_LOCK": str(lock),
                    "NX_BOOT_MANUAL": str(manual),
                    "NX_BOOT_ONCE_MARKER": str(once),
                    "NX_BOOT_CMDLINE": str(root / "cmdline"),
                    "NX_BOOT_BOOTARGS": str(root / "bootargs"),
                    "NX_BOOT_FAILSAFE": str(root / "failsafe"),
                    "NX_BOOT_PROFILE_FILE": str(root / "etc/e5/device-profile"),
                    "NX_BOOT_SLOT_FILE": str(root / "etc/e5/linux-slot"),
                }
            )
            (root / "cmdline").write_text("console=ttyS1\n", encoding="ascii")
            shell = shutil.which("sh")
            if not shell:
                git_shell = Path(r"C:\Program Files\Git\usr\bin\sh.exe")
                if git_shell.is_file():
                    shell = str(git_shell)
                    git_usr_bin = str(git_shell.parent)
                    base_env["PATH"] = git_usr_bin + os.pathsep + base_env.get("PATH", "")
            if not shell:
                self.skipTest("POSIX shell unavailable")
            if shell.lower().endswith(".exe"):
                # Git for Windows MSYS converts inherited values like NX_BOOT_MISC
                # into C:/... paths before the POSIX script sees them.
                for key in list(base_env):
                    if key.startswith("NX_BOOT_"):
                        base_env[key] = "/tmp/nx-boot-acceptance-placeholder"
            script = r"""
root=$1
TMPDIR="$root/tmp" \
NX_BOOT_MISC="$root/misc-page.bin" \
NX_BOOT_CONF="$root/default-boot" \
NX_BOOT_RUNTIME_DIR="$root/runtime" \
NX_BOOT_LOCK="$root/lock" \
NX_BOOT_MANUAL="$root/manual" \
NX_BOOT_ONCE_MARKER="$root/runtime/android-once" \
NX_BOOT_CMDLINE="$root/cmdline" \
NX_BOOT_BOOTARGS="$root/bootargs" \
NX_BOOT_FAILSAFE="$root/failsafe" \
NX_BOOT_PROFILE_FILE="$root/etc/e5/device-profile" \
NX_BOOT_SLOT_FILE="$root/etc/e5/linux-slot" \
exec "$3" "$4" status --json
"""
            def posix_path(path: Path) -> str:
                absolute = path.resolve()
                return "/" + absolute.drive[0].lower() + "/" + "/".join(absolute.parts[1:])

            converted_root = posix_path(root)
            converted_helper = posix_path(helper)
            probe = subprocess.run(
                [shell, "-c", "command -v dd >/dev/null && command -v od >/dev/null"],
                env=base_env,
                capture_output=True,
                timeout=10,
            )
            if probe.returncode != 0:
                self.skipTest("POSIX dd/od unavailable")

            def run_status() -> subprocess.CompletedProcess:
                return subprocess.run(
                    [shell, "-c", script, "nx-status", converted_root, "unused", shell, converted_helper],
                    env=base_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )

            first = run_status()
            self.assertEqual(first.returncode, 0, first.stderr)
            first_json = json.loads(first.stdout)
            self.assertEqual(first_json["default_intent"], "android")
            self.assertEqual(first_json["next_boot"], "openwrt")
            self.assertEqual(first_json["control_hex"], ba.LINUX_TRIAL_HEX)
            self.assertFalse(first_json["linux_successful"])
            self.assertEqual(misc.read_bytes(), bytes(page))
            self.assertFalse(intent.exists())
            self.assertFalse(runtime.exists())
            self.assertFalse(lock.exists())
            self.assertFalse(manual.exists())
            self.assertFalse(once.exists())

            intent.write_text("unexpected\n", encoding="ascii")
            before_second = misc.read_bytes()
            second = run_status()
            self.assertEqual(second.returncode, 0, second.stderr)
            second_json = json.loads(second.stdout)
            self.assertEqual(second_json["default_intent"], "unknown")
            self.assertEqual(second_json["next_boot"], "openwrt")
            self.assertEqual(misc.read_bytes(), before_second)
            self.assertEqual(intent.read_text(encoding="ascii"), "unexpected\n")
            self.assertFalse(runtime.exists())
            self.assertFalse(lock.exists())
            self.assertFalse(manual.exists())


if __name__ == "__main__":
    unittest.main()
