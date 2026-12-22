#!/usr/bin/env python3
"""Offline NX302J ModemManager/Unisoc integration and AT ownership preflight.

Only files below the supplied offline root are inspected or staged.  The
upstream OpenWrt services, helpers and udev rules are reused unchanged.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile
import tempfile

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



HERE = Path(__file__).resolve().parent
E5 = HERE.parents[1]
PROJECT = HERE.parents[2]
OVERLAY = E5 / "openwrt/overlay"
PROFILE = "nx302j"
DEFAULT_RELEASE = "6.18.54-nx302j-lts3"
DEFAULT_CANDIDATE = PROJECT / "artifacts/nx-display/native/lts2/candidate11"

REQUIRED_CONFIG = {
    "CONFIG_WWAN": {"y"},
    "CONFIG_UNISOC_SIPC": {"y", "m"},
    "CONFIG_UNISOC_SIPC_WWAN": {"y", "m"},
    "CONFIG_UNISOC_SIPC_SPIPE": {"y", "m"},
    "CONFIG_UNISOC_SIPA_V3": {"y", "m"},
    "CONFIG_UNISOC_SIPA_ETH": {"y", "m"},
}
CONFIG_MODULES = {
    "CONFIG_UNISOC_SIPC": "sipc-core.ko",
    "CONFIG_UNISOC_SIPC_WWAN": "sipc_wwan.ko",
    "CONFIG_UNISOC_SIPC_SPIPE": "spipe.ko",
    "CONFIG_UNISOC_SIPA_V3": "sipa-core.ko",
    "CONFIG_UNISOC_SIPA_ETH": "sipa_eth.ko",
}

# Firmware-owned files are taken verbatim from the shared E5 overlay.
UPSTREAM_FILES = {
    "etc/init.d/e5-modemd": 0o755,
    "etc/init.d/e5-sipc-wwan": 0o755,
    "etc/init.d/e5-mm-state": 0o755,
    "etc/init.d/e5-apn-auto": 0o755,
    "etc/init.d/e5-network-recovery": 0o755,
    "usr/libexec/e5-mm-report-ports": 0o755,
    "usr/libexec/e5-mm-state": 0o755,
    "usr/libexec/e5-apn-auto": 0o755,
    "usr/libexec/e5-network-recovery": 0o755,
    "lib/udev/rules.d/78-mm-e5-sipc.rules": 0o644,
}
UPSTREAM_SERVICES = (
    "e5-modemd",
    "e5-sipc-wwan",
    "e5-mm-state",
    "e5-apn-auto",
    "e5-network-recovery",
)
PACKAGE_FILES = (
    "usr/sbin/ModemManager",
    "usr/sbin/e5-modemd",
    "usr/bin/mmcli",
    "usr/bin/dbus-daemon",
    "lib/netifd/proto/modemmanager.sh",
    "etc/init.d/dbus",
    "etc/init.d/modemmanager",
)
PLUGIN_PATHS = (
    "usr/lib/ModemManager/libmm-plugin-unisoc.so",
    "lib/ModemManager/libmm-plugin-unisoc.so",
    "usr/lib/aarch64-linux-gnu/ModemManager/libmm-plugin-unisoc.so",
)
PLUGIN_RULE_PATHS = (
    "lib/udev/rules.d/77-mm-unisoc-sipc.rules",
    "usr/lib/udev/rules.d/77-mm-unisoc-sipc.rules",
    "etc/udev/rules.d/77-mm-unisoc-sipc.rules",
)
ALLOWED_NETWORK_SERVICES = {
    "modemmanager",
    "e5-sipc-wwan",
    "e5-apn-auto",
    "e5-network-recovery",
    "e5-mm-state",
    "e5-modemd",
    "e5-modem-log",
}
_LEGACY_RUNTIME_PATTERNS = (
    re.compile(r"(?:^|[-_.])(?:at|atd)(?:\d+)?(?:$|[-_.])", re.ASCII),
    re.compile(r"cell(?:[-_.]|$)", re.ASCII),
    re.compile(
        r"(?:^|[-_.])(?:cpd|sipa|modem|mobile-data|ndp)(?:$|[-_.])",
        re.ASCII,
    ),
)
WAN_OPTIONS = (
    ("proto", "modemmanager"),
    ("device", "unisoc-sipc"),
    ("apn_auto", "1"),
    ("iptype", "ipv4v6"),
    ("disable_modem", "0"),
    ("init_epsbearer", "keep"),
    ("sourcefilter", "0"),
)
WAN_BLOCK = """config interface 'wan'
 option proto 'modemmanager'
 option device 'unisoc-sipc'
 option apn_auto '1'
 option iptype 'ipv4v6'
 option disable_modem '0'
 option init_epsbearer 'keep'
 option sourcefilter '0'
