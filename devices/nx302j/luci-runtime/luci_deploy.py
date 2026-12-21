"""Plan and apply a non-destructive LuCI contract deployment to an offline root."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any, Callable

from luci_adapt import (
    SAFE_PAGES_BY_ACL,
    SAFE_PAGES_BY_VIEW,
    SafePage,
    sanitized_acl_document,
)
from luci_checklist import deep_union
from luci_contract import (
    BLUETOOTH_SUBSTITUTION,
    BOOT_SUBSTITUTION,
    Contract,
    digest_bytes,
    json_bytes,
)

RETIRED_NX_VIEW_HASHES = {
    "www/luci-static/resources/view/mu300/sounds.js": frozenset(
        {
            "d4cc5ef0b2e3722c541c57fa4b02d88492bd5fdabca43161623765bfc3b51528",
        }
    ),
}

UPGRADABLE_UPSTREAM_RESOURCE_HASHES = {
    "www/luci-static/resources/modemmanager_helper.js": frozenset(
        {
            "91cd0167099719953688f41fb13153c5c13e5f3d7401672a9cd5e8d0fff023ac",
        }
    ),
    "www/luci-static/resources/view/modemmanager/status.js": frozenset(
        {
            "a59ed3e7cb3b91a468dc30e925d6751e740931252f07855298ee7064f7a00415",
        }
    ),
}

MODEM_MANAGER_PROTOCOL = (
    "www/luci-static/resources/protocol/modemmanager.js"
)


def _replace_file(source, target):
    """Atomic replace on POSIX, byte-copy fallback for Windows offline tests."""
    try:
        os.replace(source, target)
    except OSError:
        if os.name != "nt":
            raise
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass


@dataclass(frozen=True)
class DeployAction:
    action: str
    path: str
    category: str
    reason: str
    data: bytes

    def public(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "path": self.path,
            "category": self.category,
            "reason": self.reason,
            "bytes": len(self.data),
            "sha256": digest_bytes(self.data),
        }


def validate_offline_root(root: Path, require_marker: bool = True) -> Path:
    resolved = Path(root).resolve()
    if not resolved.is_dir():
        raise ValueError("Offline root must be an existing directory")
    if resolved == Path(resolved.anchor):
        raise ValueError("Refusing filesystem root as deployment target")
    if require_marker:
        marker = resolved / "etc/openwrt_release"
        if not marker.is_file() or marker.is_symlink():
            raise ValueError("Offline root lacks regular etc/openwrt_release marker")
    return resolved


def safe_destination(root: Path, relative: str) -> Path:
    relative_path = Path(relative)
    if relative_path.is_absolute() or ".." in relative_path.parts:
        raise ValueError(f"Unsafe deployment path: {relative}")
    cursor = root
    for part in relative_path.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"Symlink in deployment path: {cursor}")
    destination = (root / relative_path).resolve(strict=False)
    try:
        destination.relative_to(root)
    except ValueError as error:
        raise ValueError(f"Deployment path escapes root: {relative}") from error
    return destination


def _load_json(path: Path) -> dict[str, Any] | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _target_menus(root: Path) -> dict[str, dict[str, dict[str, Any]]]:
    result: dict[str, dict[str, dict[str, Any]]] = {}
    directory = root / "usr/share/luci/menu.d"
    if not directory.is_dir():
        return result
    for path in directory.glob("*.json"):
        data = _load_json(path)
        if data is None:
            continue
        for route, entry in data.items():
            if isinstance(entry, dict):
                result.setdefault(route, {})[path.name] = entry
    return result


def _target_acls(root: Path) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    directory = root / "usr/share/rpcd/acl.d"
    if not directory.is_dir():
        return result
    for path in directory.glob("*.json"):
        data = _load_json(path)
        if data is None:
            continue
        for role in data:
            result.setdefault(role, set()).add(path.name)
    return result


def _substitution_active(
    root: Path,
    menus: dict[str, dict[str, dict[str, Any]]],
    acls: dict[str, set[str]],
    spec: dict[str, Any],
) -> bool:
    route_entries = menus.get(spec["target_route"], {})
    route_ok = False
    for entry in route_entries.values():
        if not isinstance(entry, dict):
            continue
        action = entry.get("action")
        depends = entry.get("depends")
        roles = depends.get("acl", []) if isinstance(depends, dict) else []
        if (
            isinstance(action, dict)
            and action.get("type") == "view"
            and action.get("path") == spec["target_view"]
            and spec["target_acl"] in roles
        ):
            route_ok = True
            break
    view = root / "www/luci-static/resources/view" / (spec["target_view"] + ".js")
    view_ok = view.is_file() and not view.is_symlink()
    return route_ok and spec["target_acl"] in acls and view_ok


def _boot_unsafe_skip(path: str, category: str, active: bool) -> DeployAction:
    reason = (
        "NX nxboot substitution is active; upstream boot assets are not deployed"
        if active
        else "upstream permanent/temporary boot is unsafe on NX302J; stage luci-align nxboot instead"
    )
    return DeployAction("skip", path, category, reason, b"")


def build_plan(contract: Contract, root: Path) -> list[DeployAction]:
    root = Path(root).resolve()
    actions: list[DeployAction] = []
    target_menu_routes = _target_menus(root)
    target_acl_roles = _target_acls(root)
    bluetooth_substitution = _substitution_active(
        root, target_menu_routes, target_acl_roles, BLUETOOTH_SUBSTITUTION
    )
    boot_substitution = _substitution_active(
        root, target_menu_routes, target_acl_roles, BOOT_SUBSTITUTION
    )
    expected_paths: set[str] = set()

    for menu in contract.menus:
        destination = safe_destination(root, menu.file.path)
        existing = _load_json(destination)
        if menu.file.path.endswith("luci-app-e5-bluetooth.json") and bluetooth_substitution:
            actions.append(
                DeployAction(
                    "skip",
                    menu.file.path,
                    "menu",
                    "NX Bluetooth substitution is active",
                    b"",
                )
            )
            continue
        if destination.exists() and existing is None:
            actions.append(
                DeployAction(
                    "block",
                    menu.file.path,
                    "menu",
                    "Existing file is not a regular JSON object",
                    b"",
                )
            )
            continue
        required: dict[str, Any] = {}
        for route, entry in menu.routes.items():
            if route == BOOT_SUBSTITUTION["contract_route"]:
                continue
            owners = target_menu_routes.get(route, {})
            if not owners and route not in required:
                required[route] = entry
        if not required:
            continue
        if existing is None:
            data = json_bytes(required)
            action = "create"
            reason = "Create missing menu file with absent routes"
        else:
            merged = deep_union(existing, required)
            if merged == existing:
                continue
            data = json_bytes(merged)
            action = "merge_menu"
            reason = "Add missing route keys and retain every foreign key"
        actions.append(
            DeployAction(action, menu.file.path, "menu", reason, data)
        )
        expected_paths.add(menu.file.path)

    for acl in contract.acls:
        destination = safe_destination(root, acl.file.path)
        if acl.file.path.endswith("luci-app-e5-bluetooth.json") and bluetooth_substitution:
            actions.append(
                DeployAction(
                    "skip",
                    acl.file.path,
                    "acl",
                    "NX Bluetooth substitution is active",
                    b"",
                )
            )
            continue
        safe_page = SAFE_PAGES_BY_ACL.get(acl.file.path)
        if safe_page is not None and safe_page.role in acl.roles:
            existing = _load_json(destination)
            if destination.exists() and existing is None:
                actions.append(
                    DeployAction(
                        "block",
                        acl.file.path,
                        "acl",
                        "Existing file is not a regular JSON object",
                        b"",
                    )
                )
                continue
            if existing is None:
                data = safe_page.acl_bytes
                action = "create"
                reason = "Create NX read-only status ACL"
            else:
                sanitized = sanitized_acl_document(existing, safe_page)
                if sanitized == existing:
                    continue
                data = json_bytes(sanitized)
                action = "replace_acl"
                reason = "Replace target role with NX read-only status ACL and retain foreign roles"
            actions.append(
                DeployAction(action, acl.file.path, "acl", reason, data)
            )
            expected_paths.add(acl.file.path)
            continue
        existing = _load_json(destination)
        if destination.exists() and existing is None:
            actions.append(
                DeployAction(
                    "block",
                    acl.file.path,
                    "acl",
                    "Existing file is not a regular JSON object",
                    b"",
                )
            )
            continue
        required: dict[str, Any] = {}
        for role, entry in acl.roles.items():
            if role not in target_acl_roles and role not in required:
                required[role] = entry
        if existing is None:
            data = json_bytes(acl.roles)
            action = "create"
            reason = "Create missing ACL file"
        elif required:
            merged = deep_union(existing, required)
            data = json_bytes(merged)
            action = "merge_acl"
            reason = "Add missing ACL roles and retain all custom grants"
        else:
            # Existing roles can be divergent. Union all expected grants into
            # the same file so required methods are not silently absent.
            merged = deep_union(existing, acl.roles)
            if merged == existing:
                continue
            data = json_bytes(merged)
            action = "merge_acl"
            reason = "Union missing grants into the existing ACL role"
        actions.append(
            DeployAction(action, acl.file.path, "acl", reason, data)
        )
        expected_paths.add(acl.file.path)

    for page in contract.pages:
        destination = safe_destination(root, page.view_file.path)
        if page.view == BOOT_SUBSTITUTION["contract_view"]:
            actions.append(
                _boot_unsafe_skip(page.view_file.path, "page-view", boot_substitution)
            )
            continue
        if page.view == BLUETOOTH_SUBSTITUTION["contract_view"] and bluetooth_substitution:
            actions.append(
                DeployAction(
                    "skip",
                    page.view_file.path,
                    "page-view",
                    "NX Bluetooth substitution is active",
                    b"",
                )
            )
            continue
        safe_page = SAFE_PAGES_BY_VIEW.get(page.view)
        if safe_page is not None:
            if not destination.exists():
                actions.append(
                    DeployAction(
                        "create",
                        page.view_file.path,
                        "page-view",
                        "Create missing NX " + safe_page.name + " view",
                        safe_page.view_bytes,
                    )
                )
                expected_paths.add(page.view_file.path)
                continue
            current_digest = digest_bytes(destination.read_bytes())
            if current_digest == safe_page.view_sha256:
                continue
            if current_digest in safe_page.replaceable_view_hashes:
                actions.append(
                    DeployAction(
                        "replace",
                        page.view_file.path,
                        "page-view",
                        "Replace known upstream view with NX " + safe_page.name,
                        safe_page.view_bytes,
                    )
                )
                expected_paths.add(page.view_file.path)
                continue
            actions.append(
                DeployAction(
                    "block",
                    page.view_file.path,
                    "page-view",
                    "Existing divergent view cannot be proven read-only; review before deployment",
                    b"",
                )
            )
            continue
        retired_hashes = RETIRED_NX_VIEW_HASHES.get(page.view_file.path)
        if (
            retired_hashes
            and destination.is_file()
            and not destination.is_symlink()
            and digest_bytes(destination.read_bytes()) in retired_hashes
        ):
            actions.append(
                DeployAction(
                    "replace",
                    page.view_file.path,
                    "page-view",
                    "Replace retired NX compatibility view with upstream public view",
                    page.view_file.data,
                )
            )
            expected_paths.add(page.view_file.path)
            continue
        if not destination.exists():
            actions.append(
                DeployAction(
                    "create",
                    page.view_file.path,
                    "page-view",
                    "Create missing routable page",
                    page.view_file.data,
                )
            )
            expected_paths.add(page.view_file.path)

    for resource in contract.resources:
        destination = safe_destination(root, resource.file.path)
        if resource.file.path in UPGRADABLE_UPSTREAM_RESOURCE_HASHES:
            expected = resource.file.data
            if destination.exists():
                if destination.is_symlink() or not destination.is_file():
                    actions.append(
                        DeployAction(
                            "block",
                            resource.file.path,
                            "resource",
                            "Existing resource is not a regular file",
                            b"",
                        )
                    )
                    continue
                current = destination.read_bytes()
                if current == expected:
                    continue
                if digest_bytes(current) in UPGRADABLE_UPSTREAM_RESOURCE_HASHES[
                    resource.file.path
                ]:
                    actions.append(
                        DeployAction(
                            "replace",
                            resource.file.path,
                            "resource",
                            "Replace OpenWrt package resource with upstream overlay",
                            expected,
                        )
                    )
                    expected_paths.add(resource.file.path)
                    continue
                actions.append(
                    DeployAction(
                        "block",
                        resource.file.path,
                        "resource",
                        "Existing divergent resource requires review",
                        b"",
                    )
                )
                continue
        if not destination.exists():
            actions.append(
                DeployAction(
                    "create",
                    resource.file.path,
                    "resource",
                    "Create missing upstream resource",
                    resource.file.data,
                )
            )
            expected_paths.add(resource.file.path)

    protocol = safe_destination(root, MODEM_MANAGER_PROTOCOL)
    if protocol.is_file() and not protocol.is_symlink():
        text = protocol.read_text(encoding="utf-8")
        if "o.value('keep'" not in text:
            patched, count = re.subn(
                r"(o\.value\(\s*'custom'\s*,\s*'custom'\s*\);)",
                r"\1o.value('keep', _('Keep existing initial EPS bearer'));",
                text,
            )
            if count == 1:
                actions.append(
                    DeployAction(
                        "replace",
                        MODEM_MANAGER_PROTOCOL,
                        "resource",
                        "Apply upstream keep-existing initial EPS option",
                        patched.encode("utf-8"),
                    )
                )
                expected_paths.add(MODEM_MANAGER_PROTOCOL)
            else:
                actions.append(
                    DeployAction(
                        "block",
                        MODEM_MANAGER_PROTOCOL,
                        "resource",
                        "Unrecognised package protocol/modemmanager.js",
                        b"",
                    )
                )

    return sorted(
        actions,
        key=lambda item: (0 if item.action != "skip" else 1, item.path),
    )


def _atomic_write(
    destination: Path,
    data: bytes,
    mode: int = 0o644,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.parent.is_symlink():
        raise ValueError(f"Symlink parent is not allowed: {destination.parent}")
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".luci-runtime.tmp",
        dir=str(destination.parent),
    )
    temporary = Path(temp_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        _replace_file(temporary, destination)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def apply_plan(
    root: Path,
    actions: list[DeployAction],
    require_marker: bool = True,
    writer: Callable[[Path, bytes, int], None] = _atomic_write,
) -> dict[str, Any]:
    root = validate_offline_root(root, require_marker=require_marker)
    blocked = [item.public() for item in actions if item.action == "block"]
    if blocked:
        return {
            "applied": False,
            "reason": "blocked actions require manual review",
            "blocked": blocked,
            "changes": 0,
        }

    writable = [item for item in actions if item.action != "skip"]
    history: list[tuple[Path, bytes | None, int | None]] = []
    directories: list[Path] = []
    try:
        for item in writable:
            destination = safe_destination(root, item.path)
            parent = destination.parent
            missing_directories = []
            cursor = parent
            while cursor != root and not cursor.exists():
                missing_directories.append(cursor)
                cursor = cursor.parent
            parent.mkdir(parents=True, exist_ok=True)
            directories.extend(
                path for path in reversed(missing_directories) if path not in directories
            )
            if destination.exists():
                if destination.is_symlink() or not destination.is_file():
                    raise ValueError(f"Unsafe existing destination: {item.path}")
                old_data = destination.read_bytes()
                old_mode = stat.S_IMODE(destination.stat().st_mode)
            else:
                old_data = None
                old_mode = None
            history.append((destination, old_data, old_mode))
            writer(destination, item.data, 0o644)
    except BaseException as error:
        rollback_errors = []
        for destination, old_data, old_mode in reversed(history):
            try:
                if old_data is None:
                    if destination.exists():
                        destination.unlink()
                else:
                    _atomic_write(destination, old_data, old_mode or 0o644)
            except BaseException as rollback_error:
                rollback_errors.append(
                    {"path": str(destination), "error": str(rollback_error)}
                )
        for directory in sorted(
            set(directories), key=lambda value: len(value.parts), reverse=True
        ):
            try:
                directory.rmdir()
            except OSError:
                pass
        return {
            "applied": False,
            "reason": str(error),
            "changes": 0,
            "rollback_errors": rollback_errors,
        }

    return {
        "applied": True,
        "changes": len(writable),
        "actions": [item.public() for item in writable],
        "skipped": [
            item.public() for item in actions if item.action == "skip"
        ],
    }


def plan_document(contract: Contract, root: Path) -> dict[str, Any]:
    actions = build_plan(contract, root)
    return {
        "root": str(Path(root).resolve()),
        "apply": False,
        "changes": len(
            [item for item in actions if item.action not in {"skip", "block"}]
        ),
        "blocked": len([item for item in actions if item.action == "block"]),
        "skipped": len([item for item in actions if item.action == "skip"]),
        "actions": [item.public() for item in actions],
        "excluded_routes": [
            {
                "route": BOOT_SUBSTITUTION["contract_route"],
                "replacement": BOOT_SUBSTITUTION["target_route"],
                "reason": BOOT_SUBSTITUTION["reason"],
            }
        ],
        "policy": [
            "Missing files are created atomically.",
            "Divergent page and resource files are never overwritten.",
            "Known upstream NV view is replaced by the NX read-only NV adaptation.",
            "NV ACL role grants only status reads and no writes.",
            "Retired NX sounds stub views are replaced with the upstream public view.",
            "The e5-sounds ACL keeps the upstream public grants.",
            "Upstream boot view is replaced by nxboot; shared boot-controls stays deployed for dashboard actions through the safe NX helper.",
            "Existing menu JSON receives only absent routes.",
            "Ordinary ACL JSON receives only missing grants and roles; the dedicated NV role stays read-only.",
            "Foreign files, routes, roles and permissions are retained.",
            "The NX Bluetooth substitution prevents duplicate upstream UI.",
            "No service restart, device write or package operation is performed.",
        ],
    }

