#!/usr/bin/env python3
"""Stage the NX302J non-audio, non-Bluetooth RPC compatibility overlay.

The target is an offline NX302J OpenWrt root.  This module never contacts a
device, network, ubus, or raw modem/NV device.  It combines the reviewed
board-level adapters for e5status, e5-cpu, e5-nv, e5-sms and the four SIM PIN
methods with the existing mu300dash switch-card/rates compatibility layer.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tarfile
import types


HERE = Path(__file__).resolve().parent
PAYLOAD_ROOT = HERE / "payload"
VENDOR_ROOT = HERE / "vendor"

PROFILE = "nx302j"
PROFILE_PATH = PurePosixPath("etc/e5/device-profile")
DASH_PATH = PurePosixPath("usr/libexec/rpcd/mu300dash")
NX_ACL_PATH = PurePosixPath("usr/share/rpcd/acl.d/luci-app-mu300.json")

E5STATUS_METHODS = ("status", "cells", "rates", "sysinfo", "sms_head")
CPU_READ_METHODS = ("get",)
CPU_WRITE_METHODS = ("apply", "reset")
NV_READ_METHODS = ("status",)
SMS_READ_METHODS = ("list", "sim", "forward_log")
SMS_WRITE_METHODS = ("send", "delete", "switch_card", "forward_test")
DASH_READ_ADDITIONS = ("sim_status", "sim_pin_get")
DASH_WRITE_ADDITIONS = (
    "sim_set",
    "sim_pin_unlock",
    "sim_pin_set",
    "sim_pin_change",
)

# Runtime templates are kept inside rpc-compat so a staged image does not
# depend on the source checkout.  Text templates use LF and accept CRLF input
# from a Windows checkout before checking these SHA-256 values.
PAYLOAD_FILES: dict[PurePosixPath, tuple[int, str]] = {
    PurePosixPath("usr/share/rpcd/ucode/e5status.uc"): (
        0o644,
        "2537e383e8a01532a99b2eb40cdb1b18093a75af2467b2e1252c1b8f57c033d8",
    ),
    PurePosixPath("usr/libexec/rpcd/e5-cpu"): (
        0o755,
        "ab893f831bc1bb53fd64d06b477e3d6b1ac483489eef85b4696cc024209ad565",
    ),
    PurePosixPath("usr/share/rpcd/acl.d/e5-cpu.json"): (
        0o644,
        "eaef28c02738e0b4707fefcd2faf33d220be11176e8eef2031e24f30392f1ff7",
    ),
    PurePosixPath("usr/libexec/rpcd/e5-nv"): (
        0o755,
        "92505bcebcb8cd8848d32631287bc6ff830b2990d2cb669bce216c2ab62b5367",
    ),
    PurePosixPath("usr/share/rpcd/acl.d/e5-nv.json"): (
        0o644,
        "daafbf77eb143680b67fd510f41a15649015dc575e9fee886be8ec3aadea2770",
    ),
    PurePosixPath("usr/share/rpcd/ucode/e5-sms.uc"): (
        0o644,
        "147ff1766b85e712a0074f620ea97f6f267f83a6aac6f3bc14fd7aed2adaec0e",
    ),
    PurePosixPath("usr/share/rpcd/acl.d/luci-app-e5-sms.json"): (
        0o644,
        "1c81c2e2165cb4f1cb9dfe36c6a37fcd157daab2801af619c61d329168b0ad82",
    ),
    PurePosixPath("usr/libexec/unisoc-modem/sim-pin.uc"): (
        0o644,
        "7186eafe177c05be0b133015a838bb575c38d9f0315e3d4c03981617ef088d12",
    ),
    PurePosixPath("usr/libexec/unisoc-modem/sim-pin"): (
        0o755,
        "a9866f94dec20eb623466c6548fe56b5b9f048bab36dd94d7439c9510de348df",
    ),
    PurePosixPath("usr/libexec/unisoc-modem/nx-sim-pin.uc"): (
        0o644,
        "38f51dc624e91e1d5e04bfd99949aa5981822331297b3e333fc4aa647334afb2",
    ),
}

VENDOR_FILES: dict[str, tuple[str, str]] = {
    "dash_patch": (
        "dash_patch.py",
        "7bfe7625cc87deddc8c32589b2b8c3a6f9f7880d252f98aa81c3ce065d97efa5",
    ),
    "panel_pin_patch": (
        "panel_pin_patch.py",
        "8b756eb73c906ec732ef6ead3a4c3f107edf3d159c5029210c01306ae1d478de",
    ),
}

UPSTREAM_E5STATUS_SHA256 = (
    "bfa317b57e39947335c5d7d6c137ed482cb41570f530cd7359f0cf51d81dea9b",
    "59361bde78258014cc29e5d1338c85b402e7bee60034cacb9324512a084c93ce",
)
UPSTREAM_E5_CPU_SHA256 = (
    "ec9338ede81662bea562e177149ab40388cd5a664ff40e2babbed4a10fb287b6",
    "f9df61313aa58b6ef3659f1c0e2a0fcd354a170fe7290451153a9ae1ca52ed04",
)
UPSTREAM_E5_NV_SHA256 = (
    "db7ccb8d51abb7928fd74d5f4ec285d4a93674247e8eaa4ad20d9d2e49d37ab3",
)
UPSTREAM_E5_SMS_SHA256 = (
    "fdf11c74c970c63352669f5ff587338137cab3e2c37e5ddf4a0f7cfce681a053",
)
KNOWN_E5_SMS_V1_SHA256 = (
    "9031e59d349eed5055b99480c1d2721881c7112b8d84432d9e0c306ba8228253",
)
UPSTREAM_SIM_PIN_UC_SHA256 = (
    "7186eafe177c05be0b133015a838bb575c38d9f0315e3d4c03981617ef088d12",
)
UPSTREAM_SIM_PIN_RUNNER_SHA256 = (
    "810654499668fd969d09d8b8977255235f27505c0e6a53f35bd060c4e4f5d7e5",
    "82b28f2bc4a3d708f5a1c0796bb22011f3bcfdc19bd10820c7bde47b1b70737d",
)
UPSTREAM_E5_CPU_ACL_SHA256 = (
    "735e3091c5fc1b433dd4276eee3a8825ae276ac145c2ffa8fb45961b63a54033",
    "eaef28c02738e0b4707fefcd2faf33d220be11176e8eef2031e24f30392f1ff7",
)
UPSTREAM_E5_NV_ACL_SHA256 = (
    "015d7100cddb0f1dcef1c50e2cbc2968db87561166e2749e9d3fd79bff5ab54b",
)
UPSTREAM_E5_SMS_ACL_SHA256 = (
    "1c81c2e2165cb4f1cb9dfe36c6a37fcd157daab2801af619c61d329168b0ad82",
    "14c50128173cea19810a374db8469b700f52e6aa3f0dd69c22dd19d6e543d545",
)
KNOWN_DASH_ORIGINAL_SHA256 = (
    "a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c",
)
KNOWN_DASH_V1_SHA256 = (
    "d52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60",
)
KNOWN_DASH_V2_SHA256 = (
    "24780e9995c529326a34b6c2d05778188a08324b32de5b5f92fb1553191fd9f1",
    "a86b5cbcc1ddfdc12e4c06d4174c2b40611942b65631e0f04d4b5d93b5d865d2",
)
COMBINED_DASH_V2_PIN_SHA256 = (
    "28712103c499e02fd3f7c8a170f2788ec479ce0f31d92e2c330bc8e00b1b904d",
    "0898ea6690f5dc5bea4ef59fc8d3cd57cb32828449f3dab4db5ddb6185c143f0",
)

ACL_ROLE = "luci-app-mu300"


class StageError(ValueError):
    """A safe, user-facing staging rejection."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _normalise_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _read_checked(path: Path, label: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise StageError("Missing " + label)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise StageError("Cannot read " + label) from error
    if not raw or b"\x00" in raw:
        raise StageError("Invalid " + label)
    return _normalise_lf(raw)


