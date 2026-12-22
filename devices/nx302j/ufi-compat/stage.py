#!/usr/bin/env python3
"""Install the NX302J UFI-TOOLS hotspot and read-only device overlays offline."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Dict, Tuple


def _replace_file(source, target):
    """Atomic replace on POSIX, copy fallback for Windows offline tests."""
    try:
        os.replace(source, target)
    except OSError:
        if os.name != 'nt':
            raise
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass


HERE = Path(__file__).resolve().parent
MARKER = "NX302J_UFI_COMPAT_V1"
BRIDGE_MARKER = "NX302J_UFI_COMPAT_BRIDGE_V1"
LEGACY_MARKER = "NX302J_HOTSPOT_UFI_OVERLAY_V1"

UI_COMPAT = "usr/lib/ufi-tools/ufitools/api/ui_compat.py"
UI_INIT = "usr/lib/ufi-tools/ufitools/api/__init__.py"
APP = "usr/lib/ufi-tools/ufitools/app.py"
AUTH = "usr/lib/ufi-tools/ufitools/auth.py"
CONTROL = "usr/lib/ufi-tools/ufitools/control.py"
UIFIELDS = "usr/lib/ufi-tools/ufitools/uifields.py"
CONFIG = "var/lib/ufi-tools/config.json"
TARGET_CONFIG = "etc/ufi-tools/config.json"
ADAPTER = "usr/lib/ufi-tools/ufitools/api/nx_ufi.py"
BRIDGE = "usr/libexec/nx302j/ufi-hotspot.uc"
LEGACY_HOTSPOT_UFI = "usr/libexec/unisoc-modem/hotspot-ufi.uc"
DEVICE_AGGREGATOR = "usr/libexec/nx302j/ufi-device.uc"
DEVICE_ADAPTER = "usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py"
DEVICE_ROUTES = "usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py"
KANO_ROUTES = "usr/lib/ufi-tools/ufitools/api/nx_ufi_kano_routes.py"
PROFILE = "etc/e5/device-profile"

UPSTREAM_UI_SHA256 = "5dcd4f92c77111e7155fc87dbd7657ec3fcc61dafb963ec96876d2769a0c77d5"
PATCHED_UI_SHA256 = "972995f183ba4ff0533f34d401308c4102147bb6b2c60d0926800703da7d28f4"
PREVIOUS_ROUTES_UI_SHA256 = (
    "7d9d2c9a4a2adf3daf2cf86f3b0fe2f98cad5c16e9fe6b77a5532480893a9838"
)
PREVIOUS_EMPTY_FALLBACK_UI_SHA256 = (
    "7db098e1a5aa79f55550b8410cbea4433d4e0065cb224956891498328c188ce2"
)
PREVIOUS_FULL_SNAPSHOT_UI_SHA256 = (
    "9c7aa6267b4658a46f078c280b7c4702f764a6eed5700607cec0c479d5643455"
)
PREVIOUS_DEVICE_FIELDS_UI_SHA256 = (
    "9f90caa86e05ad8d515e8927b838d77d298130cd7e9d597d0d99815782b4232c"
)
PREVIOUS_PATCHED_UI_SHA256 = "6503df63b7bcd427a7a35dc6bea93c4e064f76162213eccc0ce00963a6f78ee1"
LEGACY_PATCHED_UI_SHA256 = "e6d64933831899dfbdd4ea44693504de7ec2e1e20e89b9f3aa1cbfa3031ad70a"
LEGACY_FILES_SHA256 = {
    "usr/libexec/unisoc-modem/hotspot-bridge.uc":
        "cd00b2d275b60effb7ec87a3eb2a0bcd57d011e00d0c0ff8100cda7fcfba723d",
    "usr/lib/ufi-tools/ufitools/api/nx_hotspot.py":
        "aa1c2030edccca9c95498f8125bf39715d62ede225252035a95fb3aecf2546ee",
    LEGACY_HOTSPOT_UFI:
        "18c03c3817e51888e9835239997ae1c99b36c3b83b0566091c164292b797a7d0",
}
WEAK_TOKEN_SHA256 = "8c6976e5b5410415bde908bd4dee15dfb167a9c873fc4bb8a81f6f2ab448a918"
REQUIRED_UPSTREAM_SHA256 = {
    UI_INIT: "a60c5d68eecec76369e50c1b5a50bbd1625d11d66edd7d4f9506dc5012ac9ce7",
    APP: "436e2d1b3774b51a634b11db0b1a4ea87522f9e9d5ffc9454f7846cd79365a17",
    AUTH: "faf27845f66d9646f4486258cbf691fc140a9d1a826d76f3977dfd7f9804ef95",
    CONTROL: "62341cb44f2d2d8ba5b50aaf177e82b94bceb2b3e6172db1645b23d5906ea62b",
    UIFIELDS: "bccd6a302bfd27725fac6aef5a1b489d452a17c406390df057fef15e3f11aa15",
}
TEMPLATE_SHA256 = {
    "nx-ufi-bridge.uc": "69cbabc0d5b191996ff371a4314a5fa02cdb4474ebdc1fe47e354fbe24a079e9",
    "nx_ufi.py": "4ed3419db9e01176d59e10518fc9206200f6d092a51aa369b5ccfb14d1b64924",
    "nx_ufi_device_routes.py": "bed605ae5a1330e4509271619986884e20cdaae0ae3783ce705ea8552f0b6c9c",
    "nx_ufi_kano_routes.py": "40f59d8590bb79ffc99cd346928c666114a8e46b9e2ff05c7ec8eb19b2c3d8f1",
    "ufi-device.uc": "e9ba7bb2011b91599e8a8006b01fa62e59c4b1d9bd65ea26d1f51d26414374e2",
    "nx_ufi_device.py": "cdb2e0659b6440545eb4031b629267fbe6b200bd5ee91054b99cfcb5591dfe69",
}

IMPORT_ANCHOR = "from ..uifields import UiFields, qr_placeholder_svg\n"
PREVIOUS_IMPORT_PATCH = (
    IMPORT_ANCHOR
    + "\n# NX302J_UFI_COMPAT_V1: route hotspot fields/actions through standard UCI hotspot.\n"
    + "from . import nx_ufi as _nx_ufi\n"
    + "from . import nx_ufi_device_routes as _nx_ufi_device_routes\n"
)
IMPORT_PATCH = (
    PREVIOUS_IMPORT_PATCH
    + "from . import nx_ufi_kano_routes as _nx_ufi_kano_routes\n"
)

FIELDS_ANCHOR = """        payload: Dict[str, Any] = {}
        for name in names:
            if not name:
                continue
            if name == "queryWiFiModuleSwitch":
                payload[name] = "1" if control.hotspot_status().get("active") else "0"
            elif name == "queryAccessPointInfo":
                payload[name] = fields.access_point_list()
            elif name == "queryDeviceAccessControlList":
