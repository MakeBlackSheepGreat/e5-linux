"""Stage the NX302J e5-cpu compatibility overlay.

The upstream ACL, LuCI menu and CPU view are reused byte-for-byte from the
pinned e5-linux baseline. The rpcd helper is the NX302J adapter in e5-cpu.py.
No e5-cpu init script is staged because NX302J keeps its existing CPU driver
and boot replay services.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]

UPSTREAM_ROOT = E5_ROOT / "openwrt/luci-app-t551m"
UPSTREAM_FILES = {
    "rpcd": (
        UPSTREAM_ROOT / "root/usr/libexec/rpcd/e5-cpu",
        "ec9338ede81662bea562e177149ab40388cd5a664ff40e2babbed4a10fb287b6",
    ),
    "acl": (
        UPSTREAM_ROOT / "root/usr/share/rpcd/acl.d/e5-cpu.json",
        "735e3091c5fc1b433dd4276eee3a8825ae276ac145c2ffa8fb45961b63a54033",
    ),
    "menu": (
        UPSTREAM_ROOT / "root/usr/share/luci/menu.d/e5-cpu.json",
        "37ee5ba80c4fac9121f46503de42358b6dfe7d110ca3e0a0b897ec5275193489",
    ),
    "view": (
        UPSTREAM_ROOT / "htdocs/luci-static/resources/view/mu300/cpu.js",
        "3d995e85bdb827c5c1c021cfa9785a7d997b0676d6530dd5ebae49e3e50e199a",
    ),
    "init": (
        UPSTREAM_ROOT / "root/etc/init.d/e5-cpu",
        "fcc3b858ae7bf16deede4a4436029034d90de88d04c07ba5e727ef817c1d7e23",
    ),
    "backend": (
        UPSTREAM_ROOT / "root/usr/libexec/unisoc-modem/cpu-control",
        "97fb032c2f4b8c88d86fe8e313dbfbea026b171d836d20cb354a8ec992af0d79",
    ),
}

ACL_TARGET = "usr/share/rpcd/acl.d/e5-cpu.json"
MENU_TARGET = "usr/share/luci/menu.d/e5-cpu.json"
VIEW_TARGET = "www/luci-static/resources/view/mu300/cpu.js"
RPC_TARGET = "usr/libexec/rpcd/e5-cpu"
NX_ACL_TARGET = "usr/share/rpcd/acl.d/luci-app-mu300.json"


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def validate_upstream():
    """Verify every upstream input used to establish the compatibility contract."""
    verified = {}
    for name, (path, digest) in UPSTREAM_FILES.items():
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ValueError(f"Missing upstream input: {path}") from exc
        actual = _sha256(data)
        if actual != digest:
            raise ValueError(
                f"Upstream {name} changed: expected {digest}, found {actual}"
            )
        verified[name] = data
    return verified


def merge_existing_acl(existing):
    """Merge e5-cpu grants into an existing luci-app-mu300 ACL without widening it."""
    if isinstance(existing, (bytes, bytearray)):
        try:
            document = json.loads(bytes(existing).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("Existing ACL is not valid UTF-8 JSON") from exc
    elif isinstance(existing, dict):
        document = copy.deepcopy(existing)
    else:
        raise ValueError("Existing ACL must be JSON bytes or a mapping")
    if not isinstance(document, dict) or not isinstance(
        document.get("luci-app-mu300"), dict
    ):
        raise ValueError("Existing ACL lacks the luci-app-mu300 role")
    role = document["luci-app-mu300"]
    grants = (("read", ["get"]), ("write", ["apply", "reset"]))
    for section, methods in grants:
        area = role.get(section)
        if not isinstance(area, dict) or not isinstance(area.get("ubus"), dict):
            raise ValueError(f"Existing ACL lacks {section}.ubus")
        ubus = area["ubus"]
        prior = ubus.get("e5-cpu")
        if prior is not None:
            if (
                not isinstance(prior, list)
                or any(not isinstance(item, str) for item in prior)
                or len(prior) != len(methods)
                or set(prior) != set(methods)
            ):
                raise ValueError(
                    f"Existing ACL has unexpected e5-cpu {section} methods"
                )
        ubus["e5-cpu"] = list(methods)
    return (
        json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")


def files(existing_acl=None):
    """Return target path -> (bytes, mode) for the NX302J compatibility overlay."""
    upstream = validate_upstream()
    helper = (HERE / "e5-cpu.py").read_bytes().replace(b"\r\n", b"\n")
    if not helper.startswith(b"#!/usr/bin/python3\n"):
        raise ValueError("e5-cpu.py must begin with the OpenWrt Python shebang")
    items = {
        ACL_TARGET: (upstream["acl"], 0o644),
        MENU_TARGET: (upstream["menu"], 0o644),
        VIEW_TARGET: (upstream["view"], 0o644),
        RPC_TARGET: (helper, 0o755),
    }
    if existing_acl is not None:
        items[NX_ACL_TARGET] = (merge_existing_acl(existing_acl), 0o644)
    return items
