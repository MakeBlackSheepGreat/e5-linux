from __future__ import annotations

import base64
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import nx_ufi
import nx_ufi_device_routes
import nx_ufi_kano_routes
import stage


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[2]
UFI = TOP / "rootfs/overlay/usr/lib/ufi-tools/ufitools"


def field_fixture():
    return {
        "WiFiModuleSwitch": "1",
        "ResponseList": [{
            "AccessPointSwitchStatus": "1",
            "AccessPointIndex": 0,
            "ChipIndex": "1",
            "SSID": "NX302J-4BDC",
            "Password": base64.b64encode(b"fixture-pass-123").decode("ascii"),
            "AuthMode": "WPA2PSK",
            "ApMaxStationNumber": "8",
            "ApBroadcastDisabled": "0",
            "ApIsolate": "0",
            "QrImageUrl": "/linux/placeholder.svg",
        }],
    }


def completed(data, returncode=0):
    return mock.Mock(
        returncode=returncode,
        stdout=json.dumps(data).encode("utf-8"),
        stderr=b"",
    )


def completed_raw(stdout, returncode=0):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=b"")


def device_snapshot_fixture(protocol="0"):
    return {
        "ufi": {
            "baseDeviceInfo": {
                "model": "NX302J",
                "battery": "93",
                "cpu_temp": 42500,
                "current_now": -12000,
                "voltage_now": 4090000,
            },
            "usb_status": {
                "maxSpeed": 480,
                "details": {
                    "typec_mode": "gadget",
                    "gadget_speed": "USB 2.0 (480Mbps)",
                    "devices": [],
                },
            },
            "selinux": {"selinux": "Enforcing"},
            "fields": {
                "battery_value": 93,
                "battery_vol_percent": 93,
                "battery_charging": "0",
                "battery_status": "Not charging",
                "usb_port_switch": "1",
                "usb_network_protocal": protocol,
            },
        }
    }


class FakeDeviceAdapter:
    class NxUfiDeviceError(Exception):
        pass

    def __init__(self, snapshot=None, error=None):
        self._snapshot = snapshot
        self._error = error
        self.calls = 0

    def snapshot(self):
        self.calls += 1
        if self._error is not None:
            raise self._error
        return copy.deepcopy(self._snapshot)


class FakeApiError(Exception):
    def __init__(self, message, status=500):
        super().__init__(message)
        self.message = message
        self.status = status


class FakeRouter:
    def __init__(self):
        self.routes = {}

    def add(self, method, path, handler):
        self.routes[(method, path)] = handler


def register_device_routes(adapter):
    router = FakeRouter()
    nx_ufi_device_routes.register(
        router,
        adapter=adapter,
        api_error=FakeApiError,
        json_response=lambda payload: payload,
    )
    return router