def _load_payload() -> dict[PurePosixPath, bytes]:
    payload: dict[PurePosixPath, bytes] = {}
    for relative, (_mode_value, expected) in PAYLOAD_FILES.items():
        source = PAYLOAD_ROOT.joinpath(*relative.parts)
        data = _read_checked(source, "payload " + relative.as_posix())
        if not data.endswith(b"\n"):
            data += b"\n"
        actual = _sha256(data)
        if actual != expected:
            raise StageError(
                "Payload drift for "
                + relative.as_posix()
                + ": expected "
                + expected
                + ", found "
                + actual
            )
        payload[relative] = data

    if not payload[PurePosixPath("usr/libexec/rpcd/e5-cpu")].startswith(
        b"#!/usr/bin/python3\n"
    ):
        raise StageError("Invalid e5-cpu payload shebang")
    if not payload[PurePosixPath("usr/libexec/rpcd/e5-nv")].startswith(
        b"#!/usr/bin/python3\n"
    ):
        raise StageError("Invalid e5-nv payload shebang")
    if b"NX302J_E5STATUS_COMPAT_V1" not in payload[
        PurePosixPath("usr/share/rpcd/ucode/e5status.uc")
    ]:
        raise StageError("Missing e5status payload marker")
    if b"NX302J_E5_SMS_COMPAT_V2" not in payload[
        PurePosixPath("usr/share/rpcd/ucode/e5-sms.uc")
    ]:
        raise StageError("Missing e5-sms payload marker")
    if b"NX302J_PANEL_PIN_V1" not in payload[
        PurePosixPath("usr/libexec/unisoc-modem/nx-sim-pin.uc")
    ]:
        raise StageError("Missing SIM PIN adapter marker")
    return payload


