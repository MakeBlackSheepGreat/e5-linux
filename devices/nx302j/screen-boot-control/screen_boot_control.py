"""Screen settings API adapter for NX302J boot-control choices.

This module owns only the two screen settings:

* ``default_boot``: choice of OpenWrt or Android as the persistent default
* ``android_once``: one-shot request for Android B with an OpenWrt default

Every mutation is delegated to the existing ``nx-next-boot`` compatibility
helper. This adapter does not read or write ``misc`` directly, does not select
boot slots, and never schedules a reboot.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any, Callable, Mapping, Sequence


HELPER_SCHEMA = "nx302j-boot-helper-v1"
PROFILE = "nx302j"
DEFAULT_HELPER = Path("/opt/e5/e5-next-boot")

LINUX_HEX = "5f61000042434142010200002f009e00000000000000000000000000fea6e768"
LINUX_CONSUMED_HEX = "5f61000042434142010200001f009e000000000000000000000000001de3ff99"
LINUX_LEGACY_HEX = "5f61000042434142010200002f001e000000000000000000000000001c4994eb"
LINUX_LEGACY_CONSUMED_HEX = "5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a"
ANDROID_HEX = "5f62000042434142010200001e009f0000000000000000000000000039be0c19"
ANDROID_CONSUMED_HEX = "5f62000042434142010200001e008f000000000000000000000000005582be7f"
ANDROID_LEGACY_HEX = "5f62000042434142010200009e009f00000000000000000000000000cd53f145"

CONTROL_CONTRACTS = {
    LINUX_HEX: {
        "next_boot": "openwrt",
        "warning": "none",
        "android_control": False,
    },
    LINUX_CONSUMED_HEX: {
        "next_boot": "android",
        "warning": "linux_trial_consumed",
        "android_control": False,
    },
    LINUX_LEGACY_HEX: {
        "next_boot": "openwrt",
        "warning": "none",
        "android_control": False,
    },
    LINUX_LEGACY_CONSUMED_HEX: {
        "next_boot": "android",
        "warning": "linux_trial_consumed",
        "android_control": False,
    },
    ANDROID_HEX: {
        "next_boot": "android",
        "warning": "none",
        "android_control": True,
    },
    ANDROID_CONSUMED_HEX: {
        "next_boot": "android",
        "warning": "none",
        "android_control": True,
    },
    ANDROID_LEGACY_HEX: {
        "next_boot": "android",
        "warning": "legacy_android_a_success_bit",
        "android_control": True,
    },
}

DEFAULT_BOOT_COMMANDS = {
    "openwrt": "default-openwrt",
    "android": "android-switch",
}
DEFAULT_BOOT_ALIASES = {
    "openwrt": "openwrt",
    "linux": "openwrt",
    "android": "android",
}
ANDROID_ONCE_COMMAND = "android-once"
ALLOWED_COMMANDS = frozenset(
    (*DEFAULT_BOOT_COMMANDS.values(), ANDROID_ONCE_COMMAND)
)

SAFE_CAPABILITIES = {
    "default_openwrt": True,
    "android_switch": True,
    "android_once_handoff": True,
    "android_once_automatic_return": False,
    "rearm": True,
    "auto_default": True,
    "reboot_scheduling": False,
    "linux_success_marking": False,
}

DEFAULT_OPENWRT_ACTION = {
    "op": "default_openwrt",
    "upstream_operation": "linux",
    "persistent_default": "openwrt",
    "next_boot": "openwrt",
}
ANDROID_SWITCH_ACTION = {
    "op": "android_switch",
    "upstream_operation": "android",
    "persistent_default": "android",
    "next_boot": "android",
}
ANDROID_ONCE_ACTION = {
    "op": "android_once",
    "upstream_operation": "android",
    "upstream_equivalent": "android_switch",
    "persistent_default": "openwrt",
    "next_boot": "android",
    "one_shot": True,
    "return_contract": "android_handoff_required",
}

ERROR_TEXT = {
    "boot_control_unavailable": "启动控制 helper 不存在",
    "boot_control_timeout": "启动控制 helper 超时",
    "boot_control_failed": "启动控制 helper 执行失败",
    "boot_control_invalid_response": "启动控制 helper 未返回单个 JSON 对象",
    "boot_control_contract_invalid": "启动控制状态不符合 NX302J 安全合同",
    "boot_control_action_contract_invalid": "启动控制写操作回复不符合安全合同",
    "boot_control_readback_mismatch": "启动控制写入后回读与请求不一致",
    "boot_control_busy": "启动控制正忙，请稍后重试",
    "invalid_request": "请求必须只包含当前设置允许的字段",
    "invalid_value": "默认启动系统只接受 openwrt 或 android",
    "android_once_requires_openwrt_default": "只有默认启动系统为 OpenWrt 时才能单次启动 Android",
    "android_once_already_pending": "已有待执行的 Android 单次启动请求",
}

Runner = Callable[[Sequence[str], float], subprocess.CompletedProcess[str]]


class BootControlError(RuntimeError):
    """A fail-closed API error with a stable code and HTTP status."""

    def __init__(self, code: str, *, status: int = 503, detail: str | None = None):
        self.code = code
        self.status = status
        self.detail = detail or ERROR_TEXT.get(code, code)
        super().__init__(self.detail)


def _default_runner(
    argv: Sequence[str], timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _failure_payload(error: BootControlError) -> dict[str, Any]:
    result = {
        "ok": False,
        "error": error.code,
        "detail": error.detail,
        "automatic_return": False,
        "reboot_scheduled": False,
    }
    if error.code == "boot_control_unavailable":
        result["available"] = False
    return result


def _error_text(payload: Mapping[str, Any]) -> str:
    for key in ("detail", "error"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value[:300]
    return ""


def validate_status(payload: Any) -> dict[str, Any]:
    """Validate a half-open guard status and return a detached copy."""

    if not isinstance(payload, dict):
        raise BootControlError("boot_control_invalid_response")
    if payload.get("ok") not in (1, True):
        code = (
            "boot_control_busy"
            if "boot control busy" in _error_text(payload)
            else "boot_control_failed"
        )
        raise BootControlError(code, detail=_error_text(payload) or None)
    if payload.get("helper_schema") != HELPER_SCHEMA:
        raise BootControlError("boot_control_contract_invalid")
    if payload.get("profile") != PROFILE:
        raise BootControlError("boot_control_contract_invalid")
    if payload.get("linux_slot") != "a" or payload.get("android_slot") != "b":
        raise BootControlError("boot_control_contract_invalid")
    if payload.get("linux_successful") is not False:
        raise BootControlError("boot_control_contract_invalid")
    if payload.get("android_b_preserved") is not True:
        raise BootControlError("boot_control_contract_invalid")
    if payload.get("bounded_trial_required") is not True:
        raise BootControlError("boot_control_contract_invalid")
    if payload.get("automatic_return") is not False:
        raise BootControlError("boot_control_contract_invalid")
    if payload.get("reboot_scheduled") is not False:
        raise BootControlError("boot_control_contract_invalid")

    default = payload.get("default")
    intent = payload.get("default_intent")
    if (
        default == "openwrt"
        and intent != "linux"
        or default == "android"
        and intent != "android"
        or default not in ("openwrt", "android")
    ):
        raise BootControlError("boot_control_contract_invalid")

    next_boot = payload.get("next_boot")
    control_hex = payload.get("control_hex")
    control = CONTROL_CONTRACTS.get(control_hex)
    if next_boot not in ("openwrt", "android") or control is None:
        raise BootControlError("boot_control_contract_invalid")
    if (
        control["next_boot"] != next_boot
        or control["warning"] != payload.get("warning")
    ):
        raise BootControlError("boot_control_contract_invalid")

    pending = payload.get("pending_android_once")
    if type(pending) is not bool:
        raise BootControlError("boot_control_contract_invalid")
    if pending:
        if (
            default != "openwrt"
            or intent != "linux"
            or next_boot != "android"
            or control["android_control"] is not True
            or payload.get("return_contract") != "android_handoff_required"
        ):
            raise BootControlError("boot_control_contract_invalid")
    elif payload.get("return_contract") != "not_applicable":
        raise BootControlError("boot_control_contract_invalid")

    if payload.get("android_once_upstream_equivalent") != "android_switch":
        raise BootControlError("boot_control_contract_invalid")
    capabilities = payload.get("capabilities")
    if not isinstance(capabilities, dict):
        raise BootControlError("boot_control_contract_invalid")
    for key, expected in SAFE_CAPABILITIES.items():
        if capabilities.get(key) is not expected:
            raise BootControlError("boot_control_contract_invalid")

    expected_reboot = (
        pending
        or next_boot == "openwrt" and default == "android"
        or next_boot == "android" and default == "openwrt"
    )
    if (
        type(payload.get("reboot_required")) is not bool
        or payload["reboot_required"] is not expected_reboot
    ):
        raise BootControlError("boot_control_contract_invalid")
    return dict(payload)


def validate_action(payload: Any, operation: str) -> dict[str, Any]:
    """Validate one of the three fixed helper mutation replies."""

    if not isinstance(payload, dict):
        raise BootControlError("boot_control_invalid_response")
    if payload.get("ok") not in (1, True):
        code = (
            "boot_control_busy"
            if "boot control busy" in _error_text(payload)
            else "boot_control_failed"
        )
        raise BootControlError(code, detail=_error_text(payload) or None)
    if payload.get("helper_schema") != HELPER_SCHEMA:
        raise BootControlError("boot_control_action_contract_invalid")
    if operation not in ("default_openwrt", "android_switch", "android_once"):
        raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("op") != operation:
        raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("linux_slot") != "a" or payload.get("android_slot") != "b":
        raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("linux_successful") is not False:
        raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("android_b_preserved") is not True:
        raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("bounded_trial_required") is not True:
        raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("automatic_return") is not False:
        raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("reboot_scheduled") is not False:
        raise BootControlError("boot_control_action_contract_invalid")

    expected: Mapping[str, Any]
    expected_reboot: bool
    if operation == "default_openwrt":
        expected = DEFAULT_OPENWRT_ACTION
        expected_reboot = False
    elif operation == "android_switch":
        expected = ANDROID_SWITCH_ACTION
        expected_reboot = True
    else:
        expected = ANDROID_ONCE_ACTION
        expected_reboot = True
    for key, value in expected.items():
        if payload.get(key) != value:
            raise BootControlError("boot_control_action_contract_invalid")
    if payload.get("reboot_required") is not expected_reboot:
        raise BootControlError("boot_control_action_contract_invalid")
    return dict(payload)


def validate_request(body: Any) -> tuple[str, str | None, str]:
    """Return ``(item_id, value, helper_command)`` after exact validation."""

    if not isinstance(body, dict) or not isinstance(body.get("id"), str):
        raise BootControlError("invalid_request", status=400)
    item_id = body["id"]
    if item_id == "default_boot":
        if set(body) != {"id", "value"}:
            raise BootControlError("invalid_request", status=400)
        value = body.get("value")
        canonical = DEFAULT_BOOT_ALIASES.get(value)
        if canonical is None:
            raise BootControlError("invalid_value", status=400)
        return item_id, canonical, DEFAULT_BOOT_COMMANDS[canonical]
    if item_id == "android_once":
        if set(body) != {"id"}:
            raise BootControlError("invalid_request", status=400)
        return item_id, None, ANDROID_ONCE_COMMAND
    raise BootControlError("invalid_request", status=400)


def _default_item(status: Mapping[str, Any]) -> dict[str, Any]:
    pending = status["pending_android_once"] is True
    note = (
        "OpenWrt 使用 Linux A 有界试启动，Linux A 的 successful 位始终为 0；"
        "Android 保留在 B 槽。写操作不会自动重启。"
    )
    if pending:
        note += " 当前已有待执行的 Android 单次启动请求；选择 OpenWrt 可取消该请求并重新武装 Linux A。"
    if status["warning"] != "none":
        note += f" helper 警告：{status['warning']}。"
    return {
        "id": "default_boot",
        "type": "choice",
        "label": "默认启动系统",
        "value": status["default"],
        "options": [
            {"value": "openwrt", "label": "OpenWrt（Linux A 有界试启动）"},
            {"value": "android", "label": "Android（B 槽回退）"},
        ],
        "confirm": True,
        "reload": True,
        "available": True,
        "note": note,
        "next_boot": status["next_boot"],
        "linux_slot": "a",
        "android_slot": "b",
        "linux_successful": False,
        "android_b_preserved": True,
        "automatic_return": False,
        "reboot_required": status["reboot_required"],
        "reboot_scheduled": False,
    }


def _android_once_item(status: Mapping[str, Any]) -> dict[str, Any]:
    pending = status["pending_android_once"] is True
    default_openwrt = status["default"] == "openwrt"
    available = default_openwrt and not pending
    if pending:
        error = "android_once_already_pending"
    elif not default_openwrt:
        error = "android_once_requires_openwrt_default"
    else:
        error = None
    note = (
        "下一次启动指向 Android B，并保留 OpenWrt 默认启动意图。"
        "进入 Android 后需要 Android 侧交接，不会自动返回 OpenWrt。"
        "此操作不会自动重启。"
    )
    if pending:
        note += " 已有待执行请求；可用“默认启动系统 → OpenWrt”取消。"
    elif not default_openwrt:
        note += " 请先把默认启动系统设为 OpenWrt。"
    item = {
        "id": "android_once",
        "type": "action" if available else "info",
        "label": "单次启动 Android",
        "confirm": True,
        "reload": True,
        "available": available,
        "note": note,
        "one_shot": True,
        "persistent": False,
        "sets_default_boot": False,
        "pending_android_once": pending,
        "automatic_return": False,
        "return_contract": "android_handoff_required",
        "reboot_required": True,
        "reboot_scheduled": False,
        "linux_successful": False,
        "android_b_preserved": True,
    }
    if not available:
        item["value"] = "不可用"
    if error:
        item["error"] = error
    return item


def unavailable_items(error: BootControlError) -> list[dict[str, Any]]:
    common = {
        "type": "info",
        "value": "不可用",
        "available": False,
        "error": error.code,
        "note": error.detail,
        "automatic_return": False,
        "reboot_scheduled": False,
    }
    return [
        {"id": "default_boot", "label": "默认启动系统", **common},
        {"id": "android_once", "label": "单次启动 Android", **common},
    ]


def machine_contract() -> dict[str, Any]:
    """Return the integration contract in JSON-serialisable form."""

    return {
        "schema": "nx302j-screen-boot-control-v1",
        "read": {
            "method": "GET",
            "path": "/api/settings/system",
            "source": "nx-next-boot status --json",
            "items": ["default_boot", "android_once"],
        },
        "write": {
            "method": "POST",
            "path": "/api/settings/system",
            "requests": {
                "default_boot": {
                    "openwrt": "default-openwrt",
                    "linux": "default-openwrt",
                    "android": "android-switch",
                },
                "android_once": "android-once",
            },
        },
        "readback": {
            "default_boot": {
                "openwrt": {
                    "default": "openwrt",
                    "next_boot": "openwrt",
                    "pending_android_once": False,
                },
                "android": {
                    "default": "android",
                    "next_boot": "android",
                },
            },
            "android_once": {
                "default": "openwrt",
                "next_boot": "android",
                "pending_android_once": True,
                "return_contract": "android_handoff_required",
            },
            "always": {
                "linux_slot": "a",
                "android_slot": "b",
                "linux_successful": False,
                "android_b_preserved": True,
                "automatic_return": False,
                "reboot_scheduled": False,
            },
        },
        "restore": {
            "openwrt": "default-openwrt",
            "android": "android-switch",
            "cancel_android_once": "default-openwrt",
            "scope": "persistent default intent through the existing helper transaction",
        },
        "forbidden": [
            "direct misc access",
            "slot selection commands",
            "reboot scheduling",
            "poweroff",
            "fastboot",
            "automatic Android return claim",
        ],
    }


class ScreenBootControl:
    """Thin read/write/readback/restore API over ``nx-next-boot``."""

    def __init__(
        self,
        helper: str | Path = DEFAULT_HELPER,
        runner: Runner | None = None,
        *,
        status_timeout: float = 5.0,
        action_timeout: float = 20.0,
    ):
        self.helper = Path(helper)
        self.runner = runner or _default_runner
        self.status_timeout = status_timeout
        self.action_timeout = action_timeout

    def _invoke(self, args: Sequence[str], timeout: float) -> dict[str, Any]:
        if not self.helper.is_file():
            raise BootControlError("boot_control_unavailable")
        argv = [str(self.helper), *args]
        try:
            proc = self.runner(argv, timeout)
        except FileNotFoundError as error:
            raise BootControlError("boot_control_unavailable") from error
        except subprocess.TimeoutExpired as error:
            raise BootControlError("boot_control_timeout") from error
        except OSError as error:
            raise BootControlError("boot_control_unavailable") from error
        try:
            payload = json.loads(proc.stdout)
        except (TypeError, ValueError) as error:
            raise BootControlError("boot_control_invalid_response") from error
        if proc.returncode:
            text = _error_text(payload) if isinstance(payload, dict) else ""
            code = (
                "boot_control_busy"
                if "boot control busy" in text
                else "boot_control_failed"
            )
            raise BootControlError(code, detail=text or None)
        if not isinstance(payload, dict):
            raise BootControlError("boot_control_invalid_response")
        return payload

    def status(self) -> dict[str, Any]:
        return validate_status(
            self._invoke(("status", "--json"), self.status_timeout)
        )

    def read_view(self) -> dict[str, Any]:
        """Return the two screen items and a compact status, fail closed."""

        try:
            status = self.status()
        except BootControlError as error:
            return {
                "ok": False,
                "error": error.code,
                "detail": error.detail,
                "items": unavailable_items(error),
            }
        return {
            "ok": True,
            "items": [_default_item(status), _android_once_item(status)],
            "boot": status,
        }

    def _check_preconditions(
        self, item_id: str, before: Mapping[str, Any]
    ) -> None:
        if item_id != "android_once":
            return
        if before["default"] != "openwrt":
            raise BootControlError(
                "android_once_requires_openwrt_default", status=409
            )
        if before["pending_android_once"]:
            raise BootControlError("android_once_already_pending", status=409)

    @staticmethod
    def _verify_readback(
        item_id: str,
        value: str | None,
        after: Mapping[str, Any],
    ) -> None:
        if item_id == "default_boot":
            expected_default = value
            expected_next = value
            expected_pending = False
        else:
            expected_default = "openwrt"
            expected_next = "android"
            expected_pending = True
        if (
            after["default"] != expected_default
            or after["next_boot"] != expected_next
            or after["pending_android_once"] is not expected_pending
        ):
            raise BootControlError("boot_control_readback_mismatch")
        if item_id == "android_once":
            if after["return_contract"] != "android_handoff_required":
                raise BootControlError("boot_control_readback_mismatch")

    def handle_post(self, body: Any) -> tuple[int, dict[str, Any]]:
        """Handle one of the two screen POST requests."""

        try:
            item_id, value, command = validate_request(body)
            before = self.status()
            self._check_preconditions(item_id, before)
            operation = (
                "default_openwrt"
                if command == "default-openwrt"
                else "android_switch"
                if command == "android-switch"
                else "android_once"
            )
            action = validate_action(
                self._invoke((command,), self.action_timeout), operation
            )
            after = self.status()
            self._verify_readback(item_id, value, after)
            item = (
                _default_item(after)
                if item_id == "default_boot"
                else _android_once_item(after)
            )
            return 200, {
                "ok": True,
                "item": item,
                "boot": after,
                "operation": action["op"],
                "reboot_required": action["reboot_required"],
                "reboot_scheduled": False,
                "automatic_return": False,
                "return_contract": after["return_contract"],
            }
        except BootControlError as error:
            return error.status, _failure_payload(error)

    def restore_default(self, target: str | Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Restore a recorded default through the same fixed safe actions.

        The helper owns transactional rollback after an interrupted write. This
        method is an explicit caller-initiated restoration to a known default.
        ``openwrt`` also cancels a pending one-shot Android request.
        """

        value = target.get("default") if isinstance(target, Mapping) else target
        value = DEFAULT_BOOT_ALIASES.get(value)
        if value is None:
            error = BootControlError("invalid_value", status=400)
            return error.status, _failure_payload(error)
        return self.handle_post({"id": "default_boot", "value": value})


__all__ = [
    "ALLOWED_COMMANDS",
    "ANDROID_ONCE_COMMAND",
    "BootControlError",
    "CONTROL_CONTRACTS",
    "DEFAULT_BOOT_ALIASES",
    "DEFAULT_BOOT_COMMANDS",
    "DEFAULT_HELPER",
    "ERROR_TEXT",
    "HELPER_SCHEMA",
    "PROFILE",
    "SAFE_CAPABILITIES",
    "ScreenBootControl",
    "machine_contract",
    "unavailable_items",
    "validate_action",
    "validate_request",
    "validate_status",
]
