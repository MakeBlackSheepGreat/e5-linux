"""NX302J UFI-TOOLS hotspot adapter.

UFI-TOOLS normally discovers a hotspot through NetworkManager. NX302J uses
OpenWrt standard ``wireless`` UCI with the shared
upstream ``/usr/libexec/unisoc-modem/hotspot.uc`` owner and NX302J board
extensions in ``/usr/libexec/nx302j/hotspot-uci.uc``. This module invokes a
fixed bridge that delegates to the board module and validates the two UFI
fields used by the web panel.
"""
from __future__ import annotations

import base64
import binascii
import json
import subprocess
from typing import Any, Dict, Iterable, List, Optional


MARKER = "NX302J_UFI_COMPAT_V1"
UCODE_PATH = "/usr/bin/ucode"
BRIDGE_PATH = "/usr/libexec/nx302j/ufi-hotspot.uc"
DEVICE_USB_PATH = "/usr/libexec/unisoc-modem/device-usb"
TIMEOUT_SECONDS = 75.0
USB_TIMEOUT_SECONDS = 12.0
MAX_REQUEST_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 128 * 1024

HOTSPOT_QUERIES = frozenset(("queryWiFiModuleSwitch", "queryAccessPointInfo"))
HOTSPOT_ACTIONS = frozenset(("switchWiFiModule", "switchWiFiChip", "setAccessPointInfo"))

_QUERY_FIELDS = (
    ("queryWiFiModuleSwitch", "WiFiModuleSwitch"),
    ("queryAccessPointInfo", "ResponseList"),
)
_AP_TEXT_FIELDS = (
    "AccessPointSwitchStatus",
    "ChipIndex",
    "SSID",
    "Password",
    "AuthMode",
    "ApMaxStationNumber",
    "ApBroadcastDisabled",
    "ApIsolate",
    "QrImageUrl",
)
_AP_FIELDS = frozenset((*_AP_TEXT_FIELDS, "AccessPointIndex"))
_AUTH_MODES = frozenset(("OPEN", "WPA2PSK", "WPA3PSK", "WPA2PSKWPA3PSK"))
_APPLIED_FIELDS = frozenset((
    "ssid", "encryption", "key", "hidden", "maxassoc", "isolate",
))
DEVICE_FIELDS = frozenset((
    "battery_value",
    "battery_vol_percent",
    "battery_charging",
    "battery_status",
    "usb_network_protocal",
    "current_now",
    "voltage_now",
))
USB_NETWORK_MODES = {
    "0": "ncm",
    "1": "rndis",
    "2": "ecm",
    "auto": "ncm",
}


class NxUfiError(Exception):
    """A safe UFI-facing error."""


def _has_control(value: str) -> bool:
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _secrets(form: Dict[str, Any]) -> List[str]:
    values: List[str] = []
    encoded = form.get("Password")
    if isinstance(encoded, str) and encoded:
        values.append(encoded)
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
        except (UnicodeDecodeError, ValueError, binascii.Error):
            decoded = ""
        if decoded and decoded not in values:
            values.append(decoded)
    return values


def _safe_error(value: Any, fallback: str, secrets: Iterable[str] = ()) -> str:
    if not isinstance(value, str):
        return fallback
    text = value.strip()
    if not text or len(text) > 200 or _has_control(text):
        return fallback
    if any(secret and secret in text for secret in secrets):
        return fallback
    return text


