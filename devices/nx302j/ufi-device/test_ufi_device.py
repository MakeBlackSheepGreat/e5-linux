from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import nx_ufi_device


HERE = Path(__file__).resolve().parent
UCODE_SOURCE = HERE / "ufi-device.uc"
HARNESS_SOURCE = HERE / "ucode_harness.cjs"
NODE = shutil.which("node")

LINUX_HEX = "5f61000042434142010200002f009e00000000000000000000000000fea6e768"
ANDROID_HEX = "5f62000042434142010200001e009f0000000000000000000000000039be0c19"


def write_file(root: Path, relative: str, content: str) -> None:
    path = root / relative.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def make_charge(**overrides):
    value = {
        "ok": True,
        "supported": True,
        "available": True,
        "capacity": 93,
        "current_ma": 123.456,
        "status": "Not charging",
        "online": True,
        "enabled": True,
        "start": 70,
        "stop": 80,
        "power_on": True,
        "full_once": False,
        "paused": False,
        "stopped": True,
        "reason": "limit",
        "pending": False,
        "nx_gate": True,
        "charge_type": "N/A",
    }
    value.update(overrides)
    return value


def make_e5_charge(**overrides):
    common = make_charge()
    value = {
        key: common[key]
        for key in (
            "ok", "available", "capacity", "current_ma", "status", "online",
            "enabled", "start", "stop", "power_on", "full_once", "stopped",
        )
    }
    value.update(overrides)
    return value


def make_usb(**overrides):
    value = {
        "ok": 1,
        "role": "device",
        "usb_link": {
            "state": "connected",
            "links": [{"mbps": 480, "speed": "high-speed"}],
        },
        "policy": "auto",
        "role_auto": 0,
        "host_supported": 0,
        "force_role_supported": 0,
        "role_override": "",
        "role_backend": "pmic-usb-role-policy",
        "role_control": "/sys/bus/platform/devices/pmic-typec/usb_role_policy",
        "role_probe_error": "",
        "role_contract": {
            "version": 1,
            "backend": "pmic-usb-role-policy",
            "control": "/sys/bus/platform/devices/pmic-typec/usb_role_policy",
            "control_real": "/sys/devices/platform/pmic-typec/usb_role_policy",
            "status": "/sys/bus/platform/devices/pmic-typec/usb_role",
            "supported": ["auto", "device"],
            "roles": {"auto": 1, "device": 1, "host": 0},
            "boot_auto": 0,
            "ncm_priority": 1,
            "readback": 1,
            "rollback": 1,
            "error": "",
        },
        "role_supported": ["auto", "device"],
        "role_target": "",
        "role_pending": 0,
        "role_error": 0,
        "net_mode": "ncm",
        "net_scope": "permanent",
        "net_auto": 0,
        "net_available": 0,
        "net_current": "ncm",
        "net_next": "ncm",
        "net_policy_error": 0,
        "net_supported": ["ncm"],
        "net_boot": {"mode": "ncm", "error": ""},
        "lan_auto": 0,
        "pending": 0,
        "requested_role": "",
        "last_error": "",
    }
    value.update(overrides)
    return value


def make_boot(**overrides):
    value = {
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
        "control_hex": LINUX_HEX,
        "warning": "none",
        "linux_slot": "a",
        "android_slot": "b",
        "linux_successful": False,
        "android_b_preserved": True,
        "bounded_trial_required": True,
        "pending_android_once": False,
        "automatic_return": False,
        "return_contract": "not_applicable",
        "android_once_upstream_equivalent": "android_switch",
        "reboot_required": False,
        "reboot_scheduled": False,
    }
    value.update(overrides)
    return value


def make_hotspot_snapshot(**overrides):
    value = {
        "available": True,
        "configured": True,
        "enabled": True,
        "up": True,
        "iface": "default_radio0",
        "radio": "radio0",
        "device": "wlan0",
        "section": "default_radio0",
        "ifname": "wlan0",
        "owner": "hostapd.wlan0",
        "manager": "netifd",
        "ssid": "NX302J-Fixture",
        "secured": True,
        "hidden": False,
        "encryption": "psk2+ccmp",
        "auth_mode": "WPA2PSK",
        "max_clients": 8,
        "isolated": False,
        "channel": "36",
        "band": "5g",
        "htmode": "VHT80",
        "country": "CN",
        "freq": 5180,
        "qr_revision": "fixture-5g",
        "revision": "fixture-5g",
        "error": None,
        "clients_known": True,
        "clients": [
            {"via": "wifi", "mac": "02:00:00:00:00:01"},
        ],
    }
    value.update(overrides)
    return value


