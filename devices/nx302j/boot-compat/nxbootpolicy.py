"""Read-only boot-control preflight policy for NX302J.

NX302J keeps Android on slot B and reserves slot A for a bounded Linux trial.
This module evaluates an already captured 32-byte Unisoc ``bootloader_control``
block, or a misc prefix containing it at offset ``0x800``.  It performs no file,
partition, USB, command, reboot, or slot operations and never constructs a
replacement block.

The policy follows the project rules recorded in ``AGENTS.md`` section 6 and the
UFS porting recovery sequence:

* structure, BCAB magic, version 1, two slots, valid suffix, and CRC32;
* Linux trial on A with ``successful=0``, ``tries=2``, and priority above B;
* Android fallback on B with ``tries=1`` and lower priority; the canonical
  upstream-preserving template keeps Android B ``successful=1`` while legacy
  blocks with a cleared B success bit remain readable;
* Android template on B with ``successful=1``, priority above A, and both slot
  try counters at 1.  A may also be marked successful, as in the device's
  known-good ``9e/9f`` rollback block.

``android_once`` is exposed as one-shot semantics only.  It is never treated as a
persistent default-boot setting, and this module provides no action that changes
either setting.
"""

from __future__ import annotations

from dataclasses import dataclass
import struct
from typing import Any
import zlib


PROFILE = "nx302j"
ANDROID_SLOT = "b"
LINUX_SLOT = "a"
HELPER_SCHEMA = "nx302j-boot-helper-v1"

BOOTLOADER_CONTROL_OFFSET = 0x800
BOOTLOADER_CONTROL_SIZE = 32
MISC_PREFIX_MINIMUM_SIZE = BOOTLOADER_CONTROL_OFFSET + BOOTLOADER_CONTROL_SIZE

CONTROL_VERSION = 1
CONTROL_SLOT_COUNT = 2

TRIAL_SLOT_TRIES = 2
TRIAL_FALLBACK_TRIES = 1
ANDROID_TEMPLATE_SLOT_TRIES = 1

_BYTES_TYPES = (bytes, bytearray, memoryview)
_VALID_SUFFIXES = {
    "_a": b"_a\0\0",
    "_b": b"_b\0\0",
}

_REASON_LABELS: dict[str, str] = {
    "unsupported_board": "当前策略仅适用于 NX302J",
    "input_type_invalid": "输入必须是 bytes、bytearray 或 memoryview",
    "control_input_length_invalid": "输入长度必须为 32 字节控制块，或至少 2080 字节的 misc 头部",
    "control_magic_invalid": "BCAB 魔数不匹配",
    "control_version_unsupported": "控制块版本必须为 1",
    "control_slot_count_invalid": "槽位数量必须为 2",
    "control_crc_mismatch": "CRC32 校验不匹配",
    "control_suffix_invalid": "槽位后缀必须为 _a 或 _b，并使用两个 NUL 结尾",
    "trial_suffix_mismatch": "试启动控制块后缀必须为 _a",
    "trial_target_successful": "Linux A 槽必须清除 successful 位",
    "trial_target_tries_invalid": "Linux A 槽 tries 必须为 2",
    "trial_fallback_successful": "Android B 回退槽必须清除 successful 位",
    "trial_fallback_tries_invalid": "Android B 回退槽 tries 必须为 1",
    "trial_priority_invalid": "Linux A 槽优先级必须高于 Android B 回退槽",
    "android_suffix_mismatch": "Android 模板后缀必须为 _b",
    "android_slot_not_successful": "Android B 槽必须标记 successful",
    "android_slot_tries_invalid": "Android B 槽 tries 必须为 1",
    "android_other_slot_tries_invalid": "Android A 槽 tries 必须为 1",
    "android_priority_invalid": "Android B 槽优先级必须高于 A 槽",
}

_WARNING_LABELS: dict[str, str] = {
    "android_other_slot_successful": (
        "Android A 槽也标记为 successful，B 槽当前凭更高优先级被选中，"
        "后续试启动前必须清除双槽 successful 位"
    ),
}

_CAPABILITIES: dict[str, bool] = {
    "read_only": True,
    "write_supported": False,
    "device_access": False,
    "partition_access": False,
    "slot_commands": False,
    "persistent_default_control": False,
    "android_once_control": False,
}