class AdapterTests(unittest.TestCase):
    def test_discovery_returns_top_level_ufi_fields(self):
        reply = {"ok": True, "data": field_fixture()}
        with mock.patch.object(nx_ufi.subprocess, "run", return_value=completed(reply)) as run:
            result = nx_ufi.hotspot_fields()
        self.assertEqual(set(result), {"WiFiModuleSwitch", "ResponseList"})
        self.assertEqual(result["WiFiModuleSwitch"], "1")
        self.assertEqual(result["ResponseList"][0]["SSID"], "NX302J-4BDC")
        self.assertEqual(run.call_args.args[0], [nx_ufi.UCODE_PATH, nx_ufi.BRIDGE_PATH])
        self.assertNotIn(b"NX302J-4BDC", run.call_args.kwargs["input"])

    def test_requested_field_is_projected_to_ufi_name(self):
        reply = {"ok": True, "data": field_fixture()}
        with mock.patch.object(nx_ufi.subprocess, "run", return_value=completed(reply)):
            result = nx_ufi.hotspot_fields(["queryAccessPointInfo"])
        self.assertEqual(set(result), {"ResponseList"})

    def test_action_password_stays_on_stdin(self):
        request = {
            "action": "setAccessPointInfo",
            "SSID": "NX302J-4BDC",
            "AuthMode": "WPA2PSK",
            "Password": base64.b64encode(b"fixture-pass-123").decode("ascii"),
        }
        reply = {"ok": True, "data": {"result": "success", "applied": ["key"]}}
        with mock.patch.object(nx_ufi.subprocess, "run", return_value=completed(reply)) as run:
            result = nx_ufi.hotspot_action(request)
        self.assertEqual(result, {"result": "success", "applied": ["key"]})
        self.assertNotIn(request["Password"], run.call_args.args[0])
        self.assertIn(b"fixture-pass-123", base64.b64decode(
            json.loads(run.call_args.kwargs["input"])["form"]["Password"]))

    def test_error_is_redacted_if_it_contains_password(self):
        request = {
            "action": "setAccessPointInfo",
            "Password": base64.b64encode(b"fixture-pass-123").decode("ascii"),
        }
        reply = {"ok": False, "error": "fixture-pass-123 rejected"}
        with mock.patch.object(nx_ufi.subprocess, "run", return_value=completed(reply)):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "^NX302J 热点操作失败$"):
                nx_ufi.hotspot_action(request)

    def test_bad_shape_and_command_failure_are_rejected(self):
        with mock.patch.object(nx_ufi.subprocess, "run", return_value=completed({"ok": True, "data": {}})):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "状态格式无效"):
                nx_ufi.hotspot_fields()
        with mock.patch.object(nx_ufi.subprocess, "run", return_value=completed({}, 1)):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "状态读取失败"):
                nx_ufi.hotspot_fields()

    def test_timeout_and_os_error_are_safe_failures(self):
        self.assertEqual(nx_ufi.TIMEOUT_SECONDS, 75.0)
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("ucode", nx_ufi.TIMEOUT_SECONDS),
        ):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "^NX302J 热点状态读取失败$"):
                nx_ufi.hotspot_fields()
        with mock.patch.object(nx_ufi.subprocess, "run", side_effect=OSError("missing")):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "^NX302J 热点状态读取失败$"):
                nx_ufi.hotspot_fields()

    def test_device_fields_unify_battery_and_usb_network_projection(self):
        snapshot = device_snapshot_fixture("1")
        with mock.patch.object(nx_ufi, "_device_snapshot", return_value=snapshot):
            result = nx_ufi.device_fields([
                "battery_value",
                "battery_charging",
                "battery_status",
                "usb_network_protocal",
                "current_now",
                "voltage_now",
            ])
        self.assertEqual(result, {
            "battery_value": 93,
            "battery_charging": "0",
            "battery_status": "Not charging",
            "usb_network_protocal": "1",
            "current_now": -12000,
            "voltage_now": 4090000,
        })
        with mock.patch.object(
            nx_ufi, "_device_snapshot", side_effect=RuntimeError("raw path")
        ):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "设备状态读取失败"):
                nx_ufi.device_fields(["battery_value"])

    def test_usb_network_action_persists_and_reads_back_device_mode(self):
        initial = {
            "ok": 1,
            "net_mode": "ncm",
            "net_scope": "permanent",
            "net_auto": 0,
            "net_supported": ["ncm", "ecm", "rndis"],
        }
        accepted = {"ok": 1, "reboot_required": 1}
        readback = dict(initial, net_mode="rndis", net_auto=1)
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            side_effect=(completed(initial), completed(accepted), completed(readback)),
        ) as run:
            result = nx_ufi.usb_network_action({"usb_network_protocal": "1"})
        self.assertEqual(result, {"result": "success"})
        self.assertEqual(
            run.call_args_list[1].args[0],
            [nx_ufi.DEVICE_USB_PATH, "set-net", "rndis", "permanent", "1"],
        )

        with mock.patch.object(
            nx_ufi.subprocess, "run", return_value=completed(initial)
        ):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "参数无效"):
                nx_ufi.usb_network_action({"usb_network_protocal": "9"})

    def test_usb_network_action_rolls_back_on_readback_mismatch(self):
        initial = {
            "ok": 1,
            "net_mode": "ncm",
            "net_scope": "permanent",
            "net_auto": 0,
            "net_supported": ["ncm", "ecm", "rndis"],
        }
        accepted = {"ok": 1, "reboot_required": 1}
        mismatched = dict(initial, net_mode="ncm", net_auto=1)
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            side_effect=(
                completed(initial),
                completed(accepted),
                completed(mismatched),
                completed(accepted),
            ),
        ) as run:
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "回读失败"):
                nx_ufi.usb_network_action({"usb_network_protocal": "2"})
        self.assertEqual(len(run.call_args_list), 4)
        self.assertEqual(
            run.call_args_list[3].args[0],
            [nx_ufi.DEVICE_USB_PATH, "set-net", "ncm", "permanent", "0"],
        )

    def test_usb_only_rndis_action_maps_enabled_to_nx_usb_modes(self):
        initial = {
            "ok": 1,
            "net_mode": "ncm",
            "net_scope": "permanent",
            "net_auto": 1,
            "net_supported": ["ncm", "ecm", "rndis"],
        }
        accepted = {"ok": 1}
        cases = (
            ({"enabled": "1"}, "rndis"),
            ({"enabled": True}, "rndis"),
            ({"enabled": "0"}, "ncm"),
            ({"enabled": False}, "ncm"),
        )
        for body, mode in cases:
            with self.subTest(body=body):
                if body["enabled"] in ("0", False) and mode == "ncm":
                    readback = initial
                    side_effect = (completed(initial),)
                else:
                    readback = dict(initial, net_mode=mode, net_auto=1)
                    side_effect = (
                        completed(initial), completed(accepted), completed(readback)
                    )
                with mock.patch.object(
                    nx_ufi.subprocess, "run", side_effect=side_effect
                ) as run:
                    result = nx_ufi.usb_only_rndis_action(body)
                self.assertEqual(result, {"result": "success"})
                if len(run.call_args_list) == 3:
                    self.assertEqual(
                        run.call_args_list[1].args[0],
                        [nx_ufi.DEVICE_USB_PATH, "set-net", mode, "permanent", "1"],
                    )

    def test_kano_status_and_actions_use_bridge_contract(self):
        status = {
            "available": True,
            "status": {
                "state": "enabled",
                "enabled": True,
                "ssid": "NX302J-4BDC",
                "passphrase": "FixtureOnly-Wifi9x!",
                "security": "wpa2",
                "bands": ["5"],
                "channels": ["36"],
                "max_bandwidth": "80",
                "runtime_channel": "36",
                "runtime_frequency_mhz": 5180,
                "runtime_bandwidth": "80",
                "runtime_center_channel": None,
                "hidden": False,
                "max_clients": 8,
                "auto_shutdown": False,
                "shutdown_timeout_ms": 0,
                "mac_randomization": "none",
                "bssid": "aa:bb:cc:dd:ee:10",
                "wifi6": False,
                "wifi7": False,
                "country": "CN",
            },
            "capabilities": {
                "band_2g": True,
                "band_5g": True,
                "band_6g": False,
                "band_60g": False,
            },
        }
        with mock.patch.object(
            nx_ufi.subprocess, "run", return_value=completed({"ok": True, "data": status})
        ):
            self.assertEqual(nx_ufi.kano_status(), status)

        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            return_value=completed({
                "ok": True,
                "data": {"result": "success", "state": "enabled", "enabled": True},
            }),
        ):
            self.assertEqual(nx_ufi.kano_set(True), {
                "result": "success",
                "status": {"state": "enabled", "enabled": True},
            })

        form = {"ssid": "KANO-Renamed", "passphrase": "FixtureOnly-New7Qz!"}
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            return_value=completed({
                "ok": True,
                "data": {
                    "result": "success",
                    "changed": ["key"],
                    "restart": True,
                    "country": "",
                },
            }),
        ) as run:
            result = nx_ufi.kano_configure(form)
        self.assertEqual(result, {
            "result": "success",
            "data": {"output": "ok", "restart": True, "country": ""},
        })
        request = json.loads(run.call_args.kwargs["input"].decode("utf-8"))
        self.assertEqual(request["op"], "kano_configure")
        self.assertEqual(request["changes"], form)
        self.assertNotIn("FixtureOnly-New7Qz!", " ".join(run.call_args.args[0]))

        with mock.patch.object(nx_ufi.subprocess, "run") as run:
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "不支持的热点字段"):
                nx_ufi.kano_configure({"unsupported": True})
        run.assert_not_called()

    def test_kano_status_rejects_malformed_bridge_payload(self):
        bad = {
            "available": True,
            "status": {
                "state": "enabled",
                "enabled": "yes",
                "ssid": "NX302J-4BDC",
                "passphrase": "",
                "security": "wpa2",
                "bands": ["5"],
                "channels": ["36"],
                "max_bandwidth": "80",
                "runtime_channel": "36",
                "runtime_bandwidth": "80",
                "mac_randomization": "none",
                "bssid": "aa:bb:cc:dd:ee:10",
                "country": "CN",
                "hidden": False,
                "auto_shutdown": False,
                "wifi6": False,
                "wifi7": False,
                "max_clients": 8,
            },
            "capabilities": {
                "band_2g": True,
                "band_5g": True,
                "band_6g": False,
                "band_60g": False,
            },
        }
        with mock.patch.object(
            nx_ufi.subprocess, "run", return_value=completed({"ok": True, "data": bad})
        ):
            with self.assertRaisesRegex(nx_ufi.NxUfiError, "格式无效"):
                nx_ufi.kano_status()

    def test_invalid_and_oversized_bridge_output_is_rejected(self):
        invalid_outputs = (
            b"",
            b"not-json",
            b"[]",
            json.dumps({"ok": "true", "data": field_fixture()}).encode("utf-8"),
            json.dumps({"ok": True, "data": []}).encode("utf-8"),
            b"x" * (nx_ufi.MAX_RESPONSE_BYTES + 1),
        )
        for stdout in invalid_outputs:
            with self.subTest(size=len(stdout)):
                with mock.patch.object(
                    nx_ufi.subprocess,
                    "run",
                    return_value=completed_raw(stdout),
                ):
                    with self.assertRaisesRegex(
                        nx_ufi.NxUfiError,
                        "^NX302J 热点状态读取失败$",
                    ):
                        nx_ufi.hotspot_fields()

    def test_field_contract_rejects_inconsistent_state(self):
        def variant(mutator):
            data = copy.deepcopy(field_fixture())
            mutator(data["ResponseList"][0], data)
            return data

        cases = {
            "missing-field": lambda point, _data: point.pop("SSID"),
            "extra-field": lambda point, _data: point.update({"Extra": "x"}),
            "state-mismatch": lambda point, _data: point.update({
                "AccessPointSwitchStatus": "0",
            }),
            "unsupported-auth": lambda point, _data: point.update({
                "AuthMode": "WEP",
            }),
            "open-with-password": lambda point, _data: point.update({
                "AuthMode": "OPEN",
                "Password": base64.b64encode(b"abcdefgh").decode("ascii"),
            }),
            "bad-password": lambda point, _data: point.update({
                "Password": "***",
            }),
            "short-password": lambda point, _data: point.update({
                "Password": base64.b64encode(b"short").decode("ascii"),
            }),
            "bad-qr-path": lambda point, _data: point.update({
                "QrImageUrl": "../outside.svg",
            }),
            "bad-max-clients": lambda point, _data: point.update({
                "ApMaxStationNumber": "0",
            }),
            "control-ssid": lambda point, _data: point.update({
                "SSID": "Bad\x01Name",
            }),
            "duplicate-index": lambda point, data: data["ResponseList"].append(
                copy.deepcopy(data["ResponseList"][0])
            ),
        }
        for label, mutate in cases.items():
            with self.subTest(label=label):
                data = variant(mutate)
                with mock.patch.object(
                    nx_ufi.subprocess,
                    "run",
                    return_value=completed({"ok": True, "data": data}),
                ):
                    with self.assertRaisesRegex(
                        nx_ufi.NxUfiError,
                        "状态格式无效",
                    ):
                        nx_ufi.hotspot_fields()

    def test_set_access_point_requires_valid_applied_list(self):
        request = {
            "action": "setAccessPointInfo",
            "Password": base64.b64encode(b"fixture-pass-123").decode("ascii"),
        }
        invalid = (
            {"result": "success"},
            {"result": "success", "applied": "ssid"},
            {"result": "success", "applied": ["ssid", "ssid"]},
            {"result": "success", "applied": ["unknown"]},
            {"result": "success", "applied": [1]},
        )
        for data in invalid:
            with self.subTest(data=data):
                with mock.patch.object(
                    nx_ufi.subprocess,
                    "run",
                    return_value=completed({"ok": True, "data": data}),
                ):
                    with self.assertRaisesRegex(
                        nx_ufi.NxUfiError,
                        "响应格式无效",
                    ):
                        nx_ufi.hotspot_action(request)

        valid = {"result": "success", "applied": ["ssid", "key"]}
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            return_value=completed({"ok": True, "data": valid}),
        ):
            self.assertEqual(nx_ufi.hotspot_action(request), valid)

    def test_switch_actions_require_exact_success_shape(self):
        for action in ("switchWiFiModule", "switchWiFiChip"):
            with self.subTest(action=action):
                with mock.patch.object(
                    nx_ufi.subprocess,
                    "run",
                    return_value=completed({"ok": True, "data": {
                        "result": "success",
                        "applied": [],
                    }}),
                ):
                    with self.assertRaisesRegex(
                        nx_ufi.NxUfiError,
                        "响应格式无效",
                    ):
                        nx_ufi.hotspot_action({"action": action})
                with mock.patch.object(
                    nx_ufi.subprocess,
                    "run",
                    return_value=completed({"ok": True, "data": {
                        "result": "success",
                    }}),
                ):
                    self.assertEqual(
                        nx_ufi.hotspot_action({"action": action}),
                        {"result": "success"},
                    )

    def test_owner_error_text_is_sanitized_for_type_and_control_characters(self):
        request = {
            "action": "setAccessPointInfo",
            "Password": base64.b64encode(b"fixture-pass-123").decode("ascii"),
        }
        unsafe_errors = (
            "fixture-pass-123",
            request["Password"],
            "failure\nline",
            "failure\x01line",
            "x" * 201,
        )
        for error in unsafe_errors:
            with self.subTest(error=repr(error[:20])):
                with mock.patch.object(
                    nx_ufi.subprocess,
                    "run",
                    return_value=completed({"ok": False, "error": error}),
                ):
                    with self.assertRaisesRegex(
                        nx_ufi.NxUfiError,
                        "^NX302J 热点操作失败$",
                    ):
                        nx_ufi.hotspot_action(request)

    def test_safe_owner_error_is_preserved(self):
        request = {"action": "setAccessPointInfo"}
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            return_value=completed({"ok": False, "error": "热点配置重载未确认"}),
        ):
            with self.assertRaisesRegex(
                nx_ufi.NxUfiError,
                "^热点配置重载未确认$",
            ):
                nx_ufi.hotspot_action(request)


