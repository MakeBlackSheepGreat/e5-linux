from __future__ import annotations

import base64
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
BRIDGE = HERE / "nx-ufi-bridge.uc"
HARNESS = HERE / "ucode_harness.cjs"
NODE = shutil.which("node")

SSID = "NX302J-4BDC"
PASSWORD = "FixtureOnly-Wifi9x!"
NEW_PASSWORD = "FixtureOnly-New9x!"
B64_PASSWORD = base64.b64encode(PASSWORD.encode("ascii")).decode("ascii")
B64_NEW_PASSWORD = base64.b64encode(NEW_PASSWORD.encode("ascii")).decode("ascii")


def fields_fixture() -> dict:
    return {
        "WiFiModuleSwitch": "1",
        "ResponseList": [{
            "AccessPointSwitchStatus": "1",
            "AccessPointIndex": 0,
            "ChipIndex": "1",
            "SSID": SSID,
            "Password": B64_PASSWORD,
            "AuthMode": "WPA2PSK",
            "ApMaxStationNumber": "8",
            "ApBroadcastDisabled": "0",
            "ApIsolate": "0",
            "QrImageUrl": "/linux/placeholder.svg",
        }],
    }


def form_fixture(**overrides) -> dict:
    form = {
        "action": "setAccessPointInfo",
        "SSID": SSID,
        "AuthMode": "WPA2PSK",
        "EncrypType": "CCMP",
        "Password": B64_PASSWORD,
        "ApMaxStationNumber": "8",
        "ApBroadcastDisabled": "0",
        "ApIsolate": "0",
        "ChipIndex": "1",
        "AccessPointIndex": "0",
    }
    form.update(overrides)
    return form


