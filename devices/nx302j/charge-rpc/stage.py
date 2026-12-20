"""Stage the single native NX302J e5-charge backend.

The controller is installed as ``/usr/libexec/e5-charge-core.uc`` and reads
UCI package ``e5-charge`` (``/etc/config/e5-charge``).  The native daemon,
RPC helpers and UI use one policy implementation.  ``mu300-charge`` is kept
only as a thin RPC object-name compatibility alias.
"""
from __future__ import annotations

import json
import re
import runpy
from pathlib import Path

HERE = Path(__file__).resolve().parent
NX_DIR = HERE.parent
E5_ROOT = NX_DIR.parents[1]
WORKSPACE = NX_DIR.parents[2]
DISPATCH_TEMPLATE = HERE / "charge-dispatch.uc"
CLI_SOURCE = WORKSPACE / "tools/nx-display/nx-charge-main.uc"

CORE_PATH = "usr/libexec/e5-charge-core.uc"
CLI_PATH = "usr/libexec/e5-charge-cli.uc"
COMPAT_POLICY_PATH = "opt/nx-e5/nx-charge.uc"
ACL_PATH = "usr/share/rpcd/acl.d/luci-app-nx-charge.json"
VIEW_PATH = "www/luci-static/resources/mu300/charge.js"
METHODS = {
    "get": {},
    "configure": {"enabled": "", "start": "", "stop": "", "power_on": ""},
    "full_once": {},
    "pause": {},
    "resume": {},
}


def render_policy(policy: bytes) -> bytes:
    """Validate and return the native controller without a second policy patch."""
    if not isinstance(policy, bytes):
        raise TypeError("policy must be bytes")
    text = policy.decode("utf-8")
    if "export function controller(" not in text:
        raise ValueError("charge policy lacks the native e5-charge controller")
    if "PKG = 'e5-charge'" not in text:
        raise ValueError("charge policy must use UCI e5-charge")
    if "/etc/config/mu300-charge" in text or "PKG = 'mu300-charge'" in text:
        raise ValueError("charge policy still owns the legacy mu300-charge backend")
    return policy


def _methods_json(script: str) -> str:
    match = re.search(r"^const methods = (.+);$", script, re.MULTILINE)
    if not match:
        raise ValueError("Dispatch template does not declare const methods")
    if not isinstance(json.loads(match.group(1)), dict):
        raise ValueError("Dispatch methods must be an object")
    return match.group(1)


def _render_dispatch() -> bytes:
    template = DISPATCH_TEMPLATE.read_text(encoding="utf8")
    marker = "/* METHODS */{}"
    if template.count(marker) != 1:
        raise ValueError("Dispatch template must contain one methods marker")
    return template.replace(marker, json.dumps(METHODS, separators=(",", ":")), 1).encode()


def _native_init() -> bytes:
    source = E5_ROOT / "openwrt/overlay/etc/init.d/e5-charge"
    if not source.is_file():
        raise ValueError("native e5-charge init script is unavailable")
    return source.read_bytes().replace(b"\r\n", b"\n")


def _native_wrapper() -> bytes:
    source = E5_ROOT / "openwrt/overlay/usr/libexec/e5-charge"
    if not source.is_file():
        raise ValueError("native e5-charge daemon wrapper is unavailable")
    return source.read_bytes().replace(b"\r\n", b"\n")


def _render_cli() -> bytes:
    """Return the thin standalone adapter that imports the native controller."""
    if not CLI_SOURCE.is_file():
        raise ValueError("native e5-charge CLI adapter source is unavailable")
    cli = CLI_SOURCE.read_bytes().replace(b"\r\n", b"\n")
    if not cli.endswith(b"\n"):
        cli += b"\n"
    if b"import { controller } from '/usr/libexec/e5-charge-core.uc';" not in cli:
        raise ValueError("CLI adapter does not import e5-charge-core.uc")
    if b"export " in cli or b"function applyCharge(" in cli or b"PKG = 'e5-charge'" in cli:
        raise ValueError("CLI adapter must not contain a second charge policy")
    return cli


def files(policy: bytes) -> dict[str, tuple[bytes, int]]:
    """Return native e5-charge files plus the two RPC object-name aliases."""
    policy = render_policy(policy)
    cli = _render_cli()
    view = runpy.run_path(str(NX_DIR / "charge-view.py"))
    acl = {
        "luci-app-nx-charge": {
            "description": "NX302J battery controls",
            "read": {"ubus": {"e5-charge": ["get"], "mu300-charge": ["get"]}},
            "write": {
                "ubus": {
                    "e5-charge": ["configure", "full_once", "pause", "resume"],
                    "mu300-charge": ["configure", "full_once", "pause", "resume"],
                }
            },
        }
    }
    dispatch = _render_dispatch()
    items = {
        CORE_PATH: (policy, 0o644),
        CLI_PATH: (cli, 0o644),
        COMPAT_POLICY_PATH: (cli, 0o644),
        "usr/libexec/e5-charge": (_native_wrapper(), 0o755),
        "etc/init.d/e5-charge": (_native_init(), 0o755),
        "usr/share/rpcd/acl.d/luci-app-nx-charge.json": (
            json.dumps(acl, ensure_ascii=False, separators=(",", ":")).encode(),
            0o644,
        ),
        "usr/libexec/rpcd/e5-charge": (dispatch, 0o755),
        "usr/libexec/rpcd/mu300-charge": (dispatch, 0o755),
        VIEW_PATH: (view["render"](), 0o644),
    }
    return items