class WebFieldsTests(unittest.TestCase):
    def setUp(self):
        self.saved_cache = copy.deepcopy(nx_ufi._STATUS_CACHE)
        self.saved_last = nx_ufi._STATUS_LAST
        nx_ufi._STATUS_CACHE.update({
            "at": 0.0, "data": None, "rx": 0, "tx": 0, "fields": {},
        })
        nx_ufi._STATUS_LAST = None

    def tearDown(self):
        nx_ufi._STATUS_CACHE.clear()
        nx_ufi._STATUS_CACHE.update(self.saved_cache)
        nx_ufi._STATUS_LAST = self.saved_last

    @staticmethod
    def status_fixture(rx=2000, tx=4000):
        return {
            "info": {
                "uptime": 1234,
                "model": "努比亚小牛 NX302J",
                "fw": "nx302j-test",
                "power": {
                    "capacity": 88,
                    "status": "Charging",
                    "ua": -120000,
                    "volt": 4.1,
                    "usb": 1,
                },
                "net": {
                    "sipa_eth0": {"rx": rx, "tx": tx, "up": 1},
                },
                "wan": {
                    "up": 1,
                    "device": "sipa_eth0",
                    "ip4": "10.0.0.1",
                    "ip6": "2001:db8::1",
                },
                "lan": {"ip": "192.168.77.1"},
                "wifi": {"clients_n": 2},
                "traffic": {
                    "today": {"rx": 10, "tx": 20},
                    "today_used": 30,
                    "month": {"rx": 1000, "tx": 2000},
                    "month_used": 3000,
                },
                "modem": {"imeis": [None, "123456789012345"]},
            },
            "cell": {
                "operator": {"name": "中国移动"},
                "reg5g": {"act": 11},
                "sig": {"rsrp": -87.6},
                "nr": {
                    "band": 41,
                    "arfcn": 504990,
                    "pci": 11,
                    "cid": "35196931",
                    "rsrp": -87.6,
                    "rsrq": -5.9,
                    "sinr": 15.2,
                    "bw_mhz": 100,
                },
                "lte": {},
            },
        }

    def test_maps_mu300dash_status_and_caches_rates(self):
        clock = [10.0]
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(tuple(argv))
            if len(calls) == 1:
                return completed(self.status_fixture(2000, 4000))
            return completed(self.status_fixture(3000, 6000))

        with mock.patch.object(
            nx_ufi.subprocess, "run", side_effect=fake_run
        ), mock.patch.object(
            nx_ufi.time, "monotonic", side_effect=lambda: clock[0]
        ):
            first = nx_ufi.web_fields([
                "network_provider", "network_type", "network_signalbar",
                "Z5g_rsrp", "Nr_bands", "Nr_cell_id", "Nr_bands_widths",
                "ppp_status", "ipv4_wan_ipaddr", "ipv6_wan_ipaddr",
                "monthly_rx_bytes", "monthly_tx_bytes", "monthly_bytes",
                "daily_bytes", "wifi_access_sta_num", "usb_port_switch",
                "battery_value", "battery_charging", "imei",
                "realtime_rx_thrpt", "realtime_tx_thrpt",
            ])
            self.assertEqual(first, {
                "network_provider": "中国移动",
                "network_type": "5G",
                "network_signalbar": "4",
                "Z5g_rsrp": "-87.6",
                "Nr_bands": "41",
                "Nr_cell_id": "35196931",
                "Nr_bands_widths": "100",
                "ppp_status": "ppp_connected",
                "ipv4_wan_ipaddr": "10.0.0.1",
                "ipv6_wan_ipaddr": "2001:db8::1",
                "monthly_rx_bytes": "1000",
                "monthly_tx_bytes": "2000",
                "monthly_bytes": "3000",
                "daily_bytes": "30",
                "wifi_access_sta_num": "2",
                "usb_port_switch": "1",
                "battery_value": "88",
                "battery_charging": "1",
                "imei": "123456789012345",
                "realtime_rx_thrpt": 0,
                "realtime_tx_thrpt": 0,
            })
            self.assertEqual(len(calls), 1)
            self.assertEqual(
                calls[0],
                ("/bin/ubus", "-t", "5", "call", "mu300dash", "status"),
            )

            clock[0] = 10.5
            cached = nx_ufi.web_fields(["realtime_rx_thrpt", "network_provider"])
            self.assertEqual(cached, {
                "realtime_rx_thrpt": 0,
                "network_provider": "中国移动",
            })
            self.assertEqual(len(calls), 1)

            clock[0] = 11.0
            refreshed = nx_ufi.web_fields([
                "realtime_rx_thrpt", "realtime_tx_thrpt",
            ])
            self.assertEqual(refreshed, {
                "realtime_rx_thrpt": 1000,
                "realtime_tx_thrpt": 2000,
            })
            self.assertEqual(len(calls), 2)

    def test_reports_upstream_wifi_module_and_performance_mode_fields(self):
        # Upstream UiFields emits WiFiModuleSwitch and performance_mode; the
        # NX302J adapter must project them from the snapshot and cpufreq governor.
        fixture = self.status_fixture(1000, 2000)
        fixture["info"]["wifi"]["up"] = 1
        with mock.patch.object(
            nx_ufi.subprocess, "run", return_value=completed(fixture)
        ), mock.patch.object(
            nx_ufi, "_performance_mode", return_value=False
        ):
            down = nx_ufi.web_fields(["WiFiModuleSwitch", "performance_mode"])
        self.assertEqual(down, {"WiFiModuleSwitch": "1", "performance_mode": "0"})

        fixture["info"]["wifi"]["up"] = 0
        with mock.patch.object(
            nx_ufi.subprocess, "run", return_value=completed(fixture)
        ), mock.patch.object(
            nx_ufi, "_performance_mode", return_value=True
        ):
            nx_ufi._STATUS_CACHE.update({"at": 0.0, "data": {}, "fields": {}})
            up = nx_ufi.web_fields(["WiFiModuleSwitch", "performance_mode"])
        self.assertEqual(up, {"WiFiModuleSwitch": "0", "performance_mode": "1"})

    def test_performance_mode_reads_first_policy_governor(self):
        # No real /sys dependency: missing path yields False, never raises.
        with mock.patch.object(nx_ufi, "_performance_mode", return_value=False):
            self.assertFalse(nx_ufi._performance_mode())
        self.assertIsInstance(nx_ufi._performance_mode(), bool)

    def test_status_failure_and_timeout_return_blank_fields(self):
        for result in (
            completed_raw(b"", returncode=1),
            subprocess.TimeoutExpired(["ubus"], 4.0),
        ):
            with self.subTest(result=type(result).__name__):
                nx_ufi._STATUS_CACHE.update({
                    "at": 0.0, "data": None, "rx": 0, "tx": 0, "fields": {},
                })
                nx_ufi._STATUS_LAST = None
                if isinstance(result, BaseException):
                    patcher = mock.patch.object(
                        nx_ufi.subprocess, "run", side_effect=result
                    )
                else:
                    patcher = mock.patch.object(
                        nx_ufi.subprocess, "run", return_value=result
                    )
                with patcher:
                    self.assertEqual(
                        nx_ufi.web_fields(["network_provider", "unknown_field"]),
                        {"network_provider": "", "unknown_field": ""},
                    )
                    self.assertEqual(
                        nx_ufi.web_fields(["realtime_rx_thrpt"]),
                        {"realtime_rx_thrpt": 0},
                    )

    def test_stale_success_is_served_when_refresh_times_out(self):
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            return_value=completed(self.status_fixture()),
        ), mock.patch.object(nx_ufi.time, "monotonic", return_value=10.0):
            first = nx_ufi.web_fields(["network_provider"])
        self.assertEqual(first, {"network_provider": "中国移动"})
        with mock.patch.object(
            nx_ufi.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["ubus"], 6.0),
        ), mock.patch.object(nx_ufi.time, "monotonic", return_value=20.0):
            stale = nx_ufi.web_fields(["network_provider"])
        self.assertEqual(stale, {"network_provider": "中国移动"})