"""
FIELDS_PATCH = """        payload: Dict[str, Any] = {}
        hotspot_names = [name for name in names if name in _nx_ufi.HOTSPOT_QUERIES]
        device_names = [name for name in names if name in _nx_ufi.DEVICE_FIELDS]
        hotspot_values: Dict[str, Any] = {}
        if hotspot_names:
            try:
                hotspot_values = _nx_ufi.hotspot_fields(hotspot_names)
            except _nx_ufi.NxUfiError as exc:
                raise ApiError(str(exc), 500) from None
        device_values: Dict[str, Any] = {}
        if device_names:
            try:
                device_values = _nx_ufi.device_fields(device_names)
            except _nx_ufi.NxUfiError as exc:
                raise ApiError(str(exc), 500) from None
        for name in names:
            if not name:
                continue
            if name in _nx_ufi.HOTSPOT_QUERIES:
                payload.update(hotspot_values)
            elif name in _nx_ufi.DEVICE_FIELDS:
                payload[name] = device_values[name]
            elif name == "queryDeviceAccessControlList":
"""

FIELDS_FALLBACK_ANCHOR = '                payload[name] = fields.get_many([name])[name]\n'
FIELDS_EMPTY_FALLBACK = '                payload[name] = ""\n'
FIELDS_FALLBACK_PATCH = (
    '                payload[name] = _nx_ufi.web_fields([name]).get(name, "")\n'
)

ACTION_ANCHOR = """        try:
            result = _dispatch(app, control, action, form)
        except system_control.ControlError as exc:
            raise ApiError(str(exc))