def _load_vendor_module(name: str) -> types.ModuleType:
    filename, expected = VENDOR_FILES[name]
    path = VENDOR_ROOT / filename
    if path.is_symlink() or not path.is_file():
        raise StageError("Missing vendored patch module: " + filename)
    data = _normalise_lf(path.read_bytes())
    actual = _sha256(data)
    if actual != expected:
        raise StageError(
            "Vendored patch drift for "
            + filename
            + ": expected "
            + expected
            + ", found "
            + actual
        )
    module = types.ModuleType("nx302j_rpc_compat_" + name)
    module.__file__ = str(path)
    sys.modules[module.__name__] = module
    try:
        exec(compile(data.decode("utf-8"), str(path), "exec"), module.__dict__)
    except Exception:
        sys.modules.pop(module.__name__, None)
        raise
    return module


def _patch_mu300dash(data: bytes) -> bytes:
    if not data or b"\x00" in data:
        raise StageError("Invalid mu300dash source")
    dash_patch = _load_vendor_module("dash_patch")
    pin_patch = _load_vendor_module("panel_pin_patch")
    try:
        v2_data, _inspection = dash_patch.patch_bytes(data)
        combined = pin_patch._patched_dash(v2_data)
        combined_v2 = dash_patch.patch_bytes(combined)[0]
        combined_again = pin_patch._patched_dash(combined_v2)
    except (ValueError, UnicodeError) as error:
        raise StageError("mu300dash compatibility rejected: " + str(error)) from error
    if combined != combined_v2 or combined != combined_again:
        raise StageError("mu300dash compatibility patch is not idempotent")
    if not combined.endswith(b"\n"):
        combined += b"\n"
    try:
        text = combined.decode("utf-8")
        declarations = pin_patch._do_list_json(text)
    except (UnicodeError, ValueError) as error:
        raise StageError("Patched mu300dash is invalid: " + str(error)) from error
    required = {
        "sim_set",
        "sim_status",
        "sim_pin_get",
        "sim_pin_unlock",
        "sim_pin_set",
        "sim_pin_change",
        "data_sim_get",
        "data_sim_set",
        "data_sim_status",
        "sim_get",
        "rates",
        "button_set",
    }
    missing = sorted(required.difference(declarations))
    if missing:
        raise StageError(
            "Patched mu300dash lacks RPC declarations: " + ", ".join(missing)
        )
    if not pin_patch._has_direct_pin_dispatch(text):
        raise StageError("Patched mu300dash lacks direct SIM PIN dispatch")
    return combined


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise StageError("Duplicate JSON key: " + key)
        result[key] = value
    return result


def _load_acl(text: str) -> dict:
    try:
        value = json.loads(text, object_pairs_hook=_unique_object)
    except StageError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise StageError("Invalid mu300 rpcd ACL JSON") from error
    if not isinstance(value, dict):
        raise StageError("Invalid mu300 rpcd ACL object")
    return value


