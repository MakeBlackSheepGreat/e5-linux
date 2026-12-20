"""Offline response contracts for the eleven missing NX302J screen controls."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class ControlContract:
    key: str
    category: str
    item_id: str
    ui_type: str
    request_path: str
    request_required: Mapping[str, str]
    request_optional: Mapping[str, str]
    required_gate: tuple[str, ...]
    readback_required: Mapping[str, str]
    readback_optional: Mapping[str, str]
    expected_after: Mapping[str, str]
    errors: tuple[str, ...]
    recovery: str
    recovery_paths: tuple[str, ...]
    backend_owner: str
    backend_operation: str
    ui_fallback: str = ""


CONTRACTS: dict[str, ControlContract] = {
    "charge.power_on": ControlContract(
        key="charge.power_on",
        category="charge",
        item_id="power_on",
        ui_type="toggle",
        request_path="/api/settings/charge",
        request_required={"id": "literal:power_on", "value": "bool"},
        request_optional={},
        required_gate=(
            "charge get reports supported and available with enabled/start/stop before write",
            "changing power_on requires executable /etc/rc.d/S08nx-charge-mode",
            "success requires a fresh power_on/nx_gate readback from e5-charge",
        ),
        readback_required={
            "ok": "bool",
            "power_on": "bool",
            "nx_gate": "bool",
            "enabled": "bool",
            "start": "int",
            "stop": "int",
        },
        readback_optional={
            "available": "bool",
            "full_once": "bool",
            "paused": "bool",
            "pending": "bool",
            "saved": "bool",
            "reason": "string",
        },
        expected_after={
            "power_on": "$request.value",
            "nx_gate": "required:true",
        },
        errors=(
            "charge_invalid",
            "charge_threshold_order",
            "charge_unavailable",
            "charge_busy",
            "charge_save_failed",
            "charge_reload_failed",
            "charge_apply_failed",
            "charge_state_failed",
            "charge_readback_failed",
            "native_readback_failed",
            "screen_power_invalid",
            "screen_power_unsupported",
            "screen_power_unavailable",
            "screen_power_boot_gate_missing",
            "screen_power_source_conflict",
            "screen_power_policy_invalid",
            "screen_power_write_failed",
            "screen_power_readback_failed",
            "screen_power_readback_mismatch",
            "screen_power_rollback_failed",
            "screen_power_gate_restore_failed",
            "screen_contract_failed",
        ),
        recovery=(
            "snapshot enabled/start/stop/power_on/nx_gate; send one configure "
            "request with unchanged thresholds; restore the full prior policy "
            "and state file after any pre-commit or readback failure"
        ),
        recovery_paths=("enabled", "start", "stop", "power_on", "nx_gate"),
        backend_owner="charge-rpc",
        backend_operation="e5-charge.configure {enabled,start,stop,power_on}",
    ),
    "system.default_boot": ControlContract(
        key="system.default_boot",
        category="system",
        item_id="default_boot",
        ui_type="choice",
        request_path="/api/settings/system",
        request_required={
            "id": "literal:default_boot",
            "value": "enum:linux|openwrt|android",
        },
        request_optional={},
        required_gate=(
            "nxboot.status capabilities.default_openwrt is true",
            "Linux A remains unmarked and Android B remains preserved",
        ),
        readback_required={
            "ok": "bool",
            "default": "enum:openwrt|android",
            "next_boot": "enum:openwrt|android",
            "pending_android_once": "bool",
            "reboot_required": "bool",
            "reboot_scheduled": "literal_false",
            "linux_successful": "literal_false",
            "android_b_preserved": "literal_true",
        },
        readback_optional={
            "op": "enum:default_openwrt|android_switch",
            "persistent_default": "enum:openwrt|android",
            "detail": "string",
        },
        expected_after={
            "default": "$request.value",
            "next_boot": "$request.value",
            "pending_android_once": "required:false",
        },
        errors=(
            "confirmation required",
            "unknown operation",
            "boot control failed",
            "invalid boot helper reply",
            "invalid_request",
            "invalid_value",
            "boot_control_unavailable",
            "boot_control_timeout",
            "boot_control_failed",
            "boot_control_invalid_response",
            "boot_control_contract_invalid",
            "boot_control_action_contract_invalid",
            "boot_control_readback_mismatch",
            "boot_control_busy",
            "screen_contract_failed",
        ),
        recovery=(
            "reuse the nx-next-boot transaction to restore the prior intent and "
            "misc control record; never schedule or trigger reboot"
        ),
        recovery_paths=(
            "default",
            "default_intent",
            "next_boot",
            "control_hex",
            "linux_successful",
            "android_b_preserved",
        ),
        backend_owner="boot-compat",
        backend_operation="nx-next-boot default-openwrt|android-switch via ScreenBootControl",
    ),
    "system.android_once": ControlContract(
        key="system.android_once",
        category="system",
        item_id="android_once",
        ui_type="action",
        request_path="/api/settings/system",
        request_required={"id": "literal:android_once"},
        request_optional={},
        required_gate=(
            "nxboot.status capabilities.android_once_handoff is true",
            "persistent default is OpenWrt",
            "pending_android_once is false",
            "the screen adapter supplies confirm:true internally",
        ),
        readback_required={
            "ok": "bool",
            "op": "literal:android_once",
            "persistent_default": "literal:openwrt",
            "next_boot": "literal:android",
            "one_shot": "literal_true",
            "pending_android_once": "literal_true",
            "automatic_return": "literal_false",
            "return_contract": "literal:android_handoff_required",
            "reboot_required": "literal_true",
            "reboot_scheduled": "literal_false",
            "linux_successful": "literal_false",
            "android_b_preserved": "literal_true",
        },
        readback_optional={"detail": "string", "upstream_equivalent": "literal:android_switch"},
        expected_after={
            "persistent_default": "required:openwrt",
            "next_boot": "required:android",
            "pending_android_once": "required:true",
        },
        errors=(
            "confirmation required",
            "unknown operation",
            "boot control failed",
            "invalid boot helper reply",
            "invalid_request",
            "invalid_value",
            "android_once_requires_openwrt_default",
            "android_once_already_pending",
            "boot_control_unavailable",
            "boot_control_timeout",
            "boot_control_failed",
            "boot_control_invalid_response",
            "boot_control_contract_invalid",
            "boot_control_action_contract_invalid",
            "boot_control_readback_mismatch",
            "boot_control_busy",
            "screen_contract_failed",
        ),
        recovery=(
            "restore intent, page and marker as one transaction; retain a marker "
            "when cleanup cannot be proven; default_openwrt cancels a pending request"
        ),
        recovery_paths=(
            "default",
            "default_intent",
            "next_boot",
            "control_hex",
            "pending_android_once",
            "linux_successful",
            "android_b_preserved",
        ),
        backend_owner="boot-compat",
        backend_operation="nx-next-boot android-once via ScreenBootControl",
    ),
    "system.update_check": ControlContract(
        key="system.update_check",
        category="system",
        item_id="update_check",
        ui_type="action",
        request_path="/api/settings/system",
        request_required={"id": "literal:update_check"},
        request_optional={},
        required_gate=(
            "an NX302J-compatible update source is configured",
            "the update service reports a typed idle/checking/busy state",
            "the requested action performs a check and does not install an update",
        ),
        readback_required={
            "ok": "bool",
            "update.available": "bool",
            "update.supported": "bool",
            "update.checking": "bool",
        },
        readback_optional={
            "update.busy": "bool",
            "update.deferred": "bool",
            "update.error": "string",
            "update.source": "string",
        },
        expected_after={"update.supported": "required:true"},
        errors=(
            "update_unavailable",
            "update_check_failed",
            "update_timeout",
            "update_component_missing",
            "update_version_invalid",
            "update_busy",
            "task_locked",
            "update_run_unavailable",
            "update_start_failed",
        ),
        recovery=(
            "checking has no configuration side effect; clear the busy state, "
            "retain the previous update snapshot and allow an explicit retry"
        ),
        recovery_paths=("update.supported", "update.latest.version", "update.busy", "update.checking"),
        backend_owner="screen-settings update-check adapter",
        backend_operation="check-only update query or action; never apply, defer, install or reboot",
        ui_fallback=(
            "type=info with update_component_missing/update_unavailable "
            "until a compatible update source exists"
        ),
    ),
    "notify.test": ControlContract(
        key="notify.test",
        category="notify",
        item_id="test",
        ui_type="action",
        request_path="/api/settings/notify",
        request_required={"id": "literal:test"},
        request_optional={},
        required_gate=(
            "notification settings cache is loaded",
            "at least one notification channel is enabled",
            "every enabled channel reports available hardware",
            "e5-sms-notify service exists and is executable",
        ),
        readback_required={
            "ok": "literal_true",
            "accepted": "literal_true",
            "status": "literal:executed",
            "timed_out": "literal_false",
            "returncode": "int0",
            "requested_channels": "list[string]",
            "unavailable_channels": "list[string]",
            "physical_verified": "literal_false",
            "verified": "literal_false",
        },
        readback_optional={"stdout": "string", "stderr": "string", "note": "string"},
        expected_after={"status": "required:executed"},
        errors=(
            "notification_channels_disabled",
            "notification_hardware_unavailable",
            "sms_notify_service_unavailable",
            "native_test_timeout",
            "native_test_failed",
            "native_settings_unavailable",
        ),
        recovery=(
            "run no state-changing fallback; return a bounded 15-second failure, "
            "preserve notification preferences and require an explicit retry"
        ),
        recovery_paths=("status", "timed_out", "returncode"),
        backend_owner="nxupstream.py",
        backend_operation="e5-sms-notify test",
        ui_fallback="type=info with error and unavailable reason",
    ),
    "usb.usb_role": ControlContract(
        key="usb.usb_role",
        category="usb",
        item_id="usb_role",
        ui_type="choice",
        request_path="/api/settings/usb",
        request_required={"id": "literal:usb_role", "value": "enum:auto|device|host"},
        request_optional={},
        required_gate=(
            "one validated PMIC usb_role_policy or DWC3 role backend exists",
            "value appears in role_supported",
            "a non-USB management path is ready before selecting host",
        ),
        readback_required={
            "ok": "bool",
            "policy": "enum:auto|device|host",
            "role_supported": "list[string]",
            "role_pending": "literal_false",
            "role_error": "literal_false",
            "last_error": "literal:",
        },
        readback_optional={
            "role": "enum:host|device|none",
            "role_contract.readback": "literal_true",
            "role_contract.rollback": "literal_true",
        },
        expected_after={"policy": "$request.value"},
        errors=(
            "Invalid USB role request",
            "Invalid USB role",
            "Invalid boot-auto value",
            "Invalid boot-auto value: boot-time USB role is disabled to preserve USB NCM SSH",
            "USB role control is unavailable",
            "USB role is unavailable",
            "Unsafe current USB role value",
            "USB role write failed",
            "USB role readback mismatch",
            "USB role write failed; rollback failed",
            "USB role readback mismatch; rollback failed",
            "USB role helper unavailable",
        ),
        recovery=(
            "re-probe before using the target, write the previous validated role "
            "on any mismatch and verify rollback; reconnect after a USB reset"
        ),
        recovery_paths=("policy", "role_contract.boot_auto", "role_pending", "role_error"),
        backend_owner="screen-usb-role plus device-usb",
        backend_operation="device-usb set-role {role,auto:0}",
    ),
    "usb.usb_host_boot": ControlContract(
        key="usb.usb_host_boot",
        category="usb",
        item_id="usb_host_boot",
        ui_type="toggle",
        request_path="/api/settings/usb",
        request_required={"id": "literal:usb_host_boot", "value": "bool"},
        request_optional={},
        required_gate=(
            "the backend accepts auto=1 and exposes normalized role_contract.boot_auto",
            "host appears in role_supported",
            "a persistent non-USB management channel is proven",
            "the safety confirmation is recorded outside the toggle value",
        ),
        readback_required={
            "ok": "bool",
            "role_contract.boot_auto": "bool",
            "host_supported": "bool",
            "role_pending": "literal_false",
            "role_error": "literal_false",
        },
        readback_optional={"role_contract.ncm_priority": "bool"},
        expected_after={"role_contract.boot_auto": "$request.value"},
        errors=(
            "usb_host_boot_unavailable",
            "usb_host_boot_safety_gate",
            "Invalid boot-auto value",
            "Invalid boot-auto value: boot-time USB role is disabled to preserve USB NCM SSH",
            "USB role write failed",
            "USB role write failed; rollback failed",
            "USB role readback mismatch",
            "USB role readback mismatch; rollback failed",
        ),
        recovery=(
            "restore boot_auto=false and the previous role before returning; if "
            "USB NCM is lost, reconnect by Wi-Fi or serial and read device-usb get"
        ),
        recovery_paths=("role_contract.boot_auto", "policy", "role_pending", "role_error"),
        backend_owner="screen-settings USB role adapter",
        backend_operation="boot-role policy with an explicit safety gate",
        ui_fallback="type=info while auto=1 is rejected or boot_auto support is undeclared",
    ),
    "usb.usb_net_mode": ControlContract(
        key="usb.usb_net_mode",
        category="usb",
        item_id="usb_net_mode",
        ui_type="choice",
        request_path="/api/settings/usb",
        request_required={"id": "literal:usb_net_mode", "value": "enum:ncm|ecm|rndis"},
        request_optional={},
        required_gate=(
            "usb_get returns net_mode, net_scope and net_auto before write",
            "requested value appears in net_supported",
            "a non-USB management path is ready",
        ),
        readback_required={
            "ok": "bool",
            "net_mode": "enum:ncm|ecm|rndis",
            "net_scope": "enum:once|permanent",
            "net_auto": "bool",
            "net_supported": "list[string]",
            "net_policy_error": "literal_false",
        },
        readback_optional={"net_current": "string", "net_next": "string", "net_boot.mode": "string"},
        expected_after={"net_mode": "$request.value"},
        errors=(
            "usb_net_unavailable",
            "usb_net_write_failed",
            "usb_net_readback_failed",
            "unknown USB setting",
        ),
        recovery=(
            "restore the prior mode/scope/auto tuple through one set-net call and "
            "verify all three fields with usb_get"
        ),
        recovery_paths=("net_mode", "net_scope", "net_auto", "net_boot.mode"),
        backend_owner="screen-usb-network plus device-usb",
        backend_operation="device-usb set-net {mode,scope,auto}",
    ),
    "usb.usb_net_scope": ControlContract(
        key="usb.usb_net_scope",
        category="usb",
        item_id="usb_net_scope",
        ui_type="choice",
        request_path="/api/settings/usb",
        request_required={"id": "literal:usb_net_scope", "value": "enum:once|permanent"},
        request_optional={},
        required_gate=(
            "usb_get returns the current net mode and auto flag",
            "the selected net mode appears in net_supported",
            "a non-USB management path is ready for mode renegotiation",
        ),
        readback_required={
            "ok": "bool",
            "net_mode": "enum:ncm|ecm|rndis",
            "net_scope": "enum:once|permanent",
            "net_auto": "bool",
            "net_supported": "list[string]",
            "net_policy_error": "literal_false",
        },
        readback_optional={"net_boot.mode": "string"},
        expected_after={"net_scope": "$request.value"},
        errors=(
            "usb_net_unavailable",
            "usb_net_write_failed",
            "usb_net_readback_failed",
            "unknown USB setting",
        ),
        recovery=(
            "restore the prior mode/scope/auto tuple through one set-net call and "
            "verify the persisted boot mode"
        ),
        recovery_paths=("net_mode", "net_scope", "net_auto", "net_boot.mode"),
        backend_owner="screen-usb-network plus device-usb",
        backend_operation="device-usb set-net {mode,scope,auto}",
    ),
    "usb.usb_net_auto": ControlContract(
        key="usb.usb_net_auto",
        category="usb",
        item_id="usb_net_auto",
        ui_type="toggle",
        request_path="/api/settings/usb",
        request_required={"id": "literal:usb_net_auto", "value": "bool"},
        request_optional={},
        required_gate=(
            "usb_get returns the current net mode and scope",
            "the current net mode appears in net_supported",
            "a non-USB management path is ready for mode renegotiation",
        ),
        readback_required={
            "ok": "bool",
            "net_mode": "enum:ncm|ecm|rndis",
            "net_scope": "enum:once|permanent",
            "net_auto": "bool",
            "net_supported": "list[string]",
            "net_policy_error": "literal_false",
        },
        readback_optional={"net_boot.mode": "string"},
        expected_after={"net_auto": "$request.value"},
        errors=(
            "usb_net_unavailable",
            "usb_net_write_failed",
            "usb_net_readback_failed",
            "unknown USB setting",
        ),
        recovery=(
            "restore the prior mode/scope/auto tuple through one set-net call and "
            "verify the auto and boot policy fields"
        ),
        recovery_paths=("net_mode", "net_scope", "net_auto", "net_boot.mode"),
        backend_owner="screen-usb-network plus device-usb",
        backend_operation="device-usb set-net {mode,scope,auto}",
    ),
    "usb.usb_lan_auto": ControlContract(
        key="usb.usb_lan_auto",
        category="usb",
        item_id="usb_lan_auto",
        ui_type="toggle",
        request_path="/api/settings/usb",
        request_required={"id": "literal:usb_lan_auto", "value": "bool"},
        request_optional={},
        required_gate=(
            "usb_get returns the current lan_auto value",
            "the USB network function remains owned by the existing device-usb backend",
            "a non-USB management path is ready if bridge membership changes",
        ),
        readback_required={
            "ok": "bool",
            "lan_auto": "bool",
            "net_mode": "enum:ncm|ecm|rndis",
        },
        readback_optional={"net_supported": "list[string]", "net_policy_error": "bool"},
        expected_after={"lan_auto": "$request.value"},
        errors=(
            "usb_lan_auto_unavailable",
            "usb_lan_auto_write_failed",
            "usb_lan_auto_readback_failed",
            "unknown USB setting",
        ),
        recovery=(
            "write the prior lan-auto value through the same owner and verify "
            "lan_auto and bridge membership before returning success"
        ),
        recovery_paths=("lan_auto", "net_mode"),
        backend_owner="screen-usb-network plus device-usb",
        backend_operation="device-usb set-lan-auto {value}",
    ),
}


class ContractViolation(ValueError):
    pass


def _path_value(value: Any, path: str) -> tuple[bool, Any]:
    current = value
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _accepts(spec: str, value: Any) -> bool:
    if spec == "bool":
        return type(value) is bool
    if spec == "string":
        return type(value) is str
    if spec == "int":
        return type(value) is int
    if spec == "int0":
        return type(value) is int and value == 0
    if spec == "list[string]":
        return type(value) is list and all(type(item) is str for item in value)
    if spec == "literal_false":
        return value is False
    if spec == "literal_true":
        return value is True
    if spec == "literal:":
        return value == ""
    if spec.startswith("literal:"):
        return value == spec[8:]
    if spec.startswith("enum:"):
        return type(value) is str and value in spec[5:].split("|")
    return False


def _validate_fields(
    owner: Mapping[str, str],
    required: Mapping[str, str],
    optional: Mapping[str, str],
) -> None:
    for key in required:
        if key not in owner:
            raise ContractViolation(f"missing required field: {key}")
        if not _accepts(required[key], owner[key]):
            raise ContractViolation(
                f"invalid type for {key}: expected {required[key]}, got {type(owner[key]).__name__}"
            )
    unknown = set(owner) - set(required) - set(optional)
    if unknown:
        raise ContractViolation("unknown fields: " + ", ".join(sorted(unknown)))
    for key, spec in optional.items():
        if key in owner and not _accepts(spec, owner[key]):
            raise ContractViolation(
                f"invalid type for optional field {key}: expected {spec}"
            )


def get_contract(key: str) -> ControlContract:
    try:
        return CONTRACTS[key]
    except KeyError as error:
        raise ContractViolation(f"unknown control contract: {key}") from error


def validate_request(key: str, body: Mapping[str, Any]) -> None:
    contract = get_contract(key)
    if not isinstance(body, Mapping):
        raise ContractViolation("request body must be an object")
    _validate_fields(body, contract.request_required, contract.request_optional)


def validate_readback(key: str, state: Mapping[str, Any]) -> None:
    contract = get_contract(key)
    if not isinstance(state, Mapping):
        raise ContractViolation("readback must be an object")
    missing: list[str] = []
    for path, spec in contract.readback_required.items():
        present, value = _path_value(state, path)
        if not present:
            missing.append(path)
        elif not _accepts(spec, value):
            raise ContractViolation(f"invalid readback type for {path}: expected {spec}")
    if missing:
        raise ContractViolation("missing readback fields: " + ", ".join(missing))
    for path, spec in contract.readback_optional.items():
        present, value = _path_value(state, path)
        if present and not _accepts(spec, value):
            raise ContractViolation(f"invalid optional readback type for {path}: expected {spec}")


def _expected_value(expected: str, request: Mapping[str, Any], state: Mapping[str, Any]) -> Any:
    if expected.startswith("$request."):
        return request[expected[9:]]
    if expected.startswith("required:"):
        value = expected[9:]
        if value == "true":
            return True
        if value == "false":
            return False
        if value.isdigit():
            return int(value)
        return value
    return expected


def validate_success(
    key: str,
    request: Mapping[str, Any],
    response: Mapping[str, Any],
    after: Mapping[str, Any],
) -> None:
    contract = get_contract(key)
    validate_request(key, request)
    normalized_request = dict(request)
    if key == "system.default_boot" and normalized_request.get("value") == "linux":
        normalized_request["value"] = "openwrt"
    if not isinstance(response, Mapping):
        raise ContractViolation("success response must be an object")
    if response.get("ok") is not True:
        raise ContractViolation("success response must contain ok=true")
    if response.get("error") not in (None, ""):
        raise ContractViolation("success response must not contain an error")
    validate_readback(key, after)
    for path, expected in contract.expected_after.items():
        present, actual = _path_value(after, path)
        if not present:
            raise ContractViolation(f"missing expected readback field: {path}")
        wanted = _expected_value(expected, normalized_request, after)
        if actual != wanted:
            raise ContractViolation(
                f"readback mismatch for {path}: expected {wanted!r}, got {actual!r}"
            )


def validate_failure(
    key: str,
    response: Mapping[str, Any],
    before: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
) -> None:
    contract = get_contract(key)
    if not isinstance(response, Mapping):
        raise ContractViolation("failure response must be an object")
    if response.get("ok") is not False:
        raise ContractViolation("failure response must contain ok=false")
    error = response.get("error")
    if type(error) is not str or not error:
        raise ContractViolation("failure response must contain a non-empty error")
    if error not in contract.errors:
        raise ContractViolation(f"unexpected error code: {error}")
    if before is None and after is None:
        return
    if before is None or after is None:
        raise ContractViolation("both before and after states are required")
    validate_recovery(key, before, after)


def validate_recovery(key: str, before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    contract = get_contract(key)
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        raise ContractViolation("before and after recovery states must be objects")
    for path in contract.recovery_paths:
        before_present, before_value = _path_value(before, path)
        after_present, after_value = _path_value(after, path)
        if not before_present or not after_present:
            missing_state = "before" if not before_present else "after"
            raise ContractViolation(f"missing recovery field in {missing_state}: {path}")
        if before_value != after_value:
            raise ContractViolation(f"recovery mismatch for {path}")


def contract_matrix() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for contract in CONTRACTS.values():
        rows.append(
            {
                "key": contract.key,
                "required": ", ".join(contract.request_required),
                "optional": ", ".join(contract.request_optional) or "-",
                "type": contract.ui_type + ":" + contract.item_id,
                "errors": ", ".join(contract.errors),
                "readback": ", ".join(contract.readback_required),
                "recovery": contract.recovery,
            }
        )
    return rows