_HELPER_CAPABILITIES: dict[str, bool] = {
    "read_status": True,
    "default_openwrt": True,
    "android_switch": True,
    "android_once_handoff": True,
    "android_once_automatic_return": False,
    "rearm": True,
    "auto_default": True,
    "reboot_scheduling": False,
    "linux_success_marking": False,
}

_TRIAL_CONSTRAINTS: dict[str, Any] = {
    "suffix": "_a",
    "target": {
        "slot": "a",
        "successful": False,
        "tries": TRIAL_SLOT_TRIES,
        "priority_higher_than": "b",
    },
    "fallback": {
        "slot": "b",
        "successful": "allowed",
        "tries": TRIAL_FALLBACK_TRIES,
        "priority_lower_than": "a",
    },
    "version": CONTROL_VERSION,
    "slot_count": CONTROL_SLOT_COUNT,
    "crc32": "required",
}

_ANDROID_TEMPLATE_CONSTRAINTS: dict[str, Any] = {
    "suffix": "_b",
    "android": {
        "slot": "b",
        "successful": True,
        "tries": ANDROID_TEMPLATE_SLOT_TRIES,
        "priority_higher_than": "a",
    },
    "other": {
        "slot": "a",
        "successful": "allowed",
        "tries": ANDROID_TEMPLATE_SLOT_TRIES,
    },
    "version": CONTROL_VERSION,
    "slot_count": CONTROL_SLOT_COUNT,
    "crc32": "required",
}

__all__ = [
    "ANDROID_SLOT",
    "BOOTLOADER_CONTROL_OFFSET",
    "BOOTLOADER_CONTROL_SIZE",
    "HELPER_SCHEMA",
    "LINUX_SLOT",
    "PROFILE",
    "TRIAL_FALLBACK_TRIES",
    "TRIAL_SLOT_TRIES",
    "android_once_semantics",
    "current_boot_state",
    "decode_boot_control",
    "helper_contract",
    "project_helper_status",
    "preflight_android_template",
    "preflight_boot_control",
    "preflight_trial_boot",
    "settings_boot_view",
]


@dataclass(frozen=True, slots=True)
class _SlotMetadata:
    raw: int
    successful: bool
    tries: int
    priority: int
    verity_corrupted: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "raw_hex": f"{self.raw:02x}",
            "successful": self.successful,
            "tries": self.tries,
            "priority": self.priority,
            "verity_corrupted": self.verity_corrupted,
        }


def _capabilities() -> dict[str, bool]:
    return dict(_CAPABILITIES)


def helper_contract() -> dict[str, Any]:
    """Return the fixed NX302J boot-helper contract as a fresh dict."""

    return {
        "schema": HELPER_SCHEMA,
        "profile": PROFILE,
        "slots": {"linux": LINUX_SLOT, "android": ANDROID_SLOT},
        "misc": {
            "access": "first_page_only",
            "page_size": 4096,
            "control_offset": BOOTLOADER_CONTROL_OFFSET,
            "control_size": BOOTLOADER_CONTROL_SIZE,
        },
        "capabilities": dict(_HELPER_CAPABILITIES),
        "upstream": {
            "default_openwrt": "linux",
            "android_switch": "android",
            "android_once_equivalent": "android_switch",
            "android_once_automatic_return": False,
        },
    }