class _JsonLayout:
    """Locate validated JSON value spans without reformatting unrelated text."""

    def __init__(self, text: str):
        self.text = text

    def _ws(self, index: int) -> int:
        while index < len(self.text) and self.text[index] in " \t\r\n":
            index += 1
        return index

    def _string(self, index: int) -> int:
        if index >= len(self.text) or self.text[index] != '"':
            raise StageError("Invalid JSON string position")
        index += 1
        while index < len(self.text):
            char = self.text[index]
            if char == "\\":
                index += 2
            elif char == '"':
                return index + 1
            else:
                index += 1
        raise StageError("Unterminated JSON string")

    def _value(self, index: int) -> int:
        index = self._ws(index)
        if index >= len(self.text):
            raise StageError("Unexpected end of JSON")
        char = self.text[index]
        if char == '"':
            return self._string(index)
        if char == "{":
            return self._object(index)[1]
        if char == "[":
            return self._array(index)[1]
        match = re.match(
            r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|"
            r"true|false|null",
            self.text[index:],
        )
        if not match or match.end() == 0:
            raise StageError("Invalid JSON value")
        return index + match.end()

    def _object(self, index: int) -> tuple[dict[str, tuple[int, int]], int]:
        if self.text[index] != "{":
            raise StageError("Invalid JSON object position")
        index = self._ws(index + 1)
        members: dict[str, tuple[int, int]] = {}
        if index < len(self.text) and self.text[index] == "}":
            return members, index + 1
        while index < len(self.text):
            key_start = index
            key_end = self._string(key_start)
            key = json.loads(self.text[key_start:key_end])
            index = self._ws(key_end)
            if index >= len(self.text) or self.text[index] != ":":
                raise StageError("Invalid JSON object member")
            value_start = self._ws(index + 1)
            value_end = self._value(value_start)
            if key in members:
                raise StageError("Duplicate JSON key: " + key)
            members[key] = (value_start, value_end)
            index = self._ws(value_end)
            if index < len(self.text) and self.text[index] == ",":
                index = self._ws(index + 1)
                continue
            if index < len(self.text) and self.text[index] == "}":
                return members, index + 1
            raise StageError("Invalid JSON object separator")
        raise StageError("Unterminated JSON object")

    def _array(self, index: int) -> tuple[list[tuple[int, int]], int]:
        if self.text[index] != "[":
            raise StageError("Invalid JSON array position")
        index = self._ws(index + 1)
        values: list[tuple[int, int]] = []
        if index < len(self.text) and self.text[index] == "]":
            return values, index + 1
        while index < len(self.text):
            value_start = index
            value_end = self._value(value_start)
            values.append((value_start, value_end))
            index = self._ws(value_end)
            if index < len(self.text) and self.text[index] == ",":
                index = self._ws(index + 1)
                continue
            if index < len(self.text) and self.text[index] == "]":
                return values, index + 1
            raise StageError("Invalid JSON array separator")
        raise StageError("Unterminated JSON array")

    def object_member(self, start: int, key: str) -> tuple[int, int]:
        members, _end = self._object(start)
        if key not in members:
            raise StageError("Missing JSON key: " + key)
        return members[key]

    def object_members(self, start: int) -> tuple[dict[str, tuple[int, int]], int]:
        return self._object(start)

    def array_bounds(self, start: int) -> tuple[int, int]:
        values, end = self._array(start)
        return start, end

    def array_count(self, start: int) -> int:
        return len(self._array(start)[0])


def _validate_acl_role(document: dict) -> tuple[dict, dict, dict]:
    role = document.get(ACL_ROLE)
    if not isinstance(role, dict):
        raise StageError("Missing luci-app-mu300 ACL role")
    for scope_name in ("read", "write"):
        scope = role.get(scope_name)
        if not isinstance(scope, dict) or not isinstance(scope.get("ubus"), dict):
            raise StageError("Missing luci-app-mu300 " + scope_name + ".ubus ACL")
    return role, role["read"], role["write"]


def _validate_method_list(value, label: str) -> list[str]:
    if (
        not isinstance(value, list)
        or any(not isinstance(item, str) for item in value)
        or len(value) != len(set(value))
    ):
        raise StageError("Invalid " + label + " ACL method list")
    return list(value)


def _line_indent_at(text: str, index: int) -> str:
    line_start = text.rfind("\n", 0, index) + 1
    line_end = text.find("\n", line_start)
    if line_end < 0:
        line_end = len(text)
    matched = re.match(r"[ \t]*", text[line_start:line_end])
    return matched.group(0) if matched else ""