"""
ACTION_PATCH = """        if action in _nx_ufi.HOTSPOT_ACTIONS:
            try:
                return json_response(_nx_ufi.hotspot_action(form))
            except _nx_ufi.NxUfiError as exc:
                raise ApiError(str(exc), 500) from None
        if action == "SET_USB_NETWORK_PROTOCAL":
            try:
                return json_response(_nx_ufi.usb_network_action(form))
            except _nx_ufi.NxUfiError as exc:
                raise ApiError(str(exc), 500) from None
        try:
            result = _dispatch(app, control, action, form)
        except system_control.ControlError as exc:
            raise ApiError(str(exc))
"""

PREVIOUS_FIELDS_PATCH = """        payload: Dict[str, Any] = {}
        hotspot_names = [name for name in names if name in _nx_ufi.HOTSPOT_QUERIES]
        hotspot_values: Dict[str, Any] = {}
        if hotspot_names:
            try:
                hotspot_values = _nx_ufi.hotspot_fields(hotspot_names)
            except _nx_ufi.NxUfiError as exc:
                raise ApiError(str(exc), 500) from None
        for name in names:
            if not name:
                continue
            if name in _nx_ufi.HOTSPOT_QUERIES:
                payload.update(hotspot_values)
            elif name == "queryDeviceAccessControlList":
"""

PREVIOUS_ACTION_PATCH = """        if action in _nx_ufi.HOTSPOT_ACTIONS:
            try:
                return json_response(_nx_ufi.hotspot_action(form))
            except _nx_ufi.NxUfiError as exc:
                raise ApiError(str(exc), 500) from None
        try:
            result = _dispatch(app, control, action, form)
        except system_control.ControlError as exc:
            raise ApiError(str(exc))
"""

REGISTER_ANCHOR = """    # Diagnostics: what the compatibility layer answers.
    router.add("GET", "/api/linux/ui_compat", lambda request: json_response({
        "enabled": True,
        "supported_actions": list(_SUPPORTED_ACTIONS),
        "unsupported_actions": _UNSUPPORTED_ACTIONS,
    }))
"""
PREVIOUS_REGISTER_PATCH = REGISTER_ANCHOR + """
    # Read-only UFI Panel device routes backed by the NX302J aggregator.
    _nx_ufi_device_routes.register(router)
"""
REGISTER_PATCH = REGISTER_ANCHOR + """
    # UFI Panel device routes backed by the NX302J aggregator.
    _nx_ufi_device_routes.register(router, app=app)

    # UFI Panel 1.9.3 hotspot and device-management contract.
    _nx_ufi_kano_routes.register(router, app=app)
"""

LEGACY_IMPORT_PATCH = (
    IMPORT_ANCHOR
    + "\n# NX302J_HOTSPOT_UFI_OVERLAY_V1: route UFI hotspot fields/actions to the NX owner.\n"
    + "from . import nx_hotspot as _nx_hotspot\n"
)
LEGACY_FIELDS_PATCH = """        payload: Dict[str, Any] = {}
        hotspot_names = [name for name in names if name in _nx_hotspot.HOTSPOT_QUERIES]
        hotspot_payload: Dict[str, Any] = {}
        if hotspot_names:
            try:
                hotspot_payload = _nx_hotspot.hotspot_fields(hotspot_names)
            except _nx_hotspot.NxHotspotError as exc:
                raise ApiError(str(exc), getattr(exc, "status", 500)) from None
        for name in names:
            if not name:
                continue
            if name in _nx_hotspot.HOTSPOT_QUERIES:
                payload.update(hotspot_payload)
            elif name == "queryDeviceAccessControlList":
