#!/usr/bin/env python3
"""Stage and verify the NX302J Wi-Fi/OpenWrt ownership alignment slice.

This tool operates only on an explicit offline root. It never invokes ubus,
uci, adb, ssh, service scripts, kernel module tools, or any network client.
The only files it may create or replace are under:

    etc/nx-wifi-align/

The live OpenWrt ownership files remain untouched:

    /etc/config/wireless
    /etc/config/network
    /etc/hotplug.d/ieee80211/10-wifi-detect
    /etc/mu300/hotspot.conf
    /run/mu300-hostapd.conf

The generated wireless projection is deliberately non-live and must never be
installed at /etc/config/wireless.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
from typing import Any, Callable, Iterable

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



SCHEMA_INSPECT = "nx302j-wifi-align-inspect/v1"
SCHEMA_OWNERSHIP = "nx302j-wifi-align-ownership/v1"
SCHEMA_PROJECTION = "NX302J_WIFI_ALIGN_WIRELESS_PROJECTION_V1"
SCHEMA_UFI = "nx302j-wifi-align-ufi/v1"
SCHEMA_MANIFEST = "nx302j-wifi-align-manifest/v1"
SCHEMA_TRANSACTION = "nx302j-wifi-align-transaction/v1"

MAX_READ_BYTES = 2 * 1024 * 1024

PROFILE_BYTES = b"nx302j\n"
PROFILE_SHA256 = hashlib.sha256(PROFILE_BYTES).hexdigest()

WIRELESS_SENTINEL = b"# NX302J standalone AP owns phy0\n"
WIRELESS_SENTINEL_SHA256 = (
    "6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb"
)

LEGACY_WIRELESS_TEMPLATE = (
    b"config wifi-device 'radio0'\n"
    b"\toption type 'mac80211'\n"
    b"\toption path 'platform/sprd-marlin3/sprd-marlin3:wlan'\n"
    b"\toption disabled '1'\n"
)
LEGACY_WIRELESS_SHA256 = (
    "4049f894bdd0ac05a997ded1233d63d5828040050b46f011fb1d581554d84508"
)

UPSTREAM_WIFI_DETECT = (
    b"#!/bin/sh\n"
    b"\n"
    b'[ "${ACTION}" = "add" ] && [ -f /etc/board.json ] && {\n'
    b"\t/sbin/wifi config\n"
    b"\tubus call network.wireless retry\n"
    b"}\n"
)
UPSTREAM_WIFI_DETECT_SHA256 = (
    "0f8f0830ce3f7708505596b6b933e6ec6bc1156af26ae890ba4b69ae015abdfb"
)

STANDALONE_WIFI_DETECT_GUARD = (
    b"#!/bin/sh\n"
    b"if ! cmp -s /etc/config/wireless /etc/nx-ap-session3/standalone; then\n"
    b"    . /etc/nx-ap-session3/10-wifi-detect\n"
    b"fi\n"
)
STANDALONE_WIFI_DETECT_GUARD_SHA256 = (
    "d1d67fa040d3fc1d50d00bf4d85edc590ecb1548d72fadf57612136bfcbd9ef7"
)

OWNER_MODULE_SHA256 = (
    "3b016c1156d35af196f72bfb0a257332da7891e49a0d95cd3a1972acd1b41c35"
)
OWNER_MODULE_LEGACY_SHA256 = (
    "8aa1c490a348ea3857c1f888b64424d91f0e8747c393cd9ab07663ed468d3d80"
)

PROFILE = "etc/e5/device-profile"
WIRELESS = "etc/config/wireless"
NETWORK = "etc/config/network"
BOARD = "etc/board.json"
HOTPLUG = "etc/hotplug.d/ieee80211/10-wifi-detect"
E5_FIRSTBOOT = "etc/uci-defaults/91-e5-wireless"
E5_STAMP = "etc/e5/configured.wireless"
E5_WIFI_HOTPLUG = "etc/hotplug.d/ieee80211/20-e5-first-wireless"

STANDALONE_DIR = "etc/nx-ap-session3"
STANDALONE_COPY = "etc/nx-ap-session3/standalone"
STANDALONE_WIRELESS_BACKUP = "etc/nx-ap-session3/wireless"
STANDALONE_HOTPLUG_BACKUP = "etc/nx-ap-session3/10-wifi-detect"

OWNER_MODULE = "opt/nx-e5/nx-hotspot.uc"
OWNER_SERVICE = "etc/init.d/nx302j-wlan0"
OWNER_SUPERVISOR = "usr/sbin/nx302j-ap"
PERSISTENT_HOTSPOT = "etc/mu300/hotspot.conf"
RUNTIME_HOSTAPD = "run/mu300-hostapd.conf"

NM_HOTSPOT = "etc/NetworkManager/system-connections/Hotspot.nmconnection"
NMCLI = "usr/bin/nmcli"

UFI_RUNTIME = "usr/lib/ufi-tools"
UFI_HOTSPOT_UC = "usr/libexec/unisoc-modem/hotspot.uc"
UFI_HOTSPOT_BRIDGE = "usr/libexec/unisoc-modem/hotspot-bridge.uc"
UFI_HOTSPOT_ADAPTER = "usr/lib/ufi-tools/ufitools/api/nx_hotspot.py"
UFI_ALTERNATE_BRIDGE = "usr/libexec/nx302j/ufi-hotspot.uc"
UFI_ALTERNATE_ADAPTER = "usr/lib/ufi-tools/ufitools/api/nx_ufi.py"
UFI_UI_COMPAT = "usr/lib/ufi-tools/ufitools/api/ui_compat.py"

TARGET_DIR = "etc/nx-wifi-align"
STATE_DIR_NAME = ".state"
MANIFEST_REL = "etc/nx-wifi-align/manifest.json"
STATE_REL = "etc/nx-wifi-align/.state"
JOURNAL_REL = "etc/nx-wifi-align/.state/transaction.json"

ARTIFACTS = (
    ("etc/nx-wifi-align/ownership.json", "ownership", 0o644),
    ("etc/nx-wifi-align/wireless.projection", "wireless-projection", 0o644),
    ("etc/nx-wifi-align/ufi-discovery.json", "ufi-discovery", 0o644),
)
ARTIFACT_RELS = frozenset(item[0] for item in ARTIFACTS)
MANAGED_RELS = frozenset((*ARTIFACT_RELS, MANIFEST_REL))

UFI_QUERY_FIELDS = ["WiFiModuleSwitch", "ResponseList"]
UFI_AP_FIELDS = [
    "AccessPointSwitchStatus",
    "AccessPointIndex",
    "ChipIndex",
    "SSID",
    "Password",
    "AuthMode",
    "ApMaxStationNumber",
    "ApBroadcastDisabled",
    "ApIsolate",
    "QrImageUrl",
]
UFI_ACTIONS = ["switchWiFiModule", "switchWiFiChip", "setAccessPointInfo"]


class Refused(Exception):
    """An unsafe, unsupported, or inconsistent operation was refused."""


class RecoveryError(Refused):
    """A failed transaction could not be automatically restored."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mode_text(mode: int) -> str:
    return f"{stat.S_IMODE(mode):04o}"


def _parse_mode(value: Any) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-7]{4}", value):
        raise Refused("invalid file mode in transaction metadata")
    return int(value, 8)


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _is_link(info: Any) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attributes & reparse)