def _insert_acl_object(
    text: str,
    scope_name: str,
    object_name: str,
    methods: list[str],
) -> str:
    document = _load_acl(text)
    role, _read, _write = _validate_acl_role(document)
    ubus = role[scope_name]["ubus"]
    if object_name in ubus:
        raise StageError("ACL object already exists: " + object_name)

    layout = _JsonLayout(text)
    role_start, _ = layout.object_member(0, ACL_ROLE)
    scope_start, _ = layout.object_member(role_start, scope_name)
    ubus_start, _ = layout.object_member(scope_start, "ubus")
    members, ubus_end = layout.object_members(ubus_start)
    newline = "\r\n" if "\r\n" in text else "\n"
    multiline = "\n" in text[ubus_start + 1:ubus_end - 1]

    closing_indent = _line_indent_at(text, ubus_start)
    if members:
        first_start = members[next(iter(members))][0]
        item_indent = _line_indent_at(text, first_start)
        if item_indent == "":
            item_indent = closing_indent + "  "
    else:
        item_indent = closing_indent + "  "
    method_indent = item_indent + "  "

    if multiline:
        lines = [item_indent + json.dumps(object_name) + ": ["]
        for index, method in enumerate(methods):
            comma = "," if index + 1 < len(methods) else ""
            lines.append(method_indent + json.dumps(method) + comma)
        lines.append(item_indent + "]")
        entry = newline.join(lines)
    else:
        entry = (
            json.dumps(object_name)
            + ": ["
            + ", ".join(json.dumps(method) for method in methods)
            + "]"
        )

    close = ubus_end - 1
    if members:
        if multiline:
            body = text[ubus_start + 1:close]
            trailing = len(body) - len(body.rstrip(" \t\r\n"))
            insert_at = close - trailing
            addition = "," + newline + entry
        else:
            insert_at = close
            addition = ", " + entry
        updated = text[:insert_at] + addition + text[insert_at:]
    else:
        updated = (
            text[:ubus_start + 1]
            + newline
            + entry
            + newline
            + closing_indent
            + text[close:]
        )
    _load_acl(updated)
    return updated


def _insert_acl_methods(
    text: str,
    scope_name: str,
    object_name: str,
    methods: list[str],
) -> str:
    document = _load_acl(text)
    role, _read, _write = _validate_acl_role(document)
    ubus = role[scope_name]["ubus"]
    if object_name not in ubus:
        raise StageError("Missing ACL object: " + object_name)
    existing = _validate_method_list(
        ubus[object_name], scope_name + "." + object_name
    )
    missing = [method for method in methods if method not in existing]
    if not missing or "*" in existing:
        return text

    layout = _JsonLayout(text)
    role_start, _ = layout.object_member(0, ACL_ROLE)
    scope_start, _ = layout.object_member(role_start, scope_name)
    ubus_start, _ = layout.object_member(scope_start, "ubus")
    array_start, _ = layout.object_member(ubus_start, object_name)
    array_open, array_end = layout.array_bounds(array_start)
    array_close = array_end - 1

    newline = "\r\n" if "\r\n" in text else "\n"
    body = text[array_open + 1:array_close]
    multiline = "\n" in body
    had_methods = bool(existing)
    if multiline:
        indent_match = re.search(r"(?m)^([ \t]+)\"", body)
        indent = indent_match.group(1) if indent_match else "  "
        trailing = len(body) - len(body.rstrip(" \t\r\n"))
        insert_at = array_close - trailing
        if had_methods:
            addition = "".join(
                "," + newline + indent + json.dumps(method) for method in missing
            )
        else:
            addition = newline + ("," + newline).join(
                indent + json.dumps(method) for method in missing
            )
    else:
        insert_at = array_close
        addition = ", ".join(json.dumps(method) for method in missing)
        if had_methods:
            addition = ", " + addition
    updated = text[:insert_at] + addition + text[insert_at:]
    _load_acl(updated)
    return updated


