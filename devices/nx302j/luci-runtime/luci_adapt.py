"""NX302J-safe page and ACL adaptations for the changxing60 LuCI contract."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any


HERE = Path(__file__).resolve().parent
ASSET_ROOT = HERE / "assets"

NV_VIEW_TARGET = "www/luci-static/resources/view/mu300/nv.js"
SOUNDS_VIEW_TARGET = "www/luci-static/resources/view/mu300/sounds.js"
NV_ACL_TARGET = "usr/share/rpcd/acl.d/e5-nv.json"
SOUNDS_ACL_TARGET = "usr/share/rpcd/acl.d/e5-sounds.json"


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def digest(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()


@dataclass(frozen=True)
class SafePage:
    name: str
    view_target: str
    acl_target: str
    role: str
    object_name: str
    status: str
    view_bytes: bytes
    acl_document: dict[str, Any]
    replaceable_view_hashes: frozenset[str]

    @property
    def view_sha256(self) -> str:
        return digest(self.view_bytes)

    @property
    def acl_bytes(self) -> bytes:
        return _json_bytes(self.acl_document)

    @property
    def acl_sha256(self) -> str:
        return digest(self.acl_bytes)


def _asset(relative: str) -> bytes:
    path = ASSET_ROOT / relative
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing NX LuCI safe asset: {relative}")
    data = path.read_bytes()
    if b"\r" in data or b"\x00" in data or not data:
        raise ValueError(f"Invalid NX LuCI safe asset: {relative}")
    return data


def _role_document(role: str, object_name: str, description: str) -> dict[str, Any]:
    return {
        role: {
            "description": description,
            "read": {"ubus": {object_name: ["status"]}},
            "write": {},
        }
    }


NV_SAFE_PAGE = SafePage(
    name="nv-readonly",
    view_target=NV_VIEW_TARGET,
    acl_target=NV_ACL_TARGET,
    role="e5-nv",
    object_name="e5-nv",
    status="safe_read_only",
    view_bytes=_asset("mu300/nv-readonly.js"),
    acl_document=_role_document(
        "e5-nv",
        "e5-nv",
        "NX302J read-only NV status; write and sensitive operations disabled",
    ),
    replaceable_view_hashes=frozenset(
        (
            "1829b3c79843dc38865745261abc30cff41c648f6f3bd23d9f59f19ec6cdc29a",
            "7145ce3efcd6749a016acfe233f0d2e841b16cd2016a4d39df3872564d4d67d4",
        )
    ),
)

SOUNDS_SAFE_PAGE = SafePage(
    name="sounds-readonly",
    view_target=SOUNDS_VIEW_TARGET,
    acl_target=SOUNDS_ACL_TARGET,
    role="e5-sounds",
    object_name="e5-sounds",
    status="safe_unavailable",
    view_bytes=_asset("mu300/sounds.js"),
    acl_document=_role_document(
        "e5-sounds",
        "e5-sounds",
        "NX302J read-only sound backend probe; configuration and upload disabled",
    ),
    replaceable_view_hashes=frozenset(
        ("68bb181042ab1a1363ee89b2280388891ff2fdd993fa6d0efb1ac80f64d93ea4",),
    ),
)

SAFE_PAGES_BY_VIEW = {
    "mu300/nv": NV_SAFE_PAGE,
    "mu300/sounds": SOUNDS_SAFE_PAGE,
}

SAFE_PAGES_BY_ACL = {
    NV_SAFE_PAGE.acl_target: NV_SAFE_PAGE,
    SOUNDS_SAFE_PAGE.acl_target: SOUNDS_SAFE_PAGE,
}

SAFE_PAGES_BY_ROLE = {
    NV_SAFE_PAGE.role: NV_SAFE_PAGE,
    SOUNDS_SAFE_PAGE.role: SOUNDS_SAFE_PAGE,
}


def safe_acl_matches(entry: Any, page: SafePage) -> bool:
    if not isinstance(entry, dict):
        return False
    read = entry.get("read")
    write = entry.get("write")
    if not isinstance(read, dict) or write != {}:
        return False
    ubus = read.get("ubus")
    if not isinstance(ubus, dict) or set(ubus) != {page.object_name}:
        return False
    methods = ubus.get(page.object_name)
    return isinstance(methods, list) and set(methods) == {"status"} and len(methods) == 1


def sanitized_acl_document(
    existing: dict[str, Any], page: SafePage
) -> dict[str, Any]:
    result = {key: value for key, value in existing.items() if key != page.role}
    result[page.role] = page.acl_document[page.role]
    return result
