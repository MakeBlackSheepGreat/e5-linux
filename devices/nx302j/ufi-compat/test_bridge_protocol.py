from __future__ import annotations

import base64
import json
import os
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


def wifi_snapshot(**overrides):
    wifi = {
        "ssid": SSID,
        "enabled": True,
        "up": True,
        "pending": False,
        "state": "on",
        "error": None,
        "channel": 36,
        "freq": 5180,
        "band": "5G",
        "secured": True,
        "hidden": False,
        "qr_revision": "fixture",
    }
    wifi.update(overrides)
    return {"known": True, "wifi": wifi, "clients": []}


def form_fixture(**overrides):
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
class BridgeHarnessCase(unittest.TestCase):
    maxDiff = None

    def run_bridge(
        self,
        request,
        *,
        snapshot=None,
        key=PASSWORD,
        responses=None,
        owner=None,
        raw_input=None,
    ):
        owner_options = dict(owner or {})
        configured = {}
        if snapshot is not None:
            configured["GET /snapshot"] = snapshot
        if key is not None:
            configured["GET /wifi-key"] = {"available": True, "key": key}
        configured.update(responses or {})
        owner_options["responses"] = configured
        if raw_input is None:
            raw_input = json.dumps(request, ensure_ascii=False).encode("utf-8")

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            scenario_path = base / "scenario.json"
            trace_path = base / "trace.json"
            scenario = {
                "owner": owner_options,
                "traceFile": str(trace_path),
            }
            scenario_path.write_text(
                json.dumps(scenario, ensure_ascii=False),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [NODE, str(HARNESS), str(BRIDGE), str(scenario_path)],
                input=raw_input,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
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

    def assert_failure_without_writes(self, result, trace, message):
        self.assertIs(result["ok"], False)
        self.assertEqual(result["error"], message)
        self.assertFalse(
            [call for call in trace["ownerCalls"] if call["method"] == "POST"],
            trace["ownerCalls"],
        )


class FieldDiscoveryTests(BridgeHarnessCase):
    def test_5g_secured_reports_real_hostapd_and_owner_key(self):
        result, trace = self.run_bridge(
            {"op": "fields"},
            snapshot=wifi_snapshot(),
        )
        self.assertIs(result["ok"], True)
        data = result["data"]
        self.assertEqual(data["WiFiModuleSwitch"], "1")
        self.assertEqual(data["ResponseList"], [{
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
        }])
        self.assertEqual(
            [(call["method"], call["path"]) for call in trace["ownerCalls"]],
            [("GET", "/snapshot"), ("GET", "/wifi-key")],
        )
        self.assertEqual(len(trace["loadCalls"]), 1)
        self.assertEqual(
            trace["loadCalls"][0]["path"],
            "/usr/libexec/unisoc-modem/hotspot-ufi.uc",
        )

    def test_2g_open_never_reads_wifi_key(self):
        result, trace = self.run_bridge(
            {"op": "fields"},
            snapshot=wifi_snapshot(
                ssid="NX302J-OPEN",
                band="2G",
                channel=6,
                freq=2437,
                secured=False,
                hidden=True,
            ),
            key=None,
        )
        self.assertIs(result["ok"], True)
        point = result["data"]["ResponseList"][0]
        self.assertEqual(point["ChipIndex"], "0")
        self.assertEqual(point["AuthMode"], "OPEN")
        self.assertEqual(point["Password"], "")
        self.assertEqual(point["ApBroadcastDisabled"], "1")
        self.assertEqual(
            [(call["method"], call["path"]) for call in trace["ownerCalls"]],
            [("GET", "/snapshot")],
        )

    def test_secured_snapshot_without_readable_key_reports_blank_password(self):
        result, trace = self.run_bridge(
            {"op": "fields"},
            snapshot=wifi_snapshot(),
            key=None,
        )
        self.assertIs(result["ok"], True)
        point = result["data"]["ResponseList"][0]
        self.assertEqual(point["AuthMode"], "WPA2PSK")
        self.assertEqual(point["Password"], "")
        self.assertEqual(
            [(call["method"], call["path"]) for call in trace["ownerCalls"]],
            [("GET", "/snapshot"), ("GET", "/wifi-key")],
        )

    def test_down_hostapd_is_reported_off_even_when_owner_fields_claim_enabled(self):
        result, _trace = self.run_bridge(
            {"op": "fields"},
            snapshot=wifi_snapshot(
                up=False,
                enabled=True,
                state="on",
            ),
        )
        self.assertEqual(result["data"]["WiFiModuleSwitch"], "0")
        self.assertEqual(result["data"]["ResponseList"][0]["AccessPointSwitchStatus"], "0")

    def test_band_falls_back_to_owner_channel_when_hostapd_is_down(self):
        for channel, expected in ((6, "0"), (36, "1")):
            with self.subTest(channel=channel):
                result, _trace = self.run_bridge(
                    {"op": "fields"},
                    snapshot=wifi_snapshot(
                        up=False,
                        band=None,
                        freq=None,
                        channel=channel,
                    ),
                )
                self.assertEqual(result["data"]["ResponseList"][0]["ChipIndex"], expected)

    def test_unavailable_owner_returns_empty_state(self):
        for owner in (
            {"loadThrows": True},
            {"factoryNotFunction": True},
            {"factoryReturnsNull": True},
            {"throwOn": ["GET /snapshot"]},
        ):
            with self.subTest(owner=owner):
                result, trace = self.run_bridge(
                    {"op": "fields"},
                    snapshot=wifi_snapshot(),
                    owner=owner,
                )
                self.assertEqual(result, {
                    "ok": True,
                    "data": {
                        "WiFiModuleSwitch": "0",
                        "ResponseList": [],
                    },
                })
                self.assertEqual(len(trace["loadCalls"]), 1)
                self.assertFalse(
                    [
                        call for call in trace["ownerCalls"]
                        if call["path"] == "/wifi-key"
                    ],
                )

    def test_unconfigured_snapshot_returns_empty_state(self):
        result, trace = self.run_bridge(
            {"op": "fields"},
            snapshot={"known": False, "wifi": {"ssid": None, "up": False}},
        )
        self.assertEqual(result["data"], {
            "WiFiModuleSwitch": "0",
            "ResponseList": [],
        })
        self.assertEqual(
            [(call["method"], call["path"]) for call in trace["ownerCalls"]],
            [("GET", "/snapshot")],
        )


class ConfigureTests(BridgeHarnessCase):
    def test_change_ssid_only_does_not_rewrite_unchanged_password(self):
        result, trace = self.run_bridge(
            {"op": "action", "form": form_fixture(SSID="NX302J-C13-NEW")},
            snapshot=wifi_snapshot(),
            responses={
                "POST /settings/hotspot": [{"ok": True}],
            },
        )
        self.assertEqual(result, {
            "ok": True,
            "data": {"result": "success", "applied": ["ssid"]},
        })
        writes = [call for call in trace["ownerCalls"] if call["method"] == "POST"]
        self.assertEqual(writes, [{
            "method": "POST",
            "path": "/settings/hotspot",
            "body": {"id": "ssid", "value": "NX302J-C13-NEW"},
        }])

    def test_change_password_only_posts_key_with_plain_key(self):
        result, trace = self.run_bridge(
            {"op": "action", "form": form_fixture(Password=B64_NEW_PASSWORD)},
            snapshot=wifi_snapshot(),
            responses={
                "POST /settings/hotspot": [{"ok": True}],
            },
        )
        self.assertEqual(result, {
            "ok": True,
            "data": {"result": "success", "applied": ["key"]},
        })
        writes = [call for call in trace["ownerCalls"] if call["method"] == "POST"]
        self.assertEqual(writes, [{
            "method": "POST",
            "path": "/settings/hotspot",
            "body": {"id": "key", "value": NEW_PASSWORD},
        }])
        self.assertNotIn(NEW_PASSWORD, json.dumps(result))
        self.assertNotIn(B64_NEW_PASSWORD, json.dumps(result))

    def test_change_ssid_and_password_together_writes_ssid_then_key(self):
        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": form_fixture(
                    SSID="NX302J-BOTH-NEW",
                    Password=B64_NEW_PASSWORD,
                ),
            },
            snapshot=wifi_snapshot(),
            responses={
                "POST /settings/hotspot": [{"ok": True}, {"ok": True}],
            },
        )
        self.assertEqual(result["data"], {
            "result": "success",
            "applied": ["ssid", "key"],
        })
        writes = [call["body"] for call in trace["ownerCalls"] if call["method"] == "POST"]
        self.assertEqual(writes, [
            {"id": "ssid", "value": "NX302J-BOTH-NEW"},
            {"id": "key", "value": NEW_PASSWORD},
        ])

    def test_unchanged_secured_values_are_an_honest_noop(self):
        result, trace = self.run_bridge(
            {"op": "action", "form": form_fixture()},
            snapshot=wifi_snapshot(),
        )
        self.assertEqual(result, {
            "ok": True,
            "data": {"result": "success", "applied": []},
        })
        self.assertFalse(
            [call for call in trace["ownerCalls"] if call["method"] == "POST"],
        )

    def test_password_failure_rolls_back_changed_ssid(self):
        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": form_fixture(
                    SSID="NX302J-BOTH-NEW",
                    Password=B64_NEW_PASSWORD,
                ),
            },
            snapshot=wifi_snapshot(),
            responses={
                "POST /settings/hotspot": [
                    {"ok": True},
                    {"status": 503, "ok": False, "error": "热点配置重载未确认"},
                    {"ok": True},
                ],
            },
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "热点配置重载未确认",
        })
        writes = [call["body"] for call in trace["ownerCalls"] if call["method"] == "POST"]
        self.assertEqual(writes, [
            {"id": "ssid", "value": "NX302J-BOTH-NEW"},
            {"id": "key", "value": NEW_PASSWORD},
            {"id": "ssid", "value": SSID},
        ])

    def test_failed_ssid_rollback_is_reported_as_unconfirmed(self):
        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": form_fixture(
                    SSID="NX302J-BOTH-NEW",
                    Password=B64_NEW_PASSWORD,
                ),
            },
            snapshot=wifi_snapshot(),
            responses={
                "POST /settings/hotspot": [
                    {"ok": True},
                    {"status": 503, "ok": False, "error": "热点配置重载未确认"},
                    {"status": 503, "ok": False, "error": "热点名称未在无线接口生效"},
                ],
            },
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "热点密码更新失败，名称回退未确认",
        })
        self.assertEqual(
            len([call for call in trace["ownerCalls"] if call["method"] == "POST"]),
            3,
        )

    def test_password_failure_without_rename_does_not_roll_back_ssid(self):
        result, trace = self.run_bridge(
            {"op": "action", "form": form_fixture(Password=B64_NEW_PASSWORD)},
            snapshot=wifi_snapshot(),
            responses={
                "POST /settings/hotspot": [
                    {"status": 503, "ok": False, "error": "热点配置正忙"},
                ],
            },
        )
        self.assertEqual(result, {"ok": False, "error": "热点配置正忙"})
        self.assertEqual(
            [call["body"] for call in trace["ownerCalls"] if call["method"] == "POST"],
            [{"id": "key", "value": NEW_PASSWORD}],
        )

    def test_ssid_failure_stops_before_password_write(self):
        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": form_fixture(
                    SSID="NX302J-BOTH-NEW",
                    Password=B64_NEW_PASSWORD,
                ),
            },
            snapshot=wifi_snapshot(),
            responses={
                "POST /settings/hotspot": [
                    {"status": 503, "ok": False, "error": "热点名称未在无线接口生效"},
                ],
            },
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "热点名称未在无线接口生效",
        })
        self.assertEqual(
            [call["body"] for call in trace["ownerCalls"] if call["method"] == "POST"],
            [{"id": "ssid", "value": "NX302J-BOTH-NEW"}],
        )

    def test_owner_error_echoing_password_is_redacted(self):
        for echoed in (NEW_PASSWORD, B64_NEW_PASSWORD):
            with self.subTest(echoed="raw" if echoed == NEW_PASSWORD else "base64"):
                result, _trace = self.run_bridge(
                    {"op": "action", "form": form_fixture(Password=B64_NEW_PASSWORD)},
                    snapshot=wifi_snapshot(),
                    responses={
                        "POST /settings/hotspot": [{
                            "status": 503,
                            "ok": False,
                            "error": "rejected " + echoed,
                        }],
                    },
                )
                self.assertEqual(result, {
                    "ok": False,
                    "error": "热点密码更新失败",
                })
                serialized = json.dumps(result, ensure_ascii=False)
                self.assertNotIn(NEW_PASSWORD, serialized)
                self.assertNotIn(B64_NEW_PASSWORD, serialized)

    def test_open_hotspot_allows_ssid_change_without_password(self):
        form = form_fixture(
            SSID="NX302J-OPEN-NEW",
            AuthMode="OPEN",
            EncrypType="NONE",
            ChipIndex="0",
        )
        del form["Password"]
        result, trace = self.run_bridge(
            {"op": "action", "form": form},
            snapshot=wifi_snapshot(secured=False, band="2G", channel=6, freq=2437),
            key=None,
            responses={
                "POST /settings/hotspot": [{"ok": True}],
            },
        )
        self.assertEqual(result, {
            "ok": True,
            "data": {"result": "success", "applied": ["ssid"]},
        })
        self.assertEqual(
            [call["body"] for call in trace["ownerCalls"] if call["method"] == "POST"],
            [{"id": "ssid", "value": "NX302J-OPEN-NEW"}],
        )

    def test_validation_rejects_unsupported_or_malformed_fields_without_writes(self):
        cases = []

        def add(label, message, form=None, snapshot=None):
            request_form = form_fixture() if form is None else form
            cases.append((label, message, request_form, snapshot or wifi_snapshot()))

        add("unknown", "包含不支持的热点字段", form_fixture(GuestEnable="0"))
        for label, ssid in (
            ("empty-ssid", ""),
            ("long-ssid", "A" * 33),
            ("padded-ssid", " " + SSID),
            ("control-ssid", "BAD\x01NAME"),
        ):
            add(label, "热点名称无效", form_fixture(SSID=ssid))
        for label, mode in (
            ("missing-mode", None),
            ("wpa3", "WPA3PSK"),
            ("switch-open-to-wpa2", "WPA2PSK"),
        ):
            form = form_fixture(AuthMode=mode)
            if label == "switch-open-to-wpa2":
                add(label, "热点认证方式切换不受支持", form, wifi_snapshot(secured=False))
            else:
                add(label, "热点认证方式无效", form)
        add(
            "wrong-encryption",
            "热点加密方式不受支持",
            form_fixture(EncrypType="TKIP"),
        )
        for label, password in (
            ("missing-password", None),
            ("empty-password", ""),
            ("invalid-base64", "***"),
            ("short-password", base64.b64encode(b"short").decode("ascii")),
            ("long-password", base64.b64encode(b"A" * 64).decode("ascii")),
            ("control-password", base64.b64encode(b"abcdefg\x01h").decode("ascii")),
            ("padded-password", base64.b64encode(b" abcdefgh ").decode("ascii")),
            ("noncanonical-base64", "Zh=="),
        ):
            form = form_fixture(Password=password)
            if password is None:
                del form["Password"]
            add(label, "热点密码格式无效", form)
        add(
            "open-password",
            "开放热点不接受密码",
            form_fixture(AuthMode="OPEN", EncrypType="NONE"),
            wifi_snapshot(secured=False),
        )
        add(
            "max-clients",
            "最大客户端数不支持修改",
            form_fixture(ApMaxStationNumber="10"),
        )
        add(
            "broadcast-value",
            "广播状态无效",
            form_fixture(ApBroadcastDisabled="2"),
        )
        add(
            "hidden-ssid",
            "隐藏 SSID 不支持修改",
            form_fixture(ApBroadcastDisabled="1"),
        )
        add(
            "isolate",
            "客户端隔离不支持修改",
            form_fixture(ApIsolate="1"),
        )
        add(
            "band",
            "无线频段切换不受支持",
            form_fixture(ChipIndex="0"),
        )
        add(
            "ap-index",
            "热点索引无效",
            form_fixture(AccessPointIndex="1"),
        )

        for label, message, form, snapshot in cases:
            with self.subTest(label=label):
                result, trace = self.run_bridge(
                    {"op": "action", "form": form},
                    snapshot=snapshot,
                )
                self.assert_failure_without_writes(result, trace, message)

    def test_owner_unavailable_during_configure_fails_without_write(self):
        result, trace = self.run_bridge(
            {"op": "action", "form": form_fixture(SSID="NX302J-NEW")},
            owner={"loadThrows": True},
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "No hotspot configured",
        })
        self.assertFalse(
            [call for call in trace["ownerCalls"] if call["method"] == "POST"],
        )


