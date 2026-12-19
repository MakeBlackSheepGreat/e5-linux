#!/usr/bin/env python3
"""Stage NX302J's four-method SIM PIN increment onto an existing root.

The public interface and validation come byte-for-byte from e5-linux e12e6b0.
The board adapter routes only those four mu300dash methods to the existing AT
owner and refuses PIN/PUK writes when the legacy mu300cell backend cannot
carry them without exposing credentials.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile


HERE = Path(__file__).resolve().parent
PAYLOAD_root = HERE / "payload"
PROFILE = "nx302j"

UPSTREAM_COMMIT = "e12e6b0547cc3f54ddcdc0989f7214f15a9501"
UPSTREAM_SIM_PIN_UC_SHA256 = (
    "7186eafe177c05be0b133015a838bb575c38d9f0315e3d4c03981617ef088d12"
)
UPSTREAM_SIM_PIN_RUNNER_SHA256 = (
    "810654499668fd969d09d8b8977255235f27505c0e6a53f35bd060c4e4f5d7e5"
)
UPSTREAM_DASH_SHA256 = (
    "9affa64fdcbf577cfd7c4c4d9947d3517cf8af9a612995da33743dc63e574139"
)
UPSTREAM_SIM_PIN_RUNNER_CRLF_SHA256 = (
    "82b28f2bc4a3d708f5a1c0796bb22011f3bcfdc19bd10820c7bde47b1b70737d"
)
UPSTREAM_DASH_CRLF_SHA256 = (
    "9778248bea74dca1f7c0b99556c8d7e844f1db77ada4918d70ed039a7df63780"
)

MARKER = "NX302J_PANEL_PIN_V1"
DASH_PATH = PurePosixPath("usr/libexec/rpcd/mu300dash")
ACL_PATH = PurePosixPath("usr/share/rpcd/acl.d/luci-app-mu300.json")
SIM_PIN_PATH = PurePosixPath("usr/libexec/unisoc-modem/sim-pin")
SIM_PIN_UC_PATH = PurePosixPath("usr/libexec/unisoc-modem/sim-pin.uc")
ADAPTER_PATH = PurePosixPath("usr/libexec/unisoc-modem/nx-sim-pin.uc")

ACL_ROLE = "luci-app-mu300"
PIN_METHODS = (
    "sim_pin_get",
    "sim_pin_unlock",
    "sim_pin_set",
    "sim_pin_change",
)
WRITE_PIN_METHODS = ("sim_pin_unlock", "sim_pin_set", "sim_pin_change")
PIN_DECLARATIONS = {
    "sim_pin_get": {"slot": "String"},
    "sim_pin_set": {"slot": "String", "enabled": False, "pin": "String"},
    "sim_pin_change": {
        "slot": "String",
        "pin": "String",
        "new_pin": "String",
    },
    "sim_pin_unlock": {
        "slot": "String",
        "kind": "String",
        "pin": "String",
        "new_pin": "String",
    },
}

PAYLOAD_MODES = {
    SIM_PIN_PATH: 0o755,
    SIM_PIN_UC_PATH: 0o644,
    ADAPTER_PATH: 0o644,
}
MANAGED_MODES = {
    DASH_PATH: 0o755,
    ACL_PATH: 0o644,
    **PAYLOAD_MODES,
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_payload() -> dict[PurePosixPath, bytes]:
    result = {}
    for relative in (SIM_PIN_PATH, SIM_PIN_UC_PATH, ADAPTER_PATH):
        path = PAYLOAD_root.joinpath(*relative.parts)
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing panel-pin payload: " + relative.as_posix())
        data = path.read_bytes().replace(b"\r\n", b"\n")
        if relative == SIM_PIN_UC_PATH:
            if _sha256(data) != UPSTREAM_SIM_PIN_UC_SHA256:
                raise ValueError("Bundled sim-pin.uc does not match e12e6b0")
        elif MARKER.encode() not in data:
            raise ValueError("Panel-pin payload marker missing: " + relative.as_posix())
        result[relative] = data
    return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key: " + key)
        result[key] = value
    return result


def _load_acl(text: str) -> dict:
    try:
        value = json.loads(text, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Invalid mu300 rpcd ACL JSON") from error
    if not isinstance(value, dict):
        raise ValueError("Invalid mu300 rpcd ACL object")
    return value


class _JsonLayout:
    """Locate existing values in validated JSON without reformatting the file."""

    def __init__(self, text: str):
        self.text = text

    def _ws(self, index: int) -> int:
        while index < len(self.text) and self.text[index] in " \t\r\n":
            index += 1
        return index

    def _string(self, index: int) -> int:
        if index >= len(self.text) or self.text[index] != '"':
            raise ValueError("Invalid JSON string position")
        index += 1
        while index < len(self.text):
            char = self.text[index]
            if char == "\\":
                index += 2
            elif char == '"':
                return index + 1
            else:
                index += 1
        raise ValueError("Unterminated JSON string")

    def _value(self, index: int) -> int:
        index = self._ws(index)
        if index >= len(self.text):
            raise ValueError("Unexpected end of JSON")
        char = self.text[index]
        if char == '"':
            return self._string(index)
        if char == "{":
            return self._object(index)[1]
        if char == "[":
            return self._array(index)[1]
        match = re.match(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|true|false|null",
                         self.text[index:])
        if not match or match.end() == 0:
            raise ValueError("Invalid JSON value")
        return index + match.end()

    def _object(self, index: int) -> tuple[dict[str, tuple[int, int]], int]:
        if self.text[index] != "{":
            raise ValueError("Invalid JSON object position")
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
                raise ValueError("Invalid JSON object member")
            value_start = self._ws(index + 1)
            value_end = self._value(value_start)
            if key in members:
                raise ValueError("Duplicate JSON key: " + key)
            members[key] = (value_start, value_end)
            index = self._ws(value_end)
            if index < len(self.text) and self.text[index] == ",":
                index = self._ws(index + 1)
                continue
            if index < len(self.text) and self.text[index] == "}":
                return members, index + 1
            raise ValueError("Invalid JSON object separator")
        raise ValueError("Unterminated JSON object")

    def _array(self, index: int) -> tuple[list[tuple[int, int]], int]:
        if self.text[index] != "[":
            raise ValueError("Invalid JSON array position")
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
            raise ValueError("Invalid JSON array separator")
        raise ValueError("Unterminated JSON array")

    def object_member(self, start: int, key: str) -> tuple[int, int]:
        members, _ = self._object(start)
        if key not in members:
            raise ValueError("Missing JSON key: " + key)
        return members[key]

    def array_bounds(self, start: int) -> tuple[int, int]:
        values, end = self._array(start)
        return start, end

    def array_count(self, start: int) -> int:
        return len(self._array(start)[0])


def _insert_acl_methods(text: str, object_name: str, methods: list[str]) -> str:
    """Insert methods into role.<scope>.ubus.<object> with minimal text edits."""
    document = _load_acl(text)
    role = document.get(ACL_ROLE)
    if not isinstance(role, dict):
        raise ValueError("Missing luci-app-mu300 ACL role")
    scope = role.get(object_name)
    if not isinstance(scope, dict):
        raise ValueError("Missing luci-app-mu300 " + object_name + " ACL")
    ubus = scope.get("ubus")
    if not isinstance(ubus, dict) or "mu300dash" not in ubus:
        raise ValueError("Missing mu300dash " + object_name + " ACL")
    existing = ubus["mu300dash"]
    if (
        not isinstance(existing, list)
        or any(not isinstance(item, str) for item in existing)
        or len(existing) != len(set(existing))
    ):
        raise ValueError("Invalid mu300dash " + object_name + " ACL")
    missing = [method for method in methods if method not in existing]
    if not missing or "*" in existing:
        return text

    layout = _JsonLayout(text)
    role_start, _ = layout.object_member(0, ACL_ROLE)
    scope_start, _ = layout.object_member(role_start, object_name)
    ubus_start, _ = layout.object_member(scope_start, "ubus")
    array_start, _ = layout.object_member(ubus_start, "mu300dash")
    array_open, array_end = layout.array_bounds(array_start)
    array_close = array_end - 1

    newline = "\r\n" if "\r\n" in text else "\n"
    multiline = "\n" in text[array_open + 1:array_close]
    had_methods = bool(existing)
    if multiline:
        body = text[array_open + 1:array_close]
        indent_match = re.search(r"(?m)^([ \t]+)\"", body)
        if indent_match:
            indent = indent_match.group(1)
        else:
            indent = "  "
        trailing = len(body) - len(body.rstrip(" \t\r\n"))
        insert_at = array_close - trailing
        if had_methods:
            addition = "".join(
                "," + newline + indent + json.dumps(method)
                for method in missing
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


def _patched_acl(text: str) -> str:
    document = _load_acl(text)
    role = document.get(ACL_ROLE)
    if not isinstance(role, dict):
        raise ValueError("Missing luci-app-mu300 ACL role")
    read = role.get("read")
    if not isinstance(read, dict) or not isinstance(read.get("ubus"), dict):
        raise ValueError("Missing luci-app-mu300 read ACL")
    read_methods = read["ubus"].get("mu300dash")
    if (
        not isinstance(read_methods, list)
        or any(not isinstance(item, str) for item in read_methods)
        or len(read_methods) != len(set(read_methods))
    ):
        raise ValueError("Invalid mu300dash read ACL")

    write = role.get("write")
    if not isinstance(write, dict) or not isinstance(write.get("ubus"), dict):
        raise ValueError("Missing luci-app-mu300 write ACL")
    write_methods = write["ubus"].get("mu300dash")
    if (
        not isinstance(write_methods, list)
        or any(not isinstance(item, str) for item in write_methods)
        or len(write_methods) != len(set(write_methods))
    ):
        raise ValueError("Invalid mu300dash write ACL")

    updated = _insert_acl_methods(text, "read", ["sim_pin_get"])
    updated = _insert_acl_methods(updated, "write", list(WRITE_PIN_METHODS))

    checked = _load_acl(updated)[ACL_ROLE]
    read_after = checked["read"]["ubus"]["mu300dash"]
    write_after = checked["write"]["ubus"]["mu300dash"]
    if "*" not in read_after and "sim_pin_get" not in read_after:
        raise ValueError("Failed to grant sim_pin_get read ACL")
    if "*" not in write_after and not all(
        method in write_after for method in WRITE_PIN_METHODS
    ):
        raise ValueError("Failed to grant SIM PIN write ACL")
    return updated


def _do_list_json(text: str) -> dict:
    match = re.search(
        r"do_list\(\)\s*\{\s*\r?\n[ \t]*cat <<EOF[ \t]*\r?\n"
        r"([ \t]*\{.*?\r?\n[ \t]*\})\r?\nEOF(?:\r?\n|$)",
        text,
        re.DOTALL,
    )
    if not match:
        raise ValueError("Unrecognized mu300dash do_list block")
    try:
        value = json.loads(match.group(1), object_pairs_hook=_unique_object)
    except json.JSONDecodeError as error:
        raise ValueError("Invalid mu300dash do_list JSON") from error
    if not isinstance(value, dict):
        raise ValueError("Invalid mu300dash do_list object")
    return value


def _has_direct_pin_dispatch(text: str) -> bool:
    pattern = (
        r'if\s+\[\s*"\$\{1:-\}"\s*=\s*call\s*\];\s*then\s*'
        r'case\s+"\$\{2:-\}"\s+in\s+'
        r'sim_pin_get\|sim_pin_unlock\|sim_pin_set\|sim_pin_change\)'
        r'\s*exec\s+/usr/bin/ucode\s+"\$DASH/sim-pin"\s+"\$2"'
        r'\s*;;\s*esac\s*fi'
    )
    return bool(re.search(pattern, text, re.DOTALL))


def _patched_dash(data: bytes) -> bytes:
    if _sha256(data) in (UPSTREAM_DASH_SHA256, UPSTREAM_DASH_CRLF_SHA256):
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("mu300dash is not UTF-8") from error
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
        had_bom = True
    else:
        had_bom = False
    newline = "\r\n" if "\r\n" in text else "\n"

    mentions_pin = any(method in text for method in PIN_METHODS)
    if MARKER in text:
        if not _has_direct_pin_dispatch(text):
            raise ValueError("Existing NX302J marker has an unexpected dispatch")
        declarations = _do_list_json(text)
        declared_pin = sorted(
            method for method in declarations if method.startswith("sim_pin")
        )
        if (
            declared_pin != sorted(PIN_METHODS)
            or any(
                declarations[method] != PIN_DECLARATIONS[method]
                for method in PIN_METHODS
            )
        ):
            raise ValueError(
                "Existing NX302J PIN declarations do not match the four upstream methods"
            )
        encoded = text.encode("utf-8")
        return (b"\xef\xbb\xbf" + encoded) if had_bom else encoded
    if mentions_pin:
        raise ValueError("Refusing partial or unknown existing SIM PIN methods")

    dash_line = "DASH=${MU300_DASH_BIN:-/usr/libexec/unisoc-modem}"
    if text.count(dash_line) != 1:
        raise ValueError("Unrecognized mu300dash DASH assignment")
    do_list = re.search(
        r"do_list\(\)\s*\{\s*\r?\n[ \t]*cat <<EOF[ \t]*\r?\n[ \t]*\{\s*\r?\n",
        text,
    )
    if not do_list:
        raise ValueError("Unrecognized mu300dash do_list layout")
    if text.count("do_list()") != 1:
        raise ValueError("Multiple mu300dash do_list definitions")
    if any(method in text[do_list.start():do_list.start() + 8000]
           for method in PIN_METHODS):
        raise ValueError("Unexpected SIM PIN declarations in mu300dash")

    dispatch = [
        "# " + MARKER + ": bypass generic AT history and method logging.",
        'if [ "${1:-}" = call ]; then',
        '    case "${2:-}" in',
        "        sim_pin_get|sim_pin_unlock|sim_pin_set|sim_pin_change)",
        '            exec /usr/bin/ucode "$DASH/sim-pin" "$2"',
        "            ;;",
        "    esac",
        "fi",
    ]
    declaration_lines = []
    for method in ("sim_pin_get", "sim_pin_set", "sim_pin_change", "sim_pin_unlock"):
        declaration_lines.append(
            "\t" + json.dumps(method) + ": " + json.dumps(
                PIN_DECLARATIONS[method], ensure_ascii=False, separators=(", ", ": ")
            ) + ","
        )

    dash_match = re.search(
        r"(?m)^DASH=\$\{MU300_DASH_BIN:-/usr/libexec/unisoc-modem\}[ \t]*\r?$",
        text,
    )
    if not dash_match:
        raise ValueError("Unrecognized mu300dash DASH line")
    dash_end = dash_match.end()
    if dash_end > 0 and text[dash_end - 1:dash_end] == "\r":
        dash_end -= 1
    updated = (
        text[:dash_end]
        + newline
        + newline.join(dispatch)
        + text[dash_end:]
    )
    do_list = re.search(
        r"do_list\(\)\s*\{\s*\r?\n[ \t]*cat <<EOF[ \t]*\r?\n[ \t]*\{\s*\r?\n",
        updated,
    )
    if not do_list:
        raise ValueError("Unrecognized mu300dash do_list layout after dispatch")
    declarations = "".join(line + newline for line in declaration_lines)
    updated = updated[:do_list.end()] + declarations + updated[do_list.end():]

    parsed = _do_list_json(updated)
    for method, schema in PIN_DECLARATIONS.items():
        if parsed.get(method) != schema:
            raise ValueError("Patched mu300dash declaration mismatch: " + method)
    if not _has_direct_pin_dispatch(updated):
        raise ValueError("Failed to add direct SIM PIN dispatch")
    encoded = updated.encode("utf-8")
    if had_bom:
        encoded = b"\xef\xbb\xbf" + encoded
    return encoded


def _resolve_root(root: Path) -> Path:
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("Target root is not a directory")
    marker = root / "etc/e5/device-profile"
    if marker.is_symlink() or not marker.is_file():
        raise ValueError("Missing NX302J device profile")
    try:
        profile = marker.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as error:
        raise ValueError("Invalid NX302J device profile") from error
    if profile != PROFILE:
        raise ValueError("Panel PIN profile belongs to another board")
    return root


def _target(root: Path, relative: PurePosixPath) -> Path:
    path = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Refusing symlink target: " + relative.as_posix())
    for parent in list(path.parents):
        if parent == root:
            break
        if parent.exists() and not parent.is_dir():
            raise ValueError("Invalid target parent: " + str(parent))
    return path


def _existing_file(root: Path, relative: PurePosixPath) -> Path | None:
    path = _target(root, relative)
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("Target is not a file: " + relative.as_posix())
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


def _installed_owners(root: Path) -> dict[str, bool]:
    t551m_init = _existing_file(root, PurePosixPath("etc/init.d/t551m-at"))
    t551m_owner = any(
        _existing_file(root, PurePosixPath(path)) is not None
        for path in (
            "opt/e5/t551m-atd",
            "usr/libexec/unisoc-modem/t551m-atd",
        )
    )
    t551m = t551m_init is not None and t551m_owner
    legacy_client = _existing_file(root, PurePosixPath("opt/mu300/bin/mu300-at"))
    legacy_wrapper = any(
        _existing_file(root, PurePosixPath(path)) is not None
        for path in (
            "opt/mu300/bin/mobile-data",
            "etc/init.d/mu300-atd",
            "etc/init.d/mu300cell",
        )
    )
    legacy = (
        legacy_client is not None
        and legacy_wrapper
        and _legacy_client_safe(root)
    )
    if not t551m and not legacy:
        raise ValueError(
            "No safe AT owner installed: need t551m-atd or daemon-only mu300-at"
        )
    return {"t551m": t551m, "legacy": legacy}


@dataclass(frozen=True)
class _Plan:
    changes: tuple[tuple[Path, bytes, int], ...]
    managed: tuple[tuple[str, bytes, int], ...]


def _plan(root: Path) -> _Plan:
    root = _resolve_root(root)
    _installed_owners(root)
    payload = _load_payload()

    dash_path = _existing_file(root, DASH_PATH)
    if dash_path is None:
        raise ValueError("Missing mu300dash")
    dash_original = dash_path.read_bytes()
    dash_updated = _patched_dash(dash_original)

    acl_path = _existing_file(root, ACL_PATH)
    if acl_path is None:
        raise ValueError("Missing luci-app-mu300 rpcd ACL")
    try:
        acl_text = acl_path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("Invalid mu300 rpcd ACL encoding") from error
    acl_updated = _patched_acl(acl_text).encode("utf-8")

    desired: dict[PurePosixPath, tuple[bytes, int]] = {
        DASH_PATH: (dash_updated, MANAGED_MODES[DASH_PATH]),
        ACL_PATH: (acl_updated, MANAGED_MODES[ACL_PATH]),
        SIM_PIN_PATH: (payload[SIM_PIN_PATH], MANAGED_MODES[SIM_PIN_PATH]),
        SIM_PIN_UC_PATH: (
            payload[SIM_PIN_UC_PATH],
            MANAGED_MODES[SIM_PIN_UC_PATH],
        ),
        ADAPTER_PATH: (payload[ADAPTER_PATH], MANAGED_MODES[ADAPTER_PATH]),
    }

    changes = []
    for relative, (data, mode) in desired.items():
        path = _target(root, relative)
        if path.exists():
            if not path.is_file():
                raise ValueError("Target is not a file: " + relative.as_posix())
            current = path.read_bytes()
        else:
            current = None
        if current is not None:
            if current != data:
                if relative == SIM_PIN_UC_PATH:
                    if _sha256(current.replace(b"\r\n", b"\n")) != (
                        UPSTREAM_SIM_PIN_UC_SHA256
                    ):
                        raise ValueError(
                            "Refusing to overwrite unexpected sim-pin.uc; "
                            "expected the unmodified e12e6b0 core"
                        )
                if relative == SIM_PIN_PATH:
                    allowed = (
                        _sha256(current) == UPSTREAM_SIM_PIN_RUNNER_SHA256
                        or _sha256(current) == UPSTREAM_SIM_PIN_RUNNER_CRLF_SHA256
                        or MARKER.encode() in current
                    )
                    if not allowed:
                        raise ValueError(
                            "Refusing to overwrite unexpected sim-pin runner"
                        )
                if relative == ADAPTER_PATH and MARKER.encode() not in current:
                    raise ValueError(
                        "Refusing to overwrite unexpected nx-sim-pin.uc"
                    )
        mode_changed = (
            os.name != "nt"
            and path.exists()
            and stat.S_IMODE(path.stat().st_mode) != mode
        )
        if current != data or mode_changed:
            changes.append((path, data, mode))

    managed = tuple(
        (relative.as_posix(), data, mode)
        for relative, (data, mode) in sorted(
            desired.items(), key=lambda item: item[0].as_posix()
        )
    )
    return _Plan(tuple(changes), managed)


def _write_atomic(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + ".panel-pin.tmp")
    try:
        temporary.write_bytes(data)
        if os.name != "nt":
            temporary.chmod(mode)
        os.replace(temporary, path)
        if os.name != "nt":
            path.chmod(mode)
    finally:
        temporary.unlink(missing_ok=True)


def _write_archive(output: Path, managed: tuple[tuple[str, bytes, int], ...]) -> None:
    output = Path(output)
    if output.exists() and (output.is_symlink() or output.is_dir()):
        raise ValueError("Archive output is not a regular file path")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.parent.is_symlink():
        raise ValueError("Refusing symlink archive directory")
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
    temporary = output.with_name("." + output.name + ".panel-pin.tmp")
    try:
        temporary.write_bytes(buffer.getvalue())
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


def check(root: Path) -> tuple[str, ...]:
    """Return managed paths that would change, without writing anything."""
    plan = _plan(Path(root))
    return tuple(str(path) for path, _data, _mode in plan.changes)


def stage(root: Path, archive: Path | None = None) -> tuple[str, ...]:
    """Apply the four-method SIM PIN increment to an existing NX302J root."""
    plan = _plan(Path(root))
    for path, data, mode in plan.changes:
        _write_atomic(path, data, mode)
    if archive is not None:
        _write_archive(Path(archive), plan.managed)
    return tuple(str(path) for path, _data, _mode in plan.changes)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--root",
        type=Path,
        help="existing NX302J OpenWrt root to patch",
    )
    action.add_argument(
        "--check",
        type=Path,
        help="validate an existing NX302J root without writing",
    )
    parser.add_argument(
        "--archive",
        type=Path,
        help="also write a deterministic overlay archive of the managed increment",
    )
    args = parser.parse_args(argv)
    if args.archive is not None and args.root is None:
        parser.error("--archive requires --root")
    try:
        if args.check is not None:
            changed = check(args.check)
        else:
            changed = stage(args.root, archive=args.archive)
    except (ValueError, OSError) as error:
        print("panel-pin: " + str(error))
        return 2
    print("changed: " + (", ".join(changed) if changed else "none"))
    if args.archive is not None:
        print("archive: " + str(args.archive))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
