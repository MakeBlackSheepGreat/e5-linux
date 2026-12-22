"""UFI Panel device routes for NX302J.

All route payloads come from the validated snapshot produced by
``nx_ufi_device.snapshot()``. The only write route maps the UFI Panel
``setOnlyRndisSwitch`` contract onto the existing NX302J USB owner. Shell,
installation, location, hotspot, role switching and boot mutations stay out of
this module.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional


MARKER = "NX302J_UFI_DEVICE_ROUTES_V1"
ERROR_READ = "NX302J 设备状态读取失败"
ERROR_FORMAT = "NX302J 设备状态格式无效"
ERROR_WRITE = "NX302J USB 网络模式写入失败"
ROUTES = (
    ("GET", "/api/baseDeviceInfo"),
    ("GET", "/api/usb_status"),
    ("GET", "/api/SELinux"),
    ("GET", "/api/getOnlyRndisSwitch"),
    ("POST", "/api/setOnlyRndisSwitch"),
)


def _text(value: Any, default: str = "") -> str:
    if value is None or isinstance(value, (dict, list)):
        return default
    return str(value)


def register(
    router,
    adapter: Optional[Any] = None,
    api_error: Optional[Callable[..., Exception]] = None,
    json_response: Optional[Callable[[Dict[str, Any]], Any]] = None,
    *,
    app: Optional[Any] = None,
    usb_setter: Optional[Callable[[Dict[str, Any]], Any]] = None,
    web_fields_fn: Optional[Callable[[Any], Dict[str, Any]]] = None,
) -> None:
    """Register the device routes on a UFI-TOOLS router."""
    if adapter is None:
        try:
            from . import nx_ufi_device as adapter
        except ImportError:
            import nx_ufi_device as adapter
    if api_error is None:
        try:
            from ..httpd import ApiError as api_error
        except ImportError:
            class api_error(Exception):
                def __init__(self, message, status=500):
                    super().__init__(message)
                    self.message = message
                    self.status = status
    if json_response is None:
        try:
            from ..httpd import json_response as json_response
        except ImportError:
            json_response = lambda payload: payload
    if web_fields_fn is None:
        try:
            from . import nx_ufi as _nx_ufi
        except ImportError:
            import nx_ufi as _nx_ufi
        web_fields_fn = _nx_ufi.web_fields

    def read_ufi() -> Dict[str, Any]:
        try:
            snapshot = adapter.snapshot()
        except adapter.NxUfiDeviceError as exc:
            raise api_error(str(exc), 500) from None
        except Exception:
            raise api_error(ERROR_READ, 500) from None
        if not isinstance(snapshot, dict):
            raise api_error(ERROR_FORMAT, 500)
        ufi = snapshot.get("ufi")
        if not isinstance(ufi, dict):
            raise api_error(ERROR_FORMAT, 500)
        return ufi

    def base_device_info(request):
        ufi = read_ufi()
        payload = ufi.get("baseDeviceInfo")
        if not isinstance(payload, dict):
            raise api_error(ERROR_FORMAT, 500)
        payload = dict(payload)
        fields = ufi.get("fields")
        if not isinstance(fields, dict):
            fields = {}
        payload.setdefault("daily_data", "0")
        payload.setdefault("monthly_data", "0")
        if payload.get("daily_data") is None:
            payload["daily_data"] = "0"
        if payload.get("monthly_data") is None:
            payload["monthly_data"] = "0"
        payload["battery_charging"] = _text(
            fields.get("battery_charging"), payload.get("battery_charging", "0")
        )
        payload["usb_port_switch"] = _text(
            fields.get("usb_port_switch"), payload.get("usb_port_switch", "0")
        )
        payload["nickname"] = _text(payload.get("nickname"), "")
        payload["cr_version"] = _text(
            payload.get("cr_version") or payload.get("model"), ""
        )
        payload["client_ip"] = _text(
            getattr(request, "client_ip", "") if request is not None else "", ""
        )
        payload["lan_ipaddr"] = _text(payload.get("lan_ipaddr"), "")
        payload["ipv6_wan_ipaddr"] = _text(payload.get("ipv6_wan_ipaddr"), "")
        payload["realtime_rx_thrpt"] = _text(
            payload.get("realtime_rx_thrpt"), "0"
        )
        payload["realtime_tx_thrpt"] = _text(
            payload.get("realtime_tx_thrpt"), "0"
        )
        payload["network_provider"] = _text(payload.get("network_provider"), "")
        payload["network_type"] = _text(payload.get("network_type"), "")
        payload["sim_slot"] = _text(payload.get("sim_slot"), "0")
        payload["msisdn"] = _text(payload.get("msisdn"), "")
        payload["data_flow_limit_reached"] = bool(
            payload.get("data_flow_limit_reached", False)
        )
        payload["boot_time"] = _text(
            payload.get("boot_time"),
            str(max(0, int(payload.get("uptime") or 0)) * 1000),
        )
        if app is not None:
            config = getattr(app, "config", None)
            if config is not None:
                try:
                    payload["nickname"] = _text(config.get("nickname"), "")
                except Exception:
                    pass
            try:
                dynamic = web_fields_fn((
                    "network_provider", "network_type",
                    "realtime_rx_thrpt", "realtime_tx_thrpt",
                    "ipv4_wan_ipaddr", "ipv6_wan_ipaddr",
                    "lan_ipaddr", "daily_bytes", "monthly_bytes",
                ))
            except Exception:
                dynamic = {}
            if isinstance(dynamic, dict):
                for name in (
                    "network_provider", "network_type",
                    "ipv4_wan_ipaddr", "ipv6_wan_ipaddr", "lan_ipaddr",
                ):
                    if dynamic.get(name) not in (None, ""):
                        payload[name] = _text(dynamic[name])
                if dynamic.get("realtime_rx_thrpt") not in (None, ""):
                    payload["realtime_rx_thrpt"] = _text(
                        dynamic["realtime_rx_thrpt"], "0"
                    )
                if dynamic.get("realtime_tx_thrpt") not in (None, ""):
                    payload["realtime_tx_thrpt"] = _text(
                        dynamic["realtime_tx_thrpt"], "0"
                    )
                if dynamic.get("daily_bytes") not in (None, ""):
                    payload["daily_data"] = _text(dynamic["daily_bytes"], "0")
                if dynamic.get("monthly_bytes") not in (None, ""):
                    payload["monthly_data"] = _text(dynamic["monthly_bytes"], "0")
        return json_response(payload)

    def usb_status(_request):
        payload = read_ufi().get("usb_status")
        if not isinstance(payload, dict):
            raise api_error(ERROR_FORMAT, 500)
        return json_response(payload)

    def selinux(_request):
        payload = read_ufi().get("selinux")
        if not isinstance(payload, dict) or not isinstance(payload.get("selinux"), str):
            raise api_error(ERROR_FORMAT, 500)
        return json_response(payload)

    def only_rndis_switch(_request):
        fields = read_ufi().get("fields")
        if not isinstance(fields, dict):
            raise api_error(ERROR_FORMAT, 500)
        protocol = fields.get("usb_network_protocal")
        if protocol not in ("0", "1", "2", ""):
            raise api_error(ERROR_FORMAT, 500)
        return json_response({"enabled": "1" if protocol == "1" else "0"})

    def set_only_rndis_switch(request):
        try:
            body = request.json_body()
        except Exception:
            raise api_error("请求体不是合法 JSON", 400) from None
        if not isinstance(body, dict) or "enabled" not in body:
            raise api_error("缺少 enabled 参数", 400)
        raw = body.get("enabled")
        if type(raw) is bool:
            enabled = raw
        elif type(raw) is int and raw in (0, 1):
            enabled = raw == 1
        elif isinstance(raw, str) and raw.strip().lower() in (
            "0", "1", "false", "true",
        ):
            enabled = raw.strip().lower() in ("1", "true")
        else:
            raise api_error("enabled 参数无效", 400)
        form = {"enabled": "1" if enabled else "0"}
        try:
            if usb_setter is not None:
                result = usb_setter(form)
            else:
                try:
                    from . import nx_ufi as _nx_ufi
                except ImportError:
                    import nx_ufi as _nx_ufi
                result = _nx_ufi.usb_only_rndis_action(form)
        except Exception as exc:
            message = str(exc).strip()
            if (
                exc.__class__.__name__ != "NxUfiError"
                or not message
                or len(message) > 200
                or any(ord(char) < 32 or ord(char) == 127 for char in message)
            ):
                message = ERROR_WRITE
            raise api_error(message, 500) from None
        if not isinstance(result, dict) or result.get("result") != "success":
            raise api_error(ERROR_WRITE, 500)
        return json_response({"result": "success"})

    router.add("GET", "/api/baseDeviceInfo", base_device_info)
    router.add("GET", "/api/usb_status", usb_status)
    router.add("GET", "/api/SELinux", selinux)
    router.add("GET", "/api/getOnlyRndisSwitch", only_rndis_switch)
    router.add("POST", "/api/setOnlyRndisSwitch", set_only_rndis_switch)