class SwitchTests(BridgeHarnessCase):
    def test_module_switch_calls_owner_with_boolean(self):
        for option, expected in (("1", True), ("0", False), (1, True), (0, False)):
            with self.subTest(option=option):
                result, trace = self.run_bridge(
                    {
                        "op": "action",
                        "form": {
                            "action": "switchWiFiModule",
                            "SwitchOption": option,
                        },
                    },
                    responses={"POST /wifi": [{"ok": True}]},
                )
                self.assertEqual(result, {
                    "ok": True,
                    "data": {"result": "success"},
                })
                self.assertEqual(trace["ownerCalls"], [{
                    "method": "POST",
                    "path": "/wifi",
                    "body": {"on": expected},
                }])

    def test_module_switch_invalid_or_failed_does_not_claim_success(self):
        for option in (None, "", "2", "on"):
            with self.subTest(option=option):
                result, trace = self.run_bridge(
                    {
                        "op": "action",
                        "form": {
                            "action": "switchWiFiModule",
                            "SwitchOption": option,
                        },
                    },
                    responses={"POST /wifi": [{"ok": True}]},
                )
                self.assertEqual(result, {
                    "ok": False,
                    "error": "热点开关参数无效",
                })
                self.assertEqual(trace["ownerCalls"], [])

        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": {"action": "switchWiFiModule", "SwitchOption": "1"},
            },
            responses={
                "POST /wifi": [{
                    "status": 503,
                    "ok": False,
                    "error": "热点开启未确认",
                }],
            },
        )
        self.assertEqual(result, {"ok": False, "error": "热点开启未确认"})
        self.assertEqual(len(trace["ownerCalls"]), 1)

    def test_chip_switch_matching_current_band_starts_owner(self):
        cases = (
            ("chip2", wifi_snapshot(band="5G", channel=36, freq=5180), True),
            ("chip1", wifi_snapshot(band="2G", channel=6, freq=2437), True),
            ("chip2", wifi_snapshot(up=False, band="5G", channel=36, freq=5180), False),
        )
        for chip, snapshot, _up in cases:
            with self.subTest(chip=chip, up=snapshot["wifi"]["up"]):
                result, trace = self.run_bridge(
                    {
                        "op": "action",
                        "form": {
                            "action": "switchWiFiChip",
                            "ChipEnum": chip,
                            "GuestEnable": "0",
                        },
                    },
                    snapshot=snapshot,
                    responses={"POST /wifi": [{"ok": True}]},
                )
                self.assertEqual(result, {
                    "ok": True,
                    "data": {"result": "success"},
                })
                self.assertEqual(
                    [(call["method"], call["path"], call["body"]) for call in trace["ownerCalls"]],
                    [
                        ("GET", "/snapshot", {}),
                        ("POST", "/wifi", {"on": True}),
                    ],
                )

    def test_chip_switch_mismatch_is_rejected_without_owner_write(self):
        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": {
                    "action": "switchWiFiChip",
                    "ChipEnum": "chip1",
                    "GuestEnable": "0",
                },
            },
            snapshot=wifi_snapshot(band="5G"),
            responses={"POST /wifi": [{"ok": True}]},
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "无线频段切换不受支持",
        })
        self.assertEqual(
            [(call["method"], call["path"]) for call in trace["ownerCalls"]],
            [("GET", "/snapshot")],
        )

    def test_chip_switch_rejects_invalid_chip_unknown_config_and_owner_failure(self):
        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": {"action": "switchWiFiChip", "ChipEnum": "chip3"},
            },
            snapshot=wifi_snapshot(),
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "无线频段参数无效",
        })
        self.assertEqual(trace["ownerCalls"], [])

        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": {"action": "switchWiFiChip", "ChipEnum": "chip2"},
            },
            snapshot={"known": False, "wifi": {"ssid": None, "up": False}},
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "No hotspot configured",
        })
        self.assertEqual(len(trace["ownerCalls"]), 1)

        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": {"action": "switchWiFiChip", "ChipEnum": "chip2"},
            },
            snapshot=wifi_snapshot(),
            responses={
                "POST /wifi": [{
                    "status": 503,
                    "ok": False,
                    "error": "热点开启未确认",
                }],
            },
        )
        self.assertEqual(result, {"ok": False, "error": "热点开启未确认"})
        self.assertEqual(
            [call["path"] for call in trace["ownerCalls"]],
            ["/snapshot", "/wifi"],
        )


