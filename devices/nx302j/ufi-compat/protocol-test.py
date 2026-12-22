#!/usr/bin/env python3
"""Offline HTTP protocol check for the staged NX302J UFI-TOOLS runtime.

This program composes runtime-stage.py and the UFI overlay stage.py in a
temporary NX302J root, imports the staged UFI-TOOLS package, starts a real
HTTP server on its configured 2333 port, and exercises the authentication and
UFI Panel hotspot routes. The standard UCI hotspot module is replaced by the
local Node.js bridge harness. No device, service, network interface, UCI
configuration, or hostapd state is written.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import hmac
import http.client
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import urllib.parse


sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
RUNTIME_STAGE = HERE / "runtime-stage.py"
OVERLAY_STAGE = HERE / "stage.py"
BRIDGE = HERE / "nx-ufi-bridge.uc"
HARNESS = HERE / "ucode_harness.cjs"
DEVICE_HARNESS = HERE.parent / "ufi-device" / "ucode_harness.cjs"
NODE = shutil.which("node")

TOKEN_ENV = "UFI_TOOLS_TOKEN_SHA256"
DEFAULT_WEAK_TOKEN_SHA256 = (
    "8c6976e5b5410415bde908bd4dee15dfb167a9c873fc4bb8a81f6f2ab448a918"
)
REQUEST_SECRET_KEY = "minikano_kOyXz0Ciz4V7wR0IeKmJFYFQ20jd"

TEST_PASSPHRASE = "ProtocolSmoke-Only-9x!"
TEST_TOKEN_HASH = hashlib.sha256(TEST_PASSPHRASE.encode("utf-8")).hexdigest()

SSID = "NX302J-4BDC"
PASSWORD = "FixtureOnly-Wifi9x!"
NEW_PASSWORD = "FixtureOnly-New9x!"
B64_PASSWORD = base64.b64encode(PASSWORD.encode("ascii")).decode("ascii")
B64_NEW_PASSWORD = base64.b64encode(NEW_PASSWORD.encode("ascii")).decode("ascii")

RUNTIME_CONFIG = "etc/ufi-tools/config.json"
UI_COMPAT = "usr/lib/ufi-tools/ufitools/api/ui_compat.py"
ADAPTER = "usr/lib/ufi-tools/ufitools/api/nx_ufi.py"
BRIDGE_TARGET = "usr/libexec/nx302j/ufi-hotspot.uc"
DEVICE_AGGREGATOR = "usr/libexec/nx302j/ufi-device.uc"
DEVICE_ADAPTER = "usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py"
DEVICE_ROUTES = "usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py"
KANO_ROUTES = "usr/lib/ufi-tools/ufitools/api/nx_ufi_kano_routes.py"
PROFILE = "etc/e5/device-profile"
CHECK_NAMES = (
    "runtime-stage",
    "strong-auth-config",
    "overlay-stage",
    "http-2333",
    "http-401",
    "status-read",
    "kano-hotspot-status",
    "kano-hotspot-config",
    "kano-hotspot-state",
    "kano-power-saving",
    "hostapd-down-state",
    "switch-wifi-module",
    "switch-wifi-chip",
    "set-ssid",
    "set-key",
    "error-semantics",
    "password-redaction",
    "device-auth-boundary",
    "device-base-info",
    "device-usb-status",
    "device-selinux",
    "device-rndis-switch",
    "device-error-semantics",
)


class ProtocolFailure(Exception):
    """A safe protocol check failure without credential contents."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ProtocolFailure(message)