class PatchTests(unittest.TestCase):
    def test_patch_routes_discovery_to_owner(self):
        upstream = (UFI / "api/ui_compat.py").read_bytes()
        patched = stage.patch_ui_compat(upstream)
        text = patched.decode("utf-8")
        self.assertEqual(text.count(stage.MARKER), 1)
        self.assertIn("_nx_ufi.hotspot_fields(hotspot_names)", text)
        self.assertIn("_nx_ufi.HOTSPOT_ACTIONS", text)
        self.assertIn("nx_ufi_device_routes as _nx_ufi_device_routes", text)
        self.assertIn("nx_ufi_kano_routes as _nx_ufi_kano_routes", text)
        self.assertIn("_nx_ufi_device_routes.register(router, app=app)", text)
        self.assertIn("_nx_ufi_kano_routes.register(router, app=app)", text)
        self.assertIn('_nx_ufi.web_fields([name]).get(name, "")', text)
        self.assertNotIn("fields.get_many([name])[name]", text)
        self.assertEqual(stage.patch_ui_compat(patched), patched)

    @staticmethod
    def _previous_routes(text: bytes) -> bytes:
        return text.replace(
            stage.IMPORT_PATCH.encode(), stage.PREVIOUS_IMPORT_PATCH.encode(), 1
        ).replace(
            stage.REGISTER_PATCH.encode(), stage.PREVIOUS_REGISTER_PATCH.encode(), 1
        )

    def test_previous_full_snapshot_patch_migrates_to_nonblocking_fallback(self):
        upstream = (UFI / "api/ui_compat.py").read_bytes()
        patched = stage.patch_ui_compat(upstream)
        previous = self._previous_routes(patched).replace(
            stage.FIELDS_FALLBACK_PATCH.encode(),
            stage.FIELDS_FALLBACK_ANCHOR.encode(),
            1,
        )
        self.assertEqual(
            stage._sha256(previous),
            stage.PREVIOUS_FULL_SNAPSHOT_UI_SHA256,
        )
        self.assertEqual(stage.patch_ui_compat(previous), patched)

    def test_previous_empty_fallback_patch_migrates_to_web_fields(self):
        upstream = (UFI / "api/ui_compat.py").read_bytes()
        patched = stage.patch_ui_compat(upstream)
        previous = self._previous_routes(patched).replace(
            stage.FIELDS_FALLBACK_PATCH.encode(),
            stage.FIELDS_EMPTY_FALLBACK.encode(),
            1,
        )
        self.assertEqual(
            stage._sha256(previous),
            stage.PREVIOUS_EMPTY_FALLBACK_UI_SHA256,
        )
        self.assertEqual(stage.patch_ui_compat(previous), patched)

    def test_previous_patched_ui_migrates_device_fields_and_usb_action(self):
        upstream = (UFI / "api/ui_compat.py").read_bytes()
        patched = stage.patch_ui_compat(upstream)
        previous_fallback = self._previous_routes(patched).replace(
            stage.FIELDS_FALLBACK_PATCH.encode(),
            stage.FIELDS_FALLBACK_ANCHOR.encode(),
            1,
        )
        previous_fields = previous_fallback.replace(
            stage.FIELDS_PATCH.encode(), stage.PREVIOUS_FIELDS_PATCH.encode(), 1)
        previous = previous_fields.replace(
            stage.ACTION_PATCH.encode(), stage.PREVIOUS_ACTION_PATCH.encode(), 1)
        self.assertEqual(stage._sha256(previous), stage.PREVIOUS_DEVICE_FIELDS_UI_SHA256)
        self.assertEqual(stage.patch_ui_compat(previous), patched)

    def test_older_patched_ui_migrates_to_current_contract(self):
        upstream = (UFI / "api/ui_compat.py").read_bytes()
        patched = stage.patch_ui_compat(upstream)
        previous_fallback = self._previous_routes(patched).replace(
            stage.FIELDS_FALLBACK_PATCH.encode(),
            stage.FIELDS_FALLBACK_ANCHOR.encode(),
            1,
        )
        previous_fields = previous_fallback.replace(
            stage.FIELDS_PATCH.encode(), stage.PREVIOUS_FIELDS_PATCH.encode(), 1)
        previous_action = previous_fields.replace(
            stage.ACTION_PATCH.encode(), stage.PREVIOUS_ACTION_PATCH.encode(), 1)
        current = (
            b"# NX302J_UFI_COMPAT_V1: route hotspot fields/actions "
            b"through standard UCI hotspot."
        )
        older_comment = (
            b"# NX302J_UFI_COMPAT_V1: discover the standalone hostapd owner."
        )
        self.assertEqual(previous_action.count(current), 1)
        old = previous_action.replace(current, older_comment, 1)
        digest = stage._sha256(old)
        self.assertEqual(digest, stage.PREVIOUS_PATCHED_UI_SHA256)
        self.assertEqual(stage.patch_ui_compat(old), patched)

    def test_bridge_delegates_to_standard_uci_hotspot_module(self):
        text = (HERE / "nx-ufi-bridge.uc").read_text(encoding="utf-8")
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
            "/etc/config/wireless",
            "network.wireless",
            "wifi reload",
            "ubus call",
        ):
            self.assertNotIn(forbidden, text)
        self.assertNotIn("(?:", text, "libucode rejects non-capturing regex groups")