def _is_link_path(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return _is_link(info)


def _validate_relative(relative: str) -> PurePosixPath:
    if not isinstance(relative, str) or not relative:
        raise Refused("empty managed path")
    if "\\" in relative or "\x00" in relative:
        raise Refused("unsafe characters in managed path")
    if os.name == "nt" and ":" in relative:
        raise Refused("unsafe drive syntax in managed path")
    pure = PurePosixPath(relative)
    if pure.is_absolute() or str(pure) != relative or ".." in pure.parts or "." in pure.parts:
        raise Refused("path traversal is not allowed: " + relative)
    if not pure.parts:
        raise Refused("empty managed path")
    return pure


def _resolved_root(root: Path) -> Path:
    candidate = root.expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    try:
        info = os.lstat(candidate)
    except FileNotFoundError as error:
        raise Refused("missing root: " + str(root)) from error
    if _is_link(info):
        raise Refused("root symlink is not allowed: " + str(root))
    if not stat.S_ISDIR(info.st_mode):
        raise Refused("root is not a directory: " + str(root))
    resolved = candidate.resolve(strict=True)
    if resolved == Path(resolved.anchor) or resolved.parent == resolved:
        raise Refused("host root is not allowed for offline alignment")
    return resolved


def _safe_path(
    root: Path,
    relative: str,
    *,
    create_parents: bool = False,
    create_final: bool = False,
    created_dirs: list[str] | None = None,
) -> Path | None:
    pure = _validate_relative(relative)
    current = root
    parts = pure.parts
    for index, part in enumerate(parts):
        current = current / part
        if _is_link_path(current):
            raise Refused("symlink is not allowed: " + relative)
        if os.path.lexists(current):
            info = os.lstat(current)
            if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise Refused("path component is not a directory: " + relative)
            continue
        if (index < len(parts) - 1 and create_parents) or (
            index == len(parts) - 1 and create_final
        ):
            current.mkdir(mode=0o755)
            if created_dirs is not None:
                created_dirs.append(str(PurePosixPath(*parts[: index + 1])))
            continue
        return None
    return current


def _read_abs_regular(path: Path, limit: int = MAX_READ_BYTES) -> tuple[bytes, int]:
    try:
        before = os.lstat(path)
    except FileNotFoundError as error:
        raise Refused("missing managed file: " + path.name) from error
    if _is_link(before) or not stat.S_ISREG(before.st_mode):
        raise Refused("not a regular file: " + path.name)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise Refused("cannot open regular file: " + path.name) from error
    try:
        after = os.fstat(descriptor)
        if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            raise Refused("file changed while opening: " + path.name)
        if not stat.S_ISREG(after.st_mode):
            raise Refused("not a regular file: " + path.name)
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
    finally:
        os.close(descriptor)
    if len(data) > limit:
        raise Refused("file is too large: " + path.name)
    return data, stat.S_IMODE(before.st_mode)


def _read_optional(root: Path, relative: str, limit: int = MAX_READ_BYTES) -> bytes | None:
    path = _safe_path(root, relative)
    if path is None or not os.path.lexists(path):
        return None
    data, _mode = _read_abs_regular(path, limit)
    return data


def _stat_optional(root: Path, relative: str) -> os.stat_result | None:
    path = _safe_path(root, relative)
    if path is None or not os.path.lexists(path):
        return None
    info = os.lstat(path)
    if _is_link(info) or not stat.S_ISREG(info.st_mode):
        raise Refused("managed path is not a regular file: " + relative)
    return info


def _exists(root: Path, relative: str) -> bool:
    path = _safe_path(root, relative)
    return bool(path is not None and os.path.lexists(path))


def _executable(info: os.stat_result) -> bool:
    return os.name == "nt" or bool(stat.S_IMODE(info.st_mode) & 0o111)


def _sync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _chmod_descriptor(descriptor: int, mode: int) -> None:
    wanted = stat.S_IMODE(mode)
    if os.name == "nt":
        return
    if hasattr(os, "fchmod"):
        os.fchmod(descriptor, wanted)
    else:
        os.chmod(descriptor, wanted)


def _chmod_path(path: Path, mode: int) -> None:
    if os.name == "nt":
        try:
            path.chmod(stat.S_IMODE(mode))
        except OSError:
            return
        return
    path.chmod(stat.S_IMODE(mode))


def _atomic_write_abs(path: Path, data: bytes, mode: int) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix="." + path.name + ".", suffix=".wifi-align.tmp", dir=str(path.parent)
    )
    temporary = Path(temporary_name)
    try:
        _chmod_descriptor(descriptor, mode)
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        _chmod_path(temporary, mode)
        _replace_file(temporary, path)
        _sync_directory(path.parent)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _mode_matches(info: os.stat_result, expected_mode: int) -> bool:
    if os.name == "nt":
        return True
    return stat.S_IMODE(info.st_mode) == stat.S_IMODE(expected_mode)


def _verify_target(root: Path, relative: str, expected: bytes, expected_mode: int) -> None:
    path = _safe_path(root, relative)
    if path is None or not os.path.lexists(path):
        raise Refused("readback missing: " + relative)
    data, mode = _read_abs_regular(path, max(MAX_READ_BYTES, len(expected)))
    if data != expected:
        raise Refused("readback content mismatch: " + relative)
    if sha256(data) != sha256(expected):
        raise Refused("readback hash mismatch: " + relative)
    if os.name != "nt" and mode != stat.S_IMODE(expected_mode):
        raise Refused("readback mode mismatch: " + relative)


def _call_hook(
    hook: Callable[[str, str | None], None] | None, event: str, relative: str | None = None
) -> None:
    if hook is not None:
        hook(event, relative)


def _replace_managed(
    root: Path,
    relative: str,
    data: bytes,
    mode: int,
    hook: Callable[[str, str | None], None] | None = None,
) -> None:
    pure = _validate_relative(relative)
    parent_relative = str(pure.parent)
    parent = _safe_path(root, parent_relative) if parent_relative != "." else root
    if parent is None or not parent.is_dir():
        raise Refused("managed parent directory is missing: " + relative)
    path = parent / pure.name
    _call_hook(hook, "before_write", relative)
    _atomic_write_abs(path, data, mode)
    _verify_target(root, relative, data, mode)
    _call_hook(hook, "after_write", relative)


def _unlink_managed(
    root: Path,
    relative: str,
    hook: Callable[[str, str | None], None] | None = None,
) -> None:
    path = _safe_path(root, relative)
    if path is None or not os.path.lexists(path):
        return
    info = os.lstat(path)
    if _is_link(info) or not stat.S_ISREG(info.st_mode):
        raise Refused("refusing to remove non-regular file: " + relative)
    _call_hook(hook, "before_unlink", relative)
    path.unlink()
    _sync_directory(path.parent)
    if os.path.lexists(path):
        raise Refused("unlink readback failed: " + relative)
    _call_hook(hook, "after_unlink", relative)


def _parse_key_values(raw: bytes | None) -> dict[str, str]:
    result: dict[str, str] = {}
    if raw is None:
        return result
    text = raw.decode("utf-8", "replace")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        name = name.strip()
        if name:
            result[name] = value.strip()
    return result


def _valid_ssid(value: str | None) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if value.strip() != value or len(value.encode("utf-8")) > 32:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    return value


def _positive_channel(value: str | None) -> int | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,3}", value.strip()):
        return None
    number = int(value.strip(), 10)
    return number if 1 <= number <= 200 else None


def _normalize_band(*values: str | None, channel: int | None = None) -> str | None:
    for value in values:
        if not isinstance(value, str):
            continue
        lowered = value.strip().lower()
        if lowered in {"2", "2g", "2.4", "2.4g", "2.4ghz", "bg", "g", "b"}:
            return "2g"
        if lowered in {"5", "5g", "5ghz", "a", "ac", "ax"}:
            return "5g"
    if channel is not None:
        return "2g" if channel <= 14 else "5g"
    return None


def _valid_country(*values: str | None) -> str:
    for value in values:
        if isinstance(value, str) and re.fullmatch(r"[A-Z]{2}", value.strip()):
            return value.strip()
    return "CN"


