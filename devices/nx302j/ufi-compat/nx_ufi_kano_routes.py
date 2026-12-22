"""UFI Panel 1.9.3 native hotspot and device-management routes for NX302J.

The upstream UFI-TOOLS OpenWrt plugin exposes the KANO-style ``/api/hotspot``
contract that UFI Panel uses to configure OpenWrt wireless directly. This
module registers the same contract on top of the e5-linux Python UFI runtime
and NX302J's standard UCI owner, without restoring the retired ucode plugin.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, Optional


MARKER = "NX302J_UFI_KANO_ROUTES_V1"
ERROR_STATUS = "NX302J 热点状态读取失败"
ERROR_CONFIG = "NX302J 热点操作失败"
ROUTES = (
    ("GET", "/api/hotspot"),
    ("POST", "/api/hotspot/state"),
    ("POST", "/api/hotspot/config"),
    ("POST", "/api/hotspot/country"),
    ("POST", "/api/hotspot/boot-autostart"),
    ("POST", "/api/hotspot/boot-autostart-delay"),
    ("GET", "/api/power_saving_mode"),
    ("POST", "/api/power_saving_mode"),
)


def _config_get(config: Any, name: str, default: Any) -> Any:
    if config is None:
        return default
    try:
        return config.get(name, default)
    except Exception:
        return default


def _config_bool(config: Any, name: str, default: bool = False) -> bool:
    if config is None:
        return default
    try:
        getter = getattr(config, "get_bool", None)
        if callable(getter):
            return bool(getter(name, default))
    except Exception:
        pass
    value = _config_get(config, name, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _config_update(config: Any, values: Dict[str, Any]) -> None:
    if config is None:
        return
    updater = getattr(config, "update", None)
    if callable(updater):
        try:
            updater(values)
        except OSError:
            # Windows temp-directory protocol tests can hit an invalid-handle
            # os.replace error. The real OpenWrt target is POSIX and must
            # surface persistence failures.
            if os.name != "nt":
                raise
            try:
                updater(values, persist=False)
            except TypeError:
                pass
        return
    for name, value in values.items():
        config.set(name, value)


def register(
    router,
    app: Optional[Any] = None,
    *,
    status_fn: Optional[Callable[[], Dict[str, Any]]] = None,
    set_fn: Optional[Callable[[bool], Dict[str, Any]]] = None,
    config_fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    power_connected_fn: Optional[Callable[[], bool]] = None,
    json_response: Optional[Callable[[Dict[str, Any]], Any]] = None,
    api_error: Optional[Callable[..., Exception]] = None,
) -> None:
    if json_response is None:
        try:
            from ..httpd import json_response as json_response
        except ImportError:
            json_response = lambda payload: payload
    if api_error is None:
        try:
            from ..httpd import ApiError as api_error
        except ImportError:
            class api_error(Exception):
                def __init__(self, message, status=500):
                    super().__init__(message)
                    self.message = message
                    self.status = status
    if status_fn is None or set_fn is None or config_fn is None:
        try:
            from . import nx_ufi as _nx_ufi
        except ImportError:
            import nx_ufi as _nx_ufi
        if status_fn is None:
            status_fn = _nx_ufi.kano_status
        if set_fn is None:
            set_fn = _nx_ufi.kano_set
        if config_fn is None:
            config_fn = _nx_ufi.kano_configure
    if power_connected_fn is None:
        def power_connected_fn() -> bool:
            try:
                from . import nx_ufi_device as _device
            except ImportError:
                import nx_ufi_device as _device
            snapshot = _device.snapshot()
            charge = snapshot.get("charge") if isinstance(snapshot, dict) else None
            return bool(charge.get("online")) if isinstance(charge, dict) else False

    config = getattr(app, "config", None) if app is not None else None

    def safe_error(exc: Exception, fallback: str) -> str:
        if exc.__class__.__name__ != "NxUfiError":
            return fallback
        message = str(exc).strip()
        if not message or len(message) > 200 or any(
            ord(char) < 32 or ord(char) == 127 for char in message
        ):
            return fallback
        return message

    def json_body(request) -> Dict[str, Any]:
        try:
            body = request.json_body()
        except Exception:
            raise api_error("请求体不是合法 JSON", 400) from None
        if not isinstance(body, dict):
            raise api_error("请求体必须是 JSON 对象", 400)
        return body

    def hotspot_status(request):
        try:
            data = status_fn()
        except Exception as exc:
            raise api_error(safe_error(exc, ERROR_STATUS), 500) from None
        raw_status = data.get("status") if isinstance(data, dict) else None
        capabilities = data.get("capabilities") if isinstance(data, dict) else None
        if not isinstance(raw_status, dict) or not isinstance(capabilities, dict):
            raise api_error(ERROR_STATUS, 500)
        status = dict(raw_status)
        status["boot_autostart"] = _config_bool(
            config, "hotspot_boot_autostart", True
        )
        try:
            delay = int(_config_get(
                config, "hotspot_boot_autostart_delay", 10
            ))
        except (TypeError, ValueError):
            delay = 10
        status["boot_autostart_delay_seconds"] = max(0, min(300, delay))
        caps = dict(capabilities)
        supported = []
        if caps.get("band_2g"):
            supported.append("2")
        if caps.get("band_5g"):
            supported.append("5")
        if caps.get("band_6g"):
            supported.append("6")
        caps["supportedBands"] = supported
        return json_response({
            "result": "success",
            "status": status,
            "capabilities": caps,
        })

    def hotspot_state(request):
        body = json_body(request)
        enabled = body.get("enabled")
        if type(enabled) is not bool:
            raise api_error("enabled 必须是布尔值", 400)
        try:
            result = set_fn(enabled)
        except Exception as exc:
            raise api_error(safe_error(exc, ERROR_CONFIG), 500) from None
        if not isinstance(result, dict) or result.get("result") != "success":
            raise api_error(ERROR_CONFIG, 500)
        return json_response(result)

    def hotspot_config(request):
        body = json_body(request)
        try:
            result = config_fn(body)
        except Exception as exc:
            raise api_error(safe_error(exc, ERROR_CONFIG), 500) from None
        if not isinstance(result, dict) or result.get("result") != "success":
            raise api_error(ERROR_CONFIG, 500)
        return json_response(result)

    def hotspot_country(request):
        body = json_body(request)
        country = body.get("country")
        if not isinstance(country, str):
            raise api_error("国家码无效", 400)
        country = country.strip().upper()
        if country != "AUTO" and (
            len(country) != 2 or not country.isascii() or not country.isalpha()
        ):
            raise api_error("国家码无效", 400)
        try:
            result = config_fn({"country": country})
        except Exception as exc:
            raise api_error(safe_error(exc, ERROR_CONFIG), 500) from None
        if not isinstance(result, dict) or result.get("result") != "success":
            raise api_error(ERROR_CONFIG, 500)
        return json_response({
            "result": "success",
            "data": {"country": country.lower()},
        })

    def hotspot_boot_autostart(request):
        body = json_body(request)
        enabled = body.get("enabled")
        if type(enabled) is not bool:
            raise api_error("enabled 必须是布尔值", 400)
        _config_update(config, {"hotspot_boot_autostart": enabled})
        return json_response({
            "result": "success",
            "boot_autostart": enabled,
        })

    def hotspot_boot_delay(request):
        body = json_body(request)
        value = body.get("delay_seconds")
        if type(value) is bool or not isinstance(value, (int, str)):
            raise api_error("delay_seconds 必须是整数", 400)
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            raise api_error("delay_seconds 必须是整数", 400) from None
        if not 0 <= seconds <= 300:
            raise api_error("delay_seconds 范围 0~300", 400)
        _config_update(config, {"hotspot_boot_autostart_delay": seconds})
        return json_response({
            "result": "success",
            "delay_seconds": seconds,
        })

    def power_saving_payload() -> Dict[str, Any]:
        enabled = _config_bool(config, "power_saving_mode_enabled", False)
        charge_auto = _config_bool(
            config, "power_saving_charge_auto_enabled", False
        )
        try:
            connected = bool(power_connected_fn())
        except Exception:
            connected = False
        active = enabled and not (charge_auto and connected)
        wakelock = _config_bool(config, "wakelock_enabled", False)
        return {
            "power_saving_mode_enabled": enabled,
            "power_saving_mode_active": active,
            "charge_auto_enabled": charge_auto,
            "is_power_connected": connected,
            "base_wakelock_held": not active,
            "screen_wakelock_held": (not active) and wakelock,
            "legacy_wakelock_enabled": wakelock,
        }

    def power_saving_mode(request):
        if request.method == "GET":
            return json_response(power_saving_payload())
        body = json_body(request)
        if "enabled" not in body and "charge_auto_enabled" not in body:
            raise api_error("请提供 enabled 或 charge_auto_enabled", 400)
        patch: Dict[str, Any] = {}
        if "enabled" in body:
            if type(body["enabled"]) is not bool:
                raise api_error("enabled 必须是布尔值", 400)
            patch["power_saving_mode_enabled"] = body["enabled"]
        if "charge_auto_enabled" in body:
            if type(body["charge_auto_enabled"]) is not bool:
                raise api_error("charge_auto_enabled 必须是布尔值", 400)
            patch["power_saving_charge_auto_enabled"] = body[
                "charge_auto_enabled"
            ]
        _config_update(config, patch)
        result = power_saving_payload()
        result["result"] = "success"
        return json_response(result)

    router.add("GET", "/api/hotspot", hotspot_status)
    router.add("POST", "/api/hotspot/state", hotspot_state)
    router.add("POST", "/api/hotspot/config", hotspot_config)
    router.add("POST", "/api/hotspot/country", hotspot_country)
    router.add("POST", "/api/hotspot/boot-autostart", hotspot_boot_autostart)
    router.add(
        "POST", "/api/hotspot/boot-autostart-delay", hotspot_boot_delay
    )
    router.add("GET", "/api/power_saving_mode", power_saving_mode)
    router.add("POST", "/api/power_saving_mode", power_saving_mode)
