"""Generate an offline LuCI page, ACL and resource alignment checklist."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Iterable

from luci_contract import (
    BLUETOOTH_SUBSTITUTION,
    BOOT_SUBSTITUTION,
    CONTRACT_VERSION,
    RESOURCE_ROOT,
    Contract,
    ExpectedFile,
    digest_bytes,
    normalize_newlines,
)
from luci_adapt import (
    SAFE_PAGES_BY_ACL,
    SAFE_PAGES_BY_ROLE,
    SAFE_PAGES_BY_VIEW,
    safe_acl_matches,
)


ENUMS = {
    "file": (
        "exact",
        "present_divergent",
        "missing",
        "unsafe_symlink",
        "unobserved",
    ),
    "page": (
        "exact",
        "present_divergent",
        "missing_view",
        "custom_substitution",
        "safe_read_only",
        "safe_unavailable",
        "unsafe_upstream_view",
        "unsafe_symlink",
        "unobserved",
    ),
    "menu": (
        "exact",
        "present_divergent",
        "missing",
        "custom_route_owner",
        "custom_substitution",
        "invalid_json",
        "unobserved",
    ),
    "acl": (
        "exact",
        "contains_required_grants",
        "missing_grants",
        "missing_role",
        "custom_substitution",
        "read_only",
        "unsafe_grants",
        "invalid_json",
        "unobserved",
    ),
}


def deep_contains(actual: Any, expected: Any) -> bool:
    """Return whether actual contains every required value in expected."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(key in actual and deep_contains(actual[key], value) for key, value in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        actual_values = {json.dumps(value, sort_keys=True, ensure_ascii=False) for value in actual}
        return all(
            json.dumps(value, sort_keys=True, ensure_ascii=False) in actual_values
            for value in expected
        )
    return actual == expected


def deep_union(existing: Any, required: Any) -> Any:
    """Union required values while retaining every existing value."""
    if isinstance(existing, dict) and isinstance(required, dict):
        result = {key: value for key, value in existing.items()}
        for key, value in required.items():
            result[key] = deep_union(result[key], value) if key in result else value
        return result
    if isinstance(existing, list) and isinstance(required, list):
        result = list(existing)
        for value in required:
            if value not in result:
                result.append(value)
        return result
    return existing


@dataclass
class ReadResult:
    status: str
    data: bytes | None = None
    detail: str | None = None