"""
_HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
_CONFIG_LINE = re.compile(
    r"^\s*config\s+(\S+)(?:\s+(?:'([^']*)'|\"([^\"]*)\"|([^\s#]+)))?"
)
_OPTION_LINE = re.compile(
    r"^\s*option\s+([A-Za-z0-9_]+)\s+(?:'([^']*)'|\"([^\"]*)\"|([^\s#]+))"
)
_RC_LINK = re.compile(r"^S\d{2,3}(.+)$")

IPV6_DNS_MARKER = "# nx302j-ipv6-dns:"
IPV6_DNS_FUNCTION_ANCHOR = """modemmanager_connected_method_dhcp_ipv6() {
\tlocal interface="$1"
\tlocal wwan="$2"
\tlocal metric="$3"

\tproto_init_update "${wwan}" 1
\tproto_set_keep 1
\tproto_send_update "${interface}"
"""
IPV6_DNS_FUNCTION_PATCH = """modemmanager_connected_method_dhcp_ipv6() {
\tlocal interface="$1"
\tlocal wwan="$2"
\tlocal metric="$3"
\tlocal dns1="$4"
\tlocal dns2="$5"

\tproto_init_update "${wwan}" 1
\tproto_set_keep 1
\t# nx302j-ipv6-dns: DHCPv6 learns the prefix, while the carrier exposes
\t# IPv6 DNS only through ModemManager's bearer configuration.
\t[ -n "${dns1}" ] && proto_add_dns_server "${dns1}"
\t[ -n "${dns2}" ] && proto_add_dns_server "${dns2}"
\tproto_send_update "${interface}"
"""
IPV6_DNS_CALL_ANCHOR = """\t\t"dhcp")
\t\t\tmodemmanager_connected_method_dhcp_ipv6 "${interface}" "${beareriface}" "${metric}"
\t\t\t;;"""
IPV6_DNS_CALL_PATCH = """\t\t"dhcp")
\t\t\tdns1=$(modemmanager_get_field "${bearerstatus}" "bearer.ipv6-config.dns.value\\[1\\]")
\t\t\tdns2=$(modemmanager_get_field "${bearerstatus}" "bearer.ipv6-config.dns.value\\[2\\]")
\t\t\tmodemmanager_connected_method_dhcp_ipv6 "${interface}" "${beareriface}" "${metric}" "${dns1}" "${dns2}"
\t\t\t;;"""


def patch_modemmanager_ipv6_dns(text):
    """Carry ModemManager's bearer IPv6 DNS into the netifd WAN state."""
    crlf = "\r\n" in text
    normalized = text.replace("\r\n", "\n")
    if IPV6_DNS_MARKER in normalized:
        if (IPV6_DNS_FUNCTION_PATCH not in normalized
                or IPV6_DNS_CALL_PATCH not in normalized):
            raise ValueError("incomplete NX302J IPv6 DNS patch")
        return text
    if (normalized.count(IPV6_DNS_FUNCTION_ANCHOR) != 1
            or normalized.count(IPV6_DNS_CALL_ANCHOR) != 1):
        raise ValueError("unknown upstream modemmanager.sh for IPv6 DNS patch")
    updated = normalized.replace(
        IPV6_DNS_FUNCTION_ANCHOR, IPV6_DNS_FUNCTION_PATCH, 1
    ).replace(IPV6_DNS_CALL_ANCHOR, IPV6_DNS_CALL_PATCH, 1)
    return updated.replace("\n", "\r\n") if crlf else updated


def _legacy_owner_service(name):
    lowered = name.lower()
    if lowered in ALLOWED_NETWORK_SERVICES or lowered.startswith("t551m-"):
        return False
    tokens = re.split(r"[-_.]", lowered)
    if any(
        token in {"at", "atd", "cell", "cpd", "sipa", "ndp"}
        or re.fullmatch(r"(?:at|atd|cell|cpd|sipa)\d+", token)
        for token in tokens
    ):
        return True
    if re.search(r"(?:^|[-_.])(?:cell|atd|sipa)$", lowered):
        return True
    return lowered.endswith(("-network-recovery", "-post"))


def _legacy_owner_runtime(name):
    lowered = name.lower()
    if lowered.startswith("t551m-"):
        return False
    return any(pattern.search(lowered) for pattern in _LEGACY_RUNTIME_PATTERNS)


def target_release():
    """Return the kernel release recorded by the NX302J profile."""
    try:
        value = json.loads((HERE / "profile.json").read_text(encoding="utf-8"))
        release = value.get("kernel_release")
        if isinstance(release, str) and release:
            return release
    except (OSError, ValueError, TypeError):
        pass
    return DEFAULT_RELEASE