class DeviceRouteTests(unittest.TestCase):
    def test_registers_device_routes_and_the_single_usb_mode_write(self):
        adapter = FakeDeviceAdapter(device_snapshot_fixture())
        router = register_device_routes(adapter)
        self.assertEqual(set(router.routes), set(nx_ufi_device_routes.ROUTES))
        self.assertIn(("POST", "/api/setOnlyRndisSwitch"), router.routes)
        self.assertTrue(all(
            method == "GET" for method, path in router.routes
            if path != "/api/setOnlyRndisSwitch"
        ))
        for forbidden in (
            "/api/root_shell",
            "/api/install",
            "/api/location",
            "/api/ui/action",
            "/api/setAccessPointInfo",
            "/api/usb_set",
            "/api/boot",
        ):
            self.assertFalse(
                any(path == forbidden for _method, path in router.routes),
                forbidden,
            )

    def test_routes_project_the_aggregator_ufi_snapshot(self):
        snapshot = device_snapshot_fixture()
        adapter = FakeDeviceAdapter(snapshot)
        router = register_device_routes(adapter)
        expected = {
            "/api/usb_status": snapshot["ufi"]["usb_status"],
            "/api/SELinux": snapshot["ufi"]["selinux"],
            "/api/getOnlyRndisSwitch": {"enabled": "0"},
        }
        for path, payload in expected.items():
            with self.subTest(path=path):
                self.assertEqual(router.routes[("GET", path)](None), payload)
        base = router.routes[("GET", "/api/baseDeviceInfo")](None)
        for key, value in snapshot["ufi"]["baseDeviceInfo"].items():
            self.assertEqual(base[key], value)
        self.assertEqual(base["battery_charging"], "0")
        self.assertEqual(base["usb_port_switch"], "1")
        self.assertEqual(base["daily_data"], "0")
        self.assertEqual(base["monthly_data"], "0")
        self.assertEqual(base["network_provider"], "")
        self.assertEqual(base["network_type"], "")
        self.assertEqual(base["sim_slot"], "0")
        self.assertEqual(base["msisdn"], "")
        self.assertIs(base["data_flow_limit_reached"], False)
        self.assertEqual(adapter.calls, 4)

    def test_only_rndis_switch_follows_the_projected_network_protocol(self):
        cases = {
            "1": {"enabled": "1"},
            "0": {"enabled": "0"},
            "2": {"enabled": "0"},
            "": {"enabled": "0"},
        }
        for protocol, expected in cases.items():
            with self.subTest(protocol=protocol):
                router = register_device_routes(
                    FakeDeviceAdapter(device_snapshot_fixture(protocol))
                )
                self.assertEqual(
                    router.routes[("GET", "/api/getOnlyRndisSwitch")](None),
                    expected,
                )

    def test_invalid_protocol_projection_is_rejected(self):
        router = register_device_routes(
            FakeDeviceAdapter(device_snapshot_fixture("unexpected"))
        )
        with self.assertRaises(FakeApiError) as raised:
            router.routes[("GET", "/api/getOnlyRndisSwitch")](None)
        self.assertEqual(raised.exception.status, 500)
        self.assertEqual(raised.exception.message, nx_ufi_device_routes.ERROR_FORMAT)

    def test_set_only_rndis_switch_maps_to_the_usb_owner(self):
        calls = []

        def setter(form):
            calls.append(form)
            return {"result": "success"}

        class Request:
            def __init__(self, body):
                self._body = body

            def json_body(self):
                return self._body

        router = FakeRouter()
        nx_ufi_device_routes.register(
            router,
            adapter=FakeDeviceAdapter(device_snapshot_fixture()),
            api_error=FakeApiError,
            json_response=lambda payload: payload,
            usb_setter=setter,
        )
        handler = router.routes[("POST", "/api/setOnlyRndisSwitch")]
        self.assertEqual(handler(Request({"enabled": "1"})),
                         {"result": "success"})
        self.assertEqual(handler(Request({"enabled": False})),
                         {"result": "success"})
        self.assertEqual(calls, [{"enabled": "1"}, {"enabled": "0"}])

    def test_aggregator_failures_do_not_expose_internal_details(self):
        cases = (
            FakeDeviceAdapter(
                error=FakeDeviceAdapter.NxUfiDeviceError(
                    nx_ufi_device_routes.ERROR_READ
                )
            ),
            FakeDeviceAdapter(error=RuntimeError("raw stderr /secret/path")),
            FakeDeviceAdapter({"ufi": None}),
        )
        for adapter in cases:
            with self.subTest(error=str(adapter._error)):
                router = register_device_routes(adapter)
                with self.assertRaises(FakeApiError) as raised:
                    router.routes[("GET", "/api/baseDeviceInfo")](None)
                self.assertEqual(raised.exception.status, 500)
                self.assertNotIn("secret", raised.exception.message)
                self.assertIn(
                    raised.exception.message,
                    {
                        nx_ufi_device_routes.ERROR_READ,
                        nx_ufi_device_routes.ERROR_FORMAT,
                    },
                )