def _merge_acl(text: str) -> str:
    document = _load_acl(text)
    role, read, write = _validate_acl_role(document)
    if "e5status" in write["ubus"]:
        raise StageError("e5status must not have write ACL access")
    if "e5-nv" in write["ubus"]:
        raise StageError("luci-app-mu300 must not grant e5-nv writes")
    if "e5-nv" in read["ubus"]:
        existing_nv = _validate_method_list(
            read["ubus"]["e5-nv"], "read.e5-nv"
        )
        if any(method not in NV_READ_METHODS for method in existing_nv):
            raise StageError("Unexpected existing e5-nv read ACL methods")

    grants = (
        ("read", "e5status", list(E5STATUS_METHODS), True),
        ("read", "e5-cpu", list(CPU_READ_METHODS), True),
        ("write", "e5-cpu", list(CPU_WRITE_METHODS), True),
        ("read", "mu300dash", list(DASH_READ_ADDITIONS), False),
        ("write", "mu300dash", list(DASH_WRITE_ADDITIONS), False),
    )
    updated = text
    for scope_name, object_name, methods, strict in grants:
        current_doc = _load_acl(updated)
        current_role, current_read, current_write = _validate_acl_role(current_doc)
        current_ubus = (
            current_read if scope_name == "read" else current_write
        )["ubus"]
        existing = current_ubus.get(object_name)
        if existing is None:
            updated = _insert_acl_object(
                updated, scope_name, object_name, methods
            )
            continue
        existing_list = _validate_method_list(
            existing, scope_name + "." + object_name
        )
        if strict:
            extra = [method for method in existing_list if method not in methods]
            if "*" in existing_list or extra:
                raise StageError(
                    "Unexpected existing "
                    + object_name
                    + " "
                    + scope_name
                    + " ACL methods"
                )
        elif "*" in existing_list:
            continue
        updated = _insert_acl_methods(
            updated, scope_name, object_name, methods
        )

    checked = _load_acl(updated)
    checked_role, checked_read, checked_write = _validate_acl_role(checked)
    e5status_read = _validate_method_list(
        checked_read["ubus"].get("e5status"), "read.e5status"
    )
    if set(e5status_read) != set(E5STATUS_METHODS):
        raise StageError("Failed to stage exact e5status read ACL")
    if "e5status" in checked_write["ubus"]:
        raise StageError("e5status write ACL appeared during staging")
    if set(_validate_method_list(checked_read["ubus"].get("e5-cpu"), "read.e5-cpu")) != set(CPU_READ_METHODS):
        raise StageError("Failed to stage e5-cpu read ACL")
    if set(_validate_method_list(checked_write["ubus"].get("e5-cpu"), "write.e5-cpu")) != set(CPU_WRITE_METHODS):
        raise StageError("Failed to stage e5-cpu write ACL")
    for scope_name, checked_scope, additions in (
        ("read", checked_read, DASH_READ_ADDITIONS),
        ("write", checked_write, DASH_WRITE_ADDITIONS),
    ):
        dash_methods = _validate_method_list(
            checked_scope["ubus"].get("mu300dash"),
            scope_name + ".mu300dash",
        )
        if "*" not in dash_methods and not set(additions).issubset(dash_methods):
            raise StageError(
                "Failed to stage mu300dash " + scope_name + " ACL additions"
            )
    return updated


def _resolve_root(root: Path | str) -> Path:
    resolved = Path(root).resolve()
    if resolved == Path(resolved.anchor):
        raise StageError("Refusing to stage the host filesystem root")
    if not resolved.is_dir():
        raise StageError("Target root is not a directory")
    marker = _safe_target(resolved, PROFILE_PATH)
    if not marker.is_file():
        raise StageError("Missing NX302J device profile")
    try:
        profile = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as error:
        raise StageError("Invalid NX302J device profile") from error
    if profile != PROFILE:
        raise StageError(
            "Target profile is "
            + (profile or "<empty>")
            + ", expected "
            + PROFILE
        )
    return resolved


def _safe_target(root: Path, relative: PurePosixPath) -> Path:
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise StageError("Unsafe target path: " + relative.as_posix())
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink():
            raise StageError(
                "Refusing symlink in target path: " + relative.as_posix()
            )
        if index + 1 < len(relative.parts) and current.exists() and not current.is_dir():
            raise StageError(
                "Target parent is not a directory: " + relative.as_posix()
            )
    resolved = current.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise StageError("Target escapes offline root: " + relative.as_posix()) from error
    return current


def _existing_file(root: Path, relative: PurePosixPath) -> Path | None:
    path = _safe_target(root, relative)
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise StageError("Target is not a regular file: " + relative.as_posix())
    return path