class TargetSnapshot:
    """Read a filesystem root or a captured live inventory without mutation."""

    def __init__(
        self,
        root: Path | None = None,
        inventory: dict[str, Any] | None = None,
    ) -> None:
        if bool(root) == bool(inventory):
            raise ValueError("Provide exactly one of root or inventory")
        self.root = root.resolve() if root is not None else None
        self.inventory = inventory
        self.mode = "filesystem" if self.root is not None else "inventory"

    @classmethod
    def from_inventory_file(cls, path: Path) -> "TargetSnapshot":
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Inventory root must be a JSON object")
        return cls(inventory=data)

    def _unsafe_path(self, path: Path) -> bool:
        if self.root is None:
            return False
        current = self.root
        try:
            relative = path.relative_to(self.root)
        except ValueError:
            return True
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                return True
        return False

    def read(self, relative: str) -> ReadResult:
        if self.root is not None:
            path = (self.root / relative).resolve(strict=False)
            if self._unsafe_path(path):
                return ReadResult("unsafe_symlink")
            if not path.exists():
                return ReadResult("missing")
            if not path.is_file():
                return ReadResult("missing", detail="not a regular file")
            return ReadResult("present", path.read_bytes())

        assert self.inventory is not None
        if relative.startswith("www/luci-static/resources/view/"):
            name = relative[len("www/luci-static/resources/view/") :]
            meta = self.inventory.get("views", {}).get(name)
            if not isinstance(meta, dict):
                return ReadResult("missing")
            return ReadResult("inventory", detail=str(meta.get("sha", "")))
        if relative.startswith("usr/share/luci/menu.d/"):
            name = Path(relative).name
            for item in self.inventory.get("menus", {}).values():
                if item.get("_name") == name:
                    return ReadResult("inventory-json")
            meta = self.inventory.get("menus", {}).get(name)
            if isinstance(meta, dict):
                return ReadResult("inventory-json")
            return ReadResult("missing")
        if relative.startswith("usr/share/rpcd/acl.d/"):
            name = Path(relative).name
            for item in self.inventory.get("acls", []):
                if item.get("name") == name:
                    return ReadResult("inventory-json")
            return ReadResult("missing")
        return ReadResult("unobserved")

    def file_status(self, expected: ExpectedFile) -> dict[str, Any]:
        read = self.read(expected.path)
        record: dict[str, Any] = {
            "path": expected.path,
            "category": expected.category,
            "source": expected.source,
            "expected_sha256": expected.digest,
        }
        if read.status == "unsafe_symlink":
            record["status"] = "unsafe_symlink"
        elif read.status == "missing":
            record["status"] = "missing"
        elif read.status == "unobserved":
            record["status"] = "unobserved"
        elif read.status == "inventory":
            actual = read.detail or ""
            record["actual_sha256"] = actual
            record["status"] = (
                "exact" if actual == expected.digest else "present_divergent"
            )
        elif read.status in {"inventory-json"}:
            record["status"] = "observed_json"
        elif read.data is not None:
            actual_digest = digest_bytes(read.data)
            record["actual_sha256"] = actual_digest
            record["raw_exact"] = read.data == expected.data
            record["status"] = (
                "exact"
                if normalize_newlines(read.data) == normalize_newlines(expected.data)
                else "present_divergent"
            )
        else:
            record["status"] = "unobserved"
        return record

    def menus(self) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
        result: dict[str, dict[str, Any]] = {}
        errors: list[dict[str, Any]] = []
        if self.root is not None:
            directory = self.root / "usr/share/luci/menu.d"
            if not directory.is_dir():
                return result, errors
            for path in sorted(directory.glob("*.json")):
                if path.is_symlink():
                    errors.append({"file": path.name, "error": "unsafe_symlink"})
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("not an object")
                except (OSError, UnicodeError, ValueError) as error:
                    errors.append({"file": path.name, "error": str(error)})
                    continue
                for route, entry in data.items():
                    if isinstance(entry, dict):
                        result.setdefault(route, {})[path.name] = entry
            return result, errors

        assert self.inventory is not None
        for name, meta in sorted(self.inventory.get("menus", {}).items()):
            data = meta.get("data") if isinstance(meta, dict) else None
            if not isinstance(data, dict):
                errors.append({"file": name, "error": "invalid inventory entry"})
                continue
            for route, entry in data.items():
                if isinstance(entry, dict):
                    result.setdefault(route, {})[name] = entry
        return result, errors

    def acls(self) -> tuple[dict[str, dict[str, dict[str, Any]]], list[dict[str, Any]]]:
        result: dict[str, dict[str, dict[str, Any]]] = {}
        errors: list[dict[str, Any]] = []
        if self.root is not None:
            directory = self.root / "usr/share/rpcd/acl.d"
            if not directory.is_dir():
                return result, errors
            entries: Iterable[tuple[str, dict[str, Any]]] = []
            for path in sorted(directory.glob("*.json")):
                if path.is_symlink():
                    errors.append({"file": path.name, "error": "unsafe_symlink"})
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError("not an object")
                except (OSError, UnicodeError, ValueError) as error:
                    errors.append({"file": path.name, "error": str(error)})
                    continue
                entries = (*entries, (path.name, data))
        else:
            assert self.inventory is not None
            inventory_entries = []
            for item in self.inventory.get("acls", []):
                name = item.get("name")
                data = item.get("data")
                if isinstance(name, str) and isinstance(data, dict):
                    inventory_entries.append((name, data))
                else:
                    errors.append({"file": str(name), "error": "invalid inventory entry"})
            entries = inventory_entries
        for name, data in entries:
            for role, entry in data.items():
                if isinstance(entry, dict):
                    result.setdefault(role, {})[name] = entry
        return result, errors

    def relevant_target_files(self) -> set[str]:
        if self.root is not None:
            bases = {
                "www/luci-static/resources/view": (
                    "mu300/",
                    "e5-infoscreen/",
                    "e5-bluetooth/",
                    "nxboot/",
                    "unisoc-bluetooth/",
                ),
                "www/luci-static/resources/mu300": None,
                "www/luci-static/resources/preload": None,
            }
            result: set[str] = set()
            for base, prefixes in bases.items():
                directory = self.root / base
                if not directory.is_dir():
                    continue
                for path in directory.rglob("*"):
                    if not path.is_file() or path.is_symlink():
                        continue
                    relative = path.relative_to(self.root).as_posix()
                    if prefixes is None:
                        result.add(relative)
                    else:
                        suffix = path.relative_to(directory).as_posix()
                        if suffix.startswith(prefixes):
                            result.add(relative)
            return result

        assert self.inventory is not None
        result = set()
        prefixes = (
            "mu300/",
            "e5-infoscreen/",
            "e5-bluetooth/",
            "nxboot/",
            "unisoc-bluetooth/",
        )
        for name in self.inventory.get("views", {}):
            if str(name).startswith(prefixes):
                result.add(f"{RESOURCE_ROOT}/view/{name}")
        return result