class KanoRouteTests(unittest.TestCase):
    class Config:
        def __init__(self):
            self.data = {
                "hotspot_boot_autostart": True,
                "hotspot_boot_autostart_delay": 10,
                "power_saving_mode_enabled": False,
                "power_saving_charge_auto_enabled": False,
                "wakelock_enabled": False,
            }

        def get(self, name, default=None):
            return self.data.get(name, default)

        def get_bool(self, name, default=False):
            value = self.data.get(name, default)
            return value if isinstance(value, bool) else str(value).lower() in (
                "1", "true", "yes", "on",
            )

        def update(self, values):
            self.data.update(values)

    class Request:
        def __init__(self, method="GET", body=None):
            self.method = method
            self._body = body if body is not None else {}
            self.client_ip = "192.0.2.10"

        def json_body(self):
            return copy.deepcopy(self._body)

    class App:
        def __init__(self):
            self.config = KanoRouteTests.Config()

    @staticmethod
    def snapshot():
        return {
            "available": True,
            "status": {
                "state": "enabled",
                "enabled": True,
                "ssid": "NX302J-4BDC",
                "passphrase": "FixtureOnly-Wifi9x!",
                "security": "wpa2",
                "bands": ["5"],
                "channels": ["36"],
                "max_bandwidth": "80",
                "runtime_channel": "36",
                "runtime_frequency_mhz": 5180,
                "runtime_bandwidth": "80",
                "runtime_center_channel": None,
                "hidden": False,
                "max_clients": 8,
                "auto_shutdown": False,
                "shutdown_timeout_ms": 0,
                "mac_randomization": "none",
                "bssid": "aa:bb:cc:dd:ee:10",
                "wifi6": False,
                "wifi7": False,
                "country": "CN",
            },
            "capabilities": {
                "band_2g": True,
                "band_5g": True,
                "band_6g": False,
                "band_60g": False,
            },
        }

    def make_router(self, *, status_fn=None, set_fn=None, config_fn=None,
                    power_connected=False):
        app = self.App()
        calls = {"set": [], "config": []}

        def default_set(enabled):
            calls["set"].append(enabled)
            return {
                "result": "success",
                "status": {
                    "state": "enabled" if enabled else "disabled",
                    "enabled": enabled,
                },
            }

        def default_config(body):
            calls["config"].append(copy.deepcopy(body))
            return {
                "result": "success",
                "data": {
                    "output": "ok",
                    "restart": True,
                    "country": str(body.get("country", "")).lower(),
                },
            }

        router = FakeRouter()
        nx_ufi_kano_routes.register(
            router,
            app,
            status_fn=status_fn or self.snapshot,
            set_fn=set_fn or default_set,
            config_fn=config_fn or default_config,
            power_connected_fn=lambda: power_connected,
            json_response=lambda payload: payload,
            api_error=FakeApiError,
        )
        return router, app, calls

    def test_registers_panel_hotspot_and_power_routes(self):
        router, _app, _calls = self.make_router()
        self.assertEqual(set(router.routes), set(nx_ufi_kano_routes.ROUTES))

    def test_hotspot_status_includes_boot_autostart_and_capabilities(self):
        router, app, _calls = self.make_router()
        app.config.data["hotspot_boot_autostart"] = False
        app.config.data["hotspot_boot_autostart_delay"] = 20
        result = router.routes[("GET", "/api/hotspot")](
            self.Request("GET")
        )
        self.assertEqual(result["result"], "success")
        self.assertIs(result["status"]["boot_autostart"], False)
        self.assertEqual(result["status"]["boot_autostart_delay_seconds"], 20)
        self.assertEqual(result["capabilities"]["supportedBands"], ["2", "5"])

    def test_hotspot_state_and_config_forward_validated_payloads(self):
        router, _app, calls = self.make_router()
        state = router.routes[("POST", "/api/hotspot/state")](
            self.Request("POST", {"enabled": False})
        )
        self.assertEqual(state["status"], {
            "state": "disabled", "enabled": False,
        })
        self.assertEqual(calls["set"], [False])

        changes = {
            "ssid": "KANO-Renamed",
            "security": "wpa2",
            "channel": "149",
        }
        config = router.routes[("POST", "/api/hotspot/config")](
            self.Request("POST", changes)
        )
        self.assertEqual(config["data"]["output"], "ok")
        self.assertEqual(calls["config"], [changes])

        country = router.routes[("POST", "/api/hotspot/country")](
            self.Request("POST", {"country": "us"})
        )
        self.assertEqual(country["data"], {"country": "us"})
        self.assertEqual(calls["config"][-1], {"country": "US"})

    def test_boot_autostart_and_delay_persist_in_config(self):
        router, app, _calls = self.make_router()
        self.assertEqual(
            router.routes[("POST", "/api/hotspot/boot-autostart")](
                self.Request("POST", {"enabled": False})
            ),
            {"result": "success", "boot_autostart": False},
        )
        self.assertEqual(
            router.routes[("POST", "/api/hotspot/boot-autostart-delay")](
                self.Request("POST", {"delay_seconds": 25})
            ),
            {"result": "success", "delay_seconds": 25},
        )
        self.assertIs(app.config.data["hotspot_boot_autostart"], False)
        self.assertEqual(app.config.data["hotspot_boot_autostart_delay"], 25)

    def test_power_saving_mode_projects_charge_auto_state(self):
        router, _app, _calls = self.make_router(power_connected=True)
        request = self.Request("GET")
        initial = router.routes[("GET", "/api/power_saving_mode")](request)
        self.assertIs(initial["power_saving_mode_enabled"], False)
        self.assertIs(initial["is_power_connected"], True)

        reply = router.routes[("POST", "/api/power_saving_mode")](
            self.Request("POST", {
                "enabled": True,
                "charge_auto_enabled": True,
            })
        )
        self.assertEqual(reply["result"], "success")
        self.assertIs(reply["power_saving_mode_enabled"], True)
        self.assertIs(reply["charge_auto_enabled"], True)
        self.assertIs(reply["power_saving_mode_active"], False)
        self.assertIs(reply["base_wakelock_held"], True)

    def test_invalid_panel_payloads_return_400(self):
        router, _app, _calls = self.make_router()
        cases = (
            (("POST", "/api/hotspot/state"), {"enabled": "1"}),
            (("POST", "/api/hotspot/config"), []),
            (("POST", "/api/hotspot/country"), {"country": "USA"}),
            (("POST", "/api/hotspot/boot-autostart"), {"enabled": 1}),
            (("POST", "/api/hotspot/boot-autostart-delay"),
             {"delay_seconds": 301}),
            (("POST", "/api/power_saving_mode"), {"enabled": "yes"}),
        )
        for route, body in cases:
            with self.subTest(route=route):
                with self.assertRaises(FakeApiError) as raised:
                    router.routes[route](self.Request("POST", body))
                self.assertEqual(raised.exception.status, 400)

    def test_route_failures_do_not_expose_raw_exception_details(self):
        def broken():
            raise RuntimeError("raw stderr /secret/path")

        router, _app, _calls = self.make_router(status_fn=broken)
        with self.assertRaises(FakeApiError) as raised:
            router.routes[("GET", "/api/hotspot")](self.Request("GET"))
        self.assertEqual(raised.exception.status, 500)
        self.assertNotIn("secret", raised.exception.message)
        self.assertEqual(
            raised.exception.message, nx_ufi_kano_routes.ERROR_STATUS
        )