def project_helper_status(
    payload: Any,
    *,
    available: bool = True,
    transport_error: str | None = None,
) -> dict[str, Any]:
    """Validate a helper status reply and project it for UI and RPC clients.

    This function stays pure. Callers own the read-only helper invocation. A
    malformed reply, a dangerous capability claim, or a transport failure makes
    all settings actions unavailable.
    """

    error = None
    if not available:
        error = transport_error or "boot_control_unavailable"
    elif not isinstance(payload, dict):
        error = "boot_control_invalid_response"
    elif payload.get("ok") not in (1, True):
        error = "boot_control_failed"
    elif payload.get("profile") != PROFILE:
        error = "boot_control_profile_mismatch"
    elif payload.get("default") not in ("openwrt", "android"):
        error = "boot_control_default_invalid"
    elif payload.get("default_intent") not in ("linux", "android", "unknown"):
        error = "boot_control_intent_invalid"
    elif payload.get("next_boot") not in ("openwrt", "android", "unknown"):
        error = "boot_control_next_invalid"
    elif payload.get("linux_slot") != LINUX_SLOT or payload.get("android_slot") != ANDROID_SLOT:
        error = "boot_control_slot_contract_invalid"
    elif payload.get("linux_successful") is not False:
        error = "boot_control_linux_success_claim"
    elif payload.get("android_b_preserved") is not True:
        error = "boot_control_android_fallback_unproven"
    elif payload.get("bounded_trial_required") is not True:
        error = "boot_control_bounded_trial_not_required"
    elif payload.get("automatic_return") is not False:
        error = "boot_control_automatic_return_unsupported"
    elif payload.get("reboot_scheduled") is not False:
        error = "boot_control_reboot_scheduling_forbidden"
    elif type(payload.get("pending_android_once")) is not bool:
        error = "boot_control_pending_invalid"
    elif payload.get("return_contract") not in (
        "not_applicable",
        "android_handoff_required",
    ):
        error = "boot_control_return_contract_invalid"
    elif (
        payload.get("pending_android_once") is True
        and payload.get("return_contract") != "android_handoff_required"
    ):
        error = "boot_control_handoff_contract_missing"

    safe = error is None
    data = payload if isinstance(payload, dict) else {}
    default = data.get("default") if safe else None
    next_boot = data.get("next_boot") if safe else None
    default_label = {
        "openwrt": "OpenWrt",
        "android": "Android",
    }.get(default)
    next_boot_label = {
        "openwrt": "OpenWrt",
        "android": "Android",
        "unknown": "未知",
    }.get(next_boot)
    warning = data.get("warning") if isinstance(data.get("warning"), str) else None
    pending = data.get("pending_android_once") is True if safe else False
    reboot_required = data.get("reboot_required") is True if safe else False
    capabilities = dict(_HELPER_CAPABILITIES)
    if not safe:
        for key in (
            "read_status",
            "default_openwrt",
            "android_switch",
            "android_once_handoff",
            "rearm",
            "auto_default",
        ):
            capabilities[key] = False

    return {
        "id": "nx_boot_helper",
        "schema": HELPER_SCHEMA,
        "profile": PROFILE,
        "available": bool(available),
        "ok": safe,
        "error": error,
        "default": default,
        "default_intent": data.get("default_intent") if safe else None,
        "default_label": default_label,
        "next_boot": next_boot,
        "next_boot_label": next_boot_label,
        "warning": warning,
        "pending_android_once": pending,
        "automatic_return": False,
        "return_contract": (
            data.get("return_contract")
            if pending
            else "not_applicable"
        ),
        "android_once_supported": False,
        "android_once_handoff_supported": safe,
        "android_once_upstream_equivalent": "android_switch",
        "reboot_required": reboot_required,
        "reboot_scheduled": False,
        "linux_slot": LINUX_SLOT,
        "android_slot": ANDROID_SLOT,
        "linux_successful": False,
        "android_b_preserved": safe,
        "bounded_trial_required": True,
        "control_hex": data.get("control_hex") if safe else None,
        "capabilities": capabilities,
        "contract": helper_contract(),
    }


def _constraints(template: str | None) -> dict[str, Any] | None:
    if template == "trial":
        return {
            "suffix": _TRIAL_CONSTRAINTS["suffix"],
            "target": dict(_TRIAL_CONSTRAINTS["target"]),
            "fallback": dict(_TRIAL_CONSTRAINTS["fallback"]),
            "version": _TRIAL_CONSTRAINTS["version"],
            "slot_count": _TRIAL_CONSTRAINTS["slot_count"],
            "crc32": _TRIAL_CONSTRAINTS["crc32"],
        }
    if template == "android_template":
        return {
            "suffix": _ANDROID_TEMPLATE_CONSTRAINTS["suffix"],
            "android": dict(_ANDROID_TEMPLATE_CONSTRAINTS["android"]),
            "other": dict(_ANDROID_TEMPLATE_CONSTRAINTS["other"]),
            "version": _ANDROID_TEMPLATE_CONSTRAINTS["version"],
            "slot_count": _ANDROID_TEMPLATE_CONSTRAINTS["slot_count"],
            "crc32": _ANDROID_TEMPLATE_CONSTRAINTS["crc32"],
        }
    return None


