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
import threading
import time
from typing import Any, Dict, Iterable, List, Optional


MARKER = "NX302J_UFI_COMPAT_V1"
UCODE_PATH = "/usr/bin/ucode"
BRIDGE_PATH = "/usr/libexec/nx302j/ufi-hotspot.uc"
DEVICE_USB_PATH = "/usr/libexec/unisoc-modem/device-usb"
TIMEOUT_SECONDS = 75.0
USB_TIMEOUT_SECONDS = 12.0
MAX_REQUEST_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 128 * 1024
STATUS_TIMEOUT_SECONDS = 6.0
STATUS_MAX_BYTES = 512 * 1024
STATUS_CACHE_TTL = 0.75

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
KANO_CONFIG_FIELDS = frozenset((
    "ssid", "security", "passphrase", "hidden", "max_clients",
    "band", "channel", "max_bandwidth", "country", "restart",
))
_STATUS_LOCK = threading.Lock()
_STATUS_LAST: Optional[tuple[float, int, int]] = None
_STATUS_CACHE: Dict[str, Any] = {
    "at": 0.0,
    "data": None,
    "rx": 0,
    "tx": 0,
    "fields": {},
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
    for name in ("passphrase", "key"):
        value = form.get(name)
        if isinstance(value, str) and value and value not in values:
            values.append(value)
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


def _status_value(mapping: Any, key: str, default: Any = "") -> Any:
    if not isinstance(mapping, dict):
        return default
    value = mapping.get(key)
    return default if value is None else value


def _status_text(value: Any) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value)


def _performance_mode() -> bool:
    """Mirror upstream UiFields performance_mode: first policy governor == performance."""
    try:
        from pathlib import Path
        base = Path("/sys/devices/system/cpu/cpufreq")
        policies = sorted(p for p in base.iterdir() if p.name.startswith("policy"))
        if not policies:
            return False
        value = (policies[0] / "scaling_governor").read_text().strip()
        return value == "performance"
    except OSError:
        return False


