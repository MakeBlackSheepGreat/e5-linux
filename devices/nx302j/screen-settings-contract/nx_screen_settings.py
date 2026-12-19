"""Runtime bridge for the NX302J non-audio/non-Bluetooth screen settings.

The module is installed beside ``nxpages.py`` and placed first in
``nxpages.MODULES``.  It decorates reads and routes writes through the
transactional helpers staged by the screen-usb-role, screen-usb-network,
screen-boot-control, screen-notify-control and screen-power-control packages.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
from typing import Any, Callable, Mapping

try:
    import nx_screen_contracts as contracts
except ImportError:
    import contracts


CATEGORIES: tuple[dict[str, Any], ...] = ()
DEVICE_USB = Path(
    os.environ.get(
        "NX302J_DEVICE_USB",
        "/usr/libexec/unisoc-modem/device-usb",
    )
)

USB_KEYS = {
    "usb_role": "usb.usb_role",
    "usb_host_boot": "usb.usb_host_boot",
    "usb_net_mode": "usb.usb_net_mode",
    "usb_net_scope": "usb.usb_net_scope",
    "usb_net_auto": "usb.usb_net_auto",
    "usb_lan_auto": "usb.usb_lan_auto",
}
USB_CONTRACT_IDS = tuple(USB_KEYS)
USB_ROLES = ("auto", "device", "host", "host-sink")
USB_MODES = ("ncm", "ecm", "rndis")
USB_SCOPES = ("once", "permanent")

ROLE_LABELS = {
    "auto": "自动识别",
    "device": "设备模式",
    "host": "主机模式",
    "host-sink": "主机 + 外部供电",
}
ROLE_ERROR_TEXT = {
    "invalid_usb_role": "Invalid USB role",
    "invalid_usb_role_request": "Invalid USB role request",
    "invalid_boot_host_value": "Invalid boot-auto value",
    "usb_role_control_unavailable": "USB role control is unavailable",
    "usb_role_unsupported": "USB role is unavailable",
    "usb_role_write_failed": "USB role write failed",
    "usb_role_readback_mismatch": "USB role readback mismatch",
    "persistent_state_write_failed": "USB role write failed",
    "persistent_state_commit_failed": "USB role write failed",
    "persistent_state_readback_mismatch": "USB role readback mismatch",
}

CHARGE_ERROR_NOTES = {
    "screen_power_boot_gate_missing": "启动门控未安装，设置不可写",
    "screen_power_unavailable": "充电控制后端不可用，设置不可写",
    "screen_power_unsupported": "当前充电策略不支持该板型，设置不可写",
    "screen_power_source_conflict": "充电状态源不一致，设置不可写",
    "screen_power_policy_invalid": "充电策略字段不符合合同，设置不可写",
}


def _flag(value: Any) -> bool:
    if value is True or value == 1 or value == "1":
        return True
    if value is False or value == 0 or value == "0" or value in (None, ""):
        return False
    return bool(value)


def _json_object(stdout: str) -> dict[str, Any] | None:
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _replace_item(
    items: list[dict[str, Any]],
    new_item: dict[str, Any],
) -> None:
    item_id = new_item["id"]
    for index, current in enumerate(items):
        if current.get("id") == item_id:
            items[index] = new_item
            return
    items.append(new_item)


class ScreenSettingsAdapter:
    """Injectable runtime adapter used by ``nxpages`` and offline tests."""

    def __init__(
        self,
        *,
        overview: Any | None = None,
        upstream: Any | None = None,
        boot: Any | None = None,
        notify: Any | None = None,
        power: Any | None = None,
        usb_call: Callable[[list[str], float], Any] | None = None,
    ) -> None:
        self._overview = overview
        self._upstream = upstream
        self._boot = boot
        self._notify = notify
        self._power = power
        self._usb_call_hook = usb_call

    def _overview_module(self) -> Any:
        if self._overview is None:
            import nxoverview

            self._overview = nxoverview
        return self._overview

    def _upstream_module(self) -> Any:
        if self._upstream is None:
            import nxupstream

            self._upstream = nxupstream
        return self._upstream

    def _boot_control(self) -> Any:
        if self._boot is None:
            from screen_boot_control import ScreenBootControl

            self._boot = ScreenBootControl()
        return self._boot

    def _notify_control(self) -> Any:
        if self._notify is None:
            from nx_notify_control import NotifyController

            self._notify = NotifyController(settings=self._upstream_module())
        return self._notify

    def _power_control(self) -> Any:
        if self._power is None:
            from screen_power_control import ScreenPowerControl

            self._power = ScreenPowerControl()
        return self._power

    # ---------- USB ----------

    def _usb_exec(
        self,
        args: list[str],
        timeout: float,
    ) -> tuple[dict[str, Any] | None, str]:
        if self._usb_call_hook is not None:
            try:
                returned = self._usb_call_hook(list(args), timeout)
            except Exception:
                return None, "usb_control_failed"
            if isinstance(returned, tuple) and len(returned) == 2:
                data, error = returned
                return (
                    data if isinstance(data, dict) else None,
                    str(error or ""),
                )
            if isinstance(returned, dict):
                return returned, ""
            return None, "usb_control_invalid_response"
        try:
            proc = subprocess.run(
                [str(DEVICE_USB), *args],
                text=True,
                encoding="utf-8",
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            return None, "usb_control_unavailable"
        except subprocess.TimeoutExpired:
            return None, "usb_control_timeout"
        except OSError:
            return None, "usb_control_unavailable"
        data = _json_object(proc.stdout)
        if data is None:
            return None, (
                "usb_control_failed"
                if proc.returncode
                else "usb_control_invalid_response"
            )
        return data, ""

    def _usb_get(
        self,
    ) -> tuple[dict[str, Any] | None, str]:
        data, error = self._usb_exec(["get"], 12.0)
        if error or not isinstance(data, dict):
            return None, error or "usb_control_invalid_response"
        if not _flag(data.get("ok")):
            return None, str(data.get("error") or "usb_control_failed")
        return data, ""

    @staticmethod
    def _normalize_usb(raw: Mapping[str, Any]) -> dict[str, Any]:
        role_supported = raw.get("role_supported")
        roles = (
            [role for role in USB_ROLES if role in role_supported]
            if isinstance(role_supported, list)
            else []
        )
        net_supported = raw.get("net_supported")
        modes = (
            [mode for mode in USB_MODES if mode in net_supported]
            if isinstance(net_supported, list)
            else []
        )
        role_contract = (
            raw.get("role_contract")
            if isinstance(raw.get("role_contract"), dict)
            else {}
        )
        net_boot = (
            raw.get("net_boot")
            if isinstance(raw.get("net_boot"), dict)
            else {}
        )
        policy = raw.get("policy")
        role = raw.get("role")
        mode = raw.get("net_mode")
        scope = raw.get("net_scope")
        return {
            "ok": True,
            "policy": policy if policy in USB_ROLES else "",
            "role": role if role in ("host", "device", "none") else "none",
            "role_supported": roles,
            "host_supported": _flag(raw.get("host_supported")),
            "role_pending": _flag(
                raw.get("role_pending", raw.get("pending", 0))
            ),
            "role_error": _flag(raw.get("role_error")),
            "last_error": str(raw.get("last_error") or ""),
            "role_contract": {
                "boot_auto": _flag(raw.get("role_auto")),
                "boot_auto_supported": _flag(
                    raw.get("usb_host_boot_supported")
                ),
                "readback": True,
                "rollback": _flag(role_contract.get("rollback", 1)),
                "ncm_priority": _flag(
                    role_contract.get("ncm_priority", 1)
                ),
            },
            "net_mode": mode if mode in USB_MODES else "",
            "net_scope": scope if scope in USB_SCOPES else "",
            "net_auto": _flag(raw.get("net_auto")),
            "net_supported": modes,
            "net_policy_error": _flag(raw.get("net_policy_error")),
            "net_current": str(raw.get("net_current") or ""),
            "net_next": str(raw.get("net_next") or ""),
            "net_boot": {
                "mode": str(net_boot.get("mode") or ""),
                "error": str(net_boot.get("error") or ""),
            },
            "lan_auto": _flag(raw.get("lan_auto")),
        }

    @staticmethod
    def _fail_closed_item(
        existing: Mapping[str, Any] | None,
        item_id: str,
        error: str,
        note: str,
    ) -> dict[str, Any]:
        label = (
            existing.get("label")
            if isinstance(existing, Mapping) and existing.get("label")
            else item_id
        )
        return {
            "id": item_id,
            "label": label,
            "type": "info",
            "value": "不可用",
            "available": False,
            "readonly": True,
            "error": error,
            "note": note,
        }

    def _decorate_role(
        self,
        items: list[dict[str, Any]],
        raw: Mapping[str, Any],
        normalized: Mapping[str, Any],
    ) -> None:
        if not (
            isinstance(raw.get("role_contract"), dict)
            or raw.get("role_backend")
        ):
            return
        existing = {
            item.get("id"): item for item in items if isinstance(item, dict)
        }
        usable = (
            raw.get("role_backend") == "pmic-usb-role-policy"
            and bool(normalized["host_supported"])
        )
        roles = [
            role
            for role in normalized["role_supported"]
            if role in ("auto", "device", "host")
        ]
        policy = normalized["policy"] or (roles[0] if roles else "auto")
        if usable and "host" in roles:
            _replace_item(
                items,
                {
                    "id": "usb_role",
                    "label": "USB 角色",
                    "type": "choice",
                    "value": policy,
                    "confirm": True,
                    "reload": True,
                    "options": [
                        {
                            "value": role,
                            "label": ROLE_LABELS.get(role, role),
                        }
                        for role in roles
                    ],
                    "note": (
                        "切换可能中断 USB 网络；主机模式会断开当前 "
                        "NCM SSH，执行前需准备 Wi-Fi 或串口管理通道"
                    ),
                },
            )
        else:
            error = str(
                raw.get("role_probe_error")
                or (
                    "usb_role_unavailable"
                    if usable
                    else "usb_role_control_unavailable"
                )
            )
            _replace_item(
                items,
                self._fail_closed_item(
                    existing.get("usb_role"),
                    "usb_role",
                    error,
                    "当前板级未提供已验证的主机/手动 USB 角色节点，仅显示实际角色",
                ),
            )

        boot_supported = (
            usable
            and bool(normalized["role_contract"]["boot_auto_supported"])
            and "host" in roles
            and bool(normalized["role_contract"]["rollback"])
        )
        if boot_supported:
            _replace_item(
                items,
                {
                    "id": "usb_host_boot",
                    "label": "开机启用主机模式",
                    "type": "toggle",
                    "value": bool(
                        normalized["role_contract"]["boot_auto"]
                    ),
                    "confirm": True,
                    "reload": True,
                    "note": (
                        "开启会持久切到主机策略并可能中断当前 USB "
                        "NCM SSH；关闭恢复自动识别"
                    ),
                },
            )
        else:
            _replace_item(
                items,
                self._fail_closed_item(
                    existing.get("usb_host_boot"),
                    "usb_host_boot",
                    "usb_host_boot_unavailable",
                    "当前后端未同时提供主机能力、持久化状态和回滚证明，未开放开机主机模式",
                ),
            )

    def _decorate_network(
        self,
        items: list[dict[str, Any]],
        raw: Mapping[str, Any],
        normalized: Mapping[str, Any],
    ) -> None:
        network_contract = raw.get("usb_network_contract")
        if not isinstance(network_contract, dict):
            return
        fields = network_contract.get("fields")
        if not isinstance(fields, dict):
            fields = {}
        existing = {
            item.get("id"): item for item in items if isinstance(item, dict)
        }
        mode = normalized["net_mode"]
        scope = normalized["net_scope"]
        auto = bool(normalized["net_auto"])
        lan_auto = bool(normalized["lan_auto"])
        supported = list(normalized["net_supported"])

        def field(field_id: str) -> tuple[str, str]:
            value = fields.get(field_id)
            if not isinstance(value, dict):
                return "unavailable", "usb_network_contract_missing"
            access = value.get("access")
            if access not in ("writable", "readonly", "unavailable"):
                access = "unavailable"
            diagnostic = str(
                value.get("diagnostic")
                or (
                    "usb_network_modes_unavailable"
                    if access == "unavailable"
                    else ""
                )
            )
            return access, diagnostic

        label = lambda item_id, default: (
            existing.get(item_id, {}).get("label") or default
        )

        access, diagnostic = field("usb_net_mode")
        if access == "writable":
            _replace_item(
                items,
                {
                    "id": "usb_net_mode",
                    "label": label("usb_net_mode", "下次启动共享协议"),
                    "type": "choice",
                    "value": mode or (supported[0] if supported else "ncm"),
                    "reload": True,
                    "options": [
                        {"value": value, "label": value.upper()}
                        for value in supported
                    ],
                    "note": "下次重启生效；由 device-usb 单所有者写入并回读",
                },
            )
        elif access == "readonly":
            _replace_item(
                items,
                {
                    "id": "usb_net_mode",
                    "label": label("usb_net_mode", "下次启动共享协议"),
                    "type": "info",
                    "value": (mode.upper() if mode else "--") + "（只读）",
                    "available": False,
                    "readonly": True,
                    "diagnostic": diagnostic,
                    "note": "只读：" + (diagnostic or "当前状态不允许切换"),
                },
            )
        else:
            _replace_item(
                items,
                self._fail_closed_item(
                    existing.get("usb_net_mode"),
                    "usb_net_mode",
                    diagnostic or "usb_net_unavailable",
                    "USB 网络协议后端不可用或字段不完整，写入已禁用",
                ),
            )

        access, diagnostic = field("usb_net_scope")
        scope_text = "仅下次重启" if scope == "once" else "永久"
        if access == "writable":
            _replace_item(
                items,
                {
                    "id": "usb_net_scope",
                    "label": label("usb_net_scope", "生效期限"),
                    "type": "choice",
                    "value": scope or "permanent",
                    "reload": True,
                    "options": [
                        {"value": "permanent", "label": "永久"},
                        {"value": "once", "label": "仅下次重启"},
                    ],
                    "note": "控制所选 USB 网络模式的保存期限",
                },
            )
        elif access == "readonly":
            _replace_item(
                items,
                {
                    "id": "usb_net_scope",
                    "label": label("usb_net_scope", "生效期限"),
                    "type": "info",
                    "value": scope_text + "（只读）",
                    "available": False,
                    "readonly": True,
                    "diagnostic": diagnostic,
                    "note": "只读：" + (diagnostic or "当前状态不允许切换"),
                },
            )
        else:
            _replace_item(
                items,
                self._fail_closed_item(
                    existing.get("usb_net_scope"),
                    "usb_net_scope",
                    diagnostic or "usb_net_unavailable",
                    "USB 网络作用范围不可用，写入已禁用",
                ),
            )

        access, diagnostic = field("usb_net_auto")
        if access == "writable":
            _replace_item(
                items,
                {
                    "id": "usb_net_auto",
                    "label": label("usb_net_auto", "启用所选协议"),
                    "type": "toggle",
                    "value": auto,
                    "reload": True,
                    "note": "关闭后下次启动使用默认 NCM",
                },
            )
        elif access == "readonly":
            _replace_item(
                items,
                {
                    "id": "usb_net_auto",
                    "label": label("usb_net_auto", "启用所选协议"),
                    "type": "info",
                    "value": (
                        "已启用（只读）" if auto else "已关闭（只读）"
                    ),
                    "available": False,
                    "readonly": True,
                    "diagnostic": diagnostic,
                    "note": "只读：" + (diagnostic or "当前状态不允许切换"),
                },
            )
        else:
            _replace_item(
                items,
                self._fail_closed_item(
                    existing.get("usb_net_auto"),
                    "usb_net_auto",
                    diagnostic or "usb_net_unavailable",
                    "自动网络模式不可用，写入已禁用",
                ),
            )

        access, diagnostic = field("usb_lan_auto")
        if access == "writable":
            _replace_item(
                items,
                {
                    "id": "usb_lan_auto",
                    "label": label(
                        "usb_lan_auto", "USB 网卡自动加入 LAN"
                    ),
                    "type": "toggle",
                    "value": lan_auto,
                    "reload": True,
                    "note": (
                        "仅由 device-usb 管理；启用需要主机角色，"
                        "自动加入新识别的物理 USB 网卡"
                    ),
                },
            )
        elif access == "readonly":
            _replace_item(
                items,
                {
                    "id": "usb_lan_auto",
                    "label": label(
                        "usb_lan_auto", "USB 网卡自动加入 LAN"
                    ),
                    "type": "info",
                    "value": (
                        "已启用（只读）" if lan_auto else "已关闭（只读）"
                    ),
                    "available": False,
                    "readonly": True,
                    "diagnostic": diagnostic,
                    "note": "只读：" + (diagnostic or "当前状态不允许切换"),
                },
            )
        else:
            _replace_item(
                items,
                self._fail_closed_item(
                    existing.get("usb_lan_auto"),
                    "usb_lan_auto",
                    diagnostic or "usb_lan_auto_unavailable",
                    "USB 网卡自动加入 LAN 不可用，写入已禁用",
                ),
            )

    def _usb_view(self) -> dict[str, Any]:
        base = self._overview_module().get("/api/settings/usb", "")
        view = (
            copy.deepcopy(base)
            if isinstance(base, dict)
            else {
                "id": "usb",
                "label": "USB",
                "available": False,
                "error": "usb_view_unavailable",
                "items": [],
            }
        )
        items = [
            dict(item)
            for item in view.get("items", [])
            if isinstance(item, dict)
        ]
        raw, error = self._usb_get()
        if error or raw is None:
            existing = {item.get("id"): item for item in items}
            errors = {
                "usb_role": "usb_role_unavailable",
                "usb_host_boot": "usb_host_boot_unavailable",
                "usb_net_mode": "usb_net_unavailable",
                "usb_net_scope": "usb_net_unavailable",
                "usb_net_auto": "usb_net_unavailable",
                "usb_lan_auto": "usb_lan_auto_unavailable",
            }
            for item_id, code in errors.items():
                _replace_item(
                    items,
                    self._fail_closed_item(
                        existing.get(item_id),
                        item_id,
                        code,
                        "USB 控制后端不可用，写入已禁用",
                    ),
                )
            view["items"] = items
            view["usb_contract"] = {
                "valid": False,
                "diagnostic": error or "usb_control_unavailable",
            }
            return view

        normalized = self._normalize_usb(raw)
        self._decorate_role(items, raw, normalized)
        self._decorate_network(items, raw, normalized)
        view["items"] = items
        view["usb_contract"] = {
            "valid": True,
            "readback": True,
            "rollback": True,
            "role": raw.get("role_contract"),
            "network": raw.get("usb_network_contract"),
        }
        return view

    def _usb_view_item(self, item_id: str) -> dict[str, Any] | None:
        view = self._usb_view()
        return next(
            (
                item
                for item in view.get("items", [])
                if item.get("id") == item_id
            ),
            None,
        )

    @staticmethod
    def _role_error_text(code: str, item_id: str) -> str:
        base = (code or "").split(";", 1)[0].strip()
        rollback_failed = "rollback" in (code or "").lower()
        if item_id == "usb_host_boot" and base in (
            "usb_role_control_unavailable",
            "usb_role_unsupported",
            "persistent_state_unavailable",
        ):
            return "usb_host_boot_unavailable"
        mapped = ROLE_ERROR_TEXT.get(
            base,
            "USB role control is unavailable"
            if item_id == "usb_role"
            else "usb_host_boot_unavailable",
        )
        if rollback_failed:
            if mapped == "USB role write failed":
                return "USB role write failed; rollback failed"
            return "USB role readback mismatch; rollback failed"
        return mapped

    @staticmethod
    def _usb_write_args(
        key: str,
        value: Any,
        before: Mapping[str, Any],
    ) -> list[str] | None:
        if key == "usb.usb_role":
            auto = "1" if value == "host" and before["role_contract"][
                "boot_auto"
            ] else "0"
            return ["set-role", str(value), auto]
        if key == "usb.usb_host_boot":
            if value:
                return ["set-role", "host", "1"]
            roles = before["role_supported"]
            fallback = "auto" if "auto" in roles else "device"
            if fallback not in roles:
                return None
            return ["set-role", fallback, "0"]
        if key.startswith("usb.usb_net"):
            mode = str(value) if key == "usb.usb_net_mode" else before[
                "net_mode"
            ]
            scope = (
                str(value)
                if key == "usb.usb_net_scope"
                else before["net_scope"]
            )
            auto = (
                bool(value)
                if key == "usb.usb_net_auto"
                else bool(before["net_auto"])
            )
            if (
                mode not in USB_MODES
                or scope not in USB_SCOPES
                or mode not in before["net_supported"]
            ):
                return None
            return [
                "set-net",
                mode,
                scope,
                "1" if auto else "0",
            ]
        if key == "usb.usb_lan_auto":
            return ["set-lan-auto", "1" if value else "0"]
        return None

    def _compensate_usb(
        self,
        key: str,
        before: Mapping[str, Any],
    ) -> bool:
        if key in ("usb.usb_role", "usb.usb_host_boot"):
            target = before["policy"]
            auto = (
                "1"
                if before["role_contract"]["boot_auto"]
                and target == "host"
                else "0"
            )
            args = ["set-role", target, auto]
        elif key.startswith("usb.usb_net"):
            args = [
                "set-net",
                before["net_mode"],
                before["net_scope"],
                "1" if before["net_auto"] else "0",
            ]
        elif key == "usb.usb_lan_auto":
            args = [
                "set-lan-auto",
                "1" if before["lan_auto"] else "0",
            ]
        else:
            args = None
        if not args:
            return False
        result, error = self._usb_exec(args, 15.0)
        if error or not isinstance(result, dict) or not _flag(
            result.get("ok")
        ):
            return False
        after_raw, after_error = self._usb_get()
        if after_error or after_raw is None:
            return False
        try:
            contracts.validate_recovery(
                key,
                before,
                self._normalize_usb(after_raw),
            )
        except contracts.ContractViolation:
            return False
        return True

    def _post_usb(
        self,
        body: Any,
    ) -> tuple[int, dict[str, Any]]:
        if not isinstance(body, dict) or not isinstance(
            body.get("id"), str
        ):
            return 400, {"ok": False, "error": "invalid_request"}
        item_id = body["id"]
        if item_id in ("reset", "check"):
            result = self._overview_module().post(
                "/api/settings/usb", body
            )
            return (
                result
                if isinstance(result, tuple) and len(result) == 2
                else (503, {"ok": False, "error": "usb_operation_failed"})
            )
        key = USB_KEYS.get(item_id)
        if key is None:
            result = self._overview_module().post(
                "/api/settings/usb", body
            )
            if isinstance(result, tuple) and len(result) == 2:
                return result
            return 400, {"ok": False, "error": "unknown_usb_setting"}
        try:
            contracts.validate_request(key, body)
        except contracts.ContractViolation as error:
            return 400, {
                "ok": False,
                "error": "invalid_value",
                "diagnostic": str(error),
            }
        before_raw, before_error = self._usb_get()
        if before_error or before_raw is None:
            return 503, {
                "ok": False,
                "error": (
                    "usb_role_control_unavailable"
                    if item_id in ("usb_role", "usb_host_boot")
                    else (
                        "usb_lan_auto_unavailable"
                        if item_id == "usb_lan_auto"
                        else "usb_net_unavailable"
                    )
                ),
                "diagnostic": before_error or "usb_control_unavailable",
            }
        before = self._normalize_usb(before_raw)
        value = body.get("value")
        if item_id in (
            "usb_net_mode",
            "usb_net_scope",
            "usb_net_auto",
            "usb_lan_auto",
        ):
            network_contract = before_raw.get("usb_network_contract")
            fields = (
                network_contract.get("fields")
                if isinstance(network_contract, dict)
                else {}
            )
            field = (
                fields.get(item_id)
                if isinstance(fields, dict)
                else None
            )
            access = (
                field.get("access")
                if isinstance(field, dict)
                else "unavailable"
            )
            if access != "writable":
                error = (
                    "usb_lan_auto_unavailable"
                    if item_id == "usb_lan_auto"
                    else "usb_net_unavailable"
                )
                return 503, {
                    "ok": False,
                    "error": error,
                    "diagnostic": (
                        str(field.get("diagnostic") or access)
                        if isinstance(field, dict)
                        else "usb_network_contract_missing"
                    ),
                    "recovery_verified": True,
                    "write_attempted": False,
                }
        args = self._usb_write_args(key, value, before)
        if args is None:
            return 400, {
                "ok": False,
                "error": (
                    "usb_host_boot_unavailable"
                    if item_id == "usb_host_boot"
                    else (
                        "usb_lan_auto_unavailable"
                        if item_id == "usb_lan_auto"
                        else "usb_net_unavailable"
                    )
                ),
                "diagnostic": "request_not_supported_by_current_policy",
            }

        result, transport_error = self._usb_exec(args, 15.0)
        result = result if isinstance(result, dict) else {}
        helper_ok = (
            not transport_error
            and _flag(result.get("ok"))
            and not result.get("error")
        )
        after_raw, after_error = self._usb_get()
        after = (
            self._normalize_usb(after_raw)
            if after_raw is not None and not after_error
            else None
        )

        if helper_ok and after is not None:
            try:
                contracts.validate_success(
                    key,
                    body,
                    {"ok": True},
                    after,
                )
            except contracts.ContractViolation as error:
                restored = self._compensate_usb(key, before)
                return 503, {
                    "ok": False,
                    "error": (
                        "USB role readback mismatch"
                        if item_id in ("usb_role", "usb_host_boot")
                        else (
                            "usb_lan_auto_readback_failed"
                            if item_id == "usb_lan_auto"
                            else "usb_net_readback_failed"
                        )
                    )
                    + (
                        "; rollback_failed"
                        if not restored
                        and item_id in ("usb_role", "usb_host_boot")
                        else ""
                    ),
                    "diagnostic": str(error),
                    "rolled_back": restored,
                    "rollback_failed": not restored,
                }
            item = self._usb_view_item(item_id)
            return 200, {
                "ok": True,
                "item": item,
                "readback": after,
            }

        raw_code = str(
            result.get("error")
            or transport_error
            or "usb_control_failed"
        )
        if item_id in ("usb_role", "usb_host_boot"):
            error_code = self._role_error_text(raw_code, item_id)
        elif item_id == "usb_lan_auto":
            error_code = (
                raw_code
                if raw_code in contracts.CONTRACTS[key].errors
                else "usb_lan_auto_write_failed"
            )
        else:
            error_code = (
                raw_code
                if raw_code in contracts.CONTRACTS[key].errors
                else "usb_net_write_failed"
            )
        response: dict[str, Any] = {
            "ok": False,
            "error": error_code,
            "diagnostic": raw_code,
        }
        if after is not None:
            try:
                contracts.validate_failure(
                    key,
                    response,
                    before,
                    after,
                )
                response["recovery_verified"] = not _flag(
                    result.get("rollback_failed")
                )
            except contracts.ContractViolation:
                restored = self._compensate_usb(key, before)
                response["recovery_verified"] = restored
                response["rolled_back"] = restored
                response["rollback_failed"] = not restored
        if _flag(result.get("rollback_failed")):
            response["rollback_failed"] = True
        return 503, response

    # ---------- boot control ----------

    def _system_view(self) -> dict[str, Any]:
        base = self._overview_module().get("/api/settings/system", "")
        view = (
            copy.deepcopy(base)
            if isinstance(base, dict)
            else {
                "id": "system",
                "label": "系统",
                "available": True,
                "error": None,
                "errors": [],
                "items": [],
            }
        )
        boot_view = self._boot_control().read_view()
        boot_items = (
            list(boot_view.get("items", []))
            if isinstance(boot_view, dict)
            else []
        )
        merged: list[dict[str, Any]] = []
        inserted = False
        for item in view.get("items", []):
            if not isinstance(item, dict):
                continue
            if item.get("id") in (
                "default_boot",
                "android_switch",
                "android_once",
            ):
                if not inserted:
                    merged.extend(copy.deepcopy(boot_items))
                    inserted = True
                continue
            merged.append(item)
        if not inserted:
            merged.extend(copy.deepcopy(boot_items))
        view["items"] = merged
        view["boot_contract"] = {
            "available": bool(
                isinstance(boot_view, dict) and boot_view.get("ok")
            ),
            "error": (
                boot_view.get("error")
                if isinstance(boot_view, dict)
                and not boot_view.get("ok")
                else None
            ),
        }
        return view

    @staticmethod
    def _boot_after(
        item_id: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        boot = (
            payload.get("boot")
            if isinstance(payload.get("boot"), dict)
            else {}
        )
        if item_id == "default_boot":
            return {
                "ok": True,
                "op": payload.get("operation"),
                "default": boot.get("default"),
                "persistent_default": boot.get("default"),
                "next_boot": boot.get("next_boot"),
                "pending_android_once": boot.get(
                    "pending_android_once"
                ),
                "reboot_required": boot.get("reboot_required"),
                "reboot_scheduled": False,
                "linux_successful": False,
                "android_b_preserved": True,
            }
        return {
            "ok": True,
            "op": "android_once",
            "persistent_default": boot.get("default"),
            "next_boot": boot.get("next_boot"),
            "one_shot": True,
            "pending_android_once": boot.get("pending_android_once"),
            "automatic_return": False,
            "return_contract": boot.get("return_contract"),
            "reboot_required": boot.get("reboot_required"),
            "reboot_scheduled": False,
            "linux_successful": False,
            "android_b_preserved": True,
        }

    def _post_system(
        self,
        body: Any,
    ) -> tuple[int, dict[str, Any]] | None:
        if not isinstance(body, dict):
            return None
        item_id = body.get("id")
        if item_id == "android_switch":
            return 400, {
                "ok": False,
                "error": "unsupported_setting",
                "detail": "使用 default_boot=android 或 android_once",
                "reboot_scheduled": False,
                "automatic_return": False,
            }
        if item_id not in ("default_boot", "android_once"):
            return None
        status, payload = self._boot_control().handle_post(body)
        if status == 200 and isinstance(payload, dict) and payload.get(
            "ok"
        ) is True:
            key = (
                "system.default_boot"
                if item_id == "default_boot"
                else "system.android_once"
            )
            try:
                contracts.validate_success(
                    key,
                    body,
                    payload,
                    self._boot_after(item_id, payload),
                )
            except contracts.ContractViolation as error:
                return 503, {
                    "ok": False,
                    "error": "screen_contract_failed",
                    "detail": str(error),
                    "reboot_scheduled": False,
                    "automatic_return": False,
                }
        return status, payload

    # ---------- notifications ----------

    def _post_notify(
        self,
        body: Any,
    ) -> tuple[int, dict[str, Any]] | None:
        if isinstance(body, dict) and body == {"id": "test"}:
            return self._notify_control().post(body)
        result = self._upstream_module().post(
            "/api/settings/notify", body
        )
        if isinstance(result, tuple) and len(result) == 2:
            return result
        return None

    # ---------- charging ----------

    def _charge_view(self) -> dict[str, Any]:
        power = self._power_control()
        raw: dict[str, Any] = {}
        rpc = getattr(power, "rpc", None)
        if rpc is not None and hasattr(rpc, "call"):
            try:
                value = rpc.call("mu300-charge", "get", {})
                if isinstance(value, dict):
                    raw = value
            except Exception:
                raw = {}
        read = power.read()
        read = read if isinstance(read, dict) else {}
        state = raw if raw.get("ok") is True else {}
        items: list[dict[str, Any]] = []
        if state:
            status_label = {
                "Not charging": "未充电",
                "Charging": "充电中",
                "Discharging": "放电中",
                "Full": "已充满",
            }.get(state.get("status"), state.get("status") or "--")
            if state.get("pending"):
                policy_label = "等待恢复受电"
            elif state.get("paused"):
                policy_label = "手动暂停"
            elif state.get("full_once"):
                policy_label = "临时充满"
            elif state.get("stopped"):
                policy_label = "已达到上限"
            elif state.get("enabled"):
                policy_label = "已启用"
            else:
                policy_label = "未启用"
            current = state.get("current_ma")
            items.extend(
                [
                    {
                        "id": "enabled",
                        "label": "充电上限",
                        "type": "toggle",
                        "value": bool(state.get("enabled")),
                        "reload": True,
                    },
                    {
                        "id": "stop",
                        "label": "停止充电于",
                        "type": "number",
                        "value": state.get("stop"),
                        "min": 50,
                        "max": 100,
                        "step": 5,
                        "unit": "%",
                        "reload": True,
                    },
                    {
                        "id": "start",
                        "label": "恢复充电于",
                        "type": "number",
                        "value": state.get("start"),
                        "min": 20,
                        "max": 95,
                        "step": 5,
                        "unit": "%",
                        "reload": True,
                    },
                    {
                        "id": "full_once",
                        "label": (
                            "正在临时充满…"
                            if state.get("full_once")
                            else "临时充满一次"
                        ),
                        "type": "action",
                        "reload": True,
                        "note": "充满或充电中持续显示 100% 两分钟后恢复原策略",
                    },
                    {
                        "id": "paused",
                        "label": "暂停充电",
                        "type": "toggle",
                        "value": bool(state.get("paused")),
                        "reload": True,
                        "note": (
                            "OTG 供电中，切回受电后恢复"
                            if state.get("pending")
                            else "关闭后恢复充电策略"
                        ),
                    },
                    {
                        "id": "battery_state",
                        "label": "电池状态",
                        "type": "info",
                        "value": status_label,
                    },
                    {
                        "id": "capacity",
                        "label": "剩余电量",
                        "type": "info",
                        "value": (
                            f"{state.get('capacity')}%"
                            if state.get("capacity") is not None
                            else "--"
                        ),
                    },
                    {
                        "id": "current",
                        "label": "电流",
                        "type": "info",
                        "value": (
                            f"{current} mA"
                            if current is not None
                            else "--"
                        ),
                    },
                    {
                        "id": "charge_policy",
                        "label": "充电策略",
                        "type": "info",
                        "value": policy_label,
                    },
                ]
            )
        else:
            items.append(
                {
                    "id": "charge_policy",
                    "label": "充电策略",
                    "type": "info",
                    "value": "硬件未就绪",
                    "note": "未检测到可用的电池或充电器节点，设置暂不可用",
                }
            )

        readable = read.get("ok") is True and read.get(
            "available"
        ) is True
        power_item = (
            read.get("item")
            if isinstance(read.get("item"), dict)
            else {}
        )
        if readable:
            items.append(
                {
                    "id": "power_on",
                    "label": "插电立即启动",
                    "type": "toggle",
                    "value": bool(read.get("value")),
                    "reload": True,
                    "note": power_item.get("note")
                    or "仅充电启动模式生效",
                }
            )
        else:
            error = str(
                read.get("error")
                or (
                    "screen_power_unavailable"
                    if read.get("ok") is not True
                    else "screen_power_boot_gate_missing"
                )
            )
            items.append(
                {
                    "id": "power_on",
                    "label": "插电立即启动",
                    "type": "info",
                    "value": "不可用",
                    "available": False,
                    "readonly": True,
                    "error": error,
                    "note": CHARGE_ERROR_NOTES.get(
                        error, "设置不可用"
                    ),
                }
            )
        view: dict[str, Any] = {
            "id": "charge",
            "label": "充电",
            "available": bool(state or readable),
            "items": items,
        }
        if read.get("error"):
            view["error"] = read["error"]
        if state:
            view["charge_policy"] = state
        return view

    @staticmethod
    def _charge_after(
        read: Mapping[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not isinstance(read, Mapping) or read.get("ok") is not True:
            return None
        readback = read.get("readback")
        if not isinstance(readback, dict):
            return None
        return {"ok": True, **readback}

    def _post_charge(
        self,
        body: Any,
    ) -> tuple[int, dict[str, Any]]:
        if not isinstance(body, dict) or body.get("id") != "power_on":
            return 400, {"ok": False, "error": "charge_invalid"}
        try:
            contracts.validate_request("charge.power_on", body)
        except contracts.ContractViolation as error:
            return 400, {
                "ok": False,
                "error": "charge_invalid",
                "detail": str(error),
            }
        power = self._power_control()
        before_read = power.read()
        before = self._charge_after(before_read)
        result = power.write(body["value"])
        result = result if isinstance(result, dict) else {}
        if result.get("ok") is True:
            readback = result.get("readback")
            after = (
                {"ok": True, **readback}
                if isinstance(readback, dict)
                else None
            )
            item = (
                dict(result.get("item"))
                if isinstance(result.get("item"), dict)
                else {}
            )
            item.update(
                {
                    "id": "power_on",
                    "label": "插电立即启动",
                    "type": "toggle",
                    "value": bool(
                        readback.get("power_on")
                        if isinstance(readback, dict)
                        else body["value"]
                    ),
                    "available": True,
                    "reload": True,
                }
            )
            if after is not None:
                try:
                    contracts.validate_success(
                        "charge.power_on",
                        body,
                        {"ok": True},
                        after,
                    )
                except contracts.ContractViolation as error:
                    return 503, {
                        "ok": False,
                        "error": "screen_contract_failed",
                        "detail": str(error),
                    }
            return 200, {
                "ok": True,
                "item": item,
                "power_on": (
                    after.get("power_on") if after else body["value"]
                ),
                "nx_gate": after.get("nx_gate") if after else None,
                "enabled": after.get("enabled") if after else None,
                "start": after.get("start") if after else None,
                "stop": after.get("stop") if after else None,
            }
        error = str(result.get("error") or "screen_power_unavailable")
        if error not in contracts.CONTRACTS["charge.power_on"].errors:
            error = "screen_power_write_failed"
        response: dict[str, Any] = {
            "ok": False,
            "error": error,
            "diagnostic": result.get("error") or error,
        }
        if "rollback" in result:
            response["rollback"] = result["rollback"]
        after_read = power.read()
        after = self._charge_after(after_read)
        if before is not None and after is not None:
            try:
                contracts.validate_failure(
                    "charge.power_on",
                    response,
                    before,
                    after,
                )
                rollback = result.get("rollback")
                rollback_ok = (
                    not isinstance(rollback, dict)
                    or rollback.get("ok") is True
                )
                response["recovery_verified"] = rollback_ok
            except contracts.ContractViolation as error_detail:
                response["recovery_verified"] = False
                response["recovery_error"] = str(error_detail)
        status = result.get("status")
        return (
            status if isinstance(status, int) and status >= 400 else 503,
            response,
        )

    # ---------- public dispatch ----------

    def get(self, path: str, query: str = "") -> dict[str, Any] | None:
        if path == "/api/settings/usb":
            return self._usb_view()
        if path == "/api/settings/system":
            return self._system_view()
        if path == "/api/settings/notify":
            return self._notify_control().view()
        if path == "/api/settings/charge":
            return self._charge_view()
        return None

    def post(
        self,
        path: str,
        body: Any,
    ) -> tuple[int, dict[str, Any]] | None:
        if path == "/api/settings/usb":
            return self._post_usb(body)
        if path == "/api/settings/system":
            return self._post_system(body)
        if path == "/api/settings/notify":
            return self._post_notify(body)
        if path == "/api/settings/charge":
            return self._post_charge(body)
        return None


_ADAPTER: ScreenSettingsAdapter | None = None


def _adapter() -> ScreenSettingsAdapter:
    global _ADAPTER
    if _ADAPTER is None:
        _ADAPTER = ScreenSettingsAdapter()
    return _ADAPTER


def get(path: str, query: str = "") -> dict[str, Any] | None:
    return _adapter().get(path, query)


def post(
    path: str,
    body: Any,
) -> tuple[int, dict[str, Any]] | None:
    return _adapter().post(path, body)


__all__ = [
    "CATEGORIES",
    "ScreenSettingsAdapter",
    "get",
    "post",
]