@unittest.skipUnless(NODE, "Node.js is required for the ucode logic harness")
class BridgeProtocolTests(unittest.TestCase):
    maxDiff = None

    def run_bridge(self, request, *, raw_input=None, **scenario):
        if raw_input is None:
            raw_input = json.dumps(
                request, ensure_ascii=False
            ).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            scenario_path = base / "scenario.json"
            trace_path = base / "trace.json"
            scenario["traceFile"] = str(trace_path)
            scenario_path.write_text(
                json.dumps(scenario, ensure_ascii=False),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [NODE, str(HARNESS), str(BRIDGE), str(scenario_path)],
                input=raw_input,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
                check=False,
            )
            self.assertEqual(
                completed.returncode,
                0,
                completed.stderr.decode("utf-8", "replace"),
            )
            trace = json.loads(trace_path.read_text(encoding="utf-8"))
        self.assertIsNone(trace["parseFailure"], trace.get("raw"))
        return trace["result"], trace

    def test_fields_delegate_to_standard_uci_hotspot_module(self):
        expected = fields_fixture()
        result, trace = self.run_bridge(
            {"op": "fields"},
            hotspotFields=expected,
        )
        self.assertEqual(result, {"ok": True, "data": expected})
        self.assertEqual(trace["hotspotCalls"], [{"method": "ufi_fields"}])
        self.assertEqual(len(trace["cursorCalls"]), 1)

    def test_fields_reject_malformed_or_unavailable_module_reply(self):
        for scenario in (
            {},
            {"hotspotFields": None},
            {"hotspotFields": []},
            {"hotspotFields": {"WiFiModuleSwitch": 1, "ResponseList": []}},
            {"hotspotFields": {"WiFiModuleSwitch": "1", "ResponseList": {}}},
            {"hotspotFieldsThrow": True},
        ):
            with self.subTest(scenario=scenario):
                result, trace = self.run_bridge({"op": "fields"}, **scenario)
                self.assertEqual(result, {
                    "ok": False,
                    "error": "NX302J 热点状态读取失败",
                })
                self.assertEqual(
                    trace["hotspotCalls"],
                    [{"method": "ufi_fields"}],
                )

    def test_access_point_action_passes_form_and_returns_applied(self):
        form = form_fixture(SSID="NX302J-NEW", Password=B64_NEW_PASSWORD)
        result, trace = self.run_bridge(
            {"op": "action", "form": form},
            hotspotActionResult={
                "ok": True,
                "result": "success",
                "applied": ["ssid", "key"],
            },
        )
        self.assertEqual(result, {
            "ok": True,
            "data": {"result": "success", "applied": ["ssid", "key"]},
        })
        self.assertEqual(trace["hotspotCalls"], [{
            "method": "ufi_action",
            "form": form,
        }])
        self.assertEqual(len(trace["cursorCalls"]), 1)

    def test_switch_actions_keep_exact_success_shape(self):
        for action in ("switchWiFiModule", "switchWiFiChip"):
            with self.subTest(action=action):
                result, trace = self.run_bridge(
                    {
                        "op": "action",
                        "form": {"action": action, "SwitchOption": "1"},
                    },
                    hotspotActionResult={"ok": True, "result": "success"},
                )
                self.assertEqual(result, {
                    "ok": True,
                    "data": {"result": "success"},
                })
                self.assertEqual(
                    trace["hotspotCalls"][0]["method"],
                    "ufi_action",
                )

    def test_standard_hotspot_errors_are_preserved_and_secrets_redacted(self):
        result, _trace = self.run_bridge(
            {"op": "action", "form": form_fixture()},
            hotspotActionResult={
                "ok": False,
                "error": "热点配置重载未确认",
            },
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "热点配置重载未确认",
        })

        for secret in (NEW_PASSWORD, B64_NEW_PASSWORD):
            with self.subTest(secret=secret):
                result, _trace = self.run_bridge(
                    {
                        "op": "action",
                        "form": form_fixture(Password=B64_NEW_PASSWORD),
                    },
                    hotspotActionResult={
                        "ok": False,
                        "error": "rejected " + secret,
                    },
                )
                self.assertEqual(result, {
                    "ok": False,
                    "error": "NX302J 热点操作失败",
                })

        for error in ("line\nbreak", "bad\x01text", "x" * 201, 7):
            with self.subTest(error=repr(error)):
                result, _trace = self.run_bridge(
                    {"op": "action", "form": form_fixture()},
                    hotspotActionResult={"ok": False, "error": error},
                )
                self.assertEqual(result, {
                    "ok": False,
                    "error": "NX302J 热点操作失败",
                })

    def test_module_exception_or_null_returns_safe_fallback(self):
        for scenario in ({}, {"hotspotActionResult": None},
                         {"hotspotActionThrow": True}):
            with self.subTest(scenario=scenario):
                result, trace = self.run_bridge(
                    {"op": "action", "form": form_fixture()},
                    **scenario,
                )
                self.assertEqual(result, {
                    "ok": False,
                    "error": "NX302J 热点操作失败",
                })
                self.assertEqual(
                    trace["hotspotCalls"][0]["method"],
                    "ufi_action",
                )

    def test_invalid_requests_never_call_standard_hotspot_module(self):
        cases = (
            ("empty", b"", "NX302J 热点兼容层收到无效请求"),
            ("bad-json", b"{", "NX302J 热点兼容层收到无效请求"),
            ("array", b"[]", "NX302J 热点兼容层收到无效请求"),
            ("null", b"null", "NX302J 热点兼容层收到无效请求"),
            ("unknown-op", b'{"op":"other"}',
             "NX302J 热点兼容层收到无效请求"),
            ("bad-form", b'{"op":"action","form":[]}',
             "热点操作参数无效"),
            ("nul", b'{"op":"fields"}\x00',
             "NX302J 热点兼容层收到无效请求"),
        )
        for label, raw, message in cases:
            with self.subTest(label=label):
                result, trace = self.run_bridge(
                    None,
                    raw_input=raw,
                    hotspotFields=fields_fixture(),
                    hotspotActionResult={"ok": True, "result": "success"},
                )
                self.assertEqual(result, {"ok": False, "error": message})
                self.assertEqual(trace["hotspotCalls"], [])

    def test_oversized_request_is_rejected_before_module_access(self):
        raw = b'{"op":"fields","padding":"' + b"A" * 32768 + b'"}'
        result, trace = self.run_bridge(None, raw_input=raw)
        self.assertEqual(result, {
            "ok": False,
            "error": "NX302J 热点兼容层收到无效请求",
        })
        self.assertEqual(trace["hotspotCalls"], [])

    def test_bridge_uses_only_standard_uci_hotspot_module(self):
        text = BRIDGE.read_text(encoding="utf-8")
        self.assertIn(
            "import * as hotspot from '/usr/libexec/nx302j/hotspot-uci.uc';",
            text,
        )
        self.assertNotIn(
            "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';",
            text,
        )
        self.assertIn("import { cursor } from 'uci';", text)
        for forbidden in (
            "hotspot-ufi.uc",
            "/opt/nx-e5/nx-hotspot.uc",
            "loadfile(",
            "/etc/config/wireless",
            "network.wireless",
            "wifi reload",
            "ubus",
            "hostapd",
            "system(",
            "/etc/init.d/",
            "(?:",
        ):
            self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