def _invoke(payload: Dict[str, Any], fallback: str,
            secrets: Iterable[str] = ()) -> Dict[str, Any]:
    try:
        request = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise NxUfiError("NX302J 热点请求参数无效") from None
    if len(request) > MAX_REQUEST_BYTES:
        raise NxUfiError("NX302J 热点请求参数无效")

    try:
        result = subprocess.run(
            [UCODE_PATH, BRIDGE_PATH],
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_SECONDS,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise NxUfiError(fallback) from None
    stdout = result.stdout
    if (
        result.returncode != 0
        or not isinstance(stdout, (bytes, bytearray))
        or len(stdout) > MAX_RESPONSE_BYTES
    ):
        raise NxUfiError(fallback)
    try:
        reply = json.loads(bytes(stdout).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise NxUfiError(fallback) from None
    if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
        raise NxUfiError(fallback)
    if reply["ok"] is False:
        raise NxUfiError(_safe_error(reply.get("error"), fallback, secrets))
    data = reply.get("data")
    if not isinstance(data, dict):
        raise NxUfiError(fallback)
    return data


def _valid_base64(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if not value:
        return True
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
        return base64.b64encode(raw).decode("ascii") == value
    except (UnicodeEncodeError, ValueError, binascii.Error):
        return False


def _validate_fields(data: Dict[str, Any]) -> None:
    state = data.get("WiFiModuleSwitch")
    points = data.get("ResponseList")
    if state not in ("0", "1") or not isinstance(points, list) or len(points) > 4:
        raise NxUfiError("NX302J 热点状态格式无效")
    seen_indexes = set()
    for point in points:
        if not isinstance(point, dict) or set(point) != _AP_FIELDS:
            raise NxUfiError("NX302J 热点状态格式无效")
        for name in _AP_TEXT_FIELDS:
            value = point.get(name)
            if not isinstance(value, str) or len(value) > 512 or _has_control(value):
                raise NxUfiError("NX302J 热点状态格式无效")
        index = point.get("AccessPointIndex")
        if type(index) is not int or index < 0 or index in seen_indexes:
            raise NxUfiError("NX302J 热点状态格式无效")
        seen_indexes.add(index)
        if (point["AccessPointSwitchStatus"] != state or
                point["ChipIndex"] not in ("0", "1") or
                point["ApBroadcastDisabled"] not in ("0", "1") or
                point["ApIsolate"] not in ("0", "1") or
                not _valid_base64(point["Password"])):
            raise NxUfiError("NX302J 热点状态格式无效")
        if (
            not point["ApMaxStationNumber"].isdigit()
            or not 1 <= int(point["ApMaxStationNumber"]) <= 64
            or point["AuthMode"] not in _AUTH_MODES
        ):
            raise NxUfiError("NX302J 热点状态格式无效")
        ssid = point["SSID"]
        if not 1 <= len(ssid.encode("utf-8")) <= 32:
            raise NxUfiError("NX302J 热点状态格式无效")
        decoded_key = base64.b64decode(point["Password"].encode("ascii"))
        if point["AuthMode"] == "OPEN" and decoded_key:
            raise NxUfiError("NX302J 热点状态格式无效")
        if decoded_key and (
            not 8 <= len(decoded_key) <= 63
            or any(byte < 32 or byte > 126 for byte in decoded_key)
            or decoded_key.strip() != decoded_key
        ):
            raise NxUfiError("NX302J 热点状态格式无效")
        qr_path = point["QrImageUrl"]
        if not qr_path.startswith("/") or qr_path.startswith("//") or "\\" in qr_path:
            raise NxUfiError("NX302J 热点状态格式无效")


def hotspot_fields(names: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Return the top-level fields consumed by UFI-TOOLS' hotspot panel."""
    if names is None:
        requested = [name for name, _ in _QUERY_FIELDS]
    else:
        requested = []
        for name in names:
            if name not in HOTSPOT_QUERIES:
                raise NxUfiError("NX302J 热点查询字段无效")
            if name not in requested:
                requested.append(name)
    if not requested:
        raise NxUfiError("NX302J 热点查询字段无效")

    data = _invoke({"op": "fields"}, "NX302J 热点状态读取失败")
    _validate_fields(data)
    return {
        field: data[field]
        for query, field in _QUERY_FIELDS
        if query in requested
    }


def hotspot_action(form: Dict[str, Any]) -> Dict[str, Any]:
    """Forward a supported UFI hotspot action to the NX302J owner."""
    if not isinstance(form, dict) or form.get("action") not in HOTSPOT_ACTIONS:
        raise NxUfiError("NX302J 不支持的热点操作")
    action = form["action"]
    data = _invoke(
        {"op": "action", "form": form},
        "NX302J 热点操作失败",
        _secrets(form),
    )
    if data.get("result") != "success":
        raise NxUfiError("NX302J 热点操作失败")
    if action == "setAccessPointInfo":
        applied = data.get("applied")
        if not isinstance(applied, list) or any(
            not isinstance(item, str) or item not in _APPLIED_FIELDS for item in applied
        ):
            raise NxUfiError("NX302J 热点操作响应格式无效")
        if len(applied) != len(set(applied)):
            raise NxUfiError("NX302J 热点操作响应格式无效")
        return {"result": "success", "applied": list(applied)}
    if set(data) != {"result"}:
        raise NxUfiError("NX302J 热点操作响应格式无效")
    return {"result": "success"}


def _device_snapshot() -> Dict[str, Any]:
    try:
        try:
            from . import nx_ufi_device as device_adapter
        except ImportError:
            import nx_ufi_device as device_adapter
        return device_adapter.snapshot()
    except Exception:
        raise NxUfiError("NX302J 设备状态读取失败") from None


def device_fields(names: Iterable[str]) -> Dict[str, Any]:
    """Project battery and USB fields from the canonical NX302J snapshot."""
    requested = []
    for name in names:
        if name not in DEVICE_FIELDS:
            continue
        if name not in requested:
            requested.append(name)
    if not requested:
        return {}
    try:
        snapshot = _device_snapshot()
    except NxUfiError:
        raise
    except Exception:
        raise NxUfiError("NX302J 设备状态读取失败") from None
    ufi = snapshot.get("ufi")
    if not isinstance(ufi, dict):
        raise NxUfiError("NX302J 设备状态读取失败")
    fields = ufi.get("fields")
    base = ufi.get("baseDeviceInfo")
    if not isinstance(fields, dict) or not isinstance(base, dict):
        raise NxUfiError("NX302J 设备状态读取失败")
    result: Dict[str, Any] = {}
    for name in requested:
        if name in ("current_now", "voltage_now"):
            value = base.get(name)
            result[name] = value if value is not None else ""
        else:
            value = fields.get(name)
            result[name] = value if value is not None else ""
    return result


def _usb_state() -> Dict[str, Any]:
    try:
        result = subprocess.run(
            [DEVICE_USB_PATH, "get"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=USB_TIMEOUT_SECONDS,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise NxUfiError("NX302J USB 状态读取失败") from None
    if result.returncode != 0 or len(result.stdout) > MAX_RESPONSE_BYTES:
        raise NxUfiError("NX302J USB 状态读取失败")
    try:
        data = json.loads(bytes(result.stdout).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise NxUfiError("NX302J USB 状态读取失败") from None
    if not isinstance(data, dict) or data.get("ok") != 1:
        raise NxUfiError("NX302J USB 状态读取失败")
    return data


def _usb_set_network(mode: str, scope: str, enabled: str) -> None:
    try:
        result = subprocess.run(
            [DEVICE_USB_PATH, "set-net", mode, scope, enabled],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=USB_TIMEOUT_SECONDS,
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise NxUfiError("NX302J USB 网络模式写入失败") from None
    if result.returncode != 0 or len(result.stdout) > MAX_RESPONSE_BYTES:
        raise NxUfiError("NX302J USB 网络模式写入失败")
    try:
        reply = json.loads(bytes(result.stdout).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise NxUfiError("NX302J USB 网络模式写入失败") from None
    if not isinstance(reply, dict) or reply.get("ok") != 1:
        raise NxUfiError("NX302J USB 网络模式写入失败")


def usb_network_action(form: Dict[str, Any]) -> Dict[str, Any]:
    """Map UFI's 0/1/2 USB network selector onto device-usb's persisted policy."""
    if not isinstance(form, dict):
        raise NxUfiError("NX302J USB 网络模式参数无效")
    raw = form.get("usb_network_protocal")
    if type(raw) is int:
        raw = str(raw)
    if not isinstance(raw, str):
        raise NxUfiError("NX302J USB 网络模式参数无效")
    raw = raw.strip().lower()
    mode = USB_NETWORK_MODES.get(raw)
    if mode is None:
        raise NxUfiError("NX302J USB 网络模式参数无效")

    current = _usb_state()
    supported = current.get("net_supported")
    if not isinstance(supported, list) or mode not in supported:
        raise NxUfiError("当前内核不支持所选 USB 网络协议")
    old_mode = current.get("net_mode")
    old_scope = current.get("net_scope")
    old_auto = "1" if current.get("net_auto") == 1 else "0"
    if not isinstance(old_mode, str) or not isinstance(old_scope, str):
        raise NxUfiError("NX302J USB 状态读取失败")
    _usb_set_network(mode, "permanent", "1")
    readback = _usb_state()
    if (
        readback.get("net_mode") != mode
        or readback.get("net_scope") != "permanent"
        or readback.get("net_auto") != 1
    ):
        try:
            _usb_set_network(old_mode, old_scope, old_auto)
        except NxUfiError:
            pass
        raise NxUfiError("NX302J USB 网络模式回读失败")
    return {"result": "success"}