def _owner_snapshot(
    root: Path,
    blockers: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    runtime_raw: bytes | None = None
    persistent_raw: bytes | None = None
    try:
        runtime_raw = _read_optional(root, RUNTIME_HOSTAPD)
    except Refused:
        blockers.append("unsafe_path:" + RUNTIME_HOSTAPD)
    try:
        persistent_raw = _read_optional(root, PERSISTENT_HOTSPOT)
    except Refused:
        blockers.append("unsafe_path:" + PERSISTENT_HOTSPOT)

    runtime = _parse_key_values(runtime_raw)
    persistent = _parse_key_values(persistent_raw)
    runtime_ssid_raw = runtime.get("ssid")
    persistent_ssid_raw = persistent.get("SSID")
    runtime_ssid = _valid_ssid(runtime_ssid_raw)
    persistent_ssid = _valid_ssid(persistent_ssid_raw)
    if (
        runtime_raw is not None
        and persistent_raw is not None
        and (runtime_ssid_raw is not None or persistent_ssid_raw is not None)
        and runtime_ssid_raw != persistent_ssid_raw
    ):
        warnings.append("owner_config_ssids_differ")

    if runtime_raw is not None and runtime_ssid:
        source = "runtime-hostapd-config"
        ssid = runtime_ssid
    elif persistent_raw is not None and persistent_ssid:
        source = "persistent-hotspot-config"
        ssid = persistent_ssid
    elif runtime_raw is not None or persistent_raw is not None:
        source = "present-without-valid-ssid"
        ssid = None
    else:
        source = "unavailable"
        ssid = None
    if source in ("unavailable", "present-without-valid-ssid"):
        warnings.append("owner_config_unavailable")

    channel = _positive_channel(runtime.get("channel"))
    if channel is None:
        channel = _positive_channel(persistent.get("CHANNEL"))
    band = _normalize_band(
        runtime.get("band"),
        runtime.get("hw_mode"),
        persistent.get("BAND"),
        channel=channel,
    )
    detected_band = band is not None
    if band is None:
        band = "5g"
    htmode = "HT20" if band == "2g" else "VHT80"
    country = _valid_country(runtime.get("country"), persistent.get("COUNTRY"))

    configured = runtime_raw is not None or persistent_raw is not None
    runtime_secured = bool(runtime.get("wpa_passphrase")) or (
        runtime.get("wpa") not in (None, "", "0")
    )
    persistent_secured = bool(persistent.get("PSK"))
    secured: bool | None
    if not configured:
        secured = None
    elif source == "runtime-hostapd-config":
        secured = runtime_secured
    elif source == "persistent-hotspot-config":
        secured = persistent_secured
    elif runtime_raw is not None:
        secured = runtime_secured
    else:
        secured = persistent_secured
    hidden = False
    if "ignore_broadcast_ssid" in runtime:
        hidden = runtime.get("ignore_broadcast_ssid") not in ("", "0")

    public = {
        "source": source,
        "runtime_config_present": runtime_raw is not None,
        "persistent_config_present": persistent_raw is not None,
        "ssid_present": ssid is not None,
        "configured": configured,
        "secured": secured,
        "hidden": hidden,
        "channel": channel,
        "band": band,
        "band_detected": detected_band,
        "country": country,
        "secret_copied": False,
    }
    return {
        "ssid": ssid,
        "channel": channel,
        "band": band,
        "htmode": htmode,
        "country": country,
        "secured": secured,
        "hidden": hidden,
        "configured": configured,
        "public": public,
    }


def _uci_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return '"' + escaped + '"'


def _render_wireless_projection(snapshot: dict[str, Any]) -> bytes:
    lines = [
        "# " + SCHEMA_PROJECTION,
        "# NON-LIVE PROJECTION. DO NOT INSTALL AT /etc/config/wireless.",
        "# Offline audit evidence only; hardware_verified=false.",
        "# The sole runtime owner is hostapd.wlan0 through /opt/nx-e5/nx-hotspot.uc.",
        "# The Wi-Fi passphrase is intentionally omitted; UFI reads owner:/wifi-key.",
        "config wifi-device 'radio0'",
        "\toption type 'mac80211'",
        "\toption path 'platform/sprd-marlin3/sprd-marlin3:wlan'",
        "\toption band " + _uci_quote(str(snapshot["band"])),
        "\toption channel "
        + _uci_quote(str(snapshot["channel"]) if snapshot["channel"] is not None else "auto"),
        "\toption htmode " + _uci_quote(str(snapshot["htmode"])),
        "\toption country " + _uci_quote(str(snapshot["country"])),
        "\toption cell_density '0'",
        "\toption disabled '"
        + ("0" if snapshot["ssid"] is not None else "1")
        + "'",
    ]
    if snapshot["ssid"] is None:
        lines.extend(
            [
                "",
                "# Owner config was unavailable or lacked a valid SSID at staging time.",
                "# Dynamic AP fields are read live by the owner and are not fabricated here.",
            ]
        )
    else:
        encryption = "psk2+ccmp" if snapshot["secured"] else "none"
        lines.extend(
            [
                "",
                "config wifi-iface 'default_radio0'",
                "\toption device 'radio0'",
                "\toption mode 'ap'",
                "\toption uapsd '0'",
                "\toption network 'lan'",
                "\toption ifname 'wlan0'",
                "\toption wps_pushbutton '0'",
                "\toption ssid " + _uci_quote(str(snapshot["ssid"])),
                "\toption encryption " + _uci_quote(encryption),
                "\toption disabled '0'",
            ]
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _render_ownership(report: dict[str, Any], snapshot: dict[str, Any]) -> bytes:
    ownership = report["ownership"]
    ufi = report["ufi"]
    value = {
        "schema": SCHEMA_OWNERSHIP,
        "profile": "nx302j",
        "hardware_verified": False,
        "selected_owner": {
            "kind": "standalone-hostapd",
            "hostapd_object": "hostapd.wlan0",
            "manager": "nx-e5",
            "interface": "wlan0",
            "bridge": "br-lan",
            "module": "/opt/nx-e5/nx-hotspot.uc",
            "service": "/etc/init.d/nx302j-wlan0",
            "supervisor": "/usr/sbin/nx302j-ap",
            "runtime_config": "/run/mu300-hostapd.conf",
            "persistent_config": "/etc/mu300/hotspot.conf",
            "config_writer": "/opt/nx-e5/nx-hotspot.uc",
            "bridge_membership": "attached to br-lan by /usr/sbin/nx302j-ap",
        },
        "netifd": {
            "may_own_wlan0": False,
            "wireless_config_path": "/etc/config/wireless",
            "wireless_config_state": ownership["wireless_config_state"],
            "wireless_sentinel_sha256": WIRELESS_SENTINEL_SHA256,
            "hotplug_guard_path": "/etc/hotplug.d/ieee80211/10-wifi-detect",
            "hotplug_guard_sha256": STANDALONE_WIFI_DETECT_GUARD_SHA256,
            "hotplug_guard_present": ownership["hotplug_state"] == "standalone-guard",
            "board_wlan_claim_present": ownership["board_wlan_claim_present"],
            "note": "The projection is not UCI input. netifd must not claim phy0 or wlan0.",
        },
        "network_manager": {
            "may_own_wlan0": False,
            "hotspot_connection_present": ownership["network_manager_hotspot_conflict"],
            "nmcli_present": ownership["network_manager_runtime_present"],
        },
        "ufi": {
            "panel_discovery_ready": ufi["discovery_prerequisites_ready"],
            "adapter_detected": ufi["adapter_detected"],
            "query_endpoint": (
                "/api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo"
            ),
            "bridge_of_record": "/usr/libexec/unisoc-modem/hotspot-bridge.uc",
            "python_adapter_of_record": (
                "/usr/lib/ufi-tools/ufitools/api/nx_hotspot.py"
            ),
            "owner_module": "/opt/nx-e5/nx-hotspot.uc",
            "password_source": "owner:/wifi-key",
            "uses_network_manager": False,
            "uses_uci_wireless": False,
        },
        "projection": {
            "path": "/etc/nx-wifi-align/wireless.projection",
            "live": False,
            "install_at_etc_config_wireless_allowed": False,
            "source": snapshot["public"]["source"],
            "ssid_present": snapshot["public"]["ssid_present"],
            "configured": snapshot["public"]["configured"],
            "secured": snapshot["public"]["secured"],
            "band": snapshot["public"]["band"],
            "channel": snapshot["public"]["channel"],
            "secret_copied": False,
        },
        "upstream_comparison": {
            "changxing60_openwrt": {
                "wireless_owner": "netifd with UCI wireless",
                "network_owner": "netifd with UCI network",
                "hostapd_owner": "wifi-scripts generated from UCI",
                "ufi_hotspot_owner": "UCI write followed by wifi reload",
                "nx_compatible": False,
                "reason": (
                    "Enabling UCI AP on NX302J lets netifd claim phy0/wlan0 and "
                    "creates a second hostapd owner."
                ),
            },
            "changxing60_debian": {
                "ufi_hotspot_owner": "NetworkManager Hotspot connection",
                "nx_compatible": False,
                "reason": "NetworkManager is not the NX302J OpenWrt wireless owner.",
            },
            "nx302j": {
                "wireless_owner": "hostapd.wlan0 managed by nx-e5",
                "config_paths": [
                    "/etc/mu300/hotspot.conf",
                    "/run/mu300-hostapd.conf",
                ],
                "ufi_hotspot_owner": (
                    "hotspot-compat/hotspot-bridge.uc to /opt/nx-e5/nx-hotspot.uc"
                ),
            },
        },
    }
    return _json_bytes(value)


def _render_ufi_discovery(report: dict[str, Any]) -> bytes:
    ufi = report["ufi"]
    value = {
        "schema": SCHEMA_UFI,
        "hardware_verified": False,
        "panel_discovery": {
            "ready": ufi["discovery_prerequisites_ready"],
            "adapter_detected": ufi["adapter_detected"],
            "field_query": (
                "GET /api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo"
            ),
            "response_fields": UFI_QUERY_FIELDS,
            "ap_fields": UFI_AP_FIELDS,
            "actions": UFI_ACTIONS,
            "action_endpoint": "POST /api/ui/action",
            "owner_module": "/opt/nx-e5/nx-hotspot.uc",
            "owner_object": "hostapd.wlan0",
            "owner_endpoints": [
                "GET /snapshot",
                "GET /wifi-key",
                "POST /wifi",
                "POST /settings/hotspot",
            ],
            "hotspot_compat_bridge": (
                "/usr/libexec/unisoc-modem/hotspot-bridge.uc"
            ),
            "hotspot_compat_python_adapter": (
                "/usr/lib/ufi-tools/ufitools/api/nx_hotspot.py"
            ),
            "password_source": "owner:/wifi-key",
            "password_staged": False,
            "uses_network_manager": False,
            "uses_uci_wireless": False,
        },
        "invariants": [
            "UFI discovery reads the live owner snapshot, never etc/config/wireless.",
            "UFI actions write only through /opt/nx-e5/nx-hotspot.uc.",
            "The staged projection is audit metadata and is never merged by UFI.",
        ],
    }
    return _json_bytes(value)


def _section_name(line: str) -> tuple[str, str] | None:
    match = re.match(
        r"""^\s*config\s+([A-Za-z0-9_-]+)(?:\s+['"]?([^'"\s]+)['"]?)?\s*$""",
        line,
    )
    if not match:
        return None
    return match.group(1), match.group(2) or ""


def _option_value(line: str) -> tuple[str, str] | None:
    match = re.match(r"""^\s*(?:option|list)\s+([A-Za-z0-9_-]+)\s+(.+?)\s*$""", line)
    if not match:
        return None
    key, raw = match.group(1), match.group(2)
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return key, value


def _inspect_network(raw: bytes | None) -> dict[str, bool]:
    if raw is None:
        return {
            "config_present": False,
            "br_lan_configured": False,
            "lan_interface_present": False,
            "lan_references_br_lan": False,
        }
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in raw.decode("utf-8", "replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        section = _section_name(line)
        if section is not None:
            current = {
                "type": section[0],
                "name": section[1],
                "options": [],
            }
            sections.append(current)
            continue
        option = _option_value(line)
        if option is not None and current is not None:
            current["options"].append(option)

    br_lan_configured = False
    lan_present = False
    lan_references_br_lan = False
    for section in sections:
        pairs = section["options"]
        if section["type"] == "device":
            if any(key == "name" and value == "br-lan" for key, value in pairs):
                br_lan_configured = True
        if section["type"] == "interface" and section["name"] == "lan":
            lan_present = True
            values = [
                value
                for key, value in pairs
                if key in ("device", "ifname", "type")
            ]
            if "br-lan" in values or any("br-lan" == token for value in values for token in value.split()):
                lan_references_br_lan = True
                br_lan_configured = True
    return {
        "config_present": True,
        "br_lan_configured": br_lan_configured,
        "lan_interface_present": lan_present,
        "lan_references_br_lan": lan_references_br_lan,
    }


def _ufi_state(
    root: Path,
    blockers: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    def optional_text(relative: str) -> bytes | None:
        try:
            return _read_optional(root, relative)
        except Refused:
            blockers.append("unsafe_path:" + relative)
            return None

    ui_raw = optional_text(UFI_UI_COMPAT)
    ui_text = ui_raw.decode("utf-8", "replace") if ui_raw is not None else ""
    hotspot_uc = optional_text(UFI_HOTSPOT_UC)
    hotspot_bridge = optional_text(UFI_HOTSPOT_BRIDGE)
    hotspot_adapter = optional_text(UFI_HOTSPOT_ADAPTER)
    alternate_bridge = optional_text(UFI_ALTERNATE_BRIDGE)
    alternate_adapter = optional_text(UFI_ALTERNATE_ADAPTER)

    markers: list[str] = []
    if "NX302J_HOTSPOT_UFI_OVERLAY_V1" in ui_text:
        markers.append("NX302J_HOTSPOT_UFI_OVERLAY_V1")
    if "NX302J_UFI_COMPAT_V1" in ui_text:
        markers.append("NX302J_UFI_COMPAT_V1")

    hotspot_text = hotspot_uc.decode("utf-8", "replace") if hotspot_uc is not None else ""
    hotspot_backend_ok = (
        "NX302J_STANDARD_UCI_HOTSPOT_V1" in hotspot_text
        or "NX302J_HOTSPOT_COMPAT_V1" in hotspot_text
    )
    hotspot_compat_complete = bool(
        ui_raw is not None
        and "NX302J_HOTSPOT_UFI_OVERLAY_V1" in ui_text
        and "nx_hotspot" in ui_text
        and hotspot_uc is not None
        and hotspot_backend_ok
        and hotspot_bridge is not None
        and "NX302J_UFI_HOTSPOT_BRIDGE_V1"
        in hotspot_bridge.decode("utf-8", "replace")
        and hotspot_adapter is not None
        and "NX302J_HOTSPOT_UFI_OVERLAY_V1"
        in hotspot_adapter.decode("utf-8", "replace")
    )
    ufi_compat_complete = bool(
        ui_raw is not None
        and "NX302J_UFI_COMPAT_V1" in ui_text
        and "nx_ufi" in ui_text
        and alternate_bridge is not None
        and "NX302J_UFI_COMPAT_BRIDGE_V1"
        in alternate_bridge.decode("utf-8", "replace")
        and alternate_adapter is not None
        and "NX302J_UFI_COMPAT_V1"
        in alternate_adapter.decode("utf-8", "replace")
    )
    runtime_any = any(
        item is not None
        for item in (
            ui_raw,
            hotspot_uc,
            hotspot_bridge,
            hotspot_adapter,
            alternate_bridge,
            alternate_adapter,
        )
    )
    runtime_dir_present = False
    try:
        runtime_dir_present = _exists(root, UFI_RUNTIME)
    except Refused:
        blockers.append("unsafe_path:" + UFI_RUNTIME)

    if hotspot_compat_complete and not ufi_compat_complete:
        adapter = "hotspot-compat"
        ready = True
    elif ufi_compat_complete and not hotspot_compat_complete:
        adapter = "ufi-compat"
        ready = True
    elif hotspot_compat_complete and ufi_compat_complete:
        adapter = "conflict"
        ready = False
        warnings.append("ufi_overlay_conflict")
        blockers.append("ufi_overlay_conflict")
    elif runtime_any or runtime_dir_present:
        adapter = "partial"
        ready = False
        warnings.append("ufi_overlay_partial")
    else:
        adapter = "none"
        ready = False
        warnings.append("ufi_runtime_not_installed")

    if ui_raw is not None and not markers:
        warnings.append("ufi_ui_compat_unpatched")

    return {
        "runtime_present": runtime_any or runtime_dir_present,
        "adapter_detected": adapter,
        "discovery_prerequisites_ready": ready,
        "ui_compat_markers": markers,
        "query_fields": list(UFI_QUERY_FIELDS),
        "password_source": "owner:/wifi-key",
        "uses_network_manager": False,
        "uses_uci_wireless": False,
    }


def _board_claim_present(root: Path, warnings: list[str]) -> bool:
    try:
        raw = _read_optional(root, BOARD)
    except Refused:
        warnings.append("board_json_unreadable")
        return False
    if raw is None:
        return False
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        warnings.append("board_json_unreadable")
        return False
    return isinstance(parsed, dict) and "wlan" in parsed


def _missing_dirs(root: Path, directory: str) -> list[str]:
    pure = _validate_relative(directory)
    current = root
    missing: list[str] = []
    for index, part in enumerate(pure.parts):
        current = current / part
        if _is_link_path(current):
            raise Refused("symlink is not allowed: " + directory)
        if os.path.lexists(current):
            info = os.lstat(current)
            if not stat.S_ISDIR(info.st_mode):
                raise Refused("managed directory is not a directory: " + directory)
        else:
            missing.append(str(PurePosixPath(*pure.parts[: index + 1])))
            # The remaining children are necessarily absent too.
            for inner in range(index + 1, len(pure.parts)):
                missing.append(str(PurePosixPath(*pure.parts[: inner + 1])))
            break
    return missing


def _manifest_file_entry(relative: str, data: bytes, mode: int, role: str) -> dict[str, Any]:
    return {
        "path": relative,
        "role": role,
        "sha256": sha256(data),
        "size": len(data),
        "mode": _mode_text(mode),
    }


def _build_output_set(
    report: dict[str, Any],
    snapshot: dict[str, Any],
    created_dirs: list[str],
) -> dict[str, dict[str, Any]]:
    ownership = _render_ownership(report, snapshot)
    projection = _render_wireless_projection(snapshot)
    discovery = _render_ufi_discovery(report)
    files = [
        _manifest_file_entry(ARTIFACTS[0][0], ownership, ARTIFACTS[0][2], ARTIFACTS[0][1]),
        _manifest_file_entry(ARTIFACTS[1][0], projection, ARTIFACTS[1][2], ARTIFACTS[1][1]),
        _manifest_file_entry(ARTIFACTS[2][0], discovery, ARTIFACTS[2][2], ARTIFACTS[2][1]),
    ]
    manifest = {
        "schema": SCHEMA_MANIFEST,
        "profile": "nx302j",
        "selected_owner": "standalone-hostapd-wlan0",
        "netifd_wireless_owner": False,
        "network_manager_wlan0_owner": False,
        "live_files_modified": [],
        "hardware_verified": False,
        "created_dirs": list(created_dirs),
        "projection_source": snapshot["public"]["source"],
        "files": files,
    }
    manifest_bytes = _json_bytes(manifest)
    return {
        ARTIFACTS[0][0]: {"data": ownership, "mode": ARTIFACTS[0][2], "role": ARTIFACTS[0][1]},
        ARTIFACTS[1][0]: {"data": projection, "mode": ARTIFACTS[1][2], "role": ARTIFACTS[1][1]},
        ARTIFACTS[2][0]: {"data": discovery, "mode": ARTIFACTS[2][2], "role": ARTIFACTS[2][1]},
        MANIFEST_REL: {"data": manifest_bytes, "mode": 0o644, "role": "manifest"},
    }


def _validate_manifest(raw: bytes) -> tuple[dict[str, Any] | None, str | None]:
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "manifest is not valid UTF-8 JSON"
    if not isinstance(manifest, dict):
        return None, "manifest must be a JSON object"
    if manifest.get("schema") != SCHEMA_MANIFEST:
        return None, "manifest schema mismatch"
    if manifest.get("profile") != "nx302j":
        return None, "manifest profile mismatch"
    if manifest.get("selected_owner") != "standalone-hostapd-wlan0":
        return None, "manifest owner mismatch"
    if manifest.get("netifd_wireless_owner") is not False:
        return None, "manifest permits netifd wireless ownership"
    if manifest.get("network_manager_wlan0_owner") is not False:
        return None, "manifest permits NetworkManager ownership"
    if manifest.get("live_files_modified") != []:
        return None, "manifest live_files_modified must be empty"
    if manifest.get("hardware_verified") is not False:
        return None, "manifest hardware_verified must be false"
    created = manifest.get("created_dirs")
    if not isinstance(created, list) or any(
        not isinstance(item, str) for item in created
    ):
        return None, "manifest created_dirs is invalid"
    for item in created:
        pure = _validate_relative(item)
        target = PurePosixPath(TARGET_DIR)
        if pure.parts[: len(target.parts)] != target.parts:
            return None, "manifest created_dirs escapes target directory"
    files = manifest.get("files")
    if not isinstance(files, list) or len(files) != len(ARTIFACTS):
        return None, "manifest file list is invalid"
    seen: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {
            "path",
            "role",
            "sha256",
            "size",
            "mode",
        }:
            return None, "manifest file entry shape is invalid"
        path = entry.get("path")
        if not isinstance(path, str) or path not in ARTIFACT_RELS:
            return None, "manifest file path is invalid"
        if path in seen:
            return None, "manifest contains duplicate file paths"
        seen.add(path)
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            return None, "manifest sha256 is invalid"
        if type(entry.get("size")) is not int or entry["size"] < 0:
            return None, "manifest size is invalid"
        mode = entry.get("mode")
        if not isinstance(mode, str) or not re.fullmatch(r"[0-7]{4}", mode):
            return None, "manifest mode is invalid"
        if not isinstance(entry.get("role"), str):
            return None, "manifest role is invalid"
    if seen != ARTIFACT_RELS:
        return None, "manifest does not cover the complete artifact set"
    return manifest, None


def _inspect_staged_files(
    root: Path,
    desired: dict[str, dict[str, Any]],
    blockers: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "manifest_present": False,
        "manifest_valid": False,
        "pending_transaction": False,
        "files_match_manifest": None,
        "modified_files": [],
        "missing_files": [],
        "unknown_files": [],
        "state": "absent",
    }

    target_path = _safe_path(root, TARGET_DIR)
    if target_path is not None and os.path.lexists(target_path):
        info = os.lstat(target_path)
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            blockers.append("unsafe_staged_target")
            result["state"] = "invalid"
            return result

    state_path = _safe_path(root, STATE_REL)
    if state_path is not None and os.path.lexists(state_path):
        info = os.lstat(state_path)
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            blockers.append("unsafe_transaction_state")
            result["state"] = "invalid"
            return result
        result["pending_transaction"] = True

    manifest_path = _safe_path(root, MANIFEST_REL)
    manifest_raw: bytes | None = None
    if manifest_path is not None and os.path.lexists(manifest_path):
        result["manifest_present"] = True
        try:
            manifest_raw, _mode = _read_abs_regular(manifest_path)
        except Refused:
            blockers.append("unsafe_manifest_file")
            result["state"] = "invalid"
            return result

    if manifest_raw is not None:
        manifest, error = _validate_manifest(manifest_raw)
        if error is not None or manifest is None:
            blockers.append("manifest_invalid")
            warnings.append("manifest_invalid:" + (error or "unknown"))
            result["state"] = "invalid"
            return result
        result["manifest_valid"] = True
        expected_entries = {entry["path"]: entry for entry in manifest["files"]}
        all_match = True
        for relative, entry in expected_entries.items():
            path = _safe_path(root, relative)
            if path is None or not os.path.lexists(path):
                result["missing_files"].append(relative)
                all_match = False
                continue
            try:
                raw, mode = _read_abs_regular(path)
            except Refused:
                result["modified_files"].append(relative)
                all_match = False
                continue
            if (
                sha256(raw) != entry["sha256"]
                or len(raw) != entry["size"]
                or (os.name != "nt" and _mode_text(mode) != entry["mode"])
            ):
                result["modified_files"].append(relative)
                all_match = False
        result["files_match_manifest"] = all_match

        if target_path is not None:
            allowed_children = {
                "ownership.json",
                "wireless.projection",
                "ufi-discovery.json",
                "manifest.json",
                STATE_DIR_NAME,
            }
            try:
                children = sorted(item.name for item in target_path.iterdir())
            except OSError:
                blockers.append("staged_target_unreadable")
                result["state"] = "invalid"
                return result
            unknown = [name for name in children if name not in allowed_children]
            result["unknown_files"] = unknown
            if unknown:
                blockers.append("unknown_staged_files")
                result["state"] = "unknown"
                return result

        if result["pending_transaction"]:
            result["state"] = "pending"
            return result
        if not all_match or result["missing_files"]:
            blockers.append("staged_files_modified")
            result["state"] = "modified"
            return result

        exact_artifacts = True
        for relative in ARTIFACT_RELS:
            path = _safe_path(root, relative)
            if path is None or not os.path.lexists(path):
                exact_artifacts = False
                break
            raw, mode = _read_abs_regular(path)
            if raw != desired[relative]["data"]:
                exact_artifacts = False
            if os.name != "nt" and stat.S_IMODE(mode) != desired[relative]["mode"]:
                exact_artifacts = False
        manifest_exact = manifest_raw == desired[MANIFEST_REL]["data"]
        result["state"] = "staged" if exact_artifacts and manifest_exact else "stale"
        return result

    if result["pending_transaction"]:
        result["state"] = "pending"
        return result

    if target_path is not None:
        try:
            children = sorted(item.name for item in target_path.iterdir())
        except OSError:
            blockers.append("staged_target_unreadable")
            result["state"] = "invalid"
            return result
        if children:
            result["unknown_files"] = children
            blockers.append("unknown_staged_files")
            result["state"] = "unknown"
            return result
    return result


def _analyze(
    root: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
    root = _resolved_root(root)
    baseline_blockers: list[str] = []
    warnings: list[str] = []
    artifact_blockers: list[str] = []

    def append_once(items: list[str], value: str) -> None:
        if value not in items:
            items.append(value)

    def optional(relative: str) -> bytes | None:
        try:
            return _read_optional(root, relative)
        except Refused:
            append_once(baseline_blockers, "unsafe_path:" + relative)
            return None

    profile = optional(PROFILE)
    profile_ok = profile == PROFILE_BYTES
    if profile is None:
        append_once(baseline_blockers, "profile_missing")
        profile_value = "missing"
    elif not profile_ok:
        append_once(baseline_blockers, "profile_mismatch")
        profile_value = "other"
    else:
        profile_value = "nx302j"

    wireless = optional(WIRELESS)
    hotplug = optional(HOTPLUG)
    standalone_copy = optional(STANDALONE_COPY)
    standalone_wireless = optional(STANDALONE_WIRELESS_BACKUP)
    standalone_hotplug = optional(STANDALONE_HOTPLUG_BACKUP)
    owner_module = optional(OWNER_MODULE)

    if wireless == WIRELESS_SENTINEL:
        wireless_state = "standalone-sentinel"
    elif wireless == LEGACY_WIRELESS_TEMPLATE:
        wireless_state = "legacy-disabled-only"
    elif wireless is None:
        wireless_state = "missing"
    else:
        wireless_state = "other"

    if hotplug == STANDALONE_WIFI_DETECT_GUARD:
        hotplug_state = "standalone-guard"
    elif hotplug == UPSTREAM_WIFI_DETECT:
        hotplug_state = "upstream-retry"
    elif hotplug is None:
        hotplug_state = "missing"
    else:
        hotplug_state = "other"

    if wireless_state == "legacy-disabled-only" and hotplug_state == "upstream-retry":
        append_once(baseline_blockers, "legacy_isolation_required")
    else:
        if wireless_state != "standalone-sentinel":
            append_once(baseline_blockers, "wireless_not_standalone_sentinel")
        if hotplug_state != "standalone-guard":
            append_once(baseline_blockers, "hotplug_not_standalone_guard")

    standalone_complete = bool(
        standalone_copy == WIRELESS_SENTINEL
        and standalone_wireless == LEGACY_WIRELESS_TEMPLATE
        and standalone_hotplug == UPSTREAM_WIFI_DETECT
    )
    if not standalone_complete:
        append_once(baseline_blockers, "standalone_isolation_state_missing_or_changed")

    owner_module_ok = bool(
        owner_module is not None
        and sha256(owner_module) in (OWNER_MODULE_SHA256, OWNER_MODULE_LEGACY_SHA256)
    )
    if owner_module is None:
        append_once(baseline_blockers, "owner_module_missing")
    elif not owner_module_ok:
        append_once(baseline_blockers, "owner_module_hash_mismatch")

    def executable_file(relative: str, missing_code: str) -> bool:
        try:
            info = _stat_optional(root, relative)
        except Refused:
            append_once(baseline_blockers, "unsafe_path:" + relative)
            return False
        if info is None or not _executable(info):
            append_once(baseline_blockers, missing_code)
            return False
        return True

    service_ok = executable_file(OWNER_SERVICE, "owner_service_missing_or_not_executable")
    supervisor_ok = executable_file(
        OWNER_SUPERVISOR, "owner_supervisor_missing_or_not_executable"
    )

    network_raw = optional(NETWORK)
    network_info = _inspect_network(network_raw)
    if not network_info["config_present"]:
        append_once(baseline_blockers, "network_config_missing")
    elif not network_info["br_lan_configured"]:
        append_once(baseline_blockers, "network_br_lan_missing")

    board_wlan = _board_claim_present(root, warnings)
    if board_wlan:
        append_once(warnings, "board_wlan_claim_present")

    firstboot_script = _exists(root, E5_FIRSTBOOT)
    firstboot_stamp = _exists(root, E5_STAMP)
    firstboot_hotplug = _exists(root, E5_WIFI_HOTPLUG)
    firstboot_hazard = bool(
        (firstboot_script and not firstboot_stamp)
        or (firstboot_script and firstboot_hotplug)
    )
    if firstboot_hazard:
        append_once(baseline_blockers, "upstream_firstboot_wireless_hazard")

    nm_hotspot = _exists(root, NM_HOTSPOT)
    nmcli = _exists(root, NMCLI)
    if nm_hotspot:
        append_once(baseline_blockers, "networkmanager_hotspot_conflict")
    if nmcli:
        append_once(warnings, "networkmanager_runtime_present")

    ufi = _ufi_state(root, baseline_blockers, warnings)
    snapshot = _owner_snapshot(root, baseline_blockers, warnings)
    baseline_blockers = sorted(set(baseline_blockers))
    warnings = sorted(set(warnings))

    report: dict[str, Any] = {
        "schema": SCHEMA_INSPECT,
        "root": str(root),
        "device_access": False,
        "network_access": False,
        "hardware_verified": False,
        "profile": {
            "ok": profile_ok,
            "value": profile_value,
            "sha256": sha256(profile) if profile is not None else None,
            "expected_sha256": PROFILE_SHA256,
        },
        "ownership": {
            "selected": "standalone-hostapd-wlan0",
            "hostapd_object": "hostapd.wlan0",
            "manager": "nx-e5",
            "owner_module_sha256": sha256(owner_module) if owner_module is not None else None,
            "owner_module_expected_sha256": OWNER_MODULE_SHA256,
            "owner_module_ok": owner_module_ok,
            "owner_service_ok": service_ok,
            "owner_supervisor_ok": supervisor_ok,
            "wireless_config_state": wireless_state,
            "wireless_sha256": sha256(wireless) if wireless is not None else None,
            "wireless_expected_sha256": WIRELESS_SENTINEL_SHA256,
            "hotplug_state": hotplug_state,
            "hotplug_sha256": sha256(hotplug) if hotplug is not None else None,
            "hotplug_expected_sha256": STANDALONE_WIFI_DETECT_GUARD_SHA256,
            "standalone_state_complete": standalone_complete,
            "netifd_may_own_wlan0": False,
            "network_manager_hotspot_conflict": nm_hotspot,
            "network_manager_runtime_present": nmcli,
            "board_wlan_claim_present": board_wlan,
            "upstream_firstboot_hazard": firstboot_hazard,
        },
        "network": network_info,
        "ufi": ufi,
        "projection": snapshot["public"],
        "baseline_blockers": baseline_blockers,
        "warnings": warnings,
    }

    try:
        missing_dirs = _missing_dirs(root, TARGET_DIR)
    except Refused:
        missing_dirs = []
        artifact_blockers.append("unsafe_staged_target")

    existing_manifest_for_dirs: list[str] | None = None
    manifest_preview = optional(MANIFEST_REL)
    if manifest_preview is not None:
        parsed, error = _validate_manifest(manifest_preview)
        if parsed is not None and error is None:
            existing_manifest_for_dirs = list(parsed["created_dirs"])
    created_dirs = (
        existing_manifest_for_dirs
        if existing_manifest_for_dirs is not None
        else missing_dirs
    )
    # If the manifest exists but is invalid, use the natural missing-dir list.
    if existing_manifest_for_dirs is None:
        created_dirs = missing_dirs

    desired = _build_output_set(report, snapshot, created_dirs)
    staged = _inspect_staged_files(root, desired, artifact_blockers, warnings)
    artifact_blockers = sorted(set(artifact_blockers))
    warnings = sorted(set(warnings + report["warnings"]))
    baseline_ok = not baseline_blockers
    all_blockers = sorted(set(baseline_blockers + artifact_blockers))

    staged_state = staged["state"]
    if not baseline_ok or staged_state in ("invalid", "modified", "unknown"):
        status = "blocked"
    elif staged_state == "pending":
        status = "transaction-pending"
    elif staged_state == "absent":
        status = "ready"
    elif staged_state == "staged":
        status = "staged"
    else:
        status = "stale"

    report["staged"] = staged
    report["baseline_ok"] = baseline_ok
    report["safe_to_stage"] = bool(
        baseline_ok and staged_state in ("absent", "stale")
    )
    report["blockers"] = all_blockers
    report["warnings"] = warnings
    report["status"] = status
    report["isolation_hint"] = (
        "Use the pinned tools/nx-display/c13-ap-standalone.py offline tool to "
        "isolate phy0 and install the standalone sentinel/guard, then retry."
        if "legacy_isolation_required" in all_blockers
        else None
    )
    return report, snapshot, desired


def inspect_root(root: Path) -> dict[str, Any]:
    report, _snapshot, _desired = _analyze(root)
    return report


def _read_optional_safe(root: Path, relative: str) -> bytes | None:
    try:
        return _read_optional(root, relative)
    except Refused:
        return None


def _write_state_backup(state_dir: Path, index: int, data: bytes, mode: int) -> tuple[str, str]:
    name = f"backup-{index}"
    path = state_dir / name
    _atomic_write_abs(path, data, mode)
    written, written_mode = _read_abs_regular(path)
    if written != data or (os.name != "nt" and stat.S_IMODE(written_mode) != stat.S_IMODE(mode)):
        raise Refused("transaction backup readback mismatch")
    return name, sha256(written)


def _call_changes(
    root: Path,
    changes: list[tuple[str, bytes | None, int]],
    hook: Callable[[str, str | None], None] | None,
) -> None:
    for relative, data, mode in changes:
        if data is None:
            _unlink_managed(root, relative, hook)
        else:
            _replace_managed(root, relative, data, mode, hook)


def _validate_journal(
    root: Path,
    journal: dict[str, Any],
    state_dir: Path,
) -> list[dict[str, Any]]:
    if not isinstance(journal, dict) or journal.get("schema") != SCHEMA_TRANSACTION:
        raise Refused("transaction journal schema is invalid")
    entries = journal.get("entries")
    if not isinstance(entries, list) or not entries:
        raise Refused("transaction journal entries are invalid")
    seen: set[str] = set()
    validated: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise Refused("transaction journal entry is invalid")
        relative = entry.get("path")
        if not isinstance(relative, str) or relative not in MANAGED_RELS:
            raise Refused("transaction journal path is outside the managed set")
        if relative in seen:
            raise Refused("transaction journal contains duplicate paths")
        seen.add(relative)
        existed = entry.get("existed")
        if type(existed) is not bool:
            raise Refused("transaction journal existed flag is invalid")
        new_exists = entry.get("new_exists")
        if type(new_exists) is not bool:
            raise Refused("transaction journal new_exists flag is invalid")
        new_sha = entry.get("new_sha256")
        if new_exists:
            if not isinstance(new_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", new_sha):
                raise Refused("transaction journal new_sha256 is invalid")
            _parse_mode(entry.get("new_mode"))
        elif new_sha is not None:
            raise Refused("transaction journal deletion has a new hash")
        if existed:
            backup = entry.get("backup")
            if not isinstance(backup, str) or not re.fullmatch(r"backup-[0-9]+", backup):
                raise Refused("transaction journal backup is invalid")
            backup_path = _safe_path(root, STATE_REL + "/" + backup)
            if backup_path is None or not os.path.lexists(backup_path):
                raise Refused("transaction backup is missing")
            old_sha = entry.get("old_sha256")
            if not isinstance(old_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", old_sha):
                raise Refused("transaction journal old_sha256 is invalid")
            _parse_mode(entry.get("old_mode"))
            backup_raw, _backup_mode = _read_abs_regular(backup_path)
            if sha256(backup_raw) != old_sha:
                raise Refused("transaction backup hash mismatch")
        else:
            if entry.get("backup") is not None:
                raise Refused("transaction journal unexpected backup")
            if entry.get("old_sha256") is not None or entry.get("old_mode") is not None:
                raise Refused("transaction journal unexpected old metadata")
        validated.append(entry)
    created = journal.get("created_dirs", [])
    if not isinstance(created, list) or any(not isinstance(item, str) for item in created):
        raise Refused("transaction journal created_dirs is invalid")
    for item in created:
        pure = _validate_relative(item)
        target = PurePosixPath(TARGET_DIR)
        if pure.parts[: len(target.parts)] != target.parts:
            raise Refused("transaction journal created_dirs escapes target")
    return validated


def _remove_state_directory(root: Path, state_dir: Path, remove_created_dirs: Iterable[str] = ()) -> None:
    if not os.path.lexists(state_dir):
        for relative in sorted(remove_created_dirs, key=lambda item: len(item.split("/")), reverse=True):
            path = _safe_path(root, relative)
            if path is not None and os.path.lexists(path):
                try:
                    path.rmdir()
                except OSError:
                    pass
        return
    info = os.lstat(state_dir)
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise Refused("transaction state is not a real directory")
    for item in sorted(state_dir.iterdir(), key=lambda path: path.name):
        if item.name != "transaction.json" and not re.fullmatch(r"backup-[0-9]+", item.name):
            raise Refused("unexpected file in transaction state: " + item.name)
        item_info = os.lstat(item)
        if _is_link(item_info) or not stat.S_ISREG(item_info.st_mode):
            raise Refused("non-regular transaction state file: " + item.name)
        item.unlink()
    state_dir.rmdir()
    _sync_directory(state_dir.parent)
    for relative in sorted(remove_created_dirs, key=lambda item: len(item.split("/")), reverse=True):
        path = _safe_path(root, relative)
        if path is not None and os.path.lexists(path):
            try:
                path.rmdir()
            except OSError:
                pass


def _restore_from_journal(
    root: Path,
    entries: list[dict[str, Any]],
    *,
    remove_state: bool,
    created_dirs: list[str],
    hook: Callable[[str, str | None], None] | None = None,
    strict: bool = True,
) -> list[str]:
    restored: list[str] = []
    for entry in entries:
        relative = entry["path"]
        path = _safe_path(root, relative)
        if path is None:
            current_exists = False
            current = None
            current_mode = 0
        else:
            current_exists = os.path.lexists(path)
            if current_exists:
                info = os.lstat(path)
                if _is_link(info) or not stat.S_ISREG(info.st_mode):
                    raise Refused("transaction target changed type: " + relative)
                current, current_mode = _read_abs_regular(path)
            else:
                current = None
                current_mode = 0

        old_exists = entry["existed"]
        new_exists = entry["new_exists"]
        if old_exists:
            old_sha = entry["old_sha256"]
            new_sha = entry["new_sha256"] if new_exists else None
            allowed = {old_sha}
            if new_sha is not None:
                allowed.add(new_sha)
            if strict:
                if current_exists and current is not None:
                    if sha256(current) not in allowed:
                        raise Refused("transaction target changed content: " + relative)
                    if sha256(current) == old_sha:
                        continue
                elif not current_exists and new_exists:
                    raise Refused("transaction target disappeared: " + relative)
            elif current_exists and current is not None and sha256(current) == old_sha:
                continue
            # A new_exists=False entry is allowed to be absent here: an
            # interrupted rollback may already have removed the file.
            backup_path = _safe_path(root, STATE_REL + "/" + entry["backup"])
            if backup_path is None:
                raise Refused("transaction backup missing")
            backup_raw, backup_mode = _read_abs_regular(backup_path)
            if sha256(backup_raw) != old_sha:
                raise Refused("transaction backup hash mismatch")
            old_mode = _parse_mode(entry["old_mode"])
            _replace_managed(root, relative, backup_raw, old_mode, hook)
            restored.append(relative)
        else:
            new_sha = entry["new_sha256"]
            if current_exists and current is not None:
                if strict and sha256(current) != new_sha:
                    raise Refused("transaction-created file changed content: " + relative)
                _unlink_managed(root, relative, hook)
                restored.append(relative)

    if remove_state:
        _remove_state_directory(root, _safe_path(root, STATE_REL) or (root / STATE_REL), created_dirs)
    return restored


def _apply_transaction(
    root: Path,
    changes: list[tuple[str, bytes | None, int]],
    *,
    created_dirs: list[str],
    hook: Callable[[str, str | None], None] | None = None,
) -> list[str]:
    if not changes:
        return []
    created_now: list[str] = []
    target_path = _safe_path(
        root,
        TARGET_DIR,
        create_parents=True,
        create_final=True,
        created_dirs=created_now,
    )
    if target_path is None:
        raise Refused("cannot create managed target directory")
    created_for_journal = list(
        dict.fromkeys([*created_dirs, *created_now])
    )
    if os.name != "nt":
        try:
            target_path.chmod(0o755)
        except OSError:
            pass
    state_dir = target_path / STATE_DIR_NAME
    if os.path.lexists(state_dir):
        raise Refused("transaction state already exists")
    state_dir.mkdir(mode=0o700)
    if os.name != "nt":
        try:
            state_dir.chmod(0o700)
        except OSError:
            pass

    entries: list[dict[str, Any]] = []
    try:
        for index, (relative, new_data, new_mode) in enumerate(changes):
            path = _safe_path(root, relative)
            if path is None or not os.path.lexists(path):
                existed = False
                old_sha = None
                old_mode_text = None
                backup_name = None
            else:
                old_raw, old_mode = _read_abs_regular(path)
                existed = True
                old_sha = sha256(old_raw)
                old_mode_text = _mode_text(old_mode)
                backup_name, backup_sha = _write_state_backup(
                    state_dir, index, old_raw, old_mode
                )
                if backup_sha != old_sha:
                    raise Refused("transaction backup verification failed")
            entries.append(
                {
                    "path": relative,
                    "existed": existed,
                    "old_sha256": old_sha,
                    "old_mode": old_mode_text,
                    "backup": backup_name,
                    "new_exists": new_data is not None,
                    "new_sha256": sha256(new_data) if new_data is not None else None,
                    "new_mode": _mode_text(new_mode) if new_data is not None else None,
                }
            )
        journal = {
            "schema": SCHEMA_TRANSACTION,
            "created_dirs": created_for_journal,
            "entries": entries,
        }
        journal_bytes = _json_bytes(journal)
        journal_path = state_dir / "transaction.json"
        _atomic_write_abs(journal_path, journal_bytes, 0o600)
        written, _written_mode = _read_abs_regular(journal_path)
        if written != journal_bytes:
            raise Refused("transaction journal readback mismatch")
        validated_entries = _validate_journal(root, journal, state_dir)
    except BaseException:
        if os.path.lexists(state_dir):
            try:
                _remove_state_directory(root, state_dir, created_for_journal)
            except Exception:
                pass
        raise

    try:
        _call_changes(root, changes, hook)
    except BaseException as error:
        if isinstance(error, Exception):
            try:
                _restore_from_journal(
                    root,
                    validated_entries,
                    remove_state=True,
                    created_dirs=created_for_journal,
                    strict=False,
                )
            except Exception as restore_error:
                raise RecoveryError(
                    "write failed and automatic restore also failed; run recover: "
                    + str(error)
                ) from restore_error
        raise

    _remove_state_directory(root, state_dir)
    return [relative for relative, _data, _mode in changes]


def _recover_transaction(root: Path) -> dict[str, Any]:
    root = _resolved_root(root)
    state_path = _safe_path(root, STATE_REL)
    if state_path is None or not os.path.lexists(state_path):
        return {"result": "clean", "recovered": False, "restored": []}
    info = os.lstat(state_path)
    if _is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise Refused("transaction state is not a directory")
    journal_path = state_path / "transaction.json"
    if not os.path.lexists(journal_path):
        # Crash before the journal was committed: no target file was changed.
        for item in state_path.iterdir():
            if not re.fullmatch(r"backup-[0-9]+", item.name):
                raise Refused("transaction state has no journal and unknown files")
            item_info = os.lstat(item)
            if _is_link(item_info) or not stat.S_ISREG(item_info.st_mode):
                raise Refused("transaction backup is not a regular file")
        _remove_state_directory(root, state_path)
        return {"result": "recovered", "recovered": True, "restored": []}
    journal_raw, _mode = _read_abs_regular(journal_path)
    try:
        journal = json.loads(journal_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise Refused("transaction journal is not valid JSON") from error
    entries = _validate_journal(root, journal, state_path)
    created_dirs = journal.get("created_dirs", [])
    restored = _restore_from_journal(
        root,
        entries,
        remove_state=True,
        created_dirs=created_dirs,
    )
    return {"result": "recovered", "recovered": True, "restored": restored}


def _changes_for_desired(
    root: Path,
    desired: dict[str, dict[str, Any]],
) -> list[tuple[str, bytes | None, int]]:
    changes: list[tuple[str, bytes | None, int]] = []
    for relative in (
        ARTIFACTS[0][0],
        ARTIFACTS[1][0],
        ARTIFACTS[2][0],
        MANIFEST_REL,
    ):
        target = desired[relative]
        path = _safe_path(root, relative)
        current = None
        current_mode = None
        if path is not None and os.path.lexists(path):
            current, current_mode = _read_abs_regular(path)
        mode_changed = bool(
            current is not None
            and current_mode is not None
            and os.name != "nt"
            and stat.S_IMODE(current_mode) != stat.S_IMODE(target["mode"])
        )
        if current != target["data"] or mode_changed:
            changes.append((relative, target["data"], target["mode"]))
    return changes


def stage(
    root: Path,
    *,
    _hook: Callable[[str, str | None], None] | None = None,
) -> dict[str, Any]:
    root = _resolved_root(root)
    state_path = _safe_path(root, STATE_REL)
    if state_path is not None and os.path.lexists(state_path):
        _recover_transaction(root)

    report, snapshot, desired = _analyze(root)
    if not report["baseline_ok"]:
        raise Refused(
            "baseline is not safe for staging: "
            + ",".join(report["baseline_blockers"])
        )
    staged_state = report["staged"]["state"]
    if staged_state in ("modified", "invalid", "unknown"):
        raise Refused("staged artifacts are modified or unknown; refusing overwrite")
    if staged_state == "staged":
        return {
            "result": "already-staged",
            "changed": [],
            "files": sorted(MANAGED_RELS),
            "manifest_sha256": sha256(desired[MANIFEST_REL]["data"]),
        }
    if staged_state == "pending":
        raise Refused("pending transaction could not be recovered")

    changes = _changes_for_desired(root, desired)
    if not changes:
        return {
            "result": "already-staged",
            "changed": [],
            "files": sorted(MANAGED_RELS),
            "manifest_sha256": sha256(desired[MANIFEST_REL]["data"]),
        }

    if staged_state == "absent":
        created_dirs = _missing_dirs(root, TARGET_DIR)
    else:
        # A valid manifest exists. Preserve the directories created on first stage.
        manifest_raw, _mode = _read_abs_regular(_safe_path(root, MANIFEST_REL) or root)
        parsed, error = _validate_manifest(manifest_raw)
        if parsed is None or error is not None:
            raise Refused("manifest became invalid before update")
        created_dirs = list(parsed["created_dirs"])

    changed = _apply_transaction(
        root,
        changes,
        created_dirs=created_dirs,
        hook=_hook,
    )
    after = inspect_root(root)
    if after["status"] != "staged":
        raise Refused("post-stage verification failed")
    return {
        "result": "updated" if staged_state == "stale" else "staged",
        "changed": changed,
        "files": sorted(MANAGED_RELS),
        "manifest_sha256": sha256(desired[MANIFEST_REL]["data"]),
        "inspect": after,
    }


def rollback(root: Path) -> dict[str, Any]:
    root = _resolved_root(root)
    profile = _read_optional(root, PROFILE)
    if profile != PROFILE_BYTES:
        raise Refused("device profile is not exactly nx302j")

    state_path = _safe_path(root, STATE_REL)
    recovered = False
    if state_path is not None and os.path.lexists(state_path):
        _recover_transaction(root)
        recovered = True

    target_path = _safe_path(root, TARGET_DIR)
    manifest_path = _safe_path(root, MANIFEST_REL)
    manifest_raw: bytes | None = None
    if manifest_path is not None and os.path.lexists(manifest_path):
        manifest_raw = _read_abs_regular(manifest_path)[0]

    if manifest_raw is None:
        if target_path is not None and os.path.lexists(target_path):
            children = sorted(item.name for item in target_path.iterdir())
            if children:
                raise Refused("managed files exist without a valid manifest")
        return {"result": "already-clean", "removed": [], "recovered": recovered}

    manifest, error = _validate_manifest(manifest_raw)
    if manifest is None or error is not None:
        raise Refused("rollback refused: " + (error or "invalid manifest"))

    expected_entries = {entry["path"]: entry for entry in manifest["files"]}
    for relative, entry in expected_entries.items():
        path = _safe_path(root, relative)
        if path is None or not os.path.lexists(path):
            raise Refused("rollback refused: managed file missing: " + relative)
        raw, mode = _read_abs_regular(path)
        if (
            sha256(raw) != entry["sha256"]
            or len(raw) != entry["size"]
            or (os.name != "nt" and _mode_text(mode) != entry["mode"])
        ):
            raise Refused("rollback refused: managed file was modified: " + relative)
    if target_path is None or not target_path.is_dir():
        raise Refused("managed target directory is missing")
    allowed_children = {
        "ownership.json",
        "wireless.projection",
        "ufi-discovery.json",
        "manifest.json",
    }
    unknown = sorted(
        item.name for item in target_path.iterdir() if item.name not in allowed_children
    )
    if unknown:
        raise Refused("rollback refused: unknown files in managed directory")

    removals: list[tuple[str, bytes | None, int]] = []
    for relative in (
        ARTIFACTS[0][0],
        ARTIFACTS[1][0],
        ARTIFACTS[2][0],
        MANIFEST_REL,
    ):
        removals.append((relative, None, 0))
    changed = _apply_transaction(
        root,
        removals,
        created_dirs=list(manifest["created_dirs"]),
    )
    for relative in sorted(
        manifest["created_dirs"], key=lambda item: len(item.split("/")), reverse=True
    ):
        directory = _safe_path(root, relative)
        if directory is not None and os.path.lexists(directory):
            try:
                directory.rmdir()
            except OSError:
                pass
    return {
        "result": "rolled-back",
        "removed": changed,
        "recovered": recovered,
    }


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    for name in ("inspect", "stage", "rollback", "recover"):
        command = subparsers.add_parser(name)
        command.add_argument(
            "--root",
            required=True,
            type=Path,
            help="explicit offline NX302J root; host root is refused",
        )
        if name == "stage":
            command.add_argument(
                "--check",
                action="store_true",
                help="verify staged files without writing",
            )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.action == "inspect":
            report = inspect_root(args.root)
            report["result"] = "inspected"
            print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        if args.action == "stage":
            root = _resolved_root(args.root)
            if args.check:
                report = inspect_root(root)
                passed = report["status"] == "staged"
                output = dict(report)
                output["result"] = "check-passed" if passed else "check-failed"
                print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
                return 0 if passed else 2
            result = stage(root)
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        if args.action == "rollback":
            result = rollback(args.root)
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        result = _recover_transaction(args.root)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (Refused, OSError, UnicodeError, ValueError) as error:
        print(
            json.dumps(
                {"result": "refused", "error": str(error)},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
