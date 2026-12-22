from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[3]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import nx_screen_settings as runtime


def usb_raw() -> dict:
    return {
        "ok": 1,
        "role": "device",
        "policy": "auto",
        "role_auto": 0,
        "host_supported": 1,
        "role_supported": ["auto", "device", "host"],
        "role_pending": 0,
        "role_error": 0,
        "pending": 0,
        "requested_role": "",
        "last_error": "",
        "role_backend": "pmic-usb-role-policy",
        "role_probe_error": "",
        "role_contract": {
            "version": 2,
            "backend": "pmic-usb-role-policy",
            "supported": ["auto", "device", "host"],
            "roles": {"auto": 1, "device": 1, "host": 1},
            "host_sink": 0,
            "boot_host": 1,
            "readback": 1,
            "rollback": 1,
            "ncm_priority": 1,
            "ncm_unchanged": 1,
            "error": "",
        },
        "usb_host_boot_supported": 1,
        "net_mode": "ncm",
        "net_scope": "permanent",
        "net_auto": 0,
        "net_available": 1,
        "net_current": "ncm",
        "net_next": "ncm",
        "net_policy_error": 0,
        "net_supported": ["ncm", "ecm", "rndis"],
        "net_boot": {"mode": "", "error": ""},
        "lan_auto": 0,
        "usb_network_contract": {"version": 1},
    }


def usb_fields(state: dict) -> dict:
    host_mode = state["role"] == "host" or bool(state["role_auto"])
    net_access = (
        "readonly" if host_mode or state["net_policy_error"] else "writable"
    )
    net_diag = "usb_network_unavailable_in_host_role" if host_mode else ""
    lan_access = (
        "writable"
        if host_mode or state["lan_auto"]
        else "readonly"
    )
    return {
        "usb_net_mode": {
            "access": net_access,
            "diagnostic": net_diag,
            "supported": list(state["net_supported"]),
        },
        "usb_net_scope": {
            "access": net_access,
            "diagnostic": net_diag,
        },
        "usb_net_auto": {
            "access": net_access,
            "diagnostic": net_diag,
        },
        "usb_lan_auto": {
            "access": lan_access,
            "diagnostic": (
                "" if lan_access == "writable" else "lan_auto_requires_host_role"
            ),
        },
    }


class FakeUsb:
    def __init__(self) -> None:
        self.state = usb_raw()
        self.calls: list[list[str]] = []
        self.fail_role = ""
        self.fail_net = ""
        self.fail_lan = ""
        self._refresh()

    def _refresh(self) -> None:
        self.state["usb_network_contract"] = {
            "version": 1,
            "backend": "device-usb",
            "single_owner": "device-usb",
            "readback": 1,
            "rollback": 1,
            "diagnostic": "",
            "fields": usb_fields(self.state),
            "boot_consumer": {"status": "present"},
        }

    def __call__(self, args: list[str], timeout: float):
        self.calls.append(list(args))
        if args == ["get"]:
            return copy.deepcopy(self.state)
        if args and args[0] == "set-role":
            role, auto = args[1], int(args[2])
            if self.fail_role == "readback":
                return {
                    "ok": 0,
                    "error": "usb_role_readback_mismatch; policy_rollback_failed",
                    "rollback_failed": 1,
                }
            if role not in ("auto", "device", "host"):
                return {"ok": 0, "error": "invalid_usb_role"}
            self.state["policy"] = role
            self.state["role_auto"] = auto
            self.state["role"] = "host" if role == "host" else "device"
            self.state["net_next"] = "none" if role == "host" else "ncm"
            self._refresh()
            return {"ok": 1, "readback": role}
        if args and args[0] == "set-net":
            mode, scope, auto = args[1], args[2], int(args[3])
            if self.fail_net == "readback":
                return {
                    "ok": False,
                    "error": "usb_net_readback_failed",
                    "restored": 1,
                }
            if self.state["role"] == "host" or self.state["role_auto"]:
                return {"ok": False, "error": "usb_net_unavailable"}
            self.state["net_mode"] = mode
            self.state["net_scope"] = scope
            self.state["net_auto"] = auto
            self.state["net_next"] = mode if auto else "ncm"
            self.state["net_boot"]["mode"] = mode if auto else ""
            self._refresh()
            return {
                "ok": True,
                "net_mode": mode,
                "net_scope": scope,
                "net_auto": bool(auto),
                "net_supported": list(self.state["net_supported"]),
                "net_policy_error": False,
            }
        if args and args[0] == "set-lan-auto":
            value = int(args[1])
            if self.fail_lan == "readback":
                return {"ok": False, "error": "usb_lan_auto_readback_failed"}
            if value and not (
                self.state["role"] == "host" or self.state["role_auto"]
            ):
                return {"ok": False, "error": "usb_lan_auto_unavailable"}
            self.state["lan_auto"] = value
            self._refresh()
            return {"ok": True, "lan_auto": bool(value)}
        return {"ok": 0, "error": "unknown command"}