"""
LEGACY_STATUS_PATCH = """    router.add("GET", "/api/ui/fields", get_cmd)

    def hotspot_status(request):
        try:
            payload = _nx_hotspot.hotspot_status(request.q("job_id"))
        except _nx_hotspot.NxHotspotError as exc:
            raise ApiError(str(exc), getattr(exc, "status", 500)) from None
        return json_response(payload)

    router.add("GET", "/api/linux/hotspot-status", hotspot_status)
"""
LEGACY_ACTION_PATCH = """        if action in _nx_hotspot.HOTSPOT_ACTIONS:
            try:
                result = _nx_hotspot.hotspot_action(form)
            except _nx_hotspot.NxHotspotError as exc:
                raise ApiError(str(exc), getattr(exc, "status", 500)) from None
            return json_response(result)
        try:
            result = _dispatch(app, control, action, form)
        except system_control.ControlError as exc:
            raise ApiError(str(exc))
"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mode_enforced() -> bool:
    return os.name != "nt"


def _file_mode(path: Path) -> int | None:
    if not _mode_enforced():
        return None
    return stat.S_IMODE(path.stat().st_mode)


def _normalized(data: bytes, label: str) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid UTF-8 in " + label) from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _replace_once(text: str, anchor: str, replacement: str, label: str) -> str:
    if text.count(replacement) == 1:
        return text
    if text.count(anchor) != 1:
        raise ValueError("unrecognized " + label + " anchor")
    return text.replace(anchor, replacement, 1)


def _inspect_config(raw: bytes) -> str | None:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "config.json is not valid UTF-8 JSON"
    if not isinstance(parsed, dict):
        return "config.json must contain a JSON object"
    if parsed.get("login_token_enabled") is not True:
        return "login_token_enabled must be true"
    token = parsed.get("login_token")
    if not isinstance(token, str) or len(token.strip()) != 64:
        return "login_token must be a 64-character SHA-256 hash"
    normalized = token.strip().lower()
    if any(char not in "0123456789abcdef" for char in normalized):
        return "login_token must be a 64-character SHA-256 hash"
    if normalized == WEAK_TOKEN_SHA256:
        return "upstream default weak login_token is forbidden"
    if parsed.get("kano_weak_token") is True:
        return "kano_weak_token must not be true"
    return None


def _migrate_legacy_ui_compat(text: str) -> str:
    replacements = (
        (LEGACY_IMPORT_PATCH, IMPORT_PATCH, "legacy ui_compat.py import"),
        (LEGACY_FIELDS_PATCH, FIELDS_PATCH, "legacy ui_compat.py fields"),
        (LEGACY_STATUS_PATCH, '    router.add("GET", "/api/ui/fields", get_cmd)\n',
         "legacy ui_compat.py status"),
        (LEGACY_ACTION_PATCH, ACTION_PATCH, "legacy ui_compat.py actions"),
    )
    for old, new, label in replacements:
        if text.count(old) != 1:
            raise ValueError("unknown legacy patched ui_compat.py content: " + label)
        text = text.replace(old, new, 1)
    text = _replace_once(
        text, FIELDS_FALLBACK_ANCHOR, FIELDS_FALLBACK_PATCH,
        "ui_compat.py fields fallback",
    )
    text = _replace_once(text, REGISTER_ANCHOR, REGISTER_PATCH, "ui_compat.py register")
    encoded = text.encode("utf-8")
    if (
        text.count(MARKER) != 1
        or LEGACY_MARKER in text
        or _sha256(encoded) != PATCHED_UI_SHA256
    ):
        raise ValueError("migrated ui_compat.py hash mismatch")
    return text


def _migrate_device_fields_ui_compat(text: str) -> str:
    text = _replace_once(
        text,
        PREVIOUS_FIELDS_PATCH,
        FIELDS_PATCH,
        "previous ui_compat.py fields",
    )
    text = _replace_once(
        text,
        PREVIOUS_ACTION_PATCH,
        ACTION_PATCH,
        "previous ui_compat.py actions",
    )
    text = _replace_once(
        text, FIELDS_FALLBACK_ANCHOR, FIELDS_FALLBACK_PATCH,
        "ui_compat.py fields fallback",
    )
    if _sha256(text.encode("utf-8")) != PREVIOUS_ROUTES_UI_SHA256:
        raise ValueError("migrated ui_compat.py hash mismatch")
    return text