def _empty_structure() -> dict[str, Any]:
    return {
        "ok": False,
        "magic_ok": None,
        "magic_hex": None,
        "version": None,
        "version_ok": None,
        "slot_count_raw": None,
        "slot_count": None,
        "slot_count_ok": None,
        "crc_ok": None,
        "stored_crc32": None,
        "computed_crc32": None,
        "stored_crc32_hex": None,
        "computed_crc32_hex": None,
        "suffix": None,
        "suffix_raw_hex": None,
        "suffix_ok": None,
    }


def _reason_details(codes: list[str]) -> list[dict[str, str]]:
    return [{"code": code, "label": _REASON_LABELS.get(code, code)} for code in codes]


def _warning_details(codes: list[str]) -> list[dict[str, str]]:
    return [
        {"code": code, "label": _WARNING_LABELS.get(code, code)}
        for code in codes
    ]


def android_once_semantics() -> dict[str, Any]:
    """Return the one-shot semantics of ``android_once`` as a fresh dict.

    The action is deliberately not represented as a persistent setting and is
    not implemented by this read-only module.
    """

    return {
        "id": "android_once",
        "label": "一次性切换到 Android",
        "semantics": "one_shot",
        "one_shot": True,
        "persistent": False,
        "sets_default_boot": False,
        "changes_persistent_setting": False,
        "action_implemented": False,
        "read_only": True,
        "note": (
            "android_once 仅表示一次性启动动作，不计作持久默认启动设置。"
            "本模块只说明语义，不执行切换、重启或任何写入。"
        ),
    }


def _normalize_board(board: Any) -> str:
    if not isinstance(board, str):
        return ""
    return board.strip().lower()


def _extract_source(
    source: Any,
) -> tuple[bytes | None, dict[str, Any], str | None]:
    source_info: dict[str, Any] = {
        "kind": None,
        "input_length": None,
        "offset": None,
        "block_size": None,
    }
    if not isinstance(source, _BYTES_TYPES):
        return None, source_info, "input_type_invalid"

    try:
        data = bytes(source)
    except (TypeError, ValueError):
        return None, source_info, "input_type_invalid"

    length = len(data)
    source_info["input_length"] = length
    if length == BOOTLOADER_CONTROL_SIZE:
        source_info.update(
            kind="control_block",
            offset=0,
            block_size=BOOTLOADER_CONTROL_SIZE,
        )
        return data, source_info, None
    if length >= MISC_PREFIX_MINIMUM_SIZE:
        block = data[
            BOOTLOADER_CONTROL_OFFSET:
            BOOTLOADER_CONTROL_OFFSET + BOOTLOADER_CONTROL_SIZE
        ]
        source_info.update(
            kind="misc_prefix",
            offset=BOOTLOADER_CONTROL_OFFSET,
            block_size=BOOTLOADER_CONTROL_SIZE,
        )
        return block, source_info, None
    return None, source_info, "control_input_length_invalid"