class FakeOverview:
    def __init__(self) -> None:
        self.usb = {
            "id": "usb",
            "label": "USB",
            "available": True,
            "error": None,
            "items": [
                {"id": "usb_role_state", "type": "info", "label": "角色", "value": "设备模式"},
                {"id": "usb_role_policy", "type": "info", "label": "策略", "value": "自动识别"},
                {"id": "usb_role", "type": "toggle", "label": "USB 角色", "value": False},
                {"id": "usb_host_boot", "type": "toggle", "label": "开机主机", "value": False},
                {"id": "usb_net_mode", "type": "choice", "label": "协议", "value": "ncm"},
                {"id": "usb_net_scope", "type": "choice", "label": "期限", "value": "permanent"},
                {"id": "usb_net_auto", "type": "toggle", "label": "自动", "value": False},
                {"id": "usb_lan_auto", "type": "toggle", "label": "LAN", "value": False},
                {"id": "usb_controller", "type": "info", "label": "控制器", "value": "configured"},
            ],
        }
        self.system = {
            "id": "system",
            "label": "系统",
            "available": True,
            "error": None,
            "errors": [],
            "items": [
                {"id": "timezone", "type": "choice", "label": "时区", "value": "Asia/Shanghai"},
                {"id": "boot_status", "type": "info", "label": "启动控制", "value": "只读"},
                {"id": "default_boot", "type": "choice", "label": "旧默认", "value": "android"},
                {"id": "android_switch", "type": "action", "label": "旧切换"},
                {"id": "android_once", "type": "action", "label": "旧单次"},
                {"id": "reboot", "type": "action", "label": "重启"},
            ],
        }

    def get(self, path: str, query: str = ""):
        if path == "/api/settings/usb":
            return copy.deepcopy(self.usb)
        if path == "/api/settings/system":
            return copy.deepcopy(self.system)
        return None

    def post(self, path: str, body: dict):
        if path == "/api/settings/usb" and body.get("id") in ("reset", "check"):
            return 200, {"ok": True, "item": {"id": body["id"]}}
        if path == "/api/settings/usb":
            return 400, {"ok": False, "error": "unknown_usb_setting"}
        return None


