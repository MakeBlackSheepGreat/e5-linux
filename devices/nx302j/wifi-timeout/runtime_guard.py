#!/usr/bin/env python3
"""Offline transaction tool for the NX302J PHY-add hotplug retry source.

The 30-second ``Tearing down phy0`` loop correlates with the upstream
``10-wifi-detect`` script calling ``wifi config`` and
``ubus call network.wireless retry`` on every PHY ``add`` event while radio0
is the disabled-only NX302J template.  This tool edits only an explicit
offline root filesystem:

* ``etc/hotplug.d/ieee80211/10-wifi-detect`` is backed up and replaced;
* ``etc/config/wireless`` is never opened, checked, or changed;
* other profiles and custom wireless configurations retain upstream actions;
* no kernel module is loaded, unloaded, or rebuilt at runtime.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil

from nx_offline import (
    OfflineError,
    cli_main,
    file_mode,
    read_regular,
    replace_atomic,
    resolve_root,
    safe_path,
    sha256,
    write_exclusive,
)


SCHEMA = 1
TOOL = "nx302j-wifi-timeout-runtime"
PROFILE_RELATIVE = "etc/e5/device-profile"
HOTPLUG_RELATIVE = "etc/hotplug.d/ieee80211/10-wifi-detect"
STATE_RELATIVE = "etc/nx302j-wifi-timeout"
MANIFEST_NAME = "manifest.json"
BACKUP_NAME = "10-wifi-detect.orig"

PROFILE = b"nx302j\n"

UPSTREAM_HOTPLUG = (
    b"#!/bin/sh\n"
    b"\n"
    b'[ "${ACTION}" = "add" ] && [ -f /etc/board.json ] && {\n'
    b"\t/sbin/wifi config\n"
    b"\tubus call network.wireless retry\n"
    b"}\n"
)
UPSTREAM_SHA256 = "0f8f0830ce3f7708505596b6b933e6ec6bc1156af26ae890ba4b69ae015abdfb"

DISABLED_TEMPLATE_SHA256 = (
    "4049f894bdd0ac05a997ded1233d63d5828040050b46f011fb1d581554d84508"
)
STANDALONE_MARKER_SHA256 = (
    "6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb"
)

GUARDED_HOTPLUG = (
    b"#!/bin/sh\n"
    b"# NX302J wifi-timeout guard: skip the OpenWrt 25.12 PHY-add retry only\n"
    b"# for the pinned disabled-only NX302J radio or standalone-AP marker.\n"
    b"# Custom wireless configuration and every other profile keep upstream\n"
    b"# behavior. This script never writes wireless configuration or reloads\n"
    b"# kernel modules.\n"
    b"(\n"
    b"\troot=${NX302J_WIFI_GUARD_ROOT:-}\n"
    b"\tprofile=${NX302J_WIFI_GUARD_PROFILE:-$root/etc/e5/device-profile}\n"
    b"\twireless=${NX302J_WIFI_GUARD_WIRELESS:-$root/etc/config/wireless}\n"
    b"\tboard=${NX302J_WIFI_GUARD_BOARD:-$root/etc/board.json}\n"
    b"\tsha256sum_cmd=${NX302J_WIFI_GUARD_SHA256SUM:-sha256sum}\n"
    b"\tlogger_cmd=${NX302J_WIFI_GUARD_LOGGER:-logger}\n"
    b"\twifi_cmd=${NX302J_WIFI_GUARD_WIFI:-/sbin/wifi}\n"
    b"\tubus_cmd=${NX302J_WIFI_GUARD_UBUS:-ubus}\n"
    b'\tif [ "${ACTION:-}" = add ] && [ -f "$profile" ] && [ -f "$wireless" ]; then\n'
    b'\t\tprofile_value=$(cat "$profile" 2>/dev/null) || profile_value=\n'
    b'\t\tsize=$(wc -c <"$wireless" 2>/dev/null | tr -d " ") || size=\n'
    b'\t\tsum=$("$sha256sum_cmd" "$wireless" 2>/dev/null) || sum=\n'
    b"\t\tsum=${sum%% *}\n"
    b'\t\tif [ "$profile_value" = nx302j ] && {\n'
    b'\t\t\t{ [ "$size" -eq 128 ] && [ "$sum" = ' + DISABLED_TEMPLATE_SHA256.encode() + b" ]; } ||\n"
    b'\t\t\t{ [ "$size" -eq 33 ] && [ "$sum" = ' + STANDALONE_MARKER_SHA256.encode() + b" ]; }\n"
    b"\t\t}; then\n"
    b"\t\t\t\"$logger_cmd\" -t nx302j-wifi-timeout 'skipped PHY-add wifi-config retry for pinned NX302J wireless state' 2>/dev/null || :\n"
    b'\t\telif [ -f "$board" ]; then\n'
    b'\t\t\t"$wifi_cmd" config || :\n'
    b'\t\t\t"$ubus_cmd" call network.wireless retry || :\n'
    b"\t\tfi\n"
    b'\telif [ "${ACTION:-}" = add ] && [ -f "$board" ]; then\n'
    b'\t\t"$wifi_cmd" config || :\n'
    b'\t\t"$ubus_cmd" call network.wireless retry || :\n'
    b"\tfi\n"
    b")\n"
    b":\n"
)
GUARDED_SHA256 = sha256(GUARDED_HOTPLUG)


def _manifest_bytes(manifest: dict[str, object]) -> bytes:
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("ascii")


def _state_dir(root: Path) -> Path:
    etc = safe_path(root, "etc")
    state = etc / "nx302j-wifi-timeout"
    if os.path.lexists(state) and (
        not state.is_dir()
        or state.is_symlink()
        or getattr(os.path, "isjunction", lambda _: False)(state)
    ):
        raise OfflineError(f"unsafe state directory: {state}")
    return state


def _read_profile(root: Path) -> bytes:
    return read_regular(safe_path(root, PROFILE_RELATIVE), limit=4096)


def _load_manifest(state: Path) -> dict[str, object]:
    try:
        manifest = json.loads(
            read_regular(state / MANIFEST_NAME).decode("ascii")
        )
    except (OfflineError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise OfflineError("invalid runtime guard manifest") from error
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema") != SCHEMA
        or manifest.get("tool") != TOOL
    ):
        raise OfflineError("unsupported runtime guard manifest")
    return manifest


def check(root: Path | str) -> dict[str, object]:
    offline_root = resolve_root(root)
    profile = _read_profile(offline_root)
    hotplug_path = safe_path(offline_root, HOTPLUG_RELATIVE)
    hotplug = read_regular(hotplug_path)
    state = _state_dir(offline_root)
    if hotplug == UPSTREAM_HOTPLUG:
        status = "ready" if profile == PROFILE else "unsupported-profile"
    elif hotplug == GUARDED_HOTPLUG:
        status = "applied"
    else:
        status = "unknown-hotplug"
    report: dict[str, object] = {
        "status": status,
        "root": str(offline_root),
        "profile": profile.decode("ascii", "replace").strip(),
        "profile_ok": profile == PROFILE,
        "hotplug_sha256": sha256(hotplug),
        "upstream_sha256": UPSTREAM_SHA256,
        "guarded_sha256": GUARDED_SHA256,
        "wireless_modified": False,
        "device_access": False,
        "network_access": False,
    }
    if state.is_dir():
        manifest = _load_manifest(state)
        report["manifest_phase"] = manifest.get("phase")
        report["rollback_ready"] = sha256(hotplug) in (
            UPSTREAM_SHA256,
            GUARDED_SHA256,
        )
    return report


def apply(root: Path | str) -> str:
    offline_root = resolve_root(root)
    profile = _read_profile(offline_root)
    if profile != PROFILE:
        raise OfflineError("offline root profile is not exactly nx302j")
    hotplug_path = safe_path(offline_root, HOTPLUG_RELATIVE)
    current = read_regular(hotplug_path)
    state = _state_dir(offline_root)
    if state.exists():
        manifest = _load_manifest(state)
        if (
            current == GUARDED_HOTPLUG
            and manifest.get("hotplug_guarded_sha256") == GUARDED_SHA256
        ):
            return "already-applied"
        raise OfflineError("state directory exists but guard is not applied")
    if current == GUARDED_HOTPLUG:
        return "already-applied-without-manifest"
    if sha256(current) != UPSTREAM_SHA256 or current != UPSTREAM_HOTPLUG:
        raise OfflineError("unknown upstream hotplug script; refusing to replace it")

    state.mkdir(mode=0o700)
    replaced = False
    try:
        write_exclusive(state / BACKUP_NAME, current, 0o600)
        manifest: dict[str, object] = {
            "schema": SCHEMA,
            "tool": TOOL,
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "phase": "applying",
            "wireless_touched": False,
            "hotplug_original_sha256": sha256(current),
            "hotplug_guarded_sha256": GUARDED_SHA256,
        }
        write_exclusive(state / MANIFEST_NAME, _manifest_bytes(manifest), 0o600)
        replace_atomic(hotplug_path, GUARDED_HOTPLUG, file_mode(hotplug_path))
        replaced = True
        if read_regular(hotplug_path) != GUARDED_HOTPLUG:
            raise OfflineError("guarded hotplug readback failed")
        manifest["phase"] = "applied"
        replace_atomic(state / MANIFEST_NAME, _manifest_bytes(manifest), 0o600)
        return "applied"
    except Exception:
        if replaced:
            try:
                replace_atomic(hotplug_path, current, file_mode(hotplug_path))
            except Exception:
                pass
        if not replaced or read_regular(hotplug_path) == current:
            shutil.rmtree(state)
        raise


def rollback(root: Path | str) -> str:
    offline_root = resolve_root(root)
    hotplug_path = safe_path(offline_root, HOTPLUG_RELATIVE)
    state = _state_dir(offline_root)
    if not state.is_dir():
        raise OfflineError(f"missing runtime guard state: {state}")
    manifest = _load_manifest(state)
    if manifest.get("phase") not in ("applying", "applied"):
        raise OfflineError(f"unsupported manifest phase: {manifest.get('phase')}")
    current = read_regular(hotplug_path)
    if current == GUARDED_HOTPLUG:
        original = read_regular(state / BACKUP_NAME)
        if original != UPSTREAM_HOTPLUG or sha256(original) != UPSTREAM_SHA256:
            raise OfflineError("runtime guard backup does not match pinned upstream")
        if manifest.get("hotplug_original_sha256") != UPSTREAM_SHA256:
            raise OfflineError("manifest backup hash is not pinned upstream")
        replace_atomic(hotplug_path, original, file_mode(hotplug_path))
        if read_regular(hotplug_path) != original:
            raise OfflineError("runtime guard rollback readback failed")
    elif current != UPSTREAM_HOTPLUG:
        raise OfflineError(
            "guarded hotplug script has local edits; refusing to overwrite them"
        )
    shutil.rmtree(state)
    return "rolled-back"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "apply", "rollback"):
        command = subparsers.add_parser(name)
        command.add_argument("offline_root", type=Path)
    arguments = parser.parse_args(argv)
    if arguments.command == "check":
        report = check(arguments.offline_root)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] in ("ready", "applied") else 1
    if arguments.command == "apply":
        outcome = apply(arguments.offline_root)
    else:
        outcome = rollback(arguments.offline_root)
    print(json.dumps({"status": outcome}))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main(main))