def _upgrade_kano_routes(text: str) -> str:
    text = _replace_once(
        text,
        PREVIOUS_IMPORT_PATCH,
        IMPORT_PATCH,
        "ui_compat.py kano imports",
    )
    text = _replace_once(
        text,
        PREVIOUS_REGISTER_PATCH,
        REGISTER_PATCH,
        "ui_compat.py kano register",
    )
    if _sha256(text.encode("utf-8")) != PATCHED_UI_SHA256:
        raise ValueError("migrated ui_compat.py hash mismatch")
    return text


def patch_ui_compat(raw: bytes) -> bytes:
    text = _normalized(raw, "ui_compat.py")
    digest = _sha256(text.encode("utf-8"))
    if MARKER in text or LEGACY_MARKER in text:
        if text.count(MARKER) == 1 and LEGACY_MARKER not in text:
            if digest == PATCHED_UI_SHA256:
                return text.encode("utf-8")
            if digest == PREVIOUS_ROUTES_UI_SHA256:
                return _upgrade_kano_routes(text).encode("utf-8")
            if digest == PREVIOUS_FULL_SNAPSHOT_UI_SHA256:
                text = _replace_once(
                    text, FIELDS_FALLBACK_ANCHOR, FIELDS_FALLBACK_PATCH,
                    "ui_compat.py fields fallback",
                )
                if _sha256(text.encode("utf-8")) != PREVIOUS_ROUTES_UI_SHA256:
                    raise ValueError("migrated ui_compat.py hash mismatch")
            elif digest == PREVIOUS_EMPTY_FALLBACK_UI_SHA256:
                text = _replace_once(
                    text, FIELDS_EMPTY_FALLBACK, FIELDS_FALLBACK_PATCH,
                    "ui_compat.py fields fallback",
                )
                if _sha256(text.encode("utf-8")) != PREVIOUS_ROUTES_UI_SHA256:
                    raise ValueError("migrated ui_compat.py hash mismatch")
            elif digest == PREVIOUS_DEVICE_FIELDS_UI_SHA256:
                text = _migrate_device_fields_ui_compat(text)
            elif digest == PREVIOUS_PATCHED_UI_SHA256:
                old_comment = (
                    "# NX302J_UFI_COMPAT_V1: discover the standalone hostapd owner."
                )
                new_comment = (
                    "# NX302J_UFI_COMPAT_V1: route hotspot fields/actions "
                    "through standard UCI hotspot."
                )
                if text.count(old_comment) != 1:
                    raise ValueError("unknown patched ui_compat.py content")
                text = text.replace(old_comment, new_comment, 1)
                if _sha256(text.encode("utf-8")) != PREVIOUS_DEVICE_FIELDS_UI_SHA256:
                    raise ValueError("migrated ui_compat.py hash mismatch")
                text = _migrate_device_fields_ui_compat(text)
            else:
                raise ValueError("unknown patched ui_compat.py content")
            if _sha256(text.encode("utf-8")) != PATCHED_UI_SHA256:
                text = _upgrade_kano_routes(text)
            return text.encode("utf-8")
        if text.count(LEGACY_MARKER) == 1 and MARKER not in text:
            if digest != LEGACY_PATCHED_UI_SHA256:
                raise ValueError("unknown patched ui_compat.py content")
            return _migrate_legacy_ui_compat(text).encode("utf-8")
        raise ValueError("unknown patched ui_compat.py content")
    if digest != UPSTREAM_UI_SHA256:
        raise ValueError("unknown ui_compat.py source sha256: " + digest)
    text = _replace_once(text, IMPORT_ANCHOR, IMPORT_PATCH, "ui_compat.py import")
    text = _replace_once(text, FIELDS_ANCHOR, FIELDS_PATCH, "ui_compat.py fields")
    text = _replace_once(
        text, FIELDS_FALLBACK_ANCHOR, FIELDS_FALLBACK_PATCH,
        "ui_compat.py fields fallback",
    )
    text = _replace_once(text, ACTION_ANCHOR, ACTION_PATCH, "ui_compat.py actions")
    text = _replace_once(text, REGISTER_ANCHOR, REGISTER_PATCH, "ui_compat.py register")
    if text.count(MARKER) != 1 or _sha256(text.encode("utf-8")) != PATCHED_UI_SHA256:
        raise ValueError("patched ui_compat.py hash mismatch")
    return text.encode("utf-8")