class FakeBoot:
    def __init__(self) -> None:
        self.status = {
            "ok": True,
            "default": "openwrt",
            "default_intent": "linux",
            "next_boot": "openwrt",
            "control_hex": "5f61000042434142010200002f009e00000000000000000000000000fea6e768",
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

    def read_view(self):
        return {
            "ok": True,
            "items": [
                {"id": "default_boot", "type": "choice", "label": "默认启动系统", "value": self.status["default"]},
                {"id": "android_once", "type": "action", "label": "单次启动 Android", "reload": True},
            ],
            "boot": self.status,
        }

    def handle_post(self, body):
        if body.get("id") == "default_boot":
            value = body.get("value")
            if value not in ("linux", "openwrt", "android") or set(body) != {"id", "value"}:
                return 400, {"ok": False, "error": "invalid_request"}
            canonical = "openwrt" if value == "linux" else value
            self.status = {
                **self.status,
                "default": canonical,
                "default_intent": "linux" if canonical == "openwrt" else "android",
                "next_boot": canonical,
                "pending_android_once": False,
                "reboot_required": canonical == "android",
            }
            return 200, {
                "ok": True,
                "item": {"id": "default_boot", "reload": True},
                "boot": copy.deepcopy(self.status),
                "operation": (
                    "default_openwrt" if canonical == "openwrt" else "android_switch"
                ),
                "reboot_required": canonical == "android",
                "reboot_scheduled": False,
                "automatic_return": False,
            }
        if body == {"id": "android_once"}:
            if self.status["default"] != "openwrt":
                return 409, {"ok": False, "error": "android_once_requires_openwrt_default"}
            self.status.update(
                {
                    "next_boot": "android",
                    "pending_android_once": True,
                    "return_contract": "android_handoff_required",
                    "reboot_required": True,
                }
            )
            return 200, {
                "ok": True,
                "item": {"id": "android_once", "reload": True},
                "boot": copy.deepcopy(self.status),
                "operation": "android_once",
                "reboot_required": True,
                "reboot_scheduled": False,
                "automatic_return": False,
                "return_contract": "android_handoff_required",
            }
        return 400, {"ok": False, "error": "invalid_request"}


class FakeNotify:
    def __init__(self) -> None:
        self.calls = []

    def view(self):
        return {
            "id": "notify",
            "items": [
                {"id": "vibrate", "type": "toggle", "value": False},
                {
                    "id": "test",
                    "type": "info",
                    "value": "不可用",
                    "error": "notification_channels_disabled",
                },
            ],
            "diagnostics": {},
            "schema_version": 1,
        }

    def post(self, body):
        self.calls.append(copy.deepcopy(body))
        if body == {"id": "test"}:
            return 503, {"ok": False, "error": "notification_channels_disabled"}
        return 400, {"ok": False, "error": "invalid_item"}


class FakeUpstream:
    def __init__(self) -> None:
        self.calls = []

    def post(self, path: str, body: dict):
        self.calls.append((path, copy.deepcopy(body)))
        if body == {"id": "vibrate", "value": True}:
            return 200, {"ok": True, "item": {"id": "vibrate", "value": True}}
        return 400, {"ok": False, "error": "invalid_item"}


class FakePowerRpc:
    def __init__(self, power: "FakePower") -> None:
        self.power = power

    def call(self, object_name: str, method: str, payload: dict):
        if method == "get":
            return {
                "ok": True,
                "supported": True,
                "available": True,
                "capacity": 92,
                "current_ma": 0,
                "status": "Not charging",
                "online": True,
                "enabled": True,
                "start": 70,
                "stop": 80,
                "power_on": self.power.power_on,
                "full_once": False,
                "paused": False,
                "stopped": True,
                "reason": "limit",
                "pending": False,
                "nx_gate": self.power.power_on,
                "charge_type": "N/A",
            }
        raise AssertionError((object_name, method, payload))


class FakePower:
    def __init__(self, *, gate: bool = False) -> None:
        self.gate = gate
        self.power_on = False
        self.fail = False
        self.rpc = FakePowerRpc(self)

    def _readback(self):
        return {
            "enabled": True,
            "start": 70,
            "stop": 80,
            "power_on": self.power_on,
            "nx_gate": self.power_on if self.gate else False,
            "supported": True,
            "available": self.gate,
        }

    def read(self):
        readback = self._readback()
        if not self.gate:
            return {
                "ok": True,
                "available": False,
                "error": "screen_power_boot_gate_missing",
                "value": self.power_on,
                "readback": readback,
                "item": {
                    "id": "charge_auto_start",
                    "type": "toggle",
                    "available": False,
                    "note": "启动门控未安装，设置不可写",
                },
            }
        return {
            "ok": True,
            "available": True,
            "value": self.power_on,
            "readback": readback,
            "item": {
                "id": "charge_auto_start",
                "type": "toggle",
                "available": True,
                "note": "仅充电启动模式生效",
            },
        }

    def write(self, value: bool):
        if not self.gate:
            return {
                "ok": False,
                "status": 503,
                "available": False,
                "error": "screen_power_boot_gate_missing",
            }
        if self.fail:
            return {
                "ok": False,
                "status": 503,
                "available": True,
                "error": "screen_power_readback_mismatch",
                "rollback": {"attempted": True, "ok": False, "errors": ["x"]},
            }
        self.power_on = value
        return {
            "ok": True,
            "status": 200,
            "available": True,
            "changed": True,
            "value": value,
            "readback": self._readback(),
            "item": {
                "id": "charge_auto_start",
                "type": "toggle",
                "available": True,
                "note": "仅充电启动模式生效",
            },
        }


def adapter_usb() -> tuple[runtime.ScreenSettingsAdapter, FakeUsb]:
    fake = FakeUsb()
    return runtime.ScreenSettingsAdapter(
        overview=FakeOverview(),
        usb_call=fake,
    ), fake


class UsbAdapterTests(unittest.TestCase):
    def test_usb_view_exposes_real_controls_and_readonly_lan(self) -> None:
        adapter, _fake = adapter_usb()
        view = adapter.get("/api/settings/usb")
        items = {item["id"]: item for item in view["items"]}

        self.assertEqual(items["usb_role"]["type"], "choice")
        self.assertEqual(items["usb_role"]["value"], "auto")
        self.assertEqual(items["usb_host_boot"]["type"], "toggle")
        self.assertFalse(items["usb_host_boot"]["value"])
        self.assertEqual(items["usb_net_mode"]["type"], "choice")
        self.assertEqual(items["usb_net_scope"]["type"], "choice")
        self.assertEqual(items["usb_net_auto"]["type"], "toggle")
        self.assertEqual(items["usb_lan_auto"]["type"], "info")
        self.assertTrue(items["usb_lan_auto"]["readonly"])
        self.assertEqual(
            items["usb_lan_auto"]["diagnostic"],
            "lan_auto_requires_host_role",
        )
        self.assertIn("只读", items["usb_lan_auto"]["note"])

    def test_usb_role_write_and_readback(self) -> None:
        adapter, fake = adapter_usb()
        status, payload = adapter.post(
            "/api/settings/usb",
            {"id": "usb_role", "value": "host"},
        )

        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["item"]["value"], "host")
        self.assertEqual(payload["readback"]["policy"], "host")
        self.assertEqual(payload["readback"]["role_contract"]["boot_auto"], False)
        self.assertEqual(fake.calls[1], ["set-role", "host", "0"])
        # Host role makes network writes readonly in the refreshed view.
        status, payload = adapter.post(
            "/api/settings/usb",
            {"id": "usb_net_mode", "value": "ecm"},
        )
        self.assertEqual(status, 503)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "usb_net_unavailable")

    def test_usb_host_boot_write_and_network_readonly(self) -> None:
        adapter, fake = adapter_usb()
        status, payload = adapter.post(
            "/api/settings/usb",
            {"id": "usb_host_boot", "value": True},
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["readback"]["policy"], "host")
        self.assertTrue(payload["readback"]["role_contract"]["boot_auto"])
        self.assertEqual(fake.calls[1], ["set-role", "host", "1"])
        view = adapter.get("/api/settings/usb")
        items = {item["id"]: item for item in view["items"]}
        self.assertEqual(items["usb_net_mode"]["type"], "info")
        self.assertTrue(items["usb_net_mode"]["readonly"])
        self.assertEqual(items["usb_lan_auto"]["type"], "toggle")

    def test_usb_role_failure_never_claims_success(self) -> None:
        adapter, fake = adapter_usb()
        fake.fail_role = "readback"
        status, payload = adapter.post(
            "/api/settings/usb",
            {"id": "usb_role", "value": "host"},
        )
        self.assertEqual(status, 503)
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["error"], "USB role readback mismatch; rollback failed"
        )
        self.assertTrue(payload.get("rollback_failed"))

    def test_usb_network_mode_scope_auto_readback(self) -> None:
        adapter, fake = adapter_usb()
        for body, expected_call in (
            ({"id": "usb_net_mode", "value": "ecm"}, ["set-net", "ecm", "permanent", "0"]),
            ({"id": "usb_net_scope", "value": "once"}, ["set-net", "ecm", "once", "0"]),
            ({"id": "usb_net_auto", "value": True}, ["set-net", "ecm", "once", "1"]),
        ):
            with self.subTest(body=body):
                status, payload = adapter.post("/api/settings/usb", body)
                self.assertEqual(status, 200, payload)
                self.assertTrue(payload["ok"])
                self.assertIn(expected_call, fake.calls)
        self.assertEqual(payload["readback"]["net_mode"], "ecm")
        self.assertEqual(payload["readback"]["net_scope"], "once")
        self.assertTrue(payload["readback"]["net_auto"])
        self.assertEqual(payload["readback"]["net_next"], "ecm")
        self.assertEqual(payload["readback"]["net_boot"]["mode"], "ecm")

    def test_usb_network_failure_rolls_back_and_validates(self) -> None:
        adapter, fake = adapter_usb()
        fake.fail_net = "readback"
        status, payload = adapter.post(
            "/api/settings/usb",
            {"id": "usb_net_mode", "value": "ecm"},
        )
        self.assertEqual(status, 503)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "usb_net_readback_failed")
        self.assertTrue(payload["recovery_verified"])
        self.assertEqual(fake.state["net_mode"], "ncm")

    def test_lan_auto_readonly_rejected_without_backend_write(self) -> None:
        adapter, fake = adapter_usb()
        status, payload = adapter.post(
            "/api/settings/usb",
            {"id": "usb_lan_auto", "value": True},
        )
        self.assertEqual(status, 503)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "usb_lan_auto_unavailable")
        self.assertFalse(any(call[0] == "set-lan-auto" for call in fake.calls))

    def test_lan_auto_writable_in_host_role(self) -> None:
        adapter, fake = adapter_usb()
        fake.state.update({"policy": "host", "role": "host"})
        fake._refresh()
        status, payload = adapter.post(
            "/api/settings/usb",
            {"id": "usb_lan_auto", "value": True},
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["readback"]["lan_auto"])
        self.assertIn(["set-lan-auto", "1"], fake.calls)

    def test_usb_transport_failure_fails_closed(self) -> None:
        adapter = runtime.ScreenSettingsAdapter(
            overview=FakeOverview(),
            usb_call=lambda args, timeout: (None, "usb_control_unavailable"),
        )
        view = adapter.get("/api/settings/usb")
        items = {item["id"]: item for item in view["items"]}
        for item_id in (
            "usb_role",
            "usb_host_boot",
            "usb_net_mode",
            "usb_net_scope",
            "usb_net_auto",
            "usb_lan_auto",
        ):
            self.assertEqual(items[item_id]["type"], "info")
            self.assertTrue(items[item_id]["readonly"])