def _legacy_client_safe(root: Path) -> bool:
    path = _existing_file(root, PurePosixPath("opt/mu300/bin/mu300-at"))
    if path is None:
        return False
    data = path.read_bytes()
    return all(
        marker in data
        for marker in (
            b"MU300_AT_DIR",
            b"MU300_AT_DAEMON_ONLY",
            b"MU300_AT_LOCK_WAIT",
        )
    )


def _validate_installed_owner(root: Path) -> None:
    def present(name: str) -> bool:
        return _existing_file(root, PurePosixPath(name)) is not None

    t551m = present("etc/init.d/t551m-at") and (
        present("opt/e5/t551m-atd")
        or present("usr/libexec/unisoc-modem/t551m-atd")
    )
    legacy = (
        present("opt/mu300/bin/mu300-at")
        and _legacy_client_safe(root)
        and any(
            present(name)
            for name in (
                "opt/mu300/bin/mobile-data",
                "etc/init.d/mu300-atd",
                "etc/init.d/mu300cell",
            )
        )
    )
    if not t551m and not legacy:
        raise StageError(
            "No safe AT owner installed: need t551m-atd or daemon-only mu300-at"
        )


def _raw_or_lf_hashes(data: bytes) -> set[str]:
    return {_sha256(data), _sha256(_normalise_lf(data))}


def _validate_existing_payload_target(
    relative: PurePosixPath, current: bytes, desired: bytes
) -> None:
    if current == desired:
        return
    hashes = _raw_or_lf_hashes(current)
    if relative == PurePosixPath("usr/share/rpcd/ucode/e5status.uc"):
        allowed = bool(hashes.intersection(UPSTREAM_E5STATUS_SHA256))
    elif relative == PurePosixPath("usr/libexec/rpcd/e5-cpu"):
        allowed = bool(hashes.intersection(UPSTREAM_E5_CPU_SHA256))
    elif relative == PurePosixPath("usr/share/rpcd/acl.d/e5-cpu.json"):
        allowed = bool(hashes.intersection(UPSTREAM_E5_CPU_ACL_SHA256))
    elif relative == PurePosixPath("usr/libexec/rpcd/e5-nv"):
        allowed = bool(hashes.intersection(UPSTREAM_E5_NV_SHA256))
    elif relative == PurePosixPath("usr/share/rpcd/acl.d/e5-nv.json"):
        allowed = bool(
            hashes.intersection(UPSTREAM_E5_NV_ACL_SHA256)
            or current == desired
        )
    elif relative == PurePosixPath("usr/share/rpcd/ucode/e5-sms.uc"):
        allowed = bool(
            hashes.intersection(
                UPSTREAM_E5_SMS_SHA256 + KNOWN_E5_SMS_V1_SHA256
            )
        )
    elif relative == PurePosixPath("usr/share/rpcd/acl.d/luci-app-e5-sms.json"):
        allowed = bool(hashes.intersection(UPSTREAM_E5_SMS_ACL_SHA256))
    elif relative == PurePosixPath("usr/libexec/unisoc-modem/sim-pin.uc"):
        allowed = bool(hashes.intersection(UPSTREAM_SIM_PIN_UC_SHA256))
    elif relative == PurePosixPath("usr/libexec/unisoc-modem/sim-pin"):
        allowed = bool(hashes.intersection(UPSTREAM_SIM_PIN_RUNNER_SHA256))
    elif relative == PurePosixPath(
        "usr/libexec/unisoc-modem/nx-sim-pin.uc"
    ):
        allowed = False
    else:
        allowed = False
    if not allowed:
        raise StageError(
            "Refusing to overwrite unexpected existing " + relative.as_posix()
        )