def _build_web_fields(data: Dict[str, Any], rx_rate: int, tx_rate: int) -> Dict[str, str]:
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    cell = data.get("cell") if isinstance(data.get("cell"), dict) else {}
    power = info.get("power") if isinstance(info.get("power"), dict) else {}
    wan = info.get("wan") if isinstance(info.get("wan"), dict) else {}
    lan = info.get("lan") if isinstance(info.get("lan"), dict) else {}
    wifi = info.get("wifi") if isinstance(info.get("wifi"), dict) else {}
    traffic = info.get("traffic") if isinstance(info.get("traffic"), dict) else {}
    modem = info.get("modem") if isinstance(info.get("modem"), dict) else {}
    operator = cell.get("operator") if isinstance(cell.get("operator"), dict) else {}
    reg = cell.get("reg") if isinstance(cell.get("reg"), dict) else {}
    reg5g = cell.get("reg5g") if isinstance(cell.get("reg5g"), dict) else {}
    sig = cell.get("sig") if isinstance(cell.get("sig"), dict) else {}
    nr = cell.get("nr") if isinstance(cell.get("nr"), dict) else {}
    lte = cell.get("lte") if isinstance(cell.get("lte"), dict) else {}
    month = traffic.get("month") if isinstance(traffic.get("month"), dict) else {}
    act = reg5g.get("act")
    if act is None:
        act = reg.get("act")
    try:
        act = int(act)
    except (TypeError, ValueError):
        act = None
    network_type = {
        0: "2G", 1: "2G", 2: "3G", 3: "3G", 4: "3G", 5: "3G",
        6: "3G", 7: "4G", 8: "4G", 9: "4G", 10: "5G", 11: "5G",
        13: "4G",
    }.get(act, "")
    rsrp = nr.get("rsrp") if "rsrp" in nr else sig.get("rsrp")
    try:
        rsrp_number = float(rsrp)
    except (TypeError, ValueError):
        rsrp_number = None
    if rsrp_number is None:
        signalbar = ""
    elif rsrp_number >= -85:
        signalbar = "5"
    elif rsrp_number >= -95:
        signalbar = "4"
    elif rsrp_number >= -105:
        signalbar = "3"
    elif rsrp_number >= -115:
        signalbar = "2"
    else:
        signalbar = "1"
    capacity = _status_text(_status_value(power, "capacity"))
    status = _status_text(_status_value(power, "status"))
    uptime = _status_text(_status_value(info, "uptime", "0"))
    imeis = modem.get("imeis") if isinstance(modem.get("imeis"), list) else []
    imei = ""
    for item in imeis:
        if item not in (None, ""):
            imei = str(item)
            break
    fields = {
        "loginfo": "ok",
        "Language": "zh",
        "cr_version": _status_text(_status_value(info, "fw")) or _status_text(_status_value(info, "model")),
        "battery": capacity,
        "battery_value": capacity,
        "battery_vol_percent": capacity,
        "battery_charging": "1" if status.lower() in ("charging", "full") else "0",
        "battery_status": status,
        "imei": imei,
        "sim_slot": "0",
        "dual_sim_support": "0",
        "network_provider": _status_text(_status_value(operator, "name")),
        "network_type": network_type,
        "network_information": _status_text(_status_value(operator, "name")) or "E5-LINUX",
        "network_signalbar": signalbar,
        "network_rssi": _status_text(rsrp),
        "rssi": _status_text(rsrp),
        "Z5g_rsrp": _status_text(_status_value(nr, "rsrp")),
        "nr_rsrq": _status_text(_status_value(nr, "rsrq")),
        "Nr_snr": _status_text(_status_value(nr, "sinr")),
        "Nr_bands": _status_text(_status_value(nr, "band")),
        "Nr_fcn": _status_text(_status_value(nr, "arfcn")),
        "Nr_pci": _status_text(_status_value(nr, "pci")),
        "Nr_cell_id": _status_text(_status_value(nr, "cid")),
        "Nr_bands_widths": _status_text(_status_value(nr, "bw_mhz")),
        "lte_rsrp": _status_text(_status_value(lte, "rsrp")),
        "lte_rsrq": _status_text(_status_value(lte, "rsrq")),
        "Lte_snr": _status_text(_status_value(lte, "sinr")),
        "Lte_bands": _status_text(_status_value(lte, "band")),
        "Lte_fcn": _status_text(_status_value(lte, "arfcn")),
        "Lte_pci": _status_text(_status_value(lte, "pci")),
        "Lte_cell_id": _status_text(_status_value(lte, "cid")),
        "Lte_bands_widths": _status_text(_status_value(lte, "bw_mhz")),
        "Lte_ca_status": "",
        "ppp_status": "ppp_connected" if _status_value(wan, "up", 0) in (1, True, "1") else "ppp_disconnected",
        "ipv4_wan_ipaddr": _status_text(_status_value(wan, "ip4")),
        "ipv6_wan_ipaddr": _status_text(_status_value(wan, "ip6")),
        "lan_ipaddr": _status_text(_status_value(lan, "ip")),
        "lan_netmask": "255.255.255.0",
        "dhcpEnabled": "1",
        "realtime_rx_thrpt": str(rx_rate),
        "realtime_tx_thrpt": str(tx_rate),
        "realtime_time": uptime,
        "monthly_rx_bytes": _status_text(_status_value(month, "rx", "0")),
        "monthly_tx_bytes": _status_text(_status_value(month, "tx", "0")),
        "monthly_bytes": _status_text(_status_value(traffic, "month_used", "0")),
        "daily_bytes": _status_text(_status_value(traffic, "today_used", "0")),
        "monthly_time": uptime,
        "wifi_access_sta_num": _status_text(_status_value(wifi, "clients_n", "0")),
        # Upstream UiFields reports the hotspot owner as "1"/"0"; the NX302J
        # snapshot exposes the same state as info.wifi.up (hostapd up).
        "WiFiModuleSwitch": "1" if _status_value(wifi, "up", 0) in (1, True, "1") else "0",
        "usb_port_switch": "1" if _status_value(power, "usb", 0) in (1, True, "1") else "0",
        # Upstream control.performance_status() reads the first cpufreq policy's
        # scaling_governor; mirror that without spawning another helper.
        "performance_mode": "1" if _performance_mode() else "0",
        "net_select": "5G/4G/3G",
        "is_support_nfc_functions": "0",
        "web_wifi_nfc_switch": "0",
        "sms_received_flag": "0",
        "sms_unread_num": "0",
        "sms_sim_unread_num": "0",
        "samba_switch": "0",
        "indicator_light_switch": "1",
    }
    return {key: _status_text(value) for key, value in fields.items()}