class BootAdapterTests(unittest.TestCase):
    def test_system_view_replaces_old_boot_items_once(self) -> None:
        adapter = runtime.ScreenSettingsAdapter(
            overview=FakeOverview(),
            boot=FakeBoot(),
        )
        view = adapter.get("/api/settings/system")
        ids = [item["id"] for item in view["items"]]
        self.assertEqual(ids.count("default_boot"), 1)
        self.assertEqual(ids.count("android_once"), 1)
        self.assertNotIn("android_switch", ids)
        self.assertIn("timezone", ids)
        self.assertEqual(
            next(item for item in view["items"] if item["id"] == "default_boot")["type"],
            "choice",
        )

    def test_default_boot_linux_alias_post_validates_contract(self) -> None:
        boot = FakeBoot()
        adapter = runtime.ScreenSettingsAdapter(
            overview=FakeOverview(),
            boot=boot,
        )
        status, payload = adapter.post(
            "/api/settings/system",
            {"id": "default_boot", "value": "linux"},
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["boot"]["default"], "openwrt")

    def test_android_once_post_and_handoff_contract(self) -> None:
        boot = FakeBoot()
        adapter = runtime.ScreenSettingsAdapter(
            overview=FakeOverview(),
            boot=boot,
        )
        status, payload = adapter.post(
            "/api/settings/system",
            {"id": "android_once"},
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["boot"]["pending_android_once"])
        self.assertFalse(payload["automatic_return"])

    def test_old_android_switch_not_writable(self) -> None:
        adapter = runtime.ScreenSettingsAdapter(
            overview=FakeOverview(),
            boot=FakeBoot(),
        )
        status, payload = adapter.post(
            "/api/settings/system",
            {"id": "android_switch"},
        )
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])