def _is_link(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attributes & reparse)


def _reject_link_components(path: Path, label: str) -> None:
    candidate = path.expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current = current / part
        if _is_link(current):
            raise ValueError("symlink in " + label + ": " + str(path))
        if not current.exists():
            break


def _path(root: Path, relative: str, output: bool = False) -> Path:
    current = root
    parts = Path(relative).parts
    for index, part in enumerate(parts):
        current = current / part
        if _is_link(current):
            raise ValueError("symlink in managed path: " + relative)
        if index < len(parts) - 1 and current.exists() and not current.is_dir():
            raise ValueError("non-directory in managed path: " + relative)
        if index == len(parts) - 1 and not output and not current.is_file():
            raise ValueError("missing required file: " + relative)
    return current


def _pinned_baseline(root: Path) -> None:
    root = Path(root)
    _reject_link_components(root, "offline root")
    if not root.is_dir():
        raise ValueError("offline root is not a directory")
    for name, expected in REQUIRED_UPSTREAM_SHA256.items():
        source = _path(root, name)
        digest = _sha256(_normalized(source.read_bytes(), name).encode("utf-8"))
        if digest != expected:
            raise ValueError("unknown " + name + " source sha256: " + digest)


def _root(path: Path) -> Path:
    _reject_link_components(path, "offline root")
    root = path.expanduser()
    if not root.is_absolute():
        root = Path.cwd() / root
    root = root.resolve()
    if root == Path(root.anchor) or root == HERE or root in HERE.parents or HERE in root.parents:
        raise ValueError("refusing unsafe offline root")
    if not root.is_dir():
        raise ValueError("offline root is not a directory")
    profile = _path(root, PROFILE)
    if profile.read_text(encoding="ascii").strip() != "nx302j":
        raise ValueError("offline root is not NX302J")
    config = _path(root, TARGET_CONFIG)
    problem = _inspect_config(config.read_bytes())
    if problem is not None:
        raise ValueError("unsafe " + TARGET_CONFIG + ": " + problem)
    if _file_mode(config) not in (None, 0o600):
        raise ValueError("unsafe " + TARGET_CONFIG + ": permissions must be 0600")
    _pinned_baseline(root)
    return root


def _template(name: str, marker: str) -> bytes:
    path = None
    for directory in (HERE, HERE.parent / "ufi-device"):
        candidate = directory / name
        if _is_link(candidate):
            raise ValueError("symlink in template: " + name)
        if candidate.is_file():
            path = candidate
            break
    if path is None:
        raise ValueError("missing template: " + name)
    text = _normalized(path.read_bytes(), name)
    if text.count(marker) != 1:
        raise ValueError("template marker mismatch: " + name)
    encoded = (text if text.endswith("\n") else text + "\n").encode("utf-8")
    expected = TEMPLATE_SHA256.get(name)
    digest = _sha256(encoded)
    if expected is None or digest != expected:
        raise ValueError("unknown template sha256 for " + name + ": " + digest)
    return encoded