def _decode_raw_block(raw: bytes) -> dict[str, Any]:
    suffix_raw = raw[:4]
    suffix = None
    for name, expected in _VALID_SUFFIXES.items():
        if suffix_raw == expected:
            suffix = name
            break

    magic_raw = raw[4:8]
    version = raw[8]
    slot_count_raw = raw[9]
    slot_count = slot_count_raw & 0x07
    stored_crc32 = struct.unpack_from("<I", raw, 28)[0]
    computed_crc32 = zlib.crc32(raw[:28]) & 0xFFFFFFFF

    slot_a = _SlotMetadata(
        raw=raw[12],
        successful=bool(raw[12] & 0x80),
        tries=(raw[12] >> 4) & 0x07,
        priority=raw[12] & 0x0F,
        verity_corrupted=bool(raw[13] & 0x01),
    )
    slot_b = _SlotMetadata(
        raw=raw[14],
        successful=bool(raw[14] & 0x80),
        tries=(raw[14] >> 4) & 0x07,
        priority=raw[14] & 0x0F,
        verity_corrupted=bool(raw[15] & 0x01),
    )

    reasons: list[str] = []
    magic_ok = magic_raw == b"BCAB"
    version_ok = version == CONTROL_VERSION
    slot_count_ok = slot_count == CONTROL_SLOT_COUNT
    crc_ok = stored_crc32 == computed_crc32
    suffix_ok = suffix is not None

    if not magic_ok:
        reasons.append("control_magic_invalid")
    if not version_ok:
        reasons.append("control_version_unsupported")
    if not slot_count_ok:
        reasons.append("control_slot_count_invalid")
    if not crc_ok:
        reasons.append("control_crc_mismatch")
    if not suffix_ok:
        reasons.append("control_suffix_invalid")

    structure = {
        "ok": not reasons,
        "magic_ok": magic_ok,
        "magic_hex": magic_raw.hex(),
        "version": version,
        "version_ok": version_ok,
        "slot_count_raw": slot_count_raw,
        "slot_count": slot_count,
        "slot_count_ok": slot_count_ok,
        "crc_ok": crc_ok,
        "stored_crc32": stored_crc32,
        "computed_crc32": computed_crc32,
        "stored_crc32_hex": f"{stored_crc32:08x}",
        "computed_crc32_hex": f"{computed_crc32:08x}",
        "suffix": suffix,
        "suffix_raw_hex": suffix_raw.hex(),
        "suffix_ok": suffix_ok,
    }
    slots = {
        "a": slot_a.as_dict(),
        "b": slot_b.as_dict(),
    }
    return {
        "structure": structure,
        "slots": slots,
        "raw_hex": raw.hex(),
        "reasons": reasons,
    }


def decode_boot_control(
    source: Any,
    *,
    board: str = PROFILE,
) -> dict[str, Any]:
    """Decode a control block or misc prefix without writing anything.

    A 32-byte input is treated as the control block itself.  Inputs of at least
    2080 bytes are treated as a misc prefix and read at offsets 2048 through
    2079.  Other lengths are rejected with a structured reason.
    """

    normalized_board = _normalize_board(board)
    supported = normalized_board == PROFILE
    raw, source_info, extraction_reason = _extract_source(source)

    reasons: list[str] = []
    if not supported:
        reasons.append("unsupported_board")

    if raw is None:
        structure = _empty_structure()
        slots = None
        raw_hex = None
        structure_reasons: list[str] = []
        if extraction_reason is not None:
            reasons.append(extraction_reason)
            structure_reasons.append(extraction_reason)
    else:
        decoded = _decode_raw_block(raw)
        structure = decoded["structure"]
        slots = decoded["slots"]
        raw_hex = decoded["raw_hex"]
        structure_reasons = list(decoded["reasons"])
        reasons.extend(structure_reasons)

    structure_ok = raw is not None and not structure_reasons
    return {
        "id": "nx302j_boot_control",
        "profile": PROFILE,
        "board": normalized_board,
        "supported": supported,
        "available": raw is not None,
        "ok": not reasons,
        "structure_ok": structure_ok,
        "read_only": True,
        "write_supported": False,
        "capabilities": _capabilities(),
        "reasons": reasons,
        "reason_details": _reason_details(reasons),
        "source": source_info,
        "structure": structure,
        "slots": slots,
        "raw_hex": raw_hex,
        "android_once": android_once_semantics(),
    }


def _slot_text(slots: dict[str, Any] | None) -> str | None:
    if not slots:
        return None
    parts = []
    for name in ("a", "b"):
        slot = slots[name]
        parts.append(
            f"{name.upper()}=0x{slot['raw']:02x}"
            f"（successful={int(slot['successful'])}, "
            f"tries={slot['tries']}, priority={slot['priority']}）"
        )
    return "，".join(parts)


