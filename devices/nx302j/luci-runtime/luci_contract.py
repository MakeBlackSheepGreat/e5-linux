"""Build the effective changxing60 LuCI page, ACL and resource contract.

The contract derives 22 routable view routes from the effective changxing60
staged menus rather than from a running device.  The OTA page comes from the
runtime plugin copied by installer/stage-ota.py; e5-linux pins the installer
submodule that provides it.  The e5-infoscreen base package is staged from a
sibling repository, so its settings menu and ACL are frozen here and checked
against the recorded live inventory and the NX302J screen interface.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterable


CONTRACT_VERSION = 1
EXPECTED_PAGE_GROUPS = {
    "e5-bluetooth": 1,
    "e5-infoscreen": 3,
    "mu300": 17,
    "unisoc-ota": 1,
}
EXPECTED_PAGE_COUNT = sum(EXPECTED_PAGE_GROUPS.values())
EXPECTED_MU300_VIEW_JS_COUNT = EXPECTED_PAGE_GROUPS["mu300"]

LUCI_APP = Path("openwrt/luci-app-t551m")
OVERLAY = Path("openwrt/overlay")
INFOSCREEN = Path("devices/common/infoscreen")
# Effective changxing60 builds call installer/stage-ota.py, which copies this
# runtime plugin rather than the older openwrt/luci-app-unisoc-ota package.
OTA_RUNTIME = Path("installer/runtime/luci-app-unisoc-ota")
OTA_VIEW = "system/unisoc-ota"

MENU_ROOT = "usr/share/luci/menu.d"
ACL_ROOT = "usr/share/rpcd/acl.d"
RESOURCE_ROOT = "www/luci-static/resources"
OVERLAY_RESOURCE_FILES = (
    "modemmanager_helper.js",
    "view/modemmanager/status.js",
)

OBSOLETE_ROUTES = {
    "admin/services/e5-sms": {
        "reason": "removed by devices/t551m/ui-cleanup.py",
        "provenance": "e5-linux/devices/t551m/ui-cleanup.py",
    }
}

BLUETOOTH_SUBSTITUTION = {
    "contract_route": "admin/services/e5-bluetooth",
    "contract_view": "e5-bluetooth/settings",
    "contract_acl": "luci-app-e5-bluetooth",
    "target_route": "admin/services/bluetooth",
    "target_view": "unisoc-bluetooth/settings",
    "target_acl": "luci-app-unisoc-bluetooth",
    "reason": "NX302J keeps its vendor ubus implementation",
}

BOOT_SUBSTITUTION = {
    "contract_route": "admin/system/android",
    "contract_view": "mu300/boot",
    "contract_acl": "luci-app-mu300",
    "target_route": "admin/system/nxboot",
    "target_view": "nxboot/switch",
    "target_acl": "luci-app-nxboot",
    "reason": (
        "NX302J replaces the upstream boot route with bounded nxboot.status/act; "
        "the shared boot-controls module uses the safe e5-next-boot helper"
    ),
}

CUSTOM_NAMESPACES = (
    "view/mu300",
    "view/e5-infoscreen",
    "view/system/unisoc-ota",
    "view/nxboot",
    "view/unisoc-bluetooth",
    "mu300",
    "preload",
    "unisoc-ota",
)

STANDARD_MODULES = frozenset(
    {
        "baseclass",
        "dom",
        "form",
        "fs",
        "network",
        "poll",
        "rpc",
        "session",
        "tools",
        "uci",
        "ui",
        "view",
    }
)

_REQUIRE_RE = re.compile(
    r"""['"]require\s+([A-Za-z0-9_.-]+)(?:\s+as\s+[A-Za-z_$][\w$]*)?['"]"""
)
_L_REQUIRE_RE = re.compile(
    r"""L\.require\(\s*['"]([A-Za-z0-9_.-]+)['"]"""
)
_RESOURCE_RE = re.compile(
    r"""L\.resource\(\s*['"]([^'"]+)['"]"""
)