def _outputs(root: Path) -> Dict[str, Tuple[bytes, int]]:
    compat = patch_ui_compat(_path(root, UI_COMPAT).read_bytes())
    bridge = _template("nx-ufi-bridge.uc", BRIDGE_MARKER)
    adapter = _template("nx_ufi.py", MARKER)
    device_aggregator = _template("ufi-device.uc", "NX302J_UFI_DEVICE_V1")
    device_adapter = _template("nx_ufi_device.py", "NX302J_UFI_DEVICE_V1")
    device_routes = _template("nx_ufi_device_routes.py", "NX302J_UFI_DEVICE_ROUTES_V1")
    kano_routes = _template("nx_ufi_kano_routes.py", "NX302J_UFI_KANO_ROUTES_V1")
    outputs = {
        BRIDGE: (bridge, 0o755),
        ADAPTER: (adapter, 0o644),
        DEVICE_AGGREGATOR: (device_aggregator, 0o755),
        DEVICE_ADAPTER: (device_adapter, 0o644),
        DEVICE_ROUTES: (device_routes, 0o644),
        KANO_ROUTES: (kano_routes, 0o644),
        UI_COMPAT: (compat, 0o644),
    }
    for name in (
        BRIDGE, ADAPTER, DEVICE_AGGREGATOR, DEVICE_ADAPTER,
        DEVICE_ROUTES, KANO_ROUTES,
    ):
        target = _path(root, name, output=True)
        if os.path.lexists(target) and target.read_bytes() != outputs[name][0]:
            raise ValueError("refusing to overwrite unknown file: " + name)
    return outputs


def _legacy_cleanup(root: Path) -> Tuple[str, ...]:
    ui_text = _normalized(_path(root, UI_COMPAT).read_bytes(), UI_COMPAT)
    legacy_ui = LEGACY_MARKER in ui_text
    obsolete = []
    for relative, expected in LEGACY_FILES_SHA256.items():
        target = _path(root, relative, output=True)
        if not os.path.lexists(target):
            continue
        if not target.is_file():
            raise ValueError("refusing to remove non-file legacy output: " + relative)
        digest = _sha256(_normalized(target.read_bytes(), relative).encode("utf-8"))
        if digest != expected:
            if legacy_ui or relative == LEGACY_HOTSPOT_UFI:
                raise ValueError("refusing to remove unknown legacy file: " + relative)
            continue
        obsolete.append(relative)
    return tuple(obsolete)


def _ensure_parent(root: Path, relative: str, created_dirs: list[Path]) -> Path:
    parts = Path(relative).parts[:-1]
    current = root
    for part in parts:
        current = current / part
        if _is_link(current):
            raise ValueError("symlink in managed path: " + relative)
        if current.exists():
            if not current.is_dir():
                raise ValueError("non-directory in managed path: " + relative)
            continue
        current.mkdir()
        if _mode_enforced():
            os.chmod(current, 0o755)
        created_dirs.append(current)
    return current


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_temp(parent: Path, name: str, data: bytes, mode: int) -> Path:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix="." + name + ".",
        suffix=".ufi-compat.tmp",
        dir=str(parent),
    )
    temporary = Path(temporary_name)
    opened = False
    try:
        with os.fdopen(descriptor, "wb") as stream:
            opened = True
            stream.write(data)
            stream.flush()
            if _mode_enforced():
                os.chmod(temporary, mode)
            os.fsync(stream.fileno())
        return temporary
    except BaseException:
        if not opened:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            if os.path.lexists(temporary):
                os.unlink(temporary)
        except OSError:
            pass
        raise


def _replace_with_original(target: Path, raw: bytes, mode: int) -> None:
    temporary = _write_temp(target.parent, target.name + ".restore", raw, mode)
    try:
        _replace_file(temporary, target)
    finally:
        try:
            if os.path.lexists(temporary):
                os.unlink(temporary)
        except OSError:
            pass


def _rollback(
    installed: list[tuple[Path, tuple[bytes, int] | None]],
    removed: list[tuple[Path, tuple[bytes, int]]],
) -> None:
    affected: set[Path] = set()
    for target, original in reversed(removed):
        try:
            _replace_with_original(target, original[0], original[1])
            affected.add(target.parent)
        except OSError:
            pass
    for target, original in reversed(installed):
        try:
            if original is None:
                if os.path.lexists(target):
                    os.unlink(target)
            else:
                _replace_with_original(target, original[0], original[1])
            affected.add(target.parent)
        except OSError:
            pass
    for directory in affected:
        try:
            _fsync_directory(directory)
        except OSError:
            pass