def _digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _digest_file(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            value.update(chunk)
    return value.hexdigest()


def _module_metadata(data, name):
    version = re.search(rb"vermagic=([^\s\x00]+)", data)
    if not version:
        raise ValueError("Module has no vermagic: " + name)
    depends_match = re.search(rb"depends=([^\x00\n]*)", data)
    depends = []
    if depends_match:
        for item in depends_match.group(1).decode("ascii", "strict").split(","):
            item = item.strip()
            if item:
                depends.append(item if item.endswith(".ko") else item + ".ko")
    return version.group(1).decode("ascii", "strict"), depends


def _parse_config(text):
    result = {}
    for line in text.splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            result[key] = value
    return result


def _module_inventory(candidate, release, manifest_hashes):
    inventory_path = candidate / "modules.in-tree"
    archive_path = candidate / "modules.tar"
    if not inventory_path.is_file() or not archive_path.is_file():
        raise ValueError("Candidate must contain modules.in-tree and modules.tar")
    listed = [line.strip() for line in inventory_path.read_text(encoding="utf-8").splitlines()
              if line.strip()]
    if (not listed or len(listed) != len(set(listed))
            or any("/" in name or "\\" in name or not name.endswith(".ko")
                   or name.startswith(".") for name in listed)):
        raise ValueError("Invalid modules.in-tree inventory")

    modules = {}
    prefix = "lib/modules/" + release + "/"
    with tarfile.open(archive_path, "r:*") as archive:
        for member in archive:
            if not member.name.endswith(".ko"):
                continue
            if (not member.isfile() or not member.name.startswith(prefix)
                    or "/../" in member.name):
                raise ValueError("Invalid module archive member: " + member.name)
            name = PurePosixPath(member.name).name
            if name in modules:
                raise ValueError("Duplicate module archive member: " + name)
            stream = archive.extractfile(member)
            if stream is None:
                raise ValueError("Unreadable module archive member: " + name)
            data = stream.read()
            version, depends = _module_metadata(data, name)
            if version != release:
                raise ValueError("Module vermagic mismatch: " + name)
            digest = _digest_bytes(data)
            expected = manifest_hashes.get("modules/" + name)
            if expected != digest:
                raise ValueError("Module differs from container-support.json: " + name)
            modules[name] = {
                "sha256": digest,
                "depends": depends,
                "source": "modules.tar",
            }
    if set(modules) != set(listed):
        raise ValueError("modules.tar and modules.in-tree inventories disagree")

    standalone = candidate / "modules"
    if standalone.exists():
        if not standalone.is_dir() or standalone.is_symlink():
            raise ValueError("Invalid candidate modules directory")
        for path in sorted(standalone.glob("*.ko")):
            if path.is_symlink() or not path.is_file():
                raise ValueError("Invalid standalone module: " + path.name)
            data = path.read_bytes()
            version, _ = _module_metadata(data, path.name)
            if version != release:
                raise ValueError("Module vermagic mismatch: " + path.name)
            entry = modules.get(path.name)
            if entry is None or entry["sha256"] != _digest_bytes(data):
                raise ValueError("Standalone module differs from modules.tar: " + path.name)
    return modules


def validate_candidate(candidate, release=None):
    """Validate a kernel candidate without writing anything or using fixed hashes."""
    expected_release = release or target_release()
    if not isinstance(expected_release, str) or not expected_release:
        raise ValueError("Invalid expected kernel release")
    candidate = Path(candidate).resolve()
    if not candidate.is_dir():
        raise ValueError("Candidate directory does not exist: " + str(candidate))
    try:
        actual_release = (candidate / "kernel.release").read_text(encoding="utf-8").strip()
        config_text = (candidate / "config").read_text(encoding="utf-8")
        manifest = json.loads((candidate / "container-support.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Incomplete kernel candidate: " + str(exc)) from exc
    if actual_release != expected_release:
        raise ValueError("Candidate kernel release differs from NX302J profile")

    config = _parse_config(config_text)
    for key, accepted in REQUIRED_CONFIG.items():
        value = config.get(key)
        if value not in accepted:
            raise ValueError("Candidate lacks native SIPC/SIPA support: "
                             + key + "=" + "/".join(sorted(accepted)))

    if (not isinstance(manifest, dict) or manifest.get("release") != actual_release
            or not isinstance(manifest.get("sha256"), dict)):
        raise ValueError("Invalid container-support.json")
    hashes = manifest["sha256"]
    if any(not isinstance(k, str) or not isinstance(v, str) or not _HEX64.fullmatch(v)
           for k, v in hashes.items()):
        raise ValueError("Invalid digest in container-support.json")
    for name in ("config", "kernel.release", "modules.in-tree", "modules.tar"):
        path = candidate / name
        if not path.is_file() or hashes.get(name) != _digest_file(path):
            raise ValueError("Candidate artifact differs from container-support.json: " + name)

    modules = _module_inventory(candidate, actual_release, hashes)
    required = []
    for key, module in CONFIG_MODULES.items():
        if config[key] == "m":
            required.append(module)
    pending = list(required)
    while pending:
        name = pending.pop()
        if name not in modules:
            raise ValueError("Required SIPC/SIPA module missing: " + name)
        for dependency in modules[name]["depends"]:
            if dependency not in modules:
                raise ValueError("Required module dependency missing: " + dependency)
            if dependency not in required:
                required.append(dependency)
                pending.append(dependency)

    required.sort()
    return {
        "path": str(candidate),
        "release": actual_release,
        "verified": True,
        "module_count": len(modules),
        "required_config": {key: config[key] for key in REQUIRED_CONFIG},
        "required_modules": required,
        "required_module_hashes": {name: modules[name]["sha256"] for name in required},
    }


def _offline_root(root):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("Offline root directory does not exist: " + str(root))
    if root == Path(root.anchor):
        raise ValueError("Refusing the host filesystem root as an offline root")
    return root


def _safe_path(root, relative, *, for_write=False):
    pure = PurePosixPath(relative)
    if (pure.is_absolute() or not pure.parts or "\\" in relative
            or "\x00" in relative or any(part in ("", ".", "..") for part in pure.parts)):
        raise ValueError("Unsafe offline-root path: " + repr(relative))
    path = root.joinpath(*pure.parts)
    if for_write:
        current = root
        for part in pure.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Refusing to write through symlink: " + relative)
        parent = path.parent.resolve()
        try:
            parent.relative_to(root)
        except ValueError as exc:
            raise ValueError("Write path escapes offline root: " + relative) from exc
        return path
    if path.is_symlink() or path.exists():
        try:
            path.resolve().relative_to(root)
        except ValueError as exc:
            raise ValueError("Path escapes offline root: " + relative) from exc
    return path


def _read_text(root, relative):
    path = _safe_path(root, relative)
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("Cannot read " + relative + ": " + str(exc)) from exc


def _require_profile(root):
    value = _read_text(root, "etc/e5/device-profile")
    if value is None or value.strip() != PROFILE:
        raise ValueError("Offline root profile is not nx302j")


def _init_priority(data):
    if data is None:
        return None
    match = re.search(r"^START=(\d+)\s*$", data, re.M)
    return int(match.group(1)) if match else None


def _normalized(data):
    return data.replace(b"\r\n", b"\n")


def _rc_entries(root):
    directory = _safe_path(root, "etc/rc.d")
    if not directory.exists():
        return []
    if not directory.is_dir():
        raise ValueError("etc/rc.d is not a directory")
    return sorted(path.name for path in directory.iterdir())


def _offline_module_rings(candidate):
    candidate = Path(candidate)
    path = candidate / "modules" / "sipc_wwan.ko"
    try:
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
        else:
            archive_path = candidate / "modules.tar"
            data = None
            with tarfile.open(archive_path, "r:*") as archive:
                for member in archive.getmembers():
                    if member.isfile() and member.name.endswith("/sipc_wwan.ko"):
                        stream = archive.extractfile(member)
                        if stream is not None:
                            data = stream.read()
                        break
                if data is None:
                    raise FileNotFoundError(str(path))
    except (OSError, tarfile.TarError):
        return {
            "available": False,
            "cmd_ring": None,
            "urc_ring": None,
            "drain_rings": [],
            "owned": [],
            "error": "ring-metadata-unavailable: candidate sipc_wwan.ko is missing",
        }
    markers = (
        b"parm=cmd_ring:",
        b"default: 1, or 4 for card 1",
        b"parm=urc_ring:",
        b"default: 0, or 3 for card 1",
        b"parm=drain_rings:",
    )
    if not all(marker in data for marker in markers):
        return {
            "available": False,
            "cmd_ring": None,
            "urc_ring": None,
            "drain_rings": [],
            "owned": [],
            "error": "ring-metadata-unavailable: sipc_wwan module defaults are not recognized",
        }
    return {
        "available": True,
        "cmd_ring": 1,
        "urc_ring": 0,
        "drain_rings": [0, 3],
        "owned": [0, 1, 3, 4],
        "error": None,
        "source": "offline-module-defaults",
    }


def _parse_rings(root, *, candidate=None, allow_offline_defaults=False):
    base = "sys/module/sipc_wwan/parameters/"
    values = {}
    present = 0
    for key in ("cmd_ring", "urc_ring", "drain_rings"):
        path = _safe_path(root, base + key)
        if path.exists():
            present += 1
        text = _read_text(root, base + key)
        if text is not None:
            values[key] = text.strip()
    if present == 0:
        if (allow_offline_defaults and candidate is not None and
                not (root / "sys/devices").exists()):
            return _offline_module_rings(candidate)
        return {
            "available": False,
            "cmd_ring": None,
            "urc_ring": None,
            "drain_rings": [],
            "owned": [],
            "error": None,
        }
    if present != 3:
        return {
            "available": False,
            "cmd_ring": None,
            "urc_ring": None,
            "drain_rings": [],
            "owned": [],
            "error": "ring-metadata-incomplete: sipc_wwan parameters are incomplete",
        }

    def integer(text, key, allow_minus_one=False):
        tokens = text.split()
        if len(tokens) != 1 or not re.fullmatch(r"-?\d+", tokens[0]):
            raise ValueError("ring-metadata-invalid: " + key + " is not one integer")
        number = int(tokens[0], 10)
        if number < 0:
            if not (allow_minus_one and number == -1):
                raise ValueError("ring-metadata-invalid: " + key + " is out of range")
        elif number > 31:
            raise ValueError("ring-metadata-invalid: " + key + " is out of range")
        return number

    try:
        cmd = integer(values["cmd_ring"], "cmd_ring")
        urc = integer(values["urc_ring"], "urc_ring", allow_minus_one=True)
        drains = []
        drain_text = values["drain_rings"]
        for token in re.split(r"[\s,]+", drain_text) if drain_text else []:
            if not token:
                continue
            if not re.fullmatch(r"\d+", token):
                raise ValueError("ring-metadata-invalid: drain_rings contains " + token)
            number = int(token, 10)
            if number > 31:
                raise ValueError("ring-metadata-invalid: drain_rings contains " + token)
            drains.append(number)
        if urc >= 0 and urc == cmd:
            raise ValueError("ring-metadata-invalid: cmd_ring and urc_ring collide")
        if cmd in drains or (urc >= 0 and urc in drains):
            raise ValueError("ring-metadata-invalid: drain_rings duplicates a primary ring")
    except ValueError as exc:
        return {
            "available": False,
            "cmd_ring": None,
            "urc_ring": None,
            "drain_rings": [],
            "owned": [],
            "error": str(exc),
        }
    owned = {cmd}
    if urc >= 0:
        owned.add(urc)
    owned.update(drains)
    return {
        "available": True,
        "cmd_ring": cmd,
        "urc_ring": urc,
        "drain_rings": drains,
        "owned": sorted(owned),
        "error": None,
    }


def _t551m_owner(root, rc_entries):
    enabled_links = [name for name in rc_entries
                     if _RC_LINK.match(name) and _RC_LINK.match(name).group(1) == "t551m-at"]
    runtime = []
    run_dir = _safe_path(root, "run")
    if run_dir.is_dir():
        for path in sorted(run_dir.glob("t551m-at*")):
            if re.fullmatch(r"t551m-at\d+", path.name) and (path.exists() or path.is_symlink()):
                runtime.append("run/" + path.name)
    active = bool(enabled_links or runtime)
    channels = set()
    init = _read_text(root, "etc/init.d/t551m-at")
    if init:
        for match in re.finditer(r"for\s+channel\s+in\s+([^;\n]+)", init):
            channels.update(int(value) for value in re.findall(r"\d+", match.group(1)))
        channels.update(int(value) for value in re.findall(r"--channel\s+['\"]?(\d+)", init))
    for name in runtime:
        channels.add(int(name.rsplit("at", 1)[1]))
    if active and not channels:
        channels.update((2, 6, 7))
    return {
        "name": "t551m-at",
        "enabled": bool(enabled_links),
        "enabled_links": enabled_links,
        "runtime": runtime,
        "active": active,
        "channels": sorted(channels),
    }


def _section_bounds(lines):
    starts = []
    for index, line in enumerate(lines):
        match = _CONFIG_LINE.match(line)
        if match:
            name = match.group(2) or match.group(3) or match.group(4)
            starts.append((index, match.group(1), name))
    result = []
    for position, (start, kind, name) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(lines)
        result.append((start, end, kind, name))
    return result


def update_network(text):
    """Return (updated_text, info) for the WAN ModemManager section only."""
    lines = text.splitlines(keepends=True)
    sections = [item for item in _section_bounds(lines)
                if item[2] == "interface" and item[3] == "wan"]
    info = {
        "section": "wan",
        "present": bool(sections),
        "proto": None,
        "device": None,
        "action": "append",
        "missing_options": [],
        "preserved": [],
        "conflict": None,
    }
    if len(sections) > 1:
        info["conflict"] = "multiple wan interface sections"
        return text, info
    if not sections:
        info["missing_options"] = [key for key, _ in WAN_OPTIONS]
        base = text.rstrip("\r\n")
        updated = (base + "\n\n" if base else "") + WAN_BLOCK
        return updated, info

    start, end, _, _ = sections[0]
    options = {}
    last_option = start
    for index in range(start + 1, end):
        match = _OPTION_LINE.match(lines[index])
        if match:
            key = match.group(1)
            value = next((group for group in match.groups()[1:] if group is not None), "")
            options[key] = value
            last_option = index
    proto = options.get("proto")
    device = options.get("device")
    info["proto"] = proto
    info["device"] = device
    if proto is not None and proto != "modemmanager":
        info["conflict"] = "legacy-owner: wan proto " + proto
        return text, info
    if device is not None and device != "unisoc-sipc":
        info["conflict"] = "wan-conflict: wan device '" + device + "'"
        return text, info

    missing = [(key, value) for key, value in WAN_OPTIONS if key not in options]
    info["missing_options"] = [key for key, _ in missing]
    info["preserved"] = sorted(
        key for key, value in WAN_OPTIONS if key in options and options[key] != value
    )
    if not missing:
        info["action"] = "keep"
        return text, info
    insert_at = last_option + 1
    while insert_at < end and not lines[insert_at].strip():
        insert_at += 1
    inserted = "".join(" option " + key + " '" + value + "'\n" for key, value in missing)
    before = "".join(lines[:insert_at])
    after = "".join(lines[insert_at:])
    if before and not before.endswith("\n"):
        before += "\n"
    info["action"] = "add-options"
    return before + inserted + after, info


def _root_assets(root, rc_entries, candidate, blockers):
    writes = []
    services = {}

    for relative, mode in UPSTREAM_FILES.items():
        source = OVERLAY / relative
        if not source.is_file():
            raise ValueError("Missing upstream source: openwrt/overlay/" + relative)
        data = _normalized(source.read_bytes())
        target = _safe_path(root, relative, for_write=True)
        if target.is_symlink():
            blockers.append("upstream-conflict: " + relative + " is a symlink")
        elif target.exists():
            if not target.is_file() or _normalized(target.read_bytes()) != data:
                blockers.append("upstream-conflict: " + relative + " differs from upstream")
        else:
            writes.append({
                "path": relative,
                "kind": "write",
                "mode": mode,
                "source": "openwrt/overlay/" + relative,
            })

    package_data = {}
    for relative in PACKAGE_FILES:
        path = _safe_path(root, relative)
        if not path.is_file() or path.stat().st_size == 0:
            blockers.append("missing-upstream: " + relative)
        elif relative == "usr/sbin/ModemManager":
            package_data[relative] = path.read_bytes()
        elif relative == "lib/netifd/proto/modemmanager.sh":
            text = _read_text(root, relative) or ""
            if "proto_modemmanager_init_config" not in text:
                blockers.append("invalid-upstream: " + relative)
            else:
                try:
                    updated = patch_modemmanager_ipv6_dns(text)
                except ValueError as exc:
                    blockers.append("invalid-upstream: " + relative + " (" + str(exc) + ")")
                else:
                    if updated != text:
                        writes.append({
                            "path": relative,
                            "kind": "write",
                            "mode": 0o755,
                            "source": "modemmanager-ipv6-dns",
                        })

    plugin = next((relative for relative in PLUGIN_PATHS
                   if _safe_path(root, relative).is_file()
                   and _safe_path(root, relative).stat().st_size), None)
    if plugin is None:
        binary = package_data.get("usr/sbin/ModemManager", b"")
        if not any(marker in binary for marker in
                   (b"unisoc-sipc", b"mm-plugin-unisoc", b"mm-broadband-modem-unisoc")):
            blockers.append("missing-unisoc-plugin: ModemManager and unisoc plugin not found")
    rule = None
    for relative in PLUGIN_RULE_PATHS:
        text = _read_text(root, relative)
        if text is not None:
            if all(marker in text for marker in
                   ("ID_MM_UNISOC_SIPC", "sprd-spipe", "sipa_eth0")):
                rule = relative
                break
            blockers.append("invalid-unisoc-rule: " + relative)
            break
    if rule is None and not any(item.startswith("invalid-unisoc-rule:")
                                for item in blockers):
        blockers.append("missing-unisoc-rule: 77-mm-unisoc-sipc.rules")

    release = candidate["release"]
    module_dir = _safe_path(root, "lib/modules/" + release)
    if not module_dir.is_dir():
        blockers.append("root-module-missing: lib/modules/" + release)
    else:
        for name in candidate["required_modules"]:
            relative = "lib/modules/" + release + "/" + name
            path = _safe_path(root, relative)
            if not path.is_file() or path.stat().st_size == 0:
                blockers.append("root-module-missing: " + name)
                continue
            expected = candidate["required_module_hashes"][name]
            if _digest_file(path) != expected:
                blockers.append("root-module-mismatch: " + name)

    priority_sources = {}
    for name in UPSTREAM_SERVICES:
        source = OVERLAY / "etc/init.d" / name
        if not source.is_file():
            raise ValueError("Missing upstream service: " + name)
        priority_sources[name] = _normalized(source.read_bytes()).decode("utf-8")
    for name in ("dbus", "modemmanager"):
        text = _read_text(root, "etc/init.d/" + name)
        if text is not None:
            priority_sources[name] = text
    for name in ("dbus", "modemmanager") + UPSTREAM_SERVICES:
        if name not in priority_sources:
            continue
        priority = _init_priority(priority_sources[name])
        if priority is None or priority > 99:
            blockers.append("invalid-upstream: etc/init.d/" + name + " START=")
            continue
        link_name = "S%02d%s" % (priority, name)
        target_name = "../init.d/" + name
        relative = "etc/rc.d/" + link_name
        other = [entry for entry in rc_entries
                 if entry != link_name and _RC_LINK.match(entry)
                 and _RC_LINK.match(entry).group(1) == name]
        if other:
            blockers.append("duplicate-service-link: " + ", ".join(other))
        path = _safe_path(root, relative)
        if path.is_symlink():
            if os.readlink(path) != target_name:
                blockers.append("service-link-conflict: " + relative)
            else:
                services[name] = {"start": priority, "link": link_name, "state": "enabled"}
        elif path.exists():
            blockers.append("service-link-conflict: " + relative)
        else:
            services[name] = {"start": priority, "link": link_name, "state": "planned"}
            writes.append({
                "path": relative,
                "kind": "symlink",
                "target": target_name,
            })

    network = _read_text(root, "etc/config/network")
    wan_info = {"section": "wan", "present": False, "proto": None, "device": None,
                "action": "missing", "missing_options": [], "preserved": [],
                "conflict": None}
    if network is None:
        blockers.append("missing-upstream: etc/config/network")
    else:
        updated, wan_info = update_network(network)
        if wan_info["conflict"]:
            blockers.append(wan_info["conflict"])
        elif updated != network:
            writes.append({"path": "etc/config/network", "kind": "write",
                           "mode": 0o644, "source": "wan-modemmanager"})
    return writes, services, wan_info


def _plan(root, candidate, release=None, *, allow_offline_defaults=False):
    root = _offline_root(root)
    _require_profile(root)
    candidate_info = validate_candidate(candidate, release=release)
    blockers = []
    rc_entries = _rc_entries(root)

    legacy = []
    for entry in rc_entries:
        match = _RC_LINK.match(entry)
        if not match:
            continue
        name = match.group(1)
        if _legacy_owner_service(name):
            detail = "legacy-owner: %s enabled (%s)" % (name, entry)
            blockers.append(detail)
            legacy.append({"name": name, "source": "rc.d", "entries": [entry]})
    run_dir = _safe_path(root, "run")
    if run_dir.is_dir():
        for path in sorted(run_dir.iterdir(), key=lambda item: item.name):
            if not _legacy_owner_runtime(path.name):
                continue
            if not (path.exists() or path.is_symlink()):
                continue
            entries = []
            if path.is_dir() and not path.is_symlink():
                entries = [
                    "run/" + path.name + "/" +
                    child.relative_to(path).as_posix()
                    for child in sorted(path.rglob("*"))
                    if child.exists() or child.is_symlink()
                ]
            if not entries:
                entries = ["run/" + path.name]
            for relative in entries:
                blockers.append("legacy-runtime: " + relative)
            legacy.append({"name": path.name, "source": "runtime",
                           "entries": entries})

    rings = _parse_rings(
        root,
        candidate=candidate_info["path"],
        allow_offline_defaults=allow_offline_defaults,
    )
    if rings["error"]:
        blockers.append(rings["error"])
    secondary = _t551m_owner(root, rc_entries)
    if secondary["active"]:
        invalid = [channel for channel in secondary["channels"]
                   if not 0 <= channel <= 31]
        if invalid:
            blockers.append("t551m-channel-invalid: " + ",".join(map(str, invalid)))
        elif not rings["available"]:
            if not rings["error"]:
                blockers.append("ring-metadata-unavailable: t551m-at cannot be checked")
        else:
            overlap = sorted(set(secondary["channels"]) & set(rings["owned"]))
            for channel in overlap:
                blockers.append("ring-conflict: t551m-at nr%d overlaps sipc_wwan"
                                % channel)
    secondary["disjoint"] = bool(
        not secondary["active"]
        or (rings["available"] and not (set(secondary["channels"]) & set(rings["owned"])))
    )

    writes, services, wan_info = _root_assets(
        root, rc_entries, candidate_info, blockers)
    status = "blocked" if blockers else "ready"
    report = {
        "schema": 1,
        "profile": PROFILE,
        "status": status,
        "applied": False,
        "root": str(root),
        "candidate": candidate_info,
        "owners": {
            "legacy": legacy,
            "secondary": secondary,
            "services": services,
        },
        "rings": rings,
        "wan": wan_info,
        "writes": writes,
        "blockers": blockers,
    }
    return report, writes


def preflight(root, candidate=DEFAULT_CANDIDATE, release=None, *,
              allow_offline_defaults=False):
    """Check candidate, root assets and AT ownership without changing the root."""
    report, _ = _plan(
        root,
        candidate,
        release=release,
        allow_offline_defaults=allow_offline_defaults,
    )
    return report


def _ensure_parent(root, path):
    parent = path.parent
    relative = parent.relative_to(root)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Refusing symlink in destination path: " + str(current))
        if current.exists():
            if not current.is_dir():
                raise ValueError("Destination parent is not a directory: " + str(current))
        else:
            current.mkdir()


def _atomic_write(path, data, mode):
    descriptor, temporary = tempfile.mkstemp(prefix=".mm-lts-", dir=str(path.parent))
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, mode)
        _replace_file(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()


def _apply_actions(root, actions):
    for action in actions:
        path = _safe_path(root, action["path"], for_write=True)
        _ensure_parent(root, path)
        if action["kind"] == "write":
            if action["source"].startswith("openwrt/overlay/"):
                relative = action["source"][len("openwrt/overlay/"):]
                data = _normalized((OVERLAY / relative).read_bytes())
            elif action["source"] == "modemmanager-ipv6-dns":
                text = path.read_text(encoding="utf-8")
                data = patch_modemmanager_ipv6_dns(text).encode("utf-8")
            else:
                text = path.read_text(encoding="utf-8")
                data = update_network(text)[0].encode("utf-8")
            _atomic_write(path, data, action.get("mode", 0o644))
        elif action["kind"] == "symlink":
            if path.exists() or path.is_symlink():
                raise ValueError("Service link appeared during staging: " + action["path"])
            try:
                path.symlink_to(action["target"])
            except OSError as exc:
                raise ValueError(
                    "Cannot create offline-root symlink " + action["path"]
                    + ": " + str(exc)) from exc
        else:
            raise ValueError("Unknown staging action: " + action["kind"])


def integrate(root, candidate=DEFAULT_CANDIDATE, *, apply=False, release=None,
              allow_offline_defaults=False):
    """Plan integration; apply atomically only when preflight has no blockers."""
    report, actions = _plan(
        root,
        candidate,
        release=release,
        allow_offline_defaults=allow_offline_defaults,
    )
    if not apply or report["status"] != "ready":
        return report
    root_path = Path(report["root"])
    _apply_actions(root_path, actions)
    checked, remaining = _plan(
        root_path,
        candidate,
        release=release,
        allow_offline_defaults=allow_offline_defaults,
    )
    if checked["status"] != "ready" or remaining:
        raise RuntimeError("Integration did not converge: "
                           + "; ".join(checked["blockers"]))
    checked["status"] = "applied"
    checked["applied"] = True
    checked["applied_writes"] = len(actions)
    return checked


stage = integrate


def _format_summary(report):
    lines = [
        "status: " + report["status"],
        "root: " + report["root"],
        "candidate: " + report["candidate"]["release"]
        + " (" + str(report["candidate"]["module_count"]) + " modules)",
    ]
    for write in report["writes"]:
        lines.append("planned %s: %s" % (write["kind"], write["path"]))
    for blocker in report["blockers"]:
        lines.append("blocked: " + blocker)
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path,
                        help="offline OpenWrt root directory to inspect")
    parser.add_argument("--candidate", type=Path, default=DEFAULT_CANDIDATE,
                        help="offline kernel candidate directory (default: candidate11)")
    parser.add_argument("--release", help="override expected kernel release")
    parser.add_argument("--apply", action="store_true",
                        help="stage only after a clean preflight")
    parser.add_argument("--allow-offline-defaults", action="store_true",
                        help="use verified sipc_wwan module defaults in an empty offline root")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    args = parser.parse_args(argv)
    try:
        report = integrate(
            args.root,
            args.candidate,
            apply=args.apply,
            release=args.release,
            allow_offline_defaults=args.allow_offline_defaults,
        )
    except (ValueError, OSError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({"status": "error", "blockers": [str(exc)]},
                             ensure_ascii=False, indent=2))
        else:
            print("error: " + str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_summary(report))
    return 0 if report["status"] in ("ready", "applied") else 1


if __name__ == "__main__":
    raise SystemExit(main())