def _plan(root: Path | str) -> tuple[tuple[tuple[Path, bytes, int], ...], tuple[tuple[str, bytes, int], ...]]:
    resolved = _resolve_root(root)
    _validate_installed_owner(resolved)
    payload = _load_payload()

    dash_path = _existing_file(resolved, DASH_PATH)
    if dash_path is None:
        raise StageError("Missing existing mu300dash")
    dash_data = _patch_mu300dash(dash_path.read_bytes())

    acl_path = _existing_file(resolved, NX_ACL_PATH)
    if acl_path is None:
        raise StageError("Missing existing luci-app-mu300 rpcd ACL")
    try:
        acl_text = acl_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise StageError("Invalid luci-app-mu300 ACL encoding") from error
    acl_updated = _merge_acl(acl_text).encode("utf-8")

    desired: dict[PurePosixPath, tuple[bytes, int]] = {
        relative: (data, PAYLOAD_FILES[relative][0])
        for relative, data in payload.items()
    }
    desired[DASH_PATH] = (dash_data, 0o755)
    desired[NX_ACL_PATH] = (acl_updated, 0o644)

    changes: list[tuple[Path, bytes, int]] = []
    managed: list[tuple[str, bytes, int]] = []
    for relative, (data, mode) in sorted(
        desired.items(), key=lambda item: item[0].as_posix()
    ):
        path = _safe_target(resolved, relative)
        current = None
        if path.exists():
            if path.is_symlink() or not path.is_file():
                raise StageError(
                    "Target is not a regular file: " + relative.as_posix()
                )
            current = path.read_bytes()
            if relative not in (DASH_PATH, NX_ACL_PATH):
                _validate_existing_payload_target(relative, current, data)
        mode_changed = (
            os.name != "nt"
            and path.exists()
            and stat.S_IMODE(path.stat().st_mode) != mode
        )
        if current != data or mode_changed:
            changes.append((path, data, mode))
        managed.append((relative.as_posix(), data, mode))
    return tuple(changes), tuple(managed)


def _write_changes(changes: tuple[tuple[Path, bytes, int], ...]) -> None:
    temporary_files: list[tuple[Path, Path, int]] = []
    try:
        for path, data, mode in changes:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name("." + path.name + ".rpc-compat.tmp")
            if temporary.exists() or temporary.is_symlink():
                raise StageError("Temporary staging file already exists: " + str(temporary))
            temporary.write_bytes(data)
            if os.name != "nt":
                temporary.chmod(mode)
            temporary_files.append((temporary, path, mode))
        for temporary, path, mode in temporary_files:
            os.replace(temporary, path)
            if os.name != "nt":
                path.chmod(mode)
    finally:
        for temporary, _path, _mode in temporary_files:
            temporary.unlink(missing_ok=True)


def _write_archive(
    output: Path, managed: tuple[tuple[str, bytes, int], ...]
) -> None:
    output = Path(output)
    if output.exists() and (output.is_symlink() or output.is_dir()):
        raise StageError("Archive output is not a regular file path")
    if output.parent.is_symlink():
        raise StageError("Refusing symlink archive directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, data, mode in managed:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = mode
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            archive.addfile(info, io.BytesIO(data))
    temporary = output.with_name("." + output.name + ".rpc-compat.tmp")
    if temporary.exists() or temporary.is_symlink():
        raise StageError("Temporary archive file already exists")
    try:
        temporary.write_bytes(buffer.getvalue())
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def check(root: Path | str) -> tuple[str, ...]:
    """Return managed paths that would change without writing anything."""
    changes, _managed = _plan(Path(root))
    return tuple(str(path) for path, _data, _mode in changes)


def stage(
    root: Path | str, archive: Path | str | None = None
) -> tuple[str, ...]:
    """Stage the RPC/ACL compatibility layer into an offline NX302J root."""
    changes, managed = _plan(Path(root))
    _write_changes(changes)
    if archive is not None:
        _write_archive(Path(archive), managed)
    return tuple(str(path) for path, _data, _mode in changes)


def managed_files(root: Path | str) -> tuple[tuple[str, bytes, int], ...]:
    """Return the complete desired managed overlay for offline verification."""
    _changes, managed = _plan(Path(root))
    return managed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--root",
        type=Path,
        help="existing offline NX302J root to stage",
    )
    action.add_argument(
        "--check",
        type=Path,
        help="validate an offline NX302J root without writing",
    )
    parser.add_argument(
        "--archive",
        type=Path,
        help="also write a deterministic USTAR overlay archive",
    )
    args = parser.parse_args(argv)
    if args.archive is not None and args.root is None:
        parser.error("--archive requires --root")
    try:
        if args.check is not None:
            changed = check(args.check)
        else:
            changed = stage(args.root, archive=args.archive)
    except (StageError, OSError, ValueError) as error:
        print("rpc-compat: " + str(error), file=sys.stderr)
        return 2
    print("changed: " + (", ".join(changed) if changed else "none"))
    if args.archive is not None:
        print("archive: " + str(args.archive))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