def _write(
    root: Path,
    outputs: Dict[str, Tuple[bytes, int]],
    retire: Tuple[str, ...] = (),
) -> Tuple[str, ...]:
    pending: list[tuple[str, Path, bytes, int, tuple[bytes, int] | None]] = []
    for name, (data, mode) in outputs.items():
        target = _path(root, name, output=True)
        if os.path.lexists(target):
            if not target.is_file():
                raise ValueError("refusing to replace non-file in offline root: " + name)
            current = target.read_bytes()
            current_mode = _file_mode(target)
            if current == data and (not _mode_enforced() or current_mode == mode):
                continue
            original = (
                current,
                current_mode if current_mode is not None else mode,
            )
        else:
            original = None
        pending.append((name, target, data, mode, original))

    obsolete: list[tuple[str, Path, tuple[bytes, int]]] = []
    for name in retire:
        target = _path(root, name, output=True)
        if not os.path.lexists(target):
            continue
        if not target.is_file():
            raise ValueError("refusing to remove non-file legacy output: " + name)
        mode = _file_mode(target)
        obsolete.append(
            (name, target, (target.read_bytes(), mode if mode is not None else 0o644))
        )
    if not pending and not obsolete:
        return ()

    created_dirs: list[Path] = []
    staged: list[tuple[str, Path, Path, tuple[bytes, int] | None]] = []
    installed: list[tuple[Path, tuple[bytes, int] | None]] = []
    removed: list[tuple[Path, tuple[bytes, int]]] = []
    success = False
    try:
        for name, target, data, mode, original in pending:
            parent = _ensure_parent(root, name, created_dirs)
            temporary = _write_temp(parent, target.name, data, mode)
            staged.append((name, target, temporary, original))
        for _name, target, temporary, original in staged:
            _replace_file(temporary, target)
            installed.append((target, original))
        for _name, target, original in obsolete:
            os.unlink(target)
            removed.append((target, original))
        affected = {
            target.parent for target, _original in installed
        } | {
            target.parent for target, _original in removed
        }
        for directory in sorted(affected, key=str):
            _fsync_directory(directory)
        success = True
        changed = [name for name, _target, _temporary, _original in staged]
        changed.extend(name for name, _target, _original in obsolete)
        return tuple(changed)
    except BaseException:
        _rollback(installed, removed)
        raise
    finally:
        for _name, _target, temporary, _original in staged:
            try:
                if os.path.lexists(temporary):
                    os.unlink(temporary)
            except OSError:
                pass
        if not success:
            for directory in reversed(created_dirs):
                try:
                    directory.rmdir()
                except OSError:
                    pass


def stage(path: Path) -> Dict[str, object]:
    root = _root(path)
    outputs = _outputs(root)
    retire = _legacy_cleanup(root)
    return {
        "root": str(root),
        "files": tuple(outputs),
        "changed": _write(root, outputs, retire),
    }


def check(path: Path) -> Dict[str, object]:
    root = _root(path)
    outputs = _outputs(root)
    issues = []
    for name, (data, mode) in outputs.items():
        target = _path(root, name, output=True)
        if not target.is_file():
            issues.append("missing:" + name)
        elif target.read_bytes() != data:
            issues.append("mismatch:" + name)
        elif _file_mode(target) not in (None, mode):
            issues.append("mode:" + name)
    return {"root": str(root), "files": tuple(outputs), "issues": tuple(issues)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = check(args.root) if args.check else stage(args.root)
    except (OSError, UnicodeError, ValueError) as exc:
        print("nx302j-ufi-stage: " + str(exc), file=sys.stderr)
        return 2
    if args.check and report["issues"]:
        print("NX302J UFI compat check failed: " + ",".join(report["issues"]), file=sys.stderr)
        return 2
    print("NX302J UFI compat ready: files=" + str(len(report["files"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
