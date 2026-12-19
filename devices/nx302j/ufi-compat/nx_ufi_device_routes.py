"""Read-only UFI Panel device routes for NX302J.

All route payloads come from the validated snapshot produced by
``nx_ufi_device.snapshot()``. This module only registers GET handlers and does
not expose shell, installation, location, hotspot, USB, or boot mutations.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional


MARKER = "NX302J_UFI_DEVICE_ROUTES_V1"
ERROR_READ = "NX302J 设备状态读取失败"
ERROR_FORMAT = "NX302J 设备状态格式无效"
ROUTES = (
    ("GET", "/api/baseDeviceInfo"),
    ("GET", "/api/usb_status"),
    ("GET", "/api/SELinux"),
    ("GET", "/api/getOnlyRndisSwitch"),
)


def register(
    router,
    adapter: Optional[Any] = None,
    api_error: Optional[Callable[..., Exception]] = None,
    json_response: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> None:
    """Register the read-only device routes on a UFI-TOOLS router."""
    if adapter is None:
        from . import nx_ufi_device as adapter
    if api_error is None:
        from ..httpd import ApiError as api_error
    if json_response is None:
        from ..httpd import json_response as json_response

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

    def base_device_info(_request):
        payload = read_ufi().get("baseDeviceInfo")
        if not isinstance(payload, dict):
            raise api_error(ERROR_FORMAT, 500)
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
        return json_response({"result": "true" if protocol == "1" else "false"})

    router.add("GET", "/api/baseDeviceInfo", base_device_info)
    router.add("GET", "/api/usb_status", usb_status)
    router.add("GET", "/api/SELinux", selinux)
    router.add("GET", "/api/getOnlyRndisSwitch", only_rndis_switch)