def _status_snapshot() -> Optional[Dict[str, Any]]:
    global _STATUS_LAST
    now = time.monotonic()
    with _STATUS_LOCK:
        if (isinstance(_STATUS_CACHE.get("data"), dict)
                and now - float(_STATUS_CACHE.get("at", 0.0)) < STATUS_CACHE_TTL):
            return _STATUS_CACHE
        stale = (
            _STATUS_CACHE
            if isinstance(_STATUS_CACHE.get("data"), dict)
            and isinstance(_STATUS_CACHE.get("fields"), dict)
            and _STATUS_CACHE.get("fields")
            else None
        )
        try:
            result = subprocess.run(
                ["/bin/ubus", "-t", "5", "call", "mu300dash", "status"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=STATUS_TIMEOUT_SECONDS,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            return stale
        if result.returncode != 0 or len(result.stdout) > STATUS_MAX_BYTES:
            return stale
        try:
            data = json.loads(bytes(result.stdout).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return stale
        if not isinstance(data, dict):
            return stale
        info = data.get("info") if isinstance(data.get("info"), dict) else {}
        net = info.get("net") if isinstance(info.get("net"), dict) else {}
        wan = info.get("wan") if isinstance(info.get("wan"), dict) else {}
        device = wan.get("device")
        counters = net.get(device) if isinstance(device, str) else None
        if not isinstance(counters, dict):
            counters = net.get("sipa_eth0") if isinstance(net.get("sipa_eth0"), dict) else None
        rx = tx = 0
        if isinstance(counters, dict):
            try:
                rx = int(counters.get("rx") or 0)
                tx = int(counters.get("tx") or 0)
            except (TypeError, ValueError):
                rx = tx = 0
        rate_rx = rate_tx = 0
        if _STATUS_LAST is not None and rx >= _STATUS_LAST[1] and tx >= _STATUS_LAST[2]:
            elapsed = now - _STATUS_LAST[0]
            if 0.05 <= elapsed <= 10.0:
                rate_rx = int((rx - _STATUS_LAST[1]) / elapsed)
                rate_tx = int((tx - _STATUS_LAST[2]) / elapsed)
        _STATUS_LAST = (now, rx, tx)
        _STATUS_CACHE.update({
            "at": now,
            "data": data,
            "rx": rate_rx,
            "tx": rate_tx,
            "fields": _build_web_fields(data, rate_rx, rate_tx),
        })
        return _STATUS_CACHE


def web_fields(names: Iterable[str]) -> Dict[str, Any]:
    """Return read-only UFI Web fields from the upstream mu300dash status."""
    requested = []
    for name in names:
        if isinstance(name, str) and name and name not in requested:
            requested.append(name)
    if not requested:
        return {}
    def result_value(name: str, value: Any) -> Any:
        if name in ("realtime_rx_thrpt", "realtime_tx_thrpt"):
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                return 0
        return _status_text(value)

    snapshot = _status_snapshot()
    if snapshot is None:
        return {name: result_value(name, "") for name in requested}
    fields = snapshot.get("fields")
    if not isinstance(fields, dict):
        return {name: result_value(name, "") for name in requested}
    return {
        name: result_value(name, fields.get(name))
        for name in requested
    }


def kano_status() -> Dict[str, Any]:
    """Return the hotspot status contract used by UFI Panel 1.9.3."""
    data = _invoke({"op": "kano_status"}, "NX302J 热点状态读取失败")
    status = data.get("status")
    capabilities = data.get("capabilities")
    if not isinstance(status, dict) or not isinstance(capabilities, dict):
        raise NxUfiError("NX302J 热点状态格式无效")
    text_fields = (
        "state", "ssid", "passphrase", "security", "max_bandwidth",
        "runtime_channel", "runtime_bandwidth", "mac_randomization",
        "bssid", "country",
    )
    for name in text_fields:
        if not isinstance(status.get(name), str):
            raise NxUfiError("NX302J 热点状态格式无效")
    if status["state"] not in ("enabled", "disabled"):
        raise NxUfiError("NX302J 热点状态格式无效")
    for name in ("enabled", "hidden", "auto_shutdown", "wifi6", "wifi7"):
        if type(status.get(name)) is not bool:
            raise NxUfiError("NX302J 热点状态格式无效")
    if (not isinstance(status.get("bands"), list)
            or not status["bands"]
            or not isinstance(status.get("channels"), list)
            or not status["channels"]
            or type(status.get("max_clients")) is not int
            or not 1 <= status["max_clients"] <= 128):
        raise NxUfiError("NX302J 热点状态格式无效")
    if (not isinstance(capabilities.get("band_2g"), bool)
            or not isinstance(capabilities.get("band_5g"), bool)
            or not isinstance(capabilities.get("band_6g"), bool)
            or not isinstance(capabilities.get("band_60g"), bool)):
        raise NxUfiError("NX302J 热点能力格式无效")
    return data


def kano_set(enabled: bool) -> Dict[str, Any]:
    """Enable or disable the standard UCI hotspot with asynchronous reload."""
    if type(enabled) is not bool:
        raise NxUfiError("热点开关参数无效")
    data = _invoke(
        {"op": "kano_set", "enabled": enabled},
        "NX302J 热点操作失败",
    )
    if (data.get("result") != "success"
            or data.get("enabled") is not enabled):
        raise NxUfiError("NX302J 热点操作响应格式无效")
    return {
        "result": "success",
        "status": {
            "state": "enabled" if enabled else "disabled",
            "enabled": enabled,
        },
    }


def kano_configure(form: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the UFI Panel /api/hotspot/config vocabulary to NX302J UCI."""
    if not isinstance(form, dict):
        raise NxUfiError("热点配置参数无效")
    unknown = [name for name in form if name not in KANO_CONFIG_FIELDS]
    if unknown:
        raise NxUfiError("包含不支持的热点字段")
    if not form:
        raise NxUfiError("至少提供一项配置")
    # Reject malformed values early; the ucode owner repeats the checks before
    # any UCI mutation and owns the rollback boundary.
    if "ssid" in form and not isinstance(form["ssid"], str):
        raise NxUfiError("热点名称无效")
    if "security" in form and not isinstance(form["security"], str):
        raise NxUfiError("不支持的 security 模式")
    if "passphrase" in form and not isinstance(form["passphrase"], str):
        raise NxUfiError("Wi-Fi 密码格式无效")
    if "hidden" in form and type(form["hidden"]) is not bool:
        raise NxUfiError("hidden 参数无效")
    if "restart" in form and type(form["restart"]) is not bool:
        raise NxUfiError("restart 参数无效")
    if "max_clients" in form:
        value = form["max_clients"]
        if type(value) is bool or not isinstance(value, (int, str)):
            raise NxUfiError("max_clients 范围 1~128")
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise NxUfiError("max_clients 范围 1~128") from None
        if not 1 <= number <= 128:
            raise NxUfiError("max_clients 范围 1~128")
    data = _invoke(
        {"op": "kano_configure", "changes": form},
        "NX302J 热点操作失败",
        _secrets(form),
    )
    if data.get("result") != "success":
        raise NxUfiError("NX302J 热点操作响应格式无效")
    restart = data.get("restart")
    country = data.get("country")
    if type(restart) is not bool or not isinstance(country, str):
        raise NxUfiError("NX302J 热点操作响应格式无效")
    return {
        "result": "success",
        "data": {
            "output": "ok",
            "restart": restart,
            "country": country,
        },
    }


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


def _set_usb_mode(mode: str) -> Dict[str, Any]:
    current = _usb_state()
    supported = current.get("net_supported")
    if not isinstance(supported, list) or mode not in supported:
        raise NxUfiError("当前内核不支持所选 USB 网络协议")
    old_mode = current.get("net_mode")
    old_scope = current.get("net_scope")
    old_auto = "1" if current.get("net_auto") == 1 else "0"
    if not isinstance(old_mode, str) or not isinstance(old_scope, str):
        raise NxUfiError("NX302J USB 状态读取失败")
    if old_mode == mode and old_scope == "permanent" and old_auto == "1":
        return {"result": "success"}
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
    return _set_usb_mode(mode)


def usb_only_rndis_action(form: Dict[str, Any]) -> Dict[str, Any]:
    """Map UFI Panel's /api/setOnlyRndisSwitch onto the NX USB owner."""
    if not isinstance(form, dict):
        raise NxUfiError("NX302J USB 网络模式参数无效")
    raw = form.get("enabled")
    if type(raw) is bool:
        enabled = raw
    elif type(raw) is int and raw in (0, 1):
        enabled = raw == 1
    elif isinstance(raw, str) and raw.strip().lower() in ("0", "1", "false", "true"):
        enabled = raw.strip().lower() in ("1", "true")
    else:
        raise NxUfiError("NX302J USB 网络模式参数无效")
    return _set_usb_mode("rndis" if enabled else "ncm")