class NotifyAndChargeAdapterTests(unittest.TestCase):
    def test_notify_view_and_test_action_use_controller(self) -> None:
        notify = FakeNotify()
        upstream = FakeUpstream()
        adapter = runtime.ScreenSettingsAdapter(
            upstream=upstream,
            notify=notify,
        )
        view = adapter.get("/api/settings/notify")
        test_item = next(item for item in view["items"] if item["id"] == "test")
        self.assertEqual(test_item["type"], "info")
        status, payload = adapter.post(
            "/api/settings/notify", {"id": "test"}
        )
        self.assertEqual(status, 503)
        self.assertEqual(payload["error"], "notification_channels_disabled")
        status, payload = adapter.post(
            "/api/settings/notify",
            {"id": "vibrate", "value": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(upstream.calls[-1], ("/api/settings/notify", {"id": "vibrate", "value": True}))

    def test_charge_gate_missing_is_readonly_with_explanation(self) -> None:
        power = FakePower(gate=False)
        adapter = runtime.ScreenSettingsAdapter(
            overview=FakeOverview(),
            power=power,
        )
        view = adapter.get("/api/settings/charge")
        item = next(item for item in view["items"] if item["id"] == "power_on")
        self.assertEqual(item["type"], "info")
        self.assertFalse(item["available"])
        self.assertEqual(item["error"], "screen_power_boot_gate_missing")
        self.assertIn("门控", item["note"])
        status, payload = adapter.post(
            "/api/settings/charge",
            {"id": "power_on", "value": True},
        )
        self.assertEqual(status, 503)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "screen_power_boot_gate_missing")
        self.assertTrue(payload["recovery_verified"])

    def test_charge_write_success_requires_readback(self) -> None:
        power = FakePower(gate=True)
        adapter = runtime.ScreenSettingsAdapter(power=power)
        status, payload = adapter.post(
            "/api/settings/charge",
            {"id": "power_on", "value": True},
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["item"]["id"], "power_on")
        self.assertEqual(payload["item"]["type"], "toggle")
        self.assertTrue(payload["power_on"])
        self.assertTrue(payload["nx_gate"])
        self.assertTrue(power.power_on)

    def test_charge_success_without_complete_native_readback_is_rejected(self) -> None:
        for readback in (
            None,
            {},
            {
                "enabled": True,
                "start": 70,
                "stop": 80,
                "power_on": True,
                "nx_gate": False,
            },
        ):
            with self.subTest(readback=readback):
                power = FakePower(gate=True)
                result = {
                    "ok": True,
                    "status": 200,
                    "available": True,
                    "value": True,
                }
                if readback is not None:
                    result["readback"] = readback
                power.write = lambda _value, result=result: copy.deepcopy(result)
                adapter = runtime.ScreenSettingsAdapter(power=power)
                status, payload = adapter.post(
                    "/api/settings/charge",
                    {"id": "power_on", "value": True},
                )
                self.assertEqual(status, 503, payload)
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["error"], "screen_contract_failed")

    def test_charge_failed_rollback_never_claims_success(self) -> None:
        power = FakePower(gate=True)
        power.fail = True
        adapter = runtime.ScreenSettingsAdapter(power=power)
        status, payload = adapter.post(
            "/api/settings/charge",
            {"id": "power_on", "value": True},
        )
        self.assertEqual(status, 503)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "screen_power_readback_mismatch")
        self.assertFalse(payload["recovery_verified"])