def normalize_newlines(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(normalize_newlines(data)).hexdigest()


def json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def _page_group(view: str) -> str:
    if view.startswith("mu300/"):
        return "mu300"
    if view.startswith("e5-bluetooth/"):
        return "e5-bluetooth"
    if view.startswith("e5-infoscreen/"):
        return "e5-infoscreen"
    if view == OTA_VIEW:
        return "unisoc-ota"
    return "other"


@dataclass(frozen=True)
class ExpectedFile:
    path: str
    data: bytes
    source: str
    category: str

    @property
    def digest(self) -> str:
        return digest_bytes(self.data)


@dataclass(frozen=True)
class MenuExpectation:
    file: ExpectedFile
    routes: dict[str, dict[str, Any]]
    generated: bool = False


@dataclass(frozen=True)
class AclExpectation:
    file: ExpectedFile
    roles: dict[str, dict[str, Any]]
    generated: bool = False


@dataclass(frozen=True)
class ResourceExpectation:
    file: ExpectedFile
    required_by: tuple[str, ...]


@dataclass(frozen=True)
class PageExpectation:
    route: str
    title: str
    view: str
    menu_file: str
    menu_entry: dict[str, Any]
    acl_roles: tuple[str, ...]
    view_file: ExpectedFile


@dataclass(frozen=True)
class Contract:
    source_root: Path
    pages: tuple[PageExpectation, ...]
    menus: tuple[MenuExpectation, ...]
    acls: tuple[AclExpectation, ...]
    resources: tuple[ResourceExpectation, ...]
    obsolete_routes: dict[str, dict[str, Any]]
    substitutions: dict[str, Any]
    custom_namespaces: tuple[str, ...]

    def page_by_route(self, route: str) -> PageExpectation:
        for page in self.pages:
            if page.route == route:
                return page
        raise KeyError(route)

    def expected_files(self) -> tuple[ExpectedFile, ...]:
        values: list[ExpectedFile] = []
        values.extend(page.view_file for page in self.pages)
        values.extend(menu.file for menu in self.menus)
        values.extend(acl.file for acl in self.acls)
        values.extend(resource.file for resource in self.resources)
        unique: dict[str, ExpectedFile] = {}
        for value in values:
            unique[value.path] = value
        return tuple(unique[key] for key in sorted(unique))

    def summary(self) -> dict[str, Any]:
        mu300_views = sorted(
            {
                page.view
                for page in self.pages
                if page.view.startswith("mu300/")
            }
        )
        page_groups = {group: 0 for group in sorted(EXPECTED_PAGE_GROUPS)}
        for page in self.pages:
            group = _page_group(page.view)
            page_groups[group] = page_groups.get(group, 0) + 1
        return {
            "pages": len(self.pages),
            "page_groups": page_groups,
            "mu300_view_js": len(mu300_views),
            "menus": len(self.menus),
            "acls": len(self.acls),
            "resources": len(self.resources),
            "obsolete_routes": len(self.obsolete_routes),
        }


def find_e5_root(start: Path | None = None) -> Path:
    current = (start or Path(__file__)).resolve()
    for parent in (current, *current.parents):
        candidate = parent / "openwrt/luci-app-t551m"
        if candidate.is_dir():
            return parent
    raise FileNotFoundError("Could not locate e5-linux source root")


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return value


def _expected_from_path(e5_root: Path, source_rel: str, target_rel: str, category: str) -> ExpectedFile:
    source = e5_root / source_rel
    return ExpectedFile(
        path=target_rel,
        data=normalize_newlines(source.read_bytes()),
        source=source_rel,
        category=category,
    )


def _view_path(resource: str) -> str:
    return f"{RESOURCE_ROOT}/view/{resource}.js"


def _module_path(module: str) -> str | None:
    if module.startswith("mu300."):
        name = module.split(".", 1)[1].replace(".", "/")
        return f"{RESOURCE_ROOT}/mu300/{name}.js"
    if module.startswith("preload."):
        name = module.split(".", 1)[1].replace(".", "/")
        return f"{RESOURCE_ROOT}/preload/{name}.js"
    return None


def scan_dependencies(data: bytes) -> set[str]:
    text = data.decode("utf-8", errors="strict")
    dependencies: set[str] = set()
    for match in _REQUIRE_RE.finditer(text):
        module = match.group(1)
        if module not in STANDARD_MODULES and (
            module.startswith("mu300.") or module.startswith("preload.")
        ):
            dependencies.add(module)
    dependencies.update(
        match.group(1)
        for match in _L_REQUIRE_RE.finditer(text)
        if match.group(1) not in STANDARD_MODULES
    )
    dependencies.update(
        f"resource:{match.group(1)}" for match in _RESOURCE_RE.finditer(text)
    )
    return dependencies


def _infoscreen_menu_expectations(e5_root: Path) -> tuple[MenuExpectation, ...]:
    settings = {
        "admin/services/e5-infoscreen": {
            "title": "信息屏",
            "order": 64,
            "action": {"type": "firstchild"},
            "depends": {"acl": ["luci-app-e5-infoscreen"]},
        },
        "admin/services/e5-infoscreen/settings": {
            "title": "信息屏设置",
            "order": 10,
            "action": {"type": "view", "path": "e5-infoscreen/settings"},
            "depends": {"acl": ["luci-app-e5-infoscreen"]},
        },
    }
    children = {
        "admin/services/e5-infoscreen/navigation": {
            "title": "底部导航",
            "order": 14,
            "action": {"type": "view", "path": "e5-infoscreen/navigation"},
            "depends": {"acl": ["luci-app-e5-infoscreen"]},
        },
        "admin/services/e5-infoscreen/wallpapers": {
            "title": "屏幕壁纸",
            "order": 15,
            "action": {"type": "view", "path": "e5-infoscreen/wallpapers"},
            "depends": {"acl": ["luci-app-t551m-screen"]},
        },
    }
    settings_source = (
        "frozen base e5-infoscreen interface; matches recorded live inventory "
        "and devices/nx302j/luci-screen.py C13_FROZEN_FILES"
    )
    children_source = str(INFOSCREEN / "stage.py")
    return (
        MenuExpectation(
            file=ExpectedFile(
                f"{MENU_ROOT}/luci-app-e5-infoscreen.json",
                json_bytes(settings),
                settings_source,
                "menu",
            ),
            routes=settings,
            generated=True,
        ),
        MenuExpectation(
            file=ExpectedFile(
                f"{MENU_ROOT}/luci-app-t551m-screen.json",
                json_bytes(children),
                children_source,
                "menu",
            ),
            routes=children,
            generated=True,
        ),
    )


def _infoscreen_acl_expectations(e5_root: Path) -> tuple[AclExpectation, ...]:
    infoscreen = {
        "luci-app-e5-infoscreen": {
            "description": "Information screen preferences",
            "read": {"uci": ["e5-infoscreen"]},
            "write": {"uci": ["e5-infoscreen"]},
        }
    }
    screen = {
        "luci-app-t551m-screen": {
            "description": "Screen wallpapers",
            "read": {
                "ubus": {"t551m-screen": ["wallpaper_get", "wallpaper_read"]}
            },
            "write": {
                "ubus": {
                    "t551m-screen": [
                        "wallpaper_set",
                        "wallpaper_upload",
                        "wallpaper_finish",
                        "wallpaper_reset",
                    ]
                }
            },
        }
    }
    settings_source = (
        "frozen base e5-infoscreen interface after devices/t551m/ui-cleanup.py; "
        "matches recorded live inventory and "
        "devices/nx302j/luci-screen.py C13_FROZEN_FILES"
    )
    screen_source = str(INFOSCREEN / "stage.py")
    return (
        AclExpectation(
            file=ExpectedFile(
                f"{ACL_ROOT}/luci-app-e5-infoscreen.json",
                json_bytes(infoscreen),
                settings_source,
                "acl",
            ),
            roles=infoscreen,
            generated=True,
        ),
        AclExpectation(
            file=ExpectedFile(
                f"{ACL_ROOT}/luci-app-t551m-screen.json",
                json_bytes(screen),
                screen_source,
                "acl",
            ),
            roles=screen,
            generated=True,
        ),
    )


def _resource_expectations(
    e5_root: Path, pages: Iterable[PageExpectation]
) -> tuple[ResourceExpectation, ...]:
    source_assets: dict[str, Path] = {}
    for relative in OVERLAY_RESOURCE_FILES:
        source = e5_root / OVERLAY / RESOURCE_ROOT / relative
        if not source.is_file() or source.is_symlink():
            raise FileNotFoundError(f"Missing upstream overlay resource {source}")
        source_assets[relative] = source
    module_root = e5_root / LUCI_APP / "htdocs/luci-static/resources/mu300"
    for source in sorted(module_root.rglob("*")):
        if source.is_file() and not source.is_symlink():
            rel = source.relative_to(module_root).as_posix()
            source_assets[f"mu300/{rel}"] = source

    preload = (
        e5_root
        / LUCI_APP
        / "htdocs/luci-static/resources/preload/unisoc-traffic-alert.js"
    )
    if preload.is_file():
        source_assets["preload/unisoc-traffic-alert.js"] = preload

    view_root = (
        e5_root / LUCI_APP / "htdocs/luci-static/resources/view/mu300"
    )
    for source in sorted(view_root.glob("*.css")):
        source_assets[f"view/mu300/{source.name}"] = source

    ota_resource_root = (
        e5_root / OTA_RUNTIME / "htdocs/luci-static/resources/unisoc-ota"
    )
    if not ota_resource_root.is_dir():
        raise FileNotFoundError(
            f"Missing OTA resource directory {ota_resource_root}"
        )
    for source in sorted(ota_resource_root.rglob("*")):
        if source.is_file() and not source.is_symlink():
            rel = source.relative_to(ota_resource_root).as_posix()
            source_assets[f"unisoc-ota/{rel}"] = source

    required_by: dict[str, set[str]] = {
        key: set() for key in source_assets
    }
    scan_queue: list[tuple[str, bytes]] = [
        (page.view, page.view_file.data) for page in pages
    ]
    scanned_modules: set[str] = set()
    while scan_queue:
        owner, data = scan_queue.pop()
        for dependency in scan_dependencies(data):
            if dependency.startswith("resource:"):
                resource_name = dependency.split(":", 1)[1]
            else:
                module_path = _module_path(dependency)
                if module_path is None:
                    continue
                resource_name = module_path[len(RESOURCE_ROOT) + 1 :]
            if resource_name in source_assets:
                required_by[resource_name].add(owner)
                if resource_name.endswith(".js") and resource_name not in scanned_modules:
                    scanned_modules.add(resource_name)
                    scan_queue.append(
                        (resource_name, source_assets[resource_name].read_bytes())
                    )

    expectations = []
    for relative, source in sorted(source_assets.items()):
        target = f"{RESOURCE_ROOT}/{relative}"
        expectations.append(
            ResourceExpectation(
                file=ExpectedFile(
                    path=target,
                    data=normalize_newlines(source.read_bytes()),
                    source=source.relative_to(e5_root).as_posix(),
                    category="resource",
                ),
                required_by=tuple(sorted(required_by.get(relative, ()))),
            )
        )
    return tuple(expectations)


def build_contract(e5_root: Path | None = None) -> Contract:
    root = (e5_root or find_e5_root()).resolve()
    menu_expectations: list[MenuExpectation] = []
    acl_expectations: list[AclExpectation] = []

    app_menus = root / LUCI_APP / "root" / MENU_ROOT
    for source in sorted(app_menus.glob("*.json")):
        routes = _read_json(source)
        menu_expectations.append(
            MenuExpectation(
                file=ExpectedFile(
                    f"{MENU_ROOT}/{source.name}",
                    normalize_newlines(source.read_bytes()),
                    source.relative_to(root).as_posix(),
                    "menu",
                ),
                routes=routes,
            )
        )

    bluetooth_menu = (
        root / OVERLAY / MENU_ROOT / "luci-app-e5-bluetooth.json"
    )
    bluetooth_routes = _read_json(bluetooth_menu)
    menu_expectations.append(
        MenuExpectation(
            file=ExpectedFile(
                f"{MENU_ROOT}/{bluetooth_menu.name}",
                normalize_newlines(bluetooth_menu.read_bytes()),
                bluetooth_menu.relative_to(root).as_posix(),
                "menu",
            ),
            routes=bluetooth_routes,
        )
    )
    ota_menu = root / OTA_RUNTIME / "root" / MENU_ROOT / "unisoc-ota.json"
    ota_routes = _read_json(ota_menu)
    menu_expectations.append(
        MenuExpectation(
            file=ExpectedFile(
                f"{MENU_ROOT}/{ota_menu.name}",
                normalize_newlines(ota_menu.read_bytes()),
                ota_menu.relative_to(root).as_posix(),
                "menu",
            ),
            routes=ota_routes,
        )
    )
    menu_expectations.extend(_infoscreen_menu_expectations(root))

    app_acls = root / LUCI_APP / "root" / ACL_ROOT
    for source in sorted(app_acls.glob("*.json")):
        roles = _read_json(source)
        acl_expectations.append(
            AclExpectation(
                file=ExpectedFile(
                    f"{ACL_ROOT}/{source.name}",
                    normalize_newlines(source.read_bytes()),
                    source.relative_to(root).as_posix(),
                    "acl",
                ),
                roles=roles,
            )
        )

    bluetooth_acl = (
        root / OVERLAY / ACL_ROOT / "luci-app-e5-bluetooth.json"
    )
    bluetooth_roles = _read_json(bluetooth_acl)
    acl_expectations.append(
        AclExpectation(
            file=ExpectedFile(
                f"{ACL_ROOT}/{bluetooth_acl.name}",
                normalize_newlines(bluetooth_acl.read_bytes()),
                bluetooth_acl.relative_to(root).as_posix(),
                "acl",
            ),
            roles=bluetooth_roles,
        )
    )
    ota_acl = root / OTA_RUNTIME / "root" / ACL_ROOT / "unisoc-ota.json"
    ota_roles = _read_json(ota_acl)
    acl_expectations.append(
        AclExpectation(
            file=ExpectedFile(
                f"{ACL_ROOT}/{ota_acl.name}",
                normalize_newlines(ota_acl.read_bytes()),
                ota_acl.relative_to(root).as_posix(),
                "acl",
            ),
            roles=ota_roles,
        )
    )
    acl_expectations.extend(_infoscreen_acl_expectations(root))

    menu_by_route: dict[str, tuple[MenuExpectation, dict[str, Any]]] = {}
    for menu in menu_expectations:
        for route, entry in menu.routes.items():
            if not isinstance(entry, dict):
                raise ValueError(f"Non-object menu entry {route}")
            if route in menu_by_route:
                raise ValueError(f"Duplicate upstream menu route {route}")
            menu_by_route[route] = (menu, entry)

    pages: list[PageExpectation] = []
    for route, (menu, entry) in menu_by_route.items():
        action = entry.get("action", {})
        if not isinstance(action, dict) or action.get("type") != "view":
            continue
        view = action.get("path")
        if not isinstance(view, str):
            continue

        if view.startswith("mu300/"):
            source_rel = (
                LUCI_APP
                / "htdocs/luci-static/resources/view"
                / f"{view}.js"
            )
        elif view.startswith("e5-bluetooth/"):
            source_rel = (
                OVERLAY
                / "www/luci-static/resources/view"
                / f"{view}.js"
            )
        elif view.startswith("e5-infoscreen/"):
            name = view.split("/", 1)[1]
            if name == "settings":
                source_rel = INFOSCREEN / "base/luci-settings.js"
            else:
                source_rel = INFOSCREEN / f"{name}.js"
        elif view == OTA_VIEW:
            source_rel = (
                OTA_RUNTIME
                / "htdocs/luci-static/resources/view"
                / f"{view}.js"
            )
        else:
            continue

        source = root / source_rel
        if not source.is_file():
            raise FileNotFoundError(f"Missing upstream view source {source_rel}")
        view_file = ExpectedFile(
            path=_view_path(view),
            data=normalize_newlines(source.read_bytes()),
            source=source_rel.as_posix(),
            category="page-view",
        )
        depends = entry.get("depends", {})
        acl_roles = tuple(depends.get("acl", ())) if isinstance(depends, dict) else ()
        pages.append(
            PageExpectation(
                route=route,
                title=str(entry.get("title", "")),
                view=view,
                menu_file=menu.file.path,
                menu_entry=entry,
                acl_roles=acl_roles,
                view_file=view_file,
            )
        )

    pages.sort(key=lambda page: page.route)
    if len(pages) != EXPECTED_PAGE_COUNT:
        raise ValueError(
            f"Expected {EXPECTED_PAGE_COUNT} routable pages, found {len(pages)}"
        )
    page_groups = {group: 0 for group in sorted(EXPECTED_PAGE_GROUPS)}
    for page in pages:
        group = _page_group(page.view)
        page_groups[group] = page_groups.get(group, 0) + 1
    if page_groups != EXPECTED_PAGE_GROUPS:
        raise ValueError(
            f"Expected page groups {EXPECTED_PAGE_GROUPS}, found {page_groups}"
        )
    mu300_js = sorted(
        {
            page.view
            for page in pages
            if page.view.startswith("mu300/")
        }
    )
    if len(mu300_js) != EXPECTED_MU300_VIEW_JS_COUNT:
        raise ValueError(
            "Expected 17 mu300 JavaScript pages, "
            f"found {len(mu300_js)}"
        )

    resources = _resource_expectations(root, pages)
    return Contract(
        source_root=root,
        pages=tuple(pages),
        menus=tuple(menu_expectations),
        acls=tuple(acl_expectations),
        resources=resources,
        obsolete_routes=OBSOLETE_ROUTES,
        substitutions={
            "bluetooth": BLUETOOTH_SUBSTITUTION,
            "boot": BOOT_SUBSTITUTION,
        },
        custom_namespaces=CUSTOM_NAMESPACES,
    )


def contract_document(contract: Contract) -> dict[str, Any]:
    return {
        "schema_version": CONTRACT_VERSION,
        "source": "changxing60 source contract",
        "source_root": str(contract.source_root),
        "summary": contract.summary(),
        "pages": [
            {
                "route": page.route,
                "title": page.title,
                "view": page.view,
                "view_file": page.view_file.path,
                "view_sha256": page.view_file.digest,
                "menu_file": page.menu_file,
                "acl_roles": list(page.acl_roles),
                "source": page.view_file.source,
            }
            for page in contract.pages
        ],
        "menus": [
            {
                "path": menu.file.path,
                "source": menu.file.source,
                "routes": sorted(menu.routes),
            }
            for menu in contract.menus
        ],
        "acls": [
            {
                "path": acl.file.path,
                "source": acl.file.source,
                "roles": sorted(acl.roles),
            }
            for acl in contract.acls
        ],
        "resources": [
            {
                "path": resource.file.path,
                "source": resource.file.source,
                "sha256": resource.file.digest,
                "required_by": list(resource.required_by),
            }
            for resource in contract.resources
        ],
        "obsolete_routes": contract.obsolete_routes,
        "custom_substitutions": contract.substitutions,
    }