def _compose_summary(
    status: str,
    template: str | None,
    reasons: list[str],
) -> str:
    labels = [_REASON_LABELS.get(code, code) for code in reasons]
    joined = "，".join(labels)
    if status == "unsupported":
        return "当前策略仅适用于 NX302J。"
    if status == "unavailable":
        return f"控制块不可用，{joined}。"
    if status == "control_block_invalid":
        return f"控制块无效，{joined}。"
    if status == "trial_ready":
        return (
            "试启动预检通过，Linux A 槽 successful=0 且 tries=2，"
            "Android B 保留为低优先级回退槽，CRC32 有效。"
        )
    if status == "android_template_ready":
        return (
            "Android 模板预检通过，后缀为 _b，B 槽标记 successful 且优先级高于 A 槽，"
            "双槽 tries=1，CRC32 有效。"
        )
    if status == "trial_blocked":
        return f"试启动预检未通过，{joined}。"
    if status == "android_template_blocked":
        return f"Android 模板预检未通过，{joined}。"
    prefix = "当前控制块预检未通过" if template is None else "预检未通过"
    return f"{prefix}，{joined}。"


def _evaluate_decoded(
    decoded: dict[str, Any],
    template: str | None,
    *,
    current: bool,
) -> dict[str, Any]:
    supported = decoded["supported"]
    available = decoded["available"]
    structure_ok = decoded["structure_ok"]
    reasons = list(decoded["reasons"])
    warnings: list[str] = []

    trusted = bool(supported and available and structure_ok and template is not None)
    if trusted:
        slots = decoded["slots"]
        slot_a = slots["a"]
        slot_b = slots["b"]
        suffix = decoded["structure"]["suffix"]

        if template == "trial":
            if suffix != "_a":
                reasons.append("trial_suffix_mismatch")
            if slot_a["successful"]:
                reasons.append("trial_target_successful")
            if slot_a["tries"] != TRIAL_SLOT_TRIES:
                reasons.append("trial_target_tries_invalid")
            if slot_b["tries"] != TRIAL_FALLBACK_TRIES:
                reasons.append("trial_fallback_tries_invalid")
            if slot_a["priority"] <= slot_b["priority"]:
                reasons.append("trial_priority_invalid")
        elif template == "android_template":
            if suffix != "_b":
                reasons.append("android_suffix_mismatch")
            if not slot_b["successful"]:
                reasons.append("android_slot_not_successful")
            if slot_b["tries"] != ANDROID_TEMPLATE_SLOT_TRIES:
                reasons.append("android_slot_tries_invalid")
            if slot_a["tries"] != ANDROID_TEMPLATE_SLOT_TRIES:
                reasons.append("android_other_slot_tries_invalid")
            if slot_b["priority"] <= slot_a["priority"]:
                reasons.append("android_priority_invalid")
            if slot_a["successful"]:
                warnings.append("android_other_slot_successful")

    if not supported:
        status = "unsupported"
        value = "策略不可用"
    elif not available:
        status = "unavailable"
        value = "控制块不可用"
    elif not structure_ok:
        status = "control_block_invalid"
        value = "控制块无效"
    elif template == "trial":
        if reasons:
            status = "trial_blocked"
            value = "试启动预检未通过"
        else:
            status = "trial_ready"
            value = "试启动预检通过"
    elif template == "android_template":
        if reasons:
            status = "android_template_blocked"
            value = "Android 模板预检未通过"
        else:
            status = "android_template_ready"
            value = "Android 模板预检通过"
    else:
        status = "control_block_invalid"
        value = "控制块无效"

    if current:
        mode = "current"
        action = "current_boot_state"
        title = "NX302J 当前启动控制块"
        label = "当前启动控制块"
        detected_mode = template if structure_ok and template is not None else None
    else:
        mode = template or "unknown"
        action = (
            "preflight_trial_boot"
            if template == "trial"
            else "preflight_android_template"
        )
        title = (
            "NX302J 试启动预检"
            if template == "trial"
            else "NX302J Android 模板预检"
        )
        label = (
            "Linux 试启动控制块"
            if template == "trial"
            else "Android 模板控制块"
        )
        detected_mode = None

    reason_details = _reason_details(reasons)
    warning_details = _warning_details(warnings)
    return {
        "id": "nx302j_boot_preflight",
        "profile": PROFILE,
        "board": decoded["board"],
        "supported": supported,
        "available": available,
        "ok": not reasons,
        "ready": not reasons,
        "read_only": True,
        "write_supported": False,
        "capabilities": _capabilities(),
        "action": action,
        "mode": mode,
        "template": template,
        "detected_mode": detected_mode,
        "title": title,
        "label": label,
        "status": status,
        "value": value,
        "summary": _compose_summary(status, template, reasons),
        "reasons": reasons,
        "reason_labels": [item["label"] for item in reason_details],
        "reason_details": reason_details,
        "warnings": warnings,
        "warning_labels": [item["label"] for item in warning_details],
        "warning_details": warning_details,
        "constraints": _constraints(template),
        "source": dict(decoded["source"]),
        "structure": dict(decoded["structure"]),
        "slots": decoded["slots"],
        "raw_hex": decoded["raw_hex"],
        "android_once": android_once_semantics(),
    }