def _menu_has_route(
    menus: dict[str, dict[str, dict[str, Any]]],
    route: str,
    view: str,
    acl: str,
) -> bool:
    for entry in menus.get(route, {}).values():
        if not isinstance(entry, dict):
            continue
        action = entry.get("action")
        depends = entry.get("depends")
        roles = depends.get("acl", []) if isinstance(depends, dict) else []
        if (
            isinstance(action, dict)
            and action.get("type") == "view"
            and action.get("path") == view
            and acl in roles
        ):
            return True
    return False


def _view_present(snapshot: TargetSnapshot, view: str) -> bool:
    read = snapshot.read(f"{RESOURCE_ROOT}/view/{view}.js")
    return read.status in {"present", "inventory"}


def _substitution_states(
    snapshot: TargetSnapshot,
    menus: dict[str, dict[str, dict[str, Any]]],
    acls: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    states: dict[str, dict[str, Any]] = {}
    for key, spec in (
        ("bluetooth", BLUETOOTH_SUBSTITUTION),
        ("boot", BOOT_SUBSTITUTION),
    ):
        route_ok = _menu_has_route(
            menus,
            spec["target_route"],
            spec["target_view"],
            spec["target_acl"],
        )
        acl_ok = spec["target_acl"] in acls
        view_ok = _view_present(snapshot, spec["target_view"])
        states[key] = {
            **spec,
            "active": route_ok and acl_ok and view_ok,
            "checks": {
                "menu_route": route_ok,
                "acl_role": acl_ok,
                "view_file": view_ok,
            },
        }
    return states


def _page_record(
    contract: Contract,
    page: Any,
    snapshot: TargetSnapshot,
    menus: dict[str, dict[str, dict[str, Any]]],
    acls: dict[str, dict[str, dict[str, Any]]],
    substitutions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    view = snapshot.file_status(page.view_file)
    route_hits = menus.get(page.route, {})
    expected_file = page.menu_file.rsplit("/", 1)[-1]
    entry = route_hits.get(expected_file)
    bluetooth_substitution = (
        substitutions["bluetooth"]["active"]
        and page.view == BLUETOOTH_SUBSTITUTION["contract_view"]
    )
    boot_substitution = (
        substitutions["boot"]["active"]
        and page.view == BOOT_SUBSTITUTION["contract_view"]
    )
    safe_page = SAFE_PAGES_BY_VIEW.get(page.view)

    if boot_substitution or bluetooth_substitution:
        spec = (
            BOOT_SUBSTITUTION
            if boot_substitution
            else BLUETOOTH_SUBSTITUTION
        )
        return {
            "route": page.route,
            "title": page.title,
            "view": page.view,
            "view_file": view,
            "menu": {
                "status": "custom_substitution",
                "file": page.menu_file,
                "owners": sorted(route_hits),
                "target_route": spec["target_route"],
            },
            "acl": {
                spec["target_acl"]: {"status": "custom_substitution"}
            },
            "acl_status": "custom_substitution",
            "status": "custom_substitution",
            "adaptation": {
                "kind": "custom_substitution",
                "target_view": spec["target_view"],
                "reason": spec["reason"],
            },
            "runtime_only": [
                "authenticated route resolves and renders",
                "menu visibility follows ACL grant",
                "target substitution endpoint is present and enforces permissions",
            ],
        }

    if entry is not None:
        menu_status = "exact" if entry == page.menu_entry else "present_divergent"
    elif route_hits:
        menu_status = "custom_route_owner"
    else:
        menu_status = "missing"

    page_acl: dict[str, Any] = {}
    acl_statuses = []
    for role in page.acl_roles:
        target_roles = acls.get(role, {})
        if not target_roles:
            page_acl[role] = {"status": "missing_role"}
            acl_statuses.append("missing_role")
            continue
        if safe_page is not None and role == safe_page.role:
            if all(
                safe_acl_matches(entry_data, safe_page)
                for entry_data in target_roles.values()
            ):
                status = "read_only"
                page_acl[role] = {"status": status}
            else:
                status = "unsafe_grants"
                page_acl[role] = {"status": status}
            acl_statuses.append(status)
            continue
        required = _acl_role_required(contract, role)
        status = "missing_grants"
        for filename, entry_data in target_roles.items():
            if isinstance(entry_data, dict) and deep_contains(entry_data, required):
                status = "contains_required_grants"
                page_acl[role] = {"status": status, "file": filename}
                break
        else:
            page_acl[role] = {"status": status}
        acl_statuses.append(status)

    if view["status"] == "missing":
        page_status = "missing_view"
    elif view["status"] == "unsafe_symlink":
        page_status = "unsafe_symlink"
    elif view["status"] == "unobserved":
        page_status = "unobserved"
    elif safe_page is not None:
        if view.get("actual_sha256") == safe_page.view_sha256:
            page_status = safe_page.status
        elif view["status"] == "exact":
            page_status = "unsafe_upstream_view"
        else:
            page_status = "present_divergent"
    elif view["status"] == "exact":
        page_status = "exact"
    else:
        page_status = "present_divergent"

    return {
        "route": page.route,
        "title": page.title,
        "view": page.view,
        "view_file": view,
        "menu": {
            "status": menu_status,
            "file": page.menu_file,
            "owners": sorted(route_hits),
        },
        "acl": page_acl,
        "acl_status": _aggregate_acl_status(acl_statuses),
        "status": page_status,
        "adaptation": (
            {
                "kind": safe_page.name,
                "read_only": True,
                "view_sha256": safe_page.view_sha256,
                "acl_sha256": safe_page.acl_sha256,
            }
            if safe_page is not None
            else None
        ),
        "runtime_only": [
            "authenticated route resolves and renders",
            "menu visibility follows ACL grant",
            "page RPC methods are present and enforce permissions",
        ],
    }


def _aggregate_acl_status(statuses: list[str]) -> str:
    if not statuses:
        return "unobserved"
    if all(status == "read_only" for status in statuses):
        return "read_only"
    if "unsafe_grants" in statuses:
        return "unsafe_grants"
    if all(status == "contains_required_grants" for status in statuses):
        return "exact"
    if all(status == "custom_substitution" for status in statuses):
        return "custom_substitution"
    if "missing_role" in statuses:
        return "missing_role"
    if "missing_grants" in statuses:
        return "missing_grants"
    return "unobserved"


def _acl_role_required(contract: Contract, role: str) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for acl in contract.acls:
        if role in acl.roles:
            merged = deep_union(merged, acl.roles[role])
    return merged


def _menu_record(page_record: dict[str, Any]) -> dict[str, Any]:
    return {
        "route": page_record["route"],
        "file": page_record["menu"]["file"],
        "status": page_record["menu"]["status"],
        "owners": page_record["menu"]["owners"],
    }


def _custom_route_scope(route: str) -> bool:
    exact = {
        "admin/home",
        "admin/system/android",
        "admin/system/nxboot",
        "admin/system/unisoc-ota",
        "admin/services/bluetooth",
    }
    if route in exact:
        return True
    if route.startswith("admin/modem/"):
        return True
    if route.startswith("admin/services/e5-"):
        return True
    return False


def _route_diff(
    contract: Contract,
    menus: dict[str, dict[str, dict[str, Any]]],
    substitutions: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    baseline = {
        page.route: page.view for page in contract.pages
    }
    target_routes: dict[str, set[str]] = {}
    for route, owners in menus.items():
        if not _custom_route_scope(route):
            continue
        for entry in owners.values():
            action = entry.get("action") if isinstance(entry, dict) else None
            if (
                isinstance(action, dict)
                and action.get("type") == "view"
                and isinstance(action.get("path"), str)
            ):
                target_routes.setdefault(route, set()).add(action["path"])

    matched = sorted(
        route
        for route, view in baseline.items()
        if view in target_routes.get(route, set())
    )
    missing = sorted(set(baseline).difference(matched))
    extra = sorted(set(target_routes).difference(baseline))
    active_contract_routes = {
        spec["contract_route"]
        for spec in substitutions.values()
        if spec["active"]
    }
    effective_missing = sorted(
        route for route in missing if route not in active_contract_routes
    )
    return {
        "baseline_route_count": len(baseline),
        "target_custom_view_route_count": len(target_routes),
        "matched_count": len(matched),
        "matched": matched,
        "missing": missing,
        "extra": extra,
        "effective_missing": effective_missing,
        "substitutions": [
            {
                "name": key,
                "contract_route": spec["contract_route"],
                "target_route": spec["target_route"],
                "contract_view": spec["contract_view"],
                "target_view": spec["target_view"],
                "status": "active" if spec["active"] else "not_installed",
                "checks": spec["checks"],
                "reason": spec["reason"],
            }
            for key, spec in substitutions.items()
        ],
    }


def _runtime_checks(
    contract: Contract,
    pages: list[dict[str, Any]],
    evidence: dict[str, Any] | None,
) -> dict[str, Any]:
    evidence = evidence or {}
    route_evidence = evidence.get("routes", {})
    asset_evidence = evidence.get("assets", {})
    acl_evidence = evidence.get("acl", {})
    ubus_evidence = evidence.get("ubus", {})
    checks: list[dict[str, Any]] = []
    for page in pages:
        route_item = route_evidence.get(page["route"], {})
        checks.append(
            {
                "kind": "route",
                "id": page["route"],
                "status": "verified"
                if route_item.get("reachable") is True
                and route_item.get("rendered") is True
                else "unverified_offline",
                "evidence": route_item,
            }
        )
    for resource in contract.resources:
        asset_url = "/luci-static/resources/" + resource.file.path[
            len("www/luci-static/resources/") :
        ]
        item = asset_evidence.get(asset_url, {})
        checks.append(
            {
                "kind": "asset",
                "id": asset_url,
                "status": "verified"
                if item.get("http_status") == 200
                and item.get("mime_ok") is True
                else "unverified_offline",
                "evidence": item,
            }
        )
    for role, expected_write in (
        ("e5-cpu", True),
        ("e5-nv", False),
        ("e5-sounds", False),
    ):
        item = acl_evidence.get(role, {})
        checks.append(
            {
                "kind": "acl",
                "id": role,
                "status": "verified"
                if item.get("read") is True
                and item.get("write") is expected_write
                else "unverified_offline",
                "expected_write": expected_write,
                "evidence": item,
            }
        )
    for object_name, methods in {
        "e5-cpu": ("get", "apply", "reset"),
        "e5-nv": ("status",),
        "e5-sounds": ("status",),
    }.items():
        item = ubus_evidence.get(object_name, {})
        actual_methods = set(item.get("methods", []))
        checks.append(
            {
                "kind": "ubus",
                "id": object_name,
                "status": "verified"
                if item.get("present") is True and set(methods) <= actual_methods
                else "unverified_offline",
                "required_methods": list(methods),
                "evidence": item,
            }
        )
    pending = sum(check["status"] != "verified" for check in checks)
    return {
        "runtime_only": True,
        "offline_can_prove": False,
        "checks": checks,
        "verified": len(checks) - pending,
        "pending": pending,
    }


def build_checklist(
    contract: Contract,
    snapshot: TargetSnapshot,
    runtime_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    menus, menu_errors = snapshot.menus()
    acls, acl_errors = snapshot.acls()
    substitutions = _substitution_states(snapshot, menus, acls)
    bluetooth_substitution = substitutions["bluetooth"]["active"]
    boot_substitution = substitutions["boot"]["active"]

    page_records = [
        _page_record(contract, page, snapshot, menus, acls, substitutions)
        for page in contract.pages
    ]

    menu_records = [_menu_record(page) for page in page_records]
    for menu in contract.menus:
        for route, expected in menu.routes.items():
            if any(item["route"] == route for item in menu_records):
                continue
            owners = menus.get(route, {})
            if (
                BLUETOOTH_SUBSTITUTION["contract_route"] == route
                and bluetooth_substitution
            ):
                status = "custom_substitution"
            elif (
                BOOT_SUBSTITUTION["contract_route"] == route
                and boot_substitution
            ):
                status = "custom_substitution"
            elif not owners:
                status = "missing"
            elif menu.file.path.rsplit("/", 1)[-1] in owners:
                status = (
                    "exact"
                    if owners[menu.file.path.rsplit("/", 1)[-1]] == expected
                    else "present_divergent"
                )
            else:
                status = "custom_route_owner"
            menu_records.append(
                {
                    "route": route,
                    "file": menu.file.path,
                    "status": status,
                    "owners": sorted(owners),
                }
            )

    acl_records = []
    for acl in contract.acls:
        filename = acl.file.path.rsplit("/", 1)[-1]
        for role, expected in acl.roles.items():
            target_roles = acls.get(role, {})
            safe_page = SAFE_PAGES_BY_ROLE.get(role)
            if safe_page is not None:
                if not target_roles:
                    status = "missing_role"
                elif all(
                    safe_acl_matches(entry, safe_page)
                    for entry in target_roles.values()
                ):
                    status = "read_only"
                else:
                    status = "unsafe_grants"
                acl_records.append(
                    {
                        "role": role,
                        "file": acl.file.path,
                        "status": status,
                        "target_files": sorted(target_roles),
                        "policy": safe_page.name,
                    }
                )
                continue
            if (
                BLUETOOTH_SUBSTITUTION["contract_acl"] == role
                and bluetooth_substitution
            ):
                status = "custom_substitution"
            elif role not in acls:
                status = "missing_role"
            elif filename in target_roles:
                status = (
                    "exact"
                    if target_roles[filename] == expected
                    else "contains_required_grants"
                    if deep_contains(target_roles[filename], expected)
                    else "missing_grants"
                )
            elif any(
                deep_contains(entry, expected)
                for entry in target_roles.values()
            ):
                status = "contains_required_grants"
            else:
                status = "missing_grants"
            acl_records.append(
                {
                    "role": role,
                    "file": acl.file.path,
                    "status": status,
                    "target_files": sorted(target_roles),
                }
            )

    resources = []
    for resource in contract.resources:
        record = snapshot.file_status(resource.file)
        record["required_by"] = list(resource.required_by)
        resources.append(record)

    expected_paths = {item.path for item in contract.expected_files()}
    custom_files = sorted(
        snapshot.relevant_target_files().difference(expected_paths)
    )
    expected_menu_routes = {
        route for menu in contract.menus for route in menu.routes
    }
    prefixes = (
        "admin/modem",
        "admin/home",
        "admin/system/android",
        "admin/system/nxboot",
        "admin/services/e5-",
        "admin/services/bluetooth",
    )
    custom_menu_routes = sorted(
        route
        for route in menus
        if route not in expected_menu_routes and route.startswith(prefixes)
    )
    expected_acl_roles = {
        role for acl in contract.acls for role in acl.roles
    }
    custom_acl_roles = sorted(
        role
        for role in acls
        if role not in expected_acl_roles
        and (
            role.startswith("luci-app-nx-")
            or role.startswith("unisoc-")
            or role.startswith("mu300-")
        )
    )

    runtime = _runtime_checks(contract, page_records, runtime_evidence)
    required_bad = {
        "missing",
        "missing_view",
        "missing_role",
        "missing_grants",
        "unsafe_grants",
        "unsafe_upstream_view",
        "invalid_json",
        "unsafe_symlink",
    }
    page_ready = all(
        item["status"] not in required_bad
        and item["menu"]["status"] not in required_bad
        and item["acl_status"] not in required_bad
        for item in page_records
    )
    resource_ready = all(
        item["status"] not in required_bad for item in resources
    )
    counts: dict[str, int] = {}
    for record in page_records:
        counts[record["status"]] = counts.get(record["status"], 0) + 1
    route_diff = _route_diff(contract, menus, substitutions)

    return {
        "schema_version": CONTRACT_VERSION,
        "contract_summary": contract.summary(),
        "source_mode": snapshot.mode,
        "offline": {
            "page_ready": page_ready,
            "resource_ready": resource_ready,
            "ready": page_ready and resource_ready,
            "status_counts": dict(sorted(counts.items())),
            "parse_errors": {
                "menus": menu_errors,
                "acls": acl_errors,
            },
        },
        "pages": page_records,
        "menus": sorted(menu_records, key=lambda item: (item["route"], item["file"])),
        "acls": sorted(acl_records, key=lambda item: (item["role"], item["file"])),
        "resources": resources,
        "route_diff": route_diff,
        "substitutions": substitutions,
        "custom_preservation": {
            "policy": (
                "Never overwrite, rename or delete an existing divergent or "
                "target-only file. Preserve foreign menu keys and ACL grants. "
                "Use NX read-only NV/sound views and skip duplicate upstream "
                "Bluetooth and Android boot contracts when their NX "
                "substitutions are present."
            ),
            "custom_files": custom_files,
            "custom_menu_routes": custom_menu_routes,
            "custom_acl_roles": custom_acl_roles,
            "bluetooth_substitution_detected": bluetooth_substitution,
            "boot_substitution_detected": boot_substitution,
        },
        "runtime_verification": runtime,
        "obsolete_routes": contract.obsolete_routes,
    }


def markdown_checklist(document: dict[str, Any]) -> str:
    summary = document["contract_summary"]
    lines = [
        "# NX302J LuCI runtime alignment checklist",
        "",
        f"- Contract pages: {summary['pages']}",
        f"- mu300 JavaScript pages: {summary['mu300_view_js']}",
        f"- Offline ready: {document['offline']['ready']}",
        f"- Runtime checks pending: {document['runtime_verification']['pending']}",
        "",
        "## Route diff",
        "",
        f"- Matched baseline view routes: {document['route_diff']['matched_count']}",
        f"- Missing exact baseline routes: {len(document['route_diff']['missing'])}",
        f"- Effective missing routes: {len(document['route_diff']['effective_missing'])}",
        f"- Extra NX-scope routes: {len(document['route_diff']['extra'])}",
    ]
    for route in document["route_diff"]["missing"]:
        lines.append(f"- Missing: `{route}`")
    for route in document["route_diff"]["extra"]:
        lines.append(f"- Extra: `{route}`")
    for item in document["route_diff"]["substitutions"]:
        lines.append(
            f"- Substitution `{item['name']}`: `{item['contract_route']}` -> "
            f"`{item['target_route']}` ({item['status']})"
        )
    lines.extend(
        [
        "",
        "## Pages",
        "",
        "| Route | View | Page | Menu | ACL |",
        "| --- | --- | --- | --- | --- |",
        ]
    )
    for page in document["pages"]:
        lines.append(
            f"| `{page['route']}` | `{page['view']}` | {page['status']} | "
            f"{page['menu']['status']} | {page['acl_status']} |"
        )
    missing_menus = [
        item for item in document["menus"] if item["status"] == "missing"
    ]
    if missing_menus:
        lines.extend(["", "## Missing menu entries", ""])
        lines.extend(
            f"- `{item['route']}` in `{item['file']}`"
            for item in missing_menus
        )
    missing_acls = [
        item for item in document["acls"] if item["status"] == "missing_role"
    ]
    if missing_acls:
        lines.extend(["", "## Missing ACL roles", ""])
        lines.extend(
            f"- `{item['role']}` from `{item['file']}`"
            for item in missing_acls
        )
    missing_resources = [
        item for item in document["resources"] if item["status"] == "missing"
    ]
    if missing_resources:
        lines.extend(["", "## Missing resources", ""])
        lines.extend(f"- `{item['path']}`" for item in missing_resources)
    lines.extend(
        [
            "",
            "## Runtime-only proof",
            "",
            "Offline inspection cannot prove LuCI login, route rendering, "
            "HTTP resource delivery, rpcd/ubus availability or ACL "
            "enforcement. Those checks remain pending until supplied as "
            "runtime evidence.",
            "",
        ]
    )
    return "\n".join(lines)

