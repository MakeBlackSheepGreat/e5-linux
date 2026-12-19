#!/usr/bin/env python3
"""Offline contract, safety and rollback tests for the NX302J CPU adapter."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
WORKSPACE = HERE.parents[3]

spec = importlib.util.spec_from_file_location("nx302j_e5_cpu", HERE / "e5-cpu.py")
cpu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cpu)
stage_spec = importlib.util.spec_from_file_location("nx302j_cpu_stage", HERE / "stage.py")
stage = importlib.util.module_from_spec(stage_spec)
stage_spec.loader.exec_module(stage)

GOVERNORS = ["ondemand", "userspace", "powersave", "performance", "schedutil"]
FREQ_A = [
    614400,
    768000,
    936000,
    1105000,
    1228800,
    1404000,
    1560000,
    1703000,
    1846000,
    2002000,
]
FREQ_B = [
    614400,
    768000,
    936000,
    1105000,
    1228800,
    1378000,
    1536000,
    1703000,
    1872000,
    2041000,
    2210000,
]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def make_policies():
    return [
        {
            "id": "policy0",
            "cpus": "0 1 2 3",
            "driver": "sprd-cpufreq-v2",
            "current": 1560000,
            "min": 614400,
            "max": 2002000,
            "hardware_min": 614400,
            "hardware_max": 2002000,
            "frequencies": list(FREQ_A),
            "governor": "schedutil",
            "governors": list(GOVERNORS),
            "writable": True,
        },
        {
            "id": "policy4",
            "cpus": "4 5 6",
            "driver": "sprd-cpufreq-v2",
            "current": 1105000,
            "min": 614400,
            "max": 2210000,
            "hardware_min": 614400,
            "hardware_max": 2210000,
            "frequencies": list(FREQ_B),
            "governor": "schedutil",
            "governors": list(GOVERNORS),
            "writable": True,
        },
        {
            "id": "policy7",
            "cpus": "7",
            "driver": "sprd-cpufreq-v2",
            "current": 1228800,
            "min": 614400,
            "max": 2210000,
            "hardware_min": 614400,
            "hardware_max": 2210000,
            "frequencies": list(FREQ_B),
            "governor": "schedutil",
            "governors": list(GOVERNORS),
            "writable": True,
        },
    ]


def make_zones():
    return [
        {
            "id": "thermal_zone19",
            "name": "soc-thmzone",
            "temp": 34000,
            "trips": [
                {
                    "id": 0,
                    "type": "passive",
                    "temp": 70000,
                    "hysteresis": 1000,
                    "throttles_cpu": False,
                    "writable": True,
                },
                {
                    "id": 1,
                    "type": "passive",
                    "temp": 85000,
                    "hysteresis": 1000,
                    "throttles_cpu": True,
                    "writable": True,
                },
                {
                    "id": 2,
                    "type": "critical",
                    "temp": 110000,
                    "hysteresis": 2000,
                    "throttles_cpu": False,
                    "writable": False,
                },
            ],
            "cooling": [
                {
                    "id": "cdev0",
                    "type": "cpufreq-cpu7",
                    "state": 0,
                    "max_state": 10,
                    "trip": 1,
                    "cpu": True,
                }
            ],
        }
    ]


def policy_change(policy_id="policy0", **updates):
    policy = next(item for item in make_policies() if item["id"] == policy_id)
    change = {
        "id": policy["id"],
        "cpus": policy["cpus"],
        "min": policy["min"],
        "max": policy["max"],
        "governor": policy["governor"],
    }
    change.update(updates)
    return change


class FakeBackend:
    def __init__(self):
        self.policies = make_policies()
        self.zones = make_zones()
        self.persist = False
        self.thermal_persist = False
        self.active_offsets = [0, 0, 0]
        self.next_offsets = [0, 0, 0]
        self.supported = True
        self.voltage_missing = False
        self.recovery = None
        self.fail = {}
        self.commit_then_fail = {}
        self.ignore = {}
        self.calls = []
        self.counts = {}
        self.baseline_policies = copy.deepcopy(self.policies)
        self.baseline_zones = copy.deepcopy(self.zones)

    def _mode(self, method, number):
        if number in self.fail.get(method, set()):
            return "fail"
        if number in self.commit_then_fail.get(method, set()):
            return "commit"
        if number in self.ignore.get(method, set()):
            return "ignore"
        return None

    def _domains(self):
        tables = {
            "policy0": [{"khz": 614400, "uv": 650000}, {"khz": 1560000, "uv": 800000}],
            "policy4": [{"khz": 614400, "uv": 650000}, {"khz": 1536000, "uv": 820000}],
            "policy7": [{"khz": 614400, "uv": 650000}, {"khz": 1536000, "uv": 820000}],
        }
        return [
            {
                "id": index,
                "policy": policy["id"],
                "cpus": policy["cpus"],
                "offset": self.active_offsets[index],
                "table": copy.deepcopy(tables[policy["id"]]),
            }
            for index, policy in enumerate(self.policies[:3])
        ]

    def _status(self):
        domains = self._domains()
        return {
            "ok": 1,
            "supported": self.supported,
            "firmware": self.supported,
            "domains": domains,
            "offsets": list(self.next_offsets),
            "pending": any(
                domain["offset"] != self.next_offsets[domain["id"]]
                for domain in domains
            ),
            "recovery": self.recovery,
        }

    def _apply_payload(self, payload):
        scope = payload.get("scope")
        if payload.get("reset") is True:
            if scope == "frequency":
                for policy in self.policies:
                    baseline = next(
                        item
                        for item in self.baseline_policies
                        if item["id"] == policy["id"]
                    )
                    for key in ("min", "max", "governor"):
                        policy[key] = baseline[key]
                self.persist = False
            elif scope == "thermal":
                for zone, baseline_zone in zip(self.zones, self.baseline_zones):
                    baseline = {
                        trip["id"]: trip["temp"] for trip in baseline_zone["trips"]
                    }
                    for trip in zone["trips"]:
                        if trip["id"] in baseline:
                            trip["temp"] = baseline[trip["id"]]
                self.thermal_persist = False
            return
        if scope == "frequency":
            for change in payload.get("changes", []):
                policy = next(
                    item for item in self.policies if item["id"] == change["id"]
                )
                for key in ("min", "max", "governor"):
                    policy[key] = change[key]
            self.persist = payload.get("persist") is True
        elif scope == "thermal":
            for change in payload.get("thermal", []):
                zone = next(
                    item for item in self.zones if item["name"] == change["zone"]
                )
                trip = next(
                    item for item in zone["trips"] if item["id"] == change["trip"]
                )
                trip["temp"] = change["temp"]
            self.thermal_persist = payload.get("persist") is True

    def call(self, method, params=None):
        params = copy.deepcopy(params or {})
        self.calls.append((method, params))
        number = self.counts.get(method, 0) + 1
        self.counts[method] = number
        if method == "cpu_get":
            return {
                "ok": 1,
                "policies": copy.deepcopy(self.policies),
                "zones": copy.deepcopy(self.zones),
                "persist": self.persist,
                "thermal_persist": self.thermal_persist,
            }
        if method == "cpu_voltage_get":
            if self.voltage_missing:
                return {"ok": 0, "error": "CPU voltage interface is missing"}
            return self._status()
        if method == "cpu_apply":
            payload = json.loads(params["payload"])
            mode = self._mode(method, number)
            if mode == "fail":
                return {"ok": 0, "error": "injected cpu_apply failure"}
            if mode == "ignore":
                return {"ok": 1}
            self._apply_payload(payload)
            if mode == "commit":
                return {"ok": 0, "error": "injected cpu_apply failure"}
            return {"ok": 1}
        if method == "cpu_voltage_save":
            payload = json.loads(params["payload"])
            mode = self._mode(method, number)
            if mode == "fail":
                return {"ok": 0, "error": "injected cpu_voltage_save failure"}
            if mode != "ignore":
                self.next_offsets = list(payload["offsets"])
            if mode == "commit":
                return {"ok": 0, "error": "injected cpu_voltage_save failure"}
            return self._status()
        raise AssertionError("unexpected backend method " + method)

    def payloads(self, method):
        return [
            json.loads(params["payload"])
            for name, params in self.calls
            if name == method
        ]


class FakeLocker:
    def __init__(self):
        self.events = []

    def __call__(self):
        locker = self

        class Context:
            def __enter__(self):
                locker.events.append("enter")

            def __exit__(self, exc_type, exc, traceback):
                locker.events.append("exit")
                return False

        return Context()


class ThreadingLocker:
    def __init__(self):
        self.lock = threading.Lock()

    def __call__(self):
        return self.lock


class SlowBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.active = 0
        self.max_active = 0

    def call(self, method, params=None):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            time.sleep(0.005)
            return super().call(method, params)
        finally:
            self.active -= 1


class CpuCompatTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(self.temp.cleanup)
        self.device_file = Path(self.temp.name) / "device"
        self.device_file.write_text("nx302j\n", encoding="utf-8")

    def service(self, backend=None, locker=None, device_text="nx302j"):
        if device_text is None:
            self.device_file.unlink(missing_ok=True)
        else:
            self.device_file.write_text(device_text, encoding="utf-8")
        return cpu.CompatService(
            backend=backend or FakeBackend(),
            device_file=self.device_file,
            lock_file=Path(self.temp.name) / "lock",
            locker=locker if locker is not None else FakeLocker(),
        )

    def rpc(self, service, argv, stdin=""):
        output = io.StringIO()
        code = cpu.main(
            argv,
            stdin=io.StringIO(stdin),
            stdout=output,
            service=service,
        )
        return code, json.loads(output.getvalue())

    def assert_restored(self, backend, before_policies, before_zones, before_flags):
        self.assertEqual(backend.policies, before_policies)
        self.assertEqual(backend.zones, before_zones)
        self.assertEqual(
            (backend.persist, backend.thermal_persist),
            before_flags,
        )

    def test_stage_reuses_upstream_bytes_paths_modes_and_no_init(self):
        upstream = stage.validate_upstream()
        self.assertEqual(
            set(upstream),
            {"rpcd", "acl", "menu", "view", "init", "backend"},
        )
        items = stage.files()
        self.assertEqual(
            set(items),
            {
                "usr/share/rpcd/acl.d/e5-cpu.json",
                "usr/share/luci/menu.d/e5-cpu.json",
                "www/luci-static/resources/view/mu300/cpu.js",
                "usr/libexec/rpcd/e5-cpu",
            },
        )
        self.assertEqual(items["usr/share/rpcd/acl.d/e5-cpu.json"][0], upstream["acl"])
        self.assertEqual(
            items["usr/share/luci/menu.d/e5-cpu.json"][0], upstream["menu"]
        )
        self.assertEqual(
            items["www/luci-static/resources/view/mu300/cpu.js"][0],
            upstream["view"],
        )
        helper, mode = items["usr/libexec/rpcd/e5-cpu"]
        self.assertEqual(mode, 0o755)
        self.assertTrue(helper.startswith(b"#!/usr/bin/python3\n"))
        self.assertNotIn(b"\r\n", helper)
        self.assertEqual(items["usr/share/rpcd/acl.d/e5-cpu.json"][1], 0o644)
        self.assertEqual(items["usr/share/luci/menu.d/e5-cpu.json"][1], 0o644)
        self.assertEqual(
            items["www/luci-static/resources/view/mu300/cpu.js"][1], 0o644
        )
        for path in items:
            folded = path.casefold()
            self.assertNotIn("init.d", folded)
            self.assertNotIn("audio", folded)
            self.assertNotIn("bluetooth", folded)
            self.assertNotIn("misc", folded)
            self.assertNotIn("nv", folded)
            self.assertNotIn("etc/e5-cpu", folded)
            self.assertNotIn("unisoc-modem", folded)
        existing_acl = (
            WORKSPACE
            / "mu300-linux/openwrt/luci-app-mu300/root/usr/share/rpcd/acl.d/luci-app-mu300.json"
        ).read_bytes()
        with_acl = stage.files(existing_acl)
        self.assertEqual(
            with_acl["usr/share/rpcd/acl.d/luci-app-mu300.json"][1],
            0o644,
        )
        merged = json.loads(
            with_acl["usr/share/rpcd/acl.d/luci-app-mu300.json"][0]
        )
        self.assertEqual(
            merged["luci-app-mu300"]["read"]["ubus"]["e5-cpu"], ["get"]
        )
        self.assertEqual(
            merged["luci-app-mu300"]["write"]["ubus"]["e5-cpu"],
            ["apply", "reset"],
        )

    def test_stage_hash_mismatch_is_rejected(self):
        original = stage.UPSTREAM_FILES
        temp = Path(self.temp.name) / "tampered"
        temp.write_bytes(b"changed")
        try:
            stage.UPSTREAM_FILES = dict(original)
            stage.UPSTREAM_FILES["rpcd"] = (
                temp,
                original["rpcd"][1],
            )
            with self.assertRaisesRegex(ValueError, "Upstream rpcd changed"):
                stage.validate_upstream()
        finally:
            stage.UPSTREAM_FILES = original

    def test_upstream_files_hashes_are_pinned(self):
        for name, (path, digest) in stage.UPSTREAM_FILES.items():
            with self.subTest(name=name):
                self.assertEqual(sha256(path.read_bytes()), digest)

    def test_acl_merge_preserves_fields_is_idempotent_and_rejects_widening(self):
        original_path = (
            WORKSPACE
            / "mu300-linux/openwrt/luci-app-mu300/root/usr/share/rpcd/acl.d/luci-app-mu300.json"
        )
        original = original_path.read_bytes()
        merged = stage.merge_existing_acl(original)
        self.assertEqual(stage.merge_existing_acl(merged), merged)
        before = json.loads(original)
        after = json.loads(merged)
        self.assertEqual(
            after["luci-app-mu300"]["description"],
            before["luci-app-mu300"]["description"],
        )
        for section in ("read", "write"):
            self.assertEqual(
                after["luci-app-mu300"][section]["uci"],
                before["luci-app-mu300"][section]["uci"],
            )
            for name, methods in before["luci-app-mu300"][section]["ubus"].items():
                self.assertEqual(
                    after["luci-app-mu300"][section]["ubus"][name], methods
                )
        self.assertEqual(
            after["luci-app-mu300"]["read"]["ubus"]["e5-cpu"], ["get"]
        )
        self.assertEqual(
            after["luci-app-mu300"]["write"]["ubus"]["e5-cpu"],
            ["apply", "reset"],
        )
        for bad in (
            ["get", "apply"],
            ["get", "reset"],
            ["*"],
            ["get", "get"],
        ):
            document = copy.deepcopy(before)
            document["luci-app-mu300"]["read"]["ubus"]["e5-cpu"] = bad
            with self.subTest(methods=bad):
                with self.assertRaisesRegex(ValueError, "unexpected e5-cpu"):
                    stage.merge_existing_acl(
                        json.dumps(document).encode("utf-8")
                    )
        with self.assertRaisesRegex(ValueError, "lacks the luci-app-mu300 role"):
            stage.merge_existing_acl({})

    def test_rpc_list_matches_upstream_and_rejects_bad_requests(self):
        script = (
            E5_ROOT
            / "openwrt/luci-app-t551m/root/usr/libexec/rpcd/e5-cpu"
        ).read_text(encoding="utf-8")
        match = re.search(r"echo '(\{.*\})'", script)
        self.assertIsNotNone(match)
        self.assertEqual(cpu.METHODS, json.loads(match.group(1)))
        output = io.StringIO()
        self.assertEqual(cpu.main(["list"], stdout=output), 0)
        self.assertEqual(json.loads(output.getvalue()), cpu.METHODS)
        backend = FakeBackend()
        service = self.service(backend)
        code, reply = self.rpc(service, ["call", "apply"], "{bad")
        self.assertEqual(code, 0)
        self.assertFalse(reply["ok"])
        self.assertIn("Invalid JSON", reply["error"])
        code, reply = self.rpc(service, ["call", "apply"], "[]")
        self.assertEqual(code, 0)
        self.assertFalse(reply["ok"])
        code, reply = self.rpc(service, ["call", "apply"], "null")
        self.assertFalse(reply["ok"])
        code, reply = self.rpc(service, ["call", "unknown"], "{}")
        self.assertEqual(code, 0)
        self.assertEqual(reply["error"], "Unknown operation")
        code, reply = self.rpc(service, ["bogus"])
        self.assertEqual(reply["error"], "Unknown operation")
        code, reply = self.rpc(
            service, ["call", "apply"], '{"changes":{},"persist":"yes"}'
        )
        self.assertFalse(reply["ok"])
        self.assertIn("Invalid persistence flag", reply["error"])
        self.assertEqual(backend.payloads("cpu_apply"), [])

    def test_rpc_get_apply_and_reset_contract(self):
        backend = FakeBackend()
        service = self.service(backend)
        code, reply = self.rpc(service, ["call", "get"], "{}")
        self.assertEqual(code, 0)
        self.assertTrue(reply["ok"])
        self.assertEqual(len(reply["policies"]), 3)
        request = {
            "changes": {
                "policies": [policy_change(governor="powersave")],
            },
            "persist": True,
        }
        code, reply = self.rpc(
            service,
            ["call", "apply"],
            json.dumps(request),
        )
        self.assertEqual(code, 0)
        self.assertTrue(reply["ok"])
        self.assertEqual(backend.policies[0]["governor"], "powersave")
        self.assertTrue(backend.persist)
        code, reply = self.rpc(service, ["call", "reset"], "{}")
        self.assertEqual(code, 0)
        self.assertTrue(reply["ok"])
        self.assertEqual(backend.policies[0]["governor"], "schedutil")
        self.assertFalse(backend.persist)
        self.assertFalse(backend.thermal_persist)

    def test_get_fields_voltage_merge_and_readonly_critical_trip(self):
        backend = FakeBackend()
        backend.policies[0]["effective_min"] = 768000
        backend.policies[0]["effective_max"] = 1846000
        backend.active_offsets = [0, 3125, -3125]
        backend.next_offsets = [3125, 3125, 0]
        backend.zones[0]["trips"][2]["writable"] = True
        service = self.service(backend)
        reply = service.get()
        self.assertTrue(reply["ok"])
        self.assertTrue(reply["available"])
        self.assertEqual(reply["policies"][0]["effective_min"], 768000)
        self.assertEqual(reply["policies"][0]["effective_max"], 1846000)
        self.assertEqual(
            reply["policies"][0]["voltages"][0],
            {"khz": 614400, "uv": 650000},
        )
        self.assertEqual(reply["policies"][0]["voltage_domain"], 0)
        self.assertEqual(reply["policies"][0]["voltage_offset"], 0)
        self.assertEqual(reply["policies"][0]["voltage_next"], 3125)
        self.assertTrue(reply["policies"][0]["voltage_boot_writable"])
        self.assertIsNone(reply["policies"][0]["voltage_actual"])
        self.assertIsNone(reply["policies"][0]["sram_voltage_actual"])
        self.assertEqual(reply["policies"][1]["voltage_offset"], 3125)
        self.assertEqual(reply["policies"][1]["voltage_next"], 3125)
        self.assertEqual(reply["policies"][2]["voltage_offset"], -3125)
        self.assertEqual(reply["policies"][2]["voltage_next"], 0)
        self.assertFalse(reply["voltage_writable"])
        self.assertTrue(reply["voltage_boot_writable"])
        self.assertTrue(reply["voltage_reboot_required"])
        self.assertFalse(reply["overclock_available"])
        trips = {
            trip["id"]: trip for trip in reply["zones"][0]["trips"]
        }
        self.assertTrue(trips[0]["writable"])
        self.assertTrue(trips[1]["writable"])
        self.assertFalse(trips[2]["writable"])
        self.assertEqual(reply["zones"][0]["name"], "soc-thmzone")

    def test_get_voltage_unsupported_unavailable_and_device_gate(self):
        backend = FakeBackend()
        backend.supported = False
        service = self.service(backend)
        reply = service.get()
        self.assertTrue(reply["ok"])
        self.assertFalse(reply["voltage_boot_writable"])
        self.assertIn("unavailable", reply["voltage_unavailable_reason"])
        backend = FakeBackend()
        backend.voltage_missing = True
        service = self.service(backend)
        reply = service.get()
        self.assertTrue(reply["ok"])
        self.assertFalse(reply["voltage_boot_writable"])
        self.assertIn("missing", reply["voltage_unavailable_reason"])
        backend = FakeBackend()
        service = self.service(backend, device_text="other")
        reply = service.get()
        self.assertTrue(reply["ok"])
        self.assertFalse(reply["voltage_boot_writable"])
        self.assertIn("restricted", reply["voltage_unavailable_reason"])
        backend = FakeBackend()
        service = self.service(backend, device_text=None)
        reply = service.get()
        self.assertTrue(reply["ok"])
        self.assertFalse(reply["voltage_boot_writable"])

    def test_get_rejects_malformed_cpu_get(self):
        backend = FakeBackend()
        backend.policies = {"bad": True}
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.BackendError, "policies must be an array"):
            service.get()
        backend = FakeBackend()
        backend.zones = "bad"
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.BackendError, "zones must be an array"):
            service.get()

    def test_apply_rejects_invalid_frequency_governor_topology_and_types(self):
        cases = [
            ({"id": "policy0", "min": 999999}, "Choose supported frequencies"),
            (
                {"id": "policy0", "min": 1703000, "max": 936000},
                "Choose supported frequencies",
            ),
            ({"id": "policy0", "governor": "bogus"}, "Governor unavailable"),
            ({"id": "policy0", "cpus": "0 1"}, "CPU topology changed"),
            ({"id": "policy0", "min": "936000"}, "Choose supported frequencies"),
            ({"id": "policy0", "min": True}, "Choose supported frequencies"),
            ({"id": "policy0", "min": 936000.0}, "Choose supported frequencies"),
            ({"id": "policy9"}, "CPU policy missing or repeated"),
            ({"id": "policy0", "extra": 1}, "Invalid CPU policy"),
        ]
        for change, message in cases:
            with self.subTest(change=change):
                backend = FakeBackend()
                service = self.service(backend)
                with self.assertRaisesRegex(cpu.CompatError, message):
                    service.apply({"policies": [change]}, False)
                self.assertEqual(backend.payloads("cpu_apply"), [])
        backend = FakeBackend()
        backend.policies[0]["writable"] = False
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.CompatError, "offline"):
            service.apply({"policies": [policy_change()]}, False)
        backend = FakeBackend()
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.CompatError, "repeated"):
            service.apply(
                {"policies": [policy_change(), policy_change()]}, False
            )
        backend = FakeBackend()
        backend.policies[0]["hardware_min"] = 700000
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.CompatError, "Choose supported"):
            service.apply({"policies": [policy_change()]}, False)
        for changes in ({"unknown": []}, {"policies": {}}, {"thermal": {}}):
            with self.subTest(changes=changes):
                with self.assertRaises(cpu.CompatError):
                    self.service().apply(changes, False)

    def test_thermal_bounds_order_critical_and_readonly_trip2(self):
        cases = [
            (
                [{"zone": "soc-thmzone", "trip": 0, "temp": 39000}],
                "protected range",
            ),
            (
                [{"zone": "soc-thmzone", "trip": 0, "temp": 71000}],
                "protected range",
            ),
            (
                [{"zone": "soc-thmzone", "trip": 1, "temp": 40999}],
                "protected range",
            ),
            (
                [{"zone": "soc-thmzone", "trip": 1, "temp": 85001}],
                "protected range",
            ),
            (
                [{"zone": "soc-thmzone", "trip": 0, "temp": 70500}],
                "1 C steps",
            ),
            (
                [{"zone": "soc-thmzone", "trip": 1, "temp": 65000}],
                "must increase",
            ),
            (
                [{"zone": "soc-thmzone", "trip": 2, "temp": 110000}],
                "Only trip 0 and trip 1",
            ),
            (
                [{"zone": "other-thmzone", "trip": 0, "temp": 60000}],
                "unavailable or ambiguous",
            ),
            (
                [
                    {"zone": "soc-thmzone", "trip": 0, "temp": 60000},
                    {"zone": "soc-thmzone", "trip": 0, "temp": 65000},
                ],
                "Thermal trip repeated",
            ),
            (
                [{"zone": "soc-thmzone", "trip": 0, "temp": "60000"}],
                "Temperature",
            ),
            (
                [
                    {
                        "zone": "soc-thmzone",
                        "trip": 0,
                        "temp": 60000,
                        "extra": True,
                    }
                ],
                "Invalid thermal setting",
            ),
        ]
        for items, message in cases:
            with self.subTest(items=items):
                backend = FakeBackend()
                service = self.service(backend)
                with self.assertRaisesRegex(cpu.CompatError, message):
                    service.apply({"thermal": items}, False)
                self.assertEqual(backend.payloads("cpu_apply"), [])
        backend = FakeBackend()
        backend.zones[0]["trips"][0]["writable"] = False
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.CompatError, "Only writable passive"):
            service.apply(
                {"thermal": [{"zone": "soc-thmzone", "trip": 0, "temp": 60000}]},
                False,
            )
        backend = FakeBackend()
        backend.zones[0]["trips"][2]["temp"] = 100000
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.CompatError, "Critical thermal"):
            service.apply(
                {"thermal": [{"zone": "soc-thmzone", "trip": 0, "temp": 60000}]},
                False,
            )
        backend = FakeBackend()
        extra = copy.deepcopy(backend.zones[0])
        extra["id"] = "thermal_zone0"
        extra["name"] = "other-thmzone"
        backend.zones.append(extra)
        service = self.service(backend)
        reply = service.get()
        other = next(
            zone for zone in reply["zones"] if zone["name"] == "other-thmzone"
        )
        self.assertTrue(all(trip["writable"] is False for trip in other["trips"]))

    def test_thermal_apply_accepts_inclusive_limits_and_updates_state(self):
        backend = FakeBackend()
        service = self.service(backend)
        result = service.apply(
            {
                "thermal": [
                    {"zone": "soc-thmzone", "trip": 0, "temp": 70000},
                    {"zone": "soc-thmzone", "trip": 1, "temp": 85000},
                ]
            },
            False,
        )
        self.assertTrue(result["ok"])
        trips = {
            trip["id"]: trip["temp"] for trip in backend.zones[0]["trips"]
        }
        self.assertEqual(trips[0], 70000)
        self.assertEqual(trips[1], 85000)
        self.assertFalse(backend.thermal_persist)

    def test_apply_frequency_and_persist_semantics(self):
        backend = FakeBackend()
        service = self.service(backend)
        result = service.apply(
            {
                "policies": [
                    policy_change(
                        min=936000, max=1703000, governor="powersave"
                    )
                ]
            },
            True,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(backend.policies[0]["min"], 936000)
        self.assertEqual(backend.policies[0]["max"], 1703000)
        self.assertEqual(backend.policies[0]["governor"], "powersave")
        self.assertTrue(backend.persist)
        self.assertTrue(backend.thermal_persist)
        self.assertTrue(result["persistent"])
        payloads = backend.payloads("cpu_apply")
        self.assertEqual(payloads[0]["scope"], "frequency")
        self.assertTrue(payloads[0]["persist"])
        self.assertEqual(payloads[1]["scope"], "thermal")
        self.assertTrue(payloads[1]["persist"])

        backend = FakeBackend()
        backend.persist = True
        backend.thermal_persist = True
        service = self.service(backend)
        result = service.apply(
            {"policies": [policy_change(governor="performance")]}, False
        )
        self.assertTrue(result["ok"])
        self.assertFalse(backend.persist)
        self.assertFalse(backend.thermal_persist)
        self.assertFalse(result["persistent"])
        for payload in backend.payloads("cpu_apply"):
            self.assertFalse(payload["persist"])

        backend = FakeBackend()
        service = self.service(backend)
        service.apply(
            {"policies": [policy_change(governor="performance")]}, True
        )
        backend.calls.clear()
        result = service.apply({}, None)
        self.assertTrue(result["ok"])
        self.assertTrue(backend.persist)
        self.assertTrue(backend.thermal_persist)
        self.assertEqual(len(backend.payloads("cpu_apply")), 2)
        self.assertTrue(all(p["persist"] for p in backend.payloads("cpu_apply")))

        backend = FakeBackend()
        service = self.service(backend)
        backend.calls.clear()
        result = service.apply({}, None)
        self.assertTrue(result["ok"])
        self.assertEqual(backend.payloads("cpu_apply"), [])

        backend = FakeBackend()
        backend.policies = [dict(item, writable=False) for item in backend.policies]
        backend.zones[0]["trips"][0]["writable"] = False
        backend.zones[0]["trips"][1]["writable"] = False
        service = self.service(backend)
        with self.assertRaisesRegex(cpu.CompatError, "No writable CPU controls"):
            service.apply({}, True)

    def test_voltage_next_boot_and_unsupported_nonzero_rejection(self):
        backend = FakeBackend()
        service = self.service(backend)
        result = service.apply(
            {
                "policies": [
                    policy_change(voltage_next=3125),
                ]
            },
            False,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(backend.next_offsets, [3125, 0, 0])
        self.assertEqual(backend.active_offsets, [0, 0, 0])
        self.assertTrue(result["voltage_reboot_required"])
        self.assertEqual(result["policies"][0]["voltage_next"], 3125)
        self.assertEqual(result["policies"][0]["voltage_offset"], 0)

        backend = FakeBackend()
        backend.supported = False
        service = self.service(backend)
        with self.assertRaisesRegex(
            cpu.CompatError, "Boot voltage adjustment unavailable"
        ):
            service.apply(
                {"policies": [policy_change(voltage_next=3125)]}, False
            )
        self.assertEqual(backend.payloads("cpu_voltage_save"), [])
        result = service.apply(
            {"policies": [policy_change(voltage_next=0)]}, False
        )
        self.assertTrue(result["ok"])
        self.assertEqual(backend.next_offsets, [0, 0, 0])

        for value in (-50001, 25001, 1, True, "3125", 3125.0):
            with self.subTest(value=value):
                backend = FakeBackend()
                service = self.service(backend)
                with self.assertRaisesRegex(cpu.CompatError, "Voltage offset"):
                    service.apply(
                        {"policies": [policy_change(voltage_next=value)]}, False
                    )

    def test_frequency_success_thermal_failure_rolls_back(self):
        backend = FakeBackend()
        service = self.service(backend)
        before_policies = copy.deepcopy(backend.policies)
        before_zones = copy.deepcopy(backend.zones)
        before_flags = (backend.persist, backend.thermal_persist)
        backend.fail["cpu_apply"] = {2}
        with self.assertRaisesRegex(
            cpu.CompatError, "injected cpu_apply failure"
        ) as caught:
            service.apply(
                {
                    "policies": [policy_change(governor="performance")],
                    "thermal": [
                        {"zone": "soc-thmzone", "trip": 0, "temp": 60000}
                    ],
                },
                True,
            )
        self.assertNotIn("rollback failed", str(caught.exception))
        self.assert_restored(
            backend, before_policies, before_zones, before_flags
        )
        scopes = [payload["scope"] for payload in backend.payloads("cpu_apply")]
        self.assertEqual(scopes, ["frequency", "thermal", "thermal", "frequency"])

    def test_thermal_success_voltage_failure_rolls_back(self):
        backend = FakeBackend()
        service = self.service(backend)
        before_policies = copy.deepcopy(backend.policies)
        before_zones = copy.deepcopy(backend.zones)
        before_flags = (backend.persist, backend.thermal_persist)
        backend.fail["cpu_voltage_save"] = {1}
        with self.assertRaisesRegex(
            cpu.CompatError, "injected cpu_voltage_save failure"
        ) as caught:
            service.apply(
                {
                    "policies": [
                        policy_change(
                            min=936000, max=1703000, voltage_next=3125
                        )
                    ],
                    "thermal": [
                        {"zone": "soc-thmzone", "trip": 0, "temp": 60000}
                    ],
                },
                True,
            )
        self.assertNotIn("rollback failed", str(caught.exception))
        self.assert_restored(
            backend, before_policies, before_zones, before_flags
        )
        self.assertEqual(backend.next_offsets, [0, 0, 0])
        scopes = [payload["scope"] for payload in backend.payloads("cpu_apply")]
        self.assertEqual(scopes, ["frequency", "thermal", "thermal", "frequency"])
        self.assertEqual(len(backend.payloads("cpu_voltage_save")), 2)

    def test_rollback_call_failure_reports_explicit_failure(self):
        backend = FakeBackend()
        service = self.service(backend)
        backend.commit_then_fail["cpu_apply"] = {2}
        backend.fail["cpu_apply"] = {3}
        with self.assertRaises(cpu.CompatError) as caught:
            service.apply(
                {
                    "policies": [policy_change(governor="performance")],
                    "thermal": [
                        {"zone": "soc-thmzone", "trip": 0, "temp": 60000}
                    ],
                },
                False,
            )
        message = str(caught.exception)
        self.assertIn("rollback failed", message)
        self.assertIn("thermal rollback failed", message)
        self.assertIn("state mismatch: thermal", message)

    def test_rollback_state_mismatch_is_explicit(self):
        backend = FakeBackend()
        service = self.service(backend)
        backend.commit_then_fail["cpu_apply"] = {2}
        backend.ignore["cpu_apply"] = {3}
        with self.assertRaises(cpu.CompatError) as caught:
            service.apply(
                {
                    "policies": [policy_change(governor="performance")],
                    "thermal": [
                        {"zone": "soc-thmzone", "trip": 0, "temp": 60000}
                    ],
                },
                False,
            )
        message = str(caught.exception)
        self.assertIn("rollback failed", message)
        self.assertIn("state mismatch: thermal", message)
        self.assertNotIn("thermal rollback failed", message)

    def test_voltage_rollback_failure_reports_explicit_failure(self):
        backend = FakeBackend()
        service = self.service(backend)
        backend.commit_then_fail["cpu_voltage_save"] = {1}
        backend.fail["cpu_voltage_save"] = {2}
        with self.assertRaises(cpu.CompatError) as caught:
            service.apply(
                {"policies": [policy_change(voltage_next=3125)]}, False
            )
        message = str(caught.exception)
        self.assertIn("voltage rollback failed", message)
        self.assertIn("state mismatch: voltage", message)

    def test_frequency_rollback_failure_reports_explicit_failure(self):
        backend = FakeBackend()
        service = self.service(backend)
        backend.fail["cpu_apply"] = {2, 4}
        with self.assertRaises(cpu.CompatError) as caught:
            service.apply(
                {
                    "policies": [policy_change(governor="performance")],
                    "thermal": [
                        {"zone": "soc-thmzone", "trip": 0, "temp": 60000}
                    ],
                },
                False,
            )
        message = str(caught.exception)
        self.assertIn("frequency rollback failed", message)
        self.assertIn("state mismatch: frequency", message)

    def test_reset_restores_frequency_thermal_persistence_and_next_boot_voltage(self):
        backend = FakeBackend()
        service = self.service(backend)
        service.apply(
            {
                "policies": [
                    policy_change(
                        min=936000, max=1703000, voltage_next=3125
                    )
                ],
                "thermal": [
                    {"zone": "soc-thmzone", "trip": 0, "temp": 60000}
                ],
            },
            True,
        )
        backend.active_offsets = [3125, 0, 0]
        backend.calls.clear()
        result = service.reset()
        self.assertTrue(result["ok"])
        self.assertEqual(backend.policies[0]["min"], 614400)
        self.assertEqual(backend.policies[0]["max"], 2002000)
        self.assertEqual(backend.policies[0]["governor"], "schedutil")
        self.assertEqual(backend.zones[0]["trips"][0]["temp"], 70000)
        self.assertFalse(backend.persist)
        self.assertFalse(backend.thermal_persist)
        self.assertEqual(backend.next_offsets, [0, 0, 0])
        self.assertTrue(result["voltage_reboot_required"])
        self.assertEqual(
            backend.payloads("cpu_voltage_save"),
            [{"offsets": [0, 0, 0]}],
        )
        self.assertTrue(
            all(payload.get("reset") is True for payload in backend.payloads("cpu_apply"))
        )

    def test_reset_does_not_require_voltage_backend(self):
        backend = FakeBackend()
        backend.voltage_missing = True
        service = self.service(backend)
        backend.policies[0]["governor"] = "performance"
        backend.persist = True
        backend.zones[0]["trips"][0]["temp"] = 60000
        backend.thermal_persist = True
        result = service.reset()
        self.assertTrue(result["ok"])
        self.assertEqual(backend.policies[0]["governor"], "schedutil")
        self.assertEqual(backend.zones[0]["trips"][0]["temp"], 70000)
        self.assertFalse(backend.persist)
        self.assertFalse(backend.thermal_persist)
        self.assertEqual(backend.payloads("cpu_voltage_save"), [])

    def test_device_file_gates_writes_but_not_get(self):
        self.assertEqual(cpu.DEVICE_FILE, Path("/run/mu300/device"))
        for text in ("other\n", "", None):
            with self.subTest(device=text):
                backend = FakeBackend()
                service = self.service(backend, device_text=text)
                self.assertTrue(service.get()["ok"])
                backend.calls.clear()
                with self.assertRaisesRegex(cpu.CompatError, "restricted"):
                    service.apply({}, None)
                with self.assertRaisesRegex(cpu.CompatError, "restricted"):
                    service.reset()
                self.assertEqual(backend.calls, [])

    def test_lock_serializes_writes_and_is_released_on_validation_failure(self):
        locker = FakeLocker()
        backend = FakeBackend()
        service = self.service(backend, locker=locker)
        service.get()
        self.assertEqual(locker.events, [])
        service.apply({}, None)
        self.assertEqual(locker.events, ["enter", "exit"])
        locker.events.clear()
        with self.assertRaises(cpu.CompatError):
            service.apply({"policies": [{"id": "bad"}]}, False)
        self.assertEqual(locker.events, ["enter", "exit"])

    def test_concurrent_writes_serialize_with_lock(self):
        backend = SlowBackend()
        service = self.service(backend, locker=ThreadingLocker())
        errors = []

        def worker(governor):
            try:
                service.apply(
                    {"policies": [policy_change(governor=governor)]},
                    False,
                )
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=("performance",)),
            threading.Thread(target=worker, args=("powersave",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(backend.max_active, 1)
        self.assertIn(backend.policies[0]["governor"], ("performance", "powersave"))

    def test_ubus_backend_whitelist_and_no_shell(self):
        process = subprocess.CompletedProcess(
            args=[], returncode=0, stdout='{"ok":1}\n', stderr=""
        )
        with mock.patch.object(cpu.subprocess, "run", return_value=process) as run:
            backend = cpu.UbusBackend(executable="/usr/bin/ubus", timeout=7)
            reply = backend.call("cpu_get", {"probe": "x"})
            self.assertEqual(reply, {"ok": 1})
            args, kwargs = run.call_args
            command = args[0]
            self.assertIsInstance(command, list)
            self.assertEqual(
                command[:6],
                [
                    "/usr/bin/ubus",
                    "-t",
                    "7",
                    "call",
                    "mu300dash",
                    "cpu_get",
                ],
            )
            self.assertEqual(json.loads(command[6]), {"probe": "x"})
            self.assertNotIn("shell", kwargs)
            self.assertTrue(kwargs["capture_output"])
            self.assertFalse(kwargs["check"])
            self.assertEqual(kwargs["timeout"], 9)
        with mock.patch.object(cpu.subprocess, "run") as run:
            backend = cpu.UbusBackend()
            with self.assertRaisesRegex(cpu.BackendError, "not allowed"):
                backend.call("act", {})
            with self.assertRaisesRegex(cpu.BackendError, "must be an object"):
                backend.call("cpu_get", [])
            run.assert_not_called()
        with mock.patch.object(
            cpu.subprocess,
            "run",
            side_effect=OSError("missing"),
        ):
            with self.assertRaisesRegex(cpu.BackendError, "unavailable"):
                cpu.UbusBackend().call("cpu_get", {})
        bad = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="not-json", stderr="ubus failed"
        )
        with mock.patch.object(cpu.subprocess, "run", return_value=bad):
            with self.assertRaisesRegex(cpu.BackendError, "ubus failed"):
                cpu.UbusBackend().call("cpu_get", {})

    def test_helper_has_no_shell_or_protected_paths(self):
        helper = (HERE / "e5-cpu.py").read_text(encoding="utf-8")
        self.assertNotIn("shell=True", helper)
        self.assertNotIn("audio", helper.casefold())
        self.assertNotIn("bluetooth", helper.casefold())
        self.assertNotIn("/misc", helper)
        self.assertNotIn("misc", helper.casefold())


if __name__ == "__main__":
    unittest.main()