def _run(command: list[str], *, env_extra: dict[str, str] | None = None) -> str:
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        environment.update(env_extra)
    completed = subprocess.run(
        command,
        cwd=str(E5_ROOT),
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise ProtocolFailure(
            "command failed with exit code %s: %s"
            % (completed.returncode, detail[:300] or "<no stderr>")
        )
    return completed.stdout.decode("utf-8", "replace")


def _stage_runtime(root: Path) -> None:
    root.mkdir(parents=True)
    (root / PROFILE).parent.mkdir(parents=True)
    (root / PROFILE).write_text("nx302j\n", encoding="ascii")
    python = sys.executable
    _run(
        [python, "-B", "-X", "utf8", str(RUNTIME_STAGE), "--root", str(root)],
        env_extra={TOKEN_ENV: TEST_TOKEN_HASH},
    )
    _run(
        [python, "-B", "-X", "utf8", str(RUNTIME_STAGE), "--root", str(root), "--check"],
    )
    config_path = root / RUNTIME_CONFIG
    _require(config_path.is_file(), "staged config.json is missing")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    _require(config.get("port") == 2333, "staged port must be 2333")
    _require(config.get("bind") == "0.0.0.0", "staged bind must be 0.0.0.0")
    _require(config.get("login_token_enabled") is True, "token authentication must stay enabled")
    _require(config.get("kano_weak_token") is False, "kano_weak_token must be false")
    token = config.get("login_token")
    _require(
        isinstance(token, str)
        and len(token) == 64
        and all(char in "0123456789abcdef" for char in token)
        and token != DEFAULT_WEAK_TOKEN_SHA256,
        "staged login_token must be a non-default SHA-256 digest",
    )


def _stage_overlay(root: Path) -> None:
    python = sys.executable
    _run([python, "-B", "-X", "utf8", str(OVERLAY_STAGE), "--root", str(root)])
    _run([python, "-B", "-X", "utf8", str(OVERLAY_STAGE), "--root", str(root), "--check"])
    for relative in (
        BRIDGE_TARGET,
        ADAPTER,
        DEVICE_AGGREGATOR,
        DEVICE_ADAPTER,
        DEVICE_ROUTES,
        KANO_ROUTES,
        UI_COMPAT,
    ):
        _require((root / relative).is_file(), "staged overlay file is missing: " + relative)
    patched = (root / UI_COMPAT).read_text(encoding="utf-8")
    _require("NX302J_UFI_COMPAT_V1" in patched, "ui_compat.py was not patched")
    _require(
        "NX302J_UFI_DEVICE_V1" in (root / DEVICE_AGGREGATOR).read_text(encoding="utf-8"),
        "ufi-device.uc was not staged",
    )
    _require(
        "NX302J_UFI_DEVICE_ROUTES_V1"
        in (root / DEVICE_ROUTES).read_text(encoding="utf-8"),
        "nx_ufi_device_routes.py was not staged",
    )
    _require(
        "NX302J_UFI_KANO_ROUTES_V1"
        in (root / KANO_ROUTES).read_text(encoding="utf-8"),
        "nx_ufi_kano_routes.py was not staged",
    )


def _signed_headers(
    method: str,
    signed_path: str,
    *,
    token: str = TEST_TOKEN_HASH,
    good_signature: bool = True,
    timestamp: str = "1766000000000",
) -> dict[str, str]:
    payload = ("minikano%s%s%s" % (method.upper(), signed_path, timestamp)).encode(
        "utf-8"
    )
    mac = hmac.new(
        REQUEST_SECRET_KEY.encode("utf-8"),
        payload,
        hashlib.md5,
    ).digest()
    middle = len(mac) // 2
    signature = hashlib.sha256(
        hashlib.sha256(mac[:middle]).digest()
        + hashlib.sha256(mac[middle:]).digest()
    ).hexdigest()
    if not good_signature:
        signature = "0" * 64
    return {
        "kano-t": timestamp,
        "kano-sign": signature,
        "authorization": token,
    }


def _owner_snapshot(
    *,
    ssid: str = SSID,
    up: bool = True,
    secured: bool = True,
    band: str | None = "5G",
    channel: int = 36,
    freq: int | None = 5180,
    hidden: bool = False,
) -> dict[str, object]:
    return {
        "known": True,
        "wifi": {
            "ssid": ssid,
            "enabled": up,
            "up": up,
            "pending": False,
            "state": "on" if up else "off",
            "error": None,
            "channel": channel,
            "freq": freq,
            "band": band,
            "secured": secured,
            "hidden": hidden,
            "qr_revision": "fixture",
        },
        "clients": [],
    }


def _scenario(
    *,
    snapshot: dict[str, object] | None = None,
    key: str | None = PASSWORD,
    responses: dict[str, object] | None = None,
    action_result: dict[str, object] | None = None,
    applied: list[str] | None = None,
    trace_path: Path | None = None,
    kano_status: dict[str, object] | None = None,
    kano_set_result: dict[str, object] | None = None,
    kano_configure_result: dict[str, object] | None = None,
) -> dict[str, object]:
    scenario: dict[str, object] = {}
    if snapshot is not None:
        wifi = snapshot["wifi"]
        secured = wifi["secured"] is True
        scenario["hotspotFields"] = {
            "WiFiModuleSwitch": "1" if wifi["up"] is True else "0",
            "ResponseList": [{
                "AccessPointSwitchStatus": "1" if wifi["up"] is True else "0",
                "AccessPointIndex": 0,
                "ChipIndex": "1" if wifi["band"] == "5G" else "0",
                "SSID": wifi["ssid"],
                "Password": (
                    base64.b64encode(str(key or "").encode("ascii")).decode("ascii")
                    if secured else ""
                ),
                "AuthMode": "WPA2PSK" if secured else "OPEN",
                "ApMaxStationNumber": "8",
                "ApBroadcastDisabled": "1" if wifi["hidden"] else "0",
                "ApIsolate": "0",
                "QrImageUrl": "/linux/placeholder.svg",
            }],
        }
    if action_result is None:
        for route in ("POST /settings/hotspot", "POST /wifi"):
            if route not in (responses or {}):
                continue
            value = responses[route]
            entry = value[0] if isinstance(value, list) and value else value
            if isinstance(entry, dict) and entry.get("ok") is True:
                action_result = {"ok": True, "result": "success"}
                if applied is not None:
                    action_result["applied"] = list(applied)
            else:
                error = entry.get("error") if isinstance(entry, dict) else None
                action_result = {
                    "ok": False,
                    "error": error or "NX302J 热点操作失败",
                }
            break
    if action_result is not None:
        scenario["hotspotActionResult"] = action_result
    if kano_status is not None:
        scenario["hotspotKanoStatus"] = kano_status
    elif snapshot is not None:
        wifi = snapshot["wifi"]
        band = "5" if wifi["band"] == "5G" else "2"
        channel = str(wifi["channel"])
        scenario["hotspotKanoStatus"] = {
            "available": True,
            "status": {
                "state": "enabled" if wifi["up"] is True else "disabled",
                "enabled": wifi["up"] is True,
                "ssid": wifi["ssid"],
                "passphrase": str(key or "") if wifi["secured"] is True else "",
                "security": "wpa2" if wifi["secured"] is True else "open",
                "bands": [band],
                "channels": [channel],
                "max_bandwidth": "80",
                "runtime_channel": channel,
                "runtime_frequency_mhz": wifi["freq"],
                "runtime_bandwidth": "80",
                "runtime_center_channel": None,
                "hidden": wifi["hidden"] is True,
                "max_clients": 8,
                "auto_shutdown": False,
                "shutdown_timeout_ms": 0,
                "mac_randomization": "none",
                "bssid": "aa:bb:cc:dd:ee:01",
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
    scenario["hotspotKanoSetResult"] = (
        kano_set_result if kano_set_result is not None else {"ok": True}
    )
    scenario["hotspotKanoConfigureResult"] = (
        kano_configure_result
        if kano_configure_result is not None
        else {
            "ok": True,
            "changed": [],
            "restart": True,
            "country": "",
        }
    )
    if trace_path is not None:
        scenario["traceFile"] = str(trace_path)
    return scenario


def _set_scenario(scenario: dict[str, object]) -> None:
    os.environ["UFI_HARNESS_SCENARIO"] = json.dumps(
        scenario,
        ensure_ascii=False,
    )


def _clear_trace(trace_path: Path) -> None:
    try:
        trace_path.unlink()
    except FileNotFoundError:
        pass


def _read_trace(trace_path: Path) -> dict[str, object]:
    _require(trace_path.is_file(), "bridge harness trace was not produced")
    return json.loads(trace_path.read_text(encoding="utf-8"))


def _http(
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        payload = response.read()
        response_headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, payload, response_headers
    finally:
        connection.close()


def _json_body(payload: bytes) -> dict[str, object]:
    parsed = json.loads(payload.decode("utf-8"))
    _require(isinstance(parsed, dict), "HTTP response is not a JSON object")
    return parsed


def _form_body(values: dict[str, object]) -> bytes:
    encoded: dict[str, str] = {}
    for key, value in values.items():
        encoded[key] = str(value)
    return urllib.parse.urlencode(encoded).encode("ascii")


DEVICE_LINUX_HEX = (
    "5f61000042434142010200002f009e00000000000000000000000000fea6e768"
)
DEVICE_DF_OUTPUT = (
    "Filesystem 1024-blocks Used Available Capacity Mounted on\n"
    "/dev/sda77 1048576 524288 524288 50% /\n"
)


def _write_fixture_file(root: Path, relative: str, content: str) -> None:
    path = root / relative.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _prepare_device_root(root: Path) -> None:
    _write_fixture_file(root, "/sys/firmware/devicetree/base/model", "NX302J\x00")
    _write_fixture_file(
        root,
        "/proc/stat",
        "cpu  100 0 50 850 0 0 0 0 0 0\n"
        "cpu0 60 0 20 420 0 0 0 0 0 0\n"
        "cpu1 40 0 30 430 0 0 0 0 0 0\n",
    )
    _write_fixture_file(
        root,
        "/proc/meminfo",
        "MemTotal:        4000000 kB\n"
        "MemAvailable:    1000000 kB\n"
        "SwapTotal:       1000000 kB\n"
        "SwapFree:         500000 kB\n",
    )
    _write_fixture_file(root, "/proc/uptime", "12345.78 0.00\n")
    _write_fixture_file(
        root,
        "/sys/class/thermal/thermal_zone0/type",
        "cpu-thermal\n",
    )
    _write_fixture_file(
        root,
        "/sys/class/thermal/thermal_zone0/temp",
        "42500\n",
    )
    _write_fixture_file(
        root,
        "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq",
        "1800000\n",
    )
    _write_fixture_file(
        root,
        "/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq",
        "2400000\n",
    )
    _write_fixture_file(
        root,
        "/sys/class/power_supply/sc27xx-fgu/type",
        "Battery\n",
    )
    _write_fixture_file(
        root,
        "/sys/class/power_supply/sc27xx-fgu/capacity",
        "93\n",
    )
    _write_fixture_file(
        root,
        "/sys/class/power_supply/sc27xx-fgu/status",
        "Not charging\n",
    )
    _write_fixture_file(
        root,
        "/sys/class/power_supply/sc27xx-fgu/current_now",
        "500000\n",
    )
    _write_fixture_file(
        root,
        "/sys/class/power_supply/sc27xx-fgu/voltage_now",
        "4300000\n",
    )
    _write_fixture_file(
        root,
        "/sys/class/udc/25100000.dwc3/current_speed",
        "high-speed\n",
    )
    _write_fixture_file(
        root,
        "/sys/bus/usb/devices/1-1/product",
        "USB NCM Ethernet\n",
    )
    _write_fixture_file(root, "/sys/bus/usb/devices/1-1/speed", "480\n")
    _write_fixture_file(root, "/sys/fs/selinux/enforce", "1\n")


def _make_device_charge() -> dict[str, object]:
    return {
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


def _make_device_e5_charge() -> dict[str, object]:
    charge = _make_device_charge()
    return {
        key: charge[key]
        for key in (
            "ok",
            "available",
            "capacity",
            "current_ma",
            "status",
            "online",
            "enabled",
            "start",
            "stop",
            "power_on",
            "full_once",
            "stopped",
        )
    }


def _make_device_usb(net_mode: str) -> dict[str, object]:
    return {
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
        "net_mode": net_mode,
        "net_scope": "permanent",
        "net_auto": 0,
        "net_available": 0,
        "net_current": net_mode,
        "net_next": net_mode,
        "net_policy_error": 0,
        "net_supported": [net_mode],
        "net_boot": {"mode": net_mode, "error": ""},
        "lan_auto": 0,
        "pending": 0,
        "requested_role": "",
        "last_error": "",
    }


def _make_device_boot() -> dict[str, object]:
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
        "control_hex": DEVICE_LINUX_HEX,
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


def _device_scenario(root: Path, net_mode: str = "ncm") -> dict[str, object]:
    return {
        "root": root.as_posix(),
        "ubus": {
            "e5-charge.get": {"stdout": _make_device_e5_charge()},
            "device-usb.get": {"stdout": _make_device_usb(net_mode)},
            "nxboot.status": {"stdout": _make_device_boot()},
        },
        "hotspotSnapshot": {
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
            "qr_revision": "fixture",
            "revision": "fixture",
            "error": None,
            "clients_known": True,
            "clients": [],
        },
        "df": {"exit": 0, "stdout": DEVICE_DF_OUTPUT},
    }


def _set_device_scenario(scenario: dict[str, object]) -> None:
    os.environ["UFI_DEVICE_HARNESS_SCENARIO"] = json.dumps(
        scenario,
        ensure_ascii=False,
    )


def _actions(trace: dict[str, object]) -> list[dict[str, object]]:
    calls = trace.get("hotspotCalls", [])
    _require(isinstance(calls, list), "bridge harness hotspotCalls is malformed")
    return [
        call["form"] for call in calls
        if isinstance(call, dict) and call.get("method") == "ufi_action"
    ]


def _kano_calls(trace: dict[str, object], method: str) -> list[dict[str, object]]:
    calls = trace.get("hotspotCalls", [])
    _require(isinstance(calls, list), "bridge harness hotspotCalls is malformed")
    return [
        call for call in calls
        if isinstance(call, dict) and call.get("method") == method
    ]


def _json_post(
    port: int,
    path: str,
    body: dict[str, object],
    *,
    authorized: bool = True,
) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"}
    if authorized:
        headers.update(_signed_headers("POST", path))
    status, payload, _response_headers = _http(
        port,
        "POST",
        path,
        headers=headers,
        body=json.dumps(body, separators=(",", ":")).encode("utf-8"),
    )
    return status, payload


def _post_action(
    port: int,
    form: dict[str, object],
    *,
    authorized: bool = True,
) -> tuple[int, bytes]:
    headers = _signed_headers("POST", "/api/ui/action") if authorized else None
    status, payload, _response_headers = _http(
        port,
        "POST",
        "/api/ui/action",
        headers=headers,
        body=_form_body(form),
    )
    return status, payload


@contextlib.contextmanager
def _staged_application(root: Path):
    saved_modules = {
        name: module
        for name, module in list(sys.modules.items())
        if name == "ufitools" or name.startswith("ufitools.")
    }
    synthetic_modules = []
    for name in ("termios", "tty"):
        if name in sys.modules:
            continue
        try:
            importlib.import_module(name)
        except (ImportError, NameError):
            # app.py imports at.py, which imports these POSIX-only modules at
            # import time. The HTTP protocol check never invokes an AT backend.
            sys.modules[name] = types.ModuleType(name)
            synthetic_modules.append(name)
    for name in saved_modules:
        sys.modules.pop(name, None)

    environment_names = (
        "UFI_TOOLS_DATA",
        "UFI_TOOLS_WWW",
        "UFI_TOOLS_SHIM",
        "UFI_HARNESS_BRIDGE",
        "UFI_HARNESS_SCENARIO",
        "UFI_HARNESS_TRACE",
        "UFI_DEVICE_HARNESS_SOURCE",
        "UFI_DEVICE_HARNESS_SCENARIO",
        "PYTHONDONTWRITEBYTECODE",
    )
    saved_environment = {name: os.environ.get(name) for name in environment_names}
    python_root = str(root / "usr/lib/ufi-tools")
    sys.path.insert(0, python_root)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["UFI_TOOLS_DATA"] = str(root / "etc/ufi-tools")
    os.environ["UFI_TOOLS_WWW"] = str(root / "usr/share/ufi-tools/www")
    os.environ["UFI_TOOLS_SHIM"] = str(root / "usr/share/ufi-tools/www-linux")
    os.environ["UFI_HARNESS_BRIDGE"] = str(BRIDGE)
    os.environ.pop("UFI_HARNESS_TRACE", None)
    os.environ["UFI_DEVICE_HARNESS_SOURCE"] = str(root / DEVICE_AGGREGATOR)
    importlib.invalidate_caches()
    try:
        ufitools = importlib.import_module("ufitools")
        app_module = importlib.import_module("ufitools.app")
        config_module = importlib.import_module("ufitools.config")
        nx_ufi = importlib.import_module("ufitools.api.nx_ufi")
        nx_ufi_device = importlib.import_module("ufitools.api.nx_ufi_device")
        nx_ufi.UCODE_PATH = NODE
        nx_ufi.BRIDGE_PATH = str(HARNESS)
        nx_ufi_device.UCODE_PATH = NODE
        nx_ufi_device.AGGREGATOR_PATH = str(DEVICE_HARNESS)
        config = config_module.Config(data_dir=str(root / "etc/ufi-tools"))
        app = app_module.Application(
            config=config,
            static_root=str(root / "usr/share/ufi-tools/www"),
            logger=lambda _message: None,
        )
        yield app, nx_ufi
    finally:
        for name in list(sys.modules):
            if name == "ufitools" or name.startswith("ufitools."):
                sys.modules.pop(name, None)
        for name in synthetic_modules:
            sys.modules.pop(name, None)
        sys.modules.update(saved_modules)
        if sys.path and sys.path[0] == python_root:
            sys.path.pop(0)
        for name, value in saved_environment.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        importlib.invalidate_caches()


def run_protocol_smoke(*, port: int | None = None) -> dict[str, object]:
    """Run the staged HTTP protocol smoke test and return a safe summary."""
    _require(NODE is not None, "Node.js is required for the offline bridge harness")
    _require(BRIDGE.is_file(), "missing nx-ufi-bridge.uc")
    _require(HARNESS.is_file(), "missing ucode_harness.cjs")
    _require(DEVICE_HARNESS.is_file(), "missing ufi-device/ucode_harness.cjs")
    _require(
        port is None or 1 <= int(port) <= 65535,
        "protocol port must be between 1 and 65535",
    )

    checks: list[str] = []
    with tempfile.TemporaryDirectory(prefix="nx302j-ufi-protocol-") as directory:
        root = Path(directory) / "root"
        _stage_runtime(root)
        checks.extend(("runtime-stage", "strong-auth-config"))
        _stage_overlay(root)
        checks.append("overlay-stage")

        trace_path = Path(directory) / "bridge-trace.json"
        device_root = Path(directory) / "device-root"
        _prepare_device_root(device_root)
        _set_device_scenario(_device_scenario(device_root, "ncm"))
        with _staged_application(root) as (app, _nx_ufi):
            # The default path deliberately passes None so Application reads
            # port 2333 from the staged config, matching the procd service.
            server = app.make_server(bind="127.0.0.1", port=port, quiet=True)
            actual_port = int(server.server_address[1])
            expected_port = 2333 if port is None else int(port)
            _require(
                actual_port == expected_port,
                "HTTP server did not bind to the requested port",
            )
            checks.append("http-%s" % actual_port)
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                name="nx302j-ufi-protocol-http",
                daemon=True,
            )
            thread.start()
            try:
                _exercise_http(actual_port, trace_path, checks, device_root)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    expected_checks = tuple(
        "http-%s" % (2333 if port is None else int(port))
        if name == "http-2333" else name
        for name in CHECK_NAMES
    )
    _require(
        tuple(checks) == expected_checks,
        "protocol check summary is incomplete or out of order",
    )
    return {
        "status": "passed",
        "checks": checks,
        "port": 2333 if port is None else int(port),
        "bind": "127.0.0.1",
        "config_bind": "0.0.0.0",
        "simulation": "Node.js bridge and device harnesses with mocked NX302J owners; no hardware write",
        "hardware_verified": False,
    }


def _exercise_http(
    port: int,
    trace_path: Path,
    checks: list[str],
    device_root: Path,
) -> None:
    fields_path = "/api/ui/fields"
    fields_query = "?cmd=queryWiFiModuleSwitch,queryAccessPointInfo"
    action_path = "/api/ui/action"

    snapshot = _owner_snapshot()
    _set_scenario(_scenario(snapshot=snapshot, trace_path=trace_path))

    # Unauthenticated reads and writes must be stopped before the bridge.
    _clear_trace(trace_path)
    status, payload, _headers = _http(port, "GET", fields_path + fields_query)
    _require(status == 401 and payload == b"", "missing auth headers must return HTTP 401")
    _require(not trace_path.exists(), "unauthenticated GET reached the bridge")
    status, payload, _headers = _http(
        port,
        "GET",
        fields_path + fields_query,
        headers=_signed_headers(
            "GET",
            fields_path,
            token=hashlib.sha256(b"wrong-fixture").hexdigest(),
        ),
    )
    _require(status == 401 and payload == b"", "wrong token must return HTTP 401")
    _require(not trace_path.exists(), "wrong-token GET reached the bridge")
    status, payload, _headers = _http(
        port,
        "GET",
        fields_path + fields_query,
        headers=_signed_headers("GET", fields_path, good_signature=False),
    )
    _require(status == 401 and payload == b"", "wrong signature must return HTTP 401")
    _require(not trace_path.exists(), "wrong-signature GET reached the bridge")
    status, payload, _headers = _http(
        port,
        "POST",
        action_path,
        body=_form_body({
            "action": "setAccessPointInfo",
            "SSID": "NX302J-UNAUTH",
            "AuthMode": "WPA2PSK",
            "EncrypType": "CCMP",
            "Password": B64_PASSWORD,
        }),
    )
    _require(status == 401 and payload == b"", "unauthenticated action must return HTTP 401")
    _require(not trace_path.exists(), "unauthenticated POST reached the bridge")
    checks.append("http-401")

    # Discovery/read path used by the UFI frontend and UFI Panel.
    _clear_trace(trace_path)
    status, payload, _headers = _http(
        port,
        "GET",
        fields_path + fields_query,
        headers=_signed_headers("GET", fields_path),
    )
    _require(status == 200, "signed hotspot field read must return HTTP 200")
    fields = _json_body(payload)
    _require(
        set(fields) == {"WiFiModuleSwitch", "ResponseList"},
        "hotspot discovery must return top-level UFI fields",
    )
    _require(fields.get("WiFiModuleSwitch") == "1", "WiFiModuleSwitch must reflect hostapd up")
    points = fields.get("ResponseList")
    _require(isinstance(points, list) and len(points) == 1, "ResponseList must contain one AP")
    point = points[0]
    _require(point.get("AccessPointSwitchStatus") == "1", "AP status must reflect hostapd up")
    _require(point.get("ChipIndex") == "1", "5 GHz AP must map to ChipIndex 1")
    _require(point.get("SSID") == SSID, "SSID read does not match the owner snapshot")
    _require(point.get("Password") == B64_PASSWORD, "Password must be base64 of the owner key")
    _require(point.get("AuthMode") == "WPA2PSK", "secured AP must report WPA2PSK")
    trace = _read_trace(trace_path)
    _require(not _actions(trace), "hotspot discovery must not call an action")
    checks.append("status-read")

    # UFI Panel 1.9.3 KANO-native hotspot contract. This is the route the
    # current APK uses before falling back to the legacy /api/ui/fields page.
    _set_scenario(_scenario(snapshot=snapshot, trace_path=trace_path))
    status, payload, _headers = _http(port, "GET", "/api/hotspot")
    _require(status == 401 and payload == b"", "/api/hotspot must require auth")
    status, payload, _headers = _http(
        port,
        "GET",
        "/api/hotspot",
        headers=_signed_headers("GET", "/api/hotspot"),
    )
    _require(status == 200, "signed /api/hotspot must return HTTP 200")
    kano = _json_body(payload)
    _require(kano.get("result") == "success", "/api/hotspot result mismatch")
    kano_status = kano.get("status")
    _require(isinstance(kano_status, dict), "/api/hotspot status missing")
    _require(kano_status.get("ssid") == SSID, "/api/hotspot SSID mismatch")
    _require(
        kano_status.get("passphrase") == PASSWORD,
        "/api/hotspot passphrase mismatch",
    )
    _require(kano_status.get("security") == "wpa2", "/api/hotspot security mismatch")
    _require(
        kano_status.get("bands") == ["5"],
        "/api/hotspot band projection mismatch",
    )
    _require(
        kano_status.get("boot_autostart") is True
        and kano_status.get("boot_autostart_delay_seconds") == 10,
        "/api/hotspot boot autostart defaults mismatch",
    )
    _require(
        isinstance(kano.get("capabilities"), dict)
        and kano["capabilities"].get("band_5g") is True,
        "/api/hotspot capabilities mismatch",
    )
    trace = _read_trace(trace_path)
    _require(
        len(_kano_calls(trace, "kano_status")) == 1,
        "/api/hotspot did not call the KANO status owner",
    )
    checks.append("kano-hotspot-status")

    _clear_trace(trace_path)
    status, payload = _json_post(
        port,
        "/api/hotspot/config",
        {
            "ssid": "KANO-Fixture",
            "hidden": False,
            "channel": "149",
            "max_bandwidth": "80",
        },
        authorized=False,
    )
    _require(status == 401, "unauthenticated /api/hotspot/config must return 401")
    status, payload = _json_post(
        port,
        "/api/hotspot/config",
        {
            "ssid": "KANO-Fixture",
            "hidden": False,
            "channel": "149",
            "max_bandwidth": "80",
        },
    )
    _require(status == 200, "/api/hotspot/config must return HTTP 200")
    config_reply = _json_body(payload)
    _require(
        config_reply.get("result") == "success"
        and config_reply.get("data", {}).get("output") == "ok",
        "/api/hotspot/config response mismatch",
    )
    config_calls = _kano_calls(_read_trace(trace_path), "kano_configure")
    _require(len(config_calls) == 1, "hotspot config owner call missing")
    _require(
        config_calls[0].get("changes") == {
            "ssid": "KANO-Fixture",
            "hidden": False,
            "channel": "149",
            "max_bandwidth": "80",
        },
        "/api/hotspot/config changes were not forwarded intact",
    )
    checks.append("kano-hotspot-config")

    _clear_trace(trace_path)
    status, payload = _json_post(
        port, "/api/hotspot/state", {"enabled": True}
    )
    _require(status == 200, "/api/hotspot/state must return HTTP 200")
    state_reply = _json_body(payload)
    _require(
        state_reply.get("result") == "success"
        and state_reply.get("status", {}).get("enabled") is True,
        "/api/hotspot/state response mismatch",
    )
    set_calls = _kano_calls(_read_trace(trace_path), "kano_set")
    _require(
        len(set_calls) == 1 and set_calls[0].get("enabled") is True,
        "/api/hotspot/state owner call missing",
    )
    checks.append("kano-hotspot-state")

    status, payload, _headers = _http(
        port,
        "GET",
        "/api/power_saving_mode",
        headers=_signed_headers("GET", "/api/power_saving_mode"),
    )
    _require(status == 200, "/api/power_saving_mode GET must return 200")
    power = _json_body(payload)
    _require(
        power.get("power_saving_mode_enabled") is False
        and power.get("power_saving_mode_active") is False,
        "/api/power_saving_mode default state mismatch",
    )
    status, payload = _json_post(
        port,
        "/api/power_saving_mode",
        {"enabled": True, "charge_auto_enabled": True},
    )
    _require(status == 200, "/api/power_saving_mode POST must return 200")
    power = _json_body(payload)
    _require(
        power.get("result") == "success"
        and power.get("power_saving_mode_enabled") is True
        and power.get("charge_auto_enabled") is True,
        "/api/power_saving_mode POST response mismatch",
    )
    _json_post(port, "/api/power_saving_mode", {"enabled": False})
    checks.append("kano-power-saving")

    # Actual hostapd status, not a configured-on flag.
    _set_scenario(
        _scenario(
            snapshot=_owner_snapshot(up=False, band="5G", channel=36, freq=None),
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload, _headers = _http(
        port,
        "GET",
        fields_path + fields_query,
        headers=_signed_headers("GET", fields_path),
    )
    _require(status == 200, "down-hostapd field read must return HTTP 200")
    down_fields = _json_body(payload)
    _require(down_fields.get("WiFiModuleSwitch") == "0", "down hostapd must report module off")
    down_point = down_fields["ResponseList"][0]
    _require(down_point.get("AccessPointSwitchStatus") == "0", "down hostapd must report AP off")
    checks.append("hostapd-down-state")

    # Module switch action -> standard hotspot ufi_action.
    _set_scenario(
        _scenario(
            snapshot=snapshot,
            responses={"POST /wifi": [{"ok": True}]},
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload = _post_action(
        port,
        {"action": "switchWiFiModule", "SwitchOption": "1"},
    )
    _require(status == 200, "switchWiFiModule must return HTTP 200 on owner success")
    _require(_json_body(payload) == {"result": "success"}, "switch action response is invalid")
    trace = _read_trace(trace_path)
    actions = _actions(trace)
    _require(len(actions) == 1, "switchWiFiModule must issue one ufi_action")
    _require(
        actions[0].get("action") == "switchWiFiModule" and
        actions[0].get("SwitchOption") == "1",
        "switchWiFiModule must delegate the original switch form",
    )
    checks.append("switch-wifi-module")

    # Band switch action is the UFI frontend's off -> chip1/chip2 start path.
    _set_scenario(
        _scenario(
            snapshot=snapshot,
            responses={"POST /wifi": [{"ok": True}]},
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload = _post_action(
        port,
        {
            "action": "switchWiFiChip",
            "ChipEnum": "chip2",
            "GuestEnable": "0",
        },
    )
    _require(status == 200, "matching switchWiFiChip must return HTTP 200")
    _require(_json_body(payload) == {"result": "success"}, "chip switch response is invalid")
    trace = _read_trace(trace_path)
    actions = _actions(trace)
    _require(
        len(actions) == 1 and
        actions[0].get("action") == "switchWiFiChip" and
        actions[0].get("ChipEnum") == "chip2",
        "matching band switch must delegate to standard hotspot.uc",
    )
    checks.append("switch-wifi-chip")

    # Mismatch must be rejected with HTTP 500 and no owner write.
    _set_scenario(
        _scenario(
            snapshot=snapshot,
            action_result={
                "ok": False,
                "error": "无线频段切换不受支持",
            },
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload = _post_action(
        port,
        {
            "action": "switchWiFiChip",
            "ChipEnum": "chip1",
            "GuestEnable": "0",
        },
    )
    _require(status == 500, "mismatched band switch must return HTTP 500")
    _require(
        _json_body(payload).get("error") == "无线频段切换不受支持",
        "mismatched band switch error text is wrong",
    )
    actions = _actions(_read_trace(trace_path))
    _require(
        len(actions) == 1 and actions[0].get("ChipEnum") == "chip1",
        "band mismatch request was not delegated to hotspot.uc",
    )

    # SSID-only change path.
    new_ssid = "NX302J-C13-NEW"
    _set_scenario(
        _scenario(
            snapshot=snapshot,
            responses={"POST /settings/hotspot": [{"ok": True}]},
            applied=["ssid"],
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload = _post_action(
        port,
        {
            "action": "setAccessPointInfo",
            "SSID": new_ssid,
            "AuthMode": "WPA2PSK",
            "EncrypType": "CCMP",
            "Password": B64_PASSWORD,
            "ApMaxStationNumber": "8",
            "ApBroadcastDisabled": "0",
            "ApIsolate": "0",
            "ChipIndex": "1",
            "AccessPointIndex": "0",
        },
    )
    _require(status == 200, "SSID update must return HTTP 200")
    _require(
        _json_body(payload) == {"result": "success", "applied": ["ssid"]},
        "SSID update response shape is wrong",
    )
    trace = _read_trace(trace_path)
    actions = _actions(trace)
    _require(len(actions) == 1, "SSID-only update must issue one ufi_action")
    _require(
        actions[0].get("SSID") == new_ssid,
        "SSID update did not delegate the new SSID",
    )
    checks.append("set-ssid")

    # Password-only change path.
    _set_scenario(
        _scenario(
            snapshot=snapshot,
            responses={"POST /settings/hotspot": [{"ok": True}]},
            applied=["key"],
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload = _post_action(
        port,
        {
            "action": "setAccessPointInfo",
            "SSID": SSID,
            "AuthMode": "WPA2PSK",
            "EncrypType": "CCMP",
            "Password": B64_NEW_PASSWORD,
            "ApMaxStationNumber": "8",
            "ApBroadcastDisabled": "0",
            "ApIsolate": "0",
            "ChipIndex": "1",
            "AccessPointIndex": "0",
        },
    )
    _require(status == 200, "password update must return HTTP 200")
    _require(
        _json_body(payload) == {"result": "success", "applied": ["key"]},
        "password update response shape is wrong",
    )
    _require(
        NEW_PASSWORD.encode("utf-8") not in payload
        and B64_NEW_PASSWORD.encode("ascii") not in payload,
        "password update response echoed the password",
    )
    trace = _read_trace(trace_path)
    actions = _actions(trace)
    _require(len(actions) == 1, "password-only update must issue one ufi_action")
    _require(
        actions[0].get("Password") == B64_NEW_PASSWORD,
        "password update did not delegate the encoded key",
    )
    checks.append("set-key")

    # Failure semantics: no result=success on hardware failure, and no leaked key.
    _set_scenario(
        _scenario(
            snapshot=snapshot,
            responses={
                "POST /settings/hotspot": [{
                    "status": 503,
                    "ok": False,
                    "error": "热点配置重载未确认",
                }],
            },
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload = _post_action(
        port,
        {
            "action": "setAccessPointInfo",
            "SSID": SSID,
            "AuthMode": "WPA2PSK",
            "EncrypType": "CCMP",
            "Password": B64_NEW_PASSWORD,
            "ApMaxStationNumber": "8",
            "ApBroadcastDisabled": "0",
            "ApIsolate": "0",
            "ChipIndex": "1",
            "AccessPointIndex": "0",
        },
    )
    _require(status == 500, "owner write failure must return HTTP 500")
    failed = _json_body(payload)
    _require("result" not in failed, "owner write failure must not return result field")
    _require(
        failed.get("error") == "热点配置重载未确认",
        "owner write failure error text was not preserved",
    )
    checks.append("error-semantics")

    _set_scenario(
        _scenario(
            snapshot=snapshot,
            responses={
                "POST /settings/hotspot": [{
                    "status": 503,
                    "ok": False,
                    "error": "rejected " + NEW_PASSWORD,
                }],
            },
            trace_path=trace_path,
        )
    )
    _clear_trace(trace_path)
    status, payload = _post_action(
        port,
        {
            "action": "setAccessPointInfo",
            "SSID": SSID,
            "AuthMode": "WPA2PSK",
            "EncrypType": "CCMP",
            "Password": B64_NEW_PASSWORD,
            "ApMaxStationNumber": "8",
            "ApBroadcastDisabled": "0",
            "ApIsolate": "0",
            "ChipIndex": "1",
            "AccessPointIndex": "0",
        },
    )
    _require(status == 500, "redacted owner failure must return HTTP 500")
    _require(
        NEW_PASSWORD.encode("utf-8") not in payload
        and B64_NEW_PASSWORD.encode("ascii") not in payload,
        "owner error leaked the password",
    )
    _require("result" not in _json_body(payload), "redacted failure returned a success shape")
    checks.append("password-redaction")

    # Read-only UFI Panel device routes. They reuse the staged ufi-device
    # aggregator through the offline device harness and keep the existing auth
    # checker in front of every request.
    _set_device_scenario(_device_scenario(device_root, "ncm"))
    for path in (
        "/api/baseDeviceInfo",
        "/api/usb_status",
        "/api/getOnlyRndisSwitch",
    ):
        status, payload, _headers = _http(port, "GET", path)
        _require(
            status == 401 and payload == b"",
            "unauthenticated device route must return HTTP 401: " + path,
        )
    status, payload, _headers = _http(
        port,
        "GET",
        "/api/baseDeviceInfo",
        headers=_signed_headers(
            "GET",
            "/api/baseDeviceInfo",
            token=hashlib.sha256(b"wrong-device-fixture").hexdigest(),
        ),
    )
    _require(
        status == 401 and payload == b"",
        "wrong token on device route must return HTTP 401",
    )
    status, _payload, _headers = _http(port, "GET", "/api/SELinux")
    _require(status == 200, "public /api/SELinux must stay readable without auth headers")
    checks.append("device-auth-boundary")

    status, payload, _headers = _http(
        port,
        "GET",
        "/api/baseDeviceInfo",
        headers=_signed_headers("GET", "/api/baseDeviceInfo"),
    )
    _require(status == 200, "signed /api/baseDeviceInfo must return HTTP 200")
    base_info = _json_body(payload)
    _require(base_info.get("model") == "NX302J", "baseDeviceInfo model mismatch")
    _require(base_info.get("battery") == "93", "baseDeviceInfo battery mismatch")
    _require(base_info.get("cpu_temp") == 42500, "baseDeviceInfo cpu_temp mismatch")
    _require(base_info.get("current_now") == 123456, "baseDeviceInfo current mismatch")
    _require(base_info.get("voltage_now") == 4300000, "baseDeviceInfo voltage mismatch")
    _require(base_info.get("uptime") == 12345, "baseDeviceInfo uptime mismatch")
    _require(
        base_info.get("battery_charging") in ("0", "1"),
        "baseDeviceInfo battery_charging missing",
    )
    _require(
        isinstance(base_info.get("daily_data"), str)
        and isinstance(base_info.get("monthly_data"), str),
        "baseDeviceInfo traffic fields missing",
    )
    _require(
        "network_provider" in base_info and "network_type" in base_info,
        "baseDeviceInfo network fields missing",
    )
    _require(
        "sim_slot" in base_info and "msisdn" in base_info
        and "boot_time" in base_info,
        "baseDeviceInfo modem fields missing",
    )
    _require(
        base_info.get("internal_available_storage") == 536870912,
        "baseDeviceInfo storage mismatch",
    )
    checks.append("device-base-info")

    status, payload, _headers = _http(
        port,
        "GET",
        "/api/usb_status",
        headers=_signed_headers("GET", "/api/usb_status"),
    )
    _require(status == 200, "signed /api/usb_status must return HTTP 200")
    usb_status = _json_body(payload)
    _require(usb_status.get("maxSpeed") == 480, "usb_status maxSpeed mismatch")
    details = usb_status.get("details")
    _require(isinstance(details, dict), "usb_status details must be an object")
    _require(details.get("typec_mode") == "gadget", "usb_status typec_mode mismatch")
    _require(
        details.get("gadget_speed") == "USB 2.0 (480Mbps)",
        "usb_status gadget_speed mismatch",
    )
    _require(
        details.get("devices") == [
            {"path": "1-1", "product": "USB NCM Ethernet", "speed": 480}
        ],
        "usb_status devices mismatch",
    )
    checks.append("device-usb-status")

    status, payload, _headers = _http(port, "GET", "/api/SELinux")
    _require(status == 200, "public /api/SELinux must return HTTP 200")
    _require(
        _json_body(payload) == {"selinux": "Enforcing"},
        "SELinux projection mismatch",
    )
    checks.append("device-selinux")

    status, payload, _headers = _http(
        port,
        "GET",
        "/api/getOnlyRndisSwitch",
        headers=_signed_headers("GET", "/api/getOnlyRndisSwitch"),
    )
    _require(status == 200, "signed /api/getOnlyRndisSwitch must return HTTP 200")
    _require(
        _json_body(payload) == {"enabled": "0"},
        "non-RNDIS network mode must project enabled=0",
    )
    _set_device_scenario(_device_scenario(device_root, "rndis"))
    status, payload, _headers = _http(
        port,
        "GET",
        "/api/getOnlyRndisSwitch",
        headers=_signed_headers("GET", "/api/getOnlyRndisSwitch"),
    )
    _require(status == 200, "RNDIS switch read must return HTTP 200")
    _require(
        _json_body(payload) == {"enabled": "1"},
        "RNDIS network mode must project enabled=1",
    )
    _set_device_scenario(_device_scenario(device_root, "ncm"))
    checks.append("device-rndis-switch")

    os.environ["UFI_DEVICE_HARNESS_SCENARIO"] = "not-json"
    status, payload, _headers = _http(
        port,
        "GET",
        "/api/baseDeviceInfo",
        headers=_signed_headers("GET", "/api/baseDeviceInfo"),
    )
    _require(status == 500, "aggregator failure must return HTTP 500")
    failure = _json_body(payload)
    _require(
        failure == {"error": "NX302J 设备状态读取失败"},
        "aggregator failure leaked internal details",
    )
    _set_device_scenario(_device_scenario(device_root, "ncm"))
    checks.append("device-error-semantics")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="override the staged config port (default: use staged 2333)",
    )
    args = parser.parse_args(argv)
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        report = run_protocol_smoke(port=args.port)
    except (OSError, ValueError, ProtocolFailure) as exc:
        print("nx302j-ufi-protocol-test: " + str(exc), file=sys.stderr)
        return 2
    print(
        "NX302J UFI protocol smoke passed: port=%s checks=%s hardware_verified=false"
        % (report["port"], len(report["checks"]))
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