def populate_root(root: Path) -> None:
    write_file(root, "/sys/firmware/devicetree/base/model", "NX302J\x00")
    write_file(
        root,
        "/proc/stat",
        "cpu  100 0 50 850 0 0 0 0 0 0\n"
        "cpu0 60 0 20 420 0 0 0 0 0 0\n"
        "cpu1 40 0 30 430 0 0 0 0 0 0\n",
    )
    write_file(
        root,
        "/proc/meminfo",
        "MemTotal:        4000000 kB\n"
        "MemAvailable:    1000000 kB\n"
        "SwapTotal:       1000000 kB\n"
        "SwapFree:         500000 kB\n",
    )
    write_file(root, "/proc/uptime", "12345.78 0.00\n")
    write_file(root, "/sys/class/thermal/thermal_zone0/type", "cpu-thermal\n")
    write_file(root, "/sys/class/thermal/thermal_zone0/temp", "42500\n")
    write_file(root, "/sys/class/thermal/thermal_zone1/type", "usb-thermal\n")
    write_file(root, "/sys/class/thermal/thermal_zone1/temp", "99000\n")
    write_file(root, "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "1800000\n")
    write_file(root, "/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", "2400000\n")
    write_file(root, "/sys/class/power_supply/sc27xx-fgu/type", "Battery\n")
    write_file(root, "/sys/class/power_supply/sc27xx-fgu/capacity", "93\n")
    write_file(root, "/sys/class/power_supply/sc27xx-fgu/status", "Not charging\n")
    write_file(root, "/sys/class/power_supply/sc27xx-fgu/current_now", "500000\n")
    write_file(root, "/sys/class/power_supply/sc27xx-fgu/voltage_now", "4300000\n")
    write_file(
        root,
        "/sys/class/udc/25100000.dwc3/current_speed",
        "high-speed\n",
    )
    write_file(root, "/sys/bus/usb/devices/1-1/product", "USB NCM Ethernet\n")
    write_file(root, "/sys/bus/usb/devices/1-1/speed", "480\n")
    write_file(root, "/sys/bus/usb/devices/1-1.2/product", "FTDI Serial\n")
    write_file(root, "/sys/bus/usb/devices/1-1.2/speed", "12.0\n")
    write_file(root, "/sys/bus/usb/devices/usb1/product", "xHCI Host Controller\n")
    write_file(root, "/sys/bus/usb/devices/usb1/speed", "480\n")


DF_OUTPUT = (
    "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
    "/dev/sda77 1048576 524288 524288 50% /\n"
)


def default_scenario(root: Path, trace_file: Path | None = None):
    e5 = make_e5_charge(
        supported=True,
        paused=False,
        reason="limit",
        pending=False,
        nx_gate=True,
        charge_type="N/A",
    )
    scenario = {
        "root": root.as_posix(),
        "ubus": {
            "e5-charge.get": {"stdout": e5},
            "device-usb.get": {"stdout": make_usb()},
            "nxboot.status": {"stdout": make_boot()},
        },
        "hotspotSnapshot": make_hotspot_snapshot(),
        "df": {"exit": 0, "stdout": DF_OUTPUT},
    }
    if trace_file is not None:
        scenario["traceFile"] = trace_file.as_posix()
    return scenario


def run_harness(root: Path, scenario, temp_dir: Path):
    if NODE is None:
        raise RuntimeError("node executable is required for offline ucode harness tests")
    scenario_path = temp_dir / "scenario.json"
    trace_path = temp_dir / "trace.json"
    scenario = copy.deepcopy(scenario)
    scenario["root"] = root.as_posix()
    scenario["traceFile"] = trace_path.as_posix()
    scenario_path.write_text(
        json.dumps(scenario, ensure_ascii=False),
        encoding="utf-8",
    )
    process = subprocess.run(
        [NODE, str(HARNESS_SOURCE), str(UCODE_SOURCE), str(scenario_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    if process.returncode != 0:
        raise AssertionError(
            f"ucode harness exited {process.returncode}: {process.stderr}"
        )
    try:
        result = json.loads(process.stdout)
    except ValueError as error:
        raise AssertionError(f"harness output was not JSON: {process.stdout!r}") from error
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    return result, trace


class AggregatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nx302j-ufi-device-")
        self.base = Path(self.temp.name)
        self.root = self.base / "root"
        self.root.mkdir()
        populate_root(self.root)
        self.scenario = default_scenario(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def run_snapshot(self):
        return run_harness(self.root, self.scenario, self.base)

    def test_full_snapshot_aligns_ufi_and_reused_sources(self):
        data, _trace = self.run_snapshot()
        self.assertEqual(data["schema"], "nx302j-ufi-device-v1")
        self.assertEqual(data["contract_version"], 1)
        self.assertIs(data["read_only"], True)
        self.assertIs(data["ok"], True)
        self.assertIs(data["partial"], False)
        self.assertEqual(data["errors"], [])

        self.assertEqual(data["device"]["model"], "NX302J")
        battery = data["device"]["battery"]
        self.assertEqual(battery["capacity"], 93)
        self.assertEqual(battery["status"], "Not charging")
        self.assertIs(battery["charging"], False)
        self.assertIs(battery["online"], True)
        self.assertEqual(battery["current_ma"], 123.456)
        self.assertEqual(battery["current_uA"], 123456)
        self.assertEqual(battery["voltage_uV"], 4300000)
        self.assertEqual(battery["source"], "e5-charge")

        self.assertEqual(data["device"]["thermal"]["max_c"], 42500)
        self.assertEqual(
            data["device"]["thermal"]["zones"],
            [{"type": "cpu-thermal", "temp": 42500}],
        )
        self.assertEqual(data["device"]["cpu"]["usage_percent"], 15)
        self.assertEqual(data["device"]["cpu"]["usage_basis"], "since_boot")
        self.assertEqual(
            data["device"]["cpu"]["usage_info"],
            {"cpu": "15.0", "cpu0": "16.0", "cpu1": "14.0"},
        )
        self.assertEqual(
            data["device"]["cpu"]["freq"]["cpu0"],
            {"cur": 1800, "max": 2400},
        )
        self.assertEqual(data["device"]["memory"]["usage_percent"], 75)
        self.assertEqual(
            data["device"]["memory"]["info"],
            {
                "mem_total_kb": 4000000,
                "mem_available_kb": 1000000,
                "mem_used_kb": 3000000,
                "mem_usage_percent": "75.0",
                "swap_total_kb": 1000000,
                "swap_free_kb": 500000,
                "swap_used_kb": 500000,
                "swap_usage_percent": "50.0",
            },
        )
        self.assertEqual(
            data["device"]["storage"],
            {
                "available": 536870912,
                "used": 536870912,
                "total": 1073741824,
                "ok": True,
            },
        )
        self.assertEqual(data["device"]["uptime_seconds"], 12345)

        charge = data["charge"]
        self.assertEqual(charge["source"], "e5-charge")
        self.assertIs(charge["source_ok"], True)
        self.assertIs(charge["source_conflict"], False)
        self.assertIs(charge["available"], True)
        self.assertIs(charge["stopped"], True)
        self.assertEqual(charge["reason"], "limit")
        self.assertEqual(
            charge["limit"],
            {
                "enabled": True,
                "stopped": True,
                "paused": False,
                "full_once": False,
                "active": True,
                "policy_permits_charge": False,
                "reason": "limit",
                "start": 70,
                "stop": 80,
            },
        )

        usb = data["usb"]
        self.assertEqual(usb["role"], "device")
        self.assertEqual(usb["role_supported"], ["auto", "device"])
        self.assertIs(usb["host_supported"], False)
        self.assertIs(usb["force_role_supported"], False)
        self.assertEqual(usb["role_backend"], "pmic-usb-role-policy")
        self.assertEqual(usb["usb_link"]["state"], "connected")

        boot = data["boot"]
        self.assertEqual(boot["default"], "openwrt")
        self.assertEqual(boot["next_boot"], "openwrt")
        self.assertIs(boot["linux_successful"], False)
        self.assertIs(boot["android_b_preserved"], True)
        self.assertIs(boot["reboot_scheduled"], False)

        self.assertEqual(
            data["hotspot"],
            {
                "ok": True,
                "source": "hotspot.uc",
                "source_ok": True,
                "available": True,
                "configured": True,
                "enabled": True,
                "up": True,
                "iface": "default_radio0",
                "radio": "radio0",
                "owner": "hostapd.wlan0",
                "manager": "netifd",
                "ssid": "NX302J-Fixture",
                "secured": True,
                "hidden": False,
                "encryption": "psk2",
                "auth_mode": "WPA2PSK",
                "channel": "36",
                "band": "5G",
                "freq": 5180,
                "qr_revision": "fixture-5g",
                "clients_known": True,
                "client_count": 1,
                "error": "",
                "detail": "",
            },
        )

        self.assertEqual(data["selinux"]["status"], "Disabled")
        self.assertIs(data["selinux"]["available"], False)
        self.assertEqual(data["ufi"]["selinux"], {"selinux": "Disabled"})

        base = data["ufi"]["baseDeviceInfo"]
        self.assertEqual(base["model"], "NX302J")
        self.assertEqual(base["battery"], "93")
        self.assertEqual(base["cpu_temp"], 42500)
        self.assertEqual(base["current_now"], 123456)
        self.assertEqual(base["voltage_now"], 4300000)
        self.assertEqual(base["uptime"], 12345)
        self.assertEqual(base["external_total_storage"], 0)
        self.assertIsNone(base["daily_data"])
        self.assertIsNone(base["modem"])

        self.assertEqual(
            data["ufi"]["usb_status"],
            {
                "maxSpeed": 480,
                "details": {
                    "typec_mode": "gadget",
                    "gadget_speed": "USB 2.0 (480Mbps)",
                    "devices": [
                        {"path": "1-1", "product": "USB NCM Ethernet", "speed": 480},
                        {"path": "1-1.2", "product": "FTDI Serial", "speed": 12},
                    ],
                },
            },
        )
        self.assertEqual(
            data["ufi"]["fields"],
            {
                "battery_value": 93,
                "battery_vol_percent": 93,
                "battery_charging": "0",
                "battery_status": "Not charging",
                "usb_port_switch": "1",
                "usb_network_protocal": "0",
                "WiFiModuleSwitch": "1",
            },
        )
        self.assertIs(data["sources"]["e5-charge"]["ok"], True)
        self.assertEqual(
            set(data["sources"]),
            {
                "e5-charge", "device-usb", "nx-boot", "hotspot-owner",
                "selinux", "storage", "device",
            },
        )
        self.assertIs(data["sources"]["device-usb"]["ok"], True)
        self.assertIs(data["sources"]["nx-boot"]["ok"], True)
        self.assertIs(data["sources"]["hotspot-owner"]["ok"], True)
        self.assertTrue(data["sources"]["selinux"]["error"] == "")

    def test_only_fixed_read_only_commands_and_apis_are_used(self):
        _data, trace = self.run_snapshot()
        self.assertEqual(
            trace["commands"],
            [
                "ubus -t 4 call e5-charge get '{}'",
                f"{self.root.as_posix()}/usr/libexec/unisoc-modem/device-usb get",
                "ubus -t 4 call nxboot status '{}'",
                "df -Pk '/' 2>/dev/null",
            ],
        )
        self.assertTrue(all(call["mode"] == "r" for call in trace["popenCalls"]))
        self.assertNotIn("loadfileCalls", trace)
        self.assertEqual(trace["hotspotCalls"], [{"method": "snapshot"}])
        self.assertEqual(len(trace["cursorCalls"]), 1)
        source = UCODE_SOURCE.read_text(encoding="utf-8")
        self.assertIn(
            "import * as hotspot from '/usr/libexec/nx302j/hotspot-uci.uc';",
            source,
        )
        self.assertNotIn(
            "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';",
            source,
        )
        for forbidden in (
            "fs.writefile", "fs.unlink", "fs.rename", "fs.mkdir", "fs.rmdir",
            "fs.chmod", "fs.chown", "fs.symlink", "import * as uci",
            "setenforce", "set-role", "default-openwrt", "android-switch",
            "android-once", "umount", "fastboot",
            "/etc/config/wireless", "network.wireless", "wifi reload",
            "/wifi-key", "host-sink",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)
        self.assertNotRegex(source, r"\bconfigure\b")
        self.assertNotIn("(?:", source, "libucode regex parser rejects non-capturing groups")
        for command in trace["commands"]:
            self.assertNotIn(" set-role", command)
            self.assertNotIn(" act ", command)
            self.assertNotIn(" configure", command)
            self.assertNotIn(" reboot", command)
            self.assertNotIn(" wifi", command)

    def test_charge_limit_pause_full_once_and_unavailable_states(self):
        cases = {}
        cases["limit"] = {}
        cases["pause"] = {
            "mu": make_charge(paused=True, stopped=True, reason="manual"),
        }
        cases["full_once"] = {
            "mu": make_charge(
                enabled=False,
                full_once=True,
                paused=False,
                stopped=False,
                reason="",
                status="Charging",
                capacity=55,
                current_ma=850.5,
            ),
        }
        cases["unavailable"] = {
            "mu": make_charge(
                available=False,
                capacity=None,
                current_ma=None,
                status="",
                online=False,
                stopped=False,
                reason="",
                full_once=False,
            ),
        }
        for label, mutation in cases.items():
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                charge = mutation.get("mu")
                if charge is not None:
                    self.scenario["ubus"]["e5-charge.get"]["stdout"] = charge
                data, _trace = self.run_snapshot()
                if label == "limit":
                    self.assertEqual(data["charge"]["limit"]["reason"], "limit")
                    self.assertIs(data["charge"]["limit"]["active"], True)
                    self.assertEqual(data["ufi"]["fields"]["battery_charging"], "0")
                elif label == "pause":
                    self.assertIs(data["charge"]["paused"], True)
                    self.assertEqual(data["charge"]["limit"]["reason"], "manual")
                    self.assertIs(data["charge"]["limit"]["active"], True)
                    self.assertIs(data["charge"]["limit"]["policy_permits_charge"], False)
                elif label == "full_once":
                    self.assertIs(data["charge"]["full_once"], True)
                    self.assertIs(data["charge"]["limit"]["active"], False)
                    self.assertIs(data["charge"]["limit"]["policy_permits_charge"], True)
                    self.assertEqual(data["ufi"]["fields"]["battery_charging"], "1")
                    self.assertIs(data["device"]["battery"]["charging"], True)
                    self.assertEqual(data["device"]["battery"]["current_uA"], 850500)
                else:
                    self.assertIs(data["charge"]["ok"], True)
                    self.assertIs(data["charge"]["available"], False)
                    self.assertIs(data["charge"]["source_ok"], True)
                    self.assertEqual(data["device"]["battery"]["source"], "sysfs-fallback")
                    self.assertEqual(data["ufi"]["fields"]["battery_value"], 93)

    def test_charge_uses_only_e5_and_reports_failure(self):
        self.scenario["ubus"]["e5-charge.get"] = {"exit": 7, "stdout": ""}
        data, _trace = self.run_snapshot()
        self.assertEqual(data["charge"]["source"], "unavailable")
        self.assertIs(data["charge"]["source_ok"], False)
        self.assertIs(data["sources"]["e5-charge"]["ok"], False)
        self.assertEqual(data["sources"]["e5-charge"]["error"], "ubus_timeout")
        self.assertIn(
            {"source": "e5-charge", "code": "ubus_timeout"},
            [{"source": item["source"], "code": item["code"]} for item in data["errors"]],
        )
        self.assertIs(data["ok"], False)

        self.scenario = default_scenario(self.root)
        self.scenario["ubus"]["e5-charge.get"] = {"exit": 1, "stdout": ""}
        data, _trace = self.run_snapshot()
        self.assertEqual(data["charge"]["source"], "unavailable")
        self.assertIs(data["charge"]["source_ok"], False)
        self.assertIs(data["charge"]["available"], False)
        codes = [item["code"] for item in data["errors"]]
        self.assertIn("ubus_call_failed", codes)

    def test_usb_host_capability_roles_and_minimal_legacy_schema(self):
        host = make_usb(
            role="host",
            policy="host",
            role_supported=["auto", "device", "host"],
            host_supported=1,
        )
        host["role_contract"]["supported"] = ["auto", "device", "host"]
        host["role_contract"]["roles"]["host"] = 1
        self.scenario["ubus"]["device-usb.get"]["stdout"] = host
        data, _trace = self.run_snapshot()
        self.assertEqual(data["usb"]["role"], "host")
        self.assertIs(data["usb"]["host_supported"], True)
        self.assertEqual(
            data["ufi"]["usb_status"]["details"]["typec_mode"],
            "host",
        )
        self.assertEqual(
            data["ufi"]["usb_status"]["details"]["gadget_speed"],
            "unknown",
        )
        self.assertEqual(data["ufi"]["fields"]["usb_port_switch"], "0")
        self.assertEqual(data["ufi"]["usb_status"]["maxSpeed"], 480)

        self.scenario = default_scenario(self.root)
        self.scenario["ubus"]["device-usb.get"]["stdout"] = make_usb(role="auto")
        data, _trace = self.run_snapshot()
        self.assertEqual(data["usb"]["role"], "auto")
        self.assertIs(data["usb"]["host_supported"], False)
        self.assertEqual(data["ufi"]["usb_status"]["details"]["typec_mode"], "unknown")
        self.assertEqual(data["ufi"]["fields"]["usb_port_switch"], "0")

        self.scenario = default_scenario(self.root)
        minimal = {
            "ok": 1,
            "role": "device",
            "policy": "auto",
            "host_supported": 0,
            "role_supported": ["auto", "device"],
        }
        self.scenario["ubus"]["device-usb.get"]["stdout"] = minimal
        data, _trace = self.run_snapshot()
        self.assertIs(data["usb"]["source_ok"], True)
        self.assertEqual(data["usb"]["role"], "device")
        self.assertIs(data["usb"]["host_supported"], False)
        self.assertIs(data["usb"]["force_role_supported"], False)
        self.assertEqual(data["usb"]["role_supported"], ["auto", "device"])

        for label, fields, expected in (
            ("ncm-auto", {"net_mode": "ncm", "net_next": "ncm"}, "0"),
            ("rndis", {"net_mode": "rndis", "net_next": "rndis"}, "1"),
            ("ecm", {"net_mode": "ecm", "net_next": "ecm"}, "2"),
            (
                "configured-wins-over-pending",
                {"net_mode": "ecm", "net_current": "ncm", "net_next": "rndis"},
                "2",
            ),
            ("unknown", {"net_mode": "bogus", "net_next": "ncm"}, ""),
        ):
            with self.subTest(protocol=label):
                self.scenario = default_scenario(self.root)
                self.scenario["ubus"]["device-usb.get"]["stdout"] = make_usb(
                    **fields
                )
                data, _trace = self.run_snapshot()
                self.assertEqual(
                    data["ufi"]["fields"]["usb_network_protocal"], expected
                )

    def test_usb_inconsistent_or_forbidden_capabilities_never_report_host_or_override(self):
        inconsistent = make_usb(host_supported=1)
        self.scenario["ubus"]["device-usb.get"]["stdout"] = inconsistent
        data, _trace = self.run_snapshot()
        self.assertIs(data["usb"]["host_supported"], False)
        self.assertIs(data["usb"]["role_contract"]["roles"]["host"], False)
        self.assertIn("usb_contract_invalid", [item["code"] for item in data["errors"]])

        forced = make_usb(force_role_supported=1, role_override="host")
        self.scenario["ubus"]["device-usb.get"]["stdout"] = forced
        data, _trace = self.run_snapshot()
        self.assertIs(data["usb"]["force_role_supported"], False)
        self.assertEqual(data["usb"]["role_override"], "")
        self.assertIn("usb_contract_invalid", [item["code"] for item in data["errors"]])

        self.scenario["ubus"]["device-usb.get"] = {"exit": 1, "stdout": ""}
        data, _trace = self.run_snapshot()
        self.assertIs(data["usb"]["source_ok"], False)
        self.assertEqual(data["usb"]["role"], "none")
        self.assertIs(data["usb"]["host_supported"], False)
        self.assertIs(data["usb"]["force_role_supported"], False)
        self.assertEqual(data["ufi"]["usb_status"]["details"]["typec_mode"], "unknown")

    def test_boot_targets_pending_android_and_invalid_claims(self):
        pending = make_boot(
            default="openwrt",
            default_intent="linux",
            next_boot="android",
            control_hex=ANDROID_HEX,
            warning="none",
            pending_android_once=True,
            return_contract="android_handoff_required",
            reboot_required=True,
        )
        self.scenario["ubus"]["nxboot.status"]["stdout"] = pending
        data, _trace = self.run_snapshot()
        self.assertEqual(data["boot"]["next_boot"], "android")
        self.assertIs(data["boot"]["pending_android_once"], True)
        self.assertEqual(data["boot"]["return_contract"], "android_handoff_required")
        self.assertIs(data["boot"]["automatic_return"], False)
        self.assertIs(data["boot"]["reboot_required"], True)
        self.assertIs(data["boot"]["reboot_scheduled"], False)

        persistent_android = make_boot(
            default="android",
            default_intent="android",
            next_boot="android",
            control_hex=ANDROID_HEX,
            warning="none",
            pending_android_once=False,
            return_contract="not_applicable",
            reboot_required=False,
        )
        self.scenario["ubus"]["nxboot.status"]["stdout"] = persistent_android
        data, _trace = self.run_snapshot()
        self.assertEqual(data["boot"]["default"], "android")
        self.assertEqual(data["boot"]["next_boot"], "android")
        self.assertIs(data["boot"]["android_b_preserved"], True)

        invalid_variants = {
            "linux-success": {"linux_successful": True},
            "fallback-lost": {"android_b_preserved": False},
            "scheduled-reboot": {"reboot_scheduled": True},
            "automatic-return": {"automatic_return": True},
            "wrong-reboot-required": {"reboot_required": True},
        }
        for label, mutation in invalid_variants.items():
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                invalid = make_boot(**mutation)
                self.scenario["ubus"]["nxboot.status"]["stdout"] = invalid
                data, _trace = self.run_snapshot()
                self.assertIs(data["boot"]["source_ok"], False)
                self.assertIs(data["boot"]["ok"], False)
                self.assertIs(data["boot"]["linux_successful"], False)
                self.assertIs(data["boot"]["android_b_preserved"], False)
                self.assertIs(data["boot"]["reboot_scheduled"], False)
                self.assertEqual(data["boot"]["next_boot"], "unknown")
                self.assertEqual(data["boot"]["error"], "boot_contract_invalid")
                self.assertIn(
                    "boot_contract_invalid",
                    [item["code"] for item in data["errors"]],
                )

        self.scenario = default_scenario(self.root)
        self.scenario["ubus"]["nxboot.status"] = {
            "stdout": {"ok": 0, "error": "unexpected_control", "warning": "unexpected_control"}
        }
        data, _trace = self.run_snapshot()
        self.assertEqual(data["boot"]["error"], "boot_unexpected_control")
        self.assertIs(data["boot"]["source_ok"], False)

    def test_selinux_matches_upstream_enforce_file_rules(self):
        enforce = self.root / "sys/fs/selinux/enforce"
        cases = {
            "1\n": ("Enforcing", "enforcing", True),
            "0\n": ("Permissive", "permissive", True),
            "unexpected\n": ("Permissive", "permissive", True),
            "": ("Permissive", "permissive", True),
        }
        for content, expected in cases.items():
            with self.subTest(content=content):
                enforce.parent.mkdir(parents=True, exist_ok=True)
                enforce.write_text(content, encoding="ascii")
                data, _trace = self.run_snapshot()
                self.assertEqual(
                    (data["selinux"]["status"], data["selinux"]["state"],
                     data["selinux"]["available"]),
                    expected,
                )
                self.assertEqual(
                    data["ufi"]["selinux"]["selinux"],
                    expected[0],
                )

        enforce.unlink()
        data, _trace = self.run_snapshot()
        self.assertEqual(data["selinux"]["status"], "Disabled")
        self.assertIs(data["selinux"]["available"], False)

    def test_missing_device_information_degrades_without_fabrication(self):
        shutil.rmtree(self.root)
        self.root.mkdir()
        self.scenario = default_scenario(self.root)
        self.scenario["df"] = {"exit": 1, "stdout": ""}
        unavailable = make_charge(
            available=False,
            capacity=None,
            current_ma=None,
            status="",
            online=False,
            stopped=False,
            reason="",
            full_once=False,
        )
        common = {
            key: unavailable[key]
            for key in (
                "available", "capacity", "current_ma", "status", "online",
                "enabled", "start", "stop", "power_on", "full_once", "stopped",
            )
        }
        self.scenario["ubus"]["e5-charge.get"]["stdout"] = make_e5_charge(**common)
        data, _trace = self.run_snapshot()
        self.assertEqual(data["device"]["model"], "linux")
        self.assertEqual(
            data["device"]["battery"],
            {
                "capacity": None,
                "status": "",
                "charging": False,
                "online": False,
                "current_ma": None,
                "current_uA": None,
                "voltage_uV": None,
                "source": "unavailable",
            },
        )
        self.assertEqual(data["device"]["thermal"], {"max_c": -1, "zones": []})
        self.assertIsNone(data["device"]["cpu"]["usage_percent"])
        self.assertEqual(data["device"]["cpu"]["freq"], {})
        self.assertEqual(data["device"]["memory"]["usage_percent"], 0)
        self.assertEqual(
            data["device"]["storage"],
            {"available": None, "used": None, "total": None, "ok": False},
        )
        self.assertEqual(data["device"]["uptime_seconds"], -1)
        self.assertEqual(data["ufi"]["baseDeviceInfo"]["battery"], "-1")
        self.assertEqual(data["ufi"]["baseDeviceInfo"]["current_now"], -1)
        self.assertEqual(data["ufi"]["baseDeviceInfo"]["voltage_now"], -1)
        self.assertEqual(data["ufi"]["fields"]["battery_value"], -1)
        self.assertIn(
            "storage_unavailable",
            [item["code"] for item in data["errors"]],
        )

    def test_malformed_device_fields_and_sysfs_battery_fallback(self):
        write_file(self.root, "/sys/class/thermal/thermal_zone0/temp", "not-a-number\n")
        write_file(self.root, "/proc/uptime", "bad\n")
        write_file(
            self.root,
            "/proc/meminfo",
            "MemTotal: nope kB\nMemAvailable: nope kB\n",
        )
        write_file(self.root, "/proc/stat", "cpu malformed\n")
        data, _trace = self.run_snapshot()
        self.assertEqual(data["device"]["thermal"]["max_c"], -1)
        self.assertEqual(data["device"]["uptime_seconds"], -1)
        self.assertEqual(data["device"]["memory"]["info"]["mem_total_kb"], 0)
        self.assertIsNone(data["device"]["cpu"]["usage_percent"])
        self.assertIs(data["device"]["storage"]["ok"], True)

        self.scenario = default_scenario(self.root)
        unavailable = make_charge(
            available=False,
            capacity=None,
            current_ma=None,
            status="",
            online=False,
            stopped=False,
            reason="",
            full_once=False,
        )
        common = {
            key: unavailable[key]
            for key in (
                "available", "capacity", "current_ma", "status", "online",
                "enabled", "start", "stop", "power_on", "full_once", "stopped",
            )
        }
        self.scenario["ubus"]["e5-charge.get"]["stdout"] = make_e5_charge(**common)
        write_file(self.root, "/sys/class/power_supply/sc27xx-fgu/status", "Charging\n")
        data, _trace = self.run_snapshot()
        battery = data["device"]["battery"]
        self.assertEqual(battery["source"], "sysfs-fallback")
        self.assertEqual(battery["capacity"], 93)
        self.assertEqual(battery["status"], "Charging")
        self.assertIs(battery["charging"], True)
        self.assertEqual(battery["current_uA"], 500000)
        self.assertEqual(battery["current_ma"], 500)
        self.assertEqual(battery["voltage_uV"], 4300000)
        self.assertEqual(data["ufi"]["fields"]["battery_charging"], "1")

    def test_source_process_failures_are_bounded_and_sanitized(self):
        usb_command = f"{self.root.as_posix()}/usr/libexec/unisoc-modem/device-usb get"

        def fail_both_charge(override):
            def mutate(scenario):
                scenario["ubus"]["e5-charge.get"] = {"exit": 1, "stdout": ""}
                override(scenario["ubus"])
            return mutate

        cases = [
            (
                "timeout",
                fail_both_charge(
                    lambda ubus: ubus.__setitem__(
                        "e5-charge.get", {"exit": 7, "stdout": ""}
                    )
                ),
                "e5-charge",
                "ubus_timeout",
                "charge",
            ),
            (
                "timeout-negative-exit",
                fail_both_charge(
                    lambda ubus: ubus.__setitem__(
                        "e5-charge.get", {"exit": 249, "stdout": ""}
                    )
                ),
                "e5-charge",
                "ubus_timeout",
                "charge",
            ),
            (
                "not-found-is-not-timeout",
                fail_both_charge(
                    lambda ubus: ubus.__setitem__(
                        "e5-charge.get", {"exit": 4, "stdout": ""}
                    )
                ),
                "e5-charge",
                "ubus_call_failed",
                "charge",
            ),
            (
                "oversize",
                fail_both_charge(
                    lambda ubus: ubus.__setitem__(
                        "e5-charge.get", {"exit": 0, "stdout": "x" * 262145}
                    )
                ),
                "e5-charge",
                "source_too_large",
                "charge",
            ),
            (
                "invalid-json",
                fail_both_charge(
                    lambda ubus: ubus.__setitem__(
                        "e5-charge.get", {"exit": 0, "stdout": "{broken"}
                    )
                ),
                "e5-charge",
                "invalid_json",
                "charge",
            ),
            (
                "popen-null",
                lambda scenario: scenario.__setitem__(
                    "popenFailureCommands", [usb_command]
                ),
                "device-usb",
                "usb_unavailable",
                "usb",
            ),
            (
                "read-error",
                lambda scenario: scenario["ubus"].__setitem__(
                    "nxboot.status", {"__readThrow": True, "__exit": 0}
                ),
                "nx-boot",
                "ubus_read_failed",
                "boot",
            ),
            (
                "close-error",
                lambda scenario: scenario["ubus"].__setitem__(
                    "device-usb.get", {"__closeThrow": True, "__stdout": "{}"}
                ),
                "device-usb",
                "usb_close_failed",
                "usb",
            ),
        ]
        for label, mutate, expected_source, expected_code, group in cases:
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                mutate(self.scenario)
                data, _trace = self.run_snapshot()
                self.assertIs(data["sources"][expected_source]["ok"], False)
                self.assertEqual(data["sources"][expected_source]["error"], expected_code)
                self.assertIn(
                    expected_code,
                    [item["code"] for item in data["errors"]],
                )
                self.assertIs(data["ok"], False)
                self.assertIn("source_ok", data[group])
                self.assertIs(data[group]["source_ok"], False)
                self.assertNotIn("simulated", json.dumps(data))

    def test_hotspot_discovery_is_sanitized_and_uses_standard_uci_snapshot(self):
        secret = "ShouldNeverEscape-Key"
        snapshot = make_hotspot_snapshot()
        snapshot["key"] = secret
        self.scenario["hotspotSnapshot"] = snapshot
        data, trace = self.run_snapshot()
        self.assertIs(data["ok"], True)
        self.assertEqual(data["hotspot"]["source"], "hotspot.uc")
        self.assertEqual(data["hotspot"]["iface"], "default_radio0")
        self.assertEqual(data["hotspot"]["radio"], "radio0")
        self.assertEqual(data["hotspot"]["owner"], "hostapd.wlan0")
        self.assertEqual(data["hotspot"]["manager"], "netifd")
        self.assertIs(data["hotspot"]["up"], True)
        self.assertEqual(data["hotspot"]["ssid"], "NX302J-Fixture")
        self.assertEqual(data["hotspot"]["auth_mode"], "WPA2PSK")
        self.assertEqual(data["hotspot"]["encryption"], "psk2")
        self.assertEqual(data["hotspot"]["channel"], "36")
        self.assertEqual(data["hotspot"]["band"], "5G")
        self.assertEqual(data["hotspot"]["client_count"], 1)
        self.assertNotIn("clients", data["hotspot"])
        serialized = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(secret, serialized)
        self.assertNotIn("02:00:00:00:00:01", serialized)
        self.assertEqual(trace["hotspotCalls"], [{"method": "snapshot"}])
        self.assertEqual(len(trace["cursorCalls"]), 1)

        self.scenario = default_scenario(self.root)
        self.scenario["hotspotSnapshot"] = make_hotspot_snapshot(
            device="phy0-ap0",
            ifname="phy0-ap0",
            owner="hostapd.phy0-ap0",
        )
        data, _trace = self.run_snapshot()
        self.assertIs(data["sources"]["hotspot-owner"]["ok"], True)
        self.assertEqual(data["hotspot"]["owner"], "hostapd.phy0-ap0")
        self.assertIs(data["ok"], True)

        self.scenario = default_scenario(self.root)
        self.scenario["hotspotSnapshot"] = make_hotspot_snapshot(
            enabled=False,
            up=False,
            clients_known=False,
            clients=[],
        )
        data, _trace = self.run_snapshot()
        self.assertIs(data["hotspot"]["source_ok"], True)
        self.assertIs(data["hotspot"]["available"], True)
        self.assertIs(data["hotspot"]["up"], False)
        self.assertIs(data["hotspot"]["enabled"], False)
        self.assertIs(data["hotspot"]["clients_known"], False)
        self.assertIsNone(data["hotspot"]["client_count"])
        self.assertEqual(data["ufi"]["fields"]["WiFiModuleSwitch"], "0")

        self.scenario = default_scenario(self.root)
        self.scenario["hotspotSnapshot"] = make_hotspot_snapshot(
            ssid="NX302J-Open",
            channel=6,
            freq=2437,
            band="2g",
            secured=False,
            hidden=True,
            encryption="none",
            auth_mode="OPEN",
            clients_known=False,
            clients=[],
        )
        data, _trace = self.run_snapshot()
        self.assertIs(data["hotspot"]["available"], True)
        self.assertIs(data["hotspot"]["hidden"], True)
        self.assertEqual(data["hotspot"]["auth_mode"], "OPEN")
        self.assertEqual(data["hotspot"]["encryption"], "none")
        self.assertEqual(data["hotspot"]["channel"], "6")
        self.assertEqual(data["hotspot"]["band"], "2G")
        self.assertIs(data["hotspot"]["clients_known"], False)
        self.assertIsNone(data["hotspot"]["client_count"])

        self.scenario = default_scenario(self.root)
        self.scenario["hotspotSnapshot"]["clients"] = [
            {"via": "wifi", "mac": "not-a-mac"}
        ]
        data, _trace = self.run_snapshot()
        self.assertIs(data["hotspot"]["source_ok"], True)
        self.assertIs(data["hotspot"]["available"], True)
        self.assertIs(data["hotspot"]["clients_known"], False)
        self.assertIsNone(data["hotspot"]["client_count"])

        self.scenario = default_scenario(self.root)
        self.scenario.pop("hotspotSnapshot")
        data, _trace = self.run_snapshot()
        self.assertIs(data["hotspot"]["source_ok"], False)
        self.assertIs(data["hotspot"]["available"], False)
        self.assertEqual(data["hotspot"]["error"], "hotspot_unavailable")
        self.assertIs(data["ok"], False)
        self.assertIs(data["partial"], True)
        self.assertEqual(data["ufi"]["fields"]["WiFiModuleSwitch"], "0")
        self.assertIn(
            "hotspot_unavailable",
            [item["code"] for item in data["errors"]],
        )
        self.assertIs(data["sources"]["hotspot-owner"]["ok"], False)

        self.scenario = default_scenario(self.root)
        self.scenario["hotspotSnapshot"] = make_hotspot_snapshot(
            available=False,
            error="热点配置不可读",
        )
        data, _trace = self.run_snapshot()
        self.assertIs(data["hotspot"]["source_ok"], False)
        self.assertEqual(data["hotspot"]["error"], "hotspot_unavailable")
        self.assertEqual(data["hotspot"]["detail"], "热点配置不可读")

        for label, mutate in (
            ("missing-ssid", lambda snap: snap.pop("ssid")),
            ("bad-ssid-length", lambda snap: snap.__setitem__("ssid", "x" * 33)),
            ("bad-up", lambda snap: snap.__setitem__("up", "yes")),
            ("bad-enabled", lambda snap: snap.__setitem__("enabled", "yes")),
            ("bad-configured", lambda snap: snap.__setitem__("configured", "yes")),
            ("bad-secured", lambda snap: snap.__setitem__("secured", 1)),
            ("bad-hidden", lambda snap: snap.__setitem__("hidden", None)),
            ("bad-clients-known", lambda snap: snap.__setitem__(
                "clients_known", "yes"
            )),
            ("bad-iface", lambda snap: snap.__setitem__("iface", "wlan0")),
            ("bad-radio", lambda snap: snap.__setitem__("radio", "wlan0")),
            ("bad-owner", lambda snap: snap.__setitem__("owner", "netifd")),
            ("bad-manager", lambda snap: snap.__setitem__("manager", "nx-e5")),
            ("bad-encryption", lambda snap: snap.__setitem__("encryption", "")),
            ("bad-channel", lambda snap: snap.__setitem__("channel", "abc")),
            ("bad-freq", lambda snap: snap.__setitem__("freq", -1)),
            ("bad-band", lambda snap: snap.__setitem__("band", "6G")),
            ("bad-qr", lambda snap: snap.__setitem__("qr_revision", "")),
            ("bad-error", lambda snap: snap.__setitem__("error", 7)),
            ("bad-clients", lambda snap: snap.__setitem__("clients", {})),
            ("enabled-up-mismatch", lambda snap: snap.__setitem__(
                "enabled", False
            )),
        ):
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                mutate(self.scenario["hotspotSnapshot"])
                data, _trace = self.run_snapshot()
                self.assertIs(data["hotspot"]["source_ok"], False)
                self.assertEqual(
                    data["hotspot"]["error"], "hotspot_contract_invalid"
                )
                self.assertIs(data["ok"], False)
                self.assertIn(
                    "hotspot_contract_invalid",
                    [item["code"] for item in data["errors"]],
                )

        for label, failure in (
            ("snapshot-failure", {"hotspotSnapshotFailure": True}),
            ("snapshot-throw", {"hotspotThrow": True}),
        ):
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                self.scenario.update(failure)
                data, _trace = self.run_snapshot()
                self.assertIs(data["hotspot"]["source_ok"], False)
                self.assertEqual(data["hotspot"]["error"], "hotspot_unavailable")
                self.assertIs(data["partial"], True)

        self.scenario = default_scenario(self.root)
        self.scenario["hotspotSnapshot"]["error"] = "temporarily busy"
        data, _trace = self.run_snapshot()
        self.assertIs(data["hotspot"]["source_ok"], True)
        self.assertEqual(data["hotspot"]["detail"], "temporarily busy")
        self.assertIn(
            "hotspot_reported_error",
            [item["code"] for item in data["errors"]],
        )

    def test_charge_contract_validation_negative_current_and_fallback(self):
        self.scenario["ubus"]["e5-charge.get"]["stdout"] = make_e5_charge(
            current_ma=-9
        )
        data, _trace = self.run_snapshot()
        self.assertEqual(data["device"]["battery"]["current_ma"], -9)
        self.assertEqual(data["device"]["battery"]["current_uA"], -9000)
        self.assertEqual(data["ufi"]["baseDeviceInfo"]["current_now"], -9000)

        mutations = (
            ("missing-available", lambda raw: raw.pop("available")),
            ("string-enabled", lambda raw: raw.__setitem__("enabled", "true")),
            ("capacity-high", lambda raw: raw.__setitem__("capacity", 101)),
            ("capacity-type", lambda raw: raw.__setitem__("capacity", "93")),
            ("current-type", lambda raw: raw.__setitem__("current_ma", "1")),
            ("start-high", lambda raw: raw.__setitem__("start", 101)),
            ("stop-negative", lambda raw: raw.__setitem__("stop", -1)),
            ("control-status", lambda raw: raw.__setitem__("status", "Bad\x01")),
            ("control-reason", lambda raw: raw.__setitem__("reason", "Bad\x01")),
        )
        for label, mutate in mutations:
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                raw = make_charge()
                mutate(raw)
                self.scenario["ubus"]["e5-charge.get"]["stdout"] = raw
                data, _trace = self.run_snapshot()
                self.assertEqual(data["charge"]["source"], "unavailable")
                self.assertIs(data["charge"]["source_ok"], False)
                self.assertIs(data["sources"]["e5-charge"]["ok"], False)
                self.assertEqual(
                    data["sources"]["e5-charge"]["error"],
                    "source_contract_invalid",
                )

        self.scenario = default_scenario(self.root)
        mu = make_charge()
        mu.pop("online")
        e5 = make_e5_charge()
        e5.pop("online")
        self.scenario["ubus"]["e5-charge.get"]["stdout"] = e5
        data, _trace = self.run_snapshot()
        self.assertEqual(data["charge"]["source"], "unavailable")
        self.assertIs(data["charge"]["source_ok"], False)
        self.assertIs(data["charge"]["available"], False)
        self.assertEqual(data["charge"]["limit"]["active"], False)
        self.assertEqual(data["charge"]["limit"]["policy_permits_charge"], False)
        self.assertEqual(data["device"]["battery"]["source"], "sysfs-fallback")

    def test_usb_contract_rejects_invalid_roles_and_boot_auto_claim(self):
        cases = (
            ("role", make_usb(role="host-sink")),
            ("policy", make_usb(policy="host-sink")),
            ("missing-supported", {
                key: value for key, value in make_usb().items()
                if key != "role_supported"
            }),
            ("duplicate-role", make_usb(role_supported=["device", "device"])),
            ("unknown-role", make_usb(role_supported=["device", "host-sink"])),
        )
        for label, raw in cases:
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                self.scenario["ubus"]["device-usb.get"]["stdout"] = raw
                data, _trace = self.run_snapshot()
                self.assertIs(data["usb"]["source_ok"], False)
                self.assertEqual(data["usb"]["role"], "none")
                self.assertIs(data["usb"]["host_supported"], False)
                self.assertEqual(data["usb"]["role_supported"], [])
                self.assertIn(
                    "usb_contract_invalid",
                    [item["code"] for item in data["errors"]],
                )
                self.assertEqual(data["ufi"]["fields"]["usb_port_switch"], "0")

        self.scenario = default_scenario(self.root)
        boot_auto = make_usb()
        boot_auto["role_contract"]["boot_auto"] = 1
        self.scenario["ubus"]["device-usb.get"]["stdout"] = boot_auto
        data, _trace = self.run_snapshot()
        self.assertIs(data["usb"]["role_contract"]["boot_auto"], False)
        self.assertIs(data["ok"], False)
        self.assertIn(
            "usb_contract_invalid",
            [item["code"] for item in data["errors"]],
        )

    def test_android_switch_contract_and_missing_nxboot_are_conservative(self):
        self.scenario["ubus"]["nxboot.status"] = {"exit": 4, "stdout": ""}
        data, trace = self.run_snapshot()
        self.assertIs(data["boot"]["source_ok"], False)
        self.assertIs(data["boot"]["ok"], False)
        self.assertEqual(data["boot"]["error"], "ubus_call_failed")
        self.assertEqual(data["boot"]["default"], "unknown")
        self.assertEqual(data["boot"]["next_boot"], "unknown")
        self.assertIs(data["boot"]["android_b_preserved"], False)
        self.assertIs(data["boot"]["automatic_return"], False)
        self.assertIs(data["boot"]["reboot_scheduled"], False)
        self.assertIs(data["partial"], True)
        self.assertFalse(any(" act " in command for command in trace["commands"]))

        invalid = (
            ("profile", {"profile": "changxing60"}),
            ("schema", {"helper_schema": "other"}),
            ("slots", {"linux_slot": "b"}),
            ("default", {"default": "unknown"}),
            ("intent", {"default_intent": "android"}),
            ("control", {"control_hex": "00" * 32}),
            ("control-target", {"next_boot": "android"}),
            ("caps", {"capabilities": {
                **make_boot()["capabilities"],
                "default_openwrt": False,
            }}),
            ("pending-shape", {
                "pending_android_once": True,
                "next_boot": "openwrt",
                "return_contract": "android_handoff_required",
                "reboot_required": True,
            }),
            ("pending-return", {
                "pending_android_once": True,
                "next_boot": "android",
                "control_hex": ANDROID_HEX,
                "return_contract": "not_applicable",
                "reboot_required": True,
            }),
            ("android-equivalent", {
                "android_once_upstream_equivalent": "e5-os",
            }),
        )
        for label, mutation in invalid:
            with self.subTest(label=label):
                self.scenario = default_scenario(self.root)
                self.scenario["ubus"]["nxboot.status"]["stdout"] = make_boot(
                    **mutation
                )
                data, _trace = self.run_snapshot()
                self.assertIs(data["boot"]["source_ok"], False)
                self.assertEqual(data["boot"]["error"], "boot_contract_invalid")
                self.assertEqual(data["boot"]["default"], "unknown")
                self.assertEqual(data["boot"]["next_boot"], "unknown")
                self.assertIs(data["boot"]["linux_successful"], False)
                self.assertIs(data["boot"]["android_b_preserved"], False)
                self.assertIs(data["boot"]["automatic_return"], False)
                self.assertIs(data["boot"]["reboot_scheduled"], False)


def completed_raw(stdout: bytes, returncode: int = 0):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=b"secret-token")


class PythonAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="nx302j-ufi-adapter-")
        base = Path(cls.temp.name)
        root = base / "root"
        root.mkdir()
        populate_root(root)
        scenario = default_scenario(root)
        cls.valid_snapshot, _trace = run_harness(root, scenario, base)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def completed(self, value, returncode=0):
        return completed_raw(
            json.dumps(value, ensure_ascii=False).encode("utf-8"),
            returncode=returncode,
        )

    def test_snapshot_uses_fixed_argv_without_shell_and_validates(self):
        with mock.patch.object(
            nx_ufi_device.subprocess,
            "run",
            return_value=self.completed(self.valid_snapshot),
        ) as run:
            result = nx_ufi_device.snapshot()
        self.assertEqual(result, self.valid_snapshot)
        self.assertEqual(
            run.call_args.args[0],
            [nx_ufi_device.UCODE_PATH, nx_ufi_device.AGGREGATOR_PATH],
        )
        kwargs = run.call_args.kwargs
        self.assertEqual(kwargs["input"], b"")
        self.assertIs(kwargs["shell"], False)
        self.assertIs(kwargs["check"], False)
        self.assertEqual(kwargs["timeout"], nx_ufi_device.TIMEOUT_SECONDS)
        self.assertEqual(nx_ufi_device.TIMEOUT_SECONDS, 20.0)

    def test_snapshot_accepts_standard_phy0_ap0_hotspot_owner(self):
        data = copy.deepcopy(self.valid_snapshot)
        data["hotspot"]["owner"] = "hostapd.phy0-ap0"
        with mock.patch.object(
            nx_ufi_device.subprocess,
            "run",
            return_value=self.completed(data),
        ):
            self.assertEqual(nx_ufi_device.snapshot()["hotspot"]["owner"],
                             "hostapd.phy0-ap0")

    def test_process_errors_invalid_and_oversized_output_are_safe(self):
        outputs = [
            completed_raw(b"", returncode=1),
            completed_raw(b""),
            completed_raw(b"not-json"),
            completed_raw(b"\xff"),
            completed_raw(b"x" * (nx_ufi_device.MAX_RESPONSE_BYTES + 1)),
        ]
        for response in outputs:
            with self.subTest(size=len(response.stdout), returncode=response.returncode):
                with mock.patch.object(
                    nx_ufi_device.subprocess,
                    "run",
                    return_value=response,
                ):
                    with self.assertRaisesRegex(
                        nx_ufi_device.NxUfiDeviceError,
                        "^NX302J 设备状态读取失败$",
                    ):
                        nx_ufi_device.snapshot()
        with mock.patch.object(
            nx_ufi_device.subprocess,
            "run",
            return_value=completed_raw(b"[]"),
        ):
            with self.assertRaisesRegex(
                nx_ufi_device.NxUfiDeviceError,
                "^NX302J 设备状态格式无效$",
            ):
                nx_ufi_device.snapshot()
        with mock.patch.object(
            nx_ufi_device.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("ucode", 20.0),
        ):
            with self.assertRaisesRegex(
                nx_ufi_device.NxUfiDeviceError,
                "^NX302J 设备状态读取失败$",
            ):
                nx_ufi_device.snapshot()
        with mock.patch.object(
            nx_ufi_device.subprocess,
            "run",
            side_effect=OSError("secret-token missing"),
        ):
            with self.assertRaisesRegex(
                nx_ufi_device.NxUfiDeviceError,
                "^NX302J 设备状态读取失败$",
            ):
                nx_ufi_device.snapshot()

    def test_adapter_rejects_contract_mutations(self):
        def mutate(path, value):
            def action(data):
                target = data
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
            return action

        variants = {
            "schema": mutate(("schema",), "wrong"),
            "version": mutate(("contract_version",), 2),
            "read-write": mutate(("read_only",), False),
            "ok-string": mutate(("ok",), "true"),
            "missing-usb": lambda data: data.pop("usb"),
            "force-role": mutate(("usb", "force_role_supported"), True),
            "override": mutate(("usb", "role_override"), "host"),
            "host-without-capability": lambda data: (
                data["usb"].__setitem__("host_supported", True)
            ),
            "linux-success": mutate(("boot", "linux_successful"), True),
            "scheduled-reboot": mutate(("boot", "reboot_scheduled"), True),
            "automatic-return": mutate(("boot", "automatic_return"), True),
            "boot-capability": mutate(
                ("boot", "capabilities", "reboot_scheduling"), True
            ),
            "fallback-lost": mutate(("boot", "android_b_preserved"), False),
            "selinux": mutate(("selinux", "status"), "Unknown"),
            "ufi-selinux-mismatch": mutate(("ufi", "selinux", "selinux"), "Enforcing"),
            "charge-string-ok": mutate(("charge", "ok"), "yes"),
            "charge-source": mutate(("charge", "source"), "unknown"),
            "charge-legacy-source": mutate(("charge", "source"), "legacy-charge"),
            "charge-source-extra": lambda data: data["sources"].__setitem__(
                "legacy-charge", {"ok": True, "state": "ok", "error": "", "detail": ""}
            ),
            "charge-limit-active": mutate(
                ("charge", "limit", "active"), False
            ),
            "charge-limit-start": mutate(("charge", "limit", "start"), 65),
            "usb-contract-supported": lambda data: data["usb"][
                "role_contract"
            ].__setitem__("supported", ["auto", "device", "host"]),
            "usb-contract-role": mutate(
                ("usb", "role_contract", "roles", "host"), True
            ),
            "hotspot-missing": lambda data: data.pop("hotspot"),
            "hotspot-source": mutate(("hotspot", "source"), "network.wireless"),
            "hotspot-owner": mutate(("hotspot", "owner"), "netifd"),
            "hotspot-channel-type": mutate(("hotspot", "channel"), 36),
            "hotspot-secret": mutate(("hotspot", "key"), "leak"),
            "hotspot-upper-secret": mutate(("hotspot", "Password"), "leak"),
            "hotspot-count": mutate(("hotspot", "client_count"), None),
            "ufi-wifi-switch-mismatch": mutate(
                ("ufi", "fields", "WiFiModuleSwitch"), "0"
            ),
            "ufi-wifi-switch-missing": lambda data: data["ufi"][
                "fields"
            ].pop("WiFiModuleSwitch"),
            "ufi-secret": mutate(("ufi", "fields", "psk"), "leak"),
            "missing-errors": lambda data: data.pop("errors"),
            "missing-source": lambda data: data["sources"].pop("nx-boot"),
        }
        for label, mutator in variants.items():
            with self.subTest(label=label):
                data = copy.deepcopy(self.valid_snapshot)
                mutator(data)
                with mock.patch.object(
                    nx_ufi_device.subprocess,
                    "run",
                    return_value=self.completed(data),
                ):
                    with self.assertRaisesRegex(
                        nx_ufi_device.NxUfiDeviceError,
                        "^NX302J 设备状态格式无效$",
                    ):
                        nx_ufi_device.snapshot()


if __name__ == "__main__":
    unittest.main()