def preflight_trial_boot(
    source: Any,
    *,
    board: str = PROFILE,
) -> dict[str, Any]:
    """Run the read-only NX302J Linux trial preflight."""

    decoded = decode_boot_control(source, board=board)
    return _evaluate_decoded(decoded, "trial", current=False)


def preflight_android_template(
    source: Any,
    *,
    board: str = PROFILE,
) -> dict[str, Any]:
    """Run the read-only NX302J Android rollback-template preflight."""

    decoded = decode_boot_control(source, board=board)
    return _evaluate_decoded(decoded, "android_template", current=False)


def current_boot_state(
    source: Any,
    *,
    board: str = PROFILE,
) -> dict[str, Any]:
    """Infer the current block role from its suffix and preflight it."""

    decoded = decode_boot_control(source, board=board)
    template: str | None = None
    if decoded["structure_ok"]:
        suffix = decoded["structure"]["suffix"]
        if suffix == "_a":
            template = "trial"
        elif suffix == "_b":
            template = "android_template"
    return _evaluate_decoded(decoded, template, current=True)


def preflight_boot_control(
    source: Any,
    *,
    mode: str = "current",
    board: str = PROFILE,
) -> dict[str, Any]:
    """Dispatch to ``current``, ``trial``, or ``android_template`` preflight."""

    if mode == "current":
        return current_boot_state(source, board=board)
    if mode == "trial":
        return preflight_trial_boot(source, board=board)
    if mode == "android_template":
        return preflight_android_template(source, board=board)
    raise ValueError("mode must be current, trial, or android_template")


def _display_note(report: dict[str, Any]) -> str:
    summary = report["summary"]
    slot_text = _slot_text(report.get("slots"))
    if slot_text:
        return f"{summary} {slot_text}。"
    return summary


def settings_boot_view(
    source: Any,
    *,
    board: str = PROFILE,
) -> dict[str, Any]:
    """Return a settings-page projection with read-only status and reasons."""

    state = current_boot_state(source, board=board)
    android_once = android_once_semantics()
    first_reason = state["reasons"][0] if state["reasons"] else None
    note = _display_note(state)
    return {
        "id": "boot_policy",
        "label": "启动与回退预检",
        "available": bool(state["available"] and state["supported"]),
        "supported": state["supported"],
        "ok": state["ok"],
        "read_only": True,
        "status": state["status"],
        "value": state["value"],
        "note": note,
        "error": first_reason,
        "reasons": list(state["reasons"]),
        "reason_details": list(state["reason_details"]),
        "warnings": list(state["warnings"]),
        "warning_details": list(state["warning_details"]),
        "state": state,
        "android_once": android_once,
        "capabilities": _capabilities(),
        "items": [
            {
                "id": "boot_preflight",
                "label": "启动控制块只读预检",
                "type": "info",
                "value": state["value"],
                "note": note,
                "status": state["status"],
                "error": first_reason,
                "reasons": list(state["reasons"]),
                "reason_details": list(state["reason_details"]),
                "warnings": list(state["warnings"]),
                "warning_details": list(state["warning_details"]),
                "one_shot": False,
                "persistent": False,
                "read_only": True,
                "reload": True,
            },
            {
                "id": "android_once",
                "label": "切换到 Android（一次性）",
                "type": "info",
                "value": "仅一次性语义",
                "note": android_once["note"],
                "one_shot": True,
                "persistent": False,
                "sets_default_boot": False,
                "changes_persistent_setting": False,
                "read_only": True,
                "reload": False,
            },
        ],
    }
