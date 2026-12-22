"""NX302J read-only UFI device-management snapshot adapter.

The canonical aggregation logic lives in ``ufi-device.uc``. This module is the
Python-facing bridge used by an offline UFI-TOOLS integration. It invokes only
that fixed ucode candidate, bounds runtime and output size, validates the
aggregate contract, and never exposes raw subprocess diagnostics.
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Any, Dict


MARKER = "NX302J_UFI_DEVICE_V1"
SCHEMA = "nx302j-ufi-device-v1"
UCODE_PATH = "/usr/bin/ucode"
AGGREGATOR_PATH = "/usr/libexec/nx302j/ufi-device.uc"
TIMEOUT_SECONDS = 20.0
MAX_RESPONSE_BYTES = 512 * 1024

_ROLES = frozenset(("auto", "device", "host"))
_CURRENT_ROLES = frozenset(("auto", "device", "host", "none"))
_CHARGE_SOURCES = frozenset(("e5-charge", "unavailable"))
_SELINUX = frozenset(("Enforcing", "Permissive", "Disabled"))
_BOOT_TARGETS = frozenset(("openwrt", "android", "unknown"))
_BOOT_INTENTS = frozenset(("linux", "android", ""))
_HOTSPOT_SECRET_KEYS = frozenset(("key", "password", "psk", "passphrase"))
_HOTSPOT_OWNER_RE = re.compile(r"^hostapd\.[A-Za-z0-9_.:-]+$")


class NxUfiDeviceError(Exception):
    """A safe UFI-facing device aggregation error."""


def _fail_read() -> NxUfiDeviceError:
    return NxUfiDeviceError("NX302J 设备状态读取失败")


def _fail_format() -> NxUfiDeviceError:
    return NxUfiDeviceError("NX302J 设备状态格式无效")


def _is_bool(value: Any) -> bool:
    return type(value) is bool


def _is_int(value: Any) -> bool:
    return type(value) is int


def _require_dict(value: Any, label: str = "") -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail_format()
    if label and not label:
        raise _fail_format()
    return value


def _require_bool(mapping: Dict[str, Any], key: str) -> bool:
    value = mapping.get(key)
    if not _is_bool(value):
        raise _fail_format()
    return value


def _validate_limit(charge: Dict[str, Any]) -> None:
    limit = _require_dict(charge.get("limit"))
    for key in ("enabled", "stopped", "paused", "full_once", "active",
                "policy_permits_charge"):
        _require_bool(limit, key)
    if not isinstance(limit.get("reason"), str):
        raise _fail_format()
    if (limit["enabled"] != charge["enabled"]
            or limit["stopped"] != charge["stopped"]
            or limit["paused"] != charge["paused"]
            or limit["full_once"] != charge["full_once"]
            or limit["reason"] != charge["reason"]
            or limit.get("start") != charge.get("start")
            or limit.get("stop") != charge.get("stop")):
        raise _fail_format()
    expected_active = charge["available"] and (
        charge["stopped"] or charge["paused"]
    )
    expected_permits = charge["available"] and (
        charge["enabled"] or charge["full_once"]
    ) and not charge["stopped"] and not charge["paused"]
    if (limit["active"] is not expected_active
            or limit["policy_permits_charge"] is not expected_permits):
        raise _fail_format()


def _validate_charge(charge: Dict[str, Any]) -> None:
    for key in ("ok", "source_ok", "source_conflict", "supported", "available",
                "online", "enabled", "power_on", "full_once", "paused",
                "stopped", "pending", "nx_gate"):
        _require_bool(charge, key)
    if charge.get("source") not in _CHARGE_SOURCES:
        raise _fail_format()
    if not isinstance(charge.get("status"), str):
        raise _fail_format()
    for key in ("reason", "charge_type", "error", "detail"):
        if not isinstance(charge.get(key), str):
            raise _fail_format()
    if charge["source_ok"] is False and charge["source"] != "unavailable":
        raise _fail_format()
    capacity = charge.get("capacity")
    if capacity is not None and (not _is_int(capacity) or not 0 <= capacity <= 100):
        raise _fail_format()
    current = charge.get("current_ma")
    if current is not None and (type(current) not in (int, float) or _is_bool(current)):
        raise _fail_format()
    for key in ("start", "stop"):
        value = charge.get(key)
        if value is not None and (
            not _is_int(value) or not 0 <= value <= 100
        ):
            raise _fail_format()
    if charge["source_ok"] and (charge.get("start") is None
                                or charge.get("stop") is None):
        raise _fail_format()
    _validate_limit(charge)


def _validate_usb(usb: Dict[str, Any]) -> None:
    for key in ("ok", "source_ok", "role_auto", "host_supported",
                "force_role_supported", "role_pending", "role_error",
                "net_auto", "net_available", "net_policy_error", "lan_auto",
                "pending"):
        _require_bool(usb, key)
    if usb.get("role") not in _CURRENT_ROLES:
        raise _fail_format()
    if usb.get("force_role_supported") is not False or usb.get("role_override") != "":
        raise _fail_format()
    roles = usb.get("role_supported")
    if (not isinstance(roles, list)
            or any(not isinstance(role, str) or role not in _ROLES for role in roles)
            or len(roles) != len(set(roles))):
        raise _fail_format()
    if usb["host_supported"] and "host" not in roles:
        raise _fail_format()
    link = _require_dict(usb.get("usb_link"))
    if link.get("state") not in ("connected", "disconnected", "unavailable"):
        raise _fail_format()
    if not isinstance(link.get("links"), list):
        raise _fail_format()
    contract = _require_dict(usb.get("role_contract"))
    if contract.get("supported") != roles:
        raise _fail_format()
    roles_map = _require_dict(contract.get("roles"))
    for key in ("auto", "device", "host"):
        enabled = _require_bool(roles_map, key)
        if enabled is not (key in roles):
            raise _fail_format()
    for key in ("boot_auto", "ncm_priority", "readback", "rollback"):
        _require_bool(contract, key)
    if contract["boot_auto"] is not False:
        raise _fail_format()
    if usb["source_ok"] is False:
        if (usb["ok"] is not False or usb["role"] != "none"
                or usb["host_supported"] is not False or roles):
            raise _fail_format()
    if not isinstance(usb.get("net_supported"), list):
        raise _fail_format()
    net_boot = _require_dict(usb.get("net_boot"))
    if not isinstance(net_boot.get("mode"), str) or not isinstance(net_boot.get("error"), str):
        raise _fail_format()


def _validate_boot(boot: Dict[str, Any]) -> None:
    for key in ("ok", "source_ok", "linux_successful", "android_b_preserved",
                "bounded_trial_required", "pending_android_once",
                "automatic_return", "reboot_required", "reboot_scheduled"):
        _require_bool(boot, key)
    if boot["linux_successful"] is not False:
        raise _fail_format()
    if boot["automatic_return"] is not False or boot["reboot_scheduled"] is not False:
        raise _fail_format()
    if boot["bounded_trial_required"] is not True:
        raise _fail_format()
    if boot.get("linux_slot") != "a" or boot.get("android_slot") != "b":
        raise _fail_format()
    if boot.get("default") not in _BOOT_TARGETS or boot.get("next_boot") not in _BOOT_TARGETS:
        raise _fail_format()
    if boot.get("default_intent") not in _BOOT_INTENTS:
        raise _fail_format()
    caps = _require_dict(boot.get("capabilities"))
    for key in ("default_openwrt", "android_switch", "android_once_handoff",
                "android_once_automatic_return", "rearm", "auto_default",
                "reboot_scheduling", "linux_success_marking"):
        _require_bool(caps, key)
    if (caps["android_once_automatic_return"] is not False
            or caps["reboot_scheduling"] is not False
            or caps["linux_success_marking"] is not False):
        raise _fail_format()
    if boot["source_ok"]:
        if boot["ok"] is not True or boot["android_b_preserved"] is not True:
            raise _fail_format()
        if (boot.get("helper_schema") != "nx302j-boot-helper-v1"
                or boot.get("profile") != "nx302j"):
            raise _fail_format()
        if boot["default"] == "unknown" or boot["next_boot"] == "unknown":
            raise _fail_format()
    else:
        if boot["ok"] is not False or boot["android_b_preserved"] is not False:
            raise _fail_format()


def _validate_hotspot(hotspot: Dict[str, Any]) -> None:
    for key in ("ok", "source_ok", "available", "configured", "enabled", "up",
                "secured", "hidden", "clients_known"):
        _require_bool(hotspot, key)
    for key in ("source", "iface", "radio", "owner", "manager", "ssid",
                "encryption", "auth_mode", "band", "error", "detail"):
        if not isinstance(hotspot.get(key), str):
            raise _fail_format()
    if any(str(key).lower() in _HOTSPOT_SECRET_KEYS for key in hotspot):
        raise _fail_format()
    if (hotspot["source"] != "hotspot.uc"
            or hotspot["iface"] != "default_radio0"
            or hotspot["radio"] != "radio0"
            or not _HOTSPOT_OWNER_RE.fullmatch(hotspot["owner"])
            or hotspot["manager"] != "netifd"):
        raise _fail_format()
    channel = hotspot.get("channel")
    if channel is not None and (
        not isinstance(channel, str) or not channel
        or any(char not in "0123456789" for char in channel)
        or not 1 <= int(channel) <= 999
    ):
        raise _fail_format()
    frequency = hotspot.get("freq")
    if frequency is not None and (
        type(frequency) not in (int, float) or isinstance(frequency, bool)
        or not 0 < frequency <= 100000
    ):
        raise _fail_format()
    revision = hotspot.get("qr_revision")
    if revision is not None and (not isinstance(revision, str)
                                 or not 1 <= len(revision) <= 128
                                 or any(ord(char) < 32 or ord(char) == 127
                                        for char in revision)):
        raise _fail_format()
    count = hotspot.get("client_count")
    if count is not None and (not _is_int(count) or count < 0):
        raise _fail_format()
    if hotspot["band"] not in ("", "2G", "5G"):
        raise _fail_format()
    if hotspot["clients_known"] != (count is not None):
        raise _fail_format()
    if hotspot["source_ok"] is False:
        if hotspot["ok"] is not False or hotspot["available"] is not False:
            raise _fail_format()
        if hotspot["configured"] is not False or hotspot["enabled"] is not False:
            raise _fail_format()
        if hotspot["up"] is not False or hotspot["ssid"] != "":
            raise _fail_format()
        if (hotspot["secured"] is not False or hotspot["hidden"] is not False
                or hotspot["encryption"] != "" or hotspot["auth_mode"] != ""):
            raise _fail_format()
        if channel is not None or frequency is not None or revision is not None:
            raise _fail_format()
        if hotspot["band"] != "" or count is not None:
            raise _fail_format()
        return
    if hotspot["ok"] is not True or hotspot["available"] is not True:
        raise _fail_format()
    if hotspot["configured"] is not True:
        raise _fail_format()
    if hotspot["enabled"] is not hotspot["up"]:
        raise _fail_format()
    if not 1 <= len(hotspot["ssid"].encode("utf-8")) <= 32:
        raise _fail_format()
    if any(ord(char) < 32 or ord(char) == 127 for char in hotspot["ssid"]):
        raise _fail_format()
    if hotspot["secured"]:
        if hotspot["encryption"] != "psk2" or hotspot["auth_mode"] != "WPA2PSK":
            raise _fail_format()
    elif hotspot["encryption"] != "none" or hotspot["auth_mode"] != "OPEN":
        raise _fail_format()


def _validate_snapshot(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise _fail_format()
    if data.get("schema") != SCHEMA or data.get("contract_version") != 1:
        raise _fail_format()
    if data.get("read_only") is not True:
        raise _fail_format()
    if not _is_bool(data.get("ok")) or not _is_bool(data.get("partial")):
        raise _fail_format()

    device = _require_dict(data.get("device"))
    if not isinstance(device.get("model"), str):
        raise _fail_format()
    battery = _require_dict(device.get("battery"))
    for key in ("capacity", "current_ma", "current_uA", "voltage_uV"):
        value = battery.get(key)
        if value is not None and (type(value) not in (int, float) or _is_bool(value)):
            raise _fail_format()
    for key in ("charging", "online"):
        _require_bool(battery, key)
    if not isinstance(battery.get("status"), str) or not isinstance(battery.get("source"), str):
        raise _fail_format()
    thermal = _require_dict(device.get("thermal"))
    if not _is_int(thermal.get("max_c")) or not isinstance(thermal.get("zones"), list):
        raise _fail_format()
    cpu = _require_dict(device.get("cpu"))
    usage = cpu.get("usage_percent")
    if usage is not None and (type(usage) not in (int, float) or _is_bool(usage)):
        raise _fail_format()
    if not isinstance(cpu.get("usage_info"), dict) or not isinstance(cpu.get("freq"), dict):
        raise _fail_format()
    memory = _require_dict(device.get("memory"))
    _require_dict(memory.get("info"))
    memory_usage = memory.get("usage_percent")
    if type(memory_usage) not in (int, float) or _is_bool(memory_usage):
        raise _fail_format()
    storage = _require_dict(device.get("storage"))
    _require_bool(storage, "ok")
    for key in ("available", "used", "total"):
        value = storage.get(key)
        if value is not None and not _is_int(value):
            raise _fail_format()
    if not _is_int(device.get("uptime_seconds")):
        raise _fail_format()

    usb = _require_dict(data.get("usb"))
    _validate_usb(usb)
    charge = _require_dict(data.get("charge"))
    _validate_charge(charge)
    boot = _require_dict(data.get("boot"))
    _validate_boot(boot)
    hotspot = _require_dict(data.get("hotspot"))
    _validate_hotspot(hotspot)

    selinux = _require_dict(data.get("selinux"))
    if selinux.get("status") not in _SELINUX:
        raise _fail_format()
    _require_bool(selinux, "available")
    if not isinstance(selinux.get("state"), str) or not isinstance(selinux.get("source"), str):
        raise _fail_format()

    ufi = _require_dict(data.get("ufi"))
    base = _require_dict(ufi.get("baseDeviceInfo"))
    if not isinstance(base.get("model"), str) or not isinstance(base.get("battery"), str):
        raise _fail_format()
    usb_status = _require_dict(ufi.get("usb_status"))
    details = _require_dict(usb_status.get("details"))
    if (not _is_int(usb_status.get("maxSpeed"))
            or details.get("typec_mode") not in ("gadget", "host", "unknown")
            or not isinstance(details.get("gadget_speed"), str)
            or not isinstance(details.get("devices"), list)):
        raise _fail_format()
    ufi_selinux = _require_dict(ufi.get("selinux"))
    if ufi_selinux.get("selinux") != selinux["status"]:
        raise _fail_format()
    fields = _require_dict(ufi.get("fields"))
    for key in ("battery_charging", "battery_status", "usb_port_switch",
                "usb_network_protocal", "WiFiModuleSwitch"):
        if not isinstance(fields.get(key), str):
            raise _fail_format()
    if fields["WiFiModuleSwitch"] != ("1" if hotspot["up"] else "0"):
        raise _fail_format()
    if any(str(key).lower() in _HOTSPOT_SECRET_KEYS for key in fields):
        raise _fail_format()
    for key in ("battery_value", "battery_vol_percent"):
        if not _is_int(fields.get(key)):
            raise _fail_format()

    sources = _require_dict(data.get("sources"))
    if not isinstance(sources.get("e5-charge"), dict):
        raise _fail_format()
    expected_sources = {
        "e5-charge", "device-usb", "nx-boot", "hotspot-owner",
        "selinux", "storage", "device",
    }
    if set(sources) != expected_sources:
        raise _fail_format()
    for name in sorted(expected_sources):
        source = _require_dict(sources.get(name))
        _require_bool(source, "ok")
        if not isinstance(source.get("state"), str):
            raise _fail_format()
    errors = data.get("errors")
    if not isinstance(errors, list):
        raise _fail_format()
    for entry in errors:
        if not isinstance(entry, dict):
            raise _fail_format()
        for key in ("source", "code", "message"):
            if not isinstance(entry.get(key), str):
                raise _fail_format()
    return data


def snapshot() -> Dict[str, Any]:
    """Return the validated, read-only NX302J UFI device snapshot."""
    try:
        result = subprocess.run(
            [UCODE_PATH, AGGREGATOR_PATH],
            input=b"",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_SECONDS,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise _fail_read() from None

    stdout = result.stdout
    if (result.returncode != 0
            or not isinstance(stdout, (bytes, bytearray))
            or len(stdout) > MAX_RESPONSE_BYTES):
        raise _fail_read()
    try:
        decoded = bytes(stdout).decode("utf-8")
        data = json.loads(decoded)
    except (UnicodeDecodeError, ValueError):
        raise _fail_read() from None
    return _validate_snapshot(data)