class DispatchAndErrorTests(BridgeHarnessCase):
    def test_invalid_requests_are_rejected_before_owner_access(self):
        cases = (
            ("empty", b"", "NX302J 热点兼容层收到无效请求"),
            ("bad-json", b"{", "NX302J 热点兼容层收到无效请求"),
            ("array", b"[]", "NX302J 热点兼容层收到无效请求"),
            ("null", b"null", "NX302J 热点兼容层收到无效请求"),
            ("unsupported-op", b'{"op":"other"}', "NX302J 热点兼容层收到无效请求"),
            ("array-form", b'{"op":"action","form":[]}', "NX302J 热点操作参数无效"),
            ("nul", b'{"op":"fields"}\x00', "NX302J 热点兼容层收到无效请求"),
        )
        for label, raw, message in cases:
            with self.subTest(label=label):
                result, trace = self.run_bridge(
                    None,
                    snapshot=wifi_snapshot(),
                    raw_input=raw,
                )
                self.assertEqual(result, {"ok": False, "error": message})
                self.assertEqual(trace["ownerCalls"], [])

    def test_oversized_request_is_rejected(self):
        raw = b'{"op":"fields","padding":"' + b"A" * 32768 + b'"}'
        result, trace = self.run_bridge(
            None,
            snapshot=wifi_snapshot(),
            raw_input=raw,
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "NX302J 热点兼容层收到无效请求",
        })
        self.assertEqual(trace["ownerCalls"], [])

    def test_unknown_action_is_rejected_without_owner_access(self):
        result, trace = self.run_bridge(
            {"op": "action", "form": {"action": "unknown"}},
            snapshot=wifi_snapshot(),
        )
        self.assertEqual(result, {
            "ok": False,
            "error": "不支持的热点操作",
        })
        self.assertEqual(trace["ownerCalls"], [])

    def test_owner_exception_and_unsafe_error_text_use_safe_fallbacks(self):
        result, trace = self.run_bridge(
            {
                "op": "action",
                "form": {"action": "switchWiFiModule", "SwitchOption": "1"},
            },
            owner={"throwOn": ["POST /wifi"]},
        )
        self.assertEqual(result, {"ok": False, "error": "热点开启未确认"})
        self.assertEqual(len(trace["ownerCalls"]), 1)

        for bad_error, expected in (
            ("bad\nline", "热点开启未确认"),
            ("x" * 201, "热点开启未确认"),
            (None, "热点开启未确认"),
        ):
            with self.subTest(error=bad_error):
                result, _trace = self.run_bridge(
                    {
                        "op": "action",
                        "form": {"action": "switchWiFiModule", "SwitchOption": "1"},
                    },
                    responses={
                        "POST /wifi": [{
                            "status": 503,
                            "ok": False,
                            "error": bad_error,
                        }],
                    },
                )
                self.assertEqual(result, {"ok": False, "error": expected})

    def test_bridge_source_has_no_shared_wireless_or_service_control(self):
        text = BRIDGE.read_text(encoding="utf-8")
        for forbidden in (
            "/etc/config/wireless",
            "network.wireless",
            "wifi reload",
            "nmcli",
            "hostapd",
            "ubus",
            "system(",
            "/etc/init.d/",
        ):
            self.assertNotIn(forbidden, text.lower(), forbidden)
        self.assertIn("/usr/libexec/unisoc-modem/hotspot-ufi.uc", text)
        self.assertNotIn("(?:", text, "libucode rejects non-capturing regex groups")
        self.assertNotIn("undef", text)


if __name__ == "__main__":
    unittest.main()