def make_root() -> Path:
    temp = Path(tempfile.mkdtemp(prefix="nx302j-screen-settings-generate-"))
    (temp / "etc/e5").mkdir(parents=True)
    (temp / "etc/e5/device-profile").write_text("nx302j\n", encoding="utf-8")
    (temp / "opt/nx-e5").mkdir(parents=True)
    shutil.copyfile(
        WORKSPACE / "tools/nx-display/nxpages.py",
        temp / "opt/nx-e5/nxpages.py",
    )
    shutil.copyfile(
        WORKSPACE / "tools/nx-display/nx-api.uc",
        temp / "opt/nx-e5/nx-api.uc",
    )
    return temp


class GeneratorTests(unittest.TestCase):
    def test_stage_installs_bridge_and_patches_only_two_runtime_hooks(self) -> None:
        generator = runpy.run_path(str(HERE / "generate.py"))
        root = make_root()
        self.addCleanup(shutil.rmtree, root, True)
        pending = generator["check"](root)
        self.assertEqual(len(pending), 7)
        changed = generator["stage"](root)
        self.assertEqual(len(changed), 7)
        pages = (root / "opt/nx-e5/nxpages.py").read_text(encoding="utf-8")
        nxapi = (root / "opt/nx-e5/nx-api.uc").read_text(encoding="utf-8")
        self.assertIn("import nx_screen_settings", pages)
        self.assertIn("MODULES=(nx_screen_settings,", pages)
        self.assertIn(generator["CHARGE_MARKER"], nxapi)
        self.assertIn("item.id != 'power_on'", nxapi)
        self.assertIn(generator["CHARGE_READY_MARKER"], nxapi)
        self.assertIn("let power_ready =", nxapi)
        self.assertIn("policy?.available === true", nxapi)
        self.assertIn("screen_power_unavailable", nxapi)
        for relative, _source, _mode in generator["FILES"]:
            self.assertTrue((root / relative).is_file(), relative)
        self.assertEqual(generator["check"](root), ())
        self.assertEqual(generator["stage"](root), ())

    def test_stage_upgrades_existing_charge_route_with_readiness_guard(self) -> None:
        generator = runpy.run_path(str(HERE / "generate.py"))
        root = make_root()
        self.addCleanup(shutil.rmtree, root, True)
        nxapi_path = root / "opt/nx-e5/nx-api.uc"
        source = nxapi_path.read_text(encoding="utf-8")
        routed = generator["_replace_once"](
            source,
            generator["CHARGE_ANCHOR"],
            generator["CHARGE_PATCH"],
            "legacy charge route",
        )
        self.assertIn(generator["CHARGE_MARKER"], routed)
        self.assertNotIn(generator["CHARGE_READY_MARKER"], routed)
        nxapi_path.write_text(routed, encoding="utf-8")
        generator["stage"](root)
        upgraded = nxapi_path.read_text(encoding="utf-8")
        self.assertEqual(upgraded.count(generator["CHARGE_MARKER"]), 1)
        self.assertEqual(upgraded.count(generator["CHARGE_READY_MARKER"]), 1)
        self.assertEqual(upgraded.count("let power_ready ="), 1)
        self.assertIn("screen_power_unavailable", upgraded)
        self.assertEqual(generator["check"](root), ())

    def test_wrong_profile_and_unknown_pages_refused_without_writes(self) -> None:
        generator = runpy.run_path(str(HERE / "generate.py"))
        root = make_root()
        self.addCleanup(shutil.rmtree, root, True)
        (root / "etc/e5/device-profile").write_text("changxing60\n", encoding="utf-8")
        before = (root / "opt/nx-e5/nxpages.py").read_bytes()
        with self.assertRaises(generator["GenerationError"]):
            generator["stage"](root)
        self.assertEqual((root / "opt/nx-e5/nxpages.py").read_bytes(), before)
        self.assertFalse((root / "opt/nx-e5/nx_screen_settings.py").exists())

        (root / "etc/e5/device-profile").write_text("nx302j\n", encoding="utf-8")
        pages = root / "opt/nx-e5/nxpages.py"
        pages.write_text("import nxupstream\n", encoding="utf-8")
        before = pages.read_bytes()
        with self.assertRaises(generator["GenerationError"]):
            generator["stage"](root)
        self.assertEqual(pages.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