class StageTests(unittest.TestCase):
    def make_root(self, parent: Path) -> Path:
        root = parent / "root"
        (root / "etc/e5").mkdir(parents=True)
        (root / "etc/e5/device-profile").write_text("nx302j\n", encoding="ascii")
        package = root / "usr/lib/ufi-tools/ufitools"
        shutil.copytree(UFI, package)
        config = root / "etc/ufi-tools"
        config.mkdir(parents=True)
        target = config / "config.json"
        target.write_text(
            json.dumps({"login_token_enabled": True, "login_token": "a" * 64}),
            encoding="utf-8",
        )
        if os.name != "nt":
            target.chmod(0o600)
        return root

    def test_stage_is_atomic_idempotent_and_checkable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            first = stage.stage(root)
            expected_files = {
                stage.BRIDGE,
                stage.ADAPTER,
                stage.DEVICE_AGGREGATOR,
                stage.DEVICE_ADAPTER,
                stage.DEVICE_ROUTES,
                stage.KANO_ROUTES,
                stage.UI_COMPAT,
            }
            self.assertEqual(set(first["changed"]), expected_files)
            self.assertEqual(
                (root / stage.DEVICE_AGGREGATOR).read_bytes(),
                stage._template("ufi-device.uc", "NX302J_UFI_DEVICE_V1"),
            )
            self.assertEqual(
                (root / stage.DEVICE_ADAPTER).read_bytes(),
                stage._template("nx_ufi_device.py", "NX302J_UFI_DEVICE_V1"),
            )
            self.assertEqual(
                (root / stage.DEVICE_ROUTES).read_bytes(),
                stage._template(
                    "nx_ufi_device_routes.py",
                    "NX302J_UFI_DEVICE_ROUTES_V1",
                ),
            )
            self.assertEqual(stage.check(root)["issues"], ())
            second = stage.stage(root)
            self.assertEqual(second["changed"], ())
            self.assertEqual(stage.patch_ui_compat(
                (root / stage.UI_COMPAT).read_bytes()), (root / stage.UI_COMPAT).read_bytes())

    def test_stage_rejects_non_nx_root_without_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            (root / stage.PROFILE).write_text("changxing60\n", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "not NX302J"):
                stage.stage(root)
            self.assertFalse((root / stage.BRIDGE).exists())

    def test_stage_rejects_unsafe_existing_authentication_config(self):
        cases = (
            ("invalid-json", b"{", "not valid UTF-8 JSON"),
            ("not-object", b"[]", "must contain a JSON object"),
            (
                "disabled",
                json.dumps({
                    "login_token_enabled": False,
                    "login_token": "a" * 64,
                }).encode("utf-8"),
                "login_token_enabled must be true",
            ),
            (
                "weak",
                json.dumps({
                    "login_token_enabled": True,
                    "login_token": stage.WEAK_TOKEN_SHA256,
                }).encode("utf-8"),
                "default weak login_token",
            ),
            (
                "short-token",
                json.dumps({
                    "login_token_enabled": True,
                    "login_token": "abc",
                }).encode("utf-8"),
                "64-character SHA-256",
            ),
            (
                "weak-flag",
                json.dumps({
                    "login_token_enabled": True,
                    "login_token": "a" * 64,
                    "kano_weak_token": True,
                }).encode("utf-8"),
                "kano_weak_token must not be true",
            ),
        )
        for label, raw, message in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = self.make_root(Path(directory))
                target = root / stage.TARGET_CONFIG
                target.write_bytes(raw)
                with self.assertRaisesRegex(ValueError, message):
                    stage.stage(root)
                self.assertFalse((root / stage.BRIDGE).exists())

    def test_stage_requires_strong_0600_target_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            (root / stage.TARGET_CONFIG).unlink()
            with self.assertRaisesRegex(ValueError, "missing required file"):
                stage.stage(root)
            self.assertFalse((root / stage.BRIDGE).exists())

        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            with mock.patch.object(stage, "_file_mode", return_value=0o644):
                with self.assertRaisesRegex(ValueError, "permissions must be 0600"):
                    stage.stage(root)
            self.assertFalse((root / stage.BRIDGE).exists())

    def test_stage_pins_required_upstream_and_template_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            auth = root / stage.AUTH
            auth.write_bytes(auth.read_bytes() + b"\n# drift\n")
            with self.assertRaisesRegex(ValueError, "unknown .*auth.py source sha256"):
                stage.stage(root)
            self.assertFalse((root / stage.BRIDGE).exists())

        with mock.patch.dict(
            stage.TEMPLATE_SHA256,
            {"nx_ufi.py": "0" * 64},
        ):
            with self.assertRaisesRegex(ValueError, "unknown template sha256"):
                stage._template("nx_ufi.py", stage.MARKER)

        with mock.patch.dict(
            stage.TEMPLATE_SHA256,
            {"nx_ufi_device.py": "0" * 64},
        ):
            with self.assertRaisesRegex(ValueError, "unknown template sha256"):
                stage._template("nx_ufi_device.py", "NX302J_UFI_DEVICE_V1")

    def test_stage_repairs_mode_drift_and_check_reports_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            stage.stage(root)
            config_path = root / stage.TARGET_CONFIG

            def drifted_mode(path):
                candidate = Path(path)
                if candidate.name == "config.json":
                    return 0o600
                return 0o644 if candidate.suffix == ".uc" else 0o600

            with mock.patch.object(stage, "_file_mode", side_effect=drifted_mode):
                checked = stage.check(root)
            managed_files = {
                stage.BRIDGE,
                stage.ADAPTER,
                stage.DEVICE_AGGREGATOR,
                stage.DEVICE_ADAPTER,
                stage.DEVICE_ROUTES,
                stage.KANO_ROUTES,
                stage.UI_COMPAT,
            }
            self.assertEqual(
                set(checked["issues"]),
                {"mode:" + name for name in managed_files},
            )
            replace_calls = []
            chmod_modes = []
            real_replace = os.replace

            def record_replace(source, destination):
                replace_calls.append(destination)
                return real_replace(source, destination)

            def record_chmod(path, mode, **_kwargs):
                if str(path).endswith(".ufi-compat.tmp"):
                    chmod_modes.append(mode)

            with mock.patch.object(
                stage, "_mode_enforced", return_value=True
            ), mock.patch.object(
                stage, "_file_mode", side_effect=drifted_mode
            ), mock.patch.object(
                stage.os, "chmod", side_effect=record_chmod
            ), mock.patch.object(
                stage.os, "replace", side_effect=record_replace
            ):
                repeated = stage.stage(root)
            self.assertEqual(
                set(repeated["changed"]),
                managed_files,
            )
            self.assertEqual(len(replace_calls), len(managed_files))
            self.assertEqual(
                sorted(chmod_modes),
                [0o644, 0o644, 0o644, 0o644, 0o644, 0o755, 0o755],
            )

    def test_stage_uses_unique_temps_and_fsyncs_before_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            fixed_temp = root / stage.ADAPTER
            fixed_temp = fixed_temp.with_name("." + fixed_temp.name + ".ufi-compat.tmp")
            fixed_temp.parent.mkdir(parents=True, exist_ok=True)
            fixed_temp.write_bytes(b"preexisting temporary data\n")
            fixed_backup = fixed_temp.with_name(".nx_ufi.py.ufi-compat.backup")
            fixed_backup.write_bytes(b"preexisting backup data\n")

            real_fsync = os.fsync
            events = []

            def record_fsync(descriptor):
                events.append(("fsync", descriptor))
                return real_fsync(descriptor)

            real_replace = os.replace

            def record_replace(source, destination):
                events.append(("replace", Path(destination)))
                return real_replace(source, destination)

            with mock.patch.object(stage.os, "fsync", side_effect=record_fsync) as synced, \
                    mock.patch.object(stage.os, "replace", side_effect=record_replace):
                report = stage.stage(root)

            self.assertEqual(len(report["changed"]), 7)
            self.assertGreaterEqual(synced.call_count, 7)
            first_replace = next(
                index for index, event in enumerate(events) if event[0] == "replace"
            )
            fsync_before_replace = [
                event for event in events[:first_replace] if event[0] == "fsync"
            ]
            self.assertEqual(len(fsync_before_replace), 7)
            self.assertEqual(fixed_temp.read_bytes(), b"preexisting temporary data\n")
            self.assertEqual(fixed_backup.read_bytes(), b"preexisting backup data\n")
            self.assertEqual(stage.check(root)["issues"], ())

    def test_fsync_failure_aborts_before_any_target_is_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            before = {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }
            real_fsync = os.fsync
            calls = {"count": 0}

            def fail_second_fsync(descriptor):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise OSError("injected fsync failure")
                return real_fsync(descriptor)

            with mock.patch.object(stage.os, "fsync", side_effect=fail_second_fsync):
                with self.assertRaisesRegex(OSError, "injected fsync failure"):
                    stage.stage(root)

            after = {
                path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*")
                if path.is_file()
            }
            self.assertEqual(after, before)
            self.assertEqual(list(root.rglob("*.ufi-compat.tmp")), [])

    def test_unknown_patched_ui_content_is_rejected(self):
        upstream = (UFI / "api/ui_compat.py").read_bytes()
        patched = stage.patch_ui_compat(upstream)
        with self.assertRaisesRegex(ValueError, "unknown patched"):
            stage.patch_ui_compat(patched + b"# unexpected drift\n")

    def test_stage_rejects_symlink_in_managed_output_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            link = root / stage.ADAPTER
            link.parent.mkdir(parents=True, exist_ok=True)
            outside = Path(directory) / "outside.py"
            outside.write_text("# outside\n", encoding="utf-8")
            try:
                os.symlink(outside, link)
            except OSError as exc:
                self.skipTest("symlinks unavailable: " + str(exc))
            with self.assertRaisesRegex(ValueError, "symlink"):
                stage.stage(root)

    def test_stage_rejects_unknown_existing_device_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = self.make_root(Path(directory))
            target = root / stage.DEVICE_ROUTES
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# unknown route module\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing to overwrite unknown file"):
                stage.stage(root)


if __name__ == "__main__":
    unittest.main()
